"""终端表格输出。纯 ANSI，不依赖 rich。

趋势表按「模型」拆列，而非按来源。
文案随 lang 参数切换（en/zh），默认沿用中文。
"""
import math
import os
import sys
from datetime import date, timedelta

from . import aggregate, config

BOLD = "\033[1m"
DIM = "\033[2m"
CYAN = "\033[36m"
YELLOW = "\033[33m"
GREEN = "\033[32m"
RESET = "\033[0m"

SPARK_CHARS = "▁▂▃▄▅▆▇█"
SPARK_MISSING = "·"
SPARK_MAX_PERIODS = 14
SPARK_MIN_PERIODS = 3

TEXT = {
    "zh": {
        "period": {"day": "日期", "week": "周(始)", "month": "月份"},
        "period_fallback": "期",
        "empty": "范围内无数据",
        "total": "总 token",
        "focus_sep": "：",
        "calls": "{c} 次调用",
        "by_model": "按模型：",
        "history": "历史趋势（{label}）",
        "trend": "趋势",
        "now": "◀ 现在",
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
        "history": "Trend history ({label})",
        "trend": "Trend",
        "now": "◀ now",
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
        "units": (("B", 1_000_000_000), ("M", 1_000_000), ("K", 1_000)),
    },
}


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
    if value is None or isinstance(value, bool):
        return True
    if isinstance(value, float) and not math.isfinite(value):
        return True
    return value < 0


def sparkline(values):
    """把数值序列映射成 8 级方块迷你走势图；负数和 None 显示为 ·，全 0 返回全 ▁。"""
    items = list(values)
    if not items:
        return ""
    valid = [v for v in items if not _is_missing(v)]
    if not valid:
        return SPARK_MISSING * len(items)
    vmax = max(valid)
    if vmax == 0:
        return "".join(SPARK_MISSING if _is_missing(v) else SPARK_CHARS[0] for v in items)
    levels = len(SPARK_CHARS) - 1
    out = []
    for v in items:
        if _is_missing(v):
            out.append(SPARK_MISSING)
        else:
            idx = min(levels, int(v / vmax * levels + 0.5))
            out.append(SPARK_CHARS[idx])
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


def _bar(ratio, width=24):
    filled = int(ratio * width)
    return "█" * filled + "░" * (width - filled)


def _top_model_columns(rows, limit=3):
    """从所有期里挑总 token 最高的 N 个模型。"""
    totals = {}
    for _, s in rows:
        for m, v in s["by_model"]:
            totals[m] = totals.get(m, 0) + v
    return [
        model
        for model, _ in sorted(
            totals.items(),
            key=lambda item: (-item[1], item[0]),
        )[:limit]
    ]


def _extract_total(summary):
    if summary is None:
        return None
    val = summary.get("total")
    return None if _is_missing(val) else val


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
                start_d = max(first_d, aggregate.add_months(last_d, -(max_periods - 1)))
                slots = []
                cur = start_d
                while cur <= last_d:
                    key = cur.isoformat()
                    slots.append((key, by_period.get(key)))
                    cur = aggregate.add_months(cur, 1)
                return slots

    return [(p, _extract_total(s)) for p, s in rows[-max_periods:]]


def _format_sparkline_line(mode, rows, focus_date, focus_period, t, dim, cyan, reset):
    slots = _sparkline_slots(mode, rows)
    if not slots or len(slots) < SPARK_MIN_PERIODS:
        return None
    values = [v for _, v in slots]
    valid = [v for v in values if v is not None]
    if not valid:
        return None

    spark = sparkline(values)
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
                delta = f"↑{pct}%"
            elif pct < 0:
                delta = f"↓{abs(pct)}%"
            else:
                delta = "0%"
            vs_label = t["vs_prev"].get(mode, t["vs_prev_fallback"])
            meta = f"{meta} · {vs_label} {delta}"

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


def print_report(mode, rows, focus_date, focus_label, lang="zh"):
    """rows: [(period_str, summarize_dict), ...]，已排序。"""
    t = TEXT.get(lang, TEXT["zh"])
    use_color = _use_color()
    bold = BOLD if use_color else ""
    dim = DIM if use_color else ""
    cyan = CYAN if use_color else ""
    yellow = YELLOW if use_color else ""
    green = GREEN if use_color else ""
    reset = RESET if use_color else ""

    if not rows:
        print(f"{dim}{t['empty']}{reset}")
        return

    # 头条：关注期
    focus = None
    for p, s in rows:
        if p == focus_date:
            focus = (p, s)
            break
    if focus is None:
        focus = rows[-1]

    p, s = focus
    print()
    print(f"{bold}{cyan}■ {focus_label}{t['focus_sep']}{fmt_period(p, mode, rows)}{reset}")
    print(f"  {bold}{t['total']}{t['focus_sep']}{fmt(s['total'])}{reset}  "
          f"{dim}({t['calls'].format(c=s['calls'])}){reset}")
    spark_line = _format_sparkline_line(mode, rows, focus_date, p, t, dim, cyan, reset)
    if spark_line:
        print(spark_line)

    # 按模型
    if s["by_model"]:
        print(f"  {dim}{t['by_model']}{reset}")
        top_m = max(v for _, v in s["by_model"]) or 1
        for model, v in s["by_model"]:
            ratio = v / top_m if top_m else 0
            pct = v / s["total"] * 100 if s["total"] else 0
            color = green if model.startswith("deepseek") else yellow
            print(f"    {config.pretty_model(model):<20} {fmt(v):>14}  "
                  f"{color}{pct:5.1f}%{reset}  {dim}{_bar(ratio, 16)}{reset}")
    print()

    # 趋势表 —— 按模型拆列
    label = t["period"].get(mode, t["period_fallback"])
    cols = _top_model_columns(rows)
    col_name = {m: config.pretty_model(m) for m in cols}

    print(f"{bold}{t['history'].format(label=label)}{reset}")
    max_total = max((s2["total"] for _, s2 in rows), default=1) or 1

    # 表头：日期 | 总 | 各模型列 | 趋势
    header = f"  {label:<11} {t['total']:>13}"
    sep = f"  {'-'*11} {'-'*13}"
    for m in cols:
        w = max(14, len(col_name[m]) + 2)
        header += f"  {col_name[m]:>{w}}"
        sep += f"  {'-'*w}"
    header += f"  {t['trend']:<24}"
    sep += f"  {'-'*24}"
    print(header)
    print(sep)

    for p, s2 in rows:
        mmap = dict(s2["by_model"])
        plab = fmt_period(p, mode, rows)
        line = f"  {plab:<11} {fmt(s2['total']):>13}"
        for m in cols:
            w = max(14, len(col_name[m]) + 2)
            v = mmap.get(m, 0)
            cell = fmt(v) if v else f"{dim}·{reset}"
            # · 占 1 视觉位，但带 ANSI；对齐用空格补到宽度（粗略）
            if v:
                line += f"  {cell:>{w}}"
            else:
                line += f"  {' ':>{w-1}}{dim}·{reset}"
        bar = _bar(s2["total"] / max_total if max_total else 0, 24)
        mark = f" {cyan}{t['now']}{reset}" if p == focus_date else ""
        line += f"  {dim}{bar}{reset}{mark}"
        print(line)
    print()
