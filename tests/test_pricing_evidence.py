"""Scoped prices from an explicit provider offer or a validated catalog alias."""
from tests import _hermetic  # noqa: F401
import unittest
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from tokens_cli import pricing_catalog, readers, report_dashboard
from tests.test_opencode_reader import assistant, build_db
from tests.test_pricing_ui import HAVE_NODE, _run_cost_core


class PricingEvidenceTests(unittest.TestCase):
    def test_parse_litellm_catalog_alias_and_direct_priority(self):
        catalog = {
            "gemini/gemini-example": {
                "input_cost_per_token": 1.5e-6,
                "output_cost_per_token": 7.5e-6,
                "litellm_provider": "gemini",
            },
            "gemini/gemini-4-example": {"alias_of": "gemini/gemini-example"},
            "gemini-direct": {
                "input_cost_per_token": 2.0e-6,
                "output_cost_per_token": 8.0e-6,
                "litellm_provider": "gemini",
            },
            "gemini/gemini-direct": {"alias_of": "gemini/gemini-example"},
        }
        prices = pricing_catalog.parse_litellm_catalog(catalog)
        self.assertIn("gemini-4-example", prices)
        rates = prices["gemini-4-example"]["rates"]
        self.assertEqual(len(rates), 5)
        self.assertTrue(all(isinstance(r, str) for r in rates))
        self.assertEqual(rates, prices["gemini/gemini-example"]["rates"])
        self.assertEqual([float(r) for r in rates[:2]], [1.5, 7.5])
        direct_rates = prices["gemini-direct"]["rates"]
        self.assertEqual([float(r) for r in direct_rates[:2]], [2.0, 8.0])
        self.assertNotEqual(direct_rates, rates)

    def test_parse_litellm_catalog_alias_guards(self):
        cost = {"input_cost_per_token": 1.5e-6, "output_cost_per_token": 7.5e-6}
        catalog = {
            "gemini/gemini-base": {**cost, "litellm_provider": "gemini"},
            "gemini/gemini-tiered": {**cost, "litellm_provider": "gemini", "input_cost_per_token_above_200k_tokens": 0.000002},
            "gemini/gemini-tier-alias": {"alias_of": "gemini/gemini-tiered"},
            "gemini/gemini-hop1": {"alias_of": "gemini/gemini-base"},
            "gemini/gemini-hop2": {"alias_of": "gemini/gemini-hop1"},
            "gemini/gemini-cyc-a": {"alias_of": "gemini/gemini-cyc-b"},
            "gemini/gemini-cyc-b": {"alias_of": "gemini/gemini-cyc-a"},
            "gemini/gemini-self-cyc": {"alias_of": "gemini/gemini-self-cyc"},
            "vertex_ai/gemini-v-base": {**cost, "litellm_provider": "vertex_ai"},
            "gemini/gemini-cross-ns": {"alias_of": "vertex_ai/gemini-v-base"},
            "vertex_ai/gemini-cross-src": {"alias_of": "gemini/gemini-base"},
            "gemini/gemini-other-prov": {**cost, "litellm_provider": "vertex_ai"},
            "gemini/gemini-cross-prov": {"alias_of": "gemini/gemini-other-prov"},
            "gemini/gemini-one-way": {"input_cost_per_token": 1.5e-6, "litellm_provider": "gemini"},
            "gemini/gemini-alias-one-way": {"alias_of": "gemini/gemini-one-way"},
            "gemini/gemini-bad-none": {"alias_of": None},
            "gemini/gemini-bad-empty": {"alias_of": ""},
            "gemini/gemini-bad-int": {"alias_of": 123},
            "gemini/gemini-bad-list": {"alias_of": ["gemini/gemini-base"]},
            "gemini/gemini-bad-missing": {"alias_of": "gemini/gemini-missing"},
        }
        prices = pricing_catalog.parse_litellm_catalog(catalog)
        self.assertIn("gemini-hop1", prices)
        for name in (
            "tier-alias", "hop2", "cyc-a", "cyc-b", "self-cyc",
            "cross-ns", "cross-src", "cross-prov", "alias-one-way",
            "bad-none", "bad-empty", "bad-int", "bad-list", "bad-missing",
        ):
            self.assertNotIn("gemini-" + name, prices)

    def test_free_requires_unanimous_provider_and_numeric_zero(self):
        def message(provider, charge, model="deepseek-v4.1-flash-free", write=0):
            body = assistant({"input": 1, "output": 2, "reasoning": 3, "cache": {"write": write}}, model)
            body["model"]["providerID"] = provider
            if charge is not None:
                body["cost"] = charge
            return ("assistant", body)

        with TemporaryDirectory() as tmp:
            db = str(Path(tmp) / "opencode.db")
            build_db(db, [
                message("opencode", 0), message("opencode", 0.0),
                message("opencode-go", 0), message("opencode", None),
                message("opencode", False), message("opencode", "0"),
                message("opencode", 1), message("opencode", 0, write=2),
                message("opencode", 0, "another-free"),
            ]).close()
            rows = readers.opencode_parse(db)
        self.assertEqual([r["zen_free"] for r in rows], [True] * 2 + [False] * 7)
        self.assertTrue(readers._cached_records_valid(rows, "opencode"))

        def verified(records):
            day = records[0]["date"]
            payload = report_dashboard.build_payload(
                records, since=day, until=day, sources=["opencode"],
                generated_at=datetime(2026, 11, 12, tzinfo=timezone.utc),
                session_titles={}, include_quota=False)
            return payload["cost"]["models"][0].get("zen_free", False)

        self.assertTrue(verified(rows[:2]))
        self.assertFalse(verified(rows[:3]))
        self.assertFalse(verified(rows[2::-1]))

    @unittest.skipUnless(HAVE_NODE, "Node required")
    def test_zen_price_scoped_and_overridable(self):
        result = _run_cost_core("""
            const m = {source:'opencode',model:'deepseek-v4.1-flash-free',zen_free:true};
            const cfg=CostCore.defaultConfig();
            const check=(r,c=cfg)=>CostCore.effectivePrice(r,c,null).entry?.rates[0] ?? null;
            const key=JSON.stringify([m.source,m.model]);
            return [check(m),check({...m,zen_free:false}),check({...m,hidden:true}),
                    check({...m,source:'codex'}),check({...m,model:'other-free'}),
                    check(m,{...cfg,reference:false}),check(m,{...cfg,currency:'CNY'}),
                    check(m,{...cfg,prices:{[key]:{rates:['5','8','','','']}}})];
        """)
        self.assertEqual(result, ["0", None, None, None, None, None, None, "5"])

    @unittest.skipUnless(HAVE_NODE, "Node required")
    def test_scoped_gemini_alias_does_not_cross_channels(self):
        result = _run_cost_core("""
            const query=(source,model)=>CostCore.catalogFor({source,model},{prices:{
              [model]:{rates:['1','2','','',''],tier:'LiteLLM alias → gemini/gemini-example'}
            }})?.rates[0] ?? null;
            return [query('antigravity','gemini-4-example'),query('gemini','gemini-4-example'),
                    query('opencode','gemini-4-example'),query('gemini','other/gemini-4-example')];
        """)
        self.assertEqual(result, ["1", "1", None, None])

    def test_compressed_catalog_has_a_decoded_size_limit(self):
        import gzip
        import io
        from unittest.mock import patch

        def fetch(raw):
            body = io.BytesIO(gzip.compress(raw))
            body.status = 200
            body.headers = {"Content-Encoding": "gzip"}
            with patch.object(pricing_catalog.urllib.request, "build_opener") as opener:
                opener.return_value.open.return_value = body
                return pricing_catalog._https_get_json("https://example.test/prices", max_bytes=128)

        self.assertEqual(fetch(b'{"price":0}'), {"price": 0})
        with self.assertRaisesRegex(ValueError, "response_too_large"):
            fetch(b" " * 2048 + b"{}")
