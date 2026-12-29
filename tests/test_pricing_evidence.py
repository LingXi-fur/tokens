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

    @unittest.skipUnless(HAVE_NODE, "Node required")
    def test_antigravity_selector_estimates_strict_evidence_and_priority(self):
        result = _run_cost_core("""
            const cfg = CostCore.defaultConfig();
            const hOk = {source:'antigravity',model:'gemini-4-hydrogen-tiered-high',hydrogen_reference:true,hidden:false};
            const nOk = {source:'antigravity',model:'gemini-4-neon-s',neon_reference:true,hidden:false};
            const cat = {prices:{
              'gemini-4-hydrogen-tiered-high':{vendor:'google',rates:['9','9','9','','9'],catalog:'litellm',catalog_label:'LiteLLM',date:'2026-12-25'},
              'gemini-4-neon-s':{vendor:'google',rates:['8','8','8','','8'],catalog:'litellm',catalog_label:'LiteLLM',date:'2026-12-25'},
              'claude-opus-5.5':{vendor:'anthropic',rates:['99','99','99','99',''],catalog:'litellm',catalog_label:'LiteLLM',date:'2026-12-25'},
            }};
            const userOv = {prices:{
              'gemini-4-hydrogen-tiered-high':{vendor:'google',rates:['0.5','1','0.1','','1'],catalog:'user_override',catalog_label:'Override',date:'2026-12-25'},
            }};
            const manualCfg = {...cfg,prices:{[CostCore.modelKey(hOk)]:{rates:['2','4','','',''],note:'custom'}}};
            const pick = (m, c=cfg, k=null) => {
              const r = CostCore.effectivePrice(m, c, k);
              return {rate0: r.entry?.rates[0] ?? null, estimate: r.reference?.estimate ?? null, alias: r.reference?.alias ?? null, catalog: r.reference?.catalog ?? null};
            };
            return {
              hBare: pick({source:'antigravity',model:'gemini-4-hydrogen-tiered-high',hidden:false}),
              hFalse: pick({...hOk,hydrogen_reference:false}),
              hWrongSrc: pick({...hOk,source:'gemini'}),
              hHidden: pick({...hOk,hidden:true}),
              hValid: pick(hOk),
              hCatalogBeatsEstimate: pick(hOk, cfg, cat),
              hOverrideBeatsEstimate: pick(hOk, cfg, userOv),
              hManualBeatsAll: pick(hOk, manualCfg, userOv),
              nBare: pick({source:'antigravity',model:'gemini-4-neon-s',hidden:false}),
              nFalse: pick({...nOk,neon_reference:false}),
              nWrongSrc: pick({...nOk,source:'gemini'}),
              nValid: pick(nOk),
              nCatalogBeatsEstimate: pick(nOk, cfg, cat),
              exactBeatsCatalog: pick({source:'claude',model:'claude-opus-5.5',hidden:false}, cfg, cat),
              suggestAgH: CostCore.suggestReference('gemini-4-hydrogen-tiered-high', null, 'antigravity')?.target ?? null,
              suggestAgN: CostCore.suggestReference('gemini-4-neon-s', null, 'antigravity')?.target ?? null,
              suggestOtherH: CostCore.suggestReference('gemini-4-hydrogen-tiered-high', null, 'gemini')?.target ?? null,
              suggestOtherN: CostCore.suggestReference('gemini-4-neon-s', null, 'gemini')?.target ?? null,
            };
        """)
        for key in ("hBare", "hFalse", "hWrongSrc", "hHidden", "nBare", "nFalse", "nWrongSrc"):
            self.assertIsNone(result[key]["rate0"], key)
            self.assertIsNone(result[key]["estimate"], key)
        self.assertEqual(result["hValid"], {"rate0": "1.50", "estimate": "hydrogen-high", "alias": "gemini-4-hydrogen", "catalog": None})
        self.assertEqual(result["hCatalogBeatsEstimate"], {"rate0": "9", "estimate": None, "alias": None, "catalog": "litellm"})
        self.assertEqual(result["hOverrideBeatsEstimate"], {"rate0": "0.5", "estimate": None, "alias": None, "catalog": "user_override"})
        self.assertEqual(result["hManualBeatsAll"], {"rate0": "2", "estimate": None, "alias": None, "catalog": None})
        self.assertEqual(result["nValid"], {"rate0": "3", "estimate": "neon-slot", "alias": "gemini-4-neon", "catalog": None})
        self.assertEqual(result["nCatalogBeatsEstimate"], {"rate0": "8", "estimate": None, "alias": None, "catalog": "litellm"})
        self.assertEqual(result["exactBeatsCatalog"], {"rate0": "4", "estimate": None, "alias": None, "catalog": None})
        self.assertEqual(result["suggestAgH"], "gemini-4-hydrogen")
        self.assertEqual(result["suggestAgN"], "gemini-4-neon")
        self.assertIsNone(result["suggestOtherH"])
        self.assertIsNone(result["suggestOtherN"])

    def test_antigravity_sqlite_selector_resolution_and_cache_safety(self):
        from decimal import Decimal
        import os
        from unittest import mock
        from tokens_cli import antigravity_usage, config, dashboard_payload, live_snapshot, outcomes
        from tests.test_antigravity_usage import _create_db, _make_step_metadata, _pb_bytes, _pb_str, _pb_varint

        def gen_blob(model, request_id, enums=(), extra_kv=()):
            usage = _pb_varint(2, 1_000_000) + _pb_varint(3, 1_000_000) + _pb_varint(5, 0)
            inner = (
                _pb_bytes(4, usage)
                + _pb_str(19, model)
                + _pb_bytes(20, _pb_str(1, "request_id") + _pb_str(2, request_id))
                + _pb_bytes(20, _pb_str(1, "cascade_id") + _pb_str(2, "cas-" + request_id))
                + _pb_bytes(20, _pb_str(1, "last_step_index") + _pb_str(2, "0"))
            )
            for enum_val in enums:
                inner += _pb_bytes(20, _pb_str(1, "model_enum") + _pb_str(2, enum_val))
            for k, v in extra_kv:
                inner += _pb_bytes(20, _pb_str(1, k) + _pb_str(2, v))
            return _pb_bytes(1, inner)

        def write_db(path, gens):
            con = _create_db(path, steps=[(0, _make_step_metadata(1798200000))], gens=gens)
            con.close()

        with TemporaryDirectory() as tmp:
            ag_dir = Path(tmp) / "ag"
            ag_dir.mkdir()
            write_db(str(ag_dir / "h-ok.db"), [
                (0, gen_blob("gemini-4-hydrogen-tiered-high", "h1", enums=("MODEL_PLACEHOLDER_M530",), extra_kv=(("secret_meta", "raw"),))),
            ])
            raw_h = antigravity_usage.parse(str(ag_dir / "h-ok.db"))
            self.assertEqual(raw_h[0]["hydrogen_reference"], True)
            self.assertNotIn("model_enum", raw_h[0])
            self.assertNotIn("secret_meta", raw_h[0])
            self.assertTrue(readers._cached_records_valid(raw_h, "antigravity"))
            bad_h = dict(raw_h[0])
            bad_h.pop("hydrogen_reference")
            self.assertFalse(readers._cached_records_valid([bad_h], "antigravity"))

            write_db(str(ag_dir / "n-base.db"), [
                (0, gen_blob("gemini-4-neon", "nb", enums=("MODEL_PLACEHOLDER_M535",))),
            ])
            write_db(str(ag_dir / "n-var.db"), [
                (0, gen_blob("gemini-4-neon-s", "nv", enums=("MODEL_PLACEHOLDER_M535",))),
            ])
            raw_nv = antigravity_usage.parse(str(ag_dir / "n-var.db"))
            self.assertEqual(raw_nv[0]["_neon_slot"], True)
            self.assertTrue(readers._cached_records_valid(raw_nv, "antigravity"))
            stale_nv = dict(raw_nv[0], neon_reference=True)
            self.assertFalse(readers._cached_records_valid([stale_nv], "antigravity"))

            with mock.patch.dict(os.environ, {"TOKENS_ANTIGRAVITY_DIR": str(ag_dir)}), \
                 mock.patch.object(config, "CACHE_FILE", str(Path(tmp) / "records-cache.json")):
                # Cold read: all consistent Hydrogen High + Neon base + Neon-S.
                recs_cold = readers.read_all(sources=("antigravity",), use_cache=True)
                by_model = {r["model"]: r for r in recs_cold}
                self.assertIs(by_model["gemini-4-hydrogen-tiered-high"].get("hydrogen_reference"), True)
                self.assertIs(by_model["gemini-4-neon-s"].get("neon_reference"), True)
                self.assertNotIn("_neon_slot", by_model["gemini-4-neon-s"])

                # Payload & live_snapshot validation pass with boolean flags.
                day = recs_cold[0]["date"]
                payload = dashboard_payload.build_payload(
                    recs_cold, since=day, until=day, sources=["antigravity"],
                    generated_at=datetime(2026, 12, 26, tzinfo=timezone.utc),
                    session_titles={}, include_quota=False,
                )
                live_snapshot._validate_payload(
                    payload, ["antigravity"], day, day, live_snapshot._timezone(),
                )
                cost_models = {m["model"]: m for m in payload["cost"]["models"]}
                self.assertIs(cost_models["gemini-4-hydrogen-tiered-high"].get("hydrogen_reference"), True)
                self.assertIs(cost_models["gemini-4-neon-s"].get("neon_reference"), True)

                # Outcomes Python rates match CostCore exactly, and exact table beats estimate.
                rates = outcomes._builtin_reference_rates()
                self.assertEqual(outcomes._record_rates(by_model["gemini-4-hydrogen-tiered-high"], rates),
                                 rates["gemini-4-hydrogen"])
                self.assertEqual(outcomes._record_rates(by_model["gemini-4-neon-s"], rates),
                                 rates["gemini-4-neon"])
                override_rates = {**rates, "gemini-4-neon-s": [Decimal("9")] * 5}
                self.assertEqual(outcomes._record_rates(by_model["gemini-4-neon-s"], override_rates),
                                 [Decimal("9")] * 5)
                self.assertIsNone(outcomes._record_rates({**by_model["gemini-4-neon-s"], "source": "gemini"}, rates))

                # Removing base Neon on warm read revokes neon_reference immediately.
                (ag_dir / "n-base.db").unlink()
                recs_no_base = readers.read_all(sources=("antigravity",), use_cache=True)
                by_model = {r["model"]: r for r in recs_no_base}
                self.assertIs(by_model["gemini-4-hydrogen-tiered-high"].get("hydrogen_reference"), True)
                self.assertNotIn("neon_reference", by_model["gemini-4-neon-s"])

                # Adding a conflicting Hydrogen row downgrades the whole group to False.
                write_db(str(ag_dir / "h-dup.db"), [
                    (0, gen_blob("gemini-4-hydrogen-tiered-high", "h2",
                                 enums=("MODEL_PLACEHOLDER_M530", "MODEL_PLACEHOLDER_M999"))),
                ])
                recs_conflict = readers.read_all(sources=("antigravity",), use_cache=True)
                h_rows = [r for r in recs_conflict if r["model"] == "gemini-4-hydrogen-tiered-high"]
                self.assertEqual(len(h_rows), 2)
                self.assertTrue(all(r.get("hydrogen_reference") is False for r in h_rows))
                self.assertIsNone(outcomes._record_rates(h_rows[0], rates))

                # Restoring base Neon + adding a mismatched Neon-S row rejects the whole Neon-S group.
                (ag_dir / "h-dup.db").unlink()
                write_db(str(ag_dir / "n-base.db"), [
                    (0, gen_blob("gemini-4-neon", "nb", enums=("MODEL_PLACEHOLDER_M535",))),
                ])
                write_db(str(ag_dir / "n-bad.db"), [
                    (0, gen_blob("gemini-4-neon-s", "nv-bad", enums=("MODEL_PLACEHOLDER_M999",))),
                ])
                recs_neon_mix = readers.read_all(sources=("antigravity",), use_cache=True)
                n_rows = [r for r in recs_neon_mix if r["model"] == "gemini-4-neon-s"]
                self.assertEqual(len(n_rows), 2)
                self.assertTrue(all("neon_reference" not in r for r in n_rows))
                self.assertIsNone(outcomes._record_rates(n_rows[0], rates))

                # Additional base Neon rows on other/legacy slots do not revoke
                # neon_reference when M535 is observed on base Neon and every
                # Neon-S row unanimously matches M535.
                (ag_dir / "n-bad.db").unlink()
                write_db(str(ag_dir / "n-base-legacy.db"), [
                    (0, gen_blob("gemini-4-neon", "nb-legacy", enums=("MODEL_PLACEHOLDER_M999",))),
                ])
                recs_base_mix = readers.read_all(sources=("antigravity",), use_cache=True)
                n_rows = [r for r in recs_base_mix if r["model"] == "gemini-4-neon-s"]
                self.assertEqual(len(n_rows), 1)
                self.assertIs(n_rows[0].get("neon_reference"), True)

                # Removing the matching M535 base row (leaving only legacy M999 base)
                # must revoke neon_reference immediately.
                (ag_dir / "n-base.db").unlink()
                recs_legacy_only = readers.read_all(sources=("antigravity",), use_cache=True)
                n_rows = [r for r in recs_legacy_only if r["model"] == "gemini-4-neon-s"]
                self.assertEqual(len(n_rows), 1)
                self.assertNotIn("neon_reference", n_rows[0])

                # Calling resolve_selector_references twice directly is idempotent (no stale flag).
                re_resolved = list(recs_cold)
                antigravity_usage.resolve_selector_references(re_resolved)
                re_neon = [r for r in re_resolved if r["model"] == "gemini-4-neon-s"]
                self.assertEqual(len(re_neon), 1)
                self.assertNotIn("neon_reference", re_neon[0])

            # Duplicate f=2 inside a single kv entry must be rejected (no last-wins).
            dup_f2_kv = _pb_str(1, "model_enum") + _pb_str(2, "MODEL_PLACEHOLDER_M999") + _pb_str(2, "MODEL_PLACEHOLDER_M530")
            self.assertEqual(antigravity_usage._parse_kv_entry(dup_f2_kv), ("model_enum", None))
            usage = _pb_varint(2, 10) + _pb_varint(3, 10) + _pb_varint(5, 0)
            dup_f2_blob = _pb_bytes(1, _pb_bytes(4, usage) + _pb_str(19, "gemini-4-hydrogen-tiered-high") + _pb_bytes(20, dup_f2_kv))
            self.assertIs(antigravity_usage._parse_gen_row(dup_f2_blob)["hydrogen_reference"], False)
