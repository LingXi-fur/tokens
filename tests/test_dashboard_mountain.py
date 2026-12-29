"""Tests for #108 Token Mountain optional view (pure TerrainCore + browser runtime)."""
from __future__ import annotations

from tests import _hermetic  # noqa: F401
from tests import _node

import json
import re
import shutil
import tempfile
import unittest
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

from tokens_cli import dashboard_wire, report_dashboard

try:
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover
    sync_playwright = None

ROOT = Path(__file__).resolve().parents[1]
TERRAIN_CORE_JS = ROOT / "src" / "tokens_cli" / "dashboard_assets" / "terrain_core.js"
HAVE_NODE = shutil.which("node") is not None


def _build_mountain_test_html(num_days: int = 91, language: str = "zh") -> str:
    """Build deterministic offline dashboard HTML with clear usage peaks."""
    today = date(2026, 12, 15)
    tz = timezone(timedelta(hours=8))
    first_day = today - timedelta(days=num_days - 1)
    specs = [
        ("claude", "claude-opus-5.5", 110000),
        ("antigravity", "gemini-4-neon", 85000),
        ("gemini", "gemini-4-hydrogen", 65000),
        ("opencode", "kimi-k3", 55000),
    ]
    peak_offset = max(0, num_days - 16)  # 2026-11-30 when num_days == 91
    records = []
    for offset in range(num_days):
        d = first_day + timedelta(days=offset)
        # Create readable multi-wave usage with a clear distinct peak day
        wave = 0.6 + 0.45 * ((offset % 13) / 12.0) + (0.35 if offset % 21 in (5, 6, 7) else 0.0)
        if offset == peak_offset:
            wave = 3.2
        elif offset == max(0, peak_offset - 24):
            wave = 2.0
        for idx, (src, mdl, base) in enumerate(specs):
            # Keep 10x payload fast to build while covering every day
            if num_days > 365 and idx > 0 and offset % 2 == 1:
                continue
            tot = int(base * wave * (1.0 + 0.08 * ((offset + idx) % 4)))
            out = tot // 5
            cr = tot // 2
            no_cw = mdl.startswith("gemini-")
            cw = 0 if no_cw else tot // 12
            th = tot // 20 if no_cw else 0
            inp = max(1, tot - out - cr - cw - th)
            ts = datetime.combine(d, time(9 + idx, 20), tzinfo=tz)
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
                    "session": f"sess-{src}-{(offset % 12) + 1}",
                    "cwd": f"/proj/{src}",
                }
            )

    payload = report_dashboard.build_payload(
        records,
        since=first_day.isoformat(),
        until=today.isoformat(),
        sources=["claude", "antigravity", "gemini", "opencode"],
        generated_at=datetime.combine(today, time(12, 0), tzinfo=tz),
        session_titles={},
        include_quota=False,
    )
    wire = dashboard_wire.encode_payload(payload)
    return report_dashboard.render_dashboard(wire, demo=True, language=language)


@unittest.skipUnless(HAVE_NODE, "node is required for TerrainCore pure function tests")
class TerrainCorePureTests(unittest.TestCase):
    """Pure function Node contract tests for dashboard_assets/terrain_core.js."""

    def _run_js(self, body: str) -> dict:
        src = TERRAIN_CORE_JS.read_text(encoding="utf-8")
        script = src + "\n;\n" + body + "\n"
        proc = _node.run_node(script, capture_output=True, text=True, check=False)
        self.assertEqual(0, proc.returncode, f"Node failed:\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}")
        return json.loads(proc.stdout.strip())

    def test_find_peak_and_edge_cases(self):
        out = self._run_js(
            """
            const emptyPeak = TerrainCore.findPeak([], 'tokens');
            const zeroSeries = [
              { date: '2026-12-01', tokens: 0, cost: 0 },
              { date: '2026-12-02', tokens: 0, cost: 0 },
            ];
            const zeroPeak = TerrainCore.findPeak(zeroSeries, 'tokens');
            const mixed = [
              { date: '2026-11-28', tokens: 400000, cost: 2.5 },
              { date: '2026-11-29', tokens: 1040000, cost: 1.8 },
              { date: '2026-11-30', tokens: 1040000, cost: 4.2 },
              { date: '2026-12-01', tokens: 300000, cost: 1.1 },
            ];
            const pkTok = TerrainCore.findPeak(mixed, 'tokens');
            const pkCost = TerrainCore.findPeak(mixed, 'cost');
            const single = [{ date: '2026-12-15', tokens: 50000, cost: 0.4 }];
            const singleGrid = TerrainCore.buildElevationGrid(single, { metric: 'tokens', cols: 32 });
            console.log(JSON.stringify({
              emptyPeak,
              zeroAllZero: zeroPeak.allZero,
              pkTok: { index: pkTok.index, date: pkTok.date, value: pkTok.value },
              pkCost: { index: pkCost.index, date: pkCost.date, value: pkCost.value },
              singleCols: singleGrid.cols,
              singleHasSignal: singleGrid.hasSignal,
              singleCenter: singleGrid.profile[16],
            }));
            """
        )
        self.assertIsNone(out["emptyPeak"])
        self.assertTrue(out["zeroAllZero"])
        # Ties keep earliest occurrence
        self.assertEqual(out["pkTok"], {"index": 1, "date": "2026-11-29", "value": 1040000})
        self.assertEqual(out["pkCost"], {"index": 2, "date": "2026-11-30", "value": 4.2})
        self.assertEqual(out["singleCols"], 32)
        self.assertTrue(out["singleHasSignal"])
        self.assertGreater(out["singleCenter"], 0.9)

    def test_elevation_grid_91d_and_1720d_peak_preservation(self):
        out = self._run_js(
            """
            function makeSeries(n, spikeIdx) {
              const arr = [];
              for (let i = 0; i < n; i++) {
                const base = 100000 + (i % 7) * 18000;
                const tokens = i === spikeIdx ? 2400000 : base;
                const cost = i === spikeIdx ? 9.5 : base / 500000;
                arr.push({ date: '2026-01-01', tokens, cost });
              }
              return arr;
            }
            const s91 = makeSeries(91, 75);
            const g91 = TerrainCore.buildElevationGrid(s91, { metric: 'tokens', cols: 96 });
            const main91 = g91.layers[g91.mainLayerIndex];

            const s1720 = makeSeries(1720, 1111);
            let g1720 = null;
            let build1720Ms = Infinity;
            for (let run = 0; run < 3; run++) {
              const t0 = performance.now();
              g1720 = TerrainCore.buildElevationGrid(s1720, { metric: 'cost', cols: 96 });
              build1720Ms = Math.min(build1720Ms, performance.now() - t0);
            }

            // Project main crest and verify nearestDayIndex / getDayPoint round-trip
            const crestPts = g1720.layers[g1720.mainLayerIndex].points.map(p =>
              TerrainCore.projectPoint(p, 588, 236, TerrainCore.DEFAULT_CAMERA, 1)
            );
            const pkPt = TerrainCore.getDayPoint(1111, 1720, crestPts);
            const roundTrip = TerrainCore.nearestDayIndex(pkPt.sx, 1720, crestPts);

            // Verify first/last day & late peak stay inside both desktop (588px) and narrow (318px) viewports
            const latePeakPt = TerrainCore.getDayPoint(1704, 1720, crestPts);
            const desktopEdges = {
              firstSx: crestPts[0].sx,
              lastSx: crestPts[crestPts.length - 1].sx,
              latePeakSx: latePeakPt.sx,
              hoverFirst: TerrainCore.nearestDayIndex(1, 1720, crestPts),
              hoverLast: TerrainCore.nearestDayIndex(587, 1720, crestPts),
            };
            const narrowPts = g91.layers[g91.mainLayerIndex].points.map(p =>
              TerrainCore.projectPoint(p, 318, 184, TerrainCore.DEFAULT_CAMERA, 1)
            );
            const narrowEdges = {
              firstSx: narrowPts[0].sx,
              lastSx: narrowPts[narrowPts.length - 1].sx,
              hoverFirst: TerrainCore.nearestDayIndex(1, 91, narrowPts),
              hoverLast: TerrainCore.nearestDayIndex(317, 91, narrowPts),
            };

            // Verify monotonic X projection across camera bounds
            const leftCam = TerrainCore.clampCamera(-1.5, 0.9);
            const monotonic = crestPts.every((p, i) => i === 0 || p.sx > crestPts[i - 1].sx);

            // Verify soft-light palette avoids pure #FFFFFF
            const lightPal = TerrainCore.resolveThemePalette({ isDark: false, surface: '#F6F6F8', accent: '#0066CC' });
            const darkPal = TerrainCore.resolveThemePalette({ isDark: true, surface: '#1C1C1E', accent: '#0A84FF' });

            console.log(JSON.stringify({
              roles: g91.layers.map(l => l.role),
              zOrder: g91.layers.map(l => l.z),
              peak91Idx: g91.peak.index,
              peak91ProfileVal: g91.profile[g91.peak.col],
              main91Len: main91.points.length,
              peak1720Idx: g1720.peak.index,
              peak1720ProfileVal: g1720.profile[g1720.peak.col],
              build1720Ms,
              roundTripDiff: Math.abs(roundTrip - 1111),
              desktopEdges,
              narrowEdges,
              monotonic,
              leftCam,
              lightSkyTop: lightPal.skyTop,
              darkSkyTop: darkPal.skyTop,
            }));
            """
        )
        self.assertEqual(out["roles"], ["far", "mid-back", "main", "fore-mid", "fore"])
        self.assertEqual(out["zOrder"], sorted(out["zOrder"]))
        self.assertEqual(out["peak91Idx"], 75)
        self.assertAlmostEqual(out["peak91ProfileVal"], 1.0, places=5)
        self.assertEqual(out["main91Len"], 96)
        self.assertEqual(out["peak1720Idx"], 1111)
        self.assertAlmostEqual(out["peak1720ProfileVal"], 1.0, places=5)
        self.assertLess(out["build1720Ms"], 25.0)
        self.assertLessEqual(out["roundTripDiff"], 2)
        self.assertGreater(out["desktopEdges"]["firstSx"], 0)
        self.assertLess(out["desktopEdges"]["lastSx"], 588)
        self.assertLess(out["desktopEdges"]["latePeakSx"], 584)
        self.assertEqual(out["desktopEdges"]["hoverFirst"], 0)
        self.assertEqual(out["desktopEdges"]["hoverLast"], 1719)
        self.assertGreater(out["narrowEdges"]["firstSx"], 0)
        self.assertLess(out["narrowEdges"]["lastSx"], 318)
        self.assertEqual(out["narrowEdges"]["hoverFirst"], 0)
        self.assertEqual(out["narrowEdges"]["hoverLast"], 90)
        self.assertTrue(out["monotonic"])
        self.assertAlmostEqual(out["leftCam"]["yaw"], -0.36, places=4)
        self.assertAlmostEqual(out["leftCam"]["pitch"], 0.56, places=4)
        self.assertNotEqual(out["lightSkyTop"].upper(), "#FFFFFF")
        self.assertTrue(out["darkSkyTop"].startswith("#"))


@unittest.skipIf(sync_playwright is None, "playwright not installed")
class DashboardMountainRuntimeTests(unittest.TestCase):
    """Browser runtime tests for #108 Token Mountain inside Direction A Hero Card."""

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.html_91 = Path(cls._tmp.name) / "mountain_91d.html"
        cls.html_91.write_text(_build_mountain_test_html(91, "zh"), encoding="utf-8")
        cls.html_1720 = Path(cls._tmp.name) / "mountain_1720d.html"
        cls.html_1720.write_text(_build_mountain_test_html(1720, "zh"), encoding="utf-8")
        cls._pw = sync_playwright().start()
        cls.browser = cls._pw.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls._pw.stop()
        cls._tmp.cleanup()

    def _open_page(self, path: Path, width: int = 1440, height: int = 900, reduced_motion: str = "no-preference"):
        ctx = self.browser.new_context(
            viewport={"width": width, "height": height},
            reduced_motion=reduced_motion,
        )
        page = ctx.new_page()
        errors = []
        external_reqs = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on(
            "request",
            lambda r: external_reqs.append(r.url)
            if not (r.url.startswith("file://") or r.url.startswith("data:"))
            else None,
        )
        page.goto(path.as_uri(), wait_until="load")
        page.wait_for_timeout(120)
        return ctx, page, errors, external_reqs

    def test_toggle_visibility_persistence_and_range_revert(self):
        ctx, page, errors, external_reqs = self._open_page(self.html_91, 1440, 900, reduced_motion="reduce")
        try:
            self.assertEqual(errors, [])
            self.assertEqual(external_reqs, [])

            # On default 7d range, mountain toggle must be hidden
            self.assertTrue(page.evaluate("() => document.getElementById('bento-mountain-toggle').hidden"))
            self.assertFalse(page.evaluate("() => window.__BENTO__.isMountainActive()"))

            # Switch to 30d: still hidden
            page.click('#bento-range-seg button[data-range="30d"]')
            self.assertTrue(page.evaluate("() => document.getElementById('bento-mountain-toggle').hidden"))

            # Switch to All: toggle appears (off by default)
            page.click('#bento-range-seg button[data-range="all"]')
            self.assertFalse(page.evaluate("() => document.getElementById('bento-mountain-toggle').hidden"))
            self.assertEqual(page.locator("#bento-mountain-toggle").get_attribute("aria-pressed"), "false")

            # Hero total before enabling mountain (zero caliber drift check)
            hero_trend = page.locator("#bento-hero-value").inner_text().strip()

            # Enable Mountain view
            page.click("#bento-mountain-toggle")
            self.assertEqual(page.locator("#bento-mountain-toggle").get_attribute("aria-pressed"), "true")
            self.assertTrue(page.evaluate("() => window.__BENTO__.isMountainActive()"))
            self.assertTrue(page.evaluate("() => document.getElementById('bento-chart-stage').classList.contains('is-mountain')"))
            self.assertEqual(page.evaluate("() => localStorage.getItem('tk-mountain-v1')"), "1")
            # Hero spend readout & other cards unchanged
            self.assertEqual(page.locator("#bento-hero-value").inner_text().strip(), hero_trend)

            # Reduced motion completes immediately at progress=1 with fast first frame (< 50ms)
            metrics = page.evaluate("() => window.__BENTO__.getTerrainMetrics()")
            self.assertEqual(metrics["progress"], 1)
            self.assertLess(metrics["firstFrameMs"], 50.0)

            # Switch to 7d: automatically reverts to normal trend chart and hides toggle
            page.click('#bento-range-seg button[data-range="7d"]')
            self.assertTrue(page.evaluate("() => document.getElementById('bento-mountain-toggle').hidden"))
            self.assertFalse(page.evaluate("() => window.__BENTO__.isMountainActive()"))
            self.assertFalse(page.evaluate("() => document.getElementById('bento-chart-stage').classList.contains('is-mountain')"))

            # Reload page and switch back to All: localStorage remembers Mountain preference
            page.reload(wait_until="load")
            page.wait_for_timeout(100)
            page.click('#bento-range-seg button[data-range="all"]')
            self.assertTrue(page.evaluate("() => window.__BENTO__.isMountainActive()"))
            self.assertEqual(page.locator("#bento-mountain-toggle").get_attribute("aria-pressed"), "true")
        finally:
            ctx.close()

    def test_keyboard_aria_live_drag_no_idle_loop_and_metric_switch(self):
        ctx, page, errors, _ = self._open_page(self.html_91, 1440, 900, reduced_motion="reduce")
        try:
            self.assertEqual(errors, [])
            page.click('#bento-range-seg button[data-range="all"]')
            page.click("#bento-mountain-toggle")

            # Verify NO idle animation loop after initial render
            frames_before = page.evaluate("() => window.__BENTO__.getTerrainMetrics().frameCount")
            page.wait_for_timeout(250)
            frames_after = page.evaluate("() => window.__BENTO__.getTerrainMetrics().frameCount")
            self.assertEqual(frames_before, frames_after, "Mountain must not run a persistent idle animation loop")

            # Keyboard ArrowRight scrubs day-by-day and updates aria-live + tooltip
            stage = page.locator("#bento-chart-stage")
            stage.focus()
            page.keyboard.press("ArrowRight")
            live_1 = page.locator("#bento-chart-live").inner_text()
            self.assertRegex(live_1, r"\d{4}-\d{2}-\d{2}")
            self.assertFalse(page.evaluate("() => document.getElementById('bento-chart-tooltip').hidden"))

            page.keyboard.press("ArrowRight")
            live_2 = page.locator("#bento-chart-live").inner_text()
            self.assertNotEqual(live_1, live_2)

            # Switch Spend <-> Token while Mountain is active
            page.click('#bento-metric-seg button[data-metric="tokens"]')
            tt_tok = page.locator("#bento-tt-val").inner_text().strip()
            self.assertNotIn("$", tt_tok)
            page.click('#bento-metric-seg button[data-metric="cost"]')
            tt_cost = page.locator("#bento-tt-val").inner_text().strip()
            self.assertIn("$", tt_cost)

            stage.focus()
            page.keyboard.press("Escape")
            self.assertTrue(page.evaluate("() => document.getElementById('bento-chart-tooltip').hidden"))

            # Drag to orbit changes camera yaw/pitch and reveals Reset view button
            cam_before = page.evaluate("() => window.__BENTO__.getTerrainMetrics().camera")
            box = stage.bounding_box()
            self.assertIsNotNone(box)
            cx = box["x"] + box["width"] * 0.5
            cy = box["y"] + box["height"] * 0.5
            page.mouse.move(cx, cy)
            page.mouse.down()
            page.mouse.move(cx + 60, cy + 30, steps=6)
            page.mouse.up()
            page.wait_for_timeout(50)
            cam_after = page.evaluate("() => window.__BENTO__.getTerrainMetrics().camera")
            self.assertNotAlmostEqual(cam_before["yaw"], cam_after["yaw"], places=3)
            self.assertFalse(page.evaluate("() => document.getElementById('bento-mountain-reset').hidden"))

            # Click Reset view restores default camera
            page.click("#bento-mountain-reset")
            cam_reset = page.evaluate("() => window.__BENTO__.getTerrainMetrics().camera")
            self.assertAlmostEqual(cam_reset["yaw"], cam_before["yaw"], places=4)
            self.assertTrue(page.evaluate("() => document.getElementById('bento-mountain-reset').hidden"))

            # English i18n parity check while Mountain is active
            page.click("#mods-btn")
            page.click("#lang-btn")
            page.wait_for_function("() => document.documentElement.lang === 'en'")
            page.keyboard.press("Escape")
            en_texts = page.evaluate(
                """() => ({
                    toggle: document.getElementById('bento-mountain-toggle').textContent.trim(),
                    toggleAria: document.getElementById('bento-mountain-toggle').getAttribute('aria-label') || '',
                    stageAria: document.getElementById('bento-chart-stage').getAttribute('aria-label') || '',
                    hint: document.getElementById('bento-chart-hint').textContent.trim(),
                })"""
            )
            cjk_re = re.compile(r"[\u3400-\u9fff]")
            for k, v in en_texts.items():
                self.assertIsNone(cjk_re.search(v), f"CJK leak in English mountain UI ({k}): {v!r}")
        finally:
            ctx.close()

    def test_mobile_390_static_vantage_and_1720d_performance(self):
        # 1. Mobile 390px static vantage + touch target >= 44px + zero overflow
        ctx_m, page_m, errors_m, _ = self._open_page(self.html_91, 390, 844, reduced_motion="reduce")
        try:
            self.assertEqual(errors_m, [])
            page_m.click('#bento-range-seg button[data-range="all"]')
            page_m.click("#bento-mountain-toggle")
            info_m = page_m.evaluate(
                """() => {
                    const toggleH = Math.round(document.getElementById('bento-mountain-toggle').getBoundingClientRect().height);
                    const stageH = Math.round(document.getElementById('bento-chart-stage').getBoundingClientRect().height);
                    return {
                        overflow: document.documentElement.scrollWidth > window.innerWidth,
                        toggleH,
                        stageH,
                        staticVantage: window.__BENTO__.getTerrainMetrics().staticVantage,
                    };
                }"""
            )
            self.assertFalse(info_m["overflow"])
            self.assertGreaterEqual(info_m["toggleH"], 44)
            self.assertLessEqual(info_m["stageH"], 200)
            self.assertTrue(info_m["staticVantage"])
        finally:
            ctx_m.close()

        # 2. 10x (1720 days) performance check
        ctx_10x, page_10x, errors_10x, _ = self._open_page(self.html_1720, 1440, 900, reduced_motion="reduce")
        try:
            self.assertEqual(errors_10x, [])
            page_10x.click('#bento-range-seg button[data-range="all"]')
            page_10x.click("#bento-mountain-toggle")
            m10 = page_10x.evaluate("() => window.__BENTO__.getTerrainMetrics()")
            self.assertLess(m10["firstFrameMs"], 50.0, f"10x mountain first frame too slow: {m10['firstFrameMs']}ms")
        finally:
            ctx_10x.close()


if __name__ == "__main__":
    unittest.main()
