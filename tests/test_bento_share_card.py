from tests import _hermetic  # noqa: F401
"""Tests for the 1-click Shareable Anonymized PNG Card in Bento Dashboard (#134)."""

import tempfile
import unittest
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

from tokens_cli import dashboard_wire, demo, report_dashboard

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

CANARY_PROJECT = "canary-secret-repo-path-9f2a"
CANARY_CWD = f"/srv/work/{CANARY_PROJECT}"
CANARY_SESSION_ID = "canary-sess-id-8b1c"
CANARY_SESSION_TITLE = "Secret launch plan canary-title-x7q4"


def _build_fixture_html(*, language="zh", is_demo=False):
    today = date(2026, 12, 15)
    tz = timezone(timedelta(hours=8))
    if is_demo:
        bundle = demo.build_demo(today=today)
        payload = report_dashboard.build_payload(
            bundle["records"],
            since=bundle["since"],
            until=bundle["until"],
            sources=list(demo.DEMO_SOURCES),
            generated_at=datetime.combine(today, time(12, 0), tzinfo=tz),
            session_titles={},
            include_quota=False,
        )
        wire = dashboard_wire.encode_payload(payload)
        return report_dashboard.render_dashboard(wire, demo=True, language=language)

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
                    "session": f"{CANARY_SESSION_ID}-{idx}",
                    "cwd": f"{CANARY_CWD}/{src}",
                }
            )

    titles = {f"{CANARY_SESSION_ID}-0": CANARY_SESSION_TITLE}
    payload = report_dashboard.build_payload(
        records,
        since=first_day.isoformat(),
        until=today.isoformat(),
        sources=["claude", "gemini", "codex"],
        generated_at=datetime.combine(today, time(12, 0), tzinfo=tz),
        session_titles=titles,
        include_quota=False,
    )
    wire = dashboard_wire.encode_payload(payload)
    return report_dashboard.render_dashboard(wire, demo=False, language=language)


def _has_cjk(text):
    return any("\u3400" <= ch <= "\u9fff" for ch in (text or ""))


@unittest.skipIf(sync_playwright is None, "playwright is not installed")
class BentoShareCardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        tmp_path = Path(cls._tmp.name)
        cls.html_path = tmp_path / "share_card.html"
        cls.demo_path = tmp_path / "share_card_demo.html"
        cls.html_path.write_text(_build_fixture_html(language="zh", is_demo=False), encoding="utf-8")
        cls.demo_path.write_text(_build_fixture_html(language="en", is_demo=True), encoding="utf-8")
        cls._pw = sync_playwright().start()
        cls.browser = cls._pw.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls._pw.stop()
        cls._tmp.cleanup()

    def _open_page(self, path, viewport=(1280, 860)):
        context = self.browser.new_context(
            viewport={"width": viewport[0], "height": viewport[1]},
            accept_downloads=True,
        )
        page = context.new_page()
        page_errors = []
        page.on("pageerror", lambda err: page_errors.append(str(err)))
        page.goto(path.as_uri(), wait_until="domcontentloaded")
        page.wait_for_selector("#bento-share-btn", state="visible")
        return context, page, page_errors

    def test_modal_renders_retina_png_switches_themes_and_dismisses(self):
        context, page, errors = self._open_page(self.html_path)
        try:
            # Topbar control budget stays 3
            self.assertEqual(
                page.evaluate("() => document.querySelectorAll('.topbar-controls > *').length"),
                3,
            )

            page.click("#bento-share-btn")
            page.wait_for_selector("#bento-share-modal.open", state="visible")
            self.assertEqual(
                page.locator("#bento-share-modal").get_attribute("aria-hidden"), "false"
            )

            dark_info = page.evaluate(
                """() => {
                    const c = document.getElementById('bento-share-canvas');
                    const ctx = c.getContext('2d');
                    const px = Array.from(ctx.getImageData(4, 4, 1, 1).data);
                    const url = c.toDataURL('image/png');
                    return {
                        w: c.width,
                        h: c.height,
                        px,
                        prefix: url.slice(0, 22),
                        len: url.length,
                        darkPressed: document.querySelector('[data-share-theme="dark"]').getAttribute('aria-pressed'),
                    };
                }"""
            )
            self.assertEqual((dark_info["w"], dark_info["h"]), (2400, 1260))
            self.assertEqual(dark_info["prefix"], "data:image/png;base64,")
            self.assertGreater(dark_info["len"], 5000)
            self.assertEqual(dark_info["darkPressed"], "true")
            self.assertEqual(dark_info["px"][:3], [0, 0, 0])

            # Switch to Light theme inside modal
            page.click('[data-share-theme="light"]')
            light_info = page.evaluate(
                """() => {
                    const c = document.getElementById('bento-share-canvas');
                    const ctx = c.getContext('2d');
                    const px = Array.from(ctx.getImageData(4, 4, 1, 1).data);
                    const url = c.toDataURL('image/png');
                    return {
                        px,
                        len: url.length,
                        lightPressed: document.querySelector('[data-share-theme="light"]').getAttribute('aria-pressed'),
                    };
                }"""
            )
            self.assertEqual(light_info["lightPressed"], "true")
            # #E8E8ED -> (232, 232, 237)
            self.assertEqual(light_info["px"][:3], [232, 232, 237])
            self.assertNotEqual(dark_info["len"], light_info["len"])

            # Escape closes modal and restores focus to trigger button
            page.keyboard.press("Escape")
            page.wait_for_selector("#bento-share-modal.open", state="hidden")
            self.assertEqual(
                page.evaluate("() => document.activeElement && document.activeElement.id"),
                "bento-share-btn",
            )

            # Backdrop click closes modal
            page.click("#bento-share-btn")
            page.wait_for_selector("#bento-share-modal.open", state="visible")
            page.locator("#bento-share-modal").click(position={"x": 8, "y": 8})
            page.wait_for_selector("#bento-share-modal.open", state="hidden")

            # Close button dismisses modal
            page.click("#bento-share-btn")
            page.wait_for_selector("#bento-share-modal.open", state="visible")
            page.click("#bento-share-close")
            page.wait_for_selector("#bento-share-modal.open", state="hidden")
            self.assertEqual(errors, [])
        finally:
            context.close()

    def test_privacy_canary_excluded_and_ranges_and_bilingual_work(self):
        context, page, errors = self._open_page(self.html_path)
        try:
            # Verify Chinese labels on button and modal
            self.assertEqual(page.locator("#bento-share-btn-label").inner_text().strip(), "分享卡片")
            page.click("#bento-share-btn")
            page.wait_for_selector("#bento-share-modal.open", state="visible")
            self.assertEqual(page.locator("#bento-share-title").inner_text().strip(), "分享匿名卡片")
            self.assertEqual(page.locator("#bento-share-download").inner_text().strip(), "保存 PNG")
            self.assertEqual(page.locator("#bento-share-copy").inner_text().strip(), "复制图片")

            # Privacy canary check across sanitized data helper + modal DOM
            privacy_blob = page.evaluate(
                """() => {
                    const data = window.__bentoShareCardData();
                    const modal = document.getElementById('bento-share-modal');
                    return {
                        data,
                        dataJson: JSON.stringify(data),
                        modalText: modal.textContent || '',
                        modalHtml: modal.innerHTML || '',
                    };
                }"""
            )
            for canary in (CANARY_PROJECT, CANARY_CWD, CANARY_SESSION_ID, CANARY_SESSION_TITLE):
                self.assertNotIn(canary, privacy_blob["dataJson"])
                self.assertNotIn(canary, privacy_blob["modalText"])
                self.assertNotIn(canary, privacy_blob["modalHtml"])

            self.assertGreater(privacy_blob["data"]["totalTokens"], 0)
            self.assertGreater(privacy_blob["data"]["totalCalls"], 0)
            self.assertLessEqual(len(privacy_blob["data"]["models"]), 4)
            self.assertFalse(privacy_blob["data"]["isDemo"])

            # Download PNG triggers expected filename
            with page.expect_download() as dl_info:
                page.click("#bento-share-download")
            dl = dl_info.value
            self.assertEqual(dl.suggested_filename, "tokens-card-7d.png")

            # Copy PNG fallback message when ClipboardItem is unavailable
            page.evaluate("() => { Object.defineProperty(window, 'ClipboardItem', { value: undefined, configurable: true }); }")
            page.click("#bento-share-copy")
            page.wait_for_function(
                "() => (document.getElementById('bento-share-status').textContent || '').length > 0"
            )
            self.assertIn("保存 PNG", page.locator("#bento-share-status").inner_text())

            page.keyboard.press("Escape")
            page.wait_for_selector("#bento-share-modal.open", state="hidden")

            # Switch range to 30D and filter tool to claude
            page.click('#bento-range-seg button[data-range="30d"]')
            page.locator('#bento-storage-bar .storage-seg[data-tool="claude"]').click()
            filtered = page.evaluate("() => window.__bentoShareCardData()")
            self.assertEqual(filtered["range"], "30d")
            self.assertEqual(filtered["days"], 30)
            self.assertEqual(filtered["activeTools"], ["claude"])
            self.assertEqual(filtered["filteredTool"], "Claude Code")

            # Switch to English via settings popover and verify zero CJK in share UI
            page.click("#mods-btn")
            page.click("#lang-btn")
            page.click("#bento-share-btn")
            page.wait_for_selector("#bento-share-modal.open", state="visible")
            en_texts = page.evaluate(
                """() => {
                    const btn = document.getElementById('bento-share-btn');
                    const modal = document.getElementById('bento-share-modal');
                    return {
                        btnText: btn.textContent || '',
                        btnAria: btn.getAttribute('aria-label') || '',
                        btnTitle: btn.getAttribute('title') || '',
                        modalText: modal.textContent || '',
                        arias: [...modal.querySelectorAll('[aria-label]')].map(el => el.getAttribute('aria-label') || ''),
                    };
                }"""
            )
            self.assertFalse(_has_cjk(en_texts["btnText"]))
            self.assertFalse(_has_cjk(en_texts["btnAria"]))
            self.assertFalse(_has_cjk(en_texts["btnTitle"]))
            self.assertFalse(_has_cjk(en_texts["modalText"]))
            for aria in en_texts["arias"]:
                self.assertFalse(_has_cjk(aria))
            self.assertIn("Share anonymous card", en_texts["modalText"])
            self.assertIn("Download PNG", en_texts["modalText"])
            self.assertIn("Copy PNG", en_texts["modalText"])
            self.assertEqual(errors, [])
        finally:
            context.close()

    def test_demo_mode_and_mobile_viewport(self):
        context, page, errors = self._open_page(self.demo_path, viewport=(390, 844))
        try:
            self.assertLessEqual(
                page.evaluate("() => document.documentElement.scrollWidth"),
                390,
            )
            page.click("#bento-share-btn")
            page.wait_for_selector("#bento-share-modal.open", state="visible")
            info = page.evaluate(
                """() => {
                    const data = window.__bentoShareCardData();
                    const c = document.getElementById('bento-share-canvas');
                    return {
                        isDemo: data.isDemo,
                        pngLen: c.toDataURL('image/png').length,
                        scrollW: document.documentElement.scrollWidth,
                    };
                }"""
            )
            self.assertTrue(info["isDemo"])
            self.assertGreater(info["pngLen"], 5000)
            self.assertLessEqual(info["scrollW"], 390)

            # Switch to 1:1 square on mobile viewport — stays crisp with zero overflow
            page.click('[data-share-aspect="square"]')
            sq_info = page.evaluate(
                """() => {
                    const data = window.__bentoShareCardData();
                    const c = document.getElementById('bento-share-canvas');
                    const p = document.getElementById('bento-share-preview');
                    const r = p.getBoundingClientRect();
                    return {
                        isDemo: data.isDemo,
                        w: c.width,
                        h: c.height,
                        aspect: p.getAttribute('data-aspect'),
                        pressed: document.querySelector('[data-share-aspect="square"]').getAttribute('aria-pressed'),
                        pngLen: c.toDataURL('image/png').length,
                        scrollW: document.documentElement.scrollWidth,
                        left: r.left,
                        right: r.right,
                        rectW: r.width,
                        rectH: r.height,
                    };
                }"""
            )
            self.assertTrue(sq_info["isDemo"])
            self.assertEqual((sq_info["w"], sq_info["h"]), (2160, 2160))
            self.assertEqual(sq_info["aspect"], "square")
            self.assertEqual(sq_info["pressed"], "true")
            self.assertGreater(sq_info["pngLen"], 5000)
            self.assertLessEqual(sq_info["scrollW"], 390)
            self.assertGreaterEqual(sq_info["left"], 0)
            self.assertLessEqual(sq_info["right"], 390)
            self.assertAlmostEqual(sq_info["rectW"], sq_info["rectH"], delta=2.0)
            self.assertEqual(errors, [])
        finally:
            context.close()

    def test_aspect_toggle_default_wide_and_square_all_skins_themes_and_bilingual(self):
        context, page, errors = self._open_page(self.html_path, viewport=(1280, 860))
        try:
            page.click("#bento-share-btn")
            page.wait_for_selector("#bento-share-modal.open", state="visible")

            # Default aspect MUST stay 16:9 wide (2400x1260)
            default_info = page.evaluate(
                """() => {
                    const c = document.getElementById('bento-share-canvas');
                    const p = document.getElementById('bento-share-preview');
                    return {
                        w: c.width,
                        h: c.height,
                        aspect: p.getAttribute('data-aspect'),
                        widePressed: document.querySelector('[data-share-aspect="wide"]').getAttribute('aria-pressed'),
                        squarePressed: document.querySelector('[data-share-aspect="square"]').getAttribute('aria-pressed'),
                    };
                }"""
            )
            self.assertEqual((default_info["w"], default_info["h"]), (2400, 1260))
            self.assertEqual(default_info["aspect"], "wide")
            self.assertEqual(default_info["widePressed"], "true")
            self.assertEqual(default_info["squarePressed"], "false")

            # Switch to 1:1 square and test all 3 skins x 2 themes
            page.click('[data-share-aspect="square"]')
            rendered_urls = {}
            for theme in ("dark", "light"):
                page.click(f'[data-share-theme="{theme}"]')
                for skin in ("glass", "titanium", "ink"):
                    page.click(f'[data-share-skin="{skin}"]')
                    snap = page.evaluate(
                        """() => {
                            const c = document.getElementById('bento-share-canvas');
                            const ctx = c.getContext('2d');
                            const p = document.getElementById('bento-share-preview');
                            const data = window.__bentoShareCardData();
                            return {
                                w: c.width,
                                h: c.height,
                                aspect: p.getAttribute('data-aspect'),
                                skin: p.getAttribute('data-skin'),
                                px: Array.from(ctx.getImageData(4, 4, 1, 1).data),
                                url: c.toDataURL('image/png'),
                                dataJson: JSON.stringify(data),
                                widePressed: document.querySelector('[data-share-aspect="wide"]').getAttribute('aria-pressed'),
                                squarePressed: document.querySelector('[data-share-aspect="square"]').getAttribute('aria-pressed'),
                            };
                        }"""
                    )
                    self.assertEqual((snap["w"], snap["h"]), (2160, 2160))
                    self.assertEqual(snap["aspect"], "square")
                    self.assertEqual(snap["skin"], skin)
                    self.assertEqual(snap["widePressed"], "false")
                    self.assertEqual(snap["squarePressed"], "true")
                    self.assertTrue(snap["url"].startswith("data:image/png;base64,"))
                    if skin == "glass":
                        expected_corner = [0, 0, 0] if theme == "dark" else [232, 232, 237]
                        self.assertEqual(snap["px"][:3], expected_corner)
                    for canary in (CANARY_PROJECT, CANARY_CWD, CANARY_SESSION_ID, CANARY_SESSION_TITLE):
                        self.assertNotIn(canary, snap["dataJson"])
                    rendered_urls[(theme, skin)] = snap["url"]

            # All 6 (theme x skin) combinations produce distinct PNGs
            self.assertEqual(len(set(rendered_urls.values())), 6)

            # Square download filename distinguishes square cards
            with page.expect_download() as dl_info:
                page.click("#bento-share-download")
            self.assertEqual(dl_info.value.suggested_filename, "tokens-card-7d-square.png")

            # Verify ZH aspect ARIA labels exist
            zh_aspect_aria = page.locator("#bento-share-aspect-seg").get_attribute("aria-label")
            self.assertTrue(_has_cjk(zh_aspect_aria))

            # Switch back to wide (16:9) and verify restoration
            page.click('[data-share-aspect="wide"]')
            wide_back = page.evaluate(
                """() => {
                    const c = document.getElementById('bento-share-canvas');
                    const p = document.getElementById('bento-share-preview');
                    return { w: c.width, h: c.height, aspect: p.getAttribute('data-aspect') };
                }"""
            )
            self.assertEqual((wide_back["w"], wide_back["h"]), (2400, 1260))
            self.assertEqual(wide_back["aspect"], "wide")
            with page.expect_download() as dl_wide:
                page.click("#bento-share-download")
            self.assertEqual(dl_wide.value.suggested_filename, "tokens-card-7d.png")

            # Switch language to EN and confirm zero CJK on aspect control
            page.keyboard.press("Escape")
            page.wait_for_selector("#bento-share-modal.open", state="hidden")
            page.click("#mods-btn")
            page.click("#lang-btn")
            page.click("#bento-share-btn")
            page.wait_for_selector("#bento-share-modal.open", state="visible")
            en_aspect = page.evaluate(
                """() => {
                    const seg = document.getElementById('bento-share-aspect-seg');
                    return {
                        text: seg.textContent || '',
                        aria: seg.getAttribute('aria-label') || '',
                        btnArias: [...seg.querySelectorAll('button')].map(b => b.getAttribute('aria-label') || ''),
                        btnTitles: [...seg.querySelectorAll('button')].map(b => b.getAttribute('title') || ''),
                    };
                }"""
            )
            self.assertFalse(_has_cjk(en_aspect["text"]))
            self.assertFalse(_has_cjk(en_aspect["aria"]))
            for val in en_aspect["btnArias"] + en_aspect["btnTitles"]:
                self.assertFalse(_has_cjk(val))
            self.assertEqual(errors, [])
        finally:
            context.close()


if __name__ == "__main__":
    unittest.main()
