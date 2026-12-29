"""Local, privacy-safe Shields.io-style SVG badge generator (`tokens badge`).

Guarantees:
- Zero network requests, zero external fonts/images/URLs (only SVG xmlns).
- Strictly read-only with respect to local AI CLI logs.
- Privacy-safe: renders ONLY aggregate counts, rates, or streak length.
  Prompts, conversation text, repo/project names, session IDs, and file paths
  never enter the SVG or JSON output.
- Honest pricing: when requests exist but all tokens are unpriced, the ``cost``
  badge displays ``unpriced`` (EN) or ``待定价`` (ZH) instead of ``$0.00``.
- Pure Python stdlib SVG rendering with accurate ASCII + CJK width estimation
  and strict XML escaping.
- Localized single-line exit-2 validation errors (EN and ZH).
"""
from __future__ import annotations

import argparse
from datetime import date, datetime, timedelta, tzinfo
from decimal import Decimal, ROUND_HALF_UP
import json
import math
import os
import sys
import tempfile
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple, Union
import unicodedata
from xml.sax.saxutils import escape as xml_escape
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import config, lang as lang_module

BADGE_SCHEMA = 1
VALID_METRICS = ("tokens", "cost", "cache", "streak")
VALID_PERIODS = ("day", "week", "month", "all")
VALID_STYLES = ("flat", "pill", "glass")
VALID_THEMES = ("dark", "light", "auto")

PERIOD_DAYS: Dict[str, Optional[int]] = {
    "day": 1,
    "week": 7,
    "month": 30,
    "all": None,
}

BADGE_HEIGHT = 20
STYLE_RX = {
    "flat": 4,
    "pill": 10,
    "glass": 10,
}
FONT_SIZE = 11
SEGMENT_PAD_X = 8
MIN_SEGMENT_WIDTH = 24
FONT_STACK = (
    'Verdana, Geneva, "DejaVu Sans", "PingFang SC", '
    '"Hiragino Sans GB", "Microsoft YaHei", sans-serif'
)

PALETTES = {
    "dark": {
        "label_bg": "#1c1c1e",
        "label_text": "#f5f5f7",
        "value_bg": "#0a84ff",
        "value_text": "#ffffff",
        "border": "#3a3a3c",
    },
    "light": {
        "label_bg": "#f2f2f7",
        "label_text": "#1c1c1e",
        "value_bg": "#007aff",
        "value_text": "#ffffff",
        "border": "#d1d1d6",
    },
}

GLASS_PALETTES = {
    "dark": {
        "label_bg": "#1c2026",
        "label_text": "#e8ecf1",
        "value_bg": "#233042",
        "value_text": "#d8eaff",
        "bg_opacity": "0.88",
        "border": "#ffffff",
        "border_opacity": "0.18",
        "divider": "#ffffff",
        "divider_opacity": "0.14",
        "specular": "#ffffff",
        "specular_opacity": "0.24",
        "rim": "#000000",
        "rim_opacity": "0.28",
    },
    "light": {
        "label_bg": "#f3f5f8",
        "label_text": "#1c222a",
        "value_bg": "#e4ecf6",
        "value_text": "#0f4c81",
        "bg_opacity": "0.90",
        "border": "#1d232b",
        "border_opacity": "0.16",
        "divider": "#1d232b",
        "divider_opacity": "0.10",
        "specular": "#ffffff",
        "specular_opacity": "0.88",
        "rim": "#1d232b",
        "rim_opacity": "0.06",
    },
}

DEFAULT_LABELS = {
    "en": {
        "tokens": "AI tokens",
        "cost": "AI spend",
        "cache": "cache hit",
        "streak": "coding streak",
    },
    "zh": {
        "tokens": "AI 用量",
        "cost": "AI 花费",
        "cache": "缓存命中",
        "streak": "连续编码",
    },
}

DEMO_VALUES: Dict[str, Dict[str, Any]] = {
    "tokens": {
        "day": 4_280_000,
        "week": 31_640_000,
        "month": 124_800_000,
        "all": 892_400_000,
    },
    "cost": {
        "day": Decimal("1.85"),
        "week": Decimal("11.42"),
        "month": Decimal("40.30"),
        "all": Decimal("268.90"),
    },
    "cache": {
        "day": 0.81,
        "week": 0.83,
        "month": 0.84,
        "all": 0.79,
    },
    "streak": {
        "day": 18,
        "week": 18,
        "month": 18,
        "all": 18,
    },
}

_MILLION = Decimal(1_000_000)
_CENT = Decimal("0.01")

_VALUE_FLAGS = frozenset({
    "--metric",
    "--period",
    "--style",
    "--theme",
    "--label",
    "--source",
    "--output",
    "--lang",
    "--timezone",
})

_TEXT = {
    "en": {
        "prefix": "error: ",
        "unpriced": "unpriced",
        "dash": "—",
        "streak_fmt": "{n}d",
        "help_desc": (
            "Generate a local, privacy-safe Shields.io-style SVG badge "
            "for GitHub profiles and project READMEs."
        ),
        "help_metric": "metric to show: tokens (default), cost, cache, or streak",
        "help_period": "window for tokens/cost/cache: day, week, month (default), or all",
        "help_style": "badge shape: flat (default, rx=4), pill (rx=10), or glass (liquid glass capsule, rx=10)",
        "help_theme": "color palette: dark (default), light, or auto (adapts to light/dark preference)",
        "help_label": "custom left-side label text (XML-escaped)",
        "help_source": "limit to a tool source (repeatable)",
        "help_demo": "use deterministic sample values without reading local logs",
        "help_output": "write output atomically to PATH, or '-' for stdout (default)",
        "help_json": "print badge metadata as JSON instead of SVG",
        "help_lang": "output language (en or zh)",
        "help_timezone": "IANA timezone name (e.g. UTC, Asia/Shanghai)",
        "help_no_cache": "bypass the reader cache",
        "help_examples": (
            "Examples:\n"
            "  tokens badge --demo --output badge.svg\n"
            "  tokens badge --metric cost --period month --style glass --theme auto\n"
            "  tokens badge --metric streak --lang zh --json"
        ),
        "err_invalid_metric": "invalid value for --metric: {value}; choose from tokens, cost, cache, streak",
        "err_invalid_period": "invalid value for --period: {value}; choose from day, week, month, all",
        "err_invalid_style": "invalid value for --style: {value}; choose from flat, pill, glass",
        "err_invalid_theme": "invalid value for --theme: {value}; choose from dark, light, auto",
        "err_invalid_label": "invalid value for --label: must be non-empty without control characters",
        "err_invalid_output": "invalid value for --output: {value}; must be a valid path without control characters",
        "err_invalid_source": "invalid value for --source: {value}; choose from {choices}",
        "err_invalid_lang": "invalid value for --lang: {value}; choose from en, zh",
        "err_invalid_tz": "invalid value for --timezone: {value}; expected an IANA zone name such as Europe/Berlin",
        "err_missing_value": "missing value for {flag}",
        "err_unrecognized": "unrecognized argument: {args}",
        "err_incomplete": "Local log collection is incomplete; no badge was generated.",
        "err_write_failed": "Could not write badge to {path}: {error}",
    },
    "zh": {
        "prefix": "参数错误：",
        "unpriced": "待定价",
        "dash": "—",
        "streak_fmt": "{n} 天",
        "help_desc": (
            "生成本地、隐私安全的 Shields.io 风格 SVG 徽章，"
            "适合放进 GitHub 主页或项目 README。"
        ),
        "help_metric": "展示指标：tokens（默认）、cost、cache 或 streak",
        "help_period": "tokens/cost/cache 统计窗口：day、week、month（默认）或 all",
        "help_style": "徽章形状：flat（默认，rx=4）、pill（rx=10）或 glass（液态玻璃胶囊，rx=10）",
        "help_theme": "配色主题：dark（默认）、light 或 auto（自动跟随浅色/深色模式）",
        "help_label": "自定义左侧标签文案（自动进行 XML 转义）",
        "help_source": "仅统计指定工具来源（可重复）",
        "help_demo": "使用确定性示例数值，不读取本机日志",
        "help_output": "原子写入到指定路径，或传 '-' 输出到标准输出（默认）",
        "help_json": "输出结构化 JSON 元数据（不含原始 SVG）",
        "help_lang": "输出语言（en 或 zh）",
        "help_timezone": "IANA 时区名称（例如 UTC、Asia/Shanghai）",
        "help_no_cache": "跳过读取器缓存",
        "help_examples": (
            "示例：\n"
            "  tokens badge --demo --output badge.svg\n"
            "  tokens badge --metric cost --period month --style glass --theme auto\n"
            "  tokens badge --metric streak --lang zh --json"
        ),
        "err_invalid_metric": "--metric 的值 {value} 无效；可选值：tokens、cost、cache、streak",
        "err_invalid_period": "--period 的值 {value} 无效；可选值：day、week、month、all",
        "err_invalid_style": "--style 的值 {value} 无效；可选值：flat、pill、glass",
        "err_invalid_theme": "--theme 的值 {value} 无效；可选值：dark、light、auto",
        "err_invalid_label": "--label 的值无效；不能为空且不能包含控制字符",
        "err_invalid_output": "--output 的值 {value} 无效；必须是不含控制字符的有效路径",
        "err_invalid_source": "--source 的值 {value} 无效；可选值：{choices}",
        "err_invalid_lang": "--lang 的值 {value} 无效；可选值：en、zh",
        "err_invalid_tz": "--timezone 的值 {value} 无效；应为 IANA 时区名称，例如 Europe/Berlin",
        "err_missing_value": "{flag} 缺少参数值",
        "err_unrecognized": "无法识别的参数：{args}",
        "err_incomplete": "本地日志采集不完整，未能生成徽章。",
        "err_write_failed": "无法将徽章写入 {path}：{error}",
    },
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


def _has_control_chars(text: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in text)


def _validate_label(value: str) -> bool:
    if not isinstance(value, str):
        return False
    if _has_control_chars(value):
        return False
    return bool(value.strip())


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


def _format_cost(amount: Decimal) -> str:
    quantized = amount.quantize(_CENT, rounding=ROUND_HALF_UP)
    if quantized >= Decimal("1000"):
        return f"${quantized:,.2f}"
    return f"${quantized:.2f}"


def _format_cache(rate: Optional[float], lang: str) -> str:
    if rate is None:
        return _t(lang, "dash")
    pct = int(round(max(0.0, min(1.0, rate)) * 100))
    return f"{pct}%"


def _format_streak(days: int, lang: str) -> str:
    return _t(lang, "streak_fmt", n=max(0, int(days)))


def _xml_esc(value: str) -> str:
    return xml_escape(str(value), {'"': "&quot;", "'": "&apos;"})


def estimate_text_width(text: str, font_size: float = FONT_SIZE) -> float:
    """Conservative SVG text width estimate supporting ASCII and CJK glyphs."""
    total = 0.0
    for ch in str(text):
        eaw = unicodedata.east_asian_width(ch)
        if eaw in ("W", "F"):
            total += font_size * 1.05
        elif ch in "ilIjtf.,:;|!'` ":
            total += font_size * 0.36
        elif ch in "MWmw@%#&":
            total += font_size * 0.85
        elif ch.isupper():
            total += font_size * 0.72
        elif ch in "—–→←":
            total += font_size * 0.95
        else:
            total += font_size * 0.62
    return total


def badge_dimensions(label: str, value: str) -> Tuple[int, int, int, int]:
    """Return ``(label_width, value_width, total_width, height)`` in px."""
    label_w = max(MIN_SEGMENT_WIDTH, math.ceil(estimate_text_width(label)) + SEGMENT_PAD_X * 2)
    value_w = max(MIN_SEGMENT_WIDTH, math.ceil(estimate_text_width(value)) + SEGMENT_PAD_X * 2)
    return label_w, value_w, label_w + value_w, BADGE_HEIGHT


def _auto_css_block(style: str) -> str:
    """Build inline CSS custom-property rules for ``--theme auto``."""
    if style == "glass":
        lt = GLASS_PALETTES["light"]
        dk = GLASS_PALETTES["dark"]
        return (
            f":root{{--lbg:{lt['label_bg']};--ltx:{lt['label_text']};"
            f"--vbg:{lt['value_bg']};--vtx:{lt['value_text']};"
            f"--bg-o:{lt['bg_opacity']};"
            f"--bdr:{lt['border']};--bdr-o:{lt['border_opacity']};"
            f"--div:{lt['divider']};--div-o:{lt['divider_opacity']};"
            f"--spec:{lt['specular']};--spec-o:{lt['specular_opacity']};"
            f"--rim:{lt['rim']};--rim-o:{lt['rim_opacity']}}}"
            f"@media (prefers-color-scheme: dark){{:root{{"
            f"--lbg:{dk['label_bg']};--ltx:{dk['label_text']};"
            f"--vbg:{dk['value_bg']};--vtx:{dk['value_text']};"
            f"--bg-o:{dk['bg_opacity']};"
            f"--bdr:{dk['border']};--bdr-o:{dk['border_opacity']};"
            f"--div:{dk['divider']};--div-o:{dk['divider_opacity']};"
            f"--spec:{dk['specular']};--spec-o:{dk['specular_opacity']};"
            f"--rim:{dk['rim']};--rim-o:{dk['rim_opacity']}}}}}"
            ".lbg{fill:var(--lbg);fill-opacity:var(--bg-o)}"
            ".vbg{fill:var(--vbg);fill-opacity:var(--bg-o)}"
            ".ltx{fill:var(--ltx)}"
            ".vtx{fill:var(--vtx)}"
            ".bdr{stroke:var(--bdr);stroke-opacity:var(--bdr-o)}"
            ".div{stroke:var(--div);stroke-opacity:var(--div-o)}"
            ".spec{stroke:var(--spec);stroke-opacity:var(--spec-o)}"
            ".rim{stroke:var(--rim);stroke-opacity:var(--rim-o)}"
        )
    lt = PALETTES["light"]
    dk = PALETTES["dark"]
    return (
        f":root{{--lbg:{lt['label_bg']};--ltx:{lt['label_text']};"
        f"--vbg:{lt['value_bg']};--vtx:{lt['value_text']};--bdr:{lt['border']}}}"
        f"@media (prefers-color-scheme: dark){{:root{{"
        f"--lbg:{dk['label_bg']};--ltx:{dk['label_text']};"
        f"--vbg:{dk['value_bg']};--vtx:{dk['value_text']};--bdr:{dk['border']}}}}}"
        ".lbg{fill:var(--lbg)}"
        ".vbg{fill:var(--vbg)}"
        ".ltx{fill:var(--ltx)}"
        ".vtx{fill:var(--vtx)}"
        ".bdr{stroke:var(--bdr)}"
    )


def render_svg(
    label: str,
    value: str,
    *,
    style: str = "flat",
    theme: str = "dark",
) -> Tuple[str, int, int]:
    """Render a standalone Shields.io-style SVG badge. Returns ``(svg, width, height)``."""
    if style not in STYLE_RX:
        raise ValueError(f"invalid style: {style!r}")
    if theme not in VALID_THEMES:
        raise ValueError(f"invalid theme: {theme!r}")

    rx = STYLE_RX[style]
    label_w, value_w, total_w, height = badge_dimensions(label, value)

    esc_label = _xml_esc(label)
    esc_value = _xml_esc(value)
    aria = _xml_esc(f"{label}: {value}")
    label_x = label_w / 2.0
    value_x = label_w + value_w / 2.0
    style_tag = f"<style>{_auto_css_block(style)}</style>" if theme == "auto" else ""

    if style == "glass":
        clip_id = f"rg-{label_w}-{value_w}"
        rim_x1 = min(float(rx), max(1.0, total_w / 2.0 - 1.0))
        rim_x2 = total_w - rim_x1
        bot_x1 = min(float(rx), max(1.0, total_w / 2.0 - 1.0))
        bot_x2 = total_w - bot_x1
        if theme == "auto":
            label_rect = f'<rect class="lbg" width="{label_w}" height="{height}"/>'
            value_rect = f'<rect class="vbg" x="{label_w}" width="{value_w}" height="{height}"/>'
            divider = (
                f'<line class="div" x1="{label_w}" y1="3.5" x2="{label_w}" y2="{height - 3.5:.1f}" '
                f'stroke-width="0.65"/>'
            )
            specular = (
                f'<line class="spec" x1="{rim_x1:.1f}" y1="1.05" x2="{rim_x2:.1f}" y2="1.05" '
                f'stroke-width="0.6" stroke-linecap="round"/>'
            )
            bottom_rim = (
                f'<line class="rim" x1="{bot_x1:.1f}" y1="{height - 1.05:.2f}" '
                f'x2="{bot_x2:.1f}" y2="{height - 1.05:.2f}" '
                f'stroke-width="0.5" stroke-linecap="round"/>'
            )
            border = (
                f'<rect class="bdr" x="0.375" y="0.375" width="{total_w - 0.75:.2f}" '
                f'height="{height - 0.75:.2f}" rx="{rx - 0.375:.3f}" fill="none" stroke-width="0.75"/>'
            )
            label_txt = f'<text class="ltx" x="{label_x:.1f}" y="14">{esc_label}</text>'
            value_txt = f'<text class="vtx" x="{value_x:.1f}" y="14">{esc_value}</text>'
        else:
            gp = GLASS_PALETTES[theme]
            label_rect = (
                f'<rect width="{label_w}" height="{height}" '
                f'fill="{gp["label_bg"]}" fill-opacity="{gp["bg_opacity"]}"/>'
            )
            value_rect = (
                f'<rect x="{label_w}" width="{value_w}" height="{height}" '
                f'fill="{gp["value_bg"]}" fill-opacity="{gp["bg_opacity"]}"/>'
            )
            divider = (
                f'<line x1="{label_w}" y1="3.5" x2="{label_w}" y2="{height - 3.5:.1f}" '
                f'stroke="{gp["divider"]}" stroke-opacity="{gp["divider_opacity"]}" stroke-width="0.65"/>'
            )
            specular = (
                f'<line x1="{rim_x1:.1f}" y1="1.05" x2="{rim_x2:.1f}" y2="1.05" '
                f'stroke="{gp["specular"]}" stroke-opacity="{gp["specular_opacity"]}" '
                f'stroke-width="0.6" stroke-linecap="round"/>'
            )
            bottom_rim = (
                f'<line x1="{bot_x1:.1f}" y1="{height - 1.05:.2f}" '
                f'x2="{bot_x2:.1f}" y2="{height - 1.05:.2f}" '
                f'stroke="{gp["rim"]}" stroke-opacity="{gp["rim_opacity"]}" '
                f'stroke-width="0.5" stroke-linecap="round"/>'
            )
            border = (
                f'<rect x="0.375" y="0.375" width="{total_w - 0.75:.2f}" '
                f'height="{height - 0.75:.2f}" rx="{rx - 0.375:.3f}" fill="none" '
                f'stroke="{gp["border"]}" stroke-opacity="{gp["border_opacity"]}" stroke-width="0.75"/>'
            )
            label_txt = f'<text x="{label_x:.1f}" y="14" fill="{gp["label_text"]}">{esc_label}</text>'
            value_txt = f'<text x="{value_x:.1f}" y="14" fill="{gp["value_text"]}">{esc_value}</text>'

        svg = (
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{total_w}" height="{height}" '
            f'viewBox="0 0 {total_w} {height}" role="img" aria-label="{aria}">'
            f'<title>{aria}</title>'
            f'{style_tag}'
            f'<clipPath id="{clip_id}"><rect width="{total_w}" height="{height}" rx="{rx}" fill="#fff"/></clipPath>'
            f'<g clip-path="url(#{clip_id})">'
            f'{label_rect}{value_rect}{divider}'
            f'</g>'
            f'{border}{specular}{bottom_rim}'
            f'<g text-anchor="middle" font-family="{_xml_esc(FONT_STACK)}" '
            f'font-size="{FONT_SIZE}" font-weight="500" style="font-variant-numeric:tabular-nums">'
            f'{label_txt}{value_txt}'
            f'</g>'
            f'</svg>\n'
        )
        return svg, total_w, height

    if theme == "auto":
        clip_id = f"ra-{rx}-{label_w}-{value_w}"
        svg = (
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{total_w}" height="{height}" '
            f'viewBox="0 0 {total_w} {height}" role="img" aria-label="{aria}">'
            f'<title>{aria}</title>'
            f'{style_tag}'
            f'<clipPath id="{clip_id}"><rect width="{total_w}" height="{height}" rx="{rx}" fill="#fff"/></clipPath>'
            f'<g clip-path="url(#{clip_id})">'
            f'<rect class="lbg" width="{label_w}" height="{height}"/>'
            f'<rect class="vbg" x="{label_w}" width="{value_w}" height="{height}"/>'
            f'</g>'
            f'<rect class="bdr" x="0.25" y="0.25" width="{total_w - 0.5:.2f}" height="{height - 0.5:.2f}" '
            f'rx="{rx}" fill="none" stroke-width="0.5"/>'
            f'<g text-anchor="middle" font-family="{_xml_esc(FONT_STACK)}" '
            f'font-size="{FONT_SIZE}" font-weight="500">'
            f'<text class="ltx" x="{label_x:.1f}" y="14">{esc_label}</text>'
            f'<text class="vtx" x="{value_x:.1f}" y="14">{esc_value}</text>'
            f'</g>'
            f'</svg>\n'
        )
        return svg, total_w, height

    palette = PALETTES[theme]
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{total_w}" height="{height}" '
        f'viewBox="0 0 {total_w} {height}" role="img" aria-label="{aria}">'
        f'<title>{aria}</title>'
        f'<clipPath id="r"><rect width="{total_w}" height="{height}" rx="{rx}" fill="#fff"/></clipPath>'
        f'<g clip-path="url(#r)">'
        f'<rect width="{label_w}" height="{height}" fill="{palette["label_bg"]}"/>'
        f'<rect x="{label_w}" width="{value_w}" height="{height}" fill="{palette["value_bg"]}"/>'
        f'</g>'
        f'<rect x="0.25" y="0.25" width="{total_w - 0.5:.2f}" height="{height - 0.5:.2f}" '
        f'rx="{rx}" fill="none" stroke="{palette["border"]}" stroke-width="0.5"/>'
        f'<g text-anchor="middle" font-family="{_xml_esc(FONT_STACK)}" '
        f'font-size="{FONT_SIZE}" font-weight="500">'
        f'<text x="{label_x:.1f}" y="14" fill="{palette["label_text"]}">{esc_label}</text>'
        f'<text x="{value_x:.1f}" y="14" fill="{palette["value_text"]}">{esc_value}</text>'
        f'</g>'
        f'</svg>\n'
    )
    return svg, total_w, height


def _period_bounds(period: str, today: date) -> Tuple[Optional[str], Optional[str]]:
    days = PERIOD_DAYS[period]
    if days is None:
        return None, None
    since = (today - timedelta(days=days - 1)).isoformat()
    until = today.isoformat()
    return since, until


def _compute_streak(active_days: set[str], today: date) -> int:
    if not active_days:
        return 0
    if today.isoformat() in active_days:
        cursor = today
    elif (today - timedelta(days=1)).isoformat() in active_days:
        cursor = today - timedelta(days=1)
    else:
        return 0
    streak = 0
    while cursor.isoformat() in active_days:
        streak += 1
        cursor -= timedelta(days=1)
    return streak


def _aggregate_metrics(
    records: Sequence[Dict[str, Any]],
    *,
    period: str,
    sources: Optional[Sequence[str]],
    today: date,
    tz_obj: tzinfo,
    demo: bool = False,
) -> Dict[str, Any]:
    allowed_sources = set(sources) if sources else None
    since, until = _period_bounds(period, today)

    total_tokens = 0
    input_tokens = 0
    cache_read_tokens = 0
    cache_write_tokens = 0
    unpriced_tokens = 0
    requests = 0
    priced_requests = 0
    cost_usd = Decimal(0)
    active_days: set[str] = set()

    rates_table: Optional[Dict[str, Any]] = None
    outcomes_mod: Any = None

    for record in records:
        if not isinstance(record, dict):
            continue
        source = str(record.get("source") or "unknown")
        if allowed_sources is not None and source not in allowed_sources:
            continue

        rec_day = _local_day(record, tz_obj)
        if not rec_day:
            continue

        rec_total = _record_total_tokens(record)
        if rec_total > 0 and rec_day <= today.isoformat():
            active_days.add(rec_day)

        if since is not None and until is not None and not (since <= rec_day <= until):
            continue

        requests += 1
        total_tokens += rec_total
        input_tokens += _safe_int(record.get("input"))
        cache_read_tokens += _safe_int(record.get("cache_read"))
        cache_write_tokens += _safe_int(record.get("cache_write"))

        if outcomes_mod is None:
            from . import outcomes as outcomes_mod
            rates_table = (
                outcomes_mod._builtin_reference_rates()
                if demo
                else outcomes_mod._reference_rates()
            )
        parts, resolved_rates = outcomes_mod._model_rates(record, rates_table)
        if parts is None or not resolved_rates:
            unpriced_tokens += rec_total
        else:
            priced_requests += 1
            amount = sum(
                (Decimal(part) * rate for part, rate in zip(parts, resolved_rates)
                 if rate is not None and part),
                Decimal(0),
            ) / _MILLION
            cost_usd += amount

    cache_denom = input_tokens + cache_read_tokens + cache_write_tokens
    cache_rate = (cache_read_tokens / cache_denom) if cache_denom > 0 else None
    streak_days = _compute_streak(active_days, today)

    return {
        "total_tokens": total_tokens,
        "requests": requests,
        "priced_requests": priced_requests,
        "unpriced_tokens": unpriced_tokens,
        "cost_usd": cost_usd,
        "cache_rate": cache_rate,
        "streak_days": streak_days,
    }


def _demo_source_records(
    anchor: date,
    tz_obj: tzinfo,
    sources: Sequence[str],
) -> List[Dict[str, Any]]:
    from . import demo

    generated = demo.generate_records(now=anchor, days=demo.DEMO_DAYS, sources=sources)
    normalized: List[Dict[str, Any]] = []
    for rec in generated:
        row = dict(rec)
        raw_ts = row.get("ts")
        if isinstance(raw_ts, str) and raw_ts:
            try:
                iso = raw_ts[:-1] + "+00:00" if raw_ts.endswith("Z") else raw_ts
                dt = datetime.fromisoformat(iso).replace(tzinfo=tz_obj)
                row["ts"] = dt.isoformat()
                row["date"] = dt.date().isoformat()
            except ValueError:
                pass
        normalized.append(row)
    return normalized


def build_badge(
    records: Sequence[Dict[str, Any]],
    *,
    metric: str = "tokens",
    period: str = "month",
    style: str = "flat",
    theme: str = "dark",
    label: Optional[str] = None,
    sources: Optional[Sequence[str]] = None,
    demo: bool = False,
    lang: str = "en",
    today: Optional[date] = None,
    tz_name: Optional[Union[tzinfo, str]] = None,
) -> Tuple[Dict[str, Any], str]:
    """Build badge metadata dict and standalone SVG string."""
    if metric not in VALID_METRICS:
        raise ValueError(f"invalid metric: {metric!r}")
    if period not in VALID_PERIODS:
        raise ValueError(f"invalid period: {period!r}")
    if style not in VALID_STYLES:
        raise ValueError(f"invalid style: {style!r}")
    if theme not in VALID_THEMES:
        raise ValueError(f"invalid theme: {theme!r}")

    norm_lang = "zh" if lang == "zh" else "en"
    resolved_label = label if label is not None else DEFAULT_LABELS[norm_lang][metric]
    explicit_sources = list(dict.fromkeys(s for s in (sources or ()) if s != "auto"))

    if demo and not explicit_sources:
        sample = DEMO_VALUES[metric][period]
        unpriced_tokens = 0
        if metric == "tokens":
            raw: Optional[Union[int, float]] = int(sample)
            value_text = _format_tokens(int(sample))
        elif metric == "cost":
            raw = round(float(sample), 6)
            value_text = _format_cost(sample)
        elif metric == "cache":
            raw = round(float(sample), 6)
            value_text = _format_cache(float(sample), norm_lang)
        else:
            raw = int(sample)
            value_text = _format_streak(int(sample), norm_lang)
    else:
        tz_obj, _tz_label = _resolve_tz(tz_name)
        anchor = today or datetime.now(tz_obj).date()
        agg_records = (
            records
            if (not demo or records)
            else _demo_source_records(anchor, tz_obj, explicit_sources)
        )
        agg = _aggregate_metrics(
            agg_records,
            period=period,
            sources=explicit_sources if demo else sources,
            today=anchor,
            tz_obj=tz_obj,
            demo=demo,
        )
        unpriced_tokens = int(agg["unpriced_tokens"])
        if metric == "tokens":
            raw = int(agg["total_tokens"])
            value_text = _format_tokens(int(agg["total_tokens"]))
        elif metric == "cost":
            if agg["requests"] == 0:
                raw = 0.0
                value_text = "$0.00"
            elif agg["priced_requests"] == 0:
                # Honesty guarantee: never fake $0.00 when all tokens are unpriced.
                raw = None
                value_text = _t(norm_lang, "unpriced")
            else:
                raw = round(float(agg["cost_usd"]), 6)
                value_text = _format_cost(agg["cost_usd"])
        elif metric == "cache":
            cache_rate = agg["cache_rate"]
            if cache_rate is None:
                raw = None
                value_text = _t(norm_lang, "dash")
            else:
                raw = round(float(cache_rate), 6)
                value_text = _format_cache(cache_rate, norm_lang)
        else:
            raw = int(agg["streak_days"])
            value_text = _format_streak(int(agg["streak_days"]), norm_lang)

    svg, width, height = render_svg(
        resolved_label,
        value_text,
        style=style,
        theme=theme,
    )
    meta = {
        "schema": BADGE_SCHEMA,
        "metric": metric,
        "period": period,
        "style": style,
        "theme": theme,
        "label": resolved_label,
        "value": value_text,
        "raw": raw,
        "unpriced_tokens": unpriced_tokens,
        "demo": bool(demo),
        "width": width,
        "height": height,
    }
    return meta, svg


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
            prefix=".tokens-badge-",
            suffix=".tmp",
            delete=False,
        ) as handle:
            tmp_path = handle.name
            handle.write(content)
            handle.flush()
        os.replace(tmp_path, target)
        tmp_path = None
    finally:
        if tmp_path is not None:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def _build_help_parser(lang: str) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="tokens badge",
        description=_t(lang, "help_desc"),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=_t(lang, "help_examples"),
    )
    parser.add_argument("--metric", choices=VALID_METRICS, default="tokens", help=_t(lang, "help_metric"))
    parser.add_argument("--period", choices=VALID_PERIODS, default="month", help=_t(lang, "help_period"))
    parser.add_argument("--style", choices=VALID_STYLES, default="flat", help=_t(lang, "help_style"))
    parser.add_argument("--theme", choices=VALID_THEMES, default="dark", help=_t(lang, "help_theme"))
    parser.add_argument("--label", metavar="TEXT", help=_t(lang, "help_label"))
    parser.add_argument("--source", action="append", help=_t(lang, "help_source"))
    parser.add_argument("--demo", action="store_true", help=_t(lang, "help_demo"))
    parser.add_argument("--output", metavar="PATH", help=_t(lang, "help_output"))
    parser.add_argument("--json", action="store_true", help=_t(lang, "help_json"))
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
        if not removed_cmd and tok == "badge":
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
        "metric": "tokens",
        "period": "month",
        "style": "flat",
        "theme": "dark",
        "label": None,
        "sources": [],
        "demo": False,
        "output": None,
        "json": False,
        "lang": None,
        "timezone": None,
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

        if flag == "--metric":
            if value not in VALID_METRICS:
                return None, _fail(lang, "err_invalid_metric", value=repr(value))
            opts["metric"] = value
        elif flag == "--period":
            if value not in VALID_PERIODS:
                return None, _fail(lang, "err_invalid_period", value=repr(value))
            opts["period"] = value
        elif flag == "--style":
            if value not in VALID_STYLES:
                return None, _fail(lang, "err_invalid_style", value=repr(value))
            opts["style"] = value
        elif flag == "--theme":
            if value not in VALID_THEMES:
                return None, _fail(lang, "err_invalid_theme", value=repr(value))
            opts["theme"] = value
        elif flag == "--label":
            if not _validate_label(value):
                return None, _fail(lang, "err_invalid_label")
            opts["label"] = value
        elif flag == "--output":
            if not _validate_output_path(value):
                return None, _fail(lang, "err_invalid_output", value=repr(value))
            opts["output"] = value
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
    """Entry point for ``tokens badge``."""
    _ensure_utf8_stdio()
    from . import sources as source_registry

    valid_sources = sorted(source_registry.NAMES)
    opts, rc = _parse_argv(raw_argv, valid_sources)
    if opts is None:
        return rc

    if opts["timezone"]:
        try:
            config.set_timezone(opts["timezone"])
        except ValueError:
            return _fail(opts["lang"], "err_invalid_tz", value=repr(opts["timezone"]))

    if opts["demo"]:
        records: List[Dict[str, Any]] = []
        explicit_demo_sources = list(dict.fromkeys(
            s for s in opts["sources"] if s != "auto"
        ))
        selected_sources: Optional[List[str]] = explicit_demo_sources or None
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

    meta, svg = build_badge(
        records,
        metric=opts["metric"],
        period=opts["period"],
        style=opts["style"],
        theme=opts["theme"],
        label=opts["label"],
        sources=selected_sources,
        demo=opts["demo"],
        lang=opts["lang"],
        today=today,
        tz_name=opts["timezone"],
    )

    payload = (json.dumps(meta, ensure_ascii=False, indent=2) + "\n") if opts["json"] else svg

    output_arg = opts["output"]
    if output_arg and output_arg != "-":
        try:
            _atomic_write_text(output_arg, payload)
        except OSError as exc:
            print(_t(opts["lang"], "err_write_failed", path=output_arg, error=exc), file=sys.stderr)
            return 1
        return 0

    sys.stdout.write(payload)
    sys.stdout.flush()
    return 0
