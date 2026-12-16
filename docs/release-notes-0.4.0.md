# tokens 0.4.0 Release Notes (draft)

> **Draft — not released.** This file is prepared from `CHANGELOG.md` `[Unreleased]` as of 2026-12-15. There is no release date, no tag, and the package version is still `0.3.0`. Items marked *pending #107* will be filled in after the dashboard rework is merged.

`tokens 0.4.0` brings your spend to where you already look: a one-line summary for your shell prompt, tmux, or Claude Code's status line, and quick commands for the costliest sessions (`tokens top`), a weekly summary (`tokens digest`), and spreadsheet-ready exports (`tokens export`). `tokens quota` now prefers each tool's own official quota signal instead of guessing, and `tokens doctor` tells you how much of your usage is priced, which projects it can be attributed to, and whether the Claude quota signal is wired up. The dashboard gains a credit tracker, a subscription payback calculator, a prompt-caching savings line, task cost from agent-taskboard, and a choice of which tools to show, and it opens noticeably faster on large histories. Everything still runs on your machine; `tokens` itself makes no network requests.

## Highlights

- **Your spend in one line, everywhere.** `tokens line` prints something like `$3.21 today · Claude 62% · ↑12%` for a shell prompt, tmux, or Claude Code's `statusLine`. In Claude Code, `tokens line --stdin-session` also shows the current session's spend.
- **Official quota numbers instead of estimates.** `tokens quota` uses Claude Code's own `rate_limits`, Codex snapshots, `agy usage`, and OpenCode limit-hit events when available, and says plainly when a tool has no local signal.
- **Four new everyday commands.** `tokens top` (today's costliest sessions), `tokens export` (CSV/JSONL without opening the dashboard), `tokens digest` (a paste-ready weekly summary), and `tokens service` (start `tokens serve` at login).
- **Know what isn't counted.** `tokens doctor` reports pricing coverage (which models are still unpriced and why) and project attribution coverage, and `tokens line` warns when a noticeable share of today's tokens has no price.
- **Money-tracking in the dashboard.** Track prepaid or promotional credits with a run-out forecast, see whether a subscription is paying for itself, see roughly what prompt caching saved, and see what each agent-taskboard task cost.
- **Faster on big histories.** With a warm cache, `tokens outcomes` drops from about 21 s to 4 s and `tokens dashboard` from about 23 s to 5 s; at 10× data the dashboard becomes interactive about 61% sooner.
- **Dashboard rework** — *pending #107; to be written after it is merged.*

## New Commands

- **`tokens line`:** one line for shell prompts, tmux, and Claude Code's `statusLine`: today's estimated spend, the top tool's share, and tokens against the 7-day same-time average. It asks a running `tokens serve` (300 ms total timeout) and never scans logs; if the service is down it prints `tokens: —` and exits 0. Supports `--format` (including `{session_cost}` and `{unpriced}`), `--json`, `--lang`, a stale marker after 30 minutes, an optional `⚠` above `TOKENS_LINE_WARN_USD`, and `· N% unpriced` when at least 5% of today's tokens have no price.
- **`tokens line --stdin-session`:** reads the JSON Claude Code passes to its status line and shows this session's spend (Claude Code's own figure when present). It never reads transcripts. It also caches Claude Code's official `rate_limits` for `tokens quota`.
- **`tokens top`:** the highest-spend sessions for today or any range, with share, main model, project folder name, time span, tokens, and a cache-read hint; supports `--limit`, `--json`, `--anonymize`, and shows unpriced token totals.
- **`tokens export`:** daily usage, the cost ledger, or session summaries as CSV (UTF-8 with BOM, formula-injection protected) or JSONL, with `--anonymize` and the same figures as the dashboard.
- **`tokens digest`:** a paste-ready weekly summary — spend, tokens, top tools and models, and change versus the previous period — in English or Chinese.
- **`tokens service install | uninstall | status | print`:** starts `tokens serve` at login (launchd on macOS, a systemd user unit on Linux). It writes only the variables you pass with `--env`, and backs up a hand-edited file before `--force` overwrites it.
- **Relative dates:** `--since` and `--until` accept `today`, `yesterday`, `7d`, `2w`, `3m`, `this-week`, `last-month`, `2026-11`, and the Chinese aliases `今天`, `昨天`, `本周`, `上周`, `本月`, `上月`, evaluated in the active timezone.
- **Terminal sparkline:** terminal reports show a 14-period trend under the headline.

## Quota and Status Line

- **Official signals first:** `tokens quota` prefers Claude Code's status-line `rate_limits` (cached by `tokens line --stdin-session`), Codex snapshots, `agy usage` when installed, and OpenCode 429 events. Without the Claude cache it falls back to the labelled 5-hour estimate as before. Gemini CLI and Antigravity Desktop are shown as having no local signal instead of a guess.
- **Is the Claude signal wired up?** `tokens doctor` checks `~/.claude/settings.json` and the local quota cache (read-only) and says whether the signal is connected (with the latest sample time), configured but waiting for data, or not configured — with a snippet ready to paste. `tokens doctor --json` exposes this as `claude_quota_signal`.
- **Spend alerts (opt-in):** with `TOKENS_ALERTS=1`, `tokens serve` warns when one session burns more than a threshold in an hour (`TOKENS_ALERT_SESSION_USD`, or 3× the 14-day P99 with a $2 floor), at most once per 24 hours per session. macOS shows a notification; other systems write a log line. Recent alerts appear in `/api/status` and `tokens doctor`.
- **Stale quota rows hide themselves:** a quota window that has reset and received no new snapshot for a full window is no longer shown.

## Cost, Pricing, and Attribution

- **Pricing coverage in `tokens doctor`:** for the last 30 days, per source, how many tokens are priced and how many are pending, plus the top unpriced models with calls, tokens, first and last day, and the reason. Unpriced usage no longer shows up only as a suspicious $0. Available as `pricing_coverage` in `--json`.
- **Project attribution coverage in `tokens doctor`:** for the last 30 days, how much usage is in a git repository, has a working directory outside git, has no working directory, or is undetermined, with the top 3 models by spend that have no working directory.
- **Project roots (`TOKENS_PROJECT_ROOTS`):** every first-level folder under a root counts as a project, so spend in folders that are not git repositories can still be grouped. Git repositories still take priority, nested roots resolve to the most specific one, and `tokens doctor` lists the active roots.
- **Antigravity sessions attributed from evidence:** a conversation is attributed to a repository or project only when all of its real file paths and command directories point to the same one. Mixed or missing evidence leaves it unattributed; nothing is guessed, and Antigravity's own data folders do not count as evidence.
- **Task cost from agent-taskboard:** when a repository has a `.taskboard/`, `tokens outcomes` and the dashboard price each task's session segments with the same reference rates as the cost ledger. The terminal adds a "By agent" table; the dashboard adds a collapsed "Task cost" card. Task titles stay local and are dropped by `--anonymize`.
- **By-model rows merge spellings of one model:** only exact, listed rules merge names (an explicit alias such as `claude-opus-5-5-medium` → `claude-opus-5.5`, or `zhipu/glm-5.3-flash` → `glm-5.3-flash`); merged rows list the original names. Pricing still uses each record's own name.
- **Price table updates:** GLM-5.4 is priced from Z.ai's list; `gpt-5.6-sol` rates were updated and `gpt-5.5` no longer has a cache-write price; Antigravity's `claude-opus-5-5-low/-medium/-high` use the `claude-opus-5.5` rate. Google, Anthropic, and OpenAI prices were re-checked on 2026-12-09 and 2026-12-11; models the official pages do not list stay unpriced instead of guessed.
- **`tokens outcomes` project table:** sorted by spend (top 15 plus a summary line for the rest); JSON output keeps alphabetical order.

## Dashboard

- **Dashboard rework** — *pending #107; to be written after it is merged.*
- **Credit tracker:** record prepaid or promotional credits (USD or tokens, limited to some tools or model prefixes, with start and expiry dates) and see used, remaining, the 7-day pace, and whether it will run out or be left over. Credits about to expire with a lot left are flagged in the briefing and the HUD.
- **Subscription payback:** enter a plan's monthly fee and billing day to see the API-equivalent value this cycle, the payback multiple, daily run-rate, projected multiple, and how many tokens could not be priced.
- **Prompt-caching savings:** one quiet line in the cost ledger estimates what caching saved, using only models whose input and cache-read rates are both known.
- **Choose which tools are shown:** hide a tool (say Codex) from the ⚙ panel and every total, chart, legend, and ledger is recomputed without it. Blocks that cannot be split by tool are tagged "All tools", and CSV exports always include every tool.
- **Dark mode uses neutral grays:** the dashboard and docs site drop the blue-purple tints, glows, and shadows in dark mode; light mode is unchanged.
- **Faster:** the daily table renders rows only when expanded, derived data is cached between interactions, and range switches are 76–92% faster at 10× data, with no change to any figure.

## Data Sources and Accuracy

- **Official log-location variables:** `CLAUDE_CONFIG_DIR`, `CODEX_HOME`, `GEMINI_CLI_HOME`, and `OPENCODE_DB` are honored, and Codex is found even when only `archived_sessions` exists. `tokens doctor` shows the directory actually used.
- **Antigravity App/IDE and CLI (`agy`) folders:** usage is found in all of them without double counting.
- **Gemini CLI's new session format:** append-only `.jsonl` sessions and sub-agent transcripts are read, and duplicates of the older `.json` files are dropped.
- **OpenCode context compaction counted:** the model call that writes a compaction summary (`session_message.type = 'compaction'`) was skipped before and is now counted like other assistant messages so OpenCode totals match `opencode.db`.
- **Windows paths:** drive-letter case, UNC paths, and rooted paths on Python 3.13 are normalised; `TOKENS_ATB_CMD` keeps Windows backslashes.

## Security and Reliability

- **Hardened `tokens serve`:** per-connection read timeouts, a concurrency cap (empty `503`), a 64 KB request-line and header cap (empty `431`), cross-site request rejection via `Sec-Fetch-Site`, and an empty `403` with full security headers for disallowed methods.
- **No more tracebacks on client disconnects** on macOS.
- **Privacy canary test:** a unique string is planted in every conversation-text field of synthetic logs for all five sources and searched for in caches, reports, `--json` outputs, every `tokens serve` endpoint, and the cost CSV, in raw, JSON-escaped, and base64 form.
- **`tokens doctor` prints the environment first**, so a slow or incomplete log collection no longer hides it.
- **Steadier tests:** timing-sensitive tests no longer depend on fixed sleeps, and an i18n parity gate keeps English and Chinese strings in step.

## Upgrade Notes

- **One-time cache rebuild:** the reader cache version moved from 23 to 29 (the file name stays `records-v8.json`). The first run after upgrading re-reads your local logs once; source logs are never modified.
- **Restart `tokens serve`:** a running service keeps the old code. Restart it after upgrading — or set it up with `tokens service install` so it starts at login.
- **Recommended: wire up Claude Code's status line.** Official Claude quota numbers in `tokens quota` and the HUD only appear after Claude Code's `statusLine` runs `tokens line --stdin-session` and has updated at least once. Add this to `~/.claude/settings.json` (or run `tokens doctor`, which prints the snippet):

  ```json
  "statusLine": {"type": "command", "command": "tokens line --stdin-session"}
  ```

  `tokens line` reads from a running `tokens serve`; if the service is not running it prints `tokens: —`.
- **Behavior changes to be aware of:**
  - `tokens quota` shows Gemini CLI and Antigravity Desktop as having no local signal instead of an estimate.
  - `tokens doctor --json` exits with status 1 and reports `pricing_coverage_error` when log collection is incomplete.
  - `tokens serve` now rejects cross-site browser requests and returns empty `503`/`431`/`403` responses for over-limit or disallowed requests. The dashboard and local scripts that send ordinary `GET` requests are unaffected; a web page on another site can no longer call it.
  - When `agy` is on `PATH`, `tokens quota` runs `agy usage` (3-second timeout, cached for 5 minutes). Set `TOKENS_QUOTA_DISABLE_CLI=1` to turn this off.
  - When a repository has a `.taskboard/`, `tokens outcomes` runs `atb export --json` (`TOKENS_ATB_CMD` or `atb` on `PATH`, 120-second timeout).
- **New optional settings:** `TOKENS_PROJECT_ROOTS`, `TOKENS_ALERTS`, `TOKENS_ALERT_SESSION_USD`, `TOKENS_LINE_WARN_USD`, `TOKENS_ATB_CMD`, `TOKENS_ATB_REPOS`, and `TOKENS_QUOTA_DISABLE_CLI`. All are off or empty by default.
- **New browser-only settings:** the dashboard stores shown tools (`tk-sources-v1`), credits (`tk-credits-v1`), and subscriptions (`tk-subscriptions-v1`) in the browser's `localStorage` per origin; they are never uploaded or written into shared reports.
- **Regenerate offline HTML reports** made with 0.3.0 to get the new dashboard cards.

## Known Limitations

- **Quota signals depend on each tool:** Gemini CLI and Antigravity Desktop store no local quota data; OpenCode reports only limit-hit events, not a percentage; Claude falls back to an estimate until the status line is wired up.
- **Some models stay unpriced:** `gemini-4-hydrogen-tiered-high`, `gemini-4-argon-trial`, `gemini-3.8-flash-n`, and `gemini-3-pro-preview` are not on Google's pricing page and count as pending, not $0. `gemini-2.5-pro` has been billed at `gemini-3.8-flash` rates since 2026-12-01 but keeps its earlier reference rates here, so recent estimates for it may be off.
- **`tokens line` needs `tokens serve`:** it never scans logs itself.
- **`tokens service` on Windows** prints Task Scheduler setup instructions instead of installing anything; spend alerts on non-macOS systems are log lines, not notifications.
- **Task cost needs agent-taskboard:** without `atb`, or with an incompatible export, the block is turned off with a reason; usage that differs from atb's own figures by more than 5% is reported as `atb_usage_mismatch`.
- **Attribution stays conservative:** Antigravity conversations with mixed or missing evidence remain without a project.
- **Platform verification:** *to be filled in when the 0.4.0 release candidate is verified.* Nothing here claims results on any platform yet.
