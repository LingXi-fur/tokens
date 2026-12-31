/* Reconcile accepted dashboard counters. No DOM, clock, storage or network.
 * A v1 checkpoint keeps daily totals before its first day and a whitelisted
 * tool/model breakdown thereafter. It never retains the dashboard payload. */
const UsageMeterCore = (() => {
  'use strict';
  const fields = ['input', 'output', 'cache_read', 'cache_write', 'thoughts'];
  const zero = () => fields.map(() => 0);
  const key = (...items) => JSON.stringify(items);
  const modelPattern = /^(?:claude|gemini|gpt|glm|deepseek|kimi|qwen|minimax|codex|step|o[1-9]|mistral|llama|grok|doubao|devstral|nemotron|nova|ernie|yi|openai|zai|gpt-oss|flash)(?:[-._][a-z0-9]+){0,16}$/i;
  const identifier = /[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}|[0-9a-f]{16,}/i;
  const safeLabel = text => typeof text === 'string' && text.length <= 88 &&
    modelPattern.test(text) && !identifier.test(text) ? text : 'other';

  function check(ok, code = 'invalid') {
    if (!ok) throw new Error(code);
  }
  function object(value) {
    return value !== null && typeof value === 'object' && !Array.isArray(value);
  }
  function exact(value, keys) {
    check(object(value) && Object.keys(value).length === keys.length &&
      keys.every(k => Object.prototype.hasOwnProperty.call(value, k)));
  }
  function count(n) {
    check(Number.isSafeInteger(n) && n >= 0);
    return n;
  }
  function date(d) {
    check(typeof d === 'string' && /^\d{4}-\d\d-\d\d$/.test(d) &&
      new Date(d).toISOString().slice(0, 10) === d);
    return d;
  }
  // Use the collector's calendar, including the offset at this particular
  // instant. Browser-local midnight or fall-back DST can be different.
  let calendar;
  function stamp(value, zone) {
    check(typeof value === 'string' && /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?(?:Z|[+-]\d\d:\d\d)$/.test(value));
    date(value.slice(0, 10));
    const time = Date.parse(value);
    check(Number.isFinite(time));
    if (calendar?.zone !== zone) {
      calendar = {zone, format: new Intl.DateTimeFormat('en-GB', {
        timeZone: zone, year: 'numeric', month: '2-digit', day: '2-digit',
        hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23',
      })};
    }
    const parts = Object.fromEntries(calendar.format.formatToParts(time).map(p => [p.type, p.value]));
    const wall = parts.year + '-' + parts.month + '-' + parts.day + 'T' +
      parts.hour + ':' + parts.minute + ':' + parts.second;
    const offset = (Date.parse(wall + 'Z') - Math.floor(time / 1000) * 1000) / 60000;
    const two = n => String(n).padStart(2, '0');
    const fraction = value.match(/\.\d+/)?.[0] || '';
    return wall + fraction + (offset < 0 ? '-' : '+') +
      two(Math.floor(Math.abs(offset) / 60)) + ':' + two(Math.abs(offset) % 60);
  }
  // The collector may emit six fractional digits. Date.parse alone loses
  // microseconds, and equal instants can have different string encodings.
  function timeOrder(a, b) {
    const micros = s => Number((s.match(/\.(\d+)/)?.[1] || '').padEnd(6, '0').slice(3));
    return Date.parse(a) - Date.parse(b) || micros(a) - micros(b);
  }
  function coverage(s) {
    exact(s, ['sources', 'timezone', 'since', 'until', 'anonymized']);
    const {sources, timezone, since, until, anonymized} = s;
    check(Array.isArray(sources) && sources.length > 0 && sources.length <= 64);
    check(sources.every((v, i) => typeof v === 'string' && /^[a-z][a-z0-9_-]{0,31}$/.test(v)
      && (!i || v > sources[i - 1])));
    check(typeof timezone === 'string' && timezone.length > 0 && timezone.length <= 96);
    if (since !== null) date(since);
    if (until !== null) date(until);
    check(!since || !until || since <= until);
    check(anonymized === false);
    return key(sources, timezone, since, until, anonymized);
  }
  function inScope(day, last, scope) {
    check(date(day) <= last && (!scope.since || day >= scope.since) &&
      (!scope.until || day <= scope.until));
  }
  function validParts(parts, total) {
    return Array.isArray(parts) && parts.length === fields.length &&
      parts.every(x => Number.isSafeInteger(x) && x >= 0) &&
      parts.reduce((sum, x) => sum + x, 0) === total;
  }
  function merge(map, day, tool, model, total, calls, parts) {
    const k = key(day, tool, model);
    let row = map.get(k);
    if (!row) {
      row = [day, tool, model, 0, 0, zero()];
      map.set(k, row);
    }
    row[3] = count(row[3] + count(total));
    row[4] = count(row[4] + count(calls));
    row[5] = parts && row[5] ? row[5].map((v, i) => v + parts[i]) : null;
  }
  function scopeOf(data) {
    const scope = {sources: [...data.source].sort(), timezone: data.snapshot.timezone,
      since: data.range.since, until: data.range.until, anonymized: data.anonymized};
    coverage(scope);
    check(scope.sources.every(s => Object.prototype.hasOwnProperty.call(data.source_labels, s)));
    return scope;
  }
  // Subtract the independent daily, per-source and per-model summaries.
  // No data is trusted merely because its grand total matches.
  function project(data, checkedAt, startDay) {
    const spec = data.snapshot, ledger = data.cost, provenance = data.provenance;
    check(spec.snapshot_schema === 1 && spec.metric_schema === 1 && ledger.schema === 1);
    check(ledger.total_incomplete === false && object(provenance.skipped) &&
      !Object.keys(provenance.skipped).length, 'incomplete');
    const scope = scopeOf(data);
    const at = stamp(checkedAt, scope.timezone), last = at.slice(0, 10);
    const boundary = startDay ? date(startDay) : last;
    check(boundary <= last, 'older');
    const balances = new Map(), dates = new Set(), tools = new Set(), origins = new Set();
    const rows = new Map(), index = fields.map(f => ledger.components.indexOf(f));
    const split = ledger.components.length === fields.length && !index.includes(-1);
    let tokens = 0, calls = 0;
    function adjust(k, n) {
      balances.set(k, (balances.get(k) || 0) + n);
    }
    for (const item of data.day) {
      const d = date(item.period);
      check(!dates.has(d));
      dates.add(d);
      adjust(key(d), -count(item.total));
      adjust(key(d, 'calls'), -count(item.calls));
      for (const [id, n] of Object.entries(item.models)) adjust(key(d, 'model', id), -count(n));
      for (const [id, n] of Object.entries(item.model_calls)) adjust(key(d, 'count', id), -count(n));
    }
    for (const item of data.achievement_daily) {
      const d = date(item.day);
      check(!tools.has(d));
      tools.add(d);
      for (const [tool, n] of Object.entries(item.sources)) adjust(key(d, 'tool', tool), -count(n));
    }
    for (const [tool, item] of Object.entries(provenance.sources)) {
      adjust(key('volume', tool), -count(item.total));
      adjust(key('calls', tool), -count(item.records));
    }
    for (const entry of ledger.rows) {
      check(Array.isArray(entry) && entry.length === 6);
      const [day, i, pieces, n, c, unknown] = entry;
      check(dates.has(day) && tools.has(day) && count(c) > 0);
      inScope(day, last, scope);
      const {source, identity, hidden, model} = ledger.models[count(i)];
      check(typeof identity === 'string' && scope.sources.includes(source) &&
        Object.prototype.hasOwnProperty.call(provenance.sources, source));
      origins.add(source);
      tokens = count(tokens + count(n));
      calls = count(calls + c);
      adjust(key(day), n);
      adjust(key(day, 'calls'), c);
      adjust(key(day, 'model', identity), n);
      adjust(key(day, 'count', identity), c);
      adjust(key(day, 'tool', source), n);
      adjust(key('volume', source), n);
      adjust(key('calls', source), c);
      if (day < boundary) {
        merge(rows, day, null, null, n, c, null);
        continue;
      }
      const known = split && hidden === false && unknown === false && validParts(pieces, n);
      merge(rows, day, source, hidden === false ? safeLabel(model) : 'other', n, c,
        known ? index.map(j => pieces[j]) : null);
    }
    check(tokens === provenance.total && calls === provenance.records &&
      origins.size === Object.keys(provenance.sources).length && [...balances.values()].every(n => n === 0));
    return {v: 1, at, scope, tokens, calls, rows: [...rows.values()]};
  }

  function compact(point) {
    const rows = new Map(), day = point.at.slice(0, 10);
    for (const [d, tool, model, n, c, values] of point.rows) {
      if (d < day) merge(rows, d, null, null, n, c, null);
      else merge(rows, d, tool, model, n, c, values);
    }
    return {...point, rows: [...rows.values()]};
  }
  // Only complete compact checkpoints may be loaded from storage or files.
  function validate(point, scope, startDay) {
    exact(point, ['v', 'at', 'scope', 'tokens', 'calls', 'rows']);
    check(point.v === 1 && Array.isArray(point.rows));
    check(coverage(point.scope) === coverage(scope), 'scope');
    check(stamp(point.at, scope.timezone) === point.at);
    const last = point.at.slice(0, 10), boundary = startDay || last;
    check(boundary <= last, 'older');
    const seen = new Set();
    let tokens = 0, calls = 0;
    for (const row of point.rows) {
      check(Array.isArray(row) && row.length === 6);
      const [d, tool, model, n, c, parts] = row;
      inScope(d, last, scope);
      if (d < boundary) check(tool === null && model === null && parts === null);
      else check(scope.sources.includes(tool) && model === safeLabel(model));
      const k = key(d, tool, model);
      check(!seen.has(k) && count(c) > 0 && (parts === null || validParts(parts, n)));
      seen.add(k);
      tokens = count(tokens + count(n));
      calls = count(calls + c);
    }
    check(point.tokens === tokens && point.calls === calls);
    return point;
  }
  function compare(after, before = null) {
    const order = before ? timeOrder(after.at, before.at) : 1;
    if (before) {
      check(coverage(after.scope) === coverage(before.scope), 'scope');
      check(order >= 0, 'older');
    }
    const from = before?.at || null, day = (from || after.at).slice(0, 10);
    const groups = new Map();
    function collect(point, side) {
      for (const [d, tool, model, n, c, parts] of point.rows) {
        if (!before && d < day) continue;
        check((d < day) === (tool === null));
        const k = key(d, tool, model);
        if (!groups.has(k)) groups.set(k, {day: d, tool, model});
        groups.get(k)[side] = [n, c, parts];
      }
    }
    if (before) collect(before, 'a');
    collect(after, 'b');
    const rows = [], historical = {days: 0, tokens: 0, calls: 0};
    let tokens = 0, calls = 0, revised = false, unknown = false;
    let parts = zero();
    const empty = [0, 0, zero()];
    for (const g of groups.values()) {
      const [a, ac, ap] = g.a || empty, [b, bc, bp] = g.b || empty;
      const n = b - a, c = bc - ac;
      if (g.day < day) {
        if (n || c) {
          historical.days++;
          historical.tokens += n;
          historical.calls += c;
        }
        continue;
      }
      if (!bp) unknown = true;
      if (!n && !c && (ap === bp || (ap && bp && ap.every((x, i) => x === bp[i])))) continue;
      const diff = ap && bp ? bp.map((x, i) => x - ap[i]) : null;
      const correction = n < 0 || c <= 0 || !!diff?.some(x => x < 0);
      revised ||= correction;
      tokens += n;
      calls += c;
      parts = parts && diff && !correction ? parts.map((x, i) => x + diff[i]) : null;
      rows.push({day: g.day, tool: g.tool, model: g.model, tokens: n, calls: c,
        parts: correction ? null : diff, revised: correction});
    }
    if (before) {
      check(tokens + historical.tokens === after.tokens - before.tokens);
      check(calls + historical.calls === after.calls - before.calls);
    }
    let status;
    if (order === 0) {
      check(!rows.length && !historical.days, 'conflict');
      status = 'waiting';
    } else if (!rows.length) {
      status = before ? 'unchanged' : 'unrecorded';
    } else {
      status = revised ? 'revised' : (before ? 'changed' : 'day');
    }
    if (status === 'waiting' || status === 'unrecorded') tokens = calls = parts = null;
    if (!rows.length && unknown) parts = null;
    return {from, to: after.at, timezone: after.scope.timezone, status, tokens, calls, parts,
      rows, historical: before ? historical : null};
  }

  function amount(row, metric) {
    if (metric === 'tokens' || metric === 'calls') return row[metric];
    if (!row.parts) return null;
    if (metric === 'nonread') return row.tokens - row.parts[2];
    return row.parts[fields.indexOf(metric)];
  }
  function groupBy(rows, dimension, metric) {
    const buckets = new Map();
    for (const row of rows) {
      const id = row[dimension], n = amount(row, metric);
      if (!buckets.has(id)) buckets.set(id, {id, n: 0, rows: []});
      const bucket = buckets.get(id);
      bucket.rows.push(row);
      bucket.n = n == null || bucket.n == null ? null : bucket.n + n;
    }
    return buckets;
  }
  function rank(rows, dimension, metric) {
    return Array.from(groupBy(rows, dimension, metric).values()).sort((a, b) =>
      Number(a.n == null) - Number(b.n == null) || Math.abs(b.n) - Math.abs(a.n) ||
      a.id.localeCompare(b.id));
  }

  // Compare recorded contributions. Retain an absent side separately from
  // an observed zero so a row present in only one period stays distinguishable.
  function changes(rows, previous, dimension, metric) {
    const current = groupBy(rows, dimension, metric);
    const prior = groupBy(previous, dimension, metric);
    const result = [];
    for (const id of new Set([...current.keys(), ...prior.keys()])) {
      const a = prior.get(id), b = current.get(id);
      if ((a && a.n == null) || (b && b.n == null)) return null;
      result.push({id, n: (b?.n ?? 0) - (a?.n ?? 0),
        before: a?.n ?? null, after: b?.n ?? null, previous: a?.rows || [], rows: b?.rows || []});
    }
    return result.sort((a, b) => Math.abs(b.n) - Math.abs(a.n) || b.n - a.n || a.id.localeCompare(b.id));
  }

  // A lookback is read only on demand. Resolve the numeric model index
  // against the *same* accepted wire and bound each count by its daily ledger.
  function readRecent(packet, data, checkedAt) {
    check(packet?.snapshot === data.snapshot.id && packet.checked_at === checkedAt, 'stale');
    const {end, rows, unplaced} = packet;
    check(packet.v === 1 && Number.isSafeInteger(end) && end * 60000 <= Date.parse(checkedAt));
    check(Array.isArray(rows) && rows.length <= 2048 && Array.isArray(unplaced) && unplaced.length <= 4);
    const scope = scopeOf(data), ledger = data.cost;
    const clock = new Map();
    function wall(minute) {
      if (!clock.has(minute)) {
        const utc = new Date(minute * 60000).toISOString().replace('.000Z', 'Z');
        clock.set(minute, stamp(utc, scope.timezone));
      }
      return clock.get(minute);
    }
    const first = wall(end - 360).slice(0, 10), last = wall(end - 1).slice(0, 10);
    const seen = new Set(), remaining = new Map(), byDay = new Map();
    const order = fields.map(f => ledger.components.indexOf(f));
    check(!order.includes(-1));
    for (const [d, index, pieces, n, c, unknown] of ledger.rows) {
      if (d < first || d > last) continue;
      const id = key(d, index);
      if (!remaining.has(id)) remaining.set(id, [0, 0, zero()]);
      const pool = remaining.get(id);
      pool[0] += n;
      pool[1] += c;
      if (!unknown && validParts(pieces, n)) order.forEach((i, j) => { pool[2][j] += pieces[i]; });
      byDay.set(d, (byDay.get(d) || 0) + c);
    }
    const activity = rows.map(row => {
      check(Array.isArray(row) && row.length === 6);
      const [slot, day, modelId, tokens, calls, parts] = row;
      const id = key(slot, day, modelId);
      check(count(slot) < 72 && !seen.has(id) && count(calls) > 0);
      // A five-minute slot can straddle the collector's midnight. No other
      // day in the ledger is eligible, even when its counters happen to fit.
      const stop = end - 5 * slot;
      check(day === wall(stop - 5).slice(0, 10) || day === wall(stop - 1).slice(0, 10));
      seen.add(id);
      const pool = remaining.get(key(day, count(modelId)));
      check(!!pool && count(tokens) <= pool[0] && calls <= pool[1]);
      pool[0] -= tokens;
      pool[1] -= calls;
      byDay.set(day, byDay.get(day) - calls);
      if (parts !== null) {
        check(validParts(parts, tokens));
        parts.forEach((n, i) => { pool[2][i] = count(pool[2][i] - n); });
      }
      const model = ledger.models[modelId];
      return {day, slot, tool: model.source, model: model.hidden ? 'other' : safeLabel(model.model),
        calls, tokens, parts, revised: false};
    });
    const missing = new Map();
    for (const row of unplaced) {
      check(Array.isArray(row) && row.length === 2);
      const [d, n] = row;
      check(count(n) > 0);
      if (date(d) < first || d > last) continue;
      check(!missing.has(d) && n <= byDay.get(d));
      missing.set(d, n);
    }
    return {end, rows: activity, missing, wall, scope};
  }

  function matches(row, focus) {
    return (!focus.tool || focus.tool === row.tool) && (!focus.model || focus.model === row.model);
  }
  function sumRows(rows) {
    if (!rows.length) return {tokens: null, calls: null, parts: null};
    let tokens = 0, calls = 0, parts = zero();
    for (const r of rows) {
      tokens += r.tokens;
      calls += r.calls;
      parts = parts && r.parts ? parts.map((v, i) => v + r.parts[i]) : null;
    }
    return {tokens, calls, parts};
  }
  function focusReport(report, focus) {
    if (!report || report.status === 'waiting' || !focus || (!focus.tool && !focus.model)) return report;
    const rows = report.rows.filter(row => matches(row, focus));
    const totals = sumRows(rows);
    if (report.status === 'revised') totals.parts = null;
    return {...report, ...totals, rows, historical: null, filtered: true,
      status: rows.length ? report.status : 'nomatch'};
  }
  function lookback(source, minutes, focus = {}) {
    check([15, 60, 180].includes(minutes));
    const size = minutes / 5, {scope, end, wall, missing} = source;
    function period(offset) {
      const start = end - offset - minutes, finish = end - offset;
      const from = wall(start), to = wall(finish);
      const d0 = from.slice(0, 10), d1 = wall(finish - 1).slice(0, 10);
      let unplaced = 0;
      for (const [day, n] of missing) if (day >= d0 && day <= d1) unplaced += n;
      const limited = !!((scope.since && scope.since > d0) || (scope.until && scope.until < d1));
      const available = source.rows.filter(r => r.slot >= offset / 5 && r.slot < offset / 5 + size);
      const selected = available.filter(r => matches(r, focus));
      const slots = Array.from({length: size}, () => []);
      const groups = new Map();
      for (const r of selected) {
        slots[size - 1 - (r.slot - offset / 5)].push(r);
        merge(groups, r.day, r.tool, r.model, r.tokens, r.calls, r.parts);
      }
      const rows = Array.from(groups.values(), ([day, tool, model, tokens, calls, parts]) =>
        ({day, tool, model, tokens, calls, parts, revised: false}));
      const filtered = !!(focus.tool || focus.model);
      const status = !rows.length ? (filtered ? 'nomatch' : 'unrecorded') :
        unplaced || limited ? 'recent_partial' : 'recent';
      return {...sumRows(rows), rows, from, to, timezone: scope.timezone, filtered, status,
        slots: slots.map(rows => ({...sumRows(rows), rows})), unplaced, limited, minutes};
    }
    const report = period(0);
    report.prior = period(minutes);
    return report;
  }
  return Object.freeze({scopeOf, project, compact, validate, compare, rank, amount, timeOrder,
    readRecent, lookback, focusReport, changes});
})();
