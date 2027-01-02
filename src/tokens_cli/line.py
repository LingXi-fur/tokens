"""Fast one-line spend summary for shell prompts, tmux, and Claude Code statusLine.

Keep top-level imports minimal: ``tokens line`` runs on every prompt refresh and
must stay fast (target median well under 150 ms including Python startup).
Server-side snapshot summarization lazy-imports ``dashboard_wire``, ``decimal``,
``outcomes``, and ``zoneinfo`` only when ``tokens serve`` handles ``/api/line``.
"""
import http.client
import io
import json
import math
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

from . import lang as lang_module

DEFAULT_PORT = 8765
DEFAULT_TIMEOUT = 0.3
STDIN_TIMEOUT = 0.05
STALE_SECONDS = 30 * 60
MAX_RESPONSE_BYTES = 64 * 1024
MAX_STDIN_BYTES = 64 * 1024
SESSION_ID_MAX_LEN = 128
_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}\Z")
PLACEHOLDER = "tokens: —"
WARN_ENV = "TOKENS_LINE_WARN_USD"
CLAUDE_QUOTA_CACHE_NAME = "claude-quota-v1.json"
CLAUDE_QUOTA_CACHE_SCHEMA = 1
BUDGET_CONFIG_NAME = "budget-v1.json"
BUDGET_SCHEMA = 1
DEFAULT_BUDGET_WARN_PERCENT = 80
MAX_BUDGET_USD = 1_000_000_000.0
_CLAUDE_RATE_LIMIT_WINDOWS = ("five_hour", "seven_day")
FORMAT_FIELDS = frozenset({
    "cost", "session_cost", "tokens", "top", "top_share", "delta", "age", "unpriced",
    "quota", "budget",
})
UNPRICED_MIN_SHARE = 0.05
CLAUDE_QUOTA_WARN_PERCENT = 80.0
SHORT_SOURCE_LABELS = {
    "claude": "Claude",
    "gemini": "Gemini",
    "codex": "Codex",
    "opencode": "OpenCode",
    "antigravity": "Antigravity",
    "cline": "Cline",
    "pi": "Pi",
    "qwen": "Qwen",
    "ccr": "CCR",
}
_COST_COMPONENTS = ("input", "output", "cache_read", "cache_write", "thoughts")
_BASELINE_MIN_DAYS = 3
_DELTA_FLOOR_SHARE = 0.01


# ---------------------------------------------------------------------------
# Server-side snapshot summarization (called by LiveDashboard.line())
# ---------------------------------------------------------------------------

def empty_summary():
    """Shape returned by /api/line before the first snapshot is ready."""
    return {
        "has_snapshot": False,
        "day": None,
        "timezone": None,
        "cost_usd": None,
        "tokens": 0,
        "top_source": None,
        "top_source_label": None,
        "top_share": None,
        "unpriced_share": None,
        "delta_pct": None,
        "baseline_days": 0,
        "generated_at": None,
        "budget": None,
    }


def _valid_iso_day(value):
    if not isinstance(value, str) or len(value) != 10:
        return False
    from datetime import date
    try:
        return date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


def _load_tz(tz_name):
    if not isinstance(tz_name, str) or not tz_name:
        return None
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
    try:
        return ZoneInfo(tz_name)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return None


def _parse_iso_dt(value):
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed


def _parse_generated_clock(generated):
    if not isinstance(generated, str) or len(generated) < 16:
        return None
    tail = generated[11:16]
    if len(tail) != 5 or tail[2] != ":":
        return None
    try:
        hour = int(tail[:2])
        minute = int(tail[3:5])
    except ValueError:
        return None
    if 0 <= hour <= 23 and 0 <= minute <= 59:
        return hour, minute
    return None


def _resolve_generated_at(generated, tz_name, checked_at=None):
    tz = _load_tz(tz_name)
    if checked_at:
        parsed = _parse_iso_dt(checked_at)
        if parsed is not None:
            if tz is not None:
                parsed = parsed.astimezone(tz)
            return parsed.isoformat(timespec="seconds")
    if isinstance(generated, str) and generated.strip():
        text = generated.strip()
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            parsed = None
        if parsed is not None:
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=tz or timezone.utc)
            elif tz is not None:
                parsed = parsed.astimezone(tz)
            return parsed.isoformat(timespec="seconds")
    return None


def _short_source_label(source, source_labels=None):
    if not isinstance(source, str) or not source:
        return None
    if source in SHORT_SOURCE_LABELS:
        return SHORT_SOURCE_LABELS[source]
    if isinstance(source_labels, dict):
        label = source_labels.get(source)
        if isinstance(label, str) and label:
            return label
    return source


def _valid_hourly(values):
    if not isinstance(values, list) or len(values) < 24:
        return None
    out = []
    for item in values[:24]:
        if isinstance(item, bool) or not isinstance(item, (int, float)):
            return None
        if not math.isfinite(item):
            return None
        out.append(float(item) if item > 0 else 0.0)
    return out


def _price_cost_row(model_entry, parts, uncertain, part_indices, rates_table, decimal_cls):
    """Return Decimal USD for one cost row, or None when the row is unpriced."""
    from collections.abc import Mapping

    if uncertain is True or model_entry.get("hidden"):
        return None
    if not isinstance(parts, list) or not isinstance(rates_table, Mapping):
        return None
    from . import outcomes

    rates = outcomes._record_rates(model_entry, rates_table)
    if rates is None or len(rates) != len(_COST_COMPONENTS):
        return None
    row_cost = decimal_cls(0)
    for comp_idx, pos in enumerate(part_indices):
        val = parts[pos] if 0 <= pos < len(parts) else 0
        if isinstance(val, bool) or not isinstance(val, int) or val < 0:
            return None
        if val > 0:
            rate = rates[comp_idx]
            if rate is None:
                return None
            row_cost += decimal_cls(val) * rate
    return row_cost / decimal_cls(1_000_000)


def _compute_cost_and_sources(payload, today):
    from decimal import Decimal
    from . import outcomes

    cost = payload.get("cost")
    source_costs = {}
    source_tokens = {}
    total_cost = Decimal(0)
    priced_rows = 0
    unpriced_rows = 0
    priced_tokens = 0
    unpriced_tokens = 0
    month_prefix = f"{today[:7]}-" if _valid_iso_day(today) else None
    month_cost = Decimal(0)
    month_priced_rows = 0
    month_unpriced_rows = 0

    if (isinstance(cost, dict) and cost.get("schema") == 1
            and isinstance(cost.get("components"), list)
            and isinstance(cost.get("models"), list)
            and isinstance(cost.get("rows"), list)):
        components = cost["components"]
        part_indices = [
            components.index(name) if name in components else -1
            for name in _COST_COMPONENTS
        ]
        models = cost["models"]
        include_overrides = payload.get("anonymized") is not True
        try:
            rates_table = outcomes._reference_rates(include_overrides=include_overrides)
        except TypeError:
            rates_table = outcomes._reference_rates()
        for row in cost["rows"]:
            if not isinstance(row, list) or len(row) < 6:
                continue
            row_day, idx, parts, reported, _calls, uncertain = (
                row[0], row[1], row[2], row[3], row[4], row[5],
            )
            is_today = (row_day == today)
            is_month = bool(
                month_prefix
                and isinstance(row_day, str)
                and row_day.startswith(month_prefix)
                and row_day <= today
            )
            if not is_today and not is_month:
                continue
            if isinstance(idx, bool) or not isinstance(idx, int) or idx < 0 or idx >= len(models):
                continue
            model_entry = models[idx]
            if not isinstance(model_entry, dict):
                continue
            source = model_entry.get("source")
            model_name = model_entry.get("model")
            if not isinstance(source, str) or not source or not isinstance(model_name, str):
                continue
            row_tokens = (
                reported
                if not isinstance(reported, bool) and isinstance(reported, int) and reported > 0
                else 0
            )
            if is_today and row_tokens > 0:
                source_tokens[source] = source_tokens.get(source, 0) + row_tokens
            row_usd = _price_cost_row(
                model_entry, parts, uncertain, part_indices, rates_table, Decimal,
            )
            if row_usd is None:
                if is_month:
                    month_unpriced_rows += 1
                if is_today:
                    unpriced_rows += 1
                    unpriced_tokens += row_tokens
                continue
            if is_month:
                month_cost += row_usd
                month_priced_rows += 1
            if is_today:
                total_cost += row_usd
                source_costs[source] = source_costs.get(source, Decimal(0)) + row_usd
                priced_rows += 1
                priced_tokens += row_tokens

    if not source_tokens:
        for entry in payload.get("achievement_daily") or ():
            if isinstance(entry, dict) and entry.get("day") == today:
                sources_map = entry.get("sources")
                if isinstance(sources_map, dict):
                    for src, val in sources_map.items():
                        if isinstance(src, str) and not isinstance(val, bool) and isinstance(val, int) and val > 0:
                            source_tokens[src] = source_tokens.get(src, 0) + val
                break

    if priced_rows > 0:
        cost_usd = round(float(total_cost), 6)
    elif unpriced_rows > 0:
        cost_usd = None
    else:
        cost_usd = 0.0

    if month_priced_rows > 0:
        month_cost_usd = round(float(month_cost), 6)
    elif month_unpriced_rows > 0:
        month_cost_usd = None
    else:
        month_cost_usd = 0.0

    total_cost_tokens = priced_tokens + unpriced_tokens
    unpriced_share = (
        round(unpriced_tokens / total_cost_tokens, 4)
        if total_cost_tokens > 0 else None
    )

    top_source = None
    # A tiny unpriced fraction must not be confused with complete coverage.
    if unpriced_tokens and unpriced_share == 0:
        unpriced_share = unpriced_tokens / total_cost_tokens

    top_share = None
    priced_sources = [(src, val) for src, val in source_costs.items() if val > 0]
    if priced_sources and total_cost > 0:
        priced_sources.sort(key=lambda item: (-item[1], item[0]))
        top_source = priced_sources[0][0]
        top_share = round(float(priced_sources[0][1] / total_cost), 4)
    elif source_tokens:
        tok_sources = [(src, val) for src, val in source_tokens.items() if val > 0]
        if tok_sources:
            tok_total = sum(val for _, val in tok_sources)
            tok_sources.sort(key=lambda item: (-item[1], item[0]))
            top_source = tok_sources[0][0]
            top_share = round(tok_sources[0][1] / tok_total, 4)

    return cost_usd, top_source, top_share, unpriced_share, month_cost_usd


def _compute_today_cost_and_sources(payload, today):
    cost_usd, top_source, top_share, unpriced_share, _month_cost_usd = (
        _compute_cost_and_sources(payload, today)
    )
    return cost_usd, top_source, top_share, unpriced_share


def _compute_baseline_delta(payload, today, today_tokens, clock):
    """Compare today's cumulative tokens against the 7-day same-clock-time average."""
    from datetime import date, timedelta

    if not _valid_iso_day(today) or clock is None:
        return None, 0
    hour, minute = clock
    range_info = payload.get("range") if isinstance(payload.get("range"), dict) else {}
    since = range_info.get("since") if _valid_iso_day(range_info.get("since")) else None
    until = range_info.get("until") if _valid_iso_day(range_info.get("until")) else None
    if until and today > until:
        return None, 0

    day_totals = {}
    earliest_row_day = None
    for row in payload.get("day") or ():
        if isinstance(row, dict) and _valid_iso_day(row.get("period")):
            period = row["period"]
            val = row.get("total")
            if not isinstance(val, bool) and isinstance(val, (int, float)) and val > 0:
                day_totals[period] = int(val)
            else:
                day_totals[period] = 0
            if earliest_row_day is None or period < earliest_row_day:
                earliest_row_day = period

    snapshot = payload.get("snapshot") if isinstance(payload.get("snapshot"), dict) else {}
    coverage = snapshot.get("coverage") if isinstance(snapshot.get("coverage"), dict) else {}
    first_day = coverage.get("first_day") if _valid_iso_day(coverage.get("first_day")) else earliest_row_day
    if since and first_day:
        effective_start = max(since, first_day)
    else:
        effective_start = first_day or since
    if not effective_start:
        return None, 0

    day_details = payload.get("day_details") if isinstance(payload.get("day_details"), dict) else {}
    today_date = date.fromisoformat(today)
    baseline_cutoffs = []
    for offset in range(1, 8):
        past_day = (today_date - timedelta(days=offset)).isoformat()
        if past_day < effective_start:
            break
        detail = day_details.get(past_day)
        hours = _valid_hourly(detail.get("hourly")) if isinstance(detail, dict) else None
        if hours is None:
            if day_totals.get(past_day, 0) > 0:
                continue  # Records exist without hourly timestamps; never fabricate 0.
            hours = [0.0] * 24
        cutoff = sum(hours[:hour]) + hours[hour] * (minute / 60.0)
        baseline_cutoffs.append(cutoff)

    baseline_days = len(baseline_cutoffs)
    if baseline_days < _BASELINE_MIN_DAYS:
        return None, baseline_days

    today_detail = day_details.get(today)
    today_hours = _valid_hourly(today_detail.get("hourly")) if isinstance(today_detail, dict) else None
    if today_hours is not None:
        today_cum = sum(today_hours)
    elif today_tokens == 0:
        today_cum = 0.0
    else:
        return None, baseline_days

    baseline_avg = sum(baseline_cutoffs) / baseline_days
    if baseline_avg <= 0.0:
        return None, baseline_days
    if today_cum > 0.0 and baseline_avg <= today_cum * _DELTA_FLOOR_SHARE:
        return None, baseline_days
    delta_pct = round((today_cum - baseline_avg) / baseline_avg * 100.0, 1)
    return delta_pct, baseline_days


def summarize_snapshot(payload, checked_at=None):
    """Derive the tiny /api/line JSON object from a decoded dashboard payload."""
    if not isinstance(payload, dict):
        return empty_summary()

    snapshot = payload.get("snapshot") if isinstance(payload.get("snapshot"), dict) else {}
    tz_name = snapshot.get("timezone") if isinstance(snapshot.get("timezone"), str) else None
    raw_day = payload.get("calendar_day")
    if not _valid_iso_day(raw_day):
        gen = payload.get("generated")
        raw_day = gen[:10] if isinstance(gen, str) and _valid_iso_day(gen[:10]) else None

    today_tokens = 0
    if raw_day:
        for row in payload.get("day") or ():
            if isinstance(row, dict) and row.get("period") == raw_day:
                val = row.get("total")
                if not isinstance(val, bool) and isinstance(val, int) and val >= 0:
                    today_tokens = val
                break

    cost_usd, top_source, top_share, unpriced_share, month_cost_usd = (
        _compute_cost_and_sources(payload, raw_day)
        if raw_day else (0.0, None, None, None, 0.0)
    )
    top_source_label = _short_source_label(top_source, payload.get("source_labels"))
    clock = _parse_generated_clock(payload.get("generated"))
    delta_pct, baseline_days = _compute_baseline_delta(payload, raw_day, today_tokens, clock)
    generated_at = _resolve_generated_at(payload.get("generated"), tz_name, checked_at=checked_at)

    return {
        "has_snapshot": True,
        "day": raw_day,
        "timezone": tz_name,
        "cost_usd": cost_usd,
        "month_cost_usd": month_cost_usd,
        "tokens": today_tokens,
        "top_source": top_source,
        "top_source_label": top_source_label,
        "top_share": top_share,
        "unpriced_share": unpriced_share,
        "delta_pct": delta_pct,
        "baseline_days": baseline_days,
        "generated_at": generated_at,
        "budget": None,
    }


def summarize_wire(wire, checked_at=None):
    """Decode an in-memory dashboard wire and summarize it for /api/line."""
    from . import dashboard_wire
    payload = dashboard_wire.decode_payload(wire)
    return summarize_snapshot(payload, checked_at=checked_at)


def validate_session_id(value):
    """Allow only [A-Za-z0-9._-] up to 128 chars; reject dot-only and all else."""
    if not isinstance(value, str) or value in (".", ".."):
        return None
    if _SESSION_ID_RE.fullmatch(value) is None:
        return None
    return value


def summarize_session_costs(records, *, since=None, until=None, anonymize=False):
    """Build an in-memory session_id -> {cost_usd, tokens} index from scan records.

    Runs inside ``LiveDashboard.refresh()`` on records already in memory; never
    persisted to ``live_snapshot`` and disabled when ``anonymize=True``.
    """
    if anonymize or not records:
        return {}
    from decimal import Decimal
    from . import outcomes, readers

    rates_table = outcomes._reference_rates()
    acc = {}  # sid -> [Decimal_cost, priced_rows, unpriced_rows, tokens]
    for record in records:
        if not isinstance(record, dict):
            continue
        day = record.get("date")
        if since and (not isinstance(day, str) or day < since):
            continue
        if until and (not isinstance(day, str) or day > until):
            continue
        sid = validate_session_id(record.get("session"))
        if sid is None:
            continue
        entry = acc.get(sid)
        if entry is None:
            entry = [Decimal(0), 0, 0, 0]
            acc[sid] = entry
        raw_total = record.get("total")
        if not isinstance(raw_total, bool) and isinstance(raw_total, int) and raw_total > 0:
            entry[3] += raw_total

        parts, uncertain = readers.billing_view(record)
        rates = outcomes._record_rates(record, rates_table)
        if uncertain or rates is None or len(rates) != len(_COST_COMPONENTS):
            entry[2] += 1
            continue
        row_cost = Decimal(0)
        priceable = True
        for val, rate in zip(parts, rates):
            if isinstance(val, bool) or not isinstance(val, int) or val < 0:
                priceable = False
                break
            if val > 0:
                if rate is None:
                    priceable = False
                    break
                row_cost += Decimal(val) * rate
        if not priceable:
            entry[2] += 1
            continue
        entry[0] += row_cost / Decimal(1_000_000)
        entry[1] += 1

    result = {}
    for sid, (total_cost, priced_rows, unpriced_rows, tokens) in acc.items():
        if priced_rows > 0:
            cost_usd = round(float(total_cost), 6)
        elif unpriced_rows > 0:
            cost_usd = None
        else:
            cost_usd = 0.0
        result[sid] = {"cost_usd": cost_usd, "tokens": tokens}
    return result


def with_checked_at(summary, checked_at):
    """Return a shallow copy of a cached summary updated with checked_at."""
    result = dict(summary)
    if checked_at:
        updated = _resolve_generated_at(None, result.get("timezone"), checked_at=checked_at)
        if updated:
            result["generated_at"] = updated
    return result


# ---------------------------------------------------------------------------
# Client-side stdin session reader, HTTP fetch & formatting (stdlib only)
# ---------------------------------------------------------------------------

def _parse_reset_epoch(value):
    """Accept Unix epoch seconds or ISO-8601 timestamps; return float seconds or None."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        if not math.isfinite(value) or value < 0:
            return None
        return float(value)
    if isinstance(value, str):
        parsed = _parse_iso_dt(value)
        if parsed is None:
            return None
        ts = parsed.timestamp()
        if not math.isfinite(ts) or ts < 0:
            return None
        return ts
    return None


def _parse_rate_limits(raw_limits):
    """Extract only percentage and reset timestamp for Claude official windows."""
    if not isinstance(raw_limits, dict):
        return None
    windows = {}
    for name in _CLAUDE_RATE_LIMIT_WINDOWS:
        block = raw_limits.get(name)
        if not isinstance(block, dict):
            continue
        used = _finite_number(block.get("used_percentage"))
        if used is None or used > 100.0:
            continue
        raw_reset = block.get("resets_at")
        if raw_reset is None:
            resets_at = None
        else:
            resets_at = _parse_reset_epoch(raw_reset)
            if resets_at is None:
                continue
        windows[name] = {
            "used_percentage": used,
            "resets_at": resets_at,
        }
    return windows or None


def _default_cache_dir():
    """Return the tokens cache directory without importing heavy modules."""
    cfg = sys.modules.get("tokens_cli.config")
    if cfg is not None:
        configured = getattr(cfg, "CACHE_DIR", None)
        if isinstance(configured, str) and configured:
            return configured
    home = os.path.expanduser("~")
    if sys.platform == "win32":
        root = os.environ.get("LOCALAPPDATA") or os.path.join(home, "AppData", "Local")
    elif sys.platform == "darwin":
        root = os.path.join(home, "Library", "Caches")
    else:
        root = os.environ.get("XDG_CACHE_HOME") or os.path.join(home, ".cache")
    return os.path.join(root, "ai-cli-tokens")


def claude_quota_cache_path(cache_dir=None):
    directory = cache_dir if isinstance(cache_dir, str) and cache_dir else _default_cache_dir()
    return os.path.join(directory, CLAUDE_QUOTA_CACHE_NAME)


def save_claude_quota_cache(rate_limits, *, observed_at=None, cache_dir=None):
    """Atomically persist Claude statusLine rate_limits with mode 0600.

    Stores only schema version, sampling timestamp, used percentage, and reset
    timestamp — never session IDs, transcript paths, cwd, or message bodies.
    Silently ignores I/O failures so statusLine rendering never breaks.
    """
    windows = _parse_rate_limits(rate_limits)
    if not windows:
        return False
    sampled = _finite_number(observed_at)
    if sampled is None:
        sampled = time.time()
    payload_windows = {}
    for name, item in windows.items():
        payload_windows[name] = {
            "used_percentage": item["used_percentage"],
            "resets_at": item["resets_at"],
            "observed_at": sampled,
        }
    payload = {
        "v": CLAUDE_QUOTA_CACHE_SCHEMA,
        "observed_at": sampled,
        "windows": payload_windows,
    }
    target = claude_quota_cache_path(cache_dir=cache_dir)
    directory = os.path.dirname(target)
    temporary = None
    try:
        os.makedirs(directory, exist_ok=True)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        for attempt in range(8):
            candidate = os.path.join(
                directory,
                f".claude-quota-{os.getpid()}-{time.time_ns()}-{attempt}.tmp",
            )
            try:
                fd = os.open(candidate, flags, 0o600)
                temporary = candidate
                break
            except FileExistsError:
                continue
        if temporary is None:
            return False
        data = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
        except BaseException:
            try:
                os.unlink(temporary)
            except OSError:
                pass
            raise
        if os.name == "posix":
            os.chmod(temporary, 0o600)
        os.replace(temporary, target)
        return True
    except OSError:
        if temporary:
            try:
                os.unlink(temporary)
            except OSError:
                pass
        return False


def _stdin_claude_quota_cache(rate_limits, now_dt):
    """Wrap stdin rate_limits in the same shape as claude-quota-v1.json."""
    if not isinstance(rate_limits, dict):
        return None
    observed = now_dt.timestamp()
    windows = {}
    for name in _CLAUDE_RATE_LIMIT_WINDOWS:
        block = rate_limits.get(name)
        if not isinstance(block, dict):
            continue
        windows[name] = {
            "used_percentage": block.get("used_percentage"),
            "resets_at": block.get("resets_at"),
            "observed_at": observed,
        }
    if not windows:
        return None
    return {"observed_at": observed, "windows": windows}


def budget_config_path(cache_dir=None):
    directory = cache_dir if isinstance(cache_dir, str) and cache_dir else _default_cache_dir()
    return os.path.join(directory, BUDGET_CONFIG_NAME)


def load_budget_config(cache_dir=None):
    """Lightweight read-only load of ``budget-v1.json`` (no heavy imports)."""
    path = budget_config_path(cache_dir=cache_dir)
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError, RecursionError):
        return None
    if not isinstance(data, dict) or data.get("schema") != BUDGET_SCHEMA:
        return None

    def _pos_usd(val):
        if val is None:
            return None
        num = _finite_number(val)
        if num is None or num <= 0.0 or num > MAX_BUDGET_USD:
            return False
        return num

    monthly = _pos_usd(data.get("monthly_usd"))
    daily = _pos_usd(data.get("daily_usd"))
    if monthly is False or daily is False:
        return None
    if monthly is None and daily is None:
        return None
    raw_warn = data.get("warn_percent", DEFAULT_BUDGET_WARN_PERCENT)
    if isinstance(raw_warn, bool) or not isinstance(raw_warn, int) or not (1 <= raw_warn <= 100):
        return None
    return {
        "monthly_usd": monthly,
        "daily_usd": daily,
        "warn_percent": raw_warn,
    }


def compute_line_budget(summary, *, cache_dir=None):
    """Build the ``/api/line`` ``budget`` dict from an in-memory summary and config."""
    if not isinstance(summary, dict) or not summary.get("has_snapshot"):
        return None
    cfg = load_budget_config(cache_dir=cache_dir)
    if cfg is None:
        return None
    monthly_usd = cfg["monthly_usd"]
    daily_usd = cfg["daily_usd"]
    warn_percent = cfg["warn_percent"]
    today_spent = _finite_number(summary.get("cost_usd"))
    month_spent = _finite_number(summary.get("month_cost_usd"))
    month_percent = (
        round(month_spent / monthly_usd * 100.0, 1)
        if (monthly_usd is not None and month_spent is not None)
        else None
    )
    daily_percent = (
        round(today_spent / daily_usd * 100.0, 1)
        if (daily_usd is not None and today_spent is not None)
        else None
    )
    warn = bool(
        (month_percent is not None and month_percent >= warn_percent)
        or (daily_percent is not None and daily_percent >= warn_percent)
    )
    return {
        "monthly_usd": monthly_usd,
        "month_spent_usd": month_spent,
        "month_percent": month_percent,
        "daily_usd": daily_usd,
        "today_spent_usd": today_spent,
        "daily_percent": daily_percent,
        "warn_percent": warn_percent,
        "warn": warn,
    }


def _format_budget_limit(amount):
    if amount == int(amount):
        return f"${int(amount):,}"
    return f"${amount:,.2f}"


def format_budget(budget_data):
    """Render ``{budget}`` placeholder text, or ``""`` when no budget is configured."""
    if not isinstance(budget_data, dict):
        return ""
    monthly_limit = _finite_number(budget_data.get("monthly_usd"))
    daily_limit = _finite_number(budget_data.get("daily_usd"))
    if monthly_limit is not None and monthly_limit > 0:
        spent = _finite_number(budget_data.get("month_spent_usd"))
        limit = monthly_limit
        pct = _finite_number(budget_data.get("month_percent"))
        if pct is None and spent is not None:
            pct = spent / limit * 100.0
    elif daily_limit is not None and daily_limit > 0:
        spent = _finite_number(budget_data.get("today_spent_usd"))
        limit = daily_limit
        pct = _finite_number(budget_data.get("daily_percent"))
        if pct is None and spent is not None:
            pct = spent / limit * 100.0
    else:
        return ""
    text = f"{_format_cost(spent)}/{_format_budget_limit(limit)}"
    if pct is not None:
        text = f"{text} ({round(pct)}%)"
    if budget_data.get("warn"):
        text = f"⚠ {text}"
    return text


def format_claude_quota(rate_limits=None, *, now=None, cache_dir=None):
    """Render official Claude quota percentages for ``{quota}``, or ``""``.

    Uses this stdin payload when present, otherwise the small on-disk cache.
    Freshness/expiry is delegated to quota_official.summarize_claude_official()
    so ``tokens line`` and ``tokens quota`` cannot disagree.
    """
    from . import quota_official

    now_dt = now or datetime.now(timezone.utc)
    if now_dt.tzinfo is None:
        now_dt = now_dt.replace(tzinfo=timezone.utc)
    if isinstance(rate_limits, dict):
        cache = _stdin_claude_quota_cache(rate_limits, now_dt)
    else:
        cache = quota_official.load_claude_official_cache(
            claude_quota_cache_path(cache_dir=cache_dir))
    if not cache:
        return ""
    windows = quota_official.summarize_claude_official(cache, now_dt)
    current = {
        window.get("window_key"): window.get("used_percent")
        for window in windows
        if window.get("status") == "current" and window.get("used_percent") is not None
    }
    parts = []
    high = False
    for key, label in (("five_hour", "5h"), ("seven_day", "7d")):
        used = current.get(key)
        if used is None:
            continue
        if used >= CLAUDE_QUOTA_WARN_PERCENT:
            high = True
        parts.append(f"{label} {round(used)}%")
    if not parts:
        return ""
    text = " · ".join(parts)
    return f"⚠ {text}" if high else text


def parse_stdin_session(raw):
    """Extract only validated ``session_id``, ``cost.total_cost_usd``, and ``rate_limits``.

    Follows Claude Code's official statusLine stdin schema:
    https://code.claude.com/docs/en/statusline
    Never reads or retains ``transcript_path`` or any filesystem path.
    """
    if isinstance(raw, bytes):
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            return None
    elif isinstance(raw, str):
        text = raw
    else:
        return None
    if not text or not text.strip():
        return None
    try:
        obj = json.loads(text)
    except (json.JSONDecodeError, ValueError):
        return None
    if not isinstance(obj, dict):
        return None

    session_id = validate_session_id(obj.get("session_id"))
    cost_usd = None
    cost_block = obj.get("cost")
    if isinstance(cost_block, dict):
        cost_usd = _finite_number(cost_block.get("total_cost_usd"))
    rate_limits = _parse_rate_limits(obj.get("rate_limits"))

    if session_id is None and cost_usd is None and rate_limits is None:
        return None
    result = {"session_id": session_id, "cost_usd": cost_usd}
    if rate_limits is not None:
        result["rate_limits"] = rate_limits
    return result


def read_stdin_session(stream=None, *, timeout=STDIN_TIMEOUT):
    """Read Claude Code statusLine JSON from stdin within a strict timeout.

    Gives up immediately if stdin is a TTY, empty, exceeds ``MAX_STDIN_BYTES``,
    returns invalid JSON, or delivers no data within ``timeout`` (default 50ms).
    Never raises and never blocks a shell prompt or status bar.
    """
    stream = sys.stdin if stream is None else stream
    if stream is None:
        return None
    try:
        if stream.isatty():
            return None
    except (AttributeError, OSError, ValueError):
        pass

    fd = None
    try:
        fd = stream.fileno()
    except (AttributeError, OSError, io.UnsupportedOperation, ValueError):
        fd = None

    if fd is None:
        try:
            raw = stream.read(MAX_STDIN_BYTES + 1)
        except (OSError, ValueError):
            return None
        if not raw:
            return None
        if isinstance(raw, str):
            raw_bytes = raw.encode("utf-8", errors="ignore")
        elif isinstance(raw, bytes):
            raw_bytes = raw
        else:
            return None
        if len(raw_bytes) > MAX_STDIN_BYTES:
            return None
        return parse_stdin_session(raw_bytes)

    if os.name == "nt":
        # Windows select() accepts sockets only. Never issue a blocking read
        # on a pipe before checking how many bytes the writer has supplied.
        import _winapi
        import msvcrt
        import stat
        try:
            mode = os.fstat(fd).st_mode
            if stat.S_ISREG(mode):
                raw = os.read(fd, MAX_STDIN_BYTES + 1)
                return parse_stdin_session(raw) if len(raw) <= MAX_STDIN_BYTES else None
            if not stat.S_ISFIFO(mode):
                return None
            handle = msvcrt.get_osfhandle(fd)
        except (OSError, ValueError):
            return None
    else:
        import select

    deadline = time.monotonic() + max(0.001, float(timeout))
    chunks = []
    total = 0
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        size = min(8192, MAX_STDIN_BYTES - total + 1)
        try:
            if os.name == "nt":
                try:
                    available = _winapi.PeekNamedPipe(handle)[0]
                except BrokenPipeError:
                    break  # Writer closed after the last chunk.
                if not available:
                    time.sleep(min(0.005, remaining))
                    continue
                size = min(size, available)
            else:
                ready, _, _ = select.select([fd], [], [], remaining)
                if not ready:
                    break
            chunk = os.read(fd, size)
        except InterruptedError:
            continue
        except BlockingIOError:
            continue
        except (OSError, ValueError):
            return None
        if not chunk:
            break
        total += len(chunk)
        if total > MAX_STDIN_BYTES:
            return None
        chunks.append(chunk)

    if not chunks:
        return None
    return parse_stdin_session(b"".join(chunks))


def _set_response_timeout(response, remaining):
    fp = getattr(response, "fp", None)
    raw = getattr(fp, "raw", None)
    sock = getattr(raw, "_sock", None)
    if sock is not None and hasattr(sock, "settimeout"):
        sock.settimeout(max(0.001, remaining))


def fetch_line(port=DEFAULT_PORT, timeout=DEFAULT_TIMEOUT, host="127.0.0.1",
               session_id=None):
    """Fetch /api/line from loopback tokens serve within a strict total timeout.

    Never raises and never falls back to scanning local logs.
    Returns ``(data_dict, None)`` on success, or ``(None, error_code)`` on failure.
    """
    deadline = time.monotonic() + max(0.001, float(timeout))
    url = f"http://{host}:{port}/api/line"
    valid_sid = validate_session_id(session_id) if session_id is not None else None
    if valid_sid is not None:
        url = f"{url}?session={urllib.parse.quote(valid_sid, safe='')}"
    request = urllib.request.Request(url, headers={"Accept": "application/json"})
    # Bypass system and environment HTTP proxies for loopback.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return None, "timeout"
        with opener.open(request, timeout=remaining) as response:
            status = getattr(response, "status", None)
            if status is None:
                status = response.getcode()
            if status != 200:
                return None, f"http_{status}"
            chunks = []
            total = 0
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None, "timeout"
                _set_response_timeout(response, remaining)
                chunk = response.read(min(8192, MAX_RESPONSE_BYTES - total + 1))
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_RESPONSE_BYTES:
                    return None, "response_too_large"
                chunks.append(chunk)
    except urllib.error.HTTPError as exc:
        return None, f"http_{exc.code}"
    except (urllib.error.URLError, http.client.HTTPException, TimeoutError,
            OSError, ValueError):
        # HTTPException covers a non-HTTP reply on the port (BadStatusLine,
        # LineTooLong, IncompleteRead): the status bar gets the placeholder.
        return None, "unavailable"

    try:
        data = json.loads(b"".join(chunks).decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
        return None, "invalid_json"
    if not isinstance(data, dict):
        return None, "invalid_json"
    return data, None


def _finite_number(value, allow_negative=False):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(value):
        return None
    if not allow_negative and value < 0:
        return None
    return float(value)


def _nonneg_int(value):
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return 0
    return value


def _format_cost(cost_usd):
    if cost_usd is None:
        return "—"
    if 0.0 < cost_usd < 0.01:
        return "<$0.01"
    return f"${cost_usd:,.2f}"


def _format_tokens(count):
    if count >= 1_000_000_000:
        return f"{count / 1_000_000_000:.2f}B"
    if count >= 1_000_000:
        return f"{count / 1_000_000:.1f}M"
    if count >= 100_000:
        return f"{count / 1_000:.0f}K"
    if count >= 1_000:
        return f"{count / 1_000:.1f}K"
    return str(count)


def _format_delta(delta_pct):
    if delta_pct is None:
        return "—"
    rounded = int(round(delta_pct))
    if rounded > 0:
        return f"↑{rounded}%"
    if rounded < 0:
        return f"↓{abs(rounded)}%"
    return "0%"


def _format_age(age_seconds):
    if age_seconds is None:
        return "—"
    if age_seconds < 60:
        return f"{age_seconds}s"
    if age_seconds < 3600:
        return f"{age_seconds // 60}m"
    if age_seconds < 86400:
        return f"{age_seconds // 3600}h"
    return f"{age_seconds // 86400}d"


def _parse_warn_threshold(warn_usd=None):
    raw = os.environ.get(WARN_ENV) if warn_usd is None else warn_usd
    if raw is None:
        return None
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        value = float(raw)
    elif isinstance(raw, str):
        text = raw.strip()
        if not text:
            return None
        try:
            value = float(text)
        except ValueError:
            return None
    else:
        return None
    if not math.isfinite(value) or value < 0:
        return None
    return value


def validate_format_template(template):
    """Validate --format placeholders against FORMAT_FIELDS only."""
    out_fields = []
    i = 0
    n = len(template)
    while i < n:
        ch = template[i]
        if ch == "{":
            if i + 1 < n and template[i + 1] == "{":
                i += 2
                continue
            end = template.find("}", i + 1)
            if end == -1:
                raise ValueError("unmatched '{' in --format")
            name = template[i + 1:end]
            if name not in FORMAT_FIELDS:
                allowed = ", ".join(f"{{{k}}}" for k in sorted(FORMAT_FIELDS))
                raise ValueError(f"unknown --format placeholder '{{{name}}}' (allowed: {allowed})")
            out_fields.append(name)
            i = end + 1
        elif ch == "}":
            if i + 1 < n and template[i + 1] == "}":
                i += 2
                continue
            raise ValueError("unmatched '}' in --format")
        else:
            i += 1
    return out_fields


def _render_template(template, values):
    validate_format_template(template)
    parts = []
    i = 0
    n = len(template)
    while i < n:
        ch = template[i]
        if ch == "{":
            if i + 1 < n and template[i + 1] == "{":
                parts.append("{")
                i += 2
                continue
            end = template.find("}", i + 1)
            parts.append(values[template[i + 1:end]])
            i = end + 1
        elif ch == "}":
            parts.append("}")
            i += 2
        else:
            parts.append(ch)
            i += 1
    return "".join(parts)


def format_line(data, *, lang="en", fmt=None, now=None, warn_usd=None,
                quota_rate_limits=None, cache_dir=None):
    """Format an /api/line JSON object into a single status-bar line."""
    if not isinstance(data, dict) or data.get("has_snapshot") is False:
        return PLACEHOLDER

    cost_usd = _finite_number(data.get("cost_usd"))
    session_cost_usd = _finite_number(data.get("session_cost_usd"))
    tokens_val = _nonneg_int(data.get("tokens"))
    top_label = (
        data.get("top_source_label")
        or _short_source_label(data.get("top_source"))
    )
    top_share_val = _finite_number(data.get("top_share"))
    unpriced_share_val = _finite_number(data.get("unpriced_share"))
    if unpriced_share_val is not None and unpriced_share_val > 1.0:
        unpriced_share_val = None
    delta_val = _finite_number(data.get("delta_pct"), allow_negative=True)

    gen_dt = _parse_iso_dt(data.get("generated_at"))
    if gen_dt is not None:
        now_dt = now or datetime.now(timezone.utc)
        if now_dt.tzinfo is None:
            now_dt = now_dt.replace(tzinfo=timezone.utc)
        age_seconds = max(0, int((now_dt - gen_dt).total_seconds()))
    else:
        age_seconds = None
    stale = age_seconds is not None and age_seconds > STALE_SECONDS

    values = {
        "cost": _format_cost(cost_usd),
        "session_cost": _format_cost(session_cost_usd),
        "tokens": _format_tokens(tokens_val),
        "top": str(top_label) if top_label else "—",
        "top_share": f"{round(top_share_val * 100)}%" if top_share_val is not None else "—",
        "delta": _format_delta(delta_val),
        "age": _format_age(age_seconds),
        "unpriced": f"{round(unpriced_share_val * 100)}%" if unpriced_share_val is not None else "—",
        "quota": "",
        "budget": "",
    }

    if fmt is not None:
        fields = validate_format_template(fmt)
        if "quota" in fields:
            values["quota"] = format_claude_quota(
                quota_rate_limits, now=now, cache_dir=cache_dir)
        if "budget" in fields:
            values["budget"] = format_budget(data.get("budget"))
        body = _render_template(fmt, values)
    else:
        if session_cost_usd is not None:
            if lang == "zh":
                segments = [
                    f"本会话 {values['session_cost']}",
                    f"今日 {values['cost']}",
                ]
            else:
                segments = [
                    f"session {values['session_cost']}",
                    f"today {values['cost']}",
                ]
        else:
            today_word = "今日" if lang == "zh" else "today"
            segments = [f"{values['cost']} {today_word}"]
        if top_label:
            if top_share_val is not None:
                segments.append(f"{values['top']} {values['top_share']}")
            else:
                segments.append(values["top"])
        if delta_val is not None:
            segments.append(values["delta"])
        if (cost_usd is not None
                and unpriced_share_val is not None
                and unpriced_share_val >= UNPRICED_MIN_SHARE):
            unpriced_word = "待定价" if lang == "zh" else "unpriced"
            segments.append(f"{values['unpriced']} {unpriced_word}")
        body = " · ".join(segments)

    if stale:
        stale_tag = "·旧" if lang == "zh" else "·stale"
        body = f"{body} {stale_tag}" if body else stale_tag

    threshold = _parse_warn_threshold(warn_usd)
    if threshold is not None and cost_usd is not None and cost_usd > threshold:
        body = f"⚠ {body}" if body else "⚠"

    return " ".join(body.splitlines())


def _parse_port_arg(raw):
    try:
        port = int(raw)
    except ValueError:
        raise ValueError(f"invalid --port value: {raw!r}")
    if port < 0 or port > 65535:
        raise ValueError("--port must be between 0 and 65535")
    return port


_LINE_HELP = {
    "en": (
        "usage: tokens line [--port PORT] [--format TEMPLATE] [--lang {en,zh}] "
        "[--stdin-session] [--json]\n\n"
        "Print a fast one-line today spend summary from the running `tokens serve` snapshot.\n"
        "Times out after 300ms and outputs a placeholder (`tokens: —`) without scanning logs.\n\n"
        "options:\n"
        "  -h, --help         show this help message and exit\n"
        "  --port PORT        live Dashboard loopback port (default: 8765)\n"
        "  --format TEMPLATE  custom template using {cost} {session_cost} {tokens} "
        "{top} {top_share} {delta} {age} {unpriced} {quota} {budget}\n"
        "  --lang {en,zh}     output language (default: TOKENS_LANG or system locale)\n"
        "  --stdin-session    read Claude Code statusLine JSON from stdin (50ms timeout)\n"
        "  --json             print raw JSON from /api/line\n\n"
        "examples:\n"
        "  tokens line\n"
        "  tokens line --json --lang zh\n"
    ),
    "zh": (
        "usage: tokens line [--port PORT] [--format TEMPLATE] [--lang {en,zh}] "
        "[--stdin-session] [--json]\n\n"
        "快速输出今日花费单行摘要，数据来自正在运行的 `tokens serve` 快照。\n"
        "300ms 超时后输出占位符（`tokens: —`），不扫描日志。\n\n"
        "选项：\n"
        "  -h, --help         显示此帮助信息并退出\n"
        "  --port PORT        实时 Dashboard 本机回环端口（默认 8765）\n"
        "  --format TEMPLATE  自定义模板，可用 {cost} {session_cost} {tokens} "
        "{top} {top_share} {delta} {age} {unpriced} {quota} {budget}\n"
        "  --lang {en,zh}     输出语言（默认：TOKENS_LANG 或系统 locale）\n"
        "  --stdin-session    从 stdin 读取 Claude Code statusLine JSON（50ms 超时）\n"
        "  --json             输出 /api/line 的原始 JSON\n\n"
        "示例：\n"
        "  tokens line\n"
        "  tokens line --json --lang zh\n"
    ),
}


def _line_help_text(lang="en"):
    return _LINE_HELP["zh" if lang == "zh" else "en"]


def _parse_line_argv(argv):
    """Lightweight parser for the `tokens line` fast path (avoids importing argparse)."""
    port = DEFAULT_PORT
    fmt = None
    lang_arg = None
    as_json = False
    stdin_session = False
    saw_line = False
    i = 0
    n = len(argv)
    while i < n:
        tok = argv[i]
        if tok in ("-h", "--help"):
            print(_line_help_text(_line_lang_hint(argv)), end="")
            raise SystemExit(0)
        if tok == "--json":
            as_json = True
            i += 1
        elif tok == "--stdin-session":
            stdin_session = True
            i += 1
        elif tok == "--port":
            if i + 1 >= n:
                raise ValueError("--port requires an argument")
            port = _parse_port_arg(argv[i + 1])
            i += 2
        elif tok.startswith("--port="):
            port = _parse_port_arg(tok.split("=", 1)[1])
            i += 1
        elif tok == "--format":
            if i + 1 >= n:
                raise ValueError("--format requires an argument")
            fmt = argv[i + 1]
            i += 2
        elif tok.startswith("--format="):
            fmt = tok.split("=", 1)[1]
            i += 1
        elif tok == "--lang":
            if i + 1 >= n:
                raise ValueError("--lang requires an argument")
            lang_arg = argv[i + 1]
            i += 2
        elif tok.startswith("--lang="):
            lang_arg = tok.split("=", 1)[1]
            i += 1
        elif tok == "line" and not saw_line:
            saw_line = True
            i += 1
        else:
            raise ValueError(f"unrecognized argument for line: {tok}")
    if fmt is not None:
        validate_format_template(fmt)
    resolved_lang = lang_module.resolve_lang(lang_arg)
    return port, fmt, resolved_lang, as_json, stdin_session


def _line_lang_hint(argv):
    value = None
    for i, tok in enumerate(argv):
        if tok == "--lang" and i + 1 < len(argv):
            value = argv[i + 1]
        elif tok.startswith("--lang="):
            value = tok.split("=", 1)[1]
    return "zh" if isinstance(value, str) and value.strip().lower().startswith("zh") else "en"


def _line_error_text(message, lang):
    if lang != "zh":
        return message
    patterns = (
        (r"^unrecognized argument for line: (.+)$", "无法识别的参数：\\1"),
        (r"^--port requires an argument$", "--port 缺少参数值"),
        (r"^--format requires an argument$", "--format 缺少参数值"),
        (r"^--lang requires an argument$", "--lang 缺少参数值"),
        (r"^invalid --port value: (.+)$", "--port 的值 \\1 无效；应为 0 到 65535 之间的整数"),
        (r"^--port must be between 0 and 65535$", "--port 必须在 0 到 65535 之间"),
        (r"^unsupported language: (.+)$", "不支持的语言：\\1"),
        (r"^unmatched '\{' in --format$", "--format 中有未配对的 '{'"),
        (r"^unmatched '\}' in --format$", "--format 中有未配对的 '}'"),
        (r"^unknown --format placeholder '(.+)' \(allowed: (.+)\)$",
         "--format 占位符 '\\1' 未知（可用：\\2）"),
    )
    for pattern, replacement in patterns:
        match = re.match(pattern, message)
        if match:
            return match.expand(replacement)
    return message


def run_cli(argv, *, timeout=DEFAULT_TIMEOUT, stdin=None):
    """Entry point for `tokens line`."""
    try:
        port, fmt, resolved_lang, as_json, stdin_session = _parse_line_argv(argv)
    except ValueError as exc:
        lang = _line_lang_hint(argv)
        prefix = "参数错误：" if lang == "zh" else "error: "
        print(f"tokens line: {prefix}{_line_error_text(str(exc), lang)}", file=sys.stderr)
        raise SystemExit(2)

    session_info = None
    if stdin_session:
        try:
            session_info = read_stdin_session(stdin, timeout=STDIN_TIMEOUT)
        except Exception:  # never crash or block status bar on stdin failures
            session_info = None
        if isinstance(session_info, dict) and session_info.get("rate_limits"):
            try:
                save_claude_quota_cache(session_info["rate_limits"])
            except Exception:
                pass

    claude_cost = (
        session_info.get("cost_usd")
        if isinstance(session_info, dict) else None
    )
    query_sid = (
        session_info.get("session_id")
        if isinstance(session_info, dict) and claude_cost is None
        else None
    )

    try:
        data, error = fetch_line(port=port, timeout=timeout, session_id=query_sid)
    except Exception:  # a status-bar command must never print a traceback
        data, error = None, "unavailable"

    if data is not None and claude_cost is not None:
        data = dict(data)
        data["session_cost_usd"] = claude_cost
        data["session_cost_source"] = "claude_code"

    if as_json:
        if data is not None:
            print(json.dumps(data, ensure_ascii=False, separators=(",", ":")))
        else:
            err_payload = {"has_snapshot": False, "error": error}
            if claude_cost is not None:
                err_payload["session_cost_usd"] = claude_cost
                err_payload["session_cost_source"] = "claude_code"
            print(json.dumps(err_payload, ensure_ascii=False, separators=(",", ":")))
        return 0

    if data is None:
        print(PLACEHOLDER)
        return 0

    quota_rate_limits = (
        session_info.get("rate_limits") if isinstance(session_info, dict) else None
    )
    try:
        text = format_line(
            data, lang=resolved_lang, fmt=fmt,
            quota_rate_limits=quota_rate_limits,
        )
    except (KeyError, TypeError, ValueError, AttributeError):
        text = PLACEHOLDER
    print(text)
    return 0
