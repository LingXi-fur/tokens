# tokens 0.5.0 Release Notes (Draft)

> Target release: `v0.5.0`. `tokens` 0.5.0 expands local auto-discovery to **6 AI coding tools** (adding **Cline & Roo Code**), ships a zero-dependency read-only **MCP server** (`tokens mcp`), adds offline **budgets** (`tokens budget`), **period-over-period diffs** (`tokens diff`), reversible **Starship & tmux setup**, one-click **2× Retina PNG share cards**, **Pricing Catalog v2** with offline search, and an automated **`docs/pricing.json` validator and weekly refresh workflow**.

Compare spend, budgets, quotas, and outcomes across six local tools—or let your AI coding assistant query aggregated stats over stdio MCP without ever touching conversation text. Logs stay on your machine.

> **Carries forward all `v0.4.2` fixes** (daily average line & peak day jump, selected-day tool breakdown, reported-only quota rings with weekly-only single ring & hidden empty cards, Antigravity `agy usage` structured groups, unmatched-model filter & reasons, and scoped OpenCode Zen / Gemini alias reference pricing).

## Highlights

- **6th auto-discovered source: Cline & Roo Code (`cline`).** Tracks VS Code Cline (`saoudrizwan.claude-dev`) and Roo Code (`rooveterinaryinc.roo-cline`) `ui_messages.json` logs (override with `TOKENS_CLINE_DIR`) with strict privacy isolation: only `type == "say"`, `say == "api_req_started"` token/model metadata is parsed; `request` text and `api_conversation_history.json` are never opened.
- **Zero-dependency local read-only MCP server (`tokens mcp`).** JSON-RPC 2.0 over stdio (supporting both NDJSON and `Content-Length` framing) with `--print-config --client claude|cursor|generic`. Exposes four privacy-safe tools (`tokens_usage_summary`, `tokens_daily_usage`, `tokens_quota_status`, `tokens_pricing_status`) with zero network calls, zero cache writes, and zero conversation or local-path leakage.
- **Offline spend budgets (`tokens budget`) + `{budget}` status-line token.** Manage monthly/daily USD budgets and warning thresholds in private `budget-v1.json` (`0600`), track daily burn-rate and projected month-end spend, keep unpriced tokens explicitly separated, and surface `{budget}` directly in `/api/line` and `tokens line --format`.
- **Period-over-period comparison (`tokens diff`).** Compare equal-length local windows (`--period day|week|month`) for spend, tokens, cache hit rate, and unpriced usage across tools and top model movers—in terminal tables, GFM `--markdown`, or stable `--json` (with `--anonymize`, `--source`, `--lang`, and `--timezone`).
- **One-command ecosystem setup (`tokens setup starship | tmux`).** Safely add, preview (`--dry-run` / `--print`), or uninstall (`--uninstall`) delimited `tokens-managed` prompt and status-bar blocks with `0600` timestamped backups, byte-for-byte/CRLF preservation outside markers, conflict guards (`--force`), and validated `--command` escaping.
- **One-click anonymized 2× Retina PNG share card.** Export or copy a crisp `1200×630` logical (`2400×1260` px) dark/light Canvas 2D share card right inside the Bento dashboard—purely aggregated, zero paths/sessions/message text, with a `Synthetic demo` badge in demo mode.
- **Pricing Catalog v2 & automated weekly validation.** First-party vendor-prefix bare-name matching for LiteLLM catalogs, offline `tokens pricing search`, read-only `pricing_catalog` cache status in `tokens doctor`, plus `scripts/sync_pricing_catalog.py` and `.github/workflows/refresh-pricing.yml` for strict offline validation and weekly PR-only catalog refreshes.

## What's New

### New Local Usage Source (`#136`)

- **Cline & Roo Code (`--source cline`, included in `--source auto`):** Platform-aware discovery across macOS (`~/Library/Application Support/Code/User/globalStorage/.../tasks`), Linux (`${XDG_CONFIG_HOME:-~/.config}/Code/User/globalStorage/.../tasks`), and Windows (`%APPDATA%/Code/User/globalStorage/.../tasks`). Supports single or `os.pathsep`-separated overrides via `TOKENS_CLINE_DIR` and deduplicates resolved paths.
- **Accounting & honesty:** `input = tokensIn`, `output = tokensOut`, `cache_read = cacheReads`, `cache_write = cacheWrites`, `total = input + output + cache_read + cache_write`; `cwd` is left empty (never guessed); `tokens quota` reports `no_local_quota_signal` because Cline and Roo Code store no quota snapshots locally.
- **Privacy canary coverage:** `tests/test_privacy_canary.py` plants canaries in `request`, `say:"text"`, and `api_conversation_history.json` and verifies zero leakage across caches, reports, JSON outputs, `/api/line`, and CSV exports.

### Local MCP Server (`#138`)

- **`tokens mcp`:** Stdlib-only, lazy-loaded stdio server supporting `initialize`, `notifications/initialized`, `ping`, `tools/list`, and `tools/call` with full JSON-RPC error codes (`-32700` to `-32603`) and tool-level `isError: true`.
- **`tokens mcp --print-config [--client claude|cursor|generic] [--lang en|zh]`:** Prints a ready-to-paste `mcpServers` JSON snippet without writing files or importing heavy reader/quota modules.
- **Four read-only tools:**
  - `tokens_usage_summary` (`period`: `day|week|month|all`, optional `source`, `anonymize`)
  - `tokens_daily_usage` (`days`: `1..90`, optional `source`)
  - `tokens_quota_status` (local cached quota files only; never probes CLIs or scans raw logs)
  - `tokens_pricing_status` (local catalog metadata only; local file path omitted)

### Budgets & Period Diffs (`#137`, `#141`)

- **`tokens budget status | set | clear`:** Private atomic config at `config.CACHE_DIR / "budget-v1.json"` (`0600`). `set` accepts `--monthly USD`, `--daily USD`, and `--warn-pct PCT` (`1..100`, default `80`) with partial-update preservation and single-line localized exit-2 validation errors. `status` reports spent, limit, percent used, ASCII progress bar, burn rate, month-end projection, days left, `warn`, and `unpriced_tokens`.
- **`{budget}` in `tokens line` & `/api/line`:** Computes monthly spend in the same single pass over `payload["cost"]["rows"]` (zero extra log scans), returning `""` when unconfigured and `⚠`-prefixed output once `warn_percent` is reached.
- **`tokens diff`:** Compares `day` (today vs yesterday), `week` (last 7 local days vs prior 7), or `month` (last 30 local days vs prior 30) across `total_tokens`, `input_tokens`, `output_tokens`, `cache_read_tokens`, `cache_write_tokens`, `reasoning_tokens`, `requests`, `cost_usd`, `unpriced_tokens`, and `cache_hit_rate`, with per-source and top-10 model mover tables. Supports `--period day|week|month`, `--source`, `--markdown`, `--json` (`tests/fixtures/json_contracts/diff.json`), `--anonymize`, `--lang en|zh`, `--timezone`, and `--no-cache`.

### Terminal & Dashboard Integrations (`#134`, `#139`)

- **Bento 2× Retina PNG Share Card (`#134`):** Hero action opens a bilingual modal with dark/light theme switching, PNG download (`tokens-card-<range>.png`), and clipboard copy with graceful fallback. Built from `currentAgg` only—no project names, repo paths, `cwd`, session IDs, or titles ever enter the canvas.
- **`tokens setup starship` & `tokens setup tmux` (`#139`):** Manages `# >>> tokens-managed starship|tmux >>>` blocks inside `~/.config/starship.toml` (`STARSHIP_CONFIG`) and `~/.config/tmux/tmux.conf` / `~/.tmux.conf` (`TOKENS_TMUX_CONF`). Refuses unmanaged conflicts without `--force`, protects against corrupt/half markers, and validates `--command` against shell/format injection and control characters.

### Pricing Catalog v2 & Automated Refresh (`#135`, `#140`, `#142`)

- **First-party vendor bare-name matching (`#135`, `#142`):** `parse_litellm_catalog()` and `outcomes._reference_rates()` index first-party prefixes (`anthropic/`, `openai/`, `gemini/`, `google/`, `deepseek/`, `moonshot/`, `zai/`, `zhipu/`, `stepfun/`) by bare name, plus lower-priority `vertex_ai/gemini-*` and `vertex_ai/claude-*` fallbacks (`#142`), without overriding official rates or indexing reseller/regional prefixes (`bedrock/`, `azure/`, `together_ai/`, `vertex_ai/mistral-*`, `vertex_ai/us/gemini-*`).
- **Parallel refresh & clearer unmatched-model UX (`#142`):** Fetches `official` and `litellm` in parallel with sanitized error codes (`timeout`, `network_error`, `http_NNN`, `invalid_json`), raises the live snapshot refresh timeout from 10s to 20s, and clarifies dashboard status text when remaining models are not yet in public catalogs.
- **`tokens pricing search <query> [--limit N] [--json] [--lang en|zh]`:** Searches bundled official reference rates and local catalog cache completely offline.
- **`tokens doctor` catalog status:** Adds read-only `pricing_catalog` (`cached`, `updated_at`, `total_count`, `sources`) to terminal output (en/zh) and `--json`, plus a helpful hint when unpriced models appear without a local catalog cache.
- **`scripts/sync_pricing_catalog.py` & `.github/workflows/refresh-pricing.yml` (`#140`):** Stdlib-only offline `--check` validator matching `docs/pricing.json` schema (`schema: 1`, 5-slot decimal-string rates, zero `NaN`/`Infinity`/duplicates/local paths), `--sync-from` / `--fetch` LiteLLM sync (`--add-missing-only` default, `--update-existing` opt-in, idempotent `date`, `--dry-run` default), and a weekly PR-only GitHub Actions workflow (`bot/pricing-catalog-refresh`, never pushes `main`).

## Carried Forward from `v0.4.1`

- Failed local snapshot reads after a price update now preserve previously visible data, retry reads locally without triggering another network fetch, and clear the warning after a fresh background snapshot.
- Price editor scrolling improvements on narrow and short screens; restore prompts distinguish public catalog prices from official references; offline snapshots leave live sync preferences unchanged.
- Demo and static dashboards respect the selected language, synthetic usage cards are labeled, and tool shares use consistent rounding.
- Bilingual first-run GitHub issue form for reporting install, demo, and discovery issues without attaching logs.

## Upgrade Notes

- **No reader cache version bump:** `CACHE_VERSION` remains `30` (Cline is a new source with no stale entries), so existing caches do not need a forced rebuild.
- **Restart `tokens serve`:** Running services keep old code; restart after upgrading to pick up `/api/line` `budget` support and Cline auto-discovery.
- **New optional environment variables:** `TOKENS_CLINE_DIR`, `STARSHIP_CONFIG`, `TOKENS_TMUX_CONF`.
- **Optional config files:** `budget-v1.json` (`0600`) lives in the platform user cache directory alongside existing caches and is created only when you run `tokens budget set`.

## Known Limitations

- **Cline / Roo Code quota & cwd:** Neither Cline nor Roo Code persists subscription quota snapshots locally or guarantees an inline `cwd`; `tokens quota` reports `no_local_quota_signal` and `cwd` stays empty.
- **`tokens mcp` is read-only by design:** It cannot refresh pricing catalogs, run `agy usage`, or write reader caches (`use_cache=False`).
- **`tokens setup` targets POSIX shell syntax** (`sh -c`) for Starship; Windows users can pass `--command` or use `tokens setup claude-statusline`.
- **Automated `docs/pricing.json` updates remain PR-reviewed** so `COST_REFERENCE` in `cost_core.js` stays synchronized with `docs/pricing.json`.
- **Unverified model rates stay unpriced:** Reference prices remain estimates, not provider invoices.
