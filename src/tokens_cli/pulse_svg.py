"""Privacy-first dark mint SVG renderer for Pulse rhythm cards."""

from __future__ import annotations

import math
from typing import Any

PALETTE = ("#131f24", "#0e443d", "#127362", "#1fb896", "#6ef3cf")
FONT = "ui-sans-serif, -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif"
COPY: dict[str, dict[str, Any]] = {
    "en": {
        "title": "Pulse — Observed Usage Rhythm",
        "desc": "7 by 24 relative intensity heatmap of observed usage by weekday and hour.",
        "sub": "Observed usage rhythm",
        "demo": "DEMO · SYNTHETIC",
        "window": "WINDOW", "active": "ACTIVE DAYS", "peak": "PEAK HOUR", "unit": "d",
        "empty": "No observed usage recorded in this window",
        "footer": "Relative intensity only · Token and call totals hidden",
        "less": "Less", "more": "More",
        "days": ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"),
    },
    "zh": {
        "title": "Pulse — 活跃节律热力图",
        "desc": "隐私优先的 7×24 星期与时段相对热度分布图。",
        "sub": "使用节律分布",
        "demo": "演示 · 合成数据",
        "window": "统计周期", "active": "活跃天数", "peak": "高峰时段", "unit": "天",
        "empty": "当前周期内暂无使用记录",
        "footer": "仅展示相对热度 · 隐藏用量和调用总数",
        "less": "低", "more": "高",
        "days": ("周一", "周二", "周三", "周四", "周五", "周六", "周日"),
    },
}


def _pos_int(val: Any, default: int, lo: int = 0) -> int:
    """Return val if it is a non-bool int >= lo, otherwise default."""
    return val if isinstance(val, int) and not isinstance(val, bool) and val >= lo else default


def _grid_matrix(report: Any) -> list[list[int]]:
    """Extract a sanitized 7x24 token matrix from report['grid']."""
    matrix = [[0] * 24 for _ in range(7)]
    raw = report.get("grid") if isinstance(report, dict) else None
    if isinstance(raw, list):
        for d, row in enumerate(raw[:7]):
            if isinstance(row, list):
                for h, cell in enumerate(row[:24]):
                    matrix[d][h] = _pos_int(cell.get("tokens") if isinstance(cell, dict) else 0, 0)
    return matrix


def render_svg(report: dict[str, Any], lang: str = "en") -> str:
    """Render a 1040x490 dark-mint privacy-safe Pulse rhythm SVG card."""
    is_zh = isinstance(lang, str) and lang.lower().startswith("zh")
    c = COPY["zh" if is_zh else "en"]
    ok = isinstance(report, dict)
    days = _pos_int(report.get("days") if ok else None, 28, 1)
    active = min(days, _pos_int(report.get("active_days") if ok else None, 0))
    demo = bool(report.get("demo", False)) if ok else False
    matrix = _grid_matrix(report)
    peak_cell = max(max(row) for row in matrix)
    hour_totals = [sum(matrix[d][h] for d in range(7)) for h in range(24)]
    peak_h_val = max(hour_totals)
    if peak_h_val > 0:
        ph = hour_totals.index(peak_h_val)
        peak_text = f"{ph:02d}:00–{(ph + 1) % 24:02d}:00"
    else:
        peak_text = "—"

    x0, y0, cw, ch, sx, sy = 104, 142, 33, 33, 37, 39
    u = c["unit"]
    cards = (
        (560, 108, c["window"], f"{days}{u}"),
        (680, 140, c["active"], f"{active} / {days}{u}"),
        (832, 156, c["peak"], peak_text),
    )
    parts = [
        '<svg xmlns="http://www.w3.org/2000/svg" width="1040" height="490" viewBox="0 0 1040 490" role="img" aria-labelledby="pulse-title pulse-desc">',
        f'<title id="pulse-title">{c["title"]}</title>',
        f'<desc id="pulse-desc">{c["desc"]}</desc>',
        '<defs><linearGradient id="bg" x1="0" y1="0" x2="1" y2="1"><stop offset="0%" stop-color="#0b1216"/><stop offset="100%" stop-color="#0f1b20"/></linearGradient></defs>',
        '<rect x="0.5" y="0.5" width="1039" height="489" rx="16" fill="url(#bg)" stroke="#1d3239"/>',
        '<g fill="none" stroke-linecap="round" stroke-linejoin="round"><rect x="44" y="34" width="32" height="32" rx="8" fill="#10252a" stroke="#1e4449"/><path d="M51 50h4l3-7 4 14 3-7h4" stroke="#5eead4" stroke-width="2.2"/></g>',
        f'<g font-family="{FONT}">',
        '<text x="88" y="49" fill="#e6f4f1" font-size="20" font-weight="700">tokens / Pulse</text>',
        f'<text x="88" y="67" fill="#7fa19c" font-size="12">{c["sub"]}</text>',
    ]
    if demo:
        parts.append(
            '<rect x="250" y="31" width="140" height="22" rx="11" fill="#2a2112" stroke="#d97706"/>'
            f'<text x="320" y="46" text-anchor="middle" fill="#fbbf24" font-size="10.5" font-weight="700">{c["demo"]}</text>'
        )
    for cx, w_box, label, val in cards:
        parts.append(
            f'<rect x="{cx}" y="32" width="{w_box}" height="46" rx="10" fill="#101d22" stroke="#1b3138"/>'
            f'<text x="{cx + 12}" y="48" fill="#7fa19c" font-size="10" font-weight="600">{label}</text>'
            f'<text x="{cx + 12}" y="68" fill="#e6f4f1" font-size="15" font-weight="700">{val}</text>'
        )
    parts.append('<line x1="44" y1="98" x2="988" y2="98" stroke="#192c33"/>')
    for h in range(0, 24, 3):
        parts.append(f'<text x="{x0 + h * sx + cw / 2:.1f}" y="128" text-anchor="middle" fill="#6f908b" font-size="11">{h:02d}</text>')
    for d, day_name in enumerate(c["days"]):
        ry = y0 + d * sy
        parts.append(f'<text x="90" y="{ry + 21}" text-anchor="end" fill="#89aba6" font-size="12">{day_name}</text>')
        for h in range(24):
            val = matrix[d][h]
            lvl = 0 if val <= 0 or peak_cell <= 0 else min(4, max(1, math.ceil((val / peak_cell) ** 0.5 * 4)))
            ring = ' stroke="#99f6e4" stroke-opacity="0.45"' if lvl == 4 else ""
            parts.append(f'<rect x="{x0 + h * sx}" y="{ry}" width="{cw}" height="{ch}" rx="6" fill="{PALETTE[lvl]}"{ring}/>')
    if peak_cell == 0:
        parts.append(
            '<rect x="330" y="246" width="380" height="56" rx="12" fill="#0b1418" fill-opacity="0.92" stroke="#223c44"/>'
            f'<text x="520" y="279" text-anchor="middle" fill="#a7c4bf" font-size="14" font-weight="600">{c["empty"]}</text>'
        )
    parts.append(f'<text x="44" y="458" fill="#688883" font-size="11.5">{c["footer"]}</text>')
    parts.append(f'<text x="828" y="458" text-anchor="end" fill="#688883" font-size="11">{c["less"]}</text>')
    for i, color in enumerate(PALETTE):
        parts.append(f'<rect x="{838 + i * 20}" y="446" width="14" height="14" rx="3" fill="{color}"/>')
    parts.append(f'<text x="942" y="458" fill="#688883" font-size="11">{c["more"]}</text></g></svg>')
    return "\n".join(parts)
