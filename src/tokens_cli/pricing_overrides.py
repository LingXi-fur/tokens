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

from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP, localcontext
import json
import os
import re
import tempfile
from typing import Any

from . import config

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
    fd, tmp_path = tempfile.mkstemp(prefix=".pricing-overrides-", suffix=".tmp", dir=directory)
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
