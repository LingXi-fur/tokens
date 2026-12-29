"""Local user-defined custom model pricing overrides (pure stdlib, offline).

Stores custom USD-per-1M-tokens rates in ``pricing-overrides-v1.json`` inside
``config.CACHE_DIR`` (or ``TOKENS_PRICING_OVERRIDES_FILE`` when set).

Hard guarantees:
- 100% offline: never makes network requests.
- Atomic writes with ``0600`` permissions on POSIX.
- Strict validation: non-empty model IDs (<= 160 chars, no control chars),
  finite non-negative USD/1M rates in ``[0, 100000]`` with at most 6 decimal
  places; rejects ``bool``, ``NaN``, ``Inf``, negative numbers, and garbage.
- ``--free`` explicitly sets input/output/cache_read/cache_write (and thoughts
  when resolving) to ``0.0``. Optional cache rates left unset stay ``None``
  (unknown) and are never silently guessed as ``0``.
- Corrupt or unreadable override files fail safely without crashing any CLI.
"""
from __future__ import annotations

import copy
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP, localcontext
import json
import os
import re
import unicodedata
from typing import Any, Iterable

from . import config


def __getattr__(name: str) -> Any:
    if name == "tempfile":
        import tempfile as _tempfile
        globals()["tempfile"] = _tempfile
        return _tempfile
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

CACHE_NAME = "pricing-overrides-v1.json"
ENV_OVERRIDES_FILE = "TOKENS_PRICING_OVERRIDES_FILE"
OVERRIDES_SCHEMA = 1
EXPORT_SCHEMA_VERSION = OVERRIDES_SCHEMA

MAX_MODEL_LEN = 160
MAX_RATE = 100_000.0
MAX_IMPORT_ENTRIES = 500
MAX_NOTE_LEN = 240
_MAX_RATE_DEC = Decimal("100000")
_QUANT_6 = Decimal("0.000001")
_MAX_RAW_RATE_LEN = 40

OVERRIDE_CATALOG_ID = "user_override"
OVERRIDE_CATALOG_LABEL = "User override"
OVERRIDE_VENDOR = "custom"

_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
_DECIMAL_RATE_RE = re.compile(r"^\d+(?:\.\d{1,6})?\Z", re.ASCII)
_RATE_FIELDS = ("input", "output", "cache_read", "cache_write")
_DIFF_RATE_FIELDS = ("input", "output", "cache_read", "cache_write", "reasoning")


def _utc_now(now: datetime | None = None) -> str:
    dt = datetime.now(timezone.utc) if now is None else now.astimezone(timezone.utc)
    return dt.isoformat(timespec="seconds").replace("+00:00", "Z")


def _clean_ts(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    cleaned = _CONTROL_RE.sub("", value).strip()
    return cleaned[:40]


def _clean_note(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    cleaned = _CONTROL_RE.sub("", value).strip()
    return cleaned[:MAX_NOTE_LEN]


def _validate_note(value: Any) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError("invalid_note")
    if _CONTROL_RE.search(value):
        raise ValueError("invalid_note")
    trimmed = value.strip()
    if len(trimmed) > MAX_NOTE_LEN:
        raise ValueError("invalid_note")
    return trimmed


def _resolve_path(
    path: str | os.PathLike[str] | None = None,
    *,
    cache_dir: str | None = None,
) -> str:
    if path is not None:
        return os.fspath(path)
    return overrides_path(cache_dir=cache_dir)


def overrides_path(cache_dir: str | None = None) -> str:
    """Return path to ``pricing-overrides-v1.json``."""
    if cache_dir is not None:
        return os.path.join(cache_dir, CACHE_NAME)
    env_path = os.environ.get(ENV_OVERRIDES_FILE, "").strip()
    if env_path:
        return env_path
    return os.path.join(config.CACHE_DIR, CACHE_NAME)


def override_file_signature(
    cache_dir: str | None = None,
) -> tuple[str, int, int] | None:
    """Return ``(path, mtime_ns, size)`` for cache invalidation, or ``None``."""
    path = overrides_path(cache_dir=cache_dir)
    try:
        st = os.stat(path)
    except OSError:
        return None
    return (path, st.st_mtime_ns, st.st_size)


def validate_model_id(value: Any) -> str:
    """Validate and trim a model identifier."""
    if not isinstance(value, str):
        raise ValueError("invalid_model_id")
    if _CONTROL_RE.search(value):
        raise ValueError("invalid_model_id")
    trimmed = value.strip()
    if not trimmed or len(trimmed) > MAX_MODEL_LEN:
        raise ValueError("invalid_model_id")
    return trimmed


def _parse_rate_decimal(value: Any) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal, str)):
        raise ValueError("invalid_rate")
    if isinstance(value, str):
        text = value.strip()
        if not text or len(text) > _MAX_RAW_RATE_LEN or "_" in text or not text.isascii():
            raise ValueError("invalid_rate")
    elif isinstance(value, float):
        text = repr(value)
    else:
        text = str(value)
    if len(text) > _MAX_RAW_RATE_LEN or not text.isascii():
        raise ValueError("invalid_rate")
    try:
        dec = Decimal(text)
    except InvalidOperation as exc:
        raise ValueError("invalid_rate") from exc
    if not dec.is_finite() or dec < 0 or dec > _MAX_RATE_DEC:
        raise ValueError("invalid_rate")
    # Format to fixed-point and ensure at most 6 decimal places for parity with
    # pricing_catalog.RATE_RE and dashboard CostCore.
    fixed = format(dec, "f")
    if "." in fixed:
        fixed = fixed.rstrip("0").rstrip(".") or "0"
    if not _DECIMAL_RATE_RE.match(fixed):
        raise ValueError("invalid_rate")
    return Decimal(fixed)


def validate_rate(value: Any, *, allow_none: bool = False) -> float | None:
    """Validate a USD-per-1M-tokens rate in ``[0, 100000]``."""
    if value is None:
        if allow_none:
            return None
        raise ValueError("invalid_rate")
    dec = _parse_rate_decimal(value)
    num = float(dec)
    return 0.0 if num == 0.0 else num


def format_rate_str(value: float | int | Decimal | None) -> str:
    """Format a validated rate as a fixed-point decimal string (``""`` if None)."""
    if value is None:
        return ""
    dec = _parse_rate_decimal(value)
    fixed = format(dec, "f")
    if "." in fixed:
        fixed = fixed.rstrip("0").rstrip(".") or "0"
    return fixed


def _sanitize_entry(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    raw_free = raw.get("free", False)
    if not isinstance(raw_free, bool):
        return None
    try:
        inp = validate_rate(raw.get("input"), allow_none=False)
        out = validate_rate(raw.get("output"), allow_none=False)
        cache_read = validate_rate(raw.get("cache_read"), allow_none=True)
        cache_write = validate_rate(raw.get("cache_write"), allow_none=True)
    except ValueError:
        return None
    if raw_free:
        if any(v is not None and v != 0.0 for v in (inp, out, cache_read, cache_write)):
            return None
        inp = out = cache_read = cache_write = 0.0
    updated_at = _clean_ts(raw.get("updated_at"))
    entry: dict[str, Any] = {
        "input": inp,
        "output": out,
        "cache_read": cache_read,
        "cache_write": cache_write,
        "free": raw_free,
        "updated_at": updated_at,
    }
    note = _clean_note(raw.get("note"))
    if note:
        entry["note"] = note
    return entry


def _empty_store() -> dict[str, Any]:
    return {
        "schema": OVERRIDES_SCHEMA,
        "updated_at": None,
        "overrides": {},
    }


def _load_store_from_path(path: str) -> tuple[dict[str, Any], str | None]:
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except FileNotFoundError:
        return _empty_store(), None
    except (OSError, ValueError, RecursionError):
        return _empty_store(), "corrupt_file"

    if not isinstance(data, dict) or data.get("schema") != OVERRIDES_SCHEMA:
        return _empty_store(), "corrupt_file"
    raw_overrides = data.get("overrides")
    if not isinstance(raw_overrides, dict):
        return _empty_store(), "corrupt_file"

    clean: dict[str, dict[str, Any]] = {}
    dropped = False
    for raw_model, raw_spec in raw_overrides.items():
        try:
            model = validate_model_id(raw_model)
        except ValueError:
            dropped = True
            continue
        entry = _sanitize_entry(raw_spec)
        if entry is None:
            dropped = True
            continue
        clean[model] = entry

    store = {
        "schema": OVERRIDES_SCHEMA,
        "updated_at": _clean_ts(data.get("updated_at")) or None,
        "overrides": clean,
    }
    return store, ("partial_corrupt" if dropped else None)


def load_overrides_with_warning(
    cache_dir: str | None = None,
) -> tuple[dict[str, Any], str | None]:
    """Read-only load of ``pricing-overrides-v1.json`` with safe degradation."""
    return _load_store_from_path(overrides_path(cache_dir=cache_dir))


def load_overrides(cache_dir: str | None = None) -> dict[str, Any]:
    """Read-only load of ``pricing-overrides-v1.json``; never raises."""
    store, _warning = load_overrides_with_warning(cache_dir=cache_dir)
    return store


def _atomic_write_payload(payload: dict[str, Any], path: str) -> str:
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    tf = globals().get("tempfile")
    if tf is None:
        tf = __getattr__("tempfile")
    fd, tmp_path = tf.mkstemp(prefix=".pricing-overrides-", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(
                payload,
                handle,
                ensure_ascii=False,
                separators=(",", ":"),
                sort_keys=True,
                allow_nan=False,
            )
            handle.write("\n")
            handle.flush()
            try:
                os.fsync(handle.fileno())
            except OSError:
                pass
        if os.name == "posix":
            os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, path)
    except BaseException:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise
    return path


def save_overrides(store: dict[str, Any], cache_dir: str | None = None) -> str:
    """Atomically write ``pricing-overrides-v1.json`` with ``0600`` mode on POSIX."""
    if not isinstance(store, dict) or store.get("schema") != OVERRIDES_SCHEMA:
        raise ValueError("invalid_overrides_store")
    raw_overrides = store.get("overrides")
    if not isinstance(raw_overrides, dict):
        raise ValueError("invalid_overrides_store")
    clean_overrides: dict[str, dict[str, Any]] = {}
    for raw_model, raw_spec in sorted(raw_overrides.items()):
        model = validate_model_id(raw_model)
        entry = _sanitize_entry(raw_spec)
        if entry is None:
            raise ValueError("invalid_override_entry")
        clean_overrides[model] = entry

    payload = {
        "schema": OVERRIDES_SCHEMA,
        "updated_at": _clean_ts(store.get("updated_at")) or _utc_now(),
        "overrides": clean_overrides,
    }
    return _atomic_write_payload(payload, overrides_path(cache_dir=cache_dir))


def set_override(
    model: str,
    *,
    input_rate: Any = None,
    output_rate: Any = None,
    cache_read: Any = None,
    cache_write: Any = None,
    free: bool = False,
    cache_dir: str | None = None,
    now: datetime | None = None,
) -> tuple[dict[str, Any], str]:
    """Validate and save one model pricing override."""
    clean_model = validate_model_id(model)
    if not isinstance(free, bool):
        raise ValueError("invalid_free_flag")

    if free:
        for val in (input_rate, output_rate, cache_read, cache_write):
            if val is not None:
                parsed = validate_rate(val, allow_none=False)
                if parsed != 0.0:
                    raise ValueError("free_rate_conflict")
        entry_inp = entry_out = entry_cr = entry_cw = 0.0
    else:
        if input_rate is None or output_rate is None:
            raise ValueError("need_input_output")
        entry_inp = validate_rate(input_rate, allow_none=False)
        entry_out = validate_rate(output_rate, allow_none=False)
        entry_cr = validate_rate(cache_read, allow_none=True)
        entry_cw = validate_rate(cache_write, allow_none=True)

    ts = _utc_now(now)
    store = load_overrides(cache_dir=cache_dir)
    entry = {
        "input": entry_inp,
        "output": entry_out,
        "cache_read": entry_cr,
        "cache_write": entry_cw,
        "free": free,
        "updated_at": ts,
    }
    store["updated_at"] = ts
    store["overrides"][clean_model] = entry
    path = save_overrides(store, cache_dir=cache_dir)
    return {"model": clean_model, "source": OVERRIDE_CATALOG_ID, **entry}, path


def remove_override(
    model: str,
    *,
    cache_dir: str | None = None,
    now: datetime | None = None,
) -> tuple[bool, str]:
    """Remove one model override if present. Returns ``(removed, path)``."""
    clean_model = validate_model_id(model)
    path = overrides_path(cache_dir=cache_dir)
    store = load_overrides(cache_dir=cache_dir)
    if clean_model not in store["overrides"]:
        return False, path
    del store["overrides"][clean_model]
    store["updated_at"] = _utc_now(now)
    save_overrides(store, cache_dir=cache_dir)
    return True, path


def clear_overrides(*, cache_dir: str | None = None) -> tuple[int, bool, str]:
    """Idempotently remove ``pricing-overrides-v1.json``.

    Returns ``(removed_count, file_existed, path)``.
    """
    path = overrides_path(cache_dir=cache_dir)
    store = load_overrides(cache_dir=cache_dir)
    count = len(store["overrides"])
    try:
        os.unlink(path)
        return count, True, path
    except FileNotFoundError:
        return 0, False, path


def to_decimal_rates(
    store: dict[str, Any] | None = None,
    *,
    cache_dir: str | None = None,
) -> dict[str, list[Decimal | None]]:
    """Return ``{model: [in, out, cache_r, cache_w, thoughts]}`` as Decimals."""
    data = load_overrides(cache_dir=cache_dir) if store is None else store
    out: dict[str, list[Decimal | None]] = {}
    for model, entry in data.get("overrides", {}).items():
        if not isinstance(entry, dict):
            continue
        is_free = entry.get("free") is True
        slots: list[Decimal | None] = []
        valid = True
        for field in _RATE_FIELDS:
            val = entry.get(field)
            if val is None:
                slots.append(None)
            else:
                try:
                    slots.append(_parse_rate_decimal(val))
                except ValueError:
                    valid = False
                    break
        if not valid:
            continue
        slots.append(Decimal(0) if is_free else None)
        out[model] = slots
    return out


def to_catalog_entries(
    store: dict[str, Any] | None = None,
    *,
    cache_dir: str | None = None,
) -> dict[str, dict[str, Any]]:
    """Return normalized catalog entries compatible with dashboard CostCore."""
    data = load_overrides(cache_dir=cache_dir) if store is None else store
    out: dict[str, dict[str, Any]] = {}
    for model, entry in data.get("overrides", {}).items():
        if not isinstance(entry, dict):
            continue
        is_free = entry.get("free") is True
        rates = [
            format_rate_str(entry.get("input")),
            format_rate_str(entry.get("output")),
            format_rate_str(entry.get("cache_read")),
            format_rate_str(entry.get("cache_write")),
            "0" if is_free else "",
        ]
        if not any(r != "" for r in rates):
            continue
        out[model] = {
            "vendor": OVERRIDE_VENDOR,
            "rates": rates,
            "catalog": OVERRIDE_CATALOG_ID,
            "catalog_label": OVERRIDE_CATALOG_LABEL,
            "date": _clean_ts(entry.get("updated_at"))[:10],
            "tier": "User override (free)" if is_free else "User override",
        }
    return out


def free_tier_override(*, note: str = "") -> dict[str, Any]:
    """Build a canonical $0 override entry for free or local models."""
    clean_note = _validate_note(note)
    entry: dict[str, Any] = {
        "input": 0.0,
        "output": 0.0,
        "cache_read": 0.0,
        "cache_write": 0.0,
        "free": True,
    }
    if clean_note:
        entry["note"] = clean_note
    return entry


def _validate_override_entry(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError("invalid_override_entry")
    raw_free = raw.get("free", False)
    if not isinstance(raw_free, bool):
        raise ValueError("invalid_free_flag")
    if raw_free:
        for field in _RATE_FIELDS:
            val = raw.get(field)
            if val is not None:
                if validate_rate(val, allow_none=False) != 0.0:
                    raise ValueError("free_rate_conflict")
        inp = out = cache_read = cache_write = 0.0
    else:
        if raw.get("input") is None or raw.get("output") is None:
            raise ValueError("need_input_output")
        inp = validate_rate(raw.get("input"), allow_none=False)
        out = validate_rate(raw.get("output"), allow_none=False)
        cache_read = validate_rate(raw.get("cache_read"), allow_none=True)
        cache_write = validate_rate(raw.get("cache_write"), allow_none=True)
    note = _validate_note(raw.get("note"))
    entry: dict[str, Any] = {
        "input": inp,
        "output": out,
        "cache_read": cache_read,
        "cache_write": cache_write,
        "free": raw_free,
    }
    if note:
        entry["note"] = note
    return entry


def _portable_entry(entry: dict[str, Any]) -> dict[str, Any]:
    clean: dict[str, Any] = {
        "input": entry["input"],
        "output": entry["output"],
        "cache_read": entry["cache_read"],
        "cache_write": entry["cache_write"],
        "free": entry["free"],
    }
    note = entry.get("note")
    if note:
        clean["note"] = note
    return clean


def _comparable_entry(entry: dict[str, Any]) -> tuple[Any, ...]:
    return (
        entry.get("input"),
        entry.get("output"),
        entry.get("cache_read"),
        entry.get("cache_write"),
        entry.get("free") is True,
        entry.get("note", ""),
    )


def _check_schema_version(payload: dict[str, Any]) -> None:
    has_sv = "schema_version" in payload
    has_s = "schema" in payload
    if has_sv:
        sv = payload["schema_version"]
        if isinstance(sv, bool) or sv != EXPORT_SCHEMA_VERSION:
            raise ValueError("unsupported_schema_version")
    if has_s:
        s = payload["schema"]
        if isinstance(s, bool) or s != OVERRIDES_SCHEMA:
            raise ValueError("unsupported_schema_version")
    if has_sv and has_s and payload["schema_version"] != payload["schema"]:
        raise ValueError("unsupported_schema_version")


def _extract_raw_overrides_map(payload: Any) -> dict[Any, Any]:
    if not isinstance(payload, dict):
        raise ValueError("invalid_import_payload")
    _check_schema_version(payload)
    has_overrides = "overrides" in payload
    has_models = "models" in payload
    if has_overrides and has_models:
        raise ValueError("ambiguous_import_payload")
    if has_overrides:
        raw_map = payload["overrides"]
    elif has_models:
        raw_map = payload["models"]
    elif "schema_version" in payload or "schema" in payload:
        raise ValueError("invalid_import_payload")
    else:
        raw_map = payload
    if not isinstance(raw_map, dict):
        raise ValueError("invalid_import_payload")
    return raw_map


def _parse_import_payload(payload: Any) -> dict[str, dict[str, Any]]:
    raw_map = _extract_raw_overrides_map(payload)
    if len(raw_map) > MAX_IMPORT_ENTRIES:
        raise ValueError("too_many_overrides")
    parsed: dict[str, dict[str, Any]] = {}
    for raw_model, raw_spec in raw_map.items():
        model = validate_model_id(raw_model)
        if model in parsed:
            raise ValueError("duplicate_model_id")
        parsed[model] = _validate_override_entry(raw_spec)
    return dict(sorted(parsed.items()))


def _unwrap_existing_overrides(existing: Any) -> dict[str, dict[str, Any]]:
    if existing is None:
        return {}
    if not isinstance(existing, dict):
        raise ValueError("invalid_existing_overrides")
    if "overrides" in existing and isinstance(existing["overrides"], dict) and (
        "schema" in existing or "schema_version" in existing
    ):
        raw_map = existing["overrides"]
    elif "models" in existing and isinstance(existing["models"], dict) and (
        "schema" in existing or "schema_version" in existing
    ):
        raw_map = existing["models"]
    else:
        raw_map = existing
    clean: dict[str, dict[str, Any]] = {}
    for raw_model, raw_spec in raw_map.items():
        try:
            model = validate_model_id(raw_model)
        except ValueError:
            continue
        entry = _sanitize_entry(raw_spec)
        if entry is not None:
            clean[model] = entry
    return clean


def export_overrides_payload(
    overrides: dict[str, Any] | None = None,
    *,
    path: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Build a deterministic, portable, sorted JSON dict with no local paths.

    Accepts an in-memory store/mapping via ``overrides`` or reads from ``path``
    (defaulting to the configured overrides file). Strips timestamps, paths,
    and host metadata; all rates are finite non-negative numbers (``allow_nan=False``).
    """
    if overrides is None:
        store, _warning = _load_store_from_path(_resolve_path(path))
        source_map = store.get("overrides", {})
        clean: dict[str, dict[str, Any]] = {}
        for model in sorted(source_map.keys()):
            sanitized = _sanitize_entry(source_map[model])
            if sanitized is not None:
                clean[model] = _portable_entry(sanitized)
    else:
        clean = _parse_import_payload(overrides)
    return {
        "schema_version": EXPORT_SCHEMA_VERSION,
        "overrides": clean,
    }


def _plan_import(
    payload: Any,
    *,
    existing: dict[str, Any] | None = None,
    merge: bool = True,
) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    if not isinstance(merge, bool):
        raise ValueError("invalid_merge_flag")
    incoming = _parse_import_payload(payload)
    existing_map = _unwrap_existing_overrides(existing)

    added: list[str] = []
    updated: list[str] = []
    unchanged: list[str] = []
    resulting: dict[str, dict[str, Any]] = {}

    if merge:
        for model, entry in existing_map.items():
            if model not in incoming:
                resulting[model] = dict(entry)
        removed: list[str] = []
    else:
        removed = sorted(model for model in existing_map if model not in incoming)

    for model in sorted(incoming.keys()):
        inc_entry = incoming[model]
        if model not in existing_map:
            added.append(model)
            resulting[model] = dict(inc_entry)
        elif _comparable_entry(existing_map[model]) == _comparable_entry(inc_entry):
            unchanged.append(model)
            resulting[model] = dict(existing_map[model])
        else:
            updated.append(model)
            resulting[model] = dict(inc_entry)

    if len(resulting) > MAX_IMPORT_ENTRIES:
        raise ValueError("too_many_overrides")

    ordered_resulting = dict(sorted(resulting.items()))
    plan = {
        "schema_version": EXPORT_SCHEMA_VERSION,
        "merge": merge,
        "added": added,
        "updated": updated,
        "unchanged": unchanged,
        "removed": removed,
        "resulting_count": len(ordered_resulting),
        "has_changes": bool(added or updated or removed),
    }
    return plan, ordered_resulting


def plan_overrides_import(
    payload: Any,
    *,
    existing: dict[str, Any] | None = None,
    merge: bool = True,
) -> dict[str, Any]:
    """Validate an import payload and compute its diff without writing to disk."""
    plan, _resulting = _plan_import(payload, existing=existing, merge=merge)
    return plan


def import_overrides_payload(
    payload: Any,
    *,
    path: str | os.PathLike[str] | None = None,
    merge: bool = True,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Validate and optionally apply an overrides import payload atomically.

    When ``dry_run=True`` or when there are no changes, nothing is written to
    disk. Writes reuse the atomic ``0600`` store format.
    """
    if not isinstance(dry_run, bool):
        raise ValueError("invalid_dry_run_flag")
    # Validate payload strictly before touching or reading disk state.
    if not isinstance(merge, bool):
        raise ValueError("invalid_merge_flag")
    incoming = _parse_import_payload(payload)
    target_path = _resolve_path(path)
    existing_store, _warning = _load_store_from_path(target_path)
    plan, ordered_resulting = _plan_import(
        {"schema_version": EXPORT_SCHEMA_VERSION, "overrides": incoming},
        existing=existing_store,
        merge=merge,
    )

    if dry_run or not plan["has_changes"]:
        return {**plan, "dry_run": dry_run, "applied": False}

    ts = _utc_now()
    changed_models = set(plan["added"]) | set(plan["updated"])
    stored_overrides: dict[str, dict[str, Any]] = {}
    for model, entry in ordered_resulting.items():
        if model in changed_models:
            stored_overrides[model] = {**_portable_entry(entry), "updated_at": ts}
        else:
            sanitized = _sanitize_entry(entry)
            if sanitized is None:
                stored_overrides[model] = {**_portable_entry(entry), "updated_at": ts}
            else:
                stored_overrides[model] = sanitized

    store_payload = {
        "schema": OVERRIDES_SCHEMA,
        "updated_at": ts,
        "overrides": stored_overrides,
    }
    _atomic_write_payload(store_payload, target_path)
    return {**plan, "dry_run": False, "applied": True}


_PRESET_PACKS: dict[str, dict[str, Any]] = {
    "local-lmstudio": {
        "description": "Common local LM Studio GGUF/MLX models ($0/1M tokens)",
        "note": "Preset: local-lmstudio (local free)",
        "models": tuple(
            sorted(
                (
                    "deepseek-r1-distill-qwen-32b",
                    "lmstudio-community/deepseek-r1-distill-llama-8b",
                    "lmstudio-community/llama-3.3-70b-instruct-mlx",
                    "lmstudio-community/qwen2.5-coder-32b-instruct-gguf",
                    "mlx-community/qwen3-coder-30b-a3b-instruct-4bit",
                    "qwen2.5-coder-14b-instruct",
                )
            )
        ),
    },
    "local-ollama": {
        "description": "Common local Ollama coding and reasoning models ($0/1M tokens)",
        "note": "Preset: local-ollama (local free)",
        "models": tuple(
            sorted(
                (
                    "codellama:34b",
                    "deepseek-coder-v2",
                    "deepseek-r1:32b",
                    "llama3.3:70b",
                    "qwen2.5-coder:32b",
                    "qwen3-coder:30b",
                )
            )
        ),
    },
    "local-vllm": {
        "description": "Common self-hosted vLLM open-weights models ($0/1M tokens)",
        "note": "Preset: local-vllm (self-hosted free)",
        "models": tuple(
            sorted(
                (
                    "Qwen/Qwen2.5-Coder-32B-Instruct",
                    "Qwen/Qwen3-Coder-30B-A3B-Instruct",
                    "deepseek-ai/DeepSeek-R1-Distill-Qwen-32B",
                    "deepseek-ai/DeepSeek-V3",
                    "meta-llama/Llama-3.3-70B-Instruct",
                    "mistralai/Mistral-Small-24B-Instruct-2501",
                )
            )
        ),
    },
    "openrouter-free": {
        "description": "Common OpenRouter :free community models ($0/1M tokens)",
        "note": "Preset: openrouter-free (community free)",
        "models": tuple(
            sorted(
                (
                    "deepseek/deepseek-chat-v3-0324:free",
                    "deepseek/deepseek-r1:free",
                    "google/gemini-2.0-flash-exp:free",
                    "meta-llama/llama-3.3-70b-instruct:free",
                    "mistralai/mistral-small-3.1-24b-instruct:free",
                    "qwen/qwen-2.5-coder-32b-instruct:free",
                )
            )
        ),
    },
}


def list_preset_packs() -> list[dict[str, Any]]:
    """Return summaries of built-in local free-model pricing preset packs."""
    packs: list[dict[str, Any]] = []
    for name in sorted(_PRESET_PACKS.keys()):
        spec = _PRESET_PACKS[name]
        models = list(spec["models"])
        packs.append(
            {
                "name": name,
                "description": spec["description"],
                "model_count": len(models),
                "models": models,
            }
        )
    return packs


def preset_pack_payload(pack_name: str) -> dict[str, Any]:
    """Build a deterministic portable overrides payload for a built-in preset pack."""
    available = ", ".join(sorted(_PRESET_PACKS.keys()))
    if not isinstance(pack_name, str):
        raise ValueError(f"unknown preset pack {pack_name!r}; available: {available}")
    name = pack_name.strip()
    spec = _PRESET_PACKS.get(name)
    if spec is None:
        raise ValueError(f"unknown preset pack {pack_name!r}; available: {available}")
    note = spec["note"]
    raw_overrides = {model: free_tier_override(note=note) for model in spec["models"]}
    return export_overrides_payload({"overrides": raw_overrides})


def _parse_discount_pct(discount_pct: Any) -> Decimal:
    if isinstance(discount_pct, bool) or not isinstance(discount_pct, (int, float, Decimal, str)):
        raise ValueError("invalid_discount_pct")
    if isinstance(discount_pct, str):
        text = discount_pct.strip()
        if not text or len(text) > _MAX_RAW_RATE_LEN or "_" in text or not text.isascii():
            raise ValueError("invalid_discount_pct")
    elif isinstance(discount_pct, float):
        text = repr(discount_pct)
    else:
        text = str(discount_pct)
    if len(text) > _MAX_RAW_RATE_LEN or not text.isascii():
        raise ValueError("invalid_discount_pct")
    try:
        dec = Decimal(text)
    except InvalidOperation as exc:
        raise ValueError("invalid_discount_pct") from exc
    if not dec.is_finite() or dec <= 0 or dec > Decimal("100"):
        raise ValueError("invalid_discount_pct")
    return dec


def _scale_rate_value(value: float | int | Decimal, factor: Decimal) -> float:
    dec = _parse_rate_decimal(value)
    with localcontext() as ctx:
        ctx.prec = 50
        scaled = (dec * factor).quantize(_QUANT_6, rounding=ROUND_HALF_UP)
    num = float(scaled)
    return 0.0 if num == 0.0 else num


def _parse_payload_with_reasoning(payload: Any) -> dict[str, dict[str, Any]]:
    raw_map = _extract_raw_overrides_map(payload)
    parsed = _parse_import_payload(payload)
    raw_by_model: dict[str, dict[str, Any]] = {
        validate_model_id(raw_model): raw_spec
        for raw_model, raw_spec in raw_map.items()
    }
    result: dict[str, dict[str, Any]] = {}
    for model in sorted(parsed.keys()):
        entry = dict(parsed[model])
        raw_spec = raw_by_model[model]
        if "reasoning" in raw_spec:
            reasoning_val = validate_rate(raw_spec["reasoning"], allow_none=True)
            if entry["free"] and reasoning_val is not None and reasoning_val != 0.0:
                raise ValueError("free_rate_conflict")
            entry["reasoning"] = reasoning_val
        result[model] = entry
    return result


def scale_overrides_payload(
    payload: Any,
    *,
    discount_pct: int | float | Decimal | str,
) -> dict[str, Any]:
    """Return a new portable payload with all non-None rates discounted by ``discount_pct``.

    Uses exact ``Decimal`` arithmetic with ``factor = (100 - discount_pct) / 100``,
    rounds scaled rates to 6 decimal places, normalizes ``-0.0`` to ``0.0``,
    preserves ``note`` and optional ``reasoning`` rates, validates strictly using
    the import validator, and never mutates ``payload`` or writes to disk.
    """
    discount_dec = _parse_discount_pct(discount_pct)
    parsed = _parse_payload_with_reasoning(payload)

    with localcontext() as ctx:
        ctx.prec = 50
        factor = (Decimal("100") - discount_dec) / Decimal("100")

    scaled_overrides: dict[str, dict[str, Any]] = {}
    for model in sorted(parsed.keys()):
        entry = parsed[model]
        scaled_entry: dict[str, Any] = {}
        for field in _RATE_FIELDS:
            val = entry[field]
            scaled_entry[field] = None if val is None else _scale_rate_value(val, factor)
        scaled_entry["free"] = entry["free"]
        if "reasoning" in entry:
            reasoning_val = entry["reasoning"]
            if reasoning_val is None:
                scaled_entry["reasoning"] = None
            else:
                scaled_entry["reasoning"] = _scale_rate_value(reasoning_val, factor)
        note = entry.get("note")
        if note:
            scaled_entry["note"] = note
        scaled_overrides[model] = scaled_entry

    return {
        "schema_version": EXPORT_SCHEMA_VERSION,
        "overrides": scaled_overrides,
    }


def batch_api_discount_payload(
    payload: Any,
    *,
    note: str | None = None,
) -> dict[str, Any]:
    """Return a new portable payload with the standard 50% Batch API discount applied.

    Reuses :func:`scale_overrides_payload` with ``discount_pct=50``, never mutates
    ``payload``, and never writes to disk. When ``note`` is provided and non-empty
    after trimming, it is validated and applied to every entry in the returned copy.
    """
    clean_note = _validate_note(note) if note is not None else None
    scaled = scale_overrides_payload(payload, discount_pct=50)
    if clean_note:
        for entry in scaled["overrides"].values():
            entry["note"] = clean_note
    return scaled


def _dec_to_float(value: Decimal) -> float:
    num = float(value)
    return 0.0 if num == 0.0 else num


def diff_overrides_payloads(
    current_payload: Any,
    incoming_payload: Any,
) -> dict[str, Any]:
    """Pure read-only semantic diff between two pricing override payloads.

    Compares models and each rate field (``input``, ``output``, ``cache_read``,
    ``cache_write``, ``reasoning``) using exact ``Decimal`` arithmetic. Returns a
    deterministically sorted dict strictly serializable with
    ``json.dumps(..., allow_nan=False)`` and containing no local paths or host
    metadata. Never mutates input payloads or touches disk.
    """
    current_map = _parse_payload_with_reasoning(current_payload)
    incoming_map = _parse_payload_with_reasoning(incoming_payload)

    current_models = set(current_map.keys())
    incoming_models = set(incoming_map.keys())

    added = sorted(incoming_models - current_models)
    removed = sorted(current_models - incoming_models)
    common = sorted(current_models & incoming_models)

    changed: list[dict[str, Any]] = []
    unchanged_count = 0

    with localcontext() as ctx:
        ctx.prec = 50
        for model in common:
            cur_entry = current_map[model]
            inc_entry = incoming_map[model]
            field_diffs: dict[str, dict[str, float | None]] = {}
            for field in _DIFF_RATE_FIELDS:
                cur_raw = cur_entry.get(field)
                inc_raw = inc_entry.get(field)
                cur_dec = None if cur_raw is None else _parse_rate_decimal(cur_raw)
                inc_dec = None if inc_raw is None else _parse_rate_decimal(inc_raw)
                if cur_dec == inc_dec:
                    continue
                old_val = None if cur_dec is None else _dec_to_float(cur_dec)
                new_val = None if inc_dec is None else _dec_to_float(inc_dec)
                if cur_dec is None or inc_dec is None:
                    delta_val: float | None = None
                    pct_delta_val: float | None = None
                else:
                    delta_dec = (inc_dec - cur_dec).quantize(_QUANT_6, rounding=ROUND_HALF_UP)
                    delta_val = _dec_to_float(delta_dec)
                    if cur_dec == 0:
                        pct_delta_val = None
                    else:
                        pct_dec = ((inc_dec - cur_dec) * Decimal("100") / cur_dec).quantize(
                            _QUANT_6, rounding=ROUND_HALF_UP
                        )
                        pct_delta_val = _dec_to_float(pct_dec)
                field_diffs[field] = {
                    "old": old_val,
                    "new": new_val,
                    "delta": delta_val,
                    "pct_delta": pct_delta_val,
                }
            if field_diffs:
                changed.append({"model": model, "fields": field_diffs})
            else:
                unchanged_count += 1

    return {
        "added": added,
        "removed": removed,
        "changed": changed,
        "unchanged_count": unchanged_count,
        "summary": {
            "added_count": len(added),
            "removed_count": len(removed),
            "changed_count": len(changed),
            "unchanged_count": unchanged_count,
        },
    }


_COMPOSE_CONFLICT_MODES = ("last", "first", "error")
_COMPOSE_RATE_KEYS = ("input", "output", "cache_read", "cache_write", "free", "reasoning")


def _compose_rate_key(entry: dict[str, Any]) -> tuple[Any, ...]:
    return tuple(entry.get(key) for key in _COMPOSE_RATE_KEYS)


def compose_overrides_payloads(
    *payloads: Any,
    on_conflict: str = "last",
) -> dict[str, Any]:
    """Merge several override payloads (in order) into one portable payload.

    ``on_conflict`` decides what happens when the same model appears in more
    than one payload with *different* rates (``free`` flag, the four rate
    fields and ``reasoning`` are compared exactly; ``note`` is not):

    * ``"last"``  - the later payload wins (default);
    * ``"first"`` - the earlier payload is kept;
    * ``"error"`` - raise ``ValueError`` naming the model and the source indexes.

    Identical rates are never a conflict. The result is
    ``{"schema_version", "overrides", "conflicts"}``; it can be passed straight
    to :func:`plan_overrides_import` / :func:`import_overrides_payload` (the extra
    ``conflicts`` key is ignored there). Each conflict is
    ``{"model", "kept_source", "dropped_sources"}`` with 0-based indexes into
    ``payloads``. Pure: inputs are never mutated and nothing touches disk.
    """
    if not isinstance(on_conflict, str) or on_conflict not in _COMPOSE_CONFLICT_MODES:
        raise ValueError(
            f"invalid on_conflict {on_conflict!r}; expected one of: "
            + ", ".join(_COMPOSE_CONFLICT_MODES)
        )
    if not payloads:
        raise ValueError("compose_overrides_payloads needs at least one payload")

    sources: dict[str, list[tuple[int, dict[str, Any]]]] = {}
    for idx, payload in enumerate(payloads):
        try:
            parsed = _parse_payload_with_reasoning(payload)
        except ValueError as exc:
            raise ValueError(f"invalid payload at source index {idx}: {exc}") from exc
        for model, entry in parsed.items():
            sources.setdefault(model, []).append((idx, entry))

    merged: dict[str, dict[str, Any]] = {}
    conflicts: list[dict[str, Any]] = []
    for model in sorted(sources.keys()):
        candidates = sources[model]
        winner_idx, winner = candidates[0] if on_conflict == "first" else candidates[-1]
        win_key = _compose_rate_key(winner)
        dropped = [idx for idx, entry in candidates if _compose_rate_key(entry) != win_key]
        if dropped:
            if on_conflict == "error":
                differing = sorted({idx for idx, _entry in candidates})
                raise ValueError(
                    f"conflicting rates for model {model!r} across source indexes "
                    f"{differing}; use on_conflict='last' or 'first' to resolve"
                )
            conflicts.append(
                {
                    "model": model,
                    "kept_source": winner_idx,
                    "dropped_sources": dropped,
                }
            )
        merged[model] = copy.deepcopy(winner)

    if len(merged) > MAX_IMPORT_ENTRIES:
        raise ValueError(
            f"too many models after composing: {len(merged)} > {MAX_IMPORT_ENTRIES}"
        )
    return {
        "schema_version": EXPORT_SCHEMA_VERSION,
        "overrides": merged,
        "conflicts": conflicts,
    }


_MD_LANGS = ("en", "zh")
_MD_HEADERS = {
    "en": ("Model", "Input", "Output", "Cache read", "Cache write", "Reasoning", "Note"),
    "zh": ("模型", "输入", "输出", "缓存读取", "缓存写入", "推理", "备注"),
}
_MD_UNIT = {"en": "Unit: $/1M tokens", "zh": "单位：$/1M tokens"}
_MD_EMPTY = {"en": "_No pricing overrides._", "zh": "_暂无定价覆盖。_"}
_MD_FREE = {"en": "**Free**", "zh": "**免费**"}
_MD_NONE = {"en": "-", "zh": "—"}
_MD_MAX_TITLE_LEN = 120


def _md_base_clean(value: Any, lang: str) -> str:
    """Strip control/format/line-separator chars, collapse whitespace, ASCII-fold for EN."""
    out: list[str] = []
    for ch in str(value):
        cat = unicodedata.category(ch)
        if cat in ("Cc", "Zl", "Zp"):
            out.append(" ")
        elif cat == "Cf":
            continue
        elif cat == "Cs":
            out.append("\ufffd" if lang != "en" else "?")
        elif lang == "en" and ord(ch) > 0x7E:
            out.append(" " if ch.isspace() else "{U+%04X}" % ord(ch))
        else:
            out.append(ch)
    return " ".join("".join(out).split())


def _md_text_cell(value: Any, lang: str) -> str:
    text = _md_base_clean(value, lang).replace("`", "'")
    text = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    text = text.replace("\\", "\\\\").replace("|", "&#124;")
    for ch in "*_[]~$":
        text = text.replace(ch, "\\" + ch)
    return text


def _md_model_cell(model: str, lang: str) -> str:
    text = _md_base_clean(model, lang).replace("`", "'").replace("\\", "/")
    text = text.replace("|", "\\|") or "?"
    return "`" + text + "`"


def _md_rate_cell(value: Any, lang: str) -> str:
    if value is None:
        return _MD_NONE[lang]
    return "$" + format_rate_str(value)


def render_overrides_markdown(
    payload: Any,
    *,
    lang: str = "en",
    title: str | None = None,
) -> str:
    """Render an overrides payload as a GitHub-flavored Markdown review table.

    Columns: Model / Input / Output / Cache read / Cache write / Reasoning / Note,
    priced in ``$/1M tokens``, rows sorted by model name. Missing rates show ``-``
    (EN) or ``—`` (ZH); free models show ``$0`` plus a bold *Free* marker in Note.
    Cell text is sanitized against table injection (pipes, backticks, newlines,
    control chars, ``U+2028``/``U+2029``, HTML angle brackets); EN output is pure
    ASCII (hence ``cp1252``-safe). Pure: never mutates ``payload`` or touches disk.
    """
    if not isinstance(lang, str) or lang not in _MD_LANGS:
        raise ValueError(f"invalid lang {lang!r}; expected one of: " + ", ".join(_MD_LANGS))
    if title is not None and not isinstance(title, str):
        raise ValueError("title must be a string or None")
    parsed = _parse_payload_with_reasoning(payload)

    lines: list[str] = []
    if title is not None:
        clean_title = _md_text_cell(_md_base_clean(title, lang)[:_MD_MAX_TITLE_LEN], lang)
        if clean_title:
            lines.append("### " + clean_title)
            lines.append("")
    if not parsed:
        lines.append(_MD_EMPTY[lang])
        return "\n".join(lines) + "\n"

    lines.append(_MD_UNIT[lang])
    lines.append("")
    lines.append("| " + " | ".join(_MD_HEADERS[lang]) + " |")
    lines.append("| --- | ---: | ---: | ---: | ---: | ---: | --- |")
    for model in sorted(parsed.keys()):
        entry = parsed[model]
        note_parts: list[str] = []
        if entry.get("free") is True:
            note_parts.append(_MD_FREE[lang])
        note = entry.get("note")
        if note:
            note_parts.append(_md_text_cell(note, lang))
        cells = [_md_model_cell(model, lang)]
        for field in _DIFF_RATE_FIELDS:
            cells.append(_md_rate_cell(entry.get(field), lang))
        cells.append(" ".join(note_parts))
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines) + "\n"


_LINT_KNOWN_TOP_KEYS = frozenset(
    {"schema", "schema_version", "models", "overrides", "updated_at", "conflicts"}
)
_LINT_UNIT_LOW_THRESHOLD = Decimal("0.001")
_LINT_UNIT_HIGH_THRESHOLD = Decimal("500")
_LINT_ZERO = Decimal("0")
_LINT_FIRST_PARTY_PREFIXES = (
    "anthropic/",
    "openai/",
    "google/",
    "deepseek/",
    "xai/",
    "moonshot/",
    "qwen/",
    "cohere/",
    "mistralai/",
    "meta-llama/",
    "zhipu/",
    "zai/",
)
_LINT_ABS_PATH_RE = re.compile(r"^(?:[A-Za-z]:[\\/]|\\\\|/|~)")
_LINT_EMBEDDED_PATH_RE = re.compile(
    r"(?:[A-Za-z]:[\\/]|\\\\[^\s\\]+\\|(?:^|[\s'\"(=])(?:/(?:Users|home|var|tmp|etc|private|opt|root)/|~/))",
    re.IGNORECASE,
)
_LINT_ANSI_RE = re.compile(
    r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[PX^_][^\x1b]*\x1b\\|[@-Z\\-_])"
)


def _lint_clean_text(
    value: Any,
    *,
    max_len: int = MAX_MODEL_LEN,
    redact_paths: bool = False,
    redact_separators: bool = False,
) -> str:
    try:
        raw = value if isinstance(value, str) else str(value)
    except Exception:
        return "<invalid>"
    raw = _LINT_ANSI_RE.sub("", raw)
    out: list[str] = []
    for ch in raw:
        cat = unicodedata.category(ch)
        if cat in ("Cc", "Zl", "Zp"):
            out.append(" ")
        elif cat == "Cf":
            continue
        elif cat == "Cs":
            out.append("?")
        else:
            out.append(ch)
    cleaned = " ".join("".join(out).split())
    if redact_separators and ("/" in cleaned or "\\" in cleaned or cleaned.startswith("~")):
        return "<redacted>"
    if redact_paths and (_LINT_ABS_PATH_RE.match(cleaned) or _LINT_EMBEDDED_PATH_RE.search(cleaned)):
        return "<redacted>"
    return cleaned[:max_len]


def _lint_rate_error_reason(value: Any) -> tuple[str, str]:
    if isinstance(value, bool):
        return "boolean is not a valid rate", "布尔值不是有效费率"
    if isinstance(value, (float, Decimal)):
        try:
            is_finite = value.is_finite() if isinstance(value, Decimal) else (value == value and abs(value) != float("inf"))
        except Exception:
            is_finite = False
        if not is_finite:
            return "non-finite rate (NaN/Inf)", "非有限费率（NaN/Inf）"
        try:
            if value < 0:
                return "negative rate", "负数费率"
        except Exception:
            pass
    if isinstance(value, int) and not isinstance(value, bool) and value < 0:
        return "negative rate", "负数费率"
    if isinstance(value, str):
        low = value.strip().lower()
        if low in ("nan", "snan", "-nan", "+nan", "inf", "-inf", "+inf", "infinity", "-infinity", "+infinity"):
            return "non-finite rate (NaN/Inf)", "非有限费率（NaN/Inf）"
        if low.startswith("-"):
            return "negative rate", "负数费率"
    return "invalid rate value", "无效费率值"


def _lint_add_issue(
    issues: list[dict[str, Any]],
    severity: str,
    code: str,
    model: str | None,
    en: str,
    zh: str,
) -> None:
    issues.append(
        {
            "severity": severity,
            "code": code,
            "model": model,
            "en": _lint_clean_text(en, max_len=240),
            "zh": _lint_clean_text(zh, max_len=240),
        }
    )


def _lint_strip_known_prefix(base_key: str) -> str | None:
    for prefix in _LINT_FIRST_PARTY_PREFIXES:
        if base_key.startswith(prefix) and len(base_key) > len(prefix):
            return base_key[len(prefix):]
    return None


def _lint_check_collisions(
    issues: list[dict[str, Any]],
    valid_keys: list[str],
) -> None:
    by_base: dict[str, list[str]] = {}
    bare_bases: set[str] = set()
    prefixed_to_bare: dict[str, str] = {}
    for key in valid_keys:
        base = key.strip().lower()
        by_base.setdefault(base, []).append(key)
        bare = _lint_strip_known_prefix(base)
        if bare is None:
            bare_bases.add(base)
        else:
            prefixed_to_bare[base] = bare

    merged_groups: dict[str, set[str]] = {}
    consumed_bases: set[str] = set()
    for pref_base, bare in sorted(prefixed_to_bare.items()):
        if bare in bare_bases:
            group = merged_groups.setdefault(bare, set())
            group.update(by_base[bare])
            group.update(by_base[pref_base])
            consumed_bases.add(bare)
            consumed_bases.add(pref_base)

    for base, keys in sorted(by_base.items()):
        if base in consumed_bases:
            continue
        if len(keys) > 1:
            merged_groups[base] = set(keys)

    for canonical in sorted(merged_groups.keys()):
        colliding = sorted(
            _lint_clean_text(k, max_len=MAX_MODEL_LEN, redact_paths=True)
            for k in merged_groups[canonical]
        )
        safe_canon = _lint_clean_text(canonical, max_len=MAX_MODEL_LEN, redact_paths=True)
        joined = ", ".join(colliding[:6])
        if len(colliding) > 6:
            joined += ", ..."
        _lint_add_issue(
            issues,
            "warning",
            "normalized_key_collision",
            safe_canon,
            f"Multiple keys normalize to '{safe_canon}' and may overwrite each other: {joined}.",
            f"多个键归一化后均指向 '{safe_canon}'，可能互相覆盖：{joined}。",
        )


def _lint_model_rates(
    issues: list[dict[str, Any]],
    safe_model: str | None,
    parsed_rates: dict[str, Decimal | None],
) -> None:
    low_fields: list[str] = []
    high_fields: list[str] = []
    for field in _DIFF_RATE_FIELDS:
        dec = parsed_rates.get(field)
        if dec is None:
            continue
        if _LINT_ZERO < dec < _LINT_UNIT_LOW_THRESHOLD:
            low_fields.append(field)
        elif dec > _LINT_UNIT_HIGH_THRESHOLD:
            high_fields.append(field)

    if low_fields:
        fields_str = ", ".join(low_fields)
        _lint_add_issue(
            issues,
            "warning",
            "unit_scale_suspect_low",
            safe_model,
            f"Positive rate below $0.001/1M for {fields_str}; verify it is per-1M USD, not per-token.",
            f"{fields_str} 的正费率低于 $0.001/1M，请确认单位是美元/百万 Token 而非单 Token。",
        )
    if high_fields:
        fields_str = ", ".join(high_fields)
        _lint_add_issue(
            issues,
            "warning",
            "unit_scale_suspect_high",
            safe_model,
            f"Rate above $500/1M for {fields_str}; verify scale and currency (USD/1M tokens).",
            f"{fields_str} 的费率高于 $500/1M，请确认量级与币种（美元/百万 Token）。",
        )
    inp = parsed_rates.get("input")
    cr = parsed_rates.get("cache_read")
    if inp is not None and cr is not None and inp > _LINT_ZERO and cr > inp:
        _lint_add_issue(
            issues,
            "warning",
            "cache_read_exceeds_input",
            safe_model,
            "cache_read rate is higher than input rate; double-check if values are swapped.",
            "cache_read 单价高于 input 单价，请检查是否填反。",
        )


def lint_overrides_payload(payload: Any) -> dict[str, Any]:
    """Read-only offline linter for a parsed pricing overrides payload.

    Returns ``{"ok": bool, "error_count": int, "warning_count": int, "issues": [...]}``
    where each issue carries ``severity``, ``code``, ``model``, ``en``, and ``zh``.
    Never accesses disk or network, never mutates ``payload``, never raises, and
    always emits strictly finite JSON-serializable output (``allow_nan=False``).
    """
    issues: list[dict[str, Any]] = []
    try:
        if not isinstance(payload, dict):
            _lint_add_issue(
                issues,
                "error",
                "invalid_payload",
                None,
                "Top-level payload must be a JSON object.",
                "顶层配置必须是 JSON 对象。",
            )
            return _finalize_lint_result(issues)

        has_sv = "schema_version" in payload
        has_s = "schema" in payload
        has_overrides = "overrides" in payload
        has_models = "models" in payload
        is_wrapped = any(
            isinstance(key, str) and key in _LINT_KNOWN_TOP_KEYS for key in payload.keys()
        )

        schema_invalid = False
        if has_sv:
            sv = payload["schema_version"]
            if isinstance(sv, bool) or sv != EXPORT_SCHEMA_VERSION:
                schema_invalid = True
        if has_s:
            s = payload["schema"]
            if isinstance(s, bool) or s != OVERRIDES_SCHEMA:
                schema_invalid = True
        if has_sv and has_s and not schema_invalid and payload["schema_version"] != payload["schema"]:
            schema_invalid = True
        if schema_invalid:
            _lint_add_issue(
                issues,
                "error",
                "invalid_schema_version",
                None,
                f"Unsupported schema version; expected {EXPORT_SCHEMA_VERSION}.",
                f"不支持的 schema 版本，应为 {EXPORT_SCHEMA_VERSION}。",
            )

        if is_wrapped:
            for key in payload.keys():
                if not isinstance(key, str) or key not in _LINT_KNOWN_TOP_KEYS:
                    safe_key = _lint_clean_text(key, max_len=40, redact_separators=True)
                    _lint_add_issue(
                        issues,
                        "warning",
                        "unknown_top_level_key",
                        None,
                        f"Unrecognized top-level key '{safe_key}' (possible typo).",
                        f"未识别的顶层字段 '{safe_key}'（可能存在拼写错误）。",
                    )

        if has_overrides and has_models:
            _lint_add_issue(
                issues,
                "error",
                "ambiguous_payload",
                None,
                "Payload cannot contain both 'overrides' and 'models'.",
                "配置不能同时包含 'overrides' 和 'models'。",
            )
            return _finalize_lint_result(issues)

        if has_overrides:
            raw_map = payload["overrides"]
            map_name = "overrides"
        elif has_models:
            raw_map = payload["models"]
            map_name = "models"
        elif is_wrapped:
            _lint_add_issue(
                issues,
                "error",
                "missing_models",
                None,
                "Payload is missing a 'models' or 'overrides' mapping.",
                "配置缺少 'models' 或 'overrides' 映射。",
            )
            return _finalize_lint_result(issues)
        else:
            raw_map = payload
            map_name = "models"

        if not isinstance(raw_map, dict):
            _lint_add_issue(
                issues,
                "error",
                "invalid_models",
                None,
                f"'{map_name}' must be a JSON object mapping model IDs to rates.",
                f"'{map_name}' 必须是模型 ID 到费率的 JSON 对象。",
            )
            return _finalize_lint_result(issues)

        valid_keys: list[str] = []
        for raw_model, raw_spec in raw_map.items():
            safe_model: str | None
            if not isinstance(raw_model, str):
                safe_model = None
                _lint_add_issue(
                    issues,
                    "error",
                    "invalid_model_id",
                    None,
                    "Model ID must be a non-empty string.",
                    "模型 ID 必须是非空字符串。",
                )
            else:
                cleaned_model = _lint_clean_text(raw_model, max_len=MAX_MODEL_LEN, redact_paths=True)
                safe_model = cleaned_model or None
                try:
                    validate_model_id(raw_model)
                    valid_keys.append(raw_model)
                except ValueError:
                    _lint_add_issue(
                        issues,
                        "error",
                        "invalid_model_id",
                        safe_model,
                        "Invalid model ID (empty, too long, or contains control characters).",
                        "无效的模型 ID（为空、过长或包含控制字符）。",
                    )

            parsed_rates: dict[str, Decimal | None] = {}
            if isinstance(raw_spec, dict):
                raw_free = raw_spec.get("free", False)
                is_free = raw_free is True
                if "free" in raw_spec and not isinstance(raw_free, bool):
                    _lint_add_issue(
                        issues,
                        "error",
                        "invalid_free_flag",
                        safe_model,
                        "'free' must be a boolean.",
                        "'free' 必须是布尔值。",
                    )
                for field in _DIFF_RATE_FIELDS:
                    val = raw_spec.get(field)
                    if val is None:
                        if not is_free and field in ("input", "output"):
                            _lint_add_issue(
                                issues,
                                "error",
                                "invalid_rate",
                                safe_model,
                                f"Missing required rate '{field}'.",
                                f"缺少必填费率 '{field}'。",
                            )
                        parsed_rates[field] = None
                        continue
                    try:
                        dec = _parse_rate_decimal(val)
                    except ValueError:
                        reason_en, reason_zh = _lint_rate_error_reason(val)
                        _lint_add_issue(
                            issues,
                            "error",
                            "invalid_rate",
                            safe_model,
                            f"Invalid rate for '{field}': {reason_en}.",
                            f"'{field}' 费率无效：{reason_zh}。",
                        )
                        continue
                    if is_free and dec != _LINT_ZERO:
                        _lint_add_issue(
                            issues,
                            "error",
                            "free_rate_conflict",
                            safe_model,
                            f"Model marked free must not set non-zero '{field}' rate.",
                            f"标记为免费的模型的 '{field}' 费率不能非零。",
                        )
                    parsed_rates[field] = dec
            elif isinstance(raw_spec, (list, tuple)):
                if len(raw_spec) != 5:
                    _lint_add_issue(
                        issues,
                        "error",
                        "invalid_rate_structure",
                        safe_model,
                        "Rate list must have exactly 5 elements [input, output, cache_read, cache_write, reasoning].",
                        "费率列表必须包含 5 个元素 [input, output, cache_read, cache_write, reasoning]。",
                    )
                else:
                    for field, val in zip(_DIFF_RATE_FIELDS, raw_spec):
                        if val is None:
                            if field in ("input", "output"):
                                _lint_add_issue(
                                    issues,
                                    "error",
                                    "invalid_rate",
                                    safe_model,
                                    f"Missing required rate '{field}'.",
                                    f"缺少必填费率 '{field}'。",
                                )
                            parsed_rates[field] = None
                            continue
                        try:
                            parsed_rates[field] = _parse_rate_decimal(val)
                        except ValueError:
                            reason_en, reason_zh = _lint_rate_error_reason(val)
                            _lint_add_issue(
                                issues,
                                "error",
                                "invalid_rate",
                                safe_model,
                                f"Invalid rate for '{field}': {reason_en}.",
                                f"'{field}' 费率无效：{reason_zh}。",
                            )
            else:
                _lint_add_issue(
                    issues,
                    "error",
                    "invalid_rate_structure",
                    safe_model,
                    "Model entry must be a rate object or a 5-element rate list.",
                    "模型条目必须是费率对象或 5 元素费率列表。",
                )

            _lint_model_rates(issues, safe_model, parsed_rates)

        _lint_check_collisions(issues, valid_keys)
    except Exception:
        _lint_add_issue(
            issues,
            "error",
            "invalid_payload",
            None,
            "Payload could not be validated safely.",
            "无法安全校验该配置。",
        )

    return _finalize_lint_result(issues)


def _finalize_lint_result(issues: list[dict[str, Any]]) -> dict[str, Any]:
    issues.sort(
        key=lambda item: (
            0 if item["severity"] == "error" else 1,
            item["code"],
            item["model"] or "",
            item["en"],
        )
    )
    error_count = sum(1 for item in issues if item["severity"] == "error")
    warning_count = len(issues) - error_count
    return {
        "ok": error_count == 0,
        "error_count": error_count,
        "warning_count": warning_count,
        "issues": issues,
    }


# ---------------------------------------------------------------------------
# Red-team Markdown sanitizer + Lint card + Discount tiers matrix
# ---------------------------------------------------------------------------

_RT_ANSI_RE = re.compile(
    r"\x1b(?:"
    r"\[[0-?]*[ -/]*[@-~]?"
    r"|\][^\x07\x1b]*(?:\x07|\x1b\\)?"
    r"|[PX^_][^\x1b]*(?:\x1b\\)?"
    r"|[()*+][ -~]?"
    r"|[@-Z\\-_]"
    r")"
)
_RT_C1_ESC_RE = re.compile(
    r"\x9b[0-?]*[ -/]*[@-~]?"
    r"|\x9d[^\x07\x1b\x9c]*(?:\x07|\x1b\\|\x9c)?"
    r"|[\x90\x98\x9e\x9f][^\x1b\x9c]*(?:\x1b\\|\x9c)?"
)
_RT_PATH_ANCHOR_RE = re.compile(
    r"(?i)(?:"
    r"\bfile:(?://|/)"
    r"|(?<![A-Za-z0-9:])(?:\\\\|//)"
    r"|(?<![A-Za-z0-9_])[A-Za-z]:[\\/]"
    r"|(?<![A-Za-z0-9._:-])~[A-Za-z0-9._-]*[\\/]"
    r"|(?<![A-Za-z0-9._:/-])/(?:Users|home|private|tmp|var|etc|opt|mnt|Volumes|srv|root|proc|sys|usr|lib|bin)/"
    r"|\\(?:Users|home|private|tmp|var|etc|opt|root|Library|System)\\"
    r"|(?<![A-Za-z0-9._:/-])/(?=[^\s\\/`\"'<>|,;\[\]\n]+/)"
    r")"
)
_RT_PATH_HARD_STOP = frozenset("`\"'<>|,;[]\n\r")
_RT_EXT_RE = re.compile(r"\.[A-Za-z0-9]{1,8}\Z")
_RT_KNOWN_FILE_EXT_RE = re.compile(
    r"\.(?:py|js|ts|tsx|jsx|md|sh|db|sqlite|gz|log|txt|yml|yaml|toml|csv|xml|"
    r"html|css|pdf|xlsx|docx|pem|key|env|cfg|ini|conf|zip|tar|bin|exe|json|jsonl)\Z"
)
_RT_ARCH_TAG_RE = re.compile(r"(?i)\A\((?:x86|x64|arm64|32-bit|64-bit)\)\Z")
_RT_URL_START_RE = re.compile(r"(?i)(?:https?|ftp|file):")
_RT_NEW_PATH_WORD_RE = re.compile(r"(?i)\A(?:https?:|ftp:|file:|[A-Za-z]:[\\/]|~|[\\/])")
_RT_DATE_START_RE = re.compile(r"\d{4}/\d{2}/\d{2}(?:\Z|[\s`\"'<>|,;\])])")
_RT_PROSE_STOP_WORDS = frozenset(
    {
        "and", "or", "vs", "with", "for", "from", "into", "onto", "over", "under",
        "at", "by", "in", "of", "on", "to", "as", "is", "are", "was", "were",
        "see", "use", "via", "not", "but", "then", "than", "the", "this", "that",
    }
)
_RT_WS_RE = re.compile(r"\s+")


def _rt_after_slash_looks_like_path_cont(text: str, after_sep: int) -> bool:
    """Return True if the segment after '/' continues a filesystem path rather than vendor/model."""
    n = len(text)
    scan = after_sep
    for _ in range(3):
        w_start = scan
        while scan < n and text[scan] not in "/\\" and text[scan] not in _RT_PATH_HARD_STOP and not text[scan].isspace():
            scan += 1
        if scan == w_start:
            return False
        word = text[w_start:scan]
        if scan < n and text[scan] in "/\\":
            return True
        if _RT_EXT_RE.search(word) or "_" in word:
            return True
        if scan >= n or text[scan] != " ":
            return False
        while scan < n and text[scan] == " ":
            scan += 1
    return False


def _rt_consume_path(text: str, anchor_start: int, pos: int, *, is_file_uri: bool, sep_hint: str) -> int:
    """Advance past a matched filesystem path in strict linear time."""
    n = len(text)
    if is_file_uri and pos < n and text[pos] in "/\\":
        pos += 1
    end = pos
    had_dir_sep = sep_hint != ""

    while pos < n:
        ch = text[pos]
        if ch in _RT_PATH_HARD_STOP or ch.isspace():
            break
        if ch in "/\\":
            if not is_file_uri and not had_dir_sep:
                break
            pos += 1
            end = pos
            had_dir_sep = True
            continue

        # Collect up to 5 space-separated words looking for a directory separator.
        words: list[tuple[int, int]] = []
        scan = pos
        found_sep = False
        sep_char = ""

        for _ in range(5):
            w_start = scan
            while scan < n and text[scan] not in "/\\" and text[scan] not in _RT_PATH_HARD_STOP and not text[scan].isspace():
                scan += 1
            if scan == w_start:
                break
            words.append((w_start, scan))

            if scan < n and text[scan] in "/\\":
                found_sep = True
                sep_char = text[scan]
                break

            if scan >= n or text[scan] in _RT_PATH_HARD_STOP:
                break

            # Peek across a single space to see if the next word continues this path segment.
            sp = scan
            while sp < n and text[sp] == " ":
                sp += 1
            if sp >= n or text[sp] in _RT_PATH_HARD_STOP or text[sp] in "/\\" or text[sp].isspace():
                break
            scan = sp

        if not words:
            break

        if found_sep:
            # Guard against swallowing prose, dates, URLs, or vendor/model IDs after a filename.
            cut_idx = -1
            if len(words) > 1:
                for idx in range(len(words) - 1):
                    w_txt = text[words[idx][0]:words[idx][1]]
                    nxt_start = words[idx + 1][0]
                    nxt_txt = text[nxt_start:words[idx + 1][1]]
                    nxt_low = nxt_txt.lower()
                    if (
                        nxt_txt.startswith("~")
                        or _RT_DATE_START_RE.match(text, nxt_start)
                        or (idx + 1 == len(words) - 1 and (nxt_low + "/") in _LINT_FIRST_PARTY_PREFIXES)
                    ):
                        cut_idx = idx
                        break
                    if not _RT_EXT_RE.search(w_txt):
                        continue
                    if (
                        nxt_low in _RT_PROSE_STOP_WORDS
                        or _RT_URL_START_RE.match(nxt_txt)
                        or (sep_hint == "\\" and sep_char == "/")
                        or (
                            idx + 1 == len(words) - 1
                            and sep_char == "/"
                            and _RT_KNOWN_FILE_EXT_RE.search(w_txt)
                            and not _rt_after_slash_looks_like_path_cont(text, scan + 1)
                        )
                    ):
                        cut_idx = idx
                        break

            if cut_idx >= 0:
                end = words[cut_idx][1]
                break

            # Also check if the very last word starts a URL or date (e.g. "file.txt https://...").
            last_start = words[-1][0]
            last_txt = text[last_start:words[-1][1]]
            if len(words) > 1 and (_RT_URL_START_RE.match(last_txt) or _RT_DATE_START_RE.match(text, last_start)):
                end = words[0][1]
                break

            # Accept this directory segment and advance past the separator.
            pos = scan + 1
            end = pos
            had_dir_sep = True
            if not sep_hint:
                sep_hint = sep_char
            continue

        # No separator within 5 words: treat as the final tail segment.
        w0_txt = text[words[0][0]:words[0][1]]
        end = words[0][1]
        if not _RT_EXT_RE.search(w0_txt) and len(words) >= 2:
            for k in range(1, len(words)):
                wk_start = words[k][0]
                wk_txt = text[wk_start:words[k][1]]
                if _RT_NEW_PATH_WORD_RE.match(wk_txt) or _RT_DATE_START_RE.match(text, wk_start):
                    break
                if _RT_ARCH_TAG_RE.match(wk_txt):
                    end = words[k][1]
                elif _RT_EXT_RE.search(wk_txt) and not wk_txt.startswith("."):
                    end = words[k][1]
        break

    # Do not swallow unmatched trailing ')' from markdown wrappers like ([path]).
    while end > anchor_start and text[end - 1] == ")":
        segment = text[anchor_start:end]
        if segment.count(")") > segment.count("("):
            end -= 1
        else:
            break
    return end


def _rt_redact_paths(text: str) -> str:
    if not text:
        return text
    out: list[str] = []
    cursor = 0
    n = len(text)
    while cursor < n:
        match = _RT_PATH_ANCHOR_RE.search(text, cursor)
        if match is None:
            out.append(text[cursor:])
            break
        start = match.start()
        m_end = match.end()
        matched = match.group(0)
        is_file_uri = matched[:5].lower() == "file:"
        if matched.startswith("\\\\"):
            sep_hint = "\\"
        elif matched.startswith("//"):
            sep_hint = "/"
        elif matched[-1] in "/\\" and not is_file_uri:
            sep_hint = matched[-1]
        else:
            sep_hint = ""
        path_end = _rt_consume_path(text, start, m_end, is_file_uri=is_file_uri, sep_hint=sep_hint)
        out.append(text[cursor:start])
        out.append("[path]")
        cursor = max(path_end, m_end)
    return "".join(out)

_DISCOUNT_TIERS_SCHEMA = "tokens.pricing_discount_tiers.v1"
_DISCOUNT_RATE_LABELS = {
    "en": {
        "input": "input",
        "output": "output",
        "cache_read": "cache_read",
        "cache_write": "cache_write",
        "reasoning": "reasoning",
    },
    "zh": {
        "input": "输入",
        "output": "输出",
        "cache_read": "缓存读取",
        "cache_write": "缓存写入",
        "reasoning": "推理",
    },
}


def _rt_strip_and_redact(value: Any, lang: str, *, redact_paths: bool = True) -> str:
    try:
        raw = value if isinstance(value, str) else str(value)
    except Exception:
        return "<invalid>"
    cleaned = _RT_ANSI_RE.sub("", raw)
    cleaned = _RT_C1_ESC_RE.sub("", cleaned)
    out: list[str] = []
    for ch in cleaned:
        cat = unicodedata.category(ch)
        if cat in ("Cc", "Zl", "Zp"):
            out.append(" ")
        elif cat == "Cf":
            continue
        elif cat == "Cs":
            out.append("\ufffd" if lang != "en" else "?")
        else:
            out.append(ch)
    cleaned = _RT_WS_RE.sub(" ", "".join(out)).strip()
    if redact_paths and cleaned:
        cleaned = _rt_redact_paths(cleaned)
    if lang == "en":
        folded: list[str] = []
        for ch in cleaned:
            if ord(ch) > 0x7E:
                folded.append(" " if ch.isspace() else "{U+%04X}" % ord(ch))
            else:
                folded.append(ch)
        cleaned = _RT_WS_RE.sub(" ", "".join(folded)).strip()
    return cleaned


def _rt_md_cell(value: Any, lang: str, *, fallback: str = "", redact_paths: bool = True) -> str:
    if value is None:
        return fallback
    cleaned = _rt_strip_and_redact(value, lang, redact_paths=redact_paths)
    if not cleaned:
        return fallback
    cleaned = cleaned.replace("`", "'")
    # Escape backslashes before pipes so `\|` cannot break out of a GFM cell.
    return cleaned.replace("\\", "\\\\").replace("|", "\\|")


def _rt_md_code_cell(value: Any, lang: str, *, fallback: str) -> str:
    if value is None:
        return fallback
    cleaned = _rt_md_cell(value, lang, fallback="", redact_paths=True)
    if not cleaned:
        return fallback
    return "`" + cleaned + "`"


def _safe_nonneg_int(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    if value < 0:
        return None
    return value


def _validate_md_lang(lang: Any) -> str:
    if not isinstance(lang, str) or lang not in _MD_LANGS:
        raise ValueError(f"invalid lang {lang!r}; expected one of: " + ", ".join(_MD_LANGS))
    return lang


def render_lint_markdown(lint_result: Any, *, lang: str = "en") -> str:
    """Render a ``lint_overrides_payload()`` dict as an EN/ZH Markdown diagnostic card.

    Safely degrades malformed / ``None`` / non-dict inputs and guards summary counters
    against ``bool``/``NaN``/``Inf``/negative/string pollution. Applies red-team
    sanitization (7-bit & 8-bit C1 ANSI including unterminated OSC/DCS/APC/PM/SOS and
    3-byte charset escapes, bidi/``Cf``, C0/C1/line separators, embedded paths while
    preserving URLs, ``vendor/model`` IDs and ``YYYY/MM/DD`` dates, backticks, and
    ``\\``-before-``|`` table escaping). EN output is pure ASCII (``cp1252``-safe).
    Never mutates ``lint_result``.
    """
    _validate_md_lang(lang)
    dash = _MD_NONE[lang]

    if not isinstance(lint_result, dict):
        if lang == "en":
            return "\n".join(
                (
                    "### Pricing Overrides Lint [FAIL]",
                    "",
                    "Checked models: -; Errors: -; Warnings: -",
                    "",
                    "Malformed lint result: expected a JSON object.",
                )
            ) + "\n"
        return "\n".join(
            (
                "### 定价覆盖校验 [失败]",
                "",
                "已检查模型：—；错误：—；警告：—",
                "",
                "校验结果格式异常：预期为 JSON 对象。",
            )
        ) + "\n"

    raw_issues = lint_result.get("issues")
    issue_rows: list[tuple[str, str, str, str, str]] = []
    issue_errors = 0
    issue_warnings = 0
    if isinstance(raw_issues, list):
        for item in raw_issues:
            if not isinstance(item, dict):
                issue_errors += 1
                issue_rows.append(
                    (
                        "error",
                        "ERROR" if lang == "en" else "错误",
                        "`invalid_issue`",
                        dash,
                        "Malformed issue entry." if lang == "en" else "畸形问题条目。",
                    )
                )
                continue
            raw_sev = item.get("severity")
            sev_norm = raw_sev.strip().lower() if isinstance(raw_sev, str) else ""
            if sev_norm == "error":
                issue_errors += 1
                sev_label = "ERROR" if lang == "en" else "错误"
            elif sev_norm == "warning":
                issue_warnings += 1
                sev_label = "WARNING" if lang == "en" else "警告"
            else:
                sev_label = _rt_md_cell(raw_sev, lang, fallback="UNKNOWN" if lang == "en" else "未知")
            code_cell = _rt_md_code_cell(item.get("code"), lang, fallback=dash)
            model_cell = _rt_md_code_cell(item.get("model"), lang, fallback=dash)
            if lang == "en":
                raw_msg = item.get("en")
                if raw_msg is None or (isinstance(raw_msg, str) and not raw_msg.strip()):
                    raw_msg = item.get("message")
                if raw_msg is None or (isinstance(raw_msg, str) and not raw_msg.strip()):
                    raw_msg = item.get("zh")
            else:
                raw_msg = item.get("zh")
                if raw_msg is None or (isinstance(raw_msg, str) and not raw_msg.strip()):
                    raw_msg = item.get("message")
                if raw_msg is None or (isinstance(raw_msg, str) and not raw_msg.strip()):
                    raw_msg = item.get("en")
            msg_cell = _rt_md_cell(raw_msg, lang, fallback=dash)
            issue_rows.append((sev_norm, sev_label, code_cell, model_cell, msg_cell))

    checked_models = _safe_nonneg_int(lint_result.get("checked_models"))
    raw_err_count = _safe_nonneg_int(lint_result.get("error_count"))
    raw_warn_count = _safe_nonneg_int(lint_result.get("warning_count"))
    errors = issue_errors if raw_err_count is None else max(raw_err_count, issue_errors)
    warnings = issue_warnings if raw_warn_count is None else max(raw_warn_count, issue_warnings)
    ok_flag = lint_result.get("ok")

    if errors > 0 or ok_flag is False:
        status = "FAIL" if lang == "en" else "失败"
        state = "fail"
    elif warnings > 0:
        status = "WARN" if lang == "en" else "警告"
        state = "warn"
    else:
        status = "PASS" if lang == "en" else "通过"
        state = "pass"

    checked_str = dash if checked_models is None else str(checked_models)
    if lang == "en":
        lines = [
            f"### Pricing Overrides Lint [{status}]",
            "",
            f"Checked models: {checked_str}; Errors: {errors}; Warnings: {warnings}",
            "",
        ]
    else:
        lines = [
            f"### 定价覆盖校验 [{status}]",
            "",
            f"已检查模型：{checked_str}；错误：{errors}；警告：{warnings}",
            "",
        ]

    if issue_rows:
        if lang == "en":
            lines.append("| Severity | Code | Model | Message |")
        else:
            lines.append("| 级别 | 错误码 | 模型 | 说明 |")
        lines.append("| --- | --- | --- | --- |")
        for _sev_norm, sev_label, code_cell, model_cell, msg_cell in issue_rows:
            lines.append(f"| {sev_label} | {code_cell} | {model_cell} | {msg_cell} |")
    else:
        if state == "pass":
            lines.append(
                "All checks passed with no issues."
                if lang == "en"
                else "全部检查已通过，未发现问题。"
            )
        elif state == "warn":
            lines.append(
                "Warnings were reported, but no issue details were provided."
                if lang == "en"
                else "存在警告，但未提供具体问题详情。"
            )
        else:
            lines.append(
                "Validation failed, but no issue details were provided."
                if lang == "en"
                else "校验未通过，但未提供具体问题详情。"
            )

    return "\n".join(lines) + "\n"


def _parse_tier_pct(value: Any) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        raise ValueError("invalid_discount_tier")
    if isinstance(value, float):
        text = repr(value)
    else:
        text = str(value)
    try:
        dec = Decimal(text)
    except InvalidOperation as exc:
        raise ValueError("invalid_discount_tier") from exc
    if not dec.is_finite() or dec < _LINT_ZERO or dec >= Decimal("100"):
        raise ValueError("invalid_discount_tier")
    return dec


def _format_tier_number(dec: Decimal) -> int | float:
    if dec == dec.to_integral_value():
        return int(dec)
    return _dec_to_float(dec)


def _format_tier_pct_str(value: Any, lang: str) -> str | None:
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        return None
    try:
        dec = Decimal(repr(value)) if isinstance(value, float) else Decimal(str(value))
    except InvalidOperation:
        return None
    if not dec.is_finite() or dec < _LINT_ZERO or dec >= Decimal("100"):
        return None
    if dec == _LINT_ZERO:
        return "0% (Base)" if lang == "en" else "0% (基线)"
    fixed = format(dec, "f")
    if "." in fixed:
        fixed = fixed.rstrip("0").rstrip(".") or "0"
    return f"-{fixed}%"


def suggest_discount_tiers(
    payload: Any,
    *,
    tiers: Iterable[float | int | Decimal] = (10, 20, 30, 50),
    include_baseline: bool = True,
) -> dict[str, Any]:
    """Compute an offline enterprise / Batch discount tier pricing matrix.

    Reuses ``_parse_payload_with_reasoning()`` and exact ``Decimal`` scaling
    semantics (``factor = (100 - pct) / 100``, rounded to 6 decimal places,
    no ``-0.0``, strictly ``allow_nan=False`` JSON-safe). Never mutates ``payload``.
    """
    if not isinstance(include_baseline, bool):
        raise ValueError("invalid_include_baseline")
    if tiers is None or isinstance(tiers, (str, bytes, bytearray, dict)):
        raise ValueError("invalid_discount_tiers")
    try:
        tier_iter = iter(tiers)
    except TypeError as exc:
        raise ValueError("invalid_discount_tiers") from exc

    tier_decs: dict[Decimal, Decimal] = {}
    for raw in tier_iter:
        dec = _parse_tier_pct(raw)
        key = _LINT_ZERO if dec == _LINT_ZERO else dec
        if key not in tier_decs:
            tier_decs[key] = key

    if include_baseline and _LINT_ZERO not in tier_decs:
        tier_decs[_LINT_ZERO] = _LINT_ZERO

    if not tier_decs:
        raise ValueError("empty_discount_tiers")

    sorted_decs = [tier_decs[k] for k in sorted(tier_decs.keys())]
    parsed = _parse_payload_with_reasoning(payload)

    tier_specs: list[tuple[int | float, Decimal, float]] = []
    with localcontext() as ctx:
        ctx.prec = 50
        for dec in sorted_decs:
            pct_out = _format_tier_number(dec)
            factor_dec = (Decimal("100") - dec) / Decimal("100")
            factor_out = _dec_to_float(factor_dec)
            tier_specs.append((pct_out, factor_dec, factor_out))

    models_out: dict[str, dict[str, Any]] = {}
    for model in sorted(parsed.keys()):
        entry = parsed[model]
        rate_keys = [field for field in _DIFF_RATE_FIELDS if field in entry]
        model_tiers: list[dict[str, Any]] = []
        for pct_out, factor_dec, factor_out in tier_specs:
            rates: dict[str, float | None] = {}
            for field in rate_keys:
                val = entry[field]
                rates[field] = None if val is None else _scale_rate_value(val, factor_dec)
            model_tiers.append(
                {
                    "discount_pct": pct_out,
                    "factor": factor_out,
                    "rates": rates,
                }
            )
        models_out[model] = {"tiers": model_tiers}

    return {
        "schema": _DISCOUNT_TIERS_SCHEMA,
        "tiers_pct": [pct for pct, _fdec, _fout in tier_specs],
        "model_count": len(models_out),
        "models": models_out,
    }


def _safe_tier_rate_cell(value: Any, lang: str) -> str:
    dash = _MD_NONE[lang]
    if value is None:
        return dash
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        return dash
    try:
        return "$" + format_rate_str(value)
    except ValueError:
        return dash


def render_discount_tiers_markdown(matrix: Any, *, lang: str = "en") -> str:
    """Render a ``suggest_discount_tiers()`` matrix as an EN/ZH Markdown comparison table.

    Applies full red-team sanitization (ANSI/C1/unterminated escapes, bidi/``Cf``,
    path redaction preserving URLs/``vendor/model``/dates, backticks, and ``\\``-before-``|``
    table escaping). Safely degrades malformed inputs. EN output is pure ASCII
    (``cp1252``-safe). Never mutates ``matrix``.
    """
    _validate_md_lang(lang)
    title = "### Pricing Discount Tiers" if lang == "en" else "### 定价折扣阶梯"
    unit = "Unit: USD / 1M tokens" if lang == "en" else "单位：USD / 1M tokens"
    dash = _MD_NONE[lang]

    if not isinstance(matrix, dict):
        msg = (
            "Malformed discount tiers matrix: expected a JSON object."
            if lang == "en"
            else "折扣阶梯矩阵格式异常：预期为 JSON 对象。"
        )
        return "\n".join((title, "", msg)) + "\n"

    raw_tiers = matrix.get("tiers_pct")
    raw_models = matrix.get("models")
    if not isinstance(raw_tiers, list) or not isinstance(raw_models, dict):
        msg = (
            "Malformed discount tiers matrix: missing tiers_pct or models."
            if lang == "en"
            else "折扣阶梯矩阵格式异常：缺少 tiers_pct 或 models。"
        )
        return "\n".join((title, "", msg)) + "\n"

    if not raw_models or not raw_tiers:
        msg = "_No models to display._" if lang == "en" else "_暂无可展示的模型。_"
        return "\n".join((title, "", unit, "", msg)) + "\n"

    tier_headers: list[str] = []
    for raw_pct in raw_tiers:
        formatted = _format_tier_pct_str(raw_pct, lang)
        if formatted is not None:
            tier_headers.append(formatted)
        elif isinstance(raw_pct, (bool, int, float, Decimal)):
            tier_headers.append(dash)
        else:
            tier_headers.append(_rt_md_cell(raw_pct, lang, fallback=dash))

    header_cols = (["Model", "Rate"] if lang == "en" else ["模型", "费率项"]) + tier_headers
    align_cols = ["---", "---"] + ["---:" for _ in tier_headers]
    num_tiers = len(raw_tiers)

    lines = [
        title,
        "",
        unit,
        "",
        "| " + " | ".join(header_cols) + " |",
        "| " + " | ".join(align_cols) + " |",
    ]
    rate_labels = _DISCOUNT_RATE_LABELS[lang]

    for model_name in sorted(raw_models.keys(), key=lambda k: str(k)):
        model_spec = raw_models[model_name]
        model_cell = _rt_md_code_cell(model_name, lang, fallback=dash)
        if not isinstance(model_spec, dict):
            continue
        tier_entries = model_spec.get("tiers")
        if not isinstance(tier_entries, list):
            continue
        present_fields: list[str] = []
        for field in _DIFF_RATE_FIELDS:
            if any(
                isinstance(te, dict)
                and isinstance(te.get("rates"), dict)
                and te["rates"].get(field) is not None
                for te in tier_entries
            ):
                present_fields.append(field)
        if not present_fields:
            continue
        for field in present_fields:
            label = rate_labels.get(field, _rt_md_cell(field, lang, fallback=dash))
            cells = [model_cell, label]
            for idx in range(num_tiers):
                val: Any = None
                if idx < len(tier_entries) and isinstance(tier_entries[idx], dict):
                    rates_map = tier_entries[idx].get("rates")
                    if isinstance(rates_map, dict):
                        val = rates_map.get(field)
                cells.append(_safe_tier_rate_cell(val, lang))
            lines.append("| " + " | ".join(cells) + " |")

    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# Offline pricing overrides diff & merge preview + bilingual audit card
# ---------------------------------------------------------------------------

OVERRIDE_DIFF_SCHEMA = "tokens.pricing_overrides_diff.v1"
_OVERRIDE_DIFF_STRATEGIES = ("keep_existing", "prefer_incoming")


def _dm_safe_model_label(raw_model: Any) -> str | None:
    if not isinstance(raw_model, str):
        return None
    cleaned = _lint_clean_text(raw_model, max_len=MAX_MODEL_LEN, redact_paths=True)
    return cleaned or None


def _dm_parse_entry_strict(raw: Any) -> tuple[dict[str, Any] | None, str | None]:
    if not isinstance(raw, dict):
        return None, "invalid_override_entry"
    raw_free = raw.get("free", False)
    if not isinstance(raw_free, bool):
        return None, "invalid_free_flag"

    if raw_free:
        for field in _RATE_FIELDS:
            val = raw.get(field)
            if val is not None:
                try:
                    dec = _parse_rate_decimal(val)
                except ValueError:
                    return None, "invalid_rate"
                if dec != _LINT_ZERO:
                    return None, "free_rate_conflict"
        inp = out = cache_read = cache_write = 0.0
    else:
        if raw.get("input") is None or raw.get("output") is None:
            return None, "need_input_output"
        try:
            inp = validate_rate(raw.get("input"), allow_none=False)
            out = validate_rate(raw.get("output"), allow_none=False)
            cache_read = validate_rate(raw.get("cache_read"), allow_none=True)
            cache_write = validate_rate(raw.get("cache_write"), allow_none=True)
        except ValueError:
            return None, "invalid_rate"

    has_reasoning = "reasoning" in raw
    reasoning_val: float | None = None
    if has_reasoning:
        try:
            reasoning_val = validate_rate(raw.get("reasoning"), allow_none=True)
        except ValueError:
            return None, "invalid_rate"
        if raw_free and reasoning_val is not None and reasoning_val != 0.0:
            return None, "free_rate_conflict"

    try:
        note = _validate_note(raw.get("note"))
    except ValueError:
        return None, "invalid_note"

    entry: dict[str, Any] = {
        "input": 0.0 if inp == 0.0 else inp,
        "output": 0.0 if out == 0.0 else out,
        "cache_read": None if cache_read is None else (0.0 if cache_read == 0.0 else cache_read),
        "cache_write": None if cache_write is None else (0.0 if cache_write == 0.0 else cache_write),
        "free": raw_free,
    }
    if has_reasoning:
        entry["reasoning"] = (
            None if reasoning_val is None else (0.0 if reasoning_val == 0.0 else reasoning_val)
        )
    if note:
        entry["note"] = note
    return entry, None


def _dm_extract_entries(
    payload: Any,
) -> tuple[dict[str, tuple[str, dict[str, Any]]], list[dict[str, Any]]]:
    """Defensively parse a payload into ``{norm_key: (canonical_key, entry)}`` + rejections."""
    rejected: list[dict[str, Any]] = []
    if payload is None:
        return {}, rejected
    if not isinstance(payload, dict):
        rejected.append({"model": None, "reason": "invalid_payload"})
        return {}, rejected
    if not payload:
        return {}, rejected

    has_sv = "schema_version" in payload
    has_s = "schema" in payload
    schema_bad = False
    if has_sv:
        sv = payload["schema_version"]
        if isinstance(sv, bool) or sv != EXPORT_SCHEMA_VERSION:
            schema_bad = True
    if has_s:
        s = payload["schema"]
        if isinstance(s, bool) or s != OVERRIDES_SCHEMA:
            schema_bad = True
    if has_sv and has_s and not schema_bad and payload["schema_version"] != payload["schema"]:
        schema_bad = True
    if schema_bad:
        rejected.append({"model": None, "reason": "invalid_schema_version"})
        return {}, rejected

    has_overrides = "overrides" in payload
    has_models = "models" in payload
    if has_overrides and has_models:
        rejected.append({"model": None, "reason": "ambiguous_payload"})
        return {}, rejected
    if has_overrides:
        raw_map = payload["overrides"]
        if not isinstance(raw_map, dict):
            rejected.append({"model": None, "reason": "invalid_overrides"})
            return {}, rejected
    elif has_models:
        raw_map = payload["models"]
        if not isinstance(raw_map, dict):
            rejected.append({"model": None, "reason": "invalid_models"})
            return {}, rejected
    elif has_sv or has_s:
        rejected.append({"model": None, "reason": "missing_models"})
        return {}, rejected
    else:
        raw_map = payload

    def _sort_key(item: tuple[Any, Any]) -> tuple[int, str, int, str]:
        raw_k = item[0]
        if isinstance(raw_k, str):
            trimmed = raw_k.strip()
            low = trimmed.lower()
            return (0, low, 0 if trimmed == low else 1, trimmed)
        try:
            label = str(raw_k)
        except Exception:
            label = ""
        return (1, label, 0, label)

    accepted: dict[str, tuple[str, dict[str, Any]]] = {}
    for raw_model, raw_spec in sorted(raw_map.items(), key=_sort_key):
        safe_model = _dm_safe_model_label(raw_model)
        try:
            model = validate_model_id(raw_model)
        except ValueError:
            rejected.append({"model": safe_model, "reason": "invalid_model_id"})
            continue

        norm_key = model.lower()
        if norm_key in accepted:
            rejected.append({"model": safe_model, "reason": "duplicate_model_id"})
            continue

        entry, reason = _dm_parse_entry_strict(raw_spec)
        if reason is not None or entry is None:
            rejected.append({"model": safe_model, "reason": reason or "invalid_override_entry"})
            continue

        accepted[norm_key] = (model, entry)

    rejected.sort(key=lambda item: (item["model"] or "", item["reason"]))
    return accepted, rejected


def _dm_compare_entries(
    before: dict[str, Any],
    after: dict[str, Any],
) -> tuple[bool, dict[str, float | None]]:
    """Compare two normalized entries with exact Decimal arithmetic.

    Returns ``(is_different, rate_deltas)`` where ``rate_deltas`` maps each changed
    rate field to ``(after - before)`` rounded to 6 decimals (no ``-0.0``), or
    ``None`` when exactly one side is unset (``None``).
    """
    rate_deltas: dict[str, float | None] = {}
    with localcontext() as ctx:
        ctx.prec = 50
        for field in _DIFF_RATE_FIELDS:
            b_raw = before.get(field)
            a_raw = after.get(field)
            b_dec = None if b_raw is None else _parse_rate_decimal(b_raw)
            a_dec = None if a_raw is None else _parse_rate_decimal(a_raw)
            if b_dec == a_dec:
                continue
            if b_dec is None or a_dec is None:
                rate_deltas[field] = None
            else:
                delta_dec = (a_dec - b_dec).quantize(_QUANT_6, rounding=ROUND_HALF_UP)
                rate_deltas[field] = _dec_to_float(delta_dec)

    meta_changed = (
        (before.get("free") is True) != (after.get("free") is True)
        or before.get("note", "") != after.get("note", "")
    )
    return (bool(rate_deltas) or meta_changed), rate_deltas


def diff_and_merge_overrides(
    base_payload: Any,
    incoming_payload: Any,
    *,
    strategy: str = "keep_existing",
) -> dict[str, Any]:
    """Pure offline read-only diff and merge preview for pricing overrides.

    Accepts ``None``, ``{}``, unwrapped ``{model: entry}``, ``{"models": {...}}``,
    or ``{"overrides": {...}}`` payloads. Never mutates inputs, never touches disk,
    and rejects invalid entries deterministically into ``rejected`` without
    polluting ``merged["models"]``.
    """
    if not isinstance(strategy, str) or strategy not in _OVERRIDE_DIFF_STRATEGIES:
        raise ValueError(
            f"invalid strategy {strategy!r}; expected one of: "
            + ", ".join(_OVERRIDE_DIFF_STRATEGIES)
        )

    base_map, rejected_base = _dm_extract_entries(base_payload)
    incoming_map, rejected_incoming = _dm_extract_entries(incoming_payload)

    merged_models: dict[str, dict[str, Any]] = {}
    added: list[dict[str, Any]] = []
    updated: list[dict[str, Any]] = []
    skipped_conflicts: list[dict[str, Any]] = []
    unchanged: list[str] = []

    all_norm_keys = sorted(set(base_map.keys()) | set(incoming_map.keys()))
    for norm_key in all_norm_keys:
        in_base = norm_key in base_map
        in_inc = norm_key in incoming_map
        if in_base and not in_inc:
            b_model, b_entry = base_map[norm_key]
            merged_models[b_model] = copy.deepcopy(b_entry)
        elif in_inc and not in_base:
            i_model, i_entry = incoming_map[norm_key]
            merged_models[i_model] = copy.deepcopy(i_entry)
            added.append({"model": i_model, "after": copy.deepcopy(i_entry)})
        else:
            b_model, b_entry = base_map[norm_key]
            _i_model, i_entry = incoming_map[norm_key]
            is_diff, rate_deltas = _dm_compare_entries(b_entry, i_entry)
            if not is_diff:
                merged_models[b_model] = copy.deepcopy(b_entry)
                unchanged.append(b_model)
            elif strategy == "keep_existing":
                merged_models[b_model] = copy.deepcopy(b_entry)
                skipped_conflicts.append(
                    {
                        "model": b_model,
                        "existing": copy.deepcopy(b_entry),
                        "incoming": copy.deepcopy(i_entry),
                    }
                )
            else:
                merged_models[b_model] = copy.deepcopy(i_entry)
                updated.append(
                    {
                        "model": b_model,
                        "before": copy.deepcopy(b_entry),
                        "after": copy.deepcopy(i_entry),
                        "rate_deltas": rate_deltas,
                    }
                )

    ordered_merged = dict(sorted(merged_models.items()))
    added.sort(key=lambda item: item["model"])
    updated.sort(key=lambda item: item["model"])
    skipped_conflicts.sort(key=lambda item: item["model"])
    unchanged.sort()

    return {
        "schema": OVERRIDE_DIFF_SCHEMA,
        "strategy": strategy,
        "changed": bool(added or updated),
        "summary": {
            "base_models": len(base_map),
            "incoming_models": len(incoming_map),
            "merged_models": len(ordered_merged),
            "added": len(added),
            "updated": len(updated),
            "unchanged": len(unchanged),
            "skipped_conflicts": len(skipped_conflicts),
            "rejected_base": len(rejected_base),
            "rejected_incoming": len(rejected_incoming),
        },
        "added": added,
        "updated": updated,
        "skipped_conflicts": skipped_conflicts,
        "unchanged": unchanged,
        "rejected": {
            "base": rejected_base,
            "incoming": rejected_incoming,
        },
        "merged": {
            "schema_version": EXPORT_SCHEMA_VERSION,
            "models": ordered_merged,
        },
    }


def _dm_safe_dec(value: Any) -> Decimal | None:
    if value is None or isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        return None
    try:
        text = repr(value) if isinstance(value, float) else str(value)
    except Exception:
        return None
    if len(text) > _MAX_RAW_RATE_LEN or not text.isascii():
        return None
    try:
        dec = Decimal(text)
    except InvalidOperation:
        return None
    if not dec.is_finite():
        return None
    if abs(dec) > _MAX_RATE_DEC:
        return None
    return Decimal("0") if dec == 0 else dec


def _dm_fmt_dec(dec: Decimal) -> str:
    if dec == 0:
        return "0"
    fixed = format(dec, "f")
    if "." in fixed:
        fixed = fixed.rstrip("0").rstrip(".") or "0"
    return fixed


def _dm_safe_rate_cell(value: Any, lang: str) -> str:
    dash = _MD_NONE[lang]
    dec = _dm_safe_dec(value)
    if dec is None:
        return dash
    if dec < 0:
        return "-$" + _dm_fmt_dec(abs(dec))
    return "$" + _dm_fmt_dec(dec)


def _dm_safe_delta_str(value: Any, lang: str) -> str:
    dec = _dm_safe_dec(value)
    if dec is None:
        return _MD_NONE[lang]
    if dec == 0:
        return "$0"
    if dec > 0:
        return "+$" + _dm_fmt_dec(dec)
    return "-$" + _dm_fmt_dec(abs(dec))


def _dm_compact_entry_cell(entry: Any, lang: str) -> str:
    dash = _MD_NONE[lang]
    if not isinstance(entry, dict):
        return dash
    parts: list[str] = []
    if entry.get("free") is True:
        parts.append("free" if lang == "en" else "免费")
    for short_en, short_zh, field in (
        ("in", "输入", "input"),
        ("out", "输出", "output"),
        ("cr", "缓读", "cache_read"),
        ("cw", "缓写", "cache_write"),
        ("rs", "推理", "reasoning"),
    ):
        if field in ("cache_read", "cache_write", "reasoning") and entry.get(field) is None:
            continue
        lbl = short_en if lang == "en" else short_zh
        parts.append(f"{lbl}={_dm_safe_rate_cell(entry.get(field), lang)}")
    note = entry.get("note")
    if note is not None:
        clean_note = _rt_md_cell(note, lang, fallback="")
        if clean_note:
            note_lbl = "note" if lang == "en" else "备注"
            parts.append(f"{note_lbl}={clean_note}")
    if not parts:
        return dash
    return ", ".join(parts)


def _dm_format_update_changes(item: dict[str, Any], lang: str) -> str:
    arrow = "->" if lang == "en" else "→"
    dash = _MD_NONE[lang]
    before = item.get("before") if isinstance(item.get("before"), dict) else {}
    after = item.get("after") if isinstance(item.get("after"), dict) else {}
    deltas = item.get("rate_deltas") if isinstance(item.get("rate_deltas"), dict) else {}
    labels = _DISCOUNT_RATE_LABELS[lang]
    parts: list[str] = []

    seen_fields: list[str] = []
    for field in _DIFF_RATE_FIELDS:
        if field in deltas or (
            (field in before or field in after)
            and _dm_safe_dec(before.get(field)) != _dm_safe_dec(after.get(field))
        ):
            seen_fields.append(field)

    for field in seen_fields:
        lbl = labels[field]
        b_str = _dm_safe_rate_cell(before.get(field), lang)
        a_str = _dm_safe_rate_cell(after.get(field), lang)
        d_raw = deltas.get(field)
        d_dec = _dm_safe_dec(d_raw)
        if d_dec is not None:
            parts.append(f"{lbl}: {b_str} {arrow} {a_str} ({_dm_safe_delta_str(d_dec, lang)})")
        else:
            parts.append(f"{lbl}: {b_str} {arrow} {a_str}")

    b_free = before.get("free") is True
    a_free = after.get("free") is True
    if b_free != a_free:
        free_lbl = "free" if lang == "en" else "免费"
        parts.append(f"{free_lbl}: {str(b_free).lower()} {arrow} {str(a_free).lower()}")

    b_note = before.get("note")
    a_note = after.get("note")
    b_note_clean = _rt_md_cell(b_note, lang, fallback=dash) if b_note else dash
    a_note_clean = _rt_md_cell(a_note, lang, fallback=dash) if a_note else dash
    if b_note_clean != a_note_clean:
        note_lbl = "note" if lang == "en" else "备注"
        parts.append(f"{note_lbl}: {b_note_clean} {arrow} {a_note_clean}")

    if not parts:
        return dash
    sep = "; " if lang == "en" else "；"
    return sep.join(parts)


def render_override_diff_markdown(
    diff_report: Any,
    *,
    lang: str = "en",
    max_rows: int = 20,
) -> str:
    """Render a ``diff_and_merge_overrides()`` dict as an EN/ZH Markdown audit card.

    Applies red-team sanitization (7/8-bit ANSI/C1 escapes including unterminated
    OSC/DCS/APC/PM/SOS and charset escapes, bidi/``Cf``, control/line separators,
    linear-time path redaction preserving URLs/vendor models/dates, backticks, and
    ``\\``-before-``|`` escaping). EN output is pure ASCII (``cp1252``-safe). Never
    mutates ``diff_report`` or raises on malformed report content.
    """
    _validate_md_lang(lang)
    if isinstance(max_rows, bool) or not isinstance(max_rows, int) or max_rows < 0:
        raise ValueError("max_rows must be a non-negative integer")

    dash = _MD_NONE[lang]
    arrow = "->" if lang == "en" else "→"

    if not isinstance(diff_report, dict):
        if lang == "en":
            return "\n".join(
                (
                    "### Pricing Overrides Diff [INVALID]",
                    "",
                    "Malformed diff report: expected a JSON object.",
                )
            ) + "\n"
        return "\n".join(
            (
                "### 定价覆盖合并预览 [异常]",
                "",
                "合并报告格式异常：预期为 JSON 对象。",
            )
        ) + "\n"

    strategy = _rt_md_cell(diff_report.get("strategy"), lang, fallback=dash)
    if len(strategy) > 40:
        strategy = strategy[:40]

    raw_added = diff_report.get("added")
    raw_updated = diff_report.get("updated")
    raw_conflicts = diff_report.get("skipped_conflicts")
    raw_rejected = diff_report.get("rejected")

    added_list = raw_added if isinstance(raw_added, list) else []
    updated_list = raw_updated if isinstance(raw_updated, list) else []
    conflicts_list = raw_conflicts if isinstance(raw_conflicts, list) else []
    rejected_base: list[Any] = []
    rejected_incoming: list[Any] = []
    if isinstance(raw_rejected, dict):
        if isinstance(raw_rejected.get("base"), list):
            rejected_base = raw_rejected["base"]
        if isinstance(raw_rejected.get("incoming"), list):
            rejected_incoming = raw_rejected["incoming"]
    rejected_rows: list[tuple[str, Any]] = [
        ("base" if lang == "en" else "基线", item) for item in rejected_base
    ] + [
        ("incoming" if lang == "en" else "待合并", item) for item in rejected_incoming
    ]

    raw_summary = diff_report.get("summary")
    summary = raw_summary if isinstance(raw_summary, dict) else {}

    def _cnt(key: str, fallback: int | None) -> str:
        val = _safe_nonneg_int(summary.get(key))
        if val is not None:
            return str(val)
        return dash if fallback is None else str(fallback)

    base_cnt = _cnt("base_models", None)
    merged_cnt = _cnt("merged_models", None)
    added_cnt = _cnt("added", len(added_list))
    updated_cnt = _cnt("updated", len(updated_list))
    unchanged_cnt = _cnt("unchanged", len(diff_report["unchanged"]) if isinstance(diff_report.get("unchanged"), list) else None)
    conflicts_cnt = _cnt("skipped_conflicts", len(conflicts_list))
    rej_base_cnt = _cnt("rejected_base", len(rejected_base))
    rej_inc_cnt = _cnt("rejected_incoming", len(rejected_incoming))

    has_changes = (diff_report.get("changed") is True) or bool(added_list) or bool(updated_list)
    if lang == "en":
        status = "CHANGED" if has_changes else "NO CHANGES"
        lines = [
            f"### Pricing Overrides Diff [{status}]",
            "",
            (
                f"Strategy: {strategy} | Base: {base_cnt} {arrow} Merged: {merged_cnt} | "
                f"Added: {added_cnt} | Updated: {updated_cnt} | Unchanged: {unchanged_cnt} | "
                f"Conflicts: {conflicts_cnt} | Rejected: {rej_base_cnt}/{rej_inc_cnt}"
            ),
        ]
    else:
        status = "有变更" if has_changes else "无变更"
        lines = [
            f"### 定价覆盖合并预览 [{status}]",
            "",
            (
                f"策略：{strategy} | 基线：{base_cnt} {arrow} 合并后：{merged_cnt} | "
                f"新增：{added_cnt} | 更新：{updated_cnt} | 未变：{unchanged_cnt} | "
                f"冲突跳过：{conflicts_cnt} | 拒绝：{rej_base_cnt}/{rej_inc_cnt}"
            ),
        ]

    if not added_list and not updated_list and not conflicts_list and not rejected_rows:
        lines.append("")
        lines.append(
            "No changes to apply." if lang == "en" else "无变更，合并结果与基线一致。"
        )
        return "\n".join(lines) + "\n"

    def _overflow_line(remaining: int, kind_en: str, kind_zh: str) -> str:
        if lang == "en":
            return f"_+{remaining} more {kind_en}._"
        return f"_另有 {remaining} 项{kind_zh}。_"

    if added_list:
        lines.append("")
        lines.append("#### Added" if lang == "en" else "#### 新增")
        visible = added_list[:max_rows]
        if visible:
            lines.append("")
            if lang == "en":
                lines.append("| Model | Input | Output | Cache Read | Cache Write | Reasoning | Note |")
            else:
                lines.append("| 模型 | 输入 | 输出 | 缓存读取 | 缓存写入 | 推理 | 备注 |")
            lines.append("| --- | ---: | ---: | ---: | ---: | ---: | --- |")
            for item in visible:
                if not isinstance(item, dict):
                    lines.append(f"| {dash} | {dash} | {dash} | {dash} | {dash} | {dash} | {dash} |")
                    continue
                model_cell = _rt_md_code_cell(item.get("model"), lang, fallback=dash)
                after = item.get("after") if isinstance(item.get("after"), dict) else {}
                note_parts: list[str] = []
                if after.get("free") is True:
                    note_parts.append(_MD_FREE[lang])
                if after.get("note") is not None:
                    note_clean = _rt_md_cell(after.get("note"), lang, fallback="")
                    if note_clean:
                        note_parts.append(note_clean)
                cells = [model_cell]
                for field in _DIFF_RATE_FIELDS:
                    cells.append(_dm_safe_rate_cell(after.get(field), lang))
                cells.append(" ".join(note_parts) if note_parts else dash)
                lines.append("| " + " | ".join(cells) + " |")
        if len(added_list) > max_rows:
            lines.append("")
            lines.append(_overflow_line(len(added_list) - max_rows, "added", "新增"))

    if updated_list:
        lines.append("")
        lines.append("#### Updated" if lang == "en" else "#### 更新")
        visible = updated_list[:max_rows]
        if visible:
            lines.append("")
            lines.append("| Model | Changes |" if lang == "en" else "| 模型 | 变更明细 |")
            lines.append("| --- | --- |")
            for item in visible:
                if not isinstance(item, dict):
                    lines.append(f"| {dash} | {dash} |")
                    continue
                model_cell = _rt_md_code_cell(item.get("model"), lang, fallback=dash)
                changes_cell = _dm_format_update_changes(item, lang)
                lines.append(f"| {model_cell} | {changes_cell} |")
        if len(updated_list) > max_rows:
            lines.append("")
            lines.append(_overflow_line(len(updated_list) - max_rows, "updated", "更新"))

    if conflicts_list:
        lines.append("")
        lines.append("#### Skipped Conflicts" if lang == "en" else "#### 冲突跳过")
        visible = conflicts_list[:max_rows]
        if visible:
            lines.append("")
            lines.append(
                "| Model | Existing | Incoming |" if lang == "en" else "| 模型 | 已有 | 待合并 |"
            )
            lines.append("| --- | --- | --- |")
            for item in visible:
                if not isinstance(item, dict):
                    lines.append(f"| {dash} | {dash} | {dash} |")
                    continue
                model_cell = _rt_md_code_cell(item.get("model"), lang, fallback=dash)
                exist_cell = _dm_compact_entry_cell(item.get("existing"), lang)
                inc_cell = _dm_compact_entry_cell(item.get("incoming"), lang)
                lines.append(f"| {model_cell} | {exist_cell} | {inc_cell} |")
        if len(conflicts_list) > max_rows:
            lines.append("")
            lines.append(_overflow_line(len(conflicts_list) - max_rows, "conflicts", "冲突"))

    if rejected_rows:
        lines.append("")
        lines.append("#### Rejected" if lang == "en" else "#### 已拒绝")
        visible_rej = rejected_rows[:max_rows]
        if visible_rej:
            lines.append("")
            lines.append("| Source | Model | Reason |" if lang == "en" else "| 来源 | 模型 | 原因 |")
            lines.append("| --- | --- | --- |")
            for source_label, item in visible_rej:
                if not isinstance(item, dict):
                    lines.append(f"| {source_label} | {dash} | `invalid_entry` |")
                    continue
                model_cell = _rt_md_code_cell(item.get("model"), lang, fallback=dash)
                reason_cell = _rt_md_code_cell(item.get("reason"), lang, fallback=dash)
                lines.append(f"| {source_label} | {model_cell} | {reason_cell} |")
        if len(rejected_rows) > max_rows:
            lines.append("")
            lines.append(_overflow_line(len(rejected_rows) - max_rows, "rejected", "拒绝"))

    return "\n".join(lines) + "\n"
