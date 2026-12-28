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
