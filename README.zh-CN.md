<div align="center">
  <img src="https://raw.githubusercontent.com/LingXi-fur/tokens/main/docs/favicon.svg" width="76" height="76" alt="tokens logo">

# tokens

**在本机对比 AI 编程工具的用量和估算费用。**

在一张看板里汇总 **9 个自动发现工具** — Claude Code、Codex、Gemini CLI、OpenCode、Antigravity、**Cline / Roo / Kilo Code**（5 个编辑器）、**Pi**、**Qwen Code** 与 **Claude Code Router (`ccr`)** — 的用量、估算花费、预算、订阅额度与 7 天代码留存产出。无需注册，用量日志保留在本机。

[![在线 Demo](https://img.shields.io/badge/demo-在线体验-2f6fd6)](https://lingxi-fur.github.io/tokens/demo/?lang=zh)
[![CI](https://github.com/LingXi-fur/tokens/actions/workflows/ci.yml/badge.svg)](https://github.com/LingXi-fur/tokens/actions/workflows/ci.yml)
[![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-5b8def)](https://github.com/LingXi-fur/tokens/blob/main/pyproject.toml)
[![License](https://img.shields.io/badge/license-MIT-f59e0b)](https://github.com/LingXi-fur/tokens/blob/main/LICENSE)
[![Privacy](https://img.shields.io/badge/privacy-local--first-a78bfa)](#隐私与安全)

[体验在线 Demo](https://lingxi-fur.github.io/tokens/demo/?lang=zh) · [快速开始](#快速开始) · [在线文档](https://lingxi-fur.github.io/tokens/zh/) · [Dashboard 指南](https://lingxi-fur.github.io/tokens/zh/dashboard.html) · [English](https://github.com/LingXi-fur/tokens/blob/main/README.md)

</div>

**[打开在线演示](https://lingxi-fur.github.io/tokens/demo/?lang=zh)**，无需安装或登录。直接体验 Apple 液态玻璃 Bento 看板、`⌘K` 命令面板、BigInt **「换个模型，费用会变多少？」**回放、发光额度环与三材质 2× Retina PNG 分享卡。

用 [uv](https://docs.astral.sh/uv/) 从 [PyPI](https://pypi.org/project/ai-cli-tokens/) 启动本机看板。它只监听 `127.0.0.1`，按 `Ctrl+C` 停止。

```sh
uvx --from ai-cli-tokens tokens serve --open --port 0
```

[![tokens 暗色 Bento 合成数据看板预览：套餐额度双环与按模型明细](https://raw.githubusercontent.com/LingXi-fur/tokens/main/docs/assets/readme-preview.png)](https://lingxi-fur.github.io/tokens/demo/?lang=zh)

> 演示使用合成数据，不含真实本地日志。在看板上点「峰值日」查看当天的工具构成，展开**「换个模型，费用会变多少？」**用 BigInt 定点回放对比不同模型，或导出 2× PNG 分享卡片。卡片省略项目路径与会话标题，分享前请核对费用和用量。

试用时遇到困难？[反馈卡在哪一步](https://github.com/LingXi-fur/tokens/issues/new/choose)。即使还没装好也可以反馈。请用自己的话描述问题，勿附日志或私人看板。

**[稳定发布 v0.6.0](https://github.com/LingXi-fur/tokens/releases/tag/v0.6.0)** · **[0.6.0 发布说明](https://github.com/LingXi-fur/tokens/blob/main/docs/release-notes-0.6.0.zh-CN.md)**

想知道哪个项目花得最多？用合成数据试跑项目排行，`uvx --from ai-cli-tokens tokens projects --demo`。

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
<summary>从 GitHub 直接安装 v0.6.0</summary>

[发布页](https://github.com/LingXi-fur/tokens/releases/tag/v0.6.0) 提供 `SHA256SUMS` 供校验。以下命令任选一条。

```sh
uvx --from https://github.com/LingXi-fur/tokens/releases/download/v0.6.0/ai_cli_tokens-0.6.0-py3-none-any.whl tokens serve --open --port 0
```

```sh
pipx install https://github.com/LingXi-fur/tokens/releases/download/v0.6.0/ai_cli_tokens-0.6.0-py3-none-any.whl
```

</details>

> [0.6.0 发布说明](https://github.com/LingXi-fur/tokens/blob/main/docs/release-notes-0.6.0.zh-CN.md) · 升级后请重启运行中的 `tokens serve`，让看板加载新版。

### 2. 克隆源码直接运行

```sh
git clone https://github.com/LingXi-fur/tokens.git
cd tokens
./run doctor
./run serve --open      # 本机回环实时看板，监听 127.0.0.1（默认每 5 分钟扫描一次）
./run serve --on-demand --open  # 访问时检查，无人访问时暂停定时扫描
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

### 3. 一行接通状态栏、预算、热力图与 MCP

```sh
tokens setup mcp-claude --dry-run          # 注册只读 tokens mcp v3.2（0600 备份）
tokens setup starship                      # 托管 [custom.tokens] 配置块（另支持 tmux、swiftbar、raycast、sketchybar、waybar）
tokens budget set --monthly 100 --daily 10 # 离线预算 + 看板水位线 + {budget} 占位符
tokens budget check --fail-on warn         # 只读 CI / pre-push 预算门禁（退出码 10/11）
tokens heatmap --weeks 20 --theme auto --output heatmap.svg   # GitHub README 自适应热力图
tokens badge --metric tokens --period month --output badge.svg
```

各工具详细引导、Windows PowerShell 步骤与开机自启（`tokens service install`）见[快速开始文档](https://lingxi-fur.github.io/tokens/zh/getting-started.html#quickstart)。

## 为什么选 `tokens`？

- **九个 AI 编程工具一站本地查看** — 自动发现 Claude Code、Gemini CLI、Codex、OpenCode、Antigravity、**Cline / Roo / Kilo Code**（覆盖 VS Code、Insiders、Cursor、Windsurf、VSCodium 共 15 个根目录）、**Pi**、**Qwen Code** 与 **Claude Code Router (`ccr`)**（`--source auto`），尊重 `CLAUDE_CONFIG_DIR`、`CODEX_HOME`、`GEMINI_CLI_HOME`、`OPENCODE_DB`、`TOKENS_ANTIGRAVITY_DIR`、`TOKENS_CLINE_DIR`、`PI_CODING_AGENT_DIR`、`TOKENS_QWEN_DIR` / `QWEN_HOME` 与 `TOKENS_CCR_DB`。`ccr` 以只读 `mode=ro` 读取本地 SQLite，默认跳过 `/v1/messages` 避免与 Claude Code 重复计数（设 `TOKENS_CCR_INCLUDE_ANTHROPIC=1` 可包含全部路径）。所有可读日志均留在本机。
- **Apple 液态玻璃 Bento 看板 + BigInt 模型费用回放** — 底部浮动玻璃坞、`⌘K` 命令面板、发光套餐额度环、**只读每日预算水位线**与坞内预算胶囊（`demo` / `anonymize` / 非 USD 下诚实隐藏）、纯 `BigInt` **「换个模型，费用会变多少？」**回放（`replay.js`，零浮点/联网/存储）、可选「Token 山境」、三材质 3D 倾斜 **2× Retina PNG 分享卡**（液态玻璃 / 钛金属 / 极简墨），以及收拢数据寻迹、额度到期追踪与导出的**深度分析**页；遵循系统 `prefers-reduced-transparency` / `prefers-contrast` 无障碍降级，并内置暗色安全的 `@media print` 打印样式。
- **可公开分享的零联网 README 视觉产物** — 生成自适应贡献热力图（`tokens heatmap`）、Shields.io 风格 SVG 徽章（`tokens badge`）与 `term`/`md`/`1200×630 SVG`/`json` 周期回顾（`tokens wrapped`），不含提示词、仓库名、路径或会话 ID。
- **零依赖本地只读 MCP v3.2 服务器（`tokens mcp`）** — 通过 stdio JSON-RPC 2.0 暴露 **9 个只读工具**（含 `tokens_budget_status`、`tokens_period_diff`、`tokens_compare_models`、`tokens_cost_audit`、`tokens_project_breakdown`）、**7 个 `tokens://*` Resources**（含 `tokens://summary/month`、`tokens://projects/top`）与 **4 个双语 Prompts**，全程零联网、不写缓存。
- **预算、离线告警、CI 门禁、项目排行、审计与模型模拟** — 预览或写入离线预算上限（`tokens budget set --dry-run`）、查看月末预测与建议值（`tokens budget status --forecast --suggest`）、离线查询/回测烧钱告警及防 SSRF Webhook 预览（`tokens alerts status | simulate | preview`，零联网）、CI / 定时任务门禁（`tokens budget check`，退出码 `10`/`11`）、快速仓库花费排行（`tokens projects`）、定位花费变化与缓存 ROI（`tokens audit --cache-roi`、`tokens diff`、`tokens digest --compare`）、终端实时监视 `/api/line`（`tokens watch --compact --summary`），并离线回放候选模型或混合配比（`tokens compare --mix | --cache-sweep | --optimize | --plan-roi`）。
- **12 个可逆生态接入目标（`tokens setup`）** — 安全接入 `claude-statusline`、`starship`、`tmux`、`swiftbar`、`raycast`、`sketchybar`、`waybar`、`mcp-claude`、`mcp-cursor`、`mcp-codex`、`mcp-gemini`、`mcp-windsurf`，统一支持 `--dry-run`、`--uninstall`、`0600` 备份与冲突保护。
- **看清花费换来了什么（`tokens outcomes`）** — 只读分析 git 历史，计算提交数、每 `$1` 的 7 天留存代码行、返工税与模型/工具性价比对比；仓库有 `.taskboard/` 时可选对接 [agent-taskboard](https://github.com/LingXi-fur/agent-taskboard) 按精确 `[from, to)` 会话段核算任务成本。
- **离线自定义定价覆写与动态公开价目表（`tokens pricing`）** — 默认内嵌官方 USD 参考价（零联网）。支持 `tokens pricing override set <model> --free`（`0600` 本地写入，覆盖 CLI 与看板并显示 `本地覆写` 徽标，并在 `tokens serve` 单价弹窗内支持一键`设为免费` / `同步到 CLI` / `移除 CLI 覆写`），也可显式运行 `tokens pricing update` 或在 `tokens serve` 中点击**拉取公开价目表**拉取整表静态 JSON（**无 query 参数、绝不上传模型名**）；设 `TOKENS_OFFLINE=1` 可禁用下载。 [定价排查指南](docs/zh/pricing-troubleshooting.md)

### 在实时看板里看本轮用了多少

**想让电脑空闲时少干点活？** 运行 `./run serve --on-demand --interval 600 --open`。首次访问时开始扫描。以后每次检查完成，等 10 分钟后再有人访问看板或读取接口时检查。提醒也会等到检查时才计算。持续调用接口的客户端仍会触发检查。[查看按需刷新说明](https://lingxi-fur.github.io/tokens/zh/dashboard.html#on-demand)

在带此功能的源码目录运行 `./run serve --open`，点 **本轮用量 → 开始计量**。下一次完整扫描后，就能按工具、模型或日期看 Token、调用次数和缓存读取。点 **结束计量** 可锁定结果。把地址末尾的 `/?meter=1` 加入书签，可以直接打开面板，打开时不会自动开始计量。

忘记点开始？选 **回看**，比较最近 15 分钟、1 小时或 3 小时和前一个等长时段。点开柱状图，再展开峰值所在的 5 分钟，可看到哪些工具和模型在用。点 **看增减**，按变化大小找出哪些工具或模型多用了、哪些少用了。展开一行可核对上段和本段的数字。同时运行多个工具时，可在面板内按工具和模型组合筛选。复制与 CSV 跟随筛选，保存的起点仍覆盖全部来源。用量分项完整时，可点 **用量小票** 预览和保存 PNG，图片省略工具、模型、金额和时间戳。

面板复用全部采集来源的完整扫描，不增加轮询或服务端写入。其他并行任务、迟到的记录都可能影响结果。浏览器只为当前站点保留这一轮。[统计口径、导出与清除](https://lingxi-fur.github.io/tokens/zh/dashboard.html#meter)

在 **显示设置 → 反馈** 中选择入口，或从命令面板搜索「反馈」。[GitHub 问题与建议](https://github.com/LingXi-fur/tokens/issues) 公开可见。看板只在你选择链接后打开 GitHub，不会附带使用数据。安全问题请[私下报告](https://github.com/LingXi-fur/tokens/security/advisories/new)。

## 命令一览

| 命令 | 用途 |
|---|---|
| `tokens day \| week \| month \| all` | 终端统计报告，附 14 周期迷你走势图（支持 `--since 7d`、`--until`、`--source`、`--lang`）。 |
| `tokens serve --open` / `dashboard` | 本机回环液态玻璃实时看板（`127.0.0.1`，默认 `300` 秒）或离线 HTML 快照（`--anonymize`）。 |
| `tokens demo --open` / `watch` | 合成数据演示看板，或终端实时监视本机 `/api/line`（`--once`、`--compact`、`watch --summary`、`--demo`）。 |
| `tokens heatmap` / `badge` / `wrapped` | 自适应 GitHub README SVG 热力图（`4–52` 周）、Shields.io 风格徽章与隐私安全 `term`/`md`/`svg`/`json` 回顾。 |
| `tokens card` / `compare` / `projects` | 1200×630 SVG 摘要卡、离线模型成本模拟（`--mix`、`--cache-sweep`、`--optimize`、`--plan-roi`），以及快速按项目目录名统计花费与 Token 排行榜（`--format term\|md\|json`）。 |
| `tokens mcp` | 零依赖、只读、零联网 stdio MCP v3.2 服务器（9 工具、7 `tokens://*` 资源、4 双语提示模板）。 |
| `tokens budget status \| set \| clear \| check` | 离线月/日预算（`0600`；`budget set --dry-run` 预览写入，`budget status --forecast --suggest` 查看预测与建议值）、看板水位线、`{budget}` 占位符与只读 CI 门禁（`--fail-on warn\|over`、`github-summary`）。 |
| `tokens alerts status \| simulate \| preview` | 纯离线只读烧钱告警状态、阈值回测（`--demo`、`--threshold`）与防 SSRF Webhook 预览（`generic\|slack\|discord\|feishu`，零 HTTP/DNS）。 |
| `tokens diff` / `audit` | 前后等长周期花费与效率对比、变化归因审计与缓存 ROI 评分（`--cache-roi`、`--period day\|week\|month`、`--markdown`、`--json`、`--anonymize`）。 |
| `tokens setup <target>` | 12 个可逆接入目标（`claude-statusline`、`starship`、`tmux`、`swiftbar`、`raycast`、`sketchybar`、`waybar`、`mcp-claude\|cursor\|codex\|gemini\|windsurf`）。 |
| `tokens pricing update \| search \| override \| status \| clear` | 管理本地自定义/`--free` 单价覆写（`pricing override diff <file>` 只读差异预览）与可选公开 USD 价目表缓存（`pricing-catalog-v1.json`）。 |
| `tokens outcomes` / `quota` | 只读统计 git 提交与每 `$1` 7 天留存行；统一订阅额度窗口，支持路由建议（`quota --route [--exclude]`）与官方安全批量预算（`quota --batch-budget [--safety-margin]`、`--markdown`）。 |
| `tokens line` / `top` / `digest` | 经 `/api/line` 输出一行状态栏摘要、最烧钱会话排行与 ≤30 行 Markdown 摘要（`digest --compare` 支持相邻等长周期对比）。 |
| `tokens export` / `completion` | 多格式导出（`--format csv\|json\|jsonl\|md`，原子写入）与零依赖 `bash\|zsh\|fish` 自动补全。 |
| `tokens doctor` / `service` | 环境、定价、预算、MCP 注册、9 源路径体检（`doctor --paths`）与 CCR SQLite/WAL 专项诊断（`doctor --ccr`，均支持 `--markdown`/`--json`），以及开机自启后台服务。 |

完整参数、相对日期别名、`--json` 输出稳定性说明与示例见[中文 CLI 参考](https://lingxi-fur.github.io/tokens/zh/cli.html)。

## 支持的数据源

| 来源 | 默认本地路径 | 项目数据 | 会话数据 | 计数说明 |
|---|---|---:|---:|---|
| Claude Code | `~/.claude/projects/**/*.jsonl` | 有 | 有 | `input + output + cache read + cache write`。 |
| Gemini CLI | `~/.gemini/tmp/*/chats/session-*.jsonl`、`.json`、子代理 | 通常无 | 有 | 优先 `tokens.total` 与 `.jsonl`，按消息 ID 去重。 |
| Codex | `~/.codex/{sessions,archived_sessions}/**/rollout-*.jsonl[.zst]` | 通常无 | 通常无 | cached input 已含在 `input`、reasoning 已含在 `output`（`.zst` 需本机 `zstd`）。 |
| OpenCode | `~/.local/share/opencode/opencode.db`（SQLite，`XDG_DATA_HOME`） | 有 | 有 | `input + output + reasoning + cache read + cache write`；只读查询，不读正文。 |
| Antigravity | `~/.gemini/antigravity{,-cli}/conversations/*.db` | 推断 | 有 | `input + output + cache read`（思考含在 `output`）；只读；按文件/cwd 证据推断仓库。 |
| Cline / Roo / Kilo Code | VS Code / Insiders / Cursor / Windsurf / VSCodium `globalStorage/*/tasks/*/ui_messages.json`（15 根目录） | 无 | 有 | `input + output + cache read + cache write`；仅读 `api_req_started` 元数据（覆盖：`TOKENS_CLINE_DIR`）。 |
| Pi | `~/.pi/agent/sessions/**/*.jsonl`（`PI_CODING_AGENT_DIR`） | 无 | 有 | `input + output + cache read + cache write`；绝不读提示词、工具输出或 `cwd`。 |
| Qwen Code | `~/.qwen/tmp/**/chats/session-*.json`、`usage/token-usage-*.jsonl`（`TOKENS_QWEN_DIR` / `QWEN_HOME`） | 无 | 有 | 对齐 Gemini CLI 与 DashScope/OpenAI 用量语义并跨格式去重；绝不读提示词或 `cwd`。 |
| Claude Code Router (`ccr`) | `~/.claude-code-router/app-data/usage.sqlite`（SQLite，`TOKENS_CCR_DB`） | 无 | 无 | `input + output + cache read + cache write`（只读 `mode=ro`）；覆盖 GLM / DeepSeek / 自定义 OpenAI 兼容网关路由。默认跳过 `/v1/messages` 避免与 Claude Code 重复计数（`TOKENS_CCR_INCLUDE_ANTHROPIC=1` 包含全部）。 |

非 git 项目目录可通过 `TOKENS_PROJECT_ROOTS` 归组。各来源字段语义见[计费基础](https://lingxi-fur.github.io/tokens/zh/billing-basics.html)，项目结构见[架构说明](https://lingxi-fur.github.io/tokens/zh/architecture.html)。

## 隐私与安全

- **默认完全本地：** 日志读取、聚合、回环服务（仅 `127.0.0.1`）、`tokens mcp`、`tokens heatmap`、`tokens badge`、`tokens wrapped` 与导出无需账号、后端或遥测。核心逻辑基于 Python 标准库（Windows 另需 `tzdata`）。
- **报告省略对话正文：** 缓存、报告、`--json` 输出、`/api/line`、`tokens mcp`、分享卡片、Cline 家族解析器与 Pi 解析器均不含对话正文、文件内容或 API 密钥，并由端到端隐私金丝雀测试守护。
- **公开价目表默认零联网：** 除非手动运行 `tokens pricing update`、在 `tokens serve` 中点击**拉取公开价目表**或显式开启 `tk-pricing-sync-v1`，否则不会下载公开价格。下载整表时不传查询参数或模型名。设 `TOKENS_OFFLINE=1` 可禁止下载价目表，另设 `TOKENS_QUOTA_DISABLE_CLI=1` 可停用 Antigravity 的 `agy usage` 查询。
- **如实标注口径：** `tokens dashboard --anonymize` 为假名化（不是保证完全匿名）。Cache Read 表示缓存读取量，不等同确认的货币节省。费用为官方参考或手填估算，非渠道实际账单。
- **加固的回环服务：** `tokens serve` 内置单连接读超时、请求行/请求头上限、`Sec-Fetch-Site` 跨站拦截，以及 `POST /api/pricing/refresh` 的 `X-Tokens-Request: 1` CSRF 校验。

缓存位置、浏览器 `localStorage` 键名与安全边界详述见[数据与隐私](https://lingxi-fur.github.io/tokens/zh/data-and-privacy.html)。

## 文档导航

- [在线 Demo（合成数据）](https://lingxi-fur.github.io/tokens/demo/?lang=zh)
- [快速开始](https://lingxi-fur.github.io/tokens/zh/getting-started.html)
- [Dashboard 指南](https://lingxi-fur.github.io/tokens/zh/dashboard.html)（液态玻璃 UI、预算水位线、BigInt 回放、额度环、2× PNG 分享卡、深度分析、Token 山境）
- [CLI 参考](https://lingxi-fur.github.io/tokens/zh/cli.html)
- [计费基础](https://lingxi-fur.github.io/tokens/zh/billing-basics.html) · [数据与隐私](https://lingxi-fur.github.io/tokens/zh/data-and-privacy.html) · [架构说明](https://lingxi-fur.github.io/tokens/zh/architecture.html) · [FAQ](https://lingxi-fur.github.io/tokens/zh/faq.html)
- [0.6.0 发布说明](https://github.com/LingXi-fur/tokens/blob/main/docs/release-notes-0.6.0.zh-CN.md) · [0.5.0 发布说明](https://github.com/LingXi-fur/tokens/blob/main/docs/release-notes-0.5.0.zh-CN.md) · [0.4.2](https://github.com/LingXi-fur/tokens/blob/main/docs/release-notes-0.4.2.zh-CN.md) · [更新日志](https://github.com/LingXi-fur/tokens/blob/main/CHANGELOG.md)

## 开发与测试

运行完整测试集（含 JavaScript 核心契约测试）需要 Python 3.9+ 与 **Node.js 22+**。协作规范与命令见 [CONTRIBUTING.md](https://github.com/LingXi-fur/tokens/blob/main/CONTRIBUTING.md)。

```sh
PYTHONPATH=src python3 -m unittest discover -s tests
```

## 许可证

[MIT](https://github.com/LingXi-fur/tokens/blob/main/LICENSE)
