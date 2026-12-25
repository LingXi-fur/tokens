"""Offline "what-if" model cost simulator (`tokens compare`).

Replays your exact local token & cache workload (input, output, cache read,
cache write, and reasoning tokens) across candidate models using built-in
official USD reference rates plus any already-cached local pricing catalog.

Guarantees:
- Strictly read-only and zero network access.
- 100% pricing honesty: missing vendor rate slots for non-zero workload
  buckets are never treated as $0; affected models are marked
  ``complete: false`` with ``missing_parts`` listed explicitly.
- Never emits local file paths, working directories, session IDs, or prompts.
- Localized single-line exit-2 validation errors (EN and ZH).
"""
from __future__ import annotations

import argparse
import csv
from datetime import date, datetime, timedelta, tzinfo
from decimal import Decimal
import io
import json
import re
import sys
import unicodedata
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple, Union
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import config, lang as lang_module

COMPARE_SCHEMA = 1
VALID_PERIODS = ("day", "week", "month", "all")
PERIOD_DAYS = {
    "day": 1,
    "week": 7,
    "month": 30,
}
VALID_BYS = ("model", "tool")
VALID_FORMATS = ("table", "term", "json", "markdown", "md", "csv")
VALID_MODEL_SORTS = ("cost", "delta", "name")
VALID_TOOL_SORTS = ("cost", "tokens", "calls", "rate", "name")
VALID_SORTS = ("cost", "delta", "tokens", "calls", "rate", "name")
MAX_TOP = 50

_FORMAT_ALIASES = {
    "term": "table",
    "table": "table",
    "md": "markdown",
    "markdown": "markdown",
    "json": "json",
    "csv": "csv",
}

# Spreadsheet formula injection guard (mirrors export_cli.csv_cell plus
# raw leading tab/CR protection).
_CSV_FORMULA_RE = re.compile(
    r"^[ \t\r\n\x00-\x1f\x7f\u00a0\u1680\u2000-\u200f\u2028-\u202f\u205f\u3000\ufeff]*[=+\-@]"
)

# Curated benchmark basket spanning Anthropic, OpenAI, Google, and DeepSeek
# (flagship + budget). Every name is checked against the active rate table at
# runtime so defaults never silently invent prices.
DEFAULT_BASKET = (
    "claude-opus-5.5",
    "claude-sonnet-5.5",
    "claude-haiku-5.5",
    "gpt-6.2-sol",
    "gpt-6-luna",
    "gemini-4-neon",
    "gemini-2.5-flash",
    "deepseek-v4.1-flash",
    "glm-5.3-flash",
)

# Public slot names aligned with the workload payload keys. Slot 4 maps to
# ``thoughts`` in readers.BILLING_COMPONENTS.
PART_NAMES = ("input", "output", "cache_read", "cache_write", "reasoning")
_MILLION = Decimal(1_000_000)

_VALUE_FLAGS = frozenset({
    "--by", "--period", "--models", "--source", "--format", "--sort", "--top", "--lang", "--timezone",
})

_TEXT = {
    "en": {
        "prefix": "error: ",
        "title": "Model cost simulation ({period})",
        "title_demo": "Model cost simulation ({period}, demo)",
        "title_tool": "Tool comparison ({period})",
        "title_tool_demo": "Tool comparison ({period}, demo)",
        "window_line": "Window:   {since} .. {until} ({days}d)",
        "window_line_all": "Window:   {since} .. {until} (all history)",
        "source_line": "Sources:  {sources}",
        "sort_line": "Sort:     {sort}",
        "top_line": "Limit:    top {top}",
        "best_value_line": "Best:     {tool} (lowest $/1M priced tokens)",
        "sort_cost": "cost",
        "sort_delta": "delta",
        "sort_tokens": "tokens",
        "sort_calls": "calls",
        "sort_rate": "rate ($/1M)",
        "sort_name": "name",
        "best_tag": " [best]",
        "best_md_tag": " (best)",
        "best_value_tag": " [best value]",
        "best_value_md_tag": " (best value)",
        "workload_line": (
            "Workload: {inp} in / {out} out / {cr} cache_read / "
            "{cw} cache_write / {rs} reasoning ({reqs} req)"
        ),
        "actual_line": "Actual:   {cost}",
        "actual_unpriced_suffix": " (+{unpriced} unpriced tokens excluded)",
        "actual_unpriced_only": "unpriced ({unpriced} tokens)",
        "col_model": "Model",
        "col_sim_cost": "Sim. Cost",
        "col_vs_actual": "vs Actual",
        "col_delta": "Delta",
        "col_change": "Change",
        "col_coverage": "Coverage",
        "col_tool": "Tool",
        "col_calls": "Calls",
        "col_tokens": "Tokens",
        "col_cache_hit": "Cache Hit",
        "col_cost": "Cost",
        "col_per_1m": "$/1M",
        "col_per_call": "$/Call",
        "col_top_model": "Top Model",
        "col_status": "Status",
        "cov_full": "full",
        "cov_partial": "partial ({parts})",
        "cov_unknown": "unknown",
        "tool_status_full": "full",
        "tool_status_partial": "partial ({priced}/{calls})",
        "tool_status_unpriced": "unpriced",
        "tool_cost_unpriced": "unpriced",
        "part_input": "input",
        "part_output": "output",
        "part_cache_read": "cache_read",
        "part_cache_write": "cache_write",
        "part_reasoning": "reasoning",
        "dash": "—",
        "empty": "No usage records found in this window.",
        "footnote": (
            "Simulated with official USD/1M reference rates (plus local catalog cache). "
            "Partial rows omit missing rate buckets instead of assuming $0. "
            "Replays identical token counts without modeling tokenization or quality differences."
        ),
        "footnote_demo": (
            "Synthetic demo workload only; no local AI CLI logs were read. "
            "Partial rows omit missing rate buckets instead of assuming $0."
        ),
        "footnote_tool": (
            "Estimated with official USD/1M reference rates (plus local catalog cache). "
            "Effective $/1M and $/Call are calculated strictly over priced records; unpriced records are never treated as $0."
        ),
        "footnote_tool_demo": (
            "Synthetic demo workload only; no local AI CLI logs were read. "
            "Effective $/1M and $/Call are calculated strictly over priced records."
        ),
        "help_desc": (
            "Compare candidate model costs on your workload, or compare tools side by side, "
            "using offline official reference rates."
        ),
        "help_by": "comparison mode: model (default, what-if cost simulation) or tool (side-by-side by source tool)",
        "help_period": "workload window: day (1d), week (7d, default), month (30d), or all",
        "help_models": "comma-separated candidate model names (repeatable); default uses a curated benchmark basket",
        "help_source": "limit workload to a tool source (repeatable)",
        "help_format": "output format: table (default, alias: term), json, markdown (alias: md), or csv",
        "help_json": "shortcut for --format json (conflicts with any other --format)",
        "help_sort": (
            "sort order; --by model: cost (default, cheapest first), delta, name; "
            "--by tool: cost (default, highest spend first), tokens, calls, rate (lowest $/1M first), name"
        ),
        "help_top": "limit output to the first N ranked rows (1-50)",
        "help_demo": "use a deterministic sample workload without reading local AI CLI logs",
        "help_lang": "output language (en or zh)",
        "help_timezone": "IANA timezone name (e.g. UTC, Asia/Shanghai)",
        "help_no_cache": "bypass the reader cache",
        "help_examples": (
            "Examples:\n"
            "  tokens compare --demo\n"
            "  tokens compare --by tool --demo --sort rate\n"
            "  tokens compare --by tool --format csv\n"
            "  tokens compare --period month --sort delta --top 5\n"
            "  tokens compare --period month --format markdown\n"
            "  tokens compare --models claude-opus-5.5,gpt-6-luna,deepseek-v4.1-flash --json"
        ),
        "err_invalid_by": "invalid value for --by: {value}; choose from model, tool",
        "err_invalid_period": "invalid value for --period: {value}; choose from day, week, month, all",
        "err_invalid_format": "invalid value for --format: {value}; choose from table, json, markdown, csv (aliases: term, md)",
        "err_invalid_sort": "invalid value for --sort: {value}; choose from cost, delta, tokens, calls, rate, name",
        "err_sort_for_by": "invalid value for --sort with --by {by}: {value}; choose from {choices}",
        "err_json_format_conflict": "--json cannot be combined with --format {value}; use --format json or omit --format",
        "err_invalid_top": "invalid value for --top: {value}; expected an integer from 1 to 50",
        "err_invalid_models": "invalid value for --models: {value}; provide one or more comma-separated model names",
        "err_invalid_source": "invalid value for --source: {value}; choose from {choices}",
        "err_invalid_lang": "invalid value for --lang: {value}; choose from en, zh",
        "err_invalid_tz": "invalid value for --timezone: {value}; expected an IANA zone name such as Europe/Berlin",
        "err_missing_value": "missing value for {flag}",
        "err_unrecognized": "unrecognized argument: {args}",
        "err_incomplete": "Local log collection is incomplete; no comparison report was produced.",
    },
    "zh": {
        "prefix": "参数错误：",
        "title": "模型成本模拟（{period}）",
        "title_demo": "模型成本模拟（{period}，演示数据）",
        "title_tool": "工具横向对比（{period}）",
        "title_tool_demo": "工具横向对比（{period}，演示数据）",
        "window_line": "周期：{since} .. {until}（{days} 天）",
        "window_line_all": "周期：{since} .. {until}（全部历史）",
        "source_line": "来源：{sources}",
        "sort_line": "排序：{sort}",
        "top_line": "数量：前 {top}",
        "best_value_line": "性价比最优：{tool}（已定价 token 的 $/百万 最低）",
        "sort_cost": "成本",
        "sort_delta": "差额",
        "sort_tokens": "Token",
        "sort_calls": "请求数",
        "sort_rate": "单价（$/百万）",
        "sort_name": "名称",
        "best_tag": " [最优]",
        "best_md_tag": "（最优）",
        "best_value_tag": " [性价比最优]",
        "best_value_md_tag": "（性价比最优）",
        "workload_line": (
            "负载：{inp} 输入 / {out} 输出 / {cr} 缓存读 / "
            "{cw} 缓存写 / {rs} 推理（{reqs} 次请求）"
        ),
        "actual_line": "实际：{cost}",
        "actual_unpriced_suffix": "（不含 {unpriced} 未估价 token）",
        "actual_unpriced_only": "待定价（{unpriced} token）",
        "col_model": "模型",
        "col_sim_cost": "模拟花费",
        "col_vs_actual": "对比实际",
        "col_delta": "差额",
        "col_change": "幅度",
        "col_coverage": "覆盖度",
        "col_tool": "工具",
        "col_calls": "请求数",
        "col_tokens": "Token",
        "col_cache_hit": "缓存命中率",
        "col_cost": "费用",
        "col_per_1m": "$/百万",
        "col_per_call": "单次费用",
        "col_top_model": "主要模型",
        "col_status": "状态",
        "cov_full": "完整",
        "cov_partial": "部分估算（{parts}）",
        "cov_unknown": "未收录",
        "tool_status_full": "完整",
        "tool_status_partial": "部分定价（{priced}/{calls}）",
        "tool_status_unpriced": "待定价",
        "tool_cost_unpriced": "待定价",
        "part_input": "输入",
        "part_output": "输出",
        "part_cache_read": "缓存读",
        "part_cache_write": "缓存写",
        "part_reasoning": "推理",
        "dash": "—",
        "empty": "该周期内没有用量记录。",
        "footnote": (
            "基于官方 USD/百万 token 参考价（及本地缓存价目表）离线模拟。"
            "标记为“部分估算”的模型缺少对应费率项，不会按 $0 伪造。"
            "仅回放相同 token 数量，未计入分词器与输出质量差异。"
        ),
        "footnote_demo": (
            "仅使用确定性合成示例负载，未读取任何本机 AI CLI 日志。"
            "标记为“部分估算”的模型缺少对应费率项，不会按 $0 伪造。"
        ),
        "footnote_tool": (
            "基于官方 USD/百万 token 参考价（及本地缓存价目表）估算。"
            "有效 $/百万 与单次费用仅按已定价记录计算，未定价记录绝不按 $0 伪造。"
        ),
        "footnote_tool_demo": (
            "仅使用确定性合成示例负载，未读取任何本机 AI CLI 日志。"
            "有效 $/百万 与单次费用仅按已定价记录计算。"
        ),
        "help_desc": "使用本地官方参考价，离线模拟不同模型的成本或横向对比各来源工具的用量与费用。",
        "help_by": "对比维度：model（默认，模型成本模拟）或 tool（按来源工具横向对比）",
        "help_period": "统计周期：day（1天）、week（7天，默认）、month（30天）或 all（全部）",
        "help_models": "逗号分隔的候选模型名（可重复）；默认使用精选对比组合",
        "help_source": "仅统计指定工具来源（可重复）",
        "help_format": "输出格式：table（默认，别名 term）、json、markdown（别名 md）或 csv",
        "help_json": "--format json 的快捷参数（不可与非 json 的 --format 同时使用）",
        "help_sort": (
            "排序方式；--by model：cost（默认，模拟花费最低优先）、delta、name；"
            "--by tool：cost（默认，花费最高优先）、tokens、calls、rate（$/百万 最低优先）、name"
        ),
        "help_top": "仅显示排序后的前 N 行（1-50）",
        "help_demo": "使用确定性示例负载，不读取本机 AI CLI 日志",
        "help_lang": "输出语言（en 或 zh）",
        "help_timezone": "IANA 时区名称（例如 UTC、Asia/Shanghai）",
        "help_no_cache": "跳过读取器缓存",
        "help_examples": (
            "示例：\n"
            "  tokens compare --demo\n"
            "  tokens compare --by tool --demo --sort rate\n"
            "  tokens compare --by tool --format csv\n"
            "  tokens compare --period month --sort delta --top 5\n"
            "  tokens compare --period month --format markdown\n"
            "  tokens compare --models claude-opus-5.5,gpt-6-luna,deepseek-v4.1-flash --json"
        ),
        "err_invalid_by": "--by 的值 {value} 无效；可选值：model、tool",
        "err_invalid_period": "--period 的值 {value} 无效；可选值：day、week、month、all",
        "err_invalid_format": "--format 的值 {value} 无效；可选值：table、json、markdown、csv（别名：term、md）",
        "err_invalid_sort": "--sort 的值 {value} 无效；可选值：cost、delta、tokens、calls、rate、name",
        "err_sort_for_by": "--by {by} 下 --sort 的值 {value} 无效；可选值：{choices}",
        "err_json_format_conflict": "--json 不能与 --format {value} 同时使用；请使用 --format json 或省略 --format",
        "err_invalid_top": "--top 的值 {value} 无效；应为 1 到 50 之间的整数",
        "err_invalid_models": "--models 的值 {value} 无效；请提供一个或多个逗号分隔的模型名",
        "err_invalid_source": "--source 的值 {value} 无效；可选值：{choices}",
        "err_invalid_lang": "--lang 的值 {value} 无效；可选值：en、zh",
        "err_invalid_tz": "--timezone 的值 {value} 无效；应为 IANA 时区名称，例如 Europe/Berlin",
        "err_missing_value": "{flag} 缺少参数值",
        "err_unrecognized": "无法识别的参数：{args}",
        "err_incomplete": "本地日志采集不完整，未能生成模型成本模拟报告。",
    },
}

_PERIOD_LABELS = {
    "en": {"day": "today", "week": "7d", "month": "30d", "all": "all"},
    "zh": {"day": "今日", "week": "近 7 天", "month": "近 30 天", "all": "全部"},
}


def _t(lang: str, key: str, **kwargs: Any) -> str:
    template = _TEXT["zh" if lang == "zh" else "en"][key]
    return template.format(**kwargs) if kwargs else template


def _lang_hint(raw_argv: Sequence[str]) -> Optional[str]:
    found = None
    i = 0
    while i < len(raw_argv):
        tok = raw_argv[i]
        if tok == "--":
            break
        if tok == "--lang" and i + 1 < len(raw_argv):
            found = raw_argv[i + 1]
            i += 2
            continue
        if tok.startswith("--lang="):
            found = tok.split("=", 1)[1]
        i += 1
    return found


def _error_lang(hint: Optional[str]) -> str:
    if hint in lang_module.SUPPORTED:
        return hint
    try:
        return lang_module.resolve_lang()
    except Exception:
        return "en"


def _fail(lang: str, key: str, **kwargs: Any) -> int:
    print(f"{_t(lang, 'prefix')}{_t(lang, key, **kwargs)}", file=sys.stderr)
    return 2


def _resolve_tz(tz: Optional[Union[tzinfo, str]] = None) -> Tuple[tzinfo, str]:
    if tz is None or tz == "":
        return config.TZ, config.timezone_name()
    if isinstance(tz, tzinfo):
        return tz, getattr(tz, "key", str(tz))
    try:
        resolved = ZoneInfo(tz)
    except (ZoneInfoNotFoundError, ValueError, KeyError) as exc:
        raise ValueError(f"Unknown timezone: {tz}") from exc
    return resolved, getattr(resolved, "key", tz)


def _safe_int(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return 0
    return value


def _reasoning_tokens(record: Dict[str, Any]) -> int:
    direct = _safe_int(record.get("reasoning"))
    if direct:
        return direct
    billing = record.get("billing")
    if isinstance(billing, dict):
        b_parts = billing.get("parts")
        if isinstance(b_parts, (list, tuple)) and len(b_parts) > 4:
            val = _safe_int(b_parts[4])
            if val:
                return val
        raw = billing.get("raw")
        if isinstance(raw, dict):
            for key in ("reasoning", "thoughts"):
                val = _safe_int(raw.get(key))
                if val:
                    return val
    return 0


def _local_day(
    record: Dict[str, Any],
    tz: Optional[Union[tzinfo, str]] = None,
) -> Optional[str]:
    tz_obj, _tz_label = _resolve_tz(tz)
    ts = record.get("ts")
    if isinstance(ts, str) and ts:
        try:
            dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        except ValueError:
            dt = None
        if dt is not None:
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=tz_obj)
            else:
                dt = dt.astimezone(tz_obj)
            return dt.date().isoformat()
    raw_date = record.get("date")
    if isinstance(raw_date, str) and len(raw_date) == 10:
        try:
            return date.fromisoformat(raw_date).isoformat()
        except ValueError:
            return None
    return None


def resolve_window(
    period: str,
    today: Optional[date] = None,
    tz: Optional[Union[tzinfo, str]] = None,
) -> Tuple[Optional[str], Optional[str], Optional[int], date]:
    """Return ``(since_iso, until_iso, days, anchor_date)`` for ``period``."""
    if period not in VALID_PERIODS:
        raise ValueError(f"invalid period: {period!r}")
    tz_obj, _tz_label = _resolve_tz(tz)
    anchor = today or datetime.now(tz_obj).date()
    if period == "all":
        return None, None, None, anchor
    days = PERIOD_DAYS[period]
    since = (anchor - timedelta(days=days - 1)).isoformat()
    until = anchor.isoformat()
    return since, until, days, anchor


def _parse_models_value(raw: str) -> List[str]:
    items: List[str] = []
    for piece in raw.split(","):
        name = piece.strip()
        if name:
            items.append(name)
    return items


def _parse_top_value(raw: str) -> Optional[int]:
    if not isinstance(raw, str) or not raw or not raw.isascii() or not raw.isdigit():
        return None
    value = int(raw)
    if 1 <= value <= MAX_TOP:
        return value
    return None


def _dedupe_keep_order(items: Sequence[str]) -> List[str]:
    seen = set()
    out: List[str] = []
    for item in items:
        if item not in seen:
            seen.add(item)
            out.append(item)
    return out


def _resolve_model_rates(
    model: str,
    rates_table: Dict[str, List[Optional[Decimal]]],
    builtin_rates: Dict[str, List[Optional[Decimal]]],
    builtin_entries: Dict[str, Dict[str, Any]],
    catalog: Optional[Dict[str, Any]],
    overrides: Optional[Dict[str, List[Optional[Decimal]]]] = None,
) -> Tuple[Optional[List[Optional[Decimal]]], Optional[str], Optional[str]]:
    """Resolve ``(rates, rate_source, vendor)`` strictly read-only."""
    from . import pricing_catalog, pricing_overrides

    if overrides and model in overrides:
        return overrides[model], pricing_overrides.OVERRIDE_CATALOG_ID, pricing_overrides.OVERRIDE_VENDOR

    def _vendor_for(name: str) -> Optional[str]:
        entry = builtin_entries.get(name)
        if entry is not None:
            v = entry.get("vendor")
            if isinstance(v, str) and v:
                return v
        if isinstance(catalog, dict):
            cat_entry = pricing_catalog.lookup_catalog_entry(catalog, name)
            if cat_entry is not None:
                v = cat_entry.get("vendor")
                if isinstance(v, str) and v:
                    return v
        return None

    if model in builtin_rates:
        return builtin_rates[model], "builtin", _vendor_for(model)
    if model in rates_table:
        return rates_table[model], "catalog", _vendor_for(model)

    # First-party provider prefix fallback (e.g. anthropic/claude-opus-5.5),
    # matching pricing_catalog.lookup_catalog_entry's vendor guard.
    bare = pricing_catalog.first_party_bare_name(model)
    if bare:
        if overrides and bare in overrides:
            return overrides[bare], pricing_overrides.OVERRIDE_CATALOG_ID, pricing_overrides.OVERRIDE_VENDOR
        prefix = model.partition("/")[0].lower()
        if bare in builtin_rates:
            vendor = _vendor_for(bare)
            if vendor and vendor.lower() == prefix:
                return builtin_rates[bare], "builtin", vendor
        if bare in rates_table:
            vendor = _vendor_for(bare)
            if vendor and vendor.lower() == prefix:
                return rates_table[bare], "catalog", vendor
    return None, None, None


def _simulate_model(
    model: str,
    workload_parts: Sequence[int],
    actual_cost: Optional[Decimal],
    rates_table: Dict[str, List[Optional[Decimal]]],
    builtin_rates: Dict[str, List[Optional[Decimal]]],
    builtin_entries: Dict[str, Dict[str, Any]],
    catalog: Optional[Dict[str, Any]],
    overrides: Optional[Dict[str, List[Optional[Decimal]]]] = None,
) -> Dict[str, Any]:
    rates, rate_source, vendor = _resolve_model_rates(
        model, rates_table, builtin_rates, builtin_entries, catalog,
        overrides=overrides,
    )
    if rates is None or len(rates) != len(PART_NAMES):
        return {
            "model": model,
            "label": model,
            "vendor": None,
            "known": False,
            "rate_source": None,
            "complete": False,
            "missing_parts": [],
            "rates_per_m": None,
            "simulated_cost_usd": None,
            "delta_usd": None,
            "delta_pct": None,
        }

    missing_parts: List[str] = []
    sim_cost = Decimal(0)
    rates_per_m: Dict[str, Optional[float]] = {}
    for slot_name, tokens, rate in zip(PART_NAMES, workload_parts, rates):
        if rate is None:
            rates_per_m[slot_name] = None
            if tokens > 0:
                missing_parts.append(slot_name)
        else:
            rates_per_m[slot_name] = float(rate)
            if tokens > 0:
                sim_cost += Decimal(tokens) * rate / _MILLION

    complete = len(missing_parts) == 0
    sim_cost_f = round(float(sim_cost), 6)
    delta_usd: Optional[float] = None
    delta_pct: Optional[float] = None
    if actual_cost is not None:
        delta_usd = round(float(sim_cost - actual_cost), 6)
        if actual_cost > 0:
            delta_pct = round(float((sim_cost - actual_cost) / actual_cost * Decimal(100)), 1)

    return {
        "model": model,
        "label": model,
        "vendor": vendor,
        "known": True,
        "rate_source": rate_source,
        "complete": complete,
        "missing_parts": missing_parts,
        "rates_per_m": rates_per_m,
        "simulated_cost_usd": sim_cost_f,
        "delta_usd": delta_usd,
        "delta_pct": delta_pct,
    }


def _demo_records(today: date, tz_obj: tzinfo) -> List[Dict[str, Any]]:
    """Return a deterministic sample workload with cache & reasoning tokens."""
    def _rec(days_ago: int, source: str, model: str, inp: int, out: int,
             cr: int, cw: int, rs: int) -> Dict[str, Any]:
        day = today - timedelta(days=days_ago)
        dt = datetime(day.year, day.month, day.day, 10, 0, tzinfo=tz_obj)
        total = inp + out + cr + cw + rs
        return {
            "source": source,
            "ts": dt.isoformat(),
            "date": day.isoformat(),
            "model": model,
            "input": inp,
            "output": out,
            "cache_read": cr,
            "cache_write": cw,
            "reasoning": rs,
            "total": total,
            "billing": {
                "v": 1,
                "present": {
                    "input": True, "output": True,
                    "cache_read": True, "cache_write": True, "thoughts": True,
                },
                "raw": {
                    "input": inp, "output": out,
                    "cache_read": cr, "cache_write": cw, "thoughts": rs,
                },
                "parts": [inp, out, cr, cw, rs],
                "uncertain": False,
                "reasons": [],
            },
        }

    return [
        _rec(0, "claude", "claude-sonnet-5.5", 180_000, 62_000, 1_400_000, 140_000, 0),
        _rec(1, "claude", "claude-opus-5.5", 95_000, 38_000, 820_000, 80_000, 0),
        _rec(2, "gemini", "gemini-4-neon", 120_000, 44_000, 560_000, 0, 28_000),
        _rec(3, "codex", "gpt-6.2-sol", 110_000, 36_000, 640_000, 50_000, 0),
        _rec(4, "opencode", "deepseek-v4.1-flash", 140_000, 55_000, 420_000, 0, 19_000),
    ]


def _source_label(source: str) -> str:
    from . import sources as source_registry

    entry = source_registry.BY_NAME.get(source)
    return entry.label if entry is not None else (source or "unknown")


def _extract_replay_parts(record: Dict[str, Any], readers_mod: Any) -> Tuple[List[int], int]:
    b_parts, uncertain = readers_mod.billing_view(record)
    if not uncertain:
        replay_parts = list(b_parts)
    else:
        replay_parts = [
            _safe_int(record.get("input")),
            _safe_int(record.get("output")),
            _safe_int(record.get("cache_read")),
            _safe_int(record.get("cache_write")),
            _reasoning_tokens(record),
        ]
    rec_total = _safe_int(record.get("total"))
    if rec_total == 0 and any(replay_parts):
        rec_total = sum(replay_parts)
    return replay_parts, rec_total


def _filter_window_records(
    records: Sequence[Dict[str, Any]],
    *,
    allowed_sources: Optional[set],
    since: Optional[str],
    until: Optional[str],
    tz_obj: tzinfo,
) -> Tuple[List[Tuple[Dict[str, Any], str, str]], Optional[str], Optional[str]]:
    min_guard = (date.fromisoformat(since) - timedelta(days=1)).isoformat() if since else None
    max_guard = (date.fromisoformat(until) + timedelta(days=1)).isoformat() if until else None
    min_day: Optional[str] = None
    max_day: Optional[str] = None
    matched: List[Tuple[Dict[str, Any], str, str]] = []

    for record in records:
        if not isinstance(record, dict):
            continue
        source = str(record.get("source") or "unknown")
        if allowed_sources is not None and source not in allowed_sources:
            continue

        raw_ts = record.get("ts")
        if not (isinstance(raw_ts, str) and raw_ts):
            raw_date = record.get("date")
            if isinstance(raw_date, str) and len(raw_date) == 10:
                if min_guard and raw_date < min_guard:
                    continue
                if max_guard and raw_date > max_guard:
                    continue

        rec_day = _local_day(record, tz=tz_obj)
        if not rec_day:
            continue
        if since is not None and rec_day < since:
            continue
        if until is not None and rec_day > until:
            continue

        if min_day is None or rec_day < min_day:
            min_day = rec_day
        if max_day is None or rec_day > max_day:
            max_day = rec_day
        matched.append((record, source, rec_day))

    return matched, min_day, max_day


def _cache_hit_rate(inp: int, cache_read: int, cache_write: int) -> Optional[float]:
    denom = inp + cache_read + cache_write
    if denom <= 0:
        return None
    return round(float(Decimal(cache_read) / Decimal(denom)), 6)


def _compute_period_bounds(
    since: Optional[str],
    until: Optional[str],
    days: Optional[int],
    min_day: Optional[str],
    max_day: Optional[str],
    anchor: date,
) -> Tuple[str, str, int]:
    period_start = since if since is not None else (min_day or anchor.isoformat())
    period_end = until if until is not None else (max_day or anchor.isoformat())
    if days is None and min_day and max_day:
        computed_days = (date.fromisoformat(max_day) - date.fromisoformat(min_day)).days + 1
    else:
        computed_days = days if days is not None else 0
    return period_start, period_end, computed_days


def _build_tool_rows(
    matched: Sequence[Tuple[Dict[str, Any], str, str]],
    rates_table: Dict[str, List[Optional[Decimal]]],
    outcomes_mod: Any,
    readers_mod: Any,
) -> Tuple[List[Dict[str, Any]], List[int], int, int, Decimal, int, int, int, set]:
    parts_acc = [0, 0, 0, 0, 0]
    total_tokens = 0
    requests = 0
    actual_cost_dec = Decimal(0)
    actual_priced_requests = 0
    actual_priced_tokens = 0
    actual_unpriced_tokens = 0
    actual_models_seen = set()

    buckets: Dict[str, Dict[str, Any]] = {}
    for record, source, _rec_day in matched:
        requests += 1
        rec_model = str(record.get("model") or "unknown")
        actual_models_seen.add(rec_model)

        replay_parts, rec_total = _extract_replay_parts(record, readers_mod)
        for idx in range(5):
            parts_acc[idx] += replay_parts[idx]
        total_tokens += rec_total

        bucket = buckets.get(source)
        if bucket is None:
            bucket = {
                "source": source,
                "calls": 0,
                "priced_calls": 0,
                "unpriced_calls": 0,
                "parts": [0, 0, 0, 0, 0],
                "total_tokens": 0,
                "priced_tokens": 0,
                "unpriced_tokens": 0,
                "cost_dec": Decimal(0),
                "model_tokens": {},
                "model_calls": {},
            }
            buckets[source] = bucket

        bucket["calls"] += 1
        for idx in range(5):
            bucket["parts"][idx] += replay_parts[idx]
        bucket["total_tokens"] += rec_total
        bucket["model_tokens"][rec_model] = bucket["model_tokens"].get(rec_model, 0) + rec_total
        bucket["model_calls"][rec_model] = bucket["model_calls"].get(rec_model, 0) + 1

        priced_parts, resolved_rates = outcomes_mod._model_rates(record, rates_table)
        if priced_parts is not None and resolved_rates is not None:
            actual_priced_requests += 1
            actual_priced_tokens += rec_total
            rec_cost = sum(
                (Decimal(part) * rate for part, rate in zip(priced_parts, resolved_rates)
                 if rate is not None and part),
                Decimal(0),
            ) / _MILLION
            actual_cost_dec += rec_cost
            bucket["priced_calls"] += 1
            bucket["priced_tokens"] += rec_total
            bucket["cost_dec"] += rec_cost
        else:
            actual_unpriced_tokens += rec_total
            bucket["unpriced_calls"] += 1
            bucket["unpriced_tokens"] += rec_total

    tool_rows: List[Dict[str, Any]] = []
    for source, b in buckets.items():
        inp, out, cr, cw, rs = b["parts"]
        calls = b["calls"]
        priced_calls = b["priced_calls"]
        unpriced_calls = b["unpriced_calls"]
        priced_tokens = b["priced_tokens"]
        unpriced_tokens = b["unpriced_tokens"]
        b_total = b["total_tokens"]
        cost_dec: Decimal = b["cost_dec"]

        if calls == 0:
            pricing_status = "empty"
        elif priced_calls == 0:
            pricing_status = "unpriced"
        elif unpriced_calls == 0:
            pricing_status = "full"
        else:
            pricing_status = "partial"

        if priced_calls > 0:
            cost_usd: Optional[float] = round(float(cost_dec), 6)
            cost_per_call: Optional[float] = round(float(cost_dec / Decimal(priced_calls)), 6)
            cost_per_1m: Optional[float] = (
                round(float(cost_dec * _MILLION / Decimal(priced_tokens)), 6)
                if priced_tokens > 0
                else None
            )
        else:
            cost_usd = None
            cost_per_call = None
            cost_per_1m = None

        tokens_per_call: Optional[float] = (
            round(float(Decimal(b_total) / Decimal(calls)), 1) if calls > 0 else None
        )

        top_model: Optional[str] = None
        if b["model_tokens"]:
            top_model = min(
                b["model_tokens"].keys(),
                key=lambda m: (-b["model_tokens"][m], -b["model_calls"][m], m),
            )

        tool_rows.append({
            "source": source,
            "label": _source_label(source),
            "calls": calls,
            "priced_calls": priced_calls,
            "unpriced_calls": unpriced_calls,
            "input_tokens": inp,
            "output_tokens": out,
            "cache_read_tokens": cr,
            "cache_write_tokens": cw,
            "reasoning_tokens": rs,
            "total_tokens": b_total,
            "priced_tokens": priced_tokens,
            "unpriced_tokens": unpriced_tokens,
            "cache_hit_rate": _cache_hit_rate(inp, cr, cw),
            "pricing_status": pricing_status,
            "cost_usd": cost_usd,
            "cost_per_1m_tokens": cost_per_1m,
            "cost_per_call": cost_per_call,
            "tokens_per_call": tokens_per_call,
            "top_model": top_model,
        })

    return (
        tool_rows,
        parts_acc,
        total_tokens,
        requests,
        actual_cost_dec,
        actual_priced_requests,
        actual_priced_tokens,
        actual_unpriced_tokens,
        actual_models_seen,
    )


def build_compare(
    records: Sequence[Dict[str, Any]],
    *,
    by: str = "model",
    period: str = "week",
    models: Optional[Sequence[str]] = None,
    sources: Optional[Sequence[str]] = None,
    sort: str = "cost",
    top: Optional[int] = None,
    demo: bool = False,
    today: Optional[date] = None,
    tz_name: Optional[str] = None,
) -> Dict[str, Any]:
    """Build the structured offline model simulation or tool comparison payload."""
    from . import outcomes, pricing_catalog, pricing_overrides, readers

    if by not in VALID_BYS:
        raise ValueError(f"invalid by: {by!r}")
    valid_sorts = VALID_MODEL_SORTS if by == "model" else VALID_TOOL_SORTS
    if sort not in valid_sorts:
        raise ValueError(f"invalid sort: {sort!r}")
    if top is not None and (isinstance(top, bool) or not isinstance(top, int) or top < 1 or top > MAX_TOP):
        raise ValueError(f"invalid top: {top!r}")

    tz_obj, tz_label = _resolve_tz(tz_name)
    since, until, days, anchor = resolve_window(period, today=today, tz=tz_obj)
    allowed_sources = set(sources) if sources else None

    rates_table = outcomes._reference_rates()
    matched, min_day, max_day = _filter_window_records(
        records, allowed_sources=allowed_sources, since=since, until=until, tz_obj=tz_obj,
    )
    period_start, period_end, computed_days = _compute_period_bounds(
        since, until, days, min_day, max_day, anchor,
    )

    if by == "tool":
        (
            tool_rows,
            parts_acc,
            total_tokens,
            requests,
            actual_cost_dec,
            actual_priced_requests,
            actual_priced_tokens,
            actual_unpriced_tokens,
            actual_models_seen,
        ) = _build_tool_rows(matched, rates_table, outcomes, readers)

        if actual_priced_requests > 0:
            actual_cost_json: Optional[float] = round(float(actual_cost_dec), 6)
        elif requests == 0:
            actual_cost_json = 0.0
        else:
            actual_cost_json = None

        # Only annotate best_value_tool when at least 2 tools have priced unit cost.
        priced_tools = [r for r in tool_rows if r["cost_per_1m_tokens"] is not None]
        best_value_tool: Optional[str] = None
        if len(priced_tools) >= 2:
            best_row = min(
                priced_tools,
                key=lambda r: (
                    r["cost_per_1m_tokens"],
                    0 if r["pricing_status"] == "full" else 1,
                    r["source"],
                ),
            )
            best_value_tool = best_row["source"]

        if sort == "tokens":
            tool_rows.sort(key=lambda r: (-r["total_tokens"], -r["calls"], r["source"]))
        elif sort == "calls":
            tool_rows.sort(key=lambda r: (-r["calls"], -r["total_tokens"], r["source"]))
        elif sort == "rate":
            tool_rows.sort(key=lambda r: (
                0 if r["cost_per_1m_tokens"] is not None else 1,
                r["cost_per_1m_tokens"] if r["cost_per_1m_tokens"] is not None else float("inf"),
                0 if r["pricing_status"] == "full" else 1,
                r["source"],
            ))
        elif sort == "name":
            tool_rows.sort(key=lambda r: (r["label"].lower(), r["source"]))
        else:
            # Default for --by tool: highest spend first, unpriced last.
            tool_rows.sort(key=lambda r: (
                0 if r["cost_usd"] is not None else 1,
                -(r["cost_usd"] if r["cost_usd"] is not None else 0.0),
                -r["total_tokens"],
                r["source"],
            ))

        if top is not None:
            tool_rows = tool_rows[:top]

        return {
            "schema": COMPARE_SCHEMA,
            "by": "tool",
            "period": period,
            "period_start": period_start,
            "period_end": period_end,
            "days": computed_days,
            "timezone": tz_label,
            "demo": bool(demo),
            "sources_filter": sorted(allowed_sources) if allowed_sources is not None else [],
            "workload": {
                "input_tokens": parts_acc[0],
                "output_tokens": parts_acc[1],
                "cache_read_tokens": parts_acc[2],
                "cache_write_tokens": parts_acc[3],
                "reasoning_tokens": parts_acc[4],
                "total_tokens": total_tokens,
                "requests": requests,
                "actual_cost_usd": actual_cost_json,
                "actual_priced_tokens": actual_priced_tokens,
                "actual_unpriced_tokens": actual_unpriced_tokens,
                "actual_models": sorted(actual_models_seen),
            },
            "tools": tool_rows,
            "best_value_tool": best_value_tool,
            "sort": sort,
            "top": top,
        }

    builtin_rates = outcomes._builtin_reference_rates()
    builtin_entries = pricing_catalog.builtin_reference_entries()
    catalog = pricing_catalog.load_catalog()
    override_rates = pricing_overrides.to_decimal_rates()

    parts_acc = [0, 0, 0, 0, 0]
    total_tokens = 0
    requests = 0
    actual_cost_dec = Decimal(0)
    actual_priced_requests = 0
    actual_priced_tokens = 0
    actual_unpriced_tokens = 0
    actual_models_seen = set()

    for record, _source, _rec_day in matched:
        requests += 1
        rec_model = str(record.get("model") or "unknown")
        actual_models_seen.add(rec_model)

        replay_parts, rec_total = _extract_replay_parts(record, readers)
        for idx in range(5):
            parts_acc[idx] += replay_parts[idx]
        total_tokens += rec_total

        priced_parts, resolved_rates = outcomes._model_rates(record, rates_table)
        if priced_parts is not None and resolved_rates is not None:
            actual_priced_requests += 1
            actual_priced_tokens += rec_total
            rec_cost = sum(
                (Decimal(part) * rate for part, rate in zip(priced_parts, resolved_rates)
                 if rate is not None and part),
                Decimal(0),
            ) / _MILLION
            actual_cost_dec += rec_cost
        else:
            actual_unpriced_tokens += rec_total

    if actual_priced_requests > 0:
        actual_cost_opt: Optional[Decimal] = actual_cost_dec
        actual_cost_json = round(float(actual_cost_dec), 6)
    elif requests == 0:
        actual_cost_opt = Decimal(0)
        actual_cost_json = 0.0
    else:
        actual_cost_opt = None
        actual_cost_json = None

    if models is not None:
        candidate_models = _dedupe_keep_order(models)
    else:
        candidate_models = [m for m in DEFAULT_BASKET if m in rates_table]

    model_rows = [
        _simulate_model(
            name,
            parts_acc,
            actual_cost_opt,
            rates_table,
            builtin_rates,
            builtin_entries,
            catalog,
            overrides=override_rates,
        )
        for name in candidate_models
    ]
    # Always determine cheapest_complete over the full candidate set before sorting/slicing.
    cheapest_rows = sorted(
        model_rows,
        key=lambda row: (
            0 if row["known"] else 1,
            row["simulated_cost_usd"] if row["simulated_cost_usd"] is not None else float("inf"),
            0 if row["complete"] else 1,
            row["model"],
        ),
    )
    cheapest_complete: Optional[str] = None
    for row in cheapest_rows:
        if row["known"] and row["complete"]:
            cheapest_complete = row["model"]
            break

    if sort == "delta":
        model_rows.sort(
            key=lambda row: (
                0 if row["known"] else 1,
                0 if row["delta_usd"] is not None else 1,
                row["delta_usd"] if row["delta_usd"] is not None else float("inf"),
                row["simulated_cost_usd"] if row["simulated_cost_usd"] is not None else float("inf"),
                0 if row["complete"] else 1,
                row["model"],
            )
        )
    elif sort == "name":
        model_rows.sort(key=lambda row: (row["model"].lower(), row["model"]))
    else:
        model_rows = cheapest_rows

    if top is not None:
        model_rows = model_rows[:top]

    return {
        "schema": COMPARE_SCHEMA,
        "by": "model",
        "period": period,
        "period_start": period_start,
        "period_end": period_end,
        "days": computed_days,
        "timezone": tz_label,
        "demo": bool(demo),
        "sources_filter": sorted(allowed_sources) if allowed_sources is not None else [],
        "workload": {
            "input_tokens": parts_acc[0],
            "output_tokens": parts_acc[1],
            "cache_read_tokens": parts_acc[2],
            "cache_write_tokens": parts_acc[3],
            "reasoning_tokens": parts_acc[4],
            "total_tokens": total_tokens,
            "requests": requests,
            "actual_cost_usd": actual_cost_json,
            "actual_priced_tokens": actual_priced_tokens,
            "actual_unpriced_tokens": actual_unpriced_tokens,
            "actual_models": sorted(actual_models_seen),
        },
        "models": model_rows,
        "cheapest_complete": cheapest_complete,
        "sort": sort,
        "top": top,
    }


def _display_width(value: str) -> int:
    width = 0
    for ch in value:
        width += 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
    return width


def _pad(value: str, width: int) -> str:
    return value + " " * max(0, width - _display_width(value))


def _rpad(value: str, width: int) -> str:
    return " " * max(0, width - _display_width(value)) + value


def _clean_label(value: Any) -> str:
    return (
        str(value)
        .replace("\x00", "")
        .replace("\r\n", " ")
        .replace("\r", " ")
        .replace("\n", " ")
        .replace("\u2028", " ")
        .replace("\u2029", " ")
        .replace("\u0085", " ")
    )


def _md_cell(value: Any) -> str:
    return _clean_label(value).replace("\\", "\\\\").replace("|", "\\|").replace("`", "\\`")


def _fmt_int(value: int) -> str:
    return f"{int(value):,}"


def _fmt_usd(value: float) -> str:
    return f"${value:,.2f}"


def _fmt_signed_usd(value: float) -> str:
    if value > 0:
        return f"+${value:,.2f}"
    if value < 0:
        return f"-${abs(value):,.2f}"
    return "$0.00"


def _fmt_pct(value: float) -> str:
    sign = "+" if value > 0 else ""
    return f"{sign}{value:.1f}%"


def _fmt_coverage(row: Dict[str, Any], lang: str) -> str:
    if not row["known"]:
        return _t(lang, "cov_unknown")
    if row["complete"]:
        return _t(lang, "cov_full")
    sep = "、" if lang == "zh" else ", "
    labels = [_t(lang, f"part_{part}") for part in row["missing_parts"]]
    return _t(lang, "cov_partial", parts=sep.join(labels))


def _fmt_actual_line(workload: Dict[str, Any], lang: str) -> str:
    actual = workload["actual_cost_usd"]
    unpriced = workload["actual_unpriced_tokens"]
    if actual is None:
        return _t(lang, "actual_line", cost=_t(lang, "actual_unpriced_only", unpriced=_fmt_int(unpriced)))
    cost_s = _fmt_usd(actual)
    if unpriced > 0:
        cost_s += _t(lang, "actual_unpriced_suffix", unpriced=_fmt_int(unpriced))
    return _t(lang, "actual_line", cost=cost_s)


def _fmt_vs_actual(row: Dict[str, Any], dash: str) -> str:
    if not row["known"] or row["delta_usd"] is None:
        return dash
    base = _fmt_signed_usd(row["delta_usd"])
    if row["delta_pct"] is not None:
        return f"{base} ({_fmt_pct(row['delta_pct'])})"
    return base


def _fmt_hit_rate(rate: Optional[float], dash: str) -> str:
    if rate is None:
        return dash
    return f"{rate * 100:.1f}%"


def _fmt_unit_usd(value: Optional[float], dash: str) -> str:
    if value is None:
        return dash
    if value < 0.01 and value > 0:
        return f"${value:,.4f}"
    return f"${value:,.2f}"


def _fmt_tool_status(row: Dict[str, Any], lang: str) -> str:
    status = row["pricing_status"]
    if status == "full":
        return _t(lang, "tool_status_full")
    if status == "partial":
        return _t(lang, "tool_status_partial", priced=_fmt_int(row["priced_calls"]), calls=_fmt_int(row["calls"]))
    return _t(lang, "tool_status_unpriced")


def _csv_text_cell(value: Any) -> str:
    if value is None:
        return ""
    text = str(value).replace("\x00", "")
    if text and (text[0] in ("\t", "\r") or _CSV_FORMULA_RE.match(text)):
        return "'" + text
    return text


def _csv_num_cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _header_lines(report: Dict[str, Any], lang: str) -> List[str]:
    is_tool = report.get("by") == "tool"
    period_label = _PERIOD_LABELS[lang].get(report["period"], report["period"])
    if is_tool:
        title_key = "title_tool_demo" if report.get("demo") else "title_tool"
    else:
        title_key = "title_demo" if report.get("demo") else "title"
    lines = [_t(lang, title_key, period=period_label)]
    if report["period"] == "all":
        lines.append(_t(lang, "window_line_all", since=report["period_start"], until=report["period_end"]))
    else:
        lines.append(_t(lang, "window_line", since=report["period_start"], until=report["period_end"], days=report["days"]))
    if report.get("sources_filter"):
        lines.append(_t(lang, "source_line", sources=", ".join(report["sources_filter"])))
    sort_mode = report.get("sort") or "cost"
    if sort_mode != "cost":
        sort_label = _t(lang, f"sort_{sort_mode}") if sort_mode in VALID_SORTS else str(sort_mode)
        lines.append(_t(lang, "sort_line", sort=sort_label))
    top_limit = report.get("top")
    if isinstance(top_limit, int) and not isinstance(top_limit, bool):
        lines.append(_t(lang, "top_line", top=top_limit))
    if is_tool and report.get("best_value_tool"):
        best_src = report["best_value_tool"]
        best_label = _clean_label(_source_label(best_src))
        lines.append(_t(lang, "best_value_line", tool=best_label))
    w = report["workload"]
    lines.append(_t(
        lang, "workload_line",
        inp=_fmt_int(w["input_tokens"]),
        out=_fmt_int(w["output_tokens"]),
        cr=_fmt_int(w["cache_read_tokens"]),
        cw=_fmt_int(w["cache_write_tokens"]),
        rs=_fmt_int(w["reasoning_tokens"]),
        reqs=_fmt_int(w["requests"]),
    ))
    if w["requests"] > 0:
        lines.append(_fmt_actual_line(w, lang))
    return lines


def format_terminal(report: Dict[str, Any], lang: str = "en") -> str:
    """Render an aligned bilingual terminal model or tool comparison table."""
    lang = "zh" if lang == "zh" else "en"
    dash = _t(lang, "dash")
    lines = _header_lines(report, lang)
    w = report["workload"]
    if w["requests"] == 0:
        lines.extend(["", _t(lang, "empty")])
        return "\n".join(lines)

    if report.get("by") == "tool":
        best_src = report.get("best_value_tool")
        tool_table: List[Tuple[str, str, str, str, str, str, str, str, str]] = []
        for row in report["tools"]:
            is_best = bool(best_src and row["source"] == best_src)
            label_s = _clean_label(row["label"])
            calls_s = _fmt_int(row["calls"])
            toks_s = _fmt_int(row["total_tokens"])
            hit_s = _fmt_hit_rate(row["cache_hit_rate"], dash)
            cost_s = _fmt_usd(row["cost_usd"]) if row["cost_usd"] is not None else _t(lang, "tool_cost_unpriced")
            per_1m_s = _fmt_unit_usd(row["cost_per_1m_tokens"], dash)
            per_call_s = _fmt_unit_usd(row["cost_per_call"], dash)
            top_m_s = _clean_label(row["top_model"]) if row.get("top_model") else dash
            status_s = _fmt_tool_status(row, lang) + (_t(lang, "best_value_tag") if is_best else "")
            tool_table.append((label_s, calls_s, toks_s, hit_s, cost_s, per_1m_s, per_call_s, top_m_s, status_s))

        headers = (
            _t(lang, "col_tool"),
            _t(lang, "col_calls"),
            _t(lang, "col_tokens"),
            _t(lang, "col_cache_hit"),
            _t(lang, "col_cost"),
            _t(lang, "col_per_1m"),
            _t(lang, "col_per_call"),
            _t(lang, "col_top_model"),
            _t(lang, "col_status"),
        )
        widths = [
            max([_display_width(headers[i])] + [_display_width(r[i]) for r in tool_table])
            for i in range(9)
        ]
        lines.append("")
        lines.append(
            f"  {_pad(headers[0], widths[0])}  {_rpad(headers[1], widths[1])}  "
            f"{_rpad(headers[2], widths[2])}  {_rpad(headers[3], widths[3])}  "
            f"{_rpad(headers[4], widths[4])}  {_rpad(headers[5], widths[5])}  "
            f"{_rpad(headers[6], widths[6])}  {_pad(headers[7], widths[7])}  {headers[8]}"
        )
        for r in tool_table:
            lines.append(
                f"  {_pad(r[0], widths[0])}  {_rpad(r[1], widths[1])}  "
                f"{_rpad(r[2], widths[2])}  {_rpad(r[3], widths[3])}  "
                f"{_rpad(r[4], widths[4])}  {_rpad(r[5], widths[5])}  "
                f"{_rpad(r[6], widths[6])}  {_pad(r[7], widths[7])}  {r[8]}"
            )
        footnote_key = "footnote_tool_demo" if report.get("demo") else "footnote_tool"
        lines.extend(["", _t(lang, footnote_key)])
        return "\n".join(lines)

    cheapest_complete = report.get("cheapest_complete")
    table_rows: List[Tuple[str, str, str, str]] = []
    for row in report["models"]:
        is_best = bool(cheapest_complete and row["model"] == cheapest_complete and row["known"] and row["complete"])
        model_s = _clean_label(row["label"])
        sim_s = _fmt_usd(row["simulated_cost_usd"]) if row["known"] and row["simulated_cost_usd"] is not None else dash
        vs_s = _fmt_vs_actual(row, dash)
        cov_s = _fmt_coverage(row, lang) + (_t(lang, "best_tag") if is_best else "")
        table_rows.append((model_s, sim_s, vs_s, cov_s))

    headers = (
        _t(lang, "col_model"),
        _t(lang, "col_sim_cost"),
        _t(lang, "col_vs_actual"),
        _t(lang, "col_coverage"),
    )
    widths = [
        max([_display_width(headers[i])] + [_display_width(r[i]) for r in table_rows])
        for i in range(4)
    ]

    lines.append("")
    lines.append(
        f"  {_pad(headers[0], widths[0])}  {_rpad(headers[1], widths[1])}  "
        f"{_rpad(headers[2], widths[2])}  {headers[3]}"
    )
    for model_s, sim_s, vs_s, cov_s in table_rows:
        lines.append(
            f"  {_pad(model_s, widths[0])}  {_rpad(sim_s, widths[1])}  "
            f"{_rpad(vs_s, widths[2])}  {cov_s}"
        )

    footnote_key = "footnote_demo" if report.get("demo") else "footnote"
    lines.extend(["", _t(lang, footnote_key)])
    return "\n".join(lines)


def format_markdown(report: Dict[str, Any], lang: str = "en") -> str:
    """Render an escaped GitHub-flavored Markdown comparison table."""
    lang = "zh" if lang == "zh" else "en"
    dash = _t(lang, "dash")
    header = _header_lines(report, lang)
    lines = [f"## {header[0]}", ""]
    for meta in header[1:]:
        cleaned_meta = ": ".join(part.strip() for part in meta.split(":", 1)) if ":" in meta else meta
        lines.append(f"- {_md_cell(cleaned_meta)}")
    lines.append("")

    if report["workload"]["requests"] == 0:
        lines.append(_t(lang, "empty"))
        return "\n".join(lines)

    if report.get("by") == "tool":
        lines.extend([
            (
                f"| {_t(lang, 'col_tool')} | {_t(lang, 'col_calls')} | "
                f"{_t(lang, 'col_tokens')} | {_t(lang, 'col_cache_hit')} | "
                f"{_t(lang, 'col_cost')} | {_t(lang, 'col_per_1m')} | "
                f"{_t(lang, 'col_per_call')} | {_t(lang, 'col_top_model')} | "
                f"{_t(lang, 'col_status')} |"
            ),
            "|---|---:|---:|---:|---:|---:|---:|---|---|",
        ])
        best_src = report.get("best_value_tool")
        for row in report["tools"]:
            is_best = bool(best_src and row["source"] == best_src)
            raw_label = _md_cell(row["label"])
            label_s = f"**{raw_label}**" if is_best else raw_label
            calls_s = _fmt_int(row["calls"])
            toks_s = _fmt_int(row["total_tokens"])
            hit_s = _fmt_hit_rate(row["cache_hit_rate"], dash)
            cost_s = _fmt_usd(row["cost_usd"]) if row["cost_usd"] is not None else _md_cell(_t(lang, "tool_cost_unpriced"))
            per_1m_s = _fmt_unit_usd(row["cost_per_1m_tokens"], dash)
            per_call_s = _fmt_unit_usd(row["cost_per_call"], dash)
            top_m_s = f"`{_md_cell(row['top_model'])}`" if row.get("top_model") else dash
            status_raw = _fmt_tool_status(row, lang) + (_t(lang, "best_value_md_tag") if is_best else "")
            status_s = _md_cell(status_raw)
            lines.append(
                f"| {label_s} | {calls_s} | {toks_s} | {hit_s} | {cost_s} | "
                f"{per_1m_s} | {per_call_s} | {top_m_s} | {status_s} |"
            )
        footnote_key = "footnote_tool_demo" if report.get("demo") else "footnote_tool"
        lines.extend(["", f"> {_t(lang, footnote_key)}"])
        return "\n".join(lines)

    lines.extend([
        (
            f"| {_t(lang, 'col_model')} | {_t(lang, 'col_sim_cost')} | "
            f"{_t(lang, 'col_delta')} | {_t(lang, 'col_change')} | {_t(lang, 'col_coverage')} |"
        ),
        "|---|---:|---:|---:|---|",
    ])
    cheapest_complete = report.get("cheapest_complete")
    for row in report["models"]:
        is_best = bool(cheapest_complete and row["model"] == cheapest_complete and row["known"] and row["complete"])
        model_code = f"`{_md_cell(row['label'])}`"
        model_s = f"**{model_code}**" if is_best else model_code
        if row["known"] and row["simulated_cost_usd"] is not None:
            sim_s = _fmt_usd(row["simulated_cost_usd"])
        else:
            sim_s = dash
        delta_s = _fmt_signed_usd(row["delta_usd"]) if row["known"] and row["delta_usd"] is not None else dash
        pct_s = _fmt_pct(row["delta_pct"]) if row["known"] and row["delta_pct"] is not None else dash
        cov_raw = _fmt_coverage(row, lang) + (_t(lang, "best_md_tag") if is_best else "")
        cov_s = _md_cell(cov_raw)
        lines.append(f"| {model_s} | {sim_s} | {delta_s} | {pct_s} | {cov_s} |")

    footnote_key = "footnote_demo" if report.get("demo") else "footnote"
    lines.extend(["", f"> {_t(lang, footnote_key)}"])
    return "\n".join(lines)


def format_csv(report: Dict[str, Any]) -> str:
    """Render RFC 4180 CSV with formula-injection protection on text cells."""
    buf = io.StringIO(newline="")
    writer = csv.writer(buf, lineterminator="\r\n")
    if report.get("by") == "tool":
        writer.writerow([
            "source", "label", "calls", "priced_calls", "unpriced_calls",
            "input_tokens", "output_tokens", "cache_read_tokens",
            "cache_write_tokens", "reasoning_tokens", "total_tokens",
            "priced_tokens", "unpriced_tokens", "cache_hit_rate",
            "pricing_status", "cost_usd", "cost_per_1m_tokens",
            "cost_per_call", "tokens_per_call", "top_model", "best_value",
        ])
        best_src = report.get("best_value_tool")
        for row in report["tools"]:
            writer.writerow([
                _csv_text_cell(row["source"]),
                _csv_text_cell(row["label"]),
                _csv_num_cell(row["calls"]),
                _csv_num_cell(row["priced_calls"]),
                _csv_num_cell(row["unpriced_calls"]),
                _csv_num_cell(row["input_tokens"]),
                _csv_num_cell(row["output_tokens"]),
                _csv_num_cell(row["cache_read_tokens"]),
                _csv_num_cell(row["cache_write_tokens"]),
                _csv_num_cell(row["reasoning_tokens"]),
                _csv_num_cell(row["total_tokens"]),
                _csv_num_cell(row["priced_tokens"]),
                _csv_num_cell(row["unpriced_tokens"]),
                _csv_num_cell(row["cache_hit_rate"]),
                _csv_text_cell(row["pricing_status"]),
                _csv_num_cell(row["cost_usd"]),
                _csv_num_cell(row["cost_per_1m_tokens"]),
                _csv_num_cell(row["cost_per_call"]),
                _csv_num_cell(row["tokens_per_call"]),
                _csv_text_cell(row["top_model"]),
                _csv_num_cell(bool(best_src and row["source"] == best_src)),
            ])
    else:
        writer.writerow([
            "model", "vendor", "known", "rate_source", "complete",
            "missing_parts", "simulated_cost_usd", "delta_usd",
            "delta_pct", "cheapest_complete",
        ])
        cheapest = report.get("cheapest_complete")
        for row in report["models"]:
            writer.writerow([
                _csv_text_cell(row["model"]),
                _csv_text_cell(row["vendor"]),
                _csv_num_cell(row["known"]),
                _csv_text_cell(row["rate_source"]),
                _csv_num_cell(row["complete"]),
                _csv_text_cell(";".join(row["missing_parts"])),
                _csv_num_cell(row["simulated_cost_usd"]),
                _csv_num_cell(row["delta_usd"]),
                _csv_num_cell(row["delta_pct"]),
                _csv_num_cell(bool(cheapest and row["model"] == cheapest and row["known"] and row["complete"])),
            ])
    return buf.getvalue()


def _build_help_parser(lang: str) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="tokens compare",
        description=_t(lang, "help_desc"),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=_t(lang, "help_examples"),
    )
    parser.add_argument("--by", choices=VALID_BYS, default="model", help=_t(lang, "help_by"))
    parser.add_argument("--period", choices=VALID_PERIODS, default="week", help=_t(lang, "help_period"))
    parser.add_argument("--models", metavar="M1,M2,...", action="append", help=_t(lang, "help_models"))
    parser.add_argument("--source", action="append", help=_t(lang, "help_source"))
    parser.add_argument("--format", choices=VALID_FORMATS, default="table", help=_t(lang, "help_format"))
    parser.add_argument("--json", action="store_true", help=_t(lang, "help_json"))
    parser.add_argument("--sort", choices=VALID_SORTS, default="cost", help=_t(lang, "help_sort"))
    parser.add_argument("--top", metavar="N", help=_t(lang, "help_top"))
    parser.add_argument("--demo", action="store_true", help=_t(lang, "help_demo"))
    parser.add_argument("--lang", choices=lang_module.SUPPORTED, help=_t(lang, "help_lang"))
    parser.add_argument("--timezone", metavar="ZONE", help=_t(lang, "help_timezone"))
    parser.add_argument("--no-cache", action="store_true", help=_t(lang, "help_no_cache"))
    return parser


def _parse_argv(raw_argv: Sequence[str], valid_sources: Sequence[str]) -> Tuple[Optional[Dict[str, Any]], int]:
    lang = _error_lang(_lang_hint(raw_argv))
    args_list = list(raw_argv)
    tokens: List[str] = []
    removed_cmd = False
    i = 0
    while i < len(args_list):
        tok = args_list[i]
        if tok in ("-h", "--help"):
            _build_help_parser(lang).print_help()
            return None, 0
        if not removed_cmd and tok == "compare":
            removed_cmd = True
            i += 1
            continue
        tokens.append(tok)
        if tok in _VALUE_FLAGS and i + 1 < len(args_list):
            tokens.append(args_list[i + 1])
            i += 2
            continue
        i += 1

    opts: Dict[str, Any] = {
        "by": "model",
        "period": "week",
        "models": None,
        "sources": [],
        "format": "table",
        "sort": "cost",
        "top": None,
        "demo": False,
        "lang": None,
        "timezone": None,
        "no_cache": False,
    }
    collected_models: List[str] = []
    saw_models = False
    saw_json = False
    format_raw: Optional[str] = None

    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok == "--demo":
            opts["demo"] = True
            i += 1
            continue
        if tok == "--no-cache":
            opts["no_cache"] = True
            i += 1
            continue
        if tok == "--json":
            saw_json = True
            i += 1
            continue
        if tok in _VALUE_FLAGS:
            if i + 1 >= len(tokens):
                return None, _fail(lang, "err_missing_value", flag=tok)
            flag, value = tok, tokens[i + 1]
            i += 2
        elif any(tok.startswith(f + "=") for f in _VALUE_FLAGS):
            flag, value = tok.split("=", 1)
            i += 1
        else:
            return None, _fail(lang, "err_unrecognized", args=tok)

        if flag == "--by":
            if value not in VALID_BYS:
                return None, _fail(lang, "err_invalid_by", value=repr(value))
            opts["by"] = value
        elif flag == "--period":
            if value not in VALID_PERIODS:
                return None, _fail(lang, "err_invalid_period", value=repr(value))
            opts["period"] = value
        elif flag == "--format":
            if value not in VALID_FORMATS:
                return None, _fail(lang, "err_invalid_format", value=repr(value))
            format_raw = value
        elif flag == "--sort":
            if value not in VALID_SORTS:
                return None, _fail(lang, "err_invalid_sort", value=repr(value))
            opts["sort"] = value
        elif flag == "--top":
            parsed_top = _parse_top_value(value)
            if parsed_top is None:
                return None, _fail(lang, "err_invalid_top", value=repr(value))
            opts["top"] = parsed_top
        elif flag == "--models":
            saw_models = True
            parsed = _parse_models_value(value)
            if not parsed:
                return None, _fail(lang, "err_invalid_models", value=repr(value))
            collected_models.extend(parsed)
        elif flag == "--source":
            if value != "auto" and value not in valid_sources:
                sep = "、" if lang == "zh" else ", "
                choices = sep.join(sorted(valid_sources) + ["auto"])
                return None, _fail(lang, "err_invalid_source", value=repr(value), choices=choices)
            opts["sources"].append(value)
        elif flag == "--lang":
            if value not in lang_module.SUPPORTED:
                return None, _fail(lang, "err_invalid_lang", value=repr(value))
            opts["lang"] = value
            lang = value
        elif flag == "--timezone":
            opts["timezone"] = value

    if saw_json:
        if format_raw is not None and _FORMAT_ALIASES[format_raw] != "json":
            return None, _fail(lang, "err_json_format_conflict", value=repr(format_raw))
        opts["format"] = "json"
    else:
        opts["format"] = _FORMAT_ALIASES[format_raw] if format_raw is not None else "table"

    valid_sorts = VALID_MODEL_SORTS if opts["by"] == "model" else VALID_TOOL_SORTS
    if opts["sort"] not in valid_sorts:
        sep = "、" if lang == "zh" else ", "
        return None, _fail(
            lang,
            "err_sort_for_by",
            by=opts["by"],
            value=repr(opts["sort"]),
            choices=sep.join(valid_sorts),
        )

    if saw_models:
        opts["models"] = _dedupe_keep_order(collected_models)
    opts["lang"] = opts["lang"] or lang
    return opts, 0


def run_cli(
    raw_argv: Sequence[str],
    *,
    records_loader: Optional[Callable[..., List[Dict[str, Any]]]] = None,
    today: Optional[date] = None,
) -> int:
    """Entry point for ``tokens compare``."""
    from . import readers, sources as source_registry

    valid_sources = sorted(source_registry.NAMES)
    opts, rc = _parse_argv(raw_argv, valid_sources)
    if opts is None:
        return rc

    if opts["timezone"]:
        try:
            config.set_timezone(opts["timezone"])
        except ValueError:
            return _fail(opts["lang"], "err_invalid_tz", value=repr(opts["timezone"]))

    tz_obj, _tz_label = _resolve_tz(opts["timezone"])
    anchor = today or datetime.now(tz_obj).date()

    if opts["demo"]:
        records = _demo_records(anchor, tz_obj)
        source_filter = opts["sources"] if opts["sources"] and "auto" not in opts["sources"] else None
    else:
        selected_sources, _detected, _skipped, _auto = source_registry.resolve(
            opts["sources"] or config.DEFAULT_SOURCES
        )
        if records_loader is not None:
            records = records_loader(sources=selected_sources, use_cache=not opts["no_cache"])
        else:
            try:
                records = readers.read_all(sources=selected_sources, use_cache=not opts["no_cache"])
            except readers.CollectionIncompleteError:
                print(_t(opts["lang"], "err_incomplete"), file=sys.stderr)
                return 1
        source_filter = selected_sources if opts["sources"] else None

    report = build_compare(
        records,
        by=opts["by"],
        period=opts["period"],
        models=opts["models"],
        sources=source_filter,
        sort=opts["sort"],
        top=opts["top"],
        demo=opts["demo"],
        today=anchor,
        tz_name=opts["timezone"],
    )

    fmt = opts["format"]
    if fmt == "json":
        print(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False))
    elif fmt == "markdown":
        print(format_markdown(report, lang=opts["lang"]))
    elif fmt == "csv":
        sys.stdout.write(format_csv(report))
    else:
        print(format_terminal(report, lang=opts["lang"]))
    return 0
