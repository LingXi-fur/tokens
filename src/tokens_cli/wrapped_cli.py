"""Local privacy-safe AI coding recap (`tokens wrapped`).

Generates a shareable year/month/week/all-time review across terminal, Markdown,
1200x630 Apple-style Bento SVG, and JSON formats using the existing reader
cache and reference pricing table (``outcomes._reference_rates`` /
``outcomes._model_rates``).

Guarantees:
- Strictly read-only and zero network access.
- 100% privacy-safe: never reads or emits prompts, conversation text,
  project/repo names, working directories, file paths, or session IDs.
- Honest unpriced token reporting and alias-resolved reference pricing.
- Zero external fonts, URLs, gradients, or blur filters in SVG output.
- Localized EN+ZH help and single-line exit-2 validation errors.
"""
from __future__ import annotations

import argparse
import collections
from datetime import date, datetime, timedelta, tzinfo
from decimal import Decimal, ROUND_HALF_UP
import json
import os
import random
import sys
import tempfile
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple, Union
import unicodedata
from xml.sax.saxutils import escape as xml_escape
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import config, lang as lang_module

WRAPPED_SCHEMA = 1
VALID_PERIODS = ("week", "month", "year", "all")
VALID_FORMATS = ("term", "md", "svg", "json")
VALID_THEMES = ("dark", "light")
VALID_SKINS = ("classic", "glass", "titanium", "ink")
TOP_MODELS_LIMIT = 5
SVG_MAX_SOURCES = 5
SVG_WIDTH = 1200
SVG_HEIGHT = 630
FOOTER_REPO = "github.com/LingXi-fur/tokens"
DEMO_SEED = 0x2026149
_MILLION = Decimal(1_000_000)

_VALUE_FLAGS = frozenset({
    "--period", "--format", "--theme", "--skin", "--source", "--output", "--lang", "--timezone",
})

_FONT_STACK = (
    '-apple-system, BlinkMacSystemFont, "SF Pro Display", "SF Pro Text", '
    '"PingFang SC", "Hiragino Sans GB", "Helvetica Neue", "Microsoft YaHei", '
    'sans-serif'
)

_SOURCE_LABELS = {
    "claude": "Claude Code",
    "gemini": "Gemini CLI",
    "codex": "Codex",
    "opencode": "OpenCode",
    "antigravity": "Antigravity",
    "cline": "Cline",
    "pi": "Pi",
    "qwen": "Qwen Code",
    "ccr": "Claude Code Router",
}

_WEEKDAYS = {
    "en": ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"),
    "zh": ("周一", "周二", "周三", "周四", "周五", "周六", "周日"),
}

_MONTH_SHORT = {
    "en": ("Jan", "Feb", "Mar", "Apr", "May", "Jun",
           "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"),
    "zh": ("1月", "2月", "3月", "4月", "5月", "6月",
           "7月", "8月", "9月", "10月", "11月", "12月"),
}

_PERSONAS = {
    "early_bird": {"en": "Early Bird", "zh": "早起鸟"},
    "daytime_builder": {"en": "Daytime Builder", "zh": "白天构建者"},
    "evening_shipper": {"en": "Evening Shipper", "zh": "晚间发布者"},
    "night_owl": {"en": "Night Owl", "zh": "夜猫子"},
}

_THEMES = {
    "dark": {
        "canvas": "#000000",
        "card": "#1C1C1E",
        "tile": "#242426",
        "pill": "#2C2C2E",
        "track": "#2C2C2E",
        "hairline": "#FFFFFF",
        "hairline_opacity": "0.08",
        "text_primary": "#F5F5F7",
        "text_secondary": "#98989D",
        "text_tertiary": "#6E6E73",
        "text_on_accent": "#F5F5F7",
        "accent": "#0A84FF",
        "accent_bg_opacity": "0.14",
        "accent_border_opacity": "0.30",
        "demo": "#FF9F0A",
        "demo_bg_opacity": "0.16",
        "demo_border_opacity": "0.36",
        "savings": "#30D158",
        "savings_bg_opacity": "0.14",
        "savings_border_opacity": "0.28",
        "spark_bar_opacity": "0.42",
        "spark_peak_opacity": "0.95",
        "spark_zero": "#2C2C2E",
        "series": ("#0A84FF", "#30D158", "#FF9F0A", "#BF5AF2", "#8E8E93"),
    },
    "light": {
        "canvas": "#E8E8ED",
        "card": "#F6F6F8",
        "tile": "#ECECF1",
        "pill": "#E2E2E8",
        "track": "#E2E2E8",
        "hairline": "#000000",
        "hairline_opacity": "0.08",
        "text_primary": "#1D1D1F",
        "text_secondary": "#636366",
        "text_tertiary": "#86868B",
        "text_on_accent": "#F6F6F8",
        "accent": "#0066CC",
        "accent_bg_opacity": "0.10",
        "accent_border_opacity": "0.24",
        "demo": "#B25000",
        "demo_bg_opacity": "0.12",
        "demo_border_opacity": "0.30",
        "savings": "#1D7E36",
        "savings_bg_opacity": "0.10",
        "savings_border_opacity": "0.24",
        "spark_bar_opacity": "0.38",
        "spark_peak_opacity": "0.92",
        "spark_zero": "#D8D8DF",
        "series": ("#0066CC", "#1D7E36", "#B25000", "#7D40B5", "#6E6E73"),
    },
}

# Skin palettes layered on top of _THEMES[theme] for non-classic SVG skins.
# Pure crisp vector geometry only: zero gradients, zero blur filters, zero URLs.
_SKINS: Dict[str, Dict[str, Dict[str, Any]]] = {
    "glass": {
        "dark": {
            "canvas": "#06080D",
            "tray": ("#101520", "0.52", "#FFFFFF", "0.075", "0.18"),
            "card": "#141923",
            "card_fill_opacity": "0.86",
            "card_rx": 22,
            "tile": "#222836",
            "tile_fill_opacity": "0.72",
            "tile_border_opacity": "0.10",
            "border_color": "#FFFFFF",
            "border_opacity": "0.14",
            "border_width": "1",
            "inner_bevel_color": "#FFFFFF",
            "inner_bevel_opacity": "0.065",
            "rim_color": "#F5F8FF",
            "rim_opacity": "0.34",
            "rim_sub_opacity": "0.11",
            "pill": "#1E2430",
            "pill_fill_opacity": "0.82",
            "pill_border_opacity": "0.14",
            "pill_rim_opacity": "0.26",
            "track": "#FFFFFF",
            "track_fill_opacity": "0.09",
            "hairline": "#FFFFFF",
            "hairline_opacity": "0.10",
            "text_primary": "#F5F6FA",
            "text_secondary": "#A1A7B5",
            "text_tertiary": "#737A88",
            "text_on_accent": "#F5F7FC",
            "accent": "#2997FF",
            "accent_bg_opacity": "0.15",
            "accent_border_opacity": "0.32",
            "demo": "#FFB340",
            "demo_bg_opacity": "0.16",
            "demo_border_opacity": "0.38",
            "savings": "#32D74B",
            "savings_bg_opacity": "0.14",
            "savings_border_opacity": "0.30",
            "spark_bar_opacity": "0.44",
            "spark_peak_opacity": "0.96",
            "spark_zero": "#282E3B",
            "series": ("#2997FF", "#32D74B", "#FFB340", "#64D2FF", "#98A0AD"),
            "grain": None,
            "mark_rim_opacity": "0.40",
        },
        "light": {
            "canvas": "#E2E7EF",
            "tray": ("#EFF3F8", "0.62", "#1D2433", "0.07", "0.85"),
            "card": "#F8FAFD",
            "card_fill_opacity": "0.86",
            "card_rx": 22,
            "tile": "#EDF1F7",
            "tile_fill_opacity": "0.82",
            "tile_border_opacity": "0.08",
            "border_color": "#1D2433",
            "border_opacity": "0.10",
            "border_width": "1",
            "inner_bevel_color": "#FCFDFE",
            "inner_bevel_opacity": "0.86",
            "rim_color": "#FCFDFE",
            "rim_opacity": "0.96",
            "rim_sub_opacity": "0.42",
            "pill": "#F1F4F9",
            "pill_fill_opacity": "0.84",
            "pill_border_opacity": "0.10",
            "pill_rim_opacity": "0.84",
            "track": "#1D2433",
            "track_fill_opacity": "0.08",
            "hairline": "#1D2433",
            "hairline_opacity": "0.10",
            "text_primary": "#16191F",
            "text_secondary": "#565F70",
            "text_tertiary": "#717B8C",
            "text_on_accent": "#F7F9FC",
            "accent": "#0066CC",
            "accent_bg_opacity": "0.11",
            "accent_border_opacity": "0.26",
            "demo": "#B25000",
            "demo_bg_opacity": "0.12",
            "demo_border_opacity": "0.30",
            "savings": "#1A7F37",
            "savings_bg_opacity": "0.10",
            "savings_border_opacity": "0.26",
            "spark_bar_opacity": "0.40",
            "spark_peak_opacity": "0.94",
            "spark_zero": "#CED5DF",
            "series": ("#0066CC", "#1A7F37", "#B25000", "#0A7EA4", "#6E7787"),
            "grain": None,
            "mark_rim_opacity": "0.44",
        },
    },
    "titanium": {
        "dark": {
            "canvas": "#151619",
            "tray": None,
            "card": "#1F2024",
            "card_fill_opacity": "0.96",
            "card_rx": 22,
            "tile": "#292A30",
            "tile_fill_opacity": "0.92",
            "tile_border_opacity": "0.11",
            "border_color": "#D8D3C8",
            "border_opacity": "0.19",
            "border_width": "1.25",
            "inner_bevel_color": "#EDE9E0",
            "inner_bevel_opacity": "0.06",
            "rim_color": "#F2EEE6",
            "rim_opacity": "0.30",
            "rim_sub_opacity": "0.09",
            "pill": "#2A2B30",
            "pill_fill_opacity": "0.95",
            "pill_border_opacity": "0.16",
            "pill_rim_opacity": "0.22",
            "track": "#323339",
            "track_fill_opacity": "1",
            "hairline": "#E8E4DA",
            "hairline_opacity": "0.10",
            "text_primary": "#F2EFE9",
            "text_secondary": "#A6A29A",
            "text_tertiary": "#78746C",
            "text_on_accent": "#17181B",
            "accent": "#D6CEC0",
            "accent_bg_opacity": "0.14",
            "accent_border_opacity": "0.30",
            "demo": "#D99B52",
            "demo_bg_opacity": "0.15",
            "demo_border_opacity": "0.36",
            "savings": "#63C784",
            "savings_bg_opacity": "0.13",
            "savings_border_opacity": "0.28",
            "spark_bar_opacity": "0.38",
            "spark_peak_opacity": "0.95",
            "spark_zero": "#323339",
            "series": ("#D6CEC0", "#63C784", "#D99B52", "#9DA4B0", "#76726B"),
            "grain": ("#EDEAE3", "0.026", 8),
            "mark_rim_opacity": "0.34",
        },
        "light": {
            "canvas": "#DEDCD7",
            "tray": None,
            "card": "#F1F0EC",
            "card_fill_opacity": "0.96",
            "card_rx": 22,
            "tile": "#E6E4DF",
            "tile_fill_opacity": "0.96",
            "tile_border_opacity": "0.10",
            "border_color": "#23211E",
            "border_opacity": "0.15",
            "border_width": "1.25",
            "inner_bevel_color": "#FCFAF6",
            "inner_bevel_opacity": "0.52",
            "rim_color": "#FCFAF6",
            "rim_opacity": "0.92",
            "rim_sub_opacity": "0.30",
            "pill": "#E5E3DD",
            "pill_fill_opacity": "0.95",
            "pill_border_opacity": "0.14",
            "pill_rim_opacity": "0.68",
            "track": "#D4D1CA",
            "track_fill_opacity": "1",
            "hairline": "#23211E",
            "hairline_opacity": "0.11",
            "text_primary": "#1E1D1A",
            "text_secondary": "#5C5953",
            "text_tertiary": "#77736B",
            "text_on_accent": "#F5F3EF",
            "accent": "#4A4741",
            "accent_bg_opacity": "0.10",
            "accent_border_opacity": "0.24",
            "demo": "#9A5A12",
            "demo_bg_opacity": "0.12",
            "demo_border_opacity": "0.30",
            "savings": "#246B3E",
            "savings_bg_opacity": "0.10",
            "savings_border_opacity": "0.24",
            "spark_bar_opacity": "0.34",
            "spark_peak_opacity": "0.92",
            "spark_zero": "#CECBC3",
            "series": ("#4A4741", "#246B3E", "#9A5A12", "#4B6073", "#85817A"),
            "grain": ("#1C1B18", "0.028", 8),
            "mark_rim_opacity": "0.32",
        },
    },
    "ink": {
        "dark": {
            "canvas": "#0A0A0B",
            "tray": None,
            "card": "#111113",
            "card_fill_opacity": "1",
            "card_rx": 12,
            "tile": "#18181B",
            "tile_fill_opacity": "1",
            "tile_border_opacity": "0.14",
            "border_color": "#F4F3EF",
            "border_opacity": "0.22",
            "border_width": "1.25",
            "inner_bevel_color": None,
            "inner_bevel_opacity": "0",
            "rim_color": None,
            "rim_opacity": "0",
            "rim_sub_opacity": "0",
            "pill": "#161618",
            "pill_fill_opacity": "1",
            "pill_border_opacity": "0.20",
            "pill_rim_opacity": "0",
            "track": "#242428",
            "track_fill_opacity": "1",
            "hairline": "#F4F3EF",
            "hairline_opacity": "0.16",
            "text_primary": "#F4F3EF",
            "text_secondary": "#A0A0A4",
            "text_tertiary": "#717176",
            "text_on_accent": "#0E0E10",
            "accent": "#F4F3EF",
            "accent_bg_opacity": "0.12",
            "accent_border_opacity": "0.28",
            "demo": "#FF9F0A",
            "demo_bg_opacity": "0.14",
            "demo_border_opacity": "0.36",
            "savings": "#30D158",
            "savings_bg_opacity": "0.12",
            "savings_border_opacity": "0.28",
            "spark_bar_opacity": "0.34",
            "spark_peak_opacity": "0.96",
            "spark_zero": "#242428",
            "series": ("#F4F3EF", "#A5A5AA", "#7B7B80", "#57575D", "#3C3C42"),
            "grain": None,
            "mark_rim_opacity": "0",
        },
        "light": {
            "canvas": "#F3F2EE",
            "tray": None,
            "card": "#FAF9F6",
            "card_fill_opacity": "1",
            "card_rx": 12,
            "tile": "#EFECE6",
            "tile_fill_opacity": "1",
            "tile_border_opacity": "0.12",
            "border_color": "#18181A",
            "border_opacity": "0.20",
            "border_width": "1.25",
            "inner_bevel_color": None,
            "inner_bevel_opacity": "0",
            "rim_color": None,
            "rim_opacity": "0",
            "rim_sub_opacity": "0",
            "pill": "#ECEAE4",
            "pill_fill_opacity": "1",
            "pill_border_opacity": "0.18",
            "pill_rim_opacity": "0",
            "track": "#DDDAD2",
            "track_fill_opacity": "1",
            "hairline": "#18181A",
            "hairline_opacity": "0.14",
            "text_primary": "#141416",
            "text_secondary": "#545458",
            "text_tertiary": "#747478",
            "text_on_accent": "#FAF9F6",
            "accent": "#141416",
            "accent_bg_opacity": "0.08",
            "accent_border_opacity": "0.24",
            "demo": "#B25000",
            "demo_bg_opacity": "0.10",
            "demo_border_opacity": "0.28",
            "savings": "#1D7E36",
            "savings_bg_opacity": "0.09",
            "savings_border_opacity": "0.24",
            "spark_bar_opacity": "0.28",
            "spark_peak_opacity": "0.94",
            "spark_zero": "#D8D5CD",
            "series": ("#141416", "#545458", "#7A7A80", "#A2A2A8", "#C4C4C8"),
            "grain": None,
            "mark_rim_opacity": "0",
        },
    },
}


def _resolve_svg_palette(theme: str, skin: str) -> Tuple[Dict[str, Any], str]:
    theme_key = "light" if theme == "light" else "dark"
    skin_key = skin if skin in VALID_SKINS else "classic"
    if skin_key == "classic":
        return _THEMES[theme_key], "classic"
    palette = dict(_THEMES[theme_key])
    palette.update(_SKINS[skin_key][theme_key])
    return palette, skin_key


def _brushed_grain_path(width: int, height: int, step: int) -> str:
    return " ".join(f"M0 {y}.5H{width}" for y in range(6, height, step))


_PERIOD_TITLES = {
    "en": {
        "week": "Week in Review",
        "month": "Month in Review",
        "year": "Year in Review",
        "all": "All-Time Review",
    },
    "zh": {
        "week": "本周回顾",
        "month": "本月回顾",
        "year": "年度回顾",
        "all": "全量回顾",
    },
}

_TEXT = {
    "en": {
        "prefix": "error: ",
        "brand": "tokens wrapped",
        "subtitle": "{period_title} · Local-first & Private",
        "demo_badge": "DEMO · Synthetic data",
        "anon_badge": "ANONYMIZED",
        "demo_note": "Synthetic demo dataset — no local AI CLI logs were read.",
        "empty": "No usage records found in this period.",
        "total_tokens": "Total tokens",
        "tokens_unit": "tokens",
        "est_spend": "Estimated spend",
        "requests": "Requests",
        "requests_short": "{n} req",
        "requests_count": "{n} requests",
        "unpriced_note": "Unpriced: {tokens} tokens (excluded from spend)",
        "unpriced_pct": "{pct}% unpriced",
        "no_ref_price": "no ref. price",
        "cache_hit": "Cache hit {pct}",
        "cache_saved": "Est. saved {amount}",
        "cache_line": "Cache hit {pct} · Est. saved {amount}",
        "breakdown": "Token breakdown",
        "input": "Input",
        "output": "Output",
        "cache_read": "Cache read",
        "cache_write": "Cache write",
        "reasoning": "Reasoning",
        "rhythm": "Coding rhythm",
        "active_days": "Active days",
        "longest_streak": "Longest streak",
        "current_streak": "Current streak",
        "days_unit": "{n}d",
        "peak_day": "Peak day",
        "peak_day_short": "Peak {date}",
        "peak_tok": "Peak {val} tok",
        "busiest_weekday": "Busiest weekday",
        "busiest_short": "Busiest: {day}",
        "peak_hour": "Peak hour",
        "persona": "Coding persona",
        "persona_pill": "{persona} · Peak {hour:02d}:00",
        "sources": "Sources",
        "models": "Top models",
        "by_tokens": "by tokens",
        "top5_by_tokens": "top 5 · by tokens",
        "other": "Other",
        "no_activity": "No activity",
        "col_source": "Source",
        "col_model": "Model",
        "col_tokens": "Tokens",
        "col_share": "Share",
        "col_requests": "Requests",
        "col_cost": "Est. USD",
        "col_metric": "Metric",
        "col_value": "Value",
        "footer": "Estimated with official reference rates; aggregate stats only — zero prompts, paths, or session IDs.",
        "svg_footer": "tokens wrapped · local & private · aggregate stats only",
        "svg_footer_ref": "official ref. rates",
        "aria_label": "tokens wrapped AI coding summary card",
        "aria_label_demo": "tokens wrapped synthetic demo summary card",
        "saved": "Wrapped recap saved: {path}",
        "write_failed": "Could not write {path}: {error}",
        "err_invalid_period": "invalid value for --period: {value}; choose from week, month, year, all",
        "err_invalid_format": "invalid value for --format: {value}; choose from term, md, svg, json",
        "err_invalid_theme": "invalid value for --theme: {value}; choose from dark, light",
        "err_invalid_skin": "invalid value for --skin: {value}; choose from classic, glass, titanium, ink",
        "err_invalid_source": "invalid value for --source: {value}; choose from {choices}",
        "err_invalid_lang": "invalid value for --lang: {value}; choose from en, zh",
        "err_invalid_tz": "invalid value for --timezone: {value}; expected an IANA zone name such as Europe/Berlin",
        "err_missing_value": "missing value for {flag}",
        "err_unrecognized": "unrecognized argument: {args}",
        "err_incomplete": "Local log collection is incomplete; no wrapped recap was generated.",
        "help_desc": "Privacy-safe AI coding recap (terminal, Markdown, 1200x630 Bento SVG, or JSON).",
        "help_period": "review window: week, month, year (default), or all",
        "help_format": "output format: term (default), md, svg, or json",
        "help_theme": "SVG theme: dark (default) or light",
        "help_skin": "SVG surface finish: classic (default), glass, titanium, or ink",
        "help_source": "limit to a tool source (repeatable)",
        "help_demo": "use deterministic synthetic data without reading local AI CLI logs",
        "help_anonymize": "pseudonymize model names in top_models for public sharing",
        "help_output": "write atomically to PATH, or - for stdout (default: stdout)",
        "help_lang": "output language (en or zh)",
        "help_timezone": "IANA timezone name (e.g. UTC, Asia/Shanghai)",
        "help_no_cache": "bypass the reader cache",
        "help_examples": (
            "Examples:\n"
            "  tokens wrapped\n"
            "  tokens wrapped --demo --format svg --theme light --skin glass --output wrapped.svg\n"
            "  tokens wrapped --period month --format md --anonymize\n"
            "  tokens wrapped --period year --format json --lang zh"
        ),
    },
    "zh": {
        "prefix": "参数错误：",
        "brand": "tokens wrapped",
        "subtitle": "{period_title} · 本地优先 · 隐私安全",
        "demo_badge": "演示 · 合成数据",
        "anon_badge": "已匿名化",
        "demo_note": "合成演示数据 —— 未读取任何本机 AI CLI 日志。",
        "empty": "此时间段内暂无用量记录。",
        "total_tokens": "总 token",
        "tokens_unit": "token",
        "est_spend": "估算花费",
        "requests": "请求数",
        "requests_short": "{n} 次",
        "requests_count": "{n} 次请求",
        "unpriced_note": "未估价：{tokens} token（不计入花费）",
        "unpriced_pct": "{pct}% 待定价",
        "no_ref_price": "暂无参考价",
        "cache_hit": "缓存命中 {pct}",
        "cache_saved": "估算约省 {amount}",
        "cache_line": "缓存命中 {pct} · 估算约省 {amount}",
        "breakdown": "Token 构成",
        "input": "输入",
        "output": "输出",
        "cache_read": "缓存读取",
        "cache_write": "缓存写入",
        "reasoning": "推理",
        "rhythm": "编程节奏",
        "active_days": "活跃天数",
        "longest_streak": "最长连续",
        "current_streak": "当前连续",
        "days_unit": "{n} 天",
        "peak_day": "峰值日",
        "peak_day_short": "峰值 {date}",
        "peak_tok": "峰值 {val} token",
        "busiest_weekday": "最忙星期",
        "busiest_short": "最忙：{day}",
        "peak_hour": "高峰时段",
        "persona": "编程画像",
        "persona_pill": "{persona} · 高峰 {hour:02d}:00",
        "sources": "工具分布",
        "models": "主力模型",
        "by_tokens": "按 token",
        "top5_by_tokens": "前 5 · 按 token",
        "other": "其他",
        "no_activity": "暂无活动",
        "col_source": "工具",
        "col_model": "模型",
        "col_tokens": "Token",
        "col_share": "占比",
        "col_requests": "请求",
        "col_cost": "估算 USD",
        "col_metric": "指标",
        "col_value": "数值",
        "footer": "金额按官方参考价估算；仅含聚合统计，绝不包含提示词、路径或会话 ID。",
        "svg_footer": "tokens wrapped · 本地隐私安全 · 仅聚合统计",
        "svg_footer_ref": "官方参考价",
        "aria_label": "tokens wrapped AI 编程年度回顾卡片",
        "aria_label_demo": "tokens wrapped 合成演示回顾卡片",
        "saved": "回顾报告已保存：{path}",
        "write_failed": "无法写入 {path}：{error}",
        "err_invalid_period": "--period 的值 {value} 无效；可选值：week、month、year、all",
        "err_invalid_format": "--format 的值 {value} 无效；可选值：term、md、svg、json",
        "err_invalid_theme": "--theme 的值 {value} 无效；可选值：dark、light",
        "err_invalid_skin": "--skin 的值 {value} 无效；可选值：classic、glass、titanium、ink",
        "err_invalid_source": "--source 的值 {value} 无效；可选值：{choices}",
        "err_invalid_lang": "--lang 的值 {value} 无效；可选值：en、zh",
        "err_invalid_tz": "--timezone 的值 {value} 无效；应为 IANA 时区名称，例如 Europe/Berlin",
        "err_missing_value": "{flag} 缺少参数值",
        "err_unrecognized": "无法识别的参数：{args}",
        "err_incomplete": "本地日志采集不完整，未能生成回顾报告。",
        "help_desc": "隐私安全的 AI 编程回顾（终端、Markdown、1200x630 Bento SVG 或 JSON）。",
        "help_period": "回顾周期：week、month、year（默认）或 all",
        "help_format": "输出格式：term（默认）、md、svg 或 json",
        "help_theme": "SVG 主题：dark（默认）或 light",
        "help_skin": "SVG 材质皮肤：classic（默认）、glass、titanium 或 ink",
        "help_source": "仅统计指定工具来源（可重复）",
        "help_demo": "使用确定性合成演示数据，不读取本机 AI CLI 日志",
        "help_anonymize": "对 top_models 中的模型名进行假名化，便于公开分享",
        "help_output": "原子写入到 PATH，或 - 输出到标准输出（默认：标准输出）",
        "help_lang": "输出语言（en 或 zh）",
        "help_timezone": "IANA 时区名称（例如 UTC、Asia/Shanghai）",
        "help_no_cache": "跳过读取器缓存",
        "help_examples": (
            "示例：\n"
            "  tokens wrapped\n"
            "  tokens wrapped --demo --format svg --theme light --skin glass --output wrapped.svg\n"
            "  tokens wrapped --period month --format md --anonymize\n"
            "  tokens wrapped --period year --format json --lang zh"
        ),
    },
}


def _t(lang: str, key: str, **kwargs: Any) -> str:
    template = _TEXT["zh" if lang == "zh" else "en"][key]
    return template.format(**kwargs) if kwargs else template


def _esc(value: Any) -> str:
    return xml_escape(str(value), {'"': "&quot;", "'": "&apos;"})


def _md_cell(value: Any) -> str:
    text = str(value).replace("\r", " ").replace("\n", " ")
    return text.replace("\\", "\\\\").replace("|", "\\|")


def _md_code_cell(value: Any) -> str:
    cell = _md_cell(value)
    if "`" not in cell:
        return f"`{cell}`"
    runs = [0]
    cur = 0
    for ch in cell:
        if ch == "`":
            cur += 1
        else:
            if cur:
                runs.append(cur)
                cur = 0
    if cur:
        runs.append(cur)
    fence = "`" * (max(runs) + 1)
    pad = " " if cell.startswith("`") or cell.endswith("`") else ""
    return f"{fence}{pad}{cell}{pad}{fence}"


def _clean_label(value: Any, max_width: int = 24) -> str:
    cleaned = "".join(ch for ch in str(value) if ch >= " " and ch != "\x7f").strip()
    if not cleaned:
        return "unknown"
    width = 0.0
    out: List[str] = []
    for ch in cleaned:
        w = 1.8 if unicodedata.east_asian_width(ch) in ("W", "F") else 1.0
        if width + w > max_width:
            out.append("...")
            break
        out.append(ch)
        width += w
    return "".join(out)


def _visual_px(text: str, font_size: float) -> float:
    total = 0.0
    for ch in str(text):
        if unicodedata.east_asian_width(ch) in ("W", "F"):
            total += 1.02 * font_size
        elif ch in " .,|:;-·/\\()[]{}ilItfrj":
            total += 0.36 * font_size
        elif ch == "→":
            total += 0.90 * font_size
        elif ch.isupper() or ch in "MWmw@%":
            total += 0.72 * font_size
        else:
            total += 0.56 * font_size
    return total


def _safe_int(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return 0
    return value


def _cost_float(amount: Decimal) -> float:
    return round(float(amount), 6)


def _fmt_int(value: int) -> str:
    return f"{int(value or 0):,}"


def _fmt_usd(value: Union[float, Decimal]) -> str:
    quantized = Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return f"${quantized:,.2f}"


def _fmt_tokens_short(value: int) -> str:
    n = int(value or 0)
    if n >= 1_000_000_000:
        return f"{n / 1_000_000_000:.2f}B"
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    if n >= 1_000:
        return f"{n / 1_000:.1f}k"
    return str(n)


def _fmt_pct(value: Optional[float], dash: str = "-") -> str:
    if value is None:
        return dash
    return f"{value * 100:.1f}%"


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


def _persona_for_hour(hour: Optional[int], lang: str) -> Tuple[Optional[str], Optional[str]]:
    if hour is None:
        return None, None
    if 5 <= hour <= 11:
        pid = "early_bird"
    elif 12 <= hour <= 17:
        pid = "daytime_builder"
    elif 18 <= hour <= 22:
        pid = "evening_shipper"
    else:
        pid = "night_owl"
    return pid, _PERSONAS[pid]["zh" if lang == "zh" else "en"]


def _parse_local_dt(
    record: Dict[str, Any],
    tz_obj: tzinfo,
) -> Tuple[Optional[str], Optional[int]]:
    """Return ``(local_iso_date, local_hour_or_None)`` for a record."""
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
            return dt.date().isoformat(), dt.hour
    raw_date = record.get("date")
    if isinstance(raw_date, str) and len(raw_date) == 10:
        try:
            return date.fromisoformat(raw_date).isoformat(), None
        except ValueError:
            return None, None
    return None, None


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


def resolve_period_bounds(
    period: str,
    today: Optional[date] = None,
    tz: Optional[Union[tzinfo, str]] = None,
) -> Tuple[Optional[str], str, date]:
    """Return ``(period_start_or_None, period_end_iso, anchor_date)``."""
    if period not in VALID_PERIODS:
        raise ValueError(f"invalid period: {period!r}")
    tz_obj, _tz_label = _resolve_tz(tz)
    anchor = today or datetime.now(tz_obj).date()
    if period == "week":
        start = anchor - timedelta(days=6)
        return start.isoformat(), anchor.isoformat(), anchor
    if period == "month":
        start = date(anchor.year, anchor.month, 1)
        return start.isoformat(), anchor.isoformat(), anchor
    if period == "year":
        start = date(anchor.year, 1, 1)
        return start.isoformat(), anchor.isoformat(), anchor
    return None, anchor.isoformat(), anchor


def _compute_streaks(active_days: Sequence[str], anchor: date) -> Tuple[int, int]:
    """Return ``(longest_streak_days, current_streak_days)``.

    Current streak stays alive if the user was active today or yesterday
    (today may still be in progress), and drops to 0 after a full idle day.
    """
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
        return longest, 0

    current = 0
    while cursor in date_set:
        current += 1
        cursor -= timedelta(days=1)
    return longest, current


def _build_activity_series(
    period: str,
    period_start: str,
    period_end: str,
    by_day_tokens: Dict[str, int],
    lang: str,
) -> List[Dict[str, Any]]:
    """Aggregate activity bars for SVG sparkline (monthly for year/all, daily for week/month)."""
    start_d = date.fromisoformat(period_start)
    end_d = date.fromisoformat(period_end)
    span_days = (end_d - start_d).days + 1
    month_names = _MONTH_SHORT["zh" if lang == "zh" else "en"]

    if period in ("week", "month") or span_days <= 31:
        rows: List[Dict[str, Any]] = []
        cursor = start_d
        while cursor <= end_d:
            iso = cursor.isoformat()
            rows.append({"label": iso[5:], "tokens": int(by_day_tokens.get(iso, 0))})
            cursor += timedelta(days=1)
        return rows

    by_month: Dict[Tuple[int, int], int] = collections.defaultdict(int)
    for d_iso, tok in by_day_tokens.items():
        d_obj = date.fromisoformat(d_iso)
        by_month[(d_obj.year, d_obj.month)] += int(tok)

    # Walk inclusive months from start to end; cap to the latest 12 months.
    months: List[Tuple[int, int]] = []
    y, m = start_d.year, start_d.month
    while (y, m) <= (end_d.year, end_d.month):
        months.append((y, m))
        if m == 12:
            y += 1
            m = 1
        else:
            m += 1
    if len(months) > 12:
        months = months[-12:]
    return [
        {"label": month_names[mo - 1], "tokens": int(by_month.get((yr, mo), 0))}
        for yr, mo in months
    ]


def build_demo_records(
    *,
    period: str = "year",
    today: Optional[date] = None,
    tz: Optional[Union[tzinfo, str]] = None,
    sources: Optional[Sequence[str]] = None,
) -> List[Dict[str, Any]]:
    """Build deterministic synthetic records with zero local log access."""
    tz_obj, _tz_label = _resolve_tz(tz)
    start_iso, end_iso, anchor = resolve_period_bounds(period, today=today, tz=tz_obj)
    start_d = date.fromisoformat(start_iso) if start_iso else anchor - timedelta(days=364)
    end_d = date.fromisoformat(end_iso)

    rng = random.Random(DEMO_SEED)
    default_catalog = (
        ("claude", "claude-sonnet-5.5", 42),
        ("claude", "claude-opus-5.5", 16),
        ("codex", "gpt-5.3-codex", 18),
        ("gemini", "gemini-2.5-pro", 10),
        ("opencode", "deepseek-v4.1-flash", 9),
        ("gemini", "local-eval-preview", 5),  # unpriced slice for honesty check
    )
    extended_catalog = (
        ("antigravity", "gemini-4-neon", 12),
        ("cline", "claude-sonnet-5.5", 12),
        ("pi", "claude-opus-5.5", 10),
        ("qwen", "glm-5.4", 10),
        ("ccr", "glm-5.4", 10),
        ("ccr", "deepseek-v4-flash", 8),
    )
    allowed = {s for s in sources if s != "auto"} if sources else None
    if not allowed:
        catalog = list(default_catalog)
    else:
        catalog = [
            row for row in (*default_catalog, *extended_catalog)
            if row[0] in allowed
        ]
    if not catalog:
        return []
    weights = [row[2] for row in catalog]

    # Realistic evening peak hour (~21:00 -> Evening Shipper).
    hour_choices = [8, 9, 10, 14, 15, 16, 19, 20, 21, 21, 21, 22, 23]
    records: List[Dict[str, Any]] = []
    span = max(1, (end_d - start_d).days + 1)

    for offset in range(span):
        day_d = start_d + timedelta(days=offset)
        days_ago = (end_d - day_d).days
        # Guarantee a clean active streak at the end and an earlier longer streak.
        if days_ago < 6 or (14 <= days_ago <= 27):
            active = True
        elif span <= 7:
            active = True
        else:
            active_prob = 0.78 if day_d.weekday() < 5 else 0.48
            active = rng.random() < active_prob
        if not active:
            continue

        calls = rng.randint(2, 6) if day_d.weekday() in (1, 2, 3) else rng.randint(1, 4)
        for _ in range(calls):
            source, model, _w = rng.choices(catalog, weights=weights, k=1)[0]
            hour = rng.choice(hour_choices)
            minute = rng.randint(0, 59)
            local_dt = datetime(day_d.year, day_d.month, day_d.day, hour, minute, tzinfo=tz_obj)
            utc_ts = local_dt.astimezone(ZoneInfo("UTC")).isoformat().replace("+00:00", "Z")

            inp = rng.randint(4_000, 48_000)
            out = rng.randint(1_200, 14_000)
            cache_read = (
                rng.randint(20_000, 160_000)
                if source in ("claude", "codex", "opencode", "cline", "pi", "ccr")
                else rng.randint(4_000, 32_000)
            )
            cache_write = (
                rng.randint(0, 12_000)
                if (source in ("claude", "cline", "pi") or (source == "ccr" and model == "glm-5.4"))
                else 0
            )
            reasoning = (
                rng.randint(0, 4_000)
                if (
                    source != "ccr"
                    and model in ("gemini-2.5-pro", "deepseek-v4.1-flash", "gemini-4-neon", "glm-5.4")
                )
                else 0
            )
            total = inp + out + cache_read + cache_write + reasoning
            records.append({
                "ts": utc_ts,
                "date": day_d.isoformat(),
                "source": source,
                "model": model,
                "input": inp,
                "output": out,
                "cache_read": cache_read,
                "cache_write": cache_write,
                "reasoning": reasoning,
                "total": total,
                "billing": {
                    "v": 1,
                    "parts": [inp, out, cache_read, cache_write, reasoning],
                    "uncertain": False,
                },
            })
    return records


def build_wrapped(
    records: Sequence[Dict[str, Any]],
    *,
    period: str = "year",
    sources: Optional[Sequence[str]] = None,
    anonymize: bool = False,
    demo: bool = False,
    lang: str = "en",
    today: Optional[date] = None,
    tz: Optional[Union[tzinfo, str]] = None,
) -> Dict[str, Any]:
    """Compute privacy-safe aggregate wrapped analytics for ``records``."""
    from . import outcomes

    lang = "zh" if lang == "zh" else "en"
    tz_obj, tz_label = _resolve_tz(tz)
    start_bound, end_bound, anchor = resolve_period_bounds(period, today=today, tz=tz_obj)
    allowed_sources = set(sources) if sources else None
    rates_table = (
        outcomes._builtin_reference_rates()
        if demo
        else outcomes._reference_rates()
    )

    total_tokens = 0
    input_tokens = 0
    output_tokens = 0
    cache_read_tokens = 0
    cache_write_tokens = 0
    reasoning_tokens = 0
    requests = 0
    unpriced_tokens = 0
    total_cost = Decimal(0)
    cache_savings = Decimal(0)

    by_day_tokens: Dict[str, int] = collections.defaultdict(int)
    by_day_cost: Dict[str, Decimal] = collections.defaultdict(Decimal)
    weekday_tokens: Dict[int, int] = collections.defaultdict(int)
    weekday_reqs: Dict[int, int] = collections.defaultdict(int)
    hour_tokens: Dict[int, int] = collections.defaultdict(int)
    hour_reqs: Dict[int, int] = collections.defaultdict(int)

    src_tokens: Dict[str, int] = collections.defaultdict(int)
    src_reqs: Dict[str, int] = collections.defaultdict(int)
    src_cost: Dict[str, Decimal] = collections.defaultdict(Decimal)
    src_unpriced: Dict[str, int] = collections.defaultdict(int)

    mdl_tokens: Dict[str, int] = collections.defaultdict(int)
    mdl_reqs: Dict[str, int] = collections.defaultdict(int)
    mdl_cost: Dict[str, Decimal] = collections.defaultdict(Decimal)
    mdl_unpriced: Dict[str, int] = collections.defaultdict(int)

    min_guard = (
        (date.fromisoformat(start_bound) - timedelta(days=1)).isoformat()
        if start_bound is not None
        else None
    )
    max_guard = (date.fromisoformat(end_bound) + timedelta(days=1)).isoformat()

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
                if min_guard is not None and raw_date < min_guard:
                    continue
                if raw_date > max_guard:
                    continue

        rec_day, rec_hour = _parse_local_dt(record, tz_obj)
        if rec_day is None:
            continue
        if start_bound is not None and rec_day < start_bound:
            continue
        if period != "all" and rec_day > end_bound:
            continue

        raw_model = str(record.get("model") or "unknown")
        model = outcomes.canonical_model_name(raw_model) or raw_model

        tok = _safe_int(record.get("total"))
        inp = _safe_int(record.get("input"))
        out = _safe_int(record.get("output"))
        c_read = _safe_int(record.get("cache_read"))
        c_write = _safe_int(record.get("cache_write"))
        reas = _reasoning_tokens(record)

        total_tokens += tok
        input_tokens += inp
        output_tokens += out
        cache_read_tokens += c_read
        cache_write_tokens += c_write
        reasoning_tokens += reas
        requests += 1

        by_day_tokens[rec_day] += tok
        wd = date.fromisoformat(rec_day).weekday()
        weekday_tokens[wd] += tok
        weekday_reqs[wd] += 1
        if rec_hour is not None:
            hour_tokens[rec_hour] += tok
            hour_reqs[rec_hour] += 1

        src_tokens[source] += tok
        src_reqs[source] += 1
        mdl_tokens[model] += tok
        mdl_reqs[model] += 1

        parts, resolved_rates = outcomes._model_rates(record, rates_table)
        if parts is not None and resolved_rates is not None:
            cost = sum(
                (Decimal(int(part or 0)) * rate
                 for part, rate in zip(parts, resolved_rates)
                 if rate is not None and part),
                Decimal(0),
            ) / _MILLION
            total_cost += cost
            by_day_cost[rec_day] += cost
            src_cost[source] += cost
            mdl_cost[model] += cost

            # Honest prompt-cache savings estimate using alias-resolved rates:
            # only when both input and cache_read rates are confirmed positive diffs.
            if (
                len(parts) >= 3
                and len(resolved_rates) >= 3
                and resolved_rates[0] is not None
                and resolved_rates[2] is not None
            ):
                b_cr = _safe_int(int(parts[2] or 0))
                rate_diff = resolved_rates[0] - resolved_rates[2]
                if b_cr > 0 and rate_diff > 0:
                    cache_savings += Decimal(b_cr) * rate_diff / _MILLION
        else:
            unpriced_tokens += tok
            src_unpriced[source] += tok
            mdl_unpriced[model] += tok

    active_day_keys = sorted(by_day_tokens.keys())
    if period == "all":
        period_start = active_day_keys[0] if active_day_keys else anchor.isoformat()
        period_end = active_day_keys[-1] if active_day_keys else anchor.isoformat()
    else:
        period_start = start_bound or anchor.isoformat()
        period_end = end_bound

    longest_streak, current_streak = _compute_streaks(active_day_keys, anchor)

    peak_day: Optional[Dict[str, Any]] = None
    if by_day_tokens:
        best_day = min(
            by_day_tokens.keys(),
            key=lambda d: (-by_day_tokens[d], -by_day_cost[d], d),
        )
        peak_day = {
            "date": best_day,
            "total_tokens": by_day_tokens[best_day],
            "cost_usd": _cost_float(by_day_cost[best_day]),
        }

    busiest_weekday_index: Optional[int] = None
    busiest_weekday: Optional[str] = None
    if weekday_tokens:
        busiest_weekday_index = min(
            weekday_tokens.keys(),
            key=lambda wd: (-weekday_tokens[wd], -weekday_reqs[wd], wd),
        )
        busiest_weekday = _WEEKDAYS[lang][busiest_weekday_index]

    peak_hour: Optional[int] = None
    if hour_tokens:
        peak_hour = min(
            hour_tokens.keys(),
            key=lambda h: (-hour_tokens[h], -hour_reqs[h], h),
        )
    persona_id, persona_label = _persona_for_hour(peak_hour, lang)

    cache_denom = input_tokens + cache_read_tokens + cache_write_tokens
    cache_hit_rate: Optional[float] = (
        round(cache_read_tokens / cache_denom, 6) if cache_denom > 0 else None
    )

    top_sources: List[Dict[str, Any]] = []
    for source in sorted(
        src_tokens.keys(),
        key=lambda s: (-src_tokens[s], -src_cost[s], s),
    ):
        share_pct = round(src_tokens[source] / total_tokens * 100.0, 1) if total_tokens > 0 else 0.0
        top_sources.append({
            "source": source,
            "label": _SOURCE_LABELS.get(source, source),
            "total_tokens": src_tokens[source],
            "token_share_pct": share_pct,
            "requests": src_reqs[source],
            "cost_usd": _cost_float(src_cost[source]),
            "unpriced_tokens": src_unpriced[source],
        })

    ranked_models = sorted(
        mdl_tokens.keys(),
        key=lambda m: (-mdl_tokens[m], -mdl_cost[m], m),
    )[:TOP_MODELS_LIMIT]
    top_models: List[Dict[str, Any]] = []
    for rank, model in enumerate(ranked_models, 1):
        share_pct = round(mdl_tokens[model] / total_tokens * 100.0, 1) if total_tokens > 0 else 0.0
        if anonymize:
            shown_model = f"model-{rank}"
            shown_label = f"模型 {rank}" if lang == "zh" else f"Model {rank}"
        else:
            shown_model = model
            shown_label = config.pretty_model(model)
        top_models.append({
            "model": shown_model,
            "label": shown_label,
            "total_tokens": mdl_tokens[model],
            "token_share_pct": share_pct,
            "requests": mdl_reqs[model],
            "cost_usd": _cost_float(mdl_cost[model]),
            "unpriced_tokens": mdl_unpriced[model],
        })

    activity = _build_activity_series(period, period_start, period_end, by_day_tokens, lang)

    return {
        "schema": WRAPPED_SCHEMA,
        "period": period,
        "period_start": period_start,
        "period_end": period_end,
        "timezone": tz_label,
        "demo": bool(demo),
        "anonymized": bool(anonymize),
        "sources_filter": sorted(allowed_sources) if allowed_sources is not None else [],
        "total_tokens": total_tokens,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "cache_read_tokens": cache_read_tokens,
        "cache_write_tokens": cache_write_tokens,
        "reasoning_tokens": reasoning_tokens,
        "requests": requests,
        "cost_usd": _cost_float(total_cost),
        "unpriced_tokens": unpriced_tokens,
        "cache_hit_rate": cache_hit_rate,
        "cache_savings_usd": _cost_float(cache_savings),
        "active_days": len(active_day_keys),
        "longest_streak_days": longest_streak,
        "current_streak_days": current_streak,
        "peak_day": peak_day,
        "busiest_weekday": busiest_weekday,
        "busiest_weekday_index": busiest_weekday_index,
        "peak_hour": peak_hour,
        "coding_persona": persona_label,
        "coding_persona_id": persona_id,
        "top_sources": top_sources,
        "top_models": top_models,
        "activity": activity,
    }


def _stream_supports_unicode(stream: Any = None) -> bool:
    target = sys.stdout if stream is None else stream
    encoding = getattr(target, "encoding", None) or "utf-8"
    try:
        "█░·→—".encode(encoding)
    except (LookupError, UnicodeEncodeError):
        return False
    return True


def _ascii_bar(pct: float, width: int = 16, *, unicode_ok: bool = True) -> str:
    clamped = max(0.0, min(100.0, float(pct)))
    filled = int(round(clamped / 100.0 * width))
    if clamped > 0 and filled == 0:
        filled = 1
    full_ch = "█" if unicode_ok else "#"
    empty_ch = "░" if unicode_ok else "-"
    return full_ch * filled + empty_ch * (width - filled)


def _display_width(text: str) -> int:
    return sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1 for ch in text)


def _pad_right(text: str, width: int) -> str:
    pad = max(0, width - _display_width(text))
    return text + (" " * pad)


def format_terminal(
    report: Dict[str, Any],
    lang: str = "en",
    *,
    unicode_ok: Optional[bool] = None,
) -> str:
    """Render a structured bilingual terminal recap card."""
    lang = "zh" if lang == "zh" else "en"
    use_u = _stream_supports_unicode() if unicode_ok is None else bool(unicode_ok)
    sep = " · " if use_u else " | "
    arrow = " → " if use_u else " -> "
    dash = "—" if use_u else "-"
    rule = "─" * 56 if use_u else "-" * 56
    double_rule = "═" * 56 if use_u else "=" * 56

    period_title = _PERIOD_TITLES[lang].get(report["period"], report["period"])
    header_bits = [_t(lang, "brand"), period_title]
    if report.get("demo"):
        header_bits.append("DEMO" if lang == "en" else "演示")
    if report.get("anonymized"):
        header_bits.append(_t(lang, "anon_badge"))

    lines = [
        double_rule,
        sep.join(header_bits),
        f"{report['period_start']}{arrow}{report['period_end']}{sep}{report['timezone']}",
        double_rule,
    ]
    if report.get("demo"):
        lines.append(_t(lang, "demo_note"))

    if report["requests"] == 0:
        lines.extend(["", _t(lang, "empty"), rule])
        return "\n".join(lines)

    has_pricing = report["total_tokens"] > report["unpriced_tokens"]
    spend_str = _fmt_usd(report["cost_usd"]) if has_pricing else _t(lang, "no_ref_price")
    lines.extend([
        "",
        f"  {_pad_right(_t(lang, 'total_tokens'), 16)} {_fmt_int(report['total_tokens'])} ({_fmt_tokens_short(report['total_tokens'])})",
        f"  {_pad_right(_t(lang, 'est_spend'), 16)} {spend_str}",
        f"  {_pad_right(_t(lang, 'requests'), 16)} {_fmt_int(report['requests'])}",
    ])
    if report["cache_hit_rate"] is not None:
        cache_s = _fmt_pct(report["cache_hit_rate"], dash)
        if report["cache_savings_usd"] >= 0.005:
            cache_line = f"{cache_s}{sep}{_t(lang, 'cache_saved', amount=_fmt_usd(report['cache_savings_usd']))}"
        else:
            cache_line = cache_s
        lines.append(f"  {_pad_right(_t(lang, 'cache_read'), 16)} {cache_line}")
    if report["unpriced_tokens"] > 0:
        lines.append(f"  {_t(lang, 'unpriced_note', tokens=_fmt_int(report['unpriced_tokens']))}")

    lines.extend([
        "",
        f"  {_t(lang, 'breakdown')}",
        f"    {_pad_right(_t(lang, 'input'), 12)} {_fmt_int(report['input_tokens']):>14}    "
        f"{_pad_right(_t(lang, 'output'), 12)} {_fmt_int(report['output_tokens']):>14}",
        f"    {_pad_right(_t(lang, 'cache_read'), 12)} {_fmt_int(report['cache_read_tokens']):>14}    "
        f"{_pad_right(_t(lang, 'cache_write'), 12)} {_fmt_int(report['cache_write_tokens']):>14}",
        f"    {_pad_right(_t(lang, 'reasoning'), 12)} {_fmt_int(report['reasoning_tokens']):>14}",
        "",
        rule,
        f"  {_t(lang, 'rhythm')}",
        f"    {_pad_right(_t(lang, 'active_days'), 16)} {_fmt_int(report['active_days'])}",
        f"    {_pad_right(_t(lang, 'longest_streak'), 16)} {_t(lang, 'days_unit', n=report['longest_streak_days'])}",
        f"    {_pad_right(_t(lang, 'current_streak'), 16)} {_t(lang, 'days_unit', n=report['current_streak_days'])}",
    ])
    if report["peak_day"] is not None:
        pd = report["peak_day"]
        lines.append(
            f"    {_pad_right(_t(lang, 'peak_day'), 16)} {pd['date']}{sep}{_fmt_tokens_short(pd['total_tokens'])} {_t(lang, 'tokens_unit')}{sep}{_fmt_usd(pd['cost_usd'])}"
        )
    if report["busiest_weekday"] is not None:
        lines.append(f"    {_pad_right(_t(lang, 'busiest_weekday'), 16)} {report['busiest_weekday']}")
    if report["peak_hour"] is not None and report["coding_persona"] is not None:
        lines.append(
            f"    {_pad_right(_t(lang, 'persona'), 16)} {_t(lang, 'persona_pill', persona=report['coding_persona'], hour=report['peak_hour'])}"
        )

    if report["top_sources"]:
        lines.extend(["", rule, f"  {_t(lang, 'sources')} ({_t(lang, 'by_tokens')})"])
        for row in report["top_sources"]:
            bar = _ascii_bar(row["token_share_pct"], 16, unicode_ok=use_u)
            lines.append(
                f"    {_pad_right(row['label'], 14)} {bar} {row['token_share_pct']:5.1f}%  "
                f"{_fmt_tokens_short(row['total_tokens']):>7}  {_fmt_usd(row['cost_usd']):>8}"
            )

    if report["top_models"]:
        lines.extend(["", rule, f"  {_t(lang, 'models')} ({_t(lang, 'top5_by_tokens')})"])
        for row in report["top_models"]:
            bar = _ascii_bar(row["token_share_pct"], 14, unicode_ok=use_u)
            lines.append(
                f"    {_pad_right(_clean_label(row['label'], 22), 22)} {bar} {row['token_share_pct']:5.1f}%  "
                f"{_fmt_tokens_short(row['total_tokens']):>7}"
            )

    lines.extend(["", rule, f"  {_t(lang, 'footer')}"])
    return "\n".join(lines)


def format_markdown(report: Dict[str, Any], lang: str = "en") -> str:
    """Render clean GitHub-flavored Markdown ready to paste into blogs/READMEs/posts."""
    lang = "zh" if lang == "zh" else "en"
    period_title = _PERIOD_TITLES[lang].get(report["period"], report["period"])
    title = f"## {_t(lang, 'brand')} — {period_title}"
    meta_bits = [f"`{report['period_start']}` → `{report['period_end']}`", f"`{report['timezone']}`"]
    if report.get("demo"):
        meta_bits.append(f"**{_t(lang, 'demo_badge')}**")
    if report.get("anonymized"):
        meta_bits.append(f"**{_t(lang, 'anon_badge')}**")

    lines = [title, "", " · ".join(meta_bits), ""]
    if report["requests"] == 0:
        lines.append(_t(lang, "empty"))
        return "\n".join(lines)

    has_pricing = report["total_tokens"] > report["unpriced_tokens"]
    spend_str = _fmt_usd(report["cost_usd"]) if has_pricing else _t(lang, "no_ref_price")
    lines.extend([
        f"| {_md_cell(_t(lang, 'col_metric'))} | {_md_cell(_t(lang, 'col_value'))} |",
        "|---|---:|",
        f"| {_md_cell(_t(lang, 'total_tokens'))} | `{_fmt_int(report['total_tokens'])}` ({_fmt_tokens_short(report['total_tokens'])}) |",
        f"| {_md_cell(_t(lang, 'est_spend'))} | `{spend_str}` |",
        f"| {_md_cell(_t(lang, 'requests'))} | `{_fmt_int(report['requests'])}` |",
        f"| {_md_cell(_t(lang, 'input'))} / {_md_cell(_t(lang, 'output'))} | `{_fmt_int(report['input_tokens'])}` / `{_fmt_int(report['output_tokens'])}` |",
        f"| {_md_cell(_t(lang, 'cache_read'))} / {_md_cell(_t(lang, 'cache_write'))} | `{_fmt_int(report['cache_read_tokens'])}` / `{_fmt_int(report['cache_write_tokens'])}` |",
        f"| {_md_cell(_t(lang, 'reasoning'))} | `{_fmt_int(report['reasoning_tokens'])}` |",
        f"| {_md_cell(_t(lang, 'cache_hit', pct='')) .strip()} | `{_fmt_pct(report['cache_hit_rate'], '—')}` |",
        f"| {_md_cell(_t(lang, 'cache_saved', amount='')) .strip()} | `{_fmt_usd(report['cache_savings_usd'])}` |",
        f"| {_md_cell(_t(lang, 'active_days'))} | `{report['active_days']}` |",
        f"| {_md_cell(_t(lang, 'longest_streak'))} | `{_t(lang, 'days_unit', n=report['longest_streak_days'])}` |",
        f"| {_md_cell(_t(lang, 'current_streak'))} | `{_t(lang, 'days_unit', n=report['current_streak_days'])}` |",
    ])
    if report["peak_day"] is not None:
        pd = report["peak_day"]
        lines.append(
            f"| {_md_cell(_t(lang, 'peak_day'))} | `{pd['date']}` ({_fmt_tokens_short(pd['total_tokens'])}, {_fmt_usd(pd['cost_usd'])}) |"
        )
    if report["busiest_weekday"] is not None:
        lines.append(f"| {_md_cell(_t(lang, 'busiest_weekday'))} | {_md_cell(report['busiest_weekday'])} |")
    if report["peak_hour"] is not None and report["coding_persona"] is not None:
        lines.append(
            f"| {_md_cell(_t(lang, 'persona'))} | {_md_cell(_t(lang, 'persona_pill', persona=report['coding_persona'], hour=report['peak_hour']))} |"
        )

    if report["unpriced_tokens"] > 0:
        lines.extend(["", f"> {_t(lang, 'unpriced_note', tokens=_fmt_int(report['unpriced_tokens']))}"])

    if report["top_sources"]:
        lines.extend([
            "",
            f"### {_t(lang, 'sources')}",
            "",
            f"| {_md_cell(_t(lang, 'col_source'))} | {_md_cell(_t(lang, 'col_tokens'))} | {_md_cell(_t(lang, 'col_share'))} | {_md_cell(_t(lang, 'col_requests'))} | {_md_cell(_t(lang, 'col_cost'))} |",
            "|---|---:|---:|---:|---:|",
        ])
        for row in report["top_sources"]:
            lines.append(
                f"| {_md_cell(row['label'])} | {_fmt_int(row['total_tokens'])} | "
                f"{row['token_share_pct']:.1f}% | {_fmt_int(row['requests'])} | {_fmt_usd(row['cost_usd'])} |"
            )

    if report["top_models"]:
        lines.extend([
            "",
            f"### {_t(lang, 'models')}",
            "",
            f"| {_md_cell(_t(lang, 'col_model'))} | {_md_cell(_t(lang, 'col_tokens'))} | {_md_cell(_t(lang, 'col_share'))} | {_md_cell(_t(lang, 'col_requests'))} | {_md_cell(_t(lang, 'col_cost'))} |",
            "|---|---:|---:|---:|---:|",
        ])
        for row in report["top_models"]:
            lines.append(
                f"| {_md_code_cell(row['label'])} | {_fmt_int(row['total_tokens'])} | "
                f"{row['token_share_pct']:.1f}% | {_fmt_int(row['requests'])} | {_fmt_usd(row['cost_usd'])} |"
            )

    lines.extend(["", f"> {_t(lang, 'footer')}"])
    return "\n".join(lines)


def _collapse_svg_sources(sources: Sequence[Dict[str, Any]], other_label: str) -> List[Dict[str, Any]]:
    if len(sources) <= SVG_MAX_SOURCES:
        return list(sources)
    head = list(sources[:SVG_MAX_SOURCES - 1])
    rest = sources[SVG_MAX_SOURCES - 1:]
    head.append({
        "source": "other",
        "label": other_label,
        "total_tokens": sum(r["total_tokens"] for r in rest),
        "token_share_pct": round(sum(r["token_share_pct"] for r in rest), 1),
        "requests": sum(r["requests"] for r in rest),
        "cost_usd": round(sum(r["cost_usd"] for r in rest), 6),
        "unpriced_tokens": sum(r["unpriced_tokens"] for r in rest),
    })
    return head


def format_svg(
    report: Dict[str, Any],
    *,
    theme: str = "dark",
    lang: str = "en",
    skin: str = "classic",
) -> str:
    """Render a crisp 1200x630 Apple-style Bento SVG card (stdlib only, zero external URLs)."""
    lang = "zh" if lang == "zh" else "en"
    palette, skin_key = _resolve_svg_palette(theme, skin)
    is_styled = skin_key != "classic"
    is_demo = bool(report.get("demo"))
    is_empty = report["requests"] == 0
    has_pricing = report["total_tokens"] > report["unpriced_tokens"]
    aria_label = _t(lang, "aria_label_demo" if is_demo else "aria_label")
    period_title = _PERIOD_TITLES[lang].get(report["period"], report["period"])
    series = palette["series"]

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{SVG_WIDTH}" height="{SVG_HEIGHT}" '
        f'viewBox="0 0 {SVG_WIDTH} {SVG_HEIGHT}" role="img" aria-label="{_esc(aria_label)}">',
        "<style>",
        f"  .t {{ font-family: {_FONT_STACK}; }}",
        '  .num { font-variant-numeric: tabular-nums; font-feature-settings: "tnum" 1; }',
        "</style>",
        f'<rect width="{SVG_WIDTH}" height="{SVG_HEIGHT}" fill="{palette["canvas"]}"/>',
    ]

    if is_styled:
        if palette.get("grain"):
            grain_color, grain_op, grain_step = palette["grain"]
            parts.append(
                f'<path d="{_brushed_grain_path(SVG_WIDTH, SVG_HEIGHT, grain_step)}" '
                f'fill="none" stroke="{grain_color}" stroke-opacity="{grain_op}" stroke-width="1"/>'
            )
        if palette.get("tray"):
            t_fill, t_fill_op, t_stroke, t_stroke_op, t_rim_op = palette["tray"]
            parts.append(
                f'<rect x="20" y="16" width="{SVG_WIDTH - 40}" height="{SVG_HEIGHT - 32}" rx="32" '
                f'fill="{t_fill}" fill-opacity="{t_fill_op}" '
                f'stroke="{t_stroke}" stroke-opacity="{t_stroke_op}" stroke-width="1"/>'
            )
            parts.append(
                f'<line x1="52" y1="16.8" x2="{SVG_WIDTH - 52}" y2="16.8" '
                f'stroke="{palette["rim_color"]}" stroke-opacity="{t_rim_op}" '
                f'stroke-width="1" stroke-linecap="round"/>'
            )

    # Header bar
    parts.append(f'<rect x="48" y="34" width="40" height="40" rx="11" fill="{palette["accent"]}"/>')
    if is_styled and palette.get("mark_rim_opacity") != "0":
        parts.append(
            f'<line x1="59" y1="34.8" x2="77" y2="34.8" stroke="#FCFDFE" '
            f'stroke-opacity="{palette["mark_rim_opacity"]}" stroke-width="1" stroke-linecap="round"/>'
        )
    parts.append(
        f'<text x="68" y="60" text-anchor="middle" class="t" font-size="18" '
        f'font-weight="700" fill="{palette["text_on_accent"]}">Tk</text>'
    )
    parts.append(
        f'<text x="102" y="53" class="t" font-size="22" font-weight="700" '
        f'letter-spacing="-0.02em" fill="{palette["text_primary"]}">{_esc(_t(lang, "brand"))}</text>'
    )
    parts.append(
        f'<text x="102" y="71" class="t" font-size="12.5" font-weight="400" '
        f'fill="{palette["text_secondary"]}">{_esc(_t(lang, "subtitle", period_title=period_title))}</text>'
    )

    period_text = f"{report['period_start']} → {report['period_end']}  ·  {report['timezone']}"
    pill_w = max(210, min(420, int(_visual_px(period_text, 12.5) + 34)))
    pill_x = 1152 - pill_w
    right_edge = pill_x - 10
    if is_demo:
        demo_text = _t(lang, "demo_badge")
        demo_w = max(130, min(230, int(_visual_px(demo_text, 12) + 42)))
        demo_x = right_edge - demo_w
        parts.append(
            f'<rect x="{demo_x}" y="38" width="{demo_w}" height="32" rx="16" '
            f'fill="{palette["demo"]}" fill-opacity="{palette["demo_bg_opacity"]}" '
            f'stroke="{palette["demo"]}" stroke-opacity="{palette["demo_border_opacity"]}" stroke-width="1"/>'
        )
        parts.append(f'<circle cx="{demo_x + 16}" cy="54" r="3.5" fill="{palette["demo"]}"/>')
        parts.append(
            f'<text x="{demo_x + 26}" y="58.5" class="t" font-size="12" font-weight="600" '
            f'fill="{palette["demo"]}">{_esc(demo_text)}</text>'
        )
        right_edge = demo_x - 10
    if report.get("anonymized"):
        anon_text = _t(lang, "anon_badge")
        anon_w = max(92, min(140, int(_visual_px(anon_text, 11.5) + 26)))
        anon_x = right_edge - anon_w
        if anon_x > 340:
            if is_styled:
                pill_fill_attr = (
                    f'fill="{palette["pill"]}" fill-opacity="{palette["pill_fill_opacity"]}"'
                    if palette["pill_fill_opacity"] != "1"
                    else f'fill="{palette["pill"]}"'
                )
                parts.append(
                    f'<rect x="{anon_x}" y="38" width="{anon_w}" height="32" rx="16" '
                    f'{pill_fill_attr} stroke="{palette["border_color"]}" '
                    f'stroke-opacity="{palette["pill_border_opacity"]}" stroke-width="1"/>'
                )
                if palette.get("rim_color") and palette.get("pill_rim_opacity") != "0":
                    parts.append(
                        f'<line x1="{anon_x + 16}" y1="38.8" x2="{anon_x + anon_w - 16}" y2="38.8" '
                        f'stroke="{palette["rim_color"]}" stroke-opacity="{palette["pill_rim_opacity"]}" '
                        f'stroke-width="0.9" stroke-linecap="round"/>'
                    )
            else:
                parts.append(
                    f'<rect x="{anon_x}" y="38" width="{anon_w}" height="32" rx="16" '
                    f'fill="{palette["pill"]}" stroke="{palette["hairline"]}" '
                    f'stroke-opacity="{palette["hairline_opacity"]}" stroke-width="1"/>'
                )
            parts.append(
                f'<text x="{anon_x + anon_w / 2:.1f}" y="58.5" text-anchor="middle" '
                f'class="t" font-size="11.5" font-weight="600" '
                f'fill="{palette["text_secondary"]}">{_esc(anon_text)}</text>'
            )

    if is_styled:
        pill_fill_attr = (
            f'fill="{palette["pill"]}" fill-opacity="{palette["pill_fill_opacity"]}"'
            if palette["pill_fill_opacity"] != "1"
            else f'fill="{palette["pill"]}"'
        )
        parts.append(
            f'<rect x="{pill_x}" y="38" width="{pill_w}" height="32" rx="16" '
            f'{pill_fill_attr} stroke="{palette["border_color"]}" '
            f'stroke-opacity="{palette["pill_border_opacity"]}" stroke-width="1"/>'
        )
        if palette.get("rim_color") and palette.get("pill_rim_opacity") != "0":
            parts.append(
                f'<line x1="{pill_x + 16}" y1="38.8" x2="{pill_x + pill_w - 16}" y2="38.8" '
                f'stroke="{palette["rim_color"]}" stroke-opacity="{palette["pill_rim_opacity"]}" '
                f'stroke-width="0.9" stroke-linecap="round"/>'
            )
    else:
        parts.append(
            f'<rect x="{pill_x}" y="38" width="{pill_w}" height="32" rx="16" '
            f'fill="{palette["pill"]}" stroke="{palette["hairline"]}" '
            f'stroke-opacity="{palette["hairline_opacity"]}" stroke-width="1"/>'
        )
    parts.append(
        f'<text x="{pill_x + pill_w / 2:.1f}" y="58.5" text-anchor="middle" '
        f'class="t num" font-size="12.5" font-weight="500" '
        f'fill="{palette["text_primary"]}">{_esc(period_text)}</text>'
    )

    # Bento Card Shells (4 crisp rounded cards)
    def _card(x: int, y: int, w: int, h: int) -> None:
        if not is_styled:
            parts.append(
                f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="22" '
                f'fill="{palette["card"]}" stroke="{palette["hairline"]}" '
                f'stroke-opacity="{palette["hairline_opacity"]}" stroke-width="1"/>'
            )
            return
        card_rx = palette["card_rx"]
        card_fill_attr = (
            f'fill="{palette["card"]}" fill-opacity="{palette["card_fill_opacity"]}"'
            if palette["card_fill_opacity"] != "1"
            else f'fill="{palette["card"]}"'
        )
        parts.append(
            f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{card_rx}" '
            f'{card_fill_attr} stroke="{palette["border_color"]}" '
            f'stroke-opacity="{palette["border_opacity"]}" '
            f'stroke-width="{palette["border_width"]}"/>'
        )
        if palette.get("inner_bevel_color"):
            parts.append(
                f'<rect x="{x + 1}" y="{y + 1}" width="{w - 2}" height="{h - 2}" '
                f'rx="{card_rx - 1}" fill="none" stroke="{palette["inner_bevel_color"]}" '
                f'stroke-opacity="{palette["inner_bevel_opacity"]}" stroke-width="1"/>'
            )
        if palette.get("rim_color"):
            parts.append(
                f'<line x1="{x + card_rx}" y1="{y + 0.8:.1f}" '
                f'x2="{x + w - card_rx}" y2="{y + 0.8:.1f}" '
                f'stroke="{palette["rim_color"]}" stroke-opacity="{palette["rim_opacity"]}" '
                f'stroke-width="1" stroke-linecap="round"/>'
            )
            if palette.get("rim_sub_opacity") and palette["rim_sub_opacity"] != "0":
                parts.append(
                    f'<line x1="{x + card_rx + 12}" y1="{y + 1.9:.1f}" '
                    f'x2="{x + w - card_rx - 12}" y2="{y + 1.9:.1f}" '
                    f'stroke="{palette["rim_color"]}" stroke-opacity="{palette["rim_sub_opacity"]}" '
                    f'stroke-width="0.75" stroke-linecap="round"/>'
                )

    _card(48, 102, 552, 248)   # Hero
    _card(620, 102, 532, 248)  # Rhythm & sparkline
    _card(48, 368, 552, 188)   # Sources
    _card(620, 368, 532, 188)  # Top models

    # ---- Card 1: Hero KPI ----
    parts.append(
        f'<text x="76" y="138" class="t" font-size="14" font-weight="500" '
        f'fill="{palette["text_secondary"]}">{_esc(_t(lang, "total_tokens"))}</text>'
    )
    hero_val = _fmt_tokens_short(report["total_tokens"])
    parts.append(
        f'<text x="76" y="204" class="t num" font-size="60" font-weight="700" '
        f'letter-spacing="-0.03em" fill="{palette["text_primary"]}">'
        f'{_esc(hero_val)}'
        f'<tspan dx="10" font-size="20" font-weight="500" '
        f'fill="{palette["text_secondary"]}">{_esc(_t(lang, "tokens_unit"))}</tspan></text>'
    )
    meta_bits: List[str] = []
    if has_pricing:
        meta_bits.append(f"{_t(lang, 'est_spend')} {_fmt_usd(report['cost_usd'])}")
    elif not is_empty:
        meta_bits.append(_t(lang, "no_ref_price"))
    meta_bits.append(_t(lang, "requests_count", n=_fmt_int(report["requests"])))
    if report["total_tokens"] > 0 and report["unpriced_tokens"] > 0:
        up_pct = report["unpriced_tokens"] / report["total_tokens"] * 100.0
        if up_pct >= 5.0:
            meta_bits.append(_t(lang, "unpriced_pct", pct=f"{up_pct:.0f}"))
    parts.append(
        f'<text x="76" y="236" class="t num" font-size="14" font-weight="400" '
        f'fill="{palette["text_secondary"]}">{_esc("  ·  ".join(meta_bits))}</text>'
    )
    parts.append(
        f'<line x1="76" y1="256" x2="572" y2="256" stroke="{palette["hairline"]}" '
        f'stroke-opacity="{palette["hairline_opacity"]}" stroke-width="1"/>'
    )

    # Pill 1: cache hit / savings
    if report["cache_hit_rate"] is not None:
        hit_s = _fmt_pct(report["cache_hit_rate"])
        if report["cache_savings_usd"] >= 0.005:
            cache_text = _t(lang, "cache_line", pct=hit_s, amount=_fmt_usd(report["cache_savings_usd"]))
            dot_color = palette["savings"]
            bg_op = palette["savings_bg_opacity"]
            bd_op = palette["savings_border_opacity"]
        else:
            cache_text = _t(lang, "cache_hit", pct=hit_s)
            dot_color = palette["text_secondary"]
            bg_op = "0.08"
            bd_op = "0.18"
        cw = max(160, min(496, int(_visual_px(cache_text, 12.5) + 46)))
        parts.append(
            f'<rect x="76" y="270" width="{cw}" height="30" rx="15" '
            f'fill="{dot_color}" fill-opacity="{bg_op}" '
            f'stroke="{dot_color}" stroke-opacity="{bd_op}" stroke-width="1"/>'
        )
        parts.append(f'<circle cx="93" cy="285" r="3.5" fill="{dot_color}"/>')
        parts.append(
            f'<text x="104" y="289.5" class="t num" font-size="12.5" font-weight="600" '
            f'fill="{dot_color}">{_esc(cache_text)}</text>'
        )

    # Pill 2: coding persona
    if report["peak_hour"] is not None and report["coding_persona"] is not None:
        persona_text = _t(lang, "persona_pill", persona=report["coding_persona"], hour=report["peak_hour"])
        pw = max(180, min(496, int(_visual_px(persona_text, 12.5) + 46)))
        parts.append(
            f'<rect x="76" y="308" width="{pw}" height="30" rx="15" '
            f'fill="{palette["accent"]}" fill-opacity="{palette["accent_bg_opacity"]}" '
            f'stroke="{palette["accent"]}" stroke-opacity="{palette["accent_border_opacity"]}" stroke-width="1"/>'
        )
        parts.append(f'<circle cx="93" cy="323" r="3.5" fill="{palette["accent"]}"/>')
        parts.append(
            f'<text x="104" y="327.5" class="t num" font-size="12.5" font-weight="600" '
            f'fill="{palette["accent"]}">{_esc(persona_text)}</text>'
        )

    # ---- Card 2: Rhythm & Activity Sparkline ----
    parts.append(
        f'<text x="648" y="138" class="t" font-size="14" font-weight="500" '
        f'fill="{palette["text_secondary"]}">{_esc(_t(lang, "rhythm"))}</text>'
    )
    peak_right = (
        _t(lang, "peak_day_short", date=report["peak_day"]["date"])
        if report["peak_day"] is not None
        else _t(lang, "no_activity")
    )
    parts.append(
        f'<text x="1124" y="138" text-anchor="end" class="t num" font-size="12" '
        f'font-weight="400" fill="{palette["text_tertiary"]}">{_esc(peak_right)}</text>'
    )

    stats = (
        (_t(lang, "active_days"), _fmt_int(report["active_days"])),
        (_t(lang, "longest_streak"), _t(lang, "days_unit", n=report["longest_streak_days"])),
        (_t(lang, "current_streak"), _t(lang, "days_unit", n=report["current_streak_days"])),
    )
    for idx, (s_label, s_val) in enumerate(stats):
        tx = 648 + idx * 163
        if is_styled:
            tile_fill_attr = (
                f'fill="{palette["tile"]}" fill-opacity="{palette["tile_fill_opacity"]}"'
                if palette.get("tile_fill_opacity", "1") != "1"
                else f'fill="{palette["tile"]}"'
            )
            tile_rx = 8 if skin_key == "ink" else 12
            parts.append(
                f'<rect x="{tx}" y="152" width="150" height="62" rx="{tile_rx}" '
                f'{tile_fill_attr} stroke="{palette["border_color"]}" '
                f'stroke-opacity="{palette["tile_border_opacity"]}" stroke-width="1"/>'
            )
        else:
            parts.append(f'<rect x="{tx}" y="152" width="150" height="62" rx="12" fill="{palette["tile"]}"/>')
        parts.append(
            f'<text x="{tx + 14}" y="174" class="t" font-size="11.5" font-weight="500" '
            f'fill="{palette["text_secondary"]}">{_esc(s_label)}</text>'
        )
        parts.append(
            f'<text x="{tx + 14}" y="202" class="t num" font-size="22" font-weight="700" '
            f'fill="{palette["text_primary"]}">{_esc(s_val)}</text>'
        )

    activity = report.get("activity") or []
    chart_x, chart_y, chart_w, chart_h = 648, 228, 476, 64
    base_y = chart_y + chart_h
    if activity:
        peak_val = max((row["tokens"] for row in activity), default=0)
        count = len(activity)
        gap = 3 if count > 18 else 6
        bar_w = max(4.0, (chart_w - gap * (count - 1)) / count)
        total_w = bar_w * count + gap * (count - 1)
        start_x = chart_x + (chart_w - total_w) / 2.0
        for idx, row in enumerate(activity):
            bx = start_x + idx * (bar_w + gap)
            val = row["tokens"]
            if peak_val <= 0 or val <= 0:
                parts.append(
                    f'<rect x="{bx:.1f}" y="{base_y - 3}" width="{bar_w:.1f}" '
                    f'height="3" rx="1.5" fill="{palette["spark_zero"]}"/>'
                )
            else:
                bh = max(5.0, (val / peak_val) * chart_h)
                op = palette["spark_peak_opacity"] if val == peak_val else palette["spark_bar_opacity"]
                parts.append(
                    f'<rect x="{bx:.1f}" y="{base_y - bh:.1f}" width="{bar_w:.1f}" '
                    f'height="{bh:.1f}" rx="{min(4.0, bar_w / 2):.1f}" '
                    f'fill="{palette["accent"]}" fill-opacity="{op}"/>'
                )
        parts.append(
            f'<text x="{chart_x}" y="310" class="t num" font-size="11.5" '
            f'fill="{palette["text_tertiary"]}">{_esc(activity[0]["label"])}</text>'
        )
        if count > 1:
            parts.append(
                f'<text x="{chart_x + chart_w}" y="310" text-anchor="end" class="t num" '
                f'font-size="11.5" fill="{palette["text_tertiary"]}">{_esc(activity[-1]["label"])}</text>'
            )

    if report["busiest_weekday"] is not None:
        parts.append(
            f'<text x="648" y="335" class="t" font-size="12.5" font-weight="500" '
            f'fill="{palette["text_secondary"]}">'
            f'{_esc(_t(lang, "busiest_short", day=report["busiest_weekday"]))}</text>'
        )
    if report["peak_day"] is not None:
        parts.append(
            f'<text x="1124" y="335" text-anchor="end" class="t num" font-size="12.5" '
            f'font-weight="500" fill="{palette["text_secondary"]}">'
            f'{_esc(_t(lang, "peak_tok", val=_fmt_tokens_short(report["peak_day"]["total_tokens"])))}</text>'
        )

    # ---- Card 3: Sources Breakdown ----
    parts.append(
        f'<text x="76" y="398" class="t" font-size="14" font-weight="500" '
        f'fill="{palette["text_secondary"]}">{_esc(_t(lang, "sources"))}</text>'
    )
    parts.append(
        f'<text x="572" y="398" text-anchor="end" class="t" font-size="12" '
        f'fill="{palette["text_tertiary"]}">{_esc(_t(lang, "by_tokens"))}</text>'
    )
    shown_sources = _collapse_svg_sources(report["top_sources"], _t(lang, "other"))
    seg_x, seg_y, seg_w, seg_h = 76, 412, 496, 14
    track_fill_attr = (
        f'fill="{palette["track"]}" fill-opacity="{palette["track_fill_opacity"]}"'
        if is_styled and palette.get("track_fill_opacity", "1") != "1"
        else f'fill="{palette["track"]}"'
    )
    if not shown_sources or is_empty:
        parts.append(
            f'<rect x="{seg_x}" y="{seg_y}" width="{seg_w}" height="{seg_h}" rx="7" {track_fill_attr}/>'
        )
        parts.append(
            f'<text x="324" y="492" text-anchor="middle" class="t" font-size="14" '
            f'fill="{palette["text_tertiary"]}">{_esc(_t(lang, "empty"))}</text>'
        )
    else:
        parts.append(
            f'<defs><clipPath id="wrapped-seg-clip"><rect x="{seg_x}" y="{seg_y}" '
            f'width="{seg_w}" height="{seg_h}" rx="7"/></clipPath></defs>'
        )
        parts.append(
            f'<rect x="{seg_x}" y="{seg_y}" width="{seg_w}" height="{seg_h}" rx="7" {track_fill_attr}/>'
        )
        parts.append('<g clip-path="url(#wrapped-seg-clip)">')
        seg_gap = 2.0
        usable_w = seg_w - seg_gap * max(0, len(shown_sources) - 1)
        cursor_x = float(seg_x)
        for idx, row in enumerate(shown_sources):
            share = max(0.0, row["token_share_pct"] / 100.0)
            sw = (
                (seg_x + seg_w) - cursor_x
                if idx == len(shown_sources) - 1
                else max(4.0, usable_w * share)
            )
            color = series[min(idx, len(series) - 1)]
            parts.append(
                f'<rect x="{cursor_x:.1f}" y="{seg_y}" width="{sw:.1f}" height="{seg_h}" fill="{color}"/>'
            )
            cursor_x += sw + seg_gap
        parts.append("</g>")

        for idx, row in enumerate(shown_sources):
            ry = 450 + idx * 23
            color = series[min(idx, len(series) - 1)]
            parts.append(f'<circle cx="82" cy="{ry - 4}" r="4" fill="{color}"/>')
            parts.append(
                f'<text x="96" y="{ry}" class="t" font-size="13" font-weight="500" '
                f'fill="{palette["text_primary"]}">{_esc(_clean_label(row["label"], 20))}</text>'
            )
            req_s = _t(lang, "requests_short", n=_fmt_int(row["requests"]))
            parts.append(
                f'<text x="488" y="{ry}" text-anchor="end" class="t num" font-size="12" '
                f'fill="{palette["text_tertiary"]}">{_esc(req_s)}</text>'
            )
            parts.append(
                f'<text x="572" y="{ry}" text-anchor="end" class="t num" font-size="13" '
                f'font-weight="600" fill="{palette["text_secondary"]}">{row["token_share_pct"]:.1f}%</text>'
            )

    # ---- Card 4: Top 5 Models ----
    parts.append(
        f'<text x="648" y="398" class="t" font-size="14" font-weight="500" '
        f'fill="{palette["text_secondary"]}">{_esc(_t(lang, "models"))}</text>'
    )
    parts.append(
        f'<text x="1124" y="398" text-anchor="end" class="t" font-size="12" '
        f'fill="{palette["text_tertiary"]}">{_esc(_t(lang, "top5_by_tokens"))}</text>'
    )
    models = report["top_models"][:TOP_MODELS_LIMIT]
    if not models or is_empty:
        parts.append(
            f'<text x="886" y="492" text-anchor="middle" class="t" font-size="14" '
            f'fill="{palette["text_tertiary"]}">{_esc(_t(lang, "empty"))}</text>'
        )
    else:
        max_pct = max((r["token_share_pct"] for r in models), default=100.0) or 100.0
        for idx, row in enumerate(models):
            ry = 424 + idx * 28
            color = series[min(idx, len(series) - 1)]
            parts.append(
                f'<text x="648" y="{ry}" class="t" font-size="12.5" font-weight="500" '
                f'fill="{palette["text_primary"]}">{_esc(_clean_label(row["label"], 26))}</text>'
            )
            right_lbl = f"{_fmt_tokens_short(row['total_tokens'])}  ·  {row['token_share_pct']:.1f}%"
            parts.append(
                f'<text x="1124" y="{ry}" text-anchor="end" class="t num" font-size="12" '
                f'font-weight="500" fill="{palette["text_secondary"]}">{_esc(right_lbl)}</text>'
            )
            parts.append(f'<rect x="648" y="{ry + 6}" width="476" height="4.5" rx="2.25" {track_fill_attr}/>')
            bar_w = max(5.0, 476.0 * (row["token_share_pct"] / max_pct))
            parts.append(f'<rect x="648" y="{ry + 6}" width="{bar_w:.1f}" height="4.5" rx="2.25" fill="{color}"/>')

    # Footer
    footer_left = _t(lang, "svg_footer")
    if has_pricing:
        footer_left = f"{footer_left}  ·  {_t(lang, 'svg_footer_ref')}"
    parts.append(
        f'<text x="48" y="594" class="t" font-size="12.5" '
        f'fill="{palette["text_tertiary"]}">{_esc(footer_left)}</text>'
    )
    parts.append(
        f'<text x="1152" y="594" text-anchor="end" class="t" font-size="12.5" '
        f'font-weight="500" fill="{palette["text_secondary"]}">{_esc(FOOTER_REPO)}</text>'
    )
    parts.append("</svg>")
    return "\n".join(parts) + "\n"


def _atomic_write(path: str, content: str) -> None:
    target = os.path.expanduser(path)
    parent = os.path.dirname(os.path.abspath(target))
    if parent:
        os.makedirs(parent, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".tokens-wrapped-", suffix=".tmp", dir=parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
        os.replace(tmp_path, target)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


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
        prog="tokens wrapped",
        description=_t(lang, "help_desc"),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=_t(lang, "help_examples"),
    )
    parser.add_argument("--period", choices=VALID_PERIODS, default="year", help=_t(lang, "help_period"))
    parser.add_argument("--format", choices=VALID_FORMATS, default="term", help=_t(lang, "help_format"))
    parser.add_argument("--theme", choices=VALID_THEMES, default="dark", help=_t(lang, "help_theme"))
    parser.add_argument("--skin", choices=VALID_SKINS, default="classic", help=_t(lang, "help_skin"))
    parser.add_argument("--source", action="append", help=_t(lang, "help_source"))
    parser.add_argument("--demo", action="store_true", help=_t(lang, "help_demo"))
    parser.add_argument("--anonymize", action="store_true", help=_t(lang, "help_anonymize"))
    parser.add_argument("--output", metavar="PATH", help=_t(lang, "help_output"))
    parser.add_argument("--lang", choices=lang_module.SUPPORTED, help=_t(lang, "help_lang"))
    parser.add_argument("--timezone", metavar="ZONE", help=_t(lang, "help_timezone"))
    parser.add_argument("--no-cache", action="store_true", help=_t(lang, "help_no_cache"))
    return parser


def _parse_argv(
    raw_argv: Sequence[str],
    valid_sources: Sequence[str],
) -> Tuple[Optional[Dict[str, Any]], int]:
    hint = _lang_hint(raw_argv)
    lang = _error_lang(hint)
    args_list = list(raw_argv)

    # Check for --help before full parsing, while still rejecting invalid --lang.
    tokens: List[str] = []
    removed_cmd = False
    after_dd = False
    i = 0
    while i < len(args_list):
        tok = args_list[i]
        if not after_dd and tok == "--":
            after_dd = True
            i += 1
            continue
        if not after_dd and tok in ("-h", "--help"):
            if hint is not None and hint not in lang_module.SUPPORTED:
                return None, _fail("en", "err_invalid_lang", value=repr(hint))
            _build_help_parser(lang).print_help()
            return None, 0
        if not after_dd and not removed_cmd and tok == "wrapped":
            removed_cmd = True
            i += 1
            continue
        tokens.append(tok)
        if not after_dd and tok in _VALUE_FLAGS and i + 1 < len(args_list):
            tokens.append(args_list[i + 1])
            i += 2
            continue
        i += 1

    opts: Dict[str, Any] = {
        "period": "year",
        "format": "term",
        "theme": "dark",
        "skin": "classic",
        "sources": [],
        "demo": False,
        "anonymize": False,
        "output": None,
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
        elif flag == "--format":
            if value not in VALID_FORMATS:
                return None, _fail(lang, "err_invalid_format", value=repr(value))
            opts["format"] = value
        elif flag == "--theme":
            if value not in VALID_THEMES:
                return None, _fail(lang, "err_invalid_theme", value=repr(value))
            opts["theme"] = value
        elif flag == "--skin":
            if value not in VALID_SKINS:
                return None, _fail(lang, "err_invalid_skin", value=repr(value))
            opts["skin"] = value
        elif flag == "--source":
            if value != "auto" and value not in valid_sources:
                choices = ", ".join(sorted(valid_sources) + ["auto"])
                return None, _fail(lang, "err_invalid_source", value=repr(value), choices=choices)
            opts["sources"].append(value)
        elif flag == "--output":
            if not value:
                return None, _fail(lang, "err_missing_value", flag="--output")
            opts["output"] = value
        elif flag == "--lang":
            if value not in lang_module.SUPPORTED:
                return None, _fail(lang, "err_invalid_lang", value=repr(value))
            opts["lang"] = value
            lang = value
        elif flag == "--timezone":
            opts["timezone"] = value

    opts["lang"] = opts["lang"] or lang
    return opts, 0


def run_cli(
    raw_argv: Sequence[str],
    *,
    records_loader: Optional[Callable[..., List[Dict[str, Any]]]] = None,
    today: Optional[date] = None,
) -> int:
    """Entry point for ``tokens wrapped``."""
    from . import readers, sources as source_registry

    valid_sources = sorted(source_registry.NAMES)
    opts, rc = _parse_argv(raw_argv, valid_sources)
    if opts is None:
        return rc

    try:
        tz_obj, _tz_label = _resolve_tz(opts["timezone"])
    except ValueError:
        return _fail(opts["lang"], "err_invalid_tz", value=repr(opts["timezone"]))

    explicit_sources = [s for s in opts["sources"] if s != "auto"]
    if opts["demo"]:
        # Zero local log scan in --demo mode.
        records = build_demo_records(
            period=opts["period"],
            today=today,
            tz=tz_obj,
            sources=explicit_sources or None,
        )
        filter_sources: Optional[List[str]] = explicit_sources or None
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
        filter_sources = selected_sources if explicit_sources else None

    report = build_wrapped(
        records,
        period=opts["period"],
        sources=filter_sources,
        anonymize=opts["anonymize"],
        demo=opts["demo"],
        lang=opts["lang"],
        today=today,
        tz=tz_obj,
    )

    fmt = opts["format"]
    output = opts["output"]
    writing_file = bool(output and output != "-")

    if fmt == "json":
        rendered = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    elif fmt == "md":
        rendered = format_markdown(report, lang=opts["lang"]) + "\n"
    elif fmt == "svg":
        rendered = format_svg(report, theme=opts["theme"], lang=opts["lang"], skin=opts["skin"])
    else:
        unicode_ok = True if writing_file else _stream_supports_unicode(sys.stdout)
        rendered = format_terminal(report, lang=opts["lang"], unicode_ok=unicode_ok) + "\n"

    if writing_file:
        try:
            _atomic_write(output, rendered)
        except OSError as exc:
            print(_t(opts["lang"], "write_failed", path=output, error=exc), file=sys.stderr)
            return 1
        print(_t(opts["lang"], "saved", path=output))
        return 0

    if not writing_file and fmt != "term":
        enc = getattr(sys.stdout, "encoding", None) or "utf-8"
        try:
            rendered.encode(enc)
        except (LookupError, UnicodeEncodeError):
            rendered = rendered.encode(enc, errors="replace").decode(enc)
    sys.stdout.write(rendered)
    return 0
