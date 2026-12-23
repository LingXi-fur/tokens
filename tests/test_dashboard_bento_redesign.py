"""Tests for Dashboard Formal Redesign Phase 1 (Direction A Bento main view, #107)."""
from tests import _hermetic  # noqa: F401

import tempfile
import unittest
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

from tokens_cli import dashboard_wire, report_dashboard

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None


def _build_bento_test_html(language="zh"):
    today = date(2026, 12, 15)
    tz = timezone(timedelta(hours=8))
    first_day = today - timedelta(days=20)
    specs = [
        ("claude", "claude-opus-5.5", 120000),
        ("antigravity", "gemini-4-neon", 90000),
        ("gemini", "gemini-4-hydrogen", 70000),
        ("opencode", "kimi-k3", 60000),
        ("codex", "gpt-6.2-sol", 50000),
    ]
    records = []
    for offset in range(21):
        d = first_day + timedelta(days=offset)
        for idx, (src, mdl, base) in enumerate(specs):
            # Codex inactive for the last 10 days (tests 7d inactive folding)
            if src == "codex" and offset >= 11:
                continue
            out = base // 5
            cr = base // 2
            no_cw = mdl.startswith("gemini-")
            cw = 0 if no_cw else base // 12
            th = base // 20 if no_cw else 0
            inp = base - out - cr - cw - th
            ts = datetime.combine(d, time(10 + idx, 15), tzinfo=tz)
            records.append(
                {
                    "source": src,
                    "ts": ts.isoformat(),
                    "date": d.isoformat(),
                    "model": mdl,
                    "input": inp,
                    "output": out,
                    "cache_read": cr,
                    "cache_write": cw,
                    "thoughts": th,
                    "total": inp + out + cr + cw + th,
                    "billing": {
                        "v": 1,
                        "uncertain": False,
                        "parts": [inp, out, cr, cw, th],
                    },
                    "session": f"sess-{idx + 1}",
                    "cwd": f"/proj/{src}",
                }
            )

    payload = report_dashboard.build_payload(
        records,
        since=first_day.isoformat(),
        until=today.isoformat(),
        sources=["claude", "antigravity", "gemini", "opencode", "codex"],
        generated_at=datetime.combine(today, time(12, 0), tzinfo=tz),
        session_titles={},
        include_quota=False,
    )
    payload["quota"] = {
        "generated_at": "2026-12-15T12:00:00+08:00",
        "timezone": "Asia/Shanghai",
        "codex": [],
        "claude": None,
        "entries": [
            {
                "source": "claude",
                "group": None,
                "window": "5h",
                "window_minutes": 300,
                "used_percent": 82.0,
                "resets_at": "2026-12-15T14:00:00+08:00",
                "signal": "estimate",
                "status": "current",
                "observed_at": "2026-12-15T11:54:00+08:00",
                "reason": "limit_hits",
            },
            {
                "source": "claude",
                "group": None,
                "window": "week",
                "window_minutes": 10080,
                "used_percent": 61.0,
                "resets_at": "2026-12-18T00:00:00+08:00",
                "signal": "estimate",
                "status": "current",
                "observed_at": "2026-12-15T11:54:00+08:00",
                "reason": "limit_hits",
            },
            {
                "source": "antigravity",
                "group": None,
                "window": "5h",
                "window_minutes": 300,
                "used_percent": 38.0,
                "resets_at": "2026-12-15T15:00:00+08:00",
                "signal": "official",
                "status": "current",
                "observed_at": "2026-12-15T11:58:00+08:00",
                "reason": None,
            },
            {
                "source": "antigravity",
                "group": None,
                "window": "week",
                "window_minutes": 10080,
                "used_percent": 49.0,
                "resets_at": "2026-12-20T00:00:00+08:00",
                "signal": "official",
                "status": "current",
                "observed_at": "2026-12-15T11:58:00+08:00",
                "reason": None,
            },
            {
                "source": "gemini",
                "group": None,
                "window": "5h",
                "window_minutes": 300,
                "used_percent": 24.0,
                "resets_at": "2026-12-13T23:20:00+08:00",
                "signal": "official",
                "status": "expired",
                "observed_at": "2026-12-13T18:20:00+08:00",
                "reason": "window_reset",
            },
            {
                "source": "opencode",
                "group": None,
                "window": None,
                "window_minutes": None,
                "used_percent": None,
                "resets_at": None,
                "signal": "none",
                "status": "unavailable",
                "observed_at": None,
                "reason": "provider_dependent_no_local_quota",
            },
            {
                "source": "codex",
                "group": "plus",
                "window": "5h",
                "window_minutes": 300,
                "used_percent": 12.0,
                "resets_at": "2026-11-30T23:00:00+08:00",
                "signal": "official",
                "status": "expired",
                "observed_at": "2026-11-30T21:05:00+08:00",
                "reason": "window_reset",
            },
        ],
    }
    wire = dashboard_wire.encode_payload(payload)
    return report_dashboard.render_dashboard(wire, demo=True, language=language)


@unittest.skipIf(sync_playwright is None, "playwright not installed")
class DashboardBentoRedesignTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.html_path = Path(cls._tmp.name) / "bento_test.html"
        cls.html_path.write_text(_build_bento_test_html("zh"), encoding="utf-8")
        cls._pw = sync_playwright().start()
        cls.browser = cls._pw.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls._pw.stop()
        cls._tmp.cleanup()

    def _open_page(self, width=1440, height=900):
        ctx = self.browser.new_context(viewport={"width": width, "height": height})
        page = ctx.new_page()
        external_reqs = []
        errors = []
        page.on(
            "request",
            lambda r: external_reqs.append(r.url)
            if not (r.url.startswith("file://") or r.url.startswith("data:"))
            else None,
        )
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(self.html_path.as_uri(), wait_until="load")
        page.wait_for_timeout(120)
        return ctx, page, external_reqs, errors

    def test_first_screen_bento_theme_topbar_and_lazy_deep_analysis(self):
        ctx, page, external_reqs, errors = self._open_page(1440, 900)
        try:
            self.assertEqual(external_reqs, [])
            self.assertEqual(errors, [])

            info = page.evaluate(
                """() => {
                    const body = document.body;
                    const gs = sel => getComputedStyle(document.querySelector(sel));
                    return {
                        bentoVisible: !document.getElementById('bento-view').hidden,
                        deepHidden: document.getElementById('deep-analysis-view').hidden,
                        topbarControls: document.querySelectorAll('.topbar-controls > *').length,
                        themeInit: document.documentElement.dataset.theme || 'dark',
                        bgPage: gs('body').backgroundColor,
                        bgCard: gs('.bento-hero-card').backgroundColor,
                        fontFamily: gs('body').fontFamily,
                        badgesRendered: !!(window.lazyState && window.lazyState.badges && window.lazyState.badges.rendered),
                        costRendered: !!(window.lazyState && window.lazyState.cost && window.lazyState.cost.rendered),
                        overflow: document.documentElement.scrollWidth > window.innerWidth,
                    };
                }"""
            )
            self.assertTrue(info["bentoVisible"])
            self.assertTrue(info["deepHidden"])
            self.assertEqual(info["topbarControls"], 3)
            self.assertEqual(info["bgPage"], "rgb(0, 0, 0)")
            self.assertEqual(info["bgCard"], "rgb(28, 28, 30)")
            self.assertNotIn("monospace", info["fontFamily"].lower())
            self.assertFalse(info["badgesRendered"])
            self.assertFalse(info["costRendered"])
            self.assertFalse(info["overflow"])

            # 3-state theme cycle: dark -> light -> auto
            page.click("#theme-btn")
            light_info = page.evaluate(
                """() => ({
                    saved: localStorage.getItem('tk-theme'),
                    bgPage: getComputedStyle(document.body).backgroundColor,
                    bgCard: getComputedStyle(document.querySelector('.bento-hero-card')).backgroundColor,
                })"""
            )
            self.assertEqual(light_info["saved"], "light")
            self.assertEqual(light_info["bgPage"], "rgb(232, 232, 237)")
            self.assertEqual(light_info["bgCard"], "rgb(246, 246, 248)")
            self.assertNotEqual(light_info["bgCard"], "rgb(255, 255, 255)")

            page.click("#theme-btn")
            self.assertEqual(
                page.evaluate("() => localStorage.getItem('tk-theme')"), "auto"
            )
            page.click("#theme-btn")
            self.assertEqual(
                page.evaluate("() => localStorage.getItem('tk-theme')"), "dark"
            )
        finally:
            ctx.close()

    def test_storage_bar_filter_quota_four_states_and_model_expand(self):
        ctx, page, _, errors = self._open_page(1440, 900)
        try:
            self.assertEqual(errors, [])

            # Quota 4 states directly from DATA.quota.entries + inactive Codex folded
            quota_info = page.evaluate(
                """() => {
                    const tiles = [...document.querySelectorAll('#bento-ring-grid .ring-tile')];
                    const states = tiles.map(t => ({
                        tool: t.dataset.quotaTool,
                        state: t.dataset.quotaState,
                        cls: t.className,
                        hasDashed: !!t.querySelector('.ring-arc.is-estimated'),
                        hasStale: !!t.querySelector('.ring-arc.is-stale'),
                        hasArc: !!t.querySelector('.ring-arc'),
                        text: (t.textContent || '').trim(),
                    }));
                    const inactiveBtn = document.getElementById('bento-toggle-inactive-btn');
                    return {
                        count: tiles.length,
                        states,
                        inactiveHidden: inactiveBtn ? inactiveBtn.hidden : true,
                        inactiveText: inactiveBtn ? inactiveBtn.textContent : '',
                    };
                }"""
            )
            self.assertEqual(quota_info["count"], 4)
            by_tool = {s["tool"]: s for s in quota_info["states"]}
            self.assertEqual(by_tool["claude"]["state"], "estimated")
            self.assertTrue(by_tool["claude"]["hasDashed"])
            self.assertIn("估", by_tool["claude"]["text"])
            self.assertEqual(by_tool["antigravity"]["state"], "official")
            self.assertTrue(by_tool["antigravity"]["hasArc"])
            self.assertFalse(by_tool["antigravity"]["hasDashed"])
            self.assertFalse(by_tool["antigravity"]["hasStale"])
            self.assertEqual(by_tool["gemini"]["state"], "stale")
            self.assertTrue(by_tool["gemini"]["hasStale"])
            self.assertEqual(by_tool["opencode"]["state"], "no_signal")
            self.assertFalse(by_tool["opencode"]["hasArc"])
            self.assertIn("无百分比信号", by_tool["opencode"]["text"])
            self.assertFalse(quota_info["inactiveHidden"])
            self.assertIn("Codex", quota_info["inactiveText"])

            # Expand inactive Codex
            page.click("#bento-toggle-inactive-btn")
            self.assertEqual(
                page.locator("#bento-ring-grid .ring-tile").count(), 5
            )
            page.click("#bento-toggle-inactive-btn")
            self.assertEqual(
                page.locator("#bento-ring-grid .ring-tile").count(), 4
            )

            # Storage bar segment click filters hero & model rows; click again clears
            hero_all = page.locator("#bento-hero-value .reel-root").get_attribute("aria-label")
            models_all = page.locator("#bento-model-rows .model-trigger").count()
            page.locator("#bento-storage-bar .storage-seg").first.click()
            hero_filtered = page.locator("#bento-hero-value .reel-root").get_attribute("aria-label")
            models_filtered = page.locator("#bento-model-rows .model-trigger").count()
            self.assertNotEqual(hero_filtered, hero_all)
            self.assertLess(models_filtered, models_all)

            page.locator("#bento-storage-bar .storage-seg").first.click()
            self.assertEqual(
                page.locator("#bento-hero-value .reel-root").get_attribute("aria-label"), hero_all
            )
            self.assertEqual(
                page.locator("#bento-model-rows .model-trigger").count(),
                models_all,
            )

            # Model row inline expansion
            first_trigger = page.locator("#bento-model-rows .model-trigger").first
            self.assertEqual(first_trigger.get_attribute("aria-expanded"), "false")
            first_trigger.click()
            self.assertEqual(first_trigger.get_attribute("aria-expanded"), "true")
            first_detail = page.locator("#bento-model-rows .model-detail").first
            self.assertTrue(first_detail.is_visible())
        finally:
            ctx.close()

    def test_day_peak_ties_metric_switch_reset_and_single_day(self):
        ctx, page, requests, errors = self._open_page(390, 844)
        try:
            page.evaluate("window.__BENTO__.setRange('7d')")
            page.click('#bento-metric-seg [data-metric="tokens"]')
            # This fixture has equal token totals on all seven displayed days.
            peak = page.locator("#day-peak")
            self.assertIn("12-09", peak.inner_text())
            self.assertIn("Token", page.inner_text("#day-mean"))
            peak.press("Enter")
            self.assertEqual(page.evaluate("__BENTO__.state.lockedIdx"), 0)
            self.assertIn("0%", page.inner_text("#day-delta"))
            self.assertIn("0%", page.inner_text("#bento-chart-live"))
            page.click('#bento-metric-seg [data-metric="cost"]')
            self.assertEqual(page.evaluate("__BENTO__.state.lockedIdx"), 0)
            page.keyboard.press("Escape")
            self.assertIsNone(page.evaluate("__BENTO__.state.lockedIdx"))
            self.assertFalse(page.inner_text("#day-delta"))
            peak.click()
            peak.click()
            self.assertIsNone(page.evaluate("__BENTO__.state.lockedIdx"))
            page.evaluate("window.__BENTO__.setRange('today')")
            self.assertTrue(peak.is_hidden())
            self.assertEqual(requests, [])
            self.assertEqual(errors, [])
        finally:
            ctx.close()

    def test_selected_day_links_contributions_and_kpis(self):
        ctx, page, requests, errors = self._open_page()
        try:
            page.click('#bento-metric-seg [data-metric="tokens"]')
            total = page.inner_text("#bento-kpi-tokens")
            before = page.inner_text("#bento-tool-title")
            page.click("#day-peak")
            self.assertIn("12-09", page.inner_text("#bento-tool-title"))
            self.assertIn("Claude", page.inner_text("#day-leader-name"))
            self.assertIn("35%", page.inner_text("#day-leader-name"))
            self.assertIn("35%", page.inner_text("#bento-chart-live"))
            self.assertNotEqual(page.inner_text("#bento-kpi-tokens"), total)
            self.assertEqual(page.inner_text("#bento-kpi-today"), "2026-12-09")
            page.locator("#bento-chart-stage").press("ArrowRight")
            self.assertIn("12-10", page.inner_text("#bento-tool-title"))
            page.locator("#bento-chart-stage").press("Escape")
            self.assertEqual(page.inner_text("#bento-tool-title"), before)
            self.assertEqual(page.inner_text("#bento-kpi-tokens"), total)
            self.assertTrue(page.locator("#day-leader").is_hidden())
            page.locator(".tool-row").first.click()
            page.click("#day-peak")
            self.assertTrue(page.locator("#day-leader").is_hidden())
            self.assertEqual(requests, [])
            self.assertEqual(errors, [])
        finally:
            ctx.close()

    def test_mobile_390_order_touch_targets_and_no_overflow(self):
        ctx, page, _, errors = self._open_page(390, 844)
        try:
            self.assertEqual(errors, [])
            m = page.evaluate(
                """() => {
                    const y = sel => Math.round(document.querySelector(sel).getBoundingClientRect().top + window.scrollY);
                    const h = sel => Math.round(document.querySelector(sel).getBoundingClientRect().height);
                    return {
                        overflow: document.documentElement.scrollWidth > window.innerWidth,
                        order: [
                            y('.hero-summary-pane'),
                            y('#bento-section-quota'),
                            y('.hero-chart-pane'),
                            y('.bento-tools-card'),
                            y('#bento-section-models'),
                        ],
                        heights: {
                            seg: h('#bento-range-seg'),
                            theme: h('#theme-btn'),
                            mods: h('#mods-btn'),
                            tool: h('.tool-row'),
                            model: h('.model-trigger'),
                            deep: h('#open-deep-analysis-btn'),
                        },
                    };
                }"""
            )
            self.assertFalse(m["overflow"])
            self.assertEqual(m["order"], sorted(m["order"]))
            for name, val in m["heights"].items():
                self.assertGreaterEqual(val, 44, f"{name} touch height {val} < 44")

            # #77 #5: Opening Settings popover on 390px must stay fully inside viewport
            page.click("#mods-btn")
            pop_rect = page.evaluate(
                """() => {
                    const r = document.getElementById('mods-pop').getBoundingClientRect();
                    return {
                        top: Math.round(r.top),
                        bottom: Math.round(r.bottom),
                        left: Math.round(r.left),
                        right: Math.round(r.right),
                        innerWidth: window.innerWidth,
                        innerHeight: window.innerHeight,
                        overflow: document.documentElement.scrollWidth > window.innerWidth,
                    };
                }"""
            )
            self.assertGreaterEqual(pop_rect["top"], 0)
            self.assertLessEqual(pop_rect["bottom"], pop_rect["innerHeight"])
            self.assertGreaterEqual(pop_rect["left"], 0)
            self.assertLessEqual(pop_rect["right"], pop_rect["innerWidth"])
            self.assertFalse(pop_rect["overflow"])
        finally:
            ctx.close()

    def test_a11y_77_keyboard_scrub_esc_popover_and_deep_analysis(self):
        ctx, page, _, errors = self._open_page(1440, 900)
        try:
            self.assertEqual(errors, [])

            # Escape closes #mods-pop and restores focus to #mods-btn
            page.click("#mods-btn")
            self.assertTrue(
                page.evaluate("() => document.getElementById('mods-pop').classList.contains('open')")
            )
            page.keyboard.press("Escape")
            closed_ok = page.evaluate(
                """() => !document.getElementById('mods-pop').classList.contains('open') && document.activeElement && document.activeElement.id === 'mods-btn'"""
            )
            self.assertTrue(closed_ok)

            # Keyboard ArrowRight starts at index 0, End/Home jump to bounds, Escape resets;
            # DigitReel aria-label stays synced even on same-shape value changes
            sr_rows = page.locator("#bento-trend-a11y-tbody tr").count()
            self.assertEqual(sr_rows, 7)
            hero_before = page.locator("#bento-hero-value .reel-root").get_attribute("aria-label")
            page.locator("#bento-chart-stage").focus()
            page.keyboard.press("ArrowRight")
            scrub_first = page.evaluate(
                """() => ({
                    hidden: document.getElementById('bento-scrub-chip').hidden,
                    lockedIdx: window.__BENTO__.state.lockedIdx,
                    aria: document.querySelector('#bento-hero-value .reel-root')?.getAttribute('aria-label'),
                    ttVal: document.getElementById('bento-tt-val')?.textContent?.trim(),
                })"""
            )
            self.assertFalse(scrub_first["hidden"])
            self.assertEqual(scrub_first["lockedIdx"], 0)
            self.assertEqual(scrub_first["aria"], scrub_first["ttVal"])

            page.keyboard.press("End")
            self.assertEqual(
                page.evaluate("() => window.__BENTO__.state.lockedIdx"), sr_rows - 1
            )
            page.keyboard.press("Home")
            self.assertEqual(
                page.evaluate("() => window.__BENTO__.state.lockedIdx"), 0
            )
            page.keyboard.press("Escape")
            self.assertTrue(page.evaluate("() => document.getElementById('bento-scrub-chip').hidden"))
            self.assertEqual(
                page.locator("#bento-hero-value .reel-root").get_attribute("aria-label"),
                hero_before,
            )

            # Enter Deep Analysis and verify ALL h2 > button.dig-toggle (#77 #6),
            # including i18n-keyed #section-daily-models and dynamically titled #section-delta
            page.click("#open-deep-analysis-btn")
            deep_state = page.evaluate(
                """() => {
                    const h2s = [...document.querySelectorAll('.dig-h2')];
                    return {
                        bentoHidden: document.getElementById('bento-view').hidden,
                        deepVisible: !document.getElementById('deep-analysis-view').hidden,
                        digBtnInsideH2: !!document.querySelector('#section-trend h2 > button.dig-toggle'),
                        digCount: h2s.length,
                        missingToggleIds: h2s
                            .filter(h => !h.querySelector(':scope > button.dig-toggle[aria-expanded]'))
                            .map(h => h.closest('section')?.id || ''),
                        anyH2RoleButton: h2s.some(h => h.getAttribute('role') === 'button'),
                    };
                }"""
            )
            self.assertTrue(deep_state["bentoHidden"])
            self.assertTrue(deep_state["deepVisible"])
            self.assertTrue(deep_state["digBtnInsideH2"])
            self.assertGreaterEqual(deep_state["digCount"], 10)
            self.assertEqual(deep_state["missingToggleIds"], [])
            self.assertFalse(deep_state["anyH2RoleButton"])

            page.click("#close-deep-analysis-btn")
            self.assertFalse(
                page.evaluate("() => document.getElementById('bento-view').hidden")
            )
        finally:
            ctx.close()

    def test_range_selector_switches_between_7d_30d_all_and_today(self):
        ctx, page, _, errors = self._open_page(1440, 900)
        try:
            self.assertEqual(errors, [])
            expected_titles = [
                ("7d", "近 7 天估算花费"),
                ("30d", "近 30 天估算花费"),
                ("all", "全部估算花费"),
                ("today", "今日估算花费"),
                ("7d", "近 7 天估算花费"),
                ("30d", "近 30 天估算花费"),
            ]
            for rng, expected_title in expected_titles:
                page.click(f'#bento-range-seg button[data-range="{rng}"]')
                info = page.evaluate(
                    """() => ({
                        bentoRange: window.__BENTO__.state.range,
                        title: document.getElementById('bento-hero-title').textContent,
                        pressed: document.querySelector('#bento-range-seg button[aria-pressed="true"]').dataset.range,
                    })"""
                )
                self.assertEqual(info["bentoRange"], rng)
                self.assertEqual(info["title"], expected_title)
                self.assertEqual(info["pressed"], rng)
        finally:
            ctx.close()

    def test_hiding_filtered_tool_clears_stale_filter(self):
        ctx, page, _, errors = self._open_page(1440, 900)
        try:
            self.assertEqual(errors, [])
            page.locator('#bento-storage-bar .storage-seg[data-tool="claude"]').click()
            self.assertEqual(
                page.evaluate("() => window.__BENTO__.state.toolFilter"), "claude"
            )
            page.click("#mods-btn")
            page.locator('#sources-list label:has(input[data-source="claude"])').click()
            after = page.evaluate(
                """() => ({
                    filter: window.__BENTO__.state.toolFilter,
                    bannerHidden: document.getElementById('bento-filter-banner').hidden,
                    models: document.querySelectorAll('#bento-model-rows .model-trigger').length,
                })"""
            )
            self.assertIsNone(after["filter"])
            self.assertTrue(after["bannerHidden"])
            self.assertGreater(after["models"], 0)
        finally:
            ctx.close()

    def test_week_only_quota_entry_does_not_duplicate_inner_ring(self):
        ctx, page, _, errors = self._open_page(1440, 900)
        try:
            self.assertEqual(errors, [])
            info = page.evaluate(
                """() => {
                    DATA.quota.entries = DATA.quota.entries.filter(e => e.source !== 'antigravity');
                    DATA.quota.entries.push({
                        source: 'antigravity',
                        group: null,
                        window: 'week',
                        window_minutes: 10080,
                        used_percent: 42.0,
                        resets_at: '2026-12-20T00:00:00+08:00',
                        signal: 'official',
                        status: 'current',
                        observed_at: '2026-12-15T11:58:00+08:00',
                        reason: null,
                    });
                    window.__BENTO__.render(true);
                    const tile = document.querySelector('#bento-ring-grid .ring-tile[data-quota-tool="antigravity"]');
                    return {
                        state: tile?.dataset.quotaState,
                        arcs: tile ? tile.querySelectorAll('.ring-arc').length : 0,
                        metrics: tile?.querySelector('.ring-metrics')?.textContent?.trim(),
                    };
                }"""
            )
            self.assertEqual(info["state"], "official")
            self.assertEqual(info["arcs"], 1)
            self.assertNotIn("5h", info["metrics"])
            self.assertIn("42%", info["metrics"])
        finally:
            ctx.close()


if __name__ == "__main__":
    unittest.main()
