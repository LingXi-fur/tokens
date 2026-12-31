/* Only the local live shell includes this controller. Its sole data feed is
 * the existing poller's accepted snapshot. Never request or scan on click. */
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
  function mount(language, scanSeconds) {
    let en = language === 'en', kind = 'live';
    const tr = (zh, english) => en ? english : zh;
    function cadence() {
      if (!Number.isSafeInteger(scanSeconds) || scanSeconds <= 0) return '';
      const minutes = scanSeconds % 60 === 0;
      const n = minutes ? scanSeconds / 60 : scanSeconds;
      const unit = minutes ? tr('分钟', 'minute') : tr('秒', 'second');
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
    let action = null, copyId = 0, cached = null;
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
      scope = 'round';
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
      action = null;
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
      get('start').hidden = !!state && !state.finish;
      get('start').disabled = !canWrite();
      get('stop').hidden = !round() || !!state.finish;
      get('stop').disabled = !canWrite() || active?.tokens == null;
      get('undo').hidden = !historyAvailable;
      get('clear').hidden = !raw;
      get('export').hidden = !state;
      get('import').disabled = !canWrite();
      get('tabs').hidden = !state;
      get('copy').hidden = report?.tokens == null;
      get('csv').hidden = !report?.rows.length;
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
        <div class="um-body">
          <div class="um-summary">
            <p id="meter-window"></p>
            <div id="meter-total"></div>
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
              <button type="button" id="meter-flip"></button>
            </div>
            <div id="meter-rows"></div>
            <button type="button" id="meter-more" hidden></button>
          </div>
        </div>
        <div class="um-foot">
          <button type="button" id="meter-copy"></button>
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
      for (const btn of get('groups').children) {
        btn.onclick = () => {
          if (group !== btn.dataset.by) {
            group = btn.dataset.by;
            limit = 6;
            renderRows();
          }
        };
      }
      get('metric').onchange = e => { metric = e.target.value; renderRows(); };
      get('flip').onclick = () => { metric = metric === 'tokens' ? 'nonread' : 'tokens'; renderRows(); };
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
      get('csv').onclick = exportRows;
      get('report').onclick = e => openDashboardFeedback(e.currentTarget);
    }
    function switchScope(next) {
      scope = next;
      action = null;
      limit = 6;
      paint();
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
      download(text + '\r\n', 'text/csv;charset=utf-8', 'tokens-meter-' + report.to.slice(0, 10) + '.csv');
      feedback(tr('明细含日期、工具和型号，请留在本机。', 'Private file with dates, tools and models.'));
    }
    async function copy() {
      if (report?.tokens == null) return;
      const id = ++copyId;
      const lines = [get('title').textContent + ' · ' + fmt(report.tokens) + ' Token · ' +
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
      report = round() ? active : (current ? core.compare(current) : null);
      copyId++;
      feedback('');
      get('plain').hidden = true;
      get('plain').value = '';
      const title = !round() ? tr('扫描当日用量', 'Scan day usage') :
        report?.status === 'revised' ? tr('记录净变化', 'Net change') :
        frozen() ? tr('本轮用量 · 已结束', 'Usage · Final') : tr('本轮用量', 'Usage meter');
      set('title', title);
      set('round', tr('本轮', 'Round'));
      set('day', tr('当日', 'Scan day'));
      get('tabs').setAttribute('aria-label', tr('统计范围', 'Usage scope'));
      for (const id of ['round', 'day']) get(id).setAttribute('aria-pressed', String(scope === id));
      set('start', raw ? tr('新一轮', 'New round') : tr('开始计量', 'Start measuring'));
      set('stop', tr('结束计量', 'Finish'));
      set('undo', tr('撤销', 'Undo'));
      set('cancel', tr('取消', 'Cancel'));
      set('copy', tr('复制汇总', 'Copy summary'));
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
      renderRows();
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
      } else if (status === 'unrecorded') {
        total.append(element('strong', 'um-wait', tr('当日暂无记录', 'No records on this day')));
        note = tr('没有记录的日期无法确认用量。', 'Usage is unknown for days without records.');
      } else {
        total.append(element('strong', '', show(tokens)), element('span', '', 'Token'));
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
        else if (from) note = tr('按全部来源的两次扫描计算，含并行工作与迟到的记录。', 'Across all sources, including concurrent and late records.');
        else note = tr('所有来源的当日记录。计量从上方扫描时间算起，可能包含点击前的用量。',
          'All sources. Measuring starts at the scan time shown above and may include earlier activity.');
        if (!parts && !revised) note += tr(' 横线表示分项不完整。', ' Dashes indicate missing splits.');
      }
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
    function renderRows() {
      const root = get('rows'), table = get('table');
      const expanded = new Set(Array.from(root.querySelectorAll('details[open]'), el => el.dataset.key));
      root.replaceChildren();
      table.hidden = !report?.rows.length;
      panel.classList.toggle('um-empty', table.hidden);
      if (table.hidden) return;
      get('metric').value = metric;
      for (const btn of get('groups').children) btn.setAttribute('aria-pressed', String(group === btn.dataset.by));
      const buckets = core.rank(report.rows, group, metric);
      const top = buckets[0], revised = report.status === 'revised';
      const show = revised ? signed : fmt;
      const complete = buckets.every(x => x.n !== null);
      const flip = metric === 'tokens' ? 'nonread' : 'tokens';
      const canFlip = report.parts && report.tokens && ['tokens', 'nonread'].includes(metric);
      get('flip').hidden = !canFlip;
      set('flip', flip === 'nonread' ? tr('扣除读取', 'Exclude reads') : tr('看全部', 'Include reads'));
      let answer;
      if (revised) answer = tr('按净变化的绝对值排序', 'Sorted by absolute change');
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
        if (complete && !revised && top.n > 0) {
          const fill = element('i');
          fill.style.width = 100 * bucket.n / top.n + '%';
          head.append(fill);
        }
        item.append(head);
        item.ontoggle = () => {
          if (!item.open || item.children.length > 1) return;
          const sub = group === 'tool' ? 'model' : 'tool';
          const more = element('div', 'um-detail');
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
      pending() { pending = true; updateControls(); }};
  }
  return {mount};
})();
