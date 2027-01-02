"""Period-over-period AI spend & efficiency comparison (`tokens diff`).

Compares the active window (default: last 7 local days) against the immediately
preceding equal-length window using the same reader cache and reference pricing
table (``outcomes._reference_rates`` / ``outcomes._model_rates``) as ``top``,
``digest``, and ``outcomes``.

Guarantees:
- Strictly read-only and zero network access.
- Honest unpriced token reporting (never invents prices for unknown models).
- Never emits local file paths, working directories, session IDs, or prompts.
- Localized single-line exit-2 validation errors (EN and ZH).
"""
from __future__ import annotations

import argparse
from datetime import date, datetime, timedelta, tzinfo
from decimal import Decimal
import json
import sys
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple, Union
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import config, lang as lang_module

DIFF_SCHEMA = 1
VALID_PERIODS = ("day", "week", "month")
PERIOD_DAYS = {
    "day": 1,
    "week": 7,
    "month": 30,
}
DISPLAY_MODEL_LIMIT = 10
_MILLION = Decimal(1_000_000)

_VALUE_FLAGS = frozenset({"--period", "--source", "--lang", "--timezone"})

_TEXT = {
    "en": {
        "prefix": "error: ",
        "title": "AI usage diff ({period})",
        "window_line": "Current:  {cur_since} .. {cur_until} ({days}d)",
        "prev_line": "Previous: {prev_since} .. {prev_until} ({days}d)",
        "source_line": "Sources:  {sources}",
        "section_summary": "Summary",
        "section_sources": "By tool",
        "section_models": "Top model movers",
        "col_metric": "Metric",
        "col_current": "Current",
        "col_previous": "Previous",
        "col_delta": "Delta",
        "col_change": "Change",
        "col_tool": "Tool",
        "col_model": "Model",
        "col_tokens_cur": "Cur tok",
        "col_tokens_prev": "Prev tok",
        "col_cost_cur": "Cur $",
        "col_cost_prev": "Prev $",
        "col_cache": "Cache hit",
        "m_cost": "Estimated spend (USD)",
        "m_total_tokens": "Total tokens",
        "m_input_tokens": "Input tokens",
        "m_output_tokens": "Output tokens",
        "m_cache_read_tokens": "Cache read tokens",
        "m_cache_write_tokens": "Cache write tokens",
        "m_reasoning_tokens": "Reasoning tokens",
        "m_requests": "Requests",
        "m_unpriced_tokens": "Unpriced tokens",
        "m_cache_hit_rate": "Cache hit rate",
        "new": "new",
        "dash": "—",
        "empty": "No usage records found in either period.",
        "footnote": "Estimated with official reference prices; unpriced tokens are excluded from spend.",
        "help_desc": "Compare AI spend, token volume, and cache hit rate against the previous period.",
        "help_period": "comparison window: day (1d), week (7d, default), or month (30d)",
        "help_source": "limit to a tool source (repeatable)",
        "help_json": "print machine-readable JSON",
        "help_markdown": "print GitHub-flavored Markdown tables",
        "help_anonymize": "mark report as anonymized (never emits paths, session IDs, or prompts)",
        "help_lang": "output language (en or zh)",
        "help_timezone": "IANA timezone name (e.g. UTC, Asia/Shanghai)",
        "help_no_cache": "bypass the reader cache",
        "help_examples": (
            "Examples:\n"
            "  tokens diff\n"
            "  tokens diff --period month --markdown\n"
            "  tokens diff --source claude --json"
        ),
        "err_invalid_period": "invalid value for --period: {value}; choose from day, week, month",
        "err_invalid_source": "invalid value for --source: {value}; choose from {choices}",
        "err_invalid_lang": "invalid value for --lang: {value}; choose from en, zh",
        "err_invalid_tz": "invalid value for --timezone: {value}; expected an IANA zone name such as Europe/Berlin",
        "err_missing_value": "missing value for {flag}",
        "err_unrecognized": "unrecognized argument: {args}",
        "err_conflict_format": "--json and --markdown cannot be used together",
        "err_incomplete": "Local log collection is incomplete; no diff report was produced.",
    },
    "zh": {
        "prefix": "参数错误：",
        "title": "AI 用量对比（{period}）",
        "window_line": "本期：{cur_since} .. {cur_until}（{days} 天）",
        "prev_line": "上期：{prev_since} .. {prev_until}（{days} 天）",
        "source_line": "来源：{sources}",
        "section_summary": "汇总",
        "section_sources": "按工具",
        "section_models": "主要变动模型",
        "col_metric": "指标",
        "col_current": "本期",
        "col_previous": "上期",
        "col_delta": "变化量",
        "col_change": "幅度",
        "col_tool": "工具",
        "col_model": "模型",
        "col_tokens_cur": "本期 tok",
        "col_tokens_prev": "上期 tok",
        "col_cost_cur": "本期 $",
        "col_cost_prev": "上期 $",
        "col_cache": "缓存命中",
        "m_cost": "估算花费（USD）",
        "m_total_tokens": "总 token",
        "m_input_tokens": "输入 token",
        "m_output_tokens": "输出 token",
        "m_cache_read_tokens": "缓存读取",
        "m_cache_write_tokens": "缓存写入",
        "m_reasoning_tokens": "推理 token",
        "m_requests": "请求次数",
        "m_unpriced_tokens": "未估价 token",
        "m_cache_hit_rate": "缓存命中率",
        "new": "新增",
        "dash": "—",
        "empty": "两段时间内都没有用量记录。",
        "footnote": "金额按官方参考价估算；未估价 token 不计入花费。",
        "help_desc": "对比本期与上一等长周期的 AI 花费、token 用量与缓存命中率。",
        "help_period": "对比周期：day（1天）、week（7天，默认）、month（30天）",
        "help_source": "仅统计指定工具来源（可重复）",
        "help_json": "输出机器可读 JSON",
        "help_markdown": "输出 GitHub 风格 Markdown 表格",
        "help_anonymize": "标记为匿名报告（绝不输出路径、会话 ID 或对话内容）",
        "help_lang": "输出语言（en 或 zh）",
        "help_timezone": "IANA 时区名称（例如 UTC、Asia/Shanghai）",
        "help_no_cache": "跳过读取器缓存",
        "help_examples": (
            "示例：\n"
            "  tokens diff\n"
            "  tokens diff --period month --markdown\n"
            "  tokens diff --source claude --json"
        ),
        "err_invalid_period": "--period 的值 {value} 无效；可选值：day、week、month",
        "err_invalid_source": "--source 的值 {value} 无效；可选值：{choices}",
        "err_invalid_lang": "--lang 的值 {value} 无效；可选值：en、zh",
        "err_invalid_tz": "--timezone 的值 {value} 无效；应为 IANA 时区名称，例如 Europe/Berlin",
        "err_missing_value": "{flag} 缺少参数值",
        "err_unrecognized": "无法识别的参数：{args}",
        "err_conflict_format": "--json 和 --markdown 不能同时使用",
        "err_incomplete": "本地日志采集不完整，未能生成对比报告。",
    },
}

_PERIOD_LABELS = {
    "en": {"day": "day vs yesterday", "week": "7d vs prior 7d", "month": "30d vs prior 30d"},
    "zh": {"day": "今日 vs 昨日", "week": "近 7 天 vs 前 7 天", "month": "近 30 天 vs 前 30 天"},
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


def resolve_windows(
    period: str,
    today: Optional[date] = None,
    tz: Optional[Union[tzinfo, str]] = None,
) -> Dict[str, Any]:
    """Return current and previous inclusive ISO date windows for ``period``."""
    if period not in PERIOD_DAYS:
        raise ValueError(f"invalid period: {period!r}")
    days = PERIOD_DAYS[period]
    tz_obj, _tz_label = _resolve_tz(tz)
    anchor = today or datetime.now(tz_obj).date()
    cur_until = anchor
    cur_since = anchor - timedelta(days=days - 1)
    prev_until = cur_since - timedelta(days=1)
    prev_since = prev_until - timedelta(days=days - 1)
    return {
        "period": period,
        "days": days,
        "current": {"since": cur_since.isoformat(), "until": cur_until.isoformat()},
        "previous": {"since": prev_since.isoformat(), "until": prev_until.isoformat()},
    }


def _safe_int(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return 0
    return value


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


def _empty_bucket() -> Dict[str, Any]:
    return {
        "total_tokens": 0,
        "input_tokens": 0,
        "output_tokens": 0,
        "cache_read_tokens": 0,
        "cache_write_tokens": 0,
        "reasoning_tokens": 0,
        "requests": 0,
        "unpriced_tokens": 0,
        "priced_parts": {},
    }


def _reasoning_tokens(record: Dict[str, Any]) -> int:
    """Extract reasoning/thoughts tokens from direct key, billing.parts[4], or billing.raw."""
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


def _add_record(
    bucket: Dict[str, Any],
    record: Dict[str, Any],
    model: str,
    parts: Optional[Sequence[int]],
    rates: Optional[Sequence[Optional[Decimal]]] = None,
) -> None:
    total = _safe_int(record.get("total"))
    bucket["total_tokens"] += total
    bucket["input_tokens"] += _safe_int(record.get("input"))
    bucket["output_tokens"] += _safe_int(record.get("output"))
    bucket["cache_read_tokens"] += _safe_int(record.get("cache_read"))
    bucket["cache_write_tokens"] += _safe_int(record.get("cache_write"))
    bucket["reasoning_tokens"] += _reasoning_tokens(record)
    bucket["requests"] += 1
    if parts is None:
        bucket["unpriced_tokens"] += total
    elif rates is not None:
        key: Any = (model, tuple(rates))
        acc = bucket["priced_parts"].get(key)
        if acc is None:
            bucket["priced_parts"][key] = list(parts)
        else:
            for idx, val in enumerate(parts):
                acc[idx] += val
    else:
        bucket["unpriced_tokens"] += total


def _bucket_cost(bucket: Dict[str, Any], rates_table: Optional[Dict[str, Any]] = None) -> Decimal:
    from collections.abc import Mapping
    from . import outcomes

    total = Decimal(0)
    for key, part_sums in bucket["priced_parts"].items():
        if isinstance(key, tuple) and len(key) == 2:
            _model, rates = key
        elif not isinstance(rates_table, Mapping):
            rates = None
        elif isinstance(key, dict):
            rates = outcomes._record_rates(key, rates_table)
        else:
            rates = outcomes._record_rates({"model": key}, rates_table)
        if not rates:
            continue
        amount = sum(
            (Decimal(part) * rate for part, rate in zip(part_sums, rates)
             if rate is not None and part),
            Decimal(0),
        ) / _MILLION
        total += amount
    return total


def _cache_hit_rate(bucket: Dict[str, Any]) -> Optional[float]:
    denom = (
        bucket["input_tokens"]
        + bucket["cache_read_tokens"]
        + bucket["cache_write_tokens"]
    )
    if denom <= 0:
        return None
    return round(bucket["cache_read_tokens"] / denom, 6)


def _metric_delta(current: Any, previous: Any, *, precision: Optional[int] = None) -> Dict[str, Any]:
    if current is None or previous is None:
        return {
            "current": current,
            "previous": previous,
            "delta": None,
            "delta_pct": None,
        }
    delta = current - previous
    if precision is not None:
        delta = round(delta, precision)
    if previous > 0:
        delta_pct: Optional[float] = round((current - previous) / previous * 100.0, 1)
    else:
        delta_pct = None
    return {
        "current": current,
        "previous": previous,
        "delta": delta,
        "delta_pct": delta_pct,
    }


def _cost_float(amount: Decimal) -> float:
    return round(float(amount), 6)


def build_diff(
    records: Sequence[Dict[str, Any]],
    *,
    period: str = "week",
    sources: Optional[Sequence[str]] = None,
    anonymize: bool = False,
    today: Optional[date] = None,
    tz_name: Optional[str] = None,
    demo: bool = False,
) -> Dict[str, Any]:
    """Build the structured period-over-period comparison payload."""
    from . import outcomes, sources as source_registry

    tz_obj, tz_label = _resolve_tz(tz_name)
    windows = resolve_windows(period, today=today, tz=tz_obj)
    cur_since = windows["current"]["since"]
    cur_until = windows["current"]["until"]
    prev_since = windows["previous"]["since"]
    prev_until = windows["previous"]["until"]

    # ±1 day string guard avoids parsing ISO dates for records without a timestamp.
    min_guard = (date.fromisoformat(prev_since) - timedelta(days=1)).isoformat()
    max_guard = (date.fromisoformat(cur_until) + timedelta(days=1)).isoformat()

    allowed_sources = set(sources) if sources else None
    rates_table = (
        outcomes._builtin_reference_rates()
        if demo
        else outcomes._reference_rates()
    )

    cur_total = _empty_bucket()
    prev_total = _empty_bucket()
    source_buckets: Dict[str, Tuple[Dict[str, Any], Dict[str, Any]]] = {}
    model_buckets: Dict[str, Tuple[Dict[str, Any], Dict[str, Any]]] = {}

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
                if raw_date < min_guard or raw_date > max_guard:
                    continue

        rec_day = _local_day(record, tz=tz_obj)
        if not rec_day:
            continue
        if cur_since <= rec_day <= cur_until:
            slot = 0
        elif prev_since <= rec_day <= prev_until:
            slot = 1
        else:
            continue

        model = str(record.get("model") or "unknown")
        parts, resolved_rates = outcomes._model_rates(record, rates_table)

        _add_record(cur_total if slot == 0 else prev_total, record, model, parts, resolved_rates)

        s_pair = source_buckets.get(source)
        if s_pair is None:
            s_pair = source_buckets[source] = (_empty_bucket(), _empty_bucket())
        _add_record(s_pair[slot], record, model, parts, resolved_rates)

        m_pair = model_buckets.get(model)
        if m_pair is None:
            m_pair = model_buckets[model] = (_empty_bucket(), _empty_bucket())
        _add_record(m_pair[slot], record, model, parts, resolved_rates)

    cur_cost = _bucket_cost(cur_total, rates_table)
    prev_cost = _bucket_cost(prev_total, rates_table)
    cur_hit = _cache_hit_rate(cur_total)
    prev_hit = _cache_hit_rate(prev_total)

    metrics = {
        "total_tokens": _metric_delta(cur_total["total_tokens"], prev_total["total_tokens"]),
        "input_tokens": _metric_delta(cur_total["input_tokens"], prev_total["input_tokens"]),
        "output_tokens": _metric_delta(cur_total["output_tokens"], prev_total["output_tokens"]),
        "cache_read_tokens": _metric_delta(cur_total["cache_read_tokens"], prev_total["cache_read_tokens"]),
        "cache_write_tokens": _metric_delta(cur_total["cache_write_tokens"], prev_total["cache_write_tokens"]),
        "reasoning_tokens": _metric_delta(cur_total["reasoning_tokens"], prev_total["reasoning_tokens"]),
        "requests": _metric_delta(cur_total["requests"], prev_total["requests"]),
        "cost_usd": _metric_delta(_cost_float(cur_cost), _cost_float(prev_cost), precision=6),
        "unpriced_tokens": _metric_delta(cur_total["unpriced_tokens"], prev_total["unpriced_tokens"]),
        "cache_hit_rate": _metric_delta(cur_hit, prev_hit, precision=6),
    }

    source_rows: List[Dict[str, Any]] = []
    for source, (cb, pb) in source_buckets.items():
        cc = _cost_float(_bucket_cost(cb, rates_table))
        pc = _cost_float(_bucket_cost(pb, rates_table))
        tok_d = _metric_delta(cb["total_tokens"], pb["total_tokens"])
        cost_d = _metric_delta(cc, pc, precision=6)
        entry = source_registry.BY_NAME.get(source)
        label = entry.label if entry is not None else source
        source_rows.append({
            "source": source,
            "label": label,
            "current_tokens": cb["total_tokens"],
            "previous_tokens": pb["total_tokens"],
            "delta_tokens": tok_d["delta"],
            "delta_tokens_pct": tok_d["delta_pct"],
            "current_cost_usd": cc,
            "previous_cost_usd": pc,
            "delta_cost_usd": cost_d["delta"],
            "delta_cost_pct": cost_d["delta_pct"],
            "current_unpriced_tokens": cb["unpriced_tokens"],
            "previous_unpriced_tokens": pb["unpriced_tokens"],
            "current_requests": cb["requests"],
            "previous_requests": pb["requests"],
            "current_cache_hit_rate": _cache_hit_rate(cb),
            "previous_cache_hit_rate": _cache_hit_rate(pb),
        })
    source_rows.sort(
        key=lambda r: (-abs(r["delta_tokens"]), -abs(r["delta_cost_usd"]), r["source"])
    )

    model_rows: List[Dict[str, Any]] = []
    for model, (cb, pb) in model_buckets.items():
        cc = _cost_float(_bucket_cost(cb, rates_table))
        pc = _cost_float(_bucket_cost(pb, rates_table))
        tok_d = _metric_delta(cb["total_tokens"], pb["total_tokens"])
        cost_d = _metric_delta(cc, pc, precision=6)
        model_rows.append({
            "model": model,
            "label": config.pretty_model(model),
            "current_tokens": cb["total_tokens"],
            "previous_tokens": pb["total_tokens"],
            "delta_tokens": tok_d["delta"],
            "delta_tokens_pct": tok_d["delta_pct"],
            "current_cost_usd": cc,
            "previous_cost_usd": pc,
            "delta_cost_usd": cost_d["delta"],
            "delta_cost_pct": cost_d["delta_pct"],
            "current_unpriced_tokens": cb["unpriced_tokens"],
            "previous_unpriced_tokens": pb["unpriced_tokens"],
            "current_requests": cb["requests"],
            "previous_requests": pb["requests"],
            "current_cache_hit_rate": _cache_hit_rate(cb),
            "previous_cache_hit_rate": _cache_hit_rate(pb),
        })
    model_rows.sort(
        key=lambda r: (-abs(r["delta_cost_usd"]), -abs(r["delta_tokens"]), r["model"])
    )

    return {
        "schema": DIFF_SCHEMA,
        "period": period,
        "days": windows["days"],
        "timezone": tz_label,
        "anonymized": bool(anonymize),
        "sources_filter": sorted(allowed_sources) if allowed_sources is not None else [],
        "windows": {
            "current": windows["current"],
            "previous": windows["previous"],
        },
        "metrics": metrics,
        "sources": source_rows,
        "models": model_rows,
    }


def _fmt_int(value: int) -> str:
    return f"{int(value):,}"


def _fmt_signed_int(value: int) -> str:
    if value > 0:
        return f"+{value:,}"
    return f"{value:,}"


def _fmt_usd(value: float) -> str:
    return f"${value:,.2f}"


def _fmt_signed_usd(value: float) -> str:
    if value > 0:
        return f"+${value:,.2f}"
    if value < 0:
        return f"-${abs(value):,.2f}"
    return "$0.00"


def _fmt_pct_rate(value: Optional[float], dash: str) -> str:
    if value is None:
        return dash
    return f"{value * 100:.1f}%"


def _fmt_pct_delta(cur: Any, prev: Any, delta_pct: Optional[float], lang: str) -> str:
    if cur is None:
        return _t(lang, "dash")
    if prev is None or prev == 0:
        if cur > 0:
            return _t(lang, "new")
        return _t(lang, "dash")
    if delta_pct is None:
        return _t(lang, "dash")
    sign = "+" if delta_pct > 0 else ""
    return f"{sign}{delta_pct:.1f}%"


def _fmt_rate_delta(cur: Optional[float], prev: Optional[float], dash: str) -> str:
    if cur is None or prev is None:
        return dash
    pts = (cur - prev) * 100.0
    sign = "+" if pts > 0 else ""
    return f"{sign}{pts:.1f}pp"


def format_terminal(report: Dict[str, Any], lang: str = "en") -> str:
    """Render a crisp, aligned terminal comparison table."""
    lang = "zh" if lang == "zh" else "en"
    dash = _t(lang, "dash")
    period_label = _PERIOD_LABELS[lang].get(report["period"], report["period"])
    cur_w = report["windows"]["current"]
    prev_w = report["windows"]["previous"]

    lines = [
        _t(lang, "title", period=period_label),
        _t(lang, "window_line", cur_since=cur_w["since"], cur_until=cur_w["until"], days=report["days"]),
        _t(lang, "prev_line", prev_since=prev_w["since"], prev_until=prev_w["until"], days=report["days"]),
    ]
    if report.get("sources_filter"):
        lines.append(_t(lang, "source_line", sources=", ".join(report["sources_filter"])))

    m = report["metrics"]
    if m["requests"]["current"] == 0 and m["requests"]["previous"] == 0:
        lines.extend(["", _t(lang, "empty")])
        return "\n".join(lines)

    lines.extend(["", _t(lang, "section_summary")])
    summary_rows: List[Tuple[str, str, str, str, str]] = [
        (
            _t(lang, "m_cost"),
            _fmt_usd(m["cost_usd"]["current"]),
            _fmt_usd(m["cost_usd"]["previous"]),
            _fmt_signed_usd(m["cost_usd"]["delta"]),
            _fmt_pct_delta(m["cost_usd"]["current"], m["cost_usd"]["previous"], m["cost_usd"]["delta_pct"], lang),
        ),
        (
            _t(lang, "m_total_tokens"),
            _fmt_int(m["total_tokens"]["current"]),
            _fmt_int(m["total_tokens"]["previous"]),
            _fmt_signed_int(m["total_tokens"]["delta"]),
            _fmt_pct_delta(m["total_tokens"]["current"], m["total_tokens"]["previous"], m["total_tokens"]["delta_pct"], lang),
        ),
        (
            _t(lang, "m_input_tokens"),
            _fmt_int(m["input_tokens"]["current"]),
            _fmt_int(m["input_tokens"]["previous"]),
            _fmt_signed_int(m["input_tokens"]["delta"]),
            _fmt_pct_delta(m["input_tokens"]["current"], m["input_tokens"]["previous"], m["input_tokens"]["delta_pct"], lang),
        ),
        (
            _t(lang, "m_output_tokens"),
            _fmt_int(m["output_tokens"]["current"]),
            _fmt_int(m["output_tokens"]["previous"]),
            _fmt_signed_int(m["output_tokens"]["delta"]),
            _fmt_pct_delta(m["output_tokens"]["current"], m["output_tokens"]["previous"], m["output_tokens"]["delta_pct"], lang),
        ),
        (
            _t(lang, "m_cache_read_tokens"),
            _fmt_int(m["cache_read_tokens"]["current"]),
            _fmt_int(m["cache_read_tokens"]["previous"]),
            _fmt_signed_int(m["cache_read_tokens"]["delta"]),
            _fmt_pct_delta(m["cache_read_tokens"]["current"], m["cache_read_tokens"]["previous"], m["cache_read_tokens"]["delta_pct"], lang),
        ),
        (
            _t(lang, "m_cache_write_tokens"),
            _fmt_int(m["cache_write_tokens"]["current"]),
            _fmt_int(m["cache_write_tokens"]["previous"]),
            _fmt_signed_int(m["cache_write_tokens"]["delta"]),
            _fmt_pct_delta(m["cache_write_tokens"]["current"], m["cache_write_tokens"]["previous"], m["cache_write_tokens"]["delta_pct"], lang),
        ),
        (
            _t(lang, "m_reasoning_tokens"),
            _fmt_int(m["reasoning_tokens"]["current"]),
            _fmt_int(m["reasoning_tokens"]["previous"]),
            _fmt_signed_int(m["reasoning_tokens"]["delta"]),
            _fmt_pct_delta(m["reasoning_tokens"]["current"], m["reasoning_tokens"]["previous"], m["reasoning_tokens"]["delta_pct"], lang),
        ),
        (
            _t(lang, "m_requests"),
            _fmt_int(m["requests"]["current"]),
            _fmt_int(m["requests"]["previous"]),
            _fmt_signed_int(m["requests"]["delta"]),
            _fmt_pct_delta(m["requests"]["current"], m["requests"]["previous"], m["requests"]["delta_pct"], lang),
        ),
        (
            _t(lang, "m_unpriced_tokens"),
            _fmt_int(m["unpriced_tokens"]["current"]),
            _fmt_int(m["unpriced_tokens"]["previous"]),
            _fmt_signed_int(m["unpriced_tokens"]["delta"]),
            _fmt_pct_delta(m["unpriced_tokens"]["current"], m["unpriced_tokens"]["previous"], m["unpriced_tokens"]["delta_pct"], lang),
        ),
        (
            _t(lang, "m_cache_hit_rate"),
            _fmt_pct_rate(m["cache_hit_rate"]["current"], dash),
            _fmt_pct_rate(m["cache_hit_rate"]["previous"], dash),
            _fmt_rate_delta(m["cache_hit_rate"]["current"], m["cache_hit_rate"]["previous"], dash),
            _fmt_pct_delta(m["cache_hit_rate"]["current"], m["cache_hit_rate"]["previous"], m["cache_hit_rate"]["delta_pct"], lang),
        ),
    ]
    lines.append(
        f"  {_t(lang, 'col_metric'):<22} {_t(lang, 'col_current'):>14} "
        f"{_t(lang, 'col_previous'):>14} {_t(lang, 'col_delta'):>14} {_t(lang, 'col_change'):>10}"
    )
    for label, cur_s, prev_s, d_s, pct_s in summary_rows:
        lines.append(f"  {label:<22} {cur_s:>14} {prev_s:>14} {d_s:>14} {pct_s:>10}")

    if report["sources"]:
        lines.extend(["", _t(lang, "section_sources")])
        lines.append(
            f"  {_t(lang, 'col_tool'):<14} {_t(lang, 'col_cost_cur'):>10} {_t(lang, 'col_cost_prev'):>10} "
            f"{_t(lang, 'col_change'):>9} {_t(lang, 'col_tokens_cur'):>14} {_t(lang, 'col_delta'):>14} {_t(lang, 'col_cache'):>9}"
        )
        for row in report["sources"]:
            pct_s = _fmt_pct_delta(
                row["current_cost_usd"], row["previous_cost_usd"], row["delta_cost_pct"], lang
            )
            lines.append(
                f"  {row['label']:<14} {_fmt_usd(row['current_cost_usd']):>10} "
                f"{_fmt_usd(row['previous_cost_usd']):>10} {pct_s:>9} "
                f"{_fmt_int(row['current_tokens']):>14} {_fmt_signed_int(row['delta_tokens']):>14} "
                f"{_fmt_pct_rate(row['current_cache_hit_rate'], dash):>9}"
            )

    shown_models = report["models"][:DISPLAY_MODEL_LIMIT]
    if shown_models:
        lines.extend(["", _t(lang, "section_models")])
        lines.append(
            f"  {_t(lang, 'col_model'):<28} {_t(lang, 'col_cost_cur'):>10} {_t(lang, 'col_cost_prev'):>10} "
            f"{_t(lang, 'col_delta'):>10} {_t(lang, 'col_change'):>9} {_t(lang, 'col_tokens_cur'):>14}"
        )
        for row in shown_models:
            pct_s = _fmt_pct_delta(
                row["current_cost_usd"], row["previous_cost_usd"], row["delta_cost_pct"], lang
            )
            lines.append(
                f"  {row['label'][:28]:<28} {_fmt_usd(row['current_cost_usd']):>10} "
                f"{_fmt_usd(row['previous_cost_usd']):>10} {_fmt_signed_usd(row['delta_cost_usd']):>10} "
                f"{pct_s:>9} {_fmt_int(row['current_tokens']):>14}"
            )

    lines.extend(["", _t(lang, "footnote")])
    return "\n".join(lines)


def _md_cell(value: Any) -> str:
    return str(value).replace("\r", " ").replace("\n", " ").replace("|", "\\|").replace("`", "\\`")


def format_markdown(report: Dict[str, Any], lang: str = "en") -> str:
    """Render GitHub-flavored Markdown comparison tables."""
    lang = "zh" if lang == "zh" else "en"
    dash = _t(lang, "dash")
    period_label = _PERIOD_LABELS[lang].get(report["period"], report["period"])
    cur_w = report["windows"]["current"]
    prev_w = report["windows"]["previous"]

    lines = [
        f"## {_t(lang, 'title', period=period_label)}",
        "",
        f"- {_t(lang, 'window_line', cur_since=cur_w['since'], cur_until=cur_w['until'], days=report['days'])}",
        f"- {_t(lang, 'prev_line', prev_since=prev_w['since'], prev_until=prev_w['until'], days=report['days'])}",
    ]
    if report.get("sources_filter"):
        lines.append(f"- {_t(lang, 'source_line', sources=', '.join(report['sources_filter']))}")
    lines.append("")

    m = report["metrics"]
    if m["requests"]["current"] == 0 and m["requests"]["previous"] == 0:
        lines.append(_t(lang, "empty"))
        return "\n".join(lines)

    lines.extend([
        f"### {_t(lang, 'section_summary')}",
        "",
        f"| {_t(lang, 'col_metric')} | {_t(lang, 'col_current')} | {_t(lang, 'col_previous')} | {_t(lang, 'col_delta')} | {_t(lang, 'col_change')} |",
        "|---|---:|---:|---:|---:|",
        f"| {_t(lang, 'm_cost')} | {_fmt_usd(m['cost_usd']['current'])} | {_fmt_usd(m['cost_usd']['previous'])} | {_fmt_signed_usd(m['cost_usd']['delta'])} | {_fmt_pct_delta(m['cost_usd']['current'], m['cost_usd']['previous'], m['cost_usd']['delta_pct'], lang)} |",
        f"| {_t(lang, 'm_total_tokens')} | {_fmt_int(m['total_tokens']['current'])} | {_fmt_int(m['total_tokens']['previous'])} | {_fmt_signed_int(m['total_tokens']['delta'])} | {_fmt_pct_delta(m['total_tokens']['current'], m['total_tokens']['previous'], m['total_tokens']['delta_pct'], lang)} |",
        f"| {_t(lang, 'm_input_tokens')} | {_fmt_int(m['input_tokens']['current'])} | {_fmt_int(m['input_tokens']['previous'])} | {_fmt_signed_int(m['input_tokens']['delta'])} | {_fmt_pct_delta(m['input_tokens']['current'], m['input_tokens']['previous'], m['input_tokens']['delta_pct'], lang)} |",
        f"| {_t(lang, 'm_output_tokens')} | {_fmt_int(m['output_tokens']['current'])} | {_fmt_int(m['output_tokens']['previous'])} | {_fmt_signed_int(m['output_tokens']['delta'])} | {_fmt_pct_delta(m['output_tokens']['current'], m['output_tokens']['previous'], m['output_tokens']['delta_pct'], lang)} |",
        f"| {_t(lang, 'm_cache_read_tokens')} | {_fmt_int(m['cache_read_tokens']['current'])} | {_fmt_int(m['cache_read_tokens']['previous'])} | {_fmt_signed_int(m['cache_read_tokens']['delta'])} | {_fmt_pct_delta(m['cache_read_tokens']['current'], m['cache_read_tokens']['previous'], m['cache_read_tokens']['delta_pct'], lang)} |",
        f"| {_t(lang, 'm_cache_write_tokens')} | {_fmt_int(m['cache_write_tokens']['current'])} | {_fmt_int(m['cache_write_tokens']['previous'])} | {_fmt_signed_int(m['cache_write_tokens']['delta'])} | {_fmt_pct_delta(m['cache_write_tokens']['current'], m['cache_write_tokens']['previous'], m['cache_write_tokens']['delta_pct'], lang)} |",
        f"| {_t(lang, 'm_reasoning_tokens')} | {_fmt_int(m['reasoning_tokens']['current'])} | {_fmt_int(m['reasoning_tokens']['previous'])} | {_fmt_signed_int(m['reasoning_tokens']['delta'])} | {_fmt_pct_delta(m['reasoning_tokens']['current'], m['reasoning_tokens']['previous'], m['reasoning_tokens']['delta_pct'], lang)} |",
        f"| {_t(lang, 'm_requests')} | {_fmt_int(m['requests']['current'])} | {_fmt_int(m['requests']['previous'])} | {_fmt_signed_int(m['requests']['delta'])} | {_fmt_pct_delta(m['requests']['current'], m['requests']['previous'], m['requests']['delta_pct'], lang)} |",
        f"| {_t(lang, 'm_unpriced_tokens')} | {_fmt_int(m['unpriced_tokens']['current'])} | {_fmt_int(m['unpriced_tokens']['previous'])} | {_fmt_signed_int(m['unpriced_tokens']['delta'])} | {_fmt_pct_delta(m['unpriced_tokens']['current'], m['unpriced_tokens']['previous'], m['unpriced_tokens']['delta_pct'], lang)} |",
        f"| {_t(lang, 'm_cache_hit_rate')} | {_fmt_pct_rate(m['cache_hit_rate']['current'], dash)} | {_fmt_pct_rate(m['cache_hit_rate']['previous'], dash)} | {_fmt_rate_delta(m['cache_hit_rate']['current'], m['cache_hit_rate']['previous'], dash)} | {_fmt_pct_delta(m['cache_hit_rate']['current'], m['cache_hit_rate']['previous'], m['cache_hit_rate']['delta_pct'], lang)} |",
        "",
    ])

    if report["sources"]:
        lines.extend([
            f"### {_t(lang, 'section_sources')}",
            "",
            f"| {_t(lang, 'col_tool')} | {_t(lang, 'col_cost_cur')} | {_t(lang, 'col_cost_prev')} | {_t(lang, 'col_change')} | {_t(lang, 'col_tokens_cur')} | {_t(lang, 'col_tokens_prev')} | {_t(lang, 'col_cache')} |",
            "|---|---:|---:|---:|---:|---:|---:|",
        ])
        for row in report["sources"]:
            pct_s = _fmt_pct_delta(
                row["current_cost_usd"], row["previous_cost_usd"], row["delta_cost_pct"], lang
            )
            lines.append(
                f"| {_md_cell(row['label'])} | {_fmt_usd(row['current_cost_usd'])} | {_fmt_usd(row['previous_cost_usd'])} | "
                f"{pct_s} | {_fmt_int(row['current_tokens'])} | {_fmt_int(row['previous_tokens'])} | "
                f"{_fmt_pct_rate(row['current_cache_hit_rate'], dash)} |"
            )
        lines.append("")

    shown_models = report["models"][:DISPLAY_MODEL_LIMIT]
    if shown_models:
        lines.extend([
            f"### {_t(lang, 'section_models')}",
            "",
            f"| {_t(lang, 'col_model')} | {_t(lang, 'col_cost_cur')} | {_t(lang, 'col_cost_prev')} | {_t(lang, 'col_delta')} | {_t(lang, 'col_change')} | {_t(lang, 'col_tokens_cur')} |",
            "|---|---:|---:|---:|---:|---:|",
        ])
        for row in shown_models:
            pct_s = _fmt_pct_delta(
                row["current_cost_usd"], row["previous_cost_usd"], row["delta_cost_pct"], lang
            )
            lines.append(
                f"| `{_md_cell(row['label'])}` | {_fmt_usd(row['current_cost_usd'])} | {_fmt_usd(row['previous_cost_usd'])} | "
                f"{_fmt_signed_usd(row['delta_cost_usd'])} | {pct_s} | {_fmt_int(row['current_tokens'])} |"
            )
        lines.append("")

    lines.append(f"> {_t(lang, 'footnote')}")
    return "\n".join(lines)


def _build_help_parser(lang: str) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="tokens diff",
        description=_t(lang, "help_desc"),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=_t(lang, "help_examples"),
    )
    parser.add_argument("--period", choices=VALID_PERIODS, default="week", help=_t(lang, "help_period"))
    parser.add_argument("--source", action="append", help=_t(lang, "help_source"))
    parser.add_argument("--json", action="store_true", help=_t(lang, "help_json"))
    parser.add_argument("--markdown", action="store_true", help=_t(lang, "help_markdown"))
    parser.add_argument("--anonymize", action="store_true", help=_t(lang, "help_anonymize"))
    parser.add_argument("--lang", choices=lang_module.SUPPORTED, help=_t(lang, "help_lang"))
    parser.add_argument("--timezone", metavar="ZONE", help=_t(lang, "help_timezone"))
    parser.add_argument("--no-cache", action="store_true", help=_t(lang, "help_no_cache"))
    return parser


def _parse_argv(raw_argv: Sequence[str], valid_sources: Sequence[str]) -> Tuple[Optional[Dict[str, Any]], int]:
    lang = _error_lang(_lang_hint(raw_argv))
    args_list = list(raw_argv)
    # Strip the leading 'diff' command token cleanly.
    tokens: List[str] = []
    removed_cmd = False
    i = 0
    while i < len(args_list):
        tok = args_list[i]
        if tok in ("-h", "--help"):
            _build_help_parser(lang).print_help()
            return None, 0
        if not removed_cmd and tok == "diff":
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
        "period": "week",
        "sources": [],
        "json": False,
        "markdown": False,
        "anonymize": False,
        "lang": None,
        "timezone": None,
        "no_cache": False,
    }
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok == "--json":
            opts["json"] = True
            i += 1
            continue
        if tok == "--markdown":
            opts["markdown"] = True
            i += 1
            continue
        if tok == "--anonymize":
            opts["anonymize"] = True
            i += 1
            continue
        if tok == "--no-cache":
            opts["no_cache"] = True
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

        if flag == "--period":
            if value not in VALID_PERIODS:
                return None, _fail(lang, "err_invalid_period", value=repr(value))
            opts["period"] = value
        elif flag == "--source":
            if value != "auto" and value not in valid_sources:
                choices = ", ".join(sorted(valid_sources) + ["auto"])
                return None, _fail(lang, "err_invalid_source", value=repr(value), choices=choices)
            opts["sources"].append(value)
        elif flag == "--lang":
            if value not in lang_module.SUPPORTED:
                return None, _fail(lang, "err_invalid_lang", value=repr(value))
            opts["lang"] = value
            lang = value
        elif flag == "--timezone":
            opts["timezone"] = value

    if opts["json"] and opts["markdown"]:
        return None, _fail(lang, "err_conflict_format")

    opts["lang"] = opts["lang"] or lang
    return opts, 0


def run_cli(
    raw_argv: Sequence[str],
    *,
    records_loader: Optional[Callable[..., List[Dict[str, Any]]]] = None,
    today: Optional[date] = None,
) -> int:
    """Entry point for ``tokens diff``."""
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

    report = build_diff(
        records,
        period=opts["period"],
        sources=selected_sources if opts["sources"] else None,
        anonymize=opts["anonymize"],
        today=today,
        tz_name=opts["timezone"],
    )

    if opts["json"]:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    elif opts["markdown"]:
        print(format_markdown(report, lang=opts["lang"]))
    else:
        print(format_terminal(report, lang=opts["lang"]))
    return 0
