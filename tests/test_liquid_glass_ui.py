"""Tests for #150/#151 v0.6.0 Apple Liquid Glass UI (Dock, ⌘K Palette, Rolling KPI, 3-Skin Share Card, Phase 2 Rings/Specular/Dimming)."""
from __future__ import annotations

from tests import _hermetic  # noqa: F401

from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
import tempfile
import unittest

from tokens_cli import dashboard_wire, report_dashboard

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None


def _build_fixture_html(*, language: str = "en", include_quota: bool = False) -> str:
    today = date(2026, 12, 15)
    tz = timezone(timedelta(hours=8))
    first_day = today - timedelta(days=34)
    specs = [
        ("claude", "claude-opus-4.5", 140000),
        ("gemini", "gemini-2.5-pro", 95000),
        ("codex", "gpt-5", 65000),
    ]
    records = []
    for offset in range(35):
        d = first_day + timedelta(days=offset)
        for idx, (src, mdl, base) in enumerate(specs):
            out = base // 5
            cr = base // 2
            no_cw = mdl.startswith("gemini-")
            cw = 0 if no_cw else base // 12
            th = base // 20 if no_cw else 0
            inp = base - out - cr - cw - th
            ts = datetime.combine(d, time(9 + idx, 30), tzinfo=tz)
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
                    "session": f"lg-sess-{offset}-{idx}",
                    "cwd": f"/srv/synthetic/proj-{idx}",
                }
            )
    payload = report_dashboard.build_payload(
        records,
        since=first_day.isoformat(),
        until=today.isoformat(),
        sources=["claude", "gemini", "codex"],
        generated_at=datetime.combine(today, time(12, 0), tzinfo=tz),
        session_titles={},
        include_quota=False,
    )
    if include_quota:
        payload["quota"] = {
            "entries": [
                {
                    "source": "claude",
                    "window": "5h",
                    "window_minutes": 300,
                    "used_percent": 42,
                    "status": "ok",
                    "signal": "official",
                    "observed_at": datetime.combine(today, time(11, 55), tzinfo=tz).isoformat(),
                }
            ]
        }
    wire = dashboard_wire.encode_payload(payload)
    return report_dashboard.render_dashboard(wire, demo=False, language=language)


@unittest.skipIf(sync_playwright is None, "playwright is not installed")
class LiquidGlassUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        tmp_path = Path(cls._tmp.name)
        cls.html_en = tmp_path / "lg_en.html"
        cls.html_zh = tmp_path / "lg_zh.html"
        cls.html_quota = tmp_path / "lg_quota.html"
        cls.html_en.write_text(_build_fixture_html(language="en", include_quota=False), encoding="utf-8")
        cls.html_zh.write_text(_build_fixture_html(language="zh", include_quota=False), encoding="utf-8")
        cls.html_quota.write_text(_build_fixture_html(language="en", include_quota=True), encoding="utf-8")
        cls._pw = sync_playwright().start()
        cls.browser = cls._pw.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls._pw.stop()
        cls._tmp.cleanup()

    def _open(self, path: Path, viewport=(1440, 900), reduced_motion="no-preference"):
        ctx = self.browser.new_context(
            viewport={"width": viewport[0], "height": viewport[1]},
            reduced_motion=reduced_motion,
        )
        page = ctx.new_page()
        page_errors = []
        console_errors = []
        page.on("pageerror", lambda err: page_errors.append(str(err)))
        page.on(
            "console",
            lambda msg: console_errors.append(msg.text) if msg.type == "error" else None,
        )
        page.goto(path.as_uri(), wait_until="load")
        page.wait_for_selector("#bento-hero-value", state="visible")
        return ctx, page, page_errors, console_errors

    def test_cmdk_keyboard_filter_execute_and_restore_focus(self):
        for lang_path, range_query, theme_query in (
            (self.html_en, "30 days", "Theme: Light"),
            (self.html_zh, "30 天", "柔和浅色"),
        ):
            with self.subTest(path=lang_path.name):
                ctx, page, page_errors, console_errors = self._open(lang_path, viewport=(1440, 900))
                try:
                    # Open via header button and verify focus restoration on Esc
                    page.click("#bento-cmdk-btn")
                    page.wait_for_selector("#tk-cmdk-modal.open")
                    self.assertEqual(page.get_attribute("#tk-cmdk-modal", "aria-hidden"), "false")
                    page.keyboard.press("Escape")
                    page.wait_for_function("() => !document.getElementById('tk-cmdk-modal').classList.contains('open')")
                    self.assertEqual(page.evaluate("() => document.activeElement?.id"), "bento-cmdk-btn")

                    # Open via Ctrl+K, filter to 30d range, press Enter
                    page.keyboard.press("Control+k")
                    page.wait_for_selector("#tk-cmdk-modal.open")
                    page.wait_for_function("() => document.activeElement?.id === 'tk-cmdk-input'")
                    page.fill("#tk-cmdk-input", range_query)
                    self.assertGreaterEqual(page.locator("#tk-cmdk-list .tk-cmdk-item").count(), 1)
                    page.keyboard.press("Enter")
                    page.wait_for_function("() => window.__BENTO__.state.range === '30d'")

                    # Open via Meta+k, switch theme to Light
                    page.keyboard.press("Meta+k")
                    page.wait_for_selector("#tk-cmdk-modal.open")
                    page.fill("#tk-cmdk-input", theme_query)
                    page.keyboard.press("Enter")
                    page.wait_for_function("() => document.documentElement.getAttribute('data-theme') === 'light'")

                    # Jumping to a model in ⌘K opens the cost editor pre-filtered
                    page.click("#bento-cmdk-btn")
                    page.wait_for_selector("#tk-cmdk-modal.open")
                    page.fill("#tk-cmdk-input", "claude-opus-4.5")
                    page.keyboard.press("Enter")
                    page.wait_for_selector("#cost-modal.open")
                    page.wait_for_function(
                        "() => document.getElementById('cost-editor-search')?.value === 'claude-opus-4.5'"
                    )
                    # Typing inside #cost-editor-search must NOT open ⌘K
                    page.keyboard.press("Control+k")
                    self.assertFalse(page.evaluate("() => document.getElementById('tk-cmdk-modal').classList.contains('open')"))

                    self.assertFalse(page.evaluate("() => document.documentElement.scrollWidth > window.innerWidth"))
                    self.assertEqual(page_errors, [])
                    self.assertEqual(console_errors, [])
                finally:
                    ctx.close()

    def test_floating_dock_scroll_quota_range_and_mobile_no_overflow(self):
        # Desktop without quota: dock hidden at top, visible on scroll, quota pill hidden
        ctx, page, page_errors, console_errors = self._open(self.html_en, viewport=(1440, 900))
        try:
            self.assertFalse(page.evaluate("() => document.getElementById('bento-glass-dock').classList.contains('is-visible')"))
            self.assertTrue(page.evaluate("() => document.getElementById('dock-quota-pill').hidden"))

            # Border beam must be OFF at rest and ON only during syncing
            self.assertFalse(page.evaluate("() => document.querySelector('.bento-hero-card').classList.contains('tk-border-beam')"))
            page.evaluate("() => document.getElementById('live-beacon').classList.add('syncing')")
            page.wait_for_function("() => document.querySelector('.bento-hero-card').classList.contains('tk-border-beam')")
            page.evaluate("() => document.getElementById('live-beacon').classList.remove('syncing')")
            page.wait_for_function("() => !document.querySelector('.bento-hero-card').classList.contains('tk-border-beam')")

            # Reveal dock on scroll
            page.evaluate("() => window.scrollTo(0, 260)")
            page.wait_for_function("() => document.getElementById('bento-glass-dock').classList.contains('is-visible')")
            self.assertEqual(page.get_attribute("#bento-glass-dock", "aria-hidden"), "false")

            # Range switch from floating dock
            page.click('#dock-ranges button[data-dock-range="30d"]')
            self.assertEqual(page.evaluate("() => window.__BENTO__.state.range"), "30d")
            self.assertEqual(page.get_attribute('#dock-ranges button[data-dock-range="30d"]', "aria-pressed"), "true")

            # Dock hides when entering Deep Analysis view
            page.click("#open-deep-analysis-btn")
            page.wait_for_function("() => !document.getElementById('bento-glass-dock').classList.contains('is-visible')")
            page.click("#close-deep-analysis-btn")
            page.evaluate("() => window.scrollTo(0, 0)")
            page.wait_for_function("() => !document.getElementById('bento-glass-dock').classList.contains('is-visible')")

            self.assertEqual(page_errors, [])
            self.assertEqual(console_errors, [])
        finally:
            ctx.close()

        # Desktop WITH quota: micro quota pill visible
        ctx_q, page_q, err_q, cerr_q = self._open(self.html_quota, viewport=(1440, 900))
        try:
            self.assertFalse(page_q.evaluate("() => document.getElementById('dock-quota-pill').hidden"))
            self.assertIn("42%", page_q.locator("#dock-quota-pill").inner_text())
            self.assertEqual(err_q, [])
            self.assertEqual(cerr_q, [])
        finally:
            ctx_q.close()

        # Mobile 390x844: zero horizontal overflow at top and scrolled with dock visible
        ctx_m, page_m, err_m, cerr_m = self._open(self.html_zh, viewport=(390, 844))
        try:
            self.assertFalse(page_m.evaluate("() => document.documentElement.scrollWidth > window.innerWidth"))
            page_m.evaluate("() => window.scrollTo(0, 300)")
            page_m.wait_for_function("() => document.getElementById('bento-glass-dock').classList.contains('is-visible')")
            overflow_info = page_m.evaluate(
                """() => {
                    const r = document.getElementById('bento-glass-dock').getBoundingClientRect();
                    return {
                        docOverflow: document.documentElement.scrollWidth > window.innerWidth,
                        left: r.left,
                        right: r.right,
                        innerWidth: window.innerWidth,
                    };
                }"""
            )
            self.assertFalse(overflow_info["docOverflow"])
            self.assertGreaterEqual(overflow_info["left"], 0)
            self.assertLessEqual(overflow_info["right"], overflow_info["innerWidth"])
            self.assertEqual(err_m, [])
            self.assertEqual(cerr_m, [])
        finally:
            ctx_m.close()

    def test_share_card_three_skins_distinct_png_and_tilt(self):
        ctx, page, page_errors, console_errors = self._open(self.html_en, viewport=(1440, 900))
        try:
            page.click("#bento-share-btn")
            page.wait_for_selector("#bento-share-modal.open")
            urls = {}
            for skin in ("glass", "titanium", "ink"):
                page.click(f'[data-share-skin="{skin}"]')
                info = page.evaluate(
                    """() => {
                        const c = document.getElementById('bento-share-canvas');
                        const preview = document.getElementById('bento-share-preview');
                        return {
                            w: c.width,
                            h: c.height,
                            skin: preview.getAttribute('data-skin'),
                            url: c.toDataURL('image/png'),
                            pressed: document.querySelector(`[data-share-skin="${preview.getAttribute('data-skin')}"]`)?.getAttribute('aria-pressed'),
                        };
                    }"""
                )
                self.assertEqual((info["w"], info["h"]), (2400, 1260))
                self.assertEqual(info["skin"], skin)
                self.assertEqual(info["pressed"], "true")
                self.assertTrue(info["url"].startswith("data:image/png;base64,"))
                urls[skin] = info["url"]

            self.assertEqual(len(set(urls.values())), 3, "glass/titanium/ink skins must render distinct PNGs")

            # Verify pointer 3D tilt stays bounded within ±5deg
            box = page.locator("#bento-share-tilt-stage").bounding_box()
            page.mouse.move(box["x"] + box["width"] * 0.9, box["y"] + box["height"] * 0.1)
            tilt = page.evaluate(
                """() => {
                    const p = document.getElementById('bento-share-preview');
                    return {
                        tx: parseFloat(p.style.getPropertyValue('--tilt-x')) || 0,
                        ty: parseFloat(p.style.getPropertyValue('--tilt-y')) || 0,
                    };
                }"""
            )
            self.assertGreater(abs(tilt["tx"]), 0.5)
            self.assertGreater(abs(tilt["ty"]), 0.5)
            self.assertLessEqual(abs(tilt["tx"]), 5.0)
            self.assertLessEqual(abs(tilt["ty"]), 5.0)

            page.keyboard.press("Escape")
            page.wait_for_function("() => !document.getElementById('bento-share-modal').classList.contains('open')")
            self.assertEqual(page_errors, [])
            self.assertEqual(console_errors, [])
        finally:
            ctx.close()

    def test_reduced_motion_stays_crisp_and_flat(self):
        ctx, page, page_errors, console_errors = self._open(
            self.html_en, viewport=(1440, 900), reduced_motion="reduce"
        )
        try:
            page.evaluate("() => document.getElementById('live-beacon').classList.add('syncing')")
            self.assertFalse(page.evaluate("() => document.querySelector('.bento-hero-card').classList.contains('tk-border-beam')"))

            page.click("#bento-share-btn")
            page.wait_for_selector("#bento-share-modal.open")
            box = page.locator("#bento-share-tilt-stage").bounding_box()
            page.mouse.move(box["x"] + box["width"] * 0.9, box["y"] + box["height"] * 0.1)
            self.assertEqual(
                page.evaluate("() => getComputedStyle(document.getElementById('bento-share-preview')).transform"),
                "none",
            )
            page.keyboard.press("Escape")

            page.keyboard.press("Control+k")
            page.wait_for_selector("#tk-cmdk-modal.open")
            page.keyboard.press("Escape")

            # #151: Pointer specular must stay inert under prefers-reduced-motion
            hero_box = page.locator(".bento-hero-card").bounding_box()
            page.mouse.move(hero_box["x"] + hero_box["width"] * 0.5, hero_box["y"] + 40)
            spec = page.evaluate(
                """() => {
                    const card = document.querySelector('.bento-hero-card');
                    return {
                        lit: card.classList.contains('tk-glass-lit'),
                        mx: card.style.getPropertyValue('--tk-glass-mx'),
                        my: card.style.getPropertyValue('--tk-glass-my'),
                        beforeDisplay: getComputedStyle(card, '::before').display,
                    };
                }"""
            )
            self.assertFalse(spec["lit"])
            self.assertEqual(spec["mx"], "")
            self.assertEqual(spec["my"], "")
            self.assertEqual(spec["beforeDisplay"], "none")
            self.assertEqual(page_errors, [])
            self.assertEqual(console_errors, [])
        finally:
            ctx.close()

    def test_luminous_quota_rings_preserve_states_and_single_track(self):
        ctx, page, page_errors, console_errors = self._open(self.html_quota, viewport=(1440, 900))
        try:
            page.evaluate(
                """() => {
                    DATA.quota.entries = [
                        {
                            source: 'claude',
                            window: '5h',
                            window_minutes: 300,
                            used_percent: 42,
                            status: 'current',
                            signal: 'official',
                            observed_at: '2026-12-15T11:55:00+08:00',
                        },
                        {
                            source: 'gemini',
                            window: 'week',
                            window_minutes: 10080,
                            used_percent: 86,
                            status: 'current',
                            signal: 'official',
                            observed_at: '2026-12-15T11:55:00+08:00',
                        },
                        {
                            source: 'codex',
                            window: 'week',
                            window_minutes: 10080,
                            used_percent: 37,
                            status: 'current',
                            signal: 'official',
                            observed_at: '2026-12-15T11:55:00+08:00',
                        },
                    ];
                    window.__BENTO__.render(true);
                }"""
            )
            info = page.evaluate(
                """() => {
                    const out = {};
                    document.querySelectorAll('#bento-ring-grid .ring-tile').forEach(tile => {
                        const tool = tile.dataset.quotaTool;
                        const arc = tile.querySelector('.ring-arc');
                        const sheen = tile.querySelector('.ring-arc-sheen');
                        const track = tile.querySelector('.ring-track');
                        const grad = tile.querySelector('linearGradient');
                        out[tool] = {
                            state: tile.dataset.quotaState,
                            circles: tile.querySelectorAll('svg circle').length,
                            arcCount: tile.querySelectorAll('.ring-arc').length,
                            stroke: arc?.getAttribute('stroke'),
                            tone: arc?.dataset.ringTone,
                            luminous: !!arc?.classList.contains('is-luminous'),
                            hasSheen: !!sheen,
                            hasGrad: !!grad,
                            arcFilter: arc ? getComputedStyle(arc).filter : 'none',
                            trackFilter: track ? getComputedStyle(track).filter : 'none',
                        };
                    });
                    return out;
                }"""
            )
            for tool, tone, stroke in (
                ("claude", "accent", "var(--accent)"),
                ("gemini", "warn", "var(--status-warning)"),
                ("codex", "accent", "var(--accent)"),
            ):
                t = info[tool]
                self.assertEqual(t["state"], "official")
                self.assertEqual(t["circles"], 2)
                self.assertEqual(t["arcCount"], 1)
                self.assertEqual(t["stroke"], stroke)
                self.assertEqual(t["tone"], tone)
                self.assertTrue(t["luminous"])
                self.assertTrue(t["hasSheen"])
                self.assertTrue(t["hasGrad"])
                self.assertIn("drop-shadow", t["arcFilter"])
                self.assertEqual(t["trackFilter"], "none")

            # Verify expired gray & estimated dashed rings stay calm without glow/gradient
            mixed = page.evaluate(
                """() => {
                    DATA.quota.entries = [
                        {
                            source: 'codex',
                            window: 'week',
                            window_minutes: 10080,
                            used_percent: 64,
                            status: 'expired',
                            signal: 'official',
                            observed_at: '2026-12-10T10:00:00+08:00',
                        },
                        {
                            source: 'claude',
                            window: '5h',
                            window_minutes: 300,
                            used_percent: 55,
                            status: 'current',
                            signal: 'estimate',
                            observed_at: '2026-12-15T11:55:00+08:00',
                        },
                    ];
                    window.__BENTO__.render(true);
                    const out = {};
                    document.querySelectorAll('#bento-ring-grid .ring-tile').forEach(tile => {
                        const arc = tile.querySelector('.ring-arc');
                        out[tile.dataset.quotaTool] = {
                            state: tile.dataset.quotaState,
                            isStale: !!arc?.classList.contains('is-stale'),
                            isEst: !!arc?.classList.contains('is-estimated'),
                            isLuminous: !!arc?.classList.contains('is-luminous'),
                            hasSheen: !!tile.querySelector('.ring-arc-sheen'),
                            hasGrad: !!tile.querySelector('linearGradient'),
                            arcFilter: arc ? getComputedStyle(arc).filter : 'none',
                        };
                    });
                    return out;
                }"""
            )
            self.assertEqual(mixed["codex"]["state"], "stale")
            self.assertTrue(mixed["codex"]["isStale"])
            self.assertFalse(mixed["codex"]["isLuminous"])
            self.assertFalse(mixed["codex"]["hasSheen"])
            self.assertFalse(mixed["codex"]["hasGrad"])
            self.assertEqual(mixed["codex"]["arcFilter"], "none")

            self.assertEqual(mixed["claude"]["state"], "estimated")
            self.assertTrue(mixed["claude"]["isEst"])
            self.assertFalse(mixed["claude"]["isLuminous"])
            self.assertFalse(mixed["claude"]["hasSheen"])
            self.assertFalse(mixed["claude"]["hasGrad"])
            self.assertEqual(mixed["claude"]["arcFilter"], "none")

            self.assertEqual(page_errors, [])
            self.assertEqual(console_errors, [])
        finally:
            ctx.close()

    def test_tool_focus_dimming_hover_keyboard_and_click_filter(self):
        ctx, page, page_errors, console_errors = self._open(self.html_en, viewport=(1440, 900))
        try:
            # Hovering a storage segment dims sibling segments & rows
            seg = page.locator('#bento-storage-bar .storage-seg[data-tool="claude"]')
            seg.hover()
            state = page.evaluate(
                """() => {
                    const card = document.querySelector('.bento-tools-card');
                    const dimmedSegs = [...document.querySelectorAll('#bento-storage-bar .storage-seg.is-dimmed')].map(el => el.dataset.tool);
                    const dimmedRows = [...document.querySelectorAll('#bento-storage-legend .tool-row.is-dimmed')].map(el => el.dataset.tool);
                    return { hoverTool: card.getAttribute('data-tk-glass-hover-tool'), dimmedSegs, dimmedRows };
                }"""
            )
            self.assertEqual(state["hoverTool"], "claude")
            self.assertEqual(set(state["dimmedSegs"]), {"gemini", "codex"})
            self.assertEqual(set(state["dimmedRows"]), {"gemini", "codex"})

            # Moving away clears hover dimming cleanly
            page.mouse.move(10, 10)
            cleared = page.evaluate(
                """() => ({
                    hoverTool: document.querySelector('.bento-tools-card').getAttribute('data-tk-glass-hover-tool'),
                    dimmedCount: document.querySelectorAll('.bento-tools-card .is-dimmed').length,
                })"""
            )
            self.assertIsNone(cleared["hoverTool"])
            self.assertEqual(cleared["dimmedCount"], 0)

            # Keyboard focus dims siblings and blur clears
            row = page.locator('#bento-storage-legend .tool-row[data-tool="gemini"]')
            row.focus()
            f_state = page.evaluate(
                """() => ({
                    hoverTool: document.querySelector('.bento-tools-card').getAttribute('data-tk-glass-hover-tool'),
                    dimmedRows: [...document.querySelectorAll('#bento-storage-legend .tool-row.is-dimmed')].map(el => el.dataset.tool),
                })"""
            )
            self.assertEqual(f_state["hoverTool"], "gemini")
            self.assertEqual(set(f_state["dimmedRows"]), {"claude", "codex"})

            row.blur()
            b_state = page.evaluate(
                """() => ({
                    hoverTool: document.querySelector('.bento-tools-card').getAttribute('data-tk-glass-hover-tool'),
                    dimmedCount: document.querySelectorAll('.bento-tools-card .is-dimmed').length,
                })"""
            )
            self.assertIsNone(b_state["hoverTool"])
            self.assertEqual(b_state["dimmedCount"], 0)

            # Click-to-filter still works cleanly with zero stuck .is-dimmed
            page.click('#bento-storage-legend .tool-row[data-tool="codex"]')
            page.wait_for_function("() => window.__BENTO__.state.toolFilter === 'codex'")
            post_click = page.evaluate(
                """() => ({
                    hoverTool: document.querySelector('.bento-tools-card').getAttribute('data-tk-glass-hover-tool'),
                    dimmedCount: document.querySelectorAll('.bento-tools-card .is-dimmed').length,
                    pressed: document.querySelector('#bento-storage-legend .tool-row[data-tool="codex"]').getAttribute('aria-pressed'),
                })"""
            )
            self.assertIsNone(post_click["hoverTool"])
            self.assertEqual(post_click["dimmedCount"], 0)
            self.assertEqual(post_click["pressed"], "true")

            self.assertEqual(page_errors, [])
            self.assertEqual(console_errors, [])
        finally:
            ctx.close()

    def test_pointer_specular_edge_updates_and_clears_and_mobile_no_overflow(self):
        for path in (self.html_en, self.html_zh):
            with self.subTest(path=path.name):
                ctx, page, page_errors, console_errors = self._open(path, viewport=(1440, 900))
                try:
                    box = page.locator(".bento-hero-card").bounding_box()
                    page.mouse.move(box["x"] + box["width"] * 0.65, box["y"] + 48)
                    page.wait_for_function(
                        "() => document.querySelector('.bento-hero-card').classList.contains('tk-glass-lit')"
                    )
                    spec = page.evaluate(
                        """() => {
                            const card = document.querySelector('.bento-hero-card');
                            return {
                                mx: card.style.getPropertyValue('--tk-glass-mx'),
                                my: card.style.getPropertyValue('--tk-glass-my'),
                            };
                        }"""
                    )
                    self.assertTrue(spec["mx"].endswith("px"))
                    self.assertTrue(spec["my"].endswith("px"))

                    page.mouse.move(4, 4)
                    page.wait_for_function(
                        "() => !document.querySelector('.bento-hero-card').classList.contains('tk-glass-lit')"
                    )
                    self.assertFalse(page.evaluate("() => document.documentElement.scrollWidth > window.innerWidth"))
                    self.assertEqual(page_errors, [])
                    self.assertEqual(console_errors, [])
                finally:
                    ctx.close()

                ctx_m, page_m, err_m, cerr_m = self._open(path, viewport=(390, 844))
                try:
                    self.assertFalse(page_m.evaluate("() => document.documentElement.scrollWidth > window.innerWidth"))
                    self.assertEqual(err_m, [])
                    self.assertEqual(cerr_m, [])
                finally:
                    ctx_m.close()


if __name__ == "__main__":
    unittest.main()
