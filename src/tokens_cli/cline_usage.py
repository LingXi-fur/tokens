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
import ntpath
import os
import posixpath
import stat
import sys

from . import config

# Module-level diagnostics counters (exposed for optional diagnostics/tests).
MISSING_TIME_COUNT = 0
ZERO_TOKEN_COUNT = 0

_PREFILTER_MIN_LEN = 64


def __getattr__(name: str):
    """Lazily load heavy sibling modules when accessed as module attributes."""
    if name == "readers":
        from . import readers as mod
        return mod
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

EXTRA_CLINE_EDITOR_DIRS = (
    "Kiro",
    "Trae",
    "Antigravity",
    "Positron",
)
CLINE_EDITOR_DIRS = config.CLINE_EDITOR_DIRS + EXTRA_CLINE_EDITOR_DIRS
CLINE_EXTENSION_IDS = config.CLINE_EXTENSION_IDS
_CLINE_EXTENSION_LABELS = {
    "saoudrizwan.claude-dev": "cline",
    "rooveterinaryinc.roo-cline": "roo",
    "kilocode.kilo-code": "kilo",
}
_DEFAULT_CONFIG_CLINE_DIRS = config.CLINE_DIRS

_TOKEN_KEYS = ("tokensIn", "tokensOut", "cacheReads", "cacheWrites")
_MODEL_KEYS = ("model", "apiModelId")


def _resolve_editor_roots(editors, env=None, home: str | None = None, platform: str | None = None) -> tuple[str, ...]:
    env_map = os.environ if env is None else env
    native = platform is None
    plat = sys.platform if platform is None else platform
    is_win = plat == "win32"
    fold_case = plat in ("win32", "darwin")
    pathmod = os.path if native else (ntpath if is_win else posixpath)
    norm = pathmod.normpath
    base_home = config._home(home)

    if is_win:
        appdata = env_map.get("APPDATA")
        root = appdata.strip() if isinstance(appdata, str) and appdata.strip() else pathmod.join(base_home, "AppData", "Roaming")
        storages = (
            pathmod.join(root, editor, "User", "globalStorage")
            for editor in editors
        )
    elif plat == "darwin":
        storages = (
            pathmod.join(
                base_home, "Library", "Application Support", editor, "User", "globalStorage"
            )
            for editor in editors
        )
    else:
        xdg = env_map.get("XDG_CONFIG_HOME")
        root = xdg.strip() if isinstance(xdg, str) and xdg.strip() else pathmod.join(base_home, ".config")
        storages = (
            pathmod.join(root, editor, "User", "globalStorage")
            for editor in editors
        )

    seen: set[str] = set()
    out: list[str] = []
    for storage in storages:
        for ext_id in CLINE_EXTENSION_IDS:
            cleaned = norm(pathmod.join(storage, ext_id, "tasks"))
            if native:
                key = _canon_key(cleaned)
            else:
                key = cleaned.lower() if fold_case else cleaned
            if key in seen:
                continue
            seen.add(key)
            out.append(cleaned)
    return tuple(out)


def _resolve_cline_dirs(env=None, home: str | None = None, platform: str | None = None) -> tuple[str, ...]:
    env_map = os.environ if env is None else env
    native = platform is None
    plat = sys.platform if platform is None else platform
    is_win = plat == "win32"
    sep = os.pathsep if native else (";" if is_win else ":")
    override = env_map.get("TOKENS_CLINE_DIR")
    if isinstance(override, str) and override.strip():
        parts = [entry.strip() for entry in override.split(sep) if entry.strip()]
        if parts:
            return config.resolve_cline_dirs(env=env_map, home=home, platform=platform)
    return _resolve_editor_roots(CLINE_EDITOR_DIRS, env=env_map, home=home, platform=platform)


def resolve_default_roots(env=None, home: str | None = None, platform: str | None = None) -> tuple[str, ...]:
    """Default editor globalStorage tasks roots for Cline, Roo Code, and Kilo Code."""
    env_map = {} if env is None else env
    if "TOKENS_CLINE_DIR" in env_map:
        env_map = {k: v for k, v in env_map.items() if k != "TOKENS_CLINE_DIR"}
    return _resolve_cline_dirs(env=env_map, home=home, platform=platform)


def resolve_roots(env=None, home: str | None = None, platform: str | None = None) -> tuple[str, ...]:
    """Effective Cline-family tasks roots (honors ``TOKENS_CLINE_DIR``)."""
    return _resolve_cline_dirs(env=env, home=home, platform=platform)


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
    if isinstance(override, str) and override.strip():
        parts = [entry.strip() for entry in override.split(os.pathsep) if entry.strip()]
        if parts:
            return _dedup_roots(parts)
    if config.CLINE_DIRS is _DEFAULT_CONFIG_CLINE_DIRS:
        return _dedup_roots(
            tuple(config.CLINE_DIRS)
            + _resolve_editor_roots(
                EXTRA_CLINE_EDITOR_DIRS,
                env=os.environ,
                home=config.HOME,
                platform=None,
            )
        )
    return _dedup_roots(config.CLINE_DIRS)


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


def discover() -> list[str]:
    """Discover readable ``<tasks_root>/<task_id>/ui_messages.json`` files.

    Deduplicated by resolved path and file identity; never opens any file and
    never includes ``api_conversation_history.json`` or symlinks.
    """
    found: list[str] = []
    seen: set[str] = set()
    seen_inodes: set[tuple[int, int]] = set()
    seen_roots: set[str] = set()
    for root in _get_roots():
        try:
            if not os.path.isdir(root):
                continue
            root_key = _canon_key(root, fallback_abs=True)
        except (OSError, ValueError):
            continue
        if root_key in seen_roots:
            continue
        seen_roots.add(root_key)
        try:
            with os.scandir(root) as it:
                entries = list(it)
        except (OSError, ValueError):
            continue
        for entry in entries:
            try:
                if entry.is_symlink() or not entry.is_dir(follow_symlinks=False):
                    continue
            except (OSError, ValueError):
                continue
            candidate = os.path.join(entry.path, "ui_messages.json")
            try:
                if os.path.islink(candidate):
                    continue
                st = os.stat(candidate, follow_symlinks=False)
            except (OSError, ValueError):
                continue
            if not stat.S_ISREG(st.st_mode):
                continue
            key = _canon_key(candidate, fallback_abs=True)
            if key in seen:
                continue
            ino_key = (st.st_dev, st.st_ino) if st.st_ino else None
            if ino_key is not None and ino_key in seen_inodes:
                continue
            seen.add(key)
            if ino_key is not None:
                seen_inodes.add(ino_key)
            found.append(candidate)
    found.sort()
    return found


def inspect_cline_roots(
    *,
    home: str | None = None,
    env=None,
    platform_name: str | None = None,
) -> dict:
    """Read-only, privacy-safe diagnostics across env overrides and 9x3 IDE roots.

    Inspects configured ``TOKENS_CLINE_DIR`` entries (if any) and all
    ``CLINE_EDITOR_DIRS`` x ``CLINE_EXTENSION_IDS`` candidate task roots without
    opening any file or writing to disk. Never includes real host paths,
    usernames, directory names, or raw environment variable values in output.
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

    env_parts: list[str] = []
    override = env_map.get("TOKENS_CLINE_DIR")
    if isinstance(override, str) and override.strip():
        env_parts = [entry.strip() for entry in override.split(sep) if entry.strip()]
    configured_override = bool(env_parts)

    candidates: list[tuple[str, str, str, str]] = []
    for raw_entry in env_parts:
        candidates.append(("env", "env", "env", norm(raw_entry)))

    if is_win:
        appdata = env_map.get("APPDATA")
        base_root = (
            appdata.strip()
            if isinstance(appdata, str) and appdata.strip()
            else pathmod.join(base_home, "AppData", "Roaming")
        )
        for editor in CLINE_EDITOR_DIRS:
            storage = pathmod.join(base_root, editor, "User", "globalStorage")
            for ext_id in CLINE_EXTENSION_IDS:
                ext_label = _CLINE_EXTENSION_LABELS.get(ext_id, ext_id)
                candidates.append(
                    (editor, ext_label, "ide", norm(pathmod.join(storage, ext_id, "tasks")))
                )
    elif plat == "darwin":
        for editor in CLINE_EDITOR_DIRS:
            storage = pathmod.join(
                base_home, "Library", "Application Support", editor, "User", "globalStorage"
            )
            for ext_id in CLINE_EXTENSION_IDS:
                ext_label = _CLINE_EXTENSION_LABELS.get(ext_id, ext_id)
                candidates.append(
                    (editor, ext_label, "ide", norm(pathmod.join(storage, ext_id, "tasks")))
                )
    else:
        xdg = env_map.get("XDG_CONFIG_HOME")
        base_root = (
            xdg.strip()
            if isinstance(xdg, str) and xdg.strip()
            else pathmod.join(base_home, ".config")
        )
        for editor in CLINE_EDITOR_DIRS:
            storage = pathmod.join(base_root, editor, "User", "globalStorage")
            for ext_id in CLINE_EXTENSION_IDS:
                ext_label = _CLINE_EXTENSION_LABELS.get(ext_id, ext_id)
                candidates.append(
                    (editor, ext_label, "ide", norm(pathmod.join(storage, ext_id, "tasks")))
                )

    seen_root_keys: set[str] = set()
    seen_root_inodes: set[tuple[int, int]] = set()
    seen_file_keys: set[str] = set()
    seen_file_inodes: set[tuple[int, int]] = set()

    roots_out: list[dict] = []
    by_ide: dict[str, dict[str, int]] = {
        editor: {"existing_roots": 0, "unique_active_roots": 0, "task_dirs": 0}
        for editor in CLINE_EDITOR_DIRS
    }
    by_extension: dict[str, dict[str, int]] = {
        _CLINE_EXTENSION_LABELS.get(ext_id, ext_id): {
            "existing_roots": 0,
            "unique_active_roots": 0,
            "task_dirs": 0,
        }
        for ext_id in CLINE_EXTENSION_IDS
    }
    if configured_override:
        by_ide["env"] = {"existing_roots": 0, "unique_active_roots": 0, "task_dirs": 0}
        by_extension["env"] = {"existing_roots": 0, "unique_active_roots": 0, "task_dirs": 0}

    existing_roots = 0
    unique_active_roots = 0
    deduped_roots = 0
    total_task_dirs = 0

    for ide, ext_label, source_kind, root_path in candidates:
        exists = False
        task_dir_count = 0
        deduped_duplicate = False

        if probe_fs:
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
                        with os.scandir(root_path) as it:
                            entries = list(it)
                    except (OSError, ValueError):
                        entries = []
                    for entry in entries:
                        try:
                            if entry.is_symlink() or not entry.is_dir(follow_symlinks=False):
                                continue
                        except (OSError, ValueError):
                            continue
                        candidate_file = os.path.join(entry.path, "ui_messages.json")
                        try:
                            if os.path.islink(candidate_file):
                                continue
                            file_st = os.stat(candidate_file, follow_symlinks=False)
                        except (OSError, ValueError):
                            continue
                        if not stat.S_ISREG(file_st.st_mode):
                            continue
                        file_key = _canon_key(candidate_file, fallback_abs=True)
                        if file_key in seen_file_keys:
                            continue
                        file_ino = (file_st.st_dev, file_st.st_ino) if file_st.st_ino else None
                        if file_ino is not None and file_ino in seen_file_inodes:
                            continue
                        seen_file_keys.add(file_key)
                        if file_ino is not None:
                            seen_file_inodes.add(file_ino)
                        task_dir_count += 1

        if exists:
            existing_roots += 1
            by_ide[ide]["existing_roots"] += 1
            by_extension[ext_label]["existing_roots"] += 1
            if deduped_duplicate:
                deduped_roots += 1
            else:
                unique_active_roots += 1
                total_task_dirs += task_dir_count
                by_ide[ide]["unique_active_roots"] += 1
                by_ide[ide]["task_dirs"] += task_dir_count
                by_extension[ext_label]["unique_active_roots"] += 1
                by_extension[ext_label]["task_dirs"] += task_dir_count

        roots_out.append(
            {
                "ide": ide,
                "extension": ext_label,
                "source_kind": source_kind,
                "exists": exists,
                "task_dir_count": task_dir_count,
                "deduped_duplicate": deduped_duplicate,
            }
        )

    return {
        "configured_override": configured_override,
        "roots": roots_out,
        "summary": {
            "total_candidates": len(roots_out),
            "existing_roots": existing_roots,
            "unique_active_roots": unique_active_roots,
            "deduped_roots": deduped_roots,
            "total_task_dirs": total_task_dirs,
            "by_ide": by_ide,
            "by_extension": by_extension,
        },
    }


def _parse_ts_ms(value) -> datetime | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if value <= 0:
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

    from . import readers

    size = os.path.getsize(path)
    if size > readers.MAX_FILE_BYTES:
        raise OSError("source file exceeds size limit")

    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            raw = fh.read()
    except OSError:
        raise

    if '"api_req_started"' not in raw and "\\u" not in raw:
        if len(raw) >= _PREFILTER_MIN_LEN and raw[0] == "[" and raw[-1] == "]":
            return [], 0
        stripped = raw.strip()
        if stripped == "[]" or (
            len(stripped) >= _PREFILTER_MIN_LEN
            and stripped[0] == "["
            and stripped[-1] == "]"
        ):
            return [], 0

    try:
        data = json.loads(raw)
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
