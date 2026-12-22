from tests import _hermetic  # noqa: F401
import csv
import io
import json
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"

import sys
sys.path.insert(0, str(SRC))

from tokens_cli import dashboard_payload, dashboard_wire, report_dashboard

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None


@unittest.skipIf(sync_playwright is None, "Playwright is not installed")
class DashboardRuntimeTests(unittest.TestCase):
    BROWSER = "chromium"

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        records = [
            {
                "source": "claude",
                "ts": "2026-07-01T01:00:00+08:00",
                "date": "2026-07-01",
                "model": "model-a",
                "input": 70,
                "output": 20,
                "cache_read": 10,
                "cache_write": 0,
                "total": 100,
                "session": "synthetic-session-a",
                "cwd": "/synthetic/long-running-project-alpha",
            },
            {
                "source": "claude",
                "ts": "2026-07-01T02:00:00+08:00",
                "date": "2026-07-01",
                "model": "model-b",
                "input": 90,
                "output": 30,
                "cache_read": 30,
                "cache_write": 0,
                "total": 150,
                "session": "synthetic-session-b",
                "cwd": "/synthetic/long-running-project-alpha",
            },
            {
                "source": "claude",
                "ts": "2026-07-02T13:00:00+08:00",
                "date": "2026-07-02",
                "model": "model-a",
                "input": 120,
                "output": 50,
                "cache_read": 30,
                "cache_write": 0,
                "total": 200,
                "session": "synthetic-session-c",
                "cwd": "/synthetic/project-b",
            },
        ]
        with mock.patch(
            "tokens_cli.dashboard_payload.readers.build_session_index",
            return_value={},
        ), mock.patch(
            "tokens_cli.dashboard_payload.readers.session_title",
            return_value="",
        ), mock.patch(
            "tokens_cli.dashboard_payload.readers.load_session_summaries",
            return_value={},
        ):
            payload = report_dashboard.build_payload(
                records,
                since="2026-07-01",
                until="2026-07-02",
                sources=["claude"],
            )
        html = report_dashboard.render_dashboard(
            dashboard_wire.encode_payload(payload)
        )
        cls._path = Path(cls._tmp.name) / "synthetic-dashboard.html"
        cls._path.write_text(html, encoding="utf-8")
        cls._malicious_path = Path(cls._tmp.name) / "synthetic-dashboard-malicious-model.html"
        malicious_records = records + [{
            "source": "claude",
            "ts": "2026-07-02T14:00:00+08:00",
            "date": "2026-07-02",
            "model": "<img src=x onerror=window.__paletteXss=1>",
            "input": 30,
            "output": 10,
            "cache_read": 10,
            "cache_write": 0,
            "total": 50,
            "session": "synthetic-session-malicious-model",
            "cwd": "/synthetic/security-fixture",
        }]
        with mock.patch(
            "tokens_cli.dashboard_payload.readers.build_session_index",
            return_value={},
        ), mock.patch(
            "tokens_cli.dashboard_payload.readers.session_title",
            return_value="",
        ), mock.patch(
            "tokens_cli.dashboard_payload.readers.load_session_summaries",
            return_value={},
        ):
            malicious_payload = report_dashboard.build_payload(
                malicious_records,
                since="2026-07-01",
                until="2026-07-02",
                sources=["claude"],
            )
        cls._malicious_path.write_text(
            report_dashboard.render_dashboard(
                dashboard_wire.encode_payload(malicious_payload)
            ),
            encoding="utf-8",
        )

        # Synthetic multi-month fixture for the interval lens / peak profile.
        # All periods are complete relative to the fixed generated_at, the peak
        # day (2026-02-04) has a consecutive complete previous day, and the peak
        # month (2026-02, first complete month) has no comparable prior period.
        def interval_record(date, model, total, session):
            return {
                "source": "claude",
                "ts": date + "T09:00:00+08:00",
                "date": date,
                "model": model,
                "input": total // 2,
                "output": total // 4,
                "cache_read": total // 4,
                "cache_write": 0,
                "total": total,
                "session": session,
                "cwd": "/synthetic/interval-fixture",
            }

        interval_records = [
            interval_record("2026-02-03", "model-a", 300, "synthetic-session-i1"),
            interval_record("2026-02-04", "model-b", 900, "synthetic-session-i1"),
            interval_record("2026-03-05", "model-a", 600, "synthetic-session-i2"),
            interval_record("2026-04-07", "model-a", 350, "synthetic-session-i3"),
            interval_record("2026-05-09", "model-b", 200, "synthetic-session-i4"),
            interval_record("2026-06-01", "model-a", 100, "synthetic-session-i5"),
            interval_record("2026-06-02", "model-b", 120, "synthetic-session-i5"),
            interval_record("2026-06-03", "model-a", 80, "synthetic-session-i5"),
            interval_record("2026-06-04", "model-b", 90, "synthetic-session-i5"),
        ]
        with mock.patch(
            "tokens_cli.dashboard_payload.readers.build_session_index",
            return_value={},
        ), mock.patch(
            "tokens_cli.dashboard_payload.readers.session_title",
            return_value="",
        ), mock.patch(
            "tokens_cli.dashboard_payload.readers.load_session_summaries",
            return_value={},
        ):
            interval_payload = report_dashboard.build_payload(
                interval_records,
                since="2026-02-01",
                until="2026-06-30",
                sources=["claude"],
                generated_at=datetime(2026, 7, 15, 12, 0),
            )
        cls._interval_path = Path(cls._tmp.name) / "synthetic-dashboard-interval.html"
        cls._interval_path.write_text(
            report_dashboard.render_dashboard(
                dashboard_wire.encode_payload(interval_payload)
            ),
            encoding="utf-8",
        )
        cls._overflow_path = Path(cls._tmp.name) / "synthetic-dashboard-other.html"
        overflow_records = [
            interval_record("2026-01-01", f"model-{index}", 200, f"synthetic-base-{index}")
            for index in range(8)
        ] + [
            interval_record("2026-02-05", "model-7", 1, "synthetic-keep"),
            interval_record("2026-01-06", "other", 5, "synthetic-raw-other"),
            interval_record("2026-01-06", "older-<img src=x onerror=window.__otherXss=1>", 40, "synthetic-overflow-a"),
            interval_record("2026-01-07", "older-<img src=x onerror=window.__otherXss=1>", 20, "synthetic-overflow-b"),
            interval_record("2026-02-04", "older-<img src=x onerror=window.__otherXss=1>", 10, "synthetic-overflow-c"),
            interval_record("2026-02-04", "other", 5, "synthetic-raw-other-b"),
        ]
        with mock.patch("tokens_cli.dashboard_payload.readers.build_session_index", return_value={}), mock.patch(
            "tokens_cli.dashboard_payload.readers.session_title", return_value=""
        ), mock.patch("tokens_cli.dashboard_payload.readers.load_session_summaries", return_value={}):
            overflow_payload = report_dashboard.build_payload(
                overflow_records, since="2026-01-01", until="2026-02-28",
                sources=["claude"], generated_at=datetime(2026, 3, 15, 12, 0),
            )
        cls._overflow_path.write_text(
            report_dashboard.render_dashboard(dashboard_wire.encode_payload(overflow_payload)),
            encoding="utf-8",
        )
        cls._glm_path = Path(cls._tmp.name) / "synthetic-dashboard-glm-pair.html"
        glm_records = overflow_records + [
            interval_record("2026-02-05", "glm-5.3", 11, "synthetic-glm-a"),
            interval_record("2026-02-05", "glm-5.3-flash", 13, "synthetic-glm-b"),
        ]
        for record in glm_records[-2:]:
            quarter = record["total"] // 4
            parts = [record["total"] - 2 * quarter, quarter, quarter, 0, 0]
            record.update(input=parts[0], output=parts[1], cache_read=parts[2])
            record["billing"] = {"v": 1, "uncertain": False, "parts": parts}
        with mock.patch("tokens_cli.dashboard_payload.readers.build_session_index", return_value={}), mock.patch(
            "tokens_cli.dashboard_payload.readers.session_title", return_value=""
        ), mock.patch("tokens_cli.dashboard_payload.readers.load_session_summaries", return_value={}):
            glm_payload = report_dashboard.build_payload(
                glm_records, since="2026-01-01", until="2026-02-28",
                sources=["claude"], generated_at=datetime(2026, 3, 15, 12, 0),
            )
        cls._glm_path.write_text(
            report_dashboard.render_dashboard(dashboard_wire.encode_payload(glm_payload)),
            encoding="utf-8",
        )
        cls._visible_other_path = Path(cls._tmp.name) / "synthetic-visible-other.html"
        with mock.patch("tokens_cli.dashboard_payload.readers.build_session_index", return_value={}), mock.patch(
            "tokens_cli.dashboard_payload.readers.session_title", return_value=""
        ), mock.patch("tokens_cli.dashboard_payload.readers.load_session_summaries", return_value={}):
            visible_payload = report_dashboard.build_payload(
                overflow_records + [
                    interval_record("2026-01-07", "overflow-small", 13, "synthetic-flash-a"),
                    interval_record("2026-02-04", "overflow-small", 7, "synthetic-flash-b"),
                ], since="2026-01-01", until="2026-02-28",
                sources=["claude"], generated_at=datetime(2026, 3, 15, 12, 0),
            )
        cls._visible_other_path.write_text(
            report_dashboard.render_dashboard(dashboard_wire.encode_payload(visible_payload)),
            encoding="utf-8",
        )
        untimed_records = overflow_records + [{
            **interval_record("2026-02-04", "older-<img src=x onerror=window.__otherXss=1>",
                              50, "synthetic-untimed"),
            "ts": "invalid-timestamp",
        }]
        with mock.patch("tokens_cli.dashboard_payload.readers.build_session_index", return_value={}), mock.patch(
            "tokens_cli.dashboard_payload.readers.session_title", return_value=""
        ), mock.patch("tokens_cli.dashboard_payload.readers.load_session_summaries", return_value={}):
            untimed_payload = report_dashboard.build_payload(
                untimed_records, since="2026-01-01", until="2026-02-28",
                sources=["claude"], generated_at=datetime(2026, 2, 15, 12, 0),
            )
        cls._untimed_overflow_path = Path(cls._tmp.name) / "synthetic-dashboard-untimed-other.html"
        cls._untimed_overflow_path.write_text(
            report_dashboard.render_dashboard(dashboard_wire.encode_payload(untimed_payload)),
            encoding="utf-8",
        )
        # Synthetic fixture with an historical and a current Sol backend, both
        # heavily used, plus low-usage legacy models that overflow into Other.
        cls._sol_path = Path(cls._tmp.name) / "synthetic-dashboard-sol.html"
        # A single unbreakable backend identity longer than any viewport column:
        # 38 characters with no hyphen break opportunity, so it can only stay put
        # if the legend lets the name span shrink and wrap.
        cls._long_backend_name = "claude_opus_4_6_very_long_backend_name"
        sol_records = [
            interval_record("2026-05-01", "gpt-6-sol", 300, "synthetic-sol-old"),
            # Second-heaviest so it lands in the right-hand legend column, where a
            # spill past the button would push the document wider than 390px.
            interval_record(
                "2026-05-10", cls._long_backend_name, 280, "synthetic-sol-long"
            ),
            interval_record("2026-05-09", "gpt-6.1-sol", 250, "synthetic-sol-new"),
        ] + [
            interval_record(
                f"2026-05-{index + 2:02d}", f"legacy-model-{index}", 20 - index,
                f"synthetic-sol-legacy-{index}",
            )
            for index in range(7)
        ]
        with mock.patch(
            "tokens_cli.dashboard_payload.readers.build_session_index", return_value={}
        ), mock.patch(
            "tokens_cli.dashboard_payload.readers.session_title", return_value=""
        ), mock.patch(
            "tokens_cli.dashboard_payload.readers.load_session_summaries", return_value={}
        ):
            sol_payload = report_dashboard.build_payload(
                sol_records, since="2026-05-01", until="2026-05-31",
                sources=["claude"], generated_at=datetime(2026, 6, 15, 12, 0),
            )
        cls._sol_path.write_text(
            report_dashboard.render_dashboard(dashboard_wire.encode_payload(sol_payload)),
            encoding="utf-8",
        )
        # High-volume fixture: 1000 sessions across two long-named projects and two
        # models. Session labels are blank, so the destinations module exercises its
        # Untitled fallback, pagination remainder and lazy full-set table.
        volume_records = []
        for index in range(1000):
            day = 1 + (index % 28)
            model = "model-a" if index % 3 else "model-b"
            cwd = (
                "/synthetic/volume-long-project-name-alpha"
                if index % 2 == 0
                else "/synthetic/volume-long-project-name-beta"
            )
            volume_records.append({
                "source": "claude",
                "ts": f"2026-08-{day:02d}T09:00:00+08:00",
                "date": f"2026-08-{day:02d}",
                "model": model,
                "input": 10 + (index % 7),
                "output": 5,
                "cache_read": 2,
                "cache_write": 0,
                "total": 20 + (index % 40),
                "session": f"synthetic-volume-{index:04d}",
                "cwd": cwd,
            })
        with mock.patch(
            "tokens_cli.dashboard_payload.readers.build_session_index", return_value={}
        ), mock.patch(
            "tokens_cli.dashboard_payload.readers.session_title", return_value=""
        ), mock.patch(
            "tokens_cli.dashboard_payload.readers.load_session_summaries", return_value={}
        ):
            volume_payload = report_dashboard.build_payload(
                volume_records, since="2026-08-01", until="2026-08-31",
                sources=["claude"], generated_at=datetime(2026, 9, 15, 12, 0),
            )
        cls._volume_path = Path(cls._tmp.name) / "synthetic-dashboard-volume.html"
        cls._volume_path.write_text(
            report_dashboard.render_dashboard(dashboard_wire.encode_payload(volume_payload)),
            encoding="utf-8",
        )
        cls._playwright = sync_playwright().start()

        try:
            cls._browser = getattr(cls._playwright, cls.BROWSER).launch(headless=True)
        except Exception as exc:
            cls._playwright.stop()
            cls._tmp.cleanup()
            raise unittest.SkipTest(f"{cls.BROWSER} is unavailable: {exc}")

    @classmethod
    def tearDownClass(cls):
        cls._browser.close()
        cls._playwright.stop()
        cls._tmp.cleanup()

    def test_http_docs_and_search_keep_demo_on_preview_origin(self):
        page = self._browser.new_page()
        self.addCleanup(page.close)
        page.set_default_timeout(5000)
        base = "http://localhost:8000/subdir/"
        docs = ROOT / "docs"
        page.route("**/*", lambda route: route.abort())
        page.route(base + "assets/site.js", lambda route: route.fulfill(path=docs / "assets/site.js"))
        for locale, query in (("", ""), ("zh/", "?lang=zh")):
            url = base + locale + "index.html"
            page.route(url, lambda route: route.fulfill(path=docs / locale / "index.html"))
            page.goto(url)
            expected = base + "demo/" + query
            for selector in (".hero-actions .primary", ".demo-button"):
                self.assertEqual(expected, page.locator(selector).evaluate("a => a.href"))
            page.locator("[data-search-trigger]").first.evaluate("b => b.click()")
            page.locator("[data-search-input]").fill("demo")
            self.assertIn(expected, page.locator(".search-result").evaluate_all(
                "links => links.map(a => a.href)"))

    def test_local_report_ignores_demo_language_hint(self):
        page = self._browser.new_page()
        self.addCleanup(page.close)
        page.goto(self._path.as_uri() + "?lang=zh")
        self.assertIsNone(page.locator("html").get_attribute("data-demo-lang"))
        page.evaluate("applyLanguage('zh', false)")
        self.assertNotIn("lang=zh", page.evaluate("portableViewURL()"))

    def test_demo_to_quickstart_in_browser(self):
        from scripts.build_docs_demo import build_docs_demo

        with tempfile.TemporaryDirectory() as tmp:
            demo = build_docs_demo("demo/index.html", Path(tmp))
            page = self._browser.new_page(viewport={"width": 375, "height": 812})
            self.addCleanup(page.close)
            page.set_default_timeout(5000)
            page.goto(demo.as_uri())
            self.assertIn("accounts for", page.locator("#brief-line").inner_text())
            self.assertEqual(4, page.locator("#brief-cards .brief-card").count())
            self.assertNotIn("$0", page.locator("#section-brief").inner_text())
            link = page.locator(".demo-start a:visible")
            self.assertEqual("../getting-started.html#quickstart", link.get_attribute("href"))
            page.locator("#lang-btn").evaluate("(button) => button.click()")
            self.assertEqual("../zh/getting-started.html#quickstart", link.get_attribute("href"))
            self.assertIn("占所选", page.locator("#brief-line").inner_text())
            page.set_viewport_size({"width": 320, "height": 812})
            for language in ("zh", "en"):
                page.evaluate("language => applyLanguage(language, false)", language)
                table = page.get_by_role("table", name=(
                    "每日趋势精确数据" if language == "zh" else "Daily trend exact data"))
                self.assertEqual(4, table.get_by_role("columnheader").count())
                self.assertGreater(table.get_by_role("row").count(), 1)
                self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
            page.evaluate("applyLanguage('zh', false)")
            self.assertIn("lang=zh", page.evaluate("portableViewURL()"))
            self.assertIn("lang=zh", page.url)
            # Translators can change html.lang without using the dashboard control.
            page.evaluate("document.documentElement.lang='en'")
            self.assertEqual("../zh/getting-started.html#quickstart", link.get_attribute("href"))
            # A Chinese entry hint must survive URL normalization without
            # becoming a saved preference or overriding the language button.
            page.evaluate("localStorage.removeItem('tk-lang')")
            page.goto(demo.as_uri() + "?lang=zh")
            page.reload()
            self.assertEqual("../zh/getting-started.html#quickstart", link.get_attribute("href"))
            self.assertIsNone(page.evaluate("localStorage.getItem('tk-lang')"))
            self.assertFalse(page.evaluate("viewParams().has('lang')"))
            self.assertIn("lang=zh", page.evaluate("portableViewURL()"))
            page.locator("#lang-btn").evaluate("(button) => button.click()")
            self.assertNotIn("lang=zh", page.evaluate("portableViewURL()"))
            self.assertNotIn("lang=zh", page.url)
            page.goto(demo.as_uri() + "?lang=zh")
            page.reload()
            self.assertNotIn("lang=zh", page.evaluate("portableViewURL()"))
            self.assertEqual("../getting-started.html#quickstart", link.get_attribute("href"))
            self.assertEqual("en", page.evaluate("localStorage.getItem('tk-lang')"))
            page.add_init_script("""Object.defineProperty(navigator, 'clipboard', {
                value: {writeText: async text => {window.copied = text;}}
            });""")
            for locale in ("", "zh"):
                page.goto((ROOT / "docs" / locale / "getting-started.html").as_uri())
                page.evaluate("document.fonts.ready")
                for width in (320, 390, 375):
                    page.set_viewport_size({"width": width, "height": 812})
                    self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"),
                                    (locale, width))
                panel = page.locator("#quickstart")
                code = panel.locator("pre code")
                for method, executable in (("uv", "tokens"), ("unix", "./run"),
                                           ("win", r".\.venv\Scripts\tokens.exe")):
                    panel.locator("[name=method]").select_option(method)
                    for action, args in (("doctor", "doctor"), ("demo", "demo --open"),
                                         ("serve", "serve --open --port 0")):
                        panel.locator("[name=action]").select_option(action)
                        panel.locator("[name=source]").select_option("codex")
                        text = code.text_content()
                        self.assertIn(f"{executable} {args} --source codex", text)
                        panel.locator("button").click()
                        self.assertEqual(text, page.evaluate("window.copied"))
                        self.assertTrue(panel.evaluate("(el) => el.scrollWidth <= el.clientWidth"))
                panel.locator("[name=source]").select_option("auto")
                self.assertNotIn("--source", code.text_content())
                page.evaluate("""() => {
                    navigator.clipboard.writeText = async () => { throw new Error("denied"); };
                    document.execCommand = () => false;
                }""")
                panel.locator("button").click()
                self.assertEqual(code.text_content(), page.evaluate("window.getSelection().toString()"))

    def new_page(
        self,
        *,
        viewport=None,
        color_scheme="light",
        # Tests read settled numbers and layout; the default page animates KPI
        # counters for 600ms each, so prefer reduced motion unless a test
        # explicitly asks for full motion (it then passes no-preference).
        reduced_motion="reduce",
        freeze_lazy=False,
        path=None,
    ):
        context = self._browser.new_context(
            viewport=viewport or {"width": 1280, "height": 820},
            color_scheme=color_scheme,
            reduced_motion=reduced_motion,
        )
        try:
            page = context.new_page()
            if freeze_lazy:
                page.add_init_script("""
                    class FrozenIntersectionObserver {
                      observe() {}
                      unobserve() {}
                      disconnect() {}
                      takeRecords() { return []; }
                    }
                    window.IntersectionObserver=FrozenIntersectionObserver;
                """)
            page_errors = []
            console_errors = []
            page.on("pageerror", lambda error: page_errors.append(str(error)))
            page.on(
                "console",
                lambda message: console_errors.append(message.text)
                if message.type == "error"
                else None,
            )
            target = path or self._path
            uri = (target if isinstance(target, str) and "://" in target
                   else Path(target).resolve().as_uri())
            page.goto(uri, wait_until="load")
            # Deep-dive sections default to collapsed for real users.  The
            # existing runtime assertions inspect those sections directly, so
            # tests open them up first (the collapse behavior itself is covered
            # by dedicated tests that reset the state explicitly).
            page.evaluate("() => { if (typeof setDigAll === 'function') setDigAll(true); }")
            return context, page, page_errors, console_errors
        except BaseException:
            try:
                context.close()
            except BaseException:
                pass  # Preserve the initialization error if cleanup also fails.
            raise

    def wait_for_flow(self, page):
        page.locator("#section-flow").scroll_into_view_if_needed()
        page.wait_for_function(
            "document.querySelectorAll('#flow-map .dest-project').length > 0 && "
            "document.querySelectorAll('#flow-map .dest-session').length > 0"
        )

    def force_flow_error(self, page):
        return page.evaluate("""
            () => {
              const svg=document.getElementById('flow-map');
              window.__detachedFlowMap=svg;
              svg.remove();
              return renderLazy('flow',true);
            }
        """)

    def restore_flow_map(self, page):
        page.evaluate("""
            () => {
              const panel=document.getElementById('flow-panel');
              panel.parentNode.insertBefore(window.__detachedFlowMap, panel);
            }
        """)

    def test_overview_reading_order_starts_with_scope_and_usage(self):
        context, page, page_errors, console_errors = self.new_page()
        try:
            order = page.evaluate("""() => {
              const ids=['section-scope','section-overview','section-trend','section-daily-models','section-cost'];
              return ids.map(id=>({id,top:document.getElementById(id)?.offsetTop??-1}));
            }""")
            self.assertTrue(all(item["top"] >= 0 for item in order))
            self.assertEqual(sorted(item["top"] for item in order), [item["top"] for item in order])
            self.assertEqual("section-scope", page.locator(".section-links button").first.get_attribute("data-target"))
            self.assertEqual([], page_errors + console_errors)
        finally:
            context.close()

    def test_dominant_model_shift_badge_reports_change(self):
        context, page, page_errors, console_errors = self.new_page()
        try:
            # 主 fixture：07-01 主力 model-b(150) → 07-02 主力 model-a(200)
            page.evaluate("setGran('day')")
            page.wait_for_function("()=>state.gran==='day'")
            badge = page.locator("#k-dom-shift")
            self.assertTrue(badge.is_visible())
            text = badge.inner_text()
            self.assertIn("model-b", text)
            self.assertIn("model-a", text)
            self.assertEqual([], page_errors + console_errors)
        finally:
            context.close()

    def test_dominant_model_shift_badge_hidden_when_same(self):
        context, page, page_errors, console_errors = self.new_page(path=self._interval_path)
        try:
            # interval fixture：最后两个完整月 05/06 主力同为 model-b
            badge = page.locator("#k-dom-shift")
            self.assertFalse(badge.is_visible())
            self.assertEqual([], page_errors + console_errors)
        finally:
            context.close()

    def test_view_summary_copy_button_produces_text(self):
        context, page, page_errors, console_errors = self.new_page()
        try:
            summary = page.evaluate("viewSummaryText()")
            self.assertIn("总", summary)
            self.assertIn("主力", summary)
            self.assertIn("model-a", summary)
            self.assertEqual(1, page.locator("#view-summary-copy").count())
            page.evaluate("applyLanguage('en',false)")
            self.assertIn("Copy text summary", page.locator("#view-summary-copy").inner_text())
            self.assertEqual([], page_errors + console_errors)
        finally:
            context.close()

    def test_view_summary_includes_delta_on_day_granularity(self):
        context, page, page_errors, console_errors = self.new_page()
        try:
            page.evaluate("setGran('day')")
            page.wait_for_function("()=>state.gran==='day'")
            summary = page.evaluate("viewSummaryText()")
            self.assertIn("环比", summary)
            self.assertEqual([], page_errors + console_errors)
        finally:
            context.close()

    def test_dominant_model_card_shows_share(self):
        context, page, page_errors, console_errors = self.new_page()
        try:
            # 主 fixture：model-a 300 / 450 = 66.7%
            self.assertEqual("66.7%", page.locator("#k-dom-share").inner_text())
            self.assertIn("66.7%", page.locator("#k-dom-share-fill").get_attribute("style"))
            self.assertEqual([], page_errors + console_errors)
        finally:
            context.close()

    def test_delta_label_is_english_in_english_mode(self):
        context, page, page_errors, console_errors = self.new_page()
        try:
            page.evaluate("setGran('day')")
            page.wait_for_function("()=>state.gran==='day'")
            page.evaluate("applyLanguage('en',false)")
            delta = page.locator("#k-delta").inner_text()
            self.assertIn("vs prior period", delta)
            self.assertNotIn("环比", delta)
            self.assertEqual([], page_errors + console_errors)
        finally:
            context.close()

    def test_delta_title_shows_exact_prior_and_current(self):
        context, page, page_errors, console_errors = self.new_page()
        try:
            page.evaluate("setGran('day')")
            page.wait_for_function("()=>state.gran==='day'")
            title = page.locator("#k-delta").get_attribute("title")
            self.assertIn("250", title)
            self.assertIn("200", title)
            self.assertEqual([], page_errors + console_errors)
        finally:
            context.close()

    def test_delta_tracks_value_for_flash(self):
        context, page, page_errors, console_errors = self.new_page()
        try:
            page.evaluate("setGran('day')")
            page.wait_for_function("()=>state.gran==='day'")
            value = page.evaluate("document.getElementById('k-delta').__deltaValue")
            self.assertIsNotNone(value)
            self.assertEqual([], page_errors + console_errors)
        finally:
            context.close()

    VALUE_ROWS = """() => {
      DATA.outcomes.models=[
        {model:'deepseek-v4.1-flash',sessions:12,cost:120.5,settled_cost:100,commits:30.5,
         added:5000,surviving:4000,pending_added:500,rework_tax:3,retained_per_dollar:40,low_sample:false},
        {model:'gemini-2.5-pro',sessions:2,cost:10,settled_cost:0,commits:0,added:0,
         surviving:0,pending_added:0,rework_tax:0,retained_per_dollar:0,low_sample:true}];
      DATA.outcomes.sources=[
        {source:'claude',sessions:20,cost:130.5,settled_cost:120,commits:40,added:6000,
         surviving:4500,pending_added:600,rework_tax:4,retained_per_dollar:37.5,low_sample:false},
        {source:'gemini',sessions:2,cost:9,settled_cost:0,commits:0,added:0,surviving:0,
         pending_added:0,rework_tax:0,retained_per_dollar:0,low_sample:true}];
      lazyState.value=Object.assign({},lazyState.value,{visible:true,rendered:true});
      renderValueComparison();
      return {rows:document.querySelectorAll('#value-tbody tr').length,
              text:document.getElementById('value-tbody').innerText,
              note:document.getElementById('value-note').textContent};
    }"""

    def test_value_comparison_table_shows_low_sample_dashes_and_toggles(self):
        context, page, page_errors, console_errors = self.new_page()
        try:
            info = page.evaluate(self.VALUE_ROWS)
            self.assertEqual(2, info["rows"])
            self.assertIn("deepseek-v4.1-flash", info["text"])
            self.assertIn("样本少", info["text"])
            # The unsettled row keeps its spend but shows no ratio.
            last = page.locator("#value-tbody tr").nth(1).inner_text()
            self.assertIn("—", last)
            self.assertIn("排名", info["note"])
            page.locator("[data-value-mode=source]").click()
            text = page.locator("#value-tbody").inner_text()
            self.assertIn("Claude", text)
            self.assertIn("样本少", text)
            page.evaluate("() => applyLanguage('en')")
            page.evaluate(self.VALUE_ROWS)
            text = page.locator("#value-tbody").inner_text()
            self.assertIn("low sample", text)
            self.assertIn("Name", page.locator("#value-thead").inner_text())
            self.assertIn("Kept / $1", page.locator("#value-thead").inner_text())
            page.evaluate("() => applyTheme('dark')")
            self.assertEqual(2, page.locator("#value-tbody tr").count())
            self.assertEqual([], page_errors + console_errors)
        finally:
            context.close()

    def test_value_comparison_lists_merged_spellings_on_hover(self):
        context, page, page_errors, console_errors = self.new_page()
        try:
            page.evaluate("""() => {
              DATA.outcomes.models=[
                {model:'glm-5.3-flash',aliases:['zhipu/glm-5.3-flash'],sessions:4,cost:5,
                 settled_cost:5,commits:2,added:100,surviving:80,pending_added:0,
                 rework_tax:0,retained_per_dollar:16,low_sample:false},
                {model:'gemini-2.5-pro',sessions:3,cost:4,settled_cost:4,commits:1,
                 added:50,surviving:40,pending_added:0,rework_tax:0,
                 retained_per_dollar:10,low_sample:false}];
              lazyState.value=Object.assign({},lazyState.value,{visible:true,rendered:true});
              renderValueComparison();
            }""")
            first = page.locator("#value-tbody tr").nth(0).locator("td").nth(0)
            self.assertIn("zhipu/glm-5.3-flash", first.get_attribute("title"))
            self.assertIn("+1", first.inner_text())
            # rows without aliases (older payloads) render unchanged
            second = page.locator("#value-tbody tr").nth(1).locator("td").nth(0)
            self.assertNotIn("+", second.inner_text())
            page.evaluate("() => applyLanguage('en')")
            page.evaluate("() => renderValueComparison()")
            title = page.locator("#value-tbody tr").nth(0).locator("td").nth(0).get_attribute("title")
            self.assertIn("other spellings", title)
            self.assertEqual([], page_errors + console_errors)
        finally:
            context.close()

    def test_brief_names_best_value_only_with_two_ranked_models(self):
        context, page, page_errors, console_errors = self.new_page()
        try:
            phrase = page.evaluate("""() => {
              const two={status:'ok',days:[],models:[
                {model:'alpha',low_sample:false,retained_per_dollar:12.34,cost:10},
                {model:'beta',low_sample:false,retained_per_dollar:5,cost:9}],sources:[]};
              const one={status:'ok',days:[],models:[
                {model:'alpha',low_sample:false,retained_per_dollar:12.34,cost:10},
                {model:'beta',low_sample:true,retained_per_dollar:99,cost:9}],sources:[]};
              return {withTwo:briefSentence(true,two,{sessions:2},'2026-07-02'),
                      withOne:briefSentence(true,one,{sessions:2},'2026-07-02')};
            }""")
            self.assertIn("Best value this week: alpha (12.3 retained lines per $1)", phrase["withTwo"])
            self.assertNotIn("Best value", phrase["withOne"])
            zh = page.evaluate("""() => briefSentence(false,{status:'ok',days:[],models:[
                {model:'alpha',low_sample:false,retained_per_dollar:12.34,cost:10},
                {model:'beta',low_sample:false,retained_per_dollar:5,cost:9}],sources:[]},{sessions:2},'2026-07-02')""")
            self.assertIn("本周最划算：alpha（每 $1 留存 12.3 行）", zh)
            self.assertEqual([], page_errors + console_errors)
        finally:
            context.close()

    TASK_BLOCK = """() => {
      const task={id:'T1',agent:'opencode',status:'done',merged:true,
        rework_count:1,cost:8.5,tokens:1000000,segments:2,matched_segments:2,title:'Build thing'};
      DATA.outcomes.tasks={schema:1,available:true,loading:false,
        generated_at:'2026-09-24T12:00:00+08:00',timezone:'Asia/Shanghai',repos:1,
        evidence:{worktree:3,command:1,time_window:2},
        agents:[{agent:'opencode',tasks:5,merged_tasks:4,avg_cost_merged:8.5,
          median_cost_merged:2.1,rework_rate:0.2,avg_tokens:1000000,
          avg_rework:0.4,unmatched_tasks:1}],
        tasks:[task],top_tasks:[task],reasons:{}};
      renderTaskCost();
      return {hidden:document.getElementById('section-tasks').hidden,
        loading:document.getElementById('task-loading').innerText,
        table:document.getElementById('task-tbody').innerText,
        top:document.getElementById('task-top').innerText,
        foot:document.getElementById('task-foot').innerText};
    }"""

    def test_task_cost_section_renders_agent_top_and_evidence(self):
        context, page, page_errors, console_errors = self.new_page()
        try:
            info = page.evaluate(self.TASK_BLOCK)
            self.assertFalse(info["hidden"])
            self.assertEqual("", info["loading"])
            self.assertIn("opencode", info["table"])
            self.assertIn("8.5", info["table"])
            self.assertIn("Build thing", info["top"])
            self.assertIn("worktree 3", info["foot"])
            self.assertIn("time_window 2", info["foot"])
            loading = page.evaluate("""() => {DATA.outcomes.tasks.available=false;
              DATA.outcomes.tasks.loading=true;renderTaskCost();
              return {hidden:document.getElementById('section-tasks').hidden,
                      loading:document.getElementById('task-loading').innerText};}""")
            self.assertTrue(loading["hidden"] is False)
            self.assertIn("atb", loading["loading"])
            page.evaluate("() => applyLanguage('en')")
            page.evaluate("""() => {DATA.outcomes.tasks.available=true;
              DATA.outcomes.tasks.loading=false;renderTaskCost();}""")
            text = page.locator("#task-tbody").inner_text()
            self.assertIn("Merged", page.locator("#task-thead").inner_text())
            self.assertIn("Avg spend", page.locator("#task-thead").inner_text())
            self.assertIn("From agent-taskboard", page.locator("#task-foot").inner_text())
            anon = page.evaluate("""() => {delete DATA.outcomes.tasks.tasks[0].title;
              delete DATA.outcomes.tasks.top_tasks[0].title;renderTaskCost();
              return {top:document.getElementById('task-top').innerText};}""")
            self.assertNotIn("Build thing", anon["top"])
            self.assertIn("T1", anon["top"])
            empty = page.evaluate("() => {DATA.outcomes.tasks=null;renderTaskCost();return document.getElementById('section-tasks').hidden;}")
            self.assertTrue(empty)
            self.assertEqual([], page_errors + console_errors)
        finally:
            context.close()

    def test_task_brief_tip_needs_three_merged_tasks(self):
        context, page, page_errors, console_errors = self.new_page()
        try:
            phrase = page.evaluate("""() => {
              const base={schema:1,available:true,loading:false,
                generated_at:'2026-09-24T12:00:00+08:00',timezone:'Asia/Shanghai',repos:1,
                evidence:{worktree:3,command:0,time_window:0},tasks:[],top_tasks:[],reasons:{}};
              DATA.outcomes.tasks=Object.assign({},base,{agents:[
                {agent:'alpha',tasks:3,merged_tasks:2,avg_cost_merged:3,median_cost_merged:3,
                 rework_rate:0.3,avg_tokens:1,avg_rework:0.9,unmatched_tasks:0},
                {agent:'beta',tasks:2,merged_tasks:1,avg_cost_merged:5,median_cost_merged:5,
                 rework_rate:0.5,avg_tokens:1,avg_rework:1.2,unmatched_tasks:0}]});
              const ok=briefTaskTip(true);
              DATA.outcomes.tasks.agents[0].merged_tasks=1;
              DATA.outcomes.tasks.agents[1].merged_tasks=0;
              return {ok,no:briefTaskTip(true)};
            }""")
            self.assertIn("Watch: beta", phrase["ok"])
            self.assertIn("average 1.2 reworks", phrase["ok"])
            self.assertIsNone(phrase["no"])
            zh = page.evaluate("""() => {DATA.outcomes.tasks.agents[0].merged_tasks=2;
              DATA.outcomes.tasks.agents[1].merged_tasks=1;return briefTaskTip(false);}""")
            self.assertIn("关注：beta", zh)
            self.assertEqual([], page_errors + console_errors)
        finally:
            context.close()

    def test_source_states_distinguish_configured_from_observed_and_legacy_dates(self):
        context, page, page_errors, console_errors = self.new_page()
        try:
            page.evaluate("""() => {
              DATA.source=['claude','codex'];
              DATA.provenance.sources={claude:{records:3,total:200,first_day:'2026-07-01',last_day:'2026-07-03'}};
              renderSnapshotMeta();renderProvenance();
            }""")
            self.assertEqual("read", page.locator('#prov-sources [data-source="claude"]').get_attribute("data-source-state"))
            self.assertEqual("empty", page.locator('#prov-sources [data-source="codex"]').get_attribute("data-source-state"))
            self.assertEqual("disabled", page.locator('#prov-sources [data-source="gemini"]').get_attribute("data-source-state"))
            self.assertIn("2026-07-03", page.locator('#prov-sources [data-source="claude"]').inner_text())
            self.assertNotIn("200", page.locator("#source-coverage").inner_text())
            page.evaluate("""() => {
              delete DATA.provenance.sources.claude.first_day;
              delete DATA.provenance.sources.claude.last_day;
              renderProvenance();
            }""")
            self.assertNotIn("undefined", page.locator("#prov-sources").inner_text())
            page.evaluate("applyLanguage('en',false)")
            self.assertIn("Date unknown", page.locator('#prov-sources [data-source="claude"]').inner_text())
            self.assertIn("Not enabled", page.locator('#prov-sources [data-source="gemini"]').inner_text())
            self.assertEqual([], page_errors + console_errors)
        finally:
            context.close()

    def test_top_briefing_sentence_cards_and_caliber_titles(self):
        context, page, page_errors, console_errors = self.new_page()
        try:
            line = page.locator("#brief-line").inner_text()
            self.assertTrue(line.strip())
            self.assertIn("BRIEF", page.locator("#brief-k").inner_text())
            cards = page.locator(".brief-card")
            self.assertEqual(4, cards.count())
            for index in range(4):
                card = cards.nth(index)
                title = card.get_attribute("title") or ""
                self.assertTrue(title.strip(), f"card {index} lacks a caliber title")
            self.assertEqual(4, page.locator(".brief-card .bc-label").count())
            self.assertIn("每 $1 留存行", page.locator(".brief-card").first.inner_text())
            page.evaluate("applyLanguage('en',false)")
            self.assertIn("TODAY", page.locator("#brief-k").inner_text())
            self.assertIn("Retained lines per $1",
                          page.locator(".brief-card").first.inner_text())
            english = page.locator("#section-brief").inner_text()
            for cjk in ("留存行", "返工税", "订阅回本", "缓存命中"):
                self.assertNotIn(cjk, english)
            page.evaluate("applyLanguage('zh',false)")
            self.assertIn("每 $1 留存行", page.locator(".brief-card").first.inner_text())
            self.assertEqual([], page_errors)
            self.assertEqual([], console_errors)
        finally:
            context.close()

    def test_top_briefing_partial_and_unavailable_degrade_without_errors(self):
        context, page, page_errors, console_errors = self.new_page()
        try:
            page.evaluate("""() => {
              DATA.outcomes.status='partial';
              DATA.outcomes.reasons={blame_timeout:2, no_repo:82, unestimated_cost:3};
              renderBrief();
            }""")
            status = page.locator("#brief-status")
            self.assertFalse(status.is_hidden())
            text = status.inner_text()
            self.assertIn("数据不完整", text)
            self.assertIn("个别文件读取超时", text)
            self.assertIn("（2）", text)
            page.evaluate("applyLanguage('en',false)")
            en = page.locator("#brief-status").inner_text()
            self.assertIn("Partial data", en)
            self.assertIn("some file reads timed out", en)
            page.evaluate("""() => {
              DATA.outcomes.status='unavailable';
              renderBrief();
            }""")
            unavailable = page.locator("#section-brief").inner_text()
            self.assertIn("No git repository detected", unavailable)
            self.assertIn("no git repository detected", page.locator(".brief-card").first.inner_text())
            self.assertEqual(4, page.locator(".brief-card").count())
            page.evaluate("applyLanguage('zh',false)")
            self.assertIn("未检测到 git 仓库", page.locator("#section-brief").inner_text())
            self.assertEqual([], page_errors)
            self.assertEqual([], console_errors)
        finally:
            context.close()

    def test_top_briefing_sentence_variants_for_commits_and_empty_weeks(self):
        context, page, page_errors, console_errors = self.new_page()
        try:
            page.evaluate("""() => {
              const today=String(DATA.calendar_day||DATA.generated||'').slice(0,10);
              DATA.outcomes.status='ok';
              DATA.outcomes.reasons={};
              DATA.outcomes.totals.sessions=3;
              DATA.outcomes.totals.commits=3;
              DATA.outcomes.days=[{day:today,commits:3,added:120,deleted:4,surviving:0,
                                   no_session:0,pending_added:120}];
              DATA.outcomes.projects=[{project:'/repo/a',repo:true,sessions:1,commits:3,
                                       tokens:1000,cost:2,added:120,deleted:4,surviving:9,
                                       rework_tax:0}];
              DATA.outcomes.no_commit_sessions=[{session:'s-1',project:'/repo/b',repo:true,
                                                 cost:1.5,tokens:800,duration_min:120}];
              renderBrief();
            }""")
            zh = page.locator("#brief-line").inner_text()
            self.assertIn("3 个提交", zh)
            self.assertIn("120 行新增", zh)
            self.assertIn("/repo/a", zh)
            self.assertIn("2 小时", zh)
            page.evaluate("applyLanguage('en',false)")
            en = page.locator("#brief-line").inner_text()
            self.assertIn("3 commits", en)
            self.assertIn("120 added lines", en)
            # A day with no commit but commits in the last seven days.
            page.evaluate("""() => {
              const today=String(DATA.calendar_day||DATA.generated||'').slice(0,10);
              DATA.outcomes.days=[{day:today,commits:0,added:0,deleted:0,surviving:0,
                                   no_session:0,pending_added:0},
                                  {day:(new Date(today+'T00:00:00')?today:today),commits:0,
                                   added:0,deleted:0,surviving:0,no_session:0,pending_added:0}];
              DATA.outcomes.projects=[];
              DATA.outcomes.no_commit_sessions=[];
              renderBrief();
            }""")
            quiet = page.locator("#brief-line").inner_text()
            self.assertIn("has not turned into a commit yet", quiet)
            page.evaluate("applyLanguage('zh',false)")
            self.assertIn("还没有换来提交", page.locator("#brief-line").inner_text())
            self.assertEqual([], page_errors)
            self.assertEqual([], console_errors)
        finally:
            context.close()

    def test_top_briefing_tips_are_capped_and_sorted_by_amount(self):
        context, page, page_errors, console_errors = self.new_page()
        try:
            page.evaluate("""() => {
              DATA.outcomes.status='ok';
              DATA.outcomes.reasons={};
              DATA.outcomes.no_commit_sessions=[{session:'s-1',project:'/repo/b',repo:true,
                                                 cost:9.5,tokens:900,duration_min:240}];
              renderBrief();
            }""")
            tips = page.locator("#brief-tips .brief-tip")
            self.assertLessEqual(tips.count(), 3)
            self.assertGreaterEqual(tips.count(), 1)
            tags = [tips.nth(i).locator(".tip-tag").inner_text() for i in range(tips.count())]
            for tag in tags:
                self.assertTrue(tag.startswith("可省约") or tag == "关注", tag)
            amounts = []
            for i, tag in enumerate(tags):
                if tag.startswith("可省约"):
                    amounts.append(float(tag.replace("可省约 $", "").replace(",", "")))
            self.assertEqual(sorted(amounts, reverse=True), amounts,
                             "saving tips must be ordered by amount")
            if amounts:
                self.assertTrue(tags[0].startswith("可省约"))
            page.evaluate("applyLanguage('en',false)")
            en_tags = [page.locator("#brief-tips .tip-tag").nth(i).inner_text()
                       for i in range(page.locator("#brief-tips .tip-tag").count())]
            for tag in en_tags:
                self.assertTrue(tag.startswith("can save") or tag == "watch", tag)
            self.assertEqual([], page_errors)
            self.assertEqual([], console_errors)
        finally:
            context.close()

    def test_top_briefing_recent_week_reports_added_lines_not_pending_survival(self):
        context, page, page_errors, console_errors = self.new_page()
        try:
            page.evaluate("""() => {
              const today=String(DATA.calendar_day||DATA.generated||'').slice(0,10);
              DATA.outcomes.status='ok';
              DATA.outcomes.reasons={};
              DATA.outcomes.totals.sessions=2;
              DATA.outcomes.days=[
                {day:today,commits:0,added:0,deleted:0,surviving:0,no_session:0,pending_added:0},
                {day:briefDayIso(today,-1),commits:3,added:120,deleted:4,surviving:0,
                 no_session:0,pending_added:120},
              ];
              DATA.outcomes.projects=[];
              DATA.outcomes.no_commit_sessions=[];
              renderBrief();
            }""")
            zh = page.locator("#brief-line").inner_text()
            # Survival needs commits to be 7 days old; a 0 for the last seven
            # days is true by definition and would read as "no output".
            self.assertNotIn("留存 0 行", zh)
            self.assertIn("新增 120 行", zh)
            self.assertIn("满 7 天后再计留存", zh)
            page.evaluate("applyLanguage('en',false)")
            en = page.locator("#brief-line").inner_text()
            self.assertNotIn("0 surviving lines", en)
            self.assertIn("120 added lines", en)
            self.assertIn("7 days old", en)
            self.assertEqual([], page_errors)
            self.assertEqual([], console_errors)
        finally:
            context.close()

    def test_top_briefing_is_visible_in_the_first_screen(self):
        context, page, page_errors, console_errors = self.new_page(
            viewport={"width": 1280, "height": 900}
        )
        try:
            page.wait_for_function(
                "() => document.querySelectorAll('.brief-card').length > 0"
            )
            box = page.evaluate("""() => {
              const brief=document.getElementById('section-brief').getBoundingClientRect();
              const cards=document.getElementById('brief-cards').getBoundingClientRect();
              return {top:brief.top, cardsBottom:cards.bottom, height:innerHeight};
            }""")
            self.assertLess(box["top"], 300,
                            "the briefing must sit directly under the header")
            self.assertLessEqual(box["cardsBottom"], box["height"],
                                 "the four metric cards must fit in the first screen")
            self.assertEqual(4, page.locator(".brief-card").count())
            self.assertEqual([], page_errors)
            self.assertEqual([], console_errors)
        finally:
            context.close()

    def test_deep_dive_sections_collapse_open_on_dock_and_remember(self):
        context, page, page_errors, console_errors = self.new_page()
        try:
            # Start collapsed (the test helper opened everything up front).
            page.evaluate("setDigAll(false)")
            page.wait_for_function(
                "() => document.querySelectorAll('section.dig.dig-collapsed').length > 5"
            )
            self.assertGreater(page.locator("section.dig.dig-collapsed").count(), 5)
            self.assertEqual(0, page.locator("#section-trend:not(.dig-collapsed)").count())
            self.assertTrue(page.locator("#section-trend .dig-chev").inner_text() in ("▸", "▾"))
            # Clicking the heading expands it and flips aria-expanded.
            page.locator("#section-trend .dig-h2").click()
            page.wait_for_function(
                "() => !document.getElementById('section-trend').classList.contains('dig-collapsed')"
            )
            self.assertEqual(0, page.locator("#section-trend.dig-collapsed").count())
            self.assertEqual("true", page.locator("#section-trend .dig-toggle")
                             .get_attribute("aria-expanded"))
            # The dock opens a collapsed section before scrolling to it.
            page.locator('#section-dock button[data-target="section-cost"]').click()
            page.wait_for_function(
                "() => !document.getElementById('section-cost').classList.contains('dig-collapsed')"
            )
            self.assertEqual(0, page.locator("#section-cost.dig-collapsed").count())
            # Collapse again, reload the same page, and the state is remembered.
            page.evaluate("setDigAll(false)")
            page.wait_for_function(
                "() => document.querySelectorAll('section.dig.dig-collapsed').length > 5"
            )
            page.reload(wait_until="load")
            page.wait_for_function(
                "() => document.querySelectorAll('section.dig.dig-collapsed').length > 5"
            )
            self.assertGreater(page.locator("section.dig.dig-collapsed").count(), 5)
            self.assertEqual([], page_errors)
            self.assertEqual([], console_errors)
        finally:
            context.close()

    def test_provenance_reports_skipped_files_in_both_languages(self):
        context, page, page_errors, console_errors = self.new_page()
        try:
            page.evaluate("""() => {
              DATA.provenance.skipped={
                antigravity:{parse_error:1},
                opencode:{read_failed:2,parse_error:1},
              };
              renderProvenance();
            }""")
            text = page.locator("#prov-sources").inner_text()
            self.assertIn("Antigravity", text)
            self.assertIn("1 个文件解析失败", text)
            self.assertIn("OpenCode", text)
            self.assertIn("2 个文件读取失败", text)
            self.assertIn("跳过文件", text)
            page.evaluate("applyLanguage('en',false)")
            text = page.locator("#prov-sources").inner_text()
            self.assertIn("1 file failed to parse", text)
            self.assertIn("2 files could not be read", text)
            self.assertIn("Skipped files", text)
            page.evaluate("""() => {
              DATA.provenance.skipped={gemini:{partial_records:3}};
              renderProvenance();
            }""")
            text = page.locator("#prov-sources").inner_text()
            self.assertIn("Gemini", text)
            self.assertIn("3 records could not be parsed and were ignored", text)
            self.assertIn("Unparsed records", text)
            page.evaluate("applyLanguage('zh',false)")
            text = page.locator("#prov-sources").inner_text()
            self.assertIn("Gemini", text)
            self.assertIn("3 条记录无法解析，已忽略", text)
            self.assertIn("无法解析的记录", text)
            page.evaluate("DATA.provenance.skipped={};renderProvenance()")
            self.assertNotIn("Skipped files", page.locator("#prov-sources").inner_text())
            self.assertNotIn("跳过文件", page.locator("#prov-sources").inner_text())
            self.assertEqual([], page_errors)
            self.assertEqual([], console_errors)
        finally:
            context.close()

    def test_command_palette_treats_model_names_as_text(self):
        context, page, page_errors, console_errors = self.new_page(
            path=self._malicious_path
        )
        try:
            page.evaluate("openPalette()")
            model_name = "<img src=x onerror=window.__paletteXss=1>"
            palette = page.locator("#palette-list")
            self.assertIn(model_name, palette.inner_text())
            self.assertEqual(0, palette.locator("img").count())
            self.assertIsNone(page.evaluate("window.__paletteXss"))
            self.assertEqual([], page_errors)
            self.assertEqual([], console_errors)
        finally:
            context.close()

    def test_flow_is_visible_and_preserves_full_titles(self):
        context, page, page_errors, console_errors = self.new_page()
        try:
            self.wait_for_flow(page)
            state = page.evaluate("""
                () => {
                  const section=document.getElementById('section-flow');
                  const grid=document.getElementById('flow-map');
                  const proj=grid.querySelector('.dest-project-name');
                  return {
                    sectionDisplay:getComputedStyle(section).display,
                    pending:section.classList.contains('lazy-pending'),
                    error:!!section.querySelector('.lazy-error-state'),
                    ariaBusy:section.getAttribute('aria-busy'),
                    projects:grid.querySelectorAll('.dest-project').length,
                    sessions:grid.querySelectorAll('.dest-session').length,
                    pager:!!grid.querySelector('.dest-pager'),
                    stats:document.getElementById('flow-stats').textContent,
                    gridWidth:grid.getBoundingClientRect().width,
                    gridVisibility:getComputedStyle(grid).visibility,
                    projectText:proj?proj.textContent:'',
                  };
                }
            """)
            self.assertNotEqual("none", state["sectionDisplay"])
            self.assertFalse(state["pending"])
            self.assertFalse(state["error"])
            self.assertEqual("false", state["ariaBusy"])
            self.assertGreater(state["projects"], 0)
            self.assertGreater(state["sessions"], 0)
            self.assertLessEqual(state["sessions"], 12)
            self.assertTrue(state["pager"])
            self.assertGreater(state["gridWidth"], 0)
            self.assertNotEqual("hidden", state["gridVisibility"])
            self.assertIn("个会话", state["stats"])
            self.assertIn("long-running-project-alpha", state["projectText"])
            self.assertNotIn("…", state["projectText"])

            page.evaluate("applyLanguage('en',false)")
            english = page.evaluate("""
                () => ({
                  stats:document.getElementById('flow-stats').textContent,
                  pager:document.querySelector('#flow-map .dest-pagecount').textContent,
                })
            """)
            self.assertIn("sessions", english["stats"])
            self.assertIn("Page", english["pager"])

            page.evaluate("applyLanguage('zh',false)")
            page.evaluate("state.models.clear();renderLazy('flow',true)")
            page.wait_for_function(
                "document.getElementById('flow-stats').textContent.includes('0 个会话')"
            )
            empty = page.evaluate("""
                () => ({
                  stats:document.getElementById('flow-stats').textContent,
                  empty:!!document.querySelector('#flow-map .dest-empty'),
                  sessions:document.querySelectorAll('#flow-map .dest-session').length,
                })
            """)
            self.assertIn("0 个会话", empty["stats"])
            self.assertTrue(empty["empty"])
            self.assertEqual(0, empty["sessions"])
            self.assertEqual([], page_errors)
            self.assertEqual([], console_errors)
        finally:
            context.close()

    def test_lazy_placeholder_is_bilingual_and_hides_after_render(self):
        context, page, page_errors, console_errors = self.new_page(freeze_lazy=True)
        try:
            page.evaluate("applyLanguage('zh',false)")
            state = page.evaluate("""
                () => {
                  const card=document.getElementById('section-flow');
                  const placeholder=card.querySelector(':scope > .lazy-placeholder');
                  return {
                    pending:card.classList.contains('lazy-pending'),
                    text:placeholder.textContent,
                    display:getComputedStyle(placeholder).display,
                  };
                }
            """)
            self.assertTrue(state["pending"])
            self.assertEqual("进入视野后加载", state["text"])
            self.assertEqual("grid", state["display"])

            page.evaluate("applyLanguage('en',false)")
            self.assertEqual(
                "Loads when scrolled into view",
                page.locator("#section-flow > .lazy-placeholder").inner_text(),
            )
            self.assertTrue(page.evaluate("renderLazy('flow',true)"))
            ready = page.evaluate("""
                () => {
                  const card=document.getElementById('section-flow');
                  const placeholder=card.querySelector(':scope > .lazy-placeholder');
                  return {
                    pending:card.classList.contains('lazy-pending'),
                    display:getComputedStyle(placeholder).display,
                    status:lazyState.flow.status,
                  };
                }
            """)
            self.assertFalse(ready["pending"])
            self.assertEqual("none", ready["display"])
            self.assertEqual("ready", ready["status"])
            self.assertEqual([], page_errors)
            self.assertEqual([], console_errors)
        finally:
            context.close()

    def test_flow_survives_theme_and_reduced_motion_changes(self):
        context, page, page_errors, console_errors = self.new_page()
        try:
            self.wait_for_flow(page)
            for theme in ("light", "dark", "auto"):
                with self.subTest(theme=theme):
                    page.evaluate(
                        "theme => { applyTheme(theme); renderLazy('flow',true); }",
                        theme,
                    )
                    geometry = page.evaluate("""
                        () => {
                          const grid=document.getElementById('flow-map');
                          const first=grid.querySelector('.dest-session');
                          return {
                            sessions:grid.querySelectorAll('.dest-session').length,
                            projects:grid.querySelectorAll('.dest-project').length,
                            visibility:getComputedStyle(grid).visibility,
                            anim:first?getComputedStyle(first).animationName:'none',
                          };
                        }
                    """)
                    self.assertGreater(geometry["sessions"], 0)
                    self.assertGreater(geometry["projects"], 0)
                    self.assertNotEqual("hidden", geometry["visibility"])
                    self.assertEqual("none", geometry["anim"])

            page.emulate_media(reduced_motion="reduce", color_scheme="dark")
            page.evaluate("applyTheme('auto'); renderLazy('flow',true)")
            self.assertGreater(page.locator("#flow-map .dest-project").count(), 0)
            self.assertEqual(
                "none",
                page.locator("#flow-map .dest-project").first.evaluate(
                    "element => getComputedStyle(element).animationName"
                ),
            )
            self.assertEqual([], page_errors)
            self.assertEqual([], console_errors)
        finally:
            context.close()

    def test_flow_module_and_retry_restore_keyboard_focus(self):
        context, page, page_errors, console_errors = self.new_page()
        try:
            self.wait_for_flow(page)
            flow = page.locator("#section-flow")
            page.evaluate("""
                () => {
                  const input=document.querySelector('input[data-mod="flow"]');
                  input.checked=false;
                  input.dispatchEvent(new Event('change',{bubbles:true}));
                }
            """)
            self.assertEqual("none", flow.evaluate("element => element.style.display"))
            page.evaluate("""
                () => {
                  const input=document.querySelector('input[data-mod="flow"]');
                  input.checked=true;
                  input.dispatchEvent(new Event('change',{bubbles:true}));
                }
            """)
            page.wait_for_function(
                "document.getElementById('section-flow').style.display !== 'none' && "
                "document.querySelectorAll('#flow-map .dest-project').length > 0"
            )

            self.assertFalse(self.force_flow_error(page))
            self.assertTrue(flow.locator(".lazy-error-state").is_visible())
            self.assertTrue(flow.locator("[data-lazy-retry]").is_visible())
            failed_state = page.evaluate("lazyState.flow")
            self.assertTrue(failed_state["dirty"])
            self.assertFalse(failed_state["rendered"])
            self.assertTrue(failed_state["error"])
            self.assertEqual("error", failed_state["status"])

            page.locator("[data-lazy-retry]").focus()
            page.evaluate("document.querySelector('[data-lazy-retry]').click()")
            page.wait_for_function("""
                document.activeElement.matches(
                  '#section-flow .lazy-error-state [data-lazy-retry]'
                ) && lazyState.flow.status === 'error'
            """)
            self.assertEqual("error", page.evaluate("lazyState.flow.status"))

            self.restore_flow_map(page)
            page.evaluate("document.querySelector('[data-lazy-retry]').click()")
            page.wait_for_function(
                "!document.querySelector('#section-flow .lazy-error-state') && "
                "document.querySelectorAll('#flow-map .dest-project').length > 0 && "
                "lazyState.flow.status === 'ready' && "
                "document.activeElement.matches('#section-flow h2, #section-flow h3')"
            )
            focus = page.evaluate("""
                () => ({
                  tag:document.activeElement.tagName,
                  inside:document.activeElement.closest('#section-flow') !== null,
                  text:document.activeElement.textContent,
                  tabindex:document.activeElement.getAttribute('tabindex'),
                })
            """)
            self.assertEqual("H2", focus["tag"])
            self.assertTrue(focus["inside"])
            self.assertIn("去向", focus["text"])
            self.assertEqual("-1", focus["tabindex"])
            self.assertFalse(
                flow.evaluate("element => element.classList.contains('lazy-error')")
            )
            self.assertEqual([], page_errors)
            self.assertGreaterEqual(len(console_errors), 2)
            self.assertTrue(all(
                message == "[tokens] lazy renderer failed: flow"
                for message in console_errors
            ))
        finally:
            context.close()

    def test_destinations_model_filter_and_reset_preserve_global_models(self):
        context, page, page_errors, console_errors = self.new_page()
        try:
            self.wait_for_flow(page)
            baseline = page.evaluate("""
                () => ({
                  sessions:document.querySelectorAll('#flow-map .dest-session').length,
                  models:[...state.models],
                })
            """)
            model = page.evaluate("""
                () => [...document.querySelectorAll('#flow-map .dest-chip')]
                  .map(chip=>chip.dataset.destModel).find(value=>value)
            """)
            self.assertTrue(model)
            page.locator(
                '#flow-map .dest-chip[data-dest-model="' + model + '"]'
            ).click()
            filtered = page.evaluate("""
                () => ({
                  model:destState.model,
                  page:destState.page,
                  note:!!document.querySelector('#flow-map .dest-filter-note'),
                  active:document.querySelectorAll('#flow-map .dest-chip.is-active').length,
                  global:[...state.models],
                })
            """)
            self.assertEqual(model, filtered["model"])
            self.assertEqual(0, filtered["page"])
            self.assertTrue(filtered["note"])
            self.assertEqual(baseline["models"], filtered["global"])

            page.locator("#flow-map .dest-filter-note button").click()
            reset = page.evaluate(
                "() => ({model:destState.model, global:[...state.models]})"
            )
            self.assertIsNone(reset["model"])
            self.assertEqual(baseline["models"], reset["global"])
            self.assertEqual(
                baseline["sessions"], page.locator("#flow-map .dest-session").count()
            )
            self.assertEqual([], page_errors)
            self.assertEqual([], console_errors)
        finally:
            context.close()

    def test_destinations_pagination_builds_only_page_and_full_table(self):
        context, page, page_errors, console_errors = self.new_page(
            path=self._volume_path
        )
        try:
            self.wait_for_flow(page)
            info = page.evaluate("""
                () => {
                  const c=computeDestinations();
                  return {
                    total:c.filtered.length, pageCount:c.pageCount,
                    rendered:document.querySelectorAll('#flow-map .dest-session').length,
                    untitled:document.querySelector('#flow-map .dest-session-title').textContent,
                    sid:document.querySelector('#flow-map .dest-sid').textContent,
                    tableRows:document.querySelectorAll('#flow-map .dest-table tbody tr').length,
                  };
                }
            """)
            self.assertEqual(1000, info["total"])
            self.assertEqual(84, info["pageCount"])
            self.assertEqual(12, info["rendered"])
            self.assertEqual("未命名会话", info["untitled"])
            self.assertTrue(info["sid"].startswith("synthetic-"))
            self.assertTrue(info["sid"].endswith("\u2026"))
            self.assertEqual(0, info["tableRows"])

            page.locator('#flow-map [data-dest-page="next"]').click()
            paged = page.evaluate("""
                () => ({
                  page:destState.page,
                  rendered:document.querySelectorAll('#flow-map .dest-session').length,
                  usage:document.querySelector('#flow-map .dest-usage').textContent,
                })
            """)
            self.assertEqual(1, paged["page"])
            self.assertEqual(12, paged["rendered"])
            self.assertIn("页外", paged["usage"])

            last = page.evaluate("""
                () => {
                  destState.page=computeDestinations().pageCount-1;
                  renderFlow();
                  const c=computeDestinations();
                  return {
                    remainder:c.pageSessions.length,
                    pageTotal:c.pageTotal,
                    outside:c.outsideTotal,
                    filteredTotal:c.filteredTotal,
                  };
                }
            """)
            self.assertEqual(1000 - 83 * 12, last["remainder"])
            self.assertEqual(last["filteredTotal"], last["pageTotal"] + last["outside"])

            page.locator('#flow-map [data-dest-view="table"]').click()
            table = page.evaluate("""
                () => ({
                  pressed:document.querySelector('#flow-map [data-dest-view="table"]').getAttribute('aria-pressed'),
                  rows:document.querySelectorAll('#flow-map .dest-table tbody tr').length,
                  cards:document.querySelectorAll('#flow-map .dest-session').length,
                  sessionsHidden:getComputedStyle(document.querySelector('#flow-map .dest-sessions')).display,
                })
            """)
            self.assertEqual("true", table["pressed"])
            self.assertEqual(1000, table["rows"])
            self.assertEqual("none", table["sessionsHidden"])
            replay = page.locator("#flow-map .dest-table [data-dest-replay]").first
            self.assertEqual(1000, page.locator("#flow-map .dest-table [data-dest-replay]").count())
            replay_id = replay.get_attribute("data-dest-replay")
            self.assertNotIn(replay_id, page.evaluate(
                "computeDestinations().pageSessions.map(session=>session.id)"
            ))
            replay.click()
            self.assertTrue(page.locator("#replay-modal").is_visible())
            self.assertEqual(replay_id, page.evaluate("rp.sid"))
            page.locator("#replay-x").click()
            self.assertFalse(page.locator("#replay-modal").is_visible())

            page.evaluate("destState.page=0;")
            page.locator('#flow-map [data-dest-view="cards"]').click()
            self.assertEqual(
                12, page.locator("#flow-map .dest-session").count()
            )
            self.assertEqual(
                0,
                page.locator("#flow-map .dest-table tbody tr").count(),
            )
            self.assertNotEqual(
                "none",
                page.locator("#flow-map .dest-sessions").evaluate(
                    "element => getComputedStyle(element).display"
                ),
            )
            self.assertEqual([], page_errors)
            self.assertEqual([], console_errors)
        finally:
            context.close()

    def test_destinations_scope_change_resets_pagination_and_filter(self):
        context, page, page_errors, console_errors = self.new_page(
            path=self._volume_path
        )
        try:
            self.wait_for_flow(page)
            before = page.evaluate("""
                () => {
                  destState.page=1;
                  destState.model=computeDestinations().data.models[0];
                  renderFlow();
                  return {page:destState.page, model:destState.model};
                }
            """)
            self.assertEqual(1, before["page"])
            self.assertTrue(before["model"])
            after = page.evaluate("""
                () => {
                  state.gran = state.gran === 'day' ? 'month' : 'day';
                  computeDestinations();
                  renderFlow();
                  return {page:destState.page, model:destState.model};
                }
            """)
            self.assertEqual(0, after["page"])
            self.assertIsNone(after["model"])
            self.assertEqual([], page_errors)
            self.assertEqual([], console_errors)
        finally:
            context.close()

    def test_destinations_model_totals_use_single_projection(self):
        context, page, page_errors, console_errors = self.new_page(
            path=self._volume_path
        )
        try:
            self.wait_for_flow(page)
            measured = page.evaluate("""
                () => {
                  const proj={}, sess={};
                  Object.values(DATA.day_details||{}).forEach(d=>{
                    const f=d.flow||{};
                    (f.project_model||[]).forEach(x=>{
                      if(!state.models.has(x[2]))return;
                      proj[x[2]]=(proj[x[2]]||0)+(x[3]||0);
                    });
                    (f.model_session||[]).forEach(x=>{
                      if(!state.models.has(x[0]))return;
                      sess[x[0]]=(sess[x[0]]||0)+(x[3]||0);
                    });
                  });
                  const chips={};
                  document.querySelectorAll('#flow-map .dest-chip[data-dest-model]')
                    .forEach(c=>{
                      const m=c.getAttribute('data-dest-model');
                      if(m)chips[m]=Number(c.getAttribute('data-signal-value'));
                    });
                  return {proj,sess,chips,totals:destinationData().modelTotals};
                }
            """)
            self.assertTrue(measured["chips"])
            for model, value in measured["chips"].items():
                proj = measured["proj"].get(model, 0)
                sess = measured["sess"].get(model, 0)
                self.assertNotEqual(0, value)
                # chip Signal value equals ONE projection, never the sum (2x)
                self.assertEqual(max(proj, sess), value)
                self.assertEqual(measured["totals"][model], value)
                if proj and sess:
                    self.assertNotEqual(proj + sess, value)
            model, value = next(iter(measured["chips"].items()))
            with page.expect_download() as download_info:
                page.locator("#flow-save").click()
            svg = Path(download_info.value.path()).read_text(encoding="utf-8")
            self.assertIn("{:,}".format(value), svg)
            self.assertEqual([], page_errors)
            self.assertEqual([], console_errors)
        finally:
            context.close()

    def test_destinations_session_cards_show_short_secondary_id(self):
        context, page, page_errors, console_errors = self.new_page(
            path=self._volume_path
        )
        try:
            self.wait_for_flow(page)
            data = page.evaluate("""
                () => {
                  const card=document.querySelector('#flow-map .dest-session');
                  const open=card.querySelector('.dest-card-open');
                  const sid=card.querySelector('.dest-sid');
                  const replay=card.querySelector('.dest-replay');
                  return {
                    sidText:sid.textContent,
                    sidTitle:sid.getAttribute('title'),
                    signalId:open.getAttribute('data-signal-id'),
                    replayId:replay.getAttribute('data-dest-replay'),
                    aliasShort:shortSid('Session-ABCDEFGHIJ'),
                    aliasProject:shortSid('Project-ABCDEFGHIJ'),
                    longId:shortSid('abcdefghijklmnopqrstuvwxyz'),
                  };
                }
            """)
            # anonymous aliases stay verbatim (never truncated)
            self.assertEqual("Session-ABCDEFGHIJ", data["aliasShort"])
            self.assertEqual("Project-ABCDEFGHIJ", data["aliasProject"])
            # real opaque ids truncated to first 10 chars + ellipsis
            self.assertEqual("abcdefghij\u2026", data["longId"])
            # card secondary id is the SHORT form, full id only as tooltip
            self.assertTrue(data["sidTitle"])
            self.assertNotEqual(data["sidTitle"], data["sidText"])
            self.assertEqual(data["sidTitle"][:10] + "\u2026", data["sidText"])
            # identity for signal + replay keeps the FULL sid
            self.assertEqual(data["sidTitle"], data["signalId"])
            self.assertEqual(data["sidTitle"], data["replayId"])
            self.assertEqual([], page_errors)
            self.assertEqual([], console_errors)
        finally:
            context.close()

    def test_destinations_legacy_payload_hides_missing_context_fields(self):
        context, page, page_errors, console_errors = self.new_page(
            path=self._volume_path
        )
        try:
            self.wait_for_flow(page)
            legacy = page.evaluate("""
                () => {
                  delete DATA.session_context;
                  renderFlow();
                  const card=document.querySelector('#flow-map .dest-session');
                  return {
                    sessions:document.querySelectorAll('#flow-map .dest-session').length,
                    meta:card.querySelector('.dest-meta').textContent.trim(),
                    title:card.querySelector('.dest-session-title').textContent,
                  };
                }
            """)
            self.assertGreater(legacy["sessions"], 0)
            self.assertTrue(legacy["meta"])
            self.assertEqual("未命名会话", legacy["title"])
            self.assertEqual([], page_errors)
            self.assertEqual([], console_errors)
        finally:
            context.close()

    def test_destinations_mobile_no_horizontal_overflow_all_locales(self):
        for width in (375, 390):
            for scheme in ("light", "dark"):
                for language in ("zh", "en"):
                    with self.subTest(width=width, scheme=scheme, language=language):
                        context, page, page_errors, console_errors = self.new_page(
                            viewport={"width": width, "height": 760},
                            color_scheme=scheme,
                            path=self._volume_path,
                        )
                        try:
                            self.wait_for_flow(page)
                            page.evaluate(
                                "lang => applyLanguage(lang,false)", language
                            )
                            overflow = page.evaluate("""
                                () => {
                                  const h = sel => {
                                    const el = document.querySelector('#flow-map ' + sel);
                                    return el ? Math.round(el.getBoundingClientRect().height) : null;
                                  };
                                  return {
                                    scroll:document.documentElement.scrollWidth,
                                    client:document.documentElement.clientWidth,
                                    sessions:document.querySelectorAll('#flow-map .dest-session').length,
                                    replay:h('.dest-replay'),
                                    chip:h('.dest-chip'),
                                    trail:h('.dest-trail'),
                                    viewswitch:h('.dest-viewswitch button'),
                                    pager:h('.dest-pager button'),
                                  };
                                }
                            """)
                            self.assertLessEqual(
                                overflow["scroll"], overflow["client"] + 1
                            )
                            self.assertGreater(overflow["sessions"], 0)
                            for name in ("replay", "chip", "trail", "viewswitch", "pager"):
                                self.assertIsNotNone(
                                    overflow[name], f"{name} button missing on mobile"
                                )
                                self.assertGreaterEqual(
                                    overflow[name], 44,
                                    f"{name} touch target below 44px: {overflow[name]}",
                                )
                            self.assertEqual([], page_errors)
                            self.assertEqual([], console_errors)
                        finally:
                            context.close()

    def test_destinations_svg_export_reports_theme_and_page(self):
        for scheme, expected in (("light", "#ffffff"), ("dark", "#000000")):
            with self.subTest(scheme=scheme):
                context, page, page_errors, console_errors = self.new_page(
                    color_scheme=scheme, path=self._volume_path
                )
                try:
                    self.wait_for_flow(page)
                    page.evaluate(
                        "theme => { applyTheme(theme); applyLanguage('en',false); renderLazy('flow',true); }",
                        scheme,
                    )
                    with page.expect_download() as download_info:
                        page.locator("#flow-save").click()
                    download = download_info.value
                    svg = Path(download.path()).read_text(encoding="utf-8")
                    self.assertIn("<svg", svg)
                    self.assertIn(expected, svg)
                    self.assertIn("Current page sessions", svg)
                    self.assertIn("page 1 /", svg)
                    self.assertIn("not all sessions", svg)
                    self.assertIn("Untitled session", svg)
                    self.assertNotIn("\u672a\u547d\u540d\u4f1a\u8bdd", svg)
                    self.assertEqual([], page_errors)
                    self.assertEqual([], console_errors)
                finally:
                    context.close()

    def test_local_source_coverage_is_bilingual_and_updates_with_live_sources(self):
        context, page, page_errors, console_errors = self.new_page()
        try:
            for width in (320, 390, 1280):
                page.set_viewport_size({"width": width, "height": 820})
                for language in ("zh", "en"):
                    page.evaluate("language=>{applyLanguage(language,false);DATA.source=['claude','codex'];renderSnapshotMeta();}", language)
                    text = page.locator("#source-coverage").inner_text()
                    self.assertIn("Codex", text)
                    self.assertIn("Claude App Code", text)
                    boundary = page.locator("#source-boundary").text_content()
                    self.assertIn("Cowork", boundary)
                    self.assertIn("unknown" if language == "en" else "未知", boundary)
                    self.assertIn("not an account-wide total" if language == "en" else "非账号全量", boundary)
                    self.assertNotIn("0 Token", text)
                    self.assertIn("Claude Code", page.locator("#source-txt").inner_text())
                    self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth-innerWidth"), 1)
            page.evaluate("()=>{const next=structuredClone(DATA);next.source=['codex'];reconcileLiveData(next);}")
            text = page.locator("#source-coverage").inner_text()
            self.assertNotIn("includes Claude App Code", text)
            self.assertIn("Codex", page.locator("#source-txt").inner_text())
            page.evaluate("DATA.source=[];renderSnapshotMeta()")
            self.assertIn("No local source selected", page.locator("#source-coverage").inner_text())
            self.assertEqual([], page_errors)
            self.assertEqual([], console_errors)
        finally:
            context.close()

    def test_new_attribution_and_archive_labels_localize_to_english(self):
        context, page, page_errors, console_errors = self.new_page()
        try:
            page.evaluate("applyLanguage('en',false)")
            page.locator("#ach-open").scroll_into_view_if_needed()
            page.locator("#ach-open").click()
            labels = page.evaluate(
                """
                () => ({
                  dock:[...document.querySelectorAll('.section-links button')]
                    .find(item=>item.dataset.target==='section-delta').textContent.trim(),
                  title:(document.querySelector('#section-delta h2 .dig-label')||document.querySelector('#section-delta h2')).textContent.trim(),
                  window:document.getElementById('delta-window').textContent.trim(),
                  archive:document.querySelector('.ach-archive-k').textContent.trim(),
                  copy:document.getElementById('ach-copy').textContent.trim(),
                  search:document.getElementById('ach-search').placeholder,
                  opener:document.getElementById('ach-open').textContent.trim(),
                })
                """
            )
            self.assertEqual("Attribution", labels["dock"])
            self.assertEqual("What drove this period’s change", labels["title"])
            self.assertEqual(
                "Requires two consecutive periods and a previous total above 0",
                labels["window"],
            )
            self.assertEqual("LOCAL ACHIEVEMENT ARCHIVE", labels["archive"])
            self.assertEqual("⧉ Copy link", labels["copy"])
            self.assertEqual(
                "Search achievements (name/story/condition/category)…",
                labels["search"],
            )
            self.assertEqual("📜 Open full achievement archive →", labels["opener"])
            self.assertEqual([], page_errors)
            self.assertEqual([], console_errors)
        finally:
            context.close()

    def test_dynamic_attribution_sort_and_achievement_details_localize_to_english(self):
        context, page, page_errors, console_errors = self.new_page()
        try:
            page.evaluate("applyLanguage('en',false)")
            page.locator('#tabs [data-gran="day"]').click()
            page.evaluate("document.getElementById('trend-table-details').open=true")
            model_button = page.locator('#thead [data-sort-key="m"]').first
            model_button.click()
            page.wait_for_function(
                "document.getElementById('toast').textContent.includes('Sorted by')"
            )
            toast = page.locator("#toast").inner_text()

            page.locator("#ach-open").scroll_into_view_if_needed()
            page.locator("#ach-open").click()
            page.locator("#ach-filter").select_option("on")
            page.locator("#ach-body .badge.on").first.click()
            texts = page.evaluate(
                """
                () => ({
                  window:document.getElementById('delta-window').textContent.trim(),
                  story:document.getElementById('delta-story').textContent.trim(),
                  names:[...document.querySelectorAll('#delta-list .delta-name')]
                    .map(item=>item.textContent.trim()),
                  achievementStory:document.querySelector('#ach-detail .ach-story').textContent.trim(),
                  condition:document.querySelector('#ach-detail .ach-condition').textContent.trim(),
                  detail:document.getElementById('ach-detail').textContent.trim(),
                  fallbackName:achievementNameText({n:'初窥门径 · 01',category:'累计 token'}),
                })
                """
            )
            self.assertIn("current 200 vs previous 250", texts["window"])
            self.assertIn("drove the largest change", texts["story"])
            self.assertEqual("Sorted by model-a descending", toast)
            self.assertTrue(texts["condition"].startswith("Unlock condition: "))
            self.assertNotEqual("", texts["achievementStory"])
            for value in [toast, *texts.values()]:
                if isinstance(value, list):
                    value = " ".join(value)
                self.assertIsNone(
                    __import__("re").search(r"[㐀-鿿]", value),
                    value,
                )
            self.assertEqual([], page_errors)
            self.assertEqual([], console_errors)
        finally:
            context.close()

    def test_mobile_flow_region_scrolls_from_keyboard_without_page_overflow(self):
        context, page, page_errors, console_errors = self.new_page(
            viewport={"width": 390, "height": 760}
        )
        try:
            self.wait_for_flow(page)
            page.evaluate("applyLanguage('en',false)")
            mobile = page.evaluate("""
                () => {
                  const grid=document.getElementById('flow-map');
                  return {
                    pageWidth:document.documentElement.scrollWidth,
                    viewportWidth:document.documentElement.clientWidth,
                    gridWidth:grid.getBoundingClientRect().width,
                    gridColumns:getComputedStyle(grid).gridTemplateColumns.split(' ').length,
                    gridScroll:grid.scrollWidth,
                    gridClient:grid.clientWidth,
                    sessions:grid.querySelectorAll('.dest-session').length,
                  };
                }
            """)
            self.assertLessEqual(mobile["pageWidth"], mobile["viewportWidth"] + 1)
            self.assertEqual(1, mobile["gridColumns"])
            self.assertLessEqual(mobile["gridScroll"], mobile["gridClient"] + 1)
            self.assertLessEqual(mobile["gridWidth"], mobile["viewportWidth"] + 1)
            self.assertGreater(mobile["sessions"], 0)
            # Session cards stay reachable by keyboard instead of hover-only.
            page.locator("#flow-map .dest-card-open").first.focus()
            page.keyboard.press("Enter")
            self.assertEqual(
                "session", page.evaluate("effectiveSignal() && effectiveSignal().type")
            )
            self.assertNotEqual(
                "hidden",
                page.locator("#flow-map .dest-session").first.evaluate(
                    "element => getComputedStyle(element).visibility"
                ),
            )
            self.assertEqual([], page_errors)
            self.assertEqual([], console_errors)
        finally:
            context.close()

    def test_lazy_error_contrast_in_light_and_dark_themes(self):
        context, page, page_errors, console_errors = self.new_page()
        try:
            self.wait_for_flow(page)
            ratios = {}
            for theme in ("light", "dark"):
                page.evaluate("theme => applyTheme(theme)", theme)
                self.assertFalse(self.force_flow_error(page))
                ratios[theme] = page.evaluate("""
                    () => {
                      const state=document.querySelector('#section-flow .lazy-error-state');
                      const parse=color=>{
                        const value=color.trim();
                        let match=value.match(/^rgba?\\((.+)\\)$/i);
                        if(match){
                          const parts=match[1].replace(/,/g,' ').split(/[\\s/]+/)
                            .filter(Boolean).slice(0,3);
                          return parts.map(part=>part.endsWith('%')
                            ?parseFloat(part)/100:parseFloat(part)/255);
                        }
                        match=value.match(/^color\\(srgb\\s+(.+)\\)$/i);
                        if(match){
                          return match[1].split(/[\\s/]+/).filter(Boolean)
                            .slice(0,3).map(Number);
                        }
                        throw new Error('Unsupported color: '+value);
                      };
                      const luminance=color=>parse(color).reduce((sum,channel,index)=>{
                        const linear=channel<=.04045
                          ?channel/12.92:Math.pow((channel+.055)/1.055,2.4);
                        return sum+linear*[.2126,.7152,.0722][index];
                      },0);
                      const contrast=(a,b)=>{
                        const first=luminance(a),second=luminance(b);
                        return (Math.max(first,second)+.05)/(Math.min(first,second)+.05);
                      };
                      const background=getComputedStyle(state).backgroundColor;
                      const body=getComputedStyle(state.querySelector('span')).color;
                      const heading=getComputedStyle(state.querySelector('b')).color;
                      const glyph=getComputedStyle(state,'::before').color;
                      return {
                        body:contrast(background,body),
                        heading:contrast(background,heading),
                        glyph:contrast(background,glyph),
                        colors:{background,body,heading,glyph},
                      };
                    }
                """)
                self.restore_flow_map(page)
                self.assertTrue(page.evaluate("renderLazy('flow',true)"))

            for theme, measured in ratios.items():
                with self.subTest(theme=theme, colors=measured["colors"]):
                    self.assertGreaterEqual(measured["body"], 4.5)
                    self.assertGreaterEqual(measured["heading"], 4.5)
                    self.assertGreaterEqual(measured["glyph"], 3.0)
            self.assertEqual([], page_errors)
            self.assertGreaterEqual(len(console_errors), 2)
            self.assertTrue(all(
                message == "[tokens] lazy renderer failed: flow"
                for message in console_errors
            ))
        finally:
            context.close()

    def test_trend_legend_isolates_models_and_recovers_from_empty(self):
        context, page, page_errors, console_errors = self.new_page()
        try:
            buttons = page.locator("#trend-legend [data-model-toggle]")
            self.assertGreaterEqual(buttons.count(), 2)
            pressed = [buttons.nth(i).get_attribute("aria-pressed") for i in range(buttons.count())]
            self.assertTrue(all(value == "true" for value in pressed))
            buttons.nth(1).click()
            self.assertEqual(
                "false", buttons.nth(1).get_attribute("aria-pressed"), "legend click must toggle only its own model"
            )
            self.assertEqual("true", buttons.nth(0).get_attribute("aria-pressed"))
            for i in range(buttons.count()):
                if buttons.nth(i).get_attribute("aria-pressed") == "true":
                    buttons.nth(i).click()
            self.assertEqual(
                0,
                page.locator("#trend-legend [data-model-toggle][aria-pressed=true]").count(),
            )
            self.assertIn(
                "0/2 个模型", page.locator("#filter-summary").inner_text().split(" · ")[0]
            )
            buttons.first.click()
            self.assertEqual("true", buttons.first.get_attribute("aria-pressed"))
            self.assertGreater(
                page.locator("#tbody tr[data-period]").count(), 0, "empty legend selection must stay recoverable"
            )
            self.assertEqual([], page_errors)
            self.assertEqual([], console_errors)
        finally:
            context.close()

    def test_table_sort_cycles_three_states_and_returns_to_time_order(self):
        context, page, page_errors, console_errors = self.new_page()
        try:
            page.locator('#tabs [data-gran="day"]').click()
            page.evaluate("document.getElementById('trend-table-details').open=true")
            chronological = page.locator("#tbody tr[data-period]").evaluate_all(
                "els => els.map(el => el.dataset.period)"
            )
            totals = page.evaluate("() => selectedRows(true).map(r => [r.period, r.total])")
            self.assertGreaterEqual(len(chronological), 2)
            button = page.locator('#thead [data-sort-key="total"]')
            header = page.locator("#thead th").nth(1)
            self.assertEqual("none", header.get_attribute("aria-sort"))
            displayed = lambda: page.locator("#tbody tr[data-period]").evaluate_all(
                "els => els.map(el => el.dataset.period)"
            )
            button.click()
            self.assertEqual("descending", header.get_attribute("aria-sort"))
            self.assertTrue(button.evaluate("el => document.activeElement === el"))
            self.assertEqual(
                [period for period, _ in sorted(totals, key=lambda item: -item[1])],
                displayed(),
            )
            button.click()
            self.assertEqual("ascending", header.get_attribute("aria-sort"))
            self.assertEqual(
                [period for period, _ in sorted(totals, key=lambda item: item[1])],
                displayed(),
            )
            button.click()
            self.assertEqual("none", header.get_attribute("aria-sort"))
            self.assertEqual(chronological, displayed())
            page.locator('#thead [data-sort-key="cache"]').click()
            self.assertEqual(
                1,
                page.locator('#thead th[aria-sort="descending"], #thead th[aria-sort="ascending"]').count(),
                "exactly one header may carry a non-none aria-sort",
            )
            self.assertEqual([], page_errors)
            self.assertEqual([], console_errors)
        finally:
            context.close()


    def test_model_column_sort_cycles_safely_and_resets_when_filtered(self):
        context, page, page_errors, console_errors = self.new_page()
        try:
            page.locator('#tabs [data-gran="day"]').click()
            page.evaluate("document.getElementById('trend-table-details').open=true")
            button = page.locator('#thead [data-sort-key="m"][data-sort-model="model-a"]')
            header = button.locator("xpath=..")
            model_values = page.evaluate(
                "() => selectedRows(true).map(r => [r.period, r.models['model-a'] || 0])"
            )
            displayed = lambda: page.locator("#tbody tr[data-period]").evaluate_all(
                "els => els.map(el => el.dataset.period)"
            )
            chronological = displayed()
            button.click()
            self.assertEqual("descending", header.get_attribute("aria-sort"))
            self.assertEqual(
                [period for period, _ in sorted(model_values, key=lambda item: -item[1])],
                displayed(),
            )
            button.click()
            self.assertEqual("ascending", header.get_attribute("aria-sort"))
            button.click()
            self.assertEqual(chronological, displayed())
            button = page.locator('#thead [data-sort-key="m"][data-sort-model="model-a"]')
            button.click()
            page.evaluate("setModels(['model-b'],'test filter')")
            self.assertEqual(
                {"key": None, "dir": None, "model": None},
                page.evaluate("tableSort"),
            )
            self.assertEqual(0, page.locator('#thead [aria-sort="descending"], #thead [aria-sort="ascending"]').count())
            self.assertEqual([], page_errors)
            self.assertEqual([], console_errors)
        finally:
            context.close()

    def test_malicious_model_name_is_safe_in_model_sort_attributes(self):
        context, page, page_errors, console_errors = self.new_page(path=self._malicious_path)
        try:
            page.evaluate("document.getElementById('trend-table-details').open=true")
            model_name = "<img src=x onerror=window.__paletteXss=1>"
            button = page.locator('#thead [data-sort-key="m"]').filter(has_text=model_name)
            self.assertEqual(1, button.count())
            button.click()
            self.assertEqual("descending", button.locator("xpath=..").get_attribute("aria-sort"))
            self.assertEqual(0, page.locator("#thead img, #tbody img").count())
            self.assertIsNone(page.evaluate("window.__paletteXss"))
            self.assertEqual([], page_errors)
            self.assertEqual([], console_errors)
        finally:
            context.close()

    def test_attribution_reconciles_and_tracks_model_filter(self):
        context, page, page_errors, console_errors = self.new_page()
        try:
            page.locator('#tabs [data-gran="day"]').click()
            result = page.evaluate("attributionFor(selectedRows())")
            self.assertIsNotNone(result)
            self.assertEqual(
                result["currTotal"] - result["prevTotal"],
                sum(part["delta"] for part in result["parts"]),
            )
            page.evaluate("setModels(['model-a'],'test attribution filter')")
            filtered = page.evaluate("attributionFor(selectedRows())")
            self.assertEqual(["model-a"], [part["model"] for part in filtered["parts"]])
            self.assertIn("model-a", page.locator("#delta-list").inner_text())
            self.assertNotIn("model-b", page.locator("#delta-list").inner_text())
            self.assertEqual([], page_errors)
            self.assertEqual([], console_errors)
        finally:
            context.close()

    def test_achievement_archive_direct_url_history_and_details(self):
        direct = self._path.as_uri() + "?view=achievements"
        context, page, page_errors, console_errors = self.new_page(path=direct)
        try:
            modal = page.locator("#ach-modal")
            self.assertTrue(modal.evaluate("el => el.classList.contains('open')"))
            self.assertTrue(page.locator("#ach-search").evaluate("el => document.activeElement === el"))
            self.assertIn("view=achievements", page.url)
            page.locator("#ach-x").click()
            self.assertFalse(modal.evaluate("el => el.classList.contains('open')"))
            self.assertNotIn("view=achievements", page.url)

            opener = page.locator("#ach-open")
            opener.scroll_into_view_if_needed()
            opener.click()
            self.assertIn("view=achievements", page.url)
            self.assertTrue(modal.evaluate("el => el.classList.contains('open')"))
            page.go_back(wait_until="load")
            self.assertFalse(modal.evaluate("el => el.classList.contains('open')"))
            page.go_forward(wait_until="load")
            self.assertTrue(modal.evaluate("el => el.classList.contains('open')"))

            page.locator("#ach-filter").select_option("on")
            unfiltered_count = page.locator("#ach-body .badge").count()
            badge = page.locator("#ach-body .badge.on").first
            badge.click()
            self.assertNotEqual("", page.locator("#ach-detail .ach-story").inner_text())
            self.assertTrue(page.locator("#ach-detail .ach-condition").inner_text().startswith("达成条件："))
            story_text = page.locator("#ach-detail .ach-story").inner_text()
            page.locator("#ach-search").fill(story_text)
            filtered_count = page.locator("#ach-body .badge").count()
            self.assertGreater(filtered_count, 0)
            self.assertLess(filtered_count, unfiltered_count)
            page.locator("#ach-search").fill("")
            page.keyboard.press("Escape")
            page.wait_for_function("!document.getElementById('ach-modal').classList.contains('open')")
            self.assertTrue(opener.evaluate("el => document.activeElement === el"))
            self.assertEqual([], page_errors)
            self.assertEqual([], console_errors)
        finally:
            context.close()

    def test_achievement_preview_pagination_and_secret_privacy(self):
        context, page, page_errors, console_errors = self.new_page()
        try:
            page.locator('#section-dock button[data-target="section-achievements"]').click()
            preview = page.locator('#ach-preview .badge.on')
            self.assertGreater(preview.count(), 0)
            preview.first.click()
            self.assertTrue(page.locator('#ach-modal').evaluate("el => el.classList.contains('open')"))
            self.assertNotEqual('', page.locator('#ach-detail .ach-story').inner_text())
            self.assertIn('达成条件：', page.locator('#ach-detail .ach-condition').inner_text())
            page.keyboard.press('Escape')
            page.wait_for_function("!document.getElementById('ach-modal').classList.contains('open')")
            self.assertTrue(preview.first.evaluate('el => document.activeElement === el'))

            page.locator('#ach-view-earned').click()
            total = page.evaluate('getBadgeData().got')
            self.assertGreater(total, 24)
            self.assertEqual(24, page.locator('#ach-earned-grid .badge.on').count())
            self.assertEqual(0, page.locator('#ach-body .badge').count())
            while page.locator('#ach-earned-more').is_visible():
                page.locator('#ach-earned-more').click()
            self.assertEqual(total, page.locator('#ach-earned-grid .badge.on').count())
            self.assertLess(page.locator('#ach-earned-grid .badge.on').count(), page.evaluate('getBadgeData().all.length'))
            self.assertIn(str(total), page.locator('#ach-earned-count').inner_text())
            page.locator('#ach-earned-grid .badge.on').last.click()
            self.assertNotEqual('', page.locator('#ach-detail .ach-story').inner_text())
            self.assertIn('达成条件：', page.locator('#ach-detail .ach-condition').inner_text())
            page.locator('#ach-filter').select_option('secret')
            self.assertTrue(page.locator('#ach-earned').is_hidden())
            masked = page.locator('#ach-body .badge.secret[disabled]')
            self.assertGreater(masked.count(), 0)
            self.assertTrue(all('???' in text and '隐藏' in text for text in masked.all_inner_texts()))
            self.assertEqual({'隐藏成就，达成自动揭晓'}, set(masked.evaluate_all('els => els.map(el => el.getAttribute("aria-label"))')))
            secret = page.evaluate("getBadgeData().all.find(b => b.secret && !b.ok && b.n.length > 3).n")
            page.locator('#ach-search').fill(secret)
            self.assertEqual(0, page.locator('#ach-body .badge.secret[disabled]').count())
            page.locator('#ach-search').fill('')
            page.keyboard.press('Escape')
            page.wait_for_function("!document.getElementById('ach-modal').classList.contains('open')")
            page.locator('#ach-view-earned').click()
            self.assertFalse(page.locator('#ach-earned').is_hidden())
            self.assertEqual('all', page.locator('#ach-filter').input_value())
            self.assertEqual('', page.locator('#ach-search').input_value())
            self.assertEqual(total, page.locator('#ach-earned-grid .badge.on').count())
            page.evaluate("""() => {
              const all=_ach.all.map(b=>({...b,ok:false}));
              _ach={..._ach,all,got:0,cats:_ach.cats.map(c=>({...c,items:c.items.map(b=>({...b,ok:false}))}))};
              renderAchievements('');
            }""")
            self.assertIn('当前报告没有已解锁成就', page.locator('#ach-earned-grid').inner_text())
            self.assertEqual(0, page.locator('#ach-earned-grid .badge').count())
            self.assertTrue(page.locator('#ach-earned-more').is_hidden())
            self.assertEqual([], page_errors)
            self.assertEqual([], console_errors)
        finally:
            context.close()

    def test_achievement_archive_language_switch_updates_badges_and_details(self):
        context, page, page_errors, console_errors = self.new_page()
        try:
            page.evaluate("applyLanguage('en',false)")
            page.locator('#ach-view-earned').scroll_into_view_if_needed()
            page.locator('#ach-view-earned').click()
            badge = page.locator('#ach-earned-grid .badge.on').first
            self.assertFalse(badge.evaluate('el => /[㐀-鿿]/.test(el.innerText + el.getAttribute("aria-label"))'))
            badge.click()
            self.assertIn('Unlock condition:', page.locator('#ach-detail').inner_text())
            self.assertFalse(page.locator('#ach-detail').evaluate('el => /[㐀-鿿]/.test(el.innerText)'))
            page.evaluate("applyLanguage('zh',false)")
            self.assertIn('达成条件：', page.locator('#ach-detail').inner_text())
            self.assertIn('已解锁', page.locator('#ach-earned-grid .badge.on').first.get_attribute('aria-label'))
            self.assertEqual([], page_errors)
            self.assertEqual([], console_errors)
        finally:
            context.close()

    def test_achievement_archive_rendered_before_first_scroll(self):
        for width in (1280, 390, 320):
            context, page, page_errors, console_errors = self.new_page(
                viewport={"width": width, "height": 820}, freeze_lazy=True,
            )
            try:
                result = page.evaluate("""() => {
                  const card=document.getElementById('section-achievements');
                  const next=document.getElementById('section-project');
                  const before=next.getBoundingClientRect().y;
                  const ready=lazyState.badges.status==='ready' &&
                    !card.classList.contains('lazy-pending');
                  renderLazy('badges',true);
                  return {ready,shift:Math.abs(next.getBoundingClientRect().y-before),
                    preview:card.querySelectorAll('#ach-preview .badge.on').length};
                }""")
                self.assertTrue(result['ready'], result)
                self.assertGreater(result['preview'], 0)
                self.assertLess(result['shift'], 2, result)
                self.assertEqual([], page_errors)
                self.assertEqual([], console_errors)
            finally:
                context.close()

    def test_achievement_archive_copy_and_mobile_geometry(self):
        for width in (390, 320):
            context, page, page_errors, console_errors = self.new_page(
                viewport={"width": width, "height": 760}
            )
            try:
                page.evaluate("window.__copied=null;copyText=text=>{window.__copied=text;return Promise.resolve(true)}")
                page.locator("#ach-open").scroll_into_view_if_needed()
                page.locator("#ach-open").click()
                page.locator("#ach-copy").click()
                page.wait_for_function("window.__copied !== null")
                self.assertIn("view=achievements", page.evaluate("window.__copied"))
                metrics = page.evaluate(
                    """
                    () => {
                      const controls=[...document.querySelectorAll('#ach-modal .ach-bar input, #ach-modal .ach-bar select, #ach-modal .ach-bar button')]
                        .filter(el=>getComputedStyle(el).display!=='none');
                      const delta=document.getElementById('section-delta').getBoundingClientRect();
                      const project=document.getElementById('section-project');
                      const picker=project.querySelector('.project-picker');
                      return {
                        pageWidth:document.documentElement.scrollWidth,
                        viewportWidth:document.documentElement.clientWidth,
                        projectWidth:project.scrollWidth,
                        projectClientWidth:project.clientWidth,
                        pickerRight:picker.getBoundingClientRect().right,
                        selectRight:picker.querySelector('select').getBoundingClientRect().right,
                        minControlHeight:Math.min(...controls.map(el=>el.getBoundingClientRect().height)),
                        sheetWidth:document.querySelector('#ach-modal .ach-sheet').getBoundingClientRect().width,
                        deltaRight:delta.right,
                      };
                    }
                    """
                )
                self.assertGreaterEqual(metrics["minControlHeight"], 43.9)
                self.assertLessEqual(metrics["selectRight"], metrics["pickerRight"] + 1, metrics)
                self.assertLessEqual(metrics["projectWidth"], metrics["projectClientWidth"] + 1, metrics)
                self.assertLessEqual(metrics["pageWidth"], metrics["viewportWidth"] + 1, metrics)
                self.assertLessEqual(metrics["sheetWidth"], metrics["viewportWidth"])
                self.assertLessEqual(metrics["deltaRight"], metrics["viewportWidth"] + 1)
                self.assertEqual([], page_errors)
                self.assertEqual([], console_errors)
            finally:
                context.close()

    def test_table_row_keyboard_previews_clears_and_commits(self):
        context, page, page_errors, console_errors = self.new_page()
        try:
            page.locator('#tabs [data-gran="day"]').click()
            page.evaluate("document.getElementById('trend-table-details').open=true")
            row = page.locator("#tbody tr[data-period]").first
            row.focus()
            self.assertEqual(1, page.locator("#tbody tr.row-linked").count())
            self.assertEqual(1, page.locator("#bar .barstack.scrub-preview").count())
            page.keyboard.press("Escape")
            self.assertEqual(0, page.locator("#tbody tr.row-linked").count())
            self.assertEqual(0, page.locator("#bar .barstack.scrub-preview").count())
            page.keyboard.press("ArrowDown")
            self.assertEqual(1, page.locator("#tbody tr.row-linked").count())
            period = page.locator("#tbody tr.row-linked").get_attribute("data-period")
            page.keyboard.press("Enter")
            focused = page.locator("#tbody tr.row-focused")
            self.assertEqual(1, focused.count())
            self.assertEqual(period, focused.get_attribute("data-period"))
            self.assertEqual(1, page.locator("#tbody tr.row-linked").count())
            self.assertEqual(1, page.locator("#bar .barstack.scrub-preview").count())
            page.keyboard.press("Escape")
            self.assertEqual(0, page.locator("#tbody tr.row-linked").count())
            self.assertEqual(0, page.locator("#bar .barstack.scrub-preview").count())
            self.assertEqual([], page_errors)
            self.assertEqual([], console_errors)
        finally:
            context.close()

    def test_donut_legend_syncs_surfaces_and_recovers_from_all_off(self):
        context, page, page_errors, console_errors = self.new_page(freeze_lazy=True)
        try:
            donut = page.locator("#donut-legend [data-model-toggle]")
            trend = page.locator("#trend-legend [data-model-toggle]")
            slices = page.locator("#donut .slice[data-model]")
            count = donut.count()
            self.assertGreaterEqual(count, 2)
            self.assertEqual(count, trend.count())
            self.assertEqual(count, slices.count())
            donut.nth(1).click()
            self.assertEqual("false", donut.nth(1).get_attribute("aria-pressed"))
            self.assertEqual("false", trend.nth(1).get_attribute("aria-pressed"))
            self.assertEqual(count - 1, slices.count())
            for index in range(count):
                if donut.nth(index).get_attribute("aria-pressed") == "true":
                    donut.nth(index).click()
            self.assertEqual(
                0, page.locator("#donut-legend [data-model-toggle][aria-pressed=true]").count()
            )
            self.assertEqual(0, slices.count(), "all-off must empty the donut but keep its legend")
            donut.first.click()
            self.assertEqual("true", donut.first.get_attribute("aria-pressed"))
            self.assertGreaterEqual(slices.count(), 1)
            self.assertGreater(page.locator("#tbody tr[data-period]").count(), 0)
            self.assertEqual([], page_errors)
            self.assertEqual([], console_errors)
        finally:
            context.close()

    def test_footer_and_share_cards_link_to_project_without_tracking(self):
        project_url = "https://github.com/LingXi-fur/tokens"
        for width in (1280, 390, 320):
            context, page, page_errors, console_errors = self.new_page(
                viewport={"width": width, "height": 820}
            )
            try:
                footer_link = page.locator("#dynamic-footer a.project-link")
                self.assertEqual(project_url, footer_link.get_attribute("href"))
                self.assertEqual("_blank", footer_link.get_attribute("target"))
                self.assertEqual(
                    "noopener noreferrer",
                    footer_link.get_attribute("rel"),
                )
                for card_type in ("passport", "receipt"):
                    page.evaluate("kind => openShare(kind)", card_type)
                    card = page.locator("#share-card")
                    link = card.locator("a.share-project-link")
                    self.assertEqual(project_url, link.get_attribute("href"))
                    self.assertEqual("_blank", link.get_attribute("target"))
                    self.assertEqual("noopener noreferrer", link.get_attribute("rel"))
                    self.assertIn(project_url, card.evaluate("el => el.outerHTML"))
                    box = card.bounding_box()
                    self.assertLessEqual(box["width"], width + 1)
                    page.evaluate("closeShare()")
                metrics = page.evaluate(
                    "() => ({scroll:document.documentElement.scrollWidth,"
                    "client:document.documentElement.clientWidth})"
                )
                self.assertLessEqual(metrics["scroll"], metrics["client"] + 1)
                self.assertEqual([], page_errors)
                self.assertEqual([], console_errors)
            finally:
                context.close()

    def test_mobile_table_detail_expands_without_horizontal_overflow(self):
        for width in (390, 320):
            context, page, page_errors, console_errors = self.new_page(
                viewport={"width": width, "height": 760}
            )
            try:
                page.evaluate("document.getElementById('trend-table-details').open=true")
                toggle = page.locator("#tbody tr[data-period] .row-toggle").first
                self.assertTrue(toggle.is_visible(), f"row toggle must be visible at {width}px")
                # Measure settled geometry, not a translated animation frame.
                page.locator("#section-trend").evaluate(
                    "card => Promise.all(card.getAnimations().map(animation => "
                    "animation.finished.catch(() => {})))"
                )
                self.assertGreaterEqual(
                    toggle.bounding_box()["height"], 44,
                    f"row toggle must be at least 44px high in {self.BROWSER} at {width}px",
                )
                self.assertEqual(0, page.locator("#tbody .col-model:visible").count())
                header_cells = page.locator("#thead th").count()
                row_cells = page.locator("#tbody tr[data-period]").first.locator("td").count()
                self.assertEqual(header_cells, row_cells)
                detail = page.locator("#tbody tr.row-detail").first
                self.assertTrue(detail.is_hidden())
                toggle.scroll_into_view_if_needed()
                toggle.hover()
                page.wait_for_timeout(150)
                toggle.click()
                self.assertEqual("true", toggle.get_attribute("aria-expanded"))
                self.assertFalse(detail.is_hidden())
                self.assertTrue(detail.locator(".dl-grid").is_visible())
                metrics = page.evaluate(
                    "() => ({ scroll: document.documentElement.scrollWidth,"
                    " client: document.documentElement.clientWidth })"
                )
                self.assertLessEqual(metrics["scroll"], metrics["client"] + 1)
                self.assertEqual([], page_errors)
                self.assertEqual([], console_errors)
            finally:
                context.close()

    def test_scrub_links_exactly_one_table_row_and_drops_false_aria_current(self):
        context, page, page_errors, console_errors = self.new_page()
        try:
            period = page.evaluate("selectedRows(true)[0].period")
            page.evaluate("setScrubPreview(0,'test',false,false)")
            linked = page.locator("#tbody tr.row-linked")
            self.assertEqual(1, linked.count())
            self.assertEqual(period, linked.first.get_attribute("data-period"))
            self.assertEqual(
                1,
                page.evaluate(
                    "[...document.querySelectorAll('#bar .barstack')]"
                    ".filter(el=>el.getAttribute('aria-current')==='true').length"
                ),
            )
            self.assertEqual(
                0,
                page.evaluate(
                    "[...document.querySelectorAll('#bar .barstack')]"
                    ".filter(el=>el.getAttribute('aria-current')==='false').length"
                ),
            )
            page.evaluate("clearScrub()")
            self.assertEqual(0, page.locator("#tbody tr.row-linked").count())
            self.assertTrue(
                page.evaluate(
                    "[...document.querySelectorAll('#bar .barstack')]"
                    ".every(el=>el.getAttribute('aria-current')===null)"
                )
            )
            self.assertEqual([], page_errors)
            self.assertEqual([], console_errors)
        finally:
            context.close()

    def test_table_hover_previews_trend_without_commit(self):
        context, page, page_errors, console_errors = self.new_page()
        try:
            row = page.locator("#tbody tr[data-period]").first
            row.dispatch_event("pointerenter")
            self.assertEqual(1, page.locator("#bar .barstack.scrub-preview").count())
            self.assertEqual(1, page.locator("#tbody tr.row-linked").count())
            self.assertEqual(0, page.locator("#tbody tr.row-focused").count())
            self.assertNotEqual("", page.locator("#trend-readout").inner_text())
            row.dispatch_event("pointerleave")
            self.assertEqual(0, page.locator("#bar .barstack.scrub-preview").count())
            self.assertEqual(0, page.locator("#tbody tr.row-linked").count())
            self.assertEqual([], page_errors)
            self.assertEqual([], console_errors)
        finally:
            context.close()

    def test_mobile_trend_touch_targets_readout_and_no_overflow(self):
        context, page, page_errors, console_errors = self.new_page(
            viewport={"width": 390, "height": 760}
        )
        try:
            metrics = page.evaluate(
                """
                () => {
                  const targets=[...document.querySelectorAll('.tl-item,.chip,#tabs button')]
                    .filter(el=>getComputedStyle(el).display!=='none')
                    .map(el=>el.getBoundingClientRect().height);
                  const legend=getComputedStyle(document.getElementById('trend-legend'));
                  return {
                    minHeight:Math.min(...targets),
                    pageWidth:document.documentElement.scrollWidth,
                    viewportWidth:document.documentElement.clientWidth,
                    legendOverflowX:legend.overflowX,
                    readoutDisplay:getComputedStyle(document.getElementById('trend-readout')).display,
                  };
                }
                """
            )
            self.assertGreaterEqual(metrics["minHeight"], 44)
            self.assertLessEqual(metrics["pageWidth"], metrics["viewportWidth"] + 1)
            self.assertEqual("auto", metrics["legendOverflowX"])
            self.assertNotEqual("none", metrics["readoutDisplay"])
            desktop, desktop_page, _, _ = self.new_page()
            try:
                self.assertEqual(
                    "none",
                    desktop_page.evaluate(
                        "getComputedStyle(document.getElementById('trend-readout')).display"
                    ),
                )
            finally:
                desktop.close()
            self.assertEqual([], page_errors)
            self.assertEqual([], console_errors)
        finally:
            context.close()

    def test_range_controls_keyboard_scope_daily_and_glm(self):
        for width in (1280, 390, 320):
            context, page, page_errors, console_errors = self.new_page(
                path=self._glm_path, viewport={"width": width, "height": 820}
            )
            try:
                page.evaluate("setGran('day')")
                page.locator('#range-presets .range-btn[data-range="custom"]').click()
                self.assertEqual("range-date", page.evaluate("document.activeElement.id"))
                date_input = page.locator("#range-date")
                date_input.fill("2026-02-05")
                date_input.press("Escape")
                date_input.press("Tab")
                date_input.dispatch_event("change")
                page.wait_for_function(
                    "()=>state.range==='custom'&&state.rangeDate==='2026-02-05'"
                )
                ledger = page.locator("#range-ledger").inner_text()
                self.assertIn("2026-02-05", ledger)
                self.assertIn("range=custom", page.url)
                self.assertIn("date=2026-02-05", page.url)
                daily = page.locator("#daily-tbody").inner_text()
                self.assertIn("2026-02-05", daily)
                self.assertNotIn("2026-02-04", daily)
                flash = page.locator('#daily-tbody tr:has-text("glm-5.3-flash")')
                self.assertEqual(1, flash.count())
                self.assertIn("13", flash.inner_text())
                page.evaluate("() => { const d=document.querySelector('#glm-compare .glm-details'); if(d) d.open=true; }")
                glm_text = page.locator("#glm-compare").inner_text()
                self.assertIn("GLM-5.3", glm_text)
                self.assertIn("GLM-5.3 Flash", glm_text)
                self.assertIn("11", glm_text)
                self.assertIn("13", glm_text)
                self.assertIn("范围查数完成", glm_text)

                # The shortcut selects only real catalog identities; every view
                # then uses the same model filter and date range.
                models_before = page.evaluate("DATA.models.slice()")
                page.evaluate("setModels(['model-a'])")
                self.assertEqual(0, page.locator("#glm-compare .glm-stats").count())
                compare_button = page.locator("#glm-compare-btn")
                compare_button.focus()
                self.assertEqual(
                    "glm-compare-btn", page.evaluate("document.activeElement.id"),
                    page.evaluate("({hidden:document.hidden, active:document.activeElement.outerHTML.slice(0,400)})"),
                )
                page.keyboard.press("Enter")
                self.assertEqual(
                    ["glm-5.3", "glm-5.3-flash"],
                    page.evaluate("[...state.models].sort()"),
                )
                page.evaluate("() => { const d=document.querySelector('#glm-compare .glm-details'); if(d) d.open=true; }")
                self.assertIn("13", page.locator("#glm-compare").inner_text())
                self.assertEqual(models_before, page.evaluate("DATA.models.slice()"))
                self.assertIn("Input", page.locator("#daily-thead").inner_text())
                with page.expect_download() as download_info:
                    page.locator("#daily-csv-btn").click()
                download = download_info.value
                self.assertEqual("tokens-daily-models.csv", download.suggested_filename)
                csv_text = Path(download.path()).read_text(encoding="utf-8-sig")
                self.assertIn("component_coverage", csv_text)
                self.assertIn("2026-02-05", csv_text)
                self.assertNotIn("2026-02-04", csv_text)
                for theme in ("light", "dark"):
                    for language in ("zh", "en"):
                        page.evaluate("theme => applyTheme(theme)", theme)
                        page.evaluate("language => applyLanguage(language,false)", language)
                        self.assertEqual(
                            "Compare GLM" if language == "en" else "GLM 对比",
                            compare_button.inner_text(),
                        )
                        self.assertIn(
                            "Component coverage" if language == "en" else "分量完整性",
                            page.locator("#daily-thead").inner_text(),
                        )
                        self.assertLessEqual(
                            page.evaluate("document.documentElement.scrollWidth"), width + 1,
                            (width, theme, language, page.evaluate("""() => [...document.querySelectorAll('body *')].filter(el=>{const r=el.getBoundingClientRect();if(!r.width||r.right<=innerWidth+1)return false;for(let p=el.parentElement;p&&p!==document.body;p=p.parentElement)if(['auto','scroll','hidden','clip'].includes(getComputedStyle(p).overflowX))return false;return true;}).sort((a,b)=>b.getBoundingClientRect().right-a.getBoundingClientRect().right).slice(0,8).map(el=>({id:el.id,classes:el.className,text:el.textContent.slice(0,80),right:el.getBoundingClientRect().right,width:el.getBoundingClientRect().width}))""")),
                        )
                        self.assertLessEqual(
                            page.locator("#glm-compare .scope-tag").evaluate("e=>e.getBoundingClientRect().right"),
                            width + 1,
                        )
                        with page.expect_download() as download_info:
                            page.locator("#daily-csv-btn").click()
                        downloaded = list(csv.DictReader(io.StringIO(
                            Path(download_info.value.path()).read_text(encoding="utf-8-sig")
                        )))
                        self.assertEqual(2, len(downloaded))
                        for row in downloaded:
                            self.assertEqual("2026-02-05", row["date"])
                            total = 13 if row["model"] == "glm-5.3-flash" else 11
                            self.assertEqual(str(total), row["total_tokens"])
                            self.assertEqual("1", row["recorded_calls"])
                            self.assertEqual(str(total - 2 * (total // 4)), row["input"])
                            self.assertEqual(str(total // 4), row["output"])
                            self.assertEqual(str(total // 4), row["cache_read"])
                            self.assertEqual("0", row["cache_write"])
                            self.assertEqual("complete", row["component_coverage"])
                            self.assertEqual("exact", row["token_precision"])
                            self.assertEqual("exact", row["call_precision"])
                            self.assertEqual("2026-02-05", row["scope"])
                page.evaluate("applyLanguage('zh',false)")
                page.locator("#filter-all").click()

                # Keyboard activation returns to the full report.
                all_button = page.locator(
                    '#range-presets .range-btn[data-range="all"]'
                )
                all_button.focus()
                page.keyboard.press("Enter")
                page.wait_for_function("()=>state.range==='all'")
                self.assertIn("全部报告", page.locator("#range-ledger").inner_text())
                self.assertNotIn("range=", page.url)
                self.assertGreater(page.locator("#daily-tbody tr").count(), 3)

                # Re-applying an out-of-range custom day clears the stale focus.
                page.evaluate(
                    "() => { state.focusPeriod='2026-01-01'; renderDataViews(); }"
                )
                page.locator('#range-presets .range-btn[data-range="custom"]').click()
                date_input.fill("2026-02-05")
                date_input.press("Escape")
                date_input.press("Tab")
                date_input.dispatch_event("change")
                page.wait_for_function(
                    "()=>state.range==='custom'&&state.rangeDate==='2026-02-05'"
                )
                self.assertIsNone(page.evaluate("state.focusPeriod"))
                overflow = page.evaluate("""() => [...document.querySelectorAll('body *')].filter(el=>{const r=el.getBoundingClientRect();if(!r.width||r.right<=innerWidth+1)return false;for(let p=el.parentElement;p&&p!==document.body;p=p.parentElement)if(['auto','scroll','hidden','clip'].includes(getComputedStyle(p).overflowX))return false;return true;}).sort((a,b)=>b.getBoundingClientRect().right-a.getBoundingClientRect().right).slice(0,16).map(el=>({id:el.id,tag:el.tagName,classes:el.className,section:el.closest('section')?.id,text:el.textContent.slice(0,80),right:el.getBoundingClientRect().right,width:el.getBoundingClientRect().width}))""")
                self.assertLessEqual(
                    page.evaluate("document.documentElement.scrollWidth"), width + 1,
                    overflow,
                )
                self.assertEqual([], page_errors)
                self.assertEqual([], console_errors)
            finally:
                context.close()

    def test_glm_variants_are_independently_filterable_with_overflow(self):
        for width in (1280, 320, 390):
            context, page, page_errors, console_errors = self.new_page(
                path=self._glm_path, viewport={"width": width, "height": 820}
            )
            try:
                page.evaluate("setGran('day')")
                page.evaluate("() => { state.focusPeriod='2026-02-05'; renderDataViews(); }")
                for theme in ("light", "dark"):
                    page.evaluate("theme => applyTheme(theme)", theme)
                    for name, total in (("glm-5.3", 11), ("glm-5.3-flash", 13)):
                        self.assertEqual(1, page.locator('#filters input[value="' + name + '"]').count())
                        page.evaluate("name => setModels([name])", name)
                        page.wait_for_function("total => document.querySelector('#k-total').textContent.trim() === String(total)", arg=total)
                        self.assertEqual(str(total), page.locator("#k-total").inner_text().strip())
                        self.assertEqual(total, page.evaluate("selectedRows().reduce((n,r)=>n+r.total,0)"))
                        self.assertNotIn(name, page.locator("#other-model-summary").inner_text())
                self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth"), width + 1)
                self.assertEqual([], page_errors)
                self.assertEqual([], console_errors)
            finally:
                context.close()

    def test_other_names_are_visible_beside_filters_and_follow_period(self):
        context, page, page_errors, console_errors = self.new_page(path=self._visible_other_path)
        try:
            summary = page.locator("#other-model-summary")
            self.assertTrue(summary.is_visible())
            self.assertIn("overflow-small", summary.inner_text())
            self.assertIn("20 Token", summary.inner_text())
            self.assertIn("共用 Other 颜色和筛选", summary.inner_text())
            self.assertEqual(0, summary.locator("details, button, input, img").count())
            self.assertIsNone(page.evaluate("window.__otherXss"))
            self.assertIn("未识别的剩余量", summary.inner_text())
            page.locator('#donut-legend [data-model-toggle="other"]').click()
            self.assertIn("Other 分组未选中", summary.inner_text())
            self.assertIn("20 Token", summary.inner_text())
            page.evaluate("() => { state.focusPeriod='2026-01-01'; renderDataViews(); }")
            self.assertIn("13 Token", summary.inner_text())
            self.assertNotIn("20 Token", summary.inner_text())
            page.evaluate("() => { state.focusPeriod='2026-02-01'; renderDataViews(); }")
            self.assertIn("7 Token", summary.inner_text())
            self.assertNotIn("13 Token", summary.inner_text())
            page.evaluate("setGran('day')")
            page.evaluate("() => { state.focusPeriod='2026-01-07'; renderDataViews(); }")
            self.assertIn("13 Token", summary.inner_text())
            page.evaluate("setGran('week')")
            page.evaluate("() => { state.focusPeriod='2026-01-05'; renderDataViews(); }")
            self.assertIn("13 Token", summary.inner_text())
            page.evaluate("applyLanguage('en', false)")
            self.assertIn("share the Other color and filter", summary.inner_text())
            self.assertIn("Other group is not selected", summary.inner_text())
            page.evaluate("applyLanguage('zh', false)")
            self.assertIn("共用 Other 颜色和筛选", summary.inner_text())
            page.evaluate("() => { DATA.other_models=[]; renderDataViews(); }")
            self.assertNotIn("overflow-small", summary.inner_text())
            self.assertIn("暂无可展示的具体模型名", summary.inner_text())
            self.assertEqual([], page_errors)
            self.assertEqual([], console_errors)
        finally:
            context.close()

    def test_other_summary_mobile_themes_and_no_other(self):
        for width in (320, 390):
            context, page, page_errors, console_errors = self.new_page(
                path=self._visible_other_path, viewport={"width": width, "height": 760}
            )
            try:
                for theme in ("light", "dark"):
                    page.evaluate("theme => applyTheme(theme)", theme)
                    page.evaluate("applyLanguage('en', false)")
                    summary = page.locator("#other-model-summary")
                    self.assertIn("overflow-small", summary.inner_text())
                    self.assertIn("older-<img", summary.inner_text())
                    self.assertEqual(0, summary.locator("img").count())
                    self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth"), width + 1)
                self.assertEqual([], page_errors)
                self.assertEqual([], console_errors)
            finally:
                context.close()
        context, page, page_errors, console_errors = self.new_page()
        try:
            self.assertFalse(page.locator("#other-model-summary").is_visible())
            self.assertEqual([], page_errors)
            self.assertEqual([], console_errors)
        finally:
            context.close()

    def test_other_model_names_match_windows_and_escape_html(self):
        context, page, page_errors, console_errors = self.new_page(path=self._overflow_path)
        name = "older-<img src=x onerror=window.__otherXss=1>"
        try:
            self.assertEqual(0, page.locator("#donut-legend img, #delta-list img").count())
            self.assertIsNone(page.evaluate("window.__otherXss"))
            self.assertIn(name, page.locator("#donut-legend").inner_text())
            self.assertIn("70", page.locator("#donut-legend").inner_text())
            page.evaluate("setGran('month')")
            details = page.locator("#delta-list .delta-other-details")
            self.assertEqual(
                ["listitem"] * page.locator("#delta-list > *").count(),
                page.locator("#delta-list > *").evaluate_all(
                    "items => items.map(item => item.getAttribute('role'))"
                ),
            )
            self.assertGreaterEqual(
                details.locator("summary").evaluate("el => el.getBoundingClientRect().height"),
                44,
            )
            details.locator("summary").click()
            row = details.locator("tbody tr", has=page.locator("th", has_text=name))
            self.assertEqual(["60", "10", "-50"], row.locator("td").all_inner_texts())
            remainder = details.locator("tbody tr", has_text="未识别的剩余量")
            self.assertEqual(["5", "5", "0"], remainder.locator("td").all_inner_texts())
            self.assertEqual(0, details.locator("button[data-delta-model]").count())
            self.assertIsNone(page.evaluate("window.__otherXss"))
            self.assertIn(name, page.locator("#donut-legend").text_content())
            self.assertEqual([], page_errors)
            self.assertEqual([], console_errors)
        finally:
            context.close()

    def test_other_details_follow_filter_and_degrade_without_names(self):
        context, page, page_errors, console_errors = self.new_page(path=self._overflow_path)
        try:
            page.evaluate("setGran('month')")
            page.locator('#donut-legend [data-model-toggle="other"]').click()
            self.assertIn("70", page.locator("#donut-legend").text_content())
            self.assertEqual(0, page.locator("#delta-list .delta-other-details").count())
            page.locator('#donut-legend [data-model-toggle="other"]').click()
            page.evaluate("() => { DATA.other_models = []; renderDonut(); renderAttribution(); }")
            self.assertEqual("未识别的剩余量", page.locator('#donut-legend [data-model-toggle="other"] span:nth-child(2)').inner_text())
            self.assertEqual(0, page.locator("#delta-list .delta-other-details").count())
            page.evaluate("applyLanguage('en', false)")
            page.evaluate("renderDonut()")
            self.assertEqual("Unidentified remainder", page.locator('#donut-legend [data-model-toggle="other"] span:nth-child(2)').inner_text())
            self.assertEqual([], page_errors)
            self.assertEqual([], console_errors)
        finally:
            context.close()

    def test_other_details_mobile_and_english(self):
        for width in (320, 390):
            context, page, page_errors, console_errors = self.new_page(
                path=self._overflow_path, viewport={"width": width, "height": 760}
            )
            try:
                page.evaluate("applyLanguage('en', false)")
                page.locator("#delta-list .delta-other-details summary").click()
                self.assertIn("Models within Other", page.locator("#delta-list").inner_text())
                self.assertIn("Unidentified remainder", page.locator("#delta-list").inner_text())
                self.assertEqual(0, page.locator("#delta-list img, #donut-legend img").count())
                metrics = page.evaluate("""() => ({page:document.documentElement.scrollWidth,
                    viewport:document.documentElement.clientWidth})""")
                self.assertLessEqual(metrics["page"], metrics["viewport"] + 1)
                self.assertEqual([], page_errors)
                self.assertEqual([], console_errors)
            finally:
                context.close()

    def test_card_tilt_removed_and_theme_refreshes_inline_model_colors(self):
        context, page, page_errors, console_errors = self.new_page(path=self._overflow_path)
        try:
            page.evaluate("setGran('month')")
            page.evaluate("applyMotion('full')")
            card = page.locator("#section-delta")
            card.hover(position={"x": 22, "y": 22})
            page.wait_for_timeout(80)
            self.assertEqual("", card.evaluate("el => el.style.transform"))
            page.locator("#delta-list button[data-delta-model]").first.click()
            self.assertFalse(page.locator("#delta-evidence").is_hidden())
            before = page.locator("#delta-list .delta-name i").first.evaluate("el => el.style.background")
            page.evaluate("applyTheme('light')")  # 默认已是暗色，切到亮色验证重绘
            after = page.locator("#delta-list .delta-name i").first.evaluate("el => el.style.background")
            self.assertNotEqual(before, after)
            self.assertFalse(page.locator("#delta-evidence").is_hidden())
            self.assertEqual([], page_errors)
            self.assertEqual([], console_errors)
        finally:
            context.close()


    def test_url_theme_first_frame_and_saved_preference(self):
        html = self._path.read_text(encoding="utf-8")
        marker = "</head>"
        self.assertEqual(1, html.count(marker))
        probe = Path(self._tmp.name) / "synthetic-dashboard-theme-probe.html"
        probe.write_text(
            html.replace(marker, "<script>window.__preTheme=document.documentElement.getAttribute('data-theme')</script>" + marker),
            encoding="utf-8",
        )
        for query, saved, scheme, expected in (
            ("dark", "light", "light", "dark"),
            ("light", "dark", "dark", "light"),
            ("auto", "dark", "light", "light"),
            ("auto", "light", "dark", "dark"),
        ):
            context = self._browser.new_context(color_scheme=scheme)
            page = context.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.add_init_script(f"localStorage.setItem('tk-theme', '{saved}')")
            try:
                page.goto(probe.as_uri() + "?t=" + query, wait_until="load")
                page.evaluate("() => { if (typeof setDigAll === 'function') setDigAll(true); }")
                actual = page.evaluate("""() => ({first:window.__preTheme,
                    selected:currentTheme(),effective:effectiveTheme(),saved:localStorage.getItem('tk-theme'),
                    query:new URLSearchParams(location.search).get('t')})""")
                self.assertEqual(None if query == "auto" else query, actual["first"])
                self.assertEqual(query, actual["selected"])
                self.assertEqual(expected, actual["effective"])
                self.assertEqual(saved, actual["saved"])
                self.assertEqual(query, actual["query"])
                self.assertEqual([], errors)
                if query == "auto" and scheme == "light":
                    # Spec 1.1 cycle order: dark -> light -> auto; from auto first click switches to dark, next to light.
                    page.locator("#theme-btn").click()
                    self.assertEqual("dark", page.evaluate("currentTheme()"))
                    self.assertEqual("dark", page.evaluate("localStorage.getItem('tk-theme')"))
                    page.locator("#theme-btn").click()
                    self.assertEqual("light", page.evaluate("currentTheme()"))
                    self.assertEqual("light", page.evaluate("localStorage.getItem('tk-theme')"))
            finally:
                context.close()

    def test_other_zero_net_change_keeps_model_churn_visible(self):
        context, page, page_errors, console_errors = self.new_page(path=self._overflow_path)
        try:
            page.evaluate("""() => {
              const older='older-<img src=x onerror=window.__otherXss=1>';
              DATA.other_models.push({day:'2026-02-04',models:{[older]:50}});
              DATA.month.find(row=>row.period==='2026-02-01').models.other+=50;
              DATA.month.find(row=>row.period==='2026-02-01').total+=50;
              DATA.day.find(row=>row.period==='2026-02-04').models.other+=50;
              DATA.day.find(row=>row.period==='2026-02-04').total+=50;
              invalidateDerived();renderAttribution();
            }""")
            self.assertEqual(0, page.locator('#delta-list [data-delta-model="other"]').count())
            details = page.locator("#delta-list .delta-other-details")
            self.assertEqual(1, details.count())
            details.locator("summary").click()
            self.assertIn("older-<img", details.inner_text())
            self.assertEqual([], page_errors)
            self.assertEqual([], console_errors)
        finally:
            context.close()

    def test_other_change_has_no_misleading_project_evidence_button(self):
        context, page, page_errors, console_errors = self.new_page(path=self._overflow_path)
        try:
            page.evaluate("""() => {
              DATA.month.find(row=>row.period==='2026-02-01').models.other+=60;
              DATA.month.find(row=>row.period==='2026-02-01').total+=60;
              DATA.day.find(row=>row.period==='2026-02-04').models.other+=60;
              DATA.day.find(row=>row.period==='2026-02-04').total+=60;
              DATA.other_models.push({day:'2026-02-04',models:{'older-<img src=x onerror=window.__otherXss=1>':60}});
              invalidateDerived();renderAttribution();
            }""")
            self.assertEqual(0, page.locator('#delta-list button[data-delta-model="other"]').count())
            other_row = page.locator("#delta-list .delta-row", has=page.locator(".delta-name", has_text="Other"))
            self.assertEqual(1, other_row.count())
            self.assertIn("+10", other_row.inner_text())
            self.assertEqual(1, page.locator("#delta-list .delta-other-details").count())
            page.evaluate("() => {deltaEvidenceState.model='other';renderAttribution();}")
            self.assertTrue(page.locator("#delta-evidence").is_hidden())
            self.assertIsNone(page.evaluate("deltaEvidenceState.model"))
            self.assertEqual([], page_errors)
            self.assertEqual([], console_errors)
        finally:
            context.close()

    def test_untimed_overflow_matches_open_window_without_negative_remainder(self):
        context, page, page_errors, console_errors = self.new_page(
            path=self._untimed_overflow_path
        )
        try:
            page.evaluate("setGran('month')")
            details = page.locator("#delta-list .delta-other-details")
            self.assertEqual(1, details.count())
            details.locator("summary").click()
            rows = details.locator("tbody tr")
            self.assertGreaterEqual(rows.count(), 1)
            for row in rows.all():
                for cell in row.locator("td").all_inner_texts()[:2]:
                    self.assertGreaterEqual(int(cell.replace(",", "")), 0)
            self.assertEqual("65", page.evaluate("""() => {
              const result=attributionFor(selectedRows());
              return String(result.parts.find(part=>part.model==='other').curr);
            }"""))
            self.assertIn("60", details.inner_text())
            self.assertEqual([], page_errors)
            self.assertEqual([], console_errors)
        finally:
            context.close()

    def test_sol_variants_are_independently_selectable(self):
        context, page, page_errors, console_errors = self.new_page(path=self._sol_path)
        try:
            legend = page.locator("#donut-legend")
            legend_text = legend.inner_text()
            # Both Sol generations show up as literal, distinct identities.
            self.assertIn("gpt-6-sol", legend_text)
            self.assertIn("gpt-6.1-sol", legend_text)
            old_toggle = legend.locator('[data-model-toggle="gpt-6-sol"]')
            new_toggle = legend.locator('[data-model-toggle="gpt-6.1-sol"]')
            self.assertEqual(1, old_toggle.count())
            self.assertEqual(1, new_toggle.count())
            # Distinct legend swatches prove the two are never merged.
            self.assertNotEqual(
                old_toggle.locator(".ldot").get_attribute("style"),
                new_toggle.locator(".ldot").get_attribute("style"),
            )
            # The newer backend is selectable on its own and stays visible.
            self.assertEqual("true", new_toggle.get_attribute("aria-pressed"))
            new_toggle.click()
            self.assertEqual("false", new_toggle.get_attribute("aria-pressed"))
            self.assertIn("gpt-6.1-sol", page.locator("#donut-legend").inner_text())
            new_toggle.click()
            self.assertEqual("true", new_toggle.get_attribute("aria-pressed"))
            # The command palette lists both as literal, independently runnable rows.
            page.evaluate("openPalette()")
            palette_text = page.locator("#palette-list").inner_text()
            self.assertIn("gpt-6-sol", palette_text)
            self.assertIn("gpt-6.1-sol", palette_text)
            page.evaluate("closePalette()")
            self.assertEqual([], page_errors)
            self.assertEqual([], console_errors)
        finally:
            context.close()

    def test_long_backend_name_wraps_without_horizontal_overflow(self):
        context, page, page_errors, console_errors = self.new_page(
            path=self._sol_path, viewport={"width": 390, "height": 760}
        )
        try:
            name = self._long_backend_name
            selector = f'#donut-legend [data-model-toggle="{name}"]'
            toggle = page.locator(selector)
            self.assertEqual(1, toggle.count())
            # The whole identity survives in the DOM text: nothing is hidden or
            # merged into Other just because the label is long.
            self.assertIn(name, toggle.inner_text())
            metrics = page.evaluate(
                """
                name => {
                  const button = [...document.querySelectorAll('#donut-legend [data-model-toggle]')]
                    .find(node => node.dataset.modelToggle === name);
                  const span = button.querySelector('span:not(.ldot)');
                  const em = button.querySelector('em');
                  const legend = document.querySelector('#donut-legend');
                  const doc = document.documentElement;
                  return {
                    docScroll: doc.scrollWidth, docClient: doc.clientWidth,
                    legendScroll: legend.scrollWidth, legendClient: legend.clientWidth,
                    buttonRight: button.getBoundingClientRect().right,
                    spanRight: span.getBoundingClientRect().right,
                    emRight: em.getBoundingClientRect().right,
                    spanScroll: span.scrollWidth, spanClient: span.clientWidth,
                  };
                }
                """,
                name,
            )
            # The name wraps onto extra lines inside the button instead of
            # spilling past its right edge (that spill is what widened the page).
            self.assertLessEqual(metrics["spanRight"], metrics["buttonRight"] + 1)
            self.assertLessEqual(metrics["emRight"], metrics["buttonRight"] + 1)
            # Wrapping, not clipping: the full label is laid out, no ellipsis cut.
            self.assertLessEqual(metrics["spanScroll"], metrics["spanClient"] + 1)
            # Neither the legend nor the document scrolls sideways at 390px.
            self.assertLessEqual(metrics["legendScroll"], metrics["legendClient"] + 1)
            self.assertLessEqual(metrics["docScroll"], metrics["docClient"] + 1)
            # The long-named model still filters on its own and keeps its seat.
            self.assertEqual("true", toggle.get_attribute("aria-pressed"))
            toggle.click()
            self.assertEqual("false", toggle.get_attribute("aria-pressed"))
            self.assertIn(name, page.locator("#donut-legend").inner_text())
            self.assertIn("gpt-6.1-sol", page.locator("#donut-legend").inner_text())
            toggle.click()
            self.assertEqual("true", toggle.get_attribute("aria-pressed"))
            self.assertEqual([], page_errors)
            self.assertEqual([], console_errors)
        finally:
            context.close()

    def test_faint_color_contrast_meets_aa_in_both_themes(self):
        context, page, page_errors, console_errors = self.new_page()
        try:
            for theme in ("light", "dark"):
                page.evaluate(
                    """async theme => {
                      applyTheme(theme);
                      await new Promise(resolve => requestAnimationFrame(resolve));
                      const targets = ['.mode-scope', '.tabs button.on', '.logo']
                        .map(sel => document.querySelector(sel))
                        .filter(Boolean);
                      const running = targets.flatMap(el =>
                        el.getAnimations().filter(a => a.effect?.getTiming().iterations !== Infinity)
                      );
                      await Promise.allSettled(running.map(a => a.finished));
                    }""",
                    theme,
                )
                ratio = page.evaluate(
                    """
                    () => {
                      const parse=color=>{
                        const value=color.trim();
                        let match=value.match(/^#([0-9a-f]{6})$/i);
                        if(match){
                          return [0,2,4].map(index=>parseInt(match[1].slice(index,index+2),16)/255);
                        }
                        match=value.match(/^#([0-9a-f]{3})$/i);
                        if(match){
                          return [...match[1]].map(part=>parseInt(part+part,16)/255);
                        }
                        match=value.match(/^rgba?\\((.+)\\)$/i);
                        if(match){
                          const parts=match[1].replace(/,/g,' ').split(/[\\s/]+/)
                            .filter(Boolean).slice(0,3);
                          return parts.map(part=>part.endsWith('%')
                            ?parseFloat(part)/100:parseFloat(part)/255);
                        }
                        match=value.match(/^color\\(srgb\\s+(.+)\\)$/i);
                        if(match){
                          return match[1].split(/[\\s/]+/).filter(Boolean)
                            .slice(0,3).map(Number);
                        }
                        throw new Error('Unsupported color: '+value);
                      };
                      const luminance=color=>parse(color).reduce((sum,channel,index)=>{
                        const linear=channel<=.04045
                          ?channel/12.92:Math.pow((channel+.055)/1.055,2.4);
                        return sum+linear*[.2126,.7152,.0722][index];
                      },0);
                      const contrast=(a,b)=>{
                        const first=luminance(a),second=luminance(b);
                        return (Math.max(first,second)+.05)/(Math.min(first,second)+.05);
                      };
                      const styles=getComputedStyle(document.documentElement);
                      return contrast(
                        styles.getPropertyValue('--surface').trim(),
                        styles.getPropertyValue('--faint').trim()
                      );
                    }
                    """
                )
                self.assertGreaterEqual(ratio, 4.5, f"--faint contrast in {theme} theme")
                mode_ratio = page.evaluate(
                    """() => {
                      const rgb = value => value.match(/[\\d.]+/g).slice(0, 3).map(Number);
                      const linear = channel => channel <= .04045
                        ? channel / 12.92 : Math.pow((channel + .055) / 1.055, 2.4);
                      const lum = color => rgb(color).reduce((sum, channel, index) =>
                        sum + linear(channel > 1 ? channel / 255 : channel) * [.2126,.7152,.0722][index], 0);
                      const ratio = (first, second) => {
                        const a = lum(first), b = lum(second);
                        return (Math.max(a, b) + .05) / (Math.min(a, b) + .05);
                      };
                      const scope = getComputedStyle(document.querySelector('.mode-scope'));
                      const selected = getComputedStyle(document.querySelector('.tabs button.on'));
                      const logo = getComputedStyle(document.querySelector('.logo'));
                      return {
                        scope:ratio(scope.color, scope.backgroundColor),
                        tab:ratio(selected.color, selected.backgroundColor),
                        logo:ratio(logo.color, logo.backgroundColor),
                      };
                    }"""
                )
                for name, contrast in mode_ratio.items():
                    self.assertGreaterEqual(contrast, 4.5, f"{name} contrast in {theme} theme")
            self.assertEqual([], page_errors)
            self.assertEqual([], console_errors)
        finally:
            context.close()


    # --- interval lens / peak profile ---------------------------------

    def interval_url(self, query=""):
        return self._interval_path.as_uri() + query

    def click_bar(self, page, period):
        page.locator(f".bar-hit[data-period='{period}']").click()

    def press_bar(self, page, period, key):
        # Keyboard activation parked on a bar. Scrub is cleared first so the
        # keydown handler resolves the period from the focused bar itself.
        # The pointer is also parked off-chart: scrolling a bar into view can
        # fire a pointer-driven setScrubPreview for whatever sits under the
        # stale cursor, and onkeydown prefers scrubState.period over the
        # focused bar, which would silently retarget the lens.
        page.mouse.move(2, 2)
        page.evaluate("clearScrub()")
        page.focus(f".barstack[data-period='{period}']")
        page.locator(f".barstack[data-period='{period}']").dispatch_event(
            "keydown", {"key": key}
        )

    def interval_snapshot(self, page):
        return page.evaluate(
            """
            () => {
              const result = intervalResult();
              return {
                active: intervalState.active,
                start: intervalState.start,
                end: intervalState.end,
                bStart: intervalState.bStart,
                a: result ? result.a.map(row => row.period) : null,
                b: result ? result.b.map(row => row.period) : null,
              };
            }
            """
        )

    def test_interval_month_granularity_builds_equal_length_cross_month_span(self):
        context, page, page_errors, console_errors = self.new_page(
            path=self.interval_url()
        )
        try:
            self.assertEqual("month", page.evaluate("state.gran"))
            self.assertEqual(
                [
                    "2026-02-01",
                    "2026-03-01",
                    "2026-04-01",
                    "2026-05-01",
                    "2026-06-01",
                ],
                page.evaluate("completeIntervalRows().map(row => row.period)"),
            )
            month_tab = page.locator('#tabs [data-gran="month"]')
            self.assertIn("on", month_tab.get_attribute("class"))
            self.assertEqual("true", month_tab.get_attribute("aria-pressed"))
            page.locator("#interval-btn").click()
            self.assertEqual(
                "true", page.locator("#interval-btn").get_attribute("aria-pressed")
            )
            for period in ("2026-02-01", "2026-03-01", "2026-04-01"):
                self.click_bar(page, period)
            snapshot = self.interval_snapshot(page)
            self.assertEqual("2026-02-01", snapshot["start"])
            self.assertEqual("2026-03-01", snapshot["end"])
            self.assertEqual("2026-04-01", snapshot["bStart"])
            self.assertEqual(["2026-02-01", "2026-03-01"], snapshot["a"])
            self.assertEqual(["2026-04-01", "2026-05-01"], snapshot["b"])
            self.assertEqual(
                "A 2026-02 → 2026-03 · B 2026-04 → 2026-05",
                page.inner_text("#interval-prompt"),
            )
            self.assertIn(
                "interval=1&a=2026-02-01&aEnd=2026-03-01&b=2026-04-01",
                page.evaluate("viewParams().toString()"),
            )
            self.assertEqual([], page_errors)
            self.assertEqual([], console_errors)
        finally:
            context.close()

    def test_delta_evidence_exact_windows_keyboard_navigation_and_privacy(self):
        context, page, page_errors, console_errors = self.new_page(
            path=self.interval_url()
        )
        try:
            page.locator("#interval-btn").click()
            for period in ("2026-02-01", "2026-03-01", "2026-04-01"):
                self.click_bar(page, period)
            before = page.evaluate("viewParams().toString()")
            button = page.locator('#delta-list button[data-delta-model="model-a"]')
            button.focus()
            page.keyboard.press("Enter")
            self.assertEqual("true", button.get_attribute("aria-expanded"))
            self.assertEqual(before, page.evaluate("viewParams().toString()"))
            self.assertEqual(None, page.evaluate("state.focusPeriod"))
            self.assertEqual(
                [["2026-02-01", "2026-03-01"], ["2026-04-01", "2026-05-01"]],
                page.evaluate(
                    """() => [
                      deltaEvidenceState.scope && attributionScope(intervalResult()).a.map(x => x.period),
                      attributionScope(intervalResult()).b.map(x => x.period)
                    ]"""
                ),
            )
            windows = page.locator(".delta-evidence-window")
            self.assertEqual(2, windows.count())
            self.assertIn("900 Token", windows.nth(0).inner_text())
            self.assertIn("350 Token", windows.nth(1).inner_text())
            self.assertIn("2026-02-01 → 2026-03-31", windows.nth(0).inner_text())
            self.assertEqual(2, windows.nth(0).locator("[data-delta-period]").count())
            self.assertEqual(2, windows.nth(1).locator("[data-delta-period]").count())
            self.assertIn("interval-fixture", windows.nth(0).inner_text())
            self.assertIn("不能证明项目导致了模型变化", page.inner_text("#delta-evidence"))
            self.assertNotIn("/synthetic/interval-fixture", before)
            self.assertFalse(page.evaluate("Object.keys(localStorage).some(k => k.includes('delta'))"))
            page.locator("#delta-evidence").locator("[data-delta-period='2026-03-01']").click()
            self.assertEqual("2026-03-01", page.evaluate("state.focusPeriod"))
            page.evaluate("renderAttribution()")
            self.assertEqual("2026-03-01", page.evaluate("state.focusPeriod"))
            self.assertEqual([], page_errors)
            self.assertEqual([], console_errors)
        finally:
            context.close()

    def test_delta_evidence_partial_missing_english_escape_and_project_lens(self):
        context, page, page_errors, console_errors = self.new_page(
            path=self.interval_url()
        )
        try:
            page.evaluate("applyLanguage('en',false)")
            page.locator("#interval-btn").click()
            for period in ("2026-02-01", "2026-03-01", "2026-04-01"):
                self.click_bar(page, period)
            page.evaluate(
                """() => {
                  const march = DATA.day_details['2026-03-05'];
                  delete march.cwds;
                  march.top_cwds = [];
                  const april = DATA.day_details['2026-04-07'];
                  delete april.cwds;
                  delete april.top_cwds;
                }"""
            )
            button = page.locator('#delta-list button[data-delta-model="model-a"]')
            button.focus()
            page.keyboard.press("Space")
            self.assertEqual("true", button.get_attribute("aria-expanded"))
            self.assertIn("Some dates retain only top projects", page.inner_text("#delta-evidence"))
            self.assertIn("Some dates lack project details", page.inner_text("#delta-evidence"))
            self.assertIn("cannot be broken down by project", page.inner_text("#delta-evidence"))
            page.evaluate("delete DATA.day_details['2026-04-07']")
            page.evaluate("renderDeltaEvidence(attributionScope(intervalResult()),intervalResult().parts)")
            self.assertTrue(page.evaluate("deltaEvidenceWindow('model-a',['2026-04-07'],100).missing"))
            self.assertIn("Some dates lack project details", page.inner_text("#delta-evidence"))
            self.assertEqual("true", page.locator("#interval-btn").get_attribute("aria-pressed"))
            untranslated = page.evaluate(
                """() => {
                  const root = document.getElementById('section-delta'), out = [];
                  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
                  while (walker.nextNode()) if (walker.currentNode.parentElement?.getClientRects().length &&
                    /[㐀-鿿]/.test(walker.currentNode.nodeValue)) out.push(walker.currentNode.nodeValue.trim());
                  for (const el of root.querySelectorAll('[aria-label],[title]'))
                    for (const name of ['aria-label','title']) if (/[㐀-鿿]/.test(el.getAttribute(name)||''))
                      out.push(el.getAttribute(name));
                  return out;
                }"""
            )
            self.assertEqual([], untranslated)
            page.keyboard.press("Escape")
            self.assertTrue(page.locator("#delta-evidence").is_hidden())
            self.assertEqual("false", button.get_attribute("aria-expanded"))
            self.assertEqual("true", page.locator("#interval-btn").get_attribute("aria-pressed"))
            self.assertEqual("model-a", button.get_attribute("data-delta-model"))
            self.assertEqual([], page_errors)
            self.assertEqual([], console_errors)
        finally:
            context.close()

    def test_delta_evidence_project_navigation_preserves_global_filters(self):
        context, page, page_errors, console_errors = self.new_page(
            path=self.interval_url()
        )
        try:
            page.locator("#interval-btn").click()
            for period in ("2026-02-01", "2026-03-01", "2026-04-01"):
                self.click_bar(page, period)
            page.locator('#delta-list button[data-delta-model="model-a"]').click()
            previous = page.evaluate("[...state.models].sort()")
            page.locator("#delta-evidence [data-delta-project]").first.click()
            self.assertEqual(previous, page.evaluate("[...state.models].sort()"))
            self.assertEqual(None, page.evaluate("state.focusPeriod"))
            self.assertIn("interval-fixture", page.locator("#project-select").input_value())
            self.assertTrue(page.locator("#section-project").is_visible())
            self.assertEqual([], page_errors)
            self.assertEqual([], console_errors)
        finally:
            context.close()

    def test_delta_evidence_uses_open_period_elapsed_days(self):
        context, page, page_errors, console_errors = self.new_page(
            path=self.interval_url()
        )
        try:
            page.evaluate("""() => {
              DATA.generated = '2026-06-10T12:00:00';
              renderAttribution();
            }""")
            page.locator('#delta-list button[data-delta-model="model-b"]').click()
            evidence = page.evaluate("""() => {
              const scope = attributionScope(null);
              return {
                aDays:scope.aDays,
                bDays:scope.bDays,
                a:deltaEvidenceWindow('model-b',scope.aDays,200).total,
                b:deltaEvidenceWindow('model-b',scope.bDays,210).total,
              };
            }""")
            self.assertEqual("2026-05-01", evidence["aDays"][0])
            self.assertEqual("2026-05-09", evidence["aDays"][-1])
            self.assertEqual("2026-06-01", evidence["bDays"][0])
            self.assertEqual("2026-06-09", evidence["bDays"][-1])
            self.assertEqual((200, 210), (evidence["a"], evidence["b"]))
            windows = page.locator(".delta-evidence-window")
            self.assertIn("2026-05-01 → 2026-05-09", windows.first.inner_text())
            self.assertIn("2026-06-01 → 2026-06-09", windows.last.inner_text())
            self.assertEqual([], page_errors)
            self.assertEqual([], console_errors)
        finally:
            context.close()

    def test_delta_evidence_mobile_geometry(self):
        for width in (320, 390):
            context, page, page_errors, console_errors = self.new_page(
                path=self.interval_url(), viewport={"width": width, "height": 800}
            )
            try:
                page.evaluate("""() => {
                  intervalState.active = true;
                  intervalState.start = '2026-02-01';
                  intervalState.end = '2026-03-01';
                  intervalState.bStart = '2026-04-01';
                  renderAttribution();
                }""")
                page.locator('#delta-list button[data-delta-model="model-a"]').click()
                self.assertTrue(page.locator("#delta-evidence").is_visible())
                self.assertEqual(
                    1,
                    page.evaluate(
                        "getComputedStyle(document.querySelector('.delta-evidence-grid')).gridTemplateColumns.split(' ').length"
                    ),
                )
                self.assertLessEqual(
                    page.evaluate("document.documentElement.scrollWidth"), width
                )
                self.assertEqual([], page_errors)
                self.assertEqual([], console_errors)
            finally:
                context.close()

    def test_interval_day_granularity_keyboard_and_click_select_same_span(self):
        context, page, page_errors, console_errors = self.new_page(
            path=self.interval_url("?gran=day")
        )
        try:
            page.locator('#tabs [data-gran="day"]').click()
            self.assertEqual(
                [
                    "2026-02-03",
                    "2026-02-04",
                    "2026-03-05",
                    "2026-04-07",
                    "2026-05-09",
                    "2026-06-01",
                    "2026-06-02",
                    "2026-06-03",
                    "2026-06-04",
                ],
                page.evaluate("completeIntervalRows().map(row => row.period)"),
            )
            page.locator("#interval-btn").click()
            for period in ("2026-06-01", "2026-06-02", "2026-06-03"):
                self.click_bar(page, period)
            clicked = self.interval_snapshot(page)
            self.assertEqual(["2026-06-01", "2026-06-02"], clicked["a"])
            self.assertEqual(["2026-06-03", "2026-06-04"], clicked["b"])
            self.assertEqual(
                "A 06-01 → 06-02 · B 06-03 → 06-04",
                page.inner_text("#interval-prompt"),
            )
            self.assertEqual(
                "gran=day&interval=1&a=2026-06-01&aEnd=2026-06-02&b=2026-06-03",
                page.evaluate("viewParams().toString()"),
            )
            self.assertIn(
                "interval-a",
                page.locator(".barstack[data-period='2026-06-01']").get_attribute("class"),
            )
            self.assertIn(
                "interval-b",
                page.locator(".barstack[data-period='2026-06-03']").get_attribute("class"),
            )
            self.assertIn(
                "已选 A 时段",
                page.locator(".barstack[data-period='2026-06-01']").get_attribute("aria-label"),
            )
            self.assertIn(
                "已选 B 时段",
                page.locator(".barstack[data-period='2026-06-03']").get_attribute("aria-label"),
            )
            self.assertEqual(
                1,
                page.evaluate(
                    """document.querySelectorAll('#bar .barstack[tabindex="0"]').length"""
                ),
            )
            self.assertEqual(9, page.locator("#bar .barstack[role=button]").count())
            self.assertEqual([], page_errors)
            self.assertEqual([], console_errors)
        finally:
            context.close()

        # The keyboard path over the same bars must produce the same span.
        context, page, page_errors, console_errors = self.new_page(
            path=self.interval_url("?gran=day")
        )
        try:
            page.locator("#interval-btn").click()
            for period in ("2026-06-01", "2026-06-02", "2026-06-03"):
                self.press_bar(page, period, "Enter")
            self.assertEqual(clicked, self.interval_snapshot(page))
            page.keyboard.press("Escape")
            self.assertFalse(page.evaluate("intervalState.active"))
            self.assertIsNone(page.evaluate("intervalState.start"))
            self.assertEqual(
                "false", page.locator("#interval-btn").get_attribute("aria-pressed")
            )
            self.assertEqual([], page_errors)
            self.assertEqual([], console_errors)
        finally:
            context.close()

    def test_mouse_drag_selects_a_then_click_selects_b(self):
        context, page, page_errors, console_errors = self.new_page(
            path=self.interval_url("?gran=day")
        )
        try:
            page.locator("#interval-btn").click()
            page.locator(".bar-hit[data-period='2026-06-01']").scroll_into_view_if_needed()
            start = page.locator(".bar-hit[data-period='2026-06-01']").bounding_box()
            end = page.locator(".bar-hit[data-period='2026-06-02']").bounding_box()
            page.mouse.move(start["x"] + start["width"] / 2, start["y"] + 30)
            page.mouse.down()
            page.mouse.move(end["x"] + end["width"] / 2, end["y"] + 30, steps=5)
            page.mouse.up()
            self.assertEqual("2026-06-01", page.evaluate("intervalState.start"))
            self.assertEqual("2026-06-02", page.evaluate("intervalState.end"))
            self.click_bar(page, "2026-06-03")
            self.assertEqual(
                ["2026-06-03", "2026-06-04"], self.interval_snapshot(page)["b"]
            )
            self.assertEqual([], page_errors)
            self.assertEqual([], console_errors)
        finally:
            context.close()

    def test_interval_and_peak_copy_is_english_in_browser(self):
        context, page, page_errors, console_errors = self.new_page(
            path=self.interval_url("?gran=day")
        )
        try:
            page.evaluate("applyLanguage('en',false)")
            page.locator("#interval-btn").click()
            for period in ("2026-06-01", "2026-06-02", "2026-06-03"):
                self.click_bar(page, period)
            self.assertEqual(
                "A 06-01 → 06-02 · B 06-03 → 06-04",
                page.inner_text("#interval-prompt"),
            )
            page.locator("#peak-btn").click()
            self.assertIn(
                "Previous period 300", page.inner_text("#peak-content .peak-lead")
            )
            untranslated = page.evaluate(
                """() => {
                  const visible = element => element.getClientRects().length &&
                    !element.closest('script,style,[hidden]') &&
                    getComputedStyle(element).display !== 'none';
                  const leftovers = [];
                  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
                  while (walker.nextNode()) {
                    const node = walker.currentNode;
                    if (node.parentElement && visible(node.parentElement) &&
                        /[㐀-鿿]/.test(node.nodeValue) &&
                        node.parentElement.id !== 'lang-btn')
                      leftovers.push(node.nodeValue.trim());
                  }
                  for (const element of document.querySelectorAll('[aria-label],[title],[placeholder]')) {
                    if (!visible(element)) continue;
                    for (const name of ['aria-label','title','placeholder']) {
                      const value = element.getAttribute(name);
                      if (value && /[㐀-鿿]/.test(value)) leftovers.push(name + ': ' + value);
                    }
                  }
                  return leftovers;
                }"""
            )
            self.assertEqual([], untranslated)
            self.assertEqual([], page_errors)
            self.assertEqual([], console_errors)
        finally:
            context.close()

    def test_peak_profile_previous_period_and_empty_state(self):
        context, page, page_errors, console_errors = self.new_page(
            path=self.interval_url("?gran=day")
        )
        try:
            self.assertEqual("2026-02-04", page.evaluate("peakPeriod()"))
            self.assertEqual("false", page.locator("#peak-btn").get_attribute("aria-expanded"))
            self.press_bar(page, "2026-02-04", "p")
            self.assertEqual("2026-02-04", page.evaluate("peakState.period"))
            self.assertEqual("峰值剖面 · 02-04", page.inner_text("#peak-heading"))
            self.assertEqual("true", page.locator("#peak-btn").get_attribute("aria-expanded"))
            self.assertFalse(page.locator("#peak-profile").is_hidden())
            lead = page.inner_text("#peak-content .peak-lead")
            self.assertIn("900 Token", lead)
            self.assertIn("前一期 300", lead)
            self.assertIn("+600", lead)
            page.keyboard.press("Escape")
            self.assertIsNone(page.evaluate("peakState.period"))
            self.assertTrue(page.locator("#peak-profile").is_hidden())
            self.assertEqual("false", page.locator("#peak-btn").get_attribute("aria-expanded"))
            self.assertEqual([], page_errors)
            self.assertEqual([], console_errors)
        finally:
            context.close()

        context, page, page_errors, console_errors = self.new_page(
            path=self.interval_url()
        )
        try:
            # Default month view: the peak is the first complete month, so there
            # is no complete consecutive prior period and the empty state shows.
            self.assertEqual("2026-02-01", page.evaluate("peakPeriod()"))
            self.assertEqual(
                "2026-02-01",
                page.evaluate("completeIntervalRows().map(row => row.period)[0]"),
            )
            page.locator("#peak-btn").click()
            self.assertEqual("true", page.locator("#peak-btn").get_attribute("aria-expanded"))
            self.assertEqual("峰值剖面 · 2026-02", page.inner_text("#peak-heading"))
            self.assertIn("无完整相邻前期可比", page.inner_text("#peak-content .peak-lead"))
            self.assertEqual([], page_errors)
            self.assertEqual([], console_errors)
        finally:
            context.close()

    def test_interval_and_peak_restore_from_url(self):
        context, page, page_errors, console_errors = self.new_page(
            path=self.interval_url(
                "?gran=day&interval=1&a=2026-06-01&aEnd=2026-06-02&b=2026-06-03"
            )
        )
        try:
            snapshot = self.interval_snapshot(page)
            self.assertTrue(snapshot["active"])
            self.assertEqual("2026-06-01", snapshot["start"])
            self.assertEqual("2026-06-02", snapshot["end"])
            self.assertEqual("2026-06-03", snapshot["bStart"])
            self.assertEqual(["2026-06-01", "2026-06-02"], snapshot["a"])
            self.assertEqual(["2026-06-03", "2026-06-04"], snapshot["b"])
            self.assertEqual(
                "true", page.locator("#interval-btn").get_attribute("aria-pressed")
            )
            self.assertEqual([], page_errors)
            self.assertEqual([], console_errors)
        finally:
            context.close()

        context, page, page_errors, console_errors = self.new_page(
            path=self.interval_url("?peak=2026-02-01")
        )
        try:
            self.assertEqual("2026-02-01", page.evaluate("peakState.period"))
            self.assertFalse(page.locator("#peak-profile").is_hidden())
            self.assertEqual("峰值剖面 · 2026-02", page.inner_text("#peak-heading"))
            self.assertIn("无完整相邻前期可比", page.inner_text("#peak-content .peak-lead"))
            self.assertEqual([], page_errors)
            self.assertEqual([], console_errors)
        finally:
            context.close()

    def test_interval_lens_leaves_normal_scrub_untouched(self):
        context, page, page_errors, console_errors = self.new_page(
            path=self.interval_url("?gran=day")
        )
        try:
            # Lens closed: a bar click still commits the time probe.
            self.click_bar(page, "2026-06-02")
            self.assertEqual("2026-06-02", page.evaluate("state.focusPeriod"))
            page.evaluate("clearFocus()")
            self.assertIsNone(page.evaluate("state.focusPeriod"))

            # Preview plumbing still works while the lens is closed.
            page.evaluate("setScrubPreview(5,'test',false,false)")
            self.assertEqual(1, page.locator("#bar .barstack.scrub-preview").count())
            self.assertEqual(1, page.locator("#tbody tr.row-linked").count())
            page.evaluate("clearScrub()")
            self.assertEqual(0, page.locator("#bar .barstack.scrub-preview").count())
            self.assertEqual(0, page.locator("#tbody tr.row-linked").count())

            # Lens open: a bar click feeds the lens instead of the probe.
            page.locator("#interval-btn").click()
            self.click_bar(page, "2026-06-03")
            self.assertIsNone(page.evaluate("state.focusPeriod"))
            self.assertEqual("2026-06-03", page.evaluate("intervalState.start"))
            self.assertFalse(
                page.evaluate("!!document.querySelector('#tbody tr.row-focused')")
            )

            page.keyboard.press("Escape")
            self.assertFalse(page.evaluate("intervalState.active"))
            self.assertIsNone(page.evaluate("state.focusPeriod"))
            self.assertEqual([], page_errors)
            self.assertEqual([], console_errors)
        finally:
            context.close()


    CALENDAR_PARTS = (
        "", "-heading", "-note", "-prev", "-next", "-return", "-month",
        "-grid", "-readout", "-status", "-legend",
    )

    def test_date_strip_defaults_to_seven_accessible_days_with_collapsed_picker(self):
        expected_days = [
            "2026-06-26", "2026-06-27", "2026-06-28", "2026-06-29",
            "2026-06-30", "2026-07-01", "2026-07-02",
        ]
        for width in (1280, 390, 320):
            context, page, page_errors, console_errors = self.new_page(
                viewport={"width": width, "height": 820}, reduced_motion="reduce"
            )
            try:
                page.wait_for_function(
                    "()=>typeof calendarState!=='undefined'&&"
                    "calendarState.stripEnd==='2026-07-02'&&"
                    "document.querySelectorAll('#daily-date-strip [data-strip-day]')"
                    ".length===7"
                )
                for theme in ("light", "dark"):
                    for language in ("zh", "en"):
                        with self.subTest(width=width, theme=theme, language=language):
                            page.evaluate("theme=>applyTheme(theme)", theme)
                            page.evaluate(
                                "language=>applyLanguage(language,false)", language
                            )
                            root = page.locator("#daily-calendar")
                            strip = page.locator("#daily-date-strip")
                            picker = page.locator("#daily-calendar-picker")
                            toggle = page.locator("#daily-calendar-toggle")
                            root.scroll_into_view_if_needed()
                            self.assertTrue(root.is_visible())
                            self.assertTrue(strip.is_visible())
                            self.assertEqual("group", strip.get_attribute("role"))
                            self.assertTrue(strip.evaluate(r"""el => {
                              const ids=(el.getAttribute('aria-labelledby')||'')
                                .split(/\s+/).filter(Boolean);
                              return (el.getAttribute('aria-label')||'').trim() ||
                                ids.map(id=>document.getElementById(id)?.textContent||'')
                                  .join(' ').trim();
                            }"""))
                            self.assertEqual("DETAILS", picker.evaluate("e=>e.tagName"))
                            self.assertEqual("SUMMARY", toggle.evaluate("e=>e.tagName"))
                            self.assertTrue(toggle.evaluate(
                                "e=>e.parentElement.id==='daily-calendar-picker'"
                            ))
                            self.assertFalse(picker.evaluate("e=>e.open"))
                            self.assertFalse(
                                page.locator("#daily-calendar-grid").is_visible()
                            )
                            self.assertFalse(
                                page.locator("#daily-calendar-prev").is_visible()
                            )
                            buttons = strip.locator("button[data-strip-day]")
                            self.assertEqual(expected_days, buttons.evaluate_all(
                                "els=>els.map(e=>e.dataset.stripDay)"
                            ))
                            self.assertEqual(["false"] * 7, buttons.evaluate_all(
                                "els=>els.map(e=>e.getAttribute('aria-pressed'))"
                            ))
                            self.assertEqual(1, buttons.evaluate_all(
                                "els=>els.filter(e=>e.tabIndex===0).length"
                            ))
                            self.assertEqual([-1] * 6 + [0], buttons.evaluate_all(
                                "els=>els.map(e=>e.tabIndex).sort((a,b)=>a-b)"
                            ))
                            for item in buttons.evaluate_all("""els=>els.map(el=>{
                              const r=el.getBoundingClientRect();
                              return {day:el.dataset.stripDay,
                                aria:el.getAttribute('aria-label')||'',
                                width:r.width,height:r.height};
                            })"""):
                                self.assertIn(item["day"], item["aria"])
                                self.assertGreaterEqual(item["width"], 44, item)
                                self.assertGreaterEqual(item["height"], 44, item)
                            missing = strip.locator('[data-strip-day="2026-06-26"]')
                            self.assertIn("—", missing.inner_text())
                            self.assertIn("250", strip.locator(
                                '[data-strip-day="2026-07-01"]'
                            ).get_attribute("aria-label"))
                            visible_days = strip.evaluate("""el=>{
                              const r=el.getBoundingClientRect();
                              const left=Math.max(0,r.left),right=Math.min(innerWidth,r.right);
                              return [...el.querySelectorAll('button[data-strip-day]')]
                                .filter(button=>{const b=button.getBoundingClientRect();
                                  return b.left>=left-1&&b.right<=right+1;}).length;
                            }""")
                            self.assertGreaterEqual(visible_days, 4)
                            if width == 1280:
                                self.assertEqual(7, visible_days)
                            self.assertLessEqual(page.evaluate(
                                "document.documentElement.scrollWidth"
                            ), width + 1)
                self.assertEqual([], page_errors)
                self.assertEqual([], console_errors)
            finally:
                context.close()

    def test_date_strip_keyboard_crosses_month_and_selection_matches_scope_and_csv(self):
        context, page, page_errors, console_errors = self.new_page(
            reduced_motion="reduce"
        )
        try:
            page.wait_for_function(
                "()=>typeof calendarState!=='undefined'&&"
                "calendarState.stripEnd==='2026-07-02'&&"
                "document.querySelectorAll('#daily-date-strip [data-strip-day]')"
                ".length===7"
            )
            before = page.evaluate(
                "({range:state.range,date:state.rangeDate,url:location.href,"
                "total:document.querySelector('#k-total').textContent,"
                "daily:document.querySelector('#daily-tbody').textContent})"
            )
            page.locator('#daily-date-strip [data-strip-day="2026-06-30"]').focus()
            for key, expected in (
                ("ArrowRight", "2026-07-01"),
                ("ArrowLeft", "2026-06-30"),
                ("Home", "2026-06-26"),
                ("ArrowLeft", "2026-06-26"),
                ("End", "2026-07-02"),
                ("ArrowRight", "2026-07-02"),
                ("ArrowLeft", "2026-07-01"),
            ):
                page.keyboard.press(key)
                self.assertEqual(expected, page.evaluate(
                    "document.activeElement.dataset.stripDay"
                ), key)
                self.assertEqual(expected, page.evaluate("calendarState.stripFocusDay"))
                self.assertEqual(1, page.locator(
                    '#daily-date-strip button[data-strip-day][tabindex="0"]'
                ).count())
                self.assertEqual([], page.locator(
                    '#daily-date-strip [aria-pressed="true"]'
                ).evaluate_all("els=>els.map(e=>e.dataset.stripDay)"))
                self.assertEqual(before, page.evaluate(
                    "({range:state.range,date:state.rangeDate,url:location.href,"
                    "total:document.querySelector('#k-total').textContent,"
                    "daily:document.querySelector('#daily-tbody').textContent})"
                ), "moving strip focus must not select a statistical range")
            page.keyboard.press("Enter")
            page.wait_for_function(
                "()=>state.range==='custom'&&state.rangeDate==='2026-07-01'&&"
                "calendarState.stripEnd==='2026-07-01'"
            )
            self.assertEqual("daily-table-region", page.evaluate("document.activeElement.id"))
            self.assertFalse(page.locator("#daily-calendar-picker").evaluate("e=>e.open"))
            self.assertEqual(["2026-07-01"], page.locator(
                '#daily-date-strip [aria-pressed="true"]'
            ).evaluate_all("els=>els.map(e=>e.dataset.stripDay)"))
            self.assertEqual("250", page.locator("#k-total").inner_text().strip())
            self.assertIn("2026-07-01", page.locator("#range-ledger").inner_text())
            self.assertIn("range=custom", page.url)
            self.assertIn("date=2026-07-01", page.url)
            self.assertIn("2026-07-01", page.locator("#daily-tbody").inner_text())
            self.assertNotIn("2026-07-02", page.locator("#daily-tbody").inner_text())
            with page.expect_download() as download_info:
                page.locator("#daily-csv-btn").click()
            self.assertEqual("tokens-daily-models.csv", download_info.value.suggested_filename)
            rows = list(csv.DictReader(io.StringIO(
                Path(download_info.value.path()).read_text(encoding="utf-8-sig")
            )))
            self.assertEqual(2, len(rows))
            self.assertEqual({"model-a", "model-b"}, {row["model"] for row in rows})
            for row in rows:
                self.assertEqual("2026-07-01", row["date"])
                self.assertEqual("2026-07-01", row["scope"])
                self.assertEqual("100" if row["model"] == "model-a" else "150",
                                 row["total_tokens"])
                self.assertEqual("1", row["recorded_calls"])
                self.assertEqual("exact", row["token_precision"])
                self.assertEqual("exact", row["call_precision"])

            # Filtering refreshes the same days, rather than following the latest
            # record for the newly selected model or changing the date range.
            strip_days = page.locator("#daily-date-strip [data-strip-day]").evaluate_all(
                "els=>els.map(e=>e.dataset.stripDay)"
            )
            page.locator("#daily-csv-btn").focus()
            page.evaluate("setModels(new Set(['model-a']))")
            self.assertEqual(strip_days, page.locator(
                "#daily-date-strip [data-strip-day]"
            ).evaluate_all("els=>els.map(e=>e.dataset.stripDay)"))
            self.assertEqual("2026-07-01", page.evaluate("calendarState.stripEnd"))
            self.assertEqual("2026-07-01", page.evaluate("state.rangeDate"))
            self.assertEqual("100", page.locator("#k-total").inner_text().strip())
            self.assertIn("100", page.locator(
                '#daily-date-strip [data-strip-day="2026-07-01"]'
            ).get_attribute("aria-label"))
            self.assertEqual("daily-csv-btn", page.evaluate("document.activeElement.id"))

            # Space activates a no-record day too; it must not be a disabled cell
            # or silently keep the previous day's statistics.
            page.locator("#daily-calendar-toggle").click()
            page.wait_for_function("()=>document.querySelector('#daily-calendar-picker').open")
            page.locator('#daily-date-strip [data-strip-day="2026-06-30"]').focus()
            page.keyboard.press("Space")
            page.wait_for_function(
                "()=>state.range==='custom'&&state.rangeDate==='2026-06-30'&&"
                "calendarState.stripEnd==='2026-06-30'"
            )
            self.assertEqual("0", page.locator("#k-total").inner_text().strip())
            self.assertEqual("daily-table-region", page.evaluate("document.activeElement.id"))
            self.assertFalse(page.locator("#daily-calendar-picker").evaluate("e=>e.open"))
            self.assertEqual(["2026-06-30"], page.locator(
                '#daily-date-strip [aria-pressed="true"]'
            ).evaluate_all("els=>els.map(e=>e.dataset.stripDay)"))
            self.assertEqual([], page_errors)
            self.assertEqual([], console_errors)
        finally:
            context.close()

    def test_calendar_native_toggle_escape_and_redraw_preserve_open_state_and_focus(self):
        context, page, page_errors, console_errors = self.new_page(
            path=self._interval_path, reduced_motion="reduce"
        )
        try:
            page.wait_for_function(
                "()=>typeof calendarState!=='undefined'&&"
                "calendarState.stripEnd==='2026-06-04'&&"
                "document.querySelectorAll('#daily-date-strip [data-strip-day]')"
                ".length===7"
            )
            # Theme redraws may update only the theme URL parameter, not report scope.
            scope = page.evaluate(
                """() => {
                  const url=new URL(location.href);
                  url.searchParams.delete('t');
                  return {range:state.range,date:state.rangeDate,url:url.href,
                    total:document.querySelector('#k-total-exact').textContent};
                }"""
            )
            strip_days = page.locator("#daily-date-strip [data-strip-day]").evaluate_all(
                "els=>els.map(e=>e.dataset.stripDay)"
            )
            page.evaluate("""() => {
              window.__calendarShellForTest={
                root:document.querySelector('#daily-calendar'),
                strip:document.querySelector('#daily-date-strip'),
                picker:document.querySelector('#daily-calendar-picker'),
                toggle:document.querySelector('#daily-calendar-toggle')};
            }""")
            toggle = page.locator("#daily-calendar-toggle")
            picker = page.locator("#daily-calendar-picker")
            self.assertFalse(picker.evaluate("e=>e.open"))
            toggle.focus()
            page.keyboard.press("Enter")
            page.wait_for_function(
                "()=>document.querySelector('#daily-calendar-picker').open&&"
                "calendarState.renderedMonth==='2026-06'"
            )
            self.assertTrue(page.locator("#daily-calendar-grid").is_visible())
            page.locator('[data-calendar-day="2026-06-10"]').focus()
            for key, expected in (
                ("ArrowDown", "2026-06-17"),
                ("ArrowUp", "2026-06-10"),
            ):
                page.keyboard.press(key)
                self.assertEqual(expected, page.evaluate(
                    "document.activeElement.dataset.calendarDay"
                ))
            for redraw in ("applyTheme('dark')", "applyLanguage('en',false)"):
                page.evaluate(redraw)
                self.assertTrue(picker.evaluate("e=>e.open"))
                self.assertEqual("2026-06-10", page.evaluate(
                    "document.activeElement.dataset.calendarDay"
                ))
                self.assertTrue(page.evaluate("""() => {
                  const old=window.__calendarShellForTest;
                  return old.root===document.querySelector('#daily-calendar')&&
                    old.strip===document.querySelector('#daily-date-strip')&&
                    old.picker===document.querySelector('#daily-calendar-picker')&&
                    old.toggle===document.querySelector('#daily-calendar-toggle');
                }"""), "redraw must keep the native details and summary nodes")
                self.assertEqual(strip_days, page.locator(
                    "#daily-date-strip [data-strip-day]"
                ).evaluate_all("els=>els.map(e=>e.dataset.stripDay)"))
            page.keyboard.press("Escape")
            page.wait_for_function("()=>!document.querySelector('#daily-calendar-picker').open")
            self.assertEqual("daily-calendar-toggle", page.evaluate("document.activeElement.id"))
            self.assertFalse(page.locator("#daily-calendar-grid").is_visible())
            self.assertEqual(scope, page.evaluate(
                """() => {
                  const url=new URL(location.href);
                  url.searchParams.delete('t');
                  return {range:state.range,date:state.rangeDate,url:url.href,
                    total:document.querySelector('#k-total-exact').textContent};
                }"""
            ))

            # Native Space reopens; native Enter closes without selecting a day.
            page.keyboard.press("Space")
            page.wait_for_function("()=>document.querySelector('#daily-calendar-picker').open")
            self.assertEqual("daily-calendar-toggle", page.evaluate("document.activeElement.id"))
            for redraw in ("applyTheme('light')", "applyLanguage('zh',false)"):
                page.evaluate(redraw)
                self.assertTrue(picker.evaluate("e=>e.open"))
                self.assertEqual("daily-calendar-toggle", page.evaluate("document.activeElement.id"))
            page.keyboard.press("Enter")
            page.wait_for_function("()=>!document.querySelector('#daily-calendar-picker').open")
            page.locator('#daily-date-strip [data-strip-day="2026-06-03"]').focus()
            for redraw in ("applyTheme('dark')", "applyLanguage('en',false)"):
                page.evaluate(redraw)
                self.assertFalse(picker.evaluate("e=>e.open"))
                self.assertEqual("2026-06-03", page.evaluate(
                    "document.activeElement.dataset.stripDay"
                ))
                self.assertEqual("2026-06-03", page.evaluate("calendarState.stripFocusDay"))
            page.locator("#daily-csv-btn").focus()
            for redraw in ("applyTheme('light')", "applyLanguage('zh',false)"):
                page.evaluate(redraw)
                self.assertFalse(picker.evaluate("e=>e.open"))
                self.assertEqual("daily-csv-btn", page.evaluate("document.activeElement.id"))
            self.assertEqual(scope, page.evaluate(
                """() => {
                  const url=new URL(location.href);
                  url.searchParams.delete('t');
                  return {range:state.range,date:state.rangeDate,url:url.href,
                    total:document.querySelector('#k-total-exact').textContent};
                }"""
            ))
            self.assertEqual([], page_errors)
            self.assertEqual([], console_errors)
        finally:
            context.close()

    def test_calendar_layout_matrix_theme_language_and_overflow(self):
        for width in (1280, 390, 320):
            context, page, page_errors, console_errors = self.new_page(
                path=self._interval_path,
                viewport={"width": width, "height": 820},
                reduced_motion="reduce",
            )
            try:
                page.wait_for_function(
                    "()=>typeof calendarState!=='undefined'&&"
                    "calendarState.month==='2026-06'&&"
                    "document.querySelectorAll('#daily-date-strip [data-strip-day]')"
                    ".length===7"
                )
                page.locator("#daily-calendar-toggle").click()
                page.wait_for_function(
                    "()=>document.querySelector('#daily-calendar-picker').open&&"
                    "calendarState.renderedMonth==='2026-06'"
                )
                for theme in ("light", "dark"):
                    for language in ("zh", "en"):
                        with self.subTest(width=width, theme=theme, language=language):
                            page.evaluate("theme => applyTheme(theme)", theme)
                            page.evaluate(
                                "language => applyLanguage(language, false)", language
                            )
                            for suffix in self.CALENDAR_PARTS:
                                self.assertEqual(
                                    1,
                                    page.locator("#daily-calendar" + suffix).count(),
                                    (width, theme, language, suffix),
                                )
                            self.assertEqual(
                                "2026-06", page.evaluate("calendarState.month")
                            )
                            self.assertEqual(
                                "2026-06",
                                page.evaluate("calendarState.renderedMonth"),
                            )
                            month_text = page.locator(
                                "#daily-calendar-month"
                            ).inner_text()
                            self.assertIn("2026", month_text)
                            self.assertNotEqual(
                                "", page.locator("#daily-calendar-heading").inner_text()
                            )
                            cells = page.locator(
                                "#daily-calendar-grid button[role='gridcell']"
                                "[data-calendar-day]"
                            )
                            self.assertEqual(30, cells.count())
                            self.assertEqual(
                                0,
                                page.locator(
                                    "#daily-calendar-grid button"
                                    ":not([data-calendar-day])"
                                ).count(),
                            )
                            geometry = cells.evaluate_all(
                                """els => els.map(el => {
                                  const rect=el.getBoundingClientRect();
                                  return {tag:el.tagName, role:el.getAttribute('role'),
                                          day:el.dataset.calendarDay,
                                          width:rect.width, height:rect.height};
                                })"""
                            )
                            for item in geometry:
                                self.assertEqual("BUTTON", item["tag"])
                                self.assertEqual("gridcell", item["role"])
                                self.assertGreaterEqual(
                                    item["width"], 24, (width, theme, language, item)
                                )
                                self.assertGreaterEqual(
                                    item["height"], 24, (width, theme, language, item)
                                )
                            tabstops = page.evaluate(
                                "[...document.querySelectorAll("
                                "'#daily-calendar [data-calendar-day]')]"
                                ".filter(e=>e.tabIndex===0).length"
                            )
                            self.assertEqual(1, tabstops)
                            for button in ("prev", "next", "return"):
                                control = page.locator(
                                    "#daily-calendar-" + button
                                )
                                self.assertEqual(
                                    "BUTTON", control.evaluate("e=>e.tagName")
                                )
                                self.assertTrue(
                                    control.get_attribute("aria-label")
                                    or control.inner_text().strip(),
                                    (width, theme, language, button),
                                )
                            self.assertLessEqual(
                                page.evaluate(
                                    "document.documentElement.scrollWidth"
                                ),
                                width + 1,
                                (width, theme, language),
                            )
                self.assertEqual([], page_errors)
                self.assertEqual([], console_errors)
            finally:
                context.close()

    def test_calendar_token_zero_preserves_unknown_texture(self):
        context, page, page_errors, console_errors = self.new_page(
            path=self._interval_path, reduced_motion="reduce"
        )
        try:
            for theme in ("light", "dark"):
                with self.subTest(theme=theme):
                    page.evaluate("theme => applyTheme(theme)", theme)
                    cells = page.evaluate(
                        """() => {
                          const model='synthetic-calendar-model';
                          const rows=[
                            {period:'2026-06-05',models:{[model]:0},
                             model_calls:{[model]:3}},
                            {period:'2026-06-06',models:{[model]:0},
                             model_calls:{}},
                            {period:'2026-06-07',models:{[model]:0},
                             model_calls:{[model]:Number.MAX_SAFE_INTEGER+1}}
                          ];
                          const data=calendarMonthData(
                            rows,[model],'2026-06',{},null);
                          const fixture=document.createElement('div');
                          document.querySelector('#daily-calendar').append(fixture);
                          try {
                            fixture.innerHTML=rows.map(row=>calCellButton(
                              data.cells.find(cell=>cell.day===row.period),
                              true,'2026-06-05')).join('');
                            return [...fixture.querySelectorAll('button')].map(el=>({
                              day:el.dataset.calendarDay,
                              zero:el.classList.contains('is-zero'),
                              unknown:el.classList.contains('is-unknown'),
                              intensity:el.classList.contains('intensity-0'),
                              mark:el.querySelector('.cal-mark').textContent,
                              image:getComputedStyle(el).backgroundImage,
                              aria:el.getAttribute('aria-label')
                            }));
                          } finally { fixture.remove(); }
                        }"""
                    )
                    self.assertEqual(3, len(cells))
                    for index, cell in enumerate(cells):
                        unknown = index > 0
                        self.assertTrue(cell["zero"], cell)
                        self.assertTrue(cell["intensity"], cell)
                        self.assertEqual(unknown, cell["unknown"], cell)
                        self.assertEqual("0!" if unknown else "0", cell["mark"])
                        self.assertIn(cell["day"], cell["aria"])
                        if unknown:
                            self.assertIn("repeating-linear-gradient", cell["image"])
                        else:
                            self.assertEqual("none", cell["image"])
            self.assertEqual([], page_errors)
            self.assertEqual([], console_errors)
        finally:
            context.close()

    def test_calendar_keyboard_selection_csv_and_scope_guards(self):
        context, page, page_errors, console_errors = self.new_page(
            path=self._interval_path,
            viewport={"width": 1280, "height": 820},
            reduced_motion="reduce",
        )
        try:
            page.wait_for_function(
                "()=>typeof calendarState!=='undefined'&&"
                "calendarState.month==='2026-06'&&"
                "document.querySelectorAll('#daily-date-strip [data-strip-day]')"
                ".length===7"
            )
            page.locator("#daily-calendar-toggle").click()
            page.wait_for_function(
                "()=>document.querySelector('#daily-calendar-picker').open&&"
                "calendarState.renderedMonth==='2026-06'"
            )
            self.assertEqual(
                1,
                page.evaluate(
                    "[...document.querySelectorAll("
                    "'#daily-calendar [data-calendar-day]')]"
                    ".filter(e=>e.tabIndex===0).length"
                ),
            )
            page.locator('[data-calendar-day="2026-06-02"]').focus()
            self.assertEqual(
                "2026-06-02",
                page.evaluate("document.activeElement.dataset.calendarDay"),
            )
            page.keyboard.press("ArrowRight")
            self.assertEqual(
                "2026-06-03",
                page.evaluate("document.activeElement.dataset.calendarDay"),
            )
            page.keyboard.press("End")
            self.assertEqual(
                "2026-06-30",
                page.evaluate("document.activeElement.dataset.calendarDay"),
            )
            page.keyboard.press("ArrowRight")
            self.assertEqual(
                "2026-06-30",
                page.evaluate("document.activeElement.dataset.calendarDay"),
                "ArrowRight must clamp at the end of the visible month",
            )
            page.keyboard.press("Home")
            self.assertEqual(
                "2026-06-01",
                page.evaluate("document.activeElement.dataset.calendarDay"),
            )
            page.keyboard.press("ArrowLeft")
            self.assertEqual(
                "2026-06-01",
                page.evaluate("document.activeElement.dataset.calendarDay"),
                "ArrowLeft must clamp at the start of the visible month",
            )

            page.keyboard.press("Enter")
            page.wait_for_function(
                "()=>state.range==='custom'&&state.rangeDate==='2026-06-01'"
            )
            self.assertEqual(
                "daily-table-region", page.evaluate("document.activeElement.id")
            )
            self.assertEqual(
                ["2026-06-01"],
                page.locator('[data-strip-day][aria-pressed="true"]').evaluate_all(
                    "els=>els.map(e=>e.dataset.stripDay)"
                ),
            )
            self.assertIn("2026-06-01", page.locator("#daily-tbody").inner_text())
            self.assertNotIn("2026-06-04", page.locator("#daily-tbody").inner_text())
            with page.expect_download() as download_info:
                page.locator("#daily-csv-btn").click()
            csv_text = Path(download_info.value.path()).read_text(
                encoding="utf-8-sig"
            )
            self.assertIn("2026-06-01", csv_text)
            self.assertNotIn("2026-06-02", csv_text)
            scope = page.evaluate(
                "({range:state.range,date:state.rangeDate,"
                "total:document.querySelector('#k-total').textContent})"
            )

            self.assertFalse(
                page.locator("#daily-calendar-picker").evaluate("e=>e.open")
            )
            strip_before_browse = page.evaluate(
                "({end:calendarState.stripEnd,days:[...document.querySelectorAll("
                "'#daily-date-strip [data-strip-day]')].map(e=>e.dataset.stripDay)})"
            )
            page.locator("#daily-calendar-toggle").click()
            page.wait_for_function(
                "()=>document.querySelector('#daily-calendar-picker').open&&"
                "calendarState.renderedMonth==='2026-06'"
            )
            page.locator('#daily-calendar-grid').wait_for(state="visible")
            self.assertEqual(
                ["2026-06-01"],
                page.evaluate(
                    "[...document.querySelectorAll("
                    "'#daily-calendar [aria-selected=\"true\"]')]"
                    ".map(e=>e.dataset.calendarDay)"
                ),
            )
            page.locator("#daily-calendar-prev").click()
            page.wait_for_function("()=>calendarState.month==='2026-05'")
            self.assertEqual(
                strip_before_browse,
                page.evaluate(
                    "({end:calendarState.stripEnd,days:[...document.querySelectorAll("
                    "'#daily-date-strip [data-strip-day]')].map(e=>e.dataset.stripDay)})"
                ),
                "month browsing must not move the date strip",
            )
            self.assertTrue(page.evaluate("calendarState.manual"))
            self.assertEqual(
                scope,
                page.evaluate(
                    "({range:state.range,date:state.rangeDate,"
                    "total:document.querySelector('#k-total').textContent})"
                ),
                "month browsing must not change the statistical scope or KPIs",
            )
            self.assertIn("2026-06-01", page.locator("#daily-tbody").inner_text())

            page.locator('[data-calendar-day="2026-05-20"]').focus()
            page.evaluate("applyTheme('dark')")
            page.evaluate("applyLanguage('en', false)")
            page.wait_for_function(
                "()=>calendarState.month==='2026-05'&&"
                "document.activeElement.dataset.calendarDay==='2026-05-20'"
            )
            self.assertEqual("2026-05", page.evaluate("calendarState.month"))
            self.assertEqual(
                "2026-05-20",
                page.evaluate("document.activeElement.dataset.calendarDay"),
                "theme/language re-render must restore in-calendar day focus",
            )
            self.assertEqual("2026-06-01", page.evaluate("state.rangeDate"))

            page.locator("#daily-calendar-return").click()
            page.wait_for_function(
                "()=>calendarState.month==='2026-06'&&!calendarState.manual"
            )
            self.assertEqual("custom", page.evaluate("state.range"))
            self.assertEqual("2026-06-01", page.evaluate("state.rangeDate"))
            self.assertEqual(
                ["2026-06-01"],
                page.evaluate(
                    "[...document.querySelectorAll("
                    "'#daily-calendar [aria-selected=\"true\"]')]"
                    ".map(e=>e.dataset.calendarDay)"
                ),
            )

            page.locator('[data-calendar-day="2026-06-02"]').focus()
            page.keyboard.press("Space")
            page.wait_for_function(
                "()=>state.range==='custom'&&state.rangeDate==='2026-06-02'"
            )
            self.assertEqual(
                "daily-table-region", page.evaluate("document.activeElement.id")
            )
            self.assertFalse(
                page.locator("#daily-calendar-picker").evaluate("e=>e.open")
            )
            self.assertEqual(
                ["2026-06-02"],
                page.locator('[data-strip-day][aria-pressed="true"]').evaluate_all(
                    "els=>els.map(e=>e.dataset.stripDay)"
                ),
            )
            page.locator("#daily-calendar-toggle").click()
            page.wait_for_function(
                "()=>document.querySelector('#daily-calendar-picker').open&&"
                "calendarState.renderedMonth==='2026-06'"
            )
            page.locator('#daily-calendar-grid').wait_for(state="visible")
            self.assertEqual(
                ["2026-06-02"],
                page.evaluate(
                    "[...document.querySelectorAll("
                    "'#daily-calendar [aria-selected=\"true\"]')]"
                    ".map(e=>e.dataset.calendarDay)"
                ),
            )
            self.assertEqual([], page_errors)
            self.assertEqual([], console_errors)
        finally:
            context.close()

    def test_calendar_nav_and_command_palette_entry(self):
        context, page, page_errors, console_errors = self.new_page(
            path=self._glm_path,
            viewport={"width": 1280, "height": 820},
            reduced_motion="reduce",
        )
        try:
            page.wait_for_function(
                "()=>typeof calendarState!=='undefined'&&"
                "calendarState.month==='2026-02'&&"
                "document.querySelectorAll('#daily-date-strip [data-strip-day]')"
                ".length===7"
            )
            nav = page.locator(
                '#section-dock button[data-target="section-daily-models"]'
            )
            self.assertGreaterEqual(nav.count(), 1)
            nav.first.click()
            page.wait_for_function(
                "()=>{const rect=document.getElementById('section-daily-models')"
                ".getBoundingClientRect();"
                "return rect.top>=-1&&rect.top<innerHeight;}"
            )
            self.assertTrue(page.locator("#daily-calendar").is_visible())
            self.assertTrue(page.locator("#daily-date-strip").is_visible())
            self.assertFalse(
                page.locator("#daily-calendar-picker").evaluate("e=>e.open")
            )

            self.assertTrue(
                page.evaluate(
                    "cmdActions().some(action=>"
                    "String(action.t).includes('每日模型'))"
                ),
                "command palette needs a daily-models entry",
            )
            page.evaluate("openPalette()")
            page.locator("#palette-q").fill("每日模型")
            self.assertGreaterEqual(page.locator("#palette-list li").count(), 1)
            self.assertIn(
                "每日模型", page.locator("#palette-list").inner_text()
            )
            page.keyboard.press("Enter")
            page.wait_for_function(
                "()=>{const rect=document.getElementById('section-daily-models')"
                ".getBoundingClientRect();"
                "return rect.top>=-1&&rect.top<innerHeight;}"
            )
            self.assertFalse(
                page.locator("#scrim").evaluate(
                    "e=>e.classList.contains('open')"
                )
            )
            self.assertTrue(page.locator("#daily-calendar").is_visible())
            self.assertTrue(page.locator("#daily-date-strip").is_visible())
            self.assertFalse(
                page.locator("#daily-calendar-picker").evaluate("e=>e.open")
            )
            self.assertEqual([], page_errors)
            self.assertEqual([], console_errors)
        finally:
            context.close()

    def _request_model_fixture(self):
        """Two backend/alias pairs plus one same-name day (no panel entry)."""
        def record(date, model, request_model, total, session):
            body = {
                "source": "claude", "ts": date + "T09:00:00+08:00",
                "date": date, "model": model,
                "input": total // 2, "output": total // 4,
                "cache_read": total // 4, "cache_write": 0,
                "total": total, "session": session,
                "cwd": "/synthetic/request-fixture",
            }
            if request_model is not None:
                body["request_model"] = request_model
            return body
        records = [
            record("2026-06-01", "glm-5.3", "claude-opus-5-5", 300, "synthetic-req-a"),
            record("2026-06-02", "glm-5.3", "claude-opus-5-5", 100, "synthetic-req-b"),
            record("2026-06-03", "model-a", None, 100, "synthetic-req-c"),
        ]
        with mock.patch("tokens_cli.dashboard_payload.readers.build_session_index", return_value={}), mock.patch(
            "tokens_cli.dashboard_payload.readers.session_title", return_value=""
        ), mock.patch("tokens_cli.dashboard_payload.readers.load_session_summaries", return_value={}):
            payload = report_dashboard.build_payload(
                records, since="2026-05-01", until="2026-06-30",
                sources=["claude"], generated_at=datetime(2026, 7, 15, 12, 0),
            )
        path = Path(self._tmp.name) / "synthetic-dashboard-request-model.html"
        path.write_text(
            report_dashboard.render_dashboard(dashboard_wire.encode_payload(payload)),
            encoding="utf-8",
        )
        return path

    def test_daily_table_shows_request_name_column_and_mapping_panel(self):
        path = self._request_model_fixture()
        context, page, page_errors, console_errors = self.new_page(path=path)
        try:
            self.assertFalse(
                page.locator("#request-model-details").evaluate("e=>e.open"),
                "mapping panel starts collapsed")
            page.evaluate(
                "document.getElementById('request-model-details').open=true")
            chips = page.locator("#request-model-chips").inner_text()
            self.assertIn("claude-opus-5-5", chips)
            self.assertIn("glm-5.3", chips)
            self.assertIn("400", chips)
            self.assertNotIn("model-a", chips.split("claude-opus-5-5")[0].split("glm-5.3")[0])
            page.evaluate("setGran('day')")
            page.evaluate("setModels(DATA.models.slice())")
            page.evaluate(
                "document.getElementById('daily-table-details').open=true")
            self.assertIn(
                "请求名", page.locator("#daily-thead").inner_text())
            alias_rows = page.locator(
                '#daily-tbody tr:has-text("glm-5.3"):has-text("claude-opus-5-5")')
            self.assertEqual(2, alias_rows.count())
            plain_rows = page.locator(
                '#daily-tbody tr:has-text("model-a")')
            self.assertTrue(all(
                "claude-opus" not in plain_rows.nth(index).inner_text()
                for index in range(plain_rows.count())))
            self.assertEqual([], page_errors)
            self.assertEqual([], console_errors)
        finally:
            context.close()

    def test_route_map_renders_flows_hidden_without_aliases_and_highlights_on_hover(self):
        path = self._request_model_fixture()
        context, page, page_errors, console_errors = self.new_page(path=path)
        try:
            details = page.locator("#route-map-details")
            self.assertFalse(details.evaluate("e=>e.open"), "route map starts collapsed")
            page.evaluate("document.getElementById('route-map-details').open=true")
            svg = page.locator("#route-map-svg")
            self.assertEqual(1, svg.count(), "route map svg exists")
            # One flow: claude-opus-5-5 -> glm-5.3 (400 total). Links + labels present.
            links = page.locator("#route-map-svg path.rm-link")
            self.assertEqual(1, links.count())
            labels_text = page.evaluate(
                "()=>Array.from(document.querySelectorAll('#route-map-svg text.rm-node')).map(t=>t.textContent).join(' ')")
            self.assertIn("claude-opus-5-5", labels_text)
            self.assertIn("glm-5.3", labels_text)
            # Hover a link (dispatch events; page ambient motion keeps SVG
            # geometry unsteady for physical hover): it gains the highlight class.
            page.evaluate(
                "()=>{const el=document.querySelector('#route-map-svg path.rm-link');"
                "el.dispatchEvent(new MouseEvent('mouseenter'));}")
            page.wait_for_function(
                "()=>document.querySelectorAll('#route-map-svg path.rm-link.rm-hot').length===1")
            # Backend node click filters models (target model selected);
            # dispatch via JS because ambient motion keeps nodes unsteady.
            page.evaluate(
                "()=>document.querySelector(\"#route-map-svg g.rm-node[data-model='glm-5.3']\")"
                ".dispatchEvent(new MouseEvent('click',{bubbles:true}))")
            page.wait_for_function(
                "()=>Array.from(document.querySelectorAll('#filters input[type=checkbox]'))"
                ".filter(cb=>cb.checked).length===1")
            self.assertEqual([], page_errors)
            self.assertEqual([], console_errors)
        finally:
            context.close()

    def test_route_map_hidden_when_no_request_aliases(self):
        # Same-name-only fixture: model-a has no request_model, so no flows.
        def record(date, model, total):
            return {
                "source": "claude", "ts": date + "T09:00:00+08:00",
                "date": date, "model": model,
                "input": total // 2, "output": total // 4,
                "cache_read": total // 4, "cache_write": 0,
                "total": total, "session": "synthetic-plain",
                "cwd": "/synthetic/plain-fixture",
            }
        records = [record("2026-06-01", "model-a", 120)]
        with mock.patch("tokens_cli.dashboard_payload.readers.build_session_index", return_value={}), mock.patch(
            "tokens_cli.dashboard_payload.readers.session_title", return_value=""
        ), mock.patch("tokens_cli.dashboard_payload.readers.load_session_summaries", return_value={}):
            payload = report_dashboard.build_payload(
                records, since="2026-05-01", until="2026-06-30",
                sources=["claude"], generated_at=datetime(2026, 7, 15, 12, 0),
            )
        path = Path(self._tmp.name) / "synthetic-dashboard-route-empty.html"
        path.write_text(
            report_dashboard.render_dashboard(dashboard_wire.encode_payload(payload)),
            encoding="utf-8",
        )
        context, page, page_errors, console_errors = self.new_page(path=path)
        try:
            self.assertTrue(
                page.locator("#route-map-details").evaluate("e=>e.hidden"),
                "route map hidden without alias flows")
            self.assertEqual([], page_errors)
            self.assertEqual([], console_errors)
        finally:
            context.close()

    def test_daily_and_trend_tables_collapse_by_default_and_daily_opens_on_selection(self):
        path = self._request_model_fixture()
        context, page, page_errors, console_errors = self.new_page(path=path)
        try:
            self.assertFalse(
                page.locator("#daily-table-details").evaluate("e=>e.open"))
            self.assertFalse(
                page.locator("#trend-table-details").evaluate("e=>e.open"))
            # Hidden tables expose no text via inner_text.
            self.assertNotIn("2026-02-03", page.locator("#daily-table-region").inner_text())
            page.evaluate("setGran('day')")
            page.locator('[data-strip-day="2026-06-03"]').click()
            page.wait_for_function(
                "()=>document.getElementById('daily-table-details').open===true")
            self.assertEqual(
                "daily-table-region", page.evaluate("document.activeElement.id"))
            self.assertIn(
                "2026-06-03", page.locator("#daily-tbody").inner_text())
            self.assertFalse(
                page.locator("#trend-table-details").evaluate("e=>e.open"),
                "trend table stays collapsed; selection only opens daily")
            # Daily summary mirrors the trend summary idiom: rows + total tokens.
            summary = page.locator("#daily-table-details summary").inner_text()
            self.assertIn("行", summary, summary)
            self.assertIn("Token", summary, summary)
            self.assertEqual([], page_errors)
            self.assertEqual([], console_errors)
        finally:
            context.close()

    def test_other_summary_and_hover_show_source_names(self):
        context, page, page_errors, console_errors = self.new_page(path=self._overflow_path)
        name = "older-<img src=x onerror=window.__otherXss=1>"
        try:
            page.evaluate("""name => {
              DATA.cost = {
                schema: 1,
                models: [
                  {source: 'codex', model: name, identity: 'other', hidden: false},
                ],
                rows: [],
              };
              renderFilters();
              renderTrendLegend();
              renderDonut();
              renderOtherModelSummary();
            }""", name)
            summary_text = page.locator("#other-model-summary").inner_text()
            self.assertIn(f"{name} (Codex)", summary_text)
            trend_btn = page.locator(f'#trend-legend [data-other-toggle="{name}"]')
            self.assertIn(name, trend_btn.inner_text())
            self.assertIn("Codex", trend_btn.inner_text())
            donut_btn = page.locator(f'#donut-legend [data-other-toggle="{name}"]')
            self.assertIn(name, donut_btn.inner_text())
            self.assertIn("Codex", donut_btn.inner_text())
            self.assertEqual([], page_errors)
            self.assertEqual([], console_errors)
        finally:
            context.close()

    def test_english_dashboard_has_no_cjk_units_or_granularity_words(self):
        records = [
            {
                "source": "claude",
                "ts": "2026-09-10T10:00:00Z",
                "date": "2026-09-10",
                "model": "claude-sonnet-4-5",
                "input": 9_000_000,
                "output": 4_330_000,
                "cache_read": 0,
                "cache_write": 0,
                "total": 13_330_000,
                "session": "s-en-1",
                "cwd": "/tmp/en-proj",
            },
            {
                "source": "codex",
                "ts": "2026-10-15T11:00:00Z",
                "date": "2026-10-15",
                "model": "gpt-5-codex",
                "input": 6_000_000,
                "output": 3_560_000,
                "cache_read": 0,
                "cache_write": 0,
                "total": 9_560_000,
                "session": "s-en-2",
                "cwd": "/tmp/en-proj",
            },
        ]
        with tempfile.TemporaryDirectory() as tmpdir:
            html_path = Path(tmpdir) / "en-units.html"
            payload = dashboard_payload.build_payload(records)
            html_path.write_text(
                report_dashboard.render_dashboard(
                    dashboard_wire.encode_payload(payload),
                    language="en",
                ),
                encoding="utf-8",
            )
            context, page, page_errors, console_errors = self.new_page(path=html_path)
            try:
                for gran, expected_prefix in (("month", "Month · All models"), ("week", "Week · All models"), ("day", "Day · All models")):
                    page.evaluate("g => setGran(g)", gran)
                    page.wait_for_function(
                        "([g, prefix]) => state.gran === g && (document.getElementById('view-label')?.textContent || '').includes(prefix)",
                        arg=[gran, expected_prefix],
                    )
                    view_label = page.locator("#view-label").inner_text()
                    self.assertIn(expected_prefix, view_label)
                    visible_text = page.evaluate("""() => {
                      const visible = el => el.getClientRects().length && !el.closest('script,style,[hidden]') && getComputedStyle(el).display !== 'none' && getComputedStyle(el).visibility !== 'hidden';
                      const parts = [];
                      const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
                      while (walker.nextNode()) {
                        const node = walker.currentNode;
                        if (node.parentElement && visible(node.parentElement) && node.parentElement.id !== 'lang-btn') {
                          parts.push(node.nodeValue);
                        }
                      }
                      return parts.join(' ');
                    }""")
                    for forbidden in ("万", "亿", "月"):
                        self.assertNotIn(forbidden, visible_text, f"Unexpected {forbidden!r} in English view ({gran})")
                page.evaluate("setGran('month')")
                bar_texts = page.evaluate("""() => [...document.querySelectorAll('#bar text.peak-flag, #bar text.mean-lab, #bar text.tick')].map(el => el.textContent)""")
                self.assertTrue(any("M" in t for t in bar_texts), bar_texts)
                self.assertFalse(any("万" in t or "亿" in t for t in bar_texts), bar_texts)
                # Switching back to Chinese preserves 万/亿 units.
                page.click("#mods-btn"); page.click("#lang-btn"); page.keyboard.press("Escape")
                page.wait_for_function("() => document.documentElement.lang === 'zh-CN'")
                zh_bar_texts = page.evaluate("""() => [...document.querySelectorAll('#bar text.peak-flag, #bar text.mean-lab, #bar text.tick')].map(el => el.textContent)""")
                self.assertTrue(any("万" in t for t in zh_bar_texts), zh_bar_texts)
                self.assertEqual([], page_errors)
                self.assertEqual([], console_errors)
            finally:
                context.close()

    def test_configured_sources_line_lists_all_five_registered_sources(self):
        records = [
            {
                "source": source,
                "ts": "2026-10-15T10:00:00Z",
                "date": "2026-10-15",
                "model": f"model-{source}",
                "input": 100,
                "output": 50,
                "cache_read": 0,
                "cache_write": 0,
                "total": 150,
                "session": f"s-{source}",
                "cwd": "/tmp/proj",
            }
            for source in ("claude", "codex", "gemini", "opencode", "antigravity")
        ]
        with tempfile.TemporaryDirectory() as tmpdir:
            html_path = Path(tmpdir) / "five-sources.html"
            payload = dashboard_payload.build_payload(
                records,
                sources=["claude", "codex", "gemini", "opencode", "antigravity"],
            )
            html_path.write_text(
                report_dashboard.render_dashboard(
                    dashboard_wire.encode_payload(payload),
                    language="zh",
                ),
                encoding="utf-8",
            )
            context, page, page_errors, console_errors = self.new_page(path=html_path)
            try:
                zh_line = page.locator("#source-coverage").inner_text()
                self.assertEqual(
                    "已启用本地来源：Claude Code（含复用同一本地日志的 Claude App Code，仅计一次） / Codex / Gemini CLI / OpenCode / Antigravity",
                    zh_line,
                )
                page.evaluate("applyLanguage('en', false)")
                en_line = page.locator("#source-coverage").inner_text()
                self.assertEqual(
                    "Configured local sources: Claude Code (includes Claude App Code using the same local logs; counted once) / Codex / Gemini CLI / OpenCode / Antigravity",
                    en_line,
                )
                self.assertEqual([], page_errors)
                self.assertEqual([], console_errors)
            finally:
                context.close()

    def test_other_itemized_legends_slices_filter_and_hud(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            records = []
            # 8 primary models across sources
            primaries = [
                ("claude", "claude-opus-4-1", 8000),
                ("claude", "claude-sonnet-4-5", 7000),
                ("codex", "gpt-5-codex", 6000),
                ("codex", "gpt-5-mini", 5000),
                ("gemini", "gemini-2.5-pro", 4000),
                ("opencode", "kimi-k2.6", 3500),
                ("opencode", "deepseek-v4.1", 3000),
                ("antigravity", "gemini-3-pro", 2500),
            ]
            for src, model, total in primaries:
                records.append({
                    "source": src,
                    "ts": "2026-09-09T10:00:00Z",
                    "date": "2026-09-09",
                    "model": model,
                    "input": total,
                    "output": 0,
                    "cache_read": 0,
                    "cache_write": 0,
                    "total": total,
                    "session": f"s-{model}",
                    "cwd": "/repo/app",
                })
            # 4 folded models across multiple sources; fold-alpha is largest on today (2026-09-10)
            folded = [
                ("antigravity", "fold-alpha", 900),
                ("gemini", "fold-beta", 700),
                ("codex", "fold-gamma", 500),
                ("opencode", "fold-delta", 300),
            ]
            for src, model, total in folded:
                records.append({
                    "source": src,
                    "ts": "2026-09-10T10:00:00Z",
                    "date": "2026-09-10",
                    "model": model,
                    "input": total,
                    "output": 0,
                    "cache_read": 0,
                    "cache_write": 0,
                    "total": total,
                    "session": f"s-{model}",
                    "cwd": "/repo/app",
                })
            # Ensure latest_backend is an already-retained primary model so all 4 fold-* stay in Other.
            records.append({
                "source": "claude",
                "ts": "2026-09-10T11:00:00Z",
                "date": "2026-09-10",
                "model": "claude-opus-4-1",
                "input": 100,
                "output": 0,
                "cache_read": 0,
                "cache_write": 0,
                "total": 100,
                "session": "s-claude-latest",
                "cwd": "/repo/app",
            })
            payload = dashboard_payload.build_payload(
                records,
                generated_at=datetime(2026, 9, 10, 12, 0, tzinfo=timezone.utc),
            )
            html_path = Path(tmpdir) / "itemized-other.html"
            html_path.write_text(
                report_dashboard.render_dashboard(
                    dashboard_wire.encode_payload(payload),
                    language="en",
                ),
                encoding="utf-8",
            )
            context, page, page_errors, console_errors = self.new_page(path=html_path)
            try:
                # 1. Neutral gray color for Other on light/dark
                self.assertEqual("#646973", payload["colors"]["light"]["other"])
                self.assertEqual("#8b929e", payload["colors"]["dark"]["other"])
                # 2. Donut & trend legends list all 8 colored + 4 gray rows individually (no single 'Other xx%' row)
                self.assertEqual(8, page.locator("#donut-legend [data-model-toggle]").count())
                self.assertEqual(4, page.locator("#donut-legend [data-other-toggle]").count())
                self.assertEqual(4, page.locator("#trend-legend [data-other-toggle]").count())
                donut_texts = page.locator("#donut-legend .other-sub-item-btn").all_inner_texts()
                self.assertIn("fold-alpha", donut_texts[0])
                self.assertIn("Antigravity", donut_texts[0])
                self.assertIn("900", donut_texts[0])
                self.assertIn("fold-delta", donut_texts[3])
                # 3. Donut SVG splits Other into 4 gray segments
                self.assertEqual(4, page.locator('#donut [data-other-model]').count())
                # 4. Today HUD Top model shows real model name (fold-alpha), never 'Other'
                hud_top = page.locator("#hud-top").inner_text().strip()
                self.assertEqual("fold-alpha", hud_top)
                # 5. More models dropdown filters a single folded model accurately
                page.locator("#filter-none").click()
                page.locator("#more-models-dropdown summary").click()
                page.locator('#more-models-dropdown input[data-other-filter="fold-beta"]').check()
                self.assertEqual("700", page.locator("#k-total-exact").inner_text().strip())
                self.assertEqual("fold-beta", page.locator("#k-dom").inner_text().strip())
                self.assertEqual(1, page.locator("#donut [data-other-model]").count())
                self.assertEqual([], page_errors)
                self.assertEqual([], console_errors)
            finally:
                context.close()

    def test_polish_legend_layout_date_input_and_table_other_export(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            records = [
                {"source": "claude", "ts": "2026-09-09T10:00:00Z", "date": "2026-09-09", "model": "claude-opus-4-1", "input": 8000, "output": 0, "cache_read": 0, "cache_write": 0, "total": 8000, "session": "s1", "cwd": "/repo"},
                {"source": "opencode", "ts": "2026-09-09T10:05:00Z", "date": "2026-09-09", "model": "claude-opus-4-1", "input": 1000, "output": 0, "cache_read": 0, "cache_write": 0, "total": 1000, "session": "s2", "cwd": "/repo"},
                {"source": "claude", "ts": "2026-09-09T10:10:00Z", "date": "2026-09-09", "model": "claude-sonnet-4-5", "input": 7000, "output": 0, "cache_read": 0, "cache_write": 0, "total": 7000, "session": "s3", "cwd": "/repo"},
                {"source": "codex", "ts": "2026-09-09T10:15:00Z", "date": "2026-09-09", "model": "gpt-5-codex", "input": 6000, "output": 0, "cache_read": 0, "cache_write": 0, "total": 6000, "session": "s4", "cwd": "/repo"},
                {"source": "codex", "ts": "2026-09-09T10:20:00Z", "date": "2026-09-09", "model": "gpt-5-mini", "input": 5000, "output": 0, "cache_read": 0, "cache_write": 0, "total": 5000, "session": "s5", "cwd": "/repo"},
                {"source": "gemini", "ts": "2026-09-09T10:25:00Z", "date": "2026-09-09", "model": "gemini-2.5-pro", "input": 4000, "output": 0, "cache_read": 0, "cache_write": 0, "total": 4000, "session": "s6", "cwd": "/repo"},
                {"source": "opencode", "ts": "2026-09-09T10:30:00Z", "date": "2026-09-09", "model": "kimi-k2.6", "input": 3500, "output": 0, "cache_read": 0, "cache_write": 0, "total": 3500, "session": "s7", "cwd": "/repo"},
                {"source": "opencode", "ts": "2026-09-09T10:35:00Z", "date": "2026-09-09", "model": "deepseek-v4.1", "input": 3000, "output": 0, "cache_read": 0, "cache_write": 0, "total": 3000, "session": "s8", "cwd": "/repo"},
                {"source": "antigravity", "ts": "2026-09-09T10:40:00Z", "date": "2026-09-09", "model": "gemini-3-pro", "input": 2500, "output": 0, "cache_read": 0, "cache_write": 0, "total": 2500, "session": "s9", "cwd": "/repo"},
                {"source": "antigravity", "ts": "2026-09-10T10:00:00Z", "date": "2026-09-10", "model": "fold-alpha-super-long-model-name", "input": 900, "output": 0, "cache_read": 0, "cache_write": 0, "total": 900, "session": "s10", "cwd": "/repo"},
                {"source": "gemini", "ts": "2026-09-10T10:05:00Z", "date": "2026-09-10", "model": "fold-beta", "input": 700, "output": 0, "cache_read": 0, "cache_write": 0, "total": 700, "session": "s11", "cwd": "/repo"},
                {"source": "claude", "ts": "2026-09-10T11:00:00Z", "date": "2026-09-10", "model": "claude-opus-4-1", "input": 100, "output": 0, "cache_read": 0, "cache_write": 0, "total": 100, "session": "s12", "cwd": "/repo"},
            ]
            payload = dashboard_payload.build_payload(
                records,
                generated_at=datetime(2026, 9, 10, 12, 0, tzinfo=timezone.utc),
            )
            html_path = Path(tmpdir) / "polish.html"
            html_path.write_text(
                report_dashboard.render_dashboard(
                    dashboard_wire.encode_payload(payload),
                    language="zh",
                ),
                encoding="utf-8",
            )
            context = self._browser.new_context(
                viewport={"width": 1440, "height": 900},
                locale="zh-CN",
                reduced_motion="reduce",
            )
            page = context.new_page()
            page_errors, console_errors = [], []
            page.on("pageerror", lambda e: page_errors.append(str(e)))
            page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
            try:
                page.goto(html_path.as_uri(), wait_until="load")
                page.evaluate("() => { if (typeof setDigAll === 'function') setDigAll(true); }")
                page.evaluate("applyLanguage('en', false)")
                # 1. Unified single-line legend with model name, source (multi-source joined), exact tokens, share
                items = page.evaluate("""() => [...document.querySelectorAll('#donut-legend .dl-item')].map(el => ({
                    text: el.innerText.replace(/\\s+/g, ' '),
                    title: el.getAttribute('title') || '',
                    h: Math.round(el.getBoundingClientRect().height)
                }))""")
                self.assertEqual(10, len(items))
                heights = {item["h"] for item in items}
                self.assertEqual(1, len(heights), items)
                self.assertIn("Claude Code, OpenCode", items[0]["text"])
                self.assertIn("9,100", items[0]["text"])
                self.assertIn("fold-alpha-super-long-model-name", items[-2]["title"])
                # 2. Hourly Buckets card does not stretch to Model mix height
                card_h = page.evaluate("""() => ({
                    donut: document.getElementById('donut').closest('.card').getBoundingClientRect().height,
                    block: document.getElementById('block-bars').closest('.card').getBoundingClientRect().height
                })""")
                self.assertLess(card_h["block"], card_h["donut"] - 100)
                # 3. zh-CN locale + English UI has no Chinese date units (年/月/日) on date controls/tables
                date_info = page.evaluate("""() => {
                    const inp = document.getElementById('range-date');
                    const pick = document.getElementById('range-date-pick');
                    const scopeText = [
                        document.getElementById('range-controls')?.innerText || '',
                        document.getElementById('range-ledger')?.innerText || '',
                        document.querySelector('.section-dock')?.innerText || '',
                        document.getElementById('trend-table-details')?.innerText || '',
                        document.getElementById('donut-legend')?.innerText || '',
                    ].join('\\n');
                    return {
                        type: inp.type,
                        placeholder: inp.placeholder,
                        aria: inp.getAttribute('aria-label') || '',
                        pickAria: pick?.getAttribute('aria-label') || '',
                        scopeText,
                    };
                }""")
                self.assertEqual("text", date_info["type"])
                self.assertEqual("YYYY-MM-DD", date_info["placeholder"])
                for ch in ("年", "月", "日"):
                    self.assertNotIn(ch, date_info["placeholder"])
                    self.assertNotIn(ch, date_info["aria"])
                    self.assertNotIn(ch, date_info["pickAria"])
                    self.assertNotIn(ch, date_info["scopeText"])
                # 4. Period table Other (N) expands into sub-columns + CSV/Markdown exports expand Other
                page.locator("#trend-table-details summary").click()
                toggle = page.locator("#table-other-toggle")
                self.assertIn("Other (2)", toggle.inner_text())
                other_cell_title = page.locator("#tbody td.col-other").first.get_attribute("title") or ""
                self.assertIn("fold-alpha-super-long-model-name", other_cell_title)
                self.assertIn("900", other_cell_title)
                toggle.click()
                self.assertEqual(2, page.locator("#thead th.col-other-sub").count())
                toggle.click()
                self.assertEqual(0, page.locator("#thead th.col-other-sub").count())
                exports = page.evaluate("""() => {
                    const out = [];
                    const orig = downloadBlob;
                    downloadBlob = (content, type, name) => out.push({name, content});
                    try { exportCSV(); exportMarkdown(); } finally { downloadBlob = orig; }
                    return out;
                }""")
                csv_head = exports[0]["content"].splitlines()[0]
                self.assertIn("fold-alpha-super-long-model-name (Antigravity)", csv_head)
                self.assertIn("fold-beta (Gemini CLI)", csv_head)
                self.assertIn("fold-alpha-super-long-model-name (Antigravity)", exports[1]["content"])
                self.assertEqual([], page_errors)
                self.assertEqual([], console_errors)
            finally:
                context.close()

    def test_english_sweep_zero_cjk_across_tabs_panels_and_modals(self):
        """Regression guard: switching a full demo dashboard to English leaves zero CJK UI text."""
        from datetime import date
        from tokens_cli import demo

        bundle = demo.build_demo(today=date(2026, 11, 18), sources=list(demo.DEMO_SOURCES))
        with tempfile.TemporaryDirectory() as tmpdir:
            html_doc = report_dashboard.build_dashboard_html(
                bundle["records"],
                since=bundle["since"],
                until=bundle["until"],
                sources=bundle["sources"],
                generated_at=bundle["generated_at"],
                session_titles=bundle["session_titles"],
                demo=True,
                language="zh",
            )
            html_path = Path(tmpdir) / "demo-i18n-sweep.html"
            html_path.write_text(html_doc, encoding="utf-8")
            context = self._browser.new_context(
                viewport={"width": 1280, "height": 900},
                locale="zh-CN",
            )
            page = context.new_page()
            page_errors = []
            console_errors = []
            page.on("pageerror", lambda e: page_errors.append(str(e)))
            page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
            try:
                page.goto(html_path.as_uri(), wait_until="load")
                page.wait_for_function(
                    "() => document.getElementById('k-total')?.textContent.length > 0"
                )
                page.evaluate("() => { if (typeof setDigAll === 'function') setDigAll(true); }")
                # Switch to English via UI toggle button
                page.click("#mods-btn"); page.click("#lang-btn"); page.keyboard.press("Escape")
                page.wait_for_function("() => document.documentElement.lang === 'en'")

                # Scroll every lazy section into view so all lazy panels render in English
                for sel in (
                    "#section-project", "#section-reuse", "#section-flow",
                    "#section-modes", "#section-almanac", "#section-cost",
                    "#section-achievements", "#section-provenance",
                    "#section-top", "#section-daily-models",
                ):
                    loc = page.locator(sel)
                    if loc.count():
                        loc.scroll_into_view_if_needed()
                        page.wait_for_timeout(80)

                # Open all <details> and expand interactive panels
                page.evaluate("() => { document.querySelectorAll('details').forEach(d => { d.open = true; }); }")
                page.wait_for_timeout(100)
                for sel in (
                    "#cost-pending-toggle", "#interval-btn", "#peak-btn",
                    "#glm-compare-btn", '[data-dest-view="table"]',
                    "#view-capsule", "#signal-main",
                ):
                    loc = page.locator(sel).first
                    if loc.count():
                        loc.dispatch_event("click")
                        page.wait_for_timeout(60)

                collect_script = """() => {
                    const cjk = /[\\u3400-\\u9fff]/;
                    const hits = [];
                    const walk = document.createTreeWalker(document.body, NodeFilter.SHOW_ELEMENT | NodeFilter.SHOW_TEXT);
                    let n;
                    while ((n = walk.nextNode())) {
                        if (n.nodeType === 3) {
                            const p = n.parentElement;
                            if (!p || p.tagName === 'SCRIPT' || p.tagName === 'STYLE' || p.id === 'lang-btn') continue;
                            if (cjk.test(n.nodeValue)) hits.push(['text', p.closest('[id]')?.id || p.tagName, n.nodeValue.trim().slice(0, 120)]);
                        } else {
                            if (n.id === 'lang-btn') continue;
                            for (const attr of ['aria-label', 'title', 'placeholder']) {
                                const val = n.getAttribute(attr);
                                if (val && cjk.test(val)) hits.push([attr, n.id || n.closest('[id]')?.id || n.tagName, val.trim().slice(0, 120)]);
                            }
                        }
                    }
                    return hits;
                }"""
                cjk_hits = list(page.evaluate(collect_script))

                # Walk all 4 Data Trail steps
                page.keyboard.press("i")
                page.wait_for_timeout(80)
                cjk_hits.extend(page.evaluate(collect_script))
                for sel in (
                    '[data-trail-action="models"]', '[data-trail-model]',
                    '[data-trail-action="evidence"]', '[data-trail-branch]',
                ):
                    loc = page.locator(sel).first
                    if loc.count():
                        loc.dispatch_event("click")
                        page.wait_for_timeout(80)
                        cjk_hits.extend(page.evaluate(collect_script))
                if page.locator("#trail-close").count():
                    page.locator("#trail-close").dispatch_event("click")

                # Switch granularities and interact with Period table
                for g in ("day", "week", "month"):
                    page.locator(f'#tabs button[data-gran="{g}"]').dispatch_event("click")
                    page.wait_for_timeout(80)
                    cjk_hits.extend(page.evaluate(collect_script))
                page.locator("#thead button.th-sort").first.dispatch_event("click")
                if page.locator("#table-other-toggle").count():
                    page.locator("#table-other-toggle").dispatch_event("click")
                if page.locator("#tbody button.row-toggle").count():
                    page.locator("#tbody button.row-toggle").first.dispatch_event("click")
                cjk_hits.extend(page.evaluate(collect_script))

                # Open Command Palette
                page.evaluate("openPalette()")
                page.wait_for_timeout(60)
                cjk_hits.extend(page.evaluate(collect_script))
                page.evaluate("closePalette()")

                # Save a budget so Budget Manager delete-confirmation UI can be checked
                page.locator("#budget-edit").dispatch_event("click")
                page.fill("#budget-amount", "100")
                page.locator("#budget-save").dispatch_event("click")
                page.wait_for_timeout(80)

                # Open every modal & inner sub-views (help modal opens via '?')
                modals = [
                    ("#cost-price-btn", "#cost-x"),
                    ("#budget-edit", "#budget-x"),
                    ("#budget-manage", "#budget-manager-x"),
                    ("#almanac-open", "#almanac-x"),
                    ("#ach-open", "#ach-x"),
                    ("key:?", "#help-close"),
                    ("#passport-btn", "#share-close"),
                    ("#receipt-btn", "#share-close"),
                    ("[data-dest-replay]", "#replay-x"),
                ]
                for opener, closer in modals:
                    if opener.startswith("key:"):
                        page.keyboard.press(opener.split(":", 1)[1])
                    else:
                        loc = page.locator(opener).first
                        self.assertTrue(loc.count() > 0, opener)
                        loc.dispatch_event("click")
                    page.wait_for_timeout(100)
                    if opener == "#cost-price-btn":
                        inp = page.locator("#cost-editor-list input.cost-rate").first
                        inp.fill("2.5")
                        inp.dispatch_event("input")
                        rbtn = page.locator("#cost-editor-list button[data-cost-restore]:not([hidden])").first
                        if rbtn.count():
                            rbtn.dispatch_event("click")
                        page.select_option("#cost-currency", "CNY")
                        page.wait_for_timeout(60)
                    elif opener == "#budget-manage":
                        if page.locator("[data-budget-delete]").count():
                            page.locator("[data-budget-delete]").first.dispatch_event("click")
                            page.wait_for_timeout(60)
                    elif opener == "#ach-open":
                        if page.locator("#ach-earned-grid .badge").count():
                            page.locator("#ach-earned-grid .badge").first.dispatch_event("click")
                        cats = page.locator("#ach-body .cat-h")
                        for idx in range(min(3, cats.count())):
                            cats.nth(idx).dispatch_event("click")
                        page.wait_for_timeout(80)
                    cjk_hits.extend(page.evaluate(collect_script))
                    page.locator(closer).dispatch_event("click")
                    page.wait_for_timeout(60)

                self.assertEqual([], cjk_hits, f"Remaining CJK items in English UI: {cjk_hits[:10]}")

                # Switch back to Chinese and confirm previously English-leaking items restore to Chinese
                page.click("#mods-btn"); page.click("#lang-btn"); page.keyboard.press("Escape")
                page.wait_for_function("() => document.documentElement.lang === 'zh-CN'")
                zh_check = page.evaluate("""() => ({
                    snap: document.querySelector('.snapshot-details summary')?.textContent || '',
                    overview: document.querySelector('#section-overview h2')?.textContent || '',
                    prov: document.querySelector('#prov-sources')?.innerText || '',
                })""")
                self.assertEqual("快照说明", zh_check["snap"])
                self.assertEqual("用量总览", zh_check["overview"])
                self.assertNotIn("parsed records", zh_check["prov"])
                self.assertIn("已解析记录", zh_check["prov"])
                self.assertEqual([], page_errors)
                self.assertEqual([], console_errors)
            finally:
                context.close()

    def test_large_billion_zh_to_en_switch_preserves_user_data_and_roundtrips(self):
        from datetime import timedelta
        now = datetime(2026, 11, 18, 14, 0, 0)
        records = []
        for i in range(60):
            day = (now - timedelta(days=59 - i)).strftime("%Y-%m-%d")
            primary = "claude-sonnet" if i < 59 else "gpt-5"
            records.append({
                "source": "claude",
                "ts": f"{day}T10:00:00+08:00",
                "date": day,
                "model": primary,
                "input": 100_000_000,
                "output": 50_000_000,
                "cache_read": 10_000_000,
                "cache_write": 0,
                "total": 160_000_000,
                "session": f"sess-{i % 3}",
                "cwd": "/tmp/代码/tokens",
            })
            records.append({
                "source": "codex",
                "ts": f"{day}T13:00:00+08:00",
                "date": day,
                "model": "deepseek-chat",
                "input": 40_000_000,
                "output": 20_000_000,
                "cache_read": 0,
                "cache_write": 0,
                "total": 60_000_000,
                "session": "",
                "cwd": "",
            })
        with mock.patch(
            "tokens_cli.dashboard_payload.readers.build_session_index",
            return_value={},
        ), mock.patch(
            "tokens_cli.dashboard_payload.readers.session_title",
            return_value="测试中文会话标题",
        ), mock.patch(
            "tokens_cli.dashboard_payload.readers.load_session_summaries",
            return_value={},
        ):
            # Pin the generation day to the fixture's last data day: the
            # "today vs yesterday" briefing and the freshness label describe
            # 2026-11-18, not whichever day the test happens to run on.
            payload = report_dashboard.build_payload(
                records,
                since="2026-09-20",
                until="2026-11-18",
                sources=["claude", "codex"],
                generated_at=datetime(2026, 11, 18, 14, 0, 0,
                                        tzinfo=ZoneInfo("Asia/Shanghai")),
            )
        payload["generated"] = "2026-11-18T14:00:00"
        payload["calendar_day"] = "2026-11-18"
        payload["range"]["until"] = None
        payload["provenance"]["last_day"] = "2026-11-18"
        payload["provenance"]["replay_retained"] = 6
        payload["provenance"]["replay_eligible"] = 120
        html = report_dashboard.render_dashboard(
            dashboard_wire.encode_payload(payload),
            language="zh",
        )
        allowlist = ["/tmp/代码/tokens", "代码/tokens", "测试中文会话标题"]
        with tempfile.TemporaryDirectory() as tmpdir:
            html_path = Path(tmpdir) / "large-lang-switch.html"
            html_path.write_text(html, encoding="utf-8")
            context, page, page_errors, console_errors = self.new_page(
                path=html_path
            )
            try:
                page.wait_for_function(
                    "() => (document.getElementById('k-total')?.textContent || '').includes('亿')"
                )
                self.assertIn("亿", page.locator("#k-total").inner_text())

                for sel in (
                    "#section-cost", "#section-almanac", "#section-achievements",
                    "#section-project", "#section-modes", "#section-reuse", "#section-flow",
                ):
                    loc = page.locator(sel)
                    if loc.count():
                        loc.scroll_into_view_if_needed()
                        page.wait_for_timeout(60)
                page.evaluate("window.scrollTo(0, 0)")

                page.click("#mods-btn"); page.click("#lang-btn"); page.keyboard.press("Escape")
                page.wait_for_function("() => document.documentElement.lang === 'en'")
                page.wait_for_timeout(120)
                page.evaluate("document.querySelectorAll('details').forEach(d => { d.open = true; })")
                page.wait_for_timeout(80)

                report = page.evaluate(
                    """(allow) => {
                      const allowSorted = [...allow].sort((a, b) => b.length - a.length);
                      const cjk = /[\\u3400-\\u4dbf\\u4e00-\\u9fff\\uf900-\\ufaff]/;
                      const stripAllow = (value) => {
                        let text = value;
                        for (const item of allowSorted) {
                          if (item && text.includes(item)) text = text.split(item).join('');
                        }
                        return text;
                      };
                      const hits = [];
                      let userHits = 0;
                      const walk = document.createTreeWalker(document.body, NodeFilter.SHOW_ELEMENT | NodeFilter.SHOW_TEXT);
                      let node;
                      while ((node = walk.nextNode())) {
                        if (node.nodeType === 3) {
                          const parent = node.parentElement;
                          if (!parent || parent.closest('script,style,#lang-btn,[hidden]')) continue;
                          let cur = parent, visible = true;
                          while (cur) {
                            const cs = getComputedStyle(cur);
                            if (cs.display === 'none' || cs.visibility === 'hidden') { visible = false; break; }
                            cur = cur.parentElement;
                          }
                          if (!visible) continue;
                          const text = (node.nodeValue || '').trim();
                          if (!text || !cjk.test(text)) continue;
                          const stripped = stripAllow(text);
                          if (cjk.test(stripped)) {
                            hits.push(['text', parent.closest('[id]')?.id || parent.tagName, text.slice(0, 120)]);
                          } else {
                            userHits++;
                          }
                        } else if (node instanceof Element && !node.closest('script,style,[hidden]') && node.id !== 'lang-btn') {
                          for (const attr of ['title', 'aria-label', 'placeholder']) {
                            const val = node.getAttribute(attr);
                            if (!val || !cjk.test(val)) continue;
                            const stripped = stripAllow(val);
                            if (cjk.test(stripped)) {
                              hits.push([attr, node.id || node.closest('[id]')?.id || node.tagName, val.slice(0, 120)]);
                            } else {
                              userHits++;
                            }
                          }
                        }
                      }
                      document.querySelectorAll('#bar svg text, #bar svg title').forEach(el => {
                        const raw = (el.textContent || '').trim();
                        if (!raw || !cjk.test(raw)) return;
                        if (cjk.test(stripAllow(raw))) {
                          hits.push(['svg', el.tagName, raw.slice(0, 120)]);
                        }
                      });
                      return {
                        hits,
                        userHits,
                        kTotal: document.getElementById('k-total')?.textContent || '',
                        paceText: document.getElementById('pace-race')?.innerText || '',
                        provCap: document.getElementById('prov-capabilities')?.innerText || '',
                        provCopy: document.getElementById('prov-copy')?.innerText || '',
                      };
                    }""",
                    allowlist,
                )
                self.assertEqual([], report["hits"], f"Unexpected CJK after zh->en switch: {report['hits']}")
                self.assertGreater(report["userHits"], 0, "Allowlisted user data should stay intact")
                self.assertIn("B", report["kTotal"])
                self.assertIn("Last data day matches generation day", report["provCopy"])
                self.assertIn("Session Replay", report["provCap"])
                self.assertNotIn("会话回放", report["provCap"])
                self.assertIn("TODAY VS YESTERDAY", report["paceText"].upper())

                page.click("#mods-btn"); page.click("#lang-btn"); page.keyboard.press("Escape")
                page.wait_for_function("() => document.documentElement.lang === 'zh-CN'")
                page.wait_for_timeout(120)
                zh = page.evaluate("""() => ({
                  kTotal: document.getElementById('k-total')?.textContent || '',
                  scope: document.getElementById('section-scope')?.innerText || '',
                  pace: document.getElementById('pace-race')?.innerText || '',
                  provCopy: document.getElementById('prov-copy')?.innerText || '',
                })""")
                self.assertIn("亿", zh["kTotal"])
                self.assertIn("统计范围", zh["scope"])
                self.assertIn("今日 vs 昨日", zh["pace"].lower())
                self.assertIn("最后数据日与生成日一致", zh["provCopy"])
                self.assertEqual([], page_errors)
                self.assertEqual([], console_errors)
            finally:
                context.close()


@unittest.skipIf(sync_playwright is None, "Playwright is required")
class DashboardPerfMemoBrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        records = [
            {
                "source": "claude",
                "model": "claude-sonnet-4-6",
                "date": "2026-10-18",
                "ts": "2026-10-18T10:00:00+00:00",
                "input": 1_000_000,
                "output": 200_000,
                "cache_read": 500_000,
                "cache_write": 0,
                "total": 1_700_000,
                "billing": {"v": 1, "uncertain": False, "parts": [1_000_000, 200_000, 500_000, 0, 0]},
                "cwd": "/synthetic/repo-a",
                "session": "sess-1",
            },
            {
                "source": "codex",
                "model": "gpt-5.4",
                "date": "2026-10-19",
                "ts": "2026-10-19T11:00:00+00:00",
                "input": 800_000,
                "output": 100_000,
                "cache_read": 0,
                "cache_write": 0,
                "total": 900_000,
                "billing": {"v": 1, "uncertain": False, "parts": [800_000, 100_000, 0, 0, 0]},
                "cwd": "/synthetic/repo-b",
                "session": "sess-2",
            },
        ]
        for i in range(1, 10):
            records.append({
                "source": "opencode",
                "model": f"extra-model-{i:02d}",
                "date": "2026-10-19",
                "ts": f"2026-10-19T12:{i:02d}:00+00:00",
                "input": 1000 * i,
                "output": 500 * i,
                "cache_read": 0,
                "cache_write": 0,
                "total": 1500 * i,
                "billing": {"v": 1, "uncertain": False, "parts": [1000 * i, 500 * i, 0, 0, 0]},
                "cwd": "/synthetic/repo-b",
                "session": "sess-2",
            })

        payload = dashboard_payload.build_payload(
            records,
            sources=["claude", "codex", "opencode"],
            generated_at=datetime(2026, 10, 19, 12, 30, 0, tzinfo=timezone.utc),
            include_quota=False,
        )
        payload.setdefault("snapshot", {})["timezone"] = "UTC"
        wire = dashboard_wire.encode_payload(payload)
        html = report_dashboard.render_dashboard(wire, language="zh")
        cls.html_path = Path(cls._tmp.name) / "dashboard.html"
        cls.html_path.write_text(html, encoding="utf-8")

        cls._pw = sync_playwright().start()
        cls.browser = cls._pw.chromium.launch(headless=True)

    @classmethod
    def tearDownClass(cls):
        try:
            cls.browser.close()
        finally:
            cls._pw.stop()
            cls._tmp.cleanup()

    def _open_page(self):
        ctx = self.browser.new_context(viewport={"width": 1280, "height": 820})
        ctx.add_init_script("""
          try {
            localStorage.setItem('tk-theme', 'dark');
            localStorage.setItem('tk-motion', 'off');
          } catch (e) {}
        """)
        page = ctx.new_page()
        page.goto(self.html_path.as_uri(), wait_until="load")
        page.wait_for_function("() => typeof themeVisualsReady !== 'undefined' && themeVisualsReady")
        return ctx, page

    def test_invalidation_theme_switch_refreshes_derived_and_svg_palette(self):
        ctx, page = self._open_page()
        try:
            before = page.evaluate("""() => ({
                theme: document.documentElement.getAttribute('data-theme'),
                rev: stateRevision,
                barFills: Array.from(document.querySelectorAll('#bar rect.seg')).map(r => r.getAttribute('fill')),
                donutFills: Array.from(document.querySelectorAll('#donut path.slice')).map(p => p.getAttribute('fill')),
                darkColor: DATA.colors.dark['claude-sonnet-4-6'],
                lightColor: DATA.colors.light['claude-sonnet-4-6'],
            })""")
            self.assertEqual(before["theme"], "dark")
            self.assertNotEqual(before["darkColor"], before["lightColor"])
            self.assertIn(before["darkColor"], before["barFills"])
            self.assertIn(before["darkColor"], before["donutFills"])

            page.evaluate("() => applyTheme('light')")
            after = page.evaluate("""() => ({
                theme: document.documentElement.getAttribute('data-theme'),
                rev: stateRevision,
                barFills: Array.from(document.querySelectorAll('#bar rect.seg')).map(r => r.getAttribute('fill')),
                donutFills: Array.from(document.querySelectorAll('#donut path.slice')).map(p => p.getAttribute('fill')),
            })""")
            self.assertEqual(after["theme"], "light")
            self.assertGreater(after["rev"], before["rev"], "theme switch must invalidate derived cache")
            self.assertIn(before["lightColor"], after["barFills"])
            self.assertIn(before["lightColor"], after["donutFills"])
            self.assertNotIn(before["darkColor"], after["barFills"])
        finally:
            ctx.close()

    def test_invalidation_unit_price_save_updates_rendered_cost(self):
        ctx, page = self._open_page()
        try:
            page.evaluate("() => digOpen('section-cost')")
            cost_before = page.locator("#cost-body").inner_text()
            page.locator("#cost-price-btn").click()
            page.wait_for_selector("#cost-modal.open")
            first_row = page.locator("#cost-editor-list .cost-ed-row").first
            for part_idx, val in ((0, "10"), (1, "20"), (2, "2")):
                inp = first_row.locator(f"input.cost-rate[data-cost-part='{part_idx}']")
                if inp.count():
                    inp.fill(val)
            page.locator("#cost-save").click()
            page.wait_for_function("() => !document.getElementById('cost-modal').classList.contains('open')")
            cost_after = page.locator("#cost-body").inner_text()
            self.assertNotEqual(cost_before, cost_after, "saving unit price must refresh rendered cost")
            self.assertIn("15.00", cost_after)
        finally:
            ctx.close()

    def test_invalidation_live_push_language_and_source_filter(self):
        ctx, page = self._open_page()
        try:
            res = page.evaluate("""() => {
                const initSubs = allOtherSubModels().slice();
                const initMomentsZh = buildMomentEvents().map(e => e.label);

                // 1. Tool/source filter invalidates allOtherSubModels
                setSourceHidden('opencode', true);
                const hiddenSubs = allOtherSubModels().slice();
                restoreAllSources();
                const restoredSubs = allOtherSubModels().slice();

                // 2. Language switch invalidates buildMomentEvents
                toggleLanguage();
                const langAfterToggle = dashboardLanguage;
                const momentsEn = buildMomentEvents().map(e => e.label);
                toggleLanguage();
                const momentsZhBack = buildMomentEvents().map(e => e.label);

                // 3. tokens serve live push (reconcileLiveData) invalidates all caches
                const revBefore = dataRevision;
                const next = JSON.parse(JSON.stringify(DATA));
                next.calendar_day = '2026-10-20';
                next.generated = '2026-10-20T12:30:00+00:00';
                next.snapshot = Object.assign({}, next.snapshot, {
                    id: 'snap-live-2',
                    timezone: 'system local time',
                });
                next.other_models = (next.other_models || []).concat([
                    { day: '2026-10-20', models: { 'extra-model-live': 7777 } },
                ]);
                next.day = (next.day || []).concat([
                    {
                        period: '2026-10-20',
                        total: 500000,
                        calls: 2,
                        models: { 'claude-sonnet-4-6': 492223, other: 7777 },
                        model_calls: { 'claude-sonnet-4-6': 1, other: 1 },
                    },
                ]);
                next.day_details = Object.assign({}, next.day_details, {
                    '2026-10-20': {
                        cwds: [['repo-live', 500000, '/synthetic/repo-live', { 'claude-sonnet-4-6': 500000 }]],
                    },
                });
                reconcileLiveData(next);
                const revAfter = dataRevision;
                const liveSubs = allOtherSubModels().slice();
                const liveAllOtherSel = allOtherModelsSelected();
                applyRange('today');
                const liveTodayInfo = Object.assign({}, rangeInfo());
                applyRange('all');
                const liveMoments = buildMomentEvents().map(e => ({ kind: e.kind, day: e.day, label: e.label }));

                return {
                    initSubs,
                    hiddenSubs,
                    restoredSubs,
                    initMomentsZh,
                    langAfterToggle,
                    momentsEn,
                    momentsZhBack,
                    revBefore,
                    revAfter,
                    liveSubs,
                    liveAllOtherSel,
                    liveTodayInfo,
                    liveMoments,
                };
            }""")
            self.assertTrue(res["initSubs"], "initial other sub-models should be non-empty")
            self.assertEqual(res["hiddenSubs"], [], "hiding opencode must invalidate allOtherSubModels")
            self.assertEqual(res["restoredSubs"], res["initSubs"], "restoring sources must restore allOtherSubModels")
            self.assertEqual(res["langAfterToggle"], "en")
            self.assertNotEqual(res["initMomentsZh"], res["momentsEn"], "language switch must invalidate buildMomentEvents")
            self.assertTrue(
                any("Reached " in lbl or "Newly observed project " in lbl for lbl in res["momentsEn"]),
                f"expected English moment labels, got {res['momentsEn']}",
            )
            self.assertEqual(res["momentsZhBack"], res["initMomentsZh"])
            self.assertGreater(res["revAfter"], res["revBefore"], "reconcileLiveData must increment dataRevision")
            self.assertIn("extra-model-live", res["liveSubs"], "live push must invalidate allOtherSubModels")
            self.assertFalse(res["liveAllOtherSel"], "new live sub-model must invalidate allOtherModelsSelected")
            self.assertEqual(res["liveTodayInfo"]["since"], "2026-10-20")
            self.assertEqual(res["liveTodayInfo"]["timeZone"], "system local time")
            self.assertTrue(res["liveTodayInfo"]["anchored"])
            self.assertTrue(
                any(m["kind"] == "project" and m["day"] == "2026-10-20" and "repo-live" in m["label"] for m in res["liveMoments"]),
                f"live push must invalidate buildMomentEvents, got {res['liveMoments']}",
            )
        finally:
            ctx.close()


@unittest.skipIf(sync_playwright is None, "Playwright is not installed")
class DashboardPerfLazyBrowserTests(unittest.TestCase):
    """Browser tests for #99 perf optimizations (lazy daily table, cache invalidation,
    delegated #tbody hover, lazy mobile row detail, and dense >180 bar rendering)."""

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        base = date(2026, 12, 15)
        records = []
        for offset in range(200):
            day = (base - timedelta(days=offset)).isoformat()
            records.append({
                "source": "claude",
                "ts": f"{day}T10:00:00+00:00",
                "date": day,
                "model": "glm-5.3",
                "input": 1_000_000,
                "output": 0,
                "cache_read": 0,
                "cache_write": 0,
                "thoughts": 0,
                "total": 1_000_000,
                "billing": {"v": 1, "uncertain": False, "parts": [1_000_000, 0, 0, 0, 0]},
                "session": f"syn-glm-{offset}",
                "cwd": "/synthetic/perf-lazy",
            })
            if offset < 10:
                records.append({
                    "source": "codex",
                    "ts": f"{day}T11:00:00+00:00",
                    "date": day,
                    "model": "model-a",
                    "input": 250_000,
                    "output": 50_000,
                    "cache_read": 0,
                    "cache_write": 0,
                    "thoughts": 0,
                    "total": 300_000,
                    "session": f"syn-a-{offset}",
                    "cwd": "/synthetic/perf-lazy",
                })
        cls._base_day = base.isoformat()
        cls._generated_at = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)
        with mock.patch("tokens_cli.dashboard_payload.readers.build_session_index", return_value={}), \
             mock.patch("tokens_cli.dashboard_payload.readers.session_title", return_value=""), \
             mock.patch("tokens_cli.dashboard_payload.readers.load_session_summaries", return_value={}):
            payload = report_dashboard.build_payload(
                records,
                since=(base - timedelta(days=199)).isoformat(),
                until=base.isoformat(),
                sources=["claude", "codex"],
                generated_at=cls._generated_at,
            )
        cls._html_path = Path(cls._tmp.name) / "perf-lazy.html"
        cls._html_path.write_text(
            report_dashboard.render_dashboard(dashboard_wire.encode_payload(payload)),
            encoding="utf-8",
        )
        cls._pw = sync_playwright().start()
        cls._browser = cls._pw.chromium.launch(headless=True)

    @classmethod
    def tearDownClass(cls):
        try:
            cls._browser.close()
        finally:
            cls._pw.stop()
            cls._tmp.cleanup()

    def _new_page(self, fixed_time=None, viewport=None, accept_downloads=False):
        ctx = self._browser.new_context(
            viewport=viewport or {"width": 1280, "height": 820},
            reduced_motion="reduce",
            accept_downloads=accept_downloads,
        )
        page = ctx.new_page()
        errors, console = [], []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("console", lambda m: console.append(m.text) if m.type == "error" else None)
        page.clock.set_fixed_time(fixed_time if fixed_time is not None else self._generated_at)
        page.goto(self._html_path.resolve().as_uri(), wait_until="load")
        return ctx, page, errors, console

    def test_daily_table_empty_when_collapsed_and_renders_on_expand(self):
        ctx, page, errors, console = self._new_page()
        try:
            self.assertFalse(page.locator("#daily-table-details").evaluate("e => e.open"))
            self.assertEqual(0, page.locator("#daily-tbody tr").count())
            page.evaluate("digOpen('section-daily-models')")
            summary = page.locator("#daily-table-details summary").inner_text()
            self.assertIn("210 行", summary)
            page.locator("#daily-table-details summary").click()
            page.wait_for_function("() => document.getElementById('daily-table-details').open === true && document.querySelectorAll('#daily-tbody tr').length === 210")
            self.assertEqual(210, page.locator("#daily-tbody tr").count())
            self.assertIn(self._base_day, page.locator("#daily-tbody").inner_text())
            self.assertEqual([], errors)
            self.assertEqual([], console)
        finally:
            ctx.close()

    def test_daily_table_refreshes_when_open_on_range_change(self):
        ctx, page, errors, console = self._new_page()
        try:
            page.evaluate("digOpen('section-daily-models')")
            page.locator("#daily-table-details summary").click()
            page.wait_for_function("() => document.querySelectorAll('#daily-tbody tr').length === 210")

            page.locator('#range-presets button[data-range="last7"]').click()
            page.wait_for_function("() => state.range === 'last7'")
            self.assertEqual(14, page.locator("#daily-tbody tr").count())
            self.assertIn("14 行", page.locator("#daily-table-details summary").inner_text())

            page.locator('#range-presets button[data-range="all"]').click()
            page.wait_for_function("() => state.range === 'all'")
            self.assertEqual(210, page.locator("#daily-tbody tr").count())

            page.locator("#daily-table-details summary").click()
            page.wait_for_function("() => document.getElementById('daily-table-details').open === false")
            page.locator('#range-presets button[data-range="last7"]').click()
            page.wait_for_function("() => state.range === 'last7'")
            self.assertEqual(0, page.locator("#daily-tbody tr").count())
            self.assertIn("14 行", page.locator("#daily-table-details summary").inner_text())
            page.locator("#daily-table-details summary").click()
            page.wait_for_function("() => document.querySelectorAll('#daily-tbody tr').length === 14")
            self.assertEqual([], errors)
            self.assertEqual([], console)
        finally:
            ctx.close()

    def test_cache_invalidation_on_model_filter(self):
        ctx, page, errors, console = self._new_page()
        try:
            page.evaluate("digOpen('section-daily-models')")
            page.locator("#daily-table-details summary").click()
            page.wait_for_function("() => document.querySelectorAll('#daily-tbody tr').length === 210")

            page.evaluate("setModels(['model-a'])")
            self.assertEqual(10, page.locator("#daily-tbody tr").count())
            self.assertNotIn("glm-5.3", page.locator("#daily-tbody").inner_text())

            page.locator("#daily-table-details summary").click()
            page.evaluate("setModels(['glm-5.3'])")
            self.assertEqual(0, page.locator("#daily-tbody tr").count())
            page.locator("#daily-table-details summary").click()
            page.wait_for_function("() => document.querySelectorAll('#daily-tbody tr').length === 200")
            self.assertNotIn("model-a", page.locator("#daily-tbody").inner_text())
            self.assertEqual([], errors)
            self.assertEqual([], console)
        finally:
            ctx.close()

    def test_cache_invalidation_on_price_edit_via_ui(self):
        ctx, page, errors, console = self._new_page()
        try:
            page.evaluate("digOpen('section-daily-models')")
            page.locator('#range-presets button[data-range="today"]').click()
            page.locator("#daily-table-details summary").click()
            page.wait_for_function("() => document.querySelectorAll('#daily-tbody tr').length === 2")
            glm_row = page.locator('#daily-tbody tr:has-text("glm-5.3")')
            self.assertIn("$1.40", glm_row.inner_text())

            page.locator("#cost-price-btn").click()
            key = json.dumps(["claude", "glm-5.3"], separators=(",", ":"))
            inp = page.locator(f'#cost-editor-list input.cost-rate[data-cost-part="0"][data-cost-key=\'{key}\']')
            inp.fill("2.80")
            page.locator("#cost-save").click()
            self.assertIn("$2.80", glm_row.inner_text())
            self.assertEqual(
                "$2.80",
                page.evaluate("d => CostCore.moneyText(dailyCostFor(d, 'glm-5.3').scaled, 'USD')", self._base_day),
            )

            page.locator("#daily-table-details summary").click()
            page.locator("#cost-price-btn").click()
            inp.fill("4.20")
            page.locator("#cost-save").click()
            page.locator("#daily-table-details summary").click()
            page.wait_for_function("() => document.getElementById('daily-table-details').open === true && document.querySelectorAll('#daily-tbody tr').length === 2")
            self.assertIn("$4.20", page.locator('#daily-tbody tr:has-text("glm-5.3")').inner_text())
            self.assertEqual([], errors)
            self.assertEqual([], console)
        finally:
            ctx.close()

    def test_cache_invalidation_on_timezone_change(self):
        ctx, page, errors, console = self._new_page(
            fixed_time=datetime(2026, 12, 15, 22, 30, tzinfo=timezone.utc)
        )
        try:
            page.evaluate("digOpen('section-daily-models')")
            page.evaluate("DATA.snapshot.timezone = 'Asia/Shanghai'")
            page.locator('#range-presets button[data-range="today"]').click()
            page.locator("#daily-table-details summary").click()
            page.wait_for_function("() => document.getElementById('daily-table-details').open === true && document.querySelectorAll('#daily-tbody tr').length === 1")
            self.assertNotIn("2026-12-15", page.locator("#daily-tbody").inner_text())
            self.assertIn("0 行", page.locator("#daily-table-details summary").inner_text())

            page.evaluate("() => { DATA.snapshot.timezone = 'UTC'; applyRange('today'); }")
            self.assertEqual(2, page.locator("#daily-tbody tr").count())
            self.assertIn("2026-12-15", page.locator("#daily-tbody").inner_text())
            self.assertIn("2 行", page.locator("#daily-table-details summary").inner_text())

            page.evaluate("() => { DATA.snapshot.timezone = 'Asia/Shanghai'; applyRange('today'); }")
            self.assertNotIn("2026-12-15", page.locator("#daily-tbody").inner_text())
            self.assertIn("无已记录日级用量", page.locator("#daily-tbody").inner_text())
            self.assertIn("0 行", page.locator("#daily-table-details summary").inner_text())
            self.assertEqual([], errors)
            self.assertEqual([], console)
        finally:
            ctx.close()

    def test_cache_invalidation_on_theme_change(self):
        ctx, page, errors, console = self._new_page()
        try:
            page.evaluate("digOpen('section-daily-models')")
            page.evaluate("""() => {
                DATA.colors = DATA.colors || {light: {}, dark: {}};
                DATA.colors.light = Object.assign({}, DATA.colors.light, {'glm-5.3': '#112233'});
                DATA.colors.dark = Object.assign({}, DATA.colors.dark, {'glm-5.3': '#aabbcc'});
                applyTheme('light');
            }""")
            page.locator('#range-presets button[data-range="today"]').click()
            page.locator("#daily-table-details summary").click()
            page.wait_for_function("() => document.querySelectorAll('#daily-tbody tr').length === 2")
            dot_color = lambda: page.locator('#daily-tbody tr:has-text("glm-5.3") .cost-dot').evaluate(
                "el => el.style.background"
            )
            self.assertIn("17, 34, 51", dot_color())

            page.evaluate("applyTheme('dark')")
            self.assertIn("170, 187, 204", dot_color())

            page.locator("#daily-table-details summary").click()
            page.evaluate("applyTheme('light')")
            page.locator("#daily-table-details summary").click()
            page.wait_for_function("() => document.getElementById('daily-table-details').open === true && document.querySelectorAll('#daily-tbody tr').length === 2")
            self.assertIn("17, 34, 51", dot_color())
            self.assertEqual([], errors)
            self.assertEqual([], console)
        finally:
            ctx.close()

    def test_table_delegated_hover_highlights_bar_and_row_and_lazy_detail(self):
        ctx, page, errors, console = self._new_page()
        try:
            page.evaluate("digOpen('section-trend'); document.getElementById('trend-table-details').open = true;")
            row = page.locator("#tbody tr[data-period]").first
            detail_td = page.locator("#tbody tr.row-detail td").first
            self.assertEqual(0, detail_td.evaluate("td => td.childNodes.length"))

            row.dispatch_event("pointerenter")
            self.assertEqual(1, page.locator("#bar .barstack.scrub-preview").count())
            self.assertEqual(1, page.locator("#tbody tr.row-linked").count())
            self.assertNotEqual("", page.locator("#trend-readout").inner_text())
            row.dispatch_event("pointerleave")
            self.assertEqual(0, page.locator("#bar .barstack.scrub-preview").count())
            self.assertEqual(0, page.locator("#tbody tr.row-linked").count())

            first_td = row.locator("td").nth(1)
            first_td.scroll_into_view_if_needed()
            first_td.hover()
            self.assertEqual(1, page.locator("#bar .barstack.scrub-preview").count())
            self.assertEqual(1, page.locator("#tbody tr.row-linked").count())
            page.mouse.move(5, 5)
            self.assertEqual(0, page.locator("#bar .barstack.scrub-preview").count())
            self.assertEqual(0, page.locator("#tbody tr.row-linked").count())

            row.locator(".row-toggle").dispatch_event("click")
            self.assertEqual(1, detail_td.locator(".dl-grid").count())
            self.assertEqual([], errors)
            self.assertEqual([], console)
        finally:
            ctx.close()

    def test_dense_bar_skips_overlapping_xlabels_and_keeps_shared_tooltip_and_aria(self):
        ctx, page, errors, console = self._new_page()
        try:
            self.assertEqual(0, page.locator("#bar-shared-title").count())
            self.assertGreater(page.locator("#bar .seg title").count(), 0)

            page.evaluate("setGran('day')")
            self.assertEqual(200, page.locator("#bar .barstack").count())
            xlabel_count = page.locator("#bar text.xlabel").count()
            self.assertGreaterEqual(xlabel_count, 2)
            self.assertLess(xlabel_count, 40)
            self.assertEqual(0, page.locator("#bar .seg title").count())
            self.assertEqual(0, page.locator("#bar .bar-hit title").count())
            self.assertEqual(1, page.locator("#bar-shared-title").count())

            aria_ok = page.evaluate("""() => {
                const bars = [...document.querySelectorAll('#bar .barstack')];
                return bars.length === 200 && bars.every(b => {
                    const a = b.getAttribute('aria-label') || '';
                    return a.includes(fmtLabel(b.dataset.period, 'day')) && /\\d/.test(a);
                });
            }""")
            self.assertTrue(aria_ok)

            hit = page.locator("#bar .bar-hit").last
            period = hit.get_attribute("data-period")
            expected_label = page.evaluate("p => fmtLabel(p, 'day')", period)
            hit.dispatch_event("pointerover")
            tip_zh = page.locator("#bar-shared-title").text_content()
            self.assertIn(expected_label, tip_zh)
            self.assertIn("Token", tip_zh)
            hit.dispatch_event("pointerout")

            page.evaluate("applyLanguage('en', false)")
            hit = page.locator("#bar .bar-hit").last
            hit.dispatch_event("pointerover")
            tip_en = page.locator("#bar-shared-title").text_content()
            self.assertIn(expected_label, tip_en)
            self.assertIn("Tokens", tip_en)
            self.assertNotIn("主力", tip_en)

            # Moving pointer to non-bar SVG element clears shared tooltip
            page.locator("#bar line.axis").first.dispatch_event("pointerover")
            self.assertEqual("", page.locator("#bar-shared-title").text_content())

            # Keyboard navigation & screen-reader attributes stay intact on >180 bars
            page.evaluate("digOpen('section-trend')")
            bar0 = page.locator('#bar .barstack[tabindex="0"]')
            self.assertEqual(1, bar0.count())
            self.assertEqual("button", bar0.get_attribute("role"))
            bar0.focus()
            page.keyboard.press("Home")
            self.assertEqual("0", page.evaluate("() => document.activeElement?.dataset?.index"))
            self.assertEqual("true", page.evaluate("() => document.activeElement?.getAttribute('aria-current')"))
            page.keyboard.press("ArrowRight")
            self.assertEqual("1", page.evaluate("() => document.activeElement?.dataset?.index"))
            page.keyboard.press("End")
            self.assertEqual("199", page.evaluate("() => document.activeElement?.dataset?.index"))
            self.assertNotEqual("", page.locator("#scrub-status").inner_text())
            page.keyboard.press("Enter")
            self.assertEqual(self._base_day, page.evaluate("() => state.focusPeriod"))

            self.assertEqual([], errors)
            self.assertEqual([], console)
        finally:
            ctx.close()

    def test_daily_table_collapsed_csv_source_calendar_lang_live_and_price_caliber(self):
        ctx, page, errors, console = self._new_page(accept_downloads=True)
        try:
            page.evaluate("digOpen('section-daily-models')")

            # 1. CSV export while collapsed must match expanded CSV verbatim
            self.assertEqual(0, page.locator("#daily-tbody tr").count())
            with page.expect_download() as dl_collapsed:
                page.locator("#daily-csv-btn").click()
            csv_collapsed = Path(dl_collapsed.value.path()).read_text(encoding="utf-8")
            page.locator("#daily-table-details summary").click()
            page.wait_for_function("() => document.querySelectorAll('#daily-tbody tr').length === 210")
            with page.expect_download() as dl_expanded:
                page.locator("#daily-csv-btn").click()
            csv_expanded = Path(dl_expanded.value.path()).read_text(encoding="utf-8")
            self.assertEqual(csv_collapsed, csv_expanded)
            self.assertEqual(211, len(csv_collapsed.strip().splitlines()))

            # 2. Source/tool filter while collapsed and while open
            page.locator("#daily-table-details summary").click()
            page.wait_for_function("() => !document.getElementById('daily-table-details').open")
            page.evaluate("""() => {
                rawHiddenSources.add('codex');
                saveHiddenSources(rawHiddenSources);
                invalidateDerived();
                renderSourceToggles();
                renderFilters();
                render();
            }""")
            self.assertEqual(0, page.locator("#daily-tbody tr").count())
            self.assertIn("200 行", page.locator("#daily-table-details summary").inner_text())
            page.locator("#daily-table-details summary").click()
            page.wait_for_function("() => document.querySelectorAll('#daily-tbody tr').length === 200")
            self.assertNotIn("model-a", page.locator("#daily-tbody").inner_text())
            page.evaluate("""() => {
                rawHiddenSources.delete('codex');
                saveHiddenSources(rawHiddenSources);
                invalidateDerived();
                renderSourceToggles();
                renderFilters();
                render();
            }""")
            page.wait_for_function("() => document.querySelectorAll('#daily-tbody tr').length === 210")

            # 3. Date strip and calendar picker clicks open folded table with exact day rows
            page.locator("#daily-table-details summary").click()
            page.wait_for_function("() => !document.getElementById('daily-table-details').open")
            page.locator('#daily-date-strip button[data-strip-day="2026-12-14"]').click()
            page.wait_for_function(
                "() => document.getElementById('daily-table-details').open && document.querySelectorAll('#daily-tbody tr').length === 2"
            )
            self.assertIn("2026-12-14", page.locator("#daily-tbody").inner_text())

            page.locator("#daily-table-details summary").click()
            page.wait_for_function("() => !document.getElementById('daily-table-details').open")
            page.locator("#daily-calendar-picker summary").click()
            page.wait_for_function(
                "() => document.getElementById('daily-calendar-picker').open && document.querySelectorAll('#daily-calendar-grid button[data-calendar-day]').length > 0"
            )
            btn13 = page.locator('#daily-calendar-grid button[data-calendar-day="2026-12-13"]')
            btn13.focus()
            btn13.click()
            page.wait_for_function(
                "() => document.getElementById('daily-table-details').open && state.rangeDate === '2026-12-13' && document.querySelectorAll('#daily-tbody tr').length === 2"
            )
            self.assertIn("2026-12-13", page.locator("#daily-tbody").inner_text())

            # 4. Language switch while collapsed and while open
            page.locator('#range-presets button[data-range="all"]').click()
            page.locator("#daily-table-details summary").click()
            page.wait_for_function("() => !document.getElementById('daily-table-details').open")
            page.locator("#mods-btn").click(); page.locator("#lang-btn").click(); page.keyboard.press("Escape")
            page.wait_for_function("() => dashboardLanguage === 'en'")
            self.assertEqual(0, page.locator("#daily-tbody tr").count())
            self.assertIn("Daily model table", page.locator("#daily-table-details summary").inner_text())
            page.locator("#daily-table-details summary").click()
            page.wait_for_function("() => document.querySelectorAll('#daily-tbody tr').length === 210")
            self.assertIn("Cost (trusted parts)", page.locator("#daily-thead").inner_text())
            self.assertIn("Complete", page.locator("#daily-tbody tr").first.inner_text())
            page.locator("#mods-btn").click(); page.locator("#lang-btn").click(); page.keyboard.press("Escape")
            page.wait_for_function("() => dashboardLanguage === 'zh'")
            self.assertIn("费用（可信 parts 聚合）", page.locator("#daily-thead").inner_text())
            self.assertIn("完整", page.locator("#daily-tbody tr").first.inner_text())

            # 5. Live data push (reconcileLiveData) while collapsed and while open
            page.locator("#daily-table-details summary").click()
            page.wait_for_function("() => !document.getElementById('daily-table-details').open")
            page.evaluate("""() => {
                const next = JSON.parse(JSON.stringify(DATA));
                next.day = next.day.concat([{
                    period: '2026-12-16',
                    total: 2000000,
                    calls: 1,
                    models: {'glm-5.3': 2000000},
                    model_calls: {'glm-5.3': 1},
                    request_models: {},
                }]);
                const glmIdx = next.cost.models.findIndex(m => m.identity === 'glm-5.3');
                next.cost.rows = next.cost.rows.concat([
                    ['2026-12-16', glmIdx, [2000000, 0, 0, 0, 0], 2000000, 1, false]
                ]);
                next.snapshot = Object.assign({}, next.snapshot, {id: 'live-next-1'});
                window._prevDataSnapshot = JSON.parse(JSON.stringify(DATA));
                reconcileLiveData(next);
            }""")
            self.assertEqual(0, page.locator("#daily-tbody tr").count())
            self.assertIn("211 行", page.locator("#daily-table-details summary").inner_text())
            page.locator("#daily-table-details summary").click()
            page.wait_for_function("() => document.querySelectorAll('#daily-tbody tr').length === 211")
            first_row = page.locator("#daily-tbody tr").first.inner_text()
            self.assertIn("2026-12-16", first_row)
            self.assertIn("$2.80", first_row)
            page.evaluate("() => reconcileLiveData(window._prevDataSnapshot)")
            page.wait_for_function("() => document.querySelectorAll('#daily-tbody tr').length === 210")

            # 6. Price caliber switch (reference off & currency USD -> CNY) invalidates cache & table
            page.locator('#range-presets button[data-range="today"]').click()
            page.wait_for_function("() => document.querySelectorAll('#daily-tbody tr').length === 2")
            self.assertIn("$1.40", page.locator('#daily-tbody tr:has-text("glm-5.3")').inner_text())
            page.locator("#cost-price-btn").click()
            page.locator("#cost-reference").uncheck()
            page.locator("#cost-save").click()
            self.assertNotIn("$1.40", page.locator('#daily-tbody tr:has-text("glm-5.3")').inner_text())
            self.assertEqual(
                "partial",
                page.evaluate("d => dailyCostFor(d, 'glm-5.3').status", self._base_day),
            )

            page.locator("#cost-price-btn").click()
            page.locator("#cost-currency").select_option("CNY")
            if page.locator("#cost-currency-ok").is_visible():
                page.locator("#cost-currency-ok").click()
            key = json.dumps(["claude", "glm-5.3"], separators=(",", ":"))
            page.locator(
                f'#cost-editor-list input.cost-rate[data-cost-part="0"][data-cost-key=\'{key}\']'
            ).fill("10.00")
            page.locator("#cost-save").click()
            self.assertIn("¥10.00", page.locator('#daily-tbody tr:has-text("glm-5.3")').inner_text())

            self.assertEqual([], errors)
            self.assertEqual([], console)
        finally:
            ctx.close()


if __name__ == "__main__":
    unittest.main()
