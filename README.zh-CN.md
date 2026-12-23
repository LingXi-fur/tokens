<div align="center">
  <img src="https://raw.githubusercontent.com/LingXi-fur/tokens/main/docs/favicon.svg" width="76" height="76" alt="tokens logo">

# tokens

**在本机对比 AI 编程工具的用量和估算费用。**

在一张看板里汇总 **6 个自动发现工具** — Claude Code、Codex、Gemini CLI、OpenCode、Antigravity 与 **Cline / Roo Code** — 的用量、估算花费、预算、订阅额度与 7 天代码留存产出。无需注册，用量日志保留在本机。

[![在线 Demo](https://img.shields.io/badge/demo-在线体验-2f6fd6)](https://lingxi-fur.github.io/tokens/demo/?lang=zh)
[![CI](https://github.com/LingXi-fur/tokens/actions/workflows/ci.yml/badge.svg)](https://github.com/LingXi-fur/tokens/actions/workflows/ci.yml)
[![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-5b8def)](https://github.com/LingXi-fur/tokens/blob/main/pyproject.toml)
[![License](https://img.shields.io/badge/license-MIT-f59e0b)](https://github.com/LingXi-fur/tokens/blob/main/LICENSE)
[![Privacy](https://img.shields.io/badge/privacy-local--first-a78bfa)](#隐私与安全)

[体验在线 Demo](https://lingxi-fur.github.io/tokens/demo/?lang=zh) · [快速开始](#快速开始) · [在线文档](https://lingxi-fur.github.io/tokens/zh/) · [Dashboard 指南](https://lingxi-fur.github.io/tokens/zh/dashboard.html) · [English](https://github.com/LingXi-fur/tokens/blob/main/README.md)

</div>

**[打开在线演示](https://lingxi-fur.github.io/tokens/demo/?lang=zh)**，无需安装或登录。用合成数据找出消耗 Token 最多的工具，再看看它的估算费用占比。

用 [uv](https://docs.astral.sh/uv/) 从 [PyPI](https://pypi.org/project/ai-cli-tokens/) 启动本机看板。它只监听 `127.0.0.1`，按 `Ctrl+C` 停止。

```sh
uvx --from ai-cli-tokens tokens serve --open --port 0
```

[![tokens 暗色 Bento 合成数据看板预览：套餐额度双环与按模型明细](https://raw.githubusercontent.com/LingXi-fur/tokens/main/docs/assets/readme-preview.png)](https://lingxi-fur.github.io/tokens/demo/?lang=zh)

> 演示使用合成数据，不含真实本地日志。在看板上点「峰值日」查看当天的工具构成，再试试导出 PNG 分享卡片。卡片省略项目路径与会话标题，分享前请核对费用和用量。费用按参考价格估算。

试用时遇到困难？[反馈卡在哪一步](https://github.com/LingXi-fur/tokens/issues/new/choose)。即使还没装好也可以反馈。请用自己的话描述问题，勿附日志或私人看板。

**[v0.5.0 新功能](https://github.com/LingXi-fur/tokens/releases/tag/v0.5.0)** · 支持 Cline 和 Roo Code。用 `tokens diff --period week` 对比两周花费，或用 `tokens budget status` 查看预算进度。

## 快速开始

支持 macOS、Linux 和 Windows，需要 **Python 3.9+**。以下安装方式会联网下载发布版，Windows 还会自动安装时区数据包 `tzdata`。

还没有本机日志？可以先打开[在线 Demo](https://lingxi-fur.github.io/tokens/demo/?lang=zh)，或在安装后运行 `tokens demo --open` 离线体验合成数据。

### 1. 用 `pipx` 安装稳定版

用 [pipx](https://pipx.pypa.io/stable/installation/) 安装后，就能在终端里直接运行 `tokens`。

```sh
pipx install ai-cli-tokens
tokens doctor
tokens serve --open
```

<details>
<summary>从 GitHub 直接安装 v0.5.0</summary>

[发布页](https://github.com/LingXi-fur/tokens/releases/tag/v0.5.0) 提供 `SHA256SUMS` 供校验。以下命令任选一条。

```sh
uvx --from https://github.com/LingXi-fur/tokens/releases/download/v0.5.0/ai_cli_tokens-0.5.0-py3-none-any.whl tokens serve --open --port 0
```

```sh
pipx install https://github.com/LingXi-fur/tokens/releases/download/v0.5.0/ai_cli_tokens-0.5.0-py3-none-any.whl
```

</details>

> [0.5.0 发布说明](https://github.com/LingXi-fur/tokens/blob/main/docs/release-notes-0.5.0.zh-CN.md) · 升级后请重启运行中的 `tokens serve`，让看板加载新版。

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

### 3. 一行接通状态栏、预算与 MCP

```sh
tokens setup claude-statusline --dry-run   # 预览 ~/.claude/settings.json 改动
tokens setup starship                      # 写入受托管 [custom.tokens] 配置块（0600 备份）
tokens setup tmux                          # 写入受托管 status-right 配置块（0600 备份）
tokens budget set --monthly 100            # 离线预算跟踪与 {budget} 占位符
tokens mcp --print-config --client claude  # 生成可直接粘贴的只读 MCP 客户端配置
```

各工具详细引导、Windows PowerShell 步骤与开机自启（`tokens service install`）见[快速开始文档](https://lingxi-fur.github.io/tokens/zh/getting-started.html#quickstart)。

## 为什么选 `tokens`？

- **六个 AI 编程工具一站本地查看** — 自动发现 Claude Code、Gemini CLI、Codex、OpenCode、Antigravity 与 **Cline / Roo Code**（`--source auto`），尊重 `CLAUDE_CONFIG_DIR`、`CODEX_HOME`、`GEMINI_CLI_HOME`、`OPENCODE_DB`、`TOKENS_ANTIGRAVITY_DIR` 与 `TOKENS_CLINE_DIR`。所有可读日志均留在本机。
- **零依赖本地只读 MCP 服务器（`tokens mcp`）** — 通过 stdio JSON-RPC 2.0 向任意 AI 助手暴露聚合用量、每日趋势、本地缓存额度与本地价目表元数据，全程零联网、不写缓存、绝不泄漏对话正文。
- **预算与周期对比（`tokens budget`、`tokens diff`）** — 离线设置月/日 USD 预算、燃烧率预测与 `{budget}` 状态栏占位符，并按等长周期（`--period day|week|month`）输出终端对比、GFM `--markdown` 或 `--json`。
- **暗色优先苹果风 Bento 看板 + 2× Retina PNG 分享卡** — 大字花费/Token 主指标、带日均参考线与峰值日跳转的可刷选趋势图、随选中日期联动的工具分段条、仅显示已上报百分比的**套餐额度**环（只有周额度时显示单环，无百分比时自动隐藏卡片）、可选「Token 山境」视图、柔光浅色切换、看板内一键匿名 **2× PNG 分享卡片**（另支持 `tokens card` SVG），以及收拢额度追踪、订阅回本、数据寻迹与导出的**深度分析**页。
- **看清花费换来了什么（`tokens outcomes`）** — 只读分析 git 历史，计算提交数、每 `$1` 的 7 天留存代码行、返工税与按模型/工具性价比对比；仓库有 `.taskboard/` 时可选对接 [agent-taskboard](https://github.com/LingXi-fur/agent-taskboard) 按精确 `[from, to)` 会话段核算任务成本。
- **动态公开价目表（`tokens pricing`）** — 默认内嵌官方 USD 参考价（零联网）。运行 `tokens pricing update` 或在 `tokens serve` 中一键点击**拉取公开价目表**即可拉取整表静态 JSON（**无 query 参数、绝不上传模型名**），可用 `tokens pricing search` 离线搜索，在编辑器筛选未匹配型号并查看原因，并通过 `scripts/sync_pricing_catalog.py` 每周自动校验；设 `TOKENS_OFFLINE=1` 可禁用下载。

## 命令一览

| 命令 | 用途 |
|---|---|
| `tokens day \| week \| month \| all` | 终端统计报告，附 14 周期迷你走势图（支持 `--since 7d`、`--until`、`--source`、`--lang`）。 |
| `tokens serve --open` / `dashboard` | 本机回环实时看板（`127.0.0.1`，默认 `300` 秒）或自包含离线 HTML 快照（`--anonymize`）。 |
| `tokens demo --open` / `card` | 使用单环和双环额度示例与已定价合成模型的演示看板，或生成 1200×630 SVG 摘要卡片（`--theme dark\|light`、`--output -`）。 |
| `tokens mcp` | 零依赖、只读、零联网 stdio MCP 服务器（`--print-config --client claude\|cursor\|generic`）。 |
| `tokens budget status \| set \| clear` | 离线月/日预算（`budget-v1.json`，`0600`）、燃烧率预测与 `{budget}` 占位符。 |
| `tokens diff` | 前后等长周期花费与效率对比（`--period day\|week\|month`、`--markdown`、`--json`、`--anonymize`）。 |
| `tokens setup <target>` | 可逆接入 `claude-statusline`、`starship` 与 `tmux`（`--dry-run`、`--print`、`--uninstall`）。 |
| `tokens pricing update \| search \| status \| clear` | 管理并离线搜索可选公开 USD 价目表缓存（`pricing-catalog-v1.json`）。 |
| `tokens outcomes` / `quota` | 只读统计 git 提交与每 `$1` 7 天留存行；统一订阅额度窗口视图。 |
| `tokens line` | 经 `/api/line` 输出一行状态栏摘要（`--stdin-session`、`--format "{quota} {budget}"`、`--json`）。 |
| `tokens top` / `digest` / `export` | 最烧钱会话排行、≤30 行 Markdown 摘要与防公式注入 RFC 4180 CSV / JSONL 导出。 |
| `tokens doctor` / `service` | 环境检查、30 天定价与归属覆盖、价目表/额度体检与开机自启后台服务。 |

完整参数、相对日期别名、`--json` 输出稳定性说明与示例见[中文 CLI 参考](https://lingxi-fur.github.io/tokens/zh/cli.html)。

## 支持的数据源

| 来源 | 默认本地路径 | 项目数据 | 会话数据 | 计数说明 |
|---|---|---:|---:|---|
| Claude Code | `~/.claude/projects/**/*.jsonl` | 有 | 有 | `input + output + cache read + cache write`。 |
| Gemini CLI | `~/.gemini/tmp/*/chats/session-*.jsonl`、`.json`、子代理 | 通常无 | 有 | 优先 `tokens.total` 与 `.jsonl`，按消息 ID 去重。 |
| Codex | `~/.codex/{sessions,archived_sessions}/**/rollout-*.jsonl[.zst]` | 通常无 | 通常无 | cached input 已含在 `input`、reasoning 已含在 `output`（`.zst` 需本机 `zstd`）。 |
| OpenCode | `~/.local/share/opencode/opencode.db`（SQLite，`XDG_DATA_HOME`） | 有 | 有 | `input + output + reasoning + cache read + cache write`；只读查询，不读正文。 |
| Antigravity | `~/.gemini/antigravity{,-cli}/conversations/*.db` | 推断 | 有 | `input + output + cache read`（思考含在 `output`）；只读；按文件/cwd 证据推断仓库。 |
| Cline / Roo Code | VS Code `globalStorage/{saoudrizwan.claude-dev,rooveterinaryinc.roo-cline}/tasks/*/ui_messages.json` | 无 | 有 | `input + output + cache read + cache write`；仅读 `api_req_started` 元数据（覆盖：`TOKENS_CLINE_DIR`）。 |

非 git 项目目录可通过 `TOKENS_PROJECT_ROOTS` 归组。各来源字段语义见[计费基础](https://lingxi-fur.github.io/tokens/zh/billing-basics.html)，项目结构见[架构说明](https://lingxi-fur.github.io/tokens/zh/architecture.html)。

## 隐私与安全

- **默认完全本地：** 日志读取、聚合、回环服务（仅 `127.0.0.1`）、`tokens mcp` 与导出无需账号、后端或遥测。核心逻辑基于 Python 标准库（Windows 另需 `tzdata`）。
- **报告省略对话正文：** 缓存、报告、`--json` 输出、`/api/line`、`tokens mcp`、分享卡片与 Cline 解析器均不含对话正文、文件内容或 API 密钥，并由六来源端到端隐私金丝雀测试守护。
- **公开价目表默认零联网：** 除非手动运行 `tokens pricing update`、在 `tokens serve` 中点击**拉取公开价目表**或显式开启 `tk-pricing-sync-v1`，否则不会下载公开价格。下载整表时不传查询参数或模型名。设 `TOKENS_OFFLINE=1` 可禁止下载价目表，另设 `TOKENS_QUOTA_DISABLE_CLI=1` 可停用 Antigravity 的 `agy usage` 查询。
- **如实标注口径：** `tokens dashboard --anonymize` 为假名化（不是保证完全匿名）。Cache Read 表示缓存读取量，不等同确认的货币节省。费用为官方参考或手填估算，非渠道实际账单。
- **加固的回环服务：** `tokens serve` 内置单连接读超时、请求行/请求头上限、`Sec-Fetch-Site` 跨站拦截，以及 `POST /api/pricing/refresh` 的 `X-Tokens-Request: 1` CSRF 校验。

缓存位置、浏览器 `localStorage` 键名与安全边界详述见[数据与隐私](https://lingxi-fur.github.io/tokens/zh/data-and-privacy.html)。

## 文档导航

- [在线 Demo（合成数据）](https://lingxi-fur.github.io/tokens/demo/?lang=zh)
- [快速开始](https://lingxi-fur.github.io/tokens/zh/getting-started.html)
- [Dashboard 指南](https://lingxi-fur.github.io/tokens/zh/dashboard.html)（Bento 首屏、额度双环、2× PNG 分享卡、深度分析、Token 山境）
- [CLI 参考](https://lingxi-fur.github.io/tokens/zh/cli.html)
- [计费基础](https://lingxi-fur.github.io/tokens/zh/billing-basics.html) · [数据与隐私](https://lingxi-fur.github.io/tokens/zh/data-and-privacy.html) · [架构说明](https://lingxi-fur.github.io/tokens/zh/architecture.html) · [FAQ](https://lingxi-fur.github.io/tokens/zh/faq.html)
- [0.5.0 发布说明](https://github.com/LingXi-fur/tokens/blob/main/docs/release-notes-0.5.0.zh-CN.md) · [0.4.2](https://github.com/LingXi-fur/tokens/blob/main/docs/release-notes-0.4.2.zh-CN.md) · [0.4.1](https://github.com/LingXi-fur/tokens/blob/main/docs/release-notes-0.4.1.zh-CN.md) · [更新日志](https://github.com/LingXi-fur/tokens/blob/main/CHANGELOG.md)

## 开发与测试

运行完整测试集（含 JavaScript 核心契约测试）需要 Python 3.9+ 与 **Node.js 22+**。协作规范与命令见 [CONTRIBUTING.md](https://github.com/LingXi-fur/tokens/blob/main/CONTRIBUTING.md)。

```sh
PYTHONPATH=src python3 -m unittest discover -s tests
```

## 许可证

[MIT](https://github.com/LingXi-fur/tokens/blob/main/LICENSE)
