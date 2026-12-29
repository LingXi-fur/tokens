from __future__ import annotations

from tests import _hermetic  # noqa: F401

import contextlib
from datetime import date, datetime, timezone
from decimal import Decimal
import http.client
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

from tokens_cli import (
    cli,
    config,
    dashboard_payload,
    dashboard_wire,
    demo,
    live_dashboard,
    outcomes,
    pricing_catalog,
)


ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
DOCS_PRICING_JSON = ROOT / "docs" / "pricing.json"


def _sample_official():
    return {
        "schema": 1,
        "date": "2026-12-20",
        "currency": "USD",
        "vendors": {"acme": {"label": "Acme", "date": "2026-12-20", "url": "https://acme.example"}},
        "prices": {
            "acme-new-model": {
                "vendor": "acme",
                "date": "2026-12-20",
                "rates": ["1.5", "6", "0.15", "", "6"],
                "tier": "Official catalog tier",
            },
            "bad-negative": {
                "vendor": "acme",
                "rates": ["-1", "2", "", "", ""],
            },
            "bad-nan": {
                "vendor": "acme",
                "rates": ["NaN", "2", "", "", ""],
            },
            "bad-sci": {
                "vendor": "acme",
                "rates": ["1e3", "2", "", "", ""],
            },
            "claude-opus-5.5": {
                "vendor": "anthropic",
                "rates": ["999", "999", "999", "999", ""],
                "tier": "Must not override built-in",
            },
        },
    }


def _sample_litellm():
    return {
        "sample_spec": {"input_cost_per_token": 0.000001},
        "acme-new-model": {
            "litellm_provider": "acme",
            "input_cost_per_token": 0.000009,
            "output_cost_per_token": 0.000018,
        },
        "litellm-only-model": {
            "litellm_provider": "anthropic",
            "input_cost_per_token": 0.000003,
            "output_cost_per_token": 0.000015,
            "cache_read_input_token_cost": 0.0000003,
            "cache_creation_input_token_cost": 0.00000375,
        },
        "bad-litellm-neg": {
            "litellm_provider": "bad",
            "input_cost_per_token": -0.000001,
            "output_cost_per_token": 0.000002,
        },
        "bad-litellm-nan": {
            "litellm_provider": "bad",
            "input_cost_per_token": float("nan"),
            "output_cost_per_token": 0.000002,
        },
        "bad-litellm-inf": {
            "litellm_provider": "bad",
            "input_cost_per_token": float("inf"),
            "output_cost_per_token": 0.000002,
        },
    }


def _sample_openrouter():
    return {
        "data": [
            {
                "id": "vendor-x/openrouter-model",
                "pricing": {
                    "prompt": "0.000002",
                    "completion": "0.000008",
                    "input_cache_read": "0.0000002",
                    "input_cache_write": "",
                    "internal_reasoning": "0.000008",
                },
            },
            {
                "id": "vendor-x/dynamic-negative",
                "pricing": {
                    "prompt": "-1",
                    "completion": "-1",
                },
            },
        ]
    }


class PricingCatalogTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="tokens-pricing-test-")
        self.addCleanup(self._tmp.cleanup)
        self.cache_dir = os.path.join(self._tmp.name, "cache")
        os.makedirs(self.cache_dir)
        patcher = mock.patch.object(config, "CACHE_DIR", self.cache_dir)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _run_cli(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                rc = cli.main(argv)
            except SystemExit as exc:
                rc = exc.code
        return rc, out.getvalue(), err.getvalue()

    def test_validate_rate_and_per_token_conversion(self):
        self.assertEqual("", pricing_catalog.validate_rate(""))
        self.assertEqual("", pricing_catalog.validate_rate(None))
        self.assertEqual("0", pricing_catalog.validate_rate("0"))
        self.assertEqual("3.141592", pricing_catalog.validate_rate("3.141592"))
        for bad in ("-1", "-0.01", "NaN", "nan", "inf", "1e3", "1.1234567", "1000000001", True):
            with self.subTest(bad=bad):
                self.assertIsNone(pricing_catalog.validate_rate(bad))
        self.assertEqual("3", pricing_catalog._per_token_to_per_million(0.000003))
        self.assertEqual("0.3", pricing_catalog._per_token_to_per_million("0.0000003"))
        self.assertEqual("", pricing_catalog._per_token_to_per_million(None))
        self.assertIsNone(pricing_catalog._per_token_to_per_million(-0.000001))
        self.assertIsNone(pricing_catalog._per_token_to_per_million(float("nan")))
        self.assertIsNone(pricing_catalog._per_token_to_per_million(float("inf")))

    def test_https_static_url_guard_rejects_http_and_query_params(self):
        for bad in (
            "http://example.com/pricing.json",
            "file:///etc/passwd",
            "https://example.com/pricing.json?model=secret",
            "https://example.com/pricing.json#frag",
            "",
        ):
            with self.subTest(url=bad):
                with self.assertRaises(ValueError):
                    pricing_catalog._validate_https_static_url(bad)
        self.assertEqual(
            "https://example.com/pricing.json",
            pricing_catalog._validate_https_static_url("https://example.com/pricing.json"),
        )

    def test_docs_pricing_json_matches_builtin_cost_reference(self):
        self.assertTrue(DOCS_PRICING_JSON.is_file())
        data = json.loads(DOCS_PRICING_JSON.read_text(encoding="utf-8"))
        self.assertEqual(1, data["schema"])
        self.assertEqual("USD", data["currency"])
        parsed = pricing_catalog.parse_official_catalog(data)
        builtin = outcomes._builtin_reference_rates()
        aliases = getattr(outcomes._builtin_reference_rates, "_aliases", {})
        expected_models = set(builtin) - set(aliases)
        self.assertEqual(expected_models, set(parsed))
        self.assertNotIn("/Users/", DOCS_PRICING_JSON.read_text(encoding="utf-8"))

    def test_dual_source_merge_priority_and_openrouter_fallback(self):
        seen_urls = []
        seen_lock = threading.Lock()

        def fake_fetch_primary(url):
            with seen_lock:
                seen_urls.append(url)
            if url == pricing_catalog.OFFICIAL_URL:
                return _sample_official()
            if url == pricing_catalog.LITELLM_URL:
                return _sample_litellm()
            raise AssertionError(f"Unexpected fallback call: {url}")

        res = pricing_catalog.update_catalog(
            source="all",
            cache_dir=self.cache_dir,
            fetcher=fake_fetch_primary,
            now=datetime(2026, 12, 22, 8, 0, tzinfo=timezone.utc),
        )
        self.assertTrue(res["ok"])
        self.assertEqual(["official", "litellm"], res["sources"])
        self.assertCountEqual([pricing_catalog.OFFICIAL_URL, pricing_catalog.LITELLM_URL], seen_urls)

        cache_path = pricing_catalog.catalog_cache_path(self.cache_dir)
        self.assertTrue(os.path.isfile(cache_path))
        if os.name == "posix":
            self.assertEqual(0o600, stat.S_IMODE(os.stat(cache_path).st_mode))

        loaded = pricing_catalog.load_catalog(self.cache_dir)
        self.assertEqual("2026-12-22T08:00:00Z", loaded["updated_at"])
        prices = loaded["prices"]
        # Official wins over LiteLLM on overlapping model.
        self.assertEqual("official_catalog", prices["acme-new-model"]["catalog"])
        self.assertEqual(["1.5", "6", "0.15", "", "6"], prices["acme-new-model"]["rates"])
        # LiteLLM fills missing model.
        self.assertEqual("litellm", prices["litellm-only-model"]["catalog"])
        self.assertEqual(["3", "15", "0.3", "3.75", ""], prices["litellm-only-model"]["rates"])
        # Malicious/invalid entries dropped.
        for bad_key in ("bad-negative", "bad-nan", "bad-sci", "bad-litellm-neg",
                        "bad-litellm-nan", "bad-litellm-inf", "sample_spec"):
            self.assertNotIn(bad_key, prices)

        # Fallback to OpenRouter when LiteLLM fails.
        def fake_fetch_fallback(url):
            if url == pricing_catalog.OFFICIAL_URL:
                raise RuntimeError("boom")
            if url == pricing_catalog.LITELLM_URL:
                raise TimeoutError("timeout")
            if url == pricing_catalog.OPENROUTER_URL:
                return _sample_openrouter()
            raise AssertionError(url)

        res2 = pricing_catalog.update_catalog(
            source="all",
            cache_dir=self.cache_dir,
            fetcher=fake_fetch_fallback,
        )
        self.assertTrue(res2["ok"])
        self.assertEqual(["openrouter"], res2["sources"])
        loaded2 = pricing_catalog.load_catalog(self.cache_dir)
        self.assertIn("vendor-x/openrouter-model", loaded2["prices"])
        self.assertEqual(["2", "8", "0.2", "", "8"], loaded2["prices"]["vendor-x/openrouter-model"]["rates"])
        self.assertNotIn("vendor-x/dynamic-negative", loaded2["prices"])

        # All sources fail -> returns fetch_failed and preserves existing cache!
        res3 = pricing_catalog.update_catalog(
            source="all",
            cache_dir=self.cache_dir,
            fetcher=lambda _url: (_ for _ in ()).throw(OSError("down")),
        )
        self.assertFalse(res3["ok"])
        self.assertEqual("fetch_failed", res3["error"])
        self.assertIn("vendor-x/openrouter-model", pricing_catalog.load_catalog(self.cache_dir)["prices"])

    def test_offline_env_blocks_all_fetches(self):
        called = False

        def boom(_url):
            nonlocal called
            called = True
            raise AssertionError("fetcher must not be called when TOKENS_OFFLINE=1")

        res = pricing_catalog.update_catalog(
            source="all",
            cache_dir=self.cache_dir,
            fetcher=boom,
            env={"TOKENS_OFFLINE": "1"},
        )
        self.assertFalse(res["ok"])
        self.assertEqual("offline_disabled", res["error"])
        self.assertFalse(called)
        self.assertIsNone(pricing_catalog.load_catalog(self.cache_dir))

    def test_filter_trims_builtin_and_unused_models_and_outcomes_never_overrides_builtin(self):
        pricing_catalog.update_catalog(
            source="all",
            cache_dir=self.cache_dir,
            fetcher=lambda url: _sample_official() if url == pricing_catalog.OFFICIAL_URL else _sample_litellm(),
            now=datetime(2026, 12, 22, 8, 0, tzinfo=timezone.utc),
        )
        catalog = pricing_catalog.load_catalog(self.cache_dir)
        filtered = pricing_catalog.filter_catalog_for_models(
            catalog, ["claude-opus-5.5", "acme-new-model", "not-in-catalog"]
        )
        self.assertEqual("2026-12-22T08:00:00Z", filtered["updated_at"])
        self.assertEqual(["acme-new-model"], list(filtered["prices"]))

        # No cache -> None.
        self.assertIsNone(pricing_catalog.filter_catalog_for_models(None, ["acme-new-model"]))

        # Empty match with valid cache -> preserves updated_at with empty prices.
        empty_match = pricing_catalog.filter_catalog_for_models(catalog, ["claude-opus-5.5"])
        self.assertEqual({"updated_at": "2026-12-22T08:00:00Z", "prices": {}}, empty_match)

        # outcomes._reference_rates() uses catalog for unknown model but NEVER overrides built-in!
        rates = outcomes._reference_rates()
        self.assertEqual(
            [Decimal("4"), Decimal("20"), Decimal("0.20"), Decimal("5"), None],
            rates["claude-opus-5.5"],
        )
        self.assertEqual(
            [Decimal("1.5"), Decimal("6"), Decimal("0.15"), None, Decimal("6")],
            rates["acme-new-model"],
        )
        # canonical_model_name stays anchored strictly on built-in table.
        self.assertEqual("vendor/acme-new-model", outcomes.canonical_model_name("vendor/acme-new-model"))

    def test_dashboard_payload_and_wire_roundtrip(self):
        bundle = demo.build_demo(today=date(2026, 10, 1))
        records = list(bundle["records"])
        extra = dict(records[-1])
        extra["model"] = "litellm-only-model"
        records.append(extra)

        # Without cache -> pricing_catalog is None.
        with mock.patch("tokens_cli.dashboard_payload.readers.load_session_summaries", return_value={}), \
             mock.patch("tokens_cli.dashboard_payload.readers.build_session_index", return_value={}), \
             mock.patch("tokens_cli.dashboard_payload.readers.session_title", return_value=""):
            p_none = dashboard_payload.build_payload(
                records, since=bundle["since"], until=bundle["until"],
                sources=bundle["sources"], generated_at=bundle["generated_at"],
                session_titles=bundle["session_titles"], include_quota=False,
            )
        self.assertIsNone(p_none["pricing_catalog"])

        # With cache -> filtered pricing_catalog survives wire encode/decode.
        pricing_catalog.update_catalog(
            source="litellm",
            cache_dir=self.cache_dir,
            fetcher=lambda _url: _sample_litellm(),
            now=datetime(2026, 12, 22, 8, 0, tzinfo=timezone.utc),
        )
        with mock.patch("tokens_cli.dashboard_payload.readers.load_session_summaries", return_value={}), \
             mock.patch("tokens_cli.dashboard_payload.readers.build_session_index", return_value={}), \
             mock.patch("tokens_cli.dashboard_payload.readers.session_title", return_value=""):
            p_with = dashboard_payload.build_payload(
                records, since=bundle["since"], until=bundle["until"],
                sources=bundle["sources"], generated_at=bundle["generated_at"],
                session_titles=bundle["session_titles"], include_quota=False,
            )
        decoded = dashboard_wire.decode_payload(dashboard_wire.encode_payload(p_with))
        self.assertEqual(p_with["pricing_catalog"], decoded["pricing_catalog"])
        self.assertIn("litellm-only-model", decoded["pricing_catalog"]["prices"])
        self.assertNotIn("acme-new-model", decoded["pricing_catalog"]["prices"])

    def test_cli_update_status_clear_and_help(self):
        rc_help_en, out_en, _ = self._run_cli(["pricing", "--help"])
        self.assertEqual(0, rc_help_en)
        self.assertIn("update", out_en)
        self.assertIn("Examples:", out_en)

        rc_help_zh, out_zh, _ = self._run_cli(["pricing", "--help", "--lang", "zh"])
        self.assertEqual(0, rc_help_zh)
        self.assertIn("示例", out_zh)

        rc_st, out_st, _ = self._run_cli(["pricing", "status", "--json"])
        self.assertEqual(0, rc_st)
        st = json.loads(out_st)
        self.assertFalse(st["exists"])
        self.assertEqual(0, st["total_count"])

        with mock.patch.object(pricing_catalog, "_https_get_json", side_effect=lambda url: _sample_official() if url == pricing_catalog.OFFICIAL_URL else _sample_litellm()):
            rc_up, out_up, err_up = self._run_cli(["pricing", "update", "--json"])
        self.assertEqual(0, rc_up, err_up)
        up = json.loads(out_up)
        self.assertTrue(up["ok"])
        self.assertEqual(["official", "litellm"], up["sources"])

        rc_st2, out_st2, _ = self._run_cli(["pricing", "status", "--lang", "zh"])
        self.assertEqual(0, rc_st2)
        self.assertIn("已缓存", out_st2)

        rc_cl, out_cl, _ = self._run_cli(["pricing", "clear", "--json"])
        self.assertEqual(0, rc_cl)
        self.assertTrue(json.loads(out_cl)["removed"])
        self.assertIsNone(pricing_catalog.load_catalog(self.cache_dir))

    def test_cli_registers_pricing_lazily(self):
        self.assertIn("pricing", cli.RANGES)
        self.assertEqual(".pricing_catalog", cli._LAZY_MODULES["pricing_catalog"])
        code = (
            "import sys\n"
            "from tokens_cli import cli\n"
            "try:\n"
            "    cli.main(['pricing', '--help'])\n"
            "except SystemExit as e:\n"
            "    assert e.code == 0\n"
            "heavy = [m for m in ('tokens_cli.readers', 'tokens_cli.outcomes', "
            "'tokens_cli.report_dashboard') if m in sys.modules]\n"
            "assert 'tokens_cli.pricing_catalog' in sys.modules and not heavy, heavy\n"
        )
        proc = subprocess.run(
            [sys.executable, "-c", code],
            env={
                **({"SystemRoot": os.environ["SystemRoot"]} if "SystemRoot" in os.environ else {}),
                "USERPROFILE": self._tmp.name,
                "HOME": self._tmp.name,
                "PYTHONPATH": str(SRC),
                "TZ": "UTC",
                "LANG": "C.UTF-8",
                "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            },
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(0, proc.returncode, proc.stderr + proc.stdout)

    def test_live_server_post_refresh_security_cooldown_and_instant_snapshot_update(self):
        bundle = demo.build_demo(today=date(2026, 10, 1))
        records = list(bundle["records"])
        extra = dict(records[-1])
        extra["model"] = "litellm-only-model"
        records.append(extra)

        with mock.patch("tokens_cli.dashboard_payload.readers.load_session_summaries", return_value={}), \
             mock.patch("tokens_cli.dashboard_payload.readers.build_session_index", return_value={}), \
             mock.patch("tokens_cli.dashboard_payload.readers.session_title", return_value=""):
            payload = dashboard_payload.build_payload(
                records, since=bundle["since"], until=bundle["until"],
                sources=bundle["sources"], generated_at=bundle["generated_at"],
                session_titles=bundle["session_titles"], include_quota=False,
            )

        dashboard = live_dashboard.LiveDashboard(["claude"], use_cache=False)
        dashboard._wire = dashboard_wire.encode_payload(payload)
        dashboard._has_snapshot = True
        dashboard._snapshot_id = payload["snapshot"]["id"]
        dashboard._revision = 1
        scan_mock = mock.patch("tokens_cli.live_dashboard.readers.read_all", side_effect=AssertionError("must not rescan logs"))
        scan_mock.start()
        self.addCleanup(scan_mock.stop)

        # Start server without spawning background scan loop.
        with mock.patch.object(dashboard, "start"):
            server = live_dashboard.LiveDashboardServer(0, dashboard, 300.0)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join, 5)
        self.addCleanup(server.shutdown)

        def post(path, body=None, headers=None):
            conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
            hdrs = dict(headers or {})
            raw = None
            if body is not None:
                raw = body if isinstance(body, (bytes, str)) else json.dumps(body)
                hdrs.setdefault("Content-Type", "application/json")
            conn.request("POST", path, body=raw, headers=hdrs)
            resp = conn.getresponse()
            data = resp.read()
            conn.close()
            return resp, data

        # 1. Cross-site / bad Host -> 403 empty with security headers.
        r_host, b_host = post("/api/pricing/refresh", headers={"Host": "evil.example", "X-Tokens-Request": "1"})
        self.assertEqual(403, r_host.status)
        self.assertEqual(b"", b_host)
        self.assertEqual("no-store", r_host.getheader("Cache-Control"))

        r_xs, b_xs = post("/api/pricing/refresh", headers={"Sec-Fetch-Site": "cross-site", "X-Tokens-Request": "1"})
        self.assertEqual(403, r_xs.status)
        self.assertEqual(b"", b_xs)

        # 2. Wrong POST path -> 405 empty.
        r_405, b_405 = post("/api/status", headers={"X-Tokens-Request": "1"})
        self.assertEqual(405, r_405.status)
        self.assertEqual(b"", b_405)

        # 3. Missing CSRF header -> 403 empty.
        r_csrf, b_csrf = post("/api/pricing/refresh")
        self.assertEqual(403, r_csrf.status)
        self.assertEqual(b"", b_csrf)

        # 4. TOKENS_OFFLINE=1 -> 503 offline_disabled JSON.
        with mock.patch.dict(os.environ, {"TOKENS_OFFLINE": "1"}, clear=False):
            r_off, b_off = post("/api/pricing/refresh", headers={"X-Tokens-Request": "1"})
        self.assertEqual(503, r_off.status)
        self.assertEqual("offline_disabled", json.loads(b_off)["error"])

        # 5. Valid POST refreshes catalog, swaps snapshot wire, bumps revision without rescanning!
        with mock.patch.object(pricing_catalog, "_https_get_json", side_effect=lambda url: _sample_official() if url == pricing_catalog.OFFICIAL_URL else _sample_litellm()):
            r_ok, b_ok = post("/api/pricing/refresh", headers={"X-Tokens-Request": "1"})
        self.assertEqual(200, r_ok.status)
        ok_data = json.loads(b_ok)
        self.assertTrue(ok_data["ok"])
        self.assertEqual(1, ok_data["matched_count"])
        self.assertEqual(2, ok_data["revision"])
        self.assertEqual(["official", "litellm"], ok_data["sources"])
        decoded = dashboard_wire.decode_payload(dashboard.response()["wire"])
        self.assertIn("litellm-only-model", decoded["pricing_catalog"]["prices"])

        # 6. Cooldown within 60s -> 429; force=true bypasses cooldown!
        r_cool, b_cool = post("/api/pricing/refresh", headers={"X-Tokens-Request": "1"})
        self.assertEqual(429, r_cool.status)
        self.assertEqual("cooldown", json.loads(b_cool)["error"])

        with mock.patch.object(pricing_catalog, "_https_get_json", side_effect=lambda url: _sample_official() if url == pricing_catalog.OFFICIAL_URL else _sample_litellm()):
            r_force, b_force = post(
                "/api/pricing/refresh",
                body={"force": True},
                headers={"X-Tokens-Request": "1"},
            )
        self.assertEqual(200, r_force.status)
        self.assertEqual(3, json.loads(b_force)["revision"])

        # 7. Malformed JSON body -> 400.
        r_bad, b_bad = post("/api/pricing/refresh", body="{bad", headers={"X-Tokens-Request": "1"})
        self.assertEqual(400, r_bad.status)
        self.assertEqual(b"", b_bad)

    def test_litellm_first_party_prefix_indexing_and_reseller_exclusion(self):
        raw_litellm = {
            "anthropic/claude-custom-x": {
                "litellm_provider": "anthropic",
                "input_cost_per_token": 0.000002,
                "output_cost_per_token": 0.000010,
            },
            "openai/gpt-custom-x": {
                "litellm_provider": "openai",
                "input_cost_per_token": 0.000001,
                "output_cost_per_token": 0.000004,
            },
            "gemini/gemini-custom-x": {
                "litellm_provider": "gemini",
                "input_cost_per_token": 0.0000005,
                "output_cost_per_token": 0.000002,
            },
            "google/gemini-google-x": {
                "litellm_provider": "google",
                "input_cost_per_token": 0.0000005,
                "output_cost_per_token": 0.000002,
            },
            "deepseek/deepseek-custom-x": {
                "litellm_provider": "deepseek",
                "input_cost_per_token": 0.0000002,
                "output_cost_per_token": 0.000001,
            },
            "moonshot/kimi-custom-x": {
                "litellm_provider": "moonshot",
                "input_cost_per_token": 0.000001,
                "output_cost_per_token": 0.000003,
            },
            "zai/glm-custom-x": {
                "litellm_provider": "zai",
                "input_cost_per_token": 0.000001,
                "output_cost_per_token": 0.000004,
            },
            "zhipu/glm-zhipu-x": {
                "litellm_provider": "zhipu",
                "input_cost_per_token": 0.000001,
                "output_cost_per_token": 0.000004,
            },
            "stepfun/step-custom-x": {
                "litellm_provider": "stepfun",
                "input_cost_per_token": 0.000001,
                "output_cost_per_token": 0.000002,
            },
            # Prefixed appears before exact bare -> exact bare MUST win.
            "anthropic/claude-exact-wins": {
                "litellm_provider": "anthropic",
                "input_cost_per_token": 0.000009,
                "output_cost_per_token": 0.000090,
            },
            "claude-exact-wins": {
                "litellm_provider": "anthropic",
                "input_cost_per_token": 0.000003,
                "output_cost_per_token": 0.000015,
            },
            # Resellers must keep exact keys and NEVER populate bare suffixes.
            "bedrock/claude-resold-x": {
                "litellm_provider": "bedrock",
                "input_cost_per_token": 0.000004,
                "output_cost_per_token": 0.000020,
            },
            "azure/gpt-resold-x": {
                "litellm_provider": "azure",
                "input_cost_per_token": 0.000005,
                "output_cost_per_token": 0.000025,
            },
            "vertex_ai/llama-resold-x": {
                "litellm_provider": "vertex_ai",
                "input_cost_per_token": 0.000006,
                "output_cost_per_token": 0.000030,
            },
            "vertex_ai/gpt-resold-x": {
                "litellm_provider": "vertex_ai",
                "input_cost_per_token": 0.000006,
                "output_cost_per_token": 0.000030,
            },
            "vertex_ai/mistral-resold-x": {
                "litellm_provider": "vertex_ai",
                "input_cost_per_token": 0.000004,
                "output_cost_per_token": 0.000020,
            },
            "vertex_ai/us/gemini-regional-x": {
                "litellm_provider": "vertex_ai",
                "input_cost_per_token": 0.000004,
                "output_cost_per_token": 0.000020,
            },
            "together_ai/deepseek-resold-x": {
                "litellm_provider": "together_ai",
                "input_cost_per_token": 0.000007,
                "output_cost_per_token": 0.000035,
            },
            # vertex_ai/gemini-* and vertex_ai/claude-* act as lower-priority fallbacks.
            "vertex_ai/gemini-3-pro-preview": {
                "litellm_provider": "vertex_ai-language-models",
                "input_cost_per_token": 0.000002,
                "output_cost_per_token": 0.000012,
                "cache_read_input_token_cost": 0.0000002,
            },
            "vertex_ai/claude-vertex-only": {
                "litellm_provider": "vertex_ai-anthropic_models",
                "input_cost_per_token": 0.000003,
                "output_cost_per_token": 0.000015,
            },
            # First-party gemini/ MUST beat vertex_ai/gemini-* fallback.
            "vertex_ai/gemini-first-party-wins": {
                "litellm_provider": "vertex_ai-language-models",
                "input_cost_per_token": 0.000009,
                "output_cost_per_token": 0.000090,
            },
            "gemini/gemini-first-party-wins": {
                "litellm_provider": "gemini",
                "input_cost_per_token": 0.000001,
                "output_cost_per_token": 0.000005,
            },
            # Exact bare MUST beat vertex_ai/claude-*.
            "vertex_ai/claude-vertex-loses-to-bare": {
                "litellm_provider": "vertex_ai-anthropic_models",
                "input_cost_per_token": 0.000008,
                "output_cost_per_token": 0.000080,
            },
            "claude-vertex-loses-to-bare": {
                "litellm_provider": "anthropic",
                "input_cost_per_token": 0.0000025,
                "output_cost_per_token": 0.0000125,
            },
        }
        parsed = pricing_catalog.parse_litellm_catalog(raw_litellm, fallback_date="2026-12-22")

        for prefixed, bare in (
            ("anthropic/claude-custom-x", "claude-custom-x"),
            ("openai/gpt-custom-x", "gpt-custom-x"),
            ("gemini/gemini-custom-x", "gemini-custom-x"),
            ("google/gemini-google-x", "gemini-google-x"),
            ("deepseek/deepseek-custom-x", "deepseek-custom-x"),
            ("moonshot/kimi-custom-x", "kimi-custom-x"),
            ("zai/glm-custom-x", "glm-custom-x"),
            ("zhipu/glm-zhipu-x", "glm-zhipu-x"),
            ("stepfun/step-custom-x", "step-custom-x"),
        ):
            with self.subTest(prefixed=prefixed):
                self.assertIn(prefixed, parsed)
                self.assertIn(bare, parsed)
                self.assertEqual(parsed[prefixed]["rates"], parsed[bare]["rates"])

        # Exact bare entry wins over prefixed entry.
        self.assertEqual(["3", "15", "", "", ""], parsed["claude-exact-wins"]["rates"])
        self.assertEqual(["9", "90", "", "", ""], parsed["anthropic/claude-exact-wins"]["rates"])

        # Reseller prefixes and non-first-party vertex_ai models never leak bare keys.
        for prefixed, bare in (
            ("bedrock/claude-resold-x", "claude-resold-x"),
            ("azure/gpt-resold-x", "gpt-resold-x"),
            ("vertex_ai/llama-resold-x", "llama-resold-x"),
            ("vertex_ai/gpt-resold-x", "gpt-resold-x"),
            ("vertex_ai/mistral-resold-x", "mistral-resold-x"),
            ("vertex_ai/us/gemini-regional-x", "gemini-regional-x"),
            ("together_ai/deepseek-resold-x", "deepseek-resold-x"),
        ):
            with self.subTest(reseller=prefixed):
                self.assertIn(prefixed, parsed)
                self.assertNotIn(bare, parsed)

        # vertex_ai/gemini-* and vertex_ai/claude-* populate bare fallbacks at lower priority.
        self.assertEqual(["2", "12", "0.2", "", ""], parsed["gemini-3-pro-preview"]["rates"])
        self.assertEqual(["3", "15", "", "", ""], parsed["claude-vertex-only"]["rates"])
        self.assertEqual(["1", "5", "", "", ""], parsed["gemini-first-party-wins"]["rates"])
        self.assertEqual(["2.5", "12.5", "", "", ""], parsed["claude-vertex-loses-to-bare"]["rates"])

        # Official catalog overrides LiteLLM bare entry when merged.
        raw_official = {
            "schema": 1,
            "date": "2026-12-22",
            "prices": {
                "claude-custom-x": {
                    "vendor": "anthropic",
                    "rates": ["1.25", "6.25", "0.125", "", ""],
                },
            },
        }
        pricing_catalog.update_catalog(
            source="all",
            cache_dir=self.cache_dir,
            fetcher=lambda url: raw_official if url == pricing_catalog.OFFICIAL_URL else raw_litellm,
            now=datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc),
        )
        loaded = pricing_catalog.load_catalog(self.cache_dir)
        self.assertEqual("official_catalog", loaded["prices"]["claude-custom-x"]["catalog"])
        self.assertEqual(["1.25", "6.25", "0.125", "", ""], loaded["prices"]["claude-custom-x"]["rates"])

        # Exact prices win. A bare price cannot fill in missing reseller rates.
        self.assertEqual(
            ["9", "90", "", "", ""],
            pricing_catalog.lookup_catalog_entry(loaded, "anthropic/claude-exact-wins")["rates"],
        )
        for name in ("custom-router/claude-exact-wins", "bedrock/claude-exact-wins",
                     "azure/gpt-custom-x", "/gpt-custom-x", "anthropic/gpt-custom-x",
                     "a/b/claude-exact-wins", "claude-exact-win"):
            with self.subTest(unmatched=name):
                self.assertIsNone(pricing_catalog.lookup_catalog_entry(loaded, name))
        bare_only = {"prices": {"gpt-custom-x": loaded["prices"]["gpt-custom-x"]}}
        filtered = pricing_catalog.filter_catalog_for_models(
            bare_only, ["custom-router/gpt-custom-x", "openai/gpt-custom-x", "azure/gpt-custom-x"]
        )
        self.assertEqual({"openai/gpt-custom-x"}, set(filtered["prices"]))
        self.assertEqual(["1", "4", "", "", ""], filtered["prices"]["openai/gpt-custom-x"]["rates"])
        self.assertIn("deepseek-custom-x", pricing_catalog.filter_catalog_for_models(
            loaded, ["deepseek-custom-x"]
        )["prices"])
        self.assertIsNotNone(pricing_catalog.lookup_catalog_entry(loaded, "azure/gpt-resold-x"))

        # outcomes._reference_rates exposes bare key even from a legacy cache containing only prefixed keys.
        legacy_catalog = {
            "schema": 1,
            "updated_at": "2026-12-22T12:00:00Z",
            "sources": ["litellm"],
            "prices": {
                "anthropic/legacy-only-model": {
                    "vendor": "anthropic",
                    "rates": ["2.5", "12.5", "0.25", "", ""],
                    "catalog": "litellm",
                    "catalog_label": "LiteLLM",
                    "date": "2026-12-22",
                    "tier": "Catalog rate (LiteLLM)",
                },
                "bedrock/legacy-resold-model": {
                    "vendor": "bedrock",
                    "rates": ["8", "40", "", "", ""],
                    "catalog": "litellm",
                    "catalog_label": "LiteLLM",
                    "date": "2026-12-22",
                    "tier": "Catalog rate (LiteLLM)",
                },
                "vertex_ai/gemini-legacy-preview": {
                    "vendor": "vertex_ai-language-models",
                    "rates": ["2", "12", "0.2", "", ""],
                    "catalog": "litellm",
                    "catalog_label": "LiteLLM",
                    "date": "2026-12-22",
                    "tier": "Catalog rate (LiteLLM)",
                },
                "vertex_ai/llama-legacy-resold": {
                    "vendor": "vertex_ai",
                    "rates": ["5", "20", "", "", ""],
                    "catalog": "litellm",
                    "catalog_label": "LiteLLM",
                    "date": "2026-12-22",
                    "tier": "Catalog rate (LiteLLM)",
                },
            },
        }
        pricing_catalog.save_catalog(legacy_catalog, cache_dir=self.cache_dir)
        rates = outcomes._reference_rates()
        self.assertEqual([Decimal("2.5"), Decimal("12.5"), Decimal("0.25"), None, None], rates["legacy-only-model"])
        self.assertEqual([Decimal("2"), Decimal("12"), Decimal("0.2"), None, None], rates["gemini-legacy-preview"])
        self.assertIn("bedrock/legacy-resold-model", rates)
        self.assertNotIn("legacy-resold-model", rates)
        self.assertIn("vertex_ai/llama-legacy-resold", rates)
        self.assertNotIn("llama-legacy-resold", rates)

    def test_filter_never_lets_cached_bare_rate_override_builtin_for_prefixed_model(self):
        catalog = {
            "updated_at": "2026-12-23T00:00:00Z",
            "prices": {
                "claude-opus-5.5": {
                    "vendor": "anthropic",
                    "rates": ["999", "999", "999", "999", ""],
                    "catalog": "litellm",
                    "catalog_label": "LiteLLM",
                    "date": "2026-12-23",
                    "tier": "Catalog rate (LiteLLM)",
                },
                "custom-new-model": {
                    "vendor": "anthropic",
                    "rates": ["2", "8", "", "", ""],
                    "catalog": "litellm",
                    "catalog_label": "LiteLLM",
                    "date": "2026-12-23",
                    "tier": "Catalog rate (LiteLLM)",
                },
            },
        }
        filtered = pricing_catalog.filter_catalog_for_models(
            catalog, ["anthropic/claude-opus-5.5", "anthropic/custom-new-model"]
        )
        self.assertNotIn("anthropic/claude-opus-5.5", filtered["prices"])
        self.assertIn("anthropic/custom-new-model", filtered["prices"])

    def test_forward_bare_expansion_and_reseller_guards_in_lookup_and_filter(self):
        # Catalog containing only prefixed keys (e.g. OpenRouter / legacy LiteLLM cache),
        # with no pre-expanded bare entries.
        prefixed_only_a = {
            "updated_at": "2026-12-23T00:00:00Z",
            "prices": {
                "deepseek/deepseek-or-only": {
                    "vendor": "deepseek",
                    "rates": ["0.3", "1.2", "0.006", "", "1.2"],
                    "catalog": "openrouter",
                    "catalog_label": "OpenRouter",
                    "date": "2026-12-23",
                    "tier": "Catalog rate (OpenRouter)",
                },
                "google/gemini-order-bare": {
                    "vendor": "google",
                    "rates": ["9", "90", "", "", ""],
                    "catalog": "openrouter",
                    "catalog_label": "OpenRouter",
                    "date": "2026-12-23",
                    "tier": "Catalog rate (OpenRouter)",
                },
                "gemini/gemini-order-bare": {
                    "vendor": "gemini",
                    "rates": ["1", "5", "", "", ""],
                    "catalog": "litellm",
                    "catalog_label": "LiteLLM",
                    "date": "2026-12-23",
                    "tier": "Catalog rate (LiteLLM)",
                },
                "vertex_ai/gemini-order-bare": {
                    "vendor": "vertex_ai-language-models",
                    "rates": ["8", "80", "", "", ""],
                    "catalog": "litellm",
                    "catalog_label": "LiteLLM",
                    "date": "2026-12-23",
                    "tier": "Catalog rate (LiteLLM)",
                },
                "vertex_ai/gemini-v-only": {
                    "vendor": "vertex_ai-language-models",
                    "rates": ["2", "12", "0.2", "", ""],
                    "catalog": "litellm",
                    "catalog_label": "LiteLLM",
                    "date": "2026-12-23",
                    "tier": "Catalog rate (LiteLLM)",
                },
                "Vertex_AI/Claude-Mixed-Only": {
                    "vendor": "vertex_ai-anthropic_models",
                    "rates": ["3", "15", "", "", ""],
                    "catalog": "litellm",
                    "catalog_label": "LiteLLM",
                    "date": "2026-12-23",
                    "tier": "Catalog rate (LiteLLM)",
                },
                "gemini/gemini-alias-prefixed": {
                    "vendor": "gemini",
                    "rates": ["1.5", "7.5", "0.15", "", "7.5"],
                    "catalog": "litellm",
                    "catalog_label": "LiteLLM",
                    "date": "2026-12-23",
                    "tier": "LiteLLM alias → gemini/gemini-base",
                },
                "anthropic/claude-opus-5.5": {
                    "vendor": "anthropic",
                    "rates": ["999", "999", "", "", ""],
                    "catalog": "openrouter",
                    "catalog_label": "OpenRouter",
                    "date": "2026-12-23",
                    "tier": "Catalog rate (OpenRouter)",
                },
                # Third-party resellers must NEVER expand to bare names.
                "bedrock/claude-resold-only": {
                    "vendor": "bedrock",
                    "rates": ["4", "20", "", "", ""],
                    "catalog": "litellm",
                    "catalog_label": "LiteLLM",
                    "date": "2026-12-23",
                    "tier": "Catalog rate (LiteLLM)",
                },
                "together_ai/deepseek-resold-only": {
                    "vendor": "together_ai",
                    "rates": ["7", "35", "", "", ""],
                    "catalog": "litellm",
                    "catalog_label": "LiteLLM",
                    "date": "2026-12-23",
                    "tier": "Catalog rate (LiteLLM)",
                },
                "azure/gpt-resold-only": {
                    "vendor": "azure",
                    "rates": ["5", "25", "", "", ""],
                    "catalog": "litellm",
                    "catalog_label": "LiteLLM",
                    "date": "2026-12-23",
                    "tier": "Catalog rate (LiteLLM)",
                },
                "vertex_ai/llama-resold-only": {
                    "vendor": "vertex_ai",
                    "rates": ["6", "30", "", "", ""],
                    "catalog": "litellm",
                    "catalog_label": "LiteLLM",
                    "date": "2026-12-23",
                    "tier": "Catalog rate (LiteLLM)",
                },
            },
        }
        prefixed_only_b = {
            "updated_at": prefixed_only_a["updated_at"],
            "prices": dict(reversed(list(prefixed_only_a["prices"].items()))),
        }

        for cat in (prefixed_only_a, prefixed_only_b):
            self.assertEqual(
                ["0.3", "1.2", "0.006", "", "1.2"],
                pricing_catalog.lookup_catalog_entry(cat, "deepseek-or-only")["rates"],
            )
            # Deterministic priority: gemini/ beats google/ and vertex_ai/.
            self.assertEqual(
                ["1", "5", "", "", ""],
                pricing_catalog.lookup_catalog_entry(cat, "gemini-order-bare")["rates"],
            )
            # vertex_ai/gemini-* and vertex_ai/claude-* work as lower-priority fallbacks.
            self.assertEqual(
                ["2", "12", "0.2", "", ""],
                pricing_catalog.lookup_catalog_entry(cat, "gemini-v-only")["rates"],
            )
            self.assertEqual(
                ["3", "15", "", "", ""],
                pricing_catalog.lookup_catalog_entry(cat, "claude-mixed-only")["rates"],
            )
            # LiteLLM alias tier metadata is preserved for CostCore source gating.
            alias_entry = pricing_catalog.lookup_catalog_entry(cat, "gemini-alias-prefixed")
            self.assertIsNotNone(alias_entry)
            self.assertEqual("LiteLLM alias → gemini/gemini-base", alias_entry["tier"])
            # Resellers and mismatched first-party prefixes never expand.
            for rejected in (
                "claude-resold-only",
                "deepseek-resold-only",
                "gpt-resold-only",
                "llama-resold-only",
                "openai/deepseek-or-only",
                "bedrock/deepseek-or-only",
            ):
                with self.subTest(rejected=rejected):
                    self.assertIsNone(pricing_catalog.lookup_catalog_entry(cat, rejected))
            # Exact reseller keys still resolve directly.
            self.assertEqual(
                ["4", "20", "", "", ""],
                pricing_catalog.lookup_catalog_entry(cat, "bedrock/claude-resold-only")["rates"],
            )

        filtered = pricing_catalog.filter_catalog_for_models(
            prefixed_only_a,
            [
                "deepseek-or-only",
                "gemini-order-bare",
                "gemini-v-only",
                "claude-mixed-only",
                "gemini-alias-prefixed",
                "claude-opus-5.5",
                "anthropic/claude-opus-5.5",
                "claude-resold-only",
                "deepseek-resold-only",
                "gpt-resold-only",
                "llama-resold-only",
                "bedrock/claude-resold-only",
            ],
            include_overrides=False,
        )
        self.assertEqual(
            {
                "deepseek-or-only",
                "gemini-order-bare",
                "gemini-v-only",
                "claude-mixed-only",
                "gemini-alias-prefixed",
                "anthropic/claude-opus-5.5",
                "bedrock/claude-resold-only",
            },
            set(filtered["prices"]),
        )
        # Built-in bare model is never shadowed by OpenRouter prefixed entry.
        self.assertNotIn("claude-opus-5.5", filtered["prices"])

    def test_filter_large_catalog_dedup_and_vertex_index_parity(self):
        prices = {}
        for i in range(2500):
            prices[f"bedrock/model-{i:04d}"] = {
                "vendor": "bedrock",
                "rates": ["4", "20", "", "", ""],
                "catalog": "litellm",
                "catalog_label": "LiteLLM",
                "date": "2026-12-26",
                "tier": "Catalog rate (LiteLLM)",
            }
        for i in range(300):
            prices[f"deepseek/ds-{i:04d}"] = {
                "vendor": "deepseek",
                "rates": ["0.3", "1.2", "", "", ""],
                "catalog": "openrouter",
                "catalog_label": "OpenRouter",
                "date": "2026-12-26",
                "tier": "Catalog rate (OpenRouter)",
            }
        for i in range(200):
            prices[f"vertex_ai/gemini-v-{i:04d}"] = {
                "vendor": "vertex_ai-language-models",
                "rates": ["2", "12", "", "", ""],
                "catalog": "litellm",
                "catalog_label": "LiteLLM",
                "date": "2026-12-26",
                "tier": "Catalog rate (LiteLLM)",
            }
        # Mixed-case collision where lexicographically first key wins deterministically.
        prices["Vertex_AI/Gemini-Case-Win"] = {
            "vendor": "vertex_ai-language-models",
            "rates": ["1.25", "5", "", "", ""],
            "catalog": "litellm",
            "catalog_label": "LiteLLM",
            "date": "2026-12-26",
            "tier": "Catalog rate (LiteLLM)",
        }
        prices["vertex_ai/gemini-case-win"] = {
            "vendor": "vertex_ai-language-models",
            "rates": ["9", "90", "", "", ""],
            "catalog": "litellm",
            "catalog_label": "LiteLLM",
            "date": "2026-12-26",
            "tier": "Catalog rate (LiteLLM)",
        }
        large_catalog = {"updated_at": "2026-12-26T00:00:00Z", "prices": prices}

        # 1. Queries without vertex_ai fallback never build the vertex index.
        non_vertex_models = ([f"ds-{i:04d}" for i in range(25)] + [f"model-{i:04d}" for i in range(25)]) * 4
        with mock.patch.object(
            pricing_catalog,
            "_build_vertex_bare_index",
            wraps=pricing_catalog._build_vertex_bare_index,
        ) as idx_spy:
            res_nv = pricing_catalog.filter_catalog_for_models(
                large_catalog, non_vertex_models, include_overrides=False,
            )
        self.assertEqual(0, idx_spy.call_count)
        self.assertEqual(25, len(res_nv["prices"]))
        self.assertNotIn("model-0000", res_nv["prices"])

        # 2. 400 duplicated mixed models build the vertex index at most once and
        # match single-item lookup_catalog_entry() 100%.
        unique_models = (
            [f"ds-{i:04d}" for i in range(25)]
            + [f"gemini-v-{i:04d}" for i in range(25)]
            + [f"gemini-miss-{i:04d}" for i in range(25)]
            + [f"claude-miss-{i:04d}" for i in range(25)]
            + ["gemini-case-win", "model-0001"]
        )
        duplicated_models = unique_models * 4
        with mock.patch.object(
            pricing_catalog,
            "_build_vertex_bare_index",
            wraps=pricing_catalog._build_vertex_bare_index,
        ) as idx_spy:
            res_batch = pricing_catalog.filter_catalog_for_models(
                large_catalog, duplicated_models, include_overrides=False,
            )
        self.assertEqual(1, idx_spy.call_count)
        self.assertEqual(51, len(res_batch["prices"]))
        self.assertEqual(["1.25", "5", "", "", ""], res_batch["prices"]["gemini-case-win"]["rates"])
        for name in unique_models:
            expected = pricing_catalog.lookup_catalog_entry(large_catalog, name)
            self.assertEqual(expected, res_batch["prices"].get(name), name)

    def test_vertex_ai_case_insensitive_and_parse_order_deterministic(self):
        self.assertEqual(
            "gemini-3-pro-preview",
            pricing_catalog.vertex_ai_bare_name("Vertex_AI/Gemini-3-Pro-Preview"),
        )
        self.assertEqual(
            "claude-vertex-test",
            pricing_catalog.vertex_ai_bare_name("VERTEX_AI/Claude-Vertex-Test"),
        )
        self.assertIsNone(pricing_catalog.vertex_ai_bare_name("Vertex_AI/Llama-3"))

        entries_a = {
            "google/gemini-order-test": {
                "litellm_provider": "google",
                "input_cost_per_token": 0.000009,
                "output_cost_per_token": 0.000090,
            },
            "gemini/gemini-order-test": {
                "litellm_provider": "gemini",
                "input_cost_per_token": 0.000001,
                "output_cost_per_token": 0.000005,
            },
            "Vertex_AI/Gemini-Mixed-Case": {
                "litellm_provider": "vertex_ai-language-models",
                "input_cost_per_token": 0.000002,
                "output_cost_per_token": 0.000010,
            },
            "gemini/gemini-alias-order": {"alias_of": "gemini/gemini-order-test"},
        }
        entries_b = dict(reversed(list(entries_a.items())))
        parsed_a = pricing_catalog.parse_litellm_catalog(entries_a, fallback_date="2026-12-23")
        parsed_b = pricing_catalog.parse_litellm_catalog(entries_b, fallback_date="2026-12-23")
        self.assertEqual(parsed_a, parsed_b)
        self.assertEqual(["1", "5", "", "", ""], parsed_a["gemini-order-test"]["rates"])
        self.assertEqual(["2", "10", "", "", ""], parsed_a["gemini-mixed-case"]["rates"])
        self.assertEqual(["1", "5", "", "", ""], parsed_a["gemini-alias-order"]["rates"])

    def test_parallel_fetch_and_sanitized_error_classification(self):
        import urllib.error

        both_started = threading.Barrier(2, timeout=2.0)

        def concurrent_fetcher(url):
            if url in (pricing_catalog.OFFICIAL_URL, pricing_catalog.LITELLM_URL):
                both_started.wait()
            if url == pricing_catalog.OFFICIAL_URL:
                return _sample_official()
            if url == pricing_catalog.LITELLM_URL:
                return _sample_litellm()
            raise AssertionError(f"Unexpected fallback call: {url}")

        res = pricing_catalog.update_catalog(
            source="all",
            cache_dir=self.cache_dir,
            fetcher=concurrent_fetcher,
            now=datetime(2026, 12, 22, 9, 0, tzinfo=timezone.utc),
        )
        self.assertTrue(res["ok"])
        self.assertEqual(["official", "litellm"], res["sources"])

        # Sanitized error classification never leaks raw URLs or headers.
        self.assertEqual("timeout", pricing_catalog._classify_fetch_error(TimeoutError("secret-url")))
        self.assertEqual(
            "timeout",
            pricing_catalog._classify_fetch_error(urllib.error.URLError(TimeoutError("timed out"))),
        )
        self.assertEqual(
            "network_error",
            pricing_catalog._classify_fetch_error(urllib.error.URLError("https://secret.example/x?token=1")),
        )
        self.assertEqual(
            "invalid_json",
            pricing_catalog._classify_fetch_error(json.JSONDecodeError("bad", "{", 0)),
        )
        self.assertEqual(
            "response_too_large",
            pricing_catalog._classify_fetch_error(ValueError("response_too_large")),
        )
        self.assertEqual(
            "unsupported_encoding",
            pricing_catalog._classify_fetch_error(ValueError("unsupported_encoding")),
        )
        http_err = urllib.error.HTTPError("https://secret.example", 502, "Bad Gateway", {}, io.BytesIO())
        try:
            self.assertEqual("http_502", pricing_catalog._classify_fetch_error(http_err))
        finally:
            http_err.close()

        # refresh_pricing exposes sanitized errors dict on fetch failure.
        dashboard = live_dashboard.LiveDashboard(["claude"], use_cache=False)
        fail_res = dashboard.refresh_pricing(
            force=True,
            fetcher=lambda _url: (_ for _ in ()).throw(TimeoutError("secret-host")),
        )
        self.assertFalse(fail_res["ok"])
        self.assertEqual("fetch_failed", fail_res["error"])
        self.assertEqual(
            {"official": "timeout", "litellm": "timeout", "openrouter": "timeout"},
            fail_res["errors"],
        )

    def test_cli_pricing_search_offline_json_zh_and_bad_args(self):
        # Strictly zero network allowed during search.
        with mock.patch.object(
            pricing_catalog, "_https_get_json",
            side_effect=AssertionError("pricing search must stay strictly offline"),
        ):
            # 1. Uncached search falls back to built-in official rates + prints update hint.
            rc_en, out_en, err_en = self._run_cli(["pricing", "search", "claude"])
            self.assertEqual(0, rc_en, err_en)
            self.assertIn("official", out_en)
            self.assertIn("tokens pricing update", out_en)

            rc_zh, out_zh, err_zh = self._run_cli(["pricing", "search", "claude", "--lang", "zh"])
            self.assertEqual(0, rc_zh, err_zh)
            self.assertIn("tokens pricing update", out_zh)
            self.assertIn("提示", out_zh)

            # 2. Populate local cache with LiteLLM + OpenRouter entries.
            pricing_catalog.update_catalog(
                source="litellm",
                cache_dir=self.cache_dir,
                fetcher=lambda _url: {
                    "anthropic/claude-catalog-extra": {
                        "litellm_provider": "anthropic",
                        "input_cost_per_token": 0.000002,
                        "output_cost_per_token": 0.000008,
                        "cache_read_input_token_cost": 0.0000002,
                        "output_cost_per_reasoning_token": 0.000008,
                    },
                    "claude-opus-5.5": {
                        "litellm_provider": "anthropic",
                        "input_cost_per_token": 0.000999,
                        "output_cost_per_token": 0.000999,
                    },
                    "acme-vendor-model": {
                        "litellm_provider": "acmevendor",
                        "input_cost_per_token": 0.000001,
                        "output_cost_per_token": 0.000003,
                    },
                },
                now=datetime(2026, 12, 22, 10, 0, tzinfo=timezone.utc),
            )

            # Built-in official wins over cached LiteLLM on claude-opus-5.5.
            rc_j, out_j, err_j = self._run_cli(["pricing", "search", "claude-opus-5.5", "--json"])
            self.assertEqual(0, rc_j, err_j)
            data_j = json.loads(out_j)
            self.assertTrue(data_j["cached"])
            self.assertEqual("2026-12-22T10:00:00Z", data_j["updated_at"])
            first = data_j["results"][0]
            self.assertEqual("claude-opus-5.5", first["model"])
            self.assertEqual("official", first["source"])
            self.assertEqual("4", first["rates"]["input"])
            self.assertEqual("20", first["rates"]["output"])

            # Cached LiteLLM search matches by model & vendor, --limit works.
            rc_lim, out_lim, _ = self._run_cli(["pricing", "search", "claude", "--limit", "2", "--json"])
            self.assertEqual(0, rc_lim)
            data_lim = json.loads(out_lim)
            self.assertEqual(2, len(data_lim["results"]))
            self.assertGreater(data_lim["total_matches"], 2)

            rc_lim_txt, out_lim_txt, _ = self._run_cli(["pricing", "search", "claude", "--limit", "2"])
            self.assertEqual(0, rc_lim_txt)
            self.assertIn("--limit N", out_lim_txt)
            self.assertNotIn("not cached yet", out_lim_txt)

            # Vendor match (case-insensitive).
            rc_v, out_v, _ = self._run_cli(["pricing", "search", "ACMEVENDOR", "--json"])
            self.assertEqual(0, rc_v)
            data_v = json.loads(out_v)
            self.assertEqual(["acme-vendor-model"], [r["model"] for r in data_v["results"]])
            self.assertEqual("litellm", data_v["results"][0]["source"])

            # No matches exits 0 cleanly.
            rc_none, out_none, _ = self._run_cli(["pricing", "search", "zzz-nonexistent-xyz"])
            self.assertEqual(0, rc_none)
            self.assertIn("zzz-nonexistent-xyz", out_none)

            # Help text lists search in both languages.
            rc_he, out_he, _ = self._run_cli(["pricing", "--help"])
            self.assertEqual(0, rc_he)
            self.assertIn("search", out_he)
            rc_hz, out_hz, _ = self._run_cli(["pricing", "--help", "--lang", "zh"])
            self.assertEqual(0, rc_hz)
            self.assertIn("search", out_hz)

            # Bad args exit code 2.
            for bad_argv in (
                ["pricing", "search", ""],
                ["pricing", "search", "   "],
                ["pricing", "search", "claude", "--limit", "0"],
                ["pricing", "search", "claude", "--limit", "-3"],
                ["pricing", "search", "claude", "--limit", "abc"],
            ):
                with self.subTest(bad_argv=bad_argv):
                    rc_bad, _, _ = self._run_cli(bad_argv)
                    self.assertEqual(2, rc_bad)


if __name__ == "__main__":
    unittest.main()
