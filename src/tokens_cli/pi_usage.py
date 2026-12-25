"""Read-only pi (pi-coding-agent / pi-mono) session usage reader.

STRICT PRIVACY: Only metadata fields required for token accounting are ever
retained from ``*.jsonl`` session files under ``$PI_CODING_AGENT_DIR/sessions``
(or ``$PI_CODING_AGENT_DIR`` when it directly contains session directories or
JSONL logs, defaulting to ``~/.pi/agent/sessions``):

- ``session`` entry ``id`` (fallback: filename stem); ``cwd`` is never stored
- ``model_change`` entry ``id``, ``parentId``, ``modelId``, ``provider``
- ``message`` entries where ``message.role == "assistant"`` and
  ``message.usage`` is a dict: ``input``, ``output``, ``cacheRead``,
  ``cacheWrite``, ``totalTokens``, ``model``, ``provider``, and timestamp

Prompt/assistant ``content``, thinking blocks, tool calls, tool outputs, and
``cwd`` are never read, copied, or stored. Output records carry the standard
11-field ``tokens`` schema (without ``cwd``) and schema-1 ``billing`` evidence.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import math
import os
import re
import stat
import sys

from . import config, pricing_catalog, readers

# Module-level diagnostics counters (exposed for optional diagnostics/tests).
MISSING_TIME_COUNT = 0
ZERO_TOKEN_COUNT = 0

_TOKEN_KEYS = ("input", "output", "cacheRead", "cacheWrite", "totalTokens")
_BILLING_TOKEN_KEYS = ("input", "output", "cacheRead", "cacheWrite")
_FRAC_RE = re.compile(r"\.(\d+)")
_MAX_PARENT_HOPS = 100_000


def resolve_default_roots(env=None, home: str | None = None, platform: str | None = None) -> tuple[str, ...]:
    """Default ``pi`` sessions root (ignoring ``PI_CODING_AGENT_DIR``)."""
    env_map = {} if env is None else env
    if "PI_CODING_AGENT_DIR" in env_map:
        env_map = {k: v for k, v in env_map.items() if k != "PI_CODING_AGENT_DIR"}
    return (config.resolve_pi_sessions_dir(env=env_map, home=home, platform=platform),)


def resolve_roots(env=None, home: str | None = None, platform: str | None = None) -> tuple[str, ...]:
    """Effective ``pi`` session discovery roots (honors ``PI_CODING_AGENT_DIR``)."""
    env_map = os.environ if env is None else env
    override = env_map.get("PI_CODING_AGENT_DIR")
    if isinstance(override, str) and override.strip():
        agent_dir = config.resolve_pi_agent_dir(env=env_map, home=home, platform=platform)
        sessions_dir = config.resolve_pi_sessions_dir(env=env_map, home=home, platform=platform)
        return _dedup_roots((sessions_dir, agent_dir))
    return (config.resolve_pi_sessions_dir(env=env_map, home=home, platform=platform),)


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
    override = os.environ.get("PI_CODING_AGENT_DIR")
    if isinstance(override, str) and override.strip():
        return resolve_roots()
    return _dedup_roots((config.PI_SESSIONS_DIR,))


def _get_root() -> str:
    roots = _get_roots()
    first_existing = None
    for candidate in roots:
        try:
            if not os.path.isdir(candidate):
                continue
        except (OSError, ValueError):
            continue
        if os.access(candidate, os.R_OK):
            return candidate
        if first_existing is None:
            first_existing = candidate
    return first_existing if first_existing is not None else roots[0]


def _within_root(root_real: str, target_path: str) -> bool:
    try:
        target_real = os.path.realpath(target_path)
    except (OSError, ValueError):
        return False
    root_cmp = os.path.normcase(root_real)
    target_cmp = os.path.normcase(target_real)
    if sys.platform in ("win32", "darwin"):
        root_cmp = root_cmp.lower()
        target_cmp = target_cmp.lower()
    try:
        return os.path.commonpath([root_cmp, target_cmp]) == root_cmp
    except ValueError:
        return False


def discover() -> list[str]:
    """Discover readable ``*.jsonl`` session files under ``pi`` roots.

    When ``PI_CODING_AGENT_DIR`` is set, scans ``<dir>/sessions`` and also
    ``<dir>`` directly (without re-scanning ``<dir>/sessions``). Skips symlinks,
    paths escaping the root, non-regular files, and unreadable directories.
    Never opens any file.
    """
    found: list[str] = []
    seen_files: set[str] = set()
    scanned_dirs: set[str] = set()
    seen_dir_inodes: set[tuple[int, int]] = set()

    for root in _get_roots():
        try:
            if os.path.islink(root) or not os.path.isdir(root):
                continue
            root_real = os.path.realpath(root)
        except (OSError, ValueError):
            continue

        stack = [root]
        while stack:
            current = stack.pop()
            dir_key = _canon_key(current, fallback_abs=True)
            if dir_key in scanned_dirs:
                continue
            try:
                dir_st = os.stat(current, follow_symlinks=False)
            except (OSError, ValueError):
                continue
            if not stat.S_ISDIR(dir_st.st_mode):
                continue
            dir_ino = (dir_st.st_dev, dir_st.st_ino) if dir_st.st_ino else None
            if dir_ino is not None and dir_ino in seen_dir_inodes:
                continue
            scanned_dirs.add(dir_key)
            if dir_ino is not None:
                seen_dir_inodes.add(dir_ino)
            try:
                with os.scandir(current) as it:
                    entries = list(it)
            except (OSError, ValueError):
                continue
            for entry in entries:
                try:
                    if entry.is_symlink():
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        if _within_root(root_real, entry.path):
                            stack.append(entry.path)
                        continue
                    if not entry.name.lower().endswith(".jsonl"):
                        continue
                    if not _within_root(root_real, entry.path):
                        continue
                    st = os.stat(entry.path, follow_symlinks=False)
                except (OSError, ValueError):
                    continue
                if not stat.S_ISREG(st.st_mode):
                    continue
                file_key = _canon_key(entry.path, fallback_abs=True)
                if file_key in seen_files:
                    continue
                seen_files.add(file_key)
                found.append(entry.path)

    found.sort()
    return found


def _reject_json_constant(value: str):
    raise ValueError(f"non-finite JSON constant: {value}")


def _normalize_iso_fraction(text: str) -> str:
    """Normalize fractional seconds to 6 digits for Python 3.9/3.10 ``fromisoformat``."""
    def _pad(match: re.Match) -> str:
        digits = match.group(1)
        if len(digits) == 3 or len(digits) == 6:
            return match.group(0)
        return "." + (digits[:6].ljust(6, "0"))

    return _FRAC_RE.sub(_pad, text, count=1)


def _parse_timestamp(value) -> datetime | None:
    """Parse ISO-8601 string or epoch-ms number into a timezone-aware ``config.TZ`` datetime."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        if isinstance(value, float) and not math.isfinite(value):
            return None
        if value <= 0:
            return None
        try:
            return datetime.fromtimestamp(value / 1000.0, tz=timezone.utc).astimezone(config.TZ)
        except (OverflowError, OSError, ValueError):
            return None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        if text[-1:] in ("Z", "z"):
            text = text[:-1] + "+00:00"
        text = _normalize_iso_fraction(text)
        try:
            dt = datetime.fromisoformat(text)
        except ValueError:
            return None
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        try:
            return dt.astimezone(config.TZ)
        except (OverflowError, OSError, ValueError):
            return None
    return None


def _normalize_model(model_id, provider=None) -> str | None:
    """Normalize model identifier compatibly with ``pricing_catalog`` & ``outcomes``.

    Strips first-party vendor prefixes listed in
    ``pricing_catalog.FIRST_PARTY_VENDOR_PREFIXES`` (case-insensitively) so
    exact-key rate lookups match built-in rates, while leaving reseller or
    custom prefixes (e.g. ``bedrock/``, ``openrouter/``) intact.
    """
    if not isinstance(model_id, str):
        return None
    cleaned = model_id.strip()
    if not cleaned:
        return None
    if "/" in cleaned:
        prefix, sep, tail = cleaned.partition("/")
        lower_prefix = prefix.lower() + sep
        if lower_prefix in pricing_catalog.FIRST_PARTY_VENDOR_PREFIXES and tail and "/" not in tail:
            return tail
        # Reuse pricing_catalog helper for exact canonical match.
        bare = pricing_catalog.first_party_bare_name(cleaned)
        if bare:
            return bare
        return cleaned
    return cleaned


def _resolve_ancestor_model(
    parent_id: str | None,
    parent_of: dict[str, str | None],
    model_change_of: dict[str, str],
) -> str | None:
    """Walk ``parentId`` chain to nearest ``model_change`` model id (cycle-safe)."""
    cur = parent_id
    visited: set[str] = set()
    hops = 0
    while cur and hops < _MAX_PARENT_HOPS:
        if cur in visited:
            break
        visited.add(cur)
        model = model_change_of.get(cur)
        if model:
            return model
        cur = parent_of.get(cur)
        hops += 1
    return None


def _extract_nonempty_str(value) -> str | None:
    if isinstance(value, str):
        stripped = value.strip()
        if stripped:
            return stripped
    return None


def parse_state(path: str) -> tuple[list[dict], int]:
    """Return ``(records, partial)`` for one ``pi`` session JSONL file.

    Blank lines are ignored. Corrupt/non-dict JSONL lines and malformed
    assistant entries increment ``partial`` without aborting the file.
    """
    global MISSING_TIME_COUNT, ZERO_TOKEN_COUNT

    size = os.path.getsize(path)
    if size > readers.MAX_FILE_BYTES:
        raise OSError("source file exceeds size limit")

    stem = os.path.splitext(os.path.basename(os.fspath(path)))[0] or "unknown"
    session_id: str | None = None
    parent_of: dict[str, str | None] = {}
    model_change_of: dict[str, str] = {}
    last_model_change: str | None = None
    seen_assistant_ids: set[str] = set()
    records: list[dict] = []
    partial = 0

    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        for raw_line in fh:
            line = raw_line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line, parse_constant=_reject_json_constant)
            except (ValueError, RecursionError):
                partial += 1
                continue
            if not isinstance(entry, dict):
                partial += 1
                continue

            entry_type = entry.get("type")
            entry_id = _extract_nonempty_str(entry.get("id"))
            parent_id = _extract_nonempty_str(entry.get("parentId"))

            if entry_type == "session":
                if session_id is None:
                    session_id = _extract_nonempty_str(entry.get("id"))
                # Never read or store entry["cwd"].
                continue

            if entry_id and entry_id not in parent_of:
                parent_of[entry_id] = parent_id

            if entry_type == "model_change":
                model = _normalize_model(entry.get("modelId"), entry.get("provider"))
                if model:
                    if entry_id and entry_id not in model_change_of:
                        model_change_of[entry_id] = model
                    last_model_change = model
                continue

            if entry_type != "message":
                continue

            message = entry.get("message")
            if not isinstance(message, dict) or message.get("role") != "assistant":
                # Never inspect user/tool/system messages or content bodies.
                continue

            raw_usage = message.get("usage")
            if not isinstance(raw_usage, dict):
                continue

            if entry_id and entry_id in seen_assistant_ids:
                continue

            # Metadata-only usage extraction; never retain content/cost/prose.
            usage_present: dict[str, int] = {}
            invalid = False
            for key in _TOKEN_KEYS:
                if key not in raw_usage or raw_usage[key] is None:
                    continue
                safe = readers._safe_tokens(raw_usage[key])
                if safe is None:
                    invalid = True
                    break
                usage_present[key] = safe
            if invalid:
                partial += 1
                continue

            inp = usage_present.get("input", 0)
            outp = usage_present.get("output", 0)
            cache_read = usage_present.get("cacheRead", 0)
            cache_write = usage_present.get("cacheWrite", 0)
            total = usage_present.get("totalTokens", 0)
            component_sum = inp + outp + cache_read + cache_write

            if inp == 0 and outp == 0 and cache_read == 0 and cache_write == 0 and total == 0:
                ZERO_TOKEN_COUNT += 1
                continue
            if total == 0 and component_sum > 0:
                total = component_sum

            dt = _parse_timestamp(entry.get("timestamp"))
            if dt is None:
                dt = _parse_timestamp(message.get("timestamp"))
            if dt is None:
                MISSING_TIME_COUNT += 1
                partial += 1
                continue

            if entry_id:
                seen_assistant_ids.add(entry_id)

            model = _normalize_model(message.get("model"), message.get("provider"))
            if not model:
                model = _resolve_ancestor_model(parent_id, parent_of, model_change_of)
            if not model:
                model = last_model_change
            if not model:
                model = "unknown"

            billing_usage = {
                key: usage_present[key]
                for key in _BILLING_TOKEN_KEYS
                if key in usage_present
            }
            billing = readers._pi_billing(billing_usage)

            record = {
                "source": "pi",
                "ts": dt.isoformat(),
                "date": dt.date().isoformat(),
                "model": model,
                "input": inp,
                "output": outp,
                "cache_read": cache_read,
                "cache_write": cache_write,
                "total": total,
                "session": session_id or stem,
                "billing": billing,
            }
            readers._sanitize_token_record(record, "pi")
            records.append(record)

    final_session = session_id or stem
    if session_id:
        for rec in records:
            if rec["session"] != final_session:
                rec["session"] = final_session

    return records, partial


def parse(path: str) -> list[dict]:
    return parse_state(path)[0]
