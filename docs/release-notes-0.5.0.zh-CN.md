# tokens 0.5.0 发布说明

> 发布版本：`v0.5.0`（2026-12-23）。`tokens` 0.5.0 将本地自动发现扩展至 **6 个 AI 编程工具**（新增 **Cline 与 Roo Code**），带来零依赖只读 **MCP 服务器**（`tokens mcp`）、离线**预算跟踪**（`tokens budget`）、**前后周期对比**（`tokens diff`）、可逆 **Starship / tmux 接入**、看板内一键 **2× Retina PNG 分享卡片**、**公开价目表 v2**（含离线检索），以及 **`docs/pricing.json` 离线校验与每周自动 PR 刷新工作流**。

在同一份本地视图里对比六个工具的花费、预算、额度与产出，或让你的 AI 编程助手通过 stdio MCP 查询聚合统计——全程不碰对话正文，日志始终留在本机。

> **已完整继承 `v0.4.2` 全部修复**：日均参考线与峰值日跳转、选中日期联动工具构成、仅显示已上报百分比的额度环（仅周额度单环、无数据隐藏）、Antigravity `agy usage` 结构化模型组解析、定价编辑器未匹配型号筛选与原因说明，以及经核实的 OpenCode Zen / Gemini 同厂商别名参考价。

## 亮点

- **第 6 个自动发现来源：Cline 与 Roo Code（`cline`）。** 自动扫描 VS Code Cline（`saoudrizwan.claude-dev`）与 Roo Code（`rooveterinaryinc.roo-cline`）的 `ui_messages.json`（支持 `TOKENS_CLINE_DIR` 覆盖），严格隐私隔离：仅解析 `type == "say"`、`say == "api_req_started"` 的 token / 模型元数据，绝不读取 `request` 正文或打开 `api_conversation_history.json`。
- **零依赖本地只读 MCP 服务器（`tokens mcp`）。** 基于标准库的 stdio JSON-RPC 2.0 服务（同时支持 NDJSON 与 `Content-Length` 帧格式），提供 `--print-config --client claude|cursor|generic`。暴露 4 个隐私安全工具（`tokens_usage_summary`、`tokens_daily_usage`、`tokens_quota_status`、`tokens_pricing_status`），零联网、不写缓存、绝不泄漏对话正文或本机路径。
- **离线预算跟踪（`tokens budget`）与 `{budget}` 状态栏占位符。** 将月/日 USD 预算与告警阈值保存在私有 `budget-v1.json`（`0600`），报告日均燃烧率、月末预测支出与单列未估价 token，并可在 `/api/line` 与 `tokens line --format` 中直接显示 `{budget}`。
- **前后周期对比（`tokens diff`）。** 按当前时区对比等长窗口（`--period day|week|month`）的花费、token、缓存命中率与未估价用量，拆解各工具与前 10 变动模型；支持终端表格、GFM `--markdown` 与稳定 `--json`（含 `--anonymize`、`--source`、`--lang`、`--timezone`）。
- **一行接入生态（`tokens setup starship | tmux`）。** 安全地向 Starship 与 tmux 配置添加、预览（`--dry-run` / `--print`）或卸载（`--uninstall`）由 `tokens-managed` 标记界定的配置块，支持 `0600` 时间戳备份、标记外字节与 LF/CRLF 原样保留、冲突保护（`--force`）及 `--command` 安全校验/转义。
- **看板内一键匿名 2× Retina PNG 分享卡片。** 在 Bento 看板内通过纯前端 Canvas 2D 生成 `1200×630` 逻辑（`2400×1260` 像素）深浅色分享图，仅使用聚合数值、零路径/会话/正文，演示模式自动标注「合成演示」。
- **公开价目表 v2 与每周自动校验。** LiteLLM 一手厂商前缀裸名索引、纯离线 `tokens pricing search`、`tokens doctor` 缓存状态展示，以及 `scripts/sync_pricing_catalog.py` 与 `.github/workflows/refresh-pricing.yml` 每周 PR-only 刷新工作流。

## 新增功能详情

### 新增本地用量来源（`#136`）

- **Cline 与 Roo Code（`--source cline`，纳入 `--source auto`）：** 按平台自动发现 macOS（`~/Library/Application Support/Code/User/globalStorage/.../tasks`）、Linux（`${XDG_CONFIG_HOME:-~/.config}/Code/User/globalStorage/.../tasks`）与 Windows（`%APPDATA%/Code/User/globalStorage/.../tasks`）目录；支持 `TOKENS_CLINE_DIR` 覆盖（单个或 `os.pathsep` 分隔多目录），按解析后路径去重。
- **计数与诚实口径：** `input = tokensIn`、`output = tokensOut`、`cache_read = cacheReads`、`cache_write = cacheWrites`、`total = input + output + cache_read + cache_write`；`cwd` 留空（绝不猜测）；因 Cline / Roo Code 不落盘额度快照，`tokens quota` 如实报告 `no_local_quota_signal`。
- **隐私金丝雀覆盖：** `tests/test_privacy_canary.py` 在 `request`、`say:"text"` 与 `api_conversation_history.json` 中植入金丝雀，确保缓存、报告、JSON、`/api/line` 与 CSV 零泄漏。

### 本地 MCP 服务器（`#138`）

- **`tokens mcp`：** 纯标准库、懒加载的 stdio 服务，支持 `initialize`、`notifications/initialized`、`ping`、`tools/list` 与 `tools/call`，完整实现 JSON-RPC 错误码（`-32700` 至 `-32603`）与工具级 `isError: true`。
- **`tokens mcp --print-config [--client claude|cursor|generic] [--lang en|zh]`：** 打印可直接粘贴的 `mcpServers` JSON 配置片段，不写任何文件，不导入 `readers` / `quota`。
- **4 个只读工具：**
  - `tokens_usage_summary`（`period`: `day|week|month|all`，可选 `source`、`anonymize`）
  - `tokens_daily_usage`（`days`: `1..90`，可选 `source`）
  - `tokens_quota_status`（仅读本地额度缓存，绝不探测外部 CLI 或扫原始日志）
  - `tokens_pricing_status`（仅返回本地价目表元数据，省略本地文件路径）

### 预算与周期对比（`#137`、`#141`）

- **`tokens budget status | set | clear`：** 私有原子配置文件 `config.CACHE_DIR / "budget-v1.json"`（`0600`）。`set` 支持 `--monthly USD`、`--daily USD`、`--warn-pct PCT`（`1..100`，默认 `80`），保留未指定字段并在非法输入时输出单行本地化报错（退出码 `2`）。`status` 输出已花、上限、百分比、ASCII 进度条、日均燃烧率、月末预测、剩余天数、`warn` 与 `unpriced_tokens`。
- **`tokens line` 与 `/api/line` 的 `{budget}` 占位符：** 在同一次遍历 `payload["cost"]["rows"]` 中顺带计算本月支出（零额外扫日志），未配置时返回空串，达到 `warn_percent` 时加 `⚠` 前缀。
- **`tokens diff`：** 对比 `day`（今日 vs 昨日）、`week`（近 7 天 vs 前 7 天）或 `month`（近 30 天 vs 前 30 天）的 `total_tokens`、`input_tokens`、`output_tokens`、`cache_read_tokens`、`cache_write_tokens`、`reasoning_tokens`、`requests`、`cost_usd`、`unpriced_tokens` 与 `cache_hit_rate`，并输出按工具与前 10 变动模型拆分。支持 `--period day|week|month`、`--source`、`--markdown`、`--json`（`tests/fixtures/json_contracts/diff.json`）、`--anonymize`、`--lang en|zh`、`--timezone` 与 `--no-cache`。

### 终端与看板集成（`#134`、`#139`）

- **Bento 2× Retina PNG 分享卡片（`#134`）：** Hero 按钮弹出中英双语弹窗，支持深浅色切换、保存 PNG（`tokens-card-<range>.png`）及复制图片（含剪贴板降级提示）。仅从 `currentAgg` 取聚合数据，绝不含项目名、仓库路径、`cwd`、会话 ID 或标题。
- **`tokens setup starship` 与 `tokens setup tmux`（`#139`）：** 管理 `~/.config/starship.toml`（支持 `STARSHIP_CONFIG`）与 `~/.config/tmux/tmux.conf` / `~/.tmux.conf`（支持 `TOKENS_TMUX_CONF`）中的 `# >>> tokens-managed starship|tmux >>>` 配置块。默认拒绝覆盖非托管冲突（需 `--force`），拦阻损坏或半截标记，并对 `--command` 做控制字符与注入校验。

### 公开价目表 v2 与每周自动校验（`#135`、`#140`、`#142`）

- **一手厂商前缀裸名匹配（`#135`、`#142`）：** `parse_litellm_catalog()` 与 `outcomes._reference_rates()` 仅为 `anthropic/`、`openai/`、`gemini/`、`google/`、`deepseek/`、`moonshot/`、`zai/`、`zhipu/`、`stepfun/` 补齐裸名键，并补充低优先级 `vertex_ai/gemini-*` 与 `vertex_ai/claude-*` 回退匹配（`#142`），绝不覆盖官方参考价，也不索引 `bedrock/`、`azure/`、`together_ai/`、`vertex_ai/mistral-*` 或多级区域前缀（如 `vertex_ai/us/gemini-*`）。
- **并行拉取与更清晰的未收录模型提示（`#142`）：** `official` 与 `litellm` 改为并行拉取并返回脱敏错误分类（`timeout`、`network_error`、`http_NNN`、`invalid_json`），将实时快照刷新超时从 10s 提升至 20s，并在仍有剩余待定价模型未收录于公开价目表时给出明确的中英文状态文案。
- **`tokens pricing search <query> [--limit N] [--json] [--lang en|zh]`：** 纯离线搜索内置官方参考价与本地价目表缓存。
- **`tokens doctor` 价目表状态：** 在终端（中英文）与 `--json` 新增只读 `pricing_catalog` 字段（`cached`、`updated_at`、`total_count`、`sources`），存在未定价模型且未缓存时打印引导提示。
- **`scripts/sync_pricing_catalog.py` 与 `.github/workflows/refresh-pricing.yml`（`#140`）：** 纯标准库离线 `--check` 校验器（对齐 `docs/pricing.json` 的 `schema: 1` 与 5 槽位十进制字符串费率，拒绝 `NaN`/`Infinity`/重复键/本机路径）、`--sync-from` / `--fetch` LiteLLM 同步（默认 `--add-missing-only`、可选 `--update-existing`、零 diff 幂等、`--dry-run` 默认），以及每周一 PR-only GitHub Actions 工作流（`bot/pricing-catalog-refresh`，绝不直推 `main`）。

## 继承自 `v0.4.1` 的改进

- 价格更新后的本地快照读取失败时保留上一次正常数据，重试仅读本地快照而不重复联网，后台新快照就绪后自动清除告警。
- 窄屏与矮屏下「设置单价」弹窗可顺畅滚动；恢复默认提示区分公开价目表与官方参考价；离线快照不改动实时同步偏好。
- Demo 与静态看板严格遵循所选语言；合成卡片显式标注「合成演示」；工具占比使用一致舍入口径。
- 新增中英双语首次试用 GitHub Issue 表单，便于反馈安装、Demo 与发现问题且无需附带日志。

## 升级说明

- **无需重建读取缓存：** `CACHE_VERSION` 保持 `30`（Cline 为全新来源，无旧缓存兼容性问题）。
- **重启 `tokens serve`：** 运行中的服务保持旧代码，升级后请重启以启用 `/api/line` `budget` 字段与 Cline 自动发现。
- **新增可选环境变量：** `TOKENS_CLINE_DIR`、`STARSHIP_CONFIG`、`TOKENS_TMUX_CONF`。
- **可选配置文件：** `budget-v1.json`（`0600`）仅在执行 `tokens budget set` 时创建于平台用户缓存目录。

## 已知限制

- **Cline / Roo Code 额度与 `cwd`：** 二者不在本地保存订阅额度快照，也不提供可靠的会话级 `cwd`，因此 `tokens quota` 如实报告 `no_local_quota_signal`，`cwd` 留空。
- **`tokens mcp` 按设计保持严格只读：** 不会刷新价目表、调用 `agy usage` 或写入记录缓存（`use_cache=False`）。
- **`tokens setup starship` 默认使用 POSIX shell（`sh -c`）**；Windows 用户可自定义 `--command` 或使用 `tokens setup claude-statusline`。
- **`docs/pricing.json` 自动更新保持 PR 审阅制**，以便同步维护 `cost_core.js` 中的 `COST_REFERENCE`。
- **未收录模型继续保持待定价：** 所有参考价格均为估算值，不代表供应商实际账单。
