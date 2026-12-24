"""Tests for #150/#151 v0.6.0 Apple Liquid Glass UI (Dock, ⌘K Palette, Rolling KPI, 3-Skin Share Card, Phase 2 Rings/Specular/Dimming)."""
from __future__ import annotations

from tests import _hermetic  # noqa: F401

from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
import tempfile
import unittest

from tokens_cli import budget_cli, config, dashboard_payload, dashboard_wire, live_snapshot, report_dashboard
from unittest import mock

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None


def _build_fixture_html(
    *,
    language: str = "en",
    include_quota: bool = False,
    budget_targets: dict | None = None,
    fully_priced: bool = False,
) -> str:
    today = date(2026, 12, 15)
    tz = timezone(timedelta(hours=8))
    first_day = today - timedelta(days=34)
    specs = (
        [
            ("claude", "claude-opus-5.5", 140000),
            ("gemini", "gemini-2.5-pro", 95000),
            ("codex", "gpt-5.6-sol", 65000),
        ]
        if fully_priced
        else [
            ("claude", "claude-opus-4.5", 140000),
            ("gemini", "gemini-2.5-pro", 95000),
            ("codex", "gpt-5", 65000),
        ]
    )
    records = []
    for offset in range(35):
        d = first_day + timedelta(days=offset)
        mult = (0.7 + ((offset * 37) % 10) * 0.14) if fully_priced else 1.0
        for idx, (src, mdl, raw_base) in enumerate(specs):
            base = int(raw_base * mult)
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
        include_budget=False,
    )
    if budget_targets is not None:
        payload["budget_targets"] = budget_targets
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

    def test_budget_targets_payload_privacy_and_live_snapshot_validation(self):
        with tempfile.TemporaryDirectory() as cache_dir:
            secret_path = str(Path(cache_dir) / "budget-v1.json")
            with mock.patch.object(config, "CACHE_DIR", cache_dir):
                # Unconfigured returns None
                empty_payload = report_dashboard.build_payload(
                    [],
                    sources=["claude"],
                    generated_at=datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc),
                    session_titles={},
                    include_quota=False,
                )
                self.assertIsNone(empty_payload["budget_targets"])

                # Save a real budget config containing timestamp and verify payload strips path & updated_at
                budget_cli.update_budget(
                    monthly_usd=100.0,
                    daily_usd=5.0,
                    warn_percent=80,
                    cache_dir=cache_dir,
                    now=datetime(2026, 12, 15, 9, 30, tzinfo=timezone.utc),
                )
                payload = report_dashboard.build_payload(
                    [],
                    sources=["claude"],
                    generated_at=datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc),
                    session_titles={},
                    include_quota=False,
                )
                self.assertEqual(
                    payload["budget_targets"],
                    {"monthly_usd": 100.0, "daily_usd": 5.0, "warn_percent": 80},
                )
                self.assertNotIn("config_path", payload["budget_targets"])
                self.assertNotIn("updated_at", payload["budget_targets"])
                html = report_dashboard.render_dashboard(
                    dashboard_wire.encode_payload(payload),
                    demo=False,
                    language="en",
                )
                self.assertNotIn(secret_path, html)
                self.assertNotIn("budget-v1.json", html)
                self.assertNotIn("2026-12-15T09:30:00Z", html)

                # Anonymized & demo payloads never expose personal budget targets
                anon_payload = report_dashboard.build_payload(
                    [],
                    sources=["claude"],
                    anonymize=True,
                    generated_at=datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc),
                    session_titles={},
                    include_quota=False,
                )
                self.assertIsNone(anon_payload["budget_targets"])
                demo_html = report_dashboard.build_dashboard_html(
                    [],
                    sources=["claude"],
                    demo=True,
                    generated_at=datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc),
                    session_titles={},
                )
                self.assertNotIn("budget-v1.json", demo_html)
                self.assertNotIn(secret_path, demo_html)

                # live_snapshot validator accepts valid targets, None, and missing key; rejects leaks/bad values
                tz_meta = {"name": "UTC", "kind": "fixed", "offset": 0.0}
                live_snapshot._validate_payload(payload, ["claude"], None, None, tz_meta)
                live_snapshot._validate_payload(empty_payload, ["claude"], None, None, tz_meta)

                # Backwards compatibility when older snapshot omits budget_targets
                legacy = dict(payload)
                legacy.pop("budget_targets")
                legacy_id_base = dict(legacy)
                legacy_id_base.pop("generated")
                legacy_id_base.pop("calendar_day")
                legacy_id_base["snapshot"] = {
                    k: v for k, v in legacy["snapshot"].items() if k != "id"
                }
                legacy["snapshot"] = {
                    **legacy_id_base["snapshot"],
                    "id": dashboard_payload._snapshot_identity(legacy_id_base),
                }
                live_snapshot._validate_payload(legacy, ["claude"], None, None, tz_meta)

                for bad_targets in (
                    {"monthly_usd": 100.0, "daily_usd": 5.0, "warn_percent": 80, "config_path": "/x"},
                    {"monthly_usd": 100.0, "daily_usd": 5.0, "warn_percent": 80, "updated_at": "2026-12-15T00:00:00Z"},
                    {"monthly_usd": None, "daily_usd": None, "warn_percent": 80},
                    {"monthly_usd": -1.0, "daily_usd": None, "warn_percent": 80},
                    {"monthly_usd": 0.0, "daily_usd": None, "warn_percent": 80},
                    {"monthly_usd": True, "daily_usd": None, "warn_percent": 80},
                    {"monthly_usd": 100.0, "daily_usd": None, "warn_percent": 0},
                    {"monthly_usd": 100.0, "daily_usd": None, "warn_percent": 101},
                    {"monthly_usd": 100.0, "daily_usd": None, "warn_percent": True},
                ):
                    with self.subTest(bad_targets=bad_targets):
                        with self.assertRaises(ValueError):
                            live_snapshot._budget_targets_shape(bad_targets)

    def test_budget_waterline_and_dock_pill_interactions_and_themes(self):
        # 1. Unconfigured budget hides both waterline and dock pill cleanly
        ctx_u, page_u, err_u, cerr_u = self._open(self.html_en, viewport=(1440, 900))
        try:
            self.assertTrue(page_u.evaluate("() => document.getElementById('bento-budget-waterline').hidden"))
            self.assertTrue(page_u.evaluate("() => document.getElementById('dock-budget-pill').hidden"))
            self.assertEqual(err_u, [])
            self.assertEqual(cerr_u, [])
        finally:
            ctx_u.close()

        # 2. Configured budget renders waterline + dock pill + tones + click navigation + light/dark + mobile
        with tempfile.TemporaryDirectory() as tmp:
            p_ok = Path(tmp) / "budget_ok.html"
            p_warn = Path(tmp) / "budget_warn.html"
            p_over = Path(tmp) / "budget_over.html"
            p_est = Path(tmp) / "budget_est.html"
            p_zh = Path(tmp) / "budget_zh.html"

            # Daily spend in fully_priced fixture peaks at ~$2.80/day (~$30/15d for Dec 2026)
            p_ok.write_text(
                _build_fixture_html(
                    language="en",
                    fully_priced=True,
                    budget_targets={"monthly_usd": 60.0, "daily_usd": 4.0, "warn_percent": 80},
                ),
                encoding="utf-8",
            )
            p_warn.write_text(
                _build_fixture_html(
                    language="en",
                    fully_priced=True,
                    budget_targets={"monthly_usd": 33.0, "daily_usd": 3.5, "warn_percent": 80},
                ),
                encoding="utf-8",
            )
            p_over.write_text(
                _build_fixture_html(
                    language="en",
                    fully_priced=True,
                    budget_targets={"monthly_usd": 20.0, "daily_usd": 2.2, "warn_percent": 80},
                ),
                encoding="utf-8",
            )
            p_est.write_text(
                _build_fixture_html(
                    language="en",
                    fully_priced=False,
                    budget_targets={"monthly_usd": 10.0, "daily_usd": 0.5, "warn_percent": 80},
                ),
                encoding="utf-8",
            )
            p_zh.write_text(
                _build_fixture_html(
                    language="zh",
                    fully_priced=True,
                    budget_targets={"monthly_usd": 60.0, "daily_usd": 4.0, "warn_percent": 80},
                ),
                encoding="utf-8",
            )

            # Check OK tone, waterline visibility, metric toggle, capped scaling, CNY hide, click nav
            ctx, page, errs, cerrs = self._open(p_ok, viewport=(1440, 900))
            try:
                wl = page.locator("#bento-budget-waterline")
                self.assertFalse(wl.evaluate("el => el.hidden"))
                self.assertIn("Daily $4", page.locator("#bento-budget-waterline-badge").inner_text())
                self.assertFalse(wl.evaluate("el => el.classList.contains('is-capped')"))
                self.assertFalse(wl.evaluate("el => el.classList.contains('is-over')"))

                pill = page.locator("#dock-budget-pill")
                self.assertFalse(pill.evaluate("el => el.hidden"))
                self.assertEqual(pill.get_attribute("data-tone"), "ok")
                self.assertTrue(pill.inner_text().startswith("Budget "))
                self.assertNotIn("~", pill.inner_text())

                # Verify light theme renders distinct readable badge & pill colors
                page.evaluate("() => applyTheme('light', true)")
                page.wait_for_function(
                    """() => getComputedStyle(document.getElementById('dock-budget-pill')).color === 'rgb(29, 126, 54)'
                        && getComputedStyle(document.getElementById('bento-budget-waterline-badge')).color === 'rgb(154, 67, 0)'"""
                )
                page.evaluate("() => applyTheme('dark', true)")
                page.wait_for_function(
                    """() => getComputedStyle(document.getElementById('dock-budget-pill')).color === 'rgb(48, 209, 88)'
                        && getComputedStyle(document.getElementById('bento-budget-waterline-badge')).color === 'rgb(255, 179, 64)'"""
                )

                # Switching to Tokens hides waterline (unit mismatch guard)
                page.evaluate("() => window.__BENTO__.setMetric('tokens')")
                self.assertTrue(wl.evaluate("el => el.hidden"))

                # Scroll down so dock is visible, click budget pill -> switches back to cost & scrolls to hero
                page.evaluate("() => window.scrollTo(0, 320)")
                page.wait_for_function("() => document.getElementById('bento-glass-dock').classList.contains('is-visible')")
                page.click("#dock-budget-pill")
                page.wait_for_function("() => window.__BENTO__.state.metric === 'cost'")
                page.wait_for_function("() => !document.getElementById('bento-budget-waterline').hidden")

                # Switching currency to CNY hides both waterline and dock budget pill honestly
                page.evaluate("() => { costPrices = Object.assign({}, costPrices, { currency: 'CNY' }); window.__BENTO__.render(true); }")
                self.assertTrue(wl.evaluate("el => el.hidden"))
                self.assertTrue(pill.evaluate("el => el.hidden"))

                # Back to USD with huge daily target (> 3x peak) triggers capped top chip
                page.evaluate(
                    """() => {
                        costPrices = Object.assign({}, costPrices, { currency: 'USD' });
                        DATA.budget_targets = { monthly_usd: 500, daily_usd: 50, warn_percent: 80 };
                        window.__BENTO__.render(true);
                    }"""
                )
                self.assertFalse(wl.evaluate("el => el.hidden"))
                self.assertTrue(wl.evaluate("el => el.classList.contains('is-capped')"))
                self.assertIn("> max", page.locator("#bento-budget-waterline-badge").inner_text())

                self.assertEqual(errs, [])
                self.assertEqual(cerrs, [])
            finally:
                ctx.close()

            # Check WARN tone & OVER tone (with coral waterline)
            for path, expected_tone, expect_over in (
                (p_warn, "warn", False),
                (p_over, "over", True),
            ):
                with self.subTest(tone=expected_tone):
                    ctx_t, page_t, e_t, ce_t = self._open(path, viewport=(1440, 900))
                    try:
                        self.assertEqual(page_t.get_attribute("#dock-budget-pill", "data-tone"), expected_tone)
                        self.assertEqual(
                            page_t.evaluate("() => document.getElementById('bento-budget-waterline').classList.contains('is-over')"),
                            expect_over,
                        )
                        self.assertEqual(e_t, [])
                        self.assertEqual(ce_t, [])
                    finally:
                        ctx_t.close()

            # Check honest '~' prefix when unpriced tokens exist
            ctx_e, page_e, e_e, ce_e = self._open(p_est, viewport=(1440, 900))
            try:
                self.assertIn("~", page_e.locator("#dock-budget-pill").inner_text())
                self.assertEqual(e_e, [])
                self.assertEqual(ce_e, [])
            finally:
                ctx_e.close()

            # Check Chinese localization & mobile 390px zero horizontal overflow
            ctx_zh, page_zh, e_zh, ce_zh = self._open(p_zh, viewport=(1440, 900))
            try:
                self.assertIn("日预算 $4", page_zh.locator("#bento-budget-waterline-badge").inner_text())
                self.assertIn("预算 ", page_zh.locator("#dock-budget-pill").inner_text())
                self.assertEqual(e_zh, [])
                self.assertEqual(ce_zh, [])
            finally:
                ctx_zh.close()

            ctx_m, page_m, e_m, ce_m = self._open(p_over, viewport=(390, 844))
            try:
                self.assertFalse(page_m.evaluate("() => document.getElementById('bento-budget-waterline').hidden"))
                self.assertFalse(page_m.evaluate("() => document.documentElement.scrollWidth > window.innerWidth"))
                page_m.evaluate("() => window.scrollTo(0, 320)")
                page_m.wait_for_function("() => document.getElementById('bento-glass-dock').classList.contains('is-visible')")
                self.assertFalse(page_m.evaluate("() => document.documentElement.scrollWidth > window.innerWidth"))
                self.assertEqual(e_m, [])
                self.assertEqual(ce_m, [])
            finally:
                ctx_m.close()

    def test_cmdk_replay_currency_and_cli_snippets(self):
        cases = (
            (
                self.html_en,
                "What would another model cost?",
                "Currency: CNY",
                "Currency: USD",
                "Active",
                "Currency switched to CNY (¥)",
                "Currency switched to USD ($)",
                (
                    ("README heatmap CLI", "tokens heatmap --weeks 20 --theme auto --output heatmap.svg", "Copied heatmap CLI"),
                    ("Liquid Glass heatmap CLI", "tokens heatmap --weeks 20 --theme glass --output heatmap-glass.svg", "Copied Liquid Glass heatmap CLI"),
                    ("SVG summary card CLI", "tokens card --theme dark --output card.svg", "Copied SVG card CLI"),
                    ("service status check CLI", "tokens service status", "Copied service status CLI"),
                ),
                "Run: tokens service status",
            ),
            (
                self.html_zh,
                "换个模型",
                "币种：CNY",
                "币种：USD",
                "当前",
                "已切换币种：CNY (¥)",
                "已切换币种：USD ($)",
                (
                    ("README 热力图命令", "tokens heatmap --weeks 20 --theme auto --output heatmap.svg", "已复制热力图命令"),
                    ("液态玻璃热力图命令", "tokens heatmap --weeks 20 --theme glass --output heatmap-glass.svg", "已复制液态玻璃热力图命令"),
                    ("SVG 摘要卡片命令", "tokens card --theme dark --output card.svg", "已复制 SVG 卡片命令"),
                    ("服务状态检查命令", "tokens service status", "已复制服务状态命令"),
                ),
                "请运行：tokens service status",
            ),
        )
        for (
            lang_path,
            replay_query,
            cny_query,
            usd_query,
            active_hint,
            cny_toast,
            usd_toast,
            snippets,
            fallback_msg,
        ) in cases:
            with self.subTest(path=lang_path.name):
                ctx, page, page_errors, console_errors = self._open(
                    lang_path, viewport=(1440, 900), reduced_motion="reduce"
                )
                try:
                    # 1. Jump to Model Replay from Bento overview when initially closed
                    self.assertFalse(page.evaluate("() => document.getElementById('bento-replay-panel').open"))
                    page.keyboard.press("Control+k")
                    page.wait_for_selector("#tk-cmdk-modal.open")
                    page.fill("#tk-cmdk-input", replay_query)
                    self.assertEqual(page.locator("#tk-cmdk-list .tk-cmdk-item").count(), 1)
                    page.keyboard.press("Enter")
                    page.wait_for_function("() => document.getElementById('bento-replay-panel').open")
                    page.wait_for_selector("#replay-model")
                    page.wait_for_function("() => document.activeElement?.id === 'replay-model'")

                    # 2. Jump to Model Replay from Deep Analysis
                    page.evaluate("() => { document.getElementById('bento-replay-panel').open = false; }")
                    page.click("#open-deep-analysis-btn")
                    page.wait_for_function("() => !document.getElementById('deep-analysis-view').hidden")
                    page.click("#bento-cmdk-btn")
                    page.wait_for_selector("#tk-cmdk-modal.open")
                    page.fill("#tk-cmdk-input", replay_query)
                    page.keyboard.press("Enter")
                    page.wait_for_function("() => document.getElementById('deep-analysis-view').hidden")
                    page.wait_for_function("() => document.getElementById('bento-replay-panel').open")
                    page.wait_for_function("() => document.activeElement?.id === 'replay-model'")

                    # 3. Quick Currency Switch lists only supported USD/CNY (no EUR/GBP/JPY)
                    # Open via header button because focus is currently inside <select id="replay-model">
                    page.click("#bento-cmdk-btn")
                    page.wait_for_selector("#tk-cmdk-modal.open")
                    page.fill("#tk-cmdk-input", "currency")
                    cur_texts = page.locator("#tk-cmdk-list .tk-cmdk-item").all_inner_texts()
                    joined = " | ".join(cur_texts)
                    self.assertIn("USD", joined)
                    self.assertIn("CNY", joined)
                    for unsupported in ("EUR", "GBP", "JPY"):
                        self.assertNotIn(unsupported, joined)

                    # Attach budget target to verify honest waterline hide/restore on CNY <-> USD
                    page.keyboard.press("Escape")
                    page.evaluate(
                        """() => {
                            DATA.budget_targets = { monthly_usd: 500, daily_usd: 5, warn_percent: 80 };
                            window.__BENTO__.render(true);
                        }"""
                    )
                    self.assertFalse(page.evaluate("() => document.getElementById('bento-budget-waterline').hidden"))

                    # Switch USD -> CNY via ⌘K
                    page.keyboard.press("Control+k")
                    page.wait_for_selector("#tk-cmdk-modal.open")
                    page.fill("#tk-cmdk-input", cny_query)
                    page.keyboard.press("Enter")
                    page.wait_for_function("() => costPrices.currency === 'CNY'")
                    self.assertIn(cny_toast, page.locator("#toast").inner_text())
                    self.assertTrue(page.evaluate("() => document.getElementById('bento-budget-waterline').hidden"))
                    self.assertEqual(page.evaluate("() => costPrices.currency"), "CNY")
                    self.assertTrue(page.evaluate("() => CostCore.moneyText(1000000n, costPrices.currency).startsWith('¥')"))

                    # Confirm CNY is marked active in ⌘K, then switch back to USD
                    page.keyboard.press("Control+k")
                    page.wait_for_selector("#tk-cmdk-modal.open")
                    page.fill("#tk-cmdk-input", cny_query)
                    self.assertIn(active_hint, page.locator("#tk-cmdk-list .tk-cmdk-item").first.inner_text())
                    page.fill("#tk-cmdk-input", usd_query)
                    page.keyboard.press("Enter")
                    page.wait_for_function("() => costPrices.currency === 'USD'")
                    self.assertIn(usd_toast, page.locator("#toast").inner_text())
                    self.assertFalse(page.evaluate("() => document.getElementById('bento-budget-waterline').hidden"))
                    self.assertIn("$", page.locator("#bento-hero-value").inner_text())

                    # Safety guard: custom manual rates route through cost editor confirm instead of wiping
                    page.evaluate(
                        """() => {
                            const key = Object.keys(DATA.cost.models || {}).length
                                ? (DATA.cost.models[0].source + '|' + DATA.cost.models[0].model)
                                : 'claude|claude-opus-4.5';
                            costPrices = {
                                v: CostCore.VERSION,
                                currency: 'USD',
                                reference: false,
                                prices: { [key]: { rates: ['10', '20', '', '', ''], note: '' } },
                            };
                        }"""
                    )
                    page.keyboard.press("Control+k")
                    page.wait_for_selector("#tk-cmdk-modal.open")
                    page.fill("#tk-cmdk-input", cny_query)
                    page.keyboard.press("Enter")
                    page.wait_for_selector("#cost-modal.open")
                    self.assertFalse(page.evaluate("() => document.getElementById('cost-currency-confirm').hidden"))
                    self.assertEqual(page.evaluate("() => costPrices.currency"), "USD")
                    page.click("#cost-cancel")
                    page.wait_for_function("() => !document.getElementById('cost-modal').classList.contains('open')")

                    # 4. Copy CLI snippets with mocked clipboard + fallback status on rejection
                    page.evaluate(
                        """() => {
                            window.__copiedTexts = [];
                            window.__clipboardShouldFail = false;
                            Object.defineProperty(navigator, 'clipboard', {
                                configurable: true,
                                value: {
                                    writeText(text) {
                                        if (window.__clipboardShouldFail) return Promise.reject(new Error('denied'));
                                        window.__copiedTexts.push(text);
                                        return Promise.resolve();
                                    },
                                },
                            });
                        }"""
                    )
                    page.keyboard.press("Control+k")
                    page.wait_for_selector("#tk-cmdk-modal.open")
                    for query, expected_cmd, expected_status in snippets:
                        page.fill("#tk-cmdk-input", query)
                        self.assertGreaterEqual(page.locator("#tk-cmdk-list .tk-cmdk-item").count(), 1)
                        page.keyboard.press("Enter")
                        page.wait_for_function(
                            "(msg) => document.getElementById('tk-cmdk-status')?.textContent === msg",
                            arg=expected_status,
                        )
                        self.assertEqual(page.evaluate("() => window.__copiedTexts.at(-1)"), expected_cmd)

                    # Rejection triggers bilingual fallback status
                    page.evaluate("() => { window.__clipboardShouldFail = true; }")
                    page.fill("#tk-cmdk-input", snippets[-1][0])
                    page.keyboard.press("Enter")
                    page.wait_for_function(
                        "(msg) => document.getElementById('tk-cmdk-status')?.textContent === msg",
                        arg=fallback_msg,
                    )

                    page.keyboard.press("Escape")
                    self.assertFalse(page.evaluate("() => document.documentElement.scrollWidth > window.innerWidth"))
                    self.assertEqual(page_errors, [])
                    self.assertEqual(console_errors, [])
                finally:
                    ctx.close()


if __name__ == "__main__":
    unittest.main()
