"""Single registry for every local usage source.

Adding a source means adding one entry here plus synthetic reader tests. Reader
implementations stay in ``readers.py``; this module only records discovery
metadata and lazy references, so importing it never opens a log file.
"""
from dataclasses import dataclass
import ntpath
import os
import posixpath
import sys

from . import config


@dataclass(frozen=True)
class Source:
    name: str
    label: str
    root: object
    root_kind: str
    files_name: str
    parse_name: str
    billing_keys_name: str
    billing_name: str
    docs_path: str
    quota_supported: bool = True
    size_exempt: bool = True
    strict_discovery: bool = True
    sqlite_wal: bool = False
    short_label: str = ""
    color: str = ""

    @property
    def files(self):
        from . import readers
        return getattr(readers, self.files_name)

    @property
    def parse(self):
        from . import readers
        return getattr(readers, self.parse_name)

    @property
    def billing(self):
        from . import readers
        return (getattr(readers, self.billing_keys_name),
                getattr(readers, self.billing_name))


SOURCES = (
    Source(
        name="claude", label="Claude Code",
        root=lambda: config.CLAUDE_PROJECTS, root_kind="dir",
        files_name="claude_files", parse_name="claude_parse",
        billing_keys_name="_CLAUDE_BILLING_KEYS", billing_name="_claude_billing",
        docs_path="~/.claude",
    ),
    Source(
        name="gemini", label="Gemini CLI",
        root=lambda: config.GEMINI_TMP, root_kind="dir",
        files_name="gemini_files", parse_name="gemini_parse",
        billing_keys_name="_GEMINI_BILLING_KEYS", billing_name="_gemini_billing",
        docs_path="~/.gemini", size_exempt=False,
        strict_discovery=False,
    ),
    Source(
        name="codex", label="Codex",
        root=lambda: config.CODEX_SESSIONS, root_kind="dir",
        files_name="codex_files", parse_name="codex_parse",
        billing_keys_name="_CODEX_BILLING_KEYS", billing_name="_codex_billing",
        docs_path="~/.codex",
    ),
    Source(
        name="opencode", label="OpenCode",
        root=lambda: config.OPENCODE_DB, root_kind="file",
        files_name="opencode_files", parse_name="opencode_parse",
        billing_keys_name="_OPENCODE_BILLING_KEYS", billing_name="_opencode_billing",
        docs_path="~/.local/share/opencode", sqlite_wal=True,
    ),
    Source(
        name="antigravity", label="Antigravity",
        root=lambda: _antigravity_root(), root_kind="dir",
        files_name="antigravity_files", parse_name="antigravity_parse",
        billing_keys_name="_ANTIGRAVITY_BILLING_KEYS", billing_name="_antigravity_billing",
        docs_path="~/.gemini/antigravity",
        size_exempt=True, strict_discovery=False, sqlite_wal=True,
    ),
    Source(
        name="cline", label="Cline",
        root=lambda: _cline_root(), root_kind="dir",
        files_name="cline_files", parse_name="cline_parse",
        billing_keys_name="_CLINE_BILLING_KEYS", billing_name="_cline_billing",
        docs_path="~/.config/Code/User/globalStorage/saoudrizwan.claude-dev/tasks",
        quota_supported=False, size_exempt=False, strict_discovery=False,
    ),
    Source(
        name="pi", label="Pi",
        root=lambda: _pi_root(), root_kind="dir",
        files_name="pi_files", parse_name="pi_parse",
        billing_keys_name="_PI_BILLING_KEYS", billing_name="_pi_billing",
        docs_path="~/.pi/agent/sessions",
        quota_supported=False, size_exempt=False, strict_discovery=False,
        short_label="Pi", color="#30B0C7",
    ),
    Source(
        name="qwen", label="Qwen Code",
        root=lambda: _qwen_root(), root_kind="dir",
        files_name="qwen_files", parse_name="qwen_parse",
        billing_keys_name="_QWEN_BILLING_KEYS", billing_name="_qwen_billing",
        docs_path="~/.qwen/tmp",
        quota_supported=False, size_exempt=False, strict_discovery=False,
        short_label="Qwen", color="#AF52DE",
    ),
    Source(
        name="ccr", label="Claude Code Router",
        root=lambda: _ccr_root(), root_kind="file",
        files_name="ccr_files", parse_name="ccr_parse",
        billing_keys_name="_CCR_BILLING_KEYS", billing_name="_ccr_billing",
        docs_path="~/.claude-code-router/app-data/usage.sqlite",
        quota_supported=False, size_exempt=True, strict_discovery=True,
        sqlite_wal=True, short_label="CCR", color="#0EA5E9",
    ),
)


def _antigravity_root():
    from . import antigravity_usage
    return antigravity_usage._get_root()


def _antigravity_roots():
    from . import antigravity_usage
    return antigravity_usage._get_roots()


def _cline_root():
    from . import cline_usage
    return cline_usage._get_root()


def _cline_roots():
    from . import cline_usage
    return cline_usage._get_roots()


def _pi_root():
    from . import pi_usage
    return pi_usage._get_root()


def _pi_roots():
    from . import pi_usage
    return pi_usage._get_roots()


def _qwen_root():
    from . import qwen_usage
    return qwen_usage._get_root()


def _qwen_roots():
    from . import qwen_usage
    return qwen_usage._get_roots()


def _ccr_root():
    from . import ccr_usage
    return ccr_usage._get_root()


def _redact_home_prefix(raw_path, env_map, plat, is_win, norm, home_token):
    home_candidates = (
        [env_map.get("USERPROFILE"), env_map.get("HOME")]
        if is_win
        else [env_map.get("HOME"), env_map.get("USERPROFILE")]
    )
    for candidate in home_candidates:
        if not isinstance(candidate, str) or not candidate.strip():
            continue
        home_norm = norm(candidate.strip()).rstrip("\\/")
        if not home_norm:
            continue
        cmp_raw = raw_path.lower() if plat in ("win32", "darwin") else raw_path
        cmp_home = home_norm.lower() if plat in ("win32", "darwin") else home_norm
        if cmp_raw == cmp_home:
            return home_token
        if cmp_raw.startswith(cmp_home + ("\\" if is_win else "/")):
            return home_token + raw_path[len(home_norm):]
    return raw_path


BY_NAME = {source.name: source for source in SOURCES}
NAMES = tuple(source.name for source in SOURCES)


def display_path(source, env=None, platform=None):
    """Human-facing lookup path hint for one source.

    Uses platform home conventions (``~`` on POSIX, ``%USERPROFILE%`` on
    Windows) for defaults, and shows the effective lookup location whenever
    an official log-location override environment variable is set.
    """
    env_map = os.environ if env is None else env
    plat = sys.platform if platform is None else platform
    is_win = plat == "win32"
    pathmod = ntpath if is_win else posixpath
    norm = pathmod.normpath if is_win else (lambda p: p)
    home_token = "%USERPROFILE%" if is_win else "~"
    name = source.name if isinstance(source, Source) else str(source)

    if name == "claude":
        override = env_map.get("CLAUDE_CONFIG_DIR")
        if override:
            return norm(pathmod.join(override, "projects"))
        return pathmod.join(home_token, ".claude")
    if name == "gemini":
        override = env_map.get("GEMINI_CLI_HOME")
        if override:
            return norm(pathmod.join(override, ".gemini", "tmp"))
        return pathmod.join(home_token, ".gemini")
    if name == "codex":
        override = env_map.get("CODEX_HOME")
        if override:
            return (
                f"{norm(pathmod.join(override, 'sessions'))} / "
                f"{norm(pathmod.join(override, 'archived_sessions'))}"
            )
        return pathmod.join(home_token, ".codex")
    if name == "opencode":
        xdg = env_map.get("XDG_DATA_HOME")
        db = env_map.get("OPENCODE_DB")
        data_root = xdg if xdg else pathmod.join(home_token, ".local", "share")
        if db and db != ":memory:":
            if config._is_rooted_path(db, pathmod):
                return norm(db)
            return norm(pathmod.join(data_root, "opencode", db))
        if xdg:
            return norm(pathmod.join(xdg, "opencode", "opencode.db"))
        return pathmod.join(home_token, ".local", "share", "opencode")
    if name == "antigravity":
        override = env_map.get("TOKENS_ANTIGRAVITY_DIR")
        if override:
            return norm(override)
        return (
            f"{pathmod.join(home_token, '.gemini', 'antigravity')} / "
            f"{pathmod.join(home_token, '.gemini', 'antigravity-cli')}"
        )
    if name == "cline":
        override = env_map.get("TOKENS_CLINE_DIR")
        if override:
            sep = ";" if is_win else ":"
            entries = [norm(part.strip()) for part in override.split(sep) if part.strip()]
            if entries:
                return " / ".join(entries)
        if is_win:
            base = pathmod.join(home_token, "AppData", "Roaming", "Code", "User", "globalStorage")
        elif plat == "darwin":
            base = pathmod.join(
                home_token, "Library", "Application Support", "Code", "User", "globalStorage"
            )
        else:
            base = pathmod.join(home_token, ".config", "Code", "User", "globalStorage")
        ext_paths = " / ".join(
            norm(pathmod.join(base, ext_id, "tasks"))
            for ext_id in config.CLINE_EXTENSION_IDS
        )
        extra_editors = ", ".join(config.CLINE_EDITOR_DIRS[1:])
        return f"{ext_paths} (+ {extra_editors})"
    if name == "pi":
        override = env_map.get("PI_CODING_AGENT_DIR")
        if isinstance(override, str) and override.strip():
            raw_override = norm(override.strip())
            home_candidates = (
                [env_map.get("USERPROFILE"), env_map.get("HOME")]
                if is_win
                else [env_map.get("HOME"), env_map.get("USERPROFILE")]
            )
            for candidate in home_candidates:
                if not isinstance(candidate, str) or not candidate.strip():
                    continue
                home_norm = norm(candidate.strip()).rstrip("\\/")
                if not home_norm:
                    continue
                cmp_raw = raw_override.lower() if plat in ("win32", "darwin") else raw_override
                cmp_home = home_norm.lower() if plat in ("win32", "darwin") else home_norm
                if cmp_raw == cmp_home:
                    raw_override = home_token
                    break
                if cmp_raw.startswith(cmp_home + ("\\" if is_win else "/")):
                    raw_override = home_token + raw_override[len(home_norm):]
                    break
            return norm(pathmod.join(raw_override, "sessions"))
        return pathmod.join(home_token, ".pi", "agent", "sessions")
    if name == "qwen":
        override = env_map.get("TOKENS_QWEN_DIR")
        if isinstance(override, str) and override.strip():
            raw_override = _redact_home_prefix(
                norm(override.strip()), env_map, plat, is_win, norm, home_token
            )
            return norm(raw_override)
        qwen_home = env_map.get("QWEN_HOME")
        if isinstance(qwen_home, str) and qwen_home.strip():
            raw_home = _redact_home_prefix(
                norm(qwen_home.strip()), env_map, plat, is_win, norm, home_token
            )
            return norm(pathmod.join(raw_home, "tmp"))
        return pathmod.join(home_token, ".qwen", "tmp")
    if name == "ccr":
        override = env_map.get("TOKENS_CCR_DB")
        if isinstance(override, str) and override.strip():
            return "$TOKENS_CCR_DB"
        return pathmod.join(home_token, ".claude-code-router", "app-data", "usage.sqlite")
    return source.docs_path if isinstance(source, Source) else name


def source_roots(source):
    """Every filesystem root that can make ``source`` discoverable.

    Codex stores live and archived rollouts in sibling directories; Antigravity
    stores App/IDE and CLI (``agy``) conversations in sibling directories
    unless ``TOKENS_ANTIGRAVITY_DIR`` pins one root; Cline scans Cline, Roo
    Code, and Kilo Code globalStorage ``tasks`` directories across VS Code,
    VS Code Insiders, Cursor, Windsurf, and VSCodium unless
    ``TOKENS_CLINE_DIR`` overrides them; Pi scans ``~/.pi/agent/sessions`` (or
    ``$PI_CODING_AGENT_DIR/sessions`` and ``$PI_CODING_AGENT_DIR`` when set);
    Qwen Code scans ``~/.qwen/tmp`` and ``~/.qwen/usage`` (or
    ``$QWEN_HOME/tmp`` & ``$QWEN_HOME/usage``, or ``$TOKENS_QWEN_DIR`` &
    ``$TOKENS_QWEN_DIR/usage``). Any readable root detects the source.
    """
    if source.name == "codex":
        return (config.CODEX_SESSIONS, config.CODEX_ARCHIVED_SESSIONS)
    if source.name == "antigravity":
        return _antigravity_roots()
    if source.name == "cline":
        return _cline_roots()
    if source.name == "pi":
        return _pi_roots()
    if source.name == "qwen":
        return _qwen_roots()
    return (source.root(),)


def source_presence(source):
    """Return ``(any_exists, any_readable, roots)`` for one source."""
    roots = source_roots(source)
    exists = readable = False
    for root in roots:
        if source.root_kind == "file":
            present = os.path.isfile(root)
        else:
            present = os.path.isdir(root)
        if not present:
            continue
        exists = True
        if os.access(root, os.R_OK):
            readable = True
    return exists, readable, roots


def detect():
    """Return existing/readable sources and explicit skip reasons.

    Only path predicates and permission checks are used; no file is opened.
    """
    detected, skipped = [], []
    for source in SOURCES:
        exists, readable, _roots = source_presence(source)
        if not exists:
            skipped.append({
                "name": source.name,
                "label": source.label,
                "reason": "not_found",
                "docs_path": display_path(source),
            })
        elif not readable:
            skipped.append({
                "name": source.name,
                "label": source.label,
                "reason": "unreadable",
                "docs_path": display_path(source),
            })
        else:
            detected.append(source)
    return detected, skipped


def resolve(selected=None):
    """Resolve ``auto`` and explicit names into a deduplicated ordered list."""
    requested = list(selected) if selected else ["auto"]
    auto = "auto" in requested
    explicit = [name for name in requested if name != "auto"]
    detected, skipped = detect() if auto else ([], [])
    enabled = [source.name for source in SOURCES
               if source.name in explicit or (auto and source in detected)]
    for name in explicit:
        if name not in enabled:
            enabled.append(name)
    return enabled, detected, skipped, auto


def format_detection(detected, skipped, lang="en"):
    if lang == "zh":
        labels = "、".join(source.label for source in detected) or "无"
        text = f"自动发现来源：{labels}"
        if skipped:
            reasons = "、".join(
                f"{row['label']}，" +
                ("未找到 " if row["reason"] == "not_found" else "无法读取 ") +
                row["docs_path"]
                for row in skipped
            )
            text += f"（跳过：{reasons}）"
        return text
    labels = ", ".join(source.label for source in detected) or "none"
    text = f"Auto-detected sources: {labels}"
    if skipped:
        reasons = ", ".join(
            f"{row['label']}, " + row["docs_path"] +
            (" not found" if row["reason"] == "not_found" else " unreadable")
            for row in skipped
        )
        text += f" (skipped: {reasons})"
    return text
