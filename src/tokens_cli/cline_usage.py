"""Read-only Cline, Roo Code, and Kilo Code editor usage reader.

STRICT PRIVACY: Only ``ui_messages.json`` files are ever opened (never
``api_conversation_history.json``). Only entries with ``type == "say"`` and
``say == "api_req_started"`` whose ``text`` parses as a JSON object are
inspected, and only metadata fields are extracted:

- ``ts`` (outer message epoch ms -> timezone-aware ISO timestamp in ``config.TZ``)
- ``tokensIn`` (input)
- ``tokensOut`` (output)
- ``cacheWrites`` (cache_write)
- ``cacheReads`` (cache_read)
- ``model`` / ``apiModelId`` (fallback ``"cline-unknown"``)

``request``, user prompts, assistant prose, tool outputs, and conversation
history are never read, copied, or stored. ``cwd`` is always ``""`` (never
guessed).
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import math
import os
import stat
import sys

from . import config, readers

# Module-level diagnostics counters (exposed for optional diagnostics/tests).
MISSING_TIME_COUNT = 0
ZERO_TOKEN_COUNT = 0

_TOKEN_KEYS = ("tokensIn", "tokensOut", "cacheReads", "cacheWrites")
_MODEL_KEYS = ("model", "apiModelId")


def resolve_default_roots(env=None, home: str | None = None, platform: str | None = None) -> tuple[str, ...]:
    """Default editor globalStorage tasks roots for Cline, Roo Code, and Kilo Code."""
    env_map = {} if env is None else env
    if "TOKENS_CLINE_DIR" in env_map:
        env_map = {k: v for k, v in env_map.items() if k != "TOKENS_CLINE_DIR"}
    return config.resolve_cline_dirs(env=env_map, home=home, platform=platform)


def resolve_roots(env=None, home: str | None = None, platform: str | None = None) -> tuple[str, ...]:
    """Effective Cline-family tasks roots (honors ``TOKENS_CLINE_DIR``)."""
    return config.resolve_cline_dirs(env=env, home=home, platform=platform)


def _canon_key(path: str, *, fallback_abs: bool = False) -> str:
    try:
        key = os.path.normcase(os.path.realpath(path))
    except (OSError, ValueError):
        base = os.path.abspath(path) if fallback_abs else path
        key = os.path.normcase(base)
    if sys.platform in ("win32", "darwin"):
        key = key.lower()
    return key


def _dedup_roots(roots) -> tuple[str, ...]:
    seen: set[str] = set()
    out: list[str] = []
    for root in roots:
        cleaned = os.path.normpath(root)
        key = _canon_key(cleaned)
        if key in seen:
            continue
        seen.add(key)
        out.append(cleaned)
    return tuple(out)


def _get_roots() -> tuple[str, ...]:
    override = os.environ.get("TOKENS_CLINE_DIR")
    if override and override.strip():
        return config.resolve_cline_dirs()
    return _dedup_roots(config.CLINE_DIRS)


def _get_root() -> str:
    roots = _get_roots()
    first_existing = None
    for candidate in roots:
        if not os.path.isdir(candidate):
            continue
        if os.access(candidate, os.R_OK):
            return candidate
        if first_existing is None:
            first_existing = candidate
    return first_existing if first_existing is not None else roots[0]


def discover() -> list[str]:
    """Discover readable ``<tasks_root>/<task_id>/ui_messages.json`` files.

    Deduplicated by resolved path; never opens any file and never includes
    ``api_conversation_history.json`` or symlinks.
    """
    found: list[str] = []
    seen: set[str] = set()
    for root in _get_roots():
        if not os.path.isdir(root):
            continue
        try:
            entries = list(os.scandir(root))
        except OSError:
            continue
        for entry in entries:
            try:
                if entry.is_symlink() or not entry.is_dir(follow_symlinks=False):
                    continue
            except OSError:
                continue
            candidate = os.path.join(entry.path, "ui_messages.json")
            try:
                if os.path.islink(candidate):
                    continue
                st = os.stat(candidate)
            except OSError:
                continue
            if not stat.S_ISREG(st.st_mode):
                continue
            key = _canon_key(candidate, fallback_abs=True)
            if key in seen:
                continue
            seen.add(key)
            found.append(candidate)
    found.sort()
    return found


def _parse_ts_ms(value) -> datetime | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(value) or value <= 0:
        return None
    try:
        return datetime.fromtimestamp(value / 1000.0, tz=timezone.utc).astimezone(config.TZ)
    except (OverflowError, OSError, ValueError):
        return None


def _extract_model(meta: dict) -> str:
    for key in _MODEL_KEYS:
        value = meta.get(key)
        if isinstance(value, str):
            stripped = value.strip()
            if stripped:
                return stripped
    return "cline-unknown"


def parse_state(path: str) -> tuple[list[dict], int]:
    """Return ``(records, partial)`` for one Cline/Roo Code/Kilo Code ``ui_messages.json``.

    Structurally unreadable or non-list JSON raises ``readers.CorruptSourceFile("cline")``
    so ``read_all`` counts it as ``parse_error`` without caching an empty file.
    """
    global MISSING_TIME_COUNT, ZERO_TOKEN_COUNT

    size = os.path.getsize(path)
    if size > readers.MAX_FILE_BYTES:
        raise OSError("source file exceeds size limit")

    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            data = json.load(fh)
    except OSError:
        raise
    except (json.JSONDecodeError, RecursionError, ValueError):
        raise readers.CorruptSourceFile("cline") from None

    if not isinstance(data, list):
        raise readers.CorruptSourceFile("cline")

    task_id = os.path.basename(os.path.dirname(os.fspath(path))) or None
    records: list[dict] = []
    partial = 0

    for item in data:
        if not isinstance(item, dict):
            partial += 1
            continue
        if item.get("type") != "say" or item.get("say") != "api_req_started":
            # Never inspect text or other payloads outside api_req_started.
            continue

        raw_text = item.get("text")
        if not isinstance(raw_text, str) or not raw_text.strip():
            partial += 1
            continue
        try:
            meta = json.loads(raw_text)
        except (TypeError, ValueError, RecursionError):
            partial += 1
            continue
        if not isinstance(meta, dict):
            partial += 1
            continue

        # Build metadata-only usage dict; NEVER read meta["request"] or prose.
        # Treat explicit JSON null identically to omitted optional fields.
        usage = {
            key: meta[key]
            for key in _TOKEN_KEYS
            if key in meta and meta[key] is not None
        }
        if not usage:
            ZERO_TOKEN_COUNT += 1
            continue

        any_invalid = False
        safe_values: dict[str, int] = {}
        for key in _TOKEN_KEYS:
            if key not in usage or usage[key] is None:
                safe_values[key] = 0
                continue
            safe = readers._safe_tokens(usage[key])
            if safe is None:
                any_invalid = True
                safe_values[key] = 0
            else:
                safe_values[key] = safe

        if not any_invalid:
            total_tokens = (
                safe_values["tokensIn"]
                + safe_values["tokensOut"]
                + safe_values["cacheReads"]
                + safe_values["cacheWrites"]
            )
            if total_tokens <= 0:
                ZERO_TOKEN_COUNT += 1
                continue

        dt = _parse_ts_ms(item.get("ts"))
        if dt is None:
            MISSING_TIME_COUNT += 1
            partial += 1
            continue

        billing = readers._cline_billing(usage)
        if any_invalid:
            inp = outp = cache_read = cache_write = 0
        else:
            inp = safe_values["tokensIn"]
            outp = safe_values["tokensOut"]
            cache_read = safe_values["cacheReads"]
            cache_write = safe_values["cacheWrites"]

        record = {
            "source": "cline",
            "ts": dt.isoformat(),
            "date": dt.date().isoformat(),
            "model": _extract_model(meta),
            "input": inp,
            "output": outp,
            "cache_read": cache_read,
            "cache_write": cache_write,
            "total": inp + outp + cache_read + cache_write,
            "session": task_id,
            "cwd": "",
            "billing": billing,
        }
        readers._sanitize_token_record(record, "cline")
        records.append(record)

    return records, partial


def parse(path: str) -> list[dict]:
    return parse_state(path)[0]
