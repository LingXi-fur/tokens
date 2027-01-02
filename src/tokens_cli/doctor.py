"""Environment diagnostics without reading log contents.

`collect` stays content-free. `collect_models`, used only by
`tokens doctor --models`, reuses the normal reader/cache path to explain how
each Claude request name was attributed to a model and to summarize OpenCode
records without exposing message bodies.

`collect_pricing_coverage` reuses the same aggregated reader path and asks
`outcomes._reference_rates` / `outcomes._model_rates` whether each record can
be priced, so the doctor report and the cost ledger can never disagree about
what is unpriced.  It never sees message bodies: only source, model, date and
token totals leave the reader.
"""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
import unicodedata
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from . import (
    alerts,
    aggregate,
    budget_cli,
    cline_usage,
    config,
    outcomes,
    pricing_catalog,
    pricing_overrides,
    quota,
    readers,
    setup_cli,
    sources as source_registry,
)

BASIS_HEX_ALIAS = "hex_alias"
BASIS_LOGGED = "logged"
BASIS_NATIVE_DIRECT = "native_direct"
BASIS_ROUTER_RULE = "router_rule"
BASIS_OPENCODE_LOGGED = "opencode_logged"

# OpenCode records have no request_model; the request column stays explicit.
OPENCODE_REQUEST = "-"
_MODEL_SOURCES = ("claude", "opencode")

# Pricing coverage looks back over a fixed inclusive window (today + 29 days),
# the same convention day mode uses, and never enumerates every model.
PRICING_WINDOW_DAYS = 30
PRICING_TOP_MODELS = 10
REASON_UNKNOWN_MODEL = "unknown_model"
REASON_MISSING_RATE = "missing_component"
REASON_UNVERIFIABLE = "unverifiable_billing"

ATTRIBUTION_WINDOW_DAYS = PRICING_WINDOW_DAYS
ATTRIBUTION_TOP_MODELS = 3
ATTRIBUTION_REPO_BUDGET = outcomes.BLAME_COMMIT_BUDGET
ATTRIBUTION_REPO_TIMEOUT_SECONDS = outcomes.GIT_TIMEOUT_SECONDS
ATTRIBUTION_CATEGORIES = ("in_repo", "cwd_only", "no_cwd", "undetermined")


def _active_root(source, roots):
    """Primary root to display: prefer an existing readable root, then existing."""
    check = os.path.isfile if source.root_kind == "file" else os.path.isdir
    first_existing = None
    for candidate in roots:
        if not check(candidate):
            continue
        if os.access(candidate, os.R_OK):
            return candidate
        if first_existing is None:
            first_existing = candidate
    return first_existing if first_existing is not None else source.root()


_CLAUDE_QUOTA_TEXT = {
    "en": {
        "label": "Claude quota signal",
        "connected": "connected (sampled {observed})",
        "waiting": ("configured, waiting for data (no fresh cache; "
                    "open a Claude Code session)"),
        "not_configured": "not configured",
        "example": ('    add to ~/.claude/settings.json: "statusLine": '
                    '{"type":"command","command":"tokens line --stdin-session"} '
                    "(see docs/cli.html#line)"),
    },
    "zh": {
        "label": "Claude 官方额度信号",
        "connected": "已接通（采样时间 {observed}）",
        "waiting": "已配置但还没收到（缓存不存在或已过期；打开一次 Claude Code 会话即可）",
        "not_configured": "未配置",
        "example": ('    在 ~/.claude/settings.json 中加入：'
                    '"statusLine": {"type":"command","command":"tokens line --stdin-session"} '
                    "（见 docs/zh/cli.html#line）"),
    },
}


def claude_settings_path():
    """Status-line settings live next to Claude's projects directory."""
    return os.path.join(os.path.dirname(config.CLAUDE_PROJECTS), "settings.json")


def _statusline_commands(settings):
    value = settings.get("statusLine") if isinstance(settings, dict) else None
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        command = value.get("command")
        return [command] if isinstance(command, str) else []
    return []


def claude_quota_signal(now=None):
    """Read-only check of the Claude Code statusLine -> official quota path.

    Never writes settings.json.  Cache freshness is decided by quota's own
    ``summarize_claude_official`` so doctor and quota cannot disagree.
    """
    now = now or datetime.now(timezone.utc)
    path = claude_settings_path()
    settings_status = "ok"
    configured = False
    try:
        with open(path, "r", encoding="utf-8") as handle:
            settings = json.load(handle)
    except FileNotFoundError:
        settings_status, settings = "missing", None
    except OSError:
        settings_status, settings = "unreadable", None
    except (ValueError, RecursionError):
        settings_status, settings = "invalid_json", None
    if settings_status == "ok" and not isinstance(settings, dict):
        settings_status = "invalid"
    if settings_status == "ok":
        configured = any("tokens line" in command and "--stdin-session" in command
                         for command in _statusline_commands(settings))

    cache = quota.load_claude_official_cache(cache_dir=config.CACHE_DIR)
    windows = (quota.summarize_claude_official(cache, now)
               if isinstance(cache, dict) else [])
    current = [window for window in windows if window.get("status") == "current"]
    observed_at = None
    if current:
        observed_at = max(
            (window.get("observed_at") for window in current
             if isinstance(window.get("observed_at"), str)),
            default=None,
        )
        state = "connected"
    elif configured:
        state = "configured_waiting"
    else:
        state = "not_configured"
    return {
        "state": state,
        "settings_status": settings_status,
        "configured": configured,
        "observed_at": observed_at,
    }


_ANTIGRAVITY_QUOTA_TEXT = {
    "en": {
        "label": "Antigravity quota signal",
        "available": "available (via `agy usage`)",
        "installed_unreadable": "installed, but unreadable ({reason})",
        "not_installed": ("not installed (install Antigravity CLI `agy` for official quota; "
                          "see docs/cli.html#quota)"),
        "reasons": {
            "external_cli_disabled": "external CLI disabled via TOKENS_QUOTA_DISABLE_CLI=1",
            "agy_cli_timeout": "`agy usage` timed out after {timeout}s",
            "agy_cli_error": "could not run `agy usage`",
            "agy_cli_unavailable": "`agy usage` failed or returned no parseable quota data",
            "agy_cli_not_found": "`agy` not found on PATH",
        },
        "unknown_reason": "`agy usage` returned no usable data",
    },
    "zh": {
        "label": "Antigravity 官方额度信号",
        "available": "可用（通过 `agy usage`）",
        "installed_unreadable": "已安装但读不到（{reason}）",
        "not_installed": ("未安装（安装 Antigravity CLI `agy` 才有官方额度；"
                          "见 docs/zh/cli.html#quota）"),
        "reasons": {
            "external_cli_disabled": "已通过 TOKENS_QUOTA_DISABLE_CLI=1 禁用外部 CLI",
            "agy_cli_timeout": "`agy usage` 超过 {timeout}s 超时",
            "agy_cli_error": "无法运行 `agy usage`",
            "agy_cli_unavailable": "`agy usage` 失败或输出无法解析出额度数据",
            "agy_cli_not_found": "PATH 中未找到 `agy`",
        },
        "unknown_reason": "`agy usage` 未返回可用数据",
    },
}


def antigravity_quota_signal(now=None):
    """Check whether Antigravity's official quota signal (``agy usage``) works.

    Reuses quota.collect_antigravity_quota() for invocation, timeout, and
    parsing, but disables its cache read/write so doctor stays read-only.
    """
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    agy_path = shutil.which("agy")
    if not agy_path:
        return {
            "state": "not_installed",
            "installed": False,
            "reason": None,
            "observed_at": None,
            "windows": 0,
        }
    try:
        result = quota.collect_antigravity_quota(
            now, use_cache=False, save_cache=False)
    except Exception:
        result = {"kind": "none", "reason": "agy_cli_error", "windows": []}
    if isinstance(result, dict) and result.get("kind") == "official" and result.get("windows"):
        return {
            "state": "available",
            "installed": True,
            "reason": None,
            "observed_at": result.get("observed_at"),
            "windows": len(result.get("windows") or []),
        }
    reason = (result.get("reason") if isinstance(result, dict) else None) or "agy_cli_unavailable"
    return {
        "state": "installed_unreadable",
        "installed": True,
        "reason": reason,
        "observed_at": None,
        "windows": 0,
    }


_CATALOG_STATUS_TEXT = {
    "en": {
        "cached": "Pricing catalog: cached ({total:,} models, updated {updated_at})",
        "missing": "Pricing catalog: not cached — run `tokens pricing update` to fetch public rates for unpriced models",
    },
    "zh": {
        "cached": "公开价目表：已缓存（{total:,} 个模型，更新于 {updated_at}）",
        "missing": "公开价目表：未缓存 — 可运行 `tokens pricing update` 获取未定价模型的公开参考价",
    },
}


def pricing_catalog_status():
    """Read-only summary of local ``pricing-catalog-v1.json`` (zero network)."""
    summary = pricing_catalog.status_summary(cache_dir=config.CACHE_DIR)
    return {
        "cached": bool(summary["exists"]),
        "updated_at": summary["updated_at"],
        "total_count": int(summary["total_count"]),
        "sources": list(summary["sources"]),
    }


PRICING_OVERRIDES_MAX_MODELS = 10

_OVERRIDES_STATUS_TEXT = {
    "en": {
        "none": "Pricing overrides: none (run 'tokens pricing override set <model> --free' for custom/free models)",
        "active": "Pricing overrides: {count} active ({free} free) — {models}",
        "active_more": "Pricing overrides: {count} active ({free} free) — {models} (+{more} more)",
        "corrupt": "Pricing overrides: corrupt file detected (run 'tokens pricing override list' to inspect or 'tokens pricing override clear' to reset)",
        "corrupt_partial": "Pricing overrides: {count} active ({free} free, warning: corrupt entries ignored) — {models}",
        "corrupt_partial_more": "Pricing overrides: {count} active ({free} free, warning: corrupt entries ignored) — {models} (+{more} more)",
    },
    "zh": {
        "none": "自定义价格覆盖：无（可用 'tokens pricing override set <model> --free' 为自定义/免费模型设置）",
        "active": "自定义价格覆盖：{count} 个生效（{free} 个免费）— {models}",
        "active_more": "自定义价格覆盖：{count} 个生效（{free} 个免费）— {models}（另 {more} 个）",
        "corrupt": "自定义价格覆盖：检测到损坏文件（请运行 'tokens pricing override list' 检查或 'tokens pricing override clear' 重置）",
        "corrupt_partial": "自定义价格覆盖：{count} 个生效（{free} 个免费，警告：已忽略损坏条目）— {models}",
        "corrupt_partial_more": "自定义价格覆盖：{count} 个生效（{free} 个免费，警告：已忽略损坏条目）— {models}（另 {more} 个）",
    },
}


def _sanitize_override_model(name):
    if not isinstance(name, str):
        return ""
    cleaned = pricing_overrides._CONTROL_RE.sub("", name).strip()
    return cleaned[:pricing_overrides.MAX_MODEL_LEN]


def pricing_overrides_status():
    """Read-only summary of local ``pricing-overrides-v1.json`` (zero network, no paths)."""
    store, warning = pricing_overrides.load_overrides_with_warning()
    raw_overrides = store.get("overrides") if isinstance(store, dict) else None
    overrides = raw_overrides if isinstance(raw_overrides, dict) else {}
    models = []
    free_count = 0
    for raw_model, spec in sorted(overrides.items()):
        clean_name = _sanitize_override_model(raw_model)
        if not clean_name:
            continue
        models.append(clean_name)
        if isinstance(spec, dict) and spec.get("free") is True:
            free_count += 1
    count = len(models)
    return {
        "configured": count > 0,
        "count": count,
        "free_count": free_count,
        "corrupt": warning is not None,
        "models": models[:PRICING_OVERRIDES_MAX_MODELS],
    }


def _format_pricing_overrides_line(state, lang="en"):
    text = _OVERRIDES_STATUS_TEXT.get(lang, _OVERRIDES_STATUS_TEXT["en"])
    count = int(state.get("count") or 0)
    free_count = int(state.get("free_count") or 0)
    corrupt = bool(state.get("corrupt"))
    models = [
        cleaned
        for m in (state.get("models") or ())
        if (cleaned := _sanitize_override_model(m))
    ][:PRICING_OVERRIDES_MAX_MODELS]
    if corrupt and count == 0:
        return text["corrupt"]
    if count == 0:
        return text["none"]
    joined = ", ".join(models)
    more = max(0, count - len(models))
    if corrupt:
        key = "corrupt_partial_more" if more else "corrupt_partial"
    else:
        key = "active_more" if more else "active"
    return text[key].format(count=count, free=free_count, models=joined, more=more)


_BUDGET_STATUS_TEXT = {
    "en": {
        "label": "Budget",
        "not_configured": "not configured (run `tokens budget set --monthly 50`)",
        "invalid": "invalid config (fix or run `tokens budget clear`)",
        "monthly": "${amount:,.2f}/mo",
        "daily": "${amount:,.2f}/day",
        "sep": ", ",
        "colon": ": ",
    },
    "zh": {
        "label": "预算",
        "not_configured": "未配置（可运行 `tokens budget set --monthly 50` 设置）",
        "invalid": "配置无效（请修复或运行 `tokens budget clear` 重置）",
        "monthly": "${amount:,.2f}/月",
        "daily": "${amount:,.2f}/天",
        "sep": "，",
        "colon": "：",
    },
}


def budget_status():
    """Read-only summary of local ``budget-v1.json`` (zero network, never writes)."""
    path = budget_cli.budget_config_path(cache_dir=config.CACHE_DIR)
    if not os.path.lexists(path):
        return {
            "configured": False,
            "invalid": False,
            "monthly_usd": None,
            "daily_usd": None,
            "warn_percent": None,
        }
    cfg = budget_cli.load_budget(cache_dir=config.CACHE_DIR)
    if cfg is None:
        return {
            "configured": False,
            "invalid": True,
            "monthly_usd": None,
            "daily_usd": None,
            "warn_percent": None,
        }
    return {
        "configured": True,
        "invalid": False,
        "monthly_usd": cfg["monthly_usd"],
        "daily_usd": cfg["daily_usd"],
        "warn_percent": cfg["warn_percent"],
    }


def _format_budget_line(state, lang="en"):
    text = _BUDGET_STATUS_TEXT.get(lang, _BUDGET_STATUS_TEXT["en"])
    if state.get("invalid"):
        return f"{text['label']}{text['colon']}{text['invalid']}"
    if not state.get("configured"):
        return f"{text['label']}{text['colon']}{text['not_configured']}"
    parts = []
    if state.get("monthly_usd") is not None:
        parts.append(text["monthly"].format(amount=float(state["monthly_usd"])))
    if state.get("daily_usd") is not None:
        parts.append(text["daily"].format(amount=float(state["daily_usd"])))
    return f"{text['label']}{text['colon']}{text['sep'].join(parts)}"


_MCP_STATUS_TEXT = {
    "en": {
        "label": "MCP server",
        "clients": {"claude": "Claude Code", "cursor": "Cursor"},
        "setups": {"claude": "tokens setup mcp-claude", "cursor": "tokens setup mcp-cursor"},
        "states": {
            "configured": "configured",
            "external": "external",
            "not_configured": "not configured",
            "invalid_json": "invalid JSON",
        },
        "configured_both": "configured for Claude Code, Cursor",
        "configured_one": "configured for {client} (run `{setup}` for {other})",
        "configured_one_issue": "configured for {client} ({other}: {other_state})",
        "none_clean": "not configured — run `tokens setup mcp-claude` or `tokens setup mcp-cursor`",
        "none_issues": "{details} — run `tokens setup mcp-claude` or `tokens setup mcp-cursor`",
        "sep": "; ",
        "colon": ": ",
    },
    "zh": {
        "label": "MCP 服务",
        "clients": {"claude": "Claude Code", "cursor": "Cursor"},
        "setups": {"claude": "tokens setup mcp-claude", "cursor": "tokens setup mcp-cursor"},
        "states": {
            "configured": "已配置",
            "external": "外部管理",
            "not_configured": "未配置",
            "invalid_json": "JSON 无效",
        },
        "configured_both": "已配置 Claude Code、Cursor",
        "configured_one": "已配置 {client}（{other} 可运行 `{setup}`）",
        "configured_one_issue": "已配置 {client}（{other}：{other_state}）",
        "none_clean": "未配置 — 可运行 `tokens setup mcp-claude` 或 `tokens setup mcp-cursor`",
        "none_issues": "{details} — 可运行 `tokens setup mcp-claude` 或 `tokens setup mcp-cursor`",
        "sep": "；",
        "colon": "：",
    },
}


def _mcp_client_status(path):
    """Inspect a client MCP config read-only; return status enum only (zero secrets)."""
    exists, data, _mode, err_state, _err_detail = setup_cli._read_json_file(path)
    if not exists:
        return "not_configured"
    if err_state is not None:
        return "invalid_json"
    if "mcpServers" not in data:
        return "not_configured"
    servers = data.get("mcpServers")
    if not isinstance(servers, dict):
        return "invalid_json"
    if setup_cli.MCP_SERVER_NAME not in servers:
        return "not_configured"
    entry = servers.get(setup_cli.MCP_SERVER_NAME)
    return "configured" if setup_cli.is_tokens_managed_mcp_entry(entry) else "external"


def mcp_integrations_status():
    """Read-only MCP server registration status for Claude Code and Cursor.

    Never returns sibling server names, commands, env vars, headers, tokens, or
    config file paths.
    """
    return {
        "claude": _mcp_client_status(setup_cli.claude_mcp_config_path()),
        "cursor": _mcp_client_status(setup_cli.cursor_mcp_config_path()),
    }


def _format_mcp_line(state, lang="en"):
    text = _MCP_STATUS_TEXT.get(lang, _MCP_STATUS_TEXT["en"])
    claude = state.get("claude", "not_configured")
    cursor = state.get("cursor", "not_configured")
    if claude == "configured" and cursor == "configured":
        body = text["configured_both"]
    elif claude == "configured":
        if cursor == "not_configured":
            body = text["configured_one"].format(
                client=text["clients"]["claude"],
                other=text["clients"]["cursor"],
                setup=text["setups"]["cursor"],
            )
        else:
            body = text["configured_one_issue"].format(
                client=text["clients"]["claude"],
                other=text["clients"]["cursor"],
                other_state=text["states"].get(cursor, cursor),
            )
    elif cursor == "configured":
        if claude == "not_configured":
            body = text["configured_one"].format(
                client=text["clients"]["cursor"],
                other=text["clients"]["claude"],
                setup=text["setups"]["claude"],
            )
        else:
            body = text["configured_one_issue"].format(
                client=text["clients"]["cursor"],
                other=text["clients"]["claude"],
                other_state=text["states"].get(claude, claude),
            )
    elif claude == "not_configured" and cursor == "not_configured":
        body = text["none_clean"]
    else:
        details = text["sep"].join(
            f"{text['clients'][name]}{text['colon']}{text['states'].get(val, val)}"
            for name, val in (("claude", claude), ("cursor", cursor))
            if val != "not_configured"
        )
        body = text["none_issues"].format(details=details)
    return f"{text['label']}{text['colon']}{body}"


_CLINE_EDITOR_LABELS = {
    "Code": "VS Code",
    "Code - Insiders": "VS Code Insiders",
    "Cursor": "Cursor",
    "Windsurf": "Windsurf",
    "VSCodium": "VSCodium",
}

_CLINE_EXTENSION_LABELS = {
    "saoudrizwan.claude-dev": "Cline",
    "rooveterinaryinc.roo-cline": "Roo Code",
    "kilocode.kilo-code": "Kilo Code",
}

_CLINE_EDITOR_LOOKUP = {k.lower(): _CLINE_EDITOR_LABELS[k] for k in config.CLINE_EDITOR_DIRS}
_CLINE_EXTENSION_LOOKUP = {k.lower(): _CLINE_EXTENSION_LABELS[k] for k in config.CLINE_EXTENSION_IDS}

_CLINE_EDITORS_TEXT = {
    "en": {
        "label": "Cline editors",
        "none": "none detected ({detected}/{total} across {editors} editors × {exts} extensions)",
        "custom_only": "{custom} custom root(s) detected",
        "custom_extra": "+{custom} custom",
        "summary": "{items} ({detected}/{total} roots)",
        "summary_custom": "{items} ({detected} roots)",
        "pair": "{editor} ({exts})",
        "sep": ", ",
        "ext_sep": ", ",
        "colon": ": ",
    },
    "zh": {
        "label": "Cline 编辑器",
        "none": "未检测到（支持 {editors} 款编辑器 × {exts} 款扩展，{detected}/{total}）",
        "custom_only": "检测到 {custom} 个自定义目录",
        "custom_extra": "另 {custom} 个自定义目录",
        "summary": "{items}（{detected}/{total} 个目录）",
        "summary_custom": "{items}（共 {detected} 个目录）",
        "pair": "{editor}（{exts}）",
        "sep": "，",
        "ext_sep": "、",
        "colon": "：",
    },
}


def _classify_cline_root(path):
    """Return ``(editor_label, extension_label)`` for a standard globalStorage root."""
    normalized = path.replace("\\", "/").rstrip("/")
    parts = [part for part in normalized.split("/") if part]
    if len(parts) < 5 or parts[-1].lower() != "tasks":
        return None
    ext_label = _CLINE_EXTENSION_LOOKUP.get(parts[-2].lower())
    if ext_label is None:
        return None
    if parts[-3].lower() != "globalstorage" or parts[-4].lower() != "user":
        return None
    editor_label = _CLINE_EDITOR_LOOKUP.get(parts[-5].lower())
    if editor_label is None:
        return None
    return editor_label, ext_label


def cline_editors_status():
    """Read-only breakdown of existing Cline-family editor/extension task roots.

    Returns counts and canonical editor/extension labels only — never raw paths.
    """
    by_editor = {_CLINE_EDITOR_LABELS[key]: [] for key in config.CLINE_EDITOR_DIRS}
    detected = []
    seen_pairs = set()
    detected_roots = 0
    custom_roots = 0
    for root in cline_usage._get_roots():
        if not os.path.isdir(root):
            continue
        detected_roots += 1
        match = _classify_cline_root(root)
        if match is None:
            custom_roots += 1
            continue
        if match in seen_pairs:
            continue
        seen_pairs.add(match)
        editor_label, ext_label = match
        by_editor[editor_label].append(ext_label)
        detected.append({"editor": editor_label, "extension": ext_label})
    return {
        "supported_editors": len(config.CLINE_EDITOR_DIRS),
        "supported_extensions": len(config.CLINE_EXTENSION_IDS),
        "detected_roots": detected_roots,
        "custom_roots": custom_roots,
        "detected": detected,
        "by_editor": by_editor,
    }


def _format_cline_editors_line(state, lang="en"):
    text = _CLINE_EDITORS_TEXT.get(lang, _CLINE_EDITORS_TEXT["en"])
    editors_count = int(state.get("supported_editors") or len(config.CLINE_EDITOR_DIRS))
    exts_count = int(state.get("supported_extensions") or len(config.CLINE_EXTENSION_IDS))
    total_slots = editors_count * exts_count
    detected_roots = int(state.get("detected_roots") or 0)
    custom_roots = int(state.get("custom_roots") or 0)
    by_editor = state.get("by_editor") or {}
    groups = [
        text["pair"].format(editor=editor, exts=text["ext_sep"].join(exts))
        for editor, exts in by_editor.items()
        if exts
    ]
    if not groups and not custom_roots:
        body = text["none"].format(
            detected=detected_roots, total=total_slots,
            editors=editors_count, exts=exts_count,
        )
    elif not groups:
        body = text["custom_only"].format(custom=custom_roots)
    elif custom_roots:
        items = text["sep"].join(groups + [text["custom_extra"].format(custom=custom_roots)])
        body = text["summary_custom"].format(items=items, detected=detected_roots)
    else:
        items = text["sep"].join(groups)
        body = text["summary"].format(items=items, detected=detected_roots, total=total_slots)
    return f"{text['label']}{text['colon']}{body}"


def collect(sources=None):
    selected = list(sources) if sources is not None else list(readers.SOURCES)
    source_rows = []
    for source in selected:
        files_fn, _ = readers.SOURCES[source]
        entry = source_registry.BY_NAME[source]
        error = None
        try:
            files = files_fn()
        except readers.CollectionIncompleteError as exc:
            files, error = [], exc.reason
        except OSError:
            files, error = [], "discovery_failed"
        readable = sum(os.path.isfile(path) and os.access(path, os.R_OK) for path in files)
        exists, _source_readable, source_roots = source_registry.source_presence(entry)
        root = _active_root(entry, source_roots)
        source_rows.append({
            "source": source,
            "root": root,
            "roots": list(source_roots),
            "exists": exists,
            "files": len(files),
            "readable": readable,
            **({"error": error} if error else {}),
            **({"archive_exists": os.path.isdir(config.CODEX_ARCHIVED_SESSIONS),
                "compressed_files": sum(path.endswith(".zst") for path in files),
                "decompressor_available": bool(shutil.which("zstd"))}
               if source == "codex" else {}),
        })
    return {
        "timezone": config.timezone_name(),
        "output": config.OUT_DIR,
        "output_parent_writable": _parent_writable(config.OUT_DIR),
        "cache": config.CACHE_FILE,
        "cache_parent_writable": _parent_writable(config.CACHE_FILE),
        "alerts": alerts.doctor_status(),
        "budget": budget_status(),
        "pricing_catalog": pricing_catalog_status(),
        "pricing_overrides": pricing_overrides_status(),
        "claude_quota_signal": claude_quota_signal(),
        "antigravity_quota_signal": antigravity_quota_signal(),
        "mcp_integrations": mcp_integrations_status(),
        "cline_editors": cline_editors_status(),
        "sources": source_rows,
        "discovery": _discovery_rows(),
    }


def _discovery_rows():
    rows = []
    for source in source_registry.SOURCES:
        exists, readable, roots = source_registry.source_presence(source)
        root = _active_root(source, roots)
        files = 0
        if exists:
            try:
                files = len(source.files())
            except (readers.CollectionIncompleteError, OSError):
                files = 0
        rows.append({
            "source": source.name,
            "label": source.label,
            "root": root,
            "roots": list(roots),
            "exists": exists,
            "readable": readable,
            "files": files,
        })
    return rows


def collect_models(sources=None, since=None, until=None, use_cache=True):
    """Group model attribution for Claude and, when enabled, OpenCode.

    Uses the normal reader entry point so the existing cache, completeness
    checks, and timezone semantics apply. Only aggregated fields are returned;
    cwd, session ids, message bodies, and project labels never leave the
    reader. The default selection stays Claude-only.
    """
    selected = (list(sources) if sources is not None
                else [source.name for source in source_registry.SOURCES])
    enabled = {source: source in selected for source in _MODEL_SOURCES}
    records = readers.read_all(sources=selected, use_cache=use_cache) if selected else []

    claude = ([record for record in records
               if isinstance(record, dict) and record.get("source") == "claude"]
              if enabled["claude"] else [])
    opencode = ([record for record in records
                 if isinstance(record, dict) and record.get("source") == "opencode"]
                if enabled["opencode"] else [])
    opencode_produced = len(opencode)
    if since or until:
        claude = aggregate.filter_range(claude, since=since, until=until)
        opencode = aggregate.filter_range(opencode, since=since, until=until)

    groups = {}
    for record in claude:
        model = record.get("model")
        request = record.get("request_model", model)
        day = record.get("date")
        if not isinstance(request, str) or not isinstance(model, str) or not isinstance(day, str):
            continue
        _add_group(groups, "claude", request, model, day,
                   record.get("total", 0), _basis(request, model))
    for record in opencode:
        model = record.get("model")
        day = record.get("date")
        if not isinstance(model, str) or not isinstance(day, str):
            continue
        _add_group(groups, "opencode", OPENCODE_REQUEST, model, day,
                   record.get("total", 0), BASIS_OPENCODE_LOGGED)

    source_rank = {source: index for index, source in enumerate(_MODEL_SOURCES)}
    rows = sorted(groups.values(),
                  key=lambda row: (source_rank.get(row["source"], len(source_rank)),
                                   -row["tokens"], row["model"], row["request"]))

    source_totals = {}
    for source in _MODEL_SOURCES:
        if not enabled[source]:
            continue
        source_rows = [row for row in rows if row["source"] == source]
        source_totals[source] = {
            "groups": len(source_rows),
            "records": sum(row["records"] for row in source_rows),
            "tokens": sum(row["tokens"] for row in source_rows),
        }

    report = {
        "timezone": config.timezone_name(),
        "since": since,
        "until": until,
        "sources": selected,
        "router": {
            "path": config.CCR_ROUTER_FILE,
            "exists": os.path.isfile(config.CCR_ROUTER_FILE),
            "rules": [[needle, backend] for needle, backend in readers._ccr_rules()],
        },
        "totals": {
            "groups": len(rows),
            "records": sum(row["records"] for row in rows),
            "tokens": sum(row["tokens"] for row in rows),
        },
        "source_totals": source_totals,
        "groups": rows,
    }
    if enabled["opencode"]:
        report["opencode_health"] = _opencode_health(config.OPENCODE_DB, opencode_produced)
    return report


def collect_pricing_coverage(sources=None, days=PRICING_WINDOW_DAYS,
                             use_cache=True, now=None, records=None):
    """Price coverage for the last ``days`` days, in the user's timezone.

    Uses the normal reader entry point (aggregated records only) and the same
    price table and per-record decision as the cost ledger, so "unpriced" here
    means exactly what it means on the dashboard and in `tokens outcomes`.
    """
    selected = (list(sources) if sources is not None
                else [source.name for source in source_registry.SOURCES])
    if records is None:
        records = readers.read_all(sources=selected, use_cache=use_cache) if selected else []
    today = (now or datetime.now(config.TZ)).date()
    since = (today - timedelta(days=max(1, days) - 1)).isoformat()
    until = today.isoformat()
    rates_table = outcomes._reference_rates()

    per_source = {}
    unpriced_models = {}
    for record in records:
        if not isinstance(record, dict):
            continue
        source, day = record.get("source"), record.get("date")
        if not isinstance(source, str) or not isinstance(day, str):
            continue
        if day < since or day > until:
            continue
        total = record.get("total")
        if isinstance(total, bool) or not isinstance(total, int) or total < 0:
            continue
        bucket = per_source.get(source)
        if bucket is None:
            bucket = per_source[source] = {
                "source": source,
                "label": _source_label(source),
                "tokens": 0, "priced_tokens": 0, "unpriced_tokens": 0,
                "calls": 0, "unpriced_calls": 0,
            }
        bucket["tokens"] += total
        bucket["calls"] += 1
        _parts, rates = outcomes._model_rates(record, rates_table)
        if rates is not None:
            bucket["priced_tokens"] += total
            continue
        bucket["unpriced_tokens"] += total
        bucket["unpriced_calls"] += 1
        model = record.get("model")
        model = model if isinstance(model, str) and model else "unknown"
        reason, missing = _pricing_reason(record, rates_table)
        entry = unpriced_models.setdefault((source, model), {
            "source": source,
            "label": bucket["label"],
            "model": model,
            "calls": 0,
            "tokens": 0,
            "first": day,
            "last": day,
            "reason": reason,
            "missing_rates": list(missing),
        })
        entry["calls"] += 1
        entry["tokens"] += total
        entry["first"] = min(entry["first"], day)
        entry["last"] = max(entry["last"], day)
        if reason != REASON_MISSING_RATE:
            entry["missing_rates"] = []
        elif not entry["missing_rates"]:
            entry["missing_rates"] = list(missing)

    source_rows = []
    for source in selected:
        row = per_source.get(source)
        if row is None:
            continue
        row["priced_ratio"] = (row["priced_tokens"] / row["tokens"]) if row["tokens"] else 1.0
        source_rows.append(row)
    source_rows.sort(key=lambda row: (-row["tokens"], row["source"]))

    ranked = sorted(unpriced_models.values(),
                    key=lambda row: (-row["tokens"], row["source"], row["model"]))
    totals = {
        "tokens": sum(row["tokens"] for row in source_rows),
        "priced_tokens": sum(row["priced_tokens"] for row in source_rows),
        "unpriced_tokens": sum(row["unpriced_tokens"] for row in source_rows),
        "calls": sum(row["calls"] for row in source_rows),
        "unpriced_calls": sum(row["unpriced_calls"] for row in source_rows),
    }
    totals["priced_ratio"] = (totals["priced_tokens"] / totals["tokens"]
                              if totals["tokens"] else 1.0)
    return {
        "days": days,
        "since": since,
        "until": until,
        "timezone": config.timezone_name(),
        "totals": totals,
        "sources": source_rows,
        "unpriced_model_count": len(ranked),
        "unpriced_models": ranked[:PRICING_TOP_MODELS],
    }


def _empty_attribution_bucket():
    return {
        "sessions": 0,
        "tokens": 0,
        "cost": Decimal(0),
        "in_repo": {"sessions": 0, "tokens": 0, "cost": Decimal(0)},
        "cwd_only": {"sessions": 0, "tokens": 0, "cost": Decimal(0)},
        "no_cwd": {"sessions": 0, "tokens": 0, "cost": Decimal(0)},
        "undetermined": {"sessions": 0, "tokens": 0, "cost": Decimal(0)},
    }


def _finalize_attribution_bucket(bucket):
    in_repo = bucket["in_repo"]
    cwd_only = bucket["cwd_only"]
    no_cwd = bucket["no_cwd"]
    undetermined = bucket["undetermined"]
    attributed_sessions = in_repo["sessions"] + cwd_only["sessions"]
    attributed_tokens = in_repo["tokens"] + cwd_only["tokens"]
    attributed_cost = in_repo["cost"] + cwd_only["cost"]
    total_sessions = bucket["sessions"]
    total_tokens = bucket["tokens"]
    total_cost = bucket["cost"]
    if total_tokens > 0:
        attributed_ratio = attributed_tokens / total_tokens
    elif total_sessions > 0:
        attributed_ratio = attributed_sessions / total_sessions
    else:
        attributed_ratio = 1.0
    attributed_session_ratio = (
        attributed_sessions / total_sessions if total_sessions > 0 else 1.0
    )
    attributed_cost_ratio = (
        float(attributed_cost / total_cost) if total_cost > 0 else None
    )
    return {
        "sessions": total_sessions,
        "tokens": total_tokens,
        "cost": outcomes._money(total_cost),
        "in_repo": {
            "sessions": in_repo["sessions"],
            "tokens": in_repo["tokens"],
            "cost": outcomes._money(in_repo["cost"]),
        },
        "cwd_only": {
            "sessions": cwd_only["sessions"],
            "tokens": cwd_only["tokens"],
            "cost": outcomes._money(cwd_only["cost"]),
        },
        "no_cwd": {
            "sessions": no_cwd["sessions"],
            "tokens": no_cwd["tokens"],
            "cost": outcomes._money(no_cwd["cost"]),
        },
        "undetermined": {
            "sessions": undetermined["sessions"],
            "tokens": undetermined["tokens"],
            "cost": outcomes._money(undetermined["cost"]),
        },
        "attributed": {
            "sessions": attributed_sessions,
            "tokens": attributed_tokens,
            "cost": outcomes._money(attributed_cost),
        },
        "attributed_ratio": attributed_ratio,
        "attributed_session_ratio": attributed_session_ratio,
        "attributed_cost_ratio": attributed_cost_ratio,
    }


def _sessionless_windows(records, rates_table):
    """Group records without a `session` field (such as Codex native_session).

    Uses the same model canonicalization and reference rate math as
    `outcomes.session_windows`, so sources whose reader leaves `session` empty
    still report their attribution gap instead of disappearing.
    """
    groups = {}
    for record in records:
        source = record.get("source") or "unknown"
        native = record.get("native_session")
        if isinstance(native, str) and native:
            key = ("native", source, native)
        else:
            key = ("fallback", source, record.get("date") or "", record.get("cwd") or "")
        total = record.get("total", 0) or 0
        window = groups.get(key)
        if window is None:
            window = groups[key] = {
                "tokens": 0, "cwds": {}, "models": {}, "source_tokens": {},
                "priced": {},
            }
        window["tokens"] += total
        cwd = record.get("cwd")
        if cwd:
            window["cwds"][cwd] = window["cwds"].get(cwd, 0) + total
        window["source_tokens"][source] = window["source_tokens"].get(source, 0) + total
        model = outcomes.canonical_model_name(record.get("model"))
        if model:
            window["models"][model] = window["models"].get(model, 0) + total
        parts, rates = outcomes._model_rates(record, rates_table)
        if parts is None:
            continue
        pkey = (source, model)
        bucket = window["priced"].get(pkey)
        if bucket is None:
            bucket = window["priced"][pkey] = [Decimal(0)] * len(parts)
        for index, (part, rate) in enumerate(zip(parts, rates)):
            if rate is not None and part:
                bucket[index] += Decimal(part) * rate
    for window in groups.values():
        window["cwd"] = (max(window["cwds"], key=window["cwds"].get)
                         if window["cwds"] else None)
        model_costs = {}
        source_costs = {}
        for (source, model), bucket in window["priced"].items():
            amount = sum(bucket) / Decimal(1_000_000)
            model_costs[model] = model_costs.get(model, Decimal(0)) + amount
            source_costs[source] = source_costs.get(source, Decimal(0)) + amount
        window["model_costs"] = model_costs
        window["source_costs"] = source_costs
        window["cost"] = sum(model_costs.values(), Decimal(0))
        del window["priced"]
    return groups


def collect_attribution_coverage(
    sources=None,
    days=ATTRIBUTION_WINDOW_DAYS,
    use_cache=True,
    now=None,
    records=None,
    repo_budget=ATTRIBUTION_REPO_BUDGET,
    repo_timeout=ATTRIBUTION_REPO_TIMEOUT_SECONDS,
):
    """Project attribution coverage for the last ``days`` days in user timezone.

    Reuses `outcomes.session_windows` and `outcomes.repo_root` (plus its cache)
    so repository decisions match `tokens outcomes`. Cold repo lookups are
    bounded by ``repo_budget`` and ``repo_timeout``; sessions whose repository
    cannot be determined within those limits are counted under ``undetermined``
    instead of stalling.
    """
    selected = (list(sources) if sources is not None
                else [source.name for source in source_registry.SOURCES])
    selected_set = set(selected)
    if records is None:
        records = readers.read_all(sources=selected, use_cache=use_cache) if selected else []
    today = (now or datetime.now(config.TZ)).date()
    since = (today - timedelta(days=max(1, days) - 1)).isoformat()
    until = today.isoformat()
    rates_table = outcomes._reference_rates()

    session_records = []
    sessionless_records = []
    for record in records:
        if not isinstance(record, dict):
            continue
        source, day = record.get("source"), record.get("date")
        if not isinstance(source, str) or not isinstance(day, str):
            continue
        if source not in selected_set:
            continue
        if day < since or day > until:
            continue
        total = record.get("total")
        if isinstance(total, bool) or not isinstance(total, int) or total < 0:
            continue
        if record.get("session"):
            session_records.append(record)
        else:
            sessionless_records.append(record)

    entries = []
    if session_records:
        windows = outcomes.session_windows(session_records, rates_table=rates_table)
        for sid, window in windows.items():
            entries.append((("session", sid), window, sid))
    if sessionless_records:
        windows = _sessionless_windows(sessionless_records, rates_table)
        for key, window in windows.items():
            entries.append((key, window, None))

    # Resolve highest-token sessions first so any budget cap keeps the largest
    # usage buckets classified deterministically.
    entries.sort(key=lambda item: (-item[1]["tokens"], item[0]))

    deadline = (time.monotonic() + repo_timeout
                if repo_timeout is not None else None)
    max_lookups = max(0, repo_budget) if repo_budget is not None else None
    lookups = 0
    resolved_cwds = {}
    resolved_non_opencode_cwds = {}
    undetermined_reasons = {"repo_timeout": 0, "repo_budget_exceeded": 0}

    def _resolve_repo(cwd, sid, is_opencode):
        nonlocal lookups
        if cwd is None:
            if not is_opencode or not sid:
                return None, None
            in_cache = (None, sid) in outcomes._OPENCODE_REPO_CACHE
            if not in_cache:
                if deadline is not None and time.monotonic() >= deadline:
                    return None, "repo_timeout"
                if max_lookups is not None and lookups >= max_lookups:
                    return None, "repo_budget_exceeded"
                lookups += 1
            try:
                return outcomes.repo_root(None, sid), None
            except (subprocess.TimeoutExpired, TimeoutError):
                return None, "repo_timeout"

        if cwd in resolved_cwds:
            return resolved_cwds[cwd], None
        if not is_opencode and cwd in resolved_non_opencode_cwds:
            return resolved_non_opencode_cwds[cwd], None

        if (cwd, sid) in outcomes._REPO_CACHE:
            effective_sid = sid
            in_cache = True
        else:
            effective_sid = sid if is_opencode else None
            in_cache = (
                (cwd, effective_sid) in outcomes._REPO_CACHE
                or (effective_sid is None and cwd in outcomes._REPO_CACHE)
            )
        if not in_cache:
            if deadline is not None and time.monotonic() >= deadline:
                return None, "repo_timeout"
            if max_lookups is not None and lookups >= max_lookups:
                return None, "repo_budget_exceeded"
            lookups += 1
        try:
            repo = outcomes.repo_root(cwd, effective_sid)
        except (subprocess.TimeoutExpired, TimeoutError):
            return None, "repo_timeout"
        if repo is not None:
            resolved_cwds[cwd] = repo
        elif not is_opencode:
            resolved_non_opencode_cwds[cwd] = None
        return repo, None

    per_source = {}
    totals_raw = _empty_attribution_bucket()
    no_cwd_models = {}

    for _key, window, lookup_sid in entries:
        cwd = window.get("cwd")
        window_sources = sorted(set(window["source_tokens"]) | set(window["source_costs"]))
        is_opencode = "opencode" in window_sources
        repo, undetermined_reason = _resolve_repo(cwd, lookup_sid, is_opencode)
        if undetermined_reason is not None:
            category = "undetermined"
            undetermined_reasons[undetermined_reason] += 1
        elif repo:
            category = "in_repo"
        elif cwd:
            category = "cwd_only"
        else:
            category = "no_cwd"

        totals_raw["sessions"] += 1
        totals_raw["tokens"] += window["tokens"]
        totals_raw["cost"] += window["cost"]
        totals_raw[category]["sessions"] += 1
        totals_raw[category]["tokens"] += window["tokens"]
        totals_raw[category]["cost"] += window["cost"]

        for source in window_sources:
            if source not in selected_set:
                continue
            bucket = per_source.get(source)
            if bucket is None:
                bucket = per_source[source] = _empty_attribution_bucket()
            src_tokens = window["source_tokens"].get(source, 0)
            src_cost = window["source_costs"].get(source, Decimal(0))
            bucket["sessions"] += 1
            bucket["tokens"] += src_tokens
            bucket["cost"] += src_cost
            bucket[category]["sessions"] += 1
            bucket[category]["tokens"] += src_tokens
            bucket[category]["cost"] += src_cost

        if category == "no_cwd":
            models = set(window["models"]) | set(window["model_costs"])
            for model in models:
                model_name = model if isinstance(model, str) and model else "unknown"
                entry = no_cwd_models.get(model_name)
                if entry is None:
                    entry = no_cwd_models[model_name] = {
                        "model": model_name,
                        "sessions": 0,
                        "tokens": 0,
                        "cost": Decimal(0),
                        "sources": set(),
                    }
                entry["sessions"] += 1
                entry["tokens"] += window["models"].get(model, 0)
                entry["cost"] += window["model_costs"].get(model, Decimal(0))
                entry["sources"].update(s for s in window_sources if s in selected_set)

    source_rows = []
    for source in selected:
        bucket = per_source.get(source)
        if bucket is None:
            continue
        row = {
            "source": source,
            "label": _source_label(source),
            **_finalize_attribution_bucket(bucket),
        }
        source_rows.append(row)
    source_rows.sort(key=lambda row: (-row["tokens"], row["source"]))

    ranked_models = sorted(
        no_cwd_models.values(),
        key=lambda row: (-row["cost"], -row["tokens"], row["model"]),
    )
    top_models = [
        {
            "model": row["model"],
            "sessions": row["sessions"],
            "tokens": row["tokens"],
            "cost": outcomes._money(row["cost"]),
            "sources": sorted(row["sources"]),
        }
        for row in ranked_models[:ATTRIBUTION_TOP_MODELS]
    ]

    return {
        "days": days,
        "since": since,
        "until": until,
        "timezone": config.timezone_name(),
        "totals": _finalize_attribution_bucket(totals_raw),
        "sources": source_rows,
        "no_cwd_model_count": len(ranked_models),
        "no_cwd_models": top_models,
        "undetermined_reasons": {
            key: count for key, count in undetermined_reasons.items() if count
        },
    }


def _source_label(source):
    registered = source_registry.BY_NAME.get(source)
    return registered.label if registered is not None else source


def _pricing_reason(record, rates_table):
    """Why `_model_rates` refused this record: name, component, or evidence."""
    rates = outcomes._record_rates(record, rates_table)
    if rates is None:
        return REASON_UNKNOWN_MODEL, []
    parts, uncertain = readers.billing_view(record)
    if uncertain:
        return REASON_UNVERIFIABLE, []
    if len(rates) != len(parts):
        return REASON_UNKNOWN_MODEL, []
    missing = [name for name, part, rate in zip(readers.BILLING_COMPONENTS, parts, rates)
               if rate is None and part]
    if missing:
        return REASON_MISSING_RATE, missing
    # Rates cover every used component, so _model_rates would have priced it;
    # keep the fallback explicit instead of guessing.
    return REASON_UNVERIFIABLE, []


def _add_group(groups, source, request, model, day, total, basis):
    group = groups.get((source, request, model))
    if group is None:
        group = groups[(source, request, model)] = {
            "source": source,
            "request": request,
            "model": model,
            "basis": basis,
            "records": 0,
            "tokens": 0,
            "first": day,
            "last": day,
        }
    group["records"] += 1
    group["tokens"] += total
    group["first"] = min(group["first"], day)
    group["last"] = max(group["last"], day)


def _opencode_health(path, records):
    """Count assistant messages and skipped reasons through a read-only query.

    Only aggregate counts are returned. Message bodies are never selected, and
    missing/foreign databases become an explicit status instead of an error.
    """
    health = {
        "path": path,
        "exists": os.path.isfile(path),
        "status": "ok",
        "assistant_messages": 0,
        "invalid_json": 0,
        "no_tokens": 0,
        "records": records,
    }
    if not health["exists"]:
        health["status"] = "missing"
        return health
    connection = None
    try:
        connection = readers._opencode_connect(path)
        row = connection.execute(
            "SELECT COUNT(*), "
            "COALESCE(SUM(CASE WHEN json_valid(data)=0 THEN 1 ELSE 0 END),0), "
            "COALESCE(SUM(CASE WHEN json_valid(data) THEN "
            "CASE WHEN json_type(data,'$.tokens') IS NOT 'object' THEN 1 ELSE 0 END "
            "ELSE 0 END),0) "
            "FROM session_message WHERE type='assistant'"
        ).fetchone()
    except sqlite3.Error as exc:
        message = str(exc).lower()
        if "no such table" in message:
            health["status"] = "missing_table"
        elif "not a database" in message or "encrypted" in message:
            health["status"] = "invalid_database"
        else:
            health["status"] = "unreadable"
        return health
    finally:
        if connection is not None:
            connection.close()
    health["assistant_messages"], health["invalid_json"], health["no_tokens"] = row
    return health


def _basis(request, model):
    """Explain one attribution using the reader's actual precedence."""
    if readers._CCR_HEX_ALIAS_RE.fullmatch(request):
        return BASIS_HEX_ALIAS
    if request == model:
        return BASIS_LOGGED
    if model == readers._native_model_identity(request):
        return BASIS_NATIVE_DIRECT
    return BASIS_ROUTER_RULE


_MODELS_TEXT = {
    "en": {
        "timezone": "Timezone",
        "window": "Window",
        "all_dates": "all dates",
        "router": "Router",
        "rules": "{n} rules",
        "not_found": "not found; no routing rules applied",
        "request": "request → model",
        "basis": "basis",
        "records": "records",
        "tokens": "tokens",
        "span": "first..last",
        "summary": "{groups} groups, {records} records, {tokens} tokens",
        "empty": "No Claude records matched.",
        "empty_source": "No records matched for {source}.",
        "source_header": "{source}:",
        "source_labels": {"claude": "Claude", "opencode": "OpenCode"},
        "opencode_health": (
            "opencode: {messages:,} assistant messages → {records:,} records "
            "(skipped: {no_tokens:,} no tokens, {invalid_json:,} invalid json)"
        ),
        "opencode_missing": "opencode: database not found — {path}",
        "opencode_invalid_database": "opencode: not a SQLite database — {path}",
        "opencode_missing_table": "opencode: missing session_message table — {path}",
        "opencode_unreadable": "opencode: database unreadable — {path}",
    },
    "zh": {
        "timezone": "时区",
        "window": "日期范围",
        "all_dates": "全部日期",
        "router": "路由文件",
        "rules": "{n} 条规则",
        "not_found": "不存在；未应用任何路由规则",
        "request": "请求 → 归属",
        "basis": "依据",
        "records": "记录",
        "tokens": "token",
        "span": "首次..最近",
        "summary": "{groups} 组，{records} 条记录，{tokens} token",
        "empty": "没有匹配的 Claude 记录。",
        "empty_source": "{source} 没有匹配的记录。",
        "source_header": "{source}：",
        "source_labels": {"claude": "Claude", "opencode": "OpenCode"},
        "opencode_health": (
            "opencode：{messages:,} 条 assistant 消息 → {records:,} 条记录"
            "（跳过：{no_tokens:,} 条无 tokens，{invalid_json:,} 条非法 JSON）"
        ),
        "opencode_missing": "opencode：数据库不存在 — {path}",
        "opencode_invalid_database": "opencode：不是 SQLite 数据库 — {path}",
        "opencode_missing_table": "opencode：缺少 session_message 表 — {path}",
        "opencode_unreadable": "opencode：数据库无法读取 — {path}",
    },
}


def print_models(report, lang="en"):
    """Print the attribution table; columns stay obvious in either language."""
    text = _MODELS_TEXT.get(lang, _MODELS_TEXT["en"])
    print("tokens doctor --models")
    print(f"  {text['timezone']}: {report['timezone']}")
    print(f"  {text['window']}: {_window(report, text)}")
    router = report["router"]
    status = (text["rules"].format(n=len(router["rules"]))
              if router["exists"] else text["not_found"])
    print(f"  {text['router']}: {router['path']} ({status})")
    for needle, backend in router["rules"]:
        print(f"    {needle} → {backend}")

    source_totals = report.get("source_totals")
    if not isinstance(source_totals, dict) or not source_totals:
        # Backward-compatible fallback for reports collected before sources.
        source_totals = {"claude": report["totals"]}
    blocks = [source for source in _MODEL_SOURCES if source in source_totals]

    if blocks == ["claude"]:
        # Keep the original single-source layout unchanged.
        print()
        _print_table(report["groups"], text, text["empty"])
        print()
        print("  " + _summary_line(report["totals"], text))
    else:
        for source in blocks:
            label = text["source_labels"].get(source, source)
            rows = [row for row in report["groups"] if row.get("source") == source]
            print()
            print(f"  {text['source_header'].format(source=label)}")
            _print_table(rows, text, text["empty_source"].format(source=label))
            print("  " + _summary_line(source_totals[source], text))
        health = report.get("opencode_health")
        if health is not None:
            print()
            print("  " + _opencode_health_line(health, text))


def _print_table(rows, text, empty_message):
    if not rows:
        print(f"  {empty_message}")
        return
    labels = [f"{row['request']} → {row['model']}" for row in rows]
    request_width = max([_display_width(text["request"])]
                        + [_display_width(label) for label in labels])
    basis_width = max([_display_width(text["basis"])]
                      + [_display_width(row["basis"]) for row in rows])
    records_width = max(_display_width(text["records"]),
                        len(str(max(row["records"] for row in rows))))
    tokens_width = max(_display_width(text["tokens"]),
                       len(str(max(row["tokens"] for row in rows))))
    print(f"  {_pad(text['request'], request_width)}  "
          f"{_pad(text['basis'], basis_width)}  "
          f"{_rpad(text['records'], records_width)}  "
          f"{_rpad(text['tokens'], tokens_width)}  {text['span']}")
    for label, row in zip(labels, rows):
        print(f"  {_pad(label, request_width)}  "
              f"{_pad(row['basis'], basis_width)}  "
              f"{row['records']:>{records_width}}  "
              f"{row['tokens']:>{tokens_width}}  "
              f"{row['first']}..{row['last']}")


def _summary_line(totals, text):
    return text["summary"].format(
        groups=totals["groups"], records=totals["records"],
        tokens=f"{totals['tokens']:,}")


def _opencode_health_line(health, text):
    status = health.get("status")
    if status == "ok":
        return text["opencode_health"].format(
            messages=health["assistant_messages"],
            records=health["records"],
            no_tokens=health["no_tokens"],
            invalid_json=health["invalid_json"],
        )
    key = {
        "missing": "opencode_missing",
        "invalid_database": "opencode_invalid_database",
        "missing_table": "opencode_missing_table",
    }.get(status, "opencode_unreadable")
    return text[key].format(path=health["path"])


def _window(report, text):
    if report["since"] and report["until"]:
        return f"{report['since']}..{report['until']}"
    if report["since"]:
        return f"{report['since']}.."
    if report["until"]:
        return f"..{report['until']}"
    return text["all_dates"]


def _display_width(value):
    return sum(2 if unicodedata.east_asian_width(char) in "WF" else 1 for char in value)


def _pad(value, width):
    return value + " " * max(0, width - _display_width(value))


def _rpad(value, width):
    return " " * max(0, width - _display_width(value)) + value


def _parent_writable(path):
    parent = os.path.abspath(os.path.dirname(path))
    probe = parent
    while not os.path.exists(probe):
        next_probe = os.path.dirname(probe)
        if next_probe == probe:
            return False
        probe = next_probe
    return os.path.isdir(probe) and os.access(probe, os.W_OK)


_COMPONENT_LABELS = {
    "en": {"input": "input", "output": "output", "cache_read": "cache read",
           "cache_write": "cache write", "thoughts": "reasoning"},
    "zh": {"input": "输入", "output": "输出", "cache_read": "缓存读",
           "cache_write": "缓存写", "thoughts": "推理"},
}

_PRICING_TEXT = {
    "en": {
        "title": "Pricing coverage (last {days} days, {since}..{until})",
        "source": "source", "tokens": "tokens", "priced": "priced",
        "unpriced": "unpriced", "share": "priced share",
        "top": "Unpriced models (top {limit} by tokens):",
        "model": "model", "calls": "calls", "span": "first..last",
        "all_priced": "all priced",
        "no_usage": "no usage in this window",
        "reason_unknown_model": "name not in the price table",
        "reason_missing_component": "price table has no rate for: {parts}",
        "reason_unverifiable_billing": "usage evidence is incomplete; cannot price",
        "tip_prices": "Set your own rates in the dashboard under Cost ledger → Set unit prices.",
        "tip_report": "When reporting to the project, the model name alone is enough.",
        "tip_catalog_update": "Run `tokens pricing update` to fetch public reference rates for unpriced models.",
        "more": "… and {n} more unpriced models",
    },
    "zh": {
        "title": "定价覆盖（最近 {days} 天，{since}..{until}）",
        "source": "来源", "tokens": "token", "priced": "已定价",
        "unpriced": "待定价", "share": "已定价占比",
        "top": "待定价模型（按 token 前 {limit} 个）：",
        "model": "模型", "calls": "次调用", "span": "首次..末次",
        "all_priced": "全部已定价",
        "no_usage": "该窗口内没有用量",
        "reason_unknown_model": "名字不在价格表",
        "reason_missing_component": "价格表缺分量：{parts}",
        "reason_unverifiable_billing": "用量证据不完整，无法定价",
        "tip_prices": "可以在看板「费用账本 → 设置单价」里自己填价。",
        "tip_report": "报给项目时，只需要提供模型名。",
        "tip_catalog_update": "可运行 `tokens pricing update` 拉取公开参考价目表以补全待定价模型。",
        "more": "…另有 {n} 个待定价模型未列出",
    },
}


def print_pricing_coverage(coverage, lang="en"):
    """Print the pricing coverage section; one line when everything is priced."""
    text = _PRICING_TEXT.get(lang, _PRICING_TEXT["en"])
    header = text["title"].format(days=coverage["days"], since=coverage["since"],
                                  until=coverage["until"])
    totals = coverage["totals"]
    print()
    if not totals["tokens"]:
        print(f"  {header}: {text['no_usage']}")
        return
    if coverage["unpriced_model_count"] == 0:
        print(f"  {header}: {text['all_priced']}")
        return
    print(f"  {header}:")
    rows = coverage["sources"]
    source_width = max([_display_width(text["source"])]
                       + [_display_width(row["label"]) for row in rows])
    number_widths = [
        max(_display_width(text["tokens"]),
            max(len(f"{row['tokens']:,}") for row in rows)),
        max(_display_width(text["priced"]),
            max(len(f"{row['priced_tokens']:,}") for row in rows)),
        max(_display_width(text["unpriced"]),
            max(len(f"{row['unpriced_tokens']:,}") for row in rows)),
        max(_display_width(text["share"]), len("100.0%")),
    ]
    print(f"    {_pad(text['source'], source_width)}  "
          f"{_rpad(text['tokens'], number_widths[0])}  "
          f"{_rpad(text['priced'], number_widths[1])}  "
          f"{_rpad(text['unpriced'], number_widths[2])}  "
          f"{_rpad(text['share'], number_widths[3])}")
    for row in rows:
        print(f"    {_pad(row['label'], source_width)}  "
              f"{row['tokens']:>{number_widths[0]},}  "
              f"{row['priced_tokens']:>{number_widths[1]},}  "
              f"{row['unpriced_tokens']:>{number_widths[2]},}  "
              f"{row['priced_ratio'] * 100:>{number_widths[3] - 1}.1f}%")
    models = coverage["unpriced_models"]
    print()
    print("  " + text["top"].format(limit=PRICING_TOP_MODELS))
    label_width = max([_display_width(text["source"])]
                      + [_display_width(row["label"]) for row in models])
    model_width = max([_display_width(text["model"])]
                      + [_display_width(row["model"]) for row in models])
    calls_width = max([_display_width(text["calls"])]
                      + [len(str(row["calls"])) for row in models])
    tokens_width = max([_display_width(text["tokens"])]
                       + [len(f"{row['tokens']:,}") for row in models])
    for row in models:
        reason = text["reason_" + row["reason"]]
        if row["reason"] == REASON_MISSING_RATE and row["missing_rates"]:
            parts = ", ".join(_COMPONENT_LABELS.get(lang, _COMPONENT_LABELS["en"])
                              .get(name, name) for name in row["missing_rates"])
            reason = reason.format(parts=parts)
        print(f"    {_pad(row['label'], label_width)}  "
              f"{_pad(row['model'], model_width)}  "
              f"{row['calls']:>{calls_width}} {text['calls']}  "
              f"{row['tokens']:>{tokens_width},} {text['tokens']}  "
              f"{row['first']}..{row['last']}  {reason}")
    hidden = coverage["unpriced_model_count"] - len(models)
    if hidden > 0:
        print("    " + text["more"].format(n=hidden))
    print()
    print("  " + text["tip_prices"])
    if not pricing_catalog_status()["cached"]:
        print("  " + text["tip_catalog_update"])
    print("  " + text["tip_report"])


_ATTRIBUTION_TEXT = {
    "en": {
        "title": "Attribution coverage (last {days} days, {since}..{until})",
        "no_usage": "no usage in this window",
        "source": "source",
        "attributed": "attributed",
        "category": "category",
        "sessions": "sessions",
        "tokens": "tokens",
        "spend": "est. spend",
        "cat_in_repo": "in git repo",
        "cat_cwd_only": "cwd only",
        "cat_no_cwd": "no cwd",
        "cat_undetermined": "undetermined",
        "top_no_cwd": "Top no-cwd models by spend (top {limit}):",
        "model": "model",
        "sessions_unit": "sessions",
        "tokens_unit": "tokens",
        "undetermined_note": "Undetermined sessions: {count} ({reasons})",
        "reason_repo_timeout": "repo lookup timeout: {n}",
        "reason_repo_budget_exceeded": "repo lookup budget exceeded: {n}",
        "reason_sep": ", ",
        "tip_roots": "Set TOKENS_PROJECT_ROOTS to group non-git directories under your project roots.",
    },
    "zh": {
        "title": "归属覆盖（最近 {days} 天，{since}..{until}）",
        "no_usage": "该窗口内没有用量",
        "source": "来源",
        "attributed": "归属占比",
        "category": "分类",
        "sessions": "会话数",
        "tokens": "token",
        "spend": "估算花费",
        "cat_in_repo": "git 仓库",
        "cat_cwd_only": "非仓库有 cwd",
        "cat_no_cwd": "无 cwd",
        "cat_undetermined": "未判定",
        "top_no_cwd": "无 cwd 花费最多的模型（前 {limit} 个）：",
        "model": "模型",
        "sessions_unit": "个会话",
        "tokens_unit": "token",
        "undetermined_note": "未判定会话：{count}（{reasons}）",
        "reason_repo_timeout": "仓库判断超时：{n}",
        "reason_repo_budget_exceeded": "超出仓库判断预算：{n}",
        "reason_sep": "，",
        "tip_roots": "可设置 TOKENS_PROJECT_ROOTS，把非 git 项目目录归拢到项目根目录下。",
    },
}


def print_attribution_coverage(coverage, lang="en"):
    """Print the attribution coverage section (en or zh)."""
    text = _ATTRIBUTION_TEXT.get(lang, _ATTRIBUTION_TEXT["en"])
    header = text["title"].format(days=coverage["days"], since=coverage["since"],
                                  until=coverage["until"])
    totals = coverage["totals"]
    print()
    if not totals["sessions"] and not totals["tokens"]:
        print(f"  {header}: {text['no_usage']}")
        return
    print(f"  {header}:")
    rows = coverage["sources"]
    table_lines = []
    for row in rows:
        share_str = f"{row['attributed_ratio'] * 100:.1f}%"
        first = True
        emitted = False
        for cat in ATTRIBUTION_CATEGORIES:
            bucket = row[cat]
            if not bucket["sessions"] and not bucket["tokens"]:
                continue
            table_lines.append((
                row["label"] if first else "",
                share_str if first else "",
                text["cat_" + cat],
                f"{bucket['sessions']:,}",
                f"{bucket['tokens']:,}",
                f"${bucket['cost']:,.2f}",
            ))
            first = False
            emitted = True
        if not emitted:
            table_lines.append((
                row["label"],
                share_str,
                text["cat_no_cwd"],
                "0",
                "0",
                "$0.00",
            ))

    col_headers = (
        text["source"],
        text["attributed"],
        text["category"],
        text["sessions"],
        text["tokens"],
        text["spend"],
    )
    widths = [
        max([_display_width(col_headers[idx])]
            + [_display_width(line[idx]) for line in table_lines])
        for idx in range(6)
    ]
    print(f"    {_pad(col_headers[0], widths[0])}  "
          f"{_rpad(col_headers[1], widths[1])}  "
          f"{_pad(col_headers[2], widths[2])}  "
          f"{_rpad(col_headers[3], widths[3])}  "
          f"{_rpad(col_headers[4], widths[4])}  "
          f"{_rpad(col_headers[5], widths[5])}")
    for line in table_lines:
        print(f"    {_pad(line[0], widths[0])}  "
              f"{_rpad(line[1], widths[1])}  "
              f"{_pad(line[2], widths[2])}  "
              f"{_rpad(line[3], widths[3])}  "
              f"{_rpad(line[4], widths[4])}  "
              f"{_rpad(line[5], widths[5])}")

    undetermined_count = totals["undetermined"]["sessions"]
    if undetermined_count:
        reasons = coverage.get("undetermined_reasons") or {}
        parts = [
            text.get("reason_" + key, f"{key}: {{n}}").format(n=count)
            for key, count in sorted(reasons.items())
            if count
        ]
        print()
        print("  " + text["undetermined_note"].format(
            count=undetermined_count,
            reasons=text["reason_sep"].join(parts),
        ))

    models = coverage.get("no_cwd_models") or []
    if models:
        print()
        print("  " + text["top_no_cwd"].format(limit=ATTRIBUTION_TOP_MODELS))
        model_width = max([_display_width(text["model"])]
                          + [_display_width(row["model"]) for row in models])
        sessions_width = max(len(f"{row['sessions']:,}") for row in models)
        tokens_width = max(len(f"{row['tokens']:,}") for row in models)
        spend_width = max(len(f"${row['cost']:,.2f}") for row in models)
        for row in models:
            spend_str = f"${row['cost']:,.2f}"
            print(f"    {_pad(row['model'], model_width)}  "
                  f"{row['sessions']:>{sessions_width},} {text['sessions_unit']}  "
                  f"{row['tokens']:>{tokens_width},} {text['tokens_unit']}  "
                  f"{spend_str:>{spend_width}}")

    if totals["no_cwd"]["sessions"] or totals["cwd_only"]["sessions"]:
        print()
        print("  " + text["tip_roots"])


def print_report(report, coverage=None, attribution=None, lang="en"):
    print("tokens doctor")
    print(f"  Timezone: {report['timezone']}")
    print(f"  Output:   {report['output']} ({_status(report['output_parent_writable'])})")
    print(f"  Cache:    {report['cache']} ({_status(report['cache_parent_writable'])})")
    roots = config.project_roots()
    print(f"  Project roots: {os.pathsep.join(roots) if roots else '(none)'}")
    alert_state = report.get("alerts") or alerts.doctor_status()
    if alert_state.get("enabled"):
        threshold = (f"${alert_state['absolute_usd']:,.2f}"
                     if alert_state.get("absolute_usd") is not None else "off")
        print(f"  Alerts:   on (absolute {threshold}; "
              f"P99 x{alert_state['p99_multiplier']} over {alert_state['baseline_days']}d, "
              f"minimum ${alert_state['minimum_usd']:,.2f})")
    else:
        print("  Alerts:   off (set TOKENS_ALERTS=1 to enable)")
    budget_state = report.get("budget")
    if budget_state is None:
        budget_state = budget_status()
    print("  " + _format_budget_line(budget_state, lang=lang))
    catalog_state = report.get("pricing_catalog") or pricing_catalog_status()
    catalog_text = _CATALOG_STATUS_TEXT.get(lang, _CATALOG_STATUS_TEXT["en"])
    if catalog_state.get("cached"):
        print("  " + catalog_text["cached"].format(
            total=int(catalog_state.get("total_count") or 0),
            updated_at=catalog_state.get("updated_at") or "—",
        ))
    else:
        print("  " + catalog_text["missing"])
    overrides_state = report.get("pricing_overrides")
    if overrides_state is None:
        overrides_state = pricing_overrides_status()
    print("  " + _format_pricing_overrides_line(overrides_state, lang=lang))
    mcp_state = report.get("mcp_integrations")
    if mcp_state is None:
        mcp_state = mcp_integrations_status()
    print("  " + _format_mcp_line(mcp_state, lang=lang))
    signal = report.get("claude_quota_signal") or claude_quota_signal()
    signal_text = _CLAUDE_QUOTA_TEXT.get(lang, _CLAUDE_QUOTA_TEXT["en"])
    signal_state = signal.get("state")
    if signal_state == "connected":
        detail = signal_text["connected"].format(
            observed=signal.get("observed_at") or "—")
    elif signal_state == "configured_waiting":
        detail = signal_text["waiting"]
    else:
        detail = signal_text["not_configured"]
    print(f"  {signal_text['label']}: {detail}")
    if signal_state == "not_configured":
        print(signal_text["example"])
    agy_signal = report.get("antigravity_quota_signal") or antigravity_quota_signal()
    agy_text = _ANTIGRAVITY_QUOTA_TEXT.get(lang, _ANTIGRAVITY_QUOTA_TEXT["en"])
    agy_state = agy_signal.get("state")
    if agy_state == "available":
        agy_detail = agy_text["available"]
    elif agy_state == "installed_unreadable":
        reason = agy_signal.get("reason") or ""
        reason_text = (agy_text["reasons"].get(reason)
                       or agy_text["unknown_reason"]).format(
                           timeout=quota.agy_timeout())
        agy_detail = agy_text["installed_unreadable"].format(reason=reason_text)
    else:
        agy_detail = agy_text["not_installed"]
    print(f"  {agy_text['label']}: {agy_detail}")
    print("  Sources:")
    for row in report["sources"]:
        if row.get("error"):
            status = "incomplete discovery (" + row["error"] + ")"
        elif not row["exists"] and not row.get("archive_exists"):
            status = "not found"
        elif not row["files"]:
            status = "no log files"
        else:
            status = f"{row['readable']}/{row['files']} readable files"
        display_root = (
            source_registry.display_path(row["source"])
            if row["source"] in ("pi", "qwen", "ccr")
            else row["root"]
        )
        print(f"    {row['source']:<7} {status} — {display_root}")
        if row["source"] == "codex":
            support = "available" if row["decompressor_available"] else "unavailable"
            print(f"            {row['compressed_files']} compressed archives; zstd {support}")
    cline_state = report.get("cline_editors")
    printed_cline_editors = False
    print("  Source discovery:")
    for row in report.get("discovery", []):
        state = "found" if row["exists"] else "not found"
        if row["exists"] and not row["readable"]:
            state = "unreadable"
        display_root = (
            source_registry.display_path(row["source"])
            if row.get("source") in ("pi", "qwen", "ccr")
            else row["root"]
        )
        print(f"    {row['label']:<12} {state:<9} {display_root} ({row['files']} candidates)")
        if row.get("source") == "cline" and cline_state is not None:
            print("      " + _format_cline_editors_line(cline_state, lang=lang))
            printed_cline_editors = True
    if cline_state is not None and not printed_cline_editors:
        print("    " + _format_cline_editors_line(cline_state, lang=lang))
    if coverage is not None:
        print_pricing_coverage(coverage, lang=lang)
    if attribution is not None:
        print_attribution_coverage(attribution, lang=lang)


def collect_source_paths():
    """Read-only, privacy-safe inspection of the 8 local source paths."""
    return config.inspect_source_paths()


def print_source_paths(report, lang="en"):
    """Render privacy-safe source path diagnostics as Markdown/terminal text."""
    text = config.render_source_paths_markdown(report, lang=lang)
    try:
        print(text, end="")
    except UnicodeEncodeError:
        encoding = getattr(sys.stdout, "encoding", None) or "ascii"
        safe = text.encode(encoding, errors="replace").decode(encoding, errors="replace")
        print(safe, end="")


def _print_with_encoding_fallback(text, *, end="\n"):
    try:
        print(text, end=end)
    except UnicodeEncodeError:
        encoding = getattr(sys.stdout, "encoding", None) or "ascii"
        safe = text.encode(encoding, errors="replace").decode(encoding, errors="replace")
        print(safe, end=end)


def _count_ccr_skipped_anthropic(env=None):
    """Read-only exact all-time count of valid ``/v1/messages`` rows skipped by default.

    Aligns with ``ccr_usage.parse_state()``: matches ``/v1/messages``,
    ``/v1/messages/``, and ``/v1/messages?...`` via
    ``_is_anthropic_messages_path``, requires integer ``status_code`` in
    200..299 (rejecting floats such as ``200.5``), validates token/timestamp
    fields, and deduplicates by ``request_id`` in deterministic row order.
    """
    from . import ccr_usage

    candidate = ccr_usage.resolve_db_path(env=env)
    if not ccr_usage._is_safe_regular_file(candidate):
        return None

    def _fetch(conn):
        info = conn.execute("PRAGMA table_info(usage_events)").fetchall()
        if not info:
            return None, None
        cols = {str(r[1]) for r in info if len(r) > 1 and isinstance(r[1], str)}
        if "path" not in cols:
            return None, None
        for req in ccr_usage._REQUIRED_COLUMNS:
            if req not in cols:
                return None, None
        order_expr = "id" if "id" in cols else "rowid"
        select_sql = ", ".join((
            order_expr,
            "created_at",
            "request_id" if "request_id" in cols else "''",
            "path",
            "cache_read_tokens" if "cache_read_tokens" in cols else "NULL",
            "cache_write_tokens" if "cache_write_tokens" in cols else "NULL",
            "input_tokens",
            "output_tokens",
            "total_tokens" if "total_tokens" in cols else "NULL",
            "status_code" if "status_code" in cols else "200",
        ))
        where = (
            " WHERE typeof(status_code) = 'integer' AND status_code >= 200 AND status_code <= 299"
            if "status_code" in cols
            else ""
        )
        return cols, conn.execute(f"SELECT {select_sql} FROM usage_events{where}").fetchall()

    con = None
    cols = None
    rows = None
    try:
        con = ccr_usage._connect_ro(candidate)
        try:
            cols, rows = _fetch(con)
        except sqlite3.Error as exc:
            if not ccr_usage._is_ro_wal_open_error(exc):
                return None
            con.close()
            con = ccr_usage._connect_ro(candidate, immutable=True)
            cols, rows = _fetch(con)
    except (OSError, ValueError, sqlite3.Error):
        return None
    finally:
        if con is not None:
            con.close()

    if cols is None or rows is None:
        return None

    has_cr = "cache_read_tokens" in cols
    has_cw = "cache_write_tokens" in cols
    has_total = "total_tokens" in cols
    has_status = "status_code" in cols
    safe_tokens = readers._safe_tokens
    to_local_date = readers._to_local_date
    parse_ts = ccr_usage._parse_timestamp_utc
    is_anth = ccr_usage._is_anthropic_messages_path

    rows = sorted(
        rows,
        key=lambda row: (
            0 if type(row[0]) is int else 1,
            row[0] if type(row[0]) is int else 0,
            str(row[1]) if row[1] is not None else "",
        ),
    )

    seen_request_ids = set()
    skipped = 0
    for (
        _row_ord,
        created_at,
        request_id,
        raw_path,
        raw_cr,
        raw_cw,
        raw_input,
        raw_output,
        raw_total,
        status_code,
    ) in rows:
        if has_status and (type(status_code) is not int or status_code < 200 or status_code > 299):
            continue
        req_id = request_id.strip() if isinstance(request_id, str) else ""
        if req_id and req_id in seen_request_ids:
            continue
        inp = safe_tokens(raw_input)
        outp = safe_tokens(raw_output)
        if inp is None or outp is None:
            continue
        cache_read = 0
        if has_cr and raw_cr is not None:
            parsed_cr = safe_tokens(raw_cr)
            if parsed_cr is None:
                continue
            cache_read = parsed_cr
        cache_write = 0
        if has_cw and raw_cw is not None:
            parsed_cw = safe_tokens(raw_cw)
            if parsed_cw is None:
                continue
            cache_write = parsed_cw
        if has_total and raw_total is not None:
            if safe_tokens(raw_total) is None:
                continue
        total = inp + outp + cache_read + cache_write
        if total == 0 or safe_tokens(total) is None:
            continue
        ts_utc = parse_ts(created_at)
        if ts_utc is None:
            continue
        try:
            local_date = to_local_date(ts_utc)
        except (OverflowError, OSError, ValueError):
            continue
        if not local_date:
            continue
        if req_id:
            seen_request_ids.add(req_id)
        if is_anth(raw_path):
            skipped += 1
    return skipped


def _ccr_model_builtin_priced(entry, rates_table):
    """Return True when built-in reference rates cover every non-zero component."""
    from collections.abc import Mapping

    if not isinstance(entry, dict) or not isinstance(rates_table, Mapping):
        return False
    model = entry.get("model")
    if not isinstance(model, str) or not model:
        return False
    record = dict(entry)
    if not record.get("source"):
        record["source"] = "ccr"
    rates = outcomes._record_rates(record, rates_table)
    if rates is None or len(rates) < 4:
        return False
    for key, idx in (("input", 0), ("output", 1), ("cache_read", 2), ("cache_write", 3)):
        val = entry.get(key)
        used = isinstance(val, int) and not isinstance(val, bool) and val > 0
        if rates[idx] is None and used:
            return False
    return True


def _format_ccr_status_plain(summary, *, lang="en", store_info=None, skipped_anthropic=None):
    """Render concise bilingual plain-text CCR diagnostics with linear sanitization."""
    from . import ccr_usage

    is_zh = isinstance(lang, str) and lang.strip().lower().startswith("zh")
    dash = "\u2014" if is_zh else "-"
    ansi_7, ansi_8, _, _, _, _ = ccr_usage._get_md_regexes()

    def safe_str(val, fb=""):
        if isinstance(val, str):
            val = ansi_8.sub(" ", ansi_7.sub(" ", val))
        return ccr_usage._strip_and_redact(val, is_zh=is_zh, redact_paths=True) or fb
    status_labels = (
        {
            "ok": "正常",
            "no_data": "窗口内无数据",
            "empty": "空数据库",
            "missing": "未找到",
            "unreadable": "不可读",
        }
        if is_zh
        else {
            "ok": "ok",
            "no_data": "no data",
            "empty": "empty",
            "missing": "missing",
            "unreadable": "unreadable",
        }
    )

    payload = summary if isinstance(summary, dict) else {}
    raw_status = payload.get("status")
    status_key = raw_status.strip().lower() if isinstance(raw_status, str) else ""
    status_label = status_labels.get(status_key)
    if status_label is None:
        fallback = "未知" if is_zh else "unknown"
        status_label = safe_str(raw_status, fallback) if raw_status is not None else fallback

    raw_path = payload.get("display_path")
    if isinstance(raw_path, str) and raw_path in ccr_usage._SAFE_DISPLAY_PATHS:
        display_path = raw_path
    elif raw_path is None:
        display_path = dash
    else:
        display_path = safe_str(raw_path, dash)

    raw_inc = payload.get("include_anthropic")
    skipped_ok = (
        isinstance(skipped_anthropic, int)
        and not isinstance(skipped_anthropic, bool)
        and skipped_anthropic >= 0
    )
    if isinstance(raw_inc, bool):
        if raw_inc:
            mode_label = (
                "包含全部路径（含 /v1/messages）"
                if is_zh
                else "include all paths (incl. /v1/messages)"
            )
        elif skipped_ok:
            mode_label = (
                f"跳过 /v1/messages（避免重复统计；全量已跳过 {skipped_anthropic:,} 条）"
                if is_zh
                else f"skip /v1/messages (avoid double-counting; skipped {skipped_anthropic:,} all-time)"
            )
        else:
            mode_label = (
                "跳过 /v1/messages（避免重复统计）"
                if is_zh
                else "skip /v1/messages (avoid double-counting)"
            )
    else:
        mode_label = dash

    wal_label = None
    if isinstance(store_info, dict) and store_info.get("exists"):
        if store_info.get("wal_exists"):
            wal_label = "存在" if is_zh else "present"
        else:
            wal_label = "无" if is_zh else "none"

    raw_window = payload.get("window_days")
    win_num = ccr_usage._safe_nonneg_int(raw_window)
    if raw_window is None:
        win_label = "全部时间" if is_zh else "all time"
    elif win_num is not None and win_num > 0:
        win_label = f"近 {win_num:,} 天" if is_zh else f"last {win_num:,} days"
    else:
        win_label = dash

    raw_dr = payload.get("date_range")
    min_d = max_d = None
    if isinstance(raw_dr, dict):
        min_d = safe_str(raw_dr.get("min_date")) or None if raw_dr.get("min_date") is not None else None
        max_d = safe_str(raw_dr.get("max_date")) or None if raw_dr.get("max_date") is not None else None
    if min_d and max_d:
        date_text = f"{min_d} 至 {max_d}" if is_zh else f"{min_d} to {max_d}"
    elif min_d or max_d:
        date_text = min_d or max_d or dash
    else:
        date_text = dash
    window_line = (
        (f"{win_label}（{date_text}）" if is_zh else f"{win_label} ({date_text})")
        if date_text != dash
        else win_label
    )

    rec_count = ccr_usage._fmt_int(payload.get("records_count"), dash)
    total_all = ccr_usage._fmt_int(payload.get("total_records_all_time"), dash)
    totals = payload.get("totals")
    if isinstance(totals, dict):
        t_in = ccr_usage._fmt_int(totals.get("input"), dash)
        t_out = ccr_usage._fmt_int(totals.get("output"), dash)
        t_cr = ccr_usage._fmt_int(totals.get("cache_read"), dash)
        t_cw = ccr_usage._fmt_int(totals.get("cache_write"), dash)
        t_tot = ccr_usage._fmt_int(totals.get("total"), dash)
    else:
        t_in = t_out = t_cr = t_cw = t_tot = dash
    cache_pct = ccr_usage._fmt_pct(payload.get("cache_read_pct"), dash)

    if is_zh:
        lines = [
            "tokens doctor --ccr",
            f"  状态：{status_label}",
            f"  路径：{display_path}",
        ]
        if wal_label is not None:
            lines.append(f"  WAL：{wal_label}")
        lines.extend([
            f"  去重模式：{mode_label}",
            f"  统计窗口：{window_line}",
            f"  记录数：{rec_count}（全量 {total_all}） | 缓存命中率：{cache_pct}",
            f"  Token 汇总：总计 {t_tot}（输入 {t_in} / 输出 {t_out} / 缓存读取 {t_cr} / 缓存写入 {t_cw}）",
        ])
    else:
        lines = [
            "tokens doctor --ccr",
            f"  Status:  {status_label}",
            f"  Path:    {display_path}",
        ]
        if wal_label is not None:
            lines.append(f"  WAL:     {wal_label}")
        lines.extend([
            f"  Mode:    {mode_label}",
            f"  Window:  {window_line}",
            f"  Records: {rec_count} (all-time {total_all}) | Cache hit: {cache_pct}",
            f"  Tokens:  total {t_tot} (input {t_in} / output {t_out} / cache read {t_cr} / cache write {t_cw})",
        ])

    partial_val = ccr_usage._safe_nonneg_int(payload.get("partial_records"))
    if partial_val is not None and partial_val > 0:
        if is_zh:
            lines.append(f"  提示：已跳过 {partial_val:,} 条畸形记录（partial_records）。")
        else:
            lines.append(f"  Note:    skipped {partial_val:,} malformed rows (partial_records).")

    raw_models = payload.get("by_model")
    valid_models = [item for item in raw_models if isinstance(item, dict)] if isinstance(raw_models, list) else []
    if valid_models:
        rates_table = outcomes._reference_rates(include_overrides=False)
        priced_flags = [_ccr_model_builtin_priced(entry, rates_table) for entry in valid_models]
        priced_count = sum(1 for flag in priced_flags if flag)
        total_models = len(valid_models)
        unpriced_names = [
            safe_str(entry.get("model"), dash)
            for entry, flag in zip(valid_models, priced_flags)
            if not flag
        ]
        if is_zh:
            if unpriced_names:
                preview = "、".join(unpriced_names[:5])
                if len(unpriced_names) > 5:
                    preview += f"（另 {len(unpriced_names) - 5} 个）"
                lines.append(f"  内置定价：{priced_count}/{total_models} 个模型已覆盖（未定价：{preview}）")
            else:
                lines.append(f"  内置定价：{priced_count}/{total_models} 个模型全部已覆盖")
            lines.append("  模型明细：")
        else:
            if unpriced_names:
                preview = ", ".join(unpriced_names[:5])
                if len(unpriced_names) > 5:
                    preview += f" (+{len(unpriced_names) - 5} more)"
                lines.append(f"  Pricing: {priced_count}/{total_models} models covered by built-in rates (unpriced: {preview})")
            else:
                lines.append(f"  Pricing: {priced_count}/{total_models} models covered by built-in rates")
            lines.append("  Models:")
        shown = valid_models[:8]
        for entry, is_priced in zip(shown, priced_flags[:8]):
            m_name = safe_str(entry.get("model"), dash)
            m_rec = ccr_usage._fmt_int(entry.get("records"), dash)
            m_tot = ccr_usage._fmt_int(entry.get("total"), dash)
            m_share = ccr_usage._fmt_pct(entry.get("share_pct"), dash)
            if is_zh:
                p_label = "已定价" if is_priced else "未定价"
                lines.append(f"    {m_name}  {m_rec} 条  {m_tot} tokens  {m_share}  {p_label}")
            else:
                p_label = "priced" if is_priced else "unpriced"
                lines.append(f"    {m_name}  {m_rec} records  {m_tot} tokens  {m_share}  {p_label}")
        remaining = total_models - len(shown)
        if remaining > 0:
            lines.append(f"    另有 {remaining:,} 个模型" if is_zh else f"    +{remaining:,} more models")

    out = "\n".join(lines) + "\n"
    if not is_zh:
        out = out.encode("cp1252", "replace").decode("cp1252")
    return out


def print_ccr_status(
    summary,
    *,
    lang="en",
    markdown=False,
    store_info=None,
    skipped_anthropic=None,
):
    """Render privacy-safe CCR SQLite diagnostics as Markdown or terminal text."""
    from . import ccr_usage

    if markdown:
        text = ccr_usage.render_ccr_status_markdown(summary, lang=lang)
        _print_with_encoding_fallback(text, end="")
        return
    text = _format_ccr_status_plain(
        summary,
        lang=lang,
        store_info=store_info,
        skipped_anthropic=skipped_anthropic,
    )
    _print_with_encoding_fallback(text, end="")


def _status(ok):
    return "writable" if ok else "not writable"
