/* A local, purpose-drawn usage ticket. Only counters and fixed options may
 * reach the renderer. Never capture the page, user labels or the clipboard. */
const UsageReceipt = (() => {
  'use strict';
  const number = n => n.toLocaleString('en-US', {maximumFractionDigits: 1});
  const text = (en, zh, english) => en ? english : zh;
  function draw(canvas, info, night) {
    const {en, tokens, calls, reads, minutes, round, final, filtered} = info;
    const tr = (zh, english) => text(en, zh, english);
    const period = minutes ? minutes + tr(' 分钟回看', ' min lookback') :
      round ? final ? tr('本轮合计', 'Final round') : tr('本轮进行中', 'Open round') :
        tr('扫描当日', 'Scan day');
    const other = tokens - reads;
    const ratio = tokens > 0 ? reads / tokens : 0;
    const label = period + (filtered ? tr(' · 已筛选', ' · Filtered') : '');
    const accent = night ? '#b9a7ff' : '#046b58';
    const ink = night ? '#f8f6ff' : '#122c29';
    const paper = night ? '#21243a' : '#fffef5';
    const ground = night ? '#101225' : '#c8efdd';
    const dim = night ? '#c7c9df' : '#546760';
    const line = night ? '#696d86' : '#a3bab1';
    const alt = night ? '#5edac2' : '#7763c4';
    canvas.width = 800;
    canvas.height = 1000;
    const c = canvas.getContext('2d');
    if (!c) throw new Error('canvas');
    c.scale(2, 2);
    const face = '-apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", sans-serif';
    function write(s, x, y, size, color = ink, weight = 550, align = 'left', width = 296) {
      c.textAlign = align;
      c.fillStyle = color;
      do {
        c.font = weight + ' ' + size + 'px ' + face;
        if (c.measureText(s).width <= width) break;
        size--;
      } while (size > 10);
      c.fillText(s, x, y, width);
    }
    function disk(x, y, r, color) {
      c.fillStyle = color;
      c.beginPath();
      c.arc(x, y, r, 0, Math.PI * 2);
      c.fill();
    }
    function rule(y) {
      c.beginPath();
      c.strokeStyle = line;
      c.lineWidth = 1;
      c.setLineDash([4, 4]);
      c.moveTo(52, y);
      c.lineTo(348, y);
      c.stroke();
      c.setLineDash([]);
    }
    c.fillStyle = ground;
    c.fillRect(0, 0, 400, 500);
    c.fillStyle = paper;
    c.beginPath();
    c.moveTo(24, 22);
    for (let x = 24; x < 376; x += 11) { c.lineTo(x + 5.5, 27); c.lineTo(x + 11, 22); }
    c.lineTo(376, 478);
    for (let x = 376; x > 24; x -= 11) { c.lineTo(x - 5.5, 473); c.lineTo(x - 11, 478); }
    c.closePath();
    c.fill();
    // Original four-toed stamp, identical on every receipt.
    c.save();
    c.translate(324, 67);
    c.rotate(.24);
    c.strokeStyle = accent;
    c.lineWidth = 1.5;
    c.beginPath();
    c.arc(0, 0, 22, 0, Math.PI * 2);
    c.stroke();
    c.fillStyle = accent;
    for (const [x, y, angle] of [[-12, -3, -.45], [-4.5, -10, -.2], [4.5, -10, .2], [12, -3, .45]]) {
      c.beginPath();
      c.ellipse(x, y, 3.1, 4.5, angle, 0, Math.PI * 2);
      c.fill();
    }
    c.beginPath();
    c.moveTo(-10, 8);
    c.bezierCurveTo(-8, 3, -5, -2, 0, -2);
    c.bezierCurveTo(5, -2, 8, 3, 10, 8);
    c.bezierCurveTo(13, 16, 4, 13, 0, 12);
    c.bezierCurveTo(-4, 13, -13, 16, -10, 8);
    c.fill();
    c.restore();
    write('tokens', 52, 70, 27, ink, 780);
    write(tr('用量小票', 'USAGE RECEIPT'), 150, 69, 13, accent, 670);
    rule(97);
    write(label, 52, 127, 14, dim, 580);
    write(number(tokens), 52, 179, 45, ink, 770, 'left', 235);
    write('TOKENS', 348, 178, 12, accent, 700, 'right');
    if (tokens) {
      c.fillStyle = accent;
      c.fillRect(52, 200, 296 * (1 - ratio), 9);
      c.fillStyle = alt;
      c.fillRect(348 - 296 * ratio, 200, 296 * ratio, 9);
    }
    function row(y, title, value, color) {
      if (color) disk(56, y - 5, 4, color);
      write(title, color ? 69 : 52, y, 14, dim, 500, 'left', 136);
      write(value, 348, y, 16, ink, 650, 'right', 139);
    }
    row(239, tr('扣除缓存读取', 'Excluding reads'), number(other), accent);
    row(270, tr('缓存读取', 'Cache reads') + (tokens ? ' · ' + number(100 * ratio) + '%' : ''), number(reads), alt);
    row(301, tr('调用次数', 'Calls'), number(calls));
    row(332, tr('平均每次 Token', 'Tokens per call'), calls ? number(tokens / calls) : '—');
    disk(24, 362, 12, ground);
    disk(376, 362, 12, ground);
    rule(362);
    write(tr('按记录汇总 · 未计算费用', 'Recorded usage · No pricing'), 200, 391, 13, dim, 520, 'center');
    // A decorative strip with no identifier or encoded usage data.
    for (let i = 0; i < 56; ++i) {
      c.fillStyle = ink;
      c.fillRect(60 + i * 5, 407, [2, 3, 1, 1, 4, 1, 3, 2, 1][i % 9], 18);
    }
    write('github.com/LingXi-fur/tokens', 200, 448, 13, accent, 600, 'center');
    canvas.setAttribute('aria-label', label + ' · ' + number(tokens) + ' Token · ' +
      number(calls) + tr(' 次调用 · 缓存读取 ', ' calls · cache reads ') + number(reads));
  }

  function open(info, opener, download) {
    if (activeModal()) return;
    const tr = (zh, english) => text(info.en, zh, english);
    const modal = document.createElement('div');
    modal.id = 'meter-slip';
    modal.className = 'modal';
    modal.setAttribute('data-i18n-skip', '');
    modal.innerHTML = `<div class="help-sheet um-slip" role="dialog" aria-modal="true" aria-labelledby="slip-title" aria-describedby="slip-privacy">
      <div class="help-head"><h3 id="slip-title"></h3><button class="help-close" id="slip-close" type="button">×</button></div>
      <canvas role="img"></canvas>
      <p id="slip-privacy"></p>
      <div class="um-slip-actions"><button id="slip-theme" type="button"></button><button id="slip-save" type="button"></button></div>
      <p id="slip-status" role="status"></p></div>`;
    const get = id => modal.querySelector('#slip-' + id);
    const canvas = modal.querySelector('canvas');
    const close = get('close'), save = get('save'), theme = get('theme');
    const themeName = document.documentElement.dataset.theme;
    let night = themeName === 'dark' || (themeName !== 'light' && matchMedia('(prefers-color-scheme:dark)').matches);
    const hide = () => {
      if (!modal.isConnected) return;
      document.removeEventListener('keydown', handleKey, true);
      closeModal(modal);
      modal.remove();
      canvas.width = canvas.height = 0;
    };
    function paint() {
      draw(canvas, info, night);
      theme.textContent = night ? tr('换成薄荷', 'Use mint') : tr('换成夜色', 'Use night');
    }
    get('title').textContent = tr('用量小票', 'Usage receipt');
    get('privacy').textContent = tr('图片包含上面的用量数字，省略名称和时间戳。请确认后再分享。',
      'Includes these counts. Names and timestamps are omitted. Review before sharing.');
    close.setAttribute('aria-label', tr('关闭小票', 'Close receipt'));
    save.textContent = tr('保存 PNG', 'Save PNG');
    paint();
    close.onclick = hide;
    modal.onclick = event => { if (event.target === modal) hide(); };
    // A download or a Safari pointer click may put focus on the document body.
    function handleKey(event) {
      if (activeModal() !== modal) return;
      if (event.key === 'Tab' && !modal.contains(document.activeElement)) {
        event.preventDefault();
        event.stopPropagation();
        close.focus({preventScroll: true});
        return;
      }
      if (event.key === 'Escape' || event.key === 'Tab') event.stopPropagation();
      if (event.key === 'Escape') { event.preventDefault(); hide(); }
      else if (event.key === 'Tab') trapModalFocus(event, modal);
      else if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k') {
        event.preventDefault();
        event.stopPropagation();
      }
    }
    modal.onkeydown = event => event.stopPropagation();
    theme.onclick = () => { night = !night; paint(); get('status').textContent = ''; };
    save.onclick = async () => {
      if (theme.disabled) return;
      save.focus({preventScroll: true});
      save.setAttribute('aria-disabled', 'true');
      theme.disabled = true;
      try {
        const image = await new Promise(done => canvas.toBlob(done, 'image/png'));
        if (!modal.isConnected) return;
        if (!image) throw new Error('PNG');
        download(image, 'image/png', 'tokens-receipt.png');
        get('status').textContent = tr('已请求下载。', 'Download requested.');
      } catch {
        get('status').textContent = tr('无法生成图片，请重试。', 'Could not create the image. Retry.');
      } finally {
        save.removeAttribute('aria-disabled');
        theme.disabled = false;
      }
    };
    document.body.append(modal);
    showModal(modal, opener);
    document.addEventListener('keydown', handleKey, true);
    close.focus({preventScroll: true});
    return hide;
  }
  return {open};
})();
