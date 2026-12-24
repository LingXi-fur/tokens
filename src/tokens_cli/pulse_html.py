"""Self-contained offline interactive HTML heatmap renderer for tokens / Pulse."""

from __future__ import annotations

import html
import json
from typing import Any, Mapping

_CMD = "tokens pulse --format html --output pulse.html"

_I18N: dict[str, dict[str, Any]] = {
    "en": {
        "html_lang": "en",
        "title": "tokens / Pulse",
        "subtitle": "How does today compare with the past week?",
        "demo_badge": "DEMO / SYNTHETIC",
        "metric_group": "Metric view",
        "tokens": "Tokens",
        "calls": "Calls",
        "window_fmt": "Last {days} days",
        "as_of": "As of",
        "active_fmt": "{active} / {days} active days",
        "total_tokens": "Total tokens",
        "total_calls": "Total calls",
        "matrix_title": "Usage by weekday and hour",
        "matrix_hint": "Hover, tap, or use arrow keys on cells to inspect exact hour totals.",
        "peak_tag": "Peak",
        "no_peak": "No peak (zero activity across window)",
        "empty_window": "No observed records in this reporting window.",
        "legend_low": "0",
        "legend_high": "Peak",
        "pace_title": "Today so far",
        "pace_cutoff": "Cumulative through local {hhmm}",
        "today_label": "Today so far",
        "median_label": "Baseline median",
        "delta_label": "Comparison",
        "na": "—",
        "sample_ok": "Median through {hhmm} on {n} days with records in the past week.",
        "sample_low": (
            "Insufficient baseline ({n}/3 prior active days). "
            "Comparison withheld; missing days are never padded with zeros."
        ),
        "sample_zero": "No prior active days available for baseline comparison.",
        "delta_eq": "Equal to baseline median",
        "delta_change": "{diff} ({pct})",
        "delta_base_zero": "{diff} above zero baseline median",
        "cmd_label": "Run on your data",
        "copy": "Copy command",
        "copied": "Copied",
        "copy_fail": "Select & copy",
        "disclaimer": (
            "Only timestamped records count. This file contains exact usage and times. "
            "Review it before sharing."
        ),
        "days": ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"],
        "days_full": [
            "Monday",
            "Tuesday",
            "Wednesday",
            "Thursday",
            "Friday",
            "Saturday",
            "Sunday",
        ],
        "inspector_idle": "Select or focus any hour cell to inspect.",
        "cell_fmt": "{day} {h0}:00–{h1}:00 · {tokens} tokens · {calls} calls{peak}",
        "peak_suffix": " · Peak",
    },
    "zh": {
        "html_lang": "zh-CN",
        "title": "tokens / Pulse",
        "subtitle": "今天到现在，用量比平时高吗？",
        "demo_badge": "演示 / 合成数据",
        "metric_group": "指标切换",
        "tokens": "Tokens",
        "calls": "调用次数",
        "window_fmt": "近 {days} 天",
        "as_of": "截至",
        "active_fmt": "活跃 {active} / {days} 天",
        "total_tokens": "Token 总量",
        "total_calls": "调用总数",
        "matrix_title": "一周中的用量高峰",
        "matrix_hint": "悬停、轻触或用方向键查看每个时段的累计用量。",
        "peak_tag": "峰值",
        "no_peak": "无峰值（窗口内无观测记录）",
        "empty_window": "当前统计窗口内无观测记录。",
        "legend_low": "0",
        "legend_high": "峰值",
        "pace_title": "今天和过去一周",
        "pace_cutoff": "均截至 {hhmm}",
        "today_label": "今日",
        "median_label": "中位数",
        "delta_label": "变化",
        "na": "—",
        "sample_ok": "过去一周有 {n} 天记录，按每天截至 {hhmm} 的累计用量取中位数。",
        "sample_low": "过去 7 天仅有 {n} 天记录，至少需要 3 天才能对比。",
        "sample_zero": "过去 7 天没有记录，暂时无法对比。",
        "delta_eq": "持平",
        "delta_change": "{diff} ({pct})",
        "delta_base_zero": "{diff}",
        "cmd_label": "查看自己的数据",
        "copy": "复制命令",
        "copied": "已复制",
        "copy_fail": "请手动复制",
        "disclaimer": "仅统计带时间的用量记录。报告含具体时间和用量，分享前请检查内容。",
        "days": ["周一", "周二", "周三", "周四", "周五", "周六", "周日"],
        "days_full": ["星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日"],
        "inspector_idle": "悬停、点击或用方向键聚焦任意时段格子查看详情。",
        "cell_fmt": "{day} {h0}:00–{h1}:00 · {tokens} tokens · {calls} 次调用{peak}",
        "peak_suffix": " · 峰值",
    },
}

_TEMPLATE = """<!doctype html>
<html lang="__HTML_LANG__">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="color-scheme" content="dark">
<title>__TITLE__</title>
<style>
:root{
--bg:#060c17;--panel:#0b1526;--panel2:#0f1d33;--line:#1b2d48;--line-hi:#2c4a73;
--txt:#e6f0ff;--muted:#8aa2c4;--dim:#8aa2c4;
--c0:#0d182b;--c1:#0e333c;--c2:#115758;--c3:#18826f;--c4:#28b888;--c5:#4df5a8;
--accent:#4df5a8;--warn-bg:#2a1d08;--warn-line:#8c6218;--warn-txt:#ffd479;
--mono:ui-monospace,SFMono-Regular,Menlo,Monaco,Consolas,"Liberation Mono",monospace;
--sans:system-ui,-apple-system,"Segoe UI",Roboto,"PingFang SC","Microsoft YaHei",sans-serif;
}
*{box-sizing:border-box}
html,body{margin:0;padding:0;background:var(--bg);color:var(--txt);font-family:var(--sans);-webkit-text-size-adjust:100%}
body{min-height:100vh;line-height:1.45;background-image:radial-gradient(900px 420px at 18% -10%,#0f2744 0%,transparent 65%)}
.wrap{max-width:1160px;margin:0 auto;padding:16px 14px 28px;width:100%}
.demo-pill{font-family:var(--mono);font-weight:700;font-size:11px;letter-spacing:.06em;padding:2px 7px;border-radius:4px;color:var(--warn-txt);background:var(--warn-bg);border:1px solid var(--warn-line)}
.top{display:flex;flex-wrap:wrap;justify-content:space-between;align-items:flex-end;gap:12px;padding-bottom:12px;border-bottom:1px solid var(--line)}
.brand{display:flex;flex-wrap:wrap;align-items:center;gap:10px}
h1{margin:0;font-size:25px;font-weight:650;letter-spacing:-.01em;font-family:var(--mono)}
.sub{margin:3px 0 0;font-size:12.5px;color:var(--muted)}
.meta-row{display:flex;flex-wrap:wrap;align-items:center;gap:6px 10px;font-size:12px;color:var(--muted);font-family:var(--mono)}
.chip{padding:3px 8px;border:1px solid var(--line);border-radius:999px;background:var(--panel)}
.controls{display:flex;flex-wrap:wrap;align-items:center;gap:8px}
.seg{display:inline-flex;border:1px solid var(--line);border-radius:7px;overflow:hidden;background:var(--panel)}
.seg button{appearance:none;border:0;background:transparent;color:var(--muted);padding:6px 12px;font-size:12.5px;font-weight:600;cursor:pointer;font-family:inherit}
.seg button[aria-pressed="true"]{background:#143542;color:var(--accent);box-shadow:inset 0 0 0 1px #246b62}
.seg button:focus-visible,.cmd-btn:focus-visible,.cell:focus-visible{outline:2px solid var(--accent);outline-offset:1px}
.main{display:grid;grid-template-columns:minmax(0,1fr) 305px;gap:14px;margin-top:14px;align-items:start}
@media(max-width:920px){.main{grid-template-columns:minmax(0,1fr)}}
.card{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:14px;min-width:0}
.card-hd{display:flex;flex-wrap:wrap;justify-content:space-between;align-items:baseline;gap:6px 10px;margin-bottom:8px}
.card-title{margin:0;font-size:14px;font-weight:650;letter-spacing:.01em}
.hint{margin:0;font-size:12px;color:var(--muted)}
.kpis{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px;margin-bottom:10px}
.kpi{padding:8px 10px;border:1px solid var(--line);border-radius:8px;background:var(--panel2);min-width:0}
.kpi-lbl{font-size:11px;color:var(--muted)}
.kpi-val{font-family:var(--mono);font-size:21px;font-weight:650;margin-top:2px;overflow-wrap:anywhere}
.matrix-box{width:100%;min-width:0}
.matrix{display:grid;grid-template-columns:36px repeat(24,minmax(0,1fr));gap:2px;align-items:center;width:100%;user-select:none}
.h-lbl{font-family:var(--mono);font-size:9.5px;color:var(--dim);text-align:center;line-height:1.1;padding-bottom:2px}
.d-lbl{font-family:var(--mono);font-size:11px;color:var(--muted);padding-right:4px;white-space:nowrap}
.cell{appearance:none;border:1px solid rgba(140,185,225,.12);border-radius:3px;padding:0;margin:0;width:100%;aspect-ratio:1/1;min-height:13px;background:var(--c0);cursor:pointer;position:relative;display:block}
.cell[data-lv="1"]{background:var(--c1)}
.cell[data-lv="2"]{background:var(--c2)}
.cell[data-lv="3"]{background:var(--c3)}
.cell[data-lv="4"]{background:var(--c4)}
.cell[data-lv="5"]{background:var(--c5);border-color:#a5ffd6}
.cell[data-peak="1"]{box-shadow:0 0 0 1.5px #fff}
.cell:hover{border-color:var(--txt);z-index:2}
.inspector{margin-top:10px;padding:8px 10px;border:1px solid var(--line);border-radius:7px;background:var(--panel2);display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;gap:6px 10px;font-family:var(--mono);font-size:12px;min-height:36px}
.peak-line{color:var(--accent);font-size:11.5px}
.empty-note{margin:8px 0 0;padding:7px 10px;border:1px dashed var(--line-hi);border-radius:7px;font-size:12px;color:var(--muted)}
.legend{display:flex;align-items:center;gap:5px;font-family:var(--mono);font-size:11px;color:var(--muted)}
.sw{width:11px;height:11px;border-radius:2px;border:1px solid rgba(255,255,255,.14);display:inline-block}
.pace-sub{font-size:11.5px;color:var(--muted);font-family:var(--mono);margin:2px 0 10px}
.pace-rows{display:grid;gap:8px}
.pace-row{padding:9px 10px;border:1px solid var(--line);border-radius:8px;background:var(--panel2);display:flex;justify-content:space-between;align-items:baseline;gap:8px}
.pace-lbl{flex-shrink:0;font-size:12px;color:var(--muted)}
.pace-val{overflow-wrap:anywhere;text-align:right;font-family:var(--mono);font-size:15px;font-weight:650}
.bar-track{height:6px;background:#0a1322;border:1px solid var(--line);border-radius:999px;overflow:hidden;margin-top:5px}
.bar-fill{height:100%;background:linear-gradient(90deg,var(--c3),var(--c5));width:0%}
.pace-note{margin:10px 0 0;padding:8px 10px;border-radius:7px;border:1px solid var(--line);background:var(--panel2);font-size:12px;color:var(--muted)}
.cmd-card{margin-top:12px}
.cmd-box{display:flex;flex-wrap:wrap;align-items:center;gap:8px;margin-top:6px}
.cmd-code{flex:1 1 180px;min-width:0;padding:7px 9px;background:#060b14;border:1px solid var(--line);border-radius:6px;font-family:var(--mono);font-size:11.5px;color:#bfe7ff;overflow-wrap:anywhere}
.cmd-btn{appearance:none;border:1px solid var(--line-hi);background:#11263f;color:var(--txt);border-radius:6px;padding:7px 11px;font-size:12px;font-weight:600;cursor:pointer;white-space:nowrap}
.cmd-btn:hover{background:#173454}
.foot{margin-top:14px;padding-top:10px;border-top:1px solid var(--line);font-size:11.5px;color:var(--dim);display:flex;flex-wrap:wrap;justify-content:space-between;gap:8px}
@media(max-width:480px){
.chip:first-child{display:none}
.meta-row{font-size:10px;gap:5px}
.kpi-val{font-size:17px}
.wrap{padding:12px 8px 22px}
.card{padding:10px 8px}
h1{font-size:18px}
.matrix{grid-template-columns:26px repeat(24,minmax(0,1fr));gap:1px}
.d-lbl{font-size:9.5px;padding-right:2px}
.h-lbl{font-size:8px}
.h-lbl[data-odd="1"]{visibility:hidden}
.cell{min-height:23px;border-radius:2px}
}
</style>
</head>
<body>
<div class="wrap">
<header class="top">
  <div>
    <div class="brand">
      <h1>__TITLE__</h1>
      __DEMO_CHIP__
    </div>
    <p class="sub">__SUBTITLE__</p>
  </div>
  <div class="controls">
    <div class="meta-row">
      <span class="chip">__WINDOW_TEXT__</span>
      <span class="chip">__ACTIVE_TEXT__</span>
      <span class="chip">__AS_OF_LABEL__ __AS_OF__</span>
    </div>
    <div class="seg" role="group" aria-label="__METRIC_GROUP__">
      <button type="button" id="btn-tokens" data-metric="tokens" aria-pressed="true">__TOKENS_LBL__</button>
      <button type="button" id="btn-calls" data-metric="calls" aria-pressed="false">__CALLS_LBL__</button>
    </div>
  </div>
</header>

<main class="main">
  <section class="card" aria-labelledby="matrix-h">
    <div class="card-hd">
      <div>
        <h2 class="card-title" id="matrix-h">__MATRIX_TITLE__</h2>
        <p class="hint">__MATRIX_HINT__</p>
      </div>
      <div class="legend" aria-hidden="true">
        <span>__LEGEND_LOW__</span>
        <span class="sw" style="background:var(--c0)"></span>
        <span class="sw" style="background:var(--c1)"></span>
        <span class="sw" style="background:var(--c2)"></span>
        <span class="sw" style="background:var(--c3)"></span>
        <span class="sw" style="background:var(--c4)"></span>
        <span class="sw" style="background:var(--c5)"></span>
        <span>__LEGEND_HIGH__</span>
      </div>
    </div>

    <div class="kpis">
      <div class="kpi">
        <div class="kpi-lbl">__TOTAL_TOKENS_LBL__</div>
        <div class="kpi-val" id="kpi-tokens">__TOTAL_TOKENS_VAL__</div>
      </div>
      <div class="kpi">
        <div class="kpi-lbl">__TOTAL_CALLS_LBL__</div>
        <div class="kpi-val" id="kpi-calls">__TOTAL_CALLS_VAL__</div>
      </div>
    </div>

    <div class="matrix-box">
      <div class="matrix" id="matrix" role="grid" aria-labelledby="matrix-h">__MATRIX_CELLS__</div>
    </div>

    __EMPTY_BLOCK__

    <div class="inspector" aria-live="polite">
      <span id="cell-readout">__INSPECTOR_IDLE__</span>
      <span class="peak-line" id="peak-readout">__INITIAL_PEAK__</span>
    </div>
  </section>

  <aside>
    <section class="card" aria-labelledby="pace-h">
      <h2 class="card-title" id="pace-h">__PACE_TITLE__</h2>
      <p class="pace-sub">__PACE_CUTOFF__</p>
      <div class="pace-rows">
        <div>
          <div class="pace-row">
            <span class="pace-lbl">__TODAY_LBL__</span>
            <span class="pace-val" id="pace-today">__INIT_TODAY__</span>
          </div>
          <div class="bar-track" aria-hidden="true"><div class="bar-fill" id="bar-today"></div></div>
        </div>
        <div>
          <div class="pace-row">
            <span class="pace-lbl">__MEDIAN_LBL__</span>
            <span class="pace-val" id="pace-median">__INIT_MEDIAN__</span>
          </div>
          <div class="bar-track" aria-hidden="true"><div class="bar-fill" id="bar-median"></div></div>
        </div>
        <div class="pace-row">
          <span class="pace-lbl">__DELTA_LBL__</span>
          <span class="pace-val" id="pace-delta">__INIT_DELTA__</span>
        </div>
      </div>
      <p class="pace-note" id="pace-note">__SAMPLE_NOTE__</p>
    </section>

    <section class="card cmd-card" aria-labelledby="cmd-h">
      <h2 class="card-title" id="cmd-h">__CMD_LABEL__</h2>
      <div class="cmd-box">
        <code class="cmd-code" id="cli-cmd">__CMD__</code>
        <button type="button" class="cmd-btn" id="copy-btn">__COPY_LBL__</button>
      </div>
    </section>
  </aside>
</main>

<footer class="foot">
  <span>__DISCLAIMER__</span>
</footer>
</div>
<script id="pulse-data" type="application/json">__JSON_PAYLOAD__</script>
<script>
(function(){
"use strict";
var el=document.getElementById("pulse-data");
if(!el)return;
var D=JSON.parse(el.textContent);
var metric="tokens";
var activeIdx=-1;
var cells=Array.prototype.slice.call(document.querySelectorAll(".cell"));
var btnT=document.getElementById("btn-tokens");
var btnC=document.getElementById("btn-calls");
var readout=document.getElementById("cell-readout");
var peakOut=document.getElementById("peak-readout");
var pToday=document.getElementById("pace-today");
var pMed=document.getElementById("pace-median");
var pDelta=document.getElementById("pace-delta");
var bToday=document.getElementById("bar-today");
var bMed=document.getElementById("bar-median");

function fmtInt(n){
  if(n===null||n===undefined)return D.t.na;
  return Number(n).toLocaleString(D.locale);
}
function pad2(n){return n<10?"0"+n:""+n;}
function level(v,maxV){
  if(v<=0||maxV<=0)return 0;
  if(v>=maxV)return 5;
  var r=Math.sqrt(v/maxV);
  if(r<.28)return 1;
  if(r<.52)return 2;
  if(r<.76)return 3;
  return 4;
}
function cellText(d,h,isPeak){
  var cell=D.grid[d][h];
  var s=D.t.cell_fmt;
  return s.replace("{day}",D.t.days_full[d])
    .replace("{h0}",pad2(h))
    .replace("{h1}",pad2((h+1)%24))
    .replace("{tokens}",fmtInt(cell.tokens))
    .replace("{calls}",fmtInt(cell.calls))
    .replace("{peak}",isPeak?D.t.peak_suffix:"");
}
function updatePace(){
  var isT=metric==="tokens";
  var today=isT?D.pace.today_tokens:D.pace.today_calls;
  var med=isT?D.pace.median_tokens:D.pace.median_calls;
  var ok=D.pace.sample_days>=3&&med!==null&&med!==undefined;
  pToday.textContent=fmtInt(today);
  if(!ok){
    pMed.textContent=D.t.na;
    pDelta.textContent=D.t.na;
    bToday.style.width=today>0?"100%":"0%";
    bMed.style.width="0%";
    return;
  }
  pMed.textContent=fmtInt(med);
  var mx=Math.max(today,med,1);
  bToday.style.width=(today<=0?0:Math.min(100,Math.round(today/mx*100)))+"%";
  bMed.style.width=(med<=0?0:Math.min(100,Math.round(med/mx*100)))+"%";
  var diff=today-med;
  if(diff===0){
    pDelta.textContent=D.t.delta_eq;
  }else if(med===0){
    pDelta.textContent=D.t.delta_base_zero.replace("{diff}","+"+fmtInt(diff));
  }else{
    var sign=diff>0?"+":"-";
    var pct=sign+Math.round(Math.abs(diff)/med*100)+"%";
    var tpl=D.t.delta_change;
    pDelta.textContent=tpl.replace("{diff}",sign+fmtInt(Math.abs(diff))).replace("{pct}",pct);
  }
}
function renderMetric(){
  var maxV=0,pD=-1,pH=-1;
  for(var d=0;d<7;d++){
    for(var h=0;h<24;h++){
      var v=D.grid[d][h][metric];
      if(v>maxV){maxV=v;pD=d;pH=h;}
    }
  }
  for(var i=0;i<cells.length;i++){
    var c=cells[i];
    var cd=Number(c.getAttribute("data-d"));
    var ch=Number(c.getAttribute("data-h"));
    var val=D.grid[cd][ch][metric];
    var isP=maxV>0&&cd===pD&&ch===pH;
    c.setAttribute("data-lv",String(level(val,maxV)));
    c.setAttribute("data-peak",isP?"1":"0");
    var lbl=cellText(cd,ch,isP);
    c.setAttribute("aria-label",lbl);
    c.setAttribute("title",lbl);
  }
  if(maxV>0){
    if(activeIdx<0)selectCell(pD*24+pH,false);
    peakOut.textContent=D.t.peak_tag+": "+D.t.days[pD]+" "+pad2(pH)+":00 ("+fmtInt(maxV)+")";
  }else{
    peakOut.textContent=D.t.no_peak;
  }
  if(activeIdx>=0&&cells[activeIdx]){
    var ac=cells[activeIdx];
    readout.textContent=ac.getAttribute("aria-label")||D.t.inspector_idle;
  }
  updatePace();
}
function selectCell(idx,focusIt){
  if(idx<0||idx>=cells.length)return;
  cells[Math.max(0,activeIdx)].setAttribute("tabindex","-1");
  activeIdx=idx;
  var c=cells[idx];
  c.setAttribute("tabindex","0");
  if(focusIt)c.focus();
  readout.textContent=c.getAttribute("aria-label")||"";
}
for(var i=0;i<cells.length;i++){
  (function(idx){
    var c=cells[idx];
    c.addEventListener("mouseenter",function(){
      readout.textContent=c.getAttribute("aria-label")||"";
    });
    c.addEventListener("focus",function(){selectCell(idx,false);});
    c.addEventListener("click",function(){selectCell(idx,false);});
    c.addEventListener("keydown",function(ev){
      var row=Math.floor(idx/24),col=idx%24,nr=row,nc=col;
      if(ev.key==="ArrowRight")nc=(col+1)%24;
      else if(ev.key==="ArrowLeft")nc=(col+23)%24;
      else if(ev.key==="ArrowDown")nr=(row+1)%7;
      else if(ev.key==="ArrowUp")nr=(row+6)%7;
      else if(ev.key==="Home")nc=0;
      else if(ev.key==="End")nc=23;
      else return;
      ev.preventDefault();
      selectCell(nr*24+nc,true);
    });
  })(i);
}
function setMetric(m){
  metric=m;
  btnT.setAttribute("aria-pressed",m==="tokens"?"true":"false");
  btnC.setAttribute("aria-pressed",m==="calls"?"true":"false");
  renderMetric();
}
btnT.addEventListener("click",function(){setMetric("tokens");});
btnC.addEventListener("click",function(){setMetric("calls");});

var copyBtn=document.getElementById("copy-btn");
var cmdEl=document.getElementById("cli-cmd");
if(copyBtn&&cmdEl){
  copyBtn.addEventListener("click",function(){
    var txt=D.cmd;
    function done(ok){
      copyBtn.textContent=ok?D.t.copied:D.t.copy_fail;
      setTimeout(function(){copyBtn.textContent=D.t.copy;},1800);
    }
    if(navigator.clipboard&&navigator.clipboard.writeText){
      navigator.clipboard.writeText(txt).then(function(){done(true);},function(){fallback();});
    }else{fallback();}
    function fallback(){
      try{
        var ta=document.createElement("textarea");
        ta.value=txt;
        ta.setAttribute("readonly","readonly");
        ta.style.position="fixed";
        ta.style.opacity="0";
        document.body.appendChild(ta);
        ta.select();
        var ok=document.execCommand("copy");
        document.body.removeChild(ta);
        done(Boolean(ok));
      }catch(_e){done(false);}
    }
  });
}
renderMetric();
})();
</script>
</body>
</html>
"""


def _safe_json(data: Mapping[str, Any]) -> str:
    raw = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    return (
        raw.replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


def _extract_hhmm(as_of: str) -> str:
    if "T" in as_of:
        time_part = as_of.split("T", 1)[1]
        if len(time_part) >= 5 and time_part[2] == ":":
            return time_part[:5]
    return as_of[-5:] if len(as_of) >= 5 else as_of


def _level(val: int, max_val: int) -> int:
    if val <= 0 or max_val <= 0:
        return 0
    if val >= max_val:
        return 5
    ratio = (val / max_val) ** 0.5
    if ratio < 0.28:
        return 1
    if ratio < 0.52:
        return 2
    if ratio < 0.76:
        return 3
    return 4


def _normalize_grid(raw_grid: Any) -> list[list[dict[str, int]]]:
    rows: list[list[dict[str, int]]] = []
    seq = list(raw_grid) if isinstance(raw_grid, (list, tuple)) else []
    for d in range(7):
        row_src = seq[d] if d < len(seq) and isinstance(seq[d], (list, tuple)) else []
        cols: list[dict[str, int]] = []
        for h in range(24):
            cell = row_src[h] if h < len(row_src) and isinstance(row_src[h], Mapping) else {}
            tok = cell.get("tokens", 0)
            cal = cell.get("calls", 0)
            cols.append(
                {
                    "tokens": int(tok) if isinstance(tok, int) and not isinstance(tok, bool) else 0,
                    "calls": int(cal) if isinstance(cal, int) and not isinstance(cal, bool) else 0,
                }
            )
        rows.append(cols)
    return rows


def render_html(report: Mapping[str, Any], lang: str = "en") -> str:
    """Render a self-contained offline interactive HTML heatmap from a Pulse report dict."""
    code = "zh" if str(lang).lower().startswith("zh") else "en"
    tr = _I18N[code]
    esc = html.escape

    demo = bool(report.get("demo", False))
    days = int(report.get("days", 28))
    as_of = str(report.get("as_of", ""))
    hhmm = _extract_hhmm(as_of)
    total_tokens = int(report.get("tokens", 0))
    total_calls = int(report.get("calls", 0))
    active_days = int(report.get("active_days", 0))
    grid = _normalize_grid(report.get("grid"))

    pace_in = report.get("pace")
    pace_map = pace_in if isinstance(pace_in, Mapping) else {}
    today_tokens = int(pace_map.get("today_tokens", 0))
    today_calls = int(pace_map.get("today_calls", 0))
    sample_days = int(pace_map.get("sample_days", 0))
    raw_med_tok = pace_map.get("median_tokens", None)
    raw_med_cal = pace_map.get("median_calls", None)
    median_tokens = (
        raw_med_tok
        if sample_days >= 3 and isinstance(raw_med_tok, (int, float)) and not isinstance(raw_med_tok, bool)
        else None
    )
    median_calls = (
        raw_med_cal
        if sample_days >= 3 and isinstance(raw_med_cal, (int, float)) and not isinstance(raw_med_cal, bool)
        else None
    )

    max_tok = 0
    peak_d, peak_h = -1, -1
    for d in range(7):
        for h in range(24):
            val = grid[d][h]["tokens"]
            if val > max_tok:
                max_tok = val
                peak_d, peak_h = d, h

    cells_html: list[str] = ['<span class="h-lbl" aria-hidden="true"></span>']
    for h in range(24):
        lbl = f"{h:02d}" if h % 3 == 0 else "·"
        odd = "1" if h % 3 != 0 else "0"
        cells_html.append(f'<span class="h-lbl" data-odd="{odd}" aria-hidden="true">{lbl}</span>')

    for d in range(7):
        day_short = esc(tr["days"][d])
        cells_html.append(f'<span class="d-lbl" aria-hidden="true">{day_short}</span>')
        for h in range(24):
            cell = grid[d][h]
            is_peak = max_tok > 0 and d == peak_d and h == peak_h
            lv = _level(cell["tokens"], max_tok)
            tab = "0" if (d == 0 and h == 0) else "-1"
            aria = tr["cell_fmt"].format(
                day=tr["days_full"][d],
                h0=f"{h:02d}",
                h1=f"{(h + 1) % 24:02d}",
                tokens=f"{cell['tokens']:,}",
                calls=f"{cell['calls']:,}",
                peak=tr["peak_suffix"] if is_peak else "",
            )
            esc_aria = esc(aria, quote=True)
            cells_html.append(
                f'<button type="button" role="gridcell" class="cell" '
                f'tabindex="{tab}" data-d="{d}" data-h="{h}" '
                f'data-lv="{lv}" data-peak="{"1" if is_peak else "0"}" '
                f'aria-label="{esc_aria}" title="{esc_aria}"></button>'
            )

    if max_tok > 0:
        init_peak = f"{tr['peak_tag']}: {tr['days'][peak_d]} {peak_h:02d}:00 ({max_tok:,})"
    else:
        init_peak = tr["no_peak"]

    if sample_days >= 3 and median_tokens is not None:
        sample_note = tr["sample_ok"].format(n=sample_days, hhmm=hhmm)
        init_median = f"{median_tokens:,}"
        diff = today_tokens - median_tokens
        if diff == 0:
            init_delta = tr["delta_eq"]
        elif median_tokens == 0:
            init_delta = tr["delta_base_zero"].format(diff=f"+{diff:,}")
        else:
            sign = "+" if diff > 0 else "-"
            pct = f"{sign}{round(abs(diff) / median_tokens * 100)}%"
            tpl = tr["delta_change"]
            init_delta = tpl.format(diff=f"{sign}{abs(diff):,}", pct=pct)
    else:
        init_median = tr["na"]
        init_delta = tr["na"]
        if sample_days <= 0:
            sample_note = tr["sample_zero"]
        else:
            sample_note = tr["sample_low"].format(n=sample_days)

    demo_chip = f'<span class="demo-pill">{esc(tr["demo_badge"])}</span>' if demo else ""
    empty_block = (
        f'<p class="empty-note">{esc(tr["empty_window"])}</p>'
        if active_days == 0 and total_tokens == 0 and total_calls == 0
        else ""
    )

    cmd = _CMD + (" --lang zh" if code == "zh" else "")
    payload = {
        "locale": "zh-CN" if code == "zh" else "en-US",
        "cmd": cmd,
        "demo": demo,
        "days": days,
        "as_of": as_of,
        "tokens": total_tokens,
        "calls": total_calls,
        "active_days": active_days,
        "grid": grid,
        "pace": {
            "today_tokens": today_tokens,
            "today_calls": today_calls,
            "sample_days": sample_days,
            "median_tokens": median_tokens,
            "median_calls": median_calls,
        },
        "t": {
            "tokens": tr["tokens"],
            "calls": tr["calls"],
            "na": tr["na"],
            "peak_tag": tr["peak_tag"],
            "no_peak": tr["no_peak"],
            "peak_suffix": tr["peak_suffix"],
            "cell_fmt": tr["cell_fmt"],
            "inspector_idle": tr["inspector_idle"],
            "days": tr["days"],
            "days_full": tr["days_full"],
            "delta_eq": tr["delta_eq"],
            "delta_change": tr["delta_change"],
            "delta_base_zero": tr["delta_base_zero"],
            "copy": tr["copy"],
            "copied": tr["copied"],
            "copy_fail": tr["copy_fail"],
        },
    }

    replacements = {
        "__HTML_LANG__": esc(tr["html_lang"], quote=True),
        "__TITLE__": esc(tr["title"]),
        "__SUBTITLE__": esc(tr["subtitle"]),
        "__DEMO_CHIP__": demo_chip,
        "__WINDOW_TEXT__": esc(tr["window_fmt"].format(days=days)),
        "__ACTIVE_TEXT__": esc(tr["active_fmt"].format(active=active_days, days=days)),
        "__AS_OF_LABEL__": esc(tr["as_of"]),
        "__AS_OF__": esc(as_of.replace("T", " ")),
        "__METRIC_GROUP__": esc(tr["metric_group"], quote=True),
        "__TOKENS_LBL__": esc(tr["tokens"]),
        "__CALLS_LBL__": esc(tr["calls"]),
        "__MATRIX_TITLE__": esc(tr["matrix_title"]),
        "__MATRIX_HINT__": esc(tr["matrix_hint"]),
        "__LEGEND_LOW__": esc(tr["legend_low"]),
        "__LEGEND_HIGH__": esc(tr["legend_high"]),
        "__TOTAL_TOKENS_LBL__": esc(tr["total_tokens"]),
        "__TOTAL_TOKENS_VAL__": esc(f"{total_tokens:,}"),
        "__TOTAL_CALLS_LBL__": esc(tr["total_calls"]),
        "__TOTAL_CALLS_VAL__": esc(f"{total_calls:,}"),
        "__MATRIX_CELLS__": "".join(cells_html),
        "__EMPTY_BLOCK__": empty_block,
        "__INSPECTOR_IDLE__": esc(tr["inspector_idle"]),
        "__INITIAL_PEAK__": esc(init_peak),
        "__PACE_TITLE__": esc(tr["pace_title"]),
        "__PACE_CUTOFF__": esc(tr["pace_cutoff"].format(hhmm=hhmm)),
        "__TODAY_LBL__": esc(tr["today_label"]),
        "__MEDIAN_LBL__": esc(tr["median_label"]),
        "__DELTA_LBL__": esc(tr["delta_label"]),
        "__INIT_TODAY__": esc(f"{today_tokens:,}"),
        "__INIT_MEDIAN__": esc(init_median),
        "__INIT_DELTA__": esc(init_delta),
        "__SAMPLE_NOTE__": esc(sample_note),
        "__CMD_LABEL__": esc(tr["cmd_label"]),
        "__CMD__": esc(cmd),
        "__COPY_LBL__": esc(tr["copy"]),
        "__DISCLAIMER__": esc(tr["disclaimer"]),
        "__JSON_PAYLOAD__": _safe_json(payload),
    }

    out = _TEMPLATE
    for key, val in replacements.items():
        out = out.replace(key, val)
    return out
