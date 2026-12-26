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
    escaping; Linux displays a local notification via ``notify-send`` (safe
    argument list, no shell) when available; other platforms or failures log a
    warning.  Recent alerts are also returned for ``/api/status``.
  * Privacy: 100% local, zero network calls.  Only aggregate token/cost fields
    are read; notifications and ``/api/status`` entries never contain file
    paths, working directories, raw session IDs, or prompt content, and the
    on-disk state stores only hashed session keys.
"""
from __future__ import annotations

import collections
import json
import math
import os
import re
import stat
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

from . import config, sources as source_registry


def __getattr__(name):
    if name == "hashlib":
        import hashlib as _mod
    elif name == "logging":
        import logging as _mod
    elif name == "platform":
        import platform as _mod
    elif name == "shutil":
        import shutil as _mod
    elif name == "subprocess":
        import subprocess as _mod
    elif name == "outcomes":
        from . import outcomes as _mod
    elif name == "LOGGER":
        logging_mod = globals()["logging"] if "logging" in globals() else __getattr__("logging")
        _mod = logging_mod.getLogger("tokens.alerts")
    else:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    globals()[name] = _mod
    return _mod


def _get_logger():
    return globals()["LOGGER"] if "LOGGER" in globals() else __getattr__("LOGGER")

#: Opt-in environment switch (must be exactly ``1``) and optional absolute
#: per-session hourly USD threshold (unset by default).
ALERTS_ENV = "TOKENS_ALERTS"
ABSOLUTE_ENV = "TOKENS_ALERT_SESSION_USD"

#: Fixed rule parameters (documented in docs/cli.html and docs/zh/cli.html).
BASELINE_DAYS = 14
P99_MULTIPLIER = 3
CRITICAL_MULTIPLIER = 2
MINIMUM_USD = Decimal("2")
WINDOW = timedelta(hours=1)
NOTIFY_AGAIN = timedelta(hours=24)

SEVERITY_WARNING = "warning"
SEVERITY_CRITICAL = "critical"
SEVERITY_NONE = "none"
_VALID_SEVERITIES = (SEVERITY_WARNING, SEVERITY_CRITICAL)

STATE_VERSION = 1
STATE_FILENAME = "alerts-v1.json"
MAX_RECENT = 20
NOTIFICATION_TIMEOUT = 10
_DEFAULT_HISTORY_WINDOW_HOURS = Decimal(24)
_MAX_HISTORY_WINDOW_HOURS = Decimal(24 * 365 * 10)

_MILLION = Decimal(1_000_000)
_MAX_THRESHOLD_LEN = 64
_MIN_THRESHOLD_USD = Decimal("0.000001")
_MAX_THRESHOLD_USD = Decimal("1000000")
_MAX_SAFE_COST = Decimal("1000000000000")
_MAX_STATE_BYTES = 1024 * 1024
_MAX_TEXT_LEN = 512

_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_ALL_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]")
_SESSION_KEY_RE = re.compile(r"^[0-9a-f]{24}$")
_PATH_LEAK_RE = re.compile(
    r"(?:/Users/|/home/|[A-Za-z]:\\+Users\\+|[A-Za-z]:/+Users/+)[^\s\"'<>]*",
    re.IGNORECASE,
)


def enabled():
    """Return True only when ``TOKENS_ALERTS`` is explicitly set to ``1``."""
    return os.environ.get(ALERTS_ENV, "").strip() == "1"


def _to_finite_nonneg_decimal(raw):
    """Convert numeric input to a finite non-negative Decimal, else None."""
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, Decimal):
        value = raw
    elif isinstance(raw, int):
        try:
            value = Decimal(raw)
        except (InvalidOperation, ValueError, OverflowError):
            return None
    elif isinstance(raw, float):
        if not math.isfinite(raw):
            return None
        try:
            value = Decimal(str(raw))
        except (InvalidOperation, ValueError, OverflowError):
            return None
    else:
        return None
    if not value.is_finite() or value < 0:
        return None
    return value


def _safe_float(value, default=0.0):
    """Convert a numeric value to a finite float, falling back to ``default``."""
    if isinstance(value, bool):
        return default
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    if not math.isfinite(result):
        return default
    return result


def _parse_positive_decimal(raw):
    """Parse a strictly positive, bounded, finite USD Decimal, else None."""
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, Decimal):
        value = raw
    elif isinstance(raw, int):
        if raw <= 0 or raw > _MAX_THRESHOLD_USD:
            return None
        value = Decimal(raw)
    elif isinstance(raw, float):
        if not math.isfinite(raw) or raw <= 0:
            return None
        try:
            value = Decimal(str(raw))
        except (InvalidOperation, ValueError, OverflowError):
            return None
    elif isinstance(raw, str):
        if _ALL_CONTROL_CHARS_RE.search(raw):
            return None
        text = raw.strip()
        if not text or len(text) > _MAX_THRESHOLD_LEN or "_" in text:
            return None
        try:
            value = Decimal(text)
        except (InvalidOperation, ValueError, OverflowError):
            return None
    else:
        return None
    if not value.is_finite() or value <= 0:
        return None
    if value < _MIN_THRESHOLD_USD or value > _MAX_THRESHOLD_USD:
        return None
    try:
        as_float = float(value)
    except (ValueError, OverflowError):
        return None
    if not math.isfinite(as_float) or as_float <= 0:
        return None
    return value


def absolute_threshold():
    """Optional absolute per-session hourly USD threshold (Decimal), or None."""
    raw = os.environ.get(ABSOLUTE_ENV, "")
    if raw is None or not str(raw).strip():
        return None
    parsed = _parse_positive_decimal(raw)
    if parsed is None:
        _get_logger().warning("ignoring invalid %s value", ABSOLUTE_ENV)
    return parsed


def _rate_table():
    outcomes_mod = globals().get("outcomes") or __getattr__("outcomes")
    return outcomes_mod._reference_rates()


def _record_cost(record, rates):
    outcomes_mod = globals().get("outcomes") or __getattr__("outcomes")
    try:
        parts, prices = outcomes_mod._model_rates(record, rates)
    except (TypeError, ValueError, KeyError, AttributeError):
        return Decimal(0)
    if parts is None or prices is None:
        return Decimal(0)
    total = Decimal(0)
    for part, price in zip(parts, prices):
        if price is None or not part:
            continue
        part_dec = _to_finite_nonneg_decimal(part)
        price_dec = _to_finite_nonneg_decimal(price)
        if part_dec is None or price_dec is None:
            return Decimal(0)
        if part_dec == 0 or price_dec == 0:
            continue
        try:
            term = part_dec * price_dec
        except (InvalidOperation, OverflowError):
            return Decimal(0)
        if not term.is_finite() or term < 0 or term > _MAX_SAFE_COST * _MILLION:
            return Decimal(0)
        total += term
        if not total.is_finite() or total < 0 or total > _MAX_SAFE_COST * _MILLION:
            return Decimal(0)
    result = total / _MILLION
    if not result.is_finite() or result < 0 or result > _MAX_SAFE_COST:
        return Decimal(0)
    if not math.isfinite(_safe_float(result, default=float("nan"))):
        return Decimal(0)
    return result


def _scrub_privacy(text, raw_session=None):
    """Strip control chars, user home paths, and any echoed raw session ID."""
    cleaned = _CONTROL_CHARS_RE.sub("", str(text))
    cleaned = cleaned.replace("\r", " ").replace("\n", " ").replace("\t", " ")
    cleaned = _PATH_LEAK_RE.sub("[redacted]", cleaned)
    if isinstance(raw_session, str) and raw_session:
        cleaned = cleaned.replace(raw_session, "[redacted]")
    return cleaned.strip()[:_MAX_TEXT_LEN]


def _source_label(source):
    """Safe display label for a source; never echoes path-like strings."""
    if isinstance(source, str) and source in source_registry.BY_NAME:
        return source_registry.BY_NAME[source].label
    if (isinstance(source, str) and source
            and len(source) <= 64
            and "/" not in source and "\\" not in source and ":" not in source
            and not _ALL_CONTROL_CHARS_RE.search(source)):
        return source
    return "Unknown"


def _p99(values):
    """Nearest-rank 99th percentile using exact integer arithmetic."""
    clean = []
    for item in values or ():
        value = _to_finite_nonneg_decimal(item)
        if value is None or value > _MAX_SAFE_COST:
            continue
        if not math.isfinite(_safe_float(value, default=float("nan"))):
            continue
        clean.append(value)
    if not clean:
        return Decimal(0)
    ordered = sorted(clean)
    n = len(ordered)
    index = max(0, min(n - 1, (99 * n + 99) // 100 - 1))
    return ordered[index]


def _peak_hourly_spend(rows, window_seconds):
    """Maximum spend inside any sliding ``< window_seconds`` window."""
    clean = []
    for item in rows:
        if not isinstance(item, tuple) or len(item) != 2:
            continue
        stamp, cost = item
        if isinstance(stamp, bool) or not isinstance(stamp, (int, float)):
            continue
        if not math.isfinite(stamp):
            continue
        cost_dec = _to_finite_nonneg_decimal(cost)
        if cost_dec is None or cost_dec <= 0 or cost_dec > _MAX_SAFE_COST:
            continue
        clean.append((stamp, cost_dec))
    clean.sort(key=lambda item: item[0])
    best = Decimal(0)
    left = 0
    running = Decimal(0)
    for stamp, cost in clean:
        running += cost
        while stamp - clean[left][0] >= window_seconds:
            running -= clean[left][1]
            left += 1
        if running.is_finite() and running > best and running <= _MAX_SAFE_COST:
            best = running
    return best


class AlertEvent(tuple):
    """4-tuple ``(key, cost, baseline, reason)`` carrying a ``severity`` attribute."""

    def __new__(cls, key, cost, baseline, reason, severity=SEVERITY_WARNING):
        obj = super().__new__(cls, (key, cost, baseline, reason))
        obj.severity = severity if severity in _VALID_SEVERITIES else SEVERITY_WARNING
        return obj


def classify_severity(cost, *, reason, baseline=None, threshold=None):
    """Classify alert severity deterministically using exact Decimal arithmetic.

    Returns ``"critical"`` when spend reaches at least ``2x`` the trigger
    threshold (``threshold * 2`` for ``"absolute"`` or
    ``baseline * P99_MULTIPLIER * 2`` for ``"p99"``), and ``"warning"``
    otherwise.  Rejects booleans, ``NaN``, ``Infinity``, negative values, and
    values exceeding ``_MAX_SAFE_COST`` without raising.
    """
    cost_val = _to_finite_nonneg_decimal(cost)
    if cost_val is None or cost_val <= 0 or cost_val > _MAX_SAFE_COST:
        return SEVERITY_WARNING
    if reason == "absolute":
        thr_val = _to_finite_nonneg_decimal(threshold)
        if thr_val is None or thr_val <= 0 or thr_val > _MAX_SAFE_COST:
            return SEVERITY_WARNING
        try:
            crit_limit = thr_val * CRITICAL_MULTIPLIER
        except (InvalidOperation, OverflowError):
            return SEVERITY_WARNING
        if crit_limit.is_finite() and cost_val >= crit_limit:
            return SEVERITY_CRITICAL
        return SEVERITY_WARNING
    if reason == "p99":
        base_val = _to_finite_nonneg_decimal(baseline)
        if base_val is None or base_val <= 0 or base_val > _MAX_SAFE_COST:
            return SEVERITY_WARNING
        try:
            crit_limit = base_val * P99_MULTIPLIER * CRITICAL_MULTIPLIER
        except (InvalidOperation, OverflowError):
            return SEVERITY_WARNING
        if crit_limit.is_finite() and cost_val >= crit_limit:
            return SEVERITY_CRITICAL
        return SEVERITY_WARNING
    return SEVERITY_WARNING


def _evaluate_with_stats(records, now, rates=None, absolute=None):
    """Evaluate spend anomalies and return ``(events, current_session_count)``."""
    rates = rates if rates is not None else _rate_table()
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    now_stamp = now.timestamp()
    if not math.isfinite(now_stamp):
        return [], 0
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
        outcomes_mod = globals().get("outcomes") or __getattr__("outcomes")
        stamp = outcomes_mod._epoch(record.get("ts"), reasons)
        if stamp is None or not math.isfinite(stamp):
            continue
        if stamp <= baseline_start or stamp > now_stamp:
            continue
        cost = _record_cost(record, rates)
        if not cost.is_finite() or cost <= 0 or cost > _MAX_SAFE_COST:
            continue
        source = record.get("source") or "unknown"
        key = (str(source), str(session))
        if stamp > current_start:
            updated = current[key] + cost
            if updated.is_finite() and updated <= _MAX_SAFE_COST:
                current[key] = updated
        else:
            baseline_rows[key].append((stamp, cost))

    baseline_peaks = []
    for rows in baseline_rows.values():
        peak = _peak_hourly_spend(rows, window_seconds)
        if peak.is_finite() and 0 < peak <= _MAX_SAFE_COST:
            baseline_peaks.append(peak)
    p99 = _p99(baseline_peaks)
    if not p99.is_finite() or p99 < 0:
        p99 = Decimal(0)

    anomalies = []
    p99_limit = p99 * P99_MULTIPLIER
    for key, cost in current.items():
        if not cost.is_finite() or cost <= 0 or cost > _MAX_SAFE_COST:
            continue
        if abs_threshold is not None and cost > abs_threshold:
            severity = classify_severity(
                cost, reason="absolute", baseline=p99, threshold=abs_threshold,
            )
            anomalies.append(AlertEvent(key, cost, p99, "absolute", severity=severity))
        elif p99 > 0 and cost > p99_limit and cost >= MINIMUM_USD:
            severity = classify_severity(cost, reason="p99", baseline=p99)
            anomalies.append(AlertEvent(key, cost, p99, "p99", severity=severity))
    anomalies.sort(key=lambda item: (-item[1], item[0]))
    return anomalies, len(current)


def evaluate(records, now, rates=None, absolute=None):
    """Evaluate spend anomalies purely from ``records`` and ``now``.

    Pure function: reads no clock, environment variables, cache files, or
    notification sinks.  Returns a deterministic list of
    :class:`AlertEvent` 4-tuples ``((source, session), current_cost,
    baseline_p99, reason)`` (with ``.severity`` set to ``"warning"`` or
    ``"critical"``) sorted by descending cost, where ``reason`` is
    ``"absolute"`` or ``"p99"``.
    """
    anomalies, _session_count = _evaluate_with_stats(
        records, now, rates=rates, absolute=absolute,
    )
    return anomalies


def message(source, cost, baseline=None, reason="p99", threshold=None):
    """Format one-line notification text with no paths or prompt content."""
    label = _source_label(source)
    cost_val = _to_finite_nonneg_decimal(cost) or Decimal(0)
    base_val = _to_finite_nonneg_decimal(baseline)
    thr_val = _to_finite_nonneg_decimal(threshold)
    if reason == "absolute":
        if thr_val is not None and thr_val > 0:
            text = f"{label} 会话 1 小时花了 ${cost_val:,.2f}（超过阈值 ${thr_val:,.2f}）"
        else:
            text = f"{label} 会话 1 小时花了 ${cost_val:,.2f}"
    elif base_val is not None and base_val > 0:
        text = f"{label} 会话 1 小时花了 ${cost_val:,.2f}（平时最多 ${base_val:,.2f}）"
    else:
        text = f"{label} 会话 1 小时花了 ${cost_val:,.2f}"
    return _scrub_privacy(text)


def escape_applescript_string(text):
    """Escape a string for safe inclusion inside AppleScript double quotes."""
    cleaned = _CONTROL_CHARS_RE.sub("", str(text))
    return (cleaned
            .replace("\\", "\\\\")
            .replace('"', '\\"')
            .replace("\r", "\\r")
            .replace("\n", "\\n")
            .replace("\t", "\\t"))


def _sanitize_notification_text(text):
    """Strip control characters and normalize whitespace for notifications."""
    cleaned = _CONTROL_CHARS_RE.sub("", str(text))
    return cleaned.replace("\r", " ").replace("\n", " ").replace("\t", " ").strip()


def build_osascript(text, title="tokens"):
    """Build the ``display notification`` AppleScript snippet safely."""
    return (f'display notification "{escape_applescript_string(text)}" '
            f'with title "{escape_applescript_string(title)}"')


def notify_macos(text, runner=None):
    """Display one macOS notification via ``osascript`` with safe escaping."""
    subprocess_mod = globals().get("subprocess") or __getattr__("subprocess")
    run = runner or subprocess_mod.run
    script = build_osascript(text)
    try:
        completed = run(
            ["osascript", "-e", script],
            check=False,
            capture_output=True,
            timeout=NOTIFICATION_TIMEOUT,
        )
        ok = getattr(completed, "returncode", 0) == 0
        if not ok:
            _get_logger().warning("osascript notification failed (rc=%s)",
                           getattr(completed, "returncode", None))
        return ok
    except (OSError, ValueError, subprocess_mod.SubprocessError):
        _get_logger().warning("osascript notification failed to launch")
        return False


def notify_linux(text, title="tokens", runner=None):
    """Display one Linux notification via ``notify-send`` without a shell."""
    shutil_mod = globals().get("shutil") or __getattr__("shutil")
    if not shutil_mod.which("notify-send"):
        _get_logger().warning("spend alert: %s", _sanitize_notification_text(text))
        return False
    subprocess_mod = globals().get("subprocess") or __getattr__("subprocess")
    run = runner or subprocess_mod.run
    safe_title = _sanitize_notification_text(title) or "tokens"
    safe_body = _sanitize_notification_text(text)
    try:
        completed = run(
            ["notify-send", "--", safe_title, safe_body],
            check=False,
            capture_output=True,
            timeout=NOTIFICATION_TIMEOUT,
        )
        ok = getattr(completed, "returncode", 0) == 0
        if not ok:
            _get_logger().warning("notify-send notification failed (rc=%s)",
                           getattr(completed, "returncode", None))
        return ok
    except (OSError, ValueError, subprocess_mod.SubprocessError):
        _get_logger().warning("notify-send notification failed to launch")
        return False


def default_notifier(text):
    """Notify via macOS Notification Center or Linux notify-send, else log."""
    platform_mod = globals().get("platform") or __getattr__("platform")
    if platform_mod.system() == "Darwin":
        return notify_macos(text)
    if sys.platform.startswith("linux"):
        shutil_mod = globals().get("shutil") or __getattr__("shutil")
        if shutil_mod.which("notify-send"):
            return notify_linux(text)
    _get_logger().warning("spend alert: %s", _sanitize_notification_text(text))
    return False


def _session_key(source, session):
    """Pseudonymous deduplication key so raw session IDs never hit disk."""
    hashlib_mod = globals().get("hashlib") or __getattr__("hashlib")
    digest = hashlib_mod.sha256(f"{source}\0{session}".encode("utf-8")).hexdigest()
    return digest[:24]


def _state_path():
    return Path(config.CACHE_DIR) / STATE_FILENAME


def _empty_state():
    return {"v": STATE_VERSION, "notified": {}, "recent": []}


def _sanitize_recent_entry(item, require_at_ts=True):
    """Normalize a recent-alert entry and enforce strict privacy allowlisting."""
    if not isinstance(item, dict):
        return None
    at_ts = item.get("at_ts")
    if require_at_ts:
        if isinstance(at_ts, bool) or not isinstance(at_ts, (int, float)):
            return None
        if not math.isfinite(at_ts):
            return None
    source_raw = item.get("source")
    source = source_raw if isinstance(source_raw, str) and source_raw in source_registry.BY_NAME else "unknown"
    label = _source_label(item.get("label") if item.get("label") is not None else source)
    cost = round(_safe_float(item.get("cost"), default=0.0), 2)
    baseline = round(_safe_float(item.get("baseline"), default=0.0), 2)
    if cost < 0:
        cost = 0.0
    if baseline < 0:
        baseline = 0.0
    reason_raw = item.get("reason")
    reason = reason_raw if reason_raw in ("p99", "absolute") else "p99"
    sev_raw = item.get("severity")
    if sev_raw in _VALID_SEVERITIES:
        severity = sev_raw
    else:
        severity = classify_severity(
            Decimal(str(cost)),
            reason=reason,
            baseline=Decimal(str(baseline)),
        )
    msg = _scrub_privacy(item.get("message", ""))
    at_raw = item.get("at")
    at_val = _scrub_privacy(at_raw) if isinstance(at_raw, str) else None
    entry = {
        "source": source,
        "label": label,
        "cost": cost,
        "baseline": baseline,
        "reason": reason,
        "severity": severity,
        "message": msg,
        "at": at_val,
    }
    if require_at_ts:
        entry["at_ts"] = float(at_ts)
    return entry


def _sanitize_state(data):
    """Validate and sanitize persisted alert state against corruption/leaks."""
    if (not isinstance(data, dict)
            or isinstance(data.get("v"), bool)
            or data.get("v") != STATE_VERSION
            or not isinstance(data.get("notified"), dict)
            or not isinstance(data.get("recent"), list)):
        return _empty_state()
    notified = {}
    for key, last in data["notified"].items():
        if not isinstance(key, str) or not _SESSION_KEY_RE.match(key):
            continue
        if isinstance(last, bool) or not isinstance(last, (int, float)):
            continue
        if not math.isfinite(last):
            continue
        notified[key] = float(last)
    recent = []
    for item in data["recent"]:
        cleaned = _sanitize_recent_entry(item, require_at_ts=True)
        if cleaned is not None:
            recent.append(cleaned)
    recent.sort(key=lambda item: item["at_ts"], reverse=True)
    del recent[MAX_RECENT:]
    return {"v": STATE_VERSION, "notified": notified, "recent": recent}


def _is_system_symlink_dir(candidate, info):
    """Allow OS-standard root-owned top-level directory symlinks (macOS /var)."""
    if sys.platform != "darwin":
        return False
    return info.st_uid == 0 and str(candidate) in ("/var", "/tmp", "/etc")


def _has_unsafe_symlink_ancestor(path):
    """Return True if any non-system ancestor directory of ``path`` is a symlink."""
    base = path.parent
    if not base.is_absolute():
        base = Path(os.getcwd()) / base
    parts = base.parts
    if not parts:
        return True
    cur = Path(parts[0])
    # Walk from root downward so even ``link_dir/../real`` is caught before collapse.
    for part in parts[1:]:
        if part in ("", "."):
            continue
        cur = cur / part
        if part == "..":
            continue
        try:
            info = os.lstat(str(cur))
        except FileNotFoundError:
            continue
        except OSError:
            return True
        if stat.S_ISLNK(info.st_mode) and not _is_system_symlink_dir(cur, info):
            return True
    return False


def load_state(path=None):
    path = Path(path) if path is not None else _state_path()
    if _has_unsafe_symlink_ancestor(path):
        _get_logger().warning("refusing to load alert state through symlinked directory")
        return _empty_state()
    try:
        if path.is_symlink():
            _get_logger().warning("refusing to load symlinked alert state")
            return _empty_state()
    except OSError:
        return _empty_state()
    flags = (
        os.O_RDONLY
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
    )
    try:
        fd = os.open(str(path), flags)
    except FileNotFoundError:
        return _empty_state()
    except OSError:
        _get_logger().warning("failed to open alert state; resetting to empty")
        return _empty_state()
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            _get_logger().warning("refusing to load non-regular alert state")
            return _empty_state()
        if info.st_size > _MAX_STATE_BYTES:
            _get_logger().warning("alert state exceeds size limit; resetting to empty")
            return _empty_state()
        with os.fdopen(fd, "r", encoding="utf-8") as handle:
            fd = None
            data = json.load(handle)
    except (OSError, ValueError, RecursionError):
        _get_logger().warning("corrupt or unreadable alert state; resetting to empty")
        return _empty_state()
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
    if (not isinstance(data, dict)
            or isinstance(data.get("v"), bool)
            or data.get("v") != STATE_VERSION
            or not isinstance(data.get("notified"), dict)
            or not isinstance(data.get("recent"), list)):
        _get_logger().warning("invalid alert state schema; resetting to empty")
        return _empty_state()
    return _sanitize_state(data)


def save_state(state, path=None):
    path = Path(path) if path is not None else _state_path()
    if _has_unsafe_symlink_ancestor(path):
        _get_logger().warning("refusing to write alert state through symlinked directory")
        return False
    try:
        try:
            target_info = os.lstat(str(path))
        except FileNotFoundError:
            target_info = None
        if target_info is not None:
            if stat.S_ISLNK(target_info.st_mode):
                _get_logger().warning("refusing to write symlinked alert state")
                return False
            if not stat.S_ISREG(target_info.st_mode):
                _get_logger().warning("refusing to overwrite non-regular alert state")
                return False
    except OSError:
        _get_logger().warning("failed to inspect alert state target")
        return False
    sanitized = _sanitize_state(state)
    tmp = None
    fd = None
    try:
        import tempfile
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".alerts-", dir=str(path.parent))
        if hasattr(os, "fchmod"):
            try:
                os.fchmod(fd, 0o600)
            except OSError:
                pass
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            fd = None
            json.dump(
                sanitized,
                handle,
                ensure_ascii=False,
                separators=(",", ":"),
                allow_nan=False,
            )
            handle.flush()
            try:
                os.fsync(handle.fileno())
            except OSError:
                pass
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        if _has_unsafe_symlink_ancestor(path):
            _get_logger().warning("refusing to replace alert state through symlinked directory")
            return False
        try:
            final_info = os.lstat(str(path))
        except FileNotFoundError:
            final_info = None
        if final_info is not None and (
                stat.S_ISLNK(final_info.st_mode) or not stat.S_ISREG(final_info.st_mode)):
            _get_logger().warning("refusing to replace symlinked alert state")
            return False
        os.replace(tmp, path)
        tmp = None
        return True
    except (OSError, TypeError, ValueError):
        _get_logger().warning("failed to persist alert state")
        return False
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        if tmp is not None:
            try:
                if os.path.exists(tmp):
                    os.unlink(tmp)
            except OSError:
                pass


def _public_recent(entries):
    """Strip internal timestamp fields before exposing entries on /api/status."""
    public = []
    for item in entries:
        cleaned = _sanitize_recent_entry(item, require_at_ts=False)
        if cleaned is not None:
            public.append(cleaned)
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
    now_stamp = now.timestamp()
    if not math.isfinite(now_stamp):
        return []
    notifier = notifier or default_notifier
    state = load_state(state_path)
    notified = state.setdefault("notified", {})
    recent = state.setdefault("recent", [])
    cooldown = NOTIFY_AGAIN.total_seconds()
    cutoff = now_stamp - cooldown

    recent[:] = [
        item for item in recent
        if isinstance(item, dict)
        and not isinstance(item.get("at_ts"), bool)
        and isinstance(item.get("at_ts"), (int, float))
        and math.isfinite(item["at_ts"])
        and item["at_ts"] > cutoff
    ]
    for key, last in list(notified.items()):
        if (isinstance(last, bool)
                or not isinstance(last, (int, float))
                or not math.isfinite(last)
                or last <= cutoff):
            notified.pop(key, None)

    abs_usd = absolute_threshold()
    for event in evaluate(records, now, rates=rates, absolute=abs_usd):
        (source, session), cost, baseline, reason = event
        severity = getattr(event, "severity", None)
        if severity not in _VALID_SEVERITIES:
            severity = classify_severity(
                cost,
                reason=reason,
                baseline=baseline,
                threshold=abs_usd if reason == "absolute" else None,
            )
        key = _session_key(source, session)
        if _in_cooldown(notified.get(key), now_stamp, cooldown):
            continue
        text = _scrub_privacy(
            message(source, cost, baseline, reason, threshold=abs_usd),
            raw_session=session,
        )
        notifier(text)
        notified[key] = float(now_stamp)
        entry = _sanitize_recent_entry({
            "source": source if source in source_registry.BY_NAME else "unknown",
            "label": _source_label(source),
            "cost": round(_safe_float(cost, default=0.0), 2),
            "baseline": round(_safe_float(baseline, default=0.0), 2),
            "reason": reason,
            "severity": severity,
            "message": text,
            "at": now.isoformat(timespec="seconds"),
            "at_ts": now_stamp,
        }, require_at_ts=True)
        if entry is not None:
            recent.append(entry)

    recent.sort(key=lambda item: item.get("at_ts", 0), reverse=True)
    del recent[MAX_RECENT:]
    save_state(state, state_path)
    return _public_recent(recent)


def _in_cooldown(last, now_stamp, cooldown):
    return (
        not isinstance(last, bool)
        and isinstance(last, (int, float))
        and math.isfinite(last)
        and now_stamp - last < cooldown
    )


def simulate_alerts(
    records,
    now,
    *,
    state_path=None,
    rates=None,
    absolute=None,
    ignore_enabled=False,
):
    """Dry-run spend alert evaluation with zero side effects.

    Reads persisted deduplication state read-only (never writes files, creates
    directories, or dispatches OS notifications) and returns a privacy-scrubbed,
    strictly JSON-serializable diagnostic dictionary.
    """
    is_enabled = enabled()
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    now_stamp = now.timestamp()
    if not math.isfinite(now_stamp):
        return {
            "enabled": bool(is_enabled),
            "would_fire": [],
            "suppressed": [],
            "session_count": 0,
            "highest_severity": SEVERITY_NONE,
        }
    abs_usd = absolute_threshold() if absolute is None else _parse_positive_decimal(absolute)
    anomalies, session_count = _evaluate_with_stats(
        records, now, rates=rates, absolute=abs_usd,
    )
    if is_enabled or ignore_enabled:
        state = load_state(state_path)
        raw_notified = state.get("notified")
        notified = raw_notified if isinstance(raw_notified, dict) else {}
    else:
        notified = {}
    cooldown = NOTIFY_AGAIN.total_seconds()

    would_fire = []
    suppressed = []
    for event in anomalies:
        (source, session), cost, baseline, reason = event
        safe_reason = reason if reason in ("p99", "absolute") else "p99"
        severity = getattr(event, "severity", None)
        if severity not in _VALID_SEVERITIES:
            severity = classify_severity(
                cost,
                reason=safe_reason,
                baseline=baseline,
                threshold=abs_usd if safe_reason == "absolute" else None,
            )
        safe_source = source if isinstance(source, str) and source in source_registry.BY_NAME else "unknown"
        cost_val = round(_safe_float(cost, default=0.0), 2)
        base_val = round(_safe_float(baseline, default=0.0), 2)
        if cost_val < 0:
            cost_val = 0.0
        if base_val < 0:
            base_val = 0.0
        text = _scrub_privacy(
            message(source, cost, baseline, safe_reason, threshold=abs_usd),
            raw_session=session,
        )
        item = {
            "source": safe_source,
            "label": _scrub_privacy(_source_label(source), raw_session=session),
            "cost": cost_val,
            "baseline": base_val,
            "reason": safe_reason,
            "severity": severity,
            "message": text,
        }
        if not is_enabled and not ignore_enabled:
            item["suppression_reason"] = "disabled"
            suppressed.append(item)
            continue
        key = _session_key(source, session)
        if _in_cooldown(notified.get(key), now_stamp, cooldown):
            item["suppression_reason"] = "cooldown"
            suppressed.append(item)
            continue
        would_fire.append(item)

    if any(item["severity"] == SEVERITY_CRITICAL for item in would_fire):
        highest_severity = SEVERITY_CRITICAL
    elif any(item["severity"] == SEVERITY_WARNING for item in would_fire):
        highest_severity = SEVERITY_WARNING
    else:
        highest_severity = SEVERITY_NONE

    return {
        "enabled": bool(is_enabled),
        "would_fire": would_fire,
        "suppressed": suppressed,
        "session_count": int(session_count),
        "highest_severity": highest_severity,
    }


def summarize_alert_history(state_path=None, *, now=None, window_hours=24):
    """Summarize persisted ``recent`` alerts read-only with safe degradation.

    Returns counts for all valid ``recent`` records, those inside the trailing
    ``window_hours`` window, bucketed counts by ``source``/``reason``/``severity``,
    and the highest recorded spend amount.
    """
    if isinstance(now, datetime):
        ref_now = now if now.tzinfo is not None else now.replace(tzinfo=timezone.utc)
        now_stamp = ref_now.timestamp()
        if not math.isfinite(now_stamp):
            now_stamp = datetime.now(timezone.utc).timestamp()
    else:
        now_stamp = datetime.now(timezone.utc).timestamp()

    window_dec = _to_finite_nonneg_decimal(window_hours)
    if window_dec is None:
        window_dec = _DEFAULT_HISTORY_WINDOW_HOURS
    elif window_dec > _MAX_HISTORY_WINDOW_HOURS:
        window_dec = _MAX_HISTORY_WINDOW_HOURS
    window_hours_out = _safe_float(window_dec, default=float(_DEFAULT_HISTORY_WINDOW_HOURS))
    cutoff = now_stamp - window_hours_out * 3600.0

    state = load_state(state_path)
    recent = state.get("recent")
    if not isinstance(recent, list):
        recent = []

    by_source = collections.defaultdict(int)
    by_reason = {"absolute": 0, "p99": 0}
    by_severity = {SEVERITY_CRITICAL: 0, SEVERITY_WARNING: 0}
    total = 0
    in_window = 0
    max_cost = Decimal(0)

    for raw_item in recent:
        entry = _sanitize_recent_entry(raw_item, require_at_ts=True)
        if entry is None:
            continue
        total += 1
        at_ts = entry["at_ts"]
        if math.isfinite(at_ts) and cutoff < at_ts <= now_stamp:
            in_window += 1
        by_source[entry["source"]] += 1
        by_reason[entry["reason"]] = by_reason.get(entry["reason"], 0) + 1
        by_severity[entry["severity"]] = by_severity.get(entry["severity"], 0) + 1
        cost_dec = _to_finite_nonneg_decimal(entry["cost"])
        if cost_dec is not None and cost_dec <= _MAX_SAFE_COST and cost_dec > max_cost:
            max_cost = cost_dec

    return {
        "total": total,
        "in_window": in_window,
        "window_hours": window_hours_out,
        "max_cost": round(_safe_float(max_cost, default=0.0), 2),
        "by_source": dict(sorted(by_source.items())),
        "by_reason": dict(sorted(by_reason.items())),
        "by_severity": dict(sorted(by_severity.items())),
    }


def doctor_status():
    """JSON-serializable alert configuration summary for ``tokens doctor``."""
    abs_usd = absolute_threshold()
    abs_float = _safe_float(abs_usd, default=None) if abs_usd is not None else None
    return {
        "enabled": enabled(),
        "absolute_usd": abs_float,
        "p99_multiplier": P99_MULTIPLIER,
        "minimum_usd": float(MINIMUM_USD),
        "baseline_days": BASELINE_DAYS,
        "window_minutes": int(WINDOW.total_seconds() // 60),
        "cooldown_hours": int(NOTIFY_AGAIN.total_seconds() // 3600),
    }
