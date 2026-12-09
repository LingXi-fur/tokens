"""Credit expiry tracking integration; synthetic HTML and isolated browser only."""
from tests import _hermetic  # noqa: F401
import json
import re
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from tokens_cli import dashboard_wire, report_dashboard
from tests import test_dashboard_cost as base

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

CJK = re.compile(r"[\u3400-\u9fff]")


def make_rec(day, source, model, tokens, session):
    rec = base.record(day, model, tokens, session)
    rec["source"] = source
    return rec


class CreditIntegrationContracts(unittest.TestCase):
    def test_credit_core_is_embedded_once_before_dashboard(self):
        template = report_dashboard._dashboard_template()
        self.assertEqual(1, template.count("global.CreditCore="))
        self.assertLess(template.index("global.CreditCore="), template.index("CreditCore.create("))
        for marker in ("id=cost-credit-btn", "id=credit-panel", "id=credit-body", "id=credit-modal", "id=hud-credits"):
            self.assertIn(marker, template)

    def test_payload_and_static_report_wire_exclude_credits_key(self):
        with mock.patch("tokens_cli.dashboard_payload.readers.build_session_index", return_value={}), \
             mock.patch("tokens_cli.dashboard_payload.readers.session_title", return_value=""), \
             mock.patch("tokens_cli.dashboard_payload.readers.load_session_summaries", return_value={}):
            payload = report_dashboard.build_payload(
                [make_rec("2026-12-05", "opencode", "deepseek-v4-flash", 1000000, "s-1")],
                since=None,
                until=None,
                sources=["opencode"],
                generated_at=datetime(2026, 12, 5, 12, 0),
            )
        payload_json = json.dumps(payload, ensure_ascii=False)
        self.assertNotIn("tk-credits-v1", payload_json)
        self.assertNotIn("credits", payload)

        html = report_dashboard.render_dashboard(dashboard_wire.encode_payload(payload))
        wire_match = re.search(r"^const WIRE = (.*);$", html, re.MULTILINE)
        self.assertIsNotNone(wire_match)
        wire_text = wire_match.group(1)
        self.assertNotIn("tk-credits-v1", wire_text)
        decoded = dashboard_wire.decode_payload(json.loads(wire_text))
        self.assertNotIn("tk-credits-v1", decoded)
        self.assertNotIn("credits", decoded)


@unittest.skipUnless(sync_playwright, "Playwright is required")
class DashboardCreditsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        records = [
            make_rec("2026-12-01", "opencode", "deepseek-v4-flash", 2000000, "s-oc-1"),
            make_rec("2026-12-03", "opencode", "glm-5.3", 1000000, "s-oc-2"),
            make_rec("2026-12-05", "opencode", "deepseek-v4-flash", 2000000, "s-oc-3"),
            make_rec("2026-12-05", "opencode", "deepseek-unpriced-x", 500000, "s-oc-4"),
            make_rec("2026-12-05", "claude", "claude-sonnet-5.5", 1000000, "s-cl-1"),
        ]
        with mock.patch("tokens_cli.dashboard_payload.readers.build_session_index", return_value={}), \
             mock.patch("tokens_cli.dashboard_payload.readers.session_title", return_value=""), \
             mock.patch("tokens_cli.dashboard_payload.readers.load_session_summaries", return_value={}):
            cls.payload = report_dashboard.build_payload(
                records,
                since=None,
                until=None,
                sources=["opencode", "claude"],
                generated_at=datetime(2026, 12, 5, 12, 0),
            )
        cls.payload["cost"] = {
            "schema": 1,
            "total_incomplete": False,
            "components": ["input", "output", "cache_read", "cache_write", "thoughts"],
            "models": [
                {"source": "opencode", "model": "deepseek-v4-flash", "identity": "deepseek-v4-flash", "hidden": False},
                {"source": "opencode", "model": "glm-5.3", "identity": "glm-5.3", "hidden": False},
                {"source": "opencode", "model": "deepseek-unpriced-x", "identity": "other", "hidden": False},
                {"source": "claude", "model": "claude-sonnet-5.5", "identity": "claude-sonnet-5.5", "hidden": False},
            ],
            "rows": [
                # opencode deepseek-v4-flash: $10/M custom rate -> Dec 1 ($20) + Dec 5 ($20) = $40
                ["2026-12-01", 0, [2000000, 0, 0, 0, 0], 2000000, 1, False],
                ["2026-12-05", 0, [2000000, 0, 0, 0, 0], 2000000, 1, False],
                # opencode glm-5.3: $10/M custom rate -> Dec 3 ($10)
                ["2026-12-03", 1, [1000000, 0, 0, 0, 0], 1000000, 1, False],
                # opencode deepseek-unpriced-x: 500,000 unpriced tokens on Dec 5
                ["2026-12-05", 2, [500000, 0, 0, 0, 0], 500000, 1, False],
                # claude claude-sonnet-5.5: $10/M custom rate -> Dec 5 ($10)
                ["2026-12-05", 3, [1000000, 0, 0, 0, 0], 1000000, 1, False],
            ],
        }
        cls.payload["snapshot"]["timezone"] = "UTC"
        cls.payload["calendar_day"] = "2026-12-05"
        cls.path = Path(cls._tmp.name) / "synthetic-credits.html"
        cls.path.write_text(
            report_dashboard.render_dashboard(dashboard_wire.encode_payload(cls.payload)),
            encoding="utf-8",
        )
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch(headless=True)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()
        cls._tmp.cleanup()

    def open_page(self, stored=None, lang="zh"):
        context = self.browser.new_context(viewport={"width": 1280, "height": 840}, reduced_motion="reduce")
        page = context.new_page()
        prices = {
            "v": 1,
            "currency": "USD",
            "reference": False,
            "prices": {
                json.dumps(["opencode", "deepseek-v4-flash"], separators=(",", ":")): {"rates": ["10", "10", "10", "10", "10"], "note": ""},
                json.dumps(["opencode", "glm-5.3"], separators=(",", ":")): {"rates": ["10", "10", "10", "10", "10"], "note": ""},
                json.dumps(["claude", "claude-sonnet-5.5"], separators=(",", ":")): {"rates": ["10", "10", "10", "10", "10"], "note": ""},
            },
        }
        page.add_init_script("localStorage.setItem('tk-cost-v1'," + json.dumps(json.dumps(prices)) + ");")
        if lang == "en":
            page.add_init_script("localStorage.setItem('tk-lang','en');")
        if stored is not None:
            page.add_init_script("localStorage.setItem('tk-credits-v1'," + json.dumps(stored) + ");")
        errors = []
        page.on("pageerror", lambda err: errors.append(str(err)))
        page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
        page.route("http://**/*", lambda route: route.abort())
        page.route("https://**/*", lambda route: route.abort())
        page.goto(self.path.as_uri(), wait_until="load")
        page.evaluate("() => { if (typeof setDigAll === 'function') setDigAll(true); }")
        page.locator("#section-cost").scroll_into_view_if_needed()
        page.wait_for_function("document.querySelector('#credit-body')?.textContent.length > 0")
        self.addCleanup(context.close)
        self.addCleanup(lambda: self.assertEqual([], errors))
        return page

    def test_add_edit_delete_persist_and_unpriced_notice(self):
        page = self.open_page()
        self.assertEqual(0, page.locator(".credit-row").count())

        # Open modal from button next to "设置单价"
        page.locator("#cost-credit-btn").click()
        page.wait_for_selector("#credit-modal.open")
        page.locator("#credit-name").fill("OpenCode 赠送额度")
        page.locator("#credit-sources-list input[value='opencode']").check()
        page.locator("#credit-prefixes").fill("deepseek-, glm-")
        page.locator("#credit-amount").fill("500")
        page.locator("#credit-start").fill("2026-12-01")
        page.locator("#credit-end").fill("2026-12-10")
        page.locator("#credit-save").click()

        page.wait_for_selector(".credit-row")
        row_text = page.locator(".credit-row").first.inner_text()
        self.assertIn("OpenCode 赠送额度", row_text)
        self.assertIn("$50.00", row_text)
        self.assertIn("$500.00", row_text)
        self.assertIn("到期前用不完", row_text)
        self.assertIn("预计剩 $400.00", row_text)
        self.assertIn("需要每天多用约 $80.00", row_text)
        # Unpriced usage in scope (500,000 tokens of deepseek-unpriced-x) must be annotated
        self.assertIn("未定价，未计入", row_text)

        # Reload -> still persisted
        page.reload(wait_until="load")
        page.evaluate("() => { if (typeof setDigAll === 'function') setDigAll(true); }")
        page.locator("#credit-panel").scroll_into_view_if_needed()
        page.wait_for_selector(".credit-row")
        self.assertIn("OpenCode 赠送额度", page.locator(".credit-row").first.inner_text())

        # Edit -> switch to token mode & rename
        page.locator("[data-credit-edit]").first.click()
        page.wait_for_selector("#credit-modal.open")
        page.locator("#credit-name").fill("GLM Token 包")
        page.locator("#credit-prefixes").fill("glm-")
        page.locator("#credit-unit-tokens").check()
        page.locator("#credit-amount").fill("10M")
        page.locator("#credit-save").click()

        updated_text = page.locator(".credit-row").first.inner_text()
        self.assertIn("GLM Token 包", updated_text)
        self.assertNotIn("未定价，未计入", updated_text)
        saved = page.evaluate("() => JSON.parse(localStorage.getItem('tk-credits-v1'))")
        self.assertEqual(1, saved["v"])
        self.assertEqual("tokens", saved["credits"][0]["unit"])
        self.assertEqual("10000000", saved["credits"][0]["amount"])

        # Delete via inline confirm
        page.locator("[data-credit-delete]").first.click()
        page.locator("[data-credit-confirm-delete]").first.click()
        self.assertEqual(0, page.locator(".credit-row").count())
        self.assertEqual([], page.evaluate("() => JSON.parse(localStorage.getItem('tk-credits-v1')).credits"))

    def test_brief_and_hud_alerts_and_source_visibility_independence(self):
        # Two credits:
        # 1) alert-1: expires in 5 days (Dec 10), $500 limit, $50 used -> est $400 left (80% > 10%) -> ALERTS!
        # 2) calm-1: expires in 20 days (Dec 25), $500 limit, $50 used -> > 7 days -> NO alert!
        # 3) early-1: expires in 6 days (Dec 11), $60 limit, $50 used ($10/d) -> finishes Dec 6 -> NO alert!
        stored = json.dumps({
            "v": 1,
            "credits": [
                {"id": "alert-1", "name": "OpenCode 临期额度", "sources": ["opencode"], "prefixes": [], "unit": "usd", "amount": "500.00", "startDate": "2026-12-01", "endDate": "2026-12-10"},
                {"id": "calm-1", "name": "远期额度", "sources": ["opencode"], "prefixes": [], "unit": "usd", "amount": "500.00", "startDate": "2026-12-01", "endDate": "2026-12-25"},
                {"id": "early-1", "name": "提前用完额度", "sources": ["opencode"], "prefixes": [], "unit": "usd", "amount": "60.00", "startDate": "2026-12-01", "endDate": "2026-12-11"},
            ],
        })
        page = self.open_page(stored=stored)

        # Brief "关注" section has ONLY alert-1
        brief_tips = page.locator("#brief-tips [data-credit-tip]")
        self.assertEqual(1, brief_tips.count())
        tip_text = brief_tips.first.inner_text()
        self.assertIn("关注", tip_text)
        self.assertIn("OpenCode 临期额度", tip_text)
        self.assertIn("预计剩 $400.00", tip_text)

        # HUD has ONLY alert-1
        hud_state = page.evaluate("""() => ({
          hidden: document.getElementById('hud-credits').hidden,
          rows: [...document.querySelectorAll('#hud-credits .hq-row')].map(r => ({
            id: r.dataset.creditId,
            kind: r.dataset.kind,
            warn: r.dataset.warn,
            text: r.innerText,
          })),
        })""")
        self.assertFalse(hud_state["hidden"])
        self.assertEqual(1, len(hud_state["rows"]))
        self.assertEqual("alert-1", hud_state["rows"][0]["id"])
        self.assertEqual("credit", hud_state["rows"][0]["kind"])
        self.assertEqual("true", hud_state["rows"][0]["warn"])
        self.assertIn("OpenCode 临期额度", hud_state["rows"][0]["text"])

        # Early-1 verdict says "会在 12-06 提前用完"
        early_text = page.locator('.credit-row[data-credit-id="early-1"]').inner_text()
        self.assertIn("会在 12-06 提前用完", early_text)

        # Hide opencode via Visible Tools -> credit calculation MUST NOT change, and badge shows "含全部工具"
        page.locator("#mods-btn").click()
        page.locator("#sources-list input[data-source='opencode']").evaluate("el => el.click()")
        after_hide = page.evaluate("""() => ({
          badgeHidden: document.querySelector('#credit-panel [data-all-tools-badge]').hidden,
          badgeText: document.querySelector('#credit-panel [data-all-tools-badge]').textContent,
          rowText: document.querySelector('.credit-row[data-credit-id="alert-1"]').innerText,
          hudCount: document.querySelectorAll('#hud-credits .hq-row').length,
        })""")
        self.assertFalse(after_hide["badgeHidden"])
        self.assertEqual("含全部工具", after_hide["badgeText"])
        self.assertIn("$50.00", after_hide["rowText"])
        self.assertIn("预计剩 $400.00", after_hide["rowText"])
        self.assertEqual(1, after_hide["hudCount"])

        # Corrupt storage is ignored without overwriting
        corrupt_page = self.open_page(stored="{corrupt-json")
        self.assertEqual("{corrupt-json", corrupt_page.evaluate("() => localStorage.getItem('tk-credits-v1')"))
        self.assertEqual(0, corrupt_page.locator(".credit-row").count())
        self.assertIn("损坏", corrupt_page.locator("#credit-storage").inner_text())

    def test_static_report_and_share_cards_exclude_credits_and_english_ui_has_no_cjk(self):
        secret_name = "SecretCredit500XYZ"
        stored = json.dumps({
            "v": 1,
            "credits": [
                {"id": "en-alert", "name": secret_name, "sources": ["opencode"], "prefixes": ["deepseek-"], "unit": "usd", "amount": "500.00", "startDate": "2026-12-01", "endDate": "2026-12-10"},
            ],
        })
        page = self.open_page(stored=stored, lang="en")

        # Static HTML WIRE / DATA must not contain tk-credits-v1 or user credit names
        raw_html = self.path.read_text(encoding="utf-8")
        wire_match = re.search(r"^const WIRE = (.*);$", raw_html, re.MULTILINE)
        self.assertIsNotNone(wire_match)
        self.assertNotIn("tk-credits-v1", wire_match.group(1))
        self.assertNotIn(secret_name, raw_html)
        self.assertNotIn("tk-credits-v1", page.evaluate("() => Object.keys(DATA)"))

        # Share card (Passport) must not leak credits or tk-credits-v1
        page.locator("#passport-btn").click()
        page.wait_for_selector("#share-modal.open")
        share_html = page.evaluate("() => document.getElementById('share-content').innerHTML")
        self.assertNotIn("tk-credits-v1", share_html)
        self.assertNotIn(secret_name, share_html)
        page.locator("#share-close").click()

        # Hide opencode so the All tools badge also shows in English
        page.locator("#mods-btn").click()
        page.locator("#sources-list input[data-source='opencode']").evaluate("el => el.click()")
        page.locator("#mods-btn").click()

        # Verify English UI across panel, button, brief tip, HUD, and modal — ZERO CJK!
        en_panel = page.locator("#credit-panel").inner_text()
        en_btn = page.locator("#cost-credit-btn").inner_text()
        en_brief = page.locator("#brief-tips [data-credit-tip]").first.inner_text()
        en_hud = page.locator("#hud-credits").inner_text()

        self.assertEqual("Manage credits", en_btn)
        self.assertIn("Credit expiry tracking", en_panel)
        self.assertIn("All tools", en_panel)
        self.assertIn("Won't finish before expiry", en_panel)
        self.assertIn("unpriced tokens excluded", en_panel)
        self.assertIn("watch", en_brief)
        self.assertIn(secret_name, en_brief)
        self.assertIn(secret_name, en_hud)

        page.locator("#cost-credit-btn").click()
        page.wait_for_selector("#credit-modal.open")
        en_modal = page.locator("#credit-modal").inner_text()
        self.assertIn("Add credit", en_modal)
        page.locator("#credit-cancel").click()

        for chunk in (en_btn, en_panel, en_brief, en_hud, en_modal):
            self.assertIsNone(CJK.search(chunk), f"Unexpected CJK in English UI: {chunk!r}")


if __name__ == "__main__":
    unittest.main()
