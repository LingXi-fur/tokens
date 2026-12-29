"""Node-guarded tests for the shared cost core (dashboard_assets/cost_core.js).

The core is the single source of cost math shared by the production dashboard
(thin wrappers in dashboard.js) and the world prototype. These tests run the
classic-script IIFE under Node's vm with no DOM/storage/DATA: they pin the
public CostCore API, the pure-compute contracts (BigInt accumulation beyond
2^53, uncertain rows never billed, pending vs free-zero, whole-entry override
priority, non-USD reference blocking, hidden models, unknown schema,
total_incomplete, half-up rounding inputs, days/models scoping, invalid-row
accounting) and the sanitize/parse helpers. Python-side tests pin the asset
assembly order (cost_core.js concatenated before dashboard.js inside the single
<script>) so production cannot silently ship without the shared core.
"""
from tests import _hermetic  # noqa: F401

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
CORE = SRC / "tokens_cli" / "dashboard_assets" / "cost_core.js"
DASHBOARD = SRC / "tokens_cli" / "dashboard_assets" / "dashboard.js"

import sys
sys.path.insert(0, str(SRC))

from tokens_cli import report_dashboard  # noqa: E402

HAVE_NODE = shutil.which("node") is not None
requires_node = unittest.skipUnless(HAVE_NODE, "Node.js is required for cost core contract tests")


def cost_block(rows, models, total_incomplete=None, schema=1):
    block = {
        "schema": schema,
        "components": ["input", "output", "cache_read", "cache_write", "thoughts"],
        "models": models,
        "rows": rows,
    }
    if total_incomplete is not None:
        block["total_incomplete"] = total_incomplete
    return block


def model(name, identity=None, source="synthetic", hidden=False):
    return {"source": source, "model": name, "identity": identity or name, "hidden": hidden}


USD = {"v": 1, "currency": "USD", "reference": True, "prices": {}}


def with_prices(currency="USD", reference=True, **entries):
    return {"v": 1, "currency": currency, "reference": reference, "prices": entries}


KEY = '["synthetic","model-a"]'
REF_KEY = '["openai","gpt-6.1-sol"]'

CASES = [
    # (name, cost, days, identities, config)
    ("bigint-beyond-2-53",
     # per-row values stay JS safe ints (2^53-1); BigInt exactness kicks in across rows
     cost_block([
         ["2026-07-01", 0, [9007199254740991, 9007199254740991, 0, 0, 0], 9007199254740991, 3, False],
         ["2026-07-02", 0, [9007199254740991, 0, 0, 0, 0], 9007199254740991, 2, False],
     ], [model("gpt-6.1-sol", "m", "openai")]),
     ["2026-07-01", "2026-07-02"], ["m"], USD),
    ("uncertain-rows-never-billed",
     cost_block([
         ["2026-07-01", 0, [1000, 1000, 0, 0, 0], 2000, 2, True],
         ["2026-07-01", 0, [1000, 0, 0, 0, 0], 1000, 1, False],
     ], [model("model-a")]),
     ["2026-07-01"], ["model-a"],
     with_prices(**{KEY: {"rates": ["1", "1", "1", "1", "1"], "note": ""}})),
    ("free-zero-is-priced",
     cost_block([["2026-07-01", 0, [100, 100, 0, 0, 0], 200, 1, False]], [model("model-a")]),
     ["2026-07-01"], ["model-a"],
     with_prices(**{KEY: {"rates": ["0", "0", "0", "0", "0"], "note": ""}})),
    ("pending-empty-rate",
     cost_block([["2026-07-01", 0, [100, 100, 0, 0, 0], 200, 1, False]], [model("model-a")]),
     ["2026-07-01"], ["model-a"],
     with_prices(**{KEY: {"rates": ["1", "", "", "", ""], "note": ""}})),
    ("override-beats-reference",
     cost_block([["2026-07-01", 0, [1000000, 0, 0, 0, 0], 1000000, 1, False]],
                [model("gpt-6.1-sol", "m", "openai")]),
     ["2026-07-01"], ["m"],
     with_prices(**{REF_KEY: {"rates": ["3.5", "7.25", "0.5", "1", ""], "note": "team"}})),
    ("reference-active-usd",
     cost_block([["2026-07-01", 0, [1000000, 1000000, 0, 0, 0], 2000000, 1, False]],
                [model("gpt-6.1-sol", "m", "openai")]),
     ["2026-07-01"], ["m"], USD),
    ("non-usd-blocks-reference",
     cost_block([["2026-07-01", 0, [1000000, 0, 0, 0, 0], 1000000, 1, False]],
                [model("gpt-6.1-sol", "m", "openai")]),
     ["2026-07-01"], ["m"],
     with_prices(currency="CNY")),
    ("hidden-model-never-priced",
     cost_block([["2026-07-01", 0, [100, 100, 0, 0, 0], 200, 1, False]], [model("model-a", hidden=True)]),
     ["2026-07-01"], ["model-a"], USD),
    ("unknown-schema-unsupported",
     cost_block([["2026-07-01", 0, [1, 1, 0, 0, 0], 2, 1, False]], [model("model-a")], schema=2),
     ["2026-07-01"], ["model-a"], USD),
    ("total-incomplete-blocks-full-estimate",
     cost_block([["2026-07-01", 0, [1000000, 0, 0, 0, 0], 1000000, 1, False]],
                [model("gpt-6.1-sol", "m", "openai")], total_incomplete=True),
     ["2026-07-01"], ["m"], USD),
    ("rounding-input-boundaries",
     cost_block([
         ["2026-07-01", 0, [5000000000, 0, 0, 0, 0], 5000000000, 1, False],   # scaled 5e9  -> $0.005
         ["2026-07-01", 1, [4999999999, 0, 0, 0, 0], 4999999999, 1, False],  # scaled <5e9 -> <$0.005
     ], [model("round-a"), model("round-b")]),
     ["2026-07-01"], ["round-a", "round-b"],
     with_prices(
         **{'["synthetic","round-a"]': {"rates": ["0.000001", "", "", "", ""], "note": ""},
            '["synthetic","round-b"]': {"rates": ["0.000001", "", "", "", ""], "note": ""}})),
    ("day-and-model-scope",
     cost_block([
         ["2026-07-02", 0, [9000000, 0, 0, 0, 0], 9000000, 1, False],
         ["2026-07-01", 1, [9000000, 0, 0, 0, 0], 9000000, 1, False],
         ["2026-07-01", 0, [2500000, 0, 0, 0, 0], 2500000, 1, False],
     ], [model("gpt-6.1-sol", "in", "openai"), model("gpt-6.1-sol", "out", "openai")]),
     ["2026-07-01"], ["in"], USD),
     ("invalid-rows-counted-as-unknown",
      cost_block([
          ["2026-07-01", 0],
          ["2026/07/01", 0, [1, 1, 0, 0, 0], 2, 1, False],
          ["2026-07-01", 99, [1, 1, 0, 0, 0], 2, 1, False],
          ["2026-07-01", 0, [1, 1, 0, 0, 0], 2, 1.5, False],
          ["2026-07-01", 0, [1000000, 0, 0, 0, 0], 1000000, 2, False],
      ], [model("gpt-6.1-sol", "m", "openai")]),
      ["2026-07-01"], ["m"], USD),
    ("official-pricing-2026-11-15-google-openai-anthropic",
     cost_block([
         ["2026-11-15", 0, [1000000, 1000000, 1000000, 0, 500000], 3500000, 1, False],
         ["2026-11-15", 1, [1000000, 1000000, 1000000, 0, 500000], 3500000, 1, False],
         ["2026-11-15", 2, [1000000, 1000000, 1000000, 0, 0], 3000000, 1, False],
         ["2026-11-15", 3, [1000000, 1000000, 1000000, 1000000, 0], 4000000, 1, False],
     ], [
         model("gemini-2.5-pro", "gpro", "gemini"),
         model("gemini-4-hydrogen", "ghyd", "antigravity"),
         model("gpt-5.3-codex", "codex53", "codex"),
         model("claude-fable-5-1", "fable", "claude"),
     ]),
     ["2026-11-15"], ["gpro", "ghyd", "codex53", "fable"], USD),
     ("unpriced-internal-models-stay-pending",
      cost_block([
          ["2026-11-15", 0, [1000000, 500000, 0, 0, 0], 1500000, 1, False],
          ["2026-11-15", 1, [1000000, 500000, 0, 0, 0], 1500000, 1, False],
          ["2026-11-15", 2, [1000000, 500000, 0, 0, 0], 1500000, 1, False],
          ["2026-11-18", 3, [1000000, 500000, 0, 0, 0], 1500000, 1, False],
          ["2026-11-18", 4, [1000000, 500000, 0, 0, 0], 1500000, 1, False],
          ["2026-11-18", 5, [1000000, 500000, 0, 0, 0], 2000000, 1, False],
      ], [
          model("gemini-4-argon-trial", "argon", "antigravity"),
          model("gemini-3.8-flash-n", "flashn", "antigravity"),
          model("codex-auto-review", "autorev", "codex"),
          model("gpt-reserve", "reserve", "codex"),
          model("codex-unknown", "unknown", "codex"),
          model("gemini-3-pro-preview", "g3pro", "gemini"),
      ]),
      ["2026-11-15", "2026-11-18"], ["argon", "flashn", "autorev", "reserve", "unknown", "g3pro"], USD),
    ("antigravity-claude-alias",
      cost_block([
          ["2026-11-19", 0, [1000000, 1000000, 0, 0, 0], 2000000, 1, False],
      ], [model("claude-opus-5-5-medium", "opusm", "antigravity")]),
      ["2026-11-19"], ["opusm"], USD),
    ("antigravity-claude-sonnet-alias",
      cost_block([
          ["2026-12-25", 0, [1000000, 1000000, 0, 0, 0], 2000000, 1, False],
      ], [model("claude-sonnet-5-5-high", "sonneth", "antigravity")]),
      ["2026-12-25"], ["sonneth"], USD),
    ("antigravity-claude-unknown-tier",
      cost_block([
          ["2026-11-19", 0, [1000000, 1000000, 0, 0, 0], 2000000, 1, False],
      ], [model("claude-opus-5-5-max", "opusx", "antigravity")]),
      ["2026-11-19"], ["opusx"], USD),
    ("official-pricing-2026-11-18-deepseek-and-gpt62sol",
     cost_block([
         ["2026-11-18", 0, [1000000, 1000000, 1000000, 0, 500000], 3500000, 1, False],
         ["2026-11-18", 1, [1000000, 1000000, 1000000, 0, 500000], 3500000, 1, False],
         ["2026-11-18", 2, [1000000, 1000000, 1000000, 1000000, 0], 4000000, 1, False],
     ], [
         model("deepseek-v4.1-flash", "dsv41", "opencode"),
         model("deepseek-v4-pro", "dsv4pro", "opencode"),
         model("gpt-6.2-sol", "gpt62", "codex"),
     ]),
     ["2026-11-18"], ["dsv41", "dsv4pro", "gpt62"], USD),
    ("official-pricing-2026-11-19-glm-gemini",
     cost_block([
         ["2026-11-19", 0, [1000000, 1000000, 1000000, 0, 500000], 3500000, 1, False],
         ["2026-11-19", 1, [1000000, 1000000, 1000000, 1000000, 0], 4000000, 1, False],
         ["2026-11-19", 2, [2000000, 1000000, 0, 0, 0], 3000000, 1, False],
         ["2026-11-19", 3, [1000000, 1000000, 1000000, 0, 0], 3000000, 1, False],
         ["2026-11-19", 4, [1000000, 1000000, 1000000, 0, 0], 3000000, 1, False],
         ["2026-11-19", 5, [1000000, 1000000, 1000000, 0, 500000], 3500000, 1, False],
     ], [
         model("glm-5.3", "glm53oc", "opencode"),
         model("glm-5.3-flashx", "glmfx", "claude"),
         model("glm-5", "glm5", "opencode"),
         model("zhipu/glm-5.1", "zglm51", "claude"),
         model("gemini-4-neon", "neon", "antigravity"),
         model("gemini-3-flash-preview", "g3flash", "gemini"),
     ]),
     ["2026-11-19"], ["glm53oc", "glmfx", "glm5", "zglm51", "neon", "g3flash"], USD),
]

# 2026-11-19 对照官网核对的 GLM / Gemini 条目（USD／百万 token；顺序同 COST_PARTS）。
GLM_GEMINI_2026_11_19 = {
    "glm-5.3": ["1.40", "4.40", "0.26", "0", "4.40"],
    "glm-5.3-flash": ["0.15", "0.50", "0.03", "0", "0.50"],
    "glm-5.3-flashx": ["0.37", "1.25", "0.075", "0", "1.25"],
    "glm-5.2": ["1.40", "4.40", "0.26", "0", "4.40"],
    "glm-5.1": ["1.40", "4.40", "0.26", "0", "4.40"],
    "glm-5": ["1", "3.20", "0.20", "0", "3.20"],
    "zhipu/glm-5.3": ["1.40", "4.40", "0.26", "0", "4.40"],
    "zhipu/glm-5.3-flash": ["0.15", "0.50", "0.03", "0", "0.50"],
    "zhipu/glm-5.3-flashx": ["0.37", "1.25", "0.075", "0", "1.25"],
    "zhipu/glm-5.2": ["1.40", "4.40", "0.26", "0", "4.40"],
    "zhipu/glm-5.1": ["1.40", "4.40", "0.26", "0", "4.40"],
    "zhipu/glm-5": ["1", "3.20", "0.20", "0", "3.20"],
    "gemini-4-neon": ["3", "15", "0.15", "", "15"],
    "gemini-4-hydrogen": ["1.50", "7.50", "0.075", "", "7.50"],
    # 2026-12-11 复核：官网称 2026-12-01 起路由至 gemini-3.8-flash 并按其计价；表内单价不分日期，
    # 本机该模型记录全部早于 2026-12-01，故保留路由前原价。
    "gemini-2.5-pro": ["1.25", "10", "0.125", "", "10"],
    "gemini-2.5-flash": ["0.30", "2.50", "0.03", "", "2.50"],
    "gemini-3-flash-preview": ["0.50", "3", "0.05", "", "3"],
}
# 2026-12-02 对照 Z.ai 官网核对的 GLM-5.4 条目（USD／百万 token；顺序同 COST_PARTS）。
GLM_5_4_2026_12_02 = {
    "glm-5.4": ["1.40", "4.40", "0.26", "0", "4.40"],
    "zhipu/glm-5.4": ["1.40", "4.40", "0.26", "0", "4.40"],
}
# 2026-12-15 对照 StepFun 国际站美元价核对的 step-5 条目（USD／百万 token；顺序同 COST_PARTS）。
STEP_5_2026_12_15 = {
    "step-5": ["1", "2.70", "0.10", "", "2.70"],
}
# 2026-12-24 / 2026-12-25 对照官网核对的新增与推理单价更新条目。
OFFICIAL_2026_12_24_25 = {
    "gpt-6.3-astra": ("openai", "2026-12-25", ["8", "40", "0.40", "10", ""]),
    "gpt-5.4": ("openai", "2026-12-24", ["2.50", "15", "0.25", "", ""]),
    "gemini-4-carbon": ("google", "2026-12-25", ["4", "20", "0.20", "", "20"]),
    "gpt-6-luna": ("openai", "2026-12-24", ["0.10", "0.50", "0.01", "0.125", "0.50"]),
}
# 官网未列出的精确名：保持待定价，不得出现在参考表里。
UNLISTED_GEMINI = [
    "gemini-3-pro-preview",
    "gemini-3.8-flash-n",
    "gemini-4-argon-trial",
    "gemini-4-hydrogen-tiered-high",
]

VIEW_KEYS = ["supported", "currency", "referenceCount", "totalIncomplete", "entries",
             "subtotal", "anyPriced", "fullEstimate", "pricedCount", "pendingCount",
             "pendingTokens", "totalCalls", "totalTokens", "unknownCalls", "unknownTokens",
             "invalidRows", "hasCacheWrite", "maxCost"]
ENTRY_KEYS = ["key", "model", "partSums", "activeParts", "rates", "rateTexts",
              "costScaled", "fullPriced", "hidden", "calls", "tokens", "note", "reference"]

NODE_RUNNER = r'''
const fs=require('fs');
const vm=require('vm');
const ctx={};
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(process.argv[2],'utf8'),ctx,{filename:'cost_core.js'});
const Core=ctx.CostCore;
const out={api:{},views:{},helpers:{},shape:{}};
for(const k of ['parts','reference','defaultConfig','sanitizeConfig','parseRate','modelKey','effectivePrice','moneyText','moneyExact','compute','cacheSavings','sanitizeEntryRates','referenceFor'])
  out.api[k]=typeof Core[k];
const bi=(k,v)=>typeof v==='bigint'?'BigInt:'+v.toString():v;
const cases=JSON.parse(fs.readFileSync(process.argv[3],'utf8'));
for(const c of cases){
  try{
    const view=Core.compute(c.cost,{days:new Set(c.days),models:new Set(c.identities),config:c.config});
    out.views[c.name]=JSON.parse(JSON.stringify(view,bi));
  }catch(e){out.views[c.name]={threw:String(e&&e.message)};}
}
const refView=out.views['reference-active-usd'];
out.shape.view=Object.keys(refView);
out.shape.entry=Object.keys(refView.entries[0]);
out.helpers.parseRate=[
  JSON.stringify(Core.parseRate('2.5'),bi),
  JSON.stringify(Core.parseRate('x')),
  JSON.stringify(Core.parseRate('')),
  JSON.stringify(Core.parseRate('0.1234567')),
  JSON.stringify(Core.parseRate('1000000000000000.000001'))
];
out.helpers.moneyText=[
  Core.moneyText(0n,'USD',false),
  Core.moneyText(5n,'USD',true),
  Core.moneyText(1499999999999n,'USD',false),
  Core.moneyText(500000000000n,'CNY',false),
  Core.moneyText(123456789012345678n,'USD',false),
  Core.moneyText(4999999999n,'USD',false)
];
out.helpers.moneyExact=[
  Core.moneyExact(0n),
  Core.moneyExact(120000000000n),
  Core.moneyExact(123456789012n),
  Core.moneyExact(1n)
];
out.helpers.modelKey=Core.modelKey({source:'a"b',model:'c\\d'});
out.helpers.sanitizeEntryRates=[
  JSON.stringify(Core.sanitizeEntryRates(['1','','0.5','1','1'])),
  JSON.stringify(Core.sanitizeEntryRates(null)),
  JSON.stringify(Core.sanitizeEntryRates(['1','1'])),
  JSON.stringify(Core.sanitizeEntryRates(['1','x','1','1','1']))
];
out.helpers.sanitizeConfig=[
  JSON.stringify(Core.sanitizeConfig(null)),
  JSON.stringify(Core.sanitizeConfig({v:1,currency:'EUR',prices:{}})),
  JSON.stringify(Core.sanitizeConfig({v:1,currency:'USD',prices:{'["a","b"]':{rates:['1','','x','1','1'],note:''}}})),
  JSON.stringify(Core.sanitizeConfig({v:1,currency:'USD',reference:'yes',prices:{}})),
  JSON.stringify(Core.sanitizeConfig({v:1,currency:'CNY',prices:{'["a","b"]':{rates:['1','','','',''],note:'x'.repeat(200)}}}))
];
out.helpers.effectivePrice=[
  JSON.stringify(Core.effectivePrice({source:'openai',model:'gpt-6.1-sol',hidden:false},{currency:'USD',reference:true,prices:{}}),bi),
  JSON.stringify(Core.effectivePrice({source:'openai',model:'gpt-6.1-sol',hidden:true},Core.defaultConfig()),bi),
  JSON.stringify(Core.effectivePrice({source:'openai',model:'nope',hidden:false},Core.defaultConfig()),bi),
  JSON.stringify(Core.effectivePrice({source:'synthetic',model:'a',hidden:false},{currency:'USD',reference:true,prices:{'["synthetic","a"]':{rates:['1','','','',''],note:'n'}}}),bi)
];
out.helpers.defaultConfig=JSON.stringify(Core.defaultConfig());
out.helpers.referenceDate=Core.reference.date;
out.helpers.referenceVendors=Object.keys(Core.reference.vendors).join(',');
out.helpers.parts=JSON.stringify(Core.parts);
out.helpers.referenceTable=JSON.stringify(Core.reference);
out.helpers.version=Core.VERSION;
process.stdout.write(JSON.stringify(out));
'''


class CostCoreAssetAssemblyTests(unittest.TestCase):
    """Asset-loading contract: the shared core is shipped and loaded first."""

    def test_cost_core_asset_exists_and_is_classic_script(self):
        text = CORE.read_text(encoding="utf-8")
        self.assertGreater(CORE.stat().st_size, 1000)
        self.assertIn("(function(global){", text)
        self.assertIn("global.CostCore={", text)
        self.assertNotIn("module.exports", text)
        self.assertNotIn("export ", text)
        # no storage access (the header comment names localStorage only as an excluded dep)
        self.assertNotIn("localStorage.", text)
        self.assertNotIn("localStorage[", text)

    def test_template_concatenates_core_before_dashboard(self):
        template = report_dashboard._TEMPLATE
        core_pos = template.find("global.CostCore={")
        wrap_pos = template.find("function costComputeView")
        self.assertGreater(core_pos, 0, "cost_core.js missing from assembled template")
        self.assertGreater(wrap_pos, core_pos, "cost_core.js must be concatenated before dashboard.js")
        self.assertNotIn("__SCRIPT__", template)
        self.assertNotIn("__STYLE__", template)

    def test_dashboard_keeps_thin_wrappers_and_expands_scope_itself(self):
        script = DASHBOARD.read_text(encoding="utf-8")
        self.assertIn("function costComputeView", script)
        self.assertIn("CostCore.compute(DATA.cost,{days,models:state.models,config:costPrices,catalog:DATA.pricing_catalog})", script)
        for name in ("costParseRate", "costSanitizeEntryRates", "costSanitizeConfig",
                     "costDefaultConfig", "costMoneyText", "costExactMoney",
                     "costModelKey", "costReferenceFor", "costEffectivePrice",
                     "costCacheSavings"):
            self.assertIn("function " + name + "(", script)
        # storage keys and memo stay in the production shell, not the core
        self.assertIn("tk-cost-v1", script)

    def test_assets_contain_no_closing_script_tag(self):
        for path in (CORE, DASHBOARD):
            self.assertNotIn("</script", path.read_text(encoding="utf-8"))

    def test_package_data_covers_core(self):
        text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        self.assertIn('"dashboard_assets/*.js"', text)


@requires_node
class CostCoreContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cases = [
            {"name": name, "cost": cost, "days": days, "identities": identities, "config": config}
            for name, cost, days, identities, config in CASES
        ]
        cls._tmp = tempfile.TemporaryDirectory()
        cases_path = Path(cls._tmp.name) / "cases.json"
        cases_path.write_text(json.dumps(cases), encoding="utf-8")
        runner_path = Path(cls._tmp.name) / "runner.js"
        runner_path.write_text(NODE_RUNNER, encoding="utf-8")
        proc = subprocess.run(
            ["node", str(runner_path), str(CORE), str(cases_path)],
            capture_output=True, text=True, encoding="utf-8", check=True,
        )
        cls.result = json.loads(proc.stdout)

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def test_api_surface(self):
        expected = {k: "function" for k in
                    ("defaultConfig", "sanitizeConfig", "parseRate", "modelKey", "effectivePrice",
                     "moneyText", "moneyExact", "compute", "cacheSavings", "sanitizeEntryRates",
                     "referenceFor")}
        expected.update({"parts": "object", "reference": "object"})
        self.assertEqual(expected, self.result["api"])
        self.assertEqual(1, self.result["helpers"]["version"])

    def test_view_and_entry_shape_is_pinned(self):
        self.assertEqual(VIEW_KEYS, self.result["shape"]["view"])
        self.assertEqual(ENTRY_KEYS, self.result["shape"]["entry"])

    def test_parts_and_reference_are_frozen_values(self):
        self.assertEqual(["input", "output", "cache_read", "cache_write", "thoughts"],
                         json.loads(self.result["helpers"]["parts"]))
        self.assertEqual("2026-11-19", self.result["helpers"]["referenceDate"])
        self.assertEqual("anthropic,openai,google,deepseek,zai,moonshot,stepfun", self.result["helpers"]["referenceVendors"])

    def test_default_config(self):
        self.assertEqual({"v": 1, "currency": "USD", "reference": True, "prices": {}},
                         json.loads(self.result["helpers"]["defaultConfig"]))

    def test_bigint_accumulation_is_exact(self):
        view = self.result["views"]["bigint-beyond-2-53"]
        e = view["entries"][0]
        # 9007199254740991 + 9007199254740991 exceeds 2^53 and must stay exact
        self.assertEqual("BigInt:18014398509481982", e["partSums"][0])
        self.assertEqual("BigInt:9007199254740991", e["partSums"][1])
        self.assertEqual("BigInt:18014398509481982", e["tokens"])
        self.assertEqual("BigInt:5", e["calls"])
        # 18014398509481982*2e6 + 9007199254740991*1e7 (gpt-6.1-sol in $2 / out $10)
        self.assertEqual("BigInt:126100789566373874000000", e["costScaled"])
        self.assertTrue(view["fullEstimate"])
        self.assertTrue(e["fullPriced"])

    def test_uncertain_rows_counted_unknown_and_not_billed(self):
        view = self.result["views"]["uncertain-rows-never-billed"]
        self.assertEqual("BigInt:2", view["unknownCalls"])
        self.assertEqual("BigInt:2000", view["unknownTokens"])
        e = view["entries"][0]
        self.assertEqual("BigInt:1000", e["partSums"][0])
        self.assertEqual("BigInt:1000000000", e["costScaled"])
        self.assertTrue(e["fullPriced"])
        self.assertFalse(view["fullEstimate"])

    def test_zero_rates_are_priced_not_pending(self):
        view = self.result["views"]["free-zero-is-priced"]
        e = view["entries"][0]
        self.assertTrue(e["fullPriced"])
        self.assertEqual("BigInt:0", e["costScaled"])
        self.assertEqual(1, view["pricedCount"])
        self.assertEqual(0, view["pendingCount"])
        self.assertTrue(view["anyPriced"])

    def test_empty_rate_on_active_part_is_pending(self):
        view = self.result["views"]["pending-empty-rate"]
        e = view["entries"][0]
        self.assertFalse(e["fullPriced"])
        self.assertEqual("BigInt:0", e["costScaled"])
        self.assertEqual(1, view["pendingCount"])
        self.assertEqual("BigInt:200", view["pendingTokens"])
        self.assertEqual(0, view["pricedCount"])
        self.assertFalse(view["anyPriced"])
        self.assertFalse(view["fullEstimate"])

    def test_override_takes_priority_over_reference(self):
        e = self.result["views"]["override-beats-reference"]["entries"][0]
        self.assertEqual("team", e["note"])
        self.assertIsNone(e["reference"])
        self.assertEqual("BigInt:3500000", e["rates"][0])
        self.assertEqual("BigInt:3500000000000", e["costScaled"])

    def test_reference_used_for_usd(self):
        view = self.result["views"]["reference-active-usd"]
        e = view["entries"][0]
        self.assertIsNotNone(e["reference"])
        self.assertEqual("openai", e["reference"]["vendor"])
        self.assertEqual("", e["note"])
        self.assertEqual("BigInt:2000000", e["rates"][0])
        self.assertEqual("BigInt:12000000000000", e["costScaled"])
        self.assertEqual(1, view["referenceCount"])

    def test_non_usd_currency_blocks_reference(self):
        view = self.result["views"]["non-usd-blocks-reference"]
        self.assertEqual("CNY", view["currency"])
        self.assertFalse(view["entries"][0]["fullPriced"])
        self.assertEqual(0, view["referenceCount"])

    def test_hidden_model_entry_is_never_priced(self):
        e = self.result["views"]["hidden-model-never-priced"]["entries"][0]
        self.assertTrue(e["hidden"])
        self.assertFalse(e["fullPriced"])
        self.assertEqual("", e["rateTexts"][0])

    def test_unknown_schema_is_unsupported(self):
        self.assertEqual({"supported": False}, self.result["views"]["unknown-schema-unsupported"])

    def test_total_incomplete_blocks_full_estimate(self):
        view = self.result["views"]["total-incomplete-blocks-full-estimate"]
        self.assertTrue(view["totalIncomplete"])
        self.assertFalse(view["fullEstimate"])
        self.assertTrue(view["anyPriced"])

    def test_rounding_input_boundaries_stay_exact(self):
        by_name = {e["model"]["model"]: e for e in self.result["views"]["rounding-input-boundaries"]["entries"]}
        self.assertEqual("BigInt:5000000000", by_name["round-a"]["costScaled"])
        self.assertEqual("BigInt:4999999999", by_name["round-b"]["costScaled"])
        # display rounding asserted in test_helpers: 5e9 scaled = $0.005 -> $0.01 (half-up)

    def test_day_and_model_scope_filter_rows(self):
        view = self.result["views"]["day-and-model-scope"]
        self.assertEqual(1, len(view["entries"]))
        e = view["entries"][0]
        self.assertEqual("in", e["model"]["identity"])
        self.assertEqual("BigInt:2500000", e["partSums"][0])
        self.assertEqual("BigInt:5000000000000", e["costScaled"])

    def test_invalid_rows_are_counted_not_dropped(self):
        view = self.result["views"]["invalid-rows-counted-as-unknown"]
        self.assertEqual(4, view["invalidRows"])
        self.assertEqual("BigInt:4", view["unknownCalls"])
        self.assertEqual("BigInt:6", view["unknownTokens"])
        self.assertEqual("BigInt:6", view["totalCalls"])
        self.assertFalse(view["fullEstimate"])
        e = view["entries"][0]
        self.assertEqual("BigInt:1000000", e["partSums"][0])
        self.assertEqual("BigInt:2000000000000", e["costScaled"])

    def test_parse_rate(self):
        got = self.result["helpers"]["parseRate"]
        self.assertEqual('{"ok":true,"scaled":"BigInt:2500000"}', got[0])
        self.assertEqual('{"ok":false}', got[1])
        self.assertEqual('{"ok":true,"empty":true}', got[2])
        self.assertEqual('{"ok":false}', got[3])  # 7 decimals
        self.assertEqual('{"ok":false}', got[4])  # above 1e9 cap

    def test_money_text(self):
        self.assertEqual(
            ["$0.00", "$<0.0001", "$1.50", "¥0.50", "$123,456.79", "$<0.01"],
            self.result["helpers"]["moneyText"],
        )

    def test_money_exact(self):
        self.assertEqual(["0", "0.12", "0.123456789012", "0.000000000001"],
                         self.result["helpers"]["moneyExact"])

    def test_model_key(self):
        self.assertEqual('["a\\"b","c\\\\d"]', self.result["helpers"]["modelKey"])

    def test_sanitize_entry_rates(self):
        got = self.result["helpers"]["sanitizeEntryRates"]
        self.assertEqual('["1","","0.5","1","1"]', got[0])
        self.assertEqual("null", got[1])   # not an array / wrong length
        self.assertEqual("null", got[2])   # wrong length
        self.assertEqual("null", got[3])   # invalid rate string

    def test_sanitize_config(self):
        got = [json.loads(x) for x in self.result["helpers"]["sanitizeConfig"]]
        self.assertEqual([None, None, None, None], got[:4])
        cn = got[4]
        self.assertEqual(1, cn["v"])
        self.assertEqual("CNY", cn["currency"])
        self.assertEqual(False, cn["reference"])
        entry = cn["prices"]['["a","b"]']
        self.assertEqual(["1", "", "", "", ""], entry["rates"])
        self.assertEqual(120, len(entry["note"]))  # long note truncated

    def test_effective_price(self):
        got = [json.loads(x) for x in self.result["helpers"]["effectivePrice"]]
        self.assertEqual(["2", "10", "0.10", "2.50", ""], got[0]["entry"]["rates"])
        self.assertEqual("", got[0]["entry"]["note"])
        self.assertEqual("openai", got[0]["reference"]["vendor"])
        self.assertEqual({"entry": None, "reference": None}, got[1])  # hidden
        self.assertEqual({"entry": None, "reference": None}, got[2])  # unknown model
        self.assertEqual("n", got[3]["entry"]["note"])
        self.assertIsNone(got[3]["reference"])  # explicit entry beats reference

    def test_official_pricing_2026_11_15(self):
        view = self.result["views"]["official-pricing-2026-11-15-google-openai-anthropic"]
        self.assertEqual(4, view["pricedCount"])
        self.assertEqual(0, view["pendingCount"])
        self.assertTrue(view["fullEstimate"])
        by_id = {e["model"]["identity"]: e for e in view["entries"]}
        # gemini-2.5-pro: 1.25 + 10 + 0.125 + 0.5*10 = $16.375（保留路由前原价）
        self.assertEqual("BigInt:16375000000000", by_id["gpro"]["costScaled"])
        self.assertEqual("google", by_id["gpro"]["reference"]["vendor"])
        self.assertEqual("2026-11-19", by_id["gpro"]["reference"]["date"])
        # gemini-4-hydrogen: 1.50 + 7.50 + 0.075 + 0.5*7.50 = $12.825（官网未单列缓存写）
        self.assertEqual("BigInt:12825000000000", by_id["ghyd"]["costScaled"])
        self.assertEqual("google", by_id["ghyd"]["reference"]["vendor"])
        # gpt-5.3-codex: 1.75 + 14 + 0.175 = $15.925
        self.assertEqual("BigInt:15925000000000", by_id["codex53"]["costScaled"])
        self.assertEqual("openai", by_id["codex53"]["reference"]["vendor"])
        # claude-fable-5-1: 10 + 50 + 0.25 + 12.50 = $72.75
        self.assertEqual("BigInt:72750000000000", by_id["fable"]["costScaled"])
        self.assertEqual("anthropic", by_id["fable"]["reference"]["vendor"])

    def test_unpriced_internal_models_stay_pending(self):
        view = self.result["views"]["unpriced-internal-models-stay-pending"]
        self.assertEqual(0, view["pricedCount"])
        self.assertEqual(6, view["pendingCount"])
        self.assertNotEqual("BigInt:0", view["pendingTokens"])
        self.assertFalse(view["anyPriced"])
        self.assertFalse(view["fullEstimate"])
        for entry in view["entries"]:
            self.assertIsNone(entry["reference"])

    def test_antigravity_claude_alias_is_exact_and_priced(self):
        view = self.result["views"]["antigravity-claude-alias"]
        self.assertEqual(1, view["pricedCount"])
        self.assertEqual(0, view["pendingCount"])
        entry = view["entries"][0]
        self.assertEqual("claude-opus-5-5-medium", entry["model"]["model"])
        self.assertEqual("claude-opus-5.5", entry["reference"]["alias"])
        self.assertEqual("anthropic", entry["reference"]["vendor"])
        self.assertEqual("Antigravity 名称，按 Claude Opus 5.5 官方价估算",
                         entry["reference"]["tier"])
        # $4/M input + $20/M output = $24.
        self.assertEqual("BigInt:24000000000000", entry["costScaled"])
        unknown = self.result["views"]["antigravity-claude-unknown-tier"]
        self.assertEqual(0, unknown["pricedCount"])
        self.assertEqual(1, unknown["pendingCount"])
        self.assertIsNone(unknown["entries"][0]["reference"])

    def test_antigravity_claude_sonnet_alias_is_exact_and_priced(self):
        view = self.result["views"]["antigravity-claude-sonnet-alias"]
        self.assertEqual(1, view["pricedCount"])
        self.assertEqual(0, view["pendingCount"])
        entry = view["entries"][0]
        self.assertEqual("claude-sonnet-5-5-high", entry["model"]["model"])
        self.assertEqual("claude-sonnet-5.5", entry["reference"]["alias"])
        self.assertEqual("anthropic", entry["reference"]["vendor"])
        self.assertEqual("Antigravity 名称，按 Claude Sonnet 5.5 官方价估算",
                         entry["reference"]["tier"])
        # $2/M input + $10/M output = $12.
        self.assertEqual("BigInt:12000000000000", entry["costScaled"])

    def test_official_pricing_2026_12_24_25_and_docs_sync(self):
        table = json.loads(self.result["helpers"]["referenceTable"])
        for name, (vendor, date, rates) in OFFICIAL_2026_12_24_25.items():
            entry = table["prices"][name]
            self.assertEqual(vendor, entry["vendor"], name)
            self.assertEqual(date, entry["date"], name)
            self.assertEqual(rates, entry["rates"], name)
        docs_pricing = json.loads((ROOT / "docs" / "pricing.json").read_text(encoding="utf-8"))
        self.assertEqual(set(table["prices"]), set(docs_pricing["prices"]))
        for name, entry in table["prices"].items():
            self.assertEqual(entry["rates"], docs_pricing["prices"][name]["rates"], name)
            self.assertEqual(entry["vendor"], docs_pricing["prices"][name]["vendor"], name)
            expected_date = entry.get("date") or table["vendors"][entry["vendor"]]["date"]
            self.assertEqual(expected_date, docs_pricing["prices"][name]["date"], name)

    def test_official_pricing_2026_11_18_deepseek_and_gpt62sol(self):
        view = self.result["views"]["official-pricing-2026-11-18-deepseek-and-gpt62sol"]
        self.assertEqual(3, view["pricedCount"])
        self.assertEqual(0, view["pendingCount"])
        self.assertTrue(view["fullEstimate"])
        by_id = {e["model"]["identity"]: e for e in view["entries"]}
        # deepseek-v4.1-flash: 0.30 + 1.20 + 0.006 + 0.5*1.20 = $2.106
        self.assertEqual("BigInt:2106000000000", by_id["dsv41"]["costScaled"])
        self.assertEqual("deepseek", by_id["dsv41"]["reference"]["vendor"])
        self.assertEqual("2026-11-18", by_id["dsv41"]["reference"]["date"])
        self.assertEqual("", by_id["dsv41"]["rateTexts"][3])  # cache_write unpublished
        self.assertEqual("1.20", by_id["dsv41"]["rateTexts"][4])  # thoughts == output
        # deepseek-v4-pro: 1.32 + 3.96 + 0.044 + 0.5*3.96 = $7.304
        self.assertEqual("BigInt:7304000000000", by_id["dsv4pro"]["costScaled"])
        self.assertEqual("deepseek", by_id["dsv4pro"]["reference"]["vendor"])
        self.assertEqual("3.96", by_id["dsv4pro"]["rateTexts"][4])  # thoughts == output
        # gpt-6.2-sol: 2 + 10 + 0.10 + 2.50 = $14.60
        self.assertEqual("BigInt:14600000000000", by_id["gpt62"]["costScaled"])
        self.assertEqual("openai", by_id["gpt62"]["reference"]["vendor"])
        self.assertEqual("2026-11-18", by_id["gpt62"]["reference"]["date"])

    def test_glm_gemini_reference_entries_match_official_2026_11_19(self):
        table = json.loads(self.result["helpers"]["referenceTable"])
        self.assertEqual("https://docs.z.ai/guides/overview/pricing", table["vendors"]["zai"]["url"])
        self.assertEqual("https://aistudio.google.com/docs/pricing", table["vendors"]["google"]["url"])
        self.assertEqual("2026-11-19", table["vendors"]["zai"]["date"])
        self.assertEqual("2026-12-11", table["vendors"]["google"]["date"])
        for name, rates in GLM_GEMINI_2026_11_19.items():
            entry = table["prices"][name]
            self.assertEqual(rates, entry["rates"], name)
            self.assertEqual("2026-11-19", entry["date"], name)
            # 格式：5 个分量，每个都是 '' 或合法十进制价（与 costParseRate 同口径）
            self.assertEqual(5, len(entry["rates"]), name)
            for rate in entry["rates"]:
                self.assertRegex(rate, r"^(|\d{1,12}(\.\d{1,6})?)$", name)
            if "glm" in name:
                self.assertEqual("zai", entry["vendor"], name)
                self.assertIn("Z.ai 国际美元价，非国内智谱同价", entry["tier"], name)
                self.assertIn("缓存存储限时免费", entry["tier"], name)
                self.assertEqual("0", entry["rates"][3], name)  # 缓存写入限时免费记 0
            else:
                self.assertEqual("google", entry["vendor"], name)
                self.assertEqual("", entry["rates"][3], name)  # 官网只列按小时存储价，不折算
                self.assertEqual(entry["rates"][1], entry["rates"][4], name)  # 输出价含思考 token
                self.assertIn("Standard", entry["tier"], name)
        for name, rates in GLM_5_4_2026_12_02.items():
            entry = table["prices"][name]
            self.assertEqual(rates, entry["rates"], name)
            self.assertEqual("2026-12-02", entry["date"], name)
            self.assertEqual(5, len(entry["rates"]), name)
            for rate in entry["rates"]:
                self.assertRegex(rate, r"^(|\d{1,12}(\.\d{1,6})?)$", name)
            self.assertEqual("zai", entry["vendor"], name)
            self.assertIn("Z.ai 国际美元价，非国内智谱同价", entry["tier"], name)
            self.assertIn("缓存存储限时免费", entry["tier"], name)
            self.assertEqual("0", entry["rates"][3], name)
        for name, rates in STEP_5_2026_12_15.items():
            entry = table["prices"][name]
            self.assertEqual(rates, entry["rates"], name)
            self.assertEqual("2026-12-15", entry["date"], name)
            self.assertEqual("stepfun", entry["vendor"], name)
            self.assertEqual("", entry["rates"][3], name)  # 写缓存已含在未命中输入价内
            self.assertEqual(entry["rates"][1], entry["rates"][4], name)  # 输出含思考
        self.assertEqual("https://platform.stepfun.ai/docs/en/guides/pricing/details",
                         table["vendors"]["stepfun"]["url"])
        for name in UNLISTED_GEMINI:
            self.assertNotIn(name, table["prices"], name)
        # 所有 GLM / Gemini 条目都必须已在上表中逐一核对过，避免漏核
        audited = {k for k in table["prices"] if k.startswith(("glm", "zhipu/", "gemini"))}
        self.assertEqual(
            set(GLM_GEMINI_2026_11_19) | set(GLM_5_4_2026_12_02) | {"gemini-4-carbon"},
            audited,
        )

    def test_official_pricing_2026_11_19_glm_gemini(self):
        view = self.result["views"]["official-pricing-2026-11-19-glm-gemini"]
        self.assertEqual(6, view["pricedCount"])
        self.assertEqual(0, view["pendingCount"])
        self.assertTrue(view["fullEstimate"])
        by_id = {e["model"]["identity"]: e for e in view["entries"]}
        # glm-5.3（OpenCode，含思考）：1.40 + 4.40 + 0.26 + 0.5*4.40 = $8.26
        self.assertEqual("BigInt:8260000000000", by_id["glm53oc"]["costScaled"])
        self.assertEqual("zai", by_id["glm53oc"]["reference"]["vendor"])
        # glm-5.3-flashx：0.37 + 1.25 + 0.075 + 1*0（缓存存储限时免费）= $1.695
        self.assertEqual("BigInt:1695000000000", by_id["glmfx"]["costScaled"])
        # glm-5：2*1 + 3.20 = $5.20
        self.assertEqual("BigInt:5200000000000", by_id["glm5"]["costScaled"])
        # zhipu/glm-5.1：1.40 + 4.40 + 0.26 = $6.06
        self.assertEqual("BigInt:6060000000000", by_id["zglm51"]["costScaled"])
        # gemini-4-neon：3 + 15 + 0.15 = $18.15
        self.assertEqual("BigInt:18150000000000", by_id["neon"]["costScaled"])
        self.assertEqual("google", by_id["neon"]["reference"]["vendor"])
        self.assertEqual("2026-11-19", by_id["neon"]["reference"]["date"])
        # gemini-3-flash-preview：0.50 + 3 + 0.05 + 0.5*3 = $5.05
        self.assertEqual("BigInt:5050000000000", by_id["g3flash"]["costScaled"])
        # 合计：8.26 + 1.695 + 5.20 + 6.06 + 18.15 + 5.05 = $44.415
        self.assertEqual("BigInt:44415000000000", view["subtotal"])

    def test_source_scope_filters_rows(self):
        script = r'''
const fs=require('fs'),vm=require('vm'),ctx={};
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(process.argv[1],'utf8'),ctx,{filename:'cost_core.js'});
const cost={
  schema:1,
  components:['input','output','cache_read','cache_write','thoughts'],
  models:[
    {source:'claude',model:'claude-sonnet-5.5',identity:'claude-sonnet-5.5',hidden:false},
    {source:'codex',model:'claude-sonnet-5.5',identity:'claude-sonnet-5.5',hidden:false},
  ],
  rows:[
    ['2026-07-01',0,[1000000,0,0,0,0],1000000,2,false],
    ['2026-07-01',1,[2000000,0,0,0,0],2000000,3,false],
  ],
};
const days=new Set(['2026-07-01']),models=new Set(['claude-sonnet-5.5']);
const cfg={v:1,currency:'USD',reference:true,prices:{}};
const all=ctx.CostCore.compute(cost,{days,models,config:cfg});
const claudeOnly=ctx.CostCore.compute(cost,{days,models,sources:new Set(['claude']),config:cfg});
const bi=(k,v)=>typeof v==='bigint'?'BigInt:'+v.toString():v;
process.stdout.write(JSON.stringify({all,claudeOnly},bi));
'''
        proc = subprocess.run(
            ["node", "-e", script, str(CORE)],
            capture_output=True, encoding="utf-8", check=False,
        )
        self.assertEqual(0, proc.returncode, proc.stderr)
        data = json.loads(proc.stdout)
        self.assertEqual(2, len(data["all"]["entries"]))
        self.assertEqual("BigInt:3000000", data["all"]["totalTokens"])
        self.assertEqual("BigInt:5", data["all"]["totalCalls"])
        self.assertEqual(1, len(data["claudeOnly"]["entries"]))
        self.assertEqual("claude", data["claudeOnly"]["entries"][0]["model"]["source"])
        self.assertEqual("BigInt:1000000", data["claudeOnly"]["totalTokens"])
        self.assertEqual("BigInt:2", data["claudeOnly"]["totalCalls"])

    def test_cache_savings_contracts(self):
        script = r'''
const fs=require('fs'),vm=require('vm'),ctx={};
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(process.argv[1],'utf8'),ctx,{filename:'cost_core.js'});
const Core=ctx.CostCore;
const bi=(k,v)=>typeof v==='bigint'?'BigInt:'+v.toString():v;
const usd=Core.defaultConfig();

// 1. Known reference models + partial empty rate + unlisted + zero-cache unpriced + uncertain
const mixedCost={
  schema:1,
  components:['input','output','cache_read','cache_write','thoughts'],
  models:[
    {source:'claude',model:'claude-opus-5.5',identity:'opus',hidden:false},
    {source:'codex',model:'gpt-6.1-sol',identity:'gpt61',hidden:false},
    {source:'antigravity',model:'gemini-4-neon',identity:'neon',hidden:false},
    {source:'antigravity',model:'gemini-4-argon-trial',identity:'argon',hidden:false},
    {source:'synthetic',model:'partial-rate',identity:'partial',hidden:false},
    {source:'synthetic',model:'unpriced-no-cache',identity:'nocache',hidden:false},
    {source:'synthetic',model:'hidden-model',identity:'hid',hidden:true},
    {source:'gemini',model:'gemini-2.5-pro',identity:'gpro',hidden:false},
  ],
  rows:[
    ['2026-07-01',0,[100000,50000,1000000,0,0],1150000,2,false], // opus: 1M * (4 - 0.20) = $3.80
    ['2026-07-01',1,[200000,50000,2000000,0,0],2250000,2,false], // gpt-6.1-sol: 2M * (2 - 0.10) = $3.80
    ['2026-07-01',2,[100000,50000,1000000,50000,0],1200000,1,false], // neon: cache_write '' still computes 1M * (3 - 0.15) = $2.85
    ['2026-07-01',3,[100000,10000,500000,0,0],610000,1,false], // unlisted -> excluded
    ['2026-07-01',4,[100000,10000,300000,0,0],410000,1,false], // input set, cache_read '' -> excluded
    ['2026-07-01',5,[100000,10000,0,0,0],110000,1,false], // unpriced with 0 cache_read -> NOT excluded
    ['2026-07-01',6,[100000,10000,200000,0,0],310000,1,false], // hidden -> excluded
    ['2026-07-01',7,[0,0,0,0,0],5735,1,true], // uncertain (e.g. gemini total_mismatch) -> ignored
    ['2026-07-02',0,[100000,50000,1000000,0,0],1150000,1,false], // day 2 for scope test
  ],
};
const partialCfg={
  v:1,currency:'USD',reference:true,
  prices:{'["synthetic","partial-rate"]':{rates:['5','10','','',''],note:''}}
};
const allIds=new Set(['opus','gpt61','neon','argon','partial','nocache','hid','gpro']);
const day1=new Set(['2026-07-01']);
const viewDay1=Core.compute(mixedCost,{days:day1,models:allIds,config:partialCfg});
const fromView=Core.cacheSavings(viewDay1);
const fromScope=Core.cacheSavings(mixedCost,{days:day1,models:allIds,config:partialCfg});

// 2. User custom price priority (override reference + empty override excludes)
const overrideCfg={
  v:1,currency:'USD',reference:true,
  prices:{
    '["claude","claude-opus-5.5"]':{rates:['10','20','1','',''],note:'custom'},
    '["codex","gpt-6.1-sol"]':{rates:['','','','',''],note:'cleared'},
  }
};
const customOverride=Core.cacheSavings(mixedCost,{days:day1,models:new Set(['opus','gpt61']),config:overrideCfg});

// 3. BigInt precision beyond 2^53 - 1
const bigCost={
  schema:1,
  components:['input','output','cache_read','cache_write','thoughts'],
  models:[{source:'codex',model:'gpt-6.1-sol',identity:'gpt61',hidden:false}],
  rows:[
    ['2026-07-01',0,[10,10,9007199254740991,0,0],9007199254740991,1,false],
    ['2026-07-02',0,[10,10,9007199254740991,0,0],9007199254740991,1,false],
  ],
};
const big=Core.cacheSavings(bigCost,{days:new Set(['2026-07-01','2026-07-02']),models:new Set(['gpt61']),config:usd});

// 4. Zero savings cases: no cache_read / equal rates / unsupported schema
const zeroNoCache=Core.cacheSavings(mixedCost,{days:day1,models:new Set(['nocache']),config:usd});
const equalRateCfg={v:1,currency:'USD',reference:false,prices:{'["claude","claude-opus-5.5"]':{rates:['2','5','2','',''],note:''}}};
const zeroEqualRate=Core.cacheSavings(mixedCost,{days:day1,models:new Set(['opus']),config:equalRateCfg});
const unsupported=Core.cacheSavings({schema:2,components:[],models:[],rows:[]},{days:day1,models:allIds,config:usd});
const negativeCfg={v:1,currency:'USD',reference:true,prices:{'["claude","claude-opus-5.5"]':{rates:['2','5','5','',''],note:''}}};
const negativeRate=Core.cacheSavings(mixedCost,{days:day1,models:new Set(['opus','gpt61']),config:negativeCfg});

// 5. Scope filters: source filter + day filter
const claudeOnly=Core.cacheSavings(mixedCost,{days:new Set(['2026-07-01','2026-07-02']),models:allIds,sources:new Set(['claude']),config:partialCfg});

process.stdout.write(JSON.stringify({fromView,fromScope,customOverride,big,zeroNoCache,zeroEqualRate,unsupported,claudeOnly,negativeRate},bi));
'''
        proc = subprocess.run(
            ["node", "-e", script, str(CORE)],
            capture_output=True, encoding="utf-8", check=False,
        )
        self.assertEqual(0, proc.returncode, proc.stderr)
        data = json.loads(proc.stdout)

        # 1. Mixed known + excluded models; view form equals scope form
        fv = data["fromView"]
        self.assertEqual(fv, data["fromScope"])
        self.assertTrue(fv["supported"])
        self.assertEqual("USD", fv["currency"])
        # opus $3.80 + gpt-6.1-sol $3.80 + neon $2.85 = $10.45
        self.assertEqual("BigInt:10450000000000", fv["savingsScaled"])
        self.assertEqual(3, fv["pricedCount"])
        self.assertEqual(3, fv["referenceCount"])
        self.assertEqual(0, fv["customCount"])
        self.assertEqual("BigInt:4000000", fv["pricedTokens"])
        # argon (500k) + partial-rate (300k) + hidden-model (200k) = 3 models, 1,000,000 tokens
        # unpriced-no-cache (0 cache_read) and uncertain gemini are NOT excluded
        self.assertEqual(3, fv["excludedCount"])
        self.assertEqual("BigInt:1000000", fv["excludedTokens"])
        self.assertEqual({"gemini-4-argon-trial", "partial-rate", "hidden-model"}, set(fv["excludedModels"]))

        # 2. User override beats reference; all-empty user override turns reference model into excluded
        ov = data["customOverride"]
        # opus custom: 1M * (10 - 1) = $9.00; gpt-6.1-sol cleared -> excluded (2M)
        self.assertEqual("BigInt:9000000000000", ov["savingsScaled"])
        self.assertEqual(1, ov["pricedCount"])
        self.assertEqual(0, ov["referenceCount"])
        self.assertEqual(1, ov["customCount"])
        self.assertEqual(1, ov["excludedCount"])
        self.assertEqual("BigInt:2000000", ov["excludedTokens"])
        self.assertEqual(["gpt-6.1-sol"], ov["excludedModels"])

        # 3. BigInt exactness beyond 2^53 - 1
        big = data["big"]
        self.assertEqual("BigInt:18014398509481982", big["pricedTokens"])
        # 18014398509481982 * (2000000 - 100000) = 34227357168015765800000
        self.assertEqual("BigInt:34227357168015765800000", big["savingsScaled"])

        # 4. Zero savings & unsupported schema
        self.assertEqual("BigInt:0", data["zeroNoCache"]["savingsScaled"])
        self.assertEqual(0, data["zeroNoCache"]["pricedCount"])
        self.assertEqual(0, data["zeroNoCache"]["excludedCount"])
        self.assertEqual("BigInt:0", data["zeroEqualRate"]["savingsScaled"])
        self.assertEqual(1, data["zeroEqualRate"]["pricedCount"])
        # A user cache_read rate above the input rate counts as 0 for that model and
        # must not cancel gpt-6.1-sol's 2M * (2 - 0.10) = $3.80.
        self.assertEqual("BigInt:3800000000000", data["negativeRate"]["savingsScaled"])
        self.assertEqual(2, data["negativeRate"]["pricedCount"])
        self.assertEqual({"supported": False}, data["unsupported"])

        # 5. Source & day scoping: claude across day1 + day2 = 2M * $3.80 = $7.60
        cl = data["claudeOnly"]
        self.assertEqual("BigInt:7600000000000", cl["savingsScaled"])
        self.assertEqual(1, cl["pricedCount"])
        self.assertEqual(0, cl["excludedCount"])


if __name__ == "__main__":
    unittest.main()
