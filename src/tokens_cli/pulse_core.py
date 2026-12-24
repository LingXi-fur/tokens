"""Core pulse aggregation for observed usage records."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any, Iterable

ALLOWED_DAYS = (14, 28, 84)


def _parse_ts(raw: Any, tz: Any) -> tuple[datetime, datetime] | None:
    """Parse an ISO 8601 timestamp into (utc_dt, reporting_local_dt)."""
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    # Require a date-time separator to reject date-only inputs.
    if len(text) <= 10 or text[10] not in ("T", "t", " "):
        return None
    if text[10] == "t":
        text = text[:10] + "T" + text[11:]
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
        aware = dt.replace(tzinfo=tz) if dt.tzinfo is None or dt.utcoffset() is None else dt
        dt_utc = aware.astimezone(timezone.utc)
        return dt_utc, dt_utc.astimezone(tz)
    except (ValueError, OverflowError):
        return None


def _median(values: Iterable[int]) -> int | float:
    """Return the median, preserving exact half-integers."""
    ordered = sorted(values)
    mid = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[mid]
    total = ordered[mid - 1] + ordered[mid]
    return total // 2 if total % 2 == 0 else total / 2


def build_pulse(records: Iterable[Any], *, now: datetime, days: int = 28, demo: bool = False) -> dict[str, Any]:
    """Aggregate valid usage records into the pulse report schema."""
    if not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now must be a timezone-aware datetime")
    if isinstance(days, bool) or not isinstance(days, int) or days not in ALLOWED_DAYS:
        raise ValueError("days must be 14, 28, or 84")
    tz = now.tzinfo
    # Compare instants in UTC so DST fold ordering follows absolute time.
    now_utc = now.astimezone(timezone.utc)
    today = now.date()
    start_date = today - timedelta(days=days - 1)
    base_start = today - timedelta(days=7)
    cutoff_hm = (now.hour, now.minute)
    grid = [[{"tokens": 0, "calls": 0} for _ in range(24)] for _ in range(7)]
    active_dates: set[date] = set()
    baseline: dict[date, list[int]] = {}
    tokens = calls = today_tokens = today_calls = 0
    for record in records:
        if not isinstance(record, dict):
            continue
        total = record.get("total")
        if isinstance(total, bool) or not isinstance(total, int) or total < 0:
            continue
        parsed = _parse_ts(record.get("ts"), tz)
        if parsed is None:
            continue
        dt_utc, local = parsed
        local_date = local.date()
        if dt_utc > now_utc or local_date < start_date or local_date > today:
            continue
        tokens += total
        calls += 1
        active_dates.add(local_date)
        cell = grid[local.weekday()][local.hour]
        cell["tokens"] += total
        cell["calls"] += 1
        if local_date == today:
            today_tokens += total
            today_calls += 1
        elif base_start <= local_date < today:
            entry = baseline.setdefault(local_date, [0, 0])
            if (local.hour, local.minute) <= cutoff_hm:
                entry[0] += total
                entry[1] += 1
    sample_days = len(baseline)
    median_tokens = None if sample_days < 3 else _median(v[0] for v in baseline.values())
    median_calls = None if sample_days < 3 else _median(v[1] for v in baseline.values())
    return {
        "schema": 1, "demo": bool(demo), "days": days,
        "as_of": now.isoformat(timespec="minutes"),
        "tokens": tokens, "calls": calls, "active_days": len(active_dates), "grid": grid,
        "pace": {
            "today_tokens": today_tokens, "today_calls": today_calls,
            "sample_days": sample_days, "median_tokens": median_tokens,
            "median_calls": median_calls,
        },
    }
