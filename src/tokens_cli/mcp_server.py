"""Zero-dependency local read-only MCP server (JSON-RPC 2.0 over stdio).

Hard guarantees:
- Pure Python standard library plus lazy-imported internal ``tokens_cli`` modules.
- Strictly read-only: never writes configs, caches, or user files.
- Zero network: never calls HTTP endpoints or live quota CLI probes.
- Privacy-first: returns only aggregated numeric, model, source, quota, and
  catalog metadata; never conversation text, prompt text, raw session IDs,
  project paths, or local cache paths.
"""
from __future__ import annotations

import base64
from collections import defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal
import hashlib
import hmac
import json
import math
import os
import re
import secrets
import sys

from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import __version__, lang as lang_module

DEFAULT_PROTOCOL_VERSION = "2024-11-05"
SERVER_NAME = "ai-cli-tokens"
JSONRPC_VERSION = "2.0"

PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603

VALID_PERIODS = ("day", "week", "month", "all")
VALID_DIFF_PERIODS = ("day", "week", "month")
VALID_PROJECT_SORTS = ("cost", "tokens", "calls")
VALID_PROMPT_LANGS = ("en", "zh")
VALID_CLIENTS = ("claude", "cursor", "generic")
MAX_TOP_MODELS = 15
MAX_UNPRICED_MODELS = 50
DEFAULT_PROJECT_LIMIT = 10
MIN_PROJECT_LIMIT = 1
MAX_PROJECT_LIMIT = 50
MAX_EXCLUDE_TOOLS = 32
MAX_EXCLUDE_TOOL_LEN = 64
DEFAULT_DAYS = 7
MIN_DAYS = 1
MAX_DAYS = 90
DEFAULT_COVERAGE_DAYS = 30
MIN_COVERAGE_DAYS = 1
MAX_COVERAGE_DAYS = 3650
MAX_COVERAGE_MODELS = 50
MAX_COVERAGE_UNPRICED_MODELS = 30
MAX_COVERAGE_RECOMMENDATIONS = 20
MAX_COVERAGE_MODEL_LEN = 160
MAX_COVERAGE_DETAIL_LEN = 160
MAX_COVERAGE_CMD_LEN = 1024
MAX_TIMEZONE_LEN = 128
MAX_CONTENT_LENGTH = 16 * 1024 * 1024

_CONTENT_LENGTH_RE = re.compile(rb"^content-length\s*:\s*(\d+)\s*$", re.IGNORECASE)
_CONTROL_BIDI_RE = re.compile(
    r"[\x00-\x1f\x7f-\x9f\u200e\u200f\u202a-\u202e\u2066-\u2069\ufeff]"
)
_TIMEZONE_NAME_RE = re.compile(r"^[A-Za-z0-9._+-]+(?:/[A-Za-z0-9._+-]+){0,3}\Z")
_COVERAGE_PATH_LEAK_RE = re.compile(
    r"(?:/Users/|/home/|(?<![A-Za-z0-9_])[A-Za-z]:\\+Users\\+|(?<![A-Za-z0-9_])[A-Za-z]:/+Users/+|\\+Users\\+)",
    re.IGNORECASE,
)
_ISO_FRAC_RE = re.compile(r"(\.\d+)(?=[+-]\d{2}:\d{2}\Z|\Z)")
_ISO_COMPACT_OFFSET_RE = re.compile(r"([+-]\d{2})(\d{2})?\Z")
_FORBIDDEN_COVERAGE_PATH_KEYS = frozenset({
    "path",
    "cache_path",
    "config_path",
    "overrides_path",
    "file_path",
    "log_path",
})
_VALUE_FLAGS_BEFORE_MCP = frozenset({
    "--since", "--until", "--days", "--weeks", "--months", "--source",
    "--output", "--timezone", "--lang", "--interval", "--port", "--format",
    "--limit", "--kind", "--theme",
})

_HELP_TEXT = {
    "en": {
        "description": (
            "Run a zero-dependency, strictly read-only, zero-network MCP server "
            "over stdio (JSON-RPC 2.0) exposing aggregated token usage, daily "
            "trends, cached quota status, local pricing catalog metadata, "
            "spend budget status, period-over-period diffs, model cost "
            "comparisons, project spend breakdowns, read-only tokens://* "
            "resources, and bilingual prompts."
        ),
        "print_config": "print a ready-to-paste MCP client JSON snippet and exit (no file writes)",
        "client": "target client format for --print-config: claude, cursor, or generic (default: generic)",
        "lang": "help output language (en or zh)",
        "help": "show this help message and exit",
        "ex": (
            "Examples:\n"
            "  tokens mcp\n"
            "  tokens mcp --print-config --client claude\n"
            "  tokens mcp --print-config --client cursor"
        ),
    },
    "zh": {
        "description": (
            "启动零依赖、严格只读、零联网的本地 MCP 服务器（stdio JSON-RPC 2.0），"
            "仅暴露聚合 token 用量、每日趋势、本地缓存额度、本地价目表元数据、预算状态、"
            "周期对比、模型成本模拟、项目花费分布、只读 tokens://* 资源与双语提示词。"
        ),
        "print_config": "打印可直接粘贴的 MCP 客户端 JSON 配置片段并退出（不写任何文件）",
        "client": "--print-config 的目标客户端：claude、cursor 或 generic（默认：generic）",
        "lang": "帮助输出语言（en 或 zh）",
        "help": "显示此帮助信息并退出",
        "ex": (
            "示例：\n"
            "  tokens mcp\n"
            "  tokens mcp --print-config --client claude\n"
            "  tokens mcp --print-config --client cursor"
        ),
    },
}


class ToolArgumentError(ValueError):
    """Raised when a tool call passes invalid arguments."""


class _ModelAliases:
    """Call-scoped keyed HMAC aliases for anonymizing model names."""

    def __init__(self):
        self._key = secrets.token_bytes(32)
        self._cache = {}
        self._used = set()

    def get(self, name):
        value = str(name) if name else "unknown"
        existing = self._cache.get(value)
        if existing is not None:
            return existing
        digest = hmac.new(
            self._key,
            f"tokens/model/v1\0{value}".encode("utf-8"),
            hashlib.sha256,
        ).digest()
        token = base64.b32encode(digest).decode("ascii").rstrip("=")
        length = 10
        while True:
            alias = f"Model-{token[:length]}"
            if alias not in self._used:
                break
            length += 2
        self._used.add(alias)
        self._cache[value] = alias
        return alias


def _help(lang, key):
    return _HELP_TEXT["zh" if lang == "zh" else "en"][key]


def build_client_config(client="generic"):
    """Return a ready-to-paste MCP client configuration dictionary."""
    if client not in VALID_CLIENTS:
        choices = ", ".join(VALID_CLIENTS)
        raise ValueError(f"invalid client {client!r}; choose from {choices}")
    return {
        "mcpServers": {
            "tokens": {
                "command": "tokens",
                "args": ["mcp"],
            }
        }
    }


def _tool_definitions():
    from . import sources as source_registry

    all_sources = list(source_registry.NAMES)
    tools = [
        {
            "name": "tokens_usage_summary",
            "description": (
                "Return aggregated local token usage and estimated reference USD cost "
                "for a period (day, week, month, or all), optionally filtered by source. "
                "Read-only, zero network, never returns conversation text or file paths."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "period": {
                        "type": "string",
                        "enum": list(VALID_PERIODS),
                        "default": "week",
                        "description": (
                            "Window in the local timezone: day (today), week (last 7 days), "
                            "month (last 30 days), or all (all available history)."
                        ),
                    },
                    "source": {
                        "type": "string",
                        "description": "Optional source filter (e.g. claude, gemini, codex, opencode, antigravity, cline, pi, qwen, ccr).",
                    },
                    "anonymize": {
                        "type": "boolean",
                        "default": False,
                        "description": "Pseudonymize model identifiers in the returned summary.",
                    },
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "tokens_daily_usage",
            "description": (
                "Return consecutive daily token and estimated cost buckets (1..90 days, "
                "default 7), optionally filtered by source. Read-only, zero network."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "days": {
                        "type": "integer",
                        "minimum": MIN_DAYS,
                        "maximum": MAX_DAYS,
                        "default": DEFAULT_DAYS,
                        "description": "Number of days to include ending today (1..90).",
                    },
                    "source": {
                        "type": "string",
                        "description": "Optional source filter (e.g. claude, gemini, codex, opencode, antigravity, cline, pi, qwen, ccr).",
                    },
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "tokens_quota_status",
            "description": (
                "Return strictly read-only local cached subscription quota snapshots, "
                "reset times, and freshness per source (never hits network or spawns CLI probes)."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "source": {
                        "type": "string",
                        "description": "Optional source filter (e.g. claude, gemini, codex, opencode, antigravity).",
                    },
                    "include_routing": {
                        "type": "boolean",
                        "default": False,
                        "description": "Attach deterministic offline tool routing advice under routing_advice.",
                    },
                    "exclude_tools": {
                        "type": "array",
                        "maxItems": MAX_EXCLUDE_TOOLS,
                        "items": {"type": "string", "maxLength": MAX_EXCLUDE_TOOL_LEN},
                        "description": "Optional tool names to exclude when computing routing_advice.",
                    },
                    "include_batch_budget": {
                        "type": "boolean",
                        "default": False,
                        "description": (
                            "Attach safe multi-agent batch budget under batch_budget using only "
                            "genuine official cached quota windows (never fabricated)."
                        ),
                    },
                    "safety_margin_pct": {
                        "type": "number",
                        "minimum": 0.0,
                        "maximum": 99.9,
                        "default": 15.0,
                        "description": "Safety headroom reserve percentage in [0.0, 99.9] for batch_budget.",
                    },
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "tokens_pricing_status",
            "description": (
                "Return read-only local pricing catalog metadata (cache presence, update time, "
                "cached model count, bundled official model count, and user override counts), "
                "and optionally attach a 6-tier pricing coverage audit summary under coverage "
                "when include_coverage is true. Zero network, no file writes, no file paths."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "include_coverage": {
                        "type": "boolean",
                        "default": False,
                        "description": (
                            "Attach read-only pricing coverage audit summary across all 6 tiers "
                            "(override, official, catalog, estimate, free, unpriced) and sanitized "
                            "fix recommendations under coverage."
                        ),
                    },
                    "days": {
                        "type": "integer",
                        "minimum": MIN_COVERAGE_DAYS,
                        "maximum": MAX_COVERAGE_DAYS,
                        "default": DEFAULT_COVERAGE_DAYS,
                        "description": (
                            "Coverage audit window in days ending today (1..3650, default 30; "
                            "used when include_coverage is true)."
                        ),
                    },
                    "sources": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": len(all_sources),
                        "items": {"type": "string", "enum": all_sources},
                        "description": (
                            "Optional non-empty list of log sources to include in coverage audit "
                            "(claude, gemini, codex, opencode, antigravity, cline, pi, qwen, ccr)."
                        ),
                    },
                    "unpriced_only": {
                        "type": "boolean",
                        "default": False,
                        "description": (
                            "When true, restrict coverage.models to unpriced rows while keeping "
                            "full totals, tiers, sources, unpriced_models, and recommendations."
                        ),
                    },
                    "timezone": {
                        "type": "string",
                        "maxLength": MAX_TIMEZONE_LEN,
                        "description": "Optional IANA timezone name (e.g. UTC, Asia/Shanghai).",
                    },
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "tokens_budget_status",
            "description": (
                "Return strictly read-only monthly, daily, and per-tool monthly "
                "estimated USD spend vs configured local budget limits, burn rate, "
                "month-end projection, projected cap-hit date, per-source spend "
                "attribution, and unpriced token counts. Zero network, no file "
                "writes, never returns local config or cache file paths."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "timezone": {
                        "type": "string",
                        "description": "Optional IANA timezone name (e.g. UTC, Asia/Shanghai).",
                    },
                    "source": {
                        "type": "string",
                        "description": "Optional source filter (e.g. claude, gemini, codex, opencode, antigravity, cline, pi, qwen, ccr).",
                    },
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "tokens_period_diff",
            "description": (
                "Return strictly read-only period-over-period comparison of tokens, "
                "estimated USD spend, unpriced tokens, requests, cache hit rate, "
                "per-source deltas, and top model movers (day, week, or month). "
                "Zero network, no file writes, never returns prompts or local paths."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "period": {
                        "type": "string",
                        "enum": list(VALID_DIFF_PERIODS),
                        "default": "week",
                        "description": (
                            "Comparison window in the local timezone: day (today vs yesterday), "
                            "week (last 7 days vs prior 7 days), or month (last 30 days vs prior 30 days)."
                        ),
                    },
                    "source": {
                        "type": "string",
                        "description": "Optional source filter (e.g. claude, gemini, codex, opencode, antigravity, cline, pi, qwen, ccr).",
                    },
                    "timezone": {
                        "type": "string",
                        "description": "Optional IANA timezone name (e.g. UTC, Asia/Shanghai).",
                    },
                    "anonymize": {
                        "type": "boolean",
                        "default": False,
                        "description": "Pseudonymize model identifiers in the returned movers list.",
                    },
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "tokens_compare_models",
            "description": (
                "Simulate offline what-if USD cost of replaying your local token & cache "
                "workload on a target model, optionally filtered by source model, tool "
                "source, period, and timezone. Strictly read-only, zero network, never "
                "returns prompts or local paths."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "to": {
                        "type": "string",
                        "description": (
                            "Target model id or first-party prefixed name to simulate "
                            "(e.g. gpt-6-luna, claude-sonnet-5.5)."
                        ),
                    },
                    "from_model": {
                        "type": "string",
                        "description": "Optional source model filter to replay only records from that model.",
                    },
                    "period": {
                        "type": "string",
                        "enum": list(VALID_PERIODS),
                        "default": "week",
                        "description": (
                            "Window in the local timezone: day (today), week (last 7 days), "
                            "month (last 30 days), or all (all available history)."
                        ),
                    },
                    "source": {
                        "type": "string",
                        "description": "Optional source filter (e.g. claude, gemini, codex, opencode, antigravity, cline, pi, qwen, ccr).",
                    },
                    "timezone": {
                        "type": "string",
                        "description": "Optional IANA timezone name (e.g. UTC, Asia/Shanghai).",
                    },
                },
                "required": ["to"],
                "additionalProperties": False,
            },
        },
    ]
    period_schema = next(t for t in tools if t["name"] == "tokens_period_diff")["inputSchema"]
    tools.append({
        "name": "tokens_cost_audit",
        "description": (
            "Explain changes in estimated USD costs, pricing coverage and cache use. "
            "Read-only local aggregates. No prompts or paths. Model names are hidden by default."
        ),
        "inputSchema": {
            **period_schema,
            "properties": {
                **period_schema["properties"],
                "anonymize": {"type": "boolean", "default": True,
                              "description": "Hide model and custom source names."},
                "include_cache_roi": {
                    "type": "boolean",
                    "default": False,
                    "description": (
                        "Attach exact-Decimal prompt-cache ROI scorecard under "
                        "cache_efficiency for the current window."
                    ),
                },
            },
        },
    })
    tools.append({
        "name": "tokens_project_breakdown",
        "description": (
            "Return strictly read-only, offline spend and token breakdown grouped by "
            "project (zero git subprocesses, zero file writes, never returns full paths, "
            "prompts, or session IDs). Project, tool, and model names are anonymized by default."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "period": {
                    "type": "string",
                    "enum": list(VALID_PERIODS),
                    "default": "week",
                    "description": (
                        "Window in the local timezone: day (today), week (last 7 days), "
                        "month (last 30 days), or all (all available history)."
                    ),
                },
                "sort": {
                    "type": "string",
                    "enum": list(VALID_PROJECT_SORTS),
                    "default": "cost",
                    "description": "Ranking metric: cost, tokens, or calls.",
                },
                "limit": {
                    "type": "integer",
                    "minimum": MIN_PROJECT_LIMIT,
                    "maximum": MAX_PROJECT_LIMIT,
                    "default": DEFAULT_PROJECT_LIMIT,
                    "description": "Maximum number of projects to return (1..50).",
                },
                "source": {
                    "type": "string",
                    "description": "Optional source filter (e.g. claude, gemini, codex, opencode, antigravity, cline, pi, qwen, ccr).",
                },
                "timezone": {
                    "type": "string",
                    "description": "Optional IANA timezone name (e.g. UTC, Asia/Shanghai).",
                },
                "anonymize": {
                    "type": "boolean",
                    "default": True,
                    "description": (
                        "Pseudonymize project, tool, and model names (default true). "
                        "When false, only directory basenames are returned (never full paths)."
                    ),
                },
            },
            "additionalProperties": False,
        },
    })
    return tools


def _safe_nonneg_int(value):
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return 0
    return value


def _round_cost(value):
    return round(float(value), 6)


def _check_unexpected_keys(args, allowed):
    extra = set(args.keys()) - set(allowed)
    if extra:
        allowed_list = ", ".join(allowed)
        if allowed_list:
            raise ToolArgumentError(f"unexpected argument(s); allowed: {allowed_list}")
        raise ToolArgumentError("unexpected argument(s); this operation takes no arguments")


def _validate_source(value, source_registry):
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ToolArgumentError("source must be a non-empty string")
    name = value.strip()
    if name not in source_registry.NAMES:
        choices = ", ".join(sorted(source_registry.NAMES))
        raise ToolArgumentError(f"unknown source; choose from {choices}")
    return name


def _validate_timezone(value, config_mod):
    if value is None:
        return config_mod.TZ, config_mod.timezone_name()
    if not isinstance(value, str) or not value.strip():
        raise ToolArgumentError("timezone must be a non-empty IANA timezone string")
    name = value.strip()
    if (
        len(name) > MAX_TIMEZONE_LEN
        or not _TIMEZONE_NAME_RE.fullmatch(name)
        or any(seg in (".", "..") for seg in name.split("/"))
    ):
        raise ToolArgumentError(
            "unknown timezone; expected an IANA zone name such as Europe/Berlin"
        )
    try:
        tz_obj = ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, KeyError, OSError, RecursionError):
        raise ToolArgumentError(
            "unknown timezone; expected an IANA zone name such as Europe/Berlin"
        ) from None
    return tz_obj, getattr(tz_obj, "key", name)


def _resolve_sources(source_filter, source_registry):
    if source_filter is not None:
        return [source_filter]
    detected, _skipped = source_registry.detect()
    return [src.name for src in detected]


def _record_day(record, local_dt_fn):
    ts = record.get("ts")
    if ts:
        dt = local_dt_fn(ts)
        if dt is not None:
            return dt.date().isoformat()
    raw_date = record.get("date")
    if isinstance(raw_date, str) and len(raw_date) == 10:
        return raw_date
    return None


def _period_bounds(period, today):
    if period == "day":
        day_str = today.isoformat()
        return day_str, day_str
    if period == "week":
        return (today - timedelta(days=6)).isoformat(), today.isoformat()
    if period == "month":
        return (today - timedelta(days=29)).isoformat(), today.isoformat()
    return None, None


def _extract_reasoning(record, parts, uncertain):
    if not uncertain and parts[4]:
        return _safe_nonneg_int(parts[4])
    for key in ("reasoning", "thoughts"):
        val = _safe_nonneg_int(record.get(key))
        if val:
            return val
    billing = record.get("billing")
    if isinstance(billing, dict):
        raw = billing.get("raw")
        if isinstance(raw, dict):
            for key in ("reasoning", "thoughts"):
                val = _safe_nonneg_int(raw.get(key))
                if val:
                    return val
    return 0


def _record_cost_and_parts(record, rates_table, outcomes_mod, readers_mod):
    parts, rates = outcomes_mod._model_rates(record, rates_table)
    if parts is None:
        view_parts, uncertain = readers_mod.billing_view(record)
        return None, _extract_reasoning(record, view_parts, uncertain)
    million = Decimal(1_000_000)
    amount = sum(
        (Decimal(part) * rate for part, rate in zip(parts, rates)
         if rate is not None and part),
        Decimal(0),
    ) / million
    return amount, _extract_reasoning(record, parts, False)


def _read_records_readonly(selected_sources, readers_mod):
    if not selected_sources:
        return []
    return readers_mod.read_all(sources=selected_sources, use_cache=False)


def _tool_usage_summary(arguments, *, now=None):
    from . import config, outcomes, readers, sources as source_registry, top

    _check_unexpected_keys(arguments, ("period", "source", "anonymize"))
    period = arguments.get("period", "week")
    if not isinstance(period, str) or period not in VALID_PERIODS:
        choices = ", ".join(VALID_PERIODS)
        raise ToolArgumentError(f"period must be one of {choices}")
    source_filter = _validate_source(arguments.get("source"), source_registry)
    anonymize = arguments.get("anonymize", False)
    if not isinstance(anonymize, bool):
        raise ToolArgumentError("anonymize must be a boolean")

    today = (now or datetime.now(config.TZ)).astimezone(config.TZ).date()
    since, until = _period_bounds(period, today)
    selected = _resolve_sources(source_filter, source_registry)
    records = _read_records_readonly(selected, readers)
    rates_table = outcomes._reference_rates()

    since_guard = (
        (date.fromisoformat(since) - timedelta(days=1)).isoformat()
        if since else None
    )
    until_guard = (
        (date.fromisoformat(until) + timedelta(days=1)).isoformat()
        if until else None
    )

    totals = {
        "input": 0,
        "output": 0,
        "cache_read": 0,
        "cache_write": 0,
        "reasoning": 0,
        "total": 0,
    }
    total_cost = Decimal(0)
    requests = 0
    priced_tokens = 0
    unpriced_tokens = 0
    priced_models = set()
    unpriced_models = set()
    by_source = defaultdict(lambda: {
        "requests": 0,
        "input": 0,
        "output": 0,
        "cache_read": 0,
        "cache_write": 0,
        "reasoning": 0,
        "total": 0,
        "cost": Decimal(0),
    })
    by_model = defaultdict(lambda: {
        "requests": 0,
        "total": 0,
        "cost": Decimal(0),
        "priced": False,
    })

    for record in records:
        if not isinstance(record, dict):
            continue
        raw_date = record.get("date")
        if isinstance(raw_date, str) and len(raw_date) == 10:
            if since_guard and raw_date < since_guard:
                continue
            if until_guard and raw_date > until_guard:
                continue
        rec_day = _record_day(record, top._local_dt)
        if since and (rec_day is None or rec_day < since):
            continue
        if until and (rec_day is None or rec_day > until):
            continue

        src = record.get("source")
        if not isinstance(src, str) or not src:
            src = "unknown"
        if source_filter is not None and src != source_filter:
            continue
        model = record.get("model")
        model_name = model if isinstance(model, str) and model else "unknown"

        inp = _safe_nonneg_int(record.get("input"))
        out = _safe_nonneg_int(record.get("output"))
        cread = _safe_nonneg_int(record.get("cache_read"))
        cwrite = _safe_nonneg_int(record.get("cache_write"))
        total = _safe_nonneg_int(record.get("total"))
        cost, reasoning = _record_cost_and_parts(record, rates_table, outcomes, readers)

        requests += 1
        totals["input"] += inp
        totals["output"] += out
        totals["cache_read"] += cread
        totals["cache_write"] += cwrite
        totals["reasoning"] += reasoning
        totals["total"] += total

        sb = by_source[src]
        sb["requests"] += 1
        sb["input"] += inp
        sb["output"] += out
        sb["cache_read"] += cread
        sb["cache_write"] += cwrite
        sb["reasoning"] += reasoning
        sb["total"] += total

        mb = by_model[model_name]
        mb["requests"] += 1
        mb["total"] += total

        if cost is not None:
            total_cost += cost
            sb["cost"] += cost
            mb["cost"] += cost
            mb["priced"] = True
            priced_tokens += total
            priced_models.add(model_name)
        else:
            unpriced_tokens += total
            unpriced_models.add(model_name)

    # A model with at least one priced record counts as priced; only models
    # with zero priced records count as unpriced.
    unpriced_only_models = unpriced_models - priced_models

    source_rows = [
        {
            "source": src,
            "requests": bucket["requests"],
            "input": bucket["input"],
            "output": bucket["output"],
            "cache_read": bucket["cache_read"],
            "cache_write": bucket["cache_write"],
            "reasoning": bucket["reasoning"],
            "total": bucket["total"],
            "cost_usd": _round_cost(bucket["cost"]),
        }
        for src, bucket in sorted(
            by_source.items(),
            key=lambda kv: (-kv[1]["cost"], -kv[1]["total"], kv[0]),
        )
    ]

    aliases = _ModelAliases() if anonymize else None
    sorted_models = sorted(
        by_model.items(),
        key=lambda kv: (-kv[1]["cost"], -kv[1]["total"], kv[0]),
    )[:MAX_TOP_MODELS]
    top_models = [
        {
            "model": aliases.get(name) if aliases is not None else name,
            "requests": bucket["requests"],
            "total": bucket["total"],
            "cost_usd": _round_cost(bucket["cost"]),
            "priced": bucket["priced"],
        }
        for name, bucket in sorted_models
    ]

    return {
        "period": period,
        "since": since,
        "until": until,
        "timezone": config.timezone_name(),
        "source_filter": source_filter,
        "anonymized": anonymize,
        "requests": requests,
        "tokens": totals,
        "cost_usd": _round_cost(total_cost),
        "pricing": {
            "priced_models": len(priced_models),
            "unpriced_models": len(unpriced_only_models),
            "priced_tokens": priced_tokens,
            "unpriced_tokens": unpriced_tokens,
        },
        "by_source": source_rows,
        "top_models": top_models,
    }


def _tool_daily_usage(arguments, *, now=None):
    from . import config, outcomes, readers, sources as source_registry, top

    _check_unexpected_keys(arguments, ("days", "source"))
    days = arguments.get("days", DEFAULT_DAYS)
    if isinstance(days, bool) or not isinstance(days, int) or not (MIN_DAYS <= days <= MAX_DAYS):
        raise ToolArgumentError(f"days must be an integer between {MIN_DAYS} and {MAX_DAYS}")
    source_filter = _validate_source(arguments.get("source"), source_registry)

    today = (now or datetime.now(config.TZ)).astimezone(config.TZ).date()
    start_date = today - timedelta(days=days - 1)
    since = start_date.isoformat()
    until = today.isoformat()
    since_guard = (start_date - timedelta(days=1)).isoformat()
    until_guard = (today + timedelta(days=1)).isoformat()

    selected = _resolve_sources(source_filter, source_registry)
    records = _read_records_readonly(selected, readers)
    rates_table = outcomes._reference_rates()

    buckets = {
        (start_date + timedelta(days=offset)).isoformat(): {
            "total_tokens": 0,
            "input_tokens": 0,
            "output_tokens": 0,
            "cost": Decimal(0),
            "requests": 0,
        }
        for offset in range(days)
    }

    for record in records:
        if not isinstance(record, dict):
            continue
        raw_date = record.get("date")
        if isinstance(raw_date, str) and len(raw_date) == 10:
            if raw_date < since_guard or raw_date > until_guard:
                continue
        rec_day = _record_day(record, top._local_dt)
        bucket = buckets.get(rec_day)
        if bucket is None:
            continue
        if source_filter is not None and record.get("source") != source_filter:
            continue
        bucket["total_tokens"] += _safe_nonneg_int(record.get("total"))
        bucket["input_tokens"] += _safe_nonneg_int(record.get("input"))
        bucket["output_tokens"] += _safe_nonneg_int(record.get("output"))
        bucket["requests"] += 1
        cost, _reasoning = _record_cost_and_parts(record, rates_table, outcomes, readers)
        if cost is not None:
            bucket["cost"] += cost

    rows = [
        {
            "date": day_key,
            "total_tokens": data["total_tokens"],
            "input_tokens": data["input_tokens"],
            "output_tokens": data["output_tokens"],
            "cost_usd": _round_cost(data["cost"]),
            "requests": data["requests"],
        }
        for day_key, data in sorted(buckets.items())
    ]

    return {
        "days": days,
        "since": since,
        "until": until,
        "timezone": config.timezone_name(),
        "source_filter": source_filter,
        "buckets": rows,
    }


def _age_seconds(observed_at, now_ts, quota_mod):
    epoch = quota_mod._epoch(observed_at)
    if epoch is None:
        return None
    delta = int(now_ts - epoch)
    return max(0, delta)


def _freshness_label(status, age):
    if status == "current":
        return "fresh" if age is not None else "unknown"
    if status == "expired":
        return "expired"
    if status == "hit":
        return "limit_hit"
    return "unavailable"


def _validate_exclude_tools(value):
    if value is None:
        return None
    if not isinstance(value, list):
        raise ToolArgumentError("exclude_tools must be a list of non-empty strings")
    if len(value) > MAX_EXCLUDE_TOOLS:
        raise ToolArgumentError(
            f"exclude_tools must contain at most {MAX_EXCLUDE_TOOLS} entries"
        )
    cleaned = []
    for item in value:
        if not isinstance(item, str) or not item.strip():
            raise ToolArgumentError("exclude_tools must be a list of non-empty strings")
        name = item.strip()
        if len(name) > MAX_EXCLUDE_TOOL_LEN:
            raise ToolArgumentError(
                f"each exclude_tools entry must be at most {MAX_EXCLUDE_TOOL_LEN} characters"
            )
        cleaned.append(name)
    return cleaned


def _validate_safety_margin_pct(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ToolArgumentError("safety_margin_pct must be a finite number in [0.0, 99.9]")
    try:
        margin = float(value)
    except (OverflowError, ValueError, TypeError):
        raise ToolArgumentError(
            "safety_margin_pct must be a finite number in [0.0, 99.9]"
        ) from None
    if not math.isfinite(margin) or margin < 0.0 or margin > 99.9:
        raise ToolArgumentError("safety_margin_pct must be a finite number in [0.0, 99.9]")
    return 0.0 if margin == 0.0 else margin


def _tool_quota_status(arguments, *, now=None):
    from . import config, quota, sources as source_registry

    _check_unexpected_keys(
        arguments,
        ("source", "include_routing", "exclude_tools", "include_batch_budget", "safety_margin_pct"),
    )
    source_filter = _validate_source(arguments.get("source"), source_registry)
    include_routing = arguments.get("include_routing", False)
    if not isinstance(include_routing, bool):
        raise ToolArgumentError("include_routing must be a boolean")
    exclude_tools = _validate_exclude_tools(arguments.get("exclude_tools"))
    include_batch_budget = arguments.get("include_batch_budget", False)
    if not isinstance(include_batch_budget, bool):
        raise ToolArgumentError("include_batch_budget must be a boolean")
    safety_margin_pct = _validate_safety_margin_pct(
        arguments["safety_margin_pct"] if "safety_margin_pct" in arguments else 15.0
    )

    current_now = (now or datetime.now(config.TZ)).astimezone(config.TZ)
    now_ts = current_now.timestamp()
    selected = [source_filter] if source_filter is not None else list(quota.DEFAULT_SOURCES)

    # Read ONLY cached quota files; never hit network, never spawn CLI probes,
    # never scan raw transcripts, and never copy cache dict keys (file paths).
    claude_official = quota.load_claude_official_cache() if "claude" in selected else None
    agy_cached = quota._load_antigravity_cache(current_now) if "antigravity" in selected else None
    scan_cache = quota._load_cache()

    claude_events = []
    codex_snapshots = []
    opencode_events = []
    claude_files = 0
    codex_files = 0

    for entry in scan_cache.values():
        if not isinstance(entry, dict):
            continue
        kind = entry.get("kind")
        items = entry.get("items")
        if not isinstance(items, list):
            continue
        if kind == "claude" and "claude" in selected:
            claude_files += 1
            claude_events.extend(item for item in items if isinstance(item, dict))
        elif kind == "codex" and "codex" in selected:
            codex_files += 1
            codex_snapshots.extend(item for item in items if isinstance(item, dict))
        elif kind == "opencode" and "opencode" in selected:
            opencode_events.extend(item for item in items if isinstance(item, dict))

    scan = {
        "claude_official": claude_official,
        "claude_events": claude_events,
        "claude_files": claude_files,
        "codex_snapshots": codex_snapshots,
        "codex_files": codex_files,
        "opencode_events": opencode_events,
        "antigravity": agy_cached,
        "parsed_files": 0,
    }
    report = quota.summarize_sources(selected, scan, [], current_now)
    grouped = defaultdict(list)
    for entry in report.get("entries") or ():
        src = entry.get("source")
        if src:
            grouped[src].append(entry)

    sources_out = []
    for src in selected:
        rows = grouped.get(src) or []
        windows = []
        best_status = "unavailable"
        best_signal = "none"
        latest_obs = None
        latest_obs_ep = None
        reason = None

        for row in rows:
            status = row.get("status") or "unavailable"
            signal = row.get("signal") or "none"
            obs = row.get("observed_at")
            obs_ep = quota._epoch(obs)
            if obs_ep is not None and (latest_obs_ep is None or obs_ep > latest_obs_ep):
                latest_obs_ep = obs_ep
                latest_obs = obs
            age = _age_seconds(obs, now_ts, quota)
            if status != "unavailable":
                windows.append({
                    "group": row.get("group"),
                    "window": row.get("window"),
                    "window_minutes": row.get("window_minutes"),
                    "used_percent": row.get("used_percent"),
                    "resets_at": row.get("resets_at"),
                    "status": status,
                    "signal": signal,
                    "observed_at": obs,
                    "age_seconds": age,
                    "freshness": _freshness_label(status, age),
                })
                if best_status == "unavailable":
                    best_status = status
                    best_signal = signal
                elif status == "current" and best_status != "current":
                    best_status = status
                    best_signal = signal
            else:
                reason = row.get("reason") or reason

        if best_status == "unavailable" and not reason:
            reason = "no_cached_quota"

        overall_age = _age_seconds(latest_obs, now_ts, quota)
        sources_out.append({
            "source": src,
            "status": best_status,
            "signal": best_signal,
            "observed_at": latest_obs,
            "age_seconds": overall_age,
            "freshness": _freshness_label(best_status, overall_age),
            "windows": windows,
            "reason": None if best_status != "unavailable" else reason,
        })

    result = {
        "generated_at": current_now.isoformat(),
        "timezone": config.timezone_name(),
        "source_filter": source_filter,
        "read_only_cache": True,
        "sources": sources_out,
    }
    if include_routing:
        result["routing_advice"] = quota.recommend_next_tool(report, exclude=exclude_tools)
    if include_batch_budget:
        from . import quota_official

        official_windows = quota.extract_official_windows_for_budget(report)
        result["batch_budget"] = quota_official.estimate_safe_batch_budget(
            official_windows,
            safety_margin_pct=safety_margin_pct,
            now=report.get("generated_at"),
        )
    return result


def _user_overrides_counts():
    from . import pricing_overrides

    store = pricing_overrides.load_overrides()
    raw_overrides = store.get("overrides") if isinstance(store, dict) else None
    overrides = raw_overrides if isinstance(raw_overrides, dict) else {}
    total = len(overrides)
    free_count = sum(
        1 for spec in overrides.values()
        if isinstance(spec, dict) and spec.get("free") is True
    )
    return total, free_count


def _validate_sources(value, source_registry):
    if value is None:
        return None
    if not isinstance(value, list):
        raise ToolArgumentError("sources must be a list of valid source names")
    if len(value) == 0:
        raise ToolArgumentError("sources must contain at least 1 valid source name")
    max_items = len(source_registry.NAMES)
    if len(value) > max_items:
        raise ToolArgumentError(
            f"sources must contain at most {max_items} entries"
        )
    choices = ", ".join(sorted(source_registry.NAMES))
    deduped = []
    seen = set()
    for item in value:
        if not isinstance(item, str) or not item.strip():
            raise ToolArgumentError(
                f"sources must contain non-empty strings; choose from {choices}"
            )
        name = item.strip()
        if name not in source_registry.NAMES:
            raise ToolArgumentError(f"unknown source in sources; choose from {choices}")
        if name not in seen:
            seen.add(name)
            deduped.append(name)
    return deduped


def _normalize_iso_timestamp(raw_ts):
    iso = raw_ts.strip()
    if not iso:
        return ""
    if iso.endswith(("Z", "z")):
        iso = iso[:-1] + "+00:00"
    else:
        sep_idx = max(iso.find("T"), iso.find("t"), iso.find(" "))
        if sep_idx != -1:
            date_part = iso[:sep_idx + 1]
            time_part = iso[sep_idx + 1:]
            match = _ISO_COMPACT_OFFSET_RE.search(time_part)
            if match is not None:
                mm = match.group(2) or "00"
                time_part = time_part[:match.start()] + f"{match.group(1)}:{mm}"
                iso = date_part + time_part
    return _ISO_FRAC_RE.sub(
        lambda m: "." + m.group(1)[1:7].ljust(6, "0"),
        iso,
        count=1,
    )


def _reindex_records_for_tz(records, tz_obj):
    reindexed = []
    for rec in records:
        if not isinstance(rec, dict):
            continue
        ts = rec.get("ts")
        if isinstance(ts, str) and ts:
            iso = _normalize_iso_timestamp(ts)
            if iso:
                try:
                    dt = datetime.fromisoformat(iso)
                    if dt.tzinfo is None:
                        dt = dt.replace(tzinfo=tz_obj)
                    else:
                        dt = dt.astimezone(tz_obj)
                    rec_copy = dict(rec)
                    rec_copy["date"] = dt.date().isoformat()
                    reindexed.append(rec_copy)
                    continue
                except ValueError:
                    pass
        reindexed.append(rec)
    return reindexed


def _build_local_path_prefix_re(config_mod, pricing_catalog_mod, pricing_overrides_mod):
    raw_candidates = [
        getattr(config_mod, "HOME", None),
        getattr(config_mod, "CACHE_DIR", None),
        os.environ.get("HOME"),
        os.environ.get("USERPROFILE"),
        os.environ.get("TOKENS_PRICING_OVERRIDES_FILE"),
        pricing_catalog_mod.catalog_cache_path(),
        pricing_overrides_mod.overrides_path(),
    ]
    prefixes = set()
    for raw in raw_candidates:
        if not isinstance(raw, str) or not raw.strip():
            continue
        stripped = raw.strip()
        variants = [stripped]
        try:
            real = os.path.realpath(stripped)
            if real and real != stripped:
                variants.append(real)
        except (OSError, ValueError):
            pass
        expanded = []
        for variant in variants:
            expanded.append(variant)
            folded = pricing_overrides_mod._rt_strip_and_redact(
                variant, "en", redact_paths=False,
            )
            if folded and folded != variant:
                expanded.append(folded)
        for variant in expanded:
            base = variant.rstrip("/\\")
            if len(base) < 2 or ("/" not in base and "\\" not in base):
                continue
            prefixes.add(base)
            prefixes.add(base.replace("\\", "/"))
            prefixes.add(base.replace("/", "\\"))
    if not prefixes:
        return None
    ordered = sorted(prefixes, key=lambda item: (-len(item), item))
    pattern = "|".join(
        re.escape(prefix) + r"(?=$|[/\\\s\"'`<>|,;\[\]])"
        for prefix in ordered
    )
    return re.compile(pattern, re.IGNORECASE)


def _redact_anchor_matches(text, anchor_re, pricing_overrides_mod):
    if not text or anchor_re is None:
        return text
    out = []
    cursor = 0
    n = len(text)
    while cursor < n:
        match = anchor_re.search(text, cursor)
        if match is None:
            out.append(text[cursor:])
            break
        start = match.start()
        m_end = match.end()
        matched = match.group(0)
        if "\\" in matched:
            sep_hint = "\\"
        elif "/" in matched:
            sep_hint = "/"
        else:
            sep_hint = ""
        path_end = pricing_overrides_mod._rt_consume_path(
            text,
            start,
            m_end,
            is_file_uri=False,
            sep_hint=sep_hint,
        )
        out.append(text[cursor:start])
        out.append("[path]")
        cursor = max(path_end, m_end)
    return "".join(out)


def _sanitize_coverage_string(
    value,
    prefix_re,
    pricing_overrides_mod,
    *,
    max_len=None,
    field_name=None,
):
    if not value:
        return ""
    # Strip ANSI/C1/control/bidi (including zero-width Cf) and redact spaced/URI/UNC paths first,
    # then apply dynamic local-prefix and user-root anchors as defense-in-depth.
    text = pricing_overrides_mod._rt_strip_and_redact(value, "en", redact_paths=True)
    text = _redact_anchor_matches(text, prefix_re, pricing_overrides_mod)
    text = _redact_anchor_matches(text, _COVERAGE_PATH_LEAK_RE, pricing_overrides_mod)
    if max_len is not None and len(text) > max_len:
        text = text[:max_len]
    if field_name == "model" and not text:
        return "unknown"
    return text


def _sanitize_coverage_tree(value, prefix_re, pricing_overrides_mod, *, field_name=None):
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("non-finite float in pricing coverage")
        return 0.0 if value == 0.0 else value
    if isinstance(value, str):
        if field_name == "command":
            limit = MAX_COVERAGE_CMD_LEN
        elif field_name == "model":
            limit = MAX_COVERAGE_MODEL_LEN
        elif field_name == "detail":
            limit = MAX_COVERAGE_DETAIL_LEN
        else:
            limit = 240
        return _sanitize_coverage_string(
            value,
            prefix_re,
            pricing_overrides_mod,
            max_len=limit,
            field_name=field_name,
        )
    if isinstance(value, (list, tuple)):
        return [
            _sanitize_coverage_tree(
                item, prefix_re, pricing_overrides_mod, field_name=field_name,
            )
            for item in value
        ]
    if isinstance(value, dict):
        return {
            key: _sanitize_coverage_tree(
                item, prefix_re, pricing_overrides_mod, field_name=key,
            )
            for key, item in value.items()
            if key not in _FORBIDDEN_COVERAGE_PATH_KEYS
        }
    return value


def _finalize_coverage_payload(
    report,
    *,
    config_mod,
    pricing_catalog_mod,
    pricing_overrides_mod,
):
    raw_models = list(report.get("models") or ())
    raw_unpriced = list(report.get("unpriced_models") or ())
    raw_recs = list(report.get("recommendations") or ())

    bounded = dict(report)
    bounded["models"] = raw_models[:MAX_COVERAGE_MODELS]
    bounded["total_model_rows"] = len(raw_models)
    bounded["models_truncated"] = len(raw_models) > MAX_COVERAGE_MODELS
    bounded["unpriced_models"] = raw_unpriced[:MAX_COVERAGE_UNPRICED_MODELS]
    bounded["unpriced_models_truncated"] = len(raw_unpriced) > MAX_COVERAGE_UNPRICED_MODELS
    bounded["recommendations"] = raw_recs[:MAX_COVERAGE_RECOMMENDATIONS]
    bounded["recommendations_truncated"] = len(raw_recs) > MAX_COVERAGE_RECOMMENDATIONS

    prefix_re = _build_local_path_prefix_re(
        config_mod, pricing_catalog_mod, pricing_overrides_mod,
    )
    return _sanitize_coverage_tree(bounded, prefix_re, pricing_overrides_mod)


def _build_pricing_coverage(
    *,
    days,
    sources_filter,
    unpriced_only,
    tz_arg,
    tz_obj,
    tz_label,
    now=None,
):
    from . import (
        config,
        pricing_catalog,
        pricing_coverage,
        pricing_overrides,
        readers,
        sources as source_registry,
    )

    current_now = (now or datetime.now(tz_obj)).astimezone(tz_obj)
    today = current_now.date()
    selected = (
        list(sources_filter)
        if sources_filter is not None
        else _resolve_sources(None, source_registry)
    )
    records = _read_records_readonly(selected, readers)
    if tz_arg is not None and records:
        records = _reindex_records_for_tz(records, tz_obj)

    report = pricing_coverage.collect_coverage(
        records=records,
        sources=sources_filter,
        days=days,
        demo=False,
        unpriced_only=unpriced_only,
        use_cache=False,
        now=today,
    )
    report["timezone"] = tz_label
    return _finalize_coverage_payload(
        report,
        config_mod=config,
        pricing_catalog_mod=pricing_catalog,
        pricing_overrides_mod=pricing_overrides,
    )


def _tool_pricing_status(arguments, *, now=None):
    from . import config, pricing_catalog, sources as source_registry

    _check_unexpected_keys(
        arguments,
        ("include_coverage", "days", "sources", "unpriced_only", "timezone"),
    )
    include_coverage = arguments.get("include_coverage", False)
    if not isinstance(include_coverage, bool):
        raise ToolArgumentError("include_coverage must be a boolean")
    days = arguments.get("days", DEFAULT_COVERAGE_DAYS)
    if (
        isinstance(days, bool)
        or not isinstance(days, int)
        or not (MIN_COVERAGE_DAYS <= days <= MAX_COVERAGE_DAYS)
    ):
        raise ToolArgumentError(
            f"days must be an integer between {MIN_COVERAGE_DAYS} and {MAX_COVERAGE_DAYS}"
        )
    sources_filter = _validate_sources(arguments.get("sources"), source_registry)
    unpriced_only = arguments.get("unpriced_only", False)
    if not isinstance(unpriced_only, bool):
        raise ToolArgumentError("unpriced_only must be a boolean")
    tz_arg = arguments.get("timezone")
    tz_obj, tz_label = _validate_timezone(tz_arg, config)

    status = pricing_catalog.status_summary()
    bundled_count = len(pricing_catalog.builtin_reference_names())
    override_count, free_override_count = _user_overrides_counts()
    # Omit local cache path from MCP output to uphold privacy-first guarantees.
    result = {
        "cache_present": bool(status.get("exists")),
        "fetched_at": status.get("updated_at"),
        "sources": list(status.get("sources") or ()),
        "total_cached_models": int(status.get("total_count") or 0),
        "bundled_official_model_count": bundled_count,
        "user_overrides_count": override_count,
        "user_free_overrides_count": free_override_count,
        "offline": bool(status.get("offline")),
    }
    if include_coverage:
        result["coverage"] = _build_pricing_coverage(
            days=days,
            sources_filter=sources_filter,
            unpriced_only=unpriced_only,
            tz_arg=tz_arg,
            tz_obj=tz_obj,
            tz_label=tz_label,
            now=now,
        )
    return result


def _tool_budget_status(arguments, *, now=None):
    from . import budget_cli, config, readers, sources as source_registry

    _check_unexpected_keys(arguments, ("timezone", "source"))
    source_filter = _validate_source(arguments.get("source"), source_registry)
    tz_arg = arguments.get("timezone")
    tz_obj, tz_label = _validate_timezone(tz_arg, config)

    current_now = (now or datetime.now(tz_obj)).astimezone(tz_obj)
    today = current_now.date()
    cfg = budget_cli.load_budget()
    selected = _resolve_sources(source_filter, source_registry)
    records = _read_records_readonly(selected, readers)

    if tz_arg is not None and records:
        reindexed = []
        for rec in records:
            if not isinstance(rec, dict):
                continue
            ts = rec.get("ts")
            if isinstance(ts, str) and ts:
                try:
                    dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
                    if dt.tzinfo is None:
                        dt = dt.replace(tzinfo=tz_obj)
                    else:
                        dt = dt.astimezone(tz_obj)
                    rec_copy = dict(rec)
                    rec_copy["date"] = dt.date().isoformat()
                    reindexed.append(rec_copy)
                    continue
                except ValueError:
                    pass
            reindexed.append(rec)
        records = reindexed

    report = budget_cli.compute_status(
        records,
        today=today,
        tz_name=tz_label,
        budget_cfg=cfg,
        sources_filter=[source_filter] if source_filter is not None else None,
    )
    # Strip local filesystem path to uphold MCP privacy-first guarantees.
    report.pop("config_path", None)
    report["source_filter"] = source_filter
    return report


def _period_inputs(arguments, now, *, private=False, extra_allowed=()):
    from . import config, readers, sources as source_registry

    _check_unexpected_keys(
        arguments,
        ("period", "source", "timezone", "anonymize") + tuple(extra_allowed),
    )
    period = arguments.get("period", "week")
    if not isinstance(period, str) or period not in VALID_DIFF_PERIODS:
        choices = ", ".join(VALID_DIFF_PERIODS)
        raise ToolArgumentError(f"period must be one of {choices}")
    source_filter = _validate_source(arguments.get("source"), source_registry)
    tz_arg = arguments.get("timezone")
    tz_obj, tz_label = _validate_timezone(tz_arg, config)
    anonymize = arguments.get("anonymize", private)
    if not isinstance(anonymize, bool):
        raise ToolArgumentError("anonymize must be a boolean")

    today = (now or datetime.now(tz_obj)).astimezone(tz_obj).date()
    selected = _resolve_sources(source_filter, source_registry)
    return _read_records_readonly(selected, readers), dict(
        period=period,
        sources=[source_filter] if source_filter is not None else None,
        anonymize=anonymize,
        today=today,
        tz_name=tz_label if tz_arg is not None else None,
    )


def _tool_cost_audit(arguments, *, now=None):
    from . import audit_cli, config

    include_cache_roi = arguments.get("include_cache_roi", False)
    if not isinstance(include_cache_roi, bool):
        raise ToolArgumentError("include_cache_roi must be a boolean")
    records, options = _period_inputs(
        arguments, now, private=True, extra_allowed=("include_cache_roi",),
    )
    report = audit_cli.build_audit(records, **options)
    if include_cache_roi:
        from . import audit_core, outcomes

        tz_obj, _tz_label = _validate_timezone(arguments.get("timezone"), config)
        period_records, _cur_window = audit_cli._filter_period_records(
            records,
            period=options["period"],
            sources=options["sources"],
            today=options["today"],
            tz=tz_obj,
        )
        rates_table = outcomes._reference_rates()
        report["cache_efficiency"] = audit_core.analyze_cache_efficiency(
            period_records,
            rates_table=rates_table,
            anonymize=options["anonymize"],
        )
    return report


def _tool_period_diff(arguments, *, now=None):
    from . import diff_cli

    records, options = _period_inputs(arguments, now)
    anonymize = options["anonymize"]
    diff = diff_cli.build_diff(records, **options)
    models = diff["models"][:MAX_TOP_MODELS]
    if anonymize:
        aliases = _ModelAliases()
        for row in models:
            alias = aliases.get(row.get("model"))
            row["model"] = alias
            row["label"] = alias
    diff["models"] = models
    return diff


def _cache_hit_rate(tokens):
    denom = (
        tokens["input"]
        + tokens["cache_read"]
        + tokens["cache_write"]
    )
    if denom <= 0:
        return None
    return round(tokens["cache_read"] / denom, 6)


def _clean_text_snippet(value, limit=80):
    text = str(value).replace("\x00", "").replace("\r", " ").replace("\n", " ")
    return text[:limit]


def _sanitize_label_text(value, limit=96):
    if not isinstance(value, str):
        return ""
    cleaned = _CONTROL_BIDI_RE.sub("", value).strip()
    return cleaned[:limit]


def _sanitize_project_report(report, anonymize):
    clean_sources = [] if anonymize else [
        _sanitize_label_text(src, 32)
        for src in (report.get("sources_filter") or ())
        if isinstance(src, str) and _sanitize_label_text(src, 32)
    ]
    raw_win = report.get("window")
    win = dict(raw_win) if isinstance(raw_win, dict) else {}
    win["timezone"] = _sanitize_label_text(win.get("timezone"), 64) or "local"

    clean_projects = []
    for raw_row in report.get("projects") or ():
        if not isinstance(raw_row, dict):
            continue
        row = dict(raw_row)
        unassigned = bool(row.get("unassigned"))
        if unassigned:
            row["project"] = "(unassigned)"
        else:
            raw_proj = row.get("project")
            proj_str = raw_proj if isinstance(raw_proj, str) else ""
            base = proj_str.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
            cleaned_base = _sanitize_label_text(base, 64)
            if not cleaned_base or cleaned_base in (".", "..") or cleaned_base == "(unassigned)":
                row["project"] = "(unassigned)"
                row["unassigned"] = True
            else:
                row["project"] = cleaned_base
        row["top_tool"] = _sanitize_label_text(row.get("top_tool"), 32) or "unknown"
        row["top_model"] = _sanitize_label_text(row.get("top_model"), 96) or "unknown"
        clean_projects.append(row)

    out = dict(report)
    out["anonymized"] = bool(anonymize)
    out["sources_filter"] = clean_sources
    out["window"] = win
    out["projects"] = clean_projects
    return out


def _validate_nonempty_str(value, field):
    if not isinstance(value, str) or not value.strip():
        raise ToolArgumentError(f"{field} must be a non-empty string")
    return value.strip()


def _validate_prompt_lang(value):
    if value is None:
        return "en"
    if not isinstance(value, str) or value not in VALID_PROMPT_LANGS:
        choices = ", ".join(VALID_PROMPT_LANGS)
        raise ToolArgumentError(f"lang must be one of {choices}")
    return value


def _validate_prompt_bool(value, field, default=True):
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        norm = value.strip().lower()
        if norm == "true":
            return True
        if norm == "false":
            return False
    raise ToolArgumentError(f"{field} must be a boolean (true or false)")


def _tool_compare_models(arguments, *, now=None):
    from . import compare_cli, config, readers, sources as source_registry

    _check_unexpected_keys(arguments, ("to", "from_model", "period", "source", "timezone"))
    if "to" not in arguments:
        raise ToolArgumentError("to is required")
    target_model = _validate_nonempty_str(arguments.get("to"), "to")

    from_model_raw = arguments.get("from_model")
    from_model = None
    if from_model_raw is not None:
        from_model = _validate_nonempty_str(from_model_raw, "from_model")

    period = arguments.get("period", "week")
    if not isinstance(period, str) or period not in VALID_PERIODS:
        choices = ", ".join(VALID_PERIODS)
        raise ToolArgumentError(f"period must be one of {choices}")
    source_filter = _validate_source(arguments.get("source"), source_registry)
    tz_arg = arguments.get("timezone")
    tz_obj, tz_label = _validate_timezone(tz_arg, config)

    current_now = (now or datetime.now(tz_obj)).astimezone(tz_obj)
    today = current_now.date()
    selected = _resolve_sources(source_filter, source_registry)
    records = _read_records_readonly(selected, readers)
    if from_model is not None:
        records = [
            rec for rec in records
            if isinstance(rec, dict) and str(rec.get("model") or "") == from_model
        ]

    report = compare_cli.build_compare(
        records,
        period=period,
        models=[target_model],
        sources=[source_filter] if source_filter is not None else None,
        today=today,
        tz_name=tz_label if tz_arg is not None else None,
    )
    row = report["models"][0] if report.get("models") else None
    if row is None or not row.get("known"):
        raise ToolArgumentError(
            "unknown or unpriced target model; "
            "check local catalog coverage with tokens_pricing_status or tokens://pricing/health"
        )
    workload = report.get("workload")
    if isinstance(workload, dict) and isinstance(workload.get("actual_models"), list):
        workload["actual_models"] = [
            _clean_text_snippet(name, 120) for name in workload["actual_models"]
        ]
    report["target_model"] = target_model
    report["from_model"] = from_model
    return report


def _tool_project_breakdown(arguments, *, now=None):
    from . import config, projects_cli, readers, sources as source_registry

    _check_unexpected_keys(arguments, ("period", "sort", "limit", "source", "timezone", "anonymize"))
    period = arguments.get("period", "week")
    if not isinstance(period, str) or period not in VALID_PERIODS:
        choices = ", ".join(VALID_PERIODS)
        raise ToolArgumentError(f"period must be one of {choices}")
    sort_by = arguments.get("sort", "cost")
    if not isinstance(sort_by, str) or sort_by not in VALID_PROJECT_SORTS:
        choices = ", ".join(VALID_PROJECT_SORTS)
        raise ToolArgumentError(f"sort must be one of {choices}")
    limit = arguments.get("limit", DEFAULT_PROJECT_LIMIT)
    if (
        isinstance(limit, bool)
        or not isinstance(limit, int)
        or not (MIN_PROJECT_LIMIT <= limit <= MAX_PROJECT_LIMIT)
    ):
        raise ToolArgumentError(
            f"limit must be an integer between {MIN_PROJECT_LIMIT} and {MAX_PROJECT_LIMIT}"
        )
    source_filter = _validate_source(arguments.get("source"), source_registry)
    tz_arg = arguments.get("timezone")
    tz_obj, tz_label = _validate_timezone(tz_arg, config)
    anonymize = arguments.get("anonymize", True)
    if not isinstance(anonymize, bool):
        raise ToolArgumentError("anonymize must be a boolean")

    today = (now or datetime.now(tz_obj)).astimezone(tz_obj).date()
    selected = _resolve_sources(source_filter, source_registry)
    records = _read_records_readonly(selected, readers)
    report = projects_cli.build_projects(
        records,
        period=period,
        sources=[source_filter] if source_filter is not None else None,
        sort_by=sort_by,
        limit=limit,
        today=today,
        tz_name=tz_label if tz_arg is not None else None,
        anonymize=anonymize,
        demo=False,
    )
    return _sanitize_project_report(report, anonymize)


_TOOLS = {
    "tokens_usage_summary": _tool_usage_summary,
    "tokens_daily_usage": _tool_daily_usage,
    "tokens_quota_status": _tool_quota_status,
    "tokens_pricing_status": _tool_pricing_status,
    "tokens_budget_status": _tool_budget_status,
    "tokens_period_diff": _tool_period_diff,
    "tokens_compare_models": _tool_compare_models,
    "tokens_cost_audit": _tool_cost_audit,
    "tokens_project_breakdown": _tool_project_breakdown,
}


# ---------------------------------------------------------------------------
# Read-only MCP resources (tokens://*)
# ---------------------------------------------------------------------------

def _resource_definitions():
    return [
        {
            "uri": "tokens://summary/today",
            "name": "Today's usage summary",
            "description": (
                "Aggregate token counts, requests, estimated USD spend, cache hit rate, "
                "and top tools/models for today (read-only, no paths or prompts)."
            ),
            "mimeType": "application/json",
        },
        {
            "uri": "tokens://summary/week",
            "name": "7-day usage summary",
            "description": (
                "Aggregate token counts, requests, estimated USD spend, cache hit rate, "
                "and top tools/models for the last 7 days (read-only, no paths or prompts)."
            ),
            "mimeType": "application/json",
        },
        {
            "uri": "tokens://summary/month",
            "name": "30-day usage summary",
            "description": (
                "Aggregate token counts, requests, estimated USD spend, cache hit rate, "
                "and top tools/models for the last 30 days (read-only, no paths or prompts)."
            ),
            "mimeType": "application/json",
        },
        {
            "uri": "tokens://budget/status",
            "name": "Budget status",
            "description": (
                "Current monthly, daily, and per-tool monthly spend targets, "
                "estimated spend, burn rate, projected cap-hit date, per-source "
                "spend attribution, and warning state without any local config file paths."
            ),
            "mimeType": "application/json",
        },
        {
            "uri": "tokens://models/top",
            "name": "Top models (30 days)",
            "description": (
                "Top models over the last 30 days with token totals, request counts, "
                "estimated USD spend, and priced flags."
            ),
            "mimeType": "application/json",
        },
        {
            "uri": "tokens://pricing/health",
            "name": "Pricing catalog health",
            "description": (
                "Local pricing catalog schema version, cache counts, bundled official "
                "count, user override counts, and unpriced model summary (no local paths or URLs)."
            ),
            "mimeType": "application/json",
        },
        {
            "uri": "tokens://pricing/coverage",
            "name": "Pricing coverage audit (30 days)",
            "description": (
                "Read-only 30-day pricing coverage audit across all 6 tiers "
                "(override, official, catalog, estimate, free, unpriced), per-source "
                "coverage, bounded model breakdowns, and sanitized fix recommendations "
                "(zero network, no local paths)."
            ),
            "mimeType": "application/json",
        },
        {
            "uri": "tokens://projects/top",
            "name": "Top projects (7 days, anonymized)",
            "description": (
                "Anonymized top 10 projects over the last 7 days with aggregate spend shares, "
                "token totals, call counts, and cache efficiency (no repo names, paths, prompts, or session IDs)."
            ),
            "mimeType": "application/json",
        },
    ]


def _resource_summary(period, *, now=None):
    summary = _tool_usage_summary({"period": period}, now=now)
    summary["cache_hit_rate"] = _cache_hit_rate(summary["tokens"])
    return summary


def _resource_budget_status(*, now=None):
    return _tool_budget_status({}, now=now)


def _resource_models_top(*, now=None):
    summary = _tool_usage_summary({"period": "month"}, now=now)
    return {
        "period": "month",
        "since": summary["since"],
        "until": summary["until"],
        "timezone": summary["timezone"],
        "requests": summary["requests"],
        "total_tokens": summary["tokens"]["total"],
        "cost_usd": summary["cost_usd"],
        "pricing": summary["pricing"],
        "models": summary["top_models"],
    }


def _resource_pricing_health(*, now=None):
    from . import config, outcomes, pricing_catalog, readers, sources as source_registry, top

    status = pricing_catalog.status_summary()
    bundled_count = len(pricing_catalog.builtin_reference_names())
    today = (now or datetime.now(config.TZ)).astimezone(config.TZ).date()
    since, until = _period_bounds("month", today)
    since_guard = (date.fromisoformat(since) - timedelta(days=1)).isoformat()
    until_guard = (date.fromisoformat(until) + timedelta(days=1)).isoformat()

    selected = _resolve_sources(None, source_registry)
    records = _read_records_readonly(selected, readers)
    rates_table = outcomes._reference_rates()

    priced_models = set()
    unpriced_models = set()
    unpriced_tokens = 0
    for record in records:
        if not isinstance(record, dict):
            continue
        raw_date = record.get("date")
        if isinstance(raw_date, str) and len(raw_date) == 10:
            if raw_date < since_guard or raw_date > until_guard:
                continue
        rec_day = _record_day(record, top._local_dt)
        if rec_day is None or rec_day < since or rec_day > until:
            continue
        model = record.get("model")
        model_name = _clean_text_snippet(model, 120) if isinstance(model, str) and model else "unknown"
        cost, _reasoning = _record_cost_and_parts(record, rates_table, outcomes, readers)
        if cost is not None:
            priced_models.add(model_name)
        else:
            unpriced_models.add(model_name)
            unpriced_tokens += _safe_nonneg_int(record.get("total"))

    unpriced_only = sorted(unpriced_models - priced_models)
    override_count, free_override_count = _user_overrides_counts()
    return {
        "catalog_schema": int(pricing_catalog.CATALOG_SCHEMA),
        "cache_present": bool(status.get("exists")),
        "fetched_at": status.get("updated_at"),
        "sources": list(status.get("sources") or ()),
        "total_cached_models": int(status.get("total_count") or 0),
        "bundled_official_model_count": bundled_count,
        "user_overrides_count": override_count,
        "user_free_overrides_count": free_override_count,
        "offline": bool(status.get("offline")),
        "window_period": "month",
        "unpriced_model_count": len(unpriced_only),
        "unpriced_models": unpriced_only[:MAX_UNPRICED_MODELS],
        "unpriced_tokens": unpriced_tokens,
    }


def _resource_pricing_coverage(*, now=None):
    from . import config

    tz_obj, tz_label = _validate_timezone(None, config)
    return _build_pricing_coverage(
        days=DEFAULT_COVERAGE_DAYS,
        sources_filter=None,
        unpriced_only=False,
        tz_arg=None,
        tz_obj=tz_obj,
        tz_label=tz_label,
        now=now,
    )


def _resource_projects_top(*, now=None):
    return _tool_project_breakdown(
        {
            "period": "week",
            "sort": "cost",
            "limit": DEFAULT_PROJECT_LIMIT,
            "anonymize": True,
        },
        now=now,
    )


_RESOURCES = {
    "tokens://summary/today": lambda *, now=None: _resource_summary("day", now=now),
    "tokens://summary/week": lambda *, now=None: _resource_summary("week", now=now),
    "tokens://summary/month": lambda *, now=None: _resource_summary("month", now=now),
    "tokens://budget/status": _resource_budget_status,
    "tokens://models/top": _resource_models_top,
    "tokens://pricing/health": _resource_pricing_health,
    "tokens://pricing/coverage": _resource_pricing_coverage,
    "tokens://projects/top": _resource_projects_top,
}


# ---------------------------------------------------------------------------
# Bilingual grounded MCP prompts
# ---------------------------------------------------------------------------

def _prompt_definitions():
    return [
        {
            "name": "weekly-spend-review",
            "description": (
                "Structured cost review grounded in sanitized usage summary and "
                "period-over-period diff JSON (English or Chinese)."
            ),
            "arguments": [
                {
                    "name": "lang",
                    "description": "Prompt language: en (default) or zh.",
                    "required": False,
                },
                {
                    "name": "period",
                    "description": "Window to review: day, week (default), or month.",
                    "required": False,
                },
            ],
        },
        {
            "name": "model-switch-advisor",
            "description": (
                "Analyze potential savings and trade-offs of switching models using "
                "offline simulation or top-model pricing data (English or Chinese)."
            ),
            "arguments": [
                {
                    "name": "target_model",
                    "description": "Optional target model id to simulate with offline reference rates.",
                    "required": False,
                },
                {
                    "name": "period",
                    "description": "Workload window: day, week (default), month, or all.",
                    "required": False,
                },
                {
                    "name": "lang",
                    "description": "Prompt language: en (default) or zh.",
                    "required": False,
                },
            ],
        },
        {
            "name": "budget-health-check",
            "description": (
                "Assess budget pacing, daily burn rate, projected month-end spend, "
                "and unpriced token exposure (English or Chinese)."
            ),
            "arguments": [
                {
                    "name": "lang",
                    "description": "Prompt language: en (default) or zh.",
                    "required": False,
                },
            ],
        },
        {
            "name": "project-spend-breakdown",
            "description": (
                "Analyze where AI coding spend went by project using only sanitized "
                "project breakdown aggregates (English or Chinese, anonymized by default)."
            ),
            "arguments": [
                {
                    "name": "period",
                    "description": "Window to analyze: day, week (default), month, or all.",
                    "required": False,
                },
                {
                    "name": "lang",
                    "description": "Prompt language: en (default) or zh.",
                    "required": False,
                },
                {
                    "name": "anonymize",
                    "description": "Pseudonymize project, tool, and model names: true (default) or false.",
                    "required": False,
                },
            ],
        },
    ]


def _prompt_weekly_spend_review(arguments, *, now=None):
    _check_unexpected_keys(arguments, ("lang", "period"))
    lang = _validate_prompt_lang(arguments.get("lang"))
    period = arguments.get("period", "week")
    if not isinstance(period, str) or period not in VALID_DIFF_PERIODS:
        choices = ", ".join(VALID_DIFF_PERIODS)
        raise ToolArgumentError(f"period must be one of {choices}")

    summary = _resource_summary(period, now=now)
    diff = _tool_period_diff({"period": period}, now=now)
    summary_json = json.dumps(summary, ensure_ascii=False, indent=2, allow_nan=False)
    diff_json = json.dumps(diff, ensure_ascii=False, indent=2, allow_nan=False)

    if lang == "zh":
        description = "基于脱敏聚合用量与周期对比数据的费用复盘"
        text = (
            f"请基于以下本地脱敏聚合数据，对我的 {period} 周期 AI CLI token 花费做一次结构化复盘。\n"
            "要求：\n"
            "1. 总结总花费、总 token、请求数、缓存命中率以及环比变化。\n"
            "2. 指出推动费用变化最大的工具来源和模型。\n"
            "3. 明确标注未估价 token（若有），切勿将其视为 $0。\n"
            "4. 给出 2-3 条具体、可执行的降本或缓存优化建议。\n\n"
            f"### 聚合用量摘要 (summary)\n```json\n{summary_json}\n```\n\n"
            f"### 周期环比对比 (diff)\n```json\n{diff_json}\n```"
        )
    else:
        description = "Structured spend review grounded in sanitized summary and period diff data"
        text = (
            f"Review my AI CLI token spend for the '{period}' window using only the "
            "sanitized local aggregate data below.\n"
            "Please cover:\n"
            "1. Total estimated USD cost, tokens, requests, cache hit rate, and period-over-period change.\n"
            "2. Biggest spend and volume drivers by source and model.\n"
            "3. Explicit note of any unpriced tokens (never treat them as $0).\n"
            "4. Two to three concrete, actionable cost or caching optimizations.\n\n"
            f"### Aggregate Summary\n```json\n{summary_json}\n```\n\n"
            f"### Period-over-Period Diff\n```json\n{diff_json}\n```"
        )
    return {
        "description": description,
        "messages": [
            {"role": "user", "content": {"type": "text", "text": text}},
        ],
    }


def _prompt_model_switch_advisor(arguments, *, now=None):
    from . import compare_cli, outcomes

    _check_unexpected_keys(arguments, ("target_model", "period", "lang"))
    lang = _validate_prompt_lang(arguments.get("lang"))
    period = arguments.get("period", "week")
    if not isinstance(period, str) or period not in VALID_PERIODS:
        choices = ", ".join(VALID_PERIODS)
        raise ToolArgumentError(f"period must be one of {choices}")
    target_raw = arguments.get("target_model")
    target_model = (
        _validate_nonempty_str(target_raw, "target_model")
        if target_raw is not None else None
    )

    if target_model is not None:
        grounded_label_en = f"Offline Simulation for `{target_model}`"
        grounded_label_zh = f"`{target_model}` 离线成本模拟"
        grounded = _tool_compare_models({"to": target_model, "period": period}, now=now)
    else:
        summary = _tool_usage_summary({"period": period}, now=now)
        pricing_info = _tool_pricing_status({})
        rates_table = outcomes._reference_rates()
        candidates = [m for m in compare_cli.DEFAULT_BASKET if m in rates_table]
        grounded_label_en = "Top Models & Available Pricing Summary"
        grounded_label_zh = "常用模型与本地参考价摘要"
        grounded = {
            "period": period,
            "since": summary["since"],
            "until": summary["until"],
            "requests": summary["requests"],
            "cost_usd": summary["cost_usd"],
            "pricing": summary["pricing"],
            "top_models": summary["top_models"],
            "pricing_status": pricing_info,
            "benchmark_candidates": candidates,
        }

    grounded_json = json.dumps(grounded, ensure_ascii=False, indent=2, allow_nan=False)
    if lang == "zh":
        description = "基于本地参考价的模型切换成本评估建议"
        text = (
            f"请根据以下脱敏本地聚合数据，评估我在 {period} 周期内切换模型的可行性与成本影响。\n"
            "要求：\n"
            "1. 分析当前真实负载与缓存占比，说明估算金额和未估价部分（若有）。\n"
            "2. 如果包含目标模型模拟结果，说明差额、覆盖度（missing_parts）以及是否值得切换。\n"
            "3. 如果未指定目标模型，从基准候选列表中推荐 1-2 个适合降本对比的模型并说明理由。\n"
            "4. 提醒仅基于相同 token 数离线估算，未计入分词器与质量差异。\n\n"
            f"### {grounded_label_zh}\n```json\n{grounded_json}\n```"
        )
    else:
        description = "Model switch savings and trade-off advisor grounded in offline reference rates"
        text = (
            f"Evaluate model-switching options for my '{period}' workload using only "
            "the sanitized local aggregate data below.\n"
            "Please cover:\n"
            "1. Current workload shape (cost, cache share, and any unpriced tokens).\n"
            "2. If a target simulation is provided, explain the cost delta, coverage/missing_parts, and trade-offs.\n"
            "3. If no target model was specified, suggest 1-2 candidate models worth simulating from benchmark_candidates.\n"
            "4. Note that offline simulation replays identical token counts without modeling tokenization or quality differences.\n\n"
            f"### {grounded_label_en}\n```json\n{grounded_json}\n```"
        )
    return {
        "description": description,
        "messages": [
            {"role": "user", "content": {"type": "text", "text": text}},
        ],
    }


def _prompt_budget_health_check(arguments, *, now=None):
    _check_unexpected_keys(arguments, ("lang",))
    lang = _validate_prompt_lang(arguments.get("lang"))
    budget = _tool_budget_status({}, now=now)
    budget_json = json.dumps(budget, ensure_ascii=False, indent=2, allow_nan=False)

    if lang == "zh":
        description = "基于本地脱敏预算状态的预算健康度检查"
        text = (
            "请根据以下脱敏预算状态 JSON，评估我当前的 AI CLI 花费节奏与预算风险。\n"
            "要求：\n"
            "1. 总结本月与今日已花费、日均消耗、预计月末花费及预算使用率（若已配置）。\n"
            "2. 指出告警状态以及未估价 token 占比可能带来的低估风险。\n"
            "3. 给出 2 条简明建议（例如调整预算上限、控制高成本模型使用或优化缓存）。\n\n"
            f"### 预算状态\n```json\n{budget_json}\n```"
        )
    else:
        description = "Budget pacing and risk assessment grounded in sanitized local budget status"
        text = (
            "Assess my AI CLI spend pacing and budget health using only the sanitized "
            "budget status JSON below.\n"
            "Please cover:\n"
            "1. Month-to-date and daily spend, daily burn rate, projected month-end spend, and limit utilization (if configured).\n"
            "2. Warning state and any underestimation risk from unpriced tokens.\n"
            "3. Two concise recommendations (budget threshold tuning, model mix, or cache hygiene).\n\n"
            f"### Budget Status\n```json\n{budget_json}\n```"
        )
    return {
        "description": description,
        "messages": [
            {"role": "user", "content": {"type": "text", "text": text}},
        ],
    }


def _prompt_project_spend_breakdown(arguments, *, now=None):
    _check_unexpected_keys(arguments, ("period", "lang", "anonymize"))
    lang = _validate_prompt_lang(arguments.get("lang"))
    period = arguments.get("period", "week")
    if not isinstance(period, str) or period not in VALID_PERIODS:
        choices = ", ".join(VALID_PERIODS)
        raise ToolArgumentError(f"period must be one of {choices}")
    anonymize = _validate_prompt_bool(arguments.get("anonymize"), "anonymize", default=True)

    breakdown = _tool_project_breakdown(
        {
            "period": period,
            "sort": "cost",
            "limit": DEFAULT_PROJECT_LIMIT,
            "anonymize": anonymize,
        },
        now=now,
    )
    breakdown_json = json.dumps(breakdown, ensure_ascii=False, indent=2, allow_nan=False)

    if lang == "zh":
        description = "基于脱敏项目聚合花费数据的编码支出分布分析"
        text = (
            f"请仅基于以下本地脱敏项目花费聚合 JSON，分析我在 {period} 周期内的 AI 编程支出分布。\n"
            "要求：\n"
            "1. 总结花费最高的项目及其花费占比、Token 占比、调用次数与缓存命中率。\n"
            "2. 明确指出未估价 Token 或未归属（(unassigned)）用量，切勿将未估价部分视为 $0。\n"
            "3. 说明主导高花费项目的工具/模型组合（若 anonymized 为 true，请保留假名代号）。\n"
            "4. 给出 2-3 条具体、可执行的降本或缓存优化建议，且不要请求读取原始日志或本地路径。\n\n"
            f"### 项目花费分布\n```json\n{breakdown_json}\n```"
        )
    else:
        description = "Project spend analysis grounded in sanitized local project breakdown aggregates"
        text = (
            f"Analyze where my AI coding spend went for the '{period}' window using only "
            "the sanitized local project breakdown JSON below.\n"
            "Please cover:\n"
            "1. Top spending projects, their cost/token shares, call counts, and cache hit rates.\n"
            "2. Flag any unpriced tokens or (unassigned) usage (never treat unpriced tokens as $0).\n"
            "3. Tool/model mix driving the largest projects (keep aliases as-is when anonymized is true).\n"
            "4. Two to three actionable cost or caching optimizations without reading raw logs or local paths.\n\n"
            f"### Project Spend Breakdown\n```json\n{breakdown_json}\n```"
        )
    return {
        "description": description,
        "messages": [
            {"role": "user", "content": {"type": "text", "text": text}},
        ],
    }


_PROMPTS = {
    "weekly-spend-review": _prompt_weekly_spend_review,
    "model-switch-advisor": _prompt_model_switch_advisor,
    "budget-health-check": _prompt_budget_health_check,
    "project-spend-breakdown": _prompt_project_spend_breakdown,
}


def _jsonrpc_result(req_id, result):
    return {"jsonrpc": JSONRPC_VERSION, "id": req_id, "result": result}


def _jsonrpc_error(req_id, code, message):
    return {
        "jsonrpc": JSONRPC_VERSION,
        "id": req_id,
        "error": {"code": code, "message": message},
    }


def _tool_error_result(message):
    return {
        "content": [{"type": "text", "text": message}],
        "isError": True,
    }


def _is_valid_id(value):
    return value is None or isinstance(value, str) or (
        isinstance(value, int) and not isinstance(value, bool)
    )


def handle_message(raw_text, *, err_stream=None):
    """Process one JSON-RPC 2.0 message string; return response dict or None."""
    try:
        msg = json.loads(raw_text)
    except (ValueError, TypeError, RecursionError):
        return _jsonrpc_error(None, PARSE_ERROR, "Parse error")

    if not isinstance(msg, dict):
        return _jsonrpc_error(None, INVALID_REQUEST, "Invalid Request")

    has_id = "id" in msg
    req_id = msg.get("id")
    if has_id and not _is_valid_id(req_id):
        return _jsonrpc_error(None, INVALID_REQUEST, "Invalid Request")

    if msg.get("jsonrpc") != JSONRPC_VERSION:
        return _jsonrpc_error(req_id if has_id else None, INVALID_REQUEST, "Invalid Request")

    method = msg.get("method")
    if not isinstance(method, str) or not method:
        return _jsonrpc_error(req_id if has_id else None, INVALID_REQUEST, "Invalid Request")

    # Notifications carry no id and must never receive a response.
    if not has_id:
        return None

    params = msg.get("params")
    if method == "initialize":
        if params is not None and not isinstance(params, dict):
            return _jsonrpc_error(req_id, INVALID_PARAMS, "Invalid params")
        client_proto = (params or {}).get("protocolVersion")
        proto = (client_proto if isinstance(client_proto, str) and client_proto.strip()
                 else DEFAULT_PROTOCOL_VERSION)
        return _jsonrpc_result(req_id, {
            "protocolVersion": proto,
            "capabilities": {
                "tools": {},
                "resources": {"subscribe": False, "listChanged": False},
                "prompts": {"listChanged": False},
            },
            "serverInfo": {"name": SERVER_NAME, "version": __version__},
        })

    if method == "ping":
        return _jsonrpc_result(req_id, {})

    if method == "resources/list":
        if params is not None and not isinstance(params, dict):
            return _jsonrpc_error(req_id, INVALID_PARAMS, "Invalid params")
        return _jsonrpc_result(req_id, {"resources": _resource_definitions()})

    if method == "resources/read":
        if not isinstance(params, dict):
            return _jsonrpc_error(req_id, INVALID_PARAMS, "Invalid params")
        uri = params.get("uri")
        if not isinstance(uri, str) or not uri.strip():
            return _jsonrpc_error(req_id, INVALID_PARAMS, "Invalid params: uri must be a non-empty string")
        uri = uri.strip()
        handler = _RESOURCES.get(uri)
        if handler is None:
            valid_uris = ", ".join(_RESOURCES)
            return _jsonrpc_error(
                req_id,
                INVALID_PARAMS,
                f"Unknown resource URI; choose from {valid_uris}",
            )
        try:
            payload = handler()
        except Exception as exc:
            if err_stream is not None:
                try:
                    err_stream.write(f"tokens mcp: resource {uri} failed ({type(exc).__name__})\n")
                    err_stream.flush()
                except OSError:
                    pass
            return _jsonrpc_error(req_id, INTERNAL_ERROR, f"Internal error ({type(exc).__name__})")
        return _jsonrpc_result(req_id, {
            "contents": [
                {
                    "uri": uri,
                    "mimeType": "application/json",
                    "text": json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False),
                }
            ]
        })

    if method == "prompts/list":
        if params is not None and not isinstance(params, dict):
            return _jsonrpc_error(req_id, INVALID_PARAMS, "Invalid params")
        return _jsonrpc_result(req_id, {"prompts": _prompt_definitions()})

    if method == "prompts/get":
        if not isinstance(params, dict):
            return _jsonrpc_error(req_id, INVALID_PARAMS, "Invalid params")
        prompt_name = params.get("name")
        if not isinstance(prompt_name, str) or not prompt_name.strip():
            return _jsonrpc_error(req_id, INVALID_PARAMS, "Invalid params: prompt name required")
        prompt_name = prompt_name.strip()
        arguments = params.get("arguments")
        if arguments is None:
            arguments = {}
        if not isinstance(arguments, dict):
            return _jsonrpc_error(req_id, INVALID_PARAMS, "Invalid params: arguments must be an object")
        handler = _PROMPTS.get(prompt_name)
        if handler is None:
            valid_prompts = ", ".join(_PROMPTS)
            return _jsonrpc_error(
                req_id,
                INVALID_PARAMS,
                f"Unknown prompt; choose from {valid_prompts}",
            )
        try:
            result = handler(arguments)
        except ToolArgumentError as exc:
            return _jsonrpc_error(req_id, INVALID_PARAMS, f"Invalid params: {exc}")
        except Exception as exc:
            if err_stream is not None:
                try:
                    err_stream.write(f"tokens mcp: prompt {prompt_name} failed ({type(exc).__name__})\n")
                    err_stream.flush()
                except OSError:
                    pass
            return _jsonrpc_error(req_id, INTERNAL_ERROR, f"Internal error ({type(exc).__name__})")
        return _jsonrpc_result(req_id, result)

    if method == "tools/list":
        if params is not None and not isinstance(params, dict):
            return _jsonrpc_error(req_id, INVALID_PARAMS, "Invalid params")
        return _jsonrpc_result(req_id, {"tools": _tool_definitions()})

    if method == "tools/call":
        if not isinstance(params, dict):
            return _jsonrpc_error(req_id, INVALID_PARAMS, "Invalid params")
        tool_name = params.get("name")
        if not isinstance(tool_name, str) or not tool_name:
            return _jsonrpc_error(req_id, INVALID_PARAMS, "Invalid params: tool name required")
        arguments = params.get("arguments")
        if arguments is None:
            arguments = {}
        if not isinstance(arguments, dict):
            return _jsonrpc_error(req_id, INVALID_PARAMS, "Invalid params: arguments must be an object")
        handler = _TOOLS.get(tool_name)
        if handler is None:
            return _jsonrpc_result(req_id, _tool_error_result(f"Unknown tool: {tool_name}"))
        try:
            payload = handler(arguments)
        except ToolArgumentError as exc:
            return _jsonrpc_result(req_id, _tool_error_result(str(exc)))
        except Exception as exc:
            if err_stream is not None:
                try:
                    err_stream.write(f"tokens mcp: tool {tool_name} failed ({type(exc).__name__})\n")
                    err_stream.flush()
                except OSError:
                    pass
            return _jsonrpc_error(req_id, INTERNAL_ERROR, f"Internal error ({type(exc).__name__})")
        return _jsonrpc_result(req_id, {
            "content": [
                {
                    "type": "text",
                    "text": json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False),
                }
            ],
            "structuredContent": payload,
            "isError": False,
        })

    return _jsonrpc_error(req_id, METHOD_NOT_FOUND, f"Method not found: {method}")


def _write_framed(out_stream, response, framing):
    body = json.dumps(response, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
    if framing == "content-length":
        header = f"Content-Length: {len(body)}\r\n\r\n".encode("ascii")
        out_stream.write(header + body)
    else:
        out_stream.write(body + b"\n")
    out_stream.flush()


def _read_exact(stream, length):
    chunks = []
    remaining = length
    while remaining > 0:
        chunk = stream.read(remaining)
        if not chunk:
            break
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def serve_stdio(*, in_stream=None, out_stream=None, err_stream=None):
    """Run the JSON-RPC 2.0 MCP loop supporting NDJSON and Content-Length framing."""
    inp = sys.stdin.buffer if in_stream is None else in_stream
    out = sys.stdout.buffer if out_stream is None else out_stream
    err = sys.stderr if err_stream is None else err_stream

    while True:
        line = inp.readline()
        if not line:
            break
        stripped = line.rstrip(b"\r\n")
        if not stripped:
            continue

        match = _CONTENT_LENGTH_RE.match(stripped)
        if match is not None:
            framing = "content-length"
            length = int(match.group(1))
            if length > MAX_CONTENT_LENGTH:
                _write_framed(
                    out,
                    _jsonrpc_error(None, PARSE_ERROR, "Message exceeds maximum size"),
                    framing,
                )
                break
            # Consume remaining headers until empty line.
            while True:
                hdr = inp.readline()
                if not hdr or hdr.rstrip(b"\r\n") == b"":
                    break
            raw_bytes = _read_exact(inp, length)
            if len(raw_bytes) < length:
                _write_framed(
                    out,
                    _jsonrpc_error(None, PARSE_ERROR, "Truncated Content-Length body"),
                    framing,
                )
                break
        else:
            framing = "ndjson"
            raw_bytes = stripped

        try:
            raw_text = raw_bytes.decode("utf-8")
        except UnicodeDecodeError:
            _write_framed(
                out,
                _jsonrpc_error(None, PARSE_ERROR, "Invalid UTF-8 payload"),
                framing,
            )
            continue

        response = handle_message(raw_text, err_stream=err)
        if response is not None:
            _write_framed(out, response, framing)

    return 0


def build_parser(lang="en"):
    import argparse
    from .cli import parser_class

    text = lambda key: _help(lang, key)  # noqa: E731
    parser = parser_class(lang)(
        prog="tokens mcp",
        description=text("description"),
        epilog=text("ex"),
        add_help=False,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--print-config", action="store_true", help=text("print_config"))
    parser.add_argument("--client", choices=VALID_CLIENTS, default="generic", help=text("client"))
    parser.add_argument("--lang", choices=lang_module.SUPPORTED, default=None, help=text("lang"))
    parser.add_argument("-h", "--help", action="help", help=text("help"))
    return parser


def _strip_mcp_command(raw_argv):
    result = []
    removed = False
    i = 0
    n = len(raw_argv)
    while i < n:
        tok = raw_argv[i]
        if not removed:
            if tok == "--":
                if i + 1 < n and raw_argv[i + 1] == "mcp":
                    removed = True
                    result.extend(raw_argv[i + 2:])
                    break
                result.extend(raw_argv[i:])
                break
            if tok in _VALUE_FLAGS_BEFORE_MCP and i + 1 < n:
                result.append(tok)
                result.append(raw_argv[i + 1])
                i += 2
                continue
            if tok == "mcp":
                removed = True
                i += 1
                continue
        result.append(tok)
        i += 1
    return result


def _ensure_utf8_stdio(stream):
    if os.environ.get("PYTHONIOENCODING"):
        return
    reconfigure = getattr(stream, "reconfigure", None)
    if not callable(reconfigure):
        return
    encoding = (getattr(stream, "encoding", "") or "").lower().replace("-", "")
    if encoding == "utf8":
        return
    try:
        reconfigure(encoding="utf-8", errors="replace")
    except (OSError, ValueError, AttributeError):
        pass


def run_cli(argv, *, in_stream=None, out_stream=None, err_stream=None, text_stream=None):
    """Entry point for ``tokens mcp [--print-config [--client ...]]``."""
    from .cli import cli_error_language, cli_lang_hint

    if text_stream is None:
        _ensure_utf8_stdio(sys.stdout)
    if err_stream is None:
        _ensure_utf8_stdio(sys.stderr)

    raw = list(argv)
    parser = build_parser(cli_error_language(cli_lang_hint(raw)))
    args = parser.parse_args(_strip_mcp_command(raw))
    try:
        lang_module.resolve_lang(getattr(args, "lang", None))
    except ValueError as exc:
        parser.error(str(exc))

    if args.print_config:
        snippet = json.dumps(build_client_config(args.client), indent=2) + "\n"
        target = sys.stdout if text_stream is None else text_stream
        target.write(snippet)
        target.flush()
        return 0

    return serve_stdio(
        in_stream=in_stream,
        out_stream=out_stream,
        err_stream=err_stream,
    )
