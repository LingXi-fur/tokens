# tokens 0.6.0 Release Notes (Draft)

> **Draft notice:** Target release `v0.6.0`. This document summarizes the full unified milestone (`#144`–`#175`, 32 capabilities) built on top of `v0.5.0`, and may be revised before the final `v0.6.0` tag.

`tokens` 0.6.0 brings **8 local auto-discovered sources** (adding `pi` and `qwen`), **offline custom & `--free` model pricing overrides across CLI, Dashboard & Live Cost Modal**, a **fast `tokens projects` repo leaderboard**, an **Apple Liquid Glass Bento dashboard** with **read-only budget waterlines** and **BigInt Model Rate Replay**, **privacy-safe GitHub README heatmaps & badges**, a **read-only MCP v3.2 server** (9 tools, 7 resources, 4 bilingual prompts), **12 reversible integrations**, and **CI-ready budget gates**—while keeping every log scan strictly local and zero-network.

> **Builds on `v0.5.0`:** Retains all `v0.5.0` capabilities (Cline/Roo Code source, zero-dependency `tokens mcp` stdio server, offline `tokens budget`, `tokens diff`, Starship/tmux setup, 2× Retina PNG share card, Pricing Catalog v2, and weekly PR-only catalog validation).

## Highlights

- **Apple Liquid Glass UI — Phases 1, 2 & 3 (`#150`, `#151`, `#166`).** Floating Liquid Glass Dock, `⌘K` / `Ctrl+K` Command Palette, rolling KPI & active-sync border beam, 3-skin 3D tilt 2× Retina PNG share card (`Glass`, `Titanium`, `Ink`), luminous quota rings, pointer specular edge glow, tool focus dimming, **read-only Daily Budget Waterline**, and **Glass Dock Budget Pill** (`budget_targets` numeric whitelist; honestly hidden in `demo`, `anonymize`, and non-USD modes).
- **Exact BigInt Model Rate Replay (`#160`).** Interactive `"What would another model cost?"` panel (`#bento-replay-panel`, `replay.js` / `TokensReplay`) replaying your workload across candidate models with pure `BigInt` arithmetic (denominator `10^12`, no floats, no network, no storage, no `innerHTML`), plus standalone `examples/week-lab.html`.
- **7th & 8th local sources: `pi` (`pi-coding-agent`, `#163`) & `qwen` (`QwenLM/qwen-code`, `#169`).** Auto-discovers `~/.pi/agent/sessions/**/*.jsonl` (`$PI_CODING_AGENT_DIR`) and `~/.qwen/tmp/**/chats/session-*.json` + `usage/token-usage-*.jsonl` (`$TOKENS_QWEN_DIR` / `$QWEN_HOME`), parsing only token & model metadata—never prompts, assistant text, tool outputs, or `cwd`.
- **Offline custom & `--free` model pricing overrides across CLI, Dashboard, Live Cost Modal & Doctor (`tokens pricing override`, `#168`, `#171`, `#173`, `#174`).** Set, list, remove, or clear local per-1M USD custom or `--free` (`$0/$0`) model rates in `pricing-overrides-v1.json` (mode `0600`, atomic writes) with pure-BigInt browser precedence (`manual > user_override > built-in > catalog`), restrained `Override` / `本地覆写` badges, live-only Cost Modal one-click `Mark $0 (Free)` / `Save to CLI` / `Remove CLI override` via loopback `POST /api/pricing/overrides` (`X-Tokens-Request: 1`, `403` in `--anonymize`), zero leakage into `demo`/`anonymize`, and read-only health in `tokens doctor` & `tokens mcp`.
- **Fast local project spend leaderboard (`tokens projects`, `#172`).** Groups spend, tokens, calls, cache read share, top tool, and top model by project directory basename without running `git blame` (`--period`, `--since`/`--until`, `--sort cost|tokens|calls`, `--limit 1..100`, `--format term|md|json`, `--anonymize`, `--demo`).
- **`tokens mcp` v3.2 (`#147`, `#158`, `#162`, `#173`, `#175`).** Strictly read-only, zero-network, zero-cache-write stdio MCP server exposing **9 read-only tools** (adding `tokens_budget_status`, `tokens_period_diff`, `tokens_compare_models`, `tokens_cost_audit`, and `tokens_project_breakdown` defaulting to `anonymize=True`), **7 `tokens://*` Resources** (including `tokens://summary/month`, `tokens://projects/top`, and `user_overrides_count` on `tokens://pricing/health`), **4 bilingual Prompts** (including `project-spend-breakdown`), and full 8-source (`qwen` + `pi`) coverage.
- **Cross-audit hardening (`#167`).** Zero `innerHTML` in `examples/week-lab.html`, Windows `cp1252` fallback in `watch`/`audit`, strict ASCII numeric/timezone validation, `${HOME:-}` safe scripts, and high-contrast waterline badge backing.
- **Expanded Cline-family auto-discovery: 15 roots (`#145`).** Adds **Kilo Code** (`kilocode.kilo-code`) and four VS Code forks (**VS Code Insiders**, **Cursor**, **Windsurf**, **VSCodium**) alongside VS Code, Cline, and Roo Code, keeping `api_req_started`-only isolation.
- **Adaptive GitHub README SVG heatmap (`tokens heatmap`, `#161`).** Zero-network contribution heatmap (`4–52` weeks, `auto`/`light`/`dark`/`glass` themes, atomic SVG or schema-1 JSON) designed for GitHub profile and repo READMEs.
- **Local Shields.io-style SVG badges (`tokens badge`, `#144`).** Generate zero-network `flat` or `pill` SVG badges across `tokens`, `cost`, `cache`, and `streak`, with honest `unpriced` handling.
- **Privacy-safe coding recap (`tokens wrapped`, `#149`).** `week`, `month`, `year`, and `all` recaps in terminal tables, GFM Markdown, `1200×630` Bento SVG, and stable JSON—never reading prompts, repo names, paths, or session IDs.
- **Live terminal watcher (`tokens watch`, `#157`).** Local TUI polling `/api/line` on loopback `tokens serve` (`--port`, `--interval`, `--once`, `--demo`, `--lang`).
- **Spend & cache change audit (`tokens audit`, `#158`).** Explains period-over-period cost shifts using the same windows as `tokens diff`, backed by `audit_core.py` and MCP `tokens_cost_audit` (default `anonymize=True`).
- **Offline model cost simulator (`tokens compare`, `#155`).** Replays exact local `input` / `output` / `cache_read` / `cache_write` / `reasoning` workloads across candidate models with honest `partial` flags when rate slots are missing.
- **CI / cron / pre-push budget gate (`tokens budget check`, `#164`).** Read-only exit-code gate (`11` over, `10` warn, `2` unconfigured unless `--allow-unconfigured`) with ephemeral `--monthly`/`--daily`/`--warn` overrides and `--format term|json|github-summary`.
- **12 reversible integrations (`tokens setup`, `#148`, `#159`, `#165`).** Adds `mcp-claude`, `mcp-cursor`, `mcp-codex`, `mcp-gemini`, `mcp-windsurf`, `swiftbar`, `raycast`, `sketchybar`, and `waybar` alongside `claude-statusline`, `starship`, and `tmux`—all with `--dry-run`, `--uninstall`, `0600` backups, and conflict guards.
- **Ecosystem health checks in `tokens doctor` (`#152`, `#173`), shell tab completion (`tokens completion`, `#154`), multi-format export (`tokens export --format csv|json|jsonl|md`, `#156`), and offline Homebrew formula generator (`scripts/build_homebrew_formula.py`, `#146`).**

## What's New

### Apple Liquid Glass Dashboard (`#150`, `#151`, `#166`)

- **Phase 1 (`#150`):**
  - **Floating Liquid Glass Dock (`#bento-glass-dock`):** Compact bottom-center pill dock appearing after scrolling past `140px` on the Bento overview (auto-hidden in Deep Analysis and modals). Shows active range spend/tokens, a valid micro quota pill, quick range pills (`7d`/`30d`/`All` in EN; `7天`/`30天`/`全部` in ZH), `⌘K`, and Share. Compacts cleanly at `≤520px`.
  - **`⌘K` / `Ctrl+K` Command Palette (`#tk-cmdk-modal`):** Fuzzy search across ranges, theme, language, 2× PNG Share Card, Set Prices, public price fetch (live mode only), `tokens mcp` JSON config copy, Token Mountain toggle, Deep Analysis, tool filters, and model price lookup (pre-fills the Set Prices search box). Full keyboard navigation (`↑`/`↓`/`Enter`/`Esc`), focus trap, and focus restoration.
  - **Rolling KPI & Active-Sync Border Beam:** Smooth `220ms` `tabular-nums` vertical roll on Total Tokens and a subtle hero border beam displayed only during public price fetches or live `syncing` / `scanning` / `prepare` states.
  - **3-Skin Holographic 3D Tilt 2× Retina Share Card:** `Glass` (default), `Titanium`, and `Ink` skins in Dark and Light modes inside `#bento-share-modal`, exporting `1200×630` logical (`2400×1260` px) PNGs with zero paths, prompts, or session IDs. Pointer tilt (`±5°`) and specular sheen are disabled on Ink and under `prefers-reduced-motion`.
- **Phase 2 (`#151`):** Apple Watch-grade luminous quota rings (cool blue healthy, warm amber `≥80%`, never on expired gray rings or empty tracks), ultra-subtle pointer-tracked `1px` specular card border sheen (disabled on touch and reduced motion), and sibling tool focus dimming.
- **Phase 3 (`#166`):**
  - **Read-only Daily Budget Waterline (`#bento-budget-waterline`):** Overlays your configured daily USD budget target on the daily spend trend chart using a strictly numeric `budget_targets` whitelist (`monthly_usd`, `daily_usd`, `warn_percent`—never `config_path` or `updated_at`). Switches to a capped top-edge pill (`.is-capped`) when `daily_usd > 3× peak` so bars stay readable; flags over-target peaks in warning tone.
  - **Glass Dock Budget Pill (`#dock-budget-pill`):** Shows live monthly/daily budget utilization inside the floating dock with warn/over tones and jump-to-hero click action.
  - **Honest scope:** Forced to `None` in `demo` and `anonymize` modes, and honestly hidden when viewing non-USD currencies (since no automatic FX conversion is performed).
- **Accessibility fallbacks:** Full `prefers-reduced-motion` and `prefers-reduced-transparency` / `forced-colors` fallbacks (opaque solid surfaces without `backdrop-filter`).

### BigInt Model Rate Replay & Week Lab (`#160`)

- **`replay.js` (`globalThis.TokensReplay = { render, calculate }`):** Side-effect-free classic IIFE loaded after `cost_core.js`. Uses pure `BigInt` arithmetic (`denominator 10^12`, rate scale `10^6`)—zero floats, zero network, zero `innerHTML`, zero persistent storage, zero `eval`.
- **Dashboard panel (`#bento-replay-panel`):** Interactive `"What would another model cost?"` disclosure right inside the Bento overview allowing users to compare their current token mix across candidate models without leaving the page.
- **Standalone example (`examples/week-lab.html`):** Self-contained Chinese weekly spend & model replay lab demonstrating local BigInt cost comparison UI patterns.

### 7th & 8th Sources: `pi` (`#163`) & `qwen` (`#169`)

- **`pi` (`pi-coding-agent`, `#163`):** Auto-discovers `~/.pi/agent/sessions/**/*.jsonl` (or `$PI_CODING_AGENT_DIR/sessions` and `$PI_CODING_AGENT_DIR`) under `--source auto`, extracting `input`, `output`, `cache_read`, and `cache_write` with schema-1 billing evidence.
- **`qwen` (`QwenLM/qwen-code`, `#169`):** Auto-discovers `~/.qwen/tmp/**/chats/session-*.json` and `usage/token-usage-*.jsonl` (override via `$TOKENS_QWEN_DIR` or `$QWEN_HOME`), deduplicating records and preserving schema-1 billing evidence.
- **Strict privacy:** Prompt/assistant content, thinking blocks, tool calls, tool outputs, and `cwd` are never read, copied, or stored. `tokens quota` reports no local quota signal for `pi` or `qwen`.

### Local Pricing Overrides & Live Cost Modal Sync (`#168`, `#171`, `#174`)

- **CLI (`tokens pricing override set|list|remove|clear`, `#168`):** Pure-offline management of local per-1M USD custom or `--free` (`$0/$0`) rates in `pricing-overrides-v1.json` (mode `0600`, atomic writes).
- **Dashboard pure-BigInt parity (`#171`):** Strictly follows `manual > user_override > built-in COST_REFERENCE > public catalog` with restrained `Override` / `本地覆写` badges and zero leakage into `demo` or `anonymize`.
- **Live Cost Modal CLI sync (`#174`):** Inside non-anonymized live `tokens serve`, `#cost-modal` adds one-click `Mark $0 (Free)`, `Save to CLI`, and `Remove CLI override` actions backed by loopback-only `POST /api/pricing/overrides` (`X-Tokens-Request: 1`, `Sec-Fetch-Site` + loopback `Host`/`Origin` guards, `403` under `--anonymize`, `413` above `4096` bytes, immediate in-memory `/api/snapshot` refresh without full disk rescan).

### Fast Project Spend Leaderboard (`tokens projects`, `#172`)

- Groups spend, tokens, calls, cache read share, top tool, and top model by project directory basename without spawning `git` (`--period {day,week,month,all}`, `--since`/`--until`, `--sort {cost,tokens,calls}`, `--limit 1..100`, `--format {term,md,json}`, `--anonymize`, `--demo`, `--source`, `--timezone`, `--lang`).

### Expanded Cline-Family Discovery (15 Roots, `#145`)

- **3 extensions × 5 editors:** Cline (`saoudrizwan.claude-dev`), Roo Code (`rooveterinaryinc.roo-cline`), and **Kilo Code** (`kilocode.kilo-code`) across **VS Code**, **VS Code Insiders**, **Cursor**, **Windsurf**, and **VSCodium**.
- Cross-platform path resolution with `os.path.realpath` deduplication; `TOKENS_CLINE_DIR` overrides all 15 defaults. Reads `say == "api_req_started"` metadata only.

### Adaptive SVG Heatmap (`tokens heatmap`, `#161`)

- **Pure-stdlib, zero-network SVG contribution heatmap** for GitHub profile and project READMEs:
  - `--weeks 4..52` (default `20`), `--theme {auto,light,dark,glass}` (default `auto`, adapts automatically to GitHub light/dark mode via `prefers-color-scheme`)
  - `--source SOURCE` (repeatable), `--timezone ZONE`, `--lang {en,zh}`, `--output PATH` (atomic write, or `-` for stdout), `--json` (schema 1), `--demo`, `--no-cache`.
- Omits prompts, repo names, paths, and session IDs.

### SVG Badges (`tokens badge`, `#144`)

- `--metric {tokens,cost,cache,streak}` (default `tokens`), `--period {day,week,month,all}` (default `month`), `--style {flat,pill}`, `--theme {dark,light}`, `--label TEXT` (XML-escaped with ASCII/CJK width estimation), `--source`, `--demo`, `--output PATH`, `--json`, `--lang`, `--timezone`, `--no-cache`.
- Displays `unpriced` / `待定价` when requests exist with zero priced tokens (`$0.00` only when zero requests). Windows `cp1252`-safe stdio.

### Privacy-Safe Coding Recap (`tokens wrapped`, `#149`)

- `--period {week,month,year,all}` (default `year`), `--format {term,md,svg,json}`, `--theme {dark,light}`, `--source`, `--demo`, `--anonymize`, `--output PATH`, `--lang`, `--timezone`, `--no-cache`.
- Terminal recap card (East Asian display-width aligned, ASCII fallback for `cp1252`), escaped GFM Markdown, `1200×630` 4-card Bento SVG (zero external fonts/URLs/`<script>`/`<image>`/blur filters), and stable JSON (`schema: 1`). Never emits prompts, repo names, paths, or session IDs.

### Live Terminal Watcher (`tokens watch`, `#157`)

- Polls `/api/line` on your loopback `tokens serve` instance (`--port`, default `8765`; `--interval`, default `3`s; `--once` single-frame exit; `--demo` completely offline synthetic mode; `--lang {en,zh}`).

### Spend & Cache Audit (`tokens audit`, `#158`)

- Reuses the same window comparison logic as `tokens diff` (`--period {day,week,month}`, `--source`, `--timezone`, `--demo`, `--json`, `--anonymize`, `--lang {en,zh}`) to highlight drivers behind spend and cache-use changes.
- Exposed over MCP via `tokens_cost_audit` with `anonymize=True` by default.

### Offline Model Cost Simulator (`tokens compare`, `#155`)

- Replays exact local `input`, `output`, `cache_read`, `cache_write`, and `reasoning` workloads across candidate models offline (`--period {day,week,month,all}`, repeatable `--models M1,M2,...`, `--source`, `--format {term,md,json}`, `--demo`, `--lang`, `--timezone`, `--no-cache`).
- Missing vendor rate slots mark `complete: false` and show `partial (...)` / `部分估算（...）` rather than assuming `$0`.

### CI / Pre-Push Budget Gate (`tokens budget check`, `#164`)

- Strictly read-only spend-limit evaluator returning deterministic exit codes: `0` ok, `10` warn (`--fail-on warn`), `11` over (default `--fail-on over`), `2` unconfigured (unless `--allow-unconfigured`).
- Supports ephemeral `--monthly USD`, `--daily USD`, `--warn PCT` (never saved to disk), `--format {term,json,github-summary}`, `--json`, `--demo`, `--source`, `--timezone`, and `--lang {en,zh}`.

### Local MCP Server v3.2 (`#147`, `#158`, `#162`, `#173`, `#175`)

- **9 strictly read-only, zero-network, zero-cache-write tools:**
  1. `tokens_usage_summary`
  2. `tokens_daily_usage`
  3. `tokens_quota_status`
  4. `tokens_pricing_status`
  5. `tokens_budget_status` (`timezone?`, `source?`; strips `config_path`)
  6. `tokens_period_diff` (`period?`, `source?`, `timezone?`, `anonymize?`)
  7. `tokens_compare_models` (offline workload cost simulation)
  8. `tokens_cost_audit` (period spend/cache audit; defaults to `anonymize=True`)
  9. `tokens_project_breakdown` (fast offline project spend leaderboard, zero `git` subprocesses; defaults to `anonymize=True`)
- **7 `tokens://*` Resources:** `tokens://summary/today`, `tokens://summary/week`, `tokens://summary/month`, `tokens://budget/status`, `tokens://models/top`, `tokens://pricing/health` (includes `user_overrides_count`), `tokens://projects/top` (`anonymize=True`).
- **4 bilingual Prompts:** `weekly-spend-review`, `model-switch-advisor`, `budget-health-check`, `project-spend-breakdown`.
- All `source` descriptions include all 8 sources (including `pi` and `qwen`).

### 12 Reversible Integrations (`tokens setup`, `#148`, `#159`, `#165`)

- **Status bars & menus:** `claude-statusline`, `starship`, `tmux`, **`swiftbar`** (`tokens.5m.sh`, `TOKENS_SWIFTBAR_DIR`), **`raycast`** (`tokens-summary.sh`, `TOKENS_RAYCAST_DIR`), **`sketchybar`** (`tokens.sh`, `TOKENS_SKETCHYBAR_DIR`), **`waybar`** (`tokens-waybar.sh`, `TOKENS_WAYBAR_DIR`).
- **Read-only MCP registrations:** **`mcp-claude`** (`TOKENS_CLAUDE_MCP_CONFIG` / `CLAUDE_CONFIG_DIR`), **`mcp-cursor`** (`TOKENS_CURSOR_MCP_CONFIG`), **`mcp-codex`** (`TOKENS_CODEX_CONFIG` / `CODEX_HOME`), **`mcp-gemini`** (`TOKENS_GEMINI_SETTINGS`), **`mcp-windsurf`** (`TOKENS_WINDSURF_MCP_CONFIG`).
- Shared safety model: `--dry-run`, `--uninstall`, `--force`, `--print`, `--json`, `--lang {en,zh}`, `0600` timestamped backups, atomic writes, sibling-key preservation, conflict guards, and secret-safe `--dry-run` diffs.

### Doctor Checks, Completions, Multi-Format Export & Homebrew (`#146`, `#152`, `#154`, `#156`)

- **`tokens doctor` (`#152`):** Read-only additive checks for `budget`, `mcp_integrations`, and `cline_editors` counts—zero raw paths, sibling server names, or secrets.
- **`tokens completion {bash,zsh,fish}` (`#154`):** Zero-dependency completion scripts covering all 29 top-level commands, nested sub-actions, flags, and choice values (including `pi`, `qwen`, `projects`, `pricing override`, and `export --format`).
- **`tokens export --format {csv,json,jsonl,md}` (`#156`):** Structured JSON envelopes and escaped GFM Markdown tables (`sessions` omits `project_path`) alongside RFC 4180 CSV and zero-BOM JSONL (`--csv`/`--jsonl` remain compatible; mixing with `--format` exits `2`).
- **`scripts/build_homebrew_formula.py` (`#146`):** Stdlib-only offline generator and `--check` validator for `class AiCliTokens < Formula` with `Language::Python::Virtualenv` and balanced Ruby block checks.

## Upgrade Notes

- **No breaking CLI flags or cache-version bumps** across `#144`–`#175`; existing `v0.5.0` MCP tool names and `export --csv`/`--jsonl` remain backward-compatible.
- **Restart `tokens serve`** after upgrading to load Liquid Glass Phases 1–3, `replay.js`, `budget_targets` waterline support, loopback `POST /api/pricing/overrides` Cost Modal CLI sync, and expanded source discovery (`pi`, `qwen` + 15 Cline-family roots).
- **New optional environment variables:** `PI_CODING_AGENT_DIR`, `TOKENS_QWEN_DIR`, `QWEN_HOME`, `TOKENS_CLINE_DIR` (all 15 roots), `TOKENS_CLAUDE_MCP_CONFIG`, `TOKENS_CURSOR_MCP_CONFIG`, `TOKENS_CODEX_CONFIG`, `TOKENS_GEMINI_SETTINGS`, `TOKENS_WINDSURF_MCP_CONFIG`, `TOKENS_SWIFTBAR_DIR`, `TOKENS_RAYCAST_DIR`, `TOKENS_SKETCHYBAR_DIR`, `TOKENS_WAYBAR_DIR`.
- **Version metadata:** `pyproject.toml` remains at `0.5.0` on the pre-release integration branch until the final `v0.6.0` release cut.

## Known Limitations

- **`pi`, `qwen`, Kilo Code, Cline & Roo Code quota and `cwd`:** None of these persist local subscription quota snapshots; `tokens quota` reports no local signal, and `pi` / `qwen` never store `cwd`.
- **Daily budget waterline FX:** Non-USD currency views honestly hide the USD budget waterline and dock budget pill rather than guessing exchange rates.
- **`tokens mcp` remains strictly read-only:** Cannot refresh pricing catalogs, invoke `agy usage`, or write reader caches (`use_cache=False`).
- **Reference prices are non-binding estimates:** `tokens badge`, `tokens wrapped`, `tokens compare`, `tokens audit`, and `tokens budget check` keep unpriced models explicitly unpriced rather than assuming `$0.00`.
- **Homebrew formula script is offline-only:** Requires a local `--sdist` archive or explicit `--sha256` digest with zero network downloads.
