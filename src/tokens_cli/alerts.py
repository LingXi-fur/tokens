"""Spend alerts for ``tokens serve``: at most one notification per session per 24h.

Rule (evaluated after every completed ``tokens serve`` scan):
  For each session, sum estimated USD spend over the last 60 minutes using the
  same official reference price table as the dashboard Cost Ledger.  A session
  is anomalous when **either** condition holds:

  1. Absolute threshold: 60-minute spend ``> TOKENS_ALERT_SESSION_USD``
     (optional positive USD value; unset / off by default).
  2. Relative P99 rule: 60-minute spend ``> P99 * 3`` **and** ``>= $2.00``,
     where ``P99`` is the user's 99th percentile (nearest-rank) of
     single-session 60-minute peak spend across the preceding 14 days
     (strictly excluding the current 60-minute window so an active runaway
     spike cannot raise its own baseline, and excluding zero/unpriced
     sessions).  The ``$2.00`` floor prevents small-amount noise.

Defaults and lifecycle:
  * Disabled by default; enabled only when ``TOKENS_ALERTS=1``.
  * Once a session notifies, it is suppressed for 24 hours.  Deduplication
    state and recent alert summaries are persisted atomically (``0600``) to
    ``alerts-v1.json`` in the platform cache directory so restarting
    ``tokens serve`` never repeats a notification.
  * Delivery: macOS displays a local notification via
    ``osascript -e 'display notification ...'`` with safe AppleScript string
    escaping; other platforms log a warning.  Recent alerts are also returned
    for ``/api/status``.
  * Privacy: 100% local, zero network calls.  Only aggregate token/cost fields
    are read; notifications and ``/api/status`` entries never contain file
    paths, working directories, raw session IDs, or prompt content, and the
    on-disk state stores only hashed session keys.
"""
from __future__ import annotations

import collections
import hashlib
import json
import logging
import os
import platform
import subprocess
import tempfile
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

from . import config, outcomes, sources as source_registry

LOGGER = logging.getLogger("tokens.alerts")

#: Opt-in environment switch (must be exactly ``1``) and optional absolute
#: per-session hourly USD threshold (unset by default).
ALERTS_ENV = "TOKENS_ALERTS"
ABSOLUTE_ENV = "TOKENS_ALERT_SESSION_USD"

#: Fixed rule parameters (documented in docs/cli.html and docs/zh/cli.html).
BASELINE_DAYS = 14
P99_MULTIPLIER = 3
MINIMUM_USD = Decimal("2")
WINDOW = timedelta(hours=1)
NOTIFY_AGAIN = timedelta(hours=24)

STATE_VERSION = 1
STATE_FILENAME = "alerts-v1.json"
MAX_RECENT = 20

_MILLION = Decimal(1_000_000)


def enabled():
    """Return True only when ``TOKENS_ALERTS`` is explicitly set to ``1``."""
    return os.environ.get(ALERTS_ENV, "").strip() == "1"


def _parse_positive_decimal(raw):
    """Parse a positive finite Decimal from str/int/float/Decimal, else None."""
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, Decimal):
        value = raw
    elif isinstance(raw, (int, float)):
        try:
            value = Decimal(str(raw))
        except InvalidOperation:
            return None
    elif isinstance(raw, str):
        text = raw.strip()
        if not text:
            return None
        try:
            value = Decimal(text)
        except InvalidOperation:
            return None
    else:
        return None
    if not value.is_finite() or value <= 0:
        return None
    return value


def absolute_threshold():
    """Optional absolute per-session hourly USD threshold (Decimal), or None."""
    return _parse_positive_decimal(os.environ.get(ABSOLUTE_ENV, ""))


def _rate_table():
    return outcomes._reference_rates()


def _record_cost(record, rates):
    parts, prices = outcomes._model_rates(record, rates)
    if parts is None:
        return Decimal(0)
    total = Decimal(0)
    for part, price in zip(parts, prices):
        if price is not None and part:
            total += Decimal(part) * price
    return total / _MILLION


def _source_label(source):
    """Safe display label for a source; never echoes path-like strings."""
    if isinstance(source, str) and source in source_registry.BY_NAME:
        return source_registry.BY_NAME[source].label
    if (isinstance(source, str) and source
            and "/" not in source and "\\" not in source and ":" not in source
            and not any(ch in source for ch in ("\r", "\n", "\t", "\x00"))):
        return source
    return "Unknown"


def _p99(values):
    """Nearest-rank 99th percentile using exact integer arithmetic."""
    if not values:
        return Decimal(0)
    ordered = sorted(values)
    n = len(ordered)
    index = max(0, min(n - 1, (99 * n + 99) // 100 - 1))
    return ordered[index]


def _peak_hourly_spend(rows, window_seconds):
    """Maximum spend inside any sliding ``< window_seconds`` window."""
    rows.sort(key=lambda item: item[0])
    best = Decimal(0)
    left = 0
    running = Decimal(0)
    for stamp, cost in rows:
        running += cost
        while stamp - rows[left][0] >= window_seconds:
            running -= rows[left][1]
            left += 1
        if running > best:
            best = running
    return best


def evaluate(records, now, rates=None, absolute=None):
    """Evaluate spend anomalies purely from ``records`` and ``now``.

    Pure function: reads no clock, environment variables, cache files, or
    notification sinks.  Returns a deterministic list of
    ``((source, session), current_cost, baseline_p99, reason)`` tuples sorted
    by descending cost, where ``reason`` is ``"absolute"`` or ``"p99"``.
    """
    rates = rates if rates is not None else _rate_table()
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    now_stamp = now.timestamp()
    window_seconds = WINDOW.total_seconds()
    current_start = now_stamp - window_seconds
    baseline_start = now_stamp - BASELINE_DAYS * 86400
    abs_threshold = _parse_positive_decimal(absolute)

    reasons = collections.defaultdict(int)
    current = collections.defaultdict(lambda: Decimal(0))
    baseline_rows = collections.defaultdict(list)

    for record in records:
        if not isinstance(record, dict):
            continue
        session = record.get("session")
        if not session:
            continue
        stamp = outcomes._epoch(record.get("ts"), reasons)
        if stamp is None or stamp <= baseline_start or stamp > now_stamp:
            continue
        cost = _record_cost(record, rates)
        if cost <= 0:
            continue
        source = record.get("source") or "unknown"
        key = (str(source), str(session))
        if stamp > current_start:
            current[key] += cost
        else:
            baseline_rows[key].append((stamp, cost))

    baseline_peaks = []
    for rows in baseline_rows.values():
        peak = _peak_hourly_spend(rows, window_seconds)
        if peak > 0:
            baseline_peaks.append(peak)
    p99 = _p99(baseline_peaks)

    anomalies = []
    p99_limit = p99 * P99_MULTIPLIER
    for key, cost in current.items():
        if cost <= 0:
            continue
        if abs_threshold is not None and cost > abs_threshold:
            anomalies.append((key, cost, p99, "absolute"))
        elif p99 > 0 and cost > p99_limit and cost >= MINIMUM_USD:
            anomalies.append((key, cost, p99, "p99"))
    anomalies.sort(key=lambda item: (-item[1], item[0]))
    return anomalies


def message(source, cost, baseline=None, reason="p99", threshold=None):
    """Format one-line notification text with no paths or prompt content."""
    label = _source_label(source)
    if reason == "absolute":
        if threshold is not None:
            return f"{label} 会话 1 小时花了 ${cost:,.2f}（超过阈值 ${threshold:,.2f}）"
        return f"{label} 会话 1 小时花了 ${cost:,.2f}"
    if baseline is not None and baseline > 0:
        return f"{label} 会话 1 小时花了 ${cost:,.2f}（平时最多 ${baseline:,.2f}）"
    return f"{label} 会话 1 小时花了 ${cost:,.2f}"


def escape_applescript_string(text):
    """Escape a string for safe inclusion inside AppleScript double quotes."""
    cleaned = str(text).replace("\x00", "")
    return (cleaned
            .replace("\\", "\\\\")
            .replace('"', '\\"')
            .replace("\r", "\\r")
            .replace("\n", "\\n")
            .replace("\t", "\\t"))


def build_osascript(text, title="tokens"):
    """Build the ``display notification`` AppleScript snippet safely."""
    return (f'display notification "{escape_applescript_string(text)}" '
            f'with title "{escape_applescript_string(title)}"')


def notify_macos(text, runner=None):
    """Display one macOS notification via ``osascript`` with safe escaping."""
    run = runner or subprocess.run
    script = build_osascript(text)
    try:
        completed = run(
            ["osascript", "-e", script],
            check=False,
            capture_output=True,
            timeout=10,
        )
        ok = getattr(completed, "returncode", 0) == 0
        if not ok:
            LOGGER.warning("osascript notification failed (rc=%s)",
                           getattr(completed, "returncode", None))
        return ok
    except (OSError, subprocess.SubprocessError):
        LOGGER.warning("osascript notification failed to launch")
        return False


def default_notifier(text):
    """Notify via macOS Notification Center on Darwin, or log on other OSes."""
    if platform.system() == "Darwin":
        return notify_macos(text)
    LOGGER.warning("spend alert: %s", text)
    return False


def _session_key(source, session):
    """Pseudonymous deduplication key so raw session IDs never hit disk."""
    digest = hashlib.sha256(f"{source}\0{session}".encode("utf-8")).hexdigest()
    return digest[:24]


def _state_path():
    return Path(config.CACHE_DIR) / STATE_FILENAME


def _empty_state():
    return {"v": STATE_VERSION, "notified": {}, "recent": []}


def load_state(path=None):
    path = Path(path) if path is not None else _state_path()
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return _empty_state()
    if (not isinstance(data, dict) or data.get("v") != STATE_VERSION
            or not isinstance(data.get("notified"), dict)
            or not isinstance(data.get("recent"), list)):
        return _empty_state()
    return data


def save_state(state, path=None):
    path = Path(path) if path is not None else _state_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".alerts-", dir=str(path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(state, handle, ensure_ascii=False, separators=(",", ":"))
            try:
                os.chmod(tmp, 0o600)
            except OSError:
                pass
            os.replace(tmp, path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)
    except OSError:
        pass


def _public_recent(entries):
    """Strip internal timestamp fields before exposing entries on /api/status."""
    public = []
    for item in entries:
        if not isinstance(item, dict):
            continue
        public.append({
            "source": item.get("source", "unknown"),
            "label": item.get("label", "Unknown"),
            "cost": item.get("cost"),
            "baseline": item.get("baseline"),
            "reason": item.get("reason"),
            "message": item.get("message", ""),
            "at": item.get("at"),
        })
    return public


def process_scan(records, now, state_path=None, notifier=None, rates=None):
    """Evaluate a completed scan, notify once per session per 24h, persist state.

    Returns the recent alert list for ``/api/status`` (no paths, no prompts,
    no raw session IDs).  When ``TOKENS_ALERTS`` is not ``1`` this is a
    complete no-op that returns ``[]`` without reading or writing cache state.
    """
    if not enabled():
        return []
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    notifier = notifier or default_notifier
    state = load_state(state_path)
    notified = state.setdefault("notified", {})
    recent = state.setdefault("recent", [])
    now_stamp = now.timestamp()
    cooldown = NOTIFY_AGAIN.total_seconds()
    cutoff = now_stamp - cooldown

    recent[:] = [
        item for item in recent
        if isinstance(item, dict)
        and isinstance(item.get("at_ts"), (int, float))
        and item["at_ts"] > cutoff
    ]
    for key, last in list(notified.items()):
        if not isinstance(last, (int, float)) or last <= cutoff:
            notified.pop(key, None)

    abs_usd = absolute_threshold()
    for (source, session), cost, baseline, reason in evaluate(
            records, now, rates=rates, absolute=abs_usd):
        key = _session_key(source, session)
        last = notified.get(key)
        if isinstance(last, (int, float)) and now_stamp - last < cooldown:
            continue
        text = message(source, cost, baseline, reason, threshold=abs_usd)
        notifier(text)
        notified[key] = now_stamp
        recent.append({
            "source": source if source in source_registry.BY_NAME else "unknown",
            "label": _source_label(source),
            "cost": round(float(cost), 2),
            "baseline": round(float(baseline), 2),
            "reason": reason,
            "message": text,
            "at": now.isoformat(timespec="seconds"),
            "at_ts": now_stamp,
        })

    recent.sort(key=lambda item: item.get("at_ts", 0), reverse=True)
    del recent[MAX_RECENT:]
    save_state(state, state_path)
    return _public_recent(recent)


def doctor_status():
    """JSON-serializable alert configuration summary for ``tokens doctor``."""
    abs_usd = absolute_threshold()
    return {
        "enabled": enabled(),
        "absolute_usd": float(abs_usd) if abs_usd is not None else None,
        "p99_multiplier": P99_MULTIPLIER,
        "minimum_usd": float(MINIMUM_USD),
        "baseline_days": BASELINE_DAYS,
        "window_minutes": int(WINDOW.total_seconds() // 60),
        "cooldown_hours": int(NOTIFY_AGAIN.total_seconds() // 3600),
    }
