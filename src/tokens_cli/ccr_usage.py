"""Read-only Claude Code Router (``ccr``) SQLite WAL usage reader.

STRICT PRIVACY: Only aggregate accounting metadata is read from
``usage_events`` (default ``~/.claude-code-router/app-data/usage.sqlite`` or
``$TOKENS_CCR_DB``).  ``credential_id``, ``request_id`` (used strictly for
in-memory deduplication), ``client``, ``cost_usd``, ``cost_source``, and host
paths are never emitted in output records or diagnostics.

Default mode skips ``path = '/v1/messages'`` to avoid double-counting Claude
Code traffic already logged in ``~/.claude/projects/*.jsonl``.  The exclusion
uses a split range query (``path < ? UNION ALL path > ?``) so SQLite seeks
directly on ``usage_events_path_idx`` instead of scanning the full table.
Set ``include_anthropic=True`` or ``TOKENS_CCR_INCLUDE_ANTHROPIC=1`` to read
all paths.

``input_tokens`` in CCR does NOT include ``cache_read_tokens`` or
``cache_write_tokens`` (matching Claude Code and OpenCode).
"""
from __future__ import annotations

import os
import stat

DEFAULT_REL_PATH = (".claude-code-router", "app-data", "usage.sqlite")
SAFE_DISPLAY_PATH = "~/.claude-code-router/app-data/usage.sqlite"
DISPLAY_PATH_ENV = "$TOKENS_CCR_DB"
DISPLAY_PATH_CUSTOM = "[custom path]"
_SAFE_DISPLAY_PATHS = (SAFE_DISPLAY_PATH, DISPLAY_PATH_ENV, DISPLAY_PATH_CUSTOM)
CCR_STATUS_SCHEMA = "tokens.ccr_status.v1"
ENV_DB = "TOKENS_CCR_DB"
ENV_INCLUDE_ANTHROPIC = "TOKENS_CCR_INCLUDE_ANTHROPIC"
ANTHROPIC_MESSAGES_PATH = "/v1/messages"

BILLING_KEYS = {
    "input": "input_tokens",
    "output": "output_tokens",
    "cache_read": "cache_read_tokens",
    "cache_write": "cache_write_tokens",
}

_REQUIRED_COLUMNS = ("created_at", "model", "input_tokens", "output_tokens")
_TRUTHY_ENV = ("1", "true", "yes", "on")
_MAX_ROWS_DEFAULT = 2_000_000
_DEFAULT_SUMMARY_DAYS = 30
_DEFAULT_MAX_MODELS = 8
_MAX_DISPLAY_INT = 10**18
_MD_REGEXES = None


def __getattr__(name: str):
    """Lazily import heavier stdlib and sibling modules on first use."""
    if name == "config":
        from . import config as mod
        globals()[name] = mod
        return mod
    if name == "readers":
        from . import readers as mod
        globals()[name] = mod
        return mod
    if name == "sqlite3":
        import sqlite3 as mod
        globals()[name] = mod
        return mod
    if name == "datetime":
        import datetime as mod
        globals()[name] = mod
        return mod
    if name == "math":
        import math as mod
        globals()[name] = mod
        return mod
    if name == "re":
        import re as mod
        globals()[name] = mod
        return mod
    if name == "json":
        import json as mod
        globals()[name] = mod
        return mod
    if name == "unicodedata":
        import unicodedata as mod
        globals()[name] = mod
        return mod
    if name == "quote":
        from urllib.parse import quote as mod
        globals()[name] = mod
        return mod
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def _get_lazy(name: str):
    if name in globals():
        return globals()[name]
    return __getattr__(name)


def resolve_default_db(home: str | None = None) -> str:
    """Return the default CCR SQLite path across platforms."""
    base = os.path.expanduser("~") if home is None else os.fspath(home)
    return os.path.normpath(os.path.join(base, *DEFAULT_REL_PATH))


def resolve_db_path(env=None, home: str | None = None) -> str:
    """Resolve effective CCR SQLite path (``TOKENS_CCR_DB`` > default)."""
    env_map = os.environ if env is None else env
    raw = env_map.get(ENV_DB)
    if isinstance(raw, str):
        cleaned = raw.strip()
        if cleaned:
            if "\x00" in cleaned:
                return ""
            expanded = os.path.expanduser(cleaned)
            try:
                if os.path.isdir(expanded):
                    direct = os.path.join(expanded, "usage.sqlite")
                    if os.path.exists(direct):
                        return os.path.normpath(direct)
                    nested = os.path.join(expanded, "app-data", "usage.sqlite")
                    if os.path.exists(nested):
                        return os.path.normpath(nested)
                    return os.path.normpath(direct)
            except (OSError, ValueError):
                return ""
            return os.path.normpath(expanded)
    return resolve_default_db(home=home)


def _get_root() -> str:
    """Return the resolved CCR SQLite path for the active environment."""
    return resolve_db_path()


def _is_safe_regular_file(path: str) -> bool:
    """Return True only when ``path`` is an existing readable regular file.

    Uses ``os.lstat`` so symlinks (including dead links), directories, FIFOs,
    sockets, and device nodes are rejected without opening them.
    """
    if not isinstance(path, str) or not path or "\x00" in path:
        return False
    try:
        st = os.lstat(path)
    except (OSError, ValueError):
        return False
    if not stat.S_ISREG(st.st_mode):
        return False
    try:
        return os.access(path, os.R_OK)
    except (OSError, ValueError):
        return False


def discover(env=None, home: str | None = None) -> list[str]:
    """Discover the CCR SQLite DB if it exists as a readable regular file."""
    candidate = resolve_db_path(env=env, home=home)
    return [candidate] if _is_safe_regular_file(candidate) else []


def wal_signature(path: str) -> str:
    """Return ``'<mtime_ns>|<size>'`` for ``<path>-wal``, or ``'nowal'``."""
    if not isinstance(path, str) or not path or "\x00" in path:
        return "nowal"
    wal_path = path + "-wal"
    try:
        st = os.lstat(wal_path)
    except (OSError, ValueError):
        return "nowal"
    if not stat.S_ISREG(st.st_mode):
        return "nowal"
    return f"{st.st_mtime_ns}|{st.st_size}"


def _should_include_anthropic(include_anthropic: bool | None = None, env=None) -> bool:
    if include_anthropic is not None:
        return bool(include_anthropic)
    env_map = os.environ if env is None else env
    raw = env_map.get(ENV_INCLUDE_ANTHROPIC)
    if isinstance(raw, str):
        return raw.strip().lower() in _TRUTHY_ENV
    return False


def _has_env_override(env=None) -> bool:
    env_map = os.environ if env is None else env
    raw = env_map.get(ENV_DB)
    return isinstance(raw, str) and bool(raw.strip())


def inspect_ccr_store(env=None, home: str | None = None) -> dict:
    """Read-only, privacy-safe diagnostics for the CCR SQLite store.

    Never emits host paths, raw environment values, ``credential_id``, or
    ``request_id``.
    """
    override = _has_env_override(env=env)
    include_anth = _should_include_anthropic(env=env)
    candidate = resolve_db_path(env=env, home=home)

    exists = False
    readable = False
    wal_sig = "nowal"
    wal_exists = False
    status = "missing"

    if isinstance(candidate, str) and candidate and "\x00" not in candidate:
        try:
            st = os.lstat(candidate)
        except (OSError, ValueError):
            st = None
        if st is not None and stat.S_ISREG(st.st_mode):
            exists = True
            try:
                readable = bool(os.access(candidate, os.R_OK))
            except (OSError, ValueError):
                readable = False
            wal_sig = wal_signature(candidate)
            wal_exists = wal_sig != "nowal"
            status = "ok" if readable else "unreadable"

    return {
        "source": "ccr",
        "display_path": SAFE_DISPLAY_PATH,
        "configured_override": override,
        "exists": exists,
        "readable": readable,
        "wal_exists": wal_exists,
        "wal_signature": wal_sig,
        "include_anthropic": include_anth,
        "mode": "all" if include_anth else "non_anthropic",
        "status": status,
    }


def _ro_uri(path: str, *, immutable: bool = False) -> str:
    quote = _get_lazy("quote")
    base = "file:" + quote(os.path.abspath(path)) + "?mode=ro"
    return base + "&immutable=1" if immutable else base


def _connect_ro(path: str, *, immutable: bool = False):
    """Open SQLite strictly read-only, falling back to ``immutable=1``."""
    sqlite3 = _get_lazy("sqlite3")
    if immutable:
        return sqlite3.connect(_ro_uri(path, immutable=True), uri=True, timeout=2)
    # Without an existing -wal file, immutable=1 prevents SQLite from creating
    # -shm/-wal sidecar files on read-only or writable directories alike.
    use_immutable = wal_signature(path) == "nowal"
    if use_immutable:
        try:
            return sqlite3.connect(_ro_uri(path, immutable=True), uri=True, timeout=2)
        except sqlite3.Error:
            pass
    try:
        return sqlite3.connect(_ro_uri(path, immutable=False), uri=True, timeout=2)
    except sqlite3.Error:
        return sqlite3.connect(_ro_uri(path, immutable=True), uri=True, timeout=2)


def _is_ro_wal_open_error(exc: Exception) -> bool:
    text = str(exc).lower()
    return (
        "readonly" in text
        or "unable to open database" in text
        or "attempt to write" in text
    )


def _is_anthropic_messages_path(raw_path) -> bool:
    """Return True for ``/v1/messages`` (including trailing slashes or query strings)."""
    if not isinstance(raw_path, str):
        return False
    base = raw_path.strip().split("?", 1)[0].rstrip("/")
    return base == ANTHROPIC_MESSAGES_PATH


def _build_query(
    columns: set[str] | frozenset[str],
    include_anthropic: bool = False,
    *,
    path_nullable: bool = False,
) -> tuple[str, tuple[str, ...]]:
    """Build the minimal column SELECT query using B-Tree range seeks.

    When ``path`` exists and ``include_anthropic`` is False, splits
    ``path != '/v1/messages'`` into ``path < ? UNION ALL path > ?`` (plus
    ``UNION ALL ... WHERE path IS NULL`` when ``path`` is nullable) so SQLite
    uses ``usage_events_path_idx`` instead of a full table scan.
    """
    order_expr = "id" if "id" in columns else "rowid"
    select_parts = [
        order_expr,
        "created_at",
        "request_id" if "request_id" in columns else "''",
        "path" if "path" in columns else "NULL",
        "provider" if "provider" in columns else "''",
        "logical_model" if "logical_model" in columns else "''",
        "model",
        "cache_read_tokens" if "cache_read_tokens" in columns else "NULL",
        "cache_write_tokens" if "cache_write_tokens" in columns else "NULL",
        "input_tokens",
        "output_tokens",
        "total_tokens" if "total_tokens" in columns else "NULL",
        "status_code" if "status_code" in columns else "200",
    ]
    select_sql = ", ".join(select_parts)
    has_status = "status_code" in columns
    status_cond = "status_code >= 200 AND status_code <= 299" if has_status else ""

    if "path" in columns and not include_anthropic:
        suffix = f" AND {status_cond}" if status_cond else ""
        branches = [
            f"SELECT {select_sql} FROM usage_events WHERE path < ?{suffix}",
            f"SELECT {select_sql} FROM usage_events WHERE path > ?{suffix}",
        ]
        if path_nullable:
            branches.append(
                f"SELECT {select_sql} FROM usage_events WHERE path IS NULL{suffix}"
            )
        sql = " UNION ALL ".join(branches)
        return sql, (ANTHROPIC_MESSAGES_PATH, ANTHROPIC_MESSAGES_PATH)

    where = f" WHERE {status_cond}" if status_cond else ""
    return f"SELECT {select_sql} FROM usage_events{where}", ()


def _fetch_table_and_rows(con, include_anthropic: bool):
    readers = _get_lazy("readers")
    info = con.execute("PRAGMA table_info(usage_events)").fetchall()
    if not info:
        raise readers.CorruptSourceFile("ccr")
    columns = {str(row[1]) for row in info if len(row) > 1 and isinstance(row[1], str)}
    path_nullable = any(
        len(row) > 3 and row[1] == "path" and not bool(row[3])
        for row in info
    )
    for req in _REQUIRED_COLUMNS:
        if req not in columns:
            raise readers.CorruptSourceFile("ccr")
    sql, params = _build_query(
        columns,
        include_anthropic=include_anthropic,
        path_nullable=path_nullable,
    )
    rows = con.execute(sql, params).fetchall()
    return columns, rows


def _parse_timestamp_utc(value) -> str | None:
    """Parse ISO-8601 string or epoch number into canonical UTC ISO-8601 ``...Z``."""
    if isinstance(value, bool) or value is None:
        return None
    dt_mod = _get_lazy("datetime")
    math = _get_lazy("math")
    re = _get_lazy("re")

    dt = None
    if isinstance(value, (int, float)):
        if isinstance(value, float) and not math.isfinite(value):
            return None
        if value <= 0:
            return None
        divisor = 1000.0 if value >= 1e11 else 1.0
        try:
            dt = dt_mod.datetime.fromtimestamp(value / divisor, tz=dt_mod.timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        if text[-1:] in ("Z", "z"):
            text = text[:-1] + "+00:00"
        # Pad/truncate fractional seconds to 6 digits for Python 3.9/3.10 compat.
        frac_re = re.compile(r"\.(\d+)")
        text = frac_re.sub(
            lambda m: "." + (m.group(1)[:6].ljust(6, "0")),
            text,
            count=1,
        )
        try:
            parsed = dt_mod.datetime.fromisoformat(text)
        except ValueError:
            return None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt_mod.timezone.utc)
        try:
            dt = parsed.astimezone(dt_mod.timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    else:
        return None

    if dt.microsecond:
        return dt.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _resolve_model(logical_model, model, provider=None) -> str:
    """Resolve the executed canonical model ID from CCR router metadata.

    CCR stores the client-requested alias in ``model`` and the routed upstream
    target (often ``<provider>/<model>``) in ``logical_model``. Preferring
    ``logical_model`` captures the true routed model even when a client spoofs
    another model name, while stripping a matching router ``provider/`` prefix
    keeps custom proxy names (e.g. ``zigu/glm-5``, ``foriel/gpt-5.6-sol``)
    canonical so they match reference pricing and merge cleanly with ``claude``
    and ``opencode`` records.
    """
    prov = provider.strip() if isinstance(provider, str) else ""
    prov_lower = prov.lower()
    if isinstance(logical_model, str):
        stripped = logical_model.strip()
        if stripped:
            if prov and prov_lower != "unknown" and "/" in stripped:
                prefix, rest = stripped.split("/", 1)
                if prefix.lower() == prov_lower:
                    rest = rest.strip()
                    if rest:
                        return rest
                    # Degenerate "<provider>/" with empty suffix falls back to model.
                    stripped = ""
            if stripped:
                return stripped
    if isinstance(model, str):
        stripped = model.strip()
        if stripped:
            return stripped
    return "ccr-unknown"


def build_billing(tokens: dict) -> dict:
    """Build schema-1 billing evidence for a CCR token mapping.

    CCR ``input_tokens`` excludes ``cache_read_tokens`` and
    ``cache_write_tokens``; ``thoughts`` is always 0.
    """
    readers = _get_lazy("readers")
    present, values = readers._field_evidence(tokens, BILLING_KEYS)
    reasons: list[str] = []
    blocked = readers._missing_or_invalid(present, values, ("input", "output"), reasons)
    for name in ("cache_read", "cache_write"):
        if present[name] and values[name] is None:
            reasons.append("invalid_" + name)
            blocked = True
    parts = None
    if not blocked and not reasons:
        cache_read = values["cache_read"] if present["cache_read"] else 0
        cache_write = values["cache_write"] if present["cache_write"] else 0
        parts = [values["input"], values["output"], cache_read, cache_write, 0]
    return readers._billing_result(present, values, parts, reasons)


def parse_state(
    path: str,
    *,
    include_anthropic: bool | None = None,
    env=None,
) -> tuple[list[dict], int]:
    """Return ``(records, partial)`` for a CCR SQLite database.

    - Corrupt SQLite files, missing ``usage_events`` table, or missing core
      columns raise ``readers.CorruptSourceFile('ccr')``.
    - Non-regular paths (directories, symlinks, FIFOs, devices) or unreadable
      paths raise ``OSError``.
    - Transient lock/busy/I/O failures route through
      ``readers._raise_sqlite_failure(exc, 'ccr')``.
    """
    if not _is_safe_regular_file(path):
        raise OSError("source unavailable")

    sqlite3 = _get_lazy("sqlite3")
    readers = _get_lazy("readers")
    include_anth = _should_include_anthropic(include_anthropic=include_anthropic, env=env)

    try:
        con = _connect_ro(path)
    except sqlite3.Error as exc:
        readers._raise_sqlite_failure(exc, "ccr")

    columns = None
    rows = None
    try:
        try:
            columns, rows = _fetch_table_and_rows(con, include_anth)
        except readers.CorruptSourceFile:
            raise
        except sqlite3.Error as exc:
            if not _is_ro_wal_open_error(exc):
                readers._raise_sqlite_failure(exc, "ccr")
            con.close()
            con = None
            try:
                con = _connect_ro(path, immutable=True)
                columns, rows = _fetch_table_and_rows(con, include_anth)
            except readers.CorruptSourceFile:
                raise
            except sqlite3.Error as retry_exc:
                readers._raise_sqlite_failure(retry_exc, "ccr")
    finally:
        if con is not None:
            con.close()

    has_cache_read_col = "cache_read_tokens" in columns
    has_cache_write_col = "cache_write_tokens" in columns
    has_total_col = "total_tokens" in columns
    has_status_col = "status_code" in columns

    records: list[dict] = []
    partial = 0
    seen_request_ids: set[str] = set()
    safe_tokens = readers._safe_tokens
    to_local_date = readers._to_local_date
    sanitize = readers._sanitize_token_record

    # Sort by row order deterministically so duplicate request_id resolution is
    # identical regardless of query plan (UNION ALL vs SCAN).
    rows = sorted(
        rows,
        key=lambda row: (
            0 if type(row[0]) is int else 1,
            row[0] if type(row[0]) is int else 0,
            str(row[1]) if row[1] is not None else "",
        ),
    )

    for (
        _row_ord,
        created_at,
        request_id,
        raw_path,
        provider,
        logical_model,
        model,
        raw_cache_read,
        raw_cache_write,
        raw_input,
        raw_output,
        raw_total,
        status_code,
    ) in rows:
        if not include_anth and _is_anthropic_messages_path(raw_path):
            continue
        if has_status_col:
            if type(status_code) is not int or status_code < 200 or status_code > 299:
                continue

        req_id = request_id.strip() if isinstance(request_id, str) else ""
        if req_id and req_id in seen_request_ids:
            continue

        inp = safe_tokens(raw_input)
        outp = safe_tokens(raw_output)
        if inp is None or outp is None:
            partial += 1
            continue

        cache_read = 0
        if has_cache_read_col and raw_cache_read is not None:
            parsed_cr = safe_tokens(raw_cache_read)
            if parsed_cr is None:
                partial += 1
                continue
            cache_read = parsed_cr

        cache_write = 0
        if has_cache_write_col and raw_cache_write is not None:
            parsed_cw = safe_tokens(raw_cache_write)
            if parsed_cw is None:
                partial += 1
                continue
            cache_write = parsed_cw

        total_raw = 0
        if has_total_col and raw_total is not None:
            parsed_total = safe_tokens(raw_total)
            if parsed_total is None:
                partial += 1
                continue
            total_raw = parsed_total

        total = inp + outp + cache_read + cache_write
        if total == 0:
            if total_raw > 0:
                partial += 1
            continue
        if safe_tokens(total) is None:
            partial += 1
            continue

        ts_utc = _parse_timestamp_utc(created_at)
        if ts_utc is None:
            partial += 1
            continue
        try:
            local_date = to_local_date(ts_utc)
        except (OverflowError, OSError, ValueError):
            partial += 1
            continue
        if not local_date:
            partial += 1
            continue

        if req_id:
            seen_request_ids.add(req_id)

        billing_input = {
            "input_tokens": inp,
            "output_tokens": outp,
        }
        if has_cache_read_col and raw_cache_read is not None:
            billing_input["cache_read_tokens"] = cache_read
        if has_cache_write_col and raw_cache_write is not None:
            billing_input["cache_write_tokens"] = cache_write

        billing = build_billing(billing_input)
        record = {
            "source": "ccr",
            "ts": ts_utc,
            "date": local_date,
            "model": _resolve_model(logical_model, model, provider),
            "input": inp,
            "output": outp,
            "cache_read": cache_read,
            "cache_write": cache_write,
            "total": total,
            "session": None,
            "cwd": None,
            "billing": billing,
        }
        sanitize(record, "ccr")
        records.append(record)

    return records, partial


def parse(path: str, *, include_anthropic: bool | None = None, env=None) -> list[dict]:
    """Return records parsed from ``path`` (dropping the partial count)."""
    return parse_state(path, include_anthropic=include_anthropic, env=env)[0]


def _normalize_days(days) -> int | None:
    if days is None:
        return None
    if isinstance(days, bool) or not isinstance(days, int) or days <= 0:
        return _DEFAULT_SUMMARY_DAYS
    return days


def _normalize_max_models(max_models) -> int:
    if isinstance(max_models, bool) or not isinstance(max_models, int):
        return _DEFAULT_MAX_MODELS
    if max_models < 1:
        return 1
    if max_models > 100:
        return 100
    return max_models


def _resolve_today(now):
    dt_mod = _get_lazy("datetime")
    tz = _get_lazy("config").TZ
    if isinstance(now, dt_mod.datetime):
        if now.tzinfo is not None:
            try:
                return now.astimezone(tz).date()
            except (OverflowError, OSError, ValueError):
                return now.date()
        return now.date()
    if isinstance(now, dt_mod.date):
        return now
    if isinstance(now, str):
        text = now.strip()
        if text:
            try:
                return dt_mod.date.fromisoformat(text)
            except ValueError:
                pass
            re_mod = _get_lazy("re")
            if text[-1:] in ("Z", "z"):
                text = text[:-1] + "+00:00"
            text = re_mod.sub(
                r"\.(\d+)",
                lambda m: "." + (m.group(1)[:6].ljust(6, "0")),
                text,
                count=1,
            )
            try:
                parsed = dt_mod.datetime.fromisoformat(text)
            except ValueError:
                parsed = None
            if parsed is not None:
                if parsed.tzinfo is not None:
                    try:
                        return parsed.astimezone(tz).date()
                    except (OverflowError, OSError, ValueError):
                        return parsed.date()
                return parsed.date()
    return dt_mod.datetime.now(tz).date()


def _empty_summary(
    status: str,
    display_path: str,
    include_anthropic: bool,
    window_days: int | None,
    *,
    partial_records: int = 0,
    total_records_all_time: int = 0,
) -> dict:
    return {
        "schema": CCR_STATUS_SCHEMA,
        "status": status,
        "display_path": display_path,
        "include_anthropic": bool(include_anthropic),
        "window_days": window_days,
        "records_count": 0,
        "total_records_all_time": total_records_all_time,
        "partial_records": partial_records,
        "date_range": {"min_date": None, "max_date": None},
        "totals": {
            "input": 0,
            "output": 0,
            "cache_read": 0,
            "cache_write": 0,
            "total": 0,
        },
        "cache_read_pct": None,
        "by_model": [],
    }


def _probe_db_status(candidate) -> str:
    if not isinstance(candidate, str):
        return "unreadable"
    if not candidate:
        return "missing"
    if "\x00" in candidate:
        return "unreadable"
    try:
        st = os.lstat(candidate)
    except FileNotFoundError:
        return "missing"
    except (OSError, ValueError):
        return "unreadable"
    if not stat.S_ISREG(st.st_mode):
        return "unreadable"
    try:
        if not os.access(candidate, os.R_OK):
            return "unreadable"
    except (OSError, ValueError):
        return "unreadable"
    return "ok"


def _round_pct(numerator: int, denominator: int) -> float:
    math_mod = _get_lazy("math")
    try:
        raw = round((numerator / denominator) * 100.0, 1)
    except (OverflowError, ZeroDivisionError, ValueError):
        return 0.0
    if not math_mod.isfinite(raw) or raw == 0.0:
        return 0.0
    return raw


def summarize_ccr_usage(
    db_path=None,
    *,
    days=30,
    include_anthropic=None,
    now=None,
    env=None,
) -> dict:
    """Return a read-only, privacy-safe summary dict for the CCR SQLite store.

    Never mutates files, creates directories, or emits host paths,
    ``credential_id``, ``request_id``, ``client``, ``cost_usd``, or
    ``cost_source``.
    """
    include_anth = (
        include_anthropic
        if isinstance(include_anthropic, bool)
        else _should_include_anthropic(env=env)
    )
    window_days = _normalize_days(days)

    if db_path is None:
        has_override = _has_env_override(env=env)
        display_path = DISPLAY_PATH_ENV if has_override else SAFE_DISPLAY_PATH
        candidate = resolve_db_path(env=env)
        if has_override and not candidate:
            return _empty_summary("unreadable", display_path, include_anth, window_days)
    else:
        display_path = DISPLAY_PATH_CUSTOM
        try:
            candidate = os.fspath(db_path)
        except TypeError:
            return _empty_summary("unreadable", display_path, include_anth, window_days)
        if not isinstance(candidate, str):
            return _empty_summary("unreadable", display_path, include_anth, window_days)

    probe = _probe_db_status(candidate)
    if probe != "ok":
        return _empty_summary(probe, display_path, include_anth, window_days)

    sqlite3 = _get_lazy("sqlite3")
    readers = _get_lazy("readers")
    try:
        all_records, partial = parse_state(
            candidate,
            include_anthropic=include_anth,
            env=env,
        )
    except (OSError, ValueError, sqlite3.Error, readers.CorruptSourceFile):
        return _empty_summary("unreadable", display_path, include_anth, window_days)

    total_all_time = len(all_records)
    if total_all_time == 0:
        return _empty_summary(
            "empty",
            display_path,
            include_anth,
            window_days,
            partial_records=partial,
            total_records_all_time=0,
        )

    if window_days is None:
        window_records = all_records
    else:
        dt_mod = _get_lazy("datetime")
        today = _resolve_today(now)
        try:
            cutoff = today - dt_mod.timedelta(days=window_days - 1)
        except (OverflowError, ValueError):
            cutoff = dt_mod.date.min
        cutoff_iso = cutoff.isoformat()
        today_iso = today.isoformat()
        window_records = [
            rec
            for rec in all_records
            if isinstance(rec.get("date"), str) and cutoff_iso <= rec["date"] <= today_iso
        ]

    if not window_records:
        return _empty_summary(
            "no_data",
            display_path,
            include_anth,
            window_days,
            partial_records=partial,
            total_records_all_time=total_all_time,
        )

    tot_input = 0
    tot_output = 0
    tot_cache_read = 0
    tot_cache_write = 0
    tot_total = 0
    min_date: str | None = None
    max_date: str | None = None
    model_buckets: dict[str, list[int]] = {}

    for rec in window_records:
        r_in = rec["input"]
        r_out = rec["output"]
        r_cr = rec["cache_read"]
        r_cw = rec["cache_write"]
        r_tot = rec["total"]
        tot_input += r_in
        tot_output += r_out
        tot_cache_read += r_cr
        tot_cache_write += r_cw
        tot_total += r_tot

        d = rec["date"]
        if min_date is None or d < min_date:
            min_date = d
        if max_date is None or d > max_date:
            max_date = d

        model = rec["model"]
        bucket = model_buckets.get(model)
        if bucket is None:
            model_buckets[model] = [1, r_in, r_out, r_cr, r_cw, r_tot]
        else:
            bucket[0] += 1
            bucket[1] += r_in
            bucket[2] += r_out
            bucket[3] += r_cr
            bucket[4] += r_cw
            bucket[5] += r_tot

    cache_denom = tot_input + tot_cache_read
    cache_read_pct = _round_pct(tot_cache_read, cache_denom) if cache_denom > 0 else None

    by_model = [
        {
            "model": model,
            "records": b[0],
            "input": b[1],
            "output": b[2],
            "cache_read": b[3],
            "cache_write": b[4],
            "total": b[5],
            "share_pct": _round_pct(b[5], tot_total) if tot_total > 0 else 0.0,
        }
        for model, b in model_buckets.items()
    ]
    by_model.sort(key=lambda item: (-item["total"], -item["records"], item["model"]))

    return {
        "schema": CCR_STATUS_SCHEMA,
        "status": "ok",
        "display_path": display_path,
        "include_anthropic": bool(include_anth),
        "window_days": window_days,
        "records_count": len(window_records),
        "total_records_all_time": total_all_time,
        "partial_records": partial,
        "date_range": {"min_date": min_date, "max_date": max_date},
        "totals": {
            "input": tot_input,
            "output": tot_output,
            "cache_read": tot_cache_read,
            "cache_write": tot_cache_write,
            "total": tot_total,
        },
        "cache_read_pct": cache_read_pct,
        "by_model": by_model,
    }


_PATH_HARD_STOPS = frozenset("`\"'<>|,;\r\n")
_PROSE_STOP_WORDS = frozenset((
    "and", "or", "see", "in", "on", "at", "to", "for", "with", "from",
    "via", "vs", "is", "was", "are", "the", "by", "of", "as", "not",
    "no", "if", "when", "then", "but",
))
_TERMINAL_EXTS = frozenset((
    ".txt", ".db", ".sqlite", ".sqlite3", ".wal", ".shm", ".json", ".jsonl",
    ".pem", ".key", ".env", ".log", ".py", ".md", ".csv", ".yml", ".yaml",
    ".toml", ".ini", ".cfg", ".conf", ".xml", ".html", ".pdf", ".exe",
    ".dll", ".so", ".dylib", ".zip", ".tar", ".gz",
))


def _get_md_regexes():
    global _MD_REGEXES
    if _MD_REGEXES is not None:
        return _MD_REGEXES
    re_mod = _get_lazy("re")
    ansi_7 = re_mod.compile(
        r"\x1b(?:"
        r"\[[0-?]*[ -/]*(?:[@-~]|(?=\r|\n|$))"
        r"|\][^\x07\x1b]*(?:\x07|\x1b\\)?"
        r"|[PX^_][^\x1b]*(?:\x1b\\)?"
        r"|[()*+][ -~]"
        r"|[@-Z\\-_]"
        r")"
    )
    ansi_8 = re_mod.compile(
        r"\x9b[0-?]*[ -/]*(?:[@-~]|(?=\r|\n|$))"
        r"|\x9d[^\x07\x1b\x9c]*(?:\x07|\x1b\\|\x9c)?"
        r"|[\x90\x98\x9e\x9f][^\x1b\x9c]*(?:\x1b\\|\x9c)?"
    )
    path_prefix = re_mod.compile(
        r"(?i)"
        r"(?P<file>\bfile:(?://|/))"
        r"|(?P<unc>(?<![A-Za-z0-9:])(?:\\\\|//)(?=[^\s\\/`\"'<>|,;\n]+[\\/]))"
        r"|(?P<win>(?<![A-Za-z0-9_])[A-Za-z]:[\\/])"
        r"|(?P<tilde>(?<![A-Za-z0-9._:-])~[A-Za-z0-9._-]*[\\/])"
        r"|(?P<winroot>(?<![A-Za-z0-9_:])\\(?:Users|home|private|tmp|var|etc|opt|root|Library|System|Program Files \(x86\)|Program Files)\\)"
        r"|(?P<posixroot>(?<![A-Za-z0-9._:/-])/(?:Users|home|private|tmp|var|etc|opt|mnt|Volumes|srv|root|proc|sys|usr|lib|bin|Library|System)/)"
        r"|(?P<posix>(?<![A-Za-z0-9._:/-])/(?=[^\s/`\"'<>|,;\n]+/))"
    )
    new_path_head = re_mod.compile(
        r"(?i)(?:file:(?://|/)|\\\\|//|[A-Za-z]:[\\/]|~[A-Za-z0-9._-]*[\\/]|/)"
    )
    date_slash = re_mod.compile(r"^\d{4}/\d{2}/\d{2}$")
    ws = re_mod.compile(r"\s+")
    _MD_REGEXES = (ansi_7, ansi_8, path_prefix, new_path_head, date_slash, ws)
    return _MD_REGEXES


def _ends_with_terminal_ext(word: str) -> bool:
    dot = word.rfind(".")
    if dot <= 0:
        return False
    return word[dot:].lower() in _TERMINAL_EXTS


def _consume_path_end(text: str, pos: int, primary_sep: str, new_path_head, date_slash) -> int:
    n = len(text)
    paren_depth = 0
    bracket_depth = 0
    word_start = pos

    while pos < n:
        ch = text[pos]
        if ch in _PATH_HARD_STOPS or ord(ch) < 0x20:
            break
        if ch == "(":
            paren_depth += 1
            pos += 1
            continue
        if ch == ")":
            if paren_depth == 0:
                break
            paren_depth -= 1
            pos += 1
            continue
        if ch == "[":
            bracket_depth += 1
            pos += 1
            continue
        if ch == "]":
            if bracket_depth == 0:
                break
            bracket_depth -= 1
            pos += 1
            continue
        if ch == " " or ch == "\t":
            current_word = text[word_start:pos]
            if _ends_with_terminal_ext(current_word):
                break
            j = pos
            while j < n and (text[j] == " " or text[j] == "\t"):
                j += 1
            if j >= n or text[j] in _PATH_HARD_STOPS or ord(text[j]) < 0x20:
                break
            if text[j] == ")" and paren_depth == 0:
                break
            if text[j] == "]" and bracket_depth == 0:
                break
            if new_path_head.match(text, j):
                break
            # Bounded lookahead across up to 3 space-separated words for primary_sep.
            found_sep = False
            scan = j
            lp = paren_depth
            lb = bracket_depth
            for _ in range(3):
                w_end = scan
                while (
                    w_end < n
                    and text[w_end] not in (" ", "\t")
                    and text[w_end] not in _PATH_HARD_STOPS
                    and ord(text[w_end]) >= 0x20
                ):
                    wc = text[w_end]
                    if wc == "(":
                        lp += 1
                    elif wc == ")":
                        if lp == 0:
                            break
                        lp -= 1
                    elif wc == "[":
                        lb += 1
                    elif wc == "]":
                        if lb == 0:
                            break
                        lb -= 1
                    w_end += 1
                word = text[scan:w_end]
                if not word:
                    break
                if "://" in word or new_path_head.match(word) or date_slash.match(word):
                    break
                if word.lower() in _PROSE_STOP_WORDS:
                    break
                if primary_sep in word:
                    found_sep = True
                    break
                if _ends_with_terminal_ext(word):
                    break
                next_scan = w_end
                while next_scan < n and (text[next_scan] == " " or text[next_scan] == "\t"):
                    next_scan += 1
                if next_scan >= n or text[next_scan] in _PATH_HARD_STOPS:
                    break
                scan = next_scan
            if not found_sep:
                break
            pos = j
            word_start = j
            continue
        pos += 1
    return pos


def _redact_paths(text: str) -> str:
    _, _, path_prefix, new_path_head, date_slash, _ = _get_md_regexes()
    out: list[str] = []
    cursor = 0
    n = len(text)
    while cursor < n:
        m = path_prefix.search(text, cursor)
        if m is None:
            out.append(text[cursor:])
            break
        start = m.start()
        prefix_end = m.end()
        matched_prefix = m.group(0)
        if m.group("win") or m.group("unc") or m.group("tilde"):
            primary_sep = "\\" if "\\" in matched_prefix else "/"
        elif m.group("winroot"):
            primary_sep = "\\"
        else:
            primary_sep = "/"
        end = _consume_path_end(text, prefix_end, primary_sep, new_path_head, date_slash)
        out.append(text[cursor:start])
        out.append("[path]")
        cursor = end
    return "".join(out)


def _strip_and_redact(value, *, is_zh: bool, redact_paths: bool = True) -> str:
    try:
        raw = value if isinstance(value, str) else str(value)
    except Exception:
        return "<invalid>"
    ansi_7, ansi_8, _, _, _, ws_re = _get_md_regexes()
    unicodedata = _get_lazy("unicodedata")
    cleaned = ansi_7.sub("", raw)
    cleaned = ansi_8.sub("", cleaned)
    out: list[str] = []
    for ch in cleaned:
        cat = unicodedata.category(ch)
        if cat in ("Cc", "Zl", "Zp"):
            out.append(" ")
        elif cat == "Cf":
            continue
        elif cat == "Cs":
            out.append("\ufffd" if is_zh else "?")
        else:
            out.append(ch)
    cleaned = ws_re.sub(" ", "".join(out)).strip()
    if redact_paths and cleaned:
        cleaned = _redact_paths(cleaned)
    if not is_zh:
        folded: list[str] = []
        for ch in cleaned:
            if ord(ch) > 0x7E:
                folded.append(" " if ch.isspace() else "{U+%04X}" % ord(ch))
            else:
                folded.append(ch)
        cleaned = ws_re.sub(" ", "".join(folded)).strip()
    return cleaned


def _md_cell(value, *, is_zh: bool, fallback: str = "", redact_paths: bool = True) -> str:
    if value is None:
        return fallback
    cleaned = _strip_and_redact(value, is_zh=is_zh, redact_paths=redact_paths)
    if not cleaned:
        return fallback
    cleaned = cleaned.replace("`", "'")
    # Escape backslashes before pipes so `\|` cannot break out of a GFM cell.
    return cleaned.replace("\\", "\\\\").replace("|", "\\|")


def _safe_nonneg_int(value) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    if value < 0 or value > _MAX_DISPLAY_INT:
        return None
    return value


def _fmt_int(value, dash: str) -> str:
    num = _safe_nonneg_int(value)
    if num is None:
        return dash
    return f"{num:,}"


def _fmt_pct(value, dash: str) -> str:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return dash
    math_mod = _get_lazy("math")
    try:
        num = float(value)
    except (OverflowError, ValueError):
        return dash
    if not math_mod.isfinite(num) or num < 0.0 or num > 100.0:
        return dash
    if num == 0.0:
        num = 0.0
    return f"{num:.1f}%"


def _format_display_path(raw_path, *, is_zh: bool, dash: str) -> str:
    if isinstance(raw_path, str) and raw_path in _SAFE_DISPLAY_PATHS:
        return "`" + raw_path + "`"
    if raw_path is None:
        return dash
    cleaned = _md_cell(raw_path, is_zh=is_zh, fallback="", redact_paths=True)
    if not cleaned:
        return dash
    return "`" + cleaned + "`"


def render_ccr_status_markdown(summary, *, lang: str = "en", max_models: int = 8) -> str:
    """Render a compact bilingual (EN/ZH) GitHub Markdown card for CCR usage.

    Never mutates ``summary``. EN output is strictly ASCII (``cp1252``-safe,
    using ``-`` for missing values). Applies red-team sanitization against
    terminated/unterminated 7-bit & 8-bit ANSI/C1 escapes, bidi/``Cf``,
    line separators, embedded host paths (preserving URLs, ``vendor/model`` IDs,
    and ``YYYY/MM/DD`` dates), backticks, and GFM table pipes.
    """
    is_zh = isinstance(lang, str) and lang.strip().lower().startswith("zh")
    dash = "\u2014" if is_zh else "-"
    limit = _normalize_max_models(max_models)

    status_labels = (
        {
            "ok": "正常",
            "no_data": "窗口内无数据",
            "empty": "空数据库",
            "missing": "未找到",
            "unreadable": "不可读",
        }
        if is_zh
        else {
            "ok": "ok",
            "no_data": "no data",
            "empty": "empty",
            "missing": "missing",
            "unreadable": "unreadable",
        }
    )
    title = "### CCR 用量摘要" if is_zh else "### CCR Usage Summary"

    if not isinstance(summary, dict):
        unknown_label = "未知" if is_zh else "unknown"
        if is_zh:
            return "\n".join((
                title,
                "",
                f"- **状态：** {unknown_label}",
                f"- **来源：** {dash}",
                f"- **去重模式：** {dash}",
                f"- **统计窗口：** {dash}",
                f"- **汇总：** 记录 {dash}，总 Token {dash}，缓存命中率 {dash}",
            )) + "\n"
        return "\n".join((
            title,
            "",
            f"- **Status:** {unknown_label}",
            f"- **Source:** {dash}",
            f"- **Mode:** {dash}",
            f"- **Window:** {dash}",
            f"- **Summary:** records {dash}, total tokens {dash}, cache hit {dash}",
        )) + "\n"

    raw_status = summary.get("status")
    status_key = raw_status.strip().lower() if isinstance(raw_status, str) else ""
    status_label = status_labels.get(status_key)
    if status_label is None:
        status_label = _md_cell(
            raw_status if raw_status is not None else ("未知" if is_zh else "unknown"),
            is_zh=is_zh,
            fallback=("未知" if is_zh else "unknown"),
        )

    raw_inc = summary.get("include_anthropic")
    if isinstance(raw_inc, bool):
        if is_zh:
            mode_label = (
                "包含全部路径（含 /v1/messages）"
                if raw_inc
                else "跳过 /v1/messages（避免重复统计）"
            )
        else:
            mode_label = (
                "include all paths (incl. /v1/messages)"
                if raw_inc
                else "skip /v1/messages (avoid double-counting)"
            )
    else:
        mode_label = dash

    path_text = _format_display_path(summary.get("display_path"), is_zh=is_zh, dash=dash)

    raw_window = summary.get("window_days")
    win_num = _safe_nonneg_int(raw_window)
    if raw_window is None:
        win_label = "全部时间" if is_zh else "all time"
    elif win_num is not None and win_num > 0:
        win_label = f"近 {win_num:,} 天" if is_zh else f"last {win_num:,} days"
    else:
        win_label = dash

    raw_dr = summary.get("date_range")
    min_d = None
    max_d = None
    if isinstance(raw_dr, dict):
        min_d = _md_cell(raw_dr.get("min_date"), is_zh=is_zh, fallback="") or None
        max_d = _md_cell(raw_dr.get("max_date"), is_zh=is_zh, fallback="") or None
    if min_d and max_d:
        date_text = f"{min_d} 至 {max_d}" if is_zh else f"{min_d} to {max_d}"
    elif min_d or max_d:
        date_text = min_d or max_d or dash
    else:
        date_text = dash

    window_line = (
        f"{win_label}（{date_text}）" if is_zh else f"{win_label} ({date_text})"
    ) if date_text != dash else win_label

    rec_count = _fmt_int(summary.get("records_count"), dash)
    total_all = _fmt_int(summary.get("total_records_all_time"), dash)
    totals = summary.get("totals")
    if isinstance(totals, dict):
        t_in = _fmt_int(totals.get("input"), dash)
        t_out = _fmt_int(totals.get("output"), dash)
        t_cr = _fmt_int(totals.get("cache_read"), dash)
        t_cw = _fmt_int(totals.get("cache_write"), dash)
        t_tot = _fmt_int(totals.get("total"), dash)
    else:
        t_in = t_out = t_cr = t_cw = t_tot = dash
    cache_pct = _fmt_pct(summary.get("cache_read_pct"), dash)

    if is_zh:
        lines = [
            title,
            "",
            f"- **状态：** {status_label}",
            f"- **来源：** {path_text}",
            f"- **去重模式：** {mode_label}",
            f"- **统计窗口：** {window_line}",
            (
                f"- **记录数：** {rec_count}（全量 {total_all}） | "
                f"**缓存命中率：** {cache_pct}"
            ),
            (
                f"- **Token 汇总：** 总计 {t_tot}（输入 {t_in} / 输出 {t_out} / "
                f"缓存读取 {t_cr} / 缓存写入 {t_cw}）"
            ),
        ]
    else:
        lines = [
            title,
            "",
            f"- **Status:** {status_label}",
            f"- **Source:** {path_text}",
            f"- **Mode:** {mode_label}",
            f"- **Window:** {window_line}",
            (
                f"- **Records:** {rec_count} (all-time {total_all}) | "
                f"**Cache hit:** {cache_pct}"
            ),
            (
                f"- **Tokens:** total {t_tot} (input {t_in} / output {t_out} / "
                f"cache read {t_cr} / cache write {t_cw})"
            ),
        ]

    partial_val = _safe_nonneg_int(summary.get("partial_records"))
    if partial_val is not None and partial_val > 0:
        if is_zh:
            lines.append(f"- **提示：** 已跳过 {partial_val:,} 条畸形记录（partial_records）。")
        else:
            lines.append(f"- **Note:** skipped {partial_val:,} malformed rows (partial_records).")

    raw_models = summary.get("by_model")
    valid_models = [item for item in raw_models if isinstance(item, dict)] if isinstance(raw_models, list) else []
    if valid_models:
        lines.append("")
        if is_zh:
            lines.append("| 模型 | 记录数 | 输入 | 输出 | 缓存读取 | 缓存写入 | 总计 | 占比 |")
        else:
            lines.append("| Model | Records | Input | Output | Cache Read | Cache Write | Total | Share |")
        lines.append("| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
        shown = valid_models[:limit]
        for entry in shown:
            m_name = _md_cell(entry.get("model"), is_zh=is_zh, fallback=dash)
            m_rec = _fmt_int(entry.get("records"), dash)
            m_in = _fmt_int(entry.get("input"), dash)
            m_out = _fmt_int(entry.get("output"), dash)
            m_cr = _fmt_int(entry.get("cache_read"), dash)
            m_cw = _fmt_int(entry.get("cache_write"), dash)
            m_tot = _fmt_int(entry.get("total"), dash)
            m_share = _fmt_pct(entry.get("share_pct"), dash)
            lines.append(
                f"| {m_name} | {m_rec} | {m_in} | {m_out} | {m_cr} | {m_cw} | {m_tot} | {m_share} |"
            )
        remaining = len(valid_models) - len(shown)
        if remaining > 0:
            lines.append("")
            if is_zh:
                lines.append(f"另有 {remaining:,} 个模型")
            else:
                lines.append(f"+{remaining:,} more models")

    return "\n".join(lines) + "\n"
