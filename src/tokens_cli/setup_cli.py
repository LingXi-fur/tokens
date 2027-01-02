"""Safe, reversible setup helpers (statusLine, Starship, tmux, MCP, status bars).

Keeps top-level imports strictly stdlib + ``lang`` so ``tokens setup`` stays
fast and never reads or scans local AI CLI logs.  The Claude settings path is
delegated to ``doctor.claude_settings_path()`` so setup and doctor always agree
on ``~/.claude/settings.json`` (including ``CLAUDE_CONFIG_DIR`` overrides).
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
import re
import shlex
import stat
import sys
import unicodedata

from . import lang as lang_module


def __getattr__(name):
    if name == "difflib":
        import difflib as _difflib
        globals()["difflib"] = _difflib
        return _difflib
    if name == "shutil":
        import shutil as _shutil
        globals()["shutil"] = _shutil
        return _shutil
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

DEFAULT_COMMAND = "tokens line --stdin-session"
DEFAULT_LINE_COMMAND = "tokens line"
DEFAULT_MCP_COMMAND = "tokens"
MCP_SERVER_NAME = "tokens"
MCP_ARGS = ["mcp"]
TARGET_CLAUDE_STATUSLINE = "claude-statusline"
TARGET_STARSHIP = "starship"
TARGET_TMUX = "tmux"
TARGET_MCP_CLAUDE = "mcp-claude"
TARGET_MCP_CURSOR = "mcp-cursor"
TARGET_MCP_CODEX = "mcp-codex"
TARGET_MCP_GEMINI = "mcp-gemini"
TARGET_MCP_WINDSURF = "mcp-windsurf"
TARGET_MCP_CLAUDE_DESKTOP = "mcp-claude-desktop"
TARGET_MCP_OPENCODE = "mcp-opencode"
TARGET_MCP_CLINE = "mcp-cline"
TARGET_MCP_ROO = "mcp-roo"
TARGET_MCP_ANTIGRAVITY = "mcp-antigravity"
TARGET_SWIFTBAR = "swiftbar"
TARGET_RAYCAST = "raycast"
TARGET_SKETCHYBAR = "sketchybar"
TARGET_WAYBAR = "waybar"
TARGET_STATUS = "status"
TARGET_LIST = "list"
TARGET_DOCTOR = "doctor"

DOCTOR_SCHEMA_VERSION = 1
DOCTOR_HEALTH_HEALTHY = "healthy"
DOCTOR_HEALTH_WARNING = "warning"
DOCTOR_HEALTH_ERROR = "error"
DOCTOR_HEALTH_NOT_DETECTED = "not_detected"
DOCTOR_SEVERITY_WARNING = "warning"
DOCTOR_SEVERITY_ERROR = "error"
DOCTOR_CODE_MISSING_BINARY = "missing_tokens_binary"
DOCTOR_CODE_INVALID_SYNTAX = "invalid_config_syntax"
DOCTOR_CODE_UNEXPECTED_SHAPE = "unexpected_config_shape"
DOCTOR_CODE_UNREADABLE = "unreadable_config"
DOCTOR_CODE_CONFLICT = "target_conflict"
DOCTOR_CODE_NOT_EXECUTABLE = "script_not_executable"
_DOCTOR_ONLY_FLAGS = ("--markdown",)

STATUS_SCHEMA_VERSION = 1
STATUS_STATE_CONFIGURED = "configured"
STATUS_STATE_AVAILABLE = "available"
STATUS_STATE_CONFLICT = "conflict"
STATUS_STATE_NOT_DETECTED = "not_detected"
STATUS_CATEGORY_STATUSBAR = "statusbar"
STATUS_CATEGORY_MCP = "mcp"
_STATUS_FORBIDDEN_FLAGS = ("--dry-run", "--uninstall", "--force", "--print", "--command")
_STATUS_ONLY_FLAGS = (
    "--fix-hints",
    "--strict",
    "--export-script",
    "--export-uninstall",
    "--include-available",
)
EXPORT_SHELL_BASH = "bash"
EXPORT_SHELL_POWERSHELL = "powershell"
EXPORT_SCRIPT_SHELLS = (EXPORT_SHELL_BASH, EXPORT_SHELL_POWERSHELL)
_EXPORT_SAFE_TARGETS = frozenset({
    TARGET_CLAUDE_STATUSLINE,
    TARGET_STARSHIP,
    TARGET_TMUX,
    TARGET_SWIFTBAR,
    TARGET_RAYCAST,
    TARGET_SKETCHYBAR,
    TARGET_WAYBAR,
    TARGET_MCP_CLAUDE,
    TARGET_MCP_CURSOR,
    TARGET_MCP_CODEX,
    TARGET_MCP_GEMINI,
    TARGET_MCP_WINDSURF,
    TARGET_MCP_CLAUDE_DESKTOP,
    TARGET_MCP_OPENCODE,
    TARGET_MCP_CLINE,
    TARGET_MCP_ROO,
    TARGET_MCP_ANTIGRAVITY,
})

STARSHIP_MARKER_START = "# >>> tokens-managed starship >>>"
STARSHIP_MARKER_END = "# <<< tokens-managed starship <<<"
TMUX_MARKER_START = "# >>> tokens-managed tmux >>>"
TMUX_MARKER_END = "# <<< tokens-managed tmux <<<"
CODEX_MCP_MARKER_START = "# >>> tokens mcp-codex >>>"
CODEX_MCP_MARKER_END = "# <<< tokens mcp-codex <<<"
SWIFTBAR_SCRIPT_NAME = "tokens.5m.sh"
RAYCAST_SCRIPT_NAME = "tokens-summary.sh"
SKETCHYBAR_SCRIPT_NAME = "tokens.sh"
WAYBAR_SCRIPT_NAME = "tokens-waybar.sh"
SWIFTBAR_MARKER = "# tokens-managed: swiftbar"
RAYCAST_MARKER = "# tokens-managed: raycast"
SKETCHYBAR_MARKER = "# tokens-managed: sketchybar"
WAYBAR_MARKER = "# tokens-managed: waybar"
TOKENS_COMMAND_PREFIX = "# tokens-command: "
_UNSAFE_UNQUOTED_SHELL_CHARS = frozenset(";|&><()")

_TOML_TABLE_RE = re.compile(r"^\s*\[{1,2}\s*([^\]]+?)\s*\]{1,2}\s*(?:#.*)?$")
_TOML_CUSTOM_TOKENS_TABLE_RE = re.compile(
    r"^\s*\[\s*custom\s*\.\s*(?:tokens|\"tokens\"|'tokens')\s*\]\s*(?:#.*)?$"
)
_TOML_CUSTOM_TOKENS_SUB_RE = re.compile(
    r"^\s*\[{1,2}\s*custom\s*\.\s*(?:tokens|\"tokens\"|'tokens')(?:\s*\.\s*[^\]]+)?\s*\]{1,2}\s*(?:#.*)?$"
)
_TOML_INLINE_CUSTOM_TOKENS_RE = re.compile(
    r"^\s*custom\s*\.\s*(?:tokens|\"tokens\"|'tokens')(?:\s*\.\s*[A-Za-z0-9_\"'-]+)*\s*="
)
_TOML_CODEX_MCP_TABLE_RE = re.compile(
    r"^\s*\[\s*mcp_servers\s*\.\s*(?:tokens|\"tokens\"|'tokens')\s*\]\s*(?:#.*)?$"
)
_TOML_CODEX_MCP_SUB_RE = re.compile(
    r"^\s*\[{1,2}\s*mcp_servers\s*\.\s*(?:tokens|\"tokens\"|'tokens')(?:\s*\.\s*[^\]]+)?\s*\]{1,2}\s*(?:#.*)?$"
)
_TOML_INLINE_CODEX_MCP_RE = re.compile(
    r"^\s*mcp_servers\s*(?:\.\s*(?:tokens|\"tokens\"|'tokens')(?:\s*\.\s*[A-Za-z0-9_\"'-]+)*\s*=|=\s*\{)"
)
_WINDOWS_PATH_RE = re.compile(r'(?:^|[\s"\'])(?:[A-Za-z]:\\|\\\\[^\\])')
_TOML_COMMAND_VALUE_RE = re.compile(
    r'^\s*command\s*=\s*"((?:[^"\\]|\\.)*)"\s*(?:#.*)?$'
)
_TOML_ARGS_VALUE_RE = re.compile(
    r"^\s*args\s*=\s*\[(.*)\]\s*(?:#.*)?$"
)
_TOML_QUOTED_ITEM_RE = re.compile(r'"((?:[^"\\]|\\.)*)"')
_TMUX_SET_STATUS_RE = re.compile(r"#\(([^)]*)\)")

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
        "unsafe_tmux_command": "--command contains unsafe tmux quoting characters ({detail})",
        "unsafe_shell_command": "--command contains unsafe shell syntax ({detail})",
        "starship_installed": "Configured Starship prompt module [custom.tokens] in {path}",
        "starship_installed_next": "Open a new shell (or run `starship prompt`) to verify. Make sure `tokens serve` is running (e.g. `tokens service install`).",
        "starship_already_configured": "Starship [custom.tokens] is already configured in {path} ({command}).",
        "starship_would_install": "[dry-run] Would add tokens-managed [custom.tokens] block to {path}",
        "starship_would_replace": "[dry-run] Would back up and update tokens-managed [custom.tokens] in {path}",
        "starship_would_uninstall": "[dry-run] Would remove tokens-managed block from {path}",
        "starship_uninstalled": "Removed tokens-managed [custom.tokens] block from {path}",
        "starship_uninstall_missing": "Nothing to uninstall: Starship config file does not exist ({path}).",
        "starship_uninstall_not_configured": "Nothing to uninstall: no tokens-managed block found in {path}.",
        "starship_uninstall_external": "Skipped uninstall: [custom.tokens] in {path} is not managed by tokens markers.",
        "starship_refuse_external": (
            "Refusing to overwrite existing unmanaged [custom.tokens] in {path}. "
            "Pass --force to back up the file and replace it."
        ),
        "starship_ambiguous_external": (
            "Refusing to modify {path}: existing [custom.tokens] definition is ambiguous "
            "(multiple or inline entries). Edit it manually and retry."
        ),
        "tmux_installed": "Configured tmux status-right segment in {path}",
        "tmux_installed_next": "Run `tmux source-file {path}` to reload inside tmux. Make sure `tokens serve` is running (e.g. `tokens service install`).",
        "tmux_already_configured": "tmux status-right segment is already configured in {path} ({command}).",
        "tmux_would_install": "[dry-run] Would add tokens-managed status-right block to {path}",
        "tmux_would_replace": "[dry-run] Would back up and update tokens-managed status-right block in {path}",
        "tmux_would_uninstall": "[dry-run] Would remove tokens-managed block from {path}",
        "tmux_uninstalled": "Removed tokens-managed block from {path}",
        "tmux_uninstall_missing": "Nothing to uninstall: tmux config file does not exist ({path}).",
        "tmux_uninstall_not_configured": "Nothing to uninstall: no tokens-managed block found in {path}.",
        "tmux_uninstall_external": "Skipped uninstall: existing `tokens line` entry in {path} is not managed by tokens markers.",
        "tmux_refuse_external": (
            "Refusing to add duplicate `tokens line` entry in {path}: found unmanaged reference ({command}). "
            "Pass --force to back up the file and add the managed block anyway."
        ),
        "invalid_markers": (
            "Refusing to modify {path}: tokens-managed marker block is malformed ({reason}). "
            "Fix or remove the marker comments manually and retry."
        ),
        "invalid_mcp_servers": "Refusing to modify {path}: `mcpServers` must be a JSON object.",
        "invalid_mcp_config": "Refusing to modify {path}: `mcp` must be a JSON object.",
        "mcp_installed": "Configured {client} MCP server `tokens` in {path}",
        "mcp_installed_next": "Restart {client} (or reload MCP servers) to pick up the read-only `tokens` MCP server.",
        "mcp_already_configured": "{client} MCP server `tokens` is already configured in {path} ({command}).",
        "mcp_would_install": "[dry-run] Would configure {client} MCP server `tokens` in {path}",
        "mcp_would_replace": "[dry-run] Would back up and replace {client} MCP server `tokens` in {path}",
        "mcp_would_uninstall": "[dry-run] Would remove tokens-managed MCP server `tokens` from {path}",
        "mcp_uninstalled": "Removed tokens-managed MCP server `tokens` from {path}",
        "mcp_uninstall_missing": "Nothing to uninstall: {client} MCP config file does not exist ({path}).",
        "mcp_uninstall_not_configured": "Nothing to uninstall: no `tokens` MCP server entry is configured in {path}.",
        "mcp_uninstall_external": "Skipped uninstall: `mcpServers.tokens` in {path} is managed externally ({command}).",
        "mcp_refuse_external": (
            "Refusing to overwrite existing unmanaged `mcpServers.tokens` in {path} ({command}). "
            "Pass --force to back up the file and replace it."
        ),
        "opencode_mcp_uninstall_external": "Skipped uninstall: `mcp.tokens` in {path} is managed externally ({command}).",
        "opencode_mcp_refuse_external": (
            "Refusing to overwrite existing unmanaged `mcp.tokens` in {path} ({command}). "
            "Pass --force to back up the file and replace it."
        ),
        "printed": "Printed {target} integration snippet.",
        "swiftbar_installed": "Installed SwiftBar/xbar menu bar plugin in {path}",
        "swiftbar_installed_next": "Refresh SwiftBar (or xbar) to load the `tokens` menu bar item. Make sure `tokens serve` is running (e.g. `tokens service install`).",
        "swiftbar_already_configured": "SwiftBar plugin is already configured in {path} ({command}).",
        "swiftbar_would_install": "[dry-run] Would write executable SwiftBar plugin to {path}",
        "swiftbar_would_replace": "[dry-run] Would back up and replace SwiftBar plugin at {path}",
        "swiftbar_would_uninstall": "[dry-run] Would back up and remove tokens-managed SwiftBar plugin {path}",
        "swiftbar_uninstalled": "Removed tokens-managed SwiftBar plugin {path}",
        "swiftbar_uninstall_missing": "Nothing to uninstall: SwiftBar plugin does not exist ({path}).",
        "swiftbar_uninstall_external": "Skipped uninstall: {path} is not managed by tokens.",
        "swiftbar_refuse_external": (
            "Refusing to overwrite existing unmanaged script at {path}. "
            "Pass --force to back up the file and replace it."
        ),
        "raycast_installed": "Installed Raycast Script Command in {path}",
        "raycast_installed_next": "Add {dir} in Raycast Settings -> Extensions -> Script Commands -> Add Directories. Make sure `tokens serve` is running.",
        "raycast_already_configured": "Raycast Script Command is already configured in {path} ({command}).",
        "raycast_would_install": "[dry-run] Would write executable Raycast Script Command to {path}",
        "raycast_would_replace": "[dry-run] Would back up and replace Raycast Script Command at {path}",
        "raycast_would_uninstall": "[dry-run] Would back up and remove tokens-managed Raycast Script Command {path}",
        "raycast_uninstalled": "Removed tokens-managed Raycast Script Command {path}",
        "raycast_uninstall_missing": "Nothing to uninstall: Raycast Script Command does not exist ({path}).",
        "raycast_uninstall_external": "Skipped uninstall: {path} is not managed by tokens.",
        "raycast_refuse_external": (
            "Refusing to overwrite existing unmanaged script at {path}. "
            "Pass --force to back up the file and replace it."
        ),
        "codex_mcp_installed": "Configured Codex MCP server [mcp_servers.tokens] in {path}",
        "codex_mcp_installed_next": "Restart Codex CLI (or reload MCP servers) to pick up the read-only `tokens` MCP server.",
        "codex_mcp_already_configured": "Codex MCP server [mcp_servers.tokens] is already configured in {path} ({command}).",
        "codex_mcp_would_install": "[dry-run] Would add tokens-managed [mcp_servers.tokens] block to {path}",
        "codex_mcp_would_replace": "[dry-run] Would back up and update tokens-managed [mcp_servers.tokens] block in {path}",
        "codex_mcp_would_uninstall": "[dry-run] Would remove tokens-managed [mcp_servers.tokens] block from {path}",
        "codex_mcp_uninstalled": "Removed tokens-managed [mcp_servers.tokens] block from {path}",
        "codex_mcp_uninstall_missing": "Nothing to uninstall: Codex config file does not exist ({path}).",
        "codex_mcp_uninstall_not_configured": "Nothing to uninstall: no tokens-managed [mcp_servers.tokens] block found in {path}.",
        "codex_mcp_uninstall_external": "Skipped uninstall: [mcp_servers.tokens] in {path} is not managed by tokens markers.",
        "codex_mcp_refuse_external": (
            "Refusing to overwrite existing unmanaged [mcp_servers.tokens] in {path}. "
            "Pass --force to back up the file and replace it."
        ),
        "codex_mcp_ambiguous_external": (
            "Refusing to modify {path}: existing [mcp_servers.tokens] definition is ambiguous "
            "(multiple, nested, or inline entries). Edit it manually and retry."
        ),
        "sketchybar_installed": "Installed SketchyBar plugin script in {path}",
        "sketchybar_installed_next": "Wire {path} into your SketchyBar item (`sketchybar --add item tokens right --set tokens update_freq=300 script=\"{path}\"`). Make sure `tokens serve` is running.",
        "sketchybar_already_configured": "SketchyBar plugin is already configured in {path} ({command}).",
        "sketchybar_would_install": "[dry-run] Would write executable SketchyBar plugin to {path}",
        "sketchybar_would_replace": "[dry-run] Would back up and replace SketchyBar plugin at {path}",
        "sketchybar_would_uninstall": "[dry-run] Would back up and remove tokens-managed SketchyBar plugin {path}",
        "sketchybar_uninstalled": "Removed tokens-managed SketchyBar plugin {path}",
        "sketchybar_uninstall_missing": "Nothing to uninstall: SketchyBar plugin does not exist ({path}).",
        "sketchybar_uninstall_external": "Skipped uninstall: {path} is not managed by tokens.",
        "sketchybar_refuse_external": (
            "Refusing to overwrite existing unmanaged script at {path}. "
            "Pass --force to back up the file and replace it."
        ),
        "waybar_installed": "Installed Waybar module script in {path}",
        "waybar_installed_next": "Add this custom module snippet to your Waybar config.jsonc and make sure `tokens serve` is running:",
        "waybar_already_configured": "Waybar module script is already configured in {path} ({command}).",
        "waybar_would_install": "[dry-run] Would write executable Waybar module script to {path}",
        "waybar_would_replace": "[dry-run] Would back up and replace Waybar module script at {path}",
        "waybar_would_uninstall": "[dry-run] Would back up and remove tokens-managed Waybar module script {path}",
        "waybar_uninstalled": "Removed tokens-managed Waybar module script {path}",
        "waybar_uninstall_missing": "Nothing to uninstall: Waybar module script does not exist ({path}).",
        "waybar_uninstall_external": "Skipped uninstall: {path} is not managed by tokens.",
        "waybar_refuse_external": (
            "Refusing to overwrite existing unmanaged script at {path}. "
            "Pass --force to back up the file and replace it."
        ),
        "status_title": "Setup integration status",
        "status_subtitle": "read-only · no files modified · no paths or secrets shown",
        "status_subtitle_ascii": "read-only - no files modified - no paths or secrets shown",
        "status_cat_statusbar": "Status bars & menus",
        "status_cat_mcp": "MCP clients",
        "status_state_configured": "configured",
        "status_state_available": "available",
        "status_state_conflict": "conflict",
        "status_state_not_detected": "not detected",
        "status_summary": (
            "Summary: {total} targets · {configured} configured · "
            "{available} available · {conflict} conflict · {not_detected} not detected"
        ),
        "status_summary_ascii": (
            "Summary: {total} targets - {configured} configured - "
            "{available} available - {conflict} conflict - {not_detected} not detected"
        ),
        "status_forbidden_flag": (
            "error: {flag} cannot be used with `tokens setup status` (read-only)"
        ),
        "status_only_flag": (
            "error: {flag} is only supported with `tokens setup status` or `tokens setup list`"
        ),
        "status_next_steps": "Next steps:",
        "status_all_configured": "All detected integrations are configured.",
        "status_hint_available": "  {cmd}  (dry-run: {dry_run_cmd})",
        "status_hint_conflict": "  {cmd}  (inspect diff; pass --force to override after confirming)",
        "status_strict_failed": (
            "Strict check failed: {conflict} conflict(s) detected."
        ),
        "status_export_mutex": (
            "error: --export-script cannot be used with {flag}"
        ),
        "status_export_invalid_shell": (
            "error: unsupported shell for --export-script: {shell} (expected bash or powershell)"
        ),
        "export_header_title": "Portable tokens dotfiles bootstrap script (read-only export)",
        "export_header_scope_configured": "Scope: currently configured integrations only",
        "export_header_scope_all": "Scope: configured and available integrations",
        "export_header_safety": "Safety: contains only target names; no local paths, secrets, or forced overwrites.",
        "export_header_usage_bash": "Review before running: bash bootstrap-tokens.sh",
        "export_header_usage_pwsh": "Review before running: pwsh -File bootstrap-tokens.ps1",
        "export_empty": "No matching integrations to migrate.",
        "export_conflicts_heading": "Skipped conflicts (inspect manually first; never auto-overwritten):",
        "export_conflict_item": "conflict: tokens setup {target} --dry-run",
        "status_export_uninstall_mutex": (
            "error: --export-uninstall cannot be used with {flag}"
        ),
        "status_export_uninstall_invalid_shell": (
            "error: unsupported shell for --export-uninstall: {shell} (expected bash or powershell)"
        ),
        "export_uninstall_header_title": "Safe tokens rollback uninstall script (read-only export)",
        "export_uninstall_header_scope": "Scope: currently installed tokens-managed integrations only",
        "export_uninstall_header_safety": "Safety: contains only target names; no local paths, secrets, force flags, or external config removals.",
        "export_uninstall_header_usage_bash": "Review before running: bash uninstall-tokens.sh",
        "export_uninstall_header_usage_pwsh": "Review before running: pwsh -File uninstall-tokens.ps1",
        "export_uninstall_empty": "No installed tokens-managed integrations to uninstall.",
        "export_uninstall_conflicts_heading": "Skipped conflicts (externally managed; never touched automatically):",
        "export_uninstall_conflict_item": "conflict: {target} (inspect manually before making changes)",
        "doctor_title": "Setup integration doctor",
        "doctor_subtitle": "read-only · no files modified · no paths or secrets shown",
        "doctor_subtitle_ascii": "read-only - no files modified - no paths or secrets shown",
        "doctor_all_ok": (
            "Setup doctor: OK ({total} targets · {healthy} healthy · "
            "{not_detected} not detected · tokens on PATH)"
        ),
        "doctor_all_ok_ascii": (
            "Setup doctor: OK ({total} targets - {healthy} healthy - "
            "{not_detected} not detected - tokens on PATH)"
        ),
        "doctor_summary": (
            "Summary: {total} targets · {healthy} healthy · "
            "{warning} warning · {error} error · {not_detected} not detected"
        ),
        "doctor_summary_ascii": (
            "Summary: {total} targets - {healthy} healthy - "
            "{warning} warning - {error} error - {not_detected} not detected"
        ),
        "doctor_findings_heading": "Findings:",
        "doctor_severity_warning": "warning",
        "doctor_severity_error": "error",
        "doctor_scope_global": "cli",
        "doctor_fix_label": "Fix",
        "doctor_binary_ok": "on PATH",
        "doctor_binary_missing": "missing from PATH",
        "doctor_msg_missing_binary": "`tokens` command was not found on PATH.",
        "doctor_fix_missing_binary": "Install via pipx/brew or use an absolute path to the `tokens` binary.",
        "doctor_msg_invalid_json": "Config file contains invalid JSON syntax.",
        "doctor_msg_invalid_toml": "Config file contains invalid TOML syntax.",
        "doctor_msg_invalid_markers": "Tokens-managed marker block is malformed.",
        "doctor_msg_unexpected_root": "Top-level JSON value must be an object.",
        "doctor_msg_unexpected_container": "MCP server container key `{container}` must be a JSON object.",
        "doctor_msg_unreadable": "Config file could not be read (permission, encoding, or symlink error).",
        "doctor_msg_conflict": "Existing unmanaged or conflicting configuration detected.",
        "doctor_msg_not_executable": "Managed plugin script is missing executable permission.",
        "doctor_fix_inspect_target": "tokens setup {target} --dry-run",
        "doctor_fix_dry_run_target": "tokens setup {target} --dry-run",
        "doctor_fix_repair_script": "tokens setup {target}",
        "doctor_fix_repair_config": "Repair the file syntax manually, then run `tokens setup {target} --dry-run`.",
        "doctor_fix_unreadable": "Check file permissions, encoding, or symlink target, then re-run `tokens setup doctor`.",
        "doctor_forbidden_flag": (
            "error: {flag} cannot be used with `tokens setup doctor` (read-only)"
        ),
        "doctor_only_flag": (
            "error: {flag} is only supported with `tokens setup doctor`"
        ),
        "doctor_format_mutex": (
            "error: --json and --markdown cannot be used together"
        ),
        "doctor_duplicate_flag": (
            "error: duplicate option {flag} for `tokens setup doctor`"
        ),
        "doctor_md_title": "## Setup Integration Doctor",
        "doctor_md_status_ok": "OK",
        "doctor_md_status_warn": "OK (with warnings)",
        "doctor_md_status_fail": "Issues found",
        "doctor_md_col_target": "Target",
        "doctor_md_col_severity": "Severity",
        "doctor_md_col_code": "Code",
        "doctor_md_col_issue": "Issue",
        "doctor_md_col_fix": "Fix",
        "doctor_md_summary": (
            "Targets: {total} | Healthy: {healthy} | Warning: {warning} | "
            "Error: {error} | Not detected: {not_detected} | `tokens` binary: {binary}"
        ),
        "doctor_md_all_ok": "All checked integrations look healthy.",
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
        "unsafe_tmux_command": "--command 包含不安全的 tmux 引号或定界符（{detail}）",
        "unsafe_shell_command": "--command 包含不安全的 Shell 语法（{detail}）",
        "starship_installed": "已在 {path} 配置 Starship 提示符模块 [custom.tokens]",
        "starship_installed_next": "重新打开终端（或运行 `starship prompt`）验证；请确保 `tokens serve` 正在运行（例如 `tokens service install`）。",
        "starship_already_configured": "{path} 已配置 Starship [custom.tokens]（{command}），无需修改。",
        "starship_would_install": "[演练] 将在 {path} 添加由 tokens 管理的 [custom.tokens] 配置块",
        "starship_would_replace": "[演练] 将备份并更新 {path} 中的 [custom.tokens] 配置块",
        "starship_would_uninstall": "[演练] 将从 {path} 移除由 tokens 管理的配置块",
        "starship_uninstalled": "已从 {path} 移除由 tokens 管理的 [custom.tokens] 配置块",
        "starship_uninstall_missing": "无需卸载：Starship 配置文件不存在（{path}）。",
        "starship_uninstall_not_configured": "无需卸载：{path} 中未找到由 tokens 管理的配置块。",
        "starship_uninstall_external": "已跳过卸载：{path} 中的 [custom.tokens] 不是由 tokens 标记管理的。",
        "starship_refuse_external": (
            "已拒绝覆盖 {path} 中现有的未托管 [custom.tokens]。"
            "如确认替换（会先自动备份原文件），请加 --force。"
        ),
        "starship_ambiguous_external": (
            "已拒绝修改 {path}：现有的 [custom.tokens] 定义存在歧义（多处定义或内联键）。"
            "请手动整理后重试。"
        ),
        "tmux_installed": "已在 {path} 配置 tmux status-right 片段",
        "tmux_installed_next": "可在 tmux 内运行 `tmux source-file {path}` 立即生效；请确保 `tokens serve` 正在运行（例如 `tokens service install`）。",
        "tmux_already_configured": "{path} 已配置 tmux status-right 片段（{command}），无需修改。",
        "tmux_would_install": "[演练] 将在 {path} 添加由 tokens 管理的 status-right 配置块",
        "tmux_would_replace": "[演练] 将备份并更新 {path} 中的 status-right 配置块",
        "tmux_would_uninstall": "[演练] 将从 {path} 移除由 tokens 管理的配置块",
        "tmux_uninstalled": "已从 {path} 移除由 tokens 管理的配置块",
        "tmux_uninstall_missing": "无需卸载：tmux 配置文件不存在（{path}）。",
        "tmux_uninstall_not_configured": "无需卸载：{path} 中未找到由 tokens 管理的配置块。",
        "tmux_uninstall_external": "已跳过卸载：{path} 中已有的 `tokens line` 配置不是由 tokens 标记管理的。",
        "tmux_refuse_external": (
            "已拒绝在 {path} 中重复添加 `tokens line`：检测到未托管的引用（{command}）。"
            "如确认继续添加（会先自动备份原文件），请加 --force。"
        ),
        "invalid_markers": (
            "已拒绝修改 {path}：tokens 托管标记块格式异常（{reason}）。"
            "请手动修复或删除标记注释后重试。"
        ),
        "invalid_mcp_servers": "已拒绝修改 {path}：`mcpServers` 必须是 JSON 对象（object）。",
        "invalid_mcp_config": "已拒绝修改 {path}：`mcp` 必须是 JSON 对象（object）。",
        "mcp_installed": "已在 {path} 配置 {client} MCP 服务 `tokens`",
        "mcp_installed_next": "重启 {client}（或重载 MCP 服务）即可启用只读的 `tokens` MCP 服务。",
        "mcp_already_configured": "{path} 已配置 {client} MCP 服务 `tokens`（{command}），无需修改。",
        "mcp_would_install": "[演练] 将在 {path} 配置 {client} MCP 服务 `tokens`",
        "mcp_would_replace": "[演练] 将备份并替换 {path} 中的 {client} MCP 服务 `tokens`",
        "mcp_would_uninstall": "[演练] 将从 {path} 移除由 tokens 管理的 MCP 服务 `tokens`",
        "mcp_uninstalled": "已从 {path} 移除由 tokens 管理的 MCP 服务 `tokens`",
        "mcp_uninstall_missing": "无需卸载：{client} MCP 配置文件不存在（{path}）。",
        "mcp_uninstall_not_configured": "无需卸载：{path} 中未配置 `tokens` MCP 服务。",
        "mcp_uninstall_external": "已跳过卸载：{path} 中的 `mcpServers.tokens` 由外部管理（{command}）。",
        "mcp_refuse_external": (
            "已拒绝覆盖 {path} 中现有的未托管 `mcpServers.tokens`（{command}）。"
            "如确认替换（会先自动备份原文件），请加 --force。"
        ),
        "opencode_mcp_uninstall_external": "已跳过卸载：{path} 中的 `mcp.tokens` 由外部管理（{command}）。",
        "opencode_mcp_refuse_external": (
            "已拒绝覆盖 {path} 中现有的未托管 `mcp.tokens`（{command}）。"
            "如确认替换（会先自动备份原文件），请加 --force。"
        ),
        "printed": "已输出 {target} 集成配置片段。",
        "swiftbar_installed": "已在 {path} 安装 SwiftBar/xbar 菜单栏插件脚本",
        "swiftbar_installed_next": "刷新 SwiftBar（或 xbar）即可在菜单栏看到 `tokens`；请确保 `tokens serve` 正在运行（例如 `tokens service install`）。",
        "swiftbar_already_configured": "{path} 已配置 SwiftBar 插件脚本（{command}），无需修改。",
        "swiftbar_would_install": "[演练] 将在 {path} 写入可执行的 SwiftBar 插件脚本",
        "swiftbar_would_replace": "[演练] 将备份并替换 {path} 中的 SwiftBar 插件脚本",
        "swiftbar_would_uninstall": "[演练] 将备份并移除由 tokens 管理的 SwiftBar 插件脚本 {path}",
        "swiftbar_uninstalled": "已移除由 tokens 管理的 SwiftBar 插件脚本 {path}",
        "swiftbar_uninstall_missing": "无需卸载：SwiftBar 插件脚本不存在（{path}）。",
        "swiftbar_uninstall_external": "已跳过卸载：{path} 不是由 tokens 管理的脚本。",
        "swiftbar_refuse_external": (
            "已拒绝覆盖 {path} 中现有的未托管脚本。"
            "如确认替换（会先自动备份原文件），请加 --force。"
        ),
        "raycast_installed": "已在 {path} 安装 Raycast Script Command 脚本",
        "raycast_installed_next": "请在 Raycast 设置 -> Extensions -> Script Commands -> Add Directories 中添加目录 {dir}；并确保 `tokens serve` 正在运行。",
        "raycast_already_configured": "{path} 已配置 Raycast Script Command 脚本（{command}），无需修改。",
        "raycast_would_install": "[演练] 将在 {path} 写入可执行的 Raycast Script Command 脚本",
        "raycast_would_replace": "[演练] 将备份并替换 {path} 中的 Raycast Script Command 脚本",
        "raycast_would_uninstall": "[演练] 将备份并移除由 tokens 管理的 Raycast Script Command 脚本 {path}",
        "raycast_uninstalled": "已移除由 tokens 管理的 Raycast Script Command 脚本 {path}",
        "raycast_uninstall_missing": "无需卸载：Raycast Script Command 脚本不存在（{path}）。",
        "raycast_uninstall_external": "已跳过卸载：{path} 不是由 tokens 管理的脚本。",
        "raycast_refuse_external": (
            "已拒绝覆盖 {path} 中现有的未托管脚本。"
            "如确认替换（会先自动备份原文件），请加 --force。"
        ),
        "codex_mcp_installed": "已在 {path} 配置 Codex MCP 服务 [mcp_servers.tokens]",
        "codex_mcp_installed_next": "重启 Codex CLI（或重载 MCP 服务）即可启用只读的 `tokens` MCP 服务。",
        "codex_mcp_already_configured": "{path} 已配置 Codex MCP 服务 [mcp_servers.tokens]（{command}），无需修改。",
        "codex_mcp_would_install": "[演练] 将在 {path} 添加由 tokens 管理的 [mcp_servers.tokens] 配置块",
        "codex_mcp_would_replace": "[演练] 将备份并更新 {path} 中的 [mcp_servers.tokens] 配置块",
        "codex_mcp_would_uninstall": "[演练] 将从 {path} 移除由 tokens 管理的 [mcp_servers.tokens] 配置块",
        "codex_mcp_uninstalled": "已从 {path} 移除由 tokens 管理的 [mcp_servers.tokens] 配置块",
        "codex_mcp_uninstall_missing": "无需卸载：Codex 配置文件不存在（{path}）。",
        "codex_mcp_uninstall_not_configured": "无需卸载：{path} 中未找到由 tokens 管理的 [mcp_servers.tokens] 配置块。",
        "codex_mcp_uninstall_external": "已跳过卸载：{path} 中的 [mcp_servers.tokens] 不是由 tokens 标记管理的。",
        "codex_mcp_refuse_external": (
            "已拒绝覆盖 {path} 中现有的未托管 [mcp_servers.tokens]。"
            "如确认替换（会先自动备份原文件），请加 --force。"
        ),
        "codex_mcp_ambiguous_external": (
            "已拒绝修改 {path}：现有的 [mcp_servers.tokens] 定义存在歧义（多处定义、子表或内联键）。"
            "请手动整理后重试。"
        ),
        "sketchybar_installed": "已在 {path} 安装 SketchyBar 插件脚本",
        "sketchybar_installed_next": "可在 SketchyBar 配置中绑定 {path}（`sketchybar --add item tokens right --set tokens update_freq=300 script=\"{path}\"`），并确保 `tokens serve` 正在运行。",
        "sketchybar_already_configured": "{path} 已配置 SketchyBar 插件脚本（{command}），无需修改。",
        "sketchybar_would_install": "[演练] 将在 {path} 写入可执行的 SketchyBar 插件脚本",
        "sketchybar_would_replace": "[演练] 将备份并替换 {path} 中的 SketchyBar 插件脚本",
        "sketchybar_would_uninstall": "[演练] 将备份并移除由 tokens 管理的 SketchyBar 插件脚本 {path}",
        "sketchybar_uninstalled": "已移除由 tokens 管理的 SketchyBar 插件脚本 {path}",
        "sketchybar_uninstall_missing": "无需卸载：SketchyBar 插件脚本不存在（{path}）。",
        "sketchybar_uninstall_external": "已跳过卸载：{path} 不是由 tokens 管理的脚本。",
        "sketchybar_refuse_external": (
            "已拒绝覆盖 {path} 中现有的未托管脚本。"
            "如确认替换（会先自动备份原文件），请加 --force。"
        ),
        "waybar_installed": "已在 {path} 安装 Waybar 模块脚本",
        "waybar_installed_next": "将以下自定义模块片段添加到 Waybar 的 config.jsonc，并确保 `tokens serve` 正在运行：",
        "waybar_already_configured": "{path} 已配置 Waybar 模块脚本（{command}），无需修改。",
        "waybar_would_install": "[演练] 将在 {path} 写入可执行的 Waybar 模块脚本",
        "waybar_would_replace": "[演练] 将备份并替换 {path} 中的 Waybar 模块脚本",
        "waybar_would_uninstall": "[演练] 将备份并移除由 tokens 管理的 Waybar 模块脚本 {path}",
        "waybar_uninstalled": "已移除由 tokens 管理的 Waybar 模块脚本 {path}",
        "waybar_uninstall_missing": "无需卸载：Waybar 模块脚本不存在（{path}）。",
        "waybar_uninstall_external": "已跳过卸载：{path} 不是由 tokens 管理的脚本。",
        "waybar_refuse_external": (
            "已拒绝覆盖 {path} 中现有的未托管脚本。"
            "如确认替换（会先自动备份原文件），请加 --force。"
        ),
        "status_title": "本地集成配置状态",
        "status_subtitle": "只读检测 · 不修改任何文件 · 不输出路径或密钥",
        "status_subtitle_ascii": "只读检测 - 不修改任何文件 - 不输出路径或密钥",
        "status_cat_statusbar": "状态栏与菜单",
        "status_cat_mcp": "MCP 客户端",
        "status_state_configured": "已配置",
        "status_state_available": "可配置",
        "status_state_conflict": "冲突",
        "status_state_not_detected": "未检测到",
        "status_summary": (
            "汇总：共 {total} 项 · {configured} 已配置 · "
            "{available} 可配置 · {conflict} 冲突 · {not_detected} 未检测到"
        ),
        "status_summary_ascii": (
            "汇总：共 {total} 项 - {configured} 已配置 - "
            "{available} 可配置 - {conflict} 冲突 - {not_detected} 未检测到"
        ),
        "status_forbidden_flag": (
            "参数错误：`tokens setup status` 为只读命令，不能与 {flag} 同时使用"
        ),
        "status_only_flag": (
            "参数错误：{flag} 仅支持与 `tokens setup status` 或 `tokens setup list` 同时使用"
        ),
        "status_next_steps": "下一步建议：",
        "status_all_configured": "所有已检测集成均已就绪。",
        "status_hint_available": "  {cmd}（演练：{dry_run_cmd}）",
        "status_hint_conflict": "  {cmd}（先检查差异，确认后加 --force 覆盖）",
        "status_strict_failed": (
            "严格检查未通过：检测到 {conflict} 项冲突。"
        ),
        "status_export_mutex": (
            "参数错误：--export-script 不能与 {flag} 同时使用"
        ),
        "status_export_invalid_shell": (
            "参数错误：--export-script 不支持的 Shell：{shell}（仅支持 bash 或 powershell）"
        ),
        "export_header_title": "可移植的 tokens dotfiles 引导脚本（只读导出）",
        "export_header_scope_configured": "范围：仅包含已配置的集成",
        "export_header_scope_all": "范围：包含已配置和可配置的集成",
        "export_header_safety": "安全性：仅含集成目标名，不包含本机路径、密钥或强制覆盖。",
        "export_header_usage_bash": "运行前请先审阅：bash bootstrap-tokens.sh",
        "export_header_usage_pwsh": "运行前请先审阅：pwsh -File bootstrap-tokens.ps1",
        "export_empty": "没有需要迁移的匹配集成项。",
        "export_conflicts_heading": "已跳过的冲突项（请先手动核查，绝不自动覆盖）：",
        "export_conflict_item": "冲突：tokens setup {target} --dry-run",
        "status_export_uninstall_mutex": (
            "参数错误：--export-uninstall 不能与 {flag} 同时使用"
        ),
        "status_export_uninstall_invalid_shell": (
            "参数错误：--export-uninstall 不支持的 Shell：{shell}（仅支持 bash 或 powershell）"
        ),
        "export_uninstall_header_title": "安全的 tokens 回滚卸载脚本（只读导出）",
        "export_uninstall_header_scope": "范围：仅包含当前已安装且由 tokens 管理的集成",
        "export_uninstall_header_safety": "安全性：仅含集成目标名，不包含本机路径、密钥、强制参数或外部配置删除。",
        "export_uninstall_header_usage_bash": "运行前请先审阅：bash uninstall-tokens.sh",
        "export_uninstall_header_usage_pwsh": "运行前请先审阅：pwsh -File uninstall-tokens.ps1",
        "export_uninstall_empty": "没有可卸载的已安装 tokens 管理集成项。",
        "export_uninstall_conflicts_heading": "已跳过的冲突项（由外部管理，绝不自动触碰）：",
        "export_uninstall_conflict_item": "冲突：{target}（请先手动核查后再调整）",
        "doctor_title": "集成健康体检",
        "doctor_subtitle": "只读检测 · 不修改任何文件 · 不输出路径或密钥",
        "doctor_subtitle_ascii": "只读检测 - 不修改任何文件 - 不输出路径或密钥",
        "doctor_all_ok": (
            "集成健康体检：正常（共 {total} 项 · {healthy} 健康 · "
            "{not_detected} 未检测到 · PATH 中已找到 tokens）"
        ),
        "doctor_all_ok_ascii": (
            "集成健康体检：正常（共 {total} 项 - {healthy} 健康 - "
            "{not_detected} 未检测到 - PATH 中已找到 tokens）"
        ),
        "doctor_summary": (
            "汇总：共 {total} 项 · {healthy} 健康 · "
            "{warning} 告警 · {error} 错误 · {not_detected} 未检测到"
        ),
        "doctor_summary_ascii": (
            "汇总：共 {total} 项 - {healthy} 健康 - "
            "{warning} 告警 - {error} 错误 - {not_detected} 未检测到"
        ),
        "doctor_findings_heading": "发现的问题：",
        "doctor_severity_warning": "告警",
        "doctor_severity_error": "错误",
        "doctor_scope_global": "CLI",
        "doctor_fix_label": "建议修复",
        "doctor_binary_ok": "已在 PATH 中",
        "doctor_binary_missing": "未在 PATH 中找到",
        "doctor_msg_missing_binary": "未在当前 PATH 中找到 `tokens` 命令。",
        "doctor_fix_missing_binary": "请通过 pipx/brew 安装，或使用 `tokens` 的绝对路径。",
        "doctor_msg_invalid_json": "配置文件包含无效的 JSON 语法。",
        "doctor_msg_invalid_toml": "配置文件包含无效的 TOML 语法。",
        "doctor_msg_invalid_markers": "tokens 托管标记块格式异常。",
        "doctor_msg_unexpected_root": "顶层 JSON 值必须是对象（object）。",
        "doctor_msg_unexpected_container": "MCP 服务容器字段 `{container}` 必须是 JSON 对象。",
        "doctor_msg_unreadable": "配置文件无法读取（权限、编码或符号链接异常）。",
        "doctor_msg_conflict": "检测到现有的未托管或冲突配置。",
        "doctor_msg_not_executable": "托管插件脚本缺少可执行权限。",
        "doctor_fix_inspect_target": "tokens setup {target} --dry-run",
        "doctor_fix_dry_run_target": "tokens setup {target} --dry-run",
        "doctor_fix_repair_script": "tokens setup {target}",
        "doctor_fix_repair_config": "请先手动修复配置文件语法，再运行 `tokens setup {target} --dry-run`。",
        "doctor_fix_unreadable": "请检查文件权限、编码或符号链接目标后重试 `tokens setup doctor`。",
        "doctor_forbidden_flag": (
            "参数错误：`tokens setup doctor` 为只读命令，不能与 {flag} 同时使用"
        ),
        "doctor_only_flag": (
            "参数错误：{flag} 仅支持与 `tokens setup doctor` 同时使用"
        ),
        "doctor_format_mutex": (
            "参数错误：--json 与 --markdown 不能同时使用"
        ),
        "doctor_duplicate_flag": (
            "参数错误：`tokens setup doctor` 不允许重复传入 {flag}"
        ),
        "doctor_md_title": "## 集成健康体检",
        "doctor_md_status_ok": "正常",
        "doctor_md_status_warn": "正常（含告警）",
        "doctor_md_status_fail": "发现错误",
        "doctor_md_col_target": "目标",
        "doctor_md_col_severity": "级别",
        "doctor_md_col_code": "代码",
        "doctor_md_col_issue": "问题",
        "doctor_md_col_fix": "修复建议",
        "doctor_md_summary": (
            "目标总数：{total} | 健康：{healthy} | 告警：{warning} | "
            "错误：{error} | 未检测到：{not_detected} | `tokens` 命令：{binary}"
        ),
        "doctor_md_all_ok": "所有受检集成均健康。",
    },
}

_SETUP_HELP = {
    "en": {
        "description": "Configure local integrations safely and reversibly.",
        "target_help": "integration to configure",
        "status_help": "show read-only detection status for all 17 integrations",
        "doctor_help": "run read-only health diagnostics across all 17 integrations",
        "doctor_desc": (
            "Strictly read-only health checker for all 17 setup targets. "
            "Checks whether `tokens` is on PATH, detects corrupt JSON/TOML/marker "
            "syntax, unexpected config shapes, unreadable/broken symlinks, "
            "unmanaged conflicts, and missing executable bits on managed plugin "
            "scripts. Never modifies files, never reads AI CLI logs, and never "
            "outputs local paths or secrets. Exits 0 when no error-level findings "
            "are present, 1 when errors are found, and 2 on invalid arguments."
        ),
        "doctor_markdown": "print a compact GitHub Markdown diagnostic card",
        "status_desc": (
            "Strictly read-only inspector for all 17 setup targets (alias: list). "
            "Makes zero network calls and zero file writes, never prints file paths, "
            "secrets, or unrelated config entries, and classifies each target as "
            "configured, available, conflict, or not_detected. Optionally filter "
            "with --category statusbar|mcp, print copyable next steps with "
            "--fix-hints, gate on conflicts with --strict (exit 1), export a "
            "portable dotfiles bootstrap script with --export-script [bash|powershell] "
            "(optionally with --include-available), or export a safe rollback uninstall "
            "script for installed targets with --export-uninstall [bash|powershell]."
        ),
        "status_category": "filter integrations by category (statusbar or mcp)",
        "status_fix_hints": "show copyable setup/dry-run commands for available and conflict targets",
        "status_strict": "exit with status 1 if any detected target has a conflict",
        "status_export_script": "export a portable bootstrap script (bash or powershell; default: bash)",
        "status_export_uninstall": "export a safe rollback uninstall script for installed targets (bash or powershell; default: bash)",
        "status_include_available": "include available integrations when used with --export-script",
        "claude_help": "configure Claude Code statusLine to run `tokens line --stdin-session`",
        "claude_desc": (
            "Safely add or remove the tokens-managed `statusLine` entry in "
            "~/.claude/settings.json (honoring CLAUDE_CONFIG_DIR). "
            "Existing keys are preserved and a timestamped backup is created "
            "before modifying an existing file."
        ),
        "starship_help": "configure Starship [custom.tokens] prompt module",
        "starship_desc": (
            "Safely add or remove a delimited tokens-managed [custom.tokens] block in "
            "~/.config/starship.toml (honoring STARSHIP_CONFIG). "
            "Existing content outside the markers is preserved byte-for-byte, and a "
            "timestamped backup is created before modifying an existing file."
        ),
        "tmux_help": "configure tmux status-right segment running `tokens line`",
        "tmux_desc": (
            "Safely add or remove a delimited tokens-managed `set -ag status-right` block "
            "in ~/.config/tmux/tmux.conf (if present) or ~/.tmux.conf (honoring TOKENS_TMUX_CONF). "
            "Existing content outside the markers is preserved byte-for-byte, and a "
            "timestamped backup is created before modifying an existing file."
        ),
        "mcp_claude_help": "register the read-only `tokens mcp` server in Claude Code",
        "mcp_claude_desc": (
            "Safely add or remove the tokens-managed `mcpServers.tokens` entry in "
            "~/.claude.json (honoring TOKENS_CLAUDE_MCP_CONFIG first, then "
            "CLAUDE_CONFIG_DIR/.claude.json). All other top-level keys and sibling "
            "MCP servers are preserved, and a private 0600 timestamped backup is "
            "created before modifying an existing file."
        ),
        "mcp_cursor_help": "register the read-only `tokens mcp` server in Cursor",
        "mcp_cursor_desc": (
            "Safely add or remove the tokens-managed `mcpServers.tokens` entry in "
            "~/.cursor/mcp.json (honoring TOKENS_CURSOR_MCP_CONFIG). All other "
            "top-level keys and sibling MCP servers are preserved, and a private "
            "0600 timestamped backup is created before modifying an existing file."
        ),
        "mcp_codex_help": "register the read-only `tokens mcp` server in Codex CLI",
        "mcp_codex_desc": (
            "Safely add or remove a delimited tokens-managed [mcp_servers.tokens] block "
            "in ~/.codex/config.toml (honoring TOKENS_CODEX_CONFIG first, then "
            "CODEX_HOME/config.toml). Existing content outside the markers is preserved "
            "byte-for-byte, and a private 0600 timestamped backup is created before "
            "modifying an existing file."
        ),
        "mcp_gemini_help": "register the read-only `tokens mcp` server in Gemini CLI",
        "mcp_gemini_desc": (
            "Safely add or remove the tokens-managed `mcpServers.tokens` entry in "
            "~/.gemini/settings.json (honoring TOKENS_GEMINI_SETTINGS). All other "
            "top-level keys and sibling MCP servers are preserved, and a private "
            "0600 timestamped backup is created before modifying an existing file."
        ),
        "mcp_windsurf_help": "register the read-only `tokens mcp` server in Windsurf",
        "mcp_windsurf_desc": (
            "Safely add or remove the tokens-managed `mcpServers.tokens` entry in "
            "~/.codeium/windsurf/mcp_config.json (honoring TOKENS_WINDSURF_MCP_CONFIG). "
            "All other top-level keys and sibling MCP servers are preserved, and a private "
            "0600 timestamped backup is created before modifying an existing file."
        ),
        "mcp_claude_desktop_help": "register the read-only `tokens mcp` server in Claude Desktop",
        "mcp_claude_desktop_desc": (
            "Safely add or remove the tokens-managed `mcpServers.tokens` entry in "
            "Claude Desktop's claude_desktop_config.json (honoring CLAUDE_DESKTOP_CONFIG_PATH; "
            "defaults to macOS ~/Library/Application Support/Claude, Windows %APPDATA%/Claude, "
            "or Linux $XDG_CONFIG_HOME/Claude). All other top-level keys and sibling MCP "
            "servers are preserved, and a private 0600 timestamped backup is created before "
            "modifying an existing file."
        ),
        "mcp_opencode_help": "register the read-only `tokens mcp` server in OpenCode",
        "mcp_opencode_desc": (
            "Safely add or remove the tokens-managed `mcp.tokens` entry "
            "(`{\"type\": \"local\", \"command\": [cmd, \"mcp\"], \"enabled\": true}`) in "
            "opencode.json (honoring OPENCODE_CONFIG_PATH first, then "
            "OPENCODE_CONFIG_DIR/opencode.json, falling back to "
            "$XDG_CONFIG_HOME/opencode/opencode.json). All other top-level keys and sibling "
            "MCP entries are preserved, and a private 0600 timestamped backup is created "
            "before modifying an existing file."
        ),
        "mcp_cline_help": "register the read-only `tokens mcp` server in Cline (VS Code)",
        "mcp_cline_desc": (
            "Safely add or remove the tokens-managed `mcpServers.tokens` entry in "
            "Cline's cline_mcp_settings.json (honoring CLINE_MCP_SETTINGS_PATH; defaults "
            "to VS Code globalStorage/saoudrizwan.claude-dev/settings/cline_mcp_settings.json). "
            "All other top-level keys and sibling MCP servers are preserved, and a private "
            "0600 timestamped backup is created before modifying an existing file."
        ),
        "mcp_roo_help": "register the read-only `tokens mcp` server in Roo Code (VS Code)",
        "mcp_roo_desc": (
            "Safely add or remove the tokens-managed `mcpServers.tokens` entry in "
            "Roo Code's mcp_settings.json (honoring ROO_MCP_SETTINGS_PATH; defaults to "
            "VS Code globalStorage/rooveterinaryinc.roo-cline/settings/mcp_settings.json). "
            "All other top-level keys and sibling MCP servers are preserved, and a private "
            "0600 timestamped backup is created before modifying an existing file."
        ),
        "mcp_antigravity_help": "register the read-only `tokens mcp` server in Google Antigravity",
        "mcp_antigravity_desc": (
            "Safely add or remove the tokens-managed `mcpServers.tokens` entry in "
            "~/.gemini/config/mcp_config.json (honoring TOKENS_ANTIGRAVITY_MCP_CONFIG). "
            "All other top-level keys and sibling MCP servers are preserved, and a private "
            "0600 timestamped backup is created before modifying an existing file."
        ),
        "swiftbar_help": "install a managed SwiftBar/xbar menu bar plugin (`tokens.5m.sh`)",
        "swiftbar_desc": (
            "Safely install or remove an executable tokens-managed SwiftBar plugin "
            "script `tokens.5m.sh` in ~/Library/Application Support/SwiftBar/Plugins "
            "(honoring TOKENS_SWIFTBAR_DIR, with fallback to ~/Library/Application "
            "Support/xbar/plugins when it exists and the SwiftBar folder does not). "
            "Existing unmanaged scripts are never overwritten without --force, and "
            "a private 0600 timestamped backup is created before replacing or removing "
            "an existing file."
        ),
        "raycast_help": "install a managed Raycast Script Command (`tokens-summary.sh`)",
        "raycast_desc": (
            "Safely install or remove an executable tokens-managed Raycast inline "
            "Script Command `tokens-summary.sh` in ~/.config/tokens/raycast "
            "(honoring TOKENS_RAYCAST_DIR). Existing unmanaged scripts are never "
            "overwritten without --force, and a private 0600 timestamped backup is "
            "created before replacing or removing an existing file."
        ),
        "sketchybar_help": "install a managed SketchyBar plugin (`tokens.sh`)",
        "sketchybar_desc": (
            "Safely install or remove an executable tokens-managed SketchyBar plugin "
            "script `tokens.sh` in ~/.config/sketchybar/plugins (honoring "
            "TOKENS_SKETCHYBAR_DIR, then XDG_CONFIG_HOME/sketchybar/plugins). Existing "
            "unmanaged scripts are never overwritten without --force, and a private 0600 "
            "timestamped backup is created before replacing or removing an existing file."
        ),
        "waybar_help": "install a managed Waybar JSON module script (`tokens-waybar.sh`)",
        "waybar_desc": (
            "Safely install or remove an executable tokens-managed Waybar custom module "
            "script `tokens-waybar.sh` in ~/.config/waybar/scripts (honoring "
            "TOKENS_WAYBAR_DIR, then XDG_CONFIG_HOME/waybar/scripts). Outputs valid "
            "Waybar JSON with safe escaping and prints a copyable config.jsonc snippet. "
            "Existing unmanaged scripts are never overwritten without --force, and a "
            "private 0600 timestamped backup is created before replacing or removing."
        ),
        "help": "show this help message and exit",
        "lang": "output language (en or zh)",
        "dry_run": "show planned action and diff without modifying any file",
        "uninstall": "remove only a tokens-managed entry or block (with backup)",
        "force": "back up and replace/override an existing unmanaged configuration",
        "print_snippet": "print the integration snippet to stdout without modifying any file",
        "command": "command for statusLine (default: tokens line --stdin-session)",
        "line_command": "command to run (default: tokens line)",
        "mcp_command": "executable for MCP server (default: tokens)",
        "json": "print machine-readable JSON",
        "ex_setup": (
            "Examples:\n"
            "  tokens setup status\n"
            "  tokens setup status --json\n"
            "  tokens setup doctor\n"
            "  tokens setup doctor --json\n"
            "  tokens setup doctor --markdown\n"
            "  tokens setup claude-statusline --dry-run\n"
            "  tokens setup starship --dry-run\n"
            "  tokens setup tmux --dry-run\n"
            "  tokens setup mcp-claude --dry-run\n"
            "  tokens setup mcp-cursor --dry-run\n"
            "  tokens setup mcp-codex --dry-run\n"
            "  tokens setup mcp-gemini --dry-run\n"
            "  tokens setup mcp-windsurf --dry-run\n"
            "  tokens setup mcp-claude-desktop --dry-run\n"
            "  tokens setup mcp-opencode --dry-run\n"
            "  tokens setup mcp-cline --dry-run\n"
            "  tokens setup mcp-roo --dry-run\n"
            "  tokens setup mcp-antigravity --dry-run\n"
            "  tokens setup swiftbar --dry-run\n"
            "  tokens setup raycast --dry-run\n"
            "  tokens setup sketchybar --dry-run\n"
            "  tokens setup waybar --dry-run"
        ),
        "ex_status": (
            "Examples:\n"
            "  tokens setup status\n"
            "  tokens setup list\n"
            "  tokens setup status --category mcp\n"
            "  tokens setup status --fix-hints\n"
            "  tokens setup status --strict\n"
            "  tokens setup status --export-script\n"
            "  tokens setup status --export-script powershell --include-available\n"
            "  tokens setup status --export-uninstall\n"
            "  tokens setup status --export-uninstall powershell\n"
            "  tokens setup status --json\n"
            "  tokens setup status --lang zh"
        ),
        "ex_doctor": (
            "Examples:\n"
            "  tokens setup doctor\n"
            "  tokens setup doctor --json\n"
            "  tokens setup doctor --markdown\n"
            "  tokens setup doctor --lang zh"
        ),
        "ex_claude": (
            "Examples:\n"
            "  tokens setup claude-statusline --dry-run\n"
            "  tokens setup claude-statusline\n"
            "  tokens setup claude-statusline --uninstall"
        ),
        "ex_starship": (
            "Examples:\n"
            "  tokens setup starship --print\n"
            "  tokens setup starship --dry-run\n"
            "  tokens setup starship\n"
            "  tokens setup starship --uninstall"
        ),
        "ex_tmux": (
            "Examples:\n"
            "  tokens setup tmux --print\n"
            "  tokens setup tmux --dry-run\n"
            "  tokens setup tmux\n"
            "  tokens setup tmux --uninstall"
        ),
        "ex_mcp_claude": (
            "Examples:\n"
            "  tokens setup mcp-claude --print\n"
            "  tokens setup mcp-claude --dry-run\n"
            "  tokens setup mcp-claude\n"
            "  tokens setup mcp-claude --uninstall"
        ),
        "ex_mcp_cursor": (
            "Examples:\n"
            "  tokens setup mcp-cursor --print\n"
            "  tokens setup mcp-cursor --dry-run\n"
            "  tokens setup mcp-cursor\n"
            "  tokens setup mcp-cursor --uninstall"
        ),
        "ex_swiftbar": (
            "Examples:\n"
            "  tokens setup swiftbar --print\n"
            "  tokens setup swiftbar --dry-run\n"
            "  tokens setup swiftbar\n"
            "  tokens setup swiftbar --uninstall"
        ),
        "ex_raycast": (
            "Examples:\n"
            "  tokens setup raycast --print\n"
            "  tokens setup raycast --dry-run\n"
            "  tokens setup raycast\n"
            "  tokens setup raycast --uninstall"
        ),
        "ex_mcp_codex": (
            "Examples:\n"
            "  tokens setup mcp-codex --print\n"
            "  tokens setup mcp-codex --dry-run\n"
            "  tokens setup mcp-codex\n"
            "  tokens setup mcp-codex --uninstall"
        ),
        "ex_mcp_gemini": (
            "Examples:\n"
            "  tokens setup mcp-gemini --print\n"
            "  tokens setup mcp-gemini --dry-run\n"
            "  tokens setup mcp-gemini\n"
            "  tokens setup mcp-gemini --uninstall"
        ),
        "ex_mcp_windsurf": (
            "Examples:\n"
            "  tokens setup mcp-windsurf --print\n"
            "  tokens setup mcp-windsurf --dry-run\n"
            "  tokens setup mcp-windsurf\n"
            "  tokens setup mcp-windsurf --uninstall"
        ),
        "ex_mcp_claude_desktop": (
            "Examples:\n"
            "  tokens setup mcp-claude-desktop --print\n"
            "  tokens setup mcp-claude-desktop --dry-run\n"
            "  tokens setup mcp-claude-desktop\n"
            "  tokens setup mcp-claude-desktop --uninstall"
        ),
        "ex_mcp_opencode": (
            "Examples:\n"
            "  tokens setup mcp-opencode --print\n"
            "  tokens setup mcp-opencode --dry-run\n"
            "  tokens setup mcp-opencode\n"
            "  tokens setup mcp-opencode --uninstall"
        ),
        "ex_mcp_cline": (
            "Examples:\n"
            "  tokens setup mcp-cline --print\n"
            "  tokens setup mcp-cline --dry-run\n"
            "  tokens setup mcp-cline\n"
            "  tokens setup mcp-cline --uninstall"
        ),
        "ex_mcp_roo": (
            "Examples:\n"
            "  tokens setup mcp-roo --print\n"
            "  tokens setup mcp-roo --dry-run\n"
            "  tokens setup mcp-roo\n"
            "  tokens setup mcp-roo --uninstall"
        ),
        "ex_mcp_antigravity": (
            "Examples:\n"
            "  tokens setup mcp-antigravity --print\n"
            "  tokens setup mcp-antigravity --dry-run\n"
            "  tokens setup mcp-antigravity\n"
            "  tokens setup mcp-antigravity --uninstall"
        ),
        "ex_sketchybar": (
            "Examples:\n"
            "  tokens setup sketchybar --print\n"
            "  tokens setup sketchybar --dry-run\n"
            "  tokens setup sketchybar\n"
            "  tokens setup sketchybar --uninstall"
        ),
        "ex_waybar": (
            "Examples:\n"
            "  tokens setup waybar --print\n"
            "  tokens setup waybar --dry-run\n"
            "  tokens setup waybar\n"
            "  tokens setup waybar --uninstall"
        ),
    },
    "zh": {
        "description": "安全、可逆地配置本地集成。",
        "target_help": "要配置的集成目标",
        "status_help": "只读检测全部 17 项集成的配置状态",
        "doctor_help": "对全部 17 项集成执行只读健康体检",
        "doctor_desc": (
            "严格只读的集成健康体检命令，覆盖全部 17 个受支持目标。"
            "检查 `tokens` 是否位于 PATH、检测损坏的 JSON/TOML/标记块语法、"
            "异常配置根结构、不可读文件或失效符号链接、未托管冲突配置以及"
            "托管插件脚本缺失可执行位。绝不修改文件、绝不读取 AI 对话日志、"
            "绝不输出本地路径或密钥。无错误级问题时退出码 0，有错误时 1，参数非法时 2。"
        ),
        "doctor_markdown": "输出紧凑的 GitHub Markdown 诊断卡片",
        "status_desc": (
            "严格只读的集成状态检测命令（别名：list）。不发起任何网络请求、不写入任何文件、"
            "不输出文件路径、密钥或无关配置项，并将全部 17 个目标归类为 "
            "configured、available、conflict 或 not_detected。支持可选 --category statusbar|mcp 筛选、"
            "--fix-hints 输出可复制修复建议、--strict 冲突门禁（有冲突时退出码 1），"
            "--export-script [bash|powershell] 导出可移植的 dotfiles 引导脚本（可联动 --include-available），"
            "或 --export-uninstall [bash|powershell] 导出已安装目标的安全回滚卸载脚本。"
        ),
        "status_category": "按分类筛选集成（statusbar 或 mcp）",
        "status_fix_hints": "输出可复制的配置或演练命令建议（仅针对可配置与冲突项）",
        "status_strict": "若筛选范围内存在任意冲突项则返回退出码 1",
        "status_export_script": "导出可移植的一键引导脚本（bash 或 powershell；默认：bash）",
        "status_export_uninstall": "导出已安装目标的安全回滚卸载脚本（bash 或 powershell；默认：bash）",
        "status_include_available": "与 --export-script 联动时同时包含可配置的集成",
        "claude_help": "配置 Claude Code statusLine 以运行 `tokens line --stdin-session`",
        "claude_desc": (
            "安全地向 ~/.claude/settings.json 添加或移除由 tokens 管理的 `statusLine` 配置"
            "（遵循 CLAUDE_CONFIG_DIR）。修改现有文件前会先创建带时间戳的备份，"
            "并完整保留其他所有字段。"
        ),
        "starship_help": "配置 Starship [custom.tokens] 提示符模块",
        "starship_desc": (
            "安全地向 ~/.config/starship.toml 添加或移除由 tokens 标记界定的 [custom.tokens] 配置块"
            "（遵循 STARSHIP_CONFIG）。标记之外的所有内容按字节原样保留，"
            "修改现有文件前会先创建带时间戳的备份。"
        ),
        "tmux_help": "配置运行 `tokens line` 的 tmux status-right 片段",
        "tmux_desc": (
            "安全地向 ~/.config/tmux/tmux.conf（存在时）或 ~/.tmux.conf 添加或移除由 tokens 标记界定的 "
            "`set -ag status-right` 配置块（遵循 TOKENS_TMUX_CONF）。标记之外的所有内容按字节原样保留，"
            "修改现有文件前会先创建带时间戳的备份。"
        ),
        "mcp_claude_help": "在 Claude Code 中注册只读 `tokens mcp` 服务",
        "mcp_claude_desc": (
            "安全地向 ~/.claude.json 添加或移除由 tokens 管理的 `mcpServers.tokens` 条目"
            "（优先遵循 TOKENS_CLAUDE_MCP_CONFIG，其次 CLAUDE_CONFIG_DIR/.claude.json）。"
            "完整保留所有其他顶层键及兄弟 MCP 服务；修改现有文件前会先创建 0600 私有权限的时间戳备份。"
        ),
        "mcp_cursor_help": "在 Cursor 中注册只读 `tokens mcp` 服务",
        "mcp_cursor_desc": (
            "安全地向 ~/.cursor/mcp.json 添加或移除由 tokens 管理的 `mcpServers.tokens` 条目"
            "（遵循 TOKENS_CURSOR_MCP_CONFIG）。完整保留所有其他顶层键及兄弟 MCP 服务；"
            "修改现有文件前会先创建 0600 私有权限的时间戳备份。"
        ),
        "mcp_codex_help": "在 Codex CLI 中注册只读 `tokens mcp` 服务",
        "mcp_codex_desc": (
            "安全地向 ~/.codex/config.toml 添加或移除由 tokens 标记界定的 [mcp_servers.tokens] 配置块"
            "（优先遵循 TOKENS_CODEX_CONFIG，其次 CODEX_HOME/config.toml）。"
            "标记之外的所有内容按字节原样保留，修改现有文件前会先创建 0600 私有权限的时间戳备份。"
        ),
        "mcp_gemini_help": "在 Gemini CLI 中注册只读 `tokens mcp` 服务",
        "mcp_gemini_desc": (
            "安全地向 ~/.gemini/settings.json 添加或移除由 tokens 管理的 `mcpServers.tokens` 条目"
            "（遵循 TOKENS_GEMINI_SETTINGS）。完整保留所有其他顶层键及兄弟 MCP 服务；"
            "修改现有文件前会先创建 0600 私有权限的时间戳备份。"
        ),
        "mcp_windsurf_help": "在 Windsurf 中注册只读 `tokens mcp` 服务",
        "mcp_windsurf_desc": (
            "安全地向 ~/.codeium/windsurf/mcp_config.json 添加或移除由 tokens 管理的 `mcpServers.tokens` 条目"
            "（遵循 TOKENS_WINDSURF_MCP_CONFIG）。完整保留所有其他顶层键及兄弟 MCP 服务；"
            "修改现有文件前会先创建 0600 私有权限的时间戳备份。"
        ),
        "mcp_claude_desktop_help": "在 Claude Desktop 中注册只读 `tokens mcp` 服务",
        "mcp_claude_desktop_desc": (
            "安全地向 Claude Desktop 的 claude_desktop_config.json 添加或移除由 tokens 管理的 "
            "`mcpServers.tokens` 条目（遵循 CLAUDE_DESKTOP_CONFIG_PATH；默认 macOS "
            "~/Library/Application Support/Claude、Windows %APPDATA%/Claude、"
            "Linux $XDG_CONFIG_HOME/Claude）。完整保留所有其他顶层键及兄弟 MCP 服务；"
            "修改现有文件前会先创建 0600 私有权限的时间戳备份。"
        ),
        "mcp_opencode_help": "在 OpenCode 中注册只读 `tokens mcp` 服务",
        "mcp_opencode_desc": (
            "安全地向 opencode.json 添加或移除由 tokens 管理的 `mcp.tokens` 条目"
            "（`{\"type\": \"local\", \"command\": [cmd, \"mcp\"], \"enabled\": true}`；"
            "优先遵循 OPENCODE_CONFIG_PATH，其次 OPENCODE_CONFIG_DIR/opencode.json，"
            "回退到 $XDG_CONFIG_HOME/opencode/opencode.json）。完整保留所有其他顶层键及兄弟 MCP 条目；"
            "修改现有文件前会先创建 0600 私有权限的时间戳备份。"
        ),
        "mcp_cline_help": "在 Cline（VS Code 扩展）中注册只读 `tokens mcp` 服务",
        "mcp_cline_desc": (
            "安全地向 Cline 的 cline_mcp_settings.json 添加或移除由 tokens 管理的 `mcpServers.tokens` 条目"
            "（遵循 CLINE_MCP_SETTINGS_PATH；默认 VS Code "
            "globalStorage/saoudrizwan.claude-dev/settings/cline_mcp_settings.json）。"
            "完整保留所有其他顶层键及兄弟 MCP 服务；修改现有文件前会先创建 0600 私有权限的时间戳备份。"
        ),
        "mcp_roo_help": "在 Roo Code（VS Code 扩展）中注册只读 `tokens mcp` 服务",
        "mcp_roo_desc": (
            "安全地向 Roo Code 的 mcp_settings.json 添加或移除由 tokens 管理的 `mcpServers.tokens` 条目"
            "（遵循 ROO_MCP_SETTINGS_PATH；默认 VS Code "
            "globalStorage/rooveterinaryinc.roo-cline/settings/mcp_settings.json）。"
            "完整保留所有其他顶层键及兄弟 MCP 服务；修改现有文件前会先创建 0600 私有权限的时间戳备份。"
        ),
        "mcp_antigravity_help": "在 Google Antigravity 中注册只读 `tokens mcp` 服务",
        "mcp_antigravity_desc": (
            "安全地向 ~/.gemini/config/mcp_config.json 添加或移除由 tokens 管理的 `mcpServers.tokens` 条目"
            "（遵循 TOKENS_ANTIGRAVITY_MCP_CONFIG）。完整保留所有其他顶层键及兄弟 MCP 服务；"
            "修改现有文件前会先创建 0600 私有权限的时间戳备份。"
        ),
        "swiftbar_help": "安装由 tokens 管理的 SwiftBar/xbar 菜单栏插件（`tokens.5m.sh`）",
        "swiftbar_desc": (
            "安全地在 ~/Library/Application Support/SwiftBar/Plugins 安装或移除可执行的 "
            "tokens 托管 SwiftBar 插件脚本 `tokens.5m.sh`（遵循 TOKENS_SWIFTBAR_DIR；"
            "若 SwiftBar 目录不存在且存在 ~/Library/Application Support/xbar/plugins "
            "则自动回退到 xbar 目录）。未托管脚本在未加 --force 时绝不会被覆盖；"
            "替换或移除现有文件前会先创建 0600 私有权限的时间戳备份。"
        ),
        "raycast_help": "安装由 tokens 管理的 Raycast Script Command（`tokens-summary.sh`）",
        "raycast_desc": (
            "安全地在 ~/.config/tokens/raycast 安装或移除可执行的 tokens 托管 Raycast "
            "inline Script Command 脚本 `tokens-summary.sh`（遵循 TOKENS_RAYCAST_DIR）。"
            "未托管脚本在未加 --force 时绝不会被覆盖；替换或移除现有文件前会先创建 "
            "0600 私有权限的时间戳备份。"
        ),
        "sketchybar_help": "安装由 tokens 管理的 SketchyBar 插件脚本（`tokens.sh`）",
        "sketchybar_desc": (
            "安全地在 ~/.config/sketchybar/plugins 安装或移除可执行的 tokens 托管 "
            "SketchyBar 插件脚本 `tokens.sh`（优先遵循 TOKENS_SKETCHYBAR_DIR，其次 "
            "XDG_CONFIG_HOME/sketchybar/plugins）。未托管脚本在未加 --force 时绝不会被覆盖；"
            "替换或移除现有文件前会先创建 0600 私有权限的时间戳备份。"
        ),
        "waybar_help": "安装由 tokens 管理的 Waybar JSON 模块脚本（`tokens-waybar.sh`）",
        "waybar_desc": (
            "安全地在 ~/.config/waybar/scripts 安装或移除可执行的 tokens 托管 Waybar "
            "自定义模块脚本 `tokens-waybar.sh`（优先遵循 TOKENS_WAYBAR_DIR，其次 "
            "XDG_CONFIG_HOME/waybar/scripts）。安全转义输出合法 Waybar JSON 并打印可复制的 "
            "config.jsonc 片段。未托管脚本在未加 --force 时绝不会被覆盖；替换或移除前先创建 0600 备份。"
        ),
        "help": "显示此帮助信息并退出",
        "lang": "输出语言（en 或 zh）",
        "dry_run": "演练模式：显示计划动作与差异，不修改任何文件",
        "uninstall": "仅移除由 tokens 管理的配置或标记块（会先备份）",
        "force": "备份并替换/覆盖现有的未托管配置",
        "print_snippet": "仅将配置片段输出到 stdout，不修改任何文件",
        "command": "statusLine 执行命令（默认：tokens line --stdin-session）",
        "line_command": "要执行的命令（默认：tokens line）",
        "mcp_command": "MCP 服务可执行命令（默认：tokens）",
        "json": "输出机器可读 JSON",
        "ex_setup": (
            "示例：\n"
            "  tokens setup status\n"
            "  tokens setup status --json\n"
            "  tokens setup doctor\n"
            "  tokens setup doctor --json\n"
            "  tokens setup doctor --markdown\n"
            "  tokens setup claude-statusline --dry-run\n"
            "  tokens setup starship --dry-run\n"
            "  tokens setup tmux --dry-run\n"
            "  tokens setup mcp-claude --dry-run\n"
            "  tokens setup mcp-cursor --dry-run\n"
            "  tokens setup mcp-codex --dry-run\n"
            "  tokens setup mcp-gemini --dry-run\n"
            "  tokens setup mcp-windsurf --dry-run\n"
            "  tokens setup mcp-claude-desktop --dry-run\n"
            "  tokens setup mcp-opencode --dry-run\n"
            "  tokens setup mcp-cline --dry-run\n"
            "  tokens setup mcp-roo --dry-run\n"
            "  tokens setup mcp-antigravity --dry-run\n"
            "  tokens setup swiftbar --dry-run\n"
            "  tokens setup raycast --dry-run\n"
            "  tokens setup sketchybar --dry-run\n"
            "  tokens setup waybar --dry-run"
        ),
        "ex_status": (
            "示例：\n"
            "  tokens setup status\n"
            "  tokens setup list\n"
            "  tokens setup status --category mcp\n"
            "  tokens setup status --fix-hints\n"
            "  tokens setup status --strict\n"
            "  tokens setup status --export-script\n"
            "  tokens setup status --export-script powershell --include-available\n"
            "  tokens setup status --export-uninstall\n"
            "  tokens setup status --export-uninstall powershell\n"
            "  tokens setup status --json\n"
            "  tokens setup status --lang zh"
        ),
        "ex_doctor": (
            "示例：\n"
            "  tokens setup doctor\n"
            "  tokens setup doctor --json\n"
            "  tokens setup doctor --markdown\n"
            "  tokens setup doctor --lang zh"
        ),
        "ex_claude": (
            "示例：\n"
            "  tokens setup claude-statusline --dry-run\n"
            "  tokens setup claude-statusline\n"
            "  tokens setup claude-statusline --uninstall"
        ),
        "ex_starship": (
            "示例：\n"
            "  tokens setup starship --print\n"
            "  tokens setup starship --dry-run\n"
            "  tokens setup starship\n"
            "  tokens setup starship --uninstall"
        ),
        "ex_tmux": (
            "示例：\n"
            "  tokens setup tmux --print\n"
            "  tokens setup tmux --dry-run\n"
            "  tokens setup tmux\n"
            "  tokens setup tmux --uninstall"
        ),
        "ex_mcp_claude": (
            "示例：\n"
            "  tokens setup mcp-claude --print\n"
            "  tokens setup mcp-claude --dry-run\n"
            "  tokens setup mcp-claude\n"
            "  tokens setup mcp-claude --uninstall"
        ),
        "ex_mcp_cursor": (
            "示例：\n"
            "  tokens setup mcp-cursor --print\n"
            "  tokens setup mcp-cursor --dry-run\n"
            "  tokens setup mcp-cursor\n"
            "  tokens setup mcp-cursor --uninstall"
        ),
        "ex_swiftbar": (
            "示例：\n"
            "  tokens setup swiftbar --print\n"
            "  tokens setup swiftbar --dry-run\n"
            "  tokens setup swiftbar\n"
            "  tokens setup swiftbar --uninstall"
        ),
        "ex_raycast": (
            "示例：\n"
            "  tokens setup raycast --print\n"
            "  tokens setup raycast --dry-run\n"
            "  tokens setup raycast\n"
            "  tokens setup raycast --uninstall"
        ),
        "ex_mcp_codex": (
            "示例：\n"
            "  tokens setup mcp-codex --print\n"
            "  tokens setup mcp-codex --dry-run\n"
            "  tokens setup mcp-codex\n"
            "  tokens setup mcp-codex --uninstall"
        ),
        "ex_mcp_gemini": (
            "示例：\n"
            "  tokens setup mcp-gemini --print\n"
            "  tokens setup mcp-gemini --dry-run\n"
            "  tokens setup mcp-gemini\n"
            "  tokens setup mcp-gemini --uninstall"
        ),
        "ex_mcp_windsurf": (
            "示例：\n"
            "  tokens setup mcp-windsurf --print\n"
            "  tokens setup mcp-windsurf --dry-run\n"
            "  tokens setup mcp-windsurf\n"
            "  tokens setup mcp-windsurf --uninstall"
        ),
        "ex_mcp_claude_desktop": (
            "示例：\n"
            "  tokens setup mcp-claude-desktop --print\n"
            "  tokens setup mcp-claude-desktop --dry-run\n"
            "  tokens setup mcp-claude-desktop\n"
            "  tokens setup mcp-claude-desktop --uninstall"
        ),
        "ex_mcp_opencode": (
            "示例：\n"
            "  tokens setup mcp-opencode --print\n"
            "  tokens setup mcp-opencode --dry-run\n"
            "  tokens setup mcp-opencode\n"
            "  tokens setup mcp-opencode --uninstall"
        ),
        "ex_mcp_cline": (
            "示例：\n"
            "  tokens setup mcp-cline --print\n"
            "  tokens setup mcp-cline --dry-run\n"
            "  tokens setup mcp-cline\n"
            "  tokens setup mcp-cline --uninstall"
        ),
        "ex_mcp_roo": (
            "示例：\n"
            "  tokens setup mcp-roo --print\n"
            "  tokens setup mcp-roo --dry-run\n"
            "  tokens setup mcp-roo\n"
            "  tokens setup mcp-roo --uninstall"
        ),
        "ex_mcp_antigravity": (
            "示例：\n"
            "  tokens setup mcp-antigravity --print\n"
            "  tokens setup mcp-antigravity --dry-run\n"
            "  tokens setup mcp-antigravity\n"
            "  tokens setup mcp-antigravity --uninstall"
        ),
        "ex_sketchybar": (
            "示例：\n"
            "  tokens setup sketchybar --print\n"
            "  tokens setup sketchybar --dry-run\n"
            "  tokens setup sketchybar\n"
            "  tokens setup sketchybar --uninstall"
        ),
        "ex_waybar": (
            "示例：\n"
            "  tokens setup waybar --print\n"
            "  tokens setup waybar --dry-run\n"
            "  tokens setup waybar\n"
            "  tokens setup waybar --uninstall"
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


def starship_config_path():
    """Return the Starship config path, honoring ``STARSHIP_CONFIG``."""
    override = os.environ.get("STARSHIP_CONFIG", "").strip()
    if override:
        return os.path.expanduser(override)
    return os.path.join(os.path.expanduser("~"), ".config", "starship.toml")


def tmux_config_path():
    """Return the tmux config path, honoring ``TOKENS_TMUX_CONF`` and XDG fallback."""
    override = os.environ.get("TOKENS_TMUX_CONF", "").strip()
    if override:
        return os.path.expanduser(override)
    xdg_path = os.path.join(os.path.expanduser("~"), ".config", "tmux", "tmux.conf")
    if os.path.lexists(xdg_path):
        return xdg_path
    return os.path.join(os.path.expanduser("~"), ".tmux.conf")


def claude_mcp_config_path():
    """Return the Claude Code user-scope MCP config path.

    Honors ``TOKENS_CLAUDE_MCP_CONFIG`` first, then ``CLAUDE_CONFIG_DIR``
    (``<CLAUDE_CONFIG_DIR>/.claude.json``), falling back to ``~/.claude.json``.
    """
    override = os.environ.get("TOKENS_CLAUDE_MCP_CONFIG", "").strip()
    if override:
        return os.path.expanduser(override)
    cfg_dir = os.environ.get("CLAUDE_CONFIG_DIR", "").strip()
    if cfg_dir:
        return os.path.join(os.path.expanduser(cfg_dir), ".claude.json")
    return os.path.join(os.path.expanduser("~"), ".claude.json")


def cursor_mcp_config_path():
    """Return the Cursor MCP config path, honoring ``TOKENS_CURSOR_MCP_CONFIG``."""
    override = os.environ.get("TOKENS_CURSOR_MCP_CONFIG", "").strip()
    if override:
        return os.path.expanduser(override)
    return os.path.join(os.path.expanduser("~"), ".cursor", "mcp.json")


def codex_mcp_config_path():
    """Return the Codex CLI config.toml path.

    Honors ``TOKENS_CODEX_CONFIG`` first, then ``CODEX_HOME/config.toml``,
    falling back to ``~/.codex/config.toml``.
    """
    override = os.environ.get("TOKENS_CODEX_CONFIG", "").strip()
    if override:
        return os.path.expanduser(override)
    codex_home = os.environ.get("CODEX_HOME", "").strip()
    if codex_home:
        return os.path.join(os.path.expanduser(codex_home), "config.toml")
    return os.path.join(os.path.expanduser("~"), ".codex", "config.toml")


def gemini_settings_path():
    """Return the Gemini CLI settings.json path, honoring ``TOKENS_GEMINI_SETTINGS``."""
    override = os.environ.get("TOKENS_GEMINI_SETTINGS", "").strip()
    if override:
        return os.path.expanduser(override)
    return os.path.join(os.path.expanduser("~"), ".gemini", "settings.json")


def windsurf_mcp_config_path():
    """Return the Windsurf MCP config path, honoring ``TOKENS_WINDSURF_MCP_CONFIG``."""
    override = os.environ.get("TOKENS_WINDSURF_MCP_CONFIG", "").strip()
    if override:
        return os.path.expanduser(override)
    return os.path.join(os.path.expanduser("~"), ".codeium", "windsurf", "mcp_config.json")


def _platform_config_root():
    """Return the OS-standard per-user application config root directory."""
    home = os.path.expanduser("~")
    if sys.platform.startswith("win") or os.name == "nt":
        appdata = os.environ.get("APPDATA", "").strip()
        if appdata:
            return os.path.expanduser(appdata)
        return os.path.join(home, "AppData", "Roaming")
    if sys.platform == "darwin":
        return os.path.join(home, "Library", "Application Support")
    return _xdg_config_home()


def claude_desktop_mcp_config_path():
    """Return the Claude Desktop MCP config path.

    Honors ``CLAUDE_DESKTOP_CONFIG_PATH`` first. Otherwise uses:
    - macOS: ``~/Library/Application Support/Claude/claude_desktop_config.json``
    - Windows: ``%APPDATA%/Claude/claude_desktop_config.json``
      (fallback ``~/AppData/Roaming/Claude/claude_desktop_config.json``)
    - Linux: ``$XDG_CONFIG_HOME/Claude/claude_desktop_config.json``
      (fallback ``~/.config/Claude/claude_desktop_config.json``)
    """
    override = os.environ.get("CLAUDE_DESKTOP_CONFIG_PATH", "").strip()
    if override:
        return os.path.expanduser(override)
    return os.path.join(_platform_config_root(), "Claude", "claude_desktop_config.json")


def opencode_mcp_config_path():
    """Return the OpenCode config.json path.

    Honors ``OPENCODE_CONFIG_PATH`` first, then ``OPENCODE_CONFIG_DIR``
    (``<OPENCODE_CONFIG_DIR>/opencode.json``), falling back to
    ``$XDG_CONFIG_HOME/opencode/opencode.json`` (or
    ``~/.config/opencode/opencode.json``).
    """
    override = os.environ.get("OPENCODE_CONFIG_PATH", "").strip()
    if override:
        return os.path.expanduser(override)
    cfg_dir = os.environ.get("OPENCODE_CONFIG_DIR", "").strip()
    if cfg_dir:
        return os.path.join(os.path.expanduser(cfg_dir), "opencode.json")
    return os.path.join(_xdg_config_home(), "opencode", "opencode.json")


def cline_mcp_config_path():
    """Return the Cline VS Code extension MCP settings path.

    Honors ``CLINE_MCP_SETTINGS_PATH`` first; otherwise resolves under the
    OS-standard VS Code ``globalStorage`` directory:
    ``<config_root>/Code/User/globalStorage/saoudrizwan.claude-dev/settings/cline_mcp_settings.json``.
    """
    override = os.environ.get("CLINE_MCP_SETTINGS_PATH", "").strip()
    if override:
        return os.path.expanduser(override)
    return os.path.join(
        _platform_config_root(),
        "Code",
        "User",
        "globalStorage",
        "saoudrizwan.claude-dev",
        "settings",
        "cline_mcp_settings.json",
    )


def roo_mcp_config_path():
    """Return the Roo Code VS Code extension MCP settings path.

    Honors ``ROO_MCP_SETTINGS_PATH`` first; otherwise resolves under the
    OS-standard VS Code ``globalStorage`` directory:
    ``<config_root>/Code/User/globalStorage/rooveterinaryinc.roo-cline/settings/mcp_settings.json``.
    """
    override = os.environ.get("ROO_MCP_SETTINGS_PATH", "").strip()
    if override:
        return os.path.expanduser(override)
    return os.path.join(
        _platform_config_root(),
        "Code",
        "User",
        "globalStorage",
        "rooveterinaryinc.roo-cline",
        "settings",
        "mcp_settings.json",
    )


def antigravity_mcp_config_path():
    """Return the Google Antigravity MCP config path, honoring ``TOKENS_ANTIGRAVITY_MCP_CONFIG``."""
    override = os.environ.get("TOKENS_ANTIGRAVITY_MCP_CONFIG", "").strip()
    if override:
        return os.path.expanduser(override)
    return os.path.join(os.path.expanduser("~"), ".gemini", "config", "mcp_config.json")


def swiftbar_plugins_dir():
    """Return the SwiftBar/xbar plugins directory.

    Honors ``TOKENS_SWIFTBAR_DIR`` first. Otherwise returns
    ``~/Library/Application Support/SwiftBar/Plugins``, falling back to
    ``~/Library/Application Support/xbar/plugins`` when that directory exists
    and the SwiftBar plugins directory does not.
    """
    override = os.environ.get("TOKENS_SWIFTBAR_DIR", "").strip()
    if override:
        return os.path.expanduser(override)
    home = os.path.expanduser("~")
    swiftbar_dir = os.path.join(home, "Library", "Application Support", "SwiftBar", "Plugins")
    if os.path.lexists(swiftbar_dir):
        return swiftbar_dir
    xbar_dir = os.path.join(home, "Library", "Application Support", "xbar", "plugins")
    if os.path.lexists(xbar_dir):
        return xbar_dir
    return swiftbar_dir


def swiftbar_script_path():
    """Return the managed SwiftBar/xbar script path (``tokens.5m.sh``)."""
    return os.path.join(swiftbar_plugins_dir(), SWIFTBAR_SCRIPT_NAME)


def raycast_scripts_dir():
    """Return the Raycast Script Commands directory.

    Honors ``TOKENS_RAYCAST_DIR`` first; otherwise ``~/.config/tokens/raycast``.
    """
    override = os.environ.get("TOKENS_RAYCAST_DIR", "").strip()
    if override:
        return os.path.expanduser(override)
    return os.path.join(os.path.expanduser("~"), ".config", "tokens", "raycast")


def raycast_script_path():
    """Return the managed Raycast Script Command path (``tokens-summary.sh``)."""
    return os.path.join(raycast_scripts_dir(), RAYCAST_SCRIPT_NAME)


def _xdg_config_home():
    xdg = os.environ.get("XDG_CONFIG_HOME", "").strip()
    if xdg:
        return os.path.expanduser(xdg)
    return os.path.join(os.path.expanduser("~"), ".config")


def sketchybar_plugins_dir():
    """Return the SketchyBar plugins directory.

    Honors ``TOKENS_SKETCHYBAR_DIR`` first, then
    ``$XDG_CONFIG_HOME/sketchybar/plugins``, falling back to
    ``~/.config/sketchybar/plugins``.
    """
    override = os.environ.get("TOKENS_SKETCHYBAR_DIR", "").strip()
    if override:
        return os.path.expanduser(override)
    return os.path.join(_xdg_config_home(), "sketchybar", "plugins")


def sketchybar_script_path():
    """Return the managed SketchyBar plugin path (``tokens.sh``)."""
    return os.path.join(sketchybar_plugins_dir(), SKETCHYBAR_SCRIPT_NAME)


def waybar_scripts_dir():
    """Return the Waybar scripts directory.

    Honors ``TOKENS_WAYBAR_DIR`` first, then
    ``$XDG_CONFIG_HOME/waybar/scripts``, falling back to
    ``~/.config/waybar/scripts``.
    """
    override = os.environ.get("TOKENS_WAYBAR_DIR", "").strip()
    if override:
        return os.path.expanduser(override)
    return os.path.join(_xdg_config_home(), "waybar", "scripts")


def waybar_script_path():
    """Return the managed Waybar module script path (``tokens-waybar.sh``)."""
    return os.path.join(waybar_scripts_dir(), WAYBAR_SCRIPT_NAME)


def timestamp_stamp(now=None):
    """Return a UTC timestamp suitable for backup filenames."""
    dt = datetime.now(timezone.utc) if now is None else now.astimezone(timezone.utc)
    return dt.strftime("%Y%m%dT%H%M%SZ")


def validate_command(command):
    """Validate --command value."""
    if not isinstance(command, str) or not command.strip():
        raise ValueError("empty_command")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in command):
        raise ValueError("control_command")
    return command.strip()


def _has_balanced_quotes(text):
    """Return True if single and double quotes in *text* are balanced."""
    quote = None
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "\\" and quote == '"' and i + 1 < n:
            i += 2
            continue
        if quote is None:
            if ch in ("'", '"'):
                quote = ch
        elif ch == quote:
            quote = None
        i += 1
    return quote is None


def validate_tmux_command(command):
    """Validate --command for safe embedding in tmux `status-right " #(...)"`."""
    cleaned = validate_command(command)
    if ")" in cleaned:
        raise ValueError("unsafe_tmux_command:)")
    if "#(" in cleaned or "#{" in cleaned:
        raise ValueError("unsafe_tmux_command:#")
    if "`" in cleaned:
        raise ValueError("unsafe_tmux_command:`")
    if not _has_balanced_quotes(cleaned):
        raise ValueError("unsafe_tmux_command:quotes")
    return cleaned


def validate_shell_command(command):
    """Validate --command for safe embedding inside a generated bash script."""
    cleaned = validate_command(command)
    if "$(" in cleaned:
        raise ValueError("unsafe_shell_command:$(")
    if "`" in cleaned:
        raise ValueError("unsafe_shell_command:`")
    if "${" in cleaned:
        raise ValueError("unsafe_shell_command:${")
    if not _has_balanced_quotes(cleaned):
        raise ValueError("unsafe_shell_command:quotes")
    quote = None
    i = 0
    n = len(cleaned)
    while i < n:
        ch = cleaned[i]
        if ch == "\\" and quote != "'" and i + 1 < n:
            i += 2
            continue
        if quote is None:
            if ch in ("'", '"'):
                quote = ch
            elif ch in _UNSAFE_UNQUOTED_SHELL_CHARS:
                raise ValueError(f"unsafe_shell_command:{ch}")
        elif ch == quote:
            quote = None
        i += 1
    try:
        parts = shlex.split(cleaned, posix=True)
    except ValueError:
        raise ValueError("unsafe_shell_command:quotes") from None
    if not parts:
        raise ValueError("empty_command")
    return cleaned


def _format_shell_array_items(command):
    cleaned = validate_shell_command(command)
    parts = shlex.split(cleaned, posix=True)
    return " ".join(shlex.quote(part) for part in parts)


def _split_codex_mcp_command(cleaned):
    """Split a Codex MCP command string, preserving Windows path backslashes."""
    if _WINDOWS_PATH_RE.search(cleaned):
        raw_parts = shlex.split(cleaned, posix=False)
        parts = []
        for token in raw_parts:
            if len(token) >= 2 and token[0] == token[-1] and token[0] in ('"', "'"):
                parts.append(token[1:-1])
            else:
                parts.append(token)
        return parts
    return shlex.split(cleaned, posix=True)


def validate_codex_mcp_command(command):
    """Validate --command for safe embedding in Codex TOML ``[mcp_servers.tokens]``."""
    cleaned = validate_command(command)
    try:
        parts = _split_codex_mcp_command(cleaned)
    except ValueError:
        raise ValueError("unsafe_shell_command:quotes") from None
    if not parts:
        raise ValueError("empty_command")
    return cleaned


def render_sketchybar_script(command=DEFAULT_LINE_COMMAND):
    """Render the managed SketchyBar plugin script (LF lines, trailing LF)."""
    cleaned = validate_shell_command(command)
    cmd_items = _format_shell_array_items(cleaned)
    return "\n".join([
        "#!/usr/bin/env bash",
        SKETCHYBAR_MARKER,
        f"{TOKENS_COMMAND_PREFIX}{cleaned}",
        "",
        "set -u",
        'export PATH="/opt/homebrew/bin:/usr/local/bin:${HOME:-}/.local/bin:${PATH:-/usr/bin:/bin}"',
        "",
        f"TOKENS_CMD=({cmd_items})",
        'label="Tk —"',
        'output=""',
        'if output="$("${TOKENS_CMD[@]}" 2>/dev/null)" && [ -n "$output" ]; then',
        "    line=\"$(printf '%s\\n' \"$output\" | head -n 1)\"",
        '    case "$line" in',
        '        Tk*) label="$line" ;;',
        '        *) label="Tk ${line}" ;;',
        "    esac",
        "fi",
        'if command -v sketchybar >/dev/null 2>&1; then',
        '    sketchybar --set "${NAME:-tokens}" label="$label"',
        "else",
        "    printf '%s\\n' \"$label\"",
        "fi",
        "",
    ])


def render_waybar_script(command=DEFAULT_LINE_COMMAND):
    """Render the managed Waybar custom module JSON script (LF lines, trailing LF)."""
    cleaned = validate_shell_command(command)
    cmd_items = _format_shell_array_items(cleaned)
    return "\n".join([
        "#!/usr/bin/env bash",
        WAYBAR_MARKER,
        f"{TOKENS_COMMAND_PREFIX}{cleaned}",
        "",
        "set -u",
        'export PATH="/opt/homebrew/bin:/usr/local/bin:${HOME:-}/.local/bin:${PATH:-/usr/bin:/bin}"',
        "",
        f"TOKENS_CMD=({cmd_items})",
        'text="Tk —"',
        'tooltip="Local AI token usage summary"',
        'output=""',
        'if output="$("${TOKENS_CMD[@]}" 2>/dev/null)" && [ -n "$output" ]; then',
        "    line=\"$(printf '%s\\n' \"$output\" | head -n 1)\"",
        '    case "$line" in',
        '        Tk*) text="$line" ;;',
        '        *) text="Tk ${line}" ;;',
        "    esac",
        '    tooltip="$output"',
        "fi",
        "",
        "if command -v python3 >/dev/null 2>&1; then",
        '    TOKENS_WAYBAR_TEXT="$text" TOKENS_WAYBAR_TOOLTIP="$tooltip" python3 -c \'',
        "import json, os, sys",
        'payload = json.dumps({"text": os.environ["TOKENS_WAYBAR_TEXT"], "tooltip": os.environ["TOKENS_WAYBAR_TOOLTIP"], "class": "tokens"}, ensure_ascii=False)',
        'sys.stdout.buffer.write((payload + "\\n").encode("utf-8"))',
        "'",
        "else",
        "    esc() {",
        '        local s="$1"',
        "        s=\"$(printf '%sX' \"$s\" | tr -d '\\000-\\010\\013\\014\\016-\\037')\"",
        '        s="${s%X}"',
        '        s="${s//\\\\/\\\\\\\\}"',
        '        s="${s//\\"/\\\\\\"}"',
        "        s=\"${s//$'\\r'/\\\\r}\"",
        "        s=\"${s//$'\\n'/\\\\n}\"",
        "        s=\"${s//$'\\t'/\\\\t}\"",
        "        printf '%s' \"$s\"",
        "    }",
        "    printf '{\"text\": \"%s\", \"tooltip\": \"%s\", \"class\": \"tokens\"}\\n' \"$(esc \"$text\")\" \"$(esc \"$tooltip\")\"",
        "fi",
        "",
    ])


def render_waybar_config_snippet(script_path=None):
    """Render a copyable Waybar ``config.jsonc`` custom module snippet."""
    path = waybar_script_path() if script_path is None else os.fspath(script_path)
    escaped_path = json.dumps(path, ensure_ascii=False)
    return "\n".join([
        '"custom/tokens": {',
        f'  "exec": {escaped_path},',
        '  "return-type": "json",',
        '  "interval": 300,',
        '  "tooltip": true,',
        '  "on-click": "xdg-open http://127.0.0.1:8765"',
        "}",
    ])


def render_swiftbar_script(command=DEFAULT_LINE_COMMAND):
    """Render the managed SwiftBar/xbar menu bar script (LF lines, trailing LF)."""
    cleaned = validate_shell_command(command)
    cmd_items = _format_shell_array_items(cleaned)
    return "\n".join([
        "#!/usr/bin/env bash",
        SWIFTBAR_MARKER,
        f"{TOKENS_COMMAND_PREFIX}{cleaned}",
        "# <swiftbar.title>tokens</swiftbar.title>",
        "# <swiftbar.desc>Compact local AI token usage summary from tokens line</swiftbar.desc>",
        "# <swiftbar.refreshOnOpen>true</swiftbar.refreshOnOpen>",
        "",
        "set -u",
        'export PATH="/opt/homebrew/bin:/usr/local/bin:${HOME:-}/.local/bin:${PATH:-/usr/bin:/bin}"',
        "",
        f"TOKENS_CMD=({cmd_items})",
        'output=""',
        'if output="$("${TOKENS_CMD[@]}" 2>/dev/null)" && [ -n "$output" ]; then',
        "    line=\"$(printf '%s\\n' \"$output\" | head -n 1)\"",
        '    case "$line" in',
        '        Tk*) title="$line" ;;',
        '        *) title="Tk ${line}" ;;',
        "    esac",
        "    printf '%s\\n' \"$title\"",
        "else",
        "    printf 'Tk —\\n'",
        "fi",
        "printf -- '---\\n'",
        "printf 'Open Live Dashboard | href=http://127.0.0.1:8765\\n'",
        "printf 'Refresh | refresh=true\\n'",
        "",
    ])


def render_raycast_script(command=DEFAULT_LINE_COMMAND):
    """Render the managed Raycast inline Script Command (LF lines, trailing LF)."""
    cleaned = validate_shell_command(command)
    cmd_items = _format_shell_array_items(cleaned)
    return "\n".join([
        "#!/usr/bin/env bash",
        "",
        "# Required parameters:",
        "# @raycast.schemaVersion 1",
        "# @raycast.title AI Tokens Summary",
        "# @raycast.mode inline",
        "# @raycast.refreshTime 5m",
        "#",
        "# Optional parameters:",
        "# @raycast.packageName tokens",
        "# @raycast.description Local AI token usage summary from tokens line",
        "#",
        RAYCAST_MARKER,
        f"{TOKENS_COMMAND_PREFIX}{cleaned}",
        "",
        "set -u",
        'export PATH="/opt/homebrew/bin:/usr/local/bin:${HOME:-}/.local/bin:${PATH:-/usr/bin:/bin}"',
        "",
        f"TOKENS_CMD=({cmd_items})",
        'output=""',
        'if output="$("${TOKENS_CMD[@]}" 2>/dev/null)" && [ -n "$output" ]; then',
        "    printf '%s\\n' \"$(printf '%s\\n' \"$output\" | head -n 1)\"",
        "else",
        "    printf 'Tk —\\n'",
        "fi",
        "",
    ])


_ASCII_LINE_SPLIT_RE = re.compile(r"\r\n|\n|\r")


def _split_ascii_lines(text, *, keepends=False):
    """Split *text* on ASCII CR/LF boundaries only (ignore U+2028/U+2029/U+0085)."""
    if not text:
        return []
    lines = []
    pos = 0
    for match in _ASCII_LINE_SPLIT_RE.finditer(text):
        end = match.end() if keepends else match.start()
        lines.append(text[pos:end])
        pos = match.end()
    if pos < len(text):
        lines.append(text[pos:])
    return lines


def is_tokens_managed_script(raw, marker):
    """Return True when *raw* contains an exact managed marker comment line."""
    return any(line.rstrip("\r\n") == marker for line in _split_ascii_lines(raw))


def _extract_script_command(raw):
    """Extract the command recorded in ``# tokens-command: ...``, or None."""
    for line in _split_ascii_lines(raw):
        clean = line.rstrip("\r\n")
        if clean.startswith(TOKENS_COMMAND_PREFIX):
            value = clean[len(TOKENS_COMMAND_PREFIX):].strip()
            return value or None
    return None


def _escape_toml_string(value):
    return value.replace("\\", "\\\\").replace('"', '\\"')


def _escape_tmux_double_quoted(value):
    return value.replace("\\", "\\\\").replace('"', '\\"')


def _unescape_double_quoted(value):
    return re.sub(r'\\([\\"])', r"\1", value)


def render_starship_block(command=DEFAULT_LINE_COMMAND):
    """Render the delimited Starship [custom.tokens] TOML block (LF lines)."""
    escaped = _escape_toml_string(validate_command(command))
    return "\n".join([
        STARSHIP_MARKER_START,
        "[custom.tokens]",
        f'command = "{escaped}"',
        'when = "command -v tokens >/dev/null 2>&1"',
        'format = "[$output]($style) "',
        'style = "dimmed white"',
        'shell = ["sh", "-c"]',
        STARSHIP_MARKER_END,
    ])


def render_codex_mcp_block(command=DEFAULT_MCP_COMMAND):
    """Render the delimited Codex [mcp_servers.tokens] TOML block (LF lines)."""
    cleaned = validate_codex_mcp_command(command)
    parts = _split_codex_mcp_command(cleaned)
    cmd_exec = parts[0]
    args = parts[1:] + list(MCP_ARGS)
    escaped_exec = _escape_toml_string(cmd_exec)
    args_toml = ", ".join(f'"{_escape_toml_string(item)}"' for item in args)
    return "\n".join([
        CODEX_MCP_MARKER_START,
        "[mcp_servers.tokens]",
        f'command = "{escaped_exec}"',
        f"args = [{args_toml}]",
        CODEX_MCP_MARKER_END,
    ])


def render_tmux_block(command=DEFAULT_LINE_COMMAND):
    """Render the delimited tmux status-right block (LF lines)."""
    escaped = _escape_tmux_double_quoted(validate_tmux_command(command))
    return "\n".join([
        TMUX_MARKER_START,
        f'set -ag status-right " #({escaped})"',
        TMUX_MARKER_END,
    ])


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


def build_mcp_entry(command=DEFAULT_MCP_COMMAND):
    """Return the tokens-managed ``mcpServers.tokens`` configuration object."""
    return {"command": validate_command(command), "args": list(MCP_ARGS)}


def render_mcp_snippet(command=DEFAULT_MCP_COMMAND):
    """Render the standalone MCP configuration snippet as formatted JSON."""
    snippet = {"mcpServers": {MCP_SERVER_NAME: build_mcp_entry(command)}}
    return json.dumps(snippet, ensure_ascii=False, indent=2)


def extract_mcp_command(value):
    """Extract command string from an ``mcpServers`` entry, or None."""
    if isinstance(value, dict):
        command = value.get("command")
        return command if isinstance(command, str) else None
    return None


def is_tokens_managed_mcp_entry(value):
    """Return True when an ``mcpServers.tokens`` entry is managed by tokens."""
    if not isinstance(value, dict):
        return False
    if set(value.keys()) != {"command", "args"}:
        return False
    command = value.get("command")
    args = value.get("args")
    return (
        isinstance(command, str)
        and bool(command.strip())
        and isinstance(args, list)
        and args == MCP_ARGS
    )


def build_opencode_mcp_entry(command=DEFAULT_MCP_COMMAND):
    """Return the tokens-managed OpenCode ``mcp.tokens`` configuration object."""
    return {
        "type": "local",
        "command": [validate_command(command), *MCP_ARGS],
        "enabled": True,
    }


def render_opencode_mcp_snippet(command=DEFAULT_MCP_COMMAND):
    """Render the standalone OpenCode MCP configuration snippet as formatted JSON."""
    snippet = {"mcp": {MCP_SERVER_NAME: build_opencode_mcp_entry(command)}}
    return json.dumps(snippet, ensure_ascii=False, indent=2)


def extract_opencode_mcp_command(value):
    """Extract command string from an OpenCode ``mcp`` entry, or None."""
    if isinstance(value, dict):
        command = value.get("command")
        if isinstance(command, list) and command and all(isinstance(item, str) for item in command):
            return command[0]
        if isinstance(command, str):
            return command
    return None


def is_tokens_managed_opencode_mcp_entry(value):
    """Return True when an OpenCode ``mcp.tokens`` entry is managed by tokens."""
    if not isinstance(value, dict):
        return False
    if set(value.keys()) != {"type", "command", "enabled"}:
        return False
    if value.get("type") != "local":
        return False
    if value.get("enabled") is not True:
        return False
    command = value.get("command")
    if not isinstance(command, list) or len(command) != 1 + len(MCP_ARGS):
        return False
    if not all(isinstance(item, str) for item in command):
        return False
    return bool(command[0].strip()) and command[1:] == MCP_ARGS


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


def _atomic_write_json(target_path, data, *, mode=0o600):
    """Atomically write formatted JSON (2-space indent + trailing newline)."""
    import tempfile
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
        if os.name == "posix" and mode is not None:
            os.chmod(tmp_path, mode)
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
        for line in _split_ascii_lines(rendered)[1:-1]:
            lines.append(f"- {line}")
    if after_present:
        rendered = json.dumps({"statusLine": after_value}, ensure_ascii=False, indent=2)
        for line in _split_ascii_lines(rendered)[1:-1]:
            lines.append(f"+ {line}")
    return "\n".join(lines)


def _format_mcp_diff(
    before_present,
    before_value,
    after_present,
    after_value,
    *,
    container_key="mcpServers",
):
    """Build a concise JSON diff showing only the managed MCP entry change."""
    lines = []
    if before_present:
        rendered = json.dumps(
            {container_key: {MCP_SERVER_NAME: before_value}},
            ensure_ascii=False,
            indent=2,
        )
        for line in _split_ascii_lines(rendered)[1:-1]:
            lines.append(f"- {line}")
    if after_present:
        rendered = json.dumps(
            {container_key: {MCP_SERVER_NAME: after_value}},
            ensure_ascii=False,
            indent=2,
        )
        for line in _split_ascii_lines(rendered)[1:-1]:
            lines.append(f"+ {line}")
    return "\n".join(lines)


def _read_json_file(path):
    """Return ``(exists, data, mode, error_state, error_detail)`` without modifying disk."""
    if not os.path.lexists(path):
        return False, {}, None, None, None
    try:
        mode = stat.S_IMODE(os.stat(path).st_mode) if os.name == "posix" else None
        with open(path, "r", encoding="utf-8") as handle:
            raw = handle.read()
    except (OSError, UnicodeDecodeError) as exc:
        return True, None, None, "unreadable", str(exc)
    try:
        parsed = json.loads(raw)
    except (ValueError, RecursionError):
        return True, None, mode, "invalid_json", None
    if not isinstance(parsed, dict):
        return True, None, mode, "invalid_settings", None
    return True, parsed, mode, None, None


def _read_settings(path):
    """Return ``(exists, data, error_state, error_detail)`` without modifying disk."""
    exists, parsed, _mode, err_state, err_detail = _read_json_file(path)
    return exists, parsed, err_state, err_detail


def _atomic_write_text(target_path, content, *, mode=0o644):
    """Atomically write UTF-8 text preserving exact line endings and POSIX mode."""
    import tempfile
    directory = os.path.dirname(os.path.abspath(target_path))
    os.makedirs(directory, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".tokens-setup-", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(content)
            handle.flush()
            try:
                os.fsync(handle.fileno())
            except OSError:
                pass
        if os.name == "posix" and mode is not None:
            os.chmod(tmp_path, mode)
        os.replace(tmp_path, target_path)
    except BaseException:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def _read_text_file(path):
    """Return ``(exists, text, mode, error_state, error_detail)`` without modifying disk."""
    if not os.path.lexists(path):
        return False, "", None, None, None
    try:
        mode = stat.S_IMODE(os.stat(path).st_mode) if os.name == "posix" else None
        with open(path, "r", encoding="utf-8", newline="") as handle:
            raw = handle.read()
    except (OSError, UnicodeDecodeError) as exc:
        return True, None, None, "unreadable", str(exc)
    return True, raw, mode, None, None


def _format_text_diff(before_text, after_text, path):
    """Build a unified diff between *before_text* and *after_text*."""
    difflib_mod = globals().get("difflib") or __getattr__("difflib")
    return "\n".join(difflib_mod.unified_diff(
        _split_ascii_lines(before_text, keepends=False),
        _split_ascii_lines(after_text, keepends=False),
        fromfile=f"{path} (before)",
        tofile=f"{path} (after)",
        lineterm="",
    ))


def _line_ending(text):
    return "\r\n" if "\r\n" in text else "\n"


def _normalize_block_lines(lines):
    return [line.rstrip("\r\n") for line in lines]


def _find_managed_block(lines, start_marker, end_marker):
    """Locate a unique delimited marker block in *lines* (keepends=True).

    Returns ``("none", None)``, ``("found", (start_idx, end_idx))``, or
    ``("corrupt", reason)``.
    """
    starts = [i for i, line in enumerate(lines) if line.rstrip("\r\n") == start_marker]
    ends = [i for i, line in enumerate(lines) if line.rstrip("\r\n") == end_marker]
    if not starts and not ends:
        return "none", None
    if len(starts) != 1 or len(ends) != 1:
        return "corrupt", "duplicate or unpaired markers"
    if starts[0] >= ends[0]:
        return "corrupt", "end marker appears before start marker"
    return "found", (starts[0], ends[0])


def _append_managed_block(raw, block_lf):
    """Append *block_lf* to *raw*, preserving all existing bytes verbatim."""
    nl = _line_ending(raw)
    block = block_lf.replace("\n", nl)
    if not raw:
        return block + nl
    if raw.endswith(("\r\n\r\n", "\n\n")):
        sep = ""
    elif raw.endswith(("\r\n", "\n")):
        sep = nl
    else:
        sep = nl + nl
    return raw + sep + block + nl


def _replace_line_span(lines, start_idx, end_idx_exclusive, block_lf, *, keep_trailing_blank=False):
    """Replace ``lines[start_idx:end_idx_exclusive]`` with *block_lf*."""
    nl = "\r\n" if lines[start_idx].endswith("\r\n") else "\n"
    suffix_lines = lines[end_idx_exclusive:]
    had_trailing_nl = lines[end_idx_exclusive - 1].endswith(("\r\n", "\n"))
    trailing_blank = ""
    if keep_trailing_blank and end_idx_exclusive > start_idx:
        last_line = lines[end_idx_exclusive - 1]
        if last_line.strip() == "" and last_line.endswith(("\r\n", "\n")):
            trailing_blank = last_line
    rendered = block_lf.replace("\n", nl)
    if had_trailing_nl or suffix_lines or trailing_blank:
        rendered += nl
    return "".join(lines[:start_idx]) + rendered + trailing_blank + "".join(suffix_lines)


def _remove_managed_block(lines, start_idx, end_idx):
    """Remove ``lines[start_idx:end_idx + 1]`` preserving all other bytes."""
    prefix = "".join(lines[:start_idx])
    suffix = "".join(lines[end_idx + 1:])
    nl = "\r\n" if lines[start_idx].endswith("\r\n") else "\n"
    if not suffix and prefix.endswith(nl + nl):
        prefix = prefix[:-len(nl)]
    return prefix + suffix


def _advance_toml_multiline(line, state):
    """Track TOML triple-quoted string state across lines."""
    i = 0
    n = len(line)
    while i < n:
        if state is None:
            ch = line[i]
            if ch == "#":
                return None
            if line.startswith('"""', i):
                state = '"""'
                i += 3
                continue
            if line.startswith("'''", i):
                state = "'''"
                i += 3
                continue
            if ch == '"':
                i += 1
                while i < n:
                    if line[i] == "\\":
                        i += 2
                        continue
                    if line[i] == '"':
                        i += 1
                        break
                    i += 1
                continue
            if ch == "'":
                i += 1
                while i < n and line[i] != "'":
                    i += 1
                i += 1
                continue
            i += 1
        else:
            if state == '"""' and line[i] == "\\":
                i += 2
                continue
            if line.startswith(state, i):
                state = None
                i += 3
                continue
            i += 1
    return state


def _scan_external_toml_section(lines, table_re, sub_re, inline_re, label):
    """Detect unmanaged TOML table definitions matching *table_re* in *lines*.

    Returns ``("none", None)``, ``("single", (start_idx, end_idx_excl, prev_cmd))``,
    or ``("ambiguous", detail)``.
    """
    state = None
    tables = []
    ambiguous = None
    current_start = None
    current_cmd = None
    for idx, line in enumerate(lines):
        if state is not None:
            state = _advance_toml_multiline(line, state)
            continue
        stripped = line.lstrip()
        if stripped.startswith("#"):
            continue
        if _TOML_TABLE_RE.match(line):
            if current_start is not None:
                tables.append((current_start, idx, current_cmd))
                current_start = None
                current_cmd = None
            if table_re.match(line):
                current_start = idx
                current_cmd = None
            elif sub_re.match(line):
                ambiguous = line.strip()
        elif inline_re.match(line):
            ambiguous = line.strip()
        elif current_start is not None and current_cmd is None:
            m_cmd = _TOML_COMMAND_VALUE_RE.match(line)
            if m_cmd:
                current_cmd = _unescape_double_quoted(m_cmd.group(1))
        state = _advance_toml_multiline(line, state)
    if current_start is not None:
        tables.append((current_start, len(lines), current_cmd))
    if ambiguous is not None or len(tables) > 1:
        detail = ambiguous or label
        return "ambiguous", detail
    if len(tables) == 1:
        return "single", tables[0]
    return "none", None


def _scan_external_starship_tokens(lines):
    """Detect unmanaged ``[custom.tokens]`` definitions in TOML *lines*."""
    return _scan_external_toml_section(
        lines,
        _TOML_CUSTOM_TOKENS_TABLE_RE,
        _TOML_CUSTOM_TOKENS_SUB_RE,
        _TOML_INLINE_CUSTOM_TOKENS_RE,
        "[custom.tokens]",
    )


def _scan_external_codex_mcp_tokens(lines):
    """Detect unmanaged ``[mcp_servers.tokens]`` definitions in TOML *lines*."""
    return _scan_external_toml_section(
        lines,
        _TOML_CODEX_MCP_TABLE_RE,
        _TOML_CODEX_MCP_SUB_RE,
        _TOML_INLINE_CODEX_MCP_RE,
        "[mcp_servers.tokens]",
    )


def _extract_starship_command_from_lines(lines):
    for line in lines:
        m = _TOML_COMMAND_VALUE_RE.match(line)
        if m:
            return _unescape_double_quoted(m.group(1))
    return None


def _extract_codex_mcp_command_from_lines(lines):
    cmd = None
    args = None
    for line in lines:
        if cmd is None:
            m_cmd = _TOML_COMMAND_VALUE_RE.match(line)
            if m_cmd:
                cmd = _unescape_double_quoted(m_cmd.group(1))
        if args is None:
            m_args = _TOML_ARGS_VALUE_RE.match(line)
            if m_args:
                args = [
                    _unescape_double_quoted(match.group(1))
                    for match in _TOML_QUOTED_ITEM_RE.finditer(m_args.group(1))
                ]
    if cmd is None:
        return None
    if args and len(args) > 1 and args[-1] == MCP_ARGS[0]:
        return " ".join(shlex.quote(part) for part in [cmd, *args[:-1]])
    return cmd


def _scan_external_tmux_tokens(lines):
    """Return the first active unmanaged line referencing ``tokens line``, or None."""
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if "tokens line" in stripped:
            return stripped
    return None


def _extract_tmux_command_from_lines(lines):
    for line in lines:
        m = _TMUX_SET_STATUS_RE.search(line)
        if m:
            return _unescape_double_quoted(m.group(1))
    return None


def _result(
    *,
    action,
    state,
    path,
    command,
    settings_exists,
    target=TARGET_CLAUDE_STATUSLINE,
    changed=False,
    would_change=False,
    dry_run=False,
    forced=False,
    backup_path=None,
    previous_command=None,
    diff=None,
    message="",
    exit_code=0,
    extra=None,
):
    payload = {
        "action": action,
        "target": target,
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
    }
    if extra:
        payload.update(extra)
    return exit_code, payload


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


def plan_starship(
    *,
    path=None,
    command=DEFAULT_LINE_COMMAND,
    uninstall=False,
    force=False,
    dry_run=False,
    print_snippet=False,
    lang="en",
    stamp=None,
):
    """Execute (or dry-run/print) Starship [custom.tokens] setup/uninstall."""
    target_path = starship_config_path() if path is None else os.fspath(path)
    desired_cmd = DEFAULT_LINE_COMMAND if command is None else validate_command(command)
    block_lf = render_starship_block(desired_cmd)

    if print_snippet:
        return _result(
            action="print",
            target=TARGET_STARSHIP,
            state="printed",
            path=target_path,
            command=desired_cmd,
            settings_exists=os.path.lexists(target_path),
            dry_run=False,
            forced=force,
            message=_text(lang, "printed", target=TARGET_STARSHIP),
            extra={"snippet": block_lf},
        )

    action = "uninstall" if uninstall else "install"
    exists, raw, mode, err_state, err_detail = _read_text_file(target_path)
    if err_state is not None:
        return _result(
            action=action,
            target=TARGET_STARSHIP,
            state=err_state,
            path=target_path,
            command=desired_cmd,
            settings_exists=exists,
            dry_run=dry_run,
            forced=force,
            message=_text(lang, err_state, path=target_path, error=err_detail),
            exit_code=1,
        )

    lines = _split_ascii_lines(raw, keepends=True)
    marker_state, marker_info = _find_managed_block(
        lines, STARSHIP_MARKER_START, STARSHIP_MARKER_END
    )
    if marker_state == "corrupt":
        return _result(
            action=action,
            target=TARGET_STARSHIP,
            state="invalid_markers",
            path=target_path,
            command=desired_cmd,
            settings_exists=exists,
            dry_run=dry_run,
            forced=force,
            message=_text(lang, "invalid_markers", path=target_path, reason=marker_info),
            exit_code=1,
        )

    if uninstall:
        if not exists:
            return _result(
                action=action,
                target=TARGET_STARSHIP,
                state="not_configured",
                path=target_path,
                command=desired_cmd,
                settings_exists=False,
                dry_run=dry_run,
                forced=force,
                message=_text(lang, "starship_uninstall_missing", path=target_path),
            )
        if marker_state == "none":
            ext_kind, ext_info = _scan_external_starship_tokens(lines)
            if ext_kind != "none":
                prev_cmd = ext_info[2] if ext_kind == "single" else None
                return _result(
                    action=action,
                    target=TARGET_STARSHIP,
                    state="external_config",
                    path=target_path,
                    command=desired_cmd,
                    settings_exists=True,
                    dry_run=dry_run,
                    forced=force,
                    previous_command=prev_cmd,
                    message=_text(lang, "starship_uninstall_external", path=target_path),
                )
            return _result(
                action=action,
                target=TARGET_STARSHIP,
                state="not_configured",
                path=target_path,
                command=desired_cmd,
                settings_exists=True,
                dry_run=dry_run,
                forced=force,
                message=_text(lang, "starship_uninstall_not_configured", path=target_path),
            )

        start_idx, end_idx = marker_info
        prev_cmd = _extract_starship_command_from_lines(lines[start_idx:end_idx + 1])
        updated = _remove_managed_block(lines, start_idx, end_idx)
        diff = _format_text_diff(raw, updated, target_path)
        if dry_run:
            return _result(
                action=action,
                target=TARGET_STARSHIP,
                state="would_uninstall",
                path=target_path,
                command=desired_cmd,
                settings_exists=True,
                would_change=True,
                dry_run=True,
                forced=force,
                previous_command=prev_cmd,
                diff=diff,
                message=_text(lang, "starship_would_uninstall", path=target_path),
            )
        try:
            backup_path = _write_private_backup(target_path, stamp=stamp)
            _atomic_write_text(target_path, updated, mode=mode if mode is not None else 0o644)
        except OSError as exc:
            return _result(
                action=action,
                target=TARGET_STARSHIP,
                state="write_failed",
                path=target_path,
                command=desired_cmd,
                settings_exists=True,
                dry_run=False,
                forced=force,
                previous_command=prev_cmd,
                message=_text(lang, "write_failed", path=target_path, error=str(exc)),
                exit_code=1,
            )
        return _result(
            action=action,
            target=TARGET_STARSHIP,
            state="uninstalled",
            path=target_path,
            command=desired_cmd,
            settings_exists=True,
            changed=True,
            would_change=True,
            dry_run=False,
            forced=force,
            backup_path=backup_path,
            previous_command=prev_cmd,
            diff=diff,
            message=_text(lang, "starship_uninstalled", path=target_path),
        )

    # Install path
    prev_cmd = None
    replacing = False
    if marker_state == "found":
        start_idx, end_idx = marker_info
        existing_block_lines = lines[start_idx:end_idx + 1]
        prev_cmd = _extract_starship_command_from_lines(existing_block_lines)
        if _normalize_block_lines(existing_block_lines) == block_lf.split("\n"):
            return _result(
                action=action,
                target=TARGET_STARSHIP,
                state="already_configured",
                path=target_path,
                command=desired_cmd,
                settings_exists=True,
                dry_run=dry_run,
                forced=force,
                previous_command=prev_cmd,
                message=_text(lang, "starship_already_configured", path=target_path, command=prev_cmd or desired_cmd),
            )
        updated = _replace_line_span(lines, start_idx, end_idx + 1, block_lf)
        replacing = True
    else:
        ext_kind, ext_info = _scan_external_starship_tokens(lines)
        if ext_kind == "ambiguous":
            return _result(
                action=action,
                target=TARGET_STARSHIP,
                state="conflict",
                path=target_path,
                command=desired_cmd,
                settings_exists=True,
                dry_run=dry_run,
                forced=force,
                message=_text(lang, "starship_ambiguous_external", path=target_path),
                exit_code=1,
            )
        if ext_kind == "single":
            tbl_start, tbl_end, prev_cmd = ext_info
            if not force:
                return _result(
                    action=action,
                    target=TARGET_STARSHIP,
                    state="conflict",
                    path=target_path,
                    command=desired_cmd,
                    settings_exists=True,
                    dry_run=dry_run,
                    forced=False,
                    previous_command=prev_cmd,
                    message=_text(lang, "starship_refuse_external", path=target_path),
                    exit_code=1,
                )
            updated = _replace_line_span(
                lines, tbl_start, tbl_end, block_lf, keep_trailing_blank=True
            )
            replacing = True
        else:
            updated = _append_managed_block(raw, block_lf)

    diff = _format_text_diff(raw, updated, target_path)
    if dry_run:
        msg_key = "starship_would_replace" if replacing else "starship_would_install"
        return _result(
            action=action,
            target=TARGET_STARSHIP,
            state="would_replace" if replacing else "would_install",
            path=target_path,
            command=desired_cmd,
            settings_exists=exists,
            would_change=True,
            dry_run=True,
            forced=force,
            previous_command=prev_cmd,
            diff=diff,
            message=_text(lang, msg_key, path=target_path),
        )

    backup_path = None
    write_mode = mode if (exists and mode is not None) else 0o644
    try:
        if exists:
            backup_path = _write_private_backup(target_path, stamp=stamp)
        _atomic_write_text(target_path, updated, mode=write_mode)
    except OSError as exc:
        return _result(
            action=action,
            target=TARGET_STARSHIP,
            state="write_failed",
            path=target_path,
            command=desired_cmd,
            settings_exists=exists,
            dry_run=False,
            forced=force,
            backup_path=backup_path,
            previous_command=prev_cmd,
            message=_text(lang, "write_failed", path=target_path, error=str(exc)),
            exit_code=1,
        )
    return _result(
        action=action,
        target=TARGET_STARSHIP,
        state="installed",
        path=target_path,
        command=desired_cmd,
        settings_exists=True,
        changed=True,
        would_change=True,
        dry_run=False,
        forced=force,
        backup_path=backup_path,
        previous_command=prev_cmd,
        diff=diff,
        message=_text(lang, "starship_installed", path=target_path),
    )


def plan_tmux(
    *,
    path=None,
    command=DEFAULT_LINE_COMMAND,
    uninstall=False,
    force=False,
    dry_run=False,
    print_snippet=False,
    lang="en",
    stamp=None,
):
    """Execute (or dry-run/print) tmux status-right setup/uninstall."""
    target_path = tmux_config_path() if path is None else os.fspath(path)
    desired_cmd = DEFAULT_LINE_COMMAND if command is None else validate_tmux_command(command)
    block_lf = render_tmux_block(desired_cmd)

    if print_snippet:
        return _result(
            action="print",
            target=TARGET_TMUX,
            state="printed",
            path=target_path,
            command=desired_cmd,
            settings_exists=os.path.lexists(target_path),
            dry_run=False,
            forced=force,
            message=_text(lang, "printed", target=TARGET_TMUX),
            extra={"snippet": block_lf},
        )

    action = "uninstall" if uninstall else "install"
    exists, raw, mode, err_state, err_detail = _read_text_file(target_path)
    if err_state is not None:
        return _result(
            action=action,
            target=TARGET_TMUX,
            state=err_state,
            path=target_path,
            command=desired_cmd,
            settings_exists=exists,
            dry_run=dry_run,
            forced=force,
            message=_text(lang, err_state, path=target_path, error=err_detail),
            exit_code=1,
        )

    lines = _split_ascii_lines(raw, keepends=True)
    marker_state, marker_info = _find_managed_block(
        lines, TMUX_MARKER_START, TMUX_MARKER_END
    )
    if marker_state == "corrupt":
        return _result(
            action=action,
            target=TARGET_TMUX,
            state="invalid_markers",
            path=target_path,
            command=desired_cmd,
            settings_exists=exists,
            dry_run=dry_run,
            forced=force,
            message=_text(lang, "invalid_markers", path=target_path, reason=marker_info),
            exit_code=1,
        )

    if uninstall:
        if not exists:
            return _result(
                action=action,
                target=TARGET_TMUX,
                state="not_configured",
                path=target_path,
                command=desired_cmd,
                settings_exists=False,
                dry_run=dry_run,
                forced=force,
                message=_text(lang, "tmux_uninstall_missing", path=target_path),
            )
        if marker_state == "none":
            ext_line = _scan_external_tmux_tokens(lines)
            if ext_line is not None:
                return _result(
                    action=action,
                    target=TARGET_TMUX,
                    state="external_config",
                    path=target_path,
                    command=desired_cmd,
                    settings_exists=True,
                    dry_run=dry_run,
                    forced=force,
                    previous_command=ext_line,
                    message=_text(lang, "tmux_uninstall_external", path=target_path),
                )
            return _result(
                action=action,
                target=TARGET_TMUX,
                state="not_configured",
                path=target_path,
                command=desired_cmd,
                settings_exists=True,
                dry_run=dry_run,
                forced=force,
                message=_text(lang, "tmux_uninstall_not_configured", path=target_path),
            )

        start_idx, end_idx = marker_info
        prev_cmd = _extract_tmux_command_from_lines(lines[start_idx:end_idx + 1])
        updated = _remove_managed_block(lines, start_idx, end_idx)
        diff = _format_text_diff(raw, updated, target_path)
        if dry_run:
            return _result(
                action=action,
                target=TARGET_TMUX,
                state="would_uninstall",
                path=target_path,
                command=desired_cmd,
                settings_exists=True,
                would_change=True,
                dry_run=True,
                forced=force,
                previous_command=prev_cmd,
                diff=diff,
                message=_text(lang, "tmux_would_uninstall", path=target_path),
            )
        try:
            backup_path = _write_private_backup(target_path, stamp=stamp)
            _atomic_write_text(target_path, updated, mode=mode if mode is not None else 0o644)
        except OSError as exc:
            return _result(
                action=action,
                target=TARGET_TMUX,
                state="write_failed",
                path=target_path,
                command=desired_cmd,
                settings_exists=True,
                dry_run=False,
                forced=force,
                previous_command=prev_cmd,
                message=_text(lang, "write_failed", path=target_path, error=str(exc)),
                exit_code=1,
            )
        return _result(
            action=action,
            target=TARGET_TMUX,
            state="uninstalled",
            path=target_path,
            command=desired_cmd,
            settings_exists=True,
            changed=True,
            would_change=True,
            dry_run=False,
            forced=force,
            backup_path=backup_path,
            previous_command=prev_cmd,
            diff=diff,
            message=_text(lang, "tmux_uninstalled", path=target_path),
        )

    # Install path
    prev_cmd = None
    replacing = False
    if marker_state == "found":
        start_idx, end_idx = marker_info
        existing_block_lines = lines[start_idx:end_idx + 1]
        prev_cmd = _extract_tmux_command_from_lines(existing_block_lines)
        if _normalize_block_lines(existing_block_lines) == block_lf.split("\n"):
            return _result(
                action=action,
                target=TARGET_TMUX,
                state="already_configured",
                path=target_path,
                command=desired_cmd,
                settings_exists=True,
                dry_run=dry_run,
                forced=force,
                previous_command=prev_cmd,
                message=_text(lang, "tmux_already_configured", path=target_path, command=prev_cmd or desired_cmd),
            )
        updated = _replace_line_span(lines, start_idx, end_idx + 1, block_lf)
        replacing = True
    else:
        ext_line = _scan_external_tmux_tokens(lines)
        if ext_line is not None:
            prev_cmd = ext_line
            if not force:
                return _result(
                    action=action,
                    target=TARGET_TMUX,
                    state="conflict",
                    path=target_path,
                    command=desired_cmd,
                    settings_exists=True,
                    dry_run=dry_run,
                    forced=False,
                    previous_command=ext_line,
                    message=_text(lang, "tmux_refuse_external", path=target_path, command=ext_line),
                    exit_code=1,
                )
            replacing = True
        updated = _append_managed_block(raw, block_lf)

    diff = _format_text_diff(raw, updated, target_path)
    if dry_run:
        msg_key = "tmux_would_replace" if replacing else "tmux_would_install"
        return _result(
            action=action,
            target=TARGET_TMUX,
            state="would_replace" if replacing else "would_install",
            path=target_path,
            command=desired_cmd,
            settings_exists=exists,
            would_change=True,
            dry_run=True,
            forced=force,
            previous_command=prev_cmd,
            diff=diff,
            message=_text(lang, msg_key, path=target_path),
        )

    backup_path = None
    write_mode = mode if (exists and mode is not None) else 0o644
    try:
        if exists:
            backup_path = _write_private_backup(target_path, stamp=stamp)
        _atomic_write_text(target_path, updated, mode=write_mode)
    except OSError as exc:
        return _result(
            action=action,
            target=TARGET_TMUX,
            state="write_failed",
            path=target_path,
            command=desired_cmd,
            settings_exists=exists,
            dry_run=False,
            forced=force,
            backup_path=backup_path,
            previous_command=prev_cmd,
            message=_text(lang, "write_failed", path=target_path, error=str(exc)),
            exit_code=1,
        )
    return _result(
        action=action,
        target=TARGET_TMUX,
        state="installed",
        path=target_path,
        command=desired_cmd,
        settings_exists=True,
        changed=True,
        would_change=True,
        dry_run=False,
        forced=force,
        backup_path=backup_path,
        previous_command=prev_cmd,
        diff=diff,
        message=_text(lang, "tmux_installed", path=target_path),
    )


def _plan_mcp(
    *,
    target,
    client_label,
    default_path_fn,
    path=None,
    command=DEFAULT_MCP_COMMAND,
    uninstall=False,
    force=False,
    dry_run=False,
    print_snippet=False,
    lang="en",
    stamp=None,
    container_key="mcpServers",
    invalid_container_state="invalid_mcp_servers",
    invalid_container_key="invalid_mcp_servers",
    uninstall_external_key="mcp_uninstall_external",
    refuse_external_key="mcp_refuse_external",
    entry_builder=build_mcp_entry,
    snippet_renderer=render_mcp_snippet,
    command_extractor=extract_mcp_command,
    managed_checker=is_tokens_managed_mcp_entry,
):
    """Execute (or dry-run/print) reversible MCP server registration in JSON config."""
    target_path = default_path_fn() if path is None else os.fspath(path)
    desired_cmd = DEFAULT_MCP_COMMAND if command is None else validate_command(command)
    desired_entry = entry_builder(desired_cmd)

    if print_snippet:
        snippet = snippet_renderer(desired_cmd)
        return _result(
            action="print",
            target=target,
            state="printed",
            path=target_path,
            command=desired_cmd,
            settings_exists=os.path.lexists(target_path),
            dry_run=False,
            forced=force,
            message=_text(lang, "printed", target=target),
            extra={"snippet": snippet},
        )

    action = "uninstall" if uninstall else "install"
    exists, data, mode, err_state, err_detail = _read_json_file(target_path)
    if err_state is not None:
        if err_state == "unreadable":
            msg = _text(lang, "unreadable", path=target_path, error=err_detail)
        else:
            msg = _text(lang, err_state, path=target_path)
        return _result(
            action=action,
            target=target,
            state=err_state,
            path=target_path,
            command=desired_cmd,
            settings_exists=exists,
            dry_run=dry_run,
            forced=force,
            message=msg,
            exit_code=1,
        )

    has_servers_key = container_key in data
    raw_servers = data.get(container_key) if has_servers_key else {}
    if has_servers_key and not isinstance(raw_servers, dict):
        return _result(
            action=action,
            target=target,
            state=invalid_container_state,
            path=target_path,
            command=desired_cmd,
            settings_exists=exists,
            dry_run=dry_run,
            forced=force,
            message=_text(lang, invalid_container_key, path=target_path),
            exit_code=1,
        )

    servers = dict(raw_servers)
    has_entry = MCP_SERVER_NAME in servers
    current_value = servers.get(MCP_SERVER_NAME) if has_entry else None
    current_cmd = command_extractor(current_value) if has_entry else None
    is_managed = has_entry and managed_checker(current_value)
    write_mode = mode if (exists and mode is not None) else 0o600

    if uninstall:
        if not exists:
            return _result(
                action=action,
                target=target,
                state="not_configured",
                path=target_path,
                command=desired_cmd,
                settings_exists=False,
                dry_run=dry_run,
                forced=force,
                message=_text(lang, "mcp_uninstall_missing", client=client_label, path=target_path),
            )
        if not has_entry:
            return _result(
                action=action,
                target=target,
                state="not_configured",
                path=target_path,
                command=desired_cmd,
                settings_exists=True,
                dry_run=dry_run,
                forced=force,
                message=_text(lang, "mcp_uninstall_not_configured", path=target_path),
            )
        if not is_managed:
            return _result(
                action=action,
                target=target,
                state="external_config",
                path=target_path,
                command=desired_cmd,
                settings_exists=True,
                dry_run=dry_run,
                forced=force,
                previous_command=current_cmd,
                message=_text(
                    lang,
                    uninstall_external_key,
                    path=target_path,
                    command=current_cmd or repr(current_value),
                ),
            )
        diff = _format_mcp_diff(True, current_value, False, None, container_key=container_key)
        if dry_run:
            return _result(
                action=action,
                target=target,
                state="would_uninstall",
                path=target_path,
                command=desired_cmd,
                settings_exists=True,
                would_change=True,
                dry_run=True,
                forced=force,
                previous_command=current_cmd,
                diff=diff,
                message=_text(lang, "mcp_would_uninstall", path=target_path),
            )
        remaining_servers = {k: v for k, v in servers.items() if k != MCP_SERVER_NAME}
        updated = dict(data)
        if remaining_servers:
            updated[container_key] = remaining_servers
        else:
            updated.pop(container_key, None)
        try:
            backup_path = _write_private_backup(target_path, stamp=stamp)
            _atomic_write_json(target_path, updated, mode=write_mode)
        except OSError as exc:
            return _result(
                action=action,
                target=target,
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
            target=target,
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
            message=_text(lang, "mcp_uninstalled", path=target_path),
        )

    # Install path
    if is_managed:
        same_as_requested = (
            current_value == desired_entry
            or (desired_cmd == DEFAULT_MCP_COMMAND and not force)
        )
        if same_as_requested:
            return _result(
                action=action,
                target=target,
                state="already_configured",
                path=target_path,
                command=desired_cmd,
                settings_exists=True,
                dry_run=dry_run,
                forced=force,
                previous_command=current_cmd,
                message=_text(
                    lang,
                    "mcp_already_configured",
                    client=client_label,
                    path=target_path,
                    command=current_cmd,
                ),
            )
    if has_entry and not is_managed and not force:
        return _result(
            action=action,
            target=target,
            state="conflict",
            path=target_path,
            command=desired_cmd,
            settings_exists=True,
            dry_run=dry_run,
            forced=False,
            previous_command=current_cmd,
            message=_text(
                lang,
                refuse_external_key,
                path=target_path,
                command=current_cmd or repr(current_value),
            ),
            exit_code=1,
        )

    diff = _format_mcp_diff(has_entry, current_value, True, desired_entry, container_key=container_key)
    replacing = has_entry and (not is_managed or current_value != desired_entry)
    if dry_run:
        msg_key = "mcp_would_replace" if replacing else "mcp_would_install"
        return _result(
            action=action,
            target=target,
            state="would_replace" if replacing else "would_install",
            path=target_path,
            command=desired_cmd,
            settings_exists=exists,
            would_change=True,
            dry_run=True,
            forced=force,
            previous_command=current_cmd,
            diff=diff,
            message=_text(lang, msg_key, client=client_label, path=target_path),
        )

    servers[MCP_SERVER_NAME] = desired_entry
    updated = dict(data)
    updated[container_key] = servers
    backup_path = None
    try:
        if exists:
            backup_path = _write_private_backup(target_path, stamp=stamp)
        _atomic_write_json(target_path, updated, mode=write_mode)
    except OSError as exc:
        return _result(
            action=action,
            target=target,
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
        target=target,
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
        message=_text(lang, "mcp_installed", client=client_label, path=target_path),
    )


def plan_mcp_claude(
    *,
    path=None,
    command=DEFAULT_MCP_COMMAND,
    uninstall=False,
    force=False,
    dry_run=False,
    print_snippet=False,
    lang="en",
    stamp=None,
):
    """Execute (or dry-run/print) Claude Code MCP registration in ``~/.claude.json``."""
    return _plan_mcp(
        target=TARGET_MCP_CLAUDE,
        client_label="Claude Code",
        default_path_fn=claude_mcp_config_path,
        path=path,
        command=command,
        uninstall=uninstall,
        force=force,
        dry_run=dry_run,
        print_snippet=print_snippet,
        lang=lang,
        stamp=stamp,
    )


def plan_mcp_cursor(
    *,
    path=None,
    command=DEFAULT_MCP_COMMAND,
    uninstall=False,
    force=False,
    dry_run=False,
    print_snippet=False,
    lang="en",
    stamp=None,
):
    """Execute (or dry-run/print) Cursor MCP registration in ``~/.cursor/mcp.json``."""
    return _plan_mcp(
        target=TARGET_MCP_CURSOR,
        client_label="Cursor",
        default_path_fn=cursor_mcp_config_path,
        path=path,
        command=command,
        uninstall=uninstall,
        force=force,
        dry_run=dry_run,
        print_snippet=print_snippet,
        lang=lang,
        stamp=stamp,
    )


def plan_mcp_gemini(
    *,
    path=None,
    command=DEFAULT_MCP_COMMAND,
    uninstall=False,
    force=False,
    dry_run=False,
    print_snippet=False,
    lang="en",
    stamp=None,
):
    """Execute (or dry-run/print) Gemini CLI MCP registration in ``~/.gemini/settings.json``."""
    return _plan_mcp(
        target=TARGET_MCP_GEMINI,
        client_label="Gemini CLI",
        default_path_fn=gemini_settings_path,
        path=path,
        command=command,
        uninstall=uninstall,
        force=force,
        dry_run=dry_run,
        print_snippet=print_snippet,
        lang=lang,
        stamp=stamp,
    )


def plan_mcp_windsurf(
    *,
    path=None,
    command=DEFAULT_MCP_COMMAND,
    uninstall=False,
    force=False,
    dry_run=False,
    print_snippet=False,
    lang="en",
    stamp=None,
):
    """Execute (or dry-run/print) Windsurf MCP registration in ``~/.codeium/windsurf/mcp_config.json``."""
    return _plan_mcp(
        target=TARGET_MCP_WINDSURF,
        client_label="Windsurf",
        default_path_fn=windsurf_mcp_config_path,
        path=path,
        command=command,
        uninstall=uninstall,
        force=force,
        dry_run=dry_run,
        print_snippet=print_snippet,
        lang=lang,
        stamp=stamp,
    )


def plan_mcp_claude_desktop(
    *,
    path=None,
    command=DEFAULT_MCP_COMMAND,
    uninstall=False,
    force=False,
    dry_run=False,
    print_snippet=False,
    lang="en",
    stamp=None,
):
    """Execute (or dry-run/print) Claude Desktop MCP registration in ``claude_desktop_config.json``."""
    return _plan_mcp(
        target=TARGET_MCP_CLAUDE_DESKTOP,
        client_label="Claude Desktop",
        default_path_fn=claude_desktop_mcp_config_path,
        path=path,
        command=command,
        uninstall=uninstall,
        force=force,
        dry_run=dry_run,
        print_snippet=print_snippet,
        lang=lang,
        stamp=stamp,
    )


def plan_mcp_opencode(
    *,
    path=None,
    command=DEFAULT_MCP_COMMAND,
    uninstall=False,
    force=False,
    dry_run=False,
    print_snippet=False,
    lang="en",
    stamp=None,
):
    """Execute (or dry-run/print) OpenCode MCP registration in ``opencode.json``."""
    return _plan_mcp(
        target=TARGET_MCP_OPENCODE,
        client_label="OpenCode",
        default_path_fn=opencode_mcp_config_path,
        path=path,
        command=command,
        uninstall=uninstall,
        force=force,
        dry_run=dry_run,
        print_snippet=print_snippet,
        lang=lang,
        stamp=stamp,
        container_key="mcp",
        invalid_container_state="invalid_mcp_config",
        invalid_container_key="invalid_mcp_config",
        uninstall_external_key="opencode_mcp_uninstall_external",
        refuse_external_key="opencode_mcp_refuse_external",
        entry_builder=build_opencode_mcp_entry,
        snippet_renderer=render_opencode_mcp_snippet,
        command_extractor=extract_opencode_mcp_command,
        managed_checker=is_tokens_managed_opencode_mcp_entry,
    )


def plan_mcp_cline(
    *,
    path=None,
    command=DEFAULT_MCP_COMMAND,
    uninstall=False,
    force=False,
    dry_run=False,
    print_snippet=False,
    lang="en",
    stamp=None,
):
    """Execute (or dry-run/print) Cline VS Code MCP registration in ``cline_mcp_settings.json``."""
    return _plan_mcp(
        target=TARGET_MCP_CLINE,
        client_label="Cline",
        default_path_fn=cline_mcp_config_path,
        path=path,
        command=command,
        uninstall=uninstall,
        force=force,
        dry_run=dry_run,
        print_snippet=print_snippet,
        lang=lang,
        stamp=stamp,
    )


def plan_mcp_roo(
    *,
    path=None,
    command=DEFAULT_MCP_COMMAND,
    uninstall=False,
    force=False,
    dry_run=False,
    print_snippet=False,
    lang="en",
    stamp=None,
):
    """Execute (or dry-run/print) Roo Code VS Code MCP registration in ``mcp_settings.json``."""
    return _plan_mcp(
        target=TARGET_MCP_ROO,
        client_label="Roo Code",
        default_path_fn=roo_mcp_config_path,
        path=path,
        command=command,
        uninstall=uninstall,
        force=force,
        dry_run=dry_run,
        print_snippet=print_snippet,
        lang=lang,
        stamp=stamp,
    )


def plan_mcp_antigravity(
    *,
    path=None,
    command=DEFAULT_MCP_COMMAND,
    uninstall=False,
    force=False,
    dry_run=False,
    print_snippet=False,
    lang="en",
    stamp=None,
):
    """Execute (or dry-run/print) Google Antigravity MCP registration in ``~/.gemini/config/mcp_config.json``."""
    return _plan_mcp(
        target=TARGET_MCP_ANTIGRAVITY,
        client_label="Antigravity",
        default_path_fn=antigravity_mcp_config_path,
        path=path,
        command=command,
        uninstall=uninstall,
        force=force,
        dry_run=dry_run,
        print_snippet=print_snippet,
        lang=lang,
        stamp=stamp,
    )


def plan_mcp_codex(
    *,
    path=None,
    command=DEFAULT_MCP_COMMAND,
    uninstall=False,
    force=False,
    dry_run=False,
    print_snippet=False,
    lang="en",
    stamp=None,
):
    """Execute (or dry-run/print) Codex CLI ``[mcp_servers.tokens]`` setup/uninstall."""
    target_path = codex_mcp_config_path() if path is None else os.fspath(path)
    desired_cmd = DEFAULT_MCP_COMMAND if command is None else validate_codex_mcp_command(command)
    block_lf = render_codex_mcp_block(desired_cmd)

    if print_snippet:
        return _result(
            action="print",
            target=TARGET_MCP_CODEX,
            state="printed",
            path=target_path,
            command=desired_cmd,
            settings_exists=os.path.lexists(target_path),
            dry_run=False,
            forced=force,
            message=_text(lang, "printed", target=TARGET_MCP_CODEX),
            extra={"snippet": block_lf},
        )

    action = "uninstall" if uninstall else "install"
    exists, raw, mode, err_state, err_detail = _read_text_file(target_path)
    if err_state is not None:
        return _result(
            action=action,
            target=TARGET_MCP_CODEX,
            state=err_state,
            path=target_path,
            command=desired_cmd,
            settings_exists=exists,
            dry_run=dry_run,
            forced=force,
            message=_text(lang, err_state, path=target_path, error=err_detail),
            exit_code=1,
        )

    lines = _split_ascii_lines(raw, keepends=True)
    marker_state, marker_info = _find_managed_block(
        lines, CODEX_MCP_MARKER_START, CODEX_MCP_MARKER_END
    )
    if marker_state == "corrupt":
        return _result(
            action=action,
            target=TARGET_MCP_CODEX,
            state="invalid_markers",
            path=target_path,
            command=desired_cmd,
            settings_exists=exists,
            dry_run=dry_run,
            forced=force,
            message=_text(lang, "invalid_markers", path=target_path, reason=marker_info),
            exit_code=1,
        )

    write_mode = mode if (exists and mode is not None) else 0o600

    if uninstall:
        if not exists:
            return _result(
                action=action,
                target=TARGET_MCP_CODEX,
                state="not_configured",
                path=target_path,
                command=desired_cmd,
                settings_exists=False,
                dry_run=dry_run,
                forced=force,
                message=_text(lang, "codex_mcp_uninstall_missing", path=target_path),
            )
        if marker_state == "none":
            ext_kind, ext_info = _scan_external_codex_mcp_tokens(lines)
            if ext_kind != "none":
                prev_cmd = ext_info[2] if ext_kind == "single" else None
                return _result(
                    action=action,
                    target=TARGET_MCP_CODEX,
                    state="external_config",
                    path=target_path,
                    command=desired_cmd,
                    settings_exists=True,
                    dry_run=dry_run,
                    forced=force,
                    previous_command=prev_cmd,
                    message=_text(lang, "codex_mcp_uninstall_external", path=target_path),
                )
            return _result(
                action=action,
                target=TARGET_MCP_CODEX,
                state="not_configured",
                path=target_path,
                command=desired_cmd,
                settings_exists=True,
                dry_run=dry_run,
                forced=force,
                message=_text(lang, "codex_mcp_uninstall_not_configured", path=target_path),
            )

        start_idx, end_idx = marker_info
        prev_cmd = _extract_codex_mcp_command_from_lines(lines[start_idx:end_idx + 1])
        updated = _remove_managed_block(lines, start_idx, end_idx)
        diff = _format_text_diff(raw, updated, target_path)
        if dry_run:
            return _result(
                action=action,
                target=TARGET_MCP_CODEX,
                state="would_uninstall",
                path=target_path,
                command=desired_cmd,
                settings_exists=True,
                would_change=True,
                dry_run=True,
                forced=force,
                previous_command=prev_cmd,
                diff=diff,
                message=_text(lang, "codex_mcp_would_uninstall", path=target_path),
            )
        try:
            backup_path = _write_private_backup(target_path, stamp=stamp)
            _atomic_write_text(target_path, updated, mode=write_mode)
        except OSError as exc:
            return _result(
                action=action,
                target=TARGET_MCP_CODEX,
                state="write_failed",
                path=target_path,
                command=desired_cmd,
                settings_exists=True,
                dry_run=False,
                forced=force,
                previous_command=prev_cmd,
                message=_text(lang, "write_failed", path=target_path, error=str(exc)),
                exit_code=1,
            )
        return _result(
            action=action,
            target=TARGET_MCP_CODEX,
            state="uninstalled",
            path=target_path,
            command=desired_cmd,
            settings_exists=True,
            changed=True,
            would_change=True,
            dry_run=False,
            forced=force,
            backup_path=backup_path,
            previous_command=prev_cmd,
            diff=diff,
            message=_text(lang, "codex_mcp_uninstalled", path=target_path),
        )

    # Install path
    prev_cmd = None
    replacing = False
    if marker_state == "found":
        start_idx, end_idx = marker_info
        existing_block_lines = lines[start_idx:end_idx + 1]
        prev_cmd = _extract_codex_mcp_command_from_lines(existing_block_lines)
        if _normalize_block_lines(existing_block_lines) == block_lf.split("\n"):
            return _result(
                action=action,
                target=TARGET_MCP_CODEX,
                state="already_configured",
                path=target_path,
                command=desired_cmd,
                settings_exists=True,
                dry_run=dry_run,
                forced=force,
                previous_command=prev_cmd,
                message=_text(
                    lang,
                    "codex_mcp_already_configured",
                    path=target_path,
                    command=prev_cmd or desired_cmd,
                ),
            )
        updated = _replace_line_span(lines, start_idx, end_idx + 1, block_lf)
        replacing = True
    else:
        ext_kind, ext_info = _scan_external_codex_mcp_tokens(lines)
        if ext_kind == "ambiguous":
            return _result(
                action=action,
                target=TARGET_MCP_CODEX,
                state="conflict",
                path=target_path,
                command=desired_cmd,
                settings_exists=True,
                dry_run=dry_run,
                forced=force,
                message=_text(lang, "codex_mcp_ambiguous_external", path=target_path),
                exit_code=1,
            )
        if ext_kind == "single":
            tbl_start, tbl_end, prev_cmd = ext_info
            if not force:
                return _result(
                    action=action,
                    target=TARGET_MCP_CODEX,
                    state="conflict",
                    path=target_path,
                    command=desired_cmd,
                    settings_exists=True,
                    dry_run=dry_run,
                    forced=False,
                    previous_command=prev_cmd,
                    message=_text(lang, "codex_mcp_refuse_external", path=target_path),
                    exit_code=1,
                )
            updated = _replace_line_span(
                lines, tbl_start, tbl_end, block_lf, keep_trailing_blank=True
            )
            replacing = True
        else:
            updated = _append_managed_block(raw, block_lf)

    diff = _format_text_diff(raw, updated, target_path)
    if dry_run:
        msg_key = "codex_mcp_would_replace" if replacing else "codex_mcp_would_install"
        return _result(
            action=action,
            target=TARGET_MCP_CODEX,
            state="would_replace" if replacing else "would_install",
            path=target_path,
            command=desired_cmd,
            settings_exists=exists,
            would_change=True,
            dry_run=True,
            forced=force,
            previous_command=prev_cmd,
            diff=diff,
            message=_text(lang, msg_key, path=target_path),
        )

    backup_path = None
    try:
        if exists:
            backup_path = _write_private_backup(target_path, stamp=stamp)
        _atomic_write_text(target_path, updated, mode=write_mode)
    except OSError as exc:
        return _result(
            action=action,
            target=TARGET_MCP_CODEX,
            state="write_failed",
            path=target_path,
            command=desired_cmd,
            settings_exists=exists,
            dry_run=False,
            forced=force,
            backup_path=backup_path,
            previous_command=prev_cmd,
            message=_text(lang, "write_failed", path=target_path, error=str(exc)),
            exit_code=1,
        )
    return _result(
        action=action,
        target=TARGET_MCP_CODEX,
        state="installed",
        path=target_path,
        command=desired_cmd,
        settings_exists=True,
        changed=True,
        would_change=True,
        dry_run=False,
        forced=force,
        backup_path=backup_path,
        previous_command=prev_cmd,
        diff=diff,
        message=_text(lang, "codex_mcp_installed", path=target_path),
    )


def _plan_script(
    *,
    target,
    marker,
    default_path_fn,
    render_fn,
    path=None,
    command=DEFAULT_LINE_COMMAND,
    uninstall=False,
    force=False,
    dry_run=False,
    print_snippet=False,
    lang="en",
    stamp=None,
):
    """Execute (or dry-run/print) managed executable script setup/uninstall."""
    target_path = default_path_fn() if path is None else os.fspath(path)
    desired_cmd = DEFAULT_LINE_COMMAND if command is None else validate_shell_command(command)
    rendered = render_fn(desired_cmd)

    if print_snippet:
        return _result(
            action="print",
            target=target,
            state="printed",
            path=target_path,
            command=desired_cmd,
            settings_exists=os.path.lexists(target_path),
            dry_run=False,
            forced=force,
            message=_text(lang, "printed", target=target),
            extra={"snippet": rendered.rstrip("\n")},
        )

    action = "uninstall" if uninstall else "install"
    exists, raw, mode, err_state, err_detail = _read_text_file(target_path)
    if err_state is not None:
        return _result(
            action=action,
            target=target,
            state=err_state,
            path=target_path,
            command=desired_cmd,
            settings_exists=exists,
            dry_run=dry_run,
            forced=force,
            message=_text(lang, err_state, path=target_path, error=err_detail),
            exit_code=1,
        )

    is_managed = exists and is_tokens_managed_script(raw, marker)
    prev_cmd = _extract_script_command(raw) if is_managed else None

    if uninstall:
        if not exists:
            return _result(
                action=action,
                target=target,
                state="not_configured",
                path=target_path,
                command=desired_cmd,
                settings_exists=False,
                dry_run=dry_run,
                forced=force,
                message=_text(lang, f"{target}_uninstall_missing", path=target_path),
            )
        if not is_managed:
            return _result(
                action=action,
                target=target,
                state="external_config",
                path=target_path,
                command=desired_cmd,
                settings_exists=True,
                dry_run=dry_run,
                forced=force,
                message=_text(lang, f"{target}_uninstall_external", path=target_path),
            )
        diff = _format_text_diff(raw, "", target_path)
        if dry_run:
            return _result(
                action=action,
                target=target,
                state="would_uninstall",
                path=target_path,
                command=desired_cmd,
                settings_exists=True,
                would_change=True,
                dry_run=True,
                forced=force,
                previous_command=prev_cmd,
                diff=diff,
                message=_text(lang, f"{target}_would_uninstall", path=target_path),
            )
        try:
            backup_path = _write_private_backup(target_path, stamp=stamp)
            os.unlink(target_path)
        except OSError as exc:
            return _result(
                action=action,
                target=target,
                state="write_failed",
                path=target_path,
                command=desired_cmd,
                settings_exists=True,
                dry_run=False,
                forced=force,
                previous_command=prev_cmd,
                message=_text(lang, "write_failed", path=target_path, error=str(exc)),
                exit_code=1,
            )
        return _result(
            action=action,
            target=target,
            state="uninstalled",
            path=target_path,
            command=desired_cmd,
            settings_exists=False,
            changed=True,
            would_change=True,
            dry_run=False,
            forced=force,
            backup_path=backup_path,
            previous_command=prev_cmd,
            diff=diff,
            message=_text(lang, f"{target}_uninstalled", path=target_path),
        )

    # Install path
    if is_managed:
        is_executable = os.name != "posix" or (mode is not None and bool(mode & stat.S_IXUSR))
        if raw == rendered and is_executable:
            return _result(
                action=action,
                target=target,
                state="already_configured",
                path=target_path,
                command=desired_cmd,
                settings_exists=True,
                dry_run=dry_run,
                forced=force,
                previous_command=prev_cmd,
                message=_text(
                    lang,
                    f"{target}_already_configured",
                    path=target_path,
                    command=prev_cmd or desired_cmd,
                ),
            )
    if exists and not is_managed and not force:
        return _result(
            action=action,
            target=target,
            state="conflict",
            path=target_path,
            command=desired_cmd,
            settings_exists=True,
            dry_run=dry_run,
            forced=False,
            message=_text(lang, f"{target}_refuse_external", path=target_path),
            exit_code=1,
        )

    diff = _format_text_diff(raw, rendered, target_path)
    replacing = exists
    if dry_run:
        msg_key = f"{target}_would_replace" if replacing else f"{target}_would_install"
        return _result(
            action=action,
            target=target,
            state="would_replace" if replacing else "would_install",
            path=target_path,
            command=desired_cmd,
            settings_exists=exists,
            would_change=True,
            dry_run=True,
            forced=force,
            previous_command=prev_cmd,
            diff=diff,
            message=_text(lang, msg_key, path=target_path),
        )

    backup_path = None
    try:
        if exists:
            backup_path = _write_private_backup(target_path, stamp=stamp)
        _atomic_write_text(target_path, rendered, mode=0o755)
    except OSError as exc:
        return _result(
            action=action,
            target=target,
            state="write_failed",
            path=target_path,
            command=desired_cmd,
            settings_exists=exists,
            dry_run=False,
            forced=force,
            backup_path=backup_path,
            previous_command=prev_cmd,
            message=_text(lang, "write_failed", path=target_path, error=str(exc)),
            exit_code=1,
        )
    return _result(
        action=action,
        target=target,
        state="installed",
        path=target_path,
        command=desired_cmd,
        settings_exists=True,
        changed=True,
        would_change=True,
        dry_run=False,
        forced=force,
        backup_path=backup_path,
        previous_command=prev_cmd,
        diff=diff,
        message=_text(lang, f"{target}_installed", path=target_path),
    )


def plan_swiftbar(
    *,
    path=None,
    command=DEFAULT_LINE_COMMAND,
    uninstall=False,
    force=False,
    dry_run=False,
    print_snippet=False,
    lang="en",
    stamp=None,
):
    """Execute (or dry-run/print) SwiftBar/xbar menu bar plugin setup/uninstall."""
    return _plan_script(
        target=TARGET_SWIFTBAR,
        marker=SWIFTBAR_MARKER,
        default_path_fn=swiftbar_script_path,
        render_fn=render_swiftbar_script,
        path=path,
        command=command,
        uninstall=uninstall,
        force=force,
        dry_run=dry_run,
        print_snippet=print_snippet,
        lang=lang,
        stamp=stamp,
    )


def plan_raycast(
    *,
    path=None,
    command=DEFAULT_LINE_COMMAND,
    uninstall=False,
    force=False,
    dry_run=False,
    print_snippet=False,
    lang="en",
    stamp=None,
):
    """Execute (or dry-run/print) Raycast Script Command setup/uninstall."""
    return _plan_script(
        target=TARGET_RAYCAST,
        marker=RAYCAST_MARKER,
        default_path_fn=raycast_script_path,
        render_fn=render_raycast_script,
        path=path,
        command=command,
        uninstall=uninstall,
        force=force,
        dry_run=dry_run,
        print_snippet=print_snippet,
        lang=lang,
        stamp=stamp,
    )


def plan_sketchybar(
    *,
    path=None,
    command=DEFAULT_LINE_COMMAND,
    uninstall=False,
    force=False,
    dry_run=False,
    print_snippet=False,
    lang="en",
    stamp=None,
):
    """Execute (or dry-run/print) SketchyBar plugin setup/uninstall."""
    return _plan_script(
        target=TARGET_SKETCHYBAR,
        marker=SKETCHYBAR_MARKER,
        default_path_fn=sketchybar_script_path,
        render_fn=render_sketchybar_script,
        path=path,
        command=command,
        uninstall=uninstall,
        force=force,
        dry_run=dry_run,
        print_snippet=print_snippet,
        lang=lang,
        stamp=stamp,
    )


def plan_waybar(
    *,
    path=None,
    command=DEFAULT_LINE_COMMAND,
    uninstall=False,
    force=False,
    dry_run=False,
    print_snippet=False,
    lang="en",
    stamp=None,
):
    """Execute (or dry-run/print) Waybar JSON module script setup/uninstall."""
    exit_code, payload = _plan_script(
        target=TARGET_WAYBAR,
        marker=WAYBAR_MARKER,
        default_path_fn=waybar_script_path,
        render_fn=render_waybar_script,
        path=path,
        command=command,
        uninstall=uninstall,
        force=force,
        dry_run=dry_run,
        print_snippet=print_snippet,
        lang=lang,
        stamp=stamp,
    )
    if payload.get("state") in (
        "printed", "installed", "already_configured", "would_install", "would_replace"
    ):
        payload["config_snippet"] = render_waybar_config_snippet(payload["path"])
    return exit_code, payload


def _status_claude_settings_path():
    """Resolve Claude settings.json without eagerly importing doctor/config."""
    doctor_mod = sys.modules.get("tokens_cli.doctor")
    if doctor_mod is not None:
        return doctor_mod.claude_settings_path()
    config_mod = sys.modules.get("tokens_cli.config")
    if config_mod is not None:
        return os.path.join(
            os.path.dirname(config_mod.CLAUDE_PROJECTS),
            "settings.json",
        )
    cfg_dir = os.environ.get("CLAUDE_CONFIG_DIR", "").strip()
    if cfg_dir:
        return os.path.join(os.path.expanduser(cfg_dir), "settings.json")
    return os.path.join(os.path.expanduser("~"), ".claude", "settings.json")


def _env_has_value(name):
    return bool(os.environ.get(name, "").strip())


def _recommended_command(target, state):
    if state == STATUS_STATE_CONFIGURED:
        return f"tokens setup {target} --uninstall"
    if state == STATUS_STATE_CONFLICT:
        return f"tokens setup {target} --force --dry-run"
    if state == STATUS_STATE_AVAILABLE:
        return f"tokens setup {target} --dry-run"
    return None


def _suggested_command(target, state):
    if state == STATUS_STATE_AVAILABLE:
        return f"tokens setup {target}"
    if state == STATUS_STATE_CONFLICT:
        return f"tokens setup {target} --dry-run"
    return None


def _host_detected(*, has_override, host_dirs=(), binary=None, which=None):
    if has_override:
        return True
    for directory in host_dirs:
        if directory and os.path.isdir(directory):
            return True
    which_fn = (globals().get("shutil") or __getattr__("shutil")).which if which is None else which
    if binary and which_fn(binary):
        return True
    return False


def _inspect_claude_statusline_state(which=None):
    path = _status_claude_settings_path()
    exists, data, _mode, err_state, _err_detail = _read_json_file(path)
    if err_state is not None:
        return STATUS_STATE_CONFLICT
    if exists:
        if "statusLine" not in data:
            return STATUS_STATE_AVAILABLE
        if is_tokens_managed_statusline(data.get("statusLine")):
            return STATUS_STATE_CONFIGURED
        return STATUS_STATE_CONFLICT
    has_override = _env_has_value("CLAUDE_CONFIG_DIR")
    if _host_detected(
        has_override=has_override,
        host_dirs=(os.path.dirname(path),),
        binary="claude",
        which=which,
    ):
        return STATUS_STATE_AVAILABLE
    return STATUS_STATE_NOT_DETECTED


def _inspect_json_mcp_state(
    path,
    *,
    has_override,
    host_dirs,
    binary,
    which=None,
    container_key="mcpServers",
    managed_checker=is_tokens_managed_mcp_entry,
):
    exists, data, _mode, err_state, _err_detail = _read_json_file(path)
    if err_state is not None:
        return STATUS_STATE_CONFLICT
    if exists:
        if container_key in data:
            servers = data.get(container_key)
            if not isinstance(servers, dict):
                return STATUS_STATE_CONFLICT
            if MCP_SERVER_NAME in servers:
                if managed_checker(servers.get(MCP_SERVER_NAME)):
                    return STATUS_STATE_CONFIGURED
                return STATUS_STATE_CONFLICT
        return STATUS_STATE_AVAILABLE
    if _host_detected(
        has_override=has_override,
        host_dirs=host_dirs,
        binary=binary,
        which=which,
    ):
        return STATUS_STATE_AVAILABLE
    return STATUS_STATE_NOT_DETECTED


def _inspect_toml_block_state(
    path,
    start_marker,
    end_marker,
    ext_scanner,
    *,
    has_override,
    host_dirs,
    binary,
    which=None,
):
    exists, raw, _mode, err_state, _err_detail = _read_text_file(path)
    if err_state is not None:
        return STATUS_STATE_CONFLICT
    if exists:
        lines = _split_ascii_lines(raw, keepends=True)
        marker_state, _marker_info = _find_managed_block(lines, start_marker, end_marker)
        if marker_state == "corrupt":
            return STATUS_STATE_CONFLICT
        if marker_state == "found":
            return STATUS_STATE_CONFIGURED
        ext_kind, _ext_info = ext_scanner(lines)
        if ext_kind != "none":
            return STATUS_STATE_CONFLICT
        return STATUS_STATE_AVAILABLE
    if _host_detected(
        has_override=has_override,
        host_dirs=host_dirs,
        binary=binary,
        which=which,
    ):
        return STATUS_STATE_AVAILABLE
    return STATUS_STATE_NOT_DETECTED


def _inspect_tmux_state(which=None):
    path = tmux_config_path()
    exists, raw, _mode, err_state, _err_detail = _read_text_file(path)
    if err_state is not None:
        return STATUS_STATE_CONFLICT
    if exists:
        lines = _split_ascii_lines(raw, keepends=True)
        marker_state, _marker_info = _find_managed_block(
            lines, TMUX_MARKER_START, TMUX_MARKER_END
        )
        if marker_state == "corrupt":
            return STATUS_STATE_CONFLICT
        if marker_state == "found":
            return STATUS_STATE_CONFIGURED
        if _scan_external_tmux_tokens(lines) is not None:
            return STATUS_STATE_CONFLICT
        return STATUS_STATE_AVAILABLE
    home = os.path.expanduser("~")
    if _host_detected(
        has_override=_env_has_value("TOKENS_TMUX_CONF"),
        host_dirs=(os.path.join(home, ".config", "tmux"),),
        binary="tmux",
        which=which,
    ):
        return STATUS_STATE_AVAILABLE
    return STATUS_STATE_NOT_DETECTED


def _inspect_script_state(
    path,
    marker,
    *,
    has_override,
    host_dirs,
    binary=None,
    which=None,
):
    exists, raw, _mode, err_state, _err_detail = _read_text_file(path)
    if err_state is not None:
        return STATUS_STATE_CONFLICT
    if exists:
        if is_tokens_managed_script(raw, marker):
            return STATUS_STATE_CONFIGURED
        return STATUS_STATE_CONFLICT
    if _host_detected(
        has_override=has_override,
        host_dirs=host_dirs,
        binary=binary,
        which=which,
    ):
        return STATUS_STATE_AVAILABLE
    return STATUS_STATE_NOT_DETECTED


def inspect_setup_status(*, which=None, category=None, fix_hints=False):
    """Inspect all 17 setup targets strictly read-only without exposing paths or secrets.

    Optionally filter by *category* (``"statusbar"`` or ``"mcp"``).
    When *fix_hints* is true, attach ``suggested_command`` per target and a
    top-level ``next_commands`` list for ``available`` and ``conflict`` items.
    Returns a JSON-safe summary dictionary conforming to ``schema: 1``.
    """
    if category not in (None, STATUS_CATEGORY_STATUSBAR, STATUS_CATEGORY_MCP):
        raise ValueError(f"unsupported setup status category: {category!r}")
    home = os.path.expanduser("~")
    xdg = _xdg_config_home()
    swift_dir = swiftbar_plugins_dir()
    ray_dir = raycast_scripts_dir()
    sketchy_dir = sketchybar_plugins_dir()
    way_dir = waybar_scripts_dir()
    claude_desktop_path = claude_desktop_mcp_config_path()
    opencode_path = opencode_mcp_config_path()
    cline_path = cline_mcp_config_path()
    cline_settings_dir = os.path.dirname(cline_path)
    roo_path = roo_mcp_config_path()
    roo_settings_dir = os.path.dirname(roo_path)

    specs = (
        (
            TARGET_CLAUDE_STATUSLINE,
            STATUS_CATEGORY_STATUSBAR,
            lambda: _inspect_claude_statusline_state(which=which),
        ),
        (
            TARGET_STARSHIP,
            STATUS_CATEGORY_STATUSBAR,
            lambda: _inspect_toml_block_state(
                starship_config_path(),
                STARSHIP_MARKER_START,
                STARSHIP_MARKER_END,
                _scan_external_starship_tokens,
                has_override=_env_has_value("STARSHIP_CONFIG"),
                host_dirs=(),
                binary="starship",
                which=which,
            ),
        ),
        (
            TARGET_TMUX,
            STATUS_CATEGORY_STATUSBAR,
            lambda: _inspect_tmux_state(which=which),
        ),
        (
            TARGET_SWIFTBAR,
            STATUS_CATEGORY_STATUSBAR,
            lambda: _inspect_script_state(
                swiftbar_script_path(),
                SWIFTBAR_MARKER,
                has_override=_env_has_value("TOKENS_SWIFTBAR_DIR"),
                host_dirs=(
                    swift_dir,
                    os.path.join(home, "Library", "Application Support", "SwiftBar"),
                    os.path.join(home, "Library", "Application Support", "xbar"),
                ),
                binary=None,
                which=which,
            ),
        ),
        (
            TARGET_RAYCAST,
            STATUS_CATEGORY_STATUSBAR,
            lambda: _inspect_script_state(
                raycast_script_path(),
                RAYCAST_MARKER,
                has_override=_env_has_value("TOKENS_RAYCAST_DIR"),
                host_dirs=(ray_dir,),
                binary="raycast",
                which=which,
            ),
        ),
        (
            TARGET_SKETCHYBAR,
            STATUS_CATEGORY_STATUSBAR,
            lambda: _inspect_script_state(
                sketchybar_script_path(),
                SKETCHYBAR_MARKER,
                has_override=_env_has_value("TOKENS_SKETCHYBAR_DIR"),
                host_dirs=(sketchy_dir, os.path.join(xdg, "sketchybar")),
                binary="sketchybar",
                which=which,
            ),
        ),
        (
            TARGET_WAYBAR,
            STATUS_CATEGORY_STATUSBAR,
            lambda: _inspect_script_state(
                waybar_script_path(),
                WAYBAR_MARKER,
                has_override=_env_has_value("TOKENS_WAYBAR_DIR"),
                host_dirs=(way_dir, os.path.join(xdg, "waybar")),
                binary="waybar",
                which=which,
            ),
        ),
        (
            TARGET_MCP_CLAUDE,
            STATUS_CATEGORY_MCP,
            lambda: _inspect_json_mcp_state(
                claude_mcp_config_path(),
                has_override=_env_has_value("TOKENS_CLAUDE_MCP_CONFIG")
                or _env_has_value("CLAUDE_CONFIG_DIR"),
                host_dirs=(os.path.join(home, ".claude"),),
                binary="claude",
                which=which,
            ),
        ),
        (
            TARGET_MCP_CURSOR,
            STATUS_CATEGORY_MCP,
            lambda: _inspect_json_mcp_state(
                cursor_mcp_config_path(),
                has_override=_env_has_value("TOKENS_CURSOR_MCP_CONFIG"),
                host_dirs=(os.path.join(home, ".cursor"),),
                binary="cursor",
                which=which,
            ),
        ),
        (
            TARGET_MCP_CODEX,
            STATUS_CATEGORY_MCP,
            lambda: _inspect_toml_block_state(
                codex_mcp_config_path(),
                CODEX_MCP_MARKER_START,
                CODEX_MCP_MARKER_END,
                _scan_external_codex_mcp_tokens,
                has_override=_env_has_value("TOKENS_CODEX_CONFIG")
                or _env_has_value("CODEX_HOME"),
                host_dirs=(os.path.dirname(codex_mcp_config_path()),),
                binary="codex",
                which=which,
            ),
        ),
        (
            TARGET_MCP_GEMINI,
            STATUS_CATEGORY_MCP,
            lambda: _inspect_json_mcp_state(
                gemini_settings_path(),
                has_override=_env_has_value("TOKENS_GEMINI_SETTINGS"),
                host_dirs=(os.path.join(home, ".gemini"),),
                binary="gemini",
                which=which,
            ),
        ),
        (
            TARGET_MCP_WINDSURF,
            STATUS_CATEGORY_MCP,
            lambda: _inspect_json_mcp_state(
                windsurf_mcp_config_path(),
                has_override=_env_has_value("TOKENS_WINDSURF_MCP_CONFIG"),
                host_dirs=(
                    os.path.join(home, ".codeium", "windsurf"),
                    os.path.join(home, ".codeium"),
                ),
                binary="windsurf",
                which=which,
            ),
        ),
        (
            TARGET_MCP_CLAUDE_DESKTOP,
            STATUS_CATEGORY_MCP,
            lambda: _inspect_json_mcp_state(
                claude_desktop_path,
                has_override=_env_has_value("CLAUDE_DESKTOP_CONFIG_PATH"),
                host_dirs=(os.path.dirname(claude_desktop_path),),
                binary=None,
                which=which,
            ),
        ),
        (
            TARGET_MCP_OPENCODE,
            STATUS_CATEGORY_MCP,
            lambda: _inspect_json_mcp_state(
                opencode_path,
                has_override=_env_has_value("OPENCODE_CONFIG_PATH")
                or _env_has_value("OPENCODE_CONFIG_DIR"),
                host_dirs=(os.path.dirname(opencode_path),),
                binary="opencode",
                which=which,
                container_key="mcp",
                managed_checker=is_tokens_managed_opencode_mcp_entry,
            ),
        ),
        (
            TARGET_MCP_CLINE,
            STATUS_CATEGORY_MCP,
            lambda: _inspect_json_mcp_state(
                cline_path,
                has_override=_env_has_value("CLINE_MCP_SETTINGS_PATH"),
                host_dirs=(cline_settings_dir, os.path.dirname(cline_settings_dir)),
                binary=None,
                which=which,
            ),
        ),
        (
            TARGET_MCP_ROO,
            STATUS_CATEGORY_MCP,
            lambda: _inspect_json_mcp_state(
                roo_path,
                has_override=_env_has_value("ROO_MCP_SETTINGS_PATH"),
                host_dirs=(roo_settings_dir, os.path.dirname(roo_settings_dir)),
                binary=None,
                which=which,
            ),
        ),
        (
            TARGET_MCP_ANTIGRAVITY,
            STATUS_CATEGORY_MCP,
            lambda: _inspect_json_mcp_state(
                antigravity_mcp_config_path(),
                has_override=_env_has_value("TOKENS_ANTIGRAVITY_MCP_CONFIG"),
                host_dirs=(
                    os.path.join(home, ".gemini", "antigravity"),
                    os.path.join(home, ".gemini", "antigravity-cli"),
                ),
                binary="agy",
                which=which,
            ),
        ),
    )

    counts = {
        STATUS_STATE_CONFIGURED: 0,
        STATUS_STATE_AVAILABLE: 0,
        STATUS_STATE_CONFLICT: 0,
        STATUS_STATE_NOT_DETECTED: 0,
    }
    targets = []
    next_commands = []
    for target_name, target_category, inspector in specs:
        if category is not None and target_category != category:
            continue
        state = inspector()
        counts[state] += 1
        entry = {
            "target": target_name,
            "category": target_category,
            "state": state,
            "recommended_command": _recommended_command(target_name, state),
        }
        if fix_hints:
            suggested = _suggested_command(target_name, state)
            entry["suggested_command"] = suggested
            if suggested is not None:
                next_commands.append(suggested)
        targets.append(entry)

    payload = {
        "schema": STATUS_SCHEMA_VERSION,
        "command": "setup status",
        "summary": {
            "total": len(targets),
            "configured": counts[STATUS_STATE_CONFIGURED],
            "available": counts[STATUS_STATE_AVAILABLE],
            "conflict": counts[STATUS_STATE_CONFLICT],
            "not_detected": counts[STATUS_STATE_NOT_DETECTED],
        },
        "targets": targets,
    }
    if fix_hints:
        payload["next_commands"] = next_commands
    return payload


def _stream_supports_unicode(stream):
    encoding = getattr(stream, "encoding", None) or "utf-8"
    try:
        "✓○!·".encode(encoding)
    except (LookupError, UnicodeEncodeError):
        return False
    return True


def _status_icon(state, *, unicode_ok=True):
    if unicode_ok:
        return {
            STATUS_STATE_CONFIGURED: "✓",
            STATUS_STATE_AVAILABLE: "○",
            STATUS_STATE_CONFLICT: "!",
            STATUS_STATE_NOT_DETECTED: "·",
        }[state]
    return {
        STATUS_STATE_CONFIGURED: "[+]",
        STATUS_STATE_AVAILABLE: "[o]",
        STATUS_STATE_CONFLICT: "[!]",
        STATUS_STATE_NOT_DETECTED: "[-]",
    }[state]


def _display_width(text):
    return sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1 for ch in text)


def _pad_right(text, width):
    pad = max(0, width - _display_width(text))
    return text + (" " * pad)


def format_setup_status(report, *, lang="en", unicode_ok=True, fix_hints=False, strict=False):
    """Render a privacy-safe bilingual terminal summary for ``tokens setup status``."""
    summary = report["summary"]
    subtitle_key = "status_subtitle" if unicode_ok else "status_subtitle_ascii"
    summary_key = "status_summary" if unicode_ok else "status_summary_ascii"
    lines = [
        f"{_text(lang, 'status_title')} ({_text(lang, subtitle_key)})",
        "",
    ]

    groups = (
        (STATUS_CATEGORY_STATUSBAR, "status_cat_statusbar"),
        (STATUS_CATEGORY_MCP, "status_cat_mcp"),
    )
    name_width = max((len(item["target"]) for item in report["targets"]), default=12)
    label_map = {
        STATUS_STATE_CONFIGURED: _text(lang, "status_state_configured"),
        STATUS_STATE_AVAILABLE: _text(lang, "status_state_available"),
        STATUS_STATE_CONFLICT: _text(lang, "status_state_conflict"),
        STATUS_STATE_NOT_DETECTED: _text(lang, "status_state_not_detected"),
    }
    state_width = max(_display_width(lbl) for lbl in label_map.values())

    for category, heading_key in groups:
        rows = [item for item in report["targets"] if item["category"] == category]
        if not rows:
            continue
        lines.append(_text(lang, heading_key))
        for item in rows:
            state = item["state"]
            icon = _status_icon(state, unicode_ok=unicode_ok)
            label = label_map[state]
            rec = item.get("recommended_command")
            if rec:
                lines.append(
                    f"  {icon} {item['target']:<{name_width}}  {_pad_right(label, state_width)}  {rec}"
                )
            else:
                lines.append(f"  {icon} {item['target']:<{name_width}}  {label}")
        lines.append("")

    lines.append(_text(lang, summary_key, **summary))

    if fix_hints:
        actionable = [
            item for item in report["targets"]
            if item["state"] in (STATUS_STATE_AVAILABLE, STATUS_STATE_CONFLICT)
        ]
        lines.append("")
        if not actionable:
            lines.append(_text(lang, "status_all_configured"))
        else:
            lines.append(_text(lang, "status_next_steps"))
            for item in actionable:
                target = item["target"]
                state = item["state"]
                cmd = item.get("suggested_command") or _suggested_command(target, state)
                if state == STATUS_STATE_AVAILABLE:
                    lines.append(
                        _text(
                            lang,
                            "status_hint_available",
                            cmd=cmd,
                            dry_run_cmd=f"tokens setup {target} --dry-run",
                        )
                    )
                else:
                    lines.append(_text(lang, "status_hint_conflict", cmd=cmd))

    if strict and summary["conflict"] > 0:
        lines.append("")
        lines.append(_text(lang, "status_strict_failed", conflict=summary["conflict"]))

    return "\n".join(lines) + "\n"


def _sanitize_single_line(value):
    return "".join(
        " " if (ch < " " or "\x7f" <= ch <= "\x9f" or ch in ("\u2028", "\u2029")) else ch
        for ch in str(value)
    )


def format_setup_export_script(
    report,
    *,
    shell=EXPORT_SHELL_BASH,
    lang="en",
    include_available=False,
):
    """Render a portable, read-only bootstrap script with zero local paths or secrets."""
    if shell not in EXPORT_SCRIPT_SHELLS:
        raise ValueError(f"unsupported export shell: {shell!r}")
    allowed_states = (
        (STATUS_STATE_CONFIGURED, STATUS_STATE_AVAILABLE)
        if include_available
        else (STATUS_STATE_CONFIGURED,)
    )
    selected = []
    conflicts = []
    for item in report.get("targets", ()):
        target = item.get("target")
        if target not in _EXPORT_SAFE_TARGETS:
            continue
        state = item.get("state")
        if state in allowed_states:
            selected.append(target)
        elif state == STATUS_STATE_CONFLICT:
            conflicts.append(target)

    scope_key = (
        "export_header_scope_all"
        if include_available
        else "export_header_scope_configured"
    )
    if shell == EXPORT_SHELL_BASH:
        lines = [
            "#!/usr/bin/env bash",
            "set -euo pipefail",
            f"# {_text(lang, 'export_header_title')}",
            f"# {_text(lang, scope_key)}",
            f"# {_text(lang, 'export_header_safety')}",
            f"# {_text(lang, 'export_header_usage_bash')}",
            "",
        ]
    else:
        lines = [
            '$ErrorActionPreference = "Stop"',
            f"# {_text(lang, 'export_header_title')}",
            f"# {_text(lang, scope_key)}",
            f"# {_text(lang, 'export_header_safety')}",
            f"# {_text(lang, 'export_header_usage_pwsh')}",
            "",
        ]

    if selected:
        for target in selected:
            lines.append(f"tokens setup {target}")
    else:
        lines.append(f"# {_text(lang, 'export_empty')}")

    if conflicts:
        lines.append("")
        lines.append(f"# {_text(lang, 'export_conflicts_heading')}")
        for target in conflicts:
            lines.append(f"# {_text(lang, 'export_conflict_item', target=target)}")

    return "\n".join(lines) + "\n"


def format_setup_export_uninstall_script(
    report,
    *,
    shell=EXPORT_SHELL_BASH,
    lang="en",
):
    """Render a safe, read-only rollback uninstall script with zero local paths or secrets."""
    if shell not in EXPORT_SCRIPT_SHELLS:
        raise ValueError(f"unsupported export shell: {shell!r}")
    selected = []
    conflicts = []
    for item in report.get("targets", ()):
        target = item.get("target")
        if target not in _EXPORT_SAFE_TARGETS:
            continue
        state = item.get("state")
        if state == STATUS_STATE_CONFIGURED:
            selected.append(target)
        elif state == STATUS_STATE_CONFLICT:
            conflicts.append(target)

    if shell == EXPORT_SHELL_BASH:
        lines = [
            "#!/usr/bin/env bash",
            "set -euo pipefail",
            f"# {_text(lang, 'export_uninstall_header_title')}",
            f"# {_text(lang, 'export_uninstall_header_scope')}",
            f"# {_text(lang, 'export_uninstall_header_safety')}",
            f"# {_text(lang, 'export_uninstall_header_usage_bash')}",
            "",
        ]
    else:
        lines = [
            '$ErrorActionPreference = "Stop"',
            f"# {_text(lang, 'export_uninstall_header_title')}",
            f"# {_text(lang, 'export_uninstall_header_scope')}",
            f"# {_text(lang, 'export_uninstall_header_safety')}",
            f"# {_text(lang, 'export_uninstall_header_usage_pwsh')}",
            "",
        ]

    if selected:
        for target in selected:
            lines.append(f"tokens setup {target} --uninstall")
    else:
        lines.append(f"# {_text(lang, 'export_uninstall_empty')}")

    if conflicts:
        lines.append("")
        lines.append(f"# {_text(lang, 'export_uninstall_conflicts_heading')}")
        for target in conflicts:
            lines.append(f"# {_text(lang, 'export_uninstall_conflict_item', target=target)}")

    return "\n".join(lines) + "\n"


_ANSI_OSC_RE = re.compile(r"(?:\x1b\]|\x9d)[^\x07\x1b\x9c]*(?:\x07|\x1b\\|\x9c|$)")
_ANSI_DCS_RE = re.compile(r"(?:\x1b[PX^_]|\x90|\x98|\x9e|\x9f)[^\x1b\x9c]*(?:\x1b\\|\x9c|$)")
_ANSI_CSI_RE = re.compile(r"(?:\x1b\[|\x9b)[0-?]*[ -/]*[@-~]")
_BIDI_CHARS = frozenset((
    "\u061c",
    "\u200e",
    "\u200f",
    "\u202a",
    "\u202b",
    "\u202c",
    "\u202d",
    "\u202e",
    "\u2066",
    "\u2067",
    "\u2068",
    "\u2069",
))


def _resolve_which(which=None):
    if which is not None:
        return which
    shutil_mod = globals().get("shutil") or __getattr__("shutil")
    return shutil_mod.which


def _strip_ansi_bidi_ctrl(value):
    text = _ANSI_OSC_RE.sub("", str(value))
    text = _ANSI_DCS_RE.sub("", text)
    text = _ANSI_CSI_RE.sub("", text)
    return "".join(
        " " if (
            ch < " "
            or "\x7f" <= ch <= "\x9f"
            or ch in ("\u2028", "\u2029")
            or ch in _BIDI_CHARS
        )
        else ch
        for ch in text
    )


def _escape_markdown_cell(value):
    cleaned = _strip_ansi_bidi_ctrl(value).strip()
    return cleaned.replace("\\", "\\\\").replace("|", "\\|")


def _valid_toml_header_line(stripped):
    """Validate a TOML table (`[...]`) or array-of-tables (`[[...]]`) header line."""
    is_array = stripped.startswith("[[")
    open_len = 2 if is_array else 1
    close_tok = "]]" if is_array else "]"
    i = open_len
    n = len(stripped)
    quote = None
    escaped = False
    found_close = -1
    while i < n:
        ch = stripped[i]
        if quote == '"':
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                quote = None
            i += 1
            continue
        if quote == "'":
            if ch == "'":
                quote = None
            i += 1
            continue
        if ch in ('"', "'"):
            quote = ch
            i += 1
            continue
        if ch == "#":
            return False
        if stripped[i:i + open_len] == close_tok:
            found_close = i
            break
        i += 1
    if quote is not None or found_close < 0:
        return False
    inner = stripped[open_len:found_close].strip()
    if not inner:
        return False
    rest = stripped[found_close + open_len:].strip()
    return not rest or rest.startswith("#")


def _check_toml_syntax_fallback(raw):
    """Pure-stdlib Python 3.9/3.10 TOML structural checker."""
    if raw.startswith("\ufeff"):
        raw = raw[1:]
    in_str = None
    escaped = False
    array_depth = 0
    for line in _split_ascii_lines(raw, keepends=True):
        if in_str is None:
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            if array_depth == 0:
                if stripped.startswith("["):
                    if not _valid_toml_header_line(stripped):
                        return False
                    continue
                if "=" not in stripped:
                    return False
                key_part, rhs = stripped.split("=", 1)
                if not key_part.strip():
                    return False
                rhs_stripped = rhs.strip()
                if not rhs_stripped or rhs_stripped.startswith("#"):
                    return False
        i = 0
        n = len(line)
        closed_triple_at = None
        while i < n:
            ch = line[i]
            if in_str in ('"""', "'''"):
                if line[i:i + 3] == in_str and not escaped:
                    qch = in_str[0]
                    # TOML allows 1 or 2 trailing quotes before closing triple-quote (e.g. `""""` / `"""""`).
                    run_end = i + 3
                    while run_end < n and line[run_end] == qch and (run_end - i) < 5:
                        run_end += 1
                    in_str = None
                    i = run_end
                    closed_triple_at = i
                    continue
                if in_str == '"""' and ch == "\\":
                    escaped = not escaped
                else:
                    escaped = False
                i += 1
                continue
            if in_str == '"':
                if escaped:
                    escaped = False
                elif ch == "\\":
                    escaped = True
                elif ch == '"':
                    in_str = None
                i += 1
                continue
            if in_str == "'":
                if ch == "'":
                    in_str = None
                i += 1
                continue
            if ch == "#":
                break
            if closed_triple_at is not None and array_depth == 0:
                if ch not in (" ", "\t", "\r", "\n"):
                    return False
            if line[i:i + 3] in ('"""', "'''"):
                in_str = line[i:i + 3]
                escaped = False
                i += 3
                continue
            if ch in ('"', "'"):
                in_str = ch
                escaped = False
                i += 1
                continue
            if ch == "[":
                array_depth += 1
            elif ch == "]":
                array_depth -= 1
                if array_depth < 0:
                    return False
            i += 1
        if in_str in ('"', "'"):
            return False
    return in_str is None and array_depth == 0


def _check_toml_syntax(raw):
    """Return True if *raw* passes TOML syntax validation, else False.

    Uses stdlib ``tomllib`` on Python 3.11+ and a hardened pure-stdlib fallback
    on Python 3.9/3.10.
    """
    if not isinstance(raw, str):
        return False
    if raw.startswith("\ufeff"):
        raw = raw[1:]
    try:
        import tomllib as _tomllib
    except ImportError:
        _tomllib = None
    if _tomllib is not None:
        try:
            _tomllib.loads(raw)
            return True
        except Exception:
            return False
    return _check_toml_syntax_fallback(raw)


def _doctor_finding(target, code, severity, lang, msg_key, fix_key, *, msg_kwargs=None, fix_kwargs=None):
    return {
        "target": target,
        "code": code,
        "severity": severity,
        "message": _text(lang, msg_key, **(msg_kwargs or {})),
        "fix_hint": _text(lang, fix_key, **(fix_kwargs or {})),
    }


def _diagnose_claude_statusline(target, lang):
    path = _status_claude_settings_path()
    exists, data, _mode, err_state, _err_detail = _read_json_file(path)
    if err_state == "unreadable":
        return DOCTOR_HEALTH_ERROR, [
            _doctor_finding(
                target, DOCTOR_CODE_UNREADABLE, DOCTOR_SEVERITY_ERROR,
                lang, "doctor_msg_unreadable", "doctor_fix_unreadable",
            )
        ]
    if err_state == "invalid_json":
        return DOCTOR_HEALTH_ERROR, [
            _doctor_finding(
                target, DOCTOR_CODE_INVALID_SYNTAX, DOCTOR_SEVERITY_ERROR,
                lang, "doctor_msg_invalid_json", "doctor_fix_repair_config",
                fix_kwargs={"target": target},
            )
        ]
    if err_state == "invalid_settings":
        return DOCTOR_HEALTH_ERROR, [
            _doctor_finding(
                target, DOCTOR_CODE_UNEXPECTED_SHAPE, DOCTOR_SEVERITY_ERROR,
                lang, "doctor_msg_unexpected_root", "doctor_fix_repair_config",
                fix_kwargs={"target": target},
            )
        ]
    if exists and "statusLine" in data:
        if is_tokens_managed_statusline(data.get("statusLine")):
            return DOCTOR_HEALTH_HEALTHY, []
        return DOCTOR_HEALTH_WARNING, [
            _doctor_finding(
                target, DOCTOR_CODE_CONFLICT, DOCTOR_SEVERITY_WARNING,
                lang, "doctor_msg_conflict", "doctor_fix_inspect_target",
                fix_kwargs={"target": target},
            )
        ]
    return DOCTOR_HEALTH_NOT_DETECTED, []


def _diagnose_json_mcp(
    target,
    path,
    lang,
    *,
    container_key="mcpServers",
    managed_checker=is_tokens_managed_mcp_entry,
):
    exists, data, _mode, err_state, _err_detail = _read_json_file(path)
    if err_state == "unreadable":
        return DOCTOR_HEALTH_ERROR, [
            _doctor_finding(
                target, DOCTOR_CODE_UNREADABLE, DOCTOR_SEVERITY_ERROR,
                lang, "doctor_msg_unreadable", "doctor_fix_unreadable",
            )
        ]
    if err_state == "invalid_json":
        return DOCTOR_HEALTH_ERROR, [
            _doctor_finding(
                target, DOCTOR_CODE_INVALID_SYNTAX, DOCTOR_SEVERITY_ERROR,
                lang, "doctor_msg_invalid_json", "doctor_fix_repair_config",
                fix_kwargs={"target": target},
            )
        ]
    if err_state == "invalid_settings":
        return DOCTOR_HEALTH_ERROR, [
            _doctor_finding(
                target, DOCTOR_CODE_UNEXPECTED_SHAPE, DOCTOR_SEVERITY_ERROR,
                lang, "doctor_msg_unexpected_root", "doctor_fix_repair_config",
                fix_kwargs={"target": target},
            )
        ]
    if exists and container_key in data:
        servers = data.get(container_key)
        if not isinstance(servers, dict):
            return DOCTOR_HEALTH_ERROR, [
                _doctor_finding(
                    target, DOCTOR_CODE_UNEXPECTED_SHAPE, DOCTOR_SEVERITY_ERROR,
                    lang, "doctor_msg_unexpected_container", "doctor_fix_repair_config",
                    msg_kwargs={"container": container_key},
                    fix_kwargs={"target": target},
                )
            ]
        if MCP_SERVER_NAME in servers:
            if managed_checker(servers.get(MCP_SERVER_NAME)):
                return DOCTOR_HEALTH_HEALTHY, []
            return DOCTOR_HEALTH_WARNING, [
                _doctor_finding(
                    target, DOCTOR_CODE_CONFLICT, DOCTOR_SEVERITY_WARNING,
                    lang, "doctor_msg_conflict", "doctor_fix_inspect_target",
                    fix_kwargs={"target": target},
                )
            ]
    return DOCTOR_HEALTH_NOT_DETECTED, []


def _diagnose_toml_block(target, path, start_marker, end_marker, ext_scanner, lang):
    exists, raw, _mode, err_state, _err_detail = _read_text_file(path)
    if err_state == "unreadable":
        return DOCTOR_HEALTH_ERROR, [
            _doctor_finding(
                target, DOCTOR_CODE_UNREADABLE, DOCTOR_SEVERITY_ERROR,
                lang, "doctor_msg_unreadable", "doctor_fix_unreadable",
            )
        ]
    if not exists:
        return DOCTOR_HEALTH_NOT_DETECTED, []
    lines = _split_ascii_lines(raw, keepends=True)
    marker_state, _marker_info = _find_managed_block(lines, start_marker, end_marker)
    if marker_state == "corrupt":
        return DOCTOR_HEALTH_ERROR, [
            _doctor_finding(
                target, DOCTOR_CODE_INVALID_SYNTAX, DOCTOR_SEVERITY_ERROR,
                lang, "doctor_msg_invalid_markers", "doctor_fix_repair_config",
                fix_kwargs={"target": target},
            )
        ]
    if not _check_toml_syntax(raw):
        return DOCTOR_HEALTH_ERROR, [
            _doctor_finding(
                target, DOCTOR_CODE_INVALID_SYNTAX, DOCTOR_SEVERITY_ERROR,
                lang, "doctor_msg_invalid_toml", "doctor_fix_repair_config",
                fix_kwargs={"target": target},
            )
        ]
    if marker_state == "found":
        return DOCTOR_HEALTH_HEALTHY, []
    ext_kind, _ext_info = ext_scanner(lines)
    if ext_kind != "none":
        return DOCTOR_HEALTH_WARNING, [
            _doctor_finding(
                target, DOCTOR_CODE_CONFLICT, DOCTOR_SEVERITY_WARNING,
                lang, "doctor_msg_conflict", "doctor_fix_inspect_target",
                fix_kwargs={"target": target},
            )
        ]
    return DOCTOR_HEALTH_NOT_DETECTED, []


def _diagnose_tmux(target, lang):
    path = tmux_config_path()
    exists, raw, _mode, err_state, _err_detail = _read_text_file(path)
    if err_state == "unreadable":
        return DOCTOR_HEALTH_ERROR, [
            _doctor_finding(
                target, DOCTOR_CODE_UNREADABLE, DOCTOR_SEVERITY_ERROR,
                lang, "doctor_msg_unreadable", "doctor_fix_unreadable",
            )
        ]
    if not exists:
        return DOCTOR_HEALTH_NOT_DETECTED, []
    lines = _split_ascii_lines(raw, keepends=True)
    marker_state, _marker_info = _find_managed_block(
        lines, TMUX_MARKER_START, TMUX_MARKER_END
    )
    if marker_state == "corrupt":
        return DOCTOR_HEALTH_ERROR, [
            _doctor_finding(
                target, DOCTOR_CODE_INVALID_SYNTAX, DOCTOR_SEVERITY_ERROR,
                lang, "doctor_msg_invalid_markers", "doctor_fix_repair_config",
                fix_kwargs={"target": target},
            )
        ]
    if marker_state == "found":
        return DOCTOR_HEALTH_HEALTHY, []
    if _scan_external_tmux_tokens(lines) is not None:
        return DOCTOR_HEALTH_WARNING, [
            _doctor_finding(
                target, DOCTOR_CODE_CONFLICT, DOCTOR_SEVERITY_WARNING,
                lang, "doctor_msg_conflict", "doctor_fix_inspect_target",
                fix_kwargs={"target": target},
            )
        ]
    return DOCTOR_HEALTH_NOT_DETECTED, []


def _diagnose_script(target, path, marker, lang):
    exists, raw, mode, err_state, _err_detail = _read_text_file(path)
    if err_state == "unreadable":
        return DOCTOR_HEALTH_ERROR, [
            _doctor_finding(
                target, DOCTOR_CODE_UNREADABLE, DOCTOR_SEVERITY_ERROR,
                lang, "doctor_msg_unreadable", "doctor_fix_unreadable",
            )
        ]
    if not exists:
        return DOCTOR_HEALTH_NOT_DETECTED, []
    if is_tokens_managed_script(raw, marker):
        if os.name == "posix" and mode is not None and not (mode & 0o111):
            return DOCTOR_HEALTH_WARNING, [
                _doctor_finding(
                    target, DOCTOR_CODE_NOT_EXECUTABLE, DOCTOR_SEVERITY_WARNING,
                    lang, "doctor_msg_not_executable", "doctor_fix_repair_script",
                    fix_kwargs={"target": target},
                )
            ]
        return DOCTOR_HEALTH_HEALTHY, []
    return DOCTOR_HEALTH_WARNING, [
        _doctor_finding(
            target, DOCTOR_CODE_CONFLICT, DOCTOR_SEVERITY_WARNING,
            lang, "doctor_msg_conflict", "doctor_fix_inspect_target",
            fix_kwargs={"target": target},
        )
    ]


def diagnose_setup_health(*, which=None, lang="en"):
    """Run strictly read-only health diagnostics across all 17 setup targets.

    Never modifies files, never reads AI CLI logs, and never exposes local file
    paths, secrets, or raw exception strings. Returns a JSON-safe dictionary
    conforming to ``schema_version: 1``.
    """
    lang = "zh" if lang == "zh" else "en"
    which_fn = _resolve_which(which)
    binary_on_path = bool(which_fn("tokens"))

    findings = []
    if not binary_on_path:
        findings.append(
            _doctor_finding(
                None,
                DOCTOR_CODE_MISSING_BINARY,
                DOCTOR_SEVERITY_WARNING,
                lang,
                "doctor_msg_missing_binary",
                "doctor_fix_missing_binary",
            )
        )

    specs = (
        (
            TARGET_CLAUDE_STATUSLINE,
            STATUS_CATEGORY_STATUSBAR,
            lambda: _diagnose_claude_statusline(TARGET_CLAUDE_STATUSLINE, lang),
        ),
        (
            TARGET_STARSHIP,
            STATUS_CATEGORY_STATUSBAR,
            lambda: _diagnose_toml_block(
                TARGET_STARSHIP,
                starship_config_path(),
                STARSHIP_MARKER_START,
                STARSHIP_MARKER_END,
                _scan_external_starship_tokens,
                lang,
            ),
        ),
        (
            TARGET_TMUX,
            STATUS_CATEGORY_STATUSBAR,
            lambda: _diagnose_tmux(TARGET_TMUX, lang),
        ),
        (
            TARGET_SWIFTBAR,
            STATUS_CATEGORY_STATUSBAR,
            lambda: _diagnose_script(
                TARGET_SWIFTBAR, swiftbar_script_path(), SWIFTBAR_MARKER, lang
            ),
        ),
        (
            TARGET_RAYCAST,
            STATUS_CATEGORY_STATUSBAR,
            lambda: _diagnose_script(
                TARGET_RAYCAST, raycast_script_path(), RAYCAST_MARKER, lang
            ),
        ),
        (
            TARGET_SKETCHYBAR,
            STATUS_CATEGORY_STATUSBAR,
            lambda: _diagnose_script(
                TARGET_SKETCHYBAR, sketchybar_script_path(), SKETCHYBAR_MARKER, lang
            ),
        ),
        (
            TARGET_WAYBAR,
            STATUS_CATEGORY_STATUSBAR,
            lambda: _diagnose_script(
                TARGET_WAYBAR, waybar_script_path(), WAYBAR_MARKER, lang
            ),
        ),
        (
            TARGET_MCP_CLAUDE,
            STATUS_CATEGORY_MCP,
            lambda: _diagnose_json_mcp(
                TARGET_MCP_CLAUDE, claude_mcp_config_path(), lang
            ),
        ),
        (
            TARGET_MCP_CURSOR,
            STATUS_CATEGORY_MCP,
            lambda: _diagnose_json_mcp(
                TARGET_MCP_CURSOR, cursor_mcp_config_path(), lang
            ),
        ),
        (
            TARGET_MCP_CODEX,
            STATUS_CATEGORY_MCP,
            lambda: _diagnose_toml_block(
                TARGET_MCP_CODEX,
                codex_mcp_config_path(),
                CODEX_MCP_MARKER_START,
                CODEX_MCP_MARKER_END,
                _scan_external_codex_mcp_tokens,
                lang,
            ),
        ),
        (
            TARGET_MCP_GEMINI,
            STATUS_CATEGORY_MCP,
            lambda: _diagnose_json_mcp(
                TARGET_MCP_GEMINI, gemini_settings_path(), lang
            ),
        ),
        (
            TARGET_MCP_WINDSURF,
            STATUS_CATEGORY_MCP,
            lambda: _diagnose_json_mcp(
                TARGET_MCP_WINDSURF, windsurf_mcp_config_path(), lang
            ),
        ),
        (
            TARGET_MCP_CLAUDE_DESKTOP,
            STATUS_CATEGORY_MCP,
            lambda: _diagnose_json_mcp(
                TARGET_MCP_CLAUDE_DESKTOP, claude_desktop_mcp_config_path(), lang
            ),
        ),
        (
            TARGET_MCP_OPENCODE,
            STATUS_CATEGORY_MCP,
            lambda: _diagnose_json_mcp(
                TARGET_MCP_OPENCODE,
                opencode_mcp_config_path(),
                lang,
                container_key="mcp",
                managed_checker=is_tokens_managed_opencode_mcp_entry,
            ),
        ),
        (
            TARGET_MCP_CLINE,
            STATUS_CATEGORY_MCP,
            lambda: _diagnose_json_mcp(
                TARGET_MCP_CLINE, cline_mcp_config_path(), lang
            ),
        ),
        (
            TARGET_MCP_ROO,
            STATUS_CATEGORY_MCP,
            lambda: _diagnose_json_mcp(
                TARGET_MCP_ROO, roo_mcp_config_path(), lang
            ),
        ),
        (
            TARGET_MCP_ANTIGRAVITY,
            STATUS_CATEGORY_MCP,
            lambda: _diagnose_json_mcp(
                TARGET_MCP_ANTIGRAVITY, antigravity_mcp_config_path(), lang
            ),
        ),
    )

    counts = {
        DOCTOR_HEALTH_HEALTHY: 0,
        DOCTOR_HEALTH_WARNING: 0,
        DOCTOR_HEALTH_ERROR: 0,
        DOCTOR_HEALTH_NOT_DETECTED: 0,
    }
    targets = []
    for target_name, target_category, checker in specs:
        health, target_findings = checker()
        counts[health] += 1
        findings.extend(target_findings)
        targets.append({
            "target": target_name,
            "category": target_category,
            "health": health,
        })

    ok = not any(item["severity"] == DOCTOR_SEVERITY_ERROR for item in findings)
    return {
        "schema_version": DOCTOR_SCHEMA_VERSION,
        "command": "setup doctor",
        "ok": ok,
        "binary_on_path": binary_on_path,
        "summary": {
            "total": len(targets),
            "healthy": counts[DOCTOR_HEALTH_HEALTHY],
            "warning": counts[DOCTOR_HEALTH_WARNING],
            "error": counts[DOCTOR_HEALTH_ERROR],
            "not_detected": counts[DOCTOR_HEALTH_NOT_DETECTED],
        },
        "binary_status": "ok" if binary_on_path else "missing",
        "targets": targets,
        "findings": findings,
    }


def format_setup_doctor(report, *, lang="en", unicode_ok=True):
    """Render a concise, privacy-safe bilingual terminal summary for ``tokens setup doctor``."""
    summary = report["summary"]
    findings = report.get("findings", ())
    if not findings and report.get("ok") and report.get("binary_on_path"):
        key = "doctor_all_ok" if unicode_ok else "doctor_all_ok_ascii"
        return _text(lang, key, **summary) + "\n"

    subtitle_key = "doctor_subtitle" if unicode_ok else "doctor_subtitle_ascii"
    summary_key = "doctor_summary" if unicode_ok else "doctor_summary_ascii"
    lines = [
        f"{_text(lang, 'doctor_title')} ({_text(lang, subtitle_key)})",
        _text(lang, summary_key, **summary),
    ]
    if findings:
        lines.append("")
        lines.append(_text(lang, "doctor_findings_heading"))
        global_scope = _text(lang, "doctor_scope_global")
        fix_label = _text(lang, "doctor_fix_label")
        for item in findings:
            severity = item.get("severity", DOCTOR_SEVERITY_WARNING)
            if unicode_ok:
                icon = "x" if severity == DOCTOR_SEVERITY_ERROR else "!"
            else:
                icon = "[x]" if severity == DOCTOR_SEVERITY_ERROR else "[!]"
            sev_label = _text(
                lang,
                "doctor_severity_error"
                if severity == DOCTOR_SEVERITY_ERROR
                else "doctor_severity_warning",
            )
            target_label = _strip_ansi_bidi_ctrl(item.get("target") or global_scope)
            msg = _strip_ansi_bidi_ctrl(item.get("message", ""))
            fix = _strip_ansi_bidi_ctrl(item.get("fix_hint", ""))
            lines.append(f"  {icon} [{sev_label}] {target_label}: {msg}")
            if fix:
                lines.append(f"      {fix_label}: {fix}")
    return "\n".join(lines) + "\n"


def format_setup_doctor_markdown(report, *, lang="en"):
    """Render a compact, sanitized GitHub Markdown card for ``tokens setup doctor``."""
    summary = report["summary"]
    findings = report.get("findings", ())
    if not report.get("ok"):
        status_label = _text(lang, "doctor_md_status_fail")
    elif findings:
        status_label = _text(lang, "doctor_md_status_warn")
    else:
        status_label = _text(lang, "doctor_md_status_ok")
    binary_label = _text(
        lang, "doctor_binary_ok" if report.get("binary_on_path") else "doctor_binary_missing"
    )
    lines = [
        f"{_text(lang, 'doctor_md_title')} - {_escape_markdown_cell(status_label)}",
        "",
        _text(
            lang,
            "doctor_md_summary",
            total=summary["total"],
            healthy=summary["healthy"],
            warning=summary["warning"],
            error=summary["error"],
            not_detected=summary["not_detected"],
            binary=_escape_markdown_cell(binary_label),
        ),
    ]
    if not findings:
        lines.append("")
        lines.append(_text(lang, "doctor_md_all_ok"))
        return "\n".join(lines) + "\n"

    global_scope = _text(lang, "doctor_scope_global")
    col_target = _escape_markdown_cell(_text(lang, "doctor_md_col_target"))
    col_sev = _escape_markdown_cell(_text(lang, "doctor_md_col_severity"))
    col_code = _escape_markdown_cell(_text(lang, "doctor_md_col_code"))
    col_issue = _escape_markdown_cell(_text(lang, "doctor_md_col_issue"))
    col_fix = _escape_markdown_cell(_text(lang, "doctor_md_col_fix"))
    lines.extend([
        "",
        f"| {col_target} | {col_sev} | {col_code} | {col_issue} | {col_fix} |",
        "| --- | --- | --- | --- | --- |",
    ])
    for item in findings:
        severity = item.get("severity", DOCTOR_SEVERITY_WARNING)
        sev_label = _text(
            lang,
            "doctor_severity_error"
            if severity == DOCTOR_SEVERITY_ERROR
            else "doctor_severity_warning",
        )
        t_cell = _escape_markdown_cell(item.get("target") or global_scope)
        s_cell = _escape_markdown_cell(sev_label)
        c_cell = _escape_markdown_cell(item.get("code", ""))
        m_cell = _escape_markdown_cell(item.get("message", ""))
        f_cell = _escape_markdown_cell(item.get("fix_hint", ""))
        lines.append(f"| {t_cell} | {s_cell} | `{c_cell}` | {m_cell} | {f_cell} |")
    return "\n".join(lines) + "\n"


def _emit_doctor(
    report,
    *,
    lang="en",
    as_json=False,
    as_markdown=False,
    stream=None,
):
    out = sys.stdout if stream is None else stream
    unicode_ok = _stream_supports_unicode(out)
    exit_code = 0 if report.get("ok") else 1
    if as_json:
        out.write(
            json.dumps(
                report,
                ensure_ascii=not unicode_ok,
                indent=2,
                allow_nan=False,
            )
            + "\n"
        )
        return exit_code
    if as_markdown:
        out.write(format_setup_doctor_markdown(report, lang=lang))
        return exit_code
    out.write(format_setup_doctor(report, lang=lang, unicode_ok=unicode_ok))
    return exit_code


def _extract_setup_target(setup_argv):
    """Return ``(target_idx, target_name)`` or ``(None, None)`` before ``--``/help."""
    i = 0
    n = len(setup_argv)
    while i < n:
        tok = setup_argv[i]
        if tok == "--":
            return None, None
        if tok in ("-h", "--help"):
            return None, None
        if tok == "--lang" and i + 1 < n:
            i += 2
            continue
        if tok.startswith("--lang="):
            i += 1
            continue
        if not tok.startswith("-"):
            return i, tok
        i += 1
    return None, None


def _find_doctor_only_flag(setup_argv):
    """Return the first doctor-only flag passed to a non-doctor target, or None."""
    target_idx, target_name = _extract_setup_target(setup_argv)
    if target_idx is None or target_name == TARGET_DOCTOR:
        return None
    j = target_idx + 1
    n = len(setup_argv)
    found = None
    while j < n:
        tok = setup_argv[j]
        if tok == "--":
            break
        if tok in ("-h", "--help"):
            return None
        if tok in ("--command", "--lang") and j + 1 < n and setup_argv[j + 1] not in _DOCTOR_ONLY_FLAGS:
            j += 2
            continue
        if found is None:
            if tok in _DOCTOR_ONLY_FLAGS:
                found = tok
            else:
                for flag in _DOCTOR_ONLY_FLAGS:
                    if tok.startswith(flag + "="):
                        found = flag
                        break
        j += 1
    return found


def _find_doctor_duplicate_flag(setup_argv):
    """Return the first duplicated option for ``tokens setup doctor``, or None."""
    target_idx, target_name = _extract_setup_target(setup_argv)
    if target_idx is None or target_name != TARGET_DOCTOR:
        return None
    counts = {}
    i = 0
    n = len(setup_argv)
    dup = None
    while i < n:
        tok = setup_argv[i]
        if tok == "--":
            break
        if tok in ("-h", "--help"):
            return None
        if i == target_idx:
            i += 1
            continue
        key = None
        if tok in ("--json", "--markdown"):
            key = tok
        elif tok == "--lang":
            key = "--lang"
            if i + 1 < n and not setup_argv[i + 1].startswith("-"):
                i += 1
        elif tok.startswith("--lang="):
            key = "--lang"
        if key is not None:
            counts[key] = counts.get(key, 0) + 1
            if dup is None and counts[key] > 1:
                dup = key
        i += 1
    return dup


def _emit_status(
    report,
    *,
    lang="en",
    as_json=False,
    stream=None,
    fix_hints=False,
    strict=False,
):
    out = sys.stdout if stream is None else stream
    unicode_ok = _stream_supports_unicode(out)
    exit_code = 1 if (strict and report["summary"]["conflict"] > 0) else 0
    if as_json:
        out.write(json.dumps(report, ensure_ascii=not unicode_ok, indent=2) + "\n")
        return exit_code
    out.write(
        format_setup_status(
            report,
            lang=lang,
            unicode_ok=unicode_ok,
            fix_hints=fix_hints,
            strict=strict,
        )
    )
    return exit_code


def _find_status_forbidden_flag(setup_argv):
    """Return the first mutation flag passed to ``tokens setup status|list``, or None."""
    target_idx = None
    i = 0
    n = len(setup_argv)
    while i < n:
        tok = setup_argv[i]
        if tok == "--":
            return None
        if tok in ("-h", "--help"):
            return None
        if tok == "--lang" and i + 1 < n:
            i += 2
            continue
        if tok.startswith("--lang="):
            i += 1
            continue
        if not tok.startswith("-"):
            target_idx = i
            break
        i += 1

    if target_idx is None or setup_argv[target_idx] not in (TARGET_STATUS, TARGET_LIST, TARGET_DOCTOR):
        return None

    j = target_idx + 1
    while j < n:
        tok = setup_argv[j]
        if tok == "--":
            break
        if tok in ("-h", "--help"):
            return None
        if tok in _STATUS_FORBIDDEN_FLAGS:
            return tok
        for flag in _STATUS_FORBIDDEN_FLAGS:
            if tok.startswith(flag + "="):
                return flag
        j += 1
    return None


def _find_status_only_flag(setup_argv):
    """Return the first status-only flag passed to a non-status setup target, or None."""
    target_idx = None
    i = 0
    n = len(setup_argv)
    while i < n:
        tok = setup_argv[i]
        if tok == "--":
            return None
        if tok in ("-h", "--help"):
            return None
        if tok == "--lang" and i + 1 < n:
            i += 2
            continue
        if tok.startswith("--lang="):
            i += 1
            continue
        if not tok.startswith("-"):
            target_idx = i
            break
        i += 1

    if target_idx is None or setup_argv[target_idx] in (TARGET_STATUS, TARGET_LIST):
        return None

    j = target_idx + 1
    found = None
    while j < n:
        tok = setup_argv[j]
        if tok == "--":
            break
        if tok in ("-h", "--help"):
            return None
        if tok in ("--command", "--lang") and j + 1 < n and setup_argv[j + 1] not in _STATUS_ONLY_FLAGS:
            j += 2
            continue
        if found is None:
            if tok in _STATUS_ONLY_FLAGS:
                found = tok
            else:
                for flag in _STATUS_ONLY_FLAGS:
                    if tok.startswith(flag + "="):
                        found = flag
                        break
        j += 1
    return found


def _format_command_error(lang, err_key):
    if err_key.startswith("unsafe_tmux_command:"):
        detail = err_key.split(":", 1)[1]
        return _text(lang, "unsafe_tmux_command", detail=detail)
    if err_key.startswith("unsafe_shell_command:"):
        detail = err_key.split(":", 1)[1]
        return _text(lang, "unsafe_shell_command", detail=detail)
    return _text(lang, err_key)


def _emit_result(exit_code, payload, *, lang="en", as_json=False, stream=None, err_stream=None):
    out = sys.stdout if stream is None else stream
    err = sys.stderr if err_stream is None else err_stream
    if as_json:
        out.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
        return exit_code
    if payload["state"] == "printed" and "snippet" in payload:
        out.write(payload["snippet"] + "\n")
        if payload.get("target") == TARGET_WAYBAR and payload.get("config_snippet"):
            out.write("\n# config.jsonc:\n")
            for line in payload["config_snippet"].splitlines():
                out.write(f"# {line}\n")
        return exit_code
    target_stream = err if exit_code != 0 else out
    target_stream.write(payload["message"] + "\n")
    if payload.get("backup_path"):
        key = "uninstalled_backup" if payload["action"] == "uninstall" else "installed_backup"
        out.write(_text(lang, key, backup=payload["backup_path"]) + "\n")
    if payload.get("dry_run") and payload.get("diff"):
        out.write(payload["diff"] + "\n")
    if exit_code == 0 and payload["state"] == "installed":
        target = payload.get("target")
        if target == TARGET_STARSHIP:
            out.write(_text(lang, "starship_installed_next") + "\n")
        elif target == TARGET_TMUX:
            out.write(_text(lang, "tmux_installed_next", path=payload["path"]) + "\n")
        elif target == TARGET_MCP_CLAUDE:
            out.write(_text(lang, "mcp_installed_next", client="Claude Code") + "\n")
        elif target == TARGET_MCP_CURSOR:
            out.write(_text(lang, "mcp_installed_next", client="Cursor") + "\n")
        elif target == TARGET_MCP_CODEX:
            out.write(_text(lang, "codex_mcp_installed_next") + "\n")
        elif target == TARGET_MCP_GEMINI:
            out.write(_text(lang, "mcp_installed_next", client="Gemini CLI") + "\n")
        elif target == TARGET_MCP_WINDSURF:
            out.write(_text(lang, "mcp_installed_next", client="Windsurf") + "\n")
        elif target == TARGET_MCP_CLAUDE_DESKTOP:
            out.write(_text(lang, "mcp_installed_next", client="Claude Desktop") + "\n")
        elif target == TARGET_MCP_OPENCODE:
            out.write(_text(lang, "mcp_installed_next", client="OpenCode") + "\n")
        elif target == TARGET_MCP_CLINE:
            out.write(_text(lang, "mcp_installed_next", client="Cline") + "\n")
        elif target == TARGET_MCP_ROO:
            out.write(_text(lang, "mcp_installed_next", client="Roo Code") + "\n")
        elif target == TARGET_MCP_ANTIGRAVITY:
            out.write(_text(lang, "mcp_installed_next", client="Antigravity") + "\n")
        elif target == TARGET_SWIFTBAR:
            out.write(_text(lang, "swiftbar_installed_next") + "\n")
        elif target == TARGET_RAYCAST:
            out.write(_text(lang, "raycast_installed_next", dir=os.path.dirname(payload["path"])) + "\n")
        elif target == TARGET_SKETCHYBAR:
            out.write(_text(lang, "sketchybar_installed_next", path=payload["path"]) + "\n")
        elif target == TARGET_WAYBAR:
            out.write(_text(lang, "waybar_installed_next") + "\n")
            if payload.get("config_snippet"):
                out.write(payload["config_snippet"] + "\n")
        else:
            out.write(_text(lang, "installed_next") + "\n")
    return exit_code


def _add_common_flags(subparser, text, *, default_command, command_help_key, include_print=False):
    subparser.add_argument("--dry-run", action="store_true", help=text("dry_run"))
    subparser.add_argument("--uninstall", action="store_true", help=text("uninstall"))
    subparser.add_argument("--force", action="store_true", help=text("force"))
    if include_print:
        subparser.add_argument("--print", dest="print_snippet", action="store_true",
                               help=text("print_snippet"))
    subparser.add_argument("--command", default=default_command, metavar="CMD",
                           help=text(command_help_key))
    subparser.add_argument("--json", action="store_true", help=text("json"))
    import argparse
    subparser.add_argument("--lang", choices=lang_module.SUPPORTED, default=argparse.SUPPRESS,
                           help=text("lang"))
    subparser.add_argument("-h", "--help", action="help", help=text("help"))


def _terminal_width(default=80):
    cols_env = os.environ.get("COLUMNS")
    if cols_env:
        try:
            cols = int(cols_env)
            if cols > 0:
                return cols
        except ValueError:
            pass
    for stream in (sys.__stdout__, sys.stdout):
        if stream is None:
            continue
        try:
            cols = os.get_terminal_size(stream.fileno()).columns
            if cols > 0:
                return cols
        except (AttributeError, OSError, ValueError):
            continue
    return default


def build_parser(lang="en", *, include_doctor=False):
    import argparse
    from .cli import parser_class

    class _FastRawDescriptionHelpFormatter(argparse.RawDescriptionHelpFormatter):
        def __init__(self, prog, indent_increment=2, max_help_position=24, width=None):
            if width is None:
                width = _terminal_width() - 2
            super().__init__(
                prog,
                indent_increment=indent_increment,
                max_help_position=max_help_position,
                width=width,
            )

    formatter_cls = _FastRawDescriptionHelpFormatter
    text = lambda key: _help(lang, key)  # noqa: E731
    parser = parser_class(lang)(
        prog="tokens setup",
        description=text("description"),
        epilog=text("ex_setup"),
        add_help=False,
        formatter_class=formatter_cls,
    )
    parser.add_argument("--lang", choices=lang_module.SUPPORTED, default=None, help=text("lang"))
    parser.add_argument("-h", "--help", action="help", help=text("help"))
    subparsers = parser.add_subparsers(dest="target", required=True, help=text("target_help"))

    p_status = subparsers.add_parser(
        TARGET_STATUS,
        aliases=(TARGET_LIST,),
        help=text("status_help"),
        description=text("status_desc"),
        epilog=text("ex_status"),
        add_help=False,
        formatter_class=formatter_cls,
    )
    p_status.add_argument(
        "--category",
        choices=(STATUS_CATEGORY_STATUSBAR, STATUS_CATEGORY_MCP),
        default=None,
        help=text("status_category"),
    )
    p_status.add_argument("--fix-hints", action="store_true", help=text("status_fix_hints"))
    p_status.add_argument("--strict", action="store_true", help=text("status_strict"))
    p_status.add_argument(
        "--export-script",
        nargs="?",
        const=EXPORT_SHELL_BASH,
        default=None,
        metavar="SHELL",
        help=text("status_export_script"),
    )
    p_status.add_argument(
        "--export-uninstall",
        nargs="?",
        const=EXPORT_SHELL_BASH,
        default=None,
        metavar="SHELL",
        help=text("status_export_uninstall"),
    )
    p_status.add_argument(
        "--include-available",
        action="store_true",
        help=text("status_include_available"),
    )
    p_status.add_argument("--json", action="store_true", help=text("json"))
    p_status.add_argument("--lang", choices=lang_module.SUPPORTED, default=argparse.SUPPRESS,
                          help=text("lang"))
    p_status.add_argument("-h", "--help", action="help", help=text("help"))

    if include_doctor:
        p_doctor = subparsers.add_parser(
            TARGET_DOCTOR,
            help=text("doctor_help"),
            description=text("doctor_desc"),
            epilog=text("ex_doctor"),
            add_help=False,
            formatter_class=formatter_cls,
        )
        p_doctor.add_argument("--json", action="store_true", help=text("json"))
        p_doctor.add_argument("--markdown", action="store_true", help=text("doctor_markdown"))
        p_doctor.add_argument("--lang", choices=lang_module.SUPPORTED, default=argparse.SUPPRESS,
                              help=text("lang"))
        p_doctor.add_argument("-h", "--help", action="help", help=text("help"))

    p_claude = subparsers.add_parser(
        TARGET_CLAUDE_STATUSLINE,
        help=text("claude_help"),
        description=text("claude_desc"),
        epilog=text("ex_claude"),
        add_help=False,
        formatter_class=formatter_cls,
    )
    _add_common_flags(
        p_claude, text, default_command=DEFAULT_COMMAND, command_help_key="command"
    )

    p_starship = subparsers.add_parser(
        TARGET_STARSHIP,
        help=text("starship_help"),
        description=text("starship_desc"),
        epilog=text("ex_starship"),
        add_help=False,
        formatter_class=formatter_cls,
    )
    _add_common_flags(
        p_starship, text, default_command=DEFAULT_LINE_COMMAND,
        command_help_key="line_command", include_print=True,
    )

    p_tmux = subparsers.add_parser(
        TARGET_TMUX,
        help=text("tmux_help"),
        description=text("tmux_desc"),
        epilog=text("ex_tmux"),
        add_help=False,
        formatter_class=formatter_cls,
    )
    _add_common_flags(
        p_tmux, text, default_command=DEFAULT_LINE_COMMAND,
        command_help_key="line_command", include_print=True,
    )

    p_mcp_claude = subparsers.add_parser(
        TARGET_MCP_CLAUDE,
        help=text("mcp_claude_help"),
        description=text("mcp_claude_desc"),
        epilog=text("ex_mcp_claude"),
        add_help=False,
        formatter_class=formatter_cls,
    )
    _add_common_flags(
        p_mcp_claude, text, default_command=DEFAULT_MCP_COMMAND,
        command_help_key="mcp_command", include_print=True,
    )

    p_mcp_cursor = subparsers.add_parser(
        TARGET_MCP_CURSOR,
        help=text("mcp_cursor_help"),
        description=text("mcp_cursor_desc"),
        epilog=text("ex_mcp_cursor"),
        add_help=False,
        formatter_class=formatter_cls,
    )
    _add_common_flags(
        p_mcp_cursor, text, default_command=DEFAULT_MCP_COMMAND,
        command_help_key="mcp_command", include_print=True,
    )

    p_mcp_codex = subparsers.add_parser(
        TARGET_MCP_CODEX,
        help=text("mcp_codex_help"),
        description=text("mcp_codex_desc"),
        epilog=text("ex_mcp_codex"),
        add_help=False,
        formatter_class=formatter_cls,
    )
    _add_common_flags(
        p_mcp_codex, text, default_command=DEFAULT_MCP_COMMAND,
        command_help_key="mcp_command", include_print=True,
    )

    p_mcp_gemini = subparsers.add_parser(
        TARGET_MCP_GEMINI,
        help=text("mcp_gemini_help"),
        description=text("mcp_gemini_desc"),
        epilog=text("ex_mcp_gemini"),
        add_help=False,
        formatter_class=formatter_cls,
    )
    _add_common_flags(
        p_mcp_gemini, text, default_command=DEFAULT_MCP_COMMAND,
        command_help_key="mcp_command", include_print=True,
    )

    p_mcp_windsurf = subparsers.add_parser(
        TARGET_MCP_WINDSURF,
        help=text("mcp_windsurf_help"),
        description=text("mcp_windsurf_desc"),
        epilog=text("ex_mcp_windsurf"),
        add_help=False,
        formatter_class=formatter_cls,
    )
    _add_common_flags(
        p_mcp_windsurf, text, default_command=DEFAULT_MCP_COMMAND,
        command_help_key="mcp_command", include_print=True,
    )

    p_mcp_claude_desktop = subparsers.add_parser(
        TARGET_MCP_CLAUDE_DESKTOP,
        help=text("mcp_claude_desktop_help"),
        description=text("mcp_claude_desktop_desc"),
        epilog=text("ex_mcp_claude_desktop"),
        add_help=False,
        formatter_class=formatter_cls,
    )
    _add_common_flags(
        p_mcp_claude_desktop, text, default_command=DEFAULT_MCP_COMMAND,
        command_help_key="mcp_command", include_print=True,
    )

    p_mcp_opencode = subparsers.add_parser(
        TARGET_MCP_OPENCODE,
        help=text("mcp_opencode_help"),
        description=text("mcp_opencode_desc"),
        epilog=text("ex_mcp_opencode"),
        add_help=False,
        formatter_class=formatter_cls,
    )
    _add_common_flags(
        p_mcp_opencode, text, default_command=DEFAULT_MCP_COMMAND,
        command_help_key="mcp_command", include_print=True,
    )

    p_mcp_cline = subparsers.add_parser(
        TARGET_MCP_CLINE,
        help=text("mcp_cline_help"),
        description=text("mcp_cline_desc"),
        epilog=text("ex_mcp_cline"),
        add_help=False,
        formatter_class=formatter_cls,
    )
    _add_common_flags(
        p_mcp_cline, text, default_command=DEFAULT_MCP_COMMAND,
        command_help_key="mcp_command", include_print=True,
    )

    p_mcp_roo = subparsers.add_parser(
        TARGET_MCP_ROO,
        help=text("mcp_roo_help"),
        description=text("mcp_roo_desc"),
        epilog=text("ex_mcp_roo"),
        add_help=False,
        formatter_class=formatter_cls,
    )
    _add_common_flags(
        p_mcp_roo, text, default_command=DEFAULT_MCP_COMMAND,
        command_help_key="mcp_command", include_print=True,
    )

    p_mcp_antigravity = subparsers.add_parser(
        TARGET_MCP_ANTIGRAVITY,
        help=text("mcp_antigravity_help"),
        description=text("mcp_antigravity_desc"),
        epilog=text("ex_mcp_antigravity"),
        add_help=False,
        formatter_class=formatter_cls,
    )
    _add_common_flags(
        p_mcp_antigravity, text, default_command=DEFAULT_MCP_COMMAND,
        command_help_key="mcp_command", include_print=True,
    )

    p_swiftbar = subparsers.add_parser(
        TARGET_SWIFTBAR,
        help=text("swiftbar_help"),
        description=text("swiftbar_desc"),
        epilog=text("ex_swiftbar"),
        add_help=False,
        formatter_class=formatter_cls,
    )
    _add_common_flags(
        p_swiftbar, text, default_command=DEFAULT_LINE_COMMAND,
        command_help_key="line_command", include_print=True,
    )

    p_raycast = subparsers.add_parser(
        TARGET_RAYCAST,
        help=text("raycast_help"),
        description=text("raycast_desc"),
        epilog=text("ex_raycast"),
        add_help=False,
        formatter_class=formatter_cls,
    )
    _add_common_flags(
        p_raycast, text, default_command=DEFAULT_LINE_COMMAND,
        command_help_key="line_command", include_print=True,
    )

    p_sketchybar = subparsers.add_parser(
        TARGET_SKETCHYBAR,
        help=text("sketchybar_help"),
        description=text("sketchybar_desc"),
        epilog=text("ex_sketchybar"),
        add_help=False,
        formatter_class=formatter_cls,
    )
    _add_common_flags(
        p_sketchybar, text, default_command=DEFAULT_LINE_COMMAND,
        command_help_key="line_command", include_print=True,
    )

    p_waybar = subparsers.add_parser(
        TARGET_WAYBAR,
        help=text("waybar_help"),
        description=text("waybar_desc"),
        epilog=text("ex_waybar"),
        add_help=False,
        formatter_class=formatter_cls,
    )
    _add_common_flags(
        p_waybar, text, default_command=DEFAULT_LINE_COMMAND,
        command_help_key="line_command", include_print=True,
    )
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
    """Entry point for `tokens setup <target>`."""
    from .cli import cli_error_language, cli_lang_hint

    raw = list(argv)
    error_lang = cli_error_language(cli_lang_hint(raw))
    setup_argv = _strip_setup_command(raw)
    _target_idx, raw_target = _extract_setup_target(setup_argv)
    forbidden = _find_status_forbidden_flag(setup_argv)
    if forbidden is not None:
        err = sys.stderr if err_stream is None else err_stream
        msg_key = "doctor_forbidden_flag" if raw_target == TARGET_DOCTOR else "status_forbidden_flag"
        err.write(_text(error_lang, msg_key, flag=forbidden) + "\n")
        return 2
    status_only = _find_status_only_flag(setup_argv)
    if status_only is not None:
        err = sys.stderr if err_stream is None else err_stream
        err.write(_text(error_lang, "status_only_flag", flag=status_only) + "\n")
        return 2
    doctor_only = _find_doctor_only_flag(setup_argv)
    if doctor_only is not None:
        err = sys.stderr if err_stream is None else err_stream
        err.write(_text(error_lang, "doctor_only_flag", flag=doctor_only) + "\n")
        return 2
    doctor_dup = _find_doctor_duplicate_flag(setup_argv)
    if doctor_dup is not None:
        err = sys.stderr if err_stream is None else err_stream
        err.write(_text(error_lang, "doctor_duplicate_flag", flag=doctor_dup) + "\n")
        return 2
    parser = build_parser(error_lang, include_doctor=(raw_target == TARGET_DOCTOR))
    args = parser.parse_args(setup_argv)
    try:
        resolved_lang = lang_module.resolve_lang(getattr(args, "lang", None))
    except ValueError as exc:
        parser.error(str(exc))

    if args.target == TARGET_DOCTOR:
        if args.json and args.markdown:
            err = sys.stderr if err_stream is None else err_stream
            err.write(_text(resolved_lang, "doctor_format_mutex") + "\n")
            return 2
        report = diagnose_setup_health(lang=resolved_lang)
        return _emit_doctor(
            report,
            lang=resolved_lang,
            as_json=args.json,
            as_markdown=args.markdown,
            stream=stream,
        )

    if args.target in (TARGET_STATUS, TARGET_LIST):
        if args.export_uninstall is not None:
            err = sys.stderr if err_stream is None else err_stream
            if args.export_script is not None:
                err.write(_text(resolved_lang, "status_export_uninstall_mutex", flag="--export-script") + "\n")
                return 2
            if args.include_available:
                err.write(_text(resolved_lang, "status_export_uninstall_mutex", flag="--include-available") + "\n")
                return 2
            if args.json:
                err.write(_text(resolved_lang, "status_export_uninstall_mutex", flag="--json") + "\n")
                return 2
            if args.strict:
                err.write(_text(resolved_lang, "status_export_uninstall_mutex", flag="--strict") + "\n")
                return 2
            if args.export_uninstall not in EXPORT_SCRIPT_SHELLS:
                err.write(
                    _text(
                        resolved_lang,
                        "status_export_uninstall_invalid_shell",
                        shell=_sanitize_single_line(args.export_uninstall),
                    )
                    + "\n"
                )
                return 2
            report = inspect_setup_status(category=args.category, fix_hints=False)
            out = sys.stdout if stream is None else stream
            out.write(
                format_setup_export_uninstall_script(
                    report,
                    shell=args.export_uninstall,
                    lang=resolved_lang,
                )
            )
            return 0
        if args.export_script is not None:
            err = sys.stderr if err_stream is None else err_stream
            if args.json:
                err.write(_text(resolved_lang, "status_export_mutex", flag="--json") + "\n")
                return 2
            if args.strict:
                err.write(_text(resolved_lang, "status_export_mutex", flag="--strict") + "\n")
                return 2
            if args.export_script not in EXPORT_SCRIPT_SHELLS:
                err.write(
                    _text(
                        resolved_lang,
                        "status_export_invalid_shell",
                        shell=_sanitize_single_line(args.export_script),
                    )
                    + "\n"
                )
                return 2
            report = inspect_setup_status(category=args.category, fix_hints=False)
            out = sys.stdout if stream is None else stream
            out.write(
                format_setup_export_script(
                    report,
                    shell=args.export_script,
                    lang=resolved_lang,
                    include_available=args.include_available,
                )
            )
            return 0
        report = inspect_setup_status(category=args.category, fix_hints=args.fix_hints)
        return _emit_status(
            report,
            lang=resolved_lang,
            as_json=args.json,
            stream=stream,
            fix_hints=args.fix_hints,
            strict=args.strict,
        )

    try:
        if args.target == TARGET_TMUX:
            cmd = validate_tmux_command(args.command)
        elif args.target == TARGET_MCP_CODEX:
            cmd = validate_codex_mcp_command(args.command)
        elif args.target in (
            TARGET_SWIFTBAR, TARGET_RAYCAST, TARGET_SKETCHYBAR, TARGET_WAYBAR
        ):
            cmd = validate_shell_command(args.command)
        else:
            cmd = validate_command(args.command)
    except ValueError as exc:
        parser.error(_format_command_error(resolved_lang, str(exc)))

    if args.target == TARGET_STARSHIP:
        exit_code, payload = plan_starship(
            command=cmd,
            uninstall=args.uninstall,
            force=args.force,
            dry_run=args.dry_run,
            print_snippet=args.print_snippet,
            lang=resolved_lang,
        )
    elif args.target == TARGET_TMUX:
        exit_code, payload = plan_tmux(
            command=cmd,
            uninstall=args.uninstall,
            force=args.force,
            dry_run=args.dry_run,
            print_snippet=args.print_snippet,
            lang=resolved_lang,
        )
    elif args.target == TARGET_MCP_CLAUDE:
        exit_code, payload = plan_mcp_claude(
            command=cmd,
            uninstall=args.uninstall,
            force=args.force,
            dry_run=args.dry_run,
            print_snippet=args.print_snippet,
            lang=resolved_lang,
        )
    elif args.target == TARGET_MCP_CURSOR:
        exit_code, payload = plan_mcp_cursor(
            command=cmd,
            uninstall=args.uninstall,
            force=args.force,
            dry_run=args.dry_run,
            print_snippet=args.print_snippet,
            lang=resolved_lang,
        )
    elif args.target == TARGET_MCP_CODEX:
        exit_code, payload = plan_mcp_codex(
            command=cmd,
            uninstall=args.uninstall,
            force=args.force,
            dry_run=args.dry_run,
            print_snippet=args.print_snippet,
            lang=resolved_lang,
        )
    elif args.target == TARGET_MCP_GEMINI:
        exit_code, payload = plan_mcp_gemini(
            command=cmd,
            uninstall=args.uninstall,
            force=args.force,
            dry_run=args.dry_run,
            print_snippet=args.print_snippet,
            lang=resolved_lang,
        )
    elif args.target == TARGET_MCP_WINDSURF:
        exit_code, payload = plan_mcp_windsurf(
            command=cmd,
            uninstall=args.uninstall,
            force=args.force,
            dry_run=args.dry_run,
            print_snippet=args.print_snippet,
            lang=resolved_lang,
        )
    elif args.target == TARGET_MCP_CLAUDE_DESKTOP:
        exit_code, payload = plan_mcp_claude_desktop(
            command=cmd,
            uninstall=args.uninstall,
            force=args.force,
            dry_run=args.dry_run,
            print_snippet=args.print_snippet,
            lang=resolved_lang,
        )
    elif args.target == TARGET_MCP_OPENCODE:
        exit_code, payload = plan_mcp_opencode(
            command=cmd,
            uninstall=args.uninstall,
            force=args.force,
            dry_run=args.dry_run,
            print_snippet=args.print_snippet,
            lang=resolved_lang,
        )
    elif args.target == TARGET_MCP_CLINE:
        exit_code, payload = plan_mcp_cline(
            command=cmd,
            uninstall=args.uninstall,
            force=args.force,
            dry_run=args.dry_run,
            print_snippet=args.print_snippet,
            lang=resolved_lang,
        )
    elif args.target == TARGET_MCP_ROO:
        exit_code, payload = plan_mcp_roo(
            command=cmd,
            uninstall=args.uninstall,
            force=args.force,
            dry_run=args.dry_run,
            print_snippet=args.print_snippet,
            lang=resolved_lang,
        )
    elif args.target == TARGET_MCP_ANTIGRAVITY:
        exit_code, payload = plan_mcp_antigravity(
            command=cmd,
            uninstall=args.uninstall,
            force=args.force,
            dry_run=args.dry_run,
            print_snippet=args.print_snippet,
            lang=resolved_lang,
        )
    elif args.target == TARGET_SWIFTBAR:
        exit_code, payload = plan_swiftbar(
            command=cmd,
            uninstall=args.uninstall,
            force=args.force,
            dry_run=args.dry_run,
            print_snippet=args.print_snippet,
            lang=resolved_lang,
        )
    elif args.target == TARGET_RAYCAST:
        exit_code, payload = plan_raycast(
            command=cmd,
            uninstall=args.uninstall,
            force=args.force,
            dry_run=args.dry_run,
            print_snippet=args.print_snippet,
            lang=resolved_lang,
        )
    elif args.target == TARGET_SKETCHYBAR:
        exit_code, payload = plan_sketchybar(
            command=cmd,
            uninstall=args.uninstall,
            force=args.force,
            dry_run=args.dry_run,
            print_snippet=args.print_snippet,
            lang=resolved_lang,
        )
    elif args.target == TARGET_WAYBAR:
        exit_code, payload = plan_waybar(
            command=cmd,
            uninstall=args.uninstall,
            force=args.force,
            dry_run=args.dry_run,
            print_snippet=args.print_snippet,
            lang=resolved_lang,
        )
    else:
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
