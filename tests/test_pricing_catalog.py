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

        def fake_fetch_primary(url):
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
        self.assertEqual([pricing_catalog.OFFICIAL_URL, pricing_catalog.LITELLM_URL], seen_urls)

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


if __name__ == "__main__":
    unittest.main()
