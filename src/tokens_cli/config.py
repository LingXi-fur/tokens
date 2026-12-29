"""Runtime paths and user-facing defaults."""
import ntpath
import os
import posixpath
import re
import sys
import time
from datetime import datetime, timedelta, timezone, tzinfo

HOME = os.path.expanduser("~")


def _env(env):
    return os.environ if env is None else env


def _home(home):
    return os.path.expanduser("~") if home is None else home


def resolve_claude_projects(env=None, home=None):
    """Official Claude Code transcript root: $CLAUDE_CONFIG_DIR/projects."""
    value = _env(env).get("CLAUDE_CONFIG_DIR")
    base = value if value else _home(home)
    return os.path.join(base, "projects") if value else os.path.join(base, ".claude", "projects")


def _codex_home(env, home):
    value = _env(env).get("CODEX_HOME")
    return value if value else os.path.join(_home(home), ".codex")


def resolve_codex_sessions(env=None, home=None):
    return os.path.join(_codex_home(env, home), "sessions")


def resolve_codex_archived_sessions(env=None, home=None):
    return os.path.join(_codex_home(env, home), "archived_sessions")


def resolve_gemini_tmp(env=None, home=None):
    """$GEMINI_CLI_HOME is a home-like root, so keep the extra .gemini layer."""
    value = _env(env).get("GEMINI_CLI_HOME")
    base = value if value else _home(home)
    return os.path.join(base, ".gemini", "tmp")


def _is_rooted_path(value, pathmod=None):
    """Return True for absolute paths and drive-less Windows rooted paths.

    Python 3.13+ changed ``ntpath.isabs('/xxx')`` and ``ntpath.isabs('\\\\xxx')``
    from True to False because they lack a drive letter. Treating leading path
    separators consistently prevents ``OPENCODE_DB='/xxx'`` from being joined
    onto ``data_root``'s drive on Python 3.13+.
    """
    mod = os.path if pathmod is None else pathmod
    if mod.isabs(value):
        return True
    if getattr(mod, "__name__", "") == "ntpath" and value.startswith(("/", "\\")):
        return True
    return False


_WIN_DRIVE_RE = re.compile(r"[A-Za-z]:")


def recorded_pathmod(value):
    """Path module matching how *another tool* wrote ``value``, not the host.

    Session logs and project registries may come from WSL, a devcontainer or
    another OS, so their shape decides: a drive letter or a leading backslash
    means Windows rules, anything else POSIX rules.
    """
    if _WIN_DRIVE_RE.match(value) or value.startswith("\\"):
        return ntpath
    return posixpath


def is_recorded_abs(value):
    """True for an absolute path recorded by another tool, POSIX or Windows.

    Accepts ``/x``, ``C:\\x``, ``c:/x``, ``\\\\server\\share\\x`` and the
    drive-less ``\\x`` on every host and Python version; relative, drive-
    relative (``C:x``), empty, NUL-containing and non-string values are not.
    Only use it to decide whether to *keep* a recorded path; anything that
    touches the local filesystem must still check :func:`_is_rooted_path`.
    """
    if not isinstance(value, str) or not value or "\x00" in value:
        return False
    return _is_rooted_path(value, recorded_pathmod(value))


def resolve_opencode_db(env=None, home=None):
    """OpenCode data dir plus optional OPENCODE_DB (absolute or file name)."""
    env = _env(env)
    is_win = getattr(os.path, "__name__", "") == "ntpath"
    norm = os.path.normpath if is_win else (lambda p: p)
    data_root = env.get("XDG_DATA_HOME") or os.path.join(
        _home(home), ".local", "share")
    value = env.get("OPENCODE_DB")
    if value and value != ":memory:":
        if _is_rooted_path(value, os.path):
            return norm(value)
        return norm(os.path.join(data_root, "opencode", value))
    return norm(os.path.join(data_root, "opencode", "opencode.db"))


CLINE_EDITOR_DIRS = (
    "Code",
    "Code - Insiders",
    "Cursor",
    "Windsurf",
    "VSCodium",
)

CLINE_EXTENSION_IDS = (
    "saoudrizwan.claude-dev",
    "rooveterinaryinc.roo-cline",
    "kilocode.kilo-code",
)


def resolve_cline_dirs(env=None, home=None, platform=None):
    """Editor globalStorage tasks roots for Cline, Roo Code, and Kilo Code.

    Scans VS Code, VS Code Insiders, Cursor, Windsurf, and VSCodium across
    macOS, Linux, and Windows. When ``TOKENS_CLINE_DIR`` is set and non-empty,
    it overrides all defaults (supporting a single directory or
    ``os.pathsep``-separated directories; when ``platform='win32'`` is passed
    explicitly, ``;`` is used).
    """
    env_map = _env(env)
    native = platform is None
    plat = sys.platform if platform is None else platform
    is_win = plat == "win32"
    fold_case = plat in ("win32", "darwin")
    pathmod = os.path if native else (ntpath if is_win else posixpath)
    sep = os.pathsep if native else (";" if is_win else ":")
    norm = pathmod.normpath

    def _dedup(paths):
        seen = set()
        out = []
        for raw in paths:
            cleaned = norm(raw)
            if native:
                try:
                    key = os.path.normcase(os.path.realpath(cleaned))
                except (OSError, ValueError):
                    key = os.path.normcase(cleaned)
                if fold_case:
                    key = key.lower()
            else:
                key = cleaned.lower() if fold_case else cleaned
            if key in seen:
                continue
            seen.add(key)
            out.append(cleaned)
        return tuple(out)

    override = env_map.get("TOKENS_CLINE_DIR")
    if isinstance(override, str) and override:
        parts = [entry.strip() for entry in override.split(sep) if entry.strip()]
        if parts:
            return _dedup(parts)

    base_home = _home(home)
    if is_win:
        root = env_map.get("APPDATA") or pathmod.join(base_home, "AppData", "Roaming")
        storages = (
            pathmod.join(root, editor, "User", "globalStorage")
            for editor in CLINE_EDITOR_DIRS
        )
    elif plat == "darwin":
        storages = (
            pathmod.join(
                base_home, "Library", "Application Support", editor, "User", "globalStorage"
            )
            for editor in CLINE_EDITOR_DIRS
        )
    else:
        root = env_map.get("XDG_CONFIG_HOME") or pathmod.join(base_home, ".config")
        storages = (
            pathmod.join(root, editor, "User", "globalStorage")
            for editor in CLINE_EDITOR_DIRS
        )
    return _dedup(
        pathmod.join(storage, ext_id, "tasks")
        for storage in storages
        for ext_id in CLINE_EXTENSION_IDS
    )


CLAUDE_PROJECTS = resolve_claude_projects(home=HOME)
GEMINI_TMP = resolve_gemini_tmp(home=HOME)
CODEX_SESSIONS = resolve_codex_sessions(home=HOME)
CODEX_ARCHIVED_SESSIONS = resolve_codex_archived_sessions(home=HOME)
# OpenCode（sst/opencode）把会话与逐条助手消息用量存进 XDG 数据目录下的 SQLite。
OPENCODE_DB = resolve_opencode_db(home=HOME)
CLINE_DIRS = resolve_cline_dirs(home=HOME)


def resolve_pi_agent_dir(env=None, home=None, platform=None):
    """Effective ``pi`` agent directory: ``$PI_CODING_AGENT_DIR`` or ``~/.pi/agent``."""
    env_map = _env(env)
    native = platform is None
    plat = sys.platform if platform is None else platform
    is_win = plat == "win32"
    pathmod = os.path if native else (ntpath if is_win else posixpath)
    override = env_map.get("PI_CODING_AGENT_DIR")
    if isinstance(override, str) and override.strip():
        return pathmod.normpath(override.strip())
    return pathmod.normpath(pathmod.join(_home(home), ".pi", "agent"))


def resolve_pi_sessions_dir(env=None, home=None, platform=None):
    """Effective ``pi`` sessions directory: ``<agent_dir>/sessions``."""
    native = platform is None
    plat = sys.platform if platform is None else platform
    is_win = plat == "win32"
    pathmod = os.path if native else (ntpath if is_win else posixpath)
    return pathmod.normpath(pathmod.join(resolve_pi_agent_dir(env=env, home=home, platform=platform), "sessions"))


PI_SESSIONS_DIR = resolve_pi_sessions_dir(home=HOME)


def resolve_qwen_dir(env=None, home=None, platform=None):
    """Effective ``qwen`` root directory: ``$TOKENS_QWEN_DIR``, ``$QWEN_HOME/tmp``, or ``~/.qwen/tmp``."""
    env_map = _env(env)
    native = platform is None
    plat = sys.platform if platform is None else platform
    is_win = plat == "win32"
    pathmod = os.path if native else (ntpath if is_win else posixpath)
    override = env_map.get("TOKENS_QWEN_DIR")
    if isinstance(override, str) and override.strip():
        return pathmod.normpath(override.strip())
    qwen_home = env_map.get("QWEN_HOME")
    if isinstance(qwen_home, str) and qwen_home.strip():
        return pathmod.normpath(pathmod.join(qwen_home.strip(), "tmp"))
    return pathmod.normpath(pathmod.join(_home(home), ".qwen", "tmp"))


def resolve_qwen_usage_dir(env=None, home=None, platform=None):
    """Effective ``qwen`` usage JSONL directory (``<root>/usage``)."""
    env_map = _env(env)
    native = platform is None
    plat = sys.platform if platform is None else platform
    is_win = plat == "win32"
    pathmod = os.path if native else (ntpath if is_win else posixpath)
    override = env_map.get("TOKENS_QWEN_DIR")
    if isinstance(override, str) and override.strip():
        return pathmod.normpath(pathmod.join(override.strip(), "usage"))
    qwen_home = env_map.get("QWEN_HOME")
    if isinstance(qwen_home, str) and qwen_home.strip():
        return pathmod.normpath(pathmod.join(qwen_home.strip(), "usage"))
    return pathmod.normpath(pathmod.join(_home(home), ".qwen", "usage"))


QWEN_TMP_DIR = resolve_qwen_dir(home=HOME)


def _cache_root():
    if sys.platform == "win32":
        return os.environ.get("LOCALAPPDATA", os.path.join(HOME, "AppData", "Local"))
    if sys.platform == "darwin":
        return os.path.join(HOME, "Library", "Caches")
    return os.environ.get("XDG_CACHE_HOME", os.path.join(HOME, ".cache"))


class _SystemLocalTimezone(tzinfo):
    def _timestamp(self, dt):
        return time.mktime((
            dt.year, dt.month, dt.day, dt.hour, dt.minute, dt.second,
            dt.weekday(), 0, -1,
        ))

    def utcoffset(self, dt):
        if dt is None:
            return None
        timestamp = self._timestamp(dt)
        local = datetime.fromtimestamp(timestamp)
        utc = datetime.fromtimestamp(timestamp, timezone.utc).replace(tzinfo=None)
        return local - utc

    def dst(self, dt):
        if dt is None:
            return None
        timestamp = self._timestamp(dt)
        if time.localtime(timestamp).tm_isdst <= 0:
            return timedelta(0)
        return timedelta(seconds=time.timezone - time.altzone)

    def tzname(self, dt):
        if dt is None:
            return None
        timestamp = self._timestamp(dt)
        is_dst = time.localtime(timestamp).tm_isdst > 0
        return time.tzname[1 if is_dst else 0]

    def fromutc(self, dt):
        if dt.tzinfo is not self:
            raise ValueError("fromutc: dt.tzinfo is not self")
        timestamp = datetime(*dt.timetuple()[:6], tzinfo=timezone.utc).timestamp()
        return datetime.fromtimestamp(timestamp).replace(tzinfo=self)

    def __str__(self):
        return "system local time"


_SYSTEM_LOCAL_TIMEZONE = _SystemLocalTimezone()


def _system_zone_name():
    for path in ("/etc/localtime", "/var/db/timezone/zoneinfo/default"):
        target = os.path.realpath(path)
        marker = "/zoneinfo/"
        if marker in target:
            return target.split(marker, 1)[1]
    try:
        with open("/etc/timezone", "r", encoding="utf-8") as fh:
            return fh.read().strip() or None
    except OSError:
        return None


def _zoneinfo_classes():
    mod_globals = globals()
    zi = mod_globals.get("ZoneInfo")
    zi_err = mod_globals.get("ZoneInfoNotFoundError")
    if zi is None or zi_err is None:
        from zoneinfo import ZoneInfo as zi, ZoneInfoNotFoundError as zi_err
        mod_globals["ZoneInfo"] = zi
        mod_globals["ZoneInfoNotFoundError"] = zi_err
    return zi, zi_err


def _system_timezone():
    configured = os.environ.get("TOKENS_TIMEZONE") or os.environ.get("TZ") or _system_zone_name()
    if configured:
        zone_info, zone_info_not_found = _zoneinfo_classes()
        try:
            return zone_info(configured)
        except zone_info_not_found:
            pass
    return _SYSTEM_LOCAL_TIMEZONE


def _current_tz():
    mod_globals = globals()
    if "TZ" not in mod_globals:
        mod_globals["TZ"] = _system_timezone()
    return mod_globals["TZ"]


def __getattr__(name):
    if name == "TZ":
        return _current_tz()
    if name in ("ZoneInfo", "ZoneInfoNotFoundError"):
        zi, zi_err = _zoneinfo_classes()
        return zi if name == "ZoneInfo" else zi_err
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


CACHE_DIR = os.path.join(_cache_root(), "ai-cli-tokens")
# records-v8：文件名沿用 v8 结构；records 内 _v 独立演进（当前 30：v26 起 OpenCode 的
# compaction 摘要调用计入用量，v27 起 Antigravity 按 TOKENS_PROJECT_ROOTS 为非 git 项目补 cwd，
# v28 起嵌套根目录取最具体的那个且根目录下的文件不算项目，v29 起忽略 Antigravity
# 自身数据目录并在 Cwd/多项目冲突时留空，v30 起修正 Gemini CLI 的 input 含 cached 语义与
# total 守恒校验；旧版本缓存作废重读），旧文件不删除。
CACHE_FILE = os.path.join(CACHE_DIR, "records-v8.json")
OUT_DIR = os.path.abspath(os.path.join(os.getcwd(), "out"))
SESSION_SUMMARY_FILE = os.path.join(OUT_DIR, "session_summaries.json")
DEFAULT_SOURCES = ["auto"]

#: Environment variable listing directories whose first-level children are
#: treated as projects (used when a session has no single git repository).
PROJECT_ROOTS_ENV = "TOKENS_PROJECT_ROOTS"


def project_roots():
    """Absolute, existing directories from ``TOKENS_PROJECT_ROOTS``.

    Entries are separated by :data:`os.pathsep`. Relative paths, missing
    directories, empty entries and duplicates are ignored, so an invalid
    configuration behaves exactly like an unset one.
    """
    raw = os.environ.get(PROJECT_ROOTS_ENV, "")
    roots = []
    seen = set()
    for entry in raw.split(os.pathsep):
        entry = entry.strip()
        if not entry or not _is_rooted_path(entry):
            continue
        try:
            if not os.path.isdir(entry):
                continue
            root = os.path.realpath(entry)
        except (OSError, ValueError):
            continue
        if root in seen:
            continue
        seen.add(root)
        roots.append(root)
    return roots


def project_roots_signature():
    """Cache signature: the effective roots, empty when none are configured."""
    return os.pathsep.join(project_roots())


def project_child(path, roots=None, child_cache=None):
    """First-level project directory under a configured root, if any.

    ``path`` is a resolved absolute path and ``roots`` are absolute, existing
    directories (defaulting to :func:`project_roots`). Nested roots use the
    most specific (longest) match. A path outside every root, equal to a root
    itself, or directly inside a root without a first-level directory (a
    root-level file) returns ``None``.
    """
    if not path:
        return None
    if roots is None:
        roots = project_roots()
    if not roots:
        return None
    ordered = sorted(roots, key=len, reverse=True)
    real_key = os.path.normcase(path)
    for root in ordered:
        prefix = root if root.endswith(os.sep) else root + os.sep
        if not real_key.startswith(os.path.normcase(prefix)):
            continue
        relative = path[len(prefix):]
        first = relative.split(os.sep, 1)[0]
        if first:
            child = os.path.join(root, first)
            if child_cache is None:
                is_dir = os.path.isdir(child)
            else:
                if child not in child_cache:
                    child_cache[child] = os.path.isdir(child)
                is_dir = child_cache[child]
            if is_dir:
                return child
        break
    return None

# Optional CCR (claude-code-router) configuration. When present, readers can
# resolve request aliases using this user's current router. A missing router
# never substitutes a project-maintainer-specific backend.
CCR_ROUTER_FILE = os.path.join(HOME, ".claude-code-router", "custom-router.js")

CONFIG_SOURCE_PATHS_SCHEMA = "tokens.config_source_paths.v1"

_SOURCE_PATH_ORDER = (
    "claude",
    "codex",
    "gemini",
    "opencode",
    "cline",
    "pi",
    "qwen",
    "ccr",
)

_SAFE_DISPLAY_PATHS = (
    "~/.claude/projects",
    "$CLAUDE_CONFIG_DIR/projects",
    "~/.codex/sessions",
    "$CODEX_HOME/sessions",
    "~/.gemini/tmp",
    "$GEMINI_CLI_HOME/.gemini/tmp",
    "~/.local/share/opencode/opencode.db",
    "$XDG_DATA_HOME/opencode/opencode.db",
    "~/.local/share/opencode/$OPENCODE_DB",
    "$XDG_DATA_HOME/opencode/$OPENCODE_DB",
    "$OPENCODE_DB",
    "$TOKENS_CLINE_DIR",
    "~/AppData/Roaming/{editor}/User/globalStorage/{ext}/tasks",
    "$APPDATA/{editor}/User/globalStorage/{ext}/tasks",
    "~/Library/Application Support/{editor}/User/globalStorage/{ext}/tasks",
    "~/.config/{editor}/User/globalStorage/{ext}/tasks",
    "$XDG_CONFIG_HOME/{editor}/User/globalStorage/{ext}/tasks",
    "~/.pi/agent/sessions",
    "$PI_CODING_AGENT_DIR/sessions",
    "~/.qwen/tmp",
    "$QWEN_HOME/tmp",
    "$TOKENS_QWEN_DIR",
    "~/.claude-code-router/app-data/usage.sqlite",
    "$TOKENS_CCR_DB",
)

_MD_SANITIZER_CACHE = None


def resolve_ccr_db(env=None, home=None):
    """Effective CCR SQLite DB path: ``$TOKENS_CCR_DB`` or default app-data DB.

    Matches ``ccr_usage.resolve_db_path`` semantics: accepts a file path or a
    directory containing ``usage.sqlite`` or ``app-data/usage.sqlite``, and
    returns ``""`` for NUL-containing or OS-invalid paths.
    """
    env_map = _env(env)
    raw = env_map.get("TOKENS_CCR_DB")
    if isinstance(raw, str):
        cleaned = raw.strip()
        if cleaned:
            if "\x00" in cleaned:
                return ""
            try:
                expanded = os.path.expanduser(cleaned)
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
    base = _home(home)
    try:
        base_str = os.fspath(base)
    except (TypeError, ValueError):
        return ""
    if not isinstance(base_str, str) or "\x00" in base_str:
        return ""
    return os.path.normpath(
        os.path.join(base_str, ".claude-code-router", "app-data", "usage.sqlite")
    )


def _safe_probe_path(path, kind):
    """Strictly read-only lstat check that never follows symlinks or crashes."""
    if not isinstance(path, str) or not path or "\x00" in path:
        return False, False
    import stat

    try:
        st = os.lstat(path)
    except (OSError, ValueError):
        return False, False
    mode = st.st_mode
    if stat.S_ISLNK(mode):
        return False, True
    if kind == "dir":
        return bool(stat.S_ISDIR(mode)), False
    if kind == "file":
        return bool(stat.S_ISREG(mode)), False
    return False, False


def _probe_candidates(paths, kind):
    seen = set()
    unique = []
    for item in paths:
        if item in seen:
            continue
        seen.add(item)
        unique.append(item)
    existing_count = 0
    any_symlink = False
    for candidate in unique:
        exists, is_link = _safe_probe_path(candidate, kind)
        if exists:
            existing_count += 1
        if is_link:
            any_symlink = True
    return len(unique), existing_count, any_symlink


def _safe_resolve_call(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except (OSError, ValueError, TypeError):
        return ""


def _nonblank_env_str(env_map, key):
    val = env_map.get(key)
    return isinstance(val, str) and bool(val.strip())


def inspect_source_paths(env=None, home=None, platform=None):
    """Read-only, privacy-safe inspection of the 8 local source paths.

    Never writes to disk, never mutates ``env``, and never emits real host
    paths or usernames in ``display_path`` (placeholders only).
    """
    raw_env = _env(env)
    env_map = raw_env if hasattr(raw_env, "get") else {}
    plat = sys.platform if platform is None else platform
    is_win = plat == "win32"
    is_darwin = plat == "darwin"
    pathmod = os.path if platform is None else (ntpath if is_win else posixpath)
    sep = os.pathsep if platform is None else (";" if is_win else ":")

    if home is None:
        base_home = _home(None)
    else:
        try:
            base_home = os.fspath(home)
        except (TypeError, ValueError):
            base_home = ""

    specs = []

    # 1. claude
    claude_env = env_map.get("CLAUDE_CONFIG_DIR")
    claude_via = "env" if isinstance(claude_env, str) and claude_env else "default"
    claude_display = "$CLAUDE_CONFIG_DIR/projects" if claude_via == "env" else "~/.claude/projects"
    claude_paths = [_safe_resolve_call(resolve_claude_projects, env=env_map, home=base_home)]
    specs.append(("claude", "dir", ["CLAUDE_CONFIG_DIR"], claude_via, claude_display, claude_paths))

    # 2. codex
    codex_env = env_map.get("CODEX_HOME")
    codex_via = "env" if isinstance(codex_env, str) and codex_env else "default"
    codex_display = "$CODEX_HOME/sessions" if codex_via == "env" else "~/.codex/sessions"
    codex_paths = [
        _safe_resolve_call(resolve_codex_sessions, env=env_map, home=base_home),
        _safe_resolve_call(resolve_codex_archived_sessions, env=env_map, home=base_home),
    ]
    specs.append(("codex", "dir", ["CODEX_HOME"], codex_via, codex_display, codex_paths))

    # 3. gemini
    gemini_env = env_map.get("GEMINI_CLI_HOME")
    gemini_via = "env" if isinstance(gemini_env, str) and gemini_env else "default"
    gemini_display = "$GEMINI_CLI_HOME/.gemini/tmp" if gemini_via == "env" else "~/.gemini/tmp"
    gemini_paths = [_safe_resolve_call(resolve_gemini_tmp, env=env_map, home=base_home)]
    specs.append(("gemini", "dir", ["GEMINI_CLI_HOME"], gemini_via, gemini_display, gemini_paths))

    # 4. opencode
    oc_xdg = env_map.get("XDG_DATA_HOME")
    oc_xdg_set = isinstance(oc_xdg, str) and bool(oc_xdg)
    oc_db = env_map.get("OPENCODE_DB")
    oc_db_set = isinstance(oc_db, str) and bool(oc_db) and oc_db != ":memory:"
    if oc_db_set:
        oc_via = "env"
        if "\x00" not in oc_db and _is_rooted_path(oc_db, pathmod):
            oc_display = "$OPENCODE_DB"
        elif oc_xdg_set:
            oc_display = "$XDG_DATA_HOME/opencode/$OPENCODE_DB"
        else:
            oc_display = "~/.local/share/opencode/$OPENCODE_DB"
    elif oc_xdg_set:
        oc_via = "env"
        oc_display = "$XDG_DATA_HOME/opencode/opencode.db"
    else:
        oc_via = "default"
        oc_display = "~/.local/share/opencode/opencode.db"
    oc_paths = [_safe_resolve_call(resolve_opencode_db, env=env_map, home=base_home)]
    specs.append(("opencode", "file", ["XDG_DATA_HOME", "OPENCODE_DB"], oc_via, oc_display, oc_paths))

    # 5. cline
    cline_override = env_map.get("TOKENS_CLINE_DIR")
    cline_override_set = (
        isinstance(cline_override, str)
        and bool(cline_override)
        and any(part.strip() for part in cline_override.split(sep))
    )
    if is_win:
        cline_env_vars = ["TOKENS_CLINE_DIR", "APPDATA"]
        appdata = env_map.get("APPDATA")
        appdata_set = isinstance(appdata, str) and bool(appdata)
        if cline_override_set:
            cline_via = "env"
            cline_display = "$TOKENS_CLINE_DIR"
        elif appdata_set:
            cline_via = "env"
            cline_display = "$APPDATA/{editor}/User/globalStorage/{ext}/tasks"
        else:
            cline_via = "default"
            cline_display = "~/AppData/Roaming/{editor}/User/globalStorage/{ext}/tasks"
    elif is_darwin:
        cline_env_vars = ["TOKENS_CLINE_DIR"]
        if cline_override_set:
            cline_via = "env"
            cline_display = "$TOKENS_CLINE_DIR"
        else:
            cline_via = "default"
            cline_display = "~/Library/Application Support/{editor}/User/globalStorage/{ext}/tasks"
    else:
        cline_env_vars = ["TOKENS_CLINE_DIR", "XDG_CONFIG_HOME"]
        xdg_cfg = env_map.get("XDG_CONFIG_HOME")
        xdg_cfg_set = isinstance(xdg_cfg, str) and bool(xdg_cfg)
        if cline_override_set:
            cline_via = "env"
            cline_display = "$TOKENS_CLINE_DIR"
        elif xdg_cfg_set:
            cline_via = "env"
            cline_display = "$XDG_CONFIG_HOME/{editor}/User/globalStorage/{ext}/tasks"
        else:
            cline_via = "default"
            cline_display = "~/.config/{editor}/User/globalStorage/{ext}/tasks"
    try:
        cline_paths = list(resolve_cline_dirs(env=env_map, home=base_home, platform=platform))
    except (OSError, ValueError, TypeError, AttributeError):
        cline_paths = []
    specs.append(("cline", "dir", cline_env_vars, cline_via, cline_display, cline_paths))

    # 6. pi
    pi_via = "env" if _nonblank_env_str(env_map, "PI_CODING_AGENT_DIR") else "default"
    pi_display = "$PI_CODING_AGENT_DIR/sessions" if pi_via == "env" else "~/.pi/agent/sessions"
    pi_paths = [_safe_resolve_call(resolve_pi_sessions_dir, env=env_map, home=base_home, platform=platform)]
    specs.append(("pi", "dir", ["PI_CODING_AGENT_DIR"], pi_via, pi_display, pi_paths))

    # 7. qwen
    if _nonblank_env_str(env_map, "TOKENS_QWEN_DIR"):
        qwen_via = "env"
        qwen_display = "$TOKENS_QWEN_DIR"
    elif _nonblank_env_str(env_map, "QWEN_HOME"):
        qwen_via = "env"
        qwen_display = "$QWEN_HOME/tmp"
    else:
        qwen_via = "default"
        qwen_display = "~/.qwen/tmp"
    qwen_paths = [
        _safe_resolve_call(resolve_qwen_dir, env=env_map, home=base_home, platform=platform),
        _safe_resolve_call(resolve_qwen_usage_dir, env=env_map, home=base_home, platform=platform),
    ]
    specs.append(("qwen", "dir", ["TOKENS_QWEN_DIR", "QWEN_HOME"], qwen_via, qwen_display, qwen_paths))

    # 8. ccr
    ccr_via = "env" if _nonblank_env_str(env_map, "TOKENS_CCR_DB") else "default"
    ccr_display = (
        "$TOKENS_CCR_DB"
        if ccr_via == "env"
        else "~/.claude-code-router/app-data/usage.sqlite"
    )
    ccr_paths = [_safe_resolve_call(resolve_ccr_db, env=env_map, home=base_home)]
    specs.append(("ccr", "file", ["TOKENS_CCR_DB"], ccr_via, ccr_display, ccr_paths))

    sources = []
    detected_sources = 0
    env_override_sources = 0
    for name, kind, env_vars, configured_via, display_path, paths in specs:
        candidate_count, existing_count, any_symlink = _probe_candidates(paths, kind)
        exists = existing_count > 0
        if exists:
            detected_sources += 1
        if configured_via == "env":
            env_override_sources += 1
        sources.append({
            "source": name,
            "kind": kind,
            "env_vars": list(env_vars),
            "configured_via": configured_via,
            "display_path": display_path,
            "exists": bool(exists),
            "is_symlink": bool(any_symlink),
            "candidate_count": int(candidate_count),
            "existing_count": int(existing_count),
        })

    return {
        "schema": CONFIG_SOURCE_PATHS_SCHEMA,
        "total_sources": len(_SOURCE_PATH_ORDER),
        "detected_sources": detected_sources,
        "env_override_sources": env_override_sources,
        "sources": sources,
    }


def _get_md_sanitizer():
    """Lazily compile markdown redaction patterns (no cold-import cost)."""
    global _MD_SANITIZER_CACHE
    if _MD_SANITIZER_CACHE is not None:
        return _MD_SANITIZER_CACHE
    import unicodedata

    ansi_7bit = re.compile(
        r"\x1b(?:"
        r"\[[0-?]*[ -/]*[@-~]?"
        r"|\][^\x07\x1b]*(?:\x07|\x1b\\)?"
        r"|[PX^_][^\x1b]*(?:\x1b\\)?"
        r"|[()*+][ -~]?"
        r"|[@-Z\\-_]"
        r")"
    )
    ansi_c1 = re.compile(
        r"\x9b[0-?]*[ -/]*[@-~]?"
        r"|\x9d[^\x07\x1b\x9c]*(?:\x07|\x1b\\|\x9c)?"
        r"|[\x90\x98\x9e\x9f][^\x1b\x9c]*(?:\x1b\\|\x9c)?"
    )
    ws_re = re.compile(r"\s+")
    # Linear-time root-prefix finder (no nested quantifiers).
    path_root_re = re.compile(
        r"(?i)(?:"
        r"(?P<envplaceholder>\$[A-Z][A-Z0-9_]{1,31})"
        r"|(?P<fileuri>\bfile:(?://|/))"
        r"|(?P<unc>(?<![A-Za-z0-9:])(?:\\\\|//))"
        r"|(?P<win>(?<![A-Za-z0-9_])[A-Za-z]:[\\/])"
        r"|(?P<winroot>\\(?:Users|home|private|tmp|var|etc|opt|root|Library|System)\\)"
        r"|(?P<tildeuser>(?<![A-Za-z0-9._:-])~[A-Za-z0-9._-]+[\\/])"
        r"|(?P<tildehome>(?<![A-Za-z0-9._:-])~[\\/])"
        r"|(?P<posixroot>(?<![A-Za-z0-9._:/-])/(?:Users|home|private|tmp|var|etc|opt|mnt|Volumes|srv|root|proc|sys|usr|lib|bin)/)"
        r"|(?P<posixmulti>(?<![A-Za-z0-9._:/-])/(?=[^\s\\/`\"'<>|,;\[\]]+/))"
        r")"
    )
    win_arch_tag_re = re.compile(r"\A\((?:x86|x64|arm64|32-bit|64-bit)\)\Z", re.IGNORECASE)
    nested_root_word_re = re.compile(r"(?i)\A(?:https?:|ftp:|file:|[A-Za-z]:[\\/]|~|[\\/])")
    ext_re = re.compile(r"\.[A-Za-z0-9]{1,8}\Z")
    known_ext_re = re.compile(
        r"\.(?:py|js|ts|tsx|jsx|md|sh|db|sqlite|gz|log|txt|yml|yaml|toml|csv|xml|"
        r"html|css|pdf|xlsx|docx|pem|key|env|cfg|ini|conf|zip|tar|bin|exe|json|jsonl)\Z"
    )
    date_re = re.compile(r"\d{4}/\d{2}/\d{2}(?:\Z|[\s`\"'<>|,;\])])")
    url_start_re = re.compile(r"(?i)(?:https?|ftp|file):")
    prose_stop_words = frozenset({
        "and", "or", "vs", "with", "for", "from", "into", "onto", "over", "under",
        "at", "by", "in", "of", "on", "to", "as", "is", "are", "was", "were",
        "see", "use", "via", "not", "but", "then", "than", "the", "this", "that",
    })
    vendor_prefixes = frozenset({
        "openai/", "anthropic/", "google/", "meta-llama/", "deepseek/",
        "mistral/", "qwen/", "zhipu/", "xai/", "cohere/", "openrouter/",
        "bedrock/", "vertex/", "azure/", "groq/", "together/", "perplexity/",
        "moonshot/", "minimax/", "vendor/",
    })
    hard_delims = frozenset("`\"'<>|,;[]\n\r")
    safe_placeholders = tuple(sorted(_SAFE_DISPLAY_PATHS, key=len, reverse=True))
    _MD_SANITIZER_CACHE = (
        unicodedata,
        ansi_7bit,
        ansi_c1,
        ws_re,
        path_root_re,
        win_arch_tag_re,
        nested_root_word_re,
        hard_delims,
        safe_placeholders,
        ext_re,
        known_ext_re,
        date_re,
        url_start_re,
        prose_stop_words,
        vendor_prefixes,
    )
    return _MD_SANITIZER_CACHE


def _after_slash_looks_like_path_cont(text, after_sep, hard_delims, ext_re):
    """Return True if the segment after '/' looks like a filesystem continuation."""
    n = len(text)
    scan = after_sep
    for _ in range(3):
        w_start = scan
        while scan < n and text[scan] not in "/\\" and text[scan] not in hard_delims and not text[scan].isspace():
            scan += 1
        if scan == w_start:
            return False
        word = text[w_start:scan]
        if scan < n and text[scan] in "/\\":
            return True
        if ext_re.search(word) or "_" in word:
            return True
        if scan >= n or text[scan] != " ":
            return False
        while scan < n and text[scan] == " ":
            scan += 1
    return False


def _consume_path_tail(text, anchor_start, start, sep_chars, san):
    """Consume a matched path body in strict linear time, keeping prose/URLs/dates/models."""
    (
        _unicodedata,
        _ansi_7bit,
        _ansi_c1,
        _ws_re,
        _path_root_re,
        win_arch_tag_re,
        nested_root_word_re,
        hard_delims,
        _safe_placeholders,
        ext_re,
        known_ext_re,
        date_re,
        url_start_re,
        prose_stop_words,
        vendor_prefixes,
    ) = san
    n = len(text)
    pos = start
    end = pos
    sep_hint = "\\" if sep_chars == "\\" else ("/" if sep_chars == "/" else "")

    while pos < n:
        ch = text[pos]
        if ch in hard_delims or ch.isspace():
            break
        if ch in sep_chars:
            pos += 1
            end = pos
            if not sep_hint:
                sep_hint = ch
            continue

        words = []
        scan = pos
        found_sep = False
        sep_char = ""

        for _ in range(5):
            w_start = scan
            while scan < n and text[scan] not in "/\\" and text[scan] not in hard_delims and not text[scan].isspace():
                scan += 1
            if scan == w_start:
                break
            words.append((w_start, scan))

            if scan < n and text[scan] in sep_chars:
                found_sep = True
                sep_char = text[scan]
                break
            if scan < n and text[scan] in "/\\":
                break
            if scan >= n or text[scan] in hard_delims:
                break

            sp = scan
            while sp < n and text[sp] == " ":
                sp += 1
            if sp >= n or text[sp] in hard_delims or text[sp] in "/\\" or text[sp].isspace():
                break
            scan = sp

        if not words:
            break

        if found_sep:
            cut_idx = -1
            if len(words) > 1:
                for idx in range(len(words) - 1):
                    w_txt = text[words[idx][0]:words[idx][1]]
                    nxt_start = words[idx + 1][0]
                    nxt_txt = text[nxt_start:words[idx + 1][1]]
                    nxt_low = nxt_txt.lower()
                    if (
                        nested_root_word_re.match(nxt_txt)
                        or date_re.match(text, nxt_start)
                        or (idx + 1 == len(words) - 1 and (nxt_low + "/") in vendor_prefixes)
                    ):
                        cut_idx = idx
                        break
                    if not ext_re.search(w_txt):
                        continue
                    if (
                        nxt_low in prose_stop_words
                        or url_start_re.match(nxt_txt)
                        or (sep_hint == "\\" and sep_char == "/")
                        or (
                            idx + 1 == len(words) - 1
                            and sep_char == "/"
                            and known_ext_re.search(w_txt)
                            and not _after_slash_looks_like_path_cont(text, scan + 1, hard_delims, ext_re)
                        )
                    ):
                        cut_idx = idx
                        break

            if cut_idx >= 0:
                end = words[cut_idx][1]
                break

            last_start = words[-1][0]
            last_txt = text[last_start:words[-1][1]]
            if len(words) > 1 and (url_start_re.match(last_txt) or date_re.match(text, last_start)):
                end = words[0][1]
                break

            pos = scan + 1
            end = pos
            if not sep_hint:
                sep_hint = sep_char
            continue

        # No separator within 5 words: final tail segment.
        w0_txt = text[words[0][0]:words[0][1]]
        end = words[0][1]
        if not ext_re.search(w0_txt) and len(words) >= 2:
            for k in range(1, len(words)):
                wk_start = words[k][0]
                wk_txt = text[wk_start:words[k][1]]
                if nested_root_word_re.match(wk_txt) or date_re.match(text, wk_start):
                    break
                if win_arch_tag_re.match(wk_txt):
                    end = words[k][1]
                elif ext_re.search(wk_txt) and not wk_txt.startswith("."):
                    end = words[k][1]
        break

    while end > anchor_start and text[end - 1] == ")":
        segment = text[anchor_start:end]
        if segment.count(")") > segment.count("("):
            end -= 1
        else:
            break
    return end


def _redact_embedded_paths_linear(text, san):
    """Redact real host paths in O(n) while keeping canonical allowlisted placeholders."""
    path_root_re = san[4]
    hard_delims = san[7]
    safe_placeholders = san[8]
    n = len(text)
    out = []
    cursor = 0
    while cursor < n:
        match = path_root_re.search(text, cursor)
        if not match:
            out.append(text[cursor:])
            break
        start = match.start()
        end = match.end()
        group = match.lastgroup
        if group in ("tildehome", "envplaceholder"):
            # Keep exact allowlisted safe placeholders verbatim (bounded on the right).
            kept = None
            for placeholder in safe_placeholders:
                if text.startswith(placeholder, start):
                    after = start + len(placeholder)
                    if after >= n or text[after].isspace() or text[after] in hard_delims or text[after] == ")":
                        kept = placeholder
                        break
            if kept is not None:
                out.append(text[cursor:start])
                out.append(kept)
                cursor = start + len(kept)
                continue
            if group == "envplaceholder":
                if end < n and text[end] in "/\\":
                    tail_end = _consume_path_tail(text, start, end + 1, "\\/", san)
                    out.append(text[cursor:start])
                    out.append("[path]")
                    cursor = max(tail_end, end + 1)
                    continue
                out.append(text[cursor:end])
                cursor = end
                continue
        if group == "unc":
            # Reject bare "//" or "\\" without a host segment.
            if end >= n or text[end].isspace() or text[end] in hard_delims:
                out.append(text[cursor:end])
                cursor = end
                continue
            # Also skip "//" that isn't followed by a host + separator.
            if text[start:end] == "//":
                sep_pos = text.find("/", end)
                space_pos = text.find(" ", end)
                if sep_pos == -1 or (space_pos != -1 and space_pos < sep_pos):
                    out.append(text[cursor:end])
                    cursor = end
                    continue
        if group in ("win", "winroot") or (group == "unc" and "\\" in text[start:end]):
            sep_chars = "\\" if group == "winroot" else "\\/"
        elif group == "posixroot" or group == "posixmulti":
            sep_chars = "/"
        else:
            sep_chars = "\\/"
        tail_end = _consume_path_tail(text, start, end, sep_chars, san)
        if group == "posixmulti" and "/" not in text[end:tail_end]:
            out.append(text[cursor:end])
            cursor = end
            continue
        out.append(text[cursor:start])
        out.append("[path]")
        cursor = max(tail_end, end)
    return "".join(out)


def _md_sanitize_text(value, *, lang="en", redact_paths=True):
    san = _get_md_sanitizer()
    unicodedata, ansi_7bit, ansi_c1, ws_re = san[:4]
    try:
        raw = value if isinstance(value, str) else str(value)
    except Exception:
        return ""
    cleaned = ansi_7bit.sub("", raw)
    cleaned = ansi_c1.sub("", cleaned)
    chars = []
    for ch in cleaned:
        cat = unicodedata.category(ch)
        if cat in ("Cc", "Zl", "Zp"):
            chars.append(" ")
        elif cat == "Cf":
            continue
        elif cat == "Cs":
            chars.append("?" if lang == "en" else "\ufffd")
        else:
            chars.append(ch)
    cleaned = ws_re.sub(" ", "".join(chars)).strip()
    if redact_paths and cleaned:
        cleaned = _redact_embedded_paths_linear(cleaned, san)
    if lang == "en" and cleaned:
        folded = []
        for ch in cleaned:
            code = ord(ch)
            if code > 0x7E:
                folded.append(" " if ch.isspace() else "{U+%04X}" % code)
            else:
                folded.append(ch)
        cleaned = ws_re.sub(" ", "".join(folded)).strip()
    return cleaned


def _md_cell(value, *, lang="en", fallback="-", redact_paths=True):
    if value is None:
        return fallback
    cleaned = _md_sanitize_text(value, lang=lang, redact_paths=redact_paths)
    if not cleaned:
        return fallback
    cleaned = cleaned.replace("`", "'")
    return cleaned.replace("\\", "\\\\").replace("|", "\\|")


def _md_code_cell(value, *, lang="en", fallback="-"):
    if value is None:
        return fallback
    cleaned = _md_cell(value, lang=lang, fallback="", redact_paths=True)
    if not cleaned:
        return fallback
    return "`" + cleaned + "`"


def _md_safe_int(value):
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    if value < 0 or value > 1_000_000_000:
        return None
    return value


def _md_safe_bool_label(value, *, is_zh, fallback):
    if not isinstance(value, bool):
        return fallback
    if is_zh:
        return "是" if value else "否"
    return "yes" if value else "no"


def render_source_paths_markdown(report, *, lang="en"):
    """Render a bilingual GitHub-issue-ready diagnostic card for source paths.

    Read-only and does not mutate ``report``. Applies full ANSI/C1/bidi/Cf/
    newline/path redaction and GFM escaping. EN output is strictly ASCII
    (cp1252-safe).
    """
    is_zh = isinstance(lang, str) and lang.strip().lower().startswith("zh")
    eff_lang = "zh" if is_zh else "en"
    missing = "—" if is_zh else "-"

    data = report if isinstance(report, dict) else {}
    schema_cell = _md_code_cell(data.get("schema"), lang=eff_lang, fallback=missing)
    raw_sources = data.get("sources")
    rows = raw_sources if isinstance(raw_sources, list) else []

    total_val = _md_safe_int(data.get("total_sources"))
    detected_val = _md_safe_int(data.get("detected_sources"))
    env_val = _md_safe_int(data.get("env_override_sources"))
    total_str = str(total_val) if total_val is not None else missing
    detected_str = str(detected_val) if detected_val is not None else missing
    env_str = str(env_val) if env_val is not None else missing

    if is_zh:
        lines = [
            "## 数据源路径诊断",
            "",
            f"- Schema: {schema_cell}",
            f"- 汇总: 共 {total_str} 个数据源，已检测到 {detected_str} 个，环境变量覆盖 {env_str} 个",
            "",
            "| 数据源 | 类型 | 配置方式 | 环境变量 | 路径占位符 | 存在 | 符号链接 | 命中 |",
            "| --- | --- | --- | --- | --- | --- | --- | --- |",
        ]
    else:
        lines = [
            "## Source Path Diagnostics",
            "",
            f"- Schema: {schema_cell}",
            f"- Summary: {total_str} sources, {detected_str} detected, {env_str} env override",
            "",
            "| Source | Kind | Configured | Env Vars | Display Path | Exists | Symlink | Matches |",
            "| --- | --- | --- | --- | --- | --- | --- | --- |",
        ]

    emitted = 0
    for entry in rows:
        if not isinstance(entry, dict):
            continue
        emitted += 1
        source_cell = _md_code_cell(entry.get("source"), lang=eff_lang, fallback=missing)

        raw_kind = entry.get("kind")
        if isinstance(raw_kind, str) and raw_kind in ("dir", "file"):
            if is_zh:
                kind_cell = "目录" if raw_kind == "dir" else "文件"
            else:
                kind_cell = raw_kind
        else:
            kind_cell = _md_cell(raw_kind, lang=eff_lang, fallback=missing)

        raw_via = entry.get("configured_via")
        if isinstance(raw_via, str) and raw_via in ("env", "default"):
            if is_zh:
                via_cell = "环境变量" if raw_via == "env" else "默认"
            else:
                via_cell = raw_via
        else:
            via_cell = _md_cell(raw_via, lang=eff_lang, fallback=missing)

        raw_env_vars = entry.get("env_vars")
        if isinstance(raw_env_vars, (list, tuple)):
            parts = []
            for item in raw_env_vars:
                if item is None:
                    continue
                part = _md_code_cell(item, lang=eff_lang, fallback="")
                if part:
                    parts.append(part)
            env_vars_cell = ", ".join(parts) if parts else missing
        elif raw_env_vars is None:
            env_vars_cell = missing
        else:
            env_vars_cell = _md_code_cell(raw_env_vars, lang=eff_lang, fallback=missing)

        display_cell = _md_code_cell(entry.get("display_path"), lang=eff_lang, fallback=missing)
        exists_cell = _md_safe_bool_label(entry.get("exists"), is_zh=is_zh, fallback=missing)
        symlink_cell = _md_safe_bool_label(entry.get("is_symlink"), is_zh=is_zh, fallback=missing)

        existing_cnt = _md_safe_int(entry.get("existing_count"))
        candidate_cnt = _md_safe_int(entry.get("candidate_count"))
        if existing_cnt is not None and candidate_cnt is not None:
            matches_cell = f"{existing_cnt}/{candidate_cnt}"
        else:
            matches_cell = missing

        lines.append(
            f"| {source_cell} | {kind_cell} | {via_cell} | {env_vars_cell} "
            f"| {display_cell} | {exists_cell} | {symlink_cell} | {matches_cell} |"
        )

    if emitted == 0:
        lines.append(
            f"| {missing} | {missing} | {missing} | {missing} "
            f"| {missing} | {missing} | {missing} | {missing} |"
        )

    return "\n".join(lines) + "\n"


def set_output_dir(path):
    global OUT_DIR, SESSION_SUMMARY_FILE
    OUT_DIR = os.path.abspath(os.path.expanduser(path))
    SESSION_SUMMARY_FILE = os.path.join(OUT_DIR, "session_summaries.json")


def set_timezone(name):
    global TZ
    zone_info, zone_info_not_found = _zoneinfo_classes()
    try:
        TZ = zone_info(name)
    except zone_info_not_found as exc:
        raise ValueError(f"Unknown timezone: {name}") from exc


def timezone_name():
    tz = _current_tz()
    return getattr(tz, "key", str(tz))


def pretty_model(name):
    if not name:
        return "(unknown)"
    return name
