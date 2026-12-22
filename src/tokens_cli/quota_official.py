"""Pure-stdlib helpers for the Claude official rate_limits cache.

Kept separate from :mod:`tokens_cli.quota` so the ``tokens line`` fast path can
read the small ``claude-quota-v1.json`` cache without importing readers or the
rest of the quota module.  ``quota.summarize_claude_official`` delegates here,
so both commands share exactly one expiry rule.
"""
import json
import math
from datetime import datetime, timezone

CLAUDE_QUOTA_CACHE_SCHEMA = 1
SHORT_WINDOW_MINUTES = 300
WEEK_WINDOW_MINUTES = 10080
CLAUDE_OFFICIAL_WINDOWS = (
    ("five_hour", "5h", SHORT_WINDOW_MINUTES, 5 * 3600),
    ("seven_day", "week", WEEK_WINDOW_MINUTES, 7 * 86400),
)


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
        })
    return windows
