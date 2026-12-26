"""终端表格输出。纯 ANSI，不依赖 rich。

趋势表按「模型」拆列，而非按来源。
文案随 lang 参数切换（en/zh），默认沿用中文。
"""
from __future__ import annotations

import math
import os
import re
import sys
import unicodedata
from datetime import date, timedelta

from . import config


def __getattr__(name):
    if name == "aggregate":
        from . import aggregate as _mod
    else:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    globals()[name] = _mod
    return _mod

BOLD = "\033[1m"
DIM = "\033[2m"
CYAN = "\033[36m"
YELLOW = "\033[33m"
GREEN = "\033[32m"
RESET = "\033[0m"

SPARK_CHARS = "▁▂▃▄▅▆▇█"
SPARK_MISSING = "·"
SPARK_ASCII_CHARS = "_,-:=+*#"
SPARK_ASCII_MISSING = "."
SPARK_MAX_PERIODS = 14
SPARK_MIN_PERIODS = 3
SHARE_BAR_WIDTH = 8
_INSIGHT_MODEL_MAX_LEN = 40
_UNICODE_GLYPHS = "■█░▁▂▃▄▅▆▇◀↑↓→★·─"
_ANSI_ESCAPE_RE = re.compile(
    r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)"
)

TEXT = {
    "zh": {
        "period": {"day": "日期", "week": "周(始)", "month": "月份"},
        "period_fallback": "期",
        "empty": "范围内无数据",
        "total": "总 token",
        "focus_sep": "：",
        "calls": "{c} 次调用",
        "by_model": "按模型：",
        "by_source": "按来源：",
        "cache_read": "缓存读取：{v}（占总 token {pct:.1f}%）",
        "history": "历史趋势（{label}）",
        "trend": "趋势",
        "now": "◀ 现在",
        "now_ascii": "< 现在",
        "spark_label": {
            "day": "最近 {n} 天",
            "all": "最近 {n} 天",
            "week": "最近 {n} 周",
            "month": "最近 {n} 个月",
        },
        "spark_label_fallback": "最近 {n} 期",
        "peak": "峰值 {v}",
        "vs_prev": {
            "day": "较昨日",
            "all": "较昨日",
            "week": "较上周",
            "month": "较上月",
        },
        "vs_prev_fallback": "较上期",
        "vs_prior": "较上期：{arrow} {delta}",
        "avg_label": {
            "day": "日均：{v} tok",
            "all": "日均：{v} tok",
            "week": "周均：{v} tok",
            "month": "月均：{v} tok",
        },
        "avg_label_fallback": "期均：{v} tok",
        "top_model_share": "主力模型：{model}（{pct:.1f}%）",
        "insight_sep": " · ",
        "model_col": "模型",
        "source_col": "来源",
        "share_col": "占比",
        "note_col": "标记",
        "units": (("亿", 1_0000_0000), ("万", 1_0000)),
    },
    "en": {
        "period": {"day": "Date", "week": "Week (start)", "month": "Month"},
        "period_fallback": "Period",
        "empty": "No data in range",
        "total": "Total tokens",
        "focus_sep": ": ",
        "calls": "{c} calls",
        "by_model": "By model:",
        "by_source": "By source:",
        "cache_read": "Cache read: {v} ({pct:.1f}% of total)",
        "history": "Trend history ({label})",
        "trend": "Trend",
        "now": "◀ now",
        "now_ascii": "< now",
        "spark_label": {
            "day": "Last {n} days",
            "all": "Last {n} days",
            "week": "Last {n} weeks",
            "month": "Last {n} months",
        },
        "spark_label_fallback": "Last {n} periods",
        "peak": "Peak {v}",
        "vs_prev": {
            "day": "vs yesterday",
            "all": "vs yesterday",
            "week": "vs last week",
            "month": "vs last month",
        },
        "vs_prev_fallback": "vs prev",
        "vs_prior": "vs prior: {arrow} {delta}",
        "avg_label": {
            "day": "Avg/day: {v} tok",
            "all": "Avg/day: {v} tok",
            "week": "Avg/week: {v} tok",
            "month": "Avg/month: {v} tok",
        },
        "avg_label_fallback": "Avg/period: {v} tok",
        "top_model_share": "Top model: {model} ({pct:.1f}%)",
        "insight_sep": " - ",
        "model_col": "Model",
        "source_col": "Source",
        "share_col": "Share",
        "note_col": "Note",
        "units": (("B", 1_000_000_000), ("M", 1_000_000), ("K", 1_000)),
    },
}


def _stream_supports_unicode(stream=None) -> bool:
    """Return False when the target stream encoding cannot represent report glyphs."""
    target = sys.stdout if stream is None else stream
    encoding = getattr(target, "encoding", None)
    if not encoding:
        return True
    try:
        _UNICODE_GLYPHS.encode(encoding, errors="strict")
    except (LookupError, UnicodeEncodeError):
        return False
    return True


def _safe_print(text: str = "", stream=None) -> None:
    """Write a line without raising UnicodeEncodeError on narrow console encodings."""
    out = sys.stdout if stream is None else stream
    try:
        out.write(f"{text}\n")
    except UnicodeEncodeError:
        encoding = getattr(out, "encoding", None) or "ascii"
        safe = text.encode(encoding, errors="replace").decode(encoding, errors="replace")
        out.write(f"{safe}\n")


def _display_width(text: str) -> int:
    width = 0
    for ch in str(text):
        if unicodedata.combining(ch):
            continue
        width += 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
    return width


def _pad_right(text: str, width: int) -> str:
    s = str(text)
    return s + " " * max(0, width - _display_width(s))


def _pad_left(text: str, width: int) -> str:
    s = str(text)
    return " " * max(0, width - _display_width(s)) + s


def _use_color(stream=None):
    if os.environ.get("NO_COLOR"):
        return False
    if os.environ.get("TERM") == "dumb":
        return False
    if not (BOLD or DIM or CYAN or YELLOW or GREEN or RESET):
        return False
    out = sys.stdout if stream is None else stream
    return bool(getattr(out, "isatty", lambda: False)())


def _is_missing(value):
    if value is None or isinstance(value, bool) or not isinstance(value, (int, float)):
        return True
    if isinstance(value, float) and not math.isfinite(value):
        return True
    return value < 0


def sparkline(values, unicode_ok=True):
    """把数值序列映射成 8 级方块迷你走势图；负数和 None 显示为 ·，全 0 返回全 ▁。"""
    items = list(values)
    if not items:
        return ""
    chars = SPARK_CHARS if unicode_ok else SPARK_ASCII_CHARS
    missing = SPARK_MISSING if unicode_ok else SPARK_ASCII_MISSING
    valid = [v for v in items if not _is_missing(v)]
    if not valid:
        return missing * len(items)
    vmax = max(valid)
    if vmax == 0:
        return "".join(missing if _is_missing(v) else chars[0] for v in items)
    levels = len(chars) - 1
    out = []
    for v in items:
        if _is_missing(v):
            out.append(missing)
        else:
            idx = min(levels, int(v / vmax * levels + 0.5))
            out.append(chars[idx])
    return "".join(out)


def fmt(n):
    return f"{n:,}"


def fmt_period(period, mode, rows):
    """期间标签美化：月期去 '-01'；日/周单年压成 MM-DD（与 dashboard/html 一致）。"""
    p = str(period).split("-")
    if mode == "month":
        return p[0] + "-" + (p[1] if len(p) > 1 else "")
    if mode in ("day", "week"):
        years = {(pp or "")[:4] for pp, _ in rows}
        if len(years) > 1:
            return period
        return (p[1] if len(p) > 1 else "") + "-" + (p[2] if len(p) > 2 else "")
    return period


def _human(n, units):
    for unit, div in units:
        if n >= div:
            return f"{n / div:.1f}{unit}"
    return str(n)


def _bar(ratio, width=24, unicode_ok=True):
    """Render a bounded horizontal bar in Unicode blocks or ASCII fallback."""
    if width <= 0:
        return ""
    if ratio is None or isinstance(ratio, bool):
        clamped = 0.0
    else:
        try:
            value = float(ratio)
        except (TypeError, ValueError):
            value = 0.0
        clamped = 0.0 if not math.isfinite(value) else max(0.0, min(1.0, value))
    filled = int(round(clamped * width))
    if clamped > 0.0 and filled == 0:
        filled = 1
    full_ch = "█" if unicode_ok else "#"
    empty_ch = "░" if unicode_ok else "-"
    return full_ch * filled + empty_ch * (width - filled)


def _extract_cache_read_share(summary):
    """Return (cache_read, share_pct) when valid 0 < cache_read <= total."""
    if not isinstance(summary, dict):
        return None
    cache_read = summary.get("cache_read")
    total = summary.get("total")
    if _is_missing(cache_read) or _is_missing(total):
        return None
    if cache_read <= 0 or total <= 0 or cache_read > total:
        return None
    return cache_read, (cache_read / total) * 100.0


def _top_model_columns(rows, limit=3):
    """从所有期里挑总 token 最高的 N 个模型。"""
    if limit is None or isinstance(limit, bool) or limit <= 0:
        return []
    totals = {}
    for _, s in rows:
        if not isinstance(s, dict):
            continue
        for entry in s.get("by_model") or ():
            if not isinstance(entry, (tuple, list)) or len(entry) < 2:
                continue
            m, v = entry[0], entry[1]
            if _is_missing(v):
                continue
            totals[m] = totals.get(m, 0) + v
    return [
        model
        for model, _ in sorted(
            totals.items(),
            key=lambda item: (-item[1], str(item[0])),
        )[:limit]
    ]


def _extract_total(summary):
    if summary is None:
        return None
    val = summary.get("total")
    return None if _is_missing(val) else val


def _extract_int_total(summary):
    """Return a non-negative non-bool integer total, or None if invalid/missing."""
    if not isinstance(summary, dict):
        return None
    val = summary.get("total")
    if isinstance(val, bool) or not isinstance(val, int):
        return None
    return val if val >= 0 else None


def _compute_period_delta(rows, focus_idx):
    """Return (pct_float, direction) for rows[focus_idx] vs rows[focus_idx - 1].

    Uses scaled integer math so arbitrarily large Python ints never crash float
    division with OverflowError. Returns None when fewer than 2 periods,
    focus_idx <= 0, either total is not a non-negative non-bool int, prior <= 0,
    or the percentage cannot be represented as a finite float.
    """
    if len(rows) < 2 or focus_idx <= 0 or focus_idx >= len(rows):
        return None
    curr_total = _extract_int_total(rows[focus_idx][1])
    prev_total = _extract_int_total(rows[focus_idx - 1][1])
    if curr_total is None or prev_total is None or prev_total <= 0:
        return None
    diff = curr_total - prev_total
    if diff == 0:
        return 0.0, "flat"
    tenths = (abs(diff) * 1000 + prev_total // 2) // prev_total
    if tenths == 0:
        return 0.0, "flat"
    try:
        pct = tenths / 10.0
    except OverflowError:
        return None
    if not math.isfinite(pct):
        return None
    return (pct, "up") if diff > 0 else (-pct, "down")


def _format_delta_line(rows, focus_idx, t, dim, green, yellow, reset, unicode_ok=True):
    """Render the single-line period-over-period delta badge, or None."""
    delta = _compute_period_delta(rows, focus_idx)
    if delta is None:
        return None
    pct, direction = delta
    if direction == "up":
        arrow = "↑" if unicode_ok else "^"
        delta_text = f"+{pct:.1f}%"
        color = green
    elif direction == "down":
        arrow = "↓" if unicode_ok else "v"
        delta_text = f"{pct:.1f}%"
        color = yellow
    else:
        arrow = "→" if unicode_ok else "="
        delta_text = "0.0%"
        color = dim
    template = t["vs_prior"]
    rendered = template.format(arrow=arrow, delta=delta_text)
    if color or dim or reset:
        if direction == "flat":
            return f"  {dim}{rendered}{reset}"
        label, sep, _ = template.partition("{arrow}")
        if sep:
            return f"  {dim}{label}{reset}{color}{arrow} {delta_text}{reset}"
        return f"  {color}{rendered}{reset}"
    return f"  {rendered}"


def _find_peak_total(rows):
    """Return max positive int total when >= 2 periods are non-zero, else None."""
    positive = []
    for _, s2 in rows:
        val = _extract_int_total(s2)
        if val is not None and val > 0:
            positive.append(val)
    if len(positive) < 2:
        return None
    return max(positive)


def _sanitize_model_label(name, max_len=_INSIGHT_MODEL_MAX_LEN):
    """Strip ANSI/control/line-sep chars and optionally cap length for terminal safety."""
    text = config.pretty_model(name)
    if not isinstance(text, str):
        text = str(text)
    text = _ANSI_ESCAPE_RE.sub("", text)
    text = "".join(
        ch for ch in text
        if unicodedata.category(ch)[0] != "C" and ch not in ("\u2028", "\u2029")
    ).strip()
    if not text:
        text = "(unknown)"
    if max_len is not None and max_len > 3 and len(text) > max_len:
        text = text[: max_len - 3] + "..."
    return text


def _format_compact_tokens(n, units):
    """Format a non-negative integer compactly using pure integer math."""
    for unit, div in units:
        if n >= div:
            tenths = (n * 10 + div // 2) // div
            whole, frac = divmod(tenths, 10)
            if frac == 0:
                return f"{whole}{unit}"
            return f"{whole}.{frac}{unit}"
    return str(n)


def _compute_report_insights(rows, mode, focus_row):
    """Return deterministic active-period avg and top-model share insights, or None.

    Uses exact arbitrary-precision integer math so arbitrarily large Python ints
    never raise OverflowError while bool, float (including NaN/Inf), negative,
    and malformed values are safely skipped.
    """
    _ = mode
    active_totals = []
    for row in rows or ():
        if not isinstance(row, (tuple, list)) or len(row) < 2:
            continue
        val = _extract_int_total(row[1])
        if val is not None and val > 0:
            active_totals.append(val)
    avg_tokens = None
    if len(active_totals) >= 2:
        count = len(active_totals)
        avg_tokens = (sum(active_totals) + count // 2) // count

    focus_summary = None
    if isinstance(focus_row, dict):
        focus_summary = focus_row
    elif (
        isinstance(focus_row, (tuple, list))
        and len(focus_row) >= 2
        and isinstance(focus_row[1], dict)
    ):
        focus_summary = focus_row[1]

    top_model = None
    top_model_share_pct = None
    if focus_summary is not None:
        model_totals = {}
        raw_by_model = focus_summary.get("by_model")
        if isinstance(raw_by_model, (list, tuple)):
            for entry in raw_by_model:
                if not isinstance(entry, (tuple, list)) or len(entry) < 2:
                    continue
                model_name, value = entry[0], entry[1]
                if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                    continue
                label = _sanitize_model_label(model_name, max_len=None)
                model_totals[label] = model_totals.get(label, 0) + value
        if len(model_totals) >= 2:
            model_sum = sum(model_totals.values())
            if model_sum > 0:
                best_model, best_val = sorted(
                    model_totals.items(),
                    key=lambda item: (-item[1], item[0]),
                )[0]
                tenths = (best_val * 1000 + model_sum // 2) // model_sum
                tenths = max(0, min(1000, tenths))
                top_model = _sanitize_model_label(best_model)
                top_model_share_pct = tenths / 10.0

    if avg_tokens is None and top_model is None:
        return None
    return {
        "avg_tokens": avg_tokens,
        "top_model": top_model,
        "top_model_share_pct": top_model_share_pct,
    }


def _format_insight_line(rows, mode, focus_row, t, dim, reset):
    """Render the restrained single-line summary insight, or None."""
    insights = _compute_report_insights(rows, mode, focus_row)
    if insights is None:
        return None
    parts = []
    avg_tokens = insights["avg_tokens"]
    if avg_tokens is not None:
        avg_tpl = t["avg_label"].get(mode, t["avg_label_fallback"])
        parts.append(avg_tpl.format(v=_format_compact_tokens(avg_tokens, t["units"])))
    top_model = insights["top_model"]
    top_pct = insights["top_model_share_pct"]
    if top_model is not None and top_pct is not None:
        parts.append(t["top_model_share"].format(model=top_model, pct=top_pct))
    if not parts:
        return None
    return f"  {dim}{t['insight_sep'].join(parts)}{reset}"


def _sparkline_slots(mode, rows, max_periods=SPARK_MAX_PERIODS):
    """取最近最多 max_periods 期的 (period, total_or_None)；日/周/月模式补齐空期为 None。"""
    if len(rows) < SPARK_MIN_PERIODS:
        return None

    by_period = {p: _extract_total(s) for p, s in rows}
    if mode in ("day", "all", "week", "month"):
        try:
            parsed = [date.fromisoformat(str(p)) for p, _ in rows]
        except ValueError:
            parsed = None
        if parsed and all(a <= b for a, b in zip(parsed, parsed[1:])):
            first_d, last_d = parsed[0], parsed[-1]
            if mode in ("day", "all"):
                start_d = max(first_d, last_d - timedelta(days=max_periods - 1))
                slots = []
                cur = start_d
                while cur <= last_d:
                    key = cur.isoformat()
                    slots.append((key, by_period.get(key)))
                    cur += timedelta(days=1)
                return slots
            if mode == "week" and all((last_d - d).days % 7 == 0 for d in parsed):
                start_d = max(first_d, last_d - timedelta(weeks=max_periods - 1))
                slots = []
                cur = start_d
                while cur <= last_d:
                    key = cur.isoformat()
                    slots.append((key, by_period.get(key)))
                    cur += timedelta(weeks=1)
                return slots
            if mode == "month" and all(d.day == 1 for d in parsed):
                aggregate_mod = globals()["aggregate"] if "aggregate" in globals() else __getattr__("aggregate")
                start_d = max(first_d, aggregate_mod.add_months(last_d, -(max_periods - 1)))
                slots = []
                cur = start_d
                while cur <= last_d:
                    key = cur.isoformat()
                    slots.append((key, by_period.get(key)))
                    cur = aggregate_mod.add_months(cur, 1)
                return slots

    return [(p, _extract_total(s)) for p, s in rows[-max_periods:]]


def _format_sparkline_line(mode, rows, focus_date, focus_period, t, dim, cyan, reset, unicode_ok=True):
    slots = _sparkline_slots(mode, rows)
    if not slots or len(slots) < SPARK_MIN_PERIODS:
        return None
    values = [v for _, v in slots]
    valid = [v for v in values if v is not None]
    if not valid:
        return None

    spark = sparkline(values, unicode_ok=unicode_ok)
    prefix_tpl = t["spark_label"].get(mode, t["spark_label_fallback"])
    prefix = prefix_tpl.format(n=len(slots))

    peak = max(valid)
    meta = t["peak"].format(v=_human(peak, t["units"]))

    curr_idx = None
    for idx, (period, _) in enumerate(slots):
        if period == focus_period:
            curr_idx = idx
            break
    if curr_idx is None:
        curr_idx = len(slots) - 1

    if curr_idx > 0:
        curr_val = slots[curr_idx][1]
        prev_val = slots[curr_idx - 1][1]
        if curr_val is not None and prev_val is not None and prev_val > 0:
            pct = round((curr_val - prev_val) / prev_val * 100)
            if pct > 0:
                delta = f"↑{pct}%" if unicode_ok else f"+{pct}%"
            elif pct < 0:
                delta = f"↓{abs(pct)}%" if unicode_ok else f"-{abs(pct)}%"
            else:
                delta = "0%"
            vs_label = t["vs_prev"].get(mode, t["vs_prev_fallback"])
            meta_sep = " · " if unicode_ok else " | "
            meta = f"{meta}{meta_sep}{vs_label} {delta}"

    highlight_idx = None
    if cyan:
        for idx, (period, _) in enumerate(slots):
            if period == focus_date:
                highlight_idx = idx
                break

    if highlight_idx is not None:
        before = spark[:highlight_idx]
        ch = spark[highlight_idx]
        after = spark[highlight_idx + 1:]
        return f"  {dim}{prefix}  {before}{reset}{cyan}{ch}{reset}{dim}{after}  {meta}{reset}"
    if dim or reset:
        return f"  {dim}{prefix}  {spark}  {meta}{reset}"
    return f"  {prefix}  {spark}  {meta}"


def _share_row_line(label, value, total, label_width, color, dim, reset, unicode_ok):
    valid_total = (not _is_missing(total)) and total > 0
    valid_value = not _is_missing(value)
    if valid_total and valid_value:
        ratio = max(0.0, min(1.0, value / total))
        pct = value / total * 100.0
    else:
        ratio = 0.0
        pct = 0.0
    bar = _bar(ratio, SHARE_BAR_WIDTH, unicode_ok=unicode_ok)
    return (
        f"    {_pad_right(label, label_width)} {fmt(value):>14}  "
        f"{color}{pct:5.1f}%{reset}  {dim}{bar}{reset}"
    )


def _select_focus(rows, focus_date):
    """Return (focus_idx, (period, summary)) matching focus_date, else the last row."""
    for idx, (p, s) in enumerate(rows):
        if p == focus_date:
            return idx, (p, s)
    return len(rows) - 1, rows[-1]


def _md_escape(value, *, pretty_model=False, fallback="(unknown)") -> str:
    """Strip ANSI (CSI/OSC), bidi/control/line-sep chars, and escape Markdown table delimiters."""
    if value is None:
        text = ""
    else:
        raw = config.pretty_model(value) if pretty_model else value
        text = raw if isinstance(raw, str) else str(raw)
    text = _ANSI_ESCAPE_RE.sub("", text)
    text = "".join(
        ch for ch in text
        if unicodedata.category(ch)[0] != "C" and ch not in ("\u2028", "\u2029")
    ).strip()
    if not text:
        text = fallback
    return text.replace("\\", "\\\\").replace("|", "\\|")


def _fmt_md_value(value) -> str:
    """Format a non-negative finite number with thousands separators, or em-dash when missing."""
    if _is_missing(value):
        return "—"
    if isinstance(value, int):
        return fmt(value)
    try:
        return fmt(int(value))
    except (TypeError, ValueError, OverflowError):
        return "—"


def _md_breakdown_table(heading, name_col, entries, total, t, *, pretty_model=False):
    valid_entries = []
    for entry in entries:
        if not isinstance(entry, (tuple, list)) or len(entry) < 2:
            continue
        valid_entries.append((entry[0], entry[1]))
    if not valid_entries:
        return []
    valid_total = (not _is_missing(total)) and total > 0
    lines = [
        f"### {heading}",
        "",
        f"| {name_col} | {t['total']} | {t['share_col']} |",
        "| :--- | ---: | ---: |",
    ]
    for raw_label, value in valid_entries:
        safe_label = _md_escape(raw_label, pretty_model=pretty_model)
        val_text = _fmt_md_value(value)
        if valid_total and not _is_missing(value):
            try:
                pct = value / total * 100.0
            except (ZeroDivisionError, OverflowError):
                pct = 0.0
            if not math.isfinite(pct):
                pct = 0.0
        else:
            pct = 0.0
        lines.append(f"| {safe_label} | {val_text} | {pct:.1f}% |")
    return lines


def render_markdown(mode, rows, *, focus_date=None, focus_label=None, lang="zh", max_models=3) -> str:
    """Render a pure, read-only bilingual Markdown report safe for GitHub Issues/PRs/Summaries."""
    t = TEXT.get(lang, TEXT["zh"])
    clean_rows = []
    for item in rows or ():
        if not isinstance(item, (tuple, list)) or len(item) < 2:
            continue
        period, summary = item[0], item[1]
        if not isinstance(summary, dict):
            continue
        clean_rows.append((period, summary))

    if not clean_rows:
        if focus_label is not None:
            safe_label = _md_escape(focus_label, fallback="")
            if safe_label:
                return f"## {safe_label}\n\n{t['empty']}\n"
        return f"{t['empty']}\n"

    focus_idx, focus = _select_focus(clean_rows, focus_date)
    p, s = focus
    safe_period = _md_escape(fmt_period(p, mode, clean_rows), fallback="")
    if focus_label is not None:
        safe_focus_label = _md_escape(focus_label, fallback="")
        heading = (
            f"{safe_focus_label}{t['focus_sep']}{safe_period}"
            if safe_focus_label
            else safe_period
        )
    else:
        heading = safe_period

    focus_total = s.get("total")
    raw_calls = s.get("calls")
    safe_calls = 0 if _is_missing(raw_calls) else raw_calls
    if isinstance(safe_calls, float):
        try:
            safe_calls = int(safe_calls)
        except (ValueError, OverflowError):
            safe_calls = 0

    lines = [
        f"## {heading}",
        "",
        f"- **{t['total']}{t['focus_sep']}{_fmt_md_value(focus_total)}** ({t['calls'].format(c=safe_calls)})",
    ]

    spark_line = _format_sparkline_line(
        mode, clean_rows, focus_date, p, t, "", "", "", unicode_ok=True
    )
    if spark_line:
        lines.append(f"- {spark_line.strip()}")

    cache_share = _extract_cache_read_share(s)
    if cache_share is not None:
        cache_read, cache_pct = cache_share
        lines.append(f"- {t['cache_read'].format(v=_fmt_md_value(cache_read), pct=cache_pct)}")

    delta_line = _format_delta_line(
        clean_rows, focus_idx, t, "", "", "", "", unicode_ok=True
    )
    if delta_line:
        lines.append(f"- {delta_line.strip()}")

    insights = _compute_report_insights(clean_rows, mode, focus)
    if insights is not None:
        insight_parts = []
        avg_tokens = insights["avg_tokens"]
        if avg_tokens is not None:
            avg_tpl = t["avg_label"].get(mode, t["avg_label_fallback"])
            insight_parts.append(avg_tpl.format(v=_format_compact_tokens(avg_tokens, t["units"])))
        top_model = insights["top_model"]
        top_pct = insights["top_model_share_pct"]
        if top_model is not None and top_pct is not None:
            safe_top = top_model.replace("\\", "\\\\").replace("|", "\\|")
            insight_parts.append(t["top_model_share"].format(model=safe_top, pct=top_pct))
        if insight_parts:
            lines.append(f"- {t['insight_sep'].join(insight_parts)}")

    by_model_lines = _md_breakdown_table(
        t["by_model"].rstrip(":："),
        t["model_col"],
        list(s.get("by_model") or ()),
        focus_total,
        t,
        pretty_model=True,
    )
    if by_model_lines:
        lines.append("")
        lines.extend(by_model_lines)

    by_source_lines = _md_breakdown_table(
        t["by_source"].rstrip(":："),
        t["source_col"],
        list(s.get("by_source") or ()),
        focus_total,
        t,
        pretty_model=False,
    )
    if by_source_lines:
        lines.append("")
        lines.extend(by_source_lines)

    # 趋势表 —— 按模型拆列
    if isinstance(max_models, bool):
        model_limit = 0
    else:
        try:
            model_limit = max(0, int(max_models))
        except (TypeError, ValueError, OverflowError):
            model_limit = 3

    label = t["period"].get(mode, t["period_fallback"])
    cols = _top_model_columns(clean_rows, limit=model_limit) if model_limit > 0 else []
    peak_total = _find_peak_total(clean_rows)
    has_marks = any(
        (rp == focus_date)
        or (peak_total is not None and _extract_int_total(rs) == peak_total)
        for rp, rs in clean_rows
    )

    lines.append("")
    lines.append(f"### {t['history'].format(label=label)}")
    lines.append("")

    header_cells = [label, t["total"]]
    align_cells = [":---", "---:"]
    for m in cols:
        header_cells.append(_md_escape(m, pretty_model=True))
        align_cells.append("---:")
    if has_marks:
        header_cells.append(t["note_col"])
        align_cells.append(":---")

    lines.append("| " + " | ".join(header_cells) + " |")
    lines.append("| " + " | ".join(align_cells) + " |")

    for rp, rs in clean_rows:
        mmap = {}
        for entry in rs.get("by_model") or ():
            if not isinstance(entry, (tuple, list)) or len(entry) < 2:
                continue
            m_key, m_val = entry[0], entry[1]
            if _is_missing(m_val):
                continue
            mmap[m_key] = mmap.get(m_key, 0) + m_val
        row_cells = [
            _md_escape(fmt_period(rp, mode, clean_rows), fallback=""),
            _fmt_md_value(rs.get("total")),
        ]
        for m in cols:
            v = mmap.get(m, 0)
            row_cells.append(_fmt_md_value(v) if v else "·")
        if has_marks:
            marks = []
            if rp == focus_date:
                marks.append(t["now"])
            row_int_total = _extract_int_total(rs)
            if peak_total is not None and row_int_total == peak_total:
                marks.append("★")
            row_cells.append(" ".join(marks))
        lines.append("| " + " | ".join(row_cells) + " |")

    return "\n".join(lines) + "\n"


def print_report(mode, rows, focus_date, focus_label, lang="zh"):
    """rows: [(period_str, summarize_dict), ...]，已排序。"""
    t = TEXT.get(lang, TEXT["zh"])
    out = sys.stdout
    use_color = _use_color(out)
    unicode_ok = _stream_supports_unicode(out)
    bold = BOLD if use_color else ""
    dim = DIM if use_color else ""
    cyan = CYAN if use_color else ""
    yellow = YELLOW if use_color else ""
    green = GREEN if use_color else ""
    reset = RESET if use_color else ""
    head_mark = "■" if unicode_ok else ">"
    sep_char = "─" if unicode_ok else "-"
    empty_dot = "·" if unicode_ok else "-"
    peak_mark = "★" if unicode_ok else "*"
    now_label = t["now"] if unicode_ok else t["now_ascii"]

    if not rows:
        _safe_print(f"{dim}{t['empty']}{reset}", out)
        return

    # 头条：关注期
    focus_idx, focus = _select_focus(rows, focus_date)

    p, s = focus
    _safe_print("", out)
    _safe_print(f"{bold}{cyan}{head_mark} {focus_label}{t['focus_sep']}{fmt_period(p, mode, rows)}{reset}", out)
    _safe_print(
        f"  {bold}{t['total']}{t['focus_sep']}{fmt(s['total'])}{reset}  "
        f"{dim}({t['calls'].format(c=s['calls'])}){reset}",
        out,
    )
    spark_line = _format_sparkline_line(
        mode, rows, focus_date, p, t, dim, cyan, reset, unicode_ok=unicode_ok
    )
    if spark_line:
        _safe_print(spark_line, out)

    by_model = list(s.get("by_model") or ())
    by_source = list(s.get("by_source") or ())
    breakdown_labels = [config.pretty_model(model) for model, _ in by_model]
    breakdown_labels.extend(str(src) for src, _ in by_source)
    label_width = max([20] + [_display_width(lab) for lab in breakdown_labels])

    # 按模型
    if by_model:
        _safe_print(f"  {dim}{t['by_model']}{reset}", out)
        for model, v in by_model:
            color = green if str(model).startswith("deepseek") else yellow
            _safe_print(
                _share_row_line(
                    config.pretty_model(model), v, s["total"],
                    label_width, color, dim, reset, unicode_ok,
                ),
                out,
            )

    # 按来源
    if by_source:
        _safe_print(f"  {dim}{t['by_source']}{reset}", out)
        for src, v in by_source:
            _safe_print(
                _share_row_line(
                    str(src), v, s["total"],
                    label_width, cyan, dim, reset, unicode_ok,
                ),
                out,
            )

    # 缓存读取占比（仅在合法有值时显示）
    cache_share = _extract_cache_read_share(s)
    if cache_share is not None:
        cache_read, cache_pct = cache_share
        cache_text = t["cache_read"].format(v=fmt(cache_read), pct=cache_pct)
        _safe_print(f"  {dim}{cache_text}{reset}", out)

    # 环比变化徽章（仅在 >= 2 期且前一期为正整数时显示）
    delta_line = _format_delta_line(
        rows, focus_idx, t, dim, green, yellow, reset, unicode_ok=unicode_ok
    )
    if delta_line:
        _safe_print(delta_line, out)

    # 活跃周期均值与主力模型集中度（仅在至少 1 项有效时显示）
    insight_line = _format_insight_line(rows, mode, focus, t, dim, reset)
    if insight_line:
        _safe_print(insight_line, out)

    _safe_print("", out)

    # 趋势表 —— 按模型拆列
    label = t["period"].get(mode, t["period_fallback"])
    cols = _top_model_columns(rows)
    col_name = {m: config.pretty_model(m) for m in cols}

    _safe_print(f"{bold}{t['history'].format(label=label)}{reset}", out)
    max_total = max((s2["total"] for _, s2 in rows if not _is_missing(s2.get("total"))), default=0)
    peak_total = _find_peak_total(rows)

    period_w = max(11, _display_width(label))
    total_w = max(13, _display_width(t["total"]))
    col_widths = {m: max(14, _display_width(col_name[m]) + 2) for m in cols}
    trend_w = max(24, _display_width(t["trend"]))

    # 表头：日期 | 总 | 各模型列 | 趋势
    header = f"  {_pad_right(label, period_w)} {_pad_left(t['total'], total_w)}"
    sep = f"  {sep_char * period_w} {sep_char * total_w}"
    for m in cols:
        w = col_widths[m]
        header += f"  {_pad_left(col_name[m], w)}"
        sep += f"  {sep_char * w}"
    header += f"  {_pad_right(t['trend'], trend_w)}"
    sep += f"  {sep_char * trend_w}"
    _safe_print(header, out)
    _safe_print(sep, out)

    for p, s2 in rows:
        mmap = dict(s2["by_model"])
        plab = fmt_period(p, mode, rows)
        line = f"  {_pad_right(plab, period_w)} {_pad_left(fmt(s2['total']), total_w)}"
        for m in cols:
            w = col_widths[m]
            v = mmap.get(m, 0)
            if v:
                line += f"  {_pad_left(fmt(v), w)}"
            else:
                line += f"  {' ' * (w - 1)}{dim}{empty_dot}{reset}"
        row_total = s2.get("total")
        row_int_total = _extract_int_total(s2)
        row_ratio = (row_total / max_total) if (max_total > 0 and not _is_missing(row_total)) else 0.0
        bar = _bar(row_ratio, 24, unicode_ok=unicode_ok)
        marks = []
        if p == focus_date:
            marks.append(f"{cyan}{now_label}{reset}")
        if peak_total is not None and row_int_total == peak_total:
            marks.append(f"{yellow}{peak_mark}{reset}")
        mark = (" " + " ".join(marks)) if marks else ""
        line += f"  {dim}{bar}{reset}{mark}"
        _safe_print(line, out)
    _safe_print("", out)
