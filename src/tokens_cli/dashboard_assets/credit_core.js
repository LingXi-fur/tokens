/* Prepaid/promotional credit expiry tracking core; pure functions, no browser state or clock. */
(function(global){
'use strict';
function create({CostCore,isoDayValid,addISODays}){
  const VERSION=1;
  const SCALE=1000000000000n;
  const MAX_CREDITS=50;
  const MAX_SOURCES=32;
  const MAX_PREFIXES=32;
  const MAX_TOKENS=1000000000000000n; // 10^15
  const CREDIT_KEYS='amount,endDate,id,name,prefixes,sources,startDate,unit';

  function isPlainObject(value){
    if(!value||typeof value!=='object'||Array.isArray(value))return false;
    const proto=Object.getPrototypeOf(value);
    return proto===Object.prototype||proto===null;
  }

  function cleanText(value,maxLen){
    if(typeof value!=='string')return '';
    return value.replace(/[\u0000-\u001f\u007f]/g,'').trim().slice(0,maxLen);
  }

  function parseUsdAmount(value){
    if(typeof value!=='string'||value.length>32||!/^\d+(?:\.\d{1,2})?$/.test(value))return {ok:false};
    const [whole,fraction='']=value.split('.');
    const cents=BigInt(whole)*100n+BigInt(fraction.padEnd(2,'0'));
    if(cents<=0n||cents>100000000n)return {ok:false};
    return {
      ok:true,
      scaled:cents*(SCALE/100n),
      text:(cents/100n).toString()+'.'+(cents%100n).toString().padStart(2,'0')
    };
  }

  function parseTokenAmount(value){
    if(typeof value!=='string'||value.length>20||!/^\d{1,16}$/.test(value))return {ok:false};
    const count=BigInt(value);
    if(count<=0n||count>MAX_TOKENS)return {ok:false};
    return {ok:true,value:count,text:count.toString()};
  }

  /* User input helper for token counts: accepts exact integers, commas, or K/M/B suffixes via BigInt. */
  function parseTokenInput(raw){
    if(typeof raw!=='string')return {ok:false};
    const cleaned=raw.trim().replace(/[,\s_]/g,'');
    if(!cleaned||cleaned.length>32)return {ok:false};
    const match=/^(\d+)(?:\.(\d+))?([kmbKMB])?$/.exec(cleaned);
    if(!match)return {ok:false};
    const [,whole,frac='',suffix='']=match;
    if(!suffix&&frac)return {ok:false};
    const exp=suffix?({k:3,m:6,b:9}[suffix.toLowerCase()]):0;
    if(frac.length>exp)return {ok:false};
    const digits=whole+frac.padEnd(exp,'0');
    if(digits.length>20)return {ok:false};
    const count=BigInt(digits);
    if(count<=0n||count>MAX_TOKENS)return {ok:false};
    return {ok:true,value:count,text:count.toString()};
  }

  function parsePrefixesInput(raw){
    const parts=Array.isArray(raw)?raw:typeof raw==='string'?raw.split(/[,，;\n]+/):[];
    const seen=new Set(),out=[];
    for(const item of parts){
      const text=cleanText(item,64);
      if(!text)continue;
      const key=text.toLowerCase();
      if(seen.has(key))continue;
      seen.add(key);
      out.push(text);
      if(out.length>=MAX_PREFIXES)break;
    }
    return out;
  }

  function diffISODays(a,b){
    const [ay,am,ad]=a.split('-').map(Number);
    const [by,bm,bd]=b.split('-').map(Number);
    return Math.round((Date.UTC(by,bm-1,bd)-Date.UTC(ay,am-1,ad))/86400000);
  }

  function sanitizeCredit(raw){
    if(!isPlainObject(raw)||Object.keys(raw).sort().join(',')!==CREDIT_KEYS)return null;
    const id=cleanText(raw.id,64);
    if(!id||id!==raw.id)return null;
    const name=cleanText(raw.name,80);
    if(!name)return null;
    if(!Array.isArray(raw.sources)||!raw.sources.length||raw.sources.length>MAX_SOURCES)return null;
    const srcSeen=new Set(),sources=[];
    for(const s of raw.sources){
      if(typeof s!=='string')return null;
      const cleaned=cleanText(s,64);
      if(!cleaned||cleaned!==s||srcSeen.has(cleaned))return null;
      srcSeen.add(cleaned);
      sources.push(cleaned);
    }
    if(!Array.isArray(raw.prefixes)||raw.prefixes.length>MAX_PREFIXES)return null;
    const prefSeen=new Set(),prefixes=[];
    for(const p of raw.prefixes){
      if(typeof p!=='string')return null;
      const cleaned=cleanText(p,64);
      if(!cleaned)return null;
      const key=cleaned.toLowerCase();
      if(prefSeen.has(key))return null;
      prefSeen.add(key);
      prefixes.push(cleaned);
    }
    if(raw.unit!=='usd'&&raw.unit!=='tokens')return null;
    const parsed=raw.unit==='usd'?parseUsdAmount(raw.amount):parseTokenAmount(raw.amount);
    if(!parsed.ok)return null;
    if(!isoDayValid(raw.startDate)||!isoDayValid(raw.endDate))return null;
    if(raw.endDate<raw.startDate)return null;
    return {
      id,
      name,
      sources,
      prefixes,
      unit:raw.unit,
      amount:parsed.text,
      startDate:raw.startDate,
      endDate:raw.endDate
    };
  }

  function sanitizeConfig(raw){
    if(!isPlainObject(raw)||Object.keys(raw).sort().join(',')!=='credits,v'||raw.v!==VERSION||!Array.isArray(raw.credits))return null;
    if(raw.credits.length>MAX_CREDITS)return null;
    const seenIds=new Set(),credits=[];
    for(const item of raw.credits){
      const clean=sanitizeCredit(item);
      if(!clean||seenIds.has(clean.id))return null;
      seenIds.add(clean.id);
      credits.push(clean);
    }
    return {v:VERSION,credits};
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

  function rationalMoneyText(num,den){
    if(typeof num!=='bigint'||typeof den!=='bigint'||num<=0n||den<=0n)return '$0.00';
    const divisor=den*(SCALE/100n);
    const cents=(num+divisor/2n)/divisor;
    if(cents===0n&&num>0n)return '$<0.01';
    return CostCore.moneyText(cents*(SCALE/100n),'USD');
  }

  function rationalTokensRound(num,den){
    if(typeof num!=='bigint'||typeof den!=='bigint'||num<=0n||den<=0n)return 0n;
    return (num+den/2n)/den;
  }

  function compute({credit,today,cost,config}){
    const clean=sanitizeCredit(credit);
    if(!clean)return {ok:false,reason:'invalid-credit'};
    if(!isoDayValid(today))return {ok:false,reason:'invalid-date'};

    const limit=clean.unit==='usd'?parseUsdAmount(clean.amount).scaled:parseTokenAmount(clean.amount).value;
    const totalDays=diffISODays(clean.startDate,clean.endDate)+1;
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

    const currencyFallback=clean.unit==='usd'&&!!(config&&typeof config==='object'&&config.currency&&config.currency!=='USD');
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
      credit:clean,
      supported:costSupported,
      currencyFallback,
      unit:clean.unit,
      limit,
      totalDays,
      used:0n,
      remaining:limit,
      remainingClamped:limit,
      usedPctTenths:0n,
      elapsedDays:0,
      daysLeft:0,
      daysUntilStart:0,
      daysExpired:0,
      rateWindowDays:0,
      dailyRate:{num:0n,den:1n},
      projectedRemaining:{num:limit,den:1n},
      extraPerDay:null,
      depletionDate:null,
      unpricedTokens:0n,
      status:'active',
      outcome:'leftover',
      shouldAlert:false
    };

    if(today<clean.startDate){
      base.status='upcoming';
      base.outcome='upcoming';
      base.daysUntilStart=diffISODays(today,clean.startDate);
      base.daysLeft=diffISODays(today,clean.endDate);
      return base;
    }

    if(today>clean.endDate){
      const all=measure(clean.startDate,clean.endDate);
      const used=clean.unit==='usd'?all.costScaled:all.totalTokens;
      const remaining=limit-used;
      const remainingClamped=remaining>0n?remaining:0n;
      const rateWindowDays=Math.min(7,totalDays);
      const rateStart=addISODays(clean.endDate,-(rateWindowDays-1));
      const win=measure(rateStart,clean.endDate);
      const windowUsed=clean.unit==='usd'?win.costScaled:win.totalTokens;
      base.status='expired';
      base.used=used;
      base.remaining=remaining;
      base.remainingClamped=remainingClamped;
      base.usedPctTenths=(used*1000n*2n+limit)/(limit*2n);
      base.elapsedDays=totalDays;
      base.daysLeft=0;
      base.daysExpired=diffISODays(clean.endDate,today);
      base.rateWindowDays=rateWindowDays;
      base.dailyRate={num:windowUsed,den:BigInt(rateWindowDays)};
      base.projectedRemaining={num:remainingClamped,den:1n};
      base.unpricedTokens=clean.unit==='usd'?all.unpricedTokens:0n;
      base.outcome=used>=limit?'exhausted':'expired';
      base.shouldAlert=false;
      return base;
    }

    // Active: startDate <= today <= endDate
    const elapsedDays=diffISODays(clean.startDate,today)+1;
    const daysLeft=diffISODays(today,clean.endDate);
    const rateWindowDays=Math.min(7,elapsedDays);
    const rateStart=addISODays(today,-(rateWindowDays-1));
    const all=measure(clean.startDate,today);
    const win=rateStart===clean.startDate?all:measure(rateStart,today);
    const used=clean.unit==='usd'?all.costScaled:all.totalTokens;
    const windowUsed=clean.unit==='usd'?win.costScaled:win.totalTokens;
    const remaining=limit-used;
    const remainingClamped=remaining>0n?remaining:0n;
    const D=BigInt(rateWindowDays);

    base.status='active';
    base.used=used;
    base.remaining=remaining;
    base.remainingClamped=remainingClamped;
    base.usedPctTenths=(used*1000n*2n+limit)/(limit*2n);
    base.elapsedDays=elapsedDays;
    base.daysLeft=daysLeft;
    base.rateWindowDays=rateWindowDays;
    base.dailyRate={num:windowUsed,den:D};
    base.unpricedTokens=clean.unit==='usd'?all.unpricedTokens:0n;

    if(used>=limit){
      base.outcome='exhausted';
      base.projectedRemaining={num:0n,den:1n};
      base.extraPerDay=null;
      base.depletionDate=null;
      base.shouldAlert=false;
      return base;
    }

    if(daysLeft===0){
      base.projectedRemaining={num:remaining,den:1n};
      base.extraPerDay={num:remaining,den:1n};
      base.depletionDate=null;
      base.outcome=remaining*20n<=limit?'on_track':'leftover';
      base.shouldAlert=remaining*10n>limit;
      return base;
    }

    const F=BigInt(daysLeft);
    if(windowUsed===0n){
      base.projectedRemaining={num:remaining,den:1n};
      base.extraPerDay={num:remaining,den:F};
      base.depletionDate=null;
      base.outcome=remaining*20n<=limit?'on_track':'leftover';
      base.shouldAlert=daysLeft<=7&&remaining*10n>limit;
      return base;
    }

    const projRemNum=remaining*D-windowUsed*F;
    if(projRemNum<=0n){
      const daysToDepleteCeil=(remaining*D+windowUsed-1n)/windowUsed;
      base.projectedRemaining={num:0n,den:1n};
      base.extraPerDay=null;
      if(daysToDepleteCeil<F){
        base.depletionDate=addISODays(today,Number(daysToDepleteCeil));
        base.outcome='early';
      }else{
        base.depletionDate=clean.endDate;
        base.outcome='on_track';
      }
      base.shouldAlert=false;
      return base;
    }

    base.projectedRemaining={num:projRemNum,den:D};
    base.extraPerDay={num:projRemNum,den:D*F};
    base.depletionDate=null;
    base.outcome=projRemNum*20n<=limit*D?'on_track':'leftover';
    base.shouldAlert=daysLeft<=7&&projRemNum*10n>limit*D;
    return base;
  }

  function computeAll({credits,today,cost,config}){
    if(!Array.isArray(credits))return [];
    const results=[];
    for(const credit of credits){
      const res=compute({credit,today,cost,config});
      if(res.ok)results.push(res);
    }
    const rank=r=>r.shouldAlert?0:r.status==='active'?1:r.status==='upcoming'?2:3;
    results.sort((a,b)=>{
      const ra=rank(a),rb=rank(b);
      if(ra!==rb)return ra-rb;
      if(a.status==='expired'&&b.status==='expired')return b.credit.endDate.localeCompare(a.credit.endDate)||a.credit.name.localeCompare(b.credit.name);
      return a.credit.endDate.localeCompare(b.credit.endDate)||a.credit.name.localeCompare(b.credit.name);
    });
    return results;
  }

  return {
    VERSION,
    SCALE,
    MAX_CREDITS,
    parseUsdAmount,
    parseTokenAmount,
    parseTokenInput,
    parsePrefixesInput,
    diffISODays,
    sanitizeCredit,
    sanitizeConfig,
    matchesModel,
    compute,
    computeAll,
    rationalMoneyText,
    rationalTokensRound
  };
}
global.CreditCore={create};
})(globalThis);
