/* The meter uses the poller's accepted snapshot and the server's bounded
 * lookback counters. No independent refresh loop or log access here. */
const UsageMeterPanel = (() => {
  'use strict';
  const core = UsageMeterCore;
  const linked = new URLSearchParams(location.search).get('meter') === '1';
  const storeKey = 'tk-meter-v1', maxBytes = 1024 * 1024;
  const fmt = n => n == null ? '—' : n.toLocaleString('en-US');
  const signed = n => n > 0 ? '+' + fmt(n) : fmt(n);
  const time = s => s.slice(0, 19).replace('T', ' ');
  const dims = ['tool', 'model', 'day'];
  const metrics = ['tokens', 'nonread', 'cache_read', 'calls', 'input', 'output', 'cache_write', 'thoughts'];
  const labels = {
    tool: ['工具', 'Tool'], model: ['模型', 'Model'], day: ['日期', 'Date'],
    tokens: ['全部 Token', 'All tokens'], nonread: ['扣除缓存读取', 'Excluding reads'],
    cache_read: ['缓存读取', 'Cache reads'], calls: ['调用次数', 'Calls'],
    input: ['输入', 'Input'], output: ['输出', 'Output'],
    cache_write: ['缓存写入', 'Cache writes'], thoughts: ['思考', 'Reasoning'],
  };
  function element(tag, cls, text) {
    const el = document.createElement(tag);
    if (cls) el.className = cls;
    if (text != null) el.textContent = text;
    return el;
  }
  function mount(language, scanSeconds, onDemand = false) {
    let en = language === 'en', kind = 'live';
    const tr = (zh, english) => en ? english : zh;
    function cadence() {
      if (!Number.isSafeInteger(scanSeconds) || scanSeconds <= 0) return '';
      const minutes = scanSeconds % 60 === 0;
      const n = minutes ? scanSeconds / 60 : scanSeconds;
      const unit = minutes ? tr('分钟', 'minute') : tr('秒', 'second');
      if (onDemand) return tr('按需刷新。常规间隔 ' + n + ' ' + unit + '，到期后访问看板或读取接口时检查。',
        'On demand. After ' + n + ' ' + unit + (n === 1 ? '' : 's') + ', the next dashboard or API read checks usage.');
      return tr('常规扫描间隔 ' + n + ' ' + unit + '，刷新页面不会加快扫描。',
        'Scheduled interval ' + n + ' ' + unit + (n === 1 ? '' : 's') + '. Reloading won’t trigger a scan.');
    }
    const label = id => tr(...labels[id]);
    const get = id => document.getElementById('meter-' + id);
    const set = (id, value) => { if (get(id).textContent !== value) get(id).textContent = value; };
    const bar = document.getElementById('live-bar');
    const toggle = element('button', 'um-toggle');
    toggle.id = 'meter-toggle';
    toggle.type = 'button';
    toggle.hidden = true;
    toggle.setAttribute('data-i18n-skip', '');
    toggle.setAttribute('aria-controls', 'usage-meter');
    toggle.setAttribute('aria-expanded', 'false');
    toggle.innerHTML = '<svg aria-hidden="true" width="16" height="16" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"><circle cx="10" cy="11.5" r="6.7"/><path d="M8 1.8h4M10 11.5l2.5-3M15.6 6.1l1.1-1.2"/></svg><span id="meter-label"></span><b id="meter-mini" hidden></b>';
    bar.prepend(toggle);
    const panel = element('section', 'um');
    panel.id = 'usage-meter';
    panel.hidden = true;
    panel.setAttribute('data-i18n-skip', '');
    panel.setAttribute('aria-labelledby', 'meter-title');
    document.getElementById('live-progress').after(panel);

    let data = null, checked = null, busy = false, pending = false, failed = false;
    let state = null, previous = null, historyAvailable = false, memory = false;
    let raw = null, loaded = false, problem = '', active = null, current = null, report = null;
    let scope = 'round', group = 'tool', metric = 'tokens', limit = 6, usedLink = false;
    let showChanges = false;
    let action = null, copyId = 0, cached = null, hideReceipt = null;
    let inflight = null, recent = null, recentState = '', minutes = 60;
    const focus = {tool: '', model: ''};
    const round = () => scope === 'round' && state !== null;
    const frozen = () => round() && !!state.finish;
    const behind = () => current && state?.finish && core.timeOrder(current.at, state.finish.at) < 0;
    const canWrite = () => current && !behind() && !busy && !pending && !failed &&
      problem !== 'older' && problem !== 'conflict' &&
      !['syncing', 'error', 'offline', 'prepare', 'paused'].includes(kind);
    const feedback = msg => { if (!panel.hidden) set('feedback', msg); };
    function caption() {
      set('label', tr('本轮用量', 'Usage meter'));
      const mini = get('mini');
      mini.hidden = !raw;
      if (problem && raw) set('mini', tr('待核对', 'Check'));
      else if (state) {
        const total = active?.tokens;
        const compact = total == null ? tr('等待', 'Waiting') :
          total.toLocaleString('en-US', {notation: 'compact', maximumFractionDigits: 1});
        set('mini', state.finish ? tr('已结束', 'Final') :
          active?.status === 'revised' ? tr('净变化', 'Revised') : compact);
      }
      toggle.classList.toggle('um-active', !!state && !state.finish);
      toggle.classList.toggle('um-tagged', !mini.hidden);
    }
    function read() {
      loaded = true;
      try { raw = localStorage.getItem(storeKey); }
      catch { memory = true; raw = null; }
    }
    function loadState(expectedScope) {
      if (!raw) return null;
      if (raw.length > maxBytes) throw new Error('file');
      const record = JSON.parse(raw);
      if (Object.keys(record).length !== 2 || !record.start || !('finish' in record)) throw new Error('file');
      core.validate(record.start, expectedScope);
      if (record.finish !== null) {
        core.validate(record.finish, expectedScope, record.start.at.slice(0, 10));
        if (core.compare(record.finish, record.start).status === 'waiting') throw new Error('file');
      }
      return record;
    }
    function save(next, allowUndo = true) {
      const serialized = next && JSON.stringify(next);
      if (serialized && serialized.length > maxBytes) {
        feedback(tr('计量记录过大，保留原起点。', 'Checkpoint too large. The original was kept.'));
        return false;
      }
      if (!memory) {
        try {
          if (localStorage.getItem(storeKey) !== raw) {
            syncStorage();
            feedback(tr('另一标签页已更新，请核对后重试。', 'Updated in another tab. Review and try again.'));
            return false;
          }
          if (serialized) localStorage.setItem(storeKey, serialized);
          else localStorage.removeItem(storeKey);
        } catch {
          // Do not pretend a pre-existing persistent checkpoint was replaced.
          if (raw) {
            feedback(tr('无法写入浏览器，原起点已保留。', 'Browser storage blocked. Original kept.'));
            return false;
          }
          memory = true;
        }
      }
      historyAvailable = allowUndo && !problem;
      previous = historyAvailable ? state : null;
      state = next;
      raw = serialized;
      focus.tool = focus.model = '';
      problem = '';
      scope = 'round';
      limit = 6;
      refresh();
      return true;
    }
    function syncStorage() {
      if (!loaded || memory) return;
      read();
      state = previous = action = null;
      historyAvailable = false;
      if (scope !== 'recent') {
        focus.tool = focus.model = '';
        scope = 'round';
      }
      refresh();
    }
    window.addEventListener('storage', e => {
      if (e.key === storeKey || e.key === null) syncStorage();
    });
    // A range switch, metric switch or collapsed/reopened panel never needs
    // another ledger walk. Keep one point for the currently accepted wire.
    function pointFor(day) {
      if (!cached || cached.day !== (day || cached.point.at.slice(0, 10))) {
        const point = core.project(data, checked, day);
        cached = {day: day || point.at.slice(0, 10), point};
      }
      return cached.point;
    }
    function refresh() {
      copyId++;
      current = active = report = null;
      problem = '';
      if (!data || !checked) {
        problem = 'invalid';
      } else if (!panel.hidden || raw) {
        if (raw) {
          try {
            state = loadState(core.scopeOf(data));
            if (state.finish) active = core.compare(state.finish, state.start);
          } catch (err) {
            problem = err.message === 'scope' ? 'scope' : 'file';
            state = null;
          }
        }
        try {
          if (!active || !panel.hidden) current = pointFor(state && !state.finish ? state.start.at.slice(0, 10) : null);
          if (state && !state.finish) active = core.compare(current, state.start);
        } catch (err) {
          problem = ['incomplete', 'older', 'conflict'].includes(err.message) ? err.message : 'invalid';
        }
      }
      caption();
      if (!panel.hidden) paint();
    }
    function observe(next, meta) {
      const available = meta.has_snapshot === true && !meta.restored && next?.anonymized === false;
      toggle.hidden = !available;
      if (!available) {
        close();
        resetRecent();
        focus.tool = focus.model = '';
        scope = 'round';
        panel.replaceChildren();
        get('mini').textContent = '';
        data = checked = state = previous = raw = current = active = cached = report = action = null;
        loaded = historyAvailable = pending = false;
        return;
      }
      if (!loaded) read();
      if (meta.snapshot !== next.snapshot?.id || !meta.checked_at) {
        pending = true;
        updateControls();
        return;
      }
      pending = false;
      busy = meta.refreshing !== false;
      failed = !!(meta.error || meta.error_details);
      if (next !== data || checked !== meta.checked_at) {
        resetRecent('stale');
        cached = null;
        data = next;
        checked = meta.checked_at;
        refresh();
      } else updateControls();
      if (linked && !usedLink) {
        usedLink = true;
        open(false);
      }
    }
    function activity(nextKind, lang) {
      const changed = en !== (lang === 'en');
      en = lang === 'en';
      kind = nextKind;
      if (changed) {
        caption();
        if (!panel.hidden) paint();
      } else updateControls();
    }
    function open(focus = true) {
      if (toggle.hidden) return;
      if (!panel.childElementCount) build();
      panel.hidden = false;
      toggle.setAttribute('aria-expanded', 'true');
      refresh();
      if (focus) {
        get('title').focus({preventScroll: true});
        toggle.scrollIntoView({block: 'start', behavior: 'instant'});
      }
    }
    function close() {
      if (panel.hidden) return;
      dismissReceipt();
      action = null;
      if (scope === 'recent') scope = state ? 'round' : 'day';
      resetRecent();
      focus.tool = focus.model = '';
      panel.hidden = true;
      toggle.setAttribute('aria-expanded', 'false');
      copyId++;
      toggle.focus({preventScroll: true});
    }
    toggle.onclick = () => panel.hidden ? open(false) : close();

    function message() {
      const messages = {
        invalid: ['这份快照无法对账，等下次成功扫描再试。', 'Cannot verify this snapshot. Wait for a new scan.'],
        incomplete: ['有记录被跳过或总量不完整，本次不计算。', 'Skipped records or incomplete totals. Comparison unavailable.'],
        file: ['已存起点无法核对，未改动原数据。', 'The saved start is invalid and was left untouched.'],
        scope: ['采集范围或时区已变更，原起点仍保留。', 'Scope or time zone changed. The original start is safe.'],
        older: ['当前扫描早于起点，等看板更新。', 'This scan predates the start. Wait for an update.'],
        conflict: ['同一时刻计数不一致，请等下次扫描。', 'Conflicting counters at one time. Wait for a new scan.'],
      };
      if (problem) return tr(...messages[problem]);
      if (behind()) return tr('本页扫描早于结束时间，等看板更新后再开始。',
        'This tab predates the finish. Wait for an update before starting again.');
      if (frozen() && (busy || pending || failed || ['paused', 'offline', 'error'].includes(kind))) {
        return tr('结果已锁定，待同步恢复后可开始新一轮。', 'Result saved. Resume updates to start another round.');
      }
      if (failed || kind === 'error' || kind === 'offline') {
        return tr('同步失败，保留最近一次完整记录。', 'Update failed. Showing the last complete scan.');
      }
      if (kind === 'paused') return tr('本页已暂停刷新，请先恢复刷新。', 'Refresh is paused. Resume it to mark a scan.');
      if (pending || busy) return tr('正在更新，暂时显示上次的完整记录。', 'Updating. Showing the previous complete scan.');
      return '';
    }
    function updateControls() {
      if (panel.hidden) return;
      const warning = message();
      set('warning', warning);
      get('warning').hidden = !warning;
      get('start').hidden = scope === 'recent' || (!!state && !state.finish);
      get('start').disabled = !canWrite();
      get('stop').hidden = !round() || !!state.finish;
      get('stop').disabled = !canWrite() || active?.tokens == null;
      get('undo').hidden = !historyAvailable || scope === 'recent';
      get('clear').hidden = !raw;
      get('export').hidden = !state;
      get('import').disabled = !canWrite();
      // An early retry can receive the next packet before the dashboard
      // accepts its matching wire. Keep the previous result or wait for it.
      get('again').disabled = busy || pending;
      set('again', busy || pending ? tr('更新中…', 'Updating…') :
        recentState === 'stale' ? tr('更新回看', 'Update') : tr('重试', 'Retry'));
      get('round').hidden = !state;
      get('options').hidden = scope === 'recent';
      get('copy').hidden = report?.tokens == null;
      get('csv').hidden = !report?.rows.length;
      get('receipt').hidden = !canPrint();
      if (!canPrint()) dismissReceipt();
      get('confirm').hidden = !action;
      if (action) {
        set('confirm-text', action.clear ?
          tr('清除本浏览器的本轮记录？不会删除看板数据。', 'Clear this round in this browser? Dashboard data stays intact.') :
          tr('用新起点替换本轮记录？', 'Replace this round with a new start?'));
        set('confirm-ok', action.clear ? tr('确认清除', 'Clear') : tr('替换起点', 'Replace'));
        get('confirm-ok').disabled = !action.clear && !canWrite();
      }
    }
    function build() {
      // Fixed structure only. Every label and every value uses textContent.
      panel.innerHTML = `
        <div class="um-head">
          <h2 id="meter-title" tabindex="-1"></h2>
          <div class="um-switch" id="meter-tabs" role="group">
            <button id="meter-round" type="button"></button><button id="meter-day" type="button"></button>
            <button id="meter-recent" type="button"></button>
          </div>
          <div class="um-buttons">
            <button id="meter-undo" type="button" hidden></button>
            <button id="meter-start" type="button" class="um-primary"></button>
            <button id="meter-stop" type="button" hidden></button>
            <button id="meter-close" type="button">×</button>
          </div>
        </div>
        <div id="meter-confirm" class="um-line" role="group" aria-labelledby="meter-confirm-text" hidden>
          <span id="meter-confirm-text"></span>
          <button id="meter-cancel" type="button"></button>
          <button id="meter-confirm-ok" type="button"></button>
        </div>
        <p id="meter-warning" role="status" hidden></p>
        <div id="meter-time-tools" hidden>
          <div class="um-switch" id="meter-durations" role="group" hidden>
            <button type="button" data-minutes="15"></button>
            <button type="button" data-minutes="60"></button>
            <button type="button" data-minutes="180"></button>
          </div>
          <div id="meter-filters" hidden>
            <select id="meter-only-tool"></select>
            <select id="meter-only-model"></select>
            <button id="meter-reset-filter" type="button" hidden></button>
          </div>
          <span id="meter-recent-status" role="status" hidden></span>
          <button id="meter-again" type="button" hidden></button>
        </div>
        <div class="um-body">
          <div class="um-summary">
            <p id="meter-window"></p>
            <div id="meter-total"></div>
            <div id="meter-trend" hidden></div>
            <div id="meter-breakdown"></div>
            <p id="meter-note"></p>
            <p id="meter-past" hidden></p>
          </div>
          <div class="um-table" id="meter-table">
            <div class="um-line">
              <div class="um-switch" id="meter-groups" role="group">
                <button data-by="tool" type="button"></button>
                <button data-by="model" type="button"></button>
                <button data-by="day" type="button"></button>
              </div>
              <select id="meter-metric"></select>
            </div>
            <div class="um-line um-explain">
              <span id="meter-answer" role="status"></span>
              <button type="button" id="meter-moves" aria-controls="meter-rows" hidden></button>
              <button type="button" id="meter-flip"></button>
            </div>
            <div id="meter-rows"></div>
            <button type="button" id="meter-more" hidden></button>
            <div id="meter-change" hidden></div>
          </div>
        </div>
        <div class="um-foot">
          <button type="button" id="meter-copy"></button>
          <button type="button" id="meter-receipt" aria-haspopup="dialog" hidden></button>
          <button type="button" id="meter-csv"></button>
          <button type="button" id="meter-report" aria-haspopup="dialog"></button>
          <span id="meter-feedback" role="status"></span>
          <textarea readonly id="meter-plain" hidden></textarea>
          <details id="meter-options">
            <summary id="meter-privacy"></summary>
            <p id="meter-policy"></p>
            <div class="um-line">
              <button type="button" id="meter-import"></button>
              <input type="file" accept=".json,application/json" hidden id="meter-file">
              <button type="button" id="meter-export" hidden></button>
              <button type="button" id="meter-clear" hidden></button>
            </div>
          </details>
        </div>`;
      for (const name of metrics) get('metric').add(new Option('', name));
      panel.onkeydown = e => {
        if (e.key !== 'Escape' || e.target.tagName === 'SELECT') return;
        e.stopPropagation();
        if (action) cancel(); else close();
      };
      get('close').onclick = close;
      get('cancel').onclick = cancel;
      get('confirm-ok').onclick = commit;
      get('clear').onclick = () => ask({clear: true, trigger: 'clear'});
      get('start').onclick = () => {
        if (!canWrite()) return;
        if (raw) ask({trigger: 'start'});
        else begin();
      };
      get('stop').onclick = () => {
        if (!canWrite() || !state || state.finish || active?.tokens == null) return;
        action = null;
        if (save({start: state.start, finish: current})) {
          feedback(tr('已锁定结果，后续扫描不再计入。', 'Saved. Later scans will not change this round.'));
          get('undo').focus({preventScroll: true});
        }
      };
      get('undo').onclick = () => {
        if (!historyAvailable) return;
        action = null;
        if (save(previous, false)) {
          feedback(tr('已撤销。', 'Undone.'));
          get('title').focus({preventScroll: true});
        }
      };
      get('round').onclick = () => switchScope('round');
      get('day').onclick = () => switchScope('day');
      get('recent').onclick = () => switchScope('recent');
      get('again').onclick = readWindow;
      for (const button of get('durations').children) {
        button.onclick = () => {
          minutes = Number(button.dataset.minutes);
          limit = 6;
          paint();
        };
      }
      for (const dimension of ['tool', 'model']) {
        get('only-' + dimension).onchange = e => {
          focus[dimension] = e.target.value;
          limit = 6;
          paint();
        };
      }
      get('reset-filter').onclick = () => {
        focus.tool = focus.model = '';
        limit = 6;
        paint();
        get('only-tool').focus({preventScroll: true});
      };
      for (const btn of get('groups').children) {
        btn.onclick = () => {
          if (group !== btn.dataset.by) {
            group = btn.dataset.by;
            limit = 6;
            renderRows();
          }
        };
      }
      get('moves').onclick = () => {
        showChanges = !showChanges;
        limit = 6;
        renderRows();
      };
      get('metric').onchange = e => { metric = e.target.value; renderMetric(); };
      get('flip').onclick = () => { metric = metric === 'tokens' ? 'nonread' : 'tokens'; renderMetric(); };
      get('more').onclick = () => {
        const first = limit;
        limit += 20;
        renderRows();
        get('rows').children[first]?.querySelector('summary').focus();
      };
      get('import').onclick = () => get('file').click();
      get('file').onchange = importStart;
      get('export').onclick = exportStart;
      get('copy').onclick = copy;
      get('receipt').onclick = receipt;
      get('csv').onclick = exportRows;
      get('report').onclick = e => openDashboardFeedback(e.currentTarget);
    }
    // Only entering Look back (or explicitly retrying) can read this small
    // loopback resource. A normal poll invalidates the view, never fetches it.
    function resetRecent(reason = '') {
      if (inflight) inflight.abort();
      inflight = recent = null;
      recentState = reason;
    }
    async function readWindow() {
      if (panel.hidden || !current || scope !== 'recent' || inflight) return;
      resetRecent('loading');
      const controller = inflight = new AbortController();
      const timer = setTimeout(() => controller.abort(), 8000);
      paint();
      try {
        const response = await fetch('/api/recent', {
          cache: 'no-store', mode: 'same-origin', redirect: 'error', signal: controller.signal,
        });
        if (!response.ok) throw new Error('failed');
        const packet = await response.json();
        if (inflight !== controller || controller.signal.aborted) throw new Error('failed');
        if (packet.unavailable) throw new Error(packet.unavailable);
        recent = core.readRecent(packet, data, checked);
        recentState = '';
      } catch (err) {
        if (inflight === controller) {
          recentState = ['limit', 'incomplete', 'stale'].includes(err.message) ? err.message : 'failed';
        }
      } finally {
        clearTimeout(timer);
        if (inflight === controller) {
          inflight = null;
          paint();
          if (document.activeElement === document.body) get('recent').focus({preventScroll: true});
        }
      }
    }
    function renderFilters(rows) {
      const filtering = !!(focus.tool || focus.model);
      const visible = (rows.length > 0 || filtering) && (scope !== 'recent' || !!recent);
      get('filters').hidden = !visible;
      get('reset-filter').hidden = !filtering;
      if (!visible) return;
      set('reset-filter', tr('重置筛选', 'Reset filters'));
      for (const dimension of ['tool', 'model']) {
        const select = get('only-' + dimension);
        const all = dimension === 'tool' ? tr('全部工具', 'All tools') : tr('全部模型', 'All models');
        const values = new Set(rows.map(row => row[dimension]));
        const selected = focus[dimension];
        if (selected) values.add(selected);
        select.setAttribute('aria-label', dimension === 'tool' ?
          tr('只看工具', 'Filter by tool') : tr('只看模型', 'Filter by model'));
        select.replaceChildren(new Option(all, ''));
        for (const id of Array.from(values).sort()) select.add(new Option(name(dimension, id), id));
        select.value = selected;
        select.title = selected ? name(dimension, selected) : all;
        select.classList.toggle('um-selected', !!selected);
      }
    }
    function selectReport() {
      if (scope === 'recent') {
        const choices = recent ? recent.rows.filter(row => row.slot < minutes * 2 / 5) : [];
        renderFilters(choices);
        return recent ? core.lookback(recent, minutes, focus) : null;
      }
      const base = round() ? active : current ? core.compare(current) : null;
      renderFilters(base?.rows || []);
      return core.focusReport(base, focus);
    }
    function renderTimeControls() {
      const viewing = scope === 'recent';
      get('durations').hidden = !viewing;
      get('again').hidden = !viewing || !!recent || !!inflight || !current;
      get('durations').setAttribute('aria-label', tr('回看时长', 'Lookback duration'));
      for (const button of get('durations').children) {
        const n = Number(button.dataset.minutes);
        button.textContent = n === 15 ? tr('15 分钟', '15 min') : n / 60 + tr(' 小时', ' hr');
        button.setAttribute('aria-pressed', String(n === minutes));
      }
      get('recent-status').hidden = !viewing || !!recent || !current;
      get('time-tools').hidden = !viewing && get('filters').hidden;
      if (get('recent-status').hidden) return;
      const notices = {
        loading: ['正在读取本机汇总…', 'Reading local counters…'],
        stale: ['有新的扫描结果，请更新回看。', 'A new scan is available. Update this view.'],
        incomplete: ['这次采集不完整，请等下次扫描。', 'Incomplete scan. Wait for the next one.'],
        limit: ['活跃组合太多，回看未保留。可查看当日用量。', 'Too many active groups for lookback. See the scan day.'],
        failed: ['无法核对回看记录。请重试或查看当日用量。', 'Could not verify the records. Retry or see the scan day.'],
      };
      set('recent-status', tr(...(notices[recentState] || notices.stale)));
    }
    function switchScope(next) {
      if (next !== 'recent' && inflight) resetRecent();
      scope = next;
      action = null;
      limit = 6;
      if (next === 'recent' && !recent && current && !inflight && !pending && !busy) readWindow();
      else paint();
    }
    function ask(next) {
      action = next;
      updateControls();
      get('cancel').focus();
    }
    function cancel() {
      const trigger = action?.trigger;
      action = null;
      updateControls();
      if (trigger) get(trigger).focus();
    }
    function commit() {
      if (!action) return;
      const {clear, point} = action;
      action = null;
      if (!clear) begin(point);
      else if (save(null, false)) {
        feedback(tr('本轮记录已清除。', 'Round cleared.'));
        get('start').focus({preventScroll: true});
      }
      updateControls();
    }
    function begin(point) {
      if (!canWrite()) return;
      if (point) {
        try {
          core.validate(point, current.scope);
          const after = pointFor(point.at.slice(0, 10));
          core.compare(after, point);
        } catch {
          feedback(tr('无法与当前快照对比，原起点已保留。', 'Cannot compare this start. Original kept.'));
          return;
        }
      }
      action = null;
      if (save({start: point || core.compact(current), finish: null}, !problem)) {
        feedback(tr('已用完整扫描作为起点。', 'Start saved from a complete scan.'));
        get('title').focus({preventScroll: true});
      }
    }
    async function importStart(event) {
      const field = event.target, file = field.files[0];
      field.value = '';
      if (!file || !canWrite()) return;
      const original = raw;
      try {
        if (file.size > maxBytes) throw new Error('size');
        const source = await file.text();
        if (panel.hidden || original !== raw || !canWrite()) return;
        const point = core.validate(JSON.parse(source), current.scope);
        if (raw) ask({point, trigger: 'import'});
        else begin(point);
      } catch {
        feedback(tr('起点文件无效、范围不同或超过 1 MB，未导入。',
          'Invalid checkpoint, different scope or over 1 MB. Nothing imported.'));
      }
    }
    function download(contents, type, filename) {
      const link = element('a');
      link.href = URL.createObjectURL(new Blob([contents], {type}));
      link.download = filename;
      link.click();
      setTimeout(() => URL.revokeObjectURL(link.href), 1000);
    }
    function canPrint() {
      return !!(report?.parts && report.calls > 0 && report.status !== 'revised' &&
        !problem && !report.unplaced && !report.limited && !failed && !pending && !['error', 'offline'].includes(kind));
    }
    function dismissReceipt() {
      if (hideReceipt) hideReceipt();
      hideReceipt = null;
    }
    function receipt() {
      if (!canPrint()) return;
      try {
        hideReceipt = UsageReceipt.open({
          en, tokens: report.tokens, calls: report.calls, reads: report.parts[2],
          minutes: report.minutes, round: round(), final: frozen(), filtered: !!report.filtered,
        }, get('receipt'), download);
      } catch {
        feedback(tr('无法预览图片，可复制汇总。', 'Preview unavailable. Try Copy summary.'));
      }
    }
    function exportStart() {
      if (state) download(JSON.stringify(state.start) + '\n', 'application/json',
        'tokens-start-' + state.start.at.slice(0, 10) + '.json');
    }
    function exportRows() {
      if (!report?.rows.length) return;
      // Date, tool and model are checked identifiers. Never use a display
      // name, arbitrary spreadsheet cell or a session field in this export.
      const fields = ['status', 'start', 'end', 'day', 'tool', 'model', 'tokens', 'calls',
        'input', 'output', 'cache_read', 'cache_write', 'thoughts', 'nonread'];
      const rows = report.rows.map(r => {
        const parts = report.status === 'revised' ? null : r.parts;
        return [report.status, report.from, report.to, r.day, r.tool, r.model, r.tokens, r.calls,
          ...(parts || Array(5).fill('')), parts ? r.tokens - parts[2] : ''];
      });
      const text = [fields, ...rows].map(row => row.join(',')).join('\r\n');
      const subset = (report.minutes ? report.minutes + 'm-' : '') + (report.filtered ? 'filtered-' : '');
      download(text + '\r\n', 'text/csv;charset=utf-8', 'tokens-meter-' + subset + report.to.slice(0, 10) + '.csv');
      feedback(tr('明细含日期、工具和型号，请留在本机。', 'Private file with dates, tools and models.'));
    }
    async function copy() {
      if (report?.tokens == null) return;
      const id = ++copyId;
      const span = report.minutes ? ' · ' + report.minutes + tr(' 分钟', ' min') : '';
      const lines = [get('title').textContent + span + ' · ' + fmt(report.tokens) + ' Token · ' +
        fmt(report.calls) + tr(' 次调用', ' calls')];
      if (report.parts) lines.push(label('cache_read') + ' ' + fmt(report.parts[2]) +
        ' · ' + label('nonread') + ' ' + fmt(report.tokens - report.parts[2]));
      for (const name of ['note', 'past', 'warning']) {
        const node = get(name);
        if (!node.hidden && node.textContent) lines.push(node.textContent);
      }
      const text = lines.join('\n');
      try {
        await navigator.clipboard.writeText(text);
        if (id !== copyId) return;
        get('plain').hidden = true;
        feedback(tr('已复制，不含名称和时间。', 'Copied without labels or times.'));
      } catch {
        if (id !== copyId) return;
        const area = get('plain');
        area.hidden = false;
        area.value = text;
        area.focus();
        area.select();
        feedback(tr('请手动复制选中的汇总。', 'Copy the selected summary.'));
      }
    }
    function paint() {
      dismissReceipt();
      report = selectReport();
      renderTimeControls();
      copyId++;
      feedback('');
      get('plain').hidden = true;
      get('plain').value = '';
      const title = scope === 'recent' ? tr('回看用量', 'Recent usage') :
        !round() ? tr('扫描当日用量', 'Scan day usage') :
        report?.status === 'revised' ? tr('记录净变化', 'Net change') :
        frozen() ? tr('本轮用量 · 已结束', 'Usage · Final') : tr('本轮用量', 'Usage meter');
      set('title', title);
      set('round', tr('本轮', 'Round'));
      set('day', tr('当日', 'Scan day'));
      set('recent', tr('回看', 'Look back'));
      get('tabs').setAttribute('aria-label', tr('统计范围', 'Usage scope'));
      const view = scope === 'recent' ? 'recent' : round() ? 'round' : 'day';
      for (const id of ['round', 'day', 'recent']) get(id).setAttribute('aria-pressed', String(view === id));
      set('start', raw ? tr('新一轮', 'New round') : tr('开始计量', 'Start measuring'));
      set('stop', tr('结束计量', 'Finish'));
      set('undo', tr('撤销', 'Undo'));
      set('cancel', tr('取消', 'Cancel'));
      set('copy', tr('复制汇总', 'Copy summary'));
      set('receipt', tr('用量小票', 'Receipt'));
      set('csv', tr('下载明细', 'Save CSV'));
      set('report', tr('反馈', 'Feedback'));
      get('csv').title = tr('CSV 包含日期、工具、型号和各分项，仅供本机使用',
        'Private CSV with dates, tools, models and components');
      get('close').setAttribute('aria-label', tr('收起本轮用量', 'Collapse meter'));
      get('plain').setAttribute('aria-label', tr('用量汇总', 'Usage summary'));
      set('privacy', memory ? tr('仅本标签页 · 起点管理', 'Tab only · Checkpoints') :
        tr('起点管理与统计口径', 'Checkpoints & scope'));
      get('privacy').classList.toggle('um-alert', memory);
      set('policy', (memory ? tr('浏览器无法保存，刷新会丢失起点。', 'Storage unavailable. Reloading will lose this start. ') :
        tr('仅在本浏览器保存这一轮，清除网站数据会移除记录。', 'Only this round is saved in this browser. Clearing site data removes it. ')) +
        tr('覆盖全部采集来源，不跟随首页筛选。按两次扫描统计起点当天及之后的变化，较早日期另列。缓存读取可能计费，此处不计算金额。起点文件包含日期、工具和筛选过的型号，请留在本机。',
           'All collected sources, independent of page filters. Counts changes from the start day onward. Earlier dates are separate. No charges calculated. Keep start files private. They include dates, tools and filtered model labels.'));
      set('export', tr('下载起点', 'Download start'));
      set('import', tr('导入起点', 'Import start'));
      set('clear', tr('清除本轮', 'Clear round'));
      if (report?.status === 'revised' && !['tokens', 'calls'].includes(metric)) metric = 'tokens';
      get('groups').setAttribute('aria-label', tr('分组方式', 'Group by'));
      for (const btn of get('groups').children) btn.textContent = label(btn.dataset.by);
      get('metric').setAttribute('aria-label', tr('计量指标', 'Usage metric'));
      for (const option of get('metric').options) {
        option.textContent = label(option.value);
        option.disabled = report?.status === 'revised' && !['tokens', 'calls'].includes(option.value);
      }
      updateControls();
      renderSummary();
      renderChange();
      renderMetric();
    }
    function renderSummary() {
      const total = get('total'), breakdown = get('breakdown');
      const showSplit = !!breakdown.querySelector('details[open]');
      total.replaceChildren();
      breakdown.replaceChildren();
      get('past').hidden = true;
      set('note', '');
      set('window', '');
      if (!report) return;
      const {from, to, status, parts, tokens, calls, historical} = report;
      const revised = status === 'revised';
      const show = revised ? signed : fmt;
      const shifted = from && from.slice(-6) !== to.slice(-6);
      const stamp = v => time(v) + (shifted ? ' UTC' + v.slice(-6) : '');
      const end = from && from.slice(0, 10) === to.slice(0, 10) ? stamp(to).slice(11) : stamp(to);
      const period = from && status !== 'waiting' ? stamp(from) + ' → ' + end : stamp(to);
      set('window', period + ' · ' + report.timezone);
      let note;
      if (status === 'waiting') {
        total.append(element('strong', 'um-wait', tr('等待下一次扫描', 'Waiting for a new scan')));
        const saved = memory ?
          tr('起点只在此标签页，关闭或刷新前请先下载。', 'This tab only. Download the start before closing or reloading.') :
          tr('起点已保存，关闭页面后再回来也能对比。', 'Start saved. Return here to compare after the next scan.');
        note = [saved, cadence()].filter(Boolean).join(' ');
      } else if (status === 'unrecorded' || status === 'nomatch') {
        const empty = status === 'nomatch' ? tr('没有匹配的记录', 'No matching records') :
          report.minutes ? tr('这段时间没有记录', 'No records in this period') : tr('当日暂无记录', 'No records on this day');
        total.append(element('strong', 'um-wait', empty));
        note = tr('没有记录时无法确认用量。', 'Usage is unknown without records.');
      } else {
        const unit = report.unplaced || report.limited ? tr('Token · 仅已知记录', 'Tokens · partial') : 'Token';
        total.append(element('strong', '', show(tokens)), element('span', '', unit));
        if (parts && tokens > 0) {
          const bar = element('div', 'um-bar');
          bar.setAttribute('aria-hidden', 'true');
          const fill = element('i');
          fill.style.width = (100 * (tokens - parts[2]) / tokens) + '%';
          bar.append(fill);
          breakdown.append(bar);
        }
        function line(parent, what, value, share = '') {
          const item = element('div', 'um-pair um-' + what);
          item.append(element('span', '', label(what) + share), element('b', '', show(value)));
          parent.append(item);
        }
        line(breakdown, 'nonread', parts ? tokens - parts[2] : null);
        line(breakdown, 'cache_read', parts ? parts[2] : null, parts && tokens > 0 ?
          ' · ' + (100 * parts[2] / tokens).toFixed(1).replace(/\.0$/, '') + '%' : '');
        line(breakdown, 'calls', calls);
        if (parts && tokens > 0) {
          const extra = element('details', 'um-parts');
          extra.open = showSplit;
          extra.append(element('summary', '', tr('输入与输出等分项', 'Input, output & other parts')));
          for (const key of ['input', 'output', 'cache_write', 'thoughts']) line(extra, key, core.amount(report, key));
          breakdown.append(extra);
        }
        if (revised) note = tr('有记录被删除或重算，仅显示净变化。', 'Some records were revised. Net changes only.');
        else if (status === 'unchanged') note = tr('扫描已更新，记录未增加。', 'New scan, no recorded increase.');
        else if (report.minutes) note = tr('按记录时间回看，截止到扫描开始前的完整分钟。', 'By record time, through the last complete minute before the scan.');
        else if (from && report.filtered) note = tr('计量保存所有来源，含并行工作。', 'The saved round includes all sources and parallel work.');
        else if (from) note = tr('按全部来源的两次扫描计算，含并行工作与迟到的记录。', 'Across all sources, including concurrent and late records.');
        else if (report.filtered) note = tr('起点仍覆盖所有来源。', 'Checkpoints still cover all sources.');
        else note = tr('所有来源的当日记录。计量从上方扫描时间算起，可能包含点击前的用量。',
          'All sources. Measuring starts at the scan time shown above and may include earlier activity.');
        if (!parts && !revised) note += tr(' 横线表示分项不完整。', ' Dashes indicate missing splits.');
      }
      if (report.filtered) note = tr('已筛选，汇总与导出仅含当前选择。', 'Summary and export are filtered. ') + note;
      if (report.limited) note += tr(' 采集范围只覆盖部分时段。', ' The collection covers only part of the interval.');
      if (report.unplaced) note += tr(' 相关日期全部来源中有 ' + fmt(report.unplaced) + ' 条记录无法定位时间，未计入。',
        ' ' + fmt(report.unplaced) + ' records across all sources on these dates had no reliable time and were excluded.');
      get('note').classList.toggle('um-partial', !!(report.unplaced || report.limited));
      set('note', note);
      if (historical?.days) {
        get('past').hidden = false;
        set('past', tr('更早日期另计 ', 'Earlier dates excluded ') +
          signed(historical.tokens) + ' Token · ' + signed(historical.calls) + tr(' 次调用', ' calls'));
      }
    }
    function name(dimension, value) {
      if (dimension === 'tool') return data.source_labels[value] || value;
      if (dimension === 'model' && value === 'other') return tr('其他或已隐藏型号', 'Other / hidden');
      return value;
    }
    function renderChange() {
      const root = get('change');
      root.replaceChildren();
      const prior = report?.prior;
      root.hidden = !prior || prior.status !== 'recent' || report.status !== 'recent';
      if (root.hidden) return;
      const stamp = (v, to) => (v.slice(0, 10) !== to.slice(0, 10) ? v.slice(5, 10) + ' ' : '') +
        v.slice(11, 16) + (v.slice(-6) === to.slice(-6) ? '' : ' ' + v.slice(-6));
      const interval = stamp(prior.from, report.to) + ' → ' + stamp(prior.to, report.to);
      const head = element('div', 'um-pair');
      head.append(element('b', '', tr('用量变化', 'Usage changes')),
        element('span', '', tr('上段 ', 'Previous ') + interval));
      root.append(head);
      const stats = element('div', 'um-changes');
      function add(title, value, prev, avg = false) {
        const row = element('div', 'um-change');
        const format = n => avg ? n.toLocaleString('en-US', {maximumFractionDigits: 1}) : fmt(n);
        row.append(element('span', '', title),
          element('span', '', format(prev) + ' → ' + format(value)));
        const diff = value - prev;
        const tiny = diff !== 0 && Math.abs(diff) < 0.05;
        const avgDiff = tiny ? (diff > 0 ? '↑ <0.1' : '↓ <0.1') : (diff > 0 ? '+' : '') + format(diff);
        row.append(element('b', '', avg ? avgDiff : signed(diff)));
        stats.append(row);
      }
      add(label('calls'), report.calls, prior.calls);
      add(tr('平均每次 Token', 'Tokens per call'), report.tokens / report.calls, prior.tokens / prior.calls, true);
      if (prior.parts && report.parts) {
        for (const id of ['cache_read', 'nonread']) add(label(id), core.amount(report, id), core.amount(prior, id));
      }
      root.append(stats);
    }
    function comparable() {
      return report?.status === 'recent' && report.prior?.status === 'recent' &&
        core.amount(report, metric) != null && core.amount(report.prior, metric) != null;
    }
    function comparisonText(bucket) {
      const show = n => n === null ? tr('无记录', 'No records') : fmt(n);
      return show(bucket.before) + ' → ' + show(bucket.after);
    }
    function changeDetail(bucket, sub, more) {
      more.append(element('p', '', label(metric) + tr(' · 上段 → 本段', ' · Previous → current')));
      const parts = core.changes(bucket.rows, bucket.previous, sub, metric);
      if (parts.length > 1) more.append(element('b', '', comparisonText(bucket)));
      for (const part of parts) {
        const line = element('div', 'um-change');
        line.append(element('span', '', name(sub, part.id)), element('span', '', comparisonText(part)),
          element('b', '', signed(part.n)));
        more.append(line);
      }
    }
    function renderTrend() {
      const root = get('trend');
      const wasOpen = !!root.querySelector('details[open]');
      const hadFocus = root.contains(document.activeElement);
      root.replaceChildren();
      root.hidden = !report?.slots || !report.rows.length;
      if (root.hidden) return;
      const {prior, slots, minutes} = report;
      const show = n => core.amount(n, metric);
      const now = show(report), before = show(prior);
      const canCompare = comparable();
      const unit = metric === 'calls' ? tr(' 次', ' calls') : ' Token';
      const info = element('p', 'um-comparison');
      if (!canCompare) {
        const reason = prior.status === 'unrecorded' || prior.status === 'nomatch' ?
          tr('上段没有匹配记录，无法对比。', 'No matching records in the preceding period.') :
          tr('时间或分项不完整，无法对比。', 'Incomplete time or metric coverage. No comparison.');
        if (metric !== 'tokens') info.append(element('span', '',
          label(metric) + tr(' · 本段 ', ' · Current ') + fmt(now)));
        info.append(element('span', '', reason));
      } else {
        const delta = now - before;
        const percent = before > 0 && Math.abs(delta / before) >= .0005 ? ' (' + (delta > 0 ? '+' : '−') +
          (Math.abs(delta / before) * 100).toFixed(1).replace(/\.0$/, '') + '%)' : '';
        const direction = delta === 0 ? tr('持平', 'Unchanged') : signed(delta) + unit + percent;
        const values = metric === 'tokens' ? tr('上段 ', 'Previous ') + fmt(before) : fmt(before) + ' → ' + fmt(now);
        info.append(element('span', '', label(metric) + ' · ' + values),
          element('b', '', direction));
      }
      root.append(info);
      const points = slots.map(show);
      const other = prior.slots.map(show);
      const max = Math.max(0, ...points, ...(canCompare ? other : []));
      const chart = element('details', 'um-plot');
      const head = element('summary');
      const bars = element('span', 'um-bars');
      bars.setAttribute('aria-hidden', 'true');
      function clock(i, previous) {
        const t = recent.end - (previous ? minutes : 0) - minutes + 5 * i;
        const at = recent.wall(t);
        return at.slice(11, 16) + (at.slice(-6) !== report.to.slice(-6) ? ' ' + at.slice(-6) : '');
      }
      const labels = element('span', 'um-axis');
      const start = clock(0, false), end = report.to.slice(11, 16);
      const legend = element('span', 'um-legend');
      if (canCompare) {
        legend.append(element('span', 'um-key', tr('本段', 'Current')),
          element('span', 'um-key um-previous-key', tr('上段', 'Prior')), tr('5 分钟明细', '5 min'));
      } else legend.textContent = tr('每 5 分钟 · 查看明细', 'View 5 min totals');
      labels.append(element('span', '', start), legend, element('span', '', end));
      const caption = tr('查看每 5 分钟的', 'View 5-minute totals for ') + label(metric);
      const peak = report.status === 'recent' && now != null ? Math.max(0, ...points) : 0;
      const peakAt = points.indexOf(peak);
      let peakNote;
      if (peak > 0) {
        const top = core.rank(slots[peakAt].rows, 'tool', metric)[0];
        const lead = name('tool', top.id) + tr(' 占 ', ' · ') + (100 * top.n / peak).toFixed(1).replace(/\.0$/, '') + '%';
        peakNote = element('span', 'um-peak');
        peakNote.append(element('span', '', tr('峰值 ', 'Peak ') + clock(peakAt, false) + ' · ' + fmt(peak) + unit),
          element('span', '', lead));
      }
      head.setAttribute('aria-label', caption + (peakNote ? '. ' + Array.from(peakNote.children, item => item.textContent).join(' · ') : ''));
      const table = element('div', 'um-ticks');
      function series(n, cls) {
        const bar = element('i', cls);
        if (n > 0 && max > 0) bar.style.height = Math.max(3, n / max * 100) + '%';
        return bar;
      }
      const tick = (i, isPrev) => clock(i, isPrev) + ' · ' + fmt((isPrev ? other : points)[i]);
      for (let i = 0; i < slots.length; ++i) {
        const pair = element('span');
        pair.append(series(points[i], 'um-now'));
        if (canCompare) pair.append(series(other[i], 'um-before'));
        pair.title = tick(i, false) + (canCompare ? ' / ' + tick(i, true) : '');
        bars.append(pair);
      }
      head.append(bars, labels);
      if (peakNote) head.append(peakNote);
      chart.append(head, table);
      chart.ontoggle = () => {
        if (!chart.open || table.childElementCount || !chart.isConnected) return;
        const row = (left, right, index) => {
          const current = slots[index], earlier = canCompare ? prior.slots[index] : null;
          const active = current?.rows.length || earlier?.rows.length;
          const line = element(active ? 'summary' : 'div', 'um-pair');
          line.append(element('span', '', left), element('span', '', right));
          if (!active) { table.append(line); return; }
          const slice = element('details', 'um-slice');
          if (peak > 0 && index === peakAt) line.classList.add('um-high');
          slice.append(line);
          table.append(slice);
          slice.ontoggle = () => {
            if (!slice.open || slice.children.length > 1 || !slice.isConnected) return;
            const body = element('div', 'um-sources');
            for (const segment of [current, earlier]) {
              if (!segment?.rows.length) continue;
              const when = segment === current ? tr('本段', 'Current') : tr('上段', 'Previous');
              body.append(element('b', '', when + ' · ' + clock(index, segment !== current) + ' · ' + label(metric)));
              for (const tool of core.rank(segment.rows, 'tool', metric)) {
                for (const model of core.rank(tool.rows, 'model', metric)) {
                  const entry = element('div');
                  entry.append(element('span', '', name('tool', tool.id) + ' · ' + name('model', model.id)),
                    element('b', '', fmt(model.n)));
                  body.append(entry);
                }
              }
            }
            slice.append(body);
          };
        };
        const dateLabel = r => r.from.slice(5, 10) === r.to.slice(5, 10) ?
          r.from.slice(5, 10) : r.from.slice(5, 10) + ' → ' + r.to.slice(5, 10);
        row(tr('本段 ', 'Current ') + dateLabel(report), canCompare ? tr('上段 ', 'Previous ') + dateLabel(prior) : '');
        for (let i = 0; i < slots.length; ++i) row(tick(i, false), canCompare ? tick(i, true) : '', i);
        table.append(element('p', '', tr('展开时段查看工具与模型。按起点列出，横线表示没有记录或分项缺失。', 'Expand a time for tools and models. Dashes mean no record or an unknown split.')));
      };
      root.append(chart);
      chart.open = wasOpen;
      if (hadFocus) head.focus({preventScroll: true});
    }
    function renderMetric() {
      renderTrend();
      renderRows();
    }
    // Switching the ranking leaves an open five-minute detail in place.
    function renderRows() {
      const root = get('rows'), table = get('table');
      const expanded = new Set(Array.from(root.querySelectorAll('details[open]'), el => el.dataset.key));
      root.replaceChildren();
      table.hidden = !report?.rows.length;
      panel.classList.toggle('um-empty', table.hidden);
      const allowChanges = group !== 'day' && comparable();
      if (!allowChanges) showChanges = false;
      get('moves').hidden = !allowChanges;
      if (table.hidden) return;
      set('moves', showChanges ? tr('看用量', 'Show usage') : tr('看增减', 'Show changes'));
      get('moves').title = showChanges ? tr('按本段用量排序', 'Rank by current usage') :
        tr('按与上段的差额绝对值排序', 'Rank by absolute change from the previous period');
      get('metric').value = metric;
      for (const btn of get('groups').children) btn.setAttribute('aria-pressed', String(group === btn.dataset.by));
      const buckets = showChanges ? core.changes(report.rows, report.prior.rows, group, metric) :
        core.rank(report.rows, group, metric);
      const top = buckets[0], revised = report.status === 'revised';
      const show = revised || showChanges ? signed : fmt;
      const complete = buckets.every(x => x.n !== null);
      const flip = metric === 'tokens' ? 'nonread' : 'tokens';
      const canFlip = report.parts && report.tokens && ['tokens', 'nonread'].includes(metric);
      get('flip').hidden = !canFlip;
      set('flip', flip === 'nonread' ? tr('扣除读取', 'Exclude reads') : tr('看全部', 'Include reads'));
      let answer;
      if (showChanges) {
        const net = core.amount(report, metric) - core.amount(report.prior, metric);
        const total = net ? tr('比上段 ', 'Vs previous ') + signed(net) : tr('总量持平', 'No net change');
        answer = total + tr(' · 按变化幅度排序', ' · Largest shifts first');
      } else if (revised) answer = tr('按净变化的绝对值排序', 'Sorted by absolute change');
      else if (!complete) answer = tr('横线表示分项缺失，无法完整排名。', 'Missing splits prevent a full ranking.');
      else if (!top.n) answer = tr('该分项没有新增。', 'No increase in this metric.');
      else {
        const sum = core.amount(report, metric);
        const pct = (100 * top.n / sum).toFixed(1).replace(/\.0$/, '') + '%';
        answer = name(group, top.id) + tr(' 占 ', ' · ') + pct;
        if (canFlip) {
          const next = core.rank(report.rows, group, flip);
          if (top.id !== next[0].id && top.n > (buckets[1]?.n || 0) && next[0].n > (next[1]?.n || 0)) {
            answer = (flip === 'nonread' ? tr('扣除读取后，', 'Excluding reads, ') : tr('计入读取后，', 'Including reads, ')) +
              name(group, next[0].id) + tr(' 最高', ' leads');
          }
        } else if (metric !== 'calls') answer = fmt(sum) + ' Token · ' + answer;
      }
      set('answer', answer);
      for (const bucket of buckets.slice(0, limit)) {
        const item = element('details', 'um-entry');
        item.dataset.key = group + '/' + bucket.id;
        const head = element('summary');
        head.append(element('span', 'um-name', name(group, bucket.id)), element('b', '', show(bucket.n)));
        if (showChanges) {
          const fill = element('i');
          fill.style.width = (top.n ? 50 * Math.abs(bucket.n / top.n) : 0) + '%';
          head.className = 'um-move' + (bucket.n < 0 ? ' um-decrease' : '');
          head.append(fill);
        } else if (complete && !revised && top.n > 0) {
          const fill = element('i');
          fill.style.width = 100 * bucket.n / top.n + '%';
          head.append(fill);
        }
        item.append(head);
        item.ontoggle = () => {
          if (!item.isConnected || !item.open || item.children.length > 1) return;
          const sub = group === 'tool' ? 'model' : 'tool';
          const more = element('div', 'um-detail');
          if (showChanges) {
            changeDetail(bucket, sub, more);
            item.append(more);
            return;
          }
          const n = bucket.rows.reduce((sum, r) => sum + r.tokens, 0);
          const c = bucket.rows.reduce((sum, r) => sum + r.calls, 0);
          more.append(element('p', '', show(n) + ' Token · ' + show(c) + tr(' 次调用', ' calls')));
          for (const part of core.rank(bucket.rows, sub, metric)) {
            const line = element('div', 'um-pair');
            line.append(element('span', '', name(sub, part.id)), element('b', '', show(part.n)));
            more.append(line);
          }
          item.append(more);
        };
        if (expanded.has(item.dataset.key)) item.open = true;
        root.append(item);
      }
      get('more').hidden = limit >= buckets.length;
      set('more', tr('显示更多', 'Show more') + ' · ' + Math.min(limit, buckets.length) + '/' + buckets.length);
    }
    return {observe, activity, open, available: () => !toggle.hidden,
      lookBack() {
        if (toggle.hidden) return;
        open();
        switchScope('recent');
        get('recent').focus({preventScroll: true});
      },
      pending() { pending = true; updateControls(); }};
  }
  return {mount};
})();
