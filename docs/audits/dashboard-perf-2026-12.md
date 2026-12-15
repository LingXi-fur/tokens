# 离线 HTML 看板大数据量性能体检报告（2026-12）

> 审计基线：基于 `feat/attribution-evidence`（提交 `8d30fbb`），只测不改代码。
> 全部数据均为隔离临时 `HOME` 中生成的合成数据，未读取或引用任何真实日志内容与本机绝对路径。

---

## 1. 结论摘要

1. **当前真实规模（1×，约 13.05 万条记录 / 172 活跃天 / 638 会话）可用但已出现明显长任务**：HTML 约 **1.97 MB**，首屏可交互 **293 ms**（单次长任务 234 ms），切换时间范围 **148–175 ms**，打开设置面板与修改单价均在 **48–57 ms**，JS 堆峰值 **25.7 MB**。
2. **到 3×（39 万条 / 516 天）开始掉帧，10×（130 万条 / 1,720 天）严重卡顿**：10× 时 HTML 膨至 **9.95 MB**，首屏可交互 **2.43 s**（单次阻塞长任务 **2.28 s**），切换时间范围需 **1.57–1.92 s**，JS 堆峰值 **101.0 MB**；若再切到「按日」粒度，主线程直接卡死 **6.08 s**（DOM 节点飙至 **49.4 万**）。
3. **打开设置面板与改单价已基本受控**：模块开关（`#mods-btn`）、单价弹窗（`#cost-price-btn`，已分页）与保存单价（`#cost-save`，仅局部重渲费用账本与 HUD）在 10× 下仍保持 **58–79 ms**，不是主要卡顿源。
4. **最慢 3 处贡献了首屏与切范围 95% 以上的 JS 耗时**（10× 首屏 `renderDataViews` 1,707 ms 中合计占 ~1,620 ms）：
   - **#1**：`allOtherSubModels()` 无缓存，被 `effectiveOtherValue()` 等在逐日循环内反复调用，退化为 $O(D^2)$（10× 首屏 4,256 次 / **1,016 ms**，占 59.5%）。
   - **#2**：`rangeInfo()` → `reportToday()` → `reportTimeZoneIsIana()` 每次构造 2 个 `Intl.DateTimeFormat`，在循环内被调用上万次（10× 首屏 11,314 次 / **473 ms**，占 27.7%）。
   - **#3**：`dailyCostFor()` 对 `DATA.cost.rows` 全表线性扫描，且 `renderDailyModels()` 在 `<details>` 折叠状态下仍全量渲染 **62,826** 个 DOM 元素（占首屏元素节点 80%，10× 首屏总计 **222–287 ms** 并诱发强制回流）。
5. **投入产出比极高**：仅完成前 3 张独立修复单（纯前端缓存 + 索引 + 折叠表按需渲染，零统计口径变更），即可将 10× 首屏可交互压到 **~0.5 s**、切时间范围压到 **~120–180 ms**（提速 **80%–90%**），首屏 DOM 减少约 **80%**。

---

## 2. 合成数据规模与测量方法

### 2.1 三档合成规模（对齐本机真实规模数字校准）

先仅统计本机当前真实规模的聚合计数作为 1× 基线（130,535 条记录、172 活跃天、410 天日历跨度、638 会话、507 个项目路径、5 个来源、40 个 `(source, model)` 组合、日均活跃模型 2.12 个、未压缩 Payload 1.13 MB、HTML 1.78 MB），再按 1× / 3× / 10× 生成全合成数据并置于临时 `HOME`：

| 维度 | 1×（当前规模） | 3× | 10× | 说明 |
| --- | ---: | ---: | ---: | --- |
| 记录数 (`records`) | 130,535 | 391,605 | 1,305,350 | 覆盖 5 来源（Claude 56% / Codex 24% / Antigravity 13% / OpenCode 6% / Gemini 1%） |
| 活跃天数 (`day`) | 172 | 516 | 1,720 | 最近 7 天连续活跃，保证「近 7 天 / 今日」有真实数据 |
| 日历跨度（天） | 409 | 955 | 3,182 | 贴合真实跨月稀疏分布 |
| 会话数 (`n_sessions`) | 638 | 1,914 | 6,380 | 长尾轮次分布（部分触发 200 轮回放上限） |
| 项目数 (`n_cwds`) | 507 | 1,521 | 5,070 | 合成 `/synthetic/workspace/project-*` |
| 模型目录 (`cost.models`) | 40 | 40 | 40 | 36 个模型名（含 8 主模型 + overflow 归入 `other`） |
| 费用账本行 (`cost.rows`) | 666 | 1,898 | 6,150 | 日均活跃模型 ~1.7–1.8，贴合真实 1× 的 748 行 |
| 离线构建耗时（Python） | 2.03 s | 6.60 s | 25.56 s | `build_payload` + `encode_payload` + `render_dashboard` |

### 2.2 测量口径与环境

- **浏览器**：Playwright Chromium（Headless，1280×820，暗色主题，开启 `--enable-precise-memory-info`，同一时间仅开一个浏览器实例，未与全量测试并发）。
- **重复次数**：每档新建干净 BrowserContext 连续测 **3 次取中位数**。
- **指标定义**：
  - **首次可交互时间（TTI）**：从导航开始至 `load` 事件后经历双 `requestAnimationFrame` + `setTimeout(0)` 主线程空闲可响应的耗时。
  - **主线程长任务（>50ms）**：页面脚本执行前通过 `add_init_script` 注入 `PerformanceObserver({ type: 'longtask', buffered: true })` 采集；区分「首屏加载」与「核心交互全程（首屏 + 切范围 + 开设置 + 改单价）」。
  - **交互响应时间**：从操作触发前 `performance.now()` 到操作后视觉更新落盘（双 `rAF` + `setTimeout(0)`）的端到端延迟。
  - **JS 堆内存峰值**：通过 CDP `Performance.getMetrics` 在首屏及各交互节点采样 `JSHeapUsedSize`（括号内附 `JSHeapTotalSize`）取最大值。

---

## 3. 三档规模实测结果表（3 次中位数）

| 指标 | 1× | 3× | 10× | 10× / 1× 倍率 | 观察 |
| --- | ---: | ---: | ---: | ---: | --- |
| **HTML 文件大小** | **1.97 MB** | **3.80 MB** | **9.95 MB** | 5.1× | 静态壳固定 0.94 MB；`wire` 从 1.03 MB 增至 9.00 MB |
| 原始 Payload JSON | 1.18 MB | 3.30 MB | 10.54 MB | 8.9× | `day_details`(42.7%) + `session_series`(27.1%) + `outcomes`(14.8%) 占 84.6% |
| **首次可交互时间 (TTI)** | **293.1 ms** | **615.4 ms** | **2,433.2 ms** | 8.3× | 超线性增长（3×→10× 耗时涨 4.0×） |
| `DOMContentLoaded` | 268.4 ms | 589.6 ms | 2,399.5 ms | 8.9× | 同步 `<script>` 阻塞解析与首帧 |
| **首屏长任务次数 (>50ms)** | **1 次** | **1 次** | **1 次** | — | 整段同步脚本合并为 1 个巨型阻塞任务 |
| **首屏最长单次长任务** | **234 ms** | **516 ms** | **2,284 ms** | 9.8× | 10× 冻结主线程超 2.2 秒 |
| 核心交互全程长任务次数 | 3 次 | 3 次 | 3 次 | — | 首屏 1 次 + 两次切范围各 1 次 |
| 核心交互全程最长长任务 | 234 ms | 516 ms | 2,284 ms | 9.8× | 切范围单次亦达 ~1.8 s（10×） |
| **切时间范围：`全部 → 近 7 天`** | **174.5 ms** | **392.0 ms** | **1,571.9 ms** | 9.0× | 即使收窄到 7 天，仍重算全量历史洞察 |
| **切时间范围：`近 7 天 → 全部`** | **147.8 ms** | **398.2 ms** | **1,915.2 ms** | 13.0× | 展开全量后叠加 `dailyCostFor` 与全表 DOM |
| **打开设置面板：模块开关 (`#mods-btn`)** | **49.6 ms** | **48.1 ms** | **64.1 ms** | 1.3× | 仅切 class；10× 受 12.6 万 DOM 节点样式重算拖累 |
| **打开设置面板：单价弹窗 (`#cost-price-btn`)** | **57.4 ms** | **50.8 ms** | **58.4 ms** | 1.0× | 已做分页，耗时基本恒定 |
| **改一个单价：输入框填写** | **27.1 ms** | **40.2 ms** | **53.0 ms** | 2.0× | 仅更新内存 `costDraft` |
| **改一个单价：保存并生效 (`#cost-save`)** | **48.4 ms** | **48.4 ms** | **79.1 ms** | 1.6× | 局部重渲费用账本与 HUD，10× 仍 < 80 ms |
| **JS 堆内存峰值 (`Used` / `Total`)** | **25.74 MB** (46.4 MB) | **41.71 MB** (101.7 MB) | **100.97 MB** (149.8 MB) | 3.9× | `WIRE` 与解码后 `DATA` 同时常驻堆内存 |
| 首屏后 CDP DOM 节点数 | 20,814 | 44,102 | 126,441 | 6.1× | 仅折叠中的 `#daily-table-details` 就占 ~80% 元素 |
| *附：切统计粒度 `按月 → 按日`* | *281.1 ms* | *979.6 ms* | ***6,077.6 ms*** | *21.6×* | *单次长任务 5,895 ms，DOM 暴涨至 494,345 节点* |

### 3.1 Payload 体积拆解（未压缩 JSON，10× 总计 10.54 MB）

| 字段 | 1× | 3× | 10× | 占 10× Payload 比例 | 增长驱动 |
| --- | ---: | ---: | ---: | ---: | --- |
| `day_details` | 455 KB | 1,325 KB | **4,390 KB** | **42.7%** | 每日全量 `cwds`/`sessions`/`flow` + 冗余 `top_cwds`/`top_sessions` |
| `session_series` | 368 KB | 953 KB | **2,786 KB** | **27.1%** | 全部会话各保留最多 200 轮整数序列 |
| `outcomes` | 159 KB | 462 KB | **1,524 KB** | **14.8%** | 全量 `no_repo_sessions` / `no_commit_sessions` 列表 |
| `session_context` | 69 KB | 207 KB | 697 KB | 6.8% | 全量会话元数据 |
| `cost` | 35 KB | 94 KB | 296 KB | 2.9% | 按 `(day, source, model, uncertain, mask)` 聚合行 |
| `day` | 29 KB | 85 KB | 279 KB | 2.7% | 每日汇总与模型拆分 |

---

## 4. 最慢 3 处定位（基于 10× CDP Trace 与函数级自耗时采样）

10× 首屏未插桩 CDP Timeline：`RunTask` 2,253.9 ms，其中 **`EvaluateScript` 2,088.1 ms（占 92.6%）**，`v8.compile` 72.7 ms，`MinorGC` 45.3 ms，`Layout` 37.1 ms，`UpdateLayoutTree` 16.7 ms。核心瓶颈完全集中在 JS 同步计算与过度 DOM 构建，而非样式或解析。

通过对 `dashboard.js` 与 `cost_core.js` 临时插桩采样（含调用栈自耗时 `self_ms` 与含子调用耗时 `inc_ms`），最慢 3 处精确定位如下：

### 最慢 #1：`allOtherSubModels()` 无缓存导致的 $O(D^2)$ 重复全表扫描

- **位置**：
  - 核心热点：`src/tokens_cli/dashboard_assets/dashboard.js:684-688`（`allOtherSubModels`）
  - 直接放大器：`src/tokens_cli/dashboard_assets/dashboard.js:875-889`（`allOtherModelsSelected`、`effectiveOtherValue`）与 `dashboard.js:890-903`（`otherSubBreakdownForPeriod`）
  - 主要外层循环调用点：`renderShareStream()`（`dashboard.js:3123-3127`）、`insightDayTotals()`（`dashboard.js:2979-2983`，被 `renderActivityCalendar()` `:3239` 调用）、`selectedRows()`（`dashboard.js:1079-1088`）、`renderBar()`（`dashboard.js:1480`）、`renderTable()`（`dashboard.js:1826`）、`renderDonut()`（`dashboard.js:1589`）。
- **10× 实测耗时**：
  - 首屏加载：调用 **4,256 次**，纯自耗时 **1,015.9 ms**（占 `renderDataViews` 1,706.8 ms 的 **59.5%**）。
  - 切范围 `全部 → 近 7 天`：调用 **3,499 次**，纯自耗时 **783.6 ms**（占 `renderDataViews` 的 **59.6%**）。
  - 切范围 `近 7 天 → 全部`：调用 **4,147 次**，纯自耗时 **976.1 ms**（占 `renderDataViews` 的 **60.2%**）。
  - 切粒度 `按月 → 按日`：调用 **12,150 次**，纯自耗时 **2,714.0 ms**（占 `renderDataViews` 的 **55.7%**）。
- **根因**：`allOtherSubModels()` 没有任何缓存，每次被调用都会完整遍历 `effectiveOtherModelsList()`（即 `DATA.other_models`，10× 时约 1,720 天），逐日做 `Object.entries()` 聚合再执行 `sort()`。而 `effectiveOtherValue()` 和 `otherSubBreakdownForPeriod()` 对每个日期/周期都要调用 `allOtherModelsSelected()` → `allOtherSubModels()`，把本应 $O(D)$ 的单次遍历生生放大成 $O(D^2)$。

### 最慢 #2：`rangeInfo()` → `reportToday()` → `reportTimeZoneIsIana()` 高频重复构造 `Intl.DateTimeFormat`

- **位置**：
  - 核心热点：`src/tokens_cli/dashboard_assets/dashboard.js:719-723`（`reportTimeZoneIsIana`）、`dashboard.js:730-740`（`reportToday`）、`dashboard.js:741-751`（`rangeInfo`）
  - 主要高频调用链：
    - `dayInRange(day, info = rangeInfo())`（`dashboard.js:753`）在以下循环中未传 `info`，触发默认参数逐行求值：`renderGLMCompare()`（`dashboard.js:2421`）、`selectedDailyRows()`（`dashboard.js:4113`）、`newestProjectMoment()`（`dashboard.js:4123`）——后两者由 `buildMomentEvents()`（`dashboard.js:4125-4131`）触发，且单次渲染内 `buildMomentEvents()` 被调用 **2 次**。
    - `periodScopeDays()`（`dashboard.js:775-778`）内部无条件调用 `rangeInfo()`，并在 `otherSubBreakdownForPeriod()`（`:891`）、`otherModelBreakdown()`（`:906`）、`renderTrendLegend()`（`:1657`）、`costComputeView()`（`:6295`）的循环内逐周期调用。
- **10× 实测耗时**：
  - 首屏加载：`rangeInfo()` 被调用 **11,314 次**，合计 **472.7 ms**（其中 `reportTimeZoneIsIana` 自耗时 235.6 ms、`reportToday` 自耗时 233.8 ms，占 `renderDataViews` 的 **27.7%**）。
  - 切范围 `全部 → 近 7 天`：调用 **10,363 次**，合计 **472.5 ms**（占 35.9%）。
  - 切范围 `近 7 天 → 全部`：调用 **12,924 次**，合计 **543.1 ms**（占 33.5%）。
  - 切粒度 `按月 → 按日`：调用 **24,109 次**，合计 **1,015.6 ms**（占 20.8%）。
  - 保存单价 `costSaveDraft()`：虽总 JS 仅 17.3 ms，但仍有 **5.6 ms（32.4%）** 耗在 110 次 `rangeInfo()` 上。
- **根因**：`reportTimeZoneIsIana()`（`:722`）和 `reportToday()`（`:733`）每次调用都会重新 `new Intl.DateTimeFormat('en-US', { timeZone: tz, ... })` 并格式化 `new Date()`。10× 首屏单次渲染竟重复构造了 **22,631 个** `Intl.DateTimeFormat` 实例（切按日粒度高达 **48,219 个**）。

### 最慢 #3：`dailyCostFor()` 全表线性扫描 + `renderDailyModels()` 对折叠明细表全量吐 DOM

- **位置**：
  - 线性扫描热点：`src/tokens_cli/dashboard_assets/dashboard.js:1891-1931`（`dailyCostFor`）
  - 嵌套循环调用点：`dashboard.js:1982-1998`（`dailyModelRows`）与 `dashboard.js:2000-2013`（`glmSeatStats`，由 `renderGLMCompare` `:2052` 调用）
  - 全量 DOM 构建与重复调用：`dashboard.js:2029-2054`（`renderDailyModels`，其中 `:2043` 写入 `#daily-tbody`，`:2050-2051` 与 `renderCoreViews()` `:3586` 重复调用 `renderRequestModels()` 和 `renderRouteMap()`）
  - 连带强制同步回流：`dashboard.js:3323-3328`（`placeHud` 读取 `hud.offsetWidth` / `offsetHeight`，紧随大 DOM 写入后触发整页 Layout）
- **10× 实测耗时与 DOM 影响**：
  - 首屏加载：`renderDailyModels()` 总耗时 **221.5–286.7 ms**，其中 `dailyCostFor()` 被调用 **3,141 次**、纯自耗时 **105.5 ms**，`renderDailyModels()` 自身拼装/解析 HTML 耗时 **24.1 ms**；连带 `renderHud()` 触发强制回流自耗时 **64.1 ms**（CDP `Layout` + `UpdateLayoutTree` 合计 53.8 ms）。
  - 切范围 `近 7 天 → 全部`：`renderDailyModels()` 总耗时 **171.8–222.0 ms**（`dailyCostFor` 3,141 次，自耗时 65.3–89.4 ms）。
  - 切粒度 `按月 → 按日`：`dailyCostFor()` 因高密 BigInt/数组临时分配触发 GC，单次峰值达 337 ms，总自耗时 **459.4 ms**（`renderDailyModels` 总耗时 **563.3–951.7 ms**）。
  - DOM 膨胀：`<details id="daily-table-details">` 默认处于 **折叠（`open: false`）** 状态，却在首屏就被塞入 **62,826 个元素节点**（占全页 78,678 个元素节点的 **79.9%**），显著抬高全页样式重算与任意交互（包括开关设置面板）的基准成本。
- **根因**：`dailyCostFor(day, identity)` 每次都从头遍历全部 `DATA.cost.rows`（10× 为 6,150 行），外层按 `day × model` 调用 3,141 次形成约 **1,930 万次** 内层循环迭代，并在每次命中时重复做 `CostCore.effectivePrice()` 与 `CostCore.parseRate()` 解析。同时 `#daily-tbody` 未按 `<details>` 展开状态延迟渲染。

> **延伸观察（非默认视图下的第 4 热点）**：切换到「按日」粒度时，除上述 3 处外，`renderBar()`（`dashboard.js:1437-1547`，纯自耗时 **335.2 ms**）一次性向宽度 1040 px 的 SVG 写入全部 1,720 组柱体、坐标文字与 `<title>`，`renderTable()`（`dashboard.js:1810-1883`，纯自耗时 **166.9 ms**）向默认折叠的 `<details id="trend-table-details">` 写入 3,440 行 `<tr>`（含内嵌 `<dl>`）并逐行绑定 `pointerenter`/`pointerleave` 监听器，使总 DOM 节点暴涨至 **49.4 万**。

---

## 5. 优化建议（可拆为独立修复单，按收益排序）

| 优先级 | 建议单 | 改动位置 | 预计提速 / 减负 | 口径风险评估 |
| :---: | --- | --- | --- | --- |
| **1** | **缓存 `allOtherSubModels()` 与 `allOtherModelsSelected()`** | `src/tokens_cli/dashboard_assets/dashboard.js:684-688`、`:875-889`、`:890-903`（按 `effectiveOtherModelsList()` 引用与 `state.models` / `state.otherModels` 状态走 `memoDerived` 缓存） | **极高**：10× 首屏 TTI 降 **~1.0 s**（-42%），切范围降 **~0.8–1.0 s**（-50%），切按日降 **~2.7 s**（-44%） | **无口径风险**。纯读派生结果的引用级缓存，受 `invalidateDerived()` 统一失效控制；需注意来源隐藏切换与 `otherModels` 勾选变化时正确失效。 |
| **2** | **缓存时区校验、`Intl.DateTimeFormat` 实例与单次渲染期 `rangeInfo()`** | `src/tokens_cli/dashboard_assets/dashboard.js:719-755`（按 `tz` 缓存 `Intl.DateTimeFormat` 单例与 `iana` 校验布尔值；按分钟或 `stateRevision` 缓存 `rangeInfo()`）、并修复 `:2421`/`:4113`/`:4123` 显式传入 `info`、给 `buildMomentEvents()`（`:4125`）加 `memoDerived` | **很高**：10× 首屏再降 **~470 ms**，切范围再降 **~470–540 ms**，切按日再降 **~1.0 s**；保存单价 JS 耗时降 ~32% | **极低风险**。跨零点场景只需用 `Math.floor(Date.now() / 60000)` 或每次用户交互入口刷新 `today` 即可保持相对日期（今天/昨天/近 7 天）口径与当前完全一致。 |
| **3** | **为 `cost.rows` 建按日索引 + 折叠表格按需渲染** | `src/tokens_cli/dashboard_assets/dashboard.js:1891-1931`（按 `DATA.cost` 预建 `Map<day, row[]>` 并按 `(costPriceRevision, modelIdx)` 缓存解析后 `rates`）、`:2029-2054`（`#daily-table-details` 仅在 `open` 或 `toggle` 展开时渲染 `#daily-tbody`，折叠时只更新 `<summary>` 计数）、`:1810-1883`（`#trend-table-details` 同理延迟渲染，且删去 `:2050-2051` 与 `:3586` 的重复调用） | **高**：10× 首屏与切范围再降 **~200–280 ms**（含消除 `renderHud` 强制回流 ~50 ms），首屏元素节点从 7.9 万降至 **~1.5 万（-80%）**，切范围与开设置面板响应全面变轻 | **无口径风险**。不改变任何计算公式与 CSV 导出路径（导出走 `rawDailyModelRowsForExport()` 独立求值）；唯一需注意 `localizeTableInPlace()` 与测试断言在展开 `<details>` 后能同步渲染出完整行。 |
| **4** | **洞察区范围切换增量高亮 + 真正懒加载 `badges` / `cost`** | `src/tokens_cli/dashboard_assets/dashboard.js:3120-3287`（切时间范围不改模型筛选时，`renderPaceRace` 跳过，`renderShareStream` / `renderActivityCalendar` 复用已算曲线仅更新范围高亮层）、`:2965-2971`（移除 `['badges', 'cost']` 硬编码首屏强渲与永久 `visible=true`，纳入 `IntersectionObserver`；`costSaveDraft()` 若需同步更新可仅在 `rendered` 时刷） | **中**：10× 首屏再降 **~40–60 ms**；叠加建议 1–3 后，切时间范围（尤其是 `全部 → 近 7 天`）可压到 **< 80–120 ms** | **低风险**。需确认现有 Playwright 浏览器测试中依赖 `section-cost` / `section-achievements` 首屏即就绪的用例（如直接查询 DOM 未先滚动）是否需要同步兼容或先滚动触发。 |
| **5** | **按日粒度超长趋势图与明细表防卡死** | `src/tokens_cli/dashboard_assets/dashboard.js:1437-1547`（`renderBar` 当 `rows.length > 180` 时跳过不可见的逐柱 `<text class="xlabel">` 与过密 `<title>`，或提供窗口缩放/分批渲染）、`:1875-1878`（`renderTable` 用 `#tbody` 单一事件委托替代逐行 `pointerenter`/`pointerleave`，大表分页或「加载更多」） | **中（针对按日粒度极高）**：10× `按月 → 按日` 叠加建议 1–3 后可从 **6.08 s** 压到 **< 250 ms**，DOM 节点从 49.4 万降至 **< 2 万** | **需注意交互/可访问性契约**。`renderBar` 注释明确要求「永不抽稀、不重叠」，隐藏或聚合标签前需先确认是否放松该视觉契约；事件委托与表分页不改任何数值口径。 |
| **6** | **Payload 体积与常驻内存瘦身** | `src/tokens_cli/dashboard_payload.py:759-781`（去掉 `day_details` 内与 `cwds`/`sessions` 完全冗余的 `top_cwds`/`top_sessions` 副本；`day_details` 与 `flow` 中的会话标题改为查表索引引用；评估将 `session_series` 仅保留 Top 会话或差分压缩）；`src/tokens_cli/dashboard_assets/dashboard.js:1-36`（`let WIRE = __DATA__`，`decodeWire(WIRE)` 后立即置 `WIRE = null` 释放 V8 堆） | **中（针对文件体积与内存）**：10× HTML 预计从 **9.95 MB → ~5.5–6.5 MB**（-35%~45%），JS 堆峰值降 **~25–35 MB**（-25%~35%），`ParseHTML` / `decodeWire` 耗时同步下降 | **有轻度协议/功能边界影响**：`WIRE = null` 与去 `top_cwds`/`top_sessions` 冗余（前端直接 `.slice(0, 6)`）**零口径变更**；若裁剪 `session_series` 覆盖会话数则会改变低频旧会话的回放可用性，建议单独评审并保持 `dashboard_wire.py` 版本兼容。 |

### 叠加预期效果（10× 规模）

| 阶段 | 10× 首屏 TTI | 10× 切时间范围 (`近7天→全部`) | 10× 切按日粒度 | 10× 首屏元素数 |
| --- | ---: | ---: | ---: | ---: |
| 当前实测 | **2,433 ms** | **1,915 ms** | **6,078 ms** | **78,678** |
| 完成建议 1 + 2（纯缓存） | ~850–950 ms | ~350–450 ms | ~1,800–2,100 ms | 78,678 |
| 完成建议 1 + 2 + 3（+索引与折叠表懒渲） | **~450–550 ms** | **~120–180 ms** | ~650–800 ms | **~15,000** |
| 完成建议 1–6（全部落地） | **~300–400 ms** | **~80–120 ms** | **~200–300 ms** | **~12,000** |
