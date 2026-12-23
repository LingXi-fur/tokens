<div align="center">
  <img src="https://raw.githubusercontent.com/LingXi-fur/tokens/main/docs/favicon.svg" width="76" height="76" alt="tokens logo">

# tokens

**Compare AI coding usage and estimated costs on your machine.**

Track usage, estimated spend, budgets, subscription quotas, and 7-day code outcomes across **6 auto-discovered tools** — Claude Code, Codex, Gemini CLI, OpenCode, Antigravity, and **Cline & Roo Code**. No sign-up required. Usage logs stay on your machine.

[![Live demo](https://img.shields.io/badge/demo-try%20in%20browser-2f6fd6)](https://lingxi-fur.github.io/tokens/demo/)
[![CI](https://github.com/LingXi-fur/tokens/actions/workflows/ci.yml/badge.svg)](https://github.com/LingXi-fur/tokens/actions/workflows/ci.yml)
[![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-5b8def)](https://github.com/LingXi-fur/tokens/blob/main/pyproject.toml)
[![License](https://img.shields.io/badge/license-MIT-f59e0b)](https://github.com/LingXi-fur/tokens/blob/main/LICENSE)
[![Privacy](https://img.shields.io/badge/privacy-local--first-a78bfa)](#privacy-and-security)

[Try the live demo](https://lingxi-fur.github.io/tokens/demo/) · [Quickstart](#quickstart) · [Docs](https://lingxi-fur.github.io/tokens/) · [Dashboard guide](https://lingxi-fur.github.io/tokens/dashboard.html) · [中文说明](https://github.com/LingXi-fur/tokens/blob/main/README.zh-CN.md)

</div>

**[Explore the live demo](https://lingxi-fur.github.io/tokens/demo/) without installing anything.** Use the sample data to see which tool accounts for the most tokens, then compare its share of estimated spend.

Start your local dashboard from [PyPI](https://pypi.org/project/ai-cli-tokens/) with [uv](https://docs.astral.sh/uv/). It listens on `127.0.0.1` only. Press `Ctrl+C` to stop.

```sh
uvx --from ai-cli-tokens tokens serve --open --port 0
```

[![Synthetic Bento tokens dashboard preview with quota rings and model breakdown](https://raw.githubusercontent.com/LingXi-fur/tokens/main/docs/assets/readme-preview.png)](https://lingxi-fur.github.io/tokens/demo/)

> The demo uses synthetic data and includes no real local logs. Select Peak to see which tools drove spend that day, then try exporting a PNG card. Cards omit project paths and session titles. Check the usage and estimated costs before sharing.

First time trying tokens? [Tell us where you got stuck](https://github.com/LingXi-fur/tokens/issues/new/choose), even if installation failed. Describe the problem in your own words and leave out logs and private dashboards.

**[New in v0.5.0](https://github.com/LingXi-fur/tokens/releases/tag/v0.5.0)** · Track Cline and Roo Code alongside your other tools. Compare weekly spend with `tokens diff --period week` or check your budget with `tokens budget status`.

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
<summary>Install v0.5.0 directly from GitHub</summary>

Choose either command. The [release](https://github.com/LingXi-fur/tokens/releases/tag/v0.5.0) includes `SHA256SUMS` for verification.

```sh
uvx --from https://github.com/LingXi-fur/tokens/releases/download/v0.5.0/ai_cli_tokens-0.5.0-py3-none-any.whl tokens serve --open --port 0
```

```sh
pipx install https://github.com/LingXi-fur/tokens/releases/download/v0.5.0/ai_cli_tokens-0.5.0-py3-none-any.whl
```

</details>

> [Release notes (0.5.0)](https://github.com/LingXi-fur/tokens/blob/main/docs/release-notes-0.5.0.md) · Restart any existing `tokens serve` process after upgrading to load the new dashboard.

### 2. Clone and run from source

```sh
git clone https://github.com/LingXi-fur/tokens.git
cd tokens
./run doctor
./run serve --open      # live loopback dashboard on 127.0.0.1 (every five minutes, default 300 s)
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

### 3. Connect status lines, budgets, and MCP in one line

```sh
tokens setup claude-statusline --dry-run   # preview ~/.claude/settings.json changes
tokens setup starship                      # managed [custom.tokens] block with 0600 backup
tokens setup tmux                          # managed status-right block with 0600 backup
tokens budget set --monthly 100            # local-only budget tracking + {budget} token
tokens mcp --print-config --client claude  # ready-to-paste read-only MCP server snippet
```

See [Getting started](https://lingxi-fur.github.io/tokens/getting-started.html#quickstart) for tool-specific setup, Windows PowerShell instructions, and login services (`tokens service install`).

## Why `tokens`?

- **Six AI coding tools in one local view** — Auto-discovers Claude Code, Gemini CLI, Codex, OpenCode, Antigravity, and **Cline & Roo Code** (`--source auto`), honoring `CLAUDE_CONFIG_DIR`, `CODEX_HOME`, `GEMINI_CLI_HOME`, `OPENCODE_DB`, `TOKENS_ANTIGRAVITY_DIR`, and `TOKENS_CLINE_DIR`. All readable logs stay on your machine.
- **Zero-dependency local read-only MCP server (`tokens mcp`)** — Expose aggregated usage, daily trends, cached quota status, and local pricing metadata over stdio JSON-RPC 2.0 so any AI assistant can check your spend with zero network calls, zero cache writes, and zero conversation leakage.
- **Budgets & period diffs (`tokens budget`, `tokens diff`)** — Set offline monthly/daily spend caps with burn-rate projections and a `{budget}` status-line token, and compare equal-length periods (`--period day|week|month`) in terminal, GFM `--markdown`, or `--json`.
- **Dark-first Apple Bento dashboard + 2× Retina PNG share card** — Large-type Spend/Tokens hero, scrubbable daily trend with daily average and peak day jump, proportional Tool Breakdown bar linked to the selected day, **Subscription Quotas** rings for reported windows (one ring for weekly-only quotas, hidden when no percentage is available), optional All-time **Token Mountain** Canvas 2D view, soft-light mode, one-click anonymized **2× PNG share card** (plus `tokens card` SVG), and a **Deep Analysis** page holding historical tables, filters, credit tracker, subscription payback calculator, Data Trail, and export.
- **Measure what spend actually produced (`tokens outcomes`)** — Read-only git analysis reports commits, 7-day surviving lines per `$1`, rework tax, and model/tool value comparisons (merging spellings only by exact alias/prefix rules). Optionally joins [agent-taskboard](https://github.com/LingXi-fur/agent-taskboard) (`.taskboard/`) for exact `[from, to)` per-task cost.
- **Optional public price catalogs (`tokens pricing`)** — Built-in official USD reference rates ship with page assets (zero network by default). Run `tokens pricing update` or click **Fetch latest prices** inside `tokens serve` to pull a static catalog (`docs/pricing.json` → LiteLLM / OpenRouter fallback) with **zero query parameters and zero model names uploaded**, search offline with `tokens pricing search`, and review unmatched models and reasons in the editor. Weekly catalog refresh runs via `scripts/sync_pricing_catalog.py`. Disable public price downloads with `TOKENS_OFFLINE=1`.

## Commands at a glance

| Command | Purpose |
|---|---|
| `tokens day \| week \| month \| all` | Terminal reports with a 14-period sparkline (supports `--since 7d`, `--until`, `--source`, `--lang`). |
| `tokens serve --open` / `dashboard` | Live loopback-only dashboard (`127.0.0.1`, default `300` s) or self-contained offline HTML snapshot (`--anonymize`). |
| `tokens demo --open` / `card` | Synthetic dashboard with single and dual quota rings and priced sample models, or 1200×630 SVG card (`--theme dark\|light`, `--output -`). |
| `tokens mcp` | Zero-dependency, read-only, zero-network stdio MCP server (`--print-config --client claude\|cursor\|generic`). |
| `tokens budget status \| set \| clear` | Offline monthly/daily budget (`budget-v1.json`, `0600`), burn-rate projections, and `{budget}` placeholder. |
| `tokens diff` | Period-over-period spend & efficiency comparison (`--period day\|week\|month`, `--markdown`, `--json`, `--anonymize`). |
| `tokens setup <target>` | Reversible helpers for `claude-statusline`, `starship`, and `tmux` (`--dry-run`, `--print`, `--uninstall`). |
| `tokens pricing update \| search \| status \| clear` | Manage and offline-search the optional public USD price catalog cache (`pricing-catalog-v1.json`). |
| `tokens outcomes` / `quota` | Read-only git commits, 7-day surviving lines per `$1`, rework tax, and optional `atb` task cost; unified subscription quota windows. |
| `tokens line` | Fast status-bar one-liner via `/api/line` (`--stdin-session`, `--format "{quota} {budget}"`, `--json`). |
| `tokens top` / `digest` / `export` | Costliest sessions, ≤30-line Markdown summary, and formula-safe RFC 4180 CSV / JSONL export. |
| `tokens doctor` / `service` | Environment check, 30-day pricing & attribution coverage, catalog/quota status, and login auto-start service. |

Full option lists, relative date aliases, JSON output contracts, and examples live in the [CLI reference](https://lingxi-fur.github.io/tokens/cli.html).

## Supported sources

| Source | Default local path | Projects | Sessions | Accounting note |
|---|---|---:|---:|---|
| Claude Code | `~/.claude/projects/**/*.jsonl` | Yes | Yes | `input + output + cache read + cache write`. |
| Gemini CLI | `~/.gemini/tmp/*/chats/session-*.jsonl`, `.json`, subagents | Usually no | Yes | Prefers `tokens.total` and migrated `.jsonl`; deduplicates re-appended IDs. |
| Codex | `~/.codex/{sessions,archived_sessions}/**/rollout-*.jsonl[.zst]` | Usually no | Usually no | Cached input is inside `input`; reasoning is inside `output` (`.zst` needs local `zstd`). |
| OpenCode | `~/.local/share/opencode/opencode.db` (SQLite, `XDG_DATA_HOME`) | Yes | Yes | `input + output + reasoning + cache read + cache write`; read-only queries, never message text. |
| Antigravity | `~/.gemini/antigravity{,-cli}/conversations/*.db` | Inferred | Yes | `input + output + cache read` (thinking inside `output`); read-only; infers repo from file/cwd evidence. |
| Cline & Roo Code | VS Code `globalStorage/{saoudrizwan.claude-dev,rooveterinaryinc.roo-cline}/tasks/*/ui_messages.json` | No | Yes | `input + output + cache read + cache write`; reads `api_req_started` metadata only (override: `TOKENS_CLINE_DIR`). |

Non-git project folders for Antigravity can be grouped via `TOKENS_PROJECT_ROOTS`. Exact billing semantics per source are explained in [Billing basics](https://lingxi-fur.github.io/tokens/billing-basics.html), and repository architecture in [Architecture](https://lingxi-fur.github.io/tokens/architecture.html).

## Privacy and security

- **Local-first by default:** Reading logs, aggregating, serving (`127.0.0.1` only), `tokens mcp`, and exporting require no account, backend, or telemetry. Core logic uses the Python standard library (Windows adds `tzdata`).
- **Conversation text stays out of reports:** Caches, reports, `--json` outputs, `/api/line`, `tokens mcp`, share cards, and Cline parsing never include message text, file contents, or raw API keys. An end-to-end privacy canary test verifies this across all six sources.
- **Default-offline pricing catalog:** Price downloads happen only when you run `tokens pricing update`, click **Fetch latest prices** in `tokens serve`, or opt into `tk-pricing-sync-v1`. Requests fetch whole static public JSON files with zero query parameters and zero model names. Set `TOKENS_OFFLINE=1` to block pricing downloads, and `TOKENS_QUOTA_DISABLE_CLI=1` to disable Antigravity's `agy usage` lookup.
- **Honest semantics:** `tokens dashboard --anonymize` performs pseudonymization (not guaranteed anonymity). Cache Read is cached-token volume, not guaranteed monetary savings. Cost figures are official-reference or user-entered estimates, not channel invoices.
- **Hardened loopback server:** `tokens serve` enforces per-connection read timeouts, request/header size caps, `Sec-Fetch-Site` cross-site blocking, and `X-Tokens-Request: 1` CSRF protection on `POST /api/pricing/refresh`.

See [Data and privacy](https://lingxi-fur.github.io/tokens/data-and-privacy.html) for full cache locations, browser `localStorage` keys, and security boundaries.

## Documentation

- [Live Demo (synthetic)](https://lingxi-fur.github.io/tokens/demo/)
- [Getting started & Quickstart](https://lingxi-fur.github.io/tokens/getting-started.html)
- [Dashboard guide](https://lingxi-fur.github.io/tokens/dashboard.html) (Bento overview, quota rings, 2× PNG share card, Deep Analysis, Token Mountain)
- [CLI reference](https://lingxi-fur.github.io/tokens/cli.html)
- [Billing basics](https://lingxi-fur.github.io/tokens/billing-basics.html) · [Data & privacy](https://lingxi-fur.github.io/tokens/data-and-privacy.html) · [Architecture](https://lingxi-fur.github.io/tokens/architecture.html) · [FAQ](https://lingxi-fur.github.io/tokens/faq.html)
- [0.5.0 release notes](https://github.com/LingXi-fur/tokens/blob/main/docs/release-notes-0.5.0.md) · [0.4.2](https://github.com/LingXi-fur/tokens/blob/main/docs/release-notes-0.4.2.md) · [0.4.1](https://github.com/LingXi-fur/tokens/blob/main/docs/release-notes-0.4.1.md) · [Changelog](https://github.com/LingXi-fur/tokens/blob/main/CHANGELOG.md)

## Development

Running the full test suite (including JavaScript core contract tests) requires Python 3.9+ and **Node.js 22+**. See [CONTRIBUTING.md](https://github.com/LingXi-fur/tokens/blob/main/CONTRIBUTING.md) for guidelines and test commands.

```sh
PYTHONPATH=src python3 -m unittest discover -s tests
```

## License

[MIT](https://github.com/LingXi-fur/tokens/blob/main/LICENSE)
