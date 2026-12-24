"""Pure CostCore and Playwright UI tests for the dynamic public price catalog (#131)."""
from tests import _hermetic  # noqa: F401
from tests import _node

from datetime import date, datetime, time, timedelta, timezone
import json
from pathlib import Path
import shutil
import tempfile
import unittest

from unittest import mock

from tokens_cli import dashboard_payload, dashboard_wire, live_snapshot, pricing_catalog, pricing_overrides, report_dashboard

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

    def test_user_override_precedence_bigint_free_and_partial_honesty(self):
        out = _run_cost_core(
            """
const cfg = CostCore.defaultConfig();
const sonnet = { source: 'claude', model: 'claude-sonnet-4.6', identity: 'claude-sonnet-4.6', hidden: false };
const freeM = { source: 'opencode', model: 'free-custom-m', identity: 'free-custom-m', hidden: false };
const partialM = { source: 'claude', model: 'partial-custom-m', identity: 'partial-custom-m', hidden: false };
const hiddenM = { source: 'claude', model: 'claude-sonnet-4.6', identity: 'hidden-x', hidden: true };
const catalog = {
  updated_at: '2026-12-23T12:00:00Z',
  prices: {
    'claude-sonnet-4.6': {
      vendor: 'custom',
      rates: ['1.25', '5.5', '0.1', '1.5', ''],
      catalog: 'user_override',
      catalog_label: 'User override',
      date: '2026-12-23',
      tier: 'User override',
    },
    'free-custom-m': {
      vendor: 'custom',
      rates: ['0', '0', '0', '0', '0'],
      catalog: 'user_override',
      catalog_label: 'User override',
      date: '2026-12-23',
      tier: 'User override (free)',
    },
    'partial-custom-m': {
      vendor: 'custom',
      rates: ['2', '10', '', '', ''],
      catalog: 'user_override',
      catalog_label: 'User override',
      date: '2026-12-23',
      tier: 'User override',
    },
  },
};
const manualCfg = {
  v: 1, currency: 'USD', reference: true,
  prices: {
    [CostCore.modelKey(sonnet)]: { rates: ['9', '18', '0.9', '1.8', ''], note: 'manual contract' },
  },
};
const days = new Set(['2026-12-23']);
// 1) Overriding built-in claude-sonnet-4.6 with pure BigInt exact math
const sonnetCost = {
  schema: 1,
  components: ['input', 'output', 'cache_read', 'cache_write', 'thoughts'],
  models: [sonnet],
  rows: [['2026-12-23', 0, [1000000, 1000000, 1000000, 0, 0], 3000000, 1, false]],
};
const sonnetView = CostCore.compute(sonnetCost, { days, models: new Set(['claude-sonnet-4.6']), config: cfg, catalog });
// 2) Free override renders $0.00 honestly, NOT pending
const freeCost = {
  schema: 1,
  components: ['input', 'output', 'cache_read', 'cache_write', 'thoughts'],
  models: [freeM],
  rows: [['2026-12-23', 0, [500000, 100000, 50000, 0, 0], 650000, 2, false]],
};
const freeView = CostCore.compute(freeCost, { days, models: new Set(['free-custom-m']), config: cfg, catalog });
// 3) Partial override: row with cache_read > 0 must stay honestly pending
const partialHitCost = {
  schema: 1,
  components: ['input', 'output', 'cache_read', 'cache_write', 'thoughts'],
  models: [partialM],
  rows: [
    ['2026-12-23', 0, [1000000, 0, 0, 0, 0], 1000000, 1, false],
    ['2026-12-23', 0, [1000000, 0, 50000, 0, 0], 1050000, 1, false],
  ],
};
const partialHitView = CostCore.compute(partialHitCost, { days, models: new Set(['partial-custom-m']), config: cfg, catalog });
const partialHitSavings = CostCore.cacheSavings(partialHitView);
// 4) Partial override: row without cache tokens IS fully priced
const partialCleanCost = {
  schema: 1,
  components: ['input', 'output', 'cache_read', 'cache_write', 'thoughts'],
  models: [partialM],
  rows: [['2026-12-23', 0, [1000000, 500000, 0, 0, 0], 1500000, 1, false]],
};
const partialCleanView = CostCore.compute(partialCleanCost, { days, models: new Set(['partial-custom-m']), config: cfg, catalog });
// 5) Suggest lookup picks user_override over built-in COST_REFERENCE
const suggestHit = CostCore.suggestReference('anthropic/claude-sonnet-4.6', catalog);
return {
  effOverride: CostCore.effectivePrice(sonnet, cfg, catalog),
  effManual: CostCore.effectivePrice(sonnet, manualCfg, catalog),
  effCny: CostCore.effectivePrice(sonnet, { v: 1, currency: 'CNY', reference: true, prices: {} }, catalog),
  effRefOff: CostCore.effectivePrice(sonnet, { v: 1, currency: 'USD', reference: false, prices: {} }, catalog),
  effHidden: CostCore.effectivePrice(hiddenM, cfg, catalog),
  sonnetSubtotal: sonnetView.subtotal.toString(),
  sonnetMoney: CostCore.moneyText(sonnetView.subtotal, 'USD'),
  sonnetRefCatalog: sonnetView.entries[0].reference.catalog,
  sonnetUserOverride: sonnetView.entries[0].reference.userOverride,
  freeFullPriced: freeView.entries[0].fullPriced,
  freeSubtotal: freeView.subtotal.toString(),
  freePending: freeView.pendingCount,
  freeFullEstimate: freeView.fullEstimate,
  freeMoney: CostCore.moneyText(freeView.subtotal, 'USD'),
  partialHitFullPriced: partialHitView.entries[0].fullPriced,
  partialHitPending: partialHitView.pendingCount,
  partialHitSubtotal: partialHitView.subtotal.toString(),
  partialHitExcluded: partialHitSavings.excludedCount,
  partialCleanFullPriced: partialCleanView.entries[0].fullPriced,
  partialCleanSubtotal: partialCleanView.subtotal.toString(),
  suggestHit,
};
"""
        )
        # Override beats built-in COST_REFERENCE ($3/$15/$0.30)
        self.assertEqual(out["effOverride"]["entry"]["rates"][0], "1.25")
        self.assertEqual(out["effOverride"]["reference"]["catalog"], "user_override")
        self.assertTrue(out["effOverride"]["reference"]["userOverride"])
        # Manual browser override still beats local CLI user_override
        self.assertEqual(out["effManual"]["entry"]["rates"][0], "9")
        self.assertIsNone(out["effManual"]["reference"])
        # CNY, reference=false, hidden never apply USD user_override
        self.assertIsNone(out["effCny"]["entry"])
        self.assertIsNone(out["effRefOff"]["entry"])
        self.assertIsNone(out["effHidden"]["entry"])
        # Exact BigInt: 1M * (1.25 + 5.5 + 0.1) = $6.85 -> 6850000000000
        self.assertEqual(out["sonnetSubtotal"], "6850000000000")
        self.assertEqual(out["sonnetMoney"], "$6.85")
        self.assertEqual(out["sonnetRefCatalog"], "user_override")
        self.assertTrue(out["sonnetUserOverride"])
        # Free override is honestly $0.00 and fully estimated
        self.assertTrue(out["freeFullPriced"])
        self.assertEqual(out["freeSubtotal"], "0")
        self.assertEqual(out["freePending"], 0)
        self.assertTrue(out["freeFullEstimate"])
        self.assertEqual(out["freeMoney"], "$0.00")
        # Partial override with cache_read > 0 stays honestly pending
        self.assertFalse(out["partialHitFullPriced"])
        self.assertEqual(out["partialHitPending"], 1)
        self.assertEqual(out["partialHitSubtotal"], "0")
        self.assertEqual(out["partialHitExcluded"], 1)
        # Partial override with zero cache tokens IS fully priced: 1M*2 + 0.5M*10 = $7.00
        self.assertTrue(out["partialCleanFullPriced"])
        self.assertEqual(out["partialCleanSubtotal"], "7000000000000")
        # Suggest lookup honors user_override above built-in COST_REFERENCE
        self.assertEqual(out["suggestHit"]["source"], "user_override")
        self.assertEqual(out["suggestHit"]["rates"][0], "1.25")


class PricingOverridePrivacyTests(unittest.TestCase):
    def _sample_records(self):
        return [{
            "source": "claude",
            "model": "claude-sonnet-4.6",
            "ts": "2026-12-23T10:00:00+00:00",
            "date": "2026-12-23",
            "input": 100_000,
            "output": 20_000,
            "cache_read": 10_000,
            "cache_write": 0,
            "total": 130_000,
            "cwd": "/tmp/demo-proj",
            "session": "sess-1",
            "billing": {
                "v": 1,
                "present": {"input": True, "output": True, "cache_read": True, "cache_write": True, "thoughts": False},
                "raw": {"input": 100_000, "output": 20_000, "cache_read": 10_000, "cache_write": 0, "thoughts": 0},
                "parts": [100_000, 20_000, 10_000, 0, 0],
                "uncertain": False,
                "reasons": [],
            },
        }]

    def test_demo_and_anonymize_never_read_local_overrides(self):
        with tempfile.TemporaryDirectory() as tmp:
            pricing_overrides.set_override(
                "claude-sonnet-4.6",
                input_rate="1.25",
                output_rate="5.5",
                cache_read="0.1",
                cache_write="1.5",
                cache_dir=tmp,
            )
            with mock.patch.dict("os.environ", {"TOKENS_PRICING_OVERRIDES_FILE": str(Path(tmp) / "pricing-overrides-v1.json")}):
                # filter_catalog_for_models(include_overrides=False) never reads override file
                with mock.patch.object(pricing_overrides, "load_overrides", side_effect=AssertionError("must not read overrides")):
                    self.assertIsNone(
                        pricing_catalog.filter_catalog_for_models(None, ["claude-sonnet-4.6"], include_overrides=False)
                    )
                    # demo=True dashboard HTML never reads override file
                    report_dashboard.build_dashboard_html(
                        self._sample_records(),
                        sources=["claude"],
                        generated_at=datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc),
                        session_titles={},
                        demo=True,
                        language="en",
                    )
                    # anonymize=True payload never reads override file
                    anon_payload = dashboard_payload.build_payload(
                        self._sample_records(),
                        sources=["claude"],
                        anonymize=True,
                        generated_at=datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc),
                        include_quota=False,
                    )
                self.assertIsNone(anon_payload["pricing_catalog"])

                # Normal (non-demo, non-anonymize) payload includes user_override for built-in model
                payload = dashboard_payload.build_payload(
                    self._sample_records(),
                    sources=["claude"],
                    generated_at=datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc),
                    session_titles={},
                    include_quota=False,
                )
                self.assertEqual(
                    payload["pricing_catalog"]["prices"]["claude-sonnet-4.6"]["catalog"],
                    "user_override",
                )
                live_snapshot._validate_payload(
                    payload,
                    ("claude",),
                    None,
                    None,
                    {"name": "UTC", "kind": "zoneinfo"},
                )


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

    def test_user_override_builtin_free_partial_and_badge_themes(self):
        today = date(2026, 12, 22)
        tz = timezone.utc

        def _rec(src, model, inp, out, cr, cw=0, day_off=0):
            d = today - timedelta(days=day_off)
            return {
                "source": src,
                "model": model,
                "ts": datetime.combine(d, time(10, 0), tzinfo=tz).isoformat(),
                "date": d.isoformat(),
                "input": inp,
                "output": out,
                "cache_read": cr,
                "cache_write": cw,
                "total": inp + out + cr + cw,
                "cwd": "/tmp/demo-override",
                "session": f"sess-{src}-{model}-{day_off}",
                "billing": {
                    "v": 1,
                    "present": {"input": True, "output": True, "cache_read": True, "cache_write": True, "thoughts": False},
                    "raw": {"input": inp, "output": out, "cache_read": cr, "cache_write": cw, "thoughts": 0},
                    "parts": [inp, out, cr, cw, 0],
                    "uncertain": False,
                    "reasons": [],
                },
            }

        # A) Built-in claude-sonnet-4.6: official = $3/$15/$0.30/$3.75 -> 1M in + 1M out = $18.00
        #    With user_override $1/$5 -> 1M in + 1M out = $6.00
        records_mixed = [
            _rec("claude", "claude-sonnet-4.6", 1_000_000, 1_000_000, 0, 0, 0),
            _rec("opencode", "free-custom-m", 500_000, 200_000, 0, 0, 0),
            # Multi-row partial override: row 0 has zero cache_read, row 1 has cache_read > 0
            _rec("claude", "partial-custom-m", 100_000, 50_000, 0, 0, 0),
            _rec("claude", "partial-custom-m", 100_000, 50_000, 25_000, 0, 1),
        ]
        records_free_only = [
            _rec("opencode", "free-custom-m", 500_000, 200_000, 100_000, 0, 0),
        ]

        def _render(recs, lang="en"):
            with tempfile.TemporaryDirectory() as tmp:
                pricing_overrides.set_override(
                    "claude-sonnet-4.6",
                    input_rate="1",
                    output_rate="5",
                    cache_read="0.1",
                    cache_write="1.25",
                    cache_dir=tmp,
                )
                pricing_overrides.set_override(
                    "free-custom-m",
                    free=True,
                    cache_dir=tmp,
                )
                pricing_overrides.set_override(
                    "partial-custom-m",
                    input_rate="2",
                    output_rate="10",
                    cache_dir=tmp,
                )
                with mock.patch.dict("os.environ", {"TOKENS_PRICING_OVERRIDES_FILE": str(Path(tmp) / "pricing-overrides-v1.json")}):
                    payload = dashboard_payload.build_payload(
                        recs,
                        sources=sorted({r["source"] for r in recs}),
                        generated_at=datetime.combine(today, time(12, 0), tzinfo=tz),
                        session_titles={},
                        include_quota=False,
                        include_pricing_overrides=True,
                    )
            live_snapshot._validate_payload(
                payload,
                tuple(sorted({r["source"] for r in recs})),
                None,
                None,
                {"name": "UTC", "kind": "zoneinfo"},
            )
            wire = dashboard_wire.encode_payload(payload)
            return report_dashboard.render_dashboard(wire, live={"enabled": False, "interval": 0}, demo=False, language=lang)

        # 1) Free-only override renders $0.00 honestly (no Unpriced / 待定价)
        html_free = _render(records_free_only, "en")
        ctx = self._browser.new_context(viewport={"width": 1280, "height": 900})
        page = ctx.new_page()
        console_errors = []
        page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
        page.on("pageerror", lambda err: console_errors.append(str(err)))
        try:
            page.route("**/*", lambda route: route.abort())
            page.route("http://127.0.0.1:8766/", lambda r: r.fulfill(status=200, content_type="text/html; charset=utf-8", body=html_free))
            page.goto("http://127.0.0.1:8766/", wait_until="domcontentloaded")
            page.wait_for_selector("#bento-model-rows .model-item")
            hero_val = page.locator("#bento-hero-value .reel-root").get_attribute("aria-label")
            self.assertEqual((hero_val or "").strip(), "$0.00")
            model_row = page.locator("#bento-model-rows .model-item").first.inner_text()
            self.assertIn("$0.00", model_row)
            self.assertIn("Override", model_row)
            self.assertNotIn("Unpriced", model_row)
            self.assertNotIn("待定价", model_row)
            self.assertEqual(console_errors, [])
        finally:
            ctx.close()

        # 2) Built-in override + partial override + manual localStorage precedence + EN/ZH + Light/Dark + 390px mobile
        for lang, expected_badge, expected_pending in (("en", "Override", "Unpriced"), ("zh", "本地覆写", "待定价")):
            html_mixed = _render(records_mixed, lang)
            for theme, viewport in (("dark", {"width": 1280, "height": 900}), ("light", {"width": 390, "height": 844})):
                ctx = self._browser.new_context(viewport=viewport)
                page = ctx.new_page()
                console_errors = []
                page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
                page.on("pageerror", lambda err: console_errors.append(str(err)))
                try:
                    page.add_init_script(f"localStorage.setItem('tk-theme', {json.dumps(theme)});")
                    page.route("**/*", lambda route: route.abort())
                    page.route("http://127.0.0.1:8767/", lambda r: r.fulfill(status=200, content_type="text/html; charset=utf-8", body=html_mixed))
                    page.goto("http://127.0.0.1:8767/", wait_until="domcontentloaded")
                    page.wait_for_selector("#bento-model-rows .model-item")

                    # Switch to 30d so both day 0 and day 1 rows are inside the window
                    page.evaluate("document.querySelector('#bento-range-seg button[data-range=\"30d\"]')?.click()")
                    page.wait_for_timeout(120)

                    # Built-in claude-sonnet-4.6 must show $6.00 (NOT $18.00 official!) + Override/本地覆写 pill
                    sonnet_row = page.locator("#bento-model-rows .model-item", has_text="claude-sonnet-4.6").first.inner_text()
                    self.assertIn("$6.00", sonnet_row)
                    self.assertNotIn("$18.00", sonnet_row)
                    self.assertIn(expected_badge, sonnet_row)

                    # Hero spend is $6.00 (free=$0.00, partial=excluded honestly!)
                    self.assertEqual(page.locator("#bento-hero-value .reel-root").get_attribute("aria-label"), "$6.00")

                    # Multi-row partial override MUST stay honestly Unpriced / 待定价 (NOT partial priced!)
                    partial_row = page.locator("#bento-model-rows .model-item", has_text="partial-custom-m").first.inner_text()
                    self.assertIn(expected_pending, partial_row)
                    self.assertIn(expected_badge, partial_row)

                    # Cost modal shows user_override rates (NOT shadowed official $3/$15!)
                    page.evaluate("openCostEditor()")
                    page.wait_for_selector("#cost-editor-list .cost-ed-row")
                    sonnet_ed = page.locator("#cost-editor-list .cost-ed-row", has_text="claude-sonnet-4.6").first.inner_text()
                    self.assertIn(expected_badge, sonnet_ed)
                    self.assertIn("1", sonnet_ed)
                    page.evaluate("closeCostEditor()")

                    # Zero horizontal overflow on desktop AND 390px mobile
                    overflow = page.evaluate("document.documentElement.scrollWidth > document.documentElement.clientWidth + 1")
                    self.assertFalse(overflow, f"horizontal overflow in {lang}/{theme}/{viewport}")

                    # Browser manual localStorage edit beats local CLI user_override ($2/$10 -> $12.00)
                    if lang == "en" and theme == "dark":
                        page.evaluate("""() => {
                            const cfg = {
                                v: 1,
                                currency: 'USD',
                                reference: true,
                                prices: {
                                    '["claude","claude-sonnet-4.6"]': { rates: ['2', '10', '0.2', '2.5', ''], note: 'manual wins' }
                                }
                            };
                            localStorage.setItem('tk-cost-v1', JSON.stringify(cfg));
                            costPrices = costLoadConfig();
                            costPriceRevision++;
                            invalidateDerived();
                            window.__bentoOnRender();
                        }""")
                        page.wait_for_timeout(120)
                        sonnet_manual = page.locator("#bento-model-rows .model-item", has_text="claude-sonnet-4.6").first.inner_text()
                        self.assertIn("$12.00", sonnet_manual)
                        self.assertNotIn("Override", sonnet_manual)
                        self.assertEqual(page.locator("#bento-hero-value .reel-root").get_attribute("aria-label"), "$12.00")

                    self.assertEqual(console_errors, [])
                finally:
                    ctx.close()

    def test_live_cost_modal_cli_override_sync_e2e_and_gates(self):
        import os
        import threading
        from tokens_cli import live_dashboard

        today = date.today()
        tz = timezone.utc

        def _rec(src, model, inp, out, cr=0, cw=0):
            return {
                "source": src,
                "model": model,
                "ts": datetime.combine(today, time(10, 0), tzinfo=tz).isoformat(),
                "date": today.isoformat(),
                "input": inp,
                "output": out,
                "cache_read": cr,
                "cache_write": cw,
                "total": inp + out + cr + cw,
                "cwd": "/tmp/demo-live-sync",
                "session": f"sess-{src}-{model}",
                "billing": {
                    "v": 1,
                    "present": {"input": True, "output": True, "cache_read": True, "cache_write": True, "thoughts": False},
                    "raw": {"input": inp, "output": out, "cache_read": cr, "cache_write": cw, "thoughts": 0},
                    "parts": [inp, out, cr, cw, 0],
                    "uncertain": False,
                    "reasons": [],
                },
            }

        records = [
            _rec("opencode", "live-free-model", 1_000_000, 0),
            _rec("claude", "live-custom-model", 1_000_000, 500_000),
            _rec("opencode", "evil<img src=x onerror=window.__xss=1>", 100_000, 0),
        ]

        # 1) Live non-anonymized server E2E (EN desktop + ZH 390px mobile)
        for lang, viewport, lbl_save, lbl_free, lbl_remove, lbl_badge in (
            ("en", {"width": 1280, "height": 900}, "Save to CLI", "Mark $0 (Free)", "Remove CLI override", "Override"),
            ("zh", {"width": 390, "height": 844}, "同步到 CLI", "设为免费", "移除 CLI 覆写", "本地覆写"),
        ):
            with self.subTest(lang=lang, viewport=viewport):
                with tempfile.TemporaryDirectory() as tmp:
                    ov_path = Path(tmp) / pricing_overrides.CACHE_NAME
                    with mock.patch.dict(
                        os.environ,
                        {
                            pricing_overrides.ENV_OVERRIDES_FILE: str(ov_path),
                            pricing_catalog.ENV_OFFLINE: "1",
                        },
                        clear=False,
                    ):
                        dashboard = live_dashboard.LiveDashboard(["opencode", "claude"], use_cache=False)
                        with mock.patch.object(dashboard, "_file_signature", return_value=(("f", 1, 1),)), \
                                mock.patch.object(live_dashboard.tasks_module, "refresh_signature", return_value=()), \
                                mock.patch.object(live_dashboard.readers, "read_all", return_value=records):
                            dashboard.refresh(force=True)
                        # Serve requested language without altering live mode or API handlers
                        orig_page = dashboard.page

                        def _page(interval, _orig=orig_page, _lang=lang):
                            with dashboard._lock:
                                wire = dashboard._wire
                                live_meta = {
                                    "enabled": True,
                                    "interval": interval,
                                    "poll_interval": 60,
                                    "has_snapshot": True,
                                    "refreshing": False,
                                    "checked_at": dashboard._checked_at,
                                    "error": None,
                                    "error_details": None,
                                    "restored": False,
                                    "storage_warning": None,
                                    "scan": None,
                                    "snapshot": dashboard._snapshot_id,
                                    "revision": dashboard._revision,
                                    "etag": f'"live-{dashboard._revision}"',
                                }
                            return report_dashboard.render_dashboard(wire, live=live_meta, language=_lang)

                        dashboard.page = _page
                        dashboard.start = lambda _interval: None
                        dashboard.stop = lambda timeout=None: None
                        server = live_dashboard.LiveDashboardServer(0, dashboard, 300.0)
                        thread = threading.Thread(target=server.serve_forever, daemon=True)
                        thread.start()
                        host, port = server.server_address
                        base_url = f"http://{host}:{port}/"
                        ctx = self._browser.new_context(viewport=viewport)
                        page = ctx.new_page()
                        page.set_default_timeout(5000)
                        console_errors = []
                        page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
                        page.on("pageerror", lambda err: console_errors.append(str(err)))
                        try:
                            page.goto(base_url, wait_until="domcontentloaded")
                            page.wait_for_selector("#bento-model-rows .model-item")

                            # Open Cost Modal
                            page.evaluate("openCostEditor()")
                            page.wait_for_selector("#cost-editor-list .cost-ed-row")

                            # Click Mark $0 (Free) on live-free-model
                            free_row = page.locator("#cost-editor-list .cost-ed-row", has_text="live-free-model").first
                            free_btn = free_row.locator("button[data-cost-cli-free]")
                            self.assertEqual(free_btn.inner_text().strip(), lbl_free)
                            custom_row = page.locator("#cost-editor-list .cost-ed-row", has_text="live-custom-model").first
                            custom_free_btn = custom_row.locator("button[data-cost-cli-free]")
                            # Pause the in-flight pricing override POST to assert concurrent button disabling
                            page.evaluate(
                                """() => {
                                    const origFetch = window.fetch.bind(window);
                                    let release = null;
                                    const gate = {
                                        paused: false,
                                        release() {
                                            if (release) {
                                                const fn = release;
                                                release = null;
                                                fn();
                                            }
                                        },
                                        restore() {
                                            window.fetch = origFetch;
                                            delete window.__pricingOverrideGate;
                                        },
                                    };
                                    window.__pricingOverrideGate = gate;
                                    window.fetch = function(input, init) {
                                        const url = typeof input === "string"
                                            ? input
                                            : (input && input.url) || String(input);
                                        const method = ((init && init.method) || (input && input.method) || "GET").toUpperCase();
                                        if (method === "POST" && url.includes("/api/pricing/overrides") && !gate.paused) {
                                            gate.paused = true;
                                            return new Promise((resolve) => {
                                                release = resolve;
                                            }).then(() => origFetch(input, init));
                                        }
                                        return origFetch(input, init);
                                    };
                                }"""
                            )
                            try:
                                free_btn.click()
                                page.wait_for_function(
                                    "() => !!(window.__pricingOverrideGate && window.__pricingOverrideGate.paused)"
                                )
                                self.assertTrue(free_btn.is_disabled())
                                self.assertTrue(custom_free_btn.is_disabled())
                            finally:
                                page.evaluate(
                                    """() => {
                                        const gate = window.__pricingOverrideGate;
                                        if (gate) {
                                            gate.restore();
                                            gate.release();
                                        }
                                    }"""
                                )

                            page.wait_for_function(
                                "() => !!(DATA.pricing_catalog && DATA.pricing_catalog.prices && DATA.pricing_catalog.prices['live-free-model'])"
                            )
                            self.assertTrue(ov_path.exists())
                            if os.name == "posix":
                                self.assertEqual(0o600, os.stat(ov_path).st_mode & 0o777)
                            saved_free = json.loads(ov_path.read_text(encoding="utf-8"))
                            self.assertTrue(saved_free["overrides"]["live-free-model"]["free"])

                            # Placeholder shows 0 and Remove CLI override button appears
                            free_row = page.locator("#cost-editor-list .cost-ed-row", has_text="live-free-model").first
                            self.assertEqual(
                                free_row.locator('input.cost-rate[data-cost-part="0"]').get_attribute("placeholder"),
                                "0",
                            )
                            self.assertEqual(free_row.locator("button[data-cost-cli-remove]").inner_text().strip(), lbl_remove)

                            # Free model row shows $0.00 + Override badge; Hero stays honestly '—' while other models are unpriced
                            self.assertEqual(page.locator("#bento-hero-value .reel-root").get_attribute("aria-label"), "—")
                            model_free = page.locator("#bento-model-rows .model-item", has_text="live-free-model").first.inner_text()
                            self.assertIn("$0.00", model_free)
                            self.assertIn(lbl_badge, model_free)

                            # Enter custom rates on live-custom-model: 1M * $2 + 0.5M * $10 = $7.00
                            custom_row = page.locator("#cost-editor-list .cost-ed-row", has_text="live-custom-model").first
                            custom_row.locator('input.cost-rate[data-cost-part="0"]').fill("2")
                            custom_row.locator('input.cost-rate[data-cost-part="1"]').fill("10")
                            save_btn = custom_row.locator("button[data-cost-cli-save]")
                            self.assertEqual(save_btn.inner_text().strip(), lbl_save)
                            save_btn.click()

                            page.wait_for_function(
                                "() => !!(DATA.pricing_catalog && DATA.pricing_catalog.prices && DATA.pricing_catalog.prices['live-custom-model'])"
                            )
                            saved_custom = json.loads(ov_path.read_text(encoding="utf-8"))
                            self.assertEqual(saved_custom["overrides"]["live-custom-model"]["input"], 2.0)
                            self.assertEqual(saved_custom["overrides"]["live-custom-model"]["output"], 10.0)
                            self.assertEqual(page.locator("#bento-hero-value .reel-root").get_attribute("aria-label"), "$7.00")
                            model_custom = page.locator("#bento-model-rows .model-item", has_text="live-custom-model").first.inner_text()
                            self.assertIn("$7.00", model_custom)
                            self.assertIn(lbl_badge, model_custom)

                            # Evil model name with HTML metacharacters must never execute XSS
                            evil_row = page.locator("#cost-editor-list .cost-ed-row", has_text="evil<img").first
                            evil_row.locator("button[data-cost-cli-free]").click()
                            page.wait_for_function(
                                "() => !!(DATA.pricing_catalog && DATA.pricing_catalog.prices && DATA.pricing_catalog.prices['evil<img src=x onerror=window.__xss=1>'])"
                            )
                            self.assertIsNone(page.evaluate("window.__xss ?? null"))

                            # Mobile 390px horizontal overflow check with modal open
                            overflow = page.evaluate(
                                "document.documentElement.scrollWidth > document.documentElement.clientWidth + 1"
                            )
                            self.assertFalse(overflow, f"horizontal overflow in {lang}/{viewport}")

                            # Remove CLI override for live-custom-model -> reverts live
                            custom_row = page.locator("#cost-editor-list .cost-ed-row", has_text="live-custom-model").first
                            custom_row.locator("button[data-cost-cli-remove]").click()
                            page.wait_for_function(
                                "() => !(DATA.pricing_catalog && DATA.pricing_catalog.prices && DATA.pricing_catalog.prices['live-custom-model'])"
                            )
                            after_rm = json.loads(ov_path.read_text(encoding="utf-8"))
                            self.assertNotIn("live-custom-model", after_rm["overrides"])
                            self.assertEqual(page.locator("#bento-hero-value .reel-root").get_attribute("aria-label"), "—")
                            model_custom_after = page.locator("#bento-model-rows .model-item", has_text="live-custom-model").first.inner_text()
                            self.assertNotIn(lbl_badge, model_custom_after)

                            self.assertEqual(console_errors, [])
                        finally:
                            ctx.close()
                            server.shutdown()
                            server.server_close()
                            thread.join(5)

        # 2) Completely ABSENT in offline snapshot, demo snapshot, and anonymized live snapshot
        payload_raw = dashboard_payload.build_payload(
            records,
            sources=["opencode", "claude"],
            generated_at=datetime.combine(today, time(12, 0), tzinfo=tz),
            session_titles={},
            include_quota=False,
        )
        wire_raw = dashboard_wire.encode_payload(payload_raw)
        payload_anon = dashboard_payload.build_payload(
            records,
            sources=["opencode", "claude"],
            generated_at=datetime.combine(today, time(12, 0), tzinfo=tz),
            session_titles={},
            anonymize=True,
            include_quota=False,
        )
        wire_anon = dashboard_wire.encode_payload(payload_anon)
        cases = (
            ("offline", report_dashboard.render_dashboard(wire_raw, live={"enabled": False, "interval": 0}, demo=False, language="en")),
            ("demo", report_dashboard.render_dashboard(wire_raw, live={"enabled": False, "interval": 0}, demo=True, language="en")),
            ("anonymize_live", report_dashboard.render_dashboard(wire_anon, live={"enabled": True, "interval": 300}, demo=False, language="en")),
        )
        for name, html in cases:
            with self.subTest(gate=name):
                ctx = self._browser.new_context(viewport={"width": 1280, "height": 900})
                page = ctx.new_page()
                page.set_default_timeout(5000)
                try:
                    page.route("**/*", lambda route: route.abort())
                    page.route("http://127.0.0.1:8768/", lambda r: r.fulfill(status=200, content_type="text/html; charset=utf-8", body=html))
                    page.goto("http://127.0.0.1:8768/", wait_until="domcontentloaded")
                    page.evaluate("openCostEditor()")
                    page.wait_for_selector("#cost-editor-list .cost-ed-row")
                    self.assertEqual(page.locator(".cost-ed-cli-actions").count(), 0, name)
                    self.assertEqual(page.locator("button[data-cost-cli-save]").count(), 0, name)
                    self.assertEqual(page.locator("button[data-cost-cli-free]").count(), 0, name)
                    self.assertEqual(page.locator("button[data-cost-cli-remove]").count(), 0, name)
                finally:
                    ctx.close()

    def test_live_cost_modal_disables_cli_buttons_during_catalog_refresh(self):
        import os
        import threading
        from tokens_cli import live_dashboard

        today = date.today()
        tz = timezone.utc

        def _rec(src, model, inp, out):
            return {
                "source": src,
                "model": model,
                "ts": datetime.combine(today, time(10, 0), tzinfo=tz).isoformat(),
                "date": today.isoformat(),
                "input": inp,
                "output": out,
                "cache_read": 0,
                "cache_write": 0,
                "total": inp + out,
                "cwd": "/tmp/demo-refresh-lock",
                "session": f"sess-{src}-{model}",
                "billing": {
                    "v": 1,
                    "present": {"input": True, "output": True, "cache_read": True, "cache_write": True, "thoughts": False},
                    "raw": {"input": inp, "output": out, "cache_read": 0, "cache_write": 0, "thoughts": 0},
                    "parts": [inp, out, 0, 0, 0],
                    "uncertain": False,
                    "reasons": [],
                },
            }

        records = [
            _rec("opencode", "refresh-lock-model", 1_000_000, 100_000),
            _rec("claude", "refresh-lock-override", 500_000, 50_000),
        ]

        with tempfile.TemporaryDirectory() as tmp:
            ov_path = Path(tmp) / pricing_overrides.CACHE_NAME
            pricing_overrides.set_override(
                "refresh-lock-override",
                input_rate="1",
                output_rate="4",
                cache_dir=tmp,
            )
            with mock.patch.dict(
                os.environ,
                {
                    pricing_overrides.ENV_OVERRIDES_FILE: str(ov_path),
                    pricing_catalog.ENV_OFFLINE: "1",
                },
                clear=False,
            ):
                dashboard = live_dashboard.LiveDashboard(["opencode", "claude"], use_cache=False)
                with mock.patch.object(dashboard, "_file_signature", return_value=(("f", 1, 1),)), \
                        mock.patch.object(live_dashboard.tasks_module, "refresh_signature", return_value=()), \
                        mock.patch.object(live_dashboard.readers, "read_all", return_value=records):
                    dashboard.refresh(force=True)
                dashboard.start = lambda _interval: None
                dashboard.stop = lambda timeout=None: None
                server = live_dashboard.LiveDashboardServer(0, dashboard, 300.0)
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                host, port = server.server_address
                base_url = f"http://{host}:{port}/"
                ctx = self._browser.new_context(viewport={"width": 1280, "height": 900})
                page = ctx.new_page()
                page.set_default_timeout(5000)
                try:
                    page.goto(base_url, wait_until="domcontentloaded")
                    page.wait_for_selector("#bento-model-rows .model-item")

                    page.evaluate("openCostEditor()")
                    page.wait_for_selector("#cost-editor-list .cost-ed-row")

                    row = page.locator("#cost-editor-list .cost-ed-row", has_text="refresh-lock-model").first
                    free_btn = row.locator("button[data-cost-cli-free]")
                    save_btn = row.locator("button[data-cost-cli-save]")
                    ov_row = page.locator("#cost-editor-list .cost-ed-row", has_text="refresh-lock-override").first
                    rm_btn = ov_row.locator("button[data-cost-cli-remove]")

                    # Initially all CLI buttons are enabled
                    self.assertFalse(free_btn.is_disabled())
                    self.assertFalse(save_btn.is_disabled())
                    self.assertFalse(rm_btn.is_disabled())

                    # Pause the in-flight POST /api/pricing/refresh (mirroring the PR #21 gate pattern)
                    page.evaluate(
                        """() => {
                            const origFetch = window.fetch.bind(window);
                            let release = null;
                            const gate = {
                                paused: false,
                                release() {
                                    if (release) {
                                        const fn = release;
                                        release = null;
                                        fn();
                                    }
                                },
                                restore() {
                                    window.fetch = origFetch;
                                    delete window.__pricingRefreshGate;
                                },
                            };
                            window.__pricingRefreshGate = gate;
                            window.fetch = function(input, init) {
                                const url = typeof input === "string"
                                    ? input
                                    : (input && input.url) || String(input);
                                const method = ((init && init.method) || (input && input.method) || "GET").toUpperCase();
                                if (method === "POST" && url.includes("/api/pricing/refresh") && !gate.paused) {
                                    gate.paused = true;
                                    return new Promise((resolve) => {
                                        release = resolve;
                                    }).then(() => origFetch(input, init));
                                }
                                return origFetch(input, init);
                            };
                        }"""
                    )
                    try:
                        # Trigger catalog refresh while #cost-modal is open
                        page.evaluate("() => { window.__refreshPromise = window.__pricingUi.fetchCatalog({force: true}); }")
                        page.wait_for_function(
                            "() => !!(window.__pricingRefreshGate && window.__pricingRefreshGate.paused)"
                        )
                        self.assertTrue(page.evaluate("window.__pricingUi.getState().inFlight"))
                        self.assertTrue(free_btn.is_disabled())
                        self.assertTrue(save_btn.is_disabled())
                        self.assertTrue(rm_btn.is_disabled())
                    finally:
                        page.evaluate(
                            """() => {
                                const gate = window.__pricingRefreshGate;
                                if (gate) {
                                    gate.restore();
                                    gate.release();
                                }
                            }"""
                        )

                    # Once refresh finishes, row CLI buttons re-enable symmetrically
                    page.wait_for_function("() => !window.__pricingUi.getState().inFlight")
                    self.assertFalse(free_btn.is_disabled())
                    self.assertFalse(save_btn.is_disabled())
                    self.assertFalse(rm_btn.is_disabled())
                finally:
                    ctx.close()
                    server.shutdown()
                    server.server_close()
                    thread.join(5)


if __name__ == "__main__":
    unittest.main()
