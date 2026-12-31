"""The production live dashboard, with only synthetic, intercepted requests."""
from tests import _hermetic  # noqa: F401

import csv
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from tokens_cli import dashboard_wire, report_dashboard

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

HOME = "http://127.0.0.1:37241/"
STORE = "tk-meter-v1"
SECRET = "SYNTHETIC-never-copy-42"


def fixture(phase):
    def usage(src, model, n, read, day="2026-07-02"):
        parts = [n - read - 10, 10, read, 0, 0]
        return dict(source=src, model=model, date=day, ts=day + "T11:00:00+00:00",
                    input=parts[0], output=10, cache_read=read, cache_write=0,
                    total=n, session=SECRET, cwd="/synthetic/" + SECRET,
                    billing={"v": 1, "parts": parts, "uncertain": False})

    rows = [
        usage("claude", "claude-3", 40, 10, "2026-07-01"),
        usage("codex", "gpt-5.4", 100, 60),
    ]
    if phase:
        rows += [
            usage("claude", "claude-3", 1400, 200, "2026-07-01"),
            usage("codex", "gpt-5.4", 391000, 322000),
            usage("claude", "gpt-5.4", 132000, 43000),
            usage("gemini", "gemini-2.5-pro", 72500, 25000),
        ]
    if phase > 1:
        rows.append(usage("codex", "gpt-5.4", 900, 300))
    when = datetime(2026, 7, 2, 12, phase * 10, tzinfo=timezone.utc)
    data = report_dashboard.build_payload(
        rows, sources=["claude", "codex", "gemini"], generated_at=when,
        include_quota=False, include_budget=False, include_pricing_overrides=False,
        session_titles={SECRET: SECRET})
    data["snapshot"]["timezone"] = "UTC"
    status = dict(enabled=True, checked_at=when.isoformat(), has_snapshot=True, refreshing=False,
                  restored=False, interval=600, poll_interval=60, snapshot=data["snapshot"]["id"],
                  revision=phase + 1, etag=f'"live-{phase + 1}"', error=None, error_details=None)
    return data, status


@unittest.skipIf(sync_playwright is None, "Playwright is not installed")
class MeterRuntimeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixtures = [fixture(i) for i in range(3)]
        runner = sync_playwright().start()
        cls.addClassCleanup(runner.stop)
        engine = os.environ.get("TOKENS_DASHBOARD_BROWSER", "chromium")
        options = {}
        if sys.platform == "darwin" and engine == "firefox":
            home = tempfile.TemporaryDirectory()
            cls.addClassCleanup(home.cleanup)
            for name in ("Library/Caches", "Library/Application Support", "Library/Preferences",
                         "Library/Logs", "Desktop", "Documents", "Downloads"):
                (Path(home.name) / name).mkdir(parents=True, exist_ok=True)
            options["env"] = {"HOME": home.name, "CFFIXED_USER_HOME": home.name, "PATH": "/usr/bin:/bin"}
        cls.browser = getattr(runner, engine).launch(**options)
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.context = self.browser.new_context(
            service_workers="block", reduced_motion="reduce", has_touch=True,
            viewport={"width": 1110, "height": 860}, timezone_id="UTC")
        self.addCleanup(self.context.close)
        self.phase = 0
        self.flags = {}
        self.failed_wire = self.anonymous = False
        self.errors = []
        self.requests = []
        self.context.route("**/*", self.route)

    def route(self, route):
        req = route.request
        path = urlsplit(req.url).path
        if not req.url.startswith(HOME) or req.method != "GET":
            self.errors.append("unexpected request")
            return route.abort()
        self.requests.append(path)
        data, status = self.fixtures[self.phase]
        status = {**status, **self.flags}
        if self.anonymous:
            data = {**data, "anonymized": True}
        wire = dashboard_wire.encode_payload(data)
        if path == "/":
            return route.fulfill(content_type="text/html; charset=utf-8",
                                 body=report_dashboard.render_dashboard(wire, live=status))
        if path == "/api/status":
            return route.fulfill(json=status)
        if path == "/api/snapshot":
            return route.fulfill(json={**status, "wire": None if self.failed_wire else wire})
        if path == "/favicon.ico":
            return route.fulfill(status=204, body="")
        self.errors.append("new endpoint")
        return route.abort()

    def tearDown(self):
        self.assertEqual(self.errors, [])

    def page(self, script="", link=True):
        p = self.context.new_page()
        p.set_default_timeout(10000)
        if script:
            p.add_init_script(script)
        p.on("pageerror", lambda err: self.errors.append(str(err)))
        p.goto(HOME + ("?meter=1" if link else ""))
        p.wait_for_selector("#live-beacon.live")
        if link:
            p.wait_for_selector("#usage-meter:visible")
        return p

    def start(self, p):
        p.tap("#meter-start")
        p.wait_for_function("document.querySelector('#meter-total').textContent.includes('等待')")
        return self.stored(p)

    def stored(self, p):
        return p.evaluate("key=>JSON.parse(localStorage.getItem(key))", STORE)

    def update(self, p, phase, status="updated"):
        self.phase = phase
        with p.expect_response("**/api/status"):
            p.select_option("#live-refresh", "300" if p.input_value("#live-refresh") == "60" else "60")
        p.wait_for_selector("#live-beacon." + status)

    def values(self, p):
        return p.locator("#meter-rows summary b").all_text_contents()

    def test_round_refresh_freeze_undo_and_no_extra_network(self):
        p = self.page()
        self.assertEqual(p.inner_text("#meter-total strong"), "100")
        self.assertIsNone(self.stored(p))
        before = len(self.requests)
        start = self.start(p)
        self.assertIn("常规扫描间隔 10 分钟", p.inner_text("#meter-note"))
        self.assertEqual(start["start"]["rows"][0][:3], ["2026-07-01", None, None])
        self.assertNotIn(SECRET, json.dumps(start))
        self.assertTrue(p.is_disabled("#meter-stop"))
        self.assertTrue(p.is_hidden("#meter-copy"))
        p.tap("#meter-day")
        self.assertTrue(p.is_hidden("#meter-stop"))
        p.tap("#meter-round")
        self.assertEqual(before, len(self.requests))
        self.update(p, 1)
        self.assertEqual(p.inner_text("#meter-total strong"), "595,500")
        self.assertIn("+1,400", p.inner_text("#meter-past"))
        self.assertEqual(self.stored(p), start)
        p.click("#meter-stop")
        self.assertIn("已结束", p.inner_text("#meter-title"))
        self.update(p, 2)
        self.assertEqual(p.inner_text("#meter-total strong"), "595,500")
        p.click("#meter-day")
        self.assertEqual(p.inner_text("#meter-total strong"), "596,500")
        p.click("#meter-round")
        p.click("#meter-undo")
        self.assertEqual(p.inner_text("#meter-total strong"), "596,400")
        self.assertEqual(self.stored(p), start)
        self.assertEqual(self.requests.count("/api/snapshot"), 2)

    def test_filters_shared_model_components_and_changed_leader(self):
        p = self.page()
        self.start(p)
        self.update(p, 1)
        p.click('#bento-range-seg [data-range="all"]')
        self.assertEqual(p.inner_text("#meter-total strong"), "595,500")
        self.assertEqual(self.values(p), ["391,000", "132,000", "72,500"])
        self.assertIn("Claude Code", p.inner_text("#meter-answer"))
        p.tap("#meter-flip")
        self.assertEqual(self.values(p), ["89,000", "69,000", "47,500"])
        p.tap('#meter-groups [data-by="model"]')
        self.assertEqual(self.values(p), ["158,000", "47,500"])
        p.locator("#meter-rows summary").first.tap()
        p.wait_for_selector(".um-detail .um-pair")
        self.assertEqual(p.locator(".um-detail b").all_text_contents(), ["89,000", "69,000"])
        p.select_option("#meter-metric", "calls")
        p.wait_for_selector(".um-entry[open] .um-detail")
        self.assertEqual(self.values(p), ["2", "1"])
        p.click('[data-by="day"]')
        for k, n in (("input", "205,470"), ("cache_read", "390,000"), ("output", "30"),
                     ("thoughts", "0"), ("cache_write", "0")):
            p.select_option("#meter-metric", k)
            self.assertEqual(self.values(p), [n])
        self.assertEqual(p.get_attribute('#bento-range-seg [data-range="all"]', "aria-pressed"), "true")

    def test_previous_complete_result_while_busy_invalid_wire_and_status_only(self):
        p = self.page()
        start = self.start(p)
        self.failed_wire = True
        self.update(p, 1, "error")
        self.assertEqual(self.stored(p), start)
        self.assertIn("等待", p.inner_text("#meter-total"))
        self.assertNotIn("12:10", p.inner_text("#meter-window"))
        self.assertTrue(p.is_disabled("#meter-stop"))
        self.failed_wire = False
        self.flags = {"refreshing": True}
        self.update(p, 1)
        self.assertEqual(p.inner_text("#meter-total strong"), "595,500")
        self.assertTrue(p.is_disabled("#meter-stop"))
        self.flags = {"checked_at": "2026-07-02T12:15:00+00:00"}
        self.update(p, 1, "live")
        self.assertIn("12:15", p.inner_text("#meter-window"))
        self.assertTrue(p.is_enabled("#meter-stop"))
        self.assertEqual(self.requests.count("/api/snapshot"), 2)
        p.select_option("#live-refresh", "0")
        self.assertTrue(p.is_disabled("#meter-stop"))
        self.assertIn("暂停", p.inner_text("#meter-warning"))

    def test_unchanged_scan_reload_and_confirmed_replacement(self):
        p = self.page()
        self.start(p)
        self.flags = {"checked_at": "2026-07-02T12:05:00+00:00"}
        self.update(p, 0, "live")
        p.wait_for_function("document.querySelector('#meter-total strong').textContent==='0'")
        self.assertEqual(self.requests.count("/api/snapshot"), 0)
        p.click("#meter-stop")
        result = self.stored(p)
        self.assertTrue(result["finish"])
        p.close()
        self.flags = {}
        self.phase = 1
        p = self.page()
        self.assertIn("已结束", p.inner_text("#meter-title"))
        self.assertEqual(p.inner_text("#meter-total strong"), "0")
        p.click("#meter-start")
        p.click("#meter-cancel")
        self.assertEqual(self.stored(p), result)
        p.click("#meter-start")
        p.click("#meter-confirm-ok")
        self.assertIsNone(self.stored(p)["finish"])
        self.assertIn("等待", p.inner_text("#meter-total strong"))
        p.click("#meter-undo")
        self.assertEqual(self.stored(p), result)

    def test_cross_tab_updates_and_explicit_clearing(self):
        p = self.page()
        second = self.page()
        self.start(p)
        second.wait_for_selector("#meter-stop:visible")
        self.update(p, 1)
        p.click("#meter-stop")
        second.wait_for_function("document.getElementById('meter-title').textContent.includes('已结束')")
        self.assertEqual(second.inner_text("#meter-total strong"), "595,500")
        self.assertTrue(second.is_disabled("#meter-start"))
        self.assertTrue(second.is_disabled("#meter-import"))
        self.assertIn("早于结束", second.inner_text("#meter-warning"))
        self.assertTrue(p.is_enabled("#meter-start"))
        p.click("#meter-options summary")
        p.click("#meter-clear")
        self.assertTrue(p.locator("#meter-cancel").evaluate("b=>b===document.activeElement"))
        p.keyboard.press("Escape")
        self.assertTrue(self.stored(p)["finish"])
        p.click("#meter-clear")
        p.click("#meter-confirm-ok")
        second.wait_for_function("document.getElementById('meter-title').textContent.includes('当日')")
        self.assertTrue(second.is_hidden("#meter-stop"))
        self.assertEqual(second.inner_text("#meter-total strong"), "100")
        self.assertIsNone(self.stored(second))
        self.assertTrue(p.is_hidden("#meter-undo"))

    def test_download_and_import_start_and_read_csv(self):
        p = self.page()
        original = self.start(p)
        p.click("#meter-options summary")
        with p.expect_download() as download:
            p.click("#meter-export")
        start = download.value.path().read_text(encoding="utf-8")
        self.assertEqual(json.loads(start), original["start"])
        self.assertNotIn(SECRET, start)
        self.update(p, 1)
        with p.expect_download() as download:
            p.click("#meter-csv")
        data = download.value.path().read_text(encoding="utf-8")
        self.assertNotIn(SECRET, data)
        rows = list(csv.DictReader(data.splitlines()))
        self.assertEqual(len(rows), 3)
        self.assertEqual(sum(int(row["tokens"]) for row in rows), 595500)
        self.assertEqual(sum(int(row["nonread"]) for row in rows), 205500)
        self.assertEqual(set(row["day"] for row in rows), {"2026-07-02"})
        p.click("#meter-clear")
        p.click("#meter-confirm-ok")
        p.set_input_files("#meter-file", dict(name="start.json", mimeType="application/json",
                                              buffer=start.encode()))
        p.wait_for_selector("#meter-stop:visible")
        self.assertEqual(self.stored(p), original)
        self.assertEqual(p.inner_text("#meter-total strong"), "595,500")
        for bad in ["[]", " " * 1024 * 1024 + start, start.replace("codex", "another-tool"), start.replace('"gpt-5.4"', '"=1+1"')]:
            p.evaluate("document.getElementById('meter-feedback').textContent=''")
            p.set_input_files("#meter-file", dict(name="bad.json", mimeType="application/json",
                                                  buffer=bad.encode()))
            p.wait_for_function("document.getElementById('meter-feedback').textContent.includes('未导入')")
            self.assertEqual(self.stored(p), original)
        self.assertNotIn("start.json", p.url)

    def test_memory_only_and_anonymous_views(self):
        p = self.page("""const original=Storage.prototype.setItem;
          Storage.prototype.setItem=function(k,v){
            if(k==='tk-meter-v1')throw new Error('unavailable');
            return original.call(this,k,v);
          }""")
        self.assertIsNone(self.start(p))
        self.assertIn("标签页", p.inner_text("#meter-note"))
        self.update(p, 1)
        self.assertEqual(p.inner_text("#meter-total strong"), "595,500")
        self.assertIn("标签页", p.inner_text("#meter-privacy"))
        self.anonymous = True
        other = self.page("""const original=Storage.prototype.getItem;
          Storage.prototype.getItem=function(k){
            if(k==='tk-meter-v1')window.readPrivate=true;
            return original.call(this,k);
          }""", link=False)
        self.assertTrue(other.is_hidden("#meter-toggle"))
        self.assertFalse(other.evaluate("!!window.readPrivate"))

    def test_clipboard_fallback_removes_labels_and_dates(self):
        p = self.page("""Object.defineProperty(navigator,'clipboard',{value:{
          writeText:async text=>{ if(window.failCopy) throw Error('blocked');window.copied=text }
        }});""")
        self.start(p)
        self.update(p, 1)
        p.click("#meter-copy")
        p.wait_for_function("!!window.copied")
        text = p.evaluate("window.copied")
        self.assertIn("595,500", text)
        for label in ("2026-", "12:00", "Codex", "Claude Code", "gpt-", SECRET):
            self.assertNotIn(label, text)
        p.evaluate("window.failCopy=true")
        p.click("#meter-copy")
        p.wait_for_selector("#meter-plain:visible")
        self.assertEqual(p.input_value("#meter-plain"), text)
        self.assertTrue(p.locator("#meter-plain").evaluate(
            "e=>e===document.activeElement && e.selectionEnd===e.value.length"))
        p.click("#meter-day")
        self.assertTrue(p.is_hidden("#meter-plain"))

    def test_feedback_is_deliberate_public_and_sends_no_dashboard_data(self):
        p = self.page()
        dest = "https://github.com/LingXi-fur/tokens"
        links = [dest + "/issues/new?template=" + name + ".yml"
                 for name in ("first-run", "bug", "feature")]
        links += [dest + "/issues", dest + "/security/advisories/new"]
        self.assertEqual(p.locator("#feedback-modal").count(), 0)
        self.start(p)
        before = list(self.requests)
        p.click("#meter-report")
        dialog = p.locator("#feedback-modal [role=dialog]")
        dialog.wait_for()
        self.assertIn("公开", dialog.inner_text())
        self.assertNotIn(SECRET, dialog.inner_text())
        self.assertEqual(p.eval_on_selector_all("#feedback-modal a", "xs=>xs.map(x=>x.href)"), links)
        self.assertTrue(p.eval_on_selector_all("#feedback-modal a", """xs=>xs.every(x=>
            x.target==='_blank' && x.rel==='noopener noreferrer' && x.referrerPolicy==='no-referrer')"""))
        for width in (320, 390, 1120):
            p.set_viewport_size({"width": width, "height": 660})
            self.assertTrue(dialog.evaluate("x=>x.scrollWidth<=x.clientWidth+1"))
        p.focus("#feedback-close")
        p.keyboard.press("Shift+Tab")
        self.assertEqual(p.evaluate("document.activeElement.href"), links[-1])
        p.keyboard.press("Escape")
        self.assertTrue(p.is_hidden("#feedback-modal"))
        self.assertEqual(p.evaluate("document.activeElement.id"), "meter-report")
        p.click("#meter-close")
        p.click("#mods-btn")
        p.click("#pop-feedback")
        dialog.wait_for()
        p.click("#feedback-close")
        self.assertEqual(p.evaluate("document.activeElement.id"), "mods-btn")
        # An immediate Escape must work before any scheduled focus timer.
        self.assertEqual(p.eval_on_selector("#feedback-open", """button=>{
            button.focus();
            button.click();
            const focused = document.activeElement;
            focused.dispatchEvent(new KeyboardEvent('keydown', {key:'Escape',bubbles:true,cancelable:true}));
            return [focused.id, document.activeElement.id];
        }"""), ["feedback-close", "feedback-open"])
        self.assertTrue(p.is_hidden("#feedback-modal"))
        p.locator("#lang-btn").evaluate("el=>el.click()")
        p.keyboard.press("Control+k")
        p.fill("#tk-cmdk-input", "feedback")
        p.locator(".tk-cmdk-item").filter(has_text="Send feedback").first.wait_for()
        p.keyboard.press("Enter")
        dialog.wait_for()
        self.assertIn("public", dialog.inner_text())
        p.keyboard.press("Control+k")
        self.assertEqual(p.get_attribute("#tk-cmdk-modal", "aria-hidden"), "true")
        self.assertEqual(p.locator("#tk-cmdk-modal.open").count(), 0)
        self.assertEqual(p.evaluate("document.activeElement.id"), "feedback-close")
        self.assertTrue(dialog.is_visible())
        self.assertEqual(before, self.requests)
        self.assertTrue(self.stored(p)["start"])

    def test_keyboard_command_palette_language_and_mobile_layout(self):
        p = self.page(link=False)
        self.assertTrue(p.is_hidden("#usage-meter"))
        self.assertFalse(p.locator("#meter-start").count())
        self.assertIsNone(self.stored(p))
        p.keyboard.press("Control+k")
        p.fill("#tk-cmdk-input", "本轮用量")
        p.locator(".tk-cmdk-item").filter(has_text="本轮用量").first.wait_for()
        p.keyboard.press("Enter")
        p.wait_for_selector("#usage-meter:visible")
        p.focus("#meter-start")
        p.keyboard.press("Space")
        p.wait_for_selector("#meter-stop")
        self.update(p, 1)
        p.click('#meter-groups [data-by="model"]')
        p.locator("#meter-rows summary").first.focus()
        p.keyboard.press("Enter")
        p.wait_for_selector(".um-detail")
        for width, theme in [(320, "light"), (390, "dark"), (1120, "light")]:
            p.set_viewport_size({"width": width, "height": 820})
            p.evaluate("t=>document.documentElement.dataset.theme=t", theme)
            for _ in range(2):
                p.locator("#lang-btn").evaluate("el=>el.click()")
                p.wait_for_selector(".um-entry[open] .um-detail")
                self.assertEqual(p.get_attribute('#meter-groups [data-by="model"]', "aria-pressed"), "true")
                self.assertEqual(p.evaluate("document.documentElement.scrollWidth-innerWidth"), 0)
                self.assertEqual(p.evaluate("""[...document.querySelectorAll(
                  '#usage-meter button,#usage-meter select,#usage-meter summary,#meter-toggle,#meter-total')]
                  .filter(el=>el.clientWidth>0 && el.scrollWidth>el.clientWidth+1)
                  .map(el=>[innerWidth,el.tagName,el.id,el.textContent,el.clientWidth,el.scrollWidth])"""), [])
        p.focus("#meter-close")
        p.keyboard.press("Escape")
        self.assertTrue(p.is_hidden("#usage-meter"))
        self.assertEqual(p.evaluate("document.activeElement.id"), "meter-toggle")
