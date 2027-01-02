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

SEVERITY_INFO = "info"
SEVERITY_WARNING = "warning"
SEVERITY_CRITICAL = "critical"
SEVERITY_NONE = "none"
_VALID_SEVERITIES = (SEVERITY_WARNING, SEVERITY_CRITICAL)
_WEBHOOK_SEVERITY_MAP = {
    "critical": SEVERITY_CRITICAL,
    "warning": SEVERITY_WARNING,
    "warn": SEVERITY_WARNING,
    "info": SEVERITY_INFO,
}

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
    """Strip ANSI/OSC escapes, control chars, user home paths, and raw session IDs."""
    cleaned = str(text)
    cleaned = _MD_ANSI_OSC_RE.sub("", cleaned)
    cleaned = _MD_ANSI_DCS_RE.sub("", cleaned)
    cleaned = _MD_ANSI_CHARSET_RE.sub("", cleaned)
    cleaned = _MD_ANSI_CSI_RE.sub("", cleaned)
    cleaned = _MD_ANSI_SINGLE_ESC_RE.sub("", cleaned)
    cleaned = _CONTROL_CHARS_RE.sub("", cleaned)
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


def _normalize_webhook_severity(raw):
    """Normalize severity strings (``info``, ``warn``/``warning``, ``critical``)."""
    if isinstance(raw, str):
        return _WEBHOOK_SEVERITY_MAP.get(raw.strip().lower(), SEVERITY_WARNING)
    return SEVERITY_WARNING


class AlertEvent(tuple):
    """4-tuple ``(key, cost, baseline, reason)`` carrying a ``severity`` attribute."""

    def __new__(cls, key, cost, baseline, reason, severity=SEVERITY_WARNING):
        obj = super().__new__(cls, (key, cost, baseline, reason))
        obj.severity = _normalize_webhook_severity(severity)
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
    if cost <= 0:
        cost = 0.0
    if baseline <= 0:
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


def _summarize_history_from_state(state, *, now=None, window_hours=24):
    """Summarize an already-loaded alert state dict (pure, zero disk I/O)."""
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

    recent = state.get("recent") if isinstance(state, dict) else []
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


def summarize_alert_history(state_path=None, *, now=None, window_hours=24):
    """Summarize persisted ``recent`` alerts read-only with safe degradation.

    Returns counts for all valid ``recent`` records, those inside the trailing
    ``window_hours`` window, bucketed counts by ``source``/``reason``/``severity``,
    and the highest recorded spend amount.
    """
    state = load_state(state_path)
    return _summarize_history_from_state(state, now=now, window_hours=window_hours)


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


WEBHOOK_SCHEMA_VERSION = 1
_MAX_WEBHOOK_URL_LEN = 2048
_WEBHOOK_TARGETS = ("generic", "slack", "discord", "feishu", "wecom", "dingtalk")
_FORBIDDEN_HOST_SUFFIXES = (
    ".localhost",
    ".local",
    ".internal",
    ".localdomain",
    ".home.arpa",
)
_DNS_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_NUMERIC_LABEL_RE = re.compile(r"^(?:[0-9]+|0[xX][0-9a-fA-F]+)$")
_SAFE_RULE_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,31}$")
_SAFE_ISO_TS_RE = re.compile(r"^[0-9T:.+\- Z]{4,64}$")
_WEBHOOK_OSC_RE = re.compile(r"(?:\x1b\]|\x9d)[^\x07\x1b\x9c]*(?:\x07|\x1b\\|\x9c|$)")
_WEBHOOK_DCS_APC_PM_RE = re.compile(
    r"(?:\x1b[PX^_]|\x90|\x98|\x9e|\x9f)[^\x1b\x9c]*(?:\x1b\\|\x9c|$)"
)
_WEBHOOK_CHARSET_RE = re.compile(r"\x1b[()*+][ -~]")
_WEBHOOK_CSI_RE = re.compile(r"(?:\x1b\[|\x9b)[0-?]*[ -/]*[@-~]?")
_WEBHOOK_SINGLE_ESC_RE = re.compile(r"\x1b[@-Z\\-_]")
_WEBHOOK_LINE_BREAKS_RE = re.compile(r"[\r\n\t\x85\u2028\u2029]+")
_WEBHOOK_FILE_URI_RE = re.compile(
    r"(?i)\bfile:[^\s'\"<>|;,)\]}]*(?:\s+[^\s'\"<>|;,)\]}]+/[^\s'\"<>|;,)\]}]*)*(?:\s+[^\s'\"<>|;,)\]}]+\.[A-Za-z0-9]{1,8})?"
)
_WEBHOOK_UNC_RE = re.compile(
    r"\\\\[^\\/\s'\"<>|;,)\]}]+\\[^\\/\s'\"<>|;,)\]}]+(?:\\[^\s'\"<>|;,)\]}]*(?:\s+[^\s'\"<>|;,)\]}]+\\[^\s'\"<>|;,)\]}]*)*(?:\s+[^\s'\"<>|;,)\]}]+\.[A-Za-z0-9]{1,8})?)?"
)
_WEBHOOK_UNC_FWD_RE = re.compile(
    r"//[^\\/\s'\"<>|;,)\]}]+/[^\\/\s'\"<>|;,)\]}]+(?:/[^\s'\"<>|;,)\]}]*(?:\s+[^\s'\"<>|;,)\]}]+/[^\s'\"<>|;,)\]}]*)*(?:\s+[^\s'\"<>|;,)\]}]+\.[A-Za-z0-9]{1,8})?)?"
)
_WEBHOOK_WIN_ABS_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9])[A-Za-z]:[\\/][^\s'\"<>|;,)\]}]*(?:\s+[^\s'\"<>|;,)\]}]+[\\/][^\s'\"<>|;,)\]}]*)*(?:\s+[^\s'\"<>|;,)\]}]+\.[A-Za-z0-9]{1,8})?"
)
_WEBHOOK_WIN_ROOT_BS_RE = re.compile(
    r"(?i)\\(?:Users|home|root|tmp|var|private|etc|opt|usr|Library|System)(?:\\[^\s'\"<>|;,)\]}]*(?:\s+[^\s'\"<>|;,)\]}]+\\[^\s'\"<>|;,)\]}]*)*(?:\s+[^\s'\"<>|;,)\]}]+\.[A-Za-z0-9]{1,8})?|\b)"
)
_WEBHOOK_POSIX_ROOT_RE = re.compile(
    r"(?i)(?:[^\s/:'\"<>|;,(\[{]{0,64})?/(?:Users|home|root|tmp|var|private|etc|opt|usr|Library|System)"
    r"(?:/[^\s'\"<>|;,)\]}]*(?:\s+[^\s'\"<>|;,)\]}]+/[^\s'\"<>|;,)\]}]*)*(?:\s+[^\s'\"<>|;,)\]}]+\.[A-Za-z0-9]{1,8})?|\b)"
)
_WEBHOOK_TILDE_PATH_RE = re.compile(
    r"(?<![A-Za-z0-9_~-])~[^\s/\\:'\"<>|;,)\]\}~]{0,64}[\\/][^\s'\"<>|;,)\]}]*(?:\s+[^\s'\"<>|;,)\]}]+[\\/][^\s'\"<>|;,)\]}]*)*(?:\s+[^\s'\"<>|;,)\]}]+\.[A-Za-z0-9]{1,8})?"
)
_WEBHOOK_POSIX_MULTI_RE = re.compile(
    r"(?<![A-Za-z0-9_.\-])/(?:[^\s/'\"<>|;,)\]}]+/)+[^\s'\"<>|;,)\]}]*")
_WEBHOOK_AUTH_BEARER_RE = re.compile(r"(?i)(authorization\s*:\s*bearer\s+)(?!\[redacted\])\S+")
_WEBHOOK_BEARER_RE = re.compile(r"(?i)\b(bearer\s+)(?!\[redacted\])([^\s\"',;)\]}]+)")
_WEBHOOK_URL_SECRET_RE = re.compile(
    r"(?i)https?://(?:[^\s/@?#\"'<>|;,)\]`]+@)?"
    r"(?:hooks\.slack\.com\.?(?::\d{1,5})?/services/"
    r"|discord(?:app)?\.com\.?(?::\d{1,5})?/api/webhooks/"
    r"|open\.(?:feishu\.cn|larksuite\.com)\.?(?::\d{1,5})?/open-apis/bot/v2/hook/"
    r"|qyapi\.weixin\.qq\.com\.?(?::\d{1,5})?/cgi-bin/webhook/"
    r"|oapi\.dingtalk\.com\.?(?::\d{1,5})?/robot/)"
    r"[^\s'\"<>|;,)\]`]+"
)
_WEBHOOK_URL_USERINFO_RE = re.compile(
    r"(?i)(https?://)[^\s/@?#\"'<>|;,)\]`]+@"
)
_WEBHOOK_KNOWN_SECRET_RE = re.compile(
    r"\b(?:"
    r"sk-[A-Za-z0-9_-]{8,}"
    r"|(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{16,}"
    r"|github_pat_[A-Za-z0-9_]{20,}"
    r"|AIza[0-9A-Za-z_-]{20,}"
    r"|xox[baprs]-[A-Za-z0-9-]{10,}"
    r"|AKIA[0-9A-Z]{16}"
    r"|eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"
    r")\b"
)
_WEBHOOK_QUERY_SECRET_RE = re.compile(
    r"(?i)(?P<prefix>[?&])"
    r"(?P<key>(?:[A-Za-z0-9_-]{0,64}(?:api[_-]?key|access[_-]?token|refresh[_-]?token"
    r"|auth[_-]?token|client[_-]?secret|webhook[_-]?key|bot[_-]?key"
    r"|secret|password|passwd|token|signature)|key|sign|sig))"
    r"(?P<sep>=)(?!\[redacted\])"
    r"(?P<val>[^\s\"'&<>|;,)\]`}{]+)"
)
_WEBHOOK_KV_SECRET_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9_-])(?P<kq>[\"']?)"
    r"(?P<key>(?:[A-Za-z0-9_-]{0,64}(?:api[_-]?key|access[_-]?token|refresh[_-]?token"
    r"|auth[_-]?token|client[_-]?secret|webhook[_-]?url|webhook[_-]?key|bot[_-]?key"
    r"|secret|password|passwd|token|signature)|(?:--?)?(?:key|sign)))"
    r"(?P=kq)(?P<sep>\s*[:=]\s*)"
    r"(?:(?P<dq>\"(?:\\.|[^\"\\])*\")|(?P<sq>'(?:\\.|[^'\\])*')|(?!\[redacted\])(?P<bare>[^\s\"'&,;}{<>|)\]`]+))"
)
_DISCORD_COLORS = {
    SEVERITY_CRITICAL: 0xD93025,
    SEVERITY_WARNING: 0xF29900,
    SEVERITY_INFO: 0x1A73E8,
}
_FEISHU_TEMPLATES = {
    SEVERITY_CRITICAL: "red",
    SEVERITY_WARNING: "orange",
    SEVERITY_INFO: "blue",
}
_WECOM_SEVERITY_COLORS = {
    SEVERITY_CRITICAL: "warning",
    SEVERITY_WARNING: "warning",
    SEVERITY_INFO: "info",
}
_WECOM_MAX_CONTENT_BYTES = 3584
_DINGTALK_MAX_TEXT_BYTES = 4096
_TRAILING_PARTIAL_ENTITY_RE = re.compile(r"&[a-z]{0,4}$")


def _is_public_ip_address(ip_obj, ipaddress_mod):
    """Return True only when ``ip_obj`` is a globally routable public address."""
    if isinstance(ip_obj, ipaddress_mod.IPv6Address):
        if ip_obj.ipv4_mapped is not None:
            return False
        if ip_obj in ipaddress_mod.IPv6Network("64:ff9b::/96"):
            return False
        if ip_obj in ipaddress_mod.IPv6Network("64:ff9b:1::/48"):
            return False
        if ip_obj.sixtofour is not None and not _is_public_ip_address(ip_obj.sixtofour, ipaddress_mod):
            return False
        if ip_obj.teredo is not None:
            server_ip, client_ip = ip_obj.teredo
            if (not _is_public_ip_address(server_ip, ipaddress_mod)
                    or not _is_public_ip_address(client_ip, ipaddress_mod)):
                return False
        if (not ip_obj.is_global
                or ip_obj.is_private
                or ip_obj.is_loopback
                or ip_obj.is_link_local
                or ip_obj.is_multicast
                or ip_obj.is_reserved
                or ip_obj.is_unspecified
                or ip_obj.is_site_local):
            return False
        return True
    if (not ip_obj.is_global
            or ip_obj.is_private
            or ip_obj.is_loopback
            or ip_obj.is_link_local
            or ip_obj.is_multicast
            or ip_obj.is_reserved
            or ip_obj.is_unspecified):
        return False
    for blocked in (
        "0.0.0.0/8",
        "100.64.0.0/10",
        "192.0.0.0/24",
        "192.0.2.0/24",
        "198.18.0.0/15",
        "198.51.100.0/24",
        "203.0.113.0/24",
    ):
        if ip_obj in ipaddress_mod.IPv4Network(blocked):
            return False
    return True


def validate_webhook_url(url):
    """Validate an outbound webhook URL purely offline with SSRF protections.

    Returns ``(True, "ok")`` or ``(False, reason_code)`` without performing any
    network or DNS lookups and without echoing the raw URL, credentials, or path
    in ``reason_code``.
    """
    if not isinstance(url, str):
        return False, "invalid_type"
    if not url:
        return False, "empty"
    if len(url) > _MAX_WEBHOOK_URL_LEN:
        return False, "too_long"

    import unicodedata
    for ch in url:
        if ch.isspace():
            return False, "contains_whitespace"
        cat = unicodedata.category(ch)
        if ord(ch) < 0x20 or ord(ch) == 0x7F or cat in ("Cc", "Cf", "Zs", "Zl", "Zp"):
            return False, "invalid_control_char"
    if "\\" in url:
        return False, "backslash_not_allowed"

    from urllib.parse import urlsplit
    import ipaddress

    try:
        parts = urlsplit(url)
    except ValueError:
        return False, "invalid_url"

    if parts.scheme != "https":
        return False, "scheme_not_https"
    netloc = parts.netloc
    if not netloc:
        return False, "missing_host"
    if parts.username is not None or parts.password is not None or "@" in netloc:
        return False, "embedded_credentials"

    # Reject empty/malformed ports (e.g. ``host:``, ``host:0``, ``host:abc``).
    if netloc.startswith("["):
        close_idx = netloc.find("]")
        if close_idx < 0:
            return False, "invalid_host"
        after_bracket = netloc[close_idx + 1:]
        if after_bracket:
            port_text = after_bracket[1:]
            if (
                not after_bracket.startswith(":")
                or not (port_text.isascii() and port_text.isdigit())
                or port_text.startswith("0")
            ):
                return False, "invalid_port"
    elif ":" in netloc:
        host_part, sep, port_part = netloc.partition(":")
        if (
            not host_part
            or not sep
            or not (port_part.isascii() and port_part.isdigit())
            or port_part.startswith("0")
        ):
            return False, "invalid_port"

    try:
        port = parts.port
    except ValueError:
        return False, "invalid_port"
    if port is not None and not (1 <= port <= 65535):
        return False, "invalid_port"

    host = parts.hostname
    if not host:
        return False, "missing_host"
    if "%" in host:
        return False, "invalid_host"

    host_check = host[:-1] if host.endswith(".") else host
    if not host_check or host_check.startswith(".") or host_check.endswith(".") or ".." in host_check:
        return False, "invalid_host"
    if not host_check.isascii():
        return False, "invalid_host"

    # Try strict IP literal parsing first (covers standard IPv4 and IPv6).
    try:
        ip_obj = ipaddress.ip_address(host_check)
    except ValueError:
        ip_obj = None
    if ip_obj is not None:
        if host.endswith("."):
            return False, "invalid_host"
        if not _is_public_ip_address(ip_obj, ipaddress):
            return False, "non_public_ip"
        return True, "ok"

    labels = host_check.split(".")
    # Reject decimal/hex/octal integer IP bypasses and non-canonical dotted IPs.
    if all(_NUMERIC_LABEL_RE.match(label) for label in labels):
        return False, "non_standard_ip"
    if _NUMERIC_LABEL_RE.match(labels[-1]):
        return False, "non_standard_ip"

    if host_check == "localhost" or host_check.endswith(".localhost"):
        return False, "local_host"
    if host_check.endswith(".internal"):
        return False, "internal_host"
    if host_check.endswith(_FORBIDDEN_HOST_SUFFIXES):
        return False, "local_host"
    if len(labels) < 2:
        return False, "single_label_host"
    if len(host_check) > 253:
        return False, "invalid_host"
    for label in labels:
        if not _DNS_LABEL_RE.match(label):
            return False, "invalid_host"

    return True, "ok"


def _replace_webhook_kv_secret(match):
    kq = match.group("kq")
    key = match.group("key")
    sep = match.group("sep")
    if match.group("dq") is not None:
        return f'{kq}{key}{kq}{sep}"[redacted]"'
    if match.group("sq") is not None:
        return f"{kq}{key}{kq}{sep}'[redacted]'"
    return f"{kq}{key}{kq}{sep}[redacted]"


def _scrub_webhook_text(value, *, max_len=_MAX_TEXT_LEN, raw_session=None):
    """Strip escape/control/bidi chars and redact local paths and secrets."""
    if value is None or isinstance(value, bool):
        return ""
    import unicodedata

    cleaned = str(value)
    cleaned = _WEBHOOK_OSC_RE.sub("", cleaned)
    cleaned = _WEBHOOK_DCS_APC_PM_RE.sub("", cleaned)
    cleaned = _WEBHOOK_CHARSET_RE.sub("", cleaned)
    cleaned = _WEBHOOK_CSI_RE.sub("", cleaned)
    cleaned = _WEBHOOK_SINGLE_ESC_RE.sub("", cleaned)
    cleaned = _WEBHOOK_LINE_BREAKS_RE.sub(" ", cleaned)
    cleaned = "".join(
        ch for ch in cleaned
        if unicodedata.category(ch) not in ("Cc", "Cf")
    )
    cleaned = _WEBHOOK_URL_SECRET_RE.sub("[redacted]", cleaned)
    cleaned = _WEBHOOK_URL_USERINFO_RE.sub(r"\1[redacted]@", cleaned)
    cleaned = _WEBHOOK_FILE_URI_RE.sub("[redacted]", cleaned)
    cleaned = _WEBHOOK_UNC_RE.sub("[redacted]", cleaned)
    cleaned = _WEBHOOK_UNC_FWD_RE.sub("[redacted]", cleaned)
    cleaned = _WEBHOOK_WIN_ABS_RE.sub("[redacted]", cleaned)
    cleaned = _WEBHOOK_WIN_ROOT_BS_RE.sub("[redacted]", cleaned)
    cleaned = _WEBHOOK_POSIX_ROOT_RE.sub("[redacted]", cleaned)
    cleaned = _WEBHOOK_TILDE_PATH_RE.sub("[redacted]", cleaned)
    cleaned = _WEBHOOK_POSIX_MULTI_RE.sub("[redacted]", cleaned)
    cleaned = _WEBHOOK_AUTH_BEARER_RE.sub(r"\1[redacted]", cleaned)
    cleaned = _WEBHOOK_BEARER_RE.sub(r"\1[redacted]", cleaned)
    cleaned = _WEBHOOK_KNOWN_SECRET_RE.sub("[redacted]", cleaned)
    cleaned = _WEBHOOK_QUERY_SECRET_RE.sub(r"\g<prefix>\g<key>\g<sep>[redacted]", cleaned)
    cleaned = _WEBHOOK_KV_SECRET_RE.sub(_replace_webhook_kv_secret, cleaned)
    if isinstance(raw_session, str) and raw_session:
        cleaned = cleaned.replace(raw_session, "[redacted]")
    cleaned = " ".join(cleaned.split())
    if len(cleaned) > max_len:
        cleaned = cleaned[:max_len].rstrip()
    return cleaned


def _escape_slack_mrkdwn(text):
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _ensure_ascii_text(text):
    """Normalize common Unicode punctuation and enforce strict ASCII output."""
    normalized = (
        str(text)
        .replace("\u2013", "-")
        .replace("\u2014", "-")
        .replace("\u2192", "->")
        .replace("\u2018", "'")
        .replace("\u2019", "'")
        .replace("\u201c", '"')
        .replace("\u201d", '"')
        .replace("\u2026", "...")
    )
    return normalized.encode("ascii", errors="replace").decode("ascii")


def _escape_webhook_markdown(text):
    """Escape Markdown, HTML, and mention syntax in untrusted alert fields."""
    out = str(text)
    out = out.replace("\\", "\\\\")
    out = out.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    for ch in ("`", "*", "_", "~", "[", "]", "!", "#", "|"):
        out = out.replace(ch, "\\" + ch)
    return out


def _truncate_utf8_bytes(text, max_bytes):
    """Truncate plain/escaped ``text`` cleanly on a UTF-8 char boundary.

    Not HTML-tag aware: callers embedding fixed markup (such as a short
    leading ``<font>`` tag) must keep it well within ``max_bytes``.
    """
    raw = str(text).encode("utf-8")
    if len(raw) <= max_bytes:
        return str(text)
    trimmed = raw[:max_bytes].decode("utf-8", errors="ignore").rstrip()
    trimmed = _TRAILING_PARTIAL_ENTITY_RE.sub("", trimmed)
    bs_count = len(trimmed) - len(trimmed.rstrip("\\"))
    if bs_count % 2 == 1:
        trimmed = trimmed[:-1]
    return trimmed.rstrip()


def _norm_webhook_usd(raw, *, default=None):
    """Normalize a USD value to a finite non-negative float (``-0.0`` -> ``0.0``)."""
    if raw is None or isinstance(raw, bool):
        return default
    if isinstance(raw, str):
        text = raw.strip()
        if not text or len(text) > _MAX_THRESHOLD_LEN or "_" in text:
            return default
        try:
            dec = Decimal(text)
        except (InvalidOperation, ValueError, OverflowError):
            return default
    else:
        dec = _to_finite_nonneg_decimal(raw)
        if dec is None:
            return default
    if not dec.is_finite() or dec < 0 or dec > _MAX_SAFE_COST:
        return default
    val = _safe_float(dec, default=None)
    if val is None or not math.isfinite(val) or val < 0:
        return default
    val = round(val, 2)
    if not math.isfinite(val) or val == 0.0:
        return 0.0
    return val


def _extract_webhook_alert(alert_event, *, is_zh):
    """Extract a strictly allowlisted, privacy-scrubbed summary from ``alert_event``."""
    raw_session = None
    if isinstance(alert_event, AlertEvent):
        (src, raw_session), cost_val, base_val, rsn = alert_event
        raw = {
            "source": src,
            "cost": cost_val,
            "baseline": base_val,
            "reason": rsn,
            "severity": getattr(alert_event, "severity", SEVERITY_WARNING),
            "session_key": _session_key(src, raw_session),
        }
    elif isinstance(alert_event, dict):
        raw = alert_event
        if isinstance(raw.get("session_id"), str) and raw.get("session_id"):
            raw_session = raw["session_id"]
        elif isinstance(raw.get("session"), str) and raw.get("session"):
            raw_session = raw["session"]
    else:
        raw = {}

    severity = _normalize_webhook_severity(raw.get("severity"))

    rule_raw = raw.get("rule") if raw.get("rule") is not None else raw.get("reason")
    rule = "p99"
    if isinstance(rule_raw, str):
        cleaned_rule = _scrub_webhook_text(rule_raw, max_len=32, raw_session=raw_session).lower()
        if cleaned_rule in ("p99", "absolute") or _SAFE_RULE_RE.match(cleaned_rule):
            rule = cleaned_rule

    source = "unknown"
    tool_label = "Unknown"
    raw_source = raw.get("source")
    raw_tool = raw.get("tool")
    raw_label = raw.get("label")
    if isinstance(raw_source, str) and raw_source in source_registry.BY_NAME:
        source = raw_source
        tool_label = source_registry.BY_NAME[raw_source].label
    elif isinstance(raw_tool, str) and raw_tool.strip():
        cleaned_tool = _scrub_webhook_text(raw_tool, max_len=64, raw_session=raw_session)
        lower_tool = cleaned_tool.lower()
        if lower_tool in source_registry.BY_NAME:
            source = lower_tool
            tool_label = source_registry.BY_NAME[lower_tool].label
        elif cleaned_tool and cleaned_tool != "[redacted]":
            tool_label = _source_label(cleaned_tool)
    elif raw_label is not None:
        cleaned_label = _scrub_webhook_text(raw_label, max_len=64, raw_session=raw_session)
        if cleaned_label and cleaned_label != "[redacted]":
            tool_label = _source_label(cleaned_label)

    model = None
    raw_model = raw.get("model")
    if isinstance(raw_model, str):
        cleaned_model = _scrub_webhook_text(raw_model, max_len=64, raw_session=raw_session)
        if (cleaned_model
                and cleaned_model != "[redacted]"
                and "/" not in cleaned_model
                and "\\" not in cleaned_model
                and ":" not in cleaned_model):
            model = cleaned_model

    session_key = None
    raw_skey = raw.get("session_key")
    if isinstance(raw_skey, str) and _SESSION_KEY_RE.match(raw_skey):
        session_key = raw_skey

    raw_cost = raw.get("cost_usd") if raw.get("cost_usd") is not None else raw.get("cost")
    cost_usd = _norm_webhook_usd(raw_cost, default=0.0)
    raw_thr = raw.get("threshold_usd") if raw.get("threshold_usd") is not None else raw.get("threshold")
    threshold_usd = _norm_webhook_usd(raw_thr, default=None)
    raw_base = raw.get("baseline_usd") if raw.get("baseline_usd") is not None else raw.get("baseline")
    baseline_usd = _norm_webhook_usd(raw_base, default=None)

    timestamp = None
    raw_ts = raw.get("timestamp") if raw.get("timestamp") is not None else raw.get("at")
    if isinstance(raw_ts, str):
        cleaned_ts = _scrub_webhook_text(raw_ts, max_len=64, raw_session=raw_session)
        if cleaned_ts and _SAFE_ISO_TS_RE.match(cleaned_ts):
            timestamp = cleaned_ts

    msg_raw = raw.get("message")
    summary_msg = _scrub_webhook_text(msg_raw, max_len=_MAX_TEXT_LEN, raw_session=raw_session)
    if not summary_msg:
        if is_zh:
            if threshold_usd is not None and threshold_usd > 0:
                summary_msg = f"{tool_label} 会话费用告警：${cost_usd:,.2f}（阈值 ${threshold_usd:,.2f}）"
            elif baseline_usd is not None and baseline_usd > 0:
                summary_msg = f"{tool_label} 会话费用告警：${cost_usd:,.2f}（基线 ${baseline_usd:,.2f}）"
            else:
                summary_msg = f"{tool_label} 会话费用告警：${cost_usd:,.2f}"
        else:
            if threshold_usd is not None and threshold_usd > 0:
                summary_msg = f"{tool_label} session spend alert: ${cost_usd:,.2f} (threshold ${threshold_usd:,.2f})"
            elif baseline_usd is not None and baseline_usd > 0:
                summary_msg = f"{tool_label} session spend alert: ${cost_usd:,.2f} (baseline ${baseline_usd:,.2f})"
            else:
                summary_msg = f"{tool_label} session spend alert: ${cost_usd:,.2f}"

    return {
        "severity": severity,
        "rule": rule,
        "source": source,
        "tool": tool_label,
        "model": model,
        "session_key": session_key,
        "cost_usd": cost_usd,
        "threshold_usd": threshold_usd,
        "baseline_usd": baseline_usd,
        "message": summary_msg,
        "timestamp": timestamp,
    }


def format_webhook_payload(alert_event, *, target="generic", lang="en"):
    """Format a spend alert into a strict, privacy-scrubbed webhook payload.

    Supports ``target`` values ``"generic"`` (``schema_version: 1``),
    ``"slack"`` (Block Kit), ``"discord"`` (Embed), ``"feishu"``
    (interactive card with ``plain_text`` fields), ``"wecom"`` (WeCom
    Markdown), and ``"dingtalk"`` (DingTalk Markdown with
    ``at.isAtAll: False``) in ``"en"`` or ``"zh"``.  Normalizes severity
    consistently to ``"info"``, ``"warning"`` (alias ``"warn"``), or
    ``"critical"`` for both :class:`AlertEvent` and ``dict`` inputs.
    Performs zero network I/O and guarantees strict JSON serializability
    (``json.dumps(..., allow_nan=False)``).
    """
    if not isinstance(target, str):
        raise ValueError(
            "unsupported webhook target: expected 'generic', 'slack', 'discord', 'feishu', 'wecom', or 'dingtalk'"
        )
    norm_target = target.strip().lower()
    if norm_target not in _WEBHOOK_TARGETS:
        safe_target = _scrub_webhook_text(norm_target, max_len=32)
        raise ValueError(
            f"unsupported webhook target {safe_target!r}: "
            "expected 'generic', 'slack', 'discord', 'feishu', 'wecom', or 'dingtalk'"
        )

    is_zh = isinstance(lang, str) and lang.strip().lower().startswith("zh")
    lang_code = "zh" if is_zh else "en"
    summary = _extract_webhook_alert(alert_event, is_zh=is_zh)

    if norm_target == "generic":
        return {
            "schema_version": WEBHOOK_SCHEMA_VERSION,
            "event": "spend_alert",
            "severity": summary["severity"],
            "rule": summary["rule"],
            "source": summary["source"],
            "tool": summary["tool"],
            "model": summary["model"],
            "session_key": summary["session_key"],
            "cost_usd": summary["cost_usd"],
            "threshold_usd": summary["threshold_usd"],
            "baseline_usd": summary["baseline_usd"],
            "message": summary["message"],
            "timestamp": summary["timestamp"],
            "lang": lang_code,
        }

    if is_zh:
        sev_label = {
            SEVERITY_CRITICAL: "严重",
            SEVERITY_WARNING: "警告",
            SEVERITY_INFO: "提示",
        }.get(summary["severity"], "警告")
        title = f"Tokens 费用告警（{sev_label}）"
        pairs = [
            ("级别", sev_label),
            ("规则", summary["rule"]),
            ("工具", summary["tool"]),
            ("费用", f"${summary['cost_usd']:,.2f}"),
        ]
        if summary["threshold_usd"] is not None:
            pairs.append(("阈值", f"${summary['threshold_usd']:,.2f}"))
        if summary["baseline_usd"] is not None:
            pairs.append(("基线", f"${summary['baseline_usd']:,.2f}"))
        if summary["model"] is not None:
            pairs.append(("模型", summary["model"]))
        if summary["session_key"] is not None:
            pairs.append(("会话键", summary["session_key"]))
        if summary["timestamp"] is not None:
            pairs.append(("时间", summary["timestamp"]))
    else:
        sev_label = {
            SEVERITY_CRITICAL: "Critical",
            SEVERITY_WARNING: "Warning",
            SEVERITY_INFO: "Info",
        }.get(summary["severity"], "Warning")
        title = f"Tokens Spend Alert ({sev_label})"
        pairs = [
            ("Severity", sev_label),
            ("Rule", summary["rule"]),
            ("Tool", summary["tool"]),
            ("Spend", f"${summary['cost_usd']:,.2f}"),
        ]
        if summary["threshold_usd"] is not None:
            pairs.append(("Threshold", f"${summary['threshold_usd']:,.2f}"))
        if summary["baseline_usd"] is not None:
            pairs.append(("Baseline", f"${summary['baseline_usd']:,.2f}"))
        if summary["model"] is not None:
            pairs.append(("Model", summary["model"]))
        if summary["session_key"] is not None:
            pairs.append(("Session", summary["session_key"]))
        if summary["timestamp"] is not None:
            pairs.append(("Time", summary["timestamp"]))

    fallback_text = f"{title}: {summary['message']}"

    if norm_target == "slack":
        slack_fields = [
            {
                "type": "mrkdwn",
                "text": f"*{label}*\n{_escape_slack_mrkdwn(val)}",
            }
            for label, val in pairs[:10]
        ]
        return {
            "text": _escape_slack_mrkdwn(fallback_text),
            "blocks": [
                {
                    "type": "header",
                    "text": {"type": "plain_text", "text": title[:150], "emoji": False},
                },
                {
                    "type": "section",
                    "text": {
                        "type": "mrkdwn",
                        "text": _escape_slack_mrkdwn(summary["message"])[:3000],
                    },
                },
                {
                    "type": "section",
                    "fields": slack_fields,
                },
            ],
        }

    if norm_target == "feishu":
        return {
            "msg_type": "interactive",
            "card": {
                "config": {"wide_screen_mode": True},
                "header": {
                    "title": {"tag": "plain_text", "content": title[:150]},
                    "template": _FEISHU_TEMPLATES.get(summary["severity"], "orange"),
                },
                "elements": [
                    {
                        "tag": "div",
                        "text": {"tag": "plain_text", "content": summary["message"][:2000]},
                    },
                    {
                        "tag": "div",
                        "fields": [
                            {
                                "is_short": True,
                                "text": {
                                    "tag": "plain_text",
                                    "content": f"{label}: {val}"[:512],
                                },
                            }
                            for label, val in pairs[:10]
                        ],
                    },
                ],
            },
        }

    if norm_target == "wecom":
        wecom_color = _WECOM_SEVERITY_COLORS.get(summary["severity"], "comment")
        raw_msg = summary["message"] if is_zh else _ensure_ascii_text(summary["message"])
        escaped_msg = _truncate_utf8_bytes(_escape_webhook_markdown(raw_msg), 1200)
        if is_zh:
            header_line = f'### Tokens 费用告警（<font color="{wecom_color}">{sev_label}</font>）'
            sep = "："
        else:
            header_line = f'### Tokens Spend Alert (<font color="{wecom_color}">{sev_label}</font>)'
            sep = ": "
        lines = [header_line, escaped_msg]
        for label, val in pairs[:10]:
            safe_val = val if is_zh else _ensure_ascii_text(val)
            escaped_val = _truncate_utf8_bytes(_escape_webhook_markdown(safe_val), 256)
            lines.append(f"> {label}{sep}{escaped_val}")
        content = _truncate_utf8_bytes("\n".join(lines), _WECOM_MAX_CONTENT_BYTES)
        if not is_zh:
            content = _ensure_ascii_text(content)
        return {
            "msgtype": "markdown",
            "markdown": {
                "content": content,
            },
        }

    if norm_target == "dingtalk":
        dt_title = title if is_zh else _ensure_ascii_text(title)
        dt_title = _scrub_webhook_text(dt_title, max_len=128)
        dt_title_escaped = _escape_webhook_markdown(dt_title)
        raw_msg = summary["message"] if is_zh else _ensure_ascii_text(summary["message"])
        escaped_msg = _truncate_utf8_bytes(_escape_webhook_markdown(raw_msg), 1500)
        sep = "：" if is_zh else ": "
        lines = [f"### {dt_title_escaped}", "", escaped_msg, ""]
        for label, val in pairs[:10]:
            safe_val = val if is_zh else _ensure_ascii_text(val)
            escaped_val = _truncate_utf8_bytes(_escape_webhook_markdown(safe_val), 256)
            lines.append(f"- **{label}**{sep}{escaped_val}")
        text = _truncate_utf8_bytes("\n".join(lines), _DINGTALK_MAX_TEXT_BYTES)
        if not is_zh:
            dt_title = _ensure_ascii_text(dt_title)
            text = _ensure_ascii_text(text)
        return {
            "msgtype": "markdown",
            "markdown": {
                "title": dt_title,
                "text": text,
            },
            "at": {
                "isAtAll": False,
            },
        }

    # target == "discord"
    embed = {
        "title": title[:256],
        "description": summary["message"][:4096],
        "color": _DISCORD_COLORS.get(summary["severity"], _DISCORD_COLORS[SEVERITY_WARNING]),
        "fields": [
            {
                "name": label[:256],
                "value": val[:1024],
                "inline": True,
            }
            for label, val in pairs
        ],
    }
    if summary["timestamp"] is not None:
        embed["timestamp"] = summary["timestamp"]
    return {
        "content": fallback_text[:2000],
        "allowed_mentions": {"parse": []},
        "embeds": [embed],
    }


WEBHOOK_PREVIEW_SCHEMA = "tokens.alert_webhook_preview.v1"
_MD_MAX_COUNT = 10**12
_MD_MAX_ROWS_LIMIT = 1000
_MD_PATH_STOP_CHARS = frozenset("'\"<>|;,]}`")
_MD_PATH_CONNECTORS = frozenset({
    "and", "or", "with", "from", "for", "to", "in", "on", "at",
    "is", "was", "by", "of", "see", "via", "then", "also",
})
_MD_PATH_PREFIX_STOP = re.compile(
    r"(?i)^(?:https?://|file:|sk-|gh[pousr]_|Bearer\b|token=|access[_-]?token=|api[_-]?key=|key=|sign(?:ature)?=|password=|secret=)"
)
_MD_PATH_EXT_RE = re.compile(r"\.[A-Za-z0-9]{1,8}$")
_MD_ANSI_CHARSET_RE = re.compile(r"\x1b[()*+][ -~]")
_MD_ANSI_CSI_RE = re.compile(r"(?:\x1b\[|\x9b)[0-?]*[ -/]*[@-~]?")
_MD_ANSI_OSC_RE = re.compile(r"(?:\x1b\]|\x9d)[^\x07\x1b\x9c]*(?:\x07|\x1b\\|\x9c|$)")
_MD_ANSI_DCS_RE = re.compile(
    r"(?:\x1b[PX^_]|\x90|\x98|\x9e|\x9f)[^\x1b\x9c]*(?:\x1b\\|\x9c|$)"
)
_MD_ANSI_SINGLE_ESC_RE = re.compile(r"\x1b[@-Z\\-_]")
_MD_LINE_BREAKS_RE = re.compile(r"[\r\n\t\x85\u2028\u2029]+")
_MD_HTTP_URL_RE = re.compile(r"(?i)\bhttps?://[^\s'\"<>|;,)\]`\\]+")
_MD_URL_PLACEHOLDER_RE = re.compile(r"\x00U([0-9]{1,7})\x00")
_MD_URL_USERINFO_RE = re.compile(r"(?i)^(https?://)[^/?#@\s]+@")
_MD_SENSITIVE_ROOT_IN_URL_RE = re.compile(
    r"(?i)/(?:Users|home|root|tmp|var|private|etc|opt|usr|Library|System)(?:/|$)"
)
_MD_KNOWN_SECRET_RE = re.compile(
    r"\b(?:"
    r"sk-[A-Za-z0-9_-]{4,}"
    r"|(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{6,}"
    r"|github_pat_[A-Za-z0-9_]{12,}"
    r"|AIza[0-9A-Za-z_-]{16,}"
    r"|xox[baprs]-[A-Za-z0-9-]{8,}"
    r"|AKIA[0-9A-Z]{16}"
    r"|eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"
    r")\b"
)
_MD_PATH_START_RE = re.compile(
    r"(?i)"
    r"(?P<file>\bfile:[^\s'\"<>|;,)\]`]*)"
    r"|(?P<unc>\\\\[^\\/\s'\"<>|;,)\]`]+\\[^\\/\s'\"<>|;,)\]`]+(?:\\[^\s'\"<>|;,)\]`]*)?)"
    r"|(?P<uncfwd>//[^\\/\s'\"<>|;,)\]`]+/[^\\/\s'\"<>|;,)\]`]+(?:/[^\s'\"<>|;,)\]`]*)?)"
    r"|(?P<win>(?<![A-Za-z0-9])[A-Za-z]:[\\/][^\s'\"<>|;,)\]`]*)"
    r"|(?P<winroot>\\(?:Users|home|root|tmp|var|private|etc|opt|usr|Library|System)(?:\\[^\s'\"<>|;,)\]`]*|\b))"
    r"|(?P<posixroot>/(?:Users|home|root|tmp|var|private|etc|opt|usr|Library|System)(?:/[^\s'\"<>|;,)\]`]*|\b))"
    r"|(?P<tilde>(?<![A-Za-z0-9_~-])~[^\s/\\:'\"<>|;,)\]`~]{0,64}[\\/][^\s'\"<>|;,)\]`]*)"
    r"|(?P<posixmulti>(?<![A-Za-z0-9_.\-:])/(?:[^\s/'\"<>|;,)\]`]+/)+[^\s'\"<>|;,)\]`]*)"
)
_MD_LEFT_PREFIX_CHARS = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_.:-")
_MD_SEVERITY_BUCKETS = ("critical", "high", "warn", "info")
_MD_SEVERITY_MAP = {
    "critical": "critical",
    "crit": "critical",
    "fatal": "critical",
    "error": "critical",
    "high": "high",
    "alert": "high",
    "warn": "warn",
    "warning": "warn",
    "medium": "warn",
    "info": "info",
    "low": "info",
    "notice": "info",
}
_MD_BADGE_EN = {
    "none": "CLEAR",
    "info": "WARN",
    "warn": "WARN",
    "high": "ALERT",
    "critical": "CRITICAL",
}
_MD_BADGE_ZH = {
    "none": "正常",
    "info": "警告",
    "warn": "警告",
    "high": "告警",
    "critical": "严重",
}
_MD_SEV_LABEL_ZH = {
    "critical": "严重",
    "high": "高",
    "warn": "警告",
    "info": "提示",
}


def _consume_md_path_tail(text, start, initial_paren_depth=0):
    """Consume space-separated multi-word path continuations in O(N) time.

    Tracks balanced parentheses inside path segments so real directory names
    like ``Program Files (x86)`` and ``My (Work)`` are consumed completely
    while an unmatched closing ``)`` (e.g. ``(see path/to/a.txt)``) still
    terminates the path cleanly.
    """
    n = len(text)
    best_end = start
    idx = start
    plain_run = 0
    paren_depth = max(0, initial_paren_depth)

    # Continue immediately if the head match stopped at a balanced ')' inside a segment.
    if paren_depth > 0 and idx < n and text[idx] == ")":
        tok_start = idx
        while idx < n and not text[idx].isspace() and text[idx] not in _MD_PATH_STOP_CHARS:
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
        if text[idx] in _MD_PATH_STOP_CHARS:
            break
        if text[idx] == ")" and paren_depth == 0:
            break
        tok_start = idx
        while idx < n and not text[idx].isspace() and text[idx] not in _MD_PATH_STOP_CHARS:
            ch = text[idx]
            if ch == "(":
                paren_depth += 1
            elif ch == ")":
                if paren_depth > 0:
                    paren_depth -= 1
                else:
                    break
            idx += 1
        tok = text[tok_start:idx]
        if not tok:
            break
        if _MD_PATH_PREFIX_STOP.match(tok):
            break
        if tok.lower() in _MD_PATH_CONNECTORS:
            break
        if "/" in tok or "\\" in tok:
            best_end = idx
            plain_run = 0
            continue
        if _MD_PATH_EXT_RE.search(tok):
            best_end = idx
            plain_run = 0
            continue
        if tok.endswith("."):
            break
        plain_run += 1
        if plain_run > 6:
            break
    return best_end


def _redact_md_local_paths(text):
    """Redact local filesystem paths in strictly linear time."""
    if not text:
        return ""
    out = []
    cursor = 0
    n = len(text)
    while cursor < n:
        match = _MD_PATH_START_RE.search(text, cursor)
        if match is None:
            out.append(text[cursor:])
            break
        start = match.start()
        end = match.end()
        group = match.lastgroup
        if group == "posixroot":
            # Expand left over short non-delimiter prefixes (e.g. ``prefix/root/`` or ``dir:/TMP/``).
            left = start
            while left > cursor and text[left - 1] in _MD_LEFT_PREFIX_CHARS:
                left -= 1
            start = left
        if group in ("file", "unc", "uncfwd", "win", "winroot", "posixroot", "tilde"):
            head_seg = text[start:end]
            init_depth = max(0, head_seg.count("(") - head_seg.count(")"))
            end = _consume_md_path_tail(text, end, initial_paren_depth=init_depth)
        out.append(text[cursor:start])
        out.append("[redacted]")
        cursor = end
    return "".join(out)


def _scrub_markdown_text(value, *, max_len=_MAX_TEXT_LEN, raw_secrets=()):
    """Strip ANSI/C1/bidi/controls and redact local paths, secrets, and raw sessions."""
    if value is None or isinstance(value, bool):
        return ""
    import unicodedata

    cleaned = str(value)
    cleaned = _MD_ANSI_OSC_RE.sub("", cleaned)
    cleaned = _MD_ANSI_DCS_RE.sub("", cleaned)
    cleaned = _MD_ANSI_CHARSET_RE.sub("", cleaned)
    cleaned = _MD_ANSI_CSI_RE.sub("", cleaned)
    cleaned = _MD_ANSI_SINGLE_ESC_RE.sub("", cleaned)
    cleaned = _MD_LINE_BREAKS_RE.sub(" ", cleaned)
    cleaned = "".join(
        ch for ch in cleaned
        if unicodedata.category(ch) not in ("Cc", "Cf")
    )
    # Redact webhook secret URLs before protecting benign https/http URLs.
    cleaned = _WEBHOOK_URL_SECRET_RE.sub("[redacted]", cleaned)

    saved_urls = []

    def _protect_url(match):
        url = match.group(0)
        if _MD_SENSITIVE_ROOT_IN_URL_RE.search(url):
            return url
        safe_url = _MD_URL_USERINFO_RE.sub(r"\1[redacted]@", url)
        idx = len(saved_urls)
        saved_urls.append(safe_url)
        return f"\x00U{idx}\x00"

    cleaned = _MD_HTTP_URL_RE.sub(_protect_url, cleaned)
    cleaned = _redact_md_local_paths(cleaned)

    if saved_urls:
        def _restore_url(match):
            idx = int(match.group(1))
            return saved_urls[idx] if idx < len(saved_urls) else match.group(0)

        cleaned = _MD_URL_PLACEHOLDER_RE.sub(_restore_url, cleaned)

    cleaned = _WEBHOOK_AUTH_BEARER_RE.sub(r"\1[redacted]", cleaned)
    cleaned = _WEBHOOK_BEARER_RE.sub(r"\1[redacted]", cleaned)
    cleaned = _MD_KNOWN_SECRET_RE.sub("[redacted]", cleaned)
    cleaned = _WEBHOOK_QUERY_SECRET_RE.sub(r"\g<prefix>\g<key>\g<sep>[redacted]", cleaned)
    cleaned = _WEBHOOK_KV_SECRET_RE.sub(_replace_webhook_kv_secret, cleaned)
    for secret in raw_secrets:
        if isinstance(secret, str) and secret:
            cleaned = cleaned.replace(secret, "[redacted]")
    cleaned = " ".join(cleaned.split())
    if len(cleaned) > max_len:
        cleaned = cleaned[:max_len].rstrip()
    return cleaned


def _md_ensure_cp1252(text):
    """Normalize punctuation and enforce strict cp1252 encodability for EN output."""
    normalized = (
        str(text)
        .replace("\u2013", "-")
        .replace("\u2014", "-")
        .replace("\u2192", "->")
        .replace("\u2018", "'")
        .replace("\u2019", "'")
        .replace("\u201c", '"')
        .replace("\u201d", '"')
        .replace("\u2026", "...")
    )
    return normalized.encode("cp1252", errors="replace").decode("cp1252")


def _is_cp1252_text(text):
    try:
        text.encode("cp1252")
        return True
    except UnicodeEncodeError:
        return False


def _md_cell(value, *, is_zh, max_len=_MAX_TEXT_LEN, raw_secrets=()):
    """Sanitize and escape a Markdown table cell (``\\``, ``|``, `` ` ``)."""
    text = _scrub_markdown_text(value, max_len=max_len, raw_secrets=raw_secrets)
    if not is_zh:
        text = _md_ensure_cp1252(text)
    return text.replace("\\", "\\\\").replace("|", "\\|").replace("`", "\\`")


def _safe_nonneg_int(raw, *, default=0):
    """Convert a strictly non-negative bounded int (rejecting bool/float/str/NaN/Inf)."""
    if isinstance(raw, bool) or not isinstance(raw, int):
        return default
    if raw < 0 or raw > _MD_MAX_COUNT:
        return default
    return raw


def _normalize_md_max_rows(max_rows):
    """Normalize ``max_rows`` safely, falling back to ``MAX_RECENT`` on bad inputs."""
    if isinstance(max_rows, bool) or max_rows is None:
        return MAX_RECENT
    if isinstance(max_rows, int):
        if max_rows <= 0:
            return MAX_RECENT
        return min(max_rows, _MD_MAX_ROWS_LIMIT)
    if isinstance(max_rows, float):
        if not math.isfinite(max_rows) or max_rows < 1:
            return MAX_RECENT
        return min(int(max_rows), _MD_MAX_ROWS_LIMIT)
    return MAX_RECENT


def _normalize_md_severity(raw, *, default="warn"):
    if not isinstance(raw, str):
        return default
    cleaned = raw.strip().lower()
    return _MD_SEVERITY_MAP.get(cleaned, default)


def _format_usd_clean(raw, *, default=0.0):
    val = _norm_webhook_usd(raw, default=default)
    if val is None or val == 0.0:
        return "$0.00"
    return f"${val:,.2f}"


def _extract_md_event(item, *, is_zh):
    """Extract a privacy-scrubbed display row from one alert event entry."""
    raw_secrets = []
    if isinstance(item, AlertEvent):
        (src, raw_session), cost_val, base_val, rsn = item
        if isinstance(raw_session, str) and raw_session:
            raw_secrets.append(raw_session)
        raw = {
            "source": src,
            "cost": cost_val,
            "baseline": base_val,
            "reason": rsn,
            "severity": getattr(item, "severity", SEVERITY_WARNING),
        }
    elif isinstance(item, dict):
        raw = item
        for key in ("raw_session", "session_id", "session"):
            val = raw.get(key)
            if isinstance(val, str) and val:
                raw_secrets.append(val)
        skey = raw.get("session_key")
        if isinstance(skey, str) and skey and not _SESSION_KEY_RE.match(skey):
            raw_secrets.append(skey)
    else:
        return None

    severity = _normalize_md_severity(raw.get("severity"), default="warn")

    src_label = "Unknown"
    raw_source = raw.get("source")
    raw_tool = raw.get("tool")
    raw_label = raw.get("label")
    if isinstance(raw_source, str) and raw_source in source_registry.BY_NAME:
        src_label = source_registry.BY_NAME[raw_source].label
    elif isinstance(raw_label, str) and raw_label.strip():
        cleaned = _scrub_markdown_text(raw_label, max_len=64, raw_secrets=raw_secrets)
        if cleaned and cleaned != "[redacted]":
            src_label = cleaned
    elif isinstance(raw_tool, str) and raw_tool.strip():
        cleaned = _scrub_markdown_text(raw_tool, max_len=64, raw_secrets=raw_secrets)
        lower_tool = cleaned.lower()
        if lower_tool in source_registry.BY_NAME:
            src_label = source_registry.BY_NAME[lower_tool].label
        elif cleaned and cleaned != "[redacted]":
            src_label = cleaned
    elif isinstance(raw_source, str) and raw_source.strip():
        cleaned = _scrub_markdown_text(raw_source, max_len=64, raw_secrets=raw_secrets)
        if cleaned and cleaned != "[redacted]":
            src_label = cleaned

    raw_cost = raw.get("cost_usd") if raw.get("cost_usd") is not None else raw.get("cost")
    cost_usd = _norm_webhook_usd(raw_cost, default=0.0)
    raw_base = raw.get("baseline_usd") if raw.get("baseline_usd") is not None else raw.get("baseline")
    base_usd = _norm_webhook_usd(raw_base, default=None)
    raw_thr = raw.get("threshold_usd") if raw.get("threshold_usd") is not None else raw.get("threshold")
    thr_usd = _norm_webhook_usd(raw_thr, default=None)

    raw_reason = raw.get("reason") if raw.get("reason") is not None else raw.get("rule")
    cleaned_reason = _scrub_markdown_text(raw_reason, max_len=128, raw_secrets=raw_secrets)
    reason_key = cleaned_reason.lower()
    scrubbed_msg = _scrub_markdown_text(raw.get("message"), max_len=_MAX_TEXT_LEN, raw_secrets=raw_secrets)

    if is_zh:
        if scrubbed_msg:
            reason_text = scrubbed_msg
        elif reason_key == "p99":
            if base_usd is not None and base_usd > 0:
                reason_text = f"P99 异常波动（基线 ${base_usd:,.2f}）"
            else:
                reason_text = "P99 异常波动"
        elif reason_key == "absolute":
            if thr_usd is not None and thr_usd > 0:
                reason_text = f"超过绝对阈值（${thr_usd:,.2f}）"
            else:
                reason_text = "超过绝对阈值"
        elif cleaned_reason:
            reason_text = cleaned_reason
        else:
            reason_text = "花费告警"
    else:
        if scrubbed_msg and _is_cp1252_text(scrubbed_msg):
            reason_text = scrubbed_msg
        elif reason_key == "p99":
            if base_usd is not None and base_usd > 0:
                reason_text = f"p99 spike (baseline ${base_usd:,.2f})"
            else:
                reason_text = "p99 spike"
        elif reason_key == "absolute":
            if thr_usd is not None and thr_usd > 0:
                reason_text = f"absolute threshold (${thr_usd:,.2f})"
            else:
                reason_text = "absolute threshold"
        elif cleaned_reason:
            reason_text = cleaned_reason
        elif scrubbed_msg:
            reason_text = scrubbed_msg
        else:
            reason_text = "spend alert"

    return {
        "severity": severity,
        "source": src_label,
        "cost_usd": cost_usd,
        "reason": reason_text,
        "raw_secrets": tuple(raw_secrets),
    }


def _highest_md_severity(counts, *, total=0, hint=None):
    if counts["critical"] > 0:
        return "critical"
    if counts["high"] > 0:
        return "high"
    if counts["warn"] > 0:
        return "warn"
    if counts["info"] > 0:
        return "info"
    if total > 0:
        return _normalize_md_severity(hint, default="warn")
    if isinstance(hint, str):
        norm = hint.strip().lower()
        if norm in _MD_SEVERITY_MAP:
            return _MD_SEVERITY_MAP[norm]
    return "none"


def render_alerts_markdown(report, *, lang="en", max_rows=20):
    """Render alert diagnostics, history summaries, or event lists as GitHub Markdown.

    Accepts output from :func:`simulate_alerts`, :func:`summarize_alert_history`,
    an explicit list/tuple of alert events, or dicts containing ``"alerts"``,
    ``"events"``, or ``"recent"``.  Strictly offline, read-only, privacy-scrubbed,
    and guaranteed ``cp1252``-encodable when ``lang="en"``.
    """
    is_zh = isinstance(lang, str) and lang.strip().lower().startswith("zh")
    limit = _normalize_md_max_rows(max_rows)

    raw_events = None
    is_summary_only = False
    suppressed_cooldown = 0
    threshold_usd = None
    in_window = None
    window_hours = None
    max_cost = None
    hint_severity = None
    counts = {bucket: 0 for bucket in _MD_SEVERITY_BUCKETS}
    total_count = 0

    if isinstance(report, (list, tuple)):
        raw_events = report
    elif isinstance(report, dict):
        if isinstance(report.get("would_fire"), (list, tuple)):
            raw_events = report["would_fire"]
            suppressed = report.get("suppressed")
            if isinstance(suppressed, (list, tuple)):
                suppressed_cooldown = sum(
                    1 for entry in suppressed
                    if isinstance(entry, dict) and entry.get("suppression_reason") == "cooldown"
                )
        elif isinstance(report.get("alerts"), (list, tuple)):
            raw_events = report["alerts"]
        elif isinstance(report.get("events"), (list, tuple)):
            raw_events = report["events"]
        elif isinstance(report.get("recent"), (list, tuple)):
            raw_events = report["recent"]
        else:
            is_summary_only = True

        if "suppressed_cooldown" in report:
            suppressed_cooldown = _safe_nonneg_int(
                report.get("suppressed_cooldown"),
                default=suppressed_cooldown,
            )
        threshold_usd = _norm_webhook_usd(report.get("threshold_usd"), default=None)
        hint_severity = report.get("highest_severity")

        if is_summary_only:
            total_count = _safe_nonneg_int(report.get("total"), default=0)
            by_sev = report.get("by_severity")
            if isinstance(by_sev, dict):
                for raw_key, raw_val in by_sev.items():
                    bucket = _normalize_md_severity(raw_key, default=None)
                    if bucket in counts:
                        counts[bucket] += _safe_nonneg_int(raw_val, default=0)
            if "in_window" in report:
                in_window = _safe_nonneg_int(report.get("in_window"), default=None)
            win_dec = _to_finite_nonneg_decimal(report.get("window_hours"))
            if win_dec is not None and win_dec <= _MAX_HISTORY_WINDOW_HOURS:
                win_val = _safe_float(win_dec, default=None)
                if win_val is not None:
                    window_hours = 0.0 if win_val == 0.0 else win_val
            max_cost = _norm_webhook_usd(report.get("max_cost"), default=None)

    events = []
    if raw_events is not None:
        for item in raw_events:
            extracted = _extract_md_event(item, is_zh=is_zh)
            if extracted is None:
                continue
            events.append(extracted)
            counts[extracted["severity"]] += 1
        total_count = len(events)

    highest = _highest_md_severity(counts, total=total_count, hint=hint_severity)
    badge = _MD_BADGE_ZH[highest] if is_zh else _MD_BADGE_EN[highest]

    lines = []
    if is_zh:
        lines.append(f"### 花费告警 - `{badge}`")
        lines.append("")
        parts = [
            f"告警数：**{total_count}**",
            f"严重：{counts['critical']}",
            f"高：{counts['high']}",
            f"警告：{counts['warn']}",
            f"提示：{counts['info']}",
        ]
        if suppressed_cooldown > 0:
            parts.append(f"冷却抑制：{suppressed_cooldown}")
        if threshold_usd is not None:
            parts.append(f"阈值：{_format_usd_clean(threshold_usd)}")
        if in_window is not None:
            if window_hours is not None:
                win_label = f"{window_hours:g}h"
                parts.append(f"窗口内（{win_label}）：{in_window}")
            else:
                parts.append(f"窗口内：{in_window}")
        if max_cost is not None and total_count > 0:
            parts.append(f"最高花费：{_format_usd_clean(max_cost)}")
        lines.append(" | ".join(parts))
        lines.append("")

        if events:
            lines.append("| 级别 | 来源 | 估算花费 | 原因 |")
            lines.append("| --- | --- | ---: | --- |")
            for ev in events[:limit]:
                sev_cell = _md_cell(_MD_SEV_LABEL_ZH[ev["severity"]], is_zh=True, max_len=16)
                src_cell = _md_cell(ev["source"], is_zh=True, max_len=64, raw_secrets=ev["raw_secrets"])
                cost_cell = _format_usd_clean(ev["cost_usd"])
                reason_cell = _md_cell(ev["reason"], is_zh=True, max_len=_MAX_TEXT_LEN, raw_secrets=ev["raw_secrets"])
                lines.append(f"| {sev_cell} | {src_cell} | {cost_cell} | {reason_cell} |")
            overflow = len(events) - limit
            if overflow > 0:
                lines.append("")
                lines.append(f"_... 另有 {overflow} 条_")
        elif total_count == 0:
            lines.append("一切正常，未触发花费告警。")
    else:
        lines.append(f"### Spend Alerts - `{badge}`")
        lines.append("")
        parts = [
            f"Events: **{total_count}**",
            f"critical: {counts['critical']}",
            f"high: {counts['high']}",
            f"warn: {counts['warn']}",
            f"info: {counts['info']}",
        ]
        if suppressed_cooldown > 0:
            parts.append(f"cooldown suppressed: {suppressed_cooldown}")
        if threshold_usd is not None:
            parts.append(f"threshold: {_format_usd_clean(threshold_usd)}")
        if in_window is not None:
            if window_hours is not None:
                win_label = f"{window_hours:g}h"
                parts.append(f"in window ({win_label}): {in_window}")
            else:
                parts.append(f"in window: {in_window}")
        if max_cost is not None and total_count > 0:
            parts.append(f"max spend: {_format_usd_clean(max_cost)}")
        lines.append(" | ".join(parts))
        lines.append("")

        if events:
            lines.append("| Severity | Source | Est. Spend | Reason |")
            lines.append("| --- | --- | ---: | --- |")
            for ev in events[:limit]:
                sev_cell = _md_cell(ev["severity"], is_zh=False, max_len=16)
                src_cell = _md_cell(ev["source"], is_zh=False, max_len=64, raw_secrets=ev["raw_secrets"])
                cost_cell = _format_usd_clean(ev["cost_usd"])
                reason_cell = _md_cell(ev["reason"], is_zh=False, max_len=_MAX_TEXT_LEN, raw_secrets=ev["raw_secrets"])
                lines.append(f"| {sev_cell} | {src_cell} | {cost_cell} | {reason_cell} |")
            overflow = len(events) - limit
            if overflow > 0:
                lines.append("")
                lines.append(f"_... and {overflow} more_")
        elif total_count == 0:
            lines.append("All clear - no spend alerts triggered.")

    output = "\n".join(lines).rstrip() + "\n"
    if not is_zh:
        output = _md_ensure_cp1252(output)
    return output


def _extract_safe_target_host(url):
    """Extract only the validated lowercase ASCII hostname (no creds/path/query)."""
    from urllib.parse import urlsplit

    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    host = parts.hostname
    if not isinstance(host, str) or not host:
        return None
    host = host.rstrip(".")
    if not host or not host.isascii():
        return None
    for bad in ("@", "?", "#", "/", "\\"):
        if bad in host:
            return None
    return host.lower()


def preview_webhook_dispatch(alert_event, url, *, target="generic", lang="en"):
    """Preview an outbound webhook dispatch completely offline with zero network I/O.

    Combines :func:`validate_webhook_url` and :func:`format_webhook_payload` into
    a strictly JSON-serializable preview envelope.  Never echoes credentials,
    query strings, webhook secret path tokens, or blocked/private IP addresses.
    """
    is_zh = isinstance(lang, str) and lang.strip().lower().startswith("zh")
    lang_code = "zh" if is_zh else "en"
    raw_target = target.strip().lower() if isinstance(target, str) else ""
    norm_target = _scrub_webhook_text(raw_target, max_len=32)

    url_valid, url_reason = validate_webhook_url(url)
    url_valid = bool(url_valid)
    target_host = _extract_safe_target_host(url) if url_valid else None
    if target_host is None and url_valid:
        url_valid = False
        url_reason = "invalid_host"

    payload = None
    payload_bytes = 0
    error = None
    if raw_target not in _WEBHOOK_TARGETS:
        error = "unsupported_target"
    else:
        try:
            payload = format_webhook_payload(alert_event, target=raw_target, lang=lang_code)
            encoded = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
            payload_bytes = len(encoded)
        except (ValueError, TypeError):
            payload = None
            payload_bytes = 0
            error = "payload_error"

    return {
        "schema": WEBHOOK_PREVIEW_SCHEMA,
        "ready": bool(url_valid and payload is not None and error is None),
        "target": norm_target,
        "lang": lang_code,
        "url_valid": url_valid,
        "url_reason": url_reason,
        "target_host": target_host,
        "payload_bytes": payload_bytes,
        "payload": payload,
        "error": error,
    }
