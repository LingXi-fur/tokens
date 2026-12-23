<div align="center">
  <img src="https://raw.githubusercontent.com/LingXi-fur/tokens/main/docs/favicon.svg" width="76" height="76" alt="tokens logo">

# tokens

**在本机对比 AI 编程工具的用量和估算费用。**

在一张看板里汇总 Claude Code、Codex、Gemini CLI、OpenCode 与 Antigravity 的用量、估算花费、订阅额度与 7 天代码留存产出。无需注册，用量日志保留在本机。

[![在线 Demo](https://img.shields.io/badge/demo-在线体验-2f6fd6)](https://lingxi-fur.github.io/tokens/demo/?lang=zh)
[![CI](https://github.com/LingXi-fur/tokens/actions/workflows/ci.yml/badge.svg)](https://github.com/LingXi-fur/tokens/actions/workflows/ci.yml)
[![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-5b8def)](https://github.com/LingXi-fur/tokens/blob/main/pyproject.toml)
[![License](https://img.shields.io/badge/license-MIT-f59e0b)](https://github.com/LingXi-fur/tokens/blob/main/LICENSE)
[![Privacy](https://img.shields.io/badge/privacy-local--first-a78bfa)](#隐私与安全)

[体验在线 Demo](https://lingxi-fur.github.io/tokens/demo/?lang=zh) · [快速开始](#快速开始) · [在线文档](https://lingxi-fur.github.io/tokens/zh/) · [Dashboard 指南](https://lingxi-fur.github.io/tokens/zh/dashboard.html) · [English](https://github.com/LingXi-fur/tokens/blob/main/README.md)

</div>

**[打开在线演示](https://lingxi-fur.github.io/tokens/demo/?lang=zh)**，无需安装或登录。用合成数据找出消耗 Token 最多的工具，再看看它的估算费用占比。

或用 [uv](https://docs.astral.sh/uv/) 直接读取本机日志启动（仅监听 `127.0.0.1`，按 `Ctrl+C` 停止）：

```sh
uvx --from https://github.com/LingXi-fur/tokens/releases/download/v0.4.2/ai_cli_tokens-0.4.2-py3-none-any.whl tokens serve --open --port 0
```

[![tokens 暗色 Bento 合成数据看板预览：套餐额度双环与按模型明细](https://raw.githubusercontent.com/LingXi-fur/tokens/main/docs/assets/readme-preview.png)](https://lingxi-fur.github.io/tokens/demo/?lang=zh)

> 演示使用合成数据，不含真实本地日志。[v0.4.2 正式版](https://github.com/LingXi-fur/tokens/releases/tag/v0.4.2) 新增「峰值日」。点一下就能对比当天与日均花费，查看工具构成、缓存命中率和 Token 用量。按 Esc 返回总览。费用按参考价格估算，实际扣费请以供应商账单为准。

试用时遇到困难？[反馈卡在哪一步](https://github.com/LingXi-fur/tokens/issues/new/choose)。即使还没装好也可以反馈。请用自己的话描述问题，勿附日志或私人看板。

## 快速开始

支持 macOS、Linux 和 Windows，需要 **Python 3.9+**。以下命令会联网从 GitHub 下载安装包，Windows 还会自动安装时区数据包 `tzdata`。

还没有本机日志？可以先打开[在线 Demo](https://lingxi-fur.github.io/tokens/demo/?lang=zh)，或在安装后运行 `tokens demo --open` 离线体验合成数据。

### 1. 用 `pipx` 安装稳定版

用 [pipx](https://pipx.pypa.io/stable/installation/) 安装与上方 `uvx` 相同的 [v0.4.2 安装包](https://github.com/LingXi-fur/tokens/releases/tag/v0.4.2)。发布页也提供 `SHA256SUMS` 供校验。

```sh
pipx install https://github.com/LingXi-fur/tokens/releases/download/v0.4.2/ai_cli_tokens-0.4.2-py3-none-any.whl
tokens doctor
tokens serve --open
```

> [查看 0.4.2 更新说明](https://github.com/LingXi-fur/tokens/blob/main/docs/release-notes-0.4.2.zh-CN.md)。无需本地日志即可运行 `tokens demo --open`。

### 2. 克隆源码直接运行

```sh
git clone https://github.com/LingXi-fur/tokens.git
cd tokens
./run doctor
./run serve --open      # 本机回环实时看板，监听 127.0.0.1（默认每 5 分钟扫描一次）
./run demo --open       # 合成数据预览，不读取任何本机日志
./run dashboard --open  # 生成自包含离线 HTML 快照
```

也可以装进虚拟环境使用 `tokens` 命令（Windows 下会同时安装 `tzdata`）：

```sh
python -m venv .venv
source .venv/bin/activate        # Windows PowerShell: .venv\Scripts\Activate.ps1
python -m pip install -e .
tokens doctor
tokens serve --open
```

### 3. 一行接通 Claude Code 官方额度信号

```sh
tokens setup claude-statusline --dry-run   # 预览 ~/.claude/settings.json 改动
tokens setup claude-statusline             # 自动做 0600 备份并原子写入
```

各工具详细引导、Windows PowerShell 步骤与开机自启（`tokens service install`）见[快速开始文档](https://lingxi-fur.github.io/tokens/zh/getting-started.html#quickstart)。

## 为什么选 `tokens`？

- **五大 AI 编程工具一站自动发现** — 默认按 `--source auto` 自动启用可读的 Claude Code、Gemini CLI、Codex、OpenCode 与 Antigravity，遵循 `CLAUDE_CONFIG_DIR`、`CODEX_HOME`、`GEMINI_CLI_HOME` 与 `OPENCODE_DB`，所有日志始终留在本机。
- **暗色优先苹果风 Bento 看板** — 首屏聚焦大字花费/Token 主指标、可刷选每日趋势图、工具构成分段条、按实际周期显示的**套餐额度**（只有周额度时显示单环，无百分比时隐藏）与按模型明细；「全部」范围提供纯 Canvas 2D **Token 山境**可选视图，支持柔光浅色切换，完整报表、额度追踪、订阅回本、数据寻迹与导出收进**深度分析**页。
- **看清花费换来了什么（`tokens outcomes`）** — 只读分析 git 历史，计算提交数、每 `$1` 的 7 天留存代码行、返工税与按模型/工具性价比对比（仅按精确别名/前缀规则合并写法）；仓库有 `.taskboard/` 时可选对接 [agent-taskboard](https://github.com/LingXi-fur/agent-taskboard) 按精确 `[from, to)` 会话段核算每张任务成本。
- **可选的公开价目表** — 页面默认内嵌官方 USD 参考价（零联网）。需要补充新模型时，运行 `tokens pricing update` 或在 `tokens serve` 看板里一键点击**拉取公开价目表**（精选 `docs/pricing.json` → LiteLLM / OpenRouter 整表静态 HTTPS GET，**无 query 参数、绝不上传模型名**）；设 `TOKENS_OFFLINE=1` 可禁用公开价格下载。「设置单价」弹窗还支持离线相似模型一键填充草稿。
- **终端状态栏与日常工作流** — `tokens line` 提供 300ms 一行摘要给 shell 提示符、tmux 和 Claude Code `statusLine`（配合 `tokens setup claude-statusline`）；`tokens top` 排行最烧钱会话；`tokens digest` 生成 ≤30 行周报；`tokens export` 导出防公式注入 CSV/JSONL；`tokens service` 让 `tokens serve` 开机自启并支持可选烧钱提醒（`TOKENS_ALERTS=1`）。
- **用量分享卡（`tokens card`）** 可生成深色或浅色 SVG。先用 `tokens card --demo --lang zh --output sample.svg` 查看合成示例。真实卡片省略项目路径、会话 ID 和对话内容，分享前请检查日期、模型名称和汇总用量。

## 命令一览

| 命令 | 用途 |
|---|---|
| `tokens day \| week \| month \| all` | 终端统计报告，附 14 周期迷你走势图（支持 `--since 7d`、`--until`、`--source`、`--lang`）。 |
| `tokens serve --open` | 本机回环实时看板，监听 `127.0.0.1`（默认每 `300` 秒扫描）。 |
| `tokens dashboard --open` | 生成自包含离线 HTML 快照（加 `--anonymize` 做假名化分享副本）。 |
| `tokens demo --open` | 使用单环和双环额度示例与已定价合成模型生成演示看板，不读本机日志。 |
| `tokens card` | 生成 1200×630 SVG 摘要卡片（`--theme dark\|light`、`--demo`、`--output -`）。 |
| `tokens outcomes` | 只读统计 git 提交、每 `$1` 7 天留存行、返工税及可选 `atb` 任务成本。 |
| `tokens quota` | 统一订阅额度视图（Claude 官方/估算、Codex 快照、可选 `agy usage`、OpenCode 429）。 |
| `tokens line` | 经 `/api/line` 输出一行状态栏摘要（`--stdin-session`、`--format "{quota}"`、`--json`）。 |
| `tokens setup claude-statusline` | 安全接通 Claude Code `statusLine` 到 `tokens line --stdin-session`（`--dry-run`、`--uninstall`）。 |
| `tokens pricing update \| status \| clear` | 管理可选且默认零联网的公开 USD 价目表缓存（`pricing-catalog-v1.json`）。 |
| `tokens top` / `tokens digest` / `tokens export` | 最烧钱会话排行、可粘贴 Markdown 摘要与 RFC 4180 CSV / JSONL 导出。 |
| `tokens doctor` / `tokens service` | 环境检查、30 天定价与归属覆盖率、额度信号体检与开机自启后台服务。 |

完整参数、相对日期别名、`--json` 输出稳定性说明与示例见[中文 CLI 参考](https://lingxi-fur.github.io/tokens/zh/cli.html)。

## 支持的数据源

| 来源 | 默认本地路径 | 项目数据 | 会话数据 | 计数说明 |
|---|---|---:|---:|---|
| Claude Code | `~/.claude/projects/**/*.jsonl` | 有 | 有 | `input + output + cache read + cache write`。 |
| Gemini CLI | `~/.gemini/tmp/*/chats/session-*.jsonl`、`.json`、子代理 | 通常无 | 有 | 优先 `tokens.total` 与 `.jsonl`，按消息 ID 去重。 |
| Codex | `~/.codex/{sessions,archived_sessions}/**/rollout-*.jsonl[.zst]` | 通常无 | 通常无 | cached input 已含在 `input`、reasoning 已含在 `output`（`.zst` 需本机 `zstd`）。 |
| OpenCode | `~/.local/share/opencode/opencode.db`（SQLite，`XDG_DATA_HOME`） | 有 | 有 | `input + output + reasoning + cache read + cache write`；只读查询，不读正文。 |
| Antigravity | `~/.gemini/antigravity{,-cli}/conversations/*.db` | 推断 | 有 | `input + output + cache read`（思考含在 `output`）；只读；按文件/cwd 证据推断仓库。 |

非 git 项目目录可通过 `TOKENS_PROJECT_ROOTS` 归组。各来源字段语义见[计费基础](https://lingxi-fur.github.io/tokens/zh/billing-basics.html)，项目结构见[架构说明](https://lingxi-fur.github.io/tokens/zh/architecture.html)。

## 隐私与安全

- **默认完全本地：** 日志读取、聚合、回环服务（仅 `127.0.0.1`）与导出无需账号、后端或遥测。核心逻辑基于 Python 标准库（Windows 另需 `tzdata`）。
- **报告省略对话正文：** 缓存、报告、`--json` 输出、`/api/line` 与 `tokens card` 均不含对话正文、文件内容或 API 密钥，并由五来源端到端隐私金丝雀测试守护。
- **公开价目表默认零联网：** 除非手动运行 `tokens pricing update`、在 `tokens serve` 中点击**拉取公开价目表**或显式开启 `tk-pricing-sync-v1`，否则不会下载公开价格。下载整表时不传查询参数或模型名。设 `TOKENS_OFFLINE=1` 可禁止下载价目表。如需同时停用 Antigravity 的 `agy usage` 额度查询，请另设 `TOKENS_QUOTA_DISABLE_CLI=1`。
- **如实标注口径：** `tokens dashboard --anonymize` 为假名化（不是保证完全匿名），写出 `dashboard-anonymized.html`。Cache Read 表示缓存读取量，不等同确认的货币节省。费用为官方参考或手填估算，非渠道实际账单。
- **加固的回环服务：** `tokens serve` 内置单连接读超时、请求行/请求头上限、`Sec-Fetch-Site` 跨站拦截，以及 `POST /api/pricing/refresh` 的 `X-Tokens-Request: 1` CSRF 校验。

缓存位置、浏览器 `localStorage` 键名与安全边界详述见[数据与隐私](https://lingxi-fur.github.io/tokens/zh/data-and-privacy.html)。

## 文档导航

- [在线 Demo（合成数据）](https://lingxi-fur.github.io/tokens/demo/?lang=zh)
- [快速开始](https://lingxi-fur.github.io/tokens/zh/getting-started.html)
- [Dashboard 指南](https://lingxi-fur.github.io/tokens/zh/dashboard.html)（Bento 首屏、额度双环、深度分析、Token 山境、数据寻迹、双时段对比）
- [CLI 参考](https://lingxi-fur.github.io/tokens/zh/cli.html)
- [计费基础](https://lingxi-fur.github.io/tokens/zh/billing-basics.html) · [数据与隐私](https://lingxi-fur.github.io/tokens/zh/data-and-privacy.html) · [架构说明](https://lingxi-fur.github.io/tokens/zh/architecture.html) · [FAQ](https://lingxi-fur.github.io/tokens/zh/faq.html)
- [0.4.2 发布说明](https://github.com/LingXi-fur/tokens/blob/main/docs/release-notes-0.4.2.zh-CN.md) · [更新日志](https://github.com/LingXi-fur/tokens/blob/main/CHANGELOG.md)

## 开发与测试

运行完整测试集（含 JavaScript 核心契约测试）需要 Python 3.9+ 与 **Node.js 22+**。协作规范与命令见 [CONTRIBUTING.md](https://github.com/LingXi-fur/tokens/blob/main/CONTRIBUTING.md)。

```sh
PYTHONPATH=src python3 -m unittest discover -s tests
```

## 许可证

[MIT](https://github.com/LingXi-fur/tokens/blob/main/LICENSE)
