# tokens 0.6.0 发布说明（草案）

> **草案说明：** 目标版本 `v0.6.0`。本文汇总已集成至 `helium/v051-next` 的变更（`#144`–`#156`），在 `v0.6.0` 正式打标前仍可能修订。

`tokens` 0.6.0 聚焦于**可公开分享的隐私安全视觉产物**、**更广泛的编辑器与 MCP 生态接入**、**分发打包就绪度**以及**克制精致的 Apple 液态玻璃 Bento 看板界面**，全程保持本地零联网扫描。

> **继承自 `v0.5.0`：** 完整保留 `v0.5.0` 全部能力（Cline / Roo Code 来源、零依赖 `tokens mcp` stdio 服务、离线 `tokens budget`、`tokens diff`、Starship / tmux 接入、2× Retina PNG 分享卡、公开价目表 v2 及每周 PR-only 校验刷新工作流）。

## 亮点

- **本地 Shields.io 风格 SVG 徽章（`tokens badge`）。** 零联网、隐私安全地生成 `flat` / `pill` 风格 SVG 徽章（及 `--json` 元数据），覆盖 `tokens`、`cost`、`cache`、`streak`，适合放进 GitHub 主页与项目 README，待定价如实显示（`#144`）。
- **Cline 家族自动发现扩展至 15 个根目录。** 在 VS Code、Cline 与 Roo Code 基础上新增 **Kilo Code**（`kilocode.kilo-code`）及 4 个 VS Code 分支编辑器（**VS Code Insiders**、**Cursor**、**Windsurf**、**VSCodium**），严格保持仅读 `api_req_started` 元数据的隐私边界（`#145`）。
- **离线 Homebrew Formula 生成与校验脚本（`scripts/build_homebrew_formula.py`）。** 纯标准库生成与 `--check` 校验可复现的 `ai-cli-tokens` Homebrew 公式（`#146`）。
- **`tokens mcp` v2（扩展至 6 个严格只读工具）。** 新增 `tokens_budget_status` 与 `tokens_period_diff`，全程不写缓存、隐藏 `config_path`，并支持 `anonymize` 模型假名化（`#147`）。
- **可逆一键注册 MCP（`tokens setup mcp-claude | mcp-cursor`）。** 安全管理 Claude Code 与 Cursor 配置中的 `mcpServers.tokens`，保留兄弟服务与顶层键、创建 `0600` 时间戳备份、拒绝冲突覆盖，且 `--dry-run` 仅 diff `mcpServers.tokens` 不泄露敏感键（`#148`）。
- **本地隐私安全编码回顾（`tokens wrapped`）。** 支持 `week` / `month` / `year` / `all` 四个窗口与终端表格、GFM Markdown、`1200×630` Bento SVG 及稳定 JSON 四种输出，绝不读取提示词、仓库名、路径或会话 ID（`#149`）。
- **克制精致的 Apple 液态玻璃看板 UI（`#150` + `#151`）。** 包含底部浮动液态玻璃坞、`⌘K` / `Ctrl+K` 命令面板、KPI 滚动过渡与同步边缘光束、三材质 3D 倾斜 2× Retina 分享卡（`液态玻璃` / `钛金属` / `极简墨`），以及第二阶段光学打磨（`#151`：发光额度环、指针边缘高光与工具聚焦压暗），全面支持减少动效与减少透明度降级。
- **`tokens doctor` 生态健康检查（`#152`）。** 纯只读、零联网、零敏感信息泄露地检查本地预算配置、Claude Code / Cursor MCP 注册状态与 Cline 家族多编辑器目录数量。
- **Shell Tab 自动补全（`tokens completion bash|zsh|fish`，`#154`）。** 零依赖直接向 stdout 输出补全脚本，覆盖全部顶层命令、嵌套子操作、参数与可选值。
- **离线模型成本模拟器（`tokens compare`，`#155`）。** 将真实本地 `input` / `output` / `cache_read` / `cache_write` / `reasoning` token 负载按官方参考价及本地缓存价目表回放到候选模型，诚实标注 `部分估算` 覆盖度。
- **多格式数据导出（`tokens export --format csv|json|jsonl|md`，`#156`）。** 在 RFC 4180 CSV 与无 BOM JSON Lines 基础上新增结构化 JSON 信封与转义规范的 GFM Markdown 表格（兼容原有 `--csv` / `--jsonl`）。

## 新增功能详情

### SVG 徽章（`#144`）

- **`tokens badge`：** 纯标准库、零联网 SVG 生成器，支持：
  - `--metric {tokens,cost,cache,streak}`（默认 `tokens`）
  - `--period {day,week,month,all}`（默认 `month`）
  - `--style {flat,pill}`（默认 `flat`，圆角 `rx=4`；`pill` 为 `rx=10`）
  - `--theme {dark,light}`（默认 `dark`）
  - `--label TEXT`（自动 XML 转义，含中英文宽度估算）
  - `--source SOURCE`（可重复）、`--demo`（确定性示例值，不扫本地日志）、`--output PATH`（原子写入，`-` 输出到 stdout）、`--json`（元数据 JSON）、`--lang {en,zh}`、`--timezone ZONE`、`--no-cache`。
- **诚实定价与 Windows 兼容：** 有请求但全部待定价时显示 `待定价` / `unpriced`（仅在 0 请求时显示 `$0.00`）；针对 Windows `cp1252` 环境自动重配非 UTF-8 stdio 编码。

### Kilo Code 与 VS Code 分支编辑器自动发现（`#145`）

- **3 个扩展 × 5 个编辑器（共 15 个候选任务根目录）：**
  - 扩展（`CLINE_EXTENSION_IDS`）：`saoudrizwan.claude-dev`（Cline）、`rooveterinaryinc.roo-cline`（Roo Code）、`kilocode.kilo-code`（Kilo Code）。
  - 编辑器（`CLINE_EDITOR_DIRS`）：`Code`、`Code - Insiders`、`Cursor`、`Windsurf`、`VSCodium`。
- **跨平台与符号链接去重：** 自动解析 macOS Application Support、Linux（`${XDG_CONFIG_HOME:-~/.config}`）与 Windows（`%APPDATA%`）下的 `User/globalStorage` 目录；通过 `os.path.realpath` 去重（macOS 与 Windows 大小写不敏感，Linux 保持区分大小写）；不存在的目录直接跳过，不调用 `os.scandir`。
- **隐私边界与覆盖不变：** 非空 `TOKENS_CLINE_DIR` 仍覆盖全部 15 个默认根目录。仅解析 `type == "say"`、`say == "api_req_started"` 元数据，绝不打开 `request` 正文或 `api_conversation_history.json`。

### 离线 Homebrew Formula 生成器（`#146`）

- **`scripts/build_homebrew_formula.py`：** 纯标准库、零联网工具，生成包含 `Language::Python::Virtualenv`、`depends_on "python@3.13"`、`virtualenv_install_with_resources` 与 `test do` 版本检查的 `class AiCliTokens < Formula`。
- **参数：** `--version X.Y.Z`、`--url HTTPS_URL`（禁止 query/fragment）、互斥的 `--sha256 HEX`（64 位十六进制）或离线 `--sdist PATH`（`.tar.gz`）、`--output PATH`（原子写入或 `-` 输出至 stdout），以及 `--check PATH`（离线校验类名、HTTPS 地址、单一 64 位 SHA256、`virtualenv_install_with_resources`、`test do`、Ruby 代码块配对及不含本机用户目录路径字面量）。
- 校验失败时输出单行 stderr 错误并以退出码 `2` 退出，兼容 Windows `cp1252`。

### 本地 MCP 服务器 v2（`#147`）

- **6 个严格只读、零联网工具**（完整向后兼容 `v0.5.0` 的 4 个工具：`tokens_usage_summary`、`tokens_daily_usage`、`tokens_quota_status`、`tokens_pricing_status`）：
  - **`tokens_budget_status`**（`timezone?`、`source?`）：复用 `budget_cli`（`use_cache=False`），返回月/日花费与预算上限、日均燃烧率、月末预测、`unpriced_tokens` 及 `source_filter`，剥离 `config_path` 防止本机路径泄露。
  - **`tokens_period_diff`**（`period?: "day"|"week"|"month"`、`source?`、`timezone?`、`anonymize?: bool`）：复用 `diff_cli`（`use_cache=False`），变动模型上限 15 个（`MAX_TOP_MODELS`）；开启 `anonymize` 时同时假名化 `model` 与 `label`。
- **参数校验与 Windows stdio：** 校验可选 IANA `timezone`（非法输入返回工具级 `isError: true`），并在 `PYTHONIOENCODING=cp1252` 下为 `--lang zh --help` 与 `--print-config` 配置 UTF-8 文本输出。

### 一键可逆注册 MCP（`#148`）

- **`tokens setup mcp-claude` 与 `tokens setup mcp-cursor`：**
  - `mcp-claude`：优先级为 `TOKENS_CLAUDE_MCP_CONFIG` > `CLAUDE_CONFIG_DIR/.claude.json` > `~/.claude.json`。
  - `mcp-cursor`：优先级为 `TOKENS_CURSOR_MCP_CONFIG` > `~/.cursor/mcp.json`。
- **参数：** `--dry-run`、`--uninstall`、`--force`、`--print`、`--command CMD`（默认 `tokens`，拒绝空值与控制字符）、`--json`、`--lang {en,zh}`。
- **安全保证：** 完整保留其他顶层键与兄弟 `mcpServers` 条目；修改已有文件前创建 `0600` 时间戳备份；原子写入保留现有 POSIX 权限（新建文件为 `0600`）；重复运行幂等零写入；无 `--force` 时拒绝覆盖非托管 `mcpServers.tokens`；拒绝损坏 JSON、非对象顶层 / `mcpServers` 与非法 UTF-8；`--dry-run` 仅 diff `mcpServers.tokens`，避免泄露兄弟服务的敏感环境变量。

### 本地隐私安全编码回顾（`#149`）

- **`tokens wrapped`：**
  - `--period {week,month,year,all}`（默认 `year`）
  - `--format {term,md,svg,json}`（默认 `term`）
  - `--theme {dark,light}`（默认 `dark`，用于 SVG）
  - `--source SOURCE`（可重复）、`--demo`（确定性合成种子，不扫日志）、`--anonymize`（假名化 `top_models`）、`--output PATH`（原子写入或 `-` 输出至 stdout）、`--lang {en,zh}`、`--timezone ZONE`、`--no-cache`。
- **四种输出：** 带东亚字符显示宽度对齐与旧版 `cp1252` ASCII 进度条回退的终端回顾卡；转义规范的 GFM Markdown；`1200×630` 四卡 Bento SVG（深色 / 柔和浅色主题、XML 转义、零外部字体 / URL、零 `<script>` / `<image>` / 渐变 / 模糊滤镜）；以及稳定 JSON（`schema: 1`）。
- **隐私与统计：** 输出活跃天数、当前/最长连续天数、峰值日、最忙星期、峰值小时（无时间戳记录绝不伪造 0 点）、编码作息画像（`Early Bird` 05–11、`Daytime Builder` 12–17、`Evening Shipper` 18–22、`Night Owl` 23–04）、主要来源与前 5 模型（含别名解析参考价与诚实 `unpriced_tokens`）。绝不读取或输出提示词、仓库/项目名、工作目录、文件路径或会话 ID。

### Apple 液态玻璃看板 UI（`#150` + `#151`）

- **底部浮动液态玻璃坞（`#bento-glass-dock`，`#150`）：** 在 Bento 主看板向下滚动超过 `140px` 后显现（进入深度分析或打开弹窗时自动隐藏）。展示当前范围估算花费或 Token、有效上报窗口微额度胶囊（严格遵循仅显示有效窗口规则）、快捷范围（英文 `7d`/`30d`/`All`，中文 `7天`/`30天`/`全部`）、`⌘K` 与分享按钮，并在 `≤520px` 窄屏下自动收敛。
- **`⌘K` / `Ctrl+K` 命令面板（`#tk-cmdk-modal`，`#150`）：** 中英文模糊搜索范围、主题、语言、2× PNG 分享卡、设置单价、拉取公开价目表（仅实时模式）、复制 `tokens mcp` 配置、切换 Token 山境、打开深度分析、工具筛选及模型单价跳转（自动预填搜索框）。支持 `↑`/`↓`/`Enter`/`Esc` 键盘导航、焦点陷阱与关闭后焦点恢复。
- **KPI 滚动过渡与同步边缘光束（`#150`）：** 总 Token 使用 `220ms` `tabular-nums` 垂直滚动过渡；主卡片旋转边缘光束仅在拉取公开价目表或实时 `syncing` / `scanning` / `prepare` 状态下开启。
- **三材质全息 3D 倾斜 2× Retina 分享卡（`#150`）：** `#bento-share-modal` 新增 `液态玻璃`（默认，外角与深/浅背景一致）、`钛金属`（拉丝金属渐变与精细横纹）与 `极简墨`（高对比单色编辑风格），均支持深色与浅色外观，纯本地导出 `1200×630` 逻辑（`2400×1260` 像素）PNG，零路径/提示词/会话 ID。指针 3D 倾斜（最大 `±5°`）与高光在极简墨和减少动效模式下禁用。
- **第二阶段光学打磨（`#151`）：** Apple Watch 质感发光额度环（仅对活跃官方环施加柔和微光：正常偏蓝、`≥80%` 偏琥珀，过期灰环与空轨道绝不发光）、悬停卡片时的超微弱 `1px` 指针边缘高光（触控端与减少动效下禁用），以及工具聚焦压暗。
- **零 CDN 与无障碍降级：** 全面支持 `prefers-reduced-motion`（停用动画、倾斜、高光与光束）与 `prefers-reduced-transparency` / `forced-colors`（退回不透明纯色表面并移除 `backdrop-filter`）。

### `tokens doctor` 生态健康检查（`#152`）

- **纯只读、零联网、零敏感信息泄露检查**，以向后兼容的新增字段扩展 `tokens doctor` 与 `tokens doctor --json`：
  - **`budget`：** 只读检查 `budget-v1.json`，报告已配置上限或损坏状态，并输出中英文一行摘要。
  - **`mcp_integrations`：** 只读检查 Claude Code 与 Cursor MCP 配置文件，仅报告状态（`configured`、`external`、`not_configured`、`invalid_json`），绝不输出兄弟服务名、`env` 密钥、请求头或令牌。
  - **`cline_editors`：** 汇总 5 个支持编辑器 × 3 个扩展的现存任务根目录计数，不泄露本机原始路径。

### Shell Tab 自动补全（`#154`）

- **`tokens completion {bash,zsh,fish}`：** 零依赖、不扫描日志、零联网，直接向 `stdout` 输出规范的补全脚本（支持 `--lang {en,zh}` 帮助与单行退出码 `2` 错误信息）。覆盖全部顶层命令（含 `compare`）、嵌套子操作（`setup`、`pricing`、`budget`、`service`、`completion`）、参数及命令级可选值（含 `export --format csv|json|jsonl|md`）。

### 离线模型成本模拟器（`#155`）

- **`tokens compare`：** 在严格只读、零联网前提下，将你的真实本地负载（`input`、`output`、`cache_read`、`cache_write`、`reasoning`）回放到候选模型进行成本对比。
- **参数：** `--period {day,week,month,all}`（默认 `week`）、`--models M1,M2,...`（可重复；默认使用覆盖 Anthropic、OpenAI、Google、DeepSeek 与 Z.AI 的精选 9 模型组合）、可重复 `--source SOURCE`、`--format {term,md,json}`（默认 `term`）、`--demo`（确定性示例负载，不扫日志）、`--lang {en,zh}`、`--timezone ZONE`、`--no-cache`。
- **诚实定价：** 当某个候选模型缺少非零负载项的费率时，标记 `complete: false`、列出 `missing_parts` 并显示 `部分估算（...）` / `partial (...)`，绝不假装 `$0`；未收录模型标记 `known: false` 并排在最后。

### 多格式导出（`#156`）

- **`tokens export --format {csv,json,jsonl,md}`：** 在 RFC 4180 CSV（`csv`，默认带 UTF-8 BOM，`--no-bom` 可省略）与无 BOM JSON Lines（`jsonl`）之外，新增结构化 JSON 信封（`json`：含 `schema`、`kind`、`columns`、`rows`）以及中英文转义规范的 GFM Markdown 表格（`md`：转义管道符、反引号、反斜杠与换行；`sessions` 省略 `project_path`）。
- **兼容说明：** 保留 `--csv` 与 `--jsonl` 参数；将 `--format` 与 `--csv` 或 `--jsonl` 混用时退出码为 `2`。

## 升级说明

- **`#144`–`#156` 无破坏性 CLI 参数变更或缓存版本提升**；`v0.5.0` 的全部 4 个 MCP 工具名与 `export --csv`/`--jsonl` 保持向后兼容。
- **升级后请重启 `tokens serve`**，以启用新的液态玻璃界面资源与扩展后的 Cline 家族自动发现。
- **新增可选环境变量：** `TOKENS_CLINE_DIR`（现覆盖全部 15 个 Cline 家族根目录）、`TOKENS_CLAUDE_MCP_CONFIG`、`CLAUDE_CONFIG_DIR`、`TOKENS_CURSOR_MCP_CONFIG`。
- **版本号说明：** 预集成阶段 `pyproject.toml` 仍保留当前版本，待 `v0.6.0` 正式发版时统一更新。

## 已知限制

- **Kilo Code / Cline / Roo Code 额度与 `cwd`：** 三者均不在本地保存订阅额度快照，也不保证提供会话级 `cwd`；`tokens quota` 如实报告 `no_local_quota_signal`，`cwd` 留空。
- **`tokens mcp` 按设计保持严格只读：** 不会刷新价目表、调用 `agy usage` 或写入记录缓存（`use_cache=False`）。
- **`tokens badge` 与 `tokens wrapped` 中的参考价格为估算值：** 待定价模型继续明确标注为待定价，不会按 `$0.00` 猜测。
- **Homebrew Formula 脚本纯离线运行：** 生成更新时需提供本地 `--sdist` 归档或显式 `--sha256` 摘要，脚本本身不执行联网下载。
