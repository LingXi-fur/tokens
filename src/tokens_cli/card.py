"""Generate a zero-dependency, anonymized 1200x630 Apple-style SVG share card.

Only aggregate statistics ever enter the rendered SVG: period dates, total
estimated USD spend (or total tokens when no records are priceable), token and
call counts, estimated prompt-cache savings, daily activity bars, tool share
breakdown, and the top 4 models. Project names, working directories, session
IDs, session titles, and conversation text are never read or rendered.

Zero network requests, zero external fonts, zero gradients, zero blur filters.
"""
from __future__ import annotations

import collections
from datetime import date, datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
import os
import sys
import unicodedata
from xml.sax.saxutils import escape as xml_escape

from . import config, demo, outcomes, readers

WIDTH = 1200
HEIGHT = 630
DEFAULT_DAYS = 30
SPARKLINE_MAX_DAYS = 30
MAX_TOOLS = 5
MAX_MODELS = 4
DEFAULT_FILENAME = "tokens-card.svg"
FOOTER_REPO = "github.com/LingXi-fur/tokens"

FONT_STACK = (
    '-apple-system, BlinkMacSystemFont, "SF Pro Display", "SF Pro Text", '
    '"PingFang SC", "Hiragino Sans GB", "Helvetica Neue", "Microsoft YaHei", '
    'sans-serif'
)

SOURCE_LABELS = {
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

THEMES = {
    "dark": {
        "canvas": "#000000",
        "card": "#1C1C1E",
        "pill": "#2C2C2E",
        "track": "#2C2C2E",
        "hairline": "#FFFFFF",
        "hairline_opacity": "0.08",
        "text_primary": "#F5F5F7",
        "text_secondary": "#98989D",
        "text_tertiary": "#6E6E73",
        "text_on_accent": "#F5F5F7",
        "accent": "#0A84FF",
        "demo": "#FF9F0A",
        "demo_bg_opacity": "0.16",
        "demo_border_opacity": "0.36",
        "savings": "#30D158",
        "savings_bg_opacity": "0.14",
        "savings_border_opacity": "0.28",
        "spark_bar_opacity": "0.42",
        "spark_peak_opacity": "0.95",
        "spark_zero": "#2C2C2E",
        "series": ("#0A84FF", "#8E8E93", "#636366", "#48484A", "#3A3A3C"),
    },
    "light": {
        "canvas": "#E8E8ED",
        "card": "#F6F6F8",
        "pill": "#E2E2E8",
        "track": "#E2E2E8",
        "hairline": "#000000",
        "hairline_opacity": "0.08",
        "text_primary": "#1D1D1F",
        "text_secondary": "#636366",
        "text_tertiary": "#86868B",
        "text_on_accent": "#F6F6F8",
        "accent": "#0066CC",
        "demo": "#B25000",
        "demo_bg_opacity": "0.12",
        "demo_border_opacity": "0.30",
        "savings": "#1D7E36",
        "savings_bg_opacity": "0.10",
        "savings_border_opacity": "0.24",
        "spark_bar_opacity": "0.38",
        "spark_peak_opacity": "0.92",
        "spark_zero": "#D8D8DF",
        "series": ("#0066CC", "#6E6E73", "#8E8E93", "#AEAEB2", "#C7C7CC"),
    },
}

VALID_SKINS = ("classic", "glass", "titanium", "ink")

# Skin palettes layered on top of THEMES[theme] for non-classic skins.
# Pure crisp vector geometry only: zero gradients, zero blur filters, zero URLs.
_SKINS = {
    "glass": {
        "dark": {
            "canvas": "#06080D",
            "tray": ("#101520", "0.52", "#FFFFFF", "0.075", "0.18"),
            "card": "#141923",
            "card_fill_opacity": "0.86",
            "card_rx": 24,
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
            "demo": "#FFB340",
            "demo_bg_opacity": "0.16",
            "demo_border_opacity": "0.38",
            "savings": "#32D74B",
            "savings_bg_opacity": "0.14",
            "savings_border_opacity": "0.30",
            "spark_bar_opacity": "0.44",
            "spark_peak_opacity": "0.96",
            "spark_zero": "#282E3B",
            "series": ("#2997FF", "#64D2FF", "#9AA2B2", "#666E7C", "#464D5A"),
            "grain": None,
            "mark_rim_opacity": "0.40",
        },
        "light": {
            "canvas": "#E2E7EF",
            "tray": ("#EFF3F8", "0.62", "#1D2433", "0.07", "0.85"),
            "card": "#F8FAFD",
            "card_fill_opacity": "0.86",
            "card_rx": 24,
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
            "demo": "#B25000",
            "demo_bg_opacity": "0.12",
            "demo_border_opacity": "0.30",
            "savings": "#1A7F37",
            "savings_bg_opacity": "0.10",
            "savings_border_opacity": "0.26",
            "spark_bar_opacity": "0.40",
            "spark_peak_opacity": "0.94",
            "spark_zero": "#CED5DF",
            "series": ("#0066CC", "#4F9CE4", "#727C8C", "#9BA4B3", "#C0C7D2"),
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
            "card_rx": 24,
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
            "demo": "#D99B52",
            "demo_bg_opacity": "0.15",
            "demo_border_opacity": "0.36",
            "savings": "#63C784",
            "savings_bg_opacity": "0.13",
            "savings_border_opacity": "0.28",
            "spark_bar_opacity": "0.38",
            "spark_peak_opacity": "0.95",
            "spark_zero": "#323339",
            "series": ("#E2DDD2", "#B8B3A8", "#8F8A80", "#69655E", "#4A4742"),
            "grain": ("#EDEAE3", "0.026", 8),
            "mark_rim_opacity": "0.34",
        },
        "light": {
            "canvas": "#DEDCD7",
            "tray": None,
            "card": "#F1F0EC",
            "card_fill_opacity": "0.96",
            "card_rx": 24,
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
            "demo": "#9A5A12",
            "demo_bg_opacity": "0.12",
            "demo_border_opacity": "0.30",
            "savings": "#246B3E",
            "savings_bg_opacity": "0.10",
            "savings_border_opacity": "0.24",
            "spark_bar_opacity": "0.34",
            "spark_peak_opacity": "0.92",
            "spark_zero": "#CECBC3",
            "series": ("#3B3934", "#615E58", "#85817A", "#A8A49C", "#C5C1B9"),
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
            "card_rx": 14,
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
            "card_rx": 14,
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


def _resolve_palette(theme, skin):
    theme_key = "light" if theme == "light" else "dark"
    skin_key = skin if skin in VALID_SKINS else "classic"
    if skin_key == "classic":
        return THEMES[theme_key], "classic", theme_key
    palette = dict(THEMES[theme_key])
    palette.update(_SKINS[skin_key][theme_key])
    return palette, skin_key, theme_key


def _brushed_grain_path(width, height, step):
    return " ".join(f"M0 {y}.5H{width}" for y in range(6, height, step))


TEXT = {
    "en": {
        "aria_label": "tokens usage summary card",
        "aria_label_demo": "tokens synthetic demo usage summary card",
        "demo_badge": "DEMO · Synthetic data",
        "subtitle": "Local-first AI Coding Usage",
        "period_days": "{days}d",
        "hero_spend": "Estimated spend",
        "hero_tokens": "Total tokens",
        "tokens_unit": "tokens",
        "calls_one": "{n} call",
        "calls_many": "{n} calls",
        "unpriced_suffix": "{pct}% unpriced",
        "no_ref_price": "no reference price",
        "cache_saved": "Estimated cache savings {amount}",
        "cache_read_share": "Cache read {pct}%",
        "daily_activity": "Daily activity",
        "last_n_days": "Last {n}d",
        "peak": "peak {val}",
        "tools": "Tool breakdown",
        "models": "Top models",
        "by_spend": "by spend",
        "by_tokens": "by tokens",
        "other": "Other",
        "empty": "No usage in this period",
        "footer_left": "tokens · generated locally · aggregate stats",
        "footer_ref": "official ref. rates",
        "saved": "Share card: {path}",
        "write_failed": "Could not write {path}: {error}",
        "incomplete": "Local log collection is incomplete; no share card was written.",
    },
    "zh": {
        "aria_label": "tokens 用量摘要卡片",
        "aria_label_demo": "tokens 合成演示用量摘要卡片",
        "demo_badge": "演示 · 合成数据",
        "subtitle": "本地优先 AI 编程用量",
        "period_days": "{days} 天",
        "hero_spend": "估算花费",
        "hero_tokens": "总 token",
        "tokens_unit": "token",
        "calls_one": "{n} 次调用",
        "calls_many": "{n} 次调用",
        "unpriced_suffix": "{pct}% 待定价",
        "no_ref_price": "暂无官方参考价",
        "cache_saved": "缓存估算价差 {amount}",
        "cache_read_share": "缓存读占比 {pct}%",
        "daily_activity": "每日活动",
        "last_n_days": "近 {n} 天",
        "peak": "峰值 {val}",
        "tools": "工具分布",
        "models": "主力模型",
        "by_spend": "按花费",
        "by_tokens": "按 token",
        "other": "其他",
        "empty": "此时间段内暂无用量",
        "footer_left": "tokens · 本地生成 · 仅聚合统计",
        "footer_ref": "按官方参考价估算",
        "saved": "分享卡片：{path}",
        "write_failed": "无法写入 {path}：{error}",
        "incomplete": "本地日志采集不完整，未生成分享卡片。",
    },
}


def _esc(value):
    return xml_escape(str(value), {'"': "&quot;", "'": "&apos;"})


def _clean_label(value, max_width=28):
    """Strip control chars and truncate cleanly by estimated display width."""
    cleaned = "".join(
        ch for ch in str(value)
        if ch >= " " and ch != "\x7f"
    ).strip()
    if not cleaned:
        return "unknown"
    width = 0.0
    out = []
    for ch in cleaned:
        w = 1.8 if unicodedata.east_asian_width(ch) in ("W", "F") else 1.0
        if width + w > max_width:
            out.append("…")
            break
        out.append(ch)
        width += w
    return "".join(out)


def _visual_px(text, font_size):
    """Conservative SVG text width estimate in pixels without external fonts."""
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


def _fmt_money(amount):
    quantized = amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return f"{quantized:,.2f}"


def _fmt_tokens(value):
    value = int(value or 0)
    if value >= 1_000_000_000:
        return f"{value / 1_000_000_000:.2f}B"
    if value >= 1_000_000:
        return f"{value / 1_000_000:.1f}M"
    if value >= 1_000:
        return f"{value / 1_000:.1f}k"
    return str(value)


def _fmt_int(value):
    return f"{int(value or 0):,}"


def _fmt_pct(ratio):
    pct = max(0.0, min(100.0, ratio * 100.0))
    if 0 < pct < 1:
        return "<1%"
    return f"{pct:.0f}%"


def _format_full_share_pcts(shares):
    """Round a complete tool breakdown by largest remainder, keeping <1% labels."""
    if not shares or abs(sum(shares) - 1) > 1e-9:
        return [_fmt_pct(s) for s in shares]

    # Remove float noise before ranking equal remainders. Prefer the larger
    # share on ties, then preserve the original order for identical shares.
    raw = [Decimal(str(round(s * 100, 12))) for s in shares]
    major = [i for i, pct in enumerate(raw) if pct >= 1]
    units = [int(pct) for pct in raw]
    tiny = any(0 < pct < 1 for pct in raw)
    target = 100
    if tiny:
        # A visible positive slice must not sit next to a label of 100%.
        subtotal = sum((raw[i] for i in major), Decimal(0))
        target = min(99, int(subtotal.to_integral_value(rounding=ROUND_HALF_UP)))
    order = sorted(major, key=lambda i: (raw[i] - units[i], raw[i]), reverse=True)
    for i in order[:target - sum(units)]:
        units[i] += 1
    return ["<1%" if 0 < pct < 1 else f"{units[i]}%" for i, pct in enumerate(raw)]


def _resolve_range(since=None, until=None, today=None, default_days=DEFAULT_DAYS):
    """Return inclusive ``(since_iso, until_iso)`` dates."""
    anchor = today or datetime.now(config.TZ).date()
    end = date.fromisoformat(until) if until else anchor
    start = (
        date.fromisoformat(since)
        if since
        else end - timedelta(days=default_days - 1)
    )
    return start.isoformat(), end.isoformat()


def _source_label(source):
    return SOURCE_LABELS.get(source, source or "unknown")


def build_summary(records, since, until, *, demo=False):
    """Aggregate strictly anonymized metrics from ``records`` in ``[since, until]``."""
    rates_table = (
        outcomes._builtin_reference_rates()
        if demo
        else outcomes._reference_rates()
    )

    total_tokens = 0
    total_calls = 0
    total_cache_read = 0
    priced_tokens = 0
    total_cost = Decimal(0)
    cache_savings = Decimal(0)

    by_day_tokens = collections.defaultdict(int)
    by_tool_tokens = collections.defaultdict(int)
    by_tool_cost = collections.defaultdict(Decimal)
    by_model_tokens = collections.defaultdict(int)
    by_model_cost = collections.defaultdict(Decimal)

    for record in records:
        if not isinstance(record, dict):
            continue
        day = record.get("date")
        if not isinstance(day, str) or not (since <= day <= until):
            continue
        source = str(record.get("source") or "unknown")
        raw_model = str(record.get("model") or "unknown")
        model = outcomes.canonical_model_name(raw_model) or raw_model

        tokens = max(0, int(record.get("total") or 0))
        cache_read = max(0, int(record.get("cache_read") or 0))

        total_tokens += tokens
        total_calls += 1
        total_cache_read += cache_read
        by_day_tokens[day] += tokens
        by_tool_tokens[source] += tokens
        by_model_tokens[model] += tokens

        parts, rates = outcomes._model_rates(record, rates_table)
        if parts is not None and rates is not None:
            cost = sum(
                Decimal(int(part or 0)) * rate
                for part, rate in zip(parts, rates)
                if rate is not None
            ) / Decimal(1_000_000)
            total_cost += cost
            priced_tokens += tokens
            by_tool_cost[source] += cost
            by_model_cost[model] += cost

        # Prompt-cache savings mirror CostCore.cacheSavings():
        # only unflagged records with confirmed input and cache_read rates.
        b_parts, uncertain = readers.billing_view(record)
        if not uncertain and len(b_parts) >= 3:
            b_cr = max(0, int(b_parts[2] or 0))
            model_rates = outcomes._record_rates(record, rates_table)
            if (
                b_cr > 0
                and model_rates is not None
                and len(model_rates) >= 3
                and model_rates[0] is not None
                and model_rates[2] is not None
            ):
                diff = model_rates[0] - model_rates[2]
                if diff > 0:
                    cache_savings += Decimal(b_cr) * diff / Decimal(1_000_000)

    has_pricing = priced_tokens > 0
    metric = "spend" if has_pricing else "tokens"

    start_d = date.fromisoformat(since)
    end_d = date.fromisoformat(until)
    period_days = max(1, (end_d - start_d).days + 1)

    spark_days = min(period_days, SPARKLINE_MAX_DAYS)
    spark_start = end_d - timedelta(days=spark_days - 1)
    daily = []
    for offset in range(spark_days):
        d_iso = (spark_start + timedelta(days=offset)).isoformat()
        daily.append((d_iso, int(by_day_tokens.get(d_iso, 0))))

    def _ranked_rows(value_map, token_map, total_value):
        keys = set(token_map) | set(value_map)
        rows = []
        for key in keys:
            val = value_map[key]
            share = float(val / total_value) if total_value > 0 else 0.0
            rows.append({
                "key": key,
                "value": val,
                "tokens": token_map[key],
                "share": share,
            })
        rows.sort(key=lambda r: (-r["value"], -r["tokens"], r["key"]))
        return rows

    if has_pricing:
        tools_all = _ranked_rows(by_tool_cost, by_tool_tokens, total_cost)
        models_all = _ranked_rows(by_model_cost, by_model_tokens, total_cost)
    else:
        tools_all = _ranked_rows(by_tool_tokens, by_tool_tokens, total_tokens)
        models_all = _ranked_rows(by_model_tokens, by_model_tokens, total_tokens)

    unpriced_tokens = max(0, total_tokens - priced_tokens)
    unpriced_share = (unpriced_tokens / total_tokens) if total_tokens > 0 else 0.0
    cache_read_share = (total_cache_read / total_tokens) if total_tokens > 0 else 0.0

    return {
        "since": since,
        "until": until,
        "days": period_days,
        "metric": metric,
        "has_pricing": has_pricing,
        "total_cost": total_cost,
        "total_tokens": total_tokens,
        "total_calls": total_calls,
        "priced_tokens": priced_tokens,
        "unpriced_tokens": unpriced_tokens,
        "unpriced_share": unpriced_share,
        "cache_read": total_cache_read,
        "cache_read_share": cache_read_share,
        "cache_savings": cache_savings,
        "daily": daily,
        "tools": tools_all,
        "models": models_all,
    }


def _collapse_tools(tools, other_label):
    # Name all five supported tools. Only group actual overflow.
    limit = MAX_TOOLS if len(tools) <= MAX_TOOLS else MAX_TOOLS - 1
    shown = [
        {"label": _source_label(row["key"]), "value": row["value"], "share": row["share"]}
        for row in tools[:limit]
    ]
    rest = tools[limit:]
    if rest:
        shown.append({
            "label": other_label,
            "value": sum(row["value"] for row in rest),
            "share": sum(row["share"] for row in rest),
        })
    return shown


def render_svg(summary, *, theme="dark", lang="en", demo=False, skin="classic"):
    """Render a crisp 1200x630 Apple-style SVG share card."""
    palette, skin_key, _theme_key = _resolve_palette(theme, skin)
    is_styled = skin_key != "classic"
    copy = TEXT["zh" if lang == "zh" else "en"]
    has_pricing = summary["has_pricing"]
    is_empty = summary["total_calls"] == 0
    is_demo = bool(demo)
    aria_label = copy["aria_label_demo"] if is_demo else copy["aria_label"]

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{WIDTH}" height="{HEIGHT}" '
        f'viewBox="0 0 {WIDTH} {HEIGHT}" role="img" aria-label="{_esc(aria_label)}">',
        "<style>",
        f"  .t {{ font-family: {FONT_STACK}; }}",
        '  .num { font-variant-numeric: tabular-nums; font-feature-settings: "tnum" 1; }',
        "</style>",
        f'<rect width="{WIDTH}" height="{HEIGHT}" fill="{palette["canvas"]}"/>',
    ]

    if is_styled:
        if palette.get("grain"):
            grain_color, grain_op, grain_step = palette["grain"]
            parts.append(
                f'<path d="{_brushed_grain_path(WIDTH, HEIGHT, grain_step)}" '
                f'fill="none" stroke="{grain_color}" stroke-opacity="{grain_op}" stroke-width="1"/>'
            )
        if palette.get("tray"):
            t_fill, t_fill_op, t_stroke, t_stroke_op, t_rim_op = palette["tray"]
            parts.append(
                f'<rect x="20" y="16" width="{WIDTH - 40}" height="{HEIGHT - 32}" rx="32" '
                f'fill="{t_fill}" fill-opacity="{t_fill_op}" '
                f'stroke="{t_stroke}" stroke-opacity="{t_stroke_op}" stroke-width="1"/>'
            )
            parts.append(
                f'<line x1="52" y1="16.8" x2="{WIDTH - 52}" y2="16.8" '
                f'stroke="{palette["rim_color"]}" stroke-opacity="{t_rim_op}" '
                f'stroke-width="1" stroke-linecap="round"/>'
            )

    # Top row: Brand mark + subtitle (left), optional demo pill + period pill (right)
    parts.append(
        f'<rect x="48" y="36" width="40" height="40" rx="11" fill="{palette["accent"]}"/>'
    )
    if is_styled and palette.get("mark_rim_opacity") != "0":
        parts.append(
            f'<line x1="59" y1="36.8" x2="77" y2="36.8" stroke="#FCFDFE" '
            f'stroke-opacity="{palette["mark_rim_opacity"]}" stroke-width="1" stroke-linecap="round"/>'
        )
    parts.append(
        f'<text x="68" y="62" text-anchor="middle" class="t" font-size="18" '
        f'font-weight="700" fill="{palette["text_on_accent"]}">Tk</text>'
    )
    parts.append(
        f'<text x="102" y="55" class="t" font-size="22" font-weight="700" '
        f'letter-spacing="-0.02em" fill="{palette["text_primary"]}">tokens</text>'
    )
    parts.append(
        f'<text x="102" y="74" class="t" font-size="13" font-weight="400" '
        f'fill="{palette["text_secondary"]}">{_esc(copy["subtitle"])}</text>'
    )

    days_label = copy["period_days"].format(days=summary["days"])
    period_text = f"{summary['since']} → {summary['until']}  ·  {days_label}"
    pill_w = max(216, min(460, int(_visual_px(period_text, 13) + 36)))
    pill_x = 1152 - pill_w
    if is_demo:
        demo_text = copy["demo_badge"]
        demo_w = max(140, min(260, int(_visual_px(demo_text, 13) + 48)))
        demo_x = pill_x - 12 - demo_w
        parts.append(
            f'<rect x="{demo_x}" y="39" width="{demo_w}" height="34" rx="17" '
            f'fill="{palette["demo"]}" fill-opacity="{palette["demo_bg_opacity"]}" '
            f'stroke="{palette["demo"]}" stroke-opacity="{palette["demo_border_opacity"]}" '
            f'stroke-width="1"/>'
        )
        parts.append(
            f'<circle cx="{demo_x + 18}" cy="56" r="4" fill="{palette["demo"]}"/>'
        )
        parts.append(
            f'<text x="{demo_x + 30}" y="61" class="t" font-size="13" font-weight="600" '
            f'fill="{palette["demo"]}">{_esc(demo_text)}</text>'
        )
    if is_styled:
        pill_fill_attr = (
            f'fill="{palette["pill"]}" fill-opacity="{palette["pill_fill_opacity"]}"'
            if palette["pill_fill_opacity"] != "1"
            else f'fill="{palette["pill"]}"'
        )
        parts.append(
            f'<rect x="{pill_x}" y="39" width="{pill_w}" height="34" rx="17" '
            f'{pill_fill_attr} stroke="{palette["border_color"]}" '
            f'stroke-opacity="{palette["pill_border_opacity"]}" stroke-width="1"/>'
        )
        if palette.get("rim_color") and palette.get("pill_rim_opacity") != "0":
            parts.append(
                f'<line x1="{pill_x + 17}" y1="39.8" x2="{pill_x + pill_w - 17}" y2="39.8" '
                f'stroke="{palette["rim_color"]}" stroke-opacity="{palette["pill_rim_opacity"]}" '
                f'stroke-width="0.9" stroke-linecap="round"/>'
            )
    else:
        parts.append(
            f'<rect x="{pill_x}" y="39" width="{pill_w}" height="34" rx="17" '
            f'fill="{palette["pill"]}" stroke="{palette["hairline"]}" '
            f'stroke-opacity="{palette["hairline_opacity"]}" stroke-width="1"/>'
        )
    parts.append(
        f'<text x="{pill_x + pill_w / 2:.1f}" y="61" text-anchor="middle" '
        f'class="t num" font-size="13" font-weight="500" '
        f'fill="{palette["text_primary"]}">{_esc(period_text)}</text>'
    )

    # Bento cards
    left_x, left_y, left_w, card_h = 48, 108, 560, 432
    right_x, right_y, right_w = 628, 108, 524
    if is_styled:
        card_rx = palette["card_rx"]
        card_fill_attr = (
            f'fill="{palette["card"]}" fill-opacity="{palette["card_fill_opacity"]}"'
            if palette["card_fill_opacity"] != "1"
            else f'fill="{palette["card"]}"'
        )

        def _append_styled_card(cx, cy, cw, ch):
            parts.append(
                f'<rect x="{cx}" y="{cy}" width="{cw}" height="{ch}" rx="{card_rx}" '
                f'{card_fill_attr} stroke="{palette["border_color"]}" '
                f'stroke-opacity="{palette["border_opacity"]}" '
                f'stroke-width="{palette["border_width"]}"/>'
            )
            if palette.get("inner_bevel_color"):
                parts.append(
                    f'<rect x="{cx + 1}" y="{cy + 1}" width="{cw - 2}" height="{ch - 2}" '
                    f'rx="{card_rx - 1}" fill="none" stroke="{palette["inner_bevel_color"]}" '
                    f'stroke-opacity="{palette["inner_bevel_opacity"]}" stroke-width="1"/>'
                )
            if palette.get("rim_color"):
                parts.append(
                    f'<line x1="{cx + card_rx}" y1="{cy + 0.8:.1f}" '
                    f'x2="{cx + cw - card_rx}" y2="{cy + 0.8:.1f}" '
                    f'stroke="{palette["rim_color"]}" stroke-opacity="{palette["rim_opacity"]}" '
                    f'stroke-width="1" stroke-linecap="round"/>'
                )
                if palette.get("rim_sub_opacity") and palette["rim_sub_opacity"] != "0":
                    parts.append(
                        f'<line x1="{cx + card_rx + 12}" y1="{cy + 1.9:.1f}" '
                        f'x2="{cx + cw - card_rx - 12}" y2="{cy + 1.9:.1f}" '
                        f'stroke="{palette["rim_color"]}" stroke-opacity="{palette["rim_sub_opacity"]}" '
                        f'stroke-width="0.75" stroke-linecap="round"/>'
                    )

        _append_styled_card(left_x, left_y, left_w, card_h)
        _append_styled_card(right_x, right_y, right_w, card_h)
    else:
        parts.append(
            f'<rect x="{left_x}" y="{left_y}" width="{left_w}" height="{card_h}" rx="24" '
            f'fill="{palette["card"]}" stroke="{palette["hairline"]}" '
            f'stroke-opacity="{palette["hairline_opacity"]}" stroke-width="1"/>'
        )
        parts.append(
            f'<rect x="{right_x}" y="{right_y}" width="{right_w}" height="{card_h}" rx="24" '
            f'fill="{palette["card"]}" stroke="{palette["hairline"]}" '
            f'stroke-opacity="{palette["hairline_opacity"]}" stroke-width="1"/>'
        )

    # ---- Left Hero Card ----
    hero_label = copy["hero_spend"] if has_pricing else copy["hero_tokens"]
    parts.append(
        f'<text x="84" y="156" class="t" font-size="15" font-weight="500" '
        f'fill="{palette["text_secondary"]}">{_esc(hero_label)}</text>'
    )

    if has_pricing:
        money_str = _fmt_money(summary["total_cost"])
        hero_size = 68 if len(money_str) <= 8 else 56
        cur_size = int(hero_size * 0.62)
        cur_dy = int(hero_size * 0.16)
        parts.append(
            f'<text x="84" y="232" class="t num" font-size="{hero_size}" font-weight="700" '
            f'letter-spacing="-0.03em" fill="{palette["text_primary"]}">'
            f'<tspan font-size="{cur_size}" dy="-{cur_dy}" '
            f'fill="{palette["text_secondary"]}">$</tspan>'
            f'<tspan dy="{cur_dy}">{_esc(money_str)}</tspan></text>'
        )
    else:
        tok_str = _fmt_tokens(summary["total_tokens"])
        parts.append(
            f'<text x="84" y="232" class="t num" font-size="68" font-weight="700" '
            f'letter-spacing="-0.03em" fill="{palette["text_primary"]}">'
            f'{_esc(tok_str)}'
            f'<tspan dx="10" font-size="22" font-weight="500" '
            f'fill="{palette["text_secondary"]}">{_esc(copy["tokens_unit"])}</tspan></text>'
        )

    calls_label = (
        copy["calls_one"] if summary["total_calls"] == 1 else copy["calls_many"]
    ).format(n=_fmt_int(summary["total_calls"]))
    if has_pricing:
        meta_bits = [f"{_fmt_tokens(summary['total_tokens'])} {copy['tokens_unit']}", calls_label]
        if summary["unpriced_share"] >= 0.05:
            meta_bits.append(
                copy["unpriced_suffix"].format(pct=f"{summary['unpriced_share'] * 100:.0f}")
            )
    else:
        meta_bits = [calls_label]
        if not is_empty:
            meta_bits.append(copy["no_ref_price"])
    meta_text = "  ·  ".join(meta_bits)
    parts.append(
        f'<text x="84" y="268" class="t num" font-size="15" font-weight="400" '
        f'fill="{palette["text_secondary"]}">{_esc(meta_text)}</text>'
    )

    # Cache rate-difference pill (shown when >= $0.005) or subtle cache-read share pill
    savings = summary["cache_savings"]
    if savings >= Decimal("0.005"):
        pill_text = copy["cache_saved"].format(amount=f"${_fmt_money(savings)}")
        cp_w = max(200, min(488, int(_visual_px(pill_text, 13) + 56)))
        parts.append(
            f'<rect x="84" y="290" width="{cp_w}" height="32" rx="16" '
            f'fill="{palette["savings"]}" fill-opacity="{palette["savings_bg_opacity"]}" '
            f'stroke="{palette["savings"]}" stroke-opacity="{palette["savings_border_opacity"]}" '
            f'stroke-width="1"/>'
        )
        parts.append(
            f'<circle cx="102" cy="306" r="4" fill="{palette["savings"]}"/>'
        )
        parts.append(
            f'<text x="114" y="311" class="t num" font-size="13" font-weight="600" '
            f'fill="{palette["savings"]}">{_esc(pill_text)}</text>'
        )
    elif summary["cache_read"] > 0 and summary["total_tokens"] > 0:
        pill_text = copy["cache_read_share"].format(
            pct=f"{summary['cache_read_share'] * 100:.1f}"
        )
        cp_w = max(148, min(360, int(_visual_px(pill_text, 13) + 40)))
        parts.append(
            f'<rect x="84" y="290" width="{cp_w}" height="32" rx="16" '
            f'fill="{palette["pill"]}" stroke="{palette["hairline"]}" '
            f'stroke-opacity="{palette["hairline_opacity"]}" stroke-width="1"/>'
        )
        parts.append(
            f'<text x="{84 + cp_w / 2:.1f}" y="311" text-anchor="middle" '
            f'class="t num" font-size="13" font-weight="500" '
            f'fill="{palette["text_secondary"]}">{_esc(pill_text)}</text>'
        )

    # Mini bar sparkline
    daily = summary["daily"]
    peak_val = max((val for _, val in daily), default=0)
    spark_title = copy["daily_activity"]
    spark_meta = copy["last_n_days"].format(n=len(daily))
    if peak_val > 0:
        spark_meta = f"{spark_meta}  ·  {copy['peak'].format(val=_fmt_tokens(peak_val))}"
    parts.append(
        f'<line x1="84" y1="350" x2="572" y2="350" stroke="{palette["hairline"]}" '
        f'stroke-opacity="{palette["hairline_opacity"]}" stroke-width="1"/>'
    )
    parts.append(
        f'<text x="84" y="378" class="t" font-size="13" font-weight="500" '
        f'fill="{palette["text_secondary"]}">{_esc(spark_title)}</text>'
    )
    parts.append(
        f'<text x="572" y="378" text-anchor="end" class="t num" font-size="12" '
        f'font-weight="400" fill="{palette["text_tertiary"]}">{_esc(spark_meta)}</text>'
    )

    chart_x, chart_y, chart_w, chart_h = 84, 396, 488, 84
    baseline_y = chart_y + chart_h
    count = max(1, len(daily))
    gap = 4 if count >= 18 else 6
    bar_w = max(4.0, (chart_w - gap * (count - 1)) / count)
    total_bars_w = bar_w * count + gap * (count - 1)
    start_x = chart_x + (chart_w - total_bars_w) / 2.0

    for idx, (_d_iso, val) in enumerate(daily):
        bx = start_x + idx * (bar_w + gap)
        if peak_val <= 0 or val <= 0:
            parts.append(
                f'<rect x="{bx:.1f}" y="{baseline_y - 3}" width="{bar_w:.1f}" '
                f'height="3" rx="1.5" fill="{palette["spark_zero"]}"/>'
            )
            continue
        bh = max(6.0, (val / peak_val) * chart_h)
        by = baseline_y - bh
        is_peak = val == peak_val
        opacity = palette["spark_peak_opacity"] if is_peak else palette["spark_bar_opacity"]
        parts.append(
            f'<rect x="{bx:.1f}" y="{by:.1f}" width="{bar_w:.1f}" height="{bh:.1f}" '
            f'rx="{min(4.0, bar_w / 2):.1f}" fill="{palette["accent"]}" '
            f'fill-opacity="{opacity}"/>'
        )

    if daily:
        parts.append(
            f'<text x="84" y="502" class="t num" font-size="12" font-weight="400" '
            f'fill="{palette["text_tertiary"]}">{_esc(daily[0][0])}</text>'
        )
        parts.append(
            f'<text x="572" y="502" text-anchor="end" class="t num" font-size="12" '
            f'font-weight="400" fill="{palette["text_tertiary"]}">{_esc(daily[-1][0])}</text>'
        )

    # ---- Right Breakdown Card ----
    metric_hint = copy["by_spend"] if has_pricing else copy["by_tokens"]
    parts.append(
        f'<text x="660" y="156" class="t" font-size="15" font-weight="500" '
        f'fill="{palette["text_secondary"]}">{_esc(copy["tools"])}</text>'
    )
    parts.append(
        f'<text x="1120" y="156" text-anchor="end" class="t" font-size="12" '
        f'font-weight="400" fill="{palette["text_tertiary"]}">{_esc(metric_hint)}</text>'
    )

    tools = _collapse_tools(summary["tools"], copy["other"])
    seg_x, seg_y, seg_w, seg_h = 660, 174, 460, 14
    track_fill_attr = (
        f'fill="{palette["track"]}" fill-opacity="{palette["track_fill_opacity"]}"'
        if is_styled and palette.get("track_fill_opacity", "1") != "1"
        else f'fill="{palette["track"]}"'
    )
    if not tools or is_empty:
        parts.append(
            f'<rect x="{seg_x}" y="{seg_y}" width="{seg_w}" height="{seg_h}" '
            f'rx="7" {track_fill_attr}/>'
        )
    else:
        parts.append(
            f'<defs><clipPath id="seg-clip"><rect x="{seg_x}" y="{seg_y}" '
            f'width="{seg_w}" height="{seg_h}" rx="7"/></clipPath></defs>'
        )
        parts.append(
            f'<rect x="{seg_x}" y="{seg_y}" width="{seg_w}" height="{seg_h}" '
            f'rx="7" {track_fill_attr}/>'
        )
        parts.append('<g clip-path="url(#seg-clip)">')
        seg_gap = 2.0
        usable_w = seg_w - seg_gap * max(0, len(tools) - 1)
        cursor_x = float(seg_x)
        series = palette["series"]
        for idx, row in enumerate(tools):
            sw = (
                (seg_x + seg_w) - cursor_x
                if idx == len(tools) - 1
                else max(4.0, usable_w * row["share"])
            )
            color = series[min(idx, len(series) - 1)]
            parts.append(
                f'<rect x="{cursor_x:.1f}" y="{seg_y}" width="{sw:.1f}" '
                f'height="{seg_h}" fill="{color}"/>'
            )
            cursor_x += sw + seg_gap
        parts.append("</g>")

        # 2-column tool legend (up to 5 items: 3 left? -> 2x3 grid cleanly fits in 56px)
        series = palette["series"]
        shown_tools = tools[:MAX_TOOLS]
        tool_pcts = _format_full_share_pcts([row["share"] for row in shown_tools])
        for idx, row in enumerate(shown_tools):
            col = idx % 2
            r_idx = idx // 2
            lx = 660 + col * 240
            ly = 212 + r_idx * 24
            color = series[min(idx, len(series) - 1)]
            parts.append(f'<circle cx="{lx + 4}" cy="{ly - 4}" r="4" fill="{color}"/>')
            parts.append(
                f'<text x="{lx + 16}" y="{ly}" class="t" font-size="13" font-weight="500" '
                f'fill="{palette["text_primary"]}">{_esc(_clean_label(row["label"], 18))}</text>'
            )
            parts.append(
                f'<text x="{lx + 220}" y="{ly}" text-anchor="end" class="t num" font-size="13" '
                f'font-weight="500" fill="{palette["text_secondary"]}">'
                f'{_esc(tool_pcts[idx])}</text>'
            )

    # Divider before Top models
    div_y = 282
    parts.append(
        f'<line x1="660" y1="{div_y}" x2="1120" y2="{div_y}" stroke="{palette["hairline"]}" '
        f'stroke-opacity="{palette["hairline_opacity"]}" stroke-width="1"/>'
    )
    parts.append(
        f'<text x="660" y="314" class="t" font-size="15" font-weight="500" '
        f'fill="{palette["text_secondary"]}">{_esc(copy["models"])}</text>'
    )
    parts.append(
        f'<text x="1120" y="314" text-anchor="end" class="t" font-size="12" '
        f'font-weight="400" fill="{palette["text_tertiary"]}">{_esc(metric_hint)}</text>'
    )

    models = summary["models"][:MAX_MODELS]
    if not models or is_empty:
        parts.append(
            f'<text x="890" y="424" text-anchor="middle" class="t" font-size="15" '
            f'font-weight="400" fill="{palette["text_tertiary"]}">{_esc(copy["empty"])}</text>'
        )
    else:
        max_share = max((row["share"] for row in models), default=1.0) or 1.0
        series = palette["series"]
        for idx, row in enumerate(models):
            ry = 350 + idx * 46
            label = _clean_label(row["key"], 28)
            val_text = (
                f"${_fmt_money(row['value'])}"
                if has_pricing
                else _fmt_tokens(row["tokens"])
            )
            right_label = f"{val_text}  ·  {_fmt_pct(row['share'])}"
            parts.append(
                f'<text x="660" y="{ry}" class="t" font-size="14" font-weight="500" '
                f'fill="{palette["text_primary"]}">{_esc(label)}</text>'
            )
            parts.append(
                f'<text x="1120" y="{ry}" text-anchor="end" class="t num" font-size="13" '
                f'font-weight="500" fill="{palette["text_secondary"]}">{_esc(right_label)}</text>'
            )
            parts.append(
                f'<rect x="660" y="{ry + 10}" width="460" height="6" rx="3" '
                f'{track_fill_attr}/>'
            )
            bar_fill_w = max(6.0, 460.0 * (row["share"] / max_share))
            color = series[min(idx, len(series) - 1)]
            parts.append(
                f'<rect x="660" y="{ry + 10}" width="{bar_fill_w:.1f}" height="6" rx="3" '
                f'fill="{color}"/>'
            )

    # Footer bar
    footer_left = copy["footer_left"]
    if has_pricing:
        footer_left = f"{footer_left}  ·  {copy['footer_ref']}"
    parts.append(
        f'<text x="48" y="582" class="t" font-size="13" font-weight="400" '
        f'fill="{palette["text_tertiary"]}">{_esc(footer_left)}</text>'
    )
    parts.append(
        f'<text x="1152" y="582" text-anchor="end" class="t" font-size="13" '
        f'font-weight="500" fill="{palette["text_secondary"]}">{_esc(FOOTER_REPO)}</text>'
    )

    parts.append("</svg>")
    return "\n".join(parts) + "\n"


def build_card(
    records,
    *,
    since=None,
    until=None,
    theme="dark",
    lang="en",
    today=None,
    demo=False,
    skin="classic",
):
    """Build and render the anonymized SVG card from ``records``."""
    start, end = _resolve_range(since=since, until=until, today=today)
    summary = build_summary(records, start, end, demo=demo)
    return render_svg(summary, theme=theme, lang=lang, demo=demo, skin=skin)


def run(args, sources, lang):
    """CLI entry point for ``tokens card``."""
    copy = TEXT["zh" if lang == "zh" else "en"]
    theme = getattr(args, "theme", None) or "dark"
    skin = getattr(args, "skin", None) or "classic"
    use_demo = bool(getattr(args, "demo", False))
    today = datetime.now(config.TZ).date()

    if use_demo:
        demo_sources = list(dict.fromkeys(
            name for name in (getattr(args, "source", None) or []) if name != "auto"
        )) or list(demo.DEMO_SOURCES)
        include_extended = any(
            name in demo.EXTENDED_DEMO_SOURCES for name in demo_sources
        )
        bundle = demo.build_demo(
            today=today,
            sources=demo_sources,
            include_extended_sources=include_extended,
        )
        records = bundle["records"]
        since = args.since or bundle["since"]
        until = args.until or bundle["until"]
    else:
        if not sources:
            from . import cli
            cli._no_records_message(sources, lang=lang)
            return 1
        try:
            from . import cli
            with cli._ColdStartHint(lang, enabled=args.output != "-"):
                records = readers.read_all(sources=sources, use_cache=not args.no_cache)
        except readers.CollectionIncompleteError:
            print(copy["incomplete"], file=sys.stderr)
            return 1
        if not records:
            from . import cli
            cli._no_records_message(sources, lang=lang)
            return 1
        since, until = _resolve_range(since=args.since, until=args.until, today=today)

    svg = build_card(
        records,
        since=since,
        until=until,
        theme=theme,
        lang=lang,
        today=today,
        demo=use_demo,
        skin=skin,
    )

    if args.output == "-":
        sys.stdout.write(svg)
        return 0

    output_path = (
        os.path.expanduser(args.output)
        if args.output
        else os.path.join(config.OUT_DIR, DEFAULT_FILENAME)
    )
    try:
        parent = os.path.dirname(output_path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(output_path, "w", encoding="utf-8") as handle:
            handle.write(svg)
    except OSError as exc:
        print(copy["write_failed"].format(path=output_path, error=exc), file=sys.stderr)
        return 1

    print(copy["saved"].format(path=output_path))
    return 0
