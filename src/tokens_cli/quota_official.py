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

OFFICIAL_BATCH_BUDGET_SCHEMA = "tokens.official_batch_budget.v1"

_MD_ANSI_RE = re.compile(
    r"\x1b(?:"
    r"\[[0-?]*[ -/]*[@-~]?"
    r"|\][^\x07\x1b]*(?:\x07|\x1b\\)?"
    r"|[PX^_][^\x1b]*(?:\x1b\\)?"
    r"|[()*+][ -~]?"
    r"|[@-Z\\-_]"
    r")"
    r"|\x9b[0-?]*[ -/]*[@-~]?"
    r"|\x9d[^\x07\x1b\x9c]*(?:\x07|\x1b\\|\x9c|$)"
    r"|[\x90\x98\x9e\x9f][^\x1b\x9c]*(?:\x1b\\|\x9c|$)"
)
# Full Unicode Cf (format/bidi) character class without importing unicodedata.
_MD_BIDI_RE = re.compile(
    r"[\u00ad\u0600-\u0605\u061c\u06dd\u070f\u0890\u0891\u08e2\u180e"
    r"\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u206f\ufeff\ufff9-\ufffb"
    r"\U000110bd\U000110cd\U00013430-\U00013438\U0001bca0-\U0001bca3"
    r"\U0001d173-\U0001d17a\U000e0001\U000e0020-\U000e007f]+"
)
_MD_CTRL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]+")
_MD_HTTP_URL_RE = re.compile(r"(?i)\bhttps?://[^\s'\"<>|;,)\]`\\]+")
_MD_URL_PLACEHOLDER_RE = re.compile(r"\x00U([0-9]{1,7})\x00")
_MD_URL_USERINFO_RE = re.compile(r"(?i)^(https?://)[^/?#@\s]+@")
_MD_SENSITIVE_ROOT_IN_URL_RE = re.compile(
    r"(?i)/(?:Users|home|root|tmp|var|private|etc|opt|usr|Library|System|mnt|media|Volumes)(?:/|$)"
)
_MD_PATH_STOP_CHARS = frozenset("'\"<>|;,]}`")
_MD_PATH_CONNECTORS = frozenset({
    "and", "or", "with", "from", "for", "to", "in", "on", "at",
    "is", "was", "by", "of", "see", "via", "then", "also",
})
_MD_PATH_PREFIX_STOP = re.compile(
    r"(?i)^(?:https?://|file:|sk-|gh[pousr]_|Bearer\b|token=|api[_-]?key=|password=|secret=)"
)
_MD_PRESERVED_SLASH_RE = re.compile(
    r"(?i)^(?:"
    r"\d{4}/\d{2}/\d{2}"
    r"|and/or"
    r"|(?:openai|anthropic|google|zhipu|deepseek|meta|meta-llama|mistral|cohere|"
    r"qwen|moonshot|minimax|xai|bedrock|azure|vertex|openrouter|groq|together|perplexity|vendor)/[A-Za-z0-9._-]+"
    r")\Z"
)
_MD_TERMINAL_FILE_EXTS = frozenset({
    "txt", "log", "json", "jsonl", "csv", "xml", "html", "css", "md",
    "yml", "yaml", "toml", "pdf", "xlsx", "docx", "pem", "key", "env",
    "sh", "cfg", "ini", "conf", "db", "sqlite", "zip", "tar", "gz",
    "bin", "exe", "dmg", "pkg",
})
_MD_JS_LIKE_EXTS = frozenset({"js", "mjs", "cjs", "ts"})
_MD_VERSION_TOK_RE = re.compile(r"(?i)^v\d+(?:\.\d+)*$")
_MD_LEFT_PREFIX_CHARS = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_.:-"
)
_MD_PATH_RE = re.compile(
    r"(?i)"
    r"(?P<file>\bfile:[^\s'\"<>|;,)\]`]*)"
    r"|(?P<unc>\\\\[^\\/\s'\"<>|;,)\]`]+\\[^\\/\s'\"<>|;,)\]`]+(?:\\[^\s'\"<>|;,)\]`]*)?)"
    r"|(?P<uncfwd>//[^\\/\s'\"<>|;,)\]`]+/[^\\/\s'\"<>|;,)\]`]+(?:/[^\s'\"<>|;,)\]`]*)?)"
    r"|(?P<win>(?<![A-Za-z0-9])[A-Za-z]:[\\/][^\s'\"<>|;,)\]`]*)"
    r"|(?P<winroot>\\(?:Users|home|private|var|tmp|etc|opt|usr|Library|System|root|mnt|media|Volumes)(?:\\[^\s'\"<>|;,)\]`]*|\b))"
    r"|(?P<posixroot>/(?:Users|home|private|var|tmp|etc|opt|usr|Library|System|root|mnt|media|Volumes)(?:/[^\s'\"<>|;,)\]`]*|\b))"
    r"|(?P<tilde>(?<![A-Za-z0-9_~-])~[^\s/\\:'\"<>|;,)\]`~]{0,64}[\\/][^\s'\"<>|;,)\]`]*)"
    r"|(?P<posixmulti>(?<![A-Za-z0-9_.\-:])/(?:[^\s/'\"<>|;,)\]`]+/)+[^\s'\"<>|;,)\]`]*)"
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

_BATCH_VERDICT_RANK = {
    "pause": 0,
    "throttle": 1,
    "go": 2,
}
_BATCH_VERDICT_LABELS_ZH = {
    "go": "放行",
    "throttle": "限速",
    "pause": "暂停",
    "unknown": "未知",
}
_BATCH_PARALLELISM_LABELS_ZH = {
    "full": "全速",
    "reduced": "降级",
    "serial": "串行",
    "pause": "暂停",
    "unknown": "未知",
}
_BATCH_VALID_VERDICTS = frozenset({"go", "throttle", "pause", "unknown"})
_BATCH_VALID_PARALLELISM = frozenset({"full", "reduced", "serial", "pause", "unknown"})
_BATCH_VALID_RISK_LEVELS = frozenset({"safe", "caution", "high", "exhausted", "unknown"})
_MD_MAX_INT_DIGITS = 200


def _epoch(value):
    """Accept epoch seconds or ISO timestamps; return float seconds or None."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        try:
            num = float(value)
        except (OverflowError, ValueError, TypeError):
            return None
        if not math.isfinite(num):
            return None
        return num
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
        try:
            ts = parsed.timestamp()
        except (OverflowError, ValueError, OSError):
            return None
        return ts if math.isfinite(ts) else None
    return None


def _number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        num = float(value)
    except (OverflowError, ValueError, TypeError):
        return None
    if not math.isfinite(num):
        return None
    return num


def _safe_str(value, *, fallback=""):
    """Convert arbitrary values to string without crashing on huge ints (10**5000)."""
    if value is None or isinstance(value, bool):
        return fallback
    if isinstance(value, float) and not math.isfinite(value):
        return fallback
    if isinstance(value, int) and abs(value) >= 10**_MD_MAX_INT_DIGITS:
        return fallback
    try:
        return str(value)
    except (ValueError, TypeError, OverflowError):
        return fallback


def _safe_nonneg_int(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0
    if isinstance(value, int):
        if value < 0 or value >= 10**_MD_MAX_INT_DIGITS:
            return 0
        return value
    if not math.isfinite(value) or value < 0.0 or value >= 10**12:
        return 0
    return int(value)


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


def _md_tok_ext_flags(tok):
    """Return ``(has_ext, is_terminal, is_js_like, is_dotted)`` in O(len(tail)) time."""
    if not tok:
        return False, False, False, False
    dot = tok.rfind(".")
    if dot <= 0 or dot >= len(tok) - 1:
        return False, False, False, False
    ext = tok[dot + 1:]
    if len(ext) > 8:
        return False, False, False, False
    # Ensure the stem character immediately before the dot is not a delimiter/space.
    prev = tok[dot - 1]
    if prev in "./\\ " or prev.isspace():
        return False, False, False, False
    ext_lower = ext.lower()
    is_alnum = ext.isascii() and ext.isalnum()
    is_dotted = (
        len(ext) >= 2
        and all(ch.isascii() and (ch.isalnum() or ch in "_-") for ch in ext)
    )
    if not is_alnum:
        return False, False, False, is_dotted
    return (
        True,
        ext_lower in _MD_TERMINAL_FILE_EXTS,
        ext_lower in _MD_JS_LIKE_EXTS,
        is_dotted,
    )


def _consume_md_path_tail(text, start, initial_paren_depth=0, head_tok=""):
    """Consume space-separated multi-word path continuations in O(N) time.

    Handles balanced parenthesized segments such as ``Program Files (x86)``
    and dotted directory names such as ``My.App v2`` or ``Node.js Projects``,
    while stopping cleanly at terminal file extensions, prose connectors,
    markdown table separators, and unmatched closing parentheses.
    """
    n = len(text)
    best_end = start
    idx = start
    plain_run = 0
    paren_depth = max(0, initial_paren_depth)
    _, prev_was_terminal_ext, prev_was_js_like, prev_was_dotted = _md_tok_ext_flags(head_tok)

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
            tail_tok = text[tok_start:idx]
            _, prev_was_terminal_ext, prev_was_js_like, prev_was_dotted = _md_tok_ext_flags(tail_tok)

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
        if text.startswith("\x00U", idx):
            break
        tok_start = idx
        saw_open = False
        while idx < n and not text[idx].isspace() and text[idx] not in _MD_PATH_STOP_CHARS:
            ch = text[idx]
            if ch == "(":
                paren_depth += 1
                saw_open = True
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
        if _MD_PRESERVED_SLASH_RE.match(tok.rstrip(".,:")):
            break
        has_ext, is_terminal, is_js_like, is_dotted = _md_tok_ext_flags(tok)
        if prev_was_terminal_ext:
            if prev_was_js_like and (
                (tok.isalpha() and len(tok) >= 2 and tok.lower() not in _MD_PATH_CONNECTORS)
                or (len(tok) > 1 and "\\" in tok and not (idx < n and text[idx] == "|"))
            ):
                best_end = idx
                plain_run = 0
                prev_was_terminal_ext = is_terminal
                prev_was_js_like = is_js_like
                prev_was_dotted = is_dotted
                continue
            break
        if tok.lower() in _MD_PATH_CONNECTORS:
            # Bounded O(1) lookahead (<= 3 tokens): allow connectors inside
            # multi-word filenames/paths like "notes with spaces.md" while
            # stopping before URLs, prefixes, or plain English prose.
            has_path_ahead = False
            look = idx
            for _ in range(3):
                while look < n and text[look].isspace():
                    look += 1
                if look >= n or text[look] in _MD_PATH_STOP_CHARS or text.startswith("\x00U", look):
                    break
                if text[look] == ")" and paren_depth == 0:
                    break
                lt_start = look
                while look < n and not text[look].isspace() and text[look] not in _MD_PATH_STOP_CHARS:
                    if text[look] == ")" and paren_depth == 0:
                        break
                    look += 1
                ltok = text[lt_start:look]
                ltok_s = ltok.rstrip(".,:")
                if (
                    not ltok
                    or _MD_PATH_PREFIX_STOP.match(ltok)
                    or _MD_PRESERVED_SLASH_RE.match(ltok_s)
                    or ltok.endswith(".")
                ):
                    break
                if "/" in ltok or "\\" in ltok:
                    has_path_ahead = True
                    break
                l_ext, _l_term, _l_js, _l_dot = _md_tok_ext_flags(ltok)
                if l_ext:
                    has_path_ahead = True
                    break
            if has_path_ahead and plain_run <= 4:
                plain_run += 1
                prev_was_terminal_ext = False
                prev_was_js_like = False
                prev_was_dotted = False
                continue
            break
        # Never swallow a standalone escape right before a Markdown pipe delimiter.
        if tok == "\\" and idx < n and text[idx] == "|":
            break
        tok_had_balanced_paren = saw_open and paren_depth == 0 and tok.endswith(")")
        if "/" in tok or "\\" in tok:
            best_end = idx
            plain_run = 0
            prev_was_terminal_ext = is_terminal
            prev_was_js_like = is_js_like
            prev_was_dotted = is_dotted
            continue
        if has_ext:
            best_end = idx
            plain_run = 0
            prev_was_terminal_ext = is_terminal
            prev_was_js_like = is_js_like
            prev_was_dotted = is_dotted
            continue
        if tok_had_balanced_paren and plain_run <= 3:
            best_end = idx
            plain_run = 0
            prev_was_terminal_ext = False
            prev_was_js_like = False
            prev_was_dotted = False
            continue
        if (
            prev_was_dotted
            and not tok.endswith(".")
            and (_MD_VERSION_TOK_RE.match(tok) or (tok.isalpha() and len(tok) >= 2 and tok.lower() not in _MD_PATH_CONNECTORS))
        ):
            best_end = idx
            plain_run = 0
            prev_was_terminal_ext = False
            prev_was_js_like = False
            prev_was_dotted = False
            continue
        if tok.endswith("."):
            break
        prev_was_terminal_ext = False
        prev_was_js_like = False
        prev_was_dotted = False
        plain_run += 1
        if plain_run > 6:
            break
    return best_end


def _redact_md_paths(text):
    """Redact local filesystem paths in strictly linear time while keeping URLs."""
    if not text:
        return ""
    text = text.replace("\x00", "")
    saved_urls = []

    def _protect_url(match):
        url = match.group(0)
        if _MD_SENSITIVE_ROOT_IN_URL_RE.search(url):
            return url
        safe_url = _MD_URL_USERINFO_RE.sub(r"\1", url)
        slot = len(saved_urls)
        saved_urls.append(safe_url)
        return f"\x00U{slot}\x00"

    cleaned = _MD_HTTP_URL_RE.sub(_protect_url, text)
    out = []
    cursor = 0
    n = len(cleaned)
    while cursor < n:
        match = _MD_PATH_RE.search(cleaned, cursor)
        if match is None:
            out.append(cleaned[cursor:])
            break
        start = match.start()
        end = match.end()
        group = match.lastgroup
        if group == "posixroot":
            left = start
            while left > cursor and cleaned[left - 1] in _MD_LEFT_PREFIX_CHARS:
                left -= 1
            start = left
        if group in ("file", "unc", "uncfwd", "win", "winroot", "posixroot", "tilde"):
            head_seg = cleaned[start:end]
            init_depth = max(0, head_seg.count("(") - head_seg.count(")"))
            end = _consume_md_path_tail(
                cleaned,
                end,
                initial_paren_depth=init_depth,
                head_tok=head_seg,
            )
        out.append(cleaned[cursor:start])
        cursor = end
    result = "".join(out)
    if saved_urls:
        def _restore_url(match):
            slot = int(match.group(1))
            return saved_urls[slot] if slot < len(saved_urls) else match.group(0)

        result = _MD_URL_PLACEHOLDER_RE.sub(_restore_url, result)
    return result


def _md_cell(value, *, fallback="\u2014"):
    """Sanitize untrusted text for safe single-cell Markdown table output."""
    raw = _safe_str(value, fallback=None)
    if raw is None:
        return fallback
    text = _MD_ANSI_RE.sub("", raw)
    text = _MD_BIDI_RE.sub("", text)
    text = _MD_CTRL_RE.sub(" ", text)
    text = _redact_md_paths(text)
    text = text.replace("`", "")
    text = _MD_WS_RE.sub(" ", text).strip()
    if not text:
        return fallback
    # Escape backslashes before pipes so `\|` cannot escape the cell separator.
    return text.replace("\\", "\\\\").replace("|", "\\|")


def _fmt_pct(value, *, fallback="\u2014"):
    num = _number(value)
    if num is None:
        return fallback
    return f"{_zero_norm(round(num, 1)):.1f}%"


def _fmt_rate(value, *, fallback="\u2014"):
    num = _number(value)
    if num is None:
        return fallback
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


def _validate_safety_margin_pct(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("safety_margin_pct must be a finite number in [0.0, 99.9]")
    try:
        margin = float(value)
    except (OverflowError, ValueError, TypeError) as exc:
        raise ValueError("safety_margin_pct must be a finite number in [0.0, 99.9]") from exc
    if not math.isfinite(margin) or margin < 0.0 or margin > 99.9:
        raise ValueError("safety_margin_pct must be a finite number in [0.0, 99.9]")
    return _zero_norm(round(margin, 1))


def estimate_safe_batch_budget(summary, *, safety_margin_pct=15.0, now=None):
    """Evaluate official quota windows for safe multi-agent batch dispatch.

    Pure read-only helper with zero I/O. Never mutates ``summary`` and never
    invents missing official figures. All returned values are strictly JSON-safe
    (no ``NaN``, ``Inf``, or ``-0.0``).
    """
    margin = _validate_safety_margin_pct(safety_margin_pct)
    safe_ceiling_pct = _zero_norm(round(100.0 - margin, 1))

    raw_windows, top_stale = _extract_official_windows(summary)
    now_ts = (
        datetime.now(timezone.utc).timestamp()
        if now is None
        else _to_epoch(now)
    )
    if now_ts is not None and not math.isfinite(now_ts):
        now_ts = None

    expired_windows = 0
    unusable_windows = 0
    active_entries = []

    for idx, item in enumerate(raw_windows):
        if top_stale and not item.get("status"):
            item = dict(item, status="stale")
        status_raw = item.get("status")
        status_norm = status_raw.strip().lower() if isinstance(status_raw, str) else ""
        reset_ts = _to_epoch(item.get("resets_at"))
        remaining_seconds = None
        past_reset = False
        if reset_ts is not None and now_ts is not None:
            diff = reset_ts - now_ts
            if math.isfinite(diff):
                if diff <= 0.0:
                    past_reset = True
                else:
                    remaining_seconds = diff

        if status_norm in ("expired", "stale") or past_reset:
            expired_windows += 1
            continue

        used = _extract_utilization(item)
        if used is None:
            unusable_windows += 1
            continue

        used_pct = _zero_norm(round(used, 1))
        usable_headroom_pct = _zero_norm(round(max(0.0, safe_ceiling_pct - used), 1))
        headroom = forecast_window_headroom(item, now=now_ts if now_ts is not None else now)
        risk_level = headroom["risk_level"]

        safe_hourly_budget_pct = None
        if remaining_seconds is not None and remaining_seconds > 0.0:
            raw_hours = remaining_seconds / 3600.0
            if math.isfinite(raw_hours) and raw_hours > 0.0:
                rate = usable_headroom_pct / raw_hours
                if math.isfinite(rate) and rate >= 0.0:
                    safe_hourly_budget_pct = _zero_norm(
                        round(min(MAX_PROJECTED_UTILIZATION_PCT, rate), 2)
                    )

        if used >= safe_ceiling_pct or used >= 100.0:
            win_verdict = "pause"
        elif usable_headroom_pct <= 15.0 or risk_level in ("caution", "high", "exhausted"):
            win_verdict = "throttle"
        else:
            win_verdict = "go"

        raw_key = item.get("window_key") or item.get("window") or item.get("label")
        window_key = _safe_str(raw_key, fallback="").strip() or f"window_{idx}"
        raw_label = item.get("window") or item.get("window_key") or item.get("label")
        window_label = _safe_str(raw_label, fallback="").strip() or window_key

        active_entries.append((
            (
                _BATCH_VERDICT_RANK[win_verdict],
                usable_headroom_pct,
                0 if remaining_seconds is not None else 1,
                remaining_seconds if remaining_seconds is not None else 0.0,
                window_key,
            ),
            {
                "window_key": window_key,
                "label": window_label,
                "used_pct": used_pct,
                "remaining_pct": headroom["remaining_pct"],
                "usable_headroom_pct": usable_headroom_pct,
                "remaining_hours": headroom["remaining_hours"],
                "safe_hourly_budget_pct": safe_hourly_budget_pct,
                "projected_end_pct": headroom["projected_end_pct"],
                "risk_level": risk_level,
                "verdict": win_verdict,
            },
        ))

    if not active_entries:
        return {
            "schema": OFFICIAL_BATCH_BUDGET_SCHEMA,
            "verdict": "unknown",
            "recommended_parallelism": "unknown",
            "safety_margin_pct": margin,
            "safe_ceiling_pct": safe_ceiling_pct,
            "binding_window": None,
            "binding_label": None,
            "usable_headroom_pct": None,
            "safe_hourly_budget_pct": None,
            "active_windows": 0,
            "expired_windows": expired_windows,
            "unusable_windows": unusable_windows,
            "windows": [],
        }

    active_entries.sort(key=lambda pair: pair[0])
    ordered_windows = [pair[1] for pair in active_entries]
    binding = ordered_windows[0]
    binding_verdict = binding["verdict"]
    if binding_verdict == "pause":
        recommended_parallelism = "pause"
    elif binding_verdict == "throttle":
        if binding["usable_headroom_pct"] <= 5.0 or binding["risk_level"] == "high":
            recommended_parallelism = "serial"
        else:
            recommended_parallelism = "reduced"
    else:
        recommended_parallelism = "full"

    return {
        "schema": OFFICIAL_BATCH_BUDGET_SCHEMA,
        "verdict": binding_verdict,
        "recommended_parallelism": recommended_parallelism,
        "safety_margin_pct": margin,
        "safe_ceiling_pct": safe_ceiling_pct,
        "binding_window": binding["window_key"],
        "binding_label": binding["label"],
        "usable_headroom_pct": binding["usable_headroom_pct"],
        "safe_hourly_budget_pct": binding["safe_hourly_budget_pct"],
        "active_windows": len(ordered_windows),
        "expired_windows": expired_windows,
        "unusable_windows": unusable_windows,
        "windows": ordered_windows,
    }


def _safe_budget_enum(value, valid, default="unknown"):
    if isinstance(value, str):
        norm = value.strip().lower()
        if norm in valid:
            return norm
    return default


def _format_skipped_note(expired_count, unusable_count, *, is_zh):
    if expired_count <= 0 and unusable_count <= 0:
        return None
    if is_zh:
        parts = []
        if expired_count > 0:
            parts.append(f"{expired_count} 个过期窗口")
        if unusable_count > 0:
            parts.append(f"{unusable_count} 个不可用窗口")
        return f"> 提示：已跳过 {'、'.join(parts)}，未编造任何数值。"
    parts = []
    if expired_count > 0:
        parts.append(f"{expired_count} expired window(s)")
    if unusable_count > 0:
        parts.append(f"{unusable_count} unusable window(s)")
    return f"> Note: Skipped {' and '.join(parts)}; no figures were invented."


def render_batch_budget_markdown(budget, *, lang="en"):
    """Render a compact bilingual Markdown decision card for batch budgeting.

    Never mutates ``budget``. English output is strictly pure ASCII (cp1252-safe)
    and uses ``"-"`` for missing figures. Sanitizes ANSI/C1/bidi/Cf/control
    sequences, local filesystem paths, backticks, and Markdown table characters.
    """
    is_zh = isinstance(lang, str) and lang.strip().lower().startswith("zh")
    title = "### 官方配额批处理预算" if is_zh else "### Official Quota Batch Budget"

    if not isinstance(budget, dict):
        verdict = "unknown"
        parallelism = "unknown"
        binding_text = "-"
        usable_text = "-"
        rate_text = "-"
        margin_num = None
        ceiling_num = None
        expired_count = 0
        unusable_count = 0
        valid_rows = []
    else:
        verdict = _safe_budget_enum(budget.get("verdict"), _BATCH_VALID_VERDICTS)
        parallelism = _safe_budget_enum(
            budget.get("recommended_parallelism"),
            _BATCH_VALID_PARALLELISM,
        )
        raw_binding = budget.get("binding_label")
        if raw_binding is None or raw_binding == "":
            raw_binding = budget.get("binding_window")
        binding_text = _md_cell(raw_binding, fallback="-")
        usable_text = _fmt_pct(budget.get("usable_headroom_pct"), fallback="-")
        rate_text = _fmt_rate(budget.get("safe_hourly_budget_pct"), fallback="-")
        margin_num = _number(budget.get("safety_margin_pct"))
        ceiling_num = _number(budget.get("safe_ceiling_pct"))
        expired_count = _safe_nonneg_int(budget.get("expired_windows"))
        unusable_count = _safe_nonneg_int(budget.get("unusable_windows"))
        raw_windows = budget.get("windows")
        valid_rows = (
            [item for item in raw_windows if isinstance(item, dict)]
            if isinstance(raw_windows, (list, tuple))
            else []
        )

    verdict_text = _BATCH_VERDICT_LABELS_ZH[verdict] if is_zh else verdict
    parallel_text = _BATCH_PARALLELISM_LABELS_ZH[parallelism] if is_zh else parallelism

    if is_zh:
        summary_parts = [
            f"**结论：** {verdict_text}",
            f"**并发建议：** {parallel_text}",
            f"**约束窗口：** {binding_text}",
            f"**可用余量：** {usable_text}",
            f"**安全速率/小时：** {rate_text}",
        ]
        if margin_num is not None and ceiling_num is not None:
            summary_parts.append(
                f"**预留：** {_fmt_pct(margin_num, fallback='-')}"
                f"（上限 {_fmt_pct(ceiling_num, fallback='-')}）"
            )
    else:
        summary_parts = [
            f"**Verdict:** {verdict_text}",
            f"**Parallelism:** {parallel_text}",
            f"**Binding:** {binding_text}",
            f"**Usable Headroom:** {usable_text}",
            f"**Safe Rate/hr:** {rate_text}",
        ]
        if margin_num is not None and ceiling_num is not None:
            summary_parts.append(
                f"**Margin:** {_fmt_pct(margin_num, fallback='-')}"
                f" (ceiling {_fmt_pct(ceiling_num, fallback='-')})"
            )

    summary_line = " | ".join(summary_parts)
    skipped_note = _format_skipped_note(expired_count, unusable_count, is_zh=is_zh)

    if not valid_rows:
        empty_note = (
            "暂无活跃的官方配额窗口可用于批处理预算评估。"
            if is_zh
            else "No active official quota windows available for batch budgeting."
        )
        lines = [title, "", summary_line, "", empty_note]
        if skipped_note:
            lines.extend(["", skipped_note])
        return "\n".join(lines)

    header = (
        "| 窗口 | 已用 | 可用余量 | 安全速率/小时 | 预计结束 | 风险 | 结论 |"
        if is_zh
        else "| Window | Used | Usable | Safe Rate/hr | Projected | Risk | Verdict |"
    )
    separator = "| --- | --- | --- | --- | --- | --- | --- |"
    lines = [title, "", summary_line, "", header, separator]

    for item in valid_rows:
        label_src = item.get("label") or item.get("window") or item.get("window_key")
        label = _md_cell(label_src, fallback="-")
        used_cell = _fmt_pct(item.get("used_pct"), fallback="-")
        usable_cell = _fmt_pct(item.get("usable_headroom_pct"), fallback="-")
        rate_cell = _fmt_rate(item.get("safe_hourly_budget_pct"), fallback="-")
        proj_cell = _fmt_pct(item.get("projected_end_pct"), fallback="-")
        risk_key = _safe_budget_enum(item.get("risk_level"), _BATCH_VALID_RISK_LEVELS)
        risk_text = (
            _STATUS_LABELS_ZH.get(risk_key, _STATUS_LABELS_ZH["unknown"])
            if is_zh
            else risk_key
        )
        win_verdict_key = _safe_budget_enum(item.get("verdict"), _BATCH_VALID_VERDICTS)
        win_verdict_text = (
            _BATCH_VERDICT_LABELS_ZH.get(win_verdict_key, _BATCH_VERDICT_LABELS_ZH["unknown"])
            if is_zh
            else win_verdict_key
        )
        lines.append(
            f"| {label} | {used_cell} | {usable_cell} | {rate_cell} "
            f"| {proj_cell} | {risk_text} | {win_verdict_text} |"
        )

    if skipped_note:
        lines.extend(["", skipped_note])

    return "\n".join(lines)
