"""Local, privacy-safe adaptive GitHub README & Liquid Glass heatmap (`tokens heatmap`).

Guarantees:
- Zero network requests, zero external fonts/images/URLs (only SVG xmlns).
- Pure Python stdlib (Python 3.9+), strictly read-only on local AI CLI logs.
- Privacy-safe: ONLY aggregate counts, dates, streaks, tool names, and model
  names enter the SVG or JSON output. Project/repo names, working directories,
  file paths, session IDs, and prompts are never read or emitted.
- Honest pricing: uses the repository's official reference rates via
  ``outcomes._reference_rates()`` / ``outcomes._model_rates()``. When records
  exist but none are priceable, displays ``unpriced`` (EN) / ``待定价`` (ZH)
  instead of ``$0.00``. When partially priced, marks the spend with ``~`` and
  an explicit partial note.
- Four refined SVG themes: ``auto`` (single SVG adapting via
  ``@media (prefers-color-scheme: dark)``), ``light``, ``dark``, and ``glass``
  (restrained Apple Liquid Glass using pure gradients/opacity — no blur filters
  that break GitHub's SVG sanitizer).
- Never mutates global ``os.environ["TZ"]`` or ``config.TZ``.
- Localized single-line exit-2 validation errors (EN and ZH).
"""
from __future__ import annotations

import argparse
import collections
from datetime import date, datetime, timedelta, tzinfo
from decimal import Decimal, ROUND_HALF_UP
import json
import math
import os
import random
import re
import sys
import tempfile
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple, Union
import unicodedata
from xml.sax.saxutils import escape as xml_escape
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import config, lang as lang_module

HEATMAP_SCHEMA = 1
MIN_WEEKS = 4
MAX_WEEKS = 52
DEFAULT_WEEKS = 20
VALID_THEMES = ("auto", "light", "dark", "glass")
DEFAULT_THEME = "auto"
VALID_METRICS = ("tokens", "cost", "calls")
DEFAULT_METRIC = "tokens"

TOP_TOOLS_LIMIT = 4
TOP_MODELS_LIMIT = 4
MAX_LABEL_WIDTH = 28

_MILLION = Decimal(1_000_000)
_CENT = Decimal("0.01")

FONT_STACK = (
    '-apple-system, BlinkMacSystemFont, "SF Pro Text", "Segoe UI", '
    '"PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", '
    'Helvetica, Arial, sans-serif'
)
MONO_STACK = (
    'ui-monospace, SFMono-Regular, "SF Mono", Menlo, Monaco, '
    'Consolas, "Liberation Mono", monospace'
)

_MONTH_NAMES = {
    "en": ("Jan", "Feb", "Mar", "Apr", "May", "Jun",
           "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"),
    "zh": ("1月", "2月", "3月", "4月", "5月", "6月",
           "7月", "8月", "9月", "10月", "11月", "12月"),
}

# Row indices 0=Mon, 2=Wed, 4=Fri.
_WEEKDAY_LABELS = {
    "en": {0: "Mon", 2: "Wed", 4: "Fri"},
    "zh": {0: "一", 2: "三", 4: "五"},
}

_THEME_PALETTES: Dict[str, Dict[str, Any]] = {
    "light": {
        "bg": "#ffffff",
        "panel": "#f5f5f7",
        "panel_border": "#e5e5ea",
        "card_border": "#e5e5ea",
        "text_primary": "#1d1d1f",
        "text_secondary": "#6e6e73",
        "text_muted": "#86868b",
        "accent": "#0f766e",
        "pill_bg": "#ecfdf5",
        "pill_border": "#a7f3d0",
        "pill_text": "#065f46",
        "demo_bg": "#fff7ed",
        "demo_border": "#fed7aa",
        "demo_text": "#9a3412",
        "bar_track": "#e5e5ea",
        "bar_tool": "#0f766e",
        "bar_model": "#0a84ff",
        "cell_stroke": "#e1e4e8",
        "levels": ("#eef1f4", "#b7e4dc", "#5bc0be", "#1f9d8b", "#0f6b5e"),
        "empty_bg": "#ffffff",
        "empty_border": "#d2d2d7",
        "mark": ("#b7e4dc", "#5bc0be", "#1f9d8b", "#0f6b5e"),
    },
    "dark": {
        "bg": "#0d1117",
        "panel": "#161b22",
        "panel_border": "#30363d",
        "card_border": "#30363d",
        "text_primary": "#f0f6fc",
        "text_secondary": "#8b949e",
        "text_muted": "#6e7681",
        "accent": "#5ce1c6",
        "pill_bg": "#112b2a",
        "pill_border": "#1f5e59",
        "pill_text": "#5ce1c6",
        "demo_bg": "#2b1d0e",
        "demo_border": "#6e4318",
        "demo_text": "#f6b26b",
        "bar_track": "#21262d",
        "bar_tool": "#2dd4bf",
        "bar_model": "#58a6ff",
        "cell_stroke": "#262c36",
        "levels": ("#1b222c", "#0d3b3e", "#12676b", "#1ca39b", "#5ce1c6"),
        "empty_bg": "#161b22",
        "empty_border": "#30363d",
        "mark": ("#0d3b3e", "#12676b", "#1ca39b", "#5ce1c6"),
    },
    "glass": {
        "bg": "#090f1d",
        "panel": "#131c31",
        "panel_border": "#2d3b59",
        "card_border": "#384768",
        "text_primary": "#f3f7ff",
        "text_secondary": "#a5b4cf",
        "text_muted": "#7284a6",
        "accent": "#7cf7e4",
        "pill_bg": "#132a3c",
        "pill_border": "#2a5d7c",
        "pill_text": "#7cf7e4",
        "demo_bg": "#2c221c",
        "demo_border": "#6e4b34",
        "demo_text": "#fbbf24",
        "bar_track": "#1e2a45",
        "bar_tool": "#26b4c8",
        "bar_model": "#60a5fa",
        "cell_stroke": "#26344f",
        "levels": ("#172033", "#1b3d6d", "#1d6f9f", "#26b4c8", "#7cf7e4"),
        "empty_bg": "#101829",
        "empty_border": "#334466",
        "mark": ("#1b3d6d", "#1d6f9f", "#26b4c8", "#7cf7e4"),
    },
}

_VALUE_FLAGS = frozenset({
    "--weeks",
    "--theme",
    "--metric",
    "--source",
    "--timezone",
    "--lang",
    "--output",
})

_TEXT = {
    "en": {
        "prefix": "error: ",
        "title": "AI Coding Activity",
        "subtitle": "{start} to {end} · {tz}",
        "window_pill": "Last {weeks} weeks",
        "demo_pill": "Demo",
        "metric_pill_cost": "Cost",
        "metric_pill_calls": "Calls",
        "kpi_tokens": "TOTAL TOKENS",
        "kpi_tokens_sub": "{tokens} tokens",
        "kpi_calls": "TOTAL CALLS",
        "kpi_requests_sub": "{n} requests",
        "kpi_spend": "EST. SPEND",
        "kpi_spend_official": "official rates",
        "kpi_spend_partial": "partial estimate",
        "kpi_spend_unpriced": "no reference rate",
        "kpi_spend_empty": "no activity",
        "kpi_active": "ACTIVE DAYS",
        "kpi_peak_sub": "peak {tokens} ({day})",
        "kpi_peak_cost_sub": "peak {cost} ({day})",
        "kpi_peak_calls_sub": "peak {calls} calls ({day})",
        "kpi_no_peak": "no peak yet",
        "kpi_no_priced_peak": "no priced peak",
        "kpi_streak": "CURRENT STREAK",
        "kpi_longest_sub": "longest {n}d",
        "streak_fmt": "{n}d",
        "unpriced": "unpriced",
        "dash": "—",
        "less": "Less",
        "more": "More",
        "peak_note": "Peak: {day} · {tokens} tokens",
        "peak_note_cost": "Peak: {day} · {cost}",
        "peak_note_cost_partial": "Peak: {day} · ~{cost}",
        "peak_note_cost_unpriced": "Peak: {day} · {unpriced}",
        "peak_note_calls": "Peak: {day} · {calls} calls",
        "empty_overlay": "No local activity in this window",
        "unpriced_overlay": "Unpriced · no reference rate",
        "top_tools": "TOP TOOLS",
        "top_models": "TOP MODELS",
        "no_data": "No data",
        "summary_stats": "Active {active} / {total}d · Streak {current}d · Best {longest}d",
        "summary_unpriced": "{tokens} unpriced tokens",
        "footer_left": "tokens heatmap · local only · privacy-safe",
        "footer_demo": " · Demo",
        "footer_right": "github.com/LingXi-fur/tokens",
        "tooltip": "{day} · {tokens} tokens · {requests} requests",
        "tooltip_cost": "{day} · {cost} · {tokens} tokens · {requests} requests",
        "tooltip_cost_partial": "{day} · ~{cost} · {tokens} tokens · {requests} requests",
        "tooltip_cost_unpriced": "{day} · {unpriced} · {tokens} tokens · {requests} requests",
        "tooltip_calls": "{day} · {requests} requests · {tokens} tokens",
        "saved": "Saved heatmap to {path}",
        "help_desc": (
            "Generate a privacy-safe, GitHub-README-ready local SVG contribution "
            "heatmap card (or JSON) with zero network access."
        ),
        "help_weeks": "number of weeks to display (4-52, default: 20)",
        "help_theme": "visual theme: auto (default), light, dark, or glass",
        "help_metric": "intensity metric: tokens (default), cost, or calls",
        "help_source": "limit to a tool source (repeatable)",
        "help_timezone": "IANA timezone name (e.g. UTC, Asia/Shanghai)",
        "help_lang": "output language (en or zh)",
        "help_output": "write output atomically to PATH, or '-' for stdout (default)",
        "help_json": "print machine-readable JSON (schema 1) instead of SVG",
        "help_demo": "use deterministic synthetic data without reading local logs",
        "help_no_cache": "bypass the reader cache",
        "help_examples": (
            "Examples:\n"
            "  tokens heatmap --demo --output heatmap.svg\n"
            "  tokens heatmap --demo --metric cost --theme glass --output cost.svg\n"
            "  tokens heatmap --weeks 52 --theme auto --output profile.svg\n"
            "  tokens heatmap --theme glass --lang zh --demo --output -\n"
            "  tokens heatmap --json --demo"
        ),
        "err_invalid_weeks": "invalid value for --weeks: {value}; expected an integer between 4 and 52",
        "err_invalid_theme": "invalid value for --theme: {value}; choose from auto, light, dark, glass",
        "err_invalid_metric": "invalid value for --metric: {value}; choose from tokens, cost, calls",
        "err_invalid_source": "invalid value for --source: {value}; choose from {choices}",
        "err_invalid_tz": "invalid value for --timezone: {value}; expected an IANA zone name such as Europe/Berlin",
        "err_invalid_lang": "invalid value for --lang: {value}; choose from en, zh",
        "err_invalid_output": "invalid value for --output: {value}; must be a valid path without control characters",
        "err_missing_value": "missing value for {flag}",
        "err_unrecognized": "unrecognized argument: {args}",
        "err_incomplete": "Local log collection is incomplete; no heatmap was generated.",
        "err_write_failed": "Could not write heatmap to {path}: {error}",
    },
    "zh": {
        "prefix": "参数错误：",
        "title": "AI 编码活跃度",
        "subtitle": "{start} 至 {end} · {tz}",
        "window_pill": "近 {weeks} 周",
        "demo_pill": "示例",
        "metric_pill_cost": "花费",
        "metric_pill_calls": "调用",
        "kpi_tokens": "总 TOKEN",
        "kpi_tokens_sub": "{tokens} tokens",
        "kpi_calls": "总调用",
        "kpi_requests_sub": "{n} 次请求",
        "kpi_spend": "估算花费",
        "kpi_spend_official": "官方参考价",
        "kpi_spend_partial": "部分估算 · 含待定价",
        "kpi_spend_unpriced": "暂无参考价",
        "kpi_spend_empty": "暂无记录",
        "kpi_active": "活跃天数",
        "kpi_peak_sub": "峰值 {tokens}（{day}）",
        "kpi_peak_cost_sub": "峰值 {cost}（{day}）",
        "kpi_peak_calls_sub": "峰值 {calls} 次（{day}）",
        "kpi_no_peak": "暂无峰值",
        "kpi_no_priced_peak": "暂无可定价峰值",
        "kpi_streak": "连续活跃",
        "kpi_longest_sub": "最长 {n} 天",
        "streak_fmt": "{n} 天",
        "unpriced": "待定价",
        "dash": "—",
        "less": "少",
        "more": "多",
        "peak_note": "峰值：{day} · {tokens} tokens",
        "peak_note_cost": "峰值：{day} · {cost}",
        "peak_note_cost_partial": "峰值：{day} · ~{cost}",
        "peak_note_cost_unpriced": "峰值：{day} · {unpriced}",
        "peak_note_calls": "峰值：{day} · {calls} 次调用",
        "empty_overlay": "该时间窗口内暂无活动记录",
        "unpriced_overlay": "待定价 · 暂无参考价",
        "top_tools": "常用工具",
        "top_models": "常用模型",
        "no_data": "暂无数据",
        "summary_stats": "活跃 {active} / {total} 天 · 连续 {current} 天 · 最长 {longest} 天",
        "summary_unpriced": "含 {tokens} 待定价 tokens",
        "footer_left": "tokens heatmap · 仅本地统计 · 隐私安全",
        "footer_demo": " · 示例",
        "footer_right": "github.com/LingXi-fur/tokens",
        "tooltip": "{day} · {tokens} tokens · {requests} 次请求",
        "tooltip_cost": "{day} · {cost} · {tokens} tokens · {requests} 次请求",
        "tooltip_cost_partial": "{day} · ~{cost} · {tokens} tokens · {requests} 次请求",
        "tooltip_cost_unpriced": "{day} · {unpriced} · {tokens} tokens · {requests} 次请求",
        "tooltip_calls": "{day} · {requests} 次请求 · {tokens} tokens",
        "saved": "已保存热力图至 {path}",
        "help_desc": (
            "生成隐私安全、适配 GitHub README 的本地 SVG 贡献热力图卡片"
            "（或 JSON），全程零网络请求。"
        ),
        "help_weeks": "展示周数（4-52，默认：20）",
        "help_theme": "视觉主题：auto（默认）、light、dark 或 glass",
        "help_metric": "热力图强度指标：tokens（默认）、cost 或 calls",
        "help_source": "仅统计指定工具来源（可重复）",
        "help_timezone": "IANA 时区名称（例如 UTC、Asia/Shanghai）",
        "help_lang": "输出语言（en 或 zh）",
        "help_output": "原子写入到指定路径，或传 '-' 输出到标准输出（默认）",
        "help_json": "输出机器可读 JSON（schema 1）而非 SVG",
        "help_demo": "使用确定性示例数据，不读取本机日志",
        "help_no_cache": "跳过读取器缓存",
        "help_examples": (
            "示例：\n"
            "  tokens heatmap --demo --output heatmap.svg\n"
            "  tokens heatmap --demo --metric cost --theme glass --output cost.svg\n"
            "  tokens heatmap --weeks 52 --theme auto --output profile.svg\n"
            "  tokens heatmap --theme glass --lang zh --demo --output -\n"
            "  tokens heatmap --json --demo"
        ),
        "err_invalid_weeks": "--weeks 的值 {value} 无效；应为 4 到 52 之间的整数",
        "err_invalid_theme": "--theme 的值 {value} 无效；可选值：auto、light、dark、glass",
        "err_invalid_metric": "--metric 的值 {value} 无效；可选值：tokens、cost、calls",
        "err_invalid_source": "--source 的值 {value} 无效；可选值：{choices}",
        "err_invalid_tz": "--timezone 的值 {value} 无效；应为 IANA 时区名称，例如 Europe/Berlin",
        "err_invalid_lang": "--lang 的值 {value} 无效；可选值：en、zh",
        "err_invalid_output": "--output 的值 {value} 无效；必须是不含控制字符的有效路径",
        "err_missing_value": "{flag} 缺少参数值",
        "err_unrecognized": "无法识别的参数：{args}",
        "err_incomplete": "本地日志采集不完整，未能生成热力图。",
        "err_write_failed": "无法将热力图写入 {path}：{error}",
    },
}

_SOURCE_LABELS_FALLBACK = {
    "claude": "Claude Code",
    "codex": "Codex",
    "gemini": "Gemini CLI",
    "opencode": "OpenCode",
    "antigravity": "Antigravity",
    "cline": "Cline",
    "pi": "Pi",
    "qwen": "Qwen Code",
    "ccr": "Claude Code Router",
}


def _t(lang: str, key: str, **kwargs: Any) -> str:
    template = _TEXT["zh" if lang == "zh" else "en"][key]
    return template.format(**kwargs) if kwargs else template


_ASCII_DIGITS_RE = re.compile(r"[0-9]+")


def _sanitize_text(value: Any) -> str:
    """Strip ASCII control chars and invalid XML 1.0/noncharacter codepoints."""
    raw = str(value) if value is not None else ""
    out: List[str] = []
    for ch in raw:
        code = ord(ch)
        if code < 0x20 or code == 0x7F:
            out.append(" ")
        elif (
            (0xD800 <= code <= 0xDFFF)
            or (0xFDD0 <= code <= 0xFDEF)
            or (code & 0xFFFF) in (0xFFFE, 0xFFFF)
            or code > 0x10FFFF
        ):
            continue
        else:
            out.append(ch)
    return " ".join("".join(out).split())


def _xml_esc(value: Any) -> str:
    return xml_escape(_sanitize_text(value), {'"': "&quot;", "'": "&apos;"})


def _char_width(ch: str) -> int:
    return 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1


def _truncate_label(value: Any, max_cols: int = MAX_LABEL_WIDTH) -> str:
    text = _sanitize_text(value)
    if not text:
        return "unknown"
    used = 0
    out: List[str] = []
    for ch in text:
        w = _char_width(ch)
        if used + w > max_cols:
            while out and used + 1 > max_cols:
                removed = out.pop()
                used -= _char_width(removed)
            return "".join(out) + "…"
        out.append(ch)
        used += w
    return text


def _has_control_chars(text: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in text)


def _validate_output_path(value: str) -> bool:
    if not isinstance(value, str):
        return False
    if value == "-":
        return True
    if not value or not value.strip():
        return False
    if _has_control_chars(value):
        return False
    if value.endswith(("/", "\\")):
        return False
    return True


def _resolve_tz(tz: Optional[Union[tzinfo, str]] = None) -> Tuple[tzinfo, str]:
    """Resolve timezone without ever mutating global os.environ['TZ'] or config.TZ."""
    if tz is None:
        return config.TZ, config.timezone_name()
    if isinstance(tz, tzinfo):
        return tz, getattr(tz, "key", str(tz))
    if not isinstance(tz, str) or not tz.strip() or _has_control_chars(tz):
        raise ValueError(f"Unknown timezone: {tz}")
    try:
        resolved = ZoneInfo(tz.strip())
    except (ZoneInfoNotFoundError, ValueError, KeyError) as exc:
        raise ValueError(f"Unknown timezone: {tz}") from exc
    return resolved, getattr(resolved, "key", tz.strip())


def _safe_int(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return 0
    return value


def _record_total_tokens(record: Dict[str, Any]) -> int:
    total = _safe_int(record.get("total"))
    if total:
        return total
    return (
        _safe_int(record.get("input"))
        + _safe_int(record.get("output"))
        + _safe_int(record.get("cache_read"))
        + _safe_int(record.get("cache_write"))
    )


def _local_day(record: Dict[str, Any], tz_obj: tzinfo) -> Optional[str]:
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


def _format_tokens(total: int) -> str:
    n = max(0, int(total))
    if n == 0:
        return "0"
    if n < 1_000:
        return str(n)
    if n < 1_000_000:
        val = round(n / 1_000, 1)
        if val >= 1000.0:
            return f"{n / 1_000_000:.1f}M"
        return f"{val:.1f}K"
    if n < 1_000_000_000:
        val = round(n / 1_000_000, 1)
        if val >= 1000.0:
            return f"{n / 1_000_000_000:.1f}B"
        return f"{val:.1f}M"
    return f"{n / 1_000_000_000:.1f}B"


def _format_cost(amount: Union[float, Decimal]) -> str:
    dec = amount if isinstance(amount, Decimal) else Decimal(str(amount))
    quantized = dec.quantize(_CENT, rounding=ROUND_HALF_UP)
    if quantized >= Decimal("1000"):
        return f"${quantized:,.2f}"
    return f"${quantized:.2f}"


def _format_int(value: int) -> str:
    return f"{max(0, int(value)):,}"


def _compute_streaks(active_days: Sequence[str], anchor: date) -> Tuple[int, int]:
    """Return ``(current_streak, longest_streak)`` for ISO date strings <= anchor."""
    if not active_days:
        return 0, 0
    date_set = {date.fromisoformat(d) for d in active_days}
    ordered = sorted(date_set)
    longest = 1
    run = 1
    for prev, cur in zip(ordered, ordered[1:]):
        if (cur - prev).days == 1:
            run += 1
            if run > longest:
                longest = run
        else:
            run = 1

    if anchor in date_set:
        cursor = anchor
    elif (anchor - timedelta(days=1)) in date_set:
        cursor = anchor - timedelta(days=1)
    else:
        return 0, longest

    current = 0
    while cursor in date_set:
        current += 1
        cursor -= timedelta(days=1)
    return current, longest


def _compute_levels(day_values: Sequence[Union[int, Decimal]]) -> List[int]:
    """Map daily metric totals (tokens, USD Decimal, or calls) to levels 0..4."""
    positives = sorted(float(v) for v in day_values if v > 0)
    if not positives:
        return [0 for _ in day_values]

    peak = positives[-1]
    if len(positives) < 4:
        levels: List[int] = []
        for raw in day_values:
            v = float(raw)
            if v <= 0:
                levels.append(0)
            else:
                ratio = v / peak
                if ratio <= 0.25:
                    levels.append(1)
                elif ratio <= 0.50:
                    levels.append(2)
                elif ratio <= 0.75:
                    levels.append(3)
                else:
                    levels.append(4)
        return levels

    def _quantile(pct: float) -> float:
        idx = (len(positives) - 1) * pct
        lo = int(math.floor(idx))
        hi = int(math.ceil(idx))
        if lo == hi:
            return positives[lo]
        return positives[lo] + (positives[hi] - positives[lo]) * (idx - lo)

    q1 = _quantile(0.25)
    q2 = _quantile(0.50)
    q3 = _quantile(0.75)

    if q1 == peak:
        return [0 if float(v) <= 0 else 3 for v in day_values]

    levels = []
    for raw in day_values:
        v = float(raw)
        if v <= 0:
            levels.append(0)
        elif v <= q1:
            levels.append(1)
        elif v <= q2:
            levels.append(2)
        elif v <= q3:
            levels.append(3)
        else:
            levels.append(4)
    return levels


def _source_label(source_name: str) -> str:
    clean = _sanitize_text(source_name) or "unknown"
    try:
        from . import sources as source_registry
        entry = source_registry.BY_NAME.get(clean)
        if entry is not None:
            return entry.label
    except Exception:
        pass
    return _SOURCE_LABELS_FALLBACK.get(clean, clean)


def _demo_billing_components() -> Tuple[str, ...]:
    try:
        from . import readers
        return tuple(readers.BILLING_COMPONENTS)
    except Exception:
        return ("input", "output", "cache_read", "cache_write", "thoughts")


def build_demo_records(
    *,
    weeks: int = DEFAULT_WEEKS,
    today: Optional[date] = None,
    tz_name: Optional[Union[tzinfo, str]] = None,
    sources: Optional[Sequence[str]] = None,
) -> List[Dict[str, Any]]:
    """Build deterministic offline synthetic records for ``--demo``."""
    if weeks < MIN_WEEKS or weeks > MAX_WEEKS:
        raise ValueError(f"weeks must be between {MIN_WEEKS} and {MAX_WEEKS}")
    tz_obj, _tz_label = _resolve_tz(tz_name)
    anchor = today or datetime.now(tz_obj).date()
    week_start = anchor - timedelta(days=anchor.weekday())
    grid_start = week_start - timedelta(weeks=weeks - 1)

    components = _demo_billing_components()
    default_specs = [
        ("claude", "claude-sonnet-4.6", 0.44),
        ("codex", "gpt-5.3-codex", 0.28),
        ("gemini", "gemini-2.5-pro", 0.16),
        ("claude", "claude-opus-4.8", 0.12),
    ]
    extended_specs = [
        ("opencode", "deepseek-v4.1-flash", 0.18),
        ("antigravity", "gemini-4-neon", 0.18),
        ("cline", "claude-sonnet-4.6", 0.18),
        ("pi", "claude-sonnet-5", 0.16),
        ("qwen", "glm-5.4", 0.16),
        ("ccr", "glm-5.4", 0.16),
        ("ccr", "deepseek-v4-flash", 0.12),
    ]
    allowed = [s for s in (sources or ()) if s != "auto"]
    if allowed:
        allowed_set = set(allowed)
        catalog_specs = [
            spec for spec in (*default_specs, *extended_specs)
            if spec[0] in allowed_set
        ]
        if not catalog_specs:
            return []
    else:
        catalog_specs = default_specs

    rng = random.Random(20261223)
    records: List[Dict[str, Any]] = []
    cursor = grid_start
    day_idx = 0
    while cursor <= anchor:
        wd = cursor.weekday()
        # Realistic weekday cadence with light weekends and an alive recent streak.
        days_from_end = (anchor - cursor).days
        if days_from_end <= 13:
            active = True
        elif wd >= 5:
            active = rng.random() < 0.42
        else:
            active = rng.random() < 0.80

        if active:
            # Seasonal gentle wave + occasional burst days.
            wave = 1.0 + 0.35 * math.sin(day_idx / 9.0)
            burst = 2.1 if rng.random() < 0.13 else 1.0
            base_reqs = int(max(1, round((10 if wd < 5 else 4) * wave * burst * rng.uniform(0.45, 1.45))))
            # Emit realistic per-day request counts (1..24) so --metric calls
            # shows rich 4-level intensity variation alongside tokens and cost.
            n_entries = max(1, min(base_reqs, 24))
            # Scale token size slightly on high-volume days and occasionally shift
            # burst days toward higher-rate opus so --metric cost stands out too.
            size_scale = max(0.32, min(1.0, 4.0 / n_entries))
            heavy_day = rng.random() < 0.16
            if heavy_day:
                day_specs = [
                    (s, m, (w * 3.0 if "opus" in m else w))
                    for s, m, w in catalog_specs
                ]
            else:
                day_specs = catalog_specs
            for slot in range(n_entries):
                src, model, _weight = rng.choices(
                    day_specs,
                    weights=[s[2] for s in day_specs],
                    k=1,
                )[0]
                inp = int(rng.randint(10_000, 62_000) * wave * burst * size_scale)
                out = int(rng.randint(3_500, 22_000) * wave * burst * size_scale)
                c_read = int(inp * rng.uniform(1.4, 4.2))
                # Keep cache_write/thoughts at 0 for models without those rate entries.
                c_write = int(inp * rng.uniform(0.1, 0.38)) if model.startswith("claude") else 0
                thoughts = 0
                total = inp + out + c_read + c_write + thoughts
                values = {
                    "input": inp,
                    "output": out,
                    "cache_read": c_read,
                    "cache_write": c_write,
                    "thoughts": thoughts,
                }
                parts = [values.get(comp, 0) for comp in components]
                hour = 8 + (slot * 14 // max(1, n_entries))
                minute = (slot * 17 + day_idx * 5) % 60
                records.append({
                    "source": src,
                    "model": model,
                    "date": cursor.isoformat(),
                    "ts": f"{cursor.isoformat()}T{hour:02d}:{minute:02d}:00Z",
                    "input": inp,
                    "output": out,
                    "cache_read": c_read,
                    "cache_write": c_write,
                    "total": total,
                    "billing": {
                        "v": 1,
                        "parts": parts,
                        "uncertain": False,
                    },
                })
        cursor += timedelta(days=1)
        day_idx += 1
    return records


def build_heatmap(
    records: Sequence[Dict[str, Any]],
    *,
    weeks: int = DEFAULT_WEEKS,
    metric: str = DEFAULT_METRIC,
    sources: Optional[Sequence[str]] = None,
    today: Optional[date] = None,
    tz_name: Optional[Union[tzinfo, str]] = None,
    demo: bool = False,
) -> Dict[str, Any]:
    """Build privacy-safe aggregate heatmap payload (schema 1)."""
    if isinstance(weeks, bool) or not isinstance(weeks, int) or weeks < MIN_WEEKS or weeks > MAX_WEEKS:
        raise ValueError(f"weeks must be an integer between {MIN_WEEKS} and {MAX_WEEKS}")
    if metric not in VALID_METRICS:
        raise ValueError(f"metric must be one of {', '.join(VALID_METRICS)}")

    tz_obj, tz_label = _resolve_tz(tz_name)
    anchor = today or datetime.now(tz_obj).date()
    week_start = anchor - timedelta(days=anchor.weekday())
    grid_start = week_start - timedelta(weeks=weeks - 1)
    start_iso = grid_start.isoformat()
    end_iso = anchor.isoformat()

    allowed_sources = set(sources) if sources else None

    by_day_tokens: Dict[str, int] = collections.defaultdict(int)
    by_day_requests: Dict[str, int] = collections.defaultdict(int)
    by_day_priced_requests: Dict[str, int] = collections.defaultdict(int)
    by_day_unpriced_tokens: Dict[str, int] = collections.defaultdict(int)
    by_day_cost: Dict[str, Decimal] = collections.defaultdict(Decimal)
    src_tokens: Dict[str, int] = collections.defaultdict(int)
    src_requests: Dict[str, int] = collections.defaultdict(int)
    src_priced_requests: Dict[str, int] = collections.defaultdict(int)
    src_unpriced_tokens: Dict[str, int] = collections.defaultdict(int)
    src_cost: Dict[str, Decimal] = collections.defaultdict(Decimal)
    mdl_tokens: Dict[str, int] = collections.defaultdict(int)
    mdl_requests: Dict[str, int] = collections.defaultdict(int)
    mdl_priced_requests: Dict[str, int] = collections.defaultdict(int)
    mdl_unpriced_tokens: Dict[str, int] = collections.defaultdict(int)
    mdl_cost: Dict[str, Decimal] = collections.defaultdict(Decimal)

    total_tokens = 0
    total_requests = 0
    priced_requests = 0
    unpriced_tokens = 0
    cost_usd = Decimal(0)

    rates_table: Optional[Dict[str, Any]] = None
    outcomes_mod: Any = None

    for record in records:
        if not isinstance(record, dict):
            continue
        raw_source = _sanitize_text(record.get("source") or "unknown") or "unknown"
        if allowed_sources is not None and raw_source not in allowed_sources:
            continue

        rec_day = _local_day(record, tz_obj)
        if not rec_day or rec_day < start_iso or rec_day > end_iso:
            continue

        rec_total = _record_total_tokens(record)
        total_requests += 1
        total_tokens += rec_total

        by_day_tokens[rec_day] += rec_total
        by_day_requests[rec_day] += 1
        src_tokens[raw_source] += rec_total
        src_requests[raw_source] += 1

        if outcomes_mod is None:
            from . import outcomes as outcomes_mod
            rates_table = (
                outcomes_mod._builtin_reference_rates()
                if demo
                else outcomes_mod._reference_rates()
            )

        raw_model = _sanitize_text(record.get("model") or "unknown") or "unknown"
        canonical_model = outcomes_mod.canonical_model_name(raw_model) or raw_model
        clean_model = _sanitize_text(canonical_model) or "unknown"
        mdl_tokens[clean_model] += rec_total
        mdl_requests[clean_model] += 1

        parts, resolved_rates = outcomes_mod._model_rates(record, rates_table)
        if parts is None or not resolved_rates:
            unpriced_tokens += rec_total
            by_day_unpriced_tokens[rec_day] += rec_total
            src_unpriced_tokens[raw_source] += rec_total
            mdl_unpriced_tokens[clean_model] += rec_total
        else:
            priced_requests += 1
            by_day_priced_requests[rec_day] += 1
            src_priced_requests[raw_source] += 1
            mdl_priced_requests[clean_model] += 1
            amount = sum(
                (Decimal(int(part or 0)) * rate
                 for part, rate in zip(parts, resolved_rates)
                 if rate is not None and part),
                Decimal(0),
            ) / _MILLION
            cost_usd += amount
            by_day_cost[rec_day] += amount
            src_cost[raw_source] += amount
            mdl_cost[clean_model] += amount

    day_dates: List[str] = []
    day_toks: List[int] = []
    day_reqs: List[int] = []
    day_costs: List[Decimal] = []
    day_priced_reqs: List[int] = []
    day_unpriced_toks: List[int] = []
    cursor = grid_start
    while cursor <= anchor:
        iso = cursor.isoformat()
        day_dates.append(iso)
        day_toks.append(int(by_day_tokens.get(iso, 0)))
        day_reqs.append(int(by_day_requests.get(iso, 0)))
        day_costs.append(by_day_cost.get(iso, Decimal(0)))
        day_priced_reqs.append(int(by_day_priced_requests.get(iso, 0)))
        day_unpriced_toks.append(int(by_day_unpriced_tokens.get(iso, 0)))
        cursor += timedelta(days=1)

    if metric == "cost":
        level_inputs: Sequence[Union[int, Decimal]] = [
            c if pr > 0 else Decimal(0)
            for c, pr in zip(day_costs, day_priced_reqs)
        ]
    elif metric == "calls":
        level_inputs = day_reqs
    else:
        level_inputs = day_toks

    levels = _compute_levels(level_inputs)
    days = []
    for d, t, r, c_dec, pr, ut, lvl in zip(
        day_dates, day_toks, day_reqs, day_costs, day_priced_reqs, day_unpriced_toks, levels
    ):
        if r == 0:
            day_cost_priced = True
            day_cost_out: Optional[float] = 0.0
        elif pr == 0:
            day_cost_priced = False
            day_cost_out = None
        else:
            day_cost_priced = True
            day_cost_out = round(float(c_dec), 6)
        days.append({
            "date": d,
            "tokens": t,
            "requests": r,
            "calls": r,
            "cost_usd": day_cost_out,
            "cost_priced": day_cost_priced,
            "unpriced_tokens": ut,
            "level": lvl,
        })

    active_day_keys = [d for d, r in zip(day_dates, day_reqs) if r > 0]
    current_streak, longest_streak = _compute_streaks(active_day_keys, anchor)

    peak_day: Optional[str] = None
    peak_tokens = 0
    for d, t in zip(day_dates, day_toks):
        if t > peak_tokens:
            peak_tokens = t
            peak_day = d

    peak_calls_day: Optional[str] = None
    peak_calls = 0
    for d, r in zip(day_dates, day_reqs):
        if r > peak_calls:
            peak_calls = r
            peak_calls_day = d

    peak_cost_day: Optional[str] = None
    peak_cost_dec = Decimal(0)
    peak_cost_partial = False
    for d, c_dec, pr, ut in zip(day_dates, day_costs, day_priced_reqs, day_unpriced_toks):
        if pr > 0 and c_dec > peak_cost_dec:
            peak_cost_dec = c_dec
            peak_cost_day = d
            peak_cost_partial = ut > 0
    peak_cost_out: Optional[float] = (
        round(float(peak_cost_dec), 6) if peak_cost_day is not None else None
    )

    if metric == "cost":
        peak_metric_day = peak_cost_day
    elif metric == "calls":
        peak_metric_day = peak_calls_day
    else:
        peak_metric_day = peak_day

    if total_requests == 0:
        cost_priced = True
        cost_out: Optional[float] = 0.0
    elif priced_requests == 0:
        cost_priced = False
        cost_out = None
    else:
        cost_priced = True
        cost_out = round(float(cost_usd), 6)

    def _breakdown_rows(
        keys_iter: Sequence[str],
        tok_map: Dict[str, int],
        req_map: Dict[str, int],
        pr_map: Dict[str, int],
        ut_map: Dict[str, int],
        cost_map: Dict[str, Decimal],
        limit: int,
        row_builder: Callable[[str, int, int, Optional[float], bool, int, float], Dict[str, Any]],
    ) -> List[Dict[str, Any]]:
        if metric == "cost":
            ordered = sorted(
                keys_iter,
                key=lambda k: (-cost_map[k], -tok_map[k], -req_map[k], k),
            )[:limit]
        elif metric == "calls":
            ordered = sorted(
                keys_iter,
                key=lambda k: (-req_map[k], -tok_map[k], k),
            )[:limit]
        else:
            ordered = sorted(
                keys_iter,
                key=lambda k: (-tok_map[k], -req_map[k], k),
            )[:limit]

        out_rows: List[Dict[str, Any]] = []
        for k in ordered:
            tok = int(tok_map[k])
            req = int(req_map[k])
            pr = int(pr_map[k])
            ut = int(ut_map[k])
            c_dec = cost_map[k]
            if req == 0:
                item_priced = True
                item_cost: Optional[float] = 0.0
            elif pr == 0:
                item_priced = False
                item_cost = None
            else:
                item_priced = True
                item_cost = round(float(c_dec), 6)

            if metric == "cost":
                share = (
                    round(float(c_dec / cost_usd * Decimal(100)), 1)
                    if item_priced and cost_usd > 0
                    else 0.0
                )
            elif metric == "calls":
                share = round(req / total_requests * 100.0, 1) if total_requests > 0 else 0.0
            else:
                share = round(tok / total_tokens * 100.0, 1) if total_tokens > 0 else 0.0

            out_rows.append(row_builder(k, tok, req, item_cost, item_priced, ut, share))
        return out_rows

    top_tools = _breakdown_rows(
        list(src_tokens.keys()),
        src_tokens,
        src_requests,
        src_priced_requests,
        src_unpriced_tokens,
        src_cost,
        TOP_TOOLS_LIMIT,
        lambda src, tok, req, c_out, c_pr, ut, share: {
            "source": src,
            "label": _sanitize_text(_source_label(src)),
            "tokens": tok,
            "requests": req,
            "calls": req,
            "cost_usd": c_out,
            "cost_priced": c_pr,
            "unpriced_tokens": ut,
            "share_pct": share,
        },
    )

    top_models = _breakdown_rows(
        list(mdl_tokens.keys()),
        mdl_tokens,
        mdl_requests,
        mdl_priced_requests,
        mdl_unpriced_tokens,
        mdl_cost,
        TOP_MODELS_LIMIT,
        lambda mdl, tok, req, c_out, c_pr, ut, share: {
            "model": mdl,
            "tokens": tok,
            "requests": req,
            "calls": req,
            "cost_usd": c_out,
            "cost_priced": c_pr,
            "unpriced_tokens": ut,
            "share_pct": share,
        },
    )

    return {
        "schema": HEATMAP_SCHEMA,
        "metric": metric,
        "weeks": int(weeks),
        "window": {
            "start": start_iso,
            "end": end_iso,
            "timezone": _sanitize_text(tz_label),
        },
        "totals": {
            "tokens": int(total_tokens),
            "requests": int(total_requests),
            "total_calls": int(total_requests),
            "cost_usd": cost_out,
            "total_cost_usd": cost_out,
            "cost_priced": bool(cost_priced),
            "unpriced_tokens": int(unpriced_tokens),
            "active_days": len(active_day_keys),
            "current_streak": int(current_streak),
            "current_streak_days": int(current_streak),
            "longest_streak": int(longest_streak),
            "longest_streak_days": int(longest_streak),
            "peak_day": peak_day,
            "peak_tokens": int(peak_tokens),
            "peak_calls": int(peak_calls),
            "peak_cost_usd": peak_cost_out,
            "peak_metric_day": peak_metric_day,
            "peak_cost_partial": bool(peak_cost_partial),
        },
        "days": days,
        "top_tools": top_tools,
        "top_models": top_models,
        "demo": bool(demo),
    }


def _cell_metrics(weeks: int) -> Tuple[int, int, int]:
    """Return ``(cell_size, gap, rx)`` scaled cleanly for 4..52 weeks."""
    if weeks <= 20:
        return 18, 4, 4
    if weeks <= 32:
        return 15, 3, 3
    return 12, 3, 2


def _css_block(theme: str) -> str:
    """Build inline CSS block; ``auto`` uses ``@media (prefers-color-scheme: dark)``."""
    if theme == "auto":
        lt = _THEME_PALETTES["light"]
        dk = _THEME_PALETTES["dark"]
        return (
            ".num{font-variant-numeric:tabular-nums;}"
            f".bg{{fill:{lt['bg']};stroke:{lt['card_border']};}}"
            f".panel{{fill:{lt['panel']};stroke:{lt['panel_border']};}}"
            f".txt-p{{fill:{lt['text_primary']};}}"
            f".txt-s{{fill:{lt['text_secondary']};}}"
            f".txt-m{{fill:{lt['text_muted']};}}"
            f".accent{{fill:{lt['accent']};}}"
            f".pill-bg{{fill:{lt['pill_bg']};stroke:{lt['pill_border']};}}"
            f".pill-txt{{fill:{lt['pill_text']};}}"
            f".metric-bg{{fill:{lt['panel']};stroke:{lt['card_border']};}}"
            f".metric-txt{{fill:{lt['text_primary']};}}"
            f".demo-bg{{fill:{lt['demo_bg']};stroke:{lt['demo_border']};}}"
            f".demo-txt{{fill:{lt['demo_text']};}}"
            f".bar-track{{fill:{lt['bar_track']};}}"
            f".bar-tool{{fill:{lt['bar_tool']};}}"
            f".bar-model{{fill:{lt['bar_model']};}}"
            f".empty-pill{{fill:{lt['empty_bg']};stroke:{lt['empty_border']};}}"
            f".cell-0{{fill:{lt['levels'][0]};stroke:{lt['cell_stroke']};}}"
            f".cell-1{{fill:{lt['levels'][1]};}}"
            f".cell-2{{fill:{lt['levels'][2]};}}"
            f".cell-3{{fill:{lt['levels'][3]};}}"
            f".cell-4{{fill:{lt['levels'][4]};}}"
            f".mark-0{{fill:{lt['mark'][0]};}}"
            f".mark-1{{fill:{lt['mark'][1]};}}"
            f".mark-2{{fill:{lt['mark'][2]};}}"
            f".mark-3{{fill:{lt['mark'][3]};}}"
            f"@media (prefers-color-scheme: dark){{"
            f".bg{{fill:{dk['bg']};stroke:{dk['card_border']};}}"
            f".panel{{fill:{dk['panel']};stroke:{dk['panel_border']};}}"
            f".txt-p{{fill:{dk['text_primary']};}}"
            f".txt-s{{fill:{dk['text_secondary']};}}"
            f".txt-m{{fill:{dk['text_muted']};}}"
            f".accent{{fill:{dk['accent']};}}"
            f".pill-bg{{fill:{dk['pill_bg']};stroke:{dk['pill_border']};}}"
            f".pill-txt{{fill:{dk['pill_text']};}}"
            f".metric-bg{{fill:{dk['panel']};stroke:{dk['card_border']};}}"
            f".metric-txt{{fill:{dk['text_primary']};}}"
            f".demo-bg{{fill:{dk['demo_bg']};stroke:{dk['demo_border']};}}"
            f".demo-txt{{fill:{dk['demo_text']};}}"
            f".bar-track{{fill:{dk['bar_track']};}}"
            f".bar-tool{{fill:{dk['bar_tool']};}}"
            f".bar-model{{fill:{dk['bar_model']};}}"
            f".empty-pill{{fill:{dk['empty_bg']};stroke:{dk['empty_border']};}}"
            f".cell-0{{fill:{dk['levels'][0]};stroke:{dk['cell_stroke']};}}"
            f".cell-1{{fill:{dk['levels'][1]};}}"
            f".cell-2{{fill:{dk['levels'][2]};}}"
            f".cell-3{{fill:{dk['levels'][3]};}}"
            f".cell-4{{fill:{dk['levels'][4]};}}"
            f".mark-0{{fill:{dk['mark'][0]};}}"
            f".mark-1{{fill:{dk['mark'][1]};}}"
            f".mark-2{{fill:{dk['mark'][2]};}}"
            f".mark-3{{fill:{dk['mark'][3]};}}"
            f"}}"
        )

    p = _THEME_PALETTES[theme]
    if theme == "glass":
        return (
            ".num{font-variant-numeric:tabular-nums;}"
            ".bg{fill:url(#glass-bg);stroke:url(#glass-border);}"
            ".panel{fill:#ffffff;fill-opacity:0.045;stroke:#ffffff;stroke-opacity:0.14;}"
            f".txt-p{{fill:{p['text_primary']};}}"
            f".txt-s{{fill:{p['text_secondary']};}}"
            f".txt-m{{fill:{p['text_muted']};}}"
            f".accent{{fill:{p['accent']};}}"
            ".pill-bg{fill:#7cf7e4;fill-opacity:0.12;stroke:#7cf7e4;stroke-opacity:0.35;}"
            f".pill-txt{{fill:{p['pill_text']};}}"
            ".metric-bg{fill:#60a5fa;fill-opacity:0.13;stroke:#93c5fd;stroke-opacity:0.34;}"
            f".metric-txt{{fill:{p['text_primary']};}}"
            ".demo-bg{fill:#fbbf24;fill-opacity:0.14;stroke:#fbbf24;stroke-opacity:0.42;}"
            f".demo-txt{{fill:{p['demo_text']};}}"
            ".bar-track{fill:#ffffff;fill-opacity:0.09;}"
            ".bar-tool{fill:url(#glass-tool);}"
            ".bar-model{fill:url(#glass-model);}"
            ".empty-pill{fill:#0d1629;fill-opacity:0.92;stroke:#ffffff;stroke-opacity:0.22;}"
            f".cell-0{{fill:{p['levels'][0]};fill-opacity:0.75;stroke:#ffffff;stroke-opacity:0.07;}}"
            f".cell-1{{fill:{p['levels'][1]};}}"
            f".cell-2{{fill:{p['levels'][2]};}}"
            f".cell-3{{fill:{p['levels'][3]};}}"
            f".cell-4{{fill:{p['levels'][4]};}}"
            f".mark-0{{fill:{p['mark'][0]};}}"
            f".mark-1{{fill:{p['mark'][1]};}}"
            f".mark-2{{fill:{p['mark'][2]};}}"
            f".mark-3{{fill:{p['mark'][3]};}}"
        )

    return (
        ".num{font-variant-numeric:tabular-nums;}"
        f".bg{{fill:{p['bg']};stroke:{p['card_border']};}}"
        f".panel{{fill:{p['panel']};stroke:{p['panel_border']};}}"
        f".txt-p{{fill:{p['text_primary']};}}"
        f".txt-s{{fill:{p['text_secondary']};}}"
        f".txt-m{{fill:{p['text_muted']};}}"
        f".accent{{fill:{p['accent']};}}"
        f".pill-bg{{fill:{p['pill_bg']};stroke:{p['pill_border']};}}"
        f".pill-txt{{fill:{p['pill_text']};}}"
        f".metric-bg{{fill:{p['panel']};stroke:{p['card_border']};}}"
        f".metric-txt{{fill:{p['text_primary']};}}"
        f".demo-bg{{fill:{p['demo_bg']};stroke:{p['demo_border']};}}"
        f".demo-txt{{fill:{p['demo_text']};}}"
        f".bar-track{{fill:{p['bar_track']};}}"
        f".bar-tool{{fill:{p['bar_tool']};}}"
        f".bar-model{{fill:{p['bar_model']};}}"
        f".empty-pill{{fill:{p['empty_bg']};stroke:{p['empty_border']};}}"
        f".cell-0{{fill:{p['levels'][0]};stroke:{p['cell_stroke']};}}"
        f".cell-1{{fill:{p['levels'][1]};}}"
        f".cell-2{{fill:{p['levels'][2]};}}"
        f".cell-3{{fill:{p['levels'][3]};}}"
        f".cell-4{{fill:{p['levels'][4]};}}"
        f".mark-0{{fill:{p['mark'][0]};}}"
        f".mark-1{{fill:{p['mark'][1]};}}"
        f".mark-2{{fill:{p['mark'][2]};}}"
        f".mark-3{{fill:{p['mark'][3]};}}"
    )


def _spend_display(totals: Dict[str, Any], lang: str) -> Tuple[str, str]:
    requests = int(totals.get("requests") or 0)
    cost_priced = bool(totals.get("cost_priced"))
    cost_usd = totals.get("cost_usd")
    unpriced_tokens = int(totals.get("unpriced_tokens") or 0)

    if requests == 0:
        return _t(lang, "dash"), _t(lang, "kpi_spend_empty")
    if not cost_priced or cost_usd is None:
        return _t(lang, "unpriced"), _t(lang, "kpi_spend_unpriced")
    formatted = _format_cost(cost_usd)
    if unpriced_tokens > 0:
        return f"~{formatted}", _t(lang, "kpi_spend_partial")
    return formatted, _t(lang, "kpi_spend_official")


def _estimate_pill_width(text: str, font_size: float = 11.0) -> int:
    width = 0.0
    for ch in text:
        eaw = unicodedata.east_asian_width(ch)
        if eaw in ("W", "F"):
            width += font_size * 1.05
        elif ch in "ilIjtf.,:;|!'` ":
            width += font_size * 0.36
        elif ch.isupper():
            width += font_size * 0.72
        else:
            width += font_size * 0.62
    return max(52, math.ceil(width) + 20)


def render_svg(
    data: Dict[str, Any],
    *,
    theme: str = DEFAULT_THEME,
    lang: str = "en",
) -> str:
    """Render a standalone GitHub-README-ready contribution heatmap SVG."""
    if theme not in VALID_THEMES:
        raise ValueError(f"invalid theme: {theme!r}")
    norm_lang = "zh" if lang == "zh" else "en"

    metric = str(data.get("metric") or DEFAULT_METRIC)
    if metric not in VALID_METRICS:
        metric = DEFAULT_METRIC

    weeks = int(data["weeks"])
    window = data["window"]
    totals = data["totals"]
    days = data["days"]
    top_tools = data.get("top_tools") or []
    top_models = data.get("top_models") or []
    is_demo = bool(data.get("demo"))

    cell, gap, cell_rx = _cell_metrics(weeks)
    step = cell + gap
    grid_w = weeks * step - gap
    grid_h = 7 * step - gap

    pad_x = 24
    panel_pad_x = 16
    label_w = 28
    inner_w = max(560, panel_pad_x * 2 + label_w + grid_w)
    card_w = inner_w + pad_x * 2

    # Vertical layout anchors.
    header_y = 24
    kpi_y = 78
    kpi_h = 62
    heat_y = kpi_y + kpi_h + 14
    month_row_h = 20
    legend_row_h = 26
    heat_h = 16 + month_row_h + grid_h + 10 + legend_row_h + 10
    bottom_y = heat_y + heat_h + 14
    bottom_h = 114
    summary_y = bottom_y + bottom_h + 21
    footer_y = summary_y + 18
    card_h = footer_y + 14

    # Center grid cleanly inside the heatmap panel when weeks is small.
    avail_grid_w = inner_w - panel_pad_x * 2 - label_w
    extra_x = max(0, (avail_grid_w - grid_w) // 2)
    weekday_x = pad_x + panel_pad_x + extra_x
    grid_x = weekday_x + label_w
    grid_y = heat_y + 16 + month_row_h

    title = _t(norm_lang, "title")
    subtitle = _t(
        norm_lang,
        "subtitle",
        start=window["start"],
        end=window["end"],
        tz=window["timezone"],
    )
    spend_val, spend_sub = _spend_display(totals, norm_lang)
    if metric == "cost":
        aria_metric = spend_val
    elif metric == "calls":
        aria_metric = f"{_format_int(int(totals['requests']))} requests"
    else:
        aria_metric = f"{_format_tokens(int(totals['tokens']))} tokens"
    aria = _xml_esc(
        f"{title} ({window['start']} to {window['end']}): {aria_metric}"
    )

    parts: List[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{card_w}" height="{card_h}" '
        f'viewBox="0 0 {card_w} {card_h}" role="img" aria-label="{aria}">',
        f'<title>{aria}</title>',
        '<defs>',
    ]
    if theme == "glass":
        parts.extend([
            '<linearGradient id="glass-bg" x1="0%" y1="0%" x2="100%" y2="100%">',
            '<stop offset="0%" stop-color="#0b1224"/>',
            '<stop offset="52%" stop-color="#101b33"/>',
            '<stop offset="100%" stop-color="#090e1c"/>',
            '</linearGradient>',
            '<linearGradient id="glass-sheen" x1="0%" y1="0%" x2="0%" y2="100%">',
            '<stop offset="0%" stop-color="#a5f3fc" stop-opacity="0.11"/>',
            '<stop offset="40%" stop-color="#ffffff" stop-opacity="0.02"/>',
            '<stop offset="100%" stop-color="#ffffff" stop-opacity="0"/>',
            '</linearGradient>',
            '<linearGradient id="glass-border" x1="0%" y1="0%" x2="100%" y2="100%">',
            '<stop offset="0%" stop-color="#ffffff" stop-opacity="0.28"/>',
            '<stop offset="45%" stop-color="#7dd3fc" stop-opacity="0.18"/>',
            '<stop offset="100%" stop-color="#ffffff" stop-opacity="0.10"/>',
            '</linearGradient>',
            '<radialGradient id="glass-glow-a" cx="18%" cy="0%" r="55%">',
            '<stop offset="0%" stop-color="#22d3ee" stop-opacity="0.16"/>',
            '<stop offset="100%" stop-color="#22d3ee" stop-opacity="0"/>',
            '</radialGradient>',
            '<radialGradient id="glass-glow-b" cx="88%" cy="100%" r="50%">',
            '<stop offset="0%" stop-color="#3b82f6" stop-opacity="0.14"/>',
            '<stop offset="100%" stop-color="#3b82f6" stop-opacity="0"/>',
            '</radialGradient>',
            '<linearGradient id="glass-tool" x1="0%" y1="0%" x2="100%" y2="0%">',
            '<stop offset="0%" stop-color="#0284c7"/>',
            '<stop offset="100%" stop-color="#5eead4"/>',
            '</linearGradient>',
            '<linearGradient id="glass-model" x1="0%" y1="0%" x2="100%" y2="0%">',
            '<stop offset="0%" stop-color="#6366f1"/>',
            '<stop offset="100%" stop-color="#60a5fa"/>',
            '</linearGradient>',
        ])
    parts.extend([
        '</defs>',
        f'<style>{_css_block(theme)}</style>',
        f'<rect class="bg" x="0.5" y="0.5" width="{card_w - 1}" height="{card_h - 1}" '
        f'rx="18" stroke-width="1"/>',
    ])

    if theme == "glass":
        parts.extend([
            f'<rect x="1" y="1" width="{card_w - 2}" height="{card_h - 2}" rx="17" fill="url(#glass-glow-a)"/>',
            f'<rect x="1" y="1" width="{card_w - 2}" height="{card_h - 2}" rx="17" fill="url(#glass-glow-b)"/>',
            f'<rect x="1" y="1" width="{card_w - 2}" height="96" rx="17" fill="url(#glass-sheen)"/>',
            f'<line x1="20" y1="1" x2="{card_w - 20}" y2="1" stroke="#ffffff" stroke-opacity="0.28" stroke-width="1"/>',
        ])

    # Header: 2x2 brand mark + title/subtitle + right pills.
    mark_x = pad_x
    mark_y = header_y + 4
    parts.append('<g>')
    for idx, (dx, dy) in enumerate(((0, 0), (14, 0), (0, 14), (14, 14))):
        parts.append(
            f'<rect class="mark-{idx}" x="{mark_x + dx}" y="{mark_y + dy}" '
            f'width="11" height="11" rx="3"/>'
        )
    parts.append(
        f'<text class="txt-p" x="{mark_x + 36}" y="{header_y + 18}" '
        f'font-family="{_xml_esc(FONT_STACK)}" font-size="18" font-weight="600">'
        f'{_xml_esc(title)}</text>'
    )
    parts.append(
        f'<text class="txt-s" x="{mark_x + 36}" y="{header_y + 36}" '
        f'font-family="{_xml_esc(FONT_STACK)}" font-size="11.5" font-weight="400">'
        f'{_xml_esc(subtitle)}</text>'
    )

    pill_right = card_w - pad_x
    window_text = _t(norm_lang, "window_pill", weeks=weeks)
    win_w = _estimate_pill_width(window_text, 11.0)
    win_x = pill_right - win_w
    parts.append(
        f'<rect class="pill-bg" x="{win_x}" y="{header_y + 7}" width="{win_w}" height="24" rx="12" stroke-width="1"/>'
        f'<text class="pill-txt" x="{win_x + win_w / 2:.1f}" y="{header_y + 23}" text-anchor="middle" '
        f'font-family="{_xml_esc(FONT_STACK)}" font-size="11" font-weight="600">{_xml_esc(window_text)}</text>'
    )
    next_pill_x = win_x
    if is_demo:
        demo_text = _t(norm_lang, "demo_pill")
        demo_w = _estimate_pill_width(demo_text, 11.0)
        demo_x = next_pill_x - demo_w - 8
        parts.append(
            f'<rect class="demo-bg" x="{demo_x}" y="{header_y + 7}" width="{demo_w}" height="24" rx="12" stroke-width="1"/>'
            f'<text class="demo-txt" x="{demo_x + demo_w / 2:.1f}" y="{header_y + 23}" text-anchor="middle" '
            f'font-family="{_xml_esc(FONT_STACK)}" font-size="11" font-weight="600">{_xml_esc(demo_text)}</text>'
        )
        next_pill_x = demo_x
    if metric != "tokens":
        metric_text = _t(norm_lang, "metric_pill_cost" if metric == "cost" else "metric_pill_calls")
        metric_w = _estimate_pill_width(metric_text, 11.0)
        metric_x = next_pill_x - metric_w - 8
        parts.append(
            f'<rect class="metric-bg" x="{metric_x}" y="{header_y + 7}" width="{metric_w}" height="24" rx="12" stroke-width="1"/>'
            f'<text class="metric-txt" x="{metric_x + metric_w / 2:.1f}" y="{header_y + 23}" text-anchor="middle" '
            f'font-family="{_xml_esc(FONT_STACK)}" font-size="11" font-weight="600">{_xml_esc(metric_text)}</text>'
        )
    parts.append('</g>')

    # KPI strip (4 cards).
    kpi_gap = 10
    kpi_w = (inner_w - kpi_gap * 3) / 4.0
    total_window_days = len(days)
    active_days = int(totals["active_days"])
    peak_day = totals.get("peak_day")
    peak_tokens = int(totals.get("peak_tokens") or 0)
    peak_calls = int(totals.get("peak_calls") or 0)
    peak_cost_usd = totals.get("peak_cost_usd")
    peak_metric_day = totals.get("peak_metric_day") or peak_day
    peak_cost_partial = bool(totals.get("peak_cost_partial"))
    current_streak = int(totals.get("current_streak_days", totals.get("current_streak", 0)))
    longest_streak = int(totals.get("longest_streak_days", totals.get("longest_streak", 0)))

    if metric == "cost":
        if peak_metric_day and peak_cost_usd is not None:
            peak_cost_txt = _format_cost(peak_cost_usd)
            if peak_cost_partial:
                peak_cost_txt = f"~{peak_cost_txt}"
            active_sub = _t(norm_lang, "kpi_peak_cost_sub", cost=peak_cost_txt, day=peak_metric_day[5:])
        elif int(totals["requests"]) > 0 and not bool(totals.get("cost_priced")):
            active_sub = _t(norm_lang, "kpi_no_priced_peak")
        else:
            active_sub = _t(norm_lang, "kpi_no_peak")
        kpi_first = (_t(norm_lang, "kpi_spend"), spend_val, spend_sub)
        kpi_second = (
            _t(norm_lang, "kpi_tokens"),
            _format_tokens(int(totals["tokens"])),
            _t(norm_lang, "kpi_requests_sub", n=_format_int(int(totals["requests"]))),
        )
    elif metric == "calls":
        if peak_metric_day and peak_calls > 0:
            active_sub = _t(
                norm_lang,
                "kpi_peak_calls_sub",
                calls=_format_int(peak_calls),
                day=peak_metric_day[5:],
            )
        else:
            active_sub = _t(norm_lang, "kpi_no_peak")
        kpi_first = (
            _t(norm_lang, "kpi_calls"),
            _format_int(int(totals["requests"])),
            _t(norm_lang, "kpi_tokens_sub", tokens=_format_tokens(int(totals["tokens"]))),
        )
        kpi_second = (_t(norm_lang, "kpi_spend"), spend_val, spend_sub)
    else:
        active_sub = (
            _t(norm_lang, "kpi_peak_sub", tokens=_format_tokens(peak_tokens), day=peak_day[5:])
            if peak_day and peak_tokens > 0
            else _t(norm_lang, "kpi_no_peak")
        )
        kpi_first = (
            _t(norm_lang, "kpi_tokens"),
            _format_tokens(int(totals["tokens"])),
            _t(norm_lang, "kpi_requests_sub", n=_format_int(int(totals["requests"]))),
        )
        kpi_second = (_t(norm_lang, "kpi_spend"), spend_val, spend_sub)

    kpis = (
        kpi_first,
        kpi_second,
        (
            _t(norm_lang, "kpi_active"),
            f"{active_days} / {total_window_days}",
            active_sub,
        ),
        (
            _t(norm_lang, "kpi_streak"),
            _t(norm_lang, "streak_fmt", n=current_streak),
            _t(norm_lang, "kpi_longest_sub", n=longest_streak),
        ),
    )
    for idx, (k_label, k_val, k_sub) in enumerate(kpis):
        kx = pad_x + idx * (kpi_w + kpi_gap)
        parts.append(
            f'<g>'
            f'<rect class="panel" x="{kx:.1f}" y="{kpi_y}" width="{kpi_w:.1f}" height="{kpi_h}" '
            f'rx="12" stroke-width="1"/>'
            f'<text class="txt-m" x="{kx + 12:.1f}" y="{kpi_y + 18}" '
            f'font-family="{_xml_esc(FONT_STACK)}" font-size="9.5" font-weight="600" '
            f'letter-spacing="0.4">{_xml_esc(k_label)}</text>'
            f'<text class="txt-p num" x="{kx + 12:.1f}" y="{kpi_y + 39}" '
            f'font-family="{_xml_esc(FONT_STACK)}" font-size="17" font-weight="700">'
            f'{_xml_esc(k_val)}</text>'
            f'<text class="txt-s num" x="{kx + 12:.1f}" y="{kpi_y + 53}" '
            f'font-family="{_xml_esc(FONT_STACK)}" font-size="9.5" font-weight="400">'
            f'{_xml_esc(k_sub)}</text>'
            f'</g>'
        )

    # Heatmap panel.
    parts.append(
        f'<rect class="panel" x="{pad_x}" y="{heat_y}" width="{inner_w}" height="{heat_h}" '
        f'rx="14" stroke-width="1"/>'
    )

    # Month headers with anti-overlap spacing guard.
    month_names = _MONTH_NAMES[norm_lang]
    if days:
        grid_start_d = date.fromisoformat(days[0]["date"])
        last_month_key: Optional[Tuple[int, int]] = None
        last_label_x = -999
        min_month_gap = 34
        for col in range(weeks):
            col_start = grid_start_d + timedelta(days=col * 7)
            # Detect month boundary inside this column (prefer the 1st if present).
            col_month_key = (col_start.year, col_start.month)
            label_month = col_start.month
            for offset in range(7):
                d_cur = col_start + timedelta(days=offset)
                if d_cur.day == 1 and d_cur <= date.fromisoformat(window["end"]):
                    col_month_key = (d_cur.year, d_cur.month)
                    label_month = d_cur.month
                    break
            if col == 0 or col_month_key != last_month_key:
                lx = grid_x + col * step
                if lx - last_label_x >= min_month_gap:
                    parts.append(
                        f'<text class="txt-s" x="{lx}" y="{heat_y + 28}" '
                        f'font-family="{_xml_esc(FONT_STACK)}" font-size="10.5" font-weight="500">'
                        f'{_xml_esc(month_names[label_month - 1])}</text>'
                    )
                    last_label_x = lx
                last_month_key = col_month_key

    # Weekday labels (Mon/Wed/Fri or 一/三/五).
    for row_idx, wd_label in _WEEKDAY_LABELS[norm_lang].items():
        ly = grid_y + row_idx * step + cell * 0.72
        parts.append(
            f'<text class="txt-m" x="{weekday_x}" y="{ly:.1f}" '
            f'font-family="{_xml_esc(FONT_STACK)}" font-size="10" font-weight="500">'
            f'{_xml_esc(wd_label)}</text>'
        )

    # Contribution grid cells.
    parts.append('<g>')
    if days:
        grid_start_d = date.fromisoformat(days[0]["date"])
        for entry in days:
            d_obj = date.fromisoformat(entry["date"])
            delta_days = (d_obj - grid_start_d).days
            col = delta_days // 7
            row = delta_days % 7
            cx = grid_x + col * step
            cy = grid_y + row * step
            lvl = max(0, min(4, int(entry["level"])))
            stroke_attr = ' stroke-width="0.75"' if lvl == 0 else ''
            entry_tok = int(entry["tokens"])
            entry_req = int(entry["requests"])
            if metric == "cost":
                entry_priced = bool(entry.get("cost_priced", True))
                entry_cost = entry.get("cost_usd")
                entry_unpriced = int(entry.get("unpriced_tokens") or 0)
                if entry_req == 0:
                    tip_raw = _t(
                        norm_lang,
                        "tooltip_cost",
                        day=entry["date"],
                        cost=_t(norm_lang, "dash"),
                        tokens=_format_tokens(entry_tok),
                        requests=_format_int(entry_req),
                    )
                elif not entry_priced or entry_cost is None:
                    tip_raw = _t(
                        norm_lang,
                        "tooltip_cost_unpriced",
                        day=entry["date"],
                        unpriced=_t(norm_lang, "unpriced"),
                        tokens=_format_tokens(entry_tok),
                        requests=_format_int(entry_req),
                    )
                elif entry_unpriced > 0:
                    tip_raw = _t(
                        norm_lang,
                        "tooltip_cost_partial",
                        day=entry["date"],
                        cost=_format_cost(entry_cost),
                        tokens=_format_tokens(entry_tok),
                        requests=_format_int(entry_req),
                    )
                else:
                    tip_raw = _t(
                        norm_lang,
                        "tooltip_cost",
                        day=entry["date"],
                        cost=_format_cost(entry_cost),
                        tokens=_format_tokens(entry_tok),
                        requests=_format_int(entry_req),
                    )
            elif metric == "calls":
                tip_raw = _t(
                    norm_lang,
                    "tooltip_calls",
                    day=entry["date"],
                    requests=_format_int(entry_req),
                    tokens=_format_tokens(entry_tok),
                )
            else:
                tip_raw = _t(
                    norm_lang,
                    "tooltip",
                    day=entry["date"],
                    tokens=_format_tokens(entry_tok),
                    requests=_format_int(entry_req),
                )
            tip = _xml_esc(tip_raw)
            parts.append(
                f'<rect class="cell-{lvl}" x="{cx}" y="{cy}" width="{cell}" height="{cell}" '
                f'rx="{cell_rx}"{stroke_attr}><title>{tip}</title></rect>'
            )
    parts.append('</g>')

    # Honest empty-state / unpriced-state overlay.
    if int(totals["tokens"]) == 0 and int(totals["requests"]) == 0:
        msg = _t(norm_lang, "empty_overlay")
        msg_w = max(220, _estimate_pill_width(msg, 11.5) + 18)
        msg_x = grid_x + (grid_w - msg_w) / 2.0
        msg_y = grid_y + (grid_h - 30) / 2.0
        parts.append(
            f'<rect class="empty-pill" x="{msg_x:.1f}" y="{msg_y:.1f}" '
            f'width="{msg_w}" height="30" rx="15" stroke-width="1"/>'
            f'<text class="txt-s" x="{msg_x + msg_w / 2.0:.1f}" y="{msg_y + 19:.1f}" '
            f'text-anchor="middle" font-family="{_xml_esc(FONT_STACK)}" '
            f'font-size="11.5" font-weight="500">{_xml_esc(msg)}</text>'
        )
    elif metric == "cost" and not bool(totals.get("cost_priced")):
        msg = _t(norm_lang, "unpriced_overlay")
        msg_w = max(220, _estimate_pill_width(msg, 11.5) + 18)
        msg_x = grid_x + (grid_w - msg_w) / 2.0
        msg_y = grid_y + (grid_h - 30) / 2.0
        parts.append(
            f'<rect class="empty-pill" x="{msg_x:.1f}" y="{msg_y:.1f}" '
            f'width="{msg_w}" height="30" rx="15" stroke-width="1"/>'
            f'<text class="txt-s" x="{msg_x + msg_w / 2.0:.1f}" y="{msg_y + 19:.1f}" '
            f'text-anchor="middle" font-family="{_xml_esc(FONT_STACK)}" '
            f'font-size="11.5" font-weight="500">{_xml_esc(msg)}</text>'
        )

    # Bottom row inside heatmap panel: peak note (left) + 5-level legend (right).
    leg_y = grid_y + grid_h + 15
    peak_note: Optional[str] = None
    if metric == "cost":
        if peak_metric_day and peak_cost_usd is not None:
            note_key = "peak_note_cost_partial" if peak_cost_partial else "peak_note_cost"
            peak_note = _t(norm_lang, note_key, day=peak_metric_day, cost=_format_cost(peak_cost_usd))
        elif int(totals["requests"]) > 0 and not bool(totals.get("cost_priced")) and peak_day:
            peak_note = _t(norm_lang, "peak_note_cost_unpriced", day=peak_day, unpriced=_t(norm_lang, "unpriced"))
    elif metric == "calls":
        if peak_metric_day and peak_calls > 0:
            peak_note = _t(norm_lang, "peak_note_calls", day=peak_metric_day, calls=_format_int(peak_calls))
    else:
        if peak_day and peak_tokens > 0:
            peak_note = _t(norm_lang, "peak_note", day=peak_day, tokens=_format_tokens(peak_tokens))
    if peak_note:
        parts.append(
            f'<text class="txt-m num" x="{pad_x + panel_pad_x}" y="{leg_y + 10}" '
            f'font-family="{_xml_esc(FONT_STACK)}" font-size="10.5">{_xml_esc(peak_note)}</text>'
        )

    leg_cell = 11
    leg_gap = 3
    more_txt = _t(norm_lang, "more")
    less_txt = _t(norm_lang, "less")
    right_edge = pad_x + inner_w - panel_pad_x
    more_x = right_edge
    swatches_w = 5 * leg_cell + 4 * leg_gap
    more_est = 32 if norm_lang == "en" else 18
    swatches_x = more_x - more_est - swatches_w
    less_x = swatches_x - 7
    parts.append(
        f'<text class="txt-m" x="{less_x}" y="{leg_y + 9.5}" text-anchor="end" '
        f'font-family="{_xml_esc(FONT_STACK)}" font-size="10">{_xml_esc(less_txt)}</text>'
    )
    for lvl in range(5):
        sx = swatches_x + lvl * (leg_cell + leg_gap)
        stroke_attr = ' stroke-width="0.75"' if lvl == 0 else ''
        parts.append(
            f'<rect class="cell-{lvl}" x="{sx}" y="{leg_y}" width="{leg_cell}" height="{leg_cell}" '
            f'rx="2.5"{stroke_attr}/>'
        )
    parts.append(
        f'<text class="txt-m" x="{more_x}" y="{leg_y + 9.5}" text-anchor="end" '
        f'font-family="{_xml_esc(FONT_STACK)}" font-size="10">{_xml_esc(more_txt)}</text>'
    )

    # Bottom row: Top Tools & Top Models side-by-side panels.
    panel_gap = 12
    sub_w = (inner_w - panel_gap) / 2.0

    def _render_breakdown(
        x: float,
        heading: str,
        rows: Sequence[Dict[str, Any]],
        label_key: str,
        bar_cls: str,
    ) -> None:
        parts.append(
            f'<rect class="panel" x="{x:.1f}" y="{bottom_y}" width="{sub_w:.1f}" height="{bottom_h}" '
            f'rx="14" stroke-width="1"/>'
            f'<text class="txt-m" x="{x + 14:.1f}" y="{bottom_y + 20}" '
            f'font-family="{_xml_esc(FONT_STACK)}" font-size="9.5" font-weight="600" '
            f'letter-spacing="0.4">{_xml_esc(heading)}</text>'
        )
        if not rows:
            parts.append(
                f'<text class="txt-m" x="{x + 14:.1f}" y="{bottom_y + 52}" '
                f'font-family="{_xml_esc(FONT_STACK)}" font-size="11.5">{_xml_esc(_t(norm_lang, "no_data"))}</text>'
            )
            return

        row_y = bottom_y + 39
        name_x = x + 14
        bar_w = max(60.0, sub_w * 0.24)
        bar_x = x + sub_w - 14 - 48 - bar_w
        pct_x = x + sub_w - 14

        def _item_metric_val(item: Dict[str, Any]) -> float:
            if metric == "cost":
                if not bool(item.get("cost_priced", True)) or item.get("cost_usd") is None:
                    return 0.0
                return float(item.get("cost_usd") or 0.0)
            if metric == "calls":
                return float(item.get("calls", item.get("requests")) or 0)
            return float(item.get("tokens") or 0)

        max_val = max((_item_metric_val(r) for r in rows), default=0.0) or 1.0
        max_cols = 20 if sub_w < 300 else 28

        for item in rows[:4]:
            raw_lbl = item.get(label_key) or "unknown"
            lbl = _truncate_label(raw_lbl, max_cols)
            metric_val = _item_metric_val(item)
            share = float(item.get("share_pct") or 0.0)
            fill_w = 0.0 if metric_val <= 0 else max(3.0, bar_w * (metric_val / max_val))
            if metric == "cost" and int(item.get("requests") or 0) > 0 and not bool(item.get("cost_priced", True)):
                pct_label = _t(norm_lang, "unpriced")
                pct_font = FONT_STACK
            elif metric == "cost" and int(item.get("unpriced_tokens") or 0) > 0:
                pct_label = f"~{share:.1f}%"
                pct_font = MONO_STACK
            else:
                pct_label = f"{share:.1f}%"
                pct_font = MONO_STACK
            parts.append(
                f'<text class="txt-p" x="{name_x:.1f}" y="{row_y}" '
                f'font-family="{_xml_esc(MONO_STACK if label_key == "model" else FONT_STACK)}" '
                f'font-size="10.5" font-weight="500">{_xml_esc(lbl)}</text>'
                f'<rect class="bar-track" x="{bar_x:.1f}" y="{row_y - 7.5:.1f}" '
                f'width="{bar_w:.1f}" height="6" rx="3"/>'
                f'<rect class="{bar_cls}" x="{bar_x:.1f}" y="{row_y - 7.5:.1f}" '
                f'width="{fill_w:.1f}" height="6" rx="3"/>'
                f'<text class="txt-s num" x="{pct_x:.1f}" y="{row_y}" text-anchor="end" '
                f'font-family="{_xml_esc(pct_font)}" font-size="10">{_xml_esc(pct_label)}</text>'
            )
            row_y += 20

    _render_breakdown(pad_x, _t(norm_lang, "top_tools"), top_tools, "label", "bar-tool")
    _render_breakdown(pad_x + sub_w + panel_gap, _t(norm_lang, "top_models"), top_models, "model", "bar-model")

    # Privacy-safe streak & active-days summary row (exact tabular numbers).
    summary_left = _t(
        norm_lang,
        "summary_stats",
        active=active_days,
        total=total_window_days,
        current=current_streak,
        longest=longest_streak,
    )
    parts.append(
        f'<text class="txt-s num" x="{pad_x}" y="{summary_y}" '
        f'font-family="{_xml_esc(FONT_STACK)}" font-size="10.5" font-weight="500">'
        f'{_xml_esc(summary_left)}</text>'
    )
    unpriced_tokens_total = int(totals.get("unpriced_tokens") or 0)
    if metric == "cost" and unpriced_tokens_total > 0 and bool(totals.get("cost_priced")):
        summary_right = _t(norm_lang, "summary_unpriced", tokens=_format_tokens(unpriced_tokens_total))
        parts.append(
            f'<text class="txt-m num" x="{card_w - pad_x}" y="{summary_y}" text-anchor="end" '
            f'font-family="{_xml_esc(FONT_STACK)}" font-size="10">'
            f'{_xml_esc(summary_right)}</text>'
        )

    # Footer (plain text domain, no http:// or https://).
    footer_left = _t(norm_lang, "footer_left") + (_t(norm_lang, "footer_demo") if is_demo else "")
    footer_right = _t(norm_lang, "footer_right")
    parts.append(
        f'<text class="txt-m" x="{pad_x}" y="{footer_y}" '
        f'font-family="{_xml_esc(FONT_STACK)}" font-size="10">{_xml_esc(footer_left)}</text>'
        f'<text class="txt-m" x="{card_w - pad_x}" y="{footer_y}" text-anchor="end" '
        f'font-family="{_xml_esc(MONO_STACK)}" font-size="10">{_xml_esc(footer_right)}</text>'
    )

    parts.append('</svg>\n')
    return "".join(parts)


def _atomic_write_text(path_str: str, content: str) -> None:
    target = os.path.abspath(os.path.expanduser(path_str))
    parent = os.path.dirname(target)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp_path: Optional[str] = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            dir=parent or ".",
            prefix=".tokens-heatmap-",
            suffix=".tmp",
            delete=False,
        ) as handle:
            tmp_path = handle.name
            handle.write(content)
            handle.flush()
        try:
            os.chmod(tmp_path, 0o644)
        except OSError:
            pass
        os.replace(tmp_path, target)
        tmp_path = None
    finally:
        if tmp_path is not None:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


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


def _build_help_parser(lang: str) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="tokens heatmap",
        description=_t(lang, "help_desc"),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=_t(lang, "help_examples"),
    )
    parser.add_argument("--weeks", type=int, default=DEFAULT_WEEKS, help=_t(lang, "help_weeks"))
    parser.add_argument("--theme", choices=VALID_THEMES, default=DEFAULT_THEME, help=_t(lang, "help_theme"))
    parser.add_argument("--metric", choices=VALID_METRICS, default=DEFAULT_METRIC, help=_t(lang, "help_metric"))
    parser.add_argument("--source", action="append", help=_t(lang, "help_source"))
    parser.add_argument("--timezone", metavar="ZONE", help=_t(lang, "help_timezone"))
    parser.add_argument("--lang", choices=lang_module.SUPPORTED, help=_t(lang, "help_lang"))
    parser.add_argument("--output", metavar="PATH", help=_t(lang, "help_output"))
    parser.add_argument("--json", action="store_true", help=_t(lang, "help_json"))
    parser.add_argument("--demo", action="store_true", help=_t(lang, "help_demo"))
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
        if not removed_cmd and tok == "heatmap":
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
        "weeks": DEFAULT_WEEKS,
        "theme": DEFAULT_THEME,
        "metric": DEFAULT_METRIC,
        "sources": [],
        "timezone": None,
        "lang": None,
        "output": None,
        "json": False,
        "demo": False,
        "no_cache": False,
    }
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok == "--demo":
            opts["demo"] = True
            i += 1
            continue
        if tok == "--json":
            opts["json"] = True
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

        if flag == "--weeks":
            if not _ASCII_DIGITS_RE.fullmatch(value):
                return None, _fail(lang, "err_invalid_weeks", value=repr(value))
            parsed_weeks = int(value)
            if parsed_weeks < MIN_WEEKS or parsed_weeks > MAX_WEEKS:
                return None, _fail(lang, "err_invalid_weeks", value=repr(value))
            opts["weeks"] = parsed_weeks
        elif flag == "--theme":
            if value not in VALID_THEMES:
                return None, _fail(lang, "err_invalid_theme", value=repr(value))
            opts["theme"] = value
        elif flag == "--metric":
            if value not in VALID_METRICS:
                return None, _fail(lang, "err_invalid_metric", value=repr(value))
            opts["metric"] = value
        elif flag == "--source":
            if value != "auto" and value not in valid_sources:
                choices = ", ".join(sorted(valid_sources) + ["auto"])
                return None, _fail(lang, "err_invalid_source", value=repr(value), choices=choices)
            opts["sources"].append(value)
        elif flag == "--timezone":
            opts["timezone"] = value
        elif flag == "--lang":
            if value not in lang_module.SUPPORTED:
                return None, _fail(lang, "err_invalid_lang", value=repr(value))
            opts["lang"] = value
            lang = value
        elif flag == "--output":
            if not _validate_output_path(value):
                return None, _fail(lang, "err_invalid_output", value=repr(value))
            opts["output"] = value

    opts["lang"] = opts["lang"] or lang
    return opts, 0


def _ensure_utf8_stdio() -> None:
    """Reconfigure non-UTF-8 text stdio streams unless PYTHONIOENCODING is set."""
    if os.environ.get("PYTHONIOENCODING"):
        return
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if not callable(reconfigure):
            continue
        encoding = (getattr(stream, "encoding", None) or "").lower().replace("_", "-")
        if encoding and encoding not in ("utf-8", "utf8"):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError, AttributeError):
                pass


def run_cli(
    raw_argv: Sequence[str],
    *,
    records_loader: Optional[Callable[..., List[Dict[str, Any]]]] = None,
    today: Optional[date] = None,
) -> int:
    """Entry point for ``tokens heatmap``."""
    _ensure_utf8_stdio()
    from . import sources as source_registry

    valid_sources = sorted(source_registry.NAMES)
    opts, rc = _parse_argv(raw_argv, valid_sources)
    if opts is None:
        return rc

    try:
        tz_obj, tz_label = _resolve_tz(opts["timezone"])
    except ValueError:
        return _fail(opts["lang"], "err_invalid_tz", value=repr(opts["timezone"]))

    explicit_sources = [s for s in opts["sources"] if s != "auto"]
    if opts["demo"]:
        records = build_demo_records(
            weeks=opts["weeks"],
            today=today,
            tz_name=tz_obj,
            sources=explicit_sources or None,
        )
        selected_sources: Optional[List[str]] = explicit_sources or None
    else:
        resolved_sources, _detected, _skipped, _auto = source_registry.resolve(
            opts["sources"] or config.DEFAULT_SOURCES
        )
        selected_sources = resolved_sources if opts["sources"] else None
        if records_loader is not None:
            records = records_loader(sources=resolved_sources, use_cache=not opts["no_cache"])
        elif not resolved_sources:
            records = []
        else:
            from . import readers
            try:
                records = readers.read_all(sources=resolved_sources, use_cache=not opts["no_cache"])
            except readers.CollectionIncompleteError:
                print(_t(opts["lang"], "err_incomplete"), file=sys.stderr)
                return 1

    data = build_heatmap(
        records,
        weeks=opts["weeks"],
        metric=opts["metric"],
        sources=selected_sources,
        today=today,
        tz_name=tz_obj if not opts["timezone"] else tz_label,
        demo=opts["demo"],
    )

    payload = (
        json.dumps(data, ensure_ascii=False, indent=2) + "\n"
        if opts["json"]
        else render_svg(data, theme=opts["theme"], lang=opts["lang"])
    )

    output_arg = opts["output"]
    if output_arg and output_arg != "-":
        try:
            _atomic_write_text(output_arg, payload)
        except OSError as exc:
            print(_t(opts["lang"], "err_write_failed", path=output_arg, error=exc), file=sys.stderr)
            return 1
        print(_t(opts["lang"], "saved", path=output_arg))
        return 0

    sys.stdout.write(payload)
    sys.stdout.flush()
    return 0
