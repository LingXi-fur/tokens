const WIRE = __DATA__;
const LIVE = __LIVE__;
const IS_DEMO = __DEMO__;
// 后台快照首轮无数据时使用的空壳：仅提供渲染安全的结构，不含任何伪造的 0 值统计。
function emptyLiveShell(){
  return {
    generated:'', anonymized:false, source:[],
    range:{since:'',until:'',latest_backend:'',latest_backend_folded:false},
    models:[], other_models:[], pretty:{}, colors:{},
    cache_read:[], hourly:[], day_details:{},
    block:{total:0,buckets:[]}, top_cwds:[], session_series:[], session_context:{},
    n_cwds:0, n_sessions:0, max_turns:0, provenance:{},
    achievement_stats:{}, achievement_daily:[],
    reuse:{day:[],week:[],month:[]}, day:[], week:[], month:[],
    request_models:[],
    snapshot:{snapshot_schema:'',metric_schema:'',timezone:'',coverage:{first_day:null,last_day:null},id:''},
    outcomes:{schema:3,range:{since:null,until:null},status:'unavailable',reasons:{},totals:{sessions:0,tokens:0,cost:0,commits:0,no_session_commits:0,sessions_without_commits:0,no_repo_sessions:0,added:0,deleted:0,files:0,surviving:0,settled_cost:0,rework_tax:0,retained_per_dollar:0,retained_per_dollar_settled:0,cost_per_commit:0},days:[],projects:[],models:[],sources:[],tasks:null,no_commit_sessions:[],no_repo_sessions:[]},
  };
}
function decodeWire(wire){
  if(wire==null)return emptyLiveShell();
  if(wire.v!==1)throw new Error('Unsupported dashboard data version');
  const table=wire.s||[],mark='§';
  const decode=value=>{
    if(typeof value==='string'){
      if(!value.startsWith(mark))return value;
      if(value.startsWith(mark+mark))return value.slice(1);
      return table[parseInt(value.slice(1),36)];
    }
    if(Array.isArray(value))return value.map(decode);
    if(value&&typeof value==='object'){const out={};Object.entries(value).forEach(([key,item])=>out[decode(key)]=decode(item));return out;}
    return value;
  };
  return decode(wire.d);
}
let DATA = decodeWire(WIRE);
if (WIRE && typeof WIRE === 'object') { WIRE.d = null; WIRE.s = null; }
// LIVE 归一化：兼容旧后端（缺 has_snapshot/refreshing/checked_at/revision 时按旧语义兜底）。
const liveConfig=(()=>{
  if(!LIVE||!LIVE.enabled)return {enabled:false};
  const interval=Math.max(0,Number(LIVE.interval||300)||0);
  const hasSnapshot=Object.prototype.hasOwnProperty.call(LIVE,'has_snapshot')?!!LIVE.has_snapshot:true;
  return {
    enabled:true,
    onDemand:LIVE.on_demand===true,
    interval,
    pollInterval:Math.max(1,Math.min(60,Number(
      Object.prototype.hasOwnProperty.call(LIVE,'poll_interval')&&LIVE.poll_interval!=null
        ?LIVE.poll_interval:interval
    )||60)),
    hasSnapshot,
    refreshing:!!LIVE.refreshing,
    error:LIVE.error||null,
    errorDetails:LIVE.error_details||null,
    checkedAt:LIVE.checked_at||null,
    revision:(LIVE.revision==null?null:LIVE.revision),
    etag:LIVE.etag||null,
    restored:LIVE.restored===true,
    storageWarning:LIVE.storage_warning==='write_failed'?'write_failed':null,
    scan:LIVE.scan||null,
  };
})();
// 后台页首轮无快照：渲染准备空壳，不显示任何伪造 0 值。
let livePrepare = liveConfig.enabled && !liveConfig.hasSnapshot;
const I18N_EXACT = Object.freeze({
  '显示的工具':'Visible Tools','跳至主内容':'Skip to main content','设置':'Settings','设置与模块开关':'Settings & module toggles','显示设置':'Display settings','界面语言':'Language','切换中英文':'Switch zh / en','单价、预算与额度':'Pricing & budgets','环境动效':'Ambient motion','深度分析与数据体检':'Deep analysis & diagnostics','近 6 个小时桶分布':'Last 6 hourly buckets distribution','会话回放逐轮 Token 波形':'Session replay per-turn token waveform','含全部工具':'All tools','点击恢复显示全部工具':'Click to show all tools','至少保留一个工具':'Keep at least one tool visible','已恢复显示全部工具':'All tools shown',
  '下载当前明细为 CSV（始终包含全部工具）':'Download current details as CSV (always includes all tools)',
  '导出每日模型用量为 CSV（始终包含全部工具）':'Export daily model usage as CSV (always includes all tools)',
  '导出费用明细为 CSV（始终包含全部工具）':'Export cost details as CSV (always includes all tools)',
  '模型对比 · 谁最划算':'Model comparison · Best value',
  '花费按会话内各模型的实际用量精确拆分；提交与行数按花费占比分摊；样本少（会话 < 3 或已定案花费 < $1）不参与排名。':'Spend is split exactly by each model’s usage in the session; commits and lines follow that spend share. Low sample (fewer than 3 sessions or under $1 settled spend) is not ranked.',
  '模型对比':'Model comparison','任务成本':'Task cost','按模型':'By model','按工具':'By tool',
  '任务成本 · 按 agent':'Task cost · By agent','按 agent 的任务成本，可横向滚动':'Task cost by agent; horizontally scrollable','数据来自 agent-taskboard；会话段按 [from, to) 匹配，价格与费用账本一致。':'From the agent-taskboard export; session segments use [from, to) and the cost ledger\'s reference prices.',
  '按模型或按工具对比':'Compare by model or tool',
  '按模型或工具的价值对比，可横向滚动':'Value comparison by model or tool; horizontally scrollable',
  'Gemini total 以日志报告值为准；通常有 session，但缺少 cwd。':'Gemini totals use the reported log value; session is usually available, but cwd is often missing.',
  'Codex input 通常包含 cached input；当前记录通常缺少 cwd 与 session。':'Codex input usually includes cached input; current records often lack cwd and session.',
  'OpenCode total = input + output + reasoning + cache read/write；input 不含缓存，reasoning 单列；保留 cwd 与 session。':'OpenCode total = input + output + reasoning + cache read/write; input excludes cache, reasoning is counted separately; cwd and session are kept.',
  '统计范围':'Statistics scope','范围':'Scope','快照说明':'Snapshot details','用量总览':'Usage overview',
  '归因':'Attribution','CHANGE ATTRIBUTION · 变化归因':'CHANGE ATTRIBUTION','这一期，变化从哪里来':'What drove this period’s change','与趋势卡共用比较窗口':'Uses the same comparison window as Trend','需要连续两期且上期 Token 大于 0':'Requires two consecutive periods and a previous total above 0','暂无可比窗口':'No comparable window','当前范围无法形成可靠归因；切换到有连续数据的周或月再看。':'This range cannot support reliable attribution. Switch to a week or month with consecutive data.','没有足够的同期数据可拆解。':'Not enough comparable data to attribute.','各模型与上一比较窗口持平。':'All models are unchanged from the previous comparison window.','单独打开完整成就册':'Open full achievement archive','📜 单独打开完整成就册 →':'📜 Open full achievement archive →','LOCAL ACHIEVEMENT ARCHIVE · 本地成就档案':'LOCAL ACHIEVEMENT ARCHIVE','搜索成就':'Search achievements','搜索成就（名称/故事/条件/分类）…':'Search achievements (name/story/condition/category)…','⧉ 复制链接':'⧉ Copy link','环比':'vs prior period','较上期同期':'vs same point in prior period','其余':'Other','已恢复时间序':'Restored chronological order','达成条件：':'Unlock condition: ','报告范围开始时已达成':'Already unlocked at report start','解锁日期不可从当前聚合数据还原':'Unlock date cannot be reconstructed from current aggregate data','范围语义：当前报告快照。阶位不是全球用户稀有度。':'Scope: current report snapshot. Tiers do not represent global user rarity.','一枚新坐标已进入图鉴。':'A new coordinate has entered the archive.','稳定积累开始显出自己的轮廓。':'Steady accumulation is beginning to reveal its shape.','跨过高门槛，留下值得回看的金色刻度。':'Cross a high threshold and leave a golden marker worth revisiting.','抵达阶梯远端，让这枚印记折射出彩钻光谱。':'Reach the far end of the track and let this mark refract a prismatic spectrum.',
  '第一束 Token 已点亮，故事从终端光标后开始。':'The first Token glow is on; the story begins beyond the terminal cursor.','穿过亿级洪流，工作区和理智都还在线。':'Survive a hundred-million-token flood with workspace and sanity still intact.','把重复计算埋进缓存，让下一次回答从捷径醒来。':'Bury repeated work in cache so the next answer wakes on a shortcut.','输出比输入更辽阔，一句咒语召来整片文本星云。':'Make output wider than input; one incantation summons a nebula of text.','跨项目、跨模型、跨昼夜，把整座技术栈飞成轨道站。':'Cross projects, models, and nights until the whole stack becomes an orbital station.','夜色最深时，调用计数仍像机房指示灯一样闪烁。':'At the darkest hour, call counts still blink like server-room lights.','十亿 Token 在同一天越过视界，连刻度都开始弯曲。':'A billion Tokens cross the horizon in one day, bending even the scale.','微小的一粒输入，已经让这座本地宇宙开始运转。':'One tiny input has already set this local universe in motion.','万亿 Token 堆成大陆；这里不再是记录，而是一部编年史。':'A trillion Tokens form a continent; this is no longer a log, but a chronicle.','图鉴青铜阶位':'Catalog Bronze tier','图鉴白银阶位':'Catalog Silver tier','图鉴黄金阶位':'Catalog Gold tier','图鉴彩钻阶位':'Catalog Prismatic tier',
  '点我有惊喜':'Click for a surprise','点我':'Click me','Token 用量':'Token Usage','查看数据可信度':'View data provenance','数据体检 —':'Data Health —','用量状态计算中':'Calculating usage status','状态 —':'Status —','切换主题':'Switch theme','主题：自动':'Theme: Auto','环境动效强度':'Ambient motion intensity','动效 · 自动':'Motion · Auto','动效 · 完整':'Motion · Full','动效 · 克制':'Motion · Low','动效 · 关闭':'Motion · Off','模块开关':'Module settings','显示模块':'Visible Modules','趣味换算':'Fun Conversions','5h 计费块':'5h Usage Blocks','每天趋势':'Daily Trend','作息织锦':'Activity Tapestry','每模型趋势':'Per-model Trend','数据可信度':'Data Provenance','项目透镜':'Project Lens','复用之河':'Reuse River','Token 流光图':'Token Flow Map','Token 年鉴':'Token Almanac','成就徽章':'Achievements','Top 榜':'Top Lists','Dashboard 区域导航':'Dashboard section navigation','总览':'Overview','趋势':'Trend','体检':'Health','年鉴':'Almanac','项目':'Projects','节奏':'Rhythm','复用':'Reuse','流光':'Flow','成就':'Achievements','查看当前视图状态':'View current state','月 · 全部模型 · 全景':'Month · All models · Overview','Current View · 当前视图':'Current View','⧉ 复制视图链接':'⧉ Copy view link','📋 复制文字摘要':'📋 Copy text summary','↺ 恢复全景':'↺ Reset view','Signal Dock 信号坞':'Signal Dock','悬停或聚焦数据以 Peek':'Hover or focus data to Peek','还没有选择信号':'No signal selected','清除固定信号':'Clear pinned signal','模型、周期、项目与会话可以先 Peek；固定 Pin 后，继续比较兼容的本地聚合证据。':'Peek models, periods, projects, and sessions. Pin one to compare compatible local aggregate evidence.','未固定信号':'No pinned signal','悬停或聚焦以查看':'Hover or focus to inspect','固定后再 Peek 一个兼容信号':'Pin, then Peek a compatible signal','选择一个信号':'Select a signal','按住 Alt / Option 临时查看精确值':'Hold Alt / Option to reveal exact values','⌥ 精确层':'⌥ Exact values','沿当前范围开始数据寻迹（I）':'Start a Data Trail for the current scope (I)','⌁ 开始寻迹':'⌁ Start Trail','退出回看（Esc）':'Exit time probe (Esc)','退出时光探针':'Exit time probe','数据寻迹':'Data Trail','沿当前范围检查模型、项目、会话与 Context 证据；不会改变筛选，除非你明确选择。':'Inspect model, project, session, and context evidence in the current scope. Filters change only when you explicitly choose.','← 上一步':'← Back','关闭数据寻迹':'Close Data Trail','关闭':'Close','数据寻迹步骤':'Data Trail steps','总 token':'Total tokens','复制总 Token 精确值':'Copy exact total Token value','复制精确值':'Copy exact value','缓存命中 · Read':'Cache share · Read','调用次数':'Calls','命中模型数':'Models used','主力模型':'Primary model','粒度与筛选':'Granularity & Filters','统计粒度':'Aggregation granularity','按日':'Daily','按周':'Weekly','按月':'Monthly','日':'Day','周':'Week','月':'Month','模型筛选':'Model filters','全选':'Select all','清空':'Clear','撤销':'Undo','每期 token（按模型堆叠）':'Tokens per period (stacked by model)','按住预览上一期轮廓；点击固定对比':'Hold to preview the prior period; click to pin comparison','◫ 按住对比':'◫ Hold to Compare','拖动或用方向键预览 · Enter / Space / 点击提交':'Drag or use arrow keys to preview · Enter / Space / click to commit','数据可信度实验室 · DATA PROVENANCE':'DATA PROVENANCE LAB','解释这份快照能支持哪些分析，以及某些视图为什么可能稀疏':'Explains which analyses this snapshot supports and why some views may be sparse','复制体检摘要':'Copy health summary','Token 年鉴 · 会记得你的 Dashboard':'Token Almanac · Local Dashboard Memory','✦ 打开时间胶囊':'✦ Open Time Capsule','导出年鉴':'Export Almanac','清除本地年鉴':'Clear Local Almanac','赛季星图':'Season Atlas','Token 赛季，使用方向键浏览':'Token seasons; use arrow keys to browse','🏆 Achievement Center · 成就中心':'🏆 Achievement Center','解锁日期以本报告范围为界；阶位表示图鉴门槛，不代表全球用户稀有度':'Unlock dates are bounded by this report. Tiers describe catalog thresholds, not global rarity.','LAST UNLOCK · 最近解锁':'LAST UNLOCK','最近达成':'Recent Unlocks','距离最近的目标':'Nearest Goals','每个阶梯只推荐下一枚':'Only the next goal in each track is recommended','收藏与阶位':'Collection & Tiers','📜 查看完整图鉴与详情 →':'📜 View Full Catalog & Details →','项目透镜 · Project Lens':'Project Lens','追踪一个项目在当前粒度、模型筛选与时光探针下的 Token 轨迹':'Track one project across the current granularity, model filters, and time probe','选择项目':'Select project','项目 Token 趋势':'Project Token trend','项目趋势明细，可横向滚动':'Project trend details; horizontally scrollable','趣味换算 · 你的 token 约等于':'Fun Conversions · Your tokens are roughly','换一组':'Shuffle','🎲 换一组':'🎲 Shuffle','近 6 个小时桶，非计费窗口':'Last 6 Hourly Buckets · Not a Billing Window','每天 · 近 14 天':'Daily · Recent 14 Days','作息织锦 · 14 天 × 24 小时':'Activity Tapestry · 14 Days × 24 Hours','每一个方格，都是一小时留下的算力纹理':'Each cell represents one hour of Token activity','静':'Quiet','沸':'Peak','今日 token 运势':'Today’s Token Fortune','模型占比':'Model Share','Context Reuse River · 上下文复用之河':'Context Reuse River','Input / Output / Cache Read / Cache Write 随时间流动，观察上下文何时开始被记住':'Input / Output / Cache Read / Cache Write over time, showing when context starts being reused','上下文复用构成随时间变化':'Context reuse composition over time','悬停或用方向键检查每一期的 Token 构成。':'Hover or use arrow keys to inspect each period’s Token composition.','Token 流光图 · 项目 → 模型 → 会话':'Token Flow Map · Project → Model → Session','光带宽度对应真实 Token 流量；悬停或聚焦 Peek，点击 Pin 到 Signal Dock':'Band width represents actual Token flow. Hover or focus to Peek; click to Pin in Signal Dock.','保存当前流光图为 SVG':'Save current flow map as SVG','保存 SVG':'Save SVG','项目到模型再到会话的 Token 流光图':'Token flow from projects to models to sessions','悬停或聚焦节点查看真实流向，点击项目或模型可锁定链路。':'Hover or focus nodes to inspect actual flow; click a project or model to lock the path.','保存 SVG':'Save SVG','每模型趋势 · 日':'Per-model Trend · Daily','▶ 播放':'▶ Play','明细':'Details','下载当前明细为 Markdown':'Download current details as Markdown','◇ 导出 MD':'◇ Export MD','下载当前明细为 CSV':'Download current details as CSV','⤓ 导出 CSV':'⤓ Export CSV','Token 明细，可横向滚动':'Token details; horizontally scrollable','Top 项目 / 会话':'Top Projects / Sessions','烧 token 的项目（cwd）':'Projects by tokens (cwd)','烧 token 的会话':'Sessions by tokens','✦ 生成 Token 护照':'✦ Generate Token Passport','▤ 打印 Token 收据':'▤ Print Token Receipt','返回数据宇宙顶部':'Return to the top','返回顶部':'Back to top','Token 分享卡':'Token share card','关闭分享卡':'Close share card','保存为 HTML':'Save as HTML','命令面板':'Command palette','输入命令或搜索…（例如：月、暗、导出）':'Type a command or search… (for example: month, dark, export)','关闭时间胶囊':'Close time capsule','来自过去快照的数据来信':'A Message from Past Snapshots','← 上一页':'← Previous','下一页 →':'Next →','🏆 成就图鉴':'🏆 Achievement Catalog','搜索成就':'Search achievements','搜索 2000+ 成就（名称/描述/分类）…':'Search 2,000+ achievements (name, description, category)…','筛选成就':'Filter achievements','全部':'All','已解锁':'Unlocked','未解锁':'Locked','隐藏':'Hidden','青铜':'Bronze','白银':'Silver','黄金':'Gold','彩钻':'Prismatic','庆祝成就进度':'Celebrate achievement progress','选择一枚成就查看状态、日期、目标与图鉴阶位。':'Select an achievement to inspect status, date, target, and catalog tier.','快捷键与交互说明':'Keyboard Shortcuts & Interaction Guide','关闭快捷键帮助':'Close keyboard shortcuts','切换日 / 周 / 月':'Switch day / week / month','打开命令面板':'Open command palette','切换主题':'Switch theme','导出当前 CSV':'Export current CSV','退出时光探针 / 关闭弹层':'Exit time probe / close overlay','打开本帮助':'Open this guide','流光节点锁定 / 回放':'Pin flow node / replay','浏览年鉴赛季 / 胶囊章节':'Browse Almanac seasons / capsule chapters','打开赛季详情':'Open season details','打开 / 返回数据寻迹':'Open / return to Data Trail','寻迹步骤前后移动':'Move between trail steps','寻迹选项浏览':'Browse trail options','选择线索 / 打开证据':'Select clue / open evidence','寻迹返回上一步':'Go back one trail step','先关闭寻迹，再退出时光探针':'Close Data Trail before exiting the time probe','悬停 / 聚焦 · 点击':'Hover / focus · click','清除 Pin / 精确层':'Clear Pin / exact layer','临时显露精确值与分母':'Temporarily reveal exact values and denominators','按住 ⌥ Alt':'Hold ⌥ Alt','临时查看上一期轮廓':'Temporarily view prior-period outline','按住 C':'Hold C','固定 / 取消上一期对比':'Pin / unpin prior-period comparison','点击“按住对比”':'Click “Hold to Compare”','点击 · 全选 / 清空 / 撤销':'Click · select all / clear / undo','复制总 Token 精确值':'Copy exact total Token value','⧉ 复制按钮':'⧉ Copy button','会话回放':'Session Replay','会话回放轮次':'Session replay turn','无数据':'No data','暂无足够数据':'Not enough data yet','当前范围没有记录':'No records in the current scope','没有选择模型':'No models selected','当前时光探针没有活动':'No activity in the current time probe','当前日志缺少所需字段':'Required fields are missing from current logs','当前范围没有可显示数据':'No displayable data in the current scope','恢复全部模型':'Restore all models','查看数据体检':'View data health','自动':'Auto','亮色':'Light','暗色':'Dark','全景':'Overview','已固定':'Pinned','临时预览':'Preview','全部模型':'All models','时光探针':'Time Probe','时间范围':'Date range','已恢复月度全景':'Monthly overview restored','当前视图链接已复制':'Current view link copied','复制失败，请从地址栏复制':'Copy failed; copy from the address bar','精确层已固定':'Exact values pinned','精确层已取消固定':'Exact values unpinned','幻影对比已固定':'Prior-period comparison pinned','幻影对比已取消':'Prior-period comparison unpinned','正在临时预览上一期轮廓':'Previewing the prior-period outline','已复制':'Copied','复制失败':'Copy failed','调用':'Calls','Markdown 报告已生成':'Markdown report generated','分享卡已保存为 HTML':'Share card saved as HTML','当前范围':'Current scope','模型线索':'Model clue','证据分支':'Evidence branch','深入模块':'Open module','当前全景':'Current overview','无可比较上一期':'No comparable prior period','先选择一个模型线索。':'Select a model clue first.','范围':'Scope','粒度':'Granularity','模型覆盖':'Model coverage','调用记录':'Call records','项目证据':'Project evidence','会话证据':'Session evidence','Context 证据':'Context evidence','当前不可用':'Unavailable','证据边界':'Evidence boundary','需要 Pin 与 Peek 两个信号':'Pin and Peek are both required','混合类型仅并排查看，不计算 Delta':'Mixed types are shown side by side without Delta','同类型本地聚合可比较':'Same-type local aggregates are comparable','模型':'Model','周期':'Period','信号':'Signal','起始':'Start','至今':'Present','当前筛选无观察值':'No observations under current filters','无上一期':'No prior period','无百分比变化':'No percentage change','无上一期绝对变化':'No prior-period absolute change','无上一期百分比变化':'No prior-period percentage change','无模型构成':'No model composition','当前探针范围':'Current probe scope','当前报告范围':'Current report scope','最多最近 200 轮':'Most recent 200 turns maximum','完整保留序列':'Complete retained series','横轴是轮次，不代表耗时':'Horizontal axis is turn number, not elapsed time','未触及 200 轮边界':'Did not reach the 200-turn limit','回放不按模型或时光探针裁剪':'Replay is not clipped by model or time probe','当前信号没有可比较 Token 聚合':'Current signal has no comparable Token aggregate','缺少可比较聚合':'No comparable aggregate','Peek 相对 Pin':'Peek relative to Pin','只看此模型':'Show only this model','打开会话回放':'Open Session Replay','本地上下文':'Local context','当前范围信号':'Current-scope signal','已清除 Pin':'Pin cleared','已退出时光探针':'Time probe exited','已恢复全部模型':'All models restored','跟随系统主题':'Follow system theme','亮色主题':'Light theme','暗色主题':'Dark theme','导出 CSV':'Export CSV','导出 Markdown':'Export Markdown','查看快捷键与交互说明':'View keyboard shortcuts and interaction guide','打开模块开关':'Open module settings','无匹配结果 · 试试 whoami、42、matrix、coffee':'No matches · Try whoami, 42, matrix, or coffee','范围快照':'Scope snapshot','日期未知':'Date unknown','缺少可比较的日期范围':'No comparable date range','刚刚同步':'Just synced','最后数据日与生成日一致':'Last data day matches generation day','近期快照':'Recent snapshot','历史快照':'Historical snapshot','等待数据':'Waiting for data','当前范围没有可体检的已解析记录。':'No parsed records to inspect in the current scope.','项目透镜':'Project Lens','会话回放':'Session Replay','作息分析':'Activity Analysis','复用之河':'Reuse River','流光关系':'Flow Relationships','当前范围缺少所需数据。':'Required data is unavailable in the current scope.','时间戳':'Timestamps','项目字段':'Project fields','会话字段':'Session fields','标准化组成字段':'Normalized composition fields','已解析记录':'Parsed records','回放保留':'Replay retention','当前筛选下无项目':'No projects under current filters','项目 Token':'Project Tokens','当前占比':'Current share','活跃期':'Active periods','峰值期':'Peak period','范围内首次观察':'First observed in scope','主力模型':'Primary model','当前筛选没有可导出的流向':'No exportable flow under current filters','当前流光图已保存为 SVG':'Current flow map saved as SVG','数据不足':'Insufficient data','截至':'Through','最高 Token 日':'Highest-token day','最活跃时刻':'Most active hour','▶ 播放':'▶ Play','⏸ 暂停':'⏸ Pause','至少需要两期数据才能计算状态':'At least two periods are required to calculate status','升温':'Rising','此前均值为 0，本期出现新活动':'Prior average was zero; new activity appeared this period','平稳':'Steady','本期与此前均值均为 0':'Both this period and the prior average are zero','降温':'Falling','数据体检摘要已复制':'Data health summary copied','继续':'Continue','开始':'Start','开始 · 数据寻迹':'Start · Data Trail','继续 · 数据寻迹':'Continue · Data Trail','跳转 · 费用账本':'Go to · Cost Ledger','打开 · 单价设置':'Open · Unit Prices','跳转 · 每日模型':'Go to · Daily Model Usage','跳转 · 工作模式图鉴':'Go to · Work Mode Atlas','打开 · 成就图鉴':'Open · Achievement Catalog','撒花彩蛋':'Celebrate confetti','数据':'Data','请求名到后端名的 Token 流向图':'Token flow diagram from request names to backend models','点击展开/收起 Other 中的具体模型':'Click to expand/collapse models inside Other','未识别的剩余量':'Unidentified remainder','。上一期指同一粒度中紧邻的上一条可用聚合记录；Token 增减不代表更好或更差。':' (prior period means the immediately preceding available aggregate in the same granularity; Token changes are neither better nor worse.)','下一步会选择临时模型线索，不会偷偷修改页面筛选。':'Next, pick a temporary model clue without silently changing page filters.','查看模型线索 →':'Browse model clues →','当前范围没有已选模型数据。':'No selected model data in the current scope.','恢复模型后才能继续寻迹。':'Restore models before continuing the trail.','选择模型只决定这条证据线；点击“只看此模型”才会修改全局筛选。':'Selecting a model only sets this evidence trail; clicking “Show only this model” changes global filters.','模型线索，使用上下方向键浏览':'Model clues; use Up and Down arrow keys to browse','证据分支，使用上下方向键浏览':'Evidence branches; use Up and Down arrow keys to browse','展开证据 →':'Inspect evidence →','的三类证据是同范围、同模型的平行聚合；项目与会话之间不构造配对关系。':"'s three evidence branches are parallel aggregates under the same scope and model; no project-to-session pairing is inferred.",'Enter 查看证据':'Press Enter to inspect','打开项目透镜':'Open Project Lens','打开报告内实际保留的完整会话序列':'Open the retained session turn sequence in this report','项目证据边界':'Project evidence scope','会话证据边界':'Session evidence scope','项目证据遵守当前范围与寻迹模型。':'Project evidence follows the current scope and trail model.','回放不会按寻迹模型或时光探针周期裁剪；每会话最多保留最近 200 轮。':'Replay is not clipped by the trail model or time probe; up to the most recent 200 turns are kept per session.','项目和会话是平行聚合，不是已证明的关联。':'Projects and sessions are parallel aggregates, not a proven pairing.','前往复用之河 →':'Go to Reuse River →','Cache Read 是缓存 Token 读取量，不等于已确认的货币节省。Other 是标准化分量与来源 total 对齐后的剩余量，非零时不会隐藏。':'Cache Read measures tokens read from cache, not confirmed monetary savings. Other is the residual aligning normalized components with source totals, kept visible when nonzero.','原寻迹模型已不在全局筛选中，已返回模型线索。':'The trail model is no longer in the global filter; returned to model clues.','已前往项目透镜。':'Navigated to Project Lens.','正在打开会话回放；回放不按寻迹模型或周期裁剪。':'Opening Session Replay; replay is not clipped by trail model or period.','已前往 Context Reuse River。':'Navigated to Context Reuse River.','已解锁成就':'Unlocked Achievements','加载更多已解锁成就':'Load more unlocked achievements','按分类浏览 · 当前显示':'Browse by category · shown','跳转 · 总览':'Go to · Overview','跳转 · 趋势':'Go to · Trend','跳转 · 数据可信度实验室':'Go to · Data Provenance Lab','跳转 · Token 年鉴':'Go to · Token Almanac','打开 · 数据时间胶囊':'Open · Data Time Capsule','跳转 · 项目透镜':'Go to · Project Lens','跳转 · 节奏':'Go to · Rhythm','跳转 · Context Reuse River':'Go to · Context Reuse River','跳转 · 用量去向':'Go to · Token Flow Map','跳转 · 成就':'Go to · Achievements','跳转 · Top':'Go to · Top','下一个数据时刻':'Next data moment','当前筛选没有可回看的数据时刻':'No data moments under current filters','切换幻影对比':'Toggle prior-period comparison','复制当前视图链接':'Copy current view link','成就未找到':'Achievement not found','不可用':'Unavailable','当前报告没有可划分的活跃赛季。':'No active seasons can be derived from this report.','本地年鉴已导出为 JSON':'Local Almanac exported as JSON','Token 年鉴历史已清除，并以当前快照重新建立基线':'Token Almanac history cleared; current snapshot is now the new baseline','图鉴':'Catalog','阶位':'Tier','来源':'Source','已解锁':'Unlocked','未解锁':'Locked','隐藏成就，达成自动揭晓':'Hidden achievement; revealed when unlocked','已达成':'Unlocked','这是什么：':'What this is:','怎么读：':'How to read:','成就 = 本地日志聚合指标的阶梯门槛（累计、连续、缓存、模型 / 项目 / 会话、作息节奏、数字彩蛋…）。当前报告范围内指标首次 ≥ 门槛即解锁；点击任意徽章可查看指标、阈值与达成日期。':'Achievements are ladder thresholds over metrics aggregated from your local logs (totals, streaks, cache, models / projects / sessions, rhythm, number eggs…). Within the current report range, a metric first crossing a threshold unlocks it; click any badge to inspect its metric, threshold, and unlock date.','青铜 → 白银 → 黄金 → 彩钻只表示门槛在阶梯中的位置；隐藏成就达成后自动揭晓；「本设备新观察」= 与上一次快照对比新增。全部计算仅在本机完成，不参与任何全球排名。':'Bronze → Silver → Gold → Prismatic only marks a threshold\\\'s position in its ladder. Hidden achievements reveal themselves on unlock; "new on this device" means new since the previous snapshot. Everything is computed locally — no global ranking.','把本地日志聚合出的指标（累计、连续、缓存、模型、作息、彩蛋）拆成 3000+ 道阶梯门槛，报告范围内首次越过即解锁；纯本地收藏，阶位不代表全球用户稀有度':'Turns metrics aggregated from your local logs (totals, streaks, cache, models, rhythm, eggs) into 3,000+ ladder thresholds — first crossing within the report range unlocks one. A purely local collection; tiers are not global rarity.','本地快照收藏':'Local snapshot collection','最早':'Earliest','最新':'Latest','当前报告全部数据':'All data in current report','还没有可展示的已解锁成就。':'No unlocked achievements to display yet.','当前聚合快照无法还原精确达成日期。':'The current aggregate snapshot cannot reconstruct exact unlock dates.','当前没有适合推荐的单调目标。':'No suitable monotonic goals to recommend.','已解锁':'Unlocked','最高阶位':'Highest tier','图鉴总数':'Catalog total','尚未达成':'Not unlocked yet','当前显示':'Currently shown','个分类':'categories','总图鉴':'Catalog total','展开分类时按需渲染':'Categories render on demand when expanded','该会话无逐轮数据':'No per-turn data for this session','（最近 200 轮）':'(most recent 200 turns)','轮':'turn','当前轮':'Current turn','累计':'Cumulative','累计占比':'Cumulative share','稳定':'Stable','tk · 紧凑显示':'tk · compact','已选':'Selected','个模型 · 覆盖':'models · coverage','实体分析较完整':'Strong entity coverage','在已解析记录中，时间、项目、会话和标准化 Token 组成字段可用性较高。':'Parsed records have strong coverage for time, project, session, and normalized Token composition.','每个会话最多保留最近 200 轮':'Each session retains at most the most recent 200 turns','Claude total 由 input、output、cache read/write 组成；通常保留 cwd 与 session。':'Claude totals include input, output, cache read, and cache write; cwd and session are usually available.','近 6 个小时桶（按生成时刻往前）':'Recent 6 hourly buckets (counting back from generation time)','日间稳定型':'Daytime Steady','算力主要沿着白昼平稳展开。':'Token activity is spread steadily through daylight hours.','运势':'Fortune','宜':'Do','忌':'Avoid','峰值时段':'Peak hour','算力最常在':'Activity most often peaks at','亮起。':'peaks.','最近 14 天每小时 Token 作息织锦':'Hourly Token activity tapestry for the recent 14 days','每小时 token 分布':'Hourly Token distribution','需要已解析记录包含 cwd 项目路径':'Requires parsed records with cwd project paths','需要已解析记录可归属到 session，且逐轮值实际保留在回放序列中':'Requires parsed records attributable to sessions with per-turn values retained in replay','需要已解析记录含可解析时间戳':'Requires parsed records with parseable timestamps','需要标准化 input/output/cache read/cache write 组成字段可用':'Requires normalized input/output/cache read/cache write composition fields','需要已解析记录包含项目或会话 identity':'Requires parsed records with project or session identity'
});
const I18N_CORE_EXACT = Object.freeze({
  '日期':'Date','周(始)':'Week','月份':'Month','已解析记录':'parsed records','自动':'Auto','静态快照':'Static snapshot','静态离线快照':'Static offline snapshot','本地实时':'Live locally','正在检查':'Checking','刚刚更新':'Just updated','刷新已暂停':'Refresh paused','实时刷新频率':'Live refresh frequency','刷新 · 1 分钟':'Refresh · 1 minute','刷新 · 5 分钟':'Refresh · 5 minutes','刷新 · 15 分钟':'Refresh · 15 minutes','刷新 · 30 分钟':'Refresh · 30 minutes','刷新 · 暂停':'Refresh · Paused','暂时断开':'Temporarily disconnected','同步错误':'Sync error','0 条流光链路':'0 flow links','Token 流光图，可横向滚动':'Token Flow; horizontally scrollable','合成 Demo':'Synthetic Demo','仅使用生成的示例数据；未读取本机 AI CLI 日志。':'Generated sample data only; no local AI CLI logs were read.'
});
const I18N_LABS_EXACT = Object.freeze({
  '初心':'First Spark','静默':'Quiet','迁徙':'Migration','潮涌':'Surge','恒定':'Steady','回声':'Echo',
  '当前报告没有活跃赛季。':'No active seasons in this report.',
  '过去的快照回信了':'Past snapshots replied','内容与既有快照相同':'Content matches an existing snapshot','发现新的快照内容':'New snapshot content found','总量没有可辨认变化':'No discernible change in total','新的 Token 已进入年鉴':'New Tokens entered the Almanac','当前范围比上一快照更窄':'Current scope is narrower than the prior snapshot','当前聚合总量相对上一份本地快照的差异。':'Difference in aggregate total relative to the prior local snapshot.','这通常来自日期范围收缩；年鉴不会把它描述为负向表现。':'This usually comes from narrowing the date range; the Almanac never treats it as negative performance.','旧纪录仍在轨道上':'Standing records remain on track','当前快照没有超过本设备此前观察到的个人纪录；保持不变也是一种真实状态。':'The current snapshot did not surpass personal records observed on this device; holding steady is a real state too.','0 项新纪录':'0 new records','只与本设备既有快照比较':'Compared only with snapshots on this device','主力模型发生迁徙':'Primary model shifted','主力模型方向保持稳定':'Primary model held steady','当前快照不足以比较主力模型。':'Current snapshot is insufficient to compare primary models.','当前赛季继续生长':'Current season continues to grow','年鉴出现了新的赛季章节':'A new season chapter appeared in the Almanac','打开时间胶囊查看完整变化':'Open the Time Capsule to inspect full changes','旧纪录仍在本地历史中保持':'Standing records remain in local history',
  'FIRST OBSERVATION · 初次装订':'FIRST OBSERVATION · BASELINE','年鉴已安静地记住这份快照':'The Almanac quietly saved this snapshot','首次打开只建立基线，不会把旧数据假装成刚刚发生。下一份不同快照到来时，时间胶囊才会回信。':'The first visit only establishes a baseline; old data is never presented as newly occurring. The time capsule responds after a different snapshot arrives.','月界或 ≥7 日静默切季':'A month boundary or ≥7 silent days starts a new season','初生':'Dawn','最长连续活跃':'Longest active streak','单会话累计轮数':'Most turns in one session','单日缓存量峰值':'Daily cache-read peak','单日调用峰值':'Daily call peak','单日输入峰值':'Daily input peak','单日输出峰值':'Daily output peak','单日 Token 峰值':'Daily Token peak','单小时峰值':'Hourly peak','单日模型多样性':'Daily model diversity','首次观察':'First observed','报告范围开始时已在保持':'Already held at report start','本地快照收藏':'Local snapshot collection','小成':'Early Progress','摸鱼':'Getting Started','顺手':'Comfortable','坚持':'Persistent','起步':'First Steps','连胜':'Streak','上手':'Getting the Hang of It','熟练':'Proficient','还差':'Remaining','图鉴阶位与“该阶梯前 X% 门槛”只描述本地目录中的门槛位置，不是全球用户稀有度。':'Catalog tiers and “top X% of thresholds” describe positions within the local catalog only, not global user rarity.','总 Token':'Total Tokens','形态':'Form','按':'Press','复制项目 Token 精确值':'Copy exact project Token value','次':'calls','种':'models','轮':'turns','· 全景':'· Overview','幻影对比':'Prior-period comparison','· 关闭':'· Off','数据时刻已并入趋势注释轨道；悬停、聚焦或固定一个信号，可查看跨模块上下文。':'Data moments now appear on the trend annotation rail. Hover, focus, or pin a signal to inspect cross-module context.','悬停 Peek · 点击 Pin 信号':'Hover to Peek · Click to Pin','① 悬停或聚焦 Peek　② 点击 Pin 到 Signal Dock　③ 在信号坞中选择深入动作':'① Hover or focus to Peek　② Click to Pin in Signal Dock　③ Choose a deeper action in the dock','单日峰值':'Daily peak','连续天数':'Consecutive days','累计活跃天':'Total active days','活跃小时数':'Active hours','模型种类':'Model count','项目足迹':'Project footprint','会话数量':'Session count','缓存命中':'Cache share','缓存读取量':'Cache read volume','单会话轮数':'Turns per session','日均 token':'Daily average tokens','累计输入':'Total input','累计输出':'Total output','缓存写入':'Cache writes','每次调用密度':'Tokens per call','每日调用密度':'Calls per day','平均会话体量':'Average session size','会话中位数':'Median session size','最大会话':'Largest session','每日会话密度':'Sessions per day','平均项目体量':'Average project size','最大项目':'Largest project','夜猫指数':'Night-owl index','晨光指数':'Morning index','工时集中度':'Work-hour concentration','黄昏指数':'Evening index','波动指数':'Volatility index','增长连击':'Growth streak','回落连击':'Decline streak','近期加速度':'Recent acceleration','七日均值':'Seven-day average','三十日均值':'Thirty-day average','活跃小时跨度':'Active-hour span','活跃小时均值':'Average active hour','主力模型占比':'Primary-model share','模型专注指数':'Model focus index','星期时空坐标':'Weekday coordinates','月份四时':'Seasonal months','模型时段羁绊':'Model-time affinity','复合炼金术':'Composite alchemy','时刻战士':'Time-of-day warrior','星期人格':'Weekday persona','月份里程碑':'Monthly milestones','模型图鉴':'Model catalog','奇思妙想 · 隐藏':'Curiosities · Hidden','枚':'items','时间胶囊已建立基线':'Time capsule baseline established','这是本设备在当前作用域第一次观察这份年鉴。等下一份不同快照到来后，它才会展开真实的前后变化。':'This is the first Almanac observation for the current scope on this device. It will show real changes after a different snapshot arrives.','没有伪造过去':'No fabricated history','本页装载了':'This page holds','Token 的痕迹。':'traces of Tokens.','本地数据宇宙居民':'Resident of the local data universe','及格':'On Track','晨光启动型':'Morning Starter','范围末端仍活跃':'Active through the end of the range','起点为报告边界':'Starts at the report boundary','终点为报告边界':'Ends at the report boundary','工作模式图鉴':'Work Mode Atlas','累计 Token':'Cumulative Tokens','按每日聚合特征描述使用形态；不评价生产力、代码质量或工作表现。':'Describes usage patterns from daily aggregates; it does not evaluate productivity, code quality, or work performance.','每日工作模式，使用方向键浏览':'Daily work modes; use arrow keys to browse','当前模型筛选 · 全部日期':'Current model filters · All dates','当前时光探针':'Current time probe','缓存园丁':'Cache Gardener','上下文复用在当天占据明显份额。':'Context reuse represents a notable share of the day.','探索巡游':'Exploration Roam','多个模型或项目共同参与了当天活动。':'Multiple models or projects contributed to the day.','集中深潜':'Focused Dive','大部分 Token 集中在少数连续小时。':'Most Tokens are concentrated in a few consecutive hours.','高能冲刺':'High-energy Sprint','当天总量明显高于当前范围的典型活跃日。':'The day is notably above a typical active day in the current scope.','稳定巡航':'Steady Cruise','活动达到可分析规模，但没有单一特征占据主导。':'Activity is large enough to analyze, without one feature dominating.','当天 Token 未达到模式分类的最低样本量。':'The day did not reach the minimum Token sample for classification.','达到样本量，且缓存、探索、集中度与冲刺规则均未优先命中。':'The sample is large enough, and no cache, exploration, concentration, or sprint rule took priority.','当前日期均未达到 ':'No dates reached ',' 的分类样本量。':' required for classification.','规则顺序：Cache Read ≥35% → ≥3 模型或 ≥4 项目 → ≤6 活跃小时且最集中 4 小时 ≥72% → ≥活跃日中位数 1.8× → 稳定巡航。最低样本量 1,000 Token；只描述使用形态。':'Rule order: Cache Read ≥35% → ≥3 models or ≥4 projects → ≤6 active hours with ≥72% in the busiest 4 hours → ≥1.8× the active-day median → Steady Cruise. Minimum sample: 1,000 Tokens; patterns only.','回看这一天':'Inspect this day','只描述使用形态。':'Describes usage patterns only.'
});

const I18N_REPLACEMENTS = Object.freeze([
['当前来源：','Current sources: '],['起始','Start'],['至今','Present'],['最后数据日与生成日一致','Last data day matches generation day'],['最后数据距生成日 ','Last data is '],['分母仅包含读取器已经接受并标准化的记录','The denominator includes only records accepted and normalized by readers'],['被解析器拒绝的原始事件不在其中','Raw events rejected by parsers are excluded'],['本结论不代表原始日志绝对完整、准确，也不是隐私或安全保证','This does not guarantee absolute completeness or accuracy of raw logs, privacy, or security'],['已解析记录','parsed records'],['算力主要沿着白昼平稳展开','Token activity is spread steadily through daylight hours'],['点击查看数据可信度','Click to view data provenance'],['至少需要两期数据才能计算状态','At least two periods are required to calculate status'],['新观察项目 ','Newly observed project '],['需要已解析记录包含 cwd 项目路径','Requires parsed records with cwd project paths'],['需要已解析记录可归属到 session，且逐轮值实际保留在回放序列中','Requires parsed records attributable to sessions with per-turn values retained in replay'],['需要已解析记录含可解析时间戳','Requires parsed records with parseable timestamps'],['需要标准化 input/output/cache read/cache write 组成字段可用','Requires normalized input/output/cache read/cache write composition fields'],['需要已解析记录包含项目或会话 identity','Requires parsed records with project or session identity'],[' · 自包含 HTML，离线可用 · 亮/暗随系统 · 按 ',' · Self-contained HTML · Works offline · Light/dark follows system · Press '],[' 唤起命令面板',' to open the command palette'],['随时打开 · 所有操作都在本地完成','to open anytime · Everything stays local'],['期 · 拖动或用方向键预览 · Enter / Space / 点击提交',' periods · Drag or use arrow keys to preview · Enter / Space / click to commit'],[' · Enter / Space / 点击提交',' · Enter / Space / click to commit'],['预览 ','Preview '],['。提交后进入时光探针。','. Commit to enter the time probe.'],['正在预览 ','Previewing '],[' tk · 松开仍为预览，点击或按 Enter 提交',' tk · Release to keep previewing; click or press Enter to commit'],[' · 尚未提交',' · Not committed'],[' · 主力 ',' · Primary '],['% 较上期同期','% vs same point in prior period'],['% 环比','% vs prior'],['预计月末 ','Projected month-end '],['%进度','% elapsed'],['上一期 ','Prior period '],['，峰值',', peak'],['，当前时光探针',', current time probe'],['，按 Enter 回看',', press Enter to inspect'],['▲峰值 ','▲ Peak '],['点击提交回看 ','Click to inspect '],['数据时刻，','Data moment, '],['，按 Enter 回看 ',']; press Enter to inspect '],[' 个模型',' models'],['已选 <b>','Selected <b>'],['</b> 个模型','</b> models'],['覆盖 <b>','Coverage <b>'],['点击切换模型筛选','Click to toggle model filter'],['已选择全部模型','All models selected'],['已清空模型筛选','Model filters cleared'],['已撤销上一次模型筛选','Previous model filter restored'],['主力 ','Primary '],[' · 当前模型筛选构成',' · Current model-filter composition'],['当前回看期 · ','Current probe period · '],['按当前模型筛选重新计算 Top · 悬停 Peek，点击 Pin 后从 Signal Dock 深入','Top lists recomputed for current model filters · Hover to Peek; Pin to explore from Signal Dock'],['最猛烈的一天是 ','Your highest-token day was '],['，单日燃烧 ', ', with '],['相当于日均值的 ','That is '],[' 倍','× the daily average'],['就贡献了全部 Token 的 ',' contributed '],['你的算力生物最喜欢在 ','Your activity peaks around '],['这个小时累计 ','This hour accumulated '],['夜色承载了你 ','Nighttime accounts for '],['% 的 Token','% of Tokens'],[' 是你的主力引擎，独自承载 ',' is your primary engine, handling '],['你使用过 ','You used '],[' 种模型',' models'],['累计 ','Cumulative '],['缓存占比 ','Cache share '],['最近七天的日均 Token 比此前七天 ','The recent seven-day Token average is '],[' 个会话',' sessions'],['纯本地生成 · 没有任何数据离开这台电脑。','Generated locally · No data left this computer.'],[' 枚成就',' achievements'],['生成于 ','Generated at '],[' · 脱敏导出（标识已替换）',' · Pseudonymized export (identifiers replaced)'],['项目路径、会话标识与自然语言标题已替换；精确日期、Token、模型与逐轮序列仍保留。','Project paths, session identifiers, and natural-language titles are replaced; exact dates, Tokens, models, and per-turn series remain.'],['主题：','Theme: '],['（点击切换）','(click to switch)'],['本地生成于 ','Generated locally at '],['，未上传任何数据。', '; no data was uploaded.'],['数据还在沉睡，等第一批 Token 落下后，故事会从这里开始。','No Token data yet. The story starts here after the first records arrive.'],['调整日期范围或来源后重新生成报告。','Regenerate the report after adjusting the date range or sources.'],['恢复模型后可重新计算当前视图。','Restore models to recalculate the current view.'],['退出回看后查看完整范围。','Exit the time probe to view the full scope.'],['尝试调整日期范围、来源或模型筛选。','Try adjusting the date range, sources, or model filters.'],['达到 ','Reached '],['当前范围与时光探针下的完整模型聚合；Pin 不会修改模型筛选。','Complete model aggregate under the current scope and time probe. Pinning does not change model filters.'],[' 条调用记录',' calls'],['分子 ','Numerator '],[' / 分母 ',' / denominator '],[' 个模型分量',' model components'],[' 轮已保留',' retained turns'],['保留边界：最近 200 轮','Retention boundary: most recent 200 turns'],['已 Pin ','Pinned '],['模型线索已选择：','Model clue selected: '],['已展开','Opened '],['证据。',' evidence.'],['统计粒度已切换为 ','Granularity changed to '],['当前占比','Current share'],['活跃期','Active periods'],['峰值期','Peak period'],['范围内首次观察','First observed in scope'],[' 个项目',' projects'],[' 个会话',' sessions'],[' 条真实流向',' actual flows'],[' Token，占比 ',' Tokens, share '],['当前筛选总量 ','current filtered total '],['截至 ','Through '],['，第 ', ', period '],[' 期',''],['最后一期 ','Latest period '],[' Token；此前均值 ',' Tokens; prior average '],['；', '; '],[' · 点击查看趋势',' · Click to view trend'],[' 个活跃日',' active days'],[' 个自然日',' calendar days'],['峰值 ','Peak '],[' · 最近一天无记录',' · No records on the most recent day'],['主力占比 ','Primary share '],['最长连续 ','Longest streak '],[' 天',' days'],['本报告范围内记录于 ','Recorded within this report on '],[' · 比此前高 ',' · Above prior by '],[' 个章节',' chapters'],[' 份紧凑快照',' compact snapshots'],['不保存 cwd、session、标题或逐轮 Token。','No cwd, session identifiers, titles, or per-turn Tokens are stored.'],['当前 <b>','Current <b>'],['</b> / 目标 <b>','</b> / target <b>'],[' · 还差 <b>',' · remaining <b>'],[' 枚已解锁成就',' unlocked achievements'],[' token · 横轴为轮次，不代表真实耗时',' tokens · Horizontal axis is turn number, not elapsed time'],['第 ','Turn '],[' 轮，', ', '],[' Token，累计 ',' Tokens, cumulative '],[' tk</span><span>累计 ',' tk</span><span>Cumulative ']
]);
const I18N_PATTERNS = Object.freeze([
  [/^(日期|周\(始\)|月份) · (\d+) 行 · ([\d,.]+) Token$/,(_,gran,rows,tokens)=>`${{'日期':'Date','周(始)':'Week','月份':'Month'}[gran]||gran} · ${rows} rows · ${tokens} Token`],
  [/^([\d,.]+(?:[KMBT])?) (天|小时|模型|项目|会话|次|轮)$/,(_,value,unit)=>`${value} ${{'天':value==='1'?'day':'days','小时':value==='1'?'hour':'hours','模型':value==='1'?'model':'models','项目':value==='1'?'project':'projects','会话':value==='1'?'session':'sessions','次':value==='1'?'call':'calls','轮':value==='1'?'turn':'turns'}[unit]}`],
  [/^(环比|较上期同期) · 当前 ([\d,.]+) vs 上期 ([\d,.]+)$/,(_,label,current,previous)=>`${I18N_EXACT[label]||label} · current ${current} vs previous ${previous}`],
  [/^(.+) 是最大变化来源，(增加|减少) ([\d,.]+) Token；全部模型合计(增加|减少) ([\d,.]+)。$/,(_,model,direction,amount,netDirection,net)=>`${model} drove the largest change, ${{'增加':'up','减少':'down'}[direction]} ${amount} Tokens; all models combined are ${{'增加':'up','减少':'down'}[netDirection]} ${net}.`],
  [/^其余 (\d+) 个模型$/,(_,count)=>`Other ${count} models`],
  [/^已按 (.+) (降序|升序)$/,(_,name,direction)=>`Sorted by ${name} ${{'降序':'descending','升序':'ascending'}[direction]}`],
  [/^让 ([\d,.]+(?:[KMBT])?|这枚独特印记) Token 沉积成一层清晰可见的数字地层。$/,(_,target)=>`Let ${target} Tokens settle into a clearly visible digital stratum.`],
  [/^在一个太阳升落之间，点燃 ([\d,.]+(?:[KMBT])?|这枚独特印记) Token 的高能核心。$/,(_,target)=>`Ignite a ${target}-Token core between one sunrise and sunset.`],
  [/^让创造不中断，连续 ([\d,.]+(?:[KMBT])?|这枚独特印记) (?:天|days)把火种交给明天。$/,(_,target)=>`Keep creation unbroken and pass the flame forward for ${target} consecutive days.`],
  [/^日历留下 ([\d,.]+(?:[KMBT])?|这枚独特印记) 个发光坐标，每一个都证明你来过。$/,(_,target)=>`Leave ${target} glowing coordinates on the calendar, each proving you were here.`],
  [/^把灵感铺进 ([\d,.]+(?:[KMBT])?|这枚独特印记) 个小时格，让时间拥有自己的纹理。$/,(_,target)=>`Spread inspiration across ${target} hours and give time its own texture.`],
  [/^集齐 ([\d,.]+(?:[KMBT])?|这枚独特印记) 种模型声线，组成一支会思考的合奏。$/,(_,target)=>`Gather ${target} model voices into an ensemble that thinks.`],
  [/^让代码足迹跨过 ([\d,.]+(?:[KMBT])?|这枚独特印记) 个项目，每座仓库都留下一枚坐标。$/,(_,target)=>`Carry your code trail across ${target} projects, leaving a coordinate in every repository.`],
  [/^开启 ([\d,.]+(?:[KMBT])?|这枚独特印记) 段对话，把零散问题连成探索航线。$/,(_,target)=>`Open ${target} conversations and connect scattered questions into an exploration route.`],
  [/^完成 ([\d,.]+(?:[KMBT])?|这枚独特印记) 次调用，让每次往返都成为系统脉搏。$/,(_,target)=>`Complete ${target} calls until every round trip becomes a system pulse.`],
  [/^从缓存取回 ([\d,.]+(?:[KMBT])?|这枚独特印记) Token，让旧火花再次照亮新答案。$/,(_,target)=>`Recover ${target} Tokens from cache and let old sparks illuminate new answers.`],
  [/^写下 ([\d,.]+(?:[KMBT])?|这枚独特印记) Token 的捷径，为未来的自己提前铺路。$/,(_,target)=>`Write a ${target}-Token shortcut and pave the road for your future self.`],
  [/^送入 ([\d,.]+(?:[KMBT])?|这枚独特印记) Token 的问题、上下文与世界碎片。$/,(_,target)=>`Send in ${target} Tokens of questions, context, and fragments of the world.`],
  [/^让模型吐露 ([\d,.]+(?:[KMBT])?|这枚独特印记) Token，把想法锻造成可见成果。$/,(_,target)=>`Draw out ${target} Tokens and forge ideas into visible results.`],
  [/^在同一场对话里走过 ([\d,.]+(?:[KMBT])?|这枚独特印记) 轮，把问题一路追到深水区。$/,(_,target)=>`Travel ${target} turns in one conversation and follow the question into deep water.`],
  [/^让 ([\d,.]+(?:[KMBT])?|这枚独特印记) Token 从 (.+) 汇入这张本地星图。$/,(_,target,source)=>`Let ${target} Tokens from ${source} flow into this local star map.`],
  [/^(.+) · 悬停 Peek · 点击 Pin 信号$/,(_,label)=>`${label} · Hover to Peek · Click to Pin`],
  [/^(\d{1,2})月(\d{1,2})日星期([一二三四五六日])$/,(_,month,day,weekday)=>`${['Monday','Tuesday','Wednesday','Thursday','Friday','Saturday','Sunday']['一二三四五六日'.indexOf(weekday)]}, ${month}/${day}`],
  [/^(\d{4}-\d{2}-\d{2}) · ([\d,.]+) tk（([\d,.]+) 次）$/,(_,date,tokens,calls)=>`${date} · ${tokens} tk (${calls} calls)`],
  [/^模型 (.+)，([\d,.]+) Token，点击或按 Enter Pin 到 Signal Dock$/,(_,name,tokens)=>`Model ${name}, ${tokens} Tokens; click or press Enter to Pin in Signal Dock`],
  [/^项目 (.+)，([\d,.]+) Token，点击或按 Enter Pin 到 Signal Dock$/,(_,name,tokens)=>`Project ${name}, ${tokens} Tokens; click or press Enter to Pin in Signal Dock`],
  [/^会话 (.+)，([\d,.]+) Token，点击或按 Enter Pin 到 Signal Dock$/,(_,name,tokens)=>`Session ${name}, ${tokens} Tokens; click or press Enter to Pin in Signal Dock`],
  [/^你最猛烈的一天是 (.+)，单日燃烧 ([\d,.]+) Token。$/,(_,day,tokens)=>`Your highest-token day was ${day}, with ${tokens} Tokens.`],
  [/^最后数据距生成日 (\d+) 天$/,(_,days)=>`Last data is ${days} days before generation`],
  [/^来源 (.+)$/,(_,sources)=>`Sources: ${sources}`],
  [/^项目 ([\d.]+)%$/,(_,value)=>`Projects ${value}%`],
  [/^会话 ([\d.]+)%$/,(_,value)=>`Sessions ${value}%`],
  [/^([●◐○]) 项目透镜 · (.+)%$/,(_,icon,value)=>`${icon} Project Lens · ${value}%`],
  [/^([●◐○]) 会话回放 · (.+)%$/,(_,icon,value)=>`${icon} Session Replay · ${value}%`],
  [/^([●◐○]) 作息分析 · (.+)%$/,(_,icon,value)=>`${icon} Activity Analysis · ${value}%`],
  [/^([●◐○]) 复用之河 · (.+)%$/,(_,icon,value)=>`${icon} Reuse River · ${value}%`],
  [/^([●◐○]) 去向关系 · (.+)%$/,(_,icon,value)=>`${icon} Destination Relationships · ${value}%`],
  [/^主题：(自动|亮色|暗色)（点击切换）$/,(_,theme)=>`Theme: ${{'自动':'Auto','亮色':'Light','暗色':'Dark'}[theme]} (click to switch)`],
  [/^需要已解析记录包含 cwd 项目路径；当前来源：(.+)。$/,(_,sources)=>`Requires parsed records with cwd project paths; current sources: ${sources}.`],
  [/^需要已解析记录可归属到 session，且逐轮值实际保留在回放序列中；当前来源：(.+)。$/,(_,sources)=>`Requires parsed records attributable to sessions with per-turn values retained in replay; current sources: ${sources}.`],
  [/^需要已解析记录含可解析时间戳；当前来源：(.+)。$/,(_,sources)=>`Requires parsed records with parseable timestamps; current sources: ${sources}.`],
  [/^需要标准化 input\/output\/cache read\/cache write 组成字段可用；当前来源：(.+)。$/,(_,sources)=>`Requires normalized input/output/cache read/cache write composition fields; current sources: ${sources}.`],
  [/^需要已解析记录包含项目或会话 identity；当前来源：(.+)。$/,(_,sources)=>`Requires parsed records with project or session identity; current sources: ${sources}.`],
  [/^(\d+) 个活跃日 · 跨 (\d+) 个自然日(?: · (起点为报告边界))?(?: · (终点为报告边界))?$/,(_,active,span,start,end)=>`${active} active days · spans ${span} calendar days${start?' · Starts at the report boundary':''}${end?' · Ends at the report boundary':''}`],
  [/^(\d+) 个可回看时刻$/,(_,count)=>`${count} replayable moments`],
  [/^(\d+)\/(\d+) 模型$/,(_,selected,total)=>`${selected}/${total} models`],
  [/^末端静默 (\d+) (?:天|days)$/,(_,days)=>`${days} quiet days at range end`],
  [/^(\d+) 个章节 · 月界或 ≥7 日静默切季$/,(_,count)=>`${count} chapters · A month boundary or ≥7 silent days starts a new season`],
  [/^(\d+) 日 · (.+)$/,(_,days,total)=>`${days} days · ${total}`],
  [/^(.+) SEASON$/,(_,label)=>`${I18N_LABS_EXACT[label]||label} SEASON`],
  [/^报告固定到 (\d{4}-\d{2}-\d{2})。分母仅包含读取器已经接受并标准化的记录；被解析器拒绝的原始事件不在其中。本结论不代表原始日志绝对完整、准确，也不是隐私或安全保证。$/,(_,date)=>`Report fixed through ${date}. The denominator includes only records accepted and normalized by readers; raw events rejected by parsers are excluded. This does not guarantee absolute completeness or accuracy of raw logs, privacy, or security.`],
  [/^报告固定到 (\d{4}-\d{2}-\d{2})。?$/,(_,date)=>`Report fixed through ${date}.`],
  [/^(\d{4}-\d{2}-\d{2}) 在本报告范围、当前模型筛选中首次观察到项目 (.+?)。；(\d{4}-\d{2}-\d{2}) 与前一自然日连续，且每日唯一主力模型由 (.+) 变为 (.+)。$/,(_,projectDate,project,relayDate,from,to)=>`${projectDate}: Project ${project} was first observed within this report and current model filters; ${relayDate} is consecutive with the prior calendar day, and the sole daily primary model changed from ${from} to ${to}.`],
  [/^(\d{4}-\d{2}-\d{2}) 在本报告范围、当前模型筛选中首次观察到项目 (.+)。$/,(_,date,project)=>`${date}: Project ${project} was first observed within this report and current model filters.`],
  [/^(\d{4}-\d{2}-\d{2}) 与前一自然日连续，且每日唯一主力模型由 (.+) 变为 (.+)。$/,(_,date,from,to)=>`${date} is consecutive with the prior calendar day, and the sole daily primary model changed from ${from} to ${to}.`],
  [/^(.+) · (\d+) days$/,(_,label,days)=>`${I18N_LABS_EXACT[label]||label} · ${days} days`],
  [/^已解锁 (\d+) \/ (\d+) · 图鉴阶位并非全球稀有度$/,(_,unlocked,total)=>`${unlocked} unlocked / ${total} · Catalog tiers do not represent global rarity`],
  [/^\/ (\d+) · 图鉴阶位并非全球稀有度$/,(_,total)=>`/ ${total} · Catalog tiers do not represent global rarity`],
  [/^本地数据宇宙居民 · (.+)$/,(_,dom)=>`Resident of the local data universe · ${dom}`],
  [/^报告范围开始时已在保持 · 截至 (.+)$/,(_,date)=>`Already held at report start · Through ${date}`],
  [/^报告范围开始时已在保持 · Through (.+)$/,(_,date)=>`Already held at report start · Through ${date}`],
  [/^本地年鉴保存最多 (\d+) 份紧凑快照 \/ 作用域；不保存 cwd、session、标题或逐轮 Token。raw 与脱敏报告、固定日期范围和时区不会互相合并。$/,(_,limit)=>`The local Almanac stores at most ${limit} compact snapshots per scope. No cwd, session identifiers, titles, or per-turn Tokens are stored. Raw and pseudonymized reports, fixed date ranges, and timezones are kept separate.`],
  [/^本地年鉴保存最多 (\d+) compact snapshots \/ 作用域; No cwd, session identifiers, titles, or per-turn Tokens are stored\.raw 与脱敏报告、固定日期范围和时区不会互相合并。$/,(_,limit)=>`The local Almanac stores at most ${limit} compact snapshots per scope. No cwd, session identifiers, titles, or per-turn Tokens are stored. Raw and pseudonymized reports, fixed date ranges, and timezones are kept separate.`],
  [/^枚 · 本地快照收藏$/,()=>`items · Local snapshot collection`],
  [/^(.+) · 该阶梯前 (\d+)% 门槛$/,(_,label,rank)=>`${I18N_LABS_EXACT[label]||label} · Top ${rank}% threshold in this track`],
  [/^本报告范围内首次达到 (\d{4}-\d{2}-\d{2})$/,(_,date)=>`First reached within this report on ${date}`],
  [/^本报告范围内首次Reached (\d{4}-\d{2}-\d{2})$/,(_,date)=>`First reached within this report on ${date}`],
  [/^范围 (.+) → (.+)$/,(_,start,end)=>`Range ${start} → ${end}`],
  [/^(坚持|起步|及格|摸鱼|顺手) · (\d+)$/,(_,label,level)=>`${I18N_LABS_EXACT[label]||label} · ${level}`],
  [/^(⚡|🗓️?|🕐️?)\s*(坚持|起步|及格|摸鱼|顺手|小成|连胜|上手|熟练) · (\d+)$/,(_,icon,label,level)=>`${icon} ${I18N_LABS_EXACT[label]||label} · ${level}`],
  [/^([⚡🗓🕐](?:️)?\s*)(.+) · (\d+)$/,(_,icon,label,level)=>`${icon}${I18N_LABS_EXACT[label]||label} · ${level}`],
  [/^还差 (.+)$/,(_,value)=>`${value} remaining`],
  [/^缓存复用 (.+)$/,(_,value)=>`Cache reuse ${value}`],
  [/^形态 (\d+)\/(\d+)$/,(_,current,total)=>`Form ${current}/${total}`],
  [/^(.+)，(.+) (天|轮|次|种)，首次观察$/,(_,label,value,unit)=>`${I18N_LABS_EXACT[label]||label}, ${value} ${{'天':'days','轮':'turns','次':'calls','种':'models'}[unit]}, first observed`],
  [/^报告固定到 (\d{4}-\d{2}-\d{2}) · 点击查看数据可信度$/,(_,date)=>`Report fixed through ${date} · Click to view data provenance`],
  [/^项目 (.+)，([\d,.]+) Token，占比 (.+)$/,(_,name,tokens,share)=>`Project ${name}, ${tokens} Tokens, ${share} share`],
  [/^会话 (.+)，([\d,.]+) Token，占比 (.+)$/,(_,name,tokens,share)=>`Session ${name}, ${tokens} Tokens, ${share} share`],
  [/^模型 (.+)，([\d,.]+) Token，占比 (.+)$/,(_,name,tokens,share)=>`Model ${name}, ${tokens} Tokens, ${share} share`],
  [/^(\d{4}-\d{2}) Token 构成$/,(_,period)=>`${period} Token composition`],
  [/^Projects (.+)，([\d,.]+) Token，占比 (.+)$/,(_,name,tokens,share)=>`Project ${name}, ${tokens} Tokens, ${share} share`],
  [/^模型 (.+)，([\d,.]+) Tokens, share (.+)$/,(_,name,tokens,share)=>`Model ${name}, ${tokens} Tokens, ${share} share`],
  [/^Sessions (.+)，([\d,.]+) Token，占比 (.+)$/,(_,name,tokens,share)=>`Session ${name}, ${tokens} Tokens, ${share} share`],
  [/^(.+) · (\d+) 天$/,(_,label,days)=>`${I18N_LABS_EXACT[label]||label} · ${days} days`],
  [/^(.+)，(.+)，首次观察$/,(_,label,value)=>`${I18N_LABS_EXACT[label]||label}, ${value}, first observed`],
  [/^(.+) · (\d+) 进度 (\d+)%$/,(_,label,level,progress)=>`${I18N_LABS_EXACT[label]||label} · ${level}, ${progress}% progress`],
  [/^(\d+) (轮|次|种)$/,(_,value,unit)=>`${value} ${{'轮':'turns','次':'calls','种':'models'}[unit]}`],
  [/^(\d+) 条$/,(_,value)=>`${value} tendrils`],
  [/^(\d+) 枚$/,(_,value)=>`${value} marks`],
  [/^([\d.]+)(万|亿)$/,(_,amount,unit)=>{const value=Number(amount)*(unit==='亿'?1e8:1e4),label=value>=1e9?(value/1e9).toFixed(2)+'B':value>=1e6?(value/1e6).toFixed(2)+'M':value>=1e3?(value/1e3).toFixed(1)+'K':String(Math.round(value));return label;}],
  [/^([\d.]+)(万|亿)? 累计 Token$/,(_,amount,unit)=>{const value=Number(amount)*(unit==='亿'?1e8:unit==='万'?1e4:1),label=value>=1e9?(value/1e9).toFixed(2)+'B':value>=1e6?(value/1e6).toFixed(2)+'M':value>=1e3?(value/1e3).toFixed(1)+'K':String(Math.round(value));return `${label} cumulative Tokens`;}],
  [/^达成于 (\d{4}-\d{2}-\d{2})$/,(_,d)=>'Unlocked on '+d],
  [/^(\d{1,3})% · 还差 (.+)$/,(_,p,v)=>p+'% · '+v+' to go'],
  [/^(\d+) 天 · ([\d.]+)%$/,(_,days,share)=>`${days} days · ${share}%`],
  [/^当前日期均未达到 ([\d,.]+) Token 的分类样本量。$/,(_,minimum)=>`No dates reached the ${minimum}-Token classification sample.`],
  [/^需要至少 ([\d,.]+) Token；当天为 ([\d,.]+)。$/,(_,minimum,total)=>`Requires at least ${minimum} Tokens; this day has ${total}.`],
  [/^Cache Read 占 ([\d.]+)%，达到 (\d+)% 规则。$/,(_,share,threshold)=>`Cache Read is ${share}%, meeting the ${threshold}% rule.`],
  [/^(\d+) 个模型 · (\d+) 个项目达到探索规则。$/,(_,models,projects)=>`${models} models · ${projects} projects meet the exploration rule.`],
  [/^活跃 (\d+) 小时，最集中 4 小时占 ([\d.]+)%。$/,(_,hours,share)=>`${hours} active hours; the busiest 4 hours hold ${share}%.`],
  [/^([\d,.]+) Token，是活跃日中位数的 ([\d.]+)×。$/,(_,tokens,multiple)=>`${tokens} Tokens, ${multiple}× the active-day median.`],
  [/^(\d+) 个模型 · (\d+) 个项目$/,(_,models,projects)=>`${models} models · ${projects} projects`],
  [/^Cache ([\d.]+)% · (\d+) 活跃小时$/,(_,share,hours)=>`Cache ${share}% · ${hours} active hours`],
  [/^(\d{4}-\d{2}-\d{2})，([^，]+)，(.+)$/,(_,day,label,evidence)=>`${day}, ${I18N_LABS_EXACT[label]||label}, ${englishText(evidence)}`],
  [/^(\d{4}-\d{2}-\d{2}) 在本报告范围、当前模型筛选的累计中首次达到 ([\d,.]+(?:[KMBT万亿])?) Token。$/,(_,day,value)=>`${day}: First reached ${value} cumulative Tokens in this report range under current model filters.`],
  [/^精确语义：时间戳 ([\d,]+) \/ ([\d,]+)；项目 ([\d,]+) \/ ([\d,]+)；会话 ([\d,]+) \/ ([\d,]+)；标准化组成 ([\d,]+) \/ ([\d,]+)；回放保留 ([\d,]+) \/ 可归属 ([\d,]+)。$/,(_,ts,n1,cwd,n2,sess,n3,comp,n4,ret,elig)=>`Exact details: timestamps ${ts} / ${n1}; projects ${cwd} / ${n2}; sessions ${sess} / ${n3}; normalized composition ${comp} / ${n4}; replay retained ${ret} / attributable ${elig}.`],
  [/^全报告 · (\d+) 个章节 · 月界或 ≥7 日静默切季$/,(_,count)=>`Full report · ${count} chapters · A month boundary or ≥7 silent days starts a new season`],
  [/^最高 Token 日 · (.+) · (.+)$/,(_,day,value)=>`Highest-token day · ${day} · ${value}`],
  [/^最活跃时刻 · (.+) · (.+)$/,(_,hour,value)=>`Most active hour · ${hour} · ${value}`],
  [/^([\d,]+) 轮(（最近 200 轮）)? · 共 (.+) token · 横轴为轮次，不代表真实耗时$/,(_,turns,cap,total)=>`${turns} turns${cap?' (most recent 200 turns)':''} · ${total} total tokens · Horizontal axis is turn number, not elapsed time`],
  [/^当前轮 ([\d,]+) tk$/,(_,value)=>`Current turn ${value} tk`],
  [/^累计 ([\d,]+) tk$/,(_,value)=>`Cumulative ${value} tk`],
  [/^累计占比 ([\d.]+)%$/,(_,value)=>`Cumulative share ${value}%`],
  [/^正在比较 (.+) 与 (.+)。$/,(_,prev,curr)=>`Comparing ${prev} with ${curr}.`],
  [/^有 (\d+) 项个人纪录被改写$/,(_,count)=>`${count} personal records broken`],
  [/^过去的你目击了 (\d+) 项新纪录$/,(_,count)=>`Your past snapshot saw ${count} new records`],
  [/^(.+) → (.+) · (.+) · (\d+) 个活跃日。$/,(_,start,end,char,days)=>`${start} → ${end} · ${I18N_LABS_EXACT[char]||char} · ${days} active days.`],
  [/^已选择 (.+)$/,(_,model)=>`Selected ${model}`],
  [/^(\d+) (?:个项目|projects)，按 Token 排序$/,(_,n)=>`${n} projects, sorted by Tokens`],
  [/^(\d+) (?:个会话|sessions)，按 Token 排序$/,(_,n)=>`${n} sessions, sorted by Tokens`],
  [/^(.+) tk 标准化构成$/,(_,v)=>`${v} tk normalized composition`],
  [/^合计 ([\d,]+) Token$/,(_,v)=>`Total ${v} Tokens`],
  [/^([\d,]+) (?:条调用记录|calls) · (.+)$/,(_,n,d)=>`${n} calls · ${englishText(d)}`],
  [/^与上一可用期持平$/,()=>`Unchanged vs prior available period`],
  [/^较上一可用期 (增加|减少) (.+) tk$/,(_,dir,v)=>`${dir==='增加'?'Up':'Down'} ${v} tk vs prior available period`],
  [/^已展开(项目|会话|Context)证据。$/,(_,kind)=>`Opened ${{项目:'project',会话:'session',Context:'context'}[kind]||kind} evidence.`],
  [/^已返回(.+)。$/,(_,label)=>`Returned to ${englishText(label)}.`]
]);
const I18N_ATTRIBUTES = ['aria-label','title','placeholder'];
const I18N_KEYED_ZH = Object.freeze({
  'Snapshot details':'快照说明',
  'Usage overview':'用量总览',
  'Exact details':'精确明细',
  'Exact values behind the trend chart and export actions':'趋势图对应的精确数值与导出入口',
  'Request names routed to backends':'请求名 → 后端名对照',
  'Route map':'路由星图 · 请求 → 后端流向',
  'Model mix':'模型构成',
  'This module is temporarily unavailable':'此模块暂时无法显示',
  'Retry loading; other modules remain available.':'可重试加载；其他模块不会受影响。',
  'Retry':'重试',
  'Loads when scrolled into view':'进入视野后加载',
  'Caliber':'口径',
  'Six hourly buckets ending at generation time. Not an API billing window.':'近 6 个小时桶（按生成时刻往前），不是 API 计费窗口。',
  'Cache hit share = cache-read tokens over total. Not a currency-saving estimate.':'缓存命中为 cache_read 读取占当前 Token 总量的比例，不推断货币节省。',
  'Coverage denominator = all-model total at the current granularity; time-probe focus does not narrow it.':'覆盖百分比的分母是当前粒度下全模型 Token 总量；时光探针收窄不改变分母。',
  'Cache share':'缓存占比',
  'Output share':'输出占比',
  'Cache share (model-filtered, reuse rows)':'缓存占比（随模型筛选，复用行口径）',
  'Output token share (model-filtered, reuse rows)':'输出 token 占比（随模型筛选，复用行口径）',
  'DATE RANGE · Statistics':'DATE RANGE · 统计日期',
  'Specific day':'指定日',
  'Daily model usage':'每日模型用量',
  'Compare GLM':'GLM 对比',
  'Export model usage CSV':'导出模型用量 CSV',
  'Filtered by the current date range and models; tokens and recorded calls use day aggregates; costs sum trusted parts rows only.':'按当前日期范围与模型筛选；Token/已记录调用取 day 聚合，费用只汇总可信 parts 行',
  'Full report · not filtered by the date range':'全报告 · 不受日期范围筛选',
  'Fixed window':'固定窗口',
  'Each cell is an hour of compute texture':'每一个方格，都是一小时留下的算力纹理',
});
const I18N_FEATURE_EXACT = Object.freeze({
'去向':'Destinations','用量去向':'Token destinations','点击 Pin 到 Signal Dock':'Click to Pin in Signal Dock','本地上下文':'Local context','会话背景（报告范围）':'Session context (report range)','用量去向 · 项目 / 模型 / 会话':'Token destinations · Projects / Models / Sessions','项目与模型概览':'Projects & models','会话':'Sessions','卡片视图':'Cards','表格视图':'Table','视图切换':'View switch','回放':'Replay','寻迹':'Trail','上一页':'Previous','下一页':'Next','未命名会话':'Untitled session','跨多项目':'multi-project','项目背景':'Project','活动日期':'Active dates','用量':'Usage','全部模型参与聚合':'All models aggregated','当前筛选没有会话':'No sessions under the current filters','完整会话集合（当前范围与筛选，不分页）':'Full session set (current range and filters; not paginated)','（仅本模块会话）':' (this module only)','导出 SVG':'Export SVG','导出当前去向概览为 SVG':'Export current destinations overview as SVG','去向概览已导出为 SVG':'Destinations overview saved as SVG','当前筛选没有可导出的会话':'No exportable sessions under the current filters','跳转 · 用量去向':'Go to · Token destinations','模型图例，点击聚焦会话':'Model legend; click to focus sessions','左侧项目/模型为真实聚合；右侧会话来自真实模型→会话流向，不推导项目→会话配对。':'Projects and models on the left are real aggregates; sessions on the right come from real model-to-session flow. No project-to-session pairing is inferred.','悬停或聚焦项目/模型/会话查看证据；点击可锁定到 Signal Dock，或打开会话回放。':'Hover or focus a project, model, or session for evidence; click to pin it to the Signal Dock, or open the session replay.',
  '⇄ 比较两个时段':'⇄ Compare two windows','▲ 查看峰值剖面':'▲ View peak profile','峰值剖面':'Peak profile','返回峰值柱':'Return to peak bar',
  '清除选区':'Clear selection','两个时段，变化从哪里来':'What changed between two windows','等长时段':'Equal-length windows',
  '选择 A 起点：仅可选择完整周期':'Select A start: complete periods only','该周期尚未完整，不能参与等长比较':'This period is incomplete and cannot be compared',
  'A 终点须在起点之后，且周期连续':'A must end after its start, with consecutive periods','B 需要在 A 之后，有相同数量的连续完整周期':'B must follow A with the same number of consecutive complete periods',
  'B 无足够连续完整周期；重新选择 B 起点':'Not enough consecutive complete periods for B; choose another start','拖刷两端必须是连续完整周期':'Both ends of a drag selection must span consecutive complete periods',
  '仅比较同粒度、连续且完整的等长周期。':'Only equal-length windows of consecutive complete periods at the same granularity can be compared.',
  '模型构成':'Model mix','可用证据':'Recorded evidence','当前筛选无模型用量':'No model usage under current filters','暂无小时明细':'No hourly detail','暂无项目明细':'No project detail',
  '变化证据 · 已记录项目聚合':'Change evidence · recorded project aggregates','A 时段项目证据':'A window project evidence','B 时段项目证据':'B window project evidence',
  '你的缓存替你记住了':'Your cache remembered it for you',
  '查看已解锁成就与达成条件 →':'View unlocked achievements and conditions →','已解锁成就预览':'Unlocked achievement preview',
  '没有项目记录；无法按项目解释该模型变化。':'No project records; this model change cannot be broken down by project.',
  '该模型在此窗口没有已记录项目。':'No recorded projects for this model in this window.',
  '部分日期仅保留 Top 项目，项目合计可能低于模型总量。':'Some dates retain only top projects; project totals may be lower than model totals.',
  '部分日期缺少项目明细，项目合计可能低于模型总量。':'Some dates lack project details; project totals may be lower than model totals.',
  '项目是已记录的平行聚合，不能证明项目导致了模型变化。':'Projects are parallel recorded aggregates; they do not prove what caused the model change.',
  '项目透镜展示当前视图范围与全局已选模型，不自动复现 A/B 两窗或只看此模型。':'Project lens shows current view scope and globally selected models; it does not recreate both A/B windows or solo this model.',
  '无完整相邻前期可比':'No complete adjacent previous period','仅展示已记录的聚合，不代表异常或故障；项目列表可能只包含保留的部分项目。':'Recorded aggregates only, not an anomaly or fault diagnosis; the project list may contain only retained projects.',
  '报告范围最近记录后端：':'Latest recorded backend in report range: ','其他模型（归入 Other）':'Other model (folded into Other)',
  '区间透镜':'Interval lens','点柱、拖刷，或聚焦柱按 Enter / Space；触屏点柱依次选择 A 起/终、B 起。Esc 清除。无足够完整周期时无法比较。':'Click or drag bars, or focus a bar and press Enter / Space; on touch, tap A start/end then B start. Esc clears the selection. Incomplete periods cannot be compared.',
  'A 时段':'A window','B 时段':'B window',
  '模式':'Mode','日期':'Date','时区':'Time zone','缓存占比':'Cache share','输出占比':'Output share',
  '赛季与跨快照时间胶囊只由本地聚合数据生成；这是个人历史，不是全球排名。':'Seasons and cross-snapshot time capsules use local aggregates only; this is personal history, not a global leaderboard.',
  '使用官方参考价（USD）':'Use official reference prices (USD)',
  '官方参考为只读美元基准，不是渠道实际扣费。未改动的空输入使用参考；一旦手填，整条模型价格优先，清空并保存仍保留待定价覆盖。关闭参考可自行填写；CNY 不套 USD，不自动换算。开启参考并确认换币会移除旧手填条目和备注。':'Official references are read-only USD baselines, not actual channel charges. Untouched empty inputs use references; a custom entry takes priority as a whole, even when cleared and saved. Disable references for custom pricing; CNY never uses USD rates or auto conversion. Enabling references and confirming a currency change removes old custom entries and notes.',
  '费用':'Cost','费用账本':'Cost Ledger','费用账本 · Cost Ledger':'Cost Ledger','月度预算':'Monthly budget','设置预算':'Set budget','已存预算':'Saved budgets','清除本月预算':'Clear this month’s budget','设置额度':'Manage credits','额度到期追踪':'Credit expiry tracking','添加额度':'Add credit','编辑额度':'Edit credit','保存额度':'Save credit','订阅':'Subscriptions','订阅回本':'Subscription value','添加订阅':'Add subscription','管理订阅':'Manage subscriptions','编辑订阅':'Edit subscription','新建订阅':'New subscription','保存订阅':'Save subscription','未回本':'not paid back','按官方 API 参考价折算，只用来判断订阅值不值，不是实际扣费，也不代表订阅的用量上限。':'Estimated at official API reference rates to gauge whether a subscription pays off; not actual billing and does not represent subscription usage limits.','按官方参考或手填单价估算所选区间费用；非实际扣费，私人手填价不嵌入报告':'Estimated from official reference or custom unit prices for the selected range; not actual charges. Private custom prices are never embedded in reports.','设置单价':'Set unit prices','导出费用 CSV':'Export cost CSV','费用明细表':'Cost detail table','费用明细，可横向滚动':'Cost details; scrolls horizontally','设置单价 · 每百万 Token':'Set unit prices · per million tokens','币种':'Currency','CNY 人民币':'CNY (Chinese Yuan)','USD 美元':'USD (US Dollar)','单币种；切换会先清空当前表单价格（需确认，不自动换算），保存后生效':'Single currency; switching first clears the form prices (confirmation required, no auto conversion) and applies only after saving.','切换币种会清空当前已填价格，不会自动换算。确定？':'Switching currency clears the entered prices without auto conversion. Continue?','清空并切换':'Clear and switch','取消':'Cancel','保存并生效':'Save and apply','取消删除':'Cancel deletion','确认删除':'Confirm deletion','搜索模型或来源':'Search models or sources','清除搜索':'Clear search','暂无本地预算设置。':'No local budget settings.','source 是日志来源标签，不是计费渠道，可留短渠道备注；价格为用户确认的当前统一有效价，不自动识别多渠道或历史变化。Claude 缓存写为合并统计，只能配置统一有效单价（不区分 5m/1h 分档）；订阅 Token 额度不能折算为实际花费。留空＝待定价，显式 0＝免费；仅有实际用量的分量需要价格。':'source is a log-source label, not a billing channel; an optional short channel note is allowed. Prices are your confirmed current effective unit rates; multi-channel or historical changes are not auto-detected. Claude cache writes are merged stats, so only one uniform effective price can be configured (no 5m/1h tiers). Subscription token quotas cannot be converted into real spend. Empty means pending; explicit 0 means free. Only components with actual usage need a price.',
  '进入时光探针':'Enter time probe','报告范围':'Report scope','已返回当前粒度全景':'Returned to current granularity overview','⌁ 返回寻迹':'⌁ Return to Trail',
  '周期 Pin 继续使用 state.focusPeriod；上一期是同粒度中紧邻的上一条聚合记录。':'Period Pin continues to use state.focusPeriod; the prior period is the immediately preceding aggregate record at the same granularity.',
  '项目信号来自完整筛选项目聚合及真实项目→模型流向，不会推断项目与会话的配对关系。':'Project signals come from full filtered project aggregates and actual project → model flow; no project-to-session pairing is inferred.',
  '会话信号来自完整筛选会话聚合及真实模型→会话流向；它与项目证据保持平行，不构造配对关系。':'Session signals come from full filtered session aggregates and actual model → session flow; they stay parallel to project evidence without inferring a pairing.',
});
const I18N_FEATURE_PATTERNS = Object.freeze([
  [/^([\d,]+) Token · 点击 Pin 到 Signal Dock$/,(_,v)=>`${v} Tokens · Click to Pin in Signal Dock`],
  [/^(\d+) 个会话（范围内全部）$/,(_,n)=>`${n} sessions (all in range)`],
  [/^第 (\d+) \/ (\d+) 页 · 共 (\d+) 个会话$/,(_,a,b,c)=>`Page ${a} / ${b} · ${c} sessions`],
  [/^本页 (\d+) 个会话 · ([\d,]+) Token（精确，仅当前页）；其余 (\d+) 个会话 · ([\d,]+) Token（精确，页外）。$/,(_,a,b,c,d)=>`This page: ${a} sessions · ${b} Tokens (exact, this page); remaining: ${c} sessions · ${d} Tokens (exact, off-page).`],
  [/^变化证据 · 已记录项目聚合：(.+)$/,(_,model)=>`Change evidence · recorded project aggregates: ${model}`],
  [/^其余项目 (\d+) 个$/,(_,count)=>`${count} other projects`],
  [/^A 起点 (.+) · 选择 A 终点$/,(_,period)=>`A starts ${period} · Select A end`],
  [/^A 已选 (.+) → (.+) · 选择 B 起点（自动等长）$/,(_,start,end)=>`A selected ${start} → ${end} · Select B start (same length)`],
  [/^A (.+) → (.+) · B (.+) → (.+)$/,(_,a,b,c,d)=>`A ${a} → ${b} · B ${c} → ${d}`],
  [/^A (.+) → (.+) \((\d+) 期\) · B (.+) → (.+) \((\d+) 期\) · (.+) vs (.+)$/,(_,a,b,n,c,d,m,prev,curr)=>`A ${a} → ${b} (${n} periods) · B ${c} → ${d} (${m} periods) · ${prev} vs ${curr}`],
  [/^(\d+) 期 · 点柱选 A 起\/终、B 起 · 可横向拖刷 A · Esc 退出$/,(_,count)=>`${count} periods · Select A start/end, then B start · Drag to select A · Esc to exit`],
  [/^峰值剖面 · (.+)$/,(_,period)=>`Peak profile · ${period}`],
  [/^报告范围最近记录后端：(.+)$/,(_,backend)=>`Latest recorded backend in report range: ${backend}`],
  [/^日内最高小时 (\d\d:\d\d) · ([\d,.]+) Token（按日期聚合）$/,(_,hour,total)=>`Busiest recorded hour ${hour} · ${total} Tokens (aggregated by date)`],
  [/^(\d{2}-\d{2}|\d{4}-\d{2}-\d{2}) Token 构成$/,(_,period)=>`${period} Token composition`],
  [/^(模型|周期|项目|会话|信号) · (.+)$/,(_,type,rest)=>`${{'模型':'Model','周期':'Period','项目':'Project','会话':'Session','信号':'Signal'}[type]||type} · ${englishText(rest)}`],
  [/^([\d,]+) 个模型分量$/,(_,count)=>`${count} model components`],
  [/^分子 ([\d,]+) \/ 当前范围 ([\d,]+)$/,(_,num,den)=>`Numerator ${num} / current scope ${den}`],
  [/^周期 (.+)$/,(_,period)=>`Period ${period}`],
  [/^时光探针 (.+)$/,(_,period)=>`Time probe ${period}`],
  [/^正在回看 (.+)$/,(_,period)=>`Inspecting ${period}`],
  [/^日期范围已更新 · (.+)$/,(_,range)=>`Date range updated · ${range}`],
  [/^时光探针已锁定 (.+)$/,(_,period)=>`Time probe pinned to ${period}`],
  [/^只看 (.+)$/,(_,label)=>`Showing only ${label}`],
]);
const I18N_FEATURE_REPLACEMENTS = Object.freeze([
  ['已聚焦','Focused '],
  ['正在Preview ','Previewing '],
  [' · Enter / Space / 点击选择区间',' · Enter / Space / click to select window'],
  [' tk · 点柱或按 Enter 选择时段',' tk · click a bar or press Enter to select a window'],
  ['。按提示选择 A/B 周期。','. Follow the prompt to select A/B periods.'],
  ['，按 Enter 回看',', press Enter to inspect'],['，已选 A 时段',', selected A window'],['，已选 B 时段',', selected B window'],
  ['已选 A 时段','Selected A window'],['已选 B 时段','Selected B window'],
  ['前一期 ','Previous period '],[' · 前一期 ',' · Previous period '],[' · 无完整相邻前期可比',' · No complete adjacent previous period'],
  ['模型图例，点击筛选','Model legend, click to filter'],['，点击排序',', click to sort'],['，点击展开详情',', click to expand details'],
  ['状态 ','Status '],['升温','Rising'],['平稳','Steady'],['降温','Cooling'],['按日','Daily'],['按周','Weekly'],['按月','Monthly'],['；变化 ','; change '],['变化 ','Change '],[' · 全景',' · Overview'],[' · 全部模型',' · All models'],
  [' · 本页装载了',' · This page holds'],['· 本页装载了','· This page holds'],['时区 ','Time zone '],['报告范围最近记录后端：','Latest recorded backend in report range: '],
  ['你的缓存替你记住了','Your cache remembered it for you'],['按模型拆解的 Token 变化','Token change by model'],[' · 聚焦该期 →',' · Focus this period →'],[' · 查看项目证据',' · View project evidence'],[' Token 模型总量',' Tokens model total'],['打开项目透镜 →','Open project lens →'],['调用','Calls'],['总 token','Total tokens'],['缓存占比','Cache share'],['输出占比','Output share'],['未命名会话','Untitled session'],
  [' · Esc 返回全景',' · Esc to exit'],[' · 点击或按 Enter 提交',' · Click or press Enter to commit'],
]);
const I18N_LIVE_EXACT = Object.freeze({
  '静态快照':'Static snapshot',
  '静态离线快照':'Static offline snapshot',
  '本地实时':'Local live',
  '本地实时（后台按固定间隔扫描）':'Local live (background scan runs on a fixed interval)',
  '按需刷新':'On demand',
  '到达检查时间后，下次访问看板或读取接口时扫描。':'The next dashboard or API read after the interval starts a check.',
  '正在检查':'Checking',
  '正在检查后台快照':'Checking the background snapshot',
  '正在准备':'Preparing',
  '正在准备数据':'Preparing data',
  '后台扫描中':'Background scan in progress',
  '后台正在扫描，稍后自动更新':'Background scan in progress; updates automatically',
  '刷新已暂停':'Refresh paused',
  '刷新已暂停（后台仍按固定间隔扫描）':'Refresh paused (background scan still runs on a fixed interval)',
  '刚刚更新':'Just updated',
  '数据已更新':'Data updated',
  '同步错误':'Sync error',
  '暂时断开':'Temporarily disconnected',
  '暂时断开（连接超时）':'Temporarily disconnected (request timed out)',
  '尚未就绪':'Not ready yet',
  '数据尚未就绪，正在重试':'Data not ready yet, retrying',
  '连接超时，正在重试':'Connection timed out, retrying',
  '请求失败，保留上次数据':'Request failed; keeping the last data',
  '暂时断开（连接失败，保留上次数据）':'Temporarily disconnected (connection failed; keeping the last data)',
  '数据无法解析，保留上次数据':'Unreadable data; keeping the last data',
  '首次扫描正在后台进行，完成后自动显示图表。':'The first scan runs in the background; charts appear automatically when ready.',
  '实时刷新频率；后台按固定间隔扫描，暂停仅停止本页轮询':'Live refresh rate; the background scan runs on a fixed interval; pause only stops this page polling',
});
const i18nTextSource = new WeakMap();
const i18nAttributeSource = new WeakMap();
let dashboardLanguage = document.documentElement.lang.toLowerCase().startsWith('zh') ? 'zh' : 'en';
let i18nObserver = null;
let i18nRestoring = false;

function englishText(value){
  const match=String(value).match(/^(\s*)([\s\S]*?)(\s*)$/),body=match[2];
  if(!body)return value;
  let translated=I18N_FEATURE_EXACT[body]||I18N_EXACT[body]||I18N_CORE_EXACT[body]||I18N_LABS_EXACT[body]||I18N_LIVE_EXACT[body]||body;
  if(translated===body&&/[㐀-鿿]/.test(body)){
    for(const [pattern,replacement] of [...I18N_FEATURE_PATTERNS,...I18N_PATTERNS]){
      if(pattern.test(body)){translated=body.replace(pattern,replacement);break;}
    }
  }
  if(translated===body)I18N_REPLACEMENTS.forEach(([source,target])=>{translated=translated.split(source).join(target);});
  if(/[㐀-鿿]/.test(translated))I18N_FEATURE_REPLACEMENTS.forEach(([source,target])=>{translated=translated.split(source).join(target);});
  return match[1]+translated+match[3];
}
function localizeTextNode(node){
  if(!node||node.nodeType!==Node.TEXT_NODE||node.parentElement?.closest('script,style,[data-i18n-skip]'))return;
  if(dashboardLanguage==='zh'){
    if(i18nRestoring&&i18nTextSource.has(node))node.nodeValue=i18nTextSource.get(node);
    else i18nTextSource.set(node,node.nodeValue);
    return;
  }
  const source=node.nodeValue;
  if(!/[㐀-鿿]/.test(source)&&i18nTextSource.has(node))return;
  i18nTextSource.set(node,source);
  node.nodeValue=englishText(source);
}
function localizeAttributes(element){
  if(!(element instanceof Element)||element.closest('[data-i18n-skip]'))return;
  let sources=i18nAttributeSource.get(element);
  if(!sources){sources={};i18nAttributeSource.set(element,sources);}
  I18N_ATTRIBUTES.forEach(name=>{
    if(dashboardLanguage==='zh'){
      if(i18nRestoring&&Object.prototype.hasOwnProperty.call(sources,name))element.setAttribute(name,sources[name]);
      else if(element.hasAttribute(name))sources[name]=element.getAttribute(name);
      return;
    }
    if(!element.hasAttribute(name))return;
    const source=element.getAttribute(name);if(!/[㐀-鿿]/.test(source)&&Object.prototype.hasOwnProperty.call(sources,name))return;sources[name]=source;element.setAttribute(name,englishText(source));
  });
}
function localizeKeyedElements(root=document){
  if(!(root instanceof Document||root instanceof Element))return;
  const elements=[];
  if(root instanceof Element&&root.hasAttribute('data-i18n-key'))elements.push(root);
  elements.push(...root.querySelectorAll('[data-i18n-key]'));
  elements.forEach(element=>{const key=element.dataset.i18nKey;element.textContent=dashboardLanguage==='zh'?(I18N_KEYED_ZH[key]||key):key;});
}
function localizeTree(root=document.body){
  if(!root)return;
  if(root.nodeType===Node.TEXT_NODE){localizeTextNode(root);return;}
  localizeKeyedElements(root);
  if(root instanceof Element)localizeAttributes(root);
  const walker=document.createTreeWalker(root,NodeFilter.SHOW_ELEMENT|NodeFilter.SHOW_TEXT);
  while(walker.nextNode()){
    const node=walker.currentNode;
    if(node.nodeType===Node.TEXT_NODE)localizeTextNode(node);else localizeAttributes(node);
  }
}
function observeLanguageChanges(){
  if(!i18nObserver)i18nObserver=new MutationObserver(records=>{
    i18nObserver.disconnect();
    const textNodes=new Set(),elements=new Set(),trees=new Set();
    records.forEach(record=>{
      if(record.type==='characterData')textNodes.add(record.target);
      else if(record.type==='attributes')elements.add(record.target);
      else record.addedNodes.forEach(node=>trees.add(node));
    });
    trees.forEach(localizeTree);
    textNodes.forEach(localizeTextNode);
    elements.forEach(localizeAttributes);
    observeLanguageChanges();
  });
  i18nObserver.observe(document.body,{subtree:true,childList:true,characterData:true,attributes:true,attributeFilter:I18N_ATTRIBUTES});
}
function syncLanguageControl(){
  const button=document.getElementById('lang-btn');
  if(!button)return;
  const english=dashboardLanguage==='en';
  button.textContent=english?'中文':'English';
  button.setAttribute('aria-label',english?'Switch language':'切换语言');
  button.title=english?'Switch to Chinese':'切换到英文';
}
function applyLanguage(language,persist=true){
  const previousLanguage=dashboardLanguage;
  dashboardLanguage=language==='zh'?'zh':'en';
  if(i18nObserver)i18nObserver.disconnect();
  document.documentElement.lang=dashboardLanguage==='zh'?'zh-CN':'en';
  if(document.documentElement.dataset.demoLang)document.documentElement.dataset.demoLang=dashboardLanguage;
  document.title=dashboardLanguage==='zh'?'Token 用量 Dashboard':'Token Usage Dashboard';
  i18nRestoring=dashboardLanguage==='zh';
  renderFooter();
  renderSnapshotMeta();
  localizeTree();
  i18nRestoring=false;
  syncLanguageControl();
  if(typeof syncThemeButtonLabel==='function')syncThemeButtonLabel();
  const sm=document.getElementById('signal-main');if(sm)sm.setAttribute('aria-label',dashboardLanguage==='en'?'Signal Dock':'Signal Dock 信号坞');
  if(typeof applyMotion==='function'&&document.getElementById('motion-select'))applyMotion(document.getElementById('motion-select').value,false);
  renderLiveChrome();
  if(previousLanguage!==dashboardLanguage&&typeof state!=='undefined'){
    if(livePrepare){applyLiveShell(true);}else{
      renderLanguageViews();
      if(dashboardLanguage==='en')localizeTree();
      else localizeKeyedElements(document);
    }
  }
  if(persist)try{localStorage.setItem('tk-lang',dashboardLanguage);}catch(e){}
  observeLanguageChanges();
}
function toggleLanguage(){
  const next=dashboardLanguage==='en'?'zh':'en';
  if(i18nObserver)i18nObserver.disconnect();
  dashboardLanguage='zh';
  i18nRestoring=true;
  localizeTree();
  i18nRestoring=false;
  render();
  applyLanguage(next);
  if(document.documentElement.dataset.demoLang)syncViewURL();
  if(next==='zh'&&typeof state!=='undefined'&&!livePrepare){
    renderLanguageViews();
    localizeKeyedElements(document);
  }
}

const state = { gran: 'month', models: new Set(DATA.models), otherModels: new Set(), focusPeriod:null, compare:false, range:'all', rangeDate:'', renderedRangeStateKey:null };

/* ---- 显示的工具（来源可见性，只存本机浏览器 tk-sources-v1） ---- */
const SOURCES_KEY='tk-sources-v1';
const ATB_AGENT_SOURCES=Object.freeze({'claude-code':'claude','codex':'codex','gemini-cli':'gemini','opencode':'opencode'});
function atbAgentSource(agent){
  if(typeof agent!=='string'||!agent)return null;
  if(Object.prototype.hasOwnProperty.call(ATB_AGENT_SOURCES,agent))return ATB_AGENT_SOURCES[agent];
  if(DATA.source_labels&&Object.prototype.hasOwnProperty.call(DATA.source_labels,agent))return agent;
  return null;
}
function sourceDisplayName(src){
  const labels=DATA.source_labels||{};
  return labels[src]||src;
}
function availableSources(){
  const seen=new Set(),ordered=[],present=new Set();
  const add=src=>{if(typeof src==='string'&&src&&!seen.has(src)){seen.add(src);ordered.push(src);}};
  const provSources=DATA.provenance&&DATA.provenance.sources&&typeof DATA.provenance.sources==='object'?DATA.provenance.sources:{};
  Object.entries(provSources).forEach(([src,info])=>{
    if(info&&(Number(info.records)>0||Number(info.total)>0))present.add(src);
  });
  (DATA.cost&&Array.isArray(DATA.cost.models)?DATA.cost.models:[]).forEach(entry=>{
    if(entry&&typeof entry.source==='string'&&entry.source)present.add(entry.source);
  });
  const achSources=DATA.achievement_stats&&DATA.achievement_stats.source_totals&&typeof DATA.achievement_stats.source_totals==='object'?DATA.achievement_stats.source_totals:{};
  Object.entries(achSources).forEach(([src,val])=>{if(Number(val)>0)present.add(src);});
  if(DATA.quota&&typeof DATA.quota==='object'){
    if(Array.isArray(DATA.quota.codex)&&DATA.quota.codex.length)present.add('codex');
    if(DATA.quota.claude&&typeof DATA.quota.claude==='object')present.add('claude');
  }
  if(DATA.outcomes&&typeof DATA.outcomes==='object'){
    (Array.isArray(DATA.outcomes.sources)?DATA.outcomes.sources:[]).forEach(row=>{
      if(row&&typeof row.source==='string'&&row.source)present.add(row.source);
    });
    const taskAgents=DATA.outcomes.tasks&&Array.isArray(DATA.outcomes.tasks.agents)?DATA.outcomes.tasks.agents:[];
    taskAgents.forEach(row=>{const src=atbAgentSource(row&&row.agent);if(src)present.add(src);});
  }
  (Array.isArray(DATA.request_models)?DATA.request_models:[]).forEach(item=>{
    if(item&&typeof item.source==='string'&&item.source)present.add(item.source);
  });
  if(!present.size&&Array.isArray(DATA.source)){
    DATA.source.forEach(src=>{if(typeof src==='string'&&src)present.add(src);});
  }
  (Array.isArray(DATA.source)?DATA.source:[]).forEach(src=>{if(present.has(src))add(src);});
  [...present].sort().forEach(add);
  return ordered;
}
function loadHiddenSources(){
  try{
    const raw=localStorage.getItem(SOURCES_KEY);
    if(!raw)return new Set();
    const parsed=JSON.parse(raw);
    if(!parsed||typeof parsed!=='object'||Array.isArray(parsed)||parsed.v!==1||!Array.isArray(parsed.hidden))return new Set();
    return new Set(parsed.hidden.filter(s=>typeof s==='string'&&s.length>0));
  }catch(e){
    return new Set();
  }
}
function saveHiddenSources(hiddenSet){
  try{
    localStorage.setItem(SOURCES_KEY,JSON.stringify({v:1,hidden:[...hiddenSet]}));
  }catch(e){}
}
let rawHiddenSources=loadHiddenSources();
function effectiveHiddenSources(){
  const avail=availableSources();
  if(avail.length<=1)return new Set();
  const hidden=new Set();
  avail.forEach(src=>{if(rawHiddenSources.has(src))hidden.add(src);});
  if(hidden.size>=avail.length)return new Set();
  return hidden;
}
function visibleSourceSet(){
  const avail=availableSources(),hidden=effectiveHiddenSources();
  return new Set(avail.filter(s=>!hidden.has(s)));
}
function hasHiddenSources(){return effectiveHiddenSources().size>0;}
function isSourceHidden(src){return typeof src==='string'&&effectiveHiddenSources().has(src);}
function sourceFilterKey(){return [...effectiveHiddenSources()].sort().join(',');}

function sourceFilteredView(){
  if(!hasHiddenSources())return null;
  return memoDerived('srcview|'+sourceFilterKey(),()=>{
    const cost=DATA.cost;
    if(!cost||cost.schema!==1||!Array.isArray(cost.models)||!Array.isArray(cost.rows))return null;
    const hidden=effectiveHiddenSources();
    const origDayMap=Object.create(null);
    (DATA.day||[]).forEach(r=>{if(r&&r.period)origDayMap[r.period]=r;});
    const origReuseDayMap=Object.create(null);
    ((DATA.reuse&&DATA.reuse.day)||[]).forEach(pair=>{if(Array.isArray(pair)&&pair[0])origReuseDayMap[pair[0]]=pair[1]||{};});
    const costParts=Array.isArray(cost.components)?cost.components:['input','output','cache_read','cache_write','thoughts'];
    const pIdx=['input','output','cache_read','cache_write','thoughts'].map(n=>costParts.indexOf(n));
    const hiddenDayModels=new Set();
    const visibleIdentities=new Set();
    const costDayTotals=Object.create(null);
    const costDayCalls=Object.create(null);
    const costDayCacheRead=Object.create(null);
    const costDayReuse=Object.create(null);
    const otherByDay=Object.create(null);
    const daysSet=new Set();
    for(const row of cost.rows){
      if(!Array.isArray(row)||row.length<5)continue;
      const day=row[0],idx=row[1],parts=row[2],reported=Number(row[3])||0,calls=Number(row[4])||0,uncertain=row[5]===true;
      const cm=Number.isInteger(idx)&&idx>=0?cost.models[idx]:null;
      if(!cm||typeof day!=='string'||typeof cm.source!=='string'||typeof cm.identity!=='string')continue;
      const identity=cm.identity,dmKey=day+'\0'+identity;
      if(hidden.has(cm.source)){hiddenDayModels.add(dmKey);continue;}
      visibleIdentities.add(identity);
      daysSet.add(day);
      const dt=costDayTotals[day]||(costDayTotals[day]=Object.create(null));
      dt[identity]=(dt[identity]||0)+reported;
      const dc=costDayCalls[day]||(costDayCalls[day]=Object.create(null));
      dc[identity]=(dc[identity]||0)+calls;
      if(identity==='other'&&!cm.hidden&&cm.model&&cm.model!=='other'){
        const ob=otherByDay[day]||(otherByDay[day]=Object.create(null));
        ob[cm.model]=(ob[cm.model]||0)+reported;
      }
      if(!uncertain&&Array.isArray(parts)){
        const crVal=pIdx[2]>=0?(Number(parts[pIdx[2]])||0):0;
        const dcr=costDayCacheRead[day]||(costDayCacheRead[day]=Object.create(null));
        dcr[identity]=(dcr[identity]||0)+crVal;
        const inpVal=pIdx[0]>=0?(Number(parts[pIdx[0]])||0):0;
        const outVal=(pIdx[1]>=0?(Number(parts[pIdx[1]])||0):0)+(pIdx[4]>=0?(Number(parts[pIdx[4]])||0):0);
        const cwVal=pIdx[3]>=0?(Number(parts[pIdx[3]])||0):0;
        const remVal=Math.max(0,reported-inpVal-outVal-crVal-cwVal);
        const dr=costDayReuse[day]||(costDayReuse[day]=Object.create(null));
        const arr=dr[identity]||(dr[identity]=[0,0,0,0,0]);
        arr[0]+=inpVal;arr[1]+=outVal;arr[2]+=crVal;arr[3]+=cwVal;arr[4]+=remVal;
      }
    }
    const dayRows=[],reuseDay=[],dayCacheRead=Object.create(null);
    const sortedDays=[...daysSet].sort();
    for(const day of sortedDays){
      const orig=origDayMap[day]||null;
      const origDet=DATA.day_details&&DATA.day_details[day]?DATA.day_details[day]:null;
      const origReuse=origReuseDayMap[day]||null;
      const dt=costDayTotals[day]||{},dc=costDayCalls[day]||{},dcr=costDayCacheRead[day]||{},dr=costDayReuse[day]||{};
      const models={},model_calls={},reuseModels={},cacheMap={};
      let total=0,calls=0;
      const ids=new Set([...Object.keys(dt),...Object.keys(dc)]);
      ids.forEach(identity=>{
        const mixed=hiddenDayModels.has(day+'\0'+identity);
        const mTok=(!mixed&&orig&&orig.models&&Object.prototype.hasOwnProperty.call(orig.models,identity))?(Number(orig.models[identity])||0):(dt[identity]||0);
        const mCal=(!mixed&&orig&&orig.model_calls&&Object.prototype.hasOwnProperty.call(orig.model_calls,identity))?(Number(orig.model_calls[identity])||0):(dc[identity]||0);
        if(mTok||mCal){
          if(mTok){models[identity]=mTok;total+=mTok;}
          if(mCal){model_calls[identity]=mCal;calls+=mCal;}
        }
        const cr=(!mixed&&origDet&&origDet.cache_read_models&&Object.prototype.hasOwnProperty.call(origDet.cache_read_models,identity))?(Number(origDet.cache_read_models[identity])||0):(dcr[identity]||0);
        if(cr)cacheMap[identity]=cr;
        const rv=(!mixed&&origReuse&&Array.isArray(origReuse[identity]))?origReuse[identity].slice():(dr[identity]?dr[identity].slice():null);
        if(rv&&rv.some(v=>v>0))reuseModels[identity]=rv;
      });
      if(total>0||calls>0){
        const reqs={};
        if(orig&&orig.request_models&&typeof orig.request_models==='object'){
          Object.entries(orig.request_models).forEach(([backend,aliases])=>{
            if(visibleIdentities.has(backend))reqs[backend]=aliases;
          });
        }
        dayRows.push({period:day,total,calls,models,model_calls,request_models:reqs});
        dayCacheRead[day]=cacheMap;
        if(Object.keys(reuseModels).length)reuseDay.push([day,reuseModels]);
      }
    }
    const aggGran=gran=>{
      const buckets=new Map();
      dayRows.forEach(row=>{
        const period=projectPeriod(row.period,gran);
        let b=buckets.get(period);
        if(!b){b={period,total:0,calls:0,models:{},model_calls:{}};buckets.set(period,b);}
        b.total+=row.total;b.calls+=row.calls;
        Object.entries(row.models).forEach(([m,v])=>{b.models[m]=(b.models[m]||0)+v;});
        Object.entries(row.model_calls).forEach(([m,v])=>{b.model_calls[m]=(b.model_calls[m]||0)+v;});
      });
      return [...buckets.values()].sort((a,b)=>a.period.localeCompare(b.period));
    };
    const aggReuse=gran=>{
      const buckets=new Map();
      reuseDay.forEach(([day,byModel])=>{
        const period=projectPeriod(day,gran);
        let b=buckets.get(period);
        if(!b){b=[period,{}];buckets.set(period,b);}
        Object.entries(byModel).forEach(([m,vals])=>{
          const t=b[1][m]||(b[1][m]=[0,0,0,0,0]);
          vals.forEach((v,i)=>{t[i]=(t[i]||0)+(Number(v)||0);});
        });
      });
      return [...buckets.values()].sort((a,b)=>a[0].localeCompare(b[0]));
    };
    const other_models=Object.keys(otherByDay).sort().map(day=>({day,models:otherByDay[day]})).filter(r=>Object.keys(r.models).length>0);
    const models=(DATA.models||[]).filter(m=>visibleIdentities.has(m));
    return {
      models,
      day:dayRows,
      week:aggGran('week'),
      month:aggGran('month'),
      other_models,
      dayCacheRead,
      reuse:{day:reuseDay,week:aggReuse('week'),month:aggReuse('month')},
    };
  });
}
function effectiveModels(){const v=sourceFilteredView();return v?v.models:(DATA.models||[]);}
function effectiveActiveModelSet(){const allowed=new Set(effectiveModels());return new Set([...state.models].filter(m=>allowed.has(m)));}
function effectiveGranRows(gran){const v=sourceFilteredView();return v?v[gran]:(DATA[gran]||[]);}
function effectiveOtherModelsList(){const v=sourceFilteredView();return v?v.other_models:(DATA.other_models||[]);}
function effectiveReuseRows(gran){const v=sourceFilteredView();return v?v.reuse[gran]:((DATA.reuse||{})[gran]||[]);}
function effectiveDayCacheRead(day,model){
  const v=sourceFilteredView();
  if(v)return (v.dayCacheRead[day]&&v.dayCacheRead[day][model])||0;
  return (DATA.day_details&&DATA.day_details[day]&&DATA.day_details[day].cache_read_models&&DATA.day_details[day].cache_read_models[model])||0;
}

let dataRevision=0,stateRevision=0,derivedRevision=-1,derivedCache={};
const refIds=new WeakMap();let nextRefId=1;
function refId(obj){if(!obj||typeof obj!=='object')return 0;let id=refIds.get(obj);if(!id){id=nextRefId++;refIds.set(obj,id);}return id;}
function invalidateDerived(){stateRevision++;derivedCache={};derivedRevision=stateRevision;}
function memoDerived(key,build){if(derivedRevision!==stateRevision){derivedCache={};derivedRevision=stateRevision;}if(!Object.prototype.hasOwnProperty.call(derivedCache,key))derivedCache[key]=build();return derivedCache[key];}
function otherModelsKey(){
  if(!state.otherModels)return '*';
  let out='';
  for(const name of state.otherModels)out+='\0'+name;
  return out;
}
function rawAllOtherSubModels(){
  const src=DATA.other_models||[];
  return memoDerived('rawOtherSubs|'+dataRevision+'|'+refId(src),()=>{
    const totals=Object.create(null);
    src.forEach(row=>Object.entries(row?.models||{}).forEach(([name,value])=>{totals[name]=(totals[name]||0)+Number(value||0);}));
    return Object.freeze(Object.entries(totals).sort((a,b)=>b[1]-a[1]||a[0].localeCompare(b[0])).map(([name])=>name));
  });
}
function allOtherSubModels(){
  const src=effectiveOtherModelsList();
  return memoDerived('otherSubs|'+dataRevision+'|'+sourceFilterKey()+'|'+refId(src),()=>{
    const totals=Object.create(null);
    src.forEach(row=>Object.entries(row?.models||{}).forEach(([name,value])=>{totals[name]=(totals[name]||0)+Number(value||0);}));
    return Object.freeze(Object.entries(totals).sort((a,b)=>b[1]-a[1]||a[0].localeCompare(b[0])).map(([name])=>name));
  });
}
if(state.models.has('other'))rawAllOtherSubModels().forEach(name=>state.otherModels.add(name));
let previousOtherModels=null;
const intervalState = {active:false,start:null,end:null,bStart:null,dragStart:-1,dragEnd:-1};
const deltaEvidenceState = {model:null,scope:null};
const peakState = {period:null,opener:null};
const trailState = {open:false,step:'scope',reached:0,model:null,opener:null,destination:null,branch:null};
const signalState = {peek:null,peekSource:null,pinnedSignal:null,exactHeld:false,exactPinned:false,compareHeld:false,opener:null};
const scrubState = {period:null,index:-1,source:null,pointerId:null,startX:0,startY:0,intent:null,dragged:false,raf:0,pendingIndex:null,suppressClickUntil:0};
Object.defineProperties(signalState,{preview:{get(){return this.peek;},set(value){this.peek=value;}},pinned:{get(){return this.pinnedSignal;},set(value){this.pinnedSignal=value;}}});
/* 月历定位器：独立内存预览状态，不进 state/URL/localStorage，也不改变统计范围。 */
const calendarState={month:null,manual:false,baseKey:null,base:null,stripEnd:null,stripFocusDay:null,stripCellsByDay:null,readoutSource:'strip',focusDay:null,cellsByDay:null,monthOffset:0,monthDays:0,renderedMonth:null};
let selectedProject=null;
let lastTotal = 0;
function stateKey(){return state.gran+'|'+[...state.models].sort().join(',')+'|'+[...(state.otherModels||[])].sort().join(',')+'|'+(state.focusPeriod||'')+'|'+(typeof rangeStateKey==='function'?rangeStateKey():'legacy')+'|src:'+(typeof sourceFilterKey==='function'?sourceFilterKey():'');}
const LABEL = {day:'日期', week:'周(始)', month:'月份'};
const RANGE_PRESETS=Object.freeze(['all','today','yesterday','last7','custom']);
const ISO_DAY_RE=/^\d{4}-\d{2}-\d{2}$/;
function isoDayValid(value){
  if(typeof value!=='string'||!ISO_DAY_RE.test(value))return false;
  const [y,m,d]=value.split('-').map(Number),dt=new Date(Date.UTC(y,m-1,d));
  return dt.getUTCFullYear()===y&&dt.getUTCMonth()===m-1&&dt.getUTCDate()===d;
}
function addISODays(day,delta){
  const [y,m,d]=day.split('-').map(Number),dt=new Date(Date.UTC(y,m-1,d+delta));
  return dt.getUTCFullYear()+'-'+String(dt.getUTCMonth()+1).padStart(2,'0')+'-'+String(dt.getUTCDate()).padStart(2,'0');
}
const reportTzCache=new Map();
let reportTodayCache=null,rangeInfoCache=null,renderRangeDepth=0,renderRangeCache=null;
function withRenderRangeScope(fn){
  renderRangeDepth++;
  try{return fn();}
  finally{renderRangeDepth--;if(renderRangeDepth===0)renderRangeCache=null;}
}
function reportTimeZone(){const tz=DATA.snapshot?.timezone;return typeof tz==='string'?tz:'';}
function reportTimeZoneEntry(tz){
  if(!tz||tz==='system local time')return {iana:false,fmt:null};
  let entry=reportTzCache.get(tz);
  if(entry)return entry;
  entry={iana:false,fmt:null};
  try{
    const fmt=new Intl.DateTimeFormat('en-US',{timeZone:tz,year:'numeric',month:'2-digit',day:'2-digit'});
    fmt.formatToParts(new Date());
    entry={iana:true,fmt};
  }catch(e){}
  reportTzCache.set(tz,entry);
  return entry;
}
function reportTimeZoneIsIana(){
  return reportTimeZoneEntry(reportTimeZone()).iana;
}
function generatedDay(){
  const explicit=typeof DATA.calendar_day==='string'?DATA.calendar_day.slice(0,10):'';
  if(isoDayValid(explicit))return explicit;
  const fallback=String(DATA.generated||'').slice(0,10);
  return isoDayValid(fallback)?fallback:null;
}
function reportToday(){
  const tz=reportTimeZone(),gen=generatedDay()||'';
  const entry=reportTimeZoneEntry(tz);
  if(entry.iana&&entry.fmt){
    const now=new Date(),minuteBucket=Math.floor(now.getTime()/60000);
    const key=tz+'|'+minuteBucket;
    if(reportTodayCache&&reportTodayCache.key===key)return reportTodayCache.value;
    try{
      const parts=entry.fmt.formatToParts(now);
      let y='',m='',d='';
      for(let i=0;i<parts.length;i++){
        const item=parts[i];
        if(item.type==='year')y=item.value;
        else if(item.type==='month')m=item.value;
        else if(item.type==='day')d=item.value;
      }
      const day=y+'-'+m+'-'+d;
      if(isoDayValid(day)){
        const value=Object.freeze({day,anchored:false});
        reportTodayCache={key,value};
        return value;
      }
    }catch(e){}
  }
  return {day:gen||null,anchored:true};
}
function rangeInfo(){
  const tz=reportTimeZone(),gen=generatedDay()||'',req=state.range,rd=state.rangeDate||'';
  if(renderRangeDepth>0&&renderRangeCache&&renderRangeCache.tz===tz&&renderRangeCache.gen===gen&&renderRangeCache.req===req&&renderRangeCache.rd===rd){
    return renderRangeCache.info;
  }
  const today=reportToday();
  const cacheKey=tz+'|'+gen+'|'+(today.day||'')+'|'+(today.anchored?'1':'0')+'|'+(req===undefined?'':String(req))+'|'+rd;
  let info;
  if(rangeInfoCache&&rangeInfoCache.key===cacheKey){
    info=rangeInfoCache.info;
  }else{
    let preset=RANGE_PRESETS.includes(req)?req:'all';
    let since=null,until=null,days=null;
    if(preset==='today'&&today.day){since=until=today.day;days=Object.freeze([today.day]);}
    else if(preset==='yesterday'&&today.day){since=until=addISODays(today.day,-1);days=Object.freeze([since]);}
    else if(preset==='last7'&&today.day){until=today.day;since=addISODays(today.day,-6);days=Object.freeze(Array.from({length:7},(_,i)=>addISODays(since,i)));}
    else if(preset==='custom'&&isoDayValid(rd)){since=until=rd;days=Object.freeze([since]);}
    else preset='all';
    info=Object.freeze({preset,requested:req,since,until,days,anchor:today.day,anchored:today.anchored,timeZone:tz||'system local time'});
    rangeInfoCache={key:cacheKey,info};
  }
  if(renderRangeDepth>0)renderRangeCache={tz,gen,req,rd,info};
  return info;
}
function rangeActive(){return !!rangeInfo().since;}
function dayInRange(day,info=rangeInfo()){return !info.since||(typeof day==='string'&&day>=info.since&&day<=info.until);}
function rangeStateKeyFor(info){return info.preset+'|'+state.rangeDate+'|'+(info.since||'')+'|'+(info.until||'')+'|'+(info.anchor||'');}
function computedRangeStateKey(){return rangeStateKeyFor(rangeInfo());}
/* 以实际完成渲染的范围键参与 memo，避免同一次渲染内跨日重算造成半新半旧。 */
function rangeStateKey(){return state.renderedRangeStateKey||computedRangeStateKey();}
function rangeCoverageInfo(info=rangeInfo()){
  const coverage=DATA.snapshot?.coverage||{},first=typeof coverage.first_day==='string'?coverage.first_day:null,last=typeof coverage.last_day==='string'?coverage.last_day:null;
  const hasCoverage=isoDayValid(first)&&isoDayValid(last);
  const inCoverage=!info.since||(hasCoverage&&info.since>=first&&info.until<=last);
  const hasRecords=!info.since?true:(DATA.day||[]).some(row=>{
    if(!dayInRange(row.period,info))return false;
    if(Number(row.total)>0||Number(row.calls)>0)return true;
    return Object.values(row.models||{}).some(value=>Number(value)>0)||Object.values(row.model_calls||{}).some(value=>Number(value)>0);
  });
  const todayLimited=info.preset==='today'&&hasCoverage&&inCoverage&&info.since<=last;
  return {first,last,hasCoverage,inCoverage,hasRecords,todayLimited,status:!hasCoverage?'unknown':!inCoverage?'outside':!hasRecords?'empty':'ok'};
}
function rangeLabel(info=rangeInfo()){
  if(!info.since)return dashboardLanguage==='en'?'All report':'全部报告';
  const span=info.since===info.until?info.since:info.since+' → '+info.until;
  return (info.anchored?(dashboardLanguage==='en'?'Generated day ':'生成日 '):'')+span;
}
function periodScopeDays(period,gran=state.gran,info=rangeInfo()){
  const days=periodDays(period,gran);
  return info.since?days.filter(day=>day>=info.since&&day<=info.until):days;
}
function periodTouchesRange(period,gran=state.gran,info=rangeInfo()){return periodScopeDays(period,gran,info).length>0;}

function compareActive(){return state.compare||signalState.compareHeld;}
function exactnessActive(){return signalState.exactHeld||signalState.exactPinned;}
function syncExactness(){const active=exactnessActive(),en=dashboardLanguage==='en';document.documentElement.classList.toggle('exact-on',active);const button=document.getElementById('exact-btn');button.classList.toggle('on',active);button.setAttribute('aria-pressed',String(signalState.exactPinned));button.textContent=signalState.exactPinned?(en?'⌥ Exact values pinned':'⌥ 精确层已固定'):signalState.exactHeld?(en?'⌥ Exact values preview':'⌥ 精确层预览'):(en?'⌥ Exact values':'⌥ 精确层');}
function setCompareHeld(on){if(signalState.compareHeld===on)return;signalState.compareHeld=on;renderBar();renderViewCapsule();}

const fmt = n => Number(n||0).toLocaleString('en-US');
function compactUnitSpec(value){
  const abs=Math.abs(Number(value)||0);
  if(dashboardLanguage==='zh'){
    if(abs>=1e8)return ['亿',1e8,1];
    if(abs>=1e4)return ['万',1e4,1];
    return ['',1,0];
  }
  if(abs>=1e9)return ['B',1e9,2];
  if(abs>=1e6)return ['M',1e6,2];
  if(abs>=1e3)return ['K',1e3,1];
  return ['',1,0];
}
function formatCompact(n, unitSpec=null){
  const num=Number(n)||0;
  const [suffix,divisor,decimals]=unitSpec||compactUnitSpec(num);
  if(!suffix)return String(Math.round(num));
  const scaled=num/divisor;
  if(unitSpec){
    return (Math.abs(scaled)<10?scaled.toFixed(1):String(Math.round(scaled)))+suffix;
  }
  return scaled.toFixed(decimals)+suffix;
}
const human = n => formatCompact(n);
const metric = n => formatCompact(n);
/* 集中聚合 helper：求和 / 模型构成 / 峰值时段，全文件统一走这里 */
const sumList=values=>values.reduce((a,b)=>a+(b||0),0);
const sumBy=(rows,key)=>rows.reduce((a,row)=>a+(row[key]||0),0);
const sumWhere=(items,fn)=>items.reduce((a,item)=>a+(fn(item)||0),0);
const modelSum=(models,allowed)=>sumWhere(Object.entries(models||{}),([m,v])=>allowed.has(m)?v:0);
const modelTotals=rows=>{const mt={};rows.forEach(r=>Object.entries(r.models||{}).forEach(([m,v])=>mt[m]=(mt[m]||0)+v));return mt;};
const sortedModels=(models,tieByName=false)=>Object.entries(models||{}).sort((a,b)=>b[1]-a[1]||(tieByName?a[0].localeCompare(b[0]):0));
const topModelOf=(models,tieByName=false)=>sortedModels(models,tieByName)[0]||null;
const peakHourOf=hours=>hours&&hours.length?hours.indexOf(Math.max(...hours)):-1;
const nightTokens=hours=>{const h=hours||[];return sumList(h.slice(0,6))+sumList(h.slice(22));};
const pretty = m => DATA.pretty[m] || m;
const pct = (a,b) => b? ((a/b*100).toFixed(1)+'%') : '0%';
const otherModelTotals=days=>{
  const totals=Object.create(null),selected=new Set(days);
  effectiveOtherModelsList().forEach(row=>{if(!selected.has(row.day))return;Object.entries(row.models||{}).forEach(([name,value])=>totals[name]=(totals[name]||0)+value);});
  return totals;
};
const otherByDayMap=(()=>{
  let cachedSrc=null,cachedMap=null;
  return ()=>{
    const src=effectiveOtherModelsList();
    if(cachedSrc===src&&cachedMap)return cachedMap;
    cachedSrc=src;
    cachedMap=Object.create(null);
    src.forEach(row=>{
      if(row&&row.day)cachedMap[row.day]=row.models||{};
    });
    return cachedMap;
  };
})();
function rawOtherByDayMap(){
  const map=Object.create(null);
  (DATA.other_models||[]).forEach(row=>{if(row&&row.day)map[row.day]=row.models||{};});
  return map;
}
function rawAllOtherModelsSelected(){
  const src=DATA.other_models||[];
  const key='rawAllOtherSel|'+dataRevision+'|'+refId(src)+'|'+(state.models.has('other')?'1':'0')+'|'+otherModelsKey();
  return memoDerived(key,()=>{
    const all=rawAllOtherSubModels();
    return !all.length||(state.models.has('other')&&(!state.otherModels||all.every(name=>state.otherModels.has(name))));
  });
}
function rawEffectiveOtherValue(period,gran,rawOther,info){
  if(!state.models.has('other'))return 0;
  if(rawAllOtherModelsSelected())return rawOther||0;
  const byDay=rawOtherByDayMap(),days=periodScopeDays(period,gran,info);
  let sum=0;
  days.forEach(day=>{
    const models=byDay[day];if(!models)return;
    (state.otherModels||[]).forEach(name=>{sum+=Number(models[name]||0);});
  });
  return sum;
}
function rawOtherSubBreakdownForPeriod(period,gran,rawOther,onlySelected=true,info){
  const byDay=rawOtherByDayMap(),days=periodScopeDays(period,gran,info);
  const totals=Object.create(null);
  days.forEach(day=>{
    const models=byDay[day];if(!models)return;
    Object.entries(models).forEach(([name,value])=>{
      if(!onlySelected||state.otherModels.has(name))totals[name]=(totals[name]||0)+Number(value||0);
    });
  });
  const named=sortedModels(totals,true).filter(([,v])=>v>0);
  const namedSum=sumWhere(named,entry=>entry[1]);
  const residual=rawAllOtherModelsSelected()?Math.max(0,(rawOther||0)-namedSum):0;
  return {named,residual};
}
function allOtherModelsSelected(){
  const src=effectiveOtherModelsList();
  const key='allOtherSel|'+dataRevision+'|'+sourceFilterKey()+'|'+refId(src)+'|'+(state.models.has('other')?'1':'0')+'|'+otherModelsKey();
  return memoDerived(key,()=>{
    const all=allOtherSubModels();
    return !all.length||(state.models.has('other')&&(!state.otherModels||all.every(name=>state.otherModels.has(name))));
  });
}
function effectiveOtherValue(period,gran,rawOther,info){
  if(!state.models.has('other'))return 0;
  if(allOtherModelsSelected())return rawOther||0;
  const byDay=otherByDayMap(),days=periodScopeDays(period,gran,info);
  let sum=0;
  days.forEach(day=>{
    const models=byDay[day];if(!models)return;
    (state.otherModels||[]).forEach(name=>{sum+=Number(models[name]||0);});
  });
  return sum;
}
function otherSubBreakdownForPeriod(period,gran,rawOther,onlySelected=true,info){
  const byDay=otherByDayMap(),days=periodScopeDays(period,gran,info);
  const totals=Object.create(null);
  days.forEach(day=>{
    const models=byDay[day];if(!models)return;
    Object.entries(models).forEach(([name,value])=>{
      if(!onlySelected||state.otherModels.has(name))totals[name]=(totals[name]||0)+Number(value||0);
    });
  });
  const named=sortedModels(totals,true).filter(([,v])=>v>0);
  const namedSum=sumWhere(named,entry=>entry[1]);
  const residual=allOtherModelsSelected()?Math.max(0,(rawOther||0)-namedSum):0;
  return {named,residual};
}
function otherModelBreakdown(onlySelected=false){
  const info=rangeInfo();
  const rows=scopedGranRows().filter(row=>!state.focusPeriod||row.period===state.focusPeriod);
  const days=rows.flatMap(row=>periodScopeDays(row.period,state.gran,info));
  const rawTotals=otherModelTotals(days);
  const totals=onlySelected?Object.fromEntries(Object.entries(rawTotals).filter(([name])=>state.otherModels.has(name))):rawTotals;
  const named=sortedModels(totals,true);
  const rawNamedSum=sumWhere(Object.values(rawTotals),v=>v);
  const residual=Math.max(0,sumWhere(rows,row=>row.models?.other||0)-rawNamedSum);
  return {named,residual};
}
function rawOtherModelSources(name){
  const labels=DATA.source_labels||{};
  const set=new Set();
  (DATA.cost?.models||[]).forEach(entry=>{
    if(entry&&!entry.hidden&&entry.model===name&&entry.source){
      set.add(labels[entry.source]||entry.source);
    }
  });
  return [...set].sort();
}
function otherModelSources(name){
  const labels=DATA.source_labels||{};
  const set=new Set();
  (DATA.cost?.models||[]).forEach(entry=>{
    if(entry&&!entry.hidden&&entry.model===name&&entry.source&&!isSourceHidden(entry.source)){
      set.add(labels[entry.source]||entry.source);
    }
  });
  return [...set].sort();
}
function otherModelHoverSummary(){
  const {named,residual}=otherModelBreakdown();
  if(!named.length&&residual<=0)return '';
  const lines=named.map(([name,value])=>{
    const sources=otherModelSources(name);
    return name+(sources.length?' ('+sources.join(', ')+')':'')+': '+fmt(value)+' Token';
  });
  if(residual>0)lines.push((dashboardLanguage==='en'?'Unidentified remainder':'未识别的剩余量')+': '+fmt(residual)+' Token');
  return (dashboardLanguage==='en'?'Models within Other:':'Other 中的具体模型：')+'\n'+lines.join('\n');
}
function otherModelList({named,residual}){
  return '<ul>'+named.map(([name,value])=>{
    const sources=otherModelSources(name);
    const srcTag=sources.length?' <small class="other-model-source">('+esc(sources.join(', '))+')</small>':'';
    return '<li><span>'+esc(name)+srcTag+'</span><b>'+fmt(value)+' Token</b></li>';
  }).join('')+(residual>0?'<li><span>'+(dashboardLanguage==='en'?'Unidentified remainder':'未识别的剩余量')+'</span><b>'+fmt(residual)+' Token</b></li>':'')+'</ul>';
}
function renderOtherModelSummary(){
  const box=document.getElementById('other-model-summary');if(!box)return;
  box.hidden=!effectiveModels().includes('other');
  if(box.hidden){box.replaceChildren();return;}
  const breakdown=otherModelBreakdown(),english=dashboardLanguage==='en';
  box.innerHTML='<h3>'+(english?'Models within Other':'Other 中的具体模型')+'</h3><p class=other-model-note>'+(english?'These models share the Other color and filter; totals follow the current time range, regardless of model selection.':'以下模型共用 Other 颜色和筛选；用量按当前时段统计，不受模型筛选影响。')+'</p>'+(!state.models.has('other')?'<p class=other-model-note>'+(english?'Other group is not selected.':'Other 分组未选中。')+'</p>':'')+(breakdown.named.length?otherModelList(breakdown):'<p class=other-model-note>'+(english?'Specific names are unavailable for this Other bucket.':'这个 Other 分组暂无可展示的具体模型名。')+'</p>');
}
function otherModelDetails(){
  if(!effectiveModels().includes('other'))return '';
  const breakdown=otherModelBreakdown();
  if(!breakdown.named.length)return '<p class=other-model-note>'+(dashboardLanguage==='en'?'Specific names are unavailable for this Other bucket.':'这个 Other 分组暂无可展示的具体模型名。')+'</p>';
  return '<details class=other-model-details><summary>'+(dashboardLanguage==='en'?'Show models within Other':'查看 Other 中的具体模型')+' · '+breakdown.named.length+'</summary><p class=other-model-note>'+(dashboardLanguage==='en'?'Names share the Other chart color; totals follow the current time range, regardless of model selection.':'这些名称共用 Other 图表颜色；用量按当前时段统计，不受模型筛选影响。')+'</p>'+otherModelList(breakdown)+'</details>';
}
const esc = s => String(s).replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const CALIBER_NOTES=Object.freeze({
  block:'Six hourly buckets ending at generation time. Not an API billing window.',
  cache:'Cache hit share = cache-read tokens over total. Not a currency-saving estimate.',
  ledger:'Coverage denominator = all-model total at the current granularity; time-probe focus does not narrow it.',
});
function caliberNote(id){const copy=CALIBER_NOTES[id];return copy?'<details class="caliber"><summary data-i18n-key="Caliber">Caliber</summary><p data-i18n-key="'+esc(copy)+'">'+esc(copy)+'</p></details>':'';}
function renderCaliberNotes(){[['caliber-cache','cache'],['caliber-ledger','ledger'],['caliber-block','block']].forEach(([target,id])=>{const el=document.getElementById(target);if(el)el.innerHTML=caliberNote(id);});localizeKeyedElements(document);}

/* 周期日展开与环比窗口由 PeriodCore 纯核心计算；本脚本只负责 DATA/state 取数与文案。 */
function periodDays(period, gran){return PeriodCore.periodDays(period,gran);}
function localISO(d){ return d.getFullYear()+'-'+String(d.getMonth()+1).padStart(2,'0')+'-'+String(d.getDate()).padStart(2,'0'); }
function focusDays(){
  const info=rangeInfo();
  if(state.focusPeriod)return new Set(periodScopeDays(state.focusPeriod,state.gran,info));
  return info.days?new Set(info.days):null;
}
function filteredHourly(){
  const fd=focusDays(), out=Array(24).fill(0);
  Object.entries(DATA.day_details||{}).forEach(([day,det])=>{
    if(fd&&!fd.has(day))return;
    Object.entries(det.hourly_models||{}).forEach(([m,h])=>{if(state.models.has(m))h.forEach((v,i)=>out[i]+=v||0);});
  });
  return out;
}
function aggregateEntities(days,kind,limit=6){const buckets={};days.forEach(day=>{const detail=DATA.day_details?.[day];if(!detail)return;const rows=kind==='session'?(detail.sessions||detail.top_sessions||[]):(detail.cwds||detail.top_cwds||[]);rows.forEach(row=>{const id=row[2]||row[0],item=buckets[id]||(buckets[id]=[row[0],0,id,{}]);Object.entries(row[3]||{}).forEach(([m,v])=>{if(state.models.has(m)&&v){item[3][m]=(item[3][m]||0)+v;item[1]+=v;}});});});const rows=Object.values(buckets).filter(row=>row[1]>0).sort((a,b)=>b[1]-a[1]||String(a[0]).localeCompare(String(b[0])));return limit==null?rows:rows.slice(0,limit);}
function scopedEntities(kind){return aggregateEntities(focusDays()||Object.keys(DATA.day_details||{}),kind,null);}
function focusDetail(){
  const fd=focusDays(); if(!fd)return null;
  const active=effectiveActiveModelSet(),v=sourceFilteredView();
  let cache_read=0;
  fd.forEach(day=>{
    const map=v?(v.dayCacheRead[day]||null):(DATA.day_details&&DATA.day_details[day]?DATA.day_details[day].cache_read_models:null);
    if(!map)return;
    Object.entries(map).forEach(([m,val])=>{if(active.has(m))cache_read+=val||0;});
  });
  return {cache_read,top_cwds:aggregateEntities(fd,'project'),top_sessions:aggregateEntities(fd,'session')};
}
function selectedTopEntities(kind){return aggregateEntities(focusDays()||Object.keys(DATA.day_details||{}),kind);}

function spanYears(gran){ const ys=[...new Set(effectiveGranRows(gran).map(r=>(r.period||'').slice(0,4)))]; return ys.length>1; }
function fmtLabel(period, gran){
  const p=(period||'').split('-');
  if(gran==='month') return p[0]+'-'+(p[1]||'');
  if(gran==='day'||gran==='week'){ return spanYears(gran)?period:(p[1]||'')+'-'+(p[2]||''); }
  return period;
}
function selectedCacheRead(){
  const fd=focusDays(),active=effectiveActiveModelSet(),v=sourceFilteredView();let total=0;
  if(v){
    Object.entries(v.dayCacheRead).forEach(([day,map])=>{if(fd&&!fd.has(day))return;Object.entries(map||{}).forEach(([m,val])=>{if(active.has(m))total+=val||0;});});
    return total;
  }
  Object.entries(DATA.day_details||{}).forEach(([day,detail])=>{if(fd&&!fd.has(day))return;Object.entries(detail.cache_read_models||{}).forEach(([m,val])=>{if(active.has(m))total+=val||0;});});
  return total;
}

function rawScopedGranRows(){
  const info=rangeInfo();
  if(!info.since)return DATA[state.gran]||[];
  const buckets=new Map();
  (DATA.day||[]).forEach(row=>{
    if(!dayInRange(row.period,info))return;
    const period=projectPeriod(row.period,state.gran);
    let bucket=buckets.get(period);
    if(!bucket){bucket={period,total:0,calls:0,models:{},model_calls:{}};buckets.set(period,bucket);}
    bucket.total+=Number(row.total)||0;
    bucket.calls+=Number(row.calls)||0;
    Object.keys(row.models||{}).forEach(model=>{bucket.models[model]=(bucket.models[model]||0)+(Number(row.models[model])||0);});
    Object.keys(row.model_calls||{}).forEach(model=>{bucket.model_calls[model]=(bucket.model_calls[model]||0)+(Number(row.model_calls[model])||0);});
  });
  return [...buckets.values()].sort((a,b)=>a.period.localeCompare(b.period));
}
function rawSelectedRowsForExport(){
  const info=rangeInfo();
  let src=rawScopedGranRows();
  if(state.focusPeriod)src=src.filter(r=>r.period===state.focusPeriod);
  return src.map(r=>{
    const models={},modelCalls={};let total=0,calls=0;
    state.models.forEach(m=>{
      const v=m==='other'?rawEffectiveOtherValue(r.period,state.gran,r.models[m]||0,info):(r.models[m]||0);
      if(v){models[m]=v;total+=v;}
      const c=(r.model_calls||{})[m]||0;
      if(c&&(m!=='other'||v>0||rawAllOtherModelsSelected())){modelCalls[m]=c;calls+=c;}
    });
    return {period:r.period,calls,models,modelCalls,total};
  });
}

function scopedGranRows(){
  const key='granrows|'+stateKey();
  return memoDerived(key,()=>{
    const info=rangeInfo();
    const getGran=g=>typeof effectiveGranRows==='function'?effectiveGranRows(g):(DATA[g]||[]);
    if(!info.since)return getGran(state.gran);
    const buckets=new Map();
    getGran('day').forEach(row=>{
      if(!dayInRange(row.period,info))return;
      const period=projectPeriod(row.period,state.gran);
      let bucket=buckets.get(period);
      if(!bucket){bucket={period,total:0,calls:0,models:{},model_calls:{}};buckets.set(period,bucket);}
      bucket.total+=Number(row.total)||0;
      bucket.calls+=Number(row.calls)||0;
      Object.keys(row.models||{}).forEach(model=>{bucket.models[model]=(bucket.models[model]||0)+(Number(row.models[model])||0);});
      Object.keys(row.model_calls||{}).forEach(model=>{bucket.model_calls[model]=(bucket.model_calls[model]||0)+(Number(row.model_calls[model])||0);});
    });
    return [...buckets.values()].sort((a,b)=>a.period.localeCompare(b.period));
  });
}

function selectedRows(all=false){
  const key='rows|'+stateKey()+'|'+(all?'all':'focus');
  return memoDerived(key,()=>{
    const info=typeof rangeInfo==='function'?rangeInfo():undefined;
    let src=typeof scopedGranRows==='function'?scopedGranRows():(typeof effectiveGranRows==='function'?effectiveGranRows(state.gran):(DATA[state.gran]||[]));
    if(state.focusPeriod&&!all) src=src.filter(r=>r.period===state.focusPeriod);
    const active=typeof effectiveActiveModelSet==='function'?effectiveActiveModelSet():state.models;
    return src.map(r=>{
      const models={},modelCalls={}; let total=0,calls=0;
      active.forEach(m=>{
        const v=m==='other'?effectiveOtherValue(r.period,state.gran,r.models[m]||0,info):(r.models[m]||0);
        if(v){models[m]=v;total+=v;}
        const c=(r.model_calls||{})[m]||0;
        if(c&&(m!=='other'||v>0||allOtherModelsSelected())){modelCalls[m]=c;calls+=c;}
      });
      return {period:r.period, calls, models, modelCalls, total};
    });
  });
}

function motionDisabled(){return document.documentElement.dataset.motion==='off'||window.matchMedia('(prefers-reduced-motion: reduce)').matches;}
function scrollBehavior(){return motionDisabled()?'auto':'smooth';}
/* count-up 数字动画 */
function animateNum(el, to, dur, formatter=fmt){
  if(!el)return;
  const from=Number.isFinite(el.__metricValue)?el.__metricValue:to;el.__metricValue=to;
  if(motionDisabled()||from===to){el.textContent=formatter(to);return;}
  if(el.classList){el.classList.remove('flash-up','flash-down');void el.offsetWidth;el.classList.add(to>from?'flash-up':'flash-down');}
  const start=performance.now(),delta=to-from;
  function tick(t){if(motionDisabled()){el.textContent=formatter(to);return;}const k=Math.min(1,(t-start)/dur),e=1-Math.pow(1-k,3);el.textContent=formatter(Math.round(from+delta*e));if(k<1)requestAnimationFrame(tick);}
  requestAnimationFrame(tick);
}

function selectedDayModelTotals(day){
  const totals={},models=typeof effectiveModels==='function'?effectiveModels():(DATA.models||[]),active=typeof effectiveActiveModelSet==='function'?effectiveActiveModelSet():state.models;
  models.forEach(model=>totals[model]=0);
  const dayRows=typeof effectiveGranRows==='function'?effectiveGranRows('day'):(DATA.day||[]);
  const daily=dayRows.find(row=>row.period===day)?.models;
  if(daily){models.forEach(model=>{if(active.has(model))totals[model]=model==='other'&&typeof effectiveOtherValue==='function'?effectiveOtherValue(day,'day',daily[model]||0):(daily[model]||0);});return totals;}
  if(typeof hasHiddenSources==='function'&&hasHiddenSources())return totals;
  const detail=DATA.day_details?.[day];
  Object.entries(detail?.hourly_models||{}).forEach(([model,hours])=>{if(active.has(model))totals[model]=sumList(hours);});return totals;
}
function selectedDayTotal(day){return sumList(Object.values(selectedDayModelTotals(day)));}
function deltaWindowInfo(rows){
  const rangeOn=typeof rangeActive==='function'?rangeActive():false,en=dashboardLanguage==='en';
  /* 既有默认“全部”语义以报告生成时刻判断 open period；calendar_day 仅用于
     日期范围的相对日锚点。保留 DATA.generated 优先，避免整月被当成已结束。 */
  const stampDay=String(DATA.generated||'').slice(0,10);
  const genDay=isoDayValid(stampDay)?stampDay:(typeof generatedDay==='function'?generatedDay():null);
  let current,previous;
  if(!rangeOn){
    if(rows.length<2)return null;
    current=rows[rows.length-1];previous=rows[rows.length-2];
  }else{
    if(!rows.length)return null;
    current=rows[rows.length-1];
    const full=typeof effectiveGranRows==='function'?effectiveGranRows(state.gran):(DATA[state.gran]||[]),index=full.findIndex(row=>row.period===current.period);
    previous=index>0?full[index-1]:null;
    if(!previous)return null;
  }
  const win=PeriodCore.comparisonWindow({gran:state.gran,currentPeriod:current.period,previousPeriod:previous.period,
    generated:genDay,coverageUntil:DATA.range?.until||null,scopeDays:rangeOn?periodScopeDays(current.period,state.gran):null});
  if(!win)return null;
  const daySum=days=>days.reduce((sum,day)=>sum+selectedDayTotal(day),0);
  const currTotal=win.mode==='whole'?current.total:daySum(win.currentDays),prevTotal=win.previousDays?daySum(win.previousDays):previous.total;
  const base=({whole:en?'vs prior period':'环比','same-point':en?'vs same point in prior period':'较上期同期',
    partial:en?'partial range · same calendar-day':'部分范围 · 同历日对比'})[win.mode];
  const label=rangeOn?base+(en?' · reference ':' · 参照 ')+fmtLabel(previous.period,state.gran):base;
  return {label,mode:win.mode,current,previous,currentDays:win.currentDays,previousDays:win.previousDays,currTotal,prevTotal};
}
function deltaPercent(window){return window?PeriodCore.percentChange(window.currTotal,window.prevTotal):null;}
function windowModelTotals(row,days){
  if(!days)return row.models||{};
  const out={};days.forEach(day=>{const v=selectedDayModelTotals(day);Object.keys(v).forEach(model=>out[model]=(out[model]||0)+(v[model]||0));});return out;
}
function attributionFor(rows){
  const window=deltaWindowInfo(rows);if(!window||window.prevTotal<=0)return null;
  const active=typeof effectiveActiveModelSet==='function'?effectiveActiveModelSet():state.models;
  const models=typeof effectiveModels==='function'?effectiveModels():(DATA.models||[]);
  const parts=PeriodCore.attributionParts(windowModelTotals(window.current,window.currentDays),windowModelTotals(window.previous,window.previousDays),models.filter(model=>active.has(model)));
  return {label:window.label,currTotal:window.currTotal,prevTotal:window.prevTotal,parts};
}
function dominantShift(rows){
  const window=deltaWindowInfo(rows);if(!window||!window.prevTotal||!window.currTotal)return null;
  const shift=PeriodCore.dominantShift(windowModelTotals(window.current,window.currentDays),windowModelTotals(window.previous,window.previousDays));
  return shift&&{...shift,label:window.label};
}
function renderDominantShift(rows=selectedRows()){
  const shift=dominantShift(rows),shiftEl=document.getElementById('k-dom-shift');
  if(!shiftEl)return;
  if(shift){shiftEl.hidden=false;shiftEl.textContent=(dashboardLanguage==='en'?'Top model changed ':'主力换人 ')+pretty(shift.from)+' → '+pretty(shift.to);}
  else shiftEl.hidden=true;
}
function renderDelta(rows=selectedRows()){
  const window=deltaWindowInfo(rows),dEl=document.getElementById('k-delta');
  const d=deltaPercent(window);
  const text=window?insightDeltaText(window.currTotal,window.prevTotal):null;
  if(d!==null&&text){
    dEl.style.display='';dEl.className='delta '+(d>=0?'up':'down');
    dEl.textContent=text+' '+window.label;
    dEl.title=(dashboardLanguage==='en'?'Previous ':'上期 ')+fmt(window.prevTotal)+' → '+(dashboardLanguage==='en'?'current ':'本期 ')+fmt(window.currTotal)+' tk';
    if(dEl.__deltaValue!==undefined&&dEl.__deltaValue!==d&&!motionDisabled()){dEl.classList.remove('flash-up','flash-down');void dEl.offsetWidth;dEl.classList.add(d>dEl.__deltaValue?'flash-up':'flash-down');}
    dEl.__deltaValue=d;
  } else {dEl.style.display='none';dEl.title=window?(dashboardLanguage==='en'?'Previous period is too small for a percentage':'上期用量过少，不计算百分比'):'';dEl.__deltaValue=undefined;}
}

function completeIntervalRows(){
  const info=rangeInfo(),today=generatedDay(),since=info.since||DATA.range?.since,until=info.until||DATA.range?.until;
  return selectedRows(true).filter(row=>{
    const days=periodDays(row.period,state.gran),first=days[0],last=days[days.length-1];
    return first&&(!since||since<=first)&&(!until||until>=last)&&(!today||today>last);
  });
}
function consecutivePeriods(rows){
  return rows.every((row,index)=>{
    if(!index)return true;
    const last=periodDays(rows[index-1].period,state.gran).at(-1),next=new Date(last+'T12:00:00');
    next.setDate(next.getDate()+1);
    return localISO(next)===row.period;
  });
}
function intervalResult(){
  const {start,end,bStart}=intervalState;if(!intervalState.active||!start||!end||!bStart)return null;
  const rows=completeIntervalRows(),i=rows.findIndex(row=>row.period===start),j=rows.findIndex(row=>row.period===end),k=rows.findIndex(row=>row.period===bStart);
  if(i<0||j<i||k<=j||k+j-i>=rows.length)return null;
  const a=rows.slice(i,j+1),b=rows.slice(k,k+a.length);
  if(!consecutivePeriods(a)||!consecutivePeriods(b))return null;
  const aModels=modelTotals(a),bModels=modelTotals(b),active=effectiveActiveModelSet();
  return {a,b,aTotal:sumBy(a,'total'),bTotal:sumBy(b,'total'),parts:effectiveModels().filter(model=>active.has(model)).map(model=>({model,prev:aModels[model]||0,curr:bModels[model]||0,delta:(bModels[model]||0)-(aModels[model]||0)})).sort((x,y)=>Math.abs(y.delta)-Math.abs(x.delta)||x.model.localeCompare(y.model))};
}
function intervalPrompt(){
  if(!intervalState.active)return '';
  if(!intervalState.start)return '选择 A 起点：仅可选择完整周期';
  if(!intervalState.end)return 'A 起点 '+fmtLabel(intervalState.start,state.gran)+' · 选择 A 终点';
  if(!intervalState.bStart)return 'A 已选 '+fmtLabel(intervalState.start,state.gran)+' → '+fmtLabel(intervalState.end,state.gran)+' · 选择 B 起点（自动等长）';
  const result=intervalResult();return result?'A '+fmtLabel(result.a[0].period,state.gran)+' → '+fmtLabel(result.a.at(-1).period,state.gran)+' · B '+fmtLabel(result.b[0].period,state.gran)+' → '+fmtLabel(result.b.at(-1).period,state.gran):'B 无足够连续完整周期；重新选择 B 起点';
}
function resetInterval(keepMode=false){intervalState.active=keepMode;intervalState.start=null;intervalState.end=null;intervalState.bStart=null;intervalState.dragStart=-1;intervalState.dragEnd=-1;}
function chooseInterval(period){
  const rows=completeIntervalRows(),i=rows.findIndex(row=>row.period===period);
  if(i<0){document.getElementById('interval-prompt').textContent='该周期尚未完整，不能参与等长比较';return;}
  if(intervalState.bStart){resetInterval(true);intervalState.start=period;}
  else if(!intervalState.start)intervalState.start=period;
  else if(!intervalState.end){const j=rows.findIndex(row=>row.period===intervalState.start);if(i<j||!consecutivePeriods(rows.slice(j,i+1))){document.getElementById('interval-prompt').textContent='A 终点须在起点之后，且周期连续';return;}intervalState.end=period;}
  else {intervalState.bStart=period;if(!intervalResult()){intervalState.bStart=null;document.getElementById('interval-prompt').textContent='B 需要在 A 之后，有相同数量的连续完整周期';return;}}
  const restoreFocus=document.activeElement?.closest?.('#bar .barstack')?.dataset.period;
  renderBar();renderAttribution();renderTable();renderViewCapsule();syncViewURL();
  if(restoreFocus)[...document.querySelectorAll('#bar .barstack')].find(el=>el.dataset.period===restoreFocus)?.focus({preventScroll:true});
}
function chooseIntervalRange(first,last){
  const rows=completeIntervalRows(),i=rows.findIndex(row=>row.period===first),j=rows.findIndex(row=>row.period===last);
  if(i<0||j<i||!consecutivePeriods(rows.slice(i,j+1))){document.getElementById('interval-prompt').textContent='拖刷两端必须是连续完整周期';return;}
  resetInterval(true);intervalState.start=first;intervalState.end=last;
  const restoreFocus=document.activeElement?.closest?.('#bar .barstack')?.dataset.period;
  renderBar();renderAttribution();renderTable();renderViewCapsule();syncViewURL();
  if(restoreFocus)[...document.querySelectorAll('#bar .barstack')].find(el=>el.dataset.period===restoreFocus)?.focus({preventScroll:true});
}
function renderIntervalUI(){
  const button=document.getElementById('interval-btn');button.classList.toggle('on',intervalState.active);button.setAttribute('aria-pressed',String(intervalState.active));
  document.getElementById('interval-guide').hidden=!intervalState.active;
  document.getElementById('interval-prompt').textContent=intervalPrompt();
  const deltaTitle=document.querySelector('#delta-title .dig-label')||document.getElementById('delta-title');
  if(deltaTitle)deltaTitle.textContent=intervalState.active?'两个时段，变化从哪里来':'这一期，变化从哪里来';
}

function attributionScope(pair){
  if(pair)return {a:pair.a,b:pair.b,aDays:pair.a.flatMap(row=>periodDays(row.period,state.gran)),bDays:pair.b.flatMap(row=>periodDays(row.period,state.gran))};
  const window=deltaWindowInfo(selectedRows());
  if(!window||window.prevTotal<=0)return null;
  return {a:[window.previous],b:[window.current],aDays:window.previousDays||periodDays(window.previous.period,state.gran),bDays:window.currentDays||periodDays(window.current.period,state.gran)};
}
function deltaEvidenceWindow(model,days,modelTotal){
  const items=trailEntityEvidence('project',model,{days}),legacy=days.some(day=>DATA.day_details?.[day]?.top_cwds&&!DATA.day_details[day].cwds);
  const missing=days.some(day=>{const detail=DATA.day_details?.[day];return !detail||!(detail.cwds||detail.top_cwds);});
  return {items,total:modelTotal,retained:sumBy(items,'total'),legacy,missing};
}
function deltaEvidenceHTML(model,scope,part){
  const label=esc(pretty(model));
  const windowHTML=(title,rows,days,modelTotal)=>{
    const evidence=deltaEvidenceWindow(model,days,modelTotal),first=days[0],last=days.at(-1),periods=rows.map(row=>row.period);
    const shown=evidence.items.slice(0,5),rest=evidence.items.length-shown.length;
    const projects=shown.map(item=>'<li><button type=button class=delta-project data-delta-project="'+esc(item.id)+'"><span>'+esc(item.label)+'</span><b>'+fmt(item.total)+' Token</b><small>打开项目透镜 →</small></button></li>').join('');
    const notes=[];
    if(evidence.legacy)notes.push('部分日期仅保留 Top 项目，项目合计可能低于模型总量。');
    if(evidence.missing||(!evidence.legacy&&evidence.retained<evidence.total))notes.push('部分日期缺少项目明细，项目合计可能低于模型总量。');
    const empty=evidence.total>0?'没有项目记录；无法按项目解释该模型变化。':'该模型在此窗口没有已记录项目。';
    return '<section class=delta-evidence-window><h4>'+title+'</h4><p class=delta-evidence-range>'+esc(first===last?first:first+' → '+last)+' · '+fmt(evidence.total)+' Token 模型总量</p>'+
      '<div class=delta-periods>'+periods.map(period=>'<button type=button class=ghostbtn data-delta-period="'+esc(period)+'">'+esc(period)+' · 聚焦该期 →</button>').join('')+'</div>'+
      (projects?'<ul class=delta-projects>'+projects+'</ul>'+(rest?'<p class=delta-evidence-note>其余项目 '+rest+' 个</p>':''):'<p class=delta-evidence-note>'+empty+'</p>')+
      notes.map(note=>'<p class=delta-evidence-note>'+note+'</p>').join('')+'</section>';
  };
  return '<h3>变化证据 · 已记录项目聚合：'+label+'</h3><div class=delta-evidence-grid>'+windowHTML('A 时段项目证据',scope.a,scope.aDays,part.prev)+windowHTML('B 时段项目证据',scope.b,scope.bDays,part.curr)+'</div><p class=delta-evidence-note>项目是已记录的平行聚合，不能证明项目导致了模型变化。</p><p class=delta-evidence-note>项目透镜展示当前视图范围与全局已选模型，不自动复现 A/B 两窗或只看此模型。</p>';
}
function renderDeltaEvidence(scope,shown){
  const panel=document.getElementById('delta-evidence'),model=deltaEvidenceState.model;
  if(!scope||!shown.some(part=>part.model!=='other'&&part.model===model))deltaEvidenceState.model=null;
  if(!deltaEvidenceState.model){panel.hidden=true;panel.innerHTML='';return;}
  panel.hidden=false;panel.innerHTML=deltaEvidenceHTML(model,scope,shown.find(part=>part.model===model));
  document.querySelectorAll('#delta-list button[data-delta-model]').forEach(button=>button.setAttribute('aria-expanded',String(button.dataset.deltaModel===model)));
}
function closeDeltaEvidence(restoreFocus=false){
  const model=deltaEvidenceState.model;deltaEvidenceState.model=null;deltaEvidenceState.scope=null;
  const panel=document.getElementById('delta-evidence');panel.hidden=true;panel.innerHTML='';
  const button=[...document.querySelectorAll('#delta-list button[data-delta-model]')].find(node=>node.dataset.deltaModel===model);
  if(button){button.setAttribute('aria-expanded','false');if(restoreFocus)button.focus();}
}
function toggleDeltaEvidence(model){
  if(deltaEvidenceState.model===model){closeDeltaEvidence(true);return;}
  deltaEvidenceState.model=model;renderAttribution();
  [...document.querySelectorAll('#delta-list button[data-delta-model]')].find(node=>node.dataset.deltaModel===model)?.focus({preventScroll:true});
}
document.getElementById('section-delta').addEventListener('click',event=>{
  const model=event.target.closest('button[data-delta-model]');if(model){toggleDeltaEvidence(model.dataset.deltaModel);return;}
  const period=event.target.closest('button[data-delta-period]');if(period){if(state.focusPeriod!==period.dataset.deltaPeriod)toggleFocus(period.dataset.deltaPeriod,true);scrollToSection('section-trend');return;}
  const project=event.target.closest('button[data-delta-project]');if(project){selectedProject=project.dataset.deltaProject;scrollToSection('section-project');document.getElementById('project-select')?.focus({preventScroll:true});}
});
document.getElementById('section-delta').addEventListener('keydown',event=>{if(event.key==='Escape'&&deltaEvidenceState.model&&document.activeElement.closest('#section-delta')){event.preventDefault();closeDeltaEvidence(true);}});

function renderAttribution(){
  const pair=intervalResult(),result=intervalState.active?(pair?{label:'等长时段',currTotal:pair.bTotal,prevTotal:pair.aTotal,parts:pair.parts}:null):attributionFor(selectedRows()),list=document.getElementById('delta-list'),story=document.getElementById('delta-story'),total=document.getElementById('delta-total'),windowLabel=document.getElementById('delta-window');if(!list)return;
  renderIntervalUI();
  if(!result){closeDeltaEvidence();windowLabel.textContent=intervalState.active?intervalPrompt():costT('需要连续两期且上期 Token 大于 0','Requires two consecutive periods and a previous total above 0');total.textContent=costT('暂无可比窗口','No comparable window');story.textContent=intervalState.active?costT('仅比较同粒度、连续且完整的等长周期。','Only equal-length windows of consecutive complete periods at the same granularity can be compared.'):costT('当前范围无法形成可靠归因；切换到有连续数据的周或月再看。','This range cannot support reliable attribution. Switch to a week or month with consecutive data.');list.innerHTML='<div class=delta-empty role=listitem>'+costT('没有足够的同期数据可拆解。','Not enough comparable data to attribute.')+'</div>';return;}
  const net=result.currTotal-result.prevTotal,changed=result.parts.filter(part=>part.delta!==0),shown=changed,max=Math.max(1,...shown.map(part=>Math.abs(part.delta))),leader=changed[0],scope=attributionScope(pair),scopeKey=scope?JSON.stringify([state.gran,[...state.models].sort(),scope.aDays,scope.bDays]):null;
  const otherPart=result.parts.find(part=>part.model==='other'),before=scope?otherModelTotals(scope.aDays):{},after=scope?otherModelTotals(scope.bDays):{};
  const overflowNames=[...new Set([...Object.keys(before),...Object.keys(after)])].sort((a,b)=>Math.abs((after[b]||0)-(before[b]||0))-Math.abs((after[a]||0)-(before[a]||0))||a.localeCompare(b));
  const beforeRest=otherPart?otherPart.prev-sumWhere(Object.values(before),value=>value):0,afterRest=otherPart?otherPart.curr-sumWhere(Object.values(after),value=>value):0;
  if(deltaEvidenceState.scope!==scopeKey){deltaEvidenceState.model=null;deltaEvidenceState.scope=scopeKey;}
  windowLabel.textContent=pair?'A '+pair.a[0].period+' → '+pair.a.at(-1).period+' ('+pair.a.length+(dashboardLanguage==='en'?' periods) · B ':' 期) · B ')+pair.b[0].period+' → '+pair.b.at(-1).period+' ('+pair.b.length+(dashboardLanguage==='en'?' periods) · ':' 期) · ')+fmt(result.prevTotal)+' vs '+fmt(result.currTotal):result.label+(dashboardLanguage==='en'?' · current ':' · 当前 ')+fmt(result.currTotal)+(dashboardLanguage==='en'?' vs previous ':' vs 上期 ')+fmt(result.prevTotal);total.innerHTML='<b>'+(net>0?'+':'')+fmt(net)+'</b><span> Token</span>';
  story.textContent=leader?(pretty(leader.model)+(dashboardLanguage==='en'?' drove the largest change, ':' 是最大变化来源，')+(leader.delta>=0?(dashboardLanguage==='en'?'adding ':'增加 '):(dashboardLanguage==='en'?'dropping ':'减少 '))+fmt(Math.abs(leader.delta))+' Token'+(dashboardLanguage==='en'?'; all models ':'；全部模型合计')+(net>=0?(dashboardLanguage==='en'?'added ':'增加 '):(dashboardLanguage==='en'?'dropped ':'减少 '))+fmt(Math.abs(net))+(dashboardLanguage==='en'?'.':'。')):(dashboardLanguage==='en'?'All models ':'各模型与')+(pair?(dashboardLanguage==='en'?'window A':'A 时段'):(dashboardLanguage==='en'?'the prior comparison window':'上一比较窗口'))+(dashboardLanguage==='en'?' are unchanged.':'持平。');
  const rowHTML=part=>{const width=Math.abs(part.delta)/max*50,side=part.delta>=0?'pos':'neg',color=modelColor(part.model),name=pretty(part.model),content='<span class=delta-name><i style="background:'+esc(color)+'"></i><span title="'+esc(name)+'">'+esc(name)+'</span></span><span class=delta-track><i class=delta-zero></i><b style="width:'+width.toFixed(1)+'%;--delta-color:'+esc(color)+'"></b></span><span class=delta-value>'+(part.delta>0?'+':'')+fmt(part.delta)+'</span>';return part.model==='other'?'<div role=listitem class="delta-row '+side+'">'+content+'</div>':'<div role=listitem><button type=button class="delta-row '+side+'" data-delta-model="'+esc(part.model)+'" aria-label="'+esc(name)+' · 查看项目证据" aria-controls=delta-evidence aria-expanded=false>'+content+'</button></div>';};
  const overflowHTML=otherPart&&overflowNames.length?'<div role=listitem><details class=delta-other-details><summary>'+(dashboardLanguage==='en'?'Models within Other':'Other 内具体模型')+' · '+overflowNames.length+'</summary><p class=delta-evidence-note>'+(dashboardLanguage==='en'?'These totals share the Other chart color. Project totals are only available for the combined bucket; parallel aggregates do not prove causality.':'这些用量共用 Other 图表颜色；项目仅有合并值，并行聚合不能证明因果。')+'</p><div class=delta-other-scroll><table><thead><tr><th>'+(dashboardLanguage==='en'?'Model':'模型')+'</th><th>A · Token</th><th>B · Token</th><th>'+(dashboardLanguage==='en'?'Change':'变化')+'</th></tr></thead><tbody>'+overflowNames.map(name=>'<tr><th scope=row>'+esc(name)+'</th><td>'+fmt(before[name]||0)+'</td><td>'+fmt(after[name]||0)+'</td><td>'+((after[name]||0)>(before[name]||0)?'+':'')+fmt((after[name]||0)-(before[name]||0))+'</td></tr>').join('')+(beforeRest||afterRest?'<tr><th scope=row>'+(dashboardLanguage==='en'?'Unidentified remainder':'未识别的剩余量')+'</th><td>'+fmt(beforeRest)+'</td><td>'+fmt(afterRest)+'</td><td>'+(afterRest>beforeRest?'+':'')+fmt(afterRest-beforeRest)+'</td></tr>':'')+'</tbody></table></div></details></div>':'';
  const listOpen=!!list.querySelector('.delta-other-details[open]');
  list.innerHTML=shown.map(part=>rowHTML(part)).join('')+overflowHTML||'<div class=delta-empty role=listitem>'+costT('各模型与上一比较窗口持平。','All models are unchanged from the previous comparison window.')+'</div>';
  if(listOpen)list.querySelector('.delta-other-details')?.setAttribute('open','');
  renderDeltaEvidence(scope,shown);
}

function forecastForLatestMonth(rows){
  if(state.gran!=='month'||state.focusPeriod||rangeActive()||!rows.length)return null;
  const last=rows[rows.length-1],generated=generatedDay()||'',month=generated.slice(0,7);
  if(!generated||last.period!==month)return null;
  const until=DATA.range?.until;if(until&&until<generated)return null;
  const coveredDay=Number(generated.slice(8,10)),[yy,mm]=last.period.split('-').map(Number),dim=new Date(yy,mm,0).getDate(),day=Math.max(1,Math.min(dim,coveredDay||1));
  if(day>=dim)return null;
  return {total:Math.round(last.total/day*dim),progress:Math.round(day/dim*100)};
}

function renderKPI(){
  const rows=selectedRows();
  const total=sumBy(rows,'total'); lastTotal=total;
  const calls=sumBy(rows,'calls');
  const mtot=modelTotals(rows);
  const expandedMtot={};
  let expandedCount=0;
  Object.entries(mtot).forEach(([m,v])=>{
    if(v<=0)return;
    if(m==='other'){
      const {named,residual}=otherModelBreakdown(true);
      if(named.length){
        named.forEach(([name,subVal])=>{if(subVal>0){expandedMtot[name]={key:'other',label:name,value:subVal};expandedCount++;}});
        if(residual>0){expandedMtot['__residual__']={key:'other',label:pretty(m),value:residual};expandedCount++;}
        return;
      }
    }
    expandedMtot[m]={key:m,label:pretty(m),value:v};expandedCount++;
  });
  const domObj=Object.values(expandedMtot).sort((a,b)=>b.value-a.value)[0]||null;
  const dom=domObj?domObj.label:'—';
  animateNum(document.getElementById('k-total'), total, 600, human);
  document.getElementById('k-total-exact').textContent=fmt(total);
  document.getElementById('k-total-u').textContent = 'tk · 紧凑显示';
  animateNum(document.getElementById('k-calls'), calls, 500);
  animateNum(document.getElementById('k-models'), expandedCount, 400);
  document.getElementById('k-dom').textContent = dom;
  const domShare=domObj&&total>0?pct(domObj.value,total):'';
  document.getElementById('k-dom-share').textContent = domShare;
  document.getElementById('k-dom-share-fill').style.width = domShare;
  // 主力卡色点与模型身份色对齐；无数据时隐藏
  const domDot=document.getElementById('k-dom-dot');
  if(domDot){domDot.hidden=!domObj;domDot.style.background=domObj?modelColor(domObj.key):'';}
  renderDominantShift(rows);
  // 完整周期做整期环比；进行中的周/月只比较双方相同数量的完整天。
  renderDelta(rows);
  // 缓存命中：cache_read 占当前 Token 总量的比例；下方显示读取量，不推断货币节省
  const detail=focusDetail();
  const cr=detail?detail.cache_read:selectedCacheRead(), hit=total?(cr/total*100):0;
  animateNum(document.getElementById('k-cache-pct'), Math.round(hit), 500);
  document.getElementById('k-saved').textContent = human(cr)+' tk';
  setTimeout(()=>{ document.getElementById('gauge-fill').style.width=Math.min(100,hit).toFixed(1)+'%'; }, 60);
  // 本月预测：按已过天数速率推算月末
  const fEl=document.getElementById('k-forecast'),forecast=forecastForLatestMonth(rows);
  if(forecast){fEl.style.display='';fEl.textContent='预计月末 '+human(forecast.total)+' tk · '+forecast.progress+'%进度';}
  else fEl.style.display='none';
  renderSpark(rows);
}

/* 总量 KPI 里的迷你折线（最近若干期） */
function renderSpark(rows){
  const svg=document.getElementById('spark');
  const vals=rows.slice(-16).map(r=>r.total);
  if(vals.length<2){ svg.innerHTML=''; return; }
  const W=96,H=30,max=Math.max(...vals),min=Math.min(...vals),sp=(max-min)||1;
  const pts=vals.map((v,i)=>[ (i/(vals.length-1))*W, H-3-((v-min)/sp)*(H-6) ]);
  const line='M'+pts.map(p=>p[0].toFixed(1)+' '+p[1].toFixed(1)).join('L');
  const area=line+` L ${W} ${H} L 0 ${H} Z`;
  const last=pts[pts.length-1];
  svg.setAttribute('viewBox',`0 0 ${W} ${H}`);
  svg.innerHTML=`<path d="${area}" fill="var(--accent-soft)"/><path d="${line}" fill="none" stroke="var(--accent-2)" stroke-width="1.5" stroke-linejoin="round" stroke-linecap="round"/><circle cx="${last[0].toFixed(1)}" cy="${last[1].toFixed(1)}" r="2" fill="var(--accent)"/>`;
}

let barCursor=0,momentCursor=0;
function trendPeriodIndex(clientX,left,width,count){
  if(!Number.isFinite(clientX)||!Number.isFinite(left)||!Number.isFinite(width)||width<=0||count<=0)return -1;
  return Math.max(0,Math.min(count-1,Math.floor((clientX-left)/width*count)));
}
function trendPreviewCopy(row){
  if(!row)return '';
  const dom=topModelOf(row.models);
  return fmtLabel(row.period,state.gran)+' · '+fmt(row.total)+' Token'+(dom?' · 主力 '+pretty(dom[0])+' '+pct(dom[1],row.total):'');
}
function scrubRow(){return scrubState.index<0?null:selectedRows(true)[scrubState.index]||null;}
function renderScrubPreview(announce=false){
  const rows=selectedRows(true),row=scrubRow(),previewPeriod=row?.period||null;
  if(row){
    const stacks=document.querySelectorAll('#bar .barstack');
    stacks.forEach((el,index)=>{const preview=index===scrubState.index;el.classList.toggle('scrub-preview',preview);el.classList.toggle('scrub-away',!preview);if(preview)el.setAttribute('aria-current','true');else el.removeAttribute('aria-current');});
    document.querySelectorAll('#tbody tr.row-linked').forEach(tr=>{if(tr.dataset.period!==previewPeriod)tr.classList.remove('row-linked');});
    document.querySelectorAll('#tbody tr[data-period]').forEach(tr=>{if(tr.dataset.period===previewPeriod)tr.classList.add('row-linked');});
  }else{
    document.querySelectorAll('#bar .barstack.scrub-preview,#bar .barstack.scrub-away,#bar .barstack[aria-current]').forEach(el=>{el.classList.remove('scrub-preview','scrub-away');el.removeAttribute('aria-current');});
    document.querySelectorAll('#tbody tr.row-linked').forEach(tr=>tr.classList.remove('row-linked'));
  }
  const readout=document.getElementById('trend-readout');
  const hint=document.getElementById('bar-hint'),status=document.getElementById('scrub-status'),probe=document.getElementById('time-probe');
  if(row){const copy=trendPreviewCopy(row),action=intervalState.active?' · Enter / Space / 点击选择区间':' · Enter / Space / 点击提交';hint.textContent=copy+action;if(readout)readout.textContent=copy;status.textContent=announce?'预览 '+copy+(intervalState.active?'。按提示选择 A/B 周期。':'。提交后进入时光探针。'):'';probe.classList.add('scrubbing');probe.dataset.scrubPeriod=previewPeriod;document.getElementById('probe-copy').innerHTML='<b>正在预览 '+esc(fmtLabel(row.period,state.gran))+'</b> · '+human(row.total)+(intervalState.active?' tk · 点柱或按 Enter 选择时段':' tk · 松开仍为预览，点击或按 Enter 提交');const pulse=document.getElementById('status-pulse'),pulseText=document.getElementById('status-text');pulse.classList.remove('warming','steady','cooling');pulse.classList.add('scrub-preview');pulseText.textContent='预览 '+fmtLabel(row.period,state.gran);pulse.title=copy+' · 尚未提交';}
  else {hint.textContent=intervalState.active?rows.length+' 期 · 点柱选 A 起/终、B 起 · 可横向拖刷 A · Esc 退出':rows.length+' 期 · 拖动或用方向键预览 · Enter / Space / 点击提交';if(readout)readout.textContent='';status.textContent='';probe.classList.remove('scrubbing');delete probe.dataset.scrubPeriod;renderProbe();}
}
function setScrubPreview(index,source='pointer',focus=false,announce=false){
  if(tableFocus.suppressPreview)return false;
  const rows=selectedRows(true);if(!rows.length)return false;index=Math.max(0,Math.min(rows.length-1,Number(index)||0));const changed=scrubState.index!==index||scrubState.source!==source;scrubState.index=index;scrubState.period=rows[index].period;scrubState.source=source;barCursor=index;document.querySelectorAll('#bar .barstack[tabindex="0"]').forEach(el=>el.setAttribute('tabindex','-1'));const activeStack=document.querySelector('#bar .barstack[data-index="'+index+'"]');if(activeStack)activeStack.setAttribute('tabindex','0');renderScrubPreview(announce&&changed);if(focus)activeStack?.focus({preventScroll:true});return changed;
}
function clearScrub(reason='',announce=false){
  const had=!!scrubState.period;if(scrubState.raf){cancelAnimationFrame(scrubState.raf);scrubState.raf=0;}scrubState.pendingIndex=null;scrubState.period=null;scrubState.index=-1;scrubState.source=null;scrubState.pointerId=null;scrubState.intent=null;scrubState.dragged=false;renderScrubPreview(false);if(had)renderStatusPulse();if(announce&&reason)document.getElementById('scrub-status').textContent=reason;
}
function queueScrubPreview(index,source='pointer'){scrubState.pendingIndex=index;if(scrubState.raf)return;scrubState.raf=requestAnimationFrame(()=>{scrubState.raf=0;const next=scrubState.pendingIndex;scrubState.pendingIndex=null;if(next!=null&&!(tableFocus.suppressPreview&&source==='pointer'))setScrubPreview(next,source,false,false);});}
function commitScrub(period=scrubState.period,restoreBar=false){if(!period)return;clearScrub();toggleFocus(period,restoreBar);}
function describeBar(el,focus=true){
  const i=Number(el.dataset.index||0);setScrubPreview(i,'keyboard',focus,true);
}
function periodForMoment(day,gran){return projectPeriod(day,gran);}
function momentEventsForRows(rows,events=buildMomentEvents()){const grouped={},sep=typeof dashboardLanguage!=='undefined'&&dashboardLanguage==='en'?'; ':'；';events.forEach(event=>{const period=periodForMoment(event.day,state.gran);if(!rows.some(row=>row.period===period))return;(grouped[period]||(grouped[period]=[])).push(event);});return Object.entries(grouped).map(([period,events])=>({period,day:events[events.length-1].day,events,label:events.map(event=>event.label).join(' · '),description:events.map(event=>event.description).join(sep)})).sort((a,b)=>a.period.localeCompare(b.period));}
function describeMoment(el,focus=true){const marker=el.__moment;if(!marker)return;const markers=[...document.querySelectorAll('#bar .moment-marker')],index=markers.indexOf(el);momentCursor=Math.max(0,index);markers.forEach((item,i)=>item.setAttribute('tabindex',i===momentCursor?'0':'-1'));document.getElementById('bar-hint').textContent=(typeof dashboardLanguage!=='undefined'&&dashboardLanguage==='en'?'◆ Data moment · '+marker.description+' · Enter to inspect ':'◆ 数据时刻 · '+marker.description+' · Enter 回看 ')+marker.day;if(focus)el.focus();}
function handleMomentKey(e,markers,index){if(e.key==='ArrowRight'||e.key==='ArrowLeft'){e.preventDefault();const next=Math.max(0,Math.min(markers.length-1,index+(e.key==='ArrowRight'?1:-1)));describeMoment(markers[next]);return true;}if(e.key==='Home'||e.key==='End'){e.preventDefault();describeMoment(markers[e.key==='Home'?0:markers.length-1]);return true;}if(e.key==='Enter'||e.key===' '){e.preventDefault();focusMomentDay(markers[index].__moment.day);return true;}return false;}
function barAnnotationLayout(barTop,compareTop){return {peak:Math.max(24,barTop-7),value:Math.max(24,barTop-6),delta:Math.max(9,compareTop-21)};}
function peakPeriod(){const rows=completeIntervalRows();return rows.reduce((best,row)=>!best||row.total>best.total?row:best,null)?.period||null;}
function renderPeakProfile(){
  const card=document.getElementById('peak-profile'),button=document.getElementById('peak-btn');
  const rows=selectedRows(true),index=rows.findIndex(row=>row.period===peakState.period),row=rows[index],open=!!row&&completeIntervalRows().some(item=>item.period===row.period);
  card.hidden=!open;button.setAttribute('aria-expanded',String(open));button.classList.toggle('on',open);button.disabled=!peakPeriod()&&!open;
  if(!open)return;
  const previous=index>0&&consecutivePeriods(rows.slice(index-1,index+1))&&completeIntervalRows().some(r=>r.period===rows[index-1].period)?rows[index-1]:null;
  const prevDelta=previous?row.total-previous.total:null,models=sortedModels(row.models,true),days=periodDays(row.period,state.gran),hours=Array(24).fill(0);
  const activeModels=typeof effectiveActiveModelSet==='function'?effectiveActiveModelSet():state.models;
  days.forEach(day=>{const detail=DATA.day_details?.[day];Object.entries(detail?.hourly_models||{}).forEach(([model,values])=>{if(activeModels.has(model))values.forEach((value,h)=>hours[h]+=value||0);});});
  const hour=peakHourOf(hours),hourTotal=hour>=0?hours[hour]:0,projects=aggregateEntities(days,'project',3),modelRows=models.map(([model,value])=>'<li><i class=peak-dot style="background:'+esc(modelColor(model))+'"></i>'+esc(pretty(model))+' <b>'+fmt(value)+'</b> Token</li>').join('');
  const projectRows=projects.map(item=>'<li>'+esc(item[0])+' · '+fmt(item[1])+' Token</li>').join('');
  document.getElementById('peak-heading').textContent='峰值剖面 · '+fmtLabel(row.period,state.gran);
  document.getElementById('peak-content').innerHTML='<p class=peak-lead><b>'+fmt(row.total)+' Token</b>'+ (previous?' · 前一期 '+fmt(previous.total)+' · '+(prevDelta>=0?'+':'')+fmt(prevDelta):' · 无完整相邻前期可比')+'</p><div class=peak-columns><div><h4>模型构成</h4><ul>'+ (modelRows||'<li>当前筛选无模型用量</li>')+'</ul></div><div><h4>可用证据</h4><p>'+(hourTotal?'日内最高小时 '+String(hour).padStart(2,'0')+':00 · '+fmt(hourTotal)+' Token（按日期聚合）':'暂无小时明细')+'</p><ul>'+(projectRows||'<li>暂无项目明细</li>')+'</ul></div></div><p class=sub>仅展示已记录的聚合，不代表异常或故障；项目列表可能只包含保留的部分项目。</p>';
}
function closePeakProfile(restore=false){const period=peakState.period,opener=peakState.opener;peakState.period=null;peakState.opener=null;renderPeakProfile();renderBar();renderViewCapsule();syncViewURL();if(restore)(opener?.isConnected?opener:[...document.querySelectorAll('#bar .barstack')].find(el=>el.dataset.period===period))?.focus({preventScroll:true});}
function openPeakProfile(period,opener){if(!period||!completeIntervalRows().some(row=>row.period===period))return;resetInterval();peakState.period=period;peakState.opener=opener||null;clearScrub();renderAttribution();renderPeakProfile();renderBar();renderViewCapsule();syncViewURL();document.getElementById('peak-heading').focus({preventScroll:true});}

function renderBar(){
  const rows=selectedRows(true);
  const events=buildMomentEvents();
  const moments=momentEventsForRows(rows,events),momentByPeriod=Object.fromEntries(moments.map(moment=>[moment.period,moment]));
  const W=1040,H=340,padL=56,padR=18,padT=34;
  const plotW=W-padL-padR;
  const n=Math.max(1,rows.length), step=plotW/n;
  // 每根柱都标日期：少→横排，中→斜排(-45)，密→竖排(-90)；超长序列(>180)抽稀不可见 x 轴标签并改用共享 tooltip，避免 SVG DOM 爆炸
  const dense=rows.length>180;
  const ang = n<=10 ? 0 : step>=26 ? -45 : -90;
  const labelPad = ang===0 ? 40 : ang===-90 ? 48 : 56;
  const railH=moments.length?20:0,padB=labelPad+railH;
  const plotH=H-padT-padB;
  const compared=compareActive()?rows.map((r,i)=>i?rows[i-1].total:0):[];
  const interval=intervalResult(),aPeriods=new Set(interval?.a.map(row=>row.period)||[]),bPeriods=new Set(interval?.b.map(row=>row.period)||[]),pendingA=intervalState.active&&intervalState.start&&intervalState.end?completeIntervalRows().filter(row=>row.period>=intervalState.start&&row.period<=intervalState.end).map(row=>row.period):[];
  const vmax=Math.max(1, ...rows.map(r=>r.total), ...compared);
  // 整图锁定单一单位，避免 y 轴/标签混用不同数量级造成歧义
  const U = compactUnitSpec(vmax);
  const vfmt = nn => formatCompact(nn, U);
  const bw=Math.max(3,Math.min(40,step*0.46));
  const showVal = n<=12;
  const p=['<svg viewBox="0 0 '+W+' '+H+'" class="chart" preserveAspectRatio="xMidYMid meet">'];
  if(dense) p.push('<title id="bar-shared-title"></title>');
  for(let i=0;i<=4;i++){
    const frac=i/4, y=padT+plotH*(1-frac), val=Math.round(vmax*frac);
    p.push('<line class="grid-l" x1="'+padL+'" y1="'+y.toFixed(1)+'" x2="'+(W-padR)+'" y2="'+y.toFixed(1)+'"/>');
    if(i>0) p.push('<text x="'+(padL-8)+'" y="'+(y+3.5).toFixed(1)+'" text-anchor="end" class="tick">'+vfmt(val)+'</text>');
  }
  p.push('<line class="axis" x1="'+padL+'" y1="'+(padT+plotH).toFixed(1)+'" x2="'+(W-padR)+'" y2="'+(padT+plotH).toFixed(1)+'"/>');
  const en=dashboardLanguage==='en';
  if(rows.length===0){ p.push('<text x="'+(W/2)+'" y="'+(H/2)+'" text-anchor="middle" class="tick">'+(en?'No data':'无数据')+'</text></svg>'); document.getElementById('bar').innerHTML=p.join(''); return; }
  const _vals=rows.map(r=>r.total);
  const mean=sumList(_vals)/_vals.length;
  const markedPeak=peakPeriod();
  const peakI=rows.findIndex(row=>row.period===markedPeak);
  const activeModels=effectiveActiveModelSet();
  const labelStride=dense?Math.max(1,Math.ceil(rows.length/Math.max(2,Math.floor(plotW/48)))):1;
  let lastLabelI=-1;
  rows.forEach((r,i)=>{
    const x=padL+step*i+(step-bw)/2;
    p.push('<rect class="bar-track" x="'+x.toFixed(1)+'" y="'+padT.toFixed(1)+'" width="'+bw.toFixed(1)+'" height="'+plotH.toFixed(1)+'" rx="4"/>');
    if(compareActive()&&i>0){
      const pv=rows[i-1].total, gh=(pv/vmax)*plotH, gy=padT+plotH-gh;
      p.push('<rect class="ghostbar" x="'+(x-3).toFixed(1)+'" y="'+gy.toFixed(1)+'" width="'+(bw+6).toFixed(1)+'" height="'+gh.toFixed(1)+'" rx="5"'+(dense?'/>':('><title>'+(en?'Prior period ':'上一期 ')+esc(rows[i-1].period)+' · '+fmt(pv)+' tk</title></rect>')));
    }
    let segs=''; let y0=padT+plotH;
    activeModels.forEach(m=>{ const v=r.models[m]||0; if(v<=0) return;
      if(m==='other'){
        const {named,residual}=otherSubBreakdownForPeriod(r.period,state.gran,v,true);
        const parts=[...named.map(([name,val])=>({name,val,isResidual:false}))];
        if(residual>0)parts.push({name:dashboardLanguage==='en'?'Unidentified remainder':'未识别的剩余量',val:residual,isResidual:true});
        if(parts.length){
          const fullH=(v/vmax)*plotH,gap=parts.length>1?2:0,totalGap=gap*(parts.length-1),availH=Math.max(1,fullH-totalGap);
          let curY=y0;
          parts.forEach((part,idx)=>{
            const partH=Math.max(0.8,(part.val/v)*availH);
            const py=curY-partH;
            if(dense){
              segs+='<rect class="seg model-mark other-sub-seg" data-model="other" data-other-model="'+esc(part.name)+'"'+dataSignalAttrs('model','other',part.name,part.val,'trend',false)+' x="'+x.toFixed(1)+'" y="'+py.toFixed(1)+'" width="'+bw.toFixed(1)+'" height="'+partH.toFixed(1)+'" rx="2" fill="'+modelColor('other')+'"/>';
            }else{
              const sources=part.isResidual?[]:otherModelSources(part.name);
              const srcLabel=sources.length?' ('+sources.join(', ')+')':'';
              segs+='<rect class="seg model-mark other-sub-seg" data-model="other" data-other-model="'+esc(part.name)+'"'+dataSignalAttrs('model','other',part.name,part.val,'trend',false)+' x="'+x.toFixed(1)+'" y="'+py.toFixed(1)+'" width="'+bw.toFixed(1)+'" height="'+partH.toFixed(1)+'" rx="2" fill="'+modelColor('other')+'"><title>'+esc(r.period)+' · '+esc(part.name+srcLabel)+': '+fmt(part.val)+' ('+pct(part.val,r.total)+')</title></rect>';
            }
            curY=py-(idx<parts.length-1?gap:0);
          });
          y0-=fullH;
          return;
        }
      }
      const h=(v/vmax)*plotH, y=y0-h;
      segs+='<rect class="seg model-mark" data-model="'+esc(m)+'"'+dataSignalAttrs('model',m,pretty(m),v,'trend',false)+' x="'+x.toFixed(1)+'" y="'+y.toFixed(1)+'" width="'+bw.toFixed(1)+'" height="'+h.toFixed(1)+'" rx="2" fill="'+modelColor(m)+'"'+(dense?'/>':('><title>'+esc(r.period)+' · '+esc(pretty(m))+': '+fmt(v)+' ('+pct(v,r.total)+')</title></rect>'));
      y0-=h;
    });
    const barTop=padT+plotH-r.total/vmax*plotH;
    const annotation=barAnnotationLayout(barTop,compareActive()&&i>0?padT+plotH-Math.max(r.total,rows[i-1].total)/vmax*plotH:barTop);
    const isPeak = peakI>=0 && rows.length>1 && i===peakI && !state.focusPeriod;
    const isFocus=state.focusPeriod===r.period;
    const aria=en?(fmtLabel(r.period,state.gran)+', '+fmt(r.total)+' Tokens'+(isPeak?', peak':'')+(isFocus?', current time probe':'')+', press Enter to inspect'):(fmtLabel(r.period,state.gran)+'，'+fmt(r.total)+' Token'+(isPeak?'，峰值':'')+(isFocus?'，当前时光探针':'')+'，按 Enter 回看');
    const selection=aPeriods.has(r.period)?' interval-a':bPeriods.has(r.period)?' interval-b':pendingA.includes(r.period)||r.period===intervalState.start?' interval-a':'';
    const selLabel=selection?(en?(selection===' interval-b'?', B window':', A window'):('，已选 '+(selection===' interval-b'?'B':'A')+' 时段')):'';
    const barStagger=motionDisabled()||document.documentElement.dataset.motion==='low'?0:Math.min(i*28,260);
    p.push('<g class="barstack'+(isPeak?' peak':'')+(isFocus?' focused':'')+(state.focusPeriod&&!isFocus?' muted':'')+selection+(peakState.period===r.period?' peak-open':'')+'" data-period="'+esc(r.period)+'" data-index="'+i+'"'+dataSignalAttrs('period',r.period,fmtLabel(r.period,state.gran),r.total,'trend',false)+' tabindex="'+(i===Math.min(barCursor,rows.length-1)?'0':'-1')+'" role="button" aria-label="'+esc(aria+selLabel)+'" style="animation-delay:'+barStagger+'ms"><rect class="bar-focus" x="'+(padL+step*i+2).toFixed(1)+'" y="'+(padT+1).toFixed(1)+'" width="'+Math.max(1,step-4).toFixed(1)+'" height="'+(plotH+padB-2).toFixed(1)+'" rx="6"/>'+segs+'</g>');
    if(isPeak&&!state.focusPeriod){
      p.push('<text class="peak-flag" x="'+(x+bw/2).toFixed(1)+'" y="'+annotation.peak.toFixed(1)+'" text-anchor="middle">'+(dashboardLanguage==='en'?'▲ Peak ':'▲峰值 ')+vfmt(r.total)+'</text>');
    } else if(showVal){
      p.push('<text class="vlabel" x="'+(x+bw/2).toFixed(1)+'" y="'+annotation.value.toFixed(1)+'" text-anchor="middle">'+vfmt(r.total)+'</text>');
    }
    if(compareActive()&&i>0&&rows[i-1].total>0&&n<=18){
      const d=(r.total-rows[i-1].total)/rows[i-1].total*100;
      p.push('<text class="delta-tag" x="'+(x+bw/2).toFixed(1)+'" y="'+annotation.delta.toFixed(1)+'" text-anchor="middle">'+(d>=0?'+':'')+d.toFixed(0)+'%</text>');
    }
    const lx=padL+step*i+step/2;
    const moment=momentByPeriod[r.period];
    const showXLabel=!dense||i%labelStride===0||(i===rows.length-1&&(i-lastLabelI)*step>=24);
    if(showXLabel){
      lastLabelI=i;
      let ly, anchor, tr;
      if(ang===0){ ly=H-labelPad+18; anchor='middle'; tr=''; }
      else if(ang===-45){ ly=H-labelPad+30; anchor='end'; tr='transform="rotate(-45 '+lx.toFixed(1)+' '+ly.toFixed(1)+')"'; }
      else { ly=H-8; anchor='start'; tr='transform="rotate(-90 '+lx.toFixed(1)+' '+ly.toFixed(1)+')"'; }
      p.push('<text x="'+lx.toFixed(1)+'" y="'+ly.toFixed(1)+'" text-anchor="'+anchor+'" class="xlabel" '+tr+'>'+esc(fmtLabel(r.period,state.gran))+'</text>');
    }
    p.push('<rect class="bar-hit" data-period="'+esc(r.period)+'" data-index="'+i+'" x="'+(padL+step*i).toFixed(1)+'" y="'+padT+'" width="'+step.toFixed(1)+'" height="'+(plotH+padB).toFixed(1)+'"'+(dense?'/>':('><title>'+(en?'Click to inspect ':'点击提交回看 ')+esc(r.period)+'</title></rect>')));
    if(moment){const mi=moments.indexOf(moment),hitW=Math.min(step,44),hitX=lx-hitW/2; p.push('<rect class="moment-target" data-moment-day="'+esc(moment.day)+'" x="'+hitX.toFixed(1)+'" y="'+(padT+plotH).toFixed(1)+'" width="'+hitW.toFixed(1)+'" height="20" rx="6"/><g class="moment-marker'+(moment.events.length>1?' merged':'')+'" data-i18n-skip data-moment-period="'+esc(r.period)+'" data-moment-day="'+esc(moment.day)+'" tabindex="'+(mi===Math.min(momentCursor,moments.length-1)?'0':'-1')+'" '+(en?'role="button" aria-label="Data moment, '+esc(moment.label)+'; press Enter to inspect '+esc(moment.day)+'"':'role="button" aria-label="数据时刻，'+esc(moment.label)+'，按 Enter 回看 '+esc(moment.day)+'"')+'><line x1="'+lx.toFixed(1)+'" y1="'+(padT+plotH+4).toFixed(1)+'" x2="'+lx.toFixed(1)+'" y2="'+(padT+plotH+12).toFixed(1)+'"/><circle cx="'+lx.toFixed(1)+'" cy="'+(padT+plotH+8).toFixed(1)+'" r="'+(moment.events.length>1?'4':'3')+'"><title>'+esc(moment.description)+'</title></circle></g>');}
  });
  if(rows.length>1 && mean>0){
    const my=padT+plotH-(mean/vmax)*plotH;
    p.push('<line class="mean-line" x1="'+padL+'" y1="'+my.toFixed(1)+'" x2="'+(W-padR)+'" y2="'+my.toFixed(1)+'"/>');
    p.push('<text class="mean-lab" x="'+(W-padR-2)+'" y="'+(my-4).toFixed(1)+'" text-anchor="end">μ '+vfmt(mean)+'</text>');
  }
  p.push('</svg>');
  const box=document.getElementById('bar');box.innerHTML=p.join('');renderScrubPreview(false);
  const trendTarget=target=>target?.closest?.('.barstack,.bar-hit'),periodFromTarget=target=>trendTarget(target)?.dataset.period||null,indexFromTarget=target=>{const el=trendTarget(target);if(!el)return -1;if(el.dataset.index!=null)return Number(el.dataset.index);return rows.findIndex(row=>row.period===el.dataset.period);};
  const sharedTitle=dense?box.querySelector('#bar-shared-title'):null;
  box.onpointerover=dense&&sharedTitle?e=>{
    const el=trendTarget(e.target);if(!el){sharedTitle.textContent='';return;}
    const idx=indexFromTarget(el);if(idx<0||idx>=rows.length){sharedTitle.textContent='';return;}
    const row=rows[idx];
    const seg=e.target?.closest?.('.seg');
    if(seg){
      const m=seg.dataset.model,otherName=seg.dataset.otherModel;
      if(m==='other'&&otherName){
        const val=Number(seg.dataset.signalValue||0);
        const sources=otherModelSources(otherName);
        const srcLabel=sources.length?' ('+sources.join(', ')+')':'';
        sharedTitle.textContent=row.period+' · '+otherName+srcLabel+': '+fmt(val)+' ('+pct(val,row.total)+')';
        return;
      }
      if(m){
        const val=row.models[m]||0;
        sharedTitle.textContent=row.period+' · '+pretty(m)+': '+fmt(val)+' ('+pct(val,row.total)+')';
        return;
      }
    }
    const dom=topModelOf(row.models);
    sharedTitle.textContent=en
      ?(fmtLabel(row.period,state.gran)+' · '+fmt(row.total)+' Tokens'+(dom?' · Top '+pretty(dom[0])+' '+pct(dom[1],row.total):''))
      :(fmtLabel(row.period,state.gran)+' · '+fmt(row.total)+' Token'+(dom?' · 主力 '+pretty(dom[0])+' '+pct(dom[1],row.total):''));
  }:null;
  box.onpointerout=dense&&sharedTitle?e=>{if(!box.contains(e.relatedTarget))sharedTitle.textContent='';}:null;
  box.onfocusin=e=>{const stack=e.target.closest('.barstack');if(stack)setScrubPreview(Number(stack.dataset.index||0),'keyboard',false,true);};
  box.onfocusout=e=>{if(e.relatedTarget&&!box.contains(e.relatedTarget))clearScrub('预览已清除',true);};
  box.onkeydown=e=>{const stack=e.target.closest('.barstack');if(!stack)return;const current=scrubState.index>=0?scrubState.index:Number(stack.dataset.index||0);if(e.key==='ArrowRight'||e.key==='ArrowLeft'){e.preventDefault();setScrubPreview(current+(e.key==='ArrowRight'?1:-1),'keyboard',true,true);}else if(e.key==='Home'||e.key==='End'){e.preventDefault();setScrubPreview(e.key==='Home'?0:rows.length-1,'keyboard',true,true);}else if((e.key==='p'||e.key==='P')&&stack.dataset.period===peakPeriod()){e.preventDefault();openPeakProfile(stack.dataset.period,stack);}else if(e.key==='Enter'||e.key===' '){e.preventDefault();const period=scrubState.source==='keyboard'?scrubState.period||stack.dataset.period:stack.dataset.period;if(intervalState.active)chooseInterval(period);else commitScrub(period,true);}};
  box.onclick=e=>{const marker=e.target.closest('.moment-marker'),target=e.target.closest('.moment-target');if(marker||target){e.stopPropagation();clearScrub();focusMomentDay((marker||target).dataset.momentDay);return;}const period=periodFromTarget(e.target);if(!period)return;if(performance.now()<scrubState.suppressClickUntil){e.preventDefault();e.stopPropagation();return;}e.preventDefault();if(intervalState.active)chooseInterval(period);else commitScrub(period);};
  box.onpointerdown=e=>{const target=trendTarget(e.target);if(!target||e.button!==0)return;const index=indexFromTarget(target);if(index<0)return;scrubState.suppressClickUntil=0;scrubState.pointerId=e.pointerId;scrubState.startX=e.clientX;scrubState.startY=e.clientY;scrubState.intent=null;scrubState.dragged=false;intervalState.dragStart=intervalState.active?index:-1;setScrubPreview(index,e.pointerType==='touch'?'touch':'pointer',false,false);if(e.pointerType!=='mouse')try{box.setPointerCapture(e.pointerId);}catch(error){}};
  box.onpointermove=e=>{if(scrubState.pointerId!==e.pointerId)return;const dx=e.clientX-scrubState.startX,dy=e.clientY-scrubState.startY;if(!scrubState.intent&&Math.max(Math.abs(dx),Math.abs(dy))>=8)scrubState.intent=Math.abs(dx)>Math.abs(dy)*1.15?'horizontal':'vertical';if(scrubState.intent!=='horizontal')return;if(e.pointerType==='mouse'&&!box.hasPointerCapture(e.pointerId))try{box.setPointerCapture(e.pointerId);}catch(error){}e.preventDefault();scrubState.dragged=scrubState.dragged||Math.abs(dx)>=10;const rect=box.getBoundingClientRect(),index=trendPeriodIndex(e.clientX,rect.left,rect.width,rows.length);if(index>=0)queueScrubPreview(index,e.pointerType==='touch'?'touch':'pointer');};
  const finishPointer=e=>{if(scrubState.pointerId!==e.pointerId)return;const dragged=scrubState.intent==='horizontal'&&scrubState.dragged,rect=box.getBoundingClientRect(),end=dragged?trendPeriodIndex(e.clientX,rect.left,rect.width,rows.length):-1,start=intervalState.dragStart;if(dragged)scrubState.suppressClickUntil=performance.now()+450;try{if(box.hasPointerCapture(e.pointerId))box.releasePointerCapture(e.pointerId);}catch(error){}scrubState.pointerId=null;scrubState.intent=null;scrubState.dragged=false;intervalState.dragStart=-1;if(dragged&&intervalState.active&&start>=0&&end>=0){const lo=Math.min(start,end),hi=Math.max(start,end);chooseIntervalRange(rows[lo].period,rows[hi].period);}};
  box.onpointerup=finishPointer;box.onpointercancel=e=>{if(scrubState.pointerId===e.pointerId){scrubState.suppressClickUntil=performance.now()+450;clearScrub('预览已取消',true);}};box.onlostpointercapture=e=>{if(scrubState.pointerId===e.pointerId)clearScrub('预览已取消',true);};
  const markers=[...box.querySelectorAll('.moment-marker')];markers.forEach((el,i)=>{el.__moment=moments[i];el.addEventListener('focus',()=>{clearScrub();describeMoment(el,false);});el.addEventListener('keydown',e=>handleMomentKey(e,markers,i));});
}

function toggleOtherSubModel(name){
  const nextOther=new Set(state.otherModels);
  if(nextOther.has(name))nextOther.delete(name);
  else nextOther.add(name);
  const nextModels=new Set(state.models);
  if(nextOther.size>0)nextModels.add('other');
  else nextModels.delete('other');
  setModels(nextModels,null,nextOther);
}
function renderLegendModelInner(label,sources,value,total,dotCls,dotColor){
  const srcText=sources.join(', ');
  const srcTag=srcText?'<small class="legend-source">'+esc(srcText)+'</small>':'';
  return '<span class="'+dotCls+'" style="background:'+dotColor+'"></span><span class="legend-model-name"><span class="legend-model-text" title="'+esc(label+(srcText?' ('+srcText+')':''))+'">'+esc(label)+'</span>'+srcTag+'</span><em>'+fmt(value)+' · '+pct(value,total)+'</em>';
}
function renderOtherLegendRow(name,value,total,on,kind){
  const sources=otherModelSources(name);
  const cls=kind==='donut'?'dl-item other-sub-item-btn':'tl-item other-sub-item-btn';
  const dotCls=kind==='donut'?'ldot':'tldot';
  const label=name+(sources.length?' ('+sources.join(', ')+')':'')+': '+fmt(value)+' ('+pct(value,total)+')';
  const item='<button type="button" class="'+cls+(on?'':' off')+'" aria-pressed="'+on+'" data-other-toggle="'+esc(name)+'" title="'+esc(label)+'"'+dataSignalAttrs('model','other',name,value,kind==='donut'?'composition':'legend',false)+'>'+renderLegendModelInner(name,sources,value,total,dotCls,modelColor('other'))+'</button>';
  return kind==='donut'?'<li class="model-mark other-sub-item" data-model="other" data-other-model="'+esc(name)+'">'+item+'</li>':item;
}
function renderDonut(){
  const rows=selectedRows();
  const entries=sortedModels(modelTotals(rows));
  const total=sumWhere(entries,([,v])=>v);
  const box=document.getElementById('donut');
  /* 图例由全模型驱动：全不选时仍能从这里勾回（切片 pin=true 委托不动，图例按钮 pin=false 避免双触发） */
  const legendValue=Object.fromEntries(entries);
  const legend=document.getElementById('donut-legend');
  const effModels=effectiveModels(),activeSet=effectiveActiveModelSet();
  const namedModels=effModels.filter(m=>m!=='other');
  const legendRows=namedModels.map(m=>{
    const on=state.models.has(m),value=legendValue[m]||0,sources=otherModelSources(m),label=pretty(m);
    const tip=label+(sources.length?' ('+sources.join(', ')+')':'')+': '+fmt(value)+' ('+pct(value,total)+')';
    return '<li class="model-mark" data-model="'+esc(m)+'"><button type="button" class="dl-item'+(on?'':' off')+'" aria-pressed="'+on+'" data-model-toggle="'+esc(m)+'" title="'+esc(tip)+'"'+dataSignalAttrs('model',m,label,value,'composition',false)+'>'+renderLegendModelInner(label,sources,value,total,'ldot',modelColor(m))+'</button></li>';
  });
  if(effModels.includes('other')){
    const {named,residual}=otherModelBreakdown(false);
    const otherAllRows=scopedGranRows().filter(row=>!state.focusPeriod||row.period===state.focusPeriod);
    const allTotal=sumWhere(otherAllRows,r=>sumWhere(Object.entries(r.models||{}),([m,v])=>m==='other'?effectiveOtherValue(r.period,state.gran,v):(activeSet.has(m)?v:0)))||total;
    if(named.length){
      named.forEach(([name,value])=>{
        legendRows.push(renderOtherLegendRow(name,value,allTotal||total,state.models.has('other')&&state.otherModels.has(name),'donut'));
      });
    }
    if(residual>0){
      const remLabel=dashboardLanguage==='en'?'Unidentified remainder':'未识别的剩余量';
      const on=state.models.has('other');
      legendRows.push('<li class="model-mark other-sub-item" data-model="other"><button type="button" class="dl-item other-sub-item-btn'+(on?'':' off')+'" aria-pressed="'+on+'" data-model-toggle="other"'+dataSignalAttrs('model','other',remLabel,residual,'composition',false)+'><span class="ldot" style="background:'+modelColor('other')+'"></span><span class="legend-model-name">'+esc(remLabel)+'</span><em>'+fmt(residual)+' · '+pct(residual,allTotal||total)+'</em></button></li>');
    }
    if(!named.length&&residual<=0){
      const on=state.models.has('other'),value=legendValue.other||0;
      legendRows.push('<li class="model-mark" data-model="other"><button type="button" class="dl-item'+(on?'':' off')+'" aria-pressed="'+on+'" data-model-toggle="other"'+dataSignalAttrs('model','other',pretty('other'),value,'composition',false)+'><span class="ldot" style="background:'+modelColor('other')+'"></span><span>'+esc(pretty('other'))+'</span><em>'+pct(value,total)+'</em></button></li>');
    }
  }
  legend.innerHTML=legendRows.join('');
  if(total===0){ box.innerHTML=contextEmptyHTML('rhythm'); return; }
  const size=220, cx=size/2, cy=size/2, r=size/2-8;
  const donutSlices=[];
  entries.forEach(([m,v])=>{
    if(m==='other'){
      const {named,residual}=otherModelBreakdown(true);
      const namedSum=sumWhere(named,entry=>entry[1]);
      const effResidual=allOtherModelsSelected()?Math.max(0,v-namedSum):0;
      if(named.length||effResidual>0){
        named.forEach(([name,subVal])=>{if(subVal>0)donutSlices.push({model:'other',otherModel:name,label:name,value:subVal,sources:otherModelSources(name)});});
        if(effResidual>0)donutSlices.push({model:'other',otherModel:'__residual__',label:dashboardLanguage==='en'?'Unidentified remainder':'未识别的剩余量',value:effResidual,sources:[]});
        return;
      }
    }
    donutSlices.push({model:m,otherModel:null,label:pretty(m),value:v,sources:[]});
  });
  let angle=-Math.PI/2; const p=['<svg viewBox="0 0 '+size+' '+size+'" class="pie" role="img" aria-label="'+esc(dashboardLanguage==='en'?'Model token share donut chart':'模型 Token 占比环形图')+'">'];
  const gapRad=2/r;
  donutSlices.forEach((slice,idx)=>{
    const frac=slice.value/total, span=frac*2*Math.PI;
    const prevIsOther=idx>0&&donutSlices[idx-1].model==='other'&&slice.model==='other';
    const nextIsOther=idx<donutSlices.length-1&&donutSlices[idx+1].model==='other'&&slice.model==='other';
    const leadGap=prevIsOther?Math.min(gapRad*0.5,span*0.2):0;
    const trailGap=nextIsOther?Math.min(gapRad*0.5,span*0.2):0;
    const a0=angle+leadGap, a1=angle+span-trailGap;
    const srcNote=slice.sources.length?' ('+slice.sources.join(', ')+')':'';
    const titleText=esc(slice.label+srcNote)+': '+fmt(slice.value)+' ('+pct(slice.value,total)+')';
    const otherAttr=slice.otherModel?' data-other-model="'+esc(slice.otherModel)+'"':'';
    const m=slice.model,v=slice.value;
    const sigAttrs=slice.otherModel?dataSignalAttrs('model',m,slice.label,v,'composition'):dataSignalAttrs('model',m,pretty(m),v,'composition');
    if(frac>=0.999&&donutSlices.length===1){
      p.push('<circle class="slice model-mark" data-model="'+esc(m)+'"'+otherAttr+sigAttrs+' cx="'+cx+'" cy="'+cy+'" r="'+r+'" fill="'+modelColor(m)+'"><title>'+titleText+'</title></circle>');
    }else if(a1>a0){
      const large=(a1-a0)>Math.PI?1:0;
      const x0=cx+r*Math.cos(a0), y0=cy+r*Math.sin(a0), x1=cx+r*Math.cos(a1), y1=cy+r*Math.sin(a1);
      p.push('<path class="slice model-mark" data-model="'+esc(m)+'"'+otherAttr+sigAttrs+' d="M '+cx+' '+cy+' L '+x0.toFixed(2)+' '+y0.toFixed(2)+' A '+r+' '+r+' 0 '+large+' 1 '+x1.toFixed(2)+' '+y1.toFixed(2)+' Z" fill="'+modelColor(m)+'"><title>'+titleText+'</title></path>');
    }
    angle+=span;
  });
  p.push('<circle class="pie-hole" cx="'+cx+'" cy="'+cy+'" r="'+(r*0.58).toFixed(1)+'"/>');
  p.push('<text x="'+cx+'" y="'+(cy-2)+'" text-anchor="middle" class="pie-center">'+human(total)+'</text>');
  p.push('<text x="'+cx+'" y="'+(cy+14)+'" text-anchor="middle" class="pie-sub">TOKENS</text></svg>');
  box.innerHTML=p.join('');
}

function renderTrendLegend(){
  const box=document.getElementById('trend-legend');if(!box)return;
  const rows=scopedGranRows(),all=sumBy(rows,'total'),effModels=effectiveModels();
  const namedModels=effModels.filter(m=>m!=='other');
  const items=namedModels.map(m=>{const on=state.models.has(m),value=sumWhere(rows,r=>(r.models||{})[m]||0);return '<button type="button" class="tl-item'+(on?'':' off')+'" aria-pressed="'+on+'" data-model-toggle="'+esc(m)+'"'+dataSignalAttrs('model',m,pretty(m),value,'legend',false)+'><span class="tldot" style="background:'+modelColor(m)+'"></span><span>'+esc(pretty(m))+'</span><em>'+pct(value,all)+'</em></button>';});
  if(effModels.includes('other')){
    const info=rangeInfo();
    const days=rows.flatMap(row=>periodScopeDays(row.period,state.gran,info));
    const totals=otherModelTotals(days),named=sortedModels(totals,true);
    const rawOther=sumWhere(rows,r=>(r.models||{}).other||0),namedSum=sumWhere(named,e=>e[1]),residual=Math.max(0,rawOther-namedSum);
    if(named.length){
      named.forEach(([name,value])=>items.push(renderOtherLegendRow(name,value,all,state.models.has('other')&&state.otherModels.has(name),'trend')));
    }
    if(residual>0){
      const remLabel=dashboardLanguage==='en'?'Unidentified remainder':'未识别的剩余量';
      const on=state.models.has('other');
      items.push('<button type="button" class="tl-item other-sub-item-btn'+(on?'':' off')+'" aria-pressed="'+on+'" data-model-toggle="other"'+dataSignalAttrs('model','other',remLabel,residual,'legend',false)+'><span class="tldot" style="background:'+modelColor('other')+'"></span><span class="legend-model-name">'+esc(remLabel)+'</span><em>'+fmt(residual)+' · '+pct(residual,all)+'</em></button>');
    }
    if(!named.length&&residual<=0){
      const on=state.models.has('other');
      items.push('<button type="button" class="tl-item'+(on?'':' off')+'" aria-pressed="'+on+'" data-model-toggle="other"'+dataSignalAttrs('model','other',pretty('other'),rawOther,'legend',false)+'><span class="tldot" style="background:'+modelColor('other')+'"></span><span>'+esc(pretty('other'))+'</span><em>'+pct(rawOther,all)+'</em></button>');
    }
  }
  box.innerHTML=items.join('');
  box.querySelectorAll('[data-model-toggle]').forEach(button=>button.addEventListener('click',()=>{const model=button.dataset.modelToggle,next=new Set(state.models);next.has(model)?next.delete(model):next.add(model);setModels(next); }));
  box.querySelectorAll('[data-other-toggle]').forEach(button=>button.addEventListener('click',()=>toggleOtherSubModel(button.dataset.otherToggle)));
}

/* Donut 图例筛选：委托一次，重渲染按钮不丢事件 */
const donutLegend=document.getElementById('donut-legend');
donutLegend.addEventListener('click',event=>{
  const otherBtn=event.target.closest('[data-other-toggle]');
  if(otherBtn){toggleOtherSubModel(otherBtn.dataset.otherToggle);return;}
  const button=event.target.closest('[data-model-toggle]');if(!button)return;
  const model=button.dataset.modelToggle,next=new Set(state.models);
  next.has(model)?next.delete(model):next.add(model);setModels(next);
});
/* 明细表键盘与移动详情：detail 行无 data-period，不参与 roving/联动 */
const tableHead=document.getElementById('thead');
tableHead.addEventListener('click',event=>{const button=event.target.closest('[data-sort-key]');if(button)cycleTableSort(button.dataset.sortKey,button.dataset.sortModel||null);});
const tableBody=document.getElementById('tbody');
tableBody.addEventListener('focusin',event=>{
  const row=event.target.closest('tr[data-period]');if(!row)return;
  tableBody.querySelectorAll('tr[data-period]').forEach(item=>item.tabIndex=item===row?0:-1);
  tableFocus.period=row.dataset.period;
  if(tableFocus.suppressPreview)return;
  const index=selectedRows(true).findIndex(item=>item.period===row.dataset.period);
  if(index>=0)setScrubPreview(index,'keyboard',false,false);
});
tableBody.addEventListener('focusout',event=>{if(!tableBody.contains(event.relatedTarget)){tableFocus.suppressPreview=false;clearScrub();}});
document.addEventListener('pointermove',()=>{tableFocus.suppressPreview=false;},{passive:true});
tableBody.addEventListener('keydown',event=>{
  const row=event.target.closest('tr[data-period]');if(!row)return;
  const rows=[...tableBody.querySelectorAll('tr[data-period]')],index=rows.indexOf(row);
  let next=index;
  if(event.key==='ArrowDown')next=Math.min(rows.length-1,index+1);
  else if(event.key==='ArrowUp')next=Math.max(0,index-1);
  else if(event.key==='Home')next=0;
  else if(event.key==='End')next=rows.length-1;
  else if(event.key==='Enter'){
    event.preventDefault();
    scrubState.period===row.dataset.period?commitScrub(row.dataset.period,false):toggleFocus(row.dataset.period,false);
    return;
  }else if(event.key==='Escape'){
    tableFocus.suppressPreview=true;event.preventDefault();event.stopPropagation();clearScrub();return;
  }else return;
  event.preventDefault();tableFocus.suppressPreview=false;rows[next].focus();
});
let tableRenderMeta={byPeriod:new Map(),cols:[],hasOtherCol:false,hasOtherSubs:false,shares:{}};
function buildTableRowDetailHTML(r,cols,hasOtherCol,hasOtherSubs,share,en){
  const otherBreakdown=(hasOtherCol&&r.models.other)?otherSubBreakdownForPeriod(r.period,state.gran,r.models.other,true):{named:[],residual:0};
  const detailItems=[];
  cols.forEach(m=>{
    if(m==='other'&&hasOtherSubs){
      otherBreakdown.named.forEach(([name,val])=>{
        const srcs=otherModelSources(name);
        detailItems.push('<div class="dl-item-detail"><dt>'+esc(name+(srcs.length?' ('+srcs.join(', ')+')':''))+'</dt><dd>'+fmt(val)+'</dd></div>');
      });
      if(otherBreakdown.residual>0)detailItems.push('<div class="dl-item-detail"><dt>'+esc(en?'Unidentified remainder':'未识别的剩余量')+'</dt><dd>'+fmt(otherBreakdown.residual)+'</dd></div>');
      return;
    }
    detailItems.push('<div class="dl-item-detail"><dt>'+esc(pretty(m))+'</dt><dd>'+(r.models[m]?fmt(r.models[m]):'—')+'</dd></div>');
  });
  return '<dl class="dl-grid"><div class="dl-item-detail"><dt>'+(en?'Cache share':'缓存占比')+'</dt><dd>'+(share?(share.cache*100).toFixed(1)+'%':'—')+'</dd></div><div class="dl-item-detail"><dt>'+(en?'Output share':'输出占比')+'</dt><dd>'+(share?(share.output*100).toFixed(1)+'%':'—')+'</dd></div><div class="dl-item-detail"><dt>'+(en?'Calls':'调用')+'</dt><dd>'+fmt(r.calls)+'</dd></div>'+detailItems.join('')+'</dl>';
}
tableBody.addEventListener('click',event=>{
  const button=event.target.closest('.row-toggle');if(!button)return;
  event.preventDefault();event.stopPropagation();
  const detail=document.getElementById(button.getAttribute('aria-controls'));if(!detail)return;
  const open=button.getAttribute('aria-expanded')!=='true';
  if(open){
    const td=detail.firstElementChild;
    const period=detail.dataset.detailPeriod||button.closest('tr[data-period]')?.dataset.period;
    const r=period?tableRenderMeta.byPeriod.get(period):null;
    if(td&&!td.firstChild&&r){
      td.innerHTML=buildTableRowDetailHTML(r,tableRenderMeta.cols,tableRenderMeta.hasOtherCol,tableRenderMeta.hasOtherSubs,tableRenderMeta.shares[r.period]||null,dashboardLanguage==='en');
    }
  }
  button.setAttribute('aria-expanded',String(open));detail.hidden=!open;
});
/* 趋势↔明细联动：在 #tbody 上做捕获阶段事件委托，替代逐行绑定 pointerenter/pointerleave */
tableBody.addEventListener('pointerenter',event=>{
  const tr=event.target;
  if(!tr||tr.nodeType!==1||tr.tagName!=='TR'||!tr.hasAttribute('data-period'))return;
  const allRows=selectedRows(true);
  const index=allRows.findIndex(r=>r.period===tr.dataset.period);
  if(index>=0)setScrubPreview(index,'pointer',false,false);
},true);
tableBody.addEventListener('pointerleave',event=>{
  const tr=event.target;
  if(!tr||tr.nodeType!==1||tr.tagName!=='TR'||!tr.hasAttribute('data-period'))return;
  clearScrub();
},true);

/* 明细表排序：纯展示态，不进 state/stateKey/URL；导出与柱体仍按规范时间序 */
const tableSort={key:null,dir:null,model:null};
const tableFocus={period:null,suppressPreview:false};
function reuseShares(){
  return memoDerived('shares|'+stateKey(),()=>{
    const map={};
    selectedReuseRows().forEach(r=>{
      const sum=sumList(r.slice(1));
      map[r[0]]=sum?{cache:(r[3]+r[4])/sum,output:r[2]/sum}:null;
    });
    return map;
  });
}
function sortValue(row,key,model=tableSort.model){
  if(key==='m')return row.models?.[model]||0;
  if(key==='cache'||key==='output'){const share=reuseShares()[row.period];return share?share[key]:null;}
  return row[key];
}
function sortedRows(rows){
  if(!tableSort.key)return rows;
  const sign=tableSort.dir==='asc'?1:-1;
  /* 拷贝后排序：selectedRows() 是 memo 值，原地 sort 会污染导出/Donut/KPI */
  return rows.map((row,index)=>[row,index]).sort((a,b)=>{
    const av=sortValue(a[0],tableSort.key),bv=sortValue(b[0],tableSort.key);
    if(av===null&&bv===null)return a[1]-b[1];
    if(av===null)return 1;
    if(bv===null)return -1;
    if(av===bv)return a[1]-b[1];
    return (av-bv)*sign;
  }).map(pair=>pair[0]);
}
function thSort(key,label,i18nKey,model=null){
  const active=tableSort.key===key&&(key!=='m'||tableSort.model===model);
  const dir=active?(tableSort.dir==='asc'?'ascending':'descending'):'none',modelAttr=model===null?'':' data-sort-model="'+esc(model)+'"';
  return '<th class="num'+(key==='m'?' col-model':'')+'" aria-sort="'+dir+'"><button type="button" class="th-sort" data-sort-key="'+key+'"'+modelAttr+(i18nKey?' data-i18n-key="'+esc(i18nKey)+'"':'')+' aria-label="'+esc(label)+'，点击排序">'+esc(label)+'</button></th>';
}
function cycleTableSort(key,model=null){
  const same=tableSort.key===key&&(key!=='m'||tableSort.model===model);
  if(!same){tableSort.key=key;tableSort.model=key==='m'?model:null;tableSort.dir='desc';}
  else if(tableSort.dir==='desc')tableSort.dir='asc';
  else{tableSort.key=null;tableSort.model=null;tableSort.dir=null;}
  renderTable();
  /* thead innerHTML 被整体替换，模型名不进入 selector，避免特殊字符改变查询语义 */
  const button=[...document.querySelectorAll('#thead [data-sort-key]')].find(x=>x.dataset.sortKey===key&&(key!=='m'||x.dataset.sortModel===model));
  if(button)button.focus();
  const names={total:'总 token',calls:'调用',cache:'缓存占比',output:'输出占比'},name=key==='m'?pretty(model):names[key];
  toast(tableSort.key?'已按 '+name+' '+(tableSort.dir==='desc'?'降序':'升序'):'已恢复时间序');
}
let tableOtherExpanded=false,preserveTableRows=false;
function tableHeaderHTML(cols,hasOtherSubs,selectedOtherSubs){
  const en=dashboardLanguage==='en';
  const th=cols.map(m=>{
    if(m==='other'&&hasOtherSubs){
      const label='Other ('+selectedOtherSubs.length+') '+(tableOtherExpanded?'▾':'▸');
      const expandedCols=tableOtherExpanded?selectedOtherSubs.map(sub=>{
        const srcs=otherModelSources(sub);
        return '<th class="col-model col-other-sub" title="'+esc(sub+(srcs.length?' ('+srcs.join(', ')+')':''))+'">'+esc(sub)+'</th>';
      }).join(''):'';
      return '<th><button type="button" class="other-col-toggle" id="table-other-toggle" aria-expanded="'+tableOtherExpanded+'" title="'+esc(en?'Click to expand/collapse models inside Other':'点击展开/收起 Other 中的具体模型')+'">'+esc(label)+'</button></th>'+expandedCols;
    }
    return thSort('m',pretty(m),null,m);
  }).join('');
  return '<tr><th>'+(en?{day:'Date',week:'Week',month:'Month'}[state.gran]:LABEL[state.gran])+'</th>'+thSort('total',en?'Total tokens':'总 token')+th+thSort('cache','缓存占比','Cache share')+thSort('output','输出占比','Output share')+thSort('calls',en?'Calls':'调用')+'</tr>';
}
function localizeTableInPlace(){
  const en=dashboardLanguage==='en',cols=effectiveModels().filter(m=>state.models.has(m));
  const hasOtherCol=cols.includes('other')&&typeof allOtherSubModels==='function';
  const selectedOtherSubs=hasOtherCol?allOtherSubModels().filter(name=>!state.otherModels||state.otherModels.has(name)):[];
  const thead=document.getElementById('thead');
  if(thead)thead.innerHTML=tableHeaderHTML(cols,hasOtherCol&&selectedOtherSubs.length>0,selectedOtherSubs);
  const otherToggle=document.getElementById('table-other-toggle');
  if(otherToggle)otherToggle.addEventListener('click',()=>{tableOtherExpanded=!tableOtherExpanded;renderTable();document.getElementById('table-other-toggle')?.focus();});
  const dtMap=en?{'缓存占比':'Cache share','输出占比':'Output share','调用':'Calls','未识别的剩余量':'Unidentified remainder'}:{'Cache share':'缓存占比','Output share':'输出占比','Calls':'调用','Unidentified remainder':'未识别的剩余量'};
  document.querySelectorAll('#tbody .dl-item-detail dt').forEach(dt=>{const mapped=dtMap[dt.textContent];if(mapped)dt.textContent=mapped;});
  document.querySelectorAll('#tbody tr[data-period]').forEach(tr=>{
    const toggle=tr.querySelector('button.row-toggle');
    const label=toggle?.querySelector('span')?.textContent||'';
    const intervalTag=tr.querySelector('.interval-row-tag');
    const win=tr.classList.contains('interval-row-a')?'A':tr.classList.contains('interval-row-b')?'B':'';
    if(intervalTag&&win)intervalTag.setAttribute('aria-label',en?`${win} window`:`${win} 时段`);
    if(toggle)toggle.setAttribute('aria-label',en?`${label}${win?`, ${win} window`:''}, click to expand details`:`${label}${win?`，${win} 时段`:''}，点击展开详情`);
  });
  const emptyHint=document.querySelector('#tbody td.hint');
  if(emptyHint)emptyHint.textContent=en?'No data':'无数据';
}
function renderTable(){
  if(preserveTableRows){localizeTableInPlace();return;}
  const rows=selectedRows(),en=dashboardLanguage==='en';
  const cols=effectiveModels().filter(m=>state.models.has(m));
  if(tableSort.key==='m'&&!cols.includes(tableSort.model)){tableSort.key=null;tableSort.dir=null;tableSort.model=null;}
  const shares=reuseShares(),ordered=sortedRows(rows),intervalSelection=intervalResult();
  const hasOtherCol=cols.includes('other')&&typeof allOtherSubModels==='function';
  const selectedOtherSubs=hasOtherCol?allOtherSubModels().filter(name=>!state.otherModels||state.otherModels.has(name)):[];
  const hasOtherSubs=selectedOtherSubs.length>0;
  /* 重渲染焦点恢复：只在原焦点确在行内时还原，绝不抢页面焦点 */
  const focusRow=document.activeElement?.closest?.('#tbody tr[data-period]');
  const focusBefore=focusRow?focusRow.dataset.period:null;
  const shareCell=share=>share==null?'<td class=num><span class=dim>·</span></td>':'<td class=num>'+(share*100).toFixed(1)+'%</td>';
  const anchor=ordered.some(r=>r.period===tableFocus.period)?tableFocus.period:null;
  const extraCols=(hasOtherSubs&&tableOtherExpanded?selectedOtherSubs.length:0);
  const byPeriod=new Map();
  const intervalASet=intervalSelection?new Set(intervalSelection.a.map(item=>item.period)):null;
  const intervalBSet=intervalSelection?new Set(intervalSelection.b.map(item=>item.period)):null;
  const body=ordered.map((r,i)=>{
    byPeriod.set(r.period,r);
    const otherBreakdown=(hasOtherCol&&r.models.other)?otherSubBreakdownForPeriod(r.period,state.gran,r.models.other,true):{named:[],residual:0};
    const otherMap=tableOtherExpanded?Object.fromEntries(otherBreakdown.named):null;
    const otherTipLines=otherBreakdown.named.map(([name,val])=>{
      const srcs=otherModelSources(name);
      return name+(srcs.length?' ('+srcs.join(', ')+')':'')+': '+fmt(val);
    });
    if(otherBreakdown.residual>0)otherTipLines.push((en?'Unidentified remainder':'未识别的剩余量')+': '+fmt(otherBreakdown.residual));
    const tds=cols.map(m=>{
      if(m==='other'&&hasOtherSubs){
        const tip=otherTipLines.length?' title="'+esc(otherTipLines.join('\n'))+'"':'';
        const mainCell=r.models[m]?'<td class="num col-model col-other"'+tip+'>'+fmt(r.models[m])+'</td>':'<td class="num col-model col-other"><span class=dim>·</span></td>';
        const subCells=tableOtherExpanded?selectedOtherSubs.map(sub=>{
          const val=otherMap[sub]||0;
          return val?'<td class="num col-model col-other-sub">'+fmt(val)+'</td>':'<td class="num col-model col-other-sub"><span class=dim>·</span></td>';
        }).join(''):'';
        return mainCell+subCells;
      }
      return r.models[m]?'<td class="num col-model">'+fmt(r.models[m])+'</td>':'<td class="num col-model"><span class=dim>·</span></td>';
    }).join('');
    const share=shares[r.period]||null,label=esc(fmtLabel(r.period,state.gran));
    const roving=(r.period===anchor||(anchor===null&&i===0))?0:-1;
    const periodClass=intervalASet?.has(r.period)?' interval-row-a':intervalBSet?.has(r.period)?' interval-row-b':'';
    const intervalTag=periodClass?'<span class=interval-row-tag aria-label="'+(periodClass===' interval-row-a'?'A 时段':'B 时段')+'">'+(periodClass===' interval-row-a'?'A':'B')+'</span>':'';
    return '<tr data-period="'+esc(r.period)+'" tabindex="'+roving+'"'+(state.focusPeriod===r.period||periodClass?' class="'+(state.focusPeriod===r.period?'row-focused':'')+periodClass+'"':'')+'><td><button type="button" class="row-toggle" aria-expanded="false" aria-controls="row-detail-'+i+'" aria-label="'+label+(periodClass?'，'+(periodClass===' interval-row-a'?'A':'B')+' 时段':'')+'，点击展开详情"><span>'+label+'</span></button><span class="row-label">'+label+'</span>'+intervalTag+'</td><td class=num>'+fmt(r.total)+'</td>'+tds+shareCell(share?share.cache:null)+shareCell(share?share.output:null)+'<td class=num>'+fmt(r.calls)+'</td></tr>'
      +'<tr class="row-detail" id="row-detail-'+i+'" data-detail-period="'+esc(r.period)+'" hidden><td colspan="'+(cols.length+extraCols+5)+'"></td></tr>';
  }).join('');
  tableRenderMeta={byPeriod,cols,hasOtherCol,hasOtherSubs,shares};
  document.getElementById('thead').innerHTML=tableHeaderHTML(cols,hasOtherSubs,selectedOtherSubs);
  document.getElementById('tbody').innerHTML=body || '<tr><td colspan="' +(cols.length+extraCols+5)+ '" class="hint">'+(en?'No data':'无数据')+'</td></tr>';
  const otherToggle=document.getElementById('table-other-toggle');
  if(otherToggle)otherToggle.addEventListener('click',()=>{tableOtherExpanded=!tableOtherExpanded;renderTable();document.getElementById('table-other-toggle')?.focus();});
  if(focusBefore){
    const restored=document.querySelector('#tbody tr[data-period="'+focusBefore+'"]');
    if(restored){restored.tabIndex=0;tableFocus.suppressPreview=false;restored.focus({preventScroll:true});}
  }
  const trendDetails=document.getElementById('trend-table-details');
  if(trendDetails){const summary=trendDetails.querySelector('summary');
    if(summary){const granLabel=dashboardLanguage==='en'?{day:'Date',week:'Week',month:'Month'}[state.gran]:LABEL[state.gran];
      summary.textContent=granLabel+' · '+ordered.length+(dashboardLanguage==='en'?' rows':' 行')+' · '+fmt(ordered.reduce((sum,r)=>sum+(r.total||0),0))+' Token';}}
}

const DAILY_COST_PARTS=Object.freeze(['input','output','cache_read','cache_write','thoughts']);
const DAILY_COST_MAX=9007199254740991;
let dailyCostIndexCache={cost:null,rows:null,length:-1,byDay:null};
let dailyCostRateCache={rev:null,prices:null,models:null,currency:null,reference:null,map:null};
function dailySafeInt(value){return typeof value==='number'&&Number.isInteger(value)&&value>=0&&value<=DAILY_COST_MAX?value:null;}
function dailyCostIndexes(cost){const components=Array.isArray(cost?.components)?cost.components:DAILY_COST_PARTS;return DAILY_COST_PARTS.map(name=>components.indexOf(name));}
function dailyCostRowsByDay(cost){
  const rows=cost.rows;
  if(dailyCostIndexCache.cost===cost&&dailyCostIndexCache.rows===rows&&dailyCostIndexCache.length===rows.length){
    return dailyCostIndexCache.byDay;
  }
  const byDay=new Map();
  for(let i=0;i<rows.length;i++){
    const row=rows[i];
    if(!Array.isArray(row))continue;
    const d=row[0];
    let bucket=byDay.get(d);
    if(!bucket){bucket=[];byDay.set(d,bucket);}
    bucket.push(row);
  }
  dailyCostIndexCache={cost,rows,length:rows.length,byDay};
  return byDay;
}
function dailyCostParsedRates(cost,idx,model){
  const rev=typeof costPriceRevision==='number'?costPriceRevision:0;
  const currency=costPrices?.currency,reference=costPrices?.reference;
  if(!dailyCostRateCache.map||dailyCostRateCache.rev!==rev||dailyCostRateCache.prices!==costPrices||dailyCostRateCache.models!==cost.models||dailyCostRateCache.currency!==currency||dailyCostRateCache.reference!==reference){
    dailyCostRateCache={rev,prices:costPrices,models:cost.models,currency,reference,map:new Map()};
  }
  const cached=dailyCostRateCache.map.get(idx);
  const priceMap=costPrices?.prices;
  if(cached&&cached.model===model&&(priceMap?priceMap[cached.key]:undefined)===cached.customEntry){
    return cached.rates;
  }
  const key=JSON.stringify([model.source,model.model]);
  const customEntry=priceMap?priceMap[key]:undefined;
  const effective=CostCore.effectivePrice(model,costPrices);
  const rates=DAILY_COST_PARTS.map((name,c)=>{
    if(!effective.entry)return null;
    const parsed=CostCore.parseRate(effective.entry.rates[c]);
    return parsed.ok&&!parsed.empty?parsed.scaled:null;
  });
  dailyCostRateCache.map.set(idx,{model,key,customEntry,rates});
  return rates;
}
/* 日×模型费用：只汇总可信 parts 行；uncertain/非法/缺失绝不冒 0。
   多 chunk 同 key 行全部按 BigInt 累加；定价复用 CostCore 的有效价规则。 */
function dailyCostFor(day,identity,ignoreSourceFilter=false){
  const cost=DATA.cost;
  if(!cost||cost.schema!==1||!Array.isArray(cost.rows)||!Array.isArray(cost.models))return {status:'unsupported',scaled:0n,trusted:0};
  const partIndexes=dailyCostIndexes(cost);
  const schemaValid=Array.isArray(cost.components)&&cost.components.length===5&&partIndexes.every(i=>i>=0)&&new Set(partIndexes).size===5;
  let any=false,trusted=0,uncertain=0,invalid=0,pricedRows=0,pricedSome=false,pricedAll=true,hidden=false;
  const partSums=DAILY_COST_PARTS.map(()=>0n);let calls=0n,tokens=0n,scaled=0n;
  const dayRows=dailyCostRowsByDay(cost).get(day);
  if(dayRows)for(const row of dayRows){
    if(!Array.isArray(row)||row[0]!==day)continue;
    const idx=row[1],model=Number.isInteger(idx)&&idx>=0?cost.models[idx]:null;
    if(!model||model.identity!==identity)continue;
    if(!ignoreSourceFilter&&typeof isSourceHidden==='function'&&isSourceHidden(model.source))continue;
    any=true;
    const parts=row[2],safeReported=dailySafeInt(row[3]),safeCalls=dailySafeInt(row[4]);
    if(safeCalls===null||safeReported===null){invalid++;pricedAll=false;continue;}
    calls+=BigInt(safeCalls);tokens+=BigInt(safeReported);
    if(row.length!==6||typeof row[5]!=='boolean'){invalid++;pricedAll=false;continue;}
    if(row[5]){uncertain++;pricedAll=false;continue;}
    if(!schemaValid||!Array.isArray(parts)||parts.length!==5||partIndexes.some(i=>dailySafeInt(parts[i])===null)){invalid++;pricedAll=false;continue;}
    if(model.hidden){hidden=true;pricedAll=false;continue;}
    trusted++;
    const rowParts=partIndexes.map(i=>BigInt(parts[i]));
    rowParts.forEach((value,c)=>{partSums[c]+=value;});
    const rates=dailyCostParsedRates(cost,idx,model);
    const active=rowParts.map(value=>value>0n);
    if(!active.every((on,c)=>!on||rates[c]!==null)){pricedAll=false;continue;}
    scaled+=rowParts.reduce((sum,value,c)=>sum+(active[c]?value*rates[c]:0n),0n);pricedRows++;
    if(active.some(Boolean))pricedSome=true;
  }
  const meta={calls,tokens,partSums,trusted,uncertain,invalid,pricedRows};
  if(!any)return {status:'missing',scaled:0n,...meta};
  if(hidden)return {status:'hidden',scaled:0n,...meta};
  if(!trusted)return {status:'unknown',scaled:0n,...meta};
  if(pricedAll&&!uncertain&&!invalid)return {status:'priced',scaled,...meta};
  return {status:'partial',scaled:pricedSome?scaled:0n,...meta};
}
function dailyComponents(summary,tokens,calls){
  if(summary.status==='unsupported'||summary.status==='missing')return {status:'missing',parts:null};
  if(!summary.trusted)return {status:'unknown',parts:null};
  const covered=dailySafeInt(tokens)!==null&&dailySafeInt(calls)!==null&&summary.tokens===BigInt(tokens)&&summary.calls===BigInt(calls);
  return {status:covered&&!summary.uncertain&&!summary.invalid&&summary.status!=='hidden'?'complete':'partial',parts:summary.partSums};
}
function componentStatusLabel(status){
  const labels={complete:['完整','Complete'],partial:['部分已知','Partially known'],unknown:['未知','Unknown'],missing:['缺失','Missing']};
  return (labels[status]||labels.unknown)[dashboardLanguage==='en'?1:0];
}
function dailyPartCell(components,index){
  if(!components.parts)return '<span class=dim>—</span>';
  return (components.status==='partial'?'<span class=warn>'+(dashboardLanguage==='en'?'Known subtotal ':'已知小计 ')+'</span>':'')+esc(components.parts[index].toLocaleString('en-US'));
}
function dailyCostCell(summary){
  const en=dashboardLanguage==='en';
  if(summary.status==='priced')return esc(CostCore.moneyText(summary.scaled,costPrices.currency));
  if(summary.status==='partial')return '<span class=warn>'+(en?'Partial':'部分')+'</span>'+(summary.scaled>0n?' '+esc(CostCore.moneyText(summary.scaled,costPrices.currency)):'');
  if(summary.status==='unknown')return '<span class=warn>'+(en?'Caliber unconfirmed':'口径未确认')+'</span>';
  if(summary.status==='hidden')return '<span class=dim>'+(en?'Hidden · pending price':'隐藏 · 待定价')+'</span>';
  if(summary.status==='missing')return '<span class=dim>'+(en?'No cost row':'无费用行')+'</span>';
  return '<span class=dim>'+(en?'Legacy snapshot without costs':'旧快照无费用')+'</span>';
}
function safeCountCell(value){
  const en=dashboardLanguage==='en';
  if(typeof value==='bigint')return esc(value.toLocaleString('en-US'));
  if(typeof value!=='number'||!Number.isFinite(value)||value<0)return '<span class=dim>—</span>';
  if(!Number.isSafeInteger(value))return '<span class=warn title="'+(en?'Exceeds JS safe integer 2^53-1; displayed value may be imprecise':'超过 JS 安全整数 2^53-1；显示值可能不精确')+'">≈'+fmt(value)+'</span>';
  return fmt(value);
}
/* 日历纯核心复用现有日期与安全整数口径；DOM/state 保留在本脚本。 */
const {calendarMonthParse,calendarWeekdayMonday,calendarMonthShift,calendarBase,
  calendarRangeKey,calendarMonthData,calendarStripDays,calendarPreviewData}=
  CalendarCore.create({isoDayValid,addISODays,dailySafeInt});
function rawDailyModelRowsForExport(){
  const info=rangeInfo(),models=(DATA.models||[]).filter(model=>state.models.has(model)),out=[];
  (DATA.day||[]).forEach(row=>{
    if(!dayInRange(row.period,info))return;
    models.forEach(model=>{
      const hasTokens=Object.prototype.hasOwnProperty.call(row.models||{},model),hasCalls=Object.prototype.hasOwnProperty.call(row.model_calls||{},model);
      if(!hasTokens&&!hasCalls)return;
      const tokens=hasTokens?row.models[model]:null,calls=hasCalls?row.model_calls[model]:null;
      const cost=dailyCostFor(row.period,model,true);
      const reqs=(row.request_models||{})[model]||null;
      out.push({day:row.period,model,tokens,calls,cost,reqs,components:dailyComponents(cost,tokens,calls)});
    });
  });
  out.sort((a,b)=>b.day.localeCompare(a.day)||a.model.localeCompare(b.model));
  return out;
}
function dailyModelRows(){
  const info=rangeInfo(),catalog=typeof effectiveModels==='function'?effectiveModels():(DATA.models||[]),models=catalog.filter(model=>state.models.has(model)),out=[];
  const dayRows=typeof effectiveGranRows==='function'?effectiveGranRows('day'):(DATA.day||[]);
  dayRows.forEach(row=>{
    if(!dayInRange(row.period,info))return;
    models.forEach(model=>{
      const hasTokens=Object.prototype.hasOwnProperty.call(row.models||{},model),hasCalls=Object.prototype.hasOwnProperty.call(row.model_calls||{},model);
      if(!hasTokens&&!hasCalls)return;
      const tokens=hasTokens?row.models[model]:null,calls=hasCalls?row.model_calls[model]:null;
      const cost=dailyCostFor(row.period,model);
      const reqs=(row.request_models||{})[model]||null;
      out.push({day:row.period,model,tokens,calls,cost,reqs,components:dailyComponents(cost,tokens,calls)});
    });
  });
  out.sort((a,b)=>b.day.localeCompare(a.day)||a.model.localeCompare(b.model));
  return out;
}
const GLM_SEATS=Object.freeze([{model:'glm-5.3',label:'GLM-5.3'},{model:'glm-5.3-flash',label:'GLM-5.3 Flash'}]);
function glmSeatStats(seat){
  const effModels=typeof effectiveModels==='function'?effectiveModels():(DATA.models||[]),catalog=Array.isArray(effModels)&&effModels.includes(seat.model),selected=catalog&&state.models.has(seat.model);
  let tokens=0n,calls=0n,days=0,exact=true;const costs=[],info=rangeInfo();
  const dayRows=typeof effectiveGranRows==='function'?effectiveGranRows('day'):(DATA.day||[]);
  if(selected)dayRows.forEach(row=>{
    if(!dayInRange(row.period,info))return;
    if(!Object.prototype.hasOwnProperty.call(row.models||{},seat.model)&&!Object.prototype.hasOwnProperty.call(row.model_calls||{},seat.model))return;
    const t=Object.prototype.hasOwnProperty.call(row.models||{},seat.model)?row.models[seat.model]:null,c=Object.prototype.hasOwnProperty.call(row.model_calls||{},seat.model)?row.model_calls[seat.model]:null;
    if(dailySafeInt(t)===null||dailySafeInt(c)===null)exact=false;
    else{tokens+=BigInt(t);calls+=BigInt(c);}
    days++;costs.push(dailyCostFor(row.period,seat.model));
  });
  return {seat,tokens,calls,days,catalog,selected,exact,costs};
}
function mergeDailyCosts(items){
  if(!items.length)return {status:'missing',scaled:0n};
  let scaled=0n,priced=0,unknown=0,partial=0,missing=0;
  items.forEach(item=>{
    if(item.status==='priced'){scaled+=item.scaled;priced++;return;}
    if(item.status==='partial'){scaled+=item.scaled;partial++;return;}
    if(item.status==='hidden'){partial++;return;}
    if(item.status==='unknown'||item.status==='unsupported'){unknown++;return;}
    missing++;
  });
  if(partial||(priced&&(unknown||missing)))return {status:'partial',scaled};
  if(unknown)return {status:priced?'partial':'unknown',scaled};
  if(missing)return {status:priced?'partial':'missing',scaled};
  return {status:'priced',scaled};
}
let dailyTableRenderKey=null,dailyTableRenderRefs={cost:null,costPrices:null};
function dailyTableCurrentKey(){
  const rev=typeof costPriceRevision==='number'?costPriceRevision:0;
  const tz=DATA?.snapshot?.timezone||'';
  const sid=DATA?.snapshot?.id||'';
  const th=typeof effectiveTheme==='function'?effectiveTheme():'';
  const sk=typeof stateKey==='function'?stateKey():'';
  const clen=Array.isArray(DATA?.cost?.rows)?DATA.cost.rows.length:-1;
  return sk+'|r'+rev+'|'+dashboardLanguage+'|'+th+'|'+tz+'|'+sid+'|c'+clen;
}
function dailyModelSummary(){
  const info=rangeInfo(),catalog=typeof effectiveModels==='function'?effectiveModels():(DATA.models||[]),models=catalog.filter(model=>state.models.has(model));
  const dayRows=typeof effectiveGranRows==='function'?effectiveGranRows('day'):(DATA.day||[]);
  let count=0,tokens=0;
  dayRows.forEach(row=>{
    if(!dayInRange(row.period,info))return;
    models.forEach(model=>{
      const hasTokens=Object.prototype.hasOwnProperty.call(row.models||{},model),hasCalls=Object.prototype.hasOwnProperty.call(row.model_calls||{},model);
      if(!hasTokens&&!hasCalls)return;
      count++;
      if(hasTokens)tokens+=row.models[model]||0;
    });
  });
  return {count,tokens};
}
function renderDailyTableContent(precomputedRows=null){
  const en=dashboardLanguage==='en';
  const key=dailyTableCurrentKey();
  if(!precomputedRows&&dailyTableRenderKey===key&&dailyTableRenderRefs.cost===DATA.cost&&dailyTableRenderRefs.costPrices===costPrices){
    return;
  }
  const rows=precomputedRows||dailyModelRows();
  const showThoughts=rows.some(row=>row.components.parts&&row.components.parts[4]>0n);
  const head=document.getElementById('daily-thead'),body=document.getElementById('daily-tbody');
  const headers=[en?'Date':'日期',en?'Model':'模型',en?'Request name':'请求名',en?'Tokens (day)':'Token（day）',en?'Recorded calls (day)':'已记录调用（day）','Input','Output','Cache read','Cache write',...(showThoughts?['Thoughts']:[]),en?'Component coverage':'分量完整性',en?'Cost (trusted parts)':'费用（可信 parts 聚合）'];
  if(head)head.innerHTML='<tr>'+headers.map(label=>'<th>'+esc(label)+'</th>').join('')+'</tr>';
  const reqCell=row=>{
    if(!row.reqs)return '<span class=dim>—</span>';
    return Object.entries(row.reqs).sort((a,b)=>b[1]-a[1]).map(([alias,total])=>esc(alias)+' · '+fmt(total)).join('<br>');
  };
  if(body)body.innerHTML=rows.length?rows.map(row=>'<tr><td>'+esc(row.day)+'</td><td><span class=cost-table-model><i class=cost-dot style="background:'+modelColor(row.model)+'"></i>'+esc(pretty(row.model))+'</span></td><td>'+reqCell(row)+'</td><td class=num>'+safeCountCell(row.tokens)+'</td><td class=num>'+safeCountCell(row.calls)+'</td>'+[0,1,2,3,...(showThoughts?[4]:[])].map(i=>'<td class=num>'+dailyPartCell(row.components,i)+'</td>').join('')+'<td>'+esc(componentStatusLabel(row.components.status))+'</td><td class=num>'+dailyCostCell(row.cost)+'</td></tr>').join(''):'<tr><td colspan='+headers.length+' class=hint>'+(en?'No recorded day-level usage under this date range and model filter; missing records do not prove zero actual usage.':'当前日期范围与模型筛选下无已记录日级用量；无记录不等于实际未使用。')+'</td></tr>';
  dailyTableRenderKey=key;
  dailyTableRenderRefs={cost:DATA.cost,costPrices};
}
function renderDailyModels(){
  const en=dashboardLanguage==='en';
  const region=document.getElementById('daily-table-region');if(region)region.setAttribute('aria-label',en?'Daily model details, horizontally scrollable':'每日模型明细，可横向滚动');
  const scope=document.getElementById('daily-scope');
  const effModels=effectiveModels(),activeCount=effectiveActiveModelSet().size;
  if(scope)scope.innerHTML='<span class=scope-tag>'+esc(rangeLabel())+' · '+(en?'Selected '+activeCount+'/'+effModels.length+' models':'已选 '+activeCount+'/'+effModels.length+' 模型')+'</span>';
  const note=document.getElementById('daily-note');
  if(note)note.textContent=en?'Daily rows cover the selected date range and models, independently of the time probe. Recorded calls count normalized log records, not necessarily API requests. Components sum trusted rows with BigInt; partial values are known subtotals, missing values stay blank. Component coverage does not depend on prices; unsafe source totals cannot be verified as exact.':'每日行按日期范围和模型筛选，不随时光探针缩窄。已记录调用是归一化日志记录数，不保证等于 API 请求数。可信分量以 BigInt 累加；部分值为已知小计，缺失留空。分量完整性与价格无关；不安全主数不能验证为精确值。';
  const exportButton=document.getElementById('daily-csv-btn');if(exportButton)exportButton.textContent=en?'Export model usage CSV':'导出模型用量 CSV';
  const dailyDetails=document.getElementById('daily-table-details');
  const isOpen=!dailyDetails||dailyDetails.open;
  let rowCount=0,totalTokens=0;
  if(isOpen){
    const rows=dailyModelRows();
    rowCount=rows.length;
    totalTokens=rows.reduce((sum,r)=>sum+(r.tokens||0),0);
    renderDailyTableContent(rows);
  }else{
    const summaryStats=dailyModelSummary();
    rowCount=summaryStats.count;
    totalTokens=summaryStats.tokens;
    const body=document.getElementById('daily-tbody');
    if(body&&body.childNodes&&body.childNodes.length)body.innerHTML='';
    dailyTableRenderKey=null;
  }
  if(dailyDetails){const summary=dailyDetails.querySelector('summary');
    if(summary)summary.textContent=en?'Daily model table · '+rowCount+' rows · '+fmt(totalTokens)+' Token':'每日模型表 · '+rowCount+' 行 · '+fmt(totalTokens)+' Token';}
  renderGLMCompare();
  renderCalendar();
}
(function bindDailyTableDetails(){
  if(typeof document==='undefined'||typeof document.getElementById!=='function')return;
  const dailyDetails=document.getElementById('daily-table-details');
  if(dailyDetails&&typeof dailyDetails.addEventListener==='function'){
    dailyDetails.addEventListener('toggle',()=>{
      if(dailyDetails.open)renderDailyTableContent();
    });
  }
})();
/* ---- 请求名对照面板：路由别名 → 后端名（信息性，不参与任何统计口径） ---- */
function renderRequestModels(){
  const en=dashboardLanguage==='en';
  const panel=document.getElementById('request-model-details');
  const chips=document.getElementById('request-model-chips');
  if(!panel||!chips)return;
  const entries=(DATA.request_models||[]).filter(item=>item&&item.request&&item.model&&!isSourceHidden(item.source));
  if(!entries.length){panel.hidden=true;chips.innerHTML='';return;}
  panel.hidden=false;
  chips.innerHTML=entries.map(item=>'<span class=request-chip>'+esc(item.request)+' → '+esc(pretty(item.model))+' · '+fmt(item.total)+'</span>').join('');
}
/* ---- 路由星图：请求名 → 后端名 Token 流向（信息性，纯本地聚合） ----
   左列请求名、右列后端名，贝塞尔连线宽度按 token 比例；线与后端节点用
   后端身份色。悬停高亮单条流，点后端节点按该模型筛选。 */
function renderRouteMap(){
  const en=dashboardLanguage==='en';
  const details=document.getElementById('route-map-details');
  const svg=document.getElementById('route-map-svg');
  const note=document.getElementById('route-map-note');
  if(!details||!svg)return;
  const entries=(DATA.request_models||[]).filter(item=>item&&item.request&&item.model&&!isSourceHidden(item.source));
  if(!entries.length){details.hidden=true;svg.innerHTML='';return;}
  details.hidden=false;
  // 聚合同一 (request, model) 只画一条流;backend 聚求和后取总量排序。
  const flows=new Map();
  for(const item of entries){
    const key=item.request+'\u0000'+item.model;
    flows.set(key,(flows.get(key)||0)+Number(item.total||0));
  }
  const rows=[...flows.entries()].map(([key,total])=>{const i=key.indexOf('\u0000');return{request:key.slice(0,i),model:key.slice(i+1),total};});
  rows.sort((a,b)=>b.total-a.total);
  const requests=[...new Set(rows.map(r=>r.request))];
  const models=[...new Set(rows.map(r=>r.model))];
  const maxTotal=rows[0].total||1;
  // 布局:固定画布,左列 x=0..wL,右列从右缘;节点高按行数分布。
  const W=860,rowGap=34,top=30,bottom=26;
  const nLeft=Math.max(requests.length,1),nRight=Math.max(models.length,1);
  const H=Math.max(top+bottom+Math.max(nLeft,nRight)*rowGap,150);
  const leftX=190,rightX=W-190;
  const leftY=i=>top+(i+0.5)*(H-top-bottom)/nLeft;
  const rightY=i=>top+(i+0.5)*(H-top-bottom)/nRight;
  const reqIndex=new Map(requests.map((r,i)=>[r,i]));
  const modIndex=new Map(models.map((m,i)=>[m,i]));
  const parts=[];
  parts.push('<defs></defs>');
  for(const row of rows){
    const x1=leftX+95,x2=rightX-95;
    const y1=leftY(reqIndex.get(row.request)),y2=rightY(modIndex.get(row.model));
    const mx=(x1+x2)/2;
    const w=Math.max(1.2,10*row.total/maxTotal);
    const label=esc(row.request)+' → '+esc(pretty(row.model))+' · '+fmt(row.total);
    parts.push('<path class="rm-link" data-request="'+esc(row.request)+'" data-model="'+esc(row.model)+'" d="M'+x1+' '+y1+' C'+mx+' '+y1+' '+mx+' '+y2+' '+x2+' '+y2+'" stroke-width="'+w.toFixed(1)+'"><title>'+label+'</title></path>');
  }
  const nodeText=(x,y,anchor,cls,name,model)=>{
    const shown=cls==='rm-backend'?esc(pretty(name)):esc(name);
    const tx=x+(anchor==='end'?-12:12);
    return '<g class="rm-node'+(cls==='rm-backend'?' rm-backend':'')+'"'+(model?' data-model="'+esc(model)+'"':'')+' role=button tabindex=0 aria-label="'+shown+'"><circle cx="'+x+'" cy="'+y+'" r="5"></circle><text class="rm-node" x="'+tx+'" y="'+(y+4)+'" text-anchor="'+anchor+'">'+shown+'</text></g>';
  };
  requests.forEach((r,i)=>{parts.push(nodeText(leftX+95,leftY(i),'end','rm-request',r,null));});
  models.forEach((m,i)=>{parts.push(nodeText(rightX-95,rightY(i),'start','rm-backend',m,m));});
  svg.setAttribute('viewBox','0 0 '+W+' '+H);
  svg.innerHTML=parts.join('');
  if(note)note.textContent=en?rows.length+' flows · line width ∝ tokens · click a backend to filter':rows.length+' 条流向 · 线宽 ∝ token · 点击后端名可筛选';
  const hot=(el,on)=>{el.classList.toggle('rm-hot',on);const rq=el.getAttribute('data-request'),md=el.getAttribute('data-model');svg.querySelectorAll('g.rm-node').forEach(g=>{const gr=g.getAttribute('data-request')===null?g.getAttribute('data-model')===md:(g.textContent||'').indexOf(rq)>=0&&g.querySelector('text').getAttribute('x')<svg.getBoundingClientRect().width/2;if(gr)g.classList.toggle('rm-hot',on);});};
  svg.querySelectorAll('path.rm-link').forEach(el=>{
    el.addEventListener('mouseenter',()=>hot(el,true));
    el.addEventListener('mouseleave',()=>hot(el,false));
    el.addEventListener('focus',()=>hot(el,true));
    el.addEventListener('blur',()=>hot(el,false));
  });
  svg.querySelectorAll('g.rm-node.rm-backend').forEach(g=>{
    const model=g.getAttribute('data-model');
    const pick=()=>{if(model&&effectiveModels().indexOf(model)>=0)setModels([model]);};
    g.addEventListener('click',pick);
    g.addEventListener('keydown',ev=>{if(ev.key==='Enter'||ev.key===' '){ev.preventDefault();pick();}});
  });
}
/* ---- 月历定位器：局部渲染与交互（预览不进入统计 state/URL/storage） ---- */
function calPad2(value){return String(value).padStart(2,'0');}
function calCountText(value){
  if(value===null||value===undefined)return '—';
  try{return BigInt(value).toLocaleString('en-US');}catch(error){return String(value);}
}
function selectedCalendarModels(){
  const catalog=effectiveModels();
  return catalog.filter(model=>state.models.has(model));
}
function calMonthLabel(month,en){
  const parsed=calendarMonthParse(month);
  if(!parsed)return en?'Unavailable':'未可用';
  if(en)return ['January','February','March','April','May','June','July','August','September','October','November','December'][parsed.monthIndex]+' '+parsed.year;
  return parsed.year+'年'+(parsed.monthIndex+1)+'月';
}
function calSideText(label,value,status,en){
  if(status==='known')return label+' '+calCountText(value);
  if(status==='zero')return label+' 0'+(en?' (recorded zero)':'（可信记录 0）');
  if(status==='partial')return label+' '+(en?'known subtotal ':'已知小计 ')+calCountText(value)+(en?' (inexact)':'（不精确）');
  if(status==='unsafe')return label+(en?' cannot be verified as exact (unsafe integer)':' 不可验证为精确值（不安全整数）')+(value?' · '+(en?'known subtotal ':'已知小计 ')+calCountText(value):'');
  return label+(en?' unknown (field missing)':' 未知（字段缺失）');
}
function calCellStatus(cell,en){
  const parts=[];
  if(cell.tokenStatus==='no-selection')parts.push(en?'No models selected':'未选择模型');
  else if(!cell.hasRecord)parts.push(cell.hasAnyDayRow?(en?'Day row exists but selected models have no record; absence is not proof of zero usage.':'存在日记录但所选模型无记录；无记录不等于实际未使用。'):(en?'No day record; absence is not proof of zero usage.':'无日记录；无记录不等于实际未使用。'));
  else{
    parts.push(calSideText('Token',cell.tokens,cell.tokenStatus,en));
    parts.push(calSideText(en?'Recorded calls':'已记录调用',cell.calls,cell.callsStatus,en));
  }
  if(cell.inCoverage===false)parts.push(en?'Outside snapshot-declared coverage; the recorded value is kept.':'在快照声明覆盖之外；已保留记录。');
  else if(cell.inCoverage===null)parts.push(en?'Snapshot coverage is unknown.':'快照覆盖未知。');
  if(!cell.inRange)parts.push(en?'Outside the current statistics range.':'不在当前统计范围。');
  return parts.join(' · ');
}
function calWeekdayName(day,en){
  const names=en?['Monday','Tuesday','Wednesday','Thursday','Friday','Saturday','Sunday']:['星期一','星期二','星期三','星期四','星期五','星期六','星期日'];
  return names[calendarWeekdayMonday(day)]||'';
}
function calCellAria(cell,en){
  const selected=state.range==='custom'&&state.rangeDate===cell.day;
  return cell.day+' · '+calWeekdayName(cell.day,en)+' · '+calCellStatus(cell,en)+(selected?(en?' · Selected statistics day.':' · 已选为统计日。'):'');
}
function calCellButton(cell,en,rovingDay,strip=false){
  const selected=state.range==='custom'&&state.rangeDate===cell.day;
  const classes=['cal-cell','cal-day'];
  if(!cell.inRange)classes.push('is-outside-range');
  if(cell.outsideCoverageRecord)classes.push('is-boundary');
  if(cell.tokenStatus==='no-selection')classes.push('is-no-selection');
  if(!cell.hasRecord&&cell.tokenStatus==='no-record')classes.push('is-no-record');
  if(cell.tokenStatus==='unsafe'||cell.tokenStatus==='missing'||cell.tokenStatus==='partial'||cell.callsStatus==='unsafe'||cell.callsStatus==='missing'||cell.callsStatus==='partial')classes.push('is-unknown');
  if(cell.tokenStatus==='zero')classes.push('is-zero');
  if(cell.intensity!==null)classes.push('intensity-'+cell.intensity);
  if(selected)classes.push('is-selected');
  const unknown=cell.tokenStatus==='unsafe'||cell.tokenStatus==='missing'||cell.tokenStatus==='partial'||cell.callsStatus==='unsafe'||cell.callsStatus==='missing'||cell.callsStatus==='partial';
  const mark=cell.tokenStatus==='no-selection'?'':cell.tokenStatus==='zero'?(unknown?'0!':'0'):(!cell.hasRecord?'·':(unknown?'!':''));
  const aria=calCellAria(cell,en);
  if(strip){
    classes.push('date-strip-day');
    const weekday=(en?['Mon','Tue','Wed','Thu','Fri','Sat','Sun']:['一','二','三','四','五','六','日'])[calendarWeekdayMonday(cell.day)];
    const value=cell.tokenStatus==='known'||cell.tokenStatus==='zero'?calStripCount(cell.tokens):cell.tokenStatus==='no-record'||cell.tokenStatus==='no-selection'?'—':'?';
    return '<button type=button class="'+classes.join(' ')+'" data-strip-day="'+cell.day+'" tabindex="'+(cell.day===rovingDay?'0':'-1')+'" aria-pressed="'+(selected?'true':'false')+'" aria-label="'+esc(aria)+'" title="'+esc(aria)+'"><span class=date-strip-weekday>'+weekday+'</span><span class=date-strip-number>'+Number(cell.day.slice(8,10))+'</span><span class=date-strip-value>'+esc(value)+(unknown?'!':'')+(cell.outsideCoverageRecord?'<span class=date-strip-boundary>†</span>':'')+'</span></button>';
  }
  return '<button type=button role=gridcell class="'+classes.join(' ')+'" data-calendar-day="'+cell.day+'" tabindex="'+(cell.day===rovingDay?'0':'-1')+'" aria-selected="'+(selected?'true':'false')+'" aria-label="'+esc(aria)+'" title="'+esc(aria)+'"><span class=cal-num>'+Number(cell.day.slice(8,10))+'</span>'+(mark?'<span class=cal-mark aria-hidden=true>'+mark+'</span>':'')+'</button>';
}
function calStripCount(value){
  if(value===null)return '—';
  const count=BigInt(value),text=count.toString();
  if(count<1000n)return text;
  for(const [unit,label] of [[1000000000n,'B'],[1000000n,'M'],[1000n,'K']]){
    if(count>=unit&&count<unit*1000n){
      const whole=count/unit,tenth=count%unit*10n/unit;
      return whole.toString()+(whole<100n&&tenth?'.'+tenth:'')+label;
    }
  }
  return text[0]+(text[1]!=='0'?'.'+text[1]:'')+'e'+(text.length-1);
}
function calRevealStripDay(button){
  const strip=document.getElementById('daily-date-strip');if(!strip||!button)return;
  const box=strip.getBoundingClientRect(),item=button.getBoundingClientRect();
  if(item.left<box.left)strip.scrollLeft-=box.left-item.left;
  else if(item.right>box.right)strip.scrollLeft+=item.right-box.right;
}
function updateCalendarReadout(){
  const host=document.getElementById('daily-calendar-readout');if(!host)return;
  const picker=document.getElementById('daily-calendar-picker'),en=dashboardLanguage==='en';
  const monthPreview=picker&&picker.open&&calendarState.readoutSource==='month';
  const cells=monthPreview?calendarState.cellsByDay:calendarState.stripCellsByDay;
  const day=monthPreview?calendarState.focusDay:calendarState.stripFocusDay;
  const cell=cells&&cells.get(day);
  if(!cell){host.textContent=en?'No date available; no valid range, day record or generated day can anchor the preview.':'暂无可用日期；没有合法的范围、日记录或生成日可确定预览。';return;}
  const selected=state.range==='custom'&&state.rangeDate===cell.day,context=[];
  if(cell.hasRecord){
    if(cell.inCoverage===false)context.push(en?'Outside snapshot-declared coverage; the recorded value is kept.':'在快照声明覆盖之外；已保留记录。');
    else if(cell.inCoverage===null)context.push(en?'Snapshot coverage is unknown.':'快照覆盖未知。');
    if(!cell.inRange)context.push(en?'Outside the current statistics range.':'不在当前统计范围。');
  }else context.push(calCellStatus(cell,en));
  if(!selected)context.push(en?'Preview only; cards and details retain the current statistics range.':'仅预览；下方卡片与明细仍按当前统计范围。');
  const values=cell.hasRecord?'<strong>'+esc(calSideText('Token',cell.tokens,cell.tokenStatus,en))+'</strong><span>'+esc(calSideText(en?'Recorded calls':'已记录调用',cell.calls,cell.callsStatus,en))+'</span>':'<strong>'+(cell.tokenStatus==='no-selection'?(en?'No models selected':'未选择模型'):(en?'No recorded usage':'无已记录用量'))+'</strong>';
  host.innerHTML='<span class=calendar-readout-label>'+(selected?(en?'Specified day':'指定日'):(en?'Date preview':'日期预览'))+'</span><strong class=calendar-readout-date>'+esc(cell.day)+'</strong><span class=calendar-readout-values>'+values+'</span><span class=calendar-readout-context>'+esc(context.join(' · '))+'</span>';
}
function renderCalendar(){
  const root=document.getElementById('daily-calendar');if(!root)return;
  const grid=document.getElementById('daily-calendar-grid'),strip=document.getElementById('daily-date-strip');
  const picker=document.getElementById('daily-calendar-picker'),expanded=!!(picker&&picker.open);
  const active=document.activeElement,activeInside=!!(active&&root.contains(active));
  const activeStripDay=activeInside&&active.dataset?active.dataset.stripDay||null:null;
  const activeDay=activeInside&&active.dataset?active.dataset.calendarDay||null:null;
  const activeId=activeInside?active.id||null:null,scrollLeft=strip?strip.scrollLeft:0;
  const effDayRows=effectiveGranRows('day');
  const info=rangeInfo(),base=calendarBase(info,effDayRows,generatedDay()),key=calendarRangeKey(info);
  const reanchor=key!==calendarState.baseKey||(!calendarState.stripEnd&&!!base.day);
  if(reanchor){
    calendarState.stripEnd=base.day;calendarState.stripFocusDay=base.day;
    calendarState.month=base.month;calendarState.focusDay=base.day;
    calendarState.manual=false;calendarState.readoutSource='strip';
  }
  calendarState.baseKey=key;calendarState.base=base;
  if(!expanded)calendarState.readoutSource='strip';
  const en=dashboardLanguage==='en',month=calendarState.month,models=selectedCalendarModels();
  const coverage=DATA.snapshot&&DATA.snapshot.coverage?DATA.snapshot.coverage:null;
  const preview=calendarPreviewData(effDayRows,models,calendarState.stripEnd,month,coverage,{since:info.since,until:info.until},expanded);
  const data=preview.monthData;
  calendarState.stripCellsByDay=new Map(preview.days.map(cell=>[cell.day,cell]));
  if(!calendarState.stripCellsByDay.has(calendarState.stripFocusDay))calendarState.stripFocusDay=calendarState.stripCellsByDay.has(state.rangeDate)?state.rangeDate:(preview.days[preview.days.length-1]||{}).day||null;
  const heading=document.getElementById('daily-calendar-heading');if(heading)heading.textContent=en?'Browse dates':'日期浏览';
  const toggle=document.getElementById('daily-calendar-toggle');if(toggle)toggle.textContent=en?'Choose date':'选日期';
  const helpToggle=document.getElementById('daily-calendar-help-toggle');if(helpToggle)helpToggle.textContent=en?'Reading guide & scale':'口径与色阶';
  const monthLabel=document.getElementById('daily-calendar-month');if(monthLabel)monthLabel.textContent=calMonthLabel(month,en);
  const prev=document.getElementById('daily-calendar-prev'),next=document.getElementById('daily-calendar-next'),back=document.getElementById('daily-calendar-return');
  if(prev){prev.textContent='‹';prev.setAttribute('aria-label',en?'Previous month':'上一个月');prev.disabled=!calendarMonthShift(month,-1);}
  if(next){next.textContent='›';next.setAttribute('aria-label',en?'Next month':'下一个月');next.disabled=!calendarMonthShift(month,1);}
  if(back){
    back.hidden=!base.month;back.disabled=!base.month;
    back.textContent=base.basis==='range'?(en?'Back to range month':'返回范围月份'):base.basis==='records'?(en?'Back to records month':'返回记录月份'):(en?'Back to generated-day month':'返回生成日月份');
  }
  const note=document.getElementById('daily-calendar-note');
  if(note)note.textContent=en?('Follows the model filter ('+models.length+' selected) · select a date to change the statistics range · no record does not mean no usage · report time zone '+info.timeZone):('跟随模型筛选（已选 '+models.length+' 个）· 点日期切换统计范围 · 无记录不等于未使用 · 报告时区 '+info.timeZone);
  if(strip){
    strip.setAttribute('aria-label',en?'Consecutive report dates; recorded tokens':'连续报告日期；已记录 Token');
    strip.innerHTML=preview.days.map(cell=>calCellButton(cell,en,calendarState.stripFocusDay,true)).join('');
    strip.scrollLeft=scrollLeft;
  }
  calendarState.cellsByDay=data?new Map(data.cells.map(cell=>[cell.day,cell])):null;
  calendarState.monthOffset=data?data.firstWeekday:0;calendarState.monthDays=data?data.daysInMonth:0;calendarState.renderedMonth=data?month:null;
  if(data){
    const selectedDay=state.range==='custom'&&calendarState.cellsByDay.has(state.rangeDate)?state.rangeDate:null;
    const baseDay=base.day&&calendarState.cellsByDay.has(base.day)?base.day:null;
    if(!calendarState.cellsByDay.has(calendarState.focusDay))calendarState.focusDay=selectedDay||baseDay||data.cells[0].day;
    if(grid){
      const weekdays=en?['Mon','Tue','Wed','Thu','Fri','Sat','Sun']:['一','二','三','四','五','六','日'];
      let html='<div class="cal-row cal-weekdays" role=row>'+weekdays.map(name=>'<span class=cal-weekday role=columnheader>'+name+'</span>').join('')+'</div>';
      for(const week of data.weeks)html+='<div class=cal-row role=row>'+week.map(cell=>cell?calCellButton(cell,en,calendarState.focusDay):'<span class="cal-cell is-placeholder" role=gridcell aria-hidden=true></span>').join('')+'</div>';
      grid.innerHTML=html;
    }
  }else if(grid)grid.innerHTML='';
  const status=document.getElementById('daily-calendar-status');
  if(status){
    const cells=preview.days.concat(data?data.cells:[]),parts=[];
    const first=coverage&&coverage.first_day,last=coverage&&coverage.last_day;
    if(!isoDayValid(first)||!isoDayValid(last)||first>last)parts.push(en?'Snapshot coverage boundaries are unknown or invalid; no coverage is assumed.':'快照覆盖边界未知或顺序无效；不假定覆盖范围。');
    else if(cells.some(cell=>cell.outsideCoverageRecord))parts.push(en?'Records outside snapshot-declared coverage are kept and flagged †; log completeness is unproven.':'覆盖声明外的记录已保留并标记 †；日志完整性仍无法证明。');
    else if(cells.some(cell=>cell.inCoverage===false))parts.push(en?'Some preview dates are outside snapshot-declared coverage.':'部分预览日期在快照声明覆盖之外。');
    if(!models.length)parts.push(en?'No models selected; no zero is painted.':'未选择模型；不绘制 0。');
    if(cells.some(cell=>['unsafe','missing','partial'].includes(cell.tokenStatus)||['unsafe','missing','partial'].includes(cell.callsStatus)))parts.push(en?'! marks missing or inexact tokens / calls; inspect the date readout for details.':'! 表示 Token 或调用缺字段/不精确；请查看对应日期读数。');
    if(!preview.days.length)parts.push(en?'No valid date anchor is available.':'暂无合法日期锚点。');
    if(calendarState.manual&&expanded)parts.push(en?'Browsing a month only; the date strip and statistics range are unchanged.':'仅浏览月份；日期条与统计范围未改变。');
    if(base.basis==='generated')parts.push(en?'Initial date falls back to the generated day.':'初始日期回退到生成日。');
    status.textContent=parts.join(' · ');
  }
  const explanation=document.getElementById('daily-calendar-explanation');
  if(explanation)explanation.textContent=en?'The strip shows up to seven consecutive report dates, not seven recorded days. Token shades are relative to this strip; month cells use their own month maximum and are not comparable across months. Compact strip values are abbreviated; the date readout and accessible names retain full integers. Calls count normalized log records, not necessarily API requests. No record, missing fields and unsafe values are not recorded zero. Month navigation only previews dates; selecting a day changes the statistics range.':'日期条显示最多七个连续报告日期，并非七个有记录日。Token 色阶按本条带相对计算；月格按各自月份最大值计算，不可跨月比较。条带采用紧凑缩写，日期读数与可读名称保留完整整数。调用计数为归一化日志记录，不保证等于 API 请求。无记录、缺字段与不安全值不等于可信记录 0。月份导航只作预览，选日才切换统计范围。';
  const legend=document.getElementById('daily-calendar-legend');
  if(legend){
    const swatch=(classes,label)=>'<li><span class="cal-swatch '+classes+'" aria-hidden=true></span>'+esc(label)+'</li>';
    legend.innerHTML=swatch('intensity-0',en?'Recorded zero':'可信记录 0')+swatch('intensity-1','1')+swatch('intensity-2','2')+swatch('intensity-3','3')+swatch('intensity-4','4')+swatch('is-gap-sample',en?'— No record / no selection':'— 无记录/未选模型')+swatch('is-unknown-sample',en?'! Unknown / inexact':'! 未知/不精确');
  }
  updateCalendarReadout();
  if(activeInside){
    let target=activeStripDay&&strip?strip.querySelector('[data-strip-day="'+activeStripDay+'"]'):null;
    if(!target&&activeDay&&expanded&&grid)target=grid.querySelector('[data-calendar-day="'+activeDay+'"]');
    if(!target&&activeId){const candidate=document.getElementById(activeId);if(candidate&&(!picker||!picker.contains(candidate)||expanded||candidate===toggle))target=candidate;}
    if(!target&&activeStripDay&&strip)target=strip.querySelector('[data-strip-day="'+calendarState.stripFocusDay+'"]');
    if(!target&&activeDay)target=expanded&&grid?grid.querySelector('[data-calendar-day="'+calendarState.focusDay+'"]'):toggle;
    if(target&&!target.hidden&&!target.disabled&&root.contains(target))target.focus({preventScroll:true});
  }
  if(strip&&(reanchor||activeStripDay))calRevealStripDay(strip.querySelector('[data-strip-day="'+calendarState.stripFocusDay+'"]'));
}
(function bindDailyCalendar(){
  const root=document.getElementById('daily-calendar');if(!root)return;
  const grid=document.getElementById('daily-calendar-grid'),strip=document.getElementById('daily-date-strip');
  const picker=document.getElementById('daily-calendar-picker'),toggle=document.getElementById('daily-calendar-toggle');
  const prev=document.getElementById('daily-calendar-prev'),next=document.getElementById('daily-calendar-next'),back=document.getElementById('daily-calendar-return');
  const shiftMonth=delta=>{
    const target=calendarMonthShift(calendarState.month,delta);if(!target)return;
    calendarState.month=target;calendarState.manual=true;calendarState.focusDay=null;calendarState.readoutSource='month';
    renderCalendar();
  };
  if(prev)prev.addEventListener('click',()=>shiftMonth(-1));
  if(next)next.addEventListener('click',()=>shiftMonth(1));
  if(back)back.addEventListener('click',()=>{
    const base=calendarState.base;if(!base||!base.month)return;
    calendarState.month=base.month;calendarState.manual=false;calendarState.focusDay=base.day;calendarState.readoutSource='month';
    renderCalendar();
  });
  if(picker){
    picker.addEventListener('toggle',()=>renderCalendar());
    picker.addEventListener('keydown',event=>{
      if(event.key!=='Escape'||!picker.open)return;
      event.preventDefault();event.stopPropagation();picker.open=false;calendarState.readoutSource='strip';
      updateCalendarReadout();if(toggle)toggle.focus({preventScroll:true});
    });
  }
  const chooseDay=day=>{
    if(!isoDayValid(day))return;
    if(applyRange('custom',day)){
      if(picker)picker.open=false;
      calendarState.readoutSource='strip';updateCalendarReadout();
      const details=document.getElementById('daily-table-details');if(details){details.open=true;renderDailyTableContent();}
      const region=document.getElementById('daily-table-region');if(region)region.focus();
    }
  };
  if(strip){
    strip.addEventListener('click',event=>{const button=event.target.closest('[data-strip-day]');if(button)chooseDay(button.dataset.stripDay);});
    strip.addEventListener('focusin',event=>{
      const button=event.target.closest('[data-strip-day]');if(!button)return;
      calendarState.stripFocusDay=button.dataset.stripDay;calendarState.readoutSource='strip';
      for(const item of strip.querySelectorAll('[data-strip-day]'))item.tabIndex=item===button?0:-1;
      calRevealStripDay(button);updateCalendarReadout();
    });
    strip.addEventListener('keydown',event=>{
      const button=event.target.closest('[data-strip-day]');if(!button)return;
      const buttons=Array.from(strip.querySelectorAll('[data-strip-day]')),index=buttons.indexOf(button);
      let nextIndex=null;
      if(event.key==='ArrowLeft')nextIndex=index-1;
      else if(event.key==='ArrowRight')nextIndex=index+1;
      else if(event.key==='Home')nextIndex=0;
      else if(event.key==='End')nextIndex=buttons.length-1;
      else return;
      event.preventDefault();const target=buttons[Math.min(buttons.length-1,Math.max(0,nextIndex))];
      if(target){target.focus({preventScroll:true});calRevealStripDay(target);}
    });
  }
  if(!grid)return;
  grid.addEventListener('click',event=>{const button=event.target.closest('[data-calendar-day]');if(button&&picker&&picker.open)chooseDay(button.dataset.calendarDay);});
  grid.addEventListener('focusin',event=>{
    const button=event.target.closest('[data-calendar-day]');if(!button||!picker||!picker.open)return;
    calendarState.focusDay=button.dataset.calendarDay;calendarState.readoutSource='month';
    for(const item of grid.querySelectorAll('[data-calendar-day]'))item.tabIndex=item===button?0:-1;
    updateCalendarReadout();
  });
  grid.addEventListener('keydown',event=>{
    const button=event.target.closest('[data-calendar-day]');if(!button||!picker||!picker.open)return;
    const day=button.dataset.calendarDay,dayNumber=Number(day.slice(8,10));
    let nextNumber=null;
    if(event.key==='ArrowLeft')nextNumber=dayNumber-1;
    else if(event.key==='ArrowRight')nextNumber=dayNumber+1;
    else if(event.key==='ArrowUp')nextNumber=dayNumber-7;
    else if(event.key==='ArrowDown')nextNumber=dayNumber+7;
    else if(event.key==='Home')nextNumber=1;
    else if(event.key==='End')nextNumber=calendarState.monthDays;
    else return;
    event.preventDefault();nextNumber=Math.min(calendarState.monthDays,Math.max(1,nextNumber));
    const nextDay=calendarState.month+'-'+calPad2(nextNumber);calendarState.focusDay=nextDay;
    const target=grid.querySelector('[data-calendar-day="'+nextDay+'"]');
    for(const item of grid.querySelectorAll('[data-calendar-day]'))item.tabIndex=item===target?0:-1;
    if(target)target.focus({preventScroll:true});updateCalendarReadout();
  });
})();
function glmCompareHintText(){
  const effModels=typeof effectiveModels==='function'?effectiveModels():(DATA.models||[]);
  const seats=GLM_SEATS.filter(seat=>Array.isArray(effModels)&&effModels.includes(seat.model)&&state.models.has(seat.model));
  return seats.map(seat=>esc(seat.label)+'（'+esc(seat.model)+'）').join(' / ');
}
function renderGLMCompare(){
  const host=document.getElementById('glm-compare');if(!host)return;
  const info=rangeInfo();
  const en=dashboardLanguage==='en',button=document.getElementById('glm-compare-btn');
  const stats=GLM_SEATS.map(glmSeatStats);
  const catalogSeats=stats.filter(item=>item.catalog);
  if(button)button.textContent=en?'Compare GLM':'GLM 对比';
  if(!catalogSeats.length){
    if(button)button.hidden=true;
    host.innerHTML='<div class=glm-head><b>'+(en?'GLM comparison · two-step lookup':'GLM 对比 · 两步查数')+'</b><span class=scope-tag>'+esc(rangeLabel(info))+'</span></div><p class=glm-empty>'+(en?'Neither the report catalog nor day rows contain ':'本报告目录与日级记录均未出现 ')+GLM_SEATS.map(s=>esc(s.label)).join(' / ')+(en?'; missing models are not added to DATA.models or the filter.':'；不会把缺失模型加入 DATA.models 或筛选。')+'</p>';
    return;
  }
  if(button)button.hidden=false;
  const activeSeats=catalogSeats.filter(item=>item.selected);
  const missingCards=stats.filter(item=>!item.catalog).map(item=>'<div class="glm-card is-missing"><b>'+esc(item.seat.label)+'</b><p>'+(en?'No independent label / no recorded usage; not added to the model catalog.':'无独立标签／无已记录用量；不加入模型目录。')+'</p></div>').join('');
  const dayRows=(typeof effectiveGranRows==='function'?effectiveGranRows('day'):(DATA.day||[])).filter(row=>dayInRange(row.period,info)).filter(row=>activeSeats.some(seat=>Object.prototype.hasOwnProperty.call(row.models||{},seat.seat.model)||Object.prototype.hasOwnProperty.call(row.model_calls||{},seat.seat.model)));
  const cards=activeSeats.map(item=>{
    const noRows=!item.days;
    const cost=mergeDailyCosts(item.costs);
    const stat=(value,enLabel,zhLabel)=>{
      if(noRows)return '<div><dt>'+(en?enLabel:zhLabel)+'</dt><dd><span class=dim>'+(en?'No recorded usage':'无已记录用量')+'</span></dd></div>';
      return '<div><dt>'+(en?enLabel:zhLabel)+'</dt><dd>'+value+'</dd></div>';
    };
    return '<div class=glm-card><b>'+esc(item.seat.label)+'</b><dl class=glm-stats>'+stat(item.exact?safeCountCell(item.tokens):'<span class=warn>'+(en?'Cannot verify exact value':'无法验证精确值')+'</span>','Tokens','Token')+stat(item.exact?safeCountCell(item.calls):'<span class=warn>'+(en?'Cannot verify exact value':'无法验证精确值')+'</span>','Recorded calls','已记录调用')+'<div><dt>'+(en?'Active days':'活跃日')+'</dt><dd>'+(noRows?'<span class=dim>'+(en?'—':'—')+'</span>':item.days)+'</dd></div><div><dt>'+(en?'Cost':'费用')+'</dt><dd>'+(noRows?'<span class=dim>'+(en?'No recorded usage':'无已记录用量')+'</span>':dailyCostCell(cost))+'</dd></div></dl><small>'+(en?'In the current model filter':'当前模型筛选内')+' · '+(noRows?(en?'No day rows in this range':'本范围无日记录'):(en?'Range lookup complete':'范围查数完成'))+'</small></div>';
  }).join('');
  const seatsLabel=(glmCompareHintText()||(en?'No GLM identity selected':'未选择 GLM 身份'))+(en?' · follows the model filter':' · 跟随模型筛选');
  const detail=dayRows.length?'<details class="cost-details glm-details"><summary>'+(en?'Daily rows':'每日明细')+' · '+dayRows.length+' '+(en?'rows':'行')+'</summary><div class=table-scroll tabindex=0 role=region aria-label="'+(en?'GLM daily comparison, horizontally scrollable':'GLM 每日对比，可横向滚动')+'"><table class="detail-table glm-table"><thead><tr><th>'+(en?'Date':'日期')+'</th>'+activeSeats.map(item=>'<th>'+esc(item.seat.label)+' Token</th><th>'+esc(item.seat.label)+(en?' calls':' 调用')+'</th>').join('')+'</tr></thead><tbody>'+dayRows.map(row=>{
    return '<tr><td>'+esc(row.period)+'</td>'+activeSeats.map(item=>{
      const model=item.seat.model,t=Number(row.models?.[model]||0),c=Number((row.model_calls||{})[model]||0);
      const hasT=Object.prototype.hasOwnProperty.call(row.models||{},model),hasC=Object.prototype.hasOwnProperty.call(row.model_calls||{},model);
      return '<td class=num>'+(hasT?safeCountCell(t):'<span class=dim>·</span>')+'</td><td class=num>'+(hasC?safeCountCell(c):'<span class=dim>·</span>')+'</td>';
    }).join('')+'</tr>';
  }).join('')+'</tbody></table></div></details>':'';
  host.innerHTML='<div class=glm-head><b>'+(en?'GLM comparison · two-step lookup':'GLM 对比 · 两步查数')+'</b><span class=scope-tag>'+esc(rangeLabel(info))+' · '+seatsLabel+'</span></div><p class=glm-note>'+(en?'Only identities actually present in DATA.models are compared; a seat with no day rows in this range shows "no recorded usage" — absence of records is not proof of zero actual usage.':'仅对比 DATA.models 中实际存在的身份；范围内无日记录的席位显示“无已记录用量”——无记录不等于实际未使用。')+'</p>'+(activeSeats.length?'<div class=glm-grid>'+cards+missingCards+'</div>'+detail:missingCards+'<p class=glm-empty>'+(en?'No recorded GLM identities are selected in the current model filter; tick them (or use Compare GLM) to see this range.':'当前模型筛选未选中已记录的 GLM 身份；勾选模型（或点 GLM 对比）后查看本范围。')+'</p>');
}

let previousModels=null;
function announceViewChange(message,targets=[]){
  const capsule=document.getElementById('view-capsule');capsule.classList.remove('state-ack');void capsule.offsetWidth;capsule.classList.add('state-ack');
  targets.forEach(id=>{const card=document.getElementById(id);if(!card||card.offsetParent===null)return;card.classList.remove('state-changed');void card.offsetWidth;card.classList.add('state-changed');});
  if(message)toast(message);
}
function signalVisible(signal){
  if(!signal)return false;
  if(signal.type==='model')return effectiveModels().includes(signal.id)&&state.models.has(signal.id);
  if(signal.type==='period')return validFocus(signal.id,state.gran);
  if(signal.type==='project')return scopedEntities('project').some(item=>item[2]===signal.id);
  if(signal.type==='session')return scopedEntities('session').some(item=>item[2]===signal.id);
  return false;
}
function reconcileSignalState(){
  if(signalState.peek&&!signalVisible(signalState.peek)){signalState.peek=null;signalState.peekSource=null;}
  if(signalState.pinnedSignal&&!signalVisible(signalState.pinnedSignal))signalState.pinnedSignal=null;
}
function setModels(next,label){clearScrub();resetInterval();peakState.period=null;
  const nextOther=arguments[2];
  previousModels=new Set(state.models);previousOtherModels=new Set(state.otherModels);
  state.models=new Set(next);
  if(nextOther!==undefined){
    state.otherModels=new Set(nextOther);
  }else if(state.models.has('other')&&!previousModels.has('other')){
    allOtherSubModels().forEach(name=>state.otherModels.add(name));
  }else if(!state.models.has('other')){
    state.otherModels.clear();
  }
  reconcileTrailState();invalidateDerived();reconcileSignalState();renderFilters();renderDataViews();
  announceViewChange(label||('模型筛选已更新 · '+selectedModelDisplayCount().selected+'/'+selectedModelDisplayCount().total+' 个模型'),['section-overview','section-trend','section-top']);
}
function selectedModelDisplayCount(){
  const effModels=effectiveModels(),named=effModels.filter(m=>m!=='other'),subs=allOtherSubModels();
  if(!effModels.includes('other')||!subs.length){
    const active=effectiveActiveModelSet();
    return {selected:active.size,total:effModels.length};
  }
  const selected=named.filter(m=>state.models.has(m)).length+subs.filter(m=>state.models.has('other')&&state.otherModels.has(m)).length;
  return {selected,total:named.length+subs.length};
}
function renderFilterLedger(){
  const rows=scopedGranRows(),all=sumBy(rows,'total'),en=dashboardLanguage==='en',active=effectiveActiveModelSet();
  const selected=sumWhere(rows,r=>sumWhere(Object.entries(r.models||{}),([m,v])=>m==='other'?effectiveOtherValue(r.period,state.gran,v):(active.has(m)?v:0)));
  const count=selectedModelDisplayCount();
  document.getElementById('filter-summary').innerHTML=en?'Selected <b>'+count.selected+'/'+count.total+'</b> models · covering <b>'+pct(selected,all)+'</b> Token · <span class=scope-tag>'+esc(rangeLabel())+'</span>':'已选 <b>'+count.selected+'/'+count.total+'</b> 个模型 · 覆盖 <b>'+pct(selected,all)+'</b> Token · <span class=scope-tag>'+esc(rangeLabel())+'</span>';
  document.getElementById('filter-undo').disabled=!previousModels;
}
function renderFilters(){
  const box=document.getElementById('filters');
  const effModels=effectiveModels();
  if(effModels.length===0){ box.innerHTML='<span class=hint>'+(dashboardLanguage==='en'?'No model data':'无模型数据')+'</span>'; renderFilterLedger(); return; }
  const wasOpen=!!box.querySelector('#more-models-dropdown[open]');
  const subs=effModels.includes('other')?allOtherSubModels():[];
  const namedModels=effModels.filter(m=>m!=='other'||!subs.length);
  const en=dashboardLanguage==='en';
  let html=namedModels.map(m=>{
    const on=state.models.has(m);
    return '<label class="chip'+(on?'':' off')+'"'+dataSignalAttrs('model',m,pretty(m),0,'filters',false)+'><input type=checkbox value="'+esc(m)+'" '+(on?'checked':'')+'><span class=cdot style="background:'+modelColor(m)+'"></span>'+esc(pretty(m))+'</label>';
  }).join('');
  if(subs.length){
    const subCount=subs.filter(name=>state.models.has('other')&&state.otherModels.has(name)).length;
    const summaryLabel=en?'More models ('+subCount+'/'+subs.length+')':'更多模型 ('+subCount+'/'+subs.length+')';
    html+='<details class="more-models-dropdown" id="more-models-dropdown"'+(wasOpen?' open':'')+'><summary class="chip more-models-trigger'+(subCount?'':' off')+'">'+esc(summaryLabel)+' ▾</summary><div class="more-models-menu" role="group" aria-label="'+esc(en?'More models':'更多模型')+'">'+subs.map(name=>{
      const on=state.models.has('other')&&state.otherModels.has(name),sources=otherModelSources(name);
      const srcTag=sources.length?'<small class="more-model-source">'+esc(sources.join(', '))+'</small>':'';
      return '<label class="more-model-option'+(on?'':' off')+'"><input type=checkbox data-other-filter="'+esc(name)+'" '+(on?'checked':'')+'><span class=cdot style="background:'+modelColor('other')+'"></span><span class="more-model-name">'+esc(name)+'</span>'+srcTag+'</label>';
    }).join('')+'</div></details>';
  }
  box.innerHTML=html;
  box.querySelectorAll('input[value]').forEach(cb=>{
    cb.addEventListener('change',e=>{const next=new Set(state.models);e.target.checked?next.add(e.target.value):next.delete(e.target.value);setModels(next);});
    cb.closest('.chip').title=en?'Click to toggle model filter':'点击切换模型筛选';
  });
  box.querySelectorAll('input[data-other-filter]').forEach(cb=>{
    cb.addEventListener('change',e=>toggleOtherSubModel(e.target.dataset.otherFilter));
  });
  renderFilterLedger();
}
function rangePresetLabel(preset,english){
  const labels={all:['全部报告','All report'],today:['今天','Today'],yesterday:['昨天','Yesterday'],last7:['近 7 天','Last 7 days'],custom:['指定日','Specific day']};
  const item=labels[preset]||labels.all;return english?item[1]:item[0];
}
function renderRangeUI(){
  const host=document.getElementById('range-presets');if(!host)return;
  const info=rangeInfo(),english=dashboardLanguage==='en';
  host.setAttribute('aria-label',english?'Statistics date range':'统计日期范围');
  const controls=document.getElementById('range-controls');if(controls)controls.setAttribute('aria-label',english?'Statistics date range':'统计日期范围');
  host.innerHTML=RANGE_PRESETS.map(preset=>'<button type=button class="range-btn'+(info.preset===preset?' on':'')+'" data-range="'+preset+'" aria-pressed="'+String(info.preset===preset)+'">'+esc(rangePresetLabel(preset,english))+'</button>').join('');
  const input=document.getElementById('range-date');
  const picker=document.getElementById('range-date-picker');
  const pickBtn=document.getElementById('range-date-pick');
  const dateValue=state.range==='custom'?state.rangeDate:'';
  if(input){
    input.value=dateValue;
    input.placeholder='YYYY-MM-DD';
    input.setAttribute('aria-label',english?'Specific day for dashboard statistics (YYYY-MM-DD)':'指定日期（仪表盘统计，YYYY-MM-DD）');
  }
  if(picker)picker.value=isoDayValid(dateValue)?dateValue:'';
  if(pickBtn){
    const pickLabel=english?'Choose date from calendar':'从日历选择日期';
    pickBtn.setAttribute('aria-label',pickLabel);
    pickBtn.title=pickLabel;
  }
  const ledger=document.getElementById('range-ledger');
  if(ledger){
    const coverage=rangeCoverageInfo(info);
    const anchor=info.anchor?((english?'Generated day ':'生成日 ')+info.anchor):(english?'Generated day unknown':'生成日未知');
    const source=info.anchored?(english?'generated-day fallback':'生成日回退'):(english?'report-timezone Intl':'报告时区 Intl');
    const covered=coverage.hasCoverage?coverage.first+' → '+coverage.last:(english?'unknown':'未知');
    let rangeState=english?'All report; date range does not hide any day.':'全部报告；日期范围没有隐藏任何日期。';
    if(info.since){
      if(coverage.status==='outside')rangeState=english?'Outside snapshot coverage; no silent clamp.':'超出快照覆盖范围；不会静默夹回有数据日。';
      else if(coverage.status==='empty')rangeState=english?'No recorded usage within snapshot coverage.':'覆盖范围内无已记录用量。';
      else if(coverage.status==='unknown')rangeState=english?'Snapshot coverage unknown; the range is applied as requested.':'快照覆盖未知；按请求范围应用。';
      else rangeState=english?'Range is within snapshot coverage.':'范围在快照覆盖内。';
      if(coverage.todayLimited)rangeState=(english?'Today · through the current snapshot. ':'今天 · 截至当前快照。')+rangeState;
    }
    const detail=(english?'Anchor: ':'锚点：')+anchor+' · '+(english?'timezone ':'时区 ')+info.timeZone+' · '+source;
    const coverageText=(english?'Snapshot coverage ':'快照覆盖 ')+covered+' · '+rangeState;
    ledger.innerHTML='<span class=scope-tag>'+esc(rangeLabel(info))+'</span><span class=range-detail>'+esc(detail)+'</span><span class="range-detail range-coverage'+(coverage.status==='outside'?' warn':'')+'">'+esc(coverageText)+'</span>';
  }
  state.renderedRangeStateKey=rangeStateKeyFor(info);
}
function refreshRelativeRange(){
  if(state.renderedRangeStateKey===computedRangeStateKey())return false;
  if(state.focusPeriod&&!periodTouchesRange(state.focusPeriod,state.gran))state.focusPeriod=null;
  resetInterval();peakState.period=null;clearScrub();invalidateDerived();
  renderRangeUI();reconcileSignalState();renderFilterLedger();renderDataViews();
  return true;
}
function applyRange(preset,date=''){
  if(!RANGE_PRESETS.includes(preset))preset='all';
  if(preset==='custom'&&!isoDayValid(date)){toast('请选择有效的指定日期');renderRangeUI();return false;}
  const nextDate=preset==='custom'?date:'';
  if(state.range===preset&&state.rangeDate===nextDate){
    if(!refreshRelativeRange())renderRangeUI();
    return true;
  }
  const hadFocus=!!state.focusPeriod;
  state.range=preset;state.rangeDate=nextDate;
  if(state.focusPeriod&&!periodTouchesRange(state.focusPeriod,state.gran))state.focusPeriod=null;
  resetInterval();peakState.period=null;clearScrub();
  reconcileSignalState();invalidateDerived();renderRangeUI();renderFilterLedger();renderDataViews();
  const focusNote=hadFocus&&!state.focusPeriod?'；原时光探针不在范围内，已退出':'';
  announceViewChange('日期范围已更新 · '+rangeLabel()+focusNote,['section-overview','section-trend','section-top']);
  return true;
}
document.getElementById('range-presets').addEventListener('click',event=>{
  const button=event.target.closest('button[data-range]');if(!button)return;
  const preset=button.dataset.range;
  if(preset==='custom'){
    const input=document.getElementById('range-date');
    if(state.range==='custom'&&isoDayValid(state.rangeDate)){applyRange('custom',state.rangeDate);return;}
    if(input){input.focus();try{input.showPicker?.();}catch(e){}}
    return;
  }
  applyRange(preset);
});
document.getElementById('range-date').addEventListener('change',event=>{
  const value=String(event.target.value||'').trim();
  if(!isoDayValid(value)){toast('请选择有效的指定日期');renderRangeUI();return;}
  const details=document.getElementById('daily-table-details');if(details)details.open=true;
  applyRange('custom',value);
});
document.getElementById('range-date').addEventListener('keydown',event=>{
  if(event.key==='Escape'){event.preventDefault();return;}
  if(event.key==='Enter'){
    event.preventDefault();
    const value=String(event.target.value||'').trim();
    if(!isoDayValid(value)){toast('请选择有效的指定日期');renderRangeUI();return;}
    const details=document.getElementById('daily-table-details');if(details)details.open=true;
    applyRange('custom',value);
  }
});
document.getElementById('range-date-pick')?.addEventListener('click',()=>{
  const picker=document.getElementById('range-date-picker');if(!picker)return;
  const input=document.getElementById('range-date');
  if(input&&isoDayValid(input.value))picker.value=input.value;
  try{if(typeof picker.showPicker==='function')picker.showPicker();else picker.click();}catch(e){picker.click();}
});
document.getElementById('range-date-picker')?.addEventListener('change',event=>{
  const value=event.target.value;
  if(!isoDayValid(value))return;
  const details=document.getElementById('daily-table-details');if(details)details.open=true;
  applyRange('custom',value);
});
document.getElementById('filter-all').addEventListener('click',()=>setModels(DATA.models,'已选择全部模型',rawAllOtherSubModels()));
document.getElementById('filter-none').addEventListener('click',()=>setModels([],'已清空模型筛选',[]));
document.getElementById('filter-undo').addEventListener('click',()=>{if(!previousModels)return;clearScrub();const prevO=previousOtherModels;state.models=new Set(previousModels);state.otherModels=prevO?new Set(prevO):new Set(state.models.has('other')?allOtherSubModels():[]);previousModels=null;previousOtherModels=null;reconcileTrailState();invalidateDerived();reconcileSignalState();renderFilters();renderDataViews();announceViewChange('已撤销上一次模型筛选',['section-overview','section-trend','section-top']);});

function lbRows(items,sessionRows=false,kind='project'){
  if(!items || !items.length) return contextEmptyHTML(kind);
  const filtered=items.map(it=>{const parts=sortedModels(it[3]).filter(([m])=>state.models.has(m)),total=parts.reduce((a,[,v])=>a+v,0);return {it,parts,total};}).filter(x=>x.total>0);
  if(!filtered.length)return contextEmptyHTML(kind);
  const max=Math.max(1,...filtered.map(x=>x.total)),en=dashboardLanguage==='en';
  return filtered.map(({it,parts,total},i)=>{
    const w=total/max*100,name=it[0]||(sessionRows?(en?'Untitled session':'未命名会话'):(it[2]||'')),full=name,dom=parts[0],comp=parts.map(([m,v])=>'<i style="width:'+(v/total*100).toFixed(1)+'%;background:'+modelColor(m)+'" title="'+esc(pretty(m))+' '+pct(v,total)+'"></i>').join('');
    const aria=sessionRows?(en?'Session '+name+', '+fmt(total)+' Tokens; click or press Enter to Pin in Signal Dock':'会话 '+name+'，'+fmt(total)+' Token，点击或按 Enter Pin 到 Signal Dock'):(en?'Project '+name+', '+fmt(total)+' Tokens; click or press Enter to Pin in Signal Dock':'项目 '+name+'，'+fmt(total)+' Token，点击或按 Enter Pin 到 Signal Dock');
    const attrs=sessionRows?' role="button" tabindex="0" data-i18n-skip data-session="'+esc(it[2]||it[0])+'" data-session-label="'+esc(name)+'"'+dataSignalAttrs('session',it[2]||it[0],name,total,'top')+' aria-label="'+esc(aria)+'"':' role="button" tabindex="0" data-i18n-skip'+dataSignalAttrs('project',it[2]||it[0],name,total,'top')+' aria-label="'+esc(aria)+'"';
    return '<div class=lb-row'+attrs+'><span class=rk>'+String(i+1).padStart(2,'0')+'</span>'
      +'<span class=lb-name title="'+esc(full)+'">'+esc(name)+'</span>'
      +'<span class=lb-bar><i style="width:'+w.toFixed(1)+'%"></i></span>'
      +'<span class=lb-val>'+human(total)+'</span><span class=lb-comp>'+comp+'</span><span class=lb-dom>'+(dom?(en?'Primary ':'主力 ')+esc(pretty(dom[0]))+(en?' · Current model-filter composition':' · 当前模型筛选构成'):'')+'</span></div>';
  }).join('');
}
function renderTop(){
  const detail=focusDetail(), cwds=detail?detail.top_cwds:selectedTopEntities('project'), sessions=detail?detail.top_sessions:selectedTopEntities('session'), en=dashboardLanguage==='en';
  document.getElementById('top-cwd').innerHTML = lbRows(cwds,false,'project');
  document.getElementById('top-sess').innerHTML = lbRows(sessions,true,'session');
  document.getElementById('top-hint').textContent=en?((state.focusPeriod?'Current probe period · ':'')+'Top lists recomputed for current model filters · Hover to Peek; Pin to explore from Signal Dock'):((state.focusPeriod?'当前回看期 · ':'')+'按当前模型筛选重新计算 Top · 悬停 Peek，点击 Pin 后从 Signal Dock 深入');
}

const PROJECT_URL='https://github.com/LingXi-fur/tokens';
function projectLinkHTML(label=null,className='project-link'){
  const copy=label||(dashboardLanguage==='zh'?'在 GitHub 查看项目':'View project on GitHub');
  return '<a class="'+className+'" href="'+PROJECT_URL+'" target="_blank" rel="noopener noreferrer">'+esc(copy)+'</a>';
}
// All destinations are fixed. Never attach dashboard filters, the current URL,
// a checkpoint, usage totals or generated diagnostics to a feedback request.
function openDashboardFeedback(opener) {
  if (activeModal()) return;
  const en = dashboardLanguage === 'en';
  const label = (zh, english) => en ? english : zh;
  let modal = document.getElementById('feedback-modal');
  if (!modal) {
    modal = document.createElement('div');
    modal.id = 'feedback-modal';
    modal.className = 'modal';
    modal.setAttribute('data-i18n-skip', '');
    modal.setAttribute('aria-hidden', 'true');
    document.body.append(modal);
    const hide = () => closeModal(modal);
    modal.onclick = e => { if (e.target === modal || e.target.id === 'feedback-close') hide(); };
    modal.onkeydown = e => {
      e.stopPropagation();
      if (e.key === 'Escape') {
        e.preventDefault();
        hide();
      } else if (e.key === 'Tab') trapModalFocus(e, modal);
      else if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') e.preventDefault();
    };
  }
  // Start with a local explanation, then let the user choose an external link.
  const heading = label('反馈与建议', 'Send feedback');
  const privacy = label('GitHub 上的反馈公开可见。请只描述操作、预期和实际结果，勿贴看板截图、日志、起点文件或密钥。',
    'GitHub issues are public. Describe your steps, expected result and actual result. Leave out screenshots, logs, checkpoint files and secrets.');
  const help = label('链接会在新标签页打开。看板不会自动发送数据。', 'Links open a new tab. No dashboard data is sent automatically.');
  const link = (path, text) =>
    '<a href="' + PROJECT_URL + path + '" target="_blank" rel="noopener noreferrer" referrerpolicy="no-referrer">' +
      esc(text) + '<span aria-hidden="true"> ↗</span></a>';
  modal.innerHTML = '<div class="help-sheet feedback-sheet" role="dialog" aria-modal="true" aria-labelledby="feedback-title" aria-describedby="feedback-notice">' +
    '<div class="help-head"><h3 id="feedback-title">' + heading + '</h3>' +
    '<button class="help-close" type="button" id="feedback-close" aria-label="' + label('关闭反馈', 'Close feedback') + '">×</button></div>' +
    '<p id="feedback-notice">' + privacy + '</p><div class="feedback-choices">' +
    link('/issues/new?template=first-run.yml', label('使用时卡住了', 'I got stuck')) +
    link('/issues/new?template=bug.yml', label('报告错误', 'Report a bug')) +
    link('/issues/new?template=feature.yml', label('提个建议', 'Suggest a feature')) +
    link('/issues', label('查看反馈进度', 'Track issues')) +
    '</div><p class="feedback-hint">' + help + '</p>' +
    link('/security/advisories/new', label('私下报告安全漏洞', 'Report a vulnerability privately')) + '</div>';
  // Escape must reach the dialog even in the same event loop turn as the click.
  showModal(modal, opener);
  document.getElementById('feedback-close').focus();
}
function renderFooter(){
  const h=DATA.hourly||[], peak=peakHourOf(h), en=dashboardLanguage==='en', lines=en?[
    'by <b>LingXi</b> · the full report holds <b>'+human(sumBy(DATA.day,'total'))+'</b> tokens of traces.',
    'Full-report cache remembered <b>'+human(DATA.cache_read||0)+'</b> tokens for you.',
    'Full-report compute most often lights up at <b>'+String(Math.max(0,peak)).padStart(2,'0')+':00</b>.',
    'Generated locally · no data left this computer.'
  ]:[
    'by <b>LingXi</b> · 全报告装载了 <b>'+human(sumBy(DATA.day,'total'))+'</b> Token 的痕迹。',
    '全报告缓存替你记住了 <b>'+human(DATA.cache_read||0)+'</b> Token。',
    '全报告算力最常在 <b>'+String(Math.max(0,peak)).padStart(2,'0')+':00</b> 亮起。',
    '纯本地生成 · 没有任何数据离开这台电脑。'
  ];
  if(_ach)lines.splice(2,0,'<b>'+fmt(_ach.all.length-_ach.got)+'</b> '+(dashboardLanguage==='en'?'achievements still waiting to be discovered.':'枚成就仍在数据深处沉睡。'));
  const credit=dashboardLanguage==='zh'?'由开源项目 <b>tokens</b> 本地生成 · ':'Generated locally by open-source project <b>tokens</b> · ',banner=document.getElementById('demo-banner');
  banner.hidden=!IS_DEMO;
  if(IS_DEMO)banner.innerHTML=dashboardLanguage==='zh'?'<b>合成 Demo</b><span>仅使用生成的示例数据；未读取本机 AI CLI 日志。</span>'+projectLinkHTML('在 GitHub Star 或 Clone','demo-project-link'):'<b>Synthetic Demo</b><span>Generated sample data only; no local AI CLI logs were read.</span>'+projectLinkHTML('Star or clone on GitHub','demo-project-link');
  const footerScope=dashboardLanguage==='en'?'Full report · footer, almanac and achievements are not filtered by the date range.':'全报告 · 页脚、年鉴与成就按完整报告统计，不受日期范围筛选。';
  document.getElementById('dynamic-footer').innerHTML='<span>'+lines[(new Date().getDate()+DATA.day.length)%lines.length]+'</span><span class=footer-scope>'+footerScope+'</span><span class=footer-project>'+credit+projectLinkHTML()+
    ' · <button type="button" id="feedback-open" aria-haspopup="dialog" data-i18n-skip>' +
    (en ? 'Feedback' : '反馈与建议') + '</button></span>';
  document.getElementById('feedback-open').onclick = e => openDashboardFeedback(e.currentTarget);
}

function shareStats(){
  const days=DATA.day||[],total=sumBy(days,'total'),calls=sumBy(days,'calls'),h=DATA.hourly||[],peak=peakHourOf(h);const dom=topModelOf(modelTotals(days));
  return {total,calls,peak,dom:dom?pretty(dom[0]):'—',cache:total?(DATA.cache_read||0)/total:0,ach:_ach||getBadgeData()};
}
function openShare(type){
  const x=shareStats(), content=document.getElementById('share-content'),creditLabel=dashboardLanguage==='zh'?'由 tokens 在本地生成':'Made locally with tokens',linkLabel=dashboardLanguage==='zh'?'在 GitHub 查看项目':'View project on GitHub',projectCredit='<div class=share-project><span>'+creditLabel.replace('tokens','<b>tokens</b>')+'</span>'+projectLinkHTML(linkLabel,'share-project-link')+'</div>';
  if(type==='passport')content.innerHTML='<div class=passport id=share-card><div class=pass-head><div><div class=pass-k>LOCAL DEVELOPER IDENTITY</div><h3>TOKEN PASSPORT</h3></div><div class=pass-id>ISSUED '+esc(DATA.generated)+'<br>NO DATA UPLOADED</div></div><div class=pass-grid><div><div class=pass-k>DEVELOPER TYPE</div><div class=pass-hero>'+(x.peak<6||x.peak>=22?'MIDNIGHT<br>NAVIGATOR':'DAYLIGHT<br>BUILDER')+'</div><div class=pass-sub>本地数据宇宙居民 · '+esc(x.dom)+'</div></div><div class=pass-fields><div class=pass-field><span>TOTAL TOKENS</span><b>'+fmt(x.total)+'</b></div><div class=pass-field><span>PRIMARY MODEL</span><b>'+esc(x.dom)+'</b></div><div class=pass-field><span>PEAK GATE</span><b>'+String(Math.max(0,x.peak)).padStart(2,'0')+':00</b></div><div class=pass-field><span>CACHE</span><b>'+Math.round(x.cache*100)+'%</b></div><div class=pass-field><span>CALLS</span><b>'+fmt(x.calls)+'</b></div><div class=pass-field><span>ACHIEVEMENTS</span><b>'+fmt(x.ach.got)+' / '+fmt(x.ach.all.length)+'</b></div></div></div><div class=pass-foot><span>VALID IN ALL LOCAL TERMINALS<br>PRIVACY CLASS: OFFLINE</span><span class=barcode>||| || ||| | |||| || |</span></div>'+projectCredit+'</div>';
  else content.innerHTML='<div class=receipt id=share-card><h3>TOKEN STORE</h3><div class=receipt-center>LOCAL TERMINAL · '+esc(DATA.generated.slice(0,10))+'<br>ORDER #'+String(x.total%100000).padStart(5,'0')+'</div><hr>'+(DATA.models||[]).map(m=>{const v=sumWhere(DATA.day||[],d=>d.models[m]||0);return '<div class=receipt-row><span>'+esc(pretty(m)).slice(0,18)+'</span><b>'+fmt(v)+'</b></div>';}).join('')+'<hr><div class=receipt-row><span>CALLS</span><b>'+fmt(x.calls)+'</b></div><div class=receipt-row><span>CACHE READ</span><b>'+fmt(DATA.cache_read||0)+'</b></div><div class=receipt-row><span>ACHIEVEMENTS</span><b>'+fmt(x.ach.got)+'</b></div><hr><div class="receipt-row receipt-total"><span>TOTAL</span><b>'+fmt(x.total)+' TK</b></div><div class=receipt-code>|||| || ||||| | ||| ||</div><div class=receipt-note>THANK YOU FOR CODING<br>OPEN 24 HOURS · NO DATA UPLOADED</div>'+projectCredit+'</div>';
  openModal(document.getElementById('share-modal'),document.getElementById('share-close'));document.getElementById('share-modal').dataset.type=type;
}
function closeShare(){closeModal(document.getElementById('share-modal'));}
document.getElementById('passport-btn').addEventListener('click',()=>openShare('passport'));document.getElementById('receipt-btn').addEventListener('click',()=>openShare('receipt'));document.getElementById('share-close').addEventListener('click',closeShare);document.getElementById('share-modal').addEventListener('click',e=>{if(e.target.id==='share-modal')closeShare();});document.getElementById('share-modal').addEventListener('keydown',e=>trapModalFocus(e,e.currentTarget));
document.getElementById('share-save').addEventListener('click',()=>{const card=document.getElementById('share-card'),style=[...document.querySelectorAll('style')].map(x=>x.textContent).join('\n'),shareBg=effectiveTheme()==='dark'?themeToken('--bg','#000000'):'#080b12',html='<!doctype html><meta charset=utf-8><style>'+style+'body{display:grid;place-items:center;min-height:100vh;background:'+shareBg+';padding:30px}</style>'+card.outerHTML;const a=document.createElement('a');a.href=URL.createObjectURL(new Blob([html],{type:'text/html;charset=utf-8'}));a.download='token-'+document.getElementById('share-modal').dataset.type+'.html';a.click();toast('分享卡已保存为 HTML');});

function renderProbe(){
  const el=document.getElementById('time-probe'),trailButton=document.getElementById('trail-open');
  if(scrubState.period){const row=scrubRow();if(row){document.getElementById('probe-copy').innerHTML='<b>正在预览 '+esc(fmtLabel(row.period,state.gran))+'</b> · '+human(row.total)+' tk · 点击或按 Enter 提交';el.classList.add('scrubbing');}return;}
  el.classList.remove('scrubbing');delete el.dataset.scrubPeriod;
  if(!state.focusPeriod){el.classList.remove('on');trailButton.setAttribute('aria-expanded',String(trailState.open));return;}
  const row=selectedRows()[0], dom=row?topModelOf(row.models):null;
  document.getElementById('probe-copy').innerHTML='<b>正在回看 '+esc(fmtLabel(state.focusPeriod,state.gran))+'</b> · '+human(row?row.total:0)+' tk'+(dom?' · 主力 '+esc(pretty(dom[0])):'')+' · Esc 返回全景';
  trailButton.innerHTML=trailState.open?'⌁ 返回寻迹 <kbd>I</kbd>':'⌁ 开始寻迹 <kbd>I</kbd>';trailButton.setAttribute('aria-expanded',String(trailState.open));
  el.classList.add('on');
}

const TRAIL_STEPS=['scope','model','evidence','destination'],TRAIL_LABELS={scope:'当前范围',model:'模型线索',evidence:'证据分支',destination:'深入模块'};
function trailScope(){
  const sourceRows=typeof scopedGranRows==='function'?scopedGranRows():(DATA[state.gran]||[]);
  const rows=selectedRows(),allRows=selectedRows(true),sourceByPeriod=Object.fromEntries(sourceRows.map(row=>[row.period,row])),current=rows.reduce((out,row)=>{out.total+=row.total;out.calls+=row.calls;Object.entries(row.models).forEach(([model,value])=>{const item=out.models[model]||(out.models[model]={model,total:0,calls:0});item.total+=value;item.calls+=(sourceByPeriod[row.period]?.model_calls||{})[model]||0;});return out;},{total:0,calls:0,models:{}}),period=state.focusPeriod||null,index=period?allRows.findIndex(row=>row.period===period):-1,previous=index>0?allRows[index-1]:null;
  const scopedDays=typeof periodScopeDays==='function'?periodScopeDays(period,state.gran):periodDays(period,state.gran);
  const inRange=typeof dayInRange==='function'?dayInRange:()=>true;
  const days=period?scopedDays.filter(day=>DATA.day_details?.[day]):Object.keys(DATA.day_details||{}).filter(day=>inRange(day)).sort(),first=days[0]||null,last=days[days.length-1]||null;
  return {period,days,first,last,total:current.total,calls:current.calls,models:Object.values(current.models).sort((a,b)=>b.total-a.total||pretty(a.model).localeCompare(pretty(b.model))),previous,delta:previous?current.total-previous.total:null};
}
function trailScopeLabel(scope=trailScope()){if(scope.period)return fmtLabel(scope.period,state.gran);if(scope.first&&scope.last)return scope.first===scope.last?scope.first:scope.first+' → '+scope.last;return '当前全景';}
function trailDeltaText(value,previous){if(!previous)return '无可比较上一期';if(value===0)return '与上一可用期持平';return '较上一可用期 '+(value>0?'增加 ':'减少 ')+human(Math.abs(value))+' tk';}
function trailModelPrevious(model,scope=trailScope()){if(!scope.previous)return null;const sourceRows=typeof scopedGranRows==='function'?scopedGranRows():(DATA[state.gran]||[]);return {period:scope.previous.period,total:scope.previous.models[model]||0,calls:(sourceRows.find(row=>row.period===scope.previous.period)?.model_calls||{})[model]||0};}
function trailEntityEvidence(kind,model=trailState.model,scope=trailScope()){
  if(!model)return [];
  const buckets={};scope.days.forEach(day=>{const detail=DATA.day_details?.[day];if(!detail)return;const rows=kind==='session'?(detail.sessions||detail.top_sessions||[]):(detail.cwds||detail.top_cwds||[]);rows.forEach(row=>{const value=(row[3]||{})[model]||0;if(!value)return;const id=row[2]||row[0],item=buckets[id]||(buckets[id]={id,label:row[0],total:0});item.total+=value;});});
  return Object.values(buckets).sort((a,b)=>b.total-a.total||a.label.localeCompare(b.label));
}
function trailReuseEvidence(model=trailState.model,scope=trailScope()){
  const rows=typeof scopedReuseRows==='function'?scopedReuseRows():((DATA.reuse||{})[state.gran]||[]),parts=[0,0,0,0,0];let matched=0;
  rows.forEach(([period,byModel])=>{if(scope.period&&period!==scope.period)return;const values=(byModel||{})[model];if(!values)return;matched++;values.forEach((value,index)=>parts[index]+=value||0);});
  return {period:scope.period,matched,parts,total:parts.reduce((sum,value)=>sum+value,0)};
}
function trailEvidenceAvailability(kind){
  if(!trailState.model)return {available:false,reason:'先选择一个模型线索。'};
  if(kind==='project'){const items=trailEntityEvidence('project');return {available:items.length>0,items,reason:items.length?'':capabilityReason('project')};}
  if(kind==='session'){const items=trailEntityEvidence('session');return {available:items.length>0,items,reason:items.length?'':capabilityReason('session')};}
  const reuse=trailReuseEvidence();return {available:reuse.total>0,reuse,reason:reuse.total?'':capabilityReason('reuse')};
}
function reconcileTrailState(message=''){
  const activeModels=typeof effectiveActiveModelSet==='function'?effectiveActiveModelSet():state.models;
  if(trailState.model&&!activeModels.has(trailState.model)){trailState.model=null;trailState.branch=null;trailState.destination=null;trailState.step='model';trailState.reached=1;message=message||'原寻迹模型已不在全局筛选中，已返回模型线索。';}
  if(!TRAIL_STEPS.includes(trailState.step))trailState.step='scope';
  if(!trailState.model&&['evidence','destination'].includes(trailState.step)){trailState.step='model';trailState.reached=Math.min(trailState.reached,1);}
  if(!trailState.branch&&trailState.step==='destination'){trailState.step='evidence';trailState.reached=Math.min(trailState.reached,2);}
  trailState.reached=Math.max(trailState.reached,TRAIL_STEPS.indexOf(trailState.step));
  if(message)trailAnnounce(message);
}
function trailAnnounce(message){const node=document.getElementById('trail-status');if(node)node.textContent=message||'';}
function setTrailStep(step,focus=true){const index=TRAIL_STEPS.indexOf(step);if(index<0||index>trailState.reached)return;trailState.step=step;if(step!=='destination')trailState.destination=null;renderDataTrail();if(focus)setTimeout(()=>document.querySelector('#trail-body [data-trail-roving="0"],#trail-body button')?.focus(),0);}
function openDataTrail(opener=document.activeElement){if(!trailState.open||!trailState.opener)trailState.opener=opener&&document.contains(opener)?opener:trailState.opener;trailState.open=true;reconcileTrailState();renderProbe();renderDataTrail();setTimeout(()=>{document.getElementById('trail-title')?.focus();document.getElementById('data-trail')?.scrollIntoView({behavior:trailScrollBehavior(),block:'nearest'});},0);}
function closeDataTrail(restore=true){const opener=trailState.opener;trailState.open=false;trailState.destination=null;renderProbe();renderDataTrail();if(restore)setTimeout(()=>{if(opener&&document.contains(opener))opener.focus();else document.getElementById('trail-open')?.focus();},0);}
function trailBack(){const index=TRAIL_STEPS.indexOf(trailState.step);if(index<=0){closeDataTrail();return;}trailState.step=TRAIL_STEPS[index-1];if(trailState.step==='model'){trailState.branch=null;trailState.destination=null;}else if(trailState.step==='evidence')trailState.destination=null;renderDataTrail();trailAnnounce('已返回'+TRAIL_LABELS[trailState.step]+'。');}
function trailStepHTML(){const current=TRAIL_STEPS.indexOf(trailState.step);return TRAIL_STEPS.map((step,index)=>'<li class="trail-step '+(index<current?'done ':index===current?'on ':'')+'"><button type=button data-trail-step="'+step+'"'+(index>trailState.reached?' disabled':'')+(index===current?' aria-current="step"':'')+'><i>'+(index<current?'✓':index+1)+'</i><span>'+TRAIL_LABELS[step]+'</span></button></li>').join('');}
function trailScopeHTML(scope){const effCount=(typeof effectiveActiveModelSet==='function'?effectiveActiveModelSet():state.models).size,effTotal=(typeof effectiveModels==='function'?effectiveModels():(DATA.models||[])).length,selected=effCount+'/'+effTotal,delta=trailDeltaText(scope.delta,scope.previous);return '<div class=trail-scope-grid><div class=trail-metric><span>范围</span><b>'+esc(trailScopeLabel(scope))+'</b></div><div class=trail-metric><span>粒度</span><b>'+esc({day:'日',week:'周',month:'月'}[state.gran])+'</b></div><div class=trail-metric><span>模型覆盖</span><b>'+selected+'</b></div><div class=trail-metric><span>Token</span><b>'+fmt(scope.total)+'</b></div><div class=trail-metric><span>调用记录</span><b>'+fmt(scope.calls)+'</b></div></div><div class=trail-note><b>'+esc(delta)+'</b>。上一期指同一粒度中紧邻的上一条可用聚合记录；Token 增减不代表更好或更差。</div><div class=trail-controls><p>下一步会选择临时模型线索，不会偷偷修改页面筛选。</p><button class=ghostbtn type=button data-trail-action="models">查看模型线索 →</button></div>';}
function trailModelHTML(scope){
  if(!scope.models.length)return '<div class=trail-note><b>当前范围没有已选模型数据。</b> 恢复模型后才能继续寻迹。 <button class=ghostbtn type=button data-trail-action="restore-models">恢复全部模型</button></div>';
  const options=scope.models.map((item,index)=>{const previous=trailModelPrevious(item.model,scope),delta=previous?item.total-previous.total:null,on=trailState.model===item.model;return '<button type=button class="trail-option '+(on?'on':'')+'" data-trail-model="'+esc(item.model)+'" data-trail-roving="'+(index===0?'0':'-1')+'" tabindex="'+(index===0?'0':'-1')+'" style="--trail-color:'+modelColor(item.model)+'"><i class=trail-dot></i><b>'+esc(pretty(item.model))+'</b><strong>'+human(item.total)+' tk</strong><small>'+fmt(item.calls)+' 条调用记录 · '+esc(trailDeltaText(delta,previous))+'</small></button>';}).join('');
  return '<div class=trail-note>选择模型只决定这条证据线；点击“只看此模型”才会修改全局筛选。</div><div class=trail-list role=listbox aria-label="模型线索，使用上下方向键浏览">'+options+'</div>'+(trailState.model?'<div class=trail-controls><p>已选择 '+esc(pretty(trailState.model))+'</p><div><button class=ghostbtn type=button data-trail-action="solo-model">只看此模型</button> <button class=ghostbtn type=button data-trail-action="evidence">展开证据 →</button></div></div>':'');
}
function trailEvidenceHTML(){const project=trailEvidenceAvailability('project'),session=trailEvidenceAvailability('session'),reuse=trailEvidenceAvailability('reuse'),branch=(key,icon,title,summary,item,index)=>'<button type=button class="trail-branch '+(trailState.branch===key?'on':'')+'" data-trail-branch="'+key+'" data-trail-roving="'+(index===0?'0':'-1')+'" tabindex="'+(index===0?'0':'-1')+'"'+(item.available?'':' disabled title="'+esc(item.reason)+'"')+'><span class=trail-icon>'+icon+'</span><b>'+title+'</b><span>'+esc(summary)+'</span><small>'+(item.available?'Enter 查看证据':esc(item.reason))+'</small></button>';
  return '<div class=trail-note><b>'+esc(pretty(trailState.model))+'</b> 的三类证据是同范围、同模型的平行聚合；项目与会话之间不构造配对关系。</div><div class=trail-branches role=listbox aria-label="证据分支，使用上下方向键浏览">'+branch('project','▣','项目证据',project.available?project.items.length+' 个项目，按 Token 排序':'当前不可用',project,0)+branch('session','◉','会话证据',session.available?session.items.length+' 个会话，按 Token 排序':'当前不可用',session,1)+branch('reuse','≈','Context 证据',reuse.available?human(reuse.reuse.total)+' tk 标准化构成':'当前不可用',reuse,2)+'</div>';
}
function trailDestinationHTML(){
  const branch=trailState.branch;if(branch==='project'||branch==='session'){const data=trailEvidenceAvailability(branch),items=data.items||[],noun=branch==='project'?'项目':'会话',rows=items.slice(0,6).map(item=>'<button type=button class=trail-evidence-item data-trail-'+branch+'="'+esc(item.id)+'" data-trail-label="'+esc(item.label)+'"><b>'+esc(item.label)+'</b><strong>'+human(item.total)+' tk</strong><small>'+(branch==='project'?'打开项目透镜':'打开报告内实际保留的完整会话序列')+'</small></button>').join('');const caveat=branch==='project'?'项目证据遵守当前范围与寻迹模型。':'回放不会按寻迹模型或时光探针周期裁剪；每会话最多保留最近 200 轮。';return '<div class=trail-evidence><div class=trail-evidence-list>'+rows+'</div><div class=trail-note><b>'+noun+'证据边界</b><br>'+esc(caveat)+'<br><br>项目和会话是平行聚合，不是已证明的关联。</div></div>';}
  const data=trailEvidenceAvailability('reuse').reuse,labels=['Fresh Input','Output','Cache Read','Cache Write','Other'],colors=effectiveTheme()==='dark'?['#0A84FF','#5E5CE6','#64D2FF','#BF5AF2','#48484A']:['#5b8def','#f472b6','#14b8a6','#a78bfa','#94a3b8'],max=Math.max(1,...data.parts),parts=data.parts.map((value,index)=>'<div class=trail-part><span>'+labels[index]+'</span><i style="width:'+Math.max(2,value/max*100).toFixed(1)+'%;--trail-color:'+colors[index]+'"></i><b>'+fmt(value)+'</b></div>').join('');return '<div class=trail-evidence><div class=trail-composition>'+parts+'</div><div class=trail-note><b>合计 '+fmt(data.total)+' Token</b><br>Cache Read 是缓存 Token 读取量，不等于已确认的货币节省。Other 是标准化分量与来源 total 对齐后的剩余量，非零时不会隐藏。<br><br><button class=ghostbtn type=button data-trail-reuse>前往复用之河 →</button></div></div>';
}
function renderDataTrail(){
  const rail=document.getElementById('data-trail');if(!rail)return;reconcileTrailState();document.getElementById('trail-open').setAttribute('aria-expanded',String(trailState.open));if(!trailState.open){rail.hidden=true;rail.setAttribute('aria-hidden','true');rail.classList.remove('open');return;}rail.hidden=false;rail.setAttribute('aria-hidden','false');rail.classList.add('open');rail.classList.toggle('motion-static',motionDisabled()||document.documentElement.dataset.motion==='low');document.getElementById('trail-steps').innerHTML=trailStepHTML();document.getElementById('trail-back').disabled=trailState.step==='scope';const scope=trailScope(),body=document.getElementById('trail-body');body.innerHTML=trailState.step==='scope'?trailScopeHTML(scope):trailState.step==='model'?trailModelHTML(scope):trailState.step==='evidence'?trailEvidenceHTML():trailDestinationHTML();
}
function trailScrollBehavior(){return motionDisabled()||document.documentElement.dataset.motion==='low'?'auto':'smooth';}
function activateTrailDestination(card,focusTarget){if(!card)return;card.classList.remove('trail-destination');void card.offsetWidth;card.classList.add('trail-destination');setTimeout(()=>card.classList.remove('trail-destination'),700);setTimeout(()=>focusTarget?.focus(),80);}
function openTrailProject(id){selectedProject=id;trailState.destination='project';renderLazy('project',true);scrollToSection('section-project');activateTrailDestination(document.getElementById('section-project'),document.getElementById('project-select'));trailAnnounce('已前往项目透镜。');}
function openTrailSession(id,label){trailState.destination='session';trailAnnounce('正在打开会话回放；回放不按寻迹模型或周期裁剪。');openReplay(id,label);}
function openTrailReuse(){trailState.destination='reuse';renderLazy('reuse',true);scrollToSection('section-reuse');setTimeout(()=>{const period=trailScope().period,hit=period?[...document.querySelectorAll('#reuse-chart .reuse-hit')].find((node,index)=>selectedReuseRows().filter(row=>!state.focusPeriod||row[0]===state.focusPeriod)[index]?.[0]===period):document.querySelector('#reuse-chart .reuse-hit[tabindex="0"]');activateTrailDestination(document.getElementById('section-reuse'),hit||document.getElementById('reuse-chart'));},40);trailAnnounce('已前往 Context Reuse River。');}
function trailRoving(event){const item=event.target.closest('[data-trail-roving]');if(!item)return false;const root=item.parentElement,items=[...root.querySelectorAll('[data-trail-roving]:not([disabled])')];if(!items.length)return false;let index=items.indexOf(item),next=null;if(event.key==='ArrowDown'||event.key==='ArrowRight')next=Math.min(items.length-1,index+1);else if(event.key==='ArrowUp'||event.key==='ArrowLeft')next=Math.max(0,index-1);else if(event.key==='Home')next=0;else if(event.key==='End')next=items.length-1;if(next==null)return false;event.preventDefault();items.forEach((node,i)=>{node.tabIndex=i===next?0:-1;node.dataset.trailRoving=i===next?'0':'-1';});items[next].focus();return true;}
function editableTarget(target){const tag=(target?.tagName||'').toUpperCase();return tag==='INPUT'||tag==='TEXTAREA'||tag==='SELECT'||target?.isContentEditable;}

function dataSignalAttrs(type,id,label,value,scope='',pin=true){return ' data-signal-type="'+type+'" data-signal-id="'+esc(id)+'" data-signal-label="'+esc(label)+'" data-signal-value="'+Number(value||0)+'" data-signal-scope="'+esc(scope)+'"'+(pin?' data-signal-pin="true"':'');}

function signalKey(signal){return signal?signal.type+':'+signal.id:'';}
function sameSignal(a,b){return !!a&&!!b&&a.type===b.type&&a.id===b.id;}
function signalFromElement(element){if(!element)return null;const type=element.dataset.signalType,id=element.dataset.signalId;if(!type||!id)return null;return {type,id,label:element.dataset.signalLabel||id,value:Number(element.dataset.signalValue||0),meta:{scope:element.dataset.signalScope||''}};}
function focusedPeriodSignal(){if(!state.focusPeriod)return null;const row=selectedRows(true).find(item=>item.period===state.focusPeriod);return {type:'period',id:state.focusPeriod,label:fmtLabel(state.focusPeriod,state.gran),value:row?.total||0,meta:{scope:'trend'}};}
function pinnedSignal(){return signalState.pinnedSignal;}
function currentPinnedSignal(){return pinnedSignal()||focusedPeriodSignal();}
function signalPair(){const pin=currentPinnedSignal(),peek=signalState.peek;return {pin,peek:peek&&!sameSignal(peek,pin)?peek:null};}
const SIGNAL_COMPATIBILITY={model:new Set(['model']),period:new Set(['period']),project:new Set(['project']),session:new Set(['session'])};
function signalCompatibility(pin,peek){if(!pin||!peek)return {compatible:false,reason:'需要 Pin 与 Peek 两个信号'};if(!SIGNAL_COMPATIBILITY[pin.type]?.has(peek.type))return {compatible:false,reason:'混合类型仅并排查看，不计算 Delta'};return {compatible:true,reason:'同类型本地聚合可比较'};}
function effectiveSignal(){return signalState.peek||currentPinnedSignal();}
function signalTypeLabel(type){return {model:'模型',period:'周期',project:'项目',session:'会话'}[type]||'信号';}
function resolveSignalEvidence(signal){
  if(!signal){const rows=selectedDailyRows(),end=snapshotEndDate(),quiet=trailingQuietDays(rows,end),events=buildMomentEvents();return {copy:'数据时刻已并入趋势注释轨道；悬停、聚焦或固定一个信号，可查看跨模块上下文。',stamps:[(DATA.range?.since||'起始')+' → '+(DATA.range?.until||'至今'),state.models.size+'/'+DATA.models.length+' 模型',events.length+' 个可回看时刻',quiet.kind==='quiet'?'末端静默 '+quiet.days+' 天':quiet.kind==='active'?'范围末端仍活跃':'当前筛选无观察值']};}
  if(signal.type==='model'){
    const rows=selectedRows(),sourceByPeriod=Object.fromEntries(scopedGranRows().map(row=>[row.period,row])),total=sumWhere(rows,row=>row.models[signal.id]||0),calls=sumWhere(rows,row=>((sourceByPeriod[row.period]?.model_calls||{})[signal.id]||0)),all=sumBy(rows,'total');
    return {total,calls,copy:'当前范围与时光探针下的完整模型聚合；Pin 不会修改模型筛选。',stamps:[human(total)+' tk',pct(total,all)+' 当前占比',fmt(calls)+' 条调用记录',state.focusPeriod?'时光探针 '+fmtLabel(state.focusPeriod,state.gran):'当前全景'],exact:[fmt(total)+' Token','分子 '+fmt(total)+' / 分母 '+fmt(all),fmt(calls)+' 条调用记录',state.focusPeriod?'周期 '+state.focusPeriod:'报告范围']};
  }
  if(signal.type==='period'){
    const rows=selectedRows(true),index=rows.findIndex(row=>row.period===signal.id),row=rows[index],previous=index>0?rows[index-1]:null,deltaText=row&&previous?insightDeltaText(row.total,previous.total,false):null;
    return {total:row?.total||0,calls:row?.calls||0,copy:'周期 Pin 继续使用 state.focusPeriod；上一期是同粒度中紧邻的上一条聚合记录。',stamps:[human(row?.total||0)+' tk',fmt(row?.calls||0)+' 条调用记录',row&&previous?((row.total-previous.total)>=0?'+':'')+human(row.total-previous.total)+' tk':'无上一期',deltaText||'无百分比变化'],exact:[fmt(row?.total||0)+' Token',fmt(row?.calls||0)+' 条调用记录',row&&previous?((row.total-previous.total)>=0?'+':'')+fmt(row.total-previous.total)+' Token':'无上一期绝对变化',deltaText||'无上一期百分比变化']};
  }
  if(signal.type==='project'){
    const item=scopedEntities('project').find(row=>row[2]===signal.id),models=item?.[3]||{},dominant=topModelOf(models),total=item?.[1]||0,all=sumBy(selectedRows(),'total');
    return {total,calls:null,copy:'项目信号来自完整筛选项目聚合及真实项目→模型流向，不会推断项目与会话的配对关系。',stamps:[human(total)+' tk',pct(total,all)+' 当前占比',dominant?'主力 '+pretty(dominant[0]):'无模型构成',state.focusPeriod?'当前探针范围':'当前报告范围'],exact:[fmt(total)+' Token','分子 '+fmt(total)+' / 当前范围 '+fmt(all),Object.keys(models).length+' 个模型分量',dominant?'主力 '+pretty(dominant[0])+' '+fmt(dominant[1])+' Token':'无模型构成']};
  }
  const series=DATA.session_series?.[signal.id]||[],item=scopedEntities('session').find(row=>row[2]===signal.id),total=item?.[1]||0;
  return {total,calls:null,copy:'会话信号来自完整筛选会话聚合及真实模型→会话流向；它与项目证据保持平行，不构造配对关系。',stamps:[human(total)+' tk',series.length+' 轮已保留',series.length>=200?'最多最近 200 轮':'完整保留序列','横轴是轮次，不代表耗时'],exact:[fmt(total)+' Token',fmt(series.length)+' 轮已保留',series.length>=200?'保留边界：最近 200 轮':'未触及 200 轮边界','回放不按模型或时光探针裁剪']};
}
function signalEvidence(signal){return resolveSignalEvidence(signal);}
function signalComparison(pair=signalPair()){const compatibility=signalCompatibility(pair.pin,pair.peek);if(!pair.pin||!pair.peek)return {compatible:false,label:'固定后再 Peek 一个兼容信号',reason:compatibility.reason};if(!compatibility.compatible)return {compatible:false,mixed:true,label:compatibility.reason,reason:compatibility.reason};const pin=resolveSignalEvidence(pair.pin),peek=resolveSignalEvidence(pair.peek);if(!Number.isFinite(pin.total)||!Number.isFinite(peek.total))return {compatible:false,label:'当前信号没有可比较 Token 聚合',reason:'缺少可比较聚合'};const delta=peek.total-pin.total,ratio=pin.total?delta/pin.total:null,ratioText=insightDeltaText(peek.total,pin.total,false);return {compatible:true,delta,ratio,label:(delta>=0?'+':'')+human(delta)+' tk'+(ratioText?' · '+ratioText:''),reason:'Peek 相对 Pin'};}
function signalActions(signal){if(!signal)return {label:'选择一个信号',disabled:true};if(signal.type==='model')return {label:'只看此模型',run:()=>setModels([signal.id],'只看 '+signal.label)};if(signal.type==='period')return {label:state.focusPeriod===signal.id?'退出时光探针':'进入时光探针',run:()=>toggleFocus(signal.id,true)};if(signal.type==='project')return {label:'打开项目透镜',run:()=>{selectedProject=signal.id;renderLazy('project',true);scrollToSection('section-project');setTimeout(()=>document.getElementById('project-select')?.focus(),60);}};return {label:'打开会话回放',run:()=>openReplay(signal.id,signal.label)};}
function renderSignalDock(){
  const pair=signalPair(),signal=effectiveSignal(),evidence=resolveSignalEvidence(signal),comparison=signalComparison(pair),action=signalActions(signal),pinned=!!pair.pin,dock=document.getElementById('signal-dock');if(!dock)return;
  dock.classList.toggle('has-signal',!!signal);dock.classList.toggle('is-pinned',pinned);document.getElementById('signal-label').textContent=pair.peek?'Peek · '+pair.peek.label:pair.pin?'Pin · '+pair.pin.label:'Signal Dock';document.getElementById('signal-detail').textContent=signal?signalTypeLabel(signal.type)+' · '+(Number.isFinite(evidence.total)?human(evidence.total)+' tk':'本地上下文'):'悬停或聚焦数据以 Peek';document.getElementById('signal-pop-title').textContent=signal?signalTypeLabel(signal.type)+' · '+signal.label:'当前范围信号';document.getElementById('signal-pop-copy').textContent=evidence.copy;const summary=(item,empty)=>item?signalTypeLabel(item.type)+' · '+item.label+' · '+human(resolveSignalEvidence(item).total||0)+' tk':empty;document.getElementById('signal-pin-copy').textContent=summary(pair.pin,'未固定信号');document.getElementById('signal-peek-copy').textContent=summary(pair.peek,'悬停或聚焦以查看');const delta=document.getElementById('signal-delta-summary');delta.classList.toggle('compatible',comparison.compatible);delta.classList.toggle('mixed',!!comparison.mixed);document.getElementById('signal-delta-copy').textContent=comparison.label;const stamps=exactnessActive()&&evidence.exact?evidence.exact:evidence.stamps;document.getElementById('signal-stamps').innerHTML=(stamps||[]).map(stamp=>'<span>'+esc(stamp)+'</span>').join('');const clear=document.getElementById('signal-clear');clear.disabled=!pinned;clear.setAttribute('aria-label',pair.pin?.type==='period'&&state.focusPeriod===pair.pin.id?'退出时光探针':'清除固定信号');const button=document.getElementById('signal-action');button.textContent=action.label;button.disabled=!!action.disabled;button.__signalRun=action.run||null;
}
function signalScopeRoot(source){if(!source)return null;const scope=source.dataset?.signalScope;if(!scope||scope==='filters')return null;if(scope==='flow')return document.getElementById('flow-map');if(scope==='top')return source.closest('#section-top');if(scope==='trend')return source.closest('#section-trend');if(scope==='composition')return source.closest('.card');if(scope==='project')return source.closest('#section-project');return source.closest('.card,section');}
function applySignalClasses(){
  const signal=effectiveSignal(),pair=signalPair();document.querySelectorAll('.signal-hot,.signal-related,.signal-dim,.signal-pinned').forEach(el=>el.classList.remove('signal-hot','signal-related','signal-dim','signal-pinned'));if(!signal)return;
  const source=signalState.peek?signalState.peekSource:signalState.opener,root=signalScopeRoot(source),scope=source?.dataset?.signalScope||signal.meta?.scope||'',canDim=!!root&&scope!=='filters'&&(!pair.pin||!pair.peek||pair.pin.type===pair.peek.type),peers=root?[...root.querySelectorAll('[data-signal-type="'+signal.type+'"]')]:[...document.querySelectorAll('[data-signal-type="'+signal.type+'"]')];peers.forEach(el=>{const direct=el.dataset.signalId===signal.id;el.classList.toggle('signal-hot',direct);if(canDim)el.classList.toggle('signal-dim',!direct);if(direct&&sameSignal(signal,pair.pin))el.classList.add('signal-pinned');});
  const destRoot=document.getElementById('flow-map');if(destRoot){if(signal.type==='model'){destRoot.querySelectorAll('[data-flow-models]').forEach(el=>{if((el.dataset.flowModels||'').split(',').indexOf(signal.id)>=0)el.classList.add('signal-related');});}else if(signal.type==='project'||signal.type==='session'){let self=null;destRoot.querySelectorAll('[data-signal-type=\"'+signal.type+'\"]').forEach(el=>{if(el.dataset.signalId===signal.id)self=el;});const related=new Set(self?(self.dataset.flowModels||'').split(',').filter(Boolean):[]);destRoot.querySelectorAll('[data-signal-type=\"model\"]').forEach(chip=>{if(related.has(chip.dataset.signalId))chip.classList.add('signal-related');});}}
}
function applySignalLens(){applySignalClasses();renderSignalDock();if(document.getElementById('flow-map')&&document.getElementById('flow-map').childElementCount)updateDestPanel();}
function setSignalPeek(signal,source=null){if(sameSignal(signal,signalState.peek)&&signalState.peekSource===source)return;signalState.peek=signal;signalState.peekSource=source;applySignalLens();}
function clearSignalPeek(signal){if(signal&&!sameSignal(signal,signalState.peek))return;signalState.peek=null;signalState.peekSource=null;applySignalLens();}
function toggleSignalPin(signal){if(!signal)return;clearScrub();signalState.pinnedSignal=sameSignal(signalState.pinnedSignal,signal)?null:signal;signalState.peek=null;signalState.peekSource=null;if(signal.type==='period'){const entering=state.focusPeriod!==signal.id;state.focusPeriod=entering?signal.id:null;if(!entering){trailState.step='scope';trailState.reached=0;trailState.branch=null;trailState.destination=null;}invalidateDerived();renderDataViews();announceViewChange(entering?'时光探针已锁定 '+fmtLabel(signal.id,state.gran):'已返回当前粒度全景',['section-trend','section-overview','section-top']);}document.getElementById('signal-status').textContent=signalState.pinnedSignal?'已 Pin '+signalTypeLabel(signal.type)+' '+signal.label:'已清除 Pin';applySignalLens();}
function clearSignal(restore=true){const opener=signalState.opener,pin=currentPinnedSignal(),period=pin?.type==='period'&&state.focusPeriod===pin.id?state.focusPeriod:null;signalState.peek=null;signalState.peekSource=null;signalState.pinnedSignal=null;if(period){state.focusPeriod=null;trailState.step='scope';trailState.reached=0;trailState.branch=null;trailState.destination=null;invalidateDerived();renderDataViews();announceViewChange('已退出时光探针',['section-trend','section-overview','section-top']);}else applySignalLens();if(restore&&opener&&document.contains(opener))opener.focus();}
function bindSignalLens(){
  if(document.body.dataset.signalDelegated)return;document.body.dataset.signalDelegated='1';
  document.addEventListener('pointerover',event=>{const el=event.target.closest('[data-signal-type]');if(el)setSignalPeek(signalFromElement(el),el);});
  document.addEventListener('pointerout',event=>{const el=event.target.closest('[data-signal-type]');if(el&&!el.contains(event.relatedTarget)){const next=event.relatedTarget?.closest?.('[data-signal-type]');if(!next||signalKey(signalFromElement(next))!==signalKey(signalFromElement(el)))clearSignalPeek(signalFromElement(el));}});
  document.addEventListener('focusin',event=>{const el=event.target.closest('[data-signal-type]');if(el)setSignalPeek(signalFromElement(el),el);});
  document.addEventListener('focusout',event=>{const el=event.target.closest('[data-signal-type]');if(el&&!el.contains(event.relatedTarget)){const next=event.relatedTarget?.closest?.('[data-signal-type]');if(!next||signalKey(signalFromElement(next))!==signalKey(signalFromElement(el)))clearSignalPeek(signalFromElement(el));}});
  document.addEventListener('click',event=>{const el=event.target.closest('[data-signal-pin="true"]');if(!el)return;if(el.matches('select,input,textarea,option'))return;event.preventDefault();event.stopPropagation();signalState.opener=el;toggleSignalPin(signalFromElement(el));});
  document.addEventListener('keydown',event=>{const el=event.target.closest('[data-signal-pin="true"]');if(!el||(event.key!=='Enter'&&event.key!==' '))return;if(el.matches('select,input,textarea,option'))return;event.preventDefault();event.stopPropagation();signalState.opener=el;toggleSignalPin(signalFromElement(el));});
}

document.getElementById('trail-open').addEventListener('click',e=>openDataTrail(e.currentTarget));document.getElementById('trail-close').addEventListener('click',()=>closeDataTrail());document.getElementById('trail-back').addEventListener('click',trailBack);document.getElementById('data-trail').addEventListener('click',event=>{const step=event.target.closest('[data-trail-step]');if(step){setTrailStep(step.dataset.trailStep,false);return;}const action=event.target.closest('[data-trail-action]');if(action){const key=action.dataset.trailAction;if(key==='models'){trailState.reached=Math.max(trailState.reached,1);setTrailStep('model');}else if(key==='restore-models')setModels(DATA.models,'已恢复全部模型');else if(key==='solo-model'&&trailState.model)setModels([trailState.model],'Solo · '+pretty(trailState.model));else if(key==='evidence'){trailState.reached=Math.max(trailState.reached,2);setTrailStep('evidence');}return;}const model=event.target.closest('[data-trail-model]');if(model){trailState.model=model.dataset.trailModel;trailState.branch=null;trailState.destination=null;trailState.reached=Math.max(trailState.reached,1);renderDataTrail();trailAnnounce('模型线索已选择：'+pretty(trailState.model)+'。');return;}const branch=event.target.closest('[data-trail-branch]');if(branch){trailState.branch=branch.dataset.trailBranch;trailState.step='destination';trailState.reached=3;renderDataTrail();trailAnnounce('已展开'+({project:'项目',session:'会话',reuse:'Context'}[trailState.branch])+'证据。');return;}const project=event.target.closest('[data-trail-project]');if(project)openTrailProject(project.dataset.trailProject);const session=event.target.closest('[data-trail-session]');if(session)openTrailSession(session.dataset.trailSession,session.dataset.trailLabel);if(event.target.closest('[data-trail-reuse]'))openTrailReuse();});document.getElementById('data-trail').addEventListener('keydown',event=>{if(trailRoving(event))return;if((event.key==='Enter'||event.key===' ')&&event.target.matches('[data-trail-model],[data-trail-branch]')){event.preventDefault();event.target.click();}});

function toggleFocus(period,restoreBar=false){clearScrub();const entering=state.focusPeriod!==period;state.focusPeriod=entering?period:null;if(signalState.pinnedSignal?.type==='period'&&signalState.pinnedSignal.id!==state.focusPeriod)signalState.pinnedSignal=null;if(!entering){trailState.step='scope';trailState.reached=0;trailState.branch=null;trailState.destination=null;}invalidateDerived();renderDataViews();announceViewChange(entering?'时光探针已锁定 '+fmtLabel(period,state.gran):'已返回当前粒度全景',['section-trend','section-overview','section-top']);if(restoreBar){const el=[...document.querySelectorAll('#bar .barstack')].find(x=>x.dataset.period===period);if(el){barCursor=Number(el.dataset.index||0);el.focus();}} }
function clearFocus(restoreBar=false){clearScrub();if(!state.focusPeriod)return;const period=state.focusPeriod;state.focusPeriod=null;if(signalState.pinnedSignal?.type==='period')signalState.pinnedSignal=null;trailState.step='scope';trailState.reached=0;trailState.branch=null;trailState.destination=null;invalidateDerived();renderDataViews();announceViewChange('已退出时光探针',['section-trend','section-overview','section-top']);if(restoreBar){const el=[...document.querySelectorAll('#bar .barstack')].find(x=>x.dataset.period===period);if(el){barCursor=Number(el.dataset.index||0);el.focus();}} }

document.getElementById('probe-close').addEventListener('click',clearFocus);

const THEMES=[['auto','🌗','自动'],['light','☀️','亮色'],['dark','🌙','暗色']];
const themeMedia=window.matchMedia('(prefers-color-scheme: dark)');
let restoringView=true;
let auxView=null;
let achievementHistoryOwned=false;
let themeVisualsReady=false;
function currentTheme(){return document.documentElement.getAttribute('data-theme')||'auto';}
function effectiveTheme(){const selected=currentTheme();return selected==='light'||selected==='dark'?selected:(themeMedia.matches?'dark':'light');}
function modelColor(model){const palettes=DATA.colors||{},active=palettes[effectiveTheme()]||palettes.light||palettes.dark||{};return active[model]||'var(--accent)';}
function activeModelColors(){return (DATA.models||[]).map(modelColor);}
function themeToken(name,fallback){const value=getComputedStyle(document.documentElement).getPropertyValue(name).trim();return value||fallback;}
function validFocus(period,gran){return !!period&&effectiveGranRows(gran).some(r=>r.period===period);}
function viewParams(){
  const p=new URLSearchParams();p.set('gran',state.gran);
  if(state.models.size!==DATA.models.length)DATA.models.filter(m=>state.models.has(m)).forEach(m=>p.append('model',m));
  if(state.focusPeriod)p.set('focus',state.focusPeriod);
  if(state.range!=='all'){p.set('range',state.range);if(state.range==='custom'&&isoDayValid(state.rangeDate))p.set('date',state.rangeDate);}
  if(state.compare)p.set('compare','1');
  if(intervalState.active){p.set('interval','1');if(intervalState.start)p.set('a',intervalState.start);if(intervalState.end)p.set('aEnd',intervalState.end);if(intervalState.bStart)p.set('b',intervalState.bStart);}
  if(peakState.period)p.set('peak',peakState.period);
  if(auxView==='achievements')p.set('view','achievements');
  const theme=currentTheme();if(theme!=='dark'||new URLSearchParams(location.search).get('t')==='dark')p.set('t',theme);/* 默认主题为暗色，URL 只记录偏离默认的选择 */
  return p;
}
function viewURL(){
  const u=new URL(location.href);
  u.search=viewParams().toString();
  // Only the public demo can carry its entry hint. Local reports never set this marker.
  if(document.documentElement.dataset.demoLang==='zh'&&dashboardLanguage==='zh')u.searchParams.set('lang','zh');
  u.hash='';
  return u.toString();
}
function portableViewURL(){
  const url=viewURL();
  if(location.protocol!=='file:')return url;
  const name=location.pathname.split('/').pop()||'dashboard.html';
  return name+new URL(url).search;
}
function syncViewURL(replace=true){if(restoringView||!history.replaceState)return;const u=viewURL(),marker=achievementHistoryOwned&&auxView==='achievements'?{tokensAuxView:'achievements'}:history.state;history[replace?'replaceState':'pushState'](marker,'',u);}
function restoreViewFromURL(){
  const p=new URLSearchParams(location.search),g=p.get('gran')||((location.hash||'').replace('#',''));
  if(['day','week','month'].includes(g))state.gran=g;
  const requestedRange=p.get('range'),requestedDate=p.get('date');
  state.range=RANGE_PRESETS.includes(requestedRange)?requestedRange:'all';
  state.rangeDate=isoDayValid(requestedDate)?requestedDate:'';
  if(state.range==='custom'&&!isoDayValid(state.rangeDate))state.range='all';
  if(state.range!=='custom')state.rangeDate='';
  const requested=p.getAll('model'),legacy=p.get('models');if(requested.length||legacy!==null){const allowed=new Set(DATA.models),models=(requested.length?requested:(legacy?legacy.split(','):[])).filter(m=>allowed.has(m));state.models=new Set(models);}else state.models=new Set(DATA.models);previousModels=null;
  const focus=p.get('focus');state.focusPeriod=validFocus(focus,state.gran)&&(!rangeActive()||periodTouchesRange(focus,state.gran))?focus:null;state.compare=p.get('compare')==='1';auxView=p.get('view')==='achievements'?'achievements':null;
  resetInterval(p.get('interval')==='1');if(intervalState.active){const rows=completeIntervalRows(),allowed=new Set(rows.map(row=>row.period)),a=p.get('a'),end=p.get('aEnd'),b=p.get('b');if(allowed.has(a))intervalState.start=a;if(intervalState.start&&allowed.has(end)&&end>=intervalState.start&&consecutivePeriods(rows.slice(rows.findIndex(row=>row.period===a),rows.findIndex(row=>row.period===end)+1)))intervalState.end=end;if(intervalState.end&&allowed.has(b)){intervalState.bStart=b;if(!intervalResult())intervalState.bStart=null;}}
  const peak=p.get('peak');peakState.period=!intervalState.active&&completeIntervalRows().some(row=>row.period===peak)?peak:null;peakState.opener=null;
  achievementHistoryOwned=auxView==='achievements'&&history.state?.tokensAuxView==='achievements';
  const theme=(p.get('t')||'').toLowerCase();if(['auto','light','dark'].includes(theme))applyTheme(theme,false);
}
function granularityLabel(gran=state.gran,short=false){
  const en=dashboardLanguage==='en';
  if(en)return short?({day:'Day',week:'Week',month:'Month'}[gran]||gran):({day:'Daily',week:'Weekly',month:'Monthly'}[gran]||gran);
  return short?({day:'日',week:'周',month:'月'}[gran]||gran):({day:'按日',week:'按周',month:'按月'}[gran]||gran);
}
function viewDescription(){
  const en=dashboardLanguage==='en';
  const effModels=effectiveModels(),modelCount=effectiveActiveModelSet().size;
  const gran=granularityLabel(state.gran,false),focus=state.focusPeriod?fmtLabel(state.focusPeriod,state.gran):(en?'Overview':'全景'),range=rangeLabel(),compare=state.compare?(en?'Pinned':'已固定'):signalState.compareHeld?(en?'Preview':'临时预览'):(en?'Off':'关闭');
  return {gran,modelCount,modelTotal:effModels.length,focus,range,compare};
}
function syncGranControls(){document.querySelectorAll('#tabs button').forEach(x=>{const on=x.dataset.gran===state.gran;x.classList.toggle('on',on);x.setAttribute('aria-pressed',String(on));});}
function renderViewCapsule(){
  const en=dashboardLanguage==='en';
  const d=viewDescription(),label=document.getElementById('view-label'),capsule=document.getElementById('view-capsule');
  const shortGran=granularityLabel(state.gran,true);
  const modelText=en?(d.modelCount===d.modelTotal?'All models':d.modelCount+'/'+d.modelTotal+' models'):(d.modelCount===d.modelTotal?'全部模型':d.modelCount+'/'+d.modelTotal+' 模型');
  label.textContent=shortGran+' · '+modelText+' · '+d.range+' · '+d.focus;
  capsule.classList.toggle('dirty',!!state.focusPeriod||d.modelCount!==d.modelTotal||state.compare||state.range!=='all'||intervalState.active||!!peakState.period);
  const offText=en?'Off':'关闭';
  document.getElementById('view-summary').innerHTML=en
    ?'<b>'+d.gran+'</b> · '+d.modelCount+' / '+d.modelTotal+' models<br><b>Date range</b> · '+esc(d.range)+'<br><b>'+(state.focusPeriod?'Time Probe':'Time scope')+'</b> · '+esc(d.focus)+'<br><b>Prior-period comparison</b> · '+d.compare+'<br><b>Interval lens</b> · '+esc(intervalPrompt()||offText)+'<br><b>Peak profile</b> · '+esc(peakState.period||offText)
    :'<b>'+d.gran+'</b> · '+d.modelCount+' / '+d.modelTotal+' 个模型<br><b>日期范围</b> · '+esc(d.range)+'<br><b>'+(state.focusPeriod?'时光探针':'时间范围')+'</b> · '+esc(d.focus)+'<br><b>幻影对比</b> · '+d.compare+'<br><b>区间透镜</b> · '+esc(intervalPrompt()||offText)+'<br><b>峰值剖面</b> · '+esc(peakState.period||offText);
  syncGranControls();const compare=document.getElementById('compare-btn');compare.classList.toggle('on',compareActive());compare.classList.toggle('held',signalState.compareHeld&&!state.compare);compare.setAttribute('aria-pressed',String(state.compare));
}
function resetView(){clearScrub();resetInterval();peakState.period=null;state.gran='month';state.models=new Set(DATA.models);state.focusPeriod=null;state.compare=false;state.range='all';state.rangeDate='';signalState.peek=null;signalState.pinnedSignal=null;signalState.compareHeld=false;previousModels=null;trailState.step='scope';trailState.reached=0;trailState.model=null;trailState.branch=null;trailState.destination=null;invalidateDerived();renderFilters();renderDataViews();announceViewChange('已恢复月度全景',['section-overview','section-trend','section-top']);renderRangeUI();}
async function copyText(text){try{if(navigator.clipboard&&window.isSecureContext){await navigator.clipboard.writeText(text);return true;}}catch(e){}const ta=document.createElement('textarea');ta.value=text;ta.style.cssText='position:fixed;left:-9999px;top:0';document.body.appendChild(ta);ta.select();let ok=false;try{ok=document.execCommand('copy');}catch(e){}ta.remove();return ok;}
function copyViewLink(){copyText(portableViewURL()).then(ok=>toast(ok?'当前视图链接已复制':'复制失败，请从地址栏复制'));}
function viewSummaryText(){
  const en=dashboardLanguage==='en',rows=selectedRows(),dom=topModelOf(modelTotals(rows));
  const gran=granularityLabel(state.gran,false),effTotal=effectiveModels().length,effCount=effectiveActiveModelSet().size;
  const models=en?(effCount===effTotal?'All models':effCount+' / '+effTotal+' models'):(effCount===effTotal?'全部模型':effCount+' / '+effTotal+' 个模型');
  const parts=[(en?'Token Usage Dashboard':'Token 用量 Dashboard'),gran,models,rangeLabel(),(en?'Total':'总')+' '+human(sumBy(rows,'total'))+' tk',(en?'Calls':'调用')+' '+fmt(sumBy(rows,'calls')),dom?(en?'Top model ':'主力 ')+pretty(dom[0]):''];
  const win=deltaWindowInfo(rows);
  const deltaText=win?insightDeltaText(win.currTotal,win.prevTotal,false):null;
  if(deltaText){parts.push((en?'Δ ':'环比 ')+deltaText);}
  return parts.filter(Boolean).join(' · ');
}
function copyViewSummary(){copyText(viewSummaryText()).then(ok=>toast(ok?(dashboardLanguage==='en'?'View summary copied':'视图摘要已复制'):(dashboardLanguage==='en'?'Copy failed':'复制失败')));}
document.getElementById('view-capsule').addEventListener('click',e=>{e.stopPropagation();const pop=document.getElementById('view-pop'),open=!pop.classList.contains('open');pop.classList.toggle('open',open);e.currentTarget.setAttribute('aria-expanded',String(open));if(open)setTimeout(()=>document.getElementById('view-copy')?.focus(),0);});
document.getElementById('view-copy').addEventListener('click',copyViewLink);document.getElementById('view-summary-copy').addEventListener('click',copyViewSummary);document.getElementById('view-reset').addEventListener('click',resetView);document.addEventListener('click',e=>{if(!e.target.closest('.view-wrap')){document.getElementById('view-pop').classList.remove('open');document.getElementById('view-capsule').setAttribute('aria-expanded','false');}if(!e.target.closest('#signal-dock')){document.getElementById('signal-pop').classList.remove('open');document.getElementById('signal-main').setAttribute('aria-expanded','false');}});
document.getElementById('signal-main').addEventListener('click',event=>{event.stopPropagation();const pop=document.getElementById('signal-pop'),open=!pop.classList.contains('open');pop.classList.toggle('open',open);event.currentTarget.setAttribute('aria-expanded',String(open));if(open){renderSignalDock();setTimeout(()=>{const action=document.getElementById('signal-action');(action&&!action.disabled?action:document.getElementById('exact-btn'))?.focus();},0);}});
document.getElementById('signal-pop').addEventListener('click',event=>event.stopPropagation());document.getElementById('signal-clear').addEventListener('click',()=>clearSignal());document.getElementById('signal-action').addEventListener('click',event=>{const run=event.currentTarget.__signalRun;if(run)run();});document.getElementById('exact-btn').addEventListener('click',()=>{signalState.exactPinned=!signalState.exactPinned;syncExactness();renderSignalDock();document.getElementById('signal-status').textContent=signalState.exactPinned?'精确层已固定':'精确层已取消固定';});
window.addEventListener('popstate',()=>{clearScrub();peakState.period=null;restoringView=true;restoreViewFromURL();invalidateDerived();renderFilters();renderDataViews();syncAuxViewFromState();restoringView=false;});

document.getElementById('interval-btn').addEventListener('click',()=>{clearScrub();peakState.period=null;resetInterval(!intervalState.active);renderBar();renderPeakProfile();renderAttribution();renderTable();renderViewCapsule();syncViewURL();});
document.getElementById('interval-clear').addEventListener('click',()=>{resetInterval(true);renderBar();renderAttribution();renderTable();renderViewCapsule();syncViewURL();});
document.getElementById('peak-btn').addEventListener('click',event=>{if(peakState.period)closePeakProfile();else openPeakProfile(peakPeriod(),event.currentTarget);});
document.getElementById('peak-close').addEventListener('click',()=>closePeakProfile(true));
document.getElementById('peak-return').addEventListener('click',()=>{const period=peakState.period;closePeakProfile();document.querySelector('#bar .barstack[data-period="'+period+'"]')?.focus({preventScroll:true});});

const compareButton=document.getElementById('compare-btn');let compareHoldTimer=null,compareHoldReached=false;
function togglePinnedCompare(){state.compare=!state.compare;setCompareHeld(false);renderBar();renderViewCapsule();syncViewURL();announceViewChange(state.compare?'幻影对比已固定':'幻影对比已取消',['section-trend']);}
compareButton.addEventListener('pointerdown',event=>{if(event.button!==0)return;compareHoldReached=false;clearTimeout(compareHoldTimer);compareHoldTimer=setTimeout(()=>{compareHoldReached=true;setCompareHeld(true);document.getElementById('signal-status').textContent='正在临时预览上一期轮廓';},240);});
function releaseCompareHold(){clearTimeout(compareHoldTimer);compareHoldTimer=null;if(compareHoldReached){setCompareHeld(false);compareHoldReached=false;}}
compareButton.addEventListener('pointerup',event=>{clearTimeout(compareHoldTimer);compareHoldTimer=null;if(compareHoldReached){event.preventDefault();setCompareHeld(false);compareHoldReached=false;return;}togglePinnedCompare();});compareButton.addEventListener('pointercancel',releaseCompareHold);compareButton.addEventListener('pointerleave',releaseCompareHold);compareButton.addEventListener('click',event=>event.preventDefault());compareButton.addEventListener('keydown',event=>{if((event.key==='Enter'||event.key===' ')&&!event.repeat){event.preventDefault();togglePinnedCompare();}});

const LAZY_RENDERERS={project:renderProjectLens,reuse:renderReuseRiver,flow:renderFlow,value:renderValueComparison,tasks:renderTaskCost,modes:renderWorkModes,almanac:renderAlmanac,badges:renderBadges,cost:renderCostLedger};
const lazyState={};
function ensureLazyPlaceholder(card){
  let placeholder=card.querySelector(':scope > .lazy-placeholder');
  if(!placeholder){
    placeholder=document.createElement('div');placeholder.className='lazy-placeholder';placeholder.setAttribute('data-i18n-key','Loads when scrolled into view');placeholder.textContent='进入视野后加载';card.appendChild(placeholder);localizeKeyedElements(placeholder);
  }
  return placeholder;
}
function clearLazyError(card){card.classList.remove('lazy-error');card.querySelector('.lazy-error-state')?.remove();}
function showLazyError(card,name){
  clearLazyError(card);card.classList.add('lazy-error');
  const state=document.createElement('div');state.className='lazy-error-state';state.setAttribute('role','alert');state.innerHTML='<b data-i18n-key="This module is temporarily unavailable">This module is temporarily unavailable</b><span data-i18n-key="Retry loading; other modules remain available.">Retry loading; other modules remain available.</span><button class="ghostbtn" type="button" data-lazy-retry data-i18n-key="Retry">Retry</button>';
  state.querySelector('[data-lazy-retry]').addEventListener('click',()=>{const ok=renderLazy(name,true);requestAnimationFrame(()=>{if(ok&&lazyState[name]?.status==='ready'){const target=card.querySelector('h2,h3')||card;target.setAttribute('tabindex','-1');target.focus({preventScroll:true});}else if(!ok&&lazyState[name]?.status==='error')card.querySelector('.lazy-error-state [data-lazy-retry]')?.focus({preventScroll:true});});});localizeKeyedElements(state);card.appendChild(state);
}
function renderLazy(name,force=false){
  const card=document.querySelector('[data-lazy="'+name+'"]');if(!card||card.style.display==='none')return false;
  if(!force&&!lazyState[name]?.visible){ensureLazyPlaceholder(card);card.classList.add('lazy-pending');card.setAttribute('aria-busy','true');lazyState[name]=Object.assign({},lazyState[name],{dirty:true,rendered:false,status:'pending'});return false;}
  card.classList.remove('lazy-pending');card.setAttribute('aria-busy','true');clearLazyError(card);
  try{
    withRenderRangeScope(()=>LAZY_RENDERERS[name]());
    lazyState[name]=Object.assign({},lazyState[name],{dirty:false,rendered:true,error:false,status:'ready'});card.setAttribute('aria-busy','false');return true;
  }catch(error){
    lazyState[name]=Object.assign({},lazyState[name],{dirty:true,rendered:false,error:true,status:'error'});card.setAttribute('aria-busy','false');showLazyError(card,name);console.error('[tokens] lazy renderer failed:',name);return false;
  }
}
function refreshThemeVisuals(){if(!themeVisualsReady||!document.getElementById('bar'))return;invalidateDerived();withRenderRangeScope(()=>{renderBar();renderPeakProfile();renderAttribution();renderTable();const dailyDetails=document.getElementById('daily-table-details');if(dailyDetails&&dailyDetails.open)renderDailyTableContent();else{const dailyBody=document.getElementById('daily-tbody');if(dailyBody&&dailyBody.childNodes&&dailyBody.childNodes.length)dailyBody.innerHTML='';dailyTableRenderKey=null;}renderTrendLegend();renderDonut();renderFilters();renderTop();renderDataTrail();['project','reuse','flow','almanac','badges','cost'].forEach(name=>{lazyState[name]=Object.assign({},lazyState[name],{dirty:true});if(lazyState[name].visible||lazyState[name].rendered)renderLazy(name,true);});applySignalLens();renderCalendar();if(insightState)renderShareStream();});}
function markLazyDirty(){const deep=document.body.classList.contains('deep-mode');['project','reuse','flow','modes','cost'].forEach(name=>{lazyState[name]=Object.assign({},lazyState[name],{dirty:true});if(lazyState[name].visible||(deep&&name==='cost'&&lazyState[name].rendered))renderLazy(name,true);});}
function markStaticLazyDirty(){['almanac','badges'].forEach(name=>{if(!lazyState[name]?.rendered)lazyState[name]=Object.assign({},lazyState[name],{dirty:true});});}
function initLazyRendering(){
  document.querySelectorAll('[data-lazy]').forEach(card=>{const name=card.dataset.lazy;lazyState[name]={visible:false,dirty:true,rendered:false};ensureLazyPlaceholder(card);card.classList.add('lazy-pending');});
  if(!('IntersectionObserver'in window)){Object.keys(LAZY_RENDERERS).forEach(name=>{lazyState[name].visible=true;if(!lazyState[name].rendered)renderLazy(name,true);});return;}
  const observer=new IntersectionObserver(entries=>entries.forEach(entry=>{const name=entry.target.dataset.lazy;lazyState[name]=Object.assign({},lazyState[name],{visible:entry.isIntersecting});if(entry.isIntersecting&&(lazyState[name].dirty||!lazyState[name].rendered))renderLazy(name,true);}),{rootMargin:'500px 0px'});
  document.querySelectorAll('[data-lazy]').forEach(card=>observer.observe(card));
}
/* ---- 首屏洞察：今日赛跑 / 模型份额流 / 活跃日历 ----
   数学全部在 InsightCore；这里只负责取数（DATA/state）、双语文案与 SVG 绘制。
   三个容器都带 data-i18n-skip，所有文案在此按 dashboardLanguage 直接生成。 */
var insightState={streamMode:'share',streamIndex:null,stream:null,streamArmed:null,race:null,cal:null,calDay:null,calArmed:null,calLayout:null,width:{},paceKey:null,streamKey:null,calKey:null,dirty:false};
function insightEn(){return dashboardLanguage==='en';}
function insightSelected(){return effectiveModels().filter(model=>state.models.has(model));}
function insightRowsByDay(){const out={};effectiveGranRows('day').forEach(row=>{if(row&&isoDayValid(row.period))out[row.period]=row;});return out;}
function insightDayTotals(){
  const selected=insightSelected(),out={};
  effectiveGranRows('day').forEach(row=>{if(!row||!isoDayValid(row.period))return;let total=0;selected.forEach(model=>{total+=model==='other'?effectiveOtherValue(row.period,'day',row.models?.[model]||0):(Number(row.models?.[model])||0);});out[row.period]=total;});
  return out;
}
/* 当天按模型筛选的 24 小时桶；无记录日视为全零，有记录但缺小时明细时返回 null（不能伪造）。 */
function insightHours(day,rows){
  const detail=DATA.day_details?.[day],row=rows[day],active=effectiveActiveModelSet();
  if(detail&&detail.hourly_models&&typeof detail.hourly_models==='object'){
    const out=new Array(24).fill(0);
    Object.entries(detail.hourly_models).forEach(([model,values])=>{if(active.has(model)&&Array.isArray(values))values.forEach((value,hour)=>{if(hour<24)out[hour]+=Number(value)||0;});});
    return out;
  }
  if(detail&&Array.isArray(detail.hourly)&&!hasHiddenSources()&&state.models.size===(DATA.models||[]).length)return detail.hourly.slice(0,24).map(value=>Number(value)||0);
  return row&&Number(row.total)>0?null:new Array(24).fill(0);
}
function insightWeekday(day){const index=InsightCore.weekdayMonday(day);return insightEn()?['Mon','Tue','Wed','Thu','Fri','Sat','Sun'][index]:'周'+'一二三四五六日'[index];}
function insightShortDay(day){return day?day.slice(5):'';}
function insightClock(){
  const match=/(\d{1,2}):(\d{2})/.exec(String(DATA.generated||'').slice(10));
  if(!match)return null;const hour=Number(match[1]),minute=Number(match[2]);
  return hour<24&&minute<60?{hour,minute}:null;
}
/* 变化文本：昨日/上期过小时返回 null（改用人话），超过 ±999% 用倍数。
   arrows=false 时用 +/− 前缀，供复制摘要与明细行使用。 */
function insightDeltaText(current,previous,arrows=true){
  const s=InsightCore.deltaSignal(current,previous);
  if(!s||s.kind==='none')return null;
  const body=s.kind==='multiple'?s.ratio.toFixed(1)+'×':Math.abs(s.percent).toFixed(1)+'%';
  return arrows?((s.percent>=0?'▲ ':'▼ ')+body):((s.percent>=0?'+':'−')+body);
}
function insightAlmostNothing(en){return en?'almost nothing at this time yesterday':'昨日此时几乎没有用量';}
function insightTip(tip,plot,html,x,anchor){
  tip.innerHTML=html;tip.hidden=false;
  const width=plot.clientWidth,tipWidth=tip.offsetWidth;
  let left=x+14;if(left+tipWidth>width-4)left=Math.max(4,x-tipWidth-14);
  tip.style.left=Math.round(left)+'px';
  /* anchor={above,below}：有空间时放在目标下方，否则放上方，避免遮住目标所在行。 */
  if(anchor){const height=tip.offsetHeight,room=plot.clientHeight;tip.style.top=Math.round(anchor.below+height+4<=room||anchor.above-height-6<0?anchor.below+6:anchor.above-height-6)+'px';}
  else tip.style.top='';
}
function insightHideTip(id){const tip=document.getElementById(id);if(tip)tip.hidden=true;}
function insightSmoothPath(xs,ys,move){
  let d=(move?'M':'L')+xs[0].toFixed(1)+','+ys[0].toFixed(1);
  for(let i=1;i<xs.length;i++){const mid=((xs[i-1]+xs[i])/2).toFixed(1);d+='C'+mid+','+ys[i-1].toFixed(1)+' '+mid+','+ys[i].toFixed(1)+' '+xs[i].toFixed(1)+','+ys[i].toFixed(1);}
  return d;
}
function insightPlotWidth(element,fallback){const width=Math.round(element?.clientWidth||0);return width>0?width:fallback;}

/* 1) 今日 vs 昨日同时刻：固定窗口，跟随模型筛选，不受日期范围筛选。 */
function renderPaceRace(){
  const box=document.getElementById('pace-race');if(!box)return;
  const hide=()=>{box.hidden=true;insightState.race=null;};
  const today=generatedDay(),clock=insightClock(),since=DATA.range?.since,until=DATA.range?.until;
  if(!today||!clock||(isoDayValid(until)&&today>until)||!(DATA.day||[]).length)return hide();
  const rows=insightRowsByDay(),yesterday=addISODays(today,-1);
  const todayHours=insightHours(today,rows),yesterdayHours=isoDayValid(since)&&yesterday<since?null:insightHours(yesterday,rows);
  if(!todayHours||!yesterdayHours)return hide();
  const baseline=[];
  for(let i=1;i<=7;i++){const day=addISODays(today,-i);if(isoDayValid(since)&&day<since)break;const hours=insightHours(day,rows);if(hours)baseline.push(hours);}
  const race=InsightCore.paceRace({today:todayHours,yesterday:yesterdayHours,baseline:baseline.length>=3?baseline:null,hour:clock.hour,minute:clock.minute});
  if(!race||(race.today.total<=0&&race.yesterday.total<=0))return hide();
  insightState.race=race;box.hidden=false;
  const en=insightEn(),time=String(race.hour).padStart(2,'0')+':'+String(race.minute).padStart(2,'0');
  document.getElementById('pace-k').textContent=en?'Today vs yesterday · same time':'今日 vs 昨日 · 同一时刻';
  const deltaEl=document.getElementById('pace-delta'),leadEl=document.getElementById('pace-lead');
  const deltaText=insightDeltaText(race.today.total,race.yesterday.atCutoff);
  if(deltaText){
    deltaEl.dataset.lead=race.lead;
    deltaEl.textContent=deltaText;
    leadEl.textContent={
      ahead:en?'ahead of yesterday at '+time:'领先昨日 '+time,
      behind:en?'behind yesterday at '+time:'落后昨日 '+time,
      even:en?'level with yesterday at '+time:'与昨日 '+time+' 持平',
      idle:en?'quiet so far, like yesterday at '+time:'今天和昨天此时都还没开工',
    }[race.lead]||'';
  }else{
    delete deltaEl.dataset.lead;
    deltaEl.textContent='';
    leadEl.textContent=insightAlmostNothing(en);
  }
  const stats=[
    [en?'Today so far':'今日截至 '+time,human(race.today.total)],
    [en?'Yesterday by '+time:'昨日同时刻',human(race.yesterday.atCutoff)],
    [en?'Yesterday, full day':'昨日全天',human(race.yesterday.total)],
  ];
  if(race.baseline){const baselineDelta=insightDeltaText(race.today.total,race.baseline.atCutoff,false);stats.push([en?race.baseline.days+'-day average by '+time:'近 '+race.baseline.days+' 日同时刻均值',human(race.baseline.atCutoff)+(baselineDelta?' · '+baselineDelta:'')]);}
  if(race.projection!==null)stats.push([en?'Full day at yesterday\'s pace':'按昨日节奏外推全天','≈ '+human(race.projection)]);
  document.getElementById('pace-stats').innerHTML=stats.map(([k,v])=>'<div><dt>'+esc(k)+'</dt><dd>'+esc(v)+'</dd></div>').join('');
  document.getElementById('pace-note').textContent=en
    ?'Fixed window aligned to the generation time '+time+'; follows the model filter, not the date range. Yesterday\'s '+time+' hour is prorated by minute. The projection only reuses yesterday\'s curve shape.'
    :'固定窗口，按生成时刻 '+time+' 对齐；跟随模型筛选，不受日期范围筛选。昨日截止小时按分钟折算；外推只是套用昨日曲线形状的估算。';
  drawPaceChart(race);
}
function drawPaceChart(race){
  const svg=document.getElementById('pace-chart'),plot=document.getElementById('pace-plot');
  const W=insightPlotWidth(plot,520),H=W<420?132:148,pl=6,pr=W<420?40:56,pt=12,pb=22;
  insightState.width.pace=W;
  const top=Math.max(1,race.today.total,race.yesterday.total,race.baseline?race.baseline.total:0)*1.08;
  const x=hour=>pl+(W-pl-pr)*hour/24,y=value=>pt+(H-pt-pb)*(1-value/top);
  const points=(cum,upto)=>{const out=[];for(let k=0;k<=Math.min(24,Math.floor(upto));k++)out.push([x(k),y(cum[k])]);return out;};
  const poly=list=>list.map((p,i)=>(i?'L':'M')+p[0].toFixed(1)+','+p[1].toFixed(1)).join('');
  const todayPts=points(race.today.cum,race.hour);todayPts.push([x(race.cutoff),y(race.today.total)]);
  const yPts=points(race.yesterday.cum,24),en=insightEn();
  let html='<line class=pace-axis x1="'+pl+'" x2="'+(W-pr)+'" y1="'+(H-pb)+'" y2="'+(H-pb)+'"/>';
  [0,6,12,18,24].forEach(h=>{html+='<text class=pace-tick x="'+x(h).toFixed(1)+'" y="'+(H-6)+'" text-anchor="'+(h===0?'start':h===24?'end':'middle')+'">'+String(h).padStart(2,'0')+'</text>';});
  if(race.baseline)html+='<path class=pace-base d="'+poly(points(race.baseline.cum,24))+'"/>';
  html+='<path class=pace-yesterday d="'+poly(yPts)+'"/>';
  html+='<path class=pace-area d="'+poly(todayPts)+'L'+x(race.cutoff).toFixed(1)+','+(H-pb)+'L'+x(0).toFixed(1)+','+(H-pb)+'Z"/>';
  html+='<path class=pace-today pathLength="1" d="'+poly(todayPts)+'"/>';
  html+='<line class=pace-cutoff x1="'+x(race.cutoff).toFixed(1)+'" x2="'+x(race.cutoff).toFixed(1)+'" y1="'+pt+'" y2="'+(H-pb)+'"/>';
  html+='<circle class=pace-dot-y cx="'+x(race.cutoff).toFixed(1)+'" cy="'+y(race.yesterday.atCutoff).toFixed(1)+'" r="3"/>';
  html+='<circle class=pace-dot cx="'+x(race.cutoff).toFixed(1)+'" cy="'+y(race.today.total).toFixed(1)+'" r="4.5"/>';
  html+='<text class=pace-end x="'+(W-pr+6)+'" y="'+(y(race.yesterday.total)+4).toFixed(1)+'">'+(en?'Yest.':'昨日')+'</text>';
  html+='<line class=insight-guide id=pace-guide x1="0" x2="0" y1="'+pt+'" y2="'+(H-pb)+'" visibility="hidden"/>';
  svg.setAttribute('viewBox','0 0 '+W+' '+H);svg.setAttribute('width',W);svg.setAttribute('height',H);
  svg.setAttribute('aria-label',(en?'Cumulative tokens by hour: today ':'按小时累计 Token：今日 ')+human(race.today.total)+(en?', yesterday at the same time ':'，昨日同时刻 ')+human(race.yesterday.atCutoff));
  svg.innerHTML=html;
  insightState.paceGeom={W,H,pl,pr,pt,pb,x,y};
  const legend=document.getElementById('pace-legend');
  const swatch=kind=>'<svg width="18" height="6" aria-hidden="true"><line class="'+kind+'" x1="1" x2="17" y1="3" y2="3"/></svg>';
  if(legend)legend.innerHTML='<span>'+swatch('pace-today')+(en?'Today':'今日')+'</span><span>'+swatch('pace-yesterday')+(en?'Yesterday':'昨日')+'</span>'+(race.baseline?'<span>'+swatch('pace-base')+(en?race.baseline.days+'-day average':'近 '+race.baseline.days+' 日均值')+'</span>':'');
}
function paceHover(event){
  const race=insightState.race,geom=insightState.paceGeom;if(!race||!geom)return;
  const svg=document.getElementById('pace-chart'),rect=svg.getBoundingClientRect(),px=(event.clientX-rect.left)*(geom.W/Math.max(1,rect.width));
  const hour=Math.max(0,Math.min(24,Math.round((px-geom.pl)/(geom.W-geom.pl-geom.pr)*24))),en=insightEn();
  const guide=document.getElementById('pace-guide');if(guide){guide.setAttribute('x1',geom.x(hour));guide.setAttribute('x2',geom.x(hour));guide.setAttribute('visibility','visible');}
  const label=String(hour).padStart(2,'0')+':00',lines=['<b>'+esc((en?'By ':'截至 ')+label)+'</b>'];
  if(hour<=race.hour)lines.push('<span><i class=tip-line data-kind=today></i>'+esc((en?'Today ':'今日 ')+human(race.today.cum[hour]))+'</span>');
  lines.push('<span><i class=tip-line data-kind=yesterday></i>'+esc((en?'Yesterday ':'昨日 ')+human(race.yesterday.cum[hour]))+'</span>');
  if(race.baseline)lines.push('<span><i class=tip-line data-kind=base></i>'+esc((en?'Average ':'均值 ')+human(race.baseline.cum[hour]))+'</span>');
  insightTip(document.getElementById('pace-tip'),document.getElementById('pace-plot'),lines.join(''),geom.x(hour)*(rect.width/geom.W));
}

/* 2) 模型份额流：完整报告日序列；日期范围以高亮表示，点击某天设为统计范围。 */
function insightStreamDays(){
  const periods=effectiveGranRows('day').map(row=>row&&row.period).filter(isoDayValid).sort();
  const since=isoDayValid(DATA.range?.since)?DATA.range.since:periods[0],until=isoDayValid(DATA.range?.until)?DATA.range.until:periods[periods.length-1];
  return since&&until?InsightCore.continuousDays(since,until):[];
}
function insightBaseKey(){
  const sel=insightSelected().join(',');
  const hid=[...effectiveHiddenSources()].sort().join(',');
  return sel+'|'+hid+'|'+dashboardLanguage+'|'+(DATA.generated||'')+'|'+(DATA.day?.length||0)+'|'+currentTheme();
}
function updateShareStreamRangeOverlay(){
  const svg=document.getElementById('share-stream-svg'),stream=insightState.stream,g=insightState.streamGeom;
  if(!svg||!stream||!g)return false;
  const host=svg.querySelector('#ss-range-overlay');if(!host)return false;
  const info=rangeInfo(),n=stream.days.length;
  let overlay='';
  if(info.since){
    const first=stream.days.findIndex(day=>day>=info.since),lastIdx=stream.days.length-1-[...stream.days].reverse().findIndex(day=>day<=info.until);
    if(first>=0&&lastIdx>=first){
      const half=(g.W-g.pl-g.pr)/Math.max(1,n-1)/2,left=Math.max(g.pl,g.x(first)-half),right=Math.min(g.W-g.pr,g.x(lastIdx)+half);
      if(left>g.pl)overlay+='<rect class=ss-dim x="'+g.pl+'" y="'+g.pt+'" width="'+(left-g.pl).toFixed(1)+'" height="'+(g.H-g.pt-g.pb)+'"/>';
      if(right<g.W-g.pr)overlay+='<rect class=ss-dim x="'+right.toFixed(1)+'" y="'+g.pt+'" width="'+(g.W-g.pr-right).toFixed(1)+'" height="'+(g.H-g.pt-g.pb)+'"/>';
      overlay+='<rect class=ss-range x="'+left.toFixed(1)+'" y="'+(g.pt-1)+'" width="'+Math.max(2,right-left).toFixed(1)+'" height="'+(g.H-g.pt-g.pb+2)+'"/>';
    }
  }
  host.innerHTML=overlay;
  return true;
}
function renderShareStream(){
  const box=document.getElementById('share-stream');if(!box)return;
  const mode=insightState.streamMode==='volume'?'volume':'share';
  const sk=insightBaseKey()+'|'+mode;
  const plotW=insightPlotWidth(document.getElementById('share-stream-plot'),720);
  if(insightState.streamKey===sk&&insightState.stream&&insightState.width.stream===plotW&&!box.hidden&&updateShareStreamRangeOverlay()){
    return;
  }
  const days=insightStreamDays(),selected=insightSelected(),en=insightEn();
  const rowsByDay={};Object.entries(insightRowsByDay()).forEach(([day,row])=>{
    const m=Object.assign({},row.models||{});
    if(Object.prototype.hasOwnProperty.call(m,'other'))m.other=effectiveOtherValue(day,'day',m.other||0);
    rowsByDay[day]=m;
  });
  const stream=days.length>=2&&selected.length?InsightCore.shareStream({days,rows:rowsByDay,models:selected,mode,smooth:mode==='share'?7:3}):null;
  if(!stream||!stream.layers.length||stream.max<=0){box.hidden=true;insightState.stream=null;insightState.streamKey=null;return;}
  box.hidden=false;insightState.stream=stream;insightState.streamKey=sk;
  if(insightState.streamIndex!==null&&insightState.streamIndex>=days.length)insightState.streamIndex=null;
  document.getElementById('share-stream-title').textContent=en?'Model share stream':'模型份额流';
  document.getElementById('share-stream-sub').textContent=mode==='share'
    ?(en?'Each model\'s share of daily tokens, 7-day centred smoothing. Follows the model filter; the date range is highlighted, not cropped.':'每日各模型 Token 份额（7 日居中平滑）。跟随模型筛选；日期范围以高亮显示、不裁剪图形。')
    :(en?'Streamgraph: width is daily tokens (3-day smoothing), centred on a floating baseline. Follows the model filter.':'河流图：宽度 = 每日 Token 总量（3 日平滑），以居中基线展开。跟随模型筛选。');
  const modes=document.getElementById('share-stream-modes');modes.setAttribute('aria-label',en?'Stream view':'份额流视图');
  modes.querySelectorAll('[data-stream-mode]').forEach(button=>{const on=button.dataset.streamMode===mode;button.setAttribute('aria-pressed',String(on));button.textContent=button.dataset.streamMode==='share'?(en?'Share':'份额'):(en?'Stream':'河流');});
  drawShareStream(stream);
  streamReadout(null);
}
function drawShareStream(stream){
  const svg=document.getElementById('share-stream-svg'),plot=document.getElementById('share-stream-plot');
  const W=insightPlotWidth(plot,720),H=W<480?190:230,pl=stream.mode==='share'?34:8,pr=8,pt=8,pb=24,n=stream.days.length,en=insightEn();
  insightState.width.stream=W;
  const x=i=>pl+(W-pl-pr)*i/Math.max(1,n-1);
  const y=stream.mode==='share'?value=>pt+(H-pt-pb)*(1-value):value=>pt+(H-pt-pb)*(.5-value/Math.max(1,stream.max));
  const xs=stream.days.map((_,i)=>x(i)),rev=xs.slice().reverse();
  let html='';
  if(stream.mode==='share')[0,.5,1].forEach(v=>{html+='<line class=ss-grid x1="'+pl+'" x2="'+(W-pr)+'" y1="'+y(v).toFixed(1)+'" y2="'+y(v).toFixed(1)+'"/><text class=ss-tick x="'+(pl-6)+'" y="'+(y(v)+3.5).toFixed(1)+'" text-anchor=end>'+Math.round(v*100)+'%</text>';});
  stream.layers.forEach(layer=>{
    const top=layer.y1.map(y),bottom=layer.y0.map(y).reverse();
    html+='<path class=ss-layer data-model="'+esc(layer.model)+'" style="fill:'+esc(modelColor(layer.model))+'" d="'+insightSmoothPath(xs,top,true)+insightSmoothPath(rev,bottom,false)+'Z"/>';
  });
  html+='<g id=ss-range-overlay>';
  const info=rangeInfo();
  if(info.since){
    const first=stream.days.findIndex(day=>day>=info.since),lastIdx=stream.days.length-1-[...stream.days].reverse().findIndex(day=>day<=info.until);
    if(first>=0&&lastIdx>=first){
      const half=(W-pl-pr)/Math.max(1,n-1)/2,left=Math.max(pl,x(first)-half),right=Math.min(W-pr,x(lastIdx)+half);
      if(left>pl)html+='<rect class=ss-dim x="'+pl+'" y="'+pt+'" width="'+(left-pl).toFixed(1)+'" height="'+(H-pt-pb)+'"/>';
      if(right<W-pr)html+='<rect class=ss-dim x="'+right.toFixed(1)+'" y="'+pt+'" width="'+(W-pr-right).toFixed(1)+'" height="'+(H-pt-pb)+'"/>';
      html+='<rect class=ss-range x="'+left.toFixed(1)+'" y="'+(pt-1)+'" width="'+Math.max(2,right-left).toFixed(1)+'" height="'+(H-pt-pb+2)+'"/>';
    }
  }
  html+='</g>';
  const labels=[];let lastX=-99;
  stream.days.forEach((day,i)=>{if((day.slice(8)==='01'||i===0)&&x(i)-lastX>=44){labels.push([i,day]);lastX=x(i);}});
  if(labels.length<2)labels.push([n-1,stream.days[n-1]]);
  labels.forEach(([i,day])=>{const monthLabel=day.slice(8)==='01'?(en?['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec'][Number(day.slice(5,7))-1]:Number(day.slice(5,7))+'月'):insightShortDay(day);html+='<text class=ss-tick x="'+Math.min(W-pr,Math.max(pl,x(i))).toFixed(1)+'" y="'+(H-7)+'" text-anchor="'+(i===n-1?'end':i===0?'start':'middle')+'">'+esc(monthLabel)+'</text>';});
  html+='<line class=insight-guide id=ss-guide x1="0" x2="0" y1="'+pt+'" y2="'+(H-pb)+'" visibility="hidden"/>';
  svg.setAttribute('viewBox','0 0 '+W+' '+H);svg.setAttribute('width',W);svg.setAttribute('height',H);
  svg.setAttribute('aria-label',(en?'Model share stream, ':'模型份额流，')+stream.days[0]+' → '+stream.days[n-1]+(en?'. Arrow keys move by day; Enter sets the date range.':'。方向键逐日移动，Enter 设为统计范围。'));
  svg.innerHTML=html;
  insightState.streamGeom={W,H,pl,pr,pt,pb,x};
}
function streamDayHtml(stream,index){
  const en=insightEn(),day=stream.days[index],raw=stream.raw[index],total=stream.totals[index];
  const expanded=[];
  Object.entries(raw).forEach(([model,value])=>{
    if(value<=0)return;
    if(model==='other'){
      const {named,residual}=otherSubBreakdownForPeriod(day,'day',value,true);
      if(named.length||residual>0){
        named.forEach(([name,subVal])=>{if(subVal>0)expanded.push({key:'other',label:name,sources:otherModelSources(name),value:subVal});});
        if(residual>0)expanded.push({key:'other',label:en?'Unidentified remainder':'未识别的剩余量',sources:[],value:residual});
        return;
      }
    }
    expanded.push({key:model,label:pretty(model),sources:[],value});
  });
  expanded.sort((a,b)=>b.value-a.value);
  let html='<b>'+esc(day+' '+insightWeekday(day))+'</b><span class=tip-total>'+esc(total>0?fmt(total)+' Token':(en?'No records':'无记录'))+'</span>';
  const maxItems=expanded.some(item=>item.key==='other')?expanded.length:5;
  expanded.slice(0,maxItems).forEach(item=>{
    const src=item.sources.length?' ('+item.sources.join(', ')+')':'';
    html+='<span><i class=tip-dot style="background:'+esc(modelColor(item.key))+'"></i>'+esc(item.label+src)+' <em>'+esc(fmt(item.value)+' · '+pct(item.value,total))+'</em></span>';
  });
  if(expanded.length>maxItems)html+='<span class=tip-more>'+esc((en?'+':'另 ')+(expanded.length-maxItems)+(en?' more':' 个模型'))+'</span>';
  html+='<small>'+esc(en?'Click to set as date range':'点击设为统计范围')+'</small>';
  return html;
}
function streamReadout(index){
  const stream=insightState.stream,el=document.getElementById('share-stream-readout');if(!stream||!el)return;
  const en=insightEn();
  if(index===null){
    const last=stream.layers.map(layer=>[layer.model,layer.share[layer.share.length-1]]).sort((a,b)=>b[1]-a[1])[0];
    const widest=stream.layers.slice().sort((a,b)=>b.peak.share-a.peak.share)[0];
    let text=last&&last[1]>0?(en?'Latest: '+pretty(last[0])+' leads at '+(last[1]*100).toFixed(1)+'%':'最近一天：'+pretty(last[0])+' 份额最高，'+(last[1]*100).toFixed(1)+'%'):'';
    if(widest&&widest.peak.day&&widest.peak.share>0&&widest.peak.day!==stream.days[stream.days.length-1])text+=(text?(en?'; ':'；'):'')+(en?pretty(widest.model)+' peaked at '+(widest.peak.share*100).toFixed(1)+'% on '+widest.peak.day:pretty(widest.model)+' 在 '+widest.peak.day+' 份额达到峰值 '+(widest.peak.share*100).toFixed(1)+'%');
    el.textContent=text+(en?'.':'。');return;
  }
  const day=stream.days[index],raw=stream.raw[index],total=stream.totals[index],top=Object.entries(raw).sort((a,b)=>b[1]-a[1])[0];
  el.textContent=day+' '+insightWeekday(day)+' · '+(total>0?fmt(total)+' Token'+(top&&top[1]>0?(en?' · top ':' · 主力 ')+pretty(top[0])+' '+pct(top[1],total):''):(en?'no records':'无记录'))+(en?' · Enter sets the date range':' · Enter 设为统计范围');
}
function streamShow(index,announce){
  const stream=insightState.stream,geom=insightState.streamGeom;if(!stream||!geom)return;
  index=Math.max(0,Math.min(stream.days.length-1,index));insightState.streamIndex=index;
  const svg=document.getElementById('share-stream-svg'),rect=svg.getBoundingClientRect(),scale=rect.width/geom.W||1,gx=geom.x(index);
  const guide=document.getElementById('ss-guide');if(guide){guide.setAttribute('x1',gx.toFixed(1));guide.setAttribute('x2',gx.toFixed(1));guide.setAttribute('visibility','visible');}
  insightTip(document.getElementById('share-stream-tip'),document.getElementById('share-stream-plot'),streamDayHtml(stream,index),gx*scale);
  if(announce)streamReadout(index);
}
function streamHide(){insightHideTip('share-stream-tip');const guide=document.getElementById('ss-guide');if(guide)guide.setAttribute('visibility','hidden');}
function streamIndexAt(event){
  const geom=insightState.streamGeom,stream=insightState.stream;if(!geom||!stream)return null;
  const rect=document.getElementById('share-stream-svg').getBoundingClientRect(),px=(event.clientX-rect.left)*(geom.W/Math.max(1,rect.width));
  return Math.max(0,Math.min(stream.days.length-1,Math.round((px-geom.pl)/((geom.W-geom.pl-geom.pr)/Math.max(1,stream.days.length-1)))));
}
function insightCommitDay(day){if(isoDayValid(day))applyRange('custom',day);}

/* 3) 活跃日历：最近若干周的每日 Token 与连续天数；点击某天设为统计范围。 */
function renderActivityCalendar(){
  const box=document.getElementById('activity-cal');if(!box)return;
  const ck=insightBaseKey(),availW=insightPlotWidth(box,720);
  if(insightState.calKey===ck&&insightState.cal&&insightState.width.cal===availW&&!box.hidden){
    const info=rangeInfo();
    const svg=document.getElementById('activity-svg');
    if(svg){svg.querySelectorAll('.ac-cell').forEach(el=>{const d=el.dataset.day;el.classList.toggle('is-range',!!(info.since&&d>=info.since&&d<=info.until));});}
    calReadout(info.since&&info.since===info.until?calCell(info.since):null);
    return;
  }
  const periods=effectiveGranRows('day').map(row=>row&&row.period).filter(isoDayValid).sort();
  const end=isoDayValid(DATA.range?.until)?DATA.range.until:(periods[periods.length-1]||null);
  if(!end||!periods.length){box.hidden=true;insightState.cal=null;return;}
  const first=isoDayValid(DATA.range?.since)?DATA.range.since:periods[0];
  const span=InsightCore.continuousDays(first,end).length||periods.length;
  const weeks=Math.max(13,Math.min(53,Math.ceil(span/7)+1));
  const cal=InsightCore.activityCalendar({totals:insightDayTotals(),endDay:end,weeks,first});
  if(!cal){box.hidden=true;insightState.cal=null;insightState.calKey=null;return;}
  box.hidden=false;insightState.cal=cal;insightState.calKey=ck;
  const info=rangeInfo();
  if(!insightState.calDay||insightState.calDay<cal.start||insightState.calDay>end)insightState.calDay=info.since&&info.since===info.until?info.since:end;
  const en=insightEn(),s=cal.stats;
  document.getElementById('activity-title').textContent=en?'Activity calendar · last '+weeks+' weeks':'活跃日历 · 最近 '+weeks+' 周';
  document.getElementById('activity-sub').textContent=en?'Daily tokens for the selected models; shades are quartiles of active days. Click a day to set it as the date range.':'按当前模型筛选的每日 Token；色阶按活跃日的四分位划分。点击某天即可设为统计范围。';
  const streakNote=s.current.pendingToday&&s.current.length?(en?'counting from yesterday':'今天尚无记录，从昨天起算'):(s.current.length?insightShortDay(s.current.start)+' → '+insightShortDay(s.current.end):(en?'no active run':'尚未连续'));
  const tiles=[
    ['current',String(s.current.length),en?'Current streak (days)':'当前连续天数',streakNote,null],
    ['longest',String(s.longest.length),en?'Longest streak (days)':'最长连续天数',s.longest.length?insightShortDay(s.longest.start)+' → '+insightShortDay(s.longest.end):'—',null],
    ['active',s.activeDays+(s.spanDays?' / '+s.spanDays:''),en?'Active days':'活跃天数',s.spanDays?pct(s.activeDays,s.spanDays):'',null],
    ['busiest',s.busiest?human(s.busiest.total):'—',en?'Busiest day':'最忙的一天',s.busiest?s.busiest.day+' '+insightWeekday(s.busiest.day):'—',s.busiest?s.busiest.day:null],
    ['weekday',s.topWeekday===null?'—':(en?['Mon','Tue','Wed','Thu','Fri','Sat','Sun'][s.topWeekday]:'周'+'一二三四五六日'[s.topWeekday]),en?'Heaviest weekday':'Token 最多的星期',en?'by total tokens':'按 Token 合计',null],
  ];
  document.getElementById('activity-stats').innerHTML=tiles.map(([key,value,label,note,day])=>{
    const inner='<b>'+esc(value)+'</b><span>'+esc(label)+'</span><small>'+esc(note)+'</small>';
    return day?'<button type=button class="ac-stat is-action" data-stat="'+key+'" data-day="'+esc(day)+'" aria-label="'+esc((en?'Set date range to busiest day ':'把统计范围设为最忙的一天 ')+day)+'">'+inner+'</button>':'<div class=ac-stat data-stat="'+key+'">'+inner+'</div>';
  }).join('');
  document.getElementById('activity-legend').innerHTML='<span>'+(en?'Less':'少')+'</span>'+[0,1,2,3,4].map(level=>'<i class=l'+level+'></i>').join('')+'<span>'+(en?'More':'多')+'</span>';
  drawActivityCalendar(cal,info);
  /* 单日范围时读数直接说明当前选中的那一天。 */
  calReadout(info.since&&info.since===info.until?calCell(info.since):null);
}
function drawActivityCalendar(cal,info){
  const svg=document.getElementById('activity-svg'),scroll=document.getElementById('activity-scroll'),box=document.getElementById('activity-cal'),en=insightEn();
  const avail=insightPlotWidth(box,720),labelW=en?30:22,top=18,gap=3;
  insightState.width.cal=avail;
  /* 周数少（短报告）时日历放大并与统计并排，避免右侧大片空白；周数多时铺满整行。 */
  const side=avail>=labelW+cal.weeks*27+420;box.classList.toggle('is-side',side);
  const cell=side?24:Math.max(11,Math.min(20,Math.floor((avail-labelW)/cal.weeks)-gap)),step=cell+gap;
  const W=labelW+cal.weeks*step,H=top+7*step;
  let html='';
  [0,2,4].forEach(row=>{html+='<text class=ac-label x="0" y="'+(top+row*step+cell-2)+'">'+esc(en?['Mon','','Wed','','Fri'][row]:'一 三 五'.split(' ')[row/2])+'</text>';});
  let lastLabelX=-99;
  cal.months.forEach(month=>{const mx=labelW+month.col*step;if(mx-lastLabelX<28)return;lastLabelX=mx;html+='<text class=ac-label x="'+mx+'" y="11">'+esc(en?['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec'][month.monthNumber-1]:month.monthNumber+'月')+'</text>';});
  cal.cells.forEach(c=>{
    const inRange=info.since&&c.day>=info.since&&c.day<=info.until;
    html+='<rect class="ac-cell l'+c.level+(c.outside?' is-out':'')+(inRange?' is-range':'')+(c.day===cal.end?' is-end':'')+'" data-day="'+c.day+'" x="'+(labelW+c.col*step)+'" y="'+(top+c.row*step)+'" width="'+cell+'" height="'+cell+'" rx="2.5"/>';
  });
  html+='<rect class=ac-cursor id=ac-cursor x="0" y="0" width="'+(cell+4)+'" height="'+(cell+4)+'" rx="4"/>';
  svg.setAttribute('viewBox','0 0 '+W+' '+H);svg.setAttribute('width',W);svg.setAttribute('height',H);
  svg.setAttribute('aria-label',(en?'Activity calendar, ':'活跃日历，')+cal.start+' → '+cal.end+(en?'. Arrow keys move; Enter sets the date range.':'。方向键移动，Enter 设为统计范围。'));
  svg.innerHTML=html;
  insightState.calLayout={labelW,top,step,cell,W,H};
  calPlaceCursor(insightState.calDay);
  if(scroll.scrollWidth>scroll.clientWidth&&!scroll.dataset.scrolled){scroll.scrollLeft=scroll.scrollWidth;scroll.dataset.scrolled='1';}
}
function calCell(day){return insightState.cal?.cells.find(c=>c.day===day)||null;}
function calPlaceCursor(day){
  const c=calCell(day),layout=insightState.calLayout,cursor=document.getElementById('ac-cursor');if(!c||!layout||!cursor)return;
  cursor.setAttribute('x',layout.labelW+c.col*layout.step-2);cursor.setAttribute('y',layout.top+c.row*layout.step-2);
}
function calDayHtml(c){
  const en=insightEn();
  let html='<b>'+esc(c.day+' '+insightWeekday(c.day))+'</b><span class=tip-total>'+esc(c.outside?(en?'Before the report range':'早于报告范围'):c.total>0?fmt(c.total)+' Token':(en?'No records':'无记录'))+'</span>';
  if(!c.outside)html+='<small>'+esc(en?'Click to set as date range':'点击设为统计范围')+'</small>';
  return html;
}
function calReadout(c){
  const el=document.getElementById('activity-readout');if(!el)return;const en=insightEn();
  if(!c){el.textContent=en?'Arrow keys move by day and week; Enter sets the date range.':'方向键按天/按周移动，Enter 设为统计范围。';return;}
  el.textContent=c.day+' '+insightWeekday(c.day)+' · '+(c.outside?(en?'before the report range':'早于报告范围'):c.total>0?fmt(c.total)+' Token':(en?'no records':'无记录'));
}
function calShow(day,announce){
  const c=calCell(day),layout=insightState.calLayout;if(!c||!layout)return;
  insightState.calDay=day;calPlaceCursor(day);
  const scroll=document.getElementById('activity-scroll'),cx=layout.labelW+c.col*layout.step+layout.cell/2;
  const svgRect=document.getElementById('activity-svg').getBoundingClientRect(),plotRect=scroll.parentElement.getBoundingClientRect();
  const cellTop=svgRect.top-plotRect.top+layout.top+c.row*layout.step;
  insightTip(document.getElementById('activity-tip'),scroll.parentElement,calDayHtml(c),svgRect.left-plotRect.left+cx,{above:cellTop,below:cellTop+layout.cell});
  if(announce){calReadout(c);const left=cx-scroll.clientWidth/2;if(cx<scroll.scrollLeft||cx>scroll.scrollLeft+scroll.clientWidth)scroll.scrollLeft=Math.max(0,left);}
}
function calCommit(day){const c=calCell(day);if(c&&!c.outside)insightCommitDay(day);}

function renderInsights(force=false){
  if(!insightState)return;
  if(!force&&!document.body.classList.contains('deep-mode')){insightState.dirty=true;return;}
  insightState.dirty=false;
  const pk=insightBaseKey(),pw=insightPlotWidth(document.getElementById('pace-plot'),520);
  if(force||insightState.paceKey!==pk||insightState.width.pace!==pw){renderPaceRace();insightState.paceKey=pk;}
  renderShareStream();
  renderActivityCalendar();
  renderHud();
}
/* ---- 今日 HUD：右下角玻璃浮窗。口径全部复用已有计算：
   token 来自 selectedDayModelTotals（跟随模型筛选），对比来自 renderPaceRace 的 insightState.race。
   localStorage 只存折叠状态与位置，不存任何用量数据。 */
var hudPrefs=(function(){let saved=null;try{saved=JSON.parse(localStorage.getItem('tk-hud-v1')||'null');}catch(e){}
  const ok=saved&&typeof saved==='object';
  return {c:ok&&typeof saved.c==='boolean'?saved.c:innerWidth<760,r:ok&&Number.isFinite(saved.r)?saved.r:20,b:ok&&Number.isFinite(saved.b)?saved.b:76};})();
function saveHudPrefs(){try{localStorage.setItem('tk-hud-v1',JSON.stringify({c:hudPrefs.c,r:Math.round(hudPrefs.r),b:Math.round(hudPrefs.b)}));}catch(e){}}
function placeHud(){
  const hud=document.getElementById('hud');if(!hud||hud.hidden)return;
  const maxR=Math.max(8,innerWidth-hud.offsetWidth-8),maxB=Math.max(8,innerHeight-hud.offsetHeight-8);
  hudPrefs.r=Math.min(Math.max(8,hudPrefs.r),maxR);hudPrefs.b=Math.min(Math.max(8,hudPrefs.b),maxB);
  hud.style.setProperty('--hud-r',hudPrefs.r+'px');hud.style.setProperty('--hud-b',hudPrefs.b+'px');
}
function setHudCollapsed(collapsed,persist=true){
  const hud=document.getElementById('hud');if(!hud)return;
  hudPrefs.c=!!collapsed;hud.classList.toggle('collapsed',hudPrefs.c);
  document.getElementById('hud-toggle').setAttribute('aria-expanded',hudPrefs.c?'false':'true');
  if(persist)saveHudPrefs();placeHud();
}
function renderHud(){
  const hud=document.getElementById('hud');if(!hud||!hudPrefs)return;
  const en=insightEn();
  hud.setAttribute('aria-label',en?'Today usage HUD':'今日用量浮窗');
  document.getElementById('hud-title').textContent=en?'Today':'今日';
  document.getElementById('hud-calls-k').textContent=en?'Calls':'调用';
  document.getElementById('hud-top-k').textContent=en?'Top model':'主力模型';
  document.getElementById('hud-grip').setAttribute('aria-label',en?'Move HUD (arrow keys nudge)':'拖动浮窗（方向键微调）');
  document.getElementById('hud-grip').title=en?'Drag to move':'拖动浮窗';
  const today=generatedDay(),until=DATA.range?.until,rows=insightRowsByDay();
  if(!today||(isoDayValid(until)&&today>until)||!(DATA.day||[]).length){hud.hidden=true;return;}
  const totals=selectedDayModelTotals(today),total=sumList(Object.values(totals));
  const row=rows[today],calls=insightSelected().reduce((sum,model)=>sum+(Number(row?.model_calls?.[model])||0),0);
  const hudCandidates=[];
  Object.entries(totals).forEach(([model,value])=>{
    if(value<=0)return;
    if(model==='other'){
      const {named,residual}=otherSubBreakdownForPeriod(today,'day',value,true);
      if(named.length){
        named.forEach(([name,subVal])=>{if(subVal>0)hudCandidates.push({key:'other',label:name,value:subVal});});
        return;
      }
      if(residual>0)hudCandidates.push({key:'other',label:pretty(model),value:residual});
      return;
    }
    hudCandidates.push({key:model,label:pretty(model),value});
  });
  hudCandidates.sort((a,b)=>b.value-a.value);
  const top=hudCandidates[0]||null;
  hud.hidden=false;
  animateNum(document.getElementById('hud-total'),total,600,human);
  document.getElementById('hud-mini').textContent=human(total);
  document.getElementById('hud-calls').textContent=row?fmt(calls):'—';
  const topEl=document.getElementById('hud-top'),dot=document.getElementById('hud-dot');
  topEl.textContent=top?top.label:'—';topEl.title=top?top.label:'';dot.style.background=top?modelColor(top.key):'var(--border-2)';
  const race=insightState.race,deltaEl=document.getElementById('hud-delta');
  const hudDelta=race?insightDeltaText(race.today.total,race.yesterday.atCutoff):null;
  if(hudDelta){deltaEl.dataset.lead=race.lead;deltaEl.textContent=hudDelta+(en?' vs yesterday, same time':' 较昨日同一时刻');}
  else{delete deltaEl.dataset.lead;deltaEl.textContent=race?insightAlmostNothing(en):'';}
  renderHudQuota(en);
  if(typeof renderHudCredits==='function')renderHudCredits(en);
  setHudCollapsed(hudPrefs.c,false);
}

/* ---- 额度燃尽预测（#41）：与 tokens quota 同一口径 ---- */
function quotaTimeLabel(iso,refIso){
  // Quota timestamps already carry the report-timezone offset; slicing the
  // ISO string keeps the HUD on the report timezone even for fixed-offset TZs.
  const match=/^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})/.exec(String(iso||''));
  if(!match)return '—';
  const [,year,month,day,hour,minute]=match;
  const ref=/^(\d{4})-(\d{2})-(\d{2})/.exec(String(refIso||''));
  const sameDay=!!ref&&ref[1]===year&&ref[2]===month&&ref[3]===day;
  return (sameDay?'':month+'-'+day+' ')+hour+':'+minute;
}
function quotaProjectionText(row,en,refIso){
  const projection=row.projection||{},status=projection.status;
  if(status==='expired')return en?'window reset; waiting for a new snapshot':'窗口已重置，等新快照';
  if(status==='hit'){
    if(row.pct!=null&&row.pct>=100)return en?'already at 100%':'已达 100%';
    return en?('out around '+quotaTimeLabel(projection.projected_at,refIso)):('约 '+quotaTimeLabel(projection.projected_at,refIso)+' 用完');
  }
  if(status==='safe')return en?'safe through reset':'重置前用不完';
  if(status==='flat')return en?'no usage in the last hour':'最近一小时没在用';
  if(status==='insufficient')return row.windowTooNew?(en?'window just started; not enough data':'窗口刚开始，数据不足'):(en?'not enough recent data':'数据不足');
  if(status==='past_floor')return en?('past the safe estimate around '+quotaTimeLabel(projection.projected_at,refIso)):('约 '+quotaTimeLabel(projection.projected_at,refIso)+' 超过历史安全用量');
  if(status==='beyond_estimate')return en?'past the estimate, no limit hit yet':'已超过历史估算，仍未撞线';
  return en?'no estimate yet':'暂无法估算';
}
/* 额度行过期自动隐藏条件（默认生效，与工具隐藏设置无关）：
 * 1. 页面显示"窗口已重置，等新快照"，即 projection.status === 'expired'（或 status === 'expired'）；
 * 2. 且最新快照时间 observed_at 早于参考"现在"（quota.generated_at，缺失或非法时回退 Date.now()）减去窗口长度 window_minutes：
 *    observedMs < nowMs - window_minutes * 60 * 1000。
 * 字段来源（见 src/tokens_cli/quota.py:dashboard_snapshot）：
 *   - quota.generated_at: 本次额度快照生成时间（ISO 8601）
 *   - window.projection.status / window.status: 'expired' 表示重置时间已过、尚无新快照
 *   - window.observed_at: 该窗口最新官方 rate_limits 快照的观测时间（ISO 8601）
 *   - window.window_minutes: 该额度窗口长度（分钟，例如 300=5h、10080=week）
 * 仅在字段合法且同时满足两项条件时自动隐藏；任一字段缺失或非法时保守显示。 */
function quotaReferenceMs(quota){
  const parsed=quota&&quota.generated_at?Date.parse(quota.generated_at):NaN;
  return Number.isFinite(parsed)?parsed:Date.now();
}
function isQuotaWindowStaleExpired(window,nowMs){
  if(!window||typeof window!=='object')return false;
  const expired=(window.projection&&window.projection.status==='expired')||window.status==='expired';
  if(!expired)return false;
  const minutes=Number(window.window_minutes);
  const observedMs=window.observed_at?Date.parse(window.observed_at):NaN;
  if(!Number.isFinite(nowMs)||!Number.isFinite(observedMs)||!Number.isFinite(minutes)||minutes<=0)return false;
  return observedMs<nowMs-minutes*60*1000;
}
function quotaHudRows(){
  const quota=DATA.quota;
  if(!quota||typeof quota!=='object')return [];
  const rows=[],nowMs=quotaReferenceMs(quota);
  if(!isSourceHidden('codex')){
    (Array.isArray(quota.codex)?quota.codex:[]).forEach(window=>{
      if(isQuotaWindowStaleExpired(window,nowMs))return;
      const name='Codex'+(window.limit&&window.limit!=='codex'?' '+window.limit:'')+(window.window?' '+window.window:'');
      rows.push({kind:'codex',name,badge:'官方',pct:window.used_percent,reset:window.resets_at,
        projection:window.projection,plan:window.plan,limit:window.limit,windowTooNew:false});
    });
  }
  const claude=quota.claude;
  if(!isSourceHidden('claude')&&claude&&typeof claude==='object'&&!isQuotaWindowStaleExpired(claude,nowMs)){
    rows.push({kind:'claude',name:'Claude 5h',badge:'估算',pct:claude.used_percent,
      reset:claude.window_end,projection:claude.projection,
      safe:claude.safe_windows,start:claude.window_start,end:claude.window_end,
      windowTooNew:!!claude.window_too_new});
  }
  return rows;
}
function renderHudQuota(en){
  const box=document.getElementById('hud-quota');if(!box)return;
  const rows=quotaHudRows();
  box.hidden=!rows.length;
  if(!rows.length){box.innerHTML='';return;}
  const ref=DATA.quota.generated_at;
  box.innerHTML=rows.map(row=>{
    const pct=row.pct==null?null:Math.max(0,Math.min(100,row.pct));
    const warn=(row.projection&&row.projection.status)==='hit';
    const badge=row.kind==='codex'?(en?'official':'官方'):(en?'estimate':'估算');
    const pctText=pct==null?'—':Math.round(pct)+'%';
    const reset=row.reset?((en?'reset ':'重置 ')+quotaTimeLabel(row.reset,ref)):'';
    const note=quotaProjectionText(row,en,ref);
    const tip=row.kind==='codex'
      ?(en?`Codex official rate_limits snapshot${row.plan?' ('+row.plan+')':''}; velocity uses the last hour.`
              :`Codex 官方 rate_limits 快照${row.plan?'（'+row.plan+'）':''}；速度按最近一小时计算。`)
      :(en?`Claude estimate: the capacity floor is the highest historical no-limit window (${row.safe||0} safe windows); velocity uses the last hour. Window ${quotaTimeLabel(row.start,ref)} → ${quotaTimeLabel(row.end,ref)}.`
              :`Claude 估算：容量下限取历史未撞限窗口中的最高值（${row.safe||0} 个安全窗口）；速度按最近一小时计算。窗口 ${quotaTimeLabel(row.start,ref)} → ${quotaTimeLabel(row.end,ref)}。`);
    return '<div class=hq-row data-kind="'+row.kind+'" data-warn="'+String(warn)+'" title="'+esc(tip)+'">'
      +'<div class=hq-top><span class=hq-name>'+esc(row.name)+'</span><span class=hq-badge>'+badge+'</span><span class=hq-pct>'+pctText+'</span></div>'
      +'<div class=hq-track><i style="width:'+(pct==null?0:pct).toFixed(1)+'%"></i></div>'
      +'<div class=hq-meta><span>'+esc(reset)+'</span><span class=hq-note>'+esc(note)+'</span></div>'
      +'</div>';
  }).join('');
}
function briefQuotaTip(en){
  const quota=DATA.quota;if(!quota||typeof quota!=='object')return null;
  const reference=quotaReferenceMs(quota);
  if(!Number.isFinite(reference))return null;
  const hits=[];
  if(!isSourceHidden('codex')){
    (Array.isArray(quota.codex)?quota.codex:[]).forEach(window=>{
      if(isQuotaWindowStaleExpired(window,reference))return;
      if(window.projection&&window.projection.status==='hit'&&window.projection.projected_at)
        hits.push({label:'Codex'+(window.window?' '+window.window:''),projected:window.projection.projected_at,reset:window.resets_at});
    });
  }
  if(!isSourceHidden('claude')&&quota.claude&&!isQuotaWindowStaleExpired(quota.claude,reference)&&quota.claude.projection&&quota.claude.projection.status==='hit'&&quota.claude.projection.projected_at)
    hits.push({label:'Claude 5h',projected:quota.claude.projection.projected_at,reset:quota.claude.window_end});
  for(const hit of hits){
    const projected=new Date(hit.projected).getTime(),reset=hit.reset?new Date(hit.reset).getTime():null;
    if(!Number.isFinite(projected)||projected<reference||projected-reference>2*3600*1000)continue;
    if(reset!==null&&!(projected<reset))continue;
    const out=quotaTimeLabel(hit.projected,quota.generated_at);
    const resetText=hit.reset?quotaTimeLabel(hit.reset,quota.generated_at):'—';
    return en
      ?`At the last hour's pace, ${hit.label} runs out around ${out} (resets ${resetText}).`
      :`按最近一小时的速度，${hit.label} 约 ${out} 用完（${resetText} 重置）。`;
  }
  return null;
}
(function initHud(){
  const hud=document.getElementById('hud'),grip=document.getElementById('hud-grip');if(!hud||!grip)return;
  document.getElementById('hud-toggle').addEventListener('click',()=>setHudCollapsed(!hudPrefs.c));
  hud.addEventListener('keydown',event=>{if(event.key==='Escape'&&!hudPrefs.c){event.stopPropagation();setHudCollapsed(true);document.getElementById('hud-toggle').focus();}});
  let drag=null;
  grip.addEventListener('pointerdown',event=>{if(event.button!==0)return;drag={x:event.clientX,y:event.clientY,r:hudPrefs.r,b:hudPrefs.b};grip.setPointerCapture(event.pointerId);hud.classList.add('dragging');event.preventDefault();});
  grip.addEventListener('pointermove',event=>{if(!drag)return;hudPrefs.r=drag.r-(event.clientX-drag.x);hudPrefs.b=drag.b-(event.clientY-drag.y);placeHud();});
  const end=()=>{if(!drag)return;drag=null;hud.classList.remove('dragging');saveHudPrefs();};
  grip.addEventListener('pointerup',end);grip.addEventListener('pointercancel',end);
  grip.addEventListener('keydown',event=>{const step=event.shiftKey?64:16,moves={ArrowLeft:[step,0],ArrowRight:[-step,0],ArrowUp:[0,step],ArrowDown:[0,-step]}[event.key];if(!moves)return;event.preventDefault();hudPrefs.r+=moves[0];hudPrefs.b+=moves[1];placeHud();saveHudPrefs();});
  let resizeT=0;addEventListener('resize',()=>{clearTimeout(resizeT);resizeT=setTimeout(placeHud,120);},{passive:true});
  /* 主 KPI 跟手柔光：只写 CSS 变量，样式由 CSS 决定 */
  const primary=document.querySelector('.kpi.is-primary');
  if(primary)primary.addEventListener('pointermove',event=>{const box=primary.getBoundingClientRect();primary.style.setProperty('--mx',Math.round(event.clientX-box.left)+'px');primary.style.setProperty('--my',Math.round(event.clientY-box.top)+'px');},{passive:true});
  /* 总览 KPI 或今日简报在视口内时 HUD 让位（信息重复）；都滚离后滑入 */
  const kpis=document.querySelector('.kpis');
  const brief=document.getElementById('section-brief');
  if('IntersectionObserver' in window){
    const visible=new Map();
    const apply=()=>{const away=[...visible.values()].some(Boolean);hud.classList.toggle('away',away);if(away){hud.setAttribute('inert','');hud.setAttribute('aria-hidden','true');}else{hud.removeAttribute('inert');hud.removeAttribute('aria-hidden');}};
    [kpis,brief].filter(Boolean).forEach(target=>{
      visible.set(target,false);
      new IntersectionObserver(entries=>{entries.forEach(entry=>visible.set(target,entry.isIntersecting));apply();},{threshold:0}).observe(target);
    });
  }
  try{renderHud();}catch(e){}
})();
(function(){
  const paceSvg=document.getElementById('pace-chart');
  if(paceSvg){
    paceSvg.addEventListener('pointermove',paceHover);
    paceSvg.addEventListener('pointerleave',()=>{insightHideTip('pace-tip');document.getElementById('pace-guide')?.setAttribute('visibility','hidden');});
  }
  const modes=document.getElementById('share-stream-modes');
  if(modes)modes.addEventListener('click',event=>{const button=event.target.closest('[data-stream-mode]');if(!button||button.dataset.streamMode===insightState.streamMode)return;insightState.streamMode=button.dataset.streamMode==='volume'?'volume':'share';streamHide();renderShareStream();});
  const ss=document.getElementById('share-stream-svg');
  if(ss){
    ss.addEventListener('pointermove',event=>{if(event.pointerType==='touch')return;const index=streamIndexAt(event);if(index!==null)streamShow(index,false);});
    ss.addEventListener('pointerleave',event=>{if(event.pointerType!=='touch'&&document.activeElement!==ss)streamHide();});
    ss.addEventListener('click',event=>{
      const index=streamIndexAt(event),stream=insightState.stream;if(index===null||!stream)return;
      /* 触控：第一次点按只预览，同一天再点一次才提交，避免滑动误触改范围。 */
      if(event.pointerType==='touch'&&insightState.streamArmed!==stream.days[index]){insightState.streamArmed=stream.days[index];streamShow(index,true);return;}
      insightState.streamArmed=null;insightCommitDay(stream.days[index]);
    });
    ss.addEventListener('pointerdown',event=>{if(event.pointerType!=='touch')insightState.streamArmed=null;});
    ss.addEventListener('focus',()=>{const stream=insightState.stream;if(!stream)return;const info=rangeInfo(),pref=info.since?stream.days.indexOf(info.until):-1;streamShow(insightState.streamIndex??(pref>=0?pref:stream.days.length-1),true);});
    ss.addEventListener('blur',()=>{streamHide();streamReadout(null);});
    ss.addEventListener('keydown',event=>{
      const stream=insightState.stream;if(!stream)return;const current=insightState.streamIndex??stream.days.length-1;
      const next={ArrowLeft:current-1,ArrowRight:current+1,Home:0,End:stream.days.length-1,PageUp:current-7,PageDown:current+7}[event.key];
      if(next!==undefined){event.preventDefault();streamShow(next,true);return;}
      if(event.key==='Enter'||event.key===' '){event.preventDefault();insightCommitDay(stream.days[current]);return;}
      if(event.key==='Escape'){streamHide();}
    });
  }
  const cal=document.getElementById('activity-svg');
  if(cal){
    cal.addEventListener('pointermove',event=>{if(event.pointerType==='touch')return;const target=event.target.closest?.('rect[data-day]');if(target)calShow(target.dataset.day,false);});
    cal.addEventListener('pointerleave',event=>{if(event.pointerType!=='touch'&&document.activeElement!==cal)insightHideTip('activity-tip');});
    cal.addEventListener('click',event=>{
      const target=event.target.closest?.('rect[data-day]');if(!target)return;const day=target.dataset.day;
      if(event.pointerType==='touch'&&insightState.calArmed!==day){insightState.calArmed=day;calShow(day,true);return;}
      insightState.calArmed=null;calShow(day,true);calCommit(day);
    });
    cal.addEventListener('focus',()=>{if(insightState.calDay)calShow(insightState.calDay,true);});
    cal.addEventListener('blur',()=>{insightHideTip('activity-tip');const info=rangeInfo();calReadout(info.since&&info.since===info.until?calCell(info.since):null);});
    cal.addEventListener('keydown',event=>{
      const data=insightState.cal;if(!data)return;const current=insightState.calDay||data.end;
      const delta={ArrowUp:-1,ArrowDown:1,ArrowLeft:-7,ArrowRight:7}[event.key];
      if(delta!==undefined){event.preventDefault();let next=addISODays(current,delta);if(next<data.start)next=data.start;if(next>data.end)next=data.end;calShow(next,true);return;}
      if(event.key==='Home'||event.key==='End'){event.preventDefault();calShow(event.key==='Home'?data.start:data.end,true);return;}
      if(event.key==='Enter'||event.key===' '){event.preventDefault();calCommit(current);return;}
      if(event.key==='Escape')insightHideTip('activity-tip');
    });
  }
  const stats=document.getElementById('activity-stats');
  if(stats)stats.addEventListener('click',event=>{const button=event.target.closest('button[data-day]');if(button)insightCommitDay(button.dataset.day);});
  let resizeTimer=0;
  addEventListener('resize',()=>{clearTimeout(resizeTimer);resizeTimer=setTimeout(()=>{
    const widths={pace:insightPlotWidth(document.getElementById('pace-plot'),0),stream:insightPlotWidth(document.getElementById('share-stream-plot'),0),cal:insightPlotWidth(document.getElementById('activity-cal'),0)};
    if(insightState.race&&widths.pace&&widths.pace!==insightState.width.pace)drawPaceChart(insightState.race);
    if(insightState.stream&&widths.stream&&widths.stream!==insightState.width.stream){streamHide();drawShareStream(insightState.stream);}
    if(insightState.cal&&widths.cal&&widths.cal!==insightState.width.cal)drawActivityCalendar(insightState.cal,rangeInfo());
  },140);},{passive:true});
})();

function renderCoreViews(){renderRangeUI();renderKPI();renderBrief();renderBar();renderPeakProfile();renderTrendLegend();renderAttribution();renderDonut();renderOtherModelSummary();renderTable();renderDailyModels();renderTop();renderStatusPulse();renderViewCapsule();renderRequestModels();renderRouteMap();renderInsights();renderHiddenSourcesPill();syncAllToolsBadges();syncCsvExportTitles();}
function renderTimeViews(){renderProbe();renderRhythm();renderBlock();}
function renderModelViews(){markLazyDirty();markStaticLazyDirty();}
function renderDataViews(){withRenderRangeScope(()=>{renderTaskCost();renderCoreViews();renderTimeViews();renderModelViews();renderProvenance();renderFooter();renderDataTrail();applySignalLens();syncViewURL();if(typeof window.__bentoOnRender==='function')window.__bentoOnRender();});}
function renderLanguageViews(){if(typeof window.__bentoOnLanguage==='function')window.__bentoOnLanguage();
  withRenderRangeScope(()=>{
  renderSnapshotMeta();
  renderSourceToggles();
  renderHiddenSourcesPill();
  renderCaliberNotes();
  renderFilters();
  preserveTableRows=true;
  try{renderDataViews();}finally{preserveTableRows=false;}
  syncExactness();
  renderBrief();renderDigToggles();
  renderSignalDock();
  renderDominantShift();
  renderDelta();
  renderBudget();
  renderCredits();
  renderSubscriptions();
  syncAllToolsBadges();
  syncCsvExportTitles();
  const blockNow=document.getElementById('block-now');
  if(blockNow)blockNow.textContent=dashboardLanguage==='en'?'Fixed window · six hourly buckets ending at generation time; not filtered by the date range':'固定窗口 · 生成时刻往前 6 个小时桶；不受日期范围筛选';
  const achScope=document.getElementById('ach-scope');
  if(achScope)achScope.textContent=dashboardLanguage==='en'?'Full report · history and achievements use the complete report, not the date range':'全报告 · 历史与成就按完整报告统计，不受日期范围筛选';
  Object.keys(LAZY_RENDERERS).forEach(name=>{
    if(lazyState[name]?.rendered||lazyState[name]?.visible)renderLazy(name,true);
  });
  if(document.getElementById('ach-modal')?.classList.contains('open')){
    achievementEarnedRendered=0;
    renderAchievements(document.getElementById('ach-search').value);
    if(achievementSelected)achievementDetail(achievementSelected);
  }
  if(rp.sid)renderReplaySeries();
  if(_almanac&&document.getElementById('almanac-modal')?.classList.contains('open'))renderCapsuleStory();
  });
}
function render(){renderDataViews();}


document.getElementById('tabs').addEventListener('click',e=>{
  const b=e.target.closest('button'); if(!b) return;
  setGran(b.dataset.gran);
});
function setGran(g){
  if(!['day','week','month'].includes(g)||g===state.gran)return;
  clearScrub();resetInterval();peakState.period=null;state.gran=g;state.focusPeriod=null;if(signalState.pinnedSignal?.type==='period')signalState.pinnedSignal=null;if(signalState.peek?.type==='period')signalState.peek=null;trailState.step='scope';trailState.reached=0;trailState.model=null;trailState.branch=null;trailState.destination=null;invalidateDerived();reconcileSignalState();renderDataViews();announceViewChange('统计粒度已切换为 '+({day:'按日',week:'按周',month:'按月'}[g]),['section-trend','section-overview']);
}

function renderSnapshotMeta(){
  const en=dashboardLanguage==='en';
  document.getElementById('meta').textContent =
    (en?'Generated at ':'生成于 ')+DATA.generated+' · '+(en?'Time zone ':'时区 ')+(reportTimeZone()||'system local time')+' · '+(DATA.range.since||(en?'start':'起始'))+' ~ '+(DATA.range.until||(en?'present':'至今'));
  const detail=document.getElementById('snapshot-detail');
  if(detail)detail.textContent =
    (en?'Generated day ':'生成日 ')+(generatedDay()||(en?'unknown':'未知'))+' ('+(isoDayValid(DATA.calendar_day)?(en?'top-level calendar_day':'顶层 calendar_day'):(en?'generated-date fallback':'generated 日期回退'))+')'+(DATA.anonymized?(en?' · anonymized export (identifiers replaced)':' · 脱敏导出（标识已替换）'):'')+(DATA.range.latest_backend?(en?' · Latest recorded backend in report range: ':' · 报告范围最近记录后端：')+(DATA.range.latest_backend_folded?(en?'other models (folded into Other)':'其他模型（归入 Other）'):DATA.range.latest_backend):'');
  const sourceNames=DATA.source_labels||{claude:'Claude Code',codex:'Codex',gemini:'Gemini CLI',opencode:'OpenCode',antigravity:'Antigravity'};
  const coverage=(Array.isArray(DATA.source)?DATA.source:[]).map(source=>{
    const label=sourceNames[source]||source;
    if(source==='claude')return en?`${label} (includes Claude App Code using the same local logs; counted once)`:`${label}（含复用同一本地日志的 Claude App Code，仅计一次）`;
    return label;
  });
  document.getElementById('source-coverage').textContent=(coverage.length?(en?'Configured local sources: ':'已启用本地来源：')+coverage.join(' / '):(en?'No local source selected':'未选择本地来源'));
  const boundary=document.getElementById('source-boundary');
  if(boundary)boundary.textContent=en?'Claude chat / Cowork: not connected, tokens unknown. Other devices and cloud sessions are not verified; not an account-wide total.':'Claude 普通聊天 / Cowork：未接入，Token 未知。其他设备及云端会话覆盖未验证；非账号全量。';
  const observed=DATA.provenance?.sources||{};
  const sourceState=source=>(en?{read:'read',empty:'no records in snapshot'}:{read:'已读取',empty:'快照内未读到记录'})[observed[source]?.records>0?'read':'empty'];
  document.getElementById('source-txt').textContent=(en?'Snapshot sources: ':'快照来源：')+(DATA.source.map(source=>(sourceNames[source]||source)+' · '+sourceState(source)).join(' / ')||(en?'none':'无'));
  document.getElementById('source-pill').title=DATA.anonymized?(en?'Project paths, session identifiers, and natural-language titles were replaced; exact dates, tokens, models, and turn sequences remain.':'项目路径、会话标识与自然语言标题已替换；精确日期、Token、模型与逐轮序列仍保留。'):'';
}
renderSnapshotMeta();

/* 主题：暗色 / 柔和浅色 / 跟随系统 三态，localStorage 记忆，首次默认暗色（Spec 1.1） */
const THEME_ICONS={
  dark:'<path d="M13 10.2A5.5 5.5 0 0 1 5.8 3a5.5 5.5 0 1 0 7.2 7.2Z"/>',
  light:'<circle cx="8" cy="8" r="3"/><path d="M8 1.5v1.6M8 12.9v1.6M1.5 8h1.6M12.9 8h1.6M3.4 3.4l1.1 1.1M11.5 11.5l1.1 1.1M12.6 3.4l-1.1 1.1M4.5 11.5l-1.1 1.1"/>',
  auto:'<circle cx="8" cy="8" r="5.5"/><path d="M8 2.5a5.5 5.5 0 0 1 0 11Z" fill="currentColor" stroke="none"/>'
};
function syncThemeButtonLabel(){
  const t=currentTheme(),b=document.getElementById('theme-btn');if(!b)return;
  const en=dashboardLanguage==='en';
  const labels=en?{dark:'Dark',light:'Soft Light',auto:'System'}:{dark:'暗色',light:'柔和浅色',auto:'跟随系统'};
  const lbl=labels[t]||labels.dark;
  const icon=document.getElementById('theme-icon'),text=document.getElementById('theme-label');
  if(icon)icon.innerHTML=THEME_ICONS[t]||THEME_ICONS.dark;
  if(text)text.textContent=lbl;
  else b.textContent=lbl;
  b.title=en?'Theme: '+lbl+' (click to switch)':'主题：'+lbl+'（点击切换）';
  b.setAttribute('aria-label',en?'Switch theme ('+lbl+')':'切换主题（当前：'+lbl+'）');
}
function applyTheme(t,persist=true){
  if(t==='light'||t==='dark') document.documentElement.setAttribute('data-theme',t);
  else document.documentElement.removeAttribute('data-theme');
  syncThemeButtonLabel();
  if(persist)try{localStorage.setItem('tk-theme',t);}catch(e){}
  refreshThemeVisuals();
  if(typeof window.__bentoRefreshTheme==='function')window.__bentoRefreshTheme();
  if(typeof restoringView!=='undefined')syncViewURL();
}
const refreshAutoTheme=()=>{if(currentTheme()==='auto'){refreshThemeVisuals();if(typeof window.__bentoRefreshTheme==='function')window.__bentoRefreshTheme();}};
if(themeMedia.addEventListener)themeMedia.addEventListener('change',refreshAutoTheme);
else if(themeMedia.addListener)themeMedia.addListener(refreshAutoTheme);
document.getElementById('theme-btn').addEventListener('click',()=>{
  const order=['dark','light','auto'], cur=currentTheme();
  applyTheme(order[(order.indexOf(cur)+1)%order.length]);
});
function defaultMotion(){if(window.matchMedia('(prefers-reduced-motion: reduce)').matches)return 'off';if(window.matchMedia('(pointer: coarse)').matches||innerWidth<760)return 'low';const mem=navigator.deviceMemory||8,cores=navigator.hardwareConcurrency||8;return mem<=4||cores<=4?'low':'full';}
function applyMotion(choice,persist=true){
  if(!['auto','full','low','off'].includes(choice))choice='auto';
  const reduce=window.matchMedia('(prefers-reduced-motion: reduce)').matches,effective=reduce?'off':choice==='auto'?defaultMotion():choice;
  document.documentElement.setAttribute('data-motion',effective);
  const sel=document.getElementById('motion-select');
  if(sel){sel.value=reduce?'off':choice;sel.disabled=reduce;}
  const note=document.getElementById('motion-system-note');
  if(note){note.hidden=!reduce;if(reduce)note.textContent=dashboardLanguage==='en'?'System reduced-motion preference is active; animations are off.':'系统已开启减弱动效，当前自动关闭动画。';}
  if(persist)try{localStorage.setItem('tk-motion',choice);}catch(e){}
  window.dispatchEvent(new CustomEvent('tk-motion-change',{detail:{choice,effective}}));
}
document.getElementById('motion-select').addEventListener('change',e=>applyMotion(e.target.value));
let motionChoice='auto';try{motionChoice=localStorage.getItem('tk-motion')||'auto';}catch(e){}applyMotion(motionChoice,false);
const motionMedia=window.matchMedia('(prefers-reduced-motion: reduce)');if(motionMedia.addEventListener)motionMedia.addEventListener('change',()=>applyMotion(document.getElementById('motion-select').value,false));
let motionResizeT=0;addEventListener('resize',()=>{if(document.getElementById('motion-select').value!=='auto')return;clearTimeout(motionResizeT);motionResizeT=setTimeout(()=>applyMotion('auto',false),120);},{passive:true});
// 初始主题：URL ?t=auto|light|dark 优先，否则 localStorage，否则默认暗色（auto 才跟随系统）
(function(){
  const q=(new URLSearchParams(location.search).get('t')||'').toLowerCase();
  let saved='dark';try{saved=localStorage.getItem('tk-theme')||'dark';}catch(e){}
  applyTheme(['auto','light','dark'].includes(q)?q:saved,false);
})();

function markdownCell(value){return String(value).replace(/\\/g,'\\\\').replace(/\|/g,'\\|').replace(/[\r\n]+/g,' ');}
function copyExactValue(label,value){return copyText(String(value)).then(ok=>toast(ok?'已复制 '+label+'：'+fmt(value):'复制失败'));}
function downloadBlob(content,type,filename){const url=URL.createObjectURL(new Blob([content],{type})),a=document.createElement('a');a.href=url;a.download=filename;a.click();setTimeout(()=>URL.revokeObjectURL(url),0);}
/* 共享 CSV 单元格转义：防公式前缀（含前导空白/控制字符/Unicode 空白如 NBSP、U+FEFF 后的 = + - @，前置单引号），再标准双引号转义（逗号/引号/CR/LF） */
function csvCell(value){
  let s=String(value===null||value===undefined?'':value).replace(/\u0000/g,'');
  if(/^[ \t\r\n\u0000-\u001f\u007f\u00a0\u1680\u2000-\u200f\u2028-\u202f\u205f\u3000\ufeff]*[=+\-@]/.test(s))s="'"+s;
  return /["\r\n,]/.test(s)?'"'+s.replace(/"/g,'""')+'"':s;
}

const modalState=new WeakMap();
function modalFocusables(modal){return [...modal.querySelectorAll('button,input,select,textarea,a[href],[tabindex]:not([tabindex="-1"])')].filter(x=>!x.disabled&&x.getClientRects().length);}
function showModal(modal,returnFocus){
  modalState.set(modal,{returnFocus:returnFocus||document.activeElement});
  modal.classList.add('open');
  modal.setAttribute('aria-hidden','false');
  document.body.classList.add('modal-open');
}
function openModal(modal,initialFocus,returnFocus){
  showModal(modal,returnFocus);
  setTimeout(()=>{const target=initialFocus||modalFocusables(modal)[0];if(target)target.focus();},0);}
function closeModal(modal){modal.classList.remove('open');modal.setAttribute('aria-hidden','true');if(!document.querySelector('.share-modal.open,.almanac-modal.open,.ach-modal.open,.help-modal.open,.modal.open'))document.body.classList.remove('modal-open');const state=modalState.get(modal);modalState.delete(modal);if(state?.returnFocus&&document.contains(state.returnFocus))state.returnFocus.focus();}
function trapModalFocus(e,modal){if(e.key!=='Tab'||!modal.classList.contains('open'))return;const items=modalFocusables(modal);if(!items.length){e.preventDefault();return;}const first=items[0],last=items[items.length-1];if(e.shiftKey&&document.activeElement===first){e.preventDefault();last.focus();}else if(!e.shiftKey&&document.activeElement===last){e.preventDefault();first.focus();}}
function activeModal(){return document.querySelector('.share-modal.open,.almanac-modal.open,.ach-modal.open,.help-modal.open,.modal.open');}

function usageCSVCount(value){
  if(typeof value==='bigint')return value.toString();
  if(typeof value!=='number'||!Number.isFinite(value)||value<0)return '';
  return Number.isSafeInteger(value)?String(value):'not_exact:'+String(value);
}
function exportDailyCSV(){
  const rows=(typeof rawDailyModelRowsForExport==='function')?rawDailyModelRowsForExport():dailyModelRows(),showThoughts=rows.some(row=>row.components.parts&&row.components.parts[4]>0n);
  const indexes=[0,1,2,3,...(showThoughts?[4]:[])];
  const head=['date','model','total_tokens','recorded_calls',...indexes.map(i=>DAILY_COST_PARTS[i]),'component_coverage','token_precision','call_precision','scope'];
  const body=rows.map(row=>[row.day,pretty(row.model),usageCSVCount(row.tokens),usageCSVCount(row.calls),...indexes.map(i=>row.components.parts?row.components.parts[i].toString():''),row.components.status,Number.isSafeInteger(row.tokens)?'exact':'unverified',Number.isSafeInteger(row.calls)?'exact':'unverified',rangeLabel()]);
  downloadBlob('﻿'+[head,...body].map(row=>row.map(csvCell).join(',')).join('\n'),'text/csv;charset=utf-8','tokens-daily-models.csv');
}
document.getElementById('daily-csv-btn').addEventListener('click',exportDailyCSV);
document.getElementById('glm-compare-btn').addEventListener('click',()=>{
  const models=GLM_SEATS.map(seat=>seat.model).filter(model=>effectiveModels().includes(model));
  if(!models.length)return;
  setModels(models,dashboardLanguage==='en'?'Selected recorded GLM identities':'已选择已记录 GLM 身份');
});
function exportPeriodColumns(rows,cols,useRaw=false){
  const out=[];
  const english=typeof dashboardLanguage!=='undefined'&&dashboardLanguage==='en';
  const getSubs=useRaw&&typeof rawAllOtherSubModels==='function'?rawAllOtherSubModels:(typeof allOtherSubModels==='function'?allOtherSubModels:null);
  const getBreakdown=useRaw&&typeof rawOtherSubBreakdownForPeriod==='function'?rawOtherSubBreakdownForPeriod:(typeof otherSubBreakdownForPeriod==='function'?otherSubBreakdownForPeriod:null);
  const getSources=useRaw&&typeof rawOtherModelSources==='function'?rawOtherModelSources:(typeof otherModelSources==='function'?otherModelSources:null);
  const hasOtherHelper=!!(getSubs&&getBreakdown&&getSources);
  cols.forEach(m=>{
    if(m==='other'&&hasOtherHelper){
      const subs=getSubs().filter(name=>!state.otherModels||state.otherModels.has(name));
      if(subs.length){
        const hasResidual=rows.some(r=>r.models.other&&getBreakdown(r.period,state.gran,r.models.other,true).residual>0);
        subs.forEach(sub=>{
          const srcs=getSources(sub);
          const label=sub+(srcs.length?' ('+srcs.join(', ')+')':'');
          out.push({label,valueOf:r=>{
            if(!r.models.other)return 0;
            const b=getBreakdown(r.period,state.gran,r.models.other,true);
            const hit=b.named.find(([n])=>n===sub);
            return hit?hit[1]:0;
          }});
        });
        if(hasResidual){
          out.push({label:english?'Unidentified remainder':'未识别的剩余量',valueOf:r=>{
            if(!r.models.other)return 0;
            return getBreakdown(r.period,state.gran,r.models.other,true).residual;
          }});
        }
        return;
      }
    }
    out.push({label:pretty(m),valueOf:r=>r.models[m]||0});
  });
  return out;
}
// CSV 导出（始终包含全部工具数据，不受"显示的工具"隐藏影响）
function exportCSV(){
  const rows=(typeof rawSelectedRowsForExport==='function')?rawSelectedRowsForExport():selectedRows(), cols=DATA.models.filter(m=>state.models.has(m));
  const expCols=exportPeriodColumns(rows,cols,true);
  const head=['period','total_tokens',...expCols.map(c=>c.label),'calls'];
  const body=rows.map(r=>[r.period,usageCSVCount(r.total),...expCols.map(c=>usageCSVCount(c.valueOf(r))),usageCSVCount(r.calls)]);
  const csv=[head,...body].map(r=>r.map(csvCell).join(',')).join('\n');
  downloadBlob('﻿'+csv,'text/csv;charset=utf-8','tokens-'+state.gran+'.csv');
}
document.getElementById('csv-btn').addEventListener('click', exportCSV);
function exportMarkdown(){
  const rows=selectedRows(), cols=(typeof effectiveModels==='function'?effectiveModels():DATA.models).filter(m=>state.models.has(m));
  const expCols=exportPeriodColumns(rows,cols,false);
  const english=dashboardLanguage==='en';
  const labels=english?{day:'Date',week:'Week (start)',month:'Month'}:LABEL;
  const head=[labels[state.gran],english?'Total tokens':'总 token',...expCols.map(c=>c.label),english?'Calls':'调用'];
  const body=rows.map(r=>[r.period,fmt(r.total),...expCols.map(c=>fmt(c.valueOf(r))),fmt(r.calls)]);
  const line=a=>'| '+a.map(markdownCell).join(' | ')+' |';
  const md=[english?'# Token usage report':'# Token 用量报告','',line(head),line(head.map((_,i)=>i?'---:':'---')),...body.map(line),'',english?'> Generated locally on '+markdownCell(DATA.generated)+'; no data was uploaded.':'> 本地生成于 '+markdownCell(DATA.generated)+'，未上传任何数据。'].join('\n');
  downloadBlob(md,'text/markdown;charset=utf-8','tokens-'+state.gran+'.md');toast('Markdown 报告已生成');
}
document.getElementById('md-btn').addEventListener('click',exportMarkdown);
function openHelp(){const modal=document.getElementById('help-modal');openModal(modal,document.getElementById('help-close'));}
function closeHelp(){closeModal(document.getElementById('help-modal'));}
document.getElementById('help-close').addEventListener('click',closeHelp);document.getElementById('help-modal').addEventListener('click',e=>{if(e.target.id==='help-modal')closeHelp();});document.getElementById('help-modal').addEventListener('keydown',e=>trapModalFocus(e,e.currentTarget));
// 键盘：1/2/3 切粒度，T 切主题，E 导出 CSV，I 打开寻迹，? 查看帮助
function globalShortcutBlocked(event){return event.defaultPrevented||editableTarget(event.target)||!!activeModal()||document.getElementById('scrim').classList.contains('open');}
document.addEventListener('keydown',e=>{
  if(globalShortcutBlocked(e))return;
  if(e.key==='i'||e.key==='I'){e.preventDefault();openDataTrail(e.target);}
  else if(e.key==='1') setGran('day');
  else if(e.key==='2') setGran('week');
  else if(e.key==='3') setGran('month');
  else if(e.key==='t'||e.key==='T'){ const o=['auto','light','dark'],c=currentTheme(); applyTheme(o[(o.indexOf(c)+1)%3]); }
  else if(e.key==='e'||e.key==='E') exportCSV();
  else if(e.key==='?') openHelp();
});

document.addEventListener('keydown',e=>{
  if(e.key==='Alt'&&!signalState.exactHeld){signalState.exactHeld=true;syncExactness();renderSignalDock();}
  if((e.key==='c'||e.key==='C')&&!e.repeat&&!globalShortcutBlocked(e)){e.preventDefault();setCompareHeld(true);}
});
document.addEventListener('keyup',e=>{if(e.key==='Alt'){signalState.exactHeld=false;syncExactness();renderSignalDock();}if(e.key==='c'||e.key==='C')setCompareHeld(false);});
function clearHeldSignals(){if(signalState.exactHeld){signalState.exactHeld=false;syncExactness();}if(signalState.compareHeld)setCompareHeld(false);}
window.addEventListener('blur',()=>{clearHeldSignals();clearScrub('预览已清除');});document.addEventListener('visibilitychange',()=>{if(document.hidden){clearHeldSignals();clearScrub('预览已清除');}});

/* ---- 趣味 / 意想不到的交互 ---- */
function toast(msg, ms=2600){
  let t=document.getElementById('toast');
  if(!t){t=document.createElement('div');t.id='toast';t.setAttribute('role','status');t.setAttribute('aria-live','polite');t.setAttribute('aria-atomic','true');document.body.appendChild(t);}
  t.textContent=msg;t.classList.add('show');clearTimeout(t._t);
  t._t=setTimeout(()=>t.classList.remove('show'),ms);
}
function confetti(){
  if(motionDisabled())return;
  const cs=effectiveTheme()==='dark'?['#0A84FF','#5E5CE6','#64D2FF','#BF5AF2','#FF9F0A','#30D158']:['#5b8def','#a78bfa','#f472b6','#14b8a6','#f59e0b','#7aa2f7'];
  for(let i=0;i<90;i++){
    const d=document.createElement('div');d.className='confetti';
    d.style.left=(Math.random()*100)+'vw';d.style.background=cs[i%cs.length];
    d.style.animationDelay=(Math.random()*.5)+'s';d.style.animationDuration=(1.6+Math.random()*1)+'s';
    document.body.appendChild(d);setTimeout(()=>d.remove(),2700);
  }
}
// Konami ↑↑↓↓←→←→BA
(function(){
  const SEQ=['ArrowUp','ArrowUp','ArrowDown','ArrowDown','ArrowLeft','ArrowRight','ArrowLeft','ArrowRight','b','a'];
  let i=0;
  document.addEventListener('keydown',e=>{
    const k=e.key.length===1?e.key.toLowerCase():e.key;
    if(k===SEQ[i]){i++;if(i===SEQ.length){i=0;confetti();toast('🎉 Konami 触发！真·肝帝已觉醒');}}
    else i=(k===SEQ[0])?1:0;
  });
})();
// 点 Logo：随机吐槽/夸奖
document.getElementById('logo').addEventListener('click',()=>{
  const lg=document.getElementById('logo');lg.classList.remove('spin');void lg.offsetWidth;lg.classList.add('spin');
  const h=DATA.hourly||[],pi=peakHourOf(h);
  const top=(DATA.top_cwds&&DATA.top_cwds[0])?DATA.top_cwds[0][0]:'—';
  const calls=sumBy(DATA.day||[],'calls');
  const F=[
    '缓存读取量为 '+human(DATA.cache_read||0)+' token，代表复用体量而非已确认费用',
    '峰值在 '+(pi>=0?String(pi).padStart(2,'0')+':00':'?')+'，夜猫子实锤',
    human(lastTotal)+' token ≈ '+fmt(Math.max(0,Math.round(lastTotal/27000)))+' 篇毕业论文',
    '最肝的项目：'+top,
    '别肝了，站起来活动活动 🧘',
    '已累计 '+fmt(calls)+' 次调用，键盘冒烟了',
    '今日份的算力已燃烧 ✨'
  ];
  toast(F[Math.floor(Math.random()*F.length)]);
});
// Hero 总量保留稳定的紧凑表达；精确值通过复制按钮与 Exactness Key 暴露
document.getElementById('k-total-copy').addEventListener('click',e=>{e.stopPropagation();copyExactValue('总 Token',lastTotal);});

// Hero 跟手光斑
(function(){
  const el=document.querySelector('.kpi.is-primary');
  if(!el)return;
  el.addEventListener('mousemove',e=>{const r=el.getBoundingClientRect();el.style.setProperty('--mx',(e.clientX-r.left)+'px');el.style.setProperty('--my',(e.clientY-r.top)+'px');});
})();
/* ---- 模块开关（附加功能可勾选 + 记忆）---- */
const MODS_KEY='tk-mods', MOD_DEFAULT={cost:true,block:true,rhythm:true,modes:true,provenance:true,project:true,reuse:true,flow:true,value:true,tasks:true,almanac:true,badges:true,top:true};
function loadMods(){ try{ const m=Object.assign({},JSON.parse(localStorage.getItem(MODS_KEY)||'{}'));let legacy;if(Object.prototype.hasOwnProperty.call(m,'orbit'))legacy=m.orbit;else if(Object.prototype.hasOwnProperty.call(m,'city'))legacy=m.city;if(!Object.prototype.hasOwnProperty.call(m,'flow')&&legacy!==undefined)m.flow=legacy;delete m.orbit;delete m.city;localStorage.setItem(MODS_KEY,JSON.stringify(m));return m; }catch(e){ return {}; } }
function applyMods(){
  const m=Object.assign({},MOD_DEFAULT,loadMods());
  document.querySelectorAll('[data-module]').forEach(el=>{const hidden=m[el.dataset.module]===false;el.style.display=hidden?'none':'';if(!hidden&&el.dataset.lazy&&typeof lazyState!=='undefined'){const name=el.dataset.lazy;lazyState[name]=Object.assign({},lazyState[name],{dirty:true});if(lazyState[name].visible||!('IntersectionObserver'in window))renderLazy(name,true);}});
  document.querySelectorAll('[data-sw]').forEach(sw=>{
    const on=m[sw.dataset.sw]!==false; sw.classList.toggle('on',on);
    const cb=document.querySelector('input[data-mod="'+sw.dataset.sw+'"]'); if(cb) cb.checked=on;
  });
}
document.getElementById('mods-btn').addEventListener('click',e=>{e.stopPropagation();const pop=document.getElementById('mods-pop'),open=!pop.classList.contains('open');pop.classList.toggle('open',open);e.currentTarget.setAttribute('aria-expanded',String(open));if(open){const adv=document.getElementById('mods-advanced');if(adv&&document.body.classList.contains('deep-mode'))adv.open=true;setTimeout(()=>pop.querySelector('button,input,select')?.focus(),0);}});
document.addEventListener('click',e=>{if(!e.target.closest('#mods-pop')&&!e.target.closest('#mods-btn')){document.getElementById('mods-pop').classList.remove('open');document.getElementById('mods-btn').setAttribute('aria-expanded','false');}});
document.querySelectorAll('#mods-pop input[data-mod]').forEach(cb=>{
  cb.addEventListener('change',()=>{const k=cb.dataset.mod,m=Object.assign({},MOD_DEFAULT,loadMods());m[k]=cb.checked;try{localStorage.setItem(MODS_KEY,JSON.stringify(m));}catch(e){}applyMods();});
});

/* ---- 显示的工具 UI 控制（⚙ 弹层 + 页头已隐藏标签 + 含全部工具标记） ---- */
function renderSourceToggles(){
  const sec=document.getElementById('sources-section'),list=document.getElementById('sources-list');
  if(!sec||!list)return;
  const activeEl=document.activeElement;
  const activeSource=(activeEl&&list.contains(activeEl)&&activeEl.dataset)?activeEl.dataset.source:null;
  const en=dashboardLanguage==='en';
  const heading=document.getElementById('sources-heading');
  if(heading)heading.textContent=en?'Visible Tools':'显示的工具';
  const avail=availableSources();
  if(!avail.length){sec.hidden=true;list.innerHTML='';return;}
  sec.hidden=false;
  const hidden=effectiveHiddenSources(),visibleCount=avail.length-hidden.size;
  const lockTip=en?'Keep at least one tool visible':'至少保留一个工具';
  list.innerHTML=avail.map(src=>{
    const on=!hidden.has(src),locked=on&&visibleCount<=1;
    const label=sourceDisplayName(src);
    return '<div class="mrow'+(locked?' is-locked':'')+'"'+(locked?' title="'+esc(lockTip)+'"':'')+'>'
      +'<label><input type="checkbox" data-source="'+esc(src)+'"'+(on?' checked':'')+(locked?' disabled':'')+'>'
      +'<span>'+esc(label)+'</span>'
      +'<span class="switch'+(on?' on':'')+'" aria-hidden="true" data-src-sw="'+esc(src)+'"></span></label></div>';
  }).join('');
  list.querySelectorAll('input[data-source]').forEach(cb=>{
    cb.addEventListener('change',()=>setSourceHidden(cb.dataset.source,!cb.checked));
  });
  if(activeSource&&document.getElementById('mods-pop')?.classList.contains('open')){
    const restored=list.querySelector('input[data-source="'+CSS.escape(activeSource)+'"]');
    if(restored&&!restored.disabled)restored.focus({preventScroll:true});
    else list.querySelector('input[data-source]:not(:disabled)')?.focus({preventScroll:true});
  }
}
function renderHiddenSourcesPill(){
  const pill=document.getElementById('hidden-sources-pill');
  if(!pill)return;
  const en=dashboardLanguage==='en';
  const tip=en?'Click to show all tools':'点击恢复显示全部工具';
  pill.title=tip;
  const hidden=[...effectiveHiddenSources()];
  if(!hidden.length){pill.hidden=true;pill.textContent='';pill.removeAttribute('aria-label');return;}
  const names=hidden.map(sourceDisplayName).join(en?', ':'、');
  const text=(en?'Hidden: ':'已隐藏：')+names;
  pill.hidden=false;
  pill.textContent=text;
  pill.setAttribute('aria-label',text+(en?' — ':'，')+tip);
}
function syncAllToolsBadges(){
  const show=hasHiddenSources(),en=dashboardLanguage==='en';
  const label=en?'All tools':'含全部工具';
  const tip=en?'Aggregated across all tools at generation time; not filtered by hidden tools':'此区块在生成时按全部工具汇总，不受“显示的工具”隐藏影响';
  document.querySelectorAll('[data-all-tools-badge]').forEach(el=>{
    if(el.dataset.allToolsBadge==='value'){
      const mixed=show&&typeof valueComparisonHasMixedSourceModel==='function'&&valueComparisonHasMixedSourceModel();
      el.hidden=!mixed;
    }else{
      el.hidden=!show;
    }
    el.textContent=label;
    el.title=tip;
  });
}
function syncCsvExportTitles(){
  const en=dashboardLanguage==='en';
  const csv=document.getElementById('csv-btn');
  if(csv)csv.title=en?'Download current details as CSV (always includes all tools)':'下载当前明细为 CSV（始终包含全部工具）';
  const daily=document.getElementById('daily-csv-btn');
  if(daily)daily.title=en?'Export daily model usage as CSV (always includes all tools)':'导出每日模型用量为 CSV（始终包含全部工具）';
  const cost=document.getElementById('cost-csv-btn');
  if(cost)cost.title=en?'Export cost details as CSV (always includes all tools)':'导出费用明细为 CSV（始终包含全部工具）';
}
function applySourceVisibilityChange(announceText){
  if(state.focusPeriod&&!validFocus(state.focusPeriod,state.gran))state.focusPeriod=null;
  clearScrub();resetInterval();peakState.period=null;
  invalidateDerived();
  reconcileTrailState();reconcileSignalState();
  renderSourceToggles();
  renderFilters();
  renderDataViews();
  ['cost','value','reuse'].forEach(name=>{
    if(lazyState[name]){
      lazyState[name]=Object.assign({},lazyState[name],{dirty:true});
      if(lazyState[name].visible||lazyState[name].rendered)renderLazy(name,true);
    }
  });
  if(announceText)toast(announceText);
}
function setSourceHidden(src,hide){
  const avail=availableSources();
  if(!avail.includes(src))return;
  const current=effectiveHiddenSources();
  if(hide){
    if(avail.length-current.size<=1){renderSourceToggles();return;}
    current.add(src);
  }else{
    current.delete(src);
  }
  rawHiddenSources=new Set(current);
  saveHiddenSources(rawHiddenSources);
  applySourceVisibilityChange();
}
function restoreAllSources(){
  if(!hasHiddenSources())return;
  rawHiddenSources=new Set();
  saveHiddenSources(rawHiddenSources);
  applySourceVisibilityChange(dashboardLanguage==='en'?'All tools shown':'已恢复显示全部工具');
}
document.getElementById('hidden-sources-pill')?.addEventListener('click',restoreAllSources);

/* ---- 5h 计费窗口 ---- */
function renderBlock(){
  const b=DATA.block||{total:0,buckets:[]}, bars=document.getElementById('block-bars');
  document.getElementById('block-total').textContent=human(b.total)+' tk';
  const bk=b.buckets||[], max=Math.max(1,...bk.map(x=>x.total));
  bars.innerHTML=bk.map(x=>'<div class=bb style="height:'+Math.max(3,x.total/max*100).toFixed(1)+'%" title="'+String(x.h).padStart(2,'0')+':00 · '+human(x.total)+' tk"><span>'+String(x.h).padStart(2,'0')+'</span></div>').join('');
  document.getElementById('block-now').textContent=dashboardLanguage==='en'?'Fixed window · six hourly buckets ending at generation time; not filtered by the date range':'固定窗口 · 生成时刻往前 6 个小时桶；不受日期范围筛选';
}

function recentCalendarDays(count=14){
  const periods=(DATA.day||[]).map(d=>d.period).filter(Boolean).sort(),fallback=periods[periods.length-1],end=DATA.range?.until||String(DATA.generated||'').slice(0,10)||fallback;
  if(!end)return [];
  const p=end.split('-').map(Number),last=new Date(p[0],p[1]-1,p[2]),byPeriod=Object.fromEntries((DATA.day||[]).map(d=>[d.period,d]));
  return Array.from({length:count},(_,i)=>{const d=new Date(last);d.setDate(last.getDate()-(count-1-i));const period=localISO(d);return byPeriod[period]||{period,total:0,calls:0,models:{},model_calls:{},synthetic:true};});
}
function rangeCalendarDays(){
  const info=rangeInfo();
  if(!info.since)return recentCalendarDays();
  const byPeriod=Object.fromEntries((DATA.day||[]).map(d=>[d.period,d]));
  return info.days.map(period=>byPeriod[period]||{period,total:0,calls:0,models:{},model_calls:{},synthetic:true});
}

function showRhythmTip(cell,e){
  const tip=document.getElementById('rhythm-tip'), v=Number(cell.dataset.value||0), share=cell.dataset.share||'0.0', h=Number(cell.dataset.hour||0);
  const part=h<5?'深夜':h<9?'清晨':h<12?'上午':h<14?'午间':h<18?'下午':h<22?'夜晚':'深夜';
  tip.innerHTML='<b>'+esc(cell.dataset.day)+' · '+String(h).padStart(2,'0')+':00–'+String((h+1)%24).padStart(2,'0')+':00</b><div><span class="rh-v">'+fmt(v)+'</span> Token</div><span>'+part+'时段 · 占当天 '+share+'% · 点击回看这一天</span>';
  tip.classList.add('on'); moveRhythmTip(e);
}
function moveRhythmTip(e){
  const tip=document.getElementById('rhythm-tip'), gap=14, w=tip.offsetWidth||190, h=tip.offsetHeight||70;
  let x=e.clientX+gap,y=e.clientY+gap;if(x+w>innerWidth-8)x=e.clientX-w-gap;if(y+h>innerHeight-8)y=e.clientY-h-gap;
  tip.style.left=x+'px';tip.style.top=y+'px';
}
function hideRhythmTip(){document.getElementById('rhythm-tip').classList.remove('on');}

function rhythmLevel(value,positiveValues){
  if(!value)return 0;
  const min=Math.min(...positiveValues),max=Math.max(...positiveValues);
  if(max<=min)return 4;
  return Math.min(4,Math.max(1,Math.ceil((value-min)/(max-min)*4)));
}

function activateRhythmCell(cell){
  if(!DATA.day.some(d=>d.period===cell.dataset.day)){toast(cell.dataset.day+' 无 Token 记录');return;}
  clearScrub();state.gran='day';state.focusPeriod=cell.dataset.day;trailState.step='scope';trailState.reached=0;trailState.model=null;trailState.branch=null;trailState.destination=null;invalidateDerived();hideRhythmTip();renderDataViews();
}
function focusRhythmCell(cells,index){const next=Math.max(0,Math.min(cells.length-1,index));cells.forEach((cell,i)=>cell.tabIndex=i===next?0:-1);cells[next].focus();}

function renderRhythm(){
  const box=document.getElementById('rhythm'), days=recentCalendarDays(), shownDays=rangeActive()?rangeCalendarDays():days, det=DATA.day_details||{};
  if(!shownDays.length){box.innerHTML='<div class="hint">无数据</div>';document.getElementById('rhythm-persona').textContent='';return;}
  const matrix=shownDays.map(d=>{ const x=det[d.period], out=Array(24).fill(0); if(x) Object.entries(x.hourly_models||{}).forEach(([m,h])=>{if(state.models.has(m))h.forEach((v,i)=>out[i]+=v||0);}); return out; });
  const vals=matrix.flat().filter(v=>v>0),gridStyle=' style="grid-template-columns:38px repeat('+shownDays.length+',minmax(34px,1fr));min-width:'+(38+shownDays.length*34)+'px"';let html='<div class="rhythm-grid"'+gridStyle+'><div></div>'+shownDays.map(d=>'<div class="rh-day">'+esc((d.period||'').slice(5).replace('-','/'))+'</div>').join('');
  const dayTotals=matrix.map(sumList);
  for(let h=0;h<24;h++){html+='<div class="rh-hour">'+(h%3===0?String(h).padStart(2,'0'):'')+'</div>';for(let d=0;d<shownDays.length;d++){const v=matrix[d][h],lv=rhythmLevel(v,vals),share=dayTotals[d]?v/dayTotals[d]*100:0,index=h*shownDays.length+d;html+='<div class="rh-cell l'+lv+'" role=gridcell tabindex="'+(index===0?'0':'-1')+'" data-index="'+index+'" data-day="'+esc(shownDays[d].period)+'" data-hour="'+h+'" data-value="'+v+'" data-share="'+share.toFixed(1)+'" aria-label="'+esc(shownDays[d].period)+' '+String(h).padStart(2,'0')+':00，'+fmt(v)+' token"></div>';}}
  const scope=rangeActive()?rangeLabel():(dashboardLanguage==='en'?'Last 14 calendar days · Fixed window':'最近 14 个日历日 · 固定窗口');const scopeEl=document.getElementById('rhythm-scope');if(scopeEl)scopeEl.textContent=scope;
  box.innerHTML='<div class="rhythm-grid"'+gridStyle+' role=grid aria-label="'+(dashboardLanguage==='en'?'Hourly token activity tapestry for '+esc(scope):esc(scope)+'每小时 Token 作息织锦')+'">'+html.slice(html.indexOf('>')+1)+'</div>';
  const cells=[...box.querySelectorAll('.rh-cell')];
  cells.forEach((c,index)=>{
    c.addEventListener('click',()=>activateRhythmCell(c));
    c.addEventListener('mouseenter',e=>showRhythmTip(c,e));
    c.addEventListener('mousemove',moveRhythmTip);
    c.addEventListener('mouseleave',hideRhythmTip);
    c.addEventListener('focus',()=>{const r=c.getBoundingClientRect();showRhythmTip(c,{clientX:r.left+r.width/2,clientY:r.top+r.height/2});});
    c.addEventListener('blur',hideRhythmTip);
    c.addEventListener('keydown',e=>{let next=null;if(e.key==='ArrowLeft')next=index-1;else if(e.key==='ArrowRight')next=index+1;else if(e.key==='ArrowUp')next=index-shownDays.length;else if(e.key==='ArrowDown')next=index+shownDays.length;else if(e.key==='Home')next=index-index%shownDays.length;else if(e.key==='End')next=index+(shownDays.length-1-index%shownDays.length);else if(e.key==='Enter'||e.key===' '){e.preventDefault();activateRhythmCell(c);return;}if(next!==null){e.preventDefault();focusRhythmCell(cells,next);}});
  });
  const hs=Array(24).fill(0);matrix.forEach(a=>a.forEach((v,i)=>hs[i]+=v));const total=sumList(hs),sum=(a,b)=>sumList(hs.slice(a,b)),en=dashboardLanguage==='en';
  let p=en?['☀️','Daylight steady','Compute unfolds steadily through daylight.']:['☀️','日间稳定型','算力主要沿着白昼平稳展开。'];
  if(total&&sum(0,6)+sum(22,24)>total*.42)p=en?['🌙','Midnight navigator','Your densest thinking more often happens after the city lights go out.']:['🌙','午夜航行型','你的高密度思考更常发生在城市熄灯以后。'];
  else if(total&&sum(5,10)>total*.38)p=en?['🌅','Dawn starter','Most compute wakes in the early morning, like a preheated machine.']:['🌅','晨光启动型','大部分算力在清晨苏醒，像一台提前预热的机器。'];
  else if(total&&sum(17,22)>total*.4)p=en?['🌆','Dusk sprinter','Token speed rises as night approaches.']:['🌆','黄昏冲刺型','越接近夜幕，Token 越开始加速。'];
  else if(hs.filter(v=>v>0).length>=20)p=en?['🌐','All-hours high energy','There is almost no truly quiet hour in a day.']:['🌐','全时域高能体','一天几乎没有真正的静默区。'];
  document.getElementById('rhythm-persona').innerHTML=p[0]+' <b>'+p[1]+'</b> · '+p[2];
}

const WORK_MODE_RULES=Object.freeze({minimumTokens:1000,cacheRatio:.35,exploreModels:3,exploreProjects:4,deepActiveHours:6,deepFourHourShare:.72,sprintMedianMultiple:1.8});
const WORK_MODE_META=Object.freeze({
  cache:{icon:'🌱',label:'缓存园丁',copy:'上下文复用在当天占据明显份额。'},
  explore:{icon:'🧭',label:'探索巡游',copy:'多个模型或项目共同参与了当天活动。'},
  deep:{icon:'🌊',label:'集中深潜',copy:'大部分 Token 集中在少数连续小时。'},
  sprint:{icon:'⚡',label:'高能冲刺',copy:'当天总量明显高于当前范围的典型活跃日。'},
  cruise:{icon:'🛶',label:'稳定巡航',copy:'活动达到可分析规模，但没有单一特征占据主导。'},
  insufficient:{icon:'·',label:'数据不足',copy:'当天 Token 未达到模式分类的最低样本量。'}
});
function workModeDailyRows(data,selectedModels,focus=null){
  const models=selectedModels instanceof Set?selectedModels:new Set(selectedModels||[]),details=data.day_details||{};
  return [...(data.day||[])].filter(row=>!focus||focus.has(row.period)).sort((a,b)=>a.period.localeCompare(b.period)).map(row=>{
    const detail=details[row.period]||{},modelValues={};let total=0,calls=0,cache=0;
    models.forEach(model=>{const value=(row.models||{})[model]||0;if(value){modelValues[model]=value;total+=value;}calls+=(row.model_calls||{})[model]||0;cache+=(detail.cache_read_models||{})[model]||0;});
    const hourly=Array(24).fill(0);Object.entries(detail.hourly_models||{}).forEach(([model,values])=>{if(models.has(model))values.forEach((value,hour)=>hourly[hour]+=value||0);});
    const activeHours=hourly.filter(value=>value>0).length,circularHours=hourly.concat(hourly.slice(0,3)),fourHourPeak=hourly.reduce((best,_,hour)=>Math.max(best,sumList(circularHours.slice(hour,hour+4))),0);
    let projectCount=0;(detail.cwds||detail.top_cwds||[]).forEach(project=>{const projectTotal=modelSum(project[3],models);if(projectTotal>0)projectCount++;});
    return {day:row.period,total,calls,cache,cacheRatio:total?cache/total:0,modelCount:Object.keys(modelValues).length,projectCount,activeHours,fourHourShare:total?fourHourPeak/total:0};
  });
}
function classifyWorkMode(row,median){
  const r=WORK_MODE_RULES;
  if(row.total<r.minimumTokens)return {key:'insufficient',evidence:'需要至少 '+fmt(r.minimumTokens)+' Token；当天为 '+fmt(row.total)+'。'};
  if(row.cacheRatio>=r.cacheRatio)return {key:'cache',evidence:'Cache Read 占 '+(row.cacheRatio*100).toFixed(1)+'%，达到 '+Math.round(r.cacheRatio*100)+'% 规则。'};
  if(row.modelCount>=r.exploreModels||row.projectCount>=r.exploreProjects)return {key:'explore',evidence:row.modelCount+' 个模型 · '+row.projectCount+' 个项目达到探索规则。'};
  if(row.activeHours>0&&row.activeHours<=r.deepActiveHours&&row.fourHourShare>=r.deepFourHourShare)return {key:'deep',evidence:'活跃 '+row.activeHours+' 小时，最集中 4 小时占 '+(row.fourHourShare*100).toFixed(1)+'%。'};
  if(median>0&&row.total>=median*r.sprintMedianMultiple)return {key:'sprint',evidence:fmt(row.total)+' Token，是活跃日中位数的 '+(row.total/median).toFixed(1)+'×。'};
  return {key:'cruise',evidence:'达到样本量，且缓存、探索、集中度与冲刺规则均未优先命中。'};
}
function deriveWorkModes(data,selectedModels,focus=null){
  const rows=workModeDailyRows(data,selectedModels,focus),active=rows.filter(row=>row.total>=WORK_MODE_RULES.minimumTokens).map(row=>row.total).sort((a,b)=>a-b),middle=Math.floor(active.length/2),median=active.length?(active.length%2?active[middle]:(active[middle-1]+active[middle])/2):0;
  return {median,rows:rows.map(row=>{const mode=classifyWorkMode(row,median);return {...row,...mode};})};
}
let workModeCursor=0;
function renderWorkModeDetail(rows,index){
  const detail=document.getElementById('mode-detail'),row=rows[index];if(!row){detail.innerHTML='';return;}
  const mode=WORK_MODE_META[row.key];detail.innerHTML='<div class="mode-detail-icon mode-'+row.key+'">'+mode.icon+'</div><div><span>'+esc(row.day)+'</span><h3>'+mode.label+'</h3><p>'+mode.copy+'</p><small>'+esc(row.evidence)+'</small><button class=mode-replay type=button>回看这一天</button></div><div class=mode-evidence><b>'+metric(row.total)+' tk</b><span>'+row.modelCount+' 个模型 · '+row.projectCount+' 个项目</span><span>Cache '+(row.cacheRatio*100).toFixed(1)+'% · '+row.activeHours+' 活跃小时</span></div>';
  detail.querySelector('.mode-replay').addEventListener('click',()=>focusMomentDay(row.day));
}
function focusWorkMode(items,index){const next=Math.max(0,Math.min(items.length-1,index));workModeCursor=next;items.forEach((item,i)=>{item.tabIndex=i===next?0:-1;item.setAttribute('aria-selected',String(i===next));item.classList.toggle('on',i===next);});items[next].focus();renderWorkModeDetail(items[0].__modeRows,next);}
function renderWorkModes(){
  const focus=focusDays(),derived=deriveWorkModes(DATA,state.models,focus),rows=derived.rows,classified=rows.filter(row=>row.key!=='insufficient'),summary=document.getElementById('mode-summary'),timeline=document.getElementById('mode-timeline');
  document.getElementById('mode-scope').textContent=focus?'当前时光探针':'当前模型筛选 · 全部日期';
  if(!state.models.size){summary.innerHTML='';timeline.innerHTML='';document.getElementById('mode-detail').innerHTML=contextEmptyHTML('modes');document.getElementById('mode-rules').textContent='';return;}
  if(!rows.length){summary.innerHTML='';timeline.innerHTML='';document.getElementById('mode-detail').innerHTML=contextEmptyHTML('rhythm');document.getElementById('mode-rules').textContent='';return;}
  const counts={};classified.forEach(row=>counts[row.key]=(counts[row.key]||0)+1);summary.innerHTML=Object.entries(counts).sort((a,b)=>b[1]-a[1]||a[0].localeCompare(b[0])).map(([key,count])=>'<div class="mode-summary-item mode-'+key+'"><i>'+WORK_MODE_META[key].icon+'</i><span><b>'+WORK_MODE_META[key].label+'</b><small>'+count+' 天 · '+(classified.length?count/classified.length*100:0).toFixed(1)+'%</small></span></div>').join('')||'<div class=mode-empty>当前日期均未达到 '+fmt(WORK_MODE_RULES.minimumTokens)+' Token 的分类样本量。</div>';
  workModeCursor=Math.max(0,Math.min(workModeCursor,rows.length-1));timeline.innerHTML=rows.map((row,index)=>{const mode=WORK_MODE_META[row.key];return '<button type=button class="mode-day mode-'+row.key+(index===workModeCursor?' on':'')+'" role=option aria-selected="'+String(index===workModeCursor)+'" tabindex="'+(index===workModeCursor?'0':'-1')+'" data-mode-index="'+index+'" aria-label="'+esc(row.day+'，'+mode.label+'，'+row.evidence)+'"><i>'+mode.icon+'</i><b>'+esc(row.day.slice(5))+'</b><span>'+mode.label+'</span></button>';}).join('');
  const items=[...timeline.querySelectorAll('.mode-day')];items.forEach(item=>{item.__modeRows=rows;item.addEventListener('click',()=>focusWorkMode(items,Number(item.dataset.modeIndex)));item.addEventListener('keydown',event=>{const index=Number(item.dataset.modeIndex);let next=null;if(event.key==='ArrowLeft'||event.key==='ArrowUp')next=index-1;else if(event.key==='ArrowRight'||event.key==='ArrowDown')next=index+1;else if(event.key==='Home')next=0;else if(event.key==='End')next=items.length-1;if(next!==null){event.preventDefault();focusWorkMode(items,next);}});});
  renderWorkModeDetail(rows,workModeCursor);document.getElementById('mode-rules').textContent='规则顺序：Cache Read ≥35% → ≥3 模型或 ≥4 项目 → ≤6 活跃小时且最集中 4 小时 ≥72% → ≥活跃日中位数 1.8× → 稳定巡航。最低样本量 1,000 Token；只描述使用形态。';
}

function emptyStateReason(kind){
  const p=DATA.provenance||{};if(!(p.records>0)||!DATA.models.length)return {title:'当前范围没有记录',detail:'调整日期范围或来源后重新生成报告。',action:'provenance'};
  if(!effectiveActiveModelSet().size)return {title:'没有选择模型',detail:'恢复模型后可重新计算当前视图。',action:'models'};
  if(state.focusPeriod&&!selectedRows().some(r=>r.total>0))return {title:'当前时光探针没有活动',detail:'退出回看后查看完整范围。',action:'focus'};
  const cap=capabilityInfo().find(x=>x.key===kind);if(cap&&cap.status==='off')return {title:'当前日志缺少所需字段',detail:capabilityReason(kind),action:'provenance'};
  return {title:'当前范围没有可显示数据',detail:'尝试调整日期范围、来源或模型筛选。',action:'provenance'};
}
function contextEmptyHTML(kind){const x=emptyStateReason(kind),label=x.action==='models'?'恢复全部模型':x.action==='focus'?'退出时光探针':'查看数据体检';return '<div class=context-empty><b>'+esc(x.title)+'</b><span>'+esc(x.detail)+'</span><button type=button data-empty-action="'+x.action+'">'+label+'</button></div>';}
function handleEmptyAction(action){if(action==='models')setModels(DATA.models,'已恢复全部模型',rawAllOtherSubModels());else if(action==='focus')clearFocus();else scrollToSection('section-provenance');}

function snapshotEndDate(){return DATA.range?.until||String(DATA.generated||'').slice(0,10)||(DATA.day||[]).map(d=>d.period).filter(Boolean).sort().slice(-1)[0]||null;}
function selectedDailyRows(){
  const info=rangeInfo();
  const key='dailyRows|'+dataRevision+'|'+rangeStateKeyFor(info)+'|'+[...state.models].sort().join(',');
  const compute=()=>(DATA.day||[]).filter(row=>dayInRange(row.period,info)).map(row=>{const models={};let total=0;state.models.forEach(m=>{const value=row.models[m]||0;if(value){models[m]=value;total+=value;}});return {period:row.period,total,models};});
  return typeof memoDerived==='function'?memoDerived(key,compute):compute();
}
function continuousCalendar(rows,end,count){if(!end)return [];const by=Object.fromEntries(rows.map(r=>[r.period,r])),p=end.split('-').map(Number),last=new Date(p[0],p[1]-1,p[2]);return Array.from({length:count},(_,i)=>{const d=new Date(last);d.setDate(last.getDate()-(count-1-i));const period=localISO(d);return by[period]||{period,total:0,models:{},synthetic:true};});}
function currentActiveStreak(rows,end){if(!end)return 0;const by=Object.fromEntries(rows.map(r=>[r.period,r.total||0])),p=end.split('-').map(Number),day=new Date(p[0],p[1]-1,p[2]);let streak=0;while(true){const period=localISO(day);if(!(by[period]>0))break;streak++;day.setDate(day.getDate()-1);}return streak;}
function activeStreakDays(rows,end){return currentActiveStreak(rows,end);}
function longestActiveStreak(rows){const active=new Set(rows.filter(r=>r.total>0).map(r=>r.period));let longest=0,current=0,previous=null;[...active].sort().forEach(period=>{const p=period.split('-').map(Number),day=new Date(p[0],p[1]-1,p[2]);if(previous){const next=new Date(previous);next.setDate(next.getDate()+1);current=localISO(next)===period?current+1:1;}else current=1;longest=Math.max(longest,current);previous=day;});return longest;}
function trailingQuietDays(rows,end){if(!state.models.size)return {kind:'no-observation',days:0};const observed=rows.filter(r=>r.total>0).sort((a,b)=>a.period.localeCompare(b.period));if(!observed.length||!end)return {kind:'no-observation',days:0};const latest=observed[observed.length-1].period;if(latest===end)return {kind:'active',days:0};const finish=new Date(end+'T00:00:00'),last=new Date(latest+'T00:00:00'),days=Math.max(0,Math.round((finish-last)/86400000));return days?{kind:'quiet',days}:{kind:'active',days:0};}
function latestMilestone(rows){const thresholds=[1e3,1e4,1e5,1e6,1e7,1e8,1e9,1e10,1e11,1e12];let total=0,latest=null;rows.forEach(r=>{const before=total;total+=r.total;const reached=thresholds.filter(value=>before<value&&total>=value).slice(-1)[0];if(reached)latest={day:r.period,value:reached,total};});return latest;}
function dominantModel(row){let best=null,bestValue=0,tied=false;DATA.models.forEach(m=>{if(!state.models.has(m))return;const value=row.models[m]||0;if(value>bestValue){best=m;bestValue=value;tied=false;}else if(value>0&&value===bestValue)tied=true;});return bestValue>0&&!tied?best:null;}
function latestModelRelay(rows){let previous=null,previousDay=null,latest=null;[...rows].sort((a,b)=>a.period.localeCompare(b.period)).forEach(row=>{const current=dominantModel(row),p=row.period.split('-').map(Number),day=new Date(p[0],p[1]-1,p[2]);let consecutive=false;if(previousDay){const next=new Date(previousDay);next.setDate(next.getDate()+1);consecutive=localISO(next)===row.period;}if(current&&previous&&consecutive&&previous!==current)latest={day:row.period,from:previous,to:current};previous=current;previousDay=day;if(!current){previous=null;previousDay=day;}});return latest;}
function projectFirstSeenInRange(projectId){const info=rangeInfo();let first=null;Object.entries(DATA.day_details||{}).filter(([day])=>dayInRange(day,info)).sort((a,b)=>a[0].localeCompare(b[0])).forEach(([day,detail])=>{const row=(detail.cwds||detail.top_cwds||[]).find(x=>(x[2]||x[0])===projectId);if(!row)return;const total=modelSum(row[3],state.models);if(total>0&&!first)first={day,label:row[0]};});return first;}
function newestProjectMoment(){const info=rangeInfo();const seen={};Object.entries(DATA.day_details||{}).filter(([day])=>dayInRange(day,info)).sort((a,b)=>a[0].localeCompare(b[0])).forEach(([day,detail])=>(detail.cwds||detail.top_cwds||[]).forEach(row=>{const id=row[2]||row[0],total=modelSum(row[3],state.models);if(total>0&&!seen[id])seen[id]={day,id,label:row[0]};}));return Object.values(seen).sort((a,b)=>b.day.localeCompare(a.day))[0]||null;}
function focusMomentDay(day){if(!day)return;clearScrub();state.gran='day';state.focusPeriod=day;trailState.step='scope';trailState.reached=0;trailState.model=null;trailState.branch=null;trailState.destination=null;invalidateDerived();renderDataViews();setTimeout(()=>{scrollToSection('section-trend');const marker=[...document.querySelectorAll('#bar .moment-marker')].find(x=>x.dataset.momentDay===day);if(marker){marker.classList.add('moment-active');marker.focus();setTimeout(()=>marker.classList.remove('moment-active'),900);return;}const el=[...document.querySelectorAll('#bar .barstack')].find(x=>x.dataset.period===day);if(el)el.focus();},0);}
function buildMomentEvents(){
  const info=rangeInfo();
  const lang=typeof dashboardLanguage!=='undefined'?dashboardLanguage:'zh';
  const key='moments|'+dataRevision+'|'+lang+'|'+rangeStateKeyFor(info)+'|'+[...state.models].sort().join(',');
  const compute=()=>{
    const en=lang==='en',rows=selectedDailyRows(),milestone=latestMilestone(rows),relay=latestModelRelay(rows),project=newestProjectMoment(),events=[];
    if(milestone){const v=human(milestone.value);events.push({kind:'milestone',day:milestone.day,label:(en?'Reached ':'达到 ')+v,description:en?milestone.day+': First reached '+v+' cumulative Tokens in this report range under current model filters.':milestone.day+' 在本报告范围、当前模型筛选的累计中首次达到 '+v+' Token。',icon:'◆'});}
    if(project)events.push({kind:'project',day:project.day,label:(en?'Newly observed project ':'新观察项目 ')+project.label,description:en?project.day+': Project '+project.label+' was first observed within this report and current model filters.':project.day+' 在本报告范围、当前模型筛选中首次观察到项目 '+project.label+'。',icon:'◇'});
    if(relay)events.push({kind:'relay',day:relay.day,label:pretty(relay.from)+' → '+pretty(relay.to),description:en?relay.day+' is consecutive with the prior calendar day, and the sole daily primary model changed from '+pretty(relay.from)+' to '+pretty(relay.to)+'.':relay.day+' 与前一自然日连续，且每日唯一主力模型由 '+pretty(relay.from)+' 变为 '+pretty(relay.to)+'。',icon:'↗'});
    return Object.freeze(events.sort((a,b)=>a.day.localeCompare(b.day)||a.kind.localeCompare(b.kind)));
  };
  return typeof memoDerived==='function'?memoDerived(key,compute):compute();
}

const SOURCE_NOTES={claude:'Claude total 由 input、output、cache read/write 组成；通常保留 cwd 与 session。',gemini:'Gemini total 以日志报告值为准；通常有 session，但缺少 cwd。',codex:'Codex input 通常包含 cached input；当前记录通常缺少 cwd 与 session。',opencode:'OpenCode total = input + output + reasoning + cache read/write；input 不含缓存，reasoning 单列；保留 cwd 与 session。'};
function coverageRatio(value,total){return total?value/total:0;}
function standardizedComponentCount(p){return p.with_components||0;}
function freshnessInfo(){
  const en=typeof dashboardLanguage!=='undefined'&&dashboardLanguage==='en',p=DATA.provenance||{},generated=String(DATA.generated||'').slice(0,10),last=p.last_day||'',explicit=DATA.range?.until;
  if(explicit)return {key:'range',label:en?'Scope snapshot':'范围快照',detail:en?'Report fixed through '+explicit:'报告固定到 '+explicit};
  if(!generated||!last)return {key:'stale',label:en?'Date unknown':'日期未知',detail:en?'No comparable date range':'缺少可比较的日期范围'};
  const days=Math.max(0,Math.round((new Date(generated+'T00:00:00')-new Date(last+'T00:00:00'))/86400000));
  if(days===0)return {key:'fresh',label:en?'Just synced':'刚刚同步',detail:en?'Last data day matches generation day':'最后数据日与生成日一致'};
  if(days<=3)return {key:'recent',label:en?'Recent snapshot':'近期快照',detail:en?'Last data is '+days+' days before generation':'最后数据距生成日 '+days+' 天'};
  return {key:'stale',label:en?'Historical snapshot':'历史快照',detail:en?'Last data is '+days+' days before generation':'最后数据距生成日 '+days+' 天'};
}
function provenanceHealth(){
  const en=typeof dashboardLanguage!=='undefined'&&dashboardLanguage==='en',p=DATA.provenance||{},n=p.records||0,ts=coverageRatio(p.valid_ts,n),cwd=coverageRatio(p.with_cwd,n),session=coverageRatio(p.with_session,n),components=coverageRatio(standardizedComponentCount(p),n),fresh=freshnessInfo();
  if(!n)return {key:'base',label:en?'Waiting for data':'等待数据',detail:en?'No parsed records to inspect in the current scope.':'当前范围没有可体检的已解析记录。'};
  if(ts>=.95&&cwd>=.7&&session>=.7&&components>=.9)return {key:'full',label:en?'Strong entity coverage':'实体分析较完整',detail:en?'Parsed records have strong coverage for time, project, session, and normalized Token composition.':'在已解析记录中，时间、项目、会话和标准化 Token 组成字段可用性较高。'};
  if(ts>=.9&&(cwd>=.25||session>=.25))return {key:'trend',label:fresh.key==='stale'?(en?'Historical trend':'历史趋势'):(en?'Trend data':'趋势数据'),detail:en?'Suitable for trend and partial entity analysis; field ratios describe parsed records only and do not represent raw log completeness.':'适合趋势与部分实体分析；字段比例只描述已解析记录，不代表原始日志完整率。'};
  return {key:'base',label:en?'Basic data':'基础数据',detail:en?'Mainly suitable for totals, models, and source trends; field ratios describe parsed records only.':'主要适合总量、模型和来源趋势；字段比例只描述已解析记录。'};
}
function capabilityInfo(){
  const en=typeof dashboardLanguage!=='undefined'&&dashboardLanguage==='en',p=DATA.provenance||{},n=p.records||1,ratio=k=>coverageRatio(p[k]||0,n),replay=coverageRatio(p.replay_retained||0,n),items=[
    {key:'project',label:en?'Project Lens':'项目透镜',ratio:ratio('with_cwd'),target:'section-project',reason:en?'Requires parsed records with cwd project paths':'需要已解析记录包含 cwd 项目路径'},
    {key:'session',label:en?'Session Replay':'会话回放',ratio:replay,target:'section-top',reason:en?'Requires parsed records attributable to sessions with per-turn values retained in replay':'需要已解析记录可归属到 session，且逐轮值实际保留在回放序列中'},
    {key:'rhythm',label:en?'Activity Analysis':'作息分析',ratio:ratio('valid_ts'),target:'section-rhythm',reason:en?'Requires parsed records with parseable timestamps':'需要已解析记录含可解析时间戳'},
    {key:'reuse',label:en?'Reuse River':'复用之河',ratio:coverageRatio(standardizedComponentCount(p),n),target:'section-reuse',reason:en?'Requires normalized input/output/cache read/cache write composition fields':'需要标准化 input/output/cache read/cache write 组成字段可用'},
    {key:'flow',label:en?'Destination Relationships':'去向关系',ratio:Math.max(ratio('with_cwd'),ratio('with_session')),target:'section-flow',reason:en?'Requires parsed records with project or session identity':'需要已解析记录包含项目或会话 identity'},
  ];return items.map(x=>({...x,status:x.ratio>=.85?'ok':x.ratio>0?'partial':'off'}));
}
function capabilityReason(key){
  const en=typeof dashboardLanguage!=='undefined'&&dashboardLanguage==='en',item=capabilityInfo().find(x=>x.key===key);
  if(!item)return en?'Required data is unavailable in the current scope.':'当前范围缺少所需数据。';
  const sources=Object.keys((DATA.provenance||{}).sources||{});
  return item.reason+(sources.length?(en?'; current sources: ':'；当前来源：')+sources.join(' / '):'')+(en?'.':'。');
}
function renderProvenance(){
  const en=dashboardLanguage==='en',p=DATA.provenance||{},n=p.records||0,health=provenanceHealth(),fresh=freshnessInfo(),percent=v=>coverageRatio(v,n)*100;
  document.getElementById('prov-stamp').innerHTML='<div><span>PARSED RECORD CHECK</span><b>'+esc(health.label)+'</b><small>'+esc(fresh.label)+'</small></div>';
  const denNote=en?'. The denominator includes only records accepted and normalized by readers; raw events rejected by parsers are excluded. This does not guarantee absolute completeness or accuracy of raw logs, privacy, or security.':'。分母仅包含读取器已经接受并标准化的记录；被解析器拒绝的原始事件不在其中。本结论不代表原始日志绝对完整、准确，也不是隐私或安全保证。';
  const exactNote=en?' Exact details: timestamps '+fmt(p.valid_ts||0)+' / '+fmt(n)+'; projects '+fmt(p.with_cwd||0)+' / '+fmt(n)+'; sessions '+fmt(p.with_session||0)+' / '+fmt(n)+'; normalized composition '+fmt(standardizedComponentCount(p))+' / '+fmt(n)+'; replay retained '+fmt(p.replay_retained||0)+' / attributable '+fmt(p.replay_eligible||0)+'.':' 精确语义：时间戳 '+fmt(p.valid_ts||0)+' / '+fmt(n)+'；项目 '+fmt(p.with_cwd||0)+' / '+fmt(n)+'；会话 '+fmt(p.with_session||0)+' / '+fmt(n)+'；标准化组成 '+fmt(standardizedComponentCount(p))+' / '+fmt(n)+'；回放保留 '+fmt(p.replay_retained||0)+' / 可归属 '+fmt(p.replay_eligible||0)+'。';
  document.getElementById('prov-copy').innerHTML='<b>'+esc(health.detail)+'</b><br>'+esc(fresh.detail)+denNote+'<span class=exact-inline>'+exactNote+'</span>';
  const meters=[[en?'Timestamps':'时间戳',p.valid_ts],[en?'Project fields':'项目字段',p.with_cwd],[en?'Session fields':'会话字段',p.with_session],[en?'Normalized composition fields':'标准化组成字段',standardizedComponentCount(p)]];
  document.getElementById('prov-meters').innerHTML=meters.map(([label,value])=>{const pc=percent(value);return '<div class=prov-meter><div class=pm-head><span>'+label+'</span><b>'+pc.toFixed(1)+'%</b></div><div class=pm-track><i style="width:'+Math.min(100,pc).toFixed(1)+'%"></i></div><small>'+fmt(value||0)+' / '+fmt(n)+(en?' parsed records':' 已解析记录')+'</small></div>';}).join('')+'<div class=prov-meter><div class=pm-head><span>'+(en?'Replay retention':'回放保留')+'</span><b>'+fmt(p.replay_retained||0)+' / '+fmt(p.replay_eligible||0)+'</b></div><div class=pm-track><i style="width:'+Math.min(100,coverageRatio(p.replay_retained||0,p.replay_eligible||0)*100).toFixed(1)+'%"></i></div><small>'+(en?'Each session retains at most the most recent 200 turns':'每个会话最多保留最近 200 轮')+'</small></div>';
  const allSources=['claude','gemini','codex'];
  const observed=p.sources||{};
  const dayRange=x=>{const f=x.first_day,l=x.last_day;if(!f&&!l)return en?'Date unknown':'日期未知';return (f||'—')+' ~ '+(l||'—');};
  const sourceRow=([source,x])=>{
    const enabled=(DATA.source||[]).includes(source);
    const state=enabled?(x.records>0?'read':'empty'):'disabled';
    const badge={read:en?'● Read':'● 已读取',empty:en?'◐ No records in this snapshot':'◐ 本快照未读到记录',disabled:en?'○ Not enabled':'○ 未启用'}[state];
    const meta=state==='read'
      ?'<span>'+fmt(x.records)+(en?' parsed records':' 条已解析记录')+'</span><span>'+human(x.total)+' tk</span><span>'+(en?'Recorded days ':'记录日期 ')+esc(dayRange(x))+'</span><span>'+(en?'Project ':'项目 ')+(coverageRatio(x.with_cwd||0,x.records)*100).toFixed(0)+'%</span><span>'+(en?'Session ':'会话 ')+(coverageRatio(x.with_session||0,x.records)*100).toFixed(0)+'%</span>'
      :state==='empty'
      ?'<span>'+(en?'0 records in this snapshot range; this does not mean the tool was unused.':'本快照范围内 0 条已解析记录；不代表该工具未被使用。')+'</span>'
      :'<span>'+(en?'Not selected for this report; whether local logs exist was not checked.':'本报告未选择该来源；未检查本机是否存在其日志。')+'</span>';
    const note=SOURCE_NOTES[source]||'该来源按统一 record 进入趋势；具体字段能力取决于本地日志版本。';
    return '<article class=prov-source data-i18n-skip data-source="'+esc(source)+'" data-source-state="'+state+'"><h3>'+esc(source)+' <span class="ps-badge ps-'+state+'">'+badge+'</span></h3><p>'+esc(en?englishText(note):note)+'</p><div class=ps-meta>'+meta+'</div></article>';
  };
  const rows=allSources.map(s=>sourceRow([s,observed[s]||{records:0,total:0}])).join('');
  const skipped=p.skipped&&typeof p.skipped==='object'?p.skipped:{};
  let hasFileSkips=false,hasPartial=false;
  Object.values(skipped).forEach(info=>{
    if(!info||typeof info!=='object')return;
    if((Number(info.read_failed)||0)+(Number(info.parse_error)||0)>0)hasFileSkips=true;
    if(Number(info.partial_records)||0)hasPartial=true;
  });
  const skipRows=Object.keys(skipped).sort().map(source=>{
    const info=skipped[source]||{},read=Number(info.read_failed)||0,parse=Number(info.parse_error)||0,partial=Number(info.partial_records)||0;
    if(!read&&!parse&&!partial)return '';
    const name=(DATA.source_labels||{})[source]||source,fileParts=[],allParts=[];
    if(read)fileParts.push(en?(read===1?'1 file could not be read':fmt(read)+' files could not be read'):(fmt(read)+' 个文件读取失败'));
    if(parse)fileParts.push(en?(parse===1?'1 file failed to parse':fmt(parse)+' files failed to parse'):(fmt(parse)+' 个文件解析失败'));
    if(fileParts.length)allParts.push((fileParts.join(en?', ':'、'))+(en?'; skipped and not counted.':'，已跳过，未计入统计。'));
    if(partial)allParts.push(en?(partial===1?'1 record could not be parsed and was ignored':fmt(partial)+' records could not be parsed and were ignored'):(fmt(partial)+' 条记录无法解析，已忽略'));
    const body=allParts.join(en?' ':'；');
    return '<p data-skip-source="'+esc(source)+'">'+esc(name)+(en?': ':'：')+esc(body)+'</p>';
  }).join('');
  const skipTitle=hasFileSkips?(en?'Skipped files':'跳过文件'):(en?'Unparsed records':'无法解析的记录');
  const skipBlock=skipRows?'<div class=prov-skips data-i18n-skip><h4>'+esc(skipTitle)+'</h4>'+skipRows+'</div>':'';
  document.getElementById('prov-sources').innerHTML=rows+skipBlock+'<small class=ps-scope-note data-i18n-skip>'+(en?'Counts and date ranges describe this snapshot and its report range, not the current frontend model filter; the latest recorded day is not a sync time.':'以上数量与日期描述本快照及其报告范围，不随前端模型筛选变化；最近记录日不是最近同步时间。')+'</small>';
  document.getElementById('prov-capabilities').innerHTML=capabilityInfo().map(x=>'<button type=button class="prov-cap '+x.status+'" data-i18n-skip data-cap="'+x.key+'" data-target="'+x.target+'" title="'+esc(capabilityReason(x.key))+'">'+(x.status==='ok'?'●':x.status==='partial'?'◐':'○')+' '+x.label+' · '+(x.ratio*100).toFixed(0)+'%</button>').join('');
  const beacon=document.getElementById('freshness-beacon');beacon.classList.toggle('stale',fresh.key==='stale');beacon.classList.toggle('range',fresh.key==='range');document.getElementById('freshness-text').textContent=fresh.label;beacon.title=fresh.detail+(en?' · Click to view data provenance':' · 点击查看数据可信度');}
function provenanceSummary(){const p=DATA.provenance||{},n=p.records||0,line=(label,value)=>label+'：'+fmt(value||0)+' / '+fmt(n)+'（'+(coverageRatio(value,n)*100).toFixed(1)+'%）';return ['tokens 已解析记录体检',provenanceHealth().label+' · '+freshnessInfo().label,'范围：'+(p.first_day||'—')+' ~ '+(p.last_day||'—'),'来源：'+Object.keys(p.sources||{}).join(' / '),'已解析 Records：'+fmt(n),'Token：'+fmt(p.total||0),line('时间戳',p.valid_ts),line('项目字段',p.with_cwd),line('会话字段',p.with_session),line('标准化组成字段',standardizedComponentCount(p)),'回放保留：'+fmt(p.replay_retained||0)+' / 可归属 '+fmt(p.replay_eligible||0)+'（每会话最多最近 200 轮）','说明：解析器拒绝的原始事件不在分母；不包含 cwd、session 或逐轮 Token 明细。'].join('\n');}

document.addEventListener('click',e=>{const b=e.target.closest('[data-empty-action]');if(b)handleEmptyAction(b.dataset.emptyAction);});

function projectPeriod(day,gran){
  if(gran==='day')return day;if(gran==='month')return day.slice(0,7)+'-01';
  const p=day.split('-').map(Number),d=new Date(p[0],p[1]-1,p[2]),offset=(d.getDay()+6)%7;d.setDate(d.getDate()-offset);return localISO(d);
}
function projectCatalog(){
  const fd=focusDays(),items={};
  Object.entries(DATA.day_details||{}).forEach(([day,detail])=>{if(fd&&!fd.has(day))return;(detail.cwds||detail.top_cwds||[]).forEach(row=>{const id=row[2]||row[0],item=items[id]||(items[id]={id,label:row[0],total:0});Object.entries(row[3]||{}).forEach(([m,v])=>{if(state.models.has(m))item.total+=v||0;});});});
  return Object.values(items).filter(x=>x.total>0).sort((a,b)=>b.total-a.total||a.label.localeCompare(b.label));
}
function projectRows(projectId){
  const fd=focusDays(),buckets={};
  Object.entries(DATA.day_details||{}).forEach(([day,detail])=>{if(fd&&!fd.has(day))return;const row=(detail.cwds||detail.top_cwds||[]).find(x=>(x[2]||x[0])===projectId);if(!row)return;const period=projectPeriod(day,state.gran),item=buckets[period]||(buckets[period]={period,total:0,models:{}});Object.entries(row[3]||{}).forEach(([m,v])=>{if(state.models.has(m)&&v){item.models[m]=(item.models[m]||0)+v;item.total+=v;}});});
  return Object.values(buckets).filter(x=>x.total>0).sort((a,b)=>a.period.localeCompare(b.period));
}
function renderProjectLens(){
  const select=document.getElementById('project-select'),catalog=projectCatalog(),en=dashboardLanguage==='en';
  select.setAttribute('aria-label',en?'Select project':'选择项目');
  if(!catalog.length){selectedProject=null;select.innerHTML='<option>'+(en?'No projects under current filters':'当前筛选下无项目')+'</option>';select.disabled=true;select.removeAttribute('data-signal-type');select.removeAttribute('data-signal-id');select.removeAttribute('data-signal-label');select.removeAttribute('data-signal-value');select.removeAttribute('data-signal-scope');select.removeAttribute('data-signal-pin');document.getElementById('project-kpis').innerHTML='';document.getElementById('project-chart').innerHTML='';document.getElementById('project-panel').innerHTML=contextEmptyHTML('project');document.getElementById('project-thead').innerHTML='';document.getElementById('project-tbody').innerHTML='';return;}
  select.disabled=false;if(!selectedProject||!catalog.some(x=>x.id===selectedProject))selectedProject=catalog[0].id;
  select.innerHTML=catalog.map(x=>'<option data-i18n-skip value="'+esc(x.id)+'"'+(x.id===selectedProject?' selected':'')+'>'+esc(x.label)+' · '+human(x.total)+'</option>').join('');
  const chosen=catalog.find(x=>x.id===selectedProject),rows=projectRows(selectedProject),total=sumBy(rows,'total'),overall=sumBy(selectedRows(),'total'),peak=rows.reduce((a,r)=>!a||r.total>a.total?r:a,null);const dom=topModelOf(modelTotals(rows));
  select.dataset.signalType='project';select.dataset.signalId=selectedProject;select.dataset.signalLabel=chosen?.label||selectedProject;select.dataset.signalValue=String(total);select.dataset.signalScope='project';select.removeAttribute('data-signal-pin');
  const firstSeen=projectFirstSeenInRange(selectedProject);document.getElementById('project-kpis').innerHTML=[['项目 Token',human(total)],['当前占比',pct(total,overall)],['活跃期',rows.length],['峰值期',peak?fmtLabel(peak.period,state.gran):'—'],['范围内首次观察',firstSeen?firstSeen.day:'—'],['主力模型',dom?pretty(dom[0]):'—']].map((x,index)=>'<div><b>'+esc(x[1])+(index===0?' <button class="k-copy project-copy" type=button aria-label="复制项目 Token 精确值">⧉</button>':'')+'</b>'+x[0]+'</div>').join('');
  const svg=document.getElementById('project-chart'),W=1080,H=280,pad=38,plotH=190,max=Math.max(1,...rows.map(r=>r.total)),step=(W-pad*2)/Math.max(1,rows.length),parts=[];for(let g=0;g<=3;g++){const y=24+plotH*g/3;parts.push('<line class="project-grid" x1="'+pad+'" y1="'+y+'" x2="'+(W-pad)+'" y2="'+y+'"/>');}
  rows.forEach((r,i)=>{const x=pad+i*step+step*.16,w=Math.max(3,step*.68);let y=24+plotH;sortedModels(r.models).forEach(([m,v])=>{const h=v/max*plotH;y-=h;parts.push('<rect class="project-bar model-mark" data-model="'+esc(m)+'"'+dataSignalAttrs('model',m,pretty(m),v,'project',false)+' x="'+x.toFixed(1)+'" y="'+y.toFixed(1)+'" width="'+w.toFixed(1)+'" height="'+Math.max(.5,h).toFixed(1)+'" fill="'+modelColor(m)+'"><title>'+esc(pretty(m))+' · '+fmt(v)+' Token</title></rect>');});parts.push('<rect class="project-hit" data-i="'+i+'" tabindex="'+(i===rows.length-1?'0':'-1')+'" role="button" aria-label="'+esc(fmtLabel(r.period,state.gran))+'，'+fmt(r.total)+' Token" x="'+(pad+i*step).toFixed(1)+'" y="20" width="'+step.toFixed(1)+'" height="'+(plotH+12)+'"/>');if(rows.length<=16||i%Math.ceil(rows.length/12)===0)parts.push('<text class="reuse-label" x="'+(x+w/2).toFixed(1)+'" y="242" text-anchor="middle">'+esc(fmtLabel(r.period,state.gran))+'</text>');});svg.innerHTML=parts.join('');
  const panel=document.getElementById('project-panel'),hits=[...svg.querySelectorAll('.project-hit')],inspect=i=>{const r=rows[i];if(!r)return;hits.forEach((h,j)=>h.tabIndex=j===i?0:-1);const mix=sortedModels(r.models).map(([m,v])=>pretty(m)+' '+human(v)).join(' · ');panel.textContent=fmtLabel(r.period,state.gran)+' · '+human(r.total)+' tk'+(mix?' · '+mix:'');};hits.forEach((hit,i)=>{hit.addEventListener('pointerenter',()=>inspect(i));hit.addEventListener('focus',()=>inspect(i));hit.addEventListener('click',()=>inspect(i));hit.addEventListener('keydown',e=>{if(e.key==='ArrowLeft'||e.key==='ArrowRight'){e.preventDefault();const n=Math.max(0,Math.min(hits.length-1,i+(e.key==='ArrowRight'?1:-1)));inspect(n);hits[n].focus();}});});if(rows.length)inspect(rows.length-1);
  const models=DATA.models.filter(m=>rows.some(r=>r.models[m]));document.getElementById('project-thead').innerHTML='<tr><th>'+LABEL[state.gran]+'</th><th class=num>总 Token</th>'+models.map(m=>'<th class=num>'+esc(pretty(m))+'</th>').join('')+'</tr>';document.getElementById('project-tbody').innerHTML=rows.map(r=>'<tr><td>'+esc(fmtLabel(r.period,state.gran))+'</td><td class=num>'+fmt(r.total)+'</td>'+models.map(m=>'<td class=num>'+fmt(r.models[m]||0)+'</td>').join('')+'</tr>').join('');
  document.querySelector('#project-kpis .project-copy')?.addEventListener('click',()=>copyExactValue('项目 Token',total));
  select.title=chosen?chosen.id:'';
}
document.getElementById('project-select').addEventListener('change',e=>{selectedProject=e.target.value;renderProjectLens();document.activeElement===e.target?setSignalPeek(signalFromElement(e.target),e.target):applySignalLens();});

/* ---- Value by model / tool (outcomes #39) ---- */
let valueMode='model';
function valueNum(value,digits=1){const n=Number(value)||0;return n.toLocaleString('en-US',{minimumFractionDigits:digits,maximumFractionDigits:digits});}
function valueMoney(value){const n=Number(value)||0;return '$'+n.toLocaleString('en-US',{minimumFractionDigits:2,maximumFractionDigits:2});}
function outcomesCanonicalModel(name){
  if(typeof name!=='string'||!name)return name;
  const ref=(CostCore.reference&&CostCore.reference.prices)||{};
  const alias=m=>{const r=CostCore.referenceFor({model:m,hidden:false});return r&&r.alias?r.alias:m;};
  const a=alias(name);
  if(a!==name)return a;
  const i=name.indexOf('/');
  if(i>0&&name.indexOf('/',i+1)<0){
    const tail=name.slice(i+1),ta=alias(tail);
    if(Object.prototype.hasOwnProperty.call(ref,ta))return ta;
  }
  return name;
}
function valueModelSourcesMap(){
  const map=Object.create(null);
  const add=(key,src)=>{if(!key||!src)return;(map[key]||(map[key]=new Set())).add(src);};
  (DATA.cost&&Array.isArray(DATA.cost.models)?DATA.cost.models:[]).forEach(entry=>{
    if(!entry||typeof entry.source!=='string'||!entry.source)return;
    if(typeof entry.model==='string'&&entry.model){
      add(entry.model,entry.source);
      add(outcomesCanonicalModel(entry.model),entry.source);
    }
    if(typeof entry.identity==='string'&&entry.identity)add(entry.identity,entry.source);
  });
  return map;
}
function valueRowSources(row,map){
  const srcs=new Set();
  if(row&&typeof row.model==='string'){
    (map[row.model]||[]).forEach(s=>srcs.add(s));
    (map[outcomesCanonicalModel(row.model)]||[]).forEach(s=>srcs.add(s));
  }
  if(row&&Array.isArray(row.aliases)){
    row.aliases.forEach(a=>{
      (map[a]||[]).forEach(s=>srcs.add(s));
      (map[outcomesCanonicalModel(a)]||[]).forEach(s=>srcs.add(s));
    });
  }
  return srcs;
}
function valueComparisonHasMixedSourceModel(){
  if(valueMode!=='model'||!hasHiddenSources())return false;
  const o=briefO(),rows=o&&Array.isArray(o.models)?o.models:[];
  if(!rows.length)return false;
  const map=valueModelSourcesMap(),hidden=effectiveHiddenSources();
  return rows.some(row=>{
    const srcs=valueRowSources(row,map);
    if(!srcs.size)return false;
    let hasVis=false,hasHid=false;
    srcs.forEach(s=>{if(hidden.has(s))hasHid=true;else hasVis=true;});
    return hasVis&&hasHid;
  });
}
function valueComparisonRows(){
  const o=briefO(),rows=o?(valueMode==='source'?o.sources:o.models):null;
  if(!Array.isArray(rows))return [];
  if(!hasHiddenSources())return rows;
  if(valueMode==='source')return rows.filter(row=>row&&!isSourceHidden(row.source));
  const map=valueModelSourcesMap(),hidden=effectiveHiddenSources();
  return rows.filter(row=>{
    if(!row)return false;
    const srcs=valueRowSources(row,map);
    if(!srcs.size)return true;
    return ![...srcs].every(s=>hidden.has(s));
  });
}
function renderValueComparison(){
  const en=dashboardLanguage==='en',thead=document.getElementById('value-thead'),tbody=document.getElementById('value-tbody');
  if(!thead||!tbody)return;
  document.querySelectorAll('[data-value-mode]').forEach(button=>{const on=button.dataset.valueMode===valueMode;button.classList.toggle('is-on',on);button.setAttribute('aria-pressed',String(on));});
  const tooltip=en
    ?'Spend is exact per model/tool. Commits, added, settled surviving and pending lines are allocated by that row\'s share of the session spend; a session can appear in more than one row.'
    :'花费按会话内各模型/工具的实际用量精确拆分；提交、新增、已定案留存与待定行按该行在会话花费中的占比分摊；同一会话可出现在多行。';
  const head=en?['Name','Sessions','Spend','Commits','Added','Settled kept','Pending','Kept / $1','Rework tax']:['名称','会话','花费','提交','新增','已定案留存','待定','每 $1 留存','返工税'];
  const titles=[
    tooltip,
    en?'Sessions that used this model/tool; one session can count in several rows.':'使用该模型/工具的会话数；同一会话可计入多行。',
    en?'Reference-priced spend for this model/tool (exact).':'该模型/工具按官方参考价计算的精确花费。',
    en?'Session commits allocated by spend share (manual commits excluded).':'按花费占比分摊的会话提交；手工提交不计入。',
    en?'Added lines allocated by spend share.':'按花费占比分摊的新增行。',
    en?'Lines still at HEAD after 7 days, allocated by spend share (settled only).':'满 7 天后仍在 HEAD 的留存行，按花费占比分摊（仅已定案部分）。',
    en?'Added lines younger than 7 days, survival still pending.':'不满 7 天的新增行，留存仍待定。',
    en?'Settled surviving lines divided by settled spend; “—” when nothing is settled yet.':'已定案留存行 ÷ 已定案花费；尚无已定案数据时显示“—”。',
    en?'Share of the session rework tax; low-sample rows are not ranked.':'该行分摊的返工税；样本少的行不参与排名。',
  ];
  thead.innerHTML='<tr>'+head.map((label,i)=>'<th'+(i?' class=num':'')+' title="'+esc(titles[i]||'')+'">'+esc(label)+'</th>').join('')+'</tr>';
  const rows=valueComparisonRows();
  if(!rows.length){
    tbody.innerHTML='<tr><td colspan=9 class=dim>'+(en?'No measurable models or tools in this range.':'该范围没有可统计的模型或工具产出。')+'</td></tr>';
  }else{
    tbody.innerHTML=rows.map(row=>{
      const name=valueMode==='source'?costSourceLabel(row.source):pretty(row.model);
      const low=!!row.low_sample;
      const per=Number(row.settled_cost)>0?valueNum(row.retained_per_dollar,1):'—';
      const badge=low?' <span class=value-badge>'+(en?'low sample':'样本少')+'</span>':'';
      const aliases=valueMode==='source'||!Array.isArray(row.aliases)?[]:row.aliases.filter(a=>typeof a==='string'&&a);
      const merged=aliases.length?(en?'Includes other spellings of the same model: ':'包含同一模型的其他写法：')+aliases.join(', '):'';
      const cellTitle=merged?tooltip+'\n'+merged:tooltip;
      const mergedMark=aliases.length?' <span class=value-merged data-aliases="'+esc(aliases.join(', '))+'">+'+aliases.length+'</span>':'';
      return '<tr'+(low?' class=value-low':'')+'>'
        +'<td title="'+esc(cellTitle)+'">'+esc(name)+mergedMark+badge+'</td>'
        +'<td class=num>'+fmt(row.sessions)+'</td>'
        +'<td class=num>'+valueMoney(row.cost)+'</td>'
        +'<td class=num>'+valueNum(row.commits)+'</td>'
        +'<td class=num>'+valueNum(row.added)+'</td>'
        +'<td class=num>'+valueNum(row.surviving)+'</td>'
        +'<td class=num>'+valueNum(row.pending_added)+'</td>'
        +'<td class=num>'+per+'</td>'
        +'<td class=num>'+valueMoney(row.rework_tax)+'</td>'
        +'</tr>';
    }).join('');
  }
  const note=document.getElementById('value-note');
  if(note)note.textContent=en
    ?'Ranked by settled retained lines per $1; low-sample rows (fewer than 3 sessions or under $1 settled spend) sit below the ranking. Commits outside every session are not attributable to a model or tool.'
    :'按每 $1 已定案留存行排序；样本少（少于 3 个会话或已定案花费低于 $1）的行排在排名之外。不属于任何会话的手工提交无法归到模型或工具。';
  const foot=document.getElementById('value-foot');
  if(foot)foot.textContent=tooltip;
  syncAllToolsBadges();
}
document.querySelectorAll('[data-value-mode]').forEach(button=>{
  button.addEventListener('click',()=>{const mode=button.dataset.valueMode;if(mode!==valueMode){valueMode=mode;renderValueComparison();}});
});

/* ---- Task cost from agent-taskboard (optional, #40) ---- */
function renderTaskCost(){
  const section=document.getElementById('section-tasks');
  if(!section)return;
  const en=dashboardLanguage==='en';
  const block=DATA.outcomes&&DATA.outcomes.tasks;
  section.hidden=!block;
  if(!block)return;
  const placeholder=section.querySelector(':scope > .lazy-placeholder');
  if(placeholder)placeholder.remove();
  section.classList.remove('lazy-pending');
  section.setAttribute('aria-busy','false');
  const loading=!!block.loading;
  const loadingEl=document.getElementById('task-loading');
  if(loadingEl){
    loadingEl.hidden=!loading;
    loadingEl.textContent=loading
      ?(block.available?(en?'Refreshing atb in the background…':'正在后台刷新 atb…'):(en?'Reading atb…':'正在读取 atb…'))
      :'';
  }
  const thead=document.getElementById('task-thead'),tbody=document.getElementById('task-tbody');
  const top=document.getElementById('task-top'),foot=document.getElementById('task-foot');
  if(!thead||!tbody||!top||!foot)return;
  const head=en?['Agent','Tasks','Merged','Avg spend','Median','Rework','Avg tokens','No session']
              :['Agent','任务','已合并','均花费','中位','返工率','均 token','无会话'];
  thead.innerHTML='<tr>'+head.map((label,index)=>'<th'+(index?' class=num':'')+'>'+esc(label)+'</th>').join('')+'</tr>';
  const visibleAgents=(Array.isArray(block.agents)?block.agents:[]).filter(row=>{
    if(!row)return false;
    const src=atbAgentSource(row.agent);
    return !src||!isSourceHidden(src);
  });
  if(!block.available||!visibleAgents.length){
    tbody.innerHTML='<tr><td colspan=8 class=dim>'+(en?'No atb task data in this range.':'该范围没有 atb 任务数据。')+'</td></tr>';
    top.innerHTML='';foot.textContent='';return;
  }
  tbody.innerHTML=visibleAgents.map(row=>'<tr>'
    +'<td>'+esc(row.agent)+'</td>'
    +'<td class=num>'+fmt(row.tasks)+'</td>'
    +'<td class=num>'+fmt(row.merged_tasks)+'</td>'
    +'<td class=num>'+valueMoney(row.avg_cost_merged)+'</td>'
    +'<td class=num>'+valueMoney(row.median_cost_merged)+'</td>'
    +'<td class=num>'+valueNum(row.rework_rate*100)+'%</td>'
    +'<td class=num>'+human(row.avg_tokens)+'</td>'
    +'<td class=num>'+fmt(row.unmatched_tasks)+'</td>'
    +'</tr>').join('');
  const rawTasks=Array.isArray(block.tasks)&&block.tasks.length?block.tasks:(Array.isArray(block.top_tasks)?block.top_tasks:[]);
  const tasks=rawTasks.filter(task=>{
    if(!task)return false;
    const src=atbAgentSource(task.agent);
    return !src||!isSourceHidden(src);
  }).slice(0,5);
  top.innerHTML=tasks.length
    ?'<div class=task-top-head>'+(en?'Top 5 tasks by spend':'花费最高的 5 个任务')+'</div>'
      +tasks.map((task,index)=>'<div class=task-top-row>'
        +'<span class=task-rank>'+(index+1)+'</span>'
        +'<span class=task-name title="'+esc(task.title||task.id)+'">'+esc(task.title||task.id)+'</span>'
        +'<span class=task-agent>'+esc(task.agent)+'</span>'
        +'<span class=num>'+valueMoney(task.cost)+'</span>'
        +'<span class=num>'+human(task.tokens)+' tk</span>'
        +'<span class=task-flags>'+esc((task.merged?(en?'merged':'已合并'):(en?'unmerged':'未合并'))
          +(task.rework_count?' · '+esc(en?('rework '+task.rework_count):('返工 '+task.rework_count)):''))+'</span>'
        +'</div>').join('')
    :'';
  const evidence=block.evidence||{};
  foot.textContent=en
    ?`From agent-taskboard. Segments by evidence: worktree ${evidence.worktree||0} · command ${evidence.command||0} · time_window ${evidence.time_window||0} (fallback, lowest confidence).`
    :`数据来自 agent-taskboard。会话段证据：worktree ${evidence.worktree||0} · command ${evidence.command||0} · time_window ${evidence.time_window||0}（兜底，可信度最低）。`;
}
function briefTaskTip(en){
  const block=DATA.outcomes&&DATA.outcomes.tasks;
  if(!block||!block.available||!Array.isArray(block.agents))return null;
  const agents=block.agents.filter(row=>{
    if(!row)return false;
    const src=atbAgentSource(row.agent);
    return !src||!isSourceHidden(src);
  });
  const merged=agents.reduce((sum,row)=>sum+(Number(row.merged_tasks)||0),0);
  if(merged<3)return null;
  const ranked=agents.filter(row=>Number(row.merged_tasks)>0)
    .slice().sort((a,b)=>Number(b.avg_rework)-Number(a.avg_rework)
      ||Number(b.rework_rate)-Number(a.rework_rate));
  const worst=ranked[0];
  if(!worst)return null;
  const reworks=Number(worst.avg_rework).toFixed(1);
  const cost=valueMoney(worst.avg_cost_merged);
  return en
    ?`Watch: ${worst.agent} tasks average ${reworks} reworks; a merged task averages ${cost}.`
    :`关注：${worst.agent} 的任务平均返工 ${reworks} 次，单个任务平均 ${cost}。`;
}

const DEST_PAGE_SIZE=12;
const destState={sig:null,page:0,model:null,view:'cards'};
function destTitle(sid,label){const l=String(label==null?'':label).trim();return {text:l||'未命名会话',untitled:!l};}
function shortSid(sid){const v=String(sid==null?'':sid);if(!v)return '';if(/^(Session|Project)-/.test(v))return v;return v.length>10?v.slice(0,10)+'…':v;}
function destContext(sid){return DATA.session_context&&DATA.session_context[sid]?DATA.session_context[sid]:null;}
function destinationData(){
  const fd=focusDays(),days=fd?[...fd]:Object.keys(DATA.day_details||{}),pm={},ms={};
  days.forEach(day=>{const f=DATA.day_details&&DATA.day_details[day]?DATA.day_details[day].flow:null;if(!f)return;
    (f.project_model||[]).forEach(x=>{if(!state.models.has(x[2]))return;const k=x[1]+'::'+x[2],v=pm[k]||[x[0],x[1],x[2],0];v[3]+=x[3]||0;pm[k]=v;});
    (f.model_session||[]).forEach(x=>{if(!state.models.has(x[0]))return;const k=x[0]+'::'+x[2],v=ms[k]||[x[0],x[1],x[2],0];v[3]+=x[3]||0;ms[k]=v;});});
  const pml=Object.values(pm).filter(x=>x[3]>0),msl=Object.values(ms).filter(x=>x[3]>0),projById={};
  pml.forEach(x=>{const p=projById[x[1]]||(projById[x[1]]={id:x[1],name:x[0]||x[1],total:0,models:{}});p.total+=x[3];p.models[x[2]]=(p.models[x[2]]||0)+x[3];});
  const projects=Object.values(projById).sort((a,b)=>b.total-a.total||String(a.name).localeCompare(String(b.name)));
  const pmTot={},msTot={};pml.forEach(x=>pmTot[x[2]]=(pmTot[x[2]]||0)+x[3]);msl.forEach(x=>msTot[x[0]]=(msTot[x[0]]||0)+x[3]);
  const modelTotals={};new Set(Object.keys(pmTot).concat(Object.keys(msTot))).forEach(m=>{modelTotals[m]=Math.max(pmTot[m]||0,msTot[m]||0);});
  const models=sortedModels(modelTotals).map(e=>e[0]).filter(m=>state.models.has(m)),sessById={};
  msl.forEach(x=>{const ss=sessById[x[2]]||(sessById[x[2]]={id:x[2],label:'',total:0,models:{}});ss.total+=x[3];ss.models[x[0]]=(ss.models[x[0]]||0)+x[3];if(!ss.label&&x[1])ss.label=x[1];});
  const sessions=Object.values(sessById).sort((a,b)=>b.total-a.total||destTitle(a.id,a.label).text.localeCompare(destTitle(b.id,b.label).text));
  return {projects,models,modelTotals,sessions,pml,msl,flows:pml.length+msl.length};
}
function computeDestinations(){
  const sig=String(DATA.generated||'')+'|'+(DATA.snapshot&&DATA.snapshot.id?DATA.snapshot.id:'')+'|'+stateKey();
  if(destState.sig!==sig){destState.sig=sig;destState.page=0;destState.model=null;}
  const data=destinationData();
  if(destState.model&&data.models.indexOf(destState.model)<0){destState.model=null;destState.page=0;}
  const filtered=destState.model?data.sessions.filter(x=>x.models[destState.model]):data.sessions,filteredTotal=sumWhere(filtered,x=>x.total),pageCount=Math.max(1,Math.ceil(filtered.length/DEST_PAGE_SIZE));
  destState.page=Math.min(Math.max(0,destState.page),pageCount-1);
  const start=destState.page*DEST_PAGE_SIZE,pageSessions=filtered.slice(start,start+DEST_PAGE_SIZE),pageTotal=sumWhere(pageSessions,x=>x.total);
  return {data,filtered,filteredTotal,pageCount,start,pageSessions,pageTotal,outsideTotal:filteredTotal-pageTotal,model:destState.model,view:destState.view,page:destState.page};
}
function scopedReuseRows(){
  const key='reuserows|'+stateKey();
  return memoDerived(key,()=>{
    const info=rangeInfo();
    if(!info.since)return effectiveReuseRows(state.gran);
    const buckets=new Map();
    effectiveReuseRows('day').forEach(([day,byModel])=>{
      if(!dayInRange(day,info))return;
      const period=projectPeriod(day,state.gran);
      let bucket=buckets.get(period);
      if(!bucket){bucket=[period,{}];buckets.set(period,bucket);}
      Object.entries(byModel||{}).forEach(([model,values])=>{
        const target=bucket[1][model]||(bucket[1][model]=[0,0,0,0,0]);
        (values||[]).forEach((value,index)=>{target[index]=(target[index]||0)+(Number(value)||0);});
      });
    });
    return [...buckets.values()].sort((a,b)=>a[0].localeCompare(b[0]));
  });
}
function selectedReuseRows(){
  const activeModels=effectiveActiveModelSet();
  return scopedReuseRows().map(([period,byModel])=>{const parts=[0,0,0,0,0];Object.entries(byModel||{}).forEach(([m,v])=>{if(activeModels.has(m))v.forEach((n,i)=>parts[i]+=n||0);});return [period,...parts];});
}
function renderReuseRiver(){
  const rows=selectedReuseRows(),svg=document.getElementById('reuse-chart'),panel=document.getElementById('reuse-panel'),selectedTotal=sumWhere(rows,r=>sumList(r.slice(1)));
  if(!rows.length||!selectedTotal){svg.innerHTML='';document.getElementById('reuse-summary').textContent='0 Token';panel.innerHTML=contextEmptyHTML('reuse');return;}
  let data=state.focusPeriod?rows.filter(r=>r[0]===state.focusPeriod):rows;if(data.length===1)data=[data[0],data[0]];
  const W=1080,H=300,pad=34,plotW=W-pad*2,plotH=H-60,series=[1,2,3,4,5],colors=effectiveTheme()==='dark'?['#0A84FF','#5E5CE6','#64D2FF','#BF5AF2','#48484A']:['#5b8def','#f472b6','#14b8a6','#a78bfa','#94a3b8'],labels=['Fresh Input','Output','Cache Read','Cache Write','Other'];
  const totals=data.map(r=>series.reduce((a,i)=>a+(r[i]||0),0)),max=Math.max(1,...totals),step=plotW/Math.max(1,data.length-1);let lower=Array(data.length).fill(0),parts=['<defs>'];colors.forEach((c,i)=>parts.push('<linearGradient id="reuse-g-'+i+'" x1="0" y1="0" x2="0" y2="1"><stop stop-color="'+c+'" stop-opacity=".72"/><stop offset="1" stop-color="'+c+'" stop-opacity=".16"/></linearGradient>'));parts.push('</defs>');
  for(let g=0;g<=3;g++){const y=24+plotH*g/3;parts.push('<line class="reuse-grid" x1="'+pad+'" y1="'+y+'" x2="'+(W-pad)+'" y2="'+y+'"/>');}
  series.forEach((idx,si)=>{const upper=data.map((r,i)=>lower[i]+(r[idx]||0)),top=upper.map((v,i)=>(pad+i*step).toFixed(1)+','+(24+plotH-v/max*plotH).toFixed(1)),bottom=lower.map((v,i)=>(pad+i*step).toFixed(1)+','+(24+plotH-v/max*plotH).toFixed(1)).reverse(),d='M'+top.join(' L')+' L'+bottom.join(' L')+' Z';parts.push('<path class="reuse-area" d="'+d+'" fill="url(#reuse-g-'+si+')" opacity=".86"><title>'+labels[si]+'</title></path>');lower=upper;});
  const original=state.focusPeriod?rows.filter(r=>r[0]===state.focusPeriod):rows,hitW=plotW/Math.max(1,original.length);original.forEach((r,i)=>parts.push('<rect class="reuse-hit" data-i="'+i+'" tabindex="'+(i===original.length-1?'0':'-1')+'" role="button" aria-label="'+esc(fmtLabel(r[0],state.gran))+' Token 构成" x="'+(pad+i*hitW).toFixed(1)+'" y="20" width="'+Math.max(.5,hitW).toFixed(1)+'" height="'+(plotH+12)+'"/>'));
  parts.push('<line class="reuse-cursor" id="reuse-cursor" x1="-1" y1="20" x2="-1" y2="'+(24+plotH)+'"/>');svg.innerHTML=parts.join('');
  const totalAll=sumWhere(original,r=>sumList(series.map(i=>r[i]))),cacheAll=sumWhere(original,r=>r[3]||0);document.getElementById('reuse-summary').textContent='缓存复用 '+pct(cacheAll,totalAll);
  const hits=[...svg.querySelectorAll('.reuse-hit')],pointStep=plotW/Math.max(1,original.length-1),inspect=i=>{const r=original[i];if(!r)return;hits.forEach((h,j)=>h.setAttribute('tabindex',j===i?'0':'-1'));const x=original.length===1?pad+plotW/2:pad+i*pointStep,c=document.getElementById('reuse-cursor');c.setAttribute('x1',x);c.setAttribute('x2',x);panel.textContent=fmtLabel(r[0],state.gran)+' · Fresh '+human(r[1])+' · Output '+human(r[2])+' · Read '+human(r[3])+' · Write '+human(r[4])+' · Other '+human(r[5]);};
  hits.forEach((hit,i)=>{hit.addEventListener('pointerenter',()=>inspect(i));hit.addEventListener('click',()=>inspect(i));hit.addEventListener('focus',()=>inspect(i));hit.addEventListener('keydown',e=>{if(e.key==='ArrowLeft'||e.key==='ArrowRight'){e.preventDefault();const next=Math.max(0,Math.min(hits.length-1,i+(e.key==='ArrowRight'?1:-1)));inspect(next);hits[next].focus();}});});if(original.length)inspect(original.length-1);
}


function destModelChip(m,total,active){
  const label=pretty(m),c=modelColor(m);
  return '<button type=button class="dest-chip'+(active?' is-active':'')+'" aria-pressed="'+(active?'true':'false')+'" data-dest-model="'+esc(m)+'" title="'+esc(label)+'"'+dataSignalAttrs('model',m,label,total,'flow',false)+'><span class=dest-dot style="--mc:'+c+'"></span><span class=dest-mname>'+esc(label)+'</span></button>';
}
function destModelBars(models,max){
  return Object.entries(models).sort((a,b)=>b[1]-a[1]).map(([m,v])=>'<span class=dest-mbar style="--mc:'+modelColor(m)+'" title="'+esc(pretty(m))+' · '+fmt(v)+' Token"><i style="height:'+Math.max(10,Math.round(v/max*100))+'%"></i></span>').join('');
}
function destProjectRow(p){
  const label=p.name||p.id,names=Object.keys(p.models),max=Math.max(1,...names.map(m=>p.models[m]));
  return '<li class=dest-project data-flow-models="'+esc(names.join(','))+'">'
    +'<button type=button class=dest-project-open'+dataSignalAttrs('project',p.id,label,p.total,'flow')+'>'
    +'<span class=dest-project-name>'+esc(label)+'</span>'
    +'<span class=dest-project-marks>'+destModelBars(p.models,max)+'</span></button>'
    +'<span class=dest-project-total>'+human(p.total)+' tk</span>'
    +'<button type=button class=dest-trail data-dest-trail-project="'+esc(p.id)+'">'+esc('寻迹')+'</button></li>';
}
function destSessionCard(ss){
  const t=destTitle(ss.id,ss.label),c=destContext(ss.id),names=Object.keys(ss.models),label=t.text,meta=[];
  if(c&&(c.p||c.pm))meta.push('<span class=dest-tag-label>'+esc('会话背景（报告范围）')+'</span>');
  if(c){
    if(c.p)meta.push('<span class=dest-tag>'+esc(c.p)+'</span>');
    if(c.pm)meta.push('<span class=dest-tag>'+esc('跨多项目')+'</span>');
    if(Array.isArray(c.s)&&c.s.length)meta.push('<span class=dest-tag>'+esc(c.s.join(' · '))+'</span>');
    if(c.d0||c.d1){const a=c.d0||c.d1,b=c.d1||c.d0;meta.push('<span class=dest-tag>'+esc(a===b?a:a+' ~ '+b)+'</span>');}
  }
  if(!meta.length)meta.push('<span class=dest-tag>'+esc(names.map(pretty).join(' · '))+'</span>');
  return '<li class=dest-session data-flow-models="'+esc(names.join(','))+'">'
    +'<button type=button class=dest-card-open'+dataSignalAttrs('session',ss.id,label,ss.total,'flow')+'>'
    +'<span class=dest-session-title>'+esc(label)+'</span>'
    +'<span class=dest-sid title="'+esc(ss.id)+'">'+esc(shortSid(ss.id))+'</span>'
    +'<span class=dest-meta>'+meta.join('')+'</span>'
    +'<span class=dest-cardfoot><span class=dest-usage-val>'+human(ss.total)+' tk</span></span></button>'
    +'<button type=button class=dest-replay data-dest-replay="'+esc(ss.id)+'" data-dest-replay-label="'+esc(label)+'">'+esc('回放')+'</button></li>';
}
function destTable(c){
  const rows=c.filtered.map(ss=>{const t=destTitle(ss.id,ss.label),ctx=destContext(ss.id),proj=ctx&&ctx.p?ctx.p:'',src=ctx&&Array.isArray(ctx.s)?ctx.s.join(' · '):'',a=ctx?ctx.d0:null,b=ctx?ctx.d1:null,span=a||b?((a||b)===(b||a)?(a||b):(a||b)+' ~ '+(b||a)):'';
    return '<tr><td>'+esc(t.text)+(t.untitled?' <span class=dest-sid title="'+esc(ss.id)+'">'+esc(shortSid(ss.id))+'</span>':'')+'</td><td>'+esc(proj)+'</td><td>'+esc(src)+'</td><td>'+esc(span)+'</td><td class=dest-num>'+fmt(ss.total)+'</td><td><button type=button class=dest-replay data-dest-replay="'+esc(ss.id)+'" data-dest-replay-label="'+esc(t.text)+'">'+esc('回放')+'</button></td></tr>';});
  return '<div class=dest-tablewrap><table class=dest-table><caption>'+esc('完整会话集合（当前范围与筛选，不分页）')+'</caption><thead><tr><th>'+esc('会话')+'</th><th>'+esc('项目背景')+'</th><th>'+esc('来源')+'</th><th>'+esc('活动日期')+'</th><th>'+esc('用量')+'</th><th>'+esc('回放')+'</th></tr></thead><tbody>'+rows.join('')+'</tbody></table></div>';
}
function updateDestPanel(){
  const panel=document.getElementById('flow-panel');if(!panel)return;
  const sig=effectiveSignal();
  if(sig){const ev=resolveSignalEvidence(sig),type=signalTypeLabel(sig.type);panel.innerHTML='<b>'+esc(type)+' · '+esc(sig.label)+'</b><span>'+(Number.isFinite(ev.total)?fmt(ev.total)+' Token · 点击 Pin 到 Signal Dock':'本地上下文')+'</span>';return;}
  panel.innerHTML='<b>'+esc('用量去向')+'</b><span>'+esc('悬停或聚焦项目/模型/会话查看证据；点击可锁定到 Signal Dock，或打开会话回放。')+'</span>';
}
function bindFlowRoving(container){
  if(!container||container.dataset.rovingBound)return;
  container.dataset.rovingBound='1';
  container.addEventListener('keydown',e=>{
    if(!['ArrowDown','ArrowUp','ArrowLeft','ArrowRight','Home','End'].includes(e.key))return;
    const items=[...container.querySelectorAll('.dest-row, .dest-chip, button[data-signal-type]')].filter(el=>!el.disabled&&el.offsetParent!==null);
    const idx=items.indexOf(document.activeElement);
    if(idx<0||!items.length)return;
    let next=idx;
    if(e.key==='ArrowDown'||e.key==='ArrowRight')next=(idx+1)%items.length;
    else if(e.key==='ArrowUp'||e.key==='ArrowLeft')next=(idx-1+items.length)%items.length;
    else if(e.key==='Home')next=0;
    else if(e.key==='End')next=items.length-1;
    if(next!==idx){e.preventDefault();items[next].focus();}
  });
}
function renderFlow(){
  const root=document.getElementById('flow-map');bindFlowRoving(root);
  if(!root)throw new Error('destinations: #flow-map container missing');
  const c=computeDestinations(),d=c.data;
  root.classList.toggle('dest-view-table',c.view==='table');
  if(!d.projects.length&&!d.sessions.length){
    root.innerHTML='<div class=dest-empty>'+esc('当前筛选没有会话')+'</div>';
    document.getElementById('flow-stats').innerHTML='<span>0 个项目</span><span>0 个模型</span><span>0 个会话</span><span>0 条真实流向</span>';
    document.getElementById('flow-panel').innerHTML=contextEmptyHTML('flow');
    return;
  }
  const parts=[];
  parts.push('<div class=dest-toolbar><div class=dest-legend role=group aria-label="'+esc('模型图例，点击聚焦会话')+'">');
  parts.push('<button type=button class="dest-chip'+(c.model?'':' is-active')+'" aria-pressed="'+(c.model?'false':'true')+'" data-dest-model="">'+esc('全部模型')+'</button>');
  d.models.forEach(m=>parts.push(destModelChip(m,d.modelTotals[m]||0,c.model===m)));
  parts.push('</div><div class=dest-viewswitch role=group aria-label="'+esc('视图切换')+'">');
  parts.push('<button type=button data-dest-view="cards" aria-pressed="'+(c.view==='cards')+'">'+esc('卡片视图')+'</button>');
  parts.push('<button type=button data-dest-view="table" aria-pressed="'+(c.view==='table')+'">'+esc('表格视图')+'</button>');
  parts.push('</div></div>');
  if(c.model)parts.push('<div class=dest-filter-note>'+esc('已聚焦 ')+'<b>'+esc(pretty(c.model))+'</b>'+esc('（仅本模块会话）')+'<button type=button data-dest-model="">'+esc('全部模型')+'</button></div>');
  parts.push('<div class=dest-col><h3 class=dest-colh>'+esc('项目与模型概览')+'</h3><ul class=dest-projects>');
  d.projects.forEach(p=>parts.push(destProjectRow(p)));
  parts.push('</ul></div>');
  parts.push('<div class=dest-col><h3 class=dest-colh>'+esc('会话')+'</h3><ul class=dest-sessions>');
  if(!c.pageSessions.length)parts.push('<li class=dest-empty>'+esc('当前筛选没有会话')+'</li>');
  c.pageSessions.forEach(ss=>parts.push(destSessionCard(ss)));
  parts.push('</ul></div>');
  parts.push('<div class=dest-pager><button type=button data-dest-page="prev"'+(c.page<=0?' disabled':'')+'>'+esc('上一页')+'</button><span class=dest-pagecount>'+esc('第 '+(c.page+1)+' / '+c.pageCount+' 页 · 共 '+c.filtered.length+' 个会话')+'</span><button type=button data-dest-page="next"'+(c.page>=c.pageCount-1?' disabled':'')+'>'+esc('下一页')+'</button></div>');
  parts.push('<div class=dest-usage>'+esc('本页 '+c.pageSessions.length+' 个会话 · '+fmt(c.pageTotal)+' Token（精确，仅当前页）；其余 '+(c.filtered.length-c.pageSessions.length)+' 个会话 · '+fmt(c.outsideTotal)+' Token（精确，页外）。')+'</div>');
  if(c.view==='table')parts.push(destTable(c));
  root.innerHTML=parts.join('');
  document.getElementById('flow-stats').innerHTML='<span>'+d.projects.length+' 个项目</span><span>'+d.models.length+' 个模型</span><span>'+d.sessions.length+' 个会话（范围内全部）</span><span>'+d.flows+' 条真实流向</span>';
  updateDestPanel();
}
function destTheme(){const t=document.documentElement.dataset.theme||'auto';return t==='dark'||(t!=='light'&&window.matchMedia('(prefers-color-scheme: dark)').matches);}
function saveFlowSVG(){
  const c=computeDestinations(),d=c.data,L=(zh,en)=>dashboardLanguage==='en'?en:zh;
  if(!d.projects.length&&!d.sessions.length){toast('当前筛选没有可导出的会话');return;}
  const dark=destTheme(),bg=dark?themeToken('--bg','#000000'):'#ffffff',fg=dark?themeToken('--ink','#F5F5F7'):'#1b2333',mut=dark?themeToken('--muted','#98989D'):'#5a6478';
  const W=960,pad=26,lineH=17;let y=pad;const out=[];
  const line=(t,o={})=>{const fs=o.fs||12,max=o.max||Math.max(8,Math.floor((W-pad*2)/(fs*0.62)));let v=String(t==null?'':t);do{out.push('<text x="'+(o.x!=null?o.x:pad)+'" y="'+y+'" font-size="'+fs+'" font-weight="'+(o.bold?700:400)+'" fill="'+(o.fill||fg)+'">'+esc(v.slice(0,max))+'</text>');v=v.slice(max);if(v)y+=lineH;}while(v);y+=lineH;};
  line(L('用量去向 · 项目 / 模型 / 会话','Token destinations · Projects / Models / Sessions'),{fs:16,bold:true});
  line(L('范围 ','Range ')+(state.focusPeriod||L('当前粒度全景','current granularity overview'))+L(' · 粒度 ',' · granularity ')+state.gran+L(' · 模型 ',' · models ')+(state.models.size===DATA.models.length?L('全部','all'):[...state.models].map(pretty).join(', '))+(c.model?L(' · 本模块聚焦 ',' · module focus ')+pretty(c.model):''),{fill:mut,fs:11.5});
  line(L('生成于 ','Generated ')+String(DATA.generated||''),{fill:mut,fs:11.5});
  y+=4;line(L('项目与模型概览','Projects & models'),{bold:true,fs:13});
  d.projects.forEach(p=>line('• '+(p.name||p.id)+' — '+fmt(p.total)+' Token'+(Object.keys(p.models).length?' · '+L('模型','models')+' '+Object.keys(p.models).map(pretty).join(', '):''),{fs:11.5}));
  d.models.forEach(m=>line('  – '+pretty(m)+' — '+fmt(d.modelTotals[m]||0)+' Token',{fs:11.5,fill:mut}));
  y+=4;line(L('当前页会话（第 ','Current page sessions (page ')+(c.page+1)+' / '+c.pageCount+L(' 页，共 ',' , ')+c.filtered.length+L(' 个会话）',' sessions total)'),{bold:true,fs:13});
  if(!c.pageSessions.length)line(L('（当前页无会话）','(no sessions on this page)'),{fill:mut,fs:11.5});
  c.pageSessions.forEach(ss=>{const t=destTitle(ss.id,ss.label);line('• '+(t.untitled?L('未命名会话','Untitled session'):t.text)+' — '+fmt(ss.total)+' Token',{fs:11.5});});
  y+=4;line(L('注意：仅导出当前页会话，不是全部会话；完整集合请见页面表格视图。','Note: only the current page sessions are exported, not all sessions; see the on-page table view for the full set.'),{fill:mut,fs:11});
  const H=y+pad,svg='<svg xmlns="http://www.w3.org/2000/svg" width="'+W+'" height="'+H+'" viewBox="0 0 '+W+' '+H+'"><rect width="'+W+'" height="'+H+'" fill="'+bg+'"/>'+out.join('')+'</svg>';
  const a=document.createElement('a');a.href=URL.createObjectURL(new Blob(['<?xml version="1.0"?>\n'+svg],{type:'image/svg+xml'}));a.download='token-destinations-'+state.gran+(state.focusPeriod?'-'+state.focusPeriod:'')+(c.page?'-p'+(c.page+1):'')+'.svg';a.click();setTimeout(()=>URL.revokeObjectURL(a.href),1000);toast('去向概览已导出为 SVG');
}
document.getElementById('flow-save').addEventListener('click',saveFlowSVG);
document.getElementById('flow-map').addEventListener('click',event=>{
  const m=event.target.closest('[data-dest-model]');if(m){destState.model=m.dataset.destModel||null;destState.page=0;renderFlow();return;}
  const v=event.target.closest('[data-dest-view]');if(v){destState.view=v.dataset.destView;renderFlow();return;}
  const p=event.target.closest('[data-dest-page]');if(p){if(p.disabled)return;destState.page+=(p.dataset.destPage==='next'?1:-1);renderFlow();return;}
  const g=event.target.closest('[data-dest-trail-project]');if(g){openTrailProject(g.dataset.destTrailProject);return;}
  const r=event.target.closest('[data-dest-replay]');if(r){openReplay(r.dataset.destReplay,r.dataset.destReplayLabel||'');return;}
});

function dataCommands(){
  const days=DATA.day||[],top=[...days].sort((a,b)=>b.total-a.total)[0],h=DATA.hourly||[],peak=peakHourOf(h),mt=modelTotals(days);
  const out=[];if(top)out.push({ic:'🔍',t:'最高 Token 日 · '+top.period+' · '+human(top.total),k:'数据',run:()=>{setGran('day');setTimeout(()=>toggleFocus(top.period),30);}});if(peak>=0)out.push({ic:'🌙',t:'最活跃时刻 · '+String(peak).padStart(2,'0')+':00 · '+human(h[peak]),k:'数据',run:()=>document.getElementById('section-rhythm').scrollIntoView({behavior:scrollBehavior()})});sortedModels(mt).forEach(([m,v])=>out.push({ic:'🤖',t:pretty(m)+' · '+human(v)+' · '+(v/sumList(Object.values(mt))*100).toFixed(1)+'%',k:'模型',run:()=>setModels([m],'Solo · '+pretty(m))}));return out;
}
function secretCommand(q){
  q=q.trim().toLowerCase();
  const secrets={
    'whoami':()=>{const x=shareStats();toast((x.peak<6||x.peak>=22?'午夜航行型':'日光构筑型')+'开发者 · '+x.dom+' · '+Math.round(x.cache*100)+'% 缓存',4200);},
    '42':()=>toast('宇宙终极答案是 42，但你的答案是 '+human(lastTotal)+' Token。',4200),
    'coffee':()=>toast('你的 Token 大约够续命 '+fmt(Math.round(lastTotal/250000))+' 杯程序员美式 ☕',4200),
    'sudo':()=>toast('权限不足：算力宇宙拒绝 root 接管。'),
    'rm -rf':()=>toast('操作已拦截。你的 '+fmt((_ach||getBadgeData()).got)+' 枚成就松了一口气。',4200),
    'matrix':()=>{document.body.style.filter='hue-rotate(75deg) saturate(1.5)';toast('Wake up, developer…');setTimeout(()=>document.body.style.filter='',2600);},
    'midnight':()=>{const h=DATA.hourly||[];toast('深夜共留下 '+human(nightTokens(h))+' Token。',4200);},
    'receipt':()=>openShare('receipt'),'passport':()=>openShare('passport'),'flow':()=>scrollToSection('section-flow'),'orbit':()=>scrollToSection('section-flow'),'city':()=>scrollToSection('section-flow')
  };if(secrets[q]){closePalette();setTimeout(secrets[q],80);return true;}return false;
}

function scrollToSection(id){
  const el=document.getElementById(id);if(!el)return;
  digOpen(id);
  for(const card of document.querySelectorAll('[data-lazy]')){
    if(card!==el&&!(card.compareDocumentPosition(el)&Node.DOCUMENT_POSITION_FOLLOWING))continue;
    const name=card.dataset.lazy;
    if(name){lazyState[name]=Object.assign({},lazyState[name],{visible:true});if(lazyState[name].dirty||!lazyState[name].rendered)renderLazy(name,true);}
  }
  if(id==='section-top')document.getElementById('top-details').open=true;
  el.scrollIntoView({behavior:scrollBehavior(),block:'start'});
}
function initSectionDock(){
  const dock=document.getElementById('section-dock');dock.addEventListener('click',e=>{const b=e.target.closest('button[data-target]');if(b)scrollToSection(b.dataset.target);});
  const mark=id=>dock.querySelectorAll('button[data-target]').forEach(b=>{const on=b.dataset.target===id;b.classList.toggle('on',on);if(on)b.setAttribute('aria-current','location');else b.removeAttribute('aria-current');});
  if('IntersectionObserver'in window){const obs=new IntersectionObserver(entries=>{const hit=entries.filter(x=>x.isIntersecting).sort((a,b)=>b.intersectionRatio-a.intersectionRatio)[0];if(hit)mark(hit.target.id);},{rootMargin:'-18% 0px -65% 0px',threshold:[0,.15,.4]});dock.querySelectorAll('button[data-target]').forEach(b=>{const el=document.getElementById(b.dataset.target);if(el)obs.observe(el);});}
}
initSectionDock();
/* 顶部滚动进度条：随页面滚动填充 */
(function initScrollProgress(){
  const bar=document.getElementById('scroll-progress');if(!bar)return;
  let ticking=false;
  const update=()=>{ticking=false;const h=document.documentElement,max=h.scrollHeight-h.clientHeight;bar.style.width=(max>0?Math.min(100,(h.scrollTop/max)*100):0)+'%';};
  addEventListener('scroll',()=>{if(!ticking){ticking=true;requestAnimationFrame(update);}},{passive:true});
  addEventListener('resize',update);
  update();
})();
document.getElementById('freshness-beacon').addEventListener('click',()=>scrollToSection('section-provenance'));
document.getElementById('status-pulse').addEventListener('click',()=>scrollToSection('section-trend'));
document.getElementById('provenance-copy').addEventListener('click',()=>copyText(provenanceSummary()).then(ok=>toast(ok?'数据体检摘要已复制':'复制失败')));
document.getElementById('prov-capabilities').addEventListener('click',e=>{const b=e.target.closest('[data-cap]');if(!b)return;const item=capabilityInfo().find(x=>x.key===b.dataset.cap);if(!item)return;if(item.status==='off'){toast(capabilityReason(item.key));return;}scrollToSection(item.target);});
function usageStatus(rows){if(rows.length<2)return {label:'—',cls:'',last:rows.length?rows[rows.length-1].total:0,avg:null,delta:null,detail:'至少需要两期数据才能计算状态'};const last=rows[rows.length-1].total,prior=rows.slice(Math.max(0,rows.length-5),-1),avg=sumBy(prior,'total')/Math.max(1,prior.length);if(avg===0){if(last>0)return {label:'升温',cls:'warming',last,avg,delta:null,detail:'此前均值为 0，本期出现新活动'};return {label:'平稳',cls:'steady',last,avg,delta:0,detail:'本期与此前均值均为 0'};}const delta=last/avg-1,label=delta>.12?'升温':delta<-.12?'降温':'平稳',cls=delta>.12?'warming':delta<-.12?'cooling':'steady';return {label,cls,last,avg,delta,detail:'变化 '+(delta>=0?'+':'')+(delta*100).toFixed(1)+'%'};}
function renderStatusPulse(){const el=document.getElementById('status-pulse'),text=document.getElementById('status-text'),preview=scrubRow(),s=usageStatus(preview?[preview]:selectedRows(true));el.classList.remove('warming','steady','cooling','scrub-preview');if(preview){el.classList.add('scrub-preview');text.textContent='预览 '+fmtLabel(preview.period,state.gran);el.title=trendPreviewCopy(preview)+' · 尚未提交';return;}if(s.cls)el.classList.add(s.cls);text.textContent='状态 '+s.label;el.title=s.avg===null?s.detail+' · 点击查看趋势':'最后一期 '+fmt(s.last)+' Token；此前均值 '+fmt(s.avg)+'；'+s.detail+' · 点击查看趋势';}

/* ---- 命令面板 Cmd+K ---- */
function cmdActions(){ return [
  {ic:'⌁',t:(trailState.open?'继续':'开始')+' · 数据寻迹',k:'I',run:()=>openDataTrail(document.getElementById('trail-open'))},
  {ic:'◎',t:'跳转 · 总览',k:'',run:()=>scrollToSection('section-overview')},
  {ic:'¥',t:'跳转 · 费用账本',k:'',run:()=>scrollToSection('section-cost')},
  {ic:'⌾',t:'打开 · 单价设置',k:'',run:()=>openCostEditor()},
  {ic:'↗',t:'跳转 · 趋势',k:'',run:()=>scrollToSection('section-trend')},
  {ic:'▦',t:'跳转 · 每日模型',k:'',run:()=>scrollToSection('section-daily-models')},
  {ic:'⌁',t:'跳转 · 数据可信度实验室',k:'',run:()=>scrollToSection('section-provenance')},
  {ic:'✦',t:'跳转 · Token 年鉴',k:'',run:()=>scrollToSection('section-almanac')},
  {ic:'◉',t:'打开 · 数据时间胶囊',k:'',run:()=>{scrollToSection('section-almanac');setTimeout(openAlmanacCapsule,60);}},
  {ic:'▣',t:'跳转 · 项目透镜',k:'',run:()=>scrollToSection('section-project')},
  {ic:'◫',t:'跳转 · 节奏',k:'',run:()=>scrollToSection('section-rhythm')},
  {ic:'▤',t:'跳转 · 工作模式图鉴',k:'',run:()=>scrollToSection('section-modes')},
  {ic:'≈',t:'跳转 · Context Reuse River',k:'',run:()=>scrollToSection('section-reuse')},
  {ic:'≋',t:'跳转 · 用量去向',k:'',run:()=>scrollToSection('section-flow')},
  {ic:'◇',t:'打开 · 成就图鉴',k:'',run:()=>openAchievements()},
  {ic:'№',t:'跳转 · Top',k:'',run:()=>scrollToSection('section-top')},
  {ic:'📅',t:'按日',k:'1',run:()=>setGran('day')},
  {ic:'📆',t:'按周',k:'2',run:()=>setGran('week')},
  {ic:'🗓️',t:'按月',k:'3',run:()=>setGran('month')},
  {ic:'☀️',t:'亮色主题',k:'',run:()=>applyTheme('light')},
  {ic:'🌙',t:'暗色主题',k:'',run:()=>applyTheme('dark')},
  {ic:'🌗',t:'跟随系统主题',k:'T',run:()=>applyTheme('auto')},
  {ic:'⤓',t:'导出 CSV',k:'E',run:exportCSV},
  {ic:'◇',t:'导出 Markdown',k:'',run:exportMarkdown},
  {ic:'◆',t:'下一个数据时刻',k:'',run:()=>{const events=buildMomentEvents();if(!events.length){toast('当前筛选没有可回看的数据时刻');return;}const current=state.focusPeriod||'';focusMomentDay(events.find(event=>event.day>current)?.day||events[0].day);}},
  {ic:'◫',t:'切换幻影对比',k:'',run:togglePinnedCompare},
  {ic:'⧉',t:'复制当前视图链接',k:'',run:copyViewLink},
  {ic:'?',t:'查看快捷键与交互说明',k:'?',run:openHelp},
  {ic:'⚙️',t:'打开模块开关',k:'',run:()=>document.getElementById('mods-btn').click()},
  {ic:'🎉',t:'撒花彩蛋',k:'',run:()=>{confetti();toast('🎉');}}
]; }
let pal={items:[],i:0},paletteOpener=null;
function openPalette(){paletteOpener=document.activeElement;renderPalette('');const scrim=document.getElementById('scrim');scrim.classList.add('open');scrim.setAttribute('aria-hidden','false');setTimeout(()=>document.getElementById('palette-q').focus(),10);}
function closePalette(){const scrim=document.getElementById('scrim');scrim.classList.remove('open');scrim.setAttribute('aria-hidden','true');document.getElementById('palette-q').value='';document.getElementById('palette-q').removeAttribute('aria-activedescendant');const opener=paletteOpener;paletteOpener=null;if(opener&&document.contains(opener))opener.focus();}
function renderPalette(q){
  const ul=document.getElementById('palette-list'),base=[...cmdActions(),...dataCommands()];
  pal.items=base.filter(a=>!q||(a.t+a.ic+a.k).toLowerCase().includes(q.toLowerCase()));pal.i=0;
  ul.replaceChildren();
  if(pal.items.length){
    const fragment=document.createDocumentFragment();
    pal.items.forEach((a,i)=>{
      const li=document.createElement('li'),icon=document.createElement('span');
      li.id='palette-opt-'+i;li.setAttribute('role','option');li.setAttribute('aria-selected',String(i===0));li.dataset.i=String(i);
      icon.className='ic';icon.textContent=a.ic;li.append(icon,document.createTextNode(a.t));
      if(a.k){const key=document.createElement('span');key.className='k';key.textContent=a.k;li.appendChild(key);}
      fragment.appendChild(li);
    });
    ul.appendChild(fragment);
  }else{
    const empty=document.createElement('div');empty.className='empty';empty.textContent='无匹配结果 · 试试 whoami、42、matrix、coffee';ul.appendChild(empty);
  }
  syncPal();
}
function runPalette(i){ const a=pal.items[i]; if(!a) return; closePalette(); setTimeout(a.run,30); }
document.getElementById('palette-q').addEventListener('input',e=>renderPalette(e.target.value));
document.getElementById('palette-q').addEventListener('keydown',e=>{if(e.key==='Enter'&&secretCommand(e.target.value)){e.preventDefault();e.stopImmediatePropagation();}});
document.getElementById('palette-list').addEventListener('click',e=>{ const li=e.target.closest('li'); if(li) runPalette(+li.dataset.i); });
document.getElementById('scrim').addEventListener('click',e=>{ if(e.target.id==='scrim') closePalette(); });
function syncPal(){const input=document.getElementById('palette-q');document.querySelectorAll('#palette-list li').forEach((li,i)=>{const active=i===pal.i;li.classList.toggle('active',active);li.setAttribute('aria-selected',String(active));});if(pal.items.length)input.setAttribute('aria-activedescendant','palette-opt-'+pal.i);else input.removeAttribute('aria-activedescendant');}
document.addEventListener('keydown',e=>{
  if(typeof window.__tkHandleCmdK==='function'&&window.__tkHandleCmdK(e))return;
  if((e.metaKey||e.ctrlKey)&&(e.key==='k'||e.key==='K')){ e.preventDefault(); document.getElementById('scrim').classList.contains('open')?closePalette():openPalette(); return; }
  if(e.key==='Escape'){const modal=activeModal();if(modal){e.preventDefault();if(modal.id==='replay-modal')closeReplay();else if(modal.id==='help-modal')closeHelp();else if(modal.id==='share-modal')closeShare();else if(modal.id==='almanac-modal')closeAlmanacCapsule();else if(modal.id==='ach-modal')closeAchievements();else if(modal.id==='cost-modal')closeCostEditor();return;}}
  const palette=document.getElementById('scrim');if(palette.classList.contains('open')){if(e.key==='Tab'){e.preventDefault();document.getElementById('palette-q').focus();}else if(e.key==='Escape'){e.preventDefault();closePalette();}else if(e.key==='ArrowDown'){e.preventDefault();pal.i=(pal.i+1)%Math.max(1,pal.items.length);syncPal();}else if(e.key==='ArrowUp'){e.preventDefault();pal.i=(pal.i-1+Math.max(1,pal.items.length))%Math.max(1,pal.items.length);syncPal();}else if(e.key==='Enter'){e.preventDefault();runPalette(pal.i);}return;}
  if(e.key==='Escape'&&e.defaultPrevented)return;
  if(e.key==='Escape'){
    const modsPop=document.getElementById('mods-pop');
    if(modsPop&&modsPop.classList.contains('open')){e.preventDefault();modsPop.classList.remove('open');const btn=document.getElementById('mods-btn');btn?.setAttribute('aria-expanded','false');btn?.focus();return;}
    const viewPop=document.getElementById('view-pop');
    if(viewPop&&viewPop.classList.contains('open')){e.preventDefault();viewPop.classList.remove('open');const btn=document.getElementById('view-capsule');btn?.setAttribute('aria-expanded','false');btn?.focus();return;}
    const sigPop=document.getElementById('signal-pop');
    if(sigPop&&sigPop.classList.contains('open')){e.preventDefault();sigPop.classList.remove('open');const btn=document.getElementById('signal-main');btn?.setAttribute('aria-expanded','false');btn?.focus();return;}
  }
  if(e.key==='Escape'&&intervalState.active){e.preventDefault();clearScrub();resetInterval();renderBar();renderAttribution();renderTable();renderViewCapsule();syncViewURL();document.getElementById('interval-btn').focus({preventScroll:true});return;}
  if(e.key==='Escape'&&peakState.period){e.preventDefault();closePeakProfile(true);return;}
  if(e.key==='Escape'&&scrubState.period){e.preventDefault();clearScrub('预览已清除',true);return;}
  if(trailState.open){if(e.key==='Escape'){e.preventDefault();closeDataTrail();return;}if(e.key==='Backspace'&&!editableTarget(e.target)){e.preventDefault();trailBack();return;}if((e.key==='ArrowLeft'||e.key==='ArrowRight')&&!e.target.closest('[data-trail-roving]')){const index=TRAIL_STEPS.indexOf(trailState.step),next=Math.max(0,Math.min(trailState.reached,index+(e.key==='ArrowRight'?1:-1)));if(next!==index){e.preventDefault();setTrailStep(TRAIL_STEPS[next]);}return;}}
  if(e.key==='Escape'&&signalState.pinnedSignal){e.preventDefault();clearSignal();return;}
  if(e.key==='Escape'&&state.focusPeriod){e.preventDefault();clearFocus(true);return;}
});

/* ---- Token Almanac：跨快照赛季、个人纪录与时间胶囊 ---- */
const ALMANAC_KEY='tk-almanac-v1',ALMANAC_VERSION=1,ALMANAC_SCOPE_LIMIT=8,ALMANAC_SNAPSHOT_LIMIT=24;
function isoDayNumber(day){const p=String(day||'').split('-').map(Number);return p.length===3?Math.floor(Date.UTC(p[0],p[1]-1,p[2])/86400000):0;}
function dayDistance(a,b){return isoDayNumber(b)-isoDayNumber(a);}
function almanacDailyRows(data=DATA){
  const extras=Object.fromEntries((data.achievement_daily||[]).map(x=>[x.day,x]));
  return [...(data.day||[])].sort((a,b)=>a.period.localeCompare(b.period)).map(row=>{
    const detail=(data.day_details||{})[row.period]||{},extra=extras[row.period]||{},hourly=detail.hourly||[],peakValue=Math.max(0,...hourly),peakHour=peakValue?hourly.indexOf(peakValue):null,models=Object.entries(row.models||{}).filter(([,value])=>value>0);
    return {day:row.period,total:row.total||0,calls:row.calls||0,models:Object.fromEntries(models),modelCount:models.length,cache:detail.cache_read||0,input:extra.input||0,output:extra.output||0,cacheWrite:extra.cache_write||0,maxTurns:extra.max_turns||0,peakHour,peakHourValue:peakValue};
  });
}
function seasonCharacter(season,previous){
  if(!season.activeDays)return {key:'quiet',label:'静默'};
  if(season.activeDays<5)return {key:'incipient',label:'初生'};
  if(previous&&season.dominantModel&&previous.dominantModel&&season.dominantModel!==previous.dominantModel)return {key:'migration',label:'迁徙'};
  const mean=season.total/season.activeDays,variance=season.rows.reduce((sum,row)=>sum+Math.pow(row.total-mean,2),0)/season.activeDays,cv=mean?Math.sqrt(variance)/mean:0;
  if(cv>=1.15)return {key:'surge',label:'潮涌'};
  if(cv<=.28)return {key:'steady',label:'恒定'};
  return {key:'echo',label:'回声'};
}
function finalizeSeason(rows,index,range,previous){
  const first=rows[0],last=rows[rows.length-1],models=modelTotals(rows);
  const total=sumBy(rows,'total'),calls=sumBy(rows,'calls'),cache=sumBy(rows,'cache'),dominant=topModelOf(models,true),peak=rows.reduce((best,row)=>!best||row.total>best.total?row:best,null),streak=longestActiveStreak(rows.map(row=>({period:row.day,total:row.total})));
  const season={id:first.day+'..'+last.day,index,start:first.day,end:last.day,rows,total,calls,cache,activeDays:rows.length,spanDays:dayDistance(first.day,last.day)+1,dominantModel:dominant?.[0]||null,dominantShare:total&&dominant?dominant[1]/total:0,peakDay:peak?.day||null,peakValue:peak?.total||0,longestStreak:streak,truncatedStart:!!(range?.since&&range.since===first.day),truncatedEnd:!!(range?.until&&range.until===last.day)};
  season.character=seasonCharacter(season,previous);return season;
}
function deriveSeasons(rows,range={}){
  const active=rows.filter(row=>row.total>0).sort((a,b)=>a.day.localeCompare(b.day));if(!active.length)return [];
  const groups=[];let current=[];active.forEach(row=>{const prev=current[current.length-1],monthBreak=prev&&prev.day.slice(0,7)!==row.day.slice(0,7),quietBreak=prev&&dayDistance(prev.day,row.day)>=8;if(prev&&(monthBreak||quietBreak)){groups.push(current);current=[];}current.push(row);});if(current.length)groups.push(current);
  const seasons=[];groups.forEach((group,index)=>seasons.push(finalizeSeason(group,index,range,seasons[seasons.length-1])));return seasons;
}
function bestRecord(rows,id,label,unit,valueOf,extra={}){
  let best=null;rows.forEach(row=>{const candidate=valueOf(row);if(candidate==null||!Number.isFinite(candidate.value)||candidate.value<=0)return;if(!best||candidate.value>best.value||(candidate.value===best.value&&row.day<best.achievedDay))best={id,label,unit,value:candidate.value,achievedDay:row.day,precision:'exact-day',detail:candidate.detail||'',format:candidate.format||'number',...extra};});return best;
}
function derivePersonalRecords(rows){
  if(!rows.length)return [];
  const records=[
    bestRecord(rows,'peak-day-token','单日 Token 峰值','tk',row=>({value:row.total})),
    bestRecord(rows,'peak-day-calls','单日调用峰值','次',row=>({value:row.calls})),
    bestRecord(rows,'peak-hour-token','单小时峰值','tk',row=>row.peakHour==null?null:{value:row.peakHourValue,detail:String(row.peakHour).padStart(2,'0')+':00'}),
    bestRecord(rows,'peak-day-cache','单日缓存量峰值','tk',row=>({value:row.cache})),
    bestRecord(rows,'peak-cache-ratio','单日缓存占比','%',row=>row.total>=1000?{value:row.cache/row.total,format:'percent'}:null,{note:'仅比较单日总量至少 1K Token 的日期'}),
    bestRecord(rows,'peak-day-input','单日输入峰值','tk',row=>({value:row.input})),
    bestRecord(rows,'peak-day-output','单日输出峰值','tk',row=>({value:row.output})),
    bestRecord(rows,'peak-day-cache-write','单日缓存写入峰值','tk',row=>({value:row.cacheWrite})),
    bestRecord(rows,'max-session-turns','单会话累计轮数','轮',row=>({value:row.maxTurns}),{precision:'range-day'}),
    bestRecord(rows,'peak-model-diversity','单日模型多样性','种',row=>({value:row.modelCount}))
  ].filter(Boolean);
  const active=rows.filter(row=>row.total>0),activeSet=new Set(active.map(row=>row.day));let current=0,longest=0,end=null,previous=null;active.forEach(row=>{current=previous&&dayDistance(previous,row.day)===1?current+1:1;if(current>longest){longest=current;end=row.day;}previous=row.day;});if(longest)records.push({id:'longest-active-streak',label:'最长连续活跃',unit:'天',value:longest,achievedDay:end,precision:activeSet.has(rows[0].day)&&end===rows[Math.max(0,longest-1)]?.day?'range-boundary':'exact-day',detail:'截至 '+end,format:'number'});
  return records.sort((a,b)=>a.id.localeCompare(b.id));
}
function almanacScopeKey(data=DATA){const s=data.snapshot||{},until=data.range?.until?'fixed:'+data.range.until:'rolling';return ['v1',data.anonymized?'anon':'raw',[...(data.source||[])].sort().join(','),data.range?.since||'all',until,s.timezone||'local','m'+(s.metric_schema||1)].join('|');}
function readAlmanacStore(storage=localStorage){try{const parsed=JSON.parse(storage.getItem(ALMANAC_KEY)||'{}');return parsed&&parsed.v===ALMANAC_VERSION&&parsed.scopes&&typeof parsed.scopes==='object'?parsed:{v:ALMANAC_VERSION,scopes:{}};}catch(e){return {v:ALMANAC_VERSION,scopes:{}};}}
function recordDisplay(record){const value=Number(record.value||0);return record.format==='percent'?(value*100).toFixed(1)+'%':fmt(Math.round(value))+(record.unit?' '+record.unit:'');}
function recordDeltaDisplay(record,delta){return record.format==='percent'?(delta*100).toFixed(1)+' 个百分点':fmt(Math.round(delta))+(record.unit?' '+record.unit:'');}
function summarizeAlmanacSnapshot(rows,seasons,records,data=DATA){const models=modelTotals(rows);return {id:data.snapshot?.id||['legacy',data.generated,rows.length,sumBy(rows,'total')].join(':'),generated:String(data.generated||''),coverage:data.snapshot?.coverage||{first_day:rows[0]?.day||null,last_day:rows[rows.length-1]?.day||null},totals:{tokens:sumBy(rows,'total'),calls:sumBy(rows,'calls'),cache:sumBy(rows,'cache')},models,records:records.map(({id,label,unit,value,achievedDay,precision,detail,format})=>({id,label,unit,value,achievedDay,precision,detail,format})),seasons:seasons.map(({id,start,end,total,calls,activeDays,spanDays,dominantModel,dominantShare,peakDay,peakValue,longestStreak,character})=>({id,start,end,total,calls,activeDays,spanDays,dominantModel,dominantShare,peakDay,peakValue,longestStreak,character}))};}
function compareAlmanacRecords(current,history){const prior={};history.forEach(snapshot=>(snapshot.records||[]).forEach(record=>{const old=prior[record.id];if(!old||record.value>old.value)prior[record.id]=record;}));return current.map(record=>{const old=prior[record.id];let status='baseline',delta=null;if(old){delta=record.value-old.value;if(record.value>old.value)status='broken';else if(record.value===old.value&&record.achievedDay!==old.achievedDay)status='tied';else if(record.value===old.value)status='standing';else status='historic';}return {...record,status,delta,prior:old||null};});}
function writeAlmanacObservation(summary,storage=localStorage,data=DATA){
  const store=readAlmanacStore(storage),scope=almanacScopeKey(data),existing=store.scopes[scope]||{updated:'',snapshots:[]},all=(existing.snapshots||[]).filter(item=>item&&item.id),isDuplicate=all.some(item=>item.id===summary.id),snapshots=all.filter(item=>item.id!==summary.id),history=[...snapshots].sort((a,b)=>String(a.generated).localeCompare(String(b.generated))),comparison=compareAlmanacRecords(summary.records,history),previous=history[history.length-1]||null;
  snapshots.push(summary);snapshots.sort((a,b)=>String(a.generated).localeCompare(String(b.generated)));existing.updated=summary.generated;existing.snapshots=snapshots.slice(-ALMANAC_SNAPSHOT_LIMIT);store.scopes[scope]=existing;
  const scoped=Object.entries(store.scopes).sort((a,b)=>String(b[1].updated).localeCompare(String(a[1].updated))).slice(0,ALMANAC_SCOPE_LIMIT);store.scopes=Object.fromEntries(scoped);try{storage.setItem(ALMANAC_KEY,JSON.stringify(store));}catch(e){}
  return {store,scope,history,previous,comparison,isBaseline:history.length===0,isDuplicate};
}
function dominantModelFromSnapshot(snapshot){return topModelOf(snapshot?.models,true)?.[0]||null;}
function buildCapsuleStories(observation,summary,seasons){
  if(observation.isBaseline)return [{k:'BASELINE SEALED',title:'时间胶囊已建立基线',copy:'这是本设备在当前作用域第一次观察这份年鉴。等下一份不同快照到来后，它才会展开真实的前后变化。',metric:'没有伪造过去'}];
  const previous=observation.previous,stories=[{k:'CAPSULE OPENED',title:'过去的快照回信了',copy:'正在比较 '+(previous.coverage?.last_day||previous.generated||'上一份快照')+' 与 '+(summary.coverage?.last_day||summary.generated||'当前快照')+'。',metric:observation.isDuplicate?'内容与既有快照相同':'发现新的快照内容'}];
  const delta=summary.totals.tokens-(previous.totals?.tokens||0),ratio=previous.totals?.tokens?delta/previous.totals.tokens:null;stories.push({k:'TOKEN TIDE',title:delta===0?'总量没有可辨认变化':delta>0?'新的 Token 已进入年鉴':'当前范围比上一快照更窄',copy:delta>=0?'当前聚合总量相对上一份本地快照的差异。':'这通常来自日期范围收缩；年鉴不会把它描述为负向表现。',metric:(delta>=0?'+':'')+fmt(delta)+' tk'+(ratio==null?'':' · '+(ratio>=0?'+':'')+(ratio*100).toFixed(1)+'%')});
  const broken=observation.comparison.filter(record=>record.status==='broken');if(broken.length)stories.push({k:'NEW CONSTELLATIONS',title:'有 '+broken.length+' 项个人纪录被改写',copy:broken.slice(0,4).map(record=>record.label+' '+recordDisplay(record)).join(' · '),metric:'只与本设备既有快照比较'});else stories.push({k:'STANDING STARS',title:'旧纪录仍在轨道上',copy:'当前快照没有超过本设备此前观察到的个人纪录；保持不变也是一种真实状态。',metric:'0 项新纪录'});
  const before=dominantModelFromSnapshot(previous),now=dominantModelFromSnapshot(summary);stories.push({k:'MODEL COMPASS',title:before&&now&&before!==now?'主力模型发生迁徙':'主力模型方向保持稳定',copy:before&&now?pretty(before)+' → '+pretty(now):'当前快照不足以比较主力模型。',metric:now?pretty(now):'—'});
  const priorSeasons=previous.seasons||[],latest=seasons[seasons.length-1];if(latest)stories.push({k:'SEASON MEMORIAL',title:priorSeasons.some(season=>season.id===latest.id)?'当前赛季继续生长':'年鉴出现了新的赛季章节',copy:latest.start+' → '+latest.end+' · '+latest.character.label+' · '+latest.activeDays+' 个活跃日。',metric:human(latest.total)+' tk'});
  return stories;
}
let _almanac=null,seasonCursor=0,capsuleCursor=0;
function renderSeasonDetail(season){const el=document.getElementById('season-detail');if(!season){el.innerHTML='<div class=ach-empty>当前报告没有可划分的活跃赛季。</div>';return;}const clipped=[season.truncatedStart?'起点为报告边界':'',season.truncatedEnd?'终点为报告边界':''].filter(Boolean).join(' · ');el.innerHTML='<div><span>'+esc(season.character.label)+' SEASON</span><b>'+season.start+' → '+season.end+'</b><small>'+season.activeDays+' 个活跃日 · 跨 '+season.spanDays+' 个自然日'+(clipped?' · '+clipped:'')+'</small></div><div><b>'+human(season.total)+' tk</b><small>峰值 '+season.peakDay+' · '+human(season.peakValue)+'</small></div><div><b>'+(season.dominantModel?esc(pretty(season.dominantModel)):'—')+'</b><small>主力占比 '+(season.dominantShare*100).toFixed(1)+'% · 最长连续 '+season.longestStreak+' 天</small></div>';}
function focusSeason(index,focus=true){if(!_almanac?.seasons.length)return;seasonCursor=Math.max(0,Math.min(_almanac.seasons.length-1,index));const buttons=[...document.querySelectorAll('.season-node')];buttons.forEach((button,i)=>{button.tabIndex=i===seasonCursor?0:-1;button.setAttribute('aria-selected',String(i===seasonCursor));button.classList.toggle('on',i===seasonCursor);});renderSeasonDetail(_almanac.seasons[seasonCursor]);if(focus)buttons[seasonCursor]?.focus();}
function renderCapsuleStory(){const stories=_almanac?.stories||[],story=stories[capsuleCursor];if(!story)return;document.getElementById('capsule-story').innerHTML='<div class=capsule-k>'+esc(story.k)+'</div><h4>'+esc(story.title)+'</h4><p>'+esc(story.copy)+'</p><strong>'+esc(story.metric)+'</strong>';document.getElementById('capsule-pos').textContent=(capsuleCursor+1)+' / '+stories.length;document.getElementById('capsule-progress').innerHTML=stories.map((_,i)=>'<i class="'+(i===capsuleCursor?'on':'')+'"></i>').join('');document.getElementById('capsule-prev').disabled=capsuleCursor===0;document.getElementById('capsule-next').disabled=capsuleCursor===stories.length-1;}
function openAlmanacCapsule(){if(!_almanac)return;capsuleCursor=0;renderCapsuleStory();openModal(document.getElementById('almanac-modal'),document.getElementById('almanac-x'));if(!_almanac.observation.isBaseline&&_almanac.records.some(record=>record.status==='broken')&&document.documentElement.dataset.motion==='full')confetti();}
function closeAlmanacCapsule(){closeModal(document.getElementById('almanac-modal'));}
function renderAlmanac(){
  const rows=almanacDailyRows(),seasons=deriveSeasons(rows,DATA.range||{}),records=derivePersonalRecords(rows),summary=summarizeAlmanacSnapshot(rows,seasons,records),observation=writeAlmanacObservation(summary),compared=observation.comparison,stories=buildCapsuleStories(observation,summary,seasons);_almanac={rows,seasons,records:compared,summary,observation,stories};
  const letter=document.getElementById('almanac-letter'),broken=compared.filter(record=>record.status==='broken');letter.innerHTML=observation.isBaseline?'<div class=almanac-seal>◉</div><div><span>FIRST OBSERVATION · 初次装订</span><b>年鉴已安静地记住这份快照</b><p>首次打开只建立基线，不会把旧数据假装成刚刚发生。下一份不同快照到来时，时间胶囊才会回信。</p></div>':'<div class="almanac-seal '+(broken.length?'lit':'')+'">'+(broken.length?'✦':'◉')+'</div><div><span>LETTER FROM '+esc(observation.previous?.coverage?.last_day||'PAST SNAPSHOT')+'</span><b>'+(broken.length?'过去的你目击了 '+broken.length+' 项新纪录':'旧纪录仍在本地历史中保持')+'</b><p>'+esc(stories[1]?.metric||'打开时间胶囊查看完整变化')+'</p></div>';
  document.getElementById('season-meta').textContent='全报告 · '+seasons.length+' 个章节 · 月界或 ≥7 日静默切季';document.getElementById('season-rail').innerHTML=seasons.map((season,index)=>'<button type=button class=season-node data-season-index="'+index+'" role=option aria-selected="'+(index===0?'true':'false')+'" tabindex="'+(index===0?'0':'-1')+'" style="--season-color:'+(season.dominantModel?modelColor(season.dominantModel):'var(--accent)')+';--season-span:'+Math.max(1,Math.min(5,season.spanDays/7)).toFixed(2)+'"><i></i><span>'+esc(season.character.label)+'</span><b>'+season.start.slice(5)+' → '+season.end.slice(5)+'</b><small>'+season.activeDays+' 日 · '+human(season.total)+'</small></button>').join('')||'<div class=ach-empty>当前报告没有活跃赛季。</div>';
  document.getElementById('almanac-privacy').textContent='本地年鉴保存最多 '+ALMANAC_SNAPSHOT_LIMIT+' 份紧凑快照 / 作用域；不保存 cwd、session、标题或逐轮 Token。raw 与脱敏报告、固定日期范围和时区不会互相合并。';
  seasonCursor=Math.min(seasonCursor,Math.max(0,seasons.length-1));focusSeason(seasonCursor,false);
}
function handleAlmanacNav(event,selector,index,activate){const items=[...document.querySelectorAll(selector)];if(!items.length)return;let next=null;if(event.key==='ArrowRight'||event.key==='ArrowDown')next=Math.min(items.length-1,index+1);else if(event.key==='ArrowLeft'||event.key==='ArrowUp')next=Math.max(0,index-1);else if(event.key==='Home')next=0;else if(event.key==='End')next=items.length-1;else if(event.key==='Enter'||event.key===' '){event.preventDefault();activate(index);return;}if(next!=null){event.preventDefault();activate(next);}}
document.getElementById('season-rail').addEventListener('click',event=>{const button=event.target.closest('[data-season-index]');if(button)focusSeason(Number(button.dataset.seasonIndex),false);});document.getElementById('season-rail').addEventListener('keydown',event=>{const button=event.target.closest('[data-season-index]');if(button)handleAlmanacNav(event,'.season-node',Number(button.dataset.seasonIndex),focusSeason);});
document.getElementById('almanac-open').addEventListener('click',openAlmanacCapsule);document.getElementById('almanac-x').addEventListener('click',closeAlmanacCapsule);document.getElementById('almanac-modal').addEventListener('click',event=>{if(event.target.id==='almanac-modal')closeAlmanacCapsule();});document.getElementById('almanac-modal').addEventListener('keydown',event=>{if(event.key==='ArrowLeft'&&event.target.tagName!=='BUTTON'){event.preventDefault();capsuleCursor=Math.max(0,capsuleCursor-1);renderCapsuleStory();}else if(event.key==='ArrowRight'&&event.target.tagName!=='BUTTON'){event.preventDefault();capsuleCursor=Math.min((_almanac?.stories.length||1)-1,capsuleCursor+1);renderCapsuleStory();}trapModalFocus(event,event.currentTarget);});document.getElementById('capsule-prev').addEventListener('click',()=>{capsuleCursor=Math.max(0,capsuleCursor-1);renderCapsuleStory();});document.getElementById('capsule-next').addEventListener('click',()=>{capsuleCursor=Math.min((_almanac?.stories.length||1)-1,capsuleCursor+1);renderCapsuleStory();});
document.getElementById('almanac-export').addEventListener('click',()=>{const store=readAlmanacStore(),scope=almanacScopeKey(),payload={version:ALMANAC_VERSION,exported_from:DATA.snapshot?.id||null,scope,almanac:store.scopes[scope]||null,privacy:'No cwd, session identifiers, titles, or per-turn series.'};downloadBlob(JSON.stringify(payload,null,2),'application/json;charset=utf-8','token-almanac.json');toast('本地年鉴已导出为 JSON');});document.getElementById('almanac-clear').addEventListener('click',()=>{if(!confirm('只清除 Token 年鉴的本地跨快照历史？主题、模块设置和成就基线不会被删除。'))return;try{localStorage.removeItem(ALMANAC_KEY);}catch(e){}renderAlmanac();toast('Token 年鉴历史已清除，并以当前快照重新建立基线');});

/* ---- 成就徽章（生成器：3000+ 枚，四等 + 隐藏 + 分类折叠）---- */
function tierFor(i,n){ const r=n<=1?1:i/Math.max(1,n-1); return r>=.85?'prismatic':r>=.6?'gold':r>=.35?'silver':'bronze'; }
function achievementSlug(value){return String(value).normalize('NFKC').toLowerCase().replace(/[^\p{L}\p{N}]+/gu,'-').replace(/^-|-$/g,'')||'achievement';}
function mk(emoji, value, thresholds, unit, fmt, pool, secret){
  // 阶梯名称带序号，结构化字段让主页可显示当前值、目标与剩余量。
  return thresholds.map((v,i)=>({e:emoji,n:pool[i%pool.length]+' · '+String(i+1).padStart(2,'0'),d:fmt(v)+unit,tier:tierFor(i,thresholds.length),ok:value>=v,secret:!!secret,current:value,target:v,progress:v>0?Math.max(0,Math.min(1,value/v)):Number(value>=v),remaining:Math.max(0,v-value),direction:'at_least',thresholdIndex:i,thresholdCount:thresholds.length}));
}
const ACH_TRACKED=new Set(['累计 token','单日峰值','连续天数','累计活跃天','活跃小时数','模型种类','项目足迹','会话数量','调用次数','缓存读取量','单会话轮数','累计输入','累计输出','缓存写入']);
function generatedDate(){const raw=String(DATA.generated||'').slice(0,10),d=new Date(raw+'T12:00:00');return Number.isNaN(d.getTime())?new Date(0):d;}
function achievementSnapshots(){
  const daily=Object.fromEntries((DATA.achievement_daily||[]).map(x=>[x.day,x])),days=[...(DATA.day||[])].sort((a,b)=>a.period.localeCompare(b.period));
  let total=0,calls=0,cache=0,input=0,output=0,cacheWrite=0,activeDays=0,currentStreak=0,longestStreak=0,maxDay=0,maxTurns=0,previous=null;
  const hours=new Set(),models=new Set(),projects=new Set(),sessions=new Set(),sources={};
  return days.map(row=>{
    const day=row.period,detail=(DATA.day_details||{})[day]||{},extra=daily[day]||{};
    total+=row.total||0;calls+=row.calls||0;cache+=detail.cache_read||0;input+=extra.input||0;output+=extra.output||0;cacheWrite+=extra.cache_write||0;maxDay=Math.max(maxDay,row.total||0);maxTurns=Math.max(maxTurns,extra.max_turns||0);
    Object.keys(row.models||{}).forEach(m=>{if(row.models[m])models.add(m);});(detail.hourly||[]).forEach((v,h)=>{if(v)hours.add(h);});(detail.cwds||detail.top_cwds||[]).forEach(x=>projects.add(x[2]||x[0]));(detail.sessions||detail.top_sessions||[]).forEach(x=>sessions.add(x[2]||x[0]));Object.entries(extra.sources||{}).forEach(([source,value])=>sources[source]=(sources[source]||0)+value);
    if((row.total||0)>0){activeDays++;const expected=previous?new Date(previous+'T00:00:00'):null,actual=new Date(day+'T00:00:00');currentStreak=expected&&Math.round((actual-expected)/86400000)===1?currentStreak+1:1;longestStreak=Math.max(longestStreak,currentStreak);previous=day;}
    return {day,total,calls,cache,input,output,cacheWrite,activeDays,longestStreak,maxDay,maxTurns,hours:hours.size,models:models.size,projects:projects.size,sessions:sessions.size,sources:{...sources}};
  });
}
function achievementMetric(snapshot,category){
  if(!snapshot)return null;
  const map={'累计 token':'total','单日峰值':'maxDay','连续天数':'longestStreak','累计活跃天':'activeDays','活跃小时数':'hours','模型种类':'models','项目足迹':'projects','会话数量':'sessions','调用次数':'calls','缓存读取量':'cache','单会话轮数':'maxTurns','累计输入':'input','累计输出':'output','缓存写入':'cacheWrite'};
  if(map[category])return snapshot[map[category]];
  if(category.startsWith('来源 · '))return snapshot.sources[category.slice(5)]||0;
  return null;
}
const ACHIEVEMENT_STORY_EN = Object.freeze({
  '累计 token':target=>`Let ${target} Tokens settle into a clearly visible digital stratum.`,
  '单日峰值':target=>`Ignite a ${target}-Token core between one sunrise and sunset.`,
  '连续天数':target=>`Keep creation unbroken and pass the flame forward for ${target} consecutive days.`,
  '累计活跃天':target=>`Leave ${target} glowing coordinates on the calendar, each proving you were here.`,
  '活跃小时数':target=>`Spread inspiration across ${target} hours and give time its own texture.`,
  '模型种类':target=>`Gather ${target} model voices into an ensemble that thinks.`,
  '项目足迹':target=>`Carry your code trail across ${target} projects, leaving a coordinate in every repository.`,
  '会话数量':target=>`Open ${target} conversations and connect scattered questions into an exploration route.`,
  '调用次数':target=>`Complete ${target} calls until every round trip becomes a system pulse.`,
  '缓存读取量':target=>`Recover ${target} Tokens from cache and let old sparks illuminate new answers.`,
  '缓存写入':target=>`Write a ${target}-Token shortcut and pave the road for your future self.`,
  '累计输入':target=>`Send in ${target} Tokens of questions, context, and fragments of the world.`,
  '累计输出':target=>`Draw out ${target} Tokens and forge ideas into visible results.`,
  '单会话轮数':target=>`Travel ${target} turns in one conversation and follow the question into deep water.`,
});
function achievementStoryEnglish(b){
  const target=b.target==null?'this singular mark':human(b.target),category=b.category||'',theme=ACHIEVEMENT_STORY_EN[category];
  if(theme)return theme(target);
  if(category.startsWith('来源 · '))return `Let ${target} Tokens from ${category.slice(5)} flow into this local star map.`;
  return null;
}
function achievementStory(b){
  const special={
    'Hello World':'第一束 Token 已点亮，故事从终端光标后开始。','rm -rf 幸存者':'穿过亿级洪流，工作区和理智都还在线。','缓存播种者':'把重复计算埋进缓存，让下一次回答从捷径醒来。','Prompt 巫师':'输出比输入更辽阔，一句咒语召来整片文本星云。','全栈宇航员':'跨项目、跨模型、跨昼夜，把整座技术栈飞成轨道站。','真正的程序员':'夜色最深时，调用计数仍像机房指示灯一样闪烁。','Token 黑洞':'十亿 Token 在同一天越过视界，连刻度都开始弯曲。','第一粒 Token':'微小的一粒输入，已经让这座本地宇宙开始运转。','数字文明':'万亿 Token 堆成大陆；这里不再是记录，而是一部编年史。'
  };if(special[b.n])return special[b.n];
  const target=b.target==null?'这枚独特印记':human(b.target),category=b.category||'',themes={
    '累计 token':'让 '+target+' Token 沉积成一层清晰可见的数字地层。','单日峰值':'在一个太阳升落之间，点燃 '+target+' Token 的高能核心。','连续天数':'让创造不中断，连续 '+target+' 天把火种交给明天。','累计活跃天':'日历留下 '+target+' 个发光坐标，每一个都证明你来过。','活跃小时数':'把灵感铺进 '+target+' 个小时格，让时间拥有自己的纹理。','模型种类':'集齐 '+target+' 种模型声线，组成一支会思考的合奏。','项目足迹':'让代码足迹跨过 '+target+' 个项目，每座仓库都留下一枚坐标。','会话数量':'开启 '+target+' 段对话，把零散问题连成探索航线。','调用次数':'完成 '+target+' 次调用，让每次往返都成为系统脉搏。','缓存读取量':'从缓存取回 '+target+' Token，让旧火花再次照亮新答案。','缓存写入':'写下 '+target+' Token 的捷径，为未来的自己提前铺路。','累计输入':'送入 '+target+' Token 的问题、上下文与世界碎片。','累计输出':'让模型吐露 '+target+' Token，把想法锻造成可见成果。','单会话轮数':'在同一场对话里走过 '+target+' 轮，把问题一路追到深水区。'
  };if(themes[category])return themes[category];
  if(category.startsWith('来源 · '))return '让 '+target+' Token 从 '+category.slice(5)+' 汇入这张本地星图。';
  const fallback={bronze:'一枚新坐标已进入图鉴。',silver:'稳定积累开始显出自己的轮廓。',gold:'跨过高门槛，留下值得回看的金色刻度。',prismatic:'抵达阶梯远端，让这枚印记折射出彩钻光谱。'};return fallback[b.tier]||fallback.bronze;
}
function finalizeAchievements(cats){
  const snapshots=achievementSnapshots(),seen=new Set();
  cats.forEach(c=>c.items.forEach((b,index)=>{
    b.category=c.name;b.id=b.target!=null?achievementSlug(c.name)+':'+String(b.target):achievementSlug(c.name)+':'+achievementSlug(b.n)+':'+index;
    if(seen.has(b.id))b.id+=':'+index;seen.add(b.id);
    b.prestige='图鉴'+({bronze:'青铜',silver:'白银',gold:'黄金',prismatic:'彩钻'}[b.tier]||'青铜')+'阶位';
    b.thresholdRank=b.thresholdCount?Math.max(1,Math.round((b.thresholdCount-b.thresholdIndex)/b.thresholdCount*100)):null;
    b.nearEligible=!!(b.target!=null&&!b.secret&&(ACH_TRACKED.has(c.name)||c.name.startsWith('来源 · ')));
    if(b.ok&&b.target!=null&&(ACH_TRACKED.has(c.name)||c.name.startsWith('来源 · '))){const hit=snapshots.find(s=>achievementMetric(s,c.name)>=b.target);if(hit){b.unlockDay=hit.day;b.unlockPrecision=hit===snapshots[0]?'range-boundary':'range-day';}}
    b.story=achievementStory(b);b.storyEn=achievementStoryEnglish(b);
  }));
  return cats;
}
const POOL_BIG=['初窥门径','初出茅庐','渐入佳境','小试牛刀','初露锋芒','小有所成','炉火纯青','驾轻就熟','游刃有余','登堂入室','十万火急','名声大噪','百万富翁','声名鹊起','日进斗金','富甲一方','千万大咖','名震江湖','亿万身家','一方霸主','登峰造极','富可敌国','名扬四海','威震天下','通天代','权倾朝野','宇宙级','神话','超凡入圣','不可名状','超脱','永恒','无尽','太初','混沌','虚无','归零','重启','飞升','涅槃'];
const POOL_STREAK=['初心','坚持','小成','连胜','热身','入门','上进','勤奋','刻苦','钻研','精通','大成','宗师','泰斗','传奇','不朽','一鼓作气','再接再厉','持之以恒','锲而不舍','水滴石穿','铁杵磨针','日复一日','年复一年','春秋不辍','冬夏无休','雷打不动','风雨无阻','马不停蹄','日夜兼程'];
const POOL_DAYS=['启程','起步','摸鱼','上手','入坑','沉迷','习惯','日常','本能','呼吸','熔铸','刻入DNA','老用户','熟客','常客','元老','资深','骨灰','活化石','传说玩家'];
const POOL_RATIO=['入门','及格','顺手','熟练','老练','精通','大成','化境','登顶','极限','极致','圆满'];
const WD=['周一','周二','周三','周四','周五','周六','周日'];
const WD_PERSONA=['Monday Blue','周二综合征','周三墙','小周末','TGIF','周末战士','周日恐慌'];
function almanacTrendMetrics(days,data=DATA){
  const generatedDay=String(data.generated||'').slice(0,10),until=data.range?.until,anchor=until&&until<generatedDay?until:generatedDay,totalsByDay=new Map(days.filter(day=>day.period!==generatedDay||!(!until||until>=generatedDay)).map(day=>[day.period,day.total||0])),first=data.range?.since||[...totalsByDay.keys()].sort()[0],endDate=new Date(anchor+'T00:00:00');
  if(!until||until>=generatedDay)endDate.setDate(endDate.getDate()-1);
  const totals=[];if(first&&!Number.isNaN(endDate.getTime())){const cursor=new Date(first+'T00:00:00');while(cursor<=endDate){const period=cursor.getFullYear()+'-'+String(cursor.getMonth()+1).padStart(2,'0')+'-'+String(cursor.getDate()).padStart(2,'0');totals.push(totalsByDay.get(period)||0);cursor.setDate(cursor.getDate()+1);}}
  const sum=values=>values.reduce((total,value)=>total+value,0),average=values=>values.length?sum(values)/values.length:0,recent7=totals.slice(-7),prior7=totals.slice(-14,-7),avg7=average(recent7),avg30=average(totals.slice(-30)),momentum=recent7.length===7&&prior7.length===7&&average(prior7)>0?avg7/average(prior7)-1:0;
  let growthStreak=0,declineStreak=0;for(let index=totals.length-1;index>0;index--){if(totals[index]>totals[index-1]&&!declineStreak)growthStreak++;else if(totals[index]<totals[index-1]&&!growthStreak)declineStreak++;else break;}
  return {avg7,avg30,momentum,growthStreak,declineStreak,completeDays:totals.length};
}
function getBadgeData(){
  const h=DATA.hourly||[]; let peak=-1; for(let i=0;i<24;i++)if((h[i]||0)>(h[peak]||0))peak=i;
  const hoursActive=(h||[]).filter(x=>x>0).length;
  const days=DATA.day||[], total=sumBy(days,'total'), calls=sumBy(days,'calls'), cr=DATA.cache_read||0, cRatio=total?cr/total:0, models=DATA.models.length;
  const dayCount=days.length, maxDay=Math.max(0,...days.map(d=>d.total));
  const streak=longestActiveStreak(days);
  const nCwds=DATA.n_cwds||0, nSess=DATA.n_sessions||0, maxTurns=DATA.max_turns||0;
  const avgPerDay=dayCount?total/dayCount:0;
  const AS=DATA.achievement_stats||{}, inputTotal=AS.input||0, outputTotal=AS.output||0, cacheWrite=AS.cache_write||0;
  const sessTotals=AS.session_totals||[], cwdTotals=AS.cwd_totals||[], sourceTotals=AS.source_totals||{}, modelStats=AS.model_stats||{};
  const sortedDays=days.map(d=>d.total||0), sumA=a=>a.reduce((x,y)=>x+y,0), avgA=a=>a.length?sumA(a)/a.length:0;
  const median=a=>{if(!a.length)return 0;const s=[...a].sort((x,y)=>x-y),i=Math.floor(s.length/2);return s.length%2?s[i]:(s[i-1]+s[i])/2;};
  const variance=a=>{const av=avgA(a);return a.length?avgA(a.map(x=>(x-av)*(x-av))):0;};
  const avgSession=nSess?total/nSess:0, avgProject=nCwds?total/nCwds:0, maxSession=sessTotals[0]||0, medSession=median(sessTotals), maxProject=cwdTotals[0]||0;
  const tokensPerCall=calls?total/calls:0, callsPerDay=dayCount?calls/dayCount:0, sessionsPerDay=dayCount?nSess/dayCount:0;
  const dailyCV=avgPerDay?Math.sqrt(variance(sortedDays))/avgPerDay:0;
  const {avg7,avg30,momentum,growthStreak,declineStreak}=almanacTrendMetrics(days);
  const hTotal=sumA(h), hRatio=(a,b)=>hTotal?sumA(h.slice(a,b))/hTotal:0;
  const nightRatio=(sumA(h.slice(0,6))+sumA(h.slice(22)))/(hTotal||1), morningRatio=hRatio(6,11), workRatio=hRatio(9,18), eveningRatio=hRatio(18,22);
  const activeHours=h.filter(v=>v>0), hourlySpan=activeHours.length, maxHour=Math.max(0,...h), avgActiveHour=avgA(activeHours);
  const modelTotals={}; days.forEach(d=>Object.entries(d.models||{}).forEach(([m,v])=>modelTotals[m]=(modelTotals[m]||0)+v));
  const modelVals=Object.values(modelTotals), topModelShare=total&&modelVals.length?Math.max(...modelVals)/total:0;
  const modelHHI=total?modelVals.reduce((a,v)=>a+(v/total)*(v/total),0):0;
  const denseLog=(lo,hi,n)=>Array.from({length:n},(_,i)=>Math.round(lo*Math.pow(hi/lo,i/Math.max(1,n-1))));
  const denseLinear=(lo,hi,n)=>Array.from({length:n},(_,i)=>lo+(hi-lo)*i/Math.max(1,n-1));
  const pushLadder=(name,e,value,thresholds,unit,formatter,pool=POOL_BIG,secret=false)=>cats.push({name,e,items:mk(e,value,[...new Set(thresholds)],unit,formatter,pool,secret)});

  const wd=[0,0,0,0,0,0,0], mo=[0,0,0,0,0,0,0,0,0,0,0,0];
  days.forEach(d=>{ const p=d.period.split('-'); const dt=new Date(Date.UTC(+p[0],+p[1]-1,+p[2])); wd[(dt.getUTCDay()+6)%7]+=d.total; mo[(+p[1]-1)]+=d.total; });
  const fmtT=v=>human(v);
  const tok=denseLog(1e3,1e14,72);
  const dayTok=denseLog(1e3,1e12,48);
  const streaks=[...Array.from({length:30},(_,i)=>i+1),...Array.from({length:35},(_,i)=>(i+7)*5),365,400,500,600,666,730,888,1000];
  const daysList=[...Array.from({length:30},(_,i)=>i+1),...Array.from({length:40},(_,i)=>(i+7)*5),250,300,365,500,666,730,888,1000,1500,2000];
  const hours=Array.from({length:24},(_,i)=>i+1);
  const modelsList=[...Array.from({length:20},(_,i)=>i+1),25,30,40,50,60,75,100,150,200];
  const cwdsList=[...Array.from({length:20},(_,i)=>i+1),25,30,40,50,75,100,150,200,300,500];
  const sessList=denseLog(1,10000,48);
  const callList=denseLog(10,1e8,52);
  const ratioList=[...Array.from({length:20},(_,i)=>(i+1)*.025),...Array.from({length:19},(_,i)=>.5+(i+1)*.025),.98,.99,.995,.999];
  const turnsList=denseLog(5,50000,42);
  const cacheAbs=denseLog(1e3,1e14,52);
  const avgList=denseLog(1e3,1e11,44);

  let cats=[];
  cats.push({name:'累计 token',e:'📈',items:mk('📈',total,tok,' tk',fmtT,POOL_BIG)});
  cats.push({name:'单日峰值',e:'📅',items:mk('📅',maxDay,dayTok,' /日',fmtT,POOL_BIG)});
  cats.push({name:'连续天数',e:'⚡',items:mk('⚡',streak,streaks,' 天',v=>v,POOL_STREAK)});
  cats.push({name:'累计活跃天',e:'🗓️',items:mk('🗓️',dayCount,daysList,' 天',v=>v,POOL_DAYS)});
  cats.push({name:'活跃小时数',e:'🕐',items:mk('🕐',hoursActive,hours,' 小时',v=>v,POOL_RATIO)});
  cats.push({name:'模型种类',e:'🎲',items:mk('🎲',models,modelsList,' 模型',v=>v,POOL_RATIO)});
  cats.push({name:'项目足迹',e:'📁',items:mk('📁',nCwds,cwdsList,' 项目',v=>v,POOL_DAYS)});
  cats.push({name:'会话数量',e:'💬',items:mk('💬',nSess,sessList,' 会话',v=>v,POOL_DAYS)});
  cats.push({name:'调用次数',e:'🔔',items:mk('🔔',calls,callList,' 次',fmtT,POOL_BIG)});
  cats.push({name:'缓存命中',e:'💎',items:mk('💎',cRatio,ratioList,'% 量',v=>(v*100).toFixed(0),POOL_RATIO)});
  cats.push({name:'缓存读取量',e:'🧊',items:mk('🧊',cr,cacheAbs,' tk',fmtT,POOL_BIG)});
  cats.push({name:'单会话轮数',e:'🦠',items:mk('🦠',maxTurns,turnsList,' 轮',v=>v,POOL_STREAK)});
  cats.push({name:'日均 token',e:'⚖️',items:mk('⚖️',avgPerDay,avgList,' /日均',fmtT,POOL_BIG)});
  pushLadder('累计输入','📥',inputTotal,denseLog(1e3,1e14,54),' 输入',fmtT);
  pushLadder('累计输出','📤',outputTotal,denseLog(1e3,1e13,50),' 输出',fmtT);
  pushLadder('缓存写入','🧬',cacheWrite,denseLog(1e3,1e13,46),' 写缓存',fmtT);
  pushLadder('每次调用密度','🧱',tokensPerCall,denseLog(10,1e8,42),' tk/次',fmtT);
  pushLadder('每日调用密度','🔔',callsPerDay,denseLog(1,1e5,38),' 次/日',v=>Number(v).toFixed(v<10?1:0),POOL_STREAK);
  pushLadder('平均会话体量','💬',avgSession,denseLog(100,1e10,46),' tk/会话',fmtT);
  pushLadder('会话中位数','🪨',medSession,denseLog(100,1e10,42),' tk 中位',fmtT);
  pushLadder('最大会话','🐋',maxSession,denseLog(1e3,1e12,48),' tk/会话',fmtT);
  pushLadder('每日会话密度','🫧',sessionsPerDay,denseLog(.1,1e3,34),' 会话/日',v=>Number(v).toFixed(v<10?1:0),POOL_RATIO);
  pushLadder('平均项目体量','🏗️',avgProject,denseLog(1e3,1e12,42),' tk/项目',fmtT);
  pushLadder('最大项目','🏰',maxProject,denseLog(1e3,1e13,44),' tk/项目',fmtT);
  // 趋势、节奏与集中度阶梯
  pushLadder('夜猫指数','🌙',nightRatio,denseLinear(.025,1,40),' 夜间',v=>(v*100).toFixed(1)+'%',POOL_RATIO);
  pushLadder('晨光指数','🌅',morningRatio,denseLinear(.025,1,36),' 清晨',v=>(v*100).toFixed(1)+'%',POOL_RATIO);
  pushLadder('工时集中度','💼',workRatio,denseLinear(.025,1,36),' 日间',v=>(v*100).toFixed(1)+'%',POOL_RATIO);
  pushLadder('黄昏指数','🌆',eveningRatio,denseLinear(.025,1,34),' 晚间',v=>(v*100).toFixed(1)+'%',POOL_RATIO);
  pushLadder('波动指数','🌊',dailyCV,denseLinear(.05,3,36),' CV',v=>Number(v).toFixed(2),POOL_RATIO);
  pushLadder('增长连击','📶',growthStreak,Array.from({length:30},(_,i)=>i+1),' 天连涨',v=>v,POOL_STREAK);
  pushLadder('回落连击','📉',declineStreak,Array.from({length:30},(_,i)=>i+1),' 天连降',v=>v,POOL_STREAK);
  pushLadder('近期加速度','🚀',Math.max(0,momentum),denseLinear(.025,5,40),' 增速',v=>'+'+(v*100).toFixed(1)+'%',POOL_BIG);
  pushLadder('七日均值','7️⃣',avg7,denseLog(1e3,1e11,42),' /近7日',fmtT);
  pushLadder('三十日均值','🗓️',avg30,denseLog(1e3,1e11,42),' /近30日',fmtT);
  pushLadder('活跃小时跨度','🧭',hourlySpan,Array.from({length:24},(_,i)=>i+1),' 个时段',v=>v,POOL_DAYS);
  pushLadder('单小时峰值','⚡',maxHour,denseLog(100,1e11,44),' /小时',fmtT);
  pushLadder('活跃小时均值','⌛',avgActiveHour,denseLog(100,1e10,40),' /活跃小时',fmtT);
  pushLadder('主力模型占比','👑',topModelShare,denseLinear(.05,1,38),' 占比',v=>(v*100).toFixed(1)+'%',POOL_RATIO);
  pushLadder('模型专注指数','🎯',modelHHI,denseLinear(.05,1,38),' HHI',v=>Number(v).toFixed(2),POOL_RATIO);

  // 星期 × 小时：每一个星期时刻都是独立可收集坐标
  const wdHour=Array.from({length:7},()=>Array(24).fill(0));
  days.forEach(d=>{const x=DATA.day_details[d.period],p=d.period.split('-'),dt=new Date(Date.UTC(+p[0],+p[1]-1,+p[2])),w=(dt.getUTCDay()+6)%7;if(x)(x.hourly||[]).forEach((v,hour)=>wdHour[w][hour]+=v||0);});
  const wdHourItems=[]; const WHT=[1e2,1e3,1e4,1e5];
  WD.forEach((day,w)=>{for(let hour=0;hour<24;hour++)WHT.forEach((v,i)=>wdHourItems.push({e:['·','▪','◆','✦'][i],n:day+' '+String(hour).padStart(2,'0')+'点·'+['微光','点亮','炽热','恒星'][i],d:day+' '+String(hour).padStart(2,'0')+':00 累计 '+fmtT(v)+' tk',tier:tierFor(i,WHT.length),ok:wdHour[w][hour]>=v,secret:i>=3}));});
  cats.push({name:'星期时空坐标',e:'🧿',items:wdHourItems});

  // 月份 × 四时段
  const moBand=Array.from({length:12},()=>Array(4).fill(0)), bands=[[0,6,'深夜'],[6,12,'晨午'],[12,18,'午后'],[18,24,'晚间']];
  days.forEach(d=>{const x=DATA.day_details[d.period],mon=Number(d.period.slice(5,7))-1;if(x)bands.forEach(([a,b],bi)=>moBand[mon][bi]+=sumA((x.hourly||[]).slice(a,b)));});
  const moBandItems=[];for(let m=0;m<12;m++)bands.forEach((band,bi)=>[1e3,1e5,1e7,1e9].forEach((v,i)=>moBandItems.push({e:['🌑','🌓','🌕','☀️'][i],n:(m+1)+'月·'+band[2]+'·'+['初响','回声','盛放','传说'][i],d:(m+1)+'月 '+band[2]+'累计 '+fmtT(v)+' tk',tier:tierFor(i,4),ok:moBand[m][bi]>=v,secret:i===3})));
  cats.push({name:'月份四时',e:'🌗',items:moBandItems});

  // 模型 × 时段人格
  const modelBandItems=[];Object.entries(modelStats).forEach(([m,ms],mi)=>{const mh=Array(24).fill(0);Object.values(DATA.day_details||{}).forEach(x=>{const a=(x.hourly_models||{})[m]||[];a.forEach((v,i)=>mh[i]+=v||0);});bands.forEach(([a,b,nm],bi)=>{const v=sumA(mh.slice(a,b));[1e3,1e5,1e7].forEach((th,i)=>modelBandItems.push({e:'🤖',n:pretty(m)+'·'+nm+'·'+['邂逅','搭档','灵魂'][i],d:pretty(m)+' 在'+nm+'累计 '+fmtT(th)+' tk',tier:tierFor(i,3),ok:v>=th,secret:i===2}));});});
  cats.push({name:'模型时段羁绊',e:'🪢',items:modelBandItems});

  // 来源阶梯
  Object.entries(sourceTotals).forEach(([src,v])=>pushLadder('来源 · '+src,'📡',v,denseLog(1e3,1e13,36),' tk',fmtT,POOL_BIG));

  // 组合成就：总量、缓存、连续、模型、会话彼此交叉
  const combo=[];
  const totalBands=[1e5,1e6,1e7,1e8,1e9,1e10], cacheBands=[.1,.3,.5,.7,.9];
  totalBands.forEach((tv,ti)=>cacheBands.forEach((cv,ci)=>combo.push({e:'⚗️',n:'算力炼金·'+(ti+1)+'-'+(ci+1),d:'累计 '+fmtT(tv)+' 且缓存率 '+Math.round(cv*100)+'%',tier:tierFor(ti+ci,totalBands.length+cacheBands.length),ok:total>=tv&&cRatio>=cv,secret:ci>=3})));
  [3,7,14,30,60,100].forEach((sv,si)=>[1e5,1e6,1e7,1e8,1e9].forEach((tv,ti)=>combo.push({e:'🔥',n:'长燃引擎·'+sv+'×'+(ti+1),d:'连续 '+sv+' 天且累计 '+fmtT(tv),tier:tierFor(si+ti,10),ok:streak>=sv&&total>=tv,secret:si>=4})));
  [1,2,3,5,8,12].forEach((mv,mi)=>[10,50,100,500,1000].forEach((sv,si)=>combo.push({e:'🧩',n:'多元宇宙·'+mv+'×'+sv,d:'使用 '+mv+' 模型且拥有 '+sv+' 会话',tier:tierFor(mi+si,10),ok:models>=mv&&nSess>=sv,secret:mi>=4})));
  cats.push({name:'复合炼金术',e:'⚗️',items:combo});

  // 24 时刻 × 量级矩阵
  const hourItems=[]; const htok=[1e2,1e3,1e4,1e5,1e6];
  for(let hr=0;hr<24;hr++){ htok.forEach((v,i)=>{ const name=['夜巡','更夫','守夜','夜神','夜之王'][i]; hourItems.push({e:'🕒',n:String(hr).padStart(2,'0')+'点·'+name,d:String(hr).padStart(2,'0')+':00 烧 '+fmtT(v)+' tk',tier:tierFor(i,htok.length),ok:(h[hr]||0)>=v,secret:i>=3}); }); }
  cats.push({name:'时刻战士',e:'🕒',items:hourItems});
  // 星期矩阵
  const wdItems=[]; const wdt=[1e4,1e6,1e8,1e10]; WD.forEach((nm,w)=> wdt.forEach((v,i)=> wdItems.push({e:'▮',n:nm+['·学徒','·常客','·狂魔','·化身'][i],d:nm+'累计 '+fmtT(v)+' tk',tier:tierFor(i,wdt.length),ok:wd[w]>=v})) );
  cats.push({name:'星期人格',e:'📆',items:wdItems});
  // 月份矩阵
  const moItems=[]; const mot=[1e5,1e7,1e9]; for(let m=0;m<12;m++) mot.forEach((v,i)=> moItems.push({e:'🌙',n:(m+1)+'月'+['·起势','·丰收','·封神'][i],d:(m+1)+'月累计 '+fmtT(v)+' tk',tier:tierFor(i,mot.length),ok:mo[m]>=v}));
  cats.push({name:'月份里程碑',e:'🌙',items:moItems});
  // 每个用过模型一枚
  const modelItems=(DATA.models||[]).map((m,i)=>{const tot=sumWhere(days,d=>d.models[m]||0);return {e:'🤖',n:pretty(m)+'用户',d:'用过 '+pretty(m),tier:tierFor(i,Math.max(1,DATA.models.length)),ok:tot>0};});
  cats.push({name:'模型图鉴',e:'🤖',items:modelItems});

  // ---- 奇思妙想 / 隐藏彩蛋 ----
  const SE=[];
  const has=v=>total>=v;
  // 数字彩蛋
  const eggs=[
    [42,'宇宙答案'],[64,'六十四位'],[128,'半字节军团'],[256,'像素方阵'],[404,'成就未找到'],[418,'我是茶壶'],[451,'不可用'],[500,'服务器冒烟'],[520,'我爱你'],[666,'恶魔契约'],[777,'幸运七'],[888,'发发发'],[999,'长长久久'],[1024,'一千零二十四'],[1314,'一生一世'],[1337,'Leet'],[2048,'合成玩家'],[4096,'页大小'],[5200,'我爱你加长版'],[7777,'老虎机'],[8192,'八千字节'],[9000,'Over 9000'],[10000,'万事开头'],[16384,'十六K'],[23333,'笑出声'],[32768,'有符号边界'],[65535,'端口之王'],[65536,'无符号飞升'],[66666,'六六大顺'],[88888,'暴富预兆'],[99999,'九九归一'],[111111,'全一教'],[123456,'顺子'],[161803,'黄金比'],[271828,'自然底'],[314159,'圆周率'],[524288,'半兆'],[654321,'倒顺子'],[666666,'六道轮回'],[777777,'七星连珠'],[888888,'一路发'],[999999,'无限逼近'],[1048576,'一兆门槛'],[1234567,'连续升级'],[16777216,'真彩色'],[5201314,'真爱粉'],[10000000,'千万俱乐部'],[16777215,'RGB 白'],[33554432,'三十二兆'],[100000000,'亿万先生'],[1073741824,'一吉字节'],[2147483647,'整数之巅'],[4294967295,'无符号边界']
  ];
  eggs.forEach(([v,nm])=>SE.push({e:'🎰',n:nm,d:'token 含 / 达到 '+fmtT(v),tier:'gold',ok:has(v)||String(total).includes(String(v)),secret:true}));
  // 单日数字蛋
  [[666666,'单日六六六'],[888888,'单日发发发'],[50000000,'单日五千万'],[100000000,'单日破亿']].forEach(([v,nm])=>SE.push({e:'🥚',n:nm,d:'单日达到 '+fmtT(v),tier:'gold',ok:maxDay>=v,secret:true}));
  // 时段人格（按峰值）
  const persona=[['🌅','破晓行者',5,8],['☕','早C战士',8,11],['🍱','午间摸鱼',11,14],['🍵','下午茶王',14,18],['🌆','黄昏斗士',18,21],['🌙','夜行者',21,24],['🦉','修仙党',0,5]];
  persona.forEach(([e,nm,a,b])=>SE.push({e,n:nm,d:'峰值在 '+a+'-'+b+' 点',tier:'silver',ok:peak>=a&&peak<b}));
  SE.push({e:'🕛',n:'子夜战神',d:'峰值恰在 0 点',tier:'gold',ok:peak===0,secret:true});
  SE.push({e:'🐓',n:'晨型人',d:'峰值在 6 点',tier:'silver',ok:peak===6,secret:true});
  // 星期人格
  WD_PERSONA.forEach((nm,w)=>SE.push({e:'📆',n:nm,d:'用量最高的是 '+WD[w],tier:'silver',ok: wd[w]===Math.max(...wd)&&Math.max(...wd)>0,secret:w<5}));
  // 周末战士
  const wkend=wd[5]+wd[6], wkdayAvg=(wd[0]+wd[1]+wd[2]+wd[3]+wd[4])/(5||1);
  SE.push({e:'🏄',n:'周末战士',d:'周末日均 > 工作日',tier:'gold',ok:wkend/2>wkdayAvg,secret:true});
  SE.push({e:'💼',n:'打工人',d:'工作日 > 周末',tier:'silver',ok:wkdayAvg>wkend/2,secret:true});
  // 全天候 / 极端
  SE.push({e:'🌍',n:'全天候',d:'24 小时都有用量',tier:'gold',ok:hoursActive>=24});
  SE.push({e:'🎯',n:'专一',d:'只用 1 个模型',tier:'bronze',ok:models===1});
  SE.push({e:'🌈',n:'万花筒',d:'用过 ≥5 模型',tier:'gold',ok:models>=5});
  SE.push({e:'🦠',n:'话痨',d:'单会话 ≥500 轮',tier:'gold',ok:maxTurns>=500,secret:true});
  SE.push({e:'🗂️',n:'多面手',d:'≥5 个项目',tier:'silver',ok:nCwds>=5});
  SE.push({e:'🐢',n:'龟速',d:'日均 <1 万',tier:'bronze',ok:avgPerDay<1e4&&dayCount>5,secret:true});
  SE.push({e:'🚀',n:'爆发',d:'单日占总量 ≥40%',tier:'gold',ok:maxDay>=total*0.4&&total>0,secret:true});
  // 编程梗（接真实条件）
  const TR=[
    ['👋','Hello World', total>=1e4],['🐛','捉虫能手', calls>=1000],['🧹','洁癖', cRatio>=0.9],['💀','rm -rf 幸存者', total>=1e8],
    ['🌀','无限循环', streak>=30],['📦','囤积狂', nCwds>=30],['🤡','摸鱼王', streak<3 && dayCount>10],['🎲','随机种子', models>=4],
    ['🧊','冷启动', cRatio<0.1 && total>1e5],['🔥','热加载', cRatio>=0.99],['🪦','坟墓', nSess>=100],['⚙️','CRUD 战神', calls>=1e4],
    ['🧪','实验狂', nCwds>=10],['🪄','魔法师', maxTurns>=1000],['🦆','鸭子调试', peak>=0&&peak<4],['🎈','内存泄漏', nSess>=500],
    ['🧭','导航员', nCwds>=20],['🍄','蘑菇', peak>=0&&peak<4],['🛷','滑坡', streak<dayCount-5 && dayCount>20],['🎨','调色板', models>=6],
    ['🧩','拼图', nCwds>=15],['🔭','观星者', hoursActive>=20],['🦾','钢铁肝', total>=5e7],['🧠','脑力劳动者', calls>=5000],
    ['🍔','外卖续命', peak>=22||peak<2],['💤','失眠', hoursActive>=22],['🪞','照镜子', models===1],['🎵','单曲循环', models===1 && total>1e6],
    ['🧶','乱麻', nCwds>=40],['🏹','神射手', cRatio>=0.85],
    ['🌃','赛博夜行人',nightRatio>=.5],['🌄','朝九之前',morningRatio>=.5],['🏢','标准工时',workRatio>=.65],['🌆','下班才上班',eveningRatio>=.5],
    ['🎢','过山车',dailyCV>=1.5],['🧘','稳定发挥',dailyCV<=.15&&dayCount>=7],['📈','牛市',growthStreak>=7],['📉','熊市',declineStreak>=7],
    ['🚄','高速迭代',momentum>=1],['🪶','轻量会话',avgSession>0&&avgSession<1e4],['🐘','重量级会话',avgSession>=1e7],['🐋','利维坦会话',maxSession>=1e9],
    ['🏙️','项目都市',nCwds>=100],['🌌','项目星系',nCwds>=500],['💬','群聊现场',sessionsPerDay>=20],['🔕','静默少言',sessionsPerDay<1&&dayCount>=7],
    ['🥇','一枝独秀',topModelShare>=.9],['🤹','左右开弓',models>=2&&topModelShare<.65],['🌈','模型联合国',models>=8],['🎯','极致专注',modelHHI>=.95],
    ['🫧','均匀分布',modelHHI<=.3&&models>=4],['📥','海纳百川',inputTotal>=1e9],['📤','滔滔不绝',outputTotal>=1e8],['🧬','缓存播种者',cacheWrite>=1e8],
    ['🧱','上下文长城',tokensPerCall>=1e6],['⚡','闪电问答',tokensPerCall<1e3&&calls>=100],['🧺','批处理大师',callsPerDay>=1000],['🕰️','长线主义',dayCount>=365],
    ['🪄','Prompt 巫师',outputTotal>inputTotal],['📚','上下文图书馆',inputTotal>=outputTotal*20&&outputTotal>0],['♻️','循环利用',cr>inputTotal],['🧯','缓存灭火器',cRatio>=.95&&total>=1e7],
    ['🧑‍🚀','全栈宇航员',nCwds>=20&&models>=5&&hoursActive>=18],['🧑‍💻','真正的程序员',nightRatio>=.4&&calls>=10000],['☕','咖啡编译器',h[9]>0&&h[14]>0&&h[21]>0],['🍜','泡面时区',h[0]+h[1]+h[2]>=hTotal*.25],
    ['🧿','零点观测站',h[0]>=maxHour*.8&&maxHour>0],['🐓','早起提交',h[6]>=maxHour*.8&&maxHour>0],['🥪','午休提交',h[12]+h[13]>=hTotal*.2],['🌇','晚高峰提交',h[18]+h[19]>=hTotal*.25],
    ['📆','周一启动器',wd[0]===Math.max(...wd)],['🎉','周五释放',wd[4]===Math.max(...wd)],['🏖️','双休日构建',wd[5]+wd[6]>(sumA(wd.slice(0,5))/5)*2],['🛠️','工作日机器',sumA(wd.slice(0,5))>=sumA(wd.slice(5))*4],
    ['🔬','微服务人格',avgProject<1e6&&nCwds>=10],['🗿','单体巨石',maxProject>=total*.8&&nCwds>0],['🪐','多项目轨道',nCwds>=50&&maxProject<total*.3],['🧳','项目旅行家',nCwds>=dayCount&&dayCount>10],
    ['🎛️','参数调优师',models>=3&&cRatio>=.7],['🔋','满电运行',streak>=100&&hoursActive>=18],['🕳️','Token 黑洞',maxDay>=1e9],['🌋','单日喷发',maxDay>=avgPerDay*8&&dayCount>=7],
    ['🧊','绝对零度',total===0],['🌱','第一粒 Token',total>0],['🛤️','万里长征',dayCount>=1000],['🏛️','数字文明',total>=1e12]
  ];
  TR.forEach(([e,nm,ok])=>SE.push({e,n:nm,d:nm,tier:'silver',ok,secret:true}));
  // 星座/生肖（按生成日期，必解锁其一）
  const ZODIAC=[['♈','白羊'],['♉','金牛'],['♊','双子'],['♋','巨蟹'],['♌','狮子'],['♍','处女'],['♎','天秤'],['♏','天蝎'],['♐','射手'],['♑','摩羯'],['♒','水瓶'],['♓','双鱼']];
  const gd=generatedDate(), gm=gd.getMonth()+1, gday=gd.getDate();
  const zidx=(gm===12&&gday>=22)||gm<=1&&gday<20?9:gm<=2?10:gm<=3?11:gm<=4?0:gm<=5?1:gm<=6?2:gm<=7?3:gm<=8?4:gm<=9?5:gm<=10?6:gm<=11?7:8;
  ZODIAC.forEach((z,i)=>SE.push({e:z[0],n:'星座·'+z[1],d:'今日星座 '+z[1],tier:'bronze',ok:i===zidx}));
  const SX=['🐀鼠','🐂牛','🐅虎','🐇兔','🐉龙','🐍蛇','🐎马','🐐羊','🐒猴','🐓鸡','🐕狗','🐖猪'];
  const sxIdx=(gd.getFullYear()-4)%12;
  SX.forEach((s,i)=>SE.push({e:'🔮',n:'生肖·'+s,d:'今年生肖 '+s,tier:'bronze',ok:i===sxIdx}));
  // 节日（按 mm-dd）
  const fest=[['01-01','元旦'],['02-14','情人节'],['03-08','妇女节'],['03-14','圆周率日'],['04-01','愚人节'],['04-22','地球日'],['05-01','劳动节'],['05-04','青年节'],['05-17','电信日'],['06-01','儿童节'],['07-01','建党节'],['07-17','世界 Emoji 日'],['08-15','抗战胜利'],['09-10','教师节'],['09-13','程序员节'],['10-01','国庆'],['10-24','程序员节 1024'],['10-31','万圣节'],['11-11','双十一'],['12-24','平安夜'],['12-25','圣诞节']];
  const today=String(gm).padStart(2,'0')+'-'+String(gday).padStart(2,'0');
  fest.forEach(([d,nm])=>SE.push({e:'🎉',n:'节日·'+nm,d:'在 '+nm+' 跑了统计',tier:'silver',ok:d===today,secret:true}));
  const solar=['小寒','大寒','立春','雨水','惊蛰','春分','清明','谷雨','立夏','小满','芒种','夏至','小暑','大暑','立秋','处暑','白露','秋分','寒露','霜降','立冬','小雪','大雪','冬至'];
  const todayOrdinal=Math.floor(Date.UTC(gd.getFullYear(),gd.getMonth(),gd.getDate())/86400000);
  solar.forEach((nm,i)=>{const target=Math.round(i*365/24),now=todayOrdinal-Math.floor(Date.UTC(gd.getFullYear(),0,1)/86400000);SE.push({e:'🌿',n:'节气·'+nm,d:'在'+nm+'附近生成报告',tier:i%6===0?'gold':'bronze',ok:Math.abs(now-target)<=2,secret:true});});
  const dateEggs=[['镜像日期',today.split('-').join('')===today.split('-').join('').split('').reverse().join('')],['双数之日',/[02468]{4}/.test(today.replace('-',''))],['幸运七日',today.includes('07')],['六六之日',today.includes('06')],['八八之日',today.includes('08')],['连续日期',/123|234|345|456|567|678|789/.test(today.replace('-',''))],['月日相同',gm===gday],['月末守望',gday===new Date(gd.getFullYear(),gm,0).getDate()]];
  dateEggs.forEach(([nm,ok])=>SE.push({e:'📟',n:nm,d:'生成日期触发：'+nm,tier:'silver',ok,secret:true}));
  cats.push({name:'奇思妙想 · 隐藏',e:'✨',items:SE});

  const finalized=finalizeAchievements(cats),ALL=[].concat(...finalized.map(c=>c.items));
  const got=ALL.filter(b=>b.ok).length;
  return {cats:finalized, all:ALL, got, pct: ALL.length? got/ALL.length:0};
}
function achievementDateLabel(b){
  if(!b.unlockDay)return achievementCopy('解锁日期不可从当前聚合数据还原','Unlock date cannot be recovered from current aggregates');
  if(b.unlockPrecision==='range-boundary')return achievementCopy('报告范围开始时已达成','Already achieved at the start of this report');
  return achievementCopy('本报告范围内首次达到 '+b.unlockDay,'First reached within this report on '+b.unlockDay);
}
function achievementTimeline(all){
  const groups={};all.filter(b=>b.ok&&b.unlockDay).forEach(b=>{const key=b.category+'|'+b.unlockDay,current=groups[key];if(!current||({bronze:0,silver:1,gold:2,prismatic:3}[b.tier]||0)>({bronze:0,silver:1,gold:2,prismatic:3}[current.tier]||0)||(b.target||0)>(current.target||0))groups[key]=Object.assign({},b,{crossed:(current?.crossed||0)+1});else current.crossed=(current.crossed||1)+1;});
  return Object.values(groups).sort((a,b)=>b.unlockDay.localeCompare(a.unlockDay)||({prismatic:3,gold:2,silver:1,bronze:0}[b.tier]-{prismatic:3,gold:2,silver:1,bronze:0}[a.tier]));
}
function nextAchievementGoals(all){
  const byCategory={};all.filter(b=>!b.ok&&b.nearEligible).forEach(b=>{if(!byCategory[b.category]||(b.target||Infinity)<byCategory[b.category].target)byCategory[b.category]=b;});
  return Object.values(byCategory).sort((a,b)=>b.progress-a.progress||({prismatic:3,gold:2,silver:1,bronze:0}[b.tier]-{prismatic:3,gold:2,silver:1,bronze:0}[a.tier])||(a.target-b.target)).slice(0,3);
}
function achievementScopeKey(){return 'v2|'+(DATA.anonymized?'anon':'raw')+'|'+(DATA.source||[]).join(',')+'|'+(DATA.range?.since||'all');}
function compareAchievementSnapshot(all){
  const key='tk-achievements-v2',scope=achievementScopeKey(),generated=String(DATA.generated||''),ids=all.filter(b=>b.ok).map(b=>b.id),fresh=new Set();let store={};
  try{store=JSON.parse(localStorage.getItem(key)||'{}')||{};}catch(e){}
  const previous=store[scope];if(previous&&previous.generated!==generated){const known=new Set(previous.ids||[]);ids.forEach(id=>{if(!known.has(id))fresh.add(id);});}
  store[scope]={generated,ids};const entries=Object.entries(store).sort((a,b)=>String(b[1].generated).localeCompare(String(a[1].generated))).slice(0,8);try{localStorage.setItem(key,JSON.stringify(Object.fromEntries(entries)));}catch(e){}
  return fresh;
}
function achievementStoryText(b){return dashboardLanguage==='en'?(b.storyEn||englishText(b.story||b.d)):(b.story||b.d);}
function achievementNameText(b){
  if(dashboardLanguage!=='en')return b.n;
  const translated=englishText(b.n);
  if(!/[㐀-鿿]/.test(translated))return translated;
  const suffix=String(b.n).match(/ · (\d+)$/),category=englishText(b.category||''),base=category&&!/[㐀-鿿]/.test(category)?category:'Achievement';
  return suffix?base+' · '+suffix[1]:base;
}
function achievementPrestigeText(b){return dashboardLanguage==='en'?({bronze:'Catalog Bronze tier',silver:'Catalog Silver tier',gold:'Catalog Gold tier',prismatic:'Catalog Prismatic tier'}[b.tier]||'Catalog Bronze tier'):b.prestige;}
function badgeCell(b){
  const masked=b.secret&&!b.ok,cls='badge '+(b.ok?('on tier-'+b.tier):'off')+(b.secret?' secret':'')+(b.isNew?' is-new':''),english=dashboardLanguage==='en',status=achievementCopy(b.ok?'已解锁':'未解锁',b.ok?'Unlocked':'Locked'),date=b.ok?'，'+achievementDateLabel(b):'',progress=b.target!=null?'，当前 '+fmt(Math.round(b.current||0))+'，目标 '+fmt(Math.round(b.target)):'',name=achievementNameText(b);
  const label=masked?achievementCopy('隐藏成就，达成自动揭晓','Secret achievement, revealed when unlocked'):english?[name,status,achievementPrestigeText(b),...(b.ok?[achievementDateLabel(b)]:[]),...(b.target!=null?['Current '+fmt(Math.round(b.current||0)),'target '+fmt(Math.round(b.target))]:[])].join(', '):name+'，'+status+'，'+achievementPrestigeText(b)+date+progress;
  const meta=masked?'':(b.ok?(b.unlockDay?'达成于 '+b.unlockDay:'已达成'):(b.target!=null?(b.target>=1?Math.round(b.progress*100)+'% · 还差 '+human(Math.ceil(b.remaining)):Math.round(b.progress*100)+'%'):''));
  return '<button type=button class="'+cls+'" data-ach-id="'+esc(b.id)+'" aria-label="'+esc(label)+'"'+(masked?' disabled':'')+'><span class=ring>'+(masked?'❓':(b.ok?b.e:'🔒'))+'</span><span class=nm>'+(masked?'???':esc(name))+'</span><span class=dc>'+(masked?'隐藏':esc(achievementStoryText(b)))+'</span>'+(meta?'<span class=bd>'+esc(meta)+'</span>':'')+'</button>';
}
let _ach=null,_newAchievements=new Set();
function renderBadges(){
  _ach=getBadgeData();const a=_ach;_newAchievements=compareAchievementSnapshot(a.all);a.all.forEach(b=>b.isNew=_newAchievements.has(b.id));
  const timeline=achievementTimeline(a.all),latest=timeline[0]||a.all.filter(b=>b.ok).sort((x,y)=>({prismatic:3,gold:2,silver:1,bronze:0}[y.tier]-{prismatic:3,gold:2,silver:1,bronze:0}[x.tier]))[0],goals=nextAchievementGoals(a.all);
  document.getElementById('ach-meta').innerHTML=dashboardLanguage==='en'?'Unlocked <b>'+fmt(a.got)+'</b> · '+(_newAchievements.size?'<b>'+_newAchievements.size+'</b> new on this device':'Local snapshot collection'):'已解锁 <b>'+fmt(a.got)+'</b> 枚 · '+(_newAchievements.size?'<b>'+_newAchievements.size+'</b> 枚本设备新观察':'本地快照收藏');
  document.getElementById('ach-scope').textContent=dashboardLanguage==='en'?'Full report · history and achievements use the complete report, not the date range':'全报告 · 历史与成就按完整报告统计，不受日期范围筛选';
  document.getElementById('ach-latest').innerHTML=latest?'<div class=ach-latest-card><div class="ach-latest-icon tier-'+latest.tier+'">'+latest.e+'</div><div class=ach-latest-copy><h3>'+esc(achievementNameText(latest))+'</h3><p>'+esc(achievementStoryText(latest))+(latest.crossed>1?' · '+achievementCopy('同日跨越 '+latest.crossed+' 个门槛','Crossed '+latest.crossed+' thresholds on the same day'):'')+'</p></div><div class=ach-latest-meta><span class=ach-rank>'+esc(achievementPrestigeText(latest))+(latest.thresholdRank?achievementCopy(' · 该阶梯前 '+latest.thresholdRank+'% 门槛',' · Top '+latest.thresholdRank+'% threshold in this track'):'')+'</span><span class=ach-date>'+esc(achievementDateLabel(latest))+'</span>'+(_newAchievements.has(latest.id)?'<span class=ach-new>本设备新观察到</span>':'')+'</div></div>':'<div class=ach-empty>还没有可展示的已解锁成就。</div>';
  const preview=document.getElementById('ach-preview'),earned=earnedAchievements(a.all);preview.innerHTML=earned.length?'<span class=ach-preview-label>'+achievementCopy('点选徽章，看每项成就的含义和达成条件','Select a badge to see what it means and how to unlock it')+'</span><div class=ach-preview-grid>'+earned.slice(0,4).map(badgeCell).join('')+'</div>':'<span class=ach-preview-label>'+achievementCopy('还没有已解锁成就；完整图鉴中可查看普通成就的目标。','No achievements unlocked yet; browse regular goals in the full archive.')+'</span>';
  const previewById=new Map(earned.slice(0,4).map(b=>[b.id,b]));preview.querySelectorAll('.badge').forEach(el=>el.addEventListener('click',()=>{const b=previewById.get(el.dataset.achId);if(b)openAchievementsFor(b,el);}));
  document.getElementById('ach-timeline').innerHTML=timeline.slice(0,5).map(b=>'<li><span class=ati>'+b.e+'</span><span><b>'+esc(achievementNameText(b))+'</b><small>'+esc(achievementPrestigeText(b))+(b.crossed>1?' · '+achievementCopy('同日跨越 '+b.crossed+' 个门槛','Crossed '+b.crossed+' thresholds on the same day'):'')+'</small></span><time datetime="'+b.unlockDay+'">'+b.unlockDay+'</time></li>').join('')||'<li class=ach-empty>当前聚合快照无法还原精确达成日期。</li>';
  document.getElementById('ach-goals').innerHTML=goals.map(b=>'<article class=ach-goal><div class=ach-goal-head><b>'+b.e+' '+esc(achievementNameText(b))+'</b><span>'+esc(achievementPrestigeText(b))+'</span></div><div class=ach-goal-track aria-label="'+esc(achievementNameText(b)+' '+achievementCopy('进度 ','progress ')+Math.round(b.progress*100)+'%')+'"><i style="width:'+Math.max(2,b.progress*100).toFixed(1)+'%"></i></div><div class=ach-goal-foot><span>'+fmt(Math.round(b.current))+' / '+fmt(Math.round(b.target))+'</span><strong>还差 '+fmt(Math.ceil(b.remaining))+'</strong></div></article>').join('')||'<div class=ach-empty>当前没有适合推荐的单调目标。</div>';
  const darkTheme=effectiveTheme()==='dark',TCOL=darkTheme?{bronze:'#AC8E68',silver:'#98989D',gold:'#FF9F0A',prismatic:'#0A84FF'}:{bronze:'#c08457',silver:'#b8c0cc',gold:'#f0b429',prismatic:'linear-gradient(90deg,#5b8def,#a78bfa,#f472b6,#14b8a6)'},TLB={bronze:'青铜',silver:'白银',gold:'黄金',prismatic:'彩钻'},TORD=['prismatic','gold','silver','bronze'],trows=TORD.map(t=>{const bs=a.all.filter(b=>b.tier===t),g=bs.filter(b=>b.ok).length;return {t,g,n:bs.length,pct:bs.length?g/bs.length:0};}),top=TORD.find(t=>trows.find(r=>r.t===t&&r.g>0))||'bronze';
  document.getElementById('ach-collection-summary').innerHTML='<div><b>'+fmt(a.got)+'</b>已解锁</div><div><b>'+TLB[top]+'</b>最高阶位</div><div><b>'+fmt(a.all.length)+'</b>图鉴总数</div>';
  document.getElementById('ach-tiers').innerHTML=trows.map(r=>'<div class=trow><span class=tl><i style="background:'+(darkTheme?TCOL[r.t]:(r.t==='prismatic'?'#a78bfa':TCOL[r.t]))+'"></i>'+TLB[r.t]+'</span><span class=tbar><j style="width:'+(r.pct*100).toFixed(1)+'%;background:'+TCOL[r.t]+'"></j></span><span class=tv>'+r.g+'/'+r.n+'</span></div>').join('');
  document.getElementById('ach-prestige-note').textContent='图鉴阶位与“该阶梯前 X% 门槛”只描述本地目录中的门槛位置，不是全球用户稀有度。';
  if(_newAchievements.size){const strongest=a.all.filter(b=>_newAchievements.has(b.id)).sort((x,y)=>({prismatic:3,gold:2,silver:1,bronze:0}[y.tier]-{prismatic:3,gold:2,silver:1,bronze:0}[x.tier]))[0],card=document.getElementById('section-achievements');card.classList.remove('ach-celebrate');void card.offsetWidth;card.classList.add('ach-celebrate');toast(dashboardLanguage==='en'?'🏆 '+_newAchievements.size+' new achievement'+(_newAchievements.size===1?'':'s')+' observed on this device':'🏆 本设备新观察到 '+_newAchievements.size+' 枚成就');if(strongest&&['gold','prismatic'].includes(strongest.tier)&&document.documentElement.dataset.motion==='full')confetti();}
}
let achievementSelected=null;
function achievementDetail(b){
  achievementSelected=b;
  const english=dashboardLanguage==='en',date=b.ok?achievementDateLabel(b):(english?'Not unlocked yet':'尚未达成'),progress=b.target!=null?(english?'Current <b>'+fmt(Math.round(b.current||0))+'</b> / target <b>'+fmt(Math.round(b.target))+'</b>'+(b.ok?'':' · <b>'+fmt(Math.ceil(b.remaining))+'</b> remaining'):'当前 <b>'+fmt(Math.round(b.current||0))+'</b> / 目标 <b>'+fmt(Math.round(b.target))+'</b>'+(b.ok?'':' · 还差 <b>'+fmt(Math.ceil(b.remaining))+'</b>')):'';
  const status=english?(b.ok?'Unlocked':'Locked'):(b.ok?'已解锁':'未解锁'),prestige=achievementPrestigeText(b),rank=b.thresholdRank?(english?' · Top '+b.thresholdRank+'% threshold in this track':' · 该阶梯前 '+b.thresholdRank+'% 门槛'):'',name=achievementNameText(b);
  document.getElementById('ach-detail').innerHTML='<b>'+esc(b.e+' '+name)+'</b> · '+esc(status)+' · '+esc(prestige)+rank+'<strong class=ach-story data-i18n-skip>'+esc(achievementStoryText(b))+'</strong><span class=ach-condition>'+(english?'Unlock condition: ':'达成条件：')+esc(english?englishText(b.d):b.d)+'</span><span>'+esc(date)+(progress?' · '+progress:'')+'</span><small>'+(english?'Scope: current report snapshot. Tiers do not represent global user rarity.':'范围语义：当前报告快照。阶位不是全球用户稀有度。')+'</small>';
}
function achievementCategory(c,items,open,index){
  const g=items.filter(b=>b.ok).length,collapsed=open?'':' collapsed',contentId='ach-cat-'+index;
  return '<div class="cat'+collapsed+'" data-ach-cat="'+esc(c.name)+'"><button type=button class=cat-h aria-expanded="'+(open?'true':'false')+'" aria-controls="'+contentId+'"><span class=ce>'+c.e+'</span><span>'+c.name+'</span><span class=cc><b>'+g+'</b> / '+items.length+'</span><span class=chev aria-hidden=true>▼</span></button><div class=cat-grid id="'+contentId+'">'+(open?items.map(badgeCell).join(''):'')+'</div></div>';
}
function earnedAchievements(all){
  const rank={prismatic:3,gold:2,silver:1,bronze:0};
  return all.filter(b=>b.ok).sort((a,b)=>(b.unlockDay||'').localeCompare(a.unlockDay||'')||(rank[b.tier]-rank[a.tier])||a.id.localeCompare(b.id));
}
function achievementSearchText(b){return b.secret&&!b.ok?'隐藏成就':b.category+' '+englishText(b.category)+' '+b.n+' '+achievementNameText(b)+' '+b.story+' '+b.storyEn+' '+b.d+' '+englishText(b.d);}
const ACHIEVEMENT_PAGE_SIZE=24;
function achievementCopy(zh,en){return dashboardLanguage==='en'?en:zh;}
let achievementEarnedShown=ACHIEVEMENT_PAGE_SIZE,achievementEarnedRendered=0,achievementEarnedSource=null;
function renderEarnedAchievements(a){
  const earned=earnedAchievements(a.all),grid=document.getElementById('ach-earned-grid'),more=document.getElementById('ach-earned-more'),shown=Math.min(achievementEarnedShown,earned.length);
  const start=achievementEarnedSource===a&&achievementEarnedRendered<=shown?achievementEarnedRendered:0;
  if(!start)grid.replaceChildren();
  const added=earned.slice(start,shown),byId=new Map(added.map(b=>[b.id,b]));
  grid.insertAdjacentHTML('beforeend',added.map(badgeCell).join(''));
  if(!earned.length)grid.innerHTML='<p class=ach-empty>'+achievementCopy('当前报告没有已解锁成就。下方按分类查看普通成就目标。','No achievements unlocked in this report. Browse regular goals by category below.')+'</p>';
  grid.querySelectorAll('.badge').forEach(el=>{const b=byId.get(el.dataset.achId);if(b)el.addEventListener('click',()=>achievementDetail(b));});
  achievementEarnedSource=a;achievementEarnedRendered=shown;
  document.getElementById('ach-earned-count').textContent=shown+' / '+earned.length+achievementCopy(' 枚',' unlocked');
  more.hidden=shown===earned.length;more.textContent=achievementCopy('加载更多已解锁成就（还剩 ','Load more unlocked achievements (')+(earned.length-shown)+achievementCopy(' 枚）',' remaining)');
}
function renderAchievements(q){
  if(!_ach)_ach=getBadgeData();const a=_ach;q=(q||'').trim().toLowerCase();const filter=document.getElementById('ach-filter').value,okFilter=b=>filter==='all'||(filter==='on'&&b.ok)||(filter==='off'&&!b.ok)||(filter==='secret'&&b.secret)||b.tier===filter;
  const showEarned=!q&&filter==='all';document.getElementById('ach-earned').hidden=!showEarned;if(showEarned)renderEarnedAchievements(a);
  document.getElementById('ach-modal-meta').innerHTML='已解锁 <b>'+a.got+'</b> / '+a.all.length+' · 图鉴阶位并非全球稀有度';let shown=0,visibleCats=0;const forceOpen=!!q||filter!=='all';
  const body=a.cats.map((c,index)=>{let items=c.items.filter(okFilter);if(q)items=items.filter(b=>achievementSearchText(b).toLowerCase().includes(q));if(!items.length)return '';shown+=items.length;visibleCats++;return achievementCategory(c,items,forceOpen,index);}).join('');
  document.getElementById('ach-body').innerHTML='<div class=ach-stats>'+(dashboardLanguage==='en'
    ?'<span>By category · <b>'+shown+'</b> shown</span><span><b>'+visibleCats+'</b> categories</span><span>Catalog total <b>'+a.all.length+'</b></span><span>Rendered on expand</span>'
    :'<span>按分类浏览 · 当前显示 <b>'+shown+'</b> 枚</span><span><b>'+visibleCats+'</b> 个分类</span><span>总图鉴 <b>'+a.all.length+'</b> 枚</span><span>展开分类时按需渲染</span>')+'</div>'+body;
  const byId=new Map(a.all.map(b=>[b.id,b]));const bindBadges=root=>root.querySelectorAll('.badge[data-ach-id]').forEach(el=>{const b=byId.get(el.dataset.achId);if(b)el.addEventListener('click',()=>achievementDetail(b));});bindBadges(document.getElementById('ach-body'));
  document.querySelectorAll('#ach-body .cat-h').forEach(h=>h.addEventListener('click',()=>{const cat=h.parentElement,grid=cat.querySelector('.cat-grid');if(cat.classList.contains('collapsed')){const c=a.cats.find(x=>x.name===cat.dataset.achCat);if(!c)return;let items=c.items.filter(okFilter);if(q)items=items.filter(b=>achievementSearchText(b).toLowerCase().includes(q));if(!grid.childElementCount){grid.innerHTML=items.map(badgeCell).join('');bindBadges(grid);}cat.classList.remove('collapsed');h.setAttribute('aria-expanded','true');}else{cat.classList.add('collapsed');h.setAttribute('aria-expanded','false');}}));
}
function showAchievements(returnFocus){renderAchievements(document.getElementById('ach-search').value);const modal=document.getElementById('ach-modal');if(!modal.classList.contains('open'))openModal(modal,document.getElementById('ach-search'),returnFocus||document.getElementById('ach-open'));}
function hideAchievements(){const modal=document.getElementById('ach-modal');if(modal.classList.contains('open'))closeModal(modal);achievementSelected=null;document.getElementById('ach-detail').textContent=achievementCopy('选择一枚成就查看状态、日期、目标与图鉴阶位。','Select an achievement to see its status, date, goal, and catalog tier.');}
function syncAuxViewFromState(){if(auxView==='achievements')showAchievements();else hideAchievements();}
function openAchievements(returnFocus){
  if(auxView==='achievements'){showAchievements(returnFocus);return;}
  auxView='achievements';achievementHistoryOwned=true;showAchievements(returnFocus);if(!restoringView&&history.pushState)history.pushState({tokensAuxView:'achievements'},'',viewURL());
}
function openAchievementsFor(b,returnFocus){
  if(!b.ok)return;openAchievements(returnFocus);achievementDetail(b);
}
function closeAchievements(){
  if(auxView!=='achievements'){hideAchievements();return;}
  if(achievementHistoryOwned&&history.length>1){history.back();return;}
  auxView=null;achievementHistoryOwned=false;hideAchievements();syncViewURL(true);
}
document.getElementById('ach-open').addEventListener('click',()=>openAchievements(document.getElementById('ach-open')));
document.getElementById('ach-view-earned').addEventListener('click',()=>{document.getElementById('ach-filter').value='all';document.getElementById('ach-search').value='';openAchievements(document.getElementById('ach-view-earned'));});
document.getElementById('ach-earned-more').addEventListener('click',()=>{achievementEarnedShown+=ACHIEVEMENT_PAGE_SIZE;renderEarnedAchievements(_ach);});
document.getElementById('ach-copy').addEventListener('click',()=>copyText(portableViewURL()).then(ok=>toast(ok?'成就册链接已复制':'复制失败，请从地址栏复制')));
document.getElementById('ach-x').addEventListener('click',closeAchievements);
document.getElementById('ach-modal').addEventListener('click',e=>{if(e.target.id==='ach-modal')closeAchievements();});document.getElementById('ach-modal').addEventListener('keydown',e=>trapModalFocus(e,e.currentTarget));
document.getElementById('ach-search').addEventListener('input',e=>renderAchievements(e.target.value));
document.getElementById('ach-filter').addEventListener('change',()=>renderAchievements(document.getElementById('ach-search').value));
document.getElementById('ach-confetti').addEventListener('click',()=>{ confetti(); toast('🎉 庆祝本地收藏：'+fmt(_ach?_ach.got:0)+' 枚已解锁成就'); });

/* ---- 会话时间轴回放 ---- */
let rp={series:[],i:0,timer:null,sid:null,label:''};
function renderReplaySeries(){
  const s=rp.series;
  document.getElementById('replay-title').textContent=rp.label||'未命名会话';
  document.getElementById('replay-sub').textContent=s.length+' 轮'+(s.length>=200?'（最近 200 轮）':'')+' · 共 '+human(sumList(s))+' token · 横轴为轮次，不代表真实耗时';
  const scrub=document.getElementById('replay-scrub');scrub.max=String(s.length-1);scrub.value=String(rp.i);
  drawECG(rp.i);
}
function openReplay(sid,label){
  const s=DATA.session_series[sid]||[];
  if(!s.length){ toast('该会话无逐轮数据'); return; }
  rp.series=s;rp.i=0;rp.sid=sid;rp.label=label||'未命名会话';
  const modal=document.getElementById('replay-modal');openModal(modal,document.getElementById('replay-x'));
  renderReplaySeries();
}
function closeReplay(){if(rp.timer){clearInterval(rp.timer);}rp={series:[],i:0,timer:null,sid:null,label:''};document.getElementById('replay-play').textContent='▶ 播放';closeModal(document.getElementById('replay-modal'));}
function refreshedReplayState(current,data){
  if(!current.sid)return current;
  const series=data.session_series?.[current.sid]||[];
  if(!series.length)return null;
  return {...current,series,i:Math.min(current.i,series.length-1),timer:null};
}
function drawECG(index){
  const s=rp.series, W=700,H=160, max=Math.max(1,...s), n=s.length;
  let line=''; s.forEach((v,i)=>{ const x=i/Math.max(1,n-1)*W, y=H-6-(v/max)*(H-12); line+=(i?'L':'M')+x.toFixed(1)+' '+y.toFixed(1)+' '; });
  const cur=Math.max(0,Math.min(n-1,Math.round(index))),cx=cur/Math.max(1,n-1)*W,cy=H-6-(s[cur]||0)/max*(H-12),total=sumList(s),cum=sumList(s.slice(0,cur+1));rp.i=cur;
  document.getElementById('replay-ecg').innerHTML='<path d="'+line+'L '+W+' '+H+' L 0 '+H+' Z" fill=var(--accent-soft)/><path d="'+line+'" fill=none stroke=var(--accent-2) stroke-width=1.5/>'
    +'<line x1="'+cx.toFixed(1)+'" y1=0 x2="'+cx.toFixed(1)+'" y2='+H+' stroke=var(--accent)/><circle cx="'+cx.toFixed(1)+'" cy="'+cy.toFixed(1)+'" r=3.5 fill=var(--accent)/>';
  document.getElementById('replay-pos').textContent=(cur+1)+'/'+n;
  const scrub=document.getElementById('replay-scrub');scrub.value=String(cur);scrub.setAttribute('aria-valuetext','第 '+(cur+1)+' 轮，'+fmt(s[cur]||0)+' Token，累计 '+(total?cum/total*100:0).toFixed(1)+'%');
  document.getElementById('replay-stats').innerHTML='<span>当前轮 '+fmt(s[cur]||0)+' tk</span><span>累计 '+fmt(cum)+' tk</span><span>累计占比 '+(total?cum/total*100:0).toFixed(1)+'%</span>';
}
document.getElementById('replay-x').addEventListener('click',closeReplay);
document.getElementById('replay-modal').addEventListener('keydown',e=>trapModalFocus(e,e.currentTarget));
document.getElementById('replay-modal').addEventListener('click',e=>{ if(e.target.id==='replay-modal') closeReplay(); });
function stopReplay(){if(rp.timer){clearInterval(rp.timer);rp.timer=null;document.getElementById('replay-play').textContent='▶ 播放';}}
document.getElementById('replay-scrub').addEventListener('input',e=>{stopReplay();drawECG(Number(e.target.value||0));});
document.getElementById('replay-ecg').addEventListener('pointerdown',e=>{stopReplay();const r=e.currentTarget.getBoundingClientRect(),index=(e.clientX-r.left)/Math.max(1,r.width)*Math.max(0,rp.series.length-1);drawECG(index);});
document.getElementById('replay-play').addEventListener('click',function(){
  if(rp.timer){ clearInterval(rp.timer); rp.timer=null; this.textContent='▶ 播放'; return; }
  if(rp.series.length<2) return; let index=rp.i;if(index>=rp.series.length-1)index=-1;this.textContent='⏸ 暂停';
  rp.timer=setInterval(()=>{ index++; if(index>=rp.series.length-1){index=rp.series.length-1;clearInterval(rp.timer);rp.timer=null;this.textContent='▶ 播放';}drawECG(index); },120);
});

// 双击页面空白：模型色数据尘埃
(function(){
  document.addEventListener('dblclick',e=>{
    if(e.target.closest('button,input,label,a,.card,svg'))return;
    const cs=activeModelColors(),fallbackColor=effectiveTheme()==='dark'?themeToken('--accent','#0A84FF'):'#7aa2f7';for(let i=0;i<38;i++){const d=document.createElement('i');d.style.cssText='position:fixed;z-index:110;pointer-events:none;left:'+e.clientX+'px;top:'+e.clientY+'px;width:'+(3+i%4)+'px;height:'+(3+i%4)+'px;border-radius:50%;background:'+(cs[i%Math.max(1,cs.length)]||fallbackColor)+';transition:transform .85s cubic-bezier(.15,.7,.2,1),opacity .85s';document.body.appendChild(d);requestAnimationFrame(()=>{const a=i/38*Math.PI*2,r=40+(i%9)*9;d.style.transform='translate('+Math.cos(a)*r+'px,'+Math.sin(a)*r+'px) scale(.2)';d.style.opacity='0';});setTimeout(()=>d.remove(),900);}
  });
})();

// 光标彗星：单 Canvas + 固定粒子池，不持续创建 DOM
(function(){
  const canvas=document.getElementById('comet-canvas'),ctx=canvas.getContext('2d'),particles=Array.from({length:28},()=>({life:0}));let cursor=0,raf=0,last=0,allocated=false;
  function release(){if(raf)cancelAnimationFrame(raf);raf=0;particles.forEach(p=>p.life=0);canvas.width=1;canvas.height=1;allocated=false;}
  function resize(){if(document.documentElement.dataset.motion!=='full'){release();return;}const dpr=Math.min(1.5,devicePixelRatio||1),maxPixels=8000000,scale=Math.min(dpr,Math.sqrt(maxPixels/Math.max(1,innerWidth*innerHeight)));canvas.width=Math.max(1,Math.round(innerWidth*scale));canvas.height=Math.max(1,Math.round(innerHeight*scale));canvas.style.width=innerWidth+'px';canvas.style.height=innerHeight+'px';ctx.setTransform(scale,0,0,scale,0,0);allocated=true;}
  function tick(){raf=0;ctx.clearRect(0,0,innerWidth,innerHeight);let alive=false;particles.forEach(p=>{if(p.life<=0)return;p.life-=.055;p.x+=p.vx;p.y+=p.vy;p.vy+=.015;const a=Math.max(0,p.life);ctx.globalAlpha=a;ctx.fillStyle=p.color;ctx.shadowColor=p.color;ctx.shadowBlur=8;ctx.beginPath();ctx.arc(p.x,p.y,p.size*a,0,Math.PI*2);ctx.fill();alive=true;});ctx.globalAlpha=1;ctx.shadowBlur=0;if(alive&&!document.hidden)raf=requestAnimationFrame(tick);}
  function spawn(e){if(document.documentElement.dataset.motion!=='full'||document.hidden)return;const now=performance.now();if(now-last<38)return;last=now;const colors=activeModelColors(),fallbackColor=effectiveTheme()==='dark'?themeToken('--accent','#0A84FF'):'#7aa2f7',p=particles[cursor++%particles.length];p.x=e.clientX;p.y=e.clientY;p.vx=-.6+(cursor%5)*.3;p.vy=.7+(cursor%7)*.18;p.size=2+(cursor%4)*.55;p.life=1;p.color=colors.length?colors[cursor%colors.length]:fallbackColor;if(!raf)raf=requestAnimationFrame(tick);}
  resize();addEventListener('resize',resize,{passive:true});addEventListener('tk-motion-change',e=>e.detail.effective==='full'?resize():release());document.addEventListener('pointermove',spawn,{passive:true});document.addEventListener('visibilitychange',()=>{if(document.hidden){release();}else if(document.documentElement.dataset.motion==='full')resize();});
})();
document.addEventListener('visibilitychange',()=>{if(document.hidden){if(rp.timer){clearInterval(rp.timer);rp.timer=null;document.getElementById('replay-play').textContent='▶ 播放';}}});

// 滚到深处出现返航火箭
(function(){const r=document.getElementById('rocket');window.addEventListener('scroll',()=>r.classList.toggle('on',scrollY>innerHeight*.9),{passive:true});r.addEventListener('click',()=>{if(motionDisabled()){scrollTo({top:0,behavior:'auto'});return;}r.classList.remove('launch');void r.offsetWidth;r.classList.add('launch');setTimeout(()=>{scrollTo({top:0,behavior:scrollBehavior()});r.classList.remove('launch');},360);});})();

function reconcileLiveData(next){
  liveConfig.hasSnapshot=true;livePrepare=false;
  const oldModels=(DATA.models||[]).slice(),oldModelSet=new Set(oldModels),allPreviouslySelected=state.models.size===oldModelSet.size&&[...oldModelSet].every(model=>state.models.has(model));
  DATA=next;
  dataRevision++;
  /* 快照刷新时保持既有模型目录顺序，只把新出现的模型追加到末尾；避免 UI 与筛选顺序跳动。 */
  const incoming=Array.isArray(DATA.models)?DATA.models.slice():[],incomingSet=new Set(incoming);
  DATA.models=[...oldModels.filter(model=>incomingSet.has(model)),...incoming.filter(model=>!oldModelSet.has(model))];
  const allowed=new Set(DATA.models||[]),selected=new Set([...state.models].filter(model=>allowed.has(model)));
  if(allPreviouslySelected)allowed.forEach(model=>selected.add(model));
  state.models=selected;
  if(state.focusPeriod&&!validFocus(state.focusPeriod,state.gran))state.focusPeriod=null;
  if(selectedProject&&!scopedEntities('project').some(item=>item[2]===selectedProject))selectedProject=null;
  if(trailState.model&&!allowed.has(trailState.model))trailState.model=null;
  if(rp.timer){clearInterval(rp.timer);rp.timer=null;document.getElementById('replay-play').textContent='▶ 播放';}
  if(rp.sid){
    const refreshed=refreshedReplayState(rp,DATA);
    if(refreshed){rp=refreshed;renderReplaySeries();}
    else closeReplay();
  }
  _almanac=null;_ach=null;previousModels=null;
  Object.keys(lazyState).forEach(name=>lazyState[name]=Object.assign({},lazyState[name],{dirty:true,rendered:false}));
  invalidateDerived();reconcileTrailState();reconcileSignalState();renderSnapshotMeta();renderSourceToggles();renderFilters();render();Object.keys(LAZY_RENDERERS).forEach(name=>{if(lazyState[name]?.visible)renderLazy(name,true);});applyLanguage(dashboardLanguage,false);
}
let usageMeter = null;
const liveUi={kind:'static',text:'静态快照',title:'静态离线快照',checkedAt:null,errorDetails:null,restored:false,storageWarning:null,scan:null};
const LIVE_SCAN_STAGES=new Set(['discovery','collection','payload','encoding']);
const LIVE_SCAN_SOURCES=new Set(['claude','gemini','codex','all']);
const LIVE_SCAN_REASONS=new Set(['discovery_failed','stat_failed','unsafe_file','open_failed','read_failed','file_changed','line_too_long','record_limit','retained_bytes_limit','total_record_limit','total_retained_bytes_limit','json_depth_limit','json_token_limit','json_projection_limit','decompressor_unavailable','decompression_failed','decompression_limit','usage_invalid','usage_identity_missing','usage_conflict','usage_mirror_mismatch','json_number_limit']);
function liveDiagnostic(details){
  if(!details||typeof details!=='object'||Array.isArray(details)||!LIVE_SCAN_STAGES.has(details.stage))return '';
  const parts=[details.stage];
  if(LIVE_SCAN_SOURCES.has(details.source))parts.push(details.source);
  if(LIVE_SCAN_REASONS.has(details.reason))parts.push(details.reason);
  if(details.stage==='collection'&&details.source==='codex'&&details.reason==='usage_conflict'&&typeof details.conflict_kind==='string'){
    const conflicts=new Map([
      ['modern_response_mismatch',['同一现代 response 的用量、模型或计费信息不一致。','Usage, model, or billing information is inconsistent for the same modern response.']],
      ['legacy_cumulative_rollback',['旧格式累计 total_tokens 回退。','Legacy cumulative total_tokens decreased.']],
      ['legacy_anchor_mismatch',['同一旧累计锚点的用量、模型或计费信息不一致。','Usage, model, or billing information is inconsistent for the same legacy cumulative anchor.']],
      ['cross_file_identity_mismatch',['同一用量身份在跨文件记录中的用量、模型或计费信息不一致。','Usage, model, or billing information is inconsistent for the same usage identity across files.']],
    ]);
    const explanation=conflicts.get(details.conflict_kind);
    if(explanation){
      parts.push(details.conflict_kind);
      let diagnostic=parts.join(' · ')+' '+explanation[dashboardLanguage==='en'?1:0];
      if(details.conflict_kind==='legacy_anchor_mismatch'&&['stage','source','reason','conflict_kind','mismatch_kind'].every(key=>Object.prototype.hasOwnProperty.call(details,key))&&typeof details.mismatch_kind==='string'){
        const groups=new Map([
          ['usage',['用量','usage']],['model',['模型','model']],['billing',['计费','billing']],
          ['usage_model',['用量、模型','usage, model']],['usage_billing',['用量、计费','usage, billing']],
          ['model_billing',['模型、计费','model, billing']],
          ['usage_model_billing',['用量、模型、计费','usage, model, billing']],
        ]);
        const group=groups.get(details.mismatch_kind);
        if(group)diagnostic+=dashboardLanguage==='en'?' Differing groups: '+group[1]+'.':' 差异组别：'+group[0]+'。';
      }
      return diagnostic;
    }
  }
  const missingDecompressor=details.stage==='collection'&&details.source==='codex'&&details.reason==='decompressor_unavailable';
  const guidance=missingDecompressor?(dashboardLanguage==='en'?' Codex compressed logs require zstd, but the service environment cannot find zstd. Check the service environment; tokens doctor --source codex can help diagnose it. Doctor checks its calling process, not necessarily the background service.':' Codex 压缩日志需要 zstd，但服务运行环境未找到 zstd。请检查服务环境，可用 tokens doctor --source codex 排查。Doctor 反映调用进程的环境，不代表常驻服务。'):'';
  return parts.join(' · ')+guidance;
}
function applyLiveShell(on){
  document.body.dataset.live=on?'prepare':'ready';
  const notice=document.getElementById('live-prepare');
  if(notice)notice.setAttribute('aria-hidden',on?'false':'true');
}
function liveStatus(kind,text,title){liveUi.kind=kind;liveUi.text=text;liveUi.title=(title===undefined?text:title);renderLiveChrome();}
function renderLiveProgress(){
  const region=document.getElementById('live-progress');
  if(!region)return;
  const en=dashboardLanguage==='en',scan=liveUi.scan;
  const valid=!!scan&&LIVE_SCAN_STAGES.has(scan.stage)&&['running','success','unchanged','failed'].includes(scan.outcome);
  const restored=liveConfig.enabled&&liveUi.restored&&document.body.dataset.live!=='prepare';
  const warning=liveConfig.enabled&&liveUi.storageWarning==='write_failed';
  const text=(id,value)=>{const node=document.getElementById(id);if(node&&node.textContent!==value)node.textContent=value;};
  const show=(id,on)=>{document.getElementById(id).hidden=!on;};
  region.hidden=!liveConfig.enabled||(!valid&&!restored&&!warning);
  show('live-restored',restored);
  text('live-restored',restored?(en?'Last successful snapshot, revalidating':'上次成功快照，正在重新验证'):'');
  show('live-storage-warning',warning);
  text('live-storage-warning',warning?(en?'The latest snapshot could not be saved locally. Data shown on this page is still available; a restart may use an older snapshot.':'最新快照未能保存到本地。当前页面数据仍可用；重启后可能使用较旧快照。'):'');
  show('live-scan',valid);
  if(!valid)return;
  const stages=en?{discovery:'Discovering candidates',collection:'Collecting logs',payload:'Building aggregates',encoding:'Encoding snapshot'}:{discovery:'发现候选文件',collection:'采集日志',payload:'构建聚合数据',encoding:'编码快照'};
  const outcomes=en?{running:'In progress',success:'Complete',unchanged:'No changes',failed:'Failed'}:{running:'进行中',success:'已完成',unchanged:'无变化',failed:'失败'};
  const number=value=>Number.isFinite(value)&&value>=0?value:null;
  const count=value=>Number.isInteger(value)&&value>=0?String(value):'—';
  const seconds=value=>{const n=number(value);return n===null?'—':n.toFixed(1)+' s';};
  const stamp=typeof scan.updated_at==='string'&&Number.isFinite(Date.parse(scan.updated_at))?new Date(scan.updated_at).toISOString().replace('T',' ').replace(/\.\d{3}Z$/,' UTC'):'—';
  // Keep stage announcements stable while high-frequency counters update silently.
  text('live-progress-stage',stages[scan.stage]);
  text('live-progress-outcome',outcomes[scan.outcome]);
  text('live-progress-counts',(en?'Successfully processed ':'已成功处理 ')+count(scan.processed)+' · '+(en?'Discovered so far ':'截至当前发现 ')+count(scan.discovered)+' · '+(en?'Elapsed ':'已耗时 ')+seconds(scan.elapsed_seconds));
  text('live-progress-updated',(en?'Last service progress: ':'上次服务进展：')+stamp);
  text('live-progress-summary',en?'Scan details':'扫描详情');
  const timings=document.getElementById('live-progress-timings');
  if(!timings.children.length){
    LIVE_SCAN_STAGES.forEach(stage=>{const term=document.createElement('dt'),value=document.createElement('dd');term.dataset.stage=stage;value.dataset.stage=stage;timings.append(term,value);});
  }
  timings.querySelectorAll('dt').forEach(node=>{if(node.textContent!==stages[node.dataset.stage])node.textContent=stages[node.dataset.stage];});
  timings.querySelectorAll('dd').forEach(node=>{const value=seconds(scan.stage_seconds?.[node.dataset.stage]);if(node.textContent!==value)node.textContent=value;});
  text('live-progress-cache',(en?'Cache hits (warm) ':'缓存命中 (warm) ')+count(scan.cache_hits)+' · '+(en?'Parsed (cold) ':'本次解析 (cold) ')+count(scan.parsed)+' · '+(en?'Skipped (skip) ':'跳过 (skip) ')+count(scan.skipped));
}
function renderLiveChrome(){
  const liveBar=document.getElementById('live-bar');
  if(liveBar)liveBar.hidden=!liveConfig.enabled;
  usageMeter?.activity(liveUi.kind, dashboardLanguage);
  renderLiveProgress();
  const tr=value=>dashboardLanguage==='en'?englishText(value):value;
  const en=dashboardLanguage==='en',notice=document.getElementById('live-prepare');
  if(liveConfig.onDemand){
    const refresh=document.getElementById('live-refresh');
    const hint=en?'Page refresh rate. When due, a dashboard or API read starts a scan. Pausing stops reads from this tab.':
      '本页刷新频率。到达检查时间后，访问看板或读取接口时扫描。暂停只停止本页轮询。';
    if(refresh&&refresh.title!==hint){refresh.title=hint;refresh.setAttribute('aria-label',hint);}
  }
  if(document.body.dataset.live==='prepare'){
    const sourceText=document.getElementById('source-txt');
    if(sourceText){const value=liveUi.kind==='error'?(en?'No successful snapshot':'尚无成功快照'):(en?'Waiting for first snapshot':'等待首份快照');if(sourceText.textContent!==value)sourceText.textContent=value;}
  }
  if(notice){
    const failed=liveUi.kind==='error',ready=document.body.dataset.live!=='prepare';
    notice.classList.toggle('scan-error',failed);
    notice.setAttribute('aria-hidden',(!failed&&ready)?'true':'false');
    const heading=notice.querySelector('strong'),copy=notice.querySelector('span');
    if(heading){const value=failed?(ready?(en?'Update failed':'更新失败'):(en?'No snapshot available':'尚无可用快照')):(en?'Preparing data':'正在准备数据');if(heading.textContent!==value)heading.textContent=value;}
    if(copy){const diagnostic=liveDiagnostic(liveUi.errorDetails);const value=failed?((ready?(en?'Showing the last successful snapshot.':'正在显示上次成功快照。'):(en?'No usage totals are available yet.':'目前没有可展示的用量总计。'))+(liveConfig.onDemand?(en?' The next read after the interval will retry.':'下次到期后访问时重试。'):(en?' Collection will retry in the background.':'后台将按扫描周期重试。'))+(diagnostic?' '+diagnostic:'')):(en?'The first scan is running in the background; charts appear when it finishes.':'首次扫描正在后台进行，完成后自动显示图表。');if(copy.textContent!==value)copy.textContent=value;}
  }
  const beacon=document.getElementById('live-beacon');
  const text=document.getElementById('live-text');
  if(beacon){beacon.className='seg live-beacon '+liveUi.kind;beacon.title=tr(liveUi.title||liveUi.text||'');}
  if(text){const value=tr(liveUi.text||'');if(text.textContent!==value)text.textContent=value;}
  const checked=document.getElementById('live-checked');
  if(checked){
    if(liveConfig.enabled&&liveUi.kind!=='static'&&liveUi.checkedAt){
      const stamp=String(liveUi.checkedAt);
      checked.hidden=false;
      const value=(dashboardLanguage==='en'?'checked ':'检查 ')+stamp.slice(11,19);
      if(checked.textContent!==value)checked.textContent=value;
      checked.title=(dashboardLanguage==='en'?'Last successful check (UTC): ':'上次成功检查（UTC）：')+stamp+' UTC';
    }else{checked.hidden=true;checked.textContent='';checked.title='';}
  }
}
function initLiveDashboard(){
  const refresh=document.getElementById('live-refresh');
  if(!liveConfig.enabled){refresh.hidden=true;liveStatus('static','静态快照','静态离线快照');return;}
  refresh.hidden=false;
  if (typeof UsageMeterPanel !== 'undefined' && !IS_DEMO) {
    usageMeter = UsageMeterPanel.mount(dashboardLanguage, liveConfig.interval, liveConfig.onDemand);
    usageMeter.observe(DATA, LIVE);
  }
  // 下拉显式值（60/300/900/1800）真正决定 ready 态空闲检查周期；默认取后端
  // poll_interval（后端已 <=60）。按需模式也受服务端检查间隔约束。
  const presets=[60,300,900,1800];
  const preferred=Math.round(liveConfig.pollInterval);
  const initialSeconds=presets.includes(preferred)?preferred:60;
  refresh.value=String(initialSeconds);
  let timer=null,updatedTimer=null,failures=0,controller=null,requestId=0;
  let interval=initialSeconds*1000;
  let paused=initialSeconds===0;
  let hasSnapshot=liveConfig.hasSnapshot&&!!WIRE;
  let current=hasSnapshot?(DATA.snapshot?.id||null):null;
  let legacyPolling=false;
  let lastBody={has_snapshot:hasSnapshot,refreshing:!!liveConfig.refreshing,error:liveConfig.error,error_details:liveConfig.errorDetails,restored:liveConfig.restored,storage_warning:liveConfig.storageWarning,scan:liveConfig.scan,wire:null};
  let etag=(liveConfig.etag||null);
  function acceptMetadata(payload){
    if(!payload||typeof payload!=='object')return;
    if(Object.prototype.hasOwnProperty.call(payload,'checked_at'))liveUi.checkedAt=typeof payload.checked_at==='string'?payload.checked_at:null;
    if(payload.refreshing!==undefined)liveConfig.refreshing=!!payload.refreshing;
    liveUi.errorDetails=payload.error_details||null;
    liveUi.restored=payload.restored===true;
    liveUi.storageWarning=payload.storage_warning==='write_failed'?'write_failed':null;
    if(Object.prototype.hasOwnProperty.call(payload,'scan'))liveUi.scan=payload.scan;
  }
  acceptMetadata({...lastBody,checked_at:liveConfig.checkedAt});
  const idleDelay=()=>Math.max(1000,interval>0?interval:60000);
  const wantFast=()=>!hasSnapshot||liveConfig.refreshing;
  const nextDelay=()=>wantFast()?1000:idleDelay();
  const backoff=()=>Math.min(nextDelay()*Math.max(2,failures),30000);
  const schedule=delay=>{clearTimeout(timer);if(!paused&&interval>0&&!document.hidden)timer=setTimeout(check,delay);};
  const cancelRequest=()=>{requestId++;controller?.abort();controller=null;clearTimeout(updatedTimer);};
  const readyOf=payload=>payload&&(payload.has_snapshot!==undefined?!!payload.has_snapshot:!!payload.snapshot);
  function statusFromBody(payload){
    liveUi.errorDetails=payload?.error_details||null;
    if(payload?.error){liveStatus('error',hasSnapshot?'同步错误':'尚未就绪','本地采集失败');return;}
    if(!hasSnapshot||!readyOf(payload)){liveStatus('prepare','正在准备','正在准备数据');return;}
    if(payload&&payload.refreshing){liveStatus('scanning','后台扫描中','后台正在扫描，稍后自动更新');return;}
    if(liveConfig.onDemand)liveStatus('live','按需刷新','到达检查时间后，下次访问看板或读取接口时扫描。');
    else liveStatus('live','本地实时','本地实时（后台按固定间隔扫描）');
  }
  async function check(){
    if(document.hidden||paused||interval===0)return;
    cancelRequest();const id=requestId,active=new AbortController();controller=active;let timedOut=false;
    if(!lastBody?.error&&!wantFast())liveStatus('syncing','正在检查','正在检查后台快照');
    const timeout=setTimeout(()=>{timedOut=true;active.abort();},10000);
    try{
      let payload=null,response=null;
      if(!legacyPolling){
        // A progress poll acknowledges the current scan, even when it took
        // longer than the configured interval. Only an idle read requests work.
        const headers=liveConfig.onDemand&&liveConfig.refreshing?{'X-Tokens-Observe':'1'}:{};
        response=await fetch('/api/status',{cache:'no-store',headers,signal:active.signal});
        if(id!==requestId)return;
        if(response.status===404)legacyPolling=true;
        else{
          if(!response.ok)throw new Error('status '+response.status);
          payload=await response.json();
          if(id!==requestId)return;
          if(!payload||typeof payload!=='object'||Array.isArray(payload))throw new Error('invalid status');
          acceptMetadata(payload);lastBody=payload;
          // A catalog update increments the server revision without changing the usage ID.
          const needsWire=readyOf(payload)&&(!hasSnapshot||payload.snapshot!==current||canRecoverPricing(payload));
          if(!needsWire){
            usageMeter?.observe(DATA,payload);
            failures=payload.error?failures+1:0;
            if(hasSnapshot)refreshRelativeRange();
            statusFromBody(payload);schedule(payload.error?backoff():nextDelay());return;
          }
          // An advertised identity cannot advance the meter until its wire arrives.
          usageMeter?.pending();
          statusFromBody(payload);
        }
      }
      const snapshotHeaders=etag?{'If-None-Match':etag}:{};
      if(liveConfig.onDemand&&!legacyPolling)snapshotHeaders['X-Tokens-Observe']='1';
      response=await fetch('/api/snapshot',{cache:'no-store',headers:snapshotHeaders,signal:active.signal});
      if(id!==requestId)return;
      const headerEtag=response.headers.get('ETag');
      if(response.status===304){if(headerEtag)etag=headerEtag;failures=0;if(hasSnapshot)refreshRelativeRange();statusFromBody(lastBody);schedule(nextDelay());return;}
      if(!response.ok)throw new Error('status '+response.status);
      payload=await response.json();
      if(id!==requestId)return;
      if(!payload||typeof payload!=='object'||Array.isArray(payload))throw new Error('invalid snapshot');
      const ready=readyOf(payload);
      const nextIdentity=ready&&typeof payload.snapshot==='string'?payload.snapshot:null;
      const firstReady=ready&&!hasSnapshot;
      const identityChanged=ready&&!!nextIdentity&&nextIdentity!==current;
      const recoverPrices=ready&&canRecoverPricing(payload);
      const applySnapshot=firstReady||identityChanged||recoverPrices;
      let decoded=null;
      if(applySnapshot){
        try{
          decoded=payload.wire?decodeWire(payload.wire):null;
          if(!decoded||typeof decoded!=='object'||!decoded.snapshot||typeof decoded.snapshot.id!=='string'||!Array.isArray(decoded.models)||!Array.isArray(decoded.day)||!Array.isArray(decoded.week)||!Array.isArray(decoded.month))decoded=null;
        }catch(error){decoded=null;}
        if(!decoded){
          // Bad/missing wire cannot replace the accepted identity or ETag.
          failures++;
          liveStatus('error',hasSnapshot?'同步错误':'尚未就绪',hasSnapshot?'数据无法解析，保留上次数据':'数据尚未就绪，正在重试');
          schedule(backoff());return;
        }
      }
      acceptMetadata(payload);lastBody=payload;
      if(applySnapshot){
        const wasPrepare=!hasSnapshot;
        reconcileLiveData(decoded);
        if(recoverPrices){
          pricingMarkApplied(pricingPendingSnapshot);
          pricingSyncToggleUi();
          if(lazyState.cost&&(lazyState.cost.visible||lazyState.cost.rendered))renderCostLedger();
          if(typeof window.__bentoOnRender==='function')window.__bentoOnRender();
        }
        // The snapshot may already be B after status advertised A. Only this
        // successful snapshot response determines our accepted identity/ETag.
        current=nextIdentity||decoded.snapshot.id;hasSnapshot=true;
        usageMeter?.observe(DATA,payload);
        if(headerEtag)etag=headerEtag;
        failures=0;
        if(wasPrepare){renderCaliberNotes();syncAuxViewFromState();}
        applyLiveShell(false);
        if(payload.error)statusFromBody(payload);
        else{
          liveStatus('updated','刚刚更新','数据已更新');
          updatedTimer=setTimeout(()=>{if(id===requestId&&!document.hidden&&interval>0&&!paused)statusFromBody(lastBody);},1800);
        }
        schedule(nextDelay());return;
      }
      if(headerEtag)etag=headerEtag;
      usageMeter?.observe(DATA,payload);
      failures=payload.error?failures+1:0;
      if(hasSnapshot)refreshRelativeRange();
      statusFromBody(payload);schedule(payload.error?backoff():nextDelay());
    }catch(error){
      if(id!==requestId||(error.name==='AbortError'&&!timedOut))return;
      failures++;
      if(timedOut){
        if(!hasSnapshot)liveStatus('error','尚未就绪','连接超时，正在重试');
        else liveStatus('offline','暂时断开','暂时断开（连接超时）');
      }else if(!hasSnapshot){
        liveStatus('error','尚未就绪','数据尚未就绪，正在重试');
      }else{
        liveStatus('offline','暂时断开','暂时断开（连接失败，保留上次数据）');
      }
      schedule(backoff());
    }finally{clearTimeout(timeout);if(id===requestId)controller=null;}
  }
  window.__liveRefreshPricingSnapshot=async function(){
    const active=new AbortController();
    const timeout=setTimeout(()=>active.abort(),20000);
    try{
      const headers=liveConfig.onDemand?{'X-Tokens-Observe':'1'}:{};
      const response=await fetch('/api/snapshot',{cache:'no-store',headers,signal:active.signal});
      if(!response.ok)return false;
      const headerEtag=response.headers.get('ETag');
      const payload=await response.json();
      if(!payload||typeof payload!=='object'||Array.isArray(payload))return false;
      const decoded=payload.wire?decodeWire(payload.wire):null;
      if(!decoded||typeof decoded!=='object'||!decoded.snapshot||typeof decoded.snapshot.id!=='string'||!Array.isArray(decoded.models)||!Array.isArray(decoded.day)||!Array.isArray(decoded.week)||!Array.isArray(decoded.month))return false;
      acceptMetadata(payload);lastBody=payload;
      reconcileLiveData(decoded);
      current=payload.snapshot||decoded.snapshot.id;hasSnapshot=true;
      usageMeter?.observe(DATA,payload);
      if(headerEtag)etag=headerEtag;
      failures=0;
      applyLiveShell(false);
      return true;
    }catch(error){
      return false;
    }finally{clearTimeout(timeout);}
  };
  refresh.addEventListener('change',()=>{clearTimeout(timer);cancelRequest();const seconds=Number(refresh.value);interval=seconds>0?seconds*1000:0;paused=seconds<=0;failures=0;if(interval===0)liveStatus('paused','刷新已暂停');else{statusFromBody(lastBody);check();}});
  document.addEventListener('visibilitychange',()=>{if(document.hidden){clearTimeout(timer);cancelRequest();}else if(interval>0&&!paused){if(wantFast())schedule(0);else check();}});
  statusFromBody(lastBody);
  check();
}

/* ---- 费用账本 Cost Ledger：官方参考／本地手填单价估算，非实际扣费；私人手填价只存本机 ---- */
const COST_KEY='tk-cost-v1',COST_MAX_JSON=262144;
const COST_PAGE_SIZE=12,COST_EDITOR_PAGE_SIZE=8;
const costState={page:0,editorPage:0,pendingOpen:false};
let costPriceRevision=0,costStorageMode='ok',costPrices=null,costDraft=null,costPendingCurrency=null;
let costPendingFromReference=false;
let costPendingRestoreKey=null,costEditorQuery='';
const PRICING_SYNC_KEY='tk-pricing-sync-v1',PRICING_SYNC_COOLDOWN_MS=6*60*60*1000;
let pricingRefreshInFlight=false,pricingNextSyncAt=0,pricingRetryTimer=null;
let pricingSessionSync=null,pricingFailureCount=0;
// A failed local read must not trigger another external catalog request on retry.
let pricingPendingSnapshot=null,pricingCoverageBefore=null,pricingSlow=false;
let costShowMissingOnly=false;
function pricingMissingModels(){
  return new Set(costEditorModels().filter(({m})=>!m.hidden&&!costEditorRefFor(m)).map(({m})=>m.model));
}
function pricingMissingButton(){
  const count=pricingMissingModels().size;
  if(!count&&!costShowMissingOnly)return '';
  const label=costShowMissingOnly?costT('显示全部型号','Show all models'):costT('查看未匹配 ('+count+')','Unmatched ('+count+')');
  return '<button type="button" class="ghostbtn" id="cost-pricing-missing" aria-pressed="'+costShowMissingOnly+'">'+esc(label)+'</button>';
}
const pricingRefreshState={kind:'idle',text:'',matchedCount:null,errorCode:null,errorDetail:null};
const pricingOverrideInFlight=new Set();
function pricingIsLive(){return !!(typeof LIVE!=='undefined'&&LIVE&&LIVE.enabled===true);}
function pricingCanSyncOverrides(){return pricingIsLive()&&!DATA.anonymized&&!IS_DEMO;}
function pricingOverrideErrorText(code){
  switch(code){
    case 'anonymized_session': return costT('匿名实时会话禁止修改本地 CLI 定价覆写。','Cannot modify local CLI pricing overrides in an anonymized session.');
    case 'invalid_model_id': return costT('模型名称无效（须为 1–160 个字符，不含控制字符）。','Invalid model ID (1–160 chars, no control characters).');
    case 'invalid_rate': return costT('单价无效：须为 [0, 100000] 内的 ASCII 数字，最多 6 位小数。','Invalid rate: must be a finite ASCII decimal in [0, 100000] with up to 6 decimals.');
    case 'need_input_output': return costT('请同时填写输入和输出单价，或点击「设为免费」。','Provide both input and output rates, or click Mark $0 (Free).');
    case 'free_rate_conflict': return costT('免费覆写不能与非零单价同时提交。','Free override cannot be combined with non-zero rates.');
    case 'body_too_large': return costT('请求体过大，未保存。','Request body too large; not saved.');
    default: return costT('未能更新本地 CLI 定价覆写，请稍后重试。','Could not update local CLI pricing override. Try again.');
  }
}
function pricingSyncEnabled(){
  if(pricingSessionSync!==null)return pricingSessionSync;
  try{return localStorage.getItem(PRICING_SYNC_KEY)==='1';}catch(e){return false;}
}
function pricingSyncSetEnabled(next){
  if(!pricingIsLive())return;
  const flag=next?'1':'0';
  try{localStorage.setItem(PRICING_SYNC_KEY,flag);pricingSessionSync=null;}
  catch(e){pricingSessionSync=!!next;}
  if(!next){clearTimeout(pricingRetryTimer);pricingRetryTimer=null;}
  else if(pricingFailureCount){pricingNextSyncAt=0;pricingFailureCount=0;}
  pricingSyncToggleUi();
}
function pricingOfflineHintText(){
  return costT(
    '离线快照：运行 tokens pricing update 或在 tokens serve 中一键拉取公开价目表',
    'Offline snapshot — run tokens pricing update or use tokens serve to fetch public catalog'
  );
}
function pricingFetchBtnLabel(){
  if(pricingPendingSnapshot)return pricingRefreshInFlight
    ?costT('正在加载…','Loading…')
    :costT('重试加载快照','Retry snapshot');
  return pricingRefreshInFlight
    ?costT('正在拉取…','Fetching…')
    :costT('拉取公开价目表','Fetch latest prices');
}
function pricingRemainingUnpricedCount(){
  try{
    if(typeof costView==='function'&&costPrices&&DATA&&DATA.cost){
      const v=costView();
      if(v&&typeof v.pendingCount==='number')return v.pendingCount;
    }
  }catch(e){}
  return 0;
}
function pricingFormatStateText(){
  if(pricingRefreshState.kind==='loading'&&pricingPendingSnapshot)return costT('正在加载本机快照…','Loading local snapshot…');
  if(pricingRefreshState.kind==='loading')return pricingSlow
    ?costT('仍在下载公开价目表，可能需要一分钟。请勿重复点击。','Still downloading the catalog. This can take a minute.')
    :costT('正在拉取公开价目表…','Fetching public price catalog…');
  if(pricingRefreshState.kind==='ok'){
    const n=pricingRefreshState.matchedCount;
    const {added,missing,total}=pricingRefreshState;
    const rem=missing!=null?missing:pricingRemainingUnpricedCount();
    const updated=total>0?costT('目录 '+total+' 条','Catalog: '+total):costT('公开价目表已更新','Catalog updated');
    const matched=n===0
      ?(rem>0
        ?costT('未找到可补充的同名模型','no exact match for additional models')
        :costT('未找到可补充的同名模型，当前所有模型均已有单价','no exact match for additional models — all current models are priced'))
      :n!=null?costT('命中 '+n+' 个模型',''+n+' matched'):'';
    const extra=added!=null?costT('新增 '+added+' 个',''+added+' new'):'';
    const left=missing?costT(missing+' 个型号无参考价，可点「设置单价」手动填写',missing+' without reference prices — set manually in Set Prices.')
      :((missing===null||missing===undefined)&&rem>0?costT('仍有 '+rem+' 个模型未收录公开价，可点「设置单价」手动填写',rem+' still not in public catalog — set manually in Set Prices'):'');
    return [updated,matched,extra,left].filter(Boolean).join(' · ');
  }
  if(pricingRefreshState.kind==='offline')return costT('已启用离线模式（TOKENS_OFFLINE=1），未发起请求','Offline mode enabled (TOKENS_OFFLINE=1); no request sent');
  if(pricingRefreshState.kind==='cooldown')return costT('刚刚已刷新，请稍后再试','Recently refreshed; please wait a moment');
  if(pricingRefreshState.kind==='error'){
    if(pricingRefreshState.errorCode==='snapshot_failed')return costT('价目表已更新，但页面仍显示旧数据。请重试加载快照。','Catalog updated, but this page still shows old data. Retry the snapshot.');
    if(pricingRefreshState.errorCode==='refresh_in_progress')return costT('正在拉取公开价目表，请稍候','A catalog refresh is already running.');
    if(pricingRefreshState.errorDetail==='timeout')return costT('公开价目表拉取失败（网络或代理超时），请稍后重试','Failed to fetch the public catalog (network/proxy timeout). Try again later.');
    return costT('公开价目表拉取失败，请稍后重试','Failed to fetch the public catalog. Try again later.');
  }
  return '';
}
function pricingCatalogBadgeHtml(ref){
  if(!ref||!ref.fromCatalog)return '';
  if(ref.catalog==='user_override'){
    return '<span class="pricing-catalog-badge pricing-override-badge">'+esc(costT('本地覆写','Override'))+'</span>';
  }
  const label=ref.catalog_label||ref.catalog||'Catalog';
  return '<span class="pricing-catalog-badge">'+esc(costT('公开价目表 · '+label,'Catalog · '+label))+'</span>';
}
function pricingSyncToggleUi(){
  const live=pricingIsLive(),enabled=live&&pricingSyncEnabled();
  const popCb=document.getElementById('pop-pricing-sync');
  const popSw=document.getElementById('pop-pricing-sync-sw');
  const popLbl=document.getElementById('pop-pricing-sync-label');
  const popSub=document.getElementById('pop-pricing-sync-sub');
  if(popCb){popCb.checked=enabled;popCb.disabled=!live;}
  if(popSw)popSw.classList.toggle('on',enabled);
  if(popLbl)popLbl.textContent=costT('自动同步公开价目表','Auto-sync public catalog');
  const sessionHint=live&&pricingSessionSync!==null?costT('浏览器无法保存，仅当前页面有效。','Storage unavailable. This change only applies to this page.'):'';
  if(popSub)popSub.textContent=!live?costT('仅实时看板支持同步','Sync is available only in the live dashboard'):
    [sessionHint,pricingFormatStateText()||costT('发现未定价模型时整表拉取（默认关闭）','Fetch full catalog when unpriced models appear (off by default)')].filter(Boolean).join(' ');
  const costCb=document.getElementById('cost-pricing-sync');
  const costLbl=document.getElementById('cost-pricing-sync-label');
  if(costCb){costCb.checked=enabled;costCb.disabled=!live;}
  if(costLbl)costLbl.textContent=costT('发现未定价模型时自动同步公开价目表','Auto-sync public catalog when unpriced models appear');
  const modalActions=document.getElementById('cost-pricing-actions');
  const modalStatus=document.getElementById('cost-pricing-status');
  if(modalActions){
    if(pricingIsLive()){
      modalActions.innerHTML='<button type="button" class="pricing-fetch-btn" id="cost-pricing-fetch-btn" data-pricing-refresh="1"'+(pricingRefreshInFlight||pricingOverrideInFlight.size?' disabled':'')+'>'+esc(pricingFetchBtnLabel())+'</button>';
    }else{
      modalActions.innerHTML='<span class="pricing-offline-hint">'+esc(pricingOfflineHintText())+'</span>';
    }
  }
  if(modalActions&&live&&costDraft)modalActions.insertAdjacentHTML('beforeend',pricingMissingButton());
  if(modalStatus){
    const updated=DATA.pricing_catalog?.updated_at;
    const hint=sessionHint||(live
      ?costT('同步偏好保存在此浏览器。用 tokens pricing clear 清除本机价格缓存。','This browser stores your sync preference. Run tokens pricing clear to clear the local cache.')
      :costT('快照不会同步。tokens pricing clear 只清除本机缓存，不改变此快照。','Snapshots do not sync. tokens pricing clear removes the local cache and leaves this snapshot unchanged.'));
    const stamp=updated?costT('目录更新时间 ','Catalog updated ')+updated:'';
    modalStatus.textContent=[pricingFormatStateText(),stamp,hint].filter(Boolean).join(' · ');
    modalStatus.dataset.kind=pricingRefreshState.kind;
  }
}
function canRecoverPricing(snapshot){
  return !pricingRefreshInFlight&&Number.isInteger(pricingPendingSnapshot?.revision)
    &&Number.isInteger(snapshot.revision)&&snapshot.revision>=pricingPendingSnapshot.revision;
}
function pricingMarkApplied(payload){
  clearTimeout(pricingRetryTimer);
  pricingRetryTimer=null;
  pricingFailureCount=0;
  pricingNextSyncAt=pricingSyncEnabled()?Date.now()+PRICING_SYNC_COOLDOWN_MS:0;
  const missing=pricingMissingModels();
  pricingRefreshState.missing=missing.size;
  pricingRefreshState.added=pricingCoverageBefore?[...pricingCoverageBefore].filter(name=>!missing.has(name)).length:null;
  pricingRefreshState.total=payload.total_count;
  pricingCoverageBefore=null;
  pricingPendingSnapshot=null;
  pricingRefreshState.kind='ok';
  pricingRefreshState.matchedCount=typeof payload.matched_count==='number'?payload.matched_count:null;
  pricingRefreshState.errorCode=null;
  pricingRefreshState.errorDetail=null;
  costPriceRevision++;invalidateDerived();
  if(costDraft)renderCostEditorList();
}
async function pricingFetchCatalog(options){
  const opts=options||{};
  if(!pricingIsLive())return {ok:false,error:'offline_snapshot'};
  if(pricingRefreshInFlight||pricingOverrideInFlight.size)return {ok:false,error:'in_flight'};
  pricingRefreshInFlight=true;
  if(!pricingPendingSnapshot)pricingCoverageBefore=pricingMissingModels();
  pricingSlow=false;
  const slowTimer=setTimeout(()=>{
    pricingSlow=true;
    pricingSyncToggleUi();
    window.__bentoOnRender?.();
  },6000);
  pricingRefreshState.kind='loading';
  pricingRefreshState.text='';
  pricingRefreshState.matchedCount=null;
  pricingRefreshState.errorCode=null;
  pricingRefreshState.errorDetail=null;
  pricingSyncToggleUi();
  if(costDraft)renderCostEditorList();
  if(typeof window.__bentoOnRender==='function')window.__bentoOnRender();
  if(lazyState.cost&&(lazyState.cost.visible||lazyState.cost.rendered))renderCostLedger();
  let result={ok:false,error:'fetch_failed'};
  try{
    let payload=pricingPendingSnapshot;
    if(!payload){
      const body=opts.force?JSON.stringify({force:true}):'{}';
      const resp=await fetch('/api/pricing/refresh',{
        method:'POST',
        headers:{'X-Tokens-Request':'1','Content-Type':'application/json'},
        body,
      });
      try{payload=await resp.json();}catch(e){payload=null;}
      if(!resp.ok||!payload||payload.ok!==true){
        const code=(payload&&payload.error)||'fetch_failed';
        const errs=(payload&&payload.errors&&typeof payload.errors==='object')?payload.errors:null;
        result={ok:false,error:code,message:(payload&&payload.message)||''};
        pricingRefreshState.errorCode=code;
        pricingRefreshState.errorDetail=(errs&&Object.values(errs).includes('timeout'))?'timeout':null;
        pricingRefreshState.kind=code==='offline_disabled'?'offline':code==='cooldown'?'cooldown':'error';
        pricingRefreshState.text=(payload&&payload.message)||'';
        return result;
      }
    }
    const applied=typeof window.__liveRefreshPricingSnapshot==='function'
      && await window.__liveRefreshPricingSnapshot();
    if(!applied){
      pricingPendingSnapshot=payload;
      pricingRefreshState.kind='error';
      pricingRefreshState.errorCode='snapshot_failed';
      if(!opts.auto)toast(pricingFormatStateText());
      return {ok:false,error:'snapshot_failed'};
    }
    pricingMarkApplied(payload);
    result=payload;
    if(lazyState.cost&&(lazyState.cost.visible||lazyState.cost.rendered))renderLazy('cost',true);
    if(typeof window.__bentoOnRender==='function')window.__bentoOnRender();
    if(!opts.auto)toast(pricingFormatStateText());
  }catch(e){
    pricingRefreshState.kind='error';
    pricingRefreshState.errorCode='fetch_failed';
    pricingRefreshState.text='';
  }finally{
    clearTimeout(slowTimer);
    if(pricingSyncEnabled()&&pricingRefreshState.kind!=='ok'){
      clearTimeout(pricingRetryTimer);
      const offline=pricingRefreshState.kind==='offline';
      const delay=offline?PRICING_SYNC_COOLDOWN_MS:[60000,300000,900000][Math.min(pricingFailureCount,2)];
      pricingFailureCount++;
      pricingNextSyncAt=Date.now()+delay;
      // Retry transient failures only while the live page still needs prices.
      if(!offline)pricingRetryTimer=setTimeout(()=>{
        pricingRetryTimer=null;
        if(!document.hidden&&pricingSyncEnabled())window.__bentoOnRender?.();
      },delay);
    }
    pricingRefreshInFlight=false;
    pricingSyncToggleUi();
    if(costDraft)renderCostEditorList();
    if(lazyState.cost&&(lazyState.cost.visible||lazyState.cost.rendered))renderCostLedger();
    if(typeof window.__bentoOnRender==='function')window.__bentoOnRender();
  }
  return result;
}
function pricingMaybeAutoSync(pendingCount){
  if(!pricingIsLive()||!pricingSyncEnabled()||!(pendingCount>0)||pricingRefreshInFlight||pricingOverrideInFlight.size)return false;
  if(Date.now()<pricingNextSyncAt||document.hidden)return false;
  pricingFetchCatalog({auto:true});
  return true;
}
window.__pricingUi={
  isLive:pricingIsLive,
  syncEnabled:pricingSyncEnabled,
  setSyncEnabled:pricingSyncSetEnabled,
  fetchCatalog:pricingFetchCatalog,
  maybeAutoSync:pricingMaybeAutoSync,
  offlineHintText:pricingOfflineHintText,
  fetchBtnLabel:pricingFetchBtnLabel,
  stateText:pricingFormatStateText,
  getState:()=>Object.assign({inFlight:pricingRefreshInFlight},pricingRefreshState),
  syncUi:pricingSyncToggleUi,
};
/* 唯一费用数学已抽到 cost_core.js（classic script 先于本文件加载，暴露 globalThis.CostCore）。
   本文件保留原函数名薄包装：签名、返回值与调用点不变；storage/memo/DOM/CSV/i18n 均留在此处。 */
const COST_PARTS=CostCore.parts,COST_REFERENCE=CostCore.reference,COST_VERSION=CostCore.VERSION;
function costParseRate(value){return CostCore.parseRate(value);}
function costSanitizeEntryRates(rates){return CostCore.sanitizeEntryRates(rates);}
function costSanitizeConfig(raw){return CostCore.sanitizeConfig(raw);}
function costDefaultConfig(){return CostCore.defaultConfig();}
function costMoneyText(scaled,currency,precise){return CostCore.moneyText(scaled,currency,precise);}
function costExactMoney(scaled){return CostCore.moneyExact(scaled);}
function costModelKey(entry){return CostCore.modelKey(entry);}
function costReferenceFor(model){return CostCore.referenceFor(model);}
function costEffectivePrice(model,config,catalog){return CostCore.effectivePrice(model,config,catalog===undefined?DATA.pricing_catalog:catalog);}
function costCacheSavings(view){return CostCore.cacheSavings(view);}
const COST_CACHE_SAVINGS_COPY=Object.freeze({
  zh:{
    prefix:'提示缓存约少付 ',
    basisRef:'按官方参考价估算',
    basisCustom:'按当前配置单价估算',
    basisMixed:'按当前单价与官方参考价估算',
    excluded:n=>'，'+n+' 个模型未计入',
    wrap:(basis,ex)=>'（'+basis+ex+'）',
    formula:(pricedTokens,exCount,exTokens)=>'估算公式：按模型累加 cache_read × (输入单价 − 缓存读单价)，仅计入输入与缓存读单价均已确认的模型（已计 '+pricedTokens+' cache_read token'+(exCount>0?'；未计入 '+exCount+' 个模型，共 '+exTokens+' cache_read token':'')+'）。口径未确认记录不计入。'
  },
  en:{
    prefix:'Prompt caching saved approx. ',
    basisRef:'estimated at official reference rates',
    basisCustom:'estimated at configured unit prices',
    basisMixed:'estimated at configured and official reference rates',
    excluded:n=>'; '+n+(n===1?' model':' models')+' excluded',
    wrap:(basis,ex)=>' ('+basis+ex+')',
    formula:(pricedTokens,exCount,exTokens)=>'Formula: sum of cache_read × (input rate − cache-read rate) per model, counting only models with both input and cache-read rates confirmed ('+pricedTokens+' cache_read tokens counted'+(exCount>0?'; '+exCount+(exCount===1?' model':' models')+' excluded, '+exTokens+' cache_read tokens':'')+'). Unverified records are excluded.'
  }
});
/* 官方公开参考价数值/日期/来源冻结在 cost_core.js 的 CostCore.reference，未重新定价。 */
function costT(zh,en){return dashboardLanguage==='en'?en:zh;}
function costSourceLabel(source){const labels=DATA.source_labels||{};return labels[source]||source||'';}
function costPartLabel(part){const zh={input:'输入',output:'输出',cache_read:'缓存读',cache_write:'缓存写',thoughts:'思考(Gemini)'},en={input:'Input',output:'Output',cache_read:'Cache read',cache_write:'Cache write',thoughts:'Thoughts (Gemini)'};return costT(zh[part]||part,en[part]||part);}
function costGroup(bi){return bi.toString().replace(/\B(?=(\d{3})+(?!\d))/g,',');}
function costLoadConfig(){
  let stored=null;
  try{stored=localStorage.getItem(COST_KEY);}catch(e){costStorageMode='unavailable';return costDefaultConfig();}
  if(stored===null||stored===''){costStorageMode='ok';return costDefaultConfig();}
  if(stored.length>COST_MAX_JSON){costStorageMode='corrupt';return costDefaultConfig();}
  let raw=null;try{raw=JSON.parse(stored);}catch(e){raw=null;}
  const clean=raw?costSanitizeConfig(raw):null;
  if(!clean){costStorageMode='corrupt';return costDefaultConfig();}
  costStorageMode='ok';return clean;
}
function costPersistConfig(){
  try{localStorage.setItem(COST_KEY,JSON.stringify(costPrices));costStorageMode='ok';return true;}
  catch(e){costStorageMode='unavailable';return false;}
}
costPrices=costLoadConfig();
function costStorageNoticeText(){
  if(costStorageMode==='corrupt')return costT('本地价格配置损坏，已忽略且未覆盖原存储值。','Local price config is corrupt; ignored without overwriting the stored value.');
  if(costStorageMode==='unavailable')return costT('浏览器存储不可用，价格配置仅本次内存有效。','Browser storage unavailable; prices apply in-memory only.');
  return '';
}
const COST_TIER_EN = Object.freeze({
  'Standard 短上下文档 ≤272K':'Standard short-context tier ≤272K',
  'Standard 短上下文档 ≤272K，缓存写入取 30 分钟档':'Standard short-context tier ≤272K, 30m cache write tier',
  'Standard 短上下文档 ≤272K，单列推理按输出价计费':'Standard short-context tier ≤272K, separate reasoning billed as output',
  'Standard；官网未单列缓存写':'Standard; cache write not listed separately',
  'Global Endpoint 标准档；思考 token 同输出价；官网未单列缓存写（缓存存储按小时计）':'Global Endpoint Standard; thoughts priced at output rate; cache write not listed separately (storage billed hourly)',
  'Standard ≤200K 上下文档；思考 token 同输出价':'Standard ≤200K context tier; thoughts priced at output rate',
  'Standard Paid；思考 token 同输出价':'Standard Paid; thoughts priced at output rate',
  'Standard Paid（Legacy preview）；思考 token 同输出价':'Standard Paid (Legacy preview); thoughts priced at output rate',
  '峰时基准（off-peak 五折）':'Peak-hour baseline; off-peak 50% discount',
  '峰时基准（off-peak 五折）；官网按输入、输出 token 总量计费，思考内容按输出计':'Peak-hour baseline (off-peak 50% discount); billed on total input and output tokens, reasoning billed as output',
  '峰时基准（off-peak 五折；官网注明由 V4.1-Flash 按同价服务）':'Peak-hour baseline; off-peak 50% discount (served by V4.1-Flash at same pricing)',
  '峰时基准（off-peak 五折；官网注明由 V4.1-Flash 按同价服务）；官网按输入、输出 token 总量计费，思考内容按输出计':'Peak-hour baseline (off-peak 50% discount; served by V4.1-Flash at same pricing); billed on total input and output tokens, reasoning billed as output',
  '峰时基准（即 deepseek-flash，DeepSeek-V4.1-Flash-1017；off-peak 五折）':'Peak-hour baseline (deepseek-flash, DeepSeek-V4.1-Flash-1017; off-peak 50% discount)',
  '峰时基准（即 deepseek-flash，DeepSeek-V4.1-Flash-1017；off-peak 五折）；官网按输入、输出 token 总量计费，思考内容按输出计':'Peak-hour baseline (deepseek-flash, DeepSeek-V4.1-Flash-1017; off-peak 50% discount); billed on total input and output tokens, reasoning billed as output',
  'Z.ai 国际美元参考，非国内智谱同价；缓存写限时免费':'Z.ai international USD reference; not domestic Zhipu pricing (cache write free during promo)',
  '官方价（Legacy）；缓存写取 5 分钟档':'Official rate (Legacy); 5m cache write tier',
  '官方价，缓存读 0.05×基础输入；缓存写取 5 分钟档':'Official rate; cache read 0.05× base input; 5m cache write tier',
  '官方价 ≤100K 上下文档；>100K 为 $0.50/$2.50；缓存写取 5 分钟档':'Official rate ≤100K context (>100K: $0.50/$2.50); 5m cache write tier',
  '官方价；缓存写取 5 分钟档':'Official rate; 5m cache write tier',
  '官方价（原促销价已转正式）；缓存写取 5 分钟档':'Official rate (promotional rate now permanent); 5m cache write tier',
  /* 2026-11-19 复核新增的 GLM / Gemini tier；键须与 cost_core.js 逐字一致。 */
  'Standard Paid；1M 统一上下文不分档；输出价含思考 token；仅隐式缓存（不支持显式缓存）':'Standard Paid; unified 1M context with no tier split; output price includes thinking tokens; implicit caching only (explicit caching not supported)',
  'Standard Paid ≤200K 上下文档（>200K 为输入 $2.50／输出 $15／缓存读 $0.25）；输出价含思考 token；缓存存储 $4.50/百万 token/小时未计；官网标注已弃用，2026-12-01 起改按 gemini-3.8-flash 计价':'Standard Paid ≤200K context tier (>200K: $2.50 input / $15 output / $0.25 cache read); output price includes thinking tokens; cache storage $4.50 per 1M tokens/hour not counted; deprecated, from 2026-12-01 billed as gemini-3.8-flash',
  'Standard Paid 文本/图像/视频档（音频输入 $1.00）；输出价含思考 token；缓存存储 $1.00/百万 token/小时未计；官网标注已弃用，2026-12-01 起改按 gemini-3.5-flash-lite 计价':'Standard Paid text/image/video tier (audio input $1.00); output price includes thinking tokens; cache storage $1.00 per 1M tokens/hour not counted; deprecated, from 2026-12-01 billed as gemini-3.5-flash-lite',
  'Standard Paid 文本/图像/视频档（Legacy preview；音频输入 $1.00）；输出价含思考 token；缓存存储 $1.00/百万 token/小时未计':'Standard Paid text/image/video tier (Legacy preview; audio input $1.00); output price includes thinking tokens; cache storage $1.00 per 1M tokens/hour not counted',
  'Z.ai 国际美元价，非国内智谱同价；缓存写入记 0：缓存存储限时免费；官网价目表只列输出价，思考内容计入 completion_tokens，按输出价计':'Z.ai international USD rate, not domestic Zhipu pricing; cache write recorded as 0 (cache storage is limited-time free); the price sheet lists only output and reasoning is counted in completion_tokens, billed at the output rate',
  '官方国际站美元价；缓存写含在未命中输入价内；思考内容按输出计':'Official international USD rate; cache write included in cache-miss input rate; reasoning billed at the output rate',
  'Standard Paid，输出价含思考 Token，仅支持隐式缓存':'Standard Paid; output price includes thinking tokens; implicit caching only',
  'Antigravity 名称，按 Claude Opus 5.5 官方价估算':'Antigravity name, estimated at the official Claude Opus 5.5 rate',
  'Antigravity 名称，按 Claude Sonnet 5.5 官方价估算':'Antigravity name, estimated at the official Claude Sonnet 5.5 rate'
});
function costReferenceLabel(ref){
  if(ref&&ref.estimate==='hydrogen-high')return costT('Antigravity 的 Hydrogen High 编号已核对。按 Gemini 4 Hydrogen 估算，此档未单独公布价格。','Verified Antigravity Hydrogen High selector. Estimated at Gemini 4 Hydrogen rates. No separate tier price is published.');
  if(ref&&ref.estimate==='neon-slot')return costT('与本机 Gemini Neon 的模型编号一致，按 Neon API 价估算。此变体未单独公布价格。','Matches the local Gemini Neon selector. Estimated at Neon API rates. No separate variant price is published.');
  if(ref&&ref.zenFree)return costT('OpenCode Zen · 免费档，所有记录均为零费用','OpenCode Zen · Free tier, all recorded charges are zero');
  if(ref&&ref.catalog==='user_override'){
    const isFree=ref.tier==='User override (free)';
    const parts=[isFree?costT('本地自定义覆写 · 免费','Local override · Free'):costT('本地自定义覆写','Local override')];
    if(ref.date)parts.push(ref.date);
    return parts.join(' · ');
  }
  if(ref&&ref.fromCatalog){
    const label=ref.catalog_label||ref.catalog||'Catalog';
    const parts=[label];
    if(ref.date)parts.push(ref.date);
    if(ref.tier)parts.push(ref.tier);
    return parts.join(' · ');
  }
  let tier=ref.tier||'';
  if(dashboardLanguage==='en'){
    tier=COST_TIER_EN[tier]||(ref.vendor==='openai'?'Standard short-context tier ≤272K':ref.vendor==='deepseek'?'Peak-hour baseline; off-peak 50% discount':ref.vendor==='zai'?'Z.ai international USD reference; not domestic Zhipu pricing':tier);
    if(/[㐀-鿿]/.test(tier)){
      tier=tier
        .replace(/思考\s*token\s*同输出价/gi,'thoughts priced at output rate')
        .replace(/官网未单列缓存写（缓存存储按小时计）/g,'cache write not listed separately (storage billed hourly)')
        .replace(/官网未单列缓存写/g,'cache write not listed separately')
        .replace(/缓存写取\s*5\s*分钟档/g,'5m cache write tier')
        .replace(/上下文档/g,'context tier')
        .replace(/官方价/g,'Official rate')
        .replace(/（Legacy(?: preview)?）/g,' (Legacy)')
        .replace(/；/g,'; ')
        .replace(/，/g,', ');
    }
  }
  return COST_REFERENCE.vendors[ref.vendor].label+' · '+ref.date+' · '+tier;
}
function costSnapshotTag(){const snap=DATA.snapshot;return (snap&&snap.id)?String(snap.id):'gen:'+(DATA.generated||'')+'|src:'+(DATA.source||[]).join(',');}
const BUDGET_KEY='tk-budget-v1',BUDGET_MAX_JSON=32768;
const budgetCore=BudgetCore.create({CostCore,calendar:{calendarMonthParse,calendarMonthData},isoDayValid});
let budgetStorageMode='ok',budgetConfig={v:1,budgets:{}},budgetDraft=null;
const budgetManager={page:0,pending:null,signature:null,message:''},BUDGET_MANAGER_PAGE_SIZE=12;
function budgetLoadConfig(){
  let stored;
  try{stored=localStorage.getItem(BUDGET_KEY);}catch(e){budgetStorageMode='unavailable';return {v:1,budgets:{}};}
  if(stored===null)return {v:1,budgets:{}};
  let clean=null;
  if(stored.length<=BUDGET_MAX_JSON)try{clean=budgetCore.sanitizeConfig(JSON.parse(stored));}catch(e){}
  if(!clean){budgetStorageMode='corrupt';return {v:1,budgets:{}};}
  return clean;
}
budgetConfig=budgetLoadConfig();
function budgetStorageNotice(){
  if(budgetStorageMode==='corrupt')return costT('本地预算配置损坏，已忽略且未覆盖；显式保存将替换不可用配置。','Local budget config is corrupt and was not overwritten; an explicit save replaces the unusable config.');
  if(budgetStorageMode==='unavailable')return costT('浏览器存储不可用，预算仅本次页面有效。','Browser storage unavailable; budgets apply to this page session only.');
  return '';
}
function budgetView(){
  const day=typeof DATA.calendar_day==='string'?DATA.calendar_day:null,month=isoDayValid(day)?day.slice(0,7):null;
  const amount=month?budgetConfig.budgets[month]?.[costPrices.currency]||null:null;
  return budgetCore.compute({day,timezoneKnown:reportTimeZoneIsIana(),range:DATA.range,cost:DATA.cost,config:costPrices,amount});
}
function budgetReasonText(reason){
  const messages={date:['快照生成日期不可用，无法确定预算月','Snapshot generation date unavailable; budget month is unknown'],
    timezone:['数据时区不可核实','Data timezone cannot be verified'],range:['报告范围截断或不可核实','Report range is truncated or cannot be verified'],
    unsupported:['快照没有支持的计价数据','Snapshot has no supported pricing data'],invalid:['存在非法数据行','Invalid data rows exist'],
    incomplete:['Token 覆盖不完整','Token coverage is incomplete'],uncertain:['存在口径未确认记录','Unverified records exist'],
    'no-records':['本月无载入记录','No loaded records this month'],pricing:['定价不完整','Pricing is incomplete'],
    sample:['本月闭合自然日不足 3 日','Fewer than 3 closed calendar days this month']};
  const text=messages[reason];return text?costT(...text):'';
}
function budgetSignedMoney(value,currency){return (value<0n?'−':'')+costMoneyText(value<0n?-value:value,currency);}
function renderBudget(){
  const host=document.getElementById('budget-body');if(!host)return;
  const view=budgetView(),currency=costPrices.currency,amount=view.month?budgetConfig.budgets[view.month]?.[currency]:null;
  const edit=document.getElementById('budget-edit'),clear=document.getElementById('budget-clear');
  document.getElementById('budget-title').textContent=costT('月度预算','Monthly budget');
  edit.textContent=costT('设置预算','Set budget');edit.disabled=!view.month||!['USD','CNY'].includes(currency);
  clear.textContent=costT('清除本月预算','Clear this month');clear.disabled=!amount;
  const source=liveConfig.enabled?costT('最近成功的实时快照','Latest successful live snapshot'):costT('静态快照，非实时','Static snapshot, not live');
  const meta=currency+' · '+(view.month||'—')+' · '+costT('数据时区 ','Data timezone ')+(reportTimeZone()||'—')+' · '+source+' · '+costT('数据截至 ','Data as of ')+(DATA.generated||'—');
  let status=view.reasons.length?'◐ '+view.reasons.map(budgetReasonText).join(' · '):view.status==='unset'?costT('○ 未设置预算','○ No budget set'):view.threshold==='over'?costT('⚠ 已达到或超过预算','⚠ At or over budget'):view.threshold==='warning'?costT('⚠ 已达预算 80%','⚠ At least 80% of budget used'):costT('● 低于预算 80%','● Below 80% of budget');
  const item=(label,value,comparison=false)=>'<div class=budget-value'+(comparison?' data-budget-comparison':'')+'><dt>'+esc(label)+'</dt><dd>'+esc(value)+'</dd></div>';
  let values='';
  if(view.subtotal!==null&&!view.reasons.includes('no-records')){
    values+=item(costT('本月已定价小计','Month priced subtotal'),costMoneyText(view.subtotal,currency));
    if(view.todayLoaded!==null)values+=item(costT('今日已载入估算（仅参考）','Today loaded estimate (reference only)'),costMoneyText(view.todayLoaded,currency));
  }
  if(view.status==='ready'){
    values+=item(costT('本月预算','Monthly budget'),costMoneyText(budgetCore.parseAmount(amount).scaled,currency),true);
    values+=item(costT('估算余量（非渠道余额）','Estimated remaining (not account balance)'),budgetSignedMoney(view.remaining,currency),true);
    values+=item(costT('载入估算占预算比例','Loaded estimate / budget'),(view.percentTenths/10n).toString()+'.'+(view.percentTenths%10n).toString()+'%',true);
    values+=item(costT('月末情景（非保证）','Month-end scenario (not guaranteed)'),budgetCore.scenarioMoney(view.scenario,currency),true);
  }
  const scenario=view.status==='ready'?costT('已闭合累计 + 按最近 '+view.windowDays+' 个闭合自然日节奏外推；今日仅单列，不重复计入。','Closed-day subtotal + extrapolation from the last '+view.windowDays+' closed calendar days; today is shown separately, never added twice.'):costT('当前不显示预算余量、占比或月末情景。','Budget remaining, percentage and month-end scenario are not shown.');
  host.innerHTML='<p class=budget-meta>'+esc(meta)+'</p><p class="budget-status '+(view.threshold||'')+'" id=budget-status role=status aria-live=polite>'+esc(status)+'</p><dl class=budget-values id=budget-values>'+values+'</dl><p class=budget-note>'+esc(scenario)+'</p><p class=budget-note>'+esc(costT('全部载入模型 · 不受趋势、日期或模型筛选影响；仅基于载入记录的估算，非实际账单。不含订阅、工具等非计价项；缺日不代表确认为零。','All loaded models · independent of trend, date and model filters. Loaded-record estimates, not actual bills; subscription/tool charges excluded. Missing days are not confirmed zero.'))+'</p><p class=budget-storage id=budget-storage role=status>'+esc(budgetStorageNotice())+'</p>';
  document.getElementById('budget-manage').textContent=costT('已存预算','Saved budgets');
  syncBudgetEditorText();renderBudgetManager();
}
function syncBudgetEditorText(){
  const modal=document.getElementById('budget-modal');if(!modal)return;
  document.getElementById('budget-modal-title').textContent=costT('设置本月预算','Set monthly budget');
  document.getElementById('budget-amount-label').textContent=costT('预算金额','Budget amount');
  document.getElementById('budget-input-help').textContent=costT('严格正十进制，最多两位小数，上限 1,000,000。不换汇；仅显式保存写入本机浏览器，预算不进入导出。','Positive decimal, up to 2 decimal places, capped at 1,000,000. No currency conversion. Only explicit saves write locally; exports exclude budgets.');
  document.getElementById('budget-save').textContent=costT('保存预算','Save budget');
  document.getElementById('budget-cancel').textContent=costT('取消','Cancel');
  document.getElementById('budget-x').setAttribute('aria-label',costT('关闭','Close'));
  if(budgetDraft)document.getElementById('budget-editor-scope').textContent=budgetDraft.month+' · '+budgetDraft.currency;
}
function openBudgetEditor(){
  const view=budgetView();if(!view.month)return;
  budgetDraft={month:view.month,currency:costPrices.currency};
  const input=document.getElementById('budget-amount');input.value=budgetConfig.budgets[view.month]?.[costPrices.currency]||'';
  input.removeAttribute('aria-invalid');document.getElementById('budget-editor-status').textContent=budgetStorageNotice();
  syncBudgetEditorText();openModal(document.getElementById('budget-modal'),input);
}
function closeBudgetEditor(){budgetDraft=null;closeModal(document.getElementById('budget-modal'));}
function persistBudgetConfig(next){
  budgetConfig=next;
  try{localStorage.setItem(BUDGET_KEY,JSON.stringify(next));budgetStorageMode='ok';}
  catch(e){budgetStorageMode='unavailable';}
  renderBudget();
}
function saveBudget(){
  if(!budgetDraft)return;
  const status=document.getElementById('budget-editor-status'),view=budgetView(),input=document.getElementById('budget-amount');
  if(budgetDraft.month!==view.month||budgetDraft.currency!==costPrices.currency){status.textContent=costT('月份或币种已变化，请取消后重新打开。','Month or currency changed; cancel and reopen.');return;}
  const parsed=budgetCore.parseAmount(input.value);
  if(!parsed.ok){input.setAttribute('aria-invalid','true');status.textContent=costT('预算须为正十进制，最多两位小数且不超过 1,000,000。','Budget must be a positive decimal with up to 2 decimal places, capped at 1,000,000.');input.focus();return;}
  const budgets={...budgetConfig.budgets,[view.month]:{...budgetConfig.budgets[view.month],[costPrices.currency]:parsed.text}},next=budgetCore.sanitizeConfig({v:1,budgets});
  if(!next||JSON.stringify(next).length>BUDGET_MAX_JSON){status.textContent=costT('本地预算配置已达容量限制；未保存，也未删除旧月份。','Local budget capacity reached; not saved and no older months removed.');return;}
  persistBudgetConfig(next);closeBudgetEditor();
}
function clearBudget(){
  const view=budgetView();if(!view.month||!budgetConfig.budgets[view.month]?.[costPrices.currency])return;
  const restoreFocus=document.activeElement===document.getElementById('budget-clear');
  const budgets={...budgetConfig.budgets},entries={...budgets[view.month]};delete entries[costPrices.currency];
  if(Object.keys(entries).length)budgets[view.month]=entries;else delete budgets[view.month];
  persistBudgetConfig({v:1,budgets});
  if(restoreFocus)document.getElementById('budget-edit').focus();
}
(function bindBudget(){
  document.getElementById('budget-edit')?.addEventListener('click',openBudgetEditor);
  document.getElementById('budget-clear')?.addEventListener('click',clearBudget);
  document.getElementById('budget-save')?.addEventListener('click',saveBudget);
  for(const id of ['budget-x','budget-cancel'])document.getElementById(id)?.addEventListener('click',closeBudgetEditor);
  const modal=document.getElementById('budget-modal');
  modal?.addEventListener('click',event=>{if(event.target===modal)closeBudgetEditor();});
  modal?.addEventListener('keydown',event=>{if(event.key==='Escape'){event.preventDefault();event.stopPropagation();closeBudgetEditor();}else if(event.key==='Enter'&&event.target.id==='budget-amount'&&!event.isComposing&&event.keyCode!==229){event.preventDefault();event.stopPropagation();saveBudget();}else trapModalFocus(event,modal);});
})();
function renderBudgetManager(){
  const modal=document.getElementById('budget-manager-modal');if(!modal?.classList.contains('open'))return;
  const entries=budgetCore.savedEntries(budgetConfig),pages=Math.max(1,Math.ceil(entries.length/BUDGET_MANAGER_PAGE_SIZE));
  budgetManager.page=Math.max(0,Math.min(budgetManager.page,pages-1));
  const visible=entries.slice(budgetManager.page*BUDGET_MANAGER_PAGE_SIZE,(budgetManager.page+1)*BUDGET_MANAGER_PAGE_SIZE);
  const list=document.getElementById('budget-manager-list'),signature=JSON.stringify([budgetManager.page,visible]);
  if(signature!==budgetManager.signature){
    list.innerHTML=visible.length?visible.map(entry=>'<div class=budget-manager-row data-budget-entry data-month="'+esc(entry.month)+'" data-currency="'+entry.currency+'"><span>'+esc(entry.month+' · '+entry.currency+' · '+costMoneyText(budgetCore.parseAmount(entry.amount).scaled,entry.currency))+'</span><button class=ghostbtn type=button data-budget-delete></button></div>').join(''):'<p id=budget-manager-empty></p>';
    budgetManager.signature=signature;
  }
  const label=(id,zh,en)=>{document.getElementById(id).textContent=costT(zh,en);};
  label('budget-manager-title','已存预算','Saved budgets');
  label('budget-manager-help','仅显示本浏览器的预算设置，不是历史账单。逐条确认删除；无自动清理，不进入导出。','Budget settings in this browser only, not historical bills. Confirm each deletion; no automatic cleanup or export.');
  label('budget-manager-summary',entries.length+' 条预算 · '+Object.keys(budgetConfig.budgets).length+' / '+budgetCore.maxMonths+' 个月',entries.length+' budgets · '+Object.keys(budgetConfig.budgets).length+' / '+budgetCore.maxMonths+' months');
  if(!visible.length)label('budget-manager-empty','暂无本地预算设置。','No local budget settings.');
  list.querySelectorAll('[data-budget-delete]').forEach(button=>{
    const row=button.closest('[data-budget-entry]');button.textContent=costT('删除','Delete');
    button.setAttribute('aria-label',costT('删除 ','Delete ')+row.dataset.month+' '+row.dataset.currency);
  });
  label('budget-manager-prev','上一页','Previous');label('budget-manager-next','下一页','Next');
  label('budget-manager-page','第 '+(budgetManager.page+1)+' / '+pages+' 页','Page '+(budgetManager.page+1)+' / '+pages);
  document.getElementById('budget-manager-prev').disabled=budgetManager.page===0;
  document.getElementById('budget-manager-next').disabled=budgetManager.page===pages-1;
  for(const id of ['budget-manager-close','budget-manager-x']){
    label(id,id.endsWith('-x')?'×':'关闭',id.endsWith('-x')?'×':'Close');
    document.getElementById(id).setAttribute('aria-label',costT('关闭','Close'));
  }
  label('budget-manager-cancel-delete','取消删除','Cancel deletion');label('budget-manager-confirm-delete','确认删除','Confirm deletion');
  const pending=budgetManager.pending,confirm=document.getElementById('budget-manager-confirm');confirm.hidden=!pending;
  if(pending){
    const current=budgetConfig.budgets[pending.month]?.[pending.currency];
    label('budget-manager-confirm-text','删除 '+pending.month+' · '+pending.currency+' · '+pending.amount+' 的预算设置？','Delete budget setting '+pending.month+' · '+pending.currency+' · '+pending.amount+'?');
    if(current!==pending.amount)budgetManager.message='stale';
  }
  const messages={deleted:['预算已删除。','Budget deleted.'],stale:['条目已变化，未删除；请取消后重新选择。','Entry changed; nothing deleted. Cancel and select again.']};
  const message=messages[budgetManager.message];document.getElementById('budget-manager-status').textContent=message?costT(...message):'';
  document.getElementById('budget-manager-storage').textContent=budgetStorageMode==='unavailable'?costT('浏览器存储不可用；更改仅本页有效，刷新后可能恢复原设置。','Browser storage unavailable; changes apply to this page only. Reloading may restore previous settings.'):budgetStorageNotice();
}
function openBudgetManager(){
  if(activeModal())return;
  budgetManager.page=0;budgetManager.pending=null;budgetManager.signature=null;budgetManager.message='';
  openModal(document.getElementById('budget-manager-modal'),document.getElementById('budget-manager-close'));
  renderBudgetManager();
}
function closeBudgetManager(){budgetManager.pending=null;closeModal(document.getElementById('budget-manager-modal'));}
function cancelBudgetDeletion(){
  const target=budgetManager.pending;budgetManager.pending=null;budgetManager.message='';renderBudgetManager();
  const row=[...document.querySelectorAll('#budget-manager-list [data-budget-entry]')].find(row=>row.dataset.month===target?.month&&row.dataset.currency===target?.currency);
  (row?.querySelector('button')||document.getElementById('budget-manager-close')).focus();
}
function confirmBudgetDeletion(){
  const target=budgetManager.pending;if(!target)return;
  const removed=budgetCore.removeEntry(budgetConfig,target);
  if(!removed.ok){budgetManager.message='stale';renderBudgetManager();return;}
  budgetManager.pending=null;budgetManager.message='deleted';persistBudgetConfig(removed.config);
  (document.querySelector('#budget-manager-list [data-budget-delete]')||document.getElementById('budget-manager-close')).focus();
}
(function bindBudgetManager(){
  document.getElementById('budget-manage')?.addEventListener('click',openBudgetManager);
  for(const id of ['budget-manager-x','budget-manager-close'])document.getElementById(id)?.addEventListener('click',closeBudgetManager);
  for(const [id,delta] of [['budget-manager-prev',-1],['budget-manager-next',1]])document.getElementById(id)?.addEventListener('click',()=>{
    budgetManager.page+=delta;budgetManager.pending=null;budgetManager.message='';renderBudgetManager();
    (document.querySelector('#budget-manager-list [data-budget-delete]')||document.getElementById('budget-manager-close')).focus();
  });
  document.getElementById('budget-manager-list')?.addEventListener('click',event=>{
    const button=event.target.closest('[data-budget-delete]');if(!button)return;
    const row=button.closest('[data-budget-entry]'),month=row.dataset.month,currency=row.dataset.currency,amount=budgetConfig.budgets[month]?.[currency];
    if(!amount)return;
    budgetManager.pending={month,currency,amount};budgetManager.message='';renderBudgetManager();document.getElementById('budget-manager-cancel-delete').focus();
  });
  document.getElementById('budget-manager-cancel-delete')?.addEventListener('click',cancelBudgetDeletion);
  document.getElementById('budget-manager-confirm-delete')?.addEventListener('click',confirmBudgetDeletion);
  const modal=document.getElementById('budget-manager-modal');
  modal?.addEventListener('click',event=>{if(event.target===modal)closeBudgetManager();});
  modal?.addEventListener('keydown',event=>{if(event.key==='Escape'){event.preventDefault();event.stopPropagation();if(budgetManager.pending)cancelBudgetDeletion();else closeBudgetManager();}else trapModalFocus(event,modal);});
})();
/* ---- 额度到期追踪（#55）：纯计算在 credit_core.js，配置仅存本机浏览器 ---- */
const CREDITS_KEY='tk-credits-v1',CREDITS_MAX_JSON=32768;
const creditCore=CreditCore.create({CostCore,isoDayValid,addISODays});
let creditStorageMode='ok',creditConfig={v:1,credits:[]},creditDraft=null,creditPendingDeleteId=null;
function creditLoadConfig(){
  let stored;
  try{stored=localStorage.getItem(CREDITS_KEY);}catch(e){creditStorageMode='unavailable';return {v:1,credits:[]};}
  if(stored===null)return {v:1,credits:[]};
  let clean=null;
  if(stored.length<=CREDITS_MAX_JSON)try{clean=creditCore.sanitizeConfig(JSON.parse(stored));}catch(e){}
  if(!clean){creditStorageMode='corrupt';return {v:1,credits:[]};}
  return clean;
}
creditConfig=creditLoadConfig();
function creditStorageNotice(en){
  if(creditStorageMode==='corrupt')return en?'Local credit config is corrupt and was ignored without overwriting; saving replaces the unusable config.':'本地额度配置损坏，已忽略且未覆盖；显式保存将替换不可用配置。';
  if(creditStorageMode==='unavailable')return en?'Browser storage unavailable; credits apply to this page session only.':'浏览器存储不可用，额度仅本次页面有效。';
  return '';
}
function creditToday(){
  const d=generatedDay();
  if(d)return d;
  const b=typeof briefToday==='function'?briefToday():'';
  return isoDayValid(b)?b:null;
}
function creditAvailableSources(extra){
  const seen=new Set(),ordered=[];
  const add=s=>{if(typeof s==='string'&&s&&!seen.has(s)){seen.add(s);ordered.push(s);}};
  availableSources().forEach(add);
  (DATA.cost&&Array.isArray(DATA.cost.models)?DATA.cost.models:[]).forEach(m=>{if(m&&typeof m.source==='string')add(m.source);});
  (Array.isArray(extra)?extra:[]).forEach(add);
  if(!ordered.length)Object.keys(DATA.source_labels||{}).forEach(add);
  return ordered;
}
function creditTokenText(bi,en){
  const v=typeof bi==='bigint'?bi:BigInt(Math.max(0,Math.round(Number(bi)||0)));
  if(v<1000n)return v.toString();
  const num=Number(v);
  if(!Number.isFinite(num)||v>9007199254740991n)return costGroup(v);
  const trim=s=>s.replace(/\.0+$/,'').replace(/(\.\d*[1-9])0+$/,'$1');
  if(en){
    if(num>=1e9)return trim((num/1e9).toFixed(2))+'B';
    if(num>=1e6)return trim((num/1e6).toFixed(2))+'M';
    if(num>=1e3)return trim((num/1e3).toFixed(1))+'K';
    return costGroup(v);
  }
  if(num>=1e8)return trim((num/1e8).toFixed(2))+' 亿';
  if(num>=1e4)return trim((num/1e4).toFixed(1))+' 万';
  return costGroup(v);
}
function creditFormatValue(unit,val,en){
  if(unit==='usd')return CostCore.moneyText(val,'USD');
  return creditTokenText(val,en)+(en?' tokens':' token');
}
function creditFormatRational(unit,rat,en){
  if(!rat)return unit==='usd'?'$0.00':(en?'0 tokens':'0 token');
  if(unit==='usd')return creditCore.rationalMoneyText(rat.num,rat.den);
  return creditTokenText(creditCore.rationalTokensRound(rat.num,rat.den),en)+(en?' tokens':' token');
}
function creditComputedViews(){
  if(typeof creditCore==='undefined')return [];
  const today=creditToday();
  if(!today)return [];
  return creditCore.computeAll({credits:creditConfig.credits,today,cost:DATA.cost,config:costPrices});
}
function creditAlertItems(){
  return creditComputedViews().filter(r=>r.shouldAlert);
}
function creditConclusionText(r,en){
  if(r.status==='upcoming'){
    return en?('Not started yet (starts '+r.credit.startDate+')'):('尚未开始（'+r.credit.startDate+' 生效）');
  }
  if(r.status==='expired'){
    if(r.outcome==='exhausted')return en?'Expired (exhausted)':'已过期（已用完）';
    const rem=creditFormatValue(r.unit,r.remainingClamped,en);
    return en?('Expired: '+rem+' unused'):('已过期：剩余 '+rem+' 未用完');
  }
  if(r.outcome==='exhausted')return en?'Exhausted':'已用完';
  if(r.outcome==='early'){
    const mmdd=r.depletionDate?r.depletionDate.slice(5):'—';
    return en?('Will run out early on '+mmdd):('会在 '+mmdd+' 提前用完');
  }
  if(r.outcome==='on_track')return en?'On track to finish right on time':'按当前速度刚好用完';
  const proj=creditFormatRational(r.unit,r.projectedRemaining,en);
  const extra=creditFormatRational(r.unit,r.extraPerDay,en);
  if(r.daysLeft===0){
    return en
      ?("Won't finish before expiry: est. "+proj+' left, need ~'+extra+' today')
      :('到期前用不完：预计剩 '+proj+'，今天还需用约 '+extra);
  }
  return en
    ?("Won't finish before expiry: est. "+proj+' left, need ~'+extra+'/day more')
    :('到期前用不完：预计剩 '+proj+'，需要每天多用约 '+extra);
}
function briefCreditTips(en){
  return creditAlertItems().map(r=>{
    const daysText=r.daysLeft===0
      ?(en?'expires today':'今天到期')
      :(en?(r.daysLeft+'d left'):('剩 '+r.daysLeft+' 天'));
    const proj=creditFormatRational(r.unit,r.projectedRemaining,en);
    const extra=creditFormatRational(r.unit,r.extraPerDay,en);
    const text=r.daysLeft===0
      ?(en
        ?('Credit "'+r.credit.name+'" ('+daysText+'): projected '+proj+' left; use ~'+extra+' today.')
        :('额度「'+r.credit.name+'」'+daysText+'，预计剩 '+proj+'，今天还需用约 '+extra+'。'))
      :(en
        ?('Credit "'+r.credit.name+'" ('+daysText+'): projected '+proj+' left at expiry; use ~'+extra+'/day more.')
        :('额度「'+r.credit.name+'」'+daysText+'，到期前预计剩 '+proj+'，需要每天多用约 '+extra+'。'));
    return {amount:null,creditId:r.credit.id,text};
  });
}
function renderHudCredits(en){
  const box=document.getElementById('hud-credits');if(!box)return;
  const alerts=creditAlertItems();
  box.hidden=!alerts.length;
  if(!alerts.length){box.innerHTML='';return;}
  box.innerHTML=alerts.map(r=>{
    const pct=Math.max(0,Math.min(100,Number(r.usedPctTenths)/10));
    const badge=en?'credit':'额度';
    const leftText=r.daysLeft===0?(en?'expires today':'今日到期'):(en?(r.daysLeft+'d left'):('剩 '+r.daysLeft+' 天'));
    const projShort=r.unit==='usd'
      ?creditCore.rationalMoneyText(r.projectedRemaining.num,r.projectedRemaining.den)
      :creditTokenText(creditCore.rationalTokensRound(r.projectedRemaining.num,r.projectedRemaining.den),en)+' tk';
    const note=en?('est. '+projShort+' left'):('预计剩 '+projShort);
    const tip=r.credit.name+' · '+creditConclusionText(r,en);
    return '<div class=hq-row data-kind="credit" data-warn="true" data-credit-id="'+esc(r.credit.id)+'" title="'+esc(tip)+'">'
      +'<div class=hq-top><span class=hq-name>'+esc(r.credit.name)+'</span><span class=hq-badge>'+badge+'</span><span class=hq-pct>'+Math.round(pct)+'%</span></div>'
      +'<div class=hq-track><i style="width:'+pct.toFixed(1)+'%"></i></div>'
      +'<div class=hq-meta><span>'+esc(leftText)+'</span><span class=hq-note>'+esc(note)+'</span></div>'
      +'</div>';
  }).join('');
}
function creditPersistConfig(next){
  creditConfig=next;
  try{localStorage.setItem(CREDITS_KEY,JSON.stringify(next));creditStorageMode='ok';}
  catch(e){creditStorageMode='unavailable';}
  renderCredits();
  renderBriefTipsNow();
  renderHud();
}
function renderCredits(){
  const host=document.getElementById('credit-body');if(!host)return;
  const en=dashboardLanguage==='en';
  const topBtn=document.getElementById('cost-credit-btn');
  if(topBtn)topBtn.textContent=en?'Manage credits':'设置额度';
  const titleEl=document.getElementById('credit-title');
  if(titleEl)titleEl.textContent=en?'Credit expiry tracking':'额度到期追踪';
  const addBtn=document.getElementById('credit-add-btn');
  if(addBtn)addBtn.textContent=en?'Add credit':'添加额度';
  const views=creditComputedViews();
  let html='';
  if(!views.length){
    html='<p class=credit-empty>'+esc(en
      ?'No prepaid or promotional credits tracked yet. Click "Add credit" or "Manage credits" to enter an allowance, scope, and expiry date, and forecast burn rate from the last 7 days. Stored in this browser only; never written to static reports.'
      :'尚未添加预付或赠送额度。点击“添加额度”或“设置额度”录入额度、适用范围与到期日，按近 7 日速度预测是否用得完。仅存本机浏览器，不写入静态报告。')+'</p>';
  }else{
    html='<div class=credit-list>'+views.map(r=>{
      const c=r.credit;
      const pctNum=Math.max(0,Math.min(100,Number(r.usedPctTenths)/10));
      const pctText=(r.usedPctTenths/10n).toString()+'.'+(r.usedPctTenths%10n).toString()+'%';
      const scopeSources=c.sources.map(sourceDisplayName).join(en?', ':'、');
      const scopeText=c.prefixes.length?scopeSources+' · '+c.prefixes.join(', '):scopeSources;
      const unitBadge=c.unit==='usd'?'USD':'Token';
      let statusBadge='',statusCls='';
      if(r.status==='expired'){statusBadge=en?'Expired':'已过期';}
      else if(r.status==='upcoming'){statusBadge=en?('Starts in '+r.daysUntilStart+'d'):(r.daysUntilStart+' 天后开始');}
      else if(r.daysLeft===0){statusBadge=en?'Expires today':'今日到期';statusCls=r.shouldAlert?' is-alert':'';}
      else{statusBadge=en?(r.daysLeft+'d left'):('剩 '+r.daysLeft+' 天');statusCls=r.shouldAlert?' is-alert':r.outcome==='on_track'?' is-ok':'';}
      const usedText=creditFormatValue(r.unit,r.used,en);
      const limitText=creditFormatValue(r.unit,r.limit,en);
      const remText=creditFormatValue(r.unit,r.remainingClamped,en);
      const rateText=creditFormatRational(r.unit,r.dailyRate,en);
      const rateLabel=r.rateWindowDays>0
        ?(en?('Last '+r.rateWindowDays+'d avg '+rateText+'/day'):('近 '+r.rateWindowDays+' 日均 '+rateText+'/天'))
        :(en?'Not started':'尚未开始');
      const verdict=creditConclusionText(r,en);
      const unpricedHtml=(r.unit==='usd'&&r.unpricedTokens>0n)
        ?'<p class=credit-unpriced>'+esc(en
          ?(creditTokenText(r.unpricedTokens,true)+' unpriced tokens excluded')
          :('另有 '+creditTokenText(r.unpricedTokens,false)+' token 未定价，未计入'))+'</p>'
        :'';
      const fallbackHtml=r.currencyFallback
        ?'<p class=credit-subnote>'+esc(en
          ?('Cost ledger is in '+costPrices.currency+'; this USD credit uses official USD reference prices.')
          :('当前账本币种为 '+costPrices.currency+'，此 USD 额度按官方 USD 参考价估算。'))+'</p>'
        :'';
      const confirmHtml=creditPendingDeleteId===c.id
        ?'<div class=credit-delete-confirm role=region aria-label="'+esc(en?'Confirm deletion':'确认删除')+'"><span>'+esc(en?('Delete credit "'+c.name+'"?'):('删除额度「'+c.name+'」？'))+'</span><div><button class=ghostbtn type=button data-credit-cancel-delete>'+esc(en?'Cancel':'取消')+'</button><button class="ghostbtn strong" type=button data-credit-confirm-delete="'+esc(c.id)+'">'+esc(en?'Confirm delete':'确认删除')+'</button></div></div>'
        :'';
      return '<article class=credit-row data-credit-id="'+esc(c.id)+'" data-credit-status="'+esc(r.status)+'" data-credit-outcome="'+esc(r.outcome)+'" data-credit-alert="'+String(r.shouldAlert)+'">'
        +'<div class=credit-row-top>'
          +'<div class=credit-row-title><span class=credit-name>'+esc(c.name)+'</span><span class=credit-tag>'+esc(unitBadge)+'</span><span class="credit-tag'+statusCls+'">'+esc(statusBadge)+'</span></div>'
          +'<div class=credit-row-actions><button class=ghostbtn type=button data-credit-edit="'+esc(c.id)+'">'+esc(en?'Edit':'编辑')+'</button><button class=ghostbtn type=button data-credit-delete="'+esc(c.id)+'">'+esc(en?'Delete':'删除')+'</button></div>'
        +'</div>'
        +'<div class=credit-meta><span>'+esc(scopeText)+'</span><span>·</span><span>'+esc(c.startDate+' → '+c.endDate)+'</span></div>'
        +'<div class=credit-bar-wrap>'
          +'<div class=credit-bar-numbers><span><strong>'+esc(usedText)+'</strong> / '+esc(limitText)+' ('+esc(pctText)+')</span><span>'+esc((en?'Left ':'剩 ')+remText+' · '+rateLabel)+'</span></div>'
          +'<div class=credit-bar-track role=progressbar aria-valuemin=0 aria-valuemax=100 aria-valuenow="'+Math.round(pctNum)+'" aria-label="'+esc(c.name)+'"><i class=credit-bar-fill style="width:'+pctNum.toFixed(1)+'%"></i></div>'
        +'</div>'
        +'<p class=credit-verdict>'+esc(verdict)+'</p>'
        +unpricedHtml+fallbackHtml+confirmHtml
        +'</article>';
    }).join('')+'</div>';
  }
  const notice=creditStorageNotice(en);
  const foot=en
    ?'Calculated across all tools (unaffected by Visible Tools or date/model filters). Stored in this browser only; never embedded in static or shared reports.'
    :'按全部工具真实用量计算，不受“显示的工具”隐藏或日期 / 模型筛选影响；仅存本机浏览器，不写入静态报告或分享卡。';
  host.innerHTML=html+'<p class=budget-note>'+esc(foot)+'</p>'+(notice?'<p class=budget-storage id=credit-storage role=status>'+esc(notice)+'</p>':'');
  syncCreditEditorText();
}
function creditSelectedUnit(){
  const tok=document.getElementById('credit-unit-tokens');
  return tok&&tok.checked?'tokens':'usd';
}
function syncCreditUnitUI(){
  const en=dashboardLanguage==='en',unit=creditSelectedUnit();
  const label=document.getElementById('credit-amount-label');
  const help=document.getElementById('credit-amount-help');
  const input=document.getElementById('credit-amount');
  if(unit==='usd'){
    if(label)label.textContent=en?'Credit amount (USD)':'额度金额（USD）';
    if(help)help.textContent=en?'Positive USD amount, up to 2 decimal places, max 1,000,000 (e.g. 500 or 500.00).':'正数美元金额，最多两位小数，上限 1,000,000（如 500 或 500.00）。';
    if(input)input.placeholder='500.00';
  }else{
    if(label)label.textContent=en?'Credit token allowance':'额度 Token 数';
    if(help)help.textContent=en?'Positive integer; supports K / M / B suffixes (e.g. 50000000 or 50M).':'正整数，支持 K / M / B 后缀（如 50000000 或 50M）。';
    if(input)input.placeholder='50M';
  }
}
function syncCreditEditorText(){
  const modal=document.getElementById('credit-modal');if(!modal)return;
  const en=dashboardLanguage==='en',editing=!!(creditDraft&&creditDraft.id);
  const set=(id,zh,enText)=>{const el=document.getElementById(id);if(el)el.textContent=en?enText:zh;};
  set('credit-modal-title',editing?'编辑额度':'添加额度',editing?'Edit credit':'Add credit');
  set('credit-modal-note','按费用账本口径（USD）或 Token 总量追踪预付/赠送额度；仅保存在本机浏览器，不进入静态报告。','Track prepaid or promotional credits by Cost Ledger USD spend or total tokens. Stored in this browser only; never written to static reports.');
  set('credit-name-label','名称','Name');
  set('credit-sources-label','适用来源（多选）','Applicable sources (multi-select)');
  set('credit-prefixes-label','模型名前缀（可选，逗号分隔）','Model name prefixes (optional, comma-separated)');
  set('credit-unit-label','额度口径','Credit unit');
  set('credit-unit-usd-label','金额（USD，按费用账本口径）','Amount (USD, Cost Ledger rates)');
  set('credit-unit-tokens-label','Token 数','Token count');
  set('credit-start-label','开始日期','Start date');
  set('credit-end-label','到期日期','Expiry date');
  set('credit-save','保存额度','Save credit');
  set('credit-cancel','取消','Cancel');
  const x=document.getElementById('credit-x');if(x)x.setAttribute('aria-label',en?'Close':'关闭');
  const nameIn=document.getElementById('credit-name');
  if(nameIn)nameIn.placeholder=en?'e.g. OpenCode promo $500':'例如：OpenCode 赠送额度';
  const prefIn=document.getElementById('credit-prefixes');
  if(prefIn)prefIn.placeholder=en?'e.g. deepseek-, glm- (blank = all models)':'例如：deepseek-, glm-（留空表示所选来源的全部模型）';
  syncCreditUnitUI();
}
function openCreditEditor(editId){
  if(activeModal())return;
  const existing=editId?creditConfig.credits.find(c=>c.id===editId)||null:null;
  const today=creditToday()||'2026-01-01';
  creditDraft={id:existing?existing.id:null};
  const nameIn=document.getElementById('credit-name');
  const prefIn=document.getElementById('credit-prefixes');
  const amountIn=document.getElementById('credit-amount');
  const startIn=document.getElementById('credit-start');
  const endIn=document.getElementById('credit-end');
  const usdRadio=document.getElementById('credit-unit-usd');
  const tokRadio=document.getElementById('credit-unit-tokens');
  const srcHost=document.getElementById('credit-sources-list');
  const status=document.getElementById('credit-editor-status');
  const sources=creditAvailableSources(existing?existing.sources:[]);
  const checkedSet=new Set(existing?existing.sources:(sources.length===1?[sources[0]]:[]));
  if(srcHost){
    srcHost.innerHTML=sources.map(src=>'<label class=credit-src-opt><input type=checkbox name=credit-source value="'+esc(src)+'"'+(checkedSet.has(src)?' checked':'')+'><span>'+esc(sourceDisplayName(src))+'</span></label>').join('');
  }
  if(nameIn){nameIn.value=existing?existing.name:'';nameIn.removeAttribute('aria-invalid');}
  if(prefIn)prefIn.value=existing?existing.prefixes.join(', '):'';
  if(usdRadio)usdRadio.checked=!existing||existing.unit==='usd';
  if(tokRadio)tokRadio.checked=!!(existing&&existing.unit==='tokens');
  if(amountIn){amountIn.value=existing?existing.amount:'';amountIn.removeAttribute('aria-invalid');}
  if(startIn){startIn.value=existing?existing.startDate:today;startIn.removeAttribute('aria-invalid');}
  if(endIn){endIn.value=existing?existing.endDate:addISODays(today,30);endIn.removeAttribute('aria-invalid');}
  if(status)status.textContent=creditStorageNotice(dashboardLanguage==='en');
  syncCreditEditorText();
  openModal(document.getElementById('credit-modal'),nameIn);
}
function closeCreditEditor(){
  creditDraft=null;
  closeModal(document.getElementById('credit-modal'));
}
function saveCredit(){
  if(!creditDraft)return;
  const en=dashboardLanguage==='en';
  const status=document.getElementById('credit-editor-status');
  const nameIn=document.getElementById('credit-name');
  const prefIn=document.getElementById('credit-prefixes');
  const amountIn=document.getElementById('credit-amount');
  const startIn=document.getElementById('credit-start');
  const endIn=document.getElementById('credit-end');
  [nameIn,amountIn,startIn,endIn].forEach(el=>el&&el.removeAttribute('aria-invalid'));
  const name=(nameIn?nameIn.value:'').replace(/[\u0000-\u001f\u007f]/g,'').trim().slice(0,80);
  if(!name){
    if(nameIn){nameIn.setAttribute('aria-invalid','true');nameIn.focus();}
    if(status)status.textContent=en?'Please enter a credit name.':'请输入额度名称。';
    return;
  }
  const selectedSources=[...document.querySelectorAll('#credit-sources-list input[name=credit-source]:checked')].map(el=>el.value);
  if(!selectedSources.length){
    if(status)status.textContent=en?'Select at least one source.':'请至少选择一个适用来源。';
    document.querySelector('#credit-sources-list input[name=credit-source]')?.focus();
    return;
  }
  const unit=creditSelectedUnit();
  const rawAmount=(amountIn?amountIn.value:'').trim();
  const parsedAmount=unit==='usd'?creditCore.parseUsdAmount(rawAmount):creditCore.parseTokenInput(rawAmount);
  if(!parsedAmount.ok){
    if(amountIn){amountIn.setAttribute('aria-invalid','true');amountIn.focus();}
    if(status)status.textContent=unit==='usd'
      ?(en?'Enter a positive USD amount (up to 2 decimals, max 1,000,000).':'请输入正数美元金额（最多两位小数，上限 1,000,000）。')
      :(en?'Enter a positive token count (integer or K/M/B suffix, max 1e15).':'请输入正整数 Token 数（支持 K/M/B 后缀，上限 1e15）。');
    return;
  }
  const startDate=(startIn?startIn.value:'').trim();
  const endDate=(endIn?endIn.value:'').trim();
  if(!isoDayValid(startDate)){
    if(startIn){startIn.setAttribute('aria-invalid','true');startIn.focus();}
    if(status)status.textContent=en?'Enter a valid start date.':'请输入有效的开始日期。';
    return;
  }
  if(!isoDayValid(endDate)){
    if(endIn){endIn.setAttribute('aria-invalid','true');endIn.focus();}
    if(status)status.textContent=en?'Enter a valid expiry date.':'请输入有效的到期日期。';
    return;
  }
  if(endDate<startDate){
    if(endIn){endIn.setAttribute('aria-invalid','true');endIn.focus();}
    if(status)status.textContent=en?'Expiry date cannot be earlier than start date.':'到期日期不能早于开始日期。';
    return;
  }
  const prefixes=creditCore.parsePrefixesInput(prefIn?prefIn.value:'');
  const id=creditDraft.id||('cr-'+Date.now().toString(36)+'-'+Math.random().toString(36).slice(2,7));
  const candidate={id,name,sources:selectedSources,prefixes,unit,amount:parsedAmount.text,startDate,endDate};
  const nextCredits=creditDraft.id
    ?creditConfig.credits.map(c=>c.id===creditDraft.id?candidate:c)
    :[...creditConfig.credits,candidate];
  const clean=creditCore.sanitizeConfig({v:1,credits:nextCredits});
  if(!clean||JSON.stringify(clean).length>CREDITS_MAX_JSON){
    if(status)status.textContent=en?'Local credit capacity reached; not saved.':'本地额度数量或容量已达上限，未保存。';
    return;
  }
  creditPendingDeleteId=null;
  creditPersistConfig(clean);
  closeCreditEditor();
  toast(en?'Credit saved.':'额度已保存。');
}
(function bindCredits(){
  document.getElementById('cost-credit-btn')?.addEventListener('click',()=>openCreditEditor(null));
  document.getElementById('credit-add-btn')?.addEventListener('click',()=>openCreditEditor(null));
  document.getElementById('credit-save')?.addEventListener('click',saveCredit);
  for(const id of ['credit-x','credit-cancel'])document.getElementById(id)?.addEventListener('click',closeCreditEditor);
  for(const id of ['credit-unit-usd','credit-unit-tokens'])document.getElementById(id)?.addEventListener('change',syncCreditUnitUI);
  const modal=document.getElementById('credit-modal');
  modal?.addEventListener('click',event=>{if(event.target===modal)closeCreditEditor();});
  modal?.addEventListener('keydown',event=>{
    if(event.key==='Escape'){event.preventDefault();event.stopPropagation();closeCreditEditor();}
    else trapModalFocus(event,modal);
  });
  document.getElementById('credit-body')?.addEventListener('click',event=>{
    const editBtn=event.target.closest('[data-credit-edit]');
    if(editBtn){openCreditEditor(editBtn.dataset.creditEdit);return;}
    const delBtn=event.target.closest('[data-credit-delete]');
    if(delBtn){creditPendingDeleteId=delBtn.dataset.creditDelete;renderCredits();return;}
    const cancelDel=event.target.closest('[data-credit-cancel-delete]');
    if(cancelDel){creditPendingDeleteId=null;renderCredits();return;}
    const confirmDel=event.target.closest('[data-credit-confirm-delete]');
    if(confirmDel){
      const targetId=confirmDel.dataset.creditConfirmDelete;
      creditPendingDeleteId=null;
      const next=creditCore.sanitizeConfig({v:1,credits:creditConfig.credits.filter(c=>c.id!==targetId)});
      if(next){
        creditPersistConfig(next);
        toast(dashboardLanguage==='en'?'Credit deleted.':'额度已删除。');
      }
    }
  });
})();
/* ---- 订阅回本计算器（#70）：纯计算在 subscription_core.js，配置仅存本机浏览器 ---- */
const SUBSCRIPTIONS_KEY='tk-subscriptions-v1',SUBSCRIPTIONS_MAX_JSON=16384;
const subscriptionCore=SubscriptionCore.create({CostCore,isoDayValid,addISODays});
const SUBSCRIPTION_COPY=Object.freeze({
  zh:{
    sectionTitle:'订阅回本',
    popHeading:'订阅',
    addBtn:'添加订阅',
    manageBtn:'管理订阅',
    manageCount:n=>'管理订阅（'+n+'）',
    modalAddTitle:'添加订阅',
    modalEditTitle:'编辑订阅',
    modalManageTitle:'订阅设置',
    newBtn:'新建订阅',
    savedHeading:n=>'已保存的订阅（'+n+' / 20）',
    nameLabel:'名称',
    namePlaceholder:'例如：月度订阅',
    feeLabel:'月费（USD）',
    feePlaceholder:'0.00',
    billingDayLabel:'计费日（每月 1–28 号）',
    billingDayPlaceholder:'1',
    sourcesLabel:'覆盖的工具（多选）',
    prefixesLabel:'模型名前缀（可选，逗号分隔）',
    prefixesPlaceholder:'例如：claude-opus-, claude-sonnet-（留空表示所选工具全部模型）',
    startLabel:'开始日期',
    endLabel:'结束日期（可选）',
    saveBtn:'保存订阅',
    cancelBtn:'关闭',
    editBtn:'编辑',
    deleteBtn:'删除',
    cancelDeleteBtn:'取消',
    confirmDeleteBtn:'确认删除',
    deletePrompt:name=>'删除订阅「'+name+'」？',
    closeAria:'关闭',
    note:'按官方 API 参考价折算，只用来判断订阅值不值，不是实际扣费，也不代表订阅的用量上限。',
    modalNote:'按官方 API 参考价折算，只用来判断订阅值不值，不是实际扣费，也不代表订阅的用量上限。仅保存在本机浏览器，不进入静态报告。',
    perMonth:'/月',
    billingDayTag:d=>'每月 '+d+' 号计费',
    apiEquiv:v=>'本期按 API 价约 '+v,
    endedApiEquiv:v=>'末期按 API 价约 '+v,
    unpaid:'未回本',
    dailyAvg:v=>'日均 '+v,
    projected:v=>'预计 '+v,
    daysLeft:n=>n===0?'今日结账':'还剩 '+n+' 天',
    upcoming:d=>'尚未开始（'+d+' 生效）',
    ended:d=>'已结束（'+d+'）',
    unpriced:t=>'另有 '+t+(/[万亿]$/.test(t)?'':' 个')+'待定价 token 未计入',
    savedToast:'订阅已保存。',
    deletedToast:'订阅已删除。',
    errName:'请输入订阅名称（不超过 80 字）。',
    errFee:'请输入正数美元月费（最多两位小数，上限 1,000,000）。',
    errBillingDay:'请输入 1 到 28 之间的整数计费日。',
    errSources:'请至少选择一个覆盖的工具。',
    errPrefixes:'每条模型前缀不超过 64 个字符，最多 32 条。',
    errStart:'请输入有效的开始日期。',
    errEnd:'请输入有效的结束日期，或留空。',
    errEndOrder:'结束日期不能早于开始日期。',
    errCap:'本地订阅已达 20 条上限或容量限制，未保存。',
    storageCorrupt:'本地订阅配置损坏，已忽略且未覆盖；显式保存将替换不可用配置。',
    storageUnavailable:'浏览器存储不可用，订阅仅本次页面有效。'
  },
  en:{
    sectionTitle:'Subscription value',
    popHeading:'Subscriptions',
    addBtn:'Add subscription',
    manageBtn:'Manage subscriptions',
    manageCount:n=>'Manage subscriptions ('+n+')',
    modalAddTitle:'Add subscription',
    modalEditTitle:'Edit subscription',
    modalManageTitle:'Subscription settings',
    newBtn:'New subscription',
    savedHeading:n=>'Saved subscriptions ('+n+' / 20)',
    nameLabel:'Name',
    namePlaceholder:'e.g. Monthly plan',
    feeLabel:'Monthly fee (USD)',
    feePlaceholder:'0.00',
    billingDayLabel:'Billing day (1–28)',
    billingDayPlaceholder:'1',
    sourcesLabel:'Covered tools (multi-select)',
    prefixesLabel:'Model prefixes (optional, comma-separated)',
    prefixesPlaceholder:'e.g. claude-opus-, claude-sonnet- (blank = all models)',
    startLabel:'Start date',
    endLabel:'End date (optional)',
    saveBtn:'Save subscription',
    cancelBtn:'Close',
    editBtn:'Edit',
    deleteBtn:'Delete',
    cancelDeleteBtn:'Cancel',
    confirmDeleteBtn:'Confirm delete',
    deletePrompt:name=>'Delete subscription "'+name+'"?',
    closeAria:'Close',
    note:'Estimated at official API reference rates to gauge whether a subscription pays off; not actual billing and does not represent subscription usage limits.',
    modalNote:'Estimated at official API reference rates to gauge whether a subscription pays off; not actual billing and does not represent subscription usage limits. Stored in this browser only; never written to static reports.',
    perMonth:'/mo',
    billingDayTag:d=>'Day '+d+' monthly',
    apiEquiv:v=>'~'+v+' at API rates',
    endedApiEquiv:v=>'~'+v+' at API rates (final cycle)',
    unpaid:'not paid back',
    dailyAvg:v=>v+'/day',
    projected:v=>'est. '+v,
    daysLeft:n=>n===0?'ends today':n+'d left',
    upcoming:d=>'Not started (starts '+d+')',
    ended:d=>'Ended '+d,
    unpriced:t=>t+' unpriced tokens excluded',
    savedToast:'Subscription saved.',
    deletedToast:'Subscription deleted.',
    errName:'Please enter a subscription name (max 80 characters).',
    errFee:'Enter a positive USD monthly fee (up to 2 decimals, max 1,000,000).',
    errBillingDay:'Enter a whole billing day between 1 and 28.',
    errSources:'Select at least one covered tool.',
    errPrefixes:'Each model prefix must be at most 64 characters (up to 32 prefixes).',
    errStart:'Enter a valid start date.',
    errEnd:'Enter a valid end date, or leave blank.',
    errEndOrder:'End date cannot be earlier than start date.',
    errCap:'Local subscription limit (20) or storage cap reached; not saved.',
    storageCorrupt:'Local subscription config is corrupt and was ignored without overwriting; saving replaces the unusable config.',
    storageUnavailable:'Browser storage unavailable; subscriptions apply to this page session only.'
  }
});
let subscriptionStorageMode='ok',subscriptionConfig={v:1,subscriptions:[]},subscriptionDraft=null,subscriptionPendingDeleteId=null;
function subCopy(){return SUBSCRIPTION_COPY[dashboardLanguage==='en'?'en':'zh'];}
function subscriptionLoadConfig(){
  let stored;
  try{stored=localStorage.getItem(SUBSCRIPTIONS_KEY);}catch(e){subscriptionStorageMode='unavailable';return {v:1,subscriptions:[]};}
  if(stored===null)return {v:1,subscriptions:[]};
  let clean=null;
  if(stored.length<=SUBSCRIPTIONS_MAX_JSON)try{clean=subscriptionCore.sanitizeConfig(JSON.parse(stored));}catch(e){}
  if(!clean){subscriptionStorageMode='corrupt';return {v:1,subscriptions:[]};}
  return clean;
}
subscriptionConfig=subscriptionLoadConfig();
function subscriptionStorageNotice(){
  const t=subCopy();
  if(subscriptionStorageMode==='corrupt')return t.storageCorrupt;
  if(subscriptionStorageMode==='unavailable')return t.storageUnavailable;
  return '';
}
function subscriptionToday(){return creditToday();}
function subscriptionComputedViews(){
  if(typeof subscriptionCore==='undefined')return [];
  const today=subscriptionToday();
  if(!today)return [];
  return subscriptionCore.computeAll({subscriptions:subscriptionConfig.subscriptions,today,cost:DATA.cost});
}
function ensureSubscriptionDOM(){
  const costSection=document.getElementById('section-cost');
  if(costSection&&!document.getElementById('sub-panel')){
    const panel=document.createElement('section');
    panel.className='sub-panel';
    panel.id='sub-panel';
    panel.setAttribute('data-i18n-skip','');
    const details=document.getElementById('cost-details');
    if(details&&details.parentNode===costSection)costSection.insertBefore(panel,details);
    else costSection.appendChild(panel);
  }
  const modsPop=document.getElementById('mods-pop');
  if(modsPop&&!document.getElementById('subs-pop-section')){
    const sec=document.createElement('div');
    sec.className='pop-section sub-pop-section';
    sec.id='subs-pop-section';
    sec.setAttribute('data-i18n-skip','');
    sec.innerHTML='<h3 id=subs-pop-heading></h3><button class=sub-pop-btn id=subs-pop-manage type=button></button>';
    modsPop.appendChild(sec);
  }
  if(!document.getElementById('sub-modal')){
    const modal=document.createElement('div');
    modal.className='modal cost-modal sub-modal';
    modal.id='sub-modal';
    modal.setAttribute('aria-hidden','true');
    modal.innerHTML='<div class="sheet sub-sheet" role=dialog aria-modal=true aria-labelledby=sub-modal-title data-i18n-skip>'
      +'<button class=x id=sub-x type=button aria-label=关闭>×</button>'
      +'<h3 id=sub-modal-title></h3>'
      +'<p id=sub-modal-note class=sub-modal-note></p>'
      +'<div id=sub-saved-wrap class=sub-saved-wrap hidden>'
        +'<div class=sub-saved-head><span id=sub-saved-heading class=sub-saved-heading></span><button class=sub-text-btn id=sub-new-btn type=button hidden></button></div>'
        +'<div id=sub-saved-list class=sub-saved-list></div>'
      +'</div>'
      +'<div class=sub-form>'
        +'<label class=sub-field for=sub-name><span id=sub-name-label></span><input id=sub-name type=text maxlength=80 autocomplete=off></label>'
        +'<div class=sub-grid2>'
          +'<label class=sub-field for=sub-fee><span id=sub-fee-label></span><input id=sub-fee type=text inputmode=decimal maxlength=32 autocomplete=off></label>'
          +'<label class=sub-field for=sub-billing-day><span id=sub-billing-day-label></span><input id=sub-billing-day type=number min=1 max=28 step=1 inputmode=numeric autocomplete=off></label>'
        +'</div>'
        +'<fieldset class=sub-fieldset><legend id=sub-sources-label></legend><div class=sub-sources-box><div class=sub-sources id=sub-sources-list role=group aria-labelledby=sub-sources-label></div></div></fieldset>'
        +'<label class=sub-field for=sub-prefixes><span id=sub-prefixes-label></span><input id=sub-prefixes type=text autocomplete=off spellcheck=false></label>'
        +'<div class=sub-grid2>'
          +'<label class=sub-field for=sub-start><span id=sub-start-label></span><input id=sub-start type=date></label>'
          +'<label class=sub-field for=sub-end><span id=sub-end-label></span><input id=sub-end type=date></label>'
        +'</div>'
      +'</div>'
      +'<div id=sub-editor-status class=sub-editor-status role=alert aria-live=polite></div>'
      +'<div class=sub-modal-actions><button class=sub-btn-primary id=sub-save type=button></button><button class=sub-btn-secondary id=sub-cancel type=button></button></div>'
    +'</div>';
    document.body.appendChild(modal);
  }
}
function subscriptionPersistConfig(next){
  subscriptionConfig=next;
  try{localStorage.setItem(SUBSCRIPTIONS_KEY,JSON.stringify(next));subscriptionStorageMode='ok';}
  catch(e){subscriptionStorageMode='unavailable';}
  renderSubscriptions();
  renderSubscriptionModalList();
}
function renderSubscriptionPop(){
  const t=subCopy();
  const heading=document.getElementById('subs-pop-heading');
  if(heading)heading.textContent=t.popHeading;
  const btn=document.getElementById('subs-pop-manage');
  if(btn){
    const n=subscriptionConfig.subscriptions.length;
    btn.textContent=n>0?t.manageCount(n):t.manageBtn;
  }
}
function subscriptionRowHtml(r){
  const t=subCopy(),en=dashboardLanguage==='en',s=r.subscription;
  const feeStr=subscriptionCore.feeText(r.fee)+t.perMonth;
  const sep='<span class=sub-sep aria-hidden=true> · </span>';
  const unpricedHtml=r.unpricedTokens>0n
    ?sep+'<span class=sub-meta>'+esc(t.unpriced(creditTokenText(r.unpricedTokens,en)))+'</span>'
    :'';
  if(r.status==='upcoming'){
    return '<div class=sub-row role=listitem data-sub-id="'+esc(s.id)+'" data-sub-status=upcoming>'
      +'<span class=sub-name>'+esc(s.name)+'</span>'
      +sep+'<span class=sub-num>'+esc(feeStr)+'</span>'
      +sep+'<span class=sub-meta>'+esc(t.upcoming(s.startDate))+'</span>'
      +'</div>';
  }
  const eqText=CostCore.moneyText(r.equivalent,'USD');
  const multStr=subscriptionCore.multipleText(r.multiple.num,r.multiple.den);
  const multHtml=r.paidBack
    ?'<span class="sub-mult is-paid">'+esc(multStr)+'</span>'
    :'<span class="sub-mult is-unpaid">'+esc(multStr+' '+t.unpaid)+'</span>';
  const dailyStr=subscriptionCore.rationalMoneyText(r.dailyAvg.num,r.dailyAvg.den);
  if(r.status==='ended'){
    return '<div class=sub-row role=listitem data-sub-id="'+esc(s.id)+'" data-sub-status=ended data-sub-paid="'+String(r.paidBack)+'">'
      +'<span class=sub-name>'+esc(s.name)+'</span>'
      +sep+'<span class=sub-num>'+esc(feeStr)+'</span>'
      +sep+'<span class=sub-equiv>'+esc(t.endedApiEquiv(eqText))+'</span>'
      +sep+multHtml
      +sep+'<span class=sub-meta>'+esc(t.dailyAvg(dailyStr))+'</span>'
      +sep+'<span class=sub-meta>'+esc(t.ended(s.endDate))+'</span>'
      +unpricedHtml
      +'</div>';
  }
  const projHtml=r.daysLeft>0
    ?sep+'<span class=sub-meta>'+esc(t.projected(subscriptionCore.multipleText(r.projectedMultiple.num,r.projectedMultiple.den)))+'</span>'
    :'';
  return '<div class=sub-row role=listitem data-sub-id="'+esc(s.id)+'" data-sub-status=active data-sub-paid="'+String(r.paidBack)+'">'
    +'<span class=sub-name>'+esc(s.name)+'</span>'
    +sep+'<span class=sub-num>'+esc(feeStr)+'</span>'
    +sep+'<span class=sub-equiv>'+esc(t.apiEquiv(eqText))+'</span>'
    +sep+multHtml
    +sep+'<span class=sub-meta>'+esc(t.dailyAvg(dailyStr))+'</span>'
    +projHtml
    +sep+'<span class=sub-meta>'+esc(t.daysLeft(r.daysLeft))+'</span>'
    +unpricedHtml
    +'</div>';
}
function renderSubscriptions(){
  ensureSubscriptionDOM();
  renderSubscriptionPop();
  const panel=document.getElementById('sub-panel');if(!panel)return;
  const t=subCopy();
  const views=subscriptionComputedViews();
  const notice=subscriptionStorageNotice();
  const noticeHtml=notice?'<p class=sub-storage id=sub-storage role=status>'+esc(notice)+'</p>':'';
  if(!views.length){
    panel.classList.add('is-empty');
    panel.removeAttribute('aria-labelledby');
    panel.innerHTML='<div class=sub-empty-bar><button class=sub-text-btn id=sub-add-btn type=button>'+esc(t.addBtn)+'</button></div>'+noticeHtml;
  }else{
    panel.classList.remove('is-empty');
    panel.setAttribute('aria-labelledby','sub-title');
    panel.innerHTML='<div class=sub-head><h3 class=sub-title id=sub-title>'+esc(t.sectionTitle)+'</h3><button class=sub-text-btn id=sub-manage-btn type=button>'+esc(t.manageBtn)+'</button></div>'
      +'<div class=sub-list role=list>'+views.map(subscriptionRowHtml).join('')+'</div>'
      +'<p class=sub-note>'+esc(t.note)+'</p>'
      +noticeHtml;
  }
  syncSubscriptionEditorText();
}
function renderSubscriptionModalList(){
  const wrap=document.getElementById('sub-saved-wrap');
  const list=document.getElementById('sub-saved-list');
  const heading=document.getElementById('sub-saved-heading');
  const newBtn=document.getElementById('sub-new-btn');
  if(!wrap||!list)return;
  const t=subCopy(),en=dashboardLanguage==='en';
  const items=subscriptionConfig.subscriptions;
  wrap.hidden=!items.length;
  if(heading)heading.textContent=t.savedHeading(items.length);
  if(newBtn){
    newBtn.textContent=t.newBtn;
    newBtn.hidden=!(subscriptionDraft&&subscriptionDraft.id);
  }
  if(!items.length){list.innerHTML='';return;}
  list.innerHTML=items.map(s=>{
    const fee=subscriptionCore.feeText(subscriptionCore.parseUsdAmount(s.monthlyFee).scaled)+t.perMonth;
    const scope=s.sources.map(sourceDisplayName).join(en?', ':'、')+(s.prefixes.length?' · '+s.prefixes.join(', '):'');
    const isEditing=subscriptionDraft&&subscriptionDraft.id===s.id;
    const confirmHtml=subscriptionPendingDeleteId===s.id
      ?'<div class=sub-delete-confirm role=region aria-label="'+esc(t.confirmDeleteBtn)+'"><span>'+esc(t.deletePrompt(s.name))+'</span><div class=sub-delete-confirm-actions><button class=sub-row-btn type=button data-sub-cancel-delete>'+esc(t.cancelDeleteBtn)+'</button><button class="sub-row-btn is-accent" type=button data-sub-confirm-delete="'+esc(s.id)+'">'+esc(t.confirmDeleteBtn)+'</button></div></div>'
      :'';
    return '<div class="sub-saved-item'+(isEditing?' is-editing':'')+'" data-sub-saved-id="'+esc(s.id)+'">'
      +'<div class=sub-saved-main><span class=sub-saved-name>'+esc(s.name)+'</span><span class=sub-saved-meta>'+esc(fee+' · '+t.billingDayTag(s.billingDay)+' · '+scope)+'</span></div>'
      +'<div class=sub-saved-actions><button class=sub-row-btn type=button data-sub-edit="'+esc(s.id)+'">'+esc(t.editBtn)+'</button><button class=sub-row-btn type=button data-sub-delete="'+esc(s.id)+'">'+esc(t.deleteBtn)+'</button></div>'
      +confirmHtml
      +'</div>';
  }).join('');
}
function syncSubscriptionEditorText(){
  const modal=document.getElementById('sub-modal');if(!modal)return;
  const t=subCopy(),editing=!!(subscriptionDraft&&subscriptionDraft.id);
  const set=(id,text)=>{const el=document.getElementById(id);if(el)el.textContent=text;};
  set('sub-modal-title',editing?t.modalEditTitle:(subscriptionConfig.subscriptions.length?t.modalManageTitle:t.modalAddTitle));
  set('sub-modal-note',t.modalNote);
  set('sub-name-label',t.nameLabel);
  set('sub-fee-label',t.feeLabel);
  set('sub-billing-day-label',t.billingDayLabel);
  set('sub-sources-label',t.sourcesLabel);
  set('sub-prefixes-label',t.prefixesLabel);
  set('sub-start-label',t.startLabel);
  set('sub-end-label',t.endLabel);
  set('sub-save',t.saveBtn);
  set('sub-cancel',t.cancelBtn);
  const x=document.getElementById('sub-x');if(x)x.setAttribute('aria-label',t.closeAria);
  const nameIn=document.getElementById('sub-name');if(nameIn)nameIn.placeholder=t.namePlaceholder;
  const feeIn=document.getElementById('sub-fee');if(feeIn)feeIn.placeholder=t.feePlaceholder;
  const dayIn=document.getElementById('sub-billing-day');if(dayIn)dayIn.placeholder=t.billingDayPlaceholder;
  const prefIn=document.getElementById('sub-prefixes');if(prefIn)prefIn.placeholder=t.prefixesPlaceholder;
  renderSubscriptionModalList();
}
function populateSubscriptionForm(existing){
  const today=subscriptionToday()||'2026-01-01';
  const defaultDay=Math.min(28,Math.max(1,Number(today.slice(8,10))||1));
  subscriptionDraft={id:existing?existing.id:null};
  const nameIn=document.getElementById('sub-name');
  const feeIn=document.getElementById('sub-fee');
  const dayIn=document.getElementById('sub-billing-day');
  const prefIn=document.getElementById('sub-prefixes');
  const startIn=document.getElementById('sub-start');
  const endIn=document.getElementById('sub-end');
  const srcHost=document.getElementById('sub-sources-list');
  const status=document.getElementById('sub-editor-status');
  const sources=creditAvailableSources(existing?existing.sources:[]);
  const checkedSet=new Set(existing?existing.sources:(sources.length===1?[sources[0]]:[]));
  if(srcHost){
    srcHost.innerHTML=sources.map(src=>'<label class=sub-src-opt><input type=checkbox name=sub-source value="'+esc(src)+'"'+(checkedSet.has(src)?' checked':'')+'><span>'+esc(sourceDisplayName(src))+'</span></label>').join('');
  }
  [nameIn,feeIn,dayIn,prefIn,startIn,endIn].forEach(el=>el&&el.removeAttribute('aria-invalid'));
  if(nameIn)nameIn.value=existing?existing.name:'';
  if(feeIn)feeIn.value=existing?existing.monthlyFee:'';
  if(dayIn)dayIn.value=String(existing?existing.billingDay:defaultDay);
  if(prefIn)prefIn.value=existing?existing.prefixes.join(', '):'';
  if(startIn)startIn.value=existing?existing.startDate:today;
  if(endIn)endIn.value=existing?existing.endDate:'';
  if(status){status.textContent=subscriptionStorageNotice();status.classList.toggle('is-error',false);}
  syncSubscriptionEditorText();
}
function openSubscriptionEditor(editId){
  ensureSubscriptionDOM();
  if(activeModal())return;
  subscriptionPendingDeleteId=null;
  const existing=editId?subscriptionConfig.subscriptions.find(s=>s.id===editId)||null:null;
  populateSubscriptionForm(existing);
  openModal(document.getElementById('sub-modal'),document.getElementById('sub-name'));
}
function closeSubscriptionEditor(){
  subscriptionDraft=null;
  subscriptionPendingDeleteId=null;
  closeModal(document.getElementById('sub-modal'));
}
function saveSubscription(){
  if(!subscriptionDraft)return;
  const t=subCopy();
  const status=document.getElementById('sub-editor-status');
  const nameIn=document.getElementById('sub-name');
  const feeIn=document.getElementById('sub-fee');
  const dayIn=document.getElementById('sub-billing-day');
  const prefIn=document.getElementById('sub-prefixes');
  const startIn=document.getElementById('sub-start');
  const endIn=document.getElementById('sub-end');
  [nameIn,feeIn,dayIn,prefIn,startIn,endIn].forEach(el=>el&&el.removeAttribute('aria-invalid'));
  const fail=(el,msg)=>{
    if(el){el.setAttribute('aria-invalid','true');el.focus();}
    if(status){status.textContent=msg;status.classList.add('is-error');}
  };
  const rawName=(nameIn?nameIn.value:'').replace(/[\u0000-\u001f\u007f]/g,'').trim();
  if(!rawName||rawName.length>subscriptionCore.MAX_NAME_LEN){fail(nameIn,t.errName);return;}
  const parsedFee=subscriptionCore.parseUsdAmount((feeIn?feeIn.value:'').trim());
  if(!parsedFee.ok){fail(feeIn,t.errFee);return;}
  const parsedDay=subscriptionCore.parseBillingDay((dayIn?dayIn.value:'').trim());
  if(!parsedDay.ok){fail(dayIn,t.errBillingDay);return;}
  const selectedSources=[...document.querySelectorAll('#sub-sources-list input[name=sub-source]:checked')].map(el=>el.value);
  if(!selectedSources.length){
    fail(document.querySelector('#sub-sources-list input[name=sub-source]'),t.errSources);
    return;
  }
  const rawPrefText=prefIn?prefIn.value:'';
  const rawPrefParts=rawPrefText.split(/[,，;\n]+/).map(s=>s.replace(/[\u0000-\u001f\u007f]/g,'').trim()).filter(Boolean);
  if(rawPrefParts.some(p=>p.length>subscriptionCore.MAX_PREFIX_LEN)||rawPrefParts.length>subscriptionCore.MAX_PREFIXES){
    fail(prefIn,t.errPrefixes);return;
  }
  const prefixes=subscriptionCore.parsePrefixesInput(rawPrefParts);
  const startDate=(startIn?startIn.value:'').trim();
  const endDate=(endIn?endIn.value:'').trim();
  if(!isoDayValid(startDate)){fail(startIn,t.errStart);return;}
  if(endDate&&!isoDayValid(endDate)){fail(endIn,t.errEnd);return;}
  if(endDate&&endDate<startDate){fail(endIn,t.errEndOrder);return;}
  const id=subscriptionDraft.id||('sub-'+Date.now().toString(36)+'-'+Math.random().toString(36).slice(2,7));
  const candidate={
    id,
    name:rawName,
    monthlyFee:parsedFee.text,
    billingDay:parsedDay.value,
    sources:selectedSources,
    prefixes,
    startDate,
    endDate
  };
  const nextSubs=subscriptionDraft.id
    ?subscriptionConfig.subscriptions.map(s=>s.id===subscriptionDraft.id?candidate:s)
    :[...subscriptionConfig.subscriptions,candidate];
  const clean=subscriptionCore.sanitizeConfig({v:1,subscriptions:nextSubs});
  if(!clean||JSON.stringify(clean).length>SUBSCRIPTIONS_MAX_JSON){
    fail(null,t.errCap);
    return;
  }
  subscriptionPendingDeleteId=null;
  subscriptionPersistConfig(clean);
  closeSubscriptionEditor();
  toast(t.savedToast);
}
(function bindSubscriptions(){
  ensureSubscriptionDOM();
  renderSubscriptionPop();
  document.getElementById('sub-panel')?.addEventListener('click',event=>{
    if(event.target.closest('#sub-add-btn,#sub-manage-btn'))openSubscriptionEditor(null);
  });
  document.getElementById('subs-pop-manage')?.addEventListener('click',()=>{
    const pop=document.getElementById('mods-pop');
    if(pop)pop.classList.remove('open');
    document.getElementById('mods-btn')?.setAttribute('aria-expanded','false');
    openSubscriptionEditor(null);
  });
  document.getElementById('sub-save')?.addEventListener('click',saveSubscription);
  for(const id of ['sub-x','sub-cancel'])document.getElementById(id)?.addEventListener('click',closeSubscriptionEditor);
  document.getElementById('sub-new-btn')?.addEventListener('click',()=>{
    subscriptionPendingDeleteId=null;
    populateSubscriptionForm(null);
    document.getElementById('sub-name')?.focus();
  });
  const modal=document.getElementById('sub-modal');
  modal?.addEventListener('click',event=>{
    if(event.target===modal){closeSubscriptionEditor();return;}
    const editBtn=event.target.closest('[data-sub-edit]');
    if(editBtn){
      const target=subscriptionConfig.subscriptions.find(s=>s.id===editBtn.dataset.subEdit)||null;
      if(target){subscriptionPendingDeleteId=null;populateSubscriptionForm(target);document.getElementById('sub-name')?.focus();}
      return;
    }
    const delBtn=event.target.closest('[data-sub-delete]');
    if(delBtn){subscriptionPendingDeleteId=delBtn.dataset.subDelete;renderSubscriptionModalList();return;}
    const cancelDel=event.target.closest('[data-sub-cancel-delete]');
    if(cancelDel){subscriptionPendingDeleteId=null;renderSubscriptionModalList();return;}
    const confirmDel=event.target.closest('[data-sub-confirm-delete]');
    if(confirmDel){
      const targetId=confirmDel.dataset.subConfirmDelete;
      subscriptionPendingDeleteId=null;
      const next=subscriptionCore.sanitizeConfig({v:1,subscriptions:subscriptionConfig.subscriptions.filter(s=>s.id!==targetId)});
      if(next){
        if(subscriptionDraft&&subscriptionDraft.id===targetId)populateSubscriptionForm(null);
        subscriptionPersistConfig(next);
        syncSubscriptionEditorText();
        toast(subCopy().deletedToast);
      }
    }
  });
  modal?.addEventListener('keydown',event=>{
    if(event.key==='Escape'){event.preventDefault();event.stopPropagation();closeSubscriptionEditor();}
    else trapModalFocus(event,modal);
  });
})();
function costComputeView(){
  // 日期 scope 在此外壳展开（gran/focusPeriod→day 集合），核心 compute 保持纯函数
  const info=rangeInfo();
  const granRows=scopedGranRows();
  const scopeRows=state.focusPeriod?granRows.filter(r=>r.period===state.focusPeriod):granRows;
  const days=new Set();scopeRows.forEach(r=>periodScopeDays(r.period,state.gran,info).forEach(d=>days.add(d)));
  const scope={days,models:effectiveActiveModelSet(),config:costPrices,catalog:DATA.pricing_catalog};
  if(hasHiddenSources())scope.sources=visibleSourceSet();
  return CostCore.compute(DATA.cost,scope);
}
function costView(){return memoDerived('cost|'+stateKey()+'|r'+costPriceRevision+'|'+costSnapshotTag(),costComputeView);}
function rawCostComputeView(){
  const info=rangeInfo();
  const granRows=rawScopedGranRows();
  const scopeRows=state.focusPeriod?granRows.filter(r=>r.period===state.focusPeriod):granRows;
  const days=new Set();scopeRows.forEach(r=>periodScopeDays(r.period,state.gran,info).forEach(d=>days.add(d)));
  return CostCore.compute(DATA.cost,{days,models:state.models,config:costPrices,catalog:DATA.pricing_catalog});
}
function costEntryStatus(e){
  if(e.hidden)return costT('隐藏 · 待定价','hidden · pending');
  return e.fullPriced?costT('已定价','priced'):costT('待定价','pending');
}
function costBarTitle(e,view){
  const lines=[costT('日志来源','source')+': '+costSourceLabel(e.model.source)];
  COST_PARTS.forEach((name,c)=>{
    if(e.partSums[c]===0n)return;
    const rate=e.rates[c]===null?costT('待定价','pending'):e.rateTexts[c];
    lines.push(costPartLabel(name)+': '+costGroup(e.partSums[c])+' tk × '+rate+' /M');
  });
  lines.push(costT('调用','calls')+': '+costGroup(e.calls)+' · '+costEntryStatus(e));
  if(e.reference&&e.reference.estimate)lines.push(costReferenceLabel(e.reference));
  else lines.push(e.reference?(e.reference.catalog==='user_override'?costT('本地定价覆写估算，非渠道实际扣费','Local pricing override estimate; not actual channel charges')+' · '+costReferenceLabel(e.reference):(e.reference.fromCatalog?costT('公开价目表估算，非渠道实际扣费','Public catalog estimate; not actual channel charges')+' · '+costReferenceLabel(e.reference):costT('官方参考估算，非渠道实际扣费','Official reference estimate; not actual channel charges')+' · '+costReferenceLabel(e.reference))):costT('按当前配置渠道单价估算，非实际扣费','Estimated with your configured channel unit prices; not actual charges'));
  return lines.join('\n');
}
function costPendingItems(view){
  return view.entries
    .filter(e=>!e.fullPriced)
    .map(e=>({entry:e,tokens:e.partSums.reduce((a,b)=>a+b,0n)}))
    .sort((a,b)=>(a.tokens>b.tokens?-1:a.tokens<b.tokens?1:a.entry.model.model.localeCompare(b.entry.model.model)||a.entry.model.source.localeCompare(b.entry.model.source)));
}
function renderCostPagerInto(pager,page,pageCount,onStep,total){
  if(!pager)return;
  if(pageCount<=1){pager.innerHTML='';return;}
  const totalText=total==null?'':' · '+costT('共 '+total+' 条',total+' entries');
  pager.innerHTML='<button type="button" class="ghostbtn" data-step="-1"'+(page===0?' disabled':'')+'>'+costT('上一页','Prev')+'</button><span class="pager-info">'+(page+1)+' / '+pageCount+totalText+'</span><button type="button" class="ghostbtn" data-step="1"'+(page>=pageCount-1?' disabled':'')+'>'+costT('下一页','Next')+'</button>';
  pager.querySelectorAll('button[data-step]').forEach(b=>b.addEventListener('click',()=>onStep(Number(b.dataset.step))));
}
function costCacheSavingsHtml(view){
  const s=costCacheSavings(view);
  if(!s.supported||s.pricedCount===0||s.savingsScaled<=0n)return '';
  const copy=COST_CACHE_SAVINGS_COPY[dashboardLanguage==='en'?'en':'zh'];
  const basis=s.referenceCount>0&&s.customCount>0?copy.basisMixed:s.referenceCount>0?copy.basisRef:copy.basisCustom;
  const ex=s.excludedCount>0?copy.excluded(s.excludedCount):'';
  const text=copy.prefix+costMoneyText(s.savingsScaled,s.currency)+copy.wrap(basis,ex);
  const title=copy.formula(costGroup(s.pricedTokens),s.excludedCount,costGroup(s.excludedTokens));
  return '<div class="cost-cache-savings" id="cost-cache-savings" title="'+esc(title)+'">'+esc(text)+'</div>';
}
function renderCostLedger(){
  renderBudget();
  renderCredits();
  renderSubscriptions();
  const host=document.getElementById('cost-body');if(!host)return;
  const button=document.getElementById('cost-price-btn'),details=document.getElementById('cost-details');
  const csvButton=document.getElementById('cost-csv-btn');
  const view=costView();
  if(!view.supported){
    if(button)button.disabled=true;
    if(csvButton)csvButton.disabled=true;
    if(details)details.hidden=true;
    host.innerHTML='<div class="cost-empty">'+costT('旧版快照没有计价数据，请重新生成报告；不会按 reuse 数据估算费用。','Legacy snapshot has no pricing data. Regenerate the report; cost is never estimated from reuse data.')+'</div>';
    return;
  }
  if(button)button.disabled=false;
  if(csvButton)csvButton.disabled=false;
  if(details)details.hidden=false;
  const pageCount=Math.max(1,Math.ceil(view.entries.length/COST_PAGE_SIZE));
  costState.page=Math.max(0,Math.min(costState.page,pageCount-1));
  const slice=view.entries.slice(costState.page*COST_PAGE_SIZE,(costState.page+1)*COST_PAGE_SIZE);
  const heroAmount=view.pricedCount===0?'—':esc(costMoneyText(view.subtotal,view.currency));
  const heroLabel=!view.entries.length?costT('所选区间没有可计价用量','No priceable usage in the selected range'):view.fullEstimate&&view.anyPriced?costT('估算总费用','Estimated total cost'):view.anyPriced?costT('已定价小计（存在待定价或口径未确认项，不显示完整总额）','Priced subtotal (pending or unverified items exist; no full total)'):costT('待定价','Pending pricing');
  const coveredCalls=view.totalCalls-view.unknownCalls,coveredTokens=view.totalTokens-view.unknownTokens;
  const chips=[{text:costT('币种','Currency')+' '+view.currency},{text:costT('调用覆盖','call coverage')+' '+costGroup(coveredCalls)+'/'+costGroup(view.totalCalls)}];
  // Token 覆盖仅在 total_incomplete=false 时给出；BigInt 半进位到 0.1%，避免 Number 精度丢失
  if(!view.totalIncomplete&&view.totalTokens>0n){
    const pctTenths=(coveredTokens*1000n*2n+view.totalTokens)/(view.totalTokens*2n);
    const pctText=Number(pctTenths)>=1000?'100':(Number(pctTenths)/10).toFixed(1);
    chips.push({text:costT('Token 覆盖','token coverage')+' '+costGroup(coveredTokens)+'/'+costGroup(view.totalTokens)+' · '+pctText+'%'});
  }
  if(view.unknownCalls>0n||view.unknownTokens>0n)chips.push({text:costT('口径未确认','unverified')+': '+costGroup(view.unknownCalls)+' '+costT('次','calls')+' / '+costGroup(view.unknownTokens)+' tk'});
  if(costPrices.reference&&view.currency==='USD'){
    const related=new Set(view.entries.filter(e=>e.reference&&e.reference.estimate).map(e=>e.key)).size;
    chips.push({text:costT('官方参考命中','Official reference matches')+': '+(view.referenceCount-related)});
    if(related)chips.push({text:costT('关联型号估算','Related model estimates')+': '+related});
  }
  if(view.pendingCount>0)chips.push({text:costT('待定价模型','models pending pricing')+': '+view.pendingCount,pendingToggle:true});
  if(view.invalidRows>0)chips.push({text:costT('非法数据行','invalid rows')+': '+view.invalidRows});
  const pendingItems=view.pendingCount>0?costPendingItems(view):[];
  const pendingOpen=!!(costState.pendingOpen&&pendingItems.length);
  const chipsHtml=chips.map(c=>c.pendingToggle?'<button type="button" class="cost-chip cost-chip-toggle" id="cost-pending-toggle" aria-expanded="'+String(pendingOpen)+'"'+(pendingOpen?' aria-controls="cost-pending-list"':'')+' title="'+esc(costT('点击展开或收起待定价模型列表','Click to expand or collapse pending pricing models'))+'">'+esc(c.text)+'</button>':'<span class="cost-chip">'+esc(c.text)+'</span>').join('');
  const pendingListHtml=pendingOpen?'<div class="cost-pending-list" id="cost-pending-list" role="region" aria-label="'+esc(costT('待定价模型列表','Models pending pricing'))+'"><div class="cost-pending-head">'+esc(costT('待定价模型明细（按 Token 量降序）','Models pending pricing (sorted by tokens)'))+'</div><ul>'+pendingItems.map(({entry,tokens})=>'<li><span class="cost-pending-model">'+esc(entry.model.model)+'</span> · <span class="cost-pending-source">'+esc(costSourceLabel(entry.model.source))+'</span> · <b class="cost-pending-tokens">'+costGroup(tokens)+' tokens</b></li>').join('')+'</ul></div>':'';
  const notice=costStorageNoticeText();
  const cacheSavingsHtml=costCacheSavingsHtml(view);
  const pricingPromptHtml=view.pendingCount>0?(pricingIsLive()?'<div class="cost-pricing-prompt"><button type="button" class="pricing-fetch-btn" id="cost-ledger-fetch-btn" data-pricing-refresh="1"'+(pricingRefreshInFlight||pricingOverrideInFlight.size?' disabled':'')+'>'+esc(pricingFetchBtnLabel())+'</button>'+(pricingFormatStateText()?'<span class="cost-ed-pricing-status" data-kind="'+esc(pricingRefreshState.kind)+'">'+esc(pricingFormatStateText())+'</span>':'')+'</div>':'<div class="cost-pricing-prompt"><span class="pricing-offline-hint">'+esc(pricingOfflineHintText())+'</span></div>'):'';
  const heroHtml='<div class="cost-hero"><div class="cost-amount"><span class="cost-cur">'+view.currency+'</span><span class="cost-value">'+heroAmount+'</span></div><div class="cost-hero-label">'+esc(heroLabel)+'</div>'+cacheSavingsHtml+'<div class="cost-chips">'+chipsHtml+'</div>'+pricingPromptHtml+pendingListHtml+(notice?'<div class="cost-notice" role="status">'+esc(notice)+'</div>':'')+(view.totalIncomplete?'<div class="cost-notice" role="status">'+esc(costT('部分日志的 Token 总量不可用（total_incomplete）：不显示完整 Token 总量与覆盖比例，费用估算可能不完整；调用覆盖仍有效。','Token totals are unavailable for some logs (total_incomplete): full token totals and coverage ratios are hidden and the estimate may be understated; call coverage remains valid.'))+'</div>':'')+'</div>';
  const bars=slice.map(e=>{
    const color=e.hidden?'var(--faint)':modelColor(e.model.identity);
    const width=e.fullPriced&&view.maxCost>0n?Number(e.costScaled*10000n/view.maxCost)/100:0;
    const amount=e.fullPriced?esc(costMoneyText(e.costScaled,view.currency)):esc(costEntryStatus(e));
    const srcLabel=costSourceLabel(e.model.source);
    const catBadge=e.reference&&e.reference.fromCatalog&&(e.fullPriced||e.reference.catalog==='user_override')?pricingCatalogBadgeHtml(e.reference):'';
    return '<div class="cost-bar-row'+(e.fullPriced?'':' is-pending')+'" tabindex="0" role="img" title="'+esc(costBarTitle(e,view))+'"><span class="cost-bar-name"><i class="cost-dot" style="background:'+color+'"></i><span class="cost-bar-model">'+esc(e.model.model)+'</span><small class="cost-source-tag">'+esc(srcLabel)+'</small>'+catBadge+'</span><span class="cost-bar-track"><span class="cost-bar-fill" style="width:'+width.toFixed(2)+'%;background:'+color+'"></span></span><span class="cost-bar-amt">'+amount+'</span></div>';
  }).join('');
  const barsHtml='<div class="cost-bars"><div class="cost-bars-head">'+costT('模型费用（每模型横条，固定 identity 色）','Model costs (bars use fixed identity colors)')+'</div>'+(view.entries.length?bars:'<div class="cost-empty-inline">'+costT('当前筛选下没有计价用量。','No priceable usage under the current filters.')+'</div>')+'<div class="dest-pager cost-pager" id="cost-pager"></div></div>';
  const referenceEnabled=costPrices.reference&&view.currency==='USD';
  const notes=[referenceEnabled?costT('官方参考估算，非渠道实际扣费；手填条目优先。日级用量无法识别每次长上下文档或时段折扣，统一按短档／峰时基准估算。','Official reference estimate, not actual channel charges; custom entries take priority. Daily usage cannot identify per-request long-context tiers or time discounts; short-context / peak-hour baselines apply.'):costT('按你确认的当前统一有效渠道单价估算所选区间，非实际扣费；订阅 Token 额度不能折算为实际花费。','Estimated from your confirmed current effective channel unit prices for the selected range; not actual charges. Subscription token quotas cannot be converted into real spend.')];
  if(referenceEnabled)notes.push(costT('参考价核对日期：','Reference prices checked: ')+Object.values(COST_REFERENCE.vendors).map(v=>v.label+' '+v.date).join(' · ')+' · '+costT('USD／百万 Token，全部按模型官方价。OpenAI Standard ≤272K；DeepSeek 峰时基准（off-peak 五折）；Z.ai 国际美元参考，不代表国内智谱同价；Claude 为 Anthropic 官方价、Kimi 为 Moonshot 官方价。未公布分量留空，不视作免费。订阅、工具、缓存存储费不纳入。','USD / million tokens, all at official per-model rates. OpenAI Standard ≤272K; DeepSeek peak-hour baseline (off-peak 50% discount); Z.ai international USD reference, not domestic Zhipu pricing; Claude uses Anthropic official rates and Kimi uses Moonshot official rates. Unpublished components remain pending, not free. Subscription, tool and cache storage fees are excluded.'));
  if(view.hasCacheWrite)notes.push(costT('Claude 缓存写为合并统计，只能配置统一有效单价，不等同 5m/1h 分档账单。','Claude cache writes are merged; only one uniform effective price can be configured, not the 5m/1h tiered bill.'));
  notes.push(costT('私人手填价只存本机浏览器（tk-cost-v1），不嵌入报告；公开参考价随网页资产内嵌。source 是日志来源标签，不是计费渠道。','Private custom prices are stored only in this browser (tk-cost-v1), never embedded in reports; public references are included in page assets. source is a log-source label, not a billing channel.'));
  const sources=referenceEnabled?'<p class="cost-reference-sources">'+costT('官方来源（点击才访问）：','Official sources (visited only when clicked): ')+Object.values(COST_REFERENCE.vendors).filter(v=>v.url).map(v=>'<a href="'+esc(v.url)+'" target="_blank" rel="noopener noreferrer">'+esc(v.label)+'</a>').join(' · ')+'</p>':'';
  const footHtml='<div class="cost-notes">'+notes.map(n=>'<p>'+esc(n)+'</p>').join('')+sources+'</div>';
  host.innerHTML='<div class="cost-hero-row">'+heroHtml+barsHtml+'</div>'+footHtml;
  const pendingToggle=document.getElementById('cost-pending-toggle');
  if(pendingToggle)pendingToggle.addEventListener('click',()=>{costState.pendingOpen=!costState.pendingOpen;renderCostLedger();document.getElementById('cost-pending-toggle')?.focus();});
  const ledgerFetchBtn=document.getElementById('cost-ledger-fetch-btn');
  if(ledgerFetchBtn)ledgerFetchBtn.addEventListener('click',()=>pricingFetchCatalog({force:true}));
  renderCostPagerInto(document.getElementById('cost-pager'),costState.page,pageCount,step=>{costState.page=Math.max(0,Math.min(costState.page+step,pageCount-1));renderCostLedger();},view.entries.length);
  const head=document.getElementById('cost-table-head'),bodyEl=document.getElementById('cost-table-body');
  if(head)head.innerHTML='<tr><th>'+costT('模型','Model')+'</th><th>'+costT('日志来源','source')+'</th>'+COST_PARTS.map(p=>'<th>'+costPartLabel(p)+'</th>').join('')+'<th>'+costT('调用','Calls')+'</th><th>'+costT('费用（更多小数）','Cost (more decimals)')+'</th><th>'+costT('状态','Status')+'</th></tr>';
  if(bodyEl)bodyEl.innerHTML=slice.map(e=>{
    const color=e.hidden?'var(--faint)':modelColor(e.model.identity);
    const srcLabel=costSourceLabel(e.model.source);
    const catBadge=e.reference&&e.reference.fromCatalog&&(e.fullPriced||e.reference.catalog==='user_override')?pricingCatalogBadgeHtml(e.reference):'';
    const parts=COST_PARTS.map((p,c)=>'<td class="num">'+(e.partSums[c]>0n?costGroup(e.partSums[c]):'—')+'</td>').join('');
    return '<tr><td><span class="cost-table-model"><i class="cost-dot" style="background:'+color+'"></i><span class="cost-table-model-name">'+esc(e.model.model)+'</span><small class="cost-source-tag">'+esc(srcLabel)+'</small>'+catBadge+'</span></td><td>'+esc(srcLabel)+'</td>'+parts+'<td class="num">'+costGroup(e.calls)+'</td><td class="num">'+(e.fullPriced?esc(costMoneyText(e.costScaled,view.currency,true)):esc(costEntryStatus(e)))+'</td><td>'+esc(costEntryStatus(e))+'</td></tr>';
  }).join('');
  const costDetails=document.getElementById('cost-details');
  if(costDetails){const summary=costDetails.querySelector('summary');
    if(summary)summary.textContent=view.pendingCount>0?costT('费用明细表 · '+view.entries.length+' 行 · 待定价 '+view.pendingCount,'Cost detail table · '+view.entries.length+' rows · '+view.pendingCount+' pending'):costT('费用明细表 · '+view.entries.length+' 行','Cost detail table · '+view.entries.length+' rows');}
}
/* 费用 CSV：复用 costView 当前粒度/选区/模型筛选/币种/有效价；全部 entries 不限分页；固定英文机器字段；
   不含会话/标题/项目路径/备注；uncertain 不在 entries，由 summary 行汇总，不造完整总额 */
const COST_CSV_COLUMNS=['row_type','granularity','period','source','model','source_label','currency','status','input_tokens','output_tokens','cache_read_tokens','cache_write_tokens','thoughts_tokens','input_rate','output_rate','cache_read_rate','cache_write_rate','thoughts_rate','estimated_cost','total_calls','unknown_calls','unknown_tokens','invalid_rows','total_incomplete','full_estimate','priced_subtotal'];
function exportCostCSV(){
  const info=rangeInfo(),view=hasHiddenSources()?rawCostComputeView():costView(),gran=state.gran,period=state.focusPeriod||(info.since?info.since+'..'+info.until:'ALL');
  const rows=[COST_CSV_COLUMNS.slice()];
  const blanks=n=>Array(n).fill('');
  if(!view.supported){
    rows.push(['summary',gran,period,'','','','','unsupported',...blanks(18)]);
  }else{
    view.entries.forEach(e=>{
      const status=e.hidden?'hidden':e.fullPriced?(e.reference?'priced_reference':'priced_custom'):'pending';
      rows.push(['entry',gran,period,e.model.source,e.model.model,costSourceLabel(e.model.source),view.currency,status,
        ...e.partSums.map(v=>v.toString()),
        ...e.rateTexts.map(r=>String(r||'')),
        e.fullPriced?costExactMoney(e.costScaled):'',
        ...blanks(7)]);
    });
    rows.push(['summary',gran,period,'','','','',view.entries.length?'summary':'no_entries',
      ...blanks(11),
      view.totalCalls.toString(),view.unknownCalls.toString(),view.unknownTokens.toString(),String(view.invalidRows),String(view.totalIncomplete===true),String(view.fullEstimate===true),
      view.anyPriced?costExactMoney(view.subtotal):'']);
  }
  const csv=rows.map(r=>r.map(csvCell).join(',')).join('\n');
  downloadBlob('﻿'+csv,'text/csv;charset=utf-8','tokens-cost-'+gran+'.csv');
  toast(costT('费用 CSV 已生成（本地下载，未上传）。','Cost CSV generated (local download; nothing uploaded).'));
}
function costEditorModels(){
  const cost=DATA.cost;
  if(!cost||typeof cost!=='object'||cost.schema!==1||!Array.isArray(cost.models))return [];
  return cost.models.map((m,i)=>({m,i})).filter(({m})=>m&&typeof m==='object'&&typeof m.source==='string'&&typeof m.model==='string'&&typeof m.identity==='string');
}
function costEditorMatches(models){
  if(costShowMissingOnly)models=models.filter(({m})=>!m.hidden&&!costEditorRefFor(m));
  const query=costEditorQuery.trim().toLowerCase();
  return query?models.filter(({m})=>m.source.toLowerCase().includes(query)||m.model.toLowerCase().includes(query)):models;
}
function costShowEditorKey(key){
  let models=costEditorMatches(costEditorModels()),index=models.findIndex(({m})=>costModelKey(m)===key);
  if(index<0){
    models=costEditorModels();index=models.findIndex(({m})=>costModelKey(m)===key);
    if(index<0)return false;
    costEditorQuery='';costShowMissingOnly=false;
    pricingSyncToggleUi();
  }
  costState.editorPage=Math.floor(index/COST_EDITOR_PAGE_SIZE);
  renderCostEditorList();
  return true;
}
function costDraftHasRates(){
  if(!costDraft)return false;
  return Object.values(costDraft.prices).some(entry=>entry&&Array.isArray(entry.rates)&&entry.rates.some(r=>r!==''));
}
/* 恢复官方参考：仅 draft 为 USD 且 reference 开、模型非 hidden、命中参考、该 source/model 存在用户覆盖（全空/显式零/仅备注均算）时可见 */
function costDraftReferenceActive(){return !!costDraft&&costDraft.currency==='USD'&&costDraft.reference===true;}
function costEditorRefFor(m){
  return CostCore.effectivePrice(m,CostCore.defaultConfig(),DATA.pricing_catalog).reference;
}
function costRestoreAvailable(m,key){return costDraftReferenceActive()&&!m.hidden&&costEditorRefFor(m)&&Object.prototype.hasOwnProperty.call(costDraft.prices,key)?true:false;}
function costRowModelByKey(key){const hit=costEditorModels().find(({m})=>costModelKey(m)===key);return hit?hit.m:null;}
function costSelectorForKey(selector,key){return '#cost-editor-list '+selector+'[data-cost-key="'+(window.CSS&&CSS.escape?CSS.escape(key):key.replace(/"/g,'\\"'))+'"]';}
function costFocusRowRate(key){
  const input=document.querySelector(costSelectorForKey('input.cost-rate',key));
  if(input&&!input.disabled)input.focus();
}
function costUnmatchedHint(m){
  if(m.hidden)return '';
  let reason;
  if(m.model==='codex-unknown')reason=costT('日志缺少型号，无法核对单价','Missing model ID in the log');
  else if(['codex-auto-review','gpt-reserve'].includes(m.model))reason=costT('未确认底层型号，请先核对服务记录','Underlying model unconfirmed. Check service records.');
  else if(m.source==='antigravity'&&m.model==='gemini-4-hydrogen-tiered-high')reason=costT('未核实分档价格。可先填入 Hydrogen 参考价草稿，核对后再保存。','Tier price unverified. Review the suggested Hydrogen draft before saving.');
  else if(m.source==='antigravity'&&m.model==='gemini-4-neon-s')reason=costT('缺少一致的 Neon 编号证据，未自动采用基础价。','No consistent Neon selector evidence. No base rate applied.');
  else if(/[-:](free|trial)$/i.test(m.model))reason=costT('渠道价待核实，不能仅凭名称算作免费','Verify the provider offer. The name alone cannot confirm a zero rate.');
  else if(/-preview$/i.test(m.model))reason=costT('预览版需核对历史费率和上下文档位','Check historical preview rates and context tiers.');
  else if(m.source==='antigravity')reason=costT('未找到这个版本的精确价格，未沿用基础型号单价','No exact variant rate. Base model prices were not applied.');
  else reason=costT('未找到精确参考价，可按渠道账单填写','No exact reference price. Check your provider bill.');
  return '<div class="cost-ed-hint cost-ed-unmatched">'+esc(reason)+'</div>';
}
function renderCostEditorList(){
  if(!costDraft)return;
  const list=document.getElementById('cost-editor-list');if(!list)return;
  const allModels=costEditorModels(),models=costEditorMatches(allModels);
  const search=document.getElementById('cost-editor-search');
  if(search&&search.value!==costEditorQuery)search.value=costEditorQuery;
  document.getElementById('cost-editor-search-label').textContent=costT('搜索模型或来源','Search models or sources');
  document.getElementById('cost-editor-search-clear').textContent=costT('清除搜索','Clear search');
  document.getElementById('cost-editor-results').textContent=costT('匹配模型：','Matching models: ')+models.length+' / '+allModels.length;
  const pageCount=Math.max(1,Math.ceil(models.length/COST_EDITOR_PAGE_SIZE));
  costState.editorPage=Math.max(0,Math.min(costState.editorPage,pageCount-1));
  const slice=models.slice(costState.editorPage*COST_EDITOR_PAGE_SIZE,(costState.editorPage+1)*COST_EDITOR_PAGE_SIZE);
  list.innerHTML=slice.length?slice.map(({m})=>{
    const key=costModelKey(m);
    const entry=costDraft.prices[key]||{rates:['','','','',''],note:''};
    const reference=costEditorRefFor(m),effective=costEffectivePrice(m,costDraft,DATA.pricing_catalog);
    const hasCustom=Object.prototype.hasOwnProperty.call(costDraft.prices,key);
    const isCatalogRef=!!(reference&&reference.fromCatalog);
    const isOverrideRef=!!(reference&&reference.catalog==='user_override');
    const canRestore=costRestoreAvailable(m,key);
    const restoreBtn='<button type="button" class="ghostbtn cost-ed-restore-btn" data-cost-restore="'+esc(key)+'"'+(canRestore?'':' hidden')+'>'+esc(isOverrideRef?costT('恢复本地覆写','Restore local override'):(isCatalogRef?costT('恢复公开价目表','Restore catalog price'):costT('恢复官方参考','Restore official reference')))+'</button>';
    const suggestion=(!m.hidden&&!reference&&!hasCustom&&costDraft.currency==='USD')?CostCore.suggestReference(m.model,DATA.pricing_catalog,m.source):null;
    const suggestBtn=suggestion?'<button type="button" class="ghostbtn cost-ed-suggest-btn" data-cost-suggest="'+esc(key)+'" data-cost-suggest-target="'+esc(suggestion.target)+'">'+esc(costT('套用相似价 ('+suggestion.target+')','Apply similar ('+suggestion.target+')'))+'</button>':'';
    const restoreLabel=isOverrideRef?costT('确认恢复本地覆写','Confirm override restore'):(isCatalogRef?costT('确认恢复公开价目表','Confirm catalog restore'):costT('确认恢复官方参考','Confirm reference restore'));
    const restoreMessage=isOverrideRef?costT('恢复本地覆写价格？保存后将删除该模型的手填单价与备注。','Restore the local override price? Saving will remove the custom rates and note for this model only.'):(isCatalogRef?costT('恢复公开价目表价格？保存后将删除该模型的手填单价与备注。','Restore the catalog price? Saving will remove the custom rates and note for this model only.'):costT('确认恢复官方参考？将删除该模型的手填单价与备注（仅此条，其他模型不变）；保存后生效，取消无损。','Restore the official reference? Saving will remove the custom rates and note for this model only.'));
    const restoreConfirm=costPendingRestoreKey===key?'<div class="cost-confirm cost-ed-restore-confirm" role="group" aria-label="'+esc(restoreLabel)+'"><span>'+esc(restoreMessage)+'</span><div><button type="button" class="ghostbtn strong" data-cost-restore-ok="'+esc(key)+'">'+esc(costT('删除并恢复','Delete and restore'))+'</button> <button type="button" class="ghostbtn" data-cost-restore-cancel="'+esc(key)+'">'+esc(costT('取消','Cancel'))+'</button></div></div>':'';
    const isEstimateRef=!!(reference&&reference.estimate);
    const refKindLabel=isOverrideRef?costT('本地 CLI 覆写（USD／M）','Local CLI override (USD / M)'):(isCatalogRef?costT('只读公开价目表（USD／M）','Read-only public catalog (USD / M)'):(isEstimateRef?costT('关联型号估算（USD／M）','Related model estimate (USD / M)'):costT('只读官方参考（USD／M）','Read-only official reference (USD / M)')));
    const referenceHint=reference?'<div class="cost-ed-hint cost-ed-reference">'+esc(refKindLabel+' · '+costReferenceLabel(reference))+(isCatalogRef?' '+pricingCatalogBadgeHtml(reference):'')+'<br>'+esc(COST_PARTS.map((p,c)=>costPartLabel(p)+': '+(reference.rates[c]||costT('未公布','unpublished'))).join(' · '))+'<span class="cost-ed-reference-status">'+esc(effective.reference?costT('当前采用参考价','Reference active'):costT('当前不采用参考价（手填条目优先，或参考关闭／非USD）','Reference not active (custom entry takes priority, or disabled / non-USD)'))+'</span></div>':'';
    const disabled=m.hidden?' disabled':'';
    const hint=m.hidden?'<div class="cost-ed-hint">'+costT('匿名快照隐藏了原始模型名，不能定价；只能显示为待定价。','The anonymized snapshot hides the original model name; it can only stay pending, never priced.')+'</div>':'';
    const isFreeOverride=isOverrideRef&&reference.tier==='User override (free)';
    const inputs=COST_PARTS.map((p,c)=>{
      const value=entry.rates[c]||'',invalid=!costParseRate(value).ok;
      const placeholder=(isOverrideRef&&costDraftReferenceActive()&&reference.rates[c]!=='')?reference.rates[c]:costT('待定价','pending');
      return '<label class="cost-rate-cell"><span>'+costPartLabel(p)+'</span><input class="cost-rate'+(invalid?' invalid':'')+'" type="text" inputmode="decimal" autocomplete="off" data-cost-key="'+esc(key)+'" data-cost-part="'+c+'" aria-invalid="'+invalid+'" value="'+esc(value)+'" placeholder="'+esc(placeholder)+'"'+disabled+'></label>';
    }).join('');
    let cliActions='';
    if(pricingCanSyncOverrides()&&!m.hidden){
      const busy=pricingOverrideInFlight.size>0||pricingRefreshInFlight;
      const nonUsd=costDraft.currency!=='USD';
      const saveDisabled=(busy||nonUsd)?' disabled':'';
      const saveTitle=nonUsd?(' title="'+esc(costT('CLI 覆写仅支持 USD／百万 Token','CLI overrides store USD / 1M rates only'))+'"'):'';
      const freeDisabled=(busy||isFreeOverride)?' disabled':'';
      const freePressed=isFreeOverride?' aria-pressed="true"':' aria-pressed="false"';
      cliActions='<div class="cost-ed-cli-actions">'
        +'<button type="button" class="ghostbtn cost-ed-cli-btn" data-cost-cli-save="'+esc(key)+'"'+saveDisabled+saveTitle+'>'+esc(costT('同步到 CLI','Save to CLI'))+'</button>'
        +'<button type="button" class="ghostbtn cost-ed-cli-btn" data-cost-cli-free="'+esc(key)+'"'+freeDisabled+freePressed+'>'+esc(costT('设为免费','Mark $0 (Free)'))+'</button>'
        +(isOverrideRef?'<button type="button" class="ghostbtn cost-ed-cli-btn cost-ed-cli-remove-btn" data-cost-cli-remove="'+esc(key)+'"'+(busy?' disabled':'')+'>'+esc(costT('移除 CLI 覆写','Remove CLI override'))+'</button>':'')
        +'</div>';
    }
    return '<div class="cost-ed-row"><div class="cost-ed-name"><i class="cost-dot" style="background:'+(m.hidden?'var(--faint)':esc(modelColor(m.identity)))+'"></i><span class="cost-ed-model">'+esc(m.model)+'</span><span class="cost-ed-source">'+costT('日志来源','source')+' '+esc(m.source)+'</span>'+suggestBtn+restoreBtn+'</div>'+(!reference&&!hasCustom?costUnmatchedHint(m):'')+'<div class="cost-ed-inputs">'+inputs+'<label class="cost-rate-cell cost-note-cell"><span>'+costT('渠道备注','Channel note')+'</span><input class="cost-note" type="text" maxlength="120" autocomplete="off" data-cost-key="'+esc(key)+'" data-cost-note="1" value="'+esc(entry.note||'')+'" placeholder="'+costT('可选','optional')+'"></label></div>'+cliActions+hint+referenceHint+restoreConfirm+'</div>';
  }).join(''):'<div class="cost-empty-inline">'+(costEditorQuery.trim()?costT('没有匹配的模型；可清除搜索查看全部。','No matching models; clear search to show all.'):costT('没有可配置的模型。','No configurable models.'))+'</div>';
  renderCostPagerInto(document.getElementById('cost-editor-pager'),costState.editorPage,pageCount,step=>{costState.editorPage=Math.max(0,Math.min(costState.editorPage+step,pageCount-1));renderCostEditorList();},models.length);
}
function costReRenderAfterPricingChange(){
  costPriceRevision++;invalidateDerived();
  pricingSyncToggleUi();
  if(costDraft)renderCostEditorList();
  withRenderRangeScope(()=>{
    if(lazyState.cost){
      if(lazyState.cost.visible||lazyState.cost.rendered)renderLazy('cost',true);
      else lazyState.cost=Object.assign({},lazyState.cost,{dirty:true});
    }
    const dailyDetails=document.getElementById('daily-table-details');
    if(dailyDetails&&dailyDetails.open)renderDailyTableContent();
    else{
      const dailyBody=document.getElementById('daily-tbody');
      if(dailyBody&&dailyBody.childNodes&&dailyBody.childNodes.length)dailyBody.innerHTML='';
      dailyTableRenderKey=null;
    }
    renderBriefTipsNow();
    renderHud();
    if(typeof window.__bentoOnRender==='function')window.__bentoOnRender();
  });
}
async function costSubmitCliOverride(key,mode){
  if(!costDraft||!pricingCanSyncOverrides())return;
  if(pricingOverrideInFlight.size>0||pricingRefreshInFlight){
    toast(costT('正在同步改价，请稍后重试','Pricing update in progress, please try again later'));
    return;
  }

  const status=document.getElementById('cost-editor-status');
  const m=costRowModelByKey(key);
  if(!m||m.hidden)return;
  if(costPendingRestoreKey===key)costPendingRestoreKey=null;
  let reqBody=null;
  let thoughtsNote=false;
  if(mode==='free'){
    reqBody={action:'set',model:m.model,free:true};
    const rowInputs=document.querySelectorAll(costSelectorForKey('input.cost-rate',key));
    rowInputs.forEach(inp=>{if(!inp.disabled)inp.value='0';});
  }else if(mode==='save'){
    if(costDraft.currency!=='USD'){
      if(status)status.textContent=costT('本地 CLI 覆写仅支持 USD／百万 Token；请先切换到 USD。','Local CLI overrides store USD / 1M rates only; switch currency to USD first.');
      return;
    }
    const entry=costDraft.prices[key];
    const rates=entry&&Array.isArray(entry.rates)?entry.rates.map(v=>String(v||'').trim()):['','','','',''];
    if(!rates[0]||!rates[1]){
      if(status)status.textContent=costT('请先填写输入和输出单价（USD／百万 Token），或点击「设为免费」。','Enter both Input and Output rates (USD / 1M) before saving to CLI, or click Mark $0 (Free).');
      const targetPart=!rates[0]?'0':'1';
      document.querySelector(costSelectorForKey('input.cost-rate[data-cost-part="'+targetPart+'"]',key))?.focus();
      return;
    }
    for(let c=0;c<4;c++){
      if(!costParseRate(rates[c]).ok){
        if(status)status.textContent=pricingOverrideErrorText('invalid_rate');
        document.querySelector(costSelectorForKey('input.cost-rate[data-cost-part="'+c+'"]',key))?.focus();
        return;
      }
    }
    thoughtsNote=rates[4]!=='';
    reqBody={
      action:'set',
      model:m.model,
      input:rates[0],
      output:rates[1],
      cache_read:rates[2]===''?null:rates[2],
      cache_write:rates[3]===''?null:rates[3],
    };
  }else if(mode==='remove'){
    reqBody={action:'remove',model:m.model};
  }else{
    return;
  }
  pricingOverrideInFlight.add(key);
  pricingSyncToggleUi();
  if(costDraft)renderCostEditorList();
  try{
    const resp=await fetch('/api/pricing/overrides',{
      method:'POST',
      headers:{'X-Tokens-Request':'1','Content-Type':'application/json'},
      body:JSON.stringify(reqBody),
    });
    let payload=null;
    try{payload=await resp.json();}catch(e){payload=null;}
    if(!resp.ok||!payload||payload.ok!==true){
      const msg=pricingOverrideErrorText(payload&&payload.error);
      if(status)status.textContent=msg;
      toast(msg);
      return;
    }
    DATA.pricing_catalog=payload.catalog||null;
    if(mode==='free'||mode==='save'){
      if(costDraft&&costDraft.currency==='USD'&&costDraft.reference===true){
        delete costDraft.prices[key];
      }
      if(costPrices&&costPrices.currency==='USD'&&costPrices.reference===true&&Object.prototype.hasOwnProperty.call(costPrices.prices,key)){
        delete costPrices.prices[key];
        costPersistConfig();
      }
    }
    costReRenderAfterPricingChange();
    let okMsg='';
    if(mode==='free'){
      okMsg=costT('已将 '+m.model+' 设为免费（$0/1M）并同步到本地 CLI。','Marked '+m.model+' as free ($0/1M) and saved to local CLI.');
    }else if(mode==='save'){
      okMsg=costT('已将 '+m.model+' 的 USD/1M 单价同步到本地 CLI。','Saved '+m.model+' rates (USD/1M) to local CLI.');
      if(thoughtsNote)okMsg+=costT('（思考单价未写入 CLI 覆写）',' (thoughts rate not stored in CLI overrides)');
    }else{
      okMsg=costT('已移除 '+m.model+' 的本地 CLI 定价覆写。','Removed local CLI pricing override for '+m.model+'.');
    }
    if(costDraft&&costPrices&&(costPrices.currency!=='USD'||costPrices.reference!==true)){
      okMsg+=costT('（当前非 USD 或未启用参考价，暂不采用覆写）',' (override inactive while non-USD or references are off)');
    }
    if(status)status.textContent=okMsg;
    toast(okMsg);
  }catch(e){
    const msg=pricingOverrideErrorText('network_error');
    if(status)status.textContent=msg;
    toast(msg);
  }finally{
    pricingOverrideInFlight.delete(key);
    pricingSyncToggleUi();
    if(costDraft)renderCostEditorList();
  }
}
function openCostEditor(){
  costShowMissingOnly=false;
  const cost=DATA.cost;
  if(!cost||typeof cost!=='object'||cost.schema!==1)return;
  costDraft={currency:costPrices.currency,reference:costPrices.reference,prices:JSON.parse(JSON.stringify(costPrices.prices))};
  costPendingCurrency=null;costPendingFromReference=false;costPendingRestoreKey=null;costState.editorPage=0;costEditorQuery='';
  const select=document.getElementById('cost-currency');
  select.value=costDraft.currency;
  document.getElementById('cost-reference').checked=costDraft.reference&&costDraft.currency==='USD';
  document.getElementById('cost-currency-confirm').hidden=true;
  pricingSyncToggleUi();
  renderCostEditorList();
  const status=document.getElementById('cost-editor-status');
  if(status)status.textContent=costStorageNoticeText();
  openModal(document.getElementById('cost-modal'),select);
}
function closeCostEditor(){costShowMissingOnly=false;costDraft=null;costPendingCurrency=null;costPendingFromReference=false;costPendingRestoreKey=null;costEditorQuery='';closeModal(document.getElementById('cost-modal'));}
function costSaveDraft(){
  if(!costDraft)return;
  const status=document.getElementById('cost-editor-status');
  if(costPendingCurrency){
    if(status)status.textContent=costT('请先确认或取消币种切换，再保存。','Confirm or cancel the currency change before saving.');
    return;
  }
  if(costPendingRestoreKey){
    if(costShowEditorKey(costPendingRestoreKey)){
      const model=costRowModelByKey(costPendingRestoreKey);
      const pendingRef=model?costEditorRefFor(model):null;
      if(status)status.textContent=pendingRef?.catalog==='user_override'
        ?costT('请先确认或取消恢复本地覆写价格，再保存。','Confirm or cancel the local override restore before saving.')
        :(pendingRef?.fromCatalog
          ?costT('请先确认或取消恢复公开价目表价格，再保存。','Confirm or cancel the catalog price restore before saving.')
          :costT('请先确认或取消恢复官方参考，再保存。','Confirm or cancel the reference restore before saving.'));
      document.querySelector('#cost-editor-list button[data-cost-restore-cancel]')?.focus();
    }else if(status)status.textContent=costT('待确认的模型已不在当前模型列表中；请取消编辑后重新打开，不会丢弃已存配置。','The model awaiting confirmation is no longer in the current model list; cancel and reopen the editor. Saved settings are unchanged.');
    return;
  }
  const bad=[];
  Object.keys(costDraft.prices).forEach(key=>{costDraft.prices[key].rates.forEach((v,c)=>{if(!costParseRate(v).ok)bad.push([key,c]);});});
  if(bad.length){
    if(status)status.textContent=costT('存在非法价格：须为非负数字，最多 6 位小数，不超过 1000000000。请修正后再保存。','Invalid prices found: must be non-negative numbers with up to 6 decimals, capped at 1000000000. Fix them before saving.');
    const first=bad[0];
    if(costShowEditorKey(first[0])){
      const input=document.querySelector(costSelectorForKey('input.cost-rate[data-cost-part="'+first[1]+'"]',first[0]));
      if(input&&!input.disabled)input.focus();
      else if(status)status.textContent+=costT(' 当前模型不可编辑；请取消编辑后重新打开。',' This model cannot be edited; cancel and reopen the editor.');
    }else if(status)status.textContent+=costT(' 该价格已不在当前模型列表中；请取消编辑后重新打开，原配置保持不变。',' This price is no longer in the current model list; cancel and reopen the editor. Saved settings are unchanged.');
    return;
  }
  const prices={};
  Object.keys(costDraft.prices).forEach(key=>{const e=costDraft.prices[key];prices[key]={rates:e.rates.slice(),note:String(e.note||'').slice(0,120)};});
  costPrices={v:COST_VERSION,currency:costDraft.currency,reference:costDraft.reference===true&&costDraft.currency==='USD',prices};
  const saved=costPersistConfig();
  costPriceRevision++;invalidateDerived();
  closeCostEditor();
  withRenderRangeScope(()=>{
    if(lazyState.cost){
      if(lazyState.cost.visible||lazyState.cost.rendered)renderLazy('cost',true);
      else lazyState.cost=Object.assign({},lazyState.cost,{dirty:true});
    }
    const dailyDetails=document.getElementById('daily-table-details');
    if(dailyDetails&&dailyDetails.open)renderDailyTableContent();else{const dailyBody=document.getElementById('daily-tbody');if(dailyBody&&dailyBody.childNodes&&dailyBody.childNodes.length)dailyBody.innerHTML='';dailyTableRenderKey=null;}
    renderBriefTipsNow();
    renderHud();
    if(typeof window.__bentoOnRender==='function')window.__bentoOnRender();
  });
  toast(saved?costT('单价已保存并生效。','Prices saved and applied.'):costT('保存失败：浏览器存储不可用或已满，本次配置仅内存生效。','Save failed: browser storage unavailable or full; the config applies in-memory only.'));
}
(function(){
  const button=document.getElementById('cost-price-btn');
  if(button)button.addEventListener('click',openCostEditor);
  const csvBtn=document.getElementById('cost-csv-btn');
  if(csvBtn)csvBtn.addEventListener('click',exportCostCSV);
  const modal=document.getElementById('cost-modal');
  if(modal)modal.addEventListener('keydown',e=>trapModalFocus(e,modal));
  const x=document.getElementById('cost-x');
  if(x)x.addEventListener('click',closeCostEditor);
  const cancel=document.getElementById('cost-cancel');
  if(cancel)cancel.addEventListener('click',closeCostEditor);
  const save=document.getElementById('cost-save');
  if(save)save.addEventListener('click',costSaveDraft);
  const select=document.getElementById('cost-currency');
  const referenceToggle=document.getElementById('cost-reference');
  function syncCostControls(){
    if(!costDraft)return;
    select.value=costDraft.currency;
    referenceToggle.checked=costDraft.reference===true&&costDraft.currency==='USD';
  }
  function requestCostCurrency(next,fromReference){
    if(!costDraft)return;
    costPendingCurrency=null;costPendingFromReference=false;
    const hadPendingRestore=costPendingRestoreKey!==null;
    costPendingRestoreKey=null;
    document.getElementById('cost-currency-confirm').hidden=true;
    if(hadPendingRestore)renderCostEditorList();
    const needsClear=fromReference?Object.keys(costDraft.prices).length>0:costDraftHasRates();
    if(next!==costDraft.currency&&needsClear){
      costPendingCurrency=next;costPendingFromReference=fromReference;
      select.value=next;
      const confirm=document.getElementById('cost-currency-confirm');
      confirm.querySelector('span').textContent=fromReference?costT('开启官方参考将移除旧手填条目（含空覆盖及备注）并切换到 USD，不会自动换算。确定？','Enabling references removes old custom entries (including empty overrides and notes) and switches to USD without conversion. Continue?'):costT('切换币种会清空当前已填价格，不会自动换算。确定？','Switching currency clears the entered prices without auto conversion. Continue?');
      confirm.hidden=false;
      referenceToggle.checked=fromReference||costDraft.reference===true&&costDraft.currency==='USD';
      return;
    }
    costDraft.currency=next;
    costDraft.reference=next==='USD'&&(fromReference||costDraft.reference===true);
    syncCostControls();renderCostEditorList();
  }
  if(select)select.addEventListener('change',()=>requestCostCurrency(select.value,false));
  if(referenceToggle)referenceToggle.addEventListener('change',()=>{
    if(!costDraft)return;
    if(referenceToggle.checked)requestCostCurrency('USD',true);
    else{
      costDraft.reference=false;costPendingCurrency=null;costPendingFromReference=false;costPendingRestoreKey=null;
      document.getElementById('cost-currency-confirm').hidden=true;
      syncCostControls();renderCostEditorList();
    }
  });
  const ok=document.getElementById('cost-cur-ok');
  if(ok)ok.addEventListener('click',()=>{
    if(!costDraft||!costPendingCurrency)return;
    costDraft.currency=costPendingCurrency;
    costDraft.reference=costDraft.currency==='USD'&&(costPendingFromReference||costDraft.reference===true);
    costPendingRestoreKey=null;
    Object.keys(costDraft.prices).forEach(key=>{
      const entry=costDraft.prices[key];
      if(costPendingFromReference){delete costDraft.prices[key];return;}
      if(entry)entry.rates=['','','','',''];
    });
    costPendingCurrency=null;costPendingFromReference=false;
    document.getElementById('cost-currency-confirm').hidden=true;
    syncCostControls();
    renderCostEditorList();
    const status=document.getElementById('cost-editor-status');
    if(status)status.textContent=costT('已切换币种并清空表单价格（不自动换算）；保存后生效，取消则保持原配置。','Currency switched and form prices cleared (no auto conversion); saving applies it, cancelling keeps the old config.');
  });
  const cancelCur=document.getElementById('cost-cur-cancel');
  if(cancelCur)cancelCur.addEventListener('click',()=>{
    costPendingCurrency=null;costPendingFromReference=false;
    document.getElementById('cost-currency-confirm').hidden=true;
    syncCostControls();
  });
  const search=document.getElementById('cost-editor-search');
  if(search)search.addEventListener('input',()=>{
    costEditorQuery=search.value;costState.editorPage=0;renderCostEditorList();
  });
  document.getElementById('cost-editor-search-clear')?.addEventListener('click',()=>{
    costEditorQuery='';costState.editorPage=0;renderCostEditorList();search?.focus();
  });
  const list=document.getElementById('cost-editor-list');
  if(list)list.addEventListener('input',e=>{
    if(!costDraft)return;
    const input=e.target.closest('input[data-cost-key]');if(!input)return;
    const key=input.dataset.costKey;
    if(!costDraft.prices[key]){
      costDraft.prices[key]={rates:['','','','',''],note:''};
      // 新建覆盖后即时显示恢复按钮：只切 hidden，不重渲染、不失焦
      const restoreBtn=input.closest('.cost-ed-row').querySelector('button[data-cost-restore]');
      if(restoreBtn){const m=costRowModelByKey(key);restoreBtn.hidden=!(m&&costRestoreAvailable(m,key));}
    }
    const entry=costDraft.prices[key];
    const referenceStatus=input.closest('.cost-ed-row').querySelector('.cost-ed-reference-status');
    if(referenceStatus)referenceStatus.textContent=costT('当前不采用参考价（手填条目优先）','Reference not active (custom entry takes priority)');
    if(input.dataset.costNote){entry.note=input.value.slice(0,120);return;}
    const c=Number(input.dataset.costPart),value=input.value.trim();
    entry.rates[c]=value;
    const parsed=costParseRate(value);
    input.classList.toggle('invalid',!parsed.ok);
    input.setAttribute('aria-invalid',parsed.ok?'false':'true');
  });
  // 恢复官方参考：点击→行内 inline 确认（不叠加新 modal）；确认仅删该条 draft 覆盖，取消无损；期间保存受阻
  const popSync=document.getElementById('pop-pricing-sync');
  if(popSync)popSync.addEventListener('change',()=>{
    pricingSyncSetEnabled(popSync.checked);
    if(popSync.checked&&typeof window.__bentoOnRender==='function')window.__bentoOnRender();
  });
  const costSync=document.getElementById('cost-pricing-sync');
  if(costSync)costSync.addEventListener('change',()=>{
    pricingSyncSetEnabled(costSync.checked);
    if(costSync.checked&&typeof window.__bentoOnRender==='function')window.__bentoOnRender();
  });
  const pricingBar=document.getElementById('cost-pricing-bar');
  if(pricingBar)pricingBar.addEventListener('click',e=>{
    if(e.target.closest('#cost-pricing-missing')&&costDraft){
      costShowMissingOnly=!costShowMissingOnly;
      costEditorQuery='';costState.editorPage=0;
      renderCostEditorList();pricingSyncToggleUi();
      document.getElementById('cost-editor-search')?.focus();
      return;
    }
    const btn=e.target.closest('button[data-pricing-refresh]');
    if(btn&&!btn.disabled)pricingFetchCatalog({force:true});
  });
  pricingSyncToggleUi();
  if(list)list.addEventListener('click',e=>{
    if(!costDraft)return;
    const cliSaveBtn=e.target.closest('button[data-cost-cli-save]');
    if(cliSaveBtn&&!cliSaveBtn.disabled){costSubmitCliOverride(cliSaveBtn.dataset.costCliSave,'save');return;}
    const cliFreeBtn=e.target.closest('button[data-cost-cli-free]');
    if(cliFreeBtn&&!cliFreeBtn.disabled){costSubmitCliOverride(cliFreeBtn.dataset.costCliFree,'free');return;}
    const cliRemoveBtn=e.target.closest('button[data-cost-cli-remove]');
    if(cliRemoveBtn&&!cliRemoveBtn.disabled){costSubmitCliOverride(cliRemoveBtn.dataset.costCliRemove,'remove');return;}
    const suggestBtn=e.target.closest('button[data-cost-suggest]');
    if(suggestBtn){
      const key=suggestBtn.dataset.costSuggest;
      const m=costRowModelByKey(key);
      const suggestion=m&&costDraft.currency==='USD'?CostCore.suggestReference(m.model,DATA.pricing_catalog,m.source):null;
      if(suggestion){
        costDraft.prices[key]={rates:suggestion.rates.slice(),note:(costDraft.prices[key]&&costDraft.prices[key].note)||''};
        renderCostEditorList();
        costFocusRowRate(key);
        const status=document.getElementById('cost-editor-status');
        if(status)status.textContent=costT('已将相似模型 '+suggestion.target+' 的参考单价填入草稿；请核对后点击「保存并生效」。','Filled draft rates from similar model '+suggestion.target+'; review and click Save and apply.');
      }
      return;
    }
    const restoreBtn=e.target.closest('button[data-cost-restore]');
    if(restoreBtn&&!restoreBtn.hidden){
      const key=restoreBtn.dataset.costRestore;
      if(costPendingRestoreKey===key)return;
      costPendingRestoreKey=key;
      renderCostEditorList();
      const focusOk=document.querySelector('#cost-editor-list button[data-cost-restore-ok]');
      if(focusOk)focusOk.focus();
      return;
    }
    const okBtn=e.target.closest('button[data-cost-restore-ok]');
    if(okBtn){
      const key=okBtn.dataset.costRestoreOk;
      if(costPendingRestoreKey!==key)return;
      const model=costRowModelByKey(key);
      const pendingRef=model?costEditorRefFor(model):null;
      const fromOverride=pendingRef?.catalog==='user_override';
      const fromCatalog=pendingRef?.fromCatalog;
      delete costDraft.prices[key];
      costPendingRestoreKey=null;
      renderCostEditorList();
      costFocusRowRate(key);
      const status=document.getElementById('cost-editor-status');
      if(status)status.textContent=fromOverride
        ?costT('已恢复本地覆写价格，保存后生效。取消将保留原配置。','Local override restored. Save to apply or cancel to keep your previous settings.')
        :(fromCatalog
          ?costT('已恢复公开价目表价格，保存后生效。取消将保留原配置。','Catalog price restored. Save to apply or cancel to keep your previous settings.')
          :costT('已恢复官方参考：删除该条手填单价与备注（仅此条，其他模型不变）；保存后生效，取消则保持原配置。','Official reference restored: the custom rates and note for this model were deleted (this entry only; other models unchanged). Applies on save; cancelling keeps the old config.'));
      return;
    }
    const cancelBtn=e.target.closest('button[data-cost-restore-cancel]');
    if(cancelBtn){
      const key=cancelBtn.dataset.costRestoreCancel;
      if(costPendingRestoreKey!==key)return;
      costPendingRestoreKey=null;
      renderCostEditorList();
      const safe=window.CSS&&CSS.escape?CSS.escape(key):key.replace(/"/g,'\\"');
      const btn=document.querySelector('#cost-editor-list button[data-cost-restore="'+safe+'"]');
      if(btn&&!btn.hidden)btn.focus();else costFocusRowRate(key);
    }
  });
  // 语言切换后重渲染账本/编辑器，保证动态字符串即时双语
  new MutationObserver(()=>{
    pricingSyncToggleUi();
    if(lazyState.cost&&(lazyState.cost.rendered||lazyState.cost.visible))renderLazy('cost',true);
    if(costDraft)renderCostEditorList();
  }).observe(document.documentElement,{attributes:true,attributeFilter:['lang']});
})();

/* ---- 今日简报 Briefing: rule-based sentence, four metric cards, tips ----
   完全按规则生成，不调用任何大模型。口径与 outcomes 数据层 (#31) 一致：
   留存行 = 提交满 7 天后在当前 HEAD 仍然存活的行；返工税 = 已结算部分
   花费 × 回滚比例；金额 = 官方参考价估算（非实际扣费）。 */

const DIG_KEY='tk-dig-v1';
const DIG_KEEP=new Set(['section-brief','section-scope','section-overview','live-progress','signal-dock-root']);

function briefO(){return (DATA&&typeof DATA.outcomes==='object'&&DATA.outcomes)||null;}
function briefTotals(o){return (o&&typeof o.totals==='object'&&o.totals)||{};}
function briefToday(){const raw=(typeof DATA.calendar_day==='string'&&DATA.calendar_day)||String(DATA.generated||'');return raw.slice(0,10);}
function briefDayIso(day,offset){const d=new Date(day+'T00:00:00');d.setDate(d.getDate()+offset);return localISO(d);}
function briefRangeCost(days){
  // Returns {scaled (BigInt x1e12, for CostCore.moneyText), amount (number
  // for comparisons), anyPriced}.
  try{
    const view=CostCore.compute(DATA.cost,{days:new Set(days),models:new Set(DATA.models||[]),config:costPrices});
    const scaled=view.subtotal||0n;
    return {scaled,amount:Number(scaled)/1e12,anyPriced:view.pricedCount>0};
  }catch(e){return{scaled:0n,amount:0,anyPriced:false};}
}
function briefMoney(v){
  // Float USD from the outcomes payload; CostCore moneyText expects scaled.
  const n=Number(v)||0;
  return '$'+(n>=100?n.toFixed(0):n.toFixed(2));
}
function durText(min){
  const m=Math.max(0,Math.round(Number(min)||0));
  if(m<60)return m+(dashboardLanguage==='en'?' min':' 分钟');
  if(m<1440)return (m/60).toFixed(1).replace(/\.0$/,'')+(dashboardLanguage==='en'?' hours':' 小时');
  return (m/1440).toFixed(1).replace(/\.0$/,'')+(dashboardLanguage==='en'?' days':' 天');
}
function briefCacheHit(){
  const detail=focusDetail();
  const cr=Number(detail?detail.cache_read:selectedCacheRead())||0;
  const rows=scopedGranRows();
  const sum=rows.reduce((acc,row)=>acc+(row.total||0),0);
  const hit=sum?(cr/sum*100):0;
  return {hit,read:cr};
}
function briefWorstSource(){
  // cache_read share per source from the cost ledger's token buckets
  const per={};
  (DATA.cost&&DATA.cost.models||[]).forEach(model=>{});
  const entries=(costView()&&costView().entries)||[];
  entries.forEach(e=>{
    const src=e.model.source;
    if(!per[src])per[src]={read:0n,input:0n,tokens:0n};
    per[src].read+=e.partSums[2]||0n;
    per[src].input+=e.partSums[0]||0n;
    per[src].tokens+=e.tokens||0n;
  });
  let worst=null;
  Object.entries(per).forEach(([src,v])=>{
    if(v.tokens<=0n)return;
    const hit=Number(v.read)/Number(v.tokens);
    if(!worst||hit<worst.hit)worst={src,hit,input:Number(v.input)};
  });
  return worst;
}

function briefValueNote(en,o){
  const rows=(o&&Array.isArray(o.models)?o.models:[]).filter(row=>row&&!row.low_sample);
  if(rows.length<2)return '';
  const best=rows.slice().sort((a,b)=>Number(b.retained_per_dollar)-Number(a.retained_per_dollar)||Number(b.cost)-Number(a.cost))[0];
  if(!best||!(Number(best.retained_per_dollar)>0))return '';
  const per=Number(best.retained_per_dollar).toFixed(1);
  return en
    ?` Best value this week: ${best.model} (${per} retained lines per $1).`
    :` 本周最划算：${best.model}（每 $1 留存 ${per} 行）。`;
}

function briefSentence(en,o,tot,today){
  const todayDay=briefToday();
  const dayRow=(o.days||[]).find(row=>row.day===todayDay);
  const todayCommits=dayRow?dayRow.commits:0;
  const todayAdded=dayRow?dayRow.added:0;
  const spend=briefRangeCost([todayDay]);
  const spendText=costMoneyText(spend.scaled,'USD');
  const models=DATA.models||[];
  const dom=document.getElementById('k-dom');
  const domModel=dom?dom.textContent:'';
  const sessions=tot.sessions||0;
  if(!o||o.status==='unavailable'){
    return en
      ?`Today ${spendText} of token usage across ${sessions} session${sessions===1?'':'s'}${domModel?`, mostly ${domModel}`:''}. No git repository was detected, so what it bought is not measured.`
      :`今天 ${spendText} 的 token 用量来自 ${sessions} 个会话${domModel?`，主力模型 ${domModel}`:''}；未检测到 git 仓库，暂无投入产出。`;
  }
  const last7=[...Array(7)].map((_,i)=>briefDayIso(todayDay,-i));
  const settled7=[...Array(7)].map((_,i)=>briefDayIso(todayDay,-i-7)); // 7-14 days ago
  const commits7=(o.days||[]).filter(row=>last7.includes(row.day)).reduce((a,row)=>a+(row.commits||0),0);
  const added7=(o.days||[]).filter(row=>last7.includes(row.day)).reduce((a,row)=>a+(row.added||0),0);
  // Survival needs commits to be at least 7 days old; only the settled window
  // (7-14 days ago) can report a survival number.  Reporting 0 for the last
  // seven days would be true by definition and reads as "no output".
  const retainedSettled=(o.days||[]).filter(row=>settled7.includes(row.day)).reduce((a,row)=>a+(row.surviving||0),0);
  if(todayCommits>0){
    const best=(o.projects||[]).filter(p=>p.commits>0).sort((a,b)=>b.surviving-a.surviving)[0];
    const lost=(o.no_commit_sessions||[])[0];
    const parts=en
      ?[`Today ${spendText} of tokens bought ${todayCommits} commit${todayCommits===1?'':'s'} and ${todayAdded.toLocaleString('en-US')} added line${todayAdded===1?'':'s'}.`]
      :[`今天 ${spendText} 的 token 换来了 ${todayCommits} 个提交、${todayAdded.toLocaleString('en-US')} 行新增。`];
    if(best&&best.surviving>0)parts.push(en
      ?`Best value: ${best.project} kept ${best.surviving.toLocaleString('en-US')} surviving lines.`
      :`花得最值的是 ${best.project}，留存 ${best.surviving.toLocaleString('en-US')} 行。`);
    if(lost&&lost.cost>=1)parts.push(en
      ?`Worst: a ${durText(lost.duration_min)} session cost ${briefMoney(lost.cost)} and left no commit.`
      :`最亏的是一个跨度 ${durText(lost.duration_min)} 的会话，花了 ${briefMoney(lost.cost)}，没有留下提交。`);
    return parts.join(' ')+briefValueNote(en,o);
  }
  if(commits7>0){
    const settledNote=retainedSettled>0
      ?(en?` Commits from 7-14 days ago kept ${retainedSettled.toLocaleString('en-US')} surviving lines.`
           :` 7-14 天前的提交留存了 ${retainedSettled.toLocaleString('en-US')} 行。`)
      :'';
    return (en
      ?`Today ${spendText} of tokens has not turned into a commit yet; the last 7 days delivered ${commits7} commit${commits7===1?'':'s'} and ${added7.toLocaleString('en-US')} added line${added7===1?'':'s'} (survival is measured once a commit is 7 days old).${settledNote}`
      :`今天 ${spendText} 的 token 还没有换来提交；最近 7 天共 ${commits7} 个提交、新增 ${added7.toLocaleString('en-US')} 行（满 7 天后再计留存）。${settledNote}`)+briefValueNote(en,o);
  }
  const noCommit=tot.sessions_without_commits||0;
  return (en
    ?`Today ${spendText} of tokens has not turned into a commit yet; ${noCommit} session${noCommit===1?'':'s'} in this snapshot matched no commit.`
    :`今天 ${spendText} 的 token 还没有换来提交；本快照中 ${noCommit} 个会话未匹配到提交。`)+briefValueNote(en,o);
}

function briefTrendNote(en,o,tot,today){
  const todayDay=briefToday();
  const spend=briefRangeCost([todayDay]).amount;
  const last7=[...Array(7)].map((_,i)=>briefDayIso(todayDay,-i));
  const week=briefRangeCost(last7);
  if(week.amount>0&&spend>2*week.amount/7){
    const factor=(spend/(week.amount/7)).toFixed(1);
    return en?`Today's spend is ${factor}× the 7-day average.`:`今天花费已是 7 日均值的 ${factor} 倍。`;
  }
  const rows=scopedGranRows();
  const todayRow=rows.find(r=>r.period===todayDay);
  let peak=0;
  rows.forEach(r=>{if(r.period!==todayDay&&r.total>peak)peak=r.total;});
  if(todayRow&&peak>0&&todayRow.total>peak)
    return en?`Today's token usage set a new record for this report.`:`今日 token 用量创了本报告的新高。`;
  return null;
}

const BRIEF_REASON_TEXT={
  zh:{
    git_missing:'未检测到 git，投入产出未统计',
    repo_unavailable:'有仓库暂时无法读取，相关提交未计入',
    blame_timeout:'个别文件读取超时，留存行按可测部分统计',
    blame_skipped:'提交数超出本次统计预算，留存为部分值',
    blame_cache_reset:'留存缓存已重建',
    bad_session_ts:'有记录缺少可用时间戳',
    no_repo:'有会话不在 git 仓库内，未参与产出归因',
    binary_commit:'有二进制提交未计入行数',
    unestimated_cost:'有记录缺少官方参考价，金额为可估部分',
  },
  en:{
    git_missing:'git is not available; outcomes not measured',
    repo_unavailable:'some repositories were temporarily unreadable; their commits are excluded',
    blame_timeout:'some file reads timed out; surviving lines cover the measurable part only',
    blame_skipped:'commit budget reached; survival is partial',
    blame_cache_reset:'the survival cache was rebuilt',
    bad_session_ts:'some records lacked a usable timestamp',
    no_repo:'some sessions sit outside any git repository and did not join the attribution',
    binary_commit:'binary commits are excluded from line counts',
    unestimated_cost:'some records lack an official reference price; amounts cover the priced part',
  },
};

function briefStatusText(en,o){
  const reasons=(o&&o.reasons)||{};
  const lines=[];
  const order=['git_missing','repo_unavailable','blame_timeout','blame_skipped','no_repo','binary_commit','unestimated_cost','blame_cache_reset','bad_session_ts'];
  order.forEach(key=>{
    if(!reasons[key])return;
    const text=(BRIEF_REASON_TEXT[en?'en':'zh'][key]||key);
    lines.push(en?`${text} (${reasons[key]})`:`${text}（${reasons[key]}）`);
  });
  return lines;
}

function briefCard(value,label,sub,title,status){
  const cls=status==='down'?'is-down':status==='up'?'is-up':'';
  return `<div class="brief-card ${cls}" title="${esc(title)}"><div class=bc-value>${value}</div><div class=bc-label>${esc(label)}</div><div class=bc-sub>${esc(sub)}</div></div>`;
}

// Synthetic logs have no git history. Summarize the selected usage instead of
// presenting missing commit and subscription evidence as a return on spend.
function renderDemoBrief(en,line,kicker){
  const rows=selectedRows(), total=sumBy(rows,'total'), calls=sumBy(rows,'calls');
  const top=topModelOf(modelTotals(rows),true);
  const peak=rows.reduce((best,row)=>!best||row.total>best.total?row:best,null);
  const share=total&&top?Math.round(top[1]/total*100)+'%':'—';
  if(kicker)kicker.textContent=en?'SAMPLE DATA · CURRENT SELECTION':'合成数据 · 当前选择';
  line.textContent=total&&top
    ?(en?`${pretty(top[0])} accounts for ${share} of tokens. Change the date range or model to compare usage.`
        :`${pretty(top[0])} 占所选 Token 的 ${share}。切换日期范围或模型，看看用量如何变化。`)
    :(en?'No sample data in this selection. Try a wider range.':'所选范围内没有示例记录，请扩大日期范围。');
  document.getElementById('brief-cards').innerHTML=[
    briefCard(human(total),'Tokens',en?'Selected usage':'所选用量',fmt(total)),
    briefCard(fmt(calls),en?'Calls':'调用次数',en?'Recorded requests':'已记录的请求',fmt(calls)),
    briefCard(share,en?'Largest share':'最高占比',top?pretty(top[0]):'—',en?'Share of selected tokens':'占所选 Token 的比例'),
    briefCard(total?human(peak.total):'—',en?'Peak usage':'用量峰值',total?peak.period:'—',total?fmt(peak.total):'—')
  ].join('');
}

function renderBrief(){
  const line=document.getElementById('brief-line');
  if(!line)return;
  const en=dashboardLanguage==='en';
  const kicker=document.getElementById('brief-k');
  if(IS_DEMO){
    renderDemoBrief(en,line,kicker);
    renderBriefTips(en,{}, {},'unavailable');
    return;
  }
  if(kicker)kicker.textContent=en?'BRIEF · TODAY':'BRIEF · 今日简报';
  const o=briefO();
  const tot=briefTotals(o||{});
  line.textContent=briefSentence(en,o||{status:'unavailable'},tot,briefToday());
  const trend=briefTrendNote(en,o,tot,briefToday());
  if(trend)line.textContent+=' '+trend;
  // Status line: partial/unavailable explanations in plain words.
  const statusEl=document.getElementById('brief-status');
  const status=(o&&o.status)||'unavailable';
  const notes=briefStatusText(en,o);
  if(status==='partial'){
    statusEl.hidden=false;
    statusEl.className='brief-status is-partial';
    statusEl.textContent=(en?'Partial data · ':'数据不完整 · ')+notes.join(' · ');
  }else if(status==='unavailable'){
    statusEl.hidden=false;
    statusEl.className='brief-status is-unavailable';
    statusEl.textContent=en?'No git repository detected for this snapshot.':'本快照未检测到可用的 git 仓库。';
  }else{
    statusEl.hidden=true;
    statusEl.textContent='';
  }
  // ---- four metric cards ----
  const cards=[];
  const moneySub=()=>en?'official reference estimate, not actual charges':'官方参考价估算，非实际扣费';
  if(status==='unavailable'){
    cards.push(briefCard('—',en?'Retained lines per $1':'每 $1 留存行',
      en?'no git repository detected':'未检测到 git 仓库',
      en?'Surviving lines are the lines a commit added that still exist at HEAD after 7 days; without a repository this is not measurable.':'留存行 = 提交满 7 天后在当前 HEAD 仍存活的行（#31 口径）；没有仓库时无法度量。'));
  }else{
    const per=tot.retained_per_dollar||0;
    // The big number covers the whole snapshot.  The subtitle may only compare
    // settled windows: commits need to be 7 days old before survival exists.
    const settled7=[...Array(7)].map((_,i)=>briefDayIso(briefToday(),-i-7));
    const prev7=[...Array(7)].map((_,i)=>briefDayIso(briefToday(),-i-14));
    const costSettled=briefRangeCost(settled7).amount;
    const costPrev=briefRangeCost(prev7).amount;
    const surviveSettled=(o.days||[]).filter(row=>settled7.includes(row.day)).reduce((a,row)=>a+(row.surviving||0),0);
    const survivePrev=(o.days||[]).filter(row=>prev7.includes(row.day)).reduce((a,row)=>a+(row.surviving||0),0);
    const avgSettled=(costSettled>0)?surviveSettled/costSettled:null;
    const avgPrev=(costPrev>0)?survivePrev/costPrev:null;
    let sub='',cls='';
    if(avgSettled===null||(surviveSettled===0&&avgSettled===0))
      sub=en?'last 7 days still pending (under 7 days); no comparison yet':'近 7 天的提交还不满 7 天，暂不比较';
    else{
      sub=(en?'7-14 day avg ':'7-14 天均值 ')+per1Text(avgSettled);
      if(avgPrev!==null){
        if(avgSettled>avgPrev)sub+=en?' · rising':' · 上涨',cls='up';
        else if(avgSettled<avgPrev)sub+=en?' · falling':' · 回落',cls='down';
        else sub+=en?' · flat':' · 持平';
      }
    }
    cards.push(briefCard(per1Text(per),en?'Retained lines per $1 · all range':'每 $1 留存行 · 全部范围',sub,
      en?`Big number: surviving lines ÷ session spend over the whole snapshot range. Subtitle: the 7-14 day window (commits there are at least 7 days old, so survival is settled) and its change against the previous 7 days; it is not compared while the last 7 days are still pending. Settled-only variant: ${per1Text(tot.retained_per_dollar_settled||0)}. ${moneySub()}.`
         :`大字：全快照范围的留存行 ÷ 会话花费。副标题：7-14 天前的窗口（该窗口提交已满 7 天，留存已定案）及其相对再前 7 天的涨跌；最近 7 天提交未满 7 天时不做比较。仅满 7 天口径：${per1Text(tot.retained_per_dollar_settled||0)}。${moneySub()}。`,cls));
  }
  // Rework tax %
  if(status==='unavailable'){
    cards.push(briefCard('—',en?'Rework tax':'返工税',
      en?'no git repository detected':'未检测到 git 仓库',
      en?'Rework tax is the settled spend share weighted by rolled-back lines; without a repository it is not measurable.':'返工税 = 已结算部分花费 × 该会话提交的回滚行比例；没有仓库时无法度量。'));
  }else{
    const settled=tot.settled_cost||0;
    const tax=tot.rework_tax||0;
    const pct=settled>0?(tax/settled*100):null;
    cards.push(briefCard(pct===null?'—':pct.toFixed(1)+'%',en?'Rework tax':'返工税',
      pct===null?(en?'nothing settled yet (commits under 7 days)':'暂无满 7 天的提交')
        :`${briefMoney(tax)} ${en?'of settled spend':'/ 已结算花费'}`,
      en?`Rolled-back share of lines added by settled commits, weighted by that session's spend; settled means the commit is at least 7 days old. ${moneySub()}.`
         :`已满 7 天提交的新增行中被回滚的比例，按会话花费加权；"满 7 天"指提交距今至少 7 天。${moneySub()}。`));
  }
  // Subscription payback
  const monthDays=(en2=>{const out=[];const first=briefToday().slice(0,8)+'01';const base=new Date(first+'T00:00:00');const today=new Date(briefToday()+'T00:00:00');for(let d=new Date(base);d<=today;d.setDate(d.getDate()+1))out.push(localISO(d));return out;})(en);
  const monthView=briefRangeCost(monthDays);
  const monthText=costMoneyText(monthView.scaled,'USD');
  let subFee=null;
  try{subFee=Number(localStorage.getItem('tk-sub-v1'))||null;}catch(e){}
  if(subFee&&subFee>0&&monthView.amount>0){
    const mult=monthView.amount/subFee;
    cards.push(briefCard(mult.toFixed(1)+'×',en?'Subscription payback':'订阅回本',
      `${monthText} ${en?'this month · fee '+briefMoney(subFee):'本月 · 订阅费 '+briefMoney(subFee)}`,
      en?`Priced month-to-date amount ÷ your stored subscription fee. Reference estimate only; your plan's actual pricing may differ.`
         :`本月已定价金额 ÷ 你本地保存的订阅费。参考价估算；与套餐实际计费可能不同。`));
  }else{
    cards.push(briefCard(subFee&&subFee>0?(monthView.amount>0?'—':'—'):'',
      en?'Subscription payback':'订阅回本',
      en?'set your subscription fee':'设置订阅费',
      en?`Month-to-date priced amount ÷ subscription fee, both local. Click "set subscription fee" to store yours.`
         :`本月已定价金额 ÷ 订阅费，全部本地保存。点击"设置订阅费"保存你的月费。`,'action'));
  }
  // Cache hit with the weakest source
  const cache=briefCacheHit();
  const worst=briefWorstSource();
  cards.push(briefCard(Math.round(cache.hit)+'%',en?'Cache hit · Read':'缓存命中 · Read',
    worst?((en?'weakest source: ':'最差来源：')+costSourceLabel(worst.src))
      :(en?'cache-read share of current tokens':'缓存读占当前 Token 的比例'),
    en?`Cache-read tokens ÷ total tokens in the current view. Cache read measures tokens read from cache, not confirmed monetary savings (per the cost ledger's caliber note).`
       :`当前视图的缓存读 Token ÷ 总 Token。缓存读衡量命中量，不等于已确认的货币节省（与费用账本口径注一致）。`));
  document.getElementById('brief-cards').innerHTML=cards.join('');
  briefWireActions(status);
  // ---- tips (at most 3, ordered by the estimated saving) ----
  renderBriefTips(en,o,tot,status);
}

function per1Text(v){return (Math.round(v*100)/100).toString();}

function briefWireActions(status){
  const box=document.getElementById('brief-cards');
  const action=box.querySelector('.brief-card.action');
  if(!action)return;
  action.addEventListener('click',()=>{
    let fee=null;
    try{
      const raw=window.prompt(dashboardLanguage==='en'?'Your monthly subscription fee in USD (stored locally only):':'你的每月订阅费（美元，仅保存在本地）：','20');
      if(raw===null)return;
      fee=Number(raw);
    }catch(e){return;}
    if(!Number.isFinite(fee)||fee<=0){toast(dashboardLanguage==='en'?'Please enter a positive number.':'请输入正数。');return;}
    try{localStorage.setItem('tk-sub-v1',String(fee));}catch(e){}
    renderBrief();
  });
}

function renderBriefTips(en,o,tot,status){
  const box=document.getElementById('brief-tips');
  if(!box)return;
  const tips=[];
  if(status!=='unavailable'){
    const lost=(o.no_commit_sessions||[]).find(row=>(row.cost||0)>=1);
    if(lost){
      tips.push({amount:null,text:en
        ?`A session spanning ${durText(lost.duration_min)} spent ${briefMoney(lost.cost)} in a git repository but matched no commit.`
        :`一个 ${durText(lost.duration_min)} 的会话花了 ${briefMoney(lost.cost)}，在 git 仓库内但没有匹配到提交。`});
    }
    const worst=briefWorstSource();
    if(worst&&worst.hit<0.25&&worst.input>0){
      const view=costView();
      // partSums are BigInt: compare explicitly, sort callbacks need Number.
      const main=(view&&view.entries||[]).slice().sort((a,b)=>a.partSums[0]>b.partSums[0]?-1:a.partSums[0]<b.partSums[0]?1:0)[0];
      // entry.rates are BigInt x1e6 (USD per million tokens).
      const rate=main&&main.rates?main.rates[0]:null;
      const perMillion=(rate===null||rate===undefined)?null:Number(rate)/1e6;
      const save=perMillion===null?null:Number(0.25*worst.input*perMillion/1e6);
      if(save!==null&&save>=0.5){
        tips.push({amount:save,text:en
          ?`${costSourceLabel(worst.src)} reads only ${(worst.hit*100).toFixed(0)}% from cache; lifting the hit rate could save about ${briefMoney(save)} of reference-priced input.`
          :`${costSourceLabel(worst.src)} 的缓存命中率仅 ${(worst.hit*100).toFixed(0)}%；把命中率提起来，参考价口径下约可省 ${briefMoney(save)} 的输入。`});
      }else{
        tips.push({amount:null,text:en
          ?`${costSourceLabel(worst.src)} reads only ${(worst.hit*100).toFixed(0)}% from cache; a long shared context would benefit from caching.`
          :`${costSourceLabel(worst.src)} 的缓存命中率仅 ${(worst.hit*100).toFixed(0)}%；长共享上下文场景值得开启缓存。`});
      }
    }
    const cache=briefCacheHit();
    const rows=scopedGranRows();
    const inputSum=rows.reduce((acc,row)=>acc+Math.max(0,(row.total||0)),0);
    if(cache.read>0&&cache.hit<35){
      tips.push({amount:null,text:en
        ?`Cache-read share is ${Math.round(cache.hit)}% of tokens in this view; sessions that repeatedly re-read large contexts inflate it in the other direction — worth a look.`
        :`当前视图缓存读占比 ${Math.round(cache.hit)}%；重复读入大上下文的会话会拉高输入消耗——建议关注。`});
    }
  }
  tips.sort((a,b)=>Number(b.amount||0)-Number(a.amount||0));
  const quotaTip=briefQuotaTip(en);
  if(quotaTip)tips.unshift({amount:null,text:quotaTip});
  const taskTip=briefTaskTip(en);
  if(taskTip)tips.unshift({amount:null,text:taskTip});
  const creditTips=typeof briefCreditTips==='function'?briefCreditTips(en):[];
  for(let i=creditTips.length-1;i>=0;i--)tips.unshift(creditTips[i]);
  const top=tips.slice(0,Math.max(3,creditTips.length));
  box.hidden=!top.length;
  box.innerHTML=top.map(tip=>`<div class="brief-tip"${tip.creditId?' data-credit-tip="'+esc(tip.creditId)+'"':''}><b class=tip-tag>${tip.amount!==null?(en?'can save ≈ ':'可省约 ')+briefMoney(tip.amount):(en?'watch':'关注')}</b>${esc(tip.text)}</div>`).join('');
}

function renderBriefTipsNow(){renderBriefTips(dashboardLanguage==='en',briefO(),briefTotals(briefO()||{}),(briefO()||{}).status);}

/* ---- 深挖区折叠 Dig collapse ---- */
function digSections(){
  return [...document.querySelectorAll('section.card[id]')]
    .filter(sec=>!DIG_KEEP.has(sec.id));
}
function digRead(){try{return JSON.parse(localStorage.getItem(DIG_KEY)||'{}')||{};}catch(e){return{};}}
function digWrite(store){try{localStorage.setItem(DIG_KEY,JSON.stringify(store));}catch(e){}}
function setDeepAnalysisOpen(open,focusBack=false){
  const deep=document.getElementById('deep-analysis-view');
  const bento=document.getElementById('bento-view');
  if(!deep||!bento)return;
  const wasOpen=document.body.classList.contains('deep-mode');
  document.body.classList.toggle('deep-mode',!!open);
  deep.hidden=!open;
  bento.hidden=!!open;
  try{sessionStorage.setItem('tk-dig-v1',open?'1':'0');}catch(e){}
  if(open&&!wasOpen){
    try{renderInsights(true);}catch(e){}
    if(typeof placeHud==='function')placeHud();
    digSections().forEach(sec=>{
      if(!sec.classList.contains('dig-collapsed')){
        const name=sec.dataset&&sec.dataset.lazy;
        if(name){lazyState[name]=Object.assign({},lazyState[name],{visible:true});if(lazyState[name].dirty||!lazyState[name].rendered)renderLazy(name,true);}
      }
    });
  }else if(!open&&wasOpen){
    if(typeof window.__bentoOnRender==='function')window.__bentoOnRender();
    if(focusBack)document.getElementById('open-deep-analysis-btn')?.focus();
  }
}
function digApply(id,collapsed){
  const sec=document.getElementById(id);if(!sec)return;
  sec.classList.toggle('dig-collapsed',collapsed);
  const btn=sec.querySelector('.dig-h2 > .dig-toggle');
  const h2=sec.querySelector('.dig-h2');
  if(btn){
    btn.setAttribute('aria-expanded',collapsed?'false':'true');
    const chev=btn.querySelector('.dig-chev');
    if(chev)chev.textContent=collapsed?'▸':'▾';
  }else if(h2){
    h2.setAttribute('aria-expanded',collapsed?'false':'true');
    const chev=h2.querySelector('.dig-chev');
    if(chev)chev.textContent=collapsed?'▸':'▾';
  }
}
function digRefreshSized(section){
  if(!section)return;
  const sized=['section-overview','section-daily-models','section-rhythm'];
  if(!sized.includes(section.id))return;
  try{if(typeof renderInsights==='function')renderInsights(true);}catch(e){}
}
function digOpen(id){
  setDeepAnalysisOpen(true);
  const sec=document.getElementById(id);
  if(sec&&sec.classList.contains('dig-collapsed')){
    const store=digRead();store[id]='open';digWrite(store);
    digApply(id,false);
  }
  if(sec){
    const name=sec.dataset&&sec.dataset.lazy;
    if(name){lazyState[name]=Object.assign({},lazyState[name],{visible:true});if(lazyState[name].dirty||!lazyState[name].rendered)renderLazy(name,true);}
    digRefreshSized(sec);
  }
}
function digToggle(id){
  const sec=document.getElementById(id);if(!sec)return;
  const collapsed=!sec.classList.contains('dig-collapsed');
  const store=digRead();store[id]=collapsed?'closed':'open';digWrite(store);
  digApply(id,collapsed);
  if(!collapsed){
    const name=sec.dataset&&sec.dataset.lazy;
    if(name){lazyState[name]=Object.assign({},lazyState[name],{visible:true});if(lazyState[name].dirty||!lazyState[name].rendered)renderLazy(name,true);}
    digRefreshSized(sec);
  }
}
function setDigAll(open){
  if(open)setDeepAnalysisOpen(true);
  const store=digRead();
  digSections().forEach(sec=>{
    store[sec.id]=open?'open':'closed';
    digApply(sec.id,!open);
    if(open){
      const name=sec.dataset&&sec.dataset.lazy;
      if(name&&(name==='badges'||name==='cost'||lazyState[name]?.visible)){
        lazyState[name]=Object.assign({},lazyState[name],{visible:true});
        if(lazyState[name].dirty||!lazyState[name].rendered)renderLazy(name,true);
      }
      digRefreshSized(sec);
    }
  });
  digWrite(store);
}
function initDigCollapse(){
  digSections().forEach(sec=>{
    sec.classList.add('dig');
    const head=sec.firstElementChild;
    if(!head)return;
    head.classList.add('dig-head-row');
    const h2=head.tagName==='H2'?head:head.querySelector('h2');
    if(!h2)return;
    h2.classList.add('dig-h2');
    h2.removeAttribute('role');
    h2.removeAttribute('tabindex');
    if(!h2.querySelector(':scope > .dig-toggle')){
      const btn=document.createElement('button');
      btn.type='button';
      btn.className='dig-toggle';
      const chev=document.createElement('span');
      chev.className='dig-chev';chev.setAttribute('aria-hidden','true');
      const label=document.createElement('span');
      label.className='dig-label';
      if(h2.hasAttribute('data-i18n-key')){
        label.setAttribute('data-i18n-key',h2.getAttribute('data-i18n-key'));
        h2.removeAttribute('data-i18n-key');
      }
      while(h2.firstChild){label.appendChild(h2.firstChild);}
      btn.appendChild(chev);
      btn.appendChild(label);
      h2.appendChild(btn);
      btn.addEventListener('click',()=>digToggle(sec.id));
    }
    const store=digRead();
    digApply(sec.id,store[sec.id]!=='open'); // default: collapsed
  });
}
function renderDigToggles(){ /* chevrons are glyphs; language refresh needs nothing */ }

initDigCollapse();

/* URL 可恢复当前视图；旧版 #day/#week/#month 仍兼容 */
document.getElementById('lang-btn').addEventListener('click',toggleLanguage);
applyLanguage(dashboardLanguage,false);
bindSignalLens();
applyMods();
renderSourceToggles();
initLazyRendering();
if(livePrepare){themeVisualsReady=true;applyLiveShell(true);}else{restoringView=true;restoreViewFromURL();let _deepSess=false;try{_deepSess=sessionStorage.getItem('tk-dig-v1')==='1';}catch(e){}if(_deepSess||/^#(section-|ach=)/.test(location.hash||''))setDeepAnalysisOpen(true);invalidateDerived();renderFilters();renderCaliberNotes();render();syncAuxViewFromState();themeVisualsReady=true;restoringView=false;syncViewURL();}
initLiveDashboard();
