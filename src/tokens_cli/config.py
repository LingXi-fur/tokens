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
    if override:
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
