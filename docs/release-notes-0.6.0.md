# tokens 0.6.0 Release Notes (Draft)

> **Draft notice:** Target release `v0.6.0`. This document tracks changes integrated on `helium/v051-next` (`#144`–`#156`), and may be revised before the final `v0.6.0` tag.

`tokens` 0.6.0 focuses on **shareable privacy-safe visuals**, **broader editor and MCP integrations**, **packaging readiness**, and a **restrained Apple Liquid Glass UI** for the Bento dashboard—while keeping all log scanning strictly local and zero-network.

> **Builds on `v0.5.0`:** Retains all `v0.5.0` capabilities (Cline/Roo Code source, zero-dependency `tokens mcp` stdio server, offline `tokens budget`, `tokens diff`, Starship/tmux setup, 2× Retina PNG share card, Pricing Catalog v2, and weekly PR-only catalog validation).

## Highlights

- **Local Shields.io-style SVG badges (`tokens badge`).** Generate zero-network, privacy-safe `flat` or `pill` SVG badges (and `--json` metadata) for GitHub profile and project READMEs across `tokens`, `cost`, `cache`, and `streak`, with honest `unpriced` handling (`#144`).
- **Expanded Cline-family auto-discovery (15 roots).** Adds **Kilo Code** (`kilocode.kilo-code`) and four VS Code forks (**VS Code Insiders**, **Cursor**, **Windsurf**, **VSCodium**) alongside VS Code, Cline, and Roo Code—keeping strict `api_req_started`-only privacy isolation (`#145`).
- **Offline Homebrew formula generator (`scripts/build_homebrew_formula.py`).** Stdlib-only generator and `--check` validator for reproducible `ai-cli-tokens` Homebrew formulas (`#146`).
- **`tokens mcp` v2 (6 strictly read-only tools).** Expands the stdio MCP server with `tokens_budget_status` and `tokens_period_diff`, zero cache writes, hidden `config_path`, and `anonymize` model pseudonymization (`#147`).
- **Reversible MCP registration (`tokens setup mcp-claude | mcp-cursor`).** Safely adds or removes `mcpServers.tokens` in Claude Code and Cursor configs with `0600` timestamped backups, sibling-server preservation, conflict guards, and secret-safe `--dry-run` diffs (`#148`).
- **Local privacy-safe coding recap (`tokens wrapped`).** Renders period recaps (`week`, `month`, `year`, `all`) in terminal tables, GFM Markdown, `1200×630` Bento SVG, and stable JSON—never reading prompts, repo names, paths, or session IDs (`#149`).
- **Restrained Apple Liquid Glass dashboard UI (`#150` + `#151`).** Floating Liquid Glass Dock, `⌘K` / `Ctrl+K` Command Palette, rolling KPI & active-sync border beam, 3-skin 3D tilt 2× Retina PNG share card (`Glass`, `Titanium`, `Ink`), plus Phase 2 optical refinements (`#151`: luminous quota rings, pointer specular edge glow, and tool focus dimming), with full reduced-motion and reduced-transparency fallbacks.
- **Ecosystem health checks in `tokens doctor` (`#152`).** Read-only, zero-secret checks for local budget configuration, Claude Code / Cursor MCP registration status, and Cline-family multi-editor root counts.
- **Shell tab completion (`tokens completion bash|zsh|fish`, `#154`).** Zero-dependency completion scripts emitted directly to stdout covering all top-level commands, nested sub-actions, flags, and choice values.
- **Offline model cost simulator (`tokens compare`, `#155`).** Replays exact local `input` / `output` / `cache_read` / `cache_write` / `reasoning` token workloads across candidate models using official reference rates plus cached catalog fallback, with honest `partial` coverage flags.
- **Expanded data exports (`tokens export --format csv|json|jsonl|md`, `#156`).** Adds structured JSON envelopes and escaped GFM Markdown tables alongside RFC 4180 CSV and zero-BOM JSON Lines (keeping `--csv` / `--jsonl` aliases).

## What's New

### SVG Badges (`#144`)

- **`tokens badge`:** Pure-stdlib, zero-network SVG generator supporting:
  - `--metric {tokens,cost,cache,streak}` (default `tokens`)
  - `--period {day,week,month,all}` (default `month`)
  - `--style {flat,pill}` (`flat` with `rx=4` default, `pill` with `rx=10`)
  - `--theme {dark,light}` (default `dark`)
  - `--label TEXT` (XML-escaped with ASCII and CJK width estimation)
  - `--source SOURCE` (repeatable), `--demo` (deterministic, skips log scanning), `--output PATH` (atomic write, or `-` for stdout), `--json` (metadata schema), `--lang {en,zh}`, `--timezone ZONE`, `--no-cache`.
- **Honest pricing & Windows safety:** Displays `unpriced` / `待定价` when requests exist with zero priced tokens (shows `$0.00` only when there are zero requests). Reconfigures non-UTF-8 stdio streams for Windows `cp1252` environments.

### Kilo Code & VS Code Fork Auto-Discovery (`#145`)

- **3 extensions × 5 editors (15 candidate task roots):**
  - Extensions (`CLINE_EXTENSION_IDS`): `saoudrizwan.claude-dev` (Cline), `rooveterinaryinc.roo-cline` (Roo Code), `kilocode.kilo-code` (Kilo Code).
  - Editors (`CLINE_EDITOR_DIRS`): `Code`, `Code - Insiders`, `Cursor`, `Windsurf`, `VSCodium`.
- **Cross-platform & deduplication:** Resolves macOS Application Support, Linux (`${XDG_CONFIG_HOME:-~/.config}`), and Windows (`%APPDATA%`) `User/globalStorage` paths. Uses `os.path.realpath` deduplication (case-insensitive on macOS and Windows, case-sensitive on Linux). Absent directories are skipped without calling `os.scandir`.
- **Unchanged privacy boundary & override:** Non-empty `TOKENS_CLINE_DIR` still overrides all 15 defaults. Only `type == "say"` / `say == "api_req_started"` metadata is parsed; `request` text and `api_conversation_history.json` are never opened.

### Offline Homebrew Formula Generator (`#146`)

- **`scripts/build_homebrew_formula.py`:** Stdlib-only, zero-network tool generating `class AiCliTokens < Formula` with `Language::Python::Virtualenv`, `depends_on "python@3.13"`, `virtualenv_install_with_resources`, and a `test do` version check.
- **Flags:** `--version X.Y.Z`, `--url HTTPS_URL` (no query/fragment), mutually exclusive `--sha256 HEX` (64-hex) or offline `--sdist PATH` (`.tar.gz`), `--output PATH` (atomic write or `-` for stdout), and `--check PATH` (offline validator checking class name, HTTPS URL/homepage, single 64-hex SHA256, `virtualenv_install_with_resources`, `test do`, balanced Ruby blocks, and zero embedded user-directory path literals).
- Emits concise single-line stderr errors with exit code `2` on validation failures; Windows `cp1252` safe.

### Local MCP Server v2 (`#147`)

- **6 strictly read-only, zero-network tools** (backward-compatible with all 4 `v0.5.0` tools: `tokens_usage_summary`, `tokens_daily_usage`, `tokens_quota_status`, `tokens_pricing_status`):
  - **`tokens_budget_status`** (`timezone?`, `source?`): Reuses `budget_cli` with `use_cache=False`, returns monthly/daily spend vs limits, burn rate, month-end projection, `unpriced_tokens`, and `source_filter`. Strips `config_path` so local filesystem paths are never returned.
  - **`tokens_period_diff`** (`period?: "day"|"week"|"month"`, `source?`, `timezone?`, `anonymize?: bool`): Reuses `diff_cli` with `use_cache=False`, caps top movers at 15 (`MAX_TOP_MODELS`), and pseudonymizes both `model` and `label` when `anonymize` is `true`.
- **Validation & Windows stdio:** Validates optional IANA `timezone` values (returning tool-level `isError: true` on invalid inputs) and reconfigures text stdio for UTF-8 under `PYTHONIOENCODING=cp1252` when running `--lang zh --help` or `--print-config`.

### One-Command MCP Registration (`#148`)

- **`tokens setup mcp-claude` & `tokens setup mcp-cursor`:**
  - `mcp-claude`: Honors `TOKENS_CLAUDE_MCP_CONFIG` first, then `CLAUDE_CONFIG_DIR/.claude.json`, defaulting to `~/.claude.json`.
  - `mcp-cursor`: Honors `TOKENS_CURSOR_MCP_CONFIG`, defaulting to `~/.cursor/mcp.json`.
- **Flags:** `--dry-run`, `--uninstall`, `--force`, `--print`, `--command CMD` (default `tokens`, validated against empty strings and control characters), `--json`, `--lang {en,zh}`.
- **Safety guarantees:** Preserves all unrelated top-level keys and sibling `mcpServers` entries; creates `0600` timestamped backups before modifying existing files; atomic writes keep POSIX permissions on existing files (`0600` for newly created files); idempotent reruns leave files untouched; refuses unmanaged `mcpServers.tokens` conflicts without `--force`; refuses corrupt JSON, non-object JSON/roots, non-object `mcpServers`, and invalid UTF-8. `--dry-run` diffs only `mcpServers.tokens` so sibling environment secrets never appear in output.

### Local Privacy-Safe Recap (`#149`)

- **`tokens wrapped`:**
  - `--period {week,month,year,all}` (default `year`)
  - `--format {term,md,svg,json}` (default `term`)
  - `--theme {dark,light}` (default `dark`, for SVG)
  - `--source SOURCE` (repeatable), `--demo` (deterministic synthetic seed, zero log reading), `--anonymize` (pseudonymizes `top_models`), `--output PATH` (atomic write or `-` for stdout), `--lang {en,zh}`, `--timezone ZONE`, `--no-cache`.
- **Four outputs:** Terminal recap card with East Asian display-width alignment and ASCII bar fallback for legacy `cp1252` consoles; GFM Markdown with escaped cells; `1200×630` 4-card Bento SVG (dark and soft-light themes, XML-escaped, zero external fonts/URLs, zero `<script>`/`<image>`/gradients/blur filters); and stable JSON (`schema: 1`).
- **Privacy & analytics:** Reports active days, current/longest streaks, peak day, busiest weekday, peak hour (records without timestamps never fabricate hour `0`), coding persona (`Early Bird` 05–11, `Daytime Builder` 12–17, `Evening Shipper` 18–22, `Night Owl` 23–04), top sources, and top models with alias-resolved pricing and honest `unpriced_tokens`. Never reads or emits prompts, repo/project names, working directories, file paths, or session IDs.

### Apple Liquid Glass Dashboard UI (`#150` + `#151`)

- **Floating Liquid Glass Dock (`#bento-glass-dock`, `#150`):** Compact bottom-center pill dock appearing after scrolling past `140px` on the Bento overview (auto-hidden inside Deep Analysis and modals). Displays active range spend/tokens, a valid micro quota pill (strictly following reported-only quota rules), quick range pills (`7d`/`30d`/`All` in EN; `7天`/`30天`/`全部` in ZH), `⌘K`, and Share. Compacts cleanly at `≤520px`.
- **`⌘K` / `Ctrl+K` Command Palette (`#tk-cmdk-modal`, `#150`):** Fuzzy search across ranges, theme, language, 2× PNG Share Card, Set Prices, public price fetch (live mode only), `tokens mcp` JSON config copy, Token Mountain toggle, Deep Analysis, tool filters, and model price lookup (pre-fills the Set Prices search box). Full keyboard navigation (`↑`/`↓`/`Enter`/`Esc`), focus trap, and focus restoration.
- **Rolling KPI & Active-Sync Border Beam (`#150`):** Smooth `220ms` `tabular-nums` vertical roll on Total Tokens and a subtle hero border beam displayed only during public price fetches or live `syncing` / `scanning` / `prepare` states.
- **3-Skin Holographic 3D Tilt 2× Retina Share Card (`#150`):** Adds `Glass` (default, backdrop-matched outer corners), `Titanium` (brushed metallic gradient + subtle grain), and `Ink` (high-contrast monochrome editorial) skins in both Dark and Light modes inside `#bento-share-modal`, exporting `1200×630` logical (`2400×1260` px) PNGs with zero paths/prompts/session IDs. Pointer tilt (up to `±5°`) and specular sheen are disabled on Ink and under `prefers-reduced-motion`.
- **Phase 2 optical polish (`#151`):** Apple Watch-grade luminous quota rings (subtle glow on active official rings only—cool blue healthy, warm amber `≥80%`, never on expired gray rings or empty tracks), ultra-subtle pointer-tracked `1px` specular card border sheen (disabled on touch/coarse pointers and reduced motion), and sibling tool focus dimming.
- **Zero-CDN & accessibility fallbacks:** Automatic fallbacks for `prefers-reduced-motion` (disables animations, tilt, sheen, and beam) and `prefers-reduced-transparency` / `forced-colors` (switches glass surfaces to solid opaque fills without `backdrop-filter`).

### Ecosystem Health Checks in `tokens doctor` (`#152`)

- **Strictly read-only, zero-network, zero-secret-leakage checks** extending `tokens doctor` and `tokens doctor --json` (additive keys only):
  - **`budget`:** Reads `budget-v1.json` read-only and reports configured limits (or invalid JSON state) with a localized EN/ZH summary line.
  - **`mcp_integrations`:** Checks Claude Code and Cursor MCP registration paths read-only and reports per-client status only (`configured`, `external`, `not_configured`, `invalid_json`)—never exposing sibling server names, `env` secrets, headers, or tokens.
  - **`cline_editors`:** Summarizes existing task root counts across the 5 supported editors × 3 extensions without leaking raw local home paths.

### Shell Tab Completion (`#154`)

- **`tokens completion {bash,zsh,fish}`:** Zero-dependency, zero-log-scan, zero-network generator printing idiomatic completion scripts directly to `stdout` (with localized `--lang {en,zh}` help and single-line exit-2 errors). Covers all top-level commands (including `compare`), nested verbs (`setup`, `pricing`, `budget`, `service`, `completion`), flags, and narrow per-command choice values (including `export --format csv|json|jsonl|md`).

### Offline Model Cost Simulator (`#155`)

- **`tokens compare`:** Replays exact local workload counts (`input`, `output`, `cache_read`, `cache_write`, `reasoning`) across candidate models strictly offline and read-only.
- **Flags:** `--period {day,week,month,all}` (default `week`), `--models M1,M2,...` (repeatable; defaults to a curated 9-model benchmark basket across Anthropic, OpenAI, Google, DeepSeek, and Z.AI), repeatable `--source SOURCE`, `--format {term,md,json}` (default `term`), `--demo` (deterministic sample workload, zero log scan), `--lang {en,zh}`, `--timezone ZONE`, `--no-cache`.
- **Pricing honesty:** Missing vendor rate slots for non-zero workload buckets set `complete: false`, list `missing_parts`, and display `partial (...)` / `部分估算（...）` rather than assuming `$0`. Unknown models report `known: false` and sort last.

### Multi-Format Export (`#156`)

- **`tokens export --format {csv,json,jsonl,md}`:** Extends `tokens export` with structured JSON envelopes (`json`: `schema`, `kind`, `columns`, `rows`) and localized escaped GFM Markdown tables (`md`: escapes pipes, backticks, backslashes, and line breaks; `sessions` omits `project_path`), while keeping RFC 4180 CSV (`csv`, default with UTF-8 BOM unless `--no-bom`) and zero-BOM JSON Lines (`jsonl`).
- **Legacy compatibility:** `--csv` and `--jsonl` remain supported; combining `--format` with `--csv` or `--jsonl` exits with status `2`.

## Upgrade Notes

- **No breaking CLI flags or cache-version bumps** across `#144`–`#156`; existing `v0.5.0` MCP tool names and `export --csv`/`--jsonl` flags remain backward-compatible.
- **Restart `tokens serve`** after upgrading so the live dashboard serves the updated Liquid Glass assets and expanded Cline-family discovery.
- **New optional environment variables:** `TOKENS_CLINE_DIR` (now overrides all 15 Cline-family roots), `TOKENS_CLAUDE_MCP_CONFIG`, `CLAUDE_CONFIG_DIR`, `TOKENS_CURSOR_MCP_CONFIG`.
- **Version metadata:** `pyproject.toml` remains at its pre-release version on the integration branch until the final `v0.6.0` release cut.

## Known Limitations

- **Kilo Code / Cline / Roo Code quota & `cwd`:** None of these extensions persist subscription quota snapshots locally or guarantee an inline `cwd`; `tokens quota` reports `no_local_quota_signal` and `cwd` remains empty.
- **`tokens mcp` remains read-only by design:** Cannot refresh pricing catalogs, invoke `agy usage`, or write reader caches (`use_cache=False`).
- **`tokens badge` and `tokens wrapped` reference prices are non-binding estimates:** Unpriced models remain explicitly unpriced rather than being guessed as `$0.00`.
- **Homebrew formula script is offline-only:** Generating a tap update requires passing a local `--sdist` archive or an explicit `--sha256` digest; it performs no network downloads.
