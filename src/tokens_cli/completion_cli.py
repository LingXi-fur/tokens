"""Zero-dependency shell tab completion generator (`tokens completion`).

Outputs clean, idiomatic completion scripts for bash, zsh, and fish directly
to stdout without scanning logs, importing heavy modules, or touching the
network.
"""
from __future__ import annotations

import sys

from . import lang as lang_module

SHELLS: tuple[str, ...] = ("bash", "zsh", "fish")

# Single source of truth for top-level commands and concise descriptions.
# Keep descriptions plain ASCII without quotes or shell metacharacters so they
# embed safely across bash, zsh, and fish.
COMMANDS: tuple[tuple[str, str], ...] = (
    ("day", "Daily terminal report for the last N days"),
    ("week", "Weekly terminal report for the last N weeks"),
    ("month", "Monthly terminal report for the last N months"),
    ("all", "Daily terminal report over all available history"),
    ("dashboard", "Write the interactive offline HTML dashboard"),
    ("demo", "Write a synthetic demo dashboard without reading local logs"),
    ("serve", "Start the loopback-only live dashboard"),
    ("doctor", "Diagnose timezone, sources, pricing, and attribution coverage"),
    ("quota", "Report subscription rate-limit windows"),
    ("outcomes", "Read-only git outcomes and cost per commit"),
    ("line", "Fast one-line spend summary for prompts and status bars"),
    ("service", "Manage the background service for tokens serve"),
    ("setup", "Safely configure local prompt, tmux, and MCP integrations"),
    ("pricing", "Manage the optional local public pricing catalog cache"),
    ("budget", "Track local monthly and daily USD spend budgets"),
    ("mcp", "Run the read-only stdio MCP server"),
    ("digest", "Print a short pasteable Markdown usage digest"),
    ("top", "Rank sessions by token usage and estimated cost"),
    ("export", "Export aggregated records as CSV, JSON, JSONL, or Markdown"),
    ("card", "Generate a shareable anonymized 1200x630 SVG card"),
    ("diff", "Compare current period usage against the prior period"),
    ("badge", "Generate a Shields.io-style local SVG badge"),
    ("wrapped", "Build a privacy-safe recap in term, md, svg, or json"),
    ("completion", "Generate bash, zsh, or fish shell tab completions"),
    ("audit", "Identify changes in estimated costs and cache use"),
    ("watch", "Watch usage snapshots from the local server"),
    ("compare", "Simulate exact workload cost across candidate models"),
    ("heatmap", "Generate an adaptive privacy-safe SVG contribution heatmap"),
    ("projects", "Show a fast local project spend and token leaderboard"),
    ("alerts", "Inspect spend alert status, simulate rules, and preview webhooks"),
)

# Nested sub-actions for commands with a second positional verb.
SUBCOMMANDS: dict[str, tuple[tuple[str, str], ...]] = {
    "setup": (
        ("status", "Show read-only status of all 17 setup integrations"),
        ("list", "Alias for status"),
        ("claude-statusline", "Wire Claude Code statusLine to tokens line"),
        ("starship", "Configure managed tokens block in starship.toml"),
        ("tmux", "Configure managed tokens block in tmux.conf"),
        ("mcp-claude", "Register tokens MCP server in Claude Code"),
        ("mcp-cursor", "Register tokens MCP server in Cursor"),
        ("mcp-codex", "Register tokens MCP server in Codex CLI"),
        ("mcp-gemini", "Register tokens MCP server in Gemini CLI"),
        ("mcp-windsurf", "Register tokens MCP server in Windsurf"),
        ("mcp-claude-desktop", "Register tokens MCP server in Claude Desktop"),
        ("mcp-opencode", "Register tokens MCP server in OpenCode"),
        ("mcp-cline", "Register tokens MCP server in Cline (VS Code)"),
        ("mcp-roo", "Register tokens MCP server in Roo Code (VS Code)"),
        ("mcp-antigravity", "Register tokens MCP server in Google Antigravity"),
        ("swiftbar", "Install managed SwiftBar or xbar menu bar plugin"),
        ("raycast", "Install managed Raycast inline Script Command"),
        ("sketchybar", "Install managed SketchyBar plugin script"),
        ("waybar", "Install managed Waybar JSON module script"),
    ),
    "pricing": (
        ("update", "Download public static pricing catalog JSON"),
        ("status", "Show local pricing catalog cache status"),
        ("search", "Search built-in and cached model prices offline"),
        ("clear", "Delete the local pricing catalog cache"),
        ("override", "Manage local custom model pricing overrides"),
        ("coverage", "Audit offline model pricing coverage by tier"),
    ),
    "budget": (
        ("status", "Show current monthly and daily budget progress"),
        ("set", "Set monthly, daily, or warning threshold limits"),
        ("clear", "Remove the local budget configuration"),
        ("check", "Evaluate spend budget as a read-only CI gate"),
    ),
    "service": (
        ("install", "Install and enable the user background service"),
        ("uninstall", "Stop, disable, and remove the user background service"),
        ("status", "Show background service installation and health status"),
        ("print", "Preview generated service file and install commands"),
    ),
    "completion": (
        ("bash", "Generate Bash completion script"),
        ("zsh", "Generate Zsh completion script"),
        ("fish", "Generate Fish completion script"),
    ),
    "alerts": (
        ("status", "Show read-only spend alert config and recent history"),
        ("simulate", "Backtest spend alert rules offline without side effects"),
        ("preview", "Preview webhook validation and payload offline"),
    ),
}

SOURCES: tuple[str, ...] = (
    "antigravity",
    "auto",
    "ccr",
    "claude",
    "cline",
    "codex",
    "gemini",
    "opencode",
    "pi",
    "qwen",
)
PRICING_SOURCES: tuple[str, ...] = ("official", "litellm", "openrouter", "all")
PRICING_COVERAGE_SOURCES: tuple[str, ...] = tuple(
    name for name in SOURCES if name != "auto"
)
PRICING_COVERAGE_FLAGS: tuple[str, ...] = (
    "--days", "--demo", "--unpriced", "--strict", "--no-cache",
    "--source", "--markdown", "--json", "--lang", "--help",
)
PRICING_OVERRIDE_ACTIONS: tuple[tuple[str, str], ...] = (
    ("set", "Set custom USD/1M rates or mark a model as free"),
    ("list", "List saved custom model pricing overrides"),
    ("remove", "Remove one custom model pricing override"),
    ("clear", "Remove all custom model pricing overrides"),
    ("diff", "Preview diff/merge of an overrides JSON file (read-only)"),
)
PRICING_DIFF_STRATEGIES: tuple[str, ...] = ("keep-existing", "prefer-incoming")

# Flag catalog: flag -> (description, takes_value, choices_key_or_none)
FLAG_DEFS: dict[str, tuple[str, bool, str | None]] = {
    "--lang": ("Output language (en or zh)", True, "lang"),
    "--timezone": ("IANA timezone override", True, None),
    "--no-cache": ("Ignore cache and re-read logs", False, None),
    "--source": ("Log source or pricing source", True, "source"),
    "--since": ("Inclusive start date", True, None),
    "--until": ("Inclusive end date", True, None),
    "--days": ("Number of days in day mode", True, None),
    "--weeks": ("Number of weeks in week mode", True, None),
    "--months": ("Number of months in month mode", True, None),
    "--html": ("Write a static HTML report", False, None),
    "--dashboard": ("Write the interactive offline dashboard", False, None),
    "--anonymize": ("Pseudonymize identifiers", False, None),
    "--open": ("Open generated HTML in the default browser", False, None),
    "--output": ("Output directory or file path", True, "file"),
    "--models": ("Show Claude model attribution in doctor", False, None),
    "--mix": ("Simulate weighted model mix (MODEL=WEIGHT,...)", True, None),
    "--paths": ("Show privacy-safe source path diagnostics in doctor", False, None),
    "--ccr": ("Show Claude Code Router SQLite diagnostics in doctor", False, None),
    "--compare": ("Compare selected window against previous equal-length period", False, None),
    "--cache-roi": ("Show prompt-cache ROI scorecard in audit", False, None),
    "--route": ("Recommend next AI tool from quota headroom", False, None),
    "--exclude": ("Comma-separated tools to exclude from quota routing", True, None),
    "--batch-budget": ("Evaluate safe parallel batch budget from official quota", False, None),
    "--safety-margin": ("Reserved safety margin percentage for batch budget", True, None),
    "--strategy": ("Conflict strategy for pricing override diff", True, "strategy"),
    "--json": ("Print machine-readable JSON", False, None),
    "--limit": ("Maximum number of items to show", True, None),
    "--kind": ("Export dataset kind", True, "kind"),
    "--csv": ("Write RFC 4180 CSV", False, None),
    "--jsonl": ("Write JSON Lines", False, None),
    "--no-bom": ("Omit UTF-8 BOM in CSV output", False, None),
    "--theme": ("Visual theme (dark or light)", True, "theme"),
    "--skin": ("SVG surface skin (classic, glass, titanium, or ink)", True, "skin"),
    "--demo": ("Use synthetic demo data without reading logs", False, None),
    "--format": ("Output format or line template", True, "format"),
    "--stdin-session": ("Read Claude Code statusLine JSON from stdin", False, None),
    "--day": ("Report only today in digest mode", False, None),
    "--copy": ("Copy Markdown digest to clipboard", False, None),
    "--once": ("Print a single snapshot", False, None),
    "--on-demand": ("Check logs only on dashboard or API reads when due", False, None),
    "--interval": ("Live dashboard scan interval in seconds", True, None),
    "--port": ("Live dashboard loopback port", True, None),
    "--period": ("Time period window", True, "period"),
    "--metric": ("Badge metric to display", True, "metric"),
    "--style": ("Badge visual style", True, "style"),
    "--label": ("Badge left-side label or service label", True, None),
    "--markdown": ("Print GitHub-flavored Markdown tables", False, None),
    "--summary": ("Print watch session summary on exit", False, None),
    "--client": ("MCP client config format", True, "client"),
    "--print-config": ("Print MCP client config snippet", False, None),
    "--dry-run": ("Preview changes without writing files", False, None),
    "--uninstall": ("Remove managed integration entry", False, None),
    "--force": ("Override conflicting config or existing service", False, None),
    "--print": ("Print integration snippet without modifying files", False, None),
    "--command": ("Custom command executable or string", True, None),
    "--monthly": ("Monthly budget limit in USD", True, None),
    "--daily": ("Daily budget limit in USD", True, None),
    "--warn-pct": ("Budget warning threshold percentage (1-100)", True, None),
    "--warn": ("Ephemeral budget warning threshold percentage (1-100)", True, None),
    "--fail-on": ("Budget check failure policy (over or warn)", True, "fail_on"),
    "--sort": ("Ranking metric (cost, tokens, calls, delta, or name)", True, "sort"),
    "--top": ("Maximum number of top candidate rows (1-50)", True, None),
    "--allow-unconfigured": ("Exit 0 when no budget limits are configured", False, None),
    "--env": ("Environment variable KEY=VALUE for service", True, None),
    "--hours": ("History window in hours for alerts status (1-8760)", True, None),
    "--threshold": ("Absolute hourly USD alert threshold for simulation", True, None),
    "--webhook": ("HTTPS webhook URL for offline preview", True, None),
    "--target": ("Webhook payload format (generic, slack, discord, feishu, wecom, or dingtalk)", True, "target"),
    "--severity": ("Sample alert severity (warning or critical)", True, "severity"),
    "--unpriced": ("Show only unpriced models in pricing coverage", False, None),
    "--strict": ("Exit 1 when any unpriced usage is found", False, None),
    "--version": ("Show program version and exit", False, None),
    "--help": ("Show help message and exit", False, None),
}

VALUE_FLAGS: frozenset[str] = frozenset(
    flag for flag, (_, takes_value, _) in FLAG_DEFS.items() if takes_value
)

DEFAULT_CHOICES: dict[str, tuple[str, ...]] = {
    "lang": lang_module.SUPPORTED,
    "source": SOURCES,
    "kind": ("daily", "cost", "sessions"),
    "theme": ("dark", "light"),
    "skin": ("classic", "glass", "titanium", "ink"),
    "format": ("term", "md", "svg", "json"),
    "period": ("day", "week", "month", "year", "all"),
    "metric": ("tokens", "cost", "cache", "streak"),
    "style": ("flat", "pill"),
    "client": ("claude", "cursor", "generic"),
    "fail_on": ("over", "warn"),
    "sort": ("cost", "tokens", "calls"),
    "strategy": PRICING_DIFF_STRATEGIES,
    "target": ("generic", "slack", "discord", "feishu", "wecom", "dingtalk"),
    "severity": ("warning", "critical"),
}

# Per-command choice overrides where a flag has narrower choices.
COMMAND_FLAG_CHOICES: dict[str, dict[str, tuple[str, ...]]] = {
    "pricing": {"source": PRICING_SOURCES},
    "budget": {"format": ("term", "json", "github-summary")},
    "export": {"format": ("csv", "json", "jsonl", "md")},
    "diff": {"period": ("day", "week", "month")},
    "badge": {"period": ("day", "week", "month", "all")},
    "wrapped": {"period": ("week", "month", "year", "all"), "format": ("term", "md", "svg", "json")},
    "audit": {"period": ("day", "week", "month")},
    "compare": {
        "period": ("day", "week", "month", "all"),
        "format": ("term", "md", "json"),
        "sort": ("cost", "delta", "name"),
    },
    "heatmap": {"theme": ("auto", "light", "dark", "glass")},
    "projects": {"period": ("day", "week", "month", "all"), "format": ("term", "md", "json")},
    "line": {"format": ()},
}

# Flags supported by each top-level command.
COMMAND_FLAGS: dict[str, tuple[str, ...]] = {
    "day": (
        "--since", "--until", "--days", "--source", "--html", "--dashboard",
        "--anonymize", "--open", "--output", "--timezone", "--lang", "--no-cache", "--help",
    ),
    "week": (
        "--since", "--until", "--weeks", "--source", "--html", "--dashboard",
        "--anonymize", "--open", "--output", "--timezone", "--lang", "--no-cache", "--help",
    ),
    "month": (
        "--since", "--until", "--months", "--source", "--html", "--dashboard",
        "--anonymize", "--open", "--output", "--timezone", "--lang", "--no-cache", "--help",
    ),
    "all": (
        "--since", "--until", "--source", "--html", "--dashboard", "--anonymize",
        "--open", "--output", "--timezone", "--lang", "--no-cache", "--help",
    ),
    "dashboard": (
        "--since", "--until", "--source", "--anonymize", "--open",
        "--output", "--timezone", "--lang", "--no-cache", "--help",
    ),
    "demo": (
        "--since", "--until", "--source", "--anonymize", "--open",
        "--output", "--timezone", "--lang", "--no-cache", "--help",
    ),
    "serve": (
        "--since", "--until", "--source", "--anonymize", "--open",
        "--on-demand", "--interval", "--port", "--timezone", "--lang", "--no-cache", "--help",
    ),
    "doctor": (
        "--since", "--until", "--source", "--models", "--paths", "--ccr", "--markdown",
        "--json", "--output", "--timezone", "--lang", "--no-cache", "--help",
    ),
    "quota": (
        "--source", "--route", "--exclude", "--batch-budget", "--safety-margin",
        "--markdown", "--json", "--timezone", "--lang", "--no-cache", "--help",
    ),
    "outcomes": ("--since", "--until", "--source", "--json", "--timezone", "--lang", "--no-cache", "--help"),
    "line": ("--port", "--format", "--json", "--stdin-session", "--lang", "--help"),
    "service": (
        "--label", "--env", "--port", "--interval", "--on-demand", "--source", "--since", "--until",
        "--timezone", "--anonymize", "--no-cache", "--force", "--json", "--lang", "--help",
    ),
    "setup": (
        "--dry-run", "--uninstall", "--force", "--print", "--command", "--json", "--lang", "--help",
    ),
    "pricing": ("--source", "--limit", "--strategy", "--markdown", "--json", "--lang", "--help"),
    "budget": (
        "--monthly", "--daily", "--warn-pct", "--warn", "--fail-on", "--format",
        "--allow-unconfigured", "--demo", "--source", "--timezone", "--json", "--lang", "--help",
    ),
    "mcp": ("--print-config", "--client", "--lang", "--help"),
    "digest": (
        "--since", "--until", "--source", "--anonymize", "--output",
        "--day", "--compare", "--markdown", "--json", "--copy", "--timezone", "--lang", "--no-cache", "--help",
    ),
    "top": ("--since", "--until", "--source", "--anonymize", "--json", "--limit", "--timezone", "--lang", "--no-cache", "--help"),
    "export": (
        "--since", "--until", "--source", "--anonymize", "--output",
        "--kind", "--format", "--csv", "--jsonl", "--no-bom", "--timezone", "--lang", "--no-cache", "--help",
    ),
    "card": ("--since", "--until", "--source", "--output", "--theme", "--skin", "--lang", "--demo", "--timezone", "--no-cache", "--help"),
    "diff": ("--period", "--source", "--markdown", "--json", "--anonymize", "--lang", "--timezone", "--no-cache", "--help"),
    "badge": (
        "--metric", "--period", "--style", "--theme", "--label", "--source",
        "--demo", "--output", "--json", "--lang", "--timezone", "--no-cache", "--help",
    ),
    "wrapped": (
        "--period", "--format", "--theme", "--skin", "--source", "--demo",
        "--anonymize", "--output", "--lang", "--timezone", "--no-cache", "--help",
    ),
    "completion": ("--lang", "--help"),
    "audit": (
        "--period", "--lang", "--cache-roi", "--markdown", "--json",
        "--source", "--timezone", "--anonymize", "--demo", "--no-cache", "--help",
    ),
    "watch": (
        "--port", "--interval", "--source", "--lang", "--once", "--demo",
        "--summary", "--markdown", "--help",
    ),
    "compare": (
        "--period", "--models", "--mix", "--source", "--format", "--sort", "--top", "--demo",
        "--lang", "--timezone", "--no-cache", "--help",
    ),
    "heatmap": (
        "--weeks", "--theme", "--source", "--timezone", "--lang",
        "--output", "--json", "--demo", "--no-cache", "--help",
    ),
    "projects": (
        "--period", "--since", "--until", "--sort", "--limit", "--source",
        "--format", "--json", "--anonymize", "--demo", "--timezone",
        "--lang", "--no-cache", "--help",
    ),
    "alerts": (
        "--hours", "--threshold", "--webhook", "--target", "--severity",
        "--source", "--demo", "--markdown", "--json", "--timezone",
        "--lang", "--no-cache", "--help",
    ),
}

_TOP_LEVEL_FLAGS: tuple[str, ...] = tuple(FLAG_DEFS.keys())

_TEXT = {
    "en": {
        "prefix": "error: ",
        "help": (
            "usage: tokens completion {bash,zsh,fish} [--lang {en,zh}] [--help]\n"
            "\n"
            "Generate zero-dependency shell tab completion scripts for tokens.\n"
            "\n"
            "positional arguments:\n"
            "  {bash,zsh,fish}  target shell\n"
            "\n"
            "options:\n"
            "  --lang {en,zh}   help and error message language\n"
            "  -h, --help       show this help message and exit\n"
            "\n"
            "Examples:\n"
            "  eval \"$(tokens completion bash)\"\n"
            "  source <(tokens completion zsh)\n"
            "  tokens completion fish | source\n"
        ),
        "missing_shell": "missing required shell argument; choose from bash, zsh, fish",
        "invalid_shell": "invalid shell {value!r}; choose from bash, zsh, fish",
        "unexpected_args": "unrecognized argument: {args}",
        "missing_lang": "missing value for --lang",
        "invalid_lang": "invalid value for --lang: {value!r}; choose from en, zh",
    },
    "zh": {
        "prefix": "参数错误：",
        "help": (
            "用法：tokens completion {bash,zsh,fish} [--lang {en,zh}] [--help]\n"
            "\n"
            "生成零依赖的 tokens Shell Tab 补全脚本。\n"
            "\n"
            "位置参数：\n"
            "  {bash,zsh,fish}  目标 Shell\n"
            "\n"
            "选项：\n"
            "  --lang {en,zh}   帮助与错误信息语言\n"
            "  -h, --help       显示此帮助信息并退出\n"
            "\n"
            "示例：\n"
            "  eval \"$(tokens completion bash)\"\n"
            "  source <(tokens completion zsh)\n"
            "  tokens completion fish | source\n"
        ),
        "missing_shell": "缺少必需的 Shell 参数；可选：bash、zsh、fish",
        "invalid_shell": "不支持的 Shell {value!r}；可选：bash、zsh、fish",
        "unexpected_args": "无法识别的参数：{args}",
        "missing_lang": "--lang 缺少参数值",
        "invalid_lang": "--lang 的值 {value!r} 无效；可选值：en、zh",
    },
}


def _choices_for(command: str | None, flag: str) -> tuple[str, ...]:
    _, _, key = FLAG_DEFS[flag]
    if key is None or key == "file":
        return ()
    if command and command in COMMAND_FLAG_CHOICES:
        override = COMMAND_FLAG_CHOICES[command].get(key)
        if override is not None:
            return override
    return DEFAULT_CHOICES.get(key, ())


def _zsh_escape_desc(text: str) -> str:
    return text.replace("\\", "\\\\").replace(":", "\\:").replace("'", "'\"'\"'")


def _fish_escape_desc(text: str) -> str:
    return text.replace("\\", "\\\\").replace("'", "\\'")


def generate_bash() -> str:
    """Return a Bash 3.2+-compatible completion script for ``tokens``."""
    command_words = " ".join(name for name, _ in COMMANDS)
    top_flags = " ".join(_TOP_LEVEL_FLAGS)
    value_flag_pattern = "|".join(sorted(VALUE_FLAGS))

    sub_cases = []
    for cmd, items in SUBCOMMANDS.items():
        sub_words = " ".join(name for name, _ in items)
        sub_cases.append(
            f"                {cmd}) COMPREPLY=( $(compgen -W \"{sub_words}\" -- \"$cur\") ); return ;;"
        )

    flag_cases = []
    pricing_coverage_flag_str = " ".join(PRICING_COVERAGE_FLAGS)
    for cmd in sorted(COMMAND_FLAGS):
        flags = " ".join(COMMAND_FLAGS[cmd])
        if cmd == "pricing":
            flag_cases.append(
                f"            pricing) if [ \"$sub\" = \"coverage\" ]; then "
                f"COMPREPLY=( $(compgen -W \"{pricing_coverage_flag_str}\" -- \"$cur\") ); "
                f"else COMPREPLY=( $(compgen -W \"{flags}\" -- \"$cur\") ); fi; return ;;"
            )
        else:
            flag_cases.append(
                f"            {cmd}) COMPREPLY=( $(compgen -W \"{flags}\" -- \"$cur\") ); return ;;"
            )

    source_list = " ".join(SOURCES)
    pricing_source_list = " ".join(PRICING_SOURCES)
    pricing_coverage_source_list = " ".join(PRICING_COVERAGE_SOURCES)
    pricing_override_list = " ".join(name for name, _ in PRICING_OVERRIDE_ACTIONS)
    strategy_list = " ".join(PRICING_DIFF_STRATEGIES)
    lang_list = " ".join(DEFAULT_CHOICES["lang"])
    kind_list = " ".join(DEFAULT_CHOICES["kind"])
    theme_list = " ".join(DEFAULT_CHOICES["theme"])
    skin_list = " ".join(DEFAULT_CHOICES["skin"])
    format_list = " ".join(DEFAULT_CHOICES["format"])
    budget_format_list = " ".join(COMMAND_FLAG_CHOICES["budget"]["format"])
    fail_on_list = " ".join(DEFAULT_CHOICES["fail_on"])
    sort_list = " ".join(DEFAULT_CHOICES["sort"])
    compare_sort_list = " ".join(COMMAND_FLAG_CHOICES["compare"]["sort"])
    projects_format_list = " ".join(COMMAND_FLAG_CHOICES["projects"]["format"])
    metric_list = " ".join(DEFAULT_CHOICES["metric"])
    style_list = " ".join(DEFAULT_CHOICES["style"])
    client_list = " ".join(DEFAULT_CHOICES["client"])
    target_list = " ".join(DEFAULT_CHOICES["target"])
    severity_list = " ".join(DEFAULT_CHOICES["severity"])
    period_default = " ".join(DEFAULT_CHOICES["period"])
    period_diff = " ".join(COMMAND_FLAG_CHOICES["diff"]["period"])
    period_badge = " ".join(COMMAND_FLAG_CHOICES["badge"]["period"])
    period_wrapped = " ".join(COMMAND_FLAG_CHOICES["wrapped"]["period"])
    theme_heatmap = " ".join(COMMAND_FLAG_CHOICES["heatmap"]["theme"])

    sub_case_block = "\n".join(sub_cases)
    flag_case_block = "\n".join(flag_cases)
    sub_cmd_names = "|".join(SUBCOMMANDS.keys())

    return f"""# Bash completion for tokens (generated by `tokens completion bash`)
# Usage: eval "$(tokens completion bash)"

_tokens_completions() {{
    local cur prev i tok cmd sub
    COMPREPLY=()
    cur="${{COMP_WORDS[COMP_CWORD]}}"
    prev=""
    if [ "$COMP_CWORD" -gt 0 ]; then
        prev="${{COMP_WORDS[COMP_CWORD-1]}}"
    fi

    # Find the first positional command and optional nested sub-actions.
    cmd=""
    sub=""
    sub2=""
    i=1
    while [ "$i" -lt "$COMP_CWORD" ]; do
        tok="${{COMP_WORDS[i]}}"
        case "$tok" in
            {value_flag_pattern})
                i=$((i + 2))
                continue
                ;;
            --)
                break
                ;;
            -*)
                i=$((i + 1))
                continue
                ;;
            *)
                if [ -z "$cmd" ]; then
                    cmd="$tok"
                elif [ -z "$sub" ]; then
                    sub="$tok"
                elif [ -z "$sub2" ]; then
                    sub2="$tok"
                fi
                i=$((i + 1))
                ;;
        esac
    done

    # Context-aware value completion for option flags.
    case "$prev" in
        --lang)
            COMPREPLY=( $(compgen -W "{lang_list}" -- "$cur") )
            return
            ;;
        --source)
            if [ "$cmd" = "pricing" ]; then
                if [ "$sub" = "coverage" ]; then
                    COMPREPLY=( $(compgen -W "{pricing_coverage_source_list}" -- "$cur") )
                else
                    COMPREPLY=( $(compgen -W "{pricing_source_list}" -- "$cur") )
                fi
            else
                COMPREPLY=( $(compgen -W "{source_list}" -- "$cur") )
            fi
            return
            ;;
        --period)
            case "$cmd" in
                diff) COMPREPLY=( $(compgen -W "{period_diff}" -- "$cur") ) ;;
                badge) COMPREPLY=( $(compgen -W "{period_badge}" -- "$cur") ) ;;
                wrapped) COMPREPLY=( $(compgen -W "{period_wrapped}" -- "$cur") ) ;;
                *) COMPREPLY=( $(compgen -W "{period_default}" -- "$cur") ) ;;
            esac
            return
            ;;
        --format)
            case "$cmd" in
                wrapped) COMPREPLY=( $(compgen -W "{format_list}" -- "$cur") ) ;;
                budget) COMPREPLY=( $(compgen -W "{budget_format_list}" -- "$cur") ) ;;
                projects|compare) COMPREPLY=( $(compgen -W "{projects_format_list}" -- "$cur") ) ;;
            esac
            return
            ;;
        --fail-on)
            COMPREPLY=( $(compgen -W "{fail_on_list}" -- "$cur") )
            return
            ;;
        --sort)
            if [ "$cmd" = "compare" ]; then
                COMPREPLY=( $(compgen -W "{compare_sort_list}" -- "$cur") )
            else
                COMPREPLY=( $(compgen -W "{sort_list}" -- "$cur") )
            fi
            return
            ;;
        --theme)
            if [ "$cmd" = "heatmap" ]; then
                COMPREPLY=( $(compgen -W "{theme_heatmap}" -- "$cur") )
            else
                COMPREPLY=( $(compgen -W "{theme_list}" -- "$cur") )
            fi
            return
            ;;
        --skin)
            COMPREPLY=( $(compgen -W "{skin_list}" -- "$cur") )
            return
            ;;
        --kind)
            COMPREPLY=( $(compgen -W "{kind_list}" -- "$cur") )
            return
            ;;
        --metric)
            COMPREPLY=( $(compgen -W "{metric_list}" -- "$cur") )
            return
            ;;
        --style)
            COMPREPLY=( $(compgen -W "{style_list}" -- "$cur") )
            return
            ;;
        --client)
            COMPREPLY=( $(compgen -W "{client_list}" -- "$cur") )
            return
            ;;
        --target)
            COMPREPLY=( $(compgen -W "{target_list}" -- "$cur") )
            return
            ;;
        --severity)
            COMPREPLY=( $(compgen -W "{severity_list}" -- "$cur") )
            return
            ;;
        --output)
            COMPREPLY=( $(compgen -f -- "$cur") )
            return
            ;;
        --strategy)
            COMPREPLY=( $(compgen -W "{strategy_list}" -- "$cur") )
            return
            ;;
    esac

    # Option completion.
    if [[ "$cur" == -* ]]; then
        if [ -z "$cmd" ]; then
            COMPREPLY=( $(compgen -W "{top_flags}" -- "$cur") )
            return
        fi
        case "$cmd" in
{flag_case_block}
            *) COMPREPLY=( $(compgen -W "{top_flags}" -- "$cur") ) ;;
        esac
        return
    fi

    # Top-level command completion.
    if [ -z "$cmd" ]; then
        COMPREPLY=( $(compgen -W "{command_words}" -- "$cur") )
        return
    fi

    # Nested sub-action completion.
    if [ -z "$sub" ]; then
        case "$cmd" in
            {sub_cmd_names})
                case "$cmd" in
{sub_case_block}
                esac
                ;;
        esac
    elif [ "$cmd" = "pricing" ] && [ "$sub" = "override" ] && [ -z "$sub2" ]; then
        COMPREPLY=( $(compgen -W "{pricing_override_list}" -- "$cur") )
        return
    fi
}}

complete -F _tokens_completions tokens
"""


def _zsh_flag_spec(
    command: str | None,
    flag: str,
    *,
    choices_override: tuple[str, ...] | None = None,
) -> str:
    desc, takes_value, key = FLAG_DEFS[flag]
    esc_desc = _zsh_escape_desc(desc)
    if not takes_value:
        return f"'{flag}[{esc_desc}]'"
    if key == "file":
        return f"'{flag}[{esc_desc}]:path:_files'"
    choices = choices_override if choices_override is not None else _choices_for(command, flag)
    if choices:
        choice_str = " ".join(choices)
        return f"'{flag}[{esc_desc}]:value:({choice_str})'"
    return f"'{flag}[{esc_desc}]:value:'"


def generate_zsh() -> str:
    """Return a Zsh ``#compdef`` completion script for ``tokens``."""
    cmd_entries = "\n".join(
        f"        '{name}:{_zsh_escape_desc(desc)}'" for name, desc in COMMANDS
    )

    cmd_cases = []
    for cmd, _ in COMMANDS:
        flags = COMMAND_FLAGS.get(cmd, ("--help",))
        flag_lines = "\n".join(f"                    {_zsh_flag_spec(cmd, flag)} \\" for flag in flags)
        if cmd == "pricing":
            sub_entries = "\n".join(
                f"                        '{sname}:{_zsh_escape_desc(sdesc)}'"
                for sname, sdesc in SUBCOMMANDS[cmd]
            )
            ov_entries = "\n".join(
                f"                        '{oname}:{_zsh_escape_desc(odesc)}'"
                for oname, odesc in PRICING_OVERRIDE_ACTIONS
            )
            cov_flag_lines = "\n".join(
                f"                    {_zsh_flag_spec(cmd, flag, choices_override=PRICING_COVERAGE_SOURCES if flag == '--source' else None)} \\"
                for flag in PRICING_COVERAGE_FLAGS
            )
            cmd_cases.append(
                f"""                pricing)
                    local -a subcmds override_actions
                    subcmds=(
{sub_entries}
                    )
                    override_actions=(
{ov_entries}
                    )
                    if (( CURRENT == 2 )); then
                        _describe -t subcommands 'pricing subcommand' subcmds
                    elif [[ "${{words[2]}}" == "override" ]] && (( CURRENT == 3 )); then
                        _describe -t actions 'pricing override action' override_actions
                    elif [[ "${{words[2]}}" == "coverage" ]]; then
                        _arguments -s \\
{cov_flag_lines}
                            '*:argument:'
                    else
                        _arguments -s \\
{flag_lines}
                            '*:argument:'
                    fi
                    ;;"""
            )
        elif cmd in SUBCOMMANDS:
            sub_entries = "\n".join(
                f"                        '{sname}:{_zsh_escape_desc(sdesc)}'"
                for sname, sdesc in SUBCOMMANDS[cmd]
            )
            cmd_cases.append(
                f"""                {cmd})
                    local -a subcmds
                    subcmds=(
{sub_entries}
                    )
                    if (( CURRENT == 2 )); then
                        _describe -t subcommands '{cmd} subcommand' subcmds
                    else
                        _arguments -s \\
{flag_lines}
                            '*:argument:'
                    fi
                    ;;"""
            )
        else:
            cmd_cases.append(
                f"""                {cmd})
                    _arguments -s \\
{flag_lines}
                        '*:argument:'
                    ;;"""
            )

    top_flag_lines = "\n".join(
        f"        {_zsh_flag_spec(None, flag)} \\" for flag in _TOP_LEVEL_FLAGS
    )
    cmd_case_block = "\n".join(cmd_cases)

    return f"""#compdef tokens
# Zsh completion for tokens (generated by `tokens completion zsh`)
# Usage: source <(tokens completion zsh)

_tokens() {{
    local context state state_descr line
    typeset -A opt_args
    local -a commands
    commands=(
{cmd_entries}
    )

    _arguments -C -s \\
{top_flag_lines}
        '1:command:->command' \\
        '*::args:->args'

    case "$state" in
        command)
            _describe -t commands 'tokens command' commands
            ;;
        args)
            case "${{words[1]}}" in
{cmd_case_block}
            esac
            ;;
    esac
}}

if [[ "${{funcstack[1]-}}" = "_tokens" ]]; then
    _tokens "$@"
else
    compdef _tokens tokens
fi
"""


def generate_fish() -> str:
    """Return a Fish completion script for ``tokens``."""
    lines = [
        "# Fish completion for tokens (generated by `tokens completion fish`)",
        "# Usage: tokens completion fish | source",
        "",
        "# Top-level commands",
    ]
    for name, desc in COMMANDS:
        lines.append(
            f"complete -c tokens -f -n __fish_use_subcommand -a {name} -d '{_fish_escape_desc(desc)}'"
        )

    lines.append("")
    lines.append("# Nested sub-actions")
    for cmd, items in SUBCOMMANDS.items():
        all_subs = " ".join(sname for sname, _ in items)
        for sname, sdesc in items:
            lines.append(
                f"complete -c tokens -f -n \"__fish_seen_subcommand_from {cmd}; and not __fish_seen_subcommand_from {all_subs}\" "
                f"-a {sname} -d '{_fish_escape_desc(sdesc)}'"
            )

    ov_all = " ".join(oname for oname, _ in PRICING_OVERRIDE_ACTIONS)
    for oname, odesc in PRICING_OVERRIDE_ACTIONS:
        lines.append(
            f"complete -c tokens -f -n \"__fish_seen_subcommand_from pricing; and __fish_seen_subcommand_from override; and not __fish_seen_subcommand_from {ov_all}\" "
            f"-a {oname} -d '{_fish_escape_desc(odesc)}'"
        )

    lines.append("")
    lines.append("# Flags per command")
    # Global flags available before a command is chosen.
    for flag in _TOP_LEVEL_FLAGS:
        desc, takes_value, key = FLAG_DEFS[flag]
        long_name = flag.lstrip("-")
        base = f"complete -c tokens -n __fish_use_subcommand -l {long_name}"
        if flag == "--help":
            base += " -s h"
        if takes_value:
            if key == "file":
                base += " -r -F"
            else:
                choices = _choices_for(None, flag)
                if choices:
                    base += f" -x -a \"{' '.join(choices)}\""
                else:
                    base += " -x"
        else:
            base += " -f"
        base += f" -d '{_fish_escape_desc(desc)}'"
        lines.append(base)

    for cmd, _ in COMMANDS:
        for flag in COMMAND_FLAGS.get(cmd, ()):
            desc, takes_value, key = FLAG_DEFS[flag]
            long_name = flag.lstrip("-")
            if cmd == "pricing" and (flag == "--source" or flag not in PRICING_COVERAGE_FLAGS):
                cond = "__fish_seen_subcommand_from pricing; and not __fish_seen_subcommand_from coverage"
            else:
                cond = f"__fish_seen_subcommand_from {cmd}"
            base = f"complete -c tokens -n \"{cond}\" -l {long_name}"
            if flag == "--help":
                base += " -s h"
            if takes_value:
                if key == "file":
                    base += " -r -F"
                else:
                    choices = _choices_for(cmd, flag)
                    if choices:
                        base += f" -x -a \"{' '.join(choices)}\""
                    else:
                        base += " -x"
            else:
                base += " -f"
            base += f" -d '{_fish_escape_desc(desc)}'"
            lines.append(base)

    # pricing coverage-specific flags (distinguishes log --source from catalog --source)
    cov_cond = "__fish_seen_subcommand_from pricing; and __fish_seen_subcommand_from coverage"
    for flag in PRICING_COVERAGE_FLAGS:
        if flag in COMMAND_FLAGS["pricing"] and flag != "--source":
            continue
        desc, takes_value, key = FLAG_DEFS[flag]
        long_name = flag.lstrip("-")
        base = f"complete -c tokens -n \"{cov_cond}\" -l {long_name}"
        if flag == "--help":
            base += " -s h"
        if takes_value:
            if key == "file":
                base += " -r -F"
            else:
                choices = PRICING_COVERAGE_SOURCES if flag == "--source" else _choices_for("pricing", flag)
                if choices:
                    base += f" -x -a \"{' '.join(choices)}\""
                else:
                    base += " -x"
        else:
            base += " -f"
        base += f" -d '{_fish_escape_desc(desc)}'"
        lines.append(base)

    return "\n".join(lines) + "\n"


def generate(shell: str) -> str:
    """Generate completion script text for ``bash``, ``zsh``, or ``fish``."""
    normalized = str(shell).strip().lower()
    if normalized == "bash":
        return generate_bash()
    if normalized == "zsh":
        return generate_zsh()
    if normalized == "fish":
        return generate_fish()
    raise ValueError(f"unsupported shell: {shell!r}")


def help_text(lang: str = "en") -> str:
    return _TEXT["zh" if lang == "zh" else "en"]["help"]


def _resolve_error_lang(hint: str | None) -> str:
    try:
        return lang_module.resolve_lang(hint)
    except ValueError:
        return "en"


def _err_line(lang: str, key: str, **kwargs: object) -> str:
    table = _TEXT["zh" if lang == "zh" else "en"]
    body = table[key].format(**kwargs) if kwargs else table[key]
    return f"tokens completion: {table['prefix']}{body}\n"


def _extract_lang_hint(raw: list[str]) -> str | None:
    value: str | None = None
    i = 0
    while i < len(raw):
        tok = raw[i]
        if tok == "--":
            break
        if tok == "--lang" and i + 1 < len(raw):
            value = raw[i + 1]
            i += 2
            continue
        if tok.startswith("--lang="):
            value = tok.split("=", 1)[1]
        i += 1
    return value


def _strip_completion_command(raw: list[str]) -> list[str]:
    result: list[str] = []
    skipped = False
    i = 0
    while i < len(raw):
        tok = raw[i]
        if tok == "--":
            result.extend(raw[i:])
            break
        if not skipped and tok == "completion":
            skipped = True
            i += 1
            continue
        if not skipped and tok == "--lang" and i + 1 < len(raw):
            result.extend((tok, raw[i + 1]))
            i += 2
            continue
        result.append(tok)
        i += 1
    return result


def run_cli(argv: list[str], *, stream=None, err_stream=None) -> int:
    """Entry point for ``tokens completion <bash|zsh|fish>``."""
    out = sys.stdout if stream is None else stream
    err = sys.stderr if err_stream is None else err_stream
    args = _strip_completion_command(list(argv))
    lang_hint = _extract_lang_hint(args)
    active_lang = _resolve_error_lang(lang_hint)

    positionals: list[str] = []
    saw_help = False
    explicit_lang: str | None = None
    i = 0
    while i < len(args):
        tok = args[i]
        if tok == "--":
            positionals.extend(args[i + 1:])
            break
        if tok in ("-h", "--help"):
            saw_help = True
            i += 1
            continue
        if tok == "--lang":
            if i + 1 >= len(args):
                err.write(_err_line(active_lang, "missing_lang"))
                return 2
            explicit_lang = args[i + 1]
            i += 2
            continue
        if tok.startswith("--lang="):
            explicit_lang = tok.split("=", 1)[1]
            i += 1
            continue
        if tok.startswith("-"):
            err.write(_err_line(active_lang, "unexpected_args", args=" ".join(args[i:])))
            return 2
        positionals.append(tok)
        i += 1

    if explicit_lang is not None:
        try:
            active_lang = lang_module.resolve_lang(explicit_lang)
        except ValueError:
            err.write(_err_line(active_lang, "invalid_lang", value=explicit_lang))
            return 2

    if saw_help:
        out.write(help_text(active_lang))
        return 0

    if not positionals:
        err.write(_err_line(active_lang, "missing_shell"))
        return 2

    if len(positionals) > 1:
        err.write(_err_line(active_lang, "unexpected_args", args=" ".join(positionals[1:])))
        return 2

    shell = positionals[0]
    if shell not in SHELLS:
        err.write(_err_line(active_lang, "invalid_shell", value=shell))
        return 2

    out.write(generate(shell))
    return 0
