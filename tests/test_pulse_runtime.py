import os
import unittest
from datetime import datetime, timezone

from tests import _hermetic  # noqa: F401
from tokens_cli import pulse_core, pulse_html

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

_NOW = datetime(2026, 9, 24, 16, 30, tzinfo=timezone.utc)
_RECORDS = (
    [{"ts": "2026-09-20T09:00:00Z", "total": 10}]
    + [{"ts": "2026-09-21T09:00:00Z", "total": 10}] * 2
    + [{"ts": "2026-09-22T09:00:00Z", "total": 7}] * 3
    + [{"ts": "2026-09-23T11:00:00Z", "total": 10}] * 4
    + [{"ts": "2026-09-24T10:00:00Z", "total": 500}]
)


@unittest.skipIf(sync_playwright is None, "Playwright is not installed")
class PulseBrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._report = pulse_core.build_pulse(_RECORDS, now=_NOW, days=28, demo=False)
        cls._html = pulse_html.render_html(cls._report, lang="en")
        cls._pw = sync_playwright().start()
        cls.addClassCleanup(cls._pw.stop)
        name = os.environ.get("TOKENS_DASHBOARD_BROWSER", "chromium")
        cls._browser = getattr(cls._pw, name).launch()
        cls.addClassCleanup(cls._browser.close)

    def _open_page(self):
        ctx = self._browser.new_context(viewport={"width": 360, "height": 800})
        self.addCleanup(ctx.close)
        blocked = []
        def _block(route):
            if route.request.url.startswith(("about:", "data:", "blob:")):
                return route.continue_()
            blocked.append(route.request.url)
            route.abort()
        ctx.route("**/*", _block)
        page = ctx.new_page()
        page.set_content(self._html)
        return page, blocked

    def test_layout_toggle_and_half_median(self):
        pace = self._report["pace"]
        self.assertEqual((pace["median_tokens"], pace["median_calls"]), (20.5, 2.5))
        page, blocked = self._open_page()
        self.assertEqual(page.locator(".cell").count(), 168)
        no_x = "document.documentElement.scrollWidth <= window.innerWidth"
        self.assertTrue(page.evaluate(no_x))
        self.assertEqual(page.locator("#pace-median").inner_text().strip(), "20.5")
        peak, cell = page.locator("#peak-readout"), page.locator('.cell[data-peak="1"]')
        self.assertIn("(500)", peak.inner_text())
        self.assertEqual((cell.get_attribute("data-d"), cell.get_attribute("data-h")), ("3", "10"))
        page.locator("#btn-calls").click()
        self.assertEqual(page.locator("#btn-calls").get_attribute("aria-pressed"), "true")
        self.assertEqual(page.locator("#btn-tokens").get_attribute("aria-pressed"), "false")
        self.assertEqual(page.locator("#pace-median").inner_text().strip(), "2.5")
        self.assertIn("(4)", peak.inner_text())
        self.assertEqual((cell.get_attribute("data-d"), cell.get_attribute("data-h")), ("2", "11"))
        self.assertTrue(page.evaluate(no_x))
        self.assertEqual(blocked, [])

    def test_hover_then_arrows_single_tabstop(self):
        page, blocked = self._open_page()
        tabstops = page.locator('.cell[tabindex="0"]')
        page.locator(".cell").nth(0).focus()
        self.assertEqual(tabstops.count(), 1)
        page.locator(".cell").nth(5).hover()
        self.assertEqual(tabstops.count(), 1)
        for key in ("ArrowRight", "ArrowDown"):
            page.keyboard.press(key)
            self.assertEqual(tabstops.count(), 1)
        self.assertEqual(blocked, [])
