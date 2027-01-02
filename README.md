<div align="center">
  <img src="https://raw.githubusercontent.com/LingXi-fur/tokens/main/docs/favicon.svg" width="76" height="76" alt="tokens logo">

# tokens

**Compare AI coding usage and estimated costs on your machine.**

Track usage, estimated spend, budgets, subscription quotas, and 7-day code outcomes across **9 auto-discovered tools** — Claude Code, Codex, Gemini CLI, OpenCode, Antigravity, **Cline / Roo / Kilo Code** (5 editors), **Pi**, **Qwen Code**, and **Claude Code Router (`ccr`)**. No sign-up required. Usage logs stay on your machine.

[![Live demo](https://img.shields.io/badge/demo-try%20in%20browser-2f6fd6)](https://lingxi-fur.github.io/tokens/demo/)
[![CI](https://github.com/LingXi-fur/tokens/actions/workflows/ci.yml/badge.svg)](https://github.com/LingXi-fur/tokens/actions/workflows/ci.yml)
[![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-5b8def)](https://github.com/LingXi-fur/tokens/blob/main/pyproject.toml)
[![License](https://img.shields.io/badge/license-MIT-f59e0b)](https://github.com/LingXi-fur/tokens/blob/main/LICENSE)
[![Privacy](https://img.shields.io/badge/privacy-local--first-a78bfa)](#privacy-and-security)

[Try the live demo](https://lingxi-fur.github.io/tokens/demo/) · [Quickstart](#quickstart) · [Docs](https://lingxi-fur.github.io/tokens/) · [Dashboard guide](https://lingxi-fur.github.io/tokens/dashboard.html) · [中文说明](https://github.com/LingXi-fur/tokens/blob/main/README.zh-CN.md)

</div>

**[Explore the live demo](https://lingxi-fur.github.io/tokens/demo/) without installing anything.** Try the Apple Liquid Glass Bento dashboard, `⌘K` command palette, BigInt **"What would another model cost?"** replay, luminous quota rings, and 3-skin 2× Retina PNG share card on generated sample data.

Start your local dashboard from [PyPI](https://pypi.org/project/ai-cli-tokens/) with [uv](https://docs.astral.sh/uv/). It listens on `127.0.0.1` only. Press `Ctrl+C` to stop.

```sh
uvx --from ai-cli-tokens tokens serve --open --port 0
```

[![Synthetic Bento tokens dashboard preview with quota rings and model breakdown](https://raw.githubusercontent.com/LingXi-fur/tokens/main/docs/assets/readme-preview.png)](https://lingxi-fur.github.io/tokens/demo/)

> The demo uses synthetic data and includes no real local logs. Select Peak to see which tools drove spend that day, open **What would another model cost?** to replay your mix with BigInt pricing, or export a 2× PNG card. Cards omit project paths and session titles. Check the usage and estimated costs before sharing.

First time trying tokens? [Tell us where you got stuck](https://github.com/LingXi-fur/tokens/issues/new/choose), even if installation failed. Describe the problem in your own words and leave out logs and private dashboards.

**[Stable release v0.6.0](https://github.com/LingXi-fur/tokens/releases/tag/v0.6.0)** · **[0.6.0 Release Notes](https://github.com/LingXi-fur/tokens/blob/main/docs/release-notes-0.6.0.md)**

Which project costs the most? Try the leaderboard on synthetic data with `uvx --from ai-cli-tokens tokens projects --demo`.

## Quickstart

Use **Python 3.9+** on macOS, Linux or Windows. The install commands below download the published release. On Windows the installer also fetches `tzdata` for time zone support.

No logs yet? Try the [browser demo](https://lingxi-fur.github.io/tokens/demo/) or run `tokens demo --open` after installing. The local demo uses sample data and works offline.

### 1. Install the stable release with `pipx`

Install with [pipx](https://pipx.pypa.io/stable/installation/) to keep the `tokens` command on your PATH.

```sh
pipx install ai-cli-tokens
tokens doctor
tokens serve --open
```

<details>
<summary>Install v0.6.0 directly from GitHub</summary>

Choose either command. The [release](https://github.com/LingXi-fur/tokens/releases/tag/v0.6.0) includes `SHA256SUMS` for verification.

```sh
uvx --from https://github.com/LingXi-fur/tokens/releases/download/v0.6.0/ai_cli_tokens-0.6.0-py3-none-any.whl tokens serve --open --port 0
```

```sh
pipx install https://github.com/LingXi-fur/tokens/releases/download/v0.6.0/ai_cli_tokens-0.6.0-py3-none-any.whl
```

</details>

> [Release notes (0.6.0)](https://github.com/LingXi-fur/tokens/blob/main/docs/release-notes-0.6.0.md) · Restart any existing `tokens serve` process after upgrading to load the new dashboard.

### 2. Clone and run from source

```sh
git clone https://github.com/LingXi-fur/tokens.git
cd tokens
./run doctor
./run serve --open      # live loopback dashboard on 127.0.0.1 (every five minutes, default 300 s)
./run serve --on-demand --open  # check when read, skip scheduled scans while idle
./run demo --open       # synthetic preview without reading local logs
./run dashboard --open  # self-contained offline HTML snapshot
```

Prefer the `tokens` command inside a virtual environment (also installs `tzdata` on Windows):

```sh
python -m venv .venv
source .venv/bin/activate        # Windows PowerShell: .venv\Scripts\Activate.ps1
python -m pip install -e .
tokens doctor
tokens serve --open
```

### 3. Connect status bars, budgets, heatmaps, and MCP in one line

```sh
tokens setup mcp-claude --dry-run          # register read-only tokens mcp v3.2 (0600 backup)
tokens setup starship                      # managed [custom.tokens] block (also tmux, swiftbar, raycast, sketchybar, waybar)
tokens budget set --monthly 100 --daily 10 # offline budget + dashboard waterline + {budget} token
tokens budget check --fail-on warn         # read-only CI / pre-push spend gate (exit 10/11)
tokens heatmap --weeks 20 --theme auto --output heatmap.svg   # GitHub README SVG
tokens badge --metric tokens --period month --output badge.svg
```

See [Getting started](https://lingxi-fur.github.io/tokens/getting-started.html#quickstart) for tool-specific setup, Windows PowerShell instructions, and login services (`tokens service install`).

## Why `tokens`?

- **Nine AI coding tools in one local view** — Auto-discovers Claude Code, Gemini CLI, Codex, OpenCode, Antigravity, **Cline / Roo / Kilo Code** (15 roots across VS Code, Insiders, Cursor, Windsurf, VSCodium), **Pi**, **Qwen Code**, and **Claude Code Router (`ccr`)** (`--source auto`), honoring `CLAUDE_CONFIG_DIR`, `CODEX_HOME`, `GEMINI_CLI_HOME`, `OPENCODE_DB`, `TOKENS_ANTIGRAVITY_DIR`, `TOKENS_CLINE_DIR`, `PI_CODING_AGENT_DIR`, `TOKENS_QWEN_DIR` / `QWEN_HOME`, and `TOKENS_CCR_DB`. `ccr` reads local SQLite (`mode=ro`) and skips `/v1/messages` by default to avoid double-counting Claude Code (`TOKENS_CCR_INCLUDE_ANTHROPIC=1` includes all paths). All readable logs stay on your machine.
- **Apple Liquid Glass Bento dashboard + BigInt Model Replay** — Floating glass dock, `⌘K` command palette, luminous Subscription Quota rings for reported windows, **read-only Daily Budget Waterline** & dock budget pill (honestly hidden in demo/anonymized/non-USD views), pure-`BigInt` **"What would another model cost?"** replay (`replay.js`, zero floats/network/storage), optional **Token Mountain**, 3-skin 3D tilt **2× Retina PNG share card** (`Glass`, `Titanium`, `Ink`), a **Deep Analysis** page with Data Trail, Signal Dock, Exactness Key, credit expiry tracker, and exports, plus system `prefers-reduced-transparency` / `prefers-contrast` fallbacks and dark-safe `@media print` styling.
- **Shareable, zero-network README visuals** — Generate adaptive contribution heatmaps (`tokens heatmap`), Shields.io-style SVG badges (`tokens badge`), and `term`/`md`/`1200×630 SVG`/`json` period recaps (`tokens wrapped`) with zero prompts, repo names, paths, or session IDs.
- **Zero-dependency local read-only MCP v3.2 server (`tokens mcp`)** — Exposes **9 read-only tools** (incl. `tokens_budget_status`, `tokens_period_diff`, `tokens_compare_models`, `tokens_cost_audit`, `tokens_project_breakdown`), **7 `tokens://*` Resources** (incl. `tokens://summary/month`, `tokens://projects/top`), and **4 bilingual Prompts** over stdio JSON-RPC 2.0 with zero network calls and zero cache writes.
- **Budgets, offline alerts, CI gates, audits, project leaderboards & model simulation** — Preview or save offline spend caps (`tokens budget set --dry-run`), project month-end spend and suggested limits (`tokens budget status --forecast --suggest`), inspect/backtest spend alerts and dry-run SSRF-safe webhook payloads (`tokens alerts status | simulate | preview`, zero network), gate CI/cron (`tokens budget check`, exit `10`/`11`), rank repo spend (`tokens projects`), audit spend shifts and cache ROI (`tokens audit --cache-roi`, `tokens diff`, `tokens digest --compare`), watch live `/api/line` snapshots (`tokens watch --compact --summary`), and replay exact local token mixes or weighted ratios (`tokens compare --mix | --cache-sweep | --optimize | --plan-roi`).
- **12 reversible integrations (`tokens setup`)** — Safely wire `claude-statusline`, `starship`, `tmux`, `swiftbar`, `raycast`, `sketchybar`, `waybar`, `mcp-claude`, `mcp-cursor`, `mcp-codex`, `mcp-gemini`, and `mcp-windsurf` with `--dry-run`, `--uninstall`, `0600` backups, and conflict guards.
- **Measure what spend actually produced (`tokens outcomes`)** — Read-only git analysis reports commits, 7-day surviving lines per `$1`, rework tax, and model/tool value comparisons. Optionally joins [agent-taskboard](https://github.com/LingXi-fur/agent-taskboard) (`.taskboard/`) for exact `[from, to)` per-task cost.
- **Offline custom overrides & optional public price catalogs (`tokens pricing`)** — Built-in official USD reference rates ship with page assets (zero network by default). Set local custom or `--free` model rates (`tokens pricing override set <model> --free`, mode `0600`, applied across CLI & dashboard with an `Override` badge, and one-click `Mark $0 (Free)` / `Save to CLI` / `Remove CLI override` sync inside `tokens serve`), or explicitly run `tokens pricing update` / click **Fetch latest prices** inside `tokens serve` to pull a static catalog with **zero query parameters and zero model names uploaded**. Disable with `TOKENS_OFFLINE=1`.

### Measure a round on the live dashboard

**Prefer a quieter laptop?** Run `./run serve --on-demand --interval 600 --open`. The first visit starts a scan. After that, a dashboard or API read checks for changes when the interval has elapsed. Unattended alerts wait until a check runs. Tools that keep reading the API also keep it active. [How on-demand checks work](https://lingxi-fur.github.io/tokens/dashboard.html#on-demand)

In a source checkout with this feature, run `./run serve --open` and choose **Usage meter → Start measuring**. After the next complete scan, compare tokens, calls and cache reads by tool, model or day. **Finish** freezes the result. A bookmark ending in `/?meter=1` opens the meter without starting it.

Forgot to start? Choose **Look back** to compare 15 minutes, one hour or three hours with the preceding interval. Expand the chart and open the peak five-minute interval to see which tools and models contributed. Select **Show changes** to rank tools or models by how much their recorded usage rose or fell. Expand a row to compare both periods. Filter by both tool and model to focus on one slice. The summary and CSV follow the selection. Checkpoints keep all sources. Choose **Receipt** to preview a PNG of verified totals without tool or model names, costs or timestamps.

The meter reuses complete scans across all collected sources. Concurrent activity and late records can affect the result. It adds no polling or server writes. The current round stays in this browser for the same origin. [Scope, exports and clearing a round](https://lingxi-fur.github.io/tokens/dashboard.html#meter)

Use **Settings → Feedback** or search for **feedback** in the command palette. [GitHub issues](https://github.com/LingXi-fur/tokens/issues) are public. The dashboard opens a link only when you choose it and never attaches your data. [Report a security vulnerability privately](https://github.com/LingXi-fur/tokens/security/advisories/new).

## Commands at a glance

| Command | Purpose |
|---|---|
| `tokens day \| week \| month \| all` | Terminal reports with a 14-period sparkline (supports `--since 7d`, `--until`, `--source`, `--lang`). |
| `tokens serve --open` / `dashboard` | Live loopback-only Liquid Glass dashboard (`127.0.0.1`, default `300` s) or offline HTML snapshot (`--anonymize`). |
| `tokens demo --open` / `watch` | Synthetic dashboard preview, or live terminal watcher polling loopback `/api/line` (`--once`, `--compact`, `watch --summary`, `--demo`). |
| `tokens heatmap` / `badge` / `wrapped` | Adaptive GitHub README SVG heatmap (`4–52` weeks), Shields.io-style SVG badges, and privacy-safe `term`/`md`/`svg`/`json` recaps. |
| `tokens card` / `compare` / `projects` | 1200×630 SVG card, offline model cost simulator (`--mix`, `--cache-sweep`, `--optimize`, `--plan-roi`), and fast project-basename spend & token leaderboard (`--format term\|md\|json`). |
| `tokens mcp` | Zero-dependency, read-only, zero-network stdio MCP v3.2 server (9 tools, 7 `tokens://*` Resources, 4 bilingual Prompts). |
| `tokens budget status \| set \| clear \| check` | Offline monthly/daily USD budgets (`0600`; preview writes via `budget set --dry-run`, project via `budget status --forecast --suggest`), dashboard waterline, `{budget}` token, and read-only CI gate (`--fail-on warn\|over`, `github-summary`). |
| `tokens alerts status \| simulate \| preview` | Offline read-only spend alert status, rule backtesting (`--demo`, `--threshold`), and SSRF-guarded webhook payload preview (`generic\|slack\|discord\|feishu`, zero HTTP/DNS). |
| `tokens diff` / `audit` | Period-over-period spend & efficiency comparison, change-driver audit, and prompt-cache ROI scorecard (`--cache-roi`, `--period day\|week\|month`, `--markdown`, `--json`, `--anonymize`). |
| `tokens setup <target>` | 12 reversible helpers (`claude-statusline`, `starship`, `tmux`, `swiftbar`, `raycast`, `sketchybar`, `waybar`, `mcp-claude\|cursor\|codex\|gemini\|windsurf`). |
| `tokens pricing update \| search \| override \| status \| clear` | Manage local custom/`--free` rate overrides (`pricing override diff <file>` for read-only merge previews), and optional public USD price catalog cache (`pricing-catalog-v1.json`). |
| `tokens outcomes` / `quota` | Read-only git commits, 7-day surviving lines per `$1`, rework tax, and optional `atb` task cost; unified quota windows with routing (`quota --route [--exclude]`) and safe batch budgeting (`quota --batch-budget [--safety-margin]`, `--markdown`). |
| `tokens line` / `top` / `digest` | Fast status-bar one-liner via `/api/line`, costliest sessions, and ≤30-line Markdown summary (plus `digest --compare` for adjacent equal-length periods). |
| `tokens export` / `completion` | Multi-format exports (`--format csv\|json\|jsonl\|md`, atomic write) and zero-dependency `bash\|zsh\|fish` completions. |
| `tokens doctor` / `service` | Environment, pricing, budget, MCP registration, 9-source paths (`doctor --paths`), and CCR SQLite/WAL diagnostics (`doctor --ccr`, `--markdown`/`--json`), plus login auto-start service. |

Full option lists, relative date aliases, JSON output contracts, and examples live in the [CLI reference](https://lingxi-fur.github.io/tokens/cli.html).

## Supported sources

| Source | Default local path | Projects | Sessions | Accounting note |
|---|---|---:|---:|---|
| Claude Code | `~/.claude/projects/**/*.jsonl` | Yes | Yes | `input + output + cache read + cache write`. |
| Gemini CLI | `~/.gemini/tmp/*/chats/session-*.jsonl`, `.json`, subagents | Usually no | Yes | Prefers `tokens.total` and migrated `.jsonl`; deduplicates re-appended IDs. |
| Codex | `~/.codex/{sessions,archived_sessions}/**/rollout-*.jsonl[.zst]` | Usually no | Usually no | Cached input is inside `input`; reasoning is inside `output` (`.zst` needs local `zstd`). |
| OpenCode | `~/.local/share/opencode/opencode.db` (SQLite, `XDG_DATA_HOME`) | Yes | Yes | `input + output + reasoning + cache read + cache write`; read-only queries, never message text. |
| Antigravity | `~/.gemini/antigravity{,-cli}/conversations/*.db` | Inferred | Yes | `input + output + cache read` (thinking inside `output`); read-only; infers repo from file/cwd evidence. |
| Cline / Roo / Kilo Code | VS Code / Insiders / Cursor / Windsurf / VSCodium `globalStorage/*/tasks/*/ui_messages.json` (15 roots) | No | Yes | `input + output + cache read + cache write`; reads `api_req_started` metadata only (override: `TOKENS_CLINE_DIR`). |
| Pi | `~/.pi/agent/sessions/**/*.jsonl` (`PI_CODING_AGENT_DIR`) | No | Yes | `input + output + cache read + cache write`; never reads prompts, tool outputs, or `cwd`. |
| Qwen Code | `~/.qwen/tmp/**/chats/session-*.json`, `usage/token-usage-*.jsonl` (`TOKENS_QWEN_DIR` / `QWEN_HOME`) | No | Yes | Matches Gemini CLI & DashScope/OpenAI usage semantics with cross-format dedup; never reads prompts or `cwd`. |
| Claude Code Router (`ccr`) | `~/.claude-code-router/app-data/usage.sqlite` (SQLite, `TOKENS_CCR_DB`) | No | No | `input + output + cache read + cache write` (read-only `mode=ro`); covers GLM / DeepSeek / custom OpenAI-compatible gateway routes. Skips `/v1/messages` by default to avoid double-counting Claude Code (`TOKENS_CCR_INCLUDE_ANTHROPIC=1` includes all). |

Non-git project folders for Antigravity can be grouped via `TOKENS_PROJECT_ROOTS`. Exact billing semantics per source are explained in [Billing basics](https://lingxi-fur.github.io/tokens/billing-basics.html), and repository architecture in [Architecture](https://lingxi-fur.github.io/tokens/architecture.html).

## Privacy and security

- **Local-first by default:** Reading logs, aggregating, serving (`127.0.0.1` only), `tokens mcp`, `tokens heatmap`, `tokens badge`, `tokens wrapped`, and exporting require no account, backend, or telemetry. Core logic uses the Python standard library (Windows adds `tzdata`).
- **Conversation text stays out of reports:** Caches, reports, `--json` outputs, `/api/line`, `tokens mcp`, share cards, Cline-family parsing, and Pi parsing never include message text, file contents, or raw API keys. An end-to-end privacy canary test verifies this across sources.
- **Default-offline pricing catalog:** Price downloads happen only when you run `tokens pricing update`, click **Fetch latest prices** in `tokens serve`, or opt into `tk-pricing-sync-v1`. Requests fetch whole static public JSON files with zero query parameters and zero model names. Set `TOKENS_OFFLINE=1` to block pricing downloads, and `TOKENS_QUOTA_DISABLE_CLI=1` to disable Antigravity's `agy usage` lookup.
- **Honest semantics:** `tokens dashboard --anonymize` performs pseudonymization (not guaranteed anonymity). Cache Read is cached-token volume, not guaranteed monetary savings. Cost figures are official-reference or user-entered estimates, not channel invoices.
- **Hardened loopback server:** `tokens serve` enforces per-connection read timeouts, request/header size caps, `Sec-Fetch-Site` cross-site blocking, and `X-Tokens-Request: 1` CSRF protection on `POST /api/pricing/refresh`.

See [Data and privacy](https://lingxi-fur.github.io/tokens/data-and-privacy.html) for full cache locations, browser `localStorage` keys, and security boundaries.

## Documentation

- [Live Demo (synthetic)](https://lingxi-fur.github.io/tokens/demo/)
- [Getting started & Quickstart](https://lingxi-fur.github.io/tokens/getting-started.html)
- [Dashboard guide](https://lingxi-fur.github.io/tokens/dashboard.html) (Liquid Glass UI, budget waterline, BigInt replay, quota rings, 2× PNG share card, Deep Analysis, Token Mountain)
- [CLI reference](https://lingxi-fur.github.io/tokens/cli.html)
- [Billing basics](https://lingxi-fur.github.io/tokens/billing-basics.html) · [Data & privacy](https://lingxi-fur.github.io/tokens/data-and-privacy.html) · [Architecture](https://lingxi-fur.github.io/tokens/architecture.html) · [FAQ](https://lingxi-fur.github.io/tokens/faq.html)
- [0.6.0 release notes](https://github.com/LingXi-fur/tokens/blob/main/docs/release-notes-0.6.0.md) · [0.5.0 release notes](https://github.com/LingXi-fur/tokens/blob/main/docs/release-notes-0.5.0.md) · [0.4.2](https://github.com/LingXi-fur/tokens/blob/main/docs/release-notes-0.4.2.md) · [Changelog](https://github.com/LingXi-fur/tokens/blob/main/CHANGELOG.md)

## Development

Running the full test suite (including JavaScript core contract tests) requires Python 3.9+ and **Node.js 22+**. See [CONTRIBUTING.md](https://github.com/LingXi-fur/tokens/blob/main/CONTRIBUTING.md) for guidelines and test commands.

```sh
PYTHONPATH=src python3 -m unittest discover -s tests
```

## License

[MIT](https://github.com/LingXi-fur/tokens/blob/main/LICENSE)
