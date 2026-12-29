"""Terminal live watcher for loopback ``/api/line`` snapshots.

Reads snapshots solely via ``.line.fetch_line`` (127.0.0.1) without scanning
local log files or touching quota networks. Supports offline synthetic demo
mode, bilingual output (English and Chinese), TTY alternate-screen rendering,
and single-frame plain output when not attached to a TTY.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
import errno
import json
import math
import os
import re
import stat
import sys
import time
import unicodedata


def __getattr__(name: str):
    if name == "fetch_line":
        from .line import fetch_line as _fetch_line
        globals()["fetch_line"] = _fetch_line
        return _fetch_line
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


DEFAULT_PORT = 8765
DEFAULT_INTERVAL = 3.0
DEFAULT_WIDTH = 80
COMPACT_WIDTH = 56
MIN_WIDTH = 20
MAX_RATE_WINDOW_SECONDS = 86400.0
MIN_BURN_ELAPSED_HOURS = 0.25
DEFAULT_WARN_PERCENT = 80.0
MAX_ALERT_USD = Decimal("1000000000")
MAX_ALERT_TOKENS = 1_000_000_000_000
BUDGET_BAR_WIDTH = 10
COMPACT_BAR_WIDTH = 8
SPARKLINE_UNICODE = "\u2581\u2582\u2583\u2584\u2585\u2586\u2587\u2588"
SPARKLINE_ASCII = "_.,-:=+*#"
MAX_HOURLY_BUCKETS = 24
MAX_DAILY_BUCKETS = 14
ANOMALY_MIN_HISTORY_BUCKETS = 3
ANOMALY_SPIKE_MULTIPLIER = 2.5
ANOMALY_MIN_TOKENS = 50_000
RUNWAY_CRITICAL_HOURS = 1.0
RUNWAY_TIGHT_HOURS = 3.0
RUNWAY_MAX_DISPLAY_HOURS = 100
BURN_TREND_DEADZONE_PCT = 5.0
EXPORT_MARKDOWN_SUFFIXES = (".md", ".markdown")
MIN_MAX_TICKS = 1
MAX_MAX_TICKS = 100_000
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}\Z")
_MAX_TICKS_RE = re.compile(r"^[0-9]{1,9}\Z")
_DEMO_HOURLY_WEIGHTS = (
    0, 0, 0, 0, 0, 1, 3, 7, 11, 16, 12,
    0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0,
)
DASH = "-"

_ALT_SCREEN_ENTER = "\x1b[?1049h\x1b[?25l"
_ALT_SCREEN_EXIT = "\x1b[?25h\x1b[?1049l"
_SCREEN_HOME_CLEAR = "\x1b[H\x1b[2J"

# Strict ASCII positive decimal (rejects signs, fullwidth digits, underscores,
# scientific notation, whitespace, NaN/Inf, currency symbols, trailing/bare dots).
_ASCII_DECIMAL_RE = re.compile(r"^(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)\Z")

# Strict ASCII positive integer or decimal shorthand with k/m/b suffix.
_ASCII_TOKEN_INT_RE = re.compile(r"^([0-9]+)\Z")
_ASCII_TOKEN_SCALED_RE = re.compile(
    r"^((?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+))([kKmMbB])\Z"
)
_TOKEN_SUFFIX_EXP = {"k": 3, "m": 6, "b": 9}

# Strip ANSI CSI, OSC, DCS/SOS/PM/APC, 2-byte ESC sequences, and 8-bit CSI.
_ANSI_ESCAPE_RE = re.compile(
    r"\x1b(?:"
    r"\[[0-?]*[ -/]*[@-~]"
    r"|\][^\x07\x1b]*(?:\x07|\x1b\\)?"
    r"|[PX^_][^\x1b]*(?:\x1b\\)?"
    r"|[@-Z\\-_]"
    r")"
    r"|\x9b[0-?]*[ -/]*[@-~]"
)

_BIDI_CONTROLS = frozenset(
    "\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069"
)

_STRINGS = {
    "en": {
        "title": "tokens watch",
        "demo_banner": "[DEMO - SYNTHETIC DATA]",
        "reported_at": "Reported at",
        "today_tokens": "Today tokens",
        "token_rate": "Token rate",
        "est_cost": "Est. cost",
        "cost_rate": "Cost rate",
        "unpriced_share": "Unpriced share",
        "top_tool": "Top tool",
        "budget": "Budget",
        "burn": "Burn",
        "est_eod": "Est EOD",
        "spike_badge": "SPIKE {multiplier}x",
        "anomaly_label": "Anomaly",
        "velocity": "Velocity",
        "efficiency": "Efficiency",
        "cache_label": "cache",
        "per_1m": "/1M",
        "activity": "Activity",
        "peak": "Peak",
        "month": "Month",
        "day": "Day",
        "warn": "[WARN]",
        "status_ok": "[OK]",
        "status_warn": "[WARN]",
        "status_over": "[OVER]",
        "alert_banner": "ALERT: spend {spent} reached limit {limit}",
        "alert_tokens_banner": "ALERT: tokens {used} reached limit {limit}",
        "alert_both_banner": "ALERT: spend {spent} >= {usd_limit} | tokens {used} >= {tok_limit}",
        "err_alert_usd": "error: --alert-usd must be a positive finite USD amount",
        "err_alert_tokens": "error: --alert-tokens must be a positive integer or shorthand (e.g. 500k, 1.5M)",
        "err_export_path": "error: --export-snapshot requires a safe regular file path",
        "err_export_write": "error: --export-snapshot failed to write snapshot file",
        "err_max_ticks": "error: --max-ticks requires a single integer between 1 and 100000",
        "err_max_ticks_once": "error: --max-ticks cannot be combined with --once",
        "err_oneline_conflict": "error: --oneline cannot be combined with --json or --compact",
        "err_compact_conflict": "error: --compact cannot be combined with --json or --oneline",
        "err_markdown_requires_summary": "error: --markdown requires --summary",
        "err_markdown_json_conflict": "error: --markdown cannot be combined with --json",
        "err_invalid_source": "error: invalid value for --source: {value}",
        "err_source_requires_demo": "error: --source requires --demo in watch mode",
        "oneline_prefix": "tokens:",
        "oneline_unavailable": "tokens: data unavailable",
        "oneline_tokens": "{count} tok",
        "oneline_rate": "{rate} tok/h",
        "oneline_cap": "{pct}% cap",
        "oneline_alert": "ALERT",
        "status": "Status",
        "hint": "Hint",
        "unavailable": "Data unavailable",
        "serve_hint": "Start 'tokens serve' first to provide /api/line snapshots.",
        "quit_hint": "Press q or Ctrl+C to quit",
    },
    "zh": {
        "title": "tokens watch",
        "demo_banner": "[演示 - 合成数据]",
        "reported_at": "上报时间",
        "today_tokens": "今日用量",
        "token_rate": "消耗速率",
        "est_cost": "估算费用",
        "cost_rate": "费用速率",
        "unpriced_share": "待定价份额",
        "top_tool": "首要工具",
        "budget": "预算",
        "burn": "燃烧率",
        "est_eod": "预计当日",
        "spike_badge": "突增 {multiplier}x",
        "anomaly_label": "异常",
        "velocity": "吞吐速率",
        "efficiency": "效率",
        "cache_label": "缓存",
        "per_1m": "/百万",
        "activity": "活跃走势",
        "peak": "峰值",
        "month": "月度",
        "day": "当日",
        "warn": "[预警]",
        "status_ok": "[OK]",
        "status_warn": "[WARN]",
        "status_over": "[OVER]",
        "alert_banner": "告警：花费 {spent} 已达到上限 {limit}",
        "alert_tokens_banner": "告警：用量 {used} 已达到上限 {limit}",
        "alert_both_banner": "告警：花费 {spent} >= {usd_limit} | 用量 {used} >= {tok_limit}",
        "err_alert_usd": "错误：--alert-usd 必须是有限正数美元金额",
        "err_alert_tokens": "错误：--alert-tokens 必须是正整数或简写（如 500k、1.5M）",
        "err_export_path": "错误：--export-snapshot 需要安全的普通文件路径",
        "err_export_write": "错误：--export-snapshot 写入快照文件失败",
        "err_max_ticks": "错误：--max-ticks 需要且仅需一个 1 到 100000 之间的整数",
        "err_max_ticks_once": "错误：--max-ticks 不能与 --once 同时使用",
        "err_oneline_conflict": "错误：--oneline 不能与 --json 或 --compact 同时使用",
        "err_compact_conflict": "错误：--compact 不能与 --json 或 --oneline 同时使用",
        "err_markdown_requires_summary": "错误：--markdown 必须与 --summary 同时使用",
        "err_markdown_json_conflict": "错误：--markdown 不能与 --json 同时使用",
        "err_invalid_source": "错误：--source 的值无效：{value}",
        "err_source_requires_demo": "错误：watch 模式下 --source 目前需与 --demo 联用",
        "oneline_prefix": "用量:",
        "oneline_unavailable": "用量: 数据不可用",
        "oneline_tokens": "{count} tok",
        "oneline_rate": "{rate} tok/时",
        "oneline_cap": "预算 {pct}%",
        "oneline_alert": "告警",
        "status": "状态",
        "hint": "提示",
        "unavailable": "数据不可用",
        "serve_hint": "请先启动 tokens serve 以提供 /api/line 快照。",
        "quit_hint": "按 q 或 Ctrl+C 退出",
    },
}

_COMPACT_OVERRIDES = {
    "en": {
        "demo_banner": "[DEMO]",
        "reported_at": "At",
        "today_tokens": "Tokens",
        "token_rate": "Tok/m",
        "est_cost": "Cost",
        "cost_rate": "$/h",
        "unpriced_share": "Unpr.",
        "top_tool": "Tool",
        "budget": "Budget",
        "burn": "Burn",
        "est_eod": "EOD",
        "velocity": "Vel",
        "efficiency": "Eff",
        "activity": "Act",
        "peak": "Pk",
        "month": "M",
        "day": "D",
        "alert_banner": "ALERT {spent}>={limit}",
        "alert_tokens_banner": "ALERT {used}>={limit}",
        "alert_both_banner": "ALERT {spent}>={usd_limit} | {used}>={tok_limit}",
        "status": "Stat",
        "hint": "Hint",
        "serve_hint": "Run 'tokens serve' first.",
        "quit_hint": "q/Ctrl+C quit",
    },
    "zh": {
        "demo_banner": "[演示]",
        "reported_at": "时间",
        "today_tokens": "用量",
        "token_rate": "速率",
        "est_cost": "费用",
        "cost_rate": "时费",
        "unpriced_share": "待价",
        "top_tool": "工具",
        "budget": "预算",
        "burn": "燃烧",
        "est_eod": "预估",
        "velocity": "吞吐",
        "efficiency": "效率",
        "activity": "活跃",
        "peak": "峰",
        "month": "月",
        "day": "日",
        "alert_banner": "告警 {spent}>={limit}",
        "alert_tokens_banner": "告警 {used}>={limit}",
        "alert_both_banner": "告警 {spent}>={usd_limit} | {used}>={tok_limit}",
        "status": "状态",
        "hint": "提示",
        "serve_hint": "请先启动 tokens serve。",
        "quit_hint": "q/Ctrl+C 退出",
    },
}


def _sanitize_text(value) -> str:
    """Remove terminal escape sequences and control characters from text."""
    if value is None:
        return ""
    text = str(value)
    text = _ANSI_ESCAPE_RE.sub("", text)
    cleaned = []
    for ch in text:
        code = ord(ch)
        if ch in ("\t", "\r", "\n"):
            cleaned.append(" ")
        elif code < 0x20 or (0x7F <= code <= 0x9F) or ch in _BIDI_CONTROLS:
            continue
        else:
            cleaned.append(ch)
    return " ".join("".join(cleaned).split())


def _char_width(ch: str) -> int:
    """Return approximate terminal display width for a single character."""
    if unicodedata.combining(ch):
        return 0
    if unicodedata.east_asian_width(ch) in ("W", "F"):
        return 2
    return 1


def _display_width(text: str) -> int:
    """Return approximate terminal display width for a string."""
    return sum(_char_width(ch) for ch in text)


def _pad_right(text: str, target_width: int) -> str:
    """Pad text on the right with ASCII spaces to reach target display width."""
    pad = target_width - _display_width(text)
    if pad <= 0:
        return text
    return text + (" " * pad)


def _truncate_line(text: str, max_width: int) -> str:
    """Truncate text to fit within max_width terminal display columns."""
    if _display_width(text) <= max_width:
        return text
    if max_width <= 3:
        out = []
        used = 0
        for ch in text:
            w = _char_width(ch)
            if used + w > max_width:
                break
            out.append(ch)
            used += w
        return "".join(out)
    limit = max_width - 3
    out = []
    used = 0
    for ch in text:
        w = _char_width(ch)
        if used + w > limit:
            break
        out.append(ch)
        used += w
    return "".join(out) + "..."


def _finite_number(value):
    """Return float if value is a finite non-bool int/float, else None."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        val = float(value)
    except OverflowError:
        return None
    return val if math.isfinite(val) else None


def _non_negative_number(value):
    """Return float if value is a finite non-negative number, else None."""
    val = _finite_number(value)
    if val is None or val < 0.0:
        return None
    return val


def _positive_number(value):
    """Return float if value is a finite strictly positive number, else None."""
    val = _finite_number(value)
    if val is None or val <= 0.0:
        return None
    return val


def _safe_round(value, ndigits: int):
    """Round a finite float or return None if value is missing/non-finite."""
    val = _finite_number(value)
    if val is None:
        return None
    return round(val, ndigits)


def _decimal_to_float(value):
    """Convert a finite Decimal to float, or return None."""
    if not isinstance(value, Decimal) or not value.is_finite():
        return None
    try:
        out = float(value)
    except OverflowError:
        return None
    return out if math.isfinite(out) else None


def _strings_for(lang: str, *, compact: bool = False) -> dict:
    """Return localized display strings, optionally tightened for compact mode."""
    lang_key = lang if lang in _STRINGS else "en"
    strings = dict(_STRINGS[lang_key])
    if compact:
        strings.update(_COMPACT_OVERRIDES[lang_key])
    return strings


def parse_alert_usd(value) -> Decimal:
    """Validate a strict positive finite ASCII decimal USD alert threshold.

    Raises ValueError on any invalid, zero, negative, non-ASCII, or non-finite input.
    """
    if not isinstance(value, str) or not _ASCII_DECIMAL_RE.match(value):
        raise ValueError("invalid_alert_usd")
    try:
        amount = Decimal(value)
    except InvalidOperation as exc:
        raise ValueError("invalid_alert_usd") from exc
    if not amount.is_finite() or amount <= 0 or amount > MAX_ALERT_USD:
        raise ValueError("invalid_alert_usd")
    return amount


def parse_alert_tokens(value) -> int:
    """Validate a strict positive ASCII integer or k/m/b shorthand token threshold.

    Accepts exact ASCII digits (e.g. ``500000``) or an ASCII decimal with a
    case-insensitive ``k``/``m``/``b`` suffix (e.g. ``500k``, ``1.5M``) whose
    scaled value is a positive integer within ``[1, MAX_ALERT_TOKENS]``.
    Raises ValueError on invalid, zero, negative, non-ASCII, fractional,
    non-finite, or overflowing input.
    """
    if not isinstance(value, str) or not value or len(value) > 64:
        raise ValueError("invalid_alert_tokens")
    max_digits = len(str(MAX_ALERT_TOKENS))
    int_match = _ASCII_TOKEN_INT_RE.match(value)
    if int_match:
        digits = int_match.group(1).lstrip("0")
        if not digits or len(digits) > max_digits:
            raise ValueError("invalid_alert_tokens")
        amount = int(digits)
        if amount <= 0 or amount > MAX_ALERT_TOKENS:
            raise ValueError("invalid_alert_tokens")
        return amount

    scaled_match = _ASCII_TOKEN_SCALED_RE.match(value)
    if not scaled_match:
        raise ValueError("invalid_alert_tokens")
    num_text, suffix = scaled_match.group(1), scaled_match.group(2).lower()
    exp = _TOKEN_SUFFIX_EXP[suffix]
    int_part, _, frac_part = num_text.partition(".")
    int_clean = int_part.lstrip("0")
    frac_clean = frac_part.rstrip("0")
    if len(int_clean) > max_digits or len(frac_clean) > exp:
        raise ValueError("invalid_alert_tokens")
    whole = int(int_clean) * (10 ** exp) if int_clean else 0
    frac = int(frac_clean) * (10 ** (exp - len(frac_clean))) if frac_clean else 0
    amount = whole + frac
    if amount <= 0 or amount > MAX_ALERT_TOKENS:
        raise ValueError("invalid_alert_tokens")
    return amount


def _valid_warn_percent(value):
    """Return float warn threshold in [1, 100], else None."""
    val = _finite_number(value)
    if val is None or not (1.0 <= val <= 100.0):
        return None
    return val


def _load_readonly_budget_config():
    """Read-only load of local budget config via ``budget_cli.load_budget()``.

    Returns a sanitized dict containing only numeric limits/threshold (never
    paths or timestamps), or ``None`` if missing, corrupt, or unreadable.
    """
    try:
        from . import budget_cli

        raw = budget_cli.load_budget()
    except Exception:
        return None
    if not isinstance(raw, dict):
        return None
    monthly_usd = _positive_number(raw.get("monthly_usd"))
    daily_usd = _positive_number(raw.get("daily_usd"))
    if monthly_usd is None and daily_usd is None:
        return None
    warn_percent = _valid_warn_percent(raw.get("warn_percent"))
    if warn_percent is None:
        warn_percent = DEFAULT_WARN_PERCENT
    return {
        "monthly_usd": monthly_usd,
        "daily_usd": daily_usd,
        "warn_percent": warn_percent,
    }


def _resolve_budget(snapshot, budget_cfg=None, *, no_budget: bool = False):
    """Merge snapshot spend with budget limits into a clean, path-free dict."""
    if no_budget or not _has_snapshot(snapshot):
        return None
    snap_budget = snapshot.get("budget")
    if not isinstance(snap_budget, dict):
        snap_budget = {}
    cfg = budget_cfg if isinstance(budget_cfg, dict) else {}

    monthly_usd = _positive_number(snap_budget.get("monthly_usd"))
    if monthly_usd is None:
        monthly_usd = _positive_number(cfg.get("monthly_usd"))
    daily_usd = _positive_number(snap_budget.get("daily_usd"))
    if daily_usd is None:
        daily_usd = _positive_number(cfg.get("daily_usd"))
    if monthly_usd is None and daily_usd is None:
        return None

    warn_percent = _valid_warn_percent(snap_budget.get("warn_percent"))
    if warn_percent is None:
        warn_percent = _valid_warn_percent(cfg.get("warn_percent"))
    if warn_percent is None:
        warn_percent = DEFAULT_WARN_PERCENT

    month_spent_usd = _non_negative_number(snap_budget.get("month_spent_usd"))
    if month_spent_usd is None:
        month_spent_usd = _non_negative_number(snapshot.get("month_cost_usd"))
    today_spent_usd = _non_negative_number(snap_budget.get("today_spent_usd"))
    if today_spent_usd is None:
        today_spent_usd = _non_negative_number(snapshot.get("cost_usd"))

    month_percent = None
    if monthly_usd is not None and month_spent_usd is not None:
        month_percent = _safe_round(month_spent_usd / monthly_usd * 100.0, 1)
    elif monthly_usd is not None:
        month_percent = _safe_round(_non_negative_number(snap_budget.get("month_percent")), 1)

    daily_percent = None
    if daily_usd is not None and today_spent_usd is not None:
        daily_percent = _safe_round(today_spent_usd / daily_usd * 100.0, 1)
    elif daily_usd is not None:
        daily_percent = _safe_round(_non_negative_number(snap_budget.get("daily_percent")), 1)

    monthly_over = (
        monthly_usd is not None
        and month_spent_usd is not None
        and Decimal(str(month_spent_usd)) >= Decimal(str(monthly_usd))
    )
    daily_over = (
        daily_usd is not None
        and today_spent_usd is not None
        and Decimal(str(today_spent_usd)) >= Decimal(str(daily_usd))
    )
    monthly_warn = (
        not monthly_over
        and month_percent is not None
        and month_percent >= warn_percent
    )
    daily_warn = (
        not daily_over
        and daily_percent is not None
        and daily_percent >= warn_percent
    )
    snap_warn = bool(snap_budget.get("warn"))

    if monthly_over or daily_over:
        status = "over"
    elif monthly_warn or daily_warn or snap_warn:
        status = "warn"
    else:
        status = "ok"

    return {
        "monthly_usd": monthly_usd,
        "month_spent_usd": month_spent_usd,
        "month_percent": month_percent,
        "daily_usd": daily_usd,
        "today_spent_usd": today_spent_usd,
        "daily_percent": daily_percent,
        "warn_percent": warn_percent,
        "warn": status in ("warn", "over"),
        "status": status,
    }


def _to_local_dt(dt: datetime, tz_name):
    """Convert an aware datetime into ``tz_name`` when available."""
    if dt.tzinfo is None or not isinstance(tz_name, str) or not tz_name.strip():
        return dt
    clean_tz = tz_name.strip()
    if clean_tz.upper() == "UTC":
        return dt.astimezone(timezone.utc)
    try:
        from zoneinfo import ZoneInfo

        return dt.astimezone(ZoneInfo(clean_tz))
    except Exception:
        return dt


def _elapsed_day_hours(snapshot):
    """Return elapsed day hours clamped to [MIN_BURN_ELAPSED_HOURS, 24.0], else None."""
    if not _has_snapshot(snapshot):
        return None
    parsed = _parse_timestamp(snapshot.get("generated_at"))
    if parsed is None:
        return None
    if parsed[0] == "epoch":
        try:
            dt = datetime.fromtimestamp(parsed[1], tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    else:
        dt = parsed[1]

    local_dt = _to_local_dt(dt, snapshot.get("timezone"))
    snap_day = snapshot.get("day")
    if isinstance(snap_day, str) and snap_day.strip():
        if local_dt.strftime("%Y-%m-%d") != snap_day.strip():
            return None

    elapsed_seconds = (
        local_dt.hour * 3600.0
        + local_dt.minute * 60.0
        + local_dt.second
        + local_dt.microsecond / 1_000_000.0
    )
    elapsed_hours = elapsed_seconds / 3600.0
    return max(MIN_BURN_ELAPSED_HOURS, min(24.0, elapsed_hours))


def _compute_burn_rate(snapshot):
    """Compute today's (usd_per_hour, est_eod_usd) using elapsed day hours.

    Clamps elapsed time to at least ``MIN_BURN_ELAPSED_HOURS`` (0.25h) to avoid
    division by zero or extreme spikes right after midnight.
    """
    if not _has_snapshot(snapshot):
        return None, None
    cost_usd = _non_negative_number(snapshot.get("cost_usd"))
    if cost_usd is None:
        return None, None
    effective_hours = _elapsed_day_hours(snapshot)
    if effective_hours is None:
        return None, None
    burn_rate = cost_usd / effective_hours
    est_eod = burn_rate * 24.0
    if not (math.isfinite(burn_rate) and math.isfinite(est_eod)):
        return None, None
    return round(burn_rate, 6), round(est_eod, 6)


def _compute_tokens_per_hour(snapshot):
    """Compute today's throughput (tokens_per_hour) with 0.25h midnight clamp."""
    if not _has_snapshot(snapshot):
        return None
    tokens = _non_negative_number(snapshot.get("tokens"))
    if tokens is None:
        return None
    effective_hours = _elapsed_day_hours(snapshot)
    if effective_hours is None:
        return None
    rate = tokens / effective_hours
    if not math.isfinite(rate):
        return None
    return round(rate, 2)


def _bucket_item_number(item):
    """Extract a finite non-negative non-bool float from a raw bucket or dict."""
    if isinstance(item, dict):
        for key in ("tokens", "value", "total", "count"):
            if key in item:
                return _non_negative_number(item.get(key))
        return None
    return _non_negative_number(item)


def _extract_hourly_series_raw(snapshot):
    """Return the first present hourly series list/tuple from snapshot, else None."""
    if not _has_snapshot(snapshot):
        return None
    for key in ("hourly_tokens", "hourly", "activity_hourly"):
        series = snapshot.get(key)
        if isinstance(series, (list, tuple)) and series:
            return series
    return None


def _median(values):
    """Return the exact median of a non-empty sequence (int/float/Decimal compatible)."""
    ordered = sorted(values)
    n = len(ordered)
    if n == 0:
        raise ValueError("no median for empty data")
    mid = n // 2
    if n % 2 == 1:
        return ordered[mid]
    return (ordered[mid - 1] + ordered[mid]) / 2


def compute_burn_anomaly(
    hourly_tokens,
    rate_tokens_per_hr=None,
    burn_usd_per_hr=None,
) -> dict:
    """Detect burn spikes against the median of >= 3 non-zero historical buckets.

    Evaluates up to the latest 24 hourly buckets excluding the current active
    bucket. Flags a spike when ``max(current_bucket, rate_tokens_per_hr)`` is at
    least ``2.5x`` the median baseline and at least ``50_000`` tokens.
    Safely stays quiet for bool/NaN/Inf/negative values and cold starts.
    """
    quiet = {
        "is_spike": False,
        "multiplier": None,
        "baseline_tokens": None,
        "current_tokens": None,
    }
    if not isinstance(hourly_tokens, (list, tuple)) or not hourly_tokens:
        return quiet

    sliced = (
        hourly_tokens[-MAX_HOURLY_BUCKETS:]
        if len(hourly_tokens) > MAX_HOURLY_BUCKETS
        else hourly_tokens
    )
    vals = [_bucket_item_number(item) for item in sliced]
    last_nz = None
    for idx, val in enumerate(vals):
        if val is not None and val > 0.0:
            last_nz = idx
    if last_nz is None:
        return quiet

    # Exclude the current active bucket; for full-day arrays with trailing zero
    # future hours, treat the last non-zero bucket as active. If doing so leaves
    # fewer than 3 historical non-zero buckets while a trailing zero exists, fall
    # back to treating the trailing bucket as the newly started current hour.
    history_vals = [
        v for v in vals[:last_nz] if v is not None and v > 0.0
    ]
    current_bucket = vals[last_nz]
    if (
        len(history_vals) < ANOMALY_MIN_HISTORY_BUCKETS
        and last_nz < len(vals) - 1
    ):
        alt_history = [
            v for v in vals[:-1] if v is not None and v > 0.0
        ]
        if len(alt_history) >= ANOMALY_MIN_HISTORY_BUCKETS:
            history_vals = alt_history
            current_bucket = vals[-1] if vals[-1] is not None else 0.0

    if len(history_vals) < ANOMALY_MIN_HISTORY_BUCKETS:
        return quiet

    try:
        baseline = float(_median(history_vals))
    except (OverflowError, TypeError, ValueError):
        return quiet
    if not math.isfinite(baseline) or baseline <= 0.0:
        return quiet

    # Guard optional rate and USD burn inputs strictly (ignore invalid values).
    rate_val = _non_negative_number(rate_tokens_per_hr)
    _ = _non_negative_number(burn_usd_per_hr)

    current = current_bucket if current_bucket is not None else 0.0
    if rate_val is not None and rate_val > current:
        current = rate_val
    if not math.isfinite(current) or current < 0.0:
        return quiet

    try:
        multiplier = current / baseline
    except (OverflowError, ZeroDivisionError):
        return quiet
    if not math.isfinite(multiplier) or multiplier < 0.0:
        return quiet

    is_spike = (
        multiplier >= ANOMALY_SPIKE_MULTIPLIER
        and current >= ANOMALY_MIN_TOKENS
    )
    mult_rounded = round(multiplier, 2)
    if (
        not is_spike
        and multiplier < ANOMALY_SPIKE_MULTIPLIER
        and mult_rounded >= ANOMALY_SPIKE_MULTIPLIER
    ):
        mult_rounded = math.floor(multiplier * 100.0) / 100.0
    return {
        "is_spike": bool(is_spike),
        "multiplier": mult_rounded,
        "baseline_tokens": round(baseline, 2),
        "current_tokens": round(current, 2),
    }


def _format_spike_badge(anomaly, strings: dict) -> str:
    """Format restrained ``SPIKE 3.2x`` / ``突增 3.2x`` badge when spiking."""
    if not isinstance(anomaly, dict) or not anomaly.get("is_spike"):
        return ""
    mult = _positive_number(anomaly.get("multiplier"))
    if mult is None:
        return ""
    return strings["spike_badge"].format(multiplier=f"{mult:.1f}")


def _no_neg_zero(value):
    """Replace negative zero (-0.0) with positive zero (0.0)."""
    if not isinstance(value, bool) and value == 0.0:
        return 0.0
    return value


def _positive_limit_float(value):
    """Return finite positive float from Decimal/int/float (non-bool), else None."""
    if isinstance(value, Decimal):
        val = _decimal_to_float(value)
        return val if val is not None and val > 0.0 else None
    return _positive_number(value)


def compute_budget_runway(
    snapshot,
    *,
    budget_cfg=None,
    alert_usd=None,
):
    """Estimate remaining daily budget runway from current spend and burn rate.

    Prefers ``budget_cfg["daily_usd"]`` (basis ``"daily_budget"``), then falls
    back to a positive ``alert_usd`` (basis ``"alert_usd"``). Returns ``None``
    when no daily limit is configured or ``cost_usd`` is unavailable. Never
    mutates its inputs or emits ``NaN``/``Inf``/``-0.0``.
    """
    if not _has_snapshot(snapshot):
        return None
    cost_usd = _non_negative_number(snapshot.get("cost_usd"))
    if cost_usd is None:
        return None

    daily_limit = (
        _positive_number(budget_cfg.get("daily_usd"))
        if isinstance(budget_cfg, dict)
        else None
    )
    if daily_limit is not None:
        basis = "daily_budget"
        limit_usd = daily_limit
    else:
        alert_limit = _positive_limit_float(alert_usd)
        if alert_limit is None:
            return None
        basis = "alert_usd"
        limit_usd = alert_limit

    burn_rate, _est_eod = _compute_burn_rate(snapshot)
    try:
        raw_remaining = limit_usd - cost_usd
    except OverflowError:
        return None
    if not math.isfinite(raw_remaining):
        return None
    remaining_usd = _no_neg_zero(round(max(0.0, raw_remaining), 6))
    limit_out = _no_neg_zero(round(limit_usd, 6))
    cost_out = _no_neg_zero(round(cost_usd, 6))
    burn_out = _no_neg_zero(burn_rate) if burn_rate is not None else None

    if Decimal(str(cost_usd)) >= Decimal(str(limit_usd)):
        return {
            "basis": basis,
            "limit_usd": limit_out,
            "cost_usd": cost_out,
            "remaining_usd": 0.0,
            "burn_rate_usd_per_hour": burn_out,
            "runway_hours": 0.0,
            "runway_seconds": 0,
            "status": "exhausted",
        }

    if burn_rate is None or burn_rate <= 0.0:
        return {
            "basis": basis,
            "limit_usd": limit_out,
            "cost_usd": cost_out,
            "remaining_usd": remaining_usd,
            "burn_rate_usd_per_hour": burn_out,
            "runway_hours": None,
            "runway_seconds": None,
            "status": "idle",
        }

    try:
        ratio_hours = remaining_usd / burn_rate
    except (OverflowError, ZeroDivisionError):
        return {
            "basis": basis,
            "limit_usd": limit_out,
            "cost_usd": cost_out,
            "remaining_usd": remaining_usd,
            "burn_rate_usd_per_hour": burn_out,
            "runway_hours": None,
            "runway_seconds": None,
            "status": "healthy",
        }
    if not math.isfinite(ratio_hours) or ratio_hours < 0.0:
        return {
            "basis": basis,
            "limit_usd": limit_out,
            "cost_usd": cost_out,
            "remaining_usd": remaining_usd,
            "burn_rate_usd_per_hour": burn_out,
            "runway_hours": None,
            "runway_seconds": None,
            "status": "healthy",
        }

    runway_hours = _no_neg_zero(round(ratio_hours, 4))
    try:
        seconds_raw = runway_hours * 3600.0
    except OverflowError:
        seconds_raw = float("inf")
    if not math.isfinite(seconds_raw) or seconds_raw < 0.0:
        return {
            "basis": basis,
            "limit_usd": limit_out,
            "cost_usd": cost_out,
            "remaining_usd": remaining_usd,
            "burn_rate_usd_per_hour": burn_out,
            "runway_hours": None,
            "runway_seconds": None,
            "status": "healthy",
        }
    runway_seconds = int(round(seconds_raw))
    if runway_hours < RUNWAY_CRITICAL_HOURS:
        status = "critical"
    elif runway_hours < RUNWAY_TIGHT_HOURS:
        status = "tight"
    else:
        status = "healthy"
    return {
        "basis": basis,
        "limit_usd": limit_out,
        "cost_usd": cost_out,
        "remaining_usd": remaining_usd,
        "burn_rate_usd_per_hour": burn_out,
        "runway_hours": runway_hours,
        "runway_seconds": runway_seconds,
        "status": status,
    }


def format_budget_runway(runway, *, lang: str = "en", compact: bool = False) -> str:
    """Format a budget runway dict into a concise localized string.

    English output is strictly ASCII / cp1252-safe (uses ``~`` rather than
    non-ASCII symbols). Returns ``""`` for missing or malformed input.
    """
    if not isinstance(runway, dict):
        return ""
    is_zh = isinstance(lang, str) and lang.strip().lower().startswith("zh")
    status = runway.get("status")
    if status == "exhausted":
        return "\u5df2\u8d85\u989d" if is_zh else "over"
    if status == "idle":
        return "\u7a7a\u95f2" if is_zh else "idle"

    secs = _non_negative_number(runway.get("runway_seconds"))
    if secs is None:
        hours_val = _non_negative_number(runway.get("runway_hours"))
        if hours_val is None:
            return ""
        try:
            secs = hours_val * 3600.0
        except OverflowError:
            return ""
        if not math.isfinite(secs):
            return ""

    if secs < 60.0:
        if is_zh:
            return "<1\u5206" if compact else "<1\u5206\u4f59\u91cf"
        return "<1m" if compact else "<1m left"

    total_minutes = int(round(secs / 60.0))
    hours, mins = divmod(total_minutes, 60)
    if hours >= RUNWAY_MAX_DISPLAY_HOURS:
        if is_zh:
            return ">99\u5c0f\u65f6"
        return ">99h" if compact else ">99h left"

    if is_zh:
        if compact:
            if hours > 0 and mins > 0:
                return f"~{hours}\u65f6{mins}\u5206"
            if hours > 0:
                return f"~{hours}\u65f6"
            return f"~{mins}\u5206"
        if hours > 0 and mins > 0:
            return f"\u4f59\u91cf~{hours}\u5c0f\u65f6{mins}\u5206"
        if hours > 0:
            return f"\u4f59\u91cf~{hours}\u5c0f\u65f6"
        return f"\u4f59\u91cf~{mins}\u5206"

    if compact:
        if hours > 0 and mins > 0:
            return f"~{hours}h{mins}m"
        if hours > 0:
            return f"~{hours}h"
        return f"~{mins}m"
    if hours > 0 and mins > 0:
        return f"~{hours}h {mins}m left"
    if hours > 0:
        return f"~{hours}h left"
    return f"~{mins}m left"


def _build_burn_trend(cur_val: float, prev_val: float, source: str) -> dict:
    """Compute trend direction and rounded delta percentage between two rates."""
    if prev_val == 0.0:
        if cur_val > 0.0:
            return {"direction": "up", "delta_pct": None, "source": source}
        return {"direction": "flat", "delta_pct": 0.0, "source": source}
    try:
        raw_pct = ((cur_val - prev_val) / prev_val) * 100.0
    except (OverflowError, ZeroDivisionError):
        return {"direction": "flat", "delta_pct": 0.0, "source": source}
    if not math.isfinite(raw_pct):
        return {
            "direction": "up" if cur_val > prev_val else "down",
            "delta_pct": None,
            "source": source,
        }
    delta_pct = _no_neg_zero(round(raw_pct, 1))
    if abs(delta_pct) < BURN_TREND_DEADZONE_PCT:
        direction = "flat"
    elif delta_pct > 0.0:
        direction = "up"
    else:
        direction = "down"
    return {"direction": direction, "delta_pct": delta_pct, "source": source}


def compute_burn_trend(current, previous=None):
    """Compare current vs previous burn velocity or last two active hourly buckets.

    Returns ``{"direction": "up"|"down"|"flat", "delta_pct": float|None,
    "source": "poll"|"hourly"}`` or ``None`` when insufficient valid data
    exists. Applies a 5% deadzone for ``"flat"``, handles zero baselines
    without dividing by zero, never emits ``-0.0`` or non-finite values, and
    never mutates its inputs.
    """
    if not _has_snapshot(current):
        return None

    cur_rate, _ = _compute_burn_rate(current)
    prev_rate, _ = _compute_burn_rate(previous)
    if cur_rate is not None and prev_rate is not None:
        return _build_burn_trend(cur_rate, prev_rate, "poll")

    raw_series = _extract_hourly_series_raw(current)
    if not isinstance(raw_series, (list, tuple)) or not raw_series:
        return None
    sliced = (
        raw_series[-MAX_HOURLY_BUCKETS:]
        if len(raw_series) > MAX_HOURLY_BUCKETS
        else raw_series
    )
    vals = []
    for item in sliced:
        num = _bucket_item_number(item)
        if num is not None:
            vals.append(num)
    if len(vals) < 2:
        return None

    last_nz = None
    for idx, val in enumerate(vals):
        if val > 0.0:
            last_nz = idx
    if last_nz is None:
        return _build_burn_trend(0.0, 0.0, "hourly")
    if last_nz < 1:
        return None
    return _build_burn_trend(vals[last_nz], vals[last_nz - 1], "hourly")


def format_burn_trend_glyph(trend, *, unicode_ok: bool = False) -> str:
    """Return a 1-char direction glyph for a burn trend dict."""
    if not isinstance(trend, dict):
        return ""
    direction = trend.get("direction")
    if unicode_ok:
        return {"up": "\u2191", "down": "\u2193", "flat": "\u2192"}.get(direction, "")
    return {"up": "^", "down": "v", "flat": "="}.get(direction, "")


def _extract_non_negative_field(snapshot, keys):
    """Return ``(present, is_none, value)`` for the first present key in ``keys``."""
    for key in keys:
        if key in snapshot:
            raw = snapshot.get(key)
            if raw is None:
                return True, True, None
            return True, False, _non_negative_number(raw)
    return False, True, None


def _compute_cache_hit_rate(snapshot):
    """Compute today's cache hit rate in [0.0, 1.0], or None if unavailable/invalid.

    Uses an explicit ``cache_hit_rate`` field when present, rejecting bool,
    NaN, Inf, or out-of-range values. Otherwise derives
    ``cache_read / (input + cache_read + cache_write)`` from token breakdown
    fields when valid counts are available.
    """
    if not _has_snapshot(snapshot):
        return None
    if "cache_hit_rate" in snapshot and snapshot.get("cache_hit_rate") is not None:
        rate = _finite_number(snapshot.get("cache_hit_rate"))
        if rate is None or not (0.0 <= rate <= 1.0):
            return None
        return round(rate, 6)

    has_inp, _, inp = _extract_non_negative_field(snapshot, ("input_tokens", "input"))
    has_cr, _, cache_read = _extract_non_negative_field(
        snapshot, ("cache_read_tokens", "cache_read")
    )
    if not has_inp or not has_cr or inp is None or cache_read is None:
        return None
    has_cw, cw_is_none, cache_write = _extract_non_negative_field(
        snapshot, ("cache_write_tokens", "cache_write")
    )
    if has_cw and not cw_is_none and cache_write is None:
        return None
    if cache_write is None:
        cache_write = 0.0

    denom = inp + cache_read + cache_write
    if not math.isfinite(denom) or denom <= 0.0:
        return None
    rate = cache_read / denom
    if not math.isfinite(rate) or not (0.0 <= rate <= 1.0):
        return None
    return round(rate, 6)


def _compute_effective_usd_per_1m(snapshot):
    """Compute effective USD per 1M tokens when tokens > 0 and cost is priced.

    Returns ``None`` when snapshot is missing, ``tokens <= 0``, cost is missing,
    negative, or non-finite, or ``unpriced_share`` indicates incomplete/invalid
    pricing coverage.
    """
    if not _has_snapshot(snapshot):
        return None
    tokens = _positive_number(snapshot.get("tokens"))
    if tokens is None:
        return None
    cost_usd = _non_negative_number(snapshot.get("cost_usd"))
    if cost_usd is None:
        return None
    unpriced = _finite_number(snapshot.get("unpriced_share"))
    if unpriced is None or unpriced != 0.0:
        return None
    try:
        rate = (Decimal(str(cost_usd)) * Decimal(1_000_000)) / Decimal(str(tokens))
    except (InvalidOperation, ZeroDivisionError, OverflowError):
        return None
    val = _decimal_to_float(rate)
    if val is None or val < 0.0:
        return None
    return round(val, 4)


def _short_date_label(raw_label) -> str:
    """Shorten an ISO date string to MM-DD, or sanitize arbitrary text."""
    text = _sanitize_text(raw_label)
    if not text:
        return ""
    if _ISO_DATE_RE.match(text):
        return text[5:]
    return text


def _parse_bucket_value(value):
    """Convert a finite non-negative non-bool numeric value to int, else None."""
    num = _non_negative_number(value)
    if num is None:
        return None
    try:
        return int(round(num))
    except (OverflowError, ValueError):
        return None


def _extract_series_buckets(raw_series, unit: str, snapshot):
    """Normalize a raw hourly or daily series into an activity_sparkline dict."""
    if not isinstance(raw_series, (list, tuple)) or not raw_series:
        return None
    max_len = MAX_HOURLY_BUCKETS if unit == "hour" else MAX_DAILY_BUCKETS
    sliced = list(raw_series[-max_len:]) if len(raw_series) > max_len else list(raw_series)

    end_date = None
    if unit == "day":
        snap_day = snapshot.get("day")
        if isinstance(snap_day, str) and _ISO_DATE_RE.match(snap_day.strip()):
            try:
                end_date = datetime.strptime(snap_day.strip(), "%Y-%m-%d").date()
            except ValueError:
                end_date = None

    buckets = []
    labels = []
    valid_count = 0
    total = len(sliced)

    for idx, item in enumerate(sliced):
        val = None
        label = None
        if isinstance(item, dict):
            for key in ("tokens", "value", "total", "count"):
                if key in item:
                    cand = _parse_bucket_value(item.get(key))
                    if cand is not None:
                        val = cand
                        break
            for key in ("label", "day", "period", "date", "hour"):
                raw_lbl = item.get(key)
                if raw_lbl is None or isinstance(raw_lbl, bool):
                    continue
                if key == "hour" and isinstance(raw_lbl, int) and 0 <= raw_lbl <= 23:
                    label = f"{raw_lbl:02d}:00"
                    break
                short_lbl = _short_date_label(raw_lbl)
                if short_lbl:
                    label = short_lbl
                    break
        else:
            val = _parse_bucket_value(item)

        if label is None:
            if unit == "hour":
                label = f"{idx % 24:02d}:00"
            elif end_date is not None:
                label = (end_date - timedelta(days=total - 1 - idx)).strftime("%m-%d")

        if val is not None:
            valid_count += 1
            buckets.append(val)
        else:
            buckets.append(0)
        labels.append(label)

    if valid_count == 0 or not buckets:
        return None

    peak_value = max(buckets)
    if peak_value > 0:
        peak_idx = buckets.index(peak_value)
        raw_peak_label = labels[peak_idx]
        peak_label = _sanitize_text(raw_peak_label) or None
    else:
        peak_label = None

    return {
        "buckets": buckets,
        "unit": unit,
        "peak_label": peak_label,
        "peak_value": peak_value,
    }


def _extract_activity_sparkline(snapshot, *, no_sparkline: bool = False):
    """Extract hourly (preferred) or recent daily token buckets from snapshot.

    Returns ``None`` when ``no_sparkline`` is True or no valid series exists
    (never fabricates synthetic data for live snapshots).
    """
    if no_sparkline or not _has_snapshot(snapshot):
        return None
    for key in ("hourly_tokens", "hourly", "activity_hourly"):
        result = _extract_series_buckets(snapshot.get(key), "hour", snapshot)
        if result is not None:
            return result
    for key in ("daily_tokens", "recent_days", "daily"):
        result = _extract_series_buckets(snapshot.get(key), "day", snapshot)
        if result is not None:
            return result
    return None


def _downsample_max(buckets, target_len: int):
    """Downsample non-negative integer buckets via contiguous max-pooling."""
    n = len(buckets)
    if target_len <= 0 or n <= target_len:
        return list(buckets)
    out = []
    for i in range(target_len):
        start = (i * n) // target_len
        end = ((i + 1) * n) // target_len
        if end <= start:
            end = start + 1
        out.append(max(buckets[start:end]))
    return out


def _render_sparkline(values, *, unicode_ok: bool = True, max_width=None) -> str:
    """Render a sparkline using UTF-8 block chars or cp1252/ASCII fallback."""
    if not isinstance(values, (list, tuple)) or not values:
        return ""
    sanitized = []
    for item in values:
        num = _non_negative_number(item)
        sanitized.append(num if num is not None else 0.0)
    if not sanitized:
        return ""
    if max_width is not None:
        safe_width = int(max_width)
        if safe_width <= 0:
            return ""
        if len(sanitized) > safe_width:
            if len(sanitized) == MAX_HOURLY_BUCKETS and safe_width >= 12:
                sanitized = _downsample_max(sanitized, 12)
            else:
                sanitized = _downsample_max(sanitized, safe_width)

    chars = SPARKLINE_UNICODE if unicode_ok else SPARKLINE_ASCII
    vmax = max(sanitized)
    if vmax <= 0.0:
        return chars[0] * len(sanitized)

    levels = len(chars) - 1
    out = []
    for val in sanitized:
        if val <= 0.0:
            out.append(chars[0])
            continue
        try:
            ratio = val / vmax
        except (OverflowError, ZeroDivisionError):
            ratio = 1.0
        if not math.isfinite(ratio) or ratio < 0.0:
            out.append(chars[0])
            continue
        ratio = min(1.0, ratio)
        idx = int(ratio * levels + 0.5)
        if idx == 0:
            idx = 1
        out.append(chars[min(levels, idx)])
    return "".join(out)


def _stream_supports_unicode_sparkline(stream, *, lang: str = "en", compact: bool = False) -> bool:
    """Return True if ``stream`` can strictly encode UTF-8 sparkline glyphs."""
    if compact and lang != "zh":
        return False
    encoding = getattr(stream, "encoding", None)
    if not encoding:
        return True
    try:
        SPARKLINE_UNICODE.encode(encoding, errors="strict")
        return True
    except (LookupError, UnicodeEncodeError):
        return False


def _evaluate_alert(snapshot, alert_usd, alert_tokens=None) -> dict:
    """Evaluate USD spend and/or token usage alert thresholds against snapshot."""
    usd_limit = (
        alert_usd
        if isinstance(alert_usd, Decimal) and alert_usd.is_finite() and alert_usd > 0
        else None
    )
    usd_limit_float = _decimal_to_float(usd_limit)
    tok_limit = (
        alert_tokens
        if not isinstance(alert_tokens, bool)
        and isinstance(alert_tokens, int)
        and alert_tokens > 0
        else None
    )

    spent_usd = None
    usd_triggered = False
    used_tokens = None
    tokens_triggered = False

    if _has_snapshot(snapshot):
        if usd_limit is not None:
            spent_usd = _non_negative_number(snapshot.get("cost_usd"))
            if spent_usd is not None:
                usd_triggered = Decimal(str(spent_usd)) >= usd_limit
        if tok_limit is not None:
            raw_tokens = snapshot.get("tokens")
            if (
                not isinstance(raw_tokens, bool)
                and isinstance(raw_tokens, int)
                and raw_tokens >= 0
            ):
                used_tokens = raw_tokens
                tokens_triggered = used_tokens >= tok_limit
            else:
                tok_num = _non_negative_number(raw_tokens)
                if tok_num is not None:
                    used_tokens = tok_num
                    tokens_triggered = Decimal(str(tok_num)) >= Decimal(tok_limit)

    reasons = []
    if usd_triggered:
        reasons.append("usd")
    if tokens_triggered:
        reasons.append("tokens")

    return {
        "triggered": usd_triggered or tokens_triggered,
        "spent_usd": spent_usd,
        "limit_usd": usd_limit_float,
        "usd_triggered": usd_triggered,
        "tokens": used_tokens,
        "limit_tokens": tok_limit,
        "tokens_triggered": tokens_triggered,
        "reasons": reasons,
    }


def _has_quiet_alert(
    snapshot,
    *,
    budget_cfg=None,
    no_budget: bool = False,
    alert_usd=None,
    alert_tokens=None,
    alert_state=None,
    resolved_budget=None,
    anomaly=None,
) -> bool:
    """Return True when a snapshot warrants output under ``--quiet`` mode.

    Triggers on USD/token alert thresholds, budget ``warn``/``over`` status,
    or a burn-rate spike anomaly. Unavailable snapshots stay silent.
    """
    if not _has_snapshot(snapshot):
        return False
    if alert_state is None:
        alert_state = _evaluate_alert(snapshot, alert_usd, alert_tokens)
    if alert_state.get("triggered"):
        return True
    if resolved_budget is None:
        resolved_budget = _resolve_budget(snapshot, budget_cfg, no_budget=no_budget)
    if isinstance(resolved_budget, dict) and (
        resolved_budget.get("status") in ("warn", "over")
        or bool(resolved_budget.get("warn"))
    ):
        return True
    if anomaly is None:
        tokens_per_hour = _compute_tokens_per_hour(snapshot)
        burn_rate, _est_eod = _compute_burn_rate(snapshot)
        anomaly = compute_burn_anomaly(
            _extract_hourly_series_raw(snapshot),
            tokens_per_hour,
            burn_rate,
        )
    if isinstance(anomaly, dict) and bool(anomaly.get("is_spike")):
        return True
    return False


class _BellTracker:
    """Edge-triggered terminal bell state (fires once per False -> True crossing)."""

    def __init__(self, enabled: bool) -> None:
        self.enabled = bool(enabled)
        self._active = False

    def update(self, triggered: bool, *, ok: bool = True) -> bool:
        """Return True only when alert transitions from inactive to active."""
        if not ok:
            return False
        is_active = bool(triggered)
        should_ring = self.enabled and is_active and not self._active
        self._active = is_active
        return should_ring


def _has_snapshot(snapshot) -> bool:
    """Return True if snapshot is a dict representing a valid snapshot."""
    return isinstance(snapshot, dict) and bool(snapshot.get("has_snapshot"))


def _parse_timestamp(value):
    """Parse an ISO-8601 string or epoch seconds into a comparable tuple."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        val = _finite_number(value)
        return ("epoch", val) if val is not None else None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        if text.endswith(("Z", "z")):
            text = text[:-1] + "+00:00"
        try:
            return ("dt", datetime.fromisoformat(text))
        except ValueError:
            return None
    return None


def _elapsed_seconds(previous_ts, current_ts):
    """Return elapsed seconds (current - previous) or None if invalid."""
    prev_parsed = _parse_timestamp(previous_ts)
    cur_parsed = _parse_timestamp(current_ts)
    if prev_parsed is None or cur_parsed is None:
        return None
    if prev_parsed[0] != cur_parsed[0]:
        return None
    if prev_parsed[0] == "epoch":
        diff = cur_parsed[1] - prev_parsed[1]
        return diff if math.isfinite(diff) else None
    prev_dt, cur_dt = prev_parsed[1], cur_parsed[1]
    if (prev_dt.tzinfo is None) != (cur_dt.tzinfo is None):
        return None
    return (cur_dt - prev_dt).total_seconds()


def _compute_rates(current, previous):
    """Compute (tokens_per_min, usd_per_hour) from two snapshots.

    Rates are computed only when both snapshots are valid, share the same
    calendar day, have a positive elapsed time within 24 hours, and have
    non-negative deltas. Cost rate additionally requires complete pricing
    coverage (unpriced_share == 0) in both snapshots.
    """
    if not _has_snapshot(current) or not _has_snapshot(previous):
        return None, None

    if current.get("timezone") != previous.get("timezone"):
        return None, None
    cur_day = current.get("day")
    prev_day = previous.get("day")
    if not (isinstance(cur_day, str) and cur_day and cur_day == prev_day):
        return None, None

    dt_sec = _elapsed_seconds(
        previous.get("generated_at"),
        current.get("generated_at"),
    )
    if dt_sec is None or dt_sec < 1.0 or dt_sec > MAX_RATE_WINDOW_SECONDS:
        return None, None

    tokens_per_min = None
    cur_tokens = _non_negative_number(current.get("tokens"))
    prev_tokens = _non_negative_number(previous.get("tokens"))
    if cur_tokens is not None and prev_tokens is not None:
        delta_tokens = cur_tokens - prev_tokens
        if delta_tokens < 0.0:
            return None, None
        tokens_per_min = delta_tokens * 60.0 / dt_sec

    usd_per_hour = None
    cur_cost = _non_negative_number(current.get("cost_usd"))
    prev_cost = _non_negative_number(previous.get("cost_usd"))
    cur_unpriced = _finite_number(current.get("unpriced_share"))
    prev_unpriced = _finite_number(previous.get("unpriced_share"))
    full_coverage = (
        cur_unpriced is not None
        and prev_unpriced is not None
        and cur_unpriced == 0.0
        and prev_unpriced == 0.0
    )
    if full_coverage and cur_cost is not None and prev_cost is not None:
        delta_cost = cur_cost - prev_cost
        if delta_cost >= 0.0:
            usd_per_hour = delta_cost * 3600.0 / dt_sec

    return tokens_per_min, usd_per_hour


def _format_tokens(value) -> str:
    """Format token count with thousands separators."""
    num = _non_negative_number(value)
    if num is None:
        return DASH
    return f"{int(round(num)):,}"


def _format_token_rate(rate) -> str:
    """Format tokens/min rate or dash when unavailable."""
    val = _non_negative_number(rate)
    if val is None:
        return DASH
    if val >= 100.0:
        return f"{val:,.0f} /min"
    return f"{val:,.1f} /min"


def _format_cost(value) -> str:
    """Format USD cost amount."""
    val = _non_negative_number(value)
    if val is None:
        return DASH
    if 0.0 < val < 0.01:
        return f"${val:.4f}"
    return f"${val:,.2f}"


def _format_cost_rate(rate) -> str:
    """Format USD/h rate or dash when unavailable."""
    val = _non_negative_number(rate)
    if val is None:
        return DASH
    if 0.0 < val < 0.01:
        return f"${val:.4f}/h"
    return f"${val:,.2f}/h"


def _format_share(value) -> str:
    """Format a 0..1 share (or percentage) as a percentage string."""
    val = _finite_number(value)
    if val is None or val < 0.0:
        return DASH
    if 0 < val < 0.001:
        return "<0.1%"
    pct = val * 100.0 if val <= 1.0 else val
    return f"{pct:.1f}%"


def _format_budget_limit(amount: float) -> str:
    """Format a budget limit concisely."""
    if amount == int(amount):
        return f"${int(amount):,}"
    return f"${amount:,.2f}"


def _format_progress_bar(percent, bar_width: int = BUDGET_BAR_WIDTH) -> str:
    """Render a deterministic ASCII progress bar clamped to [0, 100]."""
    safe_width = max(1, int(bar_width))
    val = _non_negative_number(percent)
    if val is None or val <= 0.0:
        filled = 0
    else:
        clamped = min(100.0, val)
        filled = int(round(clamped / 100.0 * safe_width))
    filled = max(0, min(safe_width, filled))
    return "[" + ("#" * filled) + ("-" * (safe_width - filled)) + "]"


def _safe_percent(raw_pct, spent, limit):
    """Return a finite non-negative percentage float, or None on overflow/invalid."""
    pct = _non_negative_number(raw_pct)
    if pct is not None:
        return pct
    if spent is None or limit is None:
        return None
    try:
        computed = spent / limit * 100.0
    except (OverflowError, ZeroDivisionError):
        return None
    return _non_negative_number(computed)


def _format_budget_entry(
    spent,
    limit,
    pct,
    *,
    bar_width: int,
    show_bar: bool,
    compact: bool,
    prefix: str = "",
) -> str:
    """Format a single monthly or daily budget scope fragment."""
    limit_fmt = _format_budget_limit if compact else _format_cost
    slash = "/" if compact else " / "
    pieces = []
    if prefix:
        pieces.append(prefix)
    if show_bar and pct is not None:
        pieces.append(_format_progress_bar(pct, bar_width))
    pieces.append(f"{_format_cost(spent)}{slash}{limit_fmt(limit)}")
    if pct is not None:
        pieces.append(f"({round(pct)}%)")
    return " ".join(pieces)


def _budget_status_badge(budget_data, strings) -> str:
    """Return the normalized [OK]/[WARN]/[OVER] status badge string."""
    status_key = budget_data.get("status")
    if status_key not in ("ok", "warn", "over"):
        status_key = "warn" if budget_data.get("warn") else "ok"
    return strings[f"status_{status_key}"]


def _format_budget_rows(budget_data, strings, *, compact: bool = False, show_bar: bool = True):
    """Return ``[(label, value), ...]`` rows for budget display.

    In ``compact`` mode with both monthly and daily limits configured, splits
    into two aligned rows so the ``[OK]/[WARN]/[OVER]`` status badge is never
    truncated on narrow (<=56-col) split panes.
    """
    if not isinstance(budget_data, dict):
        return []
    monthly_limit = _positive_number(budget_data.get("monthly_usd"))
    daily_limit = _positive_number(budget_data.get("daily_usd"))
    if monthly_limit is None and daily_limit is None:
        return []

    bar_width = COMPACT_BAR_WIDTH if compact else BUDGET_BAR_WIDTH
    badge = _budget_status_badge(budget_data, strings)
    both = monthly_limit is not None and daily_limit is not None

    month_entry = ""
    if monthly_limit is not None:
        m_spent = _non_negative_number(budget_data.get("month_spent_usd"))
        m_pct = _safe_percent(budget_data.get("month_percent"), m_spent, monthly_limit)
        month_entry = _format_budget_entry(
            m_spent,
            monthly_limit,
            m_pct,
            bar_width=bar_width,
            show_bar=show_bar,
            compact=compact,
            prefix=strings["month"] if both else "",
        )

    day_entry = ""
    if daily_limit is not None:
        d_spent = _non_negative_number(budget_data.get("today_spent_usd"))
        d_pct = _safe_percent(budget_data.get("daily_percent"), d_spent, daily_limit)
        day_entry = _format_budget_entry(
            d_spent,
            daily_limit,
            d_pct,
            bar_width=bar_width,
            show_bar=show_bar and (not both or compact),
            compact=compact,
            prefix=strings["day"] if both else "",
        )

    if compact and both:
        return [
            (strings["budget"], f"{month_entry} {badge}"),
            ("", day_entry),
        ]

    parts = [p for p in (month_entry, day_entry) if p]
    return [(strings["budget"], f"{' | '.join(parts)} {badge}")]


def _format_budget_line(budget_data, strings, *, compact: bool = False, show_bar: bool = True) -> str:
    """Format budget progress bar, limits, utilization, and status badge."""
    rows = _format_budget_rows(
        budget_data,
        strings,
        compact=compact,
        show_bar=show_bar,
    )
    if not rows:
        return ""
    if len(rows) == 1:
        return rows[0][1]
    return f"{rows[0][1]} | {rows[1][1]}"


def _format_burn_line(
    burn_rate,
    est_eod,
    strings,
    *,
    compact: bool = False,
    runway=None,
    trend=None,
    lang: str = "en",
    unicode_ok: bool = False,
) -> str:
    """Format today's hourly burn rate, trend glyph, EOD projection, and runway."""
    rate_val = _non_negative_number(burn_rate)
    eod_val = _non_negative_number(est_eod)
    if rate_val is None or eod_val is None:
        return ""
    rate_text = _format_cost_rate(rate_val)
    glyph = format_burn_trend_glyph(trend, unicode_ok=unicode_ok)
    if glyph:
        rate_text = f"{rate_text} {glyph}"
    sep = " | " if compact else " \u00b7 "
    parts = [rate_text, f"{strings['est_eod']} {_format_cost(eod_val)}"]
    runway_text = format_budget_runway(runway, lang=lang, compact=compact)
    if runway_text:
        parts.append(runway_text)
    return sep.join(parts)


def _format_tokens_per_hour(rate, *, lang: str = "en") -> str:
    """Format real-time throughput in localized tok/h units."""
    val = _non_negative_number(rate)
    if val is None:
        return ""
    if lang == "zh":
        if val >= 100_000_000.0:
            return f"{val / 100_000_000.0:.1f}\u4ebf tok/\u65f6"
        if val >= 10_000.0:
            return f"{val / 10_000.0:.1f}\u4e07 tok/\u65f6"
        return f"{int(round(val)):,} tok/\u65f6"
    if val >= 1_000_000.0:
        return f"{val / 1_000_000.0:.1f}M tok/h"
    if val >= 100_000.0:
        return f"{val / 1_000.0:.0f}K tok/h"
    if val >= 1_000.0:
        scaled = val / 1_000.0
        rounded = round(scaled, 1)
        if rounded == int(rounded):
            return f"{int(rounded)}K tok/h"
        return f"{rounded:.1f}K tok/h"
    return f"{int(round(val)):,} tok/h"


def _format_efficiency_line(
    cache_hit_rate,
    effective_usd_per_1m,
    strings,
    *,
    compact: bool = False,
) -> str:
    """Format cache hit rate and effective USD per 1M tokens when available."""
    parts = []
    hit = _finite_number(cache_hit_rate)
    if hit is not None and 0.0 <= hit <= 1.0:
        parts.append(f"{strings['cache_label']} {hit * 100.0:.1f}%")
    eff = _non_negative_number(effective_usd_per_1m)
    if eff is not None:
        parts.append(f"{_format_cost(eff)}{strings['per_1m']}")
    if not parts:
        return ""
    sep = " | " if compact else " \u00b7 "
    return sep.join(parts)


def _format_alert_banner(alert_state: dict, strings: dict) -> str:
    """Format single or combined USD/token alert banner text."""
    usd_hit = bool(alert_state.get("usd_triggered"))
    tok_hit = bool(alert_state.get("tokens_triggered"))
    if usd_hit and tok_hit:
        return strings["alert_both_banner"].format(
            spent=_format_cost(alert_state.get("spent_usd")),
            usd_limit=_format_cost(alert_state.get("limit_usd")),
            used=_format_tokens(alert_state.get("tokens")),
            tok_limit=_format_tokens(alert_state.get("limit_tokens")),
        )
    if tok_hit:
        return strings["alert_tokens_banner"].format(
            used=_format_tokens(alert_state.get("tokens")),
            limit=_format_tokens(alert_state.get("limit_tokens")),
        )
    if usd_hit:
        return strings["alert_banner"].format(
            spent=_format_cost(alert_state.get("spent_usd")),
            limit=_format_cost(alert_state.get("limit_usd")),
        )
    return ""


def _format_activity_line(
    activity,
    strings,
    *,
    avail_width: int,
    unicode_ok: bool = True,
) -> str:
    """Format activity sparkline and optional peak bucket indicator."""
    if not isinstance(activity, dict):
        return ""
    buckets = activity.get("buckets")
    if not isinstance(buckets, list) or not buckets:
        return ""
    peak_value = _non_negative_number(activity.get("peak_value"))
    raw_peak_label = _sanitize_text(activity.get("peak_label"))
    peak_suffix = ""
    if peak_value is not None and peak_value > 0.0 and raw_peak_label:
        safe_label = _truncate_line(raw_peak_label, 12)
        peak_suffix = f" {strings['peak']} {safe_label}"

    spark_budget = avail_width - _display_width(peak_suffix)
    if spark_budget < 1:
        spark_budget = max(1, avail_width)
        peak_suffix = ""
    spark = _render_sparkline(buckets, unicode_ok=unicode_ok, max_width=spark_budget)
    if not spark:
        return ""
    return spark + peak_suffix


def _format_reported_at(snapshot) -> str:
    """Format snapshot reported timestamp and optional timezone."""
    raw_ts = snapshot.get("generated_at")
    ts_text = _sanitize_text(raw_ts) if raw_ts is not None else ""
    if not ts_text:
        return DASH
    tz_text = _sanitize_text(snapshot.get("timezone"))
    if tz_text and tz_text not in ts_text:
        return f"{ts_text} ({tz_text})"
    return ts_text


def _format_top_tool(snapshot) -> str:
    """Format primary tool label and optional share."""
    label = _sanitize_text(snapshot.get("top_source_label"))
    if not label:
        label = _sanitize_text(snapshot.get("top_source"))
    if not label:
        return DASH
    share_text = _format_share(snapshot.get("top_share"))
    if share_text != DASH:
        return f"{label} ({share_text})"
    return label


def _has_control_chars(text: str) -> bool:
    """Return True if text contains C0/C1 control characters or bidi overrides."""
    for ch in text:
        code = ord(ch)
        if code < 0x20 or (0x7F <= code <= 0x9F) or ch in _BIDI_CONTROLS:
            return True
    return False


def _is_system_symlink_dir(candidate: str, info) -> bool:
    """Allow OS-standard root-owned top-level directory symlinks on macOS."""
    if sys.platform != "darwin":
        return False
    return info.st_uid == 0 and candidate in ("/var", "/tmp", "/etc")


def _split_path_parts(path_str: str):
    """Split a path string into ``(root, [parts...])`` without resolving links."""
    drive, rest = os.path.splitdrive(path_str)
    is_abs = os.path.isabs(path_str)
    if os.altsep:
        rest = rest.replace(os.altsep, os.sep)
    parts = [part for part in rest.split(os.sep) if part]
    root = (drive + os.sep) if is_abs else ""
    return root, parts


class _ExportPathError(ValueError):
    """Raised when an ``--export-snapshot`` target path is unsafe or invalid."""


def _has_unsafe_symlink_ancestor(path_str: str) -> bool:
    """Return True if any non-system ancestor of ``path_str`` is a symlink or non-dir."""
    parent = os.path.dirname(path_str)
    if not parent:
        parent = os.getcwd()
    elif not os.path.isabs(parent):
        parent = os.path.join(os.getcwd(), parent)
    root, parts = _split_path_parts(parent)
    if not root and not parts:
        return True
    cur = root if root else parts[0]
    start_idx = 0 if root else 1
    missing_depth = 0
    # Walk from root downward so ``link_dir/../real/file`` is caught before collapse,
    # and reject ``..`` after any missing component so makedirs never leaves empty dirs.
    for part in parts[start_idx:]:
        if part == ".":
            continue
        if part == "..":
            if missing_depth > 0:
                return True
            cur = os.path.join(cur, part)
            continue
        if missing_depth > 0:
            missing_depth += 1
            continue
        cur = os.path.join(cur, part)
        try:
            info = os.lstat(cur)
        except FileNotFoundError:
            missing_depth = 1
            continue
        except OSError:
            return True
        if stat.S_ISLNK(info.st_mode):
            if not _is_system_symlink_dir(cur, info):
                return True
        elif not stat.S_ISDIR(info.st_mode):
            return True
    return False


def validate_export_snapshot_path(raw_path) -> str:
    """Validate a safe regular file target for ``--export-snapshot``.

    Rejects empty/whitespace paths, control characters, directories, symlinks
    (target or non-system ancestor directories), and non-regular existing files.
    Raises ``_ExportPathError("invalid_export_path")`` without exposing host paths.
    """
    if not isinstance(raw_path, str):
        raise _ExportPathError("invalid_export_path")
    if not raw_path or not raw_path.strip():
        raise _ExportPathError("invalid_export_path")
    if _has_control_chars(raw_path):
        raise _ExportPathError("invalid_export_path")
    if raw_path.endswith(os.sep) or (os.altsep and raw_path.endswith(os.altsep)):
        raise _ExportPathError("invalid_export_path")

    basename = os.path.basename(raw_path)
    if basename in ("", ".", ".."):
        raise _ExportPathError("invalid_export_path")

    abs_target = raw_path if os.path.isabs(raw_path) else os.path.join(os.getcwd(), raw_path)
    if _has_unsafe_symlink_ancestor(abs_target):
        raise _ExportPathError("invalid_export_path")

    try:
        info = os.lstat(abs_target)
    except FileNotFoundError:
        info = None
    except OSError as exc:
        raise _ExportPathError("invalid_export_path") from exc

    if info is not None:
        if stat.S_ISLNK(info.st_mode) or stat.S_ISDIR(info.st_mode):
            raise _ExportPathError("invalid_export_path")
        if not stat.S_ISREG(info.st_mode):
            raise _ExportPathError("invalid_export_path")

    return abs_target


def _is_markdown_export_path(path_str: str) -> bool:
    """Return True if path has a ``.md`` or ``.markdown`` suffix."""
    return os.path.splitext(path_str)[1].lower() in EXPORT_MARKDOWN_SUFFIXES


def _supports_dir_fd_atomic_replace() -> bool:
    """Return True if this POSIX runtime supports dir_fd atomic replacement."""
    return (
        os.name == "posix"
        and hasattr(os, "O_NOFOLLOW")
        and hasattr(os, "O_DIRECTORY")
        and os.open in os.supports_dir_fd
        and os.stat in os.supports_dir_fd
        and os.stat in os.supports_follow_symlinks
        and os.unlink in os.supports_dir_fd
        and (os.replace in os.supports_dir_fd or os.rename in os.supports_dir_fd)
    )


def _open_safe_parent_dir_fd(parent: str) -> int:
    """Open ``parent`` with ``O_DIRECTORY | O_NOFOLLOW``.

    Allows exact macOS root-owned system symlink directories (``/tmp``, ``/var``,
    ``/etc``) after verifying ownership via ``lstat`` and resolving them to their
    real backing directory before opening with ``O_NOFOLLOW``.
    """
    norm_parent = os.path.normpath(parent)
    open_path = norm_parent
    if sys.platform == "darwin" and norm_parent in ("/var", "/tmp", "/etc"):
        try:
            info = os.lstat(norm_parent)
        except OSError as exc:
            if exc.errno in (errno.ELOOP, errno.ENOTDIR):
                raise _ExportPathError("invalid_export_path") from exc
            raise
        if stat.S_ISLNK(info.st_mode):
            if not _is_system_symlink_dir(norm_parent, info):
                raise _ExportPathError("invalid_export_path")
            open_path = os.path.realpath(norm_parent)

    dir_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    try:
        return os.open(open_path, dir_flags)
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENOTDIR):
            raise _ExportPathError("invalid_export_path") from exc
        raise


def _write_snapshot_atomic(target_path: str, content: str) -> None:
    """Atomically write UTF-8 snapshot content with POSIX ``0600`` mode.

    Re-checks ancestor symlinks and target ``lstat`` / ``O_NOFOLLOW`` before
    replacing atomically. Raises ``_ExportPathError("invalid_export_path")``
    on unsafe targets or ``OSError`` on I/O failures.
    """
    if _has_unsafe_symlink_ancestor(target_path):
        raise _ExportPathError("invalid_export_path")

    parent = os.path.dirname(target_path) or os.getcwd()
    basename = os.path.basename(target_path)
    if basename in ("", ".", ".."):
        raise _ExportPathError("invalid_export_path")

    os.makedirs(parent, exist_ok=True)
    if _has_unsafe_symlink_ancestor(target_path):
        raise _ExportPathError("invalid_export_path")

    if _supports_dir_fd_atomic_replace():
        dir_fd = _open_safe_parent_dir_fd(parent)
        replace_fn = os.replace if os.replace in os.supports_dir_fd else os.rename
        tmp_name = None
        fd = None
        try:
            try:
                target_info = os.stat(basename, dir_fd=dir_fd, follow_symlinks=False)
            except FileNotFoundError:
                target_info = None
            if target_info is not None and (
                stat.S_ISLNK(target_info.st_mode)
                or stat.S_ISDIR(target_info.st_mode)
                or not stat.S_ISREG(target_info.st_mode)
            ):
                raise _ExportPathError("invalid_export_path")

            open_flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
            for _ in range(16):
                cand = f".tokens-watch-{os.getpid()}-{os.urandom(6).hex()}.tmp"
                try:
                    fd = os.open(cand, open_flags, 0o600, dir_fd=dir_fd)
                    tmp_name = cand
                    break
                except FileExistsError:
                    continue
            if fd is None or tmp_name is None:
                raise OSError("failed to allocate temp snapshot file")

            if hasattr(os, "fchmod"):
                try:
                    os.fchmod(fd, 0o600)
                except OSError:
                    pass
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                fd = None
                handle.write(content)
                handle.flush()
                try:
                    os.fsync(handle.fileno())
                except OSError:
                    pass

            try:
                final_info = os.stat(basename, dir_fd=dir_fd, follow_symlinks=False)
            except FileNotFoundError:
                final_info = None
            if final_info is not None and (
                stat.S_ISLNK(final_info.st_mode)
                or stat.S_ISDIR(final_info.st_mode)
                or not stat.S_ISREG(final_info.st_mode)
            ):
                raise _ExportPathError("invalid_export_path")

            replace_fn(tmp_name, basename, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
            tmp_name = None
        finally:
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass
            if tmp_name is not None:
                try:
                    os.unlink(tmp_name, dir_fd=dir_fd)
                except OSError:
                    pass
            try:
                os.close(dir_fd)
            except OSError:
                pass
        return

    # Non-POSIX fallback (e.g. Windows): lstat + mkstemp + os.replace.
    try:
        target_info = os.lstat(target_path)
    except FileNotFoundError:
        target_info = None
    if target_info is not None and (
        stat.S_ISLNK(target_info.st_mode)
        or stat.S_ISDIR(target_info.st_mode)
        or not stat.S_ISREG(target_info.st_mode)
    ):
        raise _ExportPathError("invalid_export_path")

    import tempfile
    fd, tmp_path = tempfile.mkstemp(prefix=".tokens-watch-", suffix=".tmp", dir=parent)
    try:
        if hasattr(os, "fchmod"):
            try:
                os.fchmod(fd, 0o600)
            except OSError:
                pass
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            fd = None
            handle.write(content)
            handle.flush()
            try:
                os.fsync(handle.fileno())
            except OSError:
                pass
        if os.name == "posix":
            try:
                os.chmod(tmp_path, 0o600)
            except OSError:
                pass
        try:
            final_info = os.lstat(target_path)
        except FileNotFoundError:
            final_info = None
        if final_info is not None and (
            stat.S_ISLNK(final_info.st_mode)
            or stat.S_ISDIR(final_info.st_mode)
            or not stat.S_ISREG(final_info.st_mode)
        ):
            raise _ExportPathError("invalid_export_path")
        os.replace(tmp_path, target_path)
        tmp_path = None
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        if tmp_path is not None:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def build_snapshot_export_data(payload: dict) -> dict:
    """Build a privacy-safe, strictly JSON-serializable export dict from payload."""
    anomaly = payload.get("anomaly")
    if not isinstance(anomaly, dict):
        anomaly = compute_burn_anomaly(None, None, None)
    export = {
        "schema": 1,
        "has_snapshot": bool(payload.get("has_snapshot")),
        "demo": bool(payload.get("demo")),
        "day": _sanitize_text(payload.get("day")) or None,
        "timezone": _sanitize_text(payload.get("timezone")) or None,
        "generated_at": _sanitize_text(payload.get("generated_at")) or None,
        "tokens": payload.get("tokens"),
        "cost_usd": payload.get("cost_usd"),
        "token_rate_per_min": payload.get("token_rate_per_min"),
        "tokens_per_hour": payload.get("tokens_per_hour"),
        "cost_rate_usd_per_hour": payload.get("cost_rate_usd_per_hour"),
        "unpriced_share": payload.get("unpriced_share"),
        "cache_hit_rate": payload.get("cache_hit_rate"),
        "effective_usd_per_1m": payload.get("effective_usd_per_1m"),
        "top_source": _sanitize_text(payload.get("top_source")) or None,
        "top_source_label": _sanitize_text(payload.get("top_source_label")) or None,
        "top_share": payload.get("top_share"),
        "budget": payload.get("budget"),
        "burn_rate_usd_per_hour": payload.get("burn_rate_usd_per_hour"),
        "est_eod_usd": payload.get("est_eod_usd"),
        "efficiency": {
            "cache_hit_rate": payload.get("cache_hit_rate"),
            "effective_usd_per_1m": payload.get("effective_usd_per_1m"),
        },
        "anomaly": {
            "is_spike": bool(anomaly.get("is_spike")),
            "multiplier": _finite_number(anomaly.get("multiplier")),
            "baseline_tokens": _non_negative_number(anomaly.get("baseline_tokens")),
            "current_tokens": _non_negative_number(anomaly.get("current_tokens")),
        },
        "activity": payload.get("activity_sparkline"),
        "activity_sparkline": payload.get("activity_sparkline"),
        "alert_usd": payload.get("alert_usd"),
        "alert_tokens": payload.get("alert_tokens"),
        "alert_tokens_triggered": bool(payload.get("alert_tokens_triggered")),
        "alert_reasons": list(payload.get("alert_reasons") or []),
        "alert_triggered": bool(payload.get("alert_triggered")),
    }
    if not export["has_snapshot"]:
        export["error"] = _sanitize_text(payload.get("error")) or None
    return export


def render_snapshot_markdown(payload: dict, *, lang: str = "en") -> str:
    """Render a restrained bilingual privacy-safe Markdown status card."""
    strings = _strings_for(lang, compact=False)
    has_snap = bool(payload.get("has_snapshot"))
    title_parts = [strings["title"]]
    if has_snap and payload.get("day"):
        day_text = _sanitize_text(payload.get("day"))
        if day_text:
            title_parts.append(day_text)
    if payload.get("demo"):
        title_parts.append(strings["demo_banner"])

    lines = [f"# {' | '.join(title_parts)}", ""]

    if not has_snap:
        err = _sanitize_text(payload.get("error"))
        status_val = strings["unavailable"]
        if err:
            status_val = f"{status_val} ({err})"
        lines.append(f"- **{strings['status']}**: {status_val}")
        lines.append(f"- **{strings['hint']}**: {strings['serve_hint']}")
        return "\n".join(lines) + "\n"

    if payload.get("alert_triggered"):
        reasons = payload.get("alert_reasons") or []
        alert_state = {
            "usd_triggered": "usd" in reasons,
            "tokens_triggered": "tokens" in reasons,
            "spent_usd": payload.get("cost_usd"),
            "limit_usd": payload.get("alert_usd"),
            "tokens": payload.get("tokens"),
            "limit_tokens": payload.get("alert_tokens"),
        }
        banner = _format_alert_banner(alert_state, strings)
        if banner:
            lines.append(f"> {banner}")
            lines.append("")

    reported_text = _format_reported_at(payload)
    lines.append(f"- **{strings['reported_at']}**: {reported_text}")
    lines.append(f"- **{strings['today_tokens']}**: {_format_tokens(payload.get('tokens'))}")
    lines.append(f"- **{strings['est_cost']}**: {_format_cost(payload.get('cost_usd'))}")

    burn_text = _format_burn_line(
        payload.get("burn_rate_usd_per_hour"),
        payload.get("est_eod_usd"),
        strings,
        compact=False,
    )
    if burn_text:
        lines.append(f"- **{strings['burn']}**: {burn_text}")

    anomaly = payload.get("anomaly")
    spike_badge = _format_spike_badge(anomaly, strings)
    if spike_badge:
        lines.append(f"- **{strings['anomaly_label']}**: {spike_badge}")

    velocity_text = _format_tokens_per_hour(payload.get("tokens_per_hour"), lang=lang)
    if velocity_text:
        lines.append(f"- **{strings['velocity']}**: {velocity_text}")

    eff_text = _format_efficiency_line(
        payload.get("cache_hit_rate"),
        payload.get("effective_usd_per_1m"),
        strings,
        compact=False,
    )
    if eff_text:
        lines.append(f"- **{strings['efficiency']}**: {eff_text}")

    top_text = _format_top_tool(payload)
    if top_text and top_text != DASH:
        lines.append(f"- **{strings['top_tool']}**: {top_text}")

    budget_line = _format_budget_line(payload.get("budget"), strings, compact=False, show_bar=True)
    if budget_line:
        lines.append(f"- **{strings['budget']}**: {budget_line}")

    activity = payload.get("activity_sparkline")
    if isinstance(activity, dict):
        act_text = _format_activity_line(
            activity,
            strings,
            avail_width=36,
            unicode_ok=True,
        )
        if act_text:
            lines.append(f"- **{strings['activity']}**: {act_text}")

    return "\n".join(lines) + "\n"


def _export_snapshot_file(target_path: str, payload: dict, *, lang: str = "en") -> None:
    """Serialize ``payload`` as Markdown or strict JSON and write atomically."""
    if _is_markdown_export_path(target_path):
        content = render_snapshot_markdown(payload, lang=lang)
    else:
        export_data = build_snapshot_export_data(payload)
        content = json.dumps(
            export_data,
            ensure_ascii=False,
            allow_nan=False,
            indent=2,
        ) + "\n"
    _write_snapshot_atomic(target_path, content)


def build_payload(
    current,
    previous=None,
    *,
    budget_cfg=None,
    no_budget: bool = False,
    alert_usd=None,
    alert_tokens=None,
    no_sparkline: bool = False,
) -> dict:
    """Build a JSON-serializable, path-free snapshot payload with derived metrics."""
    has_snap = _has_snapshot(current)
    is_demo = isinstance(current, dict) and bool(current.get("demo"))
    if has_snap:
        tokens_per_min, usd_per_hour = _compute_rates(current, previous)
        burn_rate, est_eod = _compute_burn_rate(current)
        tokens_per_hour = _compute_tokens_per_hour(current)
        cache_hit_rate = _compute_cache_hit_rate(current)
        effective_usd_per_1m = _compute_effective_usd_per_1m(current)
        activity_sparkline = _extract_activity_sparkline(
            current, no_sparkline=no_sparkline
        )
        anomaly = compute_burn_anomaly(
            _extract_hourly_series_raw(current),
            tokens_per_hour,
            burn_rate,
        )
        resolved_budget = _resolve_budget(current, budget_cfg, no_budget=no_budget)
        runway_cfg = (
            resolved_budget
            if (not no_budget and resolved_budget is not None)
            else None
        )
        budget_runway = compute_budget_runway(
            current,
            budget_cfg=runway_cfg,
            alert_usd=alert_usd,
        )
        burn_trend = compute_burn_trend(current, previous)
        raw_tokens = current.get("tokens")
        if not isinstance(raw_tokens, bool) and isinstance(raw_tokens, int) and raw_tokens >= 0:
            tokens_val = raw_tokens
        else:
            tokens_val = _non_negative_number(raw_tokens)
    else:
        tokens_per_min, usd_per_hour = None, None
        burn_rate, est_eod = None, None
        tokens_per_hour = None
        cache_hit_rate = None
        effective_usd_per_1m = None
        activity_sparkline = None
        anomaly = compute_burn_anomaly(None, None, None)
        resolved_budget = None
        budget_runway = None
        burn_trend = None
        tokens_val = None

    alert_state = _evaluate_alert(current, alert_usd, alert_tokens)
    payload = {
        "has_snapshot": has_snap,
        "demo": is_demo,
        "day": (_sanitize_text(current.get("day")) or None) if has_snap else None,
        "timezone": (_sanitize_text(current.get("timezone")) or None) if has_snap else None,
        "generated_at": (_sanitize_text(current.get("generated_at")) or None) if has_snap else None,
        "tokens": tokens_val,
        "cost_usd": _non_negative_number(current.get("cost_usd")) if has_snap else None,
        "token_rate_per_min": _safe_round(tokens_per_min, 4),
        "tokens_per_hour": tokens_per_hour,
        "cost_rate_usd_per_hour": _safe_round(usd_per_hour, 6),
        "unpriced_share": _non_negative_number(current.get("unpriced_share")) if has_snap else None,
        "cache_hit_rate": cache_hit_rate,
        "effective_usd_per_1m": effective_usd_per_1m,
        "top_source": (_sanitize_text(current.get("top_source")) or None) if has_snap else None,
        "top_source_label": (_sanitize_text(current.get("top_source_label")) or None) if has_snap else None,
        "top_share": _non_negative_number(current.get("top_share")) if has_snap else None,
        "budget": resolved_budget,
        "budget_runway": budget_runway,
        "burn_rate_usd_per_hour": burn_rate,
        "burn_trend": burn_trend,
        "est_eod_usd": est_eod,
        "anomaly": anomaly,
        "activity_sparkline": activity_sparkline,
        "alert_usd": alert_state["limit_usd"],
        "alert_tokens": alert_state["limit_tokens"],
        "alert_tokens_triggered": bool(alert_state["tokens_triggered"]),
        "alert_reasons": list(alert_state["reasons"]),
        "alert_triggered": bool(alert_state["triggered"]),
    }
    if not has_snap:
        err = _sanitize_text(current.get("error")) if isinstance(current, dict) else ""
        payload["error"] = err or None
    return payload


def parse_max_ticks(value) -> int:
    """Parse ``--max-ticks`` into an int in ``1..100000`` or raise ``ValueError``."""
    if isinstance(value, bool):
        raise ValueError("invalid max ticks")
    if isinstance(value, int):
        number = value
    elif isinstance(value, str) and _MAX_TICKS_RE.match(value):
        number = int(value)
    else:
        raise ValueError("invalid max ticks")
    if not (MIN_MAX_TICKS <= number <= MAX_MAX_TICKS):
        raise ValueError("invalid max ticks")
    return number


def _format_oneline_count(value) -> str:
    """Format a count as a short ASCII figure such as ``950``, ``420k``, ``1.2M``."""
    num = _non_negative_number(value)
    if num is None:
        return DASH
    if round(num) < 1000:
        return str(int(round(num)))
    units = (("k", 1_000.0), ("M", 1_000_000.0), ("B", 1_000_000_000.0))
    idx = 0
    for pos, (_suffix, scale) in enumerate(units):
        if num >= scale:
            idx = pos
    while True:
        suffix, scale = units[idx]
        scaled = num / scale
        text = f"{scaled:.1f}" if scaled < 100.0 else f"{scaled:.0f}"
        if text.endswith(".0"):
            text = text[:-2]
        if float(text) >= 1000.0 and idx < len(units) - 1:
            idx += 1
            continue
        return text + suffix


def render_oneline(
    current,
    previous=None,
    *,
    lang="en",
    budget_cfg=None,
    no_budget=False,
    alert_usd=None,
    alert_tokens=None,
) -> str:
    """Render a strictly single-line, restrained status summary.

    Example: ``tokens: 1.2M tok | $4.82 | 420k tok/h | 62% cap``. Appends a
    1-char ASCII trend glyph (``^``/``v``/``=``) after ``tok/h`` when trend
    data exists, compact runway when actionable (``tight``/``critical``/
    ``exhausted``), ``ALERT`` on a triggered alert threshold or an over-budget
    state, and ``SPIKE 3.2x`` on a burn anomaly. Never emits newlines or
    escape bytes.
    """
    strings = _strings_for(lang)
    if not _has_snapshot(current):
        return " ".join(strings["oneline_unavailable"].split())

    parts = []
    tokens_text = strings["oneline_tokens"].format(
        count=_format_oneline_count(current.get("tokens"))
    )
    parts.append(f"{strings['oneline_prefix']} {tokens_text}")
    parts.append(_format_cost(current.get("cost_usd")))

    burn_trend = compute_burn_trend(current, previous)
    trend_glyph = format_burn_trend_glyph(burn_trend, unicode_ok=False)
    tokens_per_hour = _compute_tokens_per_hour(current)
    if _non_negative_number(tokens_per_hour) is not None:
        rate_part = strings["oneline_rate"].format(
            rate=_format_oneline_count(tokens_per_hour)
        )
        if trend_glyph:
            rate_part = f"{rate_part} {trend_glyph}"
        parts.append(rate_part)

    over_budget = False
    resolved_budget = _resolve_budget(current, budget_cfg, no_budget=no_budget)
    if resolved_budget is not None:
        pcts = [
            pct
            for pct in (
                _non_negative_number(resolved_budget.get("month_percent")),
                _non_negative_number(resolved_budget.get("daily_percent")),
            )
            if pct is not None
        ]
        if pcts:
            parts.append(strings["oneline_cap"].format(pct=min(int(round(max(pcts))), 9999)))
        over_budget = resolved_budget.get("status") == "over"

    runway_cfg = (
        resolved_budget
        if (not no_budget and resolved_budget is not None)
        else None
    )
    budget_runway = compute_budget_runway(
        current,
        budget_cfg=runway_cfg,
        alert_usd=alert_usd,
    )
    if isinstance(budget_runway, dict) and budget_runway.get("status") in (
        "critical",
        "tight",
        "exhausted",
    ):
        runway_text = format_budget_runway(budget_runway, lang=lang, compact=True)
        if runway_text:
            parts.append(runway_text)

    alert_state = _evaluate_alert(current, alert_usd, alert_tokens)
    if alert_state["triggered"] or over_budget:
        parts.append(strings["oneline_alert"])

    burn_rate, _est_eod = _compute_burn_rate(current)
    anomaly = compute_burn_anomaly(
        _extract_hourly_series_raw(current), tokens_per_hour, burn_rate
    )
    spike_badge = _format_spike_badge(anomaly, strings)
    if spike_badge:
        parts.append(spike_badge)

    if isinstance(current, dict) and current.get("demo"):
        parts.append(_strings_for(lang, compact=True)["demo_banner"])

    return " ".join(" | ".join(parts).split())


def _render_compact_frame(
    current,
    previous,
    *,
    cols: int,
    lang: str,
    strings: dict,
    use_unicode: bool,
    budget_cfg=None,
    no_budget: bool = False,
    alert_usd=None,
    alert_tokens=None,
    no_sparkline: bool = False,
) -> str:
    """Render a high-density 3-4 line compact HUD for narrow sidebars/panes."""
    is_demo = isinstance(current, dict) and bool(current.get("demo"))

    if not _has_snapshot(current):
        err = _sanitize_text(current.get("error")) if isinstance(current, dict) else ""
        status_val = strings["unavailable"]
        if err:
            status_val = f"{status_val} ({err})"
        return "\n".join(
            (
                _truncate_line(f"{strings['title']} | {status_val}", cols),
                _truncate_line(f"{strings['hint']}: {strings['serve_hint']}", cols),
            )
        )

    resolved_budget = _resolve_budget(current, budget_cfg, no_budget=no_budget)
    has_both_budgets = bool(
        resolved_budget is not None
        and resolved_budget.get("monthly_usd") is not None
        and resolved_budget.get("daily_usd") is not None
    )

    # Line 1: title + today spend + single-budget status + optional demo marker.
    header_parts = [strings["title"]]
    cost_text = _format_cost(current.get("cost_usd"))
    if cost_text != DASH:
        header_parts.append(cost_text)
    if resolved_budget is not None and not has_both_budgets:
        pct = _non_negative_number(resolved_budget.get("month_percent"))
        if pct is None:
            pct = _non_negative_number(resolved_budget.get("daily_percent"))
        badge = _budget_status_badge(resolved_budget, strings)
        if pct is not None:
            header_parts.append(f"{min(int(round(pct)), 9999)}% {badge}")
        else:
            header_parts.append(badge)
    if is_demo:
        header_parts.append(strings["demo_banner"])
    lines = [_truncate_line(" | ".join(header_parts), cols)]

    # Preserve untruncated dual-budget scope rows + badge when both limits exist.
    if has_both_budgets:
        budget_rows = _format_budget_rows(
            resolved_budget,
            strings,
            compact=True,
            show_bar=cols >= 48,
        )
        if budget_rows:
            label_width = max(_display_width(label) for label, _ in budget_rows)
            for label, value in budget_rows:
                if label:
                    row_text = f"{_pad_right(label, label_width)}: {value}"
                else:
                    row_text = f"{' ' * (label_width + 2)}{value}"
                lines.append(_truncate_line(row_text, cols))

    # Line 2: tokens + cache hit rate + throughput rate (+ trend glyph / runway).
    tokens_per_min, _usd_per_hour = _compute_rates(current, previous)
    tokens_per_hour = _compute_tokens_per_hour(current)
    cache_hit_rate = _compute_cache_hit_rate(current)
    burn_trend = compute_burn_trend(current, previous)
    trend_glyph = format_burn_trend_glyph(burn_trend, unicode_ok=False)
    runway_cfg = (
        resolved_budget
        if (not no_budget and resolved_budget is not None)
        else None
    )
    budget_runway = compute_budget_runway(
        current,
        budget_cfg=runway_cfg,
        alert_usd=alert_usd,
    )
    runway_text = format_budget_runway(budget_runway, lang=lang, compact=True)
    tok_count = _format_oneline_count(current.get("tokens"))
    metric_parts = []
    if tok_count != DASH:
        metric_parts.append(strings["oneline_tokens"].format(count=tok_count))
    else:
        metric_parts.append(DASH)
    hit = _finite_number(cache_hit_rate)
    if hit is not None and 0.0 <= hit <= 1.0:
        metric_parts.append(f"{strings['cache_label']} {hit * 100.0:.1f}%")
    vel_text = _format_tokens_per_hour(tokens_per_hour, lang=lang)
    if vel_text:
        metric_parts.append(f"{vel_text} {trend_glyph}" if trend_glyph else vel_text)
    elif tokens_per_min is not None:
        rate_text = _format_token_rate(tokens_per_min)
        metric_parts.append(f"{rate_text} {trend_glyph}" if trend_glyph else rate_text)
    if runway_text:
        metric_parts.append(runway_text)
    lines.append(_truncate_line(" | ".join(metric_parts), cols))

    # Line 3: mini sparkline + peak and/or burn spike badge (omitted if empty).
    burn_rate, _est_eod = _compute_burn_rate(current)
    anomaly = compute_burn_anomaly(
        _extract_hourly_series_raw(current),
        tokens_per_hour,
        burn_rate,
    )
    spike_badge = _format_spike_badge(anomaly, strings)
    activity_data = _extract_activity_sparkline(current, no_sparkline=no_sparkline)
    line3 = ""
    if activity_data is not None and spike_badge:
        suffix = f" | {spike_badge}"
        spark_avail = cols - _display_width(suffix)
        if spark_avail >= 4:
            act_text = _format_activity_line(
                activity_data,
                strings,
                avail_width=spark_avail,
                unicode_ok=use_unicode,
            )
            line3 = (act_text + suffix) if act_text else spike_badge
        else:
            line3 = spike_badge
    elif activity_data is not None:
        line3 = _format_activity_line(
            activity_data,
            strings,
            avail_width=cols,
            unicode_ok=use_unicode,
        )
    elif spike_badge:
        line3 = spike_badge
    if line3:
        lines.append(_truncate_line(line3, cols))

    # Line 4: alert banner (only when threshold is triggered).
    alert_state = _evaluate_alert(current, alert_usd, alert_tokens)
    if alert_state["triggered"]:
        banner = _format_alert_banner(alert_state, strings)
        if banner:
            lines.append(_truncate_line(banner, cols))

    return "\n".join(lines)


def render_frame(
    current,
    previous=None,
    *,
    width=DEFAULT_WIDTH,
    lang="en",
    budget_cfg=None,
    no_budget=False,
    alert_usd=None,
    alert_tokens=None,
    compact=False,
    no_sparkline=False,
    unicode_ok=None,
) -> str:
    """Pure function that renders a single ASCII-bordered watch frame.

    Returns a printable string free of ANSI escape sequences and bell bytes.
    """
    is_compact = bool(compact)
    strings = _strings_for(lang, compact=is_compact)
    if unicode_ok is None:
        use_unicode = not (is_compact and lang != "zh")
    else:
        use_unicode = bool(unicode_ok) and not (is_compact and lang != "zh")
    if isinstance(width, bool):
        cols = COMPACT_WIDTH if is_compact else DEFAULT_WIDTH
    else:
        try:
            cols = max(MIN_WIDTH, int(width))
        except (TypeError, ValueError):
            cols = COMPACT_WIDTH if is_compact else DEFAULT_WIDTH

    if is_compact:
        return _render_compact_frame(
            current,
            previous,
            cols=cols,
            lang=lang,
            strings=strings,
            use_unicode=use_unicode,
            budget_cfg=budget_cfg,
            no_budget=no_budget,
            alert_usd=alert_usd,
            alert_tokens=alert_tokens,
            no_sparkline=no_sparkline,
        )

    heavy_rule = "=" * cols
    light_rule = "-" * cols
    is_demo = isinstance(current, dict) and bool(current.get("demo"))

    title_parts = [strings["title"]]
    if _has_snapshot(current):
        day_text = _sanitize_text(current.get("day"))
        if day_text:
            title_parts.append(day_text)
    if is_demo:
        title_parts.append(strings["demo_banner"])

    lines = [
        heavy_rule,
        _truncate_line(" | ".join(title_parts), cols),
        light_rule,
    ]

    activity_data = None
    if not _has_snapshot(current):
        err = ""
        if isinstance(current, dict):
            err = _sanitize_text(current.get("error"))
        status_val = strings["unavailable"]
        if err:
            status_val = f"{status_val} ({err})"
        rows = [
            (strings["status"], status_val),
            (strings["hint"], strings["serve_hint"]),
        ]
    else:
        alert_state = _evaluate_alert(current, alert_usd, alert_tokens)
        if alert_state["triggered"]:
            banner = _format_alert_banner(alert_state, strings)
            lines.append(_truncate_line(banner, cols))
            lines.append(light_rule)

        tokens_per_min, usd_per_hour = _compute_rates(current, previous)
        rows = [
            (strings["reported_at"], _format_reported_at(current)),
            (strings["today_tokens"], _format_tokens(current.get("tokens"))),
            (strings["token_rate"], _format_token_rate(tokens_per_min)),
            (strings["est_cost"], _format_cost(current.get("cost_usd"))),
            (strings["cost_rate"], _format_cost_rate(usd_per_hour)),
            (strings["unpriced_share"], _format_share(current.get("unpriced_share"))),
            (strings["top_tool"], _format_top_tool(current)),
        ]
        resolved_budget = _resolve_budget(current, budget_cfg, no_budget=no_budget)
        if resolved_budget is not None:
            has_both = (
                resolved_budget.get("monthly_usd") is not None
                and resolved_budget.get("daily_usd") is not None
            )
            min_bar_cols = 46 if (is_compact and has_both) else (38 if is_compact else 46)
            budget_rows = _format_budget_rows(
                resolved_budget,
                strings,
                compact=is_compact,
                show_bar=cols >= min_bar_cols,
            )
            rows.extend(budget_rows)

        burn_rate, est_eod = _compute_burn_rate(current)
        runway_cfg = (
            resolved_budget
            if (not no_budget and resolved_budget is not None)
            else None
        )
        budget_runway = compute_budget_runway(
            current,
            budget_cfg=runway_cfg,
            alert_usd=alert_usd,
        )
        burn_trend = compute_burn_trend(current, previous)
        burn_text = _format_burn_line(
            burn_rate,
            est_eod,
            strings,
            compact=is_compact,
            runway=budget_runway,
            trend=burn_trend,
            lang=lang,
            unicode_ok=(use_unicode and lang == "zh"),
        )
        tokens_per_hour = _compute_tokens_per_hour(current)
        anomaly = compute_burn_anomaly(
            _extract_hourly_series_raw(current),
            tokens_per_hour,
            burn_rate,
        )
        spike_badge = _format_spike_badge(anomaly, strings)
        if burn_text and spike_badge:
            sep = " | " if is_compact else " \u00b7 "
            combined_burn = f"{burn_text}{sep}{spike_badge}"
            rows.append((strings["burn"], combined_burn))
        elif burn_text:
            rows.append((strings["burn"], burn_text))
        elif spike_badge:
            rows.append((strings["burn"], spike_badge))

        velocity_text = _format_tokens_per_hour(tokens_per_hour, lang=lang)
        if velocity_text:
            rows.append((strings["velocity"], velocity_text))

        cache_hit_rate = _compute_cache_hit_rate(current)
        effective_usd_per_1m = _compute_effective_usd_per_1m(current)
        efficiency_text = _format_efficiency_line(
            cache_hit_rate,
            effective_usd_per_1m,
            strings,
            compact=is_compact,
        )
        if efficiency_text:
            rows.append((strings["efficiency"], efficiency_text))

        activity_data = _extract_activity_sparkline(current, no_sparkline=no_sparkline)
        if activity_data is not None:
            rows.append((strings["activity"], ""))

    label_width = max(_display_width(label) for label, _ in rows)
    avail_val_width = max(1, cols - label_width - 2)
    activity_text = (
        _format_activity_line(
            activity_data,
            strings,
            avail_width=avail_val_width,
            unicode_ok=use_unicode,
        )
        if activity_data is not None
        else ""
    )
    for label, value in rows:
        if label == strings["activity"] and activity_data is not None:
            if not activity_text:
                continue
            value = activity_text
        if (
            is_compact
            and _has_snapshot(current)
            and label == strings["burn"]
            and burn_text
            and spike_badge
            and _display_width(value) > avail_val_width
        ):
            lines.append(_truncate_line(f"{_pad_right(label, label_width)}: {burn_text}", cols))
            lines.append(_truncate_line(f"{' ' * (label_width + 2)}{spike_badge}", cols))
            continue
        if label:
            row_text = f"{_pad_right(label, label_width)}: {value}"
        else:
            row_text = f"{' ' * (label_width + 2)}{value}"
        lines.append(_truncate_line(row_text, cols))

    lines.append(heavy_rule)
    return "\n".join(lines)


def _build_demo_hourly_tokens(tokens: int, current_hour: int) -> list:
    """Distribute synthetic demo tokens across 24 hourly buckets summing to ``tokens``."""
    safe_hour = max(0, min(MAX_HOURLY_BUCKETS - 1, int(current_hour)))
    weights = [
        _DEMO_HOURLY_WEIGHTS[h] if h <= safe_hour else 0
        for h in range(MAX_HOURLY_BUCKETS)
    ]
    total_weight = sum(weights)
    if total_weight <= 0 or tokens <= 0:
        return [0] * MAX_HOURLY_BUCKETS
    hourly = [int(tokens * w // total_weight) for w in weights]
    hourly[safe_hour] += max(0, tokens - sum(hourly))
    return hourly


def _build_demo_snapshot(step: int, interval: float, sources=None) -> dict:
    """Build an offline synthetic snapshot for ``--demo`` mode."""
    base_dt = datetime(2026, 1, 15, 10, 0, 0, tzinfo=timezone.utc)
    elapsed = step * interval
    cur_dt = base_dt + timedelta(seconds=elapsed)
    selected = [name for name in (sources or ()) if name and name != "auto"]
    monthly_limit = 100.0
    if selected:
        from . import alerts, demo as demo_mod, sources as source_reg

        records = demo_mod.generate_records(
            now=cur_dt.date(),
            days=1,
            sources=selected,
        )
        rates = alerts._rate_table()
        raw_total = sum(int(r.get("total", 0)) for r in records)
        tokens = raw_total + int(step * 950)
        input_tokens = sum(int(r.get("input", 0)) for r in records)
        cache_read_tokens = sum(int(r.get("cache_read", 0)) for r in records)
        cache_write_tokens = sum(int(r.get("cache_write", 0)) for r in records)
        cost_dec = sum((alerts._record_cost(r, rates) for r in records), Decimal("0"))
        cost_usd = round(float(cost_dec) + step * 0.012, 4)
        month_spent = round(cost_usd * 14.0, 2)
        by_src = {}
        for rec in records:
            src_name = rec.get("source") or "unknown"
            by_src[src_name] = by_src.get(src_name, 0) + int(rec.get("total", 0))
        top_src = max(by_src, key=by_src.get) if by_src else selected[0]
        src_entry = source_reg.BY_NAME.get(top_src)
        top_label = src_entry.label if src_entry is not None else top_src
        top_share = round(by_src[top_src] / max(1, raw_total), 2) if by_src else 1.0
    else:
        tokens = 128400 + int(step * 950)
        cost_usd = round(1.62 + step * 0.012, 4)
        month_spent = round(42.50 + step * 0.012, 2)
        input_tokens = int(tokens * 0.10)
        cache_write_tokens = int(tokens * 0.04)
        cache_read_tokens = int(tokens * 0.76)
        top_src = "claude_code"
        top_label = "Claude Code"
        top_share = 0.68
    hourly_tokens = _build_demo_hourly_tokens(tokens, cur_dt.hour)
    return {
        "has_snapshot": True,
        "demo": True,
        "day": cur_dt.strftime("%Y-%m-%d"),
        "timezone": "UTC",
        "cost_usd": cost_usd,
        "month_cost_usd": month_spent,
        "tokens": tokens,
        "input_tokens": input_tokens,
        "cache_read_tokens": cache_read_tokens,
        "cache_write_tokens": cache_write_tokens,
        "hourly_tokens": hourly_tokens,
        "top_source": top_src,
        "top_source_label": top_label,
        "top_share": top_share,
        "unpriced_share": 0.0,
        "delta_pct": 12.5,
        "baseline_days": 7,
        "generated_at": cur_dt.isoformat(),
        "budget": {
            "monthly_usd": monthly_limit,
            "month_spent_usd": month_spent,
            "month_percent": round(month_spent / monthly_limit * 100.0, 1),
            "daily_usd": None,
            "today_spent_usd": cost_usd,
            "daily_percent": None,
            "warn_percent": 80.0,
            "warn": False,
        },
    }


def _poll_snapshot(port: int, *, demo: bool, step: int, interval: float, sources=None):
    """Fetch a live snapshot from loopback or generate a synthetic demo one.

    Returns ``(snapshot_dict, ok_bool)``.
    """
    if demo:
        return _build_demo_snapshot(step, interval, sources=sources), True
    try:
        fn = globals().get("fetch_line") or __getattr__("fetch_line")
        data, err = fn(port=port)
    except Exception as exc:  # pragma: no cover - defensive guard
        return {"has_snapshot": False, "error": type(exc).__name__}, False
    if err or not _has_snapshot(data):
        return {"has_snapshot": False, "error": err or "no_snapshot"}, False
    return data, True


def _is_tty(stream) -> bool:
    """Return True if stream is an interactive TTY."""
    isatty = getattr(stream, "isatty", None)
    if not callable(isatty):
        return False
    try:
        return bool(isatty())
    except Exception:
        return False


def _terminal_width() -> int:
    """Return current terminal column width without importing shutil."""
    raw_cols = os.environ.get("COLUMNS")
    if raw_cols:
        try:
            cols = int(raw_cols)
            if cols > 0:
                return max(MIN_WIDTH, cols)
        except ValueError:
            pass
    try:
        stream = sys.__stdout__
        if stream is not None:
            cols = os.get_terminal_size(stream.fileno()).columns
            if cols > 0:
                return max(MIN_WIDTH, int(cols))
    except (AttributeError, ValueError, OSError):
        pass
    return DEFAULT_WIDTH


def _safe_write(stream, text: str) -> None:
    """Write text safely, replacing unencodable characters on non-UTF-8 streams."""
    try:
        stream.write(text)
    except UnicodeEncodeError:
        encoding = getattr(stream, "encoding", None) or "ascii"
        safe = text.encode(encoding, errors="replace").decode(encoding, errors="replace")
        stream.write(safe)


def _safe_write_json(stream, payload) -> None:
    """Write strict single-line JSON, falling back to ASCII escapes on narrow pipes."""
    text = json.dumps(payload, ensure_ascii=False, allow_nan=False) + "\n"
    try:
        stream.write(text)
    except UnicodeEncodeError:
        ascii_text = json.dumps(payload, ensure_ascii=True, allow_nan=False) + "\n"
        stream.write(ascii_text)


def _resolve_summary_budget_usd(
    snapshots,
    *,
    budget_cfg=None,
    no_budget: bool = False,
    alert_usd=None,
):
    """Resolve a validated positive daily budget USD limit for window summaries."""
    if not no_budget:
        if isinstance(budget_cfg, dict):
            val = _summary_valid_budget_usd(budget_cfg.get("daily_usd"))
            if val is not None:
                return val
        for snap in reversed(snapshots):
            if isinstance(snap, dict):
                snap_budget = snap.get("budget")
                if isinstance(snap_budget, dict):
                    val = _summary_valid_budget_usd(snap_budget.get("daily_usd"))
                    if val is not None:
                        return val
    if alert_usd is not None:
        return _summary_valid_budget_usd(alert_usd)
    return None


def _emit_watch_summary(
    stream,
    snapshots,
    *,
    lang: str,
    budget_cfg=None,
    no_budget: bool = False,
    alert_usd=None,
    json_output: bool = False,
    markdown: bool = False,
    leading_blank: bool = False,
) -> None:
    """Build and write the session summary in JSON, Markdown, or plain text."""
    budget_usd = _resolve_summary_budget_usd(
        snapshots,
        budget_cfg=budget_cfg,
        no_budget=no_budget,
        alert_usd=alert_usd,
    )
    summary_obj = summarize_watch_window(snapshots, budget_usd=budget_usd)
    if json_output:
        _safe_write_json(stream, summary_obj)
    elif markdown:
        md = render_watch_summary_markdown(summary_obj, lang=lang)
        _safe_write(stream, md if md.endswith("\n") else md + "\n")
    else:
        plain = format_watch_summary_terminal(summary_obj, lang=lang)
        prefix = "\n" if leading_blank else ""
        _safe_write(stream, prefix + plain + "\n")
    stream.flush()


def _enable_windows_ansi() -> None:
    """Best-effort enable ANSI escape processing on Windows consoles."""
    if os.name != "nt":
        return
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32
        handle = kernel32.GetStdHandle(-11)  # STD_OUTPUT_HANDLE
        mode = ctypes.c_uint32()
        if kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            kernel32.SetConsoleMode(handle, mode.value | 0x0004)
    except Exception:
        pass


def _wait_or_quit_windows(seconds: float) -> bool:
    """Sleep up to ``seconds`` on Windows; return True if user requested quit."""
    try:
        import msvcrt
    except ImportError:
        time.sleep(seconds)
        return False
    deadline = time.monotonic() + seconds
    while True:
        while msvcrt.kbhit():
            ch = msvcrt.getwch()
            if ch in ("q", "Q", "\x03"):
                return True
        remaining = deadline - time.monotonic()
        if remaining <= 0.0:
            return False
        time.sleep(min(0.05, remaining))


def _wait_or_quit_posix(seconds: float, stdin_fd) -> bool:
    """Sleep up to ``seconds`` on POSIX; return True if user requested quit."""
    if stdin_fd is None:
        time.sleep(seconds)
        return False
    import select

    deadline = time.monotonic() + seconds
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0.0:
            return False
        try:
            ready, _, _ = select.select([stdin_fd], [], [], remaining)
        except (OSError, ValueError):
            time.sleep(remaining)
            return False
        if ready:
            try:
                data = os.read(stdin_fd, 1)
            except OSError:
                return False
            if not data or data in (b"q", b"Q", b"\x03"):
                return True


def _run_live_tty(
    port: int,
    interval: float,
    lang: str,
    demo: bool,
    *,
    no_budget: bool = False,
    alert_usd=None,
    alert_tokens=None,
    bell: bool = False,
    compact: bool = False,
    quiet: bool = False,
    no_sparkline: bool = False,
    export_snapshot=None,
    max_ticks=None,
    summary: bool = False,
    sources=None,
) -> int:
    """Run the interactive alternate-screen watch loop on a TTY."""
    _enable_windows_ansi()
    stdout = sys.stdout
    stdin = sys.stdin
    strings = _strings_for(lang, compact=compact)
    bell_tracker = _BellTracker(bell)

    stdin_fd = None
    old_termios = None
    import signal
    import threading

    handlers = {}
    previous = None
    step = 0
    collected = []
    last_budget_cfg = None
    emit_summary_on_exit = False

    def terminate(signum, _frame):
        raise SystemExit(128 + signum)

    try:
        if os.name != "nt" and _is_tty(stdin):
            import termios
            import tty

            if threading.current_thread() is threading.main_thread():
                for sig in (signal.SIGTERM, signal.SIGHUP):
                    if signal.getsignal(sig) == signal.SIG_DFL:
                        handlers[sig] = signal.signal(sig, terminate)
            stdin_fd = stdin.fileno()
            old_termios = termios.tcgetattr(stdin_fd)
            tty.setcbreak(stdin_fd)
        stdout.write(_ALT_SCREEN_ENTER)
        stdout.flush()
        while True:
            current, ok = _poll_snapshot(
                port,
                demo=demo,
                step=step,
                interval=interval,
                sources=sources,
            )
            step += 1

            budget_cfg = None
            if not demo and not no_budget:
                budget_cfg = _load_readonly_budget_config()
            if summary:
                collected.append(current)
                last_budget_cfg = budget_cfg

            alert_state = _evaluate_alert(current, alert_usd, alert_tokens)
            bell_prefix = "\a" if bell_tracker.update(alert_state["triggered"], ok=ok) else ""

            raw_cols = _terminal_width()
            cols = min(raw_cols, COMPACT_WIDTH) if compact else raw_cols
            unicode_ok = _stream_supports_unicode_sparkline(
                stdout, lang=lang, compact=compact
            )
            frame = render_frame(
                current,
                previous if ok else None,
                width=cols,
                lang=lang,
                budget_cfg=budget_cfg,
                no_budget=no_budget,
                alert_usd=alert_usd,
                alert_tokens=alert_tokens,
                compact=compact,
                no_sparkline=no_sparkline,
                unicode_ok=unicode_ok,
            )
            if export_snapshot is not None:
                payload = build_payload(
                    current,
                    previous if ok else None,
                    budget_cfg=budget_cfg,
                    no_budget=no_budget,
                    alert_usd=alert_usd,
                    alert_tokens=alert_tokens,
                    no_sparkline=no_sparkline,
                )
                try:
                    _export_snapshot_file(export_snapshot, payload, lang=lang)
                except _ExportPathError:
                    _safe_write(sys.stderr, strings["err_export_path"] + "\n")
                    return 2
                except (OSError, ValueError):
                    _safe_write(sys.stderr, strings["err_export_write"] + "\n")
                    return 1
            should_emit = (not quiet) or _has_quiet_alert(
                current,
                budget_cfg=budget_cfg,
                no_budget=no_budget,
                alert_usd=alert_usd,
                alert_tokens=alert_tokens,
                alert_state=alert_state,
            )
            previous = current if ok else None
            if should_emit:
                footer = _truncate_line(strings["quit_hint"], cols)
                _safe_write(stdout, bell_prefix + _SCREEN_HOME_CLEAR + frame + "\n" + footer + "\n")
                stdout.flush()

            if max_ticks is not None and step >= max_ticks:
                emit_summary_on_exit = summary
                return 0
            if os.name == "nt":
                should_quit = _wait_or_quit_windows(interval)
            else:
                should_quit = _wait_or_quit_posix(interval, stdin_fd)
            if should_quit:
                emit_summary_on_exit = summary
                return 0
    except KeyboardInterrupt:
        emit_summary_on_exit = summary
        return 0
    finally:
        try:
            stdout.write(_ALT_SCREEN_EXIT)
            stdout.flush()
        except Exception:
            pass
        if old_termios is not None and stdin_fd is not None:
            try:
                import termios

                termios.tcsetattr(stdin_fd, termios.TCSANOW, old_termios)
            except Exception:
                pass
        for sig, handler in handlers.items():
            signal.signal(sig, handler)
        if emit_summary_on_exit:
            try:
                _emit_watch_summary(
                    stdout,
                    collected,
                    lang=lang,
                    budget_cfg=last_budget_cfg,
                    no_budget=no_budget,
                    alert_usd=alert_usd,
                )
            except BrokenPipeError:
                pass


def _run_poll_plain(
    port: int,
    interval: float,
    lang: str,
    demo: bool,
    *,
    interactive: bool = False,
    no_budget: bool = False,
    alert_usd=None,
    alert_tokens=None,
    bell: bool = False,
    compact: bool = False,
    quiet: bool = False,
    no_sparkline: bool = False,
    export_snapshot=None,
    oneline: bool = False,
    max_ticks=None,
    summary: bool = False,
    markdown: bool = False,
    json_output: bool = False,
    sources=None,
) -> int:
    """Poll without alternate screen, printing one plain frame per tick.

    Runs exactly ``max_ticks`` samples when set (no sleep after the last one)
    or until interrupted. Returns ``0`` on graceful completion.
    """
    strings = _strings_for(lang, compact=compact)
    bell_tracker = _BellTracker(bell)
    previous = None
    tick = 0
    collected = []
    last_budget_cfg = None
    emitted_any = False
    summary_only = bool(summary and (json_output or markdown))
    try:
        while max_ticks is None or tick < max_ticks:
            current, ok = _poll_snapshot(
                port,
                demo=demo,
                step=tick,
                interval=interval,
                sources=sources,
            )
            tick += 1

            budget_cfg = None
            if not demo and not no_budget:
                budget_cfg = _load_readonly_budget_config()
            if summary:
                collected.append(current)
                last_budget_cfg = budget_cfg

            if export_snapshot is not None:
                payload = build_payload(
                    current,
                    previous if ok else None,
                    budget_cfg=budget_cfg,
                    no_budget=no_budget,
                    alert_usd=alert_usd,
                    alert_tokens=alert_tokens,
                    no_sparkline=no_sparkline,
                )
                try:
                    _export_snapshot_file(export_snapshot, payload, lang=lang)
                except _ExportPathError:
                    _safe_write(sys.stderr, strings["err_export_path"] + "\n")
                    return 2
                except (OSError, ValueError):
                    _safe_write(sys.stderr, strings["err_export_write"] + "\n")
                    return 1

            alert_state = _evaluate_alert(current, alert_usd, alert_tokens)
            bell_prefix = "\a" if bell_tracker.update(alert_state["triggered"], ok=ok) else ""
            should_emit = (not summary_only) and (
                (not quiet) or _has_quiet_alert(
                    current,
                    budget_cfg=budget_cfg,
                    no_budget=no_budget,
                    alert_usd=alert_usd,
                    alert_tokens=alert_tokens,
                    alert_state=alert_state,
                )
            )
            if should_emit:
                if oneline:
                    frame = render_oneline(
                        current,
                        previous if ok else None,
                        lang=lang,
                        budget_cfg=budget_cfg,
                        no_budget=no_budget,
                        alert_usd=alert_usd,
                        alert_tokens=alert_tokens,
                    )
                else:
                    raw_width = _terminal_width() if interactive else DEFAULT_WIDTH
                    width = min(raw_width, COMPACT_WIDTH) if compact else raw_width
                    frame = render_frame(
                        current,
                        previous if ok else None,
                        width=width,
                        lang=lang,
                        budget_cfg=budget_cfg,
                        no_budget=no_budget,
                        alert_usd=alert_usd,
                        alert_tokens=alert_tokens,
                        compact=compact,
                        no_sparkline=no_sparkline,
                        unicode_ok=_stream_supports_unicode_sparkline(
                            sys.stdout, lang=lang, compact=compact
                        ),
                    )
                _safe_write(sys.stdout, bell_prefix + frame + "\n")
                sys.stdout.flush()
                emitted_any = True
            previous = current if ok else None

            if max_ticks is not None and tick >= max_ticks:
                break
            time.sleep(interval)
    except KeyboardInterrupt:
        pass
    except BrokenPipeError:
        return 0
    if summary:
        try:
            _emit_watch_summary(
                sys.stdout,
                collected,
                lang=lang,
                budget_cfg=last_budget_cfg,
                no_budget=no_budget,
                alert_usd=alert_usd,
                json_output=json_output,
                markdown=markdown,
                leading_blank=(emitted_any and not summary_only),
            )
        except BrokenPipeError:
            return 0
    return 0


def _detect_lang_hint(argv) -> str:
    """Pre-scan argv for ``--lang`` so early validation errors stay localized."""
    hint = "en"
    i = 0
    total = len(argv)
    while i < total:
        token = argv[i]
        if token == "--":
            break
        if token == "--lang" and i + 1 < total:
            cand = argv[i + 1]
            if cand in _STRINGS:
                hint = cand
            i += 2
            continue
        if token.startswith("--lang="):
            cand = token.split("=", 1)[1]
            if cand in _STRINGS:
                hint = cand
        i += 1
    return hint


class _WatchHelpFormatter(argparse.HelpFormatter):
    """HelpFormatter using _terminal_width() so argparse avoids importing shutil."""

    def __init__(self, prog, indent_increment=2, max_help_position=24, width=None):
        if width is None:
            width = _terminal_width() - 2
        super().__init__(
            prog,
            indent_increment=indent_increment,
            max_help_position=max_help_position,
            width=width,
        )


def _build_parser() -> argparse.ArgumentParser:
    """Construct the CLI argument parser for ``tokens watch``."""
    parser = argparse.ArgumentParser(
        prog="tokens watch",
        description="Watch live /api/line snapshots from loopback tokens serve.",
        formatter_class=_WatchHelpFormatter,
    )
    parser.add_argument(
        "--port",
        type=int,
        default=DEFAULT_PORT,
        help=f"Loopback port for tokens serve (default: {DEFAULT_PORT}).",
    )
    parser.add_argument(
        "--interval",
        type=float,
        default=DEFAULT_INTERVAL,
        help=f"Refresh interval in seconds (default: {DEFAULT_INTERVAL:g}).",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="Render a single frame without entering alternate screen and exit.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Output a single machine-readable JSON snapshot and exit.",
    )
    parser.add_argument(
        "--demo",
        action="store_true",
        help="Run completely offline using synthetic demo snapshots.",
    )
    parser.add_argument(
        "--source",
        action="append",
        default=None,
        metavar="NAME",
        help="Select source for --demo snapshots (repeatable; supports all 9 sources incl. ccr).",
    )
    parser.add_argument(
        "--no-budget",
        action="store_true",
        help="Hide budget progress bar and skip reading local budget config.",
    )
    parser.add_argument(
        "--alert-usd",
        type=str,
        default=None,
        metavar="AMOUNT",
        help="Highlight alert banner when estimated daily spend >= AMOUNT USD.",
    )
    parser.add_argument(
        "--alert-tokens",
        type=str,
        default=None,
        metavar="LIMIT",
        help="Highlight alert banner when today's tokens >= LIMIT (e.g. 500k, 1.5M).",
    )
    parser.add_argument(
        "--bell",
        action="store_true",
        help="Emit a single terminal bell when --alert-usd or --alert-tokens threshold is first crossed.",
    )
    parser.add_argument(
        "--compact",
        action="store_true",
        help="Use compact 3-4 line narrow-screen HUD for sidebars/tmux panes (<60 cols).",
    )
    parser.add_argument(
        "--quiet",
        action="store_true",
        help="Suppress output unless an alert, budget warn/over, or burn spike triggers.",
    )
    parser.add_argument(
        "--oneline",
        action="store_true",
        help="Print a strictly single-line summary for tmux/status bars/CI polling.",
    )
    parser.add_argument(
        "--max-ticks",
        type=str,
        default=None,
        metavar="N",
        help="Exit 0 after exactly N polls (1-100000); not valid with --once.",
    )
    parser.add_argument(
        "--no-sparkline",
        action="store_true",
        help="Hide the activity sparkline and peak indicator.",
    )
    parser.add_argument(
        "--export-snapshot",
        type=str,
        default=None,
        metavar="PATH",
        help="Atomically write a privacy-safe JSON or Markdown (.md/.markdown) snapshot.",
    )
    parser.add_argument(
        "--summary",
        action="store_true",
        help="Print a watch-window summary when the session ends (--once, --max-ticks, or Ctrl+C).",
    )
    parser.add_argument(
        "--markdown",
        action="store_true",
        help="With --summary, output a clean GitHub Markdown summary card (cannot combine with --json).",
    )
    parser.add_argument(
        "--lang",
        choices=("en", "zh"),
        default="en",
        help="Display language: en or zh (default: en).",
    )
    return parser


def _normalize_alert_option_values(argv, known_flags) -> list:
    """Rewrite ``--alert-usd/--alert-tokens <neg-val>`` to ``--opt=<neg-val>``.

    Prevents argparse from treating non-numeric negative payloads such as
    ``-500k`` or ``-inf`` as unknown flags with a multi-line English usage
    dump instead of the single-line localized exit-2 validation error.
    """
    out = []
    i = 0
    total = len(argv)
    alert_flags = ("--alert-usd", "--alert-tokens")
    while i < total:
        token = argv[i]
        if token == "--":
            out.extend(argv[i:])
            break
        if token in alert_flags and i + 1 < total:
            nxt = argv[i + 1]
            if nxt.startswith("-") and nxt != "-" and nxt not in known_flags:
                flag_head = nxt.split("=", 1)[0]
                if flag_head not in known_flags:
                    out.append(f"{token}={nxt}")
                    i += 2
                    continue
        out.append(token)
        i += 1
    return out


def _normalize_legacy_abbreviations(argv) -> list:
    """Keep pre-``--oneline`` ``--o``/``--on`` abbreviations resolving to ``--once``."""
    out = []
    for idx, token in enumerate(argv):
        if token == "--":
            out.extend(argv[idx:])
            break
        out.append("--once" if token in ("--o", "--on") else token)
    return out


def _extract_max_ticks(argv, known_flags):
    """Strip ``--max-ticks`` tokens so malformed use yields localized one-line errors.

    Returns ``(remaining_argv, values, missing)`` where ``values`` lists every
    raw value supplied and ``missing`` is True when a flag lacked a value.
    """
    out = []
    values = []
    missing = False
    i = 0
    total = len(argv)
    while i < total:
        token = argv[i]
        if token == "--":
            out.extend(argv[i:])
            break
        if token == "--max-ticks":
            nxt = argv[i + 1] if i + 1 < total else None
            if nxt is None or nxt.split("=", 1)[0] in known_flags:
                missing = True
                i += 1
            else:
                values.append(nxt)
                i += 2
            continue
        if token.startswith("--max-ticks="):
            values.append(token.split("=", 1)[1])
            i += 1
            continue
        out.append(token)
        i += 1
    return out, values, missing


def run_cli(raw_argv=None) -> int:
    """Entry point for ``tokens watch`` CLI."""
    argv = list(sys.argv[1:] if raw_argv is None else raw_argv)
    if "watch" in argv:
        argv.remove("watch")

    lang_hint = _detect_lang_hint(argv)
    parser = _build_parser()
    known_flags = set(parser._option_string_actions.keys())
    argv = _normalize_legacy_abbreviations(argv)
    argv, max_tick_values, max_ticks_missing = _extract_max_ticks(argv, known_flags)
    argv = _normalize_alert_option_values(argv, known_flags)
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        code = exc.code
        return int(code) if isinstance(code, int) else (0 if code is None else 1)

    if not (1 <= args.port <= 65535):
        sys.stderr.write("error: --port must be between 1 and 65535\n")
        return 2
    if not math.isfinite(args.interval) or not 1 <= args.interval <= 3600:
        sys.stderr.write("error: --interval must be between 1 and 3600 seconds\n")
        return 2

    err_lang = args.lang if args.lang in _STRINGS else lang_hint
    selected_sources = None
    if args.source:
        from . import sources as source_reg

        if not args.demo:
            _safe_write(sys.stderr, _STRINGS[err_lang]["err_source_requires_demo"] + "\n")
            return 2
        valid_sources = set(source_reg.NAMES) | {"auto"}
        for raw_src in args.source:
            if raw_src not in valid_sources:
                _safe_write(
                    sys.stderr,
                    _STRINGS[err_lang]["err_invalid_source"].format(value=repr(raw_src)) + "\n",
                )
                return 2
        selected_sources = list(args.source)
    max_ticks = None
    if max_tick_values or max_ticks_missing:
        try:
            if max_ticks_missing or len(max_tick_values) != 1:
                raise ValueError("invalid max ticks")
            max_ticks = parse_max_ticks(max_tick_values[0])
        except ValueError:
            _safe_write(sys.stderr, _STRINGS[err_lang]["err_max_ticks"] + "\n")
            return 2
        if args.once:
            _safe_write(sys.stderr, _STRINGS[err_lang]["err_max_ticks_once"] + "\n")
            return 2
    if args.oneline and (args.json or args.compact):
        _safe_write(sys.stderr, _STRINGS[err_lang]["err_oneline_conflict"] + "\n")
        return 2
    if args.compact and args.json:
        _safe_write(sys.stderr, _STRINGS[err_lang]["err_compact_conflict"] + "\n")
        return 2
    if args.markdown and not args.summary:
        _safe_write(sys.stderr, _STRINGS[err_lang]["err_markdown_requires_summary"] + "\n")
        return 2
    if args.markdown and args.json:
        _safe_write(sys.stderr, _STRINGS[err_lang]["err_markdown_json_conflict"] + "\n")
        return 2

    alert_usd = None
    if args.alert_usd is not None:
        try:
            alert_usd = parse_alert_usd(args.alert_usd)
        except ValueError:
            err_lang = args.lang if args.lang in _STRINGS else lang_hint
            _safe_write(sys.stderr, _STRINGS[err_lang]["err_alert_usd"] + "\n")
            return 2

    alert_tokens = None
    if args.alert_tokens is not None:
        try:
            alert_tokens = parse_alert_tokens(args.alert_tokens)
        except ValueError:
            err_lang = args.lang if args.lang in _STRINGS else lang_hint
            _safe_write(sys.stderr, _STRINGS[err_lang]["err_alert_tokens"] + "\n")
            return 2

    export_snapshot = None
    if args.export_snapshot is not None:
        try:
            export_snapshot = validate_export_snapshot_path(args.export_snapshot)
        except _ExportPathError:
            err_lang = args.lang if args.lang in _STRINGS else lang_hint
            _safe_write(sys.stderr, _STRINGS[err_lang]["err_export_path"] + "\n")
            return 2

    interactive = _is_tty(sys.stdout) and _is_tty(sys.stdin)
    single_shot_json = args.json and not (args.summary and max_ticks is not None)
    if single_shot_json or args.once or (not interactive and max_ticks is None):
        current, ok = _poll_snapshot(
            args.port,
            demo=args.demo,
            step=0,
            interval=args.interval,
            sources=selected_sources,
        )
        budget_cfg = None
        if not args.demo and not args.no_budget:
            budget_cfg = _load_readonly_budget_config()

        payload = None
        if export_snapshot is not None or (args.json and not args.summary):
            payload = build_payload(
                current,
                None,
                budget_cfg=budget_cfg,
                no_budget=args.no_budget,
                alert_usd=alert_usd,
                alert_tokens=alert_tokens,
                no_sparkline=args.no_sparkline,
            )

        if export_snapshot is not None:
            try:
                _export_snapshot_file(export_snapshot, payload, lang=args.lang)
            except _ExportPathError:
                err_lang = args.lang if args.lang in _STRINGS else lang_hint
                _safe_write(sys.stderr, _STRINGS[err_lang]["err_export_path"] + "\n")
                return 2
            except (OSError, ValueError):
                err_lang = args.lang if args.lang in _STRINGS else lang_hint
                _safe_write(sys.stderr, _STRINGS[err_lang]["err_export_write"] + "\n")
                return 1

        if args.json:
            if args.summary:
                _emit_watch_summary(
                    sys.stdout,
                    [current],
                    lang=args.lang,
                    budget_cfg=budget_cfg,
                    no_budget=args.no_budget,
                    alert_usd=alert_usd,
                    json_output=True,
                )
                return 0 if ok else 1
            if not args.quiet or _has_quiet_alert(
                current,
                budget_cfg=budget_cfg,
                no_budget=args.no_budget,
                alert_usd=alert_usd,
                alert_tokens=alert_tokens,
                resolved_budget=payload.get("budget") if payload else None,
                anomaly=payload.get("anomaly") if payload else None,
            ):
                _safe_write_json(sys.stdout, payload)
                sys.stdout.flush()
            return 0 if ok else 1

        if args.summary and args.markdown:
            _emit_watch_summary(
                sys.stdout,
                [current],
                lang=args.lang,
                budget_cfg=budget_cfg,
                no_budget=args.no_budget,
                alert_usd=alert_usd,
                markdown=True,
            )
            return 0 if ok else 1

        alert_state = _evaluate_alert(current, alert_usd, alert_tokens)
        if args.quiet and not _has_quiet_alert(
            current,
            budget_cfg=budget_cfg,
            no_budget=args.no_budget,
            alert_usd=alert_usd,
            alert_tokens=alert_tokens,
            alert_state=alert_state,
            resolved_budget=payload.get("budget") if payload else None,
            anomaly=payload.get("anomaly") if payload else None,
        ):
            if args.summary:
                _emit_watch_summary(
                    sys.stdout,
                    [current],
                    lang=args.lang,
                    budget_cfg=budget_cfg,
                    no_budget=args.no_budget,
                    alert_usd=alert_usd,
                )
            return 0 if ok else 1

        bell_prefix = "\a" if (args.bell and ok and alert_state["triggered"]) else ""
        if args.oneline:
            line = render_oneline(
                current,
                None,
                lang=args.lang,
                budget_cfg=budget_cfg,
                no_budget=args.no_budget,
                alert_usd=alert_usd,
                alert_tokens=alert_tokens,
            )
            _safe_write(sys.stdout, bell_prefix + line + "\n")
            sys.stdout.flush()
            if args.summary:
                _emit_watch_summary(
                    sys.stdout,
                    [current],
                    lang=args.lang,
                    budget_cfg=budget_cfg,
                    no_budget=args.no_budget,
                    alert_usd=alert_usd,
                    leading_blank=True,
                )
            return 0 if ok else 1

        raw_width = _terminal_width() if interactive else DEFAULT_WIDTH
        width = min(raw_width, COMPACT_WIDTH) if args.compact else raw_width
        unicode_ok = _stream_supports_unicode_sparkline(
            sys.stdout, lang=args.lang, compact=args.compact
        )
        frame = render_frame(
            current,
            None,
            width=width,
            lang=args.lang,
            budget_cfg=budget_cfg,
            no_budget=args.no_budget,
            alert_usd=alert_usd,
            alert_tokens=alert_tokens,
            compact=args.compact,
            no_sparkline=args.no_sparkline,
            unicode_ok=unicode_ok,
        )
        _safe_write(sys.stdout, bell_prefix + frame + "\n")
        sys.stdout.flush()
        if args.summary:
            _emit_watch_summary(
                sys.stdout,
                [current],
                lang=args.lang,
                budget_cfg=budget_cfg,
                no_budget=args.no_budget,
                alert_usd=alert_usd,
                leading_blank=True,
            )
        return 0 if ok else 1

    if args.oneline or args.quiet or (args.summary and (args.json or args.markdown)) or not interactive:
        return _run_poll_plain(
            port=args.port,
            interval=args.interval,
            lang=args.lang,
            demo=args.demo,
            interactive=interactive,
            no_budget=args.no_budget,
            alert_usd=alert_usd,
            alert_tokens=alert_tokens,
            bell=args.bell,
            compact=args.compact,
            quiet=args.quiet,
            no_sparkline=args.no_sparkline,
            export_snapshot=export_snapshot,
            oneline=args.oneline,
            max_ticks=max_ticks,
            summary=args.summary,
            markdown=args.markdown,
            json_output=args.json,
            sources=selected_sources,
        )

    return _run_live_tty(
        port=args.port,
        interval=args.interval,
        lang=args.lang,
        demo=args.demo,
        no_budget=args.no_budget,
        alert_usd=alert_usd,
        alert_tokens=alert_tokens,
        bell=args.bell,
        compact=args.compact,
        quiet=args.quiet,
        no_sparkline=args.no_sparkline,
        export_snapshot=export_snapshot,
        max_ticks=max_ticks,
        summary=args.summary,
        sources=selected_sources,
    )


WATCH_WINDOW_SUMMARY_SCHEMA = "tokens.watch_window_summary.v1"
_SUMMARY_MAX_SERIES = 24
_SUMMARY_MAX_TOKENS = 10**15
_SUMMARY_MAX_TOKENS_PER_HR = 1e15
_SUMMARY_MAX_USD_PER_HR = 1e12
_SUMMARY_SPARKLINE_ASCII = "._-=+*#"
_SUMMARY_MISSING_EN = "-"
_SUMMARY_MISSING_ZH = "\u2014"

_SUMMARY_ANSI_CHARSET_RE = re.compile(r"\x1b[()*+][ -~]?")
_SUMMARY_ANSI_CSI_RE = re.compile(r"(?:\x1b\[|\x9b)[0-?]*[ -/]*[@-~]?")
_SUMMARY_ANSI_OSC_RE = re.compile(r"(?:\x1b\]|\x9d)[^\x07\x1b\x9c]*(?:\x07|\x1b\\|\x9c|$)")
_SUMMARY_ANSI_DCS_RE = re.compile(
    r"(?:\x1b[PX^_]|\x90|\x98|\x9e|\x9f)[^\x1b\x9c]*(?:\x1b\\|\x9c|$)"
)
_SUMMARY_ANSI_SINGLE_ESC_RE = re.compile(r"\x1b[@-Z\\-_]")
_SUMMARY_LINE_BREAKS_RE = re.compile(r"[\r\n\t\x85\u2028\u2029]+")
_SUMMARY_HTTP_URL_RE = re.compile(r"(?i)\bhttps?://[^\s'\"<>|;,)\]`\\]+")
_SUMMARY_URL_PLACEHOLDER_RE = re.compile(r"\x00U([0-9]{1,7})\x00")
_SUMMARY_URL_USERINFO_RE = re.compile(r"(?i)^(https?://)[^/?#@\s]+@")
_SUMMARY_SENSITIVE_URL_ROOT_RE = re.compile(
    r"(?i)/(?:Users|home|root|tmp|var|private|etc|opt|usr|Library|System|mnt|media|Volumes)(?:/|$)"
)
_SUMMARY_PATH_STOP_CHARS = frozenset("'\"<>|;,]}`")
_SUMMARY_PATH_STOP_WORDS = frozenset({
    "and", "or", "with", "from", "for", "to", "in", "on", "at",
    "is", "was", "are", "were", "be", "been", "by", "of", "see", "via",
    "then", "also", "when", "where", "while", "after", "before", "because",
    "into", "onto", "about", "against", "under", "over", "between", "during",
    "without", "since", "until", "through", "not", "no", "yes", "ok",
    "done", "failed", "missing", "found", "error", "warn", "warning", "info",
    "using", "used", "check", "read", "write", "open", "close", "hit", "got",
    "has", "have", "had", "this", "that", "these", "those", "it", "its",
    "here", "there", "now", "else", "but", "if", "as", "so", "than",
})
_SUMMARY_PATH_PREFIX_STOP = re.compile(
    r"(?i)^(?:https?://|file:|sk-|gh[pousr]_|Bearer\b|token=|api[_-]?key=|password=|secret=)"
)
_SUMMARY_PATH_EXT_RE = re.compile(r"\.[A-Za-z0-9]{1,8}\Z")
_SUMMARY_VERSION_TAG_RE = re.compile(r"^[vV][0-9]+(?:\.[0-9]+)*\Z")
_SUMMARY_DOTTED_NAME_RE = re.compile(r"^[A-Za-z0-9_-]+\.[A-Za-z0-9._-]+\Z")
_SUMMARY_PRESERVED_SLASH_RE = re.compile(
    r"(?i)^(?:"
    r"\d{4}/\d{2}/\d{2}"
    r"|and/or"
    r"|(?:openai|anthropic|google|zhipu|deepseek|meta|mistral|cohere|qwen|moonshot|xai|bedrock|azure|vertex)/[A-Za-z0-9._-]+"
    r")\Z"
)
_SUMMARY_PATH_START_RE = re.compile(
    r"(?i)"
    r"(?P<file>\bfile:[^\s'\"<>|;,)\]`]*)"
    r"|(?P<unc>\\\\[^\\/\s'\"<>|;,)\]`]+\\[^\\/\s'\"<>|;,)\]`]+(?:\\[^\s'\"<>|;,)\]`]*)?)"
    r"|(?P<uncfwd>//[^\\/\s'\"<>|;,)\]`]+/[^\\/\s'\"<>|;,)\]`]+(?:/[^\s'\"<>|;,)\]`]*)?)"
    r"|(?P<win>(?<![A-Za-z0-9])[A-Za-z]:[\\/][^\s'\"<>|;,)\]`]*)"
    r"|(?P<winroot>\\(?:Users|home|root|tmp|var|private|etc|opt|usr|Library|System|mnt|media|Volumes)(?:\\[^\s'\"<>|;,)\]`]*|\b))"
    r"|(?P<posixroot>/(?:Users|home|root|tmp|var|private|etc|opt|usr|Library|System|mnt|media|Volumes)(?:/[^\s'\"<>|;,)\]`]*|\b))"
    r"|(?P<tilde>(?<![A-Za-z0-9_~-])~[^\s/\\:'\"<>|;,)\]`~]{0,64}[\\/][^\s'\"<>|;,)\]`]*)"
    r"|(?P<posixmulti>(?<![A-Za-z0-9_.\-:])/(?:[^\s/'\"<>|;,)\]`]+/)+[^\s'\"<>|;,)\]`]*)"
)
_SUMMARY_LEFT_PREFIX_CHARS = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_.:-"
)

_SUMMARY_TREND_EN = {"up": "up", "down": "down", "flat": "flat"}
_SUMMARY_TREND_ZH = {"up": "\u4e0a\u5347", "down": "\u4e0b\u964d", "flat": "\u6301\u5e73"}


def _summary_safe_int_tokens(value):
    """Parse a finite non-negative non-bool token count up to ``_SUMMARY_MAX_TOKENS``."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        if 0 <= value <= _SUMMARY_MAX_TOKENS:
            return value
        return None
    if isinstance(value, Decimal):
        if not value.is_finite() or value < 0 or value > _SUMMARY_MAX_TOKENS:
            return None
        try:
            return int(value.to_integral_value())
        except (OverflowError, ValueError, InvalidOperation):
            return None
    if isinstance(value, float):
        if not math.isfinite(value) or value < 0.0 or value > float(_SUMMARY_MAX_TOKENS):
            return None
        try:
            return int(round(value))
        except (OverflowError, ValueError):
            return None
    return None


def _summary_safe_decimal_cost(value):
    """Parse a finite non-negative non-bool USD cost as ``Decimal``, else ``None``."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, Decimal):
        if not value.is_finite() or value < 0:
            return None
        val_f = _decimal_to_float(value)
        if val_f is None or val_f < 0.0:
            return None
        return Decimal("0") if value == 0 else value
    if isinstance(value, int):
        if value < 0 or value > 10**18:
            return None
        return Decimal(value)
    if isinstance(value, float):
        if not math.isfinite(value) or value < 0.0:
            return None
        if value == 0.0:
            return Decimal("0")
        try:
            dec = Decimal(str(value))
        except InvalidOperation:
            return None
        return dec if dec.is_finite() and dec >= 0 else None
    return None


def _summary_is_positive_unpriced(value) -> bool:
    """Return True if ``value`` represents a strictly positive unpriced count/share."""
    if isinstance(value, bool) or value is None:
        return False
    if isinstance(value, int):
        return value > 0
    if isinstance(value, Decimal):
        return value.is_finite() and value > 0
    if isinstance(value, float):
        return math.isfinite(value) and value > 0.0
    return False


def _summary_parse_epoch(value):
    """Convert an epoch number or ISO-8601 string to a finite float epoch seconds."""
    parsed = _parse_timestamp(value)
    if parsed is None:
        return None
    if parsed[0] == "epoch":
        return _no_neg_zero(parsed[1])
    dt_obj = parsed[1]
    if dt_obj.tzinfo is None:
        dt_obj = dt_obj.replace(tzinfo=timezone.utc)
    try:
        epoch = dt_obj.timestamp()
    except (OverflowError, OSError, ValueError):
        return None
    if not math.isfinite(epoch):
        return None
    return _no_neg_zero(epoch)


def _summary_extract_sources_fallback(sources):
    """Aggregate (tokens, cost_dec, has_unpriced) from a snapshot ``sources`` field."""
    items = []
    if isinstance(sources, dict):
        items = list(sources.values())
    elif isinstance(sources, (list, tuple)):
        items = list(sources)
    else:
        return None, None, False

    total_tokens = 0
    has_tokens = False
    total_cost = Decimal("0")
    has_cost = False
    has_unpriced = False
    for entry in items:
        if not isinstance(entry, dict):
            continue
        tok = _summary_safe_int_tokens(entry.get("tokens"))
        if tok is not None:
            has_tokens = True
            total_tokens = min(_SUMMARY_MAX_TOKENS, total_tokens + tok)
        cost = _summary_safe_decimal_cost(entry.get("cost_usd"))
        if cost is not None:
            has_cost = True
            total_cost += cost
        if _summary_is_positive_unpriced(entry.get("unpriced_tokens")) or (
            _summary_is_positive_unpriced(entry.get("unpriced_share"))
        ):
            has_unpriced = True
    return (
        total_tokens if has_tokens else None,
        total_cost if has_cost else None,
        has_unpriced,
    )


def _summary_extract_hourly_tokens_sum(raw_series):
    """Sum valid non-negative hourly bucket values as a fallback token count."""
    if not isinstance(raw_series, (list, tuple)) or not raw_series:
        return None
    total = 0
    valid = 0
    for item in raw_series:
        raw_val = None
        if isinstance(item, dict):
            for key in ("tokens", "value", "total", "count"):
                if key in item:
                    raw_val = item.get(key)
                    break
        else:
            raw_val = item
        tok = _summary_safe_int_tokens(raw_val)
        if tok is not None:
            valid += 1
            total = min(_SUMMARY_MAX_TOKENS, total + tok)
    return total if valid > 0 else None


def _summary_extract_sample(raw_item, orig_idx: int):
    """Extract normalized metrics from a single snapshot dict, or return ``None``."""
    if not isinstance(raw_item, dict):
        return None
    if raw_item.get("has_snapshot") is False:
        return None

    today_obj = raw_item.get("today")
    totals_obj = raw_item.get("totals")
    containers = [raw_item]
    if isinstance(today_obj, dict):
        containers.append(today_obj)
    if isinstance(totals_obj, dict):
        containers.append(totals_obj)

    tokens = None
    for box in containers:
        if "tokens" in box:
            cand = _summary_safe_int_tokens(box.get("tokens"))
            if cand is not None:
                tokens = cand
                break

    cost_dec = None
    for box in containers:
        if "cost_usd" in box:
            cand = _summary_safe_decimal_cost(box.get("cost_usd"))
            if cand is not None:
                cost_dec = cand
                break

    has_unpriced = False
    for box in containers:
        if _summary_is_positive_unpriced(box.get("unpriced_tokens")):
            has_unpriced = True
        if _summary_is_positive_unpriced(box.get("unpriced_share")):
            has_unpriced = True

    if tokens is None or cost_dec is None:
        for box in containers:
            src_tok, src_cost, src_unpr = _summary_extract_sources_fallback(box.get("sources"))
            if src_unpr:
                has_unpriced = True
            if tokens is None and src_tok is not None:
                tokens = src_tok
            if cost_dec is None and src_cost is not None:
                cost_dec = src_cost
            if tokens is not None and cost_dec is not None:
                break

    if tokens is None:
        for box in containers:
            for key in ("hourly_tokens", "hourly", "activity_hourly"):
                hsum = _summary_extract_hourly_tokens_sum(box.get(key))
                if hsum is not None:
                    tokens = hsum
                    break
            if tokens is not None:
                break

    if tokens is None and cost_dec is None:
        return None

    if cost_dec is None:
        has_unpriced = True

    epoch = None
    for box in containers:
        for key in ("captured_at", "generated_at", "ts", "timestamp"):
            if key in box:
                cand_epoch = _summary_parse_epoch(box.get(key))
                if cand_epoch is not None:
                    epoch = cand_epoch
                    break
        if epoch is not None:
            break

    return {
        "raw": raw_item,
        "orig_idx": orig_idx,
        "epoch": epoch,
        "tokens": tokens,
        "cost_dec": cost_dec,
        "has_unpriced": has_unpriced,
    }


def _summary_decimal_to_rounded_float(value, ndigits: int = 6):
    """Convert a finite non-negative Decimal to a rounded float without ``-0.0``."""
    val = _decimal_to_float(value)
    if val is None or val < 0.0:
        return None
    return _no_neg_zero(round(val, ndigits))


def _summary_rate_per_hr(delta, dt_seconds: float, *, cap: float):
    """Compute a capped finite non-negative hourly rate from ``delta`` and ``dt_seconds``."""
    if not math.isfinite(dt_seconds) or dt_seconds <= 0.0:
        return None
    try:
        delta_f = _decimal_to_float(delta) if isinstance(delta, Decimal) else float(delta)
    except (OverflowError, TypeError, ValueError):
        return None
    if delta_f is None or not math.isfinite(delta_f) or delta_f < 0.0:
        return None
    if delta_f == 0.0:
        return 0.0
    try:
        rate = (delta_f * 3600.0) / dt_seconds
    except (OverflowError, ZeroDivisionError):
        return cap
    if not math.isfinite(rate) or rate < 0.0:
        return cap
    return _no_neg_zero(min(cap, rate))


def _summary_valid_budget_usd(value):
    """Return finite positive float budget limit (rejecting bool/NaN/Inf/<=0), else None."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, Decimal):
        val = _decimal_to_float(value)
        return val if val is not None and val > 0.0 else None
    return _positive_number(value)


def _summary_normalized_snapshot(sample: dict) -> dict:
    """Build a non-mutating normalized snapshot copy for runway/trend helpers."""
    raw = sample["raw"]
    out = {"has_snapshot": True}
    if sample["tokens"] is not None:
        out["tokens"] = sample["tokens"]
    if sample["cost_dec"] is not None:
        cost_f = _decimal_to_float(sample["cost_dec"])
        if cost_f is not None:
            out["cost_usd"] = _no_neg_zero(cost_f)
    tz_val = raw.get("timezone")
    tz_name = tz_val.strip() if isinstance(tz_val, str) and tz_val.strip() else "UTC"
    out["timezone"] = tz_name

    gen_at = raw.get("generated_at")
    dt_obj = None
    if sample["epoch"] is not None:
        try:
            dt_obj = datetime.fromtimestamp(sample["epoch"], tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            dt_obj = None
    if isinstance(gen_at, str) and gen_at.strip():
        out["generated_at"] = gen_at.strip()
    elif dt_obj is not None:
        out["generated_at"] = dt_obj.isoformat()

    day_val = raw.get("day")
    if isinstance(day_val, str) and day_val.strip():
        out["day"] = day_val.strip()
    elif dt_obj is not None:
        local_dt = _to_local_dt(dt_obj, tz_name)
        out["day"] = local_dt.strftime("%Y-%m-%d")

    for key in ("hourly_tokens", "hourly", "activity_hourly"):
        if key in raw:
            out[key] = raw[key]
    return out


def _empty_watch_window_summary() -> dict:
    """Return the honest empty-window summary dict."""
    return {
        "schema": WATCH_WINDOW_SUMMARY_SCHEMA,
        "status": "no_data",
        "samples_count": 0,
        "duration_seconds": 0.0,
        "start_tokens": None,
        "end_tokens": None,
        "delta_tokens": 0,
        "start_cost_usd": None,
        "end_cost_usd": None,
        "delta_cost_usd": None,
        "peak_burn_tokens_per_hr": None,
        "avg_burn_tokens_per_hr": None,
        "peak_burn_usd_per_hr": None,
        "spike_count": 0,
        "series_tokens": [],
        "has_unpriced": False,
        "final_runway": None,
        "final_trend": None,
    }


def summarize_watch_window(snapshots, *, budget_usd=None) -> dict:
    """Summarize a sequence of watch snapshots without mutating inputs or writing files.

    Accepts real ``tokens serve`` ``/api/line`` snapshots as well as simplified
    test dicts carrying top-level or nested ``today`` / ``totals`` metrics.
    Malformed entries are skipped safely. Always returns a strict JSON-safe dict
    with no ``NaN``, ``Inf``, or ``-0.0`` values.
    """
    if snapshots is None or isinstance(snapshots, (str, bytes, bytearray, dict)):
        return _empty_watch_window_summary()

    try:
        raw_iter = iter(snapshots)
    except TypeError:
        return _empty_watch_window_summary()

    samples = []
    for idx, item in enumerate(raw_iter):
        sample = _summary_extract_sample(item, idx)
        if sample is not None:
            samples.append(sample)

    if not samples:
        return _empty_watch_window_summary()

    has_any_ts = any(s["epoch"] is not None for s in samples)
    if has_any_ts:
        samples.sort(
            key=lambda s: (0 if s["epoch"] is not None else 1, s["epoch"] or 0.0, s["orig_idx"])
        )

    samples_count = len(samples)
    has_unpriced = any(s["has_unpriced"] for s in samples)

    ts_values = [s["epoch"] for s in samples if s["epoch"] is not None]
    duration_seconds = 0.0
    if len(ts_values) >= 2:
        raw_dur = ts_values[-1] - ts_values[0]
        if math.isfinite(raw_dur) and raw_dur > 0.0:
            duration_seconds = _no_neg_zero(round(raw_dur, 6))

    tok_samples = [s for s in samples if s["tokens"] is not None]
    if tok_samples:
        start_tokens = int(tok_samples[0]["tokens"])
        end_tokens = int(tok_samples[-1]["tokens"])
        delta_tokens = 0
        for prev_s, cur_s in zip(tok_samples, tok_samples[1:]):
            if cur_s["tokens"] > prev_s["tokens"]:
                delta_tokens += cur_s["tokens"] - prev_s["tokens"]
        raw_series = [int(s["tokens"]) for s in tok_samples]
        if len(raw_series) > _SUMMARY_MAX_SERIES:
            series_tokens = [int(v) for v in _downsample_max(raw_series, _SUMMARY_MAX_SERIES)]
        else:
            series_tokens = raw_series
    else:
        start_tokens = None
        end_tokens = None
        delta_tokens = 0
        series_tokens = []

    cost_samples = [s for s in samples if s["cost_dec"] is not None]
    if cost_samples:
        start_cost_usd = _summary_decimal_to_rounded_float(cost_samples[0]["cost_dec"], 6)
        end_cost_usd = _summary_decimal_to_rounded_float(cost_samples[-1]["cost_dec"], 6)
        delta_cost_dec = Decimal("0")
        for prev_s, cur_s in zip(cost_samples, cost_samples[1:]):
            if cur_s["cost_dec"] > prev_s["cost_dec"]:
                delta_cost_dec += cur_s["cost_dec"] - prev_s["cost_dec"]
        delta_cost_usd = _summary_decimal_to_rounded_float(delta_cost_dec, 6)
    else:
        start_cost_usd = None
        end_cost_usd = None
        delta_cost_usd = None

    avg_burn_tokens_per_hr = None
    if len(tok_samples) >= 2:
        tok_ts = [s["epoch"] for s in tok_samples if s["epoch"] is not None]
        if len(tok_ts) >= 2:
            span = tok_ts[-1] - tok_ts[0]
            raw_avg = _summary_rate_per_hr(delta_tokens, span, cap=_SUMMARY_MAX_TOKENS_PER_HR)
            if raw_avg is not None:
                avg_burn_tokens_per_hr = _no_neg_zero(round(raw_avg, 2))

    step_tok_rates = []
    for prev_s, cur_s in zip(tok_samples, tok_samples[1:]):
        if prev_s["epoch"] is None or cur_s["epoch"] is None:
            continue
        dt_sec = cur_s["epoch"] - prev_s["epoch"]
        if not math.isfinite(dt_sec) or dt_sec <= 0.0:
            continue
        step_delta = max(0, cur_s["tokens"] - prev_s["tokens"])
        rate = _summary_rate_per_hr(step_delta, dt_sec, cap=_SUMMARY_MAX_TOKENS_PER_HR)
        if rate is not None:
            step_tok_rates.append(rate)

    peak_burn_tokens_per_hr = None
    spike_count = 0
    if step_tok_rates:
        peak_burn_tokens_per_hr = _no_neg_zero(round(max(step_tok_rates), 2))
        pos_rates = [r for r in step_tok_rates if r > 0.0]
        if len(pos_rates) >= ANOMALY_MIN_HISTORY_BUCKETS:
            try:
                med_rate = float(_median(pos_rates))
            except (OverflowError, TypeError, ValueError):
                med_rate = 0.0
            if math.isfinite(med_rate) and med_rate > 0.0:
                threshold = med_rate * ANOMALY_SPIKE_MULTIPLIER
                spike_count = sum(1 for r in pos_rates if r > threshold)

    step_usd_rates = []
    for prev_s, cur_s in zip(cost_samples, cost_samples[1:]):
        if prev_s["epoch"] is None or cur_s["epoch"] is None:
            continue
        dt_sec = cur_s["epoch"] - prev_s["epoch"]
        if not math.isfinite(dt_sec) or dt_sec <= 0.0:
            continue
        step_cost = cur_s["cost_dec"] - prev_s["cost_dec"]
        if step_cost < 0:
            step_cost = Decimal("0")
        rate = _summary_rate_per_hr(step_cost, dt_sec, cap=_SUMMARY_MAX_USD_PER_HR)
        if rate is not None:
            step_usd_rates.append(rate)

    peak_burn_usd_per_hr = (
        _no_neg_zero(round(max(step_usd_rates), 6)) if step_usd_rates else None
    )

    final_sample = samples[-1]
    prev_sample = samples[-2] if samples_count >= 2 else None

    final_runway = None
    valid_budget = _summary_valid_budget_usd(budget_usd)
    if valid_budget is not None:
        final_runway = compute_budget_runway(
            final_sample["raw"],
            budget_cfg={"daily_usd": valid_budget},
        )
        if final_runway is None:
            final_runway = compute_budget_runway(
                _summary_normalized_snapshot(final_sample),
                budget_cfg={"daily_usd": valid_budget},
            )

    final_trend = compute_burn_trend(
        final_sample["raw"],
        prev_sample["raw"] if prev_sample is not None else None,
    )
    if final_trend is None:
        norm_cur = _summary_normalized_snapshot(final_sample)
        norm_prev = (
            _summary_normalized_snapshot(prev_sample)
            if prev_sample is not None
            else None
        )
        final_trend = compute_burn_trend(norm_cur, norm_prev)

    return {
        "schema": WATCH_WINDOW_SUMMARY_SCHEMA,
        "status": "ok",
        "samples_count": samples_count,
        "duration_seconds": duration_seconds,
        "start_tokens": start_tokens,
        "end_tokens": end_tokens,
        "delta_tokens": int(delta_tokens),
        "start_cost_usd": start_cost_usd,
        "end_cost_usd": end_cost_usd,
        "delta_cost_usd": delta_cost_usd,
        "peak_burn_tokens_per_hr": peak_burn_tokens_per_hr,
        "avg_burn_tokens_per_hr": avg_burn_tokens_per_hr,
        "peak_burn_usd_per_hr": peak_burn_usd_per_hr,
        "spike_count": int(spike_count),
        "series_tokens": series_tokens,
        "has_unpriced": bool(has_unpriced),
        "final_runway": final_runway,
        "final_trend": final_trend,
    }


_SUMMARY_TERMINAL_EXT_RE = re.compile(
    r"\.(?:txt|log|json|jsonl|py|md|yml|yaml|toml|csv|xml|html|css|"
    r"pdf|xlsx|docx|pem|key|env|sh|cfg|ini|conf|db|sqlite|zip|tar|gz|bin|exe)\Z"
)


def _consume_summary_path_tail(text: str, start: int, initial_paren_depth: int = 0) -> int:
    """Consume space-separated multi-word path continuations in strictly O(N) time."""
    n = len(text)
    best_end = start
    idx = start
    plain_run = 0
    paren_depth = max(0, initial_paren_depth)
    allow_title_cont = True
    head_scan = start - 1
    while head_scan >= 0 and not text[head_scan].isspace() and text[head_scan] not in "/\\":
        head_scan -= 1
    head_leaf = text[head_scan + 1:start].rstrip(".,:")
    prev_was_js_like = head_leaf.lower().endswith((".js", ".ts"))
    prev_had_ext = bool(_SUMMARY_TERMINAL_EXT_RE.search(head_leaf))

    # Finish balanced ')' segment if initial match stopped right before it.
    if paren_depth > 0 and idx < n and text[idx] == ")":
        tok_start = idx
        while idx < n and not text[idx].isspace() and text[idx] not in _SUMMARY_PATH_STOP_CHARS:
            ch = text[idx]
            if ch == "(":
                paren_depth += 1
            elif ch == ")":
                if paren_depth > 0:
                    paren_depth -= 1
                else:
                    break
            idx += 1
        if idx > tok_start:
            best_end = idx

    while idx < n:
        ws_start = idx
        while idx < n and text[idx].isspace():
            idx += 1
        if idx == ws_start or idx >= n:
            break
        if text[idx] in _SUMMARY_PATH_STOP_CHARS:
            break
        if text[idx] == ")" and paren_depth == 0:
            break
        if text.startswith("\x00U", idx):
            break
        tok_start = idx
        tok_paren_open = 0
        tok_paren_close = 0
        while idx < n and not text[idx].isspace() and text[idx] not in _SUMMARY_PATH_STOP_CHARS:
            ch = text[idx]
            if ch == "(":
                paren_depth += 1
                tok_paren_open += 1
            elif ch == ")":
                if paren_depth > 0:
                    paren_depth -= 1
                    tok_paren_close += 1
                else:
                    break
            idx += 1
        tok = text[tok_start:idx]
        if not tok:
            break
        if _SUMMARY_PATH_PREFIX_STOP.match(tok):
            break
        if _SUMMARY_PRESERVED_SLASH_RE.match(tok):
            break
        tok_stripped = tok.rstrip(".,:")
        if prev_had_ext:
            break
        if prev_was_js_like and tok_stripped.isalpha() and len(tok_stripped) >= 2 and tok_stripped.lower() not in _SUMMARY_PATH_STOP_WORDS:
            best_end = tok_start + len(tok_stripped)
            plain_run = 0
            allow_title_cont = True
            prev_was_js_like = False
            prev_had_ext = False
            continue
        if tok_stripped.lower() in _SUMMARY_PATH_STOP_WORDS:
            # Bounded O(1) lookahead (<= 3 tokens) for connectors inside filenames like "notes with spaces.md".
            has_path_ahead = False
            look = idx
            for _ in range(3):
                while look < n and text[look].isspace():
                    look += 1
                if look >= n or text[look] in _SUMMARY_PATH_STOP_CHARS or text.startswith("\x00U", look):
                    break
                if text[look] == ")" and paren_depth == 0:
                    break
                lt_start = look
                while look < n and not text[look].isspace() and text[look] not in _SUMMARY_PATH_STOP_CHARS:
                    if text[look] == ")" and paren_depth == 0:
                        break
                    look += 1
                ltok = text[lt_start:look]
                ltok_s = ltok.rstrip(".,:")
                if not ltok or _SUMMARY_PATH_PREFIX_STOP.match(ltok) or _SUMMARY_PRESERVED_SLASH_RE.match(ltok) or ltok.endswith("."):
                    break
                if "\\" in ltok or ("/" in ltok and not _SUMMARY_PRESERVED_SLASH_RE.match(ltok_s)):
                    has_path_ahead = True
                    break
                if _SUMMARY_PATH_EXT_RE.search(ltok_s):
                    has_path_ahead = True
                    break
            if has_path_ahead and plain_run <= 4:
                plain_run += 1
                prev_was_js_like = False
                continue
            break
        if "\\" in tok or ("/" in tok and not _SUMMARY_PRESERVED_SLASH_RE.match(tok_stripped)):
            best_end = idx
            plain_run = 0
            allow_title_cont = True
            leaf = tok_stripped.rsplit("\\", 1)[-1].rsplit("/", 1)[-1]
            prev_was_js_like = leaf.lower().endswith((".js", ".ts"))
            prev_had_ext = bool(_SUMMARY_TERMINAL_EXT_RE.search(leaf))
            continue
        if _SUMMARY_PATH_EXT_RE.search(tok_stripped):
            best_end = tok_start + len(tok_stripped)
            plain_run = 0
            allow_title_cont = True
            prev_was_js_like = tok_stripped.lower().endswith((".js", ".ts"))
            prev_had_ext = bool(_SUMMARY_TERMINAL_EXT_RE.search(tok_stripped))
            continue
        if (
            tok.startswith("(")
            and tok.endswith(")")
            and tok_paren_open > 0
            and tok_paren_open == tok_paren_close
        ):
            best_end = idx
            plain_run = 0
            allow_title_cont = True
            prev_was_js_like = False
            continue
        if _SUMMARY_VERSION_TAG_RE.match(tok_stripped):
            best_end = tok_start + len(tok_stripped)
            plain_run = 0
            allow_title_cont = True
            prev_was_js_like = False
            continue
        if _SUMMARY_DOTTED_NAME_RE.match(tok_stripped):
            best_end = tok_start + len(tok_stripped)
            plain_run = 0
            allow_title_cont = True
            prev_was_js_like = tok_stripped.lower().endswith((".js", ".ts"))
            continue
        if tok.endswith("."):
            break
        if allow_title_cont and tok[0].isupper():
            best_end = idx
            plain_run = 0
            prev_was_js_like = False
            continue
        allow_title_cont = False
        prev_was_js_like = False
        plain_run += 1
        if plain_run > 6:
            break
    return best_end


def _redact_summary_local_paths(text: str) -> str:
    """Redact local filesystem paths in strictly linear time while preserving URLs/models."""
    if not text:
        return ""
    out = []
    cursor = 0
    n = len(text)
    while cursor < n:
        match = _SUMMARY_PATH_START_RE.search(text, cursor)
        if match is None:
            out.append(text[cursor:])
            break
        start = match.start()
        end = match.end()
        group = match.lastgroup
        if group == "posixroot":
            left = start
            while left > cursor and text[left - 1] in _SUMMARY_LEFT_PREFIX_CHARS:
                left -= 1
            start = left
        if group in ("file", "unc", "uncfwd", "win", "winroot", "posixroot", "tilde"):
            head_seg = text[start:end]
            init_depth = max(0, head_seg.count("(") - head_seg.count(")"))
            end = _consume_summary_path_tail(text, end, initial_paren_depth=init_depth)
        out.append(text[cursor:start])
        out.append("[redacted]")
        cursor = end
    return "".join(out)


def _sanitize_summary_core(value) -> str:
    """Strip ANSI/C1/bidi/Cf, redact local paths in O(N), and normalize whitespace."""
    if value is None or isinstance(value, bool):
        return ""
    if isinstance(value, int):
        if abs(value) >= 10**18:
            return ""
        return str(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            return ""
        return "0.0" if value == 0.0 else str(value)
    try:
        cleaned = str(value)
    except (ValueError, OverflowError):
        return ""

    # Strip 7/8-bit OSC, DCS/SOS/PM/APC, charset selection (incl. EOF), CSI (incl. EOF), single ESC.
    cleaned = _SUMMARY_ANSI_OSC_RE.sub("", cleaned)
    cleaned = _SUMMARY_ANSI_DCS_RE.sub("", cleaned)
    cleaned = _SUMMARY_ANSI_CHARSET_RE.sub("", cleaned)
    cleaned = _SUMMARY_ANSI_CSI_RE.sub("", cleaned)
    cleaned = _SUMMARY_ANSI_SINGLE_ESC_RE.sub("", cleaned)
    cleaned = cleaned.replace("\x1b", "")
    cleaned = _SUMMARY_LINE_BREAKS_RE.sub(" ", cleaned)
    cleaned = "".join(
        ch for ch in cleaned
        if unicodedata.category(ch) not in ("Cc", "Cf")
    )

    # Protect benign HTTP(S) URLs before local path redaction.
    saved_urls = []

    def _protect_url(match):
        url = match.group(0)
        if _SUMMARY_SENSITIVE_URL_ROOT_RE.search(url):
            return url
        safe_url = _SUMMARY_URL_USERINFO_RE.sub(r"\1[redacted]@", url)
        idx = len(saved_urls)
        saved_urls.append(safe_url)
        return f"\x00U{idx}\x00"

    cleaned = _SUMMARY_HTTP_URL_RE.sub(_protect_url, cleaned)
    cleaned = _redact_summary_local_paths(cleaned)
    if saved_urls:
        def _restore_url(match):
            idx = int(match.group(1))
            return saved_urls[idx] if idx < len(saved_urls) else match.group(0)

        cleaned = _SUMMARY_URL_PLACEHOLDER_RE.sub(_restore_url, cleaned)

    return " ".join(cleaned.split())


def _sanitize_summary_markdown_text(value) -> str:
    """Strip ANSI/C1/bidi/Cf, redact local paths in O(N), and escape Markdown table chars."""
    cleaned = _sanitize_summary_core(value)
    if not cleaned:
        return ""
    cleaned = cleaned.replace("\\", "\\\\")
    cleaned = cleaned.replace("|", "\\|")
    cleaned = cleaned.replace("`", "\\`")
    return cleaned


def _sanitize_summary_plain_text(value) -> str:
    """Strip ANSI/C1/bidi/Cf and redact local paths in O(N) for plain terminal output."""
    return _sanitize_summary_core(value)


def format_watch_summary_terminal(summary, *, lang: str = "en") -> str:
    """Render a compact bilingual plain-terminal watch-window summary.

    English output is strictly pure ASCII (cp1252-safe) with ``-`` for missing
    values; Chinese output uses ``—``. All displayed values use the same
    linear-time ANSI/C1/bidi/Cf stripping and local path redaction as Markdown.
    """
    is_zh = isinstance(lang, str) and lang.strip().lower().startswith("zh")
    missing = _SUMMARY_MISSING_ZH if is_zh else _SUMMARY_MISSING_EN
    title = "\u76d1\u63a7\u4f1a\u8bdd\u6458\u8981" if is_zh else "Watch Session Summary"

    if not isinstance(summary, dict):
        body = (
            "\u5f53\u524d\u7a97\u53e3\u5185\u6682\u65e0\u6709\u6548\u76d1\u63a7\u5feb\u7167\u3002"
            if is_zh
            else "No valid watch snapshots in this window."
        )
        return f"{title}\n{body}"

    samples_count = _summary_safe_int_tokens(summary.get("samples_count")) or 0
    if summary.get("status") != "ok" or samples_count <= 0:
        body = (
            "\u5f53\u524d\u7a97\u53e3\u5185\u6682\u65e0\u6709\u6548\u76d1\u63a7\u5feb\u7167\u3002"
            if is_zh
            else "No valid watch snapshots in this window."
        )
        return f"{title}\n{body}"

    dur_text = _format_summary_duration(summary.get("duration_seconds"), is_zh=is_zh)
    if is_zh:
        window_val = f"{dur_text}\uff08{samples_count:,} \u6b21\u91c7\u6837\uff09"
    else:
        sample_word = "sample" if samples_count == 1 else "samples"
        window_val = f"{dur_text} ({samples_count:,} {sample_word})"

    delta_tok_val = _format_summary_tokens(
        summary.get("delta_tokens"), prefix="+", missing=missing
    )
    avg_rate_val = _format_summary_token_rate(
        summary.get("avg_burn_tokens_per_hr"), is_zh=is_zh, missing=missing
    )
    peak_rate_val = _format_summary_token_rate(
        summary.get("peak_burn_tokens_per_hr"), is_zh=is_zh, missing=missing
    )
    if is_zh:
        rate_val = f"\u5747\u503c {avg_rate_val}\uff0c\u5cf0\u503c {peak_rate_val}"
    else:
        rate_val = f"avg {avg_rate_val}, peak {peak_rate_val}"

    has_unpriced = bool(summary.get("has_unpriced"))
    delta_cost_val = _format_summary_usd(
        summary.get("delta_cost_usd"), prefix="+", missing=missing
    )
    if has_unpriced:
        delta_cost_val = (
            f"{delta_cost_val}\uff08\u542b\u672a\u5b9a\u4ef7\uff09"
            if is_zh
            else f"{delta_cost_val} (includes unpriced)"
        )
    peak_cost_rate_val = _format_summary_usd_rate(
        summary.get("peak_burn_usd_per_hr"), is_zh=is_zh, missing=missing
    )

    spike_count = _summary_safe_int_tokens(summary.get("spike_count"))
    spike_val = f"{spike_count:,}" if spike_count is not None else "0"

    runway_raw = summary.get("final_runway")
    runway_val = (
        format_budget_runway(runway_raw, lang="zh" if is_zh else "en", compact=False)
        if isinstance(runway_raw, dict)
        else ""
    )
    if not runway_val:
        runway_val = missing

    trend_val = _format_summary_trend(
        summary.get("final_trend"), is_zh=is_zh, missing=missing
    )

    if is_zh:
        rows = [
            ("\u65f6\u957f/\u91c7\u6837", window_val),
            ("Token \u589e\u91cf", delta_tok_val),
            ("\u6d88\u8017\u901f\u7387", rate_val),
            ("\u901f\u7387\u5c16\u5cf0", spike_val),
            ("\u8d39\u7528\u589e\u91cf", delta_cost_val),
            ("\u5cf0\u503c\u8d39\u7387", peak_cost_rate_val),
            ("\u9884\u7b97\u4f59\u91cf", runway_val),
            ("\u71c3\u70e7\u8d8b\u52bf", trend_val),
        ]
    else:
        rows = [
            ("Window", window_val),
            ("Token delta", delta_tok_val),
            ("Burn rate", rate_val),
            ("Spikes", spike_val),
            ("Est. cost", delta_cost_val),
            ("Peak $/h", peak_cost_rate_val),
            ("Runway", runway_val),
            ("Trend", trend_val),
        ]

    lines = [title]
    for label, raw_val in rows:
        safe_label = _sanitize_summary_plain_text(label)
        safe_val = _sanitize_summary_plain_text(raw_val)
        if not is_zh:
            safe_label = _ensure_en_ascii(safe_label)
            safe_val = _ensure_en_ascii(safe_val)
        sep = "\uff1a" if is_zh else ": "
        lines.append(f"  {safe_label}{sep}{safe_val}")

    if has_unpriced:
        note = (
            "\u63d0\u793a\uff1a\u4f30\u7b97\u82b1\u8d39\u672a\u5305\u542b\u672a\u5b9a\u4ef7\u7528\u91cf\u3002"
            if is_zh
            else "Note: Estimated cost excludes unpriced tokens."
        )
        lines.append(note)

    out = "\n".join(lines)
    return out if is_zh else _ensure_en_ascii(out)


def _format_summary_duration(seconds, *, is_zh: bool) -> str:
    """Format duration seconds concisely without non-ASCII characters in EN."""
    val = _non_negative_number(seconds)
    if val is None or val <= 0.0:
        return "0\u79d2" if is_zh else "0s"
    total_sec = int(round(val))
    hours, rem = divmod(total_sec, 3600)
    mins, secs = divmod(rem, 60)
    if is_zh:
        if hours > 0 and mins > 0:
            return f"{hours}\u5c0f\u65f6{mins}\u5206"
        if hours > 0:
            return f"{hours}\u5c0f\u65f6"
        if mins > 0 and secs > 0:
            return f"{mins}\u5206{secs}\u79d2"
        if mins > 0:
            return f"{mins}\u5206"
        return f"{secs}\u79d2"
    if hours > 0 and mins > 0:
        return f"{hours}h {mins}m"
    if hours > 0:
        return f"{hours}h"
    if mins > 0 and secs > 0:
        return f"{mins}m {secs}s"
    if mins > 0:
        return f"{mins}m"
    return f"{secs}s"


def _format_summary_tokens(value, *, prefix: str = "", missing: str) -> str:
    """Format a safe integer token count with optional sign prefix."""
    tok = _summary_safe_int_tokens(value)
    if tok is None:
        return missing
    if tok == 0:
        return "0"
    return f"{prefix}{tok:,}"


def _format_summary_usd(value, *, prefix: str = "", missing: str) -> str:
    """Format a safe USD amount without NaN/Inf/-0.0."""
    dec = _summary_safe_decimal_cost(value)
    if dec is None:
        return missing
    val = _decimal_to_float(dec)
    if val is None:
        return missing
    if val == 0.0:
        return "$0.00"
    if 0.0 < val < 0.01:
        return f"{prefix}${val:.4f}"
    return f"{prefix}${val:,.2f}"


def _format_summary_token_rate(value, *, is_zh: bool, missing: str) -> str:
    """Format hourly token burn rate safely."""
    val = _non_negative_number(value)
    if val is None:
        return missing
    val = _no_neg_zero(val)
    unit = "tok/\u65f6" if is_zh else "tok/h"
    if val >= 100.0:
        return f"{int(round(val)):,} {unit}"
    return f"{val:,.1f} {unit}"


def _format_summary_usd_rate(value, *, is_zh: bool, missing: str) -> str:
    """Format hourly USD burn rate safely."""
    val = _non_negative_number(value)
    if val is None:
        return missing
    val = _no_neg_zero(val)
    unit = "/\u65f6" if is_zh else "/h"
    if 0.0 < val < 0.01:
        return f"${val:.4f}{unit}"
    return f"${val:,.2f}{unit}"


def _format_summary_trend(trend, *, is_zh: bool, missing: str) -> str:
    """Format ``final_trend`` dict cleanly (pure ASCII in EN)."""
    if not isinstance(trend, dict):
        return missing
    raw_dir = trend.get("direction")
    direction = _sanitize_summary_markdown_text(raw_dir).lower() if raw_dir is not None else ""
    label_map = _SUMMARY_TREND_ZH if is_zh else _SUMMARY_TREND_EN
    label = label_map.get(direction)
    if label is None:
        return missing
    delta_pct = _finite_number(trend.get("delta_pct"))
    if delta_pct is None:
        return label
    clean_pct = _no_neg_zero(round(delta_pct, 1))
    sign = "+" if clean_pct > 0.0 else ""
    if is_zh:
        return f"{label}\uff08{sign}{clean_pct:.1f}%\uff09"
    return f"{label} ({sign}{clean_pct:.1f}%)"


def _render_summary_sparkline(series, *, is_zh: bool) -> str:
    """Render up to 24 points using ASCII ``._-=+*#`` (EN) or Unicode blocks (ZH)."""
    if not isinstance(series, (list, tuple)) or not series:
        return ""
    cleaned = []
    for item in series:
        tok = _summary_safe_int_tokens(item)
        if tok is not None:
            cleaned.append(tok)
    if not cleaned:
        return ""
    if len(cleaned) > _SUMMARY_MAX_SERIES:
        cleaned = [int(v) for v in _downsample_max(cleaned, _SUMMARY_MAX_SERIES)]
    chars = SPARKLINE_UNICODE if is_zh else _SUMMARY_SPARKLINE_ASCII
    vmax = max(cleaned)
    if vmax <= 0:
        return chars[0] * len(cleaned)
    levels = len(chars) - 1
    out = []
    for val in cleaned:
        if val <= 0:
            out.append(chars[0])
            continue
        try:
            ratio = val / vmax
        except (OverflowError, ZeroDivisionError):
            ratio = 1.0
        if not math.isfinite(ratio) or ratio < 0.0:
            out.append(chars[0])
            continue
        ratio = min(1.0, ratio)
        idx = int(ratio * levels + 0.5)
        if idx == 0:
            idx = 1
        out.append(chars[min(levels, idx)])
    return "".join(out)


def _ensure_en_ascii(text: str) -> str:
    """Ensure English summary output stays strictly cp1252 / pure ASCII."""
    return text.encode("ascii", errors="replace").decode("ascii")


def render_watch_summary_markdown(summary, *, lang: str = "en") -> str:
    """Render a restrained bilingual GitHub Markdown watch-session summary card.

    Does not mutate ``summary``. English output is strictly pure ASCII
    (cp1252-safe) with sparkline palette ``._-=+*#`` and ``"-"`` for missing
    values; Chinese output supports Unicode block sparklines and ``"—"``.
    All displayed string values undergo linear-time ANSI/C1/bidi/Cf stripping,
    local path redaction, and Markdown table/code escaping.
    """
    is_zh = isinstance(lang, str) and lang.strip().lower().startswith("zh")
    missing = _SUMMARY_MISSING_ZH if is_zh else _SUMMARY_MISSING_EN
    title = "\u76d1\u63a7\u4f1a\u8bdd\u6458\u8981" if is_zh else "Watch Session Summary"

    if not isinstance(summary, dict):
        body = (
            "\u5f53\u524d\u7a97\u53e3\u5185\u6682\u65e0\u6709\u6548\u76d1\u63a7\u5feb\u7167\u3002"
            if is_zh
            else "No valid watch snapshots in this window."
        )
        return f"## {title}\n\n{body}\n"

    samples_count = _summary_safe_int_tokens(summary.get("samples_count")) or 0
    if summary.get("status") != "ok" or samples_count <= 0:
        body = (
            "\u5f53\u524d\u7a97\u53e3\u5185\u6682\u65e0\u6709\u6548\u76d1\u63a7\u5feb\u7167\u3002"
            if is_zh
            else "No valid watch snapshots in this window."
        )
        return f"## {title}\n\n{body}\n"

    dur_text = _format_summary_duration(summary.get("duration_seconds"), is_zh=is_zh)
    if is_zh:
        window_val = f"{dur_text}\uff08{samples_count:,} \u6b21\u91c7\u6837\uff09"
    else:
        sample_word = "sample" if samples_count == 1 else "samples"
        window_val = f"{dur_text} ({samples_count:,} {sample_word})"

    delta_tok_val = _format_summary_tokens(
        summary.get("delta_tokens"), prefix="+", missing=missing
    )
    avg_rate_val = _format_summary_token_rate(
        summary.get("avg_burn_tokens_per_hr"), is_zh=is_zh, missing=missing
    )
    peak_rate_val = _format_summary_token_rate(
        summary.get("peak_burn_tokens_per_hr"), is_zh=is_zh, missing=missing
    )
    if is_zh:
        rate_val = f"\u5747\u503c {avg_rate_val}\uff0c\u5cf0\u503c {peak_rate_val}"
    else:
        rate_val = f"avg {avg_rate_val}, peak {peak_rate_val}"

    has_unpriced = bool(summary.get("has_unpriced"))
    delta_cost_val = _format_summary_usd(
        summary.get("delta_cost_usd"), prefix="+", missing=missing
    )
    if has_unpriced:
        delta_cost_val = (
            f"{delta_cost_val}\uff08\u542b\u672a\u5b9a\u4ef7\uff09"
            if is_zh
            else f"{delta_cost_val} (includes unpriced)"
        )
    peak_cost_rate_val = _format_summary_usd_rate(
        summary.get("peak_burn_usd_per_hr"), is_zh=is_zh, missing=missing
    )

    spike_count = _summary_safe_int_tokens(summary.get("spike_count"))
    spike_val = f"{spike_count:,}" if spike_count is not None else "0"

    runway_raw = summary.get("final_runway")
    runway_val = (
        format_budget_runway(runway_raw, lang="zh" if is_zh else "en", compact=False)
        if isinstance(runway_raw, dict)
        else ""
    )
    if not runway_val:
        runway_val = missing

    trend_val = _format_summary_trend(
        summary.get("final_trend"), is_zh=is_zh, missing=missing
    )

    if is_zh:
        rows = [
            ("\u65f6\u957f / \u91c7\u6837", window_val),
            ("Token \u589e\u91cf", delta_tok_val),
            ("\u6d88\u8017\u901f\u7387", rate_val),
            ("\u4f30\u7b97\u82b1\u8d39\u589e\u91cf", delta_cost_val),
            ("\u5cf0\u503c\u82b1\u8d39\u901f\u7387", peak_cost_rate_val),
            ("\u901f\u7387\u5c16\u5cf0", spike_val),
            ("\u9884\u7b97\u4f59\u91cf", runway_val),
            ("\u71c3\u70e7\u8d8b\u52bf", trend_val),
        ]
        lines = [
            f"## {title}",
            "",
            "| \u6307\u6807 | \u6570\u503c |",
            "| :--- | :--- |",
        ]
    else:
        rows = [
            ("Window", window_val),
            ("Token delta", delta_tok_val),
            ("Burn rate", rate_val),
            ("Est. cost delta", delta_cost_val),
            ("Peak cost rate", peak_cost_rate_val),
            ("Spikes", spike_val),
            ("Runway", runway_val),
            ("Trend", trend_val),
        ]
        lines = [
            f"## {title}",
            "",
            "| Metric | Value |",
            "| :--- | :--- |",
        ]

    for label, raw_val in rows:
        safe_label = _sanitize_summary_markdown_text(label)
        safe_val = _sanitize_summary_markdown_text(raw_val)
        if not is_zh:
            safe_label = _ensure_en_ascii(safe_label)
            safe_val = _ensure_en_ascii(safe_val)
        lines.append(f"| {safe_label} | {safe_val} |")

    spark = _render_summary_sparkline(summary.get("series_tokens"), is_zh=is_zh)
    if spark:
        spark_label = "\u8d70\u52bf\u7f29\u7565\u56fe\uff1a" if is_zh else "Sparkline: "
        lines.append("")
        lines.append(f"{spark_label}`{spark}`")

    if has_unpriced:
        note = (
            "\u63d0\u793a\uff1a\u4f30\u7b97\u82b1\u8d39\u672a\u5305\u542b\u672a\u5b9a\u4ef7\u7528\u91cf\u3002"
            if is_zh
            else "Note: Estimated cost excludes unpriced tokens."
        )
        lines.append("")
        lines.append(note)

    out = "\n".join(lines) + "\n"
    return out if is_zh else _ensure_en_ascii(out)


if __name__ == "__main__":
    raise SystemExit(run_cli(sys.argv[1:]))
