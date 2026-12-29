"""生成独立 HTML 报告：日=日历热力图样式，周/月=内联 SVG 柱状图 + 饼图 + 明细表。

无 CDN/JS 依赖，双击即开。亮/暗双色随系统并支持纯 CSS 液态玻璃胶囊手动切换。
"""
from __future__ import annotations

import html
import math
import os
import re
from collections import Counter
from datetime import datetime

from . import config, report_term, sources
from .opener import open_path

PERIOD_TITLE = {"day": "每日", "week": "每周", "month": "每月"}

# 文案随 lang 参数切换（en/zh），默认沿用中文。
TEXT = {
    "zh": {
        "html_lang": "zh",
        "period_title": PERIOD_TITLE,
        "period_col": "期",  # 前缀为 period_title[mode]，如「每日期」
        "title": "Token 用量报告 · {pt} · {focus} {date}",
        "sub": "生成于 {ts} · 来源：{srcs} · 本地日志解析",
        "no_data": "无数据",
        "kpi_total": "{focus} 总 token",
        "kpi_calls": "调用次数",
        "kpi_models": "模型数",
        "kpi_cache": "缓存读取",
        "kpi_cache_sub": "{v} token",
        "delta_up": "↑ 较上期 {pct}",
        "delta_down": "↓ 较上期 {pct}",
        "delta_flat": "→ 较上期 {pct}",
        "delta_title": "较上期（{prior}）{diff}",
        "insight_aria": "执行摘要",
        "insight_avg": {"day": "日均：{v}", "week": "周均：{v}", "month": "月均：{v}"},
        "insight_top_model": "主力模型：{name}（{pct}）",
        "peak": "峰值：{period} · {value}",
        "peak_tag": "峰值",
        "trend": "{pt}总 token 趋势",
        "model_mix": "本期模型分布",
        "source_mix": "本期来源分布",
        "legend_more": "展开其余 {n} 项",
        "table_more": "展开更早的 {n} 期",
        "details": "明细",
        "total": "总 token",
        "calls": "调用",
        "theme_toggle_aria": "切换浅色/暗色主题",
        "theme_to_dark": "暗色",
        "theme_to_light": "浅色",
        "skip_to_content": "跳至正文内容",
        "footer": "by <b>tokens</b> · 数据来自 {paths} · 亮/暗可切换",
        "units": (("亿", 1_0000_0000), ("万", 1_0000)),
    },
    "en": {
        "html_lang": "en",
        "period_title": {"day": "Daily", "week": "Weekly", "month": "Monthly"},
        "period_col": "Period",
        "title": "Token usage report · {pt} · {focus} {date}",
        "sub": "Generated {ts} · Sources: {srcs} · Parsed from local logs",
        "no_data": "No data",
        "kpi_total": "{focus} total tokens",
        "kpi_calls": "Calls",
        "kpi_models": "Models",
        "kpi_cache": "Cache read",
        "kpi_cache_sub": "{v} tokens",
        "delta_up": "↑ {pct} vs prior",
        "delta_down": "↓ {pct} vs prior",
        "delta_flat": "→ {pct} vs prior",
        "delta_title": "vs prior ({prior}) {diff}",
        "insight_aria": "Executive summary",
        "insight_avg": {"day": "Avg/day: {v}", "week": "Avg/week: {v}", "month": "Avg/month: {v}"},
        "insight_top_model": "Top model: {name} ({pct})",
        "peak": "Peak: {period} · {value}",
        "peak_tag": "Peak",
        "trend": "{pt} total token trend",
        "model_mix": "Model mix this period",
        "source_mix": "Source mix this period",
        "legend_more": "Show {n} more",
        "table_more": "Show {n} earlier periods",
        "details": "Details",
        "total": "Total tokens",
        "calls": "Calls",
        "theme_toggle_aria": "Toggle light/dark theme",
        "theme_to_dark": "Dark",
        "theme_to_light": "Light",
        "skip_to_content": "Skip to content",
        "footer": "by <b>tokens</b> · Data from {paths} · Light/dark toggleable",
        "units": (("B", 1_000_000_000), ("M", 1_000_000), ("K", 1_000)),
    },
}

# 系列配色（克制高对比，亮/暗通用）。热力图色阶由 CSS 变量按主题切换。
SERIES = [
    "#2f6fed",
    "#2b9f82",
    "#d4851f",
    "#7564df",
    "#d15360",
    "#1f8fa8",
    "#a867c4",
    "#5d789b",
]

# 页脚只列出本次实际启用的来源；新增来源时补一行即可。
SOURCE_PATHS = {source.name: source.docs_path for source in sources.SOURCES}

_CSP = "default-src 'none'; style-src 'unsafe-inline'; img-src data:;"
_SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9_.-]+")
_LEGEND_LIMIT = 8
_TABLE_LIMIT = 14
_CSS_KEEP_VARS = frozenset({"--bg", "--ink", "--delta-up-bg"})
_CSS_TOKEN_RE = re.compile(r"(\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'|/\*.*?\*/)", re.S)
_CSS_VAR_RE = re.compile(r"--[a-z][a-z0-9-]*")
_HTML_TOKEN_RE = re.compile(
    r"(<!--.*?-->|<(?:[^<>\"']|\"[^\"]*\"|'[^']*')*>)",
    re.S,
)
_HTML_RAW_TAGS = frozenset({"style", "script", "pre", "textarea", "title"})


def _fmt_num(val, decimals=1):
    s = f"{val:.{decimals}f}"
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return "0" if s == "-0" else s


def _shorten_css_vars(css, keep=_CSS_KEEP_VARS):
    """Shorten internal-only CSS custom properties without touching quoted strings."""
    keep_set = set(keep)
    counts = Counter()
    parts = []
    pos = 0
    for m in _CSS_TOKEN_RE.finditer(css):
        chunk = css[pos:m.start()]
        parts.append((False, chunk))
        counts.update(_CSS_VAR_RE.findall(chunk))
        parts.append((True, m.group(0)))
        pos = m.end()
    tail = css[pos:]
    parts.append((False, tail))
    counts.update(_CSS_VAR_RE.findall(tail))

    used = set(counts.keys()) | keep_set
    alphabet = "abcdefghijklmnopqrstuvwxyz"
    candidates = [f"--{a}" for a in alphabet] + [
        f"--{a}{b}" for a in alphabet for b in alphabet
    ]
    avail = [name for name in candidates if name not in used]
    mapping = {}
    idx = 0
    for var, _ in counts.most_common():
        if var in keep_set or idx >= len(avail):
            continue
        short = avail[idx]
        if len(short) < len(var):
            mapping[var] = short
            idx += 1
    if not mapping:
        return css
    pat = re.compile(
        r"(?<![A-Za-z0-9_-])("
        + "|".join(re.escape(k) for k in sorted(mapping, key=len, reverse=True))
        + r")(?![A-Za-z0-9_-])"
    )
    return "".join(
        tok if is_quoted else pat.sub(lambda mm: mapping[mm.group(1)], tok)
        for is_quoted, tok in parts
    )


def _compact_css(css, shorten_vars=True):
    """Strip CSS comments and redundant whitespace while keeping strings and selectors safe."""
    def _clean(chunk):
        chunk = re.sub(r"\s+", " ", chunk)
        chunk = re.sub(r"\s*([{}:;,>])\s*", r"\1", chunk)
        chunk = chunk.replace("prefers-color-scheme:dark", "prefers-color-scheme: dark")
        chunk = chunk.replace(
            "prefers-reduced-transparency:reduce",
            "prefers-reduced-transparency: reduce",
        )
        chunk = chunk.replace("prefers-contrast:more", "prefers-contrast: more")
        return chunk.replace(";}", "}")

    out = []
    pos = 0
    for m in _CSS_TOKEN_RE.finditer(css):
        out.append(_clean(css[pos:m.start()]))
        tok = m.group(0)
        if not tok.startswith("/*"):
            out.append(tok)
        pos = m.end()
    out.append(_clean(css[pos:]))
    res = "".join(out).strip()
    if shorten_vars:
        res = _shorten_css_vars(res)
    return res


def _compact_html(doc):
    """Remove HTML comments and formatting newlines between tags; keep raw elements and attrs verbatim."""
    out = []
    raw_stack = []
    pos = 0
    for m in _HTML_TOKEN_RE.finditer(doc):
        text = doc[pos:m.start()]
        if text:
            if raw_stack or not ("\n" in text and text.strip() == ""):
                out.append(text)
        tok = m.group(0)
        if tok.startswith("<!--"):
            if raw_stack:
                out.append(tok)
        else:
            if tok.startswith("</"):
                tag_m = re.match(r"</\s*([A-Za-z0-9:-]+)", tok)
                if tag_m:
                    tag_name = tag_m.group(1).lower()
                    if raw_stack and raw_stack[-1] == tag_name:
                        raw_stack.pop()
                out.append(tok)
            else:
                tag_m = re.match(r"<\s*([A-Za-z0-9:-]+)", tok)
                if not raw_stack and tag_m:
                    tag_name = tag_m.group(1).lower()
                    if tag_name in _HTML_RAW_TAGS and not tok.rstrip().endswith("/>"):
                        raw_stack.append(tag_name)
                elif raw_stack and tag_m and tag_m.group(1).lower() == raw_stack[-1] and not tok.rstrip().endswith("/>"):
                    raw_stack.append(raw_stack[-1])
                out.append(tok)
        pos = m.end()
    tail = doc[pos:]
    if tail:
        if raw_stack or not ("\n" in tail and tail.strip() == ""):
            out.append(tail)
    return "".join(out).strip()


def _footer_paths(selected_sources):
    selected = set(selected_sources or ())
    paths = [path for source, path in SOURCE_PATHS.items() if source in selected]
    return " / ".join(paths or SOURCE_PATHS.values())


def _esc(s):
    return html.escape(str(s), quote=True)


def _safe_filename_part(value, fallback):
    raw = str(value or "")
    cleaned = _SAFE_NAME_RE.sub("-", raw).replace("..", "-").strip("-.")
    return cleaned[:80] or fallback


def _safe_value(value):
    """Return a non-negative finite int or float; map invalid/NaN/Inf/negative to 0."""
    if isinstance(value, bool) or value is None:
        return 0
    if isinstance(value, int):
        return value if value >= 0 else 0
    try:
        num = float(value)
    except (TypeError, ValueError, OverflowError):
        return 0
    if not math.isfinite(num) or num < 0:
        return 0
    return num


def _safe_int(value):
    v = _safe_value(value)
    if isinstance(v, int):
        return v
    return int(v)


def _safe_pos_dim(value, fallback):
    v = _safe_value(value)
    if v <= 0:
        return float(fallback)
    try:
        out = float(v)
    except OverflowError:
        return float(fallback)
    return out if math.isfinite(out) and out > 0 else float(fallback)


def _strict_nonneg_num(value):
    """Return a non-negative finite int or float; reject bool, None, str, NaN, Inf, negative."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    if not math.isfinite(value) or value < 0:
        return None
    return value


def _safe_ratio(num, den):
    n = _safe_value(num)
    d = _safe_value(den)
    if d <= 0:
        return 0.0
    try:
        ratio = n / d
    except OverflowError:
        if isinstance(n, int) and isinstance(d, int) and d > 0:
            ratio = (n * 1_000_000 // d) / 1_000_000.0
        else:
            return 0.0
    except (ZeroDivisionError, TypeError, ValueError):
        return 0.0
    if not math.isfinite(ratio):
        return 0.0
    return max(0.0, min(1.0, ratio))


def _safe_sum(values):
    """Sum already-sanitized non-negative ints/floats without int-to-float overflow."""
    total = 0
    for val in values:
        v = _safe_value(val)
        try:
            total = total + v
        except OverflowError:
            total = int(total) + int(v)
    return total


def _extract_cache_read_share(summary):
    """Return (cache_read, ratio) when summary carries valid 0 < cache_read <= total."""
    if not isinstance(summary, dict):
        return None
    cache_read = _strict_nonneg_num(summary.get("cache_read"))
    total = _strict_nonneg_num(summary.get("total"))
    if cache_read is None or total is None:
        return None
    if cache_read <= 0 or total <= 0 or cache_read > total:
        return None
    ratio = _safe_ratio(cache_read, total)
    return cache_read, ratio


def _peak_period(bar_rows):
    """Return (period, value) for the highest period when >= 2 non-zero periods exist."""
    nonzero = [(period, val) for period, val in (bar_rows or ()) if val > 0]
    if len(nonzero) < 2:
        return None
    return max(nonzero, key=lambda item: item[1])


def _fmt(n):
    return f"{_safe_int(n):,}"


def _human(n, units=TEXT["zh"]["units"]):
    val = _safe_value(n)
    for unit, div in units:
        if val >= div:
            try:
                scaled = val / div
            except (OverflowError, ZeroDivisionError):
                scaled = float("inf")
            if not math.isfinite(scaled):
                digits = max(0, len(str(int(val // div))) - 1)
                return f"1e{digits}{unit}"
            if scaled >= 1_000_000:
                return f"{scaled:.1e}{unit}"
            return f"{scaled:.1f}{unit}"
    if isinstance(val, int) or val == int(val):
        return str(int(val))
    return f"{val:.1f}"


def _pct(frac):
    f = _safe_value(frac)
    if f > 1.0:
        f = 1.0
    return f"{f * 100:.1f}%"


def _clamp_pct(ratio):
    """Clamp a unit-interval ratio into [0.0, 100.0]; reject bool/NaN/Inf/negative."""
    if isinstance(ratio, bool) or not isinstance(ratio, (int, float)):
        return 0.0
    if isinstance(ratio, int):
        if ratio <= 0:
            return 0.0
        return 100.0 if ratio >= 1 else 0.0
    if not math.isfinite(ratio) or ratio <= 0:
        return 0.0
    return min(100.0, ratio * 100.0)


def _fmt_label(period, mode, rows):
    """与 dashboard fmtLabel 一致：月期去 '-01'；日/周单年压成 MM-DD。"""
    s = "" if period is None else str(period)
    p = s.split("-")
    if mode == "month":
        return p[0] + "-" + (p[1] if len(p) > 1 else "")
    if mode in ("day", "week"):
        years = {(str(pp) if pp is not None else "")[:4] for pp, _ in (rows or ())}
        if len(years) > 1:
            return s
        return (p[1] if len(p) > 1 else "") + "-" + (p[2] if len(p) > 2 else "")
    return s


def _normalize_summary(summary):
    if not isinstance(summary, dict):
        return {
            "total": 0, "by_model": [], "by_source": [], "calls": 0,
            "cache_read_share": None, "total_ok": False,
        }
    clean_models = []
    for item in summary.get("by_model") or ():
        if isinstance(item, (tuple, list)) and len(item) == 2:
            clean_models.append((str(item[0]), _safe_value(item[1])))
    clean_sources = []
    for item in summary.get("by_source") or ():
        if isinstance(item, (tuple, list)) and len(item) == 2:
            clean_sources.append((str(item[0]), _safe_value(item[1])))
    return {
        "total": _safe_value(summary.get("total", 0)),
        "by_model": clean_models,
        "by_source": clean_sources,
        "calls": _safe_int(summary.get("calls", 0)),
        "cache_read_share": _extract_cache_read_share(summary),
        "total_ok": _strict_nonneg_num(summary.get("total")) is not None,
    }


def _normalize_rows(rows):
    normalized = []
    for item in rows or ():
        if isinstance(item, (tuple, list)) and len(item) == 2:
            normalized.append((str(item[0]), _normalize_summary(item[1])))
    return normalized


# ---------- 环比趋势 & 执行洞察（纯整数运算，异常输入一律静默）----------

_DELTA_CAP_TENTHS = 99_999  # 9999.9%，更大的涨幅以 ">" 前缀封顶，避免超长数字串
_MODEL_NAME_MAX = 40
_CTRL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]+")


def _to_int(value):
    """Sanitized non-negative number -> exact int (never overflows, never raises)."""
    v = _safe_value(value)
    return v if isinstance(v, int) else int(v)


def _tenths_ratio(num, den):
    """round-half-up(num / den * 1000) with exact integer math; den must be > 0."""
    return (num * 2000 + den) // (den * 2)


def _delta_info(cur, prior):
    """Return (kind, pct_text) for cur vs prior, or None when not meaningful."""
    cur = _to_int(cur)
    prior = _to_int(prior)
    if prior <= 0:
        return None
    diff = cur - prior
    tenths = _tenths_ratio(abs(diff), prior)
    capped = tenths > _DELTA_CAP_TENTHS
    if capped:
        tenths = _DELTA_CAP_TENTHS
    body = f"{tenths // 10}.{tenths % 10}%"
    if tenths == 0:
        return "flat", body
    if diff > 0:
        return "up", (">" if capped else "") + "+" + body
    return "down", (">" if capped else "") + "-" + body


def _delta_pill_html(t, rows, focus_key, units):
    """Restrained liquid-glass MoM capsule for the total KPI; empty when no valid prior."""
    idx = None
    for i, (p, _s) in enumerate(rows):
        if p == focus_key:
            idx = i
            break
    if idx is None:
        idx = len(rows) - 1
    if idx < 1:
        return ""
    cur_s, prior_s = rows[idx][1], rows[idx - 1][1]
    if not cur_s.get("total_ok") or not prior_s.get("total_ok"):
        return ""
    info = _delta_info(cur_s["total"], prior_s["total"])
    if info is None:
        return ""
    kind, pct = info
    text = t["delta_" + kind].format(pct=pct)
    diff = _to_int(cur_s["total"]) - _to_int(prior_s["total"])
    diff_txt = ("+" if diff > 0 else "-" if diff < 0 else "") + _human(abs(diff), units)
    title = t["delta_title"].format(prior=_human(prior_s["total"], units), diff=diff_txt)
    return (
        f'<div class="m"><span class="delta delta-{kind}" title="{_esc(title)}">'
        f'{_esc(text)}</span></div>'
    )


def _clean_model_name(name):
    text = _CTRL_RE.sub(" ", str(config.pretty_model(name))).strip() or "(unknown)"
    if len(text) > _MODEL_NAME_MAX:
        text = text[: _MODEL_NAME_MAX - 1].rstrip() + "…"
    return text


def _top_model_share(by_model):
    """Aggregate by full model name first, then return (name, tenths_pct) if >= 2 non-zero models."""
    agg = {}
    for name, val in by_model or ():
        key = str(config.pretty_model(name))
        agg[key] = agg.get(key, 0) + _to_int(val)
    nonzero = [(n, v) for n, v in agg.items() if v > 0]
    if len(nonzero) < 2:
        return None
    total = sum(v for _, v in nonzero)
    top_name, top_val = max(nonzero, key=lambda item: (item[1], item[0]))
    tenths = min(1000, _tenths_ratio(top_val, total))
    return top_name, tenths


def _insight_html(t, mode, bar_rows, focus, units):
    """Glass info strip: active-period average + top-model concentration; empty if neither applies."""
    items = []
    active = [_to_int(v) for _, v in (bar_rows or ()) if _to_int(v) > 0]
    avg_tpl = t["insight_avg"].get(mode)
    if len(active) >= 2 and avg_tpl:
        items.append(avg_tpl.format(v=_human(sum(active) // len(active), units)))
    top = _top_model_share(focus.get("by_model"))
    if top is not None:
        name, tenths = top
        items.append(
            t["insight_top_model"].format(
                name=_clean_model_name(name), pct=f"{tenths // 10}.{tenths % 10}%",
            )
        )
    if not items:
        return ""
    spans = '<span class="ins-sep" aria-hidden="true"> · </span>'.join(
        f'<span class="ins-item">{_esc(it)}</span>' for it in items
    )
    return (
        f'\n<section class="insight" role="note" aria-label="{_esc(t["insight_aria"])}" '
        f'title="{_esc(" · ".join(items))}">{spans}</section>\n'
    )


# ---------- 柱状图（周/月）----------

def _svg_bar_chart(
    rows, mode, width=820, height=300, units=TEXT["zh"]["units"],
    no_data="无数据", focus_key=None, peak_label="峰值", aria_label="Bar chart",
):
    """rows: [(period, value)]。标签按 mode 美化；过密则倾斜。描边/填色走 CSS 类，自动随主题。"""
    bars = [(str(l), _safe_value(v)) for l, v in (rows or ())]
    if not bars:
        return f'<p class="hint">{_esc(no_data)}</p>'

    w = int(max(240.0, _safe_pos_dim(width, 820)))
    h_svg = int(max(160.0, _safe_pos_dim(height, 300)))
    vmax = max((v for _, v in bars), default=0) or 1

    # 识别非当前 focus 的全局峰值柱，赋予克制的高亮呼应（focus 即峰值时不冲突）。
    focus_idx = len(bars) - 1
    if focus_key is not None:
        fkey = str(focus_key)
        for idx, (label, _v) in enumerate(bars):
            if label == fkey:
                focus_idx = idx
                break
    peak_idx = None
    if len(bars) >= 2:
        cand_idx, cand_val = max(enumerate(v for _, v in bars), key=lambda item: item[1])
        if cand_val > 0 and cand_idx != focus_idx and bars[focus_idx][1] < cand_val:
            peak_idx = cand_idx

    # 整图锁定单一单位，避免 y 轴混用单位造成歧义（zh：万/亿；en：K/M/B）
    ulabel, udiv = "", 1
    for unit, div in units:
        if vmax >= div:
            ulabel, udiv = unit, div
            break

    def _vf(val):
        safe_v = _safe_value(val)
        if not ulabel:
            return str(int(round(safe_v))) if isinstance(safe_v, float) else str(safe_v)
        try:
            scaled = safe_v / udiv
        except (OverflowError, ZeroDivisionError):
            scaled = float("inf")
        if not math.isfinite(scaled):
            digits = max(0, len(str(int(safe_v // udiv))) - 1)
            return f"1e{digits}{ulabel}"
        if scaled >= 1_000_000:
            return f"{scaled:.1e}{ulabel}"
        return (f"{scaled:.1f}" if scaled < 10 else str(round(scaled))) + ulabel

    label_rows = [(l, v) for l, v in bars]
    formatted_labels = [_fmt_label(l, mode, label_rows) for l, _ in bars]
    max_label_len = max((len(lab) for lab in formatted_labels), default=0)

    n = len(bars)
    pad_l, pad_t, pad_r = 62, 18, 20
    plot_w = max(1.0, w - pad_l - pad_r)
    step = plot_w / n
    # 每根柱都标日期：少→横排，中→斜(-45)，密→竖(-90)，永不抽稀
    ang = 0 if n <= 10 else (-45 if step >= 26 else -90)
    base_pad_b = 42
    plot_h = max(1.0, h_svg - base_pad_b - pad_t)
    if ang == 0:
        pad_b = base_pad_b
    elif ang == -45:
        est_len = min(max_label_len, 18)
        pad_b = max(64, min(116, int(round(12 + est_len * 7.2 * 0.71 + 16))))
        h_svg = int(round(pad_t + plot_h + pad_b))
    else:
        est_len = min(max_label_len, 18)
        pad_b = max(56, min(120, int(round(10 + est_len * 7.2 + 10))))
        h_svg = int(round(pad_t + plot_h + pad_b))
    bw = max(2.0, min(44.0, step * 0.62))

    safe_aria = _esc(aria_label if aria_label else "Bar chart")
    peak_grad = (
        '<linearGradient id="bar-peak-grad" x1="0" y1="0" x2="0" y2="1">'
        '<stop offset="0%" class="bar-peak-top"/>'
        '<stop offset="100%" class="bar-peak-bot"/>'
        '</linearGradient>'
        if peak_idx is not None
        else ""
    )
    parts = [
        f'<svg viewBox="0 0 {w} {h_svg}" class="chart" role="img" '
        f'aria-label="{safe_aria}" '
        'preserveAspectRatio="xMidYMid meet">'
        '<defs><linearGradient id="bar-fill-grad" x1="0" y1="0" x2="0" y2="1">'
        '<stop offset="0%" class="bar-stop-top"/>'
        '<stop offset="100%" class="bar-stop-bot"/>'
        f'</linearGradient>{peak_grad}</defs>'
    ]
    for i in range(5):
        frac = i / 4
        y = pad_t + plot_h * (1 - frac)
        val = (vmax * i) // 4 if isinstance(vmax, int) else vmax * frac
        parts.append(
            f'<line class="grid-line" x1="{pad_l}" y1="{_fmt_num(y)}" '
            f'x2="{w - pad_r}" y2="{_fmt_num(y)}"/>'
        )
        if i > 0:
            parts.append(
                f'<text x="{pad_l - 10}" y="{_fmt_num(y + 3.5)}" text-anchor="end" '
                f'class="tick">{_esc(_vf(val))}</text>'
            )
    parts.append(
        f'<line class="axis" x1="{pad_l}" y1="{_fmt_num(pad_t + plot_h)}" '
        f'x2="{w - pad_r}" y2="{_fmt_num(pad_t + plot_h)}"/>'
    )

    total_bars = _safe_sum(v for _, v in bars)
    for i, ((label, v), lab) in enumerate(zip(bars, formatted_labels)):
        x = pad_l + step * i + (step - bw) / 2
        bh = _safe_ratio(v, vmax) * plot_h
        y = pad_t + plot_h - bh
        bar_frac = _safe_ratio(v, total_bars)
        is_peak = i == peak_idx
        bar_cls = "bar bar-peak" if is_peak else "bar"
        tip_text = f"{_esc(label)}: {_fmt(v)} ({_pct(bar_frac)})"
        if is_peak:
            tip_text += f" · {_esc(peak_label)}"
        parts.append(
            f'<rect class="{bar_cls}" x="{_fmt_num(x)}" y="{_fmt_num(y)}" width="{_fmt_num(bw)}" '
            f'height="{_fmt_num(bh)}" rx="4">'
            f'<title>{tip_text}</title></rect>'
        )
        lx = pad_l + step * i + step / 2
        if ang == 0:
            ly = h_svg - pad_b + 19
            anchor = "middle"
            tr = ""
        elif ang == -45:
            ly = h_svg - pad_b + 12
            anchor = "end"
            tr = f' transform="rotate(-45 {_fmt_num(lx)} {_fmt_num(ly)})"'
        else:
            ly = h_svg - 10
            anchor = "start"
            tr = f' transform="rotate(-90 {_fmt_num(lx)} {_fmt_num(ly)})"'
        parts.append(
            f'<text x="{_fmt_num(lx)}" y="{_fmt_num(ly)}" text-anchor="{anchor}" '
            f'class="xlabel"{tr}>{_esc(lab)}</text>'
        )
    parts.append("</svg>")
    return "".join(parts)


# ---------- 饼图 ----------

def _svg_pie(slices, size=240, units=TEXT["zh"]["units"], aria_label=None):
    """slices: [(label, value)]。分片描边 / 中心孔走 CSS 类，随主题。"""
    s = _safe_pos_dim(size, 240)
    s = max(120.0, s)
    cx, cy, r = s / 2, s / 2, s / 2 - 10
    hole_r = r * 0.58

    clean = [(str(label), _safe_value(v)) for label, v in (slices or ())]
    total = _safe_sum(v for _, v in clean)
    if total <= 0:
        pie_aria = f"{_esc(aria_label)}: 0 tokens" if aria_label else "0 TOKENS"
        return (
            f'<svg viewBox="0 0 {s:.0f} {s:.0f}" class="pie" role="img" aria-label="{pie_aria}">'
            f'<circle class="pie-empty" cx="{_fmt_num(cx)}" cy="{_fmt_num(cy)}" r="{_fmt_num(r)}"/>'
            f'<circle class="pie-hole" cx="{_fmt_num(cx)}" cy="{_fmt_num(cy)}" r="{_fmt_num(hole_r)}"/>'
            f'<text x="{_fmt_num(cx)}" y="{_fmt_num(cy - 2)}" text-anchor="middle" class="pie-center">0</text>'
            f'<text x="{_fmt_num(cx)}" y="{_fmt_num(cy + 16)}" text-anchor="middle" class="pie-sub">TOKENS</text>'
            '</svg>'
        )

    angle = -math.pi / 2
    pie_aria = (
        f"{_esc(aria_label)}: {_esc(_human(total, units))} tokens"
        if aria_label
        else f"{_esc(_human(total, units))} TOKENS"
    )
    parts = [
        f'<svg viewBox="0 0 {s:.0f} {s:.0f}" class="pie" role="img" '
        f'aria-label="{pie_aria}">'
    ]
    for i, (label, v) in enumerate(clean):
        frac = _safe_ratio(v, total)
        if frac <= 0:
            continue
        a0 = angle
        a1 = angle + frac * 2 * math.pi
        color = SERIES[i % len(SERIES)]
        tip = f"{_esc(label)}: {_fmt(v)} ({_pct(frac)})"
        if frac >= 0.999:
            parts.append(
                f'<circle class="slice" cx="{_fmt_num(cx)}" cy="{_fmt_num(cy)}" r="{_fmt_num(r)}" '
                f'fill="{color}"><title>{tip}</title></circle>'
            )
        else:
            large = 1 if frac > 0.5 else 0
            x0, y0 = cx + r * math.cos(a0), cy + r * math.sin(a0)
            x1, y1 = cx + r * math.cos(a1), cy + r * math.sin(a1)
            if not all(math.isfinite(coord) for coord in (x0, y0, x1, y1)):
                continue
            d = (
                f"M{_fmt_num(cx)} {_fmt_num(cy)}L{_fmt_num(x0, 2)} {_fmt_num(y0, 2)}"
                f"A{_fmt_num(r, 2)} {_fmt_num(r, 2)} 0 {large} 1 {_fmt_num(x1, 2)} {_fmt_num(y1, 2)}Z"
            )
            parts.append(
                f'<path class="slice" d="{d}" fill="{color}">'
                f'<title>{tip}</title></path>'
            )
        angle = a1
    parts.append(f'<circle class="pie-hole" cx="{_fmt_num(cx)}" cy="{_fmt_num(cy)}" r="{_fmt_num(hole_r)}"/>')
    parts.append(
        f'<text x="{_fmt_num(cx)}" y="{_fmt_num(cy - 2)}" text-anchor="middle" '
        f'class="pie-center">{_esc(_human(total, units))}</text>'
    )
    parts.append(
        f'<text x="{_fmt_num(cx)}" y="{_fmt_num(cy + 16)}" text-anchor="middle" '
        f'class="pie-sub">TOKENS</text>'
    )
    parts.append("</svg>")
    return "".join(parts)


# ---------- 组装 ----------

_LIGHT_VARS = """
  --bg:#edf1f7;
  --bg-glow-a:rgba(47,111,237,.11);
  --bg-glow-b:rgba(43,159,130,.085);
  --bg-glow-c:rgba(117,100,223,.065);
  --glass:rgba(255,255,255,.72);
  --glass-strong:rgba(255,255,255,.84);
  --glass-pill:rgba(255,255,255,.70);
  --glass-tile:rgba(255,255,255,.58);
  --glass-border:rgba(255,255,255,.80);
  --pill-sheen:rgba(255,255,255,.55);
  --edge-line:rgba(29,29,31,.08);
  --edge-strong:rgba(29,29,31,.16);
  --panel-solid:#fafbfd;
  --ink:#1d1d1f;
  --dim:#515661;
  --faint:#636975;
  --accent:#005fc4;
  --accent-2:#3b7cf0;
  --cache-dot:#2b9f82;
  --cache-fill:linear-gradient(90deg,#007affcc,#32ade6d1);
  --peak-bg:rgba(0,95,196,.08);
  --peak-border:rgba(0,95,196,.18);
  --peak-top:#f0a83a;
  --peak-bot:#c97612;
  --bar-top:#4c89f5;
  --bar-bot:#1f5fd1;
  --hover-bg:rgba(29,29,31,.04);
  --track:rgba(29,29,31,.085);
  --track-shadow:inset 0 1px 2px rgba(15,23,42,.08);
  --shadow-card:inset 0 1px 0 rgba(255,255,255,.92),0 1px 2px rgba(15,23,42,.04),0 12px 32px rgba(15,23,42,.06);
  --shadow-kpi:inset 0 1px 0 rgba(255,255,255,.95),0 1px 2px rgba(15,23,42,.03),0 6px 20px rgba(15,23,42,.05);
  --shadow-pill:inset 0 1px 0 rgba(255,255,255,.96),inset 0 -1px 0 rgba(255,255,255,.32),0 1px 2px rgba(15,23,42,.05),0 6px 18px rgba(15,23,42,.07);
  --l0:rgba(29,29,31,.065);
  --l1:#d5e4ff; --l1-ink:#14366b;
  --l2:#3a7ae0; --l2-ink:#fff;
  --l3:#1d5bc6;
  --l4:#0e419c; --l4-ink:#fff;
  --hm-num:#555c68;
  --delta-up-ink:#005fc4; --delta-up-bg:rgba(0,95,196,.09); --delta-up-bd:rgba(0,95,196,.20);
  --delta-down-ink:#9a5200; --delta-down-bg:rgba(212,133,31,.12); --delta-down-bd:rgba(154,82,0,.24);
  --delta-flat-ink:#515661; --delta-flat-bg:rgba(29,29,31,.05); --delta-flat-bd:rgba(29,29,31,.12);
  color-scheme:light;
"""

_DARK_VARS = """
  --bg:#090b10;
  --bg-glow-a:rgba(66,133,244,.16);
  --bg-glow-b:rgba(43,159,130,.10);
  --bg-glow-c:rgba(117,100,223,.10);
  --glass:rgba(26,29,38,.66);
  --glass-strong:rgba(32,36,46,.76);
  --glass-pill:rgba(38,43,56,.64);
  --glass-tile:rgba(255,255,255,.045);
  --glass-border:rgba(255,255,255,.12);
  --pill-sheen:rgba(255,255,255,.10);
  --edge-line:rgba(255,255,255,.08);
  --edge-strong:rgba(255,255,255,.20);
  --panel-solid:#171a22;
  --ink:#f5f5f7;
  --dim:#a6abb6;
  --faint:#8c929f;
  --accent:#6ea8ff;
  --accent-2:#5b96f5;
  --cache-dot:#4cc9a6;
  --cache-fill:linear-gradient(90deg,#64b5ffe0,#4cd1e0d9);
  --peak-bg:rgba(110,168,255,.12);
  --peak-border:rgba(110,168,255,.26);
  --peak-top:#ffbe5c;
  --peak-bot:#d9841b;
  --bar-top:#7db3ff;
  --bar-bot:#3b74d6;
  --hover-bg:rgba(255,255,255,.055);
  --track:rgba(255,255,255,.11);
  --track-shadow:inset 0 1px 2px rgba(0,0,0,.38);
  --shadow-card:inset 0 1px 0 rgba(255,255,255,.10),0 1px 2px rgba(0,0,0,.32),0 16px 40px rgba(0,0,0,.42);
  --shadow-kpi:inset 0 1px 0 rgba(255,255,255,.11),0 1px 2px rgba(0,0,0,.28),0 8px 24px rgba(0,0,0,.36);
  --shadow-pill:inset 0 1px 0 rgba(255,255,255,.18),inset 0 -1px 0 rgba(255,255,255,.04),0 1px 2px rgba(0,0,0,.34),0 8px 22px rgba(0,0,0,.38);
  --l0:rgba(255,255,255,.065);
  --l1:#1e3557; --l1-ink:#c9e0ff;
  --l2:#2a5596; --l2-ink:#f2f7ff;
  --l3:#356ec9;
  --l4:#69a3ff; --l4-ink:#071326;
  --hm-num:#939aa8;
  --delta-up-ink:#8fbcff; --delta-up-bg:rgba(110,168,255,.14); --delta-up-bd:rgba(110,168,255,.30);
  --delta-down-ink:#f3b46a; --delta-down-bg:rgba(243,180,106,.13); --delta-down-bd:rgba(243,180,106,.30);
  --delta-flat-ink:#a6abb6; --delta-flat-bg:rgba(255,255,255,.06); --delta-flat-bd:rgba(255,255,255,.14);
  color-scheme:dark;
"""

_HC_LIGHT = (
    "--ink:#000;--dim:#1f2328;--faint:#374151;"
    "--edge-line:rgba(0,0,0,.38);--edge-strong:rgba(0,0,0,.64);--accent:#003d99;"
)
_HC_DARK = (
    "--ink:#fff;--dim:#e2e6ee;--faint:#c5cbd6;"
    "--edge-line:rgba(255,255,255,.42);--edge-strong:rgba(255,255,255,.68);--accent:#8ec0ff;"
)

_TOGGLE_SEL = (
    ":root:has(#tokens-theme-toggle:checked),"
    ".theme-toggle-input:checked ~ .wrap,"
    ".theme-toggle-input:checked ~ .page-bg"
)

_STYLE_RAW = (
    ":root{\n"
    '  --font:-apple-system,BlinkMacSystemFont,"SF Pro Text","SF Pro Display","PingFang SC","Hiragino Sans GB","Helvetica Neue",system-ui,sans-serif;\n'
    "  --radius-card:22px;\n"
    "  --radius-kpi:18px;\n"
    "  --l3-ink:#fff;\n"
    + _LIGHT_VARS
    + "}\n"
    ".theme-opt-dark{display:inline-flex}\n"
    ".theme-opt-light{display:none}\n"
    ":root:has(#tokens-theme-toggle:checked),\n"
    ".theme-toggle-input:checked ~ .wrap,\n"
    ".theme-toggle-input:checked ~ .page-bg{\n"
    + _DARK_VARS
    + "}\n"
    ".theme-toggle-input:checked ~ .wrap .theme-opt-dark{display:none}\n"
    ".theme-toggle-input:checked ~ .wrap .theme-opt-light{display:inline-flex}\n"
    "@media (prefers-color-scheme: dark){\n"
    "  :root{\n"
    + _DARK_VARS
    + "  }\n"
    "  .theme-opt-dark{display:none}\n"
    "  .theme-opt-light{display:inline-flex}\n"
    "  :root:has(#tokens-theme-toggle:checked),\n"
    "  .theme-toggle-input:checked ~ .wrap,\n"
    "  .theme-toggle-input:checked ~ .page-bg{\n"
    + _LIGHT_VARS
    + "  }\n"
    "  .theme-toggle-input:checked ~ .wrap .theme-opt-dark{display:inline-flex}\n"
    "  .theme-toggle-input:checked ~ .wrap .theme-opt-light{display:none}\n"
    "}\n"
    + """
*,*::before,*::after{box-sizing:border-box}
html{-webkit-text-size-adjust:100%}
body{
  margin:0;
  min-height:100vh;
  background:var(--bg);
  color:var(--ink);
  font:14px/1.55 var(--font);
  padding:32px 20px 60px;
  -webkit-font-smoothing:antialiased;
  -moz-osx-font-smoothing:grayscale;
  transition:background-color .28s ease,color .24s ease;
}
.page-bg{
  position:fixed;
  inset:0;
  z-index:-1;
  pointer-events:none;
  background:
    radial-gradient(900px 520px at 14% -8%,var(--bg-glow-a),transparent 62%),
    radial-gradient(760px 460px at 88% 2%,var(--bg-glow-b),transparent 58%),
    radial-gradient(820px 520px at 56% 108%,var(--bg-glow-c),transparent 64%),
    var(--bg);
  transition:background-color .28s ease;
}
.theme-toggle-input{
  position:fixed;
  width:1px;
  height:1px;
  padding:0;
  margin:-1px;
  overflow:hidden;
  clip:rect(0,0,0,0);
  clip-path:inset(50%);
  white-space:nowrap;
  border:0;
  opacity:0;
}
.skip-link{
  position:fixed;
  top:10px;
  left:10px;
  z-index:99;
  padding:7px 12px;
  border-radius:999px;
  font-size:12px;
  font-weight:600;
  color:var(--ink);
  background:var(--panel-solid);
  border:1.5px solid var(--accent);
  text-decoration:none;
  transform:translateY(-160%);
}
.skip-link:focus-visible{transform:translateY(0);outline:2px solid var(--accent);outline-offset:2px}
.wrap{
  max-width:1060px;
  margin:0 auto;
  display:flex;
  flex-direction:column;
  gap:16px;
  color:var(--ink);
  transition:color .24s ease;
}
.hero{
  padding:6px 4px 4px;
  display:flex;
  align-items:flex-start;
  justify-content:space-between;
  gap:12px 16px;
}
.hero-copy{min-width:0;flex:1 1 auto}
.theme-pill{
  display:inline-flex;
  align-items:center;
  gap:6px;
  flex:0 0 auto;
  align-self:flex-start;
  margin-top:2px;
  padding:7px 13px;
  border-radius:999px;
  font-size:12px;
  font-weight:600;
  letter-spacing:.01em;
  line-height:1;
  color:var(--ink);
  background-color:var(--glass-pill);
  background-image:linear-gradient(180deg,var(--pill-sheen),transparent 62%);
  border:1px solid var(--edge-line);
  box-shadow:var(--shadow-pill);
  cursor:pointer;
  user-select:none;
  -webkit-user-select:none;
  white-space:nowrap;
  transition:background-color .24s ease,border-color .2s ease,color .24s ease,box-shadow .24s ease,transform .16s ease;
}
.theme-pill:hover{
  background-color:var(--glass-strong);
  border-color:var(--edge-strong);
  transform:translateY(-1px);
}
.theme-pill:active{transform:scale(.97)}
.theme-toggle-input:focus-visible ~ .wrap .theme-pill{
  outline:2px solid var(--accent);
  outline-offset:2px;
}
.theme-opt{align-items:center;gap:6px}
.theme-icon{width:14px;height:14px;flex:0 0 auto;display:block}
h1{
  font-size:clamp(22px,3.2vw,28px);
  line-height:1.2;
  margin:0;
  font-weight:700;
  letter-spacing:-.02em;
  overflow-wrap:anywhere;
}
.sub{
  color:var(--dim);
  font-size:12.5px;
  margin-top:8px;
  line-height:1.5;
  overflow-wrap:anywhere;
}
.kpis{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:14px}
.kpis.kpis-4{grid-template-columns:repeat(4,minmax(0,1fr))}
.kpi{
  background:var(--glass-strong);
  border:1px solid var(--edge-line);
  border-radius:var(--radius-kpi);
  padding:18px 20px;
  box-shadow:var(--shadow-kpi);
  min-width:0;
  position:relative;
  overflow:hidden;
  transition:background-color .26s ease,border-color .24s ease,box-shadow .26s ease;
}
@supports ((-webkit-backdrop-filter:blur(1px)) or (backdrop-filter:blur(1px))){
  .kpi,.card,.theme-pill,.insight,.legend-more summary,.table-more summary{
    -webkit-backdrop-filter:blur(22px) saturate(170%);
    backdrop-filter:blur(22px) saturate(170%);
    border-color:var(--glass-border);
  }
}
.kpi .l{
  color:var(--dim);
  font-size:12px;
  font-weight:500;
  letter-spacing:.01em;
  display:flex;
  align-items:center;
  gap:7px;
  overflow-wrap:anywhere;
}
.kpi .l::before{
  content:"";
  width:6px;
  height:6px;
  border-radius:999px;
  background:var(--accent-2);
  flex:0 0 auto;
  opacity:.85;
}
.kpi.kpi-cache .l::before{background:var(--cache-dot)}
.kpi .v,.kpi .m,.delta,.insight,.peak-pill,.tick,.xlabel,.pie-center,.leg-row em,.hm-sub,.hm-cell,td.num,th.num{font-variant-numeric:tabular-nums}
.kpi .v{
  font-size:clamp(24px,3.2vw,30px);
  font-weight:700;
  line-height:1.12;
  letter-spacing:-.025em;
  margin-top:10px;
  overflow-wrap:anywhere;
}
.kpi .m{
  color:var(--faint);
  font-size:11.5px;
  margin-top:5px;
  line-height:1.3;
  overflow-wrap:anywhere;
}
.kpi .m:has(.delta){margin-top:8px}
.delta{
  display:inline-flex;
  align-items:center;
  max-width:100%;
  padding:3px 10px;
  border-radius:999px;
  font-size:11.5px;
  font-weight:600;
  line-height:1.3;
  letter-spacing:.01em;
  overflow-wrap:anywhere;
  color:var(--delta-flat-ink);
  background-color:var(--delta-flat-bg);
  background-image:linear-gradient(180deg,var(--pill-sheen),transparent 70%);
  border:1px solid var(--delta-flat-bd);
  box-shadow:inset 0 1px 0 var(--pill-sheen);
}
.delta-up{color:var(--delta-up-ink);background-color:var(--delta-up-bg);border-color:var(--delta-up-bd)}
.delta-down{color:var(--delta-down-ink);background-color:var(--delta-down-bg);border-color:var(--delta-down-bd)}
.insight{
  display:flex;
  flex-wrap:wrap;
  align-items:baseline;
  gap:4px 0;
  min-width:0;
  padding:11px 18px;
  border-radius:16px;
  font-size:12.5px;
  font-weight:500;
  color:var(--dim);
  background:var(--glass-tile);
  border:1px solid var(--edge-line);
  box-shadow:var(--shadow-kpi);
  transition:background-color .26s ease,border-color .24s ease,box-shadow .26s ease;
}
.ins-item{min-width:0;max-width:100%;overflow-wrap:anywhere;color:var(--ink)}
.ins-sep{color:var(--faint);white-space:pre}
.card{
  background:var(--glass);
  border:1px solid var(--edge-line);
  border-radius:var(--radius-card);
  padding:20px 22px;
  box-shadow:var(--shadow-card);
  min-width:0;
  transition:background-color .26s ease,border-color .24s ease,box-shadow .26s ease;
}
.card h2{
  font-size:12px;
  color:var(--dim);
  margin:0 0 14px;
  font-weight:600;
  letter-spacing:.04em;
  text-transform:uppercase;
}
.card-head{
  display:flex;
  align-items:center;
  justify-content:space-between;
  gap:10px;
  flex-wrap:wrap;
  margin:0 0 14px;
}
.card-head h2{margin:0}
.peak-pill{
  display:inline-flex;
  align-items:center;
  gap:6px;
  padding:4px 10px;
  border-radius:999px;
  font-size:11.5px;
  font-weight:600;
  color:var(--accent);
  background:var(--peak-bg);
  border:1px solid var(--peak-border);
  max-width:100%;
  overflow-wrap:anywhere;
  line-height:1.3;
}
.peak-pill::before{
  content:"";
  width:5px;
  height:5px;
  border-radius:999px;
  background:var(--accent);
  flex:0 0 auto;
}
.grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:16px}
.chart,.pie{width:100%;height:auto;display:block}
.pie{max-width:224px;margin:4px auto 0}
.grid-line{stroke:var(--edge-line);stroke-width:1}
.axis{stroke:var(--edge-strong);stroke-width:1}
.bar-stop-top{stop-color:var(--bar-top)}
.bar-stop-bot{stop-color:var(--bar-bot)}
.bar-peak-top{stop-color:var(--peak-top)}
.bar-peak-bot{stop-color:var(--peak-bot)}
.bar{
  fill:url(#bar-fill-grad);
  transition:filter .18s ease,opacity .18s ease;
}
.bar.bar-peak{
  fill:url(#bar-peak-grad);
  stroke:var(--delta-down-bd);
  stroke-width:1;
}
.bar:hover{filter:brightness(1.12);opacity:.96}
.tick{fill:var(--faint);font-size:10.5px}
.xlabel{fill:var(--dim);font-size:10.5px}
.slice{
  stroke:var(--panel-solid);
  stroke-width:2;
  stroke-linejoin:round;
  transition:filter .18s ease,opacity .18s ease,stroke .24s ease;
}
.slice:hover{filter:brightness(1.10);opacity:.95}
.chart:has(.bar:hover) .bar:not(:hover),
.pie:has(.slice:hover) .slice:not(:hover){opacity:.72}
.pie-empty{fill:none;stroke:var(--track);stroke-width:26}
.pie-hole{fill:var(--panel-solid);transition:fill .24s ease}
.pie-center{fill:var(--ink);font-size:19px;font-weight:700;letter-spacing:-.02em}
.pie-sub{fill:var(--dim);font-size:10px;font-weight:600;letter-spacing:.08em}
.legend{list-style:none;padding:0;margin:16px 0 0;display:grid;grid-template-columns:1fr;gap:4px}
.legend li{
  min-width:0;
  padding:5px 8px;
  border-radius:10px;
  transition:background-color .18s ease;
}
.legend li:hover{background:var(--hover-bg)}
.leg-row{display:flex;align-items:center;gap:8px;font-size:12.5px;color:var(--ink);min-width:0}
.leg-name{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.leg-row em{
  color:var(--dim);
  font-style:normal;
  margin-left:auto;
  padding-left:10px;
  white-space:nowrap;
  font-size:12px;
}
.legend-more{margin-top:8px}
.table-more{margin-top:12px}
.legend-more summary,.table-more summary{
  display:inline-flex;
  align-items:center;
  gap:6px;
  max-width:100%;
  padding:5px 12px;
  border-radius:999px;
  font-size:11.5px;
  font-weight:600;
  line-height:1.3;
  color:var(--dim);
  background-color:var(--glass-pill);
  background-image:linear-gradient(180deg,var(--pill-sheen),transparent 70%);
  border:1px solid var(--edge-line);
  box-shadow:inset 0 1px 0 var(--pill-sheen);
  cursor:pointer;
  list-style:none;
  user-select:none;
  -webkit-user-select:none;
  overflow-wrap:anywhere;
  transition:color .18s ease,background-color .2s ease,border-color .2s ease;
}
.legend-more summary::-webkit-details-marker,.table-more summary::-webkit-details-marker{display:none}
.legend-more summary::before,.table-more summary::before{content:"+";font-size:12px;font-weight:700;line-height:1;color:var(--accent)}
.legend-more[open] summary::before,.table-more[open] summary::before{content:"−"}
.legend-more summary:hover,.table-more summary:hover{color:var(--ink);background-color:var(--glass-strong);border-color:var(--edge-strong)}
.legend-more summary:focus-visible,.table-more summary:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
.legend-more .legend-rest,.table-more .table-scroll{margin-top:8px}
.dot{display:inline-block;width:9px;height:9px;border-radius:3px;flex:0 0 auto}
.share-track{
  width:100%;
  max-width:100%;
  height:6px;
  border-radius:999px;
  background:var(--track);
  box-shadow:var(--track-shadow);
  overflow:hidden;
  margin-top:6px;
}
.share-fill{
  display:block;
  height:100%;
  max-width:100%;
  border-radius:999px;
  background-image:linear-gradient(180deg,rgba(255,255,255,.34),rgba(255,255,255,0) 70%);
  box-shadow:inset 0 1px 0 rgba(255,255,255,.38);
  transition:width .3s ease,filter .18s ease;
}
.legend li:hover .share-fill{filter:brightness(1.08)}
.cache-track{
  width:100%;
  max-width:100%;
  height:4px;
  border-radius:999px;
  background:var(--track);
  box-shadow:var(--track-shadow);
  overflow:hidden;
  margin-top:8px;
}
.cache-fill{
  display:block;
  height:100%;
  max-width:100%;
  border-radius:999px;
  background:var(--cache-fill);
  box-shadow:inset 0 1px 0 rgba(255,255,255,.42);
  transition:width .3s ease;
}
.hm-wrap{display:flex;flex-direction:column;gap:20px}
.hm-head{display:flex;align-items:baseline;justify-content:space-between;gap:10px;margin-bottom:9px}
.hm-month{font-size:13.5px;font-weight:700}
.hm-sub{font-size:11.5px;color:var(--dim)}
.hm-grid{display:grid;grid-template-columns:repeat(7,minmax(28px,34px));gap:4px;max-width:100%;overflow-x:auto}
.hm-wd{font-size:10.5px;color:var(--dim);text-align:center;padding-bottom:3px}
.hm-cell{
  height:28px;
  border-radius:7px;
  display:grid;
  place-items:center;
  font-size:10.5px;
  color:var(--hm-num);
  background:var(--l0);
}
.hm-cell.l1{background:var(--l1);color:var(--l1-ink)}
.hm-cell.l2{background:var(--l2);color:var(--l2-ink)}
.hm-cell.l3{background:var(--l3);color:var(--l3-ink)}
.hm-cell.l4{background:var(--l4);color:var(--l4-ink);box-shadow:inset 0 0 0 1px rgba(255,255,255,.22)}
.hm-legend{display:flex;align-items:center;flex-wrap:wrap;gap:6px;margin-top:14px;font-size:11.5px;color:var(--dim)}
.hm-legend .sw{width:14px;height:14px;border-radius:4px}
.table-scroll{
  width:100%;
  overflow-x:auto;
  -webkit-overflow-scrolling:touch;
  margin:0 -4px;
  padding:0 4px;
}
table{width:100%;border-collapse:collapse;font-size:13px;min-width:460px}
th,td{padding:10px 12px;text-align:left;border-bottom:1px solid var(--edge-line);white-space:nowrap}
th{color:var(--dim);font-weight:600;font-size:11.5px;letter-spacing:.02em}
tbody tr:last-child td{border-bottom:none}
tbody tr:hover{background:var(--hover-bg)}
td.num,th.num{text-align:right}
tr.now td{color:var(--accent);font-weight:600;background:var(--hover-bg)}
.hint{color:var(--dim);font-size:12.5px;text-align:center;padding:24px 12px;margin:0}
footer{color:var(--faint);font-size:11.5px;text-align:center;padding:6px 4px 0;overflow-wrap:anywhere}
footer b{color:var(--dim);font-weight:600}
a{color:var(--accent)}
@media (max-width:760px){
  .grid{grid-template-columns:1fr}
  .kpis.kpis-4{grid-template-columns:repeat(2,minmax(0,1fr))}
}
@media (max-width:640px){
  body{padding:20px 14px 44px}
  .wrap{gap:12px}
  .hero{flex-wrap:wrap;gap:10px 12px}
  .theme-pill{padding:6px 11px;font-size:11.5px}
  .kpis,.kpis.kpis-4{grid-template-columns:1fr;gap:10px}
  .kpi{padding:14px 16px}
  .insight{padding:10px 14px;border-radius:14px;flex-direction:column;align-items:flex-start;gap:3px}
  .ins-sep{display:none}
  .kpi .v{margin-top:6px}
  .card{padding:16px 16px;border-radius:18px}
  .legend li{padding:5px 4px}
  th,td{padding:8px 10px}
}
@media (prefers-reduced-motion:reduce){
  html{scroll-behavior:auto!important}
  *{transition:none!important;animation:none!important}
  .theme-pill:hover,.theme-pill:active{transform:none}
}
@media (prefers-reduced-transparency: reduce){
  .page-bg{background:var(--bg)}
  .kpi,.card,.theme-pill,.insight,.legend-more summary,.table-more summary{
    background-color:var(--panel-solid);background-image:none;
    border-color:var(--edge-strong);-webkit-backdrop-filter:none;backdrop-filter:none;
  }
  .delta{background-image:none}
}
"""
    + "@media (prefers-contrast: more){\n"
    + f"  :root{{{_HC_LIGHT}}}\n"
    + f"  {_TOGGLE_SEL}{{{_HC_DARK}}}\n"
    + "  @media (prefers-color-scheme: dark){\n"
    + f"    :root{{{_HC_DARK}}}\n"
    + f"    {_TOGGLE_SEL}{{{_HC_LIGHT}}}\n"
    + "  }\n"
    + "  .kpi,.card,.insight,.theme-pill{border-width:1.5px;border-color:var(--edge-strong)}\n"
    + "  .delta{border-width:1.5px}\n"
    + "  .peak-pill{border-color:var(--accent)}\n"
    + "  .bar.bar-peak{stroke:var(--ink);stroke-width:1.5}\n"
    + "  .tick,.xlabel{fill:var(--ink)}\n"
    + "  .theme-toggle-input:focus-visible ~ .wrap .theme-pill,"
      ".legend-more summary:focus-visible,.table-more summary:focus-visible,"
      ".skip-link:focus-visible{outline:3px solid var(--accent);outline-offset:2px}\n"
    + "}\n"
    + """@page{margin:14mm}
@media print{
  :root,
  :root:has(#tokens-theme-toggle:checked),
  .theme-toggle-input:checked ~ .wrap,
  .theme-toggle-input:checked ~ .page-bg{
    --bg:#fff;
    --panel-solid:#fff;
    --ink:#111827;
    --dim:#374151;
    --faint:#4b5563;
    --accent:#0b4ea2;
    --accent-2:#1d5bc6;
    --cache-dot:#1f7a63;
    --cache-fill:#0b4ea2;
    --peak-bg:#f0f5fc;
    --peak-border:#b7cceb;
    --peak-top:#b4690e;
    --peak-bot:#8a4a00;
    --bar-top:#2f6fed;
    --bar-bot:#1b4ea8;
    --edge-line:#d0d7de;
    --edge-strong:#9ca3af;
    --hover-bg:#f3f4f6;
    --track:#e5e7eb;
    --track-shadow:none;
    --l0:#f3f4f6;
    --l1:#d5e4ff; --l1-ink:#14366b;
    --l2:#3a7ae0; --l2-ink:#fff;
    --l3:#1d5bc6; --l3-ink:#fff;
    --l4:#0e419c; --l4-ink:#fff;
    --hm-num:#374151;
    --delta-up-ink:#0b4ea2; --delta-up-bg:#f0f5fc; --delta-up-bd:#b7cceb;
    --delta-down-ink:#8a4a00; --delta-down-bg:#fdf3e4; --delta-down-bd:#e6c28f;
    --delta-flat-ink:#374151; --delta-flat-bg:#f3f4f6; --delta-flat-bd:#d0d7de;
    color-scheme:light;
  }
  .theme-toggle-input,.theme-pill,.page-bg{display:none!important}
  .skip-link{display:none!important}
  body,.wrap,.card,.kpi,.insight,.bar,.slice,.pie-hole,.share-fill,.cache-fill{transition:none!important}
  body{
    background:#fff!important;
    background-image:none!important;
    color:#111827!important;
    padding:0;
    min-height:0;
    -webkit-print-color-adjust:exact;
    print-color-adjust:exact;
  }
  .wrap{max-width:none;gap:12px;color:#111827!important}
  .hero{padding:0 0 2px;break-inside:avoid;page-break-inside:avoid}
  h1,h2{break-after:avoid;page-break-after:avoid}
  svg{max-width:100%}
  .kpis{grid-template-columns:repeat(3,minmax(0,1fr));gap:10px}
  .kpis.kpis-4{grid-template-columns:repeat(4,minmax(0,1fr))}
  .grid{grid-template-columns:repeat(2,minmax(0,1fr));gap:12px}
  .card,.kpi,.insight{
    box-shadow:none;
    -webkit-backdrop-filter:none;
    backdrop-filter:none;
    background:#fff;
    border-color:#d0d7de;
    border-radius:10px;
    padding:14px 16px;
    break-inside:avoid;
    page-break-inside:avoid;
  }
  .insight{padding:8px 14px;border-radius:10px;color:#374151}
  .ins-item{color:#111827}
  .delta{background-image:none;box-shadow:none}
  .peak-pill,.delta{break-inside:avoid;page-break-inside:avoid}
  .share-track,.share-fill,.cache-track,.cache-fill{box-shadow:none}
  .share-fill{background-image:none}
  .legend-more summary,.table-more summary{box-shadow:none;background-image:none;border-color:#d0d7de;color:#374151;-webkit-backdrop-filter:none;backdrop-filter:none}
  @supports selector(::details-content){
    .legend-more::details-content{content-visibility:visible!important;display:block!important}
    .table-more::details-content{content-visibility:visible!important;display:block!important}
    .legend-more summary{display:none}
    .table-more summary{display:none}
  }
  .card.details-long{break-inside:auto;page-break-inside:auto}
  .chart,.pie{break-inside:avoid;page-break-inside:avoid}
  .table-scroll{overflow:visible;margin:0;padding:0}
  table{min-width:0;width:100%;font-size:11.5px}
  thead{display:table-header-group}
  tr{break-inside:avoid;page-break-inside:avoid}
  th,td{white-space:normal;padding:6px 8px;border-bottom-color:#d0d7de}
  tr.now td{background:#f0f5fc}
  .pie{max-width:190px}
  footer{color:#4b5563;padding-top:4px}
}
"""
)

_STYLE = _compact_css(_STYLE_RAW)


_MOON_SVG = (
    '<svg class="theme-icon" viewBox="0 0 16 16" width="14" height="14" '
    'fill="none" stroke="currentColor" stroke-width="1.5" '
    'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
    '<path d="M13.2 10.1A5.5 5.5 0 0 1 5.9 2.8a5.5 5.5 0 1 0 7.3 7.3Z"/>'
    '</svg>'
)

_SUN_SVG = (
    '<svg class="theme-icon" viewBox="0 0 16 16" width="14" height="14" '
    'fill="none" stroke="currentColor" stroke-width="1.5" '
    'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
    '<circle cx="8" cy="8" r="2.8"/>'
    '<path d="M8 1.6v1.5M8 12.9v1.5M1.6 8h1.5M12.9 8h1.5'
    'M3.5 3.5l1.1 1.1M11.4 11.4l1.1 1.1M12.5 3.5l-1.1 1.1M4.6 11.4l-1.1 1.1"/>'
    '</svg>'
)


def _legend_item_html(i, label, value, total_value, label_fn):
    col = SERIES[i % len(SERIES)]
    val = _safe_value(value)
    frac = _safe_ratio(val, total_value)
    pct_width = max(0.0, min(100.0, frac * 100.0))
    return (
        f'<li>'
        f'<div class="leg-row">'
        f'<span class="dot" style="background:{col}"></span>'
        f'<span class="leg-name">{_esc(label_fn(label))}</span>'
        f'<em>{_fmt(val)} · {_pct(frac)}</em>'
        f'</div>'
        f'<div class="share-track" aria-hidden="true">'
        f'<span class="share-fill" style="width:{pct_width:.1f}%;background-color:{col}"></span>'
        f'</div>'
        f'</li>'
    )


def _legend_html(slices, total_value, label_fn, no_data, more_label=None):
    if not slices:
        return f'<p class="hint">{_esc(no_data)}</p>'
    items = [
        _legend_item_html(i, label, value, total_value, label_fn)
        for i, (label, value) in enumerate(slices)
    ]
    head = f'<ul class="legend">{"".join(items[:_LEGEND_LIMIT])}</ul>'
    rest = items[_LEGEND_LIMIT:]
    if not rest:
        return head
    tpl = more_label if more_label is not None else TEXT["zh"]["legend_more"]
    summary = _esc(tpl.format(n=len(rest)))
    return (
        f'{head}'
        f'<details class="legend-more">'
        f'<summary>{summary}</summary>'
        f'<ul class="legend legend-rest">{"".join(rest)}</ul>'
        f'</details>'
    )


def _details_table_html(table_rows, thead_html, no_data, colspan, more_label=None):
    """Render breakdown table; fold rows beyond the most recent _TABLE_LIMIT into <details>."""
    rows = list(table_rows or ())
    if not rows:
        tbody_html = f'<tr><td colspan="{colspan}" class="hint">{_esc(no_data)}</td></tr>'
        return f'<div class="table-scroll"><table>{thead_html}<tbody>{tbody_html}</tbody></table></div>', False
    if len(rows) <= _TABLE_LIMIT:
        return (
            f'<div class="table-scroll"><table>{thead_html}'
            f'<tbody>{"".join(rows)}</tbody></table></div>',
            False,
        )
    recent = rows[-_TABLE_LIMIT:]
    earlier = rows[:-_TABLE_LIMIT]
    tpl = more_label if more_label is not None else TEXT["zh"]["table_more"]
    summary = _esc(tpl.format(n=len(earlier)))
    return (
        f'<div class="table-scroll"><table>{thead_html}'
        f'<tbody>{"".join(recent)}</tbody></table></div>'
        f'<details class="table-more">'
        f'<summary>{summary}</summary>'
        f'<div class="table-scroll"><table>{thead_html}'
        f'<tbody>{"".join(earlier)}</tbody></table></div>'
        f'</details>',
        True,
    )


def write_report(mode, rows, focus_date, focus_label, all_sources, lang="zh", discovery=None):
    """rows: [(period, summarize)]; all_sources: 本次扫描命中的 source 列表。"""
    t = TEXT.get(lang, TEXT["zh"])
    clean_rows = _normalize_rows(rows)
    focus_key = str(focus_date)
    focus = None
    for p, s in clean_rows:
        if p == focus_key:
            focus = s
            break
    if focus is None:
        focus = clean_rows[-1][1] if clean_rows else {
            "total": 0, "by_model": [], "by_source": [], "calls": 0,
            "cache_read_share": None, "total_ok": False,
        }

    bar_rows = [(p, s2["total"]) for p, s2 in clean_rows]
    peak = _peak_period(bar_rows)
    if peak is not None:
        peak_period, peak_val = peak
        peak_text = t["peak"].format(
            period=peak_period,
            value=_human(peak_val, t["units"]),
        )
        peak_title = f"{peak_period}: {_fmt(peak_val)}"
        peak_html = f'<span class="peak-pill" title="{_esc(peak_title)}">{_esc(peak_text)}</span>'
    else:
        peak_html = ""

    cache_share = focus.get("cache_read_share")
    if cache_share is not None:
        cache_read, cache_ratio = cache_share
        clamped_pct = _clamp_pct(cache_ratio)
        cache_kpi_html = (
            f'\n <div class="kpi kpi-cache">'
            f'<div class="l">{_esc(t["kpi_cache"])}</div>'
            f'<div class="v">{_pct(cache_ratio)}</div>'
            f'<div class="m">{_esc(t["kpi_cache_sub"].format(v=_fmt(cache_read)))}</div>'
            f'<div class="cache-track" aria-hidden="true">'
            f'<span class="cache-fill" style="width:{clamped_pct:.1f}%"></span>'
            f'</div></div>'
        )
        kpis_cls = " kpis-4"
    else:
        cache_kpi_html = ""
        kpis_cls = ""
    delta_html = _delta_pill_html(t, clean_rows, focus_key, t["units"])
    insight_html = _insight_html(t, mode, bar_rows, focus, t["units"])
    model_slices = focus["by_model"]
    src_slices = focus["by_source"]
    model_total = _safe_sum(v for _, v in model_slices)
    src_total = _safe_sum(v for _, v in src_slices)

    cols = report_term._top_model_columns(clean_rows)
    col_name = {m: config.pretty_model(m) for m in cols}
    model_th = "".join(f'<th scope="col" class="num">{_esc(col_name[m])}</th>' for m in cols)

    table_rows = []
    for p, s2 in clean_rows:
        mmap = dict(s2["by_model"])
        mark = " ◀" if p == focus_key else ""
        cells = "".join(f'<td class="num">{_fmt(mmap.get(m, 0))}</td>' for m in cols)
        tr_cls = ' class="now"' if p == focus_key else ""
        table_rows.append(
            f"<tr{tr_cls}>"
            f"<td>{_esc(_fmt_label(p, mode, clean_rows))}{mark}</td>"
            f'<td class="num">{_fmt(s2["total"])}</td>'
            f"{cells}"
            f'<td class="num">{_fmt(s2["calls"])}</td></tr>'
        )
    pt = t["period_title"].get(mode, "")
    period_col = (pt + t["period_col"] if t is TEXT["zh"] else t["period_col"])
    thead_html = (
        f'<thead><tr><th scope="col">{_esc(period_col)}</th><th scope="col" class="num">{_esc(t["total"])}</th>'
        f'{model_th}<th scope="col" class="num">{_esc(t["calls"])}</th></tr></thead>'
    )
    details_body_html, details_folded = _details_table_html(
        table_rows, thead_html, t["no_data"], 3 + len(cols), more_label=t["table_more"],
    )
    details_card_cls = "card details-long" if details_folded else "card"

    legend_models = _legend_html(
        model_slices, model_total, config.pretty_model, t["no_data"], more_label=t["legend_more"],
    )
    legend_sources = _legend_html(
        src_slices, src_total, lambda s: s, t["no_data"], more_label=t["legend_more"],
    )

    trend_title = t["trend"].format(pt=pt)
    trend_body = _svg_bar_chart(
        bar_rows, mode, units=t["units"], no_data=t["no_data"],
        focus_key=focus_key, peak_label=t["peak_tag"], aria_label=trend_title,
    )

    focus_disp = _fmt_label(focus_key, mode, clean_rows)
    title = t["title"].format(pt=pt, focus=str(focus_label), date=focus_disp)
    title = re.sub(r"\s*·\s*·\s*", " · ", title)
    now_str = datetime.now(config.TZ).strftime("%Y-%m-%d %H:%M")
    safe_sources = [str(s) for s in (all_sources or ())]
    sub = t["sub"].format(ts=now_str, srcs=", ".join(safe_sources) or t["no_data"])
    if discovery:
        sub += " · " + str(discovery)
    footer = t["footer"].format(paths=_esc(_footer_paths(safe_sources)))

    theme_aria = _esc(t["theme_toggle_aria"])
    theme_pill = (
        f'<label for="tokens-theme-toggle" class="theme-pill" title="{theme_aria}">'
        f'<span class="theme-opt theme-opt-dark">{_MOON_SVG}<span>{_esc(t["theme_to_dark"])}</span></span>'
        f'<span class="theme-opt theme-opt-light">{_SUN_SVG}<span>{_esc(t["theme_to_light"])}</span></span>'
        f'</label>'
    )

    html_doc = f"""<!doctype html>
<html lang={_esc(t['html_lang'])}><head><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="{_CSP}">
<meta name="color-scheme" content="light dark">
<title>{_esc(title)}</title>
<style>{_STYLE}</style></head><body>
<input type="checkbox" id="tokens-theme-toggle" class="theme-toggle-input" aria-label="{theme_aria}">
<div class="page-bg" aria-hidden="true"></div>
<main class="wrap">
<a class="skip-link" href="#content">{_esc(t['skip_to_content'])}</a>
<header class="hero">
<div class="hero-copy">
<h1>{_esc(title)}</h1>
<div class="sub">{_esc(sub)}</div>
</div>
{theme_pill}
</header>

<section class="kpis{kpis_cls}" id="content">
 <div class="kpi"><div class="l">{_esc(t['kpi_total'].format(focus=str(focus_label)))}</div><div class="v">{_fmt(focus['total'])}</div>{delta_html}</div>
 <div class="kpi"><div class="l">{_esc(t['kpi_calls'])}</div><div class="v">{_fmt(focus['calls'])}</div></div>
 <div class="kpi"><div class="l">{_esc(t['kpi_models'])}</div><div class="v">{_fmt(len(focus['by_model']))}</div></div>{cache_kpi_html}
</section>
{insight_html}
<section class="card">
 <div class="card-head">
  <h2>{_esc(trend_title)}</h2>
  {peak_html}
 </div>
 {trend_body}
</section>

<section class="grid">
 <div class="card">
  <h2>{_esc(t['model_mix'])}</h2>
  {_svg_pie(model_slices, units=t['units'], aria_label=t['model_mix'])}
  {legend_models}
 </div>
 <div class="card">
  <h2>{_esc(t['source_mix'])}</h2>
  {_svg_pie(src_slices, units=t['units'], aria_label=t['source_mix'])}
  {legend_sources}
 </div>
</section>

<section class="{details_card_cls}">
 <h2>{_esc(t['details'])}</h2>
 {details_body_html}
</section>

<footer>{footer}</footer>
</main>
</body></html>"""

    html_doc = _compact_html(html_doc)

    os.makedirs(config.OUT_DIR, exist_ok=True)
    safe_mode = _safe_filename_part(mode, "report")
    safe_focus = _safe_filename_part(focus_date, "latest")
    fname = f"report-{safe_mode}-{safe_focus}.html"
    path = os.path.join(config.OUT_DIR, fname)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(html_doc)
    return path
