(function () {
  'use strict';

  var isZh = (document.documentElement.lang || '').toLowerCase().indexOf('zh') === 0;
  var labels = isZh ? {
    pages: [
      { title: '首页', url: 'index.html', desc: '项目能力、安装入口与合成数据预览', keywords: '首页 tokens token 统计 文档' },
      { title: '快速开始', url: 'getting-started.html', desc: '源码运行、首次检查、生成报告和常见配置', keywords: '源码 克隆 python 开始 html dashboard' },
      { title: 'CLI 参考', url: 'cli.html', desc: 'day、week、month、all、dashboard 与全部参数', keywords: '命令行 参数 source since until cache open' },
      { title: '在线 Demo', url: 'https://lingxi-fur.github.io/tokens/demo/?lang=zh', desc: '无需安装，直接体验真实 Dashboard 与纯合成数据', keywords: '在线 demo 体验 合成数据 无需安装 dashboard' },
      { title: 'Dashboard', url: 'dashboard.html', desc: '交互分析、工作模式、信号坞、导出与合成演示', keywords: '图表 模型 筛选 成就 年鉴 工作模式 信号坞 Token Flow 导出' },
      { title: '数据与隐私', url: 'data-and-privacy.html', desc: '日志路径、缓存、报告敏感信息与安全分享', keywords: '隐私 本地 日志 会话 cwd 路径 上传' },
      { title: '架构', url: 'architecture.html', desc: '读取、统一记录、聚合与报告生成流程', keywords: 'readers aggregate report config stdlib 架构' },
      { title: 'FAQ', url: 'faq.html', desc: '日志缺失、统计差异、主题、平台支持等问题', keywords: '问题 帮助 日志 无数据 时区 windows' }
    ],
    theme: { light: '亮色', dark: '暗色', auto: '自动' }, copy: '复制', copied: '已复制',
    empty: '没有匹配结果。试试“隐私”“dashboard”或“source”。', synthetic: '合成数据：', locale: 'zh-CN',
    onThisPage: '页内导航'
  } : {
    pages: [
      { title: 'Home', url: 'index.html', desc: 'Capabilities, installation, and synthetic preview', keywords: 'home tokens usage analytics local' },
      { title: 'Get started', url: 'getting-started.html', desc: 'Clone, diagnose, and generate the first report', keywords: 'source clone python doctor dashboard' },
      { title: 'CLI reference', url: 'cli.html', desc: 'Commands, ranges, sources, timezone, and output', keywords: 'command options source since until cache output' },
      { title: 'Live demo', url: 'https://lingxi-fur.github.io/tokens/demo/', desc: 'Try the real Dashboard with synthetic data and no installation', keywords: 'live demo try synthetic no install dashboard' },
      { title: 'Dashboard', url: 'dashboard.html', desc: 'Core analysis, Data Trail, labs, and shortcuts', keywords: 'chart model filter session context export' },
      { title: 'Data and privacy', url: 'data-and-privacy.html', desc: 'Local paths, cache, reports, and safe sharing', keywords: 'privacy local logs session cwd pseudonymize' },
      { title: 'Architecture', url: 'architecture.html', desc: 'Package structure and local data flow', keywords: 'readers aggregate package stdlib architecture' },
      { title: 'FAQ', url: 'faq.html', desc: 'Installation, missing logs, timezone, cache, and privacy', keywords: 'help no logs timezone windows browser' }
    ],
    theme: { light: 'light', dark: 'dark', auto: 'system' }, copy: 'Copy', copied: 'Copied',
    empty: 'No matching results. Try “privacy”, “dashboard”, or “source”.', synthetic: 'Synthetic data: ', locale: 'en-US',
    onThisPage: 'On this page'
  };
  var pages = labels.pages;

  // Keep the published links as a fallback for file:// and script-free readers.
  // HTTP previews serve the generated demo alongside the docs, even under a subpath.
  if (location.protocol === 'http:' || location.protocol === 'https:') {
    var hostedDemo = 'https://lingxi-fur.github.io/tokens/demo/';
    var localDemo = isZh ? '../demo/' : 'demo/';
    document.querySelectorAll('a[href^="' + hostedDemo + '"]').forEach(function (link) {
      link.href = localDemo + link.search + link.hash;
    });
    pages.forEach(function (page) {
      if (page.url.indexOf(hostedDemo) === 0) page.url = localDemo + page.url.slice(hostedDemo.length);
    });
  }

  var themeIcons = {
    dark: '<svg viewBox="0 0 16 16" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M13.2 9.8A5.5 5.5 0 0 1 6.2 2.8a5.5 5.5 0 1 0 7 7Z"/></svg>',
    light: '<svg viewBox="0 0 16 16" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="8" cy="8" r="3"/><path d="M8 1.5v1.6M8 12.9v1.6M1.5 8h1.6M12.9 8h1.6M3.4 3.4l1.1 1.1M11.5 11.5l1.1 1.1M12.6 3.4l-1.1 1.1M4.5 11.5l-1.1 1.1"/></svg>',
    auto: '<svg viewBox="0 0 16 16" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.5" aria-hidden="true"><circle cx="8" cy="8" r="5.5"/><path d="M8 2.5v11A5.5 5.5 0 0 1 8 2.5Z" fill="currentColor" stroke="none"/></svg>',
    search: '<svg viewBox="0 0 16 16" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="7" cy="7" r="4.5"/><path d="M10.5 10.5 14 14"/></svg>',
    menu: '<svg viewBox="0 0 16 16" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" aria-hidden="true"><path d="M2.5 4.5h11M2.5 8h11M2.5 11.5h11"/></svg>'
  };

  document.querySelectorAll('[data-search-trigger]').forEach(function (button) {
    if (button.firstChild && button.firstChild.nodeType === 3) {
      var temp = document.createElement('div');
      temp.innerHTML = themeIcons.search;
      if (temp.firstChild) button.replaceChild(temp.firstChild, button.firstChild);
    }
  });
  var mobileIconBtn = document.querySelector('[data-mobile-trigger]');
  if (mobileIconBtn) mobileIconBtn.innerHTML = themeIcons.menu;

  var root = document.documentElement;
  var basePrefix = location.pathname.indexOf('/docs/') >= 0 ? '' : '';

  function normalizeTheme(theme) {
    return theme === 'light' || theme === 'dark' || theme === 'auto' ? theme : 'auto';
  }

  function setTheme(theme) {
    var mode = normalizeTheme(theme);
    if (mode === 'light' || mode === 'dark') root.setAttribute('data-theme', mode);
    else root.removeAttribute('data-theme');
    try { localStorage.setItem('tokens-docs-theme', mode); } catch (e) {}
    document.querySelectorAll('[data-theme-choice]').forEach(function (button) {
      var active = button.getAttribute('data-theme-choice') === mode;
      button.classList.toggle('active', active);
      button.setAttribute('aria-pressed', String(active));
    });
    var trigger = document.querySelector('[data-theme-trigger]');
    if (trigger) {
      trigger.innerHTML = themeIcons[mode];
      trigger.setAttribute('aria-label', (isZh ? '当前主题：' : 'Current theme: ') + labels.theme[mode]);
    }
  }

  function currentTheme() {
    try { return normalizeTheme(localStorage.getItem('tokens-docs-theme') || 'auto'); } catch (e) { return 'auto'; }
  }

  setTheme(currentTheme());

  var themeTrigger = document.querySelector('[data-theme-trigger]');
  var themeMenu = document.querySelector('[data-theme-menu]');
  function closeThemeMenu() {
    if (!themeMenu) return;
    themeMenu.classList.remove('open');
    if (themeTrigger) themeTrigger.setAttribute('aria-expanded', 'false');
  }
  if (themeTrigger && themeMenu) {
    themeTrigger.setAttribute('aria-expanded', 'false');
    themeTrigger.addEventListener('click', function (event) {
      event.stopPropagation();
      var rect = themeTrigger.getBoundingClientRect();
      themeMenu.style.top = (rect.bottom + 8) + 'px';
      themeMenu.style.left = Math.max(12, Math.min(window.innerWidth - 168, rect.right - 156)) + 'px';
      var open = themeMenu.classList.toggle('open');
      themeTrigger.setAttribute('aria-expanded', String(open));
    });
    themeMenu.querySelectorAll('[data-theme-choice]').forEach(function (button) {
      button.addEventListener('click', function () {
        setTheme(button.getAttribute('data-theme-choice'));
        closeThemeMenu();
      });
    });
    document.addEventListener('click', closeThemeMenu);
  }

  var mobileButton = document.querySelector('[data-mobile-trigger]');
  var mobilePanel = document.querySelector('[data-mobile-panel]');
  if (mobileButton && mobilePanel) {
    mobileButton.addEventListener('click', function () {
      var open = mobilePanel.classList.toggle('open');
      mobileButton.setAttribute('aria-expanded', String(open));
    });
    mobilePanel.querySelectorAll('a').forEach(function (link) {
      link.addEventListener('click', function () {
        mobilePanel.classList.remove('open');
        mobileButton.setAttribute('aria-expanded', 'false');
      });
    });
  }

  /* 窄屏可折叠侧边栏 */
  var sidebar = document.querySelector('.sidebar');
  var sidebarToggle = null;
  function closeSidebar() {
    if (!sidebar) return;
    sidebar.classList.remove('open');
    if (sidebarToggle) sidebarToggle.setAttribute('aria-expanded', 'false');
  }
  if (sidebar && sidebar.querySelector('a')) {
    var contentWrap = document.createElement('div');
    contentWrap.id = 'sidebar-content';
    contentWrap.className = 'sidebar-content';
    while (sidebar.firstChild) contentWrap.appendChild(sidebar.firstChild);

    var sidebarLabel = sidebar.getAttribute('aria-label') || labels.onThisPage;
    sidebarToggle = document.createElement('button');
    sidebarToggle.type = 'button';
    sidebarToggle.className = 'sidebar-toggle';
    sidebarToggle.setAttribute('aria-expanded', 'false');
    sidebarToggle.setAttribute('aria-controls', 'sidebar-content');
    sidebarToggle.setAttribute('aria-label', sidebarLabel);
    sidebarToggle.innerHTML = '<span>' + sidebarLabel + '</span><svg class="sidebar-toggle-chevron" viewBox="0 0 16 16" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 6l4 4 4-4"/></svg>';

    sidebar.appendChild(sidebarToggle);
    sidebar.appendChild(contentWrap);
    sidebar.classList.add('is-collapsible');

    sidebarToggle.addEventListener('click', function () {
      var open = sidebar.classList.toggle('open');
      sidebarToggle.setAttribute('aria-expanded', String(open));
    });
    contentWrap.querySelectorAll('a').forEach(function (link) {
      link.addEventListener('click', closeSidebar);
    });
  }

  var quickstart = document.getElementById('quickstart');
  if (quickstart) {
    var options = quickstart.querySelector('.quick-options');
    var command = quickstart.querySelector('pre code');
    var uvPrefix = command.textContent.split(' serve ')[0];
    var clone = 'git clone https://github.com/LingXi-fur/tokens.git';
    function updateCommand() {
      var method = options.querySelector('[name=method]').value;
      var action = options.querySelector('[name=action]').value;
      var source = options.querySelector('[name=source]').value;
      var args = {serve: 'serve --open --port 0', demo: 'demo --open', doctor: 'doctor'}[action];
      if (source !== 'auto') args += ' --source ' + source;
      var prefixes = {
        uv: uvPrefix,
        unix: clone + ' &&\ncd tokens &&\n./run',
        win: [
          '& {',
          "  $ErrorActionPreference = 'Stop'",
          '  ' + clone,
          "  if ($LASTEXITCODE) { throw 'git clone failed' }",
          '  Set-Location -LiteralPath .\\tokens',
          '  python -m venv .venv',
          "  if ($LASTEXITCODE) { throw 'venv failed' }",
          '  .\\.venv\\Scripts\\python.exe -m pip install -e .',
          "  if ($LASTEXITCODE) { throw 'install failed' }",
          '  .\\.venv\\Scripts\\tokens.exe'
        ].join('\n')
      };
      command.textContent = prefixes[method] + ' ' + args + (method === 'win' ? '\n}' : '');
      quickstart.querySelector('[data-method=uv]').hidden = method !== 'uv';
      quickstart.querySelector('[data-method=git]').hidden = method === 'uv';
      quickstart.querySelectorAll('[data-action]').forEach(function (note) {
        note.hidden = note.dataset.action !== action;
      });
    }
    options.addEventListener('change', updateCommand);
    options.hidden = false;
    updateCommand();
  }

  document.querySelectorAll('pre').forEach(function (pre) {
    if (pre.querySelector('.copy-button')) return;
    var code = pre.querySelector('code');
    var original = pre.textContent;
    var button = document.createElement('button');
    button.className = 'copy-button';
    button.type = 'button';
    button.textContent = labels.copy;
    button.setAttribute('aria-label', isZh ? '复制代码' : 'Copy code');
    button.setAttribute('aria-live', 'polite');
    var reset;
    button.addEventListener('click', function () {
      var text = code ? code.textContent : original;
      function feedback(ok) {
        button.textContent = ok ? labels.copied : (isZh ? '请手动复制' : 'Copy manually');
        button.classList.toggle('copied', ok);
        clearTimeout(reset);
        reset = setTimeout(function () {
          button.textContent = labels.copy;
          button.classList.remove('copied');
        }, 1800);
      }
      function fallback() {
        var area = document.createElement('textarea');
        area.style.position = 'fixed';
        area.value = text;
        document.body.appendChild(area);
        area.select();
        var ok = false;
        try { ok = document.execCommand('copy'); } catch (e) {}
        area.remove();
        button.focus({preventScroll: true});
        if (!ok && code) {
          var range = document.createRange();
          range.selectNodeContents(code);
          var selection = window.getSelection();
          selection.removeAllRanges();
          selection.addRange(range);
        }
        feedback(ok);
      }
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(text).then(function () { feedback(true); }, fallback);
      } else {
        fallback();
      }
    });
    pre.appendChild(button);
  });

  var progress = document.querySelector('[data-progress]');
  function updateProgress() {
    if (!progress) return;
    var max = document.documentElement.scrollHeight - innerHeight;
    progress.style.width = (max > 0 ? Math.min(100, scrollY / max * 100) : 0) + '%';
  }
  addEventListener('scroll', updateProgress, { passive: true });
  addEventListener('resize', updateProgress);
  updateProgress();

  var headingLinks = [];
  document.querySelectorAll('main h2[id], main h3[id]').forEach(function (heading) {
    headingLinks.push({ id: heading.id, el: heading });
  });
  var sideLinks = Array.prototype.slice.call(document.querySelectorAll('.sidebar a[href^="#"]'));
  function updateSidebar() {
    if (!headingLinks.length || !sideLinks.length) return;
    var active = headingLinks[0].id;
    headingLinks.forEach(function (item) {
      if (item.el.getBoundingClientRect().top <= 135) active = item.id;
    });
    sideLinks.forEach(function (link) { link.classList.toggle('active', link.getAttribute('href') === '#' + active); });
  }
  addEventListener('scroll', updateSidebar, { passive: true });
  updateSidebar();

  var searchModal = document.querySelector('[data-search-modal]');
  var searchInput = document.querySelector('[data-search-input]');
  var searchResults = document.querySelector('[data-search-results]');
  var searchButtons = document.querySelectorAll('[data-search-trigger]');
  var activeIndex = 0;
  var currentResults = [];

  function renderSearch(query) {
    if (!searchResults) return;
    var q = query.trim().toLowerCase();
    currentResults = pages.filter(function (page) {
      return !q || (page.title + ' ' + page.desc + ' ' + page.keywords).toLowerCase().indexOf(q) !== -1;
    });
    activeIndex = 0;
    if (!currentResults.length) {
      searchResults.innerHTML = '<div class="search-empty">' + labels.empty + '</div>';
      return;
    }
    searchResults.innerHTML = currentResults.map(function (page, index) {
      return '<a class="search-result' + (index === 0 ? ' active' : '') + '" data-search-index="' + index + '" href="' + basePrefix + page.url + '"><b>' + page.title + '</b><span>' + page.desc + '</span></a>';
    }).join('');
  }

  function openSearch() {
    if (!searchModal || !searchInput) return;
    closeThemeMenu();
    searchModal.classList.add('open');
    searchModal.setAttribute('aria-hidden', 'false');
    renderSearch(searchInput.value);
    setTimeout(function () { searchInput.focus(); searchInput.select(); }, 20);
  }
  function closeSearch() {
    if (!searchModal) return;
    searchModal.classList.remove('open');
    searchModal.setAttribute('aria-hidden', 'true');
  }
  function setActive(index) {
    var links = searchResults ? searchResults.querySelectorAll('.search-result') : [];
    if (!links.length) return;
    activeIndex = (index + links.length) % links.length;
    links.forEach(function (link, i) { link.classList.toggle('active', i === activeIndex); });
    links[activeIndex].scrollIntoView({ block: 'nearest' });
  }

  searchButtons.forEach(function (button) { button.addEventListener('click', openSearch); });
  if (searchInput) {
    searchInput.addEventListener('input', function () { renderSearch(searchInput.value); });
    searchInput.addEventListener('keydown', function (event) {
      if (event.key === 'ArrowDown') { event.preventDefault(); setActive(activeIndex + 1); }
      else if (event.key === 'ArrowUp') { event.preventDefault(); setActive(activeIndex - 1); }
      else if (event.key === 'Enter' && currentResults[activeIndex]) { location.href = basePrefix + currentResults[activeIndex].url; }
      else if (event.key === 'Escape') closeSearch();
    });
  }
  if (searchModal) searchModal.addEventListener('click', function (event) { if (event.target === searchModal) closeSearch(); });
  document.addEventListener('keydown', function (event) {
    if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k') { event.preventDefault(); searchModal && searchModal.classList.contains('open') ? closeSearch() : openSearch(); }
    else if (event.key === 'Escape') {
      closeSearch();
      closeThemeMenu();
      closeSidebar();
      if (mobilePanel) mobilePanel.classList.remove('open');
      if (mobileButton) mobileButton.setAttribute('aria-expanded', 'false');
    }
  });

  function syntheticSeries(seed) {
    var variants = [
      [31, 44, 37, 58, 49, 72, 66, 82, 64, 91, 75, 87],
      [22, 35, 48, 39, 62, 55, 77, 69, 84, 73, 92, 80],
      [41, 29, 52, 67, 46, 78, 59, 88, 71, 83, 96, 86]
    ];
    return variants[seed % variants.length];
  }

  document.querySelectorAll('[data-demo]').forEach(function (demo, demoIndex) {
    var seed = demoIndex;
    var totalEl = demo.querySelector('[data-demo-total]');
    var callsEl = demo.querySelector('[data-demo-calls]');
    var bars = demo.querySelectorAll('[data-demo-bar]');
    var refresh = demo.querySelector('[data-demo-refresh]');
    function draw() {
      var values = syntheticSeries(seed++);
      var total = values.reduce(function (sum, value) { return sum + value; }, 0) * 12800;
      var peak = Math.max.apply(null, values);
      var peakIndex = values.indexOf(peak);
      if (totalEl) totalEl.textContent = (total / 1000000).toFixed(2) + 'M';
      if (callsEl) callsEl.textContent = String(830 + (seed % 3) * 47);
      bars.forEach(function (bar, index) {
        var val = values[index % values.length];
        bar.style.setProperty('--h', val + '%');
        bar.classList.toggle('is-peak', (index % values.length) === peakIndex);
        bar.title = labels.synthetic + (val * 12800).toLocaleString(labels.locale) + ' token';
      });
    }
    if (refresh) refresh.addEventListener('click', draw);
    draw();
  });
})();
