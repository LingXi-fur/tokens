"""Safe, reversible setup helpers (e.g. wiring Claude Code's statusLine).

Keeps top-level imports strictly stdlib + ``lang`` so ``tokens setup`` stays
fast and never reads or scans local AI CLI logs.  The target settings path is
delegated to ``doctor.claude_settings_path()`` so setup and doctor always agree
on ``~/.claude/settings.json`` (including ``CLAUDE_CONFIG_DIR`` overrides).
"""
from datetime import datetime, timezone
import json
import os
import sys
import tempfile

from . import lang as lang_module

DEFAULT_COMMAND = "tokens line --stdin-session"
TARGET_CLAUDE_STATUSLINE = "claude-statusline"
_VALUE_FLAGS_BEFORE_SETUP = frozenset({
    "--since", "--until", "--days", "--weeks", "--months", "--source",
    "--output", "--timezone", "--lang", "--interval", "--port", "--format",
    "--limit", "--kind", "--command",
})

_SETUP_TEXT = {
    "en": {
        "installed": "Configured Claude Code statusLine in {path}",
        "installed_backup": "Backed up existing settings to {backup}",
        "installed_next": "Run `tokens doctor` to verify; open a Claude Code session to start caching official quota data.",
        "already_configured": "Claude Code statusLine is already configured in {path} ({command}).",
        "would_install": "[dry-run] Would configure Claude Code statusLine in {path}",
        "would_replace": "[dry-run] Would back up and replace Claude Code statusLine in {path}",
        "would_uninstall": "[dry-run] Would remove tokens-managed statusLine from {path}",
        "uninstalled": "Removed tokens-managed statusLine from {path}",
        "uninstalled_backup": "Backed up existing settings to {backup}",
        "uninstall_missing": "Nothing to uninstall: settings file does not exist ({path}).",
        "uninstall_not_configured": "Nothing to uninstall: no statusLine is configured in {path}.",
        "uninstall_external": "Skipped uninstall: statusLine in {path} is managed by another tool ({command}).",
        "refuse_custom": (
            "Refusing to overwrite existing custom statusLine in {path} ({command}). "
            "Pass --force to back up the file and replace it."
        ),
        "invalid_json": "Refusing to modify {path}: file contains invalid JSON. Fix it manually and retry.",
        "invalid_settings": "Refusing to modify {path}: top-level JSON value must be an object.",
        "unreadable": "Refusing to modify {path}: could not read file ({error}).",
        "write_failed": "Failed to update {path}: {error}.",
        "empty_command": "--command must not be empty",
        "control_command": "--command must not contain control characters",
    },
    "zh": {
        "installed": "已在 {path} 配置 Claude Code statusLine",
        "installed_backup": "已将原配置备份到 {backup}",
        "installed_next": "可运行 `tokens doctor` 验证状态；打开一次 Claude Code 会话后即可开始缓存官方额度信号。",
        "already_configured": "{path} 已配置 Claude Code statusLine（{command}），无需修改。",
        "would_install": "[演练] 将在 {path} 配置 Claude Code statusLine",
        "would_replace": "[演练] 将备份并替换 {path} 中的 Claude Code statusLine",
        "would_uninstall": "[演练] 将从 {path} 移除由 tokens 管理的 statusLine",
        "uninstalled": "已从 {path} 移除由 tokens 管理的 statusLine",
        "uninstalled_backup": "已将原配置备份到 {backup}",
        "uninstall_missing": "无需卸载：配置文件不存在（{path}）。",
        "uninstall_not_configured": "无需卸载：{path} 中未配置 statusLine。",
        "uninstall_external": "已跳过卸载：{path} 中的 statusLine 由其他工具管理（{command}）。",
        "refuse_custom": (
            "已拒绝覆盖 {path} 中现有的自定义 statusLine（{command}）。"
            "如确认替换（会先自动备份原文件），请加 --force。"
        ),
        "invalid_json": "已拒绝修改 {path}：文件不是有效的 JSON。请手动修复后重试。",
        "invalid_settings": "已拒绝修改 {path}：顶层 JSON 必须是对象（object）。",
        "unreadable": "已拒绝修改 {path}：无法读取文件（{error}）。",
        "write_failed": "更新 {path} 失败：{error}。",
        "empty_command": "--command 不能为空",
        "control_command": "--command 不能包含控制字符",
    },
}

_SETUP_HELP = {
    "en": {
        "description": "Configure local integrations safely and reversibly.",
        "target_help": "integration to configure",
        "claude_help": "configure Claude Code statusLine to run `tokens line --stdin-session`",
        "claude_desc": (
            "Safely add or remove the tokens-managed `statusLine` entry in "
            "~/.claude/settings.json (honoring CLAUDE_CONFIG_DIR). "
            "Existing keys are preserved and a timestamped backup is created "
            "before modifying an existing file."
        ),
        "help": "show this help message and exit",
        "lang": "output language (en or zh)",
        "dry_run": "show planned action and JSON diff without modifying any file",
        "uninstall": "remove only a tokens-managed statusLine entry (with backup)",
        "force": "back up and replace an existing custom statusLine entry",
        "command": "command for statusLine (default: tokens line --stdin-session)",
        "json": "print machine-readable JSON",
        "ex_setup": (
            "Examples:\n"
            "  tokens setup claude-statusline --dry-run\n"
            "  tokens setup claude-statusline"
        ),
        "ex_claude": (
            "Examples:\n"
            "  tokens setup claude-statusline --dry-run\n"
            "  tokens setup claude-statusline\n"
            "  tokens setup claude-statusline --uninstall"
        ),
    },
    "zh": {
        "description": "安全、可逆地配置本地集成。",
        "target_help": "要配置的集成目标",
        "claude_help": "配置 Claude Code statusLine 以运行 `tokens line --stdin-session`",
        "claude_desc": (
            "安全地向 ~/.claude/settings.json 添加或移除由 tokens 管理的 `statusLine` 配置"
            "（遵循 CLAUDE_CONFIG_DIR）。修改现有文件前会先创建带时间戳的备份，"
            "并完整保留其他所有字段。"
        ),
        "help": "显示此帮助信息并退出",
        "lang": "输出语言（en 或 zh）",
        "dry_run": "演练模式：显示计划动作与 JSON 差异，不修改任何文件",
        "uninstall": "仅移除由 tokens 管理的 statusLine 配置（会先备份）",
        "force": "备份并替换现有的自定义 statusLine 配置",
        "command": "statusLine 执行命令（默认：tokens line --stdin-session）",
        "json": "输出机器可读 JSON",
        "ex_setup": (
            "示例：\n"
            "  tokens setup claude-statusline --dry-run\n"
            "  tokens setup claude-statusline"
        ),
        "ex_claude": (
            "示例：\n"
            "  tokens setup claude-statusline --dry-run\n"
            "  tokens setup claude-statusline\n"
            "  tokens setup claude-statusline --uninstall"
        ),
    },
}


def _text(lang, key, **kwargs):
    template = _SETUP_TEXT["zh" if lang == "zh" else "en"][key]
    return template.format(**kwargs) if kwargs else template


def _help(lang, key):
    return _SETUP_HELP["zh" if lang == "zh" else "en"][key]


def settings_path():
    """Return the Claude Code settings.json path via doctor.claude_settings_path()."""
    from . import doctor
    return doctor.claude_settings_path()


def timestamp_stamp(now=None):
    """Return a UTC timestamp suitable for backup filenames."""
    dt = datetime.now(timezone.utc) if now is None else now.astimezone(timezone.utc)
    return dt.strftime("%Y%m%dT%H%M%SZ")


def validate_command(command):
    """Validate --command value."""
    if not isinstance(command, str) or not command.strip():
        raise ValueError("empty_command")
    if any(ch in command for ch in ("\x00", "\n", "\r")):
        raise ValueError("control_command")
    return command.strip()


def extract_statusline_command(value):
    """Extract command string from a statusLine entry, or None."""
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        command = value.get("command")
        return command if isinstance(command, str) else None
    return None


def is_tokens_managed_command(command):
    """Match doctor.claude_quota_signal()'s detection rule exactly."""
    return (
        isinstance(command, str)
        and "tokens line" in command
        and "--stdin-session" in command
    )


def is_tokens_managed_statusline(value):
    return is_tokens_managed_command(extract_statusline_command(value))


def _backup_path_for(target_path, stamp=None):
    ts = timestamp_stamp() if stamp is None else stamp
    base = f"{target_path}.bak.{ts}"
    if not os.path.exists(base):
        return base
    index = 1
    while True:
        candidate = f"{base}-{index}"
        if not os.path.exists(candidate):
            return candidate
        index += 1


def _write_private_backup(source_path, stamp=None):
    """Copy *source_path* to a timestamped sibling backup with 0600 mode."""
    with open(source_path, "rb") as src:
        raw = src.read()
    backup_path = _backup_path_for(source_path, stamp=stamp)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    fd = os.open(backup_path, flags, 0o600)
    try:
        with os.fdopen(fd, "wb") as dst:
            dst.write(raw)
            dst.flush()
            try:
                os.fsync(dst.fileno())
            except OSError:
                pass
        if os.name == "posix":
            os.chmod(backup_path, 0o600)
    except BaseException:
        try:
            os.unlink(backup_path)
        except OSError:
            pass
        raise
    return backup_path


def _atomic_write_json(target_path, data):
    """Atomically write formatted JSON (2-space indent + trailing newline)."""
    directory = os.path.dirname(os.path.abspath(target_path))
    os.makedirs(directory, exist_ok=True)
    content = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    fd, tmp_path = tempfile.mkstemp(prefix=".settings-", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
            handle.flush()
            try:
                os.fsync(handle.fileno())
            except OSError:
                pass
        if os.name == "posix":
            os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, target_path)
    except BaseException:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def _format_statusline_diff(before_present, before_value, after_present, after_value):
    """Build a concise JSON diff showing only the statusLine key change."""
    lines = []
    if before_present:
        rendered = json.dumps({"statusLine": before_value}, ensure_ascii=False, indent=2)
        for line in rendered.splitlines()[1:-1]:
            lines.append(f"- {line}")
    if after_present:
        rendered = json.dumps({"statusLine": after_value}, ensure_ascii=False, indent=2)
        for line in rendered.splitlines()[1:-1]:
            lines.append(f"+ {line}")
    return "\n".join(lines)


def _read_settings(path):
    """Return ``(exists, data, error_state, error_detail)`` without modifying disk."""
    if not os.path.lexists(path):
        return False, {}, None, None
    try:
        with open(path, "r", encoding="utf-8") as handle:
            raw = handle.read()
    except OSError as exc:
        return True, None, "unreadable", str(exc)
    try:
        parsed = json.loads(raw)
    except (ValueError, RecursionError):
        return True, None, "invalid_json", None
    if not isinstance(parsed, dict):
        return True, None, "invalid_settings", None
    return True, parsed, None, None


def _result(
    *,
    action,
    state,
    path,
    command,
    settings_exists,
    changed=False,
    would_change=False,
    dry_run=False,
    forced=False,
    backup_path=None,
    previous_command=None,
    diff=None,
    message="",
    exit_code=0,
):
    return (
        exit_code,
        {
            "action": action,
            "target": TARGET_CLAUDE_STATUSLINE,
            "state": state,
            "path": path,
            "settings_exists": bool(settings_exists),
            "backup_path": backup_path,
            "command": command,
            "changed": bool(changed),
            "would_change": bool(would_change),
            "dry_run": bool(dry_run),
            "forced": bool(forced),
            "previous_command": previous_command,
            "diff": diff,
            "message": message,
        },
    )


def plan_claude_statusline(
    *,
    path=None,
    command=DEFAULT_COMMAND,
    uninstall=False,
    force=False,
    dry_run=False,
    lang="en",
    stamp=None,
):
    """Execute (or dry-run) Claude Code statusLine setup/uninstall.

    Returns ``(exit_code, payload_dict)``.
    """
    target_path = settings_path() if path is None else os.fspath(path)
    action = "uninstall" if uninstall else "install"
    desired_cmd = DEFAULT_COMMAND if command is None else command
    exists, data, err_state, err_detail = _read_settings(target_path)

    if err_state is not None:
        if err_state == "unreadable":
            msg = _text(lang, "unreadable", path=target_path, error=err_detail)
        else:
            msg = _text(lang, err_state, path=target_path)
        return _result(
            action=action,
            state=err_state,
            path=target_path,
            command=desired_cmd,
            settings_exists=exists,
            dry_run=dry_run,
            forced=force,
            message=msg,
            exit_code=1,
        )

    has_key = "statusLine" in data
    current_value = data.get("statusLine") if has_key else None
    current_cmd = extract_statusline_command(current_value) if has_key else None
    is_managed = has_key and is_tokens_managed_statusline(current_value)

    if uninstall:
        if not exists:
            return _result(
                action=action,
                state="not_configured",
                path=target_path,
                command=desired_cmd,
                settings_exists=False,
                dry_run=dry_run,
                forced=force,
                message=_text(lang, "uninstall_missing", path=target_path),
            )
        if not has_key:
            return _result(
                action=action,
                state="not_configured",
                path=target_path,
                command=desired_cmd,
                settings_exists=True,
                dry_run=dry_run,
                forced=force,
                message=_text(lang, "uninstall_not_configured", path=target_path),
            )
        if not is_managed:
            return _result(
                action=action,
                state="external_statusline",
                path=target_path,
                command=desired_cmd,
                settings_exists=True,
                dry_run=dry_run,
                forced=force,
                previous_command=current_cmd,
                message=_text(
                    lang,
                    "uninstall_external",
                    path=target_path,
                    command=current_cmd or repr(current_value),
                ),
            )
        diff = _format_statusline_diff(True, current_value, False, None)
        if dry_run:
            return _result(
                action=action,
                state="would_uninstall",
                path=target_path,
                command=desired_cmd,
                settings_exists=True,
                would_change=True,
                dry_run=True,
                forced=force,
                previous_command=current_cmd,
                diff=diff,
                message=_text(lang, "would_uninstall", path=target_path),
            )
        updated = {k: v for k, v in data.items() if k != "statusLine"}
        try:
            backup_path = _write_private_backup(target_path, stamp=stamp)
            _atomic_write_json(target_path, updated)
        except OSError as exc:
            return _result(
                action=action,
                state="write_failed",
                path=target_path,
                command=desired_cmd,
                settings_exists=True,
                dry_run=False,
                forced=force,
                previous_command=current_cmd,
                message=_text(lang, "write_failed", path=target_path, error=str(exc)),
                exit_code=1,
            )
        return _result(
            action=action,
            state="uninstalled",
            path=target_path,
            command=desired_cmd,
            settings_exists=True,
            changed=True,
            would_change=True,
            dry_run=False,
            forced=force,
            backup_path=backup_path,
            previous_command=current_cmd,
            diff=diff,
            message=_text(lang, "uninstalled", path=target_path),
        )

    # Install path
    desired_entry = {"type": "command", "command": desired_cmd}
    if is_managed:
        same_as_requested = (
            desired_cmd == DEFAULT_COMMAND
            or (
                isinstance(current_value, dict)
                and current_value.get("type") == "command"
                and current_cmd == desired_cmd
            )
        )
        if same_as_requested or not force:
            if same_as_requested:
                return _result(
                    action=action,
                    state="already_configured",
                    path=target_path,
                    command=desired_cmd,
                    settings_exists=True,
                    dry_run=dry_run,
                    forced=force,
                    previous_command=current_cmd,
                    message=_text(
                        lang,
                        "already_configured",
                        path=target_path,
                        command=current_cmd,
                    ),
                )
    if has_key and not is_managed and not force:
        return _result(
            action=action,
            state="conflict",
            path=target_path,
            command=desired_cmd,
            settings_exists=True,
            dry_run=dry_run,
            forced=False,
            previous_command=current_cmd,
            message=_text(
                lang,
                "refuse_custom",
                path=target_path,
                command=current_cmd or repr(current_value),
            ),
            exit_code=1,
        )

    diff = _format_statusline_diff(has_key, current_value, True, desired_entry)
    replacing = has_key and (not is_managed or current_value != desired_entry)
    if dry_run:
        msg_key = "would_replace" if replacing else "would_install"
        return _result(
            action=action,
            state="would_replace" if replacing else "would_install",
            path=target_path,
            command=desired_cmd,
            settings_exists=exists,
            would_change=True,
            dry_run=True,
            forced=force,
            previous_command=current_cmd,
            diff=diff,
            message=_text(lang, msg_key, path=target_path),
        )

    updated = dict(data)
    updated["statusLine"] = desired_entry
    backup_path = None
    try:
        if exists:
            backup_path = _write_private_backup(target_path, stamp=stamp)
        _atomic_write_json(target_path, updated)
    except OSError as exc:
        return _result(
            action=action,
            state="write_failed",
            path=target_path,
            command=desired_cmd,
            settings_exists=exists,
            dry_run=False,
            forced=force,
            backup_path=backup_path,
            previous_command=current_cmd,
            message=_text(lang, "write_failed", path=target_path, error=str(exc)),
            exit_code=1,
        )
    return _result(
        action=action,
        state="installed",
        path=target_path,
        command=desired_cmd,
        settings_exists=True,
        changed=True,
        would_change=True,
        dry_run=False,
        forced=force,
        backup_path=backup_path,
        previous_command=current_cmd,
        diff=diff,
        message=_text(lang, "installed", path=target_path),
    )


def _emit_result(exit_code, payload, *, lang="en", as_json=False, stream=None, err_stream=None):
    out = sys.stdout if stream is None else stream
    err = sys.stderr if err_stream is None else err_stream
    if as_json:
        out.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
        return exit_code
    target_stream = err if exit_code != 0 else out
    target_stream.write(payload["message"] + "\n")
    if payload.get("backup_path"):
        key = "uninstalled_backup" if payload["action"] == "uninstall" else "installed_backup"
        out.write(_text(lang, key, backup=payload["backup_path"]) + "\n")
    if payload.get("dry_run") and payload.get("diff"):
        out.write(payload["diff"] + "\n")
    if exit_code == 0 and payload["state"] == "installed":
        out.write(_text(lang, "installed_next") + "\n")
    return exit_code


def build_parser(lang="en"):
    import argparse
    from .cli import parser_class

    text = lambda key: _help(lang, key)  # noqa: E731
    parser = parser_class(lang)(
        prog="tokens setup",
        description=text("description"),
        epilog=text("ex_setup"),
        add_help=False,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--lang", choices=lang_module.SUPPORTED, default=None, help=text("lang"))
    parser.add_argument("-h", "--help", action="help", help=text("help"))
    subparsers = parser.add_subparsers(dest="target", required=True, help=text("target_help"))

    p_claude = subparsers.add_parser(
        TARGET_CLAUDE_STATUSLINE,
        help=text("claude_help"),
        description=text("claude_desc"),
        epilog=text("ex_claude"),
        add_help=False,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_claude.add_argument("--dry-run", action="store_true", help=text("dry_run"))
    p_claude.add_argument("--uninstall", action="store_true", help=text("uninstall"))
    p_claude.add_argument("--force", action="store_true", help=text("force"))
    p_claude.add_argument("--command", default=DEFAULT_COMMAND, metavar="CMD", help=text("command"))
    p_claude.add_argument("--json", action="store_true", help=text("json"))
    p_claude.add_argument("--lang", choices=lang_module.SUPPORTED, default=argparse.SUPPRESS,
                          help=text("lang"))
    p_claude.add_argument("-h", "--help", action="help", help=text("help"))
    return parser


def _strip_setup_command(raw_argv):
    """Remove the leading `setup` command token from top-level CLI argv."""
    result = []
    removed = False
    i = 0
    n = len(raw_argv)
    while i < n:
        tok = raw_argv[i]
        if not removed:
            if tok == "--":
                if i + 1 < n and raw_argv[i + 1] == "setup":
                    removed = True
                    result.extend(raw_argv[i + 2:])
                    break
                result.extend(raw_argv[i:])
                break
            if tok in _VALUE_FLAGS_BEFORE_SETUP and i + 1 < n:
                result.append(tok)
                result.append(raw_argv[i + 1])
                i += 2
                continue
            if tok == "setup":
                removed = True
                i += 1
                continue
        result.append(tok)
        i += 1
    return result


def run_cli(argv, *, stream=None, err_stream=None):
    """Entry point for `tokens setup claude-statusline`."""
    from .cli import cli_error_language, cli_lang_hint

    raw = list(argv)
    parser = build_parser(cli_error_language(cli_lang_hint(raw)))
    setup_argv = _strip_setup_command(raw)
    args = parser.parse_args(setup_argv)
    try:
        resolved_lang = lang_module.resolve_lang(getattr(args, "lang", None))
    except ValueError as exc:
        parser.error(str(exc))

    try:
        cmd = validate_command(args.command)
    except ValueError as exc:
        parser.error(_text(resolved_lang, str(exc)))

    exit_code, payload = plan_claude_statusline(
        command=cmd,
        uninstall=args.uninstall,
        force=args.force,
        dry_run=args.dry_run,
        lang=resolved_lang,
    )
    return _emit_result(
        exit_code,
        payload,
        lang=resolved_lang,
        as_json=args.json,
        stream=stream,
        err_stream=err_stream,
    )
