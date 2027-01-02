"""Scoped prices from an explicit provider offer or a validated catalog alias."""
from __future__ import annotations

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


class CrossEnginePricingParityTests(unittest.TestCase):
    """Cross-engine pricing parity: outcomes + doctor + pricing_catalog + cost_core.js."""

    def setUp(self) -> None:
        from tokens_cli import config, outcomes, pricing_overrides
        import os

        self._tmp = TemporaryDirectory(prefix="tokens-parity-")
        self.addCleanup(self._tmp.cleanup)
        self.cache_dir = self._tmp.name
        self._orig_cache_dir = config.CACHE_DIR
        self._orig_ov_env = os.environ.get(pricing_overrides.ENV_OVERRIDES_FILE)
        config.CACHE_DIR = self.cache_dir
        os.environ.pop(pricing_overrides.ENV_OVERRIDES_FILE, None)
        self._reset_rates_cache()

        def _restore() -> None:
            config.CACHE_DIR = self._orig_cache_dir
            if self._orig_ov_env is None:
                os.environ.pop(pricing_overrides.ENV_OVERRIDES_FILE, None)
            else:
                os.environ[pricing_overrides.ENV_OVERRIDES_FILE] = self._orig_ov_env
            self._reset_rates_cache()

        self.addCleanup(_restore)

    @staticmethod
    def _reset_rates_cache() -> None:
        from tokens_cli import outcomes

        outcomes._reference_rates._catalog_sig = None
        outcomes._reference_rates._cache = None
        outcomes._reference_rates._gemini_alias_keys = frozenset()

    @staticmethod
    def _make_record(
        source: str,
        model: str,
        *,
        parts: list[int] | None = None,
        zen_free: bool | None = None,
        hydrogen_reference: bool | None = None,
        neon_reference: bool | None = None,
        hidden: bool = False,
        uncertain: bool = False,
        day: str = "2026-12-26",
    ) -> dict:
        p = list(parts if parts is not None else [100_000, 50_000, 0, 0, 0])
        total = sum(p)
        rec = {
            "source": source,
            "model": model,
            "date": day,
            "ts": f"{day}T12:00:00Z",
            "input": p[0],
            "output": p[1],
            "cache_read": p[2],
            "cache_write": p[3],
            "total": total,
            "session": f"sess-{source}-{model}",
            "billing": {"v": 1, "uncertain": uncertain, "parts": p},
        }
        if zen_free is not None:
            rec["zen_free"] = zen_free
        if hydrogen_reference is not None:
            rec["hydrogen_reference"] = hydrogen_reference
        if neon_reference is not None:
            rec["neon_reference"] = neon_reference
        if hidden:
            rec["hidden"] = True
        return rec

    @staticmethod
    def _scaled_cost(parts: list[int], rates: list) -> int:
        from decimal import Decimal

        scale = Decimal("1000000")
        total = 0
        for part, rate in zip(parts, rates):
            if part and rate is not None:
                total += int(part) * int((rate * scale).to_integral_exact())
        return total

    def _assert_engines_match(
        self,
        cases: list[dict],
        *,
        catalog: dict | None = None,
        overrides: dict[str, dict] | None = None,
        include_overrides: bool = True,
    ) -> None:
        from decimal import Decimal
        import json
        from tokens_cli import doctor, outcomes, pricing_overrides

        pricing_catalog.clear_catalog(cache_dir=self.cache_dir)
        pricing_overrides.clear_overrides(cache_dir=self.cache_dir)
        if catalog is not None:
            pricing_catalog.save_catalog(catalog, cache_dir=self.cache_dir)
        if overrides:
            for model_name, kwargs in overrides.items():
                pricing_overrides.set_override(model_name, cache_dir=self.cache_dir, **kwargs)
        self._reset_rates_cache()

        rates_table = outcomes._reference_rates(include_overrides=include_overrides)
        loaded_catalog = pricing_catalog.load_catalog(cache_dir=self.cache_dir)
        now = datetime(2026, 12, 26, 18, 0, tzinfo=timezone.utc)

        py_results: dict[str, dict] = {}
        js_inputs: list[dict] = []

        for case in cases:
            cid = case["id"]
            rec = case["record"]
            parts, resolved = outcomes._model_rates(rec, rates_table)
            priced = parts is not None and resolved is not None
            self.assertEqual(case["priced"], priced, f"{cid}: outcomes._model_rates mismatch")

            if "expected_rate0" in case:
                if case["expected_rate0"] is None:
                    self.assertIsNone(resolved, cid)
                else:
                    self.assertIsNotNone(resolved, cid)
                    self.assertEqual(Decimal(case["expected_rate0"]), resolved[0], cid)

            # Verify doctor.collect_pricing_coverage & doctor._pricing_reason.
            if include_overrides:
                cov = doctor.collect_pricing_coverage(
                    sources=[rec["source"]],
                    days=30,
                    use_cache=False,
                    now=now,
                    records=[rec],
                )
                if priced:
                    self.assertEqual(0, cov["unpriced_model_count"], f"{cid}: doctor should be priced")
                    self.assertEqual(rec["total"], cov["totals"]["priced_tokens"], cid)
                else:
                    self.assertEqual(1, cov["unpriced_model_count"], f"{cid}: doctor should be unpriced")
                    self.assertEqual(rec["total"], cov["totals"]["unpriced_tokens"], cid)
                    row = cov["unpriced_models"][0]
                    if "reason" in case:
                        self.assertEqual(case["reason"], row["reason"], cid)
                    if "missing_rates" in case:
                        self.assertEqual(case["missing_rates"], row["missing_rates"], cid)

            cost_scaled = self._scaled_cost(parts, resolved) if priced else 0
            py_results[cid] = {
                "priced": priced,
                "cost_scaled": str(cost_scaled),
                "rates": (
                    [None if r is None else str(r) for r in resolved]
                    if resolved is not None
                    else None
                ),
            }

            model_meta = {
                "source": rec["source"],
                "model": rec["model"],
                "identity": rec["model"],
                "hidden": bool(rec.get("hidden")),
            }
            for flag in ("zen_free", "hydrogen_reference", "neon_reference"):
                if flag in rec:
                    model_meta[flag] = rec[flag]
            js_inputs.append({
                "id": cid,
                "model": model_meta,
                "parts": rec["billing"]["parts"],
                "total": rec["total"],
                "day": rec["date"],
                "uncertain": bool(rec["billing"].get("uncertain")),
            })

        # Verify filtered catalog + real Node cost_core.js when Node is available.
        filtered_catalog = pricing_catalog.filter_catalog_for_models(
            loaded_catalog,
            [case["record"]["model"] for case in cases],
            include_overrides=include_overrides,
        )
        if not HAVE_NODE:
            return

        js_payload = json.dumps({"cases": js_inputs, "catalog": filtered_catalog})
        js_out = _run_cost_core(f"""
            const input = {js_payload};
            const cfg = CostCore.defaultConfig();
            const out = {{}};
            for (const c of input.cases) {{
              const eff = CostCore.effectivePrice(c.model, cfg, input.catalog);
              const cost = {{
                schema: 1,
                total_incomplete: false,
                components: CostCore.parts.slice(),
                models: [c.model],
                rows: [[c.day, 0, c.parts, c.total, 1, c.uncertain]],
              }};
              const res = CostCore.compute(cost, {{
                days: new Set([c.day]),
                models: new Set([c.model.identity]),
                config: cfg,
                catalog: input.catalog,
              }});
              const entry = res.entries.length ? res.entries[0] : null;
              out[c.id] = {{
                priced: entry ? entry.fullPriced : false,
                cost_scaled: entry ? entry.costScaled.toString() : '0',
                rates: eff.entry ? eff.entry.rates.slice() : null,
              }};
            }}
            return out;
        """)

        for case in cases:
            cid = case["id"]
            py = py_results[cid]
            js = js_out[cid]
            self.assertEqual(
                py["priced"], js["priced"],
                f"{cid}: Python vs cost_core.js priced drift (py={py}, js={js})",
            )
            self.assertEqual(
                py["cost_scaled"], js["cost_scaled"],
                f"{cid}: Python vs cost_core.js costScaled drift (py={py}, js={js})",
            )
            if py["priced"]:
                self.assertIsNotNone(js["rates"], cid)
                for slot, (py_r, js_r) in enumerate(zip(py["rates"], js["rates"])):
                    if py_r is None:
                        self.assertEqual("", js_r, f"{cid} slot {slot}")
                    else:
                        self.assertNotEqual("", js_r, f"{cid} slot {slot}")
                        self.assertEqual(Decimal(py_r), Decimal(js_r), f"{cid} slot {slot}")

    def test_cross_engine_parity_zen_free_gemini_alias_and_bidirectional_bare_lookup(self) -> None:
        from tokens_cli import doctor

        # Scenario A: No overrides, rich catalog exercising all 3 drift fixes.
        catalog_a = {
            "schema": 1,
            "updated_at": "2026-12-26T00:00:00Z",
            "sources": ["litellm", "openrouter"],
            "prices": {
                # Bare-only first-party entry (drift 3a: reverse lookup for openai/gpt-bare-only).
                "gpt-bare-only": {
                    "vendor": "openai",
                    "rates": ["2", "8", "0.2", "", ""],
                    "catalog": "litellm",
                    "catalog_label": "LiteLLM",
                    "date": "2026-12-26",
                    "tier": "Catalog rate (LiteLLM)",
                },
                # Bare built-in entry in catalog (must NOT price anthropic/claude-opus-5.5).
                "claude-opus-5.5": {
                    "vendor": "anthropic",
                    "rates": ["999", "999", "999", "999", ""],
                    "catalog": "litellm",
                    "catalog_label": "LiteLLM",
                    "date": "2026-12-26",
                    "tier": "Catalog rate (LiteLLM)",
                },
                # Prefixed-only OpenRouter entry (drift 3b: forward lookup for deepseek-or-only).
                "deepseek/deepseek-or-only": {
                    "vendor": "deepseek",
                    "rates": ["0.3", "1.2", "0.006", "", "1.2"],
                    "catalog": "openrouter",
                    "catalog_label": "OpenRouter",
                    "date": "2026-12-26",
                    "tier": "Catalog rate (OpenRouter)",
                },
                # Non-override catalog entry for deepseek-v4.1-flash-free: zen_free=True must win,
                # while zen_free=False falls back to catalog.
                "deepseek/deepseek-v4.1-flash-free": {
                    "vendor": "deepseek",
                    "rates": ["0.5", "2", "", "", ""],
                    "catalog": "openrouter",
                    "catalog_label": "OpenRouter",
                    "date": "2026-12-26",
                    "tier": "Catalog rate (OpenRouter)",
                },
                # Vertex AI lower-priority bare fallbacks.
                "vertex_ai/gemini-v-only": {
                    "vendor": "vertex_ai-language-models",
                    "rates": ["2", "12", "0.2", "", ""],
                    "catalog": "litellm",
                    "catalog_label": "LiteLLM",
                    "date": "2026-12-26",
                    "tier": "Catalog rate (LiteLLM)",
                },
                "vertex_ai/claude-v-only": {
                    "vendor": "vertex_ai-anthropic_models",
                    "rates": ["3", "15", "", "", ""],
                    "catalog": "litellm",
                    "catalog_label": "LiteLLM",
                    "date": "2026-12-26",
                    "tier": "Catalog rate (LiteLLM)",
                },
                # Third-party resellers (must NEVER expand to bare names).
                "bedrock/claude-reseller": {
                    "vendor": "bedrock",
                    "rates": ["4", "20", "", "", ""],
                    "catalog": "litellm",
                    "catalog_label": "LiteLLM",
                    "date": "2026-12-26",
                    "tier": "Catalog rate (LiteLLM)",
                },
                "together_ai/deepseek-reseller": {
                    "vendor": "together_ai",
                    "rates": ["7", "35", "", "", ""],
                    "catalog": "litellm",
                    "catalog_label": "LiteLLM",
                    "date": "2026-12-26",
                    "tier": "Catalog rate (LiteLLM)",
                },
                "vertex_ai/llama-reseller": {
                    "vendor": "vertex_ai",
                    "rates": ["5", "20", "", "", ""],
                    "catalog": "litellm",
                    "catalog_label": "LiteLLM",
                    "date": "2026-12-26",
                    "tier": "Catalog rate (LiteLLM)",
                },
                # LiteLLM gemini/ aliases (drift 2: strict source + model gating).
                "gemini/gemini-4-alias": {
                    "vendor": "gemini",
                    "rates": ["1.5", "7.5", "0.15", "", "7.5"],
                    "catalog": "litellm",
                    "catalog_label": "LiteLLM",
                    "date": "2026-12-26",
                    "tier": "LiteLLM alias → gemini/gemini-base",
                },
                "gemini-4-alias": {
                    "vendor": "gemini",
                    "rates": ["1.5", "7.5", "0.15", "", "7.5"],
                    "catalog": "litellm",
                    "catalog_label": "LiteLLM",
                    "date": "2026-12-26",
                    "tier": "LiteLLM alias → gemini/gemini-base",
                },
                # Prefixed-only LiteLLM gemini alias (tests forward bare expansion keeps gate).
                "gemini/gemini-4-prefixed-alias": {
                    "vendor": "gemini",
                    "rates": ["1.2", "6", "", "", "6"],
                    "catalog": "litellm",
                    "catalog_label": "LiteLLM",
                    "date": "2026-12-26",
                    "tier": "LiteLLM alias → gemini/gemini-base",
                },
                # Cross-prefix alias key (must fail ^(?:gemini/)?gemini-... even on gemini source).
                "google/gemini-4-cross-alias": {
                    "vendor": "google",
                    "rates": ["1.5", "7.5", "", "", ""],
                    "catalog": "litellm",
                    "catalog_label": "LiteLLM",
                    "date": "2026-12-26",
                    "tier": "LiteLLM alias → gemini/gemini-base",
                },
                # Exact alias key coexisting with non-alias bare key: rejected exact alias
                # must NOT fall back to reverse bare lookup on non-Google source.
                "gemini/gemini-4-conflict": {
                    "vendor": "gemini",
                    "rates": ["1.5", "7.5", "", "", ""],
                    "catalog": "litellm",
                    "catalog_label": "LiteLLM",
                    "date": "2026-12-26",
                    "tier": "LiteLLM alias → gemini/gemini-base",
                },
                "gemini-4-conflict": {
                    "vendor": "gemini",
                    "rates": ["2.5", "10", "", "", ""],
                    "catalog": "litellm",
                    "catalog_label": "LiteLLM",
                    "date": "2026-12-26",
                    "tier": "Catalog rate (LiteLLM)",
                },
                # Catalog beats Antigravity hydrogen_reference estimate.
                "gemini-4-hydrogen-tiered-high": {
                    "vendor": "google",
                    "rates": ["4", "16", "0.4", "", "16"],
                    "catalog": "litellm",
                    "catalog_label": "LiteLLM",
                    "date": "2026-12-26",
                    "tier": "Catalog rate (LiteLLM)",
                },
            },
        }

        cases_a = [
            # Drift 1: zen_free beats non-override catalog, enforces cache_write missing_component.
            {
                "id": "zen_free_beats_catalog",
                "record": self._make_record("opencode", "deepseek-v4.1-flash-free", zen_free=True, parts=[100_000, 50_000, 20_000, 0, 10_000]),
                "priced": True,
                "expected_rate0": "0",
            },
            {
                "id": "zen_free_cache_write_unpriced",
                "record": self._make_record("opencode", "deepseek-v4.1-flash-free", zen_free=True, parts=[100_000, 50_000, 0, 25_000, 0]),
                "priced": False,
                "reason": doctor.REASON_MISSING_RATE,
                "missing_rates": ["cache_write"],
            },
            {
                "id": "zen_false_uses_openrouter_catalog",
                "record": self._make_record("opencode", "deepseek-v4.1-flash-free", zen_free=False, parts=[100_000, 50_000, 0, 0, 0]),
                "priced": True,
                "expected_rate0": "0.5",
            },
            # Drift 2: LiteLLM gemini/ alias gating.
            {
                "id": "gemini_alias_gemini_bare",
                "record": self._make_record("gemini", "gemini-4-alias"),
                "priced": True,
                "expected_rate0": "1.5",
            },
            {
                "id": "gemini_alias_antigravity_prefixed",
                "record": self._make_record("antigravity", "gemini/gemini-4-alias"),
                "priced": True,
                "expected_rate0": "1.5",
            },
            {
                "id": "gemini_alias_opencode_blocked",
                "record": self._make_record("opencode", "gemini-4-alias"),
                "priced": False,
                "reason": doctor.REASON_UNKNOWN_MODEL,
                "missing_rates": [],
            },
            {
                "id": "gemini_alias_claude_blocked",
                "record": self._make_record("claude", "gemini/gemini-4-alias"),
                "priced": False,
                "reason": doctor.REASON_UNKNOWN_MODEL,
                "missing_rates": [],
            },
            {
                "id": "gemini_alias_codex_blocked",
                "record": self._make_record("codex", "gemini-4-alias"),
                "priced": False,
                "reason": doctor.REASON_UNKNOWN_MODEL,
                "missing_rates": [],
            },
            {
                "id": "gemini_alias_google_cross_prefix_blocked",
                "record": self._make_record("gemini", "google/gemini-4-cross-alias"),
                "priced": False,
                "reason": doctor.REASON_UNKNOWN_MODEL,
                "missing_rates": [],
            },
            {
                "id": "gemini_alias_prefixed_only_gemini_ok",
                "record": self._make_record("gemini", "gemini-4-prefixed-alias"),
                "priced": True,
                "expected_rate0": "1.2",
            },
            {
                "id": "gemini_alias_prefixed_only_opencode_blocked",
                "record": self._make_record("opencode", "gemini-4-prefixed-alias"),
                "priced": False,
                "reason": doctor.REASON_UNKNOWN_MODEL,
                "missing_rates": [],
            },
            {
                "id": "gemini_alias_exact_conflict_no_bare_fallthrough",
                "record": self._make_record("opencode", "gemini/gemini-4-conflict"),
                "priced": False,
                "reason": doctor.REASON_UNKNOWN_MODEL,
                "missing_rates": [],
            },
            {
                "id": "gemini_alias_missing_cache_write_component",
                "record": self._make_record("gemini", "gemini-4-alias", parts=[100_000, 50_000, 0, 10_000, 0]),
                "priced": False,
                "reason": doctor.REASON_MISSING_RATE,
                "missing_rates": ["cache_write"],
            },
            # Drift 3a: First-party reverse bare lookup.
            {
                "id": "reverse_first_party_openai_bare",
                "record": self._make_record("codex", "openai/gpt-bare-only"),
                "priced": True,
                "expected_rate0": "2",
            },
            {
                "id": "reverse_first_party_missing_cache_write",
                "record": self._make_record("codex", "openai/gpt-bare-only", parts=[100_000, 50_000, 0, 10_000, 0]),
                "priced": False,
                "reason": doctor.REASON_MISSING_RATE,
                "missing_rates": ["cache_write"],
            },
            {
                "id": "reverse_vendor_mismatch_blocked",
                "record": self._make_record("claude", "anthropic/gpt-bare-only"),
                "priced": False,
                "reason": doctor.REASON_UNKNOWN_MODEL,
                "missing_rates": [],
            },
            {
                "id": "reverse_reseller_blocked",
                "record": self._make_record("claude", "bedrock/gpt-bare-only"),
                "priced": False,
                "reason": doctor.REASON_UNKNOWN_MODEL,
                "missing_rates": [],
            },
            {
                "id": "reverse_prefixed_builtin_not_from_bare_catalog",
                "record": self._make_record("claude", "anthropic/claude-opus-5.5"),
                "priced": False,
                "reason": doctor.REASON_UNKNOWN_MODEL,
                "missing_rates": [],
            },
            {
                "id": "builtin_beats_catalog_exact",
                "record": self._make_record("claude", "claude-opus-5.5"),
                "priced": True,
                "expected_rate0": "4",
            },
            # Drift 3b: Forward bare-name expansion from prefixed-only catalog.
            {
                "id": "forward_openrouter_deepseek_bare",
                "record": self._make_record("opencode", "deepseek-or-only"),
                "priced": True,
                "expected_rate0": "0.3",
            },
            {
                "id": "forward_vertex_ai_gemini_bare",
                "record": self._make_record("gemini", "gemini-v-only"),
                "priced": True,
                "expected_rate0": "2",
            },
            {
                "id": "forward_vertex_ai_claude_bare",
                "record": self._make_record("claude", "claude-v-only"),
                "priced": True,
                "expected_rate0": "3",
            },
            {
                "id": "reseller_bedrock_never_expands_bare",
                "record": self._make_record("claude", "claude-reseller"),
                "priced": False,
                "reason": doctor.REASON_UNKNOWN_MODEL,
                "missing_rates": [],
            },
            {
                "id": "reseller_together_never_expands_bare",
                "record": self._make_record("opencode", "deepseek-reseller"),
                "priced": False,
                "reason": doctor.REASON_UNKNOWN_MODEL,
                "missing_rates": [],
            },
            {
                "id": "reseller_vertex_llama_never_expands_bare",
                "record": self._make_record("opencode", "llama-reseller"),
                "priced": False,
                "reason": doctor.REASON_UNKNOWN_MODEL,
                "missing_rates": [],
            },
            {
                "id": "reseller_bedrock_exact_still_prices",
                "record": self._make_record("claude", "bedrock/claude-reseller"),
                "priced": True,
                "expected_rate0": "4",
            },
            # Family estimates: catalog > hydrogen_reference; neon_reference without catalog.
            {
                "id": "catalog_beats_hydrogen_estimate",
                "record": self._make_record("antigravity", "gemini-4-hydrogen-tiered-high", hydrogen_reference=True),
                "priced": True,
                "expected_rate0": "4",
            },
            {
                "id": "neon_estimate_active",
                "record": self._make_record("antigravity", "gemini-4-neon-s", neon_reference=True),
                "priced": True,
                "expected_rate0": "3",
            },
            {
                "id": "neon_estimate_cache_write_missing_component",
                "record": self._make_record("antigravity", "gemini-4-neon-s", neon_reference=True, parts=[100_000, 50_000, 0, 5_000, 0]),
                "priced": False,
                "reason": doctor.REASON_MISSING_RATE,
                "missing_rates": ["cache_write"],
            },
            {
                "id": "neon_estimate_wrong_source_blocked",
                "record": self._make_record("gemini", "gemini-4-neon-s", neon_reference=True),
                "priced": False,
                "reason": doctor.REASON_UNKNOWN_MODEL,
                "missing_rates": [],
            },
        ]
        self._assert_engines_match(cases_a, catalog=catalog_a)

        # Scenario B: No catalog cache, no overrides — strict zen_free + estimates only.
        cases_b = [
            {
                "id": "zen_free_no_cache_priced",
                "record": self._make_record("opencode", "deepseek-v4.1-flash-free", zen_free=True, parts=[100_000, 50_000, 20_000, 0, 10_000]),
                "priced": True,
                "expected_rate0": "0",
            },
            {
                "id": "zen_free_no_cache_cache_write_missing",
                "record": self._make_record("opencode", "deepseek-v4.1-flash-free", zen_free=True, parts=[100_000, 50_000, 0, 10_000, 0]),
                "priced": False,
                "reason": doctor.REASON_MISSING_RATE,
                "missing_rates": ["cache_write"],
            },
            {
                "id": "zen_free_false_unpriced",
                "record": self._make_record("opencode", "deepseek-v4.1-flash-free", zen_free=False),
                "priced": False,
                "reason": doctor.REASON_UNKNOWN_MODEL,
                "missing_rates": [],
            },
            {
                "id": "zen_free_missing_flag_unpriced",
                "record": self._make_record("opencode", "deepseek-v4.1-flash-free"),
                "priced": False,
                "reason": doctor.REASON_UNKNOWN_MODEL,
                "missing_rates": [],
            },
            {
                "id": "zen_free_wrong_source_unpriced",
                "record": self._make_record("codex", "deepseek-v4.1-flash-free", zen_free=True),
                "priced": False,
                "reason": doctor.REASON_UNKNOWN_MODEL,
                "missing_rates": [],
            },
            {
                "id": "zen_free_wrong_model_unpriced",
                "record": self._make_record("opencode", "other-free", zen_free=True),
                "priced": False,
                "reason": doctor.REASON_UNKNOWN_MODEL,
                "missing_rates": [],
            },
            {
                "id": "zen_free_hidden_unpriced",
                "record": self._make_record("opencode", "deepseek-v4.1-flash-free", zen_free=True, hidden=True),
                "priced": False,
                "reason": doctor.REASON_UNKNOWN_MODEL,
                "missing_rates": [],
            },
            {
                "id": "hydrogen_estimate_no_cache_priced",
                "record": self._make_record("antigravity", "gemini-4-hydrogen-tiered-high", hydrogen_reference=True),
                "priced": True,
                "expected_rate0": "1.50",
            },
        ]
        self._assert_engines_match(cases_b, catalog=None)

        # Scenario C: User overrides take strict highest precedence (override > zen_free,
        # partial None override never falls back to zen_free or built-in, override bypasses
        # LiteLLM gemini/ source gate, override on canonical never leaks to alias).
        overrides_c = {
            "deepseek-v4.1-flash-free": {"input_rate": "1", "output_rate": "2"},
            "claude-opus-5.5": {"input_rate": "3", "output_rate": "9"},
            "claude-sonnet-5-5-high": {"input_rate": "1", "output_rate": "4"},
            "claude-sonnet-5.5": {"input_rate": "7", "output_rate": "21"},
            "gemini-4-alias": {"input_rate": "0.5", "output_rate": "2.5"},
            "gemini-4-neon-s": {"input_rate": "2", "output_rate": "6"},
        }
        cases_c = [
            {
                "id": "override_beats_zen_free_when_used_parts_covered",
                "record": self._make_record("opencode", "deepseek-v4.1-flash-free", zen_free=True, parts=[100_000, 50_000, 0, 0, 0]),
                "priced": True,
                "expected_rate0": "1",
            },
            {
                "id": "override_partial_none_never_falls_back_to_zen_free",
                "record": self._make_record("opencode", "deepseek-v4.1-flash-free", zen_free=True, parts=[100_000, 50_000, 50_000, 0, 0]),
                "priced": False,
                "reason": doctor.REASON_MISSING_RATE,
                "missing_rates": ["cache_read"],
            },
            {
                "id": "override_partial_none_never_falls_back_to_builtin",
                "record": self._make_record("claude", "claude-opus-5.5", parts=[100_000, 50_000, 100_000, 0, 0]),
                "priced": False,
                "reason": doctor.REASON_MISSING_RATE,
                "missing_rates": ["cache_read"],
            },
            {
                "id": "override_builtin_covered_parts",
                "record": self._make_record("claude", "claude-opus-5.5", parts=[100_000, 50_000, 0, 0, 0]),
                "priced": True,
                "expected_rate0": "3",
            },
            {
                "id": "override_on_alias_exact_name",
                "record": self._make_record("antigravity", "claude-sonnet-5-5-high"),
                "priced": True,
                "expected_rate0": "1",
            },
            {
                "id": "override_on_canonical_does_not_leak_to_alias",
                "record": self._make_record("antigravity", "claude-sonnet-5-5-medium"),
                "priced": True,
                "expected_rate0": "2",
            },
            {
                "id": "override_bypasses_litellm_gemini_alias_source_gate",
                "record": self._make_record("opencode", "gemini-4-alias"),
                "priced": True,
                "expected_rate0": "0.5",
            },
            {
                "id": "override_beats_neon_estimate",
                "record": self._make_record("antigravity", "gemini-4-neon-s", neon_reference=True),
                "priced": True,
                "expected_rate0": "2",
            },
        ]
        self._assert_engines_match(cases_c, catalog=catalog_a, overrides=overrides_c)

        # Scenario D: include_overrides=False (e.g. --demo / --anonymize) ignores overrides.
        self._assert_engines_match(
            [
                {
                    "id": "no_overrides_restores_zen_free",
                    "record": self._make_record("opencode", "deepseek-v4.1-flash-free", zen_free=True, parts=[100_000, 50_000, 50_000, 0, 0]),
                    "priced": True,
                    "expected_rate0": "0",
                },
                {
                    "id": "no_overrides_restores_gemini_alias_gate",
                    "record": self._make_record("opencode", "gemini-4-alias"),
                    "priced": False,
                },
            ],
            catalog=catalog_a,
            overrides=overrides_c,
            include_overrides=False,
        )

    def test_downstream_outcomes_budget_and_audit_honor_zen_free_and_gating(self) -> None:
        from datetime import date
        from decimal import Decimal
        from tokens_cli import audit_cli, budget_cli, outcomes

        catalog = {
            "schema": 1,
            "updated_at": "2026-12-26T00:00:00Z",
            "sources": ["litellm", "openrouter"],
            "prices": {
                "gpt-bare-only": {
                    "vendor": "openai",
                    "rates": ["2", "8", "", "", ""],
                    "catalog": "litellm",
                    "catalog_label": "LiteLLM",
                    "date": "2026-12-26",
                    "tier": "Catalog rate (LiteLLM)",
                },
                "deepseek/deepseek-or-only": {
                    "vendor": "deepseek",
                    "rates": ["1", "4", "", "", ""],
                    "catalog": "openrouter",
                    "catalog_label": "OpenRouter",
                    "date": "2026-12-26",
                    "tier": "Catalog rate (OpenRouter)",
                },
                "gemini-4-alias": {
                    "vendor": "gemini",
                    "rates": ["1.5", "7.5", "", "", ""],
                    "catalog": "litellm",
                    "catalog_label": "LiteLLM",
                    "date": "2026-12-26",
                    "tier": "LiteLLM alias → gemini/gemini-base",
                },
            },
        }
        pricing_catalog.save_catalog(catalog, cache_dir=self.cache_dir)
        self._reset_rates_cache()

        records = [
            # Priced $0 via zen_free.
            self._make_record("opencode", "deepseek-v4.1-flash-free", zen_free=True, parts=[1_000_000, 0, 0, 0, 0]),
            # Priced $2 via reverse first-party bare lookup.
            self._make_record("codex", "openai/gpt-bare-only", parts=[1_000_000, 0, 0, 0, 0]),
            # Priced $1 via forward OpenRouter bare lookup.
            self._make_record("opencode", "deepseek-or-only", parts=[1_000_000, 0, 0, 0, 0]),
            # Blocked by LiteLLM gemini/ alias gate on opencode -> unpriced!
            self._make_record("opencode", "gemini-4-alias", parts=[500_000, 0, 0, 0, 0]),
        ]

        windows = outcomes.session_windows(records)
        self.assertEqual(Decimal("0"), windows["sess-opencode-deepseek-v4.1-flash-free"]["cost"])
        self.assertTrue(windows["sess-opencode-deepseek-v4.1-flash-free"]["cost_estimated"])
        self.assertEqual(Decimal("2"), windows["sess-codex-openai/gpt-bare-only"]["cost"])
        self.assertEqual(Decimal("1"), windows["sess-opencode-deepseek-or-only"]["cost"])
        self.assertFalse(windows["sess-opencode-gemini-4-alias"]["cost_estimated"])
        self.assertEqual(Decimal("0"), windows["sess-opencode-gemini-4-alias"]["cost"])

        budget = budget_cli.compute_status(records, today=date(2026, 12, 26), tz_name="UTC")
        self.assertAlmostEqual(3.0, budget["month_spent_usd"], places=6)
        self.assertEqual(3_000_000, budget["priced_tokens"])
        self.assertEqual(500_000, budget["unpriced_tokens"])

        audit_rep = audit_cli.build_audit(
            records, period="week", today=date(2026, 12, 26), tz_name="UTC",
        )
        self.assertAlmostEqual(3.0, audit_rep["metrics"]["cost_usd"]["current"], places=6)
        self.assertEqual(500_000, audit_rep["metrics"]["unpriced_tokens"]["current"])

    def test_reference_rates_metadata_isolation_and_gemini_alias_keys(self) -> None:
        from decimal import Decimal
        from tokens_cli import outcomes, pricing_overrides

        catalog = {
            "schema": 1,
            "updated_at": "2026-12-26T00:00:00Z",
            "sources": ["litellm"],
            "prices": {
                "gemini/gemini-4-meta-alias": {
                    "vendor": "gemini",
                    "rates": ["1.5", "7.5", "", "", ""],
                    "catalog": "litellm",
                    "catalog_label": "LiteLLM",
                    "date": "2026-12-26",
                    "tier": "LiteLLM alias → gemini/gemini-base",
                },
            },
        }
        pricing_catalog.save_catalog(catalog, cache_dir=self.cache_dir)
        self._reset_rates_cache()

        rates = outcomes._reference_rates()
        self.assertIsInstance(rates, dict)
        self.assertIn("gemini/gemini-4-meta-alias", outcomes._reference_rates._gemini_alias_keys)
        self.assertIn("gemini-4-meta-alias", outcomes._reference_rates._gemini_alias_keys)

        # A caller-supplied plain dict must never inherit cached _gemini_alias_keys metadata.
        plain_rates = {"gemini-4-meta-alias": [Decimal("9"), Decimal("9"), None, None, None]}
        opencode_rec = self._make_record("opencode", "gemini-4-meta-alias")
        self.assertIsNone(outcomes._record_rates(opencode_rec, rates))
        self.assertEqual(
            [Decimal("9"), Decimal("9"), None, None, None],
            outcomes._record_rates(opencode_rec, plain_rates),
        )

        # Adding a user override lifts the LiteLLM gemini/ gate for that key.
        pricing_overrides.set_override(
            "gemini-4-meta-alias", input_rate="2", output_rate="6", cache_dir=self.cache_dir,
        )
        rates_ov = outcomes._reference_rates()
        self.assertNotIn("gemini-4-meta-alias", outcomes._reference_rates._gemini_alias_keys)
        self.assertEqual(
            [Decimal("2"), Decimal("6"), None, None, None],
            outcomes._record_rates(opencode_rec, rates_ov),
        )

        # Clearing cache and overrides resets _gemini_alias_keys cleanly.
        pricing_catalog.clear_catalog(cache_dir=self.cache_dir)
        pricing_overrides.clear_overrides(cache_dir=self.cache_dir)
        self._reset_rates_cache()
        outcomes._reference_rates()
        self.assertEqual(frozenset(), outcomes._reference_rates._gemini_alias_keys)

    def test_rates_table_copy_preserves_metadata_and_gating(self) -> None:
        import copy
        from decimal import Decimal
        from tokens_cli import doctor, outcomes, pricing_overrides

        catalog = {
            "schema": 1,
            "updated_at": "2026-12-26T00:00:00Z",
            "sources": ["litellm", "openrouter"],
            "prices": {
                "gemini-4-copy-alias": {
                    "vendor": "gemini",
                    "rates": ["1.5", "7.5", "", "", ""],
                    "catalog": "litellm",
                    "catalog_label": "LiteLLM",
                    "date": "2026-12-26",
                    "tier": "LiteLLM alias → gemini/gemini-base",
                },
                "deepseek/deepseek-v4.1-flash-free": {
                    "vendor": "deepseek",
                    "rates": ["0.5", "2", "", "", ""],
                    "catalog": "openrouter",
                    "catalog_label": "OpenRouter",
                    "date": "2026-12-26",
                    "tier": "Catalog rate (OpenRouter)",
                },
                "gpt-copy-bare": {
                    "vendor": "openai",
                    "rates": ["2", "8", "", "", ""],
                    "catalog": "litellm",
                    "catalog_label": "LiteLLM",
                    "date": "2026-12-26",
                    "tier": "Catalog rate (LiteLLM)",
                },
            },
        }
        pricing_catalog.save_catalog(catalog, cache_dir=self.cache_dir)
        pricing_overrides.set_override(
            "custom-copy-ov", input_rate="3", output_rate="9", cache_dir=self.cache_dir,
        )
        self._reset_rates_cache()
        rates = outcomes._reference_rates()

        opencode_alias = self._make_record("opencode", "gemini-4-copy-alias")
        gemini_alias = self._make_record("gemini", "gemini-4-copy-alias")
        zen_ok = self._make_record(
            "opencode", "deepseek-v4.1-flash-free", zen_free=True, parts=[100, 50, 0, 0, 0],
        )
        zen_cw = self._make_record(
            "opencode", "deepseek-v4.1-flash-free", zen_free=True, parts=[100, 50, 0, 10, 0],
        )
        reverse_bare = self._make_record("codex", "openai/gpt-copy-bare")

        for label, cloned in (
            ("dict.copy", rates.copy()),
            ("copy.copy", copy.copy(rates)),
            ("copy.deepcopy", copy.deepcopy(rates)),
        ):
            with self.subTest(clone=label):
                self.assertIsInstance(cloned, outcomes._RatesTable)
                self.assertIsNot(cloned, rates)
                self.assertEqual(rates.override_keys, cloned.override_keys)
                self.assertEqual(rates.catalog_keys, cloned.catalog_keys)
                self.assertEqual(rates.gemini_alias_keys, cloned.gemini_alias_keys)
                self.assertEqual(rates.catalog_bare_entries, cloned.catalog_bare_entries)
                # Mutating cloned bare index must not affect original.
                cloned.catalog_bare_entries["sentinel"] = ("openai", [], False)
                self.assertNotIn("sentinel", rates.catalog_bare_entries)

                # LiteLLM gemini/ gate stays enforced on copied table.
                self.assertEqual((None, None), outcomes._model_rates(opencode_alias, cloned))
                self.assertEqual(
                    (doctor.REASON_UNKNOWN_MODEL, []),
                    doctor._pricing_reason(opencode_alias, cloned),
                )
                self.assertEqual(
                    Decimal("1.5"), outcomes._model_rates(gemini_alias, cloned)[1][0],
                )
                # OpenCode zen_free still beats non-override catalog and reports cache_write gap.
                self.assertEqual(Decimal("0"), outcomes._model_rates(zen_ok, cloned)[1][0])
                self.assertEqual((None, None), outcomes._model_rates(zen_cw, cloned))
                self.assertEqual(
                    (doctor.REASON_MISSING_RATE, ["cache_write"]),
                    doctor._pricing_reason(zen_cw, cloned),
                )
                # Reverse first-party bare lookup stays intact.
                self.assertEqual(
                    Decimal("2"), outcomes._model_rates(reverse_bare, cloned)[1][0],
                )

    def test_reference_rates_two_slot_cache_and_inode_invalidation(self) -> None:
        from decimal import Decimal
        import os
        from types import SimpleNamespace
        from unittest import mock
        from tokens_cli import outcomes, pricing_overrides

        catalog = {
            "schema": 1,
            "updated_at": "2026-12-26T00:00:00Z",
            "sources": ["litellm"],
            "prices": {
                "gemini-4-slot-alias": {
                    "vendor": "gemini",
                    "rates": ["1.5", "7.5", "", "", ""],
                    "catalog": "litellm",
                    "catalog_label": "LiteLLM",
                    "date": "2026-12-26",
                    "tier": "LiteLLM alias → gemini/gemini-base",
                },
            },
        }
        pricing_catalog.save_catalog(catalog, cache_dir=self.cache_dir)
        pricing_overrides.set_override(
            "gemini-4-slot-alias", input_rate="9", output_rate="18", cache_dir=self.cache_dir,
        )
        self._reset_rates_cache()

        # 1. Alternating include_overrides=True / False hits the 2-slot cache without
        # rebuilding after the initial cold load per mode.
        with mock.patch.object(
            pricing_catalog, "load_catalog", wraps=pricing_catalog.load_catalog,
        ) as load_spy, mock.patch.object(
            pricing_overrides, "to_decimal_rates", wraps=pricing_overrides.to_decimal_rates,
        ) as ov_spy:
            r_true_1 = outcomes._reference_rates(include_overrides=True)
            r_false_1 = outcomes._reference_rates(include_overrides=False)
            self.assertEqual(2, load_spy.call_count)
            self.assertEqual(1, ov_spy.call_count)
            self.assertEqual(Decimal("9"), r_true_1["gemini-4-slot-alias"][0])
            self.assertEqual(Decimal("1.5"), r_false_1["gemini-4-slot-alias"][0])

            for _ in range(3):
                rt = outcomes._reference_rates(include_overrides=True)
                self.assertNotIn("gemini-4-slot-alias", outcomes._reference_rates._gemini_alias_keys)
                self.assertIs(r_true_1, rt)
                rf = outcomes._reference_rates(include_overrides=False)
                self.assertIn("gemini-4-slot-alias", outcomes._reference_rates._gemini_alias_keys)
                self.assertIs(r_false_1, rf)
            self.assertEqual(2, load_spy.call_count)
            self.assertEqual(1, ov_spy.call_count)

            # Legacy single-attribute reset (_catalog_sig = None) clears both slots.
            outcomes._reference_rates._catalog_sig = None
            r_true_2 = outcomes._reference_rates(include_overrides=True)
            self.assertEqual(3, load_spy.call_count)
            self.assertEqual(2, ov_spy.call_count)
            self.assertIsNot(r_true_1, r_true_2)

        # 2. st_ino change with identical mtime_ns + size invalidates cache immediately,
        # and platforms lacking st_ino (or st_ino=0) normalize cleanly to 0.
        cat_path = pricing_catalog.catalog_cache_path(self.cache_dir)
        orig_stat = os.stat
        fake_ino = [1001]

        def _fake_stat(path, *args, **kwargs):
            st = orig_stat(path, *args, **kwargs)
            if os.path.abspath(path) == os.path.abspath(cat_path):
                return SimpleNamespace(st_ino=fake_ino[0], st_mtime_ns=123456789, st_size=st.st_size)
            return st

        self._reset_rates_cache()
        with mock.patch.object(outcomes.os, "stat", side_effect=_fake_stat), \
             mock.patch.object(pricing_catalog, "load_catalog", wraps=pricing_catalog.load_catalog) as load_spy:
            outcomes._reference_rates(include_overrides=False)
            outcomes._reference_rates(include_overrides=False)
            self.assertEqual(1, load_spy.call_count)
            fake_ino[0] = 2002  # same mtime_ns & size, new inode -> must reload
            outcomes._reference_rates(include_overrides=False)
            self.assertEqual(2, load_spy.call_count)

        # Missing st_ino attribute degrades cleanly to 0.
        with mock.patch.object(
            outcomes.os, "stat", return_value=SimpleNamespace(st_mtime_ns=1, st_size=2),
        ):
            self.assertEqual((cat_path, 0, 1, 2), outcomes._file_signature(cat_path))

    def test_wave70_all_cli_modules_unified_record_rates_parity(self) -> None:
        from datetime import date
        from decimal import Decimal
        from tokens_cli import (
            audit_cli,
            audit_core,
            card,
            compare_cli,
            dashboard_payload,
            diff_cli,
            doctor,
            export_cli,
            line,
            outcomes,
            projects_cli,
            top,
        )

        catalog = {
            "schema": 1,
            "updated_at": "2026-12-26T00:00:00Z",
            "sources": ["litellm", "openrouter"],
            "prices": {
                "gpt-bare-only": {
                    "vendor": "openai",
                    "rates": ["2", "8", "0.2", "", ""],
                    "catalog": "litellm",
                    "catalog_label": "LiteLLM",
                    "date": "2026-12-26",
                    "tier": "Catalog rate (LiteLLM)",
                },
                "deepseek/deepseek-v4.1-flash-free": {
                    "vendor": "deepseek",
                    "rates": ["0.5", "2", "0.05", "", ""],
                    "catalog": "openrouter",
                    "catalog_label": "OpenRouter",
                    "date": "2026-12-26",
                    "tier": "Catalog rate (OpenRouter)",
                },
                "gemini-4-alias": {
                    "vendor": "gemini",
                    "rates": ["1.5", "7.5", "0.15", "", "7.5"],
                    "catalog": "litellm",
                    "catalog_label": "LiteLLM",
                    "date": "2026-12-26",
                    "tier": "LiteLLM alias → gemini/gemini-base",
                },
            },
        }
        pricing_catalog.save_catalog(catalog, cache_dir=self.cache_dir)
        self._reset_rates_cache()

        # 6 canonical records (1M input + 1M cache_read each unless noted):
        # 1) neon_reference: input=$3 + cr=$0.15 = $3.15; cache savings = $2.85
        # 2) hydrogen_reference: input=$1.50 + cr=$0.075 = $1.575; cache savings = $1.425
        # 3) zen_free=True (beats OpenRouter $0.5/$0.05): cost=$0.00; cache savings = $0.00
        # 4) reverse bare lookup (openai/gpt-bare-only): input=$2 + cr=$0.2 = $2.20; cache savings = $1.80
        # 5) LiteLLM gemini/ alias on gemini (allowed): input=$1.50 + cr=$0.15 = $1.65; cache savings = $1.35
        # 6) LiteLLM gemini/ alias on opencode (BLOCKED): unpriced ($0 cost, $0 cache savings, 2M unpriced)
        # Total priced cost = 3.15 + 1.575 + 0 + 2.20 + 1.65 = $8.575
        # Total cache savings = 2.85 + 1.425 + 0 + 1.80 + 1.35 = $7.425
        day = "2026-12-26"
        records = [
            dict(
                self._make_record("antigravity", "gemini-4-neon-s", neon_reference=True, parts=[1_000_000, 0, 1_000_000, 0, 0], day=day),
                cwd="/synthetic/work/proj-neon",
                session="11111111-neon",
            ),
            dict(
                self._make_record("antigravity", "gemini-4-hydrogen-tiered-high", hydrogen_reference=True, parts=[1_000_000, 0, 1_000_000, 0, 0], day=day),
                cwd="/synthetic/work/proj-hydrogen",
                session="22222222-hydrogen",
            ),
            dict(
                self._make_record("opencode", "deepseek-v4.1-flash-free", zen_free=True, parts=[1_000_000, 0, 1_000_000, 0, 0], day=day),
                cwd="/synthetic/work/proj-zen",
                session="33333333-zen",
            ),
            dict(
                self._make_record("codex", "openai/gpt-bare-only", parts=[1_000_000, 0, 1_000_000, 0, 0], day=day),
                cwd="/synthetic/work/proj-bare",
                session="44444444-bare",
            ),
            dict(
                self._make_record("gemini", "gemini-4-alias", parts=[1_000_000, 0, 1_000_000, 0, 0], day=day),
                cwd="/synthetic/work/proj-gem-ok",
                session="55555555-gem-ok",
            ),
            dict(
                self._make_record("opencode", "gemini-4-alias", parts=[1_000_000, 0, 1_000_000, 0, 0], day=day),
                cwd="/synthetic/work/proj-gem-blocked",
                session="66666666-gem-blocked",
            ),
        ]
        expected_total_cost = 8.575
        expected_cache_savings = 7.425

        # 1. line._compute_cost_and_sources (via real dashboard_payload) & line.summarize_session_costs
        payload = dashboard_payload.build_payload(
            records, since=day, until=day,
            sources=["antigravity", "opencode", "codex", "gemini"],
            generated_at=datetime(2026, 12, 26, 18, 0, tzinfo=timezone.utc),
            session_titles={}, include_quota=False,
        )
        cost_usd, top_source, top_share, unpriced_share, month_cost_usd = line._compute_cost_and_sources(payload, day)
        self.assertAlmostEqual(expected_total_cost, cost_usd, places=6)
        self.assertAlmostEqual(expected_total_cost, month_cost_usd, places=6)
        self.assertEqual("antigravity", top_source)
        self.assertAlmostEqual(4.725 / expected_total_cost, top_share, places=4)
        self.assertAlmostEqual(2_000_000 / 12_000_000, unpriced_share, places=4)

        sess_costs = line.summarize_session_costs(records, since=day, until=day)
        self.assertAlmostEqual(3.15, sess_costs["11111111-neon"]["cost_usd"], places=6)
        self.assertAlmostEqual(1.575, sess_costs["22222222-hydrogen"]["cost_usd"], places=6)
        self.assertAlmostEqual(0.0, sess_costs["33333333-zen"]["cost_usd"], places=6)
        self.assertAlmostEqual(2.20, sess_costs["44444444-bare"]["cost_usd"], places=6)
        self.assertAlmostEqual(1.65, sess_costs["55555555-gem-ok"]["cost_usd"], places=6)
        self.assertIsNone(sess_costs["66666666-gem-blocked"]["cost_usd"])
        self.assertEqual({}, line.summarize_session_costs(records, since=day, until=day, anonymize=True))

        # 2. export_cli: cost, daily, sessions (+ unanimous mixed-evidence check)
        cost_rows = export_cli.build_cost_rows(records, since=day, until=day)
        cost_entries = {(r["source"], r["model"]): r for r in cost_rows if r["row_type"] == "entry"}
        summary_row = [r for r in cost_rows if r["row_type"] == "summary"][0]
        self.assertEqual("priced_reference", cost_entries[("antigravity", "gemini-4-neon-s")]["status"])
        self.assertEqual("3.15", cost_entries[("antigravity", "gemini-4-neon-s")]["estimated_cost"])
        self.assertEqual("3", cost_entries[("antigravity", "gemini-4-neon-s")]["input_rate"])
        self.assertEqual("priced_reference", cost_entries[("antigravity", "gemini-4-hydrogen-tiered-high")]["status"])
        self.assertEqual("1.575", cost_entries[("antigravity", "gemini-4-hydrogen-tiered-high")]["estimated_cost"])
        self.assertEqual("priced_reference", cost_entries[("opencode", "deepseek-v4.1-flash-free")]["status"])
        self.assertEqual("0", cost_entries[("opencode", "deepseek-v4.1-flash-free")]["estimated_cost"])
        self.assertEqual("0", cost_entries[("opencode", "deepseek-v4.1-flash-free")]["input_rate"])
        self.assertEqual("priced_reference", cost_entries[("codex", "openai/gpt-bare-only")]["status"])
        self.assertEqual("2.2", cost_entries[("codex", "openai/gpt-bare-only")]["estimated_cost"])
        self.assertEqual("priced_reference", cost_entries[("gemini", "gemini-4-alias")]["status"])
        self.assertEqual("1.65", cost_entries[("gemini", "gemini-4-alias")]["estimated_cost"])
        self.assertEqual("pending", cost_entries[("opencode", "gemini-4-alias")]["status"])
        self.assertIsNone(cost_entries[("opencode", "gemini-4-alias")]["estimated_cost"])
        self.assertIsNone(cost_entries[("opencode", "gemini-4-alias")]["input_rate"])
        self.assertEqual("8.575", summary_row["priced_subtotal"])

        # Mixed zen_free=True + zen_free=False bucket drops zen_free unanimously (falls back to OpenRouter catalog).
        mixed_zen = [
            self._make_record("opencode", "deepseek-v4.1-flash-free", zen_free=True, parts=[1_000_000, 0, 0, 0, 0], day=day),
            self._make_record("opencode", "deepseek-v4.1-flash-free", zen_free=False, parts=[1_000_000, 0, 0, 0, 0], day=day),
        ]
        mixed_cost_entries = [r for r in export_cli.build_cost_rows(mixed_zen, since=day, until=day) if r["row_type"] == "entry"]
        self.assertEqual(1, len(mixed_cost_entries))
        self.assertEqual("0.5", mixed_cost_entries[0]["input_rate"])
        self.assertEqual("1", mixed_cost_entries[0]["estimated_cost"])

        daily_by_key = {(r["source"], r["model"]): r for r in export_cli.build_daily_rows(records, since=day, until=day)}
        self.assertEqual("3.15", daily_by_key[("antigravity", "gemini-4-neon-s")]["estimated_cost"])
        self.assertEqual("0", daily_by_key[("opencode", "deepseek-v4.1-flash-free")]["estimated_cost"])
        self.assertEqual("pending", daily_by_key[("opencode", "gemini-4-alias")]["status"])

        sess_by_id = {r["session_id"]: r for r in export_cli.build_session_rows(records, since=day, until=day)}
        self.assertEqual("3.15", sess_by_id["11111111"]["estimated_cost"])
        self.assertEqual("0", sess_by_id["33333333"]["estimated_cost"])
        self.assertEqual("pending", sess_by_id["66666666"]["status"])

        # 3. card.build_summary (cost + prompt-cache savings)
        card_sum = card.build_summary(records, day, day)
        self.assertAlmostEqual(expected_total_cost, float(card_sum["total_cost"]), places=6)
        self.assertAlmostEqual(expected_cache_savings, float(card_sum["cache_savings"]), places=6)
        self.assertEqual(2_000_000, card_sum["unpriced_tokens"])

        # 4. projects_cli.build_projects
        proj_rep = projects_cli.build_projects(records, since=day, until=day, tz_name="UTC")
        proj_by_name = {p["project"]: p for p in proj_rep["projects"]}
        self.assertAlmostEqual(expected_total_cost, proj_rep["totals"]["cost_usd"], places=6)
        self.assertEqual(2_000_000, proj_rep["totals"]["unpriced_tokens"])
        self.assertAlmostEqual(3.15, proj_by_name["proj-neon"]["cost_usd"], places=6)
        self.assertAlmostEqual(1.575, proj_by_name["proj-hydrogen"]["cost_usd"], places=6)
        self.assertAlmostEqual(0.0, proj_by_name["proj-zen"]["cost_usd"], places=6)
        self.assertAlmostEqual(2.20, proj_by_name["proj-bare"]["cost_usd"], places=6)
        self.assertAlmostEqual(1.65, proj_by_name["proj-gem-ok"]["cost_usd"], places=6)
        self.assertIsNone(proj_by_name["proj-gem-blocked"]["cost_usd"])

        # 5. top.build_top
        top_rep = top.build_top(records, since=day, until=day, limit=10, today=date(2026, 12, 26))
        self.assertAlmostEqual(expected_total_cost, top_rep["totals"]["cost_usd"], places=6)
        self.assertEqual(2_000_000, top_rep["totals"]["unpriced_tokens"])
        top_by_sid = {row["session"]: row for row in top_rep["sessions"]}
        self.assertAlmostEqual(3.15, top_by_sid["11111111"]["cost_usd"], places=6)
        self.assertAlmostEqual(1.575, top_by_sid["22222222"]["cost_usd"], places=6)
        self.assertAlmostEqual(0.0, top_by_sid["33333333"]["cost_usd"], places=6)
        self.assertAlmostEqual(2.20, top_by_sid["44444444"]["cost_usd"], places=6)
        self.assertAlmostEqual(1.65, top_by_sid["55555555"]["cost_usd"], places=6)
        self.assertEqual(2_000_000, top_by_sid["66666666"]["unpriced_tokens"])

        # 6. diff_cli.build_diff & _bucket_cost
        diff_rep = diff_cli.build_diff(records, period="day", today=date(2026, 12, 26), tz_name="UTC")
        self.assertAlmostEqual(expected_total_cost, diff_rep["metrics"]["cost_usd"]["current"], places=6)
        self.assertEqual(2_000_000, diff_rep["metrics"]["unpriced_tokens"]["current"])
        rates_now = outcomes._reference_rates()
        self.assertEqual(
            Decimal("2.2"),
            diff_cli._bucket_cost({"priced_parts": {"openai/gpt-bare-only": [1_000_000, 0, 1_000_000, 0, 0]}}, rates_now),
        )
        self.assertEqual(
            Decimal("0"),
            diff_cli._bucket_cost({"priced_parts": {"gemini-4-alias": [1_000_000, 0, 0, 0, 0]}}, rates_now),
        )
        self.assertEqual(
            Decimal("0"),
            diff_cli._bucket_cost({"priced_parts": {"openai/gpt-bare-only": [1_000_000, 0, 0, 0, 0]}}, None),
        )

        # 7. audit_core._extract_priced_record, analyze_cache_efficiency, audit_cli.build_audit
        audit_rep = audit_cli.build_audit(records, period="day", today=date(2026, 12, 26), tz_name="UTC")
        self.assertAlmostEqual(expected_total_cost, audit_rep["metrics"]["cost_usd"]["current"], places=6)
        self.assertEqual(2_000_000, audit_rep["metrics"]["unpriced_tokens"]["current"])
        cache_eff = audit_core.analyze_cache_efficiency(records, rates_table=rates_now)
        self.assertEqual(5, cache_eff["priced_records"])
        self.assertEqual(1, cache_eff["unpriced_records"])
        self.assertAlmostEqual(expected_cache_savings, cache_eff["overall"]["gross_read_savings_usd"], places=6)

        # 8. compare_cli.simulate_model_mix (actual record rates vs target candidate replay)
        mix_default = compare_cli.simulate_model_mix(records, {"claude-opus-5.5": 100})
        self.assertEqual(5, mix_default["actual_priced_records"])
        self.assertEqual(1, mix_default["actual_unpriced_records"])
        self.assertAlmostEqual(expected_total_cost, mix_default["actual_cost_usd"], places=6)
        mix_injected = compare_cli.simulate_model_mix(
            records[:5], {"openai/gpt-bare-only": 100}, rates_table=rates_now,
        )
        self.assertTrue(mix_injected["actual_complete"])
        self.assertAlmostEqual(expected_total_cost, mix_injected["actual_cost_usd"], places=6)
        self.assertTrue(mix_injected["mix_complete"])
        self.assertAlmostEqual(11.0, mix_injected["mix_cost_usd"], places=6)
        # Target candidate model name alone must NOT falsely inherit zen_free or neon_reference,
        # while a legitimate LiteLLM gemini/ alias target matches rates_table=None identically.
        mix_no_leak = compare_cli.simulate_model_mix(
            records[:1], {"gemini-4-neon-s": 100}, rates_table=rates_now,
        )
        self.assertFalse(mix_no_leak["mix_complete"])
        self.assertFalse(mix_no_leak["allocations"][0]["priced"])
        mix_gem_default = compare_cli.simulate_model_mix([records[4]], {"gemini-4-alias": 100})
        mix_gem_injected = compare_cli.simulate_model_mix(
            [records[4]], {"gemini-4-alias": 100}, rates_table=rates_now,
        )
        self.assertEqual(mix_gem_default["mix_cost_usd"], mix_gem_injected["mix_cost_usd"])
        self.assertAlmostEqual(1.65, mix_gem_injected["mix_cost_usd"], places=6)

        # 9. doctor._ccr_model_builtin_priced
        self.assertTrue(doctor._ccr_model_builtin_priced({"model": "openai/gpt-bare-only", "input": 100, "output": 50}, rates_now))
        self.assertFalse(doctor._ccr_model_builtin_priced({"model": "gemini-4-alias", "input": 100, "output": 50}, rates_now))
        self.assertFalse(doctor._ccr_model_builtin_priced({"model": "gemini-4-neon-s", "input": 100, "output": 50}, rates_now))
        self.assertFalse(doctor._ccr_model_builtin_priced({"model": "claude-opus-5.5", "input": 100}, None))
