"""Offline, read-only model pricing coverage audit (`tokens pricing coverage`).

Hard guarantees:
- 100% offline & read-only: never makes network requests and never writes files.
- Strict pricing tier precedence aligned with ``cost_core.js`` and
  ``outcomes.py``:
    ``override`` > ``free`` (verified OpenCode Zen) > ``official``
    (built-in ``COST_REFERENCE`` / ``COST_ALIASES``) > ``catalog``
    (cached ``pricing-catalog-v1.json`` with first-party bare keys and
    LiteLLM ``gemini/`` source gating) > ``estimate`` (Antigravity selector
    evidence gated) > ``unpriced``.
- ``--demo`` is strictly isolated from local logs, local pricing catalogs, and
  local pricing overrides so output is 100% deterministic across machines.
- Never leaks local file paths (no HOME, cache path, or overrides path) in
  JSON, plain text, or Markdown outputs.
- Strict token/call conservation: ``sum(tier tokens) == total tokens`` and
  ``priced_tokens + unpriced_tokens == total_tokens``.
- English Markdown output is strictly pure ASCII (``cp1252``-safe).
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal
import re
import shlex
from typing import Any

from . import (
    config,
    outcomes,
    pricing_catalog,
    pricing_overrides,
    readers,
    sources as source_registry,
)

COVERAGE_SCHEMA_VERSION = 1
DEFAULT_DAYS = 30
MIN_DAYS = 1
MAX_DAYS = 3650
MAX_RECOMMENDATION_MODELS = 5

TIER_ORDER: tuple[str, ...] = (
    "override",
    "official",
    "catalog",
    "estimate",
    "free",
    "unpriced",
)
PRICED_TIERS: frozenset[str] = frozenset(
    ("override", "official", "catalog", "estimate", "free")
)

REASON_UNKNOWN_MODEL = "unknown_model"
REASON_MISSING_RATE = "missing_rate"
REASON_UNCERTAIN = "uncertain"
REASON_NO_MODEL = "no_model"

_ZEN_FREE_RATES: list[Decimal | None] = [
    Decimal("0"),
    Decimal("0"),
    Decimal("0"),
    None,
    Decimal("0"),
]
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}\Z")
_GEMINI_ALIAS_MODEL_RE = re.compile(r"^(?:gemini/)?gemini-[A-Za-z0-9._-]+\Z")
_LITELLM_GEMINI_ALIAS_PREFIX = "LiteLLM alias \u2192 gemini/"

_COVERAGE_TEXT: dict[str, dict[str, str]] = {
    "en": {
        "title": "Pricing Coverage Audit",
        "title_demo": "Pricing Coverage Audit (demo)",
        "md_title": "### Pricing Coverage Audit",
        "md_title_demo": "### Pricing Coverage Audit (Demo)",
        "window_line": "Window:   {since}..{until} ({days}d, {tz})",
        "sources_line": "Sources:  {sources}",
        "coverage_line": "Coverage: {pct} priced ({priced:,} / {total:,} tokens, {priced_calls:,} / {total_calls:,} calls)",
        "unpriced_line": "Unpriced: {unpriced:,} tokens across {models} model row(s) ({unpriced_calls:,} calls)",
        "catalog_demo": "Catalog:  built-in official only (demo isolation)",
        "catalog_cached": "Catalog:  cached ({updated_at}) | Overrides: {overrides}",
        "catalog_missing": "Catalog:  not cached (built-in official only) | Overrides: {overrides}",
        "empty_window": "No usage records found in {since}..{until}.",
        "section_tiers": "By pricing tier:",
        "section_sources": "By source:",
        "section_models": "Models ({count}):",
        "section_unpriced_models": "Unpriced models ({count}):",
        "section_recs": "Recommended fixes:",
        "all_priced": "All models in window are priced (0 unpriced tokens).",
        "md_section_tiers": "#### By Pricing Tier",
        "md_section_sources": "#### By Source",
        "md_section_models": "#### Models ({count})",
        "md_section_unpriced_models": "#### Unpriced Models ({count})",
        "md_section_recs": "#### Recommended Fixes",
        "md_summary": "Window: `{since}..{until}` ({days}d, `{tz}`) | Coverage: **{pct}** ({priced:,} / {total:,} tokens, {priced_calls:,} / {total_calls:,} calls) | {catalog}",
        "md_catalog_demo": "Catalog: built-in official only (demo)",
        "md_catalog_cached": "Catalog: cached ({updated_at}), Overrides: {overrides}",
        "md_catalog_missing": "Catalog: not cached, Overrides: {overrides}",
        "md_sources_filter": "Sources filter: {sources}",
        "col_tier": "tier",
        "col_tokens": "tokens",
        "col_share": "share",
        "col_calls": "calls",
        "col_models": "models",
        "col_source": "source",
        "col_coverage": "coverage",
        "col_unpriced": "unpriced",
        "col_model": "model",
        "col_detail": "detail",
        "tier_override": "override",
        "tier_official": "official",
        "tier_catalog": "catalog",
        "tier_estimate": "estimate",
        "tier_free": "free",
        "tier_unpriced": "unpriced",
        "detail_override": "user override",
        "detail_override_free": "user override (free)",
        "detail_zen_free": "OpenCode Zen free",
        "detail_builtin": "built-in official",
        "detail_alias": "alias -> {target}",
        "detail_estimate": "estimate -> {target}",
        "reason_unknown_model": "unknown model",
        "reason_missing_rate": "missing rate: {parts}",
        "reason_uncertain": "uncertain billing",
        "reason_no_model": "missing model name",
        "rec_update_catalog": "Fetch public pricing catalogs: {command}",
        "rec_search_catalog": "Search catalog for {model}: {command}",
        "rec_set_override": "Set custom override for {model}: {command}",
        "rec_set_override_missing": "Fill missing {parts} rate for {model} (preserving known rates): {command}",
        "rec_set_dashboard_price": "Missing {parts} rate for {model} (no CLI flag for thoughts): open Dashboard \"Set prices\" via {command}",
        "rec_inspect_uncertain": "Inspect unverifiable billing for {model}: {command}",
        "md_rec_update_catalog": "Fetch public pricing catalogs: {command}",
        "md_rec_search_catalog": "Search catalog for {model}: {command}",
        "md_rec_set_override": "Set custom override for {model}: {command}",
        "md_rec_set_override_missing": "Fill missing {parts} rate for {model} (preserving known rates): {command}",
        "md_rec_set_dashboard_price": "Missing {parts} rate for {model} (no CLI flag for thoughts): open Dashboard \"Set prices\" via {command}",
        "md_rec_inspect_uncertain": "Inspect unverifiable billing for {model}: {command}",
        "sep": "; ",
    },
    "zh": {
        "title": "定价覆盖审计",
        "title_demo": "定价覆盖审计（演示数据）",
        "md_title": "### 定价覆盖审计",
        "md_title_demo": "### 定价覆盖审计（演示数据）",
        "window_line": "统计窗口：{since}..{until}（最近 {days} 天，{tz}）",
        "sources_line": "来源筛选：{sources}",
        "coverage_line": "总覆盖率：{pct} 已定价（{priced:,} / {total:,} tokens，{priced_calls:,} / {total_calls:,} 次调用）",
        "unpriced_line": "待定价：  {unpriced:,} tokens，涉及 {models} 个模型项（{unpriced_calls:,} 次调用）",
        "catalog_demo": "价目表：  仅使用内置官方参考价（演示隔离模式）",
        "catalog_cached": "价目表：  已缓存（{updated_at}）| 自定义覆盖：{overrides} 项",
        "catalog_missing": "价目表：  未缓存（仅内置官方价）| 自定义覆盖：{overrides} 项",
        "empty_window": "{since}..{until} 内未找到用量记录。",
        "section_tiers": "按定价来源分层：",
        "section_sources": "按日志来源：",
        "section_models": "模型明细（{count}）：",
        "section_unpriced_models": "待定价模型明细（{count}）：",
        "section_recs": "修复建议：",
        "all_priced": "窗口内所有模型均已定价（待定价 0 tokens）。",
        "md_section_tiers": "#### 按定价来源分层",
        "md_section_sources": "#### 按日志来源",
        "md_section_models": "#### 模型明细（{count}）",
        "md_section_unpriced_models": "#### 待定价模型明细（{count}）",
        "md_section_recs": "#### 修复建议",
        "md_summary": "窗口：`{since}..{until}`（{days} 天，`{tz}`）| 覆盖率：**{pct}**（{priced:,} / {total:,} tokens，{priced_calls:,} / {total_calls:,} 次调用）| {catalog}",
        "md_catalog_demo": "价目表：仅内置官方价（演示模式）",
        "md_catalog_cached": "价目表：已缓存（{updated_at}），自定义覆盖：{overrides} 项",
        "md_catalog_missing": "价目表：未缓存，自定义覆盖：{overrides} 项",
        "md_sources_filter": "来源筛选：{sources}",
        "col_tier": "层级",
        "col_tokens": "Token 数",
        "col_share": "占比",
        "col_calls": "调用",
        "col_models": "模型",
        "col_source": "来源",
        "col_coverage": "覆盖率",
        "col_unpriced": "待定价",
        "col_model": "模型",
        "col_detail": "说明",
        "tier_override": "override",
        "tier_official": "official",
        "tier_catalog": "catalog",
        "tier_estimate": "estimate",
        "tier_free": "free",
        "tier_unpriced": "unpriced",
        "detail_override": "自定义覆盖",
        "detail_override_free": "自定义覆盖（免费）",
        "detail_zen_free": "OpenCode Zen 免费",
        "detail_builtin": "内置官方",
        "detail_alias": "别名 → {target}",
        "detail_estimate": "家族估算 → {target}",
        "reason_unknown_model": "未知模型",
        "reason_missing_rate": "缺少分项单价：{parts}",
        "reason_uncertain": "口径未确认",
        "reason_no_model": "缺少模型名",
        "rec_update_catalog": "拉取公开价目表缓存：{command}",
        "rec_search_catalog": "搜索 {model} 参考价：{command}",
        "rec_set_override": "为 {model} 设置自定义单价：{command}",
        "rec_set_override_missing": "为 {model} 补齐缺失的 {parts} 单价（保留已有分项费率）：{command}",
        "rec_set_dashboard_price": "{model} 缺少 {parts} 分项单价（CLI 暂不支持 thoughts 参数）：可运行 {command} 在 Dashboard「设置单价」中配置",
        "rec_inspect_uncertain": "排查 {model} 的口径未确认记录：{command}",
        "md_rec_update_catalog": "拉取公开价目表缓存：{command}",
        "md_rec_search_catalog": "搜索 {model} 参考价：{command}",
        "md_rec_set_override": "为 {model} 设置自定义单价：{command}",
        "md_rec_set_override_missing": "为 {model} 补齐缺失的 {parts} 单价（保留已有分项费率）：{command}",
        "md_rec_set_dashboard_price": "{model} 缺少 {parts} 分项单价（CLI 暂不支持 thoughts 参数）：可运行 {command} 在 Dashboard「设置单价」中配置",
        "md_rec_inspect_uncertain": "排查 {model} 的口径未确认记录：{command}",
        "sep": "；",
    },
}


def _t(lang: str, key: str, **kwargs: Any) -> str:
    table = _COVERAGE_TEXT["zh"] if lang == "zh" else _COVERAGE_TEXT["en"]
    template = table[key]
    return template.format(**kwargs) if kwargs else template


def _source_label(source: str) -> str:
    registered = source_registry.BY_NAME.get(source)
    return registered.label if registered is not None else source


def _resolve_today(now: date | datetime | None) -> date:
    if now is None:
        return datetime.now(config.TZ).date()
    if isinstance(now, datetime):
        if now.tzinfo is not None:
            return now.astimezone(config.TZ).date()
        return now.date()
    if isinstance(now, date):
        return now
    raise TypeError("now must be a date, datetime, or None")


def _parse_rate_list(raw_rates: Any) -> list[Decimal | None] | None:
    if not isinstance(raw_rates, list) or len(raw_rates) != 5:
        return None
    out: list[Decimal | None] = []
    for val in raw_rates:
        parsed = pricing_catalog.validate_rate(val)
        if parsed is None:
            return None
        out.append(None if parsed == "" else Decimal(parsed))
    if not any(r is not None for r in out):
        return None
    return out


def _build_catalog_index(
    catalog: dict[str, Any] | None,
    builtin_rates: dict[str, list[Decimal | None]],
) -> tuple[dict[str, tuple[list[Decimal | None], dict[str, Any]]], dict[str, tuple[list[Decimal | None], dict[str, Any]]]]:
    """Build deterministic catalog lookup tables matching outcomes.py & cost_core.js.

    Returns ``(indexed, exact_only)`` where ``indexed`` applies the exact ->
    first-party bare -> vertex_ai bare precedence and ``exact_only`` holds raw
    validated catalog entries for ``first_party_bare_name`` reverse lookup.
    """
    if not isinstance(catalog, dict) or not isinstance(catalog.get("prices"), dict):
        return {}, {}
    raw_prices = catalog["prices"]
    ordered_items = sorted(
        ((k, v) for k, v in raw_prices.items() if isinstance(k, str) and isinstance(v, dict)),
        key=lambda kv: kv[0],
    )

    exact_only: dict[str, tuple[list[Decimal | None], dict[str, Any]]] = {}
    indexed: dict[str, tuple[list[Decimal | None], dict[str, Any]]] = {}

    # Pass 1: exact catalog entries (built-in official always wins over catalog).
    for model, spec in ordered_items:
        validated = pricing_catalog._validate_catalog_spec(spec)
        if validated is None:
            continue
        dec_rates = _parse_rate_list(validated["rates"])
        if dec_rates is None:
            continue
        exact_only[model] = (dec_rates, validated)
        if model not in builtin_rates:
            indexed[model] = (dec_rates, validated)

    # Pass 2: bare keys for first-party vendor prefixes.
    for model, (dec_rates, validated) in exact_only.items():
        bare = pricing_catalog.first_party_bare_name(model)
        if not bare or bare in builtin_rates or bare in indexed:
            continue
        indexed[bare] = (dec_rates, validated)

    # Pass 3: lower-priority fallback for vertex_ai/gemini-* and vertex_ai/claude-*.
    for model, (dec_rates, validated) in exact_only.items():
        bare = pricing_catalog.vertex_ai_bare_name(model)
        if not bare or bare in builtin_rates or bare in indexed:
            continue
        indexed[bare] = (dec_rates, validated)

    return indexed, exact_only


def _lookup_catalog(
    indexed: dict[str, tuple[list[Decimal | None], dict[str, Any]]],
    exact_only: dict[str, tuple[list[Decimal | None], dict[str, Any]]],
    builtin_rates: dict[str, list[Decimal | None]],
    source: str,
    model: str,
) -> tuple[list[Decimal | None], dict[str, Any]] | None:
    """Resolve *model* in cached catalog with LiteLLM ``gemini/`` source gating."""
    hit = indexed.get(model)
    if hit is None:
        bare = pricing_catalog.first_party_bare_name(model)
        if bare and bare not in builtin_rates:
            bare_hit = exact_only.get(bare)
            if bare_hit is not None:
                vendor = bare_hit[1].get("vendor")
                if vendor == model.partition("/")[0]:
                    hit = bare_hit
    if hit is None:
        return None
    dec_rates, spec = hit
    tier_text = spec.get("tier") or ""
    if tier_text.startswith(_LITELLM_GEMINI_ALIAS_PREFIX):
        if source not in ("gemini", "antigravity") or not _GEMINI_ALIAS_MODEL_RE.fullmatch(model):
            return None
    return dec_rates, spec


def _classify_record(
    record: dict[str, Any],
    *,
    builtin_rates: dict[str, list[Decimal | None]],
    builtin_aliases: dict[str, str],
    catalog_indexed: dict[str, tuple[list[Decimal | None], dict[str, Any]]],
    catalog_exact: dict[str, tuple[list[Decimal | None], dict[str, Any]]],
    override_rates: dict[str, list[Decimal | None]],
    override_entries: dict[str, dict[str, Any]],
) -> tuple[str, str, bool, str, str | None, list[str], list[Decimal | None] | None]:
    """Classify one record into ``(model_key, tier, is_free, detail, reason, missing_parts, rates)``.

    Strict precedence matches ``cost_core.js`` and ``outcomes.py``:
      1. ``override`` (``pricing-overrides-v1.json``)
      2. ``free`` (verified OpenCode Zen ``deepseek-v4.1-flash-free``)
      3. ``official`` (built-in ``COST_REFERENCE`` / ``COST_ALIASES``)
      4. ``catalog`` (cached ``pricing-catalog-v1.json``)
      5. ``estimate`` (Antigravity selector evidence gated)
      6. ``unpriced``
    """
    raw_model = record.get("model")
    if not isinstance(raw_model, str) or not raw_model.strip():
        return "unknown", "unpriced", False, "", REASON_NO_MODEL, [], None

    if record.get("uncertain") is True or record.get("hidden") is True:
        return raw_model, "unpriced", False, "", REASON_UNCERTAIN, [], None

    source = record.get("source") or ""
    tier: str | None = None
    rates: list[Decimal | None] | None = None
    is_free = False
    detail = ""

    # 1. User override (highest precedence).
    if raw_model in override_rates:
        tier = "override"
        rates = override_rates[raw_model]
        entry = override_entries.get(raw_model)
        non_empty = [r for r in rates if r is not None]
        is_free = (
            (isinstance(entry, dict) and entry.get("free") is True)
            or (bool(non_empty) and all(r == 0 for r in non_empty))
        )
        detail = "override_free" if is_free else "override"
    # 2. Verified OpenCode Zen free offer.
    elif (
        source == "opencode"
        and raw_model == "deepseek-v4.1-flash-free"
        and record.get("zen_free") is True
    ):
        tier = "free"
        rates = _ZEN_FREE_RATES
        is_free = True
        detail = "zen_free"
    # 3. Built-in official reference table (including COST_ALIASES).
    elif raw_model in builtin_rates:
        tier = "official"
        rates = builtin_rates[raw_model]
        alias_target = builtin_aliases.get(raw_model)
        detail = f"alias:{alias_target}" if alias_target else "builtin"
    else:
        # 4. Cached public pricing catalog (precedes estimates).
        cat_hit = _lookup_catalog(catalog_indexed, catalog_exact, builtin_rates, source, raw_model)
        if cat_hit is not None:
            tier = "catalog"
            rates, cat_spec = cat_hit
            detail = cat_spec.get("catalog_label") or cat_spec.get("catalog") or "catalog"
        # 5. Source + selector evidence-gated family estimates.
        elif (
            source == "antigravity"
            and raw_model == "gemini-4-hydrogen-tiered-high"
            and record.get("hydrogen_reference") is True
            and "gemini-4-hydrogen" in builtin_rates
        ):
            tier = "estimate"
            rates = builtin_rates["gemini-4-hydrogen"]
            detail = "estimate:gemini-4-hydrogen"
        elif (
            source == "antigravity"
            and raw_model == "gemini-4-neon-s"
            and record.get("neon_reference") is True
            and "gemini-4-neon" in builtin_rates
        ):
            tier = "estimate"
            rates = builtin_rates["gemini-4-neon"]
            detail = "estimate:gemini-4-neon"

    if rates is None or tier is None:
        return raw_model, "unpriced", False, "", REASON_UNKNOWN_MODEL, [], None

    parts, billing_uncertain = readers.billing_view(record)
    if billing_uncertain:
        return raw_model, "unpriced", False, "", REASON_UNCERTAIN, [], rates
    if len(parts) != len(rates):
        return raw_model, "unpriced", False, "", REASON_UNKNOWN_MODEL, [], None

    missing_parts = [
        comp
        for comp, part, rate in zip(readers.BILLING_COMPONENTS, parts, rates)
        if rate is None and part
    ]
    if missing_parts:
        return raw_model, "unpriced", False, "", REASON_MISSING_RATE, missing_parts, rates

    return raw_model, tier, is_free, detail, None, [], rates


def _sanitize_shell_model(raw_model: str) -> str:
    """Sanitize a model name before placing it inside a suggested CLI command."""
    cleaned = pricing_overrides._rt_strip_and_redact(raw_model, "en", redact_paths=True)
    cleaned = cleaned.replace("`", "'")
    return cleaned[:pricing_overrides.MAX_MODEL_LEN].strip()


def _format_cli_model_arg(safe_model: str) -> str:
    quoted = shlex.quote(safe_model)
    if safe_model.startswith("-"):
        return f"-- {quoted}"
    return quoted


def _format_override_set_command(
    safe_model: str,
    *,
    input_val: str = "<IN>",
    output_val: str = "<OUT>",
    extra_flags: list[str] | None = None,
) -> str:
    """Build a valid ``tokens pricing override set`` command.

    When *safe_model* starts with ``-``, options must precede ``-- <model>`` so
    ``argparse`` still parses ``--input`` / ``--output`` instead of treating
    them as positional arguments.
    """
    quoted = shlex.quote(safe_model)
    flag_parts = [f"--input {input_val}", f"--output {output_val}"]
    if extra_flags:
        flag_parts.extend(extra_flags)
    flags_str = " ".join(flag_parts)
    if safe_model.startswith("-"):
        return f"tokens pricing override set {flags_str} -- {quoted}"
    return f"tokens pricing override set {quoted} {flags_str}"


def _fmt_known_rate(rates: list[Decimal | None] | None, index: int, placeholder: str) -> str:
    if rates is None or index >= len(rates) or rates[index] is None:
        return placeholder
    try:
        formatted = pricing_overrides.format_rate_str(rates[index])
    except ValueError:
        return placeholder
    return formatted if formatted else placeholder


def _coverage_ratio(
    priced_tokens: int,
    total_tokens: int,
    priced_calls: int,
    total_calls: int,
) -> float:
    if total_tokens > 0:
        return priced_tokens / total_tokens
    if total_calls > 0:
        return priced_calls / total_calls
    return 1.0


def _build_recommendations(
    unpriced_rows: list[dict[str, Any]],
    *,
    catalog_cached: bool,
    demo_mode: bool,
    builtin_rates: dict[str, list[Decimal | None]],
    override_rates: dict[str, list[Decimal | None]],
    missing_rates_by_model: dict[str, list[Decimal | None]],
) -> list[dict[str, Any]]:
    if not unpriced_rows:
        return []

    recs: list[dict[str, Any]] = []
    # Only suggest `tokens pricing update` when a cached public catalog can
    # actually help (never when all unpriced rows are built-in/override/zen_free
    # models merely missing a component rate, since those take precedence over
    # public catalogs).
    needs_catalog_update = any(
        REASON_UNKNOWN_MODEL in row["reasons"]
        or (
            REASON_MISSING_RATE in row["reasons"]
            and row["model"] not in builtin_rates
            and row["model"] not in override_rates
            and not (
                row["source"] == "opencode"
                and row["model"] == "deepseek-v4.1-flash-free"
            )
        )
        for row in unpriced_rows
    )
    if needs_catalog_update and not catalog_cached and not demo_mode:
        recs.append({
            "kind": "update_catalog",
            "model": None,
            "reason": "catalog_not_cached",
            "missing_parts": [],
            "command": "tokens pricing update",
        })

    # Aggregate unpriced rows by model name so duplicate sources don't spam hints.
    by_model: dict[str, dict[str, Any]] = {}
    for row in unpriced_rows:
        raw_model = row["model"]
        if REASON_NO_MODEL in row["reasons"] and raw_model == "unknown":
            continue
        safe_model = _sanitize_shell_model(raw_model)
        if not safe_model:
            continue
        slot = by_model.get(safe_model)
        if slot is None:
            slot = by_model[safe_model] = {
                "model": safe_model,
                "raw_model": raw_model,
                "tokens": 0,
                "reasons": set(),
                "missing_parts": set(),
            }
        slot["tokens"] += row["tokens"]
        slot["reasons"].update(row["reasons"])
        slot["missing_parts"].update(row["missing_parts"])

    ranked = sorted(by_model.values(), key=lambda item: (-item["tokens"], item["model"]))
    for item in ranked[:MAX_RECOMMENDATION_MODELS]:
        safe_model = item["model"]
        raw_model = item["raw_model"]
        arg = _format_cli_model_arg(safe_model)
        reasons = item["reasons"]
        missing_ordered = [
            part for part in readers.BILLING_COMPONENTS if part in item["missing_parts"]
        ]
        if REASON_UNKNOWN_MODEL in reasons:
            recs.append({
                "kind": "search_catalog",
                "model": safe_model,
                "reason": REASON_UNKNOWN_MODEL,
                "missing_parts": [],
                "command": f"tokens pricing search {arg}",
            })
            recs.append({
                "kind": "set_override",
                "model": safe_model,
                "reason": REASON_UNKNOWN_MODEL,
                "missing_parts": [],
                "command": _format_override_set_command(safe_model),
            })
        elif REASON_MISSING_RATE in reasons:
            # `tokens pricing override set` does not expose a `--thoughts` flag;
            # point users to Dashboard "Set prices" instead of recommending a
            # command that cannot price thoughts and would wipe cache rates.
            if "thoughts" in missing_ordered:
                recs.append({
                    "kind": "set_dashboard_price",
                    "model": safe_model,
                    "reason": REASON_MISSING_RATE,
                    "missing_parts": missing_ordered,
                    "command": "tokens dashboard",
                })
            else:
                known = missing_rates_by_model.get(raw_model)
                inp_val = "<IN>" if "input" in missing_ordered else _fmt_known_rate(known, 0, "<IN>")
                out_val = "<OUT>" if "output" in missing_ordered else _fmt_known_rate(known, 1, "<OUT>")
                extra_flags: list[str] = []
                if "cache_read" in missing_ordered:
                    extra_flags.append("--cache-read <CR>")
                elif known is not None and known[2] is not None:
                    extra_flags.append(f"--cache-read {_fmt_known_rate(known, 2, '<CR>')}")
                if "cache_write" in missing_ordered:
                    extra_flags.append("--cache-write <CW>")
                elif known is not None and known[3] is not None:
                    extra_flags.append(f"--cache-write {_fmt_known_rate(known, 3, '<CW>')}")
                recs.append({
                    "kind": "set_override",
                    "model": safe_model,
                    "reason": REASON_MISSING_RATE,
                    "missing_parts": missing_ordered,
                    "command": _format_override_set_command(
                        safe_model,
                        input_val=inp_val,
                        output_val=out_val,
                        extra_flags=extra_flags,
                    ),
                })
        elif REASON_UNCERTAIN in reasons:
            recs.append({
                "kind": "inspect_uncertain",
                "model": safe_model,
                "reason": REASON_UNCERTAIN,
                "missing_parts": [],
                "command": "tokens doctor --models",
            })

    return recs


def collect_coverage(
    *,
    records: list[dict[str, Any]] | None = None,
    sources: list[str] | tuple[str, ...] | None = None,
    days: int = DEFAULT_DAYS,
    demo: bool = False,
    unpriced_only: bool = False,
    use_cache: bool = True,
    now: date | datetime | None = None,
    cache_dir: str | None = None,
) -> dict[str, Any]:
    """Compute offline pricing coverage breakdown by tier, source, and model.

    When ``demo=True``:
    - Generates synthetic records via ``demo.build_demo(...)`` (zero local log I/O).
    - Isolates pricing strictly to built-in official rates (zero local catalog
      and zero local override file reads) for 100% cross-machine determinism.
    """
    if isinstance(days, bool) or not isinstance(days, int) or days < MIN_DAYS or days > MAX_DAYS:
        raise ValueError(f"days must be an integer between {MIN_DAYS} and {MAX_DAYS}")

    valid_names = set(source_registry.NAMES)
    sources_filter: list[str] | None = None
    if sources is not None:
        deduped: list[str] = []
        for raw_src in sources:
            if not isinstance(raw_src, str) or raw_src not in valid_names:
                raise ValueError(f"invalid source: {raw_src!r}")
            if raw_src not in deduped:
                deduped.append(raw_src)
        sources_filter = deduped if deduped else None

    today = _resolve_today(now)
    since = (today - timedelta(days=days - 1)).isoformat()
    until = today.isoformat()

    if demo:
        from . import demo as demo_mod

        active_sources = list(sources_filter) if sources_filter else list(demo_mod.ALL_DEMO_SOURCES)
        include_extended = any(
            name in demo_mod.EXTENDED_DEMO_SOURCES for name in active_sources
        )
        if records is None:
            bundle = demo_mod.build_demo(
                today=today,
                sources=active_sources,
                include_extended_sources=include_extended,
            )
            records = bundle["records"]
        catalog = None
        override_store: dict[str, Any] = {"overrides": {}}
        override_rates: dict[str, list[Decimal | None]] = {}
        catalog_cached = False
        catalog_updated_at: str | None = None
        overrides_count = 0
    else:
        active_sources = list(sources_filter) if sources_filter else list(source_registry.NAMES)
        if records is None:
            records = readers.read_all(sources=active_sources, use_cache=use_cache)
        catalog = pricing_catalog.load_catalog(cache_dir=cache_dir)
        catalog_cached = catalog is not None
        catalog_updated_at = catalog.get("updated_at") if isinstance(catalog, dict) else None
        override_store = pricing_overrides.load_overrides(cache_dir=cache_dir)
        override_rates = pricing_overrides.to_decimal_rates(override_store)
        overrides_count = len(override_rates)

    override_entries = (
        override_store.get("overrides")
        if isinstance(override_store, dict) and isinstance(override_store.get("overrides"), dict)
        else {}
    )
    builtin_rates = outcomes._builtin_reference_rates()
    builtin_aliases = dict(getattr(outcomes._builtin_reference_rates, "_aliases", {}))
    catalog_indexed, catalog_exact = _build_catalog_index(catalog, builtin_rates)

    allowed_sources = set(active_sources)
    tier_buckets: dict[str, dict[str, Any]] = {
        t: {"tokens": 0, "calls": 0, "models": 0}
        for t in TIER_ORDER
    }
    source_buckets: dict[str, dict[str, Any]] = {}
    model_tier_buckets: dict[tuple[str, str, str], dict[str, Any]] = {}
    distinct_models: set[tuple[str, str]] = set()
    missing_rates_by_model: dict[str, list[Decimal | None]] = {}

    for record in records or ():
        if not isinstance(record, dict):
            continue
        source = record.get("source")
        day = record.get("date")
        if not isinstance(source, str) or not source or not isinstance(day, str):
            continue
        if source not in allowed_sources:
            continue
        if not _ISO_DATE_RE.fullmatch(day):
            continue
        if day < since or day > until:
            continue
        total = record.get("total")
        if isinstance(total, bool) or not isinstance(total, int) or total < 0:
            continue

        model_key, tier, is_free, detail, reason, missing_parts, candidate_rates = _classify_record(
            record,
            builtin_rates=builtin_rates,
            builtin_aliases=builtin_aliases,
            catalog_indexed=catalog_indexed,
            catalog_exact=catalog_exact,
            override_rates=override_rates,
            override_entries=override_entries,
        )
        if reason == REASON_MISSING_RATE and candidate_rates is not None and model_key not in missing_rates_by_model:
            missing_rates_by_model[model_key] = candidate_rates
        priced = tier != "unpriced"
        distinct_models.add((source, model_key))

        # Tier aggregate
        t_bucket = tier_buckets[tier]
        t_bucket["tokens"] += total
        t_bucket["calls"] += 1

        # Source aggregate
        s_bucket = source_buckets.get(source)
        if s_bucket is None:
            s_bucket = source_buckets[source] = {
                "source": source,
                "label": _source_label(source),
                "tokens": 0,
                "priced_tokens": 0,
                "unpriced_tokens": 0,
                "calls": 0,
                "priced_calls": 0,
                "unpriced_calls": 0,
                "tiers": {t: 0 for t in TIER_ORDER},
            }
        s_bucket["tokens"] += total
        s_bucket["calls"] += 1
        s_bucket["tiers"][tier] += total
        if priced:
            s_bucket["priced_tokens"] += total
            s_bucket["priced_calls"] += 1
        else:
            s_bucket["unpriced_tokens"] += total
            s_bucket["unpriced_calls"] += 1

        # (source, model, tier) aggregate — guarantees strict conservation even
        # when one model has mixed priced and unpriced records in the same window.
        mt_key = (source, model_key, tier)
        mt_bucket = model_tier_buckets.get(mt_key)
        if mt_bucket is None:
            mt_bucket = model_tier_buckets[mt_key] = {
                "source": source,
                "source_label": s_bucket["label"],
                "model": model_key,
                "tier": tier,
                "priced": priced,
                "free": is_free,
                "tokens": 0,
                "calls": 0,
                "first_date": day,
                "last_date": day,
                "detail": detail,
                "reason_tokens": {},
                "missing_parts": set(),
            }
        mt_bucket["tokens"] += total
        mt_bucket["calls"] += 1
        if day < mt_bucket["first_date"]:
            mt_bucket["first_date"] = day
        if day > mt_bucket["last_date"]:
            mt_bucket["last_date"] = day
        if is_free:
            mt_bucket["free"] = True
        if not mt_bucket["detail"] and detail:
            mt_bucket["detail"] = detail
        if reason is not None:
            mt_bucket["reason_tokens"][reason] = mt_bucket["reason_tokens"].get(reason, 0) + total
        if missing_parts:
            mt_bucket["missing_parts"].update(missing_parts)

    total_tokens = sum(t_bucket["tokens"] for t_bucket in tier_buckets.values())
    total_calls = sum(t_bucket["calls"] for t_bucket in tier_buckets.values())
    unpriced_tokens = tier_buckets["unpriced"]["tokens"]
    unpriced_calls = tier_buckets["unpriced"]["calls"]
    priced_tokens = total_tokens - unpriced_tokens
    priced_calls = total_calls - unpriced_calls
    priced_ratio = _coverage_ratio(priced_tokens, total_tokens, priced_calls, total_calls)

    # Finalize model rows
    all_models: list[dict[str, Any]] = []
    for bucket in model_tier_buckets.values():
        tier_buckets[bucket["tier"]]["models"] += 1
        reason_tokens: dict[str, int] = bucket["reason_tokens"]
        reasons_sorted = sorted(reason_tokens.keys())
        primary_reason: str | None = None
        if reason_tokens:
            primary_reason = min(
                reason_tokens.keys(),
                key=lambda r: (-reason_tokens[r], r),
            )
        missing_ordered = [
            comp for comp in readers.BILLING_COMPONENTS if comp in bucket["missing_parts"]
        ]
        all_models.append({
            "source": bucket["source"],
            "source_label": bucket["source_label"],
            "model": bucket["model"],
            "tier": bucket["tier"],
            "priced": bucket["priced"],
            "free": bucket["free"],
            "tokens": bucket["tokens"],
            "calls": bucket["calls"],
            "token_ratio": (bucket["tokens"] / total_tokens) if total_tokens > 0 else 0.0,
            "first_date": bucket["first_date"],
            "last_date": bucket["last_date"],
            "detail": bucket["detail"],
            "reason": primary_reason,
            "reasons": reasons_sorted,
            "missing_parts": missing_ordered,
        })

    tier_rank = {name: idx for idx, name in enumerate(TIER_ORDER)}
    all_models.sort(
        key=lambda row: (
            -row["tokens"],
            -row["calls"],
            row["source"],
            row["model"],
            tier_rank.get(row["tier"], len(TIER_ORDER)),
        )
    )
    unpriced_models = [row for row in all_models if row["tier"] == "unpriced"]
    displayed_models = list(unpriced_models) if unpriced_only else list(all_models)

    tiers_payload: dict[str, dict[str, Any]] = {}
    for tier_name in TIER_ORDER:
        tb = tier_buckets[tier_name]
        tiers_payload[tier_name] = {
            "tokens": tb["tokens"],
            "calls": tb["calls"],
            "models": tb["models"],
            "token_ratio": (tb["tokens"] / total_tokens) if total_tokens > 0 else 0.0,
        }

    source_rows: list[dict[str, Any]] = []
    for s_bucket in source_buckets.values():
        s_bucket["priced_ratio"] = _coverage_ratio(
            s_bucket["priced_tokens"],
            s_bucket["tokens"],
            s_bucket["priced_calls"],
            s_bucket["calls"],
        )
        source_rows.append(s_bucket)
    source_rows.sort(key=lambda row: (-row["tokens"], -row["calls"], row["source"]))

    recommendations = _build_recommendations(
        unpriced_models,
        catalog_cached=catalog_cached,
        demo_mode=demo,
        builtin_rates=builtin_rates,
        override_rates=override_rates,
        missing_rates_by_model=missing_rates_by_model,
    )

    return {
        "schema_version": COVERAGE_SCHEMA_VERSION,
        "demo": bool(demo),
        "days": int(days),
        "since": since,
        "until": until,
        "timezone": config.timezone_name(),
        "sources_filter": sources_filter,
        "unpriced_only": bool(unpriced_only),
        "catalog_cached": bool(catalog_cached),
        "catalog_updated_at": catalog_updated_at,
        "overrides_count": int(overrides_count),
        "totals": {
            "tokens": total_tokens,
            "priced_tokens": priced_tokens,
            "unpriced_tokens": unpriced_tokens,
            "priced_ratio": priced_ratio,
            "calls": total_calls,
            "priced_calls": priced_calls,
            "unpriced_calls": unpriced_calls,
            "model_count": len(distinct_models),
            "unpriced_model_count": len(unpriced_models),
        },
        "tiers": tiers_payload,
        "sources": source_rows,
        "models": displayed_models,
        "unpriced_models": unpriced_models,
        "recommendations": recommendations,
    }


# ---------------------------------------------------------------------------
# Sanitization and rendering (Plain text & GFM Markdown)
# ---------------------------------------------------------------------------

def _fmt_pct(ratio: float) -> str:
    return f"{ratio * 100.0:.1f}%"


def _clean_plain(value: Any, lang: str, *, max_len: int = 160, fallback: str = "-") -> str:
    if value is None:
        return fallback
    cleaned = pricing_overrides._rt_strip_and_redact(value, lang, redact_paths=True)
    if not cleaned:
        return fallback
    return cleaned[:max_len]


def _format_row_detail(row: dict[str, Any], lang: str) -> str:
    tier = row.get("tier")
    detail = row.get("detail") or ""
    if tier == "override":
        return _t(lang, "detail_override_free" if row.get("free") else "detail_override")
    if tier == "free":
        return _t(lang, "detail_zen_free")
    if tier == "official":
        if detail.startswith("alias:"):
            target = _clean_plain(detail[len("alias:"):], lang, fallback="-")
            return _t(lang, "detail_alias", target=target)
        return _t(lang, "detail_builtin")
    if tier == "catalog":
        return _clean_plain(detail or "Catalog", lang, fallback="Catalog")
    if tier == "estimate":
        target = detail[len("estimate:"):] if detail.startswith("estimate:") else detail
        return _t(lang, "detail_estimate", target=_clean_plain(target, lang, fallback="-"))
    # Unpriced reasons
    reasons = row.get("reasons") or ([] if not row.get("reason") else [row["reason"]])
    missing_parts = row.get("missing_parts") or []
    parts_rendered: list[str] = []
    for reason in reasons:
        if reason == REASON_UNKNOWN_MODEL:
            parts_rendered.append(_t(lang, "reason_unknown_model"))
        elif reason == REASON_MISSING_RATE:
            parts_text = ", ".join(str(p) for p in missing_parts) or "-"
            parts_rendered.append(_t(lang, "reason_missing_rate", parts=parts_text))
        elif reason == REASON_UNCERTAIN:
            parts_rendered.append(_t(lang, "reason_uncertain"))
        elif reason == REASON_NO_MODEL:
            parts_rendered.append(_t(lang, "reason_no_model"))
        else:
            parts_rendered.append(_clean_plain(reason, lang, fallback="-"))
    if not parts_rendered:
        return _t(lang, "reason_unknown_model")
    return _t(lang, "sep").join(parts_rendered)


def _md_code_cell_bounded(
    value: Any,
    lang: str,
    *,
    max_len: int = pricing_overrides.MAX_MODEL_LEN,
    fallback: str = "-",
) -> str:
    """Sanitize, bound to *max_len*, and format as a GFM inline-code table cell."""
    if value is None:
        return fallback
    cleaned = pricing_overrides._rt_strip_and_redact(value, lang, redact_paths=True)
    if not cleaned:
        return fallback
    if len(cleaned) > max_len:
        cleaned = cleaned[:max_len]
    cleaned = cleaned.replace("`", "'").replace("\\", "\\\\").replace("|", "\\|")
    return f"`{cleaned}`"


def _md_safe_text_cell(
    value: Any,
    lang: str,
    *,
    max_len: int = pricing_overrides.MAX_MODEL_LEN,
    fallback: str = "-",
) -> str:
    """Sanitize, bound, and escape GFM table text (pipes, links, and raw HTML)."""
    if value is None:
        return fallback
    cleaned = pricing_overrides._rt_strip_and_redact(value, lang, redact_paths=True)
    if not cleaned:
        return fallback
    if len(cleaned) > max_len:
        cleaned = cleaned[:max_len]
    cleaned = cleaned.replace("`", "'")
    cleaned = cleaned.replace("\\", "\\\\").replace("|", "\\|")
    cleaned = cleaned.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    cleaned = cleaned.replace("[", "\\[").replace("]", "\\]")
    return cleaned


def _rec_plain_line(rec: dict[str, Any], lang: str) -> str:
    kind = rec.get("kind") or ""
    # Never hard-truncate shell-quoted commands: model IDs are already capped
    # at MAX_MODEL_LEN prior to shlex.quote, so preserving the full command
    # keeps every quote pair balanced and shlex.split-parseable.
    cmd = pricing_overrides._rt_strip_and_redact(
        rec.get("command") or "", lang, redact_paths=True
    )
    model = _clean_plain(rec.get("model") or "", lang, max_len=160, fallback="-")
    parts = ", ".join(str(p) for p in (rec.get("missing_parts") or ())) or "-"
    if kind == "update_catalog":
        return "  - " + _t(lang, "rec_update_catalog", command=cmd)
    if kind == "search_catalog":
        return "  - " + _t(lang, "rec_search_catalog", model=model, command=cmd)
    if kind == "set_override":
        if rec.get("reason") == REASON_MISSING_RATE and rec.get("missing_parts"):
            return "  - " + _t(
                lang, "rec_set_override_missing", parts=parts, model=model, command=cmd
            )
        return "  - " + _t(lang, "rec_set_override", model=model, command=cmd)
    if kind == "set_dashboard_price":
        return "  - " + _t(
            lang, "rec_set_dashboard_price", parts=parts, model=model, command=cmd
        )
    if kind == "inspect_uncertain":
        return "  - " + _t(lang, "rec_inspect_uncertain", model=model, command=cmd)
    return f"  - {cmd}"


def _rec_md_line(rec: dict[str, Any], lang: str) -> str:
    kind = rec.get("kind") or ""
    cmd_clean = pricing_overrides._rt_strip_and_redact(
        rec.get("command") or "", lang, redact_paths=True
    ).replace("`", "'")
    cmd_md = f"`{cmd_clean}`" if cmd_clean else "`-`"
    model_md = _md_code_cell_bounded(rec.get("model"), lang, fallback="-")
    parts = ", ".join(str(p) for p in (rec.get("missing_parts") or ())) or "-"
    if kind == "update_catalog":
        return "- " + _t(lang, "md_rec_update_catalog", command=cmd_md)
    if kind == "search_catalog":
        return "- " + _t(lang, "md_rec_search_catalog", model=model_md, command=cmd_md)
    if kind == "set_override":
        if rec.get("reason") == REASON_MISSING_RATE and rec.get("missing_parts"):
            return "- " + _t(
                lang, "md_rec_set_override_missing", parts=parts, model=model_md, command=cmd_md
            )
        return "- " + _t(lang, "md_rec_set_override", model=model_md, command=cmd_md)
    if kind == "set_dashboard_price":
        return "- " + _t(
            lang, "md_rec_set_dashboard_price", parts=parts, model=model_md, command=cmd_md
        )
    if kind == "inspect_uncertain":
        return "- " + _t(lang, "md_rec_inspect_uncertain", model=model_md, command=cmd_md)
    return f"- {cmd_md}"


def _align_table(headers: tuple[str, ...], rows: list[tuple[str, ...]], right_align: set[int]) -> list[str]:
    col_count = len(headers)
    widths = [
        max(
            [pricing_catalog._display_width(headers[i])]
            + [pricing_catalog._display_width(row[i]) for row in rows]
        )
        for i in range(col_count)
    ]

    def _fmt_row(values: tuple[str, ...]) -> str:
        cells = [
            pricing_catalog._rpad(values[i], widths[i])
            if i in right_align
            else pricing_catalog._pad(values[i], widths[i])
            for i in range(col_count)
        ]
        return ("  " + "  ".join(cells)).rstrip()

    lines = [_fmt_row(headers)]
    lines.extend(_fmt_row(row) for row in rows)
    return lines


def render_plain(report: dict[str, Any], lang: str = "en") -> str:
    """Render a coverage audit report as sanitized EN/ZH terminal text."""
    lang = "zh" if lang == "zh" else "en"
    totals = report["totals"]
    lines: list[str] = []

    lines.append(_t(lang, "title_demo" if report.get("demo") else "title"))
    lines.append(
        _t(
            lang,
            "window_line",
            since=_clean_plain(report.get("since"), lang),
            until=_clean_plain(report.get("until"), lang),
            days=report.get("days", DEFAULT_DAYS),
            tz=_clean_plain(report.get("timezone"), lang),
        )
    )
    if report.get("sources_filter"):
        src_text = ", ".join(_clean_plain(s, lang) for s in report["sources_filter"])
        lines.append(_t(lang, "sources_line", sources=src_text))
    lines.append(
        _t(
            lang,
            "coverage_line",
            pct=_fmt_pct(totals["priced_ratio"]),
            priced=totals["priced_tokens"],
            total=totals["tokens"],
            priced_calls=totals["priced_calls"],
            total_calls=totals["calls"],
        )
    )
    if totals["unpriced_tokens"] > 0 or totals["unpriced_model_count"] > 0:
        lines.append(
            _t(
                lang,
                "unpriced_line",
                unpriced=totals["unpriced_tokens"],
                models=totals["unpriced_model_count"],
                unpriced_calls=totals["unpriced_calls"],
            )
        )
    if report.get("demo"):
        lines.append(_t(lang, "catalog_demo"))
    elif report.get("catalog_cached"):
        lines.append(
            _t(
                lang,
                "catalog_cached",
                updated_at=_clean_plain(report.get("catalog_updated_at"), lang),
                overrides=report.get("overrides_count", 0),
            )
        )
    else:
        lines.append(
            _t(
                lang,
                "catalog_missing",
                overrides=report.get("overrides_count", 0),
            )
        )

    if totals["calls"] == 0:
        lines.append("")
        lines.append(
            _t(
                lang,
                "empty_window",
                since=_clean_plain(report.get("since"), lang),
                until=_clean_plain(report.get("until"), lang),
            )
        )
        return "\n".join(lines) + "\n"

    # By pricing tier
    lines.append("")
    lines.append(_t(lang, "section_tiers"))
    tier_headers = (
        _t(lang, "col_tier"),
        _t(lang, "col_tokens"),
        _t(lang, "col_share"),
        _t(lang, "col_calls"),
        _t(lang, "col_models"),
    )
    tier_rows = [
        (
            _t(lang, f"tier_{tier_name}"),
            f"{report['tiers'][tier_name]['tokens']:,}",
            _fmt_pct(report["tiers"][tier_name]["token_ratio"]),
            f"{report['tiers'][tier_name]['calls']:,}",
            f"{report['tiers'][tier_name]['models']:,}",
        )
        for tier_name in TIER_ORDER
    ]
    lines.extend(_align_table(tier_headers, tier_rows, {1, 2, 3, 4}))

    # By source
    if report.get("sources"):
        lines.append("")
        lines.append(_t(lang, "section_sources"))
        src_headers = (
            _t(lang, "col_source"),
            _t(lang, "col_coverage"),
            _t(lang, "col_tokens"),
            _t(lang, "col_unpriced"),
            _t(lang, "col_calls"),
        )
        src_rows = [
            (
                _clean_plain(src["source"], lang),
                _fmt_pct(src["priced_ratio"]),
                f"{src['tokens']:,}",
                f"{src['unpriced_tokens']:,}",
                f"{src['calls']:,}",
            )
            for src in report["sources"]
        ]
        lines.extend(_align_table(src_headers, src_rows, {1, 2, 3, 4}))

    # Models table
    lines.append("")
    models = report.get("models") or []
    unpriced_only = bool(report.get("unpriced_only"))
    if unpriced_only and not models:
        lines.append(_t(lang, "all_priced"))
    else:
        sec_key = "section_unpriced_models" if unpriced_only else "section_models"
        lines.append(_t(lang, sec_key, count=len(models)))
        model_headers = (
            _t(lang, "col_source"),
            _t(lang, "col_model"),
            _t(lang, "col_tier"),
            _t(lang, "col_tokens"),
            _t(lang, "col_calls"),
            _t(lang, "col_detail"),
        )
        model_rows = [
            (
                _clean_plain(row["source"], lang),
                _clean_plain(row["model"], lang),
                _t(lang, f"tier_{row['tier']}"),
                f"{row['tokens']:,}",
                f"{row['calls']:,}",
                _clean_plain(_format_row_detail(row, lang), lang),
            )
            for row in models
        ]
        lines.extend(_align_table(model_headers, model_rows, {3, 4}))

    # Actionable recommendations
    recs = report.get("recommendations") or []
    if recs:
        lines.append("")
        lines.append(_t(lang, "section_recs"))
        for rec in recs:
            lines.append(_rec_plain_line(rec, lang))

    return "\n".join(lines) + "\n"


def render_markdown(report: dict[str, Any], lang: str = "en") -> str:
    """Render a coverage audit report as sanitized GFM Markdown.

    English output is strictly pure ASCII (``cp1252``-safe). All dynamic cells
    strip 7/8-bit ANSI/OSC/C1/control/bidi sequences, redact embedded paths,
    and escape backslashes, pipes, and backticks.
    """
    lang = "zh" if lang == "zh" else "en"
    totals = report["totals"]
    lines: list[str] = []

    lines.append(_t(lang, "md_title_demo" if report.get("demo") else "md_title"))
    lines.append("")

    if report.get("demo"):
        cat_desc = _t(lang, "md_catalog_demo")
    elif report.get("catalog_cached"):
        cat_desc = _t(
            lang,
            "md_catalog_cached",
            updated_at=pricing_overrides._rt_md_cell(report.get("catalog_updated_at"), lang, fallback="-"),
            overrides=report.get("overrides_count", 0),
        )
    else:
        cat_desc = _t(
            lang,
            "md_catalog_missing",
            overrides=report.get("overrides_count", 0),
        )

    lines.append(
        _t(
            lang,
            "md_summary",
            since=pricing_overrides._rt_md_cell(report.get("since"), lang, fallback="-"),
            until=pricing_overrides._rt_md_cell(report.get("until"), lang, fallback="-"),
            days=report.get("days", DEFAULT_DAYS),
            tz=pricing_overrides._rt_md_cell(report.get("timezone"), lang, fallback="-"),
            pct=_fmt_pct(totals["priced_ratio"]),
            priced=totals["priced_tokens"],
            total=totals["tokens"],
            priced_calls=totals["priced_calls"],
            total_calls=totals["calls"],
            catalog=cat_desc,
        )
    )
    if report.get("sources_filter"):
        src_codes = ", ".join(
            pricing_overrides._rt_md_code_cell(s, lang, fallback="-")
            for s in report["sources_filter"]
        )
        lines.append("")
        lines.append(_t(lang, "md_sources_filter", sources=src_codes))

    if totals["calls"] == 0:
        lines.append("")
        lines.append(
            _t(
                lang,
                "empty_window",
                since=pricing_overrides._rt_md_cell(report.get("since"), lang, fallback="-"),
                until=pricing_overrides._rt_md_cell(report.get("until"), lang, fallback="-"),
            )
        )
        return "\n".join(lines) + "\n"

    # Tier breakdown table
    lines.append("")
    lines.append(_t(lang, "md_section_tiers"))
    lines.append("")
    lines.append(
        f"| {_t(lang, 'col_tier')} | {_t(lang, 'col_tokens')} | "
        f"{_t(lang, 'col_share')} | {_t(lang, 'col_calls')} | {_t(lang, 'col_models')} |"
    )
    lines.append("| --- | ---: | ---: | ---: | ---: |")
    for tier_name in TIER_ORDER:
        tb = report["tiers"][tier_name]
        lines.append(
            f"| `{_t(lang, f'tier_{tier_name}')}` | {tb['tokens']:,} | "
            f"{_fmt_pct(tb['token_ratio'])} | {tb['calls']:,} | {tb['models']:,} |"
        )

    # Source breakdown table
    if report.get("sources"):
        lines.append("")
        lines.append(_t(lang, "md_section_sources"))
        lines.append("")
        lines.append(
            f"| {_t(lang, 'col_source')} | {_t(lang, 'col_coverage')} | "
            f"{_t(lang, 'col_tokens')} | {_t(lang, 'col_unpriced')} | {_t(lang, 'col_calls')} |"
        )
        lines.append("| --- | ---: | ---: | ---: | ---: |")
        for src in report["sources"]:
            src_cell = _md_code_cell_bounded(src["source"], lang, max_len=64, fallback="-")
            lines.append(
                f"| {src_cell} | {_fmt_pct(src['priced_ratio'])} | "
                f"{src['tokens']:,} | {src['unpriced_tokens']:,} | {src['calls']:,} |"
            )

    # Models table
    lines.append("")
    models = report.get("models") or []
    unpriced_only = bool(report.get("unpriced_only"))
    if unpriced_only and not models:
        lines.append(_t(lang, "all_priced"))
    else:
        sec_key = "md_section_unpriced_models" if unpriced_only else "md_section_models"
        lines.append(_t(lang, sec_key, count=len(models)))
        lines.append("")
        lines.append(
            f"| {_t(lang, 'col_source')} | {_t(lang, 'col_model')} | "
            f"{_t(lang, 'col_tier')} | {_t(lang, 'col_tokens')} | "
            f"{_t(lang, 'col_calls')} | {_t(lang, 'col_detail')} |"
        )
        lines.append("| --- | --- | --- | ---: | ---: | --- |")
        for row in models:
            src_cell = _md_code_cell_bounded(row["source"], lang, max_len=64, fallback="-")
            model_cell = _md_code_cell_bounded(row["model"], lang, fallback="-")
            tier_key = f"tier_{row['tier']}"
            tier_cell = f"`{_t(lang, tier_key)}`"
            detail_cell = _md_safe_text_cell(
                _format_row_detail(row, lang), lang, fallback="-"
            )
            lines.append(
                f"| {src_cell} | {model_cell} | {tier_cell} | "
                f"{row['tokens']:,} | {row['calls']:,} | {detail_cell} |"
            )

    # Actionable recommendations
    recs = report.get("recommendations") or []
    if recs:
        lines.append("")
        lines.append(_t(lang, "md_section_recs"))
        lines.append("")
        for rec in recs:
            lines.append(_rec_md_line(rec, lang))

    return "\n".join(lines) + "\n"
