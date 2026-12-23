/* ---- Model Rate Replay Panel (TokensReplay) ----
   Self-contained, side-effect-free classic script IIFE loaded after cost_core.js.
   Exposes globalThis.TokensReplay = { render, calculate }.
   Pure BigInt arithmetic (denominator 10^12, rate scale 10^6), no floats,
   no network, no innerHTML, no persistent storage, no eval, no event stacking. */
(function (global) {
  'use strict';

  const PART_COUNT = 5;
  const CENT_UNIT = 10000000000n; // 10^10 ($0.01 in 10^12-scaled units)
  const HALF_CENT = 5000000000n;
  const MICRO4_UNIT = 100000000n; // 10^8 ($0.0001 in 10^12-scaled units)
  const HALF_MICRO4 = 50000000n;

  const PART_LABELS = {
    zh: ['输入', '输出', '缓存读', '缓存写', '思考'],
    en: ['input', 'output', 'cache read', 'cache write', 'thoughts']
  };

  // Per-container in-memory state; avoids persistent storage and global leaks.
  const containerState = new WeakMap();

  function getCore() {
    const core = global && global.CostCore;
    return core && typeof core === 'object' ? core : null;
  }

  function isPositiveCount(val) {
    if (typeof val === 'bigint') return val > 0n;
    if (typeof val === 'number') return Number.isFinite(val) && val > 0;
    return false;
  }

  // Parse 5 raw candidate rate strings using CostCore.parseRate.
  // Empty or invalid rates become null; explicit zero ('0') remains 0n.
  function parseCandidateRates(rates) {
    const core = getCore();
    if (!core || typeof core.parseRate !== 'function') return null;
    if (!Array.isArray(rates) || rates.length !== PART_COUNT) return null;
    const parsed = new Array(PART_COUNT);
    for (let c = 0; c < PART_COUNT; c++) {
      const raw = rates[c];
      if (typeof raw !== 'string') {
        parsed[c] = null;
        continue;
      }
      const res = core.parseRate(raw);
      parsed[c] =
        res && res.ok && !res.empty && typeof res.scaled === 'bigint'
          ? res.scaled
          : null;
    }
    return parsed;
  }

  // Analyze workload entries and return aggregated BigInt part totals and flags.
  function inspectWorkload(view) {
    const partTotals = [0n, 0n, 0n, 0n, 0n];
    if (!view || typeof view !== 'object' || !view.supported || !Array.isArray(view.entries)) {
      return {
        valid: false,
        partTotals,
        hasUsage: false,
        scopeIncomplete: true
      };
    }

    let hasUsage = false;
    let hasHidden = false;
    let invalidEntry = false;

    for (let i = 0; i < view.entries.length; i++) {
      const entry = view.entries[i];
      if (
        !entry ||
        typeof entry !== 'object' ||
        !Array.isArray(entry.partSums) ||
        entry.partSums.length < PART_COUNT
      ) {
        invalidEntry = true;
        break;
      }
      if (entry.hidden === true || (entry.model && entry.model.hidden === true)) {
        hasHidden = true;
      }
      for (let c = 0; c < PART_COUNT; c++) {
        const v = entry.partSums[c];
        if (typeof v !== 'bigint' || v < 0n) {
          invalidEntry = true;
          break;
        }
        if (v > 0n) {
          partTotals[c] += v;
          hasUsage = true;
        }
      }
      if (invalidEntry) break;
    }

    const scopeIncomplete =
      view.totalIncomplete === true ||
      isPositiveCount(view.unknownCalls) ||
      isPositiveCount(view.unknownTokens) ||
      isPositiveCount(view.invalidRows) ||
      hasHidden ||
      invalidEntry ||
      !hasUsage;

    return {
      valid: true,
      partTotals,
      hasUsage,
      scopeIncomplete
    };
  }

  // Pure function: replay current view workload under candidate 5-part raw rates.
  // Returns { original: bigint|null, estimated: bigint|null, delta: bigint|null, partial: boolean }.
  function calculate(view, rates) {
    const info = inspectWorkload(view);
    if (!info.valid || info.scopeIncomplete) {
      return { original: null, estimated: null, delta: null, partial: true };
    }

    const original =
      view.fullEstimate === true &&
      view.currency === 'USD' &&
      typeof view.subtotal === 'bigint'
        ? view.subtotal
        : null;

    const parsedRates = parseCandidateRates(rates);
    let estimated = null;

    if (parsedRates !== null) {
      let sum = 0n;
      let missingRate = false;
      for (let c = 0; c < PART_COUNT; c++) {
        if (info.partTotals[c] > 0n) {
          if (parsedRates[c] === null) {
            missingRate = true;
            break;
          }
          sum += info.partTotals[c] * parsedRates[c];
        }
      }
      if (!missingRate) {
        estimated = sum;
      }
    }

    const delta =
      original !== null && estimated !== null ? estimated - original : null;
    const partial = original === null || estimated === null;

    return { original, estimated, delta, partial };
  }

  // Return list of built-in reference models with at least one positive rate.
  function listReferenceModels() {
    const core = getCore();
    const ref = core && core.reference;
    const prices = ref && ref.prices;
    if (!prices || typeof prices !== 'object' || Array.isArray(prices)) {
      return [];
    }
    const vendors =
      ref.vendors && typeof ref.vendors === 'object' ? ref.vendors : {};
    const names = Object.keys(prices);
    const list = [];

    for (let i = 0; i < names.length; i++) {
      const id = names[i];
      const item = prices[id];
      if (!item || typeof item !== 'object' || !Array.isArray(item.rates)) {
        continue;
      }
      const parsed = parseCandidateRates(item.rates);
      if (!parsed) continue;
      let hasPositive = false;
      for (let c = 0; c < PART_COUNT; c++) {
        if (parsed[c] !== null && parsed[c] > 0n) {
          hasPositive = true;
          break;
        }
      }
      if (!hasPositive) continue;
      const vendorObj =
        typeof item.vendor === 'string' &&
        Object.prototype.hasOwnProperty.call(vendors, item.vendor)
          ? vendors[item.vendor]
          : null;
      const vendorLabel =
        vendorObj && typeof vendorObj.label === 'string'
          ? vendorObj.label
          : typeof item.vendor === 'string'
            ? item.vendor
            : '';
      list.push({
        id,
        vendorLabel,
        date: typeof item.date === 'string' ? item.date : (typeof ref.date === 'string' ? ref.date : ''),
        rates: item.rates.slice()
      });
    }

    list.sort(function (a, b) {
      const vc = a.vendorLabel.localeCompare(b.vendorLabel);
      return vc !== 0 ? vc : a.id.localeCompare(b.id);
    });
    return list;
  }

  // Add thousands separators to a non-negative integer string.
  function addCommas(digits) {
    let out = '';
    const len = digits.length;
    for (let i = 0; i < len; i++) {
      if (i > 0 && (len - i) % 3 === 0) out += ',';
      out += digits[i];
    }
    return out;
  }

  // Format a 10^12-scaled BigInt USD amount using exact half-up rounding.
  function formatUsd(scaled, signed) {
    if (typeof scaled !== 'bigint') return '—';
    if (scaled === 0n) return '$0.00';
    const neg = scaled < 0n;
    const abs = neg ? -scaled : scaled;
    const sign = neg ? '-' : signed ? '+' : '';

    if (abs < CENT_UNIT) {
      const scaled4 = (abs + HALF_MICRO4) / MICRO4_UNIT;
      if (scaled4 === 0n) return sign + '<$0.0001';
      if (scaled4 < 100n) {
        const frac4 = String(scaled4).padStart(4, '0');
        return sign + '$0.' + frac4;
      }
    }

    const cents = (abs + HALF_CENT) / CENT_UNIT;
    const whole = cents / 100n;
    const frac = cents % 100n;
    return sign + '$' + addCommas(whole.toString()) + '.' + String(frac).padStart(2, '0');
  }

  function findMissingParts(view, rates, en) {
    const info = inspectWorkload(view);
    if (!info.valid || info.scopeIncomplete) return [];
    const parsed = parseCandidateRates(rates);
    const labels = en ? PART_LABELS.en : PART_LABELS.zh;
    const missing = [];
    for (let c = 0; c < PART_COUNT; c++) {
      if (info.partTotals[c] > 0n && (!parsed || parsed[c] === null)) {
        missing.push(labels[c]);
      }
    }
    return missing;
  }

  function clearNode(node) {
    while (node.firstChild) {
      node.removeChild(node.firstChild);
    }
  }

  function el(doc, tag, className, text) {
    const node = doc.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
  }

  function createMetric(doc, labelText, valueText, valueExtraClass) {
    const card = el(doc, 'div', 'replay-metric');
    card.appendChild(el(doc, 'span', 'replay-metric-label', labelText));
    const valClass = valueExtraClass
      ? 'replay-metric-value ' + valueExtraClass
      : 'replay-metric-value';
    card.appendChild(el(doc, 'span', valClass, valueText));
    return card;
  }

  function renderResults(doc, resultsEl, view, modelEntry, en) {
    clearNode(resultsEl);

    const rates = modelEntry ? modelEntry.rates : null;
    const res = calculate(view, rates);
    const info = inspectWorkload(view);

    const grid = el(doc, 'div', 'replay-grid');
    grid.appendChild(
      createMetric(
        doc,
        en ? 'Original (USD)' : '原价 (USD)',
        res.original !== null ? formatUsd(res.original, false) : '—',
        res.original === null ? 'replay-muted' : ''
      )
    );
    grid.appendChild(
      createMetric(
        doc,
        en ? 'Simulated (USD)' : '模拟估价 (USD)',
        res.estimated !== null ? formatUsd(res.estimated, false) : '—',
        res.estimated === null ? 'replay-muted' : ''
      )
    );

    // Do not display delta for partial or uncomputable estimates.
    if (!res.partial && res.delta !== null) {
      const deltaClass =
        res.delta > 0n
          ? 'replay-delta-up'
          : res.delta < 0n
            ? 'replay-delta-down'
            : 'replay-delta-flat';
      grid.appendChild(
        createMetric(
          doc,
          en ? 'Difference' : '差额',
          formatUsd(res.delta, true),
          deltaClass
        )
      );
    }

    resultsEl.appendChild(grid);

    // Contextual status notice when original or simulated totals are unavailable.
    let statusText = '';
    if (!info.valid || !info.hasUsage) {
      statusText = en
        ? 'No billable token usage in the current filter scope.'
        : '当前筛选范围无可用 token 负载。';
    } else if (info.scopeIncomplete) {
      statusText = en
        ? 'Current scope contains hidden, uncertain, or incomplete records; replay total is unavailable.'
        : '当前筛选范围含隐藏、未知或口径不完整记录，暂不可回放总额。';
    } else if (res.estimated === null) {
      const missing = findMissingParts(view, rates, en);
      if (missing.length > 0) {
        statusText = en
          ? 'Selected model lacks official rates for active token parts: ' + missing.join(', ') + '.'
          : '所选模型缺少当前负载所用分项的官方费率：' + missing.join('、') + '。';
      } else {
        statusText = en
          ? 'Simulated total is unavailable for the selected model.'
          : '所选模型无法计算当前负载的模拟总额。';
      }
    } else if (res.original === null) {
      statusText =
        view && view.currency && view.currency !== 'USD'
          ? en
            ? 'Original total is not in USD; showing simulated USD total without difference.'
            : '当前原价非 USD 币种，仅展示模拟估价，不显示差额。'
          : en
            ? 'Original estimate is partial; showing simulated USD total without difference.'
            : '原价为部分估算或未知，仅展示模拟估价，不显示差额。';
    }

    if (statusText) {
      resultsEl.appendChild(el(doc, 'p', 'replay-status', statusText));
    }
  }

  // Render the model rate replay panel inside container (e.g. div#bento-replay).
  function render(container, view, en) {
    if (!container || typeof container !== 'object' || typeof container.appendChild !== 'function') {
      return;
    }
    const doc = container.ownerDocument || (global && global.document);
    if (!doc || typeof doc.createElement !== 'function') {
      return;
    }

    const isEn = Boolean(en);
    const models = listReferenceModels();
    const modelById = Object.create(null);
    for (let i = 0; i < models.length; i++) {
      modelById[models[i].id] = models[i];
    }

    // Preserve last valid selection across re-renders without persistent storage.
    const prevState = containerState.get(container);
    let selectedId = prevState ? prevState.selectedId : '';
    if (!selectedId && typeof container.querySelector === 'function') {
      const existingSelect = container.querySelector('#replay-model');
      if (existingSelect && typeof existingSelect.value === 'string') {
        selectedId = existingSelect.value;
      }
    }
    if (!selectedId || !Object.prototype.hasOwnProperty.call(modelById, selectedId)) {
      selectedId = models.length > 0 ? models[0].id : '';
    }

    const state = {
      selectedId,
      view,
      en: isEn
    };
    containerState.set(container, state);

    clearNode(container);

    const root = el(doc, 'div', 'replay-panel');
    const controls = el(doc, 'div', 'replay-controls');

    const label = el(
      doc,
      'label',
      'replay-label',
      isEn ? 'Replay with official USD rates' : '按官方 USD 价回放模型'
    );
    label.setAttribute('for', 'replay-model');
    controls.appendChild(label);

    const select = el(doc, 'select', 'replay-select');
    select.id = 'replay-model';
    select.setAttribute('name', 'replay-model');

    if (models.length === 0) {
      const opt = el(
        doc,
        'option',
        'replay-option',
        isEn ? 'No built-in models available' : '无可用内置模型'
      );
      opt.value = '';
      select.appendChild(opt);
      select.disabled = true;
    } else {
      for (let i = 0; i < models.length; i++) {
        const m = models[i];
        const text = m.vendorLabel ? m.vendorLabel + ' · ' + m.id : m.id;
        const opt = el(doc, 'option', 'replay-option', text);
        opt.value = m.id;
        if (m.id === state.selectedId) {
          opt.selected = true;
        }
        select.appendChild(opt);
      }
      select.value = state.selectedId;
    }

    controls.appendChild(select);
    root.appendChild(controls);

    const resultsEl = el(doc, 'div', 'replay-results');
    root.appendChild(resultsEl);

    const noteText = isEn
      ? 'Assumes identical token counts at official USD reference rates; output quality and actual billing may differ.'
      : '基于同等 token 用量按官方 USD 参考价试算，输出质量与实际账单可能不同。';
    root.appendChild(el(doc, 'p', 'replay-note', noteText));

    // Attach listener to the newly created select only; old nodes are detached on re-render.
    select.addEventListener('change', function () {
      const nextId = select.value;
      if (Object.prototype.hasOwnProperty.call(modelById, nextId)) {
        state.selectedId = nextId;
      }
      renderResults(doc, resultsEl, state.view, modelById[state.selectedId] || null, state.en);
    });

    renderResults(doc, resultsEl, state.view, modelById[state.selectedId] || null, state.en);
    container.appendChild(root);
  }

  global.TokensReplay = {
    render,
    calculate
  };
})(globalThis);
