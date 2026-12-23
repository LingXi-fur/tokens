"""Pure CostCore and Playwright UI tests for the dynamic public price catalog (#131)."""
from tests import _hermetic  # noqa: F401
from tests import _node

from datetime import date, datetime, time, timedelta, timezone
import json
from pathlib import Path
import shutil
import tempfile
import unittest

from tokens_cli import dashboard_wire, report_dashboard

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None


ROOT = Path(__file__).resolve().parents[1]
COST_CORE_JS = ROOT / "src" / "tokens_cli" / "dashboard_assets" / "cost_core.js"
HAVE_NODE = shutil.which("node") is not None


def _run_cost_core(js_expr: str) -> dict:
    script = f"""
const fs = require('fs');
const vm = require('vm');
const code = fs.readFileSync({json.dumps(str(COST_CORE_JS))}, 'utf8');
const sandbox = {{ globalThis: null }};
sandbox.globalThis = sandbox;
vm.runInNewContext(code, sandbox, {{ filename: 'cost_core.js' }});
const CostCore = sandbox.CostCore;
const result = (() => {{
{js_expr}
}})();
process.stdout.write(JSON.stringify(result, (_, v) => typeof v === 'bigint' ? v.toString() : v));
"""
    # Node writes UTF-8 JSON, regardless of the Windows ANSI code page.
    proc = _node.run_node(script, capture_output=True, encoding="utf-8")
    if proc.returncode != 0:
        raise AssertionError(f"node failed: {proc.stderr or proc.stdout}")
    return json.loads(proc.stdout)


@unittest.skipUnless(HAVE_NODE, "node is required for CostCore unit tests")
class PricingCorePureTests(unittest.TestCase):
    def test_priority_manual_over_official_over_catalog(self):
        out = _run_cost_core(
            """
const cfg = CostCore.defaultConfig();
const catalog = {
  updated_at: '2026-12-22T08:00:00Z',
  prices: {
    'claude-opus-5.5': { vendor: 'anthropic', rates: ['99','99','99','99',''], catalog: 'litellm', catalog_label: 'LiteLLM', date: '2026-12-22' },
    'mystery-model-z': { vendor: 'other', rates: ['3','15','0.30','3.75',''], catalog: 'litellm', catalog_label: 'LiteLLM', date: '2026-12-22', tier: 'Catalog rate (LiteLLM)' },
  },
};
const officialModel = { source: 'claude', model: 'claude-opus-5.5', identity: 'claude-opus-5.5', hidden: false };
const catModel = { source: 'claude', model: 'mystery-model-z', identity: 'mystery-model-z', hidden: false };
const manualCfg = {
  v: 1, currency: 'USD', reference: true,
  prices: { [CostCore.modelKey(catModel)]: { rates: ['1','2','0.1','0.2',''], note: 'negotiated' } },
};
return {
  officialBeatsCatalog: CostCore.effectivePrice(officialModel, cfg, catalog),
  catalogUsedWhenOfficialMissing: CostCore.effectivePrice(catModel, cfg, catalog),
  manualBeatsCatalog: CostCore.effectivePrice(catModel, manualCfg, catalog),
  manualBeatsOfficial: CostCore.effectivePrice(officialModel, {
    v: 1, currency: 'USD', reference: true,
    prices: { [CostCore.modelKey(officialModel)]: { rates: ['10','20','1','2',''], note: 'custom' } },
  }, catalog),
};
"""
        )
        self.assertEqual(out["officialBeatsCatalog"]["entry"]["rates"][0], "4")
        self.assertIsNone(out["officialBeatsCatalog"]["reference"].get("fromCatalog"))

        self.assertEqual(out["catalogUsedWhenOfficialMissing"]["entry"]["rates"][0], "3")
        self.assertTrue(out["catalogUsedWhenOfficialMissing"]["reference"]["fromCatalog"])
        self.assertEqual(out["catalogUsedWhenOfficialMissing"]["reference"]["catalog_label"], "LiteLLM")

        self.assertEqual(out["manualBeatsCatalog"]["entry"]["rates"][0], "1")
        self.assertIsNone(out["manualBeatsCatalog"]["reference"])

        self.assertEqual(out["manualBeatsOfficial"]["entry"]["rates"][0], "10")
        self.assertIsNone(out["manualBeatsOfficial"]["reference"])

    def test_invalid_catalog_rates_rejected(self):
        out = _run_cost_core(
            """
const cfg = CostCore.defaultConfig();
const m = (name) => ({ source: 'claude', model: name, identity: name, hidden: false });
const catalog = {
  updated_at: '2026-12-22T08:00:00Z',
  prices: {
    'bad-neg': { rates: ['-1','2','0','0',''], catalog_label: 'Bad' },
    'bad-nan': { rates: ['NaN','2','0','0',''], catalog_label: 'Bad' },
    'bad-len': { rates: ['1','2'], catalog_label: 'Bad' },
    'bad-dec': { rates: ['1.1234567','2','0','0',''], catalog_label: 'Bad' },
    'bad-empty': { rates: ['','','','',''], catalog_label: 'Bad' },
    'good': { rates: ['2','8','0.2','2.5',''], catalog_label: 'LiteLLM' },
  },
};
return {
  neg: CostCore.effectivePrice(m('bad-neg'), cfg, catalog),
  nan: CostCore.effectivePrice(m('bad-nan'), cfg, catalog),
  len: CostCore.effectivePrice(m('bad-len'), cfg, catalog),
  dec: CostCore.effectivePrice(m('bad-dec'), cfg, catalog),
  empty: CostCore.effectivePrice(m('bad-empty'), cfg, catalog),
  good: CostCore.effectivePrice(m('good'), cfg, catalog),
};
"""
        )
        for bad_key in ("neg", "nan", "len", "dec", "empty"):
            self.assertIsNone(out[bad_key]["entry"], bad_key)
        self.assertEqual(out["good"]["entry"]["rates"][0], "2")

    def test_cny_and_reference_off_ignore_usd_catalog(self):
        out = _run_cost_core(
            """
const m = { source: 'claude', model: 'cat-only', identity: 'cat-only', hidden: false };
const catalog = {
  updated_at: '2026-12-22T08:00:00Z',
  prices: { 'cat-only': { rates: ['2','10','0.2','2.5',''], catalog_label: 'LiteLLM' } },
};
return {
  cny: CostCore.effectivePrice(m, { v: 1, currency: 'CNY', reference: true, prices: {} }, catalog),
  refOff: CostCore.effectivePrice(m, { v: 1, currency: 'USD', reference: false, prices: {} }, catalog),
  usdOn: CostCore.effectivePrice(m, { v: 1, currency: 'USD', reference: true, prices: {} }, catalog),
};
"""
        )
        self.assertIsNone(out["cny"]["entry"])
        self.assertIsNone(out["refOff"]["entry"])
        self.assertEqual(out["usdOn"]["entry"]["rates"][0], "2")

    def test_compute_tracks_catalog_count(self):
        out = _run_cost_core(
            """
const cost = {
  schema: 1,
  components: ['input','output','cache_read','cache_write','thoughts'],
  models: [
    { source: 'claude', model: 'claude-opus-5.5', identity: 'claude-opus-5.5', hidden: false },
    { source: 'opencode', model: 'cat-model-x', identity: 'cat-model-x', hidden: false },
  ],
  rows: [
    ['2026-12-22', 0, [100000, 10000, 0, 0, 0], 110000, 1, false],
    ['2026-12-22', 1, [1000000, 0, 0, 0, 0], 1000000, 1, false],
  ],
};
const catalog = {
  updated_at: '2026-12-22T08:00:00Z',
  prices: { 'cat-model-x': { rates: ['2','8','0.2','',''], catalog: 'litellm', catalog_label: 'LiteLLM' } },
};
const view = CostCore.compute(cost, {
  days: new Set(['2026-12-22']),
  models: new Set(['claude-opus-5.5', 'cat-model-x']),
  config: CostCore.defaultConfig(),
  catalog,
});
return {
  subtotal: view.subtotal,
  pricedCount: view.pricedCount,
  pendingCount: view.pendingCount,
  referenceCount: view.referenceCount,
  catalogCount: view.entries.filter(e => e.reference && e.reference.fromCatalog === true).length,
};
"""
        )
        # claude-opus-5.5: (100k*4 + 10k*20) = 600,000 * 1e6 = 600,000,000,000 ($0.60)
        # cat-model-x: 1M*2 = 2,000,000,000,000 ($2.00)
        self.assertEqual(out["subtotal"], "2600000000000")
        self.assertEqual(out["pricedCount"], 2)
        self.assertEqual(out["pendingCount"], 0)
        self.assertEqual(out["referenceCount"], 2)
        self.assertEqual(out["catalogCount"], 1)

    def test_suggest_reference_normalization_and_no_false_positives(self):
        out = _run_cost_core(
            """
const catalog = {
  updated_at: '2026-12-22T08:00:00Z',
  prices: {
    'acme-coder-2': { rates: ['1.5','6','0.15','',''], catalog_label: 'OpenRouter' },
  },
};
return {
  prefixedDate: CostCore.suggestReference('anthropic/claude-sonnet-5.5-20261101', catalog),
  isoDatePreview: CostCore.suggestReference('openai/gpt-6.1-sol-2026-11-01-preview', catalog),
  thinkingSuffix: CostCore.suggestReference('gemini-4-neon-thinking', catalog),
  catalogFallback: CostCore.suggestReference('openrouter/acme-coder-2-latest', catalog),
  alreadyExact: CostCore.suggestReference('claude-sonnet-5.5', catalog),
  alreadyCatalog: CostCore.suggestReference('acme-coder-2', catalog),
  unknown: CostCore.suggestReference('totally-unheard-model-999', catalog),
};
"""
        )
        self.assertEqual(out["prefixedDate"]["target"], "claude-sonnet-5.5")
        self.assertEqual(out["prefixedDate"]["source"], "official")
        self.assertEqual(out["isoDatePreview"]["target"], "gpt-6.1-sol")
        self.assertEqual(out["thinkingSuffix"]["target"], "gemini-4-neon")
        self.assertEqual(out["catalogFallback"]["target"], "acme-coder-2")
        self.assertEqual(out["catalogFallback"]["source"], "catalog")
        self.assertEqual(out["catalogFallback"]["label"], "OpenRouter")
        self.assertIsNone(out["alreadyExact"])
        self.assertIsNone(out["alreadyCatalog"])
        self.assertIsNone(out["unknown"])

    def test_pricing_state_text_and_snapshot_timeout(self):
        dash_js = ROOT / "src" / "tokens_cli" / "dashboard_assets" / "dashboard.js"
        source = dash_js.read_text(encoding="utf-8")
        # Raised snapshot refresh timeout avoids spurious snapshot_failed on large real datasets.
        self.assertIn("setTimeout(()=>active.abort(),20000)", source)
        start = source.index("function pricingRemainingUnpricedCount(){")
        end = source.index("function pricingCatalogBadgeHtml(")
        snippet = source[start:end]
        js_expr = f"""
const fs = require('fs');
const vm = require('vm');
let lang = 'zh';
let pendingCount = 3;
const sandbox = {{
  costT: (zh, en) => (lang === 'zh' ? zh : en),
  costPrices: {{}},
  DATA: {{ cost: {{}} }},
  costView: () => ({{ pendingCount }}),
  pricingPendingSnapshot: null,
  pricingRefreshState: {{ kind: 'idle', matchedCount: null, errorCode: null, errorDetail: null }},
}};
vm.runInNewContext({json.dumps(snippet)}, sandbox, {{ filename: 'pricing_state.js' }});
const check = (l, st, rem) => {{
  lang = l;
  pendingCount = rem;
  Object.assign(sandbox.pricingRefreshState, st);
  return sandbox.pricingFormatStateText();
}};
const out = {{
  zhZeroPending: check('zh', {{ kind: 'ok', matchedCount: 0, errorCode: null, errorDetail: null }}, 3),
  enZeroPending: check('en', {{ kind: 'ok', matchedCount: 0, errorCode: null, errorDetail: null }}, 3),
  zhZeroAllPriced: check('zh', {{ kind: 'ok', matchedCount: 0, errorCode: null, errorDetail: null }}, 0),
  enZeroAllPriced: check('en', {{ kind: 'ok', matchedCount: 0, errorCode: null, errorDetail: null }}, 0),
  zhMatchedPending: check('zh', {{ kind: 'ok', matchedCount: 1, errorCode: null, errorDetail: null }}, 3),
  enMatchedPending: check('en', {{ kind: 'ok', matchedCount: 1, errorCode: null, errorDetail: null }}, 3),
  zhMatchedDone: check('zh', {{ kind: 'ok', matchedCount: 1, errorCode: null, errorDetail: null }}, 0),
  enMatchedDone: check('en', {{ kind: 'ok', matchedCount: 1, errorCode: null, errorDetail: null }}, 0),
  zhTimeout: check('zh', {{ kind: 'error', matchedCount: null, errorCode: 'fetch_failed', errorDetail: 'timeout' }}, 3),
  enTimeout: check('en', {{ kind: 'error', matchedCount: null, errorCode: 'fetch_failed', errorDetail: 'timeout' }}, 3),
  zhGenericErr: check('zh', {{ kind: 'error', matchedCount: null, errorCode: 'fetch_failed', errorDetail: null }}, 3),
}};
process.stdout.write(JSON.stringify(out));
"""
        proc = _node.run_node(js_expr, capture_output=True, encoding="utf-8")
        self.assertEqual(0, proc.returncode, proc.stderr or proc.stdout)
        out = json.loads(proc.stdout)
        self.assertIn("公开价目表已更新", out["zhZeroPending"])
        self.assertIn("设置单价", out["zhZeroPending"])
        self.assertIn("Set Prices", out["enZeroPending"])
        self.assertIn("均已有单价", out["zhZeroAllPriced"])
        self.assertIn("all current models are priced", out["enZeroAllPriced"])
        self.assertIn("命中 1 个模型", out["zhMatchedPending"])
        self.assertIn("仍有 3 个模型未收录公开价", out["zhMatchedPending"])
        self.assertIn("1 matched", out["enMatchedPending"])
        self.assertIn("3 still not in public catalog", out["enMatchedPending"])
        self.assertNotIn("仍有", out["zhMatchedDone"])
        self.assertNotIn("still not in public catalog", out["enMatchedDone"])
        self.assertIn("超时", out["zhTimeout"])
        self.assertIn("拉取失败", out["zhTimeout"])
        self.assertIn("timeout", out["enTimeout"])
        self.assertNotIn("超时", out["zhGenericErr"])


def _build_records():
    today = date(2026, 12, 22)
    tz = timezone.utc
    records = []
    specs = [
        ("claude", "claude-opus-5.5", 100_000, 20_000, 0, 0, 0),
        ("opencode", "cat-model-alpha", 1_000_000, 100_000, 0, 0, 0),
        ("claude", "anthropic/claude-sonnet-5.5-20261101", 200_000, 50_000, 0, 0, 0),
    ]
    for idx, (src, mdl, inp, out, cr, cw, th) in enumerate(specs):
        ts = datetime.combine(today, time(10 + idx, 0), tzinfo=tz)
        records.append({
            "source": src,
            "ts": ts.isoformat(),
            "date": today.isoformat(),
            "model": mdl,
            "input": inp,
            "output": out,
            "cache_read": cr,
            "cache_write": cw,
            "thoughts": th,
            "total": inp + out + cr + cw + th,
            "billing": {
                "v": 1,
                "present": {"input": True, "output": True, "cache_read": True, "cache_write": True, "thoughts": False},
                "raw": {"input": inp, "output": out, "cache_read": cr, "cache_write": cw, "thoughts": th},
                "parts": [inp, out, cr, cw, th],
                "uncertain": False,
                "reasons": [],
            },
            "session": f"sess-{idx}",
            "cwd": "/synthetic/proj",
        })
    return records, today, tz


def _build_dashboard_html(*, live=False, catalog=None, language="en"):
    records, today, tz = _build_records()
    payload = report_dashboard.build_payload(
        records,
        since=(today - timedelta(days=6)).isoformat(),
        until=today.isoformat(),
        sources=["claude", "opencode"],
        generated_at=datetime.combine(today, time(12, 0), tzinfo=tz),
        session_titles={},
        include_quota=False,
    )
    wire = dashboard_wire.encode_payload(payload)
    live_cfg = {
        "enabled": True,
        "interval": 300,
        "poll_interval": 300,
        "has_snapshot": True,
        "refreshing": False,
        "error": None,
        "checked_at": "2026-12-22T12:00:00Z",
        "revision": 1,
        "etag": '"rev-1"',
    } if live else None
    html = report_dashboard.render_dashboard(wire, live=live_cfg, language=language)
    if catalog is not None:
        marker = "let DATA = decodeWire(WIRE);"
        if marker not in html:
            marker = "let DATA=decodeWire(WIRE);"
        if marker not in html:
            marker = "const DATA = decodeWire(WIRE);"
        if marker not in html:
            marker = "const DATA=decodeWire(WIRE);"
        if marker not in html:
            raise AssertionError("Could not locate DATA initialization marker in rendered HTML")
        html = html.replace(
            marker,
            marker + f"DATA.pricing_catalog={json.dumps(catalog)};",
            1,
        )
    return html, wire, payload["snapshot"]["id"]


def _make_catalog(include_alpha=True):
    prices = {}
    if include_alpha:
        prices["cat-model-alpha"] = {
            "vendor": "other",
            "rates": ["2", "10", "0.2", "2.5", ""],
            "catalog": "litellm",
            "catalog_label": "LiteLLM",
            "date": "2026-12-22",
            "tier": "Catalog rate (LiteLLM)",
        }
    return {"updated_at": "2026-12-22T12:00:00Z", "prices": prices}


@unittest.skipUnless(sync_playwright is not None, "playwright is required for browser UI tests")
class PricingUiBrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._pw = sync_playwright().start()
        cls._browser = cls._pw.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        try:
            cls._browser.close()
        finally:
            cls._pw.stop()

    def test_offline_snapshot_badge_zero_requests_and_suggest(self):
        html, _wire, _snap_id = _build_dashboard_html(live=False, catalog=_make_catalog(True), language="en")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "dashboard.html"
            path.write_text(html, encoding="utf-8")
            ctx = self._browser.new_context(viewport={"width": 1280, "height": 900})
            page = ctx.new_page()
            requests = []
            page.on("request", lambda req: requests.append(req.url) if req.url.startswith("http") else None)
            try:
                page.goto(path.as_uri(), wait_until="domcontentloaded")
                page.wait_for_selector("#bento-hero-value")

                # Offline hint visible, zero fetch button, zero HTTP requests
                action_text = page.locator("#bento-pricing-action").inner_text()
                self.assertIn("Offline snapshot", action_text)
                self.assertEqual(page.locator("#bento-pricing-fetch-btn").count(), 0)
                self.assertEqual(requests, [])

                # Open cost editor and verify catalog badge + similar suggestion button
                page.evaluate("openCostEditor()")
                page.wait_for_selector("#cost-modal[aria-hidden='false']")
                modal_text = page.locator("#cost-modal").inner_text()
                self.assertIn("Catalog · LiteLLM", modal_text)
                suggest_btn = page.locator("button[data-cost-suggest-target='claude-sonnet-5.5']")
                self.assertEqual(suggest_btn.count(), 1)
                suggest_btn.click()

                # Verify draft input populated WITHOUT auto-saving
                filled = page.evaluate(
                    """() => {
                      const el = document.querySelector("input[data-cost-part='0'][data-cost-key*='claude-sonnet-5.5-20261101']");
                      return { value: el ? el.value : null, saved: localStorage.getItem('tk-cost-v1') };
                    }"""
                )
                self.assertEqual(filled["value"], "2")
                self.assertIsNone(filled["saved"])
            finally:
                ctx.close()

    def test_offline_sync_and_catalog_restore_are_source_aware(self):
        for lang in ("zh", "en"):
            with self.subTest(lang=lang), tempfile.TemporaryDirectory() as tmp:
                html, _, _ = _build_dashboard_html(live=False, catalog=_make_catalog(), language=lang)
                path = Path(tmp) / "dashboard.html"
                path.write_text(html, encoding="utf-8")
                width = 320 if lang == "zh" else 390
                ctx = self._browser.new_context(viewport={"width": width, "height": 680 if width == 320 else 844})
                try:
                    page = ctx.new_page()
                    page.set_default_timeout(5000)
                    page.route("**/api/**", lambda route: route.abort())
                    page.goto(path.as_uri())
                    page.evaluate("openCostEditor()")
                    for selector in ("#pop-pricing-sync", "#cost-pricing-sync"):
                        self.assertTrue(page.locator(selector).is_disabled())
                    page.evaluate("window.__pricingUi.setSyncEnabled(true)")
                    self.assertIsNone(page.evaluate("localStorage.getItem('tk-pricing-sync-v1')"))
                    text = page.locator("#cost-pricing-bar").inner_text()
                    self.assertIn("tokens pricing clear", text)
                    self.assertIn("2026-12-22", text)
                    page.locator("input[data-cost-key*='cat-model-alpha'][data-cost-part='0']").fill("5")
                    page.locator("button[data-cost-restore*='cat-model-alpha']").click()
                    confirm = page.locator(".cost-ed-restore-confirm")
                    label = "公开价目表" if lang == "zh" else "catalog"
                    self.assertIn(label, confirm.inner_text().lower())
                    self.assertIn(label, confirm.get_attribute("aria-label").lower())
                    page.locator("#cost-save").click()
                    self.assertIn(label, page.locator("#cost-editor-status").inner_text().lower())
                    self.assertIsNone(page.evaluate("localStorage.getItem('tk-cost-v1')"))
                    confirm.locator("button[data-cost-restore-ok]").click()
                    self.assertIn(label, page.locator("#cost-editor-status").inner_text().lower())
                    self.assertIsNone(page.evaluate("localStorage.getItem('tk-cost-v1')"))
                    page.locator("#cost-cancel").click()
                    self.assertIsNone(page.evaluate("localStorage.getItem('tk-cost-v1')"))
                    page.evaluate("openCostEditor()")
                    page.locator("#cost-save").click()
                    self.assertEqual(page.locator("#cost-modal").get_attribute("aria-hidden"), "true")
                finally:
                    ctx.close()

    def test_auto_sync_in_token_view_recovers_and_reports_no_matches(self):
        html, _, _ = _build_dashboard_html(live=True, language="en")
        page = self._browser.new_page()
        page.set_default_timeout(4000)
        posts = []
        url = "http://127.0.0.1:8765/"

        def refresh(route):
            posts.append(route.request.post_data_json)
            if len(posts) == 1:
                route.fulfill(status=502, json={"ok": False, "error": "fetch_failed"})
            else:
                route.fulfill(json={"ok": True, "matched_count": 0, "total_count": 3000})

        try:
            page.route("**/*", lambda route: route.abort())
            page.route(url, lambda route: route.fulfill(content_type="text/html; charset=utf-8", body=html))
            page.route(url + "api/pricing/refresh", refresh)
            page.goto(url)
            page.evaluate("window.__liveRefreshPricingSnapshot = async () => true")
            page.locator('#bento-metric-seg [data-metric="tokens"]').click()
            page.evaluate("openCostEditor()")
            self.assertEqual(posts, [])
            page.locator("#cost-pricing-sync").check()
            page.wait_for_function("window.__pricingUi.getState().errorCode === 'fetch_failed'")
            self.assertEqual(posts, [{}])
            page.evaluate("window.__bentoOnRender()")
            self.assertEqual(posts, [{}])
            page.evaluate("() => { const now = Date.now(); Date.now = () => now + 65000; window.__bentoOnRender(); }")
            page.wait_for_function("window.__pricingUi.getState().kind === 'ok'")
            self.assertEqual(posts, [{}, {}])
            self.assertIn("no exact match", page.locator("#cost-pricing-status").inner_text())
            self.assertIn("no exact match", page.locator("#pop-pricing-sync-sub").text_content())
            page.evaluate("window.__bentoOnRender()")
            self.assertEqual(posts, [{}, {}])
        finally:
            page.close()

    def test_sync_storage_blocked_is_scoped_to_page_and_can_be_disabled(self):
        html, _, _ = _build_dashboard_html(live=True, language="zh")
        page = self._browser.new_page()
        page.set_default_timeout(4000)
        try:
            page.route("**/*", lambda route: route.abort())
            page.route("http://127.0.0.1:8765/", lambda r: r.fulfill(
                content_type="text/html; charset=utf-8", body=html))
            page.goto("http://127.0.0.1:8765/")
            page.evaluate("""() => {
                const set = Storage.prototype.setItem;
                Storage.prototype.setItem = function(k,v) {
                  if(k==='tk-pricing-sync-v1') throw new Error('denied');
                  return set.call(this,k,v);
                };
                window.__pricingUi.setSyncEnabled(true);
            }""")
            self.assertTrue(page.evaluate("window.__pricingUi.syncEnabled()"))
            self.assertIn("当前页面", page.locator("#pop-pricing-sync-sub").text_content())
            page.evaluate("window.__pricingUi.setSyncEnabled(false)")
            self.assertFalse(page.evaluate("window.__pricingUi.syncEnabled()"))
            self.assertIsNone(page.evaluate("localStorage.getItem('tk-pricing-sync-v1')"))
        finally:
            page.close()

    def test_mobile_settings_have_an_opaque_background(self):
        html, _, _ = _build_dashboard_html(live=False, language="en")
        for width in (320, 390):
            with self.subTest(width=width):
                page = self._browser.new_page(viewport={"width": width, "height": 680}, color_scheme="dark")
                try:
                    page.route("**/*", lambda route: route.abort())
                    page.set_content(html)
                    page.locator("#mods-btn").click(timeout=4000)
                    popup = page.locator("#mods-pop")
                    self.assertTrue(popup.is_visible())
                    self.assertRegex(popup.evaluate("el => getComputedStyle(el).backgroundColor"), r"^rgb\(")
                finally:
                    page.close()

    def test_background_poll_recovers_pending_prices_without_new_usage(self):
        html, wire, snap_id = _build_dashboard_html(live=True, catalog=_make_catalog(), language="en")
        updated = dashboard_wire.decode_payload(wire)
        updated["pricing_catalog"] = _make_catalog(True)
        updated_wire = dashboard_wire.encode_payload(updated)
        page = self._browser.new_page()
        page.set_default_timeout(4000)
        url = "http://127.0.0.1:8765/"
        posts = []
        revision = 1

        def refresh(route):
            posts.append(route.request.post_data_json)
            route.fulfill(json={"ok": True, "matched_count": 1, "revision": 2})

        try:
            page.route("**/*", lambda route: route.abort())
            page.route(url, lambda route: route.fulfill(content_type="text/html; charset=utf-8", body=html))
            page.route(url + "api/status", lambda route: route.fulfill(
                json={"has_snapshot": True, "snapshot": snap_id, "revision": revision}))
            page.route(url + "api/pricing/refresh", refresh)
            page.route(url + "api/snapshot", lambda route: route.fulfill(status=500))
            page.goto(url)
            page.evaluate("openCostEditor()")
            page.evaluate("window.__pricingUi.fetchCatalog()")
            btn = page.locator("#cost-pricing-fetch-btn")
            self.assertIn("Retry", btn.inner_text())
            revision = 2
            page.route(url + "api/snapshot", lambda route: route.fulfill(
                json={"has_snapshot": True, "snapshot": snap_id, "revision": revision, "wire": updated_wire}))
            page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
            page.wait_for_function("window.__pricingUi.getState().kind === 'ok'")
            self.assertNotIn("Retry", btn.inner_text())
            self.assertNotIn("old data", page.locator("#cost-pricing-status").inner_text())
            self.assertEqual(page.evaluate("DATA.pricing_catalog"), updated["pricing_catalog"])
            self.assertEqual(posts, [{}])
            btn.click()
            page.wait_for_function("!window.__pricingUi.getState().inFlight")
            self.assertEqual(posts, [{}, {"force": True}])
        finally:
            page.close()

    def test_catalog_success_requires_a_fresh_snapshot(self):
        for lang, warning, success in (("zh", "页面仍显示旧数据", "命中 1 个模型"),
                                       ("en", "page still shows old data", "1 matched")):
            with self.subTest(lang=lang):
                html, wire, snap_id = _build_dashboard_html(live=True, catalog=_make_catalog(), language=lang)
                ctx = self._browser.new_context()
                try:
                    page = ctx.new_page()
                    page.set_default_timeout(5000)
                    url = "http://127.0.0.1:8765/"
                    page.route("**/*", lambda route: route.abort())
                    page.route(url, lambda route: route.fulfill(content_type="text/html; charset=utf-8", body=html))
                    posts = []

                    def refresh(route):
                        posts.append(route.request.post_data_json)
                        route.fulfill(json={"ok": True, "matched_count": 1})

                    page.route(url + "api/pricing/refresh", refresh)
                    page.route(url + "api/snapshot", lambda route: route.fulfill(status=500))
                    page.goto(url)
                    page.evaluate("openCostEditor()")
                    before = page.evaluate("DATA.pricing_catalog")
                    result = page.evaluate("window.__pricingUi.fetchCatalog({auto: true})")
                    self.assertIn(warning, page.evaluate("window.__pricingUi.stateText()"))
                    self.assertIn(warning, page.locator("#cost-pricing-status").inner_text())
                    self.assertNotIn(success, page.evaluate("window.__pricingUi.stateText()"))
                    self.assertEqual(result["error"], "snapshot_failed")
                    self.assertFalse(result["ok"])
                    self.assertEqual(before, page.evaluate("DATA.pricing_catalog"))
                    page.route(url + "api/snapshot", lambda route: route.fulfill(
                        json={"has_snapshot": True, "snapshot": snap_id, "wire": wire}))
                    retry = page.locator("#cost-pricing-fetch-btn")
                    self.assertIn("重试" if lang == "zh" else "Retry", retry.inner_text())
                    retry.click()
                    page.wait_for_function("window.__pricingUi.getState().kind === 'ok'")
                    self.assertIn(success, page.evaluate("window.__pricingUi.stateText()"))
                    self.assertNotIn(warning, page.locator("#cost-pricing-status").inner_text())
                    self.assertEqual(posts, [{}])
                    self.assertTrue(page.evaluate("window.__pricingUi.fetchCatalog({force:true})")["ok"])
                    self.assertEqual(posts, [{}, {"force": True}])
                finally:
                    ctx.close()

    def test_live_price_errors_follow_dashboard_language(self):
        html, _, _ = _build_dashboard_html(live=True, catalog=_make_catalog(), language="zh")
        ctx = self._browser.new_context()
        try:
            page = ctx.new_page()
            page.set_default_timeout(5000)
            url = "http://127.0.0.1:8765/"
            page.route("**/*", lambda route: route.abort())
            page.route(url, lambda route: route.fulfill(content_type="text/html; charset=utf-8", body=html))
            page.goto(url)
            for code, status, expected in (("fetch_failed", 502, "拉取失败"),
                                           ("refresh_in_progress", 409, "正在拉取")):
                page.route(url + "api/pricing/refresh", lambda route: route.fulfill(
                    status=status, json={"ok": False, "error": code, "message": "English fallback"}))
                page.evaluate("window.__pricingUi.fetchCatalog()")
                text = page.evaluate("window.__pricingUi.stateText()")
                self.assertIn(expected, text)
                self.assertNotIn("English fallback", text)
                page.unroute(url + "api/pricing/refresh")
        finally:
            ctx.close()

    def test_live_fetch_and_auto_sync_toggle(self):
        html, wire, snap_id = _build_dashboard_html(live=True, catalog=_make_catalog(False), language="en")
        updated_catalog = _make_catalog(True)
        refresh_requests = []

        def handle_route(route):
            url = route.request.url
            if url.endswith("/api/status"):
                route.fulfill(
                    status=200,
                    content_type="application/json",
                    body=json.dumps({
                        "has_snapshot": True,
                        "snapshot": snap_id,
                        "refreshing": False,
                        "error": None,
                    }),
                )
            elif url.endswith("/api/pricing/refresh"):
                refresh_requests.append({
                    "method": route.request.method,
                    "header": route.request.headers.get("x-tokens-request"),
                    "body": route.request.post_data or "",
                })
                route.fulfill(
                    status=200,
                    content_type="application/json",
                    body=json.dumps({
                        "ok": True,
                        "updated_at": "2026-12-22T12:05:00Z",
                        "matched_count": 1,
                        "total_count": 100,
                        "sources": ["litellm"],
                        "revision": 2,
                    }),
                )
            elif url.endswith("/api/snapshot"):
                # Inject updated pricing_catalog into decoded snapshot via test hook
                route.fulfill(
                    status=200,
                    content_type="application/json",
                    headers={"ETag": '"rev-2"'},
                    body=json.dumps({
                        "has_snapshot": True,
                        "snapshot": snap_id,
                        "wire": wire,
                    }),
                )
            else:
                route.abort()

        ctx = self._browser.new_context(viewport={"width": 1280, "height": 900})
        page = ctx.new_page()
        page.route("http://127.0.0.1:8765/**", handle_route)
        page.route("http://127.0.0.1:8765/", lambda r: r.fulfill(status=200, content_type="text/html; charset=utf-8", body=html))
        try:
            page.goto("http://127.0.0.1:8765/", wait_until="domcontentloaded")
            page.wait_for_selector("#bento-pricing-fetch-btn")

            # Auto-sync defaults OFF -> zero refresh POSTs on load
            self.assertEqual(refresh_requests, [])
            self.assertIsNone(page.evaluate("localStorage.getItem('tk-pricing-sync-v1')"))

            # Click one-click fetch button
            page.locator("#bento-pricing-fetch-btn").click()
            page.wait_for_timeout(150)
            self.assertEqual(len(refresh_requests), 1)
            self.assertEqual(refresh_requests[0]["method"], "POST")
            self.assertEqual(refresh_requests[0]["header"], "1")
            self.assertNotIn("cat-model-alpha", refresh_requests[0]["body"])
            self.assertNotIn("claude-sonnet", refresh_requests[0]["body"])

            # Verify catalog data updates hero immediately when applied
            page.evaluate(f"DATA.pricing_catalog = {json.dumps(updated_catalog)}; costPriceRevision++; invalidateDerived(); window.__bentoOnRender();")
            sub_after = page.locator("#bento-hero-subline").inner_text()
            self.assertIn("1 unpriced", sub_after)

            # Enable auto-sync toggle in cost modal -> persists key & fires once
            page.evaluate("openCostEditor()")
            page.wait_for_selector("#cost-pricing-sync")
            page.locator("#cost-pricing-sync").check()
            page.wait_for_timeout(150)
            self.assertEqual(page.evaluate("localStorage.getItem('tk-pricing-sync-v1')"), "1")
            self.assertEqual(len(refresh_requests), 2)
        finally:
            ctx.close()


if __name__ == "__main__":
    unittest.main()
