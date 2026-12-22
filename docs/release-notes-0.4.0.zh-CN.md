# tokens 0.4.0 发布说明（草稿）

> **草稿，尚未发布。** 本文依据 2026-12-22 时 `CHANGELOG.md` 的 `[Unreleased]` 整理。没有发布日期、没有打 tag，包版本仍是 `0.3.0`。

`tokens 0.4.0` 把花费放到你平时就会看的地方：shell 提示符、tmux 或 Claude Code 状态栏里的一行摘要，外加几个顺手的命令——看最烧钱的会话（`tokens top`）、生成周报（`tokens digest`）、直接导出表格（`tokens export`）。看板采用默认暗色的苹果风 Bento 布局重新设计，提供柔和浅色模式、大字花费/Token 主视觉与可刷选趋势图、四状态同心双环额度环、「全部」范围下的可选「Token 山境」视图，以及完整保留所有原有模块和导出的「深度分析」页——同时新增额度追踪、订阅回本计算、提示缓存省钱估算、agent-taskboard 任务成本，并可选择显示哪些工具。`tokens quota` 优先使用各工具自己的官方额度信号，不再靠估算；`tokens doctor` 会检查定价覆盖率、项目归属覆盖率以及 Claude 和 Antigravity 额度信号是否就绪；冷启动和热缓存运行都明显更快。所有处理依然只在本机完成，`tokens` 自身不联网。

## 亮点

- **苹果风 Bento 看板重设计（默认暗色 + 柔和浅色）。** 首屏聚焦大字花费/Token 主视觉与可刷选趋势图、工具构成分段条、四状态同心双环额度环和可展开按模型明细，「深度分析」页完整保留所有原有模块与导出；「全部」时间范围下还可选纯 Canvas 2D「Token 山境」视图。
- **一行看清花费，哪里都能放。** `tokens line` 输出类似 `$3.21 今日 · Claude 62% · ↑12%` 的一行，可放进 shell 提示符、tmux 或 Claude Code 的 `statusLine`。在 Claude Code 里用 `tokens line --stdin-session` 还能显示本会话花费，`--format "{quota}"` 可追加 Claude 官方 5 小时与每周额度已用比例。
- **额度用官方数字，不再估算。** `tokens quota` 在有条件时使用 Claude Code 自报的 `rate_limits`、Codex 快照、`agy usage` 和 OpenCode 撞限事件；某个工具没有本地信号时会直接说明。`tokens doctor` 会一并检查 Claude 和 Antigravity 官方信号是否可用。
- **四个新的日常命令，CLI 体验更干净。** `tokens top`（今日最烧钱的会话）、`tokens export`（不开看板直接导出 CSV/JSONL）、`tokens digest`（可直接粘贴的周报）、`tokens service`（让 `tokens serve` 开机自启），外加按子命令精简的 `--help` 与输错参数时的单行本地化报错。
- **知道哪些没算进去。** `tokens doctor` 报告定价覆盖率（哪些模型还没定价、原因是什么）和项目归属覆盖率；今日未定价 token 占比较高时，`tokens line` 也会提示。
- **看板里管好钱。** 记录预付或赠送额度并预测何时用完，看订阅是否回本，估算提示缓存大约省了多少，查看每个 agent-taskboard 任务花了多少。
- **从冷启动到热缓存都更快。** 冷启动日志读取提速约 2.5 倍（超过 3 秒时在交互终端输出一行进度提示）；缓存热时，`tokens outcomes` 从约 21 秒降到约 4 秒，`tokens dashboard` 从约 23 秒降到约 5 秒，10 倍数据量下看板首屏可交互时间缩短约 61%。

## 新命令与 CLI 体验

- **`tokens line`：** 给 shell 提示符、tmux 和 Claude Code `statusLine` 用的一行摘要：今日估算花费、占比最高的工具，以及 token 与近 7 天同一时刻平均值的对比。它向运行中的 `tokens serve` 取数（总超时 300ms），绝不扫日志；服务没开时输出 `tokens: —` 并以 0 退出。支持 `--format`（含 `{session_cost}`、`{quota}`、`{unpriced}` 占位符）、`--json`、`--lang`，30 分钟没更新会加陈旧标记，超过 `TOKENS_LINE_WARN_USD` 时开头加 `⚠`，今日未定价 token 达到 5% 时追加 `· N% 待定价`。
- **`tokens line --stdin-session`：** 读取 Claude Code 传给状态栏的 JSON，显示本会话花费（有 Claude Code 自报值时优先用它），不读 transcript。同时把 Claude Code 的官方 `rate_limits` 缓存下来，供 `tokens quota` 使用。
- **`tokens top`：** 今日或任意时间段内花费最高的会话，显示占比、主要模型、项目目录名、时段、token 总量和缓存读提示；支持 `--limit`、`--json`、`--anonymize`，并汇总未定价 token。
- **`tokens export`：** 把按日用量、费用明细或会话汇总导出为 CSV（UTF-8 带 BOM，防公式注入）或 JSONL，支持 `--anonymize`，数字与看板一致。
- **`tokens digest`：** 一键生成可粘贴的周报——花费、token、主要工具与模型、与上期对比——中英文都有。
- **`tokens service install | uninstall | status | print`：** 让 `tokens serve` 开机自启（macOS 用 launchd，Linux 用 systemd 用户单元）。只写入 `--env` 显式传入的变量，`--force` 覆盖手改过的文件前会先备份。
- **`tokens setup claude-statusline`：** 安全、可逆地将 Claude Code 官方 `statusLine` 接到 `tokens line --stdin-session`，支持 `--dry-run` 差异预览、带时间戳的 `0600` 备份、原子写入、`--force` 覆盖自定义项、`--uninstall` 所有权守卫、`--command` 覆盖与 `--json` 输出。
- **`tokens card`：** 零依赖生成始终匿名的 1200×630 SVG 用量摘要卡片（深色/柔光浅色主题、中英文、`--demo` 与 `--output -` 标准输出），不含项目名、路径、会话 ID 或对话正文。
- **`tokens pricing update | status | clear`：** 管理可选且默认零联网的本地公开价目表缓存（`pricing-catalog-v1.json`，权限 `0600`），优先拉取从 `cost_core.js` 导出的精选 `docs/pricing.json` 并兜底 LiteLLM/OpenRouter 静态 HTTPS JSON，支持 `TOKENS_OFFLINE=1` 总开关；实时看板新增一键拉取按钮、默认关闭的自动同步开关（`tk-pricing-sync-v1`）及「设置单价」弹窗离线相似模型一键填充草稿建议。
- **相对日期：** `--since`、`--until` 支持 `today`、`yesterday`、`7d`、`2w`、`3m`、`this-week`、`last-month`、`2026-11` 以及中文别名 `今天`、`昨天`、`本周`、`上周`、`本月`、`上月`，按生效时区计算。
- **按子命令精简的 `--help`：** `tokens <子命令> --help` 现在只列出该子命令实际支持的参数并附简短示例（支持 `--lang zh` 中文帮助），`tokens --help` 仍保留完整总览，`tokens line` 启动速度不变。
- **更干净的参数报错：** 输错参数时不再刷出整段用法说明，而是输出一行本地化报错并以退出码 2 退出（涵盖 `--lang zh`、`line`、`service` 与 `TOKENS_LANG`），同时拦截过大的数字参数和无穷大间隔。
- **终端迷你走势图：** 终端报告在标题下方显示最近 14 个周期的走势。

## 额度与状态栏

- **官方信号优先：** `tokens quota` 优先使用 Claude Code 状态栏里的 `rate_limits`（由 `tokens line --stdin-session` 缓存）、Codex 快照、已安装时的 `agy usage`，以及 OpenCode 的 429 撞限事件。没有 Claude 缓存时，照旧退回带“估算”标注的 5 小时容量估算。Gemini CLI 和 Antigravity 桌面版如实显示为没有本地信号，不再猜测。
- **在 `tokens line --format "{quota}"` 中展示 Claude 额度：** 输出 Claude 官方 5 小时与每周额度已用比例（任一达到 80% 时前缀 `⚠ `），优先读取 `--stdin-session` 数据、否则读本地缓存，缺失或过期时输出为空，默认格式和响应速度不变。
- **Claude 信号接通了吗：** `tokens doctor` 只读检查 `~/.claude/settings.json` 和本地额度缓存，告诉你是已接通（附最近采样时间）、已配置但还在等数据，还是没配置——没配置时直接给出可粘贴的配置片段。`tokens doctor --json` 中对应 `claude_quota_signal` 字段。
- **Antigravity 信号可用吗：** `tokens doctor` 在 `PATH` 中检测 `agy` 并复用 `tokens quota` 的 3 秒超时（只读不写缓存），分别提示可用、已安装但读不到（附原因），或未安装并给出文档链接。`tokens doctor --json` 中对应 `antigravity_quota_signal` 字段。
- **烧钱提醒（需手动开启）：** 设置 `TOKENS_ALERTS=1` 后，`tokens serve` 会在单个会话一小时内花费超过阈值时提醒（阈值用 `TOKENS_ALERT_SESSION_USD`，或 14 天 P99 的 3 倍且最低 $2），同一会话 24 小时内最多提醒一次。macOS 弹系统通知，其他系统写日志。最近的提醒会出现在 `/api/status` 和 `tokens doctor` 中。
- **过期额度行自动隐藏：** 窗口已重置、且整整一个窗口都没有新快照的额度行不再显示。

## 费用、定价与归属

- **`tokens doctor` 定价覆盖率：** 最近 30 天按来源统计已定价和待定价的 token，并列出未定价最多的模型（调用次数、token、首末日期和原因）。未定价的用量不再只表现为一个可疑的 $0。`--json` 中对应 `pricing_coverage`。
- **`tokens doctor` 项目归属覆盖率：** 最近 30 天的用量中，有多少在 git 仓库里、有多少有工作目录但不在 git 里、有多少没有工作目录、有多少未判定，并列出无工作目录花费最高的 3 个模型。
- **项目根目录（`TOKENS_PROJECT_ROOTS`）：** 根目录下每个一级文件夹算一个项目，不是 git 仓库的文件夹里的花费也能归组。git 仓库仍然优先；根目录嵌套时按最具体的那个归属；`tokens doctor` 会列出当前生效的根目录。
- **Antigravity 会话按证据归属：** 只有当一段对话里所有真实文件路径和命令目录都指向同一个仓库或项目时，才归到那里。证据混杂或缺失就不归属，绝不猜测；Antigravity 自己的数据目录不算证据。
- **agent-taskboard 任务成本：** 仓库里有 `.taskboard/` 时，`tokens outcomes` 和看板会按与费用账本相同的参考价为每个任务的会话片段计价。终端新增“按代理”表格，看板新增默认折叠的“任务成本”卡片。任务标题只留在本机，`--anonymize` 时会去掉。
- **按模型表格合并同一模型的不同写法：** 只按明确列出的规则合并（显式别名，如 `claude-opus-5-5-medium` → `claude-opus-5.5`；或 `zhipu/glm-5.3-flash` → `glm-5.3-flash`），合并行会列出原始名称。计价仍按每条记录自己的模型名。
- **价格表更新：** 新增 StepFun `step-5` 官方美元参考价（每百万 token 输入 $1.00、输出与思考 $2.70、缓存命中 $0.10，2026-12-15 核实）；新增 Z.ai 官方价的 GLM-5.4；`gpt-5.6-sol` 价格更新，`gpt-5.5` 官网不再列缓存写入价；Antigravity 的 `claude-opus-5-5-low/-medium/-high` 按 `claude-opus-5.5` 计价。2026-12-09 和 12-11 复核了 Google、Anthropic、OpenAI 官方价格；官方页面没有列出的模型保持待定价，不做猜测。
- **`tokens outcomes` 项目表：** 按花费从高到低排序（前 15 项加其余项目汇总行），JSON 输出仍保持字母序。

## 看板与文档站

- **默认暗色苹果风 Bento 重设计 + 柔和浅色模式：** 看板默认采用中性灰暗色主视觉（去掉蓝紫色调、光晕和阴影），浅色改为柔和浅灰避免刺眼纯白。首屏聚焦大字花费/Token 主视觉与可刷选趋势图、工具构成分段条、四状态同心双环套餐额度环，以及可展开的按模型明细；成就、年鉴、归因等原有详细模块和全部导出完整收进“深度分析”页，口径不变；顶栏精简为时间范围、主题和设置三项，同时改善键盘无障碍体验并加快首屏加载。
- **可选「Token 山境」视图：** 「全部」时间范围下可切换纯 Canvas 2D 的「Token 山境」视图，支持峰值标注、悬停与键盘逐日查看、拖拽旋转视角及减弱动效适配。
- **演示页内置四状态合成额度环与全模型参考价：** `tokens demo` 与在线文档演示页新增确定的四状态合成额度条目（官方、估算、已过期、无本地信号），同时全部 5 个来源的 10 个合成模型均对齐 `COST_REFERENCE` 官方参考价并补齐各来源计费证据。
- **额度追踪：** 记录预付或赠送额度（美元或 token，可限定工具或模型前缀，带起止日期），查看已用、剩余、近 7 天速度，以及到期时会剩下还是提前用完。快到期且预计剩很多的额度会在每日简报和 HUD 中提示。
- **订阅回本：** 填写套餐月费和计费日，查看本期按官方 API 参考价折算的价值、回本倍数、日均、预计倍数，以及无法定价的 token。
- **提示缓存省钱估算：** 费用账本中加了一行安静的提示，估算缓存大约省了多少，只计入 input 和 cache read 单价都已知的模型。
- **选择显示哪些工具：** 在 ⚙ 面板里隐藏某个工具（比如 Codex），所有合计、图表、图例和账本都会去掉它重新计算。无法按工具拆分的区块会标上“全部工具”，CSV 导出始终包含所有工具。
- **交互更快：** 每日明细表展开时才渲染行，派生数据在交互之间缓存；10 倍数据量下切换时间范围快 76%–92%，所有数字不变。
- **文档站同步换装与看板文档更新：** 文档站换用与新看板一致的苹果风暗色和柔和浅色外观（统一单一强调色、手机端可折叠侧边栏与减弱动效支持），并同步更新看板文档说明与预览截图。

## 数据来源与准确性

- **修复 Gemini CLI 缓存/输出/思考 token 计数：** 不再拿缓存输入 token 重复校核总 token，修复命中缓存调用少算缓存读、输出和思考 token 的问题。本地缓存会自动重读；升级后 Gemini CLI 的各分量 token 与估算花费会按预期变大。
- **冷启动读取提速约 2.5 倍与进度提示：** 为 Codex 增加有界预过滤与 C `json.loads` 快路径，为 Antigravity 增加 SQLite 增量 BLOB 跳过无关大字段与单次扫描路径缓存，冷启动日志读取提速约 2.5 倍。当扫描日志超过 3 秒且 `stderr` 为交互终端时，输出一行中/英文进度提示（非 TTY、`--json`、`tokens line`、`tokens serve` 绝不输出）。
- **官方日志位置变量：** 支持 `CLAUDE_CONFIG_DIR`、`CODEX_HOME`、`GEMINI_CLI_HOME`、`OPENCODE_DB`；Codex 只有 `archived_sessions` 时也能找到。`tokens doctor` 会显示实际使用的目录。
- **Antigravity App/IDE 与 CLI（`agy`）目录：** 各目录的用量都能找到，不会重复计数。
- **Gemini CLI 新会话格式：** 能读取只追加的 `.jsonl` 会话和子代理记录，与旧版 `.json` 重复的部分会去掉。
- **OpenCode 上下文压缩计入：** 写压缩摘要的那次模型调用（`session_message.type = 'compaction'`）以前被漏掉，现在与其他助手消息一样计入，使 OpenCode 总量与 `opencode.db` 一致。
- **跨平台 POSIX 与 Windows 路径：** 各系统上统一识别其他工具记录的 POSIX 与 Windows 路径，不再把相对路径或跨系统会话目录误归到 `tokens` 自身仓库，修复 Windows 版 OpenCode 已删工作树子目录的项目匹配；盘符大小写、UNC 路径和 Python 3.13 下的根路径做了规范化；`TOKENS_ATB_CMD` 保留 Windows 反斜杠。

## 安全与稳定性

- **`tokens serve` 加固：** 单连接读超时、并发上限（超限返回空 `503`）、64KB 请求行与请求头上限（超限返回空 `431`）、通过 `Sec-Fetch-Site` 拦截跨站请求，不允许的请求方法返回带全套安全头的空 `403`。
- **macOS 上客户端断开不再打印 Traceback。**
- **Python 3.14 兼容：** 修复在 Python 3.14 下清理会话标题时触发的弃用警告，同时保持兼容 Python 3.9+。
- **`--json` 输出结构契约测试与稳定性文档：** 新增覆盖所有 `--json` 命令的输出契约测试（在隔离的 `tokens demo` 数据上运行，误删键或改类型会带精确 JSON 路径失败），并在 CLI 文档中补充 JSON 稳定性说明。
- **隐私金丝雀测试：** 在五个来源的合成日志里，把唯一字符串塞进所有对话正文字段，再在缓存、报告、`--json` 输出、`tokens serve` 所有端点和费用 CSV 中按原文、JSON 转义、base64 查找。
- **`tokens doctor` 先打印环境报告**，日志采集慢或不完整时不会再把它挡住。
- **测试更稳：** 时序相关测试不再依赖固定 sleep；中英文案对齐测试保证两种语言同步。

## 升级注意事项

- **缓存会自动重建一次：** 读取缓存版本从 23 升到 30（文件名仍是 `records-v8.json`）。升级后第一次运行会重新读取一遍本机日志；源日志不会被修改。
- **Gemini CLI 数值变大属预期：** 由于此前命中缓存的 Gemini CLI 调用少算了缓存读、输出与思考 token，自动重建缓存后 Gemini CLI 的分量 token 与估算花费会随之增加。
- **重启 `tokens serve`：** 运行中的服务还是旧代码，升级后请重启——或者用 `tokens service install` 设为开机自启。
- **建议：接上 Claude Code 状态栏。** `tokens quota`、`tokens line --format "{quota}"` 和看板里的 Claude 官方额度，要等 Claude Code 的 `statusLine` 运行 `tokens line --stdin-session` 并至少刷新一次后才会出现。在 `~/.claude/settings.json` 中加入下面这段（或运行 `tokens doctor`，它会给出同样的片段）：

  ```json
  "statusLine": {"type": "command", "command": "tokens line --stdin-session"}
  ```

  `tokens line` 从运行中的 `tokens serve` 取数；服务没开时输出 `tokens: —`。
- **需要留意的行为变化：**
  - `tokens quota` 对 Gemini CLI 和 Antigravity 桌面版显示“没有本地信号”，不再给估算。
  - 日志采集不完整时，`tokens doctor --json` 输出 `pricing_coverage_error` 并以状态码 1 退出。
  - `tokens serve` 会拒绝浏览器跨站请求，超限或不允许的请求返回空的 `503`/`431`/`403`。看板本身和发普通 `GET` 请求的本机脚本不受影响；其他网站的网页不能再调用它。
  - `PATH` 中有 `agy` 时，`tokens quota` 会运行 `agy usage`（3 秒超时，缓存 5 分钟），`tokens doctor` 也会以同样的 3 秒超时做只读检查。设置 `TOKENS_QUOTA_DISABLE_CLI=1` 可关闭。
  - 仓库里有 `.taskboard/` 时，`tokens outcomes` 会运行 `atb export --json`（`TOKENS_ATB_CMD` 或 `PATH` 中的 `atb`，120 秒超时）。
- **新增可选配置：** `TOKENS_PROJECT_ROOTS`、`TOKENS_ALERTS`、`TOKENS_ALERT_SESSION_USD`、`TOKENS_LINE_WARN_USD`、`TOKENS_ATB_CMD`、`TOKENS_ATB_REPOS`、`TOKENS_QUOTA_DISABLE_CLI`，默认都是关闭或为空。
- **新增仅存浏览器的设置：** 看板把显示的工具（`tk-sources-v1`）、额度（`tk-credits-v1`）、订阅（`tk-subscriptions-v1`）以及「Token 山境」开关（`tk-mountain-v1`）按来源存在浏览器 `localStorage` 中，不会上传，也不会写进分享的报告。
- **重新生成离线 HTML 报告：** 0.3.0 生成的离线报告没有新版看板与新卡片，需要用新版本重新生成。

## 已知限制

- **额度信号取决于各工具：** Gemini CLI 和 Antigravity 桌面版本地不存额度数据；OpenCode 只有撞限事件，没有百分比；Claude 在接上状态栏之前仍是估算。
- **部分模型仍待定价：** `gemini-4-hydrogen-tiered-high`、`gemini-4-argon-trial`、`gemini-3.8-flash-n`、`gemini-3-pro-preview` 不在 Google 价格页上，计为待定价而不是 $0。`gemini-2.5-pro` 自 2026-12-01 起按 `gemini-3.8-flash` 计费，但这里仍沿用之前的参考价，所以它最近的估算可能有偏差。
- **`tokens line` 依赖 `tokens serve`：** 它自己从不扫日志。
- **Windows 上的 `tokens service`** 只打印任务计划程序的设置说明，不会安装任何东西；非 macOS 系统上的烧钱提醒是日志，不是系统通知。
- **任务成本依赖 agent-taskboard：** 没有 `atb` 或导出格式不兼容时，该区块会关闭并说明原因；与 atb 自身用量相差超过 5% 时报告 `atb_usage_mismatch`。
- **归属保持保守：** 证据混杂或缺失的 Antigravity 对话仍然不归属任何项目。
- **平台验证：** *待 0.4.0 候选版本核验后补。* 本文目前不声称任何平台的验证结果。
