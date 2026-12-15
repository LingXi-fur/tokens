"""Subscription value calculator integration; synthetic HTML and isolated browser only."""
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


class SubscriptionIntegrationContracts(unittest.TestCase):
    def test_subscription_core_is_embedded_once_before_dashboard(self):
        template = report_dashboard._dashboard_template()
        self.assertEqual(1, template.count("global.SubscriptionCore="))
        self.assertLess(template.index("global.SubscriptionCore="), template.index("SubscriptionCore.create("))
        self.assertIn("tk-subscriptions-v1", template)
        self.assertIn("按官方 API 参考价折算，只用来判断订阅值不值，不是实际扣费，也不代表订阅的用量上限。", template)

    def test_payload_and_static_report_wire_exclude_subscriptions_key(self):
        with mock.patch("tokens_cli.dashboard_payload.readers.build_session_index", return_value={}), \
             mock.patch("tokens_cli.dashboard_payload.readers.session_title", return_value=""), \
             mock.patch("tokens_cli.dashboard_payload.readers.load_session_summaries", return_value={}):
            payload = report_dashboard.build_payload(
                [make_rec("2026-12-19", "claude", "claude-opus-5.5", 1000000, "s-1")],
                since=None,
                until=None,
                sources=["claude"],
                generated_at=datetime(2026, 12, 19, 12, 0),
            )
        payload_json = json.dumps(payload, ensure_ascii=False)
        self.assertNotIn("tk-subscriptions-v1", payload_json)
        self.assertNotIn("subscriptions", payload)

        html = report_dashboard.render_dashboard(dashboard_wire.encode_payload(payload))
        wire_match = re.search(r"^const WIRE = (.*);$", html, re.MULTILINE)
        self.assertIsNotNone(wire_match)
        wire_text = wire_match.group(1)
        self.assertNotIn("tk-subscriptions-v1", wire_text)
        decoded = dashboard_wire.decode_payload(json.loads(wire_text))
        self.assertNotIn("tk-subscriptions-v1", decoded)
        self.assertNotIn("subscriptions", decoded)


@unittest.skipUnless(sync_playwright, "Playwright is required")
class DashboardSubscriptionsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        records = [
            make_rec("2026-12-01", "claude", "claude-opus-5.5", 80000000, "s-cl-1"),
            make_rec("2026-12-10", "claude", "claude-opus-5.5", 80000000, "s-cl-2"),
            make_rec("2026-12-15", "claude", "claude-mystery-x", 500000, "s-cl-3"),
            make_rec("2026-12-19", "opencode", "glm-5.3", 5000000, "s-oc-1"),
        ]
        with mock.patch("tokens_cli.dashboard_payload.readers.build_session_index", return_value={}), \
             mock.patch("tokens_cli.dashboard_payload.readers.session_title", return_value=""), \
             mock.patch("tokens_cli.dashboard_payload.readers.load_session_summaries", return_value={}):
            cls.payload = report_dashboard.build_payload(
                records,
                since=None,
                until=None,
                sources=["claude", "opencode"],
                generated_at=datetime(2026, 12, 19, 12, 0),
            )
        # Official reference prices:
        # claude-opus-5.5 input = $4/M -> 160M input = $640.00
        # claude-mystery-x -> unpriced (500,000 tokens)
        # glm-5.3 input = $1.40/M -> 5M input = $7.00
        cls.payload["cost"] = {
            "schema": 1,
            "total_incomplete": False,
            "components": ["input", "output", "cache_read", "cache_write", "thoughts"],
            "models": [
                {"source": "claude", "model": "claude-opus-5.5", "identity": "claude-opus-5.5", "hidden": False},
                {"source": "claude", "model": "claude-mystery-x", "identity": "other", "hidden": False},
                {"source": "opencode", "model": "glm-5.3", "identity": "glm-5.3", "hidden": False},
            ],
            "rows": [
                ["2026-12-01", 0, [80000000, 0, 0, 0, 0], 80000000, 10, False],
                ["2026-12-10", 0, [80000000, 0, 0, 0, 0], 80000000, 10, False],
                ["2026-12-15", 1, [500000, 0, 0, 0, 0], 500000, 2, False],
                ["2026-12-19", 2, [5000000, 0, 0, 0, 0], 5000000, 5, False],
            ],
        }
        cls.payload["snapshot"]["timezone"] = "UTC"
        cls.payload["calendar_day"] = "2026-12-19"
        cls.path = Path(cls._tmp.name) / "synthetic-subscriptions.html"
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

    def open_page(self, stored=None, lang="zh", theme="dark"):
        context = self.browser.new_context(viewport={"width": 1280, "height": 840}, reduced_motion="reduce")
        page = context.new_page()
        page.add_init_script("localStorage.setItem('tk-theme'," + json.dumps(theme) + ");")
        if lang == "en":
            page.add_init_script("localStorage.setItem('tk-lang','en');")
        if stored is not None:
            page.add_init_script("localStorage.setItem('tk-subscriptions-v1'," + json.dumps(stored) + ");")
        errors = []
        page.on("pageerror", lambda err: errors.append(str(err)))
        page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
        page.route("http://**/*", lambda route: route.abort())
        page.route("https://**/*", lambda route: route.abort())
        page.goto(self.path.as_uri(), wait_until="load")
        page.evaluate("() => { if (typeof setDigAll === 'function') setDigAll(true); }")
        page.locator("#section-cost").scroll_into_view_if_needed()
        page.wait_for_selector("#sub-panel")
        self.addCleanup(context.close)
        self.addCleanup(lambda: self.assertEqual([], errors))
        return page

    def test_empty_state_shows_only_add_button_and_crud_via_settings_panel(self):
        page = self.open_page()
        # No subscriptions: ONLY the "添加订阅" text button is visible in #sub-panel
        self.assertEqual(0, page.locator(".sub-row").count())
        self.assertEqual(0, page.locator("#sub-title").count())
        self.assertEqual(0, page.locator("#sub-panel .sub-note").count())
        self.assertEqual("添加订阅", page.locator("#sub-panel").inner_text().strip())

        # Open subscription settings from the existing settings popover (#mods-pop)
        page.locator("#mods-btn").click()
        page.wait_for_selector("#mods-pop.open")
        page.locator("#subs-pop-manage").click()
        page.wait_for_selector("#sub-modal.open")

        # Add Claude Max ($200/mo, billing day 1, claude source)
        page.locator("#sub-name").fill("Claude Max")
        page.locator("#sub-fee").fill("200")
        page.locator("#sub-billing-day").fill("1")
        page.locator("#sub-sources-list input[value='claude']").check()
        page.locator("#sub-start").fill("2026-12-01")
        page.locator("#sub-save").click()

        page.wait_for_selector(".sub-row")
        row_text = page.locator(".sub-row").first.inner_text()
        self.assertIn("Claude Max", row_text)
        self.assertIn("$200/月", row_text)
        self.assertIn("本期按 API 价约 $640.00", row_text)
        self.assertIn("3.2×", row_text)
        self.assertIn("日均 $33.68", row_text)
        self.assertIn("预计 5.2×", row_text)
        self.assertIn("还剩 12 天", row_text)
        self.assertIn("待定价 token 未计入", row_text)
        self.assertIn(
            "按官方 API 参考价折算，只用来判断订阅值不值，不是实际扣费，也不代表订阅的用量上限。",
            page.locator("#sub-panel .sub-note").inner_text(),
        )

        # Reload -> still persisted
        page.reload(wait_until="load")
        page.evaluate("() => { if (typeof setDigAll === 'function') setDigAll(true); }")
        page.locator("#sub-panel").scroll_into_view_if_needed()
        page.wait_for_selector(".sub-row")
        self.assertIn("Claude Max", page.locator(".sub-row").first.inner_text())

        # Edit via Manage button -> switch to OpenCode ($20/mo, $7 equivalent -> 0.4× 未回本 in secondary color, NOT red!)
        page.locator("#sub-manage-btn").click()
        page.wait_for_selector("#sub-modal.open")
        page.locator("[data-sub-edit]").first.click()
        page.locator("#sub-name").fill("OpenCode 套餐")
        page.locator("#sub-fee").fill("20")
        page.locator("#sub-sources-list input[value='claude']").uncheck()
        page.locator("#sub-sources-list input[value='opencode']").check()
        page.locator("#sub-prefixes").fill("glm-")
        page.locator("#sub-save").click()

        updated_text = page.locator(".sub-row").first.inner_text()
        self.assertIn("OpenCode 套餐", updated_text)
        self.assertIn("$20/月", updated_text)
        self.assertIn("$7.00", updated_text)
        self.assertIn("未回本", updated_text)
        self.assertNotIn("待定价", updated_text)

        # Verify unpaid color is secondary (#98989D -> rgb(152, 152, 157)), NOT red
        unpaid_color = page.eval_on_selector(".sub-mult.is-unpaid", "el => getComputedStyle(el).color")
        self.assertEqual("rgb(152, 152, 157)", unpaid_color)

        # Delete via inline confirm -> returns to empty state (only "添加订阅" button)
        page.locator("#sub-manage-btn").click()
        page.wait_for_selector("#sub-modal.open")
        page.locator("[data-sub-delete]").first.click()
        page.locator("[data-sub-confirm-delete]").first.click()
        page.locator("#sub-cancel").click()
        self.assertEqual(0, page.locator(".sub-row").count())
        self.assertEqual("添加订阅", page.locator("#sub-panel").inner_text().strip())
        self.assertEqual([], page.evaluate("() => JSON.parse(localStorage.getItem('tk-subscriptions-v1')).subscriptions"))

    def test_cap_of_20_and_corrupt_storage_and_privacy_and_english_zero_cjk(self):
        # 20 stored subscriptions -> trying to add 21st is blocked
        twenty = {
            "v": 1,
            "subscriptions": [
                {
                    "id": f"sub-{i}",
                    "name": f"Plan {i}",
                    "monthlyFee": "20.00",
                    "billingDay": 1,
                    "sources": ["claude"],
                    "prefixes": [],
                    "startDate": "2026-12-01",
                    "endDate": "",
                }
                for i in range(20)
            ],
        }
        page = self.open_page(stored=json.dumps(twenty))
        self.assertEqual(20, page.locator(".sub-row").count())
        page.locator("#sub-manage-btn").click()
        page.wait_for_selector("#sub-modal.open")
        page.locator("#sub-name").fill("Plan 21")
        page.locator("#sub-fee").fill("20")
        page.locator("#sub-billing-day").fill("1")
        page.locator("#sub-sources-list input[value='claude']").check()
        page.locator("#sub-start").fill("2026-12-01")
        page.locator("#sub-save").click()
        self.assertIn("20", page.locator("#sub-editor-status").inner_text())
        self.assertEqual(20, len(page.evaluate("() => JSON.parse(localStorage.getItem('tk-subscriptions-v1')).subscriptions")))

        # Corrupt storage is ignored without overwriting
        corrupt_page = self.open_page(stored="{corrupt-json")
        self.assertEqual("{corrupt-json", corrupt_page.evaluate("() => localStorage.getItem('tk-subscriptions-v1')"))
        self.assertEqual(0, corrupt_page.locator(".sub-row").count())
        self.assertIn("损坏", corrupt_page.locator("#sub-storage").inner_text())

        # English UI: zero CJK in empty state, populated state, settings popover, and modal
        en_empty = self.open_page(lang="en")
        self.assertEqual("Add subscription", en_empty.locator("#sub-panel").inner_text().strip())

        secret_name = "SecretSub999XYZ"
        stored = json.dumps({
            "v": 1,
            "subscriptions": [
                {
                    "id": "en-paid",
                    "name": secret_name,
                    "monthlyFee": "200.00",
                    "billingDay": 1,
                    "sources": ["claude"],
                    "prefixes": [],
                    "startDate": "2026-12-01",
                    "endDate": "",
                },
                {
                    "id": "en-unpaid",
                    "name": "OpenCode Plan",
                    "monthlyFee": "20.00",
                    "billingDay": 1,
                    "sources": ["opencode"],
                    "prefixes": ["glm-"],
                    "startDate": "2026-12-01",
                    "endDate": "",
                },
            ],
        })
        en_page = self.open_page(stored=stored, lang="en")
        raw_html = self.path.read_text(encoding="utf-8")
        self.assertNotIn(secret_name, raw_html)
        self.assertNotIn("tk-subscriptions-v1", en_page.evaluate("() => Object.keys(DATA)"))

        # Passport share card must not leak subscription data
        en_page.locator("#passport-btn").click()
        en_page.wait_for_selector("#share-modal.open")
        share_html = en_page.evaluate("() => document.getElementById('share-content').innerHTML")
        self.assertNotIn("tk-subscriptions-v1", share_html)
        self.assertNotIn(secret_name, share_html)
        en_page.locator("#share-close").click()

        en_panel = en_page.locator("#sub-panel").inner_text()
        self.assertIn("Subscription value", en_panel)
        self.assertIn("3.2×", en_panel)
        self.assertIn("not paid back", en_panel)
        self.assertIn("unpriced tokens excluded", en_panel)
        self.assertIn("official API reference rates", en_panel)

        en_page.locator("#mods-btn").click()
        en_page.wait_for_selector("#mods-pop.open")
        en_pop = en_page.locator("#subs-pop-section").inner_text()
        self.assertIn("Subscriptions", en_pop)
        en_page.locator("#subs-pop-manage").click()
        en_page.wait_for_selector("#sub-modal.open")
        en_modal = en_page.locator("#sub-modal").inner_text()
        self.assertIn("Subscription settings", en_modal)
        en_page.locator("#sub-cancel").click()

        for chunk in (en_panel, en_pop, en_modal):
            self.assertIsNone(CJK.search(chunk), f"Unexpected CJK in English UI: {chunk!r}")


if __name__ == "__main__":
    unittest.main()
