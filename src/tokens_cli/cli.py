#!/usr/bin/env python3
"""Command-line interface for local AI CLI token analytics."""
import calendar
import importlib
import json
import os
import re
import sys
from datetime import date, datetime, timedelta

from . import __version__, lang as lang_module

RANGES = ["day", "week", "month", "all", "dashboard", "demo", "serve", "doctor", "quota",
            "outcomes", "line", "service", "setup", "pricing", "budget", "mcp", "digest", "top", "export", "card",
            "diff", "badge", "wrapped", "completion", "compare", "heatmap", "audit", "watch", "projects", "alerts"]

_LAZY_MODULES = {
    "aggregate": ".aggregate",
    "badge_cli": ".badge_cli",
    "budget_cli": ".budget_cli",
    "card": ".card",
    "completion_cli": ".completion_cli",
    "compare_cli": ".compare_cli",
    "config": ".config",
    "demo": ".demo",
    "diff_cli": ".diff_cli",
    "digest": ".digest",
    "doctor": ".doctor",
    "export_cli": ".export_cli",
    "heatmap_cli": ".heatmap_cli",
    "projects_cli": ".projects_cli",
    "live_dashboard": ".live_dashboard",
    "mcp_server": ".mcp_server",
    "outcomes": ".outcomes",
    "pricing_catalog": ".pricing_catalog",
    "quota": ".quota",
    "readers": ".readers",
    "report_dashboard": ".report_dashboard",
    "report_html": ".report_html",
    "report_term": ".report_term",
    "service": ".service",
    "setup_cli": ".setup_cli",
    "source_registry": ".sources",
    "top": ".top",
    "wrapped_cli": ".wrapped_cli",
}

_VALUE_FLAGS = frozenset({
    "--since", "--until", "--days", "--weeks", "--months", "--source",
    "--output", "--timezone", "--lang", "--interval", "--port", "--format",
    "--limit",
    "--kind",
    "--theme",
    "--skin",
    "--period",
    "--metric",
    "--style",
    "--label",
    "--exclude",
    "--safety-margin",
    "--hours",
    "--threshold",
    "--webhook",
    "--target",
    "--severity",
})

# Bad CLI input must be one localized line on stderr with exit code 2, never
# an argparse usage dump or traceback. English stays the existing wording;
# Chinese is selected by --lang zh (or the locale default, like reports).
_CLI_TEXT = {
    "en": {
        "prefix": "error: ",
        "invalid_value": "invalid value for {flag}: {value}; expected {expected}",
        "invalid_choice": "invalid value for {flag}: {value}; choose from {choices}",
        "invalid_plain": "invalid value for {flag}: {value}",
        "missing_value": "missing value for {flag}",
        "unrecognized": "unrecognized argument: {args}",
        "missing_required": "missing required argument: {names}",
        "unknown_command": "unknown command {value}; choose from {choices}",
        "invalid_action": "invalid action {value}; choose from {choices}",
        "expected_date": (
            "YYYY-MM-DD, YYYY-MM, today, yesterday, Nd/Nw/Nm (e.g. 7d, 2w, 3m), "
            "this-week, last-week, this-month, last-month, or their Chinese aliases"
        ),
        "expected_iso_date": "a date in YYYY-MM-DD format",
        "expected_timezone": "an IANA zone name such as Europe/Berlin",
        "expected_integer": "an integer >= 1",
        "expected_number": "a number >= 1",
        "expected_positive_usd": "a finite positive USD amount",
        "expected_warn_pct": "an integer between 1 and 100",
        "expected_safety_margin": "a finite number between 0 and 99.9",
        "expected_port": "an integer between {low} and 65535",
        "since_after_until": "--since must not be after --until ({since} > {until})",
        "req_models": "--models requires doctor mode",
        "req_paths": "--paths requires doctor mode",
        "req_ccr": "--ccr requires doctor mode",
        "req_compare": "--compare requires digest mode",
        "req_markdown": "--markdown requires doctor --paths, doctor --ccr, quota, or digest --compare",
        "req_route": "--route requires quota mode",
        "req_exclude": "--exclude requires quota --route mode",
        "req_batch_budget": "--batch-budget requires quota mode",
        "req_safety_margin": "--safety-margin requires quota --batch-budget mode",
        "conflict_paths_models": "--paths and --models cannot be used together",
        "conflict_paths_ccr": "--paths and --ccr cannot be used together",
        "conflict_ccr_models": "--ccr and --models cannot be used together",
        "conflict_json_markdown": "--json and --markdown cannot be used together",
        "conflict_route_batch_budget": "--route and --batch-budget cannot be used together",
        "req_on_demand": "--on-demand requires serve mode",
        "req_anonymize": "--anonymize requires dashboard, demo, serve, digest, top, or export mode",
        "req_format": "--format requires line or export mode",
        "req_limit": "--limit requires top mode",
        "req_json": "--json requires doctor, quota, outcomes, line, top, or digest --compare",
        "req_kind": "--kind requires export mode",
        "req_csv_jsonl": "--csv and --jsonl require export mode",
        "req_no_bom": "--no-bom requires export mode",
        "conflict_csv_jsonl": "--csv and --jsonl cannot be used together",
        "conflict_export_format": "--format cannot be combined with --csv or --jsonl",
        "req_day": "--day requires digest mode",
        "req_copy": "--copy requires digest mode",
        "req_theme": "--theme requires card mode",
        "req_skin": "--skin requires card or wrapped mode",
        "req_demo": "--demo requires card mode",
    },
    "zh": {
        "prefix": "参数错误：",
        "invalid_value": "{flag} 的值 {value} 无效；应为 {expected}",
        "invalid_choice": "{flag} 的值 {value} 无效；可选值：{choices}",
        "invalid_plain": "{flag} 的值 {value} 无效",
        "missing_value": "{flag} 缺少参数值",
        "unrecognized": "无法识别的参数：{args}",
        "missing_required": "缺少必需参数：{names}",
        "unknown_command": "未知的子命令 {value}；可选：{choices}",
        "invalid_action": "未知的 service 操作 {value}；可选：{choices}",
        "expected_date": (
            "YYYY-MM-DD、YYYY-MM、today/今天、yesterday/昨天、Nd/Nw/Nm（如 7d、2w、3m）、"
            "this-week/本周、last-week/上周、this-month/本月、last-month/上月"
        ),
        "expected_iso_date": "YYYY-MM-DD 格式的日期",
        "expected_timezone": "IANA 时区名称，例如 Europe/Berlin",
        "expected_integer": ">= 1 的整数",
        "expected_number": ">= 1 的数字",
        "expected_positive_usd": "有限的正数美元金额",
        "expected_warn_pct": "1 到 100 之间的整数",
        "expected_safety_margin": "0 到 99.9 之间的有限数字",
        "expected_port": "{low} 到 65535 之间的整数",
        "since_after_until": "--since 不能晚于 --until（{since} 晚于 {until}）",
        "req_models": "--models 只能用于 doctor 模式",
        "req_paths": "--paths 只能用于 doctor 模式",
        "req_ccr": "--ccr 只能用于 doctor 模式",
        "req_compare": "--compare 只能用于 digest 模式",
        "req_markdown": "--markdown 只能用于 doctor --paths、doctor --ccr、quota 或 digest --compare",
        "req_route": "--route 只能用于 quota 模式",
        "req_exclude": "--exclude 只能用于 quota --route 模式",
        "req_batch_budget": "--batch-budget 只能用于 quota 模式",
        "req_safety_margin": "--safety-margin 只能用于 quota --batch-budget 模式",
        "conflict_paths_models": "--paths 和 --models 不能同时使用",
        "conflict_paths_ccr": "--paths 和 --ccr 不能同时使用",
        "conflict_ccr_models": "--ccr 和 --models 不能同时使用",
        "conflict_json_markdown": "--json 和 --markdown 不能同时使用",
        "conflict_route_batch_budget": "--route 和 --batch-budget 不能同时使用",
        "req_on_demand": "--on-demand 只能用于 serve 模式",
        "req_anonymize": "--anonymize 只能用于 dashboard、demo、serve、digest、top 或 export 模式",
        "req_format": "--format 只能用于 line 或 export 模式",
        "req_limit": "--limit 只能用于 top 模式",
        "req_json": "--json 只能用于 doctor、quota、outcomes、line、top 或 digest --compare",
        "req_kind": "--kind 只能用于 export 模式",
        "req_csv_jsonl": "--csv 和 --jsonl 只能用于 export 模式",
        "req_no_bom": "--no-bom 只能用于 export 模式",
        "conflict_csv_jsonl": "--csv 和 --jsonl 不能同时使用",
        "conflict_export_format": "--format 不能与 --csv 或 --jsonl 同时使用",
        "req_day": "--day 只能用于 digest 模式",
        "req_copy": "--copy 只能用于 digest 模式",
        "req_theme": "--theme 只能用于 card 模式",
        "req_skin": "--skin 只能用于 card 或 wrapped 模式",
        "req_demo": "--demo 只能用于 card 模式",
    },
}

# Raw English sentences produced outside the catalog (argparse defaults and
# value objects); only Chinese needs a rewrite here.
_ZH_RAW_ERRORS = (
    (re.compile(r"^label must not be empty$"), "--label 不能为空"),
    (re.compile(r"^invalid --label (.+): use letters, digits, '\.', '_' or '-'$"),
     "--label 的值 \\1 无效；只能包含字母、数字、'.'、'_' 或 '-'"),
    (re.compile(r"^invalid --env (.+): expected KEY=VALUE$"),
     "--env 的值 \\1 无效；应为 KEY=VALUE"),
    (re.compile(r"^invalid --env key (.+): expected \[A-Za-z_\]\[A-Za-z0-9_\]\*$"),
     "--env 的键 \\1 无效；应为 [A-Za-z_][A-Za-z0-9_]*"),
    (re.compile(r"^invalid --env value for (.+): control characters are not allowed$"),
     "--env 键 \\1 的值不允许包含控制字符"),
    (re.compile(r"^unknown action: (.+)$"), "未知的 service 操作：\\1"),
)

_ARGUMENT_ERROR_RE = re.compile(r"^argument (.+?): (.+)$")
_INVALID_CHOICE_RE = re.compile(r"^invalid choice: (.+) \(choose from (.+)\)$")
_TYPE_PATTERNS = (
    (re.compile(r"^expected an integer >= 1 \(got (.+)\)$"), "expected_integer", {}),
    (re.compile(r"^expected a number >= 1 \(got (.+)\)$"), "expected_number", {}),
    (re.compile(r"^expected a finite number between 0 and 99\.9 \(got (.+)\)$"), "expected_safety_margin", {}),
    (re.compile(r"^expected a finite positive USD amount \(got (.+)\)$"), "expected_positive_usd", {}),
    (re.compile(r"^expected an integer between 1 and 100 \(got (.+)\)$"), "expected_warn_pct", {}),
    (re.compile(r"^expected an integer between 0 and 65535 \(got (.+)\)$"), "expected_port", {"low": "0"}),
    (re.compile(r"^expected an integer between 1 and 65535 \(got (.+)\)$"), "expected_port", {"low": "1"}),
    (re.compile(r"^expected a date in YYYY-MM-DD format \(got (.+)\)$"), "expected_iso_date", {}),
    (re.compile(r"^expected an IANA zone name such as Europe/Berlin \(got (.+)\)$"), "expected_timezone", {}),
)
_PARSER_CLASSES = {}


def _cli_text(lang):
    return _CLI_TEXT["zh"] if lang == "zh" else _CLI_TEXT["en"]


def cli_message(lang, key, **kwargs):
    template = _cli_text(lang)[key]
    return template.format(**kwargs) if kwargs else template


def cli_lang_hint(raw_argv):
    """Return the raw --lang value found before argparse runs (None if absent)."""
    value = None
    i = 0
    while i < len(raw_argv):
        tok = raw_argv[i]
        if tok == "--lang" and i + 1 < len(raw_argv):
            value = raw_argv[i + 1]
            i += 2
            continue
        if tok.startswith("--lang="):
            value = tok.split("=", 1)[1]
        i += 1
    return value


def cli_error_language(hint=None):
    try:
        return lang_module.resolve_lang(hint)
    except ValueError:
        return "en"


def _choice_list(lang, raw_choices):
    found = re.findall(r"'([^']*)'", raw_choices) or [part.strip() for part in raw_choices.split(",")]
    return ("、" if lang == "zh" else ", ").join(found)


def _localize_argument_error(flag, inner, lang):
    match = _INVALID_CHOICE_RE.match(inner)
    if match:
        value = match.group(1)
        choices = _choice_list(lang, match.group(2))
        if flag == "range":
            return cli_message(lang, "unknown_command", value=value, choices=choices)
        if flag == "action":
            return cli_message(lang, "invalid_action", value=value, choices=choices)
        return cli_message(lang, "invalid_choice", flag=flag, value=value, choices=choices)
    if inner == "expected one argument":
        return cli_message(lang, "missing_value", flag=flag)
    for pattern, expected_key, extra in _TYPE_PATTERNS:
        found = pattern.match(inner)
        if found:
            return cli_message(lang, "invalid_value", flag=flag, value=found.group(1),
                               expected=cli_message(lang, expected_key, **extra))
    generic = re.match(r"^invalid .* value: (.+)$", inner)
    if generic:
        return cli_message(lang, "invalid_plain", flag=flag, value=generic.group(1))
    return inner


def localize_cli_message(message, lang):
    """Translate raw argparse/validation text into the one-line error body."""
    text = str(message)
    match = re.match(r"^unrecognized arguments?: (.+)$", text)
    if match:
        return cli_message(lang, "unrecognized", args=match.group(1))
    match = re.match(r"^the following arguments are required: (.+)$", text)
    if match:
        return cli_message(lang, "missing_required", names=match.group(1))
    match = _ARGUMENT_ERROR_RE.match(text)
    if match:
        return _localize_argument_error(match.group(1), match.group(2), lang)
    match = _INVALID_CHOICE_RE.match(text)
    if match:
        return cli_message(lang, "invalid_plain", flag="argument",
                           value=match.group(1))
    if lang == "zh":
        for pattern, replacement in _ZH_RAW_ERRORS:
            if pattern.match(text):
                return pattern.sub(replacement, text)
    return text


def cli_error_line(prog, message, lang):
    return (f"{prog}: {_cli_text(lang)['prefix']}"
            f"{localize_cli_message(message, lang)}\n")


def parser_class(lang="en"):
    """An ArgumentParser whose error() prints one localized line and exits 2.

    Created lazily so importing this module (and the `tokens line` fast path)
    never imports argparse.
    """
    key = "zh" if lang == "zh" else "en"
    cls = _PARSER_CLASSES.get(key)
    if cls is not None:
        return cls
    if "argparse" not in globals():
        __getattr__("argparse")  # only argparse; keep lazy modules unloaded

    class _CliArgumentParser(argparse.ArgumentParser):
        default_lang = key

        def error(self, message):
            active = getattr(self, "lang", self.default_lang)
            self.exit(2, cli_error_line(self.prog, message, active))

        def fail(self, key, **kwargs):
            active = getattr(self, "lang", self.default_lang)
            self.exit(2, f"{self.prog}: {_cli_text(active)['prefix']}"
                           f"{cli_message(active, key, **kwargs)}\n")

    _PARSER_CLASSES[key] = _CliArgumentParser
    return _CliArgumentParser


def __getattr__(name):
    if name == "argparse":
        mod = importlib.import_module("argparse")
        globals()[name] = mod
        return mod
    module_name = _LAZY_MODULES.get(name)
    if module_name is not None:
        mod = importlib.import_module(module_name, __package__)
        globals()[name] = mod
        return mod
    if name == "open_url":
        fn = importlib.import_module(".opener", __package__).open_url
        globals()[name] = fn
        return fn
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def _ensure_cli_imports():
    if "argparse" not in globals():
        __getattr__("argparse")
    for name in _LAZY_MODULES:
        if name not in globals():
            __getattr__(name)
    if "open_url" not in globals():
        __getattr__("open_url")


def _first_positional(raw_argv):
    i = 0
    n = len(raw_argv)
    first_positional = None
    while i < n:
        tok = raw_argv[i]
        if tok == "--version":
            return None
        if tok == "--":
            if i + 1 < n and first_positional is None:
                first_positional = raw_argv[i + 1]
            break
        if tok in _VALUE_FLAGS:
            i += 2
            continue
        if tok.startswith("-"):
            i += 1
            continue
        if first_positional is None:
            first_positional = tok
        i += 1
    return first_positional


def _is_line_argv(raw_argv):
    """Return True when argv invokes the fast-path `tokens line` command."""
    return _first_positional(raw_argv) == "line"


def _is_service_argv(raw_argv):
    """Return True when argv invokes the `tokens service` subcommand."""
    return _first_positional(raw_argv) == "service"


def _is_setup_argv(raw_argv):
    """Return True when argv invokes the `tokens setup` subcommand."""
    return _first_positional(raw_argv) == "setup"


def _is_pricing_argv(raw_argv):
    """Return True when argv invokes the `tokens pricing` subcommand."""
    return _first_positional(raw_argv) == "pricing"


def _is_budget_argv(raw_argv):
    """Return True when argv invokes the `tokens budget` subcommand."""
    return _first_positional(raw_argv) == "budget"


def _is_mcp_argv(raw_argv):
    """Return True when argv invokes the `tokens mcp` subcommand."""
    return _first_positional(raw_argv) == "mcp"


def _is_diff_argv(raw_argv):
    """Return True when argv invokes the `tokens diff` subcommand."""
    return _first_positional(raw_argv) == "diff"


def _is_badge_argv(raw_argv):
    """Return True when argv invokes the `tokens badge` subcommand."""
    return _first_positional(raw_argv) == "badge"


def _is_wrapped_argv(raw_argv):
    """Return True when argv invokes the `tokens wrapped` subcommand."""
    return _first_positional(raw_argv) == "wrapped"


def _is_completion_argv(raw_argv):
    """Return True when argv invokes the `tokens completion` subcommand."""
    return _first_positional(raw_argv) == "completion"


def _is_compare_argv(raw_argv):
    """Return True when argv invokes the `tokens compare` subcommand."""
    return _first_positional(raw_argv) == "compare"


def _is_heatmap_argv(raw_argv):
    """Return True when argv invokes the `tokens heatmap` subcommand."""
    return _first_positional(raw_argv) == "heatmap"


def _is_projects_argv(raw_argv):
    """Return True when argv invokes the `tokens projects` subcommand."""
    return _first_positional(raw_argv) == "projects"


def _is_alerts_argv(raw_argv):
    """Return True when argv invokes the `tokens alerts` subcommand."""
    return _first_positional(raw_argv) == "alerts"


def compute_window(mode, now, days, weeks, months):
    _ensure_cli_imports()
    if mode == "day":
        since = (now - timedelta(days=days - 1)).isoformat()
        focus = now.isoformat()
        label = "Today"
    elif mode == "week":
        ws = aggregate.week_start(now)
        since = (ws - timedelta(weeks=weeks - 1)).isoformat()
        focus = ws.isoformat()
        label = "This week"
    elif mode == "month":
        ms = aggregate.month_start(now)
        since = aggregate.add_months(ms, -(months - 1)).isoformat()
        focus = ms.isoformat()
        label = "This month"
    else:
        since = None
        focus = now.isoformat()
        label = "Today"
    return since, focus, label


# Per-command --help. English keeps the existing wording; Chinese is selected
# by --lang zh (or the locale default). `tokens --help` still shows every
# option, while `tokens <command> --help` lists only the options that command
# actually accepts.
_HELP_TEXT = {
    "en": {
        "description": (
            "Local-first token usage analytics for Claude Code, Gemini CLI, "
            "Codex, OpenCode, and Antigravity."
        ),
        "range": "report range or command (default: day)",
        "help": "show this help message and exit",
        "version": "show program's version number and exit",
        "since": (
            "inclusive start date (YYYY-MM-DD, YYYY-MM, today, yesterday, "
            "Nd/Nw/Nm such as 7d/2w/3m, this-week, last-week, this-month, "
            "last-month, or 今天/昨天/本周/上周/本月/上月)"
        ),
        "until": (
            "inclusive end date (same formats as --since; period names and "
            "YYYY-MM resolve to the period's last day)"
        ),
        "days": "days shown in day mode",
        "weeks": "weeks shown in week mode",
        "months": "months shown in month mode",
        "source": "log source; repeat to combine sources (default: auto)",
        "html": "write a static HTML report",
        "dashboard": "write the interactive offline dashboard",
        "anonymize": "pseudonymize identifiers in dashboard, demo, serve, digest, top, or export mode",
        "open": "open generated HTML in the default browser",
        "output": "output directory (default: ./out); with digest, export, or card, a file path (- for stdout with card)",
        "timezone": "IANA timezone, for example Europe/Berlin",
        "lang": "terminal and static HTML language (en or zh; default: system locale)",
        "no_cache": "ignore the file cache and re-read logs",
        "models": "with doctor, show how Claude request names map to models",
        "paths": "with doctor, show privacy-safe source path diagnostics (read-only)",
        "ccr": "with doctor, show read-only Claude Code Router (ccr) SQLite diagnostics",
        "markdown": "print a GitHub-flavored Markdown card (doctor paths/ccr, quota, or digest compare)",
        "route": "with quota, recommend which AI tool to route the next task to",
        "exclude": "with quota --route, comma-separated tool names to exclude",
        "batch_budget": "with quota, evaluate safe parallel batch budget from official windows only",
        "safety_margin": "with quota --batch-budget, reserve margin percentage in [0, 99.9] (default: 15.0)",
        "json": "with doctor, quota, outcomes, line, top, or digest compare, print machine-readable JSON",
        "limit": "with top, maximum number of sessions to show (default: 10)",
        "kind": "with export, dataset to export: daily, cost, or sessions (default: daily)",
        "csv": "with export, write RFC 4180 CSV (default)",
        "jsonl": "with export, write JSON Lines instead of CSV",
        "no_bom": "with export --csv, omit the UTF-8 BOM",
        "theme": "with card, visual theme: dark or light (default: dark)",
        "skin": "with card or wrapped, surface finish: classic, glass, titanium, or ink (default: classic)",
        "demo": "with card, use synthetic demo data without reading local AI CLI logs",
        "format": "with line, custom template using {cost} {session_cost} {tokens} {top} {top_share} {delta} {age} {unpriced} {quota} {budget}; with export, output format: csv, json, jsonl, or md",
        "format_export": "with export, output format: csv, json, jsonl, or md (default: csv)",
        "day": "with digest, report only today",
        "compare": "with digest, compare the selected window against the previous equal-length period",
        "copy": "with digest, copy the Markdown to the clipboard",
        "on_demand": "check logs only on dashboard or API reads when due (serve only)",
        "interval": "live Dashboard check interval in seconds (default: 300)",
        "port": "live Dashboard loopback port for serve/line; 0 chooses a free port (default: 8765)",
        "cmd_day": "Daily terminal report for the last N days (default 14).",
        "cmd_week": "Weekly terminal report for the last N weeks (default 8).",
        "cmd_month": "Monthly terminal report for the last N months (default 6).",
        "cmd_all": "Daily terminal report over all available history.",
        "cmd_dashboard": "Write a self-contained offline HTML dashboard for the selected range.",
        "cmd_demo": "Write a private synthetic demo dashboard without reading local AI CLI logs.",
        "cmd_serve": "Start the loopback-only live dashboard and rescan local logs in the background.",
        "cmd_doctor": "Diagnose timezone, directories, sources, pricing coverage, and attribution coverage.",
        "cmd_quota": "Report subscription rate-limit windows (Codex official, Claude estimate, OpenCode unsupported).",
        "cmd_outcomes": "Read-only git outcomes: commits, surviving lines, rework tax, and cost per commit by project, model, and tool.",
        "cmd_digest": "Print a Markdown day or period digest; optionally copy it or write it to a file.",
        "cmd_top": "Rank sessions by token usage and cost.",
        "cmd_export": "Export aggregated records as CSV, JSON, JSON Lines, or Markdown.",
        "cmd_card": "Generate a shareable, anonymized 1200x630 SVG usage summary card.",
        "ex_day": "Examples:\n  tokens day --days 7 --source claude\n  tokens day --html --open",
        "ex_week": "Examples:\n  tokens week --weeks 4\n  tokens week --source codex",
        "ex_month": "Examples:\n  tokens month --months 12 --lang zh\n  tokens month --since 2026-01-01 --until 2026-06-30",
        "ex_all": "Examples:\n  tokens all --source opencode\n  tokens all --html --output out/html",
        "ex_dashboard": "Examples:\n  tokens dashboard --open\n  tokens dashboard --anonymize --output out/dash",
        "ex_demo": "Examples:\n  tokens demo --open\n  tokens demo --lang zh",
        "ex_serve": "Examples:\n  tokens serve --open\n  tokens serve --port 0 --interval 5",
        "ex_doctor": "Examples:\n  tokens doctor\n  tokens doctor --models --json\n  tokens doctor --paths --markdown\n  tokens doctor --ccr --markdown",
        "ex_quota": "Examples:\n  tokens quota\n  tokens quota --source codex --json\n  tokens quota --route --exclude codex,opencode\n  tokens quota --batch-budget --safety-margin 20 --markdown",
        "ex_outcomes": "Examples:\n  tokens outcomes --since 2026-10-01\n  tokens outcomes --json",
        "ex_digest": "Examples:\n  tokens digest --day --copy\n  tokens digest --since 2026-11-01 --output report.md\n  tokens digest --compare --json",
        "ex_top": "Examples:\n  tokens top --limit 20\n  tokens top --json --anonymize",
        "ex_export": "Examples:\n  tokens export --kind daily --output daily.csv\n  tokens export --kind sessions --format jsonl --output sessions.jsonl\n  tokens export --kind cost --format md",
        "ex_card": "Examples:\n  tokens card --demo --output card.svg\n  tokens card --since 30d --theme light --skin glass --lang zh --output -",
    },
    "zh": {
        "description": "本地优先的 token 用量与花费分析，支持 Claude Code、Gemini CLI、Codex、OpenCode 与 Antigravity。",
        "range": "报告模式或子命令（默认 day）",
        "help": "显示此帮助信息并退出",
        "version": "显示版本号并退出",
        "since": (
            "起始日期（含当天）：YYYY-MM-DD、YYYY-MM、today/今天、yesterday/昨天、"
            "Nd/Nw/Nm（如 7d/2w/3m）、this-week/本周、last-week/上周、this-month/本月、last-month/上月"
        ),
        "until": "结束日期（含当天），格式同 --since；周期名与 YYYY-MM 取该周期最后一天",
        "days": "day 模式显示的天数",
        "weeks": "week 模式显示的周数",
        "months": "month 模式显示的月数",
        "source": "日志来源；可重复指定以合并多个来源（默认：auto）",
        "html": "额外写出一份静态 HTML 报告",
        "dashboard": "写出可交互的离线 Dashboard",
        "anonymize": "对 dashboard、demo、serve、digest、top 或 export 模式中的标识做假名化",
        "open": "生成 HTML 后用默认浏览器打开",
        "output": "输出目录（默认 ./out）；digest、export 与 card 下为文件路径（card 支持 - 输出到标准输出）",
        "timezone": "IANA 时区，例如 Europe/Berlin",
        "lang": "终端与静态 HTML 报告语言（en 或 zh；默认：系统 locale）",
        "no_cache": "忽略文件缓存，重新读取日志",
        "models": "与 doctor 联用：展示 Claude 请求名到模型的归属",
        "paths": "与 doctor 联用：只读展示隐私安全的数据源路径诊断",
        "ccr": "与 doctor 联用：只读展示 Claude Code Router（ccr）SQLite 健康与路由诊断",
        "markdown": "输出 GitHub 风格 Markdown 卡片（doctor paths/ccr、quota 或 digest compare）",
        "route": "与 quota 联用：根据额度余量推荐下一个派活工具",
        "exclude": "与 quota --route 联用：逗号分隔要排除的工具名",
        "batch_budget": "与 quota 联用：仅基于官方额度窗口评估安全并行批量预算",
        "safety_margin": "与 quota --batch-budget 联用：预留安全余量百分比，范围 [0, 99.9]（默认 15.0）",
        "json": "与 doctor、quota、outcomes、line、top 或 digest compare 联用：输出机器可读 JSON",
        "limit": "与 top 联用：最多显示的会话数（默认 10）",
        "kind": "与 export 联用：导出数据集 daily、cost 或 sessions（默认 daily）",
        "csv": "与 export 联用：输出 RFC 4180 CSV（默认）",
        "jsonl": "与 export 联用：输出 JSON Lines 而不是 CSV",
        "no_bom": "与 export --csv 联用：不写 UTF-8 BOM",
        "theme": "与 card 联用：视觉主题 dark 或 light（默认 dark）",
        "skin": "与 card 或 wrapped 联用：材质皮肤 classic、glass、titanium 或 ink（默认 classic）",
        "demo": "与 card 联用：使用合成演示数据，不读取本机 AI CLI 日志",
        "format": "与 line 联用：自定义模板，可用 {cost} {session_cost} {tokens} {top} {top_share} {delta} {age} {unpriced} {quota} {budget}；与 export 联用：输出格式 csv、json、jsonl 或 md",
        "format_export": "与 export 联用：输出格式 csv、json、jsonl 或 md（默认 csv）",
        "day": "与 digest 联用：只统计今天",
        "compare": "与 digest 联用：将选定时间窗口与紧邻的前一个等长周期自动对比",
        "copy": "与 digest 联用：把 Markdown 复制到剪贴板",
        "on_demand": "仅在访问看板或读取接口且到达检查时间时扫描（仅限 serve）",
        "interval": "实时 Dashboard 检查间隔秒数（默认 300）",
        "port": "serve/line 的实时 Dashboard 本机回环端口；0 表示自动选空闲端口（默认 8765）",
        "cmd_day": "按天汇总的终端报告，默认最近 14 天。",
        "cmd_week": "按周汇总的终端报告，默认最近 8 周。",
        "cmd_month": "按月汇总的终端报告，默认最近 6 个月。",
        "cmd_all": "按天汇总全部历史记录。",
        "cmd_dashboard": "为所选日期范围生成可离线打开的单文件 HTML Dashboard。",
        "cmd_demo": "生成私有的合成演示 Dashboard，不读取本机 AI CLI 日志。",
        "cmd_serve": "启动仅绑定本机回环地址的实时 Dashboard，并在后台周期扫描本地日志。",
        "cmd_doctor": "检查时区、目录、来源、定价覆盖与归属覆盖。",
        "cmd_quota": "查看订阅额度窗口（Codex 为官方快照、Claude 为估算、OpenCode 不支持）。",
        "cmd_outcomes": "只读统计 git 投入产出：按项目、模型与工具给出提交、留存行、返工税与每提交成本。",
        "cmd_digest": "输出 Markdown 日报或周期摘要，可复制到剪贴板或写入文件。",
        "cmd_top": "按 token 用量与花费给会话排行。",
        "cmd_export": "把聚合记录导出为 CSV、JSON、JSON Lines 或 Markdown。",
        "cmd_card": "生成可分享的匿名 1200x630 SVG 用量摘要卡片。",
        "ex_day": "示例：\n  tokens day --days 7 --source claude\n  tokens day --html --open",
        "ex_week": "示例：\n  tokens week --weeks 4\n  tokens week --source codex",
        "ex_month": "示例：\n  tokens month --months 12 --lang zh\n  tokens month --since 2026-01-01 --until 2026-06-30",
        "ex_all": "示例：\n  tokens all --source opencode\n  tokens all --html --output out/html",
        "ex_dashboard": "示例：\n  tokens dashboard --open\n  tokens dashboard --anonymize --output out/dash",
        "ex_demo": "示例：\n  tokens demo --open\n  tokens demo --lang zh",
        "ex_serve": "示例：\n  tokens serve --open\n  tokens serve --port 0 --interval 5",
        "ex_doctor": "示例：\n  tokens doctor\n  tokens doctor --models --json\n  tokens doctor --paths --markdown\n  tokens doctor --ccr --markdown",
        "ex_quota": "示例：\n  tokens quota\n  tokens quota --source codex --json\n  tokens quota --route --exclude codex,opencode\n  tokens quota --batch-budget --safety-margin 20 --markdown",
        "ex_outcomes": "示例：\n  tokens outcomes --since 2026-10-01\n  tokens outcomes --json",
        "ex_digest": "示例：\n  tokens digest --day --copy\n  tokens digest --since 2026-11-01 --output report.md\n  tokens digest --compare --json",
        "ex_top": "示例：\n  tokens top --limit 20\n  tokens top --json --anonymize",
        "ex_export": "示例：\n  tokens export --kind daily --output daily.csv\n  tokens export --kind sessions --format jsonl --output sessions.jsonl\n  tokens export --kind cost --format md",
        "ex_card": "示例：\n  tokens card --demo --output card.svg\n  tokens card --since 30d --theme light --skin glass --lang zh --output -",
    },
}

# Options each subcommand actually uses; line and service keep their own help
# (fast-path parsers in line.py / service.py).
_OPTION_HELP = (
    ("--lang", "lang"),
    ("--timezone", "timezone"),
    ("--no-cache", "no_cache"),
    ("--source", "source"),
    ("--since", "since"),
    ("--until", "until"),
    ("--days", "days"),
    ("--weeks", "weeks"),
    ("--months", "months"),
    ("--html", "html"),
    ("--dashboard", "dashboard"),
    ("--anonymize", "anonymize"),
    ("--open", "open"),
    ("--output", "output"),
    ("--models", "models"),
    ("--paths", "paths"),
    ("--ccr", "ccr"),
    ("--markdown", "markdown"),
    ("--route", "route"),
    ("--exclude", "exclude"),
    ("--batch-budget", "batch_budget"),
    ("--safety-margin", "safety_margin"),
    ("--json", "json"),
    ("--limit", "limit"),
    ("--kind", "kind"),
    ("--csv", "csv"),
    ("--jsonl", "jsonl"),
    ("--no-bom", "no_bom"),
    ("--theme", "theme"),
    ("--skin", "skin"),
    ("--demo", "demo"),
    ("--format", "format"),
    ("--day", "day"),
    ("--compare", "compare"),
    ("--copy", "copy"),
    ("--on-demand", "on_demand"),
    ("--interval", "interval"),
    ("--port", "port"),
    ("--version", "version"),
)
_COMMAND_OPTIONS = {
    "day": {"--since", "--until", "--days", "--source", "--html", "--dashboard",
            "--anonymize", "--open", "--output", "--timezone", "--lang", "--no-cache"},
    "week": {"--since", "--until", "--weeks", "--source", "--html", "--dashboard",
             "--anonymize", "--open", "--output", "--timezone", "--lang", "--no-cache"},
    "month": {"--since", "--until", "--months", "--source", "--html", "--dashboard",
              "--anonymize", "--open", "--output", "--timezone", "--lang", "--no-cache"},
    "all": {"--since", "--until", "--source", "--html", "--dashboard", "--anonymize",
            "--open", "--output", "--timezone", "--lang", "--no-cache"},
    "dashboard": {"--since", "--until", "--source", "--anonymize", "--open",
                  "--output", "--timezone", "--lang", "--no-cache"},
    "demo": {"--since", "--until", "--source", "--anonymize", "--open",
             "--output", "--timezone", "--lang", "--no-cache"},
    "serve": {"--since", "--until", "--source", "--anonymize", "--open",
              "--on-demand", "--interval", "--port", "--timezone", "--lang", "--no-cache"},
    "doctor": {"--since", "--until", "--source", "--models", "--paths", "--ccr", "--markdown",
               "--json", "--output", "--timezone", "--lang", "--no-cache"},
    "quota": {"--source", "--route", "--exclude", "--batch-budget", "--safety-margin",
              "--markdown", "--json", "--timezone", "--lang", "--no-cache"},
    "outcomes": {"--since", "--until", "--source", "--json",
                 "--timezone", "--lang", "--no-cache"},
    "digest": {"--since", "--until", "--source", "--anonymize", "--output",
               "--day", "--compare", "--markdown", "--json", "--copy", "--timezone", "--lang", "--no-cache"},
    "top": {"--since", "--until", "--source", "--anonymize", "--json", "--limit",
            "--timezone", "--lang", "--no-cache"},
    "export": {"--since", "--until", "--source", "--anonymize", "--output",
               "--kind", "--format", "--csv", "--jsonl", "--no-bom",
               "--timezone", "--lang", "--no-cache"},
    "card": {"--since", "--until", "--source", "--output", "--theme", "--skin",
             "--lang", "--demo", "--timezone", "--no-cache"},
}


def _help_text(lang, key):
    return _HELP_TEXT["zh" if lang == "zh" else "en"][key]


def _add_options(parser, lang, allowed, command=None):
    """Add CLI options in canonical order; ``allowed=None`` adds every option."""
    text = lambda key: _help_text(lang, key)  # noqa: E731
    want = lambda flag: allowed is None or flag in allowed  # noqa: E731
    if want("--lang"):
        parser.add_argument("--lang", choices=lang_module.SUPPORTED, help=text("lang"))
    if want("--timezone"):
        parser.add_argument("--timezone", metavar="ZONE", help=text("timezone"))
    if want("--no-cache"):
        parser.add_argument("--no-cache", action="store_true", help=text("no_cache"))
    if want("--source"):
        parser.add_argument("--source", action="append",
                            choices=sorted(source_registry.NAMES) + ["auto"],
                            help=text("source"))
    if want("--since"):
        parser.add_argument("--since", metavar="DATE", help=text("since"))
    if want("--until"):
        parser.add_argument("--until", metavar="DATE", help=text("until"))
    if want("--days"):
        parser.add_argument("--days", type=_positive_int, default=14, help=text("days"))
    if want("--weeks"):
        parser.add_argument("--weeks", type=_positive_int, default=8, help=text("weeks"))
    if want("--months"):
        parser.add_argument("--months", type=_positive_int, default=6, help=text("months"))
    if want("--html"):
        parser.add_argument("--html", action="store_true", help=text("html"))
    if want("--dashboard"):
        parser.add_argument("--dashboard", action="store_true", help=text("dashboard"))
    if want("--anonymize"):
        parser.add_argument("--anonymize", action="store_true", help=text("anonymize"))
    if want("--open"):
        parser.add_argument("--open", action="store_true", help=text("open"))
    if want("--output"):
        parser.add_argument("--output", metavar="PATH", help=text("output"))
    if want("--models"):
        parser.add_argument("--models", action="store_true", help=text("models"))
    if want("--paths"):
        parser.add_argument("--paths", action="store_true", help=text("paths"))
    if want("--ccr"):
        parser.add_argument("--ccr", action="store_true", help=text("ccr"))
    if want("--markdown"):
        parser.add_argument("--markdown", action="store_true", help=text("markdown"))
    if want("--route"):
        parser.add_argument("--route", action="store_true", help=text("route"))
    if want("--exclude"):
        parser.add_argument("--exclude", default=None, metavar="TOOLS", help=text("exclude"))
    if want("--batch-budget"):
        parser.add_argument("--batch-budget", action="store_true", help=text("batch_budget"))
    if want("--safety-margin"):
        parser.add_argument("--safety-margin", type=_safety_margin_pct, default=None,
                            metavar="PCT", help=text("safety_margin"))
    if want("--json"):
        parser.add_argument("--json", action="store_true", help=text("json"))
    if want("--limit"):
        parser.add_argument("--limit", type=_positive_int, default=None, help=text("limit"))
    if want("--kind"):
        parser.add_argument("--kind", choices=export_cli.KINDS, help=text("kind"))
    if want("--csv"):
        parser.add_argument("--csv", action="store_true", help=text("csv"))
    if want("--jsonl"):
        parser.add_argument("--jsonl", action="store_true", help=text("jsonl"))
    if want("--no-bom"):
        parser.add_argument("--no-bom", action="store_true", help=text("no_bom"))
    if want("--theme"):
        parser.add_argument("--theme", choices=("dark", "light"), default=None, help=text("theme"))
    if want("--skin"):
        parser.add_argument("--skin", choices=("classic", "glass", "titanium", "ink"),
                            default=None, help=text("skin"))
    if want("--demo"):
        parser.add_argument("--demo", action="store_true", help=text("demo"))
    if want("--format"):
        if command == "export":
            parser.add_argument("--format", metavar="FORMAT", help=text("format_export"))
        else:
            parser.add_argument("--format", metavar="TEMPLATE", help=text("format"))
    if want("--day"):
        parser.add_argument("--day", action="store_true", help=text("day"))
    if want("--compare"):
        parser.add_argument("--compare", action="store_true", help=text("compare"))
    if want("--copy"):
        parser.add_argument("--copy", action="store_true", help=text("copy"))
    if want("--on-demand"):
        parser.add_argument("--on-demand", action="store_true", help=text("on_demand"))
    if want("--interval"):
        parser.add_argument("--interval", type=_positive_float, default=300.0,
                            help=text("interval"))
    if want("--port"):
        parser.add_argument("--port", type=_port, default=8765, help=text("port"))
    if want("--version"):
        parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")


def _add_help_action(parser, lang):
    parser.add_argument("-h", "--help", action="help", help=_help_text(lang, "help"))


def build_parser(lang="en"):
    """Full overview parser (`tokens --help`); lists every command and option."""
    _ensure_cli_imports()
    parser = parser_class(lang)(
        prog="tokens",
        description=_help_text(lang, "description"),
        add_help=False,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("range", nargs="?", default="day", choices=RANGES,
                        help=_help_text(lang, "range"))
    _add_options(parser, lang, None)
    _add_help_action(parser, lang)
    return parser


def build_command_parser(command, lang="en"):
    """Help-only parser for one subcommand: only the options it accepts."""
    _ensure_cli_imports()
    parser = parser_class(lang)(
        prog=f"tokens {command}",
        description=_help_text(lang, f"cmd_{command}"),
        epilog=_help_text(lang, f"ex_{command}"),
        add_help=False,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    _add_options(parser, lang, _COMMAND_OPTIONS[command] | {"--version"}, command=command)
    _add_help_action(parser, lang)
    return parser


def _help_request(raw_argv):
    """Return (command, lang_hint) when -h/--help is asked for, else None."""
    command = None
    lang_hint = None
    saw_help = False
    i = 0
    n = len(raw_argv)
    while i < n:
        tok = raw_argv[i]
        if tok == "--":
            break
        if tok in ("-h", "--help"):
            saw_help = True
            i += 1
            continue
        if tok == "--version" and not saw_help:
            # argparse prints the version first when it precedes --help.
            return None
        if tok == "--lang" and i + 1 < n:
            lang_hint = raw_argv[i + 1]
            i += 2
            continue
        if tok.startswith("--lang="):
            lang_hint = tok.split("=", 1)[1]
            i += 1
            continue
        if tok in _VALUE_FLAGS:
            i += 2
            continue
        if tok.startswith("-"):
            i += 1
            continue
        if command is None:
            command = tok
        i += 1
    if not saw_help:
        return None
    return command, lang_hint


# Counts above this are never meaningful (and overflow timedelta math), so
# reject them as bad input instead of crashing later in compute_window.
_MAX_COUNT = 366000


def _positive_int(value):
    try:
        number = int(value)
    except ValueError:
        number = None
    if number is None or number < 1 or number > _MAX_COUNT:
        raise argparse.ArgumentTypeError(f"expected an integer >= 1 (got {value!r})")
    return number


def _positive_float(value):
    try:
        number = float(value)
    except ValueError:
        number = None
    if number is None or number != number or number == float("inf") or number < 1:
        raise argparse.ArgumentTypeError(f"expected a number >= 1 (got {value!r})")
    return number


def _safety_margin_pct(value):
    import math
    try:
        number = float(value)
    except ValueError:
        number = None
    if number is None or not math.isfinite(number) or number < 0.0 or number > 99.9:
        raise argparse.ArgumentTypeError(
            f"expected a finite number between 0 and 99.9 (got {value!r})"
        )
    return 0.0 if number == 0.0 else number


def _port(value):
    try:
        number = int(value)
    except ValueError:
        number = None
    if number is None or number < 0 or number > 65535:
        raise argparse.ArgumentTypeError(
            f"expected an integer between 0 and 65535 (got {value!r})")
    return number


_DATE_FORMATS_HELP = (
    "YYYY-MM-DD, YYYY-MM, today, yesterday, Nd/Nw/Nm (e.g. 7d, 2w, 3m), "
    "this-week, last-week, this-month, last-month, "
    "or Chinese aliases 今天/昨天/本周/上周/本月/上月"
)
_ISO_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}", re.ASCII)
_ISO_MONTH_RE = re.compile(r"(\d{4})-(\d{2})", re.ASCII)
_RELATIVE_OFFSET_RE = re.compile(r"([1-9]\d*)([dwm])", re.ASCII)
_RELATIVE_ALIASES = {
    "today": "today",
    "今天": "today",
    "yesterday": "yesterday",
    "昨天": "yesterday",
    "this-week": "this-week",
    "本周": "this-week",
    "last-week": "last-week",
    "上周": "last-week",
    "this-month": "this-month",
    "本月": "this-month",
    "last-month": "last-month",
    "上月": "last-month",
}


def _month_bounds(year, month):
    last_day = calendar.monthrange(year, month)[1]
    return date(year, month, 1), date(year, month, last_day)


def _subtract_months(anchor, months):
    month_index = anchor.year * 12 + (anchor.month - 1) - months
    year, month0 = divmod(month_index, 12)
    month = month0 + 1
    if year < 1:
        raise ValueError("date out of range")
    day = min(anchor.day, calendar.monthrange(year, month)[1])
    return date(year, month, day)


def parse_relative_date(text, today, *, bound="since"):
    """Parse an absolute or relative date string relative to ``today``.

    ``bound`` selects the interval endpoint for period expressions
    (``YYYY-MM``, ``this-week``, ``last-week``, ``this-month``, ``last-month``
    and their Chinese aliases): ``"since"`` returns the start date and
    ``"until"`` returns the inclusive end date.
    """
    if bound not in ("since", "until"):
        raise ValueError(f"unsupported bound: {bound!r}")
    if not isinstance(text, str):
        raise ValueError("date must be a string")
    if isinstance(today, datetime):
        today = today.date()

    raw = text.strip()
    if not raw:
        raise ValueError("empty date")

    if _ISO_DATE_RE.fullmatch(raw):
        return date.fromisoformat(raw)

    month_match = _ISO_MONTH_RE.fullmatch(raw)
    if month_match:
        year = int(month_match.group(1))
        month = int(month_match.group(2))
        if year < 1 or not (1 <= month <= 12):
            raise ValueError(f"invalid month: {raw}")
        start, end = _month_bounds(year, month)
        return start if bound == "since" else end

    key = raw.lower()
    canonical = _RELATIVE_ALIASES.get(key)
    if canonical is not None:
        try:
            if canonical == "today":
                return today
            if canonical == "yesterday":
                return today - timedelta(days=1)
            if canonical == "this-week":
                start = today - timedelta(days=today.weekday())
                return start if bound == "since" else start + timedelta(days=6)
            if canonical == "last-week":
                start = today - timedelta(days=today.weekday() + 7)
                return start if bound == "since" else start + timedelta(days=6)
            if canonical == "this-month":
                start, end = _month_bounds(today.year, today.month)
                return start if bound == "since" else end
            if canonical == "last-month":
                if today.month == 1:
                    year, month = today.year - 1, 12
                else:
                    year, month = today.year, today.month - 1
                start, end = _month_bounds(year, month)
                return start if bound == "since" else end
        except OverflowError as exc:
            raise ValueError(f"date out of range: {raw}") from exc

    offset_match = _RELATIVE_OFFSET_RE.fullmatch(key)
    if offset_match:
        amount = int(offset_match.group(1))
        unit = offset_match.group(2)
        try:
            if unit == "d":
                return today - timedelta(days=amount - 1)
            if unit == "w":
                return today - timedelta(days=amount * 7 - 1)
            return _subtract_months(today, amount)
        except OverflowError as exc:
            raise ValueError(f"date offset out of range: {raw}") from exc

    raise ValueError(f"unsupported date: {raw}")


def _date(value, flag, parser, today=None):
    if value is None:
        return None
    if today is None:
        _ensure_cli_imports()
        today = datetime.now(config.TZ).date()
    bound = "until" if flag == "--until" else "since"
    try:
        return parse_relative_date(value, today, bound=bound).isoformat()
    except ValueError:
        lang = getattr(parser, "lang", "en")
        _fail(parser, "invalid_value", flag=flag, value=repr(value),
              expected=cli_message(lang, "expected_date"))


def _fail(parser, key, **kwargs):
    """Raise a catalog error through a localizing parser (best effort fallback)."""
    fail = getattr(parser, "fail", None)
    if fail is not None:
        fail(key, **kwargs)
    parser.error(cli_message(getattr(parser, "lang", "en"), key, **kwargs))


def _configure(args, parser):
    try:
        args.lang = lang_module.resolve_lang(args.lang)
    except ValueError:
        if args.lang is None:
            import os
            bad_flag = "TOKENS_LANG"
            bad_val = os.environ.get("TOKENS_LANG")
        else:
            bad_flag = "--lang"
            bad_val = args.lang
        sep = "、" if getattr(parser, "lang", "en") == "zh" else ", "
        _fail(parser, "invalid_choice", flag=bad_flag, value=repr(bad_val),
              choices=sep.join(lang_module.SUPPORTED))
    parser.lang = args.lang
    if args.output and args.range not in ("digest", "export", "card"):
        config.set_output_dir(args.output)
    if args.timezone:
        try:
            config.set_timezone(args.timezone)
        except ValueError:
            _fail(parser, "invalid_value", flag="--timezone", value=repr(args.timezone),
                  expected=cli_message(args.lang, "expected_timezone"))
    today = (
        datetime.now(config.TZ).date()
        if (args.since is not None or args.until is not None)
        else None
    )
    args.since = _date(args.since, "--since", parser, today=today)
    args.until = _date(args.until, "--until", parser, today=today)
    if args.since and args.until and args.since > args.until:
        _fail(parser, "since_after_until", since=args.since, until=args.until)
    if args.anonymize and not (
        args.dashboard or args.range in ("dashboard", "demo", "serve", "digest", "top", "export")
    ):
        _fail(parser, "req_anonymize")
    if args.on_demand and args.range != "serve":
        _fail(parser, "req_on_demand")
    if args.models and args.range != "doctor":
        _fail(parser, "req_models")
    if args.paths and args.range != "doctor":
        _fail(parser, "req_paths")
    if args.ccr and args.range != "doctor":
        _fail(parser, "req_ccr")
    if args.paths and args.models:
        _fail(parser, "conflict_paths_models")
    if args.paths and args.ccr:
        _fail(parser, "conflict_paths_ccr")
    if args.ccr and args.models:
        _fail(parser, "conflict_ccr_models")
    if args.compare and args.range != "digest":
        _fail(parser, "req_compare")
    if args.markdown and not (
        (args.range == "doctor" and (args.paths or args.ccr))
        or args.range == "quota"
        or (args.range == "digest" and args.compare)
    ):
        _fail(parser, "req_markdown")
    if args.json and args.markdown:
        _fail(parser, "conflict_json_markdown")
    if args.route and args.range != "quota":
        _fail(parser, "req_route")
    if args.batch_budget and args.range != "quota":
        _fail(parser, "req_batch_budget")
    if args.route and args.batch_budget:
        _fail(parser, "conflict_route_batch_budget")
    if args.exclude is not None and not (args.range == "quota" and args.route):
        _fail(parser, "req_exclude")
    if args.safety_margin is not None and not (args.range == "quota" and args.batch_budget):
        _fail(parser, "req_safety_margin")
    if args.format is not None and args.range not in ("line", "export"):
        _fail(parser, "req_format")
    if args.limit is not None and args.range != "top":
        _fail(parser, "req_limit")
    if args.json and not (
        args.range in ("doctor", "quota", "outcomes", "line", "top")
        or (args.range == "digest" and args.compare)
    ):
        _fail(parser, "req_json")
    if args.kind is not None and args.range != "export":
        _fail(parser, "req_kind")
    if (args.csv or args.jsonl) and args.range != "export":
        _fail(parser, "req_csv_jsonl")
    if args.no_bom and args.range != "export":
        _fail(parser, "req_no_bom")
    if args.csv and args.jsonl:
        _fail(parser, "conflict_csv_jsonl")
    if args.range == "export" and args.format is not None:
        if args.csv or args.jsonl:
            _fail(parser, "conflict_export_format")
        if args.format not in export_cli.FORMATS:
            sep = "、" if args.lang == "zh" else ", "
            _fail(parser, "invalid_choice", flag="--format", value=repr(args.format),
                  choices=sep.join(export_cli.FORMATS))
    if args.day and args.range != "digest":
        _fail(parser, "req_day")
    if args.copy and args.range != "digest":
        _fail(parser, "req_copy")
    if args.theme is not None and args.range != "card":
        _fail(parser, "req_theme")
    if args.skin is not None and args.range != "card":
        _fail(parser, "req_skin")
    if args.demo and args.range != "card":
        _fail(parser, "req_demo")


def _print_text_safe(text, *, flush=False):
    try:
        print(text, flush=flush)
    except UnicodeEncodeError:
        encoding = getattr(sys.stdout, "encoding", None) or "ascii"
        safe = text.encode(encoding, errors="replace").decode(encoding, errors="replace")
        print(safe, flush=flush)


def _print_json_safe(payload):
    raw = json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False)
    try:
        print(raw)
    except UnicodeEncodeError:
        print(json.dumps(payload, ensure_ascii=True, indent=2, allow_nan=False))


def _open_generated(path):
    try:
        opened = report_dashboard.open_path(path)
    except OSError as exc:
        print(f"Could not open the browser: {exc}", file=sys.stderr)
        return
    if opened is False:
        print(f"Could not open the browser automatically. Open this file: {path}", file=sys.stderr)


def _no_records_message(sources, lang="en"):
    if lang == "zh":
        print("未找到受支持的 token 日志。", file=sys.stderr)
        for source in sources:
            registered = source_registry.BY_NAME.get(source)
            print(f"  {source}: {registered.root() if registered else '未知来源'}",
                  file=sys.stderr)
        print(
            "请运行 `tokens doctor`（源码检出可用 `./run doctor`）逐项检查来源。",
            file=sys.stderr,
        )
        print(
            "也可以运行 `tokens demo --open`（或 `./run demo --open`）体验离线合成示例。",
            file=sys.stderr,
        )
        return
    print("No supported token logs were found.", file=sys.stderr)
    for source in sources:
        registered = source_registry.BY_NAME.get(source)
        print(f"  {source}: {registered.root() if registered else 'unknown source'}",
              file=sys.stderr)
    print(
        "Run `tokens doctor` (or `./run doctor` in a source checkout) "
        "for a source-by-source check.",
        file=sys.stderr,
    )
    print(
        "Try the private synthetic demo with `tokens demo --open` "
        "(or `./run demo --open`).",
        file=sys.stderr,
    )


COLD_START_HINT_DELAY = 3.0
COLD_START_HINT_TEXT = {
    "zh": {
        "reading": "正在首次读取日志，可能需要几秒钟…",
    },
    "en": {
        "reading": "Reading logs for the first time, this may take a few seconds...",
    },
}


def _stream_is_tty(stream):
    isatty = getattr(stream, "isatty", None)
    if not callable(isatty):
        return False
    try:
        return bool(isatty())
    except (OSError, ValueError):
        return False


class _ColdStartHint:
    """Print one progress line to TTY stderr if log reading exceeds ``delay`` seconds.

    Never prints when stderr is not a TTY or when disabled (e.g. ``--json``),
    and is never entered by ``tokens line`` or ``tokens serve``.
    """

    def __init__(self, lang="en", *, delay=None, stream=None, enabled=True):
        self.lang = "zh" if lang == "zh" else "en"
        self.delay = COLD_START_HINT_DELAY if delay is None else delay
        self.stream = sys.stderr if stream is None else stream
        self.enabled = bool(enabled)
        self._timer = None
        self._lock = None
        self._done = False
        self.emitted = False

    def __enter__(self):
        if (not self.enabled or self.delay is None or self.delay < 0
                or not _stream_is_tty(self.stream)):
            return self
        import threading
        self._lock = threading.Lock()
        timer = threading.Timer(self.delay, self._emit)
        timer.daemon = True
        self._timer = timer
        timer.start()
        return self

    def _emit(self):
        with self._lock:
            if self._done:
                return
            msg = COLD_START_HINT_TEXT[self.lang]["reading"]
            try:
                print(msg, file=self.stream, flush=True)
                self.emitted = True
            except OSError:
                pass

    def __exit__(self, exc_type, exc, tb):
        if self._timer is not None:
            with self._lock:
                self._done = True
            self._timer.cancel()
        return False


def _windows_pipe_encoding():
    """Keep redirected bilingual text readable on legacy Windows code pages."""
    if sys.platform != "win32" or os.environ.get("PYTHONIOENCODING"):
        return
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure") and not stream.isatty():
            stream.reconfigure(encoding="utf-8", errors=stream.errors)


def main(argv=None):
    if argv is None:
        _windows_pipe_encoding()
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if _is_line_argv(raw_argv):
        from . import line as line_module
        return line_module.run_cli(raw_argv)
    if _is_service_argv(raw_argv):
        service_module = globals().get("service") or __getattr__("service")
        return service_module.run_cli(raw_argv)
    if _is_setup_argv(raw_argv):
        setup_module = globals().get("setup_cli") or __getattr__("setup_cli")
        return setup_module.run_cli(raw_argv)
    if _is_pricing_argv(raw_argv):
        pricing_module = globals().get("pricing_catalog") or __getattr__("pricing_catalog")
        return pricing_module.run_cli(raw_argv)
    if _is_budget_argv(raw_argv):
        budget_module = globals().get("budget_cli") or __getattr__("budget_cli")
        return budget_module.run_cli(raw_argv)
    if _is_mcp_argv(raw_argv):
        mcp_module = globals().get("mcp_server") or __getattr__("mcp_server")
        return mcp_module.run_cli(raw_argv)
    if _is_diff_argv(raw_argv):
        diff_module = globals().get("diff_cli") or __getattr__("diff_cli")
        return diff_module.run_cli(raw_argv)
    if _is_badge_argv(raw_argv):
        badge_module = globals().get("badge_cli") or __getattr__("badge_cli")
        return badge_module.run_cli(raw_argv)
    if _is_wrapped_argv(raw_argv):
        wrapped_module = globals().get("wrapped_cli") or __getattr__("wrapped_cli")
        return wrapped_module.run_cli(raw_argv)
    if _is_completion_argv(raw_argv):
        completion_module = globals().get("completion_cli") or __getattr__("completion_cli")
        return completion_module.run_cli(raw_argv)
    action = _first_positional(raw_argv)
    if action in ("audit", "watch"):
        return importlib.import_module(f".{action}_cli", __package__).run_cli(raw_argv)
    if _is_compare_argv(raw_argv):
        compare_module = globals().get("compare_cli") or __getattr__("compare_cli")
        return compare_module.run_cli(raw_argv)
    if _is_heatmap_argv(raw_argv):
        heatmap_module = globals().get("heatmap_cli") or __getattr__("heatmap_cli")
        return heatmap_module.run_cli(raw_argv)
    if _is_projects_argv(raw_argv):
        projects_module = globals().get("projects_cli") or __getattr__("projects_cli")
        return projects_module.run_cli(raw_argv)
    if _is_alerts_argv(raw_argv):
        return importlib.import_module(".alerts_cli", __package__).run_cli(raw_argv)
    _ensure_cli_imports()
    help_request = _help_request(raw_argv)
    if help_request is not None:
        command, lang_hint = help_request
        if lang_hint in (None, *lang_module.SUPPORTED):  # invalid --lang keeps argparse's error
            lang = cli_error_language(lang_hint)
            if command is None:
                build_parser(lang=lang).print_help()
                return 0
            if command in _COMMAND_OPTIONS:
                build_command_parser(command, lang).print_help()
                return 0
    parser = build_parser(lang=cli_error_language(cli_lang_hint(raw_argv)))
    args = parser.parse_args(raw_argv)
    _configure(args, parser)
    if args.range == "line":
        # Abbreviated flags such as `--po 9000 line` miss the fast path above;
        # `tokens line` must still never fall back to scanning logs.
        from . import line as line_module
        line_argv = ["line", "--port", str(args.port)]
        if args.format is not None:
            line_argv += ["--format", args.format]
        if args.json:
            line_argv.append("--json")
        if args.lang:
            line_argv += ["--lang", args.lang]
        return line_module.run_cli(line_argv)
    if args.range == "service":
        # Abbreviated flags such as `--la zh service` miss the fast path above;
        # `tokens service` must still never fall back to scanning logs.
        return service.run_cli(raw_argv)
    if args.range == "setup":
        # Abbreviated flags such as `--la zh setup` miss the fast path above;
        # `tokens setup` must still never fall back to scanning logs.
        return setup_cli.run_cli(raw_argv)
    if args.range == "pricing":
        return pricing_catalog.run_cli(raw_argv)
    if args.range == "budget":
        return budget_cli.run_cli(raw_argv)
    if args.range == "mcp":
        return mcp_server.run_cli(raw_argv)
    if args.range == "diff":
        return diff_cli.run_cli(raw_argv)
    if args.range == "badge":
        return badge_cli.run_cli(raw_argv)
    if args.range == "wrapped":
        return wrapped_cli.run_cli(raw_argv)
    if args.range == "completion":
        return completion_cli.run_cli(raw_argv)
    if args.range == "compare":
        return compare_cli.run_cli(raw_argv)
    if args.range == "heatmap":
        return heatmap_cli.run_cli(raw_argv)
    if args.range == "projects":
        return projects_cli.run_cli(raw_argv)
    if args.range == "alerts":
        return importlib.import_module(".alerts_cli", __package__).run_cli(raw_argv)
    if args.range == "card" and args.demo:
        return card.run(args, [], args.lang)
    if args.range == "doctor" and args.paths:
        report = doctor.collect_source_paths()
        if args.json:
            print(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False))
        else:
            doctor.print_source_paths(report, lang=args.lang)
        return 0
    if args.range == "doctor" and args.ccr:
        from . import ccr_usage
        summary = ccr_usage.summarize_ccr_usage()
        if args.json:
            _print_json_safe(summary)
        elif args.markdown:
            doctor.print_ccr_status(summary, lang=args.lang, markdown=True)
        else:
            store_info = ccr_usage.inspect_ccr_store()
            skipped = (
                doctor._count_ccr_skipped_anthropic()
                if summary.get("status") in ("ok", "no_data")
                and store_info.get("exists") and store_info.get("readable")
                and not summary.get("include_anthropic")
                else None
            )
            doctor.print_ccr_status(
                summary,
                lang=args.lang,
                markdown=False,
                store_info=store_info,
                skipped_anthropic=skipped,
            )
        return 0
    selected_sources, detected, skipped, auto_used = source_registry.resolve(
        args.source or config.DEFAULT_SOURCES)
    discovery_text = (source_registry.format_detection(detected, skipped, args.lang)
                      if auto_used else None)
    if (discovery_text and not args.json and not args.markdown
            and args.range not in ("demo", "digest", "export", "card")):
        _print_text_safe(discovery_text, flush=True)

    if args.range == "card":
        return card.run(args, selected_sources, args.lang)

    if args.range == "export":
        if selected_sources:
            try:
                with _ColdStartHint(args.lang, enabled=not args.json):
                    records = readers.read_all(sources=selected_sources,
                                               use_cache=not args.no_cache)
            except readers.CollectionIncompleteError:
                print(
                    "Local log collection is incomplete; no export was written. "
                    "Check log readability and collection limits, then retry.",
                    file=sys.stderr,
                )
                return 1
        else:
            records = []
        fmt = args.format if args.format is not None else ("jsonl" if args.jsonl else "csv")
        return export_cli.run_export(
            records,
            kind=args.kind or export_cli.DEFAULT_KIND,
            fmt=fmt,
            since=args.since,
            until=args.until,
            anonymize=args.anonymize,
            bom=not args.no_bom,
            output=args.output,
            lang=args.lang,
        )

    if args.range == "doctor":
        if not args.models:
            env_report = doctor.collect(sources=selected_sources)
            # Print the cheap environment section first: coverage reads every
            # source, which can take seconds on large logs, and an incomplete
            # collection must not hide the diagnostics that were already known.
            if not args.json:
                doctor.print_report(env_report, lang=args.lang)
                print(flush=True)
            try:
                if selected_sources:
                    with _ColdStartHint(args.lang, enabled=not args.json):
                        records = readers.read_all(sources=selected_sources,
                                                   use_cache=not args.no_cache)
                else:
                    records = []
                now = datetime.now(config.TZ)
                coverage = doctor.collect_pricing_coverage(
                    sources=selected_sources,
                    use_cache=not args.no_cache,
                    now=now,
                    records=records,
                )
                attribution = doctor.collect_attribution_coverage(
                    sources=selected_sources,
                    use_cache=not args.no_cache,
                    now=now,
                    records=records,
                )
            except readers.CollectionIncompleteError:
                print(
                    "Local log collection is incomplete; pricing coverage was skipped. "
                    "Check log readability and collection limits, then retry.",
                    file=sys.stderr,
                )
                if args.json:
                    payload = dict(env_report)
                    payload["pricing_coverage"] = None
                    payload["pricing_coverage_error"] = "incomplete_collection"
                    payload["attribution_coverage"] = None
                    payload["attribution_coverage_error"] = "incomplete_collection"
                    if auto_used:
                        payload["sources_detected"] = [source.name for source in detected]
                        payload["sources_skipped"] = skipped
                    print(json.dumps(payload, ensure_ascii=False, indent=2))
                return 1
            if args.json:
                payload = dict(env_report)
                payload["pricing_coverage"] = coverage
                payload["attribution_coverage"] = attribution
                if auto_used:
                    payload["sources_detected"] = [source.name for source in detected]
                    payload["sources_skipped"] = skipped
                print(json.dumps(payload, ensure_ascii=False, indent=2))
            else:
                doctor.print_pricing_coverage(coverage, lang=args.lang)
                doctor.print_attribution_coverage(attribution, lang=args.lang)
            return 0
        try:
            with _ColdStartHint(args.lang, enabled=not args.json):
                report = doctor.collect_models(
                    sources=selected_sources,
                    since=args.since,
                    until=args.until,
                    use_cache=not args.no_cache,
                )
        except readers.CollectionIncompleteError:
            print(
                "Local log collection is incomplete; no model attribution was produced. "
                "Check log readability and collection limits, then retry.",
                file=sys.stderr,
            )
            return 1
        if auto_used:
            report["sources_detected"] = [source.name for source in detected]
            report["sources_skipped"] = skipped
        if args.json:
            print(json.dumps(report, ensure_ascii=False, indent=2))
        else:
            doctor.print_models(report, lang=args.lang)
        return 0

    if args.range == "quota":
        if not selected_sources:
            _no_records_message(selected_sources)
            return 1
        try:
            with _ColdStartHint(args.lang, enabled=not (args.json or args.markdown)):
                report = quota.collect(
                    sources=selected_sources,
                    use_cache=not args.no_cache,
                )
        except readers.CollectionIncompleteError:
            print(
                "Local log collection is incomplete; no quota report was produced. "
                "Check log readability and collection limits, then retry.",
                file=sys.stderr,
            )
            return 1
        if auto_used:
            report["sources_detected"] = [source.name for source in detected]
            report["sources_skipped"] = skipped
        if args.route:
            exclude_list = (
                [item.strip() for item in args.exclude.split(",") if item.strip()]
                if args.exclude is not None
                else None
            )
            advice = quota.recommend_next_tool(report, exclude=exclude_list)
            if args.json:
                _print_json_safe(advice)
            elif args.markdown:
                quota._safe_print_text(
                    quota.render_routing_advice_markdown(advice, lang=args.lang)
                )
            else:
                quota.print_routing_advice(advice, lang=args.lang)
            return 0
        if args.batch_budget:
            from . import quota_official
            margin = 15.0 if args.safety_margin is None else args.safety_margin
            official_windows = quota.extract_official_windows_for_budget(report)
            try:
                budget = quota_official.estimate_safe_batch_budget(
                    {"windows": official_windows},
                    safety_margin_pct=margin,
                    now=report.get("generated_at"),
                )
            except ValueError as exc:
                print(f"error: {exc}", file=sys.stderr)
                return 2
            if args.json:
                _print_json_safe(budget)
            elif args.markdown:
                quota._safe_print_text(
                    quota_official.render_batch_budget_markdown(budget, lang=args.lang)
                )
            else:
                quota.print_batch_budget(budget, lang=args.lang)
            return 0
        if args.json:
            print(json.dumps(report, ensure_ascii=False, indent=2))
        elif args.markdown:
            fleet = report.get("fleet_summary")
            if not isinstance(fleet, dict):
                fleet = quota.summarize_quota_fleet(report.get("entries", []))
            quota._safe_print_text(
                quota.render_quota_fleet_markdown(fleet, lang=args.lang)
            )
        else:
            quota.print_report(report, lang=args.lang)
        return 0

    if args.range == "serve":
        if not selected_sources:
            _no_records_message(selected_sources)
            return 1
        try:
            server = live_dashboard.create_server(
                args.port,
                selected_sources,
                since=args.since,
                until=args.until,
                anonymize=args.anonymize,
                use_cache=not args.no_cache,
                interval=args.interval,
                on_demand=args.on_demand,
            )
        except OSError as exc:
            print(f"Could not start the live Dashboard: {exc}", file=sys.stderr)
            return 1
        host, port = server.server_address
        url = f"http://{host}:{port}/"
        print(f"Live Dashboard: {url}", flush=True)
        if args.on_demand:
            hint = (f"按需扫描已开启。访问时检查用量，常规间隔 {args.interval:g} 秒。按 Ctrl+C 停止。"
                    if args.lang == "zh" else
                    f"Checking on read when due (interval {args.interval:g}s). Press Ctrl+C to stop.")
            print(hint, flush=True)
        else:
            print(f"Checking local logs every {args.interval:g} seconds. Press Ctrl+C to stop.",
                  flush=True)
        if args.open:
            try:
                opened = open_url(url)
            except OSError as exc:
                print(f"Could not open the browser: {exc}", file=sys.stderr)
            else:
                if opened is False:
                    print(f"Could not open the browser automatically. Open this URL: {url}", file=sys.stderr)
        try:
            server.serve_forever(poll_interval=0.25)
        except KeyboardInterrupt:
            print("\nLive Dashboard stopped.")
        finally:
            server.server_close()
        return 0

    if args.range == "digest":
        return digest.run(args, selected_sources, args.lang)

    if args.range == "outcomes":
        if not selected_sources:
            _no_records_message(selected_sources)
            return 1
        try:
            with _ColdStartHint(args.lang, enabled=not args.json):
                records = readers.read_all(sources=selected_sources,
                                           use_cache=not args.no_cache)
        except readers.CollectionIncompleteError:
            print(
                "Local log collection is incomplete; no outcomes report was produced. "
                "Check log readability and collection limits, then retry.",
                file=sys.stderr,
            )
            return 1
        if not records:
            _no_records_message(selected_sources)
            return 1
        records_key = (outcomes.records_fingerprint(args.since, args.until)
                       if not args.no_cache else None)
        report = outcomes.build_outcomes(records, since=args.since,
                                         until=args.until,
                                         records_key=records_key)
        if args.json:
            print(json.dumps(report, ensure_ascii=False, indent=2))
        else:
            outcomes.print_report(report, lang=args.lang)
        return 0

    if args.range == "top":
        if not selected_sources:
            _no_records_message(selected_sources, lang=args.lang)
            return 1
        try:
            with _ColdStartHint(args.lang, enabled=not args.json):
                records = readers.read_all(sources=selected_sources,
                                           use_cache=not args.no_cache)
        except readers.CollectionIncompleteError:
            print(
                "Local log collection is incomplete; no top-sessions report was produced. "
                "Check log readability and collection limits, then retry.",
                file=sys.stderr,
            )
            return 1
        if not records:
            _no_records_message(selected_sources, lang=args.lang)
            return 1
        report = top.build_top(
            records,
            since=args.since,
            until=args.until,
            limit=args.limit or top.DEFAULT_LIMIT,
            anonymize=args.anonymize,
        )
        if args.json:
            print(json.dumps(report, ensure_ascii=False, indent=2))
        else:
            top.print_report(report, lang=args.lang)
        return 0

    if args.range == "demo":
        today = datetime.now(config.TZ).date()
        demo_sources = ([name for name in (args.source or []) if name != "auto"]
                        or list(demo.DEMO_SOURCES))
        include_extended = any(name in demo.EXTENDED_DEMO_SOURCES for name in demo_sources)
        bundle = demo.build_demo(
            today=today,
            sources=demo_sources,
            include_extended_sources=include_extended,
        )
        path = report_dashboard.write_dashboard(
            bundle["records"],
            since=args.since or bundle["since"],
            until=args.until or bundle["until"],
            sources=bundle["sources"],
            anonymize=args.anonymize,
            filename="dashboard-demo.html",
            generated_at=bundle["generated_at"],
            session_titles=bundle["session_titles"],
            demo=True,
            language=args.lang,
        )
        if args.lang == "zh":
            print(f"合成演示 Dashboard：{path}")
            print("仅使用生成的示例数据，未读取任何本机 AI CLI 日志。")
        else:
            print(f"Synthetic demo Dashboard: {path}")
            print("Uses generated sample data only; no local AI CLI logs were read.")
        if args.open:
            _open_generated(path)
        return 0

    now = datetime.now(config.TZ).date()
    mode = args.range
    if not selected_sources:
        _no_records_message(selected_sources)
        return 1
    collection_report = {}
    try:
        with _ColdStartHint(args.lang, enabled=not args.json):
            records = readers.read_all(sources=selected_sources,
                                       use_cache=not args.no_cache,
                                       collection_report=collection_report)
    except readers.CollectionIncompleteError:
        print(
            "Local log collection is incomplete; no report was written. "
            "Check log readability and collection limits, then retry.",
            file=sys.stderr,
        )
        return 1
    if not records:
        # A skipped file is not "no logs": keep the dashboard so data health
        # can explain what was omitted. Other modes still point to doctor.
        if not ((args.dashboard or mode == "dashboard")
                and collection_report.get("skipped")):
            _no_records_message(selected_sources)
            return 1

    if args.dashboard or mode == "dashboard":
        path = report_dashboard.write_dashboard(
            records,
            since=args.since,
            until=args.until,
            sources=selected_sources,
            anonymize=args.anonymize,
            language=args.lang,
            collection_report=collection_report,
        )
        print(f"Dashboard: {path}")
        if args.open:
            _open_generated(path)
        return 0

    since = args.since or compute_window(mode, now, args.days, args.weeks, args.months)[0]
    until = args.until or now.isoformat()
    recs = aggregate.filter_range(records, since=since, until=until)

    if mode == "day":
        rows = aggregate.by_day(recs)
    elif mode == "week":
        rows = aggregate.by_week(recs)
    elif mode == "month":
        rows = aggregate.by_month(recs)
    else:
        rows = aggregate.by_day(recs)

    _, focus, label = compute_window(mode, now, args.days, args.weeks, args.months)
    if args.lang == "zh":
        label = {"Today": "今天", "This week": "本周", "This month": "本月"}.get(label, label)
    all_sources = sorted({record["source"] for record in recs}) or sorted({record["source"] for record in records})
    report_term.print_report(mode, rows, focus, label, lang=args.lang)

    if args.html:
        path = report_html.write_report(mode, rows, focus, label, all_sources,
                                        lang=args.lang, discovery=discovery_text)
        print(f"HTML report: {path}")
        if args.open:
            _open_generated(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
