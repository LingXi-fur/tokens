/* ===== #107 Spec A: Bento Commander + Concentric Dual Rings + Storage Bar =====
   Classic offline script loaded right after dashboard.js.
   Reuses DATA, CostCore, costPrices, effectiveHiddenSources, dashboardLanguage,
   and modal openers from dashboard.js so every metric has zero caliber drift. */
(function () {
  'use strict';
  if (!document.getElementById('bento-view')) return;

  const TOOL_ORDER = ['claude', 'antigravity', 'gemini', 'opencode', 'codex'];
  const TOOL_ICONS = {
    claude: '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"><path d="M11.6 4.4A5 5 0 1 0 11.6 11.6"/></svg>',
    antigravity: '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round"><path d="M8 2.4L13.2 13H2.8L8 2.4Z"/><path d="M5.4 10.2h5.2"/></svg>',
    gemini: '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round"><path d="M8 2.2L9.7 6.3L13.8 8L9.7 9.7L8 13.8L6.3 9.7L2.2 8L6.3 6.3L8 2.2Z"/></svg>',
    opencode: '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5"><circle cx="8" cy="8" r="5"/><circle cx="8" cy="8" r="1.6" fill="currentColor" stroke="none"/></svg>',
    codex: '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"><path d="M4 4l8 8M12 4l-8 8"/></svg>',
    ccr: '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><circle cx="3.5" cy="8" r="1.4"/><circle cx="12.5" cy="4.2" r="1.4"/><circle cx="12.5" cy="11.8" r="1.4"/><path d="M4.9 7.6L11.1 4.6M4.9 8.4L11.1 11.4"/></svg>',
    other: '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5"><rect x="3.5" y="3.5" width="9" height="9" rx="2.5"/></svg>',
  };

  const MOUNTAIN_STORAGE_KEY = 'tk-mountain-v1';
  let savedMountainPref = false;
  try { savedMountainPref = localStorage.getItem(MOUNTAIN_STORAGE_KEY) === '1'; } catch (_) {}

  const bentoState = {
    range: '7d',
    rangeInitialized: false,
    metric: 'cost', // 'cost' | 'tokens'
    mountainPref: savedMountainPref,
    toolFilter: null,
    showInactive: false,
    hoverIdx: null,
    lockedIdx: null,
    expandedModel: null,
    ringsAnimated: false,
    lastReelStr: '',
    entranceDone: false,
  };

  let currentAgg = null;
  let prevAgg = null;
  let todayAgg = null;
  let allToolsAgg = null;
  let active7dSet = new Set();
  let inactiveTools = [];
  let chartGeom = { pts: [], padL: 0, padR: 0, padT: 0, padB: 0, plotW: 0, plotH: 0 };

  // Token Mountain 2.5D runtime state (no persistent animation loop)
  const terrainCamera = {
    yaw: (typeof TerrainCore !== 'undefined' && TerrainCore.DEFAULT_CAMERA) ? TerrainCore.DEFAULT_CAMERA.yaw : -0.055,
    pitch: (typeof TerrainCore !== 'undefined' && TerrainCore.DEFAULT_CAMERA) ? TerrainCore.DEFAULT_CAMERA.pitch : 0.31,
  };
  let terrainCameraMoved = false;
  let terrainGridCache = { dailyRef: null, metric: '', len: -1, grid: null };
  let terrainGeom = { mainCrestPts: [], peakPoint: null, activePoint: null, staticVantage: false };
  let terrainProgress = 1;
  let terrainGrowRaf = 0;
  let terrainDragRaf = 0;
  let lastRenderedMountain = false;
  let terrainMetrics = { lastRenderMs: 0, firstFrameMs: 0, frameCount: 0 };

  function isReducedMotion() {
    return (
      (typeof window.matchMedia === 'function' && window.matchMedia('(prefers-reduced-motion: reduce)').matches) ||
      document.documentElement.getAttribute('data-motion') === 'off'
    );
  }

  function isMountainActive() {
    return bentoState.range === 'all' && bentoState.mountainPref && typeof TerrainCore !== 'undefined';
  }

  function cancelTerrainGrowth() {
    if (terrainGrowRaf) {
      cancelAnimationFrame(terrainGrowRaf);
      terrainGrowRaf = 0;
    }
  }

  function startTerrainGrowth() {
    cancelTerrainGrowth();
    if (!isMountainActive()) {
      terrainProgress = 1;
      return;
    }
    if (isReducedMotion()) {
      terrainProgress = 1;
      drawBentoChart();
      return;
    }
    terrainProgress = 0.22;
    drawBentoChart();
    const startTs = performance.now();
    const duration = 440;
    const step = now => {
      terrainGrowRaf = 0;
      if (!isMountainActive() || isReducedMotion()) {
        terrainProgress = 1;
        drawBentoChart();
        return;
      }
      const t = Math.min(1, (now - startTs) / duration);
      const eased = 1 - Math.pow(1 - t, 3);
      terrainProgress = 0.22 + 0.78 * eased;
      drawBentoChart();
      if (t < 1) {
        terrainGrowRaf = requestAnimationFrame(step);
      } else {
        terrainProgress = 1;
      }
    };
    terrainGrowRaf = requestAnimationFrame(step);
  }

  function resetTerrainCamera(redraw) {
    if (typeof TerrainCore === 'undefined') return;
    terrainCamera.yaw = TerrainCore.DEFAULT_CAMERA.yaw;
    terrainCamera.pitch = TerrainCore.DEFAULT_CAMERA.pitch;
    terrainCameraMoved = false;
    syncMountainControlsUI();
    if (redraw !== false) drawBentoChart();
  }

  function isEffectiveDarkTheme() {
    const attr = document.documentElement.getAttribute('data-theme');
    if (attr === 'light') return false;
    if (attr === 'dark') return true;
    return !(typeof window.matchMedia === 'function' && window.matchMedia('(prefers-color-scheme: light)').matches);
  }

  function announceChartDay(idx) {
    const liveEl = document.getElementById('bento-chart-live');
    if (!liveEl || !currentAgg) return;
    const en = isEn();
    if (idx === null || idx === undefined || !currentAgg.daily[idx]) {
      liveEl.textContent = en ? 'Returned to range overview' : '已返回时间范围总览';
      return;
    }
    const d = currentAgg.daily[idx];
    const useCost = bentoState.metric === 'cost' && currentAgg.hasPricedCost;
    const primary = useCost ? fmtScaledCost(d.costScaled) : (en ? `${fmtTokensCompact(d.tokens)} tokens` : `${fmtTokensCompact(d.tokens)} Token`);
    const secondary = useCost
      ? (en ? `${fmtTokensCompact(d.tokens)} tokens` : `${fmtTokensCompact(d.tokens)} Token`)
      : (currentAgg.hasPricedCost ? fmtScaledCost(d.costScaled) : '');
    const secPart = secondary ? (en ? `, ${secondary}` : `，${secondary}`) : '';
    liveEl.textContent = en
      ? `${d.date}: ${primary}${secPart}, ${fmtInt(d.calls)} calls`
      : `${d.date}：${primary}${secPart}，${fmtInt(d.calls)} 次调用`;
    const leader = document.getElementById('day-leader');
    if (leader && !leader.hidden) liveEl.textContent += ' · ' + leader.innerText.replace(/\s+/g, ' ');
    const delta = document.getElementById('day-delta');
    if (!isMountainActive() && delta?.textContent) liveEl.textContent += ' · ' + delta.textContent;
  }

  function syncMountainControlsUI() {
    const en = isEn();
    const toggleBtn = document.getElementById('bento-mountain-toggle');
    const toggleLbl = document.getElementById('bento-mountain-toggle-label');
    const resetBtn = document.getElementById('bento-mountain-reset');
    const stage = document.getElementById('bento-chart-stage');
    const hintEl = document.getElementById('bento-chart-hint');

    const showToggle = bentoState.range === 'all' && typeof TerrainCore !== 'undefined';
    const active = isMountainActive();
    const rectW = stage ? stage.getBoundingClientRect().width : 0;
    const staticVantage = rectW > 0 ? rectW < 540 : (window.innerWidth < 640);

    if (toggleBtn) {
      toggleBtn.hidden = !showToggle;
      toggleBtn.setAttribute('aria-pressed', String(active));
      const aria = en ? 'Toggle Token Mountain view (All-time range)' : '切换 Token 山境视图（仅全部时间范围）';
      toggleBtn.setAttribute('aria-label', aria);
      toggleBtn.setAttribute('title', aria);
    }
    if (toggleLbl) {
      toggleLbl.textContent = en ? 'Mountain' : '山境';
    }
    if (resetBtn) {
      resetBtn.textContent = en ? 'Reset view' : '重置视角';
      resetBtn.hidden = !(active && terrainCameraMoved && !staticVantage);
    }
    if (stage) {
      stage.classList.toggle('is-mountain', active);
      stage.classList.toggle('is-static-vantage', active && staticVantage);
      if (active) {
        stage.setAttribute('aria-label', staticVantage
          ? (en
              ? 'Token Mountain terrain. Tap or use Left and Right arrow keys to inspect a day, Escape to reset.'
              : 'Token 山境地形图，点按或使用左右方向键逐日查看，按 Esc 返回总览')
          : (en
              ? 'Token Mountain 2.5D terrain. Drag to orbit, use Left and Right arrow keys to inspect a day, Escape to reset.'
              : 'Token 山境 2.5D 地形图，拖拽可调整观测角度，使用左右方向键逐日查看，按 Esc 返回总览'));
      } else {
        stage.setAttribute('aria-label', en
          ? 'Daily trend chart. Use Left and Right arrow keys to inspect a day, Escape to reset.'
          : '每日趋势图，使用左右方向键查看单日，按 Esc 返回总览');
      }
    }
    if (hintEl) {
      if (active) {
        hintEl.textContent = staticVantage
          ? (en ? 'Static mountain vantage · Tap or arrow keys to inspect' : '静态山境视角 · 点按或方向键查看单日')
          : (en ? 'Drag to orbit · Hover or arrow keys to inspect' : '拖拽旋转视角 · 悬停或方向键逐日查看');
      } else {
        hintEl.textContent = en
          ? 'Hover or use arrow keys to scrub daily values'
          : '滑动或使用方向键刷选单日，上方数字实时同步';
      }
    }
  }

  function isEn() {
    return typeof dashboardLanguage !== 'undefined' && dashboardLanguage === 'en';
  }

  function sourceLabel(src) {
    if (typeof costSourceLabel === 'function') {
      const lbl = costSourceLabel(src);
      if (lbl) return lbl;
    }
    const fallback = { claude: 'Claude Code', antigravity: 'Antigravity', gemini: 'Gemini CLI', opencode: 'OpenCode', codex: 'Codex', ccr: 'Claude Code Router' };
    return fallback[src] || src || '—';
  }

  function fmtTokensCompact(n) {
    const v = Number(n) || 0;
    if (v >= 1e9) return (v / 1e9).toFixed(2) + 'B';
    if (v >= 1e6) return (v / 1e6).toFixed(2) + 'M';
    if (v >= 1e3) return (v / 1e3).toFixed(1) + 'K';
    return Math.round(v).toLocaleString('en-US');
  }

  function fmtInt(n) {
    return Math.round(Number(n) || 0).toLocaleString('en-US');
  }

  function currencySym() {
    const cur = (typeof costPrices !== 'undefined' && costPrices && costPrices.currency) || 'USD';
    return cur === 'CNY' ? '¥' : '$';
  }

  function fmtScaledCost(scaled) {
    const cur = (typeof costPrices !== 'undefined' && costPrices && costPrices.currency) || 'USD';
    if (typeof CostCore !== 'undefined' && typeof CostCore.moneyText === 'function') {
      return CostCore.moneyText(scaled || 0n, cur, false);
    }
    const n = Number(scaled || 0n) / 1e12;
    return currencySym() + n.toFixed(2);
  }

  function fmtFloatCost(n) {
    const sym = currencySym();
    const v = Number(n) || 0;
    if (v > 0 && v < 0.01) return sym + '<0.01';
    if (v >= 1000) return sym + v.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
    return sym + v.toFixed(2);
  }

  function shiftIsoDay(iso, deltaDays) {
    const parts = String(iso || '').split('-').map(Number);
    if (parts.length !== 3 || parts.some(isNaN)) return iso;
    const d = new Date(Date.UTC(parts[0], parts[1] - 1, parts[2] + deltaDays));
    return d.toISOString().slice(0, 10);
  }

  function allReportDays() {
    const rows = (typeof effectiveGranRows === 'function' ? effectiveGranRows('day') : (DATA.day || [])) || [];
    const days = rows.map(r => r && r.period).filter(d => typeof d === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(d)).sort();
    return days;
  }

  function anchorDay() {
    const days = allReportDays();
    if (DATA && DATA.range && typeof DATA.range.until === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(DATA.range.until)) {
      return DATA.range.until;
    }
    return days.length ? days[days.length - 1] : '';
  }

  function continuousDayRange(since, until) {
    if (!since || !until || since > until) return [];
    if (typeof InsightCore !== 'undefined' && typeof InsightCore.continuousDays === 'function') {
      return InsightCore.continuousDays(since, until);
    }
    const out = [];
    let cur = since;
    for (let i = 0; i < 4000 && cur <= until; i++) {
      out.push(cur);
      cur = shiftIsoDay(cur, 1);
    }
    return out;
  }

  function availableToolIds() {
    const hidden = typeof effectiveHiddenSources === 'function' ? effectiveHiddenSources() : new Set();
    const fromData = new Set();
    if (Array.isArray(DATA.source)) DATA.source.forEach(s => fromData.add(s));
    if (DATA.cost && Array.isArray(DATA.cost.models)) {
      DATA.cost.models.forEach(m => { if (m && m.source) fromData.add(m.source); });
    }
    if (DATA.quota && Array.isArray(DATA.quota.entries)) {
      DATA.quota.entries.forEach(e => { if (e && e.source) fromData.add(e.source); });
    }
    const ordered = [];
    TOOL_ORDER.forEach(s => { if (fromData.has(s) && !hidden.has(s)) ordered.push(s); });
    [...fromData].sort().forEach(s => { if (!ordered.includes(s) && !hidden.has(s)) ordered.push(s); });
    return ordered;
  }

  function computeActive7dTools() {
    const until = anchorDay();
    const since7 = until ? shiftIsoDay(until, -6) : '';
    const active = new Set();
    const cost = DATA.cost;
    if (cost && Array.isArray(cost.rows) && Array.isArray(cost.models) && since7) {
      for (let i = 0; i < cost.rows.length; i++) {
        const row = cost.rows[i];
        const day = row[0];
        if (day < since7 || day > until) continue;
        const m = cost.models[row[1]];
        if (m && m.source && (row[3] > 0 || (Array.isArray(row[2]) && row[2].some(v => v > 0)))) {
          active.add(m.source);
        }
      }
    }
    const allTools = availableToolIds();
    // If no tool has 7d activity (historical snapshot), treat all tools as active so screen isn't empty
    if (active.size === 0) allTools.forEach(s => active.add(s));
    active7dSet = active;
    inactiveTools = allTools.filter(s => !active.has(s));
  }

  function chooseInitialRange() {
    if (bentoState.rangeInitialized) return;
    bentoState.rangeInitialized = true;
    const days = allReportDays();
    if (!days.length) { bentoState.range = 'all'; return; }
    const until = anchorDay();
    const since7 = shiftIsoDay(until, -6);
    const has7d = days.some(d => d >= since7 && d <= until);
    if (!has7d || days.length <= 1) {
      bentoState.range = 'all';
    } else {
      bentoState.range = '7d';
    }
  }

  function sliceRangeDays(rangeKey) {
    const days = allReportDays();
    const until = anchorDay();
    if (!days.length || !until) return { currDays: [], prevDays: [] };
    if (rangeKey === 'today') {
      return { currDays: [until], prevDays: [shiftIsoDay(until, -1)] };
    }
    if (rangeKey === '7d') {
      const curr = continuousDayRange(shiftIsoDay(until, -6), until);
      const prev = continuousDayRange(shiftIsoDay(until, -13), shiftIsoDay(until, -7));
      return { currDays: curr, prevDays: prev };
    }
    if (rangeKey === '30d') {
      const curr = continuousDayRange(shiftIsoDay(until, -29), until);
      const prev = continuousDayRange(shiftIsoDay(until, -59), shiftIsoDay(until, -30));
      return { currDays: curr, prevDays: prev };
    }
    // 'all': full report days sorted
    return { currDays: days.slice(), prevDays: [] };
  }

  function aggregateWindow(dayList, toolFilter, showInactive) {
    const daySet = new Set(dayList);
    const hidden = typeof effectiveHiddenSources === 'function' ? effectiveHiddenSources() : new Set();
    const allowedSources = new Set();
    availableToolIds().forEach(s => {
      if (hidden.has(s)) return;
      if (toolFilter && s !== toolFilter) return;
      if (!toolFilter && !showInactive && !active7dSet.has(s)) return;
      allowedSources.add(s);
    });

    const activeModels = typeof effectiveActiveModelSet === 'function' ? effectiveActiveModelSet() : new Set(DATA.models || []);
    const cfg = (typeof costPrices !== 'undefined' && costPrices) || (typeof CostCore !== 'undefined' ? CostCore.defaultConfig() : { v: 1, currency: 'USD', reference: true, prices: {} });

    // 1. Exact cost computation via CostCore (zero drift with Cost Ledger!)
    const costView = (typeof CostCore !== 'undefined' && DATA.cost)
      ? CostCore.compute(DATA.cost, { days: daySet, models: activeModels, sources: allowedSources, config: cfg, catalog: DATA.pricing_catalog })
      : { supported: false, subtotal: 0n, entries: [], pricedCount: 0, pendingCount: 0 };
    const savingsInfo = (typeof CostCore !== 'undefined' && costView && costView.supported)
      ? CostCore.cacheSavings(costView)
      : { savings: 0n, pricedTokens: 0n, excludedCount: 0 };

    // 2. Per-day & per-source & per-model exact aggregation directly from DATA.cost.rows + DATA.day
    const dayMap = new Map();
    dayList.forEach(d => dayMap.set(d, { date: d, tokens: 0, calls: 0, costScaled: 0n, cost: 0, cr: 0, inp: 0, out: 0, cw: 0 }));

    const toolMap = new Map();
    const modelMap = new Map();
    const costModelRates = new Map();
    const costEntryByKey = new Map();
    if (costView && Array.isArray(costView.entries)) {
      costView.entries.forEach(e => {
        if (e && e.model && typeof e.model.source === 'string' && typeof e.model.model === 'string') {
          costEntryByKey.set(e.model.source + '::' + e.model.model, e);
        }
      });
    }

    const cost = DATA.cost;
    const partNames = (cost && Array.isArray(cost.components)) ? cost.components : ['input', 'output', 'cache_read', 'cache_write', 'thoughts'];
    const idxIn = partNames.indexOf('input');
    const idxOut = partNames.indexOf('output');
    const idxCR = partNames.indexOf('cache_read');
    const idxCW = partNames.indexOf('cache_write');
    const idxTh = partNames.indexOf('thoughts');
    const partIdxs = [idxIn, idxOut, idxCR, idxCW, idxTh];

    let totalTokens = 0;
    let totalCalls = 0;
    let totalCR = 0;
    let totalCostScaled = 0n;
    let pricedModelCount = 0;
    let pendingModelCount = 0;
    let uncertainRows = 0;

    if (cost && Array.isArray(cost.rows) && Array.isArray(cost.models)) {
      // Pre-resolve effective rates for each model index
      for (let mi = 0; mi < cost.models.length; mi++) {
        const m = cost.models[mi];
        if (!m) continue;
        const eff = typeof CostCore !== 'undefined' ? CostCore.effectivePrice(m, cfg, DATA.pricing_catalog) : { entry: null };
        if (eff && eff.entry && Array.isArray(eff.entry.rates)) {
          const parsed = eff.entry.rates.map(r => {
            const p = CostCore.parseRate(r);
            return (p && p.ok && !p.empty) ? p.scaled : null;
          });
          costModelRates.set(mi, parsed);
        } else {
          costModelRates.set(mi, null);
        }
      }

      for (let i = 0; i < cost.rows.length; i++) {
        const row = cost.rows[i];
        const day = row[0];
        if (!daySet.has(day)) continue;
        const mi = row[1];
        const m = cost.models[mi];
        if (!m || !allowedSources.has(m.source) || !activeModels.has(m.identity)) continue;
        const parts = Array.isArray(row[2]) ? row[2] : [0, 0, 0, 0, 0];
        const reported = Number(row[3]) || 0;
        const calls = Number(row[4]) || 0;
        const uncertain = row[5] === true;

        const inp = idxIn >= 0 ? (Number(parts[idxIn]) || 0) : 0;
        const out = idxOut >= 0 ? (Number(parts[idxOut]) || 0) : 0;
        const cr = idxCR >= 0 ? (Number(parts[idxCR]) || 0) : 0;
        const cw = idxCW >= 0 ? (Number(parts[idxCW]) || 0) : 0;

        let rowScaled = 0n;
        let rowPriced = false;
        let rowSavedScaled = 0n;
        if (uncertain) {
          uncertainRows++;
        } else {
          const rates = costModelRates.get(mi);
          if (rates) {
            let complete = true;
            for (let c = 0; c < 5; c++) {
              const pIdx = partIdxs[c];
              const qty = pIdx >= 0 ? (Number(parts[pIdx]) || 0) : 0;
              if (qty > 0) {
                if (rates[c] === null) { complete = false; break; }
                rowScaled += BigInt(qty) * rates[c];
              }
            }
            if (complete) {
              rowPriced = true;
              if (cr > 0 && rates[0] !== null && rates[2] !== null && rates[0] > rates[2]) {
                rowSavedScaled = BigInt(cr) * (rates[0] - rates[2]);
              }
            }
          }
        }

        totalTokens += reported;
        totalCalls += calls;
        totalCR += cr;
        if (rowPriced) totalCostScaled += rowScaled;

        let dBucket = dayMap.get(day);
        if (!dBucket) {
          dBucket = { date: day, tokens: 0, calls: 0, costScaled: 0n, cost: 0, cr: 0, inp: 0, out: 0, cw: 0 };
          dayMap.set(day, dBucket);
        }
        dBucket.tokens += reported;
        dBucket.calls += calls;
        dBucket.cr += cr;
        dBucket.inp += inp;
        dBucket.out += out;
        dBucket.cw += cw;
        if (rowPriced) dBucket.costScaled += rowScaled;
        if (!dBucket.byTool) dBucket.byTool = new Map();
        let contribution = dBucket.byTool.get(m.source);
        if (!contribution) {
          contribution = { id: m.source, name: sourceLabel(m.source), tokens: 0, costScaled: 0n };
          dBucket.byTool.set(m.source, contribution);
        }
        contribution.tokens += reported;
        if (rowPriced) contribution.costScaled += rowScaled;

        let tBucket = toolMap.get(m.source);
        if (!tBucket) {
          tBucket = { id: m.source, name: sourceLabel(m.source), tokens: 0, calls: 0, costScaled: 0n, cost: 0, cr: 0 };
          toolMap.set(m.source, tBucket);
        }
        tBucket.tokens += reported;
        tBucket.calls += calls;
        tBucket.cr += cr;
        if (rowPriced) tBucket.costScaled += rowScaled;

        const mKey = m.source + '::' + m.model;
        let mBucket = modelMap.get(mKey);
        if (!mBucket) {
          mBucket = {
            key: mKey, source: m.source, name: m.model, identity: m.identity,
            tokens: 0, calls: 0, inp: 0, out: 0, cr: 0, cw: 0,
            costScaled: 0n, cost: 0, savedScaled: 0n, priced: false, pending: false, uncertain: false,
          };
          modelMap.set(mKey, mBucket);
        }
        mBucket.tokens += reported;
        mBucket.calls += calls;
        mBucket.inp += inp;
        mBucket.out += out;
        mBucket.cr += cr;
        mBucket.cw += cw;
        if (rowPriced) {
          mBucket.costScaled += rowScaled;
          mBucket.savedScaled += rowSavedScaled;
          mBucket.priced = true;
        } else if (uncertain) {
          mBucket.uncertain = true;
        } else {
          mBucket.pending = true;
        }
      }
    }

    // Reconcile exact CostCore subtotal & entry costs so there is ZERO BigInt rounding drift
    if (costView && costView.supported) {
      totalCostScaled = costView.subtotal || 0n;
      pricedModelCount = costView.pricedCount || 0;
      pendingModelCount = costView.pendingCount || 0;
      costEntryByKey.forEach((e, k) => {
        const mb = modelMap.get(k);
        if (!mb) return;
        if (e.fullPriced) {
          mb.costScaled = e.costScaled || 0n;
          mb.priced = true;
          mb.pending = false;
        } else {
          mb.costScaled = 0n;
          mb.priced = false;
          mb.pending = true;
        }
        mb.isUserOverride = !!(e.reference && e.reference.catalog === 'user_override');
        mb.reference = e.reference || null;
      });
    }

    // Reconcile exact tokens & cache_read with dashboard.js when cost.rows has uncertain records
    // (uncertain rows zero out parts[] per CostCore contract, while day_details retains exact cache_read_models)
    const inactiveHasDataInWindow = !showInactive && inactiveTools.some(src => {
      if (hidden.has(src)) return false;
      if (cost && Array.isArray(cost.rows) && Array.isArray(cost.models)) {
        for (let i = 0; i < cost.rows.length; i++) {
          const r = cost.rows[i];
          const m = cost.models[r[1]];
          if (m && m.source === src && daySet.has(r[0]) && (Number(r[3]) || 0) > 0) return true;
        }
      }
      return false;
    });
    const canUseDayDetails = !toolFilter && !inactiveHasDataInWindow;
    if (canUseDayDetails && Array.isArray(DATA.day)) {
      const sv = typeof effectiveSourceView === 'function' ? effectiveSourceView() : null;
      let dayTok = 0, dayCalls = 0, dayCR = 0;
      const dRows = typeof effectiveGranRows === 'function' ? effectiveGranRows('day') : DATA.day;
      const crArr = Array.isArray(DATA.cache_read) ? DATA.cache_read : [];
      const dayIdxMap = new Map();
      (DATA.day || []).forEach((r, idx) => { if (r && r.period) dayIdxMap.set(r.period, idx); });
      dRows.forEach(r => {
        if (!r || !daySet.has(r.period)) return;
        let t = 0;
        Object.entries(r.models || {}).forEach(([mod, val]) => {
          if (activeModels.has(mod)) t += Number(val) || 0;
        });
        dayTok += t;
        dayCalls += Number(r.calls) || 0;
        const crMap = sv && sv.dayCacheRead ? sv.dayCacheRead[r.period] : (DATA.day_details && DATA.day_details[r.period] ? DATA.day_details[r.period].cache_read_models : null);
        if (crMap && typeof crMap === 'object') {
          Object.entries(crMap).forEach(([mod, val]) => {
            if (activeModels.has(mod)) dayCR += Number(val) || 0;
          });
        } else {
          const dd = DATA.day_details && DATA.day_details[r.period];
          if (dd && typeof dd.cache_read === 'number' && hidden.size === 0) dayCR += dd.cache_read;
          else if (hidden.size === 0) {
            const oi = dayIdxMap.get(r.period);
            if (oi !== undefined && typeof crArr[oi] === 'number') dayCR += crArr[oi];
          }
        }
      });
      if (dayTok > 0 && totalTokens === 0) {
        totalTokens = dayTok;
        totalCalls = dayCalls;
        totalCR = dayCR;
      }
      // Match exact dashboard.js cache_read denominator when uncertain rows zeroed parts[]
      if (dayCR > totalCR && (uncertainRows > 0 || totalCR === 0)) totalCR = dayCR;
    }

    const daily = dayList.map(d => {
      const b = dayMap.get(d) || { date: d, tokens: 0, calls: 0, costScaled: 0n, cost: 0, cr: 0 };
      b.cost = Number(b.costScaled) / 1e12;
      return b;
    });

    // A verified free-only window is zero. Unknown usage cannot be called free.
    const hasPricedCost = totalCostScaled > 0n || (pricedModelCount > 0 && costView.fullEstimate === true);
    const tools = [...toolMap.values()]
      .filter(t => t.tokens > 0 || t.costScaled > 0n)
      .map(t => { t.cost = Number(t.costScaled) / 1e12; return t; })
      .sort((a, b) => hasPricedCost ? (b.cost - a.cost || b.tokens - a.tokens) : (b.tokens - a.tokens));

    const models = [...modelMap.values()]
      .filter(m => m.tokens > 0 || m.costScaled > 0n)
      .map(m => { m.cost = Number(m.costScaled) / 1e12; return m; })
      .sort((a, b) => hasPricedCost ? (b.cost - a.cost || b.tokens - a.tokens) : (b.tokens - a.tokens));

    const cacheHit = totalTokens > 0 ? (totalCR / totalTokens) * 100 : 0;

    return {
      daily,
      tools,
      models,
      tokens: totalTokens,
      calls: totalCalls,
      cacheRead: totalCR,
      cacheHit,
      costScaled: totalCostScaled,
      cost: Number(totalCostScaled) / 1e12,
      savedScaled: savingsInfo ? (savingsInfo.savings || 0n) : 0n,
      hasPricedCost,
      pricedModelCount,
      pendingModelCount,
      uncertainRows,
      costView,
    };
  }

  /* ---- Digit Reel (Spec 5.2: omega=18, zeta=0.76, 455ms spring) ---- */
  function renderDigitReel(targetStr, instant) {
    const el = document.getElementById('bento-hero-value');
    if (!el) return;
    const reduced = window.matchMedia('(prefers-reduced-motion: reduce)').matches || document.documentElement.getAttribute('data-motion') === 'off';
    const prevStr = bentoState.lastReelStr;
    bentoState.lastReelStr = targetStr;

    if (instant || reduced || !prevStr) {
      el.innerHTML = buildReelHTML(targetStr, targetStr);
      return;
    }

    const oldChars = [...prevStr];
    const newChars = [...targetStr];
    const sameShape = oldChars.length === newChars.length &&
      oldChars.every((c, i) => (/\d/.test(c)) === (/\d/.test(newChars[i])) && (/\d/.test(c) || c === newChars[i]));

    if (sameShape) {
      const root = el.querySelector('.reel-root');
      if (root) root.setAttribute('aria-label', targetStr);
      const tracks = el.querySelectorAll('.reel-track');
      let tIdx = 0;
      newChars.forEach(ch => {
        if (/\d/.test(ch)) {
          const track = tracks[tIdx++];
          if (track) {
            track.dataset.target = ch;
            track.style.transform = `translateY(${-Number(ch) * 1.08}em)`;
          }
        }
      });
      return;
    }

    el.innerHTML = buildReelHTML(targetStr, prevStr);
    void el.offsetHeight;
    requestAnimationFrame(() => {
      el.querySelectorAll('.reel-track').forEach(track => {
        track.style.transform = `translateY(${-Number(track.dataset.target) * 1.08}em)`;
      });
    });
  }

  function buildReelHTML(str, startStr) {
    const chars = [...str];
    const startDigits = [...(startStr || str)].filter(c => /\d/.test(c));
    let dIdx = 0;
    const inner = chars.map(ch => {
      if (ch === '$' || ch === '¥') {
        return `<span class="reel-prefix">${esc(ch)}</span>`;
      }
      if (/\d/.test(ch)) {
        const initDigit = startDigits[dIdx] !== undefined ? Number(startDigits[dIdx]) : Number(ch);
        dIdx++;
        let digits = '';
        for (let d = 0; d <= 9; d++) digits += `<span class="reel-digit">${d}</span>`;
        return `<span class="reel-slot"><span class="reel-track" data-target="${ch}" style="transform:translateY(${-initDigit * 1.08}em)">${digits}</span></span>`;
      }
      return `<span class="reel-static">${esc(ch)}</span>`;
    }).join('');
    return `<span class="reel-root" aria-label="${esc(str)}">${inner}</span>`;
  }

  /* ---- Wave 59 Motion Primitives ---- */
  const nfTm = new WeakMap(), nfRaf = new WeakMap(), qPct = new Map();
  let cPct = '', cBarW = '', sheenTm = 0, copyTm = 0;
  function renderCompactNumberFlow(el,val,prev,inst){
    if(!el)return;
    val=val==null?'':String(val);prev=prev==null?'':String(prev);
    clearTimeout(nfTm.get(el));nfTm.delete(el);
    if(nfRaf.has(el)){cancelAnimationFrame(nfRaf.get(el));nfRaf.delete(el);}
    el.dataset.nfVal=val;
    if(inst||isReducedMotion()||document.hidden||!prev||prev===val||!/\d/.test(val)){el.textContent=val;return;}
    const cs=[...val],sd=[...prev].filter(c=>/\d/.test(c));
    let i=sd.length-cs.filter(c=>/\d/.test(c)).length;
    el.innerHTML=`<span class="tk-nf">${cs.map(c=>!/\d/.test(c)?`<span class="tk-nf-static">${esc(c)}</span>`:`<span class="tk-nf-slot"><span class="tk-nf-digit">${c}</span><span class="tk-nf-track" aria-hidden="true" data-t="${c}" style="transform:translate3d(0,${-(sd[i++]??0)*10}%,0)"></span></span>`).join('')}</span>`;
    const tracks=[...el.querySelectorAll('.tk-nf-track')];
    void el.offsetHeight;
    const rid=requestAnimationFrame(()=>{nfRaf.delete(el);tracks.forEach(t=>{t.style.transform=`translate3d(0,${-t.dataset.t*10}%,0)`;});});
    nfRaf.set(el,rid);
    const tm=setTimeout(()=>{if(nfTm.get(el)===tm){nfTm.delete(el);el.textContent=val;}},500);nfTm.set(el,tm);
  }
  function animateListFlip(box,sel,key,fn){
    const ok=box&&!isReducedMotion()&&!document.hidden,prev=new Map();
    if(ok){const r=box.querySelectorAll(sel);if(r.length<=24)r.forEach(e=>{const k=key(e),rc=k&&e.getBoundingClientRect();if(rc&&rc.height>0)prev.set(k,rc.top);});}
    fn();if(!ok||!prev.size)return;
    const nr=box.querySelectorAll(sel),mv=[];if(nr.length>24)return;
    nr.forEach(e=>{const old=prev.get(key(e)),dy=old===undefined?0:old-e.getBoundingClientRect().top;if(Math.abs(dy)>=1&&Math.abs(dy)<=420){e.style.cssText=`transition:none;transform:translate3d(0,${dy.toFixed(1)}px,0)`;e.classList.add('tk-flip-moving');mv.push(e);}});
    if(!mv.length)return;void box.offsetHeight;
    requestAnimationFrame(()=>mv.forEach(e=>{
      e.style.cssText='transition:transform 320ms var(--ease-apple-out);transform:translate3d(0,0,0)';
      let done=false;const end=()=>{if(done)return;done=true;clearTimeout(tm);e.removeEventListener('transitionend',end);e.style.cssText='';e.classList.remove('tk-flip-moving');};
      const tm=setTimeout(end,380);e.addEventListener('transitionend',end,{once:true});
    }));
  }
  function syncSegmentedThumb(seg,btn,inst){
    if(!seg)return;
    let th=seg.querySelector(':scope>.tk-seg-thumb');
    if(!btn||!btn.offsetWidth){if(th){th.style.opacity='0';delete th.dataset.placed;}if(!btn)seg.classList.remove('tk-has-thumb');return;}
    if(!th){th=document.createElement('span');th.className='tk-seg-thumb';th.setAttribute('aria-hidden','true');seg.prepend(th);}
    const snap=!!inst||!th.dataset.placed||isReducedMotion();
    th.classList.toggle('is-instant',snap);seg.classList.add('tk-has-thumb');
    th.style.opacity='';th.style.width=btn.offsetWidth+'px';th.style.transform=`translate3d(${btn.offsetLeft}px,0,0)`;
    if(snap){void th.offsetWidth;th.classList.remove('is-instant');th.dataset.placed='1';}
  }
  const syncShareThumbs=inst=>['bento-share-aspect-seg','bento-share-skin-seg'].forEach(id=>syncSegmentedThumb(document.getElementById(id),document.querySelector(`#${id} button[aria-pressed="true"]`),inst));
  function triggerCacheBarSheen(el,w){const ch=cBarW&&cBarW!==w;cBarW=w;if(!el||!ch||isReducedMotion()||document.hidden)return;clearTimeout(sheenTm);el.classList.remove('tk-bar-sheen');void el.offsetWidth;el.classList.add('tk-bar-sheen');sheenTm=setTimeout(()=>el.classList.remove('tk-bar-sheen'),720);}
  function triggerCopyMorph(btn){if(!btn)return;clearTimeout(copyTm);btn.classList.add('is-copied');copyTm=setTimeout(()=>btn.classList.remove('is-copied'),1600);}
  function runBentoEntrance(){
    if(bentoState.entranceDone||isReducedMotion()||document.hidden){bentoState.entranceDone=true;return;}
    bentoState.entranceDone=true;
    const rows=[['.bento-hero-card','tk-enter-1'],['.bento-right-col','tk-enter-1'],['#bento-section-quota','tk-enter-2'],['#bento-section-models','tk-enter-3'],['#bento-insights-strip','tk-enter-4']].map(([s,c])=>[document.querySelector(s),c]).filter(([e])=>e&&!e.hidden);
    rows.forEach(([e,c])=>e.classList.add('tk-enter',c));
    if(rows.length)setTimeout(()=>rows.forEach(([e,c])=>e.classList.remove('tk-enter',c)),560);
  }

  function updateRangeThumb() {
    const seg = document.getElementById('bento-range-seg');
    const thumb = document.getElementById('bento-range-thumb');
    if (!seg || !thumb) return;
    const btns = [...seg.querySelectorAll('button')];
    const idx = btns.findIndex(b => b.dataset.range === bentoState.range);
    const active = btns[Math.max(0, idx)];
    btns.forEach(b => b.setAttribute('aria-pressed', String(b === active)));
    if (active && active.offsetWidth > 0) {
      thumb.style.width = active.offsetWidth + 'px';
      thumb.style.transform = `translateX(${active.offsetLeft - 4}px)`;
    }
  }

  function computeBentoViews() {
    computeActive7dTools();
    chooseInitialRange();
    if (bentoState.toolFilter && !availableToolIds().includes(bentoState.toolFilter)) {
      bentoState.toolFilter = null;
      bentoState.hoverIdx = null;
      bentoState.lockedIdx = null;
    }
    // Auto-switch hero default metric to tokens ONLY if there is zero priced cost across all range and user hasn't explicitly forced cost
    const { currDays, prevDays } = sliceRangeDays(bentoState.range);
    currentAgg = aggregateWindow(currDays, bentoState.toolFilter, bentoState.showInactive);
    prevAgg = prevDays.length ? aggregateWindow(prevDays, bentoState.toolFilter, bentoState.showInactive) : null;
    const until = anchorDay();
    todayAgg = until ? aggregateWindow([until], bentoState.toolFilter, bentoState.showInactive) : null;
    allToolsAgg = aggregateWindow(currDays, null, bentoState.showInactive);
  }

  function leadingTool(items, money, dailyTotal) {
    if (!Array.isArray(items) || items.length === 0) return null;
    let total = 0n;
    let max = 0n;
    let leader = null;
    let tied = false;

    for (const item of items) {
      const v = money
        ? (typeof item?.costScaled === 'bigint' && item.costScaled > 0n ? item.costScaled : 0n)
        : (Number.isFinite(item?.tokens) && item.tokens > 0 ? BigInt(Math.trunc(item.tokens)) : 0n);
      total += v;
      if (v > max) {
        max = v;
        leader = item;
        tied = false;
      } else if (v === max && v > 0n) {
        tied = true;
      }
    }

    if (total === 0n || !leader || tied) return null;
    if (typeof dailyTotal === 'bigint' && dailyTotal > total) total = dailyTotal;
    const share = Number((max * 100n + total / 2n) / total);
    return { name: leader.name, share };
  }

  function updateDayLeader(day, money) {
    const panel = document.getElementById('day-leader');
    if (!panel) return;
    // Do not present a single filtered tool as the leading contributor.
    const metrics = day && day.byTool && !bentoState.toolFilter ? [...day.byTool.values()] : [];
    const winner = metrics.length > 1 ? leadingTool(metrics, money, money ? day.costScaled : BigInt(day.tokens)) : null;
    panel.hidden = !winner;
    if (!winner) return;
    const en = isEn();
    const prefix = money ? (en ? 'Priced spend' : '已定价花费') : (en ? 'Tokens' : 'Token');
    document.getElementById('day-leader-label').textContent = prefix + (en ? ' · Top tool' : ' · 占比最高');
    document.getElementById('day-leader-name').textContent = winner.name + ' ' + winner.share + '%';
    panel.style.setProperty('--leader-share', winner.share + '%');
  }

  // Use exactly the chart's displayed days, including days with zero activity.
  let statsCache;
  function chartStats() {
    const money = bentoState.metric === 'cost' && currentAgg.hasPricedCost;
    if (statsCache && statsCache.daily === currentAgg.daily && statsCache.money === money) return statsCache;
    const values = currentAgg.daily.map(d => money ? d.cost : d.tokens);
    const mean = values.reduce((a, b) => a + b, 0) / (values.length || 1);
    const peak = values.filter(v => v > 0).length > 1 ? values.indexOf(Math.max(...values)) : -1;
    statsCache = { daily: currentAgg.daily, money, values, mean, peak };
    return statsCache;
  }

  const peakButton = document.getElementById('day-peak');
  function updateDayInsight(idx) {
    const strip = document.getElementById('day-insight');
    if (!strip || !peakButton) return;
    strip.hidden = isMountainActive();
    if (strip.hidden) return;
    const { money, values, mean, peak } = chartStats();
    const en = isEn();
    const partial = money && currentAgg.pendingModelCount > 0;
    const avg = document.getElementById('day-mean');
    const label = money ? (en ? 'Est. daily avg' : '估算日均') : (en ? 'Daily avg' : '日均');
    const amount = mean || (money && values.length) ? (money ? fmtFloatCost(mean) : fmtTokensCompact(mean) + ' Token') : '—';
    const fallback = !money && bentoState.metric === 'cost' && mean > 0;
    avg.textContent = (fallback ? (en ? 'Showing tokens · ' : '改用 Token · ') : '') + label + ' ' + amount + (partial ? (en ? ' · priced only' : ' · 仅已定价') : '');
    const delta = document.getElementById('day-delta');
    const compare = peak >= 0 && idx !== null && values[idx] !== undefined;
    const pct = compare ? Math.round((values[idx] / mean - 1) * 100) : 0;
    const diff = (pct > 0 ? '+' : '') + pct + '%';
    delta.textContent = compare ? (en ? diff + ' vs avg' : '较日均 ' + diff) : '';
    const pinned = bentoState.lockedIdx !== null;
    peakButton.hidden = !pinned && peak < 0;
    peakButton.classList.toggle('is-reset', pinned);
    const date = peak >= 0 ? currentAgg.daily[peak].date : '';
    document.getElementById('day-action').textContent = pinned
      ? (en ? 'Reset' : '返回总览')
      : (en ? 'Peak ' : '峰值日 ') + (bentoState.range === 'all' ? date : date.slice(5));
  }

  function togglePeakDay() {
    if (!currentAgg || isMountainActive()) return;
    const next = bentoState.lockedIdx === null ? chartStats().peak : null;
    if (next === -1) return;
    bentoState.lockedIdx = next;
    bentoState.hoverIdx = null;
    updateHeroReadout(false);
    announceChartDay(next);
    drawBentoChart();
  }
  peakButton?.addEventListener('click', togglePeakDay);
  document.querySelector('.bento-hero-card')?.addEventListener('keydown', e => {
    if (e.key === 'Escape' && bentoState.lockedIdx !== null) togglePeakDay();
  });

  function updateHeroReadout(instant) {
    if (!currentAgg) return;
    const en = isEn();
    const idx = bentoState.hoverIdx !== null ? bentoState.hoverIdx : bentoState.lockedIdx;
    updateDayInsight(idx);
    const activeDay = (idx !== null && currentAgg.daily[idx]) ? currentAgg.daily[idx] : null;
    const useCost = bentoState.metric === 'cost';

    const rangeTitlesCost = en
      ? { today: "Today's Est. Spend", '7d': 'Last 7 Days Est. Spend', '30d': 'Last 30 Days Est. Spend', all: 'All-Time Est. Spend' }
      : { today: '今日估算花费', '7d': '近 7 天估算花费', '30d': '近 30 天估算花费', all: '全部估算花费' };
    const rangeTitlesTok = en
      ? { today: "Today's Tokens", '7d': 'Last 7 Days Tokens', '30d': 'Last 30 Days Tokens', all: 'All-Time Tokens' }
      : { today: '今日总 Token', '7d': '近 7 天总 Token', '30d': '近 30 天总 Token', all: '全部总 Token' };

    const titleEl = document.getElementById('bento-hero-title');
    const chipEl = document.getElementById('bento-scrub-chip');
    const subEl = document.getElementById('bento-hero-subline');

    if (activeDay) {
      const priced = useCost && currentAgg.hasPricedCost;
      if (titleEl) {
        titleEl.textContent = en
          ? (priced ? 'Daily Est. Spend' : 'Daily Tokens')
          : (priced ? '单日估算花费' : '单日总 Token');
      }
      if (chipEl) {
        chipEl.hidden = false;
        chipEl.textContent = activeDay.date + (bentoState.lockedIdx !== null && bentoState.hoverIdx === null ? (en ? ' · Pinned' : ' · 已锁定') : '');
      }
      const valStr = priced
        ? fmtScaledCost(activeDay.costScaled)
        : fmtTokensCompact(activeDay.tokens);
      renderDigitReel(valStr, instant);
      if (subEl) {
        const costPart = currentAgg.hasPricedCost ? `${fmtScaledCost(activeDay.costScaled)} · ` : '';
        subEl.textContent = en
          ? `${fmtTokensCompact(activeDay.tokens)} tokens · ${costPart}${fmtInt(activeDay.calls)} calls`
          : `${fmtTokensCompact(activeDay.tokens)} Token · ${costPart}${fmtInt(activeDay.calls)} 次调用`;
      }
    } else {
      if (titleEl) titleEl.textContent = (useCost ? rangeTitlesCost : rangeTitlesTok)[bentoState.range];
      if (chipEl) chipEl.hidden = true;
      const valStr = useCost
        ? (currentAgg.hasPricedCost ? fmtScaledCost(currentAgg.costScaled) : '—')
        : fmtTokensCompact(currentAgg.tokens);
      renderDigitReel(valStr, instant);
      if (subEl) {
        const parts = [];
        if (useCost && !currentAgg.hasPricedCost) {
          parts.push(en ? 'No priced models yet (set unit prices or switch to Token)' : '暂无已定价模型（可设置单价或切至 Token）');
        } else {
          if (bentoState.range !== 'today' && todayAgg) {
            if (useCost && todayAgg.hasPricedCost) parts.push(en ? `Today ${fmtScaledCost(todayAgg.costScaled)}` : `今日 ${fmtScaledCost(todayAgg.costScaled)}`);
            else parts.push(en ? `Today ${fmtTokensCompact(todayAgg.tokens)}` : `今日 ${fmtTokensCompact(todayAgg.tokens)}`);
          }
          parts.push(en ? `${fmtTokensCompact(currentAgg.tokens)} tokens` : `${fmtTokensCompact(currentAgg.tokens)} Token`);
          parts.push(en ? `${fmtInt(currentAgg.calls)} calls` : `${fmtInt(currentAgg.calls)} 次调用`);
          if (useCost && currentAgg.pendingModelCount > 0) {
            parts.push(en ? `${currentAgg.pendingModelCount} unpriced` : `${currentAgg.pendingModelCount} 个待定价`);
          }
        }
        subEl.textContent = parts.join(' · ');
      }
      const pricingActionEl = document.getElementById('bento-pricing-action');
      if (pricingActionEl) {
        const ui = window.__pricingUi;
        const showPricingAction = Boolean(useCost && currentAgg.pendingModelCount > 0 && DATA.cost && DATA.cost.schema === 1 && ui);
        if (!showPricingAction) {
          pricingActionEl.hidden = true;
          pricingActionEl.innerHTML = '';
        } else {
          pricingActionEl.hidden = false;
          if (ui.isLive()) {
            const st = ui.getState();
            const msg = ui.stateText();
            pricingActionEl.innerHTML =
              '<button type="button" class="pricing-fetch-btn" id="bento-pricing-fetch-btn"' + (st.inFlight ? ' disabled' : '') + '>' + esc(ui.fetchBtnLabel()) + '</button>' +
              (msg ? '<span class="pricing-action-status" data-kind="' + esc(st.kind) + '">' + esc(msg) + '</span>' : '');
            const btn = document.getElementById('bento-pricing-fetch-btn');
            if (btn) btn.addEventListener('click', () => ui.fetchCatalog({ force: true }));
          } else {
            pricingActionEl.innerHTML = '<span class="pricing-offline-hint">' + esc(ui.offlineHintText()) + '</span>';
          }
        }
      }
    }

    // Period compare mini-bars (embedded in Hero Card)
    updateDayLeader(activeDay, useCost && currentAgg.hasPricedCost);
    renderBentoStorageBar();
    const compareEl = document.getElementById('bento-period-compare');
    if (compareEl) {
      const hasPrev = prevAgg && prevAgg.daily.length > 0 && (useCost ? (currentAgg.hasPricedCost || prevAgg.hasPricedCost) : true);
      if (activeDay || !hasPrev) {
        compareEl.hidden = true;
        compareEl.style.visibility = 'hidden';
      } else {
        compareEl.hidden = false;
        compareEl.style.visibility = 'visible';
        const currV = useCost ? currentAgg.cost : currentAgg.tokens;
        const prevV = useCost ? prevAgg.cost : prevAgg.tokens;
        const maxV = Math.max(currV, prevV, 0.0001);
        document.getElementById('bento-bar-prev').style.height = Math.max(6, Math.round((prevV / maxV) * 30)) + 'px';
        document.getElementById('bento-bar-curr').style.height = Math.max(6, Math.round((currV / maxV) * 30)) + 'px';
        const deltaEl = document.getElementById('bento-period-delta');
        if (prevV > 0) {
          const pctChange = ((currV - prevV) / prevV) * 100;
          deltaEl.textContent = (pctChange >= 0 ? '+' : '') + pctChange.toFixed(1) + '%';
          deltaEl.className = 'period-delta num ' + (pctChange <= 0 ? 'down' : 'up');
        } else {
          deltaEl.textContent = currV > 0 ? (en ? 'New' : '新增') : '0%';
          deltaEl.className = 'period-delta num';
        }
        document.getElementById('bento-period-prev-label').textContent = (en ? 'Prev ' : '上期 ') +
          (useCost ? fmtScaledCost(prevAgg.costScaled) : fmtTokensCompact(prevV));
      }
    }
  }

  /* ---- Canvas 2D High-Performance Trend Chart (0 vertical gridlines, 3 solid horizontal baselines) ---- */
  function roundTopRect(ctx, x, y, w, h, r) {
    const rr = Math.min(r, w / 2, h);
    ctx.beginPath();
    ctx.moveTo(x, y + h);
    ctx.lineTo(x, y + rr);
    ctx.quadraticCurveTo(x, y, x + rr, y);
    ctx.lineTo(x + w - rr, y);
    ctx.quadraticCurveTo(x + w, y, x + w, y + rr);
    ctx.lineTo(x + w, y + h);
    ctx.closePath();
  }

  function getCachedTerrainGrid(daily, metricKey) {
    if (
      terrainGridCache.grid &&
      terrainGridCache.dailyRef === daily &&
      terrainGridCache.metric === metricKey &&
      terrainGridCache.len === daily.length
    ) {
      return terrainGridCache.grid;
    }
    const grid = TerrainCore.buildElevationGrid(daily, { metric: metricKey, cols: 96 });
    terrainGridCache = { dailyRef: daily, metric: metricKey, len: daily.length, grid };
    return grid;
  }

  function drawMountainChart(stage, canvas, rect) {
    const t0 = performance.now();
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    canvas.width = Math.round(rect.width * dpr);
    canvas.height = Math.round(rect.height * dpr);
    const ctx = canvas.getContext('2d');
    ctx.scale(dpr, dpr);

    const W = rect.width;
    const H = rect.height;
    const daily = currentAgg.daily;
    const useCost = bentoState.metric === 'cost' && currentAgg.hasPricedCost;
    const metricKey = useCost ? 'cost' : 'tokens';
    const gridData = getCachedTerrainGrid(daily, metricKey);

    const cs = getComputedStyle(document.documentElement);
    const theme = {
      isDark: isEffectiveDarkTheme(),
      accent: cs.getPropertyValue('--accent').trim(),
      surface: cs.getPropertyValue('--bg-surface').trim(),
      textPrimary: cs.getPropertyValue('--text-primary').trim(),
      textTertiary: cs.getPropertyValue('--text-tertiary').trim(),
    };

    const staticVantage = W < 540;
    const activeCam = staticVantage ? TerrainCore.DEFAULT_CAMERA : terrainCamera;
    const activeIdx = bentoState.hoverIdx !== null ? bentoState.hoverIdx : bentoState.lockedIdx;

    let peakLabel = '';
    if (gridData.peak && gridData.hasSignal) {
      const pkDay = daily[gridData.peak.index];
      const pkDate = pkDay && pkDay.date ? pkDay.date.slice(5) : '';
      const pkVal = useCost ? fmtScaledCost(pkDay.costScaled) : fmtTokensCompact(pkDay.tokens);
      peakLabel = pkDate ? `${pkDate} · ${pkVal}` : pkVal;
    }

    const spanLabels = daily.length
      ? {
          start: daily[0].date.slice(5),
          end: daily[daily.length - 1].date.slice(5),
        }
      : null;

    const res = TerrainCore.renderTerrain(ctx, W, H, gridData, {
      camera: activeCam,
      theme,
      progress: terrainProgress,
      activeIdx,
      peakLabel,
      spanLabels,
      showPeakPin: true,
    });

    terrainGeom = {
      mainCrestPts: res.mainCrestPts || [],
      peakPoint: res.peakPoint || null,
      activePoint: res.activePoint || null,
      staticVantage,
    };
    chartGeom = { pts: [], padL: 0, padR: 0, padT: 0, padB: 0, plotW: W, plotH: H };

    const tt = document.getElementById('bento-chart-tooltip');
    if (tt) {
      if (activeIdx !== null && daily[activeIdx] && res.activePoint) {
        const d = daily[activeIdx];
        const ap = res.activePoint;
        tt.hidden = false;
        document.getElementById('bento-tt-date').textContent = d.date;
        document.getElementById('bento-tt-val').textContent = useCost ? fmtScaledCost(d.costScaled) : fmtTokensCompact(d.tokens);
        const en = isEn();
        document.getElementById('bento-tt-sub').textContent = en
          ? `${fmtTokensCompact(d.tokens)} tok${currentAgg.hasPricedCost ? ' · ' + fmtScaledCost(d.costScaled) : ''} · ${fmtInt(d.calls)} calls`
          : `${fmtTokensCompact(d.tokens)} Token${currentAgg.hasPricedCost ? ' · ' + fmtScaledCost(d.costScaled) : ''} · ${fmtInt(d.calls)} 次`;
        const ttW = tt.offsetWidth || 168;
        const ttH = tt.offsetHeight || 74;
        const leftPos = (ap.sx + ttW + 18 > W) ? Math.max(8, ap.sx - ttW - 14) : Math.min(W - ttW - 8, Math.max(8, ap.sx + 14));
        const topPos = Math.max(8, Math.min(H - ttH - 10, ap.sy - ttH * 0.65));
        tt.style.left = leftPos + 'px';
        tt.style.top = topPos + 'px';
      } else {
        tt.hidden = true;
      }
    }

    const spanEl = document.getElementById('bento-chart-span');
    if (spanEl) {
      spanEl.textContent = daily.length === 0
        ? ''
        : (daily.length === 1 ? daily[0].date : `${daily[0].date} — ${daily[daily.length - 1].date}`);
    }

    const elapsed = performance.now() - t0;
    terrainMetrics.lastRenderMs = elapsed;
    if (terrainMetrics.frameCount === 0) terrainMetrics.firstFrameMs = elapsed;
    terrainMetrics.frameCount++;
  }

  function drawBentoChart() {
    const stage = document.getElementById('bento-chart-stage');
    const canvas = document.getElementById('bento-trend-canvas');
    if (!stage || !canvas || !currentAgg) return;
    syncMountainControlsUI();
    const rect = stage.getBoundingClientRect();
    if (rect.width < 10 || rect.height < 10) return;

    if (isMountainActive()) {
      hideBudgetWaterline();
      drawMountainChart(stage, canvas, rect);
      return;
    }

    cancelTerrainGrowth();
    terrainGeom = { mainCrestPts: [], peakPoint: null, activePoint: null, staticVantage: false };
    const ttReset = document.getElementById('bento-chart-tooltip');
    if (ttReset) ttReset.style.top = '';

    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    canvas.width = Math.round(rect.width * dpr);
    canvas.height = Math.round(rect.height * dpr);
    const ctx = canvas.getContext('2d');
    ctx.scale(dpr, dpr);

    const W = rect.width, H = rect.height;
    const cs = getComputedStyle(document.documentElement);
    const colAccent = cs.getPropertyValue('--accent').trim() || '#0A84FF';
    const colAreaTop = cs.getPropertyValue('--accent-area-top').trim() || 'rgba(10,132,255,0.20)';
    const colAreaBot = cs.getPropertyValue('--accent-area-bot').trim() || 'rgba(10,132,255,0)';
    const colSep = cs.getPropertyValue('--separator').trim() || 'rgba(84,84,88,0.58)';
    const colTert = cs.getPropertyValue('--text-secondary').trim() || '#6E6E73';
    const colBarMuted = cs.getPropertyValue('--rank-4').trim() || '#48484A';
    const colSurface = cs.getPropertyValue('--bg-surface').trim() || '#1C1C1E';

    const daily = currentAgg.daily;
    const { money: useCost, values: vals, mean, peak } = chartStats();
    const peakVal = Math.max(...vals, useCost ? 0.01 : 1);
    const bt = getBudgetTargets();
    const dailyTarget = (useCost && isUsdCurrency() && bt && bt.daily !== null) ? bt.daily : null;
    const waterlineCapped = dailyTarget !== null && dailyTarget > peakVal * 3;
    const maxVal = (dailyTarget !== null && !waterlineCapped ? Math.max(peakVal, dailyTarget) : peakVal) * 1.12;

    const padL = 48, padR = 12, padT = 14, padB = 26;
    const plotW = Math.max(10, W - padL - padR);
    const plotH = Math.max(10, H - padT - padB);

    ctx.clearRect(0, 0, W, H);
    ctx.font = '12px -apple-system, BlinkMacSystemFont, "SF Pro Text", sans-serif';

    // 3 solid horizontal baselines, 0 vertical gridlines
    for (let i = 0; i < 3; i++) {
      const frac = i / 2;
      const y = Math.round(padT + plotH * frac) + 0.5;
      ctx.strokeStyle = colSep;
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(padL, y);
      ctx.lineTo(W - padR, y);
      ctx.stroke();

      const tickVal = maxVal * (1 - frac);
      ctx.fillStyle = colTert;
      ctx.textAlign = 'right';
      ctx.textBaseline = 'middle';
      const txt = useCost
        ? (currencySym() + (tickVal >= 10 ? tickVal.toFixed(0) : tickVal.toFixed(1)))
        : fmtTokensCompact(tickVal);
      ctx.fillText(txt, padL - 8, y);
    }

    if (!daily.length) {
      hideBudgetWaterline();
      chartGeom = { pts: [], padL, padR, padT, padB, plotW, plotH };
      document.getElementById('bento-chart-tooltip').hidden = true;
      document.getElementById('bento-chart-span').textContent = '';
      return;
    }

    renderBudgetWaterline({ dailyTarget, peakVal, maxVal, waterlineCapped, padL, padR, padT, plotH });

    if (peak >= 0 && ctx.setLineDash) {
      const y = padT + plotH * (1 - mean / maxVal);
      ctx.save();
      ctx.strokeStyle = cs.getPropertyValue('--day-guide').trim() || colAccent;
      ctx.setLineDash([4, 4]);
      ctx.beginPath();
      ctx.moveTo(padL, y);
      ctx.lineTo(W - padR, y);
      ctx.stroke();
      ctx.restore();
    }
    const pts = daily.map((d, i) => {
      const x = daily.length === 1 ? padL + plotW / 2 : padL + (i / (daily.length - 1)) * plotW;
      const y = padT + plotH - (vals[i] / maxVal) * plotH;
      return { x, y, d, v: vals[i] };
    });
    chartGeom = { pts, padL, padR, padT, padB, plotW, plotH };

    const activeIdx = bentoState.hoverIdx !== null ? bentoState.hoverIdx : bentoState.lockedIdx;

    if (daily.length <= 14) {
      const slotW = plotW / Math.max(daily.length, 1);
      const barW = Math.min(34, Math.max(12, slotW * 0.46));
      const maxI = vals.indexOf(Math.max(...vals));
      pts.forEach((p, i) => {
        const cx = daily.length === 1 ? padL + plotW / 2 : padL + slotW * (i + 0.5);
        p.x = cx;
        const bh = p.v > 0 ? Math.max(4, (p.v / maxVal) * plotH) : 2;
        const bx = cx - barW / 2;
        const by = padT + plotH - bh;
        const isActive = activeIdx !== null ? (i === activeIdx) : (i === maxI && p.v > 0);
        if (isActive) {
          const tint = ctx.createLinearGradient(0, by, 0, by + bh);
          tint.addColorStop(0, cs.getPropertyValue('--day-tip').trim() || colAccent);
          tint.addColorStop(1, colAccent);
          ctx.fillStyle = tint;
        } else {
          ctx.fillStyle = cs.getPropertyValue('--day-bar').trim() || colBarMuted;
        }
        roundTopRect(ctx, bx, by, barW, bh, 4);
        ctx.fill();
      });
    } else {
      const grad = ctx.createLinearGradient(0, padT, 0, padT + plotH);
      grad.addColorStop(0, colAreaTop);
      grad.addColorStop(1, colAreaBot);
      ctx.beginPath();
      ctx.moveTo(pts[0].x, padT + plotH);
      pts.forEach(p => ctx.lineTo(p.x, p.y));
      ctx.lineTo(pts[pts.length - 1].x, padT + plotH);
      ctx.closePath();
      ctx.fillStyle = grad;
      ctx.fill();

      ctx.beginPath();
      pts.forEach((p, i) => (i === 0 ? ctx.moveTo(p.x, p.y) : ctx.lineTo(p.x, p.y)));
      ctx.strokeStyle = colAccent;
      ctx.lineWidth = 2;
      ctx.lineJoin = 'round';
      ctx.stroke();
    }

    // X-axis date ticks (centered under bars; thinned on narrow canvas)
    ctx.fillStyle = colTert;
    ctx.textBaseline = 'top';
    const isBarMode = daily.length <= 14;
    let labelIndices;
    if (daily.length <= 7) {
      labelIndices = W < 360 ? [0, 2, 4, 6].filter(i => i < daily.length) : daily.map((_, i) => i);
    } else if (daily.length <= 14) {
      labelIndices = [0, Math.floor(daily.length / 2), daily.length - 1];
    } else {
      labelIndices = [0, Math.floor(daily.length / 2), daily.length - 1];
    }
    labelIndices.forEach(idx => {
      const p = pts[idx];
      if (!p) return;
      ctx.textAlign = isBarMode ? 'center' : (idx === 0 ? 'left' : (idx === daily.length - 1 ? 'right' : 'center'));
      ctx.fillText(p.d.date.slice(5), p.x, padT + plotH + 8);
    });

    // Vertical scrub line + point + glass tooltip
    const tt = document.getElementById('bento-chart-tooltip');
    if (activeIdx !== null && pts[activeIdx]) {
      const p = pts[activeIdx];
      ctx.strokeStyle = colSep;
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(Math.round(p.x) + 0.5, padT);
      ctx.lineTo(Math.round(p.x) + 0.5, padT + plotH);
      ctx.stroke();

      ctx.beginPath();
      ctx.arc(p.x, p.y, 5, 0, Math.PI * 2);
      ctx.fillStyle = colAccent;
      ctx.fill();
      ctx.lineWidth = 2;
      ctx.strokeStyle = colSurface;
      ctx.stroke();

      tt.hidden = false;
      tt.classList.toggle('day-pinned', bentoState.lockedIdx !== null && bentoState.hoverIdx === null);
      document.getElementById('bento-tt-date').textContent = p.d.date;
      document.getElementById('bento-tt-val').textContent = useCost ? fmtScaledCost(p.d.costScaled) : fmtTokensCompact(p.d.tokens);
      const en = isEn();
      const extra = useCost ? fmtTokensCompact(p.d.tokens) + (en ? ' tokens' : ' Token') :
        (currentAgg.hasPricedCost ? fmtScaledCost(p.d.costScaled) : '');
      document.getElementById('bento-tt-sub').textContent =
        (extra ? extra + ' · ' : '') + fmtInt(p.d.calls) + (en ? ' calls' : ' 次调用');
      const ttW = tt.offsetWidth || 168;
      const leftPos = (p.x + ttW + 16 > W) ? Math.max(8, p.x - ttW - 12) : (p.x + 12);
      tt.style.left = leftPos + 'px';
    } else {
      tt.hidden = true;
    }

    document.getElementById('bento-chart-span').textContent = daily.length === 1
      ? daily[0].date
      : `${daily[0].date} — ${daily[daily.length - 1].date}`;
  }

  function renderA11yTable() {
    const tbody = document.getElementById('bento-trend-a11y-tbody');
    if (!tbody || !currentAgg) return;
    tbody.innerHTML = currentAgg.daily.map(d =>
      `<tr><td>${esc(d.date)}</td><td>${currentAgg.hasPricedCost ? esc(fmtScaledCost(d.costScaled)) : '—'}</td><td>${esc(fmtInt(d.tokens))}</td><td>${esc(fmtInt(d.calls))}</td></tr>`
    ).join('');
  }

  /* ---- Storage-Style Segmented Composition Bar (Supplement #1) ---- */
  let storageView;
  function renderBentoStorageBar() {
    const bar = document.getElementById('bento-storage-bar');
    const legend = document.getElementById('bento-storage-legend');
    const countEl = document.getElementById('bento-tool-count');
    if (!bar || !legend || !allToolsAgg) return;

    const en = isEn();
    const pinned = bentoState.lockedIdx !== null
      ? currentAgg.daily[bentoState.hoverIdx ?? bentoState.lockedIdx] : null;
    const day = pinned ? allToolsAgg.daily.find(d => d.date === pinned.date) : null;
    const view = day || allToolsAgg;
    const useCost = bentoState.metric === 'cost' && currentAgg.hasPricedCost;
    if (storageView && storageView.view === view && storageView.useCost === useCost && storageView.en === en) return;
    storageView = { view, useCost, en };
    renderMiniKpis(pinned);
    const tools = day ? Array.from(day.byTool?.values() || [], t => ({...t, cost:Number(t.costScaled) / 1e12}))
      : allToolsAgg.tools.slice();
    tools.sort((a,b) => useCost ? b.cost - a.cost || b.tokens - a.tokens : b.tokens - a.tokens);
    const total = (useCost ? view.cost : view.tokens) || 1;
    const rankColors = ['var(--accent)', 'var(--day-second)', 'var(--day-third)', 'var(--day-fourth)', 'var(--day-fifth)'];
    const colorFor = tool => rankColors[Math.min(allToolsAgg.tools.findIndex(t => t.id === tool.id), rankColors.length - 1)] || rankColors[0];
    const heading = document.getElementById('bento-tool-title');
    if (heading) heading.textContent = (en ? 'Tool Breakdown' : '工具构成') + (day ? ' · ' + day.date.slice(5) : '');
    const sub = document.getElementById('bento-tool-sub');
    if (sub) sub.textContent = day
      ? (en ? 'Selected day · Tap a tool to filter the range' : '已锁定单日 · 点击工具筛选整个时段')
      : (en ? 'Click a segment or tool to filter' : '点击分段或工具筛选趋势与明细');

    if (countEl) {
      const modeTag = useCost ? '' : (en ? ' · by tokens' : ' · 按 Token');
      countEl.textContent = en
        ? `${tools.length} tool${tools.length === 1 ? '' : 's'}${modeTag}`
        : `${tools.length} 个工具${modeTag}`;
    }

    if (!tools.length) {
      clearToolHoverFocus();
      bar.innerHTML = '';
      legend.innerHTML = `<div class="bento-empty">${en ? 'No tool usage in this range' : '该时间范围内暂无工具用量'}</div>`;
      return;
    }
    clearToolHoverFocus();

    bar.innerHTML = tools.map((tr, i) => {
      const val = useCost ? tr.cost : tr.tokens;
      const pct = (val / total) * 100;
      const isSel = bentoState.toolFilter === tr.id;
      const isDim = bentoState.toolFilter && !isSel;
      const color = colorFor(tr);
      const aria = `${tr.name} ${pct.toFixed(0)}% (${useCost ? fmtScaledCost(tr.costScaled) : fmtTokensCompact(tr.tokens)})`;
      return `<button type="button" class="storage-seg${isDim ? ' is-dim' : ''}" data-tool="${esc(tr.id)}" aria-pressed="${isSel}" aria-label="${esc(aria)}" title="${esc(aria)}" style="flex:${Math.max(val, total * 0.015).toFixed(4)} 1 0;background:${color}"></button>`;
    }).join('');

    animateListFlip(legend, '.tool-row', r => r.dataset.tool, () => {
      legend.innerHTML = tools.map((tr, i) => {
        const val = useCost ? tr.cost : tr.tokens;
        const pct = (val / total) * 100;
        const isSel = bentoState.toolFilter === tr.id;
        const isDim = bentoState.toolFilter && !isSel;
        const color = colorFor(tr);
        const amtText = useCost ? fmtScaledCost(tr.costScaled) : fmtTokensCompact(tr.tokens);
        return `
        <button type="button" class="tool-row${isDim ? ' is-dim' : ''}" data-tool="${esc(tr.id)}" aria-pressed="${isSel}">
          <span class="tool-badge" aria-hidden="true">${TOOL_ICONS[tr.id] || TOOL_ICONS.other}</span>
          <span class="tool-name-wrap">
            <i class="tool-swatch" style="background:${color}" aria-hidden="true"></i>
            <span class="tool-name">${esc(tr.name)}</span>
          </span>
          <span class="tool-amt num">${esc(amtText)}</span>
          <span class="tool-pct num">${pct.toFixed(0)}%</span>
        </button>`;
      }).join('');
    });

    const bindItem = btn => {
      btn.addEventListener('click', () => {
        const id = btn.dataset.tool;
        clearToolHoverFocus();
        bentoState.toolFilter = bentoState.toolFilter === id ? null : id;
        bentoState.hoverIdx = null;
        bentoState.lockedIdx = null;
        renderBentoAll(false);
      });
      btn.addEventListener('pointerenter', () => {
        toolHoverState.hovered = btn.dataset.tool || null;
        applyToolHoverFocus();
      });
      btn.addEventListener('pointerleave', () => {
        if (toolHoverState.hovered === btn.dataset.tool) toolHoverState.hovered = null;
        applyToolHoverFocus();
      });
      btn.addEventListener('focus', () => {
        toolHoverState.focused = btn.dataset.tool || null;
        applyToolHoverFocus();
      });
      btn.addEventListener('blur', () => {
        if (toolHoverState.focused === btn.dataset.tool) toolHoverState.focused = null;
        applyToolHoverFocus();
      });
    };
    bar.querySelectorAll('.storage-seg').forEach(bindItem);
    legend.querySelectorAll('.tool-row').forEach(bindItem);
  }

  const toolHoverState = { hovered: null, focused: null };

  function clearToolHoverFocus() {
    toolHoverState.hovered = null;
    toolHoverState.focused = null;
    applyToolHoverFocus();
  }

  function applyToolHoverFocus() {
    const active = toolHoverState.hovered || toolHoverState.focused || null;
    const card = document.querySelector('.bento-tools-card');
    if (card) {
      if (active) card.setAttribute('data-tk-glass-hover-tool', active);
      else card.removeAttribute('data-tk-glass-hover-tool');
    }
    document.querySelectorAll('#bento-storage-bar .storage-seg, #bento-storage-legend .tool-row').forEach(el => {
      el.classList.toggle('is-dimmed', !!active && el.dataset.tool !== active);
    });
    highlightModelSource(active);
  }

  function highlightModelSource(src) {
    document.querySelectorAll('#bento-model-rows .model-trigger').forEach(el => {
      el.classList.toggle('is-hl', !!src && el.dataset.source === src);
    });
  }

  let lastKpiTokensStr = '';
  function setKpiTokensText(el, nextText) {
    if (!el) return;
    const changed = lastKpiTokensStr && lastKpiTokensStr !== nextText;
    lastKpiTokensStr = nextText;
    el.textContent = nextText;
    if (changed && !isReducedMotion()) {
      el.classList.remove('tk-kpi-roll');
      void el.offsetWidth;
      el.classList.add('tk-kpi-roll');
    }
  }

  /* ---- Mini KPIs: Cache Hit & Total Tokens ---- */
  function renderMiniKpis(day) {
    if (!currentAgg) return;
    const en = isEn();
    const cacheEl = document.getElementById('bento-kpi-cache');
    const savedEl = document.getElementById('bento-kpi-saved');
    const barEl = document.getElementById('bento-kpi-cache-bar');
    if (day) {
      const rate = day.tokens > 0 ? day.cr / day.tokens * 100 : 0;
      const nextCache = day.tokens ? rate.toFixed(1) + '%' : '—';
      renderCompactNumberFlow(cacheEl, nextCache, cPct, false);
      cPct = nextCache;
      savedEl.textContent = (en ? 'Read ' : '缓存读 ') + fmtTokensCompact(day.cr);
      const nextW = Math.min(100, rate).toFixed(1) + '%';
      barEl.style.width = nextW;
      triggerCacheBarSheen(barEl, nextW);
      setKpiTokensText(document.getElementById('bento-kpi-tokens'), fmtTokensCompact(day.tokens));
      document.getElementById('bento-kpi-calls').textContent = fmtInt(day.calls) + (en ? ' calls' : ' 次调用');
      document.getElementById('bento-kpi-today').textContent = day.date;
      return;
    }
    const nextCache = currentAgg.cacheHit.toFixed(1) + '%';
    if (cacheEl) {
      renderCompactNumberFlow(cacheEl, nextCache, cPct, false);
      cPct = nextCache;
    }
    if (savedEl) {
      if (currentAgg.savedScaled > 0n) {
        savedEl.textContent = en
          ? `Est. saved ${fmtScaledCost(currentAgg.savedScaled)}`
          : `估算省下 ${fmtScaledCost(currentAgg.savedScaled)}`;
      } else {
        savedEl.textContent = en
          ? `Read ${fmtTokensCompact(currentAgg.cacheRead)}`
          : `缓存读 ${fmtTokensCompact(currentAgg.cacheRead)}`;
      }
    }
    if (barEl) {
      const nextW = Math.min(100, currentAgg.cacheHit).toFixed(1) + '%';
      barEl.style.width = nextW;
      triggerCacheBarSheen(barEl, nextW);
    }

    const tokEl = document.getElementById('bento-kpi-tokens');
    const callsEl = document.getElementById('bento-kpi-calls');
    const todayEl = document.getElementById('bento-kpi-today');
    if (tokEl) setKpiTokensText(tokEl, fmtTokensCompact(currentAgg.tokens));
    const avg = currentAgg.tokens / Math.max(currentAgg.daily.length, 1);
    if (callsEl) {
      callsEl.textContent = en
        ? `${fmtInt(currentAgg.calls)} calls · ${fmtTokensCompact(avg)}/d`
        : `${fmtInt(currentAgg.calls)} 次调用 · 日均 ${fmtTokensCompact(avg)}`;
    }
    if (todayEl && todayAgg) {
      const todayCost = todayAgg.hasPricedCost ? ` · ${fmtScaledCost(todayAgg.costScaled)}` : '';
      todayEl.textContent = en
        ? `Today ${fmtTokensCompact(todayAgg.tokens)}${todayCost}`
        : `今日 ${fmtTokensCompact(todayAgg.tokens)}${todayCost}`;
    }
  }

  /* ---- Row 2: Concentric Dual Rings (Directly consumes quota.py dashboard_snapshot entries!) ---- */
  function fmtQuotaTimestamp(iso) {
    if (!iso || typeof iso !== 'string') return '';
    // ISO like 2026-12-15T11:58:00+08:00 -> 12-15 11:58
    const m = iso.match(/(\d{4})-(\d{2})-(\d{2})[T ](\d{2}:\d{2})/);
    return m ? `${m[2]}-${m[3]} ${m[4]}` : iso.slice(0, 16);
  }

  function isValidQuotaPercent(val) {
    return Number.isFinite(val) && val >= 0 && val <= 100;
  }

  function setElVisible(el, visible) {
    if (!el) return;
    el.hidden = !visible;
    el.style.display = visible ? '' : 'none';
  }

  function describeQuotaWindow(entry, en) {
    const raw = typeof entry.window === 'string' ? entry.window.trim().toLowerCase() : '';
    let minutes = entry.window_minutes;
    if (!Number.isSafeInteger(minutes) || minutes <= 0) {
      if (['5h', '5hr', '5hour', '5hours'].includes(raw)) minutes = 300;
      else if (['week', 'weekly', '7d', '1w', '1week'].includes(raw)) minutes = 10080;
      else if (['day', 'daily', '1d', '24h'].includes(raw)) minutes = 1440;
      else return null;
    }
    let shortLabel = minutes % 60 === 0 ? (minutes / 60) + 'h' : minutes + 'm';
    if (minutes === 10080) shortLabel = en ? 'Wk' : '周';
    if (minutes === 1440) shortLabel = en ? 'Day' : '日';
    const legendLabel = minutes === 10080 ? (en ? 'Weekly' : '每周')
      : minutes === 1440 ? (en ? 'Daily' : '每日') : shortLabel;
    return { minutes, shortLabel, legendLabel };
  }

  function resolveQuotaEntryState(entry) {
    if (['expired', 'stale'].includes(entry.status)) return 'stale';
    if (entry.signal === 'estimate') return 'estimated';
    return 'official';
  }

  function quotaEntryPriority(entry) {
    const fresh = ['expired', 'stale'].includes(entry.status) ? 0 : 2;
    const sig = entry.signal === 'official' ? 2 : (entry.signal === 'estimate' ? 1 : 0);
    return fresh * 10 + sig;
  }

  function formatQuotaWindowMetric(win, en) {
    if (win.ringState === 'stale') {
      return win.shortLabel + ' ' + win.pct + (en ? '% expired' : '% 已过期');
    }
    if (win.ringState === 'estimated') {
      return en ? `${win.shortLabel} ~${win.pct}%` : `${win.shortLabel} 约 ${win.pct}%`;
    }
    return `${win.shortLabel} ${win.pct}%`;
  }

  function buildQuotaNote(windows, en) {
    const primary = windows.find(w => w.ringState !== 'stale') || windows[0];
    const allStale = windows.every(w => w.ringState === 'stale');
    const anyStale = windows.some(w => w.ringState === 'stale');
    const estWin = windows.find(w => w.ringState === 'estimated') || null;
    const sampled = fmtQuotaTimestamp(primary.observedAt);

    if (allStale) {
      return sampled
        ? (en ? `Expired · sampled ${sampled}` : `已过期 · 采样于 ${sampled}`)
        : (en ? 'Expired · waiting for new snapshot' : '已过期 · 等待新快照');
    }
    if (estWin) {
      const basis = estWin.reason === 'safe_floor'
        ? (en ? 'Estimated from safe-window floor' : '基于安全窗口下限推算')
        : (en ? 'Estimated from rate-limit events' : '基于限流事件推算');
      return anyStale
        ? (en ? `${basis} · partial expired` : `${basis} · 含已过期窗口`)
        : basis;
    }
    if (anyStale) {
      return sampled
        ? (en ? `Official snapshot · ${sampled} (partial expired)` : `官方快照 · ${sampled}（含已过期窗口）`)
        : (en ? 'Official snapshot · partial expired' : '官方快照 · 含已过期窗口');
    }
    return sampled
      ? (en ? `Official snapshot · ${sampled}` : `官方快照 · ${sampled}`)
      : (en ? 'Official snapshot' : '官方快照');
  }

  function mapQuotaFromPayload(toolId) {
    const entries = DATA.quota && DATA.quota.entries;
    if (!Array.isArray(entries)) return [];
    const groups = new Map();
    for (const e of entries) {
      if (!e || e.source !== toolId || !['official', 'estimate'].includes(e.signal) ||
          !isValidQuotaPercent(e.used_percent)) continue;
      const group = toolId === 'antigravity' && typeof e.group === 'string' ? e.group.trim() : '';
      if (!groups.has(group)) groups.set(group, []);
      groups.get(group).push(e);
    }
    return Array.from(groups, ([group, rows]) => quotaTile(toolId, group, rows)).filter(Boolean);
  }

  function quotaTile(toolId, group, rawEntries) {
    const en = isEn();
    const dedupMap = new Map();
    rawEntries.forEach(entry => {
      const meta = describeQuotaWindow(entry, en);
      if (!meta) return;
      const key = meta.minutes;
      const candidate = {
        ...meta,
        pct: entry.used_percent,
        ringState: resolveQuotaEntryState(entry),
        observedAt: entry.observed_at || null,
        reason: entry.reason || '',
        priority: quotaEntryPriority(entry),
      };
      const prev = dedupMap.get(key);
      if (!prev || candidate.priority > prev.priority) {
        dedupMap.set(key, candidate);
      }
    });

    const windows = Array.from(dedupMap.values())
      .sort((a, b) => Number(a.ringState === 'stale') - Number(b.ringState === 'stale')
        || a.minutes - b.minutes)
      .slice(0, 2)
      .sort((a, b) => a.minutes - b.minutes);

    if (!windows.length) return null;

    const allStale = windows.every(w => w.ringState === 'stale');
    const anyEst = windows.some(w => w.ringState === 'estimated');
    const ringState = allStale ? 'stale' : (anyEst ? 'estimated' : 'official');

    return {
      id: toolId,
      name: group ? sourceLabel(toolId) + ' · ' + group : sourceLabel(toolId),
      ringState,
      windows,
      metricsText: windows.map(w => formatQuotaWindowMetric(w, en)).join(' · '),
      noteText: buildQuotaNote(windows, en),
    };
  }

  function resolveQuotaArcColor(win, defaultColor) {
    if (win.ringState === 'stale') return 'var(--ring-stale)';
    const pct = Math.max(0, Math.min(100, win.pct));
    if (pct >= 100) return 'var(--status-error)';
    if (pct >= 80) return 'var(--status-warning)';
    return defaultColor;
  }

  function resolveQuotaArcTone(win, defaultColor) {
    if (win.ringState === 'stale') return 'stale';
    const pct = Math.max(0, Math.min(100, win.pct));
    if (pct >= 100) return 'error';
    if (pct >= 80) return 'warn';
    return defaultColor === 'var(--accent-ring-inner)' ? 'inner' : 'accent';
  }

  function renderQuotaArcSvg(win, radius, strokeWidth, color, maskId, animateFirst) {
    const circ = 2 * Math.PI * radius;
    const pct = Math.max(0, Math.min(100, win.pct));
    const offset = circ * (1 - pct / 100);
    const isEst = win.ringState === 'estimated';
    const isStale = win.ringState === 'stale';
    const tone = resolveQuotaArcTone(win, color);
    const isLuminous = !isEst && !isStale && pct > 0;
    const arcCls = isEst
      ? 'ring-arc is-estimated'
      : (isStale ? 'ring-arc is-stale' : (isLuminous ? 'ring-arc is-luminous' : 'ring-arc is-zero'));

    if (isEst) {
      return `
        <defs>
          <mask id="${maskId}">
            <circle cx="52" cy="52" r="${radius}" fill="none" stroke="white" stroke-width="${strokeWidth + 0.5}"
              stroke-dasharray="${circ.toFixed(2)}"
              stroke-dashoffset="${(animateFirst ? circ : offset).toFixed(2)}"
              data-target-offset="${offset.toFixed(2)}"
              class="${arcCls}"/>
          </mask>
        </defs>
        <circle cx="52" cy="52" r="${radius}" fill="none" stroke="${color}" stroke-width="${strokeWidth}"
          stroke-dasharray="6 3.5" opacity="0.88" mask="url(#${maskId})"/>
      `;
    }
    if (!isLuminous) {
      return `
        <circle cx="52" cy="52" r="${radius}" stroke="${color}" stroke-width="${strokeWidth}"
          stroke-dasharray="${circ.toFixed(2)}"
          stroke-dashoffset="${(animateFirst ? circ : offset).toFixed(2)}"
          data-target-offset="${offset.toFixed(2)}"
          data-ring-tone="${tone}"
          class="${arcCls}"/>
      `;
    }
    const gradId = `${maskId}-grad`;
    const cStart = `var(--tk-glass-ring-${tone}-start)`;
    const cEnd = `var(--tk-glass-ring-${tone}-end)`;
    const arcPath = `M ${52 + radius} 52 A ${radius} ${radius} 0 1 1 ${52 - radius} 52 A ${radius} ${radius} 0 1 1 ${52 + radius} 52`;
    return `
      <defs>
        <linearGradient id="${gradId}" x1="0%" y1="0%" x2="100%" y2="100%">
          <stop offset="0%" style="stop-color:${cStart}"/>
          <stop offset="100%" style="stop-color:${cEnd}"/>
        </linearGradient>
      </defs>
      <circle cx="52" cy="52" r="${radius}" stroke="${color}" stroke-width="${strokeWidth}"
        stroke-dasharray="${circ.toFixed(2)}"
        stroke-dashoffset="${(animateFirst ? circ : offset).toFixed(2)}"
        data-target-offset="${offset.toFixed(2)}"
        data-ring-tone="${tone}"
        class="${arcCls}"/>
      <path d="${arcPath}" stroke="url(#${gradId})" stroke-width="${strokeWidth}"
        stroke-dasharray="${circ.toFixed(2)}"
        stroke-dashoffset="${(animateFirst ? circ : offset).toFixed(2)}"
        data-target-offset="${offset.toFixed(2)}"
        data-ring-tone="${tone}"
        class="ring-arc-sheen" aria-hidden="true"/>
    `;
  }

  function updateQuotaHeaderAndLegend(items, en) {
    const subEl = document.getElementById('bento-quota-sub');
    const legOuterText = document.getElementById('bento-leg-5h');
    const legInnerText = document.getElementById('bento-leg-week');
    const legWarnText = document.getElementById('bento-leg-warn');
    const legOuterItem = legOuterText ? legOuterText.closest('.legend-item') : null;
    const legInnerItem = legInnerText ? legInnerText.closest('.legend-item') : null;
    const legWarnItem = legWarnText ? legWarnText.closest('.legend-item') : null;
    const honestNote = document.getElementById('bento-quota-honest-note');

    if (legWarnText) legWarnText.textContent = en ? '≥80% warn' : '≥80% 预警';
    setElVisible(legWarnItem, true);

    if (honestNote) {
      honestNote.textContent = en
        ? 'Solid ring = official snapshot · Dashed "Est" = estimated · Gray ring = expired'
        : '实心环 = 官方快照 · 虚线「估」= 估算 · 灰环 = 已过期';
    }

    const dual = items.filter(item => item.windows.length === 2);
    const hasDual = dual.length > 0;
    setElVisible(legOuterItem, hasDual);
    setElVisible(legInnerItem, hasDual);
    if (hasDual) {
      const label = (index, fallback) => {
        const labels = new Set(dual.map(item => item.windows[index].legendLabel));
        return labels.size === 1 ? dual[0].windows[index].legendLabel : fallback;
      };
      legOuterText.textContent = (en ? 'Outer ' : '外环 ') + label(0, en ? 'short' : '短周期');
      legInnerText.textContent = (en ? 'Inner ' : '内环 ') + label(1, en ? 'long' : '长周期');
    }
    if (subEl) subEl.textContent = en ? 'Usage by window · Click a tool to filter' : '各周期已用比例 · 点击工具筛选';
  }

  function syncQuotaInactiveControls(en) {
    const toggleBtn = document.getElementById('bento-toggle-inactive-btn');
    const popSub = document.getElementById('bento-inactive-sub');
    const popSw = document.getElementById('bento-inactive-switch');
    if (popSw) popSw.setAttribute('aria-checked', String(bentoState.showInactive));
    if (inactiveTools.length > 0) {
      const names = inactiveTools.map(sourceLabel).join(en ? ', ' : '、');
      if (toggleBtn) {
        setElVisible(toggleBtn, true);
        toggleBtn.textContent = bentoState.showInactive
          ? (en ? `Hide inactive (${names})` : `隐藏近 7 天无用量工具（${names}）`)
          : (en ? `${inactiveTools.length} inactive hidden (${names})` : `已隐藏 ${inactiveTools.length} 个近 7 天无用量工具（${names}）`);
      }
      if (popSub) {
        popSub.textContent = en ? `${names} (no 7d usage)` : `${names}（近 7 天无用量）`;
      }
    } else {
      setElVisible(toggleBtn, false);
      if (popSub) popSub.textContent = en ? 'All tools active in last 7 days' : '近 7 天所有工具均有用量';
    }
  }

  function renderBentoQuotaRings() {
    const grid = document.getElementById('bento-ring-grid');
    if (!grid) return;
    const section = document.getElementById('bento-section-quota');
    const en = isEn();
    const visibleTools = availableToolIds().filter(id => bentoState.showInactive || active7dSet.has(id));
    const items = visibleTools.flatMap(mapQuotaFromPayload);

    syncQuotaInactiveControls(en);

    if (!items.length) {
      grid.innerHTML = '';
      setElVisible(section, false);
      return;
    }

    setElVisible(section, true);
    updateQuotaHeaderAndLegend(items, en);

    grid.classList.remove('cols-1', 'cols-2', 'cols-3', 'cols-5');
    if (items.length === 1) grid.classList.add('cols-1');
    else if (items.length === 2) grid.classList.add('cols-2');
    else if (items.length === 3) grid.classList.add('cols-3');
    else if (items.length >= 5) grid.classList.add('cols-5');

    const rOuter = 40;
    const rInner = 29;
    const hasDualInGrid = items.some(q => q.windows.length > 1);
    const dualInnerKinds = new Set(items.filter(q => q.windows.length > 1).map(q => q.windows[1].minutes));
    const reduced = window.matchMedia('(prefers-reduced-motion: reduce)').matches || document.documentElement.getAttribute('data-motion') === 'off';
    const animateFirst = !bentoState.ringsAnimated && !reduced;

    grid.innerHTML = items.map((q, index) => {
      const outerWin = q.windows[0];
      const innerWin = q.windows.length > 1 ? q.windows[1] : null;
      const isStale = q.ringState === 'stale';
      const center = q.windows.find(w => w.ringState !== 'stale') || outerWin;
      const isEst = center.ringState === 'estimated';
      const isSel = bentoState.toolFilter === q.id;
      const safeId = String(index);

      const outerBaseColor = (!innerWin && hasDualInGrid && dualInnerKinds.has(outerWin.minutes))
        ? 'var(--accent-ring-inner)'
        : 'var(--accent)';
      const outerCol = resolveQuotaArcColor(outerWin, outerBaseColor);
      const outerArcMarkup = renderQuotaArcSvg(outerWin, rOuter, 7.5, outerCol, `bento-mask-${safeId}-outer`, animateFirst);

      let innerTrackMarkup = '';
      let innerArcMarkup = '';
      if (innerWin) {
        const innerCol = resolveQuotaArcColor(innerWin, 'var(--accent-ring-inner)');
        innerTrackMarkup = `<circle class="ring-track" cx="52" cy="52" r="${rInner}" stroke-width="6.5"/>`;
        innerArcMarkup = renderQuotaArcSvg(innerWin, rInner, 6.5, innerCol, `bento-mask-${safeId}-inner`, animateFirst);
      }

      const centerVal = `${center.pct}%`;
      const estBadge = isEst ? `<span class="ring-est-tag">${en ? 'Est' : '估'}</span>` : '';
      const tileCls = `ring-tile${isStale ? ' is-stale' : ''}`;

      return `
        <button type="button" class="${tileCls}" data-quota-tool="${esc(q.id)}" data-quota-state="${esc(q.ringState)}" aria-pressed="${isSel}">
          <div class="ring-svg-wrap">
            <svg class="ring-svg" viewBox="0 0 104 104" aria-hidden="true">
              <circle class="ring-track" cx="52" cy="52" r="${rOuter}" stroke-width="7.5"/>
              ${innerTrackMarkup}
              ${outerArcMarkup}
              ${innerArcMarkup}
            </svg>
            <div class="ring-center">
              <span class="ring-pct num">${esc(centerVal)}</span>
              ${estBadge}
            </div>
          </div>
          <div class="ring-tool-head">
            <span class="tool-badge" style="width:20px;height:20px;border-radius:6px;" aria-hidden="true">${TOOL_ICONS[q.id] || TOOL_ICONS.other}</span>
            <span class="ring-title">${esc(q.name)}</span>
          </div>
          <div class="ring-metrics num">${esc(q.metricsText)}</div>
          <div class="ring-honest">${esc(q.noteText)}</div>
        </button>`;
    }).join('');

    if (animateFirst) {
      bentoState.ringsAnimated = true;
      requestAnimationFrame(() => {
        requestAnimationFrame(() => {
          grid.querySelectorAll('[data-target-offset]').forEach(el => {
            el.setAttribute('stroke-dashoffset', el.dataset.targetOffset);
          });
        });
      });
    }

    grid.querySelectorAll('.ring-tile').forEach((tile, idx) => {
      const q = items[idx];
      const pctEl = tile.querySelector('.ring-pct');
      if (q && pctEl) {
        const nextPct = pctEl.textContent || '';
        const prevPct = animateFirst ? nextPct.replace(/\d/g, '0') : (qPct.get(q.id) || '');
        qPct.set(q.id, nextPct);
        if (animateFirst || (prevPct && prevPct !== nextPct)) {
          renderCompactNumberFlow(pctEl, nextPct, prevPct, reduced);
        }
      }
      tile.addEventListener('click', () => {
        const id = tile.dataset.quotaTool;
        bentoState.toolFilter = bentoState.toolFilter === id ? null : id;
        bentoState.hoverIdx = null;
        bentoState.lockedIdx = null;
        renderBentoAll(false);
      });
    });
  }
  /* ---- Row 3: Per-Model Breakdown (iOS Grouped List, exact CostCore reconciliation) ---- */
  function renderBentoModels() {
    const container = document.getElementById('bento-model-rows');
    const totalEl = document.getElementById('bento-model-total-check');
    if (!container || !currentAgg) return;
    const en = isEn();

    if (totalEl) {
      if (currentAgg.hasPricedCost) {
        totalEl.textContent = en
          ? `${currentAgg.models.length} models · Total ${fmtScaledCost(currentAgg.costScaled)}`
          : `共 ${currentAgg.models.length} 个模型 · 合计 ${fmtScaledCost(currentAgg.costScaled)}`;
      } else {
        totalEl.textContent = en
          ? `${currentAgg.models.length} models · ${fmtTokensCompact(currentAgg.tokens)} tokens`
          : `共 ${currentAgg.models.length} 个模型 · 合计 ${fmtTokensCompact(currentAgg.tokens)} Token`;
      }
    }

    if (!currentAgg.models.length) {
      container.innerHTML = `<div class="bento-empty">${en ? 'No model records in this scope' : '当前范围内没有模型记录'}</div>`;
      return;
    }

    animateListFlip(container, '.model-item', r => r.querySelector('.model-trigger')?.dataset.model, () => {
      container.innerHTML = currentAgg.models.map(m => {
        const hit = m.tokens > 0 ? (m.cr / m.tokens) * 100 : 0;
        const isExp = bentoState.expandedModel === m.key;
        const costText = m.priced
          ? fmtScaledCost(m.costScaled)
          : (m.uncertain ? (en ? 'Unverified' : '口径未确认') : (en ? 'Unpriced' : '待定价'));
        const savedText = m.savedScaled > 0n ? fmtScaledCost(m.savedScaled) : '—';
        const overrideBadge = m.isUserOverride
          ? `<span class="pricing-catalog-badge pricing-override-badge">${esc(en ? 'Override' : '本地覆写')}</span>`
          : '';
        return `
        <div class="model-item">
          <button type="button" class="model-trigger" data-model="${esc(m.key)}" data-source="${esc(m.source)}" aria-expanded="${isExp}">
            <span class="model-name-cell">
              <span class="tool-badge" aria-hidden="true">${TOOL_ICONS[m.source] || TOOL_ICONS.other}</span>
              <span class="model-text-wrap">
                <span class="model-label">${esc(m.name)}</span>
                <span class="model-meta-row"><span class="model-source">${esc(sourceLabel(m.source))}</span>${overrideBadge}</span>
              </span>
            </span>
            <span class="r num">${esc(fmtTokensCompact(m.tokens))}</span>
            <span class="r hide-sm num">${hit.toFixed(0)}%</span>
            <span class="r model-cost num${m.priced ? '' : ' is-pending'}">${esc(costText)}</span>
            <svg class="chev" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M6 4l4 4-4 4"/></svg>
          </button>
          <div class="model-detail" ${isExp ? '' : 'hidden'}>
            <div><div class="md-k">${en ? 'Input' : '输入 Token'}</div><div class="md-v num">${esc(fmtTokensCompact(m.inp))}</div></div>
            <div><div class="md-k">${en ? 'Output' : '输出 Token'}</div><div class="md-v num">${esc(fmtTokensCompact(m.out))}</div></div>
            <div><div class="md-k">${en ? 'Cache Read' : '缓存读取'}</div><div class="md-v num">${esc(fmtTokensCompact(m.cr))}</div></div>
            <div><div class="md-k">${en ? 'Cache Saved' : '缓存省费'}</div><div class="md-v num">${esc(savedText)}</div></div>
            <div><div class="md-k">${en ? 'Calls' : '调用次数'}</div><div class="md-v num">${esc(fmtInt(m.calls))}</div></div>
          </div>
        </div>`;
      }).join('');
    });

    container.querySelectorAll('.model-trigger').forEach(btn => {
      btn.addEventListener('click', () => {
        const k = btn.dataset.model;
        bentoState.expandedModel = bentoState.expandedModel === k ? null : k;
        renderBentoModels();
      });
    });
  }

  function renderFilterBanner() {
    const banner = document.getElementById('bento-filter-banner');
    const textEl = document.getElementById('bento-filter-banner-text');
    if (!banner || !textEl) return;
    if (!bentoState.toolFilter) {
      banner.hidden = true;
      return;
    }
    const en = isEn();
    const name = sourceLabel(bentoState.toolFilter);
    banner.hidden = false;
    textEl.innerHTML = en
      ? `Filtered to <strong>${esc(name)}</strong>`
      : `当前仅查看 <strong>${esc(name)}</strong> 的趋势与模型明细`;
  }

  function applyBentoI18n() {
    const en = isEn();
    const setText = (id, zh, enStr) => {
      const el = document.getElementById(id);
      if (el) el.textContent = en ? enStr : zh;
    };

    const metaEl = document.getElementById('bento-brand-meta');
    if (metaEl) {
      const genDate = String(DATA.generated || anchorDay() || '').slice(0, 10);
      const modeLabel = (typeof IS_DEMO !== 'undefined' && IS_DEMO)
        ? (en ? 'Offline synthetic demo' : '离线合成数据')
        : (typeof liveConfig !== 'undefined' && liveConfig.enabled
            ? (en ? 'Live local snapshot' : '本地实时快照')
            : (en ? 'Offline local snapshot' : '本地离线快照'));
      metaEl.textContent = genDate ? `${genDate} · ${modeLabel}` : modeLabel;
    }

    const rangeSeg = document.getElementById('bento-range-seg');
    if (rangeSeg) {
      rangeSeg.setAttribute('aria-label', en ? 'Time range' : '统计时间范围');
      const labels = en
        ? { today: 'Today', '7d': '7D', '30d': '30D', all: 'All' }
        : { today: '今日', '7d': '7 天', '30d': '30 天', all: '全部' };
      rangeSeg.querySelectorAll('button[data-range]').forEach(b => {
        if (labels[b.dataset.range]) b.textContent = labels[b.dataset.range];
      });
    }

    const metricSeg = document.getElementById('bento-metric-seg');
    if (metricSeg) {
      metricSeg.setAttribute('aria-label', en ? 'Primary metric' : '主指标切换');
      const mCost = metricSeg.querySelector('[data-metric="cost"]');
      const mTok = metricSeg.querySelector('[data-metric="tokens"]');
      if (mCost) mCost.textContent = en ? 'Spend' : '花费';
      if (mTok) mTok.textContent = en ? 'Tokens' : 'Token';
    }

    setText('bento-bar-prev-cap', '上期', 'Prev');
    setText('bento-bar-curr-cap', '本期', 'Curr');
    setText('bento-chart-hint', '滑动或使用方向键刷选单日，上方数字实时同步', 'Hover or use arrow keys to scrub daily values');
    setText('bento-th-date', '日期', 'Date');
    setText('bento-th-cost', '估算花费', 'Est. Spend');
    setText('bento-th-tok', '总 Token', 'Total Tokens');
    setText('bento-th-calls', '调用次数', 'Calls');
    setText('bento-tool-title', '工具构成', 'Tool Breakdown');
    setText('bento-tool-sub', '点击分段或工具筛选趋势与明细', 'Click a segment or tool to filter');
    setText('bento-cache-title', '缓存命中', 'Cache Hit');
    setText('bento-tokens-title', '总 Token', 'Total Tokens');
    setText('bento-quota-title', '套餐额度', 'Subscription Quotas');
    setText('bento-leg-warn', '≥80% 预警', '≥80% Alert');
    setText('bento-replay-title', '换个模型，费用会变多少？', 'What would another model cost?');
    setText('bento-model-title', '按模型明细', 'Model Breakdown');
    setText('bento-model-sub', '按官方参考价估算，点击任意行展开输入、输出与缓存拆解', 'Official reference estimates · Click any row for token breakdown');
    setText('bento-price-shortcut', '设置单价', 'Set prices');
    setText('bento-col-model', '模型 / 工具', 'Model / Tool');
    setText('bento-col-tokens', 'Token', 'Tokens');
    setText('bento-col-cache', '缓存命中', 'Cache Hit');
    setText('bento-col-cost', '估算花费', 'Est. Spend');
    setText('bento-insights-title', '深度分析与数据体检', 'Deep Analysis & Diagnostics');
    setText('bento-insights-desc', '变化归因 · 14×24 作息热力图 · 项目透镜 · ATB 任务成本 · 数据可信度 · 费用账本 · 成就中心 · Token 年鉴', 'Attribution · 14×24 Heatmap · Project Lens · ATB Task Cost · Provenance · Cost Ledger · Achievements · Almanac');
    setText('open-deep-analysis-btn', '打开深度分析', 'Open Deep Analysis');
    setText('close-deep-analysis-btn', '← 返回主看板', '← Back to Overview');
    setText('bento-filter-clear-btn', '恢复全部工具', 'Show all tools');
    setText('bento-inactive-label', '显示不常用工具', 'Show inactive tools');
    setText('pop-deep-label', '深度分析与数据体检', 'Deep Analysis');
    setText('pop-deep-sub', '归因 · 热力图 · 项目 · ATB 任务', 'Attribution · Heatmap · Projects · ATB');
    setText('pop-deep-btn', '打开', 'Open');
    setText('pop-feedback', '反馈', 'Feedback');
    setText('bento-share-btn-label', '分享卡片', 'Share card');
    setText('bento-share-title', '分享匿名卡片', 'Share anonymous card');
    setText('bento-share-sub', '纯本地生成 PNG，不含项目路径、会话标题或备注', 'Generated locally as PNG — no project paths, session titles, or notes');
    setText('bento-share-copy-label', '复制图片', 'Copy PNG');
    setText('bento-share-download', '保存 PNG', 'Download PNG');

    const shareBtn = document.getElementById('bento-share-btn');
    if (shareBtn) {
      const shareAria = en ? 'Share anonymized PNG summary card' : '分享匿名 PNG 卡片';
      shareBtn.setAttribute('aria-label', shareAria);
      shareBtn.setAttribute('title', shareAria);
    }
    const shareAspectSeg = document.getElementById('bento-share-aspect-seg');
    if (shareAspectSeg) {
      shareAspectSeg.setAttribute('aria-label', en ? 'Card aspect ratio' : '卡片比例');
      const wBtn = shareAspectSeg.querySelector('[data-share-aspect="wide"]');
      const sBtn = shareAspectSeg.querySelector('[data-share-aspect="square"]');
      if (wBtn) {
        const wLbl = en ? 'Wide 16:9 (2400×1260)' : '宽屏 16:9（2400×1260）';
        wBtn.setAttribute('aria-label', wLbl);
        wBtn.setAttribute('title', en ? 'Wide 16:9' : '宽屏 16:9');
      }
      if (sBtn) {
        const sLbl = en ? 'Square 1:1 (2160×2160)' : '方图 1:1（2160×2160）';
        sBtn.setAttribute('aria-label', sLbl);
        sBtn.setAttribute('title', en ? 'Square 1:1' : '方图 1:1');
      }
    }
    const shareThemeSeg = document.getElementById('bento-share-theme-seg');
    if (shareThemeSeg) {
      shareThemeSeg.setAttribute('aria-label', en ? 'Card theme' : '卡片外观');
      const dBtn = shareThemeSeg.querySelector('[data-share-theme="dark"]');
      const lBtn = shareThemeSeg.querySelector('[data-share-theme="light"]');
      if (dBtn) dBtn.textContent = en ? 'Dark' : '深色';
      if (lBtn) lBtn.textContent = en ? 'Light' : '浅色';
    }
    const shareSkinSeg = document.getElementById('bento-share-skin-seg');
    if (shareSkinSeg) {
      shareSkinSeg.setAttribute('aria-label', en ? 'Card finish' : '卡片材质');
      const gBtn = shareSkinSeg.querySelector('[data-share-skin="glass"]');
      const tBtn = shareSkinSeg.querySelector('[data-share-skin="titanium"]');
      const iBtn = shareSkinSeg.querySelector('[data-share-skin="ink"]');
      if (gBtn) gBtn.textContent = en ? 'Glass' : '液态玻璃';
      if (tBtn) tBtn.textContent = en ? 'Titanium' : '钛金属';
      if (iBtn) iBtn.textContent = en ? 'Ink' : '极简墨';
    }
    const cmdkBtn = document.getElementById('bento-cmdk-btn');
    if (cmdkBtn) {
      const lbl = en ? 'Open command palette (⌘K)' : '打开命令面板 (⌘K)';
      cmdkBtn.setAttribute('aria-label', lbl);
      cmdkBtn.setAttribute('title', lbl);
    }
    const dockEl = document.getElementById('bento-glass-dock');
    if (dockEl) dockEl.setAttribute('aria-label', en ? 'Floating quick bar' : '快捷浮动栏');
    const dockRanges = document.getElementById('dock-ranges');
    if (dockRanges) {
      dockRanges.setAttribute('aria-label', en ? 'Quick time range' : '快捷时间范围');
      const r7 = dockRanges.querySelector('[data-dock-range="7d"]');
      if (r7) r7.textContent = en ? '7d' : '7天';
      const r30 = dockRanges.querySelector('[data-dock-range="30d"]');
      if (r30) r30.textContent = en ? '30d' : '30天';
      const rAll = dockRanges.querySelector('[data-dock-range="all"]');
      if (rAll) rAll.textContent = en ? 'All' : '全部';
    }
    const dockCmdk = document.getElementById('dock-cmdk-btn');
    if (dockCmdk) {
      dockCmdk.setAttribute('aria-label', en ? 'Command palette (⌘K)' : '命令面板 (⌘K)');
      dockCmdk.setAttribute('title', en ? 'Command palette (⌘K)' : '命令面板 (⌘K)');
    }
    const dockShare = document.getElementById('dock-share-btn');
    if (dockShare) {
      dockShare.setAttribute('aria-label', en ? 'Share card' : '分享匿名卡片');
      dockShare.setAttribute('title', en ? 'Share card' : '分享匿名卡片');
    }
    setText('tk-cmdk-title', '命令面板', 'Command Palette');
    setText('tk-cmdk-empty', '未找到匹配的命令', 'No matching commands');
    setText('tk-cmdk-hint-nav', '选择', 'Navigate');
    setText('tk-cmdk-hint-run', '执行', 'Run');
    setText('tk-cmdk-hint-close', '关闭', 'Close');
    const cmdkInput = document.getElementById('tk-cmdk-input');
    if (cmdkInput) {
      cmdkInput.placeholder = en
        ? 'Search ranges, theme, tools, models, or actions…'
        : '搜索范围、主题、工具、模型或操作…';
    }
    const shareClose = document.getElementById('bento-share-close');
    if (shareClose) shareClose.setAttribute('aria-label', en ? 'Close share card dialog' : '关闭分享卡片弹窗');
    const shareCanvas = document.getElementById('bento-share-canvas');
    if (shareCanvas) shareCanvas.setAttribute('aria-label', en ? 'Anonymized usage share card preview' : '匿名用量分享卡片预览');

    const inactiveSw = document.getElementById('bento-inactive-switch');
    if (inactiveSw) inactiveSw.setAttribute('aria-label', en ? 'Show inactive tools (no 7d usage)' : '显示近 7 天无用量工具');
    const setAria = (sel, zh, enStr) => {
      const el = document.querySelector(sel);
      if (el) el.setAttribute('aria-label', en ? enStr : zh);
    };
    setAria('.bento-hero-card', '核心用量与趋势', 'Core usage and trend');
    setAria('#bento-trend-a11y-table', '每日趋势精确数据', 'Daily trend exact data');
    setAria('.bento-tools-card', '工具构成', 'Tool breakdown');
    setAria('#bento-section-quota', '套餐额度监控', 'Subscription quota monitor');
    setAria('#bento-section-models', '按模型明细', 'Model breakdown');
    setAria('#bento-insights-strip', '深度分析入口', 'Deep analysis entry');
    const chartStage = document.getElementById('bento-chart-stage');
    if (chartStage && !isMountainActive()) {
      chartStage.setAttribute('aria-label', en
        ? 'Daily trend chart. Use Left and Right arrow keys to inspect a day, Escape to reset.'
        : '每日趋势图，使用左右方向键查看单日，按 Esc 返回总览');
    }
    const barEl = document.getElementById('bento-storage-bar');
    if (barEl) barEl.setAttribute('aria-label', en ? 'Tool usage segmented breakdown bar' : '工具用量分段构成条');
    syncMountainControlsUI();
  }

  function renderReplay() {
    const panel = document.getElementById('bento-replay-panel');
    if (!panel || !globalThis.TokensReplay) return;
    panel.ontoggle = renderReplay;
    if (panel.open) {
      globalThis.TokensReplay.render(document.getElementById('bento-replay'),
        currentAgg && currentAgg.costView, isEn());
    }
  }

  function renderBentoAll(instantReel) {
    if (typeof livePrepare !== 'undefined' && livePrepare) return;
    applyBentoI18n();
    computeBentoViews();
    const nowMountain = isMountainActive();
    const enteringMountain = nowMountain && !lastRenderedMountain;
    lastRenderedMountain = nowMountain;
    if (!nowMountain) cancelTerrainGrowth();
    updateRangeThumb();
    renderFilterBanner();
    updateHeroReadout(!!instantReel);
    if (enteringMountain) {
      terrainMetrics = { lastRenderMs: 0, firstFrameMs: 0, frameCount: 0 };
      startTerrainGrowth();
    } else {
      drawBentoChart();
    }
    renderA11yTable();
    renderBentoQuotaRings();
    renderBentoModels();
    renderReplay();
    // Discovery is independent of the visible metric, selected day and tool filter.
    if (DATA.cost?.schema === 1) window.__pricingUi?.maybeAutoSync(allToolsAgg.pendingModelCount);
    updateGlassDock();
    syncBorderBeam();
    if (shareModalIsOpen()) renderBentoShareModalPreview();
    runBentoEntrance();
  }

  /* ---- Interactive Event Bindings ---- */
  function closeModsPopover() {
    const pop = document.getElementById('mods-pop');
    const btn = document.getElementById('mods-btn');
    if (pop) pop.classList.remove('open');
    if (btn) btn.setAttribute('aria-expanded', 'false');
  }

  document.querySelectorAll('#bento-range-seg button[data-range]').forEach(btn => {
    btn.addEventListener('click', () => {
      const next = btn.dataset.range;
      bentoState.range = next;
      bentoState.hoverIdx = null;
      bentoState.lockedIdx = null;
      if (next !== 'all') cancelTerrainGrowth();
      // Sync with dashboard.js range state when user explicitly selects a range
      if (typeof applyRange === 'function') {
        const mapped = next === 'today' ? 'today' : (next === '7d' ? 'last7' : 'all');
        if (state.range !== mapped && applyRange(mapped)) {
          return;
        }
      }
      renderBentoAll(false);
    });
  });

  document.querySelectorAll('#bento-metric-seg button[data-metric]').forEach(btn => {
    btn.addEventListener('click', () => {
      bentoState.metric = btn.dataset.metric;
      document.querySelectorAll('#bento-metric-seg button').forEach(b => b.setAttribute('aria-pressed', String(b === btn)));
      updateHeroReadout(false);
      drawBentoChart();
    });
  });

  function setMountainPreference(enabled, persist) {
    const next = !!enabled;
    bentoState.mountainPref = next;
    bentoState.hoverIdx = null;
    bentoState.lockedIdx = null;
    if (persist !== false) {
      try { localStorage.setItem(MOUNTAIN_STORAGE_KEY, next ? '1' : '0'); } catch (_) {}
    }
    const nowMountain = isMountainActive();
    lastRenderedMountain = nowMountain;
    syncMountainControlsUI();
    updateHeroReadout(false);
    if (nowMountain) {
      terrainMetrics = { lastRenderMs: 0, firstFrameMs: 0, frameCount: 0 };
      startTerrainGrowth();
    } else {
      cancelTerrainGrowth();
      drawBentoChart();
    }
  }

  document.getElementById('bento-mountain-toggle')?.addEventListener('click', () => {
    setMountainPreference(!bentoState.mountainPref, true);
  });
  document.getElementById('bento-mountain-reset')?.addEventListener('click', () => {
    resetTerrainCamera(true);
  });

  function toggleInactiveTools() {
    bentoState.showInactive = !bentoState.showInactive;
    if (!bentoState.showInactive && bentoState.toolFilter && !active7dSet.has(bentoState.toolFilter)) {
      bentoState.toolFilter = null;
    }
    renderBentoAll(false);
  }
  document.getElementById('bento-inactive-switch')?.addEventListener('click', toggleInactiveTools);
  document.getElementById('bento-toggle-inactive-btn')?.addEventListener('click', toggleInactiveTools);
  document.getElementById('bento-filter-clear-btn')?.addEventListener('click', () => {
    bentoState.toolFilter = null;
    renderBentoAll(false);
  });

  // Deep analysis open/close & Settings shortcuts
  document.getElementById('open-deep-analysis-btn')?.addEventListener('click', () => {
    if (typeof setDeepAnalysisOpen === 'function') setDeepAnalysisOpen(true);
    syncDockVisibility();
  });
  document.getElementById('close-deep-analysis-btn')?.addEventListener('click', () => {
    if (typeof setDeepAnalysisOpen === 'function') setDeepAnalysisOpen(false, true);
    syncDockVisibility();
  });
  document.getElementById('pop-feedback')?.addEventListener('click', () => {
    closeModsPopover();
    openDashboardFeedback(document.getElementById('mods-btn'));
  });
  document.getElementById('pop-deep-btn')?.addEventListener('click', () => {
    closeModsPopover();
    if (typeof setDeepAnalysisOpen === 'function') setDeepAnalysisOpen(true);
    syncDockVisibility();
  });
  document.getElementById('bento-price-shortcut')?.addEventListener('click', () => {
    if (typeof openCostEditor === 'function') openCostEditor();
  });
  document.getElementById('pop-price-btn')?.addEventListener('click', () => {
    closeModsPopover();
    if (typeof openCostEditor === 'function') openCostEditor();
  });
  document.getElementById('pop-budget-btn')?.addEventListener('click', () => {
    closeModsPopover();
    if (typeof openBudgetEditor === 'function') openBudgetEditor();
  });
  document.getElementById('pop-credit-btn')?.addEventListener('click', () => {
    closeModsPopover();
    if (typeof openCreditEditor === 'function') openCreditEditor();
  });

  // Canvas pointer & keyboard scrub (+ 2.5D orbit drag in Mountain desktop mode)
  const chartStage = document.getElementById('bento-chart-stage');
  let dragState = { active: false, moved: false, pointerId: null, startX: 0, startY: 0, startYaw: 0, startPitch: 0 };
  let suppressNextClick = false;

  function activeSeriesLength() {
    return (currentAgg && Array.isArray(currentAgg.daily)) ? currentAgg.daily.length : 0;
  }

  function nearestChartIndex(clientX) {
    const rect = chartStage.getBoundingClientRect();
    const x = clientX - rect.left;
    if (isMountainActive()) {
      return TerrainCore.nearestDayIndex(x, activeSeriesLength(), terrainGeom.mainCrestPts);
    }
    let best = 0, bestDist = Infinity;
    chartGeom.pts.forEach((p, i) => {
      const dist = Math.abs(p.x - x);
      if (dist < bestDist) { bestDist = dist; best = i; }
    });
    return best;
  }

  function scheduleTerrainRedraw() {
    if (terrainDragRaf) return;
    terrainDragRaf = requestAnimationFrame(() => {
      terrainDragRaf = 0;
      drawBentoChart();
    });
  }

  if (chartStage) {
    chartStage.addEventListener('pointerdown', e => {
      if (!isMountainActive() || terrainGeom.staticVantage || e.button !== 0) return;
      dragState = {
        active: true,
        moved: false,
        pointerId: e.pointerId,
        startX: e.clientX,
        startY: e.clientY,
        startYaw: terrainCamera.yaw,
        startPitch: terrainCamera.pitch,
      };
    });

    chartStage.addEventListener('pointermove', e => {
      if (dragState.active && isMountainActive() && !terrainGeom.staticVantage) {
        const dx = e.clientX - dragState.startX;
        const dy = e.clientY - dragState.startY;
        if (!dragState.moved && Math.hypot(dx, dy) > 4) {
          dragState.moved = true;
          chartStage.classList.add('is-dragging');
          try { chartStage.setPointerCapture(e.pointerId); } catch (_) {}
          cancelTerrainGrowth();
          terrainProgress = 1;
          if (bentoState.hoverIdx !== null || bentoState.lockedIdx !== null) {
            bentoState.hoverIdx = null;
            bentoState.lockedIdx = null;
            updateHeroReadout(false);
          }
        }
        if (dragState.moved) {
          const nextCam = TerrainCore.clampCamera(
            dragState.startYaw + dx * 0.0042,
            dragState.startPitch + dy * 0.0032
          );
          terrainCamera.yaw = nextCam.yaw;
          terrainCamera.pitch = nextCam.pitch;
          terrainCameraMoved = true;
          scheduleTerrainRedraw();
        }
        return;
      }

      const n = isMountainActive() ? activeSeriesLength() : chartGeom.pts.length;
      if (!n) return;
      const idx = nearestChartIndex(e.clientX);
      if (idx !== bentoState.hoverIdx) {
        bentoState.hoverIdx = idx;
        updateHeroReadout(false);
        drawBentoChart();
      }
    });

    const endDrag = e => {
      if (!dragState.active) return;
      if (dragState.moved) {
        suppressNextClick = true;
        chartStage.classList.remove('is-dragging');
        if (e && e.pointerId !== undefined) {
          try { chartStage.releasePointerCapture(e.pointerId); } catch (_) {}
        }
        syncMountainControlsUI();
      }
      dragState.active = false;
      dragState.moved = false;
    };
    chartStage.addEventListener('pointerup', endDrag);
    chartStage.addEventListener('pointercancel', endDrag);

    chartStage.addEventListener('pointerleave', () => {
      if (dragState.active && dragState.moved) return;
      dragState.active = false;
      if (bentoState.hoverIdx !== null) {
        bentoState.hoverIdx = null;
        updateHeroReadout(false);
        drawBentoChart();
      }
    });

    chartStage.addEventListener('click', e => {
      if (suppressNextClick) {
        suppressNextClick = false;
        return;
      }
      const n = isMountainActive() ? activeSeriesLength() : chartGeom.pts.length;
      if (!n) return;
      const idx = nearestChartIndex(e.clientX);
      bentoState.lockedIdx = (bentoState.lockedIdx === idx) ? null : idx;
      bentoState.hoverIdx = null;
      updateHeroReadout(false);
      announceChartDay(bentoState.lockedIdx);
      drawBentoChart();
    });

    chartStage.addEventListener('dblclick', () => {
      if (isMountainActive() && !terrainGeom.staticVantage) {
        resetTerrainCamera(true);
      }
    });

    chartStage.addEventListener('keydown', e => {
      const n = isMountainActive() ? activeSeriesLength() : chartGeom.pts.length;
      if (!n) return;
      if (e.key === 'ArrowRight' || e.key === 'ArrowLeft') {
        e.preventDefault();
        cancelTerrainGrowth();
        terrainProgress = 1;
        const step = e.shiftKey ? 7 : 1;
        if (bentoState.lockedIdx === null) {
          bentoState.lockedIdx = e.key === 'ArrowRight' ? 0 : n - 1;
        } else {
          bentoState.lockedIdx = Math.max(0, Math.min(n - 1, bentoState.lockedIdx + (e.key === 'ArrowRight' ? step : -step)));
        }
        bentoState.hoverIdx = null;
        updateHeroReadout(false);
        announceChartDay(bentoState.lockedIdx);
        drawBentoChart();
      } else if (e.key === 'Home' || e.key === 'End') {
        e.preventDefault();
        cancelTerrainGrowth();
        terrainProgress = 1;
        bentoState.lockedIdx = e.key === 'Home' ? 0 : n - 1;
        bentoState.hoverIdx = null;
        updateHeroReadout(false);
        announceChartDay(bentoState.lockedIdx);
        drawBentoChart();
      } else if (e.key === 'Escape' && (bentoState.lockedIdx !== null || bentoState.hoverIdx !== null)) {
        e.preventDefault();
        bentoState.lockedIdx = null;
        bentoState.hoverIdx = null;
        updateHeroReadout(false);
        announceChartDay(null);
        drawBentoChart();
      }
    });
  }

  window.addEventListener('tk-motion-change', () => {
    if (isReducedMotion() && terrainGrowRaf) {
      cancelTerrainGrowth();
      terrainProgress = 1;
      drawBentoChart();
    }
  });

  window.addEventListener('resize', () => {
    updateRangeThumb();
    syncDockRangeThumb(true);
    if (shareModalIsOpen()) syncShareThumbs(true);
    drawBentoChart();
  }, { passive: true });

  // ---- #134 Shareable Anonymized PNG Card (100% client-side Canvas 2D, zero network) ----
  const SHARE_CARD_W = 1200;
  const SHARE_CARD_H = 630;
  const SHARE_CARD_SQ = 1080;
  const SHARE_CARD_SCALE = 2;
  const SHARE_MAX_SPARK_DAYS = 30;
  const SHARE_MAX_TOOLS = 4;
  const SHARE_MAX_MODELS = 4;
  const SHARE_FOOTER_REPO = 'github.com/LingXi-fur/tokens';
  const SHARE_FONT_STACK = '-apple-system, BlinkMacSystemFont, "SF Pro Display", "SF Pro Text", "PingFang SC", "Hiragino Sans GB", "Helvetica Neue", "Microsoft YaHei", sans-serif';

  const SHARE_THEMES = {
    dark: {
      canvas: '#000000',
      card: '#1C1C1E',
      pill: '#2C2C2E',
      track: '#2C2C2E',
      hairline: 'rgba(255,255,255,0.08)',
      textPrimary: '#F5F5F7',
      textSecondary: '#98989D',
      textTertiary: '#6E6E73',
      textOnAccent: '#F5F5F7',
      accent: '#0A84FF',
      savings: '#30D158',
      savingsBg: 'rgba(48,209,88,0.14)',
      savingsBorder: 'rgba(48,209,88,0.28)',
      sparkBar: 'rgba(10,132,255,0.42)',
      sparkPeak: 'rgba(10,132,255,0.95)',
      sparkZero: '#2C2C2E',
      series: ['#0A84FF', '#8E8E93', '#636366', '#48484A', '#3A3A3C'],
    },
    light: {
      canvas: '#E8E8ED',
      card: '#F6F6F8',
      pill: '#E2E2E8',
      track: '#E2E2E8',
      hairline: 'rgba(0,0,0,0.08)',
      textPrimary: '#1D1D1F',
      textSecondary: '#5A5A5F',
      textTertiary: '#6E6E73',
      textOnAccent: '#F6F6F8',
      accent: '#0066CC',
      savings: '#1D7E36',
      savingsBg: 'rgba(29,126,54,0.10)',
      savingsBorder: 'rgba(29,126,54,0.24)',
      sparkBar: 'rgba(0,102,204,0.38)',
      sparkPeak: 'rgba(0,102,204,0.92)',
      sparkZero: '#D8D8DF',
      series: ['#0066CC', '#6E6E73', '#8E8E93', '#AEAEB2', '#C7C7CC'],
    },
  };

  let shareCardTheme = 'dark';
  let shareCardSkin = 'glass';
  let shareCardAspect = 'wide';
  let shareLastFocus = null;

  function shareCleanLabel(value, maxWidth) {
    const cleaned = Array.from(String(value || ''))
      .filter(ch => ch >= ' ' && ch !== '\x7f')
      .join('')
      .trim();
    if (!cleaned) return 'unknown';
    let width = 0;
    let out = '';
    for (const ch of cleaned) {
      const code = ch.codePointAt(0) || 0;
      const w = (code >= 0x2E80 && code <= 0x9FFF) || (code >= 0xF900 && code <= 0xFAFF) || (code >= 0xFF00 && code <= 0xFFEF) ? 1.8 : 1.0;
      if (width + w > maxWidth) {
        out += '…';
        break;
      }
      out += ch;
      width += w;
    }
    return out;
  }

  function shareFmtMoney(amount) {
    const num = Number(amount) || 0;
    return num.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  }

  function shareFmtTokens(value) {
    const v = Math.max(0, Math.round(Number(value) || 0));
    if (v >= 1e9) return (v / 1e9).toFixed(2) + 'B';
    if (v >= 1e6) return (v / 1e6).toFixed(1) + 'M';
    if (v >= 1e3) return (v / 1e3).toFixed(1) + 'k';
    return String(v);
  }

  function shareFmtPct(ratio) {
    const pct = Math.max(0, Math.min(100, (Number(ratio) || 0) * 100));
    if (pct > 0 && pct < 1) return '<1%';
    return Math.round(pct) + '%';
  }

  function shareRangeLabel(rangeKey, days, en) {
    if (rangeKey === 'today') return en ? 'Today' : '今日';
    if (rangeKey === '7d') return en ? '7D' : '7 天';
    if (rangeKey === '30d') return en ? '30D' : '30 天';
    if (rangeKey === 'all') return en ? 'All' : '全部';
    return en ? `${days}d` : `${days} 天`;
  }

  function shareModalIsOpen() {
    const modal = document.getElementById('bento-share-modal');
    return !!(modal && modal.classList.contains('open'));
  }

  function buildBentoShareCardData() {
    if (!currentAgg) computeBentoViews();
    const agg = currentAgg || {
      daily: [], tools: [], models: [], tokens: 0, calls: 0,
      cacheRead: 0, cost: 0, savedScaled: 0n, hasPricedCost: false,
    };
    const en = isEn();
    const currency = (typeof costPrices !== 'undefined' && costPrices && costPrices.currency === 'CNY') ? 'CNY' : 'USD';
    const curSym = currency === 'CNY' ? '¥' : '$';
    const isDemo = typeof IS_DEMO !== 'undefined' && !!IS_DEMO;
    const allDays = Array.isArray(agg.daily) ? agg.daily : [];
    const fallbackDay = anchorDay() || '';
    const since = allDays.length ? String(allDays[0].date) : fallbackDay;
    const until = allDays.length ? String(allDays[allDays.length - 1].date) : fallbackDay;
    let periodDays = allDays.length || 1;
    if (/^\d{4}-\d{2}-\d{2}$/.test(since) && /^\d{4}-\d{2}-\d{2}$/.test(until) && since <= until) {
      const sMs = Date.parse(since + 'T00:00:00Z');
      const uMs = Date.parse(until + 'T00:00:00Z');
      periodDays = Math.max(1, Math.round((uMs - sMs) / 86400000) + 1);
    }

    const sparkSlice = allDays.slice(-SHARE_MAX_SPARK_DAYS).map(d => ({
      date: String(d.date),
      tokens: Math.max(0, Math.round(Number(d.tokens) || 0)),
    }));

    const hasPricing = !!agg.hasPricedCost && (Number(agg.cost) || 0) > 0;
    const totalTokens = Math.max(0, Math.round(Number(agg.tokens) || 0));
    const totalCalls = Math.max(0, Math.round(Number(agg.calls) || 0));
    const totalCost = hasPricing ? Math.max(0, Number(agg.cost) || 0) : 0;
    const cacheRead = Math.max(0, Math.round(Number(agg.cacheRead) || 0));
    const cacheReadShare = totalTokens > 0 ? Math.min(1, cacheRead / totalTokens) : 0;
    const cacheSavings = hasPricing ? Math.max(0, Number(agg.savedScaled || 0n) / 1e12) : 0;

    let unpricedTokens = 0;
    (agg.models || []).forEach(m => {
      if (!m.priced) unpricedTokens += Math.max(0, Math.round(Number(m.tokens) || 0));
    });
    const unpricedShare = totalTokens > 0 ? Math.min(1, unpricedTokens / totalTokens) : 0;

    const totalMetric = hasPricing ? totalCost : totalTokens;
    const rawTools = (agg.tools || []).map(t => {
      const val = hasPricing ? Math.max(0, Number(t.cost) || 0) : Math.max(0, Math.round(Number(t.tokens) || 0));
      const share = totalMetric > 0 ? Math.max(0, Math.min(1, val / totalMetric)) : 0;
      return {
        id: String(t.id || 'unknown'),
        label: shareCleanLabel(sourceLabel(t.id), 18),
        value: val,
        tokens: Math.max(0, Math.round(Number(t.tokens) || 0)),
        share,
      };
    });
    rawTools.sort((a, b) => (b.value - a.value) || (b.tokens - a.tokens) || a.id.localeCompare(b.id));

    let tools;
    if (rawTools.length <= SHARE_MAX_TOOLS) {
      tools = rawTools;
    } else {
      const head = rawTools.slice(0, SHARE_MAX_TOOLS);
      const tail = rawTools.slice(SHARE_MAX_TOOLS);
      const otherVal = tail.reduce((acc, r) => acc + r.value, 0);
      const otherTok = tail.reduce((acc, r) => acc + r.tokens, 0);
      const otherShare = tail.reduce((acc, r) => acc + r.share, 0);
      tools = otherShare > 0
        ? head.concat([{ id: 'other', label: en ? 'Other' : '其他', value: otherVal, tokens: otherTok, share: Math.min(1, otherShare) }])
        : head;
    }

    const rawModels = (agg.models || []).map(m => {
      const val = hasPricing ? Math.max(0, Number(m.cost) || 0) : Math.max(0, Math.round(Number(m.tokens) || 0));
      const share = totalMetric > 0 ? Math.max(0, Math.min(1, val / totalMetric)) : 0;
      return {
        key: shareCleanLabel(m.name, 28),
        value: val,
        tokens: Math.max(0, Math.round(Number(m.tokens) || 0)),
        share,
      };
    });
    rawModels.sort((a, b) => (b.value - a.value) || (b.tokens - a.tokens) || a.key.localeCompare(b.key));
    const models = rawModels.slice(0, SHARE_MAX_MODELS);

    const activeTools = bentoState.toolFilter
      ? [bentoState.toolFilter]
      : availableToolIds().filter(id => bentoState.showInactive || active7dSet.has(id));

    return {
      since,
      until,
      days: periodDays,
      range: bentoState.range,
      isDemo,
      currency,
      currencySymbol: curSym,
      metric: hasPricing ? 'spend' : 'tokens',
      hasPricing,
      totalCost,
      totalCostText: shareFmtMoney(totalCost),
      totalTokens,
      totalCalls,
      unpricedShare,
      cacheRead,
      cacheReadShare,
      cacheSavings,
      activeTools,
      filteredTool: bentoState.toolFilter ? shareCleanLabel(sourceLabel(bentoState.toolFilter), 18) : null,
      daily: sparkSlice,
      tools,
      models,
    };
  }

  function canvasRoundRectPath(ctx, x, y, w, h, r) {
    const rr = Math.max(0, Math.min(r, w / 2, h / 2));
    ctx.beginPath();
    ctx.moveTo(x + rr, y);
    ctx.arcTo(x + w, y, x + w, y + h, rr);
    ctx.arcTo(x + w, y + h, x, y + h, rr);
    ctx.arcTo(x, y + h, x, y, rr);
    ctx.arcTo(x, y, x + w, y, rr);
    ctx.closePath();
  }

  function fillStrokeRoundRect(ctx, x, y, w, h, r, fill, stroke, lineWidth) {
    canvasRoundRectPath(ctx, x, y, w, h, r);
    if (fill) {
      ctx.fillStyle = fill;
      ctx.fill();
    }
    if (stroke) {
      ctx.strokeStyle = stroke;
      ctx.lineWidth = lineWidth || 1;
      ctx.stroke();
    }
  }

  function setCanvasFont(ctx, size, weight) {
    ctx.font = `${weight || 400} ${size}px ${SHARE_FONT_STACK}`;
  }

  function truncateCanvasText(ctx, text, maxW) {
    const str = String(text || '');
    if (ctx.measureText(str).width <= maxW) return str;
    let lo = 0;
    let hi = str.length;
    while (lo < hi) {
      const mid = Math.ceil((lo + hi) / 2);
      if (ctx.measureText(str.slice(0, mid) + '…').width <= maxW) lo = mid;
      else hi = mid - 1;
    }
    return lo > 0 ? str.slice(0, lo) + '…' : '…';
  }

  function renderBentoShareCardCanvas(canvas, summary, opts) {
    if (!canvas || !summary) return false;
    const ctx = canvas.getContext('2d');
    if (!ctx) return false;
    const theme = (opts && opts.theme === 'light') ? 'light' : 'dark';
    const skin = (opts && (opts.skin === 'titanium' || opts.skin === 'ink')) ? opts.skin : 'glass';
    const aspect = (opts && opts.aspect === 'square') ? 'square' : 'wide';
    const cardW = aspect === 'square' ? SHARE_CARD_SQ : SHARE_CARD_W;
    const cardH = aspect === 'square' ? SHARE_CARD_SQ : SHARE_CARD_H;
    const en = opts && opts.lang ? opts.lang === 'en' : isEn();
    const basePalette = SHARE_THEMES[theme];
    const p = Object.assign({}, basePalette);
    if (skin === 'ink') {
      p.accent = theme === 'dark' ? '#F5F5F7' : '#1D1D1F';
      p.textOnAccent = theme === 'dark' ? '#111113' : '#FFFFFF';
      p.sparkPeak = theme === 'dark' ? '#F5F5F7' : '#1D1D1F';
      p.sparkBar = theme === 'dark' ? 'rgba(245,245,247,0.34)' : 'rgba(29,29,31,0.28)';
      p.series = theme === 'dark'
        ? ['#F5F5F7', '#A1A1A6', '#7C7C82', '#5A5A60', '#3E3E42']
        : ['#1D1D1F', '#5A5A60', '#7E7E84', '#A4A4AA', '#C6C6CC'];
      p.hairline = theme === 'dark' ? 'rgba(255,255,255,0.16)' : 'rgba(0,0,0,0.14)';
    } else if (skin === 'titanium') {
      p.accent = theme === 'dark' ? '#D1D1D6' : '#48484A';
      p.textOnAccent = theme === 'dark' ? '#1C1C1E' : '#F5F5F7';
      p.sparkPeak = theme === 'dark' ? '#E5E5EA' : '#2C2C2E';
      p.sparkBar = theme === 'dark' ? 'rgba(209,209,214,0.36)' : 'rgba(72,72,74,0.30)';
      p.series = theme === 'dark'
        ? ['#E5E5EA', '#B4B4BC', '#8E8E96', '#696970', '#4A4A50']
        : ['#3A3A3C', '#5C5C62', '#818187', '#A4A4AC', '#C5C5CC'];
      p.hairline = theme === 'dark' ? 'rgba(255,255,255,0.18)' : 'rgba(0,0,0,0.14)';
    }
    const hasPricing = !!summary.hasPricing;
    const isEmpty = summary.totalCalls === 0 && summary.totalTokens === 0;
    const curSym = summary.currencySymbol || '$';

    const copy = en ? {
      subtitle: summary.isDemo ? 'Local-first AI Coding Usage · Synthetic demo' : 'Local-first AI Coding Usage',
      heroSpend: 'Estimated spend',
      heroTokens: 'Total tokens',
      tokensUnit: 'tokens',
      callsOne: n => `${n} call`,
      callsMany: n => `${n} calls`,
      unpricedSuffix: pct => `${pct}% unpriced`,
      noRefPrice: 'no reference price',
      cacheSaved: amt => `Saved ~${amt} via prompt cache`,
      cacheReadShare: pct => `Cache read ${pct}%`,
      dailyActivity: 'Daily activity',
      lastNDays: n => `Last ${n}d`,
      peak: v => `peak ${v}`,
      tools: 'Tool breakdown',
      models: 'Top models',
      bySpend: 'by spend',
      byTokens: 'by tokens',
      empty: 'No usage in this period',
      footerLeft: summary.isDemo ? 'tokens · Synthetic demo · zero upload' : 'tokens · 100% local · zero upload',
      footerRef: 'official ref. rates',
    } : {
      subtitle: summary.isDemo ? '本地 AI 编程用量 · 合成演示' : '本地 AI 编程用量',
      heroSpend: '估算花费',
      heroTokens: '总 token',
      tokensUnit: 'token',
      callsOne: n => `${n} 次调用`,
      callsMany: n => `${n} 次调用`,
      unpricedSuffix: pct => `${pct}% 待定价`,
      noRefPrice: '暂无官方参考价',
      cacheSaved: amt => `提示缓存约省 ${amt}`,
      cacheReadShare: pct => `缓存读占比 ${pct}%`,
      dailyActivity: '每日活动',
      lastNDays: n => `近 ${n} 天`,
      peak: v => `峰值 ${v}`,
      tools: '工具分布',
      models: '主力模型',
      bySpend: '按花费',
      byTokens: '按 token',
      empty: '此时间段内暂无用量',
      footerLeft: summary.isDemo ? 'tokens · 合成演示 · 零上传' : 'tokens · 100% 本地 · 零上传',
      footerRef: '按官方参考价估算',
    };

    if (canvas.width !== cardW * SHARE_CARD_SCALE) canvas.width = cardW * SHARE_CARD_SCALE;
    if (canvas.height !== cardH * SHARE_CARD_SCALE) canvas.height = cardH * SHARE_CARD_SCALE;
    ctx.setTransform(SHARE_CARD_SCALE, 0, 0, SHARE_CARD_SCALE, 0, 0);
    ctx.textBaseline = 'alphabetic';

    // Backdrop canvas per selected skin (keeps outer corner pixels pure #000/#E8E8ED on glass skin)
    if (skin === 'titanium') {
      const bgGrad = ctx.createLinearGradient(0, 0, cardW, cardH);
      if (theme === 'dark') {
        bgGrad.addColorStop(0, '#1B1C20');
        bgGrad.addColorStop(0.5, '#111216');
        bgGrad.addColorStop(1, '#202126');
      } else {
        bgGrad.addColorStop(0, '#DFDFE5');
        bgGrad.addColorStop(0.5, '#ECECF0');
        bgGrad.addColorStop(1, '#D6D6DD');
      }
      ctx.fillStyle = bgGrad;
      ctx.fillRect(0, 0, cardW, cardH);
      ctx.save();
      ctx.strokeStyle = theme === 'dark' ? 'rgba(255,255,255,0.024)' : 'rgba(0,0,0,0.022)';
      ctx.lineWidth = 1;
      for (let by = 6; by < cardH; by += 8) {
        ctx.beginPath();
        ctx.moveTo(0, by + 0.5);
        ctx.lineTo(cardW, by + 0.5);
        ctx.stroke();
      }
      ctx.restore();
    } else if (skin === 'ink') {
      ctx.fillStyle = theme === 'dark' ? '#09090B' : '#F4F4F2';
      ctx.fillRect(0, 0, cardW, cardH);
    } else {
      ctx.fillStyle = p.canvas;
      ctx.fillRect(0, 0, cardW, cardH);
      // Restrained interior ambient glow kept well clear of outer corner pixels
      ctx.save();
      const auraX = aspect === 'square' ? cardW * 0.5 : 340;
      const auraY = aspect === 'square' ? 300 : 290;
      const auraR = aspect === 'square' ? 480 : 440;
      const aura = ctx.createRadialGradient(auraX, auraY, 24, auraX, auraY, auraR);
      if (theme === 'dark') {
        aura.addColorStop(0, 'rgba(10,132,255,0.22)');
        aura.addColorStop(0.55, 'rgba(10,132,255,0.06)');
        aura.addColorStop(1, 'rgba(0,0,0,0)');
      } else {
        aura.addColorStop(0, 'rgba(0,102,204,0.13)');
        aura.addColorStop(0.55, 'rgba(0,102,204,0.03)');
        aura.addColorStop(1, 'rgba(232,232,237,0)');
      }
      ctx.fillStyle = aura;
      ctx.fillRect(24, 24, cardW - 48, cardH - 48);
      ctx.restore();
    }

    // Skin-specific Bento card surface & specular top rim helper
    const drawShareBentoCard = (cx, cy, cw, ch, cr) => {
      const rad = cr || 24;
      if (skin === 'glass') {
        const cardFill = theme === 'dark' ? 'rgba(28,28,32,0.88)' : 'rgba(248,248,252,0.88)';
        const borderCol = theme === 'dark' ? 'rgba(255,255,255,0.14)' : 'rgba(60,60,67,0.12)';
        fillStrokeRoundRect(ctx, cx, cy, cw, ch, rad, cardFill, borderCol, 1);
        ctx.save();
        canvasRoundRectPath(ctx, cx + 1, cy + 1, cw - 2, ch - 2, rad - 1);
        ctx.clip();
        const topRim = ctx.createLinearGradient(cx, cy, cx, cy + 28);
        topRim.addColorStop(0, theme === 'dark' ? 'rgba(255,255,255,0.13)' : 'rgba(255,255,255,0.75)');
        topRim.addColorStop(1, 'rgba(255,255,255,0)');
        ctx.fillStyle = topRim;
        ctx.fillRect(cx, cy, cw, 28);
        ctx.restore();
      } else if (skin === 'titanium') {
        const tg = ctx.createLinearGradient(cx, cy, cx + cw, cy + ch);
        if (theme === 'dark') {
          tg.addColorStop(0, '#26272C');
          tg.addColorStop(0.5, '#1D1E22');
          tg.addColorStop(1, '#292A30');
        } else {
          tg.addColorStop(0, '#F7F7F9');
          tg.addColorStop(0.5, '#ECECF0');
          tg.addColorStop(1, '#F2F2F5');
        }
        fillStrokeRoundRect(ctx, cx, cy, cw, ch, rad, tg, p.hairline, 1.25);
        ctx.save();
        ctx.strokeStyle = theme === 'dark' ? 'rgba(255,255,255,0.22)' : 'rgba(255,255,255,0.85)';
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(cx + rad, cy + 1.5);
        ctx.lineTo(cx + cw - rad, cy + 1.5);
        ctx.stroke();
        ctx.restore();
      } else {
        const inkCard = theme === 'dark' ? '#111114' : '#FFFFFF';
        fillStrokeRoundRect(ctx, cx, cy, cw, ch, rad, inkCard, p.hairline, 1.25);
      }
    };

    const rangeTag = shareRangeLabel(summary.range, summary.days, en);
    const dateSpan = summary.since && summary.until
      ? (summary.since === summary.until ? summary.since : `${summary.since} → ${summary.until}`)
      : '—';
    const filterSuffix = summary.filteredTool ? `  ·  ${summary.filteredTool}` : '';
    const periodText = `${rangeTag}  ·  ${dateSpan}${filterSuffix}`;
    const callsLabel = (summary.totalCalls === 1 ? copy.callsOne : copy.callsMany)(fmtInt(summary.totalCalls));
    const metaBits = [];
    if (hasPricing) {
      metaBits.push(`${shareFmtTokens(summary.totalTokens)} ${copy.tokensUnit}`);
      metaBits.push(callsLabel);
      if (summary.unpricedShare >= 0.05) metaBits.push(copy.unpricedSuffix(Math.round(summary.unpricedShare * 100)));
    } else {
      metaBits.push(callsLabel);
      if (!isEmpty) metaBits.push(copy.noRefPrice);
    }
    const metricHint = hasPricing ? copy.bySpend : copy.byTokens;
    const daily = Array.isArray(summary.daily) ? summary.daily : [];
    const peakVal = daily.reduce((m, d) => Math.max(m, Number(d.tokens) || 0), 0);
    const sparkMeta = [copy.lastNDays(Math.max(1, daily.length))];
    if (peakVal > 0) sparkMeta.push(copy.peak(shareFmtTokens(peakVal)));
    const tools = Array.isArray(summary.tools) ? summary.tools : [];
    const models = (summary.models || []).slice(0, SHARE_MAX_MODELS);
    const footerLeft = hasPricing && summary.currency === 'USD'
      ? `${copy.footerLeft}  ·  ${copy.footerRef}`
      : copy.footerLeft;

    if (aspect === 'square') {
      // ===== 1:1 Square Layout (1080×1080 logical / 2160×2160 px @2x) =====
      // Header
      fillStrokeRoundRect(ctx, 52, 46, 44, 44, 12, p.accent, null, 0);
      setCanvasFont(ctx, 20, 700);
      ctx.fillStyle = p.textOnAccent;
      ctx.textAlign = 'center';
      ctx.fillText('Tk', 74, 75);

      ctx.textAlign = 'left';
      setCanvasFont(ctx, 25, 700);
      ctx.fillStyle = p.textPrimary;
      ctx.fillText('tokens', 112, 67);
      setCanvasFont(ctx, 14, 400);
      ctx.fillStyle = p.textSecondary;
      ctx.fillText(truncateCanvasText(ctx, copy.subtitle, 340), 112, 88);

      // Top-right period pill (+ optional compact DEMO badge)
      let demoPillOffset = 0;
      setCanvasFont(ctx, 14, 500);
      const maxPeriodW = summary.isDemo ? 390 : 480;
      const periodPillW = Math.max(170, Math.min(maxPeriodW, Math.ceil(ctx.measureText(periodText).width) + 34));
      const periodPillX = 1028 - periodPillW;
      fillStrokeRoundRect(ctx, periodPillX, 50, periodPillW, 36, 18, p.pill, p.hairline, 1);
      ctx.fillStyle = p.textPrimary;
      ctx.textAlign = 'center';
      ctx.fillText(truncateCanvasText(ctx, periodText, periodPillW - 24), periodPillX + periodPillW / 2, 73);
      if (summary.isDemo) {
        const demoTag = en ? 'DEMO' : '演示';
        setCanvasFont(ctx, 12, 700);
        const demoW = Math.max(54, Math.ceil(ctx.measureText(demoTag).width) + 22);
        demoPillOffset = demoW + 10;
        const demoX = periodPillX - demoPillOffset;
        if (demoX >= 420) {
          fillStrokeRoundRect(ctx, demoX, 50, demoW, 36, 18, p.savingsBg, p.savingsBorder, 1);
          ctx.fillStyle = p.savings;
          ctx.textAlign = 'center';
          ctx.fillText(demoTag, demoX + demoW / 2, 72);
        }
      }

      // Top full-width Hero card
      drawShareBentoCard(52, 118, 976, 410, 28);
      ctx.textAlign = 'left';
      setCanvasFont(ctx, 17, 500);
      ctx.fillStyle = p.textSecondary;
      ctx.fillText(hasPricing ? copy.heroSpend : copy.heroTokens, 92, 168);

      if (hasPricing) {
        const moneyStr = summary.totalCostText;
        const heroSize = moneyStr.length <= 8 ? 84 : (moneyStr.length <= 10 ? 72 : 60);
        const curSize = Math.round(heroSize * 0.60);
        const curDy = Math.round(heroSize * 0.16);
        setCanvasFont(ctx, curSize, 700);
        ctx.fillStyle = p.textSecondary;
        ctx.fillText(curSym, 92, 258 - curDy);
        const symW = ctx.measureText(curSym).width + 4;
        setCanvasFont(ctx, heroSize, 700);
        ctx.fillStyle = p.textPrimary;
        ctx.fillText(moneyStr, 92 + symW, 258);
      } else {
        const tokStr = shareFmtTokens(summary.totalTokens);
        setCanvasFont(ctx, 84, 700);
        ctx.fillStyle = p.textPrimary;
        ctx.fillText(tokStr, 92, 258);
        const tokW = ctx.measureText(tokStr).width;
        setCanvasFont(ctx, 26, 500);
        ctx.fillStyle = p.textSecondary;
        ctx.fillText(copy.tokensUnit, 92 + tokW + 12, 258);
      }

      setCanvasFont(ctx, 17, 400);
      ctx.fillStyle = p.textSecondary;
      ctx.fillText(truncateCanvasText(ctx, metaBits.join('  ·  '), 896), 92, 296);

      // Cache savings / read share pill
      if (summary.cacheSavings >= 0.005) {
        const pillText = copy.cacheSaved(curSym + shareFmtMoney(summary.cacheSavings));
        setCanvasFont(ctx, 14, 600);
        const cpW = Math.max(190, Math.min(896, Math.ceil(ctx.measureText(pillText).width) + 46));
        fillStrokeRoundRect(ctx, 92, 318, cpW, 36, 18, p.savingsBg, p.savingsBorder, 1);
        ctx.beginPath();
        ctx.arc(112, 336, 4.5, 0, Math.PI * 2);
        ctx.fillStyle = p.savings;
        ctx.fill();
        ctx.textAlign = 'left';
        ctx.fillStyle = p.savings;
        ctx.fillText(pillText, 126, 341);
      } else if (summary.cacheRead > 0 && summary.totalTokens > 0) {
        const pillText = copy.cacheReadShare((summary.cacheReadShare * 100).toFixed(1));
        setCanvasFont(ctx, 14, 500);
        const cpW = Math.max(150, Math.min(420, Math.ceil(ctx.measureText(pillText).width) + 34));
        fillStrokeRoundRect(ctx, 92, 318, cpW, 36, 18, p.pill, p.hairline, 1);
        ctx.textAlign = 'center';
        ctx.fillStyle = p.textSecondary;
        ctx.fillText(pillText, 92 + cpW / 2, 341);
      }

      // Sparkline divider + bars
      ctx.strokeStyle = p.hairline;
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(92, 370.5);
      ctx.lineTo(988, 370.5);
      ctx.stroke();

      ctx.textAlign = 'left';
      setCanvasFont(ctx, 15, 500);
      ctx.fillStyle = p.textSecondary;
      ctx.fillText(copy.dailyActivity, 92, 398);
      ctx.textAlign = 'right';
      setCanvasFont(ctx, 13, 400);
      ctx.fillStyle = p.textTertiary;
      ctx.fillText(sparkMeta.join('  ·  '), 988, 398);

      const sqChartX = 92;
      const sqChartY = 414;
      const sqChartW = 896;
      const sqChartH = 80;
      const sqBaseY = sqChartY + sqChartH;
      const sqCount = Math.max(1, daily.length);
      const sqGap = sqCount >= 18 ? 6 : 12;
      const sqBarW = Math.min(sqCount <= 3 ? 96 : sqChartW, Math.max(6, (sqChartW - sqGap * (sqCount - 1)) / sqCount));
      const sqTotalW = sqBarW * sqCount + sqGap * (sqCount - 1);
      const sqStartX = sqChartX + (sqChartW - sqTotalW) / 2;
      if (daily.length) {
        daily.forEach((d, idx) => {
          const bx = sqStartX + idx * (sqBarW + sqGap);
          const val = Number(d.tokens) || 0;
          if (peakVal <= 0 || val <= 0) {
            fillStrokeRoundRect(ctx, bx, sqBaseY - 3, sqBarW, 3, 1.5, p.sparkZero, null, 0);
            return;
          }
          const bh = Math.max(6, (val / peakVal) * sqChartH);
          const by = sqBaseY - bh;
          const fill = val === peakVal ? p.sparkPeak : p.sparkBar;
          fillStrokeRoundRect(ctx, bx, by, sqBarW, bh, Math.min(5, sqBarW / 2), fill, null, 0);
        });
        setCanvasFont(ctx, 13, 400);
        ctx.fillStyle = p.textTertiary;
        ctx.textAlign = 'left';
        ctx.fillText(daily[0].date, 92, 514);
        if (daily.length > 1) {
          ctx.textAlign = 'right';
          ctx.fillText(daily[daily.length - 1].date, 988, 514);
        }
      }

      // Bottom two Bento cards: Tool Breakdown + Top Models
      drawShareBentoCard(52, 552, 476, 430, 28);
      drawShareBentoCard(552, 552, 476, 430, 28);

      // Left card: Tool Breakdown
      ctx.textAlign = 'left';
      setCanvasFont(ctx, 17, 500);
      ctx.fillStyle = p.textSecondary;
      ctx.fillText(copy.tools, 88, 600);
      ctx.textAlign = 'right';
      setCanvasFont(ctx, 13, 400);
      ctx.fillStyle = p.textTertiary;
      ctx.fillText(metricHint, 492, 600);

      const sqSegX = 88;
      const sqSegY = 622;
      const sqSegW = 404;
      const sqSegH = 18;
      fillStrokeRoundRect(ctx, sqSegX, sqSegY, sqSegW, sqSegH, 9, p.track, null, 0);

      if (tools.length && !isEmpty) {
        const barTools = tools.filter(row => row.share > 0);
        if (barTools.length) {
          ctx.save();
          canvasRoundRectPath(ctx, sqSegX, sqSegY, sqSegW, sqSegH, 9);
          ctx.clip();
          const segGap = 2.5;
          const usableW = sqSegW - segGap * Math.max(0, barTools.length - 1);
          let cursorX = sqSegX;
          barTools.forEach((row, idx) => {
            const sw = idx === barTools.length - 1
              ? (sqSegX + sqSegW) - cursorX
              : Math.max(5, usableW * row.share);
            const colorIdx = tools.indexOf(row);
            ctx.fillStyle = p.series[Math.min(colorIdx >= 0 ? colorIdx : idx, p.series.length - 1)];
            ctx.fillRect(cursorX, sqSegY, sw, sqSegH);
            cursorX += sw + segGap;
          });
          ctx.restore();
        }

        const shownTools = tools.slice(0, 5);
        shownTools.forEach((row, idx) => {
          const ly = 682 + idx * 58;
          const color = p.series[Math.min(idx, p.series.length - 1)];
          ctx.beginPath();
          ctx.arc(93, ly - 5, 5, 0, Math.PI * 2);
          ctx.fillStyle = color;
          ctx.fill();

          const pctStr = shareFmtPct(row.share);
          ctx.textAlign = 'right';
          setCanvasFont(ctx, 16, 600);
          ctx.fillStyle = p.textPrimary;
          ctx.fillText(pctStr, 492, ly);
          const pctW = ctx.measureText(pctStr).width;

          ctx.textAlign = 'left';
          setCanvasFont(ctx, 16, 500);
          ctx.fillStyle = p.textPrimary;
          ctx.fillText(truncateCanvasText(ctx, row.label, Math.max(120, 368 - pctW)), 110, ly);

          setCanvasFont(ctx, 13, 400);
          ctx.fillStyle = p.textSecondary;
          const toolSub = hasPricing
            ? `${curSym}${shareFmtMoney(row.value)}  ·  ${shareFmtTokens(row.tokens)} ${copy.tokensUnit}`
            : `${shareFmtTokens(row.tokens)} ${copy.tokensUnit}`;
          ctx.fillText(truncateCanvasText(ctx, toolSub, 382), 110, ly + 20);

          if (idx < shownTools.length - 1) {
            ctx.strokeStyle = p.hairline;
            ctx.lineWidth = 1;
            ctx.beginPath();
            ctx.moveTo(110, ly + 32.5);
            ctx.lineTo(492, ly + 32.5);
            ctx.stroke();
          }
        });
      } else {
        ctx.textAlign = 'center';
        setCanvasFont(ctx, 15, 400);
        ctx.fillStyle = p.textTertiary;
        ctx.fillText(copy.empty, 290, 790);
      }

      // Right card: Top Models
      ctx.textAlign = 'left';
      setCanvasFont(ctx, 17, 500);
      ctx.fillStyle = p.textSecondary;
      ctx.fillText(copy.models, 588, 600);
      ctx.textAlign = 'right';
      setCanvasFont(ctx, 13, 400);
      ctx.fillStyle = p.textTertiary;
      ctx.fillText(metricHint, 992, 600);

      if (!models.length || isEmpty) {
        ctx.textAlign = 'center';
        setCanvasFont(ctx, 15, 400);
        ctx.fillStyle = p.textTertiary;
        ctx.fillText(copy.empty, 790, 790);
      } else {
        const maxShare = Math.max(...models.map(r => r.share), 0.0001);
        models.forEach((row, idx) => {
          const ry = 668 + idx * 74;
          const valText = hasPricing ? (curSym + shareFmtMoney(row.value)) : shareFmtTokens(row.tokens);
          const rightLabel = `${valText}  ·  ${shareFmtPct(row.share)}`;

          ctx.textAlign = 'right';
          setCanvasFont(ctx, 14, 500);
          const rightW = ctx.measureText(rightLabel).width;
          ctx.fillStyle = p.textSecondary;
          ctx.fillText(rightLabel, 992, ry);

          ctx.textAlign = 'left';
          setCanvasFont(ctx, 16, 600);
          ctx.fillStyle = p.textPrimary;
          ctx.fillText(truncateCanvasText(ctx, row.key, Math.max(110, 388 - rightW)), 588, ry);

          fillStrokeRoundRect(ctx, 588, ry + 14, 404, 8, 4, p.track, null, 0);
          if (row.share > 0) {
            const barFillW = Math.max(8, 404 * (row.share / maxShare));
            fillStrokeRoundRect(ctx, 588, ry + 14, barFillW, 8, 4, p.series[Math.min(idx, p.series.length - 1)], null, 0);
          }

          setCanvasFont(ctx, 12, 400);
          ctx.fillStyle = p.textTertiary;
          ctx.fillText(`${shareFmtTokens(row.tokens)} ${copy.tokensUnit}`, 588, ry + 38);
        });
      }

      // Footer bar
      ctx.textAlign = 'left';
      setCanvasFont(ctx, 14, 400);
      ctx.fillStyle = p.textTertiary;
      ctx.fillText(truncateCanvasText(ctx, footerLeft, 640), 52, 1028);
      ctx.textAlign = 'right';
      setCanvasFont(ctx, 14, 500);
      ctx.fillStyle = p.textSecondary;
      ctx.fillText(SHARE_FOOTER_REPO, 1028, 1028);
      return true;
    }

    // ===== 16:9 Wide Layout (1200×630 logical / 2400×1260 px @2x) =====
    // Top row: brand mark + subtitle
    fillStrokeRoundRect(ctx, 48, 36, 40, 40, 11, p.accent, null, 0);
    setCanvasFont(ctx, 18, 700);
    ctx.fillStyle = p.textOnAccent;
    ctx.textAlign = 'center';
    ctx.fillText('Tk', 68, 62);

    ctx.textAlign = 'left';
    setCanvasFont(ctx, 22, 700);
    ctx.fillStyle = p.textPrimary;
    ctx.fillText('tokens', 102, 55);
    setCanvasFont(ctx, 13, 400);
    ctx.fillStyle = p.textSecondary;
    ctx.fillText(copy.subtitle, 102, 74);

    // Top-right period pill
    setCanvasFont(ctx, 13, 500);
    const periodPillW = Math.max(180, Math.min(520, Math.ceil(ctx.measureText(periodText).width) + 34));
    const periodPillX = 1152 - periodPillW;
    fillStrokeRoundRect(ctx, periodPillX, 39, periodPillW, 34, 17, p.pill, p.hairline, 1);
    ctx.fillStyle = p.textPrimary;
    ctx.textAlign = 'center';
    ctx.fillText(truncateCanvasText(ctx, periodText, periodPillW - 24), periodPillX + periodPillW / 2, 61);

    // Two Bento cards
    drawShareBentoCard(48, 108, 560, 432);
    drawShareBentoCard(628, 108, 524, 432);

    // ---- Left Hero Card ----
    ctx.textAlign = 'left';
    setCanvasFont(ctx, 15, 500);
    ctx.fillStyle = p.textSecondary;
    ctx.fillText(hasPricing ? copy.heroSpend : copy.heroTokens, 84, 156);

    if (hasPricing) {
      const moneyStr = summary.totalCostText;
      const heroSize = moneyStr.length <= 8 ? 68 : (moneyStr.length <= 10 ? 58 : 50);
      const curSize = Math.round(heroSize * 0.62);
      const curDy = Math.round(heroSize * 0.16);
      setCanvasFont(ctx, curSize, 700);
      ctx.fillStyle = p.textSecondary;
      ctx.fillText(curSym, 84, 232 - curDy);
      const symW = ctx.measureText(curSym).width + 3;
      setCanvasFont(ctx, heroSize, 700);
      ctx.fillStyle = p.textPrimary;
      ctx.fillText(moneyStr, 84 + symW, 232);
    } else {
      const tokStr = shareFmtTokens(summary.totalTokens);
      setCanvasFont(ctx, 68, 700);
      ctx.fillStyle = p.textPrimary;
      ctx.fillText(tokStr, 84, 232);
      const tokW = ctx.measureText(tokStr).width;
      setCanvasFont(ctx, 22, 500);
      ctx.fillStyle = p.textSecondary;
      ctx.fillText(copy.tokensUnit, 84 + tokW + 10, 232);
    }

    setCanvasFont(ctx, 15, 400);
    ctx.fillStyle = p.textSecondary;
    ctx.fillText(truncateCanvasText(ctx, metaBits.join('  ·  '), 488), 84, 268);

    // Cache savings pill (or subtle cache read share pill)
    if (summary.cacheSavings >= 0.005) {
      const pillText = copy.cacheSaved(curSym + shareFmtMoney(summary.cacheSavings));
      setCanvasFont(ctx, 13, 600);
      const cpW = Math.max(180, Math.min(488, Math.ceil(ctx.measureText(pillText).width) + 42));
      fillStrokeRoundRect(ctx, 84, 290, cpW, 32, 16, p.savingsBg, p.savingsBorder, 1);
      ctx.beginPath();
      ctx.arc(102, 306, 4, 0, Math.PI * 2);
      ctx.fillStyle = p.savings;
      ctx.fill();
      ctx.textAlign = 'left';
      ctx.fillStyle = p.savings;
      ctx.fillText(pillText, 114, 311);
    } else if (summary.cacheRead > 0 && summary.totalTokens > 0) {
      const pillText = copy.cacheReadShare((summary.cacheReadShare * 100).toFixed(1));
      setCanvasFont(ctx, 13, 500);
      const cpW = Math.max(140, Math.min(340, Math.ceil(ctx.measureText(pillText).width) + 32));
      fillStrokeRoundRect(ctx, 84, 290, cpW, 32, 16, p.pill, p.hairline, 1);
      ctx.textAlign = 'center';
      ctx.fillStyle = p.textSecondary;
      ctx.fillText(pillText, 84 + cpW / 2, 311);
    }

    // Daily activity sparkline
    ctx.strokeStyle = p.hairline;
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(84, 350.5);
    ctx.lineTo(572, 350.5);
    ctx.stroke();

    ctx.textAlign = 'left';
    setCanvasFont(ctx, 13, 500);
    ctx.fillStyle = p.textSecondary;
    ctx.fillText(copy.dailyActivity, 84, 378);

    ctx.textAlign = 'right';
    setCanvasFont(ctx, 12, 400);
    ctx.fillStyle = p.textTertiary;
    ctx.fillText(sparkMeta.join('  ·  '), 572, 378);

    const chartX = 84;
    const chartY = 396;
    const chartW = 488;
    const chartH = 84;
    const baselineY = chartY + chartH;
    const count = Math.max(1, daily.length);
    const gap = count >= 18 ? 4 : 6;
    const barW = Math.min(count <= 3 ? 64 : chartW, Math.max(4, (chartW - gap * (count - 1)) / count));
    const totalBarsW = barW * count + gap * (count - 1);
    const startX = chartX + (chartW - totalBarsW) / 2;

    if (daily.length) {
      daily.forEach((d, idx) => {
        const bx = startX + idx * (barW + gap);
        const val = Number(d.tokens) || 0;
        if (peakVal <= 0 || val <= 0) {
          fillStrokeRoundRect(ctx, bx, baselineY - 3, barW, 3, 1.5, p.sparkZero, null, 0);
          return;
        }
        const bh = Math.max(6, (val / peakVal) * chartH);
        const by = baselineY - bh;
        const fill = val === peakVal ? p.sparkPeak : p.sparkBar;
        fillStrokeRoundRect(ctx, bx, by, barW, bh, Math.min(4, barW / 2), fill, null, 0);
      });
      setCanvasFont(ctx, 12, 400);
      ctx.fillStyle = p.textTertiary;
      ctx.textAlign = 'left';
      ctx.fillText(daily[0].date, 84, 502);
      if (daily.length > 1) {
        ctx.textAlign = 'right';
        ctx.fillText(daily[daily.length - 1].date, 572, 502);
      }
    }

    // ---- Right Breakdown Card ----
    ctx.textAlign = 'left';
    setCanvasFont(ctx, 15, 500);
    ctx.fillStyle = p.textSecondary;
    ctx.fillText(copy.tools, 660, 156);
    ctx.textAlign = 'right';
    setCanvasFont(ctx, 12, 400);
    ctx.fillStyle = p.textTertiary;
    ctx.fillText(metricHint, 1120, 156);

    const segX = 660;
    const segY = 174;
    const segW = 460;
    const segH = 14;
    fillStrokeRoundRect(ctx, segX, segY, segW, segH, 7, p.track, null, 0);

    if (tools.length && !isEmpty) {
      const barTools = tools.filter(row => row.share > 0);
      if (barTools.length) {
        ctx.save();
        canvasRoundRectPath(ctx, segX, segY, segW, segH, 7);
        ctx.clip();
        const segGap = 2;
        const usableW = segW - segGap * Math.max(0, barTools.length - 1);
        let cursorX = segX;
        barTools.forEach((row, idx) => {
          const sw = idx === barTools.length - 1
            ? (segX + segW) - cursorX
            : Math.max(4, usableW * row.share);
          const colorIdx = tools.indexOf(row);
          ctx.fillStyle = p.series[Math.min(colorIdx >= 0 ? colorIdx : idx, p.series.length - 1)];
          ctx.fillRect(cursorX, segY, sw, segH);
          cursorX += sw + segGap;
        });
        ctx.restore();
      }

      tools.slice(0, 5).forEach((row, idx) => {
        const col = idx % 2;
        const rIdx = Math.floor(idx / 2);
        const lx = 660 + col * 240;
        const ly = 212 + rIdx * 24;
        const color = p.series[Math.min(idx, p.series.length - 1)];
        ctx.beginPath();
        ctx.arc(lx + 4, ly - 4, 4, 0, Math.PI * 2);
        ctx.fillStyle = color;
        ctx.fill();

        ctx.textAlign = 'left';
        setCanvasFont(ctx, 13, 500);
        ctx.fillStyle = p.textPrimary;
        ctx.fillText(truncateCanvasText(ctx, row.label, 152), lx + 16, ly);

        ctx.textAlign = 'right';
        ctx.fillStyle = p.textSecondary;
        ctx.fillText(shareFmtPct(row.share), lx + 220, ly);
      });
    }

    // Divider before Top models
    ctx.strokeStyle = p.hairline;
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(660, 282.5);
    ctx.lineTo(1120, 282.5);
    ctx.stroke();

    ctx.textAlign = 'left';
    setCanvasFont(ctx, 15, 500);
    ctx.fillStyle = p.textSecondary;
    ctx.fillText(copy.models, 660, 314);
    ctx.textAlign = 'right';
    setCanvasFont(ctx, 12, 400);
    ctx.fillStyle = p.textTertiary;
    ctx.fillText(metricHint, 1120, 314);

    if (!models.length || isEmpty) {
      ctx.textAlign = 'center';
      setCanvasFont(ctx, 15, 400);
      ctx.fillStyle = p.textTertiary;
      ctx.fillText(copy.empty, 890, 424);
    } else {
      const maxShare = Math.max(...models.map(r => r.share), 0.0001);
      models.forEach((row, idx) => {
        const ry = 350 + idx * 46;
        const valText = hasPricing ? (curSym + shareFmtMoney(row.value)) : shareFmtTokens(row.tokens);
        const rightLabel = `${valText}  ·  ${shareFmtPct(row.share)}`;

        ctx.textAlign = 'right';
        setCanvasFont(ctx, 13, 500);
        const rightW = ctx.measureText(rightLabel).width;
        ctx.fillStyle = p.textSecondary;
        ctx.fillText(rightLabel, 1120, ry);

        ctx.textAlign = 'left';
        setCanvasFont(ctx, 14, 500);
        ctx.fillStyle = p.textPrimary;
        ctx.fillText(truncateCanvasText(ctx, row.key, Math.max(120, 444 - rightW)), 660, ry);

        fillStrokeRoundRect(ctx, 660, ry + 10, 460, 6, 3, p.track, null, 0);
        if (row.share > 0) {
          const barFillW = Math.max(6, 460 * (row.share / maxShare));
          fillStrokeRoundRect(ctx, 660, ry + 10, barFillW, 6, 3, p.series[Math.min(idx, p.series.length - 1)], null, 0);
        }
      });
    }

    // Footer bar
    ctx.textAlign = 'left';
    setCanvasFont(ctx, 13, 400);
    ctx.fillStyle = p.textTertiary;
    ctx.fillText(footerLeft, 48, 582);
    ctx.textAlign = 'right';
    setCanvasFont(ctx, 13, 500);
    ctx.fillStyle = p.textSecondary;
    ctx.fillText(SHARE_FOOTER_REPO, 1152, 582);
    return true;
  }

  function setShareStatus(text, tone) {
    const el = document.getElementById('bento-share-status');
    if (!el) return;
    el.textContent = text || '';
    el.classList.remove('is-ok', 'is-warn');
    if (tone === 'ok') el.classList.add('is-ok');
    else if (tone === 'warn') el.classList.add('is-warn');
  }

  function syncShareThemeButtons() {
    document.querySelectorAll('#bento-share-theme-seg button[data-share-theme]').forEach(btn => {
      btn.setAttribute('aria-pressed', String(btn.dataset.shareTheme === shareCardTheme));
    });
  }

  function syncShareSkinButtons() {
    let a; document.querySelectorAll('#bento-share-skin-seg button[data-share-skin]').forEach(b => { const on = b.dataset.shareSkin === shareCardSkin; b.setAttribute('aria-pressed', String(on)); if (on) a = b; });
    document.getElementById('bento-share-preview')?.setAttribute('data-skin', shareCardSkin);
    if (a) syncSegmentedThumb(document.getElementById('bento-share-skin-seg'), a, false);
  }

  function syncShareAspectButtons() {
    let a; document.querySelectorAll('#bento-share-aspect-seg button[data-share-aspect]').forEach(b => { const on = b.dataset.shareAspect === shareCardAspect; b.setAttribute('aria-pressed', String(on)); if (on) a = b; });
    document.getElementById('bento-share-preview')?.setAttribute('data-aspect', shareCardAspect);
    if (a) syncSegmentedThumb(document.getElementById('bento-share-aspect-seg'), a, false);
  }

  function renderBentoShareModalPreview() {
    const canvas = document.getElementById('bento-share-canvas');
    if (!canvas) return null;
    syncShareAspectButtons();
    syncShareThemeButtons();
    syncShareSkinButtons();
    const summary = buildBentoShareCardData();
    renderBentoShareCardCanvas(canvas, summary, {
      theme: shareCardTheme,
      skin: shareCardSkin,
      aspect: shareCardAspect,
      lang: isEn() ? 'en' : 'zh',
    });
    return summary;
  }

  function openBentoShareModal() {
    const modal = document.getElementById('bento-share-modal');
    if (!modal) return;
    shareLastFocus = document.getElementById('bento-share-btn') || document.activeElement;
    shareCardTheme = isEffectiveDarkTheme() ? 'dark' : 'light';
    setShareStatus('', '');
    applyBentoI18n();
    renderBentoShareModalPreview();
    resetShareTilt();
    const dlBtn = document.getElementById('bento-share-download');
    if (typeof openModal === 'function') {
      openModal(modal, dlBtn, shareLastFocus);
    } else {
      modal.classList.add('open');
      modal.setAttribute('aria-hidden', 'false');
      document.body.classList.add('modal-open');
      if (dlBtn) dlBtn.focus();
    }
    requestAnimationFrame(() => syncShareThumbs(true));
    syncDockVisibility();
  }

  function closeBentoShareModal() {
    const modal = document.getElementById('bento-share-modal');
    if (!modal || !modal.classList.contains('open')) return;
    clearTimeout(copyTm);
    document.getElementById('bento-share-copy')?.classList.remove('is-copied');
    resetShareTilt();
    if (typeof closeModal === 'function') {
      closeModal(modal);
    } else {
      modal.classList.remove('open');
      modal.setAttribute('aria-hidden', 'true');
      if (!document.querySelector('.share-modal.open,.almanac-modal.open,.ach-modal.open,.help-modal.open,.modal.open')) {
        document.body.classList.remove('modal-open');
      }
      if (shareLastFocus && document.contains(shareLastFocus)) shareLastFocus.focus();
    }
    syncDockVisibility();
  }

  function downloadBentoSharePng() {
    const canvas = document.getElementById('bento-share-canvas');
    if (!canvas) return;
    renderBentoShareModalPreview();
    const aspectSuffix = shareCardAspect === 'square' ? '-square' : '';
    const filename = `tokens-card-${bentoState.range || '7d'}${aspectSuffix}.png`;
    const en = isEn();
    const trigger = href => {
      const a = document.createElement('a');
      a.href = href;
      a.download = filename;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setShareStatus(en ? `Saved ${filename}` : `已保存 ${filename}`, 'ok');
    };
    if (typeof canvas.toBlob === 'function') {
      canvas.toBlob(blob => {
        if (!blob) {
          trigger(canvas.toDataURL('image/png'));
          return;
        }
        const url = URL.createObjectURL(blob);
        trigger(url);
        setTimeout(() => URL.revokeObjectURL(url), 1000);
      }, 'image/png');
    } else {
      trigger(canvas.toDataURL('image/png'));
    }
  }

  function copyBentoSharePng() {
    const canvas = document.getElementById('bento-share-canvas');
    if (!canvas) return;
    renderBentoShareModalPreview();
    const en = isEn();
    const fallbackMsg = en
      ? 'Clipboard image copy unavailable — use Download PNG'
      : '当前环境不支持复制图片，请点击「保存 PNG」';
    if (!navigator.clipboard || typeof navigator.clipboard.write !== 'function' || typeof ClipboardItem === 'undefined') {
      setShareStatus(fallbackMsg, 'warn');
      return;
    }
    if (typeof canvas.toBlob !== 'function') {
      setShareStatus(fallbackMsg, 'warn');
      return;
    }
    canvas.toBlob(blob => {
      if (!blob) {
        setShareStatus(fallbackMsg, 'warn');
        return;
      }
      let item;
      try {
        item = new ClipboardItem({ 'image/png': blob });
      } catch (_) {
        setShareStatus(fallbackMsg, 'warn');
        return;
      }
      navigator.clipboard.write([item]).then(() => {
        if (!shareModalIsOpen()) return;
        triggerCopyMorph(document.getElementById('bento-share-copy'));
        setShareStatus(en ? 'PNG copied to clipboard' : '已复制 PNG 图片到剪贴板', 'ok');
      }).catch(() => {
        setShareStatus(fallbackMsg, 'warn');
      });
    }, 'image/png');
  }

  document.getElementById('bento-share-btn')?.addEventListener('click', openBentoShareModal);
  document.getElementById('bento-share-close')?.addEventListener('click', closeBentoShareModal);
  document.getElementById('bento-share-download')?.addEventListener('click', downloadBentoSharePng);
  document.getElementById('bento-share-copy')?.addEventListener('click', copyBentoSharePng);
  document.querySelectorAll('#bento-share-aspect-seg button[data-share-aspect]').forEach(btn => {
    btn.addEventListener('click', () => {
      shareCardAspect = btn.dataset.shareAspect === 'square' ? 'square' : 'wide';
      setShareStatus('', '');
      resetShareTilt();
      renderBentoShareModalPreview();
    });
  });
  document.querySelectorAll('#bento-share-theme-seg button[data-share-theme]').forEach(btn => {
    btn.addEventListener('click', () => {
      shareCardTheme = btn.dataset.shareTheme === 'light' ? 'light' : 'dark';
      setShareStatus('', '');
      renderBentoShareModalPreview();
    });
  });
  document.querySelectorAll('#bento-share-skin-seg button[data-share-skin]').forEach(btn => {
    btn.addEventListener('click', () => {
      const next = btn.dataset.shareSkin;
      shareCardSkin = (next === 'titanium' || next === 'ink') ? next : 'glass';
      setShareStatus('', '');
      renderBentoShareModalPreview();
    });
  });

  // Pointer-driven subtle 3D tilt + holographic specular sheen (max ±5deg)
  const shareTiltStage = document.getElementById('bento-share-tilt-stage');
  const sharePreviewCard = document.getElementById('bento-share-preview');
  function resetShareTilt() {
    if (!sharePreviewCard) return;
    sharePreviewCard.classList.remove('is-tilting');
    sharePreviewCard.style.setProperty('--tilt-x', '0deg');
    sharePreviewCard.style.setProperty('--tilt-y', '0deg');
    sharePreviewCard.style.setProperty('--sheen-op', '0');
  }
  if (shareTiltStage && sharePreviewCard) {
    shareTiltStage.addEventListener('pointermove', e => {
      if (isReducedMotion() || e.pointerType === 'touch') return;
      const rect = sharePreviewCard.getBoundingClientRect();
      if (!rect.width || !rect.height) return;
      const px = Math.max(0, Math.min(1, (e.clientX - rect.left) / rect.width));
      const py = Math.max(0, Math.min(1, (e.clientY - rect.top) / rect.height));
      const tiltY = ((px - 0.5) * 10).toFixed(2);
      const tiltX = ((0.5 - py) * 10).toFixed(2);
      sharePreviewCard.classList.add('is-tilting');
      sharePreviewCard.style.setProperty('--tilt-x', tiltX + 'deg');
      sharePreviewCard.style.setProperty('--tilt-y', tiltY + 'deg');
      sharePreviewCard.style.setProperty('--sheen-x', (px * 100).toFixed(1) + '%');
      sharePreviewCard.style.setProperty('--sheen-y', (py * 100).toFixed(1) + '%');
      sharePreviewCard.style.setProperty('--sheen-op', shareCardSkin === 'ink' ? '0' : '1');
    });
    shareTiltStage.addEventListener('pointerleave', resetShareTilt);
  }

  /* ===== #150 v0.6.0: Dynamic Island Floating Dock, Border Beam, and ⌘K Command Palette ===== */
  /* ===== #166 Liquid Glass Phase 3: Read-Only Daily Budget Waterline & Dock Pill ===== */
  function getBudgetTargets() {
    const bt = DATA && DATA.budget_targets;
    if (!bt || typeof bt !== 'object') return null;
    const rawM = bt.monthly_usd;
    const rawD = bt.daily_usd;
    const monthly = (typeof rawM === 'number' && Number.isFinite(rawM) && rawM > 0) ? rawM : null;
    const daily = (typeof rawD === 'number' && Number.isFinite(rawD) && rawD > 0) ? rawD : null;
    if (monthly === null && daily === null) return null;
    const warn = (typeof bt.warn_percent === 'number' && Number.isInteger(bt.warn_percent) && bt.warn_percent >= 1 && bt.warn_percent <= 100)
      ? bt.warn_percent
      : 80;
    return { monthly, daily, warn };
  }

  function isUsdCurrency() {
    return (typeof costPrices === 'undefined' || !costPrices || !costPrices.currency || costPrices.currency === 'USD');
  }

  function fmtBudgetLimitUsd(val) {
    if (!Number.isFinite(val)) return '—';
    if (val >= 1000) return '$' + val.toLocaleString('en-US', { maximumFractionDigits: Number.isInteger(val) ? 0 : 2 });
    return Number.isInteger(val) ? '$' + val : '$' + val.toFixed(2);
  }

  function hideBudgetWaterline() {
    const el = document.getElementById('bento-budget-waterline');
    if (!el) return;
    el.hidden = true;
    el.classList.remove('is-capped', 'is-over', 'is-edge-top', 'is-edge-bottom');
    el.removeAttribute('aria-label');
  }

  function renderBudgetWaterline(opts) {
    const el = document.getElementById('bento-budget-waterline');
    const badge = document.getElementById('bento-budget-waterline-badge');
    if (!el || !badge) return;
    const { dailyTarget, peakVal, maxVal, waterlineCapped, padL, padR, padT, plotH } = opts;
    if (dailyTarget === null || !Number.isFinite(dailyTarget) || dailyTarget <= 0 || !Number.isFinite(maxVal) || maxVal <= 0) {
      hideBudgetWaterline();
      return;
    }
    const en = isEn();
    const limitStr = fmtBudgetLimitUsd(dailyTarget);
    const isOver = !waterlineCapped && peakVal >= dailyTarget;

    el.hidden = false;
    el.style.left = padL + 'px';
    el.style.right = padR + 'px';
    el.classList.toggle('is-capped', !!waterlineCapped);
    el.classList.toggle('is-over', isOver);
    el.classList.remove('is-edge-top', 'is-edge-bottom');

    if (waterlineCapped) {
      el.style.top = '2px';
      badge.textContent = en ? `Daily ${limitStr} (> max)` : `日预算 ${limitStr}（高于上限）`;
      el.setAttribute(
        'aria-label',
        en
          ? `Daily budget ${limitStr} is above the current chart scale`
          : `日预算 ${limitStr} 高于当前图表纵轴上限`
      );
      return;
    }

    const y = padT + plotH * (1 - dailyTarget / maxVal);
    el.style.top = y.toFixed(1) + 'px';
    if (y < padT + 11) el.classList.add('is-edge-top');
    else if (y > padT + plotH - 11) el.classList.add('is-edge-bottom');
    badge.textContent = en ? `Daily ${limitStr}` : `日预算 ${limitStr}`;
    el.setAttribute(
      'aria-label',
      en
        ? (isOver ? `Daily budget ${limitStr} (exceeded on peak day)` : `Daily budget ${limitStr}`)
        : (isOver ? `日预算 ${limitStr}（峰值日已超支）` : `日预算 ${limitStr}`)
    );
  }

  function computeBudgetDockStatus() {
    const bt = getBudgetTargets();
    if (!bt || !isUsdCurrency() || !DATA.cost || typeof CostCore === 'undefined') return null;
    const rawRefDay = (typeof DATA.calendar_day === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(DATA.calendar_day))
      ? DATA.calendar_day
      : anchorDay();
    if (!rawRefDay) return null;
    const refMonth = rawRefDay.slice(0, 7);
    const monthDays = new Set();
    const todayDays = new Set([rawRefDay]);
    if (Array.isArray(DATA.cost.rows)) {
      for (let i = 0; i < DATA.cost.rows.length; i++) {
        const d = DATA.cost.rows[i][0];
        if (typeof d === 'string' && d.startsWith(refMonth) && d <= rawRefDay) monthDays.add(d);
      }
    }
    const sources = new Set();
    if (Array.isArray(DATA.cost.models)) {
      DATA.cost.models.forEach(m => { if (m && m.source) sources.add(m.source); });
    }
    const models = new Set(DATA.models || []);
    if (Array.isArray(DATA.cost.models)) {
      DATA.cost.models.forEach(m => { if (m && m.identity) models.add(m.identity); });
    }
    const cfg = (typeof costPrices !== 'undefined' && costPrices) || CostCore.defaultConfig();

    let monthlyInfo = null;
    if (bt.monthly !== null) {
      const mView = CostCore.compute(DATA.cost, { days: monthDays, models, sources, config: cfg, catalog: DATA.pricing_catalog });
      const mSpent = mView && mView.supported ? Number(mView.subtotal || 0n) / 1e12 : 0;
      const mFull = !!(mView && mView.supported && mView.fullEstimate === true && (mView.pendingCount || 0) === 0);
      monthlyInfo = {
        kind: 'monthly',
        limit: bt.monthly,
        spent: mSpent,
        pct: (mSpent / bt.monthly) * 100,
        isFull: mFull,
      };
    }

    let dailyInfo = null;
    if (bt.daily !== null) {
      const dView = CostCore.compute(DATA.cost, { days: todayDays, models, sources, config: cfg, catalog: DATA.pricing_catalog });
      const dSpent = dView && dView.supported ? Number(dView.subtotal || 0n) / 1e12 : 0;
      const dFull = !!(dView && dView.supported && dView.fullEstimate === true && (dView.pendingCount || 0) === 0);
      dailyInfo = {
        kind: 'daily',
        limit: bt.daily,
        spent: dSpent,
        pct: (dSpent / bt.daily) * 100,
        isFull: dFull,
      };
    }

    let chosen = monthlyInfo || dailyInfo;
    if (monthlyInfo && dailyInfo && dailyInfo.pct >= bt.warn && dailyInfo.pct > monthlyInfo.pct) {
      chosen = dailyInfo;
    }
    if (!chosen) return null;
    const tone = chosen.pct >= 100 ? 'over' : (chosen.pct >= bt.warn ? 'warn' : 'ok');
    return { ...chosen, warn: bt.warn, tone };
  }

  function focusSpendHeroFromDock() {
    if (isDeepAnalysisOpen() && typeof setDeepAnalysisOpen === 'function') {
      setDeepAnalysisOpen(false, true);
    }
    if (bentoState.metric !== 'cost') {
      bentoState.metric = 'cost';
      document.querySelectorAll('#bento-metric-seg button').forEach(b => {
        b.setAttribute('aria-pressed', String(b.dataset.metric === 'cost'));
      });
      updateHeroReadout(false);
      drawBentoChart();
    }
    const hero = document.querySelector('.bento-hero-card');
    if (hero) {
      if (!hero.hasAttribute('tabindex')) hero.setAttribute('tabindex', '-1');
      const reduced = isReducedMotion();
      hero.scrollIntoView({ behavior: reduced ? 'auto' : 'smooth', block: 'start' });
      setTimeout(() => { try { hero.focus({ preventScroll: true }); } catch (_) {} }, reduced ? 0 : 180);
    }
  }

  function isDeepAnalysisOpen() {
    const deep = document.getElementById('deep-analysis-view');
    return !!(deep && !deep.hidden);
  }

  function selectBentoRange(nextRange) {
    if (!['today', '7d', '30d', 'all'].includes(nextRange)) return;
    bentoState.range = nextRange;
    bentoState.hoverIdx = null;
    bentoState.lockedIdx = null;
    if (nextRange !== 'all') cancelTerrainGrowth();
    if (typeof applyRange === 'function') {
      const mapped = nextRange === 'today' ? 'today' : (nextRange === '7d' ? 'last7' : 'all');
      if (state.range !== mapped && applyRange(mapped)) return;
    }
    renderBentoAll(false);
  }

  function syncDockRangeThumb(instant) {
    const seg = document.getElementById('dock-ranges');
    const active = seg?.querySelector('button[aria-pressed="true"]') || null;
    if (seg) syncSegmentedThumb(seg, active, instant);
  }

  function syncDockVisibility() {
    const dock = document.getElementById('bento-glass-dock');
    if (!dock) return;
    const anyModalOpen = !!(
      shareModalIsOpen() ||
      cmdkIsOpen() ||
      document.querySelector('.modal.open,.share-modal.open,.almanac-modal.open,.ach-modal.open,.help-modal.open')
    );
    const shouldShow = (window.scrollY > 140) && !isDeepAnalysisOpen() && !anyModalOpen;
    dock.classList.toggle('is-visible', shouldShow);
    dock.setAttribute('aria-hidden', String(!shouldShow));
    if (shouldShow) requestAnimationFrame(() => syncDockRangeThumb(false));
  }

  function updateGlassDock() {
    const dock = document.getElementById('bento-glass-dock');
    if (!dock || !currentAgg) return;
    const valEl = document.getElementById('dock-metric-val');
    const subEl = document.getElementById('dock-metric-sub');
    const quotaEl = document.getElementById('dock-quota-pill');
    const budgetEl = document.getElementById('dock-budget-pill');
    const useCost = bentoState.metric === 'cost' && currentAgg.hasPricedCost;
    if (valEl) valEl.textContent = useCost ? fmtScaledCost(currentAgg.costScaled) : fmtTokensCompact(currentAgg.tokens);
    if (subEl) subEl.textContent = useCost ? fmtTokensCompact(currentAgg.tokens) : '';

    // Micro quota pill strictly honors v0.4.2 hide-empty rule (valid reported window only)
    if (quotaEl) {
      const visibleTools = availableToolIds().filter(id => bentoState.showInactive || active7dSet.has(id));
      const qItems = visibleTools.flatMap(mapQuotaFromPayload);
      let bestWin = null;
      for (const item of qItems) {
        const fresh = item.windows.find(w => w.ringState !== 'stale' && isValidQuotaPercent(w.pct));
        if (fresh && (!bestWin || fresh.pct > bestWin.pct)) {
          bestWin = fresh;
        }
      }
      if (bestWin) {
        quotaEl.textContent = `${bestWin.shortLabel} ${Math.round(bestWin.pct)}%`;
        quotaEl.setAttribute('data-warn', String(bestWin.pct >= 80));
        quotaEl.hidden = false;
      } else {
        quotaEl.textContent = '';
        quotaEl.removeAttribute('data-warn');
        quotaEl.hidden = true;
      }
    }

    if (budgetEl) {
      const bStatus = computeBudgetDockStatus();
      if (bStatus) {
        const en = isEn();
        const tilde = bStatus.isFull ? '' : '~';
        const pctStr = Math.round(bStatus.pct) + '%';
        const isDaily = bStatus.kind === 'daily';
        budgetEl.textContent = en
          ? `${isDaily ? 'Daily' : 'Budget'} ${tilde}${pctStr}`
          : `${isDaily ? '日预算' : '预算'} ${tilde}${pctStr}`;
        budgetEl.setAttribute('data-tone', bStatus.tone);
        const spentStr = fmtFloatCost(bStatus.spent);
        const limitStr = fmtBudgetLimitUsd(bStatus.limit);
        const estNote = bStatus.isFull ? '' : (en ? ' (estimated, some unpriced)' : '（估算，含待定价）');
        const ariaText = en
          ? `${isDaily ? 'Daily' : 'Monthly'} budget ${tilde}${pctStr}: ${spentStr} / ${limitStr}${estNote}. Click to view spend chart.`
          : `${isDaily ? '每日' : '月度'}预算 ${tilde}${pctStr}：${spentStr} / ${limitStr}${estNote}。点击返回花费图表。`;
        budgetEl.setAttribute('aria-label', ariaText);
        budgetEl.setAttribute('title', ariaText);
        budgetEl.hidden = false;
      } else {
        budgetEl.textContent = '';
        budgetEl.removeAttribute('data-tone');
        budgetEl.removeAttribute('aria-label');
        budgetEl.removeAttribute('title');
        budgetEl.hidden = true;
      }
    }

    document.querySelectorAll('#dock-ranges button[data-dock-range]').forEach(btn => {
      btn.setAttribute('aria-pressed', String(btn.dataset.dockRange === bentoState.range));
    });
    syncDockRangeThumb(false);
    syncDockVisibility();
  }

  function syncBorderBeam() {
    const heroCard = document.querySelector('.bento-hero-card');
    if (!heroCard) return;
    const pricingBusy = !!(window.__pricingUi && typeof window.__pricingUi.getState === 'function' && window.__pricingUi.getState().inFlight);
    const beacon = document.getElementById('live-beacon');
    const liveBusy = !!(beacon && (beacon.classList.contains('syncing') || beacon.classList.contains('scanning') || beacon.classList.contains('prepare')));
    heroCard.classList.toggle('tk-border-beam', !isReducedMotion() && (pricingBusy || liveBusy));
  }

  // Scroll listener (passive) + live-beacon observer for border beam
  window.addEventListener('scroll', syncDockVisibility, { passive: true });
  const liveBeaconEl = document.getElementById('live-beacon');
  if (liveBeaconEl && typeof MutationObserver === 'function') {
    new MutationObserver(syncBorderBeam).observe(liveBeaconEl, { attributes: true, attributeFilter: ['class'] });
  }
  document.querySelectorAll('#dock-ranges button[data-dock-range]').forEach(btn => {
    btn.addEventListener('click', () => selectBentoRange(btn.dataset.dockRange));
  });
  document.getElementById('dock-budget-pill')?.addEventListener('click', focusSpendHeroFromDock);
  document.getElementById('dock-share-btn')?.addEventListener('click', openBentoShareModal);

  // ---- Restrained Liquid Glass ⌘K / Ctrl+K Command Palette ----
  let cmdkActiveIdx = 0;
  let cmdkItems = [];
  let cmdkLastFocus = null;
  let cmdkStatusTimer = 0;
  let cmdkFocusTimer = 0;

  function cmdkIsOpen() {
    const modal = document.getElementById('tk-cmdk-modal');
    return !!(modal && modal.classList.contains('open'));
  }

  function setCmdkStatus(msg) {
    const el = document.getElementById('tk-cmdk-status');
    if (!el) return;
    clearTimeout(cmdkStatusTimer);
    el.textContent = msg || '';
    if (msg) cmdkStatusTimer = setTimeout(() => { el.textContent = ''; }, 1800);
  }

  function copyCmdkSnippet(text, okMsg, fallbackMsg) {
    if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
      navigator.clipboard.writeText(text).then(() => {
        setCmdkStatus(okMsg);
      }).catch(() => {
        setCmdkStatus(fallbackMsg);
      });
    } else {
      setCmdkStatus(fallbackMsg);
    }
  }

  function copyMcpConfigText() {
    const snippet = JSON.stringify({ mcpServers: { tokens: { command: 'tokens', args: ['mcp'] } } }, null, 2);
    const en = isEn();
    copyCmdkSnippet(
      snippet,
      en ? 'Copied MCP config' : '已复制 MCP 配置',
      en ? 'Run: tokens mcp --print-config' : '请运行：tokens mcp --print-config'
    );
  }

  function getSupportedCurrencies() {
    const select = document.getElementById('cost-currency');
    const out = [];
    if (select && select.options && select.options.length) {
      for (const opt of select.options) {
        const code = String(opt.value || '').trim().toUpperCase();
        if ((code === 'USD' || code === 'CNY') && !out.includes(code)) out.push(code);
      }
    }
    return out.length ? out : ['USD', 'CNY'];
  }

  function hasCustomCostRates(cfg) {
    if (!cfg || !cfg.prices || typeof cfg.prices !== 'object') return false;
    return Object.values(cfg.prices).some(entry =>
      entry && Array.isArray(entry.rates) && entry.rates.some(r => String(r || '').trim() !== '')
    );
  }

  function switchCmdkCurrency(nextCur) {
    if (nextCur !== 'USD' && nextCur !== 'CNY') return;
    const en = isEn();
    const curCfg = (typeof costPrices !== 'undefined' && costPrices)
      ? costPrices
      : (typeof CostCore !== 'undefined' ? CostCore.defaultConfig() : { v: 1, currency: 'USD', reference: true, prices: {} });
    if (curCfg.currency === nextCur) {
      closeCmdK();
      return;
    }
    if (hasCustomCostRates(curCfg)) {
      // Restore focus to the visible opener before opening #cost-modal so closing it never traps focus in hidden #tk-cmdk-input.
      closeCmdK();
      if (typeof openCostEditor === 'function') openCostEditor();
      else document.getElementById('pop-price-btn')?.click();
      const select = document.getElementById('cost-currency');
      if (select) {
        select.value = nextCur;
        select.dispatchEvent(new Event('change', { bubbles: true }));
      }
      return;
    }
    // Preserve reference flag for lossless USD round-trip; CostCore.compute ignores
    // reference when currency !== 'USD', so CNY never applies USD rates or auto-converts.
    costPrices = Object.assign({}, curCfg, { currency: nextCur });
    if (typeof costPersistConfig === 'function') costPersistConfig();
    if (typeof costPriceRevision !== 'undefined') costPriceRevision++;
    if (typeof invalidateDerived === 'function') invalidateDerived();
    const syncAll = () => {
      if (typeof lazyState !== 'undefined' && lazyState.cost) {
        if (lazyState.cost.visible || lazyState.cost.rendered) {
          if (typeof renderLazy === 'function') renderLazy('cost', true);
        } else {
          lazyState.cost = Object.assign({}, lazyState.cost, { dirty: true });
        }
      }
      const dailyDetails = document.getElementById('daily-table-details');
      if (dailyDetails && dailyDetails.open && typeof renderDailyTableContent === 'function') {
        renderDailyTableContent();
      } else {
        const dailyBody = document.getElementById('daily-tbody');
        if (dailyBody && dailyBody.childNodes && dailyBody.childNodes.length) dailyBody.innerHTML = '';
        if (typeof dailyTableRenderKey !== 'undefined') dailyTableRenderKey = null;
      }
      if (typeof renderBriefTipsNow === 'function') renderBriefTipsNow();
      if (typeof renderHud === 'function') renderHud();
      renderBentoAll(true);
    };
    if (typeof withRenderRangeScope === 'function') withRenderRangeScope(syncAll);
    else syncAll();
    closeCmdK();
    if (typeof toast === 'function') {
      const sym = nextCur === 'USD' ? '$' : '¥';
      toast(en ? `Currency switched to ${nextCur} (${sym})` : `已切换币种：${nextCur} (${sym})`);
    }
  }

  function jumpToModelReplay() {
    closeCmdK(true);
    if (isDeepAnalysisOpen() && typeof setDeepAnalysisOpen === 'function') {
      setDeepAnalysisOpen(false, false);
    }
    const panel = document.getElementById('bento-replay-panel');
    if (!panel) return;
    const wasOpen = panel.open;
    if (!wasOpen) panel.open = true;
    renderReplay();
    const reduced = isReducedMotion();
    if (typeof panel.scrollIntoView === 'function') {
      panel.scrollIntoView({ behavior: reduced ? 'auto' : 'smooth', block: 'center' });
    }
    // Re-query after the async `toggle` event (which triggers renderReplay and replaces #replay-model).
    setTimeout(() => {
      if (!document.contains(panel) || !panel.open) return;
      const focusTarget = panel.querySelector('#replay-model:not([disabled])') || panel.querySelector('summary');
      if (focusTarget && typeof focusTarget.focus === 'function') {
        try { focusTarget.focus({ preventScroll: true }); } catch (_) {}
      }
    }, reduced ? 20 : 120);
  }

  function buildCmdkCatalog() {
    const en = isEn();
    const gRange = en ? 'Range' : '时间范围';
    const gView = en ? 'Appearance' : '外观与语言';
    const gAct = en ? 'Actions' : '快捷操作';
    const gTool = en ? 'Tools' : '工具筛选';
    const gModel = en ? 'Models' : '模型单价';
    const items = [];

    const rangeEntries = [
      ['today', en ? 'Range: Today' : '切换范围：今日', 'Today'],
      ['7d', en ? 'Range: Last 7 days' : '切换范围：近 7 天', '7d'],
      ['30d', en ? 'Range: Last 30 days' : '切换范围：近 30 天', '30d'],
      ['all', en ? 'Range: All time' : '切换范围：全部', 'All'],
    ];
    rangeEntries.forEach(([key, label, hint]) => {
      items.push({
        group: gRange,
        label,
        hint: bentoState.range === key ? (en ? 'Active' : '当前') : hint,
        keywords: `range ${key} ${hint} 时间 范围 ${label}`.toLowerCase(),
        run: () => { selectBentoRange(key); closeCmdK(); },
      });
    });

    items.push({
      group: gView,
      label: en ? 'Theme: Dark' : '主题：深色',
      hint: 'Dark',
      keywords: 'theme dark 暗色 深色 主题 night',
      run: () => {
        if (typeof applyTheme === 'function') applyTheme('dark', true);
        else {
          document.documentElement.setAttribute('data-theme', 'dark');
          try { localStorage.setItem('tk-theme', 'dark'); } catch (_) {}
        }
        drawBentoChart();
        closeCmdK();
      },
    });
    items.push({
      group: gView,
      label: en ? 'Theme: Light' : '主题：柔和浅色',
      hint: 'Light',
      keywords: 'theme light 浅色 亮色 主题 day',
      run: () => {
        if (typeof applyTheme === 'function') applyTheme('light', true);
        else {
          document.documentElement.setAttribute('data-theme', 'light');
          try { localStorage.setItem('tk-theme', 'light'); } catch (_) {}
        }
        drawBentoChart();
        closeCmdK();
      },
    });
    items.push({
      group: gView,
      label: en ? 'Language: 中文 (Chinese)' : '语言：English (英文)',
      hint: en ? 'ZH' : 'EN',
      keywords: 'language lang zh en 中文 英文 语言 english chinese',
      run: () => {
        const langBtn = document.getElementById('lang-btn');
        if (langBtn) langBtn.click();
        closeCmdK();
      },
    });
    if (DATA.cost && DATA.cost.schema === 1) {
      const activeCur = (typeof costPrices !== 'undefined' && costPrices && costPrices.currency) || 'USD';
      const curMeta = {
        USD: {
          label: en ? 'Currency: USD ($)' : '币种：USD 美元 ($)',
          keywords: 'currency usd dollar $ switch 币种 货币 切换 美元',
        },
        CNY: {
          label: en ? 'Currency: CNY (¥)' : '币种：CNY 人民币 (¥)',
          keywords: 'currency cny rmb yuan ¥ switch 币种 货币 切换 人民币',
        },
      };
      getSupportedCurrencies().forEach(code => {
        const meta = curMeta[code];
        if (!meta) return;
        items.push({
          group: gView,
          label: meta.label,
          hint: activeCur === code ? (en ? 'Active' : '当前') : code,
          keywords: meta.keywords,
          run: () => { switchCmdkCurrency(code); },
        });
      });
    }

    items.push({
      group: gAct,
      label: en ? 'Send feedback' : '反馈与建议',
      hint: 'GitHub',
      keywords: 'feedback feature bug issue suggestion 反馈 建议 问题 报错',
      run: () => { closeCmdK(); openDashboardFeedback(); },
    });
    if (typeof usageMeter !== 'undefined' && usageMeter?.available()) {
      items.push({
        group: gAct,
        label: en ? 'Usage meter' : '本轮用量',
        hint: en ? 'Local' : '本机',
        keywords: 'usage meter tokens checkpoint cache scan 本轮 计量 起点 用量 缓存',
        run: () => { closeCmdK(); usageMeter.open(); },
      });
      items.push({
        group: gAct,
        label: en ? 'Look back at recent usage' : '回看最近用量',
        hint: en ? '15 min · 1 hr · 3 hr' : '15 分钟 · 1 小时 · 3 小时',
        keywords: 'recent lookback history window rewind 最近 回看 刚才 小时',
        run: () => { closeCmdK(); usageMeter.lookBack(); },
      });
    }
    items.push({
      group: gAct,
      label: en ? 'Share 2× PNG Card' : '分享 2× PNG 匿名卡片',
      hint: 'PNG',
      keywords: 'share png card export 分享 卡片 导出',
      run: () => { closeCmdK(true); openBentoShareModal(); },
    });
    const replayPanel = document.getElementById('bento-replay-panel');
    if (
      replayPanel &&
      !replayPanel.hidden &&
      typeof globalThis.TokensReplay !== 'undefined' &&
      (isDeepAnalysisOpen() || replayPanel.offsetParent !== null)
    ) {
      items.push({
        group: gAct,
        label: en ? 'What would another model cost?' : '换个模型，费用会变多少？',
        hint: en ? 'Replay' : '试算回放',
        keywords: 'replay model rate bigint compare cost what if 换个模型 费用 试算 回放',
        run: () => { jumpToModelReplay(); },
      });
    }
    items.push({
      group: gAct,
      label: en ? 'Set Model Prices' : '设置模型单价',
      hint: 'USD/CNY',
      keywords: 'price pricing cost 单价 价格 费用',
      run: () => {
        closeCmdK(true);
        if (typeof openCostEditor === 'function') openCostEditor();
        else document.getElementById('pop-price-btn')?.click();
      },
    });
    if (window.__pricingUi && typeof window.__pricingUi.isLive === 'function' && window.__pricingUi.isLive()) {
      items.push({
        group: gAct,
        label: en ? 'Fetch Public Prices' : '拉取公开价目表',
        hint: 'Live',
        keywords: 'fetch sync public prices 公开 价目表 同步 拉取',
        run: () => {
          closeCmdK(true);
          document.getElementById('bento-pricing-fetch-btn')?.click();
        },
      });
    }
    items.push({
      group: gAct,
      label: en ? 'Copy tokens mcp config' : '复制 tokens mcp 配置',
      hint: 'JSON',
      keywords: 'mcp copy json config cursor claude 复制 配置',
      run: () => { copyMcpConfigText(); },
    });
    const cliSnippets = [
      {
        cmd: 'tokens heatmap --weeks 20 --theme auto --output heatmap.svg',
        label: en ? 'Copy README heatmap CLI' : '复制 README 热力图命令',
        hint: 'SVG',
        keywords: 'copy cli heatmap readme svg auto weeks github 热力图 命令 复制',
        ok: en ? 'Copied heatmap CLI' : '已复制热力图命令',
      },
      {
        cmd: 'tokens heatmap --weeks 20 --theme glass --output heatmap-glass.svg',
        label: en ? 'Copy Liquid Glass heatmap CLI' : '复制液态玻璃热力图命令',
        hint: 'Glass',
        keywords: 'copy cli liquid glass heatmap svg 液态玻璃 热力图 命令 复制',
        ok: en ? 'Copied Liquid Glass heatmap CLI' : '已复制液态玻璃热力图命令',
      },
      {
        cmd: 'tokens card --skin glass --output card.svg',
        label: en ? 'Copy Liquid Glass card CLI' : '复制液态玻璃卡片命令',
        hint: 'Card',
        keywords: 'copy cli card svg glass skin summary share 液态玻璃 卡片 摘要 命令 复制',
        ok: en ? 'Copied Liquid Glass card CLI' : '已复制液态玻璃卡片命令',
      },
      {
        cmd: 'tokens setup status',
        label: en ? 'Copy setup status check CLI' : '复制本机集成状态检查命令',
        hint: 'CLI',
        keywords: 'copy cli setup status list check health integration 本机 集成 状态 检查 命令 复制',
        ok: en ? 'Copied setup status CLI' : '已复制集成状态命令',
      },
    ];
    cliSnippets.forEach(s => {
      items.push({
        group: gAct,
        label: s.label,
        hint: s.hint,
        keywords: s.keywords,
        run: () => {
          copyCmdkSnippet(
            s.cmd,
            s.ok,
            en ? `Run: ${s.cmd}` : `请运行：${s.cmd}`
          );
        },
      });
    });
    if (typeof TerrainCore !== 'undefined') {
      items.push({
        group: gAct,
        label: en ? 'Toggle Token Mountain View' : '切换 Token 山境视图',
        hint: 'All',
        keywords: 'mountain terrain 2.5d 山境 地形 视图',
        run: () => {
          if (bentoState.range !== 'all') selectBentoRange('all');
          setMountainPreference(!bentoState.mountainPref, true);
          closeCmdK();
        },
      });
    }
    items.push({
      group: gAct,
      label: en ? 'Open Deep Analysis' : '打开深度分析与数据体检',
      hint: 'Detail',
      keywords: 'deep analysis detail 深度 分析 体检 详版',
      run: () => {
        closeCmdK(true);
        document.getElementById('open-deep-analysis-btn')?.click();
      },
    });

    // Tools filter entries
    const toolIds = availableToolIds();
    if (bentoState.toolFilter) {
      items.push({
        group: gTool,
        label: en ? 'Show all tools (clear filter)' : '显示全部工具（清除筛选）',
        hint: 'Reset',
        keywords: 'clear reset all tools 全部 清除 筛选 工具',
        run: () => {
          bentoState.toolFilter = null;
          renderBentoAll(false);
          closeCmdK();
        },
      });
    }
    toolIds.forEach(id => {
      const name = sourceLabel(id);
      items.push({
        group: gTool,
        label: en ? `Filter tool: ${name}` : `筛选工具：${name}`,
        hint: bentoState.toolFilter === id ? (en ? 'Active' : '当前') : id,
        keywords: `tool filter ${id} ${name} 工具 筛选`.toLowerCase(),
        run: () => {
          bentoState.toolFilter = bentoState.toolFilter === id ? null : id;
          renderBentoAll(false);
          closeCmdK();
        },
      });
    });

    // Model entries jump to Set Prices modal filtered to that model
    const seenModels = new Set();
    const models = (currentAgg && Array.isArray(currentAgg.models)) ? currentAgg.models : [];
    models.slice(0, 20).forEach(m => {
      const mName = String(m.name || '').trim();
      if (!mName || seenModels.has(mName)) return;
      seenModels.add(mName);
      items.push({
        group: gModel,
        label: mName,
        hint: en ? 'Price' : '去设价',
        keywords: `model price ${mName} 模型 单价`.toLowerCase(),
        run: () => {
          closeCmdK(true);
          if (typeof openCostEditor === 'function') openCostEditor();
          else document.getElementById('pop-price-btn')?.click();
          setTimeout(() => {
            const search = document.getElementById('cost-editor-search');
            if (search) {
              search.value = mName;
              search.dispatchEvent(new Event('input', { bubbles: true }));
              search.focus();
            }
          }, 20);
        },
      });
    });

    return items;
  }

  function fuzzyMatchCmdk(item, query) {
    if (!query) return true;
    const hay = `${item.label} ${item.hint} ${item.keywords}`.toLowerCase();
    const q = query.trim().toLowerCase();
    if (!q) return true;
    if (hay.includes(q)) return true;
    // Subsequence match for crisp instant fuzzy search
    let qi = 0;
    for (let i = 0; i < hay.length && qi < q.length; i++) {
      if (hay[i] === q[qi]) qi++;
    }
    return qi === q.length;
  }

  function syncCmdkSelection() {
    const list = document.getElementById('tk-cmdk-list');
    const input = document.getElementById('tk-cmdk-input');
    if (!list) return;
    const rows = [...list.querySelectorAll('.tk-cmdk-item')];
    rows.forEach((row, i) => {
      const active = i === cmdkActiveIdx;
      row.classList.toggle('is-active', active);
      row.setAttribute('aria-selected', String(active));
      if (active && typeof row.scrollIntoView === 'function') {
        row.scrollIntoView({ block: 'nearest' });
      }
    });
    if (input) {
      if (rows.length && rows[cmdkActiveIdx]) input.setAttribute('aria-activedescendant', rows[cmdkActiveIdx].id);
      else input.removeAttribute('aria-activedescendant');
    }
  }

  function renderCmdkList(query) {
    const list = document.getElementById('tk-cmdk-list');
    const empty = document.getElementById('tk-cmdk-empty');
    if (!list) return;
    const all = buildCmdkCatalog();
    cmdkItems = all.filter(item => fuzzyMatchCmdk(item, query));
    cmdkActiveIdx = 0;
    if (!cmdkItems.length) {
      list.innerHTML = '';
      if (empty) empty.hidden = false;
      syncCmdkSelection();
      return;
    }
    if (empty) empty.hidden = true;
    let lastGroup = '';
    const html = [];
    cmdkItems.forEach((item, idx) => {
      if (item.group !== lastGroup) {
        lastGroup = item.group;
        html.push(`<li class="tk-cmdk-group" role="presentation">${esc(item.group)}</li>`);
      }
      html.push(
        `<li class="tk-cmdk-item${idx === 0 ? ' is-active' : ''}" id="tk-cmdk-opt-${idx}" role="option" aria-selected="${idx === 0}" data-cmdk-idx="${idx}">` +
        `<span class="tk-cmdk-item-main"><span class="tk-cmdk-item-dot" aria-hidden="true"></span><span class="tk-cmdk-item-label">${esc(item.label)}</span></span>` +
        `<span class="tk-cmdk-item-hint">${esc(item.hint || '')}</span>` +
        `</li>`
      );
    });
    list.innerHTML = html.join('');
    list.querySelectorAll('.tk-cmdk-item').forEach(li => {
      li.addEventListener('click', () => {
        const idx = Number(li.dataset.cmdkIdx);
        if (Number.isInteger(idx) && cmdkItems[idx]) cmdkItems[idx].run();
      });
      li.addEventListener('mouseenter', () => {
        const idx = Number(li.dataset.cmdkIdx);
        if (Number.isInteger(idx)) {
          cmdkActiveIdx = idx;
          syncCmdkSelection();
        }
      });
    });
    syncCmdkSelection();
  }

  function openCmdK(opener) {
    const modal = document.getElementById('tk-cmdk-modal');
    const input = document.getElementById('tk-cmdk-input');
    if (!modal || !input) return;
    cmdkLastFocus = opener || document.activeElement;
    applyBentoI18n();
    input.value = '';
    setCmdkStatus('');
    renderCmdkList('');
    modal.classList.add('open');
    modal.setAttribute('aria-hidden', 'false');
    syncDockVisibility();
    clearTimeout(cmdkFocusTimer);
    cmdkFocusTimer = setTimeout(() => {
      cmdkFocusTimer = 0;
      if (cmdkIsOpen()) input.focus();
    }, 10);
  }

  function closeCmdK(skipRestoreFocus) {
    const modal = document.getElementById('tk-cmdk-modal');
    if (!modal || !modal.classList.contains('open')) return;
    clearTimeout(cmdkFocusTimer);
    cmdkFocusTimer = 0;
    modal.classList.remove('open');
    modal.setAttribute('aria-hidden', 'true');
    const opener = cmdkLastFocus;
    cmdkLastFocus = null;
    syncDockVisibility();
    if (!skipRestoreFocus && opener && document.contains(opener) && typeof opener.focus === 'function') {
      opener.focus();
    }
  }

  document.getElementById('bento-cmdk-btn')?.addEventListener('click', function () { openCmdK(this); });
  document.getElementById('dock-cmdk-btn')?.addEventListener('click', function () { openCmdK(this); });
  document.getElementById('tk-cmdk-modal')?.addEventListener('click', e => {
    if (e.target && e.target.id === 'tk-cmdk-modal') closeCmdK();
  });
  document.getElementById('tk-cmdk-input')?.addEventListener('input', e => {
    renderCmdkList(e.target.value);
  });

  window.__tkHandleCmdK = function (e) {
    const isModK = (e.metaKey || e.ctrlKey) && (e.key === 'k' || e.key === 'K');
    const target = e.target;
    const isTyping = !!(
      target && (
        target.tagName === 'INPUT' ||
        target.tagName === 'TEXTAREA' ||
        target.tagName === 'SELECT' ||
        target.isContentEditable
      )
    );

    if (cmdkIsOpen()) {
      if (isModK) {
        e.preventDefault();
        closeCmdK();
        return true;
      }
      if (e.key === 'Escape') {
        e.preventDefault();
        closeCmdK();
        return true;
      }
      if (e.key === 'ArrowDown') {
        e.preventDefault();
        if (cmdkItems.length) {
          cmdkActiveIdx = (cmdkActiveIdx + 1) % cmdkItems.length;
          syncCmdkSelection();
        }
        return true;
      }
      if (e.key === 'ArrowUp') {
        e.preventDefault();
        if (cmdkItems.length) {
          cmdkActiveIdx = (cmdkActiveIdx - 1 + cmdkItems.length) % cmdkItems.length;
          syncCmdkSelection();
        }
        return true;
      }
      if (e.key === 'Enter') {
        e.preventDefault();
        if (cmdkItems[cmdkActiveIdx]) cmdkItems[cmdkActiveIdx].run();
        return true;
      }
      if (e.key === 'Tab') {
        e.preventDefault();
        document.getElementById('tk-cmdk-input')?.focus();
        return true;
      }
      return false;
    }

    if (isModK && !isDeepAnalysisOpen()) {
      if (isTyping) return true; // ignore ⌘K while typing inside inputs/textareas
      e.preventDefault();
      openCmdK(document.activeElement);
      return true;
    }
    return false;
  };

  const shareModalEl = document.getElementById('bento-share-modal');
  if (shareModalEl) {
    shareModalEl.addEventListener('click', e => {
      if (e.target === shareModalEl) closeBentoShareModal();
    });
    shareModalEl.addEventListener('keydown', e => {
      if (e.key === 'Escape') {
        e.preventDefault();
        e.stopPropagation();
        closeBentoShareModal();
      } else if (e.key === 'Tab') {
        if (typeof trapModalFocus === 'function') {
          trapModalFocus(e, shareModalEl);
        } else {
          const items = [...shareModalEl.querySelectorAll('button:not([disabled]), [tabindex]:not([tabindex="-1"])')];
          if (!items.length) return;
          const first = items[0];
          const last = items[items.length - 1];
          if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
          else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
        }
      }
    });
  }

  // Hooks called by dashboard.js
  window.__bentoOnRender = function () { renderBentoAll(false); };
  window.__bentoOnLanguage = function () { renderBentoAll(true); };
  window.__bentoRefreshTheme = function () { drawBentoChart(); };
  window.__bentoShareCardData = buildBentoShareCardData;

  // Test & screenshot helper hooks (read/write UI state without changing data math)
  window.__BENTO__ = {
    state: bentoState,
    setRange(r) {
      bentoState.range = r;
      bentoState.hoverIdx = null;
      bentoState.lockedIdx = null;
      renderBentoAll(false);
    },
    setMetric(m) {
      bentoState.metric = m;
      document.querySelectorAll('#bento-metric-seg button').forEach(b => b.setAttribute('aria-pressed', String(b.dataset.metric === m)));
      updateHeroReadout(false);
      drawBentoChart();
    },
    setMountain(on, persist) { setMountainPreference(!!on, persist !== false); },
    isMountainActive,
    resetCamera() { resetTerrainCamera(true); },
    getTerrainMetrics() { return Object.assign({}, terrainMetrics, { camera: Object.assign({}, terrainCamera), progress: terrainProgress, staticVantage: terrainGeom.staticVantage }); },
    setScrub(idx) {
      bentoState.hoverIdx = idx;
      updateHeroReadout(false);
      announceChartDay(idx);
      drawBentoChart();
    },
    clearScrub() {
      bentoState.hoverIdx = null;
      bentoState.lockedIdx = null;
      updateHeroReadout(false);
      announceChartDay(null);
      drawBentoChart();
    },
    openCmdK() { openCmdK(document.activeElement); },
    closeCmdK() { closeCmdK(); },
    setShareSkin(skin) {
      shareCardSkin = (skin === 'titanium' || skin === 'ink') ? skin : 'glass';
      renderBentoShareModalPreview();
    },
    setShareAspect(aspect) {
      shareCardAspect = aspect === 'square' ? 'square' : 'wide';
      resetShareTilt();
      renderBentoShareModalPreview();
    },
    render(instant) { renderBentoAll(!!instant); },
  };

  // #151 Restrained Pointer Specular Edge Highlight (rAF-throttled, single delegated listener)
  (function initCardSpecularEdge() {
    const root = document.getElementById('bento-view');
    if (!root) return;
    const finePointerMQ = typeof window.matchMedia === 'function'
      ? window.matchMedia('(hover: hover) and (pointer: fine)')
      : null;
    let rafId = 0;
    let pending = null;
    let activeCard = null;

    function clearLit() {
      if (activeCard) {
        activeCard.classList.remove('tk-glass-lit');
        activeCard = null;
      }
    }

    function allowSpecular() {
      return !isReducedMotion() && (!finePointerMQ || finePointerMQ.matches);
    }

    root.addEventListener('pointermove', e => {
      if (e.pointerType && e.pointerType !== 'mouse' && e.pointerType !== 'pen') return;
      if (!allowSpecular()) {
        if (rafId) { cancelAnimationFrame(rafId); rafId = 0; }
        pending = null;
        clearLit();
        return;
      }
      const card = e.target && typeof e.target.closest === 'function' ? e.target.closest('.bento-card') : null;
      pending = { card, clientX: e.clientX, clientY: e.clientY };
      if (rafId) return;
      rafId = requestAnimationFrame(() => {
        rafId = 0;
        const job = pending;
        pending = null;
        if (!job || !job.card || !allowSpecular()) {
          clearLit();
          return;
        }
        if (activeCard && activeCard !== job.card) activeCard.classList.remove('tk-glass-lit');
        const rect = job.card.getBoundingClientRect();
        const x = job.clientX - rect.left;
        const y = job.clientY - rect.top;
        job.card.style.setProperty('--tk-glass-mx', `${x.toFixed(1)}px`);
        job.card.style.setProperty('--tk-glass-my', `${y.toFixed(1)}px`);
        job.card.classList.add('tk-glass-lit');
        activeCard = job.card;
      });
    }, { passive: true });

    root.addEventListener('pointerleave', () => {
      if (rafId) { cancelAnimationFrame(rafId); rafId = 0; }
      pending = null;
      clearLit();
    }, { passive: true });

    root.addEventListener('pointercancel', () => {
      if (rafId) { cancelAnimationFrame(rafId); rafId = 0; }
      pending = null;
      clearLit();
    }, { passive: true });
  })();

  // Initial render
  renderBentoAll(true);
})();
