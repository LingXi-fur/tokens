/* ---- 共享费用纯核心 Shared CostCore ----
   Dashboard 费用数学的唯一纯核心，由 dashboard.js 薄包装调用。
   classic script IIFE，先于使用方加载，只暴露 globalThis.CostCore。
   纯核心边界：不读 DATA/state/localStorage/DOM/i18n，不做日期范围展开；
   compute() 只接收账本 cost、日期集合 days、模型 identity 集合 models 与
   已净化的价格 config。所有公式与 dashboard.js 抽取前逐字一致：
   BigInt×10^6 单价、金额分母 10^12、安全整数行、拆分累计、uncertain 整行
   不计价、hidden 不猜价、用户 entry 整条优先、未知 schema 不支持、
   total_incomplete 合同、half-up 舍入。 */
(function(global){
'use strict';
const COST_PARTS=['input','output','cache_read','cache_write','thoughts'];
const COST_SAFE_MAX=9007199254740991; // 2^53-1，单行 parts/total/calls 必须是 JS 安全整数；多行总和用 BigInt 精确累加
const COST_VERSION=1,COST_MAX_ENTRIES=4000;
/* 官方公开参考价（USD／百万 Token；各 vendor 与条目以自身 date 为准）：只读叠加层，非渠道实际扣费。
   key=精确模型名整串匹配；rates 顺序同 COST_PARTS；''=官网未公布不得填 0；
   tier/limit 仅溯源展示。缓存写入按各条目的档位，Anthropic 取 5 分钟档。
   页面不主动请求 vendor URL。 */
const COST_REFERENCE={
  date:'2026-11-19',currency:'USD',
  vendors:{
    anthropic:{label:'Anthropic',date:'2026-12-11',url:'https://platform.claude.com/docs/en/about-claude/pricing'},
    openai:{label:'OpenAI',date:'2026-12-11',url:'https://developers.openai.com/api/docs/pricing'},
    google:{label:'Google',date:'2026-12-11',url:'https://aistudio.google.com/docs/pricing'},
    deepseek:{label:'DeepSeek',date:'2026-11-06',url:'https://api-docs.deepseek.com/quick_start/pricing'},
    zai:{label:'Z.ai',date:'2026-11-19',url:'https://docs.z.ai/guides/overview/pricing'},
    moonshot:{label:'Moonshot AI',date:'2026-11-06',url:'https://platform.kimi.ai/docs/pricing'},
    stepfun:{label:'StepFun',date:'2026-12-15',url:'https://platform.stepfun.ai/docs/en/guides/pricing/details'}
  },
  prices:{
    // https://developers.openai.com/api/docs/models/gpt-6.3-astra
    'gpt-6.3-astra':{vendor:'openai',date:'2026-12-25',rates:['8','40','0.40','10',''],tier:'Standard 短上下文档 ≤272K，缓存写入取 30 分钟档'},
    'gpt-6.1-sol':{vendor:'openai',rates:['2','10','0.10','2.50',''],tier:'Standard 短上下文档 ≤272K'},
    'gpt-6.2-sol':{vendor:'openai',date:'2026-11-18',rates:['2','10','0.10','2.50',''],tier:'Standard 短上下文档 ≤272K'},
    'gpt-6.1-terra':{vendor:'openai',date:'2026-11-06',rates:['1','5','0.05','1.25',''],tier:'Standard 短上下文档 ≤272K'},
    'gpt-6-sol':{vendor:'openai',rates:['2','10','0.20','2.50',''],tier:'Standard 短上下文档 ≤272K'},
    'gpt-6-astra':{vendor:'openai',date:'2026-11-06',rates:['10','50','1.00','12.50',''],tier:'Standard 短上下文档 ≤272K'},
    // https://developers.openai.com/api/docs/models/gpt-5.4
    'gpt-5.4':{vendor:'openai',date:'2026-12-24',rates:['2.50','15','0.25','',''],tier:'Standard 短上下文档 ≤272K'},
    'gpt-5.5':{vendor:'openai',date:'2026-12-11',rates:['5','30','0.50','',''],tier:'Standard 短上下文档 ≤272K'},
    'gpt-5.6-sol':{vendor:'openai',date:'2026-12-11',rates:['5','30','0.50','6.25',''],tier:'Standard 短上下文档 ≤272K'},
    'gpt-5.6-luna':{vendor:'openai',rates:['0.20','1.20','0.02','0.25',''],tier:'Standard 短上下文档 ≤272K'},
    'gpt-5.6-terra':{vendor:'openai',rates:['2','12','0.20','2.50',''],tier:'Standard 短上下文档 ≤272K'},
    // https://developers.openai.com/api/docs/guides/reasoning — apply the
    // output rate to separate reasoning only. Codex already includes it in output.
    'gpt-6-luna':{vendor:'openai',date:'2026-12-24',rates:['0.10','0.50','0.01','0.125','0.50'],tier:'Standard 短上下文档 ≤272K，单列推理按输出价计费'},
    'gpt-5.3-codex':{vendor:'openai',date:'2026-11-15',rates:['1.75','14','0.175','',''],tier:'Standard；官网未单列缓存写'},
    /* Google Gemini：2026-11-19 对照 ai.google.dev/gemini-api/docs/pricing 的 Standard 付费档；
       官网“输出价含思考 token”，故 thoughts=输出价；缓存写官网只列按小时计的存储价，无法折成每百万 token，留空。
       官网未列出的精确名（gemini-3-pro-preview、gemini-3.8-flash-n、gemini-4-argon-trial 等）不入表、不猜价。
       2026-11-25 复核：官网列出 gemini-4-argon / gemini-3.8-flash 基础名，但没有 -trial / -n 变体。
       2026-11-30 复核 gemini-4-hydrogen-tiered-high（Antigravity 11-26 起出现）：价格页（现为 aistudio.google.com/docs/pricing）
       只列 gemini-4-hydrogen，Standard 档不分上下文长度，全文没有 tiered；Antigravity Agent 文档也没有该变体或思考档位说明，
       只写明按底层 Gemini 模型的标准价计费。后缀含义没有官方依据，不入表、不做别名。
       2026-12-09 复核 gemini-4-argon-trial / gemini-4-hydrogen-tiered-high / gemini-3.8-flash-n：
       复查 aistudio.google.com/docs（pricing/models/changelog/deprecations）及 antigravity.google/docs（models/enterprise/plans/changelog/blog），
       三者仍无官方单独定价、同价别名或免费试用依据，继续保持待定价。
       2026-12-11 复核：对照 aistudio.google.com/docs（pricing/models/changelog/deprecations/antigravity-agent）
       与 antigravity.google/docs（models/plans/pay-as-you-go/sdk/models/enterprise/changelog）：
       gemini-4-neon / gemini-4-hydrogen / gemini-3-flash-preview 五项单价不变；
       gemini-2.5-flash 已于 2026-12-01 起自动路由至 gemini-3.5-flash-lite，五项文本档单价不变（音频输入同步降至 $0.30）；
       gemini-2.5-pro 已于 2026-12-01 起自动路由并按 gemini-3.8-flash 计价（官网 deprecations 页）；
       表内单价只有一档且不分日期，本机该模型的记录全部早于 2026-12-01，故保留路由前的原价（主会话合并时决定）；
       gemini-4-hydrogen-tiered-high / gemini-4-argon-trial / gemini-3.8-flash-n / gemini-3-pro-preview 仍未列出。 */
    // https://aistudio.google.com/docs/models/gemini-4-carbon
    'gemini-4-carbon':{vendor:'google',date:'2026-12-25',rates:['4','20','0.20','','20'],tier:'Standard Paid，输出价含思考 Token，仅支持隐式缓存'},
    'gemini-4-neon':{vendor:'google',date:'2026-11-19',rates:['3','15','0.15','','15'],tier:'Standard Paid；1M 统一上下文不分档；输出价含思考 token；仅隐式缓存（不支持显式缓存）'},
    'gemini-4-hydrogen':{vendor:'google',date:'2026-11-19',rates:['1.50','7.50','0.075','','7.50'],tier:'Standard Paid；1M 统一上下文不分档；输出价含思考 token；仅隐式缓存（不支持显式缓存）'},
    'gemini-2.5-pro':{vendor:'google',date:'2026-11-19',rates:['1.25','10','0.125','','10'],tier:'Standard Paid ≤200K 上下文档（>200K 为输入 $2.50／输出 $15／缓存读 $0.25）；输出价含思考 token；缓存存储 $4.50/百万 token/小时未计；官网标注已弃用，2026-12-01 起改按 gemini-3.8-flash 计价'},
    'gemini-2.5-flash':{vendor:'google',date:'2026-11-19',rates:['0.30','2.50','0.03','','2.50'],tier:'Standard Paid 文本/图像/视频档（音频输入 $1.00）；输出价含思考 token；缓存存储 $1.00/百万 token/小时未计；官网标注已弃用，2026-12-01 起改按 gemini-3.5-flash-lite 计价'},
    'gemini-3-flash-preview':{vendor:'google',date:'2026-11-19',rates:['0.50','3','0.05','','3'],tier:'Standard Paid 文本/图像/视频档（Legacy preview；音频输入 $1.00）；输出价含思考 token；缓存存储 $1.00/百万 token/小时未计'},
    'deepseek-flash':{vendor:'deepseek',date:'2026-11-18',rates:['0.30','1.20','0.006','','1.20'],tier:'峰时基准（off-peak 五折）；官网按输入、输出 token 总量计费，思考内容按输出计'},
    'deepseek-v4-flash':{vendor:'deepseek',date:'2026-11-18',rates:['0.30','1.20','0.006','','1.20'],tier:'峰时基准（off-peak 五折；官网注明由 V4.1-Flash 按同价服务）；官网按输入、输出 token 总量计费，思考内容按输出计'},
    'deepseek-v4-pro':{vendor:'deepseek',date:'2026-11-18',rates:['1.32','3.96','0.044','','3.96'],tier:'峰时基准（off-peak 五折）；官网按输入、输出 token 总量计费，思考内容按输出计'},
    'deepseek-v4.1-flash':{vendor:'deepseek',date:'2026-11-18',rates:['0.30','1.20','0.006','','1.20'],tier:'峰时基准（即 deepseek-flash，DeepSeek-V4.1-Flash-1017；off-peak 五折）；官网按输入、输出 token 总量计费，思考内容按输出计'},
    /* Z.ai GLM：2026-11-19（glm-5.4 于 2026-12-02 核对）对照 docs.z.ai/guides/overview/pricing（USD／百万 token）。
       思考分量=输出价的依据：价目表无单独思考价，官方 Deep Thinking 文档
       （docs.z.ai/guides/capabilities/thinking.md）的响应示例把 reasoning_content
       计入 completion_tokens，usage 无单独思考字段，故按输出价计。 */
    'glm-5.4':{vendor:'zai',date:'2026-12-02',rates:['1.40','4.40','0.26','0','4.40'],tier:'Z.ai 国际美元价，非国内智谱同价；缓存写入记 0：缓存存储限时免费；官网价目表只列输出价，思考内容计入 completion_tokens，按输出价计'},
    'glm-5.3':{vendor:'zai',date:'2026-11-19',rates:['1.40','4.40','0.26','0','4.40'],tier:'Z.ai 国际美元价，非国内智谱同价；缓存写入记 0：缓存存储限时免费；官网价目表只列输出价，思考内容计入 completion_tokens，按输出价计'},
    'glm-5.3-flash':{vendor:'zai',date:'2026-11-19',rates:['0.15','0.50','0.03','0','0.50'],tier:'Z.ai 国际美元价，非国内智谱同价；缓存写入记 0：缓存存储限时免费；官网价目表只列输出价，思考内容计入 completion_tokens，按输出价计'},
    'glm-5.3-flashx':{vendor:'zai',date:'2026-11-19',rates:['0.37','1.25','0.075','0','1.25'],tier:'Z.ai 国际美元价，非国内智谱同价；缓存写入记 0：缓存存储限时免费；官网价目表只列输出价，思考内容计入 completion_tokens，按输出价计'},
    'glm-5.2':{vendor:'zai',date:'2026-11-19',rates:['1.40','4.40','0.26','0','4.40'],tier:'Z.ai 国际美元价，非国内智谱同价；缓存写入记 0：缓存存储限时免费；官网价目表只列输出价，思考内容计入 completion_tokens，按输出价计'},
    'glm-5.1':{vendor:'zai',date:'2026-11-19',rates:['1.40','4.40','0.26','0','4.40'],tier:'Z.ai 国际美元价，非国内智谱同价；缓存写入记 0：缓存存储限时免费；官网价目表只列输出价，思考内容计入 completion_tokens，按输出价计'},
    'glm-5':{vendor:'zai',date:'2026-11-19',rates:['1','3.20','0.20','0','3.20'],tier:'Z.ai 国际美元价，非国内智谱同价；缓存写入记 0：缓存存储限时免费；官网价目表只列输出价，思考内容计入 completion_tokens，按输出价计'},
    /* 直写 provider 前缀的记录（非 CCR hex 别名，如 zhipu/glm-5.3-flash）：同后端同价，精确名单独入表。 */
    'zhipu/glm-5.4':{vendor:'zai',date:'2026-12-02',rates:['1.40','4.40','0.26','0','4.40'],tier:'Z.ai 国际美元价，非国内智谱同价；缓存写入记 0：缓存存储限时免费；官网价目表只列输出价，思考内容计入 completion_tokens，按输出价计'},
    'zhipu/glm-5.3':{vendor:'zai',date:'2026-11-19',rates:['1.40','4.40','0.26','0','4.40'],tier:'Z.ai 国际美元价，非国内智谱同价；缓存写入记 0：缓存存储限时免费；官网价目表只列输出价，思考内容计入 completion_tokens，按输出价计'},
    'zhipu/glm-5.3-flash':{vendor:'zai',date:'2026-11-19',rates:['0.15','0.50','0.03','0','0.50'],tier:'Z.ai 国际美元价，非国内智谱同价；缓存写入记 0：缓存存储限时免费；官网价目表只列输出价，思考内容计入 completion_tokens，按输出价计'},
    'zhipu/glm-5.3-flashx':{vendor:'zai',date:'2026-11-19',rates:['0.37','1.25','0.075','0','1.25'],tier:'Z.ai 国际美元价，非国内智谱同价；缓存写入记 0：缓存存储限时免费；官网价目表只列输出价，思考内容计入 completion_tokens，按输出价计'},
    'zhipu/glm-5.2':{vendor:'zai',date:'2026-11-19',rates:['1.40','4.40','0.26','0','4.40'],tier:'Z.ai 国际美元价，非国内智谱同价；缓存写入记 0：缓存存储限时免费；官网价目表只列输出价，思考内容计入 completion_tokens，按输出价计'},
    'zhipu/glm-5.1':{vendor:'zai',date:'2026-11-19',rates:['1.40','4.40','0.26','0','4.40'],tier:'Z.ai 国际美元价，非国内智谱同价；缓存写入记 0：缓存存储限时免费；官网价目表只列输出价，思考内容计入 completion_tokens，按输出价计'},
    'zhipu/glm-5':{vendor:'zai',date:'2026-11-19',rates:['1','3.20','0.20','0','3.20'],tier:'Z.ai 国际美元价，非国内智谱同价；缓存写入记 0：缓存存储限时免费；官网价目表只列输出价，思考内容计入 completion_tokens，按输出价计'},
    'claude-fable-5-1':{vendor:'anthropic',date:'2026-11-15',rates:['10','50','0.25','12.50',''],tier:'官方价（Legacy）；缓存写取 5 分钟档'},
    'claude-opus-5.5':{vendor:'anthropic',date:'2026-11-06',rates:['4','20','0.20','5',''],tier:'官方价，缓存读 0.05×基础输入；缓存写取 5 分钟档'},
    'claude-sonnet-5.5':{vendor:'anthropic',date:'2026-11-06',rates:['2','10','0.10','2.50',''],tier:'官方价，缓存读 0.05×基础输入；缓存写取 5 分钟档'},
    'claude-haiku-5.5':{vendor:'anthropic',date:'2026-11-06',rates:['0.10','0.50','0.01','0.125',''],tier:'官方价 ≤100K 上下文档；>100K 为 $0.50/$2.50；缓存写取 5 分钟档'},
    'claude-opus-5':{vendor:'anthropic',date:'2026-11-06',rates:['5','25','0.50','6.25',''],tier:'官方价；缓存写取 5 分钟档'},
    'claude-sonnet-5':{vendor:'anthropic',date:'2026-11-06',rates:['2','10','0.20','2.50',''],tier:'官方价（原促销价已转正式）；缓存写取 5 分钟档'},
    'claude-opus-4.8':{vendor:'anthropic',date:'2026-11-06',rates:['5','25','0.50','6.25',''],tier:'官方价；缓存写取 5 分钟档'},
    'claude-opus-4.7':{vendor:'anthropic',date:'2026-11-06',rates:['5','25','0.50','6.25',''],tier:'官方价；缓存写取 5 分钟档'},
    'claude-sonnet-4.6':{vendor:'anthropic',date:'2026-11-06',rates:['3','15','0.30','3.75',''],tier:'官方价；缓存写取 5 分钟档'},
    'claude-haiku-4.5':{vendor:'anthropic',date:'2026-11-06',rates:['1','5','0.10','1.25',''],tier:'官方价；缓存写取 5 分钟档'},
    'kimi-k3':{vendor:'moonshot',date:'2026-11-06',rates:['3','15','0.30','3',''],tier:'官方价；缓存写取 5 分钟档'},
    /* 2026-12-15 核实 StepFun 国际站美元价（国内站为人民币 ¥7/¥0.70/¥20，不换算）：
       缓存未命中输入已含写缓存，故缓存写留空；输出含思考过程，思考按输出价计。 */
    'step-5':{vendor:'stepfun',date:'2026-12-15',rates:['1','2.70','0.10','','2.70'],tier:'官方国际站美元价；缓存写含在未命中输入价内；思考内容按输出计'}
  }
};
/* Antigravity 的 Claude 名称把思考档位拼在版本号后；档位不改变单价。
   只登记去掉档位后能精确命中既有条目的名字，不做通配或模糊匹配。 */
const COST_ALIASES={
  'claude-opus-5-5-low':'claude-opus-5.5',
  'claude-opus-5-5-medium':'claude-opus-5.5',
  'claude-opus-5-5-high':'claude-opus-5.5',
  'claude-sonnet-5-5-low':'claude-sonnet-5.5',
  'claude-sonnet-5-5-medium':'claude-sonnet-5.5',
  'claude-sonnet-5-5-high':'claude-sonnet-5.5'
};
const COST_ALIAS_NOTE='Antigravity 名称，按 Claude Opus 5.5 官方价估算';
const COST_ALIAS_NOTES={
  'claude-opus-5.5':COST_ALIAS_NOTE,
  'claude-sonnet-5.5':'Antigravity 名称，按 Claude Sonnet 5.5 官方价估算'
};
function costCanonicalModel(model){return COST_ALIASES[model]||model;}
function costCurrencySymbol(currency){return currency==='USD'?'$':'¥';}
/* 价格：非负十进制字符串，最多 6 位小数，上限 1e9；BigInt 缩放 10^6；''=待定价，0=免费 */
function costParseRate(value){
  const s=String(value===null||value===undefined?'':value).trim();
  if(s==='')return {ok:true,empty:true};
  if(!/^\d{1,12}(\.\d{1,6})?$/.test(s))return {ok:false};
  const [int,frac='']=s.split('.');
  const scaled=BigInt((int+frac).padEnd(int.length+6,'0'));
  if(scaled>1000000000000000n)return {ok:false};
  return {ok:true,scaled};
}
function costSanitizeEntryRates(rates){
  if(!Array.isArray(rates)||rates.length!==COST_PARTS.length)return null;
  const clean=[];
  for(const value of rates){
    if(value===''||value===null||value===undefined){clean.push('');continue;}
    const parsed=costParseRate(value);
    if(!parsed.ok)return null;
    clean.push(parsed.empty?'':String(value).trim());
  }
  return clean;
}
function costSanitizeConfig(raw){
  if(!raw||typeof raw!=='object'||Array.isArray(raw))return null;
  if(raw.v!==COST_VERSION||(raw.currency!=='CNY'&&raw.currency!=='USD'))return null;
  if(Object.prototype.hasOwnProperty.call(raw,'reference')&&typeof raw.reference!=='boolean')return null;
  const prices=raw.prices;
  if(!prices||typeof prices!=='object'||Array.isArray(prices))return null;
  const keys=Object.keys(prices);
  if(keys.length>COST_MAX_ENTRIES)return null;
  const out={};
  for(const key of keys){
    let tuple;try{tuple=JSON.parse(key);}catch(e){return null;}
    if(!Array.isArray(tuple)||tuple.length!==2||typeof tuple[0]!=='string'||!tuple[0]||typeof tuple[1]!=='string'||!tuple[1])return null;
    const entry=prices[key];
    if(!entry||typeof entry!=='object'||Array.isArray(entry))return null;
    const rates=costSanitizeEntryRates(entry.rates);
    if(!rates)return null;
    const note=entry.note==null?'':String(entry.note).replace(/[\u0000-\u001f\u007f]/g,'').slice(0,120);
    out[key]={rates,note};
  }
  return {v:COST_VERSION,currency:raw.currency,reference:raw.reference===true,prices:out};
}
function costDefaultConfig(){return {v:COST_VERSION,currency:'USD',reference:true,prices:{}};}
/* scaled 以 10^12 为分母；half-up 取整显示 */
function costMoneyText(scaled,currency,precise){
  const symbol=costCurrencySymbol(currency);
  if(scaled<=0n)return symbol+'0'+(precise?'.0000':'.00');
  const places=precise?4:2,divisor=10n**BigInt(12-places);
  const units=(scaled+divisor/2n)/divisor;
  if(units===0n)return symbol+'<0.'+(precise?'0001':'01');
  const whole=units/10n**BigInt(places),frac=units%10n**BigInt(places);
  const group=bi=>bi.toString().replace(/\B(?=(\d{3})+(?!\d))/g,',');
  return symbol+group(whole)+'.'+frac.toString().padStart(places,'0');
}
function costSafeInt(value){return typeof value==='number'&&Number.isInteger(value)&&value>=0&&value<=COST_SAFE_MAX?value:null;}
/* 精确金额：10^12 定标 BigInt 转十进制字符串，最多 12 位小数、去尾零；免费为 '0'，绝不走 Number */
function costExactMoney(scaled){
  if(scaled<=0n)return '0';
  const digits=scaled.toString().padStart(13,'0'),whole=digits.slice(0,-12),frac=digits.slice(-12).replace(/0+$/,'');
  return frac?whole+'.'+frac:whole;
}
function costModelKey(entry){return JSON.stringify([entry.source,entry.model]);}
function costCleanMetaText(value,maxLen){
  return value==null?'':String(value).replace(/[\u0000-\u001f\u007f]/g,'').trim().slice(0,maxLen);
}
function costSanitizeCatalogEntry(raw){
  if(!raw||typeof raw!=='object'||Array.isArray(raw))return null;
  const rates=costSanitizeEntryRates(raw.rates);
  if(!rates||!rates.some(r=>r!==''))return null;
  const catalog=costCleanMetaText(raw.catalog||'catalog',40)||'catalog';
  const catalogLabel=costCleanMetaText(raw.catalog_label||catalog,60)||catalog;
  const vendor=costCleanMetaText(raw.vendor||'',40);
  const date=costCleanMetaText(raw.date||'',32);
  const tier=costCleanMetaText(raw.tier||('Catalog rate ('+catalogLabel+')'),200);
  const entry={vendor,rates,catalog,catalog_label:catalogLabel,date,tier,fromCatalog:true};
  if(catalog==='user_override')entry.userOverride=true;
  return entry;
}
function costCatalogFor(model,catalog){
  if(!model||model.hidden||!catalog||typeof catalog!=='object'||Array.isArray(catalog))return null;
  const prices=catalog.prices;
  if(!prices||typeof prices!=='object'||Array.isArray(prices))return null;
  if(!Object.prototype.hasOwnProperty.call(prices,model.model))return null;
  const ref = costSanitizeCatalogEntry(prices[model.model]);
  if(ref && ref.tier.startsWith('LiteLLM alias → gemini/') &&
     (!['gemini','antigravity'].includes(model.source) || !/^(?:gemini\/)?gemini-[A-Za-z0-9._-]+$/.test(model.model)))return null;
  return ref;
}
function costReferenceFor(model){
  if(model.hidden)return null;
  // https://opencode.ai/zen/v1/models lists this exact offer as free.
  // Never apply it on name alone or for records from another provider.
  if(model.source==='opencode' && model.model==='deepseek-v4.1-flash-free' && model.zen_free===true){
    return {vendor:'opencode',date:'2026-12-23',zenFree:true,rates:['0','0','0','','0']};
  }
  // Source-scoped estimates. Never put routing identifiers in COST_ALIASES
  // (that table also normalizes names without a source in the CLI).
  // https://ccusage.com/guide/antigravity/ — require the exact selector too.
  if(model.source==='antigravity' && model.model==='gemini-4-hydrogen-tiered-high' && model.hydrogen_reference===true){
    return {...COST_REFERENCE.prices['gemini-4-hydrogen'],alias:'gemini-4-hydrogen',estimate:'hydrogen-high'};
  }
  // Antigravity must have reported the same selector for standard Neon and
  // every Neon-S row in this scan. The isolated variant has no public price.
  if(model.source==='antigravity' && model.model==='gemini-4-neon-s' && model.neon_reference===true){
    return {...COST_REFERENCE.prices['gemini-4-neon'],alias:'gemini-4-neon',estimate:'neon-slot'};
  }
  const canonical=costCanonicalModel(model.model);
  if(!Object.prototype.hasOwnProperty.call(COST_REFERENCE.prices,canonical))return null;
  const reference=COST_REFERENCE.prices[canonical];
  if(canonical===model.model)return reference;
  return Object.assign({},reference,{alias:canonical,tier:COST_ALIAS_NOTES[canonical]||COST_ALIAS_NOTE});
}
/* 严格优先级：① 手填覆盖（config.prices） > ② 本地 CLI 覆写（catalog.prices 中 catalog==='user_override'） > ③ 内置官方核对价（COST_REFERENCE） > ④ 外部公开价目表（catalog.prices） > ⑤ 来源与证据门控的家族估算（official.estimate），②–⑤ 仅 USD 且参考开关开启时生效 */
function costEffectivePrice(model,config,catalog){
  if(model.hidden)return {entry:null,reference:null};
  const key=costModelKey(model);
  if(Object.prototype.hasOwnProperty.call(config.prices,key))return {entry:config.prices[key],reference:null};
  if(config.currency==='USD'&&config.reference===true){
    const catRef=costCatalogFor(model,catalog);
    if(catRef&&catRef.catalog==='user_override')return {entry:{rates:catRef.rates,note:''},reference:catRef};
    const official=costReferenceFor(model);
    if(official && !(official.estimate && catRef))return {entry:{rates:official.rates,note:''},reference:official};
    if(catRef)return {entry:{rates:catRef.rates,note:''},reference:catRef};
  }
  return {entry:null,reference:null};
}
const COST_SUGGEST_PREFIX_RE=/^(?:anthropic|openai|google|openrouter|deepseek|moonshot|zhipu|zai|stepfun|meta-llama|mistralai|qwen|x-ai)\//i;
const COST_SUGGEST_SUFFIX_RE=/(?:-\d{4}-\d{2}-\d{2}|-\d{8}|-latest|-preview|-exp|-thinking|-high|-medium|-low)$/i;
function costExactLookup(name,catalog){
  if(catalog&&typeof catalog==='object'&&!Array.isArray(catalog)&&catalog.prices&&typeof catalog.prices==='object'&&!Array.isArray(catalog.prices)){
    if(Object.prototype.hasOwnProperty.call(catalog.prices,name)){
      const clean=costSanitizeCatalogEntry(catalog.prices[name]);
      if(clean&&clean.catalog==='user_override')return {target:name,rates:clean.rates.slice(),source:'user_override',label:clean.catalog_label};
    }
  }
  const canonical=costCanonicalModel(name);
  if(Object.prototype.hasOwnProperty.call(COST_REFERENCE.prices,canonical)){
    const ref=COST_REFERENCE.prices[canonical];
    const vendor=COST_REFERENCE.vendors[ref.vendor];
    const label=vendor?vendor.label+(ref.date?' · '+ref.date:''):canonical;
    return {target:canonical,rates:ref.rates.slice(),source:'official',label};
  }
  if(catalog&&typeof catalog==='object'&&!Array.isArray(catalog)&&catalog.prices&&typeof catalog.prices==='object'&&!Array.isArray(catalog.prices)){
    if(Object.prototype.hasOwnProperty.call(catalog.prices,name)){
      const clean=costSanitizeCatalogEntry(catalog.prices[name]);
      if(clean)return {target:name,rates:clean.rates.slice(),source:'catalog',label:clean.catalog_label};
    }
  }
  return null;
}
/* 离线相似模型建议：仅去掉常见厂商前缀与日期/快照后缀后做精确匹配，绝不自动静默计价，仅供设置弹窗一键填充草稿。 */
function costSuggestReference(modelName,catalog,source){
  if(typeof modelName!=='string')return null;
  const raw=modelName.trim();
  if(!raw||costExactLookup(raw,catalog))return null;
  const candidates=[];
  const seen=new Set([raw]);
  const push=val=>{if(val&&val.length>=3&&!seen.has(val)){seen.add(val);candidates.push(val);}};
  // Specific, reviewable family hints only. Do not strip arbitrary tiers
  // or short suffixes and never pass these suggestions to costCompute.
  if(source==='antigravity'){
    if(raw==='gemini-4-hydrogen-tiered-high')push('gemini-4-hydrogen');
    if(raw==='gemini-4-neon-s')push('gemini-4-neon');
  }
  const strippedPrefix=raw.replace(COST_SUGGEST_PREFIX_RE,'');
  if(strippedPrefix!==raw)push(strippedPrefix);
  const roots=[raw];
  if(strippedPrefix!==raw)roots.push(strippedPrefix);
  for(const root of roots){
    let cur=root;
    for(let i=0;i<3;i++){
      const next=cur.replace(COST_SUGGEST_SUFFIX_RE,'');
      if(next===cur||next.length<3)break;
      push(next);
      cur=next;
    }
  }
  for(const cand of candidates){
    const hit=costExactLookup(cand,catalog);
    if(hit)return hit;
  }
  return null;
}
/* 纯计算：cost=账本（DATA.cost 形状）；days=Set('YYYY-MM-DD')；models=Set(identity)；
   config=已净化价格（costSanitizeConfig 输出形状）；catalog=可选外部公开价目表（DATA.pricing_catalog）。范围由调用方展开。 */
function costCompute(cost,scope){
  const days=scope.days,models=scope.models,config=scope.config;
  const catalog=scope.catalog;
  const sources=scope.sources&&typeof scope.sources.has==='function'?scope.sources:null;
  if(!cost||typeof cost!=='object'||Array.isArray(cost))return {supported:false};
  if(cost.schema!==1||!Array.isArray(cost.components)||!Array.isArray(cost.models)||!Array.isArray(cost.rows))return {supported:false};
  const partIndex=COST_PARTS.map(name=>cost.components.indexOf(name));
  const totalIncomplete=cost.total_incomplete===true; // 可选：部分日志总量不可用，不显示完整 Token 总量
  const byIndex=new Map();
  let totalCalls=0n,totalTokens=0n,unknownCalls=0n,unknownTokens=0n,invalidRows=0;
  const addUnknown=(calls,tokens)=>{unknownCalls+=BigInt(calls);unknownTokens+=BigInt(tokens);};
  // 非法行不丢覆盖：可读 calls/total 计入未知（读不出按 1 次调用保守计），绝不计费
  const invalidUnknown=(calls,tokens)=>{totalCalls+=BigInt(calls);totalTokens+=BigInt(tokens);addUnknown(calls,tokens);};
  for(const row of cost.rows){
    if(!Array.isArray(row)||row.length<5){invalidRows++;invalidUnknown(1,0);continue;}
    const day=row[0],idx=row[1],parts=row[2],reported=row[3],calls=row[4],uncertain=row[5];
    const safeCalls=costSafeInt(calls),safeTotal=costSafeInt(reported);
    const partsValid=Array.isArray(parts)&&partIndex.every(i=>i<0||costSafeInt(parts[i])!==null);
    if(typeof day!=='string'||!/^\d{4}-\d{2}-\d{2}$/.test(day)||!Number.isInteger(idx)||idx<0||idx>=cost.models.length||safeCalls===null||safeTotal===null||!partsValid){
      invalidRows++;
      invalidUnknown(safeCalls===null?1:safeCalls,safeTotal===null?0:safeTotal);
      continue;
    }
    const model=cost.models[idx];
    if(!model||typeof model!=='object'||typeof model.source!=='string'||typeof model.model!=='string'||typeof model.identity!=='string'){invalidRows++;invalidUnknown(safeCalls,safeTotal);continue;}
    if(!days.has(day)||!models.has(model.identity))continue;
    if(sources&&!sources.has(model.source))continue;
    totalCalls+=BigInt(safeCalls);totalTokens+=BigInt(safeTotal);
    if(uncertain===true){addUnknown(safeCalls,safeTotal);continue;} // 口径未确认：整行不计费，不猜
    // 后端可把同桶拆成多行：不假设 day/index/mask 唯一，全部行求和；BigInt 累加，总和可超 2^53-1 且精确
    let acc=byIndex.get(idx);
    if(!acc){acc={partSums:[0n,0n,0n,0n,0n],calls:0n,tokens:0n};byIndex.set(idx,acc);}
    for(let c=0;c<COST_PARTS.length;c++){const i=partIndex[c];if(i>=0)acc.partSums[c]+=BigInt(parts[i]||0);}
    acc.calls+=BigInt(safeCalls);acc.tokens+=BigInt(safeTotal);
  }
  const entries=[];
  for(const [idx,acc] of byIndex){
    const model=cost.models[idx];
    const hasUsage=acc.partSums.some(v=>v>0n);
    if(!hasUsage)continue;
    const key=costModelKey(model);
    const effective=costEffectivePrice(model,config,catalog),configured=effective.entry;
    const rates=COST_PARTS.map((name,c)=>{
      if(model.hidden||!configured)return null;
      const parsed=costParseRate(configured.rates[c]);
      return parsed.ok&&!parsed.empty?parsed.scaled:null;
    });
    const rateTexts=COST_PARTS.map((name,c)=>configured&&!model.hidden?String(configured.rates[c]||''):'');
    const activeParts=acc.partSums.map(v=>v>0n);
    const fullPriced=!model.hidden&&activeParts.every((on,c)=>!on||rates[c]!==null);
    let costScaled=0n;
    if(fullPriced)for(let c=0;c<COST_PARTS.length;c++)if(activeParts[c])costScaled+=acc.partSums[c]*rates[c];
    entries.push({key,model,partSums:acc.partSums.slice(),activeParts,rates,rateTexts,costScaled,fullPriced,hidden:!!model.hidden,calls:acc.calls,tokens:acc.tokens,note:configured?configured.note:'',reference:effective.reference});
  }
  const tokenSum=e=>e.partSums.reduce((a,b)=>a+b,0n);
  entries.sort((a,b)=>{const d=a.costScaled>b.costScaled?-1:a.costScaled<b.costScaled?1:tokenSum(b)>tokenSum(a)?1:tokenSum(b)<tokenSum(a)?-1:0;return d||a.model.model.localeCompare(b.model.model);});
  let subtotal=0n,pricedCount=0,pendingCount=0,pendingTokens=0n,hasCacheWrite=false,maxCost=0n;
  entries.forEach(e=>{
    if(e.partSums[3]>0n)hasCacheWrite=true;
    if(e.costScaled>maxCost)maxCost=e.costScaled;
    if(e.fullPriced){subtotal+=e.costScaled;pricedCount++;}
    else {pendingCount++;pendingTokens+=tokenSum(e);}
  });
  const anyPriced=pricedCount>0;
  const fullEstimate=!totalIncomplete&&entries.length>0&&pendingCount===0&&unknownCalls===0n&&unknownTokens===0n&&invalidRows===0;
  const referenceCount=entries.filter(e=>e.reference).length;
  return {supported:true,currency:config.currency,referenceCount,totalIncomplete,entries,subtotal,anyPriced,fullEstimate,pricedCount,pendingCount,pendingTokens,totalCalls,totalTokens,unknownCalls,unknownTokens,invalidRows,hasCacheWrite,maxCost};
}
/* 提示缓存节省估算：对每个有 cache_read 用量的非隐藏模型，仅当 input 与 cache_read
   单价均已公布（非 ''）时按 cache_read × (input 单价 − cache_read 单价) 以 BigInt 累加
   （分母 10^12）；缺任一单价则计入未计入模型与未计入 token。公式只用 cache_read 的 token 数，
   不用 input 的 token 数，所以即使某来源的 input 含缓存也不会在这里重复计算：Claude 本身不含，
   Codex 在 readers 里已扣除，Gemini CLI 与 uncertain 行在 costCompute 校验/排除；Antigravity
   与 OpenCode 的 input 已核实不含缓存（#83，高置信），原有花费也不会重复计算缓存读。用户把
   cache_read 单价填得不低于 input 单价时，该模型按 0 计，不抵消其他模型。 */
function costCacheSavings(costOrView,scope){
  const view=scope===undefined&&costOrView&&typeof costOrView==='object'&&Array.isArray(costOrView.entries)
    ?costOrView
    :costCompute(costOrView,scope||{});
  if(!view||!view.supported)return {supported:false};
  let savingsScaled=0n,pricedTokens=0n,excludedTokens=0n;
  let pricedCount=0,excludedCount=0,referenceCount=0,customCount=0;
  const excludedModels=[];
  for(const e of view.entries){
    const cacheRead=e.partSums[2];
    if(cacheRead<=0n)continue;
    const inRate=e.rates[0],crRate=e.rates[2];
    if(!e.hidden&&inRate!==null&&crRate!==null){
      const diff=inRate-crRate;
      if(diff>0n)savingsScaled+=cacheRead*diff;
      pricedTokens+=cacheRead;
      pricedCount++;
      if(e.reference)referenceCount++;else customCount++;
    }else{
      excludedTokens+=cacheRead;
      excludedCount++;
      excludedModels.push(e.model.model);
    }
  }
  return {supported:true,currency:view.currency,savingsScaled,pricedCount,pricedTokens,excludedCount,excludedTokens,excludedModels,referenceCount,customCount};
}
global.CostCore={
  parts:COST_PARTS,
  reference:COST_REFERENCE,
  VERSION:COST_VERSION,
  maxEntries:COST_MAX_ENTRIES,
  parseRate:costParseRate,
  sanitizeEntryRates:costSanitizeEntryRates,
  sanitizeConfig:costSanitizeConfig,
  defaultConfig:costDefaultConfig,
  modelKey:costModelKey,
  sanitizeCatalogEntry:costSanitizeCatalogEntry,
  catalogFor:costCatalogFor,
  referenceFor:costReferenceFor,
  suggestReference:costSuggestReference,
  effectivePrice:costEffectivePrice,
  moneyText:costMoneyText,
  moneyExact:costExactMoney,
  compute:costCompute,
  cacheSavings:costCacheSavings
};
})(globalThis);
