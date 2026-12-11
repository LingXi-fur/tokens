/* Subscription payback value core; pure functions, no browser state or clock. */
(function(global){
'use strict';
function create({CostCore,isoDayValid,addISODays}){
  const VERSION=1;
  const SCALE=1000000000000n;
  const MAX_SUBSCRIPTIONS=20;
  const MAX_SOURCES=32;
  const MAX_PREFIXES=32;
  const MAX_ID_LEN=64;
  const MAX_NAME_LEN=80;
  const MAX_SOURCE_LEN=64;
  const MAX_PREFIX_LEN=64;
  const MAX_FEE_LEN=32;
  const MIN_BILLING_DAY=1;
  const MAX_BILLING_DAY=28;

  function isPlainObject(value){
    if(!value||typeof value!=='object'||Array.isArray(value))return false;
    const proto=Object.getPrototypeOf(value);
    return proto===Object.prototype||proto===null;
  }

  function hasOwn(obj,key){
    return Object.prototype.hasOwnProperty.call(obj,key);
  }

  function stripControl(value){
    return typeof value==='string'?value.replace(/[\u0000-\u001f\u007f]/g,'').trim():'';
  }

  function parseUsdAmount(value){
    if(typeof value!=='string'||value.length>MAX_FEE_LEN||!/^\d+(?:\.\d{1,2})?$/.test(value))return {ok:false};
    const [whole,fraction='']=value.split('.');
    const cents=BigInt(whole)*100n+BigInt(fraction.padEnd(2,'0'));
    if(cents<=0n||cents>100000000n)return {ok:false};
    return {
      ok:true,
      scaled:cents*(SCALE/100n),
      text:(cents/100n).toString()+'.'+(cents%100n).toString().padStart(2,'0')
    };
  }

  function parseBillingDay(value){
    if(typeof value==='number'){
      if(Number.isInteger(value)&&value>=MIN_BILLING_DAY&&value<=MAX_BILLING_DAY)return {ok:true,value};
      return {ok:false};
    }
    if(typeof value==='string'){
      const s=value.trim();
      if(!/^\d{1,2}$/.test(s))return {ok:false};
      const n=Number(s);
      if(Number.isInteger(n)&&n>=MIN_BILLING_DAY&&n<=MAX_BILLING_DAY)return {ok:true,value:n};
    }
    return {ok:false};
  }

  function parsePrefixesInput(raw){
    const parts=Array.isArray(raw)?raw:typeof raw==='string'?raw.split(/[,，;\n]+/):[];
    const seen=new Set(),out=[];
    for(const item of parts){
      const text=stripControl(item);
      if(!text||text.length>MAX_PREFIX_LEN)continue;
      const key=text.toLowerCase();
      if(seen.has(key))continue;
      seen.add(key);
      out.push(text);
      if(out.length>=MAX_PREFIXES)break;
    }
    return out;
  }

  function pad2(n){return n<10?'0'+n:String(n);}

  function isoDay(y,m,d){
    return String(y).padStart(4,'0')+'-'+pad2(m)+'-'+pad2(d);
  }

  function diffISODays(a,b){
    const [ay,am,ad]=a.split('-').map(Number);
    const [by,bm,bd]=b.split('-').map(Number);
    return Math.round((Date.UTC(by,bm-1,bd)-Date.UTC(ay,am-1,ad))/86400000);
  }

  function billingCycleFor(day,billingDay){
    if(typeof day!=='string'||!isoDayValid(day))return null;
    if(typeof billingDay!=='number'||!Number.isInteger(billingDay)||billingDay<MIN_BILLING_DAY||billingDay>MAX_BILLING_DAY)return null;
    const [y,m,d]=day.split('-').map(Number);
    let startY=y,startM=m,nextY=y,nextM=m;
    if(d>=billingDay){
      if(m===12){nextY=y+1;nextM=1;}else{nextM=m+1;}
    }else{
      if(m===1){startY=y-1;startM=12;}else{startM=m-1;}
    }
    const cycleStart=isoDay(startY,startM,billingDay);
    const nextCycleStart=isoDay(nextY,nextM,billingDay);
    const cycleEnd=addISODays(nextCycleStart,-1);
    return {cycleStart,cycleEnd,nextCycleStart};
  }

  /* Whitelist validation: copies only known fields and rejects overlong/malformed values. */
  function sanitizeSubscription(raw){
    if(!isPlainObject(raw))return null;
    if(!hasOwn(raw,'id')||typeof raw.id!=='string'||raw.id.length>MAX_ID_LEN)return null;
    const id=stripControl(raw.id);
    if(!id||id!==raw.id)return null;

    if(!hasOwn(raw,'name')||typeof raw.name!=='string'||raw.name.length>MAX_NAME_LEN)return null;
    const name=stripControl(raw.name);
    if(!name||name.length>MAX_NAME_LEN)return null;

    if(!hasOwn(raw,'monthlyFee'))return null;
    const parsedFee=parseUsdAmount(raw.monthlyFee);
    if(!parsedFee.ok)return null;

    if(!hasOwn(raw,'billingDay')||typeof raw.billingDay!=='number')return null;
    const parsedDay=parseBillingDay(raw.billingDay);
    if(!parsedDay.ok)return null;

    if(!hasOwn(raw,'sources')||!Array.isArray(raw.sources)||!raw.sources.length||raw.sources.length>MAX_SOURCES)return null;
    const srcSeen=new Set(),sources=[];
    for(const s of raw.sources){
      if(typeof s!=='string'||s.length>MAX_SOURCE_LEN)return null;
      const cleaned=stripControl(s);
      if(!cleaned||cleaned!==s||srcSeen.has(cleaned))return null;
      srcSeen.add(cleaned);
      sources.push(cleaned);
    }

    const rawPrefixes=hasOwn(raw,'prefixes')?raw.prefixes:[];
    if(!Array.isArray(rawPrefixes)||rawPrefixes.length>MAX_PREFIXES)return null;
    const prefSeen=new Set(),prefixes=[];
    for(const p of rawPrefixes){
      if(typeof p!=='string'||p.length>MAX_PREFIX_LEN)return null;
      const cleaned=stripControl(p);
      if(!cleaned||cleaned.length>MAX_PREFIX_LEN)return null;
      const key=cleaned.toLowerCase();
      if(prefSeen.has(key))return null;
      prefSeen.add(key);
      prefixes.push(cleaned);
    }

    if(!hasOwn(raw,'startDate')||typeof raw.startDate!=='string'||raw.startDate.length!==10||!isoDayValid(raw.startDate))return null;
    const startDate=raw.startDate;

    let endDate='';
    if(hasOwn(raw,'endDate')&&raw.endDate!==''&&raw.endDate!==null&&raw.endDate!==undefined){
      if(typeof raw.endDate!=='string'||raw.endDate.length!==10||!isoDayValid(raw.endDate))return null;
      if(raw.endDate<startDate)return null;
      endDate=raw.endDate;
    }

    return {
      id,
      name,
      monthlyFee:parsedFee.text,
      billingDay:parsedDay.value,
      sources,
      prefixes,
      startDate,
      endDate
    };
  }

  function sanitizeConfig(raw){
    if(!isPlainObject(raw)||!hasOwn(raw,'v')||raw.v!==VERSION||!hasOwn(raw,'subscriptions')||!Array.isArray(raw.subscriptions))return null;
    if(raw.subscriptions.length>MAX_SUBSCRIPTIONS)return null;
    const seenIds=new Set(),subscriptions=[];
    for(const item of raw.subscriptions){
      const clean=sanitizeSubscription(item);
      if(!clean||seenIds.has(clean.id))return null;
      seenIds.add(clean.id);
      subscriptions.push(clean);
    }
    return {v:VERSION,subscriptions};
  }

  function matchesModel(model,sourcesSet,prefixesLower){
    if(!model||typeof model!=='object'||typeof model.source!=='string'||typeof model.model!=='string'||typeof model.identity!=='string')return false;
    if(!sourcesSet.has(model.source))return false;
    if(prefixesLower.length>0){
      const lower=model.model.toLowerCase();
      if(!prefixesLower.some(prefix=>lower.startsWith(prefix)))return false;
    }
    return true;
  }

  function daysInRowsRange(rows,fromDay,toDay){
    const days=new Set();
    for(const row of rows){
      if(!Array.isArray(row)||typeof row[0]!=='string')continue;
      const d=row[0];
      if(d>=fromDay&&d<=toDay&&isoDayValid(d))days.add(d);
    }
    return days;
  }

  function rationalTenths(num,den){
    if(typeof num!=='bigint'||typeof den!=='bigint'||num<=0n||den<=0n)return 0n;
    return (num*10n*2n+den)/(den*2n);
  }

  function rationalMoneyText(num,den){
    if(typeof num!=='bigint'||typeof den!=='bigint'||num<=0n||den<=0n)return '$0.00';
    const divisor=den*(SCALE/100n);
    const cents=(num+divisor/2n)/divisor;
    if(cents===0n&&num>0n)return '$<0.01';
    return CostCore.moneyText(cents*(SCALE/100n),'USD');
  }

  function feeText(feeScaled){
    if(typeof feeScaled!=='bigint'||feeScaled<=0n)return '$0';
    const text=CostCore.moneyText(feeScaled,'USD');
    return text.endsWith('.00')?text.slice(0,-3):text;
  }

  function multipleText(num,den){
    if(typeof num!=='bigint'||typeof den!=='bigint'||num<=0n||den<=0n)return '0.0×';
    const tenths=rationalTenths(num,den);
    if(num<den&&tenths>=10n){
      const hundredths=(num*100n*2n+den)/(den*2n);
      if(hundredths>=100n)return '<1.0×';
      return '0.'+hundredths.toString().padStart(2,'0')+'×';
    }
    return (tenths/10n).toString()+'.'+(tenths%10n).toString()+'×';
  }

  function compute({subscription,today,cost,config}){
    const clean=sanitizeSubscription(subscription);
    if(!clean)return {ok:false,reason:'invalid-subscription'};
    if(typeof today!=='string'||!isoDayValid(today))return {ok:false,reason:'invalid-date'};

    const fee=parseUsdAmount(clean.monthlyFee).scaled;
    const costSupported=!!(cost&&typeof cost==='object'&&!Array.isArray(cost)&&cost.schema===1&&
      Array.isArray(cost.components)&&Array.isArray(cost.models)&&Array.isArray(cost.rows));

    const sourcesSet=new Set(clean.sources);
    const prefixesLower=clean.prefixes.map(p=>p.toLowerCase());
    const matchedIndices=new Set();
    const matchedIdentities=new Set();
    const matchedRows=[];
    if(costSupported){
      cost.models.forEach((model,idx)=>{
        if(matchesModel(model,sourcesSet,prefixesLower)){
          matchedIndices.add(idx);
          matchedIdentities.add(model.identity);
        }
      });
      for(const row of cost.rows){
        if(Array.isArray(row)&&Number.isInteger(row[1])&&matchedIndices.has(row[1])){
          matchedRows.push(row);
        }
      }
    }
    const scopedCost=costSupported?{
      schema:1,
      components:cost.components,
      total_incomplete:cost.total_incomplete,
      models:cost.models,
      rows:matchedRows
    }:null;

    const currencyFallback=!!(config&&typeof config==='object'&&config.currency&&config.currency!=='USD');
    const effectiveConfig=(config&&typeof config==='object'&&config.currency==='USD')?config:CostCore.defaultConfig();

    function measure(fromDay,toDay){
      if(!scopedCost||!matchedRows.length||toDay<fromDay){
        return {costScaled:0n,totalTokens:0n,unpricedTokens:0n,pendingCount:0,totalIncomplete:!!(cost&&cost.total_incomplete)};
      }
      const days=daysInRowsRange(matchedRows,fromDay,toDay);
      if(!days.size){
        return {costScaled:0n,totalTokens:0n,unpricedTokens:0n,pendingCount:0,totalIncomplete:!!cost.total_incomplete};
      }
      const view=CostCore.compute(scopedCost,{days,models:matchedIdentities,config:effectiveConfig});
      if(!view.supported){
        return {costScaled:0n,totalTokens:0n,unpricedTokens:0n,pendingCount:0,totalIncomplete:false};
      }
      return {
        costScaled:view.subtotal||0n,
        totalTokens:view.totalTokens||0n,
        unpricedTokens:(view.pendingTokens||0n)+(view.unknownTokens||0n),
        pendingCount:view.pendingCount||0,
        totalIncomplete:!!view.totalIncomplete
      };
    }

    const base={
      ok:true,
      subscription:clean,
      supported:costSupported,
      currencyFallback,
      fee,
      equivalent:0n,
      paidBack:false,
      multiple:{num:0n,den:fee},
      multipleTenths:0n,
      dailyAvg:{num:0n,den:1n},
      projectedEquivalent:{num:0n,den:1n},
      projectedMultiple:{num:0n,den:fee},
      projectedMultipleTenths:0n,
      projectedPaidBack:false,
      unpricedTokens:0n,
      pendingCount:0,
      cycleStart:'',
      cycleEnd:'',
      windowStart:'',
      windowEnd:'',
      cycleDays:0,
      elapsedDays:0,
      daysLeft:0,
      daysUntilStart:0,
      daysEnded:0,
      status:'active'
    };

    if(today<clean.startDate){
      const cycle=billingCycleFor(clean.startDate,clean.billingDay);
      const windowStart=clean.startDate>cycle.cycleStart?clean.startDate:cycle.cycleStart;
      const windowEnd=(clean.endDate&&clean.endDate<cycle.cycleEnd)?clean.endDate:cycle.cycleEnd;
      base.status='upcoming';
      base.cycleStart=cycle.cycleStart;
      base.cycleEnd=cycle.cycleEnd;
      base.windowStart=windowStart;
      base.windowEnd=windowEnd;
      base.cycleDays=diffISODays(windowStart,windowEnd)+1;
      base.daysUntilStart=diffISODays(today,clean.startDate);
      return base;
    }

    if(clean.endDate&&today>clean.endDate){
      const cycle=billingCycleFor(clean.endDate,clean.billingDay);
      const windowStart=clean.startDate>cycle.cycleStart?clean.startDate:cycle.cycleStart;
      const windowEnd=clean.endDate;
      const elapsedDays=diffISODays(windowStart,windowEnd)+1;
      const measured=measure(windowStart,windowEnd);
      const eq=measured.costScaled;
      const mult={num:eq,den:fee};
      const multTenths=rationalTenths(eq,fee);
      base.status='ended';
      base.cycleStart=cycle.cycleStart;
      base.cycleEnd=cycle.cycleEnd;
      base.windowStart=windowStart;
      base.windowEnd=windowEnd;
      base.cycleDays=elapsedDays;
      base.elapsedDays=elapsedDays;
      base.daysLeft=0;
      base.daysEnded=diffISODays(clean.endDate,today);
      base.equivalent=eq;
      base.paidBack=eq>=fee;
      base.multiple=mult;
      base.multipleTenths=multTenths;
      base.dailyAvg={num:eq,den:BigInt(elapsedDays)};
      base.projectedEquivalent={num:eq,den:1n};
      base.projectedMultiple=mult;
      base.projectedMultipleTenths=multTenths;
      base.projectedPaidBack=eq>=fee;
      base.unpricedTokens=measured.unpricedTokens;
      base.pendingCount=measured.pendingCount;
      return base;
    }

    // Active: startDate <= today && (!endDate || today <= endDate)
    const cycle=billingCycleFor(today,clean.billingDay);
    const windowStart=clean.startDate>cycle.cycleStart?clean.startDate:cycle.cycleStart;
    const windowEnd=(clean.endDate&&clean.endDate<cycle.cycleEnd)?clean.endDate:cycle.cycleEnd;
    const elapsedDays=diffISODays(windowStart,today)+1;
    const daysLeft=diffISODays(today,windowEnd);
    const cycleDays=diffISODays(windowStart,windowEnd)+1;
    const measured=measure(windowStart,today);
    const eq=measured.costScaled;
    const E=BigInt(elapsedDays);
    const C=BigInt(cycleDays);
    const mult={num:eq,den:fee};
    const projEq={num:eq*C,den:E};
    const projMult={num:eq*C,den:fee*E};

    base.status='active';
    base.cycleStart=cycle.cycleStart;
    base.cycleEnd=cycle.cycleEnd;
    base.windowStart=windowStart;
    base.windowEnd=windowEnd;
    base.cycleDays=cycleDays;
    base.elapsedDays=elapsedDays;
    base.daysLeft=daysLeft;
    base.equivalent=eq;
    base.paidBack=eq>=fee;
    base.multiple=mult;
    base.multipleTenths=rationalTenths(eq,fee);
    base.dailyAvg={num:eq,den:E};
    base.projectedEquivalent=projEq;
    base.projectedMultiple=projMult;
    base.projectedMultipleTenths=rationalTenths(projMult.num,projMult.den);
    base.projectedPaidBack=projMult.num>=projMult.den;
    base.unpricedTokens=measured.unpricedTokens;
    base.pendingCount=measured.pendingCount;
    return base;
  }

  function computeAll({subscriptions,today,cost,config}){
    if(!Array.isArray(subscriptions))return [];
    const results=[];
    for(const subscription of subscriptions){
      const res=compute({subscription,today,cost,config});
      if(res.ok)results.push(res);
    }
    const rank=r=>r.status==='active'?0:r.status==='upcoming'?1:2;
    results.sort((a,b)=>rank(a)-rank(b));
    return results;
  }

  return {
    VERSION,
    SCALE,
    MAX_SUBSCRIPTIONS,
    MAX_SOURCES,
    MAX_PREFIXES,
    MAX_ID_LEN,
    MAX_NAME_LEN,
    MAX_SOURCE_LEN,
    MAX_PREFIX_LEN,
    MAX_FEE_LEN,
    MIN_BILLING_DAY,
    MAX_BILLING_DAY,
    parseUsdAmount,
    parseBillingDay,
    parsePrefixesInput,
    diffISODays,
    billingCycleFor,
    sanitizeSubscription,
    sanitizeConfig,
    matchesModel,
    rationalTenths,
    rationalMoneyText,
    feeText,
    multipleText,
    compute,
    computeAll
  };
}
global.SubscriptionCore={create};
})(globalThis);
