"""Offline unit tests for scripts/sync_pricing_catalog.py and refresh-pricing.yml."""
from __future__ import annotations

from tests import _hermetic  # noqa: F401
import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import sync_pricing_catalog as sync_mod  # noqa: E402

DOCS_PRICING = ROOT / "docs" / "pricing.json"
WORKFLOW_PATH = ROOT / ".github" / "workflows" / "refresh-pricing.yml"


def _minimal_catalog() -> dict:
    return {
        "schema": 1,
        "date": "2026-12-01",
        "currency": "USD",
        "vendors": {
            "anthropic": {
                "label": "Anthropic",
                "date": "2026-12-01",
                "url": "https://platform.claude.com/docs/en/about-claude/pricing",
            },
            "openai": {
                "label": "OpenAI",
                "date": "2026-12-01",
                "url": "https://developers.openai.com/api/docs/pricing",
            },
        },
        "prices": {
            "claude-sonnet-5": {
                "vendor": "anthropic",
                "date": "2026-12-01",
                "rates": ["2", "10", "0.20", "2.50", ""],
                "tier": "Official rate",
            },
            "gpt-5.5": {
                "vendor": "openai",
                "date": "2026-12-01",
                "rates": ["5", "30", "0.50", "", ""],
                "tier": "Official rate",
            },
        },
    }


def _sample_litellm() -> dict:
    return {
        "sample_spec": {"input_cost_per_token": 0.000001},
        # Existing model with different upstream rate (should stay untouched by default).
        "claude-sonnet-5": {
            "litellm_provider": "anthropic",
            "mode": "chat",
            "input_cost_per_token": 0.000003,
            "output_cost_per_token": 0.000015,
            "cache_read_input_token_cost": 0.0000003,
            "cache_creation_input_token_cost": 0.00000375,
        },
        # Existing model with numerically equivalent rate ("5" == "5.00").
        "gpt-5.5": {
            "litellm_provider": "openai",
            "mode": "chat",
            "input_cost_per_token": 0.000005,
            "output_cost_per_token": 0.00003,
            "cache_read_input_token_cost": 0.0000005,
        },
        # New first-party coding models (should be imported).
        "claude-opus-4-6": {
            "litellm_provider": "anthropic",
            "mode": "chat",
            "input_cost_per_token": 0.000015,
            "output_cost_per_token": 0.000075,
            "cache_read_input_token_cost": 0.0000015,
            "cache_creation_input_token_cost": 0.00001875,
        },
        "o3-mini": {
            "litellm_provider": "openai",
            "mode": "responses",
            "input_cost_per_token": 0.0000011,
            "output_cost_per_token": 0.0000044,
            "output_cost_per_reasoning_token": 0.0000044,
        },
        "grok-3": {
            "litellm_provider": "xai",
            "mode": "chat",
            "input_cost_per_token": 0.000003,
            "output_cost_per_token": 0.000015,
        },
        # Filtered out: provider-prefixed duplicate.
        "bedrock/anthropic.claude-sonnet-4": {
            "litellm_provider": "bedrock",
            "mode": "chat",
            "input_cost_per_token": 0.000003,
            "output_cost_per_token": 0.000015,
        },
        # Filtered out: non-chat modes.
        "gpt-embedding-3": {
            "litellm_provider": "openai",
            "mode": "embedding",
            "input_cost_per_token": 0.0000001,
        },
        "gpt-image-1": {
            "litellm_provider": "openai",
            "mode": "image_generation",
            "input_cost_per_token": 0.000005,
            "output_cost_per_token": 0.00001,
        },
        "gemini-audio-1": {
            "litellm_provider": "google",
            "mode": "audio_transcription",
            "input_cost_per_token": 0.000001,
        },
        # Filtered out: non-curated family.
        "some-random-vendor-model": {
            "litellm_provider": "other",
            "mode": "chat",
            "input_cost_per_token": 0.000001,
            "output_cost_per_token": 0.000002,
        },
        # Filtered out: negative / zero-both / NaN / bool rates.
        "gpt-bad-neg": {
            "litellm_provider": "openai",
            "mode": "chat",
            "input_cost_per_token": -0.000001,
            "output_cost_per_token": 0.000002,
        },
        "gpt-bad-zero": {
            "litellm_provider": "openai",
            "mode": "chat",
            "input_cost_per_token": 0,
            "output_cost_per_token": 0,
        },
        "gpt-bad-bool": {
            "litellm_provider": "openai",
            "mode": "chat",
            "input_cost_per_token": True,
            "output_cost_per_token": 0.000002,
        },
        "gpt-bad-nan": {
            "litellm_provider": "openai",
            "mode": "chat",
            "input_cost_per_token": "NaN",
            "output_cost_per_token": 0.000002,
        },
    }


def _run_script(*args: str) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    return subprocess.run(
        [sys.executable, str(SCRIPTS / "sync_pricing_catalog.py"), *args],
        cwd=str(ROOT),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


class TestPricingCatalogValidator(unittest.TestCase):
    def test_real_docs_pricing_json_passes_check(self):
        with mock.patch.object(
            urllib.request, "urlopen", side_effect=AssertionError("network forbidden")
        ):
            errors = sync_mod.check_catalog_file(DOCS_PRICING)
        self.assertEqual([], errors)
        proc = _run_script("--check")
        self.assertEqual(0, proc.returncode, proc.stderr)
        self.assertIn("OK:", proc.stdout)

    def test_check_rejects_invalid_json_and_non_standard_constants(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad_json = Path(tmp) / "bad.json"
            bad_json.write_text("{not valid json", encoding="utf-8")
            self.assertTrue(sync_mod.check_catalog_file(bad_json))
            self.assertEqual(1, _run_script("--check", str(bad_json)).returncode)

            nan_json = Path(tmp) / "nan.json"
            nan_json.write_text('{"schema": 1, "x": NaN}', encoding="utf-8")
            errs = sync_mod.check_catalog_file(nan_json)
            self.assertTrue(any("NaN" in e for e in errs))

            inf_json = Path(tmp) / "inf.json"
            inf_json.write_text('{"schema": 1, "x": Infinity}', encoding="utf-8")
            errs = sync_mod.check_catalog_file(inf_json)
            self.assertTrue(any("Infinity" in e for e in errs))

            dup_json = Path(tmp) / "dup.json"
            dup_json.write_text(
                '{"schema": 1, "date": "2026-12-01", "currency": "USD", '
                '"vendors": {}, "prices": {"gpt-5": {}, "gpt-5": {}}}',
                encoding="utf-8",
            )
            errs = sync_mod.check_catalog_file(dup_json)
            self.assertTrue(any("duplicate JSON key" in e for e in errs))

    def test_validate_catches_missing_keys_bad_rates_and_unnormalized_keys(self):
        # Missing top-level key
        d = _minimal_catalog()
        del d["prices"]
        self.assertTrue(any("missing required top-level key: 'prices'" in e for e in sync_mod.validate_catalog(d)))

        # Bool schema rejected
        d = _minimal_catalog()
        d["schema"] = True
        self.assertTrue(any("schema must be integer 1" in e for e in sync_mod.validate_catalog(d)))

        # Negative, NaN, Inf, bool-as-rate rejected
        for bad_rate in ("-1", "NaN", "Infinity", True, 1.5, "1e5", "1.1234567"):
            d = _minimal_catalog()
            d["prices"]["gpt-5.5"]["rates"][0] = bad_rate
            errs = sync_mod.validate_catalog(d)
            self.assertTrue(any("invalid rate" in e for e in errs), f"expected error for {bad_rate!r}")

        # Both input and output empty rejected
        d = _minimal_catalog()
        d["prices"]["gpt-5.5"]["rates"] = ["", "", "0.50", "", ""]
        self.assertTrue(any("input/output" in e for e in sync_mod.validate_catalog(d)))

        # Leading/trailing whitespace & uppercase keys rejected
        d = _minimal_catalog()
        d["prices"][" GPT-5.5 "] = d["prices"].pop("gpt-5.5")
        errs = sync_mod.validate_catalog(d)
        self.assertTrue(any("whitespace" in e for e in errs))
        self.assertTrue(any("lowercase" in e for e in errs))

        # Case-insensitive duplicate keys rejected
        d = _minimal_catalog()
        d["prices"]["GPT-5.5"] = copy.deepcopy(d["prices"]["gpt-5.5"])
        errs = sync_mod.validate_catalog(d)
        self.assertTrue(any("duplicate normalized model key" in e for e in errs))

        # Unknown vendor rejected
        d = _minimal_catalog()
        d["prices"]["gpt-5.5"]["vendor"] = "unknown-vendor"
        errs = sync_mod.validate_catalog(d)
        self.assertTrue(any("unknown vendor" in e for e in errs))


class TestPricingCatalogSync(unittest.TestCase):
    def test_sync_add_missing_only_filters_and_converts_rates(self):
        existing = _minimal_catalog()
        merged, summary = sync_mod.sync_catalog_data(
            existing, _sample_litellm(), as_of="2026-12-23", update_existing=False
        )
        self.assertTrue(summary["changed"])
        self.assertEqual("2026-12-23", merged["date"])

        added_models = [item["model"] for item in summary["added"]]
        self.assertEqual(["claude-opus-4-6", "grok-3", "o3-mini"], added_models)
        self.assertEqual([], summary["updated"])

        # Existing curated rate preserved untouched.
        self.assertEqual(["2", "10", "0.20", "2.50", ""], merged["prices"]["claude-sonnet-5"]["rates"])
        self.assertEqual("Official rate", merged["prices"]["claude-sonnet-5"]["tier"])

        # Per-token -> per-1M exact conversion.
        self.assertEqual(
            ["15", "75", "1.5", "18.75", ""],
            merged["prices"]["claude-opus-4-6"]["rates"],
        )
        self.assertEqual(
            ["1.1", "4.4", "", "", "4.4"],
            merged["prices"]["o3-mini"]["rates"],
        )
        self.assertEqual(["3", "15", "", "", ""], merged["prices"]["grok-3"]["rates"])
        self.assertIn("xai", merged["vendors"])

        # Non-chat / non-curated / invalid / duplicate rows excluded.
        for excluded in (
            "bedrock/anthropic.claude-sonnet-4",
            "gpt-embedding-3",
            "gpt-image-1",
            "gemini-audio-1",
            "some-random-vendor-model",
            "gpt-bad-neg",
            "gpt-bad-zero",
            "gpt-bad-bool",
            "gpt-bad-nan",
        ):
            self.assertNotIn(excluded, merged["prices"])

        # Keys sorted deterministically and merged catalog passes validator
        # and the real pricing_catalog.parse_official_catalog() parser.
        self.assertEqual(list(merged["prices"].keys()), sorted(merged["prices"].keys()))
        self.assertEqual([], sync_mod.validate_catalog(merged))
        src_path = str(ROOT / "src")
        if src_path not in sys.path:
            sys.path.insert(0, src_path)
        from tokens_cli import pricing_catalog as pc_mod
        parsed = pc_mod.parse_official_catalog(merged, fallback_date="2026-12-23")
        self.assertEqual(set(merged["prices"].keys()), set(parsed.keys()))

    def test_sync_update_existing_and_idempotent_rerun(self):
        existing = _minimal_catalog()
        merged, summary = sync_mod.sync_catalog_data(
            existing, _sample_litellm(), as_of="2026-12-23", update_existing=True
        )
        self.assertEqual(["claude-sonnet-5"], [u["model"] for u in summary["updated"]])
        self.assertEqual(["3", "15", "0.3", "3.75", ""], merged["prices"]["claude-sonnet-5"]["rates"])

        # Re-run on next day with identical upstream: date MUST stay unchanged.
        rerun, rerun_summary = sync_mod.sync_catalog_data(
            merged, _sample_litellm(), as_of="2026-12-30", update_existing=True
        )
        self.assertFalse(rerun_summary["changed"])
        self.assertEqual("2026-12-23", rerun["date"])
        self.assertEqual(merged, rerun)

    def test_check_other_file_still_validates_target_catalog(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            good_check = root / "good.json"
            bad_target = root / "bad_target.json"
            source = root / "litellm.json"
            output = root / "out.json"
            summary = root / "summary.md"

            good_check.write_text(json.dumps(_minimal_catalog()), encoding="utf-8")
            bad = _minimal_catalog()
            bad["prices"]["claude-sonnet-5"]["tier"] = "local " + "/" + "Users/alice/cache"
            bad_target.write_text(json.dumps(bad), encoding="utf-8")
            source.write_text(json.dumps(_sample_litellm()), encoding="utf-8")
            before = bad_target.read_bytes()

            with mock.patch.object(
                sync_mod, "check_catalog_file", wraps=sync_mod.check_catalog_file
            ) as spy:
                rc = sync_mod.main([
                    "--check", str(good_check),
                    "--sync-from", str(source),
                    "--catalog", str(bad_target),
                    "--output", str(output),
                    "--summary-md", str(summary),
                    "--write",
                ])
            self.assertEqual(1, rc)
            checked = [call.args[0] for call in spy.call_args_list]
            self.assertIn(good_check, checked)
            self.assertIn(bad_target, checked)
            self.assertEqual(before, bad_target.read_bytes())
            self.assertFalse(output.exists())
            self.assertFalse(summary.exists())

    def test_summary_cannot_overwrite_the_catalog_source_or_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            catalog = root / "pricing.json"
            source = root / "litellm.json"
            output = root / "result.json"
            catalog.write_text(json.dumps(_minimal_catalog()), encoding="utf-8")
            source.write_text(json.dumps(_sample_litellm()), encoding="utf-8")
            before = (catalog.read_bytes(), source.read_bytes())
            for summary in (catalog, source, output):
                with self.subTest(path=summary):
                    rc = sync_mod.main([
                        "--catalog", str(catalog), "--sync-from", str(source),
                        "--output", str(output), "--summary-md", str(summary), "--dry-run",
                    ])
                    self.assertEqual(1, rc)
                    self.assertEqual(before, (catalog.read_bytes(), source.read_bytes()))
                    self.assertFalse(output.exists())

    def test_cli_local_sync_dry_run_write_summary_and_zero_network(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            catalog_path = tmp_path / "pricing.json"
            source_path = tmp_path / "litellm.json"
            summary_path = tmp_path / "summary.md"

            original_text = json.dumps(_minimal_catalog(), indent=2) + "\n"
            catalog_path.write_text(original_text, encoding="utf-8")
            source_path.write_text(json.dumps(_sample_litellm(), indent=2), encoding="utf-8")

            # Dry-run must not modify catalog_path and must not touch network.
            with mock.patch.object(
                urllib.request, "urlopen", side_effect=AssertionError("network forbidden")
            ):
                rc = sync_mod.main([
                    "--catalog", str(catalog_path),
                    "--sync-from", str(source_path),
                    "--dry-run",
                    "--summary-md", str(summary_path),
                    "--as-of", "2026-12-23",
                ])
            self.assertEqual(0, rc)
            self.assertEqual(original_text, catalog_path.read_text(encoding="utf-8"))
            summary_text = summary_path.read_text(encoding="utf-8")
            self.assertIn("claude-opus-4-6", summary_text)
            self.assertIn("o3-mini", summary_text)
            self.assertIn("Added: **3**", summary_text)

            # Explicit --write updates file cleanly.
            with mock.patch.object(
                urllib.request, "urlopen", side_effect=AssertionError("network forbidden")
            ):
                rc = sync_mod.main([
                    "--catalog", str(catalog_path),
                    "--sync-from", str(source_path),
                    "--write",
                    "--as-of", "2026-12-23",
                ])
            self.assertEqual(0, rc)
            written_once = catalog_path.read_text(encoding="utf-8")
            self.assertNotEqual(original_text, written_once)
            self.assertEqual([], sync_mod.check_catalog_file(catalog_path))

            # Second --write with later --as-of must be byte-for-byte idempotent.
            rc = sync_mod.main([
                "--catalog", str(catalog_path),
                "--sync-from", str(source_path),
                "--write",
                "--as-of", "2026-12-30",
            ])
            self.assertEqual(0, rc)
            self.assertEqual(written_once, catalog_path.read_text(encoding="utf-8"))

    def test_fetch_uses_injected_fetcher_and_rejects_http_or_query_url(self):
        with tempfile.TemporaryDirectory() as tmp:
            catalog_path = Path(tmp) / "pricing.json"
            catalog_path.write_text(json.dumps(_minimal_catalog(), indent=2) + "\n", encoding="utf-8")
            seen = []

            def fake_fetch(url: str):
                seen.append(url)
                return _sample_litellm()

            rc = sync_mod.main(
                ["--catalog", str(catalog_path), "--fetch", "--dry-run", "--as-of", "2026-12-23"],
                fetcher=fake_fetch,
            )
            self.assertEqual(0, rc)
            self.assertEqual([sync_mod.DEFAULT_LITELLM_URL], seen)

        for bad_url in (
            "http://example.com/prices.json",
            "https://example.com/prices.json?token=abc",
            "https://example.com/prices.json#frag",
        ):
            with self.assertRaises(ValueError):
                sync_mod._validate_https_static_url(bad_url)


class TestRefreshPricingWorkflow(unittest.TestCase):
    def test_workflow_structure_and_branch_safety(self):
        self.assertTrue(WORKFLOW_PATH.is_file())
        text = WORKFLOW_PATH.read_text(encoding="utf-8")
        self.assertIn('cron: "0 6 * * 1"', text)
        self.assertIn("workflow_dispatch:", text)
        # Top-level permissions must be strictly empty (zero default write privileges).
        self.assertIn("\npermissions: {}\n", text)
        self.assertIn("validate-and-sync:", text)
        self.assertIn("open-pr:", text)
        # Job 1 is strictly read-only with persist-credentials: false and uploads artifact only when changed.
        job1, sep, job2 = text.partition("\n  open-pr:\n")
        self.assertTrue(sep, "missing open-pr job")
        self.assertIn("contents: read", job1)
        self.assertNotIn("contents: write", job1)
        self.assertNotIn("pull-requests: write", job1)
        self.assertIn("persist-credentials: false", job1)
        self.assertIn("scripts/sync_pricing_catalog.py --check", job1)
        self.assertIn("scripts/sync_pricing_catalog.py --fetch", job1)
        self.assertIn("UPDATE_EXISTING: ${{ inputs.update_existing }}", job1)
        self.assertNotIn('if [ "${{ inputs.update_existing }}"', job1)
        self.assertIn("tests.test_pricing_sync_script", job1)
        self.assertIn("actions/upload-artifact@v4", job1)
        self.assertIn("steps.diff.outputs.changed == 'true'", job1)
        # Job 2 holds write permissions, downloads & re-validates artifact, skips existing open PRs,
        # and uses a unique dated branch with zero force-pushes.
        self.assertIn("needs: validate-and-sync", job2)
        self.assertIn("if: needs.validate-and-sync.outputs.changed == 'true'", job2)
        self.assertIn("contents: write", job2)
        self.assertIn("pull-requests: write", job2)
        self.assertIn("actions/download-artifact@v4", job2)
        self.assertIn("scripts/sync_pricing_catalog.py --check", job2)
        self.assertIn("gh pr list --state open", job2)
        self.assertIn("headRefName", job2)
        self.assertIn("bot/pricing-catalog-refresh", job2)
        self.assertIn("bot/pricing-catalog-refresh-${TODAY_UTC}-${RUN_ID}", job2)
        self.assertIn("gh pr create", job2)
        self.assertNotIn("gh pr edit", job2)
        # Never force-push, never checkout -B, never push directly to main/master.
        self.assertNotIn("--force", text)
        self.assertNotIn("--force-with-lease", text)
        self.assertNotIn("git push -f", text)
        self.assertNotIn("git checkout -B", text)
        self.assertNotIn("push origin main", text)
        self.assertNotIn("push origin master", text)
        self.assertNotIn("/Users/", text)


if __name__ == "__main__":
    unittest.main()
