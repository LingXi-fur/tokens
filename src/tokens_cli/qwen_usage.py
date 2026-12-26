"""Read-only Qwen Code (``QwenLM/qwen-code``) session & usage reader.

STRICT PRIVACY: Only metadata fields required for token accounting are ever
retained from:

- Gemini-CLI-format session JSON files (``**/chats/session-*.json``) under
  ``$TOKENS_QWEN_DIR``, ``$QWEN_HOME/tmp``, or ``~/.qwen/tmp``:
  ``sessionId`` (fallback: filename stem), assistant message ``id``,
  ``timestamp``, ``model``, and ``tokens: {input, output, cached, thoughts,
  tool, total}`` (``input`` includes ``cached``, matching ``gemini_parse``).
- Monthly usage JSONL logs (``token-usage-*.jsonl``) under ``<root>/usage``
  (or ``$QWEN_HOME/usage`` / ``~/.qwen/usage``): ``timestamp``, ``sessionId``
  (or ``session_id``), ``model``, optional ``requestId``/``request_id``/``id``,
  and ``usage: {input_tokens, output_tokens, cached_tokens |
  cache_read_input_tokens, cache_creation_input_tokens, total_tokens}``.

Prompt/assistant ``content``, ``thoughts`` text/lists, ``toolCalls`` args,
tool outputs, and ``cwd`` are never read, copied, or stored. Output records
carry the standard 11-field ``tokens`` schema (without ``cwd``) and schema-1
``billing`` evidence compatible with ``readers._cached_billing_valid``.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import math
import ntpath
import os
import posixpath
import re
import stat
import sys

from . import config

# Module-level diagnostics counters (exposed for optional diagnostics/tests).
MISSING_TIME_COUNT = 0
ZERO_TOKEN_COUNT = 0

_PREFILTER_MIN_LEN = 128


def __getattr__(name: str):
    """Lazily load heavy sibling modules when accessed as module attributes."""
    if name == "pricing_catalog":
        from . import pricing_catalog as mod
        globals()[name] = mod
        return mod
    if name == "readers":
        from . import readers as mod
        globals()[name] = mod
        return mod
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

_GEMINI_TOKEN_KEYS = ("input", "output", "cached", "thoughts", "tool", "total")
_JSONL_USAGE_KEYS = (
    "input_tokens",
    "output_tokens",
    "cached_tokens",
    "cache_read_input_tokens",
    "cache_creation_input_tokens",
    "total_tokens",
)
_FRAC_RE = re.compile(r"\.(\d+)")


def resolve_default_roots(
    env=None,
    home: str | None = None,
    platform: str | None = None,
) -> tuple[str, ...]:
    """Default ``qwen`` roots (ignoring ``TOKENS_QWEN_DIR`` and ``QWEN_HOME``)."""
    env_map = {} if env is None else env
    filtered = {
        k: v for k, v in env_map.items()
        if k not in ("TOKENS_QWEN_DIR", "QWEN_HOME")
    }
    return _dedup_roots((
        config.resolve_qwen_dir(env=filtered, home=home, platform=platform),
        config.resolve_qwen_usage_dir(env=filtered, home=home, platform=platform),
    ))


def resolve_roots(
    env=None,
    home: str | None = None,
    platform: str | None = None,
) -> tuple[str, ...]:
    """Effective ``qwen`` discovery roots (``TOKENS_QWEN_DIR`` > ``QWEN_HOME`` > default)."""
    env_map = os.environ if env is None else env
    return _dedup_roots((
        config.resolve_qwen_dir(env=env_map, home=home, platform=platform),
        config.resolve_qwen_usage_dir(env=env_map, home=home, platform=platform),
    ))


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
    override = os.environ.get("TOKENS_QWEN_DIR")
    if isinstance(override, str) and override.strip():
        return resolve_roots()
    qwen_home = os.environ.get("QWEN_HOME")
    if isinstance(qwen_home, str) and qwen_home.strip():
        return resolve_roots()
    tmp_root = os.path.normpath(config.QWEN_TMP_DIR)
    parent, leaf = os.path.split(tmp_root)
    if leaf == "tmp" and parent:
        usage_root = os.path.normpath(os.path.join(parent, "usage"))
        return _dedup_roots((tmp_root, usage_root))
    return _dedup_roots((tmp_root,))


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


def _is_qwen_log_file(parent_name_lower: str, name_lower: str) -> bool:
    if name_lower.startswith("session-") and name_lower.endswith(".json"):
        return parent_name_lower == "chats"
    if name_lower.startswith("token-usage-") and name_lower.endswith(".jsonl"):
        return True
    return False


def discover() -> list[str]:
    """Discover readable Qwen session JSON and monthly usage JSONL files.

    Skips symlinks, paths escaping the root, non-regular files (FIFOs,
    sockets, devices), and unreadable files/directories. Never opens any file.
    Session JSON files are sorted before usage JSONL files so cross-format
    deduplication prefers session JSON billing evidence.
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
            parent_name_lower = os.path.basename(current).lower()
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
                    if not _is_qwen_log_file(parent_name_lower, entry.name.lower()):
                        continue
                    if not _within_root(root_real, entry.path):
                        continue
                    st = os.stat(entry.path, follow_symlinks=False)
                except (OSError, ValueError):
                    continue
                if not stat.S_ISREG(st.st_mode):
                    continue
                try:
                    if not os.access(entry.path, os.R_OK):
                        continue
                except (OSError, ValueError):
                    continue
                file_key = _canon_key(entry.path, fallback_abs=True)
                if file_key in seen_files:
                    continue
                seen_files.add(file_key)
                found.append(entry.path)

    found.sort(key=lambda p: (0 if p.lower().endswith(".json") else 1, p))
    return found


def inspect_qwen_roots(
    *,
    home: str | None = None,
    env=None,
    platform_name: str | None = None,
) -> dict:
    """Read-only, privacy-safe diagnostics across Qwen env overrides and default roots.

    Inspects configured ``TOKENS_QWEN_DIR`` entries (or ``QWEN_HOME`` ``tmp`` /
    ``usage`` pairs when ``TOKENS_QWEN_DIR`` is unset) and default
    ``~/.qwen/tmp`` and ``~/.qwen/usage`` candidate roots without opening any
    file or writing to disk. Never includes real host paths, usernames,
    directory names, or raw environment variable values in output.
    """
    env_map = os.environ if env is None else env
    native = platform_name is None
    plat = sys.platform if platform_name is None else platform_name
    is_win = plat == "win32"
    pathmod = os.path if native else (ntpath if is_win else posixpath)
    sep = os.pathsep if native else (";" if is_win else ":")
    norm = pathmod.normpath
    base_home = config._home(home)
    probe_fs = native or (is_win == (sys.platform == "win32"))

    candidates: list[tuple[str, str]] = []
    override = env_map.get("TOKENS_QWEN_DIR")
    override_parts: list[str] = []
    if isinstance(override, str) and override.strip():
        override_parts = [entry.strip() for entry in override.split(sep) if entry.strip()]

    qwen_home_parts: list[str] = []
    if not override_parts:
        qwen_home = env_map.get("QWEN_HOME")
        if isinstance(qwen_home, str) and qwen_home.strip():
            qwen_home_parts = [entry.strip() for entry in qwen_home.split(sep) if entry.strip()]

    configured_override = bool(override_parts or qwen_home_parts)

    for raw_entry in override_parts:
        if "\x00" in raw_entry:
            candidates.append(("env", raw_entry))
            continue
        try:
            candidates.append(("env", norm(raw_entry)))
        except (OSError, ValueError):
            candidates.append(("env", raw_entry))

    for raw_entry in qwen_home_parts:
        if "\x00" in raw_entry:
            candidates.append(("env", raw_entry))
            candidates.append(("env", raw_entry))
            continue
        try:
            candidates.append(("env", norm(pathmod.join(raw_entry, "tmp"))))
            candidates.append(("env", norm(pathmod.join(raw_entry, "usage"))))
        except (OSError, ValueError):
            candidates.append(("env", raw_entry))
            candidates.append(("env", raw_entry))

    candidates.append(("default", norm(pathmod.join(base_home, ".qwen", "tmp"))))
    candidates.append(("default", norm(pathmod.join(base_home, ".qwen", "usage"))))

    seen_root_keys: set[str] = set()
    seen_root_inodes: set[tuple[int, int]] = set()
    seen_dir_keys: set[str] = set()
    seen_dir_inodes: set[tuple[int, int]] = set()
    seen_file_keys: set[str] = set()
    seen_file_inodes: set[tuple[int, int]] = set()

    roots_out: list[dict] = []
    existing_roots = 0
    unique_active_roots = 0
    deduped_roots = 0
    total_session_files = 0

    for source_kind, root_path in candidates:
        exists = False
        session_file_count = 0
        deduped_duplicate = False

        if probe_fs and "\x00" not in root_path:
            try:
                root_st = os.stat(root_path)
            except (OSError, ValueError):
                root_st = None
            if root_st is not None and stat.S_ISDIR(root_st.st_mode):
                exists = True
                root_ino = (root_st.st_dev, root_st.st_ino) if root_st.st_ino else None
                root_key = _canon_key(root_path, fallback_abs=True)
                if root_key in seen_root_keys or (
                    root_ino is not None and root_ino in seen_root_inodes
                ):
                    deduped_duplicate = True
                else:
                    seen_root_keys.add(root_key)
                    if root_ino is not None:
                        seen_root_inodes.add(root_ino)
                    try:
                        root_real = os.path.realpath(root_path)
                    except (OSError, ValueError):
                        root_real = None
                    if root_real is not None:
                        stack: list[tuple[str, object | None]] = [(root_path, root_st)]
                        while stack:
                            current, pre_st = stack.pop()
                            dir_key = _canon_key(current, fallback_abs=True)
                            if dir_key in seen_dir_keys:
                                continue
                            if pre_st is not None:
                                dir_st = pre_st
                            else:
                                try:
                                    dir_st = os.stat(current, follow_symlinks=False)
                                except (OSError, ValueError):
                                    continue
                            if not stat.S_ISDIR(dir_st.st_mode):
                                continue
                            dir_ino = (dir_st.st_dev, dir_st.st_ino) if dir_st.st_ino else None
                            if dir_ino is not None and dir_ino in seen_dir_inodes:
                                continue
                            seen_dir_keys.add(dir_key)
                            if dir_ino is not None:
                                seen_dir_inodes.add(dir_ino)
                            parent_name_lower = os.path.basename(current).lower()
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
                                            stack.append((entry.path, None))
                                        continue
                                    if not _is_qwen_log_file(parent_name_lower, entry.name.lower()):
                                        continue
                                    if not _within_root(root_real, entry.path):
                                        continue
                                    file_st = os.stat(entry.path, follow_symlinks=False)
                                except (OSError, ValueError):
                                    continue
                                if not stat.S_ISREG(file_st.st_mode):
                                    continue
                                try:
                                    if not os.access(entry.path, os.R_OK):
                                        continue
                                except (OSError, ValueError):
                                    continue
                                file_key = _canon_key(entry.path, fallback_abs=True)
                                if file_key in seen_file_keys:
                                    continue
                                file_ino = (file_st.st_dev, file_st.st_ino) if file_st.st_ino else None
                                if file_ino is not None and file_ino in seen_file_inodes:
                                    continue
                                seen_file_keys.add(file_key)
                                if file_ino is not None:
                                    seen_file_inodes.add(file_ino)
                                session_file_count += 1

        if exists:
            existing_roots += 1
            if deduped_duplicate:
                deduped_roots += 1
            else:
                unique_active_roots += 1
                total_session_files += session_file_count

        roots_out.append(
            {
                "source_kind": source_kind,
                "exists": exists,
                "session_file_count": session_file_count,
                "deduped_duplicate": deduped_duplicate,
            }
        )

    return {
        "source": "qwen",
        "configured_override": configured_override,
        "roots": roots_out,
        "summary": {
            "total_candidates": len(roots_out),
            "existing_roots": existing_roots,
            "unique_active_roots": unique_active_roots,
            "deduped_roots": deduped_roots,
            "total_session_files": total_session_files,
        },
    }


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


def _normalize_model(model_id) -> str | None:
    """Normalize model identifier compatibly with ``pricing_catalog``.

    Strips first-party vendor prefixes listed in
    ``pricing_catalog.FIRST_PARTY_VENDOR_PREFIXES`` (case-insensitively), while
    preserving reseller or custom prefixes (e.g. ``openrouter/``, ``azure/``,
    ``bedrock/``).
    """
    if not isinstance(model_id, str):
        return None
    cleaned = model_id.strip()
    if not cleaned:
        return None
    if "/" in cleaned:
        pricing_catalog_mod = globals().get("pricing_catalog") or __getattr__("pricing_catalog")

        prefix, sep, tail = cleaned.partition("/")
        lower_prefix = prefix.lower() + sep
        if lower_prefix in pricing_catalog_mod.FIRST_PARTY_VENDOR_PREFIXES and tail and "/" not in tail:
            return tail
        bare = pricing_catalog_mod.first_party_bare_name(cleaned)
        if bare:
            return bare
        return cleaned
    return cleaned


def _extract_nonempty_str(value) -> str | None:
    if isinstance(value, str):
        stripped = value.strip()
        if stripped:
            return stripped
    return None


def _parse_session_json_state(path: str) -> tuple[list[dict], int]:
    """Parse one Gemini-CLI-format Qwen ``session-*.json`` file."""
    global MISSING_TIME_COUNT, ZERO_TOKEN_COUNT

    readers = globals().get("readers") or __getattr__("readers")

    size = os.path.getsize(path)
    if size > readers.MAX_FILE_BYTES:
        raise OSError("source file exceeds size limit")

    stem = os.path.splitext(os.path.basename(os.fspath(path)))[0] or "unknown"
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            data = json.load(fh)
    except OSError:
        raise
    except (json.JSONDecodeError, RecursionError, ValueError):
        raise readers.CorruptSourceFile("qwen") from None

    if not isinstance(data, dict):
        raise readers.CorruptSourceFile("qwen")

    messages = data.get("messages")
    if messages is None:
        messages = []
    if not isinstance(messages, list):
        raise readers.CorruptSourceFile("qwen")

    session_id = _extract_nonempty_str(data.get("sessionId")) or stem
    file_model = _normalize_model(data.get("model"))
    seen_ids: set[str] = set()
    records: list[dict] = []
    partial = 0

    for msg in messages:
        if not isinstance(msg, dict):
            partial += 1
            continue
        if msg.get("type") not in ("gemini", "assistant") and msg.get("role") != "assistant":
            # Never inspect user/system/info messages or content bodies.
            continue

        msg_id = _extract_nonempty_str(msg.get("id"))
        if msg_id and msg_id in seen_ids:
            continue

        tk = msg.get("tokens")
        if tk is None:
            continue
        if not isinstance(tk, dict):
            partial += 1
            continue

        present_tokens: dict[str, int] = {}
        invalid = False
        for key in _GEMINI_TOKEN_KEYS:
            if key not in tk:
                continue
            safe = readers._safe_tokens(tk.get(key))
            if safe is None:
                invalid = True
                break
            present_tokens[key] = safe
        if invalid:
            partial += 1
            continue

        inp = present_tokens.get("input", 0)
        outp = present_tokens.get("output", 0)
        cached = present_tokens.get("cached", 0)
        thoughts = present_tokens.get("thoughts", 0)
        tool = present_tokens.get("tool", 0)
        total_raw = present_tokens.get("total", 0)

        if inp == 0 and outp == 0 and cached == 0 and thoughts == 0 and tool == 0 and total_raw == 0:
            ZERO_TOKEN_COUNT += 1
            continue

        dt = _parse_timestamp(msg.get("timestamp"))
        if dt is None:
            MISSING_TIME_COUNT += 1
            partial += 1
            continue

        if msg_id:
            seen_ids.add(msg_id)

        total = total_raw if total_raw > 0 else (inp + outp + thoughts + tool)
        model = _normalize_model(msg.get("model")) or file_model or "unknown"
        billing = readers._qwen_billing(present_tokens)

        record = {
            "source": "qwen",
            "ts": dt.isoformat(),
            "date": dt.date().isoformat(),
            "model": model,
            "input": inp,               # input includes cached (Gemini CLI schema)
            "output": outp + thoughts,  # matches gemini_parse
            "cache_read": cached,
            "cache_write": 0,
            "total": total,
            "session": session_id,
            "billing": billing,
        }
        readers._sanitize_token_record(record, "qwen")
        records.append(record)

    return records, partial


def _parse_usage_jsonl_state(path: str) -> tuple[list[dict], int]:
    """Parse one Qwen monthly ``token-usage-*.jsonl`` file."""
    global MISSING_TIME_COUNT, ZERO_TOKEN_COUNT

    readers = globals().get("readers") or __getattr__("readers")

    size = os.path.getsize(path)
    if size > readers.MAX_FILE_BYTES:
        raise OSError("source file exceeds size limit")

    stem = os.path.splitext(os.path.basename(os.fspath(path)))[0] or "unknown"
    seen_ids: set[str] = set()
    records: list[dict] = []
    partial = 0

    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        for raw_line in fh:
            line = raw_line.strip()
            if not line:
                continue
            if (
                len(line) >= _PREFILTER_MIN_LEN
                and line[0] == "{"
                and line[-1] == "}"
                and '"usage"' not in line
                and "\\u" not in line
                and (
                    not seen_ids
                    or (
                        '"requestId"' not in line
                        and '"request_id"' not in line
                        and '"id"' not in line
                    )
                )
            ):
                partial += 1
                continue
            try:
                entry = json.loads(line, parse_constant=_reject_json_constant)
            except (ValueError, RecursionError):
                partial += 1
                continue
            if not isinstance(entry, dict):
                partial += 1
                continue

            req_id = (
                _extract_nonempty_str(entry.get("requestId"))
                or _extract_nonempty_str(entry.get("request_id"))
                or _extract_nonempty_str(entry.get("id"))
            )
            if req_id and req_id in seen_ids:
                continue

            raw_usage = entry.get("usage")
            if not isinstance(raw_usage, dict):
                partial += 1
                continue

            usage_present: dict[str, int] = {}
            invalid = False
            for key in _JSONL_USAGE_KEYS:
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

            has_cached_tokens = "cached_tokens" in usage_present
            has_cache_read = "cache_read_input_tokens" in usage_present
            if has_cached_tokens and has_cache_read:
                if usage_present["cached_tokens"] != usage_present["cache_read_input_tokens"]:
                    partial += 1
                    continue

            inp = usage_present.get("input_tokens", 0)
            outp = usage_present.get("output_tokens", 0)
            cached = usage_present.get(
                "cached_tokens",
                usage_present.get("cache_read_input_tokens", 0),
            )
            cache_write = usage_present.get("cache_creation_input_tokens", 0)
            total_raw = usage_present.get("total_tokens", 0)

            if inp == 0 and outp == 0 and cached == 0 and cache_write == 0 and total_raw == 0:
                ZERO_TOKEN_COUNT += 1
                continue

            dt = _parse_timestamp(entry.get("timestamp"))
            if dt is None:
                MISSING_TIME_COUNT += 1
                partial += 1
                continue

            sum_included = inp + outp + cache_write
            sum_separate = inp + outp + cached + cache_write

            # Normalize into canonical Gemini/Qwen billing shape where `input`
            # includes `cached`, matching `_qwen_billing` and `_cached_billing_valid`.
            if "total_tokens" in usage_present:
                if cached > 0 and total_raw == sum_included and cached <= inp:
                    canon_input = inp
                elif cached > 0 and total_raw == sum_separate:
                    canon_input = inp + cached
                else:
                    canon_input = inp
                total = total_raw
            else:
                if cached > 0 and has_cache_read and not has_cached_tokens:
                    canon_input = inp + cached
                    total = sum_separate
                else:
                    canon_input = inp
                    total = sum_included

            if req_id:
                seen_ids.add(req_id)

            billing_input = {
                "input": canon_input,
                "output": outp,
                "cached": cached,
                "thoughts": 0,
                "tool": 0,
                "total": total,
            }
            if cache_write or "cache_creation_input_tokens" in usage_present:
                billing_input["cache_write"] = cache_write
            billing = readers._qwen_billing(billing_input)

            session_id = (
                _extract_nonempty_str(entry.get("sessionId"))
                or _extract_nonempty_str(entry.get("session_id"))
                or stem
            )
            model = _normalize_model(entry.get("model")) or "unknown"

            record = {
                "source": "qwen",
                "ts": dt.isoformat(),
                "date": dt.date().isoformat(),
                "model": model,
                "input": canon_input,
                "output": outp,
                "cache_read": cached,
                "cache_write": cache_write,
                "total": total,
                "session": session_id,
                "billing": billing,
            }
            readers._sanitize_token_record(record, "qwen")
            records.append(record)

    return records, partial


def parse_state(path: str) -> tuple[list[dict], int]:
    """Return ``(records, partial)`` for one Qwen session JSON or usage JSONL file."""
    if os.fspath(path).lower().endswith(".jsonl"):
        return _parse_usage_jsonl_state(path)
    return _parse_session_json_state(path)


def parse(path: str) -> list[dict]:
    return parse_state(path)[0]
