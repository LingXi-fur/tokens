# tokens 0.6.0 发布说明（草案）

> **草案说明：** 目标版本 `v0.6.0`。本文汇总基于 `v0.5.0` 的完整统一里程碑（`#144`–`#175`，共 32 项能力），在 `v0.6.0` 正式打标前仍可能修订。

`tokens` 0.6.0 带来 **8 个本地自动发现数据源**（新增 `pi` 与 `qwen`）、**全链路（CLI + 看板 BigInt + 实时单价弹窗一键同步）离线自定义与 `--free` 免费模型定价覆写**、**快速项目花费排行 `tokens projects`**、配备**只读预算水位线**与 **BigInt 模型费用回放**的 **Apple 液态玻璃 Bento 看板**、**适合 GitHub README 的自适应热力图与徽章**、**只读 MCP v3.2 服务**（9 工具 + 7 资源 + 4 双语提示模板）、**12 个可逆生态接入目标**以及 **CI 预算门禁**，全程保持本地零联网扫描。

> **继承自 `v0.5.0`：** 完整保留 `v0.5.0` 全部能力（Cline / Roo Code 来源、零依赖 `tokens mcp` stdio 服务、离线 `tokens budget`、`tokens diff`、Starship / tmux 接入、2× Retina PNG 分享卡、公开价目表 v2 及每周 PR-only 校验刷新工作流）。

## 亮点

- **Apple 液态玻璃界面 Phase 1 + 2 + 3（`#150`、`#151`、`#166`）。** 底部浮动液态玻璃坞、`⌘K` / `Ctrl+K` 命令面板、KPI 滚动过渡与同步边缘光束、三材质 3D 倾斜 2× Retina PNG 分享卡（`液态玻璃` / `钛金属` / `极简墨`）、发光额度环、指针边缘高光、工具聚焦压暗，以及**只读每日预算水位线**与**坞内预算胶囊**（仅传数值白名单 `budget_targets`，在 `demo`、`anonymize` 与非 USD 货币下诚实隐藏）。
- **精确 BigInt 模型费用回放（`#160`）。** 看板内嵌「换个模型，费用会变多少？」交互面板（`#bento-replay-panel`，`replay.js` / `TokensReplay`），使用纯 `BigInt` 定点运算（分母 `10^12`，零浮点、零联网、零存储、零 `innerHTML`），另附独立示例 `examples/week-lab.html`。
- **第 7 与第 8 个本地数据源：`pi`（`pi-coding-agent`，`#163`）与 `qwen`（`QwenLM/qwen-code`，`#169`）。** 自动发现 `~/.pi/agent/sessions/**/*.jsonl`（`$PI_CODING_AGENT_DIR`）以及 `~/.qwen/tmp/**/chats/session-*.json` + `usage/token-usage-*.jsonl`（`$TOKENS_QWEN_DIR` / `$QWEN_HOME`），仅解析 token 与模型元数据，绝不读取提示词、助手正文、工具输出或 `cwd`。
- **全链路离线自定义与 `--free` 免费模型定价覆写（`tokens pricing override`，`#168`、`#171`、`#173`、`#174`）。** 通过 `set`/`list`/`remove`/`clear`（`0600` 原子写入 `pricing-overrides-v1.json`）为预览/内部/本地模型配置自定义每百万 token 美元单价或 `--free` 免费单价；看板纯 BigInt 优先级同步对齐（`页面手改 > 本地覆写 > 内置参考 > 公开目录`）并展示克制的 `本地覆写` 徽标；在非匿名实时 `tokens serve` 单价弹窗内支持一键`设为免费` / `同步到 CLI` / `移除 CLI 覆写`（仅限回环 `POST /api/pricing/overrides` 与 `X-Tokens-Request: 1`，`--anonymize` 下返回 `403`），严格隔离 `demo`/`anonymize`，并在 `tokens doctor` 与 `tokens mcp` 只读呈现状态。
- **快速项目花费与 Token 排行榜（`tokens projects`，`#172`）。** 不运行 `git blame`，直接按项目目录名秒级汇总花费、占比、Token、缓存读、主工具与主模型（支持 `--period` / `--since` / `--until`、`--sort cost|tokens|calls`、`--limit 1..100`、`--format term|md|json`、`--anonymize`、`--demo`）。
- **`tokens mcp` v3.2（`#147`、`#158`、`#162`、`#173`、`#175`）。** 严格只读、零联网、不写缓存的 stdio MCP 服务，暴露 **9 个只读工具**（新增 `tokens_budget_status`、`tokens_period_diff`、`tokens_compare_models`、`tokens_cost_audit` 与默认匿名的 `tokens_project_breakdown`）、**7 个 `tokens://*` Resources**（含 `tokens://summary/month`、`tokens://projects/top` 以及 `tokens://pricing/health` 中的 `user_overrides_count`）、**4 个双语 Prompts**（新增 `project-spend-breakdown`），全量支持含 `qwen` 与 `pi` 在内的 8 个本地数据源。
- **跨互审全量精修加固（`#167`）。** `examples/week-lab.html` 彻底清零 `innerHTML`、`watch`/`audit` 增加 Windows `cp1252` 安全兜底、严格 ASCII 数字与时区校验、`${HOME:-}` 安全脚本与高对比度水位线徽章背景。
- **Cline 家族自动发现扩展至 15 个根目录（`#145`）。** 在 VS Code、Cline 与 Roo Code 基础上新增 **Kilo Code**（`kilocode.kilo-code`）与 4 个 VS Code 分支编辑器（**VS Code Insiders**、**Cursor**、**Windsurf**、**VSCodium**），严格保持仅读 `api_req_started` 元数据的隐私边界。
- **自适应 GitHub README SVG 热力图（`tokens heatmap`，`#161`）。** 零联网贡献热力图（`4–52` 周，`auto`/`light`/`dark`/`glass` 主题，原子写入 SVG 或 schema-1 JSON），适配 GitHub 主页与仓库明暗模式。
- **本地 Shields.io 风格 SVG 徽章（`tokens badge`，`#144`）。** 零联网生成 `flat` / `pill` 风格 SVG 徽章，覆盖 `tokens`、`cost`、`cache`、`streak`，待定价如实显示。
- **本地隐私安全编码回顾（`tokens wrapped`，`#149`）。** 支持 `week` / `month` / `year` / `all` 窗口与终端表格、GFM Markdown、`1200×630` Bento SVG 及稳定 JSON，绝不读取提示词、仓库名、路径或会话 ID。
- **终端实时监视器（`tokens watch`，`#157`）。** 轮询本机回环 `tokens serve` 的 `/api/line` 快照（支持 `--port`、`--interval`、`--once`、`--demo`、`--lang`）。
- **费用与缓存变化审计（`tokens audit`，`#158`）。** 复用 `tokens diff` 同等窗口拆解花费与缓存变化，底层由 `audit_core.py` 驱动并接入 MCP `tokens_cost_audit`（默认 `anonymize=True`）。
- **离线模型成本模拟器（`tokens compare`，`#155`）。** 将真实本地 `input` / `output` / `cache_read` / `cache_write` / `reasoning` 负载回放到候选模型，缺费率项诚实标注 `部分估算`。
- **CI / 定时任务 / pre-push 预算门禁（`tokens budget check`，`#164`）。** 只读退出码门禁（超限 `11`、预警 `10`、未配置 `2` 或 `--allow-unconfigured` 放行），支持临时 `--monthly`/`--daily`/`--warn` 与 `--format term|json|github-summary`。
- **12 个可逆一键接入目标（`tokens setup`，`#148`、`#159`、`#165`）。** 在 `claude-statusline`、`starship`、`tmux` 之外新增 `mcp-claude`、`mcp-cursor`、`mcp-codex`、`mcp-gemini`、`mcp-windsurf`、`swiftbar`、`raycast`、`sketchybar`、`waybar`，统一具备 `--dry-run`、`--uninstall`、`0600` 备份与冲突保护。
- **`tokens doctor` 生态健康检查（`#152`、`#173`）、零依赖 Shell 自动补全（`tokens completion`，`#154`）、多格式导出（`tokens export --format csv|json|jsonl|md`，`#156`）与离线 Homebrew Formula 生成校验器（`scripts/build_homebrew_formula.py`，`#146`）。**

## 新增功能详情

### Apple 液态玻璃看板（`#150`、`#151`、`#166`）

- **Phase 1（`#150`）：**
  - **底部浮动液态玻璃坞（`#bento-glass-dock`）：** 在 Bento 主看板向下滚动超过 `140px` 后显现（进入深度分析或打开弹窗时自动隐藏），展示当前范围花费或 Token、有效上报窗口微额度胶囊、快捷范围（`7天`/`30天`/`全部`）、`⌘K` 与分享按钮，并在 `≤520px` 窄屏自动收敛。
  - **`⌘K` / `Ctrl+K` 命令面板（`#tk-cmdk-modal`）：** 中英文模糊搜索范围、主题、语言、2× PNG 分享卡、设置单价、拉取公开价目表（仅实时模式）、复制 `tokens mcp` 配置、切换 Token 山境、打开深度分析、工具筛选与模型单价跳转（自动预填搜索框）。支持 `↑`/`↓`/`Enter`/`Esc`、焦点陷阱与关闭后焦点恢复。
  - **KPI 滚动过渡与同步边缘光束：** 总 Token 使用 `220ms` `tabular-nums` 垂直滚动过渡；主卡片边缘光束仅在拉取公开价目表或实时 `syncing` / `scanning` / `prepare` 状态下开启。
  - **三材质全息 3D 倾斜 2× Retina 分享卡：** `液态玻璃`（默认）、`钛金属`、`极简墨`三种材质（支持深浅外观），本地导出 `1200×630` 逻辑（`2400×1260` 像素）PNG，零路径/提示词/会话 ID。极简墨与减少动效模式下禁用倾斜与光泽。
- **Phase 2（`#151`）：** Apple Watch 质感发光额度环（仅对活跃官方环施加柔和微光：正常偏蓝、`≥80%` 偏琥珀，过期灰环与空轨道绝不发光）、超微弱指针边缘高光（触控端与减少动效禁用）以及工具聚焦压暗。
- **Phase 3（`#166`）：**
  - **只读每日预算水位线（`#bento-budget-waterline`）：** 基于严格数值白名单 `budget_targets`（仅含 `monthly_usd`、`daily_usd`、`warn_percent`，绝无 `config_path` 或 `updated_at`）在每日趋势图上叠加每日 USD 预算目标线；当 `daily_usd > 3× peak` 时启用顶置胶囊（`.is-capped`）防止柱体被压扁，峰值超标时切换警示色。
  - **坞内预算胶囊（`#dock-budget-pill`）：** 在浮动坞内展示月/日预算使用率与预警/超限色调，点击可跳回主花费卡片。
  - **诚实边界：** `demo` 与 `anonymize` 模式下强制为 `None`；由于看板不自动换算汇率，非 USD 货币视图诚实隐藏水位线与胶囊。
- **无障碍降级：** 完整支持 `prefers-reduced-motion` 与 `prefers-reduced-transparency` / `forced-colors`（退回不透明纯色表面并移除 `backdrop-filter`）。

### BigInt 模型费用回放与周报实验室（`#160`）

- **`replay.js`（`globalThis.TokensReplay = { render, calculate }`）：** 紧随 `cost_core.js` 加载的无副作用经典 IIFE，纯 `BigInt` 定点运算（分母 `10^12`，费率倍率 `10^6`）——零浮点、零联网、零 `innerHTML`、零持久化存储、零 `eval`。
- **看板内嵌面板（`#bento-replay-panel`）：** Bento 主看板内的可展开「换个模型，费用会变多少？」对照面板，直接用当前真实负载测算候选模型花费。
- **独立示例页（`examples/week-lab.html`）：** 自包含中文周报与模型回放实验页，演示本地 BigInt 成本对比交互。

### 第 7 与第 8 个数据源：`pi`（`#163`）与 `qwen`（`#169`）

- **`pi`（`pi-coding-agent`，`#163`）：** `--source auto` 自动扫描 `~/.pi/agent/sessions/**/*.jsonl`（或 `$PI_CODING_AGENT_DIR/sessions` 及 `$PI_CODING_AGENT_DIR`），解析助手消息中的 `input`、`output`、`cache_read`、`cache_write` 并生成 schema-1 计费证据。
- **`qwen`（`QwenLM/qwen-code`，`#169`）：** 自动发现 `~/.qwen/tmp/**/chats/session-*.json` 与 `usage/token-usage-*.jsonl`（支持 `$TOKENS_QWEN_DIR` 或 `$QWEN_HOME` 覆盖），去重并保留 schema-1 计费证据。
- **严格隐私：** 绝不读取、复制或保存提示词/助手正文、思考块、工具调用、工具输出及 `cwd`；`pi` 与 `qwen` 均无本地额度信号。

### 本地定价覆写与实时单价弹窗一键同步（`#168`、`#171`、`#174`）

- **CLI 管理（`tokens pricing override set|list|remove|clear`，`#168`）：** 纯离线管理每百万 token 美元自定义单价或 `--free`（`$0/$0`）免费模型单价，以 `0600` 权限原子写入 `pricing-overrides-v1.json`。
- **看板纯 BigInt 优先级对齐（`#171`）：** 严格遵循 `页面手改 > 本地覆写 > 内置参考 > 公开目录`，展示克制的 `本地覆写` / `Override` 徽标，严格隔离 `demo` 与 `anonymize`。
- **实时单价弹窗一键同步 CLI（`#174`）：** 在非匿名实时 `tokens serve` 中，`#cost-modal` 新增一键`设为免费`、`同步到 CLI` 与 `移除 CLI 覆写` 按钮，底层调用仅限回环的 `POST /api/pricing/overrides`（校验 `X-Tokens-Request: 1`、`Sec-Fetch-Site` 与回环 `Host`/`Origin`，`--anonymize` 下返回 `403`，超过 `4096` 字节返回 `413`，写入后立即内存刷新 `/api/snapshot` 无需重扫全盘日志）。

### 快速项目花费排行榜（`tokens projects`，`#172`）

- 不启动 `git` 子进程，按项目目录名秒级汇总花费、Token、调用次数、缓存读占比、主工具与主模型（支持 `--period {day,week,month,all}`、`--since`/`--until`、`--sort {cost,tokens,calls}`、`--limit 1..100`、`--format {term,md,json}`、`--anonymize`、`--demo`、`--source`、`--timezone`、`--lang`）。

### Cline 家族 15 根目录自动发现（`#145`）

- **3 个扩展 × 5 个编辑器：** Cline（`saoudrizwan.claude-dev`）、Roo Code（`rooveterinaryinc.roo-cline`）与 **Kilo Code**（`kilocode.kilo-code`），覆盖 **VS Code**、**VS Code Insiders**、**Cursor**、**Windsurf** 与 **VSCodium**。
- 跨平台解析并通过 `os.path.realpath` 去重；非空 `TOKENS_CLINE_DIR` 覆盖全部 15 个默认根目录；仅解析 `say == "api_req_started"` 元数据。

### 自适应 SVG 热力图（`tokens heatmap`，`#161`）

- **纯标准库、零联网贡献热力图**，适合直接嵌入 GitHub 主页与项目 README：
  - `--weeks 4..52`（默认 `20`）、`--theme {auto,light,dark,glass}`（默认 `auto`，通过 `prefers-color-scheme` 自动适配 GitHub 深浅主题）
  - `--source SOURCE`（可重复）、`--timezone ZONE`、`--lang {en,zh}`、`--output PATH`（原子写入或 `-` 输出至 stdout）、`--json`（schema 1）、`--demo`、`--no-cache`。
- 不含提示词、仓库名、路径或会话 ID。

### SVG 徽章（`tokens badge`，`#144`）

- `--metric {tokens,cost,cache,streak}`（默认 `tokens`）、`--period {day,week,month,all}`（默认 `month`）、`--style {flat,pill}`、`--theme {dark,light}`、`--label TEXT`（自动 XML 转义与中英文宽度估算）、`--source`、`--demo`、`--output PATH`、`--json`、`--lang`、`--timezone`、`--no-cache`。
- 有请求但全部待定价时显示 `待定价` / `unpriced`（仅 0 请求时显示 `$0.00`）；兼容 Windows `cp1252`。

### 本地隐私安全编码回顾（`tokens wrapped`，`#149`）

- `--period {week,month,year,all}`（默认 `year`）、`--format {term,md,svg,json}`、`--theme {dark,light}`、`--source`、`--demo`、`--anonymize`、`--output PATH`、`--lang`、`--timezone`、`--no-cache`。
- 终端回顾卡（东亚宽度对齐 + `cp1252` ASCII 回退）、转义 GFM Markdown、`1200×630` 四卡 Bento SVG（零外部字体 / URL / `<script>` / `<image>` / 模糊滤镜）与稳定 JSON（`schema: 1`）。绝不输出提示词、仓库名、路径或会话 ID。

### 终端实时监视器（`tokens watch`，`#157`）

- 轮询本机回环 `tokens serve` 的 `/api/line` 快照（`--port` 默认 `8765`、`--interval` 默认 `3` 秒、`--once` 单帧退出、`--demo` 全离线合成模式、`--lang {en,zh}`）。

### 费用与缓存变化审计（`tokens audit`，`#158`）

- 与 `tokens diff` 复用同等时间窗口（`--period {day,week,month}`、`--source`、`--timezone`、`--demo`、`--json`、`--anonymize`、`--lang {en,zh}`），定位花费与缓存变化驱动因素。
- 同步通过 MCP 工具 `tokens_cost_audit` 暴露，默认开启 `anonymize=True`。

### 离线模型成本模拟器（`tokens compare`，`#155`）

- 离线将本地真实 `input`、`output`、`cache_read`、`cache_write` 与 `reasoning` 负载回放到候选模型（`--period {day,week,month,all}`、可重复 `--models M1,M2,...`、`--source`、`--format {term,md,json}`、`--demo`、`--lang`、`--timezone`、`--no-cache`）。
- 缺费率项标记 `complete: false` 并显示 `部分估算（...）` / `partial (...)`，绝不假装 `$0`。

### CI / Pre-Push 预算门禁（`tokens budget check`，`#164`）

- 严格只读预算校验门禁，返回稳定退出码：`0` 正常、`10` 预警（`--fail-on warn`）、`11` 超限（默认 `--fail-on over`）、`2` 未配置（传 `--allow-unconfigured` 可退出 `0`）。
- 支持临时 `--monthly USD`、`--daily USD`、`--warn PCT`（绝不写入配置文件）、`--format {term,json,github-summary}`、`--json`、`--demo`、`--source`、`--timezone` 与 `--lang {en,zh}`。

### 本地 MCP 服务器 v3.2（`#147`、`#158`、`#162`、`#173`、`#175`）

- **9 个严格只读、零联网、不写缓存工具：**
  1. `tokens_usage_summary`
  2. `tokens_daily_usage`
  3. `tokens_quota_status`
  4. `tokens_pricing_status`
  5. `tokens_budget_status`（`timezone?`、`source?`；剥离 `config_path`）
  6. `tokens_period_diff`（`period?`、`source?`、`timezone?`、`anonymize?`）
  7. `tokens_compare_models`（离线模型负载对比估算）
  8. `tokens_cost_audit`（周期费用与缓存审计；默认 `anonymize=True`）
  9. `tokens_project_breakdown`（纯离线快速项目花费排行，不启动 `git` 子进程；默认 `anonymize=True`）
- **7 个 `tokens://*` Resources：** `tokens://summary/today`、`tokens://summary/week`、`tokens://summary/month`、`tokens://budget/status`、`tokens://models/top`、`tokens://pricing/health`（含 `user_overrides_count`）、`tokens://projects/top`（`anonymize=True`）。
- **4 个双语 Prompts：** `weekly-spend-review`、`model-switch-advisor`、`budget-health-check`、`project-spend-breakdown`。
- 所有 `source` 描述已统一包含全部 8 个来源（含 `pi` 与 `qwen`）。

### 12 个可逆生态接入目标（`tokens setup`，`#148`、`#159`、`#165`）

- **状态栏与菜单栏：** `claude-statusline`、`starship`、`tmux`、**`swiftbar`**（`tokens.5m.sh`，`TOKENS_SWIFTBAR_DIR`）、**`raycast`**（`tokens-summary.sh`，`TOKENS_RAYCAST_DIR`）、**`sketchybar`**（`tokens.sh`，`TOKENS_SKETCHYBAR_DIR`）、**`waybar`**（`tokens-waybar.sh`，`TOKENS_WAYBAR_DIR`）。
- **只读 MCP 客户端注册：** **`mcp-claude`**（`TOKENS_CLAUDE_MCP_CONFIG` / `CLAUDE_CONFIG_DIR`）、**`mcp-cursor`**（`TOKENS_CURSOR_MCP_CONFIG`）、**`mcp-codex`**（`TOKENS_CODEX_CONFIG` / `CODEX_HOME`）、**`mcp-gemini`**（`TOKENS_GEMINI_SETTINGS`）、**`mcp-windsurf`**（`TOKENS_WINDSURF_MCP_CONFIG`）。
- 统一安全机制：`--dry-run`、`--uninstall`、`--force`、`--print`、`--json`、`--lang {en,zh}`、`0600` 时间戳备份、原子写入、兄弟键保留、冲突保护与不泄密 diff。

### 健康检查、自动补全、多格式导出与 Homebrew（`#146`、`#152`、`#154`、`#156`）

- **`tokens doctor`（`#152`）：** 纯只读新增 `budget`、`mcp_integrations` 与 `cline_editors` 计数检查，零原始路径、兄弟服务名或密钥泄露。
- **`tokens completion {bash,zsh,fish}`（`#154`）：** 零依赖输出补全脚本，覆盖全部 29 个顶层命令、嵌套子动作、参数及可选值（含 `pi`、`qwen`、`projects`、`pricing override` 与 `export --format`）。
- **`tokens export --format {csv,json,jsonl,md}`（`#156`）：** 在 RFC 4180 CSV 与无 BOM JSONL 外新增结构化 JSON 信封与转义 GFM Markdown 表格（`sessions` 省略 `project_path`；兼容 `--csv`/`--jsonl`，混用退出码 `2`）。
- **`scripts/build_homebrew_formula.py`（`#146`）：** 纯标准库离线生成与 `--check` 校验 `class AiCliTokens < Formula`（含 `Language::Python::Virtualenv` 与 Ruby 块配对校验）。

## 升级说明

- **`#144`–`#175` 无破坏性 CLI 参数变更或缓存版本提升**；`v0.5.0` 的全部 MCP 工具名与 `export --csv`/`--jsonl` 保持向后兼容。
- **升级后请重启 `tokens serve`**，以启用液态玻璃 Phase 1–3、`replay.js`、每日预算水位线、回环 `POST /api/pricing/overrides` 单价弹窗同步及扩展后的自动发现（`pi`、`qwen` 与 15 个 Cline 家族根目录）。
- **新增可选环境变量：** `PI_CODING_AGENT_DIR`、`TOKENS_QWEN_DIR`、`QWEN_HOME`、`TOKENS_CLINE_DIR`（覆盖全部 15 个根目录）、`TOKENS_CLAUDE_MCP_CONFIG`、`TOKENS_CURSOR_MCP_CONFIG`、`TOKENS_CODEX_CONFIG`、`TOKENS_GEMINI_SETTINGS`、`TOKENS_WINDSURF_MCP_CONFIG`、`TOKENS_SWIFTBAR_DIR`、`TOKENS_RAYCAST_DIR`、`TOKENS_SKETCHYBAR_DIR`、`TOKENS_WAYBAR_DIR`。
- **版本号说明：** 预集成阶段 `pyproject.toml` 仍保留 `0.5.0`，待 `v0.6.0` 正式发版时统一更新。

## 已知限制

- **`pi`、`qwen`、Kilo Code、Cline 与 Roo Code 额度及 `cwd`：** 均不在本地保存订阅额度快照；`tokens quota` 如实报告无本地信号，且 `pi` 与 `qwen` 绝不保存 `cwd`。
- **每日预算水位线汇率：** 非 USD 货币视图诚实隐藏 USD 预算水位线与坞内预算胶囊，不自动猜测汇率。
- **`tokens mcp` 按设计保持严格只读：** 不会刷新价目表、调用 `agy usage` 或写入记录缓存（`use_cache=False`）。
- **参考价格为非约束性估算：** `tokens badge`、`tokens wrapped`、`tokens compare`、`tokens audit` 与 `tokens budget check` 继续将待定价模型明确标注为待定价，不会按 `$0.00` 猜测。
- **Homebrew Formula 脚本纯离线运行：** 需提供本地 `--sdist` 归档或显式 `--sha256` 摘要，不执行联网下载。
