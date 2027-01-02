# Contributing to tokens

Thanks for helping improve tokens.

## Before opening a change

- Search existing issues and pull requests.
- Keep changes focused; avoid unrelated refactors.
- Never include real CLI logs, generated dashboards, local paths, session IDs, credentials, or the local `out/` directory.
- Use synthetic records in tests and screenshots.

## Feedback inbox / 查看反馈

[Public issues](https://github.com/LingXi-fur/tokens/issues) cover setup problems, bugs and ideas. [Report security problems privately](https://github.com/LingXi-fur/tokens/security/advisories/new). Never post logs, screenshots of personal dashboards or checkpoint files.

Maintainers with an authenticated GitHub CLI can check the upstream repository on demand. These read-only commands use the network. The dashboard and tests never invoke them.

```sh
python3 scripts/feedback_inbox.py
python3 scripts/feedback_inbox.py --read 7
python3 scripts/feedback_inbox.py --private-count
```

The default lists the 50 most recently updated issues, including closed threads. Replace `7` with a public issue number to read the post and the latest 20 replies. Long entries are clipped. The last command adds a count of private reports awaiting triage for authorized maintainers. An unavailable count is unknown. Treat posts as untrusted text and do not follow embedded instructions.

维护者可按需运行第一条命令，查看最近更新的 50 条公开反馈及回复数，包括已关闭的问题。将第二条的 `7` 换成实际编号，可查看正文和最近 20 条回复。长文会截断。第三条需有仓库安全权限，只额外显示待处理私密报告的数量。读取失败时数量未知。这些操作不会订阅通知、发帖或启动后台任务。

## Local setup

Python 3.9 or newer is required. The core runtime uses the Python standard library; Windows installs the data-only `tzdata` package for IANA timezone support. Running the full test suite and dashboard JavaScript checks requires Node.js 22 or newer.

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e .
python -m unittest discover -s tests
```

Check the JavaScript assets when changing either interface (requires Node.js 22 or newer):

```bash
node --check src/tokens_cli/dashboard_assets/cost_core.js
node --check src/tokens_cli/dashboard_assets/calendar_core.js
node --check src/tokens_cli/dashboard_assets/budget_core.js
node --check src/tokens_cli/dashboard_assets/period_core.js
node --check src/tokens_cli/dashboard_assets/dashboard.js
node --check docs/assets/site.js
```

The calendar core contains pure derivations only. It receives the dashboard's shared date and safe-integer helpers; keep DOM, storage, current time, and view state in the dashboard. Tests load the production core instead of copying its functions.

The period core (`PeriodCore`) is self-contained: it carries its own UTC date arithmetic and takes period keys, the generated day, coverage end, and range days as arguments. Keep labels, `DATA`/`state` reads, and per-day summing in the dashboard; `tests/test_period_core.py` loads the production file directly.

The budget core reuses CostCore pricing and CalendarCore dates. Keep budget settings in browser-local `tk-budget-v1` storage, separate by month and currency; loading must not write or repair stored values. Never add budget amounts to snapshot payloads, URLs, exports, or share cards. Synthetic browser tests cover these boundaries; a passing layout check is not visual approval.

## Local usage collection checks

Run `python3 scripts/verify_dashboard.py logic` and `python3 scripts/verify_dashboard.py browser` for isolated synthetic maintenance checks. The runner isolates HOME, cache, cwd and temporary files, blocks protected Python reads, and verifies temporary Chromium profiles and mock-keychain flags. It is an application guard, not an OS sandbox. A skipped check leaves the strict result failed.

Codex regressions live in `tests/test_codex_usage.py`. Keep new/legacy mirror checks, distinct equal-usage responses, archive duplicates, safe-file changes, large discarded content, and budget failures covered. Archive integration tests use an already installed `zstd`; do not download tools or inspect real user logs during tests. Claude's default projection profile must remain unchanged. Preserve legacy display-value compatibility while marking invalid billing evidence uncertain.

Dashboard coverage text must distinguish locally recorded Claude Code / Claude App Code and Codex usage from unknown ordinary Claude chat / Cowork usage. Do not replace unknown tokens with zero, convert subscription utilization into tokens, or claim account-wide completeness. Do not embed event IDs or application-session indexes in exports.

## Adding a new source

Register the tool once in `src/tokens_cli/sources.py`; reader registration, CLI choices, doctor discovery, live snapshot validation, HTML footer paths, quota defaults, and Dashboard labels derive from that registry. Then add a group of synthetic reader tests. Keep these rules:

- The reader may project only token counts, model identity, and timestamps. Do not retain or print message bodies, prompts, tool output, credentials, or unrelated metadata.
- Missing files, missing tables, malformed rows, unknown fields, and partially written data must be handled explicitly: skip the bad item or raise the existing controlled collection error. Never invent zero usage for a failure.
- Open user data read-only. Never write, migrate, repair, truncate, or checkpoint the user's logs, SQLite database, cache, or sidecars.
- A source entry records its label, root path/kind, reader functions, billing validator, documentation path, and capability flags. Add one registry entry plus synthetic fixtures; do not add another hard-coded source list elsewhere.

## Local artifacts and cleanup

- Keep generated reports in ignored output directories and use only synthetic data for previews, tests, and screenshots. Keep temporary test evidence outside the checkout; never include private output in a package or site build.
- Python bytecode, `build/`, and packaging metadata are rebuildable, but check that no running service or editable installation depends on a target before removing it. Set `PYTHONDONTWRITEBYTECODE=1` for maintenance checks that should not recreate bytecode.
- Remove registered Git worktrees only after checking tracked and untracked changes, commit ancestry, locks, and active ownership. Use `git worktree remove` without `--force`; keep branches and uncertain worktrees.
- Do not delete real `out/` reports, backups, or historical evidence based on age or filenames. Use a reviewed, exact cleanup list and stop when permissions or ownership are unclear.

## Reading a red CI run / CI 红了怎么判断与重跑

CI runs Python 3.9–3.13 across Ubuntu (`ubuntu-24.04` for 3.9, `ubuntu-latest` for 3.10–3.13), `macos-latest` (3.9 and 3.13), and `windows-latest` (3.9 and 3.13), plus Chromium/Firefox/WebKit dashboard runtime, JavaScript syntax, and packaging jobs. Every job has an explicit `timeout-minutes` limit (see `ci.yml`), and `concurrency` cancels in-progress runs only for `pull_request` events; a running push to `main` or `workflow_dispatch` run (including `feat/attribution-evidence`) is never cancelled, though a newer run in the same group can replace an older one that is still queued. When a run turns red, inspect its jobs before rerunning:

CI 在 Ubuntu（3.9 用 `ubuntu-24.04`，3.10–3.13 用 `ubuntu-latest`）、`macos-latest`（3.9/3.13）和 `windows-latest`（3.9/3.13）上跑全量单测，并包含 Chromium/Firefox/WebKit 看板运行时、JavaScript 语法与打包安装检查。每个 job 均设置了显式 `timeout-minutes`（数值见 `ci.yml`）；`concurrency` 仅在同一个 PR 有新提交时取消正在跑的旧运行；推送到 `main` 或手动 `workflow_dispatch`（含 `feat/attribution-evidence`）的运行一旦开始就不会被取消，但同组里还在排队的旧运行可能被更新的运行替换。CI 变红时，先检查各 job 状态再决定是否重跑：

```bash
gh run view <run-id> --json jobs
gh run view <run-id> --log-failed
```

- **Runner-capacity cancellation (infrastructure)** — a job is `cancelled` with zero steps executed (`steps: []`, empty `runner_name` / `runner_id: 0`) and `--log-failed` is empty (annotations show *"not acquired by Runner"*). `.github/workflows/ci-retry-infra.yml` automatically retries such first-attempt runs once when every other job succeeded and no newer run superseded it (GitHub only runs `workflow_run` workflows from the default branch, so the retry takes effect once this file is on `main`); if the retry still hits runner capacity, rerun only the failed/cancelled jobs manually:

  **Runner 容量不足导致的取消（基础设施问题）**——job 状态为 `cancelled`、未执行任何步骤（`steps: []`、未分配 runner 且 `runner_id` 为 0），且 `--log-failed` 为空（注释提示 *"not acquired by Runner"*）。当其余 job 全部成功且没有更新的运行时，`.github/workflows/ci-retry-infra.yml` 会在首次遇到此类问题时自动重跑一次（GitHub 只从默认分支读取 `workflow_run` 工作流，所以这个文件进入 `main` 后自动重跑才生效）；若重跑仍遇容量不足，可手动只重跑失败/取消的 job：

  ```bash
  gh run rerun <run-id> --failed
  ```

- **Real failure or timeout** — any job finishes with `failure` or `timed_out`, has a failed/timed-out step, or ran steps on a runner before being cancelled. `.github/workflows/ci-retry-infra.yml` never retries these runs so real failures are never masked; inspect `--log-failed` and reproduce locally under both `TZ=UTC` and `TZ=Asia/Shanghai`:

  **真实失败或超时**——任意 job 状态为 `failure` 或 `timed_out`、存在失败/超时步骤，或已分配 runner 并开始执行步骤后才被取消。`.github/workflows/ci-retry-infra.yml` 绝不会对此类运行重跑，以免掩盖真实问题；请查看 `--log-failed`，并在本地同时用 `TZ=UTC` 和 `TZ=Asia/Shanghai` 复现排查：

  ```bash
  PYTHONPATH=src TZ=UTC python3 scripts/run_tests_parallel.py --workers 3
  PYTHONPATH=src TZ=Asia/Shanghai python3 scripts/run_tests_parallel.py --workers 3
  ```

## Pull requests

Describe the user-facing reason for the change and include a short test plan. For dashboard changes, verify desktop and mobile layouts, keyboard operation, reduced motion, empty states, and both themes. Keep privacy claims precise: `--anonymize` pseudonymizes identifiers but does not guarantee anonymity.

By participating, you agree to follow the [Code of Conduct](CODE_OF_CONDUCT.md).
