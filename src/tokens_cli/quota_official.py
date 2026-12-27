"""Pure-stdlib helpers for the Claude official rate_limits cache.

Kept separate from :mod:`tokens_cli.quota` so the ``tokens line`` fast path can
read the small ``claude-quota-v1.json`` cache without importing readers or the
rest of the quota module.  ``quota.summarize_claude_official`` delegates here,
so both commands share exactly one expiry rule.
"""
from __future__ import annotations

import json
import math
import re
from datetime import datetime, timezone

CLAUDE_QUOTA_CACHE_SCHEMA = 1
SHORT_WINDOW_MINUTES = 300
WEEK_WINDOW_MINUTES = 10080
CLAUDE_OFFICIAL_WINDOWS = (
    ("five_hour", "5h", SHORT_WINDOW_MINUTES, 5 * 3600),
    ("seven_day", "week", WEEK_WINDOW_MINUTES, 7 * 86400),
)
MIN_PACE_ELAPSED_PCT = 5.0
MAX_PROJECTED_UTILIZATION_PCT = 999.9

_WINDOW_DEFAULTS = {
    "five_hour": ("5h", SHORT_WINDOW_MINUTES * 60),
    "seven_day": ("week", WEEK_WINDOW_MINUTES * 60),
    "extra_usage": ("extra", None),
}
_KNOWN_WINDOW_ORDER = ("five_hour", "seven_day", "extra_usage")

_MD_ANSI_RE = re.compile(
    r"\x1b(?:"
    r"\[[0-?]*[ -/]*[@-~]"
    r"|\][^\x07\x1b]*(?:\x07|\x1b\\)?"
    r"|[PX^_][^\x1b]*(?:\x1b\\)?"
    r"|[()*+][ -~]"
    r"|[@-Z\\-_]"
    r")"
    r"|\x9b[0-?]*[ -/]*[@-~]"
    r"|\x9d[^\x07\x1b\x9c]*(?:\x07|\x1b\\|\x9c|$)"
    r"|[\x90\x98\x9e\x9f][^\x1b\x9c]*(?:\x1b\\|\x9c|$)"
)
_MD_BIDI_RE = re.compile(r"[\u061c\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff]+")
_MD_CTRL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]+")
_MD_PATH_RE = re.compile(
    r"(?i)(?:"
    r"\bfile:[^\s|]*(?:\s+[^\s|]+/[^\s|]*)*"
    r"|\\\\[^\\/\s|]+\\[^\\/\s|]+(?:\\[^\s|]*(?:\s+[^\s|]+\\[^\s|]*)*)?"
    r"|//[^\\/\s|]+/[^\\/\s|]+(?:/[^\s|]*(?:\s+[^\s|]+/[^\s|]*)*)?"
    r"|(?<![A-Za-z0-9])[A-Za-z]:[\\/][^\s|]*(?:\s+[^\s|]+[\\/][^\s|]*)*"
    r"|(?<![\w/])~[\\/][^\s|]+"
    r"|/{1,2}(?:Users|home|private|var|tmp|etc|opt|root|mnt|media|Volumes)\b(?:/[^\s|]*(?:\s+[^\s|]+/[^\s|]*)*)?"
    r"|\\(?:Users|home|private|var|tmp|etc|opt|root|mnt|media|Volumes)\b(?:\\[^\s|]*(?:\s+[^\s|]+\\[^\s|]*)*)?"
    r"|(?<![\w/])/(?:[A-Za-z._-][^/\s|]*/)+[^\s|]*"
    r")"
)
_MD_WS_RE = re.compile(r"\s+")

_STATUS_LABELS_ZH = {
    "safe": "安全",
    "caution": "谨慎",
    "high": "高风险",
    "exhausted": "已耗尽",
    "expired": "已过期",
    "stale": "已过期",
    "unknown": "未知",
}


def _epoch(value):
    """Accept epoch seconds or ISO timestamps; return float seconds or None."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        if not math.isfinite(value):
            return None
        return float(value)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.timestamp()
    return None


def _number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(value):
        return None
    return float(value)


def _iso(epoch, tz):
    return None if epoch is None else datetime.fromtimestamp(epoch, tz).isoformat()


def _to_epoch(value):
    if isinstance(value, datetime):
        dt = value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    return _epoch(value)


def compute_window_pace(utilization, resets_at, window_seconds, now):
    """Compute deterministic burn-rate pace, projection, and ETA for a quota window.

    Returns ``None`` when utilization, reset time, window duration, or ``now``
    cannot be determined cleanly, or when ``resets_at`` is already in the past.
    Never guesses missing window durations or invents values.
    """
    used = _number(utilization)
    if used is None or used < 0:
        return None
    duration = _number(window_seconds)
    if duration is None or duration <= 0:
        return None
    reset_ts = _to_epoch(resets_at)
    if reset_ts is None:
        return None
    now_ts = _to_epoch(now)
    if now_ts is None:
        return None
    remaining_seconds = reset_ts - now_ts
    if remaining_seconds <= 0:
        return None

    elapsed_seconds = duration - remaining_seconds
    raw_elapsed_pct = max(0.0, min(100.0, (elapsed_seconds / duration) * 100.0))
    elapsed_pct = round(raw_elapsed_pct, 1)

    pace_ratio = None
    projected_pct = None
    eta_minutes = None
    if raw_elapsed_pct >= MIN_PACE_ELAPSED_PCT and elapsed_seconds > 0:
        if used > 0:
            ratio = used / raw_elapsed_pct
            if math.isfinite(ratio):
                pace_ratio = round(ratio, 2)
            projected = (used / raw_elapsed_pct) * 100.0
            if math.isfinite(projected):
                projected_pct = round(min(MAX_PROJECTED_UTILIZATION_PCT, projected), 1)
            if used < 100.0:
                rate_per_sec = used / elapsed_seconds
                if rate_per_sec > 0:
                    eta_seconds = (100.0 - used) / rate_per_sec
                    if math.isfinite(eta_seconds) and 0 < eta_seconds <= remaining_seconds:
                        eta_minutes = max(1, int(round(eta_seconds / 60.0)))
        else:
            projected_pct = 0.0

    if used >= 100.0:
        status_level = "exhausted"
    elif used >= 90.0 or (eta_minutes is not None and eta_minutes <= 60):
        status_level = "critical"
    elif used >= 75.0 or (projected_pct is not None and projected_pct >= 100.0):
        status_level = "warn"
    else:
        status_level = "ok"

    return {
        "elapsed_pct": elapsed_pct,
        "pace_ratio": pace_ratio,
        "projected_utilization_pct": projected_pct,
        "eta_to_limit_minutes": eta_minutes,
        "status_level": status_level,
    }


def load_claude_official_cache(path):
    """Load and validate the cached statusLine rate_limits payload at ``path``."""
    try:
        with open(path, "r", encoding="utf-8") as handle:
            payload = json.load(handle)
    except (OSError, TypeError, ValueError, RecursionError):
        return None
    if (not isinstance(payload, dict)
            or payload.get("v") != CLAUDE_QUOTA_CACHE_SCHEMA
            or not isinstance(payload.get("windows"), dict)):
        return None
    top_observed = _epoch(payload.get("observed_at"))
    windows = {}
    for key, _label, _minutes, _max_age in CLAUDE_OFFICIAL_WINDOWS:
        raw_win = payload["windows"].get(key)
        if not isinstance(raw_win, dict):
            continue
        used = _number(raw_win.get("used_percentage"))
        if used is None or used < 0 or used > 100.0:
            continue
        resets_at = _epoch(raw_win.get("resets_at"))
        observed_at = _epoch(raw_win.get("observed_at"))
        if observed_at is None:
            observed_at = top_observed
        if resets_at is None and observed_at is None:
            continue
        windows[key] = {
            "used_percentage": used,
            "resets_at": resets_at,
            "observed_at": observed_at,
        }
    if not windows:
        return None
    return {
        "observed_at": top_observed,
        "windows": windows,
    }


def summarize_claude_official(official_cache, now, *, tz=timezone.utc):
    """Evaluate cached Claude statusLine official windows against ``now``."""
    if not isinstance(official_cache, dict) or not isinstance(official_cache.get("windows"), dict):
        return []
    now_ts = now.timestamp()
    top_obs = _epoch(official_cache.get("observed_at"))
    windows = []
    for key, label, minutes, max_age in CLAUDE_OFFICIAL_WINDOWS:
        raw = official_cache["windows"].get(key)
        if not isinstance(raw, dict):
            continue
        used = _number(raw.get("used_percentage"))
        if used is None or used < 0 or used > 100.0:
            continue
        resets_at = _epoch(raw.get("resets_at"))
        observed_at = _epoch(raw.get("observed_at"))
        if observed_at is None:
            observed_at = top_obs
        past_reset = resets_at is not None and resets_at <= now_ts
        too_old = (
            (observed_at is None and resets_at is None)
            or (observed_at is not None and (now_ts - observed_at) > max_age)
        )
        expired = past_reset or too_old
        pace = (
            compute_window_pace(used, resets_at, minutes * 60, now_ts)
            if (not expired and resets_at is not None and minutes > 0)
            else None
        )
        windows.append({
            "window_key": key,
            "window": label,
            "window_minutes": minutes,
            "status": "expired" if expired else "current",
            "expired_reason": ("past_reset" if past_reset else "stale") if expired else None,
            "used_percent": None if expired else float(used),
            "resets_at": _iso(resets_at, tz),
            "observed_at": _iso(observed_at, tz),
            "signal": "official",
            "pace": pace,
        })
    return windows


def _extract_utilization(window_summary):
    """Return validated utilization percentage in [0.0, 100.0] or None."""
    raw = None
    for key in ("utilization", "used_percent", "used_percentage"):
        if key in window_summary:
            raw = window_summary.get(key)
            break
    value = _number(raw)
    if value is None or value < 0.0 or value > 100.0:
        return None
    return value


def _extract_window_seconds(window_summary):
    """Return validated positive window duration in seconds or None."""
    seconds = _number(window_summary.get("window_seconds"))
    if seconds is not None and seconds > 0.0:
        return seconds
    minutes = _number(window_summary.get("window_minutes"))
    if minutes is not None and minutes > 0.0:
        total = minutes * 60.0
        if math.isfinite(total) and total > 0.0:
            return total
    return None


def _zero_norm(value):
    return 0.0 if value == 0.0 else value


def _unknown_headroom():
    return {
        "remaining_pct": None,
        "remaining_hours": None,
        "safe_hourly_pct": None,
        "projected_end_pct": None,
        "risk_level": "unknown",
    }


def forecast_window_headroom(window_summary, *, now=None):
    """Compute safe hourly headroom and risk classification for a quota window.

    Pure read-only helper with zero I/O. Strictly rejects ``bool``, ``NaN``,
    ``Inf``, negative, and out-of-range values so the returned mapping is always
    safe for ``json.dumps(..., allow_nan=False)``.
    """
    if not isinstance(window_summary, dict):
        return _unknown_headroom()

    status = window_summary.get("status")
    status_norm = status.strip().lower() if isinstance(status, str) else ""
    marked_stale = status_norm in ("expired", "stale")

    used = None if marked_stale else _extract_utilization(window_summary)
    remaining_pct = None
    if used is not None:
        rem = max(0.0, min(100.0, 100.0 - used))
        if math.isfinite(rem):
            remaining_pct = _zero_norm(round(rem, 1))

    now_ts = (
        datetime.now(timezone.utc).timestamp()
        if now is None
        else _to_epoch(now)
    )
    if now_ts is not None and not math.isfinite(now_ts):
        now_ts = None

    reset_ts = _to_epoch(window_summary.get("resets_at"))
    if reset_ts is not None and not math.isfinite(reset_ts):
        reset_ts = None

    remaining_seconds = None
    remaining_hours = None
    past_reset = False
    if reset_ts is not None and now_ts is not None:
        diff = reset_ts - now_ts
        if math.isfinite(diff):
            remaining_seconds = diff
            if diff <= 0.0:
                past_reset = True
                remaining_hours = 0.0
            else:
                raw_hours = diff / 3600.0
                if math.isfinite(raw_hours) and raw_hours >= 0.0:
                    remaining_hours = _zero_norm(round(raw_hours, 2))

    safe_hourly_pct = None
    if (
        not marked_stale
        and not past_reset
        and remaining_pct is not None
        and remaining_seconds is not None
        and remaining_seconds > 0.0
    ):
        raw_hours = remaining_seconds / 3600.0
        if math.isfinite(raw_hours) and raw_hours > 0.0:
            rate = remaining_pct / raw_hours
            if math.isfinite(rate) and rate >= 0.0:
                safe_hourly_pct = _zero_norm(round(rate, 2))

    projected_end_pct = None
    pace_status = None
    eta_minutes = None
    if not marked_stale and not past_reset and used is not None:
        raw_pace = window_summary.get("pace")
        if isinstance(raw_pace, dict):
            raw_proj = _number(raw_pace.get("projected_utilization_pct"))
            if raw_proj is not None and raw_proj >= 0.0:
                projected_end_pct = _zero_norm(
                    round(min(MAX_PROJECTED_UTILIZATION_PCT, raw_proj), 1)
                )
            raw_status = raw_pace.get("status_level")
            if isinstance(raw_status, str):
                pace_status = raw_status.strip().lower()
            raw_eta = _number(raw_pace.get("eta_to_limit_minutes"))
            if raw_eta is not None and raw_eta > 0.0:
                eta_minutes = raw_eta
        else:
            window_seconds = _extract_window_seconds(window_summary)
            if window_seconds is not None and reset_ts is not None and now_ts is not None:
                computed = compute_window_pace(used, reset_ts, window_seconds, now_ts)
                if isinstance(computed, dict):
                    raw_proj = _number(computed.get("projected_utilization_pct"))
                    if raw_proj is not None and raw_proj >= 0.0:
                        projected_end_pct = _zero_norm(
                            round(min(MAX_PROJECTED_UTILIZATION_PCT, raw_proj), 1)
                        )
                    raw_status = computed.get("status_level")
                    if isinstance(raw_status, str):
                        pace_status = raw_status.strip().lower()
                    raw_eta = _number(computed.get("eta_to_limit_minutes"))
                    if raw_eta is not None and raw_eta > 0.0:
                        eta_minutes = raw_eta

    if marked_stale or past_reset or used is None:
        risk_level = "unknown"
    elif used >= 100.0:
        risk_level = "exhausted"
    elif (
        used >= 90.0
        or pace_status == "critical"
        or (projected_end_pct is not None and projected_end_pct >= 120.0)
        or (eta_minutes is not None and eta_minutes <= 60.0)
    ):
        risk_level = "high"
    elif (
        used >= 75.0
        or pace_status == "warn"
        or (projected_end_pct is not None and projected_end_pct >= 100.0)
    ):
        risk_level = "caution"
    else:
        risk_level = "safe"

    return {
        "remaining_pct": remaining_pct,
        "remaining_hours": remaining_hours,
        "safe_hourly_pct": safe_hourly_pct,
        "projected_end_pct": projected_end_pct,
        "risk_level": risk_level,
    }


def _md_cell(value, *, fallback="\u2014"):
    """Sanitize untrusted text for safe single-cell Markdown table output."""
    if value is None:
        return fallback
    text = _MD_ANSI_RE.sub("", str(value))
    text = _MD_BIDI_RE.sub("", text)
    text = _MD_CTRL_RE.sub(" ", text)
    text = _MD_PATH_RE.sub("", text)
    text = _MD_WS_RE.sub(" ", text).strip()
    if not text:
        return fallback
    # Escape backslashes before pipes so `\|` cannot escape the cell separator.
    return text.replace("\\", "\\\\").replace("|", "\\|")


def _fmt_pct(value):
    num = _number(value)
    if num is None:
        return "\u2014"
    return f"{_zero_norm(round(num, 1)):.1f}%"


def _fmt_rate(value):
    num = _number(value)
    if num is None:
        return "\u2014"
    return f"{_zero_norm(round(num, 2)):.2f}%/h"


def _normalize_window_item(item, *, default_label=None, default_seconds=None):
    if not isinstance(item, dict):
        return None
    normalized = dict(item)
    if default_label is not None and not normalized.get("window"):
        normalized["window"] = default_label
    if (
        default_seconds is not None
        and _extract_window_seconds(normalized) is None
    ):
        normalized["window_seconds"] = default_seconds
    return normalized


def _extract_official_windows(summary):
    """Extract normalized window dicts and top-level stale hint from ``summary``."""
    top_stale = False
    if isinstance(summary, (list, tuple)):
        return [dict(item) for item in summary if isinstance(item, dict)], top_stale
    if not isinstance(summary, dict):
        return [], False

    status = summary.get("status")
    if isinstance(status, str) and status.strip().lower() in ("expired", "stale"):
        top_stale = True
    if summary.get("stale") is True:
        top_stale = True
    expired_reason = summary.get("expired_reason")
    if isinstance(expired_reason, str) and expired_reason.strip().lower() in ("stale", "past_reset"):
        top_stale = True

    raw_windows = summary.get("windows")
    result = []
    if isinstance(raw_windows, (list, tuple)):
        for item in raw_windows:
            norm = _normalize_window_item(item)
            if norm is not None:
                result.append(norm)
        return result, top_stale

    if isinstance(raw_windows, dict):
        ordered_keys = [k for k in _KNOWN_WINDOW_ORDER if k in raw_windows]
        extra_keys = sorted(
            str(k) for k in raw_windows.keys() if k not in _WINDOW_DEFAULTS
        )
        for key in ordered_keys + extra_keys:
            default_label, default_seconds = _WINDOW_DEFAULTS.get(key, (str(key), None))
            norm = _normalize_window_item(
                raw_windows.get(key),
                default_label=default_label,
                default_seconds=default_seconds,
            )
            if norm is not None:
                if "window_key" not in norm:
                    norm["window_key"] = str(key)
                result.append(norm)
        return result, top_stale

    for key in _KNOWN_WINDOW_ORDER:
        if key in summary:
            default_label, default_seconds = _WINDOW_DEFAULTS[key]
            norm = _normalize_window_item(
                summary.get(key),
                default_label=default_label,
                default_seconds=default_seconds,
            )
            if norm is not None:
                if "window_key" not in norm:
                    norm["window_key"] = key
                result.append(norm)
    return result, top_stale


def render_official_quota_markdown(summary, *, lang="en", now=None):
    """Render a compact bilingual Markdown pace card for official quota windows.

    Never invents missing official values and sanitizes ANSI/OSC/bidi/control
    sequences, local paths, and Markdown table metacharacters.
    """
    is_zh = isinstance(lang, str) and lang.strip().lower().startswith("zh")
    title = "### 官方配额节奏" if is_zh else "### Official Quota Pace"
    header = (
        "| 窗口 | 已用 | 剩余 | 安全速率/小时 | 预计结束 | 状态 |"
        if is_zh
        else "| Window | Used | Remaining | Safe Pace/hr | Projected | Status |"
    )
    separator = "| --- | --- | --- | --- | --- | --- |"

    windows, top_stale = _extract_official_windows(summary)
    if not windows:
        if top_stale:
            note = (
                "缓存的官方配额数据已过期或陈旧，暂无有效数值。"
                if is_zh
                else "Cached official quota data is expired or stale; no current figures are available."
            )
        else:
            note = (
                "暂无官方配额缓存数据。"
                if is_zh
                else "No official quota data cached yet."
            )
        return "\n".join((title, "", note))

    now_ts = (
        datetime.now(timezone.utc).timestamp()
        if now is None
        else _to_epoch(now)
    )

    rows = []
    stale_count = 0
    for item in windows:
        if top_stale and not item.get("status"):
            item = dict(item, status="stale")
        status_raw = item.get("status")
        status_norm = status_raw.strip().lower() if isinstance(status_raw, str) else ""
        reason_raw = item.get("expired_reason")
        reason_norm = reason_raw.strip().lower() if isinstance(reason_raw, str) else ""

        reset_ts = _to_epoch(item.get("resets_at"))
        past_reset = (
            reset_ts is not None
            and now_ts is not None
            and math.isfinite(reset_ts)
            and math.isfinite(now_ts)
            and reset_ts <= now_ts
        )
        is_expired = status_norm in ("expired", "stale") or past_reset

        label_src = item.get("window") or item.get("window_key") or item.get("label")
        label = _md_cell(label_src)

        if is_expired:
            stale_count += 1
            status_key = "stale" if (status_norm == "stale" or reason_norm == "stale") else "expired"
            status_text = _STATUS_LABELS_ZH[status_key] if is_zh else status_key
            rows.append(f"| {label} | \u2014 | \u2014 | \u2014 | \u2014 | {status_text} |")
            continue

        used = _extract_utilization(item)
        headroom = forecast_window_headroom(item, now=now_ts if now_ts is not None else now)
        status_key = headroom["risk_level"]
        status_text = (
            _STATUS_LABELS_ZH.get(status_key, _STATUS_LABELS_ZH["unknown"])
            if is_zh
            else status_key
        )
        rows.append(
            f"| {label} | {_fmt_pct(used)} | {_fmt_pct(headroom['remaining_pct'])} "
            f"| {_fmt_rate(headroom['safe_hourly_pct'])} | {_fmt_pct(headroom['projected_end_pct'])} "
            f"| {_md_cell(status_text)} |"
        )

    lines = [title, "", header, separator]
    lines.extend(rows)

    if stale_count == len(windows):
        note = (
            "> 提示：缓存的官方配额数据已过期或陈旧，已省略过期数值。"
            if is_zh
            else "> Note: Cached official quota data is expired or stale; figures are omitted."
        )
        lines.extend(["", note])
    elif stale_count > 0:
        note = (
            "> 提示：部分缓存窗口已过期或陈旧，未展示过期数值。"
            if is_zh
            else "> Note: Some cached windows are expired or stale and are shown without figures."
        )
        lines.extend(["", note])

    return "\n".join(lines)
