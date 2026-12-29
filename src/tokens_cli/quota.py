"""Subscription quota snapshots, local limit events, and crash projections.

Signal priority by tool (local-first; tokens itself never sends network requests):
- Claude Code: prefers official ``rate_limits`` cached by ``tokens line --stdin-session``
  in ``claude-quota-v1.json`` (mode 0600); falls back to an explicitly labelled
  5-hour capacity estimate from Anthropic-direct usage and 429 events only when
  no official cache is present.
- Codex: reads official ``rate_limits`` snapshots from local session JSONL logs.
- Antigravity: optionally runs ``agy usage`` (timeout <= 3s, 5-min cache, skipped
  if ``agy`` is not on PATH, disabled via ``TOKENS_QUOTA_DISABLE_CLI=1``);
  Antigravity Desktop stores no local quota file on disk.
- OpenCode: reads structured 429 / limit-hit events from ``opencode.db``
  (read-only) when present; reports no local percentage because quotas depend on
  the upstream provider.
- Gemini CLI: reports no local quota signal (Gemini CLI queries daily quota in
  memory for interactive ``/stats`` and does not persist it to disk).

Only timestamps, quota metadata, provider/group labels, model names, and token
totals leave the scanners; message bodies, paths, and session IDs are never read.
"""
from __future__ import annotations

import json
import math
import os
import re
import sys
import time
from datetime import datetime, timezone

from . import config, quota_official, sources as source_registry


def __getattr__(name):
    if name == "shutil":
        import shutil as _mod
    elif name == "subprocess":
        import subprocess as _mod
    elif name == "readers":
        from . import readers as _mod
    elif name == "codex_usage":
        from . import readers as _readers  # avoid circular import order in readers/codex_usage
        from . import codex_usage as _mod
    elif name == "line_module":
        from . import line as _mod
    else:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    globals()[name] = _mod
    return _mod

DEFAULT_SOURCES = tuple(source.name for source in source_registry.SOURCES
                        if source.quota_supported)
CLAUDE_WINDOW_SECONDS = 5 * 60 * 60
DAILY_WINDOW_MINUTES = 1440
WEEK_WINDOW_MINUTES = quota_official.WEEK_WINDOW_MINUTES
SHORT_WINDOW_MINUTES = quota_official.SHORT_WINDOW_MINUTES
VELOCITY_WINDOW_SECONDS = 60 * 60
MIN_VELOCITY_SPAN_SECONDS = 5 * 60
MIN_WINDOW_AGE_SECONDS = 15 * 60
MIN_RUNWAY_HOUR_SECONDS = 5 * 60
MIN_RUNWAY_DAY_SECONDS = 60 * 60
DAY_WINDOW_SECONDS = 24 * 60 * 60
RECENT_EVENTS = 5
CACHE_SCHEMA = 2

CLAUDE_OFFICIAL_WINDOWS = quota_official.CLAUDE_OFFICIAL_WINDOWS
compute_window_pace = quota_official.compute_window_pace

DISABLE_CLI_ENV = "TOKENS_QUOTA_DISABLE_CLI"
ANTIGRAVITY_CLI_TIMEOUT = 3.0
ANTIGRAVITY_CLI_CACHE_TTL = 300.0
ANTIGRAVITY_CACHE_NAME = "antigravity-quota-v1.json"
ANTIGRAVITY_CACHE_SCHEMA = 1

_SOURCE_ORDER = ("claude", "codex", "antigravity", "gemini", "opencode", "cline")
_SOURCE_LABELS = {
    "claude": "Claude Code",
    "codex": "Codex",
    "antigravity": "Antigravity",
    "gemini": "Gemini CLI",
    "opencode": "OpenCode",
    "cline": "Cline",
}


# ---------- time and value parsing ----------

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


def _text(value):
    return value if isinstance(value, str) and value else None


def _local(epoch):
    return datetime.fromtimestamp(epoch, config.TZ)


def _iso(epoch):
    return None if epoch is None else _local(epoch).isoformat()


def _cli_disabled():
    raw = os.environ.get(DISABLE_CLI_ENV, "").strip().lower()
    return raw in ("1", "true", "yes", "on")


def _atomic_write_json(path, payload, prefix=".quota-"):
    temporary = None
    try:
        import tempfile
        os.makedirs(os.path.dirname(path), exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix=prefix, dir=os.path.dirname(path))
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, separators=(",", ":"))
        if os.name == "posix":
            os.chmod(temporary, 0o600)
        os.replace(temporary, path)
    except OSError:
        if temporary:
            try:
                os.unlink(temporary)
            except OSError:
                pass


# ---------- file scanning ----------

def _cache_path():
    return os.path.join(config.CACHE_DIR, "quota-v1.json")


def _antigravity_cache_path():
    return os.path.join(config.CACHE_DIR, ANTIGRAVITY_CACHE_NAME)


def _prefiltered_lines(path, needle):
    """Yield raw lines containing a byte marker; other lines never reach JSON."""
    with open(path, "rb") as handle:
        for raw in handle:
            if needle not in raw:
                continue
            yield raw


def _scan_claude_file(path):
    events = []
    for raw in _prefiltered_lines(path, b'"rate_limit"'):
        try:
            obj = json.loads(raw)
        except (TypeError, ValueError, RecursionError):
            continue
        if not isinstance(obj, dict):
            continue
        if (obj.get("error") != "rate_limit"
                or obj.get("isApiErrorMessage") is not True
                or obj.get("apiErrorStatus") != 429):
            continue
        at = _epoch(obj.get("timestamp"))
        if at is None:
            continue
        quota_obj = obj.get("quotaLimits") if isinstance(obj.get("quotaLimits"), dict) else {}
        params = obj.get("apiErrorParams") if isinstance(obj.get("apiErrorParams"), dict) else {}
        info = params.get("rate_limit_info") if isinstance(params.get("rate_limit_info"), dict) else {}
        source = quota_obj or info
        limit_type = _text(source.get("rateLimitType")) or _text(info.get("rateLimitType"))
        status = _text(source.get("status")) or _text(info.get("status"))
        resets_at = _epoch(source.get("resetsAt"))
        if resets_at is None:
            resets_at = _epoch(info.get("resetsAt"))
        events.append({
            "at": at,
            "type": limit_type,
            "status": status,
            "resets_at": resets_at,
        })
    return events


def _scan_codex_file(path):
    snapshots = []
    for raw in _prefiltered_lines(path, b'"rate_limits"'):
        try:
            obj = json.loads(raw)
        except (TypeError, ValueError, RecursionError):
            continue
        if not isinstance(obj, dict) or not isinstance(obj.get("payload"), dict):
            continue
        limits = obj["payload"].get("rate_limits")
        if not isinstance(limits, dict):
            continue
        observed = _epoch(obj.get("timestamp"))
        if observed is None:
            continue
        base = {
            "observed_at": observed,
            "plan_type": _text(limits.get("plan_type")),
            "limit_id": _text(limits.get("limit_id")),
            "limit_name": _text(limits.get("limit_name")),
        }
        # Window type comes from window_minutes, never the primary/secondary label.
        windows = {}
        for key in ("primary", "secondary"):
            window = limits.get(key)
            if not isinstance(window, dict):
                continue
            minutes = _number(window.get("window_minutes"))
            used = _number(window.get("used_percent"))
            if minutes is None or used is None:
                continue
            minutes = int(minutes)
            candidate = dict(base, window_minutes=minutes, used_percent=used,
                             resets_at=_epoch(window.get("resets_at")))
            prior = windows.get(minutes)
            if prior is None or candidate["used_percent"] > prior["used_percent"]:
                windows[minutes] = candidate
        snapshots.extend(windows.values())
    return snapshots


def _connect_sqlite_ro(path):
    import sqlite3
    from urllib.parse import quote
    uri = "file:" + quote(os.path.abspath(path)) + "?mode=ro"
    try:
        return sqlite3.connect(uri, uri=True, timeout=2)
    except sqlite3.Error:
        return sqlite3.connect(uri + "&immutable=1", uri=True, timeout=2)


def _is_opencode_limit_error(err):
    if not isinstance(err, dict):
        return False
    status = err.get("status")
    status_code = err.get("statusCode")
    data = err.get("data") if isinstance(err.get("data"), dict) else {}
    if status == 429 or status_code == 429 or data.get("statusCode") == 429:
        return True
    err_type = (_text(err.get("type")) or _text(err.get("name")) or "").lower()
    if err_type in ("provider.go-limit", "rate_limit", "rate-limit",
                    "rate_limit_error", "quota_exceeded"):
        return True
    if err_type.endswith("-limit") or err_type.endswith("_limit"):
        return True
    return False


def _scan_opencode_db(path):
    """Read structured 429 / limit-hit events from OpenCode SQLite (read-only)."""
    if not path or not os.path.isfile(path):
        return []
    import sqlite3
    events = []
    con = None
    try:
        con = _connect_sqlite_ro(path)
        tables = {
            row[0] for row in con.execute(
                "SELECT name FROM sqlite_master WHERE type='table' "
                "AND name IN ('session_message', 'message')"
            )
        }
        table = "session_message" if "session_message" in tables else (
            "message" if "message" in tables else None
        )
        if table is None:
            return []
        cols = {row[1] for row in con.execute(f"PRAGMA table_info({table})")}
        if "data" not in cols:
            return []
        ts_expr = "time_created" if "time_created" in cols else "NULL"
        query = f"SELECT {ts_expr}, data FROM {table} WHERE data LIKE '%\"error\"%'"
        for raw_ts, raw_data in con.execute(query):
            if not isinstance(raw_data, str):
                continue
            try:
                obj = json.loads(raw_data)
            except (TypeError, ValueError, RecursionError):
                continue
            if not isinstance(obj, dict):
                continue
            err = obj.get("error")
            if not _is_opencode_limit_error(err):
                continue
            ts_val = _number(raw_ts)
            if ts_val is None and isinstance(obj.get("time"), dict):
                ts_val = _number(obj["time"].get("created"))
            if ts_val is None:
                continue
            at = ts_val / 1000.0 if ts_val > 1e11 else ts_val
            retry_ms = _number(err.get("retryAfterMs"))
            if retry_ms is None and isinstance(err.get("data"), dict):
                retry_ms = _number(err["data"].get("retryAfterMs"))
            resets_at = (at + retry_ms / 1000.0) if (retry_ms is not None and retry_ms > 0) else None
            err_type = _text(err.get("type")) or _text(err.get("name")) or "rate_limit"
            model_obj = obj.get("model") if isinstance(obj.get("model"), dict) else {}
            provider = _text(model_obj.get("providerID")) or _text(obj.get("providerID"))
            events.append({
                "at": at,
                "type": err_type,
                "provider": provider,
                "resets_at": resets_at,
            })
    except (sqlite3.Error, OSError):
        return []
    finally:
        if con is not None:
            try:
                con.close()
            except sqlite3.Error:
                pass
    return events


def load_claude_official_cache(cache_dir=None):
    """Load official Claude rate_limits cached by ``tokens line --stdin-session``."""
    line_mod = globals().get("line_module") or __getattr__("line_module")
    path = line_mod.claude_quota_cache_path(cache_dir=cache_dir or config.CACHE_DIR)
    return quota_official.load_claude_official_cache(path)


# ---------- Antigravity optional CLI (`agy usage`) ----------

def _normalize_window_name(raw_window, fallback_text=""):
    text = f"{raw_window or ''} {fallback_text or ''}".strip().lower()
    if any(token in text for token in ("5h", "5-hour", "5 hour", "five_hour", "five hour", "300m")):
        return "5h", SHORT_WINDOW_MINUTES
    if any(token in text for token in ("week", "weekly", "7d", "7-day", "seven_day")):
        return "week", WEEK_WINDOW_MINUTES
    if any(token in text for token in ("daily", "day", "24h", "1d")):
        return "daily", DAILY_WINDOW_MINUTES
    match = re.search(r"\b(\d+)\s*(h|hr|hour|hours|d|day|days|m|min)\b", text)
    if match:
        amount = int(match.group(1))
        unit = match.group(2)
        if amount > 0:
            if unit.startswith("d"):
                minutes = amount * 1440
            elif unit.startswith("h"):
                minutes = amount * 60
            else:
                minutes = amount
            return window_label(minutes), minutes
    return None, None


def _extract_agy_used_percent(bucket):
    for key in ("used_percentage", "usedPercentage", "used_percent", "usedPercent"):
        val = _number(bucket.get(key))
        if val is not None and val >= 0:
            return round(min(100.0, val), 2)
    for key in ("remainingFraction", "remaining_fraction"):
        frac = _number(bucket.get(key))
        if frac is not None and 0.0 <= frac <= 1.0:
            return round(max(0.0, min(100.0, (1.0 - frac) * 100.0)), 2)
    for key in ("remainingPercentage", "remaining_percentage", "remainingPercent", "remaining_percent"):
        rem = _number(bucket.get(key))
        if rem is not None and 0.0 <= rem <= 100.0:
            return round(max(0.0, min(100.0, 100.0 - rem)), 2)
    return None


def _parse_agy_json(obj, now_ts):
    windows = []
    if not isinstance(obj, dict):
        return windows

    def add_bucket(group_name, bucket):
        if not isinstance(bucket, dict):
            return
        used = _extract_agy_used_percent(bucket)
        if used is None:
            return
        win_name, win_minutes = _normalize_window_name(
            bucket.get("window") or bucket.get("windowType"),
            f"{bucket.get('displayName') or ''} {bucket.get('bucketId') or ''}",
        )
        resets_raw = (bucket.get("resetTime") or bucket.get("resets_at")
                      or bucket.get("resetsAt") or bucket.get("reset_time"))
        resets_at = _epoch(resets_raw)
        expired = resets_at is not None and resets_at <= now_ts
        group = (group_name
                 or _text(bucket.get("group"))
                 or _text(bucket.get("modelId"))
                 or _text(bucket.get("model"))
                 or _text(bucket.get("bucketId")))
        windows.append({
            "group": group,
            "window": win_name,
            "window_minutes": win_minutes,
            "status": "expired" if expired else "current",
            "used_percent": None if expired else used,
            "resets_at": _iso(resets_at),
            "observed_at": _iso(now_ts),
            "signal": "official",
        })

    groups = obj.get("groups")
    if isinstance(groups, list):
        for group in groups:
            if not isinstance(group, dict):
                continue
            gname = (_text(group.get("displayName"))
                     or _text(group.get("name"))
                     or _text(group.get("id")))
            if not isinstance(group.get("buckets"), list):
                continue
            for bucket in group["buckets"]:
                add_bucket(gname, bucket)

    for list_key in ("buckets", "models", "quotas"):
        items = obj.get(list_key)
        if isinstance(items, list):
            for bucket in items:
                add_bucket(None, bucket)

    return windows


_AGY_TEXT_PCT_RE = re.compile(
    r"(?P<pct>\d+(?:\.\d+)?)\s*%\s*(?P<dir>used|remaining|left)?",
    re.IGNORECASE,
)
_AGY_TEXT_ISO_RE = re.compile(
    r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2})?(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?"
)


def _parse_agy_text(text, now_ts):
    windows = []
    current_group = None
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        pct_match = _AGY_TEXT_PCT_RE.search(line)
        win_name, win_minutes = _normalize_window_name(line)
        if pct_match is None and win_name is None:
            if len(line) <= 80 and not line.startswith(("-", "─", "=")):
                current_group = line.rstrip(":")
            continue
        if pct_match is None:
            continue
        pct_val = _number(float(pct_match.group("pct")))
        if pct_val is None or pct_val < 0 or pct_val > 100:
            continue
        direction = (pct_match.group("dir") or "").lower()
        if direction in ("remaining", "left") or ("remaining" in line.lower() and "used" not in line.lower()):
            used = round(max(0.0, min(100.0, 100.0 - pct_val)), 2)
        else:
            used = round(max(0.0, min(100.0, pct_val)), 2)
        iso_match = _AGY_TEXT_ISO_RE.search(line)
        resets_at = _epoch(iso_match.group(0)) if iso_match else None
        expired = resets_at is not None and resets_at <= now_ts
        windows.append({
            "group": current_group,
            "window": win_name,
            "window_minutes": win_minutes,
            "status": "expired" if expired else "current",
            "used_percent": None if expired else used,
            "resets_at": _iso(resets_at),
            "observed_at": _iso(now_ts),
            "signal": "official",
        })
    return windows


def parse_agy_usage(stdout, now):
    """Parse ``agy usage --json`` or plain-text ``agy usage`` output."""
    if not isinstance(stdout, str) or not stdout.strip():
        return []
    now_ts = now.timestamp()
    stripped = stdout.strip()
    if stripped.startswith("{") or stripped.startswith("["):
        try:
            obj = json.loads(stripped)
        except (TypeError, ValueError, RecursionError):
            return []

        if isinstance(obj, dict):
            if "status" in obj and str(obj["status"]).strip().upper() != "SUCCESS":
                return []
            if "command" in obj:
                command = obj["command"]
                if not isinstance(command, dict) or command.get("name") != "usage":
                    return []
                obj = command.get("data")
            return _parse_agy_json(obj, now_ts)
        if isinstance(obj, list):
            return (_parse_agy_json({"buckets": obj}, now_ts)
                    or _parse_agy_json({"groups": obj}, now_ts))
        return []
    return _parse_agy_text(stripped, now_ts)


def _load_antigravity_cache(now):
    path = _antigravity_cache_path()
    try:
        with open(path, "r", encoding="utf-8") as handle:
            payload = json.load(handle)
    except (OSError, TypeError, ValueError, RecursionError):
        return None
    if (not isinstance(payload, dict)
            or payload.get("v") != ANTIGRAVITY_CACHE_SCHEMA
            or not isinstance(payload.get("windows"), list)):
        return None
    observed_at = _epoch(payload.get("observed_at"))
    now_ts = now.timestamp()
    if observed_at is None or now_ts - observed_at < 0 or now_ts - observed_at >= ANTIGRAVITY_CLI_CACHE_TTL:
        return None
    windows = []
    for row in payload["windows"]:
        if not isinstance(row, dict):
            continue
        used = _number(row.get("used_percent"))
        resets_at = _epoch(row.get("resets_at"))
        expired = resets_at is not None and resets_at <= now_ts
        if not expired and (used is None or used < 0 or used > 100.0):
            continue
        raw_minutes = row.get("window_minutes")
        win_minutes = (raw_minutes
                       if (not isinstance(raw_minutes, bool)
                           and isinstance(raw_minutes, int)
                           and raw_minutes > 0)
                       else None)
        windows.append({
            "group": _text(row.get("group")),
            "window": _text(row.get("window")),
            "window_minutes": win_minutes,
            "status": "expired" if expired else "current",
            "used_percent": None if expired else used,
            "resets_at": _iso(resets_at),
            "observed_at": _iso(observed_at),
            "signal": "official",
        })
    if not windows:
        return None
    return {
        "kind": "official",
        "available": True,
        "reason": None,
        "windows": windows,
        "observed_at": _iso(observed_at),
        "cached": True,
    }


def _save_antigravity_cache(windows, observed_ts):
    compact = [{
        "group": row.get("group"),
        "window": row.get("window"),
        "window_minutes": row.get("window_minutes"),
        "used_percent": row.get("used_percent"),
        "resets_at": _epoch(row.get("resets_at")),
    } for row in windows]
    _atomic_write_json(
        _antigravity_cache_path(),
        {"v": ANTIGRAVITY_CACHE_SCHEMA, "observed_at": observed_ts, "windows": compact},
        prefix=".agy-quota-",
    )


def agy_timeout():
    """Limit the combined JSON and legacy text probes to one time budget."""
    try:
        seconds = float(os.environ.get("TOKENS_AGY_TIMEOUT_SECONDS", ""))
    except ValueError:
        return ANTIGRAVITY_CLI_TIMEOUT
    return seconds if 1 <= seconds <= 30 else ANTIGRAVITY_CLI_TIMEOUT


def collect_antigravity_quota(now, use_cache=True, save_cache=True):
    """Query local ``agy usage`` CLI if installed and enabled, with a bounded timeout and cache."""
    if _cli_disabled():
        return {
            "kind": "none",
            "available": False,
            "reason": "external_cli_disabled",
            "windows": [],
            "observed_at": None,
            "cached": False,
        }
    if use_cache:
        cached = _load_antigravity_cache(now)
        if cached is not None:
            return cached
    shutil_mod = globals().get("shutil") or __getattr__("shutil")
    agy_path = shutil_mod.which("agy")
    if not agy_path:
        return {
            "kind": "none",
            "available": False,
            "reason": "agy_cli_not_found",
            "windows": [],
            "observed_at": None,
            "cached": False,
        }
    subprocess_mod = globals().get("subprocess") or __getattr__("subprocess")
    timeout = agy_timeout()
    deadline = time.monotonic() + timeout
    try:
        proc = subprocess_mod.run(
            [agy_path, "usage", "--json"],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess_mod.TimeoutExpired:
        return {
            "kind": "none",
            "available": False,
            "reason": "agy_cli_timeout",
            "windows": [],
            "observed_at": None,
            "cached": False,
        }
    except OSError:
        return {
            "kind": "none",
            "available": False,
            "reason": "agy_cli_error",
            "windows": [],
            "observed_at": None,
            "cached": False,
        }

    windows = parse_agy_usage(proc.stdout or "", now) if proc.returncode == 0 else []
    if not windows and proc.returncode != 0:
        err_low = (proc.stderr or "").lower()
        remaining = deadline - time.monotonic()
        if remaining > 0.2 and ("unknown" in err_low or "unrecognized" in err_low) and "--json" in err_low:
            try:
                proc2 = subprocess_mod.run(
                    [agy_path, "usage"],
                    capture_output=True,
                    text=True,
                    timeout=remaining,
                    check=False,
                )
            except subprocess_mod.TimeoutExpired:
                return {
                    "kind": "none",
                    "available": False,
                    "reason": "agy_cli_timeout",
                    "windows": [],
                    "observed_at": None,
                    "cached": False,
                }
            except OSError:
                return {
                    "kind": "none",
                    "available": False,
                    "reason": "agy_cli_error",
                    "windows": [],
                    "observed_at": None,
                    "cached": False,
                }
            windows = parse_agy_usage(proc2.stdout or "", now) if proc2.returncode == 0 else []

    if not windows:
        return {
            "kind": "none",
            "available": False,
            "reason": "agy_cli_unavailable",
            "windows": [],
            "observed_at": None,
            "cached": False,
        }
    now_ts = now.timestamp()
    if save_cache:
        _save_antigravity_cache(windows, now_ts)
    return {
        "kind": "official",
        "available": True,
        "reason": None,
        "windows": windows,
        "observed_at": _iso(now_ts),
        "cached": False,
    }


# ---------- scan cache ----------

def _valid_cache_entry(entry, size, mtime_ns, kind, extra=None):
    return (isinstance(entry, dict) and entry.get("size") == size
            and entry.get("mtime_ns") == mtime_ns and entry.get("kind") == kind
            and entry.get("extra") == extra
            and isinstance(entry.get("items"), list))


def _load_cache():
    try:
        with open(_cache_path(), "r", encoding="utf-8") as handle:
            payload = json.load(handle)
    except (OSError, TypeError, ValueError, RecursionError):
        return {}
    if (not isinstance(payload, dict) or payload.get("v") != CACHE_SCHEMA
            or not isinstance(payload.get("files"), dict)):
        return {}
    return payload["files"]


def _save_cache(entries):
    _atomic_write_json(
        _cache_path(),
        {"v": CACHE_SCHEMA, "files": entries},
        prefix=".quota-",
    )


def _wal_signature(db_path):
    wal = db_path + "-wal"
    try:
        st = os.stat(wal)
        return [st.st_size, st.st_mtime_ns]
    except OSError:
        return None


def scan_rate_limits(sources, use_cache=True, now=None):
    """Scan local quota signals with a per-file cache keyed by size and mtime."""
    selected = set(sources)
    now = now or datetime.now(config.TZ)
    claude_files = (globals().get("readers") or __getattr__("readers")).SOURCES["claude"][0]() if "claude" in selected else []
    codex_files = (globals().get("codex_usage") or __getattr__("codex_usage")).discover() if "codex" in selected else []
    codex_files = [path for path in codex_files if path.endswith(".jsonl")]
    opencode_db = config.OPENCODE_DB if ("opencode" in selected and os.path.isfile(config.OPENCODE_DB)) else None

    cache = _load_cache() if use_cache else {}
    entries = {}
    claude_events, codex_snapshots, opencode_events = [], [], []
    scanned = 0
    for kind, files, parser, sink in (
        ("claude", claude_files, _scan_claude_file, claude_events),
        ("codex", codex_files, _scan_codex_file, codex_snapshots),
    ):
        for path in files:
            try:
                stat = os.stat(path)
            except OSError:
                continue
            key = os.path.abspath(path)
            entry = cache.get(key)
            if use_cache and _valid_cache_entry(entry, stat.st_size, stat.st_mtime_ns, kind):
                items = entry["items"]
            else:
                try:
                    items = parser(path)
                except OSError:
                    continue
                scanned += 1
            entries[key] = {
                "size": stat.st_size,
                "mtime_ns": stat.st_mtime_ns,
                "kind": kind,
                "extra": None,
                "items": items,
            }
            sink.extend(items)

    if opencode_db is not None:
        try:
            stat = os.stat(opencode_db)
        except OSError:
            stat = None
        if stat is not None:
            key = os.path.abspath(opencode_db)
            extra = _wal_signature(opencode_db)
            entry = cache.get(key)
            if use_cache and _valid_cache_entry(entry, stat.st_size, stat.st_mtime_ns, "opencode", extra=extra):
                items = entry["items"]
            else:
                items = _scan_opencode_db(opencode_db)
                scanned += 1
            entries[key] = {
                "size": stat.st_size,
                "mtime_ns": stat.st_mtime_ns,
                "kind": "opencode",
                "extra": extra,
                "items": items,
            }
            opencode_events.extend(items)

    # A warm rescan rebuilds identical entries; rewriting the multi-megabyte
    # cache then costs more than the whole scan.  Only write when a file was
    # parsed or the file set changed (a removed file has to leave the cache).
    if entries and (scanned or set(entries) != set(cache)):
        _save_cache(entries)

    claude_official = load_claude_official_cache() if "claude" in selected else None
    antigravity = (collect_antigravity_quota(now, use_cache=use_cache)
                   if "antigravity" in selected else None)

    return {
        "claude_events": claude_events,
        "claude_official": claude_official,
        "codex_snapshots": codex_snapshots,
        "opencode_events": opencode_events,
        "antigravity": antigravity,
        "claude_files": len(claude_files),
        "codex_files": len(codex_files),
        "parsed_files": scanned,
    }


# ---------- pure calculations ----------

def direct_claude_records(records):
    """Keep Anthropic-direct Claude records only; CCR backends never count."""
    direct = []
    for record in records:
        if not isinstance(record, dict) or record.get("source") != "claude":
            continue
        model = record.get("model")
        request = record.get("request_model")
        if not isinstance(model, str) or not model.startswith("claude-"):
            continue
        if not isinstance(request, str) or (globals().get("readers") or __getattr__("readers"))._native_model_identity(request) != model:
            continue
        at = _epoch(record.get("ts"))
        total = record.get("total")
        if at is None or isinstance(total, bool) or not isinstance(total, int) or total < 0:
            continue
        direct.append({"at": at, "total": total})
    direct.sort(key=lambda row: row["at"])
    return direct


def window_label(minutes):
    if minutes == SHORT_WINDOW_MINUTES:
        return "5h"
    if minutes == DAILY_WINDOW_MINUTES:
        return "daily"
    if minutes == WEEK_WINDOW_MINUTES:
        return "week"
    if minutes % 1440 == 0:
        return f"{minutes // 1440}d"
    if minutes % 60 == 0:
        return f"{minutes // 60}h"
    return f"{minutes}m"


def _velocity(rows, latest, now_ts):
    if latest.get("resets_at") is None:
        window_rows = [row for row in rows
                       if now_ts - VELOCITY_WINDOW_SECONDS <= row["observed_at"] <= now_ts]
    else:
        window_rows = [row for row in rows
                       if row.get("resets_at") == latest["resets_at"]
                       and now_ts - VELOCITY_WINDOW_SECONDS <= row["observed_at"] <= now_ts]
    window_rows.sort(key=lambda row: row["observed_at"])
    if len(window_rows) < 2:
        return None
    span = window_rows[-1]["observed_at"] - window_rows[0]["observed_at"]
    if span < MIN_VELOCITY_SPAN_SECONDS:
        return None
    delta = window_rows[-1]["used_percent"] - window_rows[0]["used_percent"]
    return {
        "rate_per_hour": delta / (span / 3600),
        "span_seconds": span,
        "anchor": window_rows[-1]["observed_at"],
    }


def _to_epoch(value):
    if isinstance(value, datetime):
        dt = value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    return _epoch(value)


def compute_window_runway(used_percent, resets_at, window_seconds, now):
    """Compute safe burn-rate runway and countdown metrics for one quota window.

    Returns ``None`` when ``used_percent`` is invalid/negative, ``window_seconds``
    is non-positive, timestamps are invalid, or ``resets_at <= now``.
    """
    used = _number(used_percent)
    if used is None or used < 0.0:
        return None
    duration = _number(window_seconds)
    if duration is None or duration <= 0.0:
        return None
    reset_ts = _to_epoch(resets_at)
    if reset_ts is None:
        return None
    now_ts = _to_epoch(now)
    if now_ts is None:
        return None
    remaining_raw = reset_ts - now_ts
    if not math.isfinite(remaining_raw) or remaining_raw <= 0.0:
        return None

    remaining_pct_raw = max(0.0, 100.0 - used)
    remaining_pct = round(remaining_pct_raw, 1)
    remaining_seconds = max(1, int(round(remaining_raw)))
    remaining_minutes = max(1, int(round(remaining_raw / 60.0)))

    safe_pct_per_hour = None
    if remaining_raw >= MIN_RUNWAY_HOUR_SECONDS:
        rate_h = remaining_pct_raw / (remaining_raw / 3600.0)
        if math.isfinite(rate_h):
            safe_pct_per_hour = round(rate_h, 1)

    safe_pct_per_day = None
    if duration >= DAY_WINDOW_SECONDS and remaining_raw >= MIN_RUNWAY_DAY_SECONDS:
        rate_d = remaining_pct_raw / (remaining_raw / 86400.0)
        if math.isfinite(rate_d):
            safe_pct_per_day = round(rate_d, 1)

    return {
        "remaining_pct": remaining_pct,
        "remaining_seconds": remaining_seconds,
        "remaining_minutes": remaining_minutes,
        "safe_pct_per_hour": safe_pct_per_hour,
        "safe_pct_per_day": safe_pct_per_day,
    }


def _window_pace(used_percent, resets_at, window_minutes, status, now_ts):
    if status == "expired" or used_percent is None or resets_at is None:
        return None
    if (isinstance(window_minutes, bool)
            or not isinstance(window_minutes, (int, float))
            or window_minutes <= 0):
        return None
    return quota_official.compute_window_pace(
        used_percent, resets_at, window_minutes * 60, now_ts)


def _window_runway(used_percent, resets_at, window_minutes, status, now_ts):
    if status == "expired" or used_percent is None or resets_at is None:
        return None
    if (isinstance(window_minutes, bool)
            or not isinstance(window_minutes, (int, float))
            or window_minutes <= 0):
        return None
    return compute_window_runway(
        used_percent, resets_at, window_minutes * 60, now_ts)


def _codex_projection(used, resets_at, velocity, now_ts):
    if used is None:
        return {"status": "expired", "projected_at": None}
    if used >= 100:
        return {"status": "hit", "projected_at": now_ts}
    if velocity is None:
        return {"status": "insufficient", "projected_at": None}
    rate = velocity["rate_per_hour"]
    if rate <= 0:
        return {"status": "flat", "projected_at": None}
    projected = velocity["anchor"] + (100 - used) / rate * 3600
    if resets_at is not None and projected > resets_at:
        return {"status": "safe", "projected_at": projected}
    return {"status": "hit", "projected_at": projected}


def summarize_codex(snapshots, now):
    """Group official Codex snapshots by limit and window.

    ``plan_type`` is display-only: the same quota can appear as null in older
    snapshots and as ``plus`` later, so it must not split the group.
    """
    now_ts = now.timestamp()
    groups = {}
    for snapshot in snapshots:
        if not isinstance(snapshot, dict):
            continue
        minutes = snapshot.get("window_minutes")
        used = snapshot.get("used_percent")
        observed = snapshot.get("observed_at")
        if (isinstance(minutes, bool) or not isinstance(minutes, int)
                or isinstance(used, bool) or not isinstance(used, (int, float))
                or isinstance(observed, bool) or not isinstance(observed, (int, float))):
            continue
        key = (snapshot.get("limit_id"), snapshot.get("limit_name"), minutes)
        groups.setdefault(key, []).append(dict(
            snapshot,
            observed_at=float(observed),
            used_percent=float(used),
            resets_at=_epoch(snapshot.get("resets_at")),
        ))

    limits = {}
    for (limit_id, limit_name, minutes), rows in groups.items():
        rows.sort(key=lambda row: row["observed_at"])
        limits.setdefault((limit_id, limit_name), []).append((minutes, rows))

    plans = {}
    for (limit_id, limit_name), window_groups in limits.items():
        all_rows = sorted(
            (row for _, rows in window_groups for row in rows),
            key=lambda row: row["observed_at"], reverse=True,
        )
        plan_type = next(
            (row.get("plan_type") for row in all_rows if row.get("plan_type")), None)
        windows = []
        for minutes, rows in sorted(window_groups, key=lambda item: item[0]):
            latest = rows[-1]
            resets_at = latest.get("resets_at")
            expired = resets_at is not None and resets_at <= now_ts
            used = None if expired else float(latest["used_percent"])
            velocity = None if expired else _velocity(rows, latest, now_ts)
            projection = _codex_projection(used, resets_at, velocity, now_ts)
            status = "expired" if expired else "current"
            windows.append({
                "window_minutes": minutes,
                "window": window_label(minutes),
                "status": status,
                "used_percent": used,
                "resets_at": _iso(resets_at),
                "observed_at": _iso(latest["observed_at"]),
                "velocity_per_hour": None if velocity is None else velocity["rate_per_hour"],
                "projection": {
                    "status": projection["status"],
                    "projected_at": _iso(projection["projected_at"]),
                },
                "pace": _window_pace(used, resets_at, minutes, status, now_ts),
                "runway": _window_runway(used, resets_at, minutes, status, now_ts),
            })
        plans.setdefault(plan_type, []).append({
            "limit_id": limit_id,
            "limit_name": limit_name,
            "windows": windows,
        })

    result = []
    for plan_type in sorted(plans, key=lambda value: (value is not None, value or "")):
        result.append({
            "plan_type": plan_type,
            "limits": sorted(
                plans[plan_type],
                key=lambda limit: (limit["limit_name"] is not None,
                                   limit["limit_name"] or "",
                                   limit["limit_id"] or ""),
            ),
        })
    return result


def _median(values):
    if not values:
        return None
    ordered = sorted(values)
    n = len(ordered)
    mid = n // 2
    if n % 2 == 1:
        return ordered[mid]
    return (ordered[mid - 1] + ordered[mid]) / 2


def _dedupe_events(events):
    """Drop exact retries; merge no-reset events within 60 seconds."""
    seen = set()
    unique = []
    last_no_reset = {}
    for event in sorted(events, key=lambda row: row.get("at", 0)):
        at = event.get("at")
        if isinstance(at, bool) or not isinstance(at, (int, float)):
            continue
        resets_at = event.get("resets_at")
        kind = event.get("type")
        if resets_at is None:
            previous = last_no_reset.get(kind)
            last_no_reset[kind] = at
            if previous is not None and at - previous < 60:
                continue
        else:
            key = (int(at), kind, int(resets_at))
            if key in seen:
                continue
            seen.add(key)
        unique.append(event)
    return unique


def _dedupe_opencode_events(events):
    """Collapse rapid OpenCode 429 retries within 60s while preserving provider/reset."""
    ordered = sorted(
        (ev for ev in events if isinstance(ev, dict) and _number(ev.get("at")) is not None),
        key=lambda row: row["at"],
    )
    merged = []
    for ev in ordered:
        at = float(ev["at"])
        kind = ev.get("type")
        provider = ev.get("provider")
        resets_at = _epoch(ev.get("resets_at"))
        if merged:
            prev = merged[-1]
            same_provider = (
                not provider
                or not prev.get("provider")
                or prev.get("provider") == provider
            )
            if prev["type"] == kind and same_provider and at - prev["at"] < 60:
                prev["at"] = at
                if provider and not prev.get("provider"):
                    prev["provider"] = provider
                if resets_at is not None and prev.get("resets_at") is None:
                    prev["resets_at"] = resets_at
                continue
        merged.append({
            "at": at,
            "type": kind,
            "provider": provider,
            "resets_at": resets_at,
        })
    return merged


def _claude_windows(direct, until=None):
    """Split direct records into five-hour windows, starting at first record."""
    windows = []
    for row in direct:
        if until is not None and row["at"] > until:
            break
        if not windows or row["at"] >= windows[-1]["end"]:
            windows.append({
                "start": row["at"],
                "end": row["at"] + CLAUDE_WINDOW_SECONDS,
                "rows": [],
            })
        windows[-1]["rows"].append(row)
    return windows


def _window_tokens(window):
    return sum(row["total"] for row in window["rows"])


def _window_has_hit(window, events):
    return any(window["start"] <= event["at"] <= window["end"] for event in events)


def _claude_capacity(events, direct, now_ts):
    """Capacity from hit windows plus a safe floor from ended clean windows."""
    events = _dedupe_events(events)
    by_reset = {}
    for event in events:
        resets_at = event.get("resets_at")
        if resets_at is None:
            continue
        kind = (event.get("type") or "").lower()
        if kind not in ("", "five_hour"):
            continue
        key = int(resets_at)
        if key not in by_reset or event["at"] > by_reset[key]["at"]:
            by_reset[key] = event
    samples = []
    for resets_at, event in sorted(by_reset.items()):
        start = resets_at - CLAUDE_WINDOW_SECONDS
        end = event["at"]
        if end < start:
            continue
        tokens = sum(row["total"] for row in direct if start <= row["at"] <= end)
        if tokens > 0:
            samples.append({
                "at": event["at"],
                "type": event.get("type"),
                "resets_at": resets_at,
                "tokens": tokens,
            })

    safe_windows = [
        window for window in _claude_windows(direct, until=now_ts)
        if window["end"] <= now_ts and not _window_has_hit(window, events)
    ]
    safe_floor = max((_window_tokens(window) for window in safe_windows), default=None)
    values = [sample["tokens"] for sample in samples]
    median = _median(values)
    maximum = max(values) if values else None
    if safe_floor is not None and (median is None or safe_floor > maximum):
        capacity = safe_floor
        basis = "safe_floor"
    elif median is not None:
        capacity = median
        basis = "hits"
    elif safe_floor is not None:
        capacity = safe_floor
        basis = "safe_floor"
    else:
        capacity = None
        basis = "none"
    return samples, {
        "count": len(values),
        "median": median,
        "min": min(values) if values else None,
        "max": maximum,
        "safe_floor": safe_floor,
        "safe_windows": len(safe_windows),
        "basis": basis,
    }


def _claude_current(direct, capacity, events, now_ts, basis):
    windows = _claude_windows(direct, until=now_ts)
    if not windows or windows[-1]["end"] <= now_ts:
        return None
    window = windows[-1]
    start, end = window["start"], window["end"]
    used = _window_tokens(window)
    percent = (used / capacity * 100) if capacity else None
    has_hit = _window_has_hit(window, events)
    window_too_new = now_ts - start < MIN_WINDOW_AGE_SECONDS

    hour_rows = [row for row in direct
                 if now_ts - VELOCITY_WINDOW_SECONDS <= row["at"] <= now_ts]
    velocity = None
    if not window_too_new and len(hour_rows) >= 2:
        span = hour_rows[-1]["at"] - hour_rows[0]["at"]
        if span >= MIN_VELOCITY_SPAN_SECONDS:
            # Do not divide by a very short burst: cap the denominator at the
            # current-window age as well as at one hour.
            denominator = min(VELOCITY_WINDOW_SECONDS, max(0, now_ts - start))
            if denominator > 0:
                velocity = sum(row["total"] for row in hour_rows) / (denominator / 3600)

    projection = {"status": "no_estimate", "projected_at": None}
    if has_hit:
        projection = {"status": "hit", "projected_at": now_ts}
    elif capacity and used >= capacity:
        projection = {"status": "beyond_estimate", "projected_at": None}
    elif capacity and velocity and velocity > 0:
        projected = now_ts + (capacity - used) / velocity * 3600
        if projected > end:
            status = "safe"
        elif basis == "safe_floor":
            status = "past_floor"
        else:
            status = "hit"
        projection = {"status": status, "projected_at": projected}
    elif window_too_new or velocity is None:
        projection = {"status": "insufficient", "projected_at": None}
    elif velocity <= 0:
        projection = {"status": "flat", "projected_at": None}

    pace = (
        None if has_hit
        else _window_pace(percent, end, SHORT_WINDOW_MINUTES, "current", now_ts)
    )
    runway = (
        None if has_hit
        else _window_runway(percent, end, SHORT_WINDOW_MINUTES, "current", now_ts)
    )
    return {
        "start": _iso(start),
        "end": _iso(end),
        "direct_tokens": used,
        "estimated_percent": percent,
        "capacity_tokens": capacity,
        "velocity_per_hour": velocity,
        "has_hit": has_hit,
        "window_too_new": window_too_new,
        "projection": {
            "status": projection["status"],
            "projected_at": _iso(projection["projected_at"]),
        },
        "pace": pace,
        "runway": runway,
    }


def summarize_claude_official(official_cache, now):
    """Evaluate cached Claude statusLine official windows against ``now``."""
    return quota_official.summarize_claude_official(official_cache, now, tz=config.TZ)

def summarize_claude(events, direct, now, official_cache=None):
    now_ts = now.timestamp()
    events = _dedupe_events(events)
    samples, capacity = _claude_capacity(events, direct, now_ts)
    capacity_value = capacity["median"]
    if capacity["safe_floor"] is not None and (
            capacity_value is None or capacity["safe_floor"] > capacity_value):
        capacity_value = capacity["safe_floor"]
    current = _claude_current(direct, capacity_value, events, now_ts,
                              capacity["basis"])
    history = sorted(events, key=lambda event: event["at"], reverse=True)[:RECENT_EVENTS]
    formatted_events = [{
        "at": _iso(event["at"]),
        "type": event.get("type"),
        "status": event.get("status"),
        "resets_at": _iso(event.get("resets_at")),
    } for event in history]

    official_windows = summarize_claude_official(official_cache, now)
    if official_windows:
        enriched_windows = []
        for win in official_windows:
            row = dict(win)
            row["runway"] = _window_runway(
                row.get("used_percent"),
                row.get("resets_at"),
                row.get("window_minutes"),
                row.get("status"),
                now_ts,
            )
            enriched_windows.append(row)
        obs_epochs = [ep for ep in (_epoch(w.get("observed_at")) for w in enriched_windows) if ep is not None]
        latest_obs = max(obs_epochs) if obs_epochs else _epoch(official_cache.get("observed_at"))
        return {
            "kind": "official",
            "signal": "official",
            "observed_at": _iso(latest_obs),
            "windows": enriched_windows,
            "samples": capacity,
            "current": current,
            "events": formatted_events,
        }

    return {
        "kind": "estimate",
        "signal": "estimate",
        "observed_at": _iso(now_ts) if current is not None else None,
        "windows": [],
        "samples": capacity,
        "current": current,
        "events": formatted_events,
    }


def summarize_opencode(events, now):
    deduped = _dedupe_opencode_events(events or [])
    if not deduped:
        return {
            "kind": "none",
            "available": False,
            "reason": "provider_dependent_no_local_quota",
            "events": [],
        }
    recent = sorted(deduped, key=lambda ev: ev["at"], reverse=True)[:RECENT_EVENTS]
    return {
        "kind": "event",
        "available": True,
        "reason": "limit_events_only",
        "events": [{
            "at": _iso(ev["at"]),
            "type": ev.get("type"),
            "provider": ev.get("provider"),
            "resets_at": _iso(ev.get("resets_at")),
        } for ev in recent],
    }


def summarize_gemini():
    return {
        "kind": "none",
        "available": False,
        "reason": "no_local_quota_signal",
        "windows": [],
        "events": [],
    }


def summarize_cline():
    return {
        "kind": "none",
        "available": False,
        "reason": "no_local_quota_signal",
        "windows": [],
        "events": [],
    }


# ---------- unified entries ----------

_DASHBOARD_ENTRY_KEYS = (
    "source", "group", "window", "window_minutes", "used_percent", "resets_at",
    "signal", "status", "observed_at", "reason",
)

_STATUS_SEVERITY = {
    "ok": 0,
    "warn": 1,
    "critical": 2,
    "exhausted": 3,
}


def _derive_status_level(used_percent, status, pace):
    """Return canonical severity level for one quota entry."""
    if status == "hit" or used_percent >= 100.0:
        return "exhausted"
    if isinstance(pace, dict):
        level = pace.get("status_level")
        if level in _STATUS_SEVERITY:
            return level
    if used_percent >= 90.0:
        return "critical"
    if used_percent >= 75.0:
        return "warn"
    return "ok"


def _bottleneck_key(item):
    """Sort key picking the tightest window within one tool (lowest key wins)."""
    eta = item.get("eta_to_limit_minutes")
    return (
        -_STATUS_SEVERITY[item["status_level"]],
        -item["used_percent"],
        0 if eta is not None else 1,
        eta if eta is not None else 0,
        item.get("window") or "",
        item.get("_group") or "",
    )


def _ranking_key(item):
    """Sort key ranking tools from healthiest (lowest) to tightest (highest)."""
    projected = item.get("projected_utilization_pct")
    return (
        _STATUS_SEVERITY[item["status_level"]],
        item["used_percent"],
        0 if projected is not None else 1,
        projected if projected is not None else 0.0,
        item["source"],
    )


def _public_recommendation_item(item):
    return {
        "source": item["source"],
        "label": item["label"],
        "window": item["window"],
        "used_percent": item["used_percent"],
        "headroom_pct": item["headroom_pct"],
        "status_level": item["status_level"],
        "projected_utilization_pct": item["projected_utilization_pct"],
        "eta_to_limit_minutes": item["eta_to_limit_minutes"],
    }


def recommend_best_tool(report):
    """Rank comparable tools by bottleneck quota headroom and return a recommendation.

    Considers only non-expired entries with a real, finite, non-negative numeric
    ``used_percent`` (excluding ``bool``). Each tool is represented by its single
    tightest window. Returns ``None`` when fewer than two tools are comparable.
    """
    if not isinstance(report, dict):
        return None
    entries = report.get("entries")
    if not isinstance(entries, (list, tuple)):
        return None

    by_source = {}
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        source = _text(entry.get("source"))
        if source is None:
            continue
        if entry.get("signal") == "none":
            continue
        status = entry.get("status")
        if status == "expired":
            continue
        used = _number(entry.get("used_percent"))
        if used is None or used < 0.0:
            continue
        pace = entry.get("pace") if isinstance(entry.get("pace"), dict) else None
        status_level = _derive_status_level(used, status, pace)
        raw_eta = _number(pace.get("eta_to_limit_minutes")) if pace else None
        eta = int(round(raw_eta)) if (raw_eta is not None and raw_eta >= 0.0) else None
        raw_proj = _number(pace.get("projected_utilization_pct")) if pace else None
        projected = round(raw_proj, 1) if (raw_proj is not None and raw_proj >= 0.0) else None
        used_rounded = round(used, 2)
        candidate = {
            "source": source,
            "label": _SOURCE_LABELS.get(source, source.title()),
            "window": _text(entry.get("window")),
            "used_percent": used_rounded,
            "headroom_pct": round(max(0.0, 100.0 - used), 2),
            "status_level": status_level,
            "projected_utilization_pct": projected,
            "eta_to_limit_minutes": eta,
            "_group": _text(entry.get("group")),
        }
        prior = by_source.get(source)
        if prior is None or _bottleneck_key(candidate) < _bottleneck_key(prior):
            by_source[source] = candidate

    if len(by_source) < 2:
        return None

    ordered = sorted(by_source.values(), key=_ranking_key)
    ranking = [_public_recommendation_item(item) for item in ordered]
    all_exhausted = all(item["status_level"] == "exhausted" for item in ranking)
    all_healthy = all(item["status_level"] == "ok" for item in ranking)
    recommended = None if all_exhausted else dict(ranking[0])
    tightest = ranking[-1]
    avoid = (
        dict(tightest)
        if tightest["status_level"] in ("warn", "critical", "exhausted")
        else None
    )
    return {
        "recommended": recommended,
        "avoid": avoid,
        "ranking": ranking,
        "all_healthy": all_healthy,
        "all_exhausted": all_exhausted,
    }


FLEET_TIGHT_PERCENT = 80.0
FLEET_EXHAUSTED_PERCENT = 100.0


def summarize_quota_fleet(entries, *, now=None):
    """Summarize active tool health counts, soonest reset, and best tool.

    Pure and deterministic when ``now`` is supplied. Skips non-dict rows,
    ``signal == "none"`` placeholders, expired windows, and invalid numeric
    values (``bool``, ``NaN``, ``Inf``, or negative ``used_percent``).
    """
    empty = {
        "active_tools": 0,
        "healthy_tools": 0,
        "tight_tools": 0,
        "exhausted_tools": 0,
        "next_reset": None,
        "best_available": None,
    }
    if not isinstance(entries, (list, tuple)):
        return empty

    if now is None:
        now_ts = datetime.now(config.TZ).timestamp()
    else:
        now_ts = _to_epoch(now)

    tool_states = {}
    valid_entries = []
    best_reset = None

    for entry in entries:
        if not isinstance(entry, dict):
            continue
        source = _text(entry.get("source"))
        if source is None:
            continue
        if entry.get("signal") == "none":
            continue
        status = entry.get("status")
        if status == "expired":
            continue

        reset_ts = _to_epoch(entry.get("resets_at"))
        if reset_ts is not None and now_ts is not None and reset_ts <= now_ts:
            continue

        has_hit = status == "hit" or entry.get("has_hit") is True
        used = _number(entry.get("used_percent"))
        if used is not None and used < 0.0:
            used = None
        if not has_hit and used is None:
            continue

        state = tool_states.get(source)
        if state is None:
            state = {"max_used": None, "has_hit": False}
            tool_states[source] = state
        if has_hit:
            state["has_hit"] = True
        if used is not None and (state["max_used"] is None or used > state["max_used"]):
            state["max_used"] = used

        rec_entry = (
            dict(entry, status="hit")
            if (entry.get("has_hit") is True and status != "hit")
            else entry
        )
        valid_entries.append(rec_entry)

        if reset_ts is not None and now_ts is not None:
            remaining_raw = reset_ts - now_ts
            if math.isfinite(remaining_raw) and remaining_raw > 0.0:
                try:
                    resets_iso = _iso(reset_ts)
                except (OSError, OverflowError, ValueError):
                    resets_iso = None
                if resets_iso is not None:
                    window_name = _text(entry.get("window"))
                    group_name = _text(entry.get("group"))
                    sort_key = (
                        remaining_raw,
                        source,
                        window_name or "",
                        group_name or "",
                        reset_ts,
                    )
                    if best_reset is None or sort_key < best_reset[0]:
                        best_reset = (sort_key, {
                            "source": source,
                            "label": _SOURCE_LABELS.get(source, source.title()),
                            "window": window_name,
                            "resets_at": resets_iso,
                            "remaining_seconds": max(1, int(round(remaining_raw))),
                            "remaining_minutes": max(1, int(round(remaining_raw / 60.0))),
                        })

    healthy_tools = 0
    tight_tools = 0
    exhausted_tools = 0
    for state in tool_states.values():
        max_used = state["max_used"]
        if state["has_hit"] or (max_used is not None and max_used >= FLEET_EXHAUSTED_PERCENT):
            exhausted_tools += 1
        elif max_used is not None and max_used >= FLEET_TIGHT_PERCENT:
            tight_tools += 1
        else:
            healthy_tools += 1

    rec = recommend_best_tool({"entries": valid_entries})
    best_available = (
        dict(rec["recommended"])
        if isinstance(rec, dict) and isinstance(rec.get("recommended"), dict)
        else None
    )

    return {
        "active_tools": healthy_tools + tight_tools + exhausted_tools,
        "healthy_tools": healthy_tools,
        "tight_tools": tight_tools,
        "exhausted_tools": exhausted_tools,
        "next_reset": best_reset[1] if best_reset is not None else None,
        "best_available": best_available,
    }


_FLEET_ANSI_RE = re.compile(
    r"\x1b(?:"
    r"\[[0-?]*[ -/]*[@-~]?"
    r"|\][^\x07\x1b]*(?:\x07|\x1b\\)?"
    r"|[PX^_][^\x1b]*(?:\x1b\\)?"
    r"|[()*+][ -~]"
    r"|[@-Z\\-_]"
    r")"
    r"|\x9b[0-?]*[ -/]*[@-~]?"
    r"|\x9d[^\x07\x1b\x9c]*(?:\x07|\x1b\\|\x9c)?"
    r"|[\x90\x98\x9e\x9f][^\x1b\x9c]*(?:\x1b\\|\x9c)?"
)
_FLEET_BIDI_CTRL_RE = re.compile(
    r"[\u00ad\u061c\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff\ufff9-\ufffb]+"
)
_FLEET_CTRL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]+")
_FLEET_PATH_SEG = r"[^\s\\/|]"
_FLEET_PATH_DIR_WORD = rf"(?!{_FLEET_PATH_SEG}*\.[a-zA-Z]{{2,5}}(?: |$)){_FLEET_PATH_SEG}+"
_FLEET_PATH_DIR = rf"(?:{_FLEET_PATH_DIR_WORD}(?:[ ]{_FLEET_PATH_DIR_WORD}){{0,4}}|{_FLEET_PATH_SEG}+)"
_FLEET_PATH_TAIL = rf"{_FLEET_PATH_SEG}+(?:[ ]{_FLEET_PATH_SEG}+\.[A-Za-z0-9]{{1,8}})?"
_FLEET_PATH_RE = re.compile(
    r"(?i)(?:"
    rf"\bfile:(?://|/)[^\s\\/|]*(?:(?:\\|/)(?:{_FLEET_PATH_DIR}(?:\\|/))*({_FLEET_PATH_TAIL})?)?"
    rf"|\\\\{_FLEET_PATH_SEG}+\\(?:{_FLEET_PATH_DIR}\\)*({_FLEET_PATH_TAIL})?"
    rf"|(?<![A-Za-z0-9:])//{_FLEET_PATH_SEG}+/(?:{_FLEET_PATH_DIR}/)*({_FLEET_PATH_TAIL})?"
    rf"|(?<![A-Za-z0-9])[A-Za-z]:[\\/](?:{_FLEET_PATH_DIR}[\\/])*{_FLEET_PATH_TAIL}"
    rf"|(?<![\w/])~[A-Za-z0-9._-]*[\\/](?:{_FLEET_PATH_DIR}[\\/])*{_FLEET_PATH_TAIL}"
    rf"|(?<![A-Za-z0-9:])/{{1,2}}(?:Users|home|private|var|tmp|etc|opt|root|mnt|media|Volumes)\b(?:/(?:{_FLEET_PATH_DIR}/)*{_FLEET_PATH_TAIL})?"
    rf"|\\(?:Users|home|private|var|tmp|etc|opt|root|mnt|media|Volumes)\b(?:\\(?:{_FLEET_PATH_DIR}\\)*{_FLEET_PATH_TAIL})?"
    rf"|(?<![\w/:])/(?:[A-Za-z._-][^/\s|]*/)+{_FLEET_PATH_TAIL}"
    r")"
)
_FLEET_WS_RE = re.compile(r"\s+")

_FLEET_STATUS_RANK = {
    "exhausted": 5,
    "critical": 4,
    "tight": 3,
    "healthy": 2,
    "event": 1,
    "expired": 0,
}

_FLEET_STATUS_LABELS = {
    "en": {
        "healthy": "healthy",
        "tight": "tight",
        "critical": "critical",
        "exhausted": "exhausted",
        "expired": "expired",
        "event": "limit event",
        "empty": "no data",
    },
    "zh": {
        "healthy": "健康",
        "tight": "偏紧",
        "critical": "危急",
        "exhausted": "已满",
        "expired": "已过期",
        "event": "撞限事件",
        "empty": "无数据",
    },
}

_FLEET_SIGNAL_LABELS = {
    "en": {
        "official": "official",
        "estimate": "estimate",
        "event": "limit event",
        "official+estimate": "official + estimate",
    },
    "zh": {
        "official": "官方",
        "estimate": "估算",
        "event": "撞限事件",
        "official+estimate": "官方 + 估算",
    },
}


def _fleet_is_zh(lang):
    return isinstance(lang, str) and lang.strip().lower().startswith("zh")


def _fleet_md_cell(value, *, fallback="\u2014"):
    """Sanitize untrusted text for a single Markdown table cell."""
    if value is None or isinstance(value, bool):
        return fallback
    if isinstance(value, float) and not math.isfinite(value):
        return fallback
    text = _FLEET_ANSI_RE.sub("", str(value))
    text = _FLEET_BIDI_CTRL_RE.sub("", text)
    if not text.isascii():
        import unicodedata
        text = "".join(ch for ch in text if unicodedata.category(ch) != "Cf")
    text = _FLEET_CTRL_RE.sub(" ", text)
    text = _FLEET_PATH_RE.sub("", text)
    text = _FLEET_WS_RE.sub(" ", text).strip()
    if not text:
        return fallback
    # Escape backslashes before pipes so `\|` cannot unescape the cell delimiter.
    return text.replace("\\", "\\\\").replace("|", "\\|")


def _fleet_str(value):
    return value if isinstance(value, str) else None


def _fleet_count(value):
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return 0
    return value


def _fleet_fmt_pct(value):
    num = _number(value)
    if num is None or num < 0.0:
        return "\u2014"
    rounded = round(num, 1)
    if rounded == 0.0:
        rounded = 0.0
    return f"{_fmt_number(rounded)}%"


def _fleet_status_key(raw_status):
    if not isinstance(raw_status, str):
        return None
    norm = _FLEET_WS_RE.sub(" ", _FLEET_CTRL_RE.sub(" ", _FLEET_BIDI_CTRL_RE.sub("", _FLEET_ANSI_RE.sub("", raw_status)))).strip().lower()
    if not norm:
        return None
    return {
        "ok": "healthy",
        "safe": "healthy",
        "healthy": "healthy",
        "warn": "tight",
        "warning": "tight",
        "caution": "tight",
        "tight": "tight",
        "critical": "critical",
        "high": "critical",
        "exhausted": "exhausted",
        "hit": "exhausted",
        "full": "exhausted",
        "expired": "expired",
        "stale": "expired",
        "event": "event",
        "limit_event": "event",
        "empty": "empty",
        "none": "empty",
        "no_data": "empty",
        "no data": "empty",
    }.get(norm)


def _fleet_status_text(key_or_raw, is_zh):
    labels = _FLEET_STATUS_LABELS["zh" if is_zh else "en"]
    key = _fleet_status_key(key_or_raw)
    if key is not None:
        return labels[key]
    return _fleet_md_cell(key_or_raw) if isinstance(key_or_raw, str) else "\u2014"


def _fleet_signal_key(raw_signal):
    if not isinstance(raw_signal, str):
        return None
    norm = _FLEET_WS_RE.sub(" ", _FLEET_CTRL_RE.sub(" ", _FLEET_BIDI_CTRL_RE.sub("", _FLEET_ANSI_RE.sub("", raw_signal)))).strip().lower()
    if norm in ("official", "estimate", "event", "none"):
        return norm
    if norm in ("official+estimate", "official + estimate"):
        return "official+estimate"
    if norm in ("limit event", "limit_event"):
        return "event"
    return None


def _fleet_signal_text(raw_signal, is_zh):
    labels = _FLEET_SIGNAL_LABELS["zh" if is_zh else "en"]
    key = _fleet_signal_key(raw_signal)
    if key in labels:
        return labels[key]
    if key == "none" or not isinstance(raw_signal, str):
        return "\u2014"
    return _fleet_md_cell(raw_signal)


def _fleet_tool_label(source, explicit_label=None):
    if isinstance(explicit_label, str):
        cleaned = _fleet_md_cell(explicit_label, fallback="")
        if cleaned:
            return cleaned
    if isinstance(source, str):
        known = _SOURCE_LABELS.get(source.strip().lower())
        if known:
            return known
        cleaned = _fleet_md_cell(source, fallback="")
        if cleaned:
            return cleaned
    return "\u2014"


def _fleet_reset_seconds(obj, now_ts):
    if not isinstance(obj, dict):
        return None
    for sec_key in ("remaining_seconds", "resets_in_seconds", "reset_seconds"):
        secs = _number(obj.get(sec_key))
        if secs is not None and secs >= 0.0:
            return secs
    mins = _number(obj.get("remaining_minutes"))
    if mins is not None and mins >= 0.0:
        return mins * 60.0
    if now_ts is not None:
        reset_ts = _to_epoch(obj.get("resets_at"))
        if reset_ts is not None:
            diff = reset_ts - now_ts
            if math.isfinite(diff) and diff >= 0.0:
                return diff
    return None


def format_reset_countdown(seconds, *, lang="en") -> str:
    """Format a remaining duration in seconds as a compact countdown string.

    Returns ``"\u2014"`` for ``None``, ``bool``, non-numeric values, ``NaN``,
    ``Inf``, or negative durations. English output is strictly cp1252-safe.
    """
    is_zh = _fleet_is_zh(lang)
    num = _number(seconds)
    if num is None or num < 0.0:
        return "\u2014"
    if num == 0.0:
        return "已到期" if is_zh else "now"
    if num < 60.0:
        return "<1分" if is_zh else "<1m"
    total_minutes = int(num // 60.0)
    if total_minutes < 60:
        return f"{total_minutes}分" if is_zh else f"{total_minutes}m"
    if total_minutes < 1440:
        hours, mins = divmod(total_minutes, 60)
        if is_zh:
            return f"{hours}小时 {mins}分" if mins else f"{hours}小时"
        return f"{hours}h {mins}m" if mins else f"{hours}h"
    days, rem_minutes = divmod(total_minutes, 1440)
    hours = rem_minutes // 60
    if is_zh:
        return f"{days}天 {hours}小时" if hours else f"{days}天"
    return f"{days}d {hours}h" if hours else f"{days}d"


def _fleet_rows_from_entries(entries, now_ts):
    grouped = {}
    no_signal = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        raw_source = _fleet_str(entry.get("source"))
        if not raw_source or not raw_source.strip():
            continue
        source_key = raw_source.strip()
        sig = _fleet_signal_key(entry.get("signal"))
        status_raw = _fleet_str(entry.get("status"))
        status_norm = status_raw.strip().lower() if status_raw else ""

        if sig == "none" or status_norm == "unavailable":
            no_signal.append((source_key, _fleet_str(entry.get("label"))))
            continue

        row = grouped.get(source_key)
        if row is None:
            row = {
                "source": source_key,
                "label": _fleet_str(entry.get("label")),
                "signals": set(),
                "peak_used": None,
                "has_hit": False,
                "has_active": False,
                "has_event": False,
                "has_expired": False,
                "next_reset_seconds": None,
            }
            grouped[source_key] = row

        if sig in ("official", "estimate", "event"):
            row["signals"].add(sig)

        reset_ts = _to_epoch(entry.get("resets_at"))
        is_expired = (
            status_norm in ("expired", "stale")
            or (reset_ts is not None and now_ts is not None and reset_ts <= now_ts)
        )
        if is_expired:
            row["has_expired"] = True
            continue

        if sig == "event":
            row["has_event"] = True
        has_hit = status_norm == "hit" or entry.get("has_hit") is True
        used = _number(entry.get("used_percent"))
        if used is not None and used < 0.0:
            used = None
        if has_hit or used is not None:
            row["has_active"] = True
        if has_hit:
            row["has_hit"] = True
        if used is not None and (row["peak_used"] is None or used > row["peak_used"]):
            row["peak_used"] = used

        secs = _fleet_reset_seconds(entry, now_ts)
        if secs is not None and secs > 0.0:
            if row["next_reset_seconds"] is None or secs < row["next_reset_seconds"]:
                row["next_reset_seconds"] = secs

    rows = []
    for data in grouped.values():
        sigs = data["signals"]
        if "official" in sigs and "estimate" in sigs:
            signal_val = "official+estimate"
        elif "official" in sigs:
            signal_val = "official"
        elif "estimate" in sigs:
            signal_val = "estimate"
        elif "event" in sigs:
            signal_val = "event"
        else:
            signal_val = None

        if data["has_hit"] or (data["peak_used"] is not None and data["peak_used"] >= FLEET_EXHAUSTED_PERCENT):
            status_key = "exhausted"
        elif data["peak_used"] is not None and data["peak_used"] >= FLEET_TIGHT_PERCENT:
            status_key = "tight"
        elif data["has_active"]:
            status_key = "healthy"
        elif data["has_event"]:
            status_key = "event"
        elif data["has_expired"]:
            status_key = "expired"
        else:
            status_key = None

        rows.append({
            "source": data["source"],
            "label": _fleet_tool_label(data["source"], data["label"]),
            "signal": signal_val,
            "peak_used": data["peak_used"] if status_key != "expired" else None,
            "status_key": status_key,
            "status_raw": status_key,
            "next_reset_seconds": data["next_reset_seconds"],
        })
    return rows, no_signal


def _fleet_rows_from_tools(tools, now_ts):
    rows = []
    no_signal = []
    for item in tools:
        if not isinstance(item, dict):
            continue
        raw_source = (
            _fleet_str(item.get("source"))
            or _fleet_str(item.get("tool"))
            or _fleet_str(item.get("name"))
            or _fleet_str(item.get("label"))
        )
        raw_label = _fleet_str(item.get("label")) or _fleet_str(item.get("name"))
        if not raw_source and not raw_label:
            continue
        source_key = (raw_source or raw_label).strip()
        raw_sig = (
            _fleet_str(item.get("signal"))
            or _fleet_str(item.get("source_type"))
            or _fleet_str(item.get("kind"))
        )
        sig = _fleet_signal_key(raw_sig)
        raw_status = _fleet_str(item.get("status")) or _fleet_str(item.get("status_level"))
        status_key = _fleet_status_key(raw_status)
        if sig == "none" or (raw_status and raw_status.strip().lower() in ("unavailable", "unsupported")):
            no_signal.append((source_key, raw_label))
            continue
        peak = _number(item.get("peak_used"))
        if peak is None:
            peak = _number(item.get("used_percent"))
        if peak is not None and peak < 0.0:
            peak = None
        if status_key is None:
            if item.get("has_hit") is True or (peak is not None and peak >= FLEET_EXHAUSTED_PERCENT):
                status_key = "exhausted"
            elif peak is not None and peak >= FLEET_TIGHT_PERCENT:
                status_key = "tight"
            elif peak is not None:
                status_key = "healthy"
            elif sig == "event":
                status_key = "event"
        secs = _fleet_reset_seconds(item, now_ts)
        if secs is None and isinstance(item.get("next_reset"), dict):
            secs = _fleet_reset_seconds(item["next_reset"], now_ts)
        elif secs is None:
            nr = _number(item.get("next_reset"))
            if nr is not None and nr >= 0.0:
                secs = nr
        rows.append({
            "source": source_key,
            "label": _fleet_tool_label(source_key, raw_label),
            "signal": sig if sig is not None else raw_sig,
            "peak_used": None if status_key == "expired" else peak,
            "status_key": status_key,
            "status_raw": status_key if status_key is not None else raw_status,
            "next_reset_seconds": secs,
        })
    return rows, no_signal


def _fleet_rows_from_summary(summary, now_ts):
    merged = {}
    best = summary.get("best_available")
    if isinstance(best, dict):
        src = _fleet_str(best.get("source")) or _fleet_str(best.get("label"))
        if src:
            src_key = src.strip()
            used = _number(best.get("used_percent"))
            if used is not None and used < 0.0:
                used = None
            raw_status = _fleet_str(best.get("status_level")) or _fleet_str(best.get("status"))
            status_key = _fleet_status_key(raw_status)
            raw_sig = _fleet_str(best.get("signal")) or _fleet_str(best.get("source_type"))
            merged[src_key] = {
                "source": src_key,
                "label": _fleet_tool_label(src_key, _fleet_str(best.get("label"))),
                "signal": _fleet_signal_key(raw_sig) or raw_sig,
                "peak_used": used,
                "status_key": status_key,
                "status_raw": status_key if status_key is not None else raw_status,
                "next_reset_seconds": _fleet_reset_seconds(best, now_ts),
            }
    nxt = summary.get("next_reset")
    if isinstance(nxt, dict):
        src = _fleet_str(nxt.get("source")) or _fleet_str(nxt.get("label"))
        if src:
            src_key = src.strip()
            secs = _fleet_reset_seconds(nxt, now_ts)
            existing = merged.get(src_key)
            if existing is not None:
                if existing["next_reset_seconds"] is None or (
                    secs is not None and secs < existing["next_reset_seconds"]
                ):
                    existing["next_reset_seconds"] = secs
            else:
                raw_sig = _fleet_str(nxt.get("signal")) or _fleet_str(nxt.get("source_type"))
                raw_status = _fleet_str(nxt.get("status_level")) or _fleet_str(nxt.get("status"))
                status_key = _fleet_status_key(raw_status)
                merged[src_key] = {
                    "source": src_key,
                    "label": _fleet_tool_label(src_key, _fleet_str(nxt.get("label"))),
                    "signal": _fleet_signal_key(raw_sig) or raw_sig,
                    "peak_used": None,
                    "status_key": status_key,
                    "status_raw": status_key if status_key is not None else raw_status,
                    "next_reset_seconds": secs,
                }
    return list(merged.values())


def render_quota_fleet_markdown(fleet_report, *, lang="en") -> str:
    """Render a compact bilingual Markdown summary card for the quota fleet.

    Accepts the dict returned by :func:`summarize_quota_fleet`, a full report
    from :func:`summarize_sources` / :func:`collect`, or a dict containing a
    ``tools`` list. Pure and read-only: strips 7-bit and 8-bit ANSI escapes,
    Unicode bidi/``Cf``/control characters, redacts local paths, and escapes
    Markdown table delimiters. Never mislabels estimates as official data.
    """
    is_zh = _fleet_is_zh(lang)
    title = "### 配额舰队总览" if is_zh else "### Quota Fleet Summary"
    empty_note = (
        "暂无活跃的配额信号。"
        if is_zh
        else "No active quota signals found."
    )

    if not isinstance(fleet_report, dict):
        summary_line = (
            "**状态：** 无数据 | **活跃工具：** 0 | **下次重置：** \u2014"
            if is_zh
            else "**Status:** no data | **Active tools:** 0 | **Next reset:** \u2014"
        )
        return "\n".join((title, "", summary_line, "", empty_note))

    now_ts = None
    for now_key in ("now", "generated_at"):
        if now_key in fleet_report:
            candidate = _to_epoch(fleet_report.get(now_key))
            if candidate is not None:
                now_ts = candidate
                break

    summary = (
        fleet_report["fleet_summary"]
        if isinstance(fleet_report.get("fleet_summary"), dict)
        else fleet_report
    )

    rows = []
    no_signal_raw = []
    raw_tools = fleet_report.get("tools")
    raw_entries = fleet_report.get("entries")
    if isinstance(raw_tools, (list, tuple)):
        rows, no_signal_raw = _fleet_rows_from_tools(raw_tools, now_ts)
    elif isinstance(raw_entries, (list, tuple)):
        rows, no_signal_raw = _fleet_rows_from_entries(raw_entries, now_ts)
        if not isinstance(fleet_report.get("fleet_summary"), dict):
            summary = summarize_quota_fleet(raw_entries, now=now_ts)
    else:
        rows = _fleet_rows_from_summary(summary, now_ts)

    for extra_key in ("unsupported", "unavailable", "no_signal"):
        extras = fleet_report.get(extra_key)
        if isinstance(extras, (list, tuple)):
            for item in extras:
                if isinstance(item, str) and item.strip():
                    no_signal_raw.append((item.strip(), None))
                elif isinstance(item, dict):
                    src = _fleet_str(item.get("source")) or _fleet_str(item.get("tool")) or _fleet_str(item.get("name"))
                    lbl = _fleet_str(item.get("label")) or _fleet_str(item.get("name"))
                    if src or lbl:
                        no_signal_raw.append(((src or lbl).strip(), lbl))

    healthy_count = _fleet_count(summary.get("healthy_tools"))
    tight_count = _fleet_count(summary.get("tight_tools"))
    exhausted_count = _fleet_count(summary.get("exhausted_tools"))
    active_count = _fleet_count(summary.get("active_tools"))
    if active_count == 0 and (healthy_count or tight_count or exhausted_count):
        active_count = healthy_count + tight_count + exhausted_count
    if active_count == 0 and rows:
        for row in rows:
            sk = row.get("status_key")
            if sk == "exhausted":
                exhausted_count += 1
            elif sk in ("tight", "critical"):
                tight_count += 1
            elif sk == "healthy":
                healthy_count += 1
        active_count = healthy_count + tight_count + exhausted_count

    explicit_status = (
        _fleet_str(fleet_report.get("highest_pressure"))
        or _fleet_str(fleet_report.get("status"))
        or _fleet_str(summary.get("highest_pressure"))
        or _fleet_str(summary.get("status"))
    )
    if explicit_status is not None:
        status_display = _fleet_status_text(explicit_status, is_zh)
    elif exhausted_count > 0:
        status_display = _fleet_status_text("exhausted", is_zh)
    elif tight_count > 0:
        status_display = _fleet_status_text("tight", is_zh)
    elif healthy_count > 0:
        status_display = _fleet_status_text("healthy", is_zh)
    elif any(row.get("status_key") == "event" for row in rows):
        status_display = _fleet_status_text("event", is_zh)
    elif any(row.get("status_key") == "expired" for row in rows):
        status_display = _fleet_status_text("expired", is_zh)
    else:
        status_display = _fleet_status_text("empty", is_zh)

    breakdown_parts = []
    if is_zh:
        if healthy_count:
            breakdown_parts.append(f"{healthy_count} 个健康")
        if tight_count:
            breakdown_parts.append(f"{tight_count} 个偏紧")
        if exhausted_count:
            breakdown_parts.append(f"{exhausted_count} 个已满")
        active_display = f"{active_count}（{'，'.join(breakdown_parts)}）" if breakdown_parts else str(active_count)
    else:
        if healthy_count:
            breakdown_parts.append(f"{healthy_count} healthy")
        if tight_count:
            breakdown_parts.append(f"{tight_count} tight")
        if exhausted_count:
            breakdown_parts.append(f"{exhausted_count} exhausted")
        active_display = f"{active_count} ({', '.join(breakdown_parts)})" if breakdown_parts else str(active_count)

    next_reset_display = "\u2014"
    nxt = summary.get("next_reset")
    if isinstance(nxt, dict):
        secs = _fleet_reset_seconds(nxt, now_ts)
        countdown = format_reset_countdown(secs, lang=lang)
        if countdown != "\u2014":
            nxt_label = _fleet_tool_label(
                _fleet_str(nxt.get("source")),
                _fleet_str(nxt.get("label")),
            )
            nxt_win_raw = _fleet_str(nxt.get("window"))
            nxt_win = _fleet_md_cell(nxt_win_raw, fallback="") if nxt_win_raw else ""
            if is_zh:
                who = f"{nxt_label}（{nxt_win}）" if nxt_win else nxt_label
                if countdown == "已到期":
                    next_reset_display = f"{who}{countdown}" if nxt_win else f"{who} {countdown}"
                else:
                    next_reset_display = f"{who}约 {countdown}后" if nxt_win else f"{who} 约 {countdown}后"
            else:
                who = f"{nxt_label} ({nxt_win})" if nxt_win else nxt_label
                next_reset_display = f"{who} {countdown}" if countdown == "now" else f"{who} in {countdown}"
    elif rows:
        timed = [r for r in rows if r.get("next_reset_seconds") is not None]
        if timed:
            soonest = min(timed, key=lambda r: (r["next_reset_seconds"], r["label"]))
            countdown = format_reset_countdown(soonest["next_reset_seconds"], lang=lang)
            if countdown != "\u2014":
                if is_zh:
                    next_reset_display = (
                        f"{soonest['label']} {countdown}"
                        if countdown == "已到期"
                        else f"{soonest['label']} 约 {countdown}后"
                    )
                else:
                    next_reset_display = (
                        f"{soonest['label']} {countdown}"
                        if countdown == "now"
                        else f"{soonest['label']} in {countdown}"
                    )

    if is_zh:
        summary_line = (
            f"**状态：** {status_display} | **活跃工具：** {active_display} | **下次重置：** {next_reset_display}"
        )
    else:
        summary_line = (
            f"**Status:** {status_display} | **Active tools:** {active_display} | **Next reset:** {next_reset_display}"
        )

    lines = [title, "", summary_line]

    if rows:
        rows.sort(
            key=lambda r: (
                -_FLEET_STATUS_RANK.get(r.get("status_key"), -1),
                -(r["peak_used"] if r["peak_used"] is not None else -1.0),
                r["label"].lower(),
            )
        )
        header = (
            "| 工具 | 数据来源 | 峰值占用 | 状态 | 下次重置 |"
            if is_zh
            else "| Tool | Source Type | Peak Used | Status | Next Reset |"
        )
        separator = "| --- | --- | --- | --- | --- |"
        lines.extend(["", header, separator])
        for row in rows:
            tool_cell = row["label"]
            source_cell = _fleet_signal_text(row.get("signal"), is_zh)
            used_cell = _fleet_fmt_pct(row.get("peak_used"))
            status_cell = _fleet_status_text(row.get("status_raw"), is_zh)
            reset_cell = format_reset_countdown(row.get("next_reset_seconds"), lang=lang)
            lines.append(f"| {tool_cell} | {source_cell} | {used_cell} | {status_cell} | {reset_cell} |")
    else:
        lines.extend(["", empty_note])

    active_sources = {r["source"].strip().lower() for r in rows if r.get("source")}
    seen_missing = set()
    missing_labels = []
    for src_key, raw_label in no_signal_raw:
        if src_key.strip().lower() in active_sources:
            continue
        label = _fleet_tool_label(src_key, raw_label)
        if label == "\u2014":
            continue
        dedupe_key = label.lower()
        if dedupe_key in seen_missing:
            continue
        seen_missing.add(dedupe_key)
        missing_labels.append(label)
    if missing_labels:
        missing_labels.sort(key=lambda s: s.lower())
        if is_zh:
            lines.extend(["", f"> 暂无本地配额信号：{'、'.join(missing_labels)}"])
        else:
            lines.extend(["", f"> No local quota signal: {', '.join(missing_labels)}"])

    return "\n".join(lines)


ROUTING_ADVICE_SCHEMA = "tokens.quota_routing_advice.v1"
ROUTING_RECOMMENDED_BELOW_PCT = 75.0
ROUTING_AVOID_AT_PCT = 95.0
ROUTING_OFFICIAL_BONUS_PCT = 10.0

_ROUTING_WIN_DIR = rf"{_FLEET_PATH_SEG}+(?:[ ]{_FLEET_PATH_SEG}+){{0,4}}"
_ROUTING_FILE_EXT = (
    r"\.(?:txt|log|json|jsonl|py|js|ts|tsx|jsx|md|yml|yaml|toml|csv|xml|html|css|"
    r"pdf|xlsx|docx|pem|key|env|sh|cfg|ini|conf|db|sqlite|zip|tar|gz|bin|exe|dmg|pkg)"
)
_ROUTING_POSIX_DIR_WORD = rf"(?!{_FLEET_PATH_SEG}*{_ROUTING_FILE_EXT}(?: |$)){_FLEET_PATH_SEG}+"
_ROUTING_POSIX_DIR = rf"(?:{_ROUTING_POSIX_DIR_WORD}(?:[ ]{_ROUTING_POSIX_DIR_WORD}){{0,4}}|{_FLEET_PATH_SEG}+)"
_ROUTING_PATH_TAIL = rf"{_FLEET_PATH_SEG}+(?:(?:[ ]{_FLEET_PATH_SEG}+){{0,3}}[ ]{_FLEET_PATH_SEG}+\.[A-Za-z0-9]{{1,8}})?"
_ROUTING_PATH_RE = re.compile(
    r"(?i)(?:"
    rf"\bfile:(?://|/)[^\s\\/|]*(?:(?:\\|/)(?:{_ROUTING_POSIX_DIR}(?:\\|/))*(?:{_ROUTING_PATH_TAIL})?)?"
    rf"|\\\\{_FLEET_PATH_SEG}+\\(?:{_ROUTING_WIN_DIR}\\)*(?:{_ROUTING_PATH_TAIL})?"
    rf"|(?<![A-Za-z0-9:])//{_FLEET_PATH_SEG}+/(?:{_ROUTING_POSIX_DIR}/)*(?:{_ROUTING_PATH_TAIL})?"
    rf"|(?<![A-Za-z0-9])[A-Za-z]:\\(?:{_ROUTING_WIN_DIR}\\)*{_ROUTING_PATH_TAIL}"
    rf"|(?<![A-Za-z0-9])[A-Za-z]:/(?:{_ROUTING_POSIX_DIR}/)*{_ROUTING_PATH_TAIL}"
    rf"|(?<![\w/])~[A-Za-z0-9._-]*\\(?:{_ROUTING_WIN_DIR}\\)*{_ROUTING_PATH_TAIL}"
    rf"|(?<![\w/])~[A-Za-z0-9._-]*/(?:{_ROUTING_POSIX_DIR}/)*{_ROUTING_PATH_TAIL}"
    rf"|(?<![A-Za-z0-9:])/{{1,2}}(?:Users|home|private|var|tmp|etc|opt|root|mnt|media|Volumes)\b(?:/(?:{_ROUTING_POSIX_DIR}/)*{_ROUTING_PATH_TAIL})?"
    rf"|\\(?:Users|home|private|var|tmp|etc|opt|root|mnt|media|Volumes)\b(?:\\(?:{_ROUTING_WIN_DIR}\\)*{_ROUTING_PATH_TAIL})?"
    rf"|(?<![\w/:])/(?:[A-Za-z._-][^/\s|]*/)+{_ROUTING_PATH_TAIL}"
    r")"
)

_ROUTING_THROTTLED_STATUSES = frozenset({
    "limited",
    "throttled",
    "exhausted",
    "blocked",
    "hit",
    "rate_limited",
    "rate-limited",
})
_ROUTING_EXPIRED_STATUSES = frozenset({"expired", "stale"})
_ROUTING_VALID_STATUSES = frozenset({"ready", "caution", "throttled", "no_signal"})

_ROUTING_STATUS_LABELS = {
    "en": {
        "ready": "ready",
        "caution": "caution",
        "throttled": "throttled",
        "no_signal": "no signal",
    },
    "zh": {
        "ready": "可用",
        "caution": "偏紧",
        "throttled": "全线限流",
        "no_signal": "无可用信号",
    },
}

_ROUTING_TIER_LABELS = {
    "en": {
        "recommended": "recommended",
        "caution": "caution",
        "avoid": "avoid",
    },
    "zh": {
        "recommended": "推荐",
        "caution": "谨慎",
        "avoid": "避免",
    },
}

_ROUTING_SOURCE_LABELS = {
    "en": {
        "official": "official",
        "estimate": "estimate",
        "limit_event": "limit event",
        "unsupported": "unsupported",
    },
    "zh": {
        "official": "官方",
        "estimate": "估算",
        "limit_event": "限流事件",
        "unsupported": "无信号",
    },
}


def _routing_number(value):
    """Return a finite non-negative float (normalizing -0.0), or None."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        num = float(value)
    except OverflowError:
        return None
    if not math.isfinite(num) or num < 0.0:
        return None
    return 0.0 if num == 0.0 else num


def _routing_round(value, ndigits=1):
    num = _routing_number(value)
    if num is None:
        return None
    rounded = round(num, ndigits)
    if not math.isfinite(rounded):
        return None
    return 0.0 if rounded == 0.0 else rounded


def _routing_clean_text(value):
    """Strip ANSI, C1, bidi/Cf, and control chars; collapse whitespace."""
    if value is None or isinstance(value, bool):
        return ""
    if isinstance(value, float) and not math.isfinite(value):
        return ""
    if not isinstance(value, str):
        try:
            text = str(value)
        except Exception:
            return ""
    else:
        text = value
    text = _FLEET_ANSI_RE.sub("", text)
    text = _FLEET_BIDI_CTRL_RE.sub("", text)
    if not text.isascii():
        import unicodedata
        text = "".join(ch for ch in text if unicodedata.category(ch) != "Cf")
    text = _FLEET_CTRL_RE.sub(" ", text)
    return _FLEET_WS_RE.sub(" ", text).strip()


def _routing_md_cell(value, *, fallback="-"):
    """Sanitize untrusted text for a single routing-advice Markdown cell."""
    if value is None or isinstance(value, bool):
        return fallback
    if isinstance(value, float) and not math.isfinite(value):
        return fallback
    if not isinstance(value, str):
        try:
            text = str(value)
        except Exception:
            return fallback
    else:
        text = value
    text = _FLEET_ANSI_RE.sub("", text)
    text = _FLEET_BIDI_CTRL_RE.sub("", text)
    if not text.isascii():
        import unicodedata
        text = "".join(ch for ch in text if unicodedata.category(ch) != "Cf")
    text = _FLEET_CTRL_RE.sub(" ", text)
    text = _ROUTING_PATH_RE.sub("", text)
    text = text.replace("`", "")
    text = _FLEET_WS_RE.sub(" ", text).strip()
    if not text:
        return fallback
    # Escape backslashes before pipes so `\|` cannot unescape the cell delimiter.
    return text.replace("\\", "\\\\").replace("|", "\\|")


def _routing_source_type(raw):
    if not isinstance(raw, str):
        return "unsupported"
    norm = _routing_clean_text(raw).lower()
    if norm == "official":
        return "official"
    if norm in ("estimate", "estimated"):
        return "estimate"
    if norm in ("event", "limit_event", "limit event", "limit-event", "rate_limit", "429"):
        return "limit_event"
    return "unsupported"


def _routing_status_norm(raw):
    if not isinstance(raw, str):
        return ""
    return _routing_clean_text(raw).lower()


def _routing_reset_seconds(obj, now_ts):
    if not isinstance(obj, dict):
        return None
    for sec_key in ("reset_seconds", "remaining_seconds", "resets_in_seconds"):
        secs = _routing_number(obj.get(sec_key))
        if secs is not None:
            return secs
    mins = _routing_number(obj.get("remaining_minutes"))
    if mins is not None:
        return _routing_number(mins * 60.0)
    if now_ts is not None:
        reset_ts = _to_epoch(obj.get("resets_at"))
        if reset_ts is not None:
            diff = reset_ts - now_ts
            if math.isfinite(diff) and diff >= 0.0:
                return 0.0 if diff == 0.0 else diff
    return None


def _routing_extract_exclude(exclude):
    excluded_keys = set()
    excluded_list = []
    if exclude is None or isinstance(exclude, (str, bytes)):
        return excluded_keys, excluded_list
    try:
        iterator = iter(exclude)
    except TypeError:
        return excluded_keys, excluded_list
    for item in iterator:
        if not isinstance(item, str):
            continue
        cleaned = _routing_clean_text(item)
        if not cleaned:
            continue
        key = cleaned.lower()
        if key not in excluded_keys:
            excluded_keys.add(key)
            excluded_list.append(cleaned)
    excluded_list.sort(key=lambda s: (s.lower(), s))
    return excluded_keys, excluded_list


def _routing_is_excluded(excluded_keys, *candidates):
    if not excluded_keys:
        return False
    for cand in candidates:
        if isinstance(cand, str):
            cleaned = _routing_clean_text(cand)
            if cleaned and cleaned.lower() in excluded_keys:
                return True
    return False


def _routing_from_entries(entries, now_ts):
    """Aggregate per-tool routing candidates from report ``entries``."""
    grouped = {}
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        raw_source = _fleet_str(entry.get("source"))
        if not raw_source:
            continue
        tool = _routing_clean_text(raw_source)
        if not tool:
            continue
        key = tool.lower()
        raw_label = _fleet_str(entry.get("label"))
        label_clean = _routing_clean_text(raw_label) if raw_label else ""
        rec = grouped.get(key)
        if rec is None:
            rec = {
                "tool": tool,
                "aliases": {tool, label_clean} - {""},
                "peak_used_pct": None,
                "peak_source_type": None,
                "reset_seconds": None,
                "throttled": False,
                "has_active_event": False,
                "has_official": False,
                "has_estimate": False,
            }
            grouped[key] = rec
        elif label_clean:
            rec["aliases"].add(label_clean)

        sig = _routing_source_type(entry.get("signal"))
        status_norm = _routing_status_norm(entry.get("status"))
        if status_norm in _ROUTING_EXPIRED_STATUSES or status_norm == "unavailable":
            continue
        if sig == "unsupported" and status_norm not in _ROUTING_THROTTLED_STATUSES:
            # No usable signal on this entry (e.g. signal == "none").
            if entry.get("used_percent") is None and entry.get("has_hit") is not True:
                continue

        explicit_secs = None
        for sec_key in ("reset_seconds", "remaining_seconds", "resets_in_seconds"):
            val = _routing_number(entry.get(sec_key))
            if val is not None:
                explicit_secs = val
                break
        if explicit_secs is None and now_ts is not None:
            reset_ts = _to_epoch(entry.get("resets_at"))
            if reset_ts is not None and reset_ts <= now_ts:
                continue

        used = _routing_number(entry.get("used_percent"))
        is_hit = (
            entry.get("throttled") is True
            or entry.get("has_hit") is True
            or status_norm in _ROUTING_THROTTLED_STATUSES
        )
        if sig == "official" and (used is not None or is_hit):
            rec["has_official"] = True
        elif sig == "estimate" and (used is not None or is_hit):
            rec["has_estimate"] = True
        elif sig == "limit_event":
            rec["has_active_event"] = True

        if is_hit:
            rec["throttled"] = True
        if used is not None:
            if rec["peak_used_pct"] is None or used > rec["peak_used_pct"]:
                rec["peak_used_pct"] = used
                rec["peak_source_type"] = sig
            elif used == rec["peak_used_pct"]:
                # On equal peak, avoid over-claiming official over estimate.
                if sig == "estimate" or rec["peak_source_type"] is None:
                    rec["peak_source_type"] = sig

        secs = _routing_reset_seconds(entry, now_ts)
        if secs is not None:
            if rec["reset_seconds"] is None or secs < rec["reset_seconds"]:
                rec["reset_seconds"] = secs

    items = []
    for rec in grouped.values():
        if rec["peak_used_pct"] is not None:
            source_type = rec["peak_source_type"] or "unsupported"
            if source_type == "official" and rec["has_estimate"]:
                source_type = "estimate"
        elif rec["has_active_event"]:
            source_type = "limit_event"
        elif rec["has_estimate"]:
            source_type = "estimate"
        elif rec["has_official"]:
            source_type = "official"
        else:
            source_type = "unsupported"
        items.append({
            "tool": rec["tool"],
            "aliases": rec["aliases"],
            "source_type": source_type,
            "peak_used_pct": rec["peak_used_pct"],
            "reset_seconds": rec["reset_seconds"],
            "throttled": rec["throttled"],
        })
    return items


def _routing_from_tools(tools, now_ts):
    items = []
    for raw in tools:
        if not isinstance(raw, dict):
            continue
        tool_raw = (
            _fleet_str(raw.get("tool"))
            or _fleet_str(raw.get("source"))
            or _fleet_str(raw.get("name"))
            or _fleet_str(raw.get("label"))
        )
        if not tool_raw:
            continue
        tool = _routing_clean_text(tool_raw)
        if not tool:
            continue
        aliases = {tool}
        for alias_key in ("tool", "source", "name", "label"):
            val = _fleet_str(raw.get(alias_key))
            if val:
                cleaned_alias = _routing_clean_text(val)
                if cleaned_alias:
                    aliases.add(cleaned_alias)

        status_norm = _routing_status_norm(
            _fleet_str(raw.get("status")) or _fleet_str(raw.get("status_level"))
        )
        raw_sig = (
            _fleet_str(raw.get("source_type"))
            or _fleet_str(raw.get("signal"))
            or _fleet_str(raw.get("kind"))
        )
        if status_norm in _ROUTING_EXPIRED_STATUSES or status_norm in ("unavailable", "unsupported"):
            items.append({
                "tool": tool,
                "aliases": aliases,
                "source_type": "unsupported",
                "peak_used_pct": None,
                "reset_seconds": None,
                "throttled": False,
            })
            continue

        source_type = _routing_source_type(raw_sig)
        peak = None
        for peak_key in ("peak_used_pct", "peak_used", "used_percent"):
            val = _routing_number(raw.get(peak_key))
            if val is not None:
                peak = val
                break

        secs = _routing_reset_seconds(raw, now_ts)
        if secs is None and isinstance(raw.get("next_reset"), dict):
            secs = _routing_reset_seconds(raw["next_reset"], now_ts)
        elif secs is None:
            secs = _routing_number(raw.get("next_reset"))

        throttled = (
            raw.get("throttled") is True
            or raw.get("has_hit") is True
            or status_norm in _ROUTING_THROTTLED_STATUSES
        )
        items.append({
            "tool": tool,
            "aliases": aliases,
            "source_type": source_type,
            "peak_used_pct": peak,
            "reset_seconds": secs,
            "throttled": throttled,
        })
    return items


def _routing_from_summary(summary, now_ts):
    merged = {}
    active_count = _fleet_count(summary.get("active_tools"))
    healthy_count = _fleet_count(summary.get("healthy_tools"))
    tight_count = _fleet_count(summary.get("tight_tools"))
    exhausted_count = _fleet_count(summary.get("exhausted_tools"))
    all_exhausted = (
        exhausted_count > 0
        and healthy_count == 0
        and tight_count == 0
        and (active_count == 0 or active_count == exhausted_count)
    )

    best = summary.get("best_available")
    if isinstance(best, dict):
        src = _fleet_str(best.get("source")) or _fleet_str(best.get("tool")) or _fleet_str(best.get("label"))
        tool = _routing_clean_text(src) if src else ""
        if tool:
            aliases = {tool}
            lbl = _fleet_str(best.get("label"))
            if lbl:
                lbl_clean = _routing_clean_text(lbl)
                if lbl_clean:
                    aliases.add(lbl_clean)
            raw_sig = _fleet_str(best.get("source_type")) or _fleet_str(best.get("signal"))
            status_norm = _routing_status_norm(
                _fleet_str(best.get("status_level")) or _fleet_str(best.get("status"))
            )
            peak = None
            for peak_key in ("peak_used_pct", "peak_used", "used_percent"):
                val = _routing_number(best.get(peak_key))
                if val is not None:
                    peak = val
                    break
            merged[tool.lower()] = {
                "tool": tool,
                "aliases": aliases,
                "source_type": _routing_source_type(raw_sig),
                "peak_used_pct": peak,
                "reset_seconds": _routing_reset_seconds(best, now_ts),
                "throttled": (
                    best.get("throttled") is True
                    or best.get("has_hit") is True
                    or status_norm in _ROUTING_THROTTLED_STATUSES
                ),
            }

    nxt = summary.get("next_reset")
    if isinstance(nxt, dict):
        src = _fleet_str(nxt.get("source")) or _fleet_str(nxt.get("tool")) or _fleet_str(nxt.get("label"))
        tool = _routing_clean_text(src) if src else ""
        if tool:
            key = tool.lower()
            secs = _routing_reset_seconds(nxt, now_ts)
            lbl = _fleet_str(nxt.get("label"))
            lbl_clean = _routing_clean_text(lbl) if lbl else ""
            raw_sig = _fleet_str(nxt.get("source_type")) or _fleet_str(nxt.get("signal"))
            status_norm = _routing_status_norm(
                _fleet_str(nxt.get("status_level")) or _fleet_str(nxt.get("status"))
            )
            nxt_throttled = (
                nxt.get("throttled") is True
                or nxt.get("has_hit") is True
                or status_norm in _ROUTING_THROTTLED_STATUSES
                or all_exhausted
            )
            existing = merged.get(key)
            if existing is not None:
                if lbl_clean:
                    existing["aliases"].add(lbl_clean)
                if secs is not None and (
                    existing["reset_seconds"] is None or secs < existing["reset_seconds"]
                ):
                    existing["reset_seconds"] = secs
                if nxt_throttled:
                    existing["throttled"] = True
            else:
                peak = None
                for peak_key in ("peak_used_pct", "peak_used", "used_percent"):
                    val = _routing_number(nxt.get(peak_key))
                    if val is not None:
                        peak = val
                        break
                aliases = {tool}
                if lbl_clean:
                    aliases.add(lbl_clean)
                merged[key] = {
                    "tool": tool,
                    "aliases": aliases,
                    "source_type": _routing_source_type(raw_sig),
                    "peak_used_pct": peak,
                    "reset_seconds": secs,
                    "throttled": nxt_throttled,
                }
    return list(merged.values())


def recommend_next_tool(report_or_fleet, *, prefer_official=True, exclude=None):
    """Recommend which AI coding tool to route the next task to.

    Accepts the dict returned by :func:`summarize_quota_fleet`, a full report
    from :func:`summarize_sources` / :func:`collect`, or an explicit
    ``{"tools": [...]}`` dict. Pure, offline, deterministic, and never mutates
    its inputs. Degrades safely to ``status="no_signal"`` on malformed input.
    """
    prefer = bool(prefer_official)
    excluded_keys, excluded_list = _routing_extract_exclude(exclude)

    empty = {
        "schema": ROUTING_ADVICE_SCHEMA,
        "status": "no_signal",
        "best_tool": None,
        "best_headroom_pct": None,
        "next_reset_tool": None,
        "next_reset_seconds": None,
        "prefer_official": prefer,
        "recommended": [],
        "caution": [],
        "avoid": [],
        "unknown": [],
        "excluded": excluded_list,
    }
    if not isinstance(report_or_fleet, dict):
        return empty

    now_ts = None
    for now_key in ("now", "generated_at"):
        if now_key in report_or_fleet:
            candidate = _to_epoch(report_or_fleet.get(now_key))
            if candidate is not None:
                now_ts = candidate
                break

    raw_tools = report_or_fleet.get("tools")
    raw_entries = report_or_fleet.get("entries")
    raw_sources = report_or_fleet.get("sources")
    if isinstance(raw_tools, (list, tuple)):
        candidates = _routing_from_tools(raw_tools, now_ts)
    elif isinstance(raw_entries, (list, tuple)):
        candidates = _routing_from_entries(raw_entries, now_ts)
    elif isinstance(raw_sources, (list, tuple)) and any(isinstance(s, dict) for s in raw_sources):
        candidates = _routing_from_tools(raw_sources, now_ts)
    else:
        summary = (
            report_or_fleet["fleet_summary"]
            if isinstance(report_or_fleet.get("fleet_summary"), dict)
            else report_or_fleet
        )
        candidates = _routing_from_summary(summary, now_ts)

    seen_tools = set()
    for item in candidates:
        seen_tools.add(item["tool"].lower())
        for alias in item.get("aliases") or ():
            seen_tools.add(alias.lower())

    for extra_key in ("unsupported", "unavailable", "no_signal"):
        extras = report_or_fleet.get(extra_key)
        if not isinstance(extras, (list, tuple)):
            continue
        for extra in extras:
            if isinstance(extra, str):
                tool = _routing_clean_text(extra)
                aliases = {tool} if tool else set()
            elif isinstance(extra, dict):
                src = (
                    _fleet_str(extra.get("tool"))
                    or _fleet_str(extra.get("source"))
                    or _fleet_str(extra.get("name"))
                    or _fleet_str(extra.get("label"))
                )
                tool = _routing_clean_text(src) if src else ""
                aliases = {tool} if tool else set()
            else:
                continue
            if not tool or tool.lower() in seen_tools:
                continue
            seen_tools.add(tool.lower())
            candidates.append({
                "tool": tool,
                "aliases": aliases,
                "source_type": "unsupported",
                "peak_used_pct": None,
                "reset_seconds": None,
                "throttled": False,
            })

    recommended = []
    caution = []
    avoid = []
    unknown = []

    for item in candidates:
        aliases = item.get("aliases") or {item["tool"]}
        if _routing_is_excluded(excluded_keys, item["tool"], *aliases):
            continue
        peak = _routing_number(item.get("peak_used_pct"))
        secs = _routing_number(item.get("reset_seconds"))
        source_type = _routing_source_type(item.get("source_type"))
        throttled = item.get("throttled") is True
        public = {
            "tool": item["tool"],
            "source_type": source_type,
            "peak_used_pct": peak,
            "reset_seconds": secs,
            "throttled": throttled,
        }
        if throttled or source_type == "limit_event" or (peak is not None and peak >= ROUTING_AVOID_AT_PCT):
            avoid.append(public)
        elif peak is not None and peak >= ROUTING_RECOMMENDED_BELOW_PCT:
            caution.append(public)
        elif peak is not None:
            recommended.append(public)
        else:
            unknown.append(public)

    def _usage_sort_key(row):
        peak = row["peak_used_pct"]
        is_official = row["source_type"] == "official"
        bonus = ROUTING_OFFICIAL_BONUS_PCT if (prefer and is_official) else 0.0
        score = peak - bonus
        return (
            score,
            0 if is_official else 1,
            peak,
            row["tool"].lower(),
            row["tool"],
        )

    def _avoid_sort_key(row):
        secs = row["reset_seconds"]
        peak = row["peak_used_pct"]
        return (
            0 if secs is not None else 1,
            secs if secs is not None else 0.0,
            0 if peak is not None else 1,
            peak if peak is not None else 0.0,
            row["tool"].lower(),
            row["tool"],
        )

    recommended.sort(key=_usage_sort_key)
    caution.sort(key=_usage_sort_key)
    avoid.sort(key=_avoid_sort_key)
    unknown.sort(key=lambda row: (row["tool"].lower(), row["tool"]))

    if recommended:
        status = "ready"
        best_tool = recommended[0]["tool"]
        best_headroom_pct = _routing_round(max(0.0, 100.0 - recommended[0]["peak_used_pct"]), 1)
        next_reset_tool = None
        next_reset_seconds = None
    elif caution:
        status = "caution"
        best_tool = caution[0]["tool"]
        best_headroom_pct = _routing_round(max(0.0, 100.0 - caution[0]["peak_used_pct"]), 1)
        next_reset_tool = None
        next_reset_seconds = None
    elif avoid:
        status = "throttled"
        best_tool = None
        best_headroom_pct = None
        if avoid[0]["reset_seconds"] is not None:
            next_reset_tool = avoid[0]["tool"]
            next_reset_seconds = avoid[0]["reset_seconds"]
        else:
            next_reset_tool = None
            next_reset_seconds = None
    else:
        status = "no_signal"
        best_tool = None
        best_headroom_pct = None
        next_reset_tool = None
        next_reset_seconds = None

    return {
        "schema": ROUTING_ADVICE_SCHEMA,
        "status": status,
        "best_tool": best_tool,
        "best_headroom_pct": best_headroom_pct,
        "next_reset_tool": next_reset_tool,
        "next_reset_seconds": next_reset_seconds,
        "prefer_official": prefer,
        "recommended": recommended,
        "caution": caution,
        "avoid": avoid,
        "unknown": unknown,
        "excluded": excluded_list,
    }


def _routing_fmt_pct(value, fallback="-"):
    num = _routing_number(value)
    if num is None:
        return fallback
    rounded = round(num, 1)
    if rounded == 0.0:
        rounded = 0.0
    return f"{_fmt_number(rounded)}%"


def _routing_fmt_reset(seconds, *, lang="en", is_zh=False):
    num = _routing_number(seconds)
    if num is None:
        return "-"
    rendered = format_reset_countdown(num, lang=lang)
    if not is_zh and rendered == "\u2014":
        return "-"
    return rendered


def render_routing_advice_markdown(advice, *, lang="en") -> str:
    """Render a compact bilingual Markdown card for quota routing advice.

    Accepts the dict returned by :func:`recommend_next_tool`, or directly
    accepts inputs supported by :func:`recommend_next_tool`. Sanitizes ANSI,
    8-bit C1, bidi/``Cf``/control characters, local paths, backticks, and
    Markdown table delimiters. English output is strictly cp1252-safe and uses
    plain ASCII ``-`` placeholders.
    """
    is_zh = _fleet_is_zh(lang)
    loc = "zh" if is_zh else "en"
    title = "### 额度派活建议" if is_zh else "### Quota Routing Advice"
    empty_note = (
        "暂无可用于排序的额度信号。"
        if is_zh
        else "No comparable quota signals available."
    )

    if isinstance(advice, dict) and advice.get("schema") == ROUTING_ADVICE_SCHEMA:
        data = advice
    elif isinstance(advice, dict):
        data = recommend_next_tool(advice)
    else:
        data = recommend_next_tool(None)

    raw_status = _routing_status_norm(_fleet_str(data.get("status")))
    status = raw_status if raw_status in _ROUTING_VALID_STATUSES else "no_signal"
    status_label = _ROUTING_STATUS_LABELS[loc][status]

    best_tool = _routing_md_cell(data.get("best_tool"), fallback="-")
    headroom_num = _routing_number(data.get("best_headroom_pct"))
    headroom_text = _routing_fmt_pct(headroom_num) if headroom_num is not None else None

    if status in ("ready", "caution") and best_tool != "-":
        if is_zh:
            rec_part = (
                f"{best_tool}（剩余 {headroom_text}）"
                if headroom_text is not None
                else best_tool
            )
            summary_line = f"**状态：** {status_label} | **推荐工具：** {rec_part}"
        else:
            rec_part = (
                f"{best_tool} ({headroom_text} headroom)"
                if headroom_text is not None
                else best_tool
            )
            summary_line = f"**Status:** {status_label} | **Recommended:** {rec_part}"
    elif status == "throttled":
        next_tool = _routing_md_cell(data.get("next_reset_tool"), fallback="-")
        next_secs = _routing_number(data.get("next_reset_seconds"))
        if next_tool != "-" and next_secs is not None:
            countdown = _routing_fmt_reset(next_secs, lang=lang, is_zh=is_zh)
            if is_zh:
                reset_text = (
                    f"{next_tool} {countdown}"
                    if countdown == "已到期"
                    else f"{next_tool} 约 {countdown}后"
                )
            else:
                reset_text = (
                    f"{next_tool} {countdown}"
                    if countdown == "now"
                    else f"{next_tool} in {countdown}"
                )
        else:
            reset_text = "-"
        if is_zh:
            summary_line = f"**状态：** {status_label} | **推荐工具：** - | **最快重置：** {reset_text}"
        else:
            summary_line = f"**Status:** {status_label} | **Recommended:** - | **Next reset:** {reset_text}"
    else:
        if is_zh:
            summary_line = f"**状态：** {status_label} | **推荐工具：** -"
        else:
            summary_line = f"**Status:** {status_label} | **Recommended:** -"

    lines = [title, "", summary_line]

    table_rows = []
    tier_labels = _ROUTING_TIER_LABELS[loc]
    source_labels = _ROUTING_SOURCE_LABELS[loc]
    for tier_key in ("recommended", "caution", "avoid"):
        bucket = data.get(tier_key)
        if not isinstance(bucket, (list, tuple)):
            continue
        for row in bucket:
            if not isinstance(row, dict):
                continue
            tool_cell = _routing_md_cell(row.get("tool"), fallback="-")
            src_key = _routing_source_type(row.get("source_type"))
            src_cell = source_labels[src_key]
            used_cell = _routing_fmt_pct(row.get("peak_used_pct"), fallback="-")
            reset_cell = _routing_fmt_reset(row.get("reset_seconds"), lang=lang, is_zh=is_zh)
            table_rows.append((tier_labels[tier_key], tool_cell, src_cell, used_cell, reset_cell))

    if table_rows:
        header = (
            "| 建议等级 | 工具 | 数据来源 | 峰值占用 | 下次重置 |"
            if is_zh
            else "| Tier | Tool | Source Type | Peak Used | Next Reset |"
        )
        separator = "| --- | --- | --- | --- | --- |"
        lines.extend(["", header, separator])
        for tier_cell, tool_cell, src_cell, used_cell, reset_cell in table_rows:
            lines.append(f"| {tier_cell} | {tool_cell} | {src_cell} | {used_cell} | {reset_cell} |")
    else:
        lines.extend(["", empty_note])

    raw_unknown = data.get("unknown")
    if isinstance(raw_unknown, (list, tuple)):
        seen_unknown = set()
        unknown_labels = []
        for item in raw_unknown:
            if isinstance(item, dict):
                raw_name = item.get("tool")
            elif isinstance(item, str):
                raw_name = item
            else:
                continue
            label = _routing_md_cell(raw_name, fallback="")
            if not label:
                continue
            dedupe = label.lower()
            if dedupe in seen_unknown:
                continue
            seen_unknown.add(dedupe)
            unknown_labels.append(label)
        if unknown_labels:
            if is_zh:
                lines.extend(["", f"> 无可用额度信号：{'、'.join(unknown_labels)}"])
            else:
                lines.extend(["", f"> No usable quota signal: {', '.join(unknown_labels)}"])

    return "\n".join(lines)


def _entry(source, *, group=None, window=None, window_minutes=None,
           used_percent=None, resets_at=None, signal="none",
           status="unavailable", observed_at=None, reason=None, pace=None,
           runway=None):
    row = {
        "source": source,
        "group": group,
        "window": window,
        "window_minutes": window_minutes,
        "used_percent": used_percent,
        "resets_at": resets_at,
        "signal": signal,
        "status": status,
        "observed_at": observed_at,
        "reason": reason,
    }
    if pace is not None:
        row["pace"] = pace
    if runway is not None:
        row["runway"] = runway
    return row


def build_entries(report, now):
    """Build unified quota rows across all selected sources."""
    now_ts = now.timestamp()
    entries = []
    selected = set(report.get("sources") or ())

    for source in _SOURCE_ORDER:
        if source not in selected:
            continue

        if source == "claude":
            claude = report.get("claude") or {}
            if claude.get("kind") == "official" and claude.get("windows"):
                for win in claude["windows"]:
                    win_status = win.get("status") or "current"
                    pace = win.get("pace")
                    if pace is None and win_status != "expired":
                        pace = _window_pace(
                            win.get("used_percent"), win.get("resets_at"),
                            win.get("window_minutes"), win_status, now_ts)
                    runway = win.get("runway")
                    if runway is None and win_status != "expired":
                        runway = _window_runway(
                            win.get("used_percent"), win.get("resets_at"),
                            win.get("window_minutes"), win_status, now_ts)
                    entries.append(_entry(
                        "claude",
                        window=win.get("window"),
                        window_minutes=win.get("window_minutes"),
                        used_percent=win.get("used_percent"),
                        resets_at=win.get("resets_at"),
                        signal="official",
                        status=win_status,
                        observed_at=win.get("observed_at"),
                        reason=win.get("expired_reason"),
                        pace=pace,
                        runway=runway,
                    ))
            elif claude.get("current"):
                cur = claude["current"]
                cur_status = "hit" if cur.get("has_hit") else "current"
                pace = cur.get("pace")
                if pace is None and not cur.get("has_hit"):
                    pace = _window_pace(
                        cur.get("estimated_percent"), cur.get("end"),
                        SHORT_WINDOW_MINUTES, cur_status, now_ts)
                runway = cur.get("runway")
                if runway is None and not cur.get("has_hit"):
                    runway = _window_runway(
                        cur.get("estimated_percent"), cur.get("end"),
                        SHORT_WINDOW_MINUTES, cur_status, now_ts)
                entries.append(_entry(
                    "claude",
                    window="5h",
                    window_minutes=SHORT_WINDOW_MINUTES,
                    used_percent=cur.get("estimated_percent"),
                    resets_at=cur.get("end"),
                    signal="estimate",
                    status=cur_status,
                    observed_at=report.get("generated_at"),
                    reason=(claude.get("samples") or {}).get("basis"),
                    pace=pace,
                    runway=runway,
                ))
            elif claude.get("events"):
                latest = claude["events"][0]
                reset_ep = _epoch(latest.get("resets_at"))
                active = reset_ep is not None and reset_ep > now_ts
                entries.append(_entry(
                    "claude",
                    window="5h" if latest.get("type") == "five_hour" else (
                        "week" if latest.get("type") == "seven_day" else None
                    ),
                    window_minutes=(SHORT_WINDOW_MINUTES if latest.get("type") == "five_hour" else (
                        WEEK_WINDOW_MINUTES if latest.get("type") == "seven_day" else None
                    )),
                    used_percent=None,
                    resets_at=latest.get("resets_at"),
                    signal="event",
                    status="hit" if active else "expired",
                    observed_at=latest.get("at"),
                    reason="limit_events_only",
                ))
            else:
                entries.append(_entry(
                    "claude",
                    signal="none",
                    status="unavailable",
                    reason="no_claude_quota_data",
                ))

        elif source == "codex":
            codex = report.get("codex") or {}
            plans = codex.get("plans") or []
            added = False
            for plan in plans:
                plan_type = plan.get("plan_type")
                for limit in plan.get("limits") or ():
                    limit_label = limit.get("limit_name") or limit.get("limit_id")
                    if limit_label in (None, "codex"):
                        group = plan_type
                    elif plan_type:
                        group = f"{plan_type} · {limit_label}"
                    else:
                        group = limit_label
                    for win in limit.get("windows") or ():
                        added = True
                        win_status = win.get("status") or "current"
                        pace = win.get("pace")
                        if pace is None and win_status != "expired":
                            pace = _window_pace(
                                win.get("used_percent"), win.get("resets_at"),
                                win.get("window_minutes"), win_status, now_ts)
                        runway = win.get("runway")
                        if runway is None and win_status != "expired":
                            runway = _window_runway(
                                win.get("used_percent"), win.get("resets_at"),
                                win.get("window_minutes"), win_status, now_ts)
                        entries.append(_entry(
                            "codex",
                            group=group,
                            window=win.get("window"),
                            window_minutes=win.get("window_minutes"),
                            used_percent=win.get("used_percent"),
                            resets_at=win.get("resets_at"),
                            signal="official",
                            status=win_status,
                            observed_at=win.get("observed_at"),
                            pace=pace,
                            runway=runway,
                        ))
            if not added:
                entries.append(_entry(
                    "codex",
                    signal="none",
                    status="unavailable",
                    reason="no_snapshots",
                ))

        elif source == "antigravity":
            agy = report.get("antigravity") or {}
            windows = agy.get("windows") or []
            if agy.get("kind") == "official" and windows:
                for win in windows:
                    win_status = win.get("status") or "current"
                    pace = win.get("pace")
                    if pace is None and win_status != "expired":
                        pace = _window_pace(
                            win.get("used_percent"), win.get("resets_at"),
                            win.get("window_minutes"), win_status, now_ts)
                    runway = win.get("runway")
                    if runway is None and win_status != "expired":
                        runway = _window_runway(
                            win.get("used_percent"), win.get("resets_at"),
                            win.get("window_minutes"), win_status, now_ts)
                    entries.append(_entry(
                        "antigravity",
                        group=win.get("group"),
                        window=win.get("window"),
                        window_minutes=win.get("window_minutes"),
                        used_percent=win.get("used_percent"),
                        resets_at=win.get("resets_at"),
                        signal="official",
                        status=win_status,
                        observed_at=win.get("observed_at") or agy.get("observed_at"),
                        pace=pace,
                        runway=runway,
                    ))
            else:
                entries.append(_entry(
                    "antigravity",
                    signal="none",
                    status="unavailable",
                    reason=agy.get("reason") or "no_local_quota_signal",
                ))

        elif source == "gemini":
            gem = report.get("gemini") or {}
            entries.append(_entry(
                "gemini",
                signal="none",
                status="unavailable",
                reason=gem.get("reason") or "no_local_quota_signal",
            ))

        elif source == "cline":
            cline = report.get("cline") or {}
            entries.append(_entry(
                "cline",
                signal="none",
                status="unavailable",
                reason=cline.get("reason") or "no_local_quota_signal",
            ))

        elif source == "opencode":
            oc = report.get("opencode") or {}
            oc_events = oc.get("events") or []
            if oc.get("kind") == "event" and oc_events:
                latest = oc_events[0]
                reset_ep = _epoch(latest.get("resets_at"))
                active = reset_ep is not None and reset_ep > now_ts
                entries.append(_entry(
                    "opencode",
                    group=latest.get("provider"),
                    window=None,
                    window_minutes=None,
                    used_percent=None,
                    resets_at=latest.get("resets_at"),
                    signal="event",
                    status="hit" if active else "expired",
                    observed_at=latest.get("at"),
                    reason="limit_events_only",
                ))
            else:
                entries.append(_entry(
                    "opencode",
                    signal="none",
                    status="unavailable",
                    reason=oc.get("reason") or "provider_dependent_no_local_quota",
                ))

    return entries


# ---------- collection ----------

def summarize_sources(sources, scan, records, now):
    """Summarise one rate-limit scan; used by the CLI and the dashboard.

    ``records`` are the already-collected reader records; only direct
    Anthropic usage feeds the Claude fallback estimate.
    """
    selected = list(sources)
    direct = direct_claude_records(records)

    claude_official = scan.get("claude_official") if "claude" in selected else None
    claude_block = {
        "selected": "claude" in selected,
        "files": scan.get("claude_files", 0),
        **(summarize_claude(scan.get("claude_events") or [], direct, now,
                            official_cache=claude_official)
           if "claude" in selected else
           {"kind": "estimate", "signal": "estimate", "observed_at": None,
            "windows": [],
            "samples": {"count": 0, "median": None, "min": None, "max": None,
                        "safe_floor": None, "safe_windows": 0, "basis": "none"},
            "current": None, "events": []}),
    }

    codex_snapshots = scan.get("codex_snapshots") or []
    codex_block = {
        "selected": "codex" in selected,
        "kind": "official",
        "snapshot_count": len(codex_snapshots),
        "files": scan.get("codex_files", 0),
        "plans": (summarize_codex(codex_snapshots, now)
                  if "codex" in selected else []),
    }

    opencode_block = {
        "selected": "opencode" in selected,
        **(summarize_opencode(scan.get("opencode_events") or [], now)
           if "opencode" in selected else
           {"kind": "none", "available": False,
            "reason": "provider_dependent_no_local_quota", "events": []}),
    }

    agy_scan = scan.get("antigravity") if isinstance(scan.get("antigravity"), dict) else None
    if "antigravity" in selected and agy_scan is not None:
        agy_payload = dict(agy_scan)
        if agy_payload.get("kind") == "official" and isinstance(agy_payload.get("windows"), list):
            now_ts = now.timestamp()
            enriched_windows = []
            for win in agy_payload["windows"]:
                if not isinstance(win, dict):
                    continue
                row = dict(win)
                row["pace"] = _window_pace(
                    row.get("used_percent"),
                    row.get("resets_at"),
                    row.get("window_minutes"),
                    row.get("status"),
                    now_ts,
                )
                row["runway"] = _window_runway(
                    row.get("used_percent"),
                    row.get("resets_at"),
                    row.get("window_minutes"),
                    row.get("status"),
                    now_ts,
                )
                enriched_windows.append(row)
            agy_payload["windows"] = enriched_windows
    else:
        agy_payload = {
            "kind": "none",
            "available": False,
            "reason": "no_local_quota_signal",
            "windows": [],
            "observed_at": None,
            "cached": False,
        }
    antigravity_block = {
        "selected": "antigravity" in selected,
        **agy_payload,
    }

    gemini_block = {
        "selected": "gemini" in selected,
        **summarize_gemini(),
    }

    cline_block = {
        "selected": "cline" in selected,
        **summarize_cline(),
    }

    report = {
        "generated_at": now.isoformat(),
        "timezone": config.timezone_name(),
        "sources": selected,
        "unsupported": sorted(set(selected) - set(DEFAULT_SOURCES)),
        "codex": codex_block,
        "claude": claude_block,
        "antigravity": antigravity_block,
        "gemini": gemini_block,
        "opencode": opencode_block,
        "cline": cline_block,
        "parsed_files": scan.get("parsed_files", 0),
    }
    report["entries"] = build_entries(report, now)
    recommendation = recommend_best_tool(report)
    if recommendation is not None:
        report["recommendation"] = recommendation
    report["fleet_summary"] = summarize_quota_fleet(report["entries"], now=now)
    return report


def collect(sources=None, use_cache=True, now=None):
    selected = list(sources) if sources is not None else list(DEFAULT_SOURCES)
    now = now or datetime.now(config.TZ)
    scan = scan_rate_limits(selected, use_cache=use_cache, now=now)
    claude_records = ((globals().get("readers") or __getattr__("readers")).read_all(sources=["claude"], use_cache=use_cache)
                      if "claude" in selected else [])
    return summarize_sources(selected, scan, claude_records, now)


# A Codex limit that has not appeared in any snapshot for this long is stale
# noise for a one-glance HUD (the terminal keeps showing it in full).
DASHBOARD_FRESH_SECONDS = 7 * 86400


def dashboard_snapshot(sources, scan, records, now):
    """Compact quota block for the dashboard HUD, or None when empty.

    Reuses summarize_codex/summarize_claude/build_entries so statuses and
    numbers match ``tokens quota``. Only display fields are copied; no paths,
    session IDs, or message bodies enter the payload.
    """
    selected = set(sources)
    now_ts = now.timestamp()
    codex = []
    if "codex" in selected:
        for plan in summarize_codex(scan.get("codex_snapshots") or [], now):
            for limit in plan["limits"]:
                name = limit.get("limit_name") or limit.get("limit_id") or ""
                for window in limit["windows"]:
                    observed = _epoch(window.get("observed_at"))
                    if observed is not None and now_ts - observed > DASHBOARD_FRESH_SECONDS:
                        continue
                    codex.append({
                        "plan": plan.get("plan_type"),
                        "limit": name,
                        "window": window["window"],
                        "window_minutes": window["window_minutes"],
                        "used_percent": window["used_percent"],
                        "resets_at": window["resets_at"],
                        "observed_at": window["observed_at"],
                        "status": window["status"],
                        "velocity_per_hour": window["velocity_per_hour"],
                        "projection": dict(window["projection"]),
                    })
    codex.sort(key=lambda row: (row["window_minutes"], row["limit"], row["plan"] or ""))

    claude = None
    claude_summary = None
    if "claude" in selected:
        claude_summary = summarize_claude(
            scan.get("claude_events") or [],
            direct_claude_records(records),
            now,
            official_cache=scan.get("claude_official"),
        )
        if claude_summary["kind"] == "official" and claude_summary.get("windows"):
            primary = next(
                (w for w in claude_summary["windows"] if w.get("window_key") == "five_hour"),
                claude_summary["windows"][0],
            )
            reset_ep = _epoch(primary.get("resets_at"))
            win_mins = primary.get("window_minutes") or SHORT_WINDOW_MINUTES
            start_iso = _iso(reset_ep - win_mins * 60) if reset_ep is not None else None
            expired = primary.get("status") == "expired"
            used = primary.get("used_percent")
            has_hit = bool(used is not None and used >= 100)
            if expired:
                proj = {"status": "expired", "projected_at": None}
            elif has_hit:
                proj = {"status": "hit", "projected_at": now.isoformat()}
            else:
                proj = {"status": "insufficient", "projected_at": None}
            claude = {
                "safe_windows": 0,
                "basis": "official",
                "used_percent": used,
                "capacity_tokens": None,
                "window_start": start_iso,
                "window_end": primary.get("resets_at"),
                "window_minutes": win_mins,
                "observed_at": primary.get("observed_at"),
                "status": primary.get("status"),
                "velocity_per_hour": None,
                "has_hit": has_hit,
                "window_too_new": False,
                "projection": proj,
            }
        else:
            current = claude_summary.get("current")
            if current:
                claude = {
                    "safe_windows": claude_summary["samples"].get("safe_windows", 0),
                    "basis": claude_summary["samples"].get("basis"),
                    "used_percent": current.get("estimated_percent"),
                    "capacity_tokens": current.get("capacity_tokens"),
                    "window_start": current.get("start"),
                    "window_end": current.get("end"),
                    "velocity_per_hour": current.get("velocity_per_hour"),
                    "has_hit": current.get("has_hit"),
                    "window_too_new": current.get("window_too_new"),
                    "projection": dict(current["projection"]),
                }

    full_report = summarize_sources(
        [s for s in _SOURCE_ORDER if s in selected],
        scan,
        records,
        now,
    )
    entries = []
    for item in full_report.get("entries") or ():
        if item["source"] == "codex" and item["signal"] == "official":
            obs = _epoch(item.get("observed_at"))
            if obs is not None and now_ts - obs > DASHBOARD_FRESH_SECONDS:
                continue
        entries.append({key: item.get(key) for key in _DASHBOARD_ENTRY_KEYS})

    has_signal = bool(codex) or claude is not None or any(
        entry.get("signal") != "none" for entry in entries
    )
    if not has_signal:
        return None
    return {
        "generated_at": now.isoformat(),
        "timezone": config.timezone_name(),
        "codex": codex,
        "claude": claude,
        "entries": entries,
    }


# ---------- text output ----------

_TEXT = {
    "en": {
        "title": "tokens quota",
        "timezone": "Timezone",
        "generated": "Generated",
        "col_source": "Source",
        "col_window": "Window",
        "col_used": "Used %",
        "col_reset": "Resets",
        "col_signal": "Signal",
        "col_sampled": "Sampled",
        "signal_official": "official",
        "signal_estimate": "estimate",
        "signal_event": "limit event",
        "signal_none": "no signal",
        "status_expired_short": "expired",
        "codex": "Codex · {plan} (official)",
        "unknown_plan": "unknown",
        "window_5h": "5h window",
        "window_daily": "daily window",
        "window_week": "week window",
        "window_other": "{window} window",
        "reset": "reset {time}",
        "sampled": "sampled {time}",
        "expired": "window reset; waiting for a new snapshot",
        "expired_official": "expired (reset {time}, sampled {sampled})",
        "expired_official_no_reset": "expired (stale snapshot, sampled {sampled})",
        "no_snapshots": "no official rate-limit snapshots",
        "no_velocity": "velocity: insufficient data",
        "flat": "velocity not increasing",
        "safe": "→ about {time} (after reset; safe this window)",
        "hit": "→ about {time} ⚠",
        "past_floor": "ℹ at this pace, passes the highest no-limit usage around {time} (not a predicted limit hit)",
        "insufficient_new": "insufficient data (window just started)",
        "reached": "already at 100%",
        "pace_eta": "pace {ratio}x \u00b7 est. full in {eta}",
        "pace_headroom": "on pace \u00b7 ~{headroom}% headroom",
        "pace_ratio_only": "pace {ratio}x",
        "runway_hour": "safe {rate}%/h left",
        "runway_day": "safe {rate}%/d left",
        "claude_official": "Claude Code (official, via statusLine cache)",
        "claude": "Claude (estimate, based on {count} rate-limit windows)",
        "claude_floor": "Claude (estimate, capacity floor from {safe} safe windows)",
        "claude_none": "Claude (estimate): no rate-limit samples yet; cannot estimate",
        "claude_official_hint": "tip: configure `tokens line --stdin-session` in ~/.claude/settings.json statusLine for official percentages",
        "current": "current 5h window {start} → {end}  direct tokens {used} / estimated capacity {capacity} ({low}–{high}) ≈ {percent}%",
        "current_floor": "current 5h window {start} → {end}  direct tokens {used} / capacity at least {capacity} (highest recorded safe window) ≈ {percent}% (hit samples are stale)",
        "current_no_capacity": "current 5h window {start} → {end}  direct tokens {used}",
        "no_current": "no direct Anthropic records in the last 5 hours",
        "velocity": "velocity {rate}%/h",
        "claude_velocity": "last-1-hour velocity {rate}/h",
        "beyond_estimate": "past the estimate without a limit hit (estimate is low)",
        "recent": "recent rate limits:",
        "recent_item": "  {at} {type} (reset {reset})",
        "recent_item_no_reset": "  {at} {type} (reset unknown)",
        "antigravity_official": "Antigravity (official, via `agy usage`)",
        "antigravity_official_cached": "Antigravity (official, cached `agy usage`)",
        "antigravity_none_cli_missing": "Antigravity: no local quota signal (Antigravity Desktop writes no local quota file; `agy` CLI not found on PATH)",
        "antigravity_none_cli_disabled": "Antigravity: no local quota signal (external CLI disabled via TOKENS_QUOTA_DISABLE_CLI)",
        "antigravity_none_cli_timeout": "Antigravity: no local quota signal (`agy usage` timed out)",
        "antigravity_none_cli_unavailable": "Antigravity: no local quota signal (`agy usage` returned no quota data)",
        "antigravity_none_generic": "Antigravity: no local quota signal (Antigravity Desktop writes no local quota file)",
        "gemini_none": "Gemini CLI: no local quota signal (Gemini CLI queries daily quota in memory only; nothing is written to disk)",
        "cline_none": "Cline: no local quota signal (Cline, Roo Code, and Kilo Code store no subscription quota snapshots locally)",
        "opencode_events": "OpenCode (limit events only; quota depends on upstream provider)",
        "opencode_none": "OpenCode: no local quota signal (quota depends on upstream provider; no local percentage or recent 429 events)",
        "unsupported": "{source}: no local quota signal",
        "rec_switch_eta": "Recommended now: {rec_label} ({rec_used}% used) - pause {avoid_label} ({avoid_used}% used, est. full in {eta})",
        "rec_switch": "Recommended now: {rec_label} ({rec_used}% used) - pause {avoid_label} ({avoid_used}% used)",
        "rec_healthy": "Recommended now: {rec_label} ({rec_used}% used, most headroom)",
        "rec_all_exhausted": "All tracked subscriptions are at 100% - wait for next reset",
        "fleet_healthy": "{count} healthy",
        "fleet_tight": "{count} tight",
        "fleet_exhausted": "{count} exhausted",
        "fleet_list_sep": ", ",
        "fleet_summary": "Fleet: {counts}",
        "fleet_summary_reset": "Fleet: {counts} - Next reset: {label} ({window}) in {eta}",
        "fleet_summary_reset_no_window": "Fleet: {counts} - Next reset: {label} in {eta}",
    },
    "zh": {
        "title": "tokens quota",
        "timezone": "时区",
        "generated": "生成于",
        "col_source": "来源",
        "col_window": "窗口",
        "col_used": "已用 %",
        "col_reset": "重置时间",
        "col_signal": "数据来源",
        "col_sampled": "采样时间",
        "signal_official": "官方",
        "signal_estimate": "估算",
        "signal_event": "撞限事件",
        "signal_none": "无信号",
        "status_expired_short": "已过期",
        "codex": "Codex · {plan}（官方）",
        "unknown_plan": "未知",
        "window_5h": "5h 窗口",
        "window_daily": "每日窗口",
        "window_week": "周窗口",
        "window_other": "{window} 窗口",
        "reset": "重置 {time}",
        "sampled": "采样 {time}",
        "expired": "窗口已重置，等待新快照",
        "expired_official": "已过期（重置 {time}，采样 {sampled}）",
        "expired_official_no_reset": "已过期（快照过旧，采样 {sampled}）",
        "no_snapshots": "没有官方额度快照",
        "no_velocity": "速度：数据不足",
        "flat": "速度未增长",
        "safe": "→ 约 {time} 撞线（晚于重置，本窗口安全）",
        "hit": "→ 约 {time} 撞线 ⚠",
        "past_floor": "ℹ 按当前速度约 {time} 超过历史最高未撞线用量（不代表会撞线）",
        "insufficient_new": "数据不足（窗口刚开始）",
        "reached": "已达 100%",
        "pace_eta": "节奏 {ratio}x \u00b7 预计 {eta}后触顶",
        "pace_headroom": "节奏平稳 \u00b7 预计余量 {headroom}%",
        "pace_ratio_only": "节奏 {ratio}x",
        "runway_hour": "安全速率 {rate}%/时",
        "runway_day": "安全速率 {rate}%/天",
        "claude_official": "Claude Code（官方，来自 statusLine 缓存）",
        "claude": "Claude（估算，依据 {count} 个撞线窗口）",
        "claude_floor": "Claude（估算，容量下限来自 {safe} 个安全窗口）",
        "claude_none": "Claude（估算）：尚无撞线样本，无法估算",
        "claude_official_hint": "提示：在 ~/.claude/settings.json 的 statusLine 中配置 `tokens line --stdin-session` 即可获取官方百分比",
        "current": "当前 5h 窗口 起 {start} → 止 {end}   直连 token {used} / 估算容量 {capacity}（{low}–{high}）≈ {percent}%",
        "current_floor": "当前 5h 窗口 起 {start} → 止 {end}   直连 token {used} / 容量至少 {capacity}（历史最高未撞线用量）≈ {percent}%（撞线样本已过时）",
        "current_no_capacity": "当前 5h 窗口 起 {start} → 止 {end}   直连 token {used}",
        "no_current": "最近 5 小时没有直连 Anthropic 记录",
        "velocity": "速度 {rate}%/h",
        "claude_velocity": "按最近 1 小时速度 {rate}/h",
        "beyond_estimate": "已超过历史估算，仍未撞线（估算偏低）",
        "recent": "最近撞线：",
        "recent_item": "  {at} {type}（重置 {reset}）",
        "recent_item_no_reset": "  {at} {type}（重置时间未知）",
        "antigravity_official": "Antigravity（官方，来自 `agy usage`）",
        "antigravity_official_cached": "Antigravity（官方，来自缓存的 `agy usage`）",
        "antigravity_none_cli_missing": "Antigravity：该工具没有本地额度信号（Antigravity 桌面版不落盘额度文件，且 PATH 中未找到 `agy` CLI）",
        "antigravity_none_cli_disabled": "Antigravity：该工具没有本地额度信号（已通过 TOKENS_QUOTA_DISABLE_CLI 关闭外部 CLI 查询）",
        "antigravity_none_cli_timeout": "Antigravity：该工具没有本地额度信号（`agy usage` 查询超时）",
        "antigravity_none_cli_unavailable": "Antigravity：该工具没有本地额度信号（`agy usage` 未返回额度数据）",
        "antigravity_none_generic": "Antigravity：该工具没有本地额度信号（Antigravity 桌面版不落盘额度文件）",
        "gemini_none": "Gemini CLI：该工具没有本地额度信号（Gemini CLI 仅在交互会话内存查询每日额度，不写入本地文件）",
        "cline_none": "Cline：该工具没有本地额度信号（Cline / Roo Code / Kilo Code 不在本地保存订阅额度快照）",
        "opencode_events": "OpenCode（仅撞限事件，无官方百分比；额度取决于所用服务商）",
        "opencode_none": "OpenCode：该工具没有本地额度信号（额度取决于所用服务商，本地无额度百分比或近期 429 撞限记录）",
        "unsupported": "{source}：该工具没有本地额度信号",
        "rec_switch_eta": "当前优先推荐：{rec_label}（已用 {rec_used}%）— 建议暂避 {avoid_label}（已用 {avoid_used}%，预计 {eta}后触顶）",
        "rec_switch": "当前优先推荐：{rec_label}（已用 {rec_used}%）— 建议暂避 {avoid_label}（已用 {avoid_used}%）",
        "rec_healthy": "当前优先推荐：{rec_label}（已用 {rec_used}%，余量最充裕）",
        "rec_all_exhausted": "所有已监测订阅均已触顶（100%）— 请等待下一窗口重置",
        "fleet_healthy": "{count} 个健康",
        "fleet_tight": "{count} 个偏紧",
        "fleet_exhausted": "{count} 个已满",
        "fleet_list_sep": "，",
        "fleet_summary": "总览：{counts}",
        "fleet_summary_reset": "总览：{counts} — 最近重置：{label}（{window}），约 {eta}后",
        "fleet_summary_reset_no_window": "总览：{counts} — 最近重置：{label}，约 {eta}后",
    },
}


def _human(n):
    if n is None:
        return "—"
    if n >= 100_000_000:
        return f"{n / 100_000_000:.2f} 亿"
    if n >= 10_000:
        return f"{n / 10_000:.1f} 万"
    return str(n)


def _human_en(n):
    if n is None:
        return "—"
    if n >= 1_000_000_000:
        return f"{n / 1_000_000_000:.2f}B"
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    if n >= 1_000:
        return f"{n / 1_000:.1f}K"
    return str(n)


def _fmt_number(value):
    return f"{value:.1f}".rstrip("0").rstrip(".")


def _fmt_ratio(value):
    return f"{value:.2f}".rstrip("0").rstrip(".")


def _format_eta(minutes, lang):
    total = int(minutes)
    if total < 60:
        return f"{total} 分钟" if lang == "zh" else f"{total}m"
    if total < 1440:
        hours, mins = divmod(total, 60)
        if lang == "zh":
            return f"{hours} 小时 {mins} 分钟" if mins else f"{hours} 小时"
        return f"{hours}h {mins}m" if mins else f"{hours}h"
    days, rem_minutes = divmod(total, 1440)
    hours = rem_minutes // 60
    if lang == "zh":
        return f"{days} 天 {hours} 小时" if hours else f"{days} 天"
    return f"{days}d {hours}h" if hours else f"{days}d"


def _pace_hint(pace, text, lang):
    if not isinstance(pace, dict):
        return ""
    if pace.get("status_level") == "exhausted":
        return ""
    ratio = pace.get("pace_ratio")
    projected = pace.get("projected_utilization_pct")
    eta = pace.get("eta_to_limit_minutes")
    if eta is not None and ratio is not None:
        return text["pace_eta"].format(ratio=_fmt_ratio(ratio), eta=_format_eta(eta, lang))
    if projected is not None and projected < 100.0:
        headroom = max(0, int(round(100.0 - projected)))
        return text["pace_headroom"].format(headroom=headroom)
    if ratio is not None:
        return text["pace_ratio_only"].format(ratio=_fmt_ratio(ratio))
    return ""


def _runway_hint(runway, text):
    if not isinstance(runway, dict):
        return ""
    remaining_pct = _number(runway.get("remaining_pct"))
    if remaining_pct is None or remaining_pct <= 0.0:
        return ""
    rate_day = _number(runway.get("safe_pct_per_day"))
    if rate_day is not None:
        return text["runway_day"].format(rate=_fmt_number(rate_day))
    rate_hour = _number(runway.get("safe_pct_per_hour"))
    if rate_hour is not None:
        return text["runway_hour"].format(rate=_fmt_number(rate_hour))
    return ""


def _signed_number(value):
    return f"{value:+.1f}".rstrip("0").rstrip(".")


def _fmt_time(epoch, now, text):
    if epoch is None:
        return "—"
    value = _local(epoch)
    if value.date() == now.date():
        return value.strftime("%H:%M")
    return value.strftime("%m-%d %H:%M")


def _window_text(minutes, text, window_name=None):
    if minutes == SHORT_WINDOW_MINUTES or window_name == "5h":
        return text["window_5h"]
    if minutes == DAILY_WINDOW_MINUTES or window_name == "daily":
        return text["window_daily"]
    if minutes == WEEK_WINDOW_MINUTES or window_name == "week":
        return text["window_week"]
    if minutes is not None:
        return text["window_other"].format(window=window_label(minutes))
    if window_name:
        return text["window_other"].format(window=window_name)
    return "—"


def _signal_text(signal, text):
    return text.get(f"signal_{signal}", text["signal_none"])


def _print_summary_table(entries, text, now):
    if not entries:
        return
    print()
    header = (
        f"  {text['col_source']} | {text['col_window']} | {text['col_used']} | "
        f"{text['col_reset']} | {text['col_signal']} | {text['col_sampled']}"
    )
    print(header)
    for item in entries:
        src_label = _SOURCE_LABELS.get(item.get("source"), str(item.get("source") or ""))
        group = item.get("group")
        if group:
            src_label = f"{src_label} ({group})"
        win_label = _window_text(item.get("window_minutes"), text, item.get("window"))
        used = item.get("used_percent")
        if item.get("status") == "expired" and item.get("signal") == "official":
            used_text = text["status_expired_short"]
        elif used is not None:
            used_text = f"{_fmt_number(used)}%"
        else:
            used_text = "—"
        reset_text = _fmt_time(_epoch(item.get("resets_at")), now, text)
        sig_text = _signal_text(item.get("signal"), text)
        sampled_text = _fmt_time(_epoch(item.get("observed_at")), now, text)
        print(f"  {src_label} | {win_label} | {used_text} | {reset_text} | {sig_text} | {sampled_text}")


def _print_codex(report, text, lang, now):
    print()
    plans = report["codex"]["plans"]
    if not plans:
        print(f"Codex: {text['no_snapshots']}")
        return
    for plan in plans:
        label = plan.get("plan_type") or text["unknown_plan"]
        print(text["codex"].format(plan=label))
        for limit in plan["limits"]:
            prefix = limit.get("limit_name") or limit.get("limit_id")
            if prefix in (None, "codex"):
                prefix = ""
            else:
                prefix += " "
            for window in limit["windows"]:
                label_window = _window_text(window["window_minutes"], text)
                sampled = _fmt_time(_epoch(window.get("observed_at")), now, text)
                if window["status"] == "expired":
                    print(f"  {prefix}{label_window}  {text['expired']}  {text['sampled'].format(time=sampled)}")
                    continue
                used = window["used_percent"]
                used_text = "—" if used is None else f"{_fmt_number(used)}%"
                reset = _fmt_time(_epoch(window["resets_at"]), now, text)
                line = (
                    f"  {prefix}{label_window}  {used_text}  "
                    f"{text['reset'].format(time=reset)}  {text['sampled'].format(time=sampled)}"
                )
                velocity = window.get("velocity_per_hour")
                if velocity is None:
                    line += f"  {text['no_velocity']}"
                else:
                    line += f"  {text['velocity'].format(rate=_signed_number(velocity))}"
                projection = window["projection"]
                if projection["status"] == "safe":
                    line += "  " + text["safe"].format(
                        time=_fmt_time(_epoch(projection["projected_at"]), now, text))
                elif projection["status"] == "hit":
                    if used is not None and used >= 100:
                        line += "  " + text["reached"]
                    else:
                        line += "  " + text["hit"].format(
                            time=_fmt_time(_epoch(projection["projected_at"]), now, text))
                elif projection["status"] == "flat":
                    line += "  " + text["flat"]
                hint = _pace_hint(window.get("pace"), text, lang)
                if hint:
                    line += f"  {hint}"
                if used is None or used < 100:
                    runway_text = _runway_hint(window.get("runway"), text)
                    if runway_text:
                        line += f"  {runway_text}"
                print(line)


def _print_claude(report, text, lang, now):
    claude = report["claude"]
    print()
    if claude.get("kind") == "official" and claude.get("windows"):
        print(text["claude_official"])
        for win in claude["windows"]:
            label_window = _window_text(win.get("window_minutes"), text, win.get("window"))
            reset = _fmt_time(_epoch(win.get("resets_at")), now, text)
            sampled = _fmt_time(_epoch(win.get("observed_at")), now, text)
            if win.get("status") == "expired":
                if win.get("resets_at"):
                    print(f"  {label_window}  " + text["expired_official"].format(time=reset, sampled=sampled))
                else:
                    print(f"  {label_window}  " + text["expired_official_no_reset"].format(sampled=sampled))
                continue
            used = win.get("used_percent")
            used_text = "—" if used is None else f"{_fmt_number(used)}%"
            line = (
                f"  {label_window}  {used_text}  "
                f"{text['reset'].format(time=reset)}  {text['sampled'].format(time=sampled)}"
            )
            if used is not None and used >= 100:
                line += "  " + text["reached"]
            else:
                hint = _pace_hint(win.get("pace"), text, lang)
                if hint:
                    line += f"  {hint}"
                runway_text = _runway_hint(win.get("runway"), text)
                if runway_text:
                    line += f"  {runway_text}"
            print(line)
    else:
        samples = claude["samples"]
        basis = samples.get("basis", "none")
        if basis == "safe_floor":
            print(text["claude_floor"].format(safe=samples.get("safe_windows", 0)))
        elif samples["count"]:
            print(text["claude"].format(count=samples["count"]))
        else:
            print(text["claude_none"])
        current = claude.get("current")
        if not current:
            print(f"  {text['no_current']}")
        else:
            start = _fmt_time(_epoch(current["start"]), now, text)
            end = _fmt_time(_epoch(current["end"]), now, text)
            human = _human if lang == "zh" else _human_en
            if current.get("capacity_tokens"):
                if basis == "safe_floor":
                    print("  " + text["current_floor"].format(
                        start=start, end=end, used=human(current["direct_tokens"]),
                        capacity=human(current["capacity_tokens"]),
                        percent=f"{current['estimated_percent']:.0f}",
                    ))
                else:
                    print("  " + text["current"].format(
                        start=start, end=end, used=human(current["direct_tokens"]),
                        capacity=human(current["capacity_tokens"]),
                        low=human(samples["min"]), high=human(samples["max"]),
                        percent=f"{current['estimated_percent']:.0f}",
                    ))
            else:
                print("  " + text["current_no_capacity"].format(
                    start=start, end=end, used=human(current["direct_tokens"])))
            velocity = current.get("velocity_per_hour")
            projection = current["projection"]
            runway_text = (
                "" if (current.get("has_hit") or projection["status"] == "beyond_estimate")
                else _runway_hint(current.get("runway"), text)
            )
            if velocity is None:
                status_line = "  " + (text["insufficient_new"] if current.get("window_too_new")
                                      else text["no_velocity"])
                if runway_text:
                    status_line += f"  {runway_text}"
                print(status_line)
                if projection["status"] == "hit":
                    print("  " + text["hit"].format(
                        time=_fmt_time(_epoch(projection["projected_at"]), now, text)))
                elif projection["status"] == "beyond_estimate":
                    print("  " + text["beyond_estimate"])
            else:
                line = "  " + text["claude_velocity"].format(rate=human(velocity))
                if projection["status"] == "hit":
                    line += "  " + text["hit"].format(
                        time=_fmt_time(_epoch(projection["projected_at"]), now, text))
                elif projection["status"] == "safe":
                    line += "  " + text["safe"].format(
                        time=_fmt_time(_epoch(projection["projected_at"]), now, text))
                elif projection["status"] == "past_floor":
                    line += "  " + text["past_floor"].format(
                        time=_fmt_time(_epoch(projection["projected_at"]), now, text))
                elif projection["status"] == "flat":
                    line += "  " + text["flat"]
                elif projection["status"] == "insufficient":
                    line += "  " + text["no_velocity"]
                elif projection["status"] == "beyond_estimate":
                    line += "  " + text["beyond_estimate"]
                if runway_text:
                    line += f"  {runway_text}"
                print(line)
        print(f"  {text['claude_official_hint']}")
    events = claude.get("events") or []
    if events:
        print(f"  {text['recent']}")
        for event in events:
            at = _fmt_time(_epoch(event["at"]), now, text)
            kind = event.get("type") or "unknown"
            if event.get("resets_at"):
                print(text["recent_item"].format(
                    at=at, type=kind,
                    reset=_fmt_time(_epoch(event["resets_at"]), now, text)))
            else:
                print(text["recent_item_no_reset"].format(at=at, type=kind))


def _print_antigravity(report, text, now, lang="en"):
    agy = report.get("antigravity") or {}
    print()
    if agy.get("kind") == "official" and agy.get("windows"):
        header = (text["antigravity_official_cached"]
                  if agy.get("cached") else text["antigravity_official"])
        print(header)
        for win in agy["windows"]:
            prefix = f"{win['group']}  " if win.get("group") else ""
            label_window = _window_text(win.get("window_minutes"), text, win.get("window"))
            reset = _fmt_time(_epoch(win.get("resets_at")), now, text)
            sampled = _fmt_time(_epoch(win.get("observed_at") or agy.get("observed_at")), now, text)
            if win.get("status") == "expired":
                print(f"  {prefix}{label_window}  " + text["expired_official"].format(
                    time=reset, sampled=sampled))
                continue
            used = win.get("used_percent")
            used_text = "—" if used is None else f"{_fmt_number(used)}%"
            line = (
                f"  {prefix}{label_window}  {used_text}  "
                f"{text['reset'].format(time=reset)}  {text['sampled'].format(time=sampled)}"
            )
            if used is not None and used >= 100:
                line += "  " + text["reached"]
            else:
                hint = _pace_hint(win.get("pace"), text, lang)
                if hint:
                    line += f"  {hint}"
                runway_text = _runway_hint(win.get("runway"), text)
                if runway_text:
                    line += f"  {runway_text}"
            print(line)
        return
    reason = agy.get("reason")
    reason_key = {
        "agy_cli_not_found": "antigravity_none_cli_missing",
        "external_cli_disabled": "antigravity_none_cli_disabled",
        "agy_cli_timeout": "antigravity_none_cli_timeout",
        "agy_cli_unavailable": "antigravity_none_cli_unavailable",
        "agy_cli_error": "antigravity_none_cli_unavailable",
    }.get(reason, "antigravity_none_generic")
    print(text[reason_key])


def _print_gemini(text):
    print()
    print(text["gemini_none"])


def _print_cline(text):
    print()
    print(text["cline_none"])


def _print_opencode(report, text, now):
    oc = report.get("opencode") or {}
    print()
    events = oc.get("events") or []
    if oc.get("kind") == "event" and events:
        print(text["opencode_events"])
        print(f"  {text['recent']}")
        for event in events:
            at = _fmt_time(_epoch(event["at"]), now, text)
            parts = [p for p in (event.get("provider"), event.get("type")) if p]
            kind = " · ".join(parts) or "rate_limit"
            if event.get("resets_at"):
                print(text["recent_item"].format(
                    at=at, type=kind,
                    reset=_fmt_time(_epoch(event["resets_at"]), now, text)))
            else:
                print(text["recent_item_no_reset"].format(at=at, type=kind))
        return
    print(text["opencode_none"])


def _print_recommendation(recommendation, text, lang):
    if recommendation.get("all_exhausted"):
        print()
        print(text["rec_all_exhausted"])
        return
    rec = recommendation.get("recommended")
    if not isinstance(rec, dict):
        return
    rec_label = rec.get("label") or _SOURCE_LABELS.get(rec.get("source"), str(rec.get("source") or ""))
    rec_used_num = _number(rec.get("used_percent"))
    if rec_used_num is None:
        return
    rec_used = _fmt_number(rec_used_num)
    avoid = recommendation.get("avoid")
    print()
    if isinstance(avoid, dict):
        avoid_label = avoid.get("label") or _SOURCE_LABELS.get(avoid.get("source"), str(avoid.get("source") or ""))
        avoid_used_num = _number(avoid.get("used_percent"))
        if avoid_used_num is not None:
            avoid_used = _fmt_number(avoid_used_num)
            eta = _number(avoid.get("eta_to_limit_minutes"))
            if eta is not None and eta >= 0:
                print(text["rec_switch_eta"].format(
                    rec_label=rec_label,
                    rec_used=rec_used,
                    avoid_label=avoid_label,
                    avoid_used=avoid_used,
                    eta=_format_eta(int(round(eta)), lang),
                ))
                return
            print(text["rec_switch"].format(
                rec_label=rec_label,
                rec_used=rec_used,
                avoid_label=avoid_label,
                avoid_used=avoid_used,
            ))
            return
    print(text["rec_healthy"].format(rec_label=rec_label, rec_used=rec_used))


def _print_fleet_summary(fleet_summary, text, lang, *, leading_blank=False):
    active = fleet_summary.get("active_tools")
    if isinstance(active, bool) or not isinstance(active, int) or active < 2:
        return
    parts = []
    for key, text_key in (
        ("healthy_tools", "fleet_healthy"),
        ("tight_tools", "fleet_tight"),
        ("exhausted_tools", "fleet_exhausted"),
    ):
        count = fleet_summary.get(key)
        if not isinstance(count, bool) and isinstance(count, int) and count > 0:
            parts.append(text[text_key].format(count=count))
    if not parts:
        return
    counts = text["fleet_list_sep"].join(parts)
    if leading_blank:
        print()
    next_reset = fleet_summary.get("next_reset")
    if isinstance(next_reset, dict):
        label = (
            next_reset.get("label")
            or _SOURCE_LABELS.get(next_reset.get("source"), str(next_reset.get("source") or ""))
        )
        rem_min = _number(next_reset.get("remaining_minutes"))
        if label and rem_min is not None and rem_min >= 0:
            eta = _format_eta(int(round(rem_min)), lang)
            window = _text(next_reset.get("window"))
            if window:
                print(text["fleet_summary_reset"].format(
                    counts=counts, label=label, window=window, eta=eta))
            else:
                print(text["fleet_summary_reset_no_window"].format(
                    counts=counts, label=label, eta=eta))
            return
    print(text["fleet_summary"].format(counts=counts))


def print_report(report, lang="en"):
    text = _TEXT.get(lang, _TEXT["en"])
    now = datetime.fromisoformat(report["generated_at"])
    print(text["title"])
    print(f"  {text['timezone']}: {report['timezone']}")
    print(f"  {text['generated']}: {now.strftime('%Y-%m-%d %H:%M')}")
    entries = report.get("entries")
    if entries is None:
        entries = build_entries(report, now)
    _print_summary_table(entries, text, now)
    if (report.get("claude") or {}).get("selected"):
        _print_claude(report, text, lang, now)
    if (report.get("codex") or {}).get("selected"):
        _print_codex(report, text, lang, now)
    if (report.get("antigravity") or {}).get("selected"):
        _print_antigravity(report, text, now, lang=lang)
    if (report.get("gemini") or {}).get("selected"):
        _print_gemini(text)
    if (report.get("opencode") or {}).get("selected"):
        _print_opencode(report, text, now)
    if (report.get("cline") or {}).get("selected"):
        _print_cline(text)
    for source in report.get("unsupported", []):
        if source == "cline" and (report.get("cline") or {}).get("selected"):
            continue
        print()
        print(text["unsupported"].format(source=source.title()))
    recommendation = report.get("recommendation")
    has_rec = isinstance(recommendation, dict)
    if has_rec:
        _print_recommendation(recommendation, text, lang)
    fleet_summary = report.get("fleet_summary")
    if isinstance(fleet_summary, dict):
        _print_fleet_summary(fleet_summary, text, lang, leading_blank=not has_rec)


def _display_width(value):
    import unicodedata
    return sum(2 if unicodedata.east_asian_width(ch) in "WF" else 1 for ch in str(value))


def _pad(value, width):
    text = str(value)
    return text + " " * max(0, width - _display_width(text))


def _rpad(value, width):
    text = str(value)
    return " " * max(0, width - _display_width(text)) + text


def _safe_print_text(text, *, end="\n"):
    """Print text, replacing unencodable characters on legacy code pages (e.g. cp1252)."""
    try:
        print(text, end=end)
    except UnicodeEncodeError:
        encoding = getattr(sys.stdout, "encoding", None) or "ascii"
        safe = text.encode(encoding, errors="replace").decode(encoding, errors="replace")
        print(safe, end=end)


def extract_official_windows_for_budget(report):
    """Extract only genuine ``signal == "official"`` windows from a quota report.

    Estimates, limit events, and unavailable entries are strictly excluded so
    official batch budget math never fabricates or mixes non-official figures.
    """
    if not isinstance(report, dict):
        return []
    entries = report.get("entries")
    if not isinstance(entries, (list, tuple)):
        return []
    windows = []
    for idx, entry in enumerate(entries):
        if not isinstance(entry, dict):
            continue
        if entry.get("signal") != "official":
            continue
        raw_source = _text(entry.get("source")) or "unknown"
        source_label = _SOURCE_LABELS.get(raw_source, raw_source)
        raw_group = _text(entry.get("group"))
        raw_win = _text(entry.get("window")) or f"window_{idx}"
        if raw_group:
            # Keep ASCII separators so English output stays strictly cp1252-safe.
            clean_group = raw_group.replace("\u00b7", "/").replace("  ", " ").strip()
            window_key = f"{raw_source}:{clean_group}:{raw_win}"
            label = f"{source_label} ({clean_group}) {raw_win}"
        else:
            window_key = f"{raw_source}:{raw_win}"
            label = f"{source_label} {raw_win}"
        windows.append({
            "source": raw_source,
            "window_key": window_key,
            "window": label,
            "window_minutes": entry.get("window_minutes"),
            "used_percent": entry.get("used_percent"),
            "status": entry.get("status"),
            "resets_at": entry.get("resets_at"),
            "observed_at": entry.get("observed_at"),
            "pace": entry.get("pace"),
            "signal": "official",
        })
    return windows


def print_routing_advice(advice, lang="en"):
    """Print a concise bilingual terminal summary of quota routing advice."""
    is_zh = _fleet_is_zh(lang)
    loc = "zh" if is_zh else "en"
    data = advice if isinstance(advice, dict) else recommend_next_tool(None)

    raw_status = _routing_status_norm(_fleet_str(data.get("status")))
    status = raw_status if raw_status in _ROUTING_VALID_STATUSES else "no_signal"
    status_label = _ROUTING_STATUS_LABELS[loc][status]
    best_tool = _routing_clean_text(_fleet_str(data.get("best_tool"))) or "-"
    headroom_num = _routing_number(data.get("best_headroom_pct"))
    headroom_text = _routing_fmt_pct(headroom_num) if headroom_num is not None else None

    lines = ["额度派活建议" if is_zh else "Quota Routing Advice"]
    if status in ("ready", "caution") and best_tool != "-":
        if is_zh:
            rec_part = f"{best_tool}（剩余 {headroom_text}）" if headroom_text is not None else best_tool
            lines.append(f"  状态：{status_label}  |  推荐工具：{rec_part}")
        else:
            rec_part = f"{best_tool} ({headroom_text} headroom)" if headroom_text is not None else best_tool
            lines.append(f"  Status: {status_label} | Recommended: {rec_part}")
    elif status == "throttled":
        next_tool = _routing_clean_text(_fleet_str(data.get("next_reset_tool"))) or "-"
        next_secs = _routing_number(data.get("next_reset_seconds"))
        if next_tool != "-" and next_secs is not None:
            countdown = _routing_fmt_reset(next_secs, lang=lang, is_zh=is_zh)
            if is_zh:
                reset_text = f"{next_tool} {countdown}" if countdown == "已到期" else f"{next_tool} 约 {countdown}后"
            else:
                reset_text = f"{next_tool} {countdown}" if countdown == "now" else f"{next_tool} in {countdown}"
        else:
            reset_text = "-"
        if is_zh:
            lines.append(f"  状态：{status_label}  |  推荐工具：-  |  最快重置：{reset_text}")
        else:
            lines.append(f"  Status: {status_label} | Recommended: - | Next reset: {reset_text}")
    else:
        lines.append(
            f"  状态：{status_label}  |  推荐工具：-"
            if is_zh
            else f"  Status: {status_label} | Recommended: -"
        )

    tier_labels = _ROUTING_TIER_LABELS[loc]
    source_labels = _ROUTING_SOURCE_LABELS[loc]
    rows = []
    for tier_key in ("recommended", "caution", "avoid"):
        bucket = data.get(tier_key)
        if not isinstance(bucket, (list, tuple)):
            continue
        for row in bucket:
            if not isinstance(row, dict):
                continue
            tool = _routing_clean_text(_fleet_str(row.get("tool"))) or "-"
            src_key = _routing_source_type(row.get("source_type"))
            src_label = source_labels[src_key]
            used_text = _routing_fmt_pct(row.get("peak_used_pct"), fallback="-")
            reset_text = _routing_fmt_reset(row.get("reset_seconds"), lang=lang, is_zh=is_zh)
            rows.append((tier_labels[tier_key], tool, src_label, used_text, reset_text))

    if rows:
        headers = (
            ("等级", "工具", "来源", "峰值占用", "下次重置")
            if is_zh
            else ("Tier", "Tool", "Source", "Peak Used", "Next Reset")
        )
        widths = [
            max([_display_width(headers[i])] + [_display_width(r[i]) for r in rows])
            for i in range(5)
        ]
        lines.append("")
        lines.append(
            f"  {_pad(headers[0], widths[0])}  {_pad(headers[1], widths[1])}  "
            f"{_pad(headers[2], widths[2])}  {_rpad(headers[3], widths[3])}  {headers[4]}"
        )
        for r in rows:
            lines.append(
                f"  {_pad(r[0], widths[0])}  {_pad(r[1], widths[1])}  "
                f"{_pad(r[2], widths[2])}  {_rpad(r[3], widths[3])}  {r[4]}"
            )
    else:
        lines.append("")
        lines.append(
            "  暂无可用于排序的额度信号。"
            if is_zh
            else "  No comparable quota signals available."
        )

    unknown_list = data.get("unknown") if isinstance(data.get("unknown"), (list, tuple)) else ()
    unknown_tools = [
        _routing_clean_text(_fleet_str(item.get("tool")))
        for item in unknown_list
        if isinstance(item, dict) and _routing_clean_text(_fleet_str(item.get("tool")))
    ]
    if unknown_tools:
        sep = "、" if is_zh else ", "
        lines.append(
            f"  无信号：{sep.join(unknown_tools)}"
            if is_zh
            else f"  No signal: {sep.join(unknown_tools)}"
        )

    excluded = data.get("excluded") if isinstance(data.get("excluded"), (list, tuple)) else ()
    excluded_tools = [_routing_clean_text(str(item)) for item in excluded if str(item).strip()]
    if excluded_tools:
        sep = "、" if is_zh else ", "
        lines.append(
            f"  已排除：{sep.join(excluded_tools)}"
            if is_zh
            else f"  Excluded: {sep.join(excluded_tools)}"
        )

    _safe_print_text("\n".join(lines))


def print_batch_budget(budget, lang="en"):
    """Print a concise bilingual terminal summary of official batch budget."""
    is_zh = _fleet_is_zh(lang)
    data = budget if isinstance(budget, dict) else {}

    verdict = quota_official._safe_budget_enum(
        data.get("verdict"), quota_official._BATCH_VALID_VERDICTS
    )
    parallelism = quota_official._safe_budget_enum(
        data.get("recommended_parallelism"), quota_official._BATCH_VALID_PARALLELISM
    )
    def _clean_budget_plain(value):
        cleaned = _routing_clean_text(str(value or ""))
        if not cleaned:
            return "-"
        redacted = quota_official._redact_md_paths(cleaned)
        return " ".join(redacted.split()) or "-"

    verdict_text = quota_official._BATCH_VERDICT_LABELS_ZH[verdict] if is_zh else verdict
    parallel_text = quota_official._BATCH_PARALLELISM_LABELS_ZH[parallelism] if is_zh else parallelism
    binding_text = _clean_budget_plain(data.get("binding_label") or data.get("binding_window"))
    usable_text = quota_official._fmt_pct(data.get("usable_headroom_pct"), fallback="-")
    rate_text = quota_official._fmt_rate(data.get("safe_hourly_budget_pct"), fallback="-")
    margin_num = _number(data.get("safety_margin_pct"))
    ceiling_num = _number(data.get("safe_ceiling_pct"))
    expired_count = quota_official._safe_nonneg_int(data.get("expired_windows"))
    unusable_count = quota_official._safe_nonneg_int(data.get("unusable_windows"))

    lines = ["官方配额批处理预算" if is_zh else "Official Quota Batch Budget"]
    if is_zh:
        parts = [
            f"结论：{verdict_text}",
            f"并发建议：{parallel_text}",
            f"约束窗口：{binding_text}",
            f"可用余量：{usable_text}",
            f"安全速率/小时：{rate_text}",
        ]
        if margin_num is not None and ceiling_num is not None:
            parts.append(
                f"预留：{quota_official._fmt_pct(margin_num, fallback='-')}"
                f"（上限 {quota_official._fmt_pct(ceiling_num, fallback='-')}）"
            )
    else:
        parts = [
            f"Verdict: {verdict_text}",
            f"Parallelism: {parallel_text}",
            f"Binding: {binding_text}",
            f"Usable Headroom: {usable_text}",
            f"Safe Rate/hr: {rate_text}",
        ]
        if margin_num is not None and ceiling_num is not None:
            parts.append(
                f"Margin: {quota_official._fmt_pct(margin_num, fallback='-')}"
                f" (ceiling {quota_official._fmt_pct(ceiling_num, fallback='-')})"
            )
    lines.append("  " + " | ".join(parts))

    raw_windows = data.get("windows")
    valid_rows = (
        [item for item in raw_windows if isinstance(item, dict)]
        if isinstance(raw_windows, (list, tuple))
        else []
    )
    if not valid_rows:
        lines.append("")
        lines.append(
            "  暂无活跃的官方配额窗口可用于批处理预算评估。"
            if is_zh
            else "  No active official quota windows available for batch budgeting."
        )
    else:
        headers = (
            ("窗口", "已用", "可用余量", "安全速率/小时", "预计结束", "风险", "结论")
            if is_zh
            else ("Window", "Used", "Usable", "Safe Rate/hr", "Projected", "Risk", "Verdict")
        )
        rows = []
        for item in valid_rows:
            label = _clean_budget_plain(item.get("label") or item.get("window") or item.get("window_key"))
            used_cell = quota_official._fmt_pct(item.get("used_pct"), fallback="-")
            usable_cell = quota_official._fmt_pct(item.get("usable_headroom_pct"), fallback="-")
            rate_cell = quota_official._fmt_rate(item.get("safe_hourly_budget_pct"), fallback="-")
            proj_cell = quota_official._fmt_pct(item.get("projected_end_pct"), fallback="-")
            risk_key = quota_official._safe_budget_enum(
                item.get("risk_level"), quota_official._BATCH_VALID_RISK_LEVELS
            )
            risk_text = (
                quota_official._STATUS_LABELS_ZH.get(
                    risk_key, quota_official._STATUS_LABELS_ZH["unknown"]
                )
                if is_zh
                else risk_key
            )
            wv_key = quota_official._safe_budget_enum(
                item.get("verdict"), quota_official._BATCH_VALID_VERDICTS
            )
            wv_text = (
                quota_official._BATCH_VERDICT_LABELS_ZH.get(
                    wv_key, quota_official._BATCH_VERDICT_LABELS_ZH["unknown"]
                )
                if is_zh
                else wv_key
            )
            rows.append((label, used_cell, usable_cell, rate_cell, proj_cell, risk_text, wv_text))

        widths = [
            max([_display_width(headers[i])] + [_display_width(r[i]) for r in rows])
            for i in range(7)
        ]
        lines.append("")
        lines.append(
            f"  {_pad(headers[0], widths[0])}  {_rpad(headers[1], widths[1])}  "
            f"{_rpad(headers[2], widths[2])}  {_rpad(headers[3], widths[3])}  "
            f"{_rpad(headers[4], widths[4])}  {_pad(headers[5], widths[5])}  {headers[6]}"
        )
        for r in rows:
            lines.append(
                f"  {_pad(r[0], widths[0])}  {_rpad(r[1], widths[1])}  "
                f"{_rpad(r[2], widths[2])}  {_rpad(r[3], widths[3])}  "
                f"{_rpad(r[4], widths[4])}  {_pad(r[5], widths[5])}  {r[6]}"
            )

    skipped_note = quota_official._format_skipped_note(
        expired_count, unusable_count, is_zh=is_zh
    )
    if skipped_note:
        lines.append("")
        lines.append("  " + skipped_note.lstrip("> ").strip())

    _safe_print_text("\n".join(lines))
