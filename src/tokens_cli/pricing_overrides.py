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
from decimal import Decimal, InvalidOperation
import json
import os
import re
import tempfile
from typing import Any

from . import config

CACHE_NAME = "pricing-overrides-v1.json"
ENV_OVERRIDES_FILE = "TOKENS_PRICING_OVERRIDES_FILE"
OVERRIDES_SCHEMA = 1

MAX_MODEL_LEN = 160
MAX_RATE = 100_000.0
_MAX_RATE_DEC = Decimal("100000")
_QUANT_6 = Decimal("0.000001")
_MAX_RAW_RATE_LEN = 40

OVERRIDE_CATALOG_ID = "user_override"
OVERRIDE_CATALOG_LABEL = "User override"
OVERRIDE_VENDOR = "custom"

_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
_DECIMAL_RATE_RE = re.compile(r"^\d+(?:\.\d{1,6})?\Z", re.ASCII)
_RATE_FIELDS = ("input", "output", "cache_read", "cache_write")


def _utc_now(now: datetime | None = None) -> str:
    dt = datetime.now(timezone.utc) if now is None else now.astimezone(timezone.utc)
    return dt.isoformat(timespec="seconds").replace("+00:00", "Z")


def _clean_ts(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    cleaned = _CONTROL_RE.sub("", value).strip()
    return cleaned[:40]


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
    return {
        "input": inp,
        "output": out,
        "cache_read": cache_read,
        "cache_write": cache_write,
        "free": raw_free,
        "updated_at": updated_at,
    }


def _empty_store() -> dict[str, Any]:
    return {
        "schema": OVERRIDES_SCHEMA,
        "updated_at": None,
        "overrides": {},
    }


def load_overrides_with_warning(
    cache_dir: str | None = None,
) -> tuple[dict[str, Any], str | None]:
    """Read-only load of ``pricing-overrides-v1.json`` with safe degradation."""
    path = overrides_path(cache_dir=cache_dir)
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


def load_overrides(cache_dir: str | None = None) -> dict[str, Any]:
    """Read-only load of ``pricing-overrides-v1.json``; never raises."""
    store, _warning = load_overrides_with_warning(cache_dir=cache_dir)
    return store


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

    path = overrides_path(cache_dir=cache_dir)
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".pricing-overrides-", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(payload, handle, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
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
