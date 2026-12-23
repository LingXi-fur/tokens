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
    const fallback = { claude: 'Claude Code', antigravity: 'Antigravity', gemini: 'Gemini CLI', opencode: 'OpenCode', codex: 'Codex' };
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
        const k = e.source + '::' + e.model;
        costEntryByKey.set(k, e);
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
        if (mb && e.status === 'priced') {
          mb.costScaled = e.cost || 0n;
          mb.priced = true;
          mb.pending = false;
        }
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

    const hasPricedCost = totalCostScaled > 0n;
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

  function updateHeroReadout(instant) {
    if (!currentAgg) return;
    const en = isEn();
    const idx = bentoState.hoverIdx !== null ? bentoState.hoverIdx : bentoState.lockedIdx;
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
      if (titleEl) {
        titleEl.textContent = en
          ? (useCost ? 'Daily Est. Spend' : 'Daily Tokens')
          : (useCost ? '单日估算花费' : '单日总 Token');
      }
      if (chipEl) {
        chipEl.hidden = false;
        chipEl.textContent = activeDay.date + (bentoState.lockedIdx !== null && bentoState.hoverIdx === null ? (en ? ' · Pinned' : ' · 已锁定') : '');
      }
      const valStr = useCost
        ? (currentAgg.hasPricedCost ? fmtScaledCost(activeDay.costScaled) : '—')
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
            ui.maybeAutoSync(currentAgg.pendingModelCount);
          } else {
            pricingActionEl.innerHTML = '<span class="pricing-offline-hint">' + esc(ui.offlineHintText()) + '</span>';
          }
        }
      }
    }

    // Period compare mini-bars (embedded in Hero Card)
    const compareEl = document.getElementById('bento-period-compare');
    if (compareEl) {
      const hasPrev = prevAgg && prevAgg.daily.length > 0 && (useCost ? (currentAgg.hasPricedCost || prevAgg.hasPricedCost) : true);
      if (!hasPrev) {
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
    const colTert = cs.getPropertyValue('--text-tertiary').trim() || '#6E6E73';
    const colBarMuted = cs.getPropertyValue('--rank-4').trim() || '#48484A';
    const colSurface = cs.getPropertyValue('--bg-surface').trim() || '#1C1C1E';

    const daily = currentAgg.daily;
    const useCost = bentoState.metric === 'cost' && currentAgg.hasPricedCost;
    const vals = daily.map(d => useCost ? d.cost : d.tokens);
    const maxVal = Math.max(...vals, useCost ? 0.01 : 1) * 1.12;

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
      chartGeom = { pts: [], padL, padR, padT, padB, plotW, plotH };
      document.getElementById('bento-chart-tooltip').hidden = true;
      document.getElementById('bento-chart-span').textContent = '';
      return;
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
        ctx.fillStyle = isActive ? colAccent : colBarMuted;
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
      document.getElementById('bento-tt-date').textContent = p.d.date;
      document.getElementById('bento-tt-val').textContent = useCost ? fmtScaledCost(p.d.costScaled) : fmtTokensCompact(p.d.tokens);
      const en = isEn();
      document.getElementById('bento-tt-sub').textContent = en
        ? `${fmtTokensCompact(p.d.tokens)} tok${currentAgg.hasPricedCost ? ' · ' + fmtScaledCost(p.d.costScaled) : ''} · ${fmtInt(p.d.calls)} calls`
        : `${fmtTokensCompact(p.d.tokens)} Token${currentAgg.hasPricedCost ? ' · ' + fmtScaledCost(p.d.costScaled) : ''} · ${fmtInt(p.d.calls)} 次`;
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
  function renderBentoStorageBar() {
    const bar = document.getElementById('bento-storage-bar');
    const legend = document.getElementById('bento-storage-legend');
    const countEl = document.getElementById('bento-tool-count');
    if (!bar || !legend || !allToolsAgg) return;

    const en = isEn();
    const tools = allToolsAgg.tools;
    const useCost = allToolsAgg.hasPricedCost;
    const total = Math.max(useCost ? allToolsAgg.cost : allToolsAgg.tokens, 0.0001);
    const rankColors = ['var(--accent)', 'var(--rank-2)', 'var(--rank-3)', 'var(--rank-4)', 'var(--rank-5)'];

    if (countEl) {
      const modeTag = useCost ? '' : (en ? ' · by tokens' : ' · 按 Token');
      countEl.textContent = en
        ? `${tools.length} tool${tools.length === 1 ? '' : 's'}${modeTag}`
        : `${tools.length} 个工具${modeTag}`;
    }

    if (!tools.length) {
      bar.innerHTML = '';
      legend.innerHTML = `<div class="bento-empty">${en ? 'No tool usage in this range' : '该时间范围内暂无工具用量'}</div>`;
      return;
    }

    bar.innerHTML = tools.map((tr, i) => {
      const val = useCost ? tr.cost : tr.tokens;
      const pct = (val / total) * 100;
      const isSel = bentoState.toolFilter === tr.id;
      const isDim = bentoState.toolFilter && !isSel;
      const color = rankColors[Math.min(i, rankColors.length - 1)];
      const aria = `${tr.name} ${pct.toFixed(0)}% (${useCost ? fmtScaledCost(tr.costScaled) : fmtTokensCompact(tr.tokens)})`;
      return `<button type="button" class="storage-seg${isDim ? ' is-dim' : ''}" data-tool="${esc(tr.id)}" aria-pressed="${isSel}" aria-label="${esc(aria)}" title="${esc(aria)}" style="flex:${Math.max(val, total * 0.015).toFixed(4)} 1 0;background:${color}"></button>`;
    }).join('');

    legend.innerHTML = tools.map((tr, i) => {
      const val = useCost ? tr.cost : tr.tokens;
      const pct = (val / total) * 100;
      const isSel = bentoState.toolFilter === tr.id;
      const isDim = bentoState.toolFilter && !isSel;
      const color = rankColors[Math.min(i, rankColors.length - 1)];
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

    const bindItem = btn => {
      btn.addEventListener('click', () => {
        const id = btn.dataset.tool;
        bentoState.toolFilter = bentoState.toolFilter === id ? null : id;
        bentoState.hoverIdx = null;
        bentoState.lockedIdx = null;
        renderBentoAll(false);
      });
      btn.addEventListener('pointerenter', () => highlightModelSource(btn.dataset.tool));
      btn.addEventListener('pointerleave', () => highlightModelSource(null));
    };
    bar.querySelectorAll('.storage-seg').forEach(bindItem);
    legend.querySelectorAll('.tool-row').forEach(bindItem);
  }

  function highlightModelSource(src) {
    document.querySelectorAll('#bento-model-rows .model-trigger').forEach(el => {
      el.classList.toggle('is-hl', !!src && el.dataset.source === src);
    });
  }

  /* ---- Mini KPIs: Cache Hit & Total Tokens ---- */
  function renderMiniKpis() {
    if (!currentAgg) return;
    const en = isEn();
    const cacheEl = document.getElementById('bento-kpi-cache');
    const savedEl = document.getElementById('bento-kpi-saved');
    const barEl = document.getElementById('bento-kpi-cache-bar');
    if (cacheEl) cacheEl.textContent = currentAgg.cacheHit.toFixed(1) + '%';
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
    if (barEl) barEl.style.width = Math.min(100, currentAgg.cacheHit).toFixed(1) + '%';

    const tokEl = document.getElementById('bento-kpi-tokens');
    const callsEl = document.getElementById('bento-kpi-calls');
    const todayEl = document.getElementById('bento-kpi-today');
    if (tokEl) tokEl.textContent = fmtTokensCompact(currentAgg.tokens);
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

  function mapQuotaFromPayload(toolId) {
    const en = isEn();
    const q = DATA.quota;
    const entries = (q && Array.isArray(q.entries)) ? q.entries.filter(e => e && e.source === toolId) : [];

    if (!entries.length) {
      return {
        id: toolId, name: sourceLabel(toolId),
        ringState: 'no_signal', h5: null, week: null,
        metricsText: en ? 'No local quota data' : '无本地额度数据',
        noteText: en ? 'No local quota signal for this tool' : '该工具没有本地额度信号',
      };
    }

    // Separate short/5h window (outer ring) and week/secondary window (inner ring)
    let outer = entries.find(e => e.window === '5h' || e.window_minutes === 300) || null;
    let inner = entries.find(e => e.window === 'week' || e.window_minutes === 10080) || null;
    if (!outer) {
      const withPct = entries.filter(e => typeof e.used_percent === 'number');
      if (withPct.length) {
        withPct.sort((a, b) => (a.window_minutes || 99999) - (b.window_minutes || 99999));
        outer = withPct[0];
        if (!inner && withPct.length > 1) inner = withPct[1];
      } else {
        outer = entries[0];
      }
    }
    if (inner === outer) inner = null;

    const sig = outer.signal || 'none';
    const st = outer.status || 'unavailable';
    const outerPct = typeof outer.used_percent === 'number' ? Math.round(outer.used_percent) : null;
    const innerPct = (inner && typeof inner.used_percent === 'number') ? Math.round(inner.used_percent) : null;
    const sampled = fmtQuotaTimestamp(outer.observed_at);

    // Direct 1:1 status mapping from quota.py's signal + status fields (zero reinvented logic!)
    if (st === 'expired') {
      const metrics = outerPct !== null
        ? (innerPct !== null ? (en ? `5h ${outerPct}% · Wk ${innerPct}%` : `5h ${outerPct}% · 周 ${innerPct}%`) : `${outer.window || '5h'} ${outerPct}%`)
        : (en ? 'Snapshot expired' : '快照已过期');
      return {
        id: toolId, name: sourceLabel(toolId),
        ringState: 'stale', h5: outerPct, week: innerPct,
        metricsText: metrics,
        noteText: sampled
          ? (en ? `Expired · sampled ${sampled}` : `已过期 · 采样于 ${sampled}`)
          : (en ? 'Expired · waiting for new snapshot' : '已过期 · 等待新快照'),
      };
    }

    if (sig === 'official' && outerPct !== null) {
      const metrics = innerPct !== null
        ? (en ? `5h ${outerPct}% · Wk ${innerPct}%` : `5h ${outerPct}% · 周 ${innerPct}%`)
        : (en ? `${outer.window || '5h'} ${outerPct}%` : `${outer.window || '5h'} ${outerPct}%`);
      const note = sampled
        ? (en ? `Official snapshot · ${sampled}` : `官方快照 · ${sampled}`)
        : (en ? 'Official snapshot' : '官方快照');
      return {
        id: toolId, name: sourceLabel(toolId),
        ringState: 'official', h5: outerPct, week: innerPct,
        metricsText: metrics,
        noteText: note,
      };
    }

    if (sig === 'estimate' && outerPct !== null) {
      const metrics = innerPct !== null
        ? (en ? `5h ${outerPct}% · Wk ${innerPct}%` : `5h ${outerPct}% · 周 ${innerPct}%`)
        : (en ? `5h ~${outerPct}%` : `5h 约 ${outerPct}%`);
      const basisNote = outer.reason === 'safe_floor'
        ? (en ? 'Estimated from safe-window floor' : '基于安全窗口下限推算')
        : (en ? 'Estimated from rate-limit events' : '基于限流事件推算');
      return {
        id: toolId, name: sourceLabel(toolId),
        ringState: 'estimated', h5: outerPct, week: innerPct,
        metricsText: metrics,
        noteText: basisNote,
      };
    }

    if (sig === 'event') {
      return {
        id: toolId, name: sourceLabel(toolId),
        ringState: 'no_signal', h5: null, week: null,
        metricsText: en ? 'Limit events only' : '仅撞限事件',
        noteText: sampled
          ? (en ? `429 event · ${sampled} (no %)` : `撞限记录 · ${sampled}（无百分比）`)
          : (en ? 'Limit events only; no local %' : '仅撞限记录，无本地百分比'),
      };
    }

    return {
      id: toolId, name: sourceLabel(toolId),
      ringState: 'no_signal', h5: null, week: null,
      metricsText: en ? 'No percentage signal' : '无百分比信号',
      noteText: en ? 'No local quota signal for this tool' : '该工具没有本地额度信号',
    };
  }

  function renderBentoQuotaRings() {
    const grid = document.getElementById('bento-ring-grid');
    if (!grid) return;
    const en = isEn();
    const visibleTools = availableToolIds().filter(id => bentoState.showInactive || active7dSet.has(id));
    const items = visibleTools.map(mapQuotaFromPayload);

    grid.classList.remove('cols-1', 'cols-2', 'cols-3', 'cols-5');
    if (items.length === 1) grid.classList.add('cols-1');
    else if (items.length === 2) grid.classList.add('cols-2');
    else if (items.length === 3) grid.classList.add('cols-3');
    else if (items.length >= 5) grid.classList.add('cols-5');

    const rOuter = 40, rInner = 29;
    const cOuter = 2 * Math.PI * rOuter;
    const cInner = 2 * Math.PI * rInner;
    const reduced = window.matchMedia('(prefers-reduced-motion: reduce)').matches || document.documentElement.getAttribute('data-motion') === 'off';
    const animateFirst = !bentoState.ringsAnimated && !reduced;

    grid.innerHTML = items.map(q => {
      const isEst = q.ringState === 'estimated';
      const isStale = q.ringState === 'stale';
      const isNone = q.ringState === 'no_signal';
      const isSel = bentoState.toolFilter === q.id;

      const outerPct = Math.max(0, Math.min(100, q.h5 ?? 0));
      const innerPct = Math.max(0, Math.min(100, q.week ?? 0));
      const hasOuter = !isNone && q.h5 !== null;
      const hasInner = !isNone && q.week !== null;

      const outerCol = isStale
        ? 'var(--ring-stale)'
        : (outerPct >= 100 ? 'var(--status-error)' : (outerPct >= 80 ? 'var(--status-warning)' : 'var(--accent)'));
      const innerCol = isStale ? 'var(--ring-stale)' : 'var(--accent-ring-inner)';

      const outerOff = cOuter * (1 - outerPct / 100);
      const innerOff = cInner * (1 - innerPct / 100);
      const arcCls = isEst ? 'ring-arc is-estimated' : (isStale ? 'ring-arc is-stale' : 'ring-arc');
      const maskId = `bento-mask-${q.id.replace(/[^a-z0-9_-]/gi, '')}`;

      const outerArcMarkup = !hasOuter ? '' : (isEst ? `
        <defs>
          <mask id="${maskId}">
            <circle cx="52" cy="52" r="${rOuter}" fill="none" stroke="white" stroke-width="8"
              stroke-dasharray="${cOuter.toFixed(2)}"
              stroke-dashoffset="${(animateFirst ? cOuter : outerOff).toFixed(2)}"
              data-target-offset="${outerOff.toFixed(2)}"
              class="ring-arc"/>
          </mask>
        </defs>
        <circle cx="52" cy="52" r="${rOuter}" fill="none" stroke="${outerCol}" stroke-width="7.5"
          stroke-dasharray="6 3.5" opacity="0.88" mask="url(#${maskId})"/>
      ` : `
        <circle cx="52" cy="52" r="${rOuter}" stroke="${outerCol}" stroke-width="7.5"
          stroke-dasharray="${cOuter.toFixed(2)}"
          stroke-dashoffset="${(animateFirst ? cOuter : outerOff).toFixed(2)}"
          data-target-offset="${outerOff.toFixed(2)}"
          class="${arcCls}"/>
      `);

      const innerArcMarkup = !hasInner ? '' : `
        <circle cx="52" cy="52" r="${rInner}" stroke="${innerCol}" stroke-width="6.5"
          stroke-dasharray="${cInner.toFixed(2)}"
          stroke-dashoffset="${(animateFirst ? cInner : innerOff).toFixed(2)}"
          data-target-offset="${innerOff.toFixed(2)}"
          class="${arcCls}"/>
      `;

      const centerVal = hasOuter ? `${q.h5}%` : '—';
      const estBadge = isEst ? `<span class="ring-est-tag">${en ? 'Est' : '估'}</span>` : '';
      const tileCls = `ring-tile${isStale ? ' is-stale' : ''}${isNone ? ' is-nosignal' : ''}`;

      return `
        <button type="button" class="${tileCls}" data-quota-tool="${esc(q.id)}" data-quota-state="${esc(q.ringState)}" aria-pressed="${isSel}">
          <div class="ring-svg-wrap">
            <svg class="ring-svg" viewBox="0 0 104 104" aria-hidden="true">
              <circle class="ring-track" cx="52" cy="52" r="${rOuter}" stroke-width="7.5"/>
              <circle class="ring-track" cx="52" cy="52" r="${rInner}" stroke-width="6.5"/>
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

    grid.querySelectorAll('.ring-tile').forEach(tile => {
      tile.addEventListener('click', () => {
        const id = tile.dataset.quotaTool;
        bentoState.toolFilter = bentoState.toolFilter === id ? null : id;
        bentoState.hoverIdx = null;
        bentoState.lockedIdx = null;
        renderBentoAll(false);
      });
    });

    // Inactive tools footer toggle & Settings popover switch sync
    const toggleBtn = document.getElementById('bento-toggle-inactive-btn');
    const popSub = document.getElementById('bento-inactive-sub');
    const popSw = document.getElementById('bento-inactive-switch');
    if (popSw) popSw.setAttribute('aria-checked', String(bentoState.showInactive));
    if (inactiveTools.length > 0) {
      const names = inactiveTools.map(sourceLabel).join(en ? ', ' : '、');
      if (toggleBtn) {
        toggleBtn.hidden = false;
        toggleBtn.textContent = bentoState.showInactive
          ? (en ? `Hide inactive (${names})` : `隐藏近 7 天无用量工具（${names}）`)
          : (en ? `${inactiveTools.length} inactive hidden (${names})` : `已隐藏 ${inactiveTools.length} 个近 7 天无用量工具（${names}）`);
      }
      if (popSub) {
        popSub.textContent = en ? `${names} (no 7d usage)` : `${names}（近 7 天无用量）`;
      }
    } else {
      if (toggleBtn) toggleBtn.hidden = true;
      if (popSub) popSub.textContent = en ? 'All tools active in last 7 days' : '近 7 天所有工具均有用量';
    }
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

    container.innerHTML = currentAgg.models.map(m => {
      const hit = m.tokens > 0 ? (m.cr / m.tokens) * 100 : 0;
      const isExp = bentoState.expandedModel === m.key;
      const costText = m.priced
        ? fmtScaledCost(m.costScaled)
        : (m.uncertain ? (en ? 'Unverified' : '口径未确认') : (en ? 'Unpriced' : '待定价'));
      const savedText = m.savedScaled > 0n ? fmtScaledCost(m.savedScaled) : '—';
      return `
        <div class="model-item">
          <button type="button" class="model-trigger" data-model="${esc(m.key)}" data-source="${esc(m.source)}" aria-expanded="${isExp}">
            <span class="model-name-cell">
              <span class="tool-badge" aria-hidden="true">${TOOL_ICONS[m.source] || TOOL_ICONS.other}</span>
              <span class="model-text-wrap">
                <span class="model-label">${esc(m.name)}</span>
                <span class="model-source">${esc(sourceLabel(m.source))}</span>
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
    setText('bento-quota-sub', '外环为 5 小时滚动窗口，内环为每周累计；点击工具联动筛选', 'Outer ring: 5h window · Inner ring: weekly · Click to filter');
    setText('bento-leg-5h', '外环 5h', 'Outer 5h');
    setText('bento-leg-week', '内环每周', 'Inner Weekly');
    setText('bento-leg-warn', '≥80% 预警', '≥80% Alert');
    setText('bento-quota-honest-note', '实心环 = 官方快照 · 虚线「估」= 估算 · 灰环 = 已过期 · 空环 = 无本地信号', 'Solid = Official · Dashed Est = Estimated · Gray = Expired · Empty = No Signal');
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
    setText('bento-share-btn-label', '分享卡片', 'Share card');
    setText('bento-share-title', '分享匿名卡片', 'Share anonymous card');
    setText('bento-share-sub', '纯本地生成 PNG，不含项目路径、会话标题或备注', 'Generated locally as PNG — no project paths, session titles, or notes');
    setText('bento-share-copy', '复制图片', 'Copy PNG');
    setText('bento-share-download', '保存 PNG', 'Download PNG');

    const shareBtn = document.getElementById('bento-share-btn');
    if (shareBtn) {
      const shareAria = en ? 'Share anonymized PNG summary card' : '分享匿名 PNG 卡片';
      shareBtn.setAttribute('aria-label', shareAria);
      shareBtn.setAttribute('title', shareAria);
    }
    const shareThemeSeg = document.getElementById('bento-share-theme-seg');
    if (shareThemeSeg) {
      shareThemeSeg.setAttribute('aria-label', en ? 'Card theme' : '卡片外观');
      const dBtn = shareThemeSeg.querySelector('[data-share-theme="dark"]');
      const lBtn = shareThemeSeg.querySelector('[data-share-theme="light"]');
      if (dBtn) dBtn.textContent = en ? 'Dark' : '深色';
      if (lBtn) lBtn.textContent = en ? 'Light' : '浅色';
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
    renderBentoStorageBar();
    renderMiniKpis();
    renderBentoQuotaRings();
    renderBentoModels();
    if (shareModalIsOpen()) renderBentoShareModalPreview();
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
  });
  document.getElementById('close-deep-analysis-btn')?.addEventListener('click', () => {
    if (typeof setDeepAnalysisOpen === 'function') setDeepAnalysisOpen(false, true);
  });
  document.getElementById('pop-deep-btn')?.addEventListener('click', () => {
    closeModsPopover();
    if (typeof setDeepAnalysisOpen === 'function') setDeepAnalysisOpen(true);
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
    drawBentoChart();
  }, { passive: true });

  // ---- #134 Shareable Anonymized PNG Card (100% client-side Canvas 2D, zero network) ----
  const SHARE_CARD_W = 1200;
  const SHARE_CARD_H = 630;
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
    const en = opts && opts.lang ? opts.lang === 'en' : isEn();
    const p = SHARE_THEMES[theme];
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

    if (canvas.width !== SHARE_CARD_W * SHARE_CARD_SCALE) canvas.width = SHARE_CARD_W * SHARE_CARD_SCALE;
    if (canvas.height !== SHARE_CARD_H * SHARE_CARD_SCALE) canvas.height = SHARE_CARD_H * SHARE_CARD_SCALE;
    ctx.setTransform(SHARE_CARD_SCALE, 0, 0, SHARE_CARD_SCALE, 0, 0);
    ctx.textBaseline = 'alphabetic';

    // Flat background canvas (no gradients, no blur)
    ctx.fillStyle = p.canvas;
    ctx.fillRect(0, 0, SHARE_CARD_W, SHARE_CARD_H);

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
    const rangeTag = shareRangeLabel(summary.range, summary.days, en);
    const dateSpan = summary.since && summary.until
      ? (summary.since === summary.until ? summary.since : `${summary.since} → ${summary.until}`)
      : '—';
    const filterSuffix = summary.filteredTool ? `  ·  ${summary.filteredTool}` : '';
    const periodText = `${rangeTag}  ·  ${dateSpan}${filterSuffix}`;
    setCanvasFont(ctx, 13, 500);
    const periodPillW = Math.max(180, Math.min(520, Math.ceil(ctx.measureText(periodText).width) + 34));
    const periodPillX = 1152 - periodPillW;
    fillStrokeRoundRect(ctx, periodPillX, 39, periodPillW, 34, 17, p.pill, p.hairline, 1);
    ctx.fillStyle = p.textPrimary;
    ctx.textAlign = 'center';
    ctx.fillText(truncateCanvasText(ctx, periodText, periodPillW - 24), periodPillX + periodPillW / 2, 61);

    // Two Bento cards
    fillStrokeRoundRect(ctx, 48, 108, 560, 432, 24, p.card, p.hairline, 1);
    fillStrokeRoundRect(ctx, 628, 108, 524, 432, 24, p.card, p.hairline, 1);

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

    const daily = Array.isArray(summary.daily) ? summary.daily : [];
    const peakVal = daily.reduce((m, d) => Math.max(m, Number(d.tokens) || 0), 0);
    ctx.textAlign = 'left';
    setCanvasFont(ctx, 13, 500);
    ctx.fillStyle = p.textSecondary;
    ctx.fillText(copy.dailyActivity, 84, 378);

    const sparkMeta = [copy.lastNDays(Math.max(1, daily.length))];
    if (peakVal > 0) sparkMeta.push(copy.peak(shareFmtTokens(peakVal)));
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
    const metricHint = hasPricing ? copy.bySpend : copy.byTokens;
    ctx.textAlign = 'left';
    setCanvasFont(ctx, 15, 500);
    ctx.fillStyle = p.textSecondary;
    ctx.fillText(copy.tools, 660, 156);
    ctx.textAlign = 'right';
    setCanvasFont(ctx, 12, 400);
    ctx.fillStyle = p.textTertiary;
    ctx.fillText(metricHint, 1120, 156);

    const tools = Array.isArray(summary.tools) ? summary.tools : [];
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

    const models = (summary.models || []).slice(0, SHARE_MAX_MODELS);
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
    const footerLeft = hasPricing && summary.currency === 'USD'
      ? `${copy.footerLeft}  ·  ${copy.footerRef}`
      : copy.footerLeft;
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

  function renderBentoShareModalPreview() {
    const canvas = document.getElementById('bento-share-canvas');
    if (!canvas) return null;
    syncShareThemeButtons();
    const summary = buildBentoShareCardData();
    renderBentoShareCardCanvas(canvas, summary, { theme: shareCardTheme, lang: isEn() ? 'en' : 'zh' });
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
    const dlBtn = document.getElementById('bento-share-download');
    if (typeof openModal === 'function') {
      openModal(modal, dlBtn, shareLastFocus);
    } else {
      modal.classList.add('open');
      modal.setAttribute('aria-hidden', 'false');
      document.body.classList.add('modal-open');
      if (dlBtn) dlBtn.focus();
    }
  }

  function closeBentoShareModal() {
    const modal = document.getElementById('bento-share-modal');
    if (!modal || !modal.classList.contains('open')) return;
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
  }

  function downloadBentoSharePng() {
    const canvas = document.getElementById('bento-share-canvas');
    if (!canvas) return;
    renderBentoShareModalPreview();
    const filename = `tokens-card-${bentoState.range || '7d'}.png`;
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
  document.querySelectorAll('#bento-share-theme-seg button[data-share-theme]').forEach(btn => {
    btn.addEventListener('click', () => {
      shareCardTheme = btn.dataset.shareTheme === 'light' ? 'light' : 'dark';
      setShareStatus('', '');
      renderBentoShareModalPreview();
    });
  });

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
    render(instant) { renderBentoAll(!!instant); },
  };

  // Initial render
  renderBentoAll(true);
})();
