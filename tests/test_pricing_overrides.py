"""Tests for `tokens pricing override` (#168) — local custom model pricing overrides."""
from __future__ import annotations

from tests import _hermetic  # noqa: F401

import copy
from datetime import date, datetime, timezone
from decimal import Decimal
import io
import json
import math
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from tokens_cli import (
    budget_cli,
    compare_cli,
    config,
    dashboard_payload,
    heatmap_cli,
    live_snapshot,
    outcomes,
    pricing_catalog,
    pricing_overrides,
)

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"


def _run_pricing_cli(argv: list[str]) -> tuple[int, str, str]:
    out = io.StringIO()
    err = io.StringIO()
    try:
        rc = pricing_catalog.run_cli(argv, stream=out, err_stream=err)
    except SystemExit as exc:
        rc = exc.code if isinstance(exc.code, int) else 1
    return rc, out.getvalue(), err.getvalue()


def _make_record(
    model: str,
    *,
    day: str = "2026-12-20",
    ts: str = "2026-12-20T10:00:00Z",
    source: str = "gemini",
    inp: int = 1_000_000,
    out: int = 1_000_000,
    cache_read: int = 0,
    cache_write: int = 0,
    reasoning: int = 0,
    session: str = "s1",
) -> dict:
    total = inp + out + cache_read + cache_write + reasoning
    rec = {
        "ts": ts,
        "date": day,
        "source": source,
        "model": model,
        "input": inp,
        "output": out,
        "cache_read": cache_read,
        "cache_write": cache_write,
        "reasoning": reasoning,
        "total": total,
        "session": session,
        "cwd": None,
        "billing": {
            "v": 1,
            "uncertain": False,
            "parts": [inp, out, cache_read, cache_write, reasoning],
        },
    }
    return rec


class PricingOverridesStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="tokens-ov-test-")
        self.cache_dir = self._tmp.name
        self._orig_cache_dir = config.CACHE_DIR
        self._orig_env = os.environ.get(pricing_overrides.ENV_OVERRIDES_FILE)
        config.CACHE_DIR = self.cache_dir
        os.environ.pop(pricing_overrides.ENV_OVERRIDES_FILE, None)
        outcomes._reference_rates._catalog_sig = None
        outcomes._reference_rates._cache = None

    def tearDown(self) -> None:
        config.CACHE_DIR = self._orig_cache_dir
        if self._orig_env is None:
            os.environ.pop(pricing_overrides.ENV_OVERRIDES_FILE, None)
        else:
            os.environ[pricing_overrides.ENV_OVERRIDES_FILE] = self._orig_env
        outcomes._reference_rates._catalog_sig = None
        outcomes._reference_rates._cache = None
        self._tmp.cleanup()

    def test_set_custom_and_free_atomic_0600_schema(self) -> None:
        entry, path = pricing_overrides.set_override(
            "gemini-4-helium",
            input_rate="2.5",
            output_rate="10",
            cache_read="0.25",
        )
        self.assertEqual(entry["model"], "gemini-4-helium")
        self.assertEqual(entry["source"], "user_override")
        self.assertEqual(entry["input"], 2.5)
        self.assertEqual(entry["output"], 10.0)
        self.assertEqual(entry["cache_read"], 0.25)
        self.assertIsNone(entry["cache_write"])
        self.assertFalse(entry["free"])
        self.assertEqual(path, os.path.join(self.cache_dir, pricing_overrides.CACHE_NAME))
        if os.name == "posix":
            mode = stat.S_IMODE(os.stat(path).st_mode)
            self.assertEqual(mode, 0o600)

        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        self.assertEqual(raw["schema"], 1)
        self.assertIn("gemini-4-helium", raw["overrides"])
        self.assertIsNone(raw["overrides"]["gemini-4-helium"]["cache_write"])

        free_entry, _ = pricing_overrides.set_override(
            "deepseek-v4.1-flash-free",
            free=True,
        )
        self.assertTrue(free_entry["free"])
        self.assertEqual(free_entry["input"], 0.0)
        self.assertEqual(free_entry["output"], 0.0)
        self.assertEqual(free_entry["cache_read"], 0.0)
        self.assertEqual(free_entry["cache_write"], 0.0)

        rates = pricing_overrides.to_decimal_rates()
        self.assertEqual(
            rates["deepseek-v4.1-flash-free"],
            [Decimal("0"), Decimal("0"), Decimal("0"), Decimal("0"), Decimal("0")],
        )
        self.assertEqual(
            rates["gemini-4-helium"],
            [Decimal("2.5"), Decimal("10"), Decimal("0.25"), None, None],
        )

    def test_validation_rejects_bad_models_and_rates(self) -> None:
        bad_models = ["", "   ", "\n", "bad\x00model", "tab\tmodel", "a" * 161]
        for bad in bad_models:
            with self.subTest(model=repr(bad)):
                with self.assertRaises(ValueError):
                    pricing_overrides.validate_model_id(bad)

        self.assertEqual(pricing_overrides.validate_model_id("  custom/model-1  "), "custom/model-1")
        self.assertEqual(pricing_overrides.validate_model_id("x" * 160), "x" * 160)

        bad_rates = [
            True,
            False,
            float("nan"),
            float("inf"),
            float("-inf"),
            "NaN",
            "sNaN",
            "inf",
            "-inf",
            "Infinity",
            -0.01,
            "-1",
            100_000.01,
            "100001",
            "1.2345678",
            "1_0",
            "١٢",
            "٢.٥",
            "２.５",
            "abc",
            "",
            None,
        ]
        for bad in bad_rates:
            with self.subTest(rate=repr(bad)):
                with self.assertRaises(ValueError):
                    pricing_overrides.validate_rate(bad, allow_none=False)

        self.assertEqual(pricing_overrides.validate_rate("0"), 0.0)
        self.assertEqual(pricing_overrides.validate_rate("100000"), 100_000.0)
        self.assertEqual(pricing_overrides.validate_rate("0.000001"), 0.000001)
        self.assertEqual(pricing_overrides.format_rate_str(0.000001), "0.000001")
        self.assertEqual(pricing_overrides.format_rate_str(0.0), "0")

        # --free conflicts with non-zero rates, allows explicit 0
        with self.assertRaises(ValueError) as ctx:
            pricing_overrides.set_override("m-bad", free=True, input_rate="1.5")
        self.assertEqual(str(ctx.exception), "free_rate_conflict")

        with self.assertRaises(ValueError) as ctx:
            pricing_overrides.set_override("m-bad", free=True, cache_read="0.1")
        self.assertEqual(str(ctx.exception), "free_rate_conflict")

        ok_free, _ = pricing_overrides.set_override("m-zero", free=True, input_rate="0", output_rate="0")
        self.assertTrue(ok_free["free"])

        # Missing input or output without --free
        with self.assertRaises(ValueError) as ctx:
            pricing_overrides.set_override("m-miss", input_rate="1.0")
        self.assertEqual(str(ctx.exception), "need_input_output")

    def test_env_override_file_path(self) -> None:
        custom = os.path.join(self.cache_dir, "nested", "my-overrides.json")
        os.environ[pricing_overrides.ENV_OVERRIDES_FILE] = custom
        self.assertEqual(pricing_overrides.overrides_path(), custom)
        entry, saved = pricing_overrides.set_override("local-ollama", free=True)
        self.assertEqual(saved, custom)
        self.assertTrue(os.path.isfile(custom))
        self.assertEqual(entry["model"], "local-ollama")
        # Explicit cache_dir parameter still takes precedence over env var.
        self.assertEqual(
            pricing_overrides.overrides_path(cache_dir=self.cache_dir),
            os.path.join(self.cache_dir, pricing_overrides.CACHE_NAME),
        )

    def test_corrupt_and_partial_corrupt_files_degrade_safely(self) -> None:
        path = pricing_overrides.overrides_path()
        Path(path).write_text("{not valid json", encoding="utf-8")
        store, warning = pricing_overrides.load_overrides_with_warning()
        self.assertEqual(store["overrides"], {})
        self.assertEqual(warning, "corrupt_file")

        # Wrong schema
        Path(path).write_text(json.dumps({"schema": 99, "overrides": {}}), encoding="utf-8")
        store, warning = pricing_overrides.load_overrides_with_warning()
        self.assertEqual(store["overrides"], {})
        self.assertEqual(warning, "corrupt_file")

        # Partial corrupt: good entry survives, bad entries dropped
        Path(path).write_text(
            json.dumps({
                "schema": 1,
                "updated_at": "2026-12-23T00:00:00Z",
                "overrides": {
                    "good-model": {
                        "input": 1.0,
                        "output": 2.0,
                        "cache_read": None,
                        "cache_write": None,
                        "free": False,
                        "updated_at": "2026-12-23T00:00:00Z",
                    },
                    "bad-neg": {"input": -1.0, "output": 2.0, "free": False},
                    "bad-free": {"input": 1.0, "output": 0.0, "free": True},
                    "   ": {"input": 1.0, "output": 2.0, "free": False},
                },
            }),
            encoding="utf-8",
        )
        store, warning = pricing_overrides.load_overrides_with_warning()
        self.assertEqual(warning, "partial_corrupt")
        self.assertEqual(list(store["overrides"].keys()), ["good-model"])

    def test_remove_and_clear_are_idempotent(self) -> None:
        pricing_overrides.set_override("m1", free=True)
        pricing_overrides.set_override("m2", input_rate="1", output_rate="2")
        removed, _ = pricing_overrides.remove_override("m1")
        self.assertTrue(removed)
        removed_again, _ = pricing_overrides.remove_override("m1")
        self.assertFalse(removed_again)
        self.assertEqual(list(pricing_overrides.load_overrides()["overrides"].keys()), ["m2"])

        count, existed, _ = pricing_overrides.clear_overrides()
        self.assertEqual(count, 1)
        self.assertTrue(existed)
        count2, existed2, _ = pricing_overrides.clear_overrides()
        self.assertEqual(count2, 0)
        self.assertFalse(existed2)


class PricingOverridesIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="tokens-ov-int-")
        self.cache_dir = self._tmp.name
        self._orig_cache_dir = config.CACHE_DIR
        self._orig_env = os.environ.get(pricing_overrides.ENV_OVERRIDES_FILE)
        config.CACHE_DIR = self.cache_dir
        os.environ.pop(pricing_overrides.ENV_OVERRIDES_FILE, None)
        outcomes._reference_rates._catalog_sig = None
        outcomes._reference_rates._cache = None

    def tearDown(self) -> None:
        config.CACHE_DIR = self._orig_cache_dir
        if self._orig_env is None:
            os.environ.pop(pricing_overrides.ENV_OVERRIDES_FILE, None)
        else:
            os.environ[pricing_overrides.ENV_OVERRIDES_FILE] = self._orig_env
        outcomes._reference_rates._catalog_sig = None
        outcomes._reference_rates._cache = None
        self._tmp.cleanup()

    def test_end_to_end_pricing_outcomes_compare_budget_heatmap_search_dashboard(self) -> None:
        records = [
            _make_record("gemini-4-helium", inp=1_000_000, out=500_000, cache_read=200_000, session="s1"),
            _make_record(
                "deepseek-v4.1-flash-free",
                source="opencode",
                inp=500_000,
                out=200_000,
                cache_read=100_000,
                reasoning=50_000,
                session="s2",
            ),
        ]

        # Before overrides: both models are unpriced.
        rates_before = outcomes._reference_rates()
        self.assertNotIn("gemini-4-helium", rates_before)
        self.assertNotIn("deepseek-v4.1-flash-free", rates_before)

        budget_before = budget_cli.compute_status(records, today=date(2026, 12, 20), tz_name="UTC")
        self.assertGreater(budget_before["unpriced_tokens"], 0)
        self.assertEqual(budget_before["month_spent_usd"], 0.0)

        # Configure custom override for gemini-4-helium and --free for deepseek-v4.1-flash-free.
        pricing_overrides.set_override(
            "gemini-4-helium",
            input_rate="2.5",
            output_rate="10",
            cache_read="0.25",
        )
        pricing_overrides.set_override("deepseek-v4.1-flash-free", free=True)

        # 1) outcomes._reference_rates & _model_rates reflect overrides immediately (cache invalidated)
        rates = outcomes._reference_rates()
        self.assertEqual(
            rates["gemini-4-helium"],
            [Decimal("2.5"), Decimal("10"), Decimal("0.25"), None, None],
        )
        self.assertEqual(
            rates["deepseek-v4.1-flash-free"],
            [Decimal("0"), Decimal("0"), Decimal("0"), Decimal("0"), Decimal("0")],
        )
        parts_h, r_h = outcomes._model_rates(records[0], rates)
        self.assertIsNotNone(parts_h)
        self.assertIsNotNone(r_h)
        parts_f, r_f = outcomes._model_rates(records[1], rates)
        self.assertIsNotNone(parts_f)
        self.assertIsNotNone(r_f)

        # Expected cost for gemini-4-helium:
        # 1M * $2.5 + 0.5M * $10 + 0.2M * $0.25 = 2.5 + 5.0 + 0.05 = $7.55
        # Expected cost for deepseek-v4.1-flash-free: $0.00 (priced, NOT unpriced!)

        # 2) budget_cli
        budget_after = budget_cli.compute_status(records, today=date(2026, 12, 20), tz_name="UTC")
        self.assertEqual(budget_after["unpriced_tokens"], 0)
        self.assertAlmostEqual(budget_after["month_spent_usd"], 7.55, places=6)
        self.assertEqual(budget_after["priced_tokens"], sum(r["total"] for r in records))

        # 3) compare_cli
        cmp_res = compare_cli.build_compare(
            records,
            period="week",
            models=["gemini-4-helium", "deepseek-v4.1-flash-free"],
            today=date(2026, 12, 20),
            tz_name="UTC",
        )
        by_name = {row["model"]: row for row in cmp_res["models"]}
        self.assertEqual(by_name["gemini-4-helium"]["rate_source"], "user_override")
        self.assertTrue(by_name["gemini-4-helium"]["known"])
        self.assertEqual(by_name["deepseek-v4.1-flash-free"]["rate_source"], "user_override")
        self.assertEqual(by_name["deepseek-v4.1-flash-free"]["simulated_cost_usd"], 0.0)
        self.assertAlmostEqual(cmp_res["workload"]["actual_cost_usd"], 7.55, places=6)

        # 4) heatmap_cli
        hm = heatmap_cli.build_heatmap(
            records,
            weeks=4,
            today=date(2026, 12, 20),
            tz_name="UTC",
        )
        self.assertTrue(hm["totals"]["cost_priced"])
        self.assertEqual(hm["totals"]["unpriced_tokens"], 0)
        self.assertAlmostEqual(hm["totals"]["cost_usd"], 7.55, places=4)

        # 5) pricing_catalog.search_catalog
        search_h = pricing_catalog.search_catalog("gemini-4-helium")
        self.assertEqual(search_h["results"][0]["model"], "gemini-4-helium")
        self.assertEqual(search_h["results"][0]["source"], "user_override")
        self.assertEqual(search_h["results"][0]["rates"]["input"], "2.5")
        self.assertEqual(search_h["results"][0]["rates"]["output"], "10")
        self.assertEqual(search_h["results"][0]["rates"]["cache_read"], "0.25")
        self.assertIsNone(search_h["results"][0]["rates"]["cache_write"])

        search_f = pricing_catalog.search_catalog("deepseek-v4.1-flash-free")
        self.assertEqual(search_f["results"][0]["source"], "user_override")
        self.assertEqual(search_f["results"][0]["rates"]["input"], "0")
        self.assertEqual(search_f["results"][0]["rates"]["output"], "0")

        # 6) dashboard_payload + live_snapshot validation (no public catalog cache needed!)
        payload = dashboard_payload.build_payload(
            records,
            sources=["gemini", "opencode"],
            generated_at=datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc),
            include_quota=False,
        )
        self.assertIsNotNone(payload["pricing_catalog"])
        self.assertIn("gemini-4-helium", payload["pricing_catalog"]["prices"])
        self.assertIn("deepseek-v4.1-flash-free", payload["pricing_catalog"]["prices"])
        self.assertEqual(
            payload["pricing_catalog"]["prices"]["gemini-4-helium"]["catalog"],
            "user_override",
        )
        self.assertEqual(
            payload["pricing_catalog"]["prices"]["deepseek-v4.1-flash-free"]["rates"],
            ["0", "0", "0", "0", "0"],
        )
        live_snapshot._validate_payload(
            payload,
            ("gemini", "opencode"),
            None,
            None,
            {"name": "UTC", "kind": "zoneinfo"},
        )

    def test_override_precedence_over_builtin_and_cache_invalidation(self) -> None:
        builtin = outcomes._builtin_reference_rates()
        self.assertIn("claude-haiku-5.5", builtin)
        orig = builtin["claude-haiku-5.5"]

        pricing_overrides.set_override("claude-haiku-5.5", input_rate="0.5", output_rate="2.0")
        rates = outcomes._reference_rates()
        self.assertEqual(rates["claude-haiku-5.5"][:2], [Decimal("0.5"), Decimal("2")])
        # Built-in cached table must never be mutated.
        self.assertEqual(outcomes._builtin_reference_rates()["claude-haiku-5.5"], orig)

        search = pricing_catalog.search_catalog("claude-haiku-5.5")
        self.assertEqual(search["results"][0]["source"], "user_override")
        self.assertEqual(search["results"][0]["rates"]["input"], "0.5")

        pricing_overrides.remove_override("claude-haiku-5.5")
        rates_restored = outcomes._reference_rates()
        self.assertEqual(rates_restored["claude-haiku-5.5"], orig)

    def test_filter_catalog_returns_none_when_neither_catalog_nor_overrides(self) -> None:
        self.assertIsNone(pricing_catalog.filter_catalog_for_models(None, ["gemini-4-helium"]))

    def test_override_unspecified_cache_rate_stays_honestly_unknown(self) -> None:
        pricing_overrides.set_override("custom-no-cache", input_rate="1.0", output_rate="2.0")
        rates = outcomes._reference_rates()
        rec_no_cache = _make_record("custom-no-cache", inp=1000, out=1000, cache_read=0, cache_write=0)
        rec_with_cache = _make_record("custom-no-cache", inp=1000, out=1000, cache_read=500, cache_write=0)
        self.assertIsNotNone(outcomes._model_rates(rec_no_cache, rates)[0])
        # Unspecified cache_read rate with non-zero cache_read tokens must NOT be guessed as 0!
        self.assertIsNone(outcomes._model_rates(rec_with_cache, rates)[0])


class PricingOverridesCliTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="tokens-ov-cli-")
        self.cache_dir = self._tmp.name
        self._orig_cache_dir = config.CACHE_DIR
        self._orig_env = os.environ.get(pricing_overrides.ENV_OVERRIDES_FILE)
        config.CACHE_DIR = self.cache_dir
        os.environ.pop(pricing_overrides.ENV_OVERRIDES_FILE, None)

    def tearDown(self) -> None:
        config.CACHE_DIR = self._orig_cache_dir
        if self._orig_env is None:
            os.environ.pop(pricing_overrides.ENV_OVERRIDES_FILE, None)
        else:
            os.environ[pricing_overrides.ENV_OVERRIDES_FILE] = self._orig_env
        self._tmp.cleanup()

    def _subprocess_env(self) -> dict[str, str]:
        env = os.environ.copy()
        env["HOME"] = self.cache_dir
        env["USERPROFILE"] = self.cache_dir
        env["XDG_CACHE_HOME"] = self.cache_dir
        env["TOKENS_PRICING_OVERRIDES_FILE"] = os.path.join(self.cache_dir, "ov.json")
        env["PYTHONPATH"] = str(SRC)
        env["PYTHONIOENCODING"] = "utf-8"
        env["TOKENS_OFFLINE"] = "1"
        return env

    def test_cli_lifecycle_json_and_anonymize(self) -> None:
        env = self._subprocess_env()
        ov_path = env["TOKENS_PRICING_OVERRIDES_FILE"]

        def run(args: list[str]) -> subprocess.CompletedProcess[str]:
            return subprocess.run(
                [sys.executable, "-m", "tokens_cli", *args],
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
            )

        res = run(["pricing", "override", "set", "gemini-4-helium", "--input", "2.5", "--output", "10", "--cache-read", "0.25", "--json"])
        self.assertEqual(res.returncode, 0, res.stderr)
        data = json.loads(res.stdout)
        self.assertTrue(data["ok"])
        self.assertEqual(data["override"]["model"], "gemini-4-helium")
        self.assertIsNone(data["override"]["cache_write"])

        res = run(["pricing", "override", "set", "deepseek-v4.1-flash-free", "--free", "--json"])
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertTrue(json.loads(res.stdout)["override"]["free"])

        res = run(["pricing", "override", "list", "--json"])
        self.assertEqual(res.returncode, 0, res.stderr)
        lst = json.loads(res.stdout)
        self.assertEqual(lst["count"], 2)
        self.assertEqual(lst["path"], ov_path)

        res = run(["pricing", "override", "list", "--anonymize", "--json"])
        self.assertEqual(res.returncode, 0, res.stderr)
        anon = json.loads(res.stdout)
        self.assertNotIn("path", anon)
        self.assertNotIn(ov_path, res.stdout)

        res = run(["pricing", "search", "gemini-4-helium", "--json"])
        self.assertEqual(res.returncode, 0, res.stderr)
        srch = json.loads(res.stdout)
        self.assertEqual(srch["results"][0]["source"], "user_override")

        res = run(["pricing", "override", "remove", "gemini-4-helium", "--json"])
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertTrue(json.loads(res.stdout)["removed"])

        res = run(["pricing", "override", "clear", "--json"])
        self.assertEqual(res.returncode, 0, res.stderr)
        clr = json.loads(res.stdout)
        self.assertTrue(clr["removed"])
        self.assertEqual(clr["removed_count"], 1)

    def test_cli_bilingual_help_and_single_line_exit_2_errors(self) -> None:
        env = self._subprocess_env()

        def run(args: list[str]) -> subprocess.CompletedProcess[str]:
            return subprocess.run(
                [sys.executable, "-m", "tokens_cli", *args],
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
            )

        for args, needle in (
            (["pricing", "override", "--help"], "tokens pricing"),
            (["pricing", "override", "--lang", "zh", "--help"], "自定义模型定价覆盖"),
            (["pricing", "override", "set", "--lang", "zh", "--help"], "标记为免费模型"),
            (["pricing", "override", "list", "--lang", "zh"], "尚未配置自定义模型定价覆盖"),
        ):
            with self.subTest(args=args):
                res = run(args)
                self.assertEqual(res.returncode, 0, res.stderr)
                self.assertIn(needle, res.stdout)

        error_cases = (
            (["pricing", "override", "set", "m1"], "--free"),
            (["pricing", "override", "set", "m1", "--input", "1"], "--output"),
            (["pricing", "override", "set", "m1", "--free", "--input", "1.5"], "--free"),
            (["pricing", "override", "set", "m1", "--input", "NaN", "--output", "1"], "--input"),
            (["pricing", "override", "set", "m1", "--input", "inf", "--output", "1"], "--input"),
            (["pricing", "override", "set", "m1", "--input", "-1", "--output", "1"], "--input"),
            (["pricing", "override", "set", "m1", "--input", "١٢", "--output", "1"], "--input"),
            (["pricing", "override", "set", "m1", "--input", "٢.٥", "--output", "1"], "--input"),
            (["pricing", "override", "set", "m1", "--input", "２.５", "--output", "1"], "--input"),
            (["pricing", "override", "set", "   ", "--free"], "model"),
            (["pricing", "override", "set", "m1", "--input", "abc", "--output", "1", "--lang", "zh"], "参数错误："),
        )
        for args, needle in error_cases:
            with self.subTest(args=args):
                res = run(args)
                self.assertEqual(res.returncode, 2, f"expected exit 2 for {args}: out={res.stdout!r} err={res.stderr!r}")
                self.assertEqual(res.stdout, "")
                self.assertEqual(len(res.stderr.splitlines()), 1, f"expected single line: {res.stderr!r}")
                self.assertIn(needle, res.stderr)

    def test_cli_list_corrupt_file_in_zh_and_en(self) -> None:
        path = pricing_overrides.overrides_path()
        Path(path).write_text("CORRUPT", encoding="utf-8")
        rc, out, err = _run_pricing_cli(["pricing", "override", "list", "--json"])
        self.assertEqual(rc, 0)
        self.assertEqual(err, "")
        payload = json.loads(out)
        self.assertEqual(payload["count"], 0)
        self.assertEqual(payload["warning"], "corrupt_file")

        rc_zh, out_zh, err_zh = _run_pricing_cli(["pricing", "override", "list", "--lang", "zh"])
        self.assertEqual(rc_zh, 0)
        self.assertEqual(err_zh, "")
        self.assertIn("警告", out_zh)

    def test_existing_pricing_status_json_unchanged(self) -> None:
        rc, out, err = _run_pricing_cli(["pricing", "status", "--json"])
        self.assertEqual(rc, 0)
        self.assertEqual(err, "")
        payload = json.loads(out)
        self.assertEqual(
            set(payload.keys()),
            {"exists", "path", "updated_at", "sources", "total_count", "offline"},
        )


class PricingOverridesPortableIOTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="tokens-ov-io-")
        self.cache_dir = self._tmp.name
        self._orig_cache_dir = config.CACHE_DIR
        self._orig_env = os.environ.get(pricing_overrides.ENV_OVERRIDES_FILE)
        config.CACHE_DIR = self.cache_dir
        os.environ.pop(pricing_overrides.ENV_OVERRIDES_FILE, None)

    def tearDown(self) -> None:
        config.CACHE_DIR = self._orig_cache_dir
        if self._orig_env is None:
            os.environ.pop(pricing_overrides.ENV_OVERRIDES_FILE, None)
        else:
            os.environ[pricing_overrides.ENV_OVERRIDES_FILE] = self._orig_env
        self._tmp.cleanup()

    def test_export_deterministic_sorted_and_zero_path_leakage(self) -> None:
        fake_path = "/Users/example/.cache/tokens/pricing-overrides-v1.json"
        raw_a = {
            "schema": 1,
            "path": fake_path,
            "host": "dev-box.local",
            "cwd": "/tmp/secret-project",
            "updated_at": "2026-12-20T01:02:03Z",
            "overrides": {
                "z-model": {
                    "input": "3.5000",
                    "output": 12,
                    "cache_read": 0,
                    "free": False,
                    "updated_at": "2026-12-20T01:02:03Z",
                    "source_path": fake_path,
                },
                "a-model": pricing_overrides.free_tier_override(note="Local Ollama"),
                "m-model": {
                    "input": 1.25,
                    "output": "5.00",
                    "cache_read": 0.1,
                    "cache_write": None,
                    "free": False,
                    "host": "dev-box.local",
                },
            },
        }
        raw_b = {
            "models": {
                "m-model": {"input": "1.250", "output": 5.0, "cache_read": "0.10"},
                "a-model": {"free": True, "note": "  Local Ollama  "},
                "z-model": {"input": 3.5, "output": "12.0", "cache_read": 0},
            }
        }
        exp_a = pricing_overrides.export_overrides_payload(raw_a)
        exp_b = pricing_overrides.export_overrides_payload(raw_b)

        self.assertEqual(exp_a["schema_version"], pricing_overrides.EXPORT_SCHEMA_VERSION)
        self.assertEqual(list(exp_a["overrides"].keys()), ["a-model", "m-model", "z-model"])
        self.assertEqual(exp_a, exp_b)

        json_a = json.dumps(exp_a, allow_nan=False, separators=(",", ":"))
        json_b = json.dumps(exp_b, allow_nan=False, separators=(",", ":"))
        self.assertEqual(json_a, json_b)
        for forbidden in ("/Users/", fake_path, "dev-box.local", "secret-project", "updated_at", "source_path"):
            self.assertNotIn(forbidden, json_a)

        self.assertEqual(exp_a["overrides"]["z-model"]["cache_read"], 0.0)
        self.assertIsNone(exp_a["overrides"]["z-model"]["cache_write"])
        self.assertEqual(exp_a["overrides"]["a-model"]["note"], "Local Ollama")

        # Disk export via explicit path (both existing and missing)
        missing_path = Path(self.cache_dir) / "does-not-exist.json"
        self.assertEqual(
            pricing_overrides.export_overrides_payload(path=missing_path),
            {"schema_version": pricing_overrides.EXPORT_SCHEMA_VERSION, "overrides": {}},
        )

        custom_path = Path(self.cache_dir) / "team-src.json"
        pricing_overrides.save_overrides(
            {
                "schema": 1,
                "updated_at": "2026-12-20T00:00:00Z",
                "overrides": {
                    "b-model": {"input": 2, "output": 4, "free": False, "updated_at": "2026-12-20T00:00:00Z"},
                    "a-model": pricing_overrides.free_tier_override(note="vLLM"),
                },
            },
            cache_dir=self.cache_dir,
        )
        disk_path = Path(self.cache_dir) / pricing_overrides.CACHE_NAME
        disk_export = pricing_overrides.export_overrides_payload(path=disk_path)
        self.assertEqual(list(disk_export["overrides"].keys()), ["a-model", "b-model"])
        disk_json = json.dumps(disk_export, allow_nan=False)
        self.assertNotIn(self.cache_dir, disk_json)
        self.assertNotIn("updated_at", disk_json)
        self.assertFalse(custom_path.exists())

        # Invalid explicit overrides rejected
        with self.assertRaises(ValueError):
            pricing_overrides.export_overrides_payload({"bad": {"input": float("nan"), "output": 1}})
        with self.assertRaises(ValueError):
            pricing_overrides.export_overrides_payload(["not", "a", "dict"])  # type: ignore[arg-type]

    def test_plan_and_import_merge_replace_dry_run_idempotent_and_0600(self) -> None:
        target = Path(self.cache_dir) / "nested" / "team-overrides.json"

        # dry_run=True on missing file inside missing directory must write nothing
        initial_payload = {
            "schema_version": 1,
            "overrides": {
                "existing-keep": {"input": 1, "output": 2},
                "existing-update": {"input": 2, "output": 4},
                "existing-same": {"input": 3, "output": 6},
                "existing-zero-paid": {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0, "free": False},
            },
        }
        dry = pricing_overrides.import_overrides_payload(
            initial_payload,
            path=target,
            merge=True,
            dry_run=True,
        )
        self.assertTrue(dry["dry_run"])
        self.assertFalse(dry["applied"])
        self.assertTrue(dry["has_changes"])
        self.assertEqual(dry["added"], ["existing-keep", "existing-same", "existing-update", "existing-zero-paid"])
        self.assertEqual(dry["updated"], [])
        self.assertEqual(dry["unchanged"], [])
        self.assertEqual(dry["removed"], [])
        self.assertEqual(dry["resulting_count"], 4)
        self.assertFalse(target.exists())
        self.assertFalse(target.parent.exists())
        self.assertNotIn("path", dry)

        # Apply initial payload
        applied = pricing_overrides.import_overrides_payload(
            initial_payload,
            path=target,
            merge=True,
            dry_run=False,
        )
        self.assertTrue(applied["applied"])
        self.assertFalse(applied["dry_run"])
        self.assertTrue(target.is_file())
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(os.stat(target).st_mode), 0o600)

        before_bytes = target.read_bytes()
        before_mtime = os.stat(target).st_mtime_ns

        # Re-importing equivalent payload (string/int rate variations) is an idempotent no-op
        equiv_payload = {
            "models": {
                "existing-keep": {"input": "1.0", "output": "2.00"},
                "existing-update": {"input": "2", "output": 4.0},
                "existing-same": {"input": 3.0, "output": "6"},
                "existing-zero-paid": {"input": "0", "output": 0, "cache_read": 0, "cache_write": 0, "free": False},
            }
        }
        noop = pricing_overrides.import_overrides_payload(equiv_payload, path=target, merge=True)
        self.assertFalse(noop["has_changes"])
        self.assertFalse(noop["applied"])
        self.assertEqual(noop["unchanged"], ["existing-keep", "existing-same", "existing-update", "existing-zero-paid"])
        self.assertEqual(target.read_bytes(), before_bytes)
        self.assertEqual(os.stat(target).st_mtime_ns, before_mtime)

        # Merge plan & dry_run on existing file must not mutate disk
        merge_payload = {
            "schema_version": 1,
            "overrides": {
                "existing-same": {"input": "3.00", "output": "6.0"},
                "existing-update": {"input": 2.5, "output": 5.0},
                "existing-zero-paid": pricing_overrides.free_tier_override(),
                "new-local": pricing_overrides.free_tier_override(note="Ollama Qwen"),
            },
        }
        plan_merge = pricing_overrides.plan_overrides_import(
            merge_payload,
            existing=json.loads(target.read_text(encoding="utf-8")),
            merge=True,
        )
        self.assertEqual(plan_merge["added"], ["new-local"])
        self.assertEqual(plan_merge["updated"], ["existing-update", "existing-zero-paid"])
        self.assertEqual(plan_merge["unchanged"], ["existing-same"])
        self.assertEqual(plan_merge["removed"], [])
        self.assertEqual(plan_merge["resulting_count"], 5)

        dry_merge = pricing_overrides.import_overrides_payload(merge_payload, path=target, merge=True, dry_run=True)
        self.assertFalse(dry_merge["applied"])
        self.assertTrue(dry_merge["dry_run"])
        self.assertEqual(dry_merge["added"], ["new-local"])
        self.assertEqual(target.read_bytes(), before_bytes)

        # Apply merge
        res_merge = pricing_overrides.import_overrides_payload(merge_payload, path=target, merge=True)
        self.assertTrue(res_merge["applied"])
        self.assertEqual(res_merge["resulting_count"], 5)
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(os.stat(target).st_mode), 0o600)

        # Replace mode (merge=False): dry-run shows removed, then apply removes them
        replace_payload = {
            "new-local": pricing_overrides.free_tier_override(note="Ollama Qwen"),
            "brand-new": {"input": 0.5, "output": 1.5, "cache_read": 0.05},
        }
        dry_replace = pricing_overrides.import_overrides_payload(
            replace_payload,
            path=target,
            merge=False,
            dry_run=True,
        )
        self.assertFalse(dry_replace["applied"])
        self.assertEqual(dry_replace["added"], ["brand-new"])
        self.assertEqual(dry_replace["unchanged"], ["new-local"])
        self.assertEqual(
            dry_replace["removed"],
            ["existing-keep", "existing-same", "existing-update", "existing-zero-paid"],
        )
        self.assertEqual(dry_replace["resulting_count"], 2)

        res_replace = pricing_overrides.import_overrides_payload(
            replace_payload,
            path=target,
            merge=False,
            dry_run=False,
        )
        self.assertTrue(res_replace["applied"])
        self.assertEqual(res_replace["resulting_count"], 2)
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(os.stat(target).st_mode), 0o600)
        final_store = json.loads(target.read_text(encoding="utf-8"))
        self.assertEqual(sorted(final_store["overrides"].keys()), ["brand-new", "new-local"])
        self.assertEqual(final_store["overrides"]["new-local"]["note"], "Ollama Qwen")

    def test_import_rejects_malformed_and_malicious_payloads_without_touching_disk(self) -> None:
        target = Path(self.cache_dir) / "protected.json"
        pricing_overrides.import_overrides_payload(
            {"safe-model": {"input": 1.0, "output": 2.0}},
            path=target,
        )
        original_bytes = target.read_bytes()

        too_many = {
            f"m-{i}": {"input": 1.0, "output": 2.0}
            for i in range(pricing_overrides.MAX_IMPORT_ENTRIES + 1)
        }
        bad_payloads = [
            None,
            [],
            "not-a-dict",
            42,
            {"schema_version": 2, "overrides": {}},
            {"schema_version": True, "overrides": {}},
            {"schema": 1, "schema_version": 2, "overrides": {}},
            {"schema_version": 1},
            {"overrides": {}, "models": {}},
            {"overrides": []},
            {"models": "bad"},
            {"m1": "not-a-dict"},
            {"m1": {"input": True, "output": 1}},
            {"m1": {"input": 1, "output": False}},
            {"m1": {"input": float("nan"), "output": 1}},
            {"m1": {"input": float("inf"), "output": 1}},
            {"m1": {"input": float("-inf"), "output": 1}},
            {"m1": {"input": "NaN", "output": 1}},
            {"m1": {"input": "sNaN", "output": 1}},
            {"m1": {"input": "inf", "output": 1}},
            {"m1": {"input": "-inf", "output": 1}},
            {"m1": {"input": "Infinity", "output": 1}},
            {"m1": {"input": -0.01, "output": 1}},
            {"m1": {"input": -0.0, "output": 1}},
            {"m1": {"input": 1, "output": "-2"}},
            {"m1": {"input": 100_000.01, "output": 1}},
            {"m1": {"input": "1.1234567", "output": 1}},
            {"m1": {"input": "١٢", "output": 1}},
            {"m1": {"input": "２.５", "output": 1}},
            {"m1": {"input": 1}},
            {"m1": {"free": True, "input": 0.5}},
            {"m1": {"free": "true"}},
            {"m1": {"input": 1, "output": 2, "note": "bad\x00note"}},
            {"m1": {"input": 1, "output": 2, "note": "x" * (pricing_overrides.MAX_NOTE_LEN + 1)}},
            {"m1": {"input": 1, "output": 2, "note": 123}},
            {"": {"input": 1, "output": 2}},
            {"   ": {"input": 1, "output": 2}},
            {"bad\x00id": {"input": 1, "output": 2}},
            {"bad\nid": {"input": 1, "output": 2}},
            {"bad\tid": {"input": 1, "output": 2}},
            {"bad\x7fid": {"input": 1, "output": 2}},
            {"x" * (pricing_overrides.MAX_MODEL_LEN + 1): {"input": 1, "output": 2}},
            {"dup": {"input": 1, "output": 2}, " dup ": {"input": 1, "output": 2}},
            too_many,
        ]
        for idx, bad in enumerate(bad_payloads):
            with self.subTest(case=idx):
                with self.assertRaises(ValueError):
                    pricing_overrides.plan_overrides_import(bad)
                with self.assertRaises(ValueError):
                    pricing_overrides.import_overrides_payload(bad, path=target, merge=False)
                self.assertEqual(target.read_bytes(), original_bytes)

        # Invalid merge / dry_run flags
        with self.assertRaises(ValueError):
            pricing_overrides.plan_overrides_import({}, merge="yes")  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            pricing_overrides.import_overrides_payload({}, path=target, dry_run=1)  # type: ignore[arg-type]
        self.assertEqual(target.read_bytes(), original_bytes)

        # Merge exceeding MAX_IMPORT_ENTRIES
        existing_max = {
            f"e-{i}": {"input": 1.0, "output": 2.0, "cache_read": None, "cache_write": None, "free": False}
            for i in range(pricing_overrides.MAX_IMPORT_ENTRIES)
        }
        with self.assertRaises(ValueError) as ctx:
            pricing_overrides.plan_overrides_import({"extra": {"input": 1, "output": 2}}, existing=existing_max, merge=True)
        self.assertEqual(str(ctx.exception), "too_many_overrides")

    def test_free_tier_override_round_trip_and_validation(self) -> None:
        plain = pricing_overrides.free_tier_override()
        self.assertEqual(
            plain,
            {"input": 0.0, "output": 0.0, "cache_read": 0.0, "cache_write": 0.0, "free": True},
        )
        self.assertNotIn("note", plain)

        noted = pricing_overrides.free_tier_override(note="  Ollama local server  ")
        self.assertEqual(noted["note"], "Ollama local server")

        for bad_note in (123, "bad\x00note", "line1\nline2", "n" * (pricing_overrides.MAX_NOTE_LEN + 1)):
            with self.subTest(bad_note=repr(bad_note)):
                with self.assertRaises(ValueError):
                    pricing_overrides.free_tier_override(note=bad_note)  # type: ignore[arg-type]

        # End-to-end save/load/decimal/catalog/export/import round-trip
        saved_path = pricing_overrides.save_overrides(
            {
                "schema": 1,
                "overrides": {
                    "ollama/llama3:8b": noted,
                    "vllm/qwen": plain,
                },
            },
            cache_dir=self.cache_dir,
        )
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(os.stat(saved_path).st_mode), 0o600)

        loaded = pricing_overrides.load_overrides(cache_dir=self.cache_dir)
        self.assertEqual(loaded["overrides"]["ollama/llama3:8b"]["note"], "Ollama local server")
        self.assertNotIn("note", loaded["overrides"]["vllm/qwen"])
        self.assertTrue(loaded["overrides"]["ollama/llama3:8b"]["free"])

        dec = pricing_overrides.to_decimal_rates(loaded)
        self.assertEqual(
            dec["ollama/llama3:8b"],
            [Decimal("0"), Decimal("0"), Decimal("0"), Decimal("0"), Decimal("0")],
        )
        cat = pricing_overrides.to_catalog_entries(loaded)
        self.assertEqual(cat["ollama/llama3:8b"]["rates"], ["0", "0", "0", "0", "0"])
        self.assertEqual(cat["ollama/llama3:8b"]["tier"], "User override (free)")

        exported = pricing_overrides.export_overrides_payload(path=saved_path)
        reimported = pricing_overrides.import_overrides_payload(exported, path=saved_path, merge=False)
        self.assertFalse(reimported["has_changes"])
        self.assertFalse(reimported["applied"])
        self.assertEqual(reimported["unchanged"], ["ollama/llama3:8b", "vllm/qwen"])


class PricingPresetPacksAndDiscountTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="tokens-ov-preset-")
        self.cache_dir = self._tmp.name
        self._orig_cache_dir = config.CACHE_DIR
        self._orig_env = os.environ.get(pricing_overrides.ENV_OVERRIDES_FILE)
        config.CACHE_DIR = self.cache_dir
        os.environ.pop(pricing_overrides.ENV_OVERRIDES_FILE, None)

    def tearDown(self) -> None:
        config.CACHE_DIR = self._orig_cache_dir
        if self._orig_env is None:
            os.environ.pop(pricing_overrides.ENV_OVERRIDES_FILE, None)
        else:
            os.environ[pricing_overrides.ENV_OVERRIDES_FILE] = self._orig_env
        self._tmp.cleanup()

    def test_list_preset_packs_deterministic_and_immutable(self) -> None:
        packs = pricing_overrides.list_preset_packs()
        names = [p["name"] for p in packs]
        self.assertEqual(names, ["local-lmstudio", "local-ollama", "local-vllm", "openrouter-free"])
        for pack in packs:
            self.assertEqual(set(pack.keys()), {"name", "description", "model_count", "models"})
            self.assertTrue(pack["description"])
            self.assertEqual(pack["model_count"], len(pack["models"]))
            self.assertEqual(pack["models"], sorted(pack["models"]))
            self.assertGreater(pack["model_count"], 0)

        ollama = next(p for p in packs if p["name"] == "local-ollama")
        for expected_model in (
            "qwen2.5-coder:32b",
            "qwen3-coder:30b",
            "deepseek-r1:32b",
            "deepseek-coder-v2",
            "codellama:34b",
            "llama3.3:70b",
        ):
            self.assertIn(expected_model, ollama["models"])

        # Mutating returned summaries must not mutate module state.
        packs[0]["models"].append("evil-model")
        packs[0]["name"] = "tampered"
        packs.clear()
        fresh = pricing_overrides.list_preset_packs()
        self.assertEqual(
            [p["name"] for p in fresh],
            ["local-lmstudio", "local-ollama", "local-vllm", "openrouter-free"],
        )
        self.assertNotIn("evil-model", fresh[0]["models"])

    def test_preset_pack_payload_format_and_invalid_names(self) -> None:
        for pack in pricing_overrides.list_preset_packs():
            name = pack["name"]
            payload = pricing_overrides.preset_pack_payload(name)
            self.assertEqual(payload["schema_version"], pricing_overrides.EXPORT_SCHEMA_VERSION)
            self.assertEqual(list(payload["overrides"].keys()), pack["models"])
            self.assertEqual(payload, pricing_overrides.export_overrides_payload(payload))
            serialized = json.dumps(payload, allow_nan=False, separators=(",", ":"))
            self.assertNotIn("updated_at", serialized)
            self.assertNotIn("/Users/", serialized)
            for model, entry in payload["overrides"].items():
                with self.subTest(pack=name, model=model):
                    self.assertEqual(entry["input"], 0.0)
                    self.assertEqual(entry["output"], 0.0)
                    self.assertEqual(entry["cache_read"], 0.0)
                    self.assertEqual(entry["cache_write"], 0.0)
                    self.assertTrue(entry["free"])
                    self.assertTrue(entry.get("note"))

        # Whitespace trimming allowed; mutating result does not leak.
        p1 = pricing_overrides.preset_pack_payload("  local-ollama  ")
        p1["overrides"]["codellama:34b"]["input"] = 999.0
        p2 = pricing_overrides.preset_pack_payload("local-ollama")
        self.assertEqual(p2["overrides"]["codellama:34b"]["input"], 0.0)

        for bad_name in ("", "   ", "unknown", "LOCAL-OLLAMA", "../etc/passwd", None, 123):
            with self.subTest(bad_name=repr(bad_name)):
                with self.assertRaises(ValueError) as ctx:
                    pricing_overrides.preset_pack_payload(bad_name)  # type: ignore[arg-type]
                msg = str(ctx.exception)
                self.assertIn("local-ollama", msg)
                self.assertIn("local-lmstudio", msg)
                self.assertIn("local-vllm", msg)
                self.assertIn("openrouter-free", msg)

    def test_preset_pack_end_to_end_plan_import_0600_and_idempotent(self) -> None:
        target = Path(self.cache_dir) / "nested" / "presets.json"
        ollama_payload = pricing_overrides.preset_pack_payload("local-ollama")
        lmstudio_payload = pricing_overrides.preset_pack_payload("local-lmstudio")

        plan = pricing_overrides.plan_overrides_import(ollama_payload, existing=None, merge=True)
        self.assertTrue(plan["has_changes"])
        self.assertEqual(plan["added"], sorted(ollama_payload["overrides"].keys()))
        self.assertEqual(plan["updated"], [])
        self.assertEqual(plan["removed"], [])
        self.assertEqual(plan["resulting_count"], len(ollama_payload["overrides"]))

        dry = pricing_overrides.import_overrides_payload(
            ollama_payload, path=target, merge=True, dry_run=True
        )
        self.assertTrue(dry["dry_run"])
        self.assertFalse(dry["applied"])
        self.assertFalse(target.exists())
        self.assertFalse(target.parent.exists())

        applied = pricing_overrides.import_overrides_payload(
            ollama_payload, path=target, merge=True, dry_run=False
        )
        self.assertTrue(applied["applied"])
        self.assertFalse(applied["dry_run"])
        self.assertTrue(target.is_file())
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(os.stat(target).st_mode), 0o600)

        before_bytes = target.read_bytes()
        before_mtime = os.stat(target).st_mtime_ns
        noop = pricing_overrides.import_overrides_payload(
            ollama_payload, path=target, merge=True, dry_run=False
        )
        self.assertFalse(noop["has_changes"])
        self.assertFalse(noop["applied"])
        self.assertEqual(noop["unchanged"], sorted(ollama_payload["overrides"].keys()))
        self.assertEqual(target.read_bytes(), before_bytes)
        self.assertEqual(os.stat(target).st_mtime_ns, before_mtime)

        # Merge a second preset pack cleanly without dropping the first.
        merged = pricing_overrides.import_overrides_payload(
            lmstudio_payload, path=target, merge=True, dry_run=False
        )
        self.assertTrue(merged["applied"])
        self.assertEqual(
            merged["resulting_count"],
            len(ollama_payload["overrides"]) + len(lmstudio_payload["overrides"]),
        )
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(os.stat(target).st_mode), 0o600)

        os.environ[pricing_overrides.ENV_OVERRIDES_FILE] = str(target)
        dec_rates = pricing_overrides.to_decimal_rates()
        self.assertEqual(
            dec_rates["qwen2.5-coder:32b"],
            [Decimal("0"), Decimal("0"), Decimal("0"), Decimal("0"), Decimal("0")],
        )
        cat = pricing_overrides.to_catalog_entries()
        self.assertEqual(cat["qwen2.5-coder:32b"]["tier"], "User override (free)")
        self.assertEqual(cat["qwen2.5-coder:32b"]["rates"], ["0", "0", "0", "0", "0"])

    def test_scale_overrides_payload_exact_decimal_discounts_and_immutability(self) -> None:
        source = {
            "schema_version": 1,
            "host": "private-box.local",
            "updated_at": "2026-12-20T00:00:00Z",
            "overrides": {
                "z-enterprise": {
                    "input": 3.0,
                    "output": 15.0,
                    "cache_read": 0.3,
                    "cache_write": 3.75,
                    "reasoning": 10.0,
                    "free": False,
                    "note": "Enterprise contract",
                    "source_path": "/secret/path.json",
                },
                "a-float-trap": {
                    "input": "1.15",
                    "output": 0.1,
                    "cache_read": None,
                    "cache_write": None,
                    "reasoning": None,
                    "free": False,
                    "note": "Float trap check",
                },
                "m-round": {
                    "input": "0.000001",
                    "output": "1.234565",
                    "cache_read": 0,
                    "free": False,
                },
                "f-local": pricing_overrides.free_tier_override(note="Local free"),
            },
        }
        snapshot = copy.deepcopy(source)
        missing_target = Path(self.cache_dir) / "should-not-exist.json"
        os.environ[pricing_overrides.ENV_OVERRIDES_FILE] = str(missing_target)

        # 15% discount (Decimal exact: 1.15 * 0.85 == 0.9775, not 0.9774999999999999)
        d15 = pricing_overrides.scale_overrides_payload(source, discount_pct=15)
        self.assertEqual(d15["schema_version"], pricing_overrides.EXPORT_SCHEMA_VERSION)
        self.assertEqual(
            list(d15["overrides"].keys()),
            ["a-float-trap", "f-local", "m-round", "z-enterprise"],
        )
        self.assertEqual(d15["overrides"]["z-enterprise"]["input"], 2.55)
        self.assertEqual(d15["overrides"]["z-enterprise"]["output"], 12.75)
        self.assertEqual(d15["overrides"]["z-enterprise"]["cache_read"], 0.255)
        self.assertEqual(d15["overrides"]["z-enterprise"]["cache_write"], 3.1875)
        self.assertEqual(d15["overrides"]["z-enterprise"]["reasoning"], 8.5)
        self.assertFalse(d15["overrides"]["z-enterprise"]["free"])
        self.assertEqual(d15["overrides"]["z-enterprise"]["note"], "Enterprise contract")

        self.assertEqual(d15["overrides"]["a-float-trap"]["input"], 0.9775)
        self.assertEqual(d15["overrides"]["a-float-trap"]["output"], 0.085)
        self.assertIsNone(d15["overrides"]["a-float-trap"]["cache_read"])
        self.assertIsNone(d15["overrides"]["a-float-trap"]["cache_write"])
        self.assertIsNone(d15["overrides"]["a-float-trap"]["reasoning"])
        self.assertEqual(d15["overrides"]["a-float-trap"]["note"], "Float trap check")

        # Entry without reasoning must not gain a spurious reasoning key.
        self.assertNotIn("reasoning", d15["overrides"]["m-round"])
        self.assertNotIn("reasoning", d15["overrides"]["f-local"])
        self.assertEqual(d15["overrides"]["f-local"]["input"], 0.0)
        self.assertTrue(d15["overrides"]["f-local"]["free"])
        self.assertEqual(d15["overrides"]["f-local"]["note"], "Local free")

        # Metadata stripped and allow_nan=False JSON serializable.
        d15_json = json.dumps(d15, allow_nan=False, separators=(",", ":"))
        for forbidden in ("private-box.local", "updated_at", "source_path", "/secret/path.json"):
            self.assertNotIn(forbidden, d15_json)

        # Equivalent discount_pct input representations produce identical output.
        for eq_pct in (15.0, Decimal("15.00"), " 15 "):
            with self.subTest(discount_pct=repr(eq_pct)):
                self.assertEqual(
                    pricing_overrides.scale_overrides_payload(source, discount_pct=eq_pct),
                    d15,
                )

        # 30% discount (Decimal exact: 0.1 * 0.7 == 0.07, not 0.06999999999999999)
        d30 = pricing_overrides.scale_overrides_payload(source, discount_pct="30")
        self.assertEqual(d30["overrides"]["a-float-trap"]["output"], 0.07)
        self.assertEqual(d30["overrides"]["z-enterprise"]["input"], 2.1)
        self.assertEqual(d30["overrides"]["z-enterprise"]["output"], 10.5)
        self.assertEqual(d30["overrides"]["z-enterprise"]["cache_read"], 0.21)
        self.assertEqual(d30["overrides"]["z-enterprise"]["cache_write"], 2.625)
        self.assertEqual(d30["overrides"]["z-enterprise"]["reasoning"], 7.0)

        # 50% discount rounding to 6 decimal places (ROUND_HALF_UP).
        d50 = pricing_overrides.scale_overrides_payload(source, discount_pct=50)
        self.assertEqual(d50["overrides"]["m-round"]["input"], 0.000001)
        self.assertEqual(d50["overrides"]["m-round"]["output"], 0.617283)

        # 100% discount zeros all non-None rates, normalizes -0.0, preserves None/free/note.
        for full_pct in (100, 100.0, Decimal("100"), "1e2"):
            with self.subTest(full_pct=repr(full_pct)):
                d100 = pricing_overrides.scale_overrides_payload(source, discount_pct=full_pct)
                ent = d100["overrides"]["z-enterprise"]
                for field in ("input", "output", "cache_read", "cache_write", "reasoning"):
                    self.assertEqual(ent[field], 0.0)
                    self.assertEqual(math.copysign(1.0, ent[field]), 1.0)
                self.assertFalse(ent["free"])
                self.assertEqual(ent["note"], "Enterprise contract")
                trap = d100["overrides"]["a-float-trap"]
                self.assertEqual(trap["input"], 0.0)
                self.assertEqual(trap["output"], 0.0)
                self.assertIsNone(trap["cache_read"])
                self.assertIsNone(trap["cache_write"])
                self.assertIsNone(trap["reasoning"])
                self.assertTrue(d100["overrides"]["f-local"]["free"])
                json.dumps(d100, allow_nan=False)

        # Tiny remaining fraction rounds cleanly to +0.0.
        tiny = pricing_overrides.scale_overrides_payload(
            {"m": {"input": 1, "output": 1}},
            discount_pct="99.999999",
        )
        self.assertEqual(tiny["overrides"]["m"]["input"], 0.0)
        self.assertEqual(math.copysign(1.0, tiny["overrides"]["m"]["input"]), 1.0)

        # Preset pack round-trip through scale_overrides_payload remains identical.
        ollama = pricing_overrides.preset_pack_payload("local-ollama")
        self.assertEqual(pricing_overrides.scale_overrides_payload(ollama, discount_pct=20), ollama)

        # All 4 wrapper shapes work identically.
        bare = {"m": {"input": 10, "output": 20, "note": "Bare"}}
        expected_bare = pricing_overrides.scale_overrides_payload(bare, discount_pct=10)
        self.assertEqual(
            pricing_overrides.scale_overrides_payload({"models": bare}, discount_pct=10),
            expected_bare,
        )
        self.assertEqual(
            pricing_overrides.scale_overrides_payload({"schema": 1, "overrides": bare}, discount_pct=10),
            expected_bare,
        )

        # Input immutability and zero disk writes verified.
        self.assertEqual(source, snapshot)
        self.assertFalse(missing_target.exists())

        # Scaled payload integrates cleanly with plan/import (0600) and export.
        out_path = Path(self.cache_dir) / "scaled.json"
        plan = pricing_overrides.plan_overrides_import(d15, existing=None, merge=True)
        self.assertEqual(plan["added"], ["a-float-trap", "f-local", "m-round", "z-enterprise"])
        imported = pricing_overrides.import_overrides_payload(d15, path=out_path, merge=True)
        self.assertTrue(imported["applied"])
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(os.stat(out_path).st_mode), 0o600)
        reexported = pricing_overrides.export_overrides_payload(path=out_path)
        self.assertEqual(reexported["overrides"]["z-enterprise"]["input"], 2.55)
        self.assertEqual(reexported["overrides"]["z-enterprise"]["note"], "Enterprise contract")

    def test_scale_overrides_payload_rejects_bad_discounts_and_payloads(self) -> None:
        valid = {"m1": {"input": 1.0, "output": 2.0}}
        bad_discounts = [
            0,
            0.0,
            -0.0,
            -1,
            -15.5,
            100.000001,
            101,
            float("nan"),
            float("inf"),
            float("-inf"),
            "NaN",
            "sNaN",
            "inf",
            "-inf",
            "Infinity",
            True,
            False,
            None,
            "",
            "   ",
            "1_5",
            "١٥",
            "１５",
            "abc",
            [15],
            {"pct": 15},
        ]
        for bad in bad_discounts:
            with self.subTest(discount_pct=repr(bad)):
                with self.assertRaises(ValueError) as ctx:
                    pricing_overrides.scale_overrides_payload(valid, discount_pct=bad)  # type: ignore[arg-type]
                self.assertEqual(str(ctx.exception), "invalid_discount_pct")

        bad_payloads = [
            None,
            [],
            "bad",
            {"schema_version": 2, "overrides": {}},
            {"overrides": {}, "models": {}},
            {"m1": {"input": float("nan"), "output": 1}},
            {"m1": {"input": -1, "output": 1}},
            {"m1": {"input": 1, "output": 2, "reasoning": -0.5}},
            {"m1": {"input": 1, "output": 2, "reasoning": True}},
            {"m1": {"input": 1, "output": 2, "reasoning": float("nan")}},
            {"m1": {"input": 1, "output": 2, "reasoning": "1.1234567"}},
            {"m1": {"free": True, "reasoning": 1.0}},
            {"m1": {"input": 1}},
            {"dup": {"input": 1, "output": 2}, " dup ": {"input": 1, "output": 2}},
        ]
        for idx, bad in enumerate(bad_payloads):
            with self.subTest(payload_case=idx):
                with self.assertRaises(ValueError):
                    pricing_overrides.scale_overrides_payload(bad, discount_pct=10)

    def test_openrouter_free_preset_no_overlap_and_end_to_end_import(self) -> None:
        packs = pricing_overrides.list_preset_packs()
        by_name = {p["name"]: p for p in packs}
        self.assertIn("openrouter-free", by_name)

        openrouter = by_name["openrouter-free"]
        self.assertEqual(openrouter["model_count"], 6)
        self.assertEqual(len(openrouter["models"]), 6)
        self.assertEqual(openrouter["models"], sorted(openrouter["models"]))
        for model in openrouter["models"]:
            with self.subTest(model=model):
                self.assertTrue(model.endswith(":free"))
                self.assertEqual(pricing_overrides.validate_model_id(model), model)

        # No model overlap (exact or case-insensitive) with any of the 3 local preset packs.
        openrouter_set = set(openrouter["models"])
        openrouter_lower = {m.lower() for m in openrouter_set}
        for local_name in ("local-lmstudio", "local-ollama", "local-vllm"):
            local_models = set(by_name[local_name]["models"])
            self.assertEqual(openrouter_set & local_models, set())
            self.assertEqual(openrouter_lower & {m.lower() for m in local_models}, set())

        payload = pricing_overrides.preset_pack_payload("openrouter-free")
        self.assertEqual(payload["schema_version"], pricing_overrides.EXPORT_SCHEMA_VERSION)
        self.assertEqual(list(payload["overrides"].keys()), openrouter["models"])
        for model, entry in payload["overrides"].items():
            self.assertEqual(entry["input"], 0.0)
            self.assertEqual(entry["output"], 0.0)
            self.assertEqual(entry["cache_read"], 0.0)
            self.assertEqual(entry["cache_write"], 0.0)
            self.assertTrue(entry["free"])
            self.assertTrue(entry.get("note"))

        target = Path(self.cache_dir) / "nested" / "openrouter.json"
        plan = pricing_overrides.plan_overrides_import(payload, existing=None, merge=True)
        self.assertTrue(plan["has_changes"])
        self.assertEqual(plan["added"], openrouter["models"])
        self.assertEqual(plan["resulting_count"], 6)

        dry = pricing_overrides.import_overrides_payload(
            payload, path=target, merge=True, dry_run=True
        )
        self.assertTrue(dry["dry_run"])
        self.assertFalse(dry["applied"])
        self.assertFalse(target.exists())

        applied = pricing_overrides.import_overrides_payload(
            payload, path=target, merge=True, dry_run=False
        )
        self.assertTrue(applied["applied"])
        self.assertFalse(applied["dry_run"])
        self.assertTrue(target.is_file())
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(os.stat(target).st_mode), 0o600)

        noop = pricing_overrides.import_overrides_payload(
            payload, path=target, merge=True, dry_run=False
        )
        self.assertFalse(noop["has_changes"])
        self.assertFalse(noop["applied"])
        self.assertEqual(noop["unchanged"], openrouter["models"])

        # Merging with local-ollama yields 12 distinct entries with no conflicts.
        ollama_payload = pricing_overrides.preset_pack_payload("local-ollama")
        merged = pricing_overrides.import_overrides_payload(
            ollama_payload, path=target, merge=True, dry_run=False
        )
        self.assertTrue(merged["applied"])
        self.assertEqual(merged["resulting_count"], 6 + len(ollama_payload["overrides"]))

        os.environ[pricing_overrides.ENV_OVERRIDES_FILE] = str(target)
        sample_model = openrouter["models"][0]
        self.assertEqual(
            pricing_overrides.to_decimal_rates()[sample_model],
            [Decimal("0"), Decimal("0"), Decimal("0"), Decimal("0"), Decimal("0")],
        )
        cat = pricing_overrides.to_catalog_entries()[sample_model]
        self.assertEqual(cat["tier"], "User override (free)")
        self.assertEqual(cat["rates"], ["0", "0", "0", "0", "0"])

    def test_batch_api_discount_payload_50_pct_note_and_immutability(self) -> None:
        source = {
            "schema_version": 1,
            "host": "private-box.local",
            "overrides": {
                "gpt-batch": {
                    "input": 2.5,
                    "output": 10.0,
                    "cache_read": 0.25,
                    "cache_write": None,
                    "reasoning": 5.0,
                    "free": False,
                    "note": "Standard rate",
                },
                "claude-batch": {
                    "input": "3.0",
                    "output": "15.0",
                    "free": False,
                },
                "local-free": pricing_overrides.free_tier_override(note="Free model"),
            },
        }
        snapshot = copy.deepcopy(source)
        missing_target = Path(self.cache_dir) / "batch-should-not-exist.json"
        os.environ[pricing_overrides.ENV_OVERRIDES_FILE] = str(missing_target)

        expected = pricing_overrides.scale_overrides_payload(source, discount_pct=50)
        res = pricing_overrides.batch_api_discount_payload(source)
        self.assertEqual(res, expected)
        self.assertEqual(res["overrides"]["gpt-batch"]["input"], 1.25)
        self.assertEqual(res["overrides"]["gpt-batch"]["output"], 5.0)
        self.assertEqual(res["overrides"]["gpt-batch"]["cache_read"], 0.125)
        self.assertIsNone(res["overrides"]["gpt-batch"]["cache_write"])
        self.assertEqual(res["overrides"]["gpt-batch"]["reasoning"], 2.5)
        self.assertEqual(res["overrides"]["gpt-batch"]["note"], "Standard rate")
        self.assertNotIn("note", res["overrides"]["claude-batch"])
        self.assertEqual(res["overrides"]["local-free"]["input"], 0.0)
        self.assertTrue(res["overrides"]["local-free"]["free"])

        # Deep-copy isolation: mutating output must not mutate input or fresh calls.
        res["overrides"]["gpt-batch"]["input"] = 999.0
        self.assertEqual(source, snapshot)
        self.assertEqual(
            pricing_overrides.batch_api_discount_payload(source)["overrides"]["gpt-batch"]["input"],
            1.25,
        )

        # Custom note validates, trims, and applies to all entries.
        noted = pricing_overrides.batch_api_discount_payload(source, note="  Batch API 50% off  ")
        for entry in noted["overrides"].values():
            self.assertEqual(entry["note"], "Batch API 50% off")
        serialized = json.dumps(noted, allow_nan=False, separators=(",", ":"))
        self.assertNotIn("private-box.local", serialized)

        # Blank/whitespace note preserves existing notes without adding empty note keys.
        for blank in ("", "   "):
            with self.subTest(note=repr(blank)):
                kept = pricing_overrides.batch_api_discount_payload(source, note=blank)
                self.assertEqual(kept, expected)

        # Invalid note values rejected cleanly.
        for bad_note in (123, "bad\x00note", "line1\nline2", "x" * (pricing_overrides.MAX_NOTE_LEN + 1)):
            with self.subTest(bad_note=repr(bad_note)):
                with self.assertRaises(ValueError) as ctx:
                    pricing_overrides.batch_api_discount_payload(source, note=bad_note)  # type: ignore[arg-type]
                self.assertEqual(str(ctx.exception), "invalid_note")

        # Invalid payload rejected cleanly.
        with self.assertRaises(ValueError):
            pricing_overrides.batch_api_discount_payload({"m": {"input": float("nan"), "output": 1}})

        self.assertEqual(source, snapshot)
        self.assertFalse(missing_target.exists())

    def test_diff_overrides_payloads_exact_decimal_sorting_and_contracts(self) -> None:
        fake_path = "/Users/example/.cache/tokens/pricing-overrides-v1.json"
        current = {
            "schema_version": 1,
            "path": fake_path,
            "host": "laptop.local",
            "cwd": "/tmp/secret-dir",
            "updated_at": "2026-12-20T00:00:00Z",
            "overrides": {
                "removed-b": {"input": 1.0, "output": 2.0, "source_path": fake_path},
                "removed-a": pricing_overrides.free_tier_override(note="Old free"),
                "same-model": {"input": "1.00", "output": 2, "cache_read": None, "note": "old note"},
                "z-change": {
                    "input": 0.1,
                    "output": 1.0,
                    "cache_read": 0.0,
                    "cache_write": None,
                    "reasoning": 10.0,
                },
                "a-change": {
                    "input": "1.15",
                    "output": 2.0,
                    "cache_read": 0.5,
                    "cache_write": 0.0,
                    "reasoning": 4.0,
                },
            },
        }
        incoming = {
            "schema": 1,
            "host": "other-box.local",
            "overrides": {
                "added-z": {"input": 3.0, "output": 6.0},
                "added-a": pricing_overrides.free_tier_override(note="New free"),
                "same-model": {"input": 1, "output": "2.000", "reasoning": None, "note": "new note"},
                "z-change": {
                    "input": 0.3,
                    "output": 0.0,
                    "cache_read": 0.25,
                    "cache_write": 1.5,
                    "reasoning": None,
                },
                "a-change": {
                    "input": 0.9775,
                    "output": 2.0,
                    "cache_read": 0.5,
                    "cache_write": 0.0,
                    "reasoning": 5.0,
                },
            },
        }
        cur_snap = copy.deepcopy(current)
        inc_snap = copy.deepcopy(incoming)
        missing_target = Path(self.cache_dir) / "diff-should-not-exist.json"
        os.environ[pricing_overrides.ENV_OVERRIDES_FILE] = str(missing_target)

        diff = pricing_overrides.diff_overrides_payloads(current, incoming)
        self.assertEqual(
            set(diff.keys()),
            {"added", "removed", "changed", "unchanged_count", "summary"},
        )
        self.assertEqual(diff["added"], ["added-a", "added-z"])
        self.assertEqual(diff["removed"], ["removed-a", "removed-b"])
        self.assertEqual(diff["unchanged_count"], 1)
        self.assertEqual(
            diff["summary"],
            {
                "added_count": 2,
                "removed_count": 2,
                "changed_count": 2,
                "unchanged_count": 1,
            },
        )
        self.assertEqual([item["model"] for item in diff["changed"]], ["a-change", "z-change"])

        a_fields = diff["changed"][0]["fields"]
        self.assertEqual(list(a_fields.keys()), ["input", "reasoning"])
        self.assertEqual(
            a_fields["input"],
            {"old": 1.15, "new": 0.9775, "delta": -0.1725, "pct_delta": -15.0},
        )
        self.assertEqual(
            a_fields["reasoning"],
            {"old": 4.0, "new": 5.0, "delta": 1.0, "pct_delta": 25.0},
        )

        z_fields = diff["changed"][1]["fields"]
        self.assertEqual(
            list(z_fields.keys()),
            ["input", "output", "cache_read", "cache_write", "reasoning"],
        )
        # Exact Decimal arithmetic avoids 0.3 - 0.1 == 0.19999999999999998.
        self.assertEqual(
            z_fields["input"],
            {"old": 0.1, "new": 0.3, "delta": 0.2, "pct_delta": 200.0},
        )
        self.assertEqual(
            z_fields["output"],
            {"old": 1.0, "new": 0.0, "delta": -1.0, "pct_delta": -100.0},
        )
        # old == 0 prevents division by zero -> pct_delta is None.
        self.assertEqual(
            z_fields["cache_read"],
            {"old": 0.0, "new": 0.25, "delta": 0.25, "pct_delta": None},
        )
        # None -> value and value -> None transitions keep delta/pct_delta honest as None.
        self.assertEqual(
            z_fields["cache_write"],
            {"old": None, "new": 1.5, "delta": None, "pct_delta": None},
        )
        self.assertEqual(
            z_fields["reasoning"],
            {"old": 10.0, "new": None, "delta": None, "pct_delta": None},
        )

        # Deterministic JSON serialization with allow_nan=False and zero path/host leakage.
        json_1 = json.dumps(diff, allow_nan=False, separators=(",", ":"))
        json_2 = json.dumps(
            pricing_overrides.diff_overrides_payloads(current, incoming),
            allow_nan=False,
            separators=(",", ":"),
        )
        self.assertEqual(json_1, json_2)
        for forbidden in (
            "/Users/",
            fake_path,
            "laptop.local",
            "other-box.local",
            "/tmp/secret-dir",
            "updated_at",
            "source_path",
        ):
            self.assertNotIn(forbidden, json_1)

        # All wrapper shapes (bare / models / schema+overrides / schema_version+overrides) match.
        bare_cur = {"m": {"input": 2, "output": 4}}
        bare_inc = {"m": {"input": 1, "output": 4}}
        expected_bare = pricing_overrides.diff_overrides_payloads(bare_cur, bare_inc)
        self.assertEqual(
            pricing_overrides.diff_overrides_payloads({"models": bare_cur}, {"schema_version": 1, "overrides": bare_inc}),
            expected_bare,
        )
        self.assertEqual(
            expected_bare["changed"][0]["fields"]["input"],
            {"old": 2.0, "new": 1.0, "delta": -1.0, "pct_delta": -50.0},
        )

        # Batch API 50% discount diff verifies -50.0 pct_delta across non-zero fields.
        batch_src = {
            "m": {"input": 2.0, "output": 8.0, "cache_read": 0.0, "cache_write": None, "reasoning": 4.0}
        }
        batch_diff = pricing_overrides.diff_overrides_payloads(
            batch_src,
            pricing_overrides.batch_api_discount_payload(batch_src),
        )
        b_fields = batch_diff["changed"][0]["fields"]
        self.assertEqual(set(b_fields.keys()), {"input", "output", "reasoning"})
        for field in ("input", "output", "reasoning"):
            self.assertEqual(b_fields[field]["pct_delta"], -50.0)

        # Empty-to-empty diff.
        empty_diff = pricing_overrides.diff_overrides_payloads({}, {"schema_version": 1, "overrides": {}})
        self.assertEqual(
            empty_diff,
            {
                "added": [],
                "removed": [],
                "changed": [],
                "unchanged_count": 0,
                "summary": {
                    "added_count": 0,
                    "removed_count": 0,
                    "changed_count": 0,
                    "unchanged_count": 0,
                },
            },
        )

        # Inputs untouched and zero disk writes.
        self.assertEqual(current, cur_snap)
        self.assertEqual(incoming, inc_snap)
        self.assertFalse(missing_target.exists())

    def test_diff_overrides_payloads_rejects_malformed_payloads(self) -> None:
        valid = {"m1": {"input": 1.0, "output": 2.0}}
        bad_payloads = [
            None,
            [],
            "bad",
            42,
            {"schema_version": 2, "overrides": {}},
            {"overrides": {}, "models": {}},
            {"schema_version": 1},
            {"m1": {"input": float("nan"), "output": 1}},
            {"m1": {"input": float("inf"), "output": 1}},
            {"m1": {"input": -1, "output": 1}},
            {"m1": {"input": -0.0, "output": 1}},
            {"m1": {"input": True, "output": 1}},
            {"m1": {"input": "1.1234567", "output": 1}},
            {"m1": {"input": 1, "output": 2, "reasoning": -0.5}},
            {"m1": {"input": 1, "output": 2, "reasoning": float("nan")}},
            {"m1": {"free": True, "reasoning": 1.0}},
            {"m1": {"input": 1}},
            {"dup": {"input": 1, "output": 2}, " dup ": {"input": 1, "output": 2}},
            {"/secret/local/path/model\x00bad": {"input": 1, "output": 2}},
        ]
        for idx, bad in enumerate(bad_payloads):
            with self.subTest(side="current", case=idx):
                with self.assertRaises(ValueError) as ctx:
                    pricing_overrides.diff_overrides_payloads(bad, valid)
                self.assertNotIn("/secret/local/path", str(ctx.exception))
            with self.subTest(side="incoming", case=idx):
                with self.assertRaises(ValueError) as ctx:
                    pricing_overrides.diff_overrides_payloads(valid, bad)
                self.assertNotIn("/secret/local/path", str(ctx.exception))


class PricingComposeAndMarkdownTests(unittest.TestCase):
    def _a(self) -> dict:
        return {"overrides": {"m1": {"input": 1.0, "output": 2.0, "note": "A"}, "m2": {"input": 3, "output": 4}}}

    def _b(self) -> dict:
        return {"schema_version": 1, "overrides": {"m1": {"input": 5.0, "output": 6.0, "note": "B"}, "m3": {"free": True}}}

    def test_compose_last_wins_and_reports_conflicts(self) -> None:
        a, b = self._a(), self._b()
        a_snap, b_snap = copy.deepcopy(a), copy.deepcopy(b)
        out = pricing_overrides.compose_overrides_payloads(a, b)
        self.assertEqual(out["schema_version"], 1)
        self.assertEqual(sorted(out["overrides"]), ["m1", "m2", "m3"])
        self.assertEqual(out["overrides"]["m1"]["input"], 5.0)
        self.assertEqual(out["overrides"]["m1"]["note"], "B")
        self.assertEqual(
            out["conflicts"],
            [{"model": "m1", "kept_source": 1, "dropped_sources": [0]}],
        )
        self.assertEqual(a, a_snap)
        self.assertEqual(b, b_snap)
        json.dumps(out, allow_nan=False)

    def test_compose_first_wins(self) -> None:
        out = pricing_overrides.compose_overrides_payloads(self._a(), self._b(), on_conflict="first")
        self.assertEqual(out["overrides"]["m1"]["input"], 1.0)
        self.assertEqual(
            out["conflicts"],
            [{"model": "m1", "kept_source": 0, "dropped_sources": [1]}],
        )

    def test_compose_error_mode(self) -> None:
        with self.assertRaises(ValueError) as ctx:
            pricing_overrides.compose_overrides_payloads(self._a(), self._b(), on_conflict="error")
        self.assertIn("m1", str(ctx.exception))
        self.assertIn("[0, 1]", str(ctx.exception))

    def test_compose_identical_rates_are_not_conflicts(self) -> None:
        a = {"m1": {"input": 1, "output": 2, "note": "x"}}
        b = {"overrides": {"m1": {"input": 1.0, "output": 2.0, "note": "y"}}}
        for mode in ("last", "first", "error"):
            with self.subTest(mode=mode):
                out = pricing_overrides.compose_overrides_payloads(a, b, on_conflict=mode)
                self.assertEqual(out["conflicts"], [])
                self.assertEqual(
                    out["overrides"]["m1"]["note"], "x" if mode == "first" else "y"
                )

    def test_compose_three_sources_partial_conflict(self) -> None:
        p0 = {"m": {"input": 1, "output": 1}}
        p1 = {"m": {"input": 1, "output": 1}}
        p2 = {"m": {"input": 2, "output": 2}}
        last = pricing_overrides.compose_overrides_payloads(p0, p1, p2)
        self.assertEqual(
            last["conflicts"], [{"model": "m", "kept_source": 2, "dropped_sources": [0, 1]}]
        )
        first = pricing_overrides.compose_overrides_payloads(p0, p1, p2, on_conflict="first")
        self.assertEqual(
            first["conflicts"], [{"model": "m", "kept_source": 0, "dropped_sources": [2]}]
        )

    def test_compose_single_payload_and_reasoning_preserved(self) -> None:
        src = {"m": {"input": 1, "output": 2, "reasoning": 3}}
        out = pricing_overrides.compose_overrides_payloads(src)
        self.assertEqual(out["overrides"]["m"]["reasoning"], 3.0)
        out["overrides"]["m"]["input"] = 99.0
        self.assertEqual(src["m"]["input"], 1)
        differing = pricing_overrides.compose_overrides_payloads(
            src, {"m": {"input": 1, "output": 2, "reasoning": 4}}
        )
        self.assertEqual(len(differing["conflicts"]), 1)

    def test_compose_rejects_bad_input(self) -> None:
        good = {"m": {"input": 1, "output": 2}}
        with self.assertRaises(ValueError):
            pricing_overrides.compose_overrides_payloads()
        for bad_mode in ("LAST", "", None, 1, "merge"):
            with self.subTest(mode=bad_mode):
                with self.assertRaises(ValueError) as ctx:
                    pricing_overrides.compose_overrides_payloads(good, on_conflict=bad_mode)  # type: ignore[arg-type]
                self.assertIn("on_conflict", str(ctx.exception))
        for bad in (None, [], "x", {"m": {"input": -1, "output": 1}}, {"schema_version": 2, "overrides": {}}):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError) as ctx:
                    pricing_overrides.compose_overrides_payloads(good, bad)
                self.assertIn("source index 1", str(ctx.exception))

    def test_compose_rejects_too_many_models(self) -> None:
        a = {f"a{i}": {"input": 1, "output": 1} for i in range(300)}
        b = {f"b{i}": {"input": 1, "output": 1} for i in range(300)}
        with self.assertRaises(ValueError):
            pricing_overrides.compose_overrides_payloads(a, b)

    def test_compose_presets_end_to_end_with_plan_import(self) -> None:
        custom = {"overrides": {"codellama:34b": {"input": 1.5, "output": 2.5}, "my-model": {"input": 1, "output": 2}}}
        out = pricing_overrides.compose_overrides_payloads(
            pricing_overrides.preset_pack_payload("local-ollama"),
            pricing_overrides.preset_pack_payload("openrouter-free"),
            custom,
        )
        self.assertEqual(
            [c["model"] for c in out["conflicts"]], ["codellama:34b"]
        )
        plan = pricing_overrides.plan_overrides_import(out)
        self.assertEqual(plan["resulting_count"], 6 + 6 + 1)
        self.assertEqual(len(plan["added"]), 13)
        with tempfile.TemporaryDirectory() as tmp:
            target = os.path.join(tmp, "ov.json")
            res = pricing_overrides.import_overrides_payload(out, path=target)
            self.assertIn("my-model", res["added"])
            with open(target, encoding="utf-8") as fh:
                stored = json.load(fh)
            self.assertEqual(stored["overrides"]["codellama:34b"]["input"], 1.5)

    def test_render_markdown_basic_en(self) -> None:
        payload = {
            "overrides": {
                "zeta": {"input": 1.5, "output": 2, "cache_read": 0.15, "reasoning": 3, "note": "n1"},
                "alpha": {"free": True, "note": "local"},
                "mid": {"input": 0, "output": 0},
            }
        }
        snap = copy.deepcopy(payload)
        md = pricing_overrides.render_overrides_markdown(payload, title="Pricing")
        self.assertEqual(payload, snap)
        lines = md.splitlines()
        self.assertEqual(lines[0], "### Pricing")
        self.assertIn("$/1M tokens", md)
        header = "| Model | Input | Output | Cache read | Cache write | Reasoning | Note |"
        self.assertIn(header, lines)
        rows = [ln for ln in lines if ln.startswith("| `")]
        self.assertEqual([r.split("`")[1] for r in rows], ["alpha", "mid", "zeta"])
        self.assertEqual(
            rows[0], "| `alpha` | $0 | $0 | $0 | $0 | - | **Free** local |"
        )
        self.assertEqual(rows[2], "| `zeta` | $1.5 | $2 | $0.15 | - | $3 | n1 |")
        for ln in lines[lines.index(header):]:
            if ln:
                self.assertEqual(ln.count("|"), 8, ln)
        md.encode("ascii")
        md.encode("cp1252")
        self.assertEqual(md, pricing_overrides.render_overrides_markdown(payload, title="Pricing"))
        self.assertTrue(md.endswith("\n"))

    def test_render_markdown_zh(self) -> None:
        md = pricing_overrides.render_overrides_markdown(
            {"m": {"input": 1, "output": 2}}, lang="zh"
        )
        self.assertIn("| 模型 | 输入 | 输出 | 缓存读取 | 缓存写入 | 推理 | 备注 |", md)
        self.assertIn("—", md)
        self.assertNotIn("Cache read", md)
        free = pricing_overrides.render_overrides_markdown({"f": {"free": True}}, lang="zh")
        self.assertIn("**免费**", free)

    def test_render_markdown_empty_payload_is_one_line(self) -> None:
        for lang in ("en", "zh"):
            with self.subTest(lang=lang):
                md = pricing_overrides.render_overrides_markdown({"overrides": {}}, lang=lang)
                self.assertEqual(len(md.strip().splitlines()), 1)
                self.assertNotIn("|", md)
        en = pricing_overrides.render_overrides_markdown({})
        en.encode("cp1252")
        self.assertIn("No pricing overrides", en)

    def test_render_markdown_sanitizes_cells(self) -> None:
        model = "ev`il|mo\u2028del\u2029"
        note = "a|b `c`\u2028d\u2029e\x1b f\x85g <img src=x> \u202ertl \u4e2d"
        payload = {
            "overrides": {
                model: {"input": 1, "output": 2},
                "ok": {"input": 1, "output": 2, "note": note.replace("\x1b", "")},
            }
        }
        # note with raw control chars is rejected by the import validator itself
        with self.assertRaises(ValueError):
            pricing_overrides.render_overrides_markdown(
                {"m": {"input": 1, "output": 2, "note": "x\ny"}}
            )
        for lang in ("en", "zh"):
            with self.subTest(lang=lang):
                md = pricing_overrides.render_overrides_markdown(payload, lang=lang, title="t|\u2028`x`")
                for ch in ("\u2028", "\u2029", "\x85", "\x1b", "\u202e", "`c`", "<img"):
                    self.assertNotIn(ch, md)
                self.assertEqual(len(md.splitlines()), len(md.split("\n")) - 1)
                for ln in md.splitlines():
                    if ln.startswith("| ") and "---" not in ln:
                        # exactly 7 cells: 8 pipes once escaped pipes are removed
                        self.assertEqual(ln.replace("\\|", "").count("|"), 8, ln)
                self.assertEqual(md.splitlines()[0].count("|"), 0)
                if lang == "en":
                    md.encode("ascii")
                    md.encode("cp1252")
                    self.assertIn("{U+4E2D}", md)
                else:
                    self.assertIn("中", md)

    def test_render_markdown_validation_errors(self) -> None:
        good = {"m": {"input": 1, "output": 2}}
        for bad_lang in ("fr", "EN", None, 1):
            with self.subTest(lang=bad_lang):
                with self.assertRaises(ValueError):
                    pricing_overrides.render_overrides_markdown(good, lang=bad_lang)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            pricing_overrides.render_overrides_markdown(good, title=5)  # type: ignore[arg-type]
        for bad in (None, [], "x", {"m": {"input": float("nan"), "output": 1}}):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    pricing_overrides.render_overrides_markdown(bad)

    def test_render_markdown_accepts_compose_output(self) -> None:
        out = pricing_overrides.compose_overrides_payloads(
            pricing_overrides.preset_pack_payload("local-vllm"), self._a()
        )
        md = pricing_overrides.render_overrides_markdown(out)
        self.assertIn("`Qwen/Qwen2.5-Coder-32B-Instruct`", md)
        self.assertIn("`m1`", md)
        md.encode("cp1252")


class PricingOverridesLazyTempfileTests(unittest.TestCase):
    def test_no_top_level_tempfile_import_in_ast(self) -> None:
        import ast

        source_path = SRC / "tokens_cli" / "pricing_overrides.py"
        tree = ast.parse(source_path.read_text(encoding="utf-8"), filename=str(source_path))
        for node in tree.body:
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertNotEqual(alias.name, "tempfile")
            elif isinstance(node, ast.ImportFrom):
                self.assertNotEqual(node.module, "tempfile")

    def test_cold_import_does_not_load_tempfile_shutil_or_random(self) -> None:
        with tempfile.TemporaryDirectory(prefix="tokens-ov-cold-") as tmp:
            env = {
                "HOME": tmp,
                "XDG_CACHE_HOME": tmp,
                "PATH": os.environ.get("PATH", ""),
                "PYTHONPATH": str(SRC),
                "PYTHONIOENCODING": "utf-8",
            }
            for win_key in ("USERPROFILE", "SystemRoot", "PATHEXT"):
                if win_key in os.environ:
                    env[win_key] = os.environ[win_key]
            script = (
                "import json, sys\n"
                "import tokens_cli.config\n"
                "before = set(sys.modules)\n"
                "import tokens_cli.pricing_overrides\n"
                "delta = sorted(set(sys.modules) - before)\n"
                "forbidden = [m for m in ('tempfile', 'shutil', 'random') if m in delta]\n"
                "print(json.dumps({'forbidden': forbidden, 'has_cached': 'tempfile' in tokens_cli.pricing_overrides.__dict__}))\n"
            )
            res = subprocess.run(
                [sys.executable, "-c", script],
                cwd=tmp,
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            info = json.loads(res.stdout)
            self.assertEqual(info["forbidden"], [])
            self.assertFalse(info["has_cached"])

    def test_pep562_cache_and_mock_patch_transparency(self) -> None:
        tf_first = pricing_overrides.tempfile
        tf_second = pricing_overrides.tempfile
        self.assertIs(tf_first, tf_second)
        self.assertIs(tf_first, tempfile)
        self.assertIs(pricing_overrides.__dict__.get("tempfile"), tempfile)
        with self.assertRaises(AttributeError):
            _ = pricing_overrides.no_such_lazy_attr  # type: ignore[attr-defined]

        with tempfile.TemporaryDirectory(prefix="tokens-ov-patch-") as tmp:
            with mock.patch("tokens_cli.pricing_overrides.tempfile.mkstemp", wraps=tempfile.mkstemp) as m_mkstemp:
                pricing_overrides.set_override("lazy-test", input_rate="1", output_rate="2", cache_dir=tmp)
            self.assertEqual(m_mkstemp.call_count, 1)

            calls: list[str] = []
            orig_mkstemp = tempfile.mkstemp

            class _FakeTempfile:
                @staticmethod
                def mkstemp(*args, **kwargs):
                    calls.append("called")
                    return orig_mkstemp(*args, **kwargs)

            with mock.patch("tokens_cli.pricing_overrides.tempfile", _FakeTempfile):
                pricing_overrides.set_override("lazy-test-2", input_rate="3", output_rate="4", cache_dir=tmp)
            self.assertEqual(calls, ["called"])


class PricingOverridesLintTests(unittest.TestCase):
    def _assert_contract(self, result: dict) -> str:
        self.assertEqual(set(result.keys()), {"ok", "error_count", "warning_count", "issues"})
        self.assertIsInstance(result["ok"], bool)
        self.assertIsInstance(result["error_count"], int)
        self.assertIsInstance(result["warning_count"], int)
        self.assertIsInstance(result["issues"], list)
        errs = sum(1 for item in result["issues"] if item["severity"] == "error")
        warns = sum(1 for item in result["issues"] if item["severity"] == "warning")
        self.assertEqual(result["error_count"], errs)
        self.assertEqual(result["warning_count"], warns)
        self.assertEqual(result["ok"], errs == 0)
        for item in result["issues"]:
            self.assertEqual(set(item.keys()), {"severity", "code", "model", "en", "zh"})
            self.assertIn(item["severity"], ("error", "warning"))
            self.assertIsInstance(item["code"], str)
            self.assertTrue(item["code"])
            self.assertTrue(item["model"] is None or isinstance(item["model"], str))
            self.assertIsInstance(item["en"], str)
            self.assertTrue(item["en"].strip())
            self.assertIsInstance(item["zh"], str)
            self.assertTrue(item["zh"].strip())
            for text in (item["en"], item["zh"], item["model"] or ""):
                for ch in text:
                    self.assertGreaterEqual(ord(ch), 32, repr(text))
                    self.assertNotIn(ch, ("\x7f", "\u2028", "\u2029"))
        return json.dumps(result, allow_nan=False, ensure_ascii=False)

    def test_healthy_payloads_and_all_free_presets_have_zero_issues(self) -> None:
        samples = [
            {"schema_version": 1, "models": {"claude-sonnet": {"input": 3.0, "output": 15.0, "cache_read": 0.3}}},
            {"schema": 1, "updated_at": "2026-12-20T00:00:00Z", "overrides": {"local-llm": {"free": True}}},
            {"overrides": {"zero-paid": {"input": 0.0, "output": 0.0, "cache_read": 0.0, "cache_write": 0.0, "free": False}}},
            {"models": {"tuple-model": [3.0, 15.0, 0.3, 3.75, None]}},
            {"models": {"boundary-ok": {"input": 0.001, "output": 500.0, "cache_read": 0.001}}},
            {"models": {"zero-in-nonzero-cr": {"input": 0.0, "output": 1.0, "cache_read": 0.5}}},
            {},
            {"openai/model-x": {"input": 1.0, "output": 2.0}, "anthropic/model-x": {"input": 1.5, "output": 3.0}},
        ]
        for pack in pricing_overrides.list_preset_packs():
            samples.append(pricing_overrides.preset_pack_payload(pack["name"]))
        samples.append(
            pricing_overrides.compose_overrides_payloads(
                {"models": {"a": {"input": 1, "output": 2}}},
                {"models": {"a": {"input": 2, "output": 4}}},
            )
        )
        for sample in samples:
            with self.subTest(sample=sample):
                snap = copy.deepcopy(sample)
                res = pricing_overrides.lint_overrides_payload(sample)
                self._assert_contract(res)
                self.assertTrue(res["ok"])
                self.assertEqual(res["error_count"], 0)
                self.assertEqual(res["warning_count"], 0)
                self.assertEqual(res["issues"], [])
                self.assertEqual(sample, snap)

    def test_error_categories(self) -> None:
        cases = [
            (None, "invalid_payload"),
            ([], "invalid_payload"),
            ("not-a-dict", "invalid_payload"),
            (123, "invalid_payload"),
            ({"schema_version": 1}, "missing_models"),
            ({"schema_version": 1, "models": []}, "invalid_models"),
            ({"schema": 1, "overrides": "bad"}, "invalid_models"),
            ({"overrides": {}, "models": {}}, "ambiguous_payload"),
            ({"schema_version": 2, "models": {}}, "invalid_schema_version"),
            ({"schema_version": True, "models": {}}, "invalid_schema_version"),
            ({"schema": 1, "schema_version": 2, "overrides": {}}, "invalid_schema_version"),
            ({"models": {"   ": {"input": 1, "output": 2}}}, "invalid_model_id"),
            ({"models": {"bad\x00id": {"input": 1, "output": 2}}}, "invalid_model_id"),
            ({"models": {"x" * 161: {"input": 1, "output": 2}}}, "invalid_model_id"),
            ({"models": {42: {"input": 1, "output": 2}}}, "invalid_model_id"),
            ({"models": {"m": {"input": -1, "output": 2}}}, "invalid_rate"),
            ({"models": {"m": {"input": float("nan"), "output": 2}}}, "invalid_rate"),
            ({"models": {"m": {"input": float("inf"), "output": 2}}}, "invalid_rate"),
            ({"models": {"m": {"input": float("-inf"), "output": 2}}}, "invalid_rate"),
            ({"models": {"m": {"input": "NaN", "output": 2}}}, "invalid_rate"),
            ({"models": {"m": {"input": True, "output": 2}}}, "invalid_rate"),
            ({"models": {"m": {"input": "abc", "output": 2}}}, "invalid_rate"),
            ({"models": {"m": {"input": 1}}}, "invalid_rate"),
            ({"models": {"m": {"input": 1, "output": 2, "free": "yes"}}}, "invalid_free_flag"),
            ({"models": {"m": {"input": 1, "output": 0, "free": True}}}, "free_rate_conflict"),
            ({"models": {"m": [1, 2, 3]}}, "invalid_rate_structure"),
            ({"models": {"m": [1, 2, 3, 4, 5, 6]}}, "invalid_rate_structure"),
            ({"models": {"m": "scalar"}}, "invalid_rate_structure"),
            ({"models": {"m": [1, -2, None, None, None]}}, "invalid_rate"),
        ]
        for payload, expected_code in cases:
            with self.subTest(payload=repr(payload), expected=expected_code):
                res = pricing_overrides.lint_overrides_payload(payload)
                self._assert_contract(res)
                self.assertFalse(res["ok"])
                codes = [item["code"] for item in res["issues"] if item["severity"] == "error"]
                self.assertIn(expected_code, codes)

    def test_warning_categories(self) -> None:
        payload = {
            "schema_version": 1,
            "model": {"typo": True},
            "models": {
                "tiny-scale": {"input": 0.000003, "output": 0.000015},
                "huge-scale": {"input": 600.0, "output": 1000.0},
                "swapped-cache": {"input": 2.0, "output": 10.0, "cache_read": 5.0},
                "Claude-Sonnet-4": {"input": 3.0, "output": 15.0},
                "claude-sonnet-4": {"input": 3.0, "output": 15.0},
                "anthropic/claude-sonnet-4": {"input": 3.0, "output": 15.0},
                "  My-Model  ": {"input": 1.0, "output": 2.0},
                "my-model": {"input": 1.0, "output": 2.0},
            },
        }
        res = pricing_overrides.lint_overrides_payload(payload)
        self._assert_contract(res)
        self.assertTrue(res["ok"])
        self.assertEqual(res["error_count"], 0)
        codes = [item["code"] for item in res["issues"]]
        self.assertIn("unknown_top_level_key", codes)
        self.assertIn("unit_scale_suspect_low", codes)
        self.assertIn("unit_scale_suspect_high", codes)
        self.assertIn("cache_read_exceeds_input", codes)
        self.assertEqual(codes.count("normalized_key_collision"), 2)

        # Deterministic sorting regardless of insertion order.
        reversed_models = dict(reversed(list(payload["models"].items())))
        res_rev = pricing_overrides.lint_overrides_payload(
            {"schema_version": 1, "model": {"typo": True}, "models": reversed_models}
        )
        self.assertEqual(res, res_rev)

        # Errors sort before warnings.
        mixed = {
            "schema_version": 1,
            "extra": 1,
            "models": {"a": {"input": -1, "output": 2}, "b": {"input": 0.0001, "output": 1}},
        }
        res_mixed = pricing_overrides.lint_overrides_payload(mixed)
        self._assert_contract(res_mixed)
        severities = [item["severity"] for item in res_mixed["issues"]]
        self.assertEqual(severities, sorted(severities, key=lambda s: 0 if s == "error" else 1))

    def test_sanitizes_paths_control_chars_surrogates_and_bad_str(self) -> None:
        class _Boom:
            def __str__(self) -> str:
                raise RuntimeError("boom")

        secret_unix = "/Users/alice/private/overrides.json"
        secret_win = "C:\\Users\\alice\\private.json"
        payload = {
            "schema_version": 1,
            secret_unix: 1,
            secret_win: 2,
            "bad\x1b[31m\n\u2028key": 3,
            "models": {
                secret_unix: {"input": -1, "output": 2},
                "ctrl\x00\u2028\ud800model": {"input": float("nan"), "output": 2},
                "boom-model": {"input": _Boom(), "output": 2},
            },
        }
        res = pricing_overrides.lint_overrides_payload(payload)
        serialized = self._assert_contract(res)
        for forbidden in ("/Users/alice", "C:\\Users\\alice", "private", "\x1b", "\u2028", "\x00"):
            self.assertNotIn(forbidden, serialized)
        self.assertIn("<redacted>", serialized)

        # R153 P2-3 & P3: embedded host paths and CSI/OSC escape params must also be stripped/redacted.
        embedded = {
            "schema_version": 1,
            "models": {
                "foo /Users/alice/secret/model": {"input": -1, "output": 2},
                "bar C:\\Users\\bob\\secret": {"input": -2, "output": 2},
                "ansi\x1b[31mRED\x1b]0;TITLE\x07model": {"input": -3, "output": 2},
            },
        }
        res_emb = pricing_overrides.lint_overrides_payload(embedded)
        ser_emb = self._assert_contract(res_emb)
        for forbidden in ("alice", "bob", "secret", "[31m", "]0;", "TITLE", "\x1b", "\x07"):
            self.assertNotIn(forbidden, ser_emb)
        self.assertIn("<redacted>", ser_emb)


class PricingOverridesLintMarkdownTests(unittest.TestCase):
    @staticmethod
    def _assert_table_cols(md: str, expected_cols: int) -> None:
        table_lines = [ln for ln in md.splitlines() if ln.startswith("| ")]
        assert table_lines, f"expected table rows in:\n{md}"
        for ln in table_lines:
            unescaped = ln.replace("\\\\", "").replace("\\|", "")
            assert unescaped.count("|") == expected_cols + 1, (
                f"expected {expected_cols} cols ({expected_cols + 1} pipes), got "
                f"{unescaped.count('|')} in: {ln!r}"
            )

    def test_lint_markdown_pass_warn_fail_en_zh(self) -> None:
        pass_res = pricing_overrides.lint_overrides_payload(
            {"schema_version": 1, "models": {"openai/gpt-5": {"input": 1.25, "output": 10.0}}}
        )
        pass_res_with_count = {**pass_res, "checked_models": 1}
        snap = copy.deepcopy(pass_res_with_count)
        en_pass = pricing_overrides.render_lint_markdown(pass_res_with_count, lang="en")
        self.assertEqual(pass_res_with_count, snap)
        self.assertIn("[PASS]", en_pass)
        self.assertIn("Checked models: 1", en_pass)
        self.assertIn("Errors: 0", en_pass)
        self.assertIn("Warnings: 0", en_pass)
        self.assertNotIn("| Severity |", en_pass)
        self.assertNotIn("\u2013", en_pass)
        self.assertNotIn("\u2014", en_pass)
        en_pass.encode("ascii")
        en_pass.encode("cp1252")

        zh_pass = pricing_overrides.render_lint_markdown(pass_res_with_count, lang="zh")
        self.assertIn("[通过]", zh_pass)
        self.assertIn("已检查模型：1", zh_pass)
        self.assertNotIn("| 级别 |", zh_pass)

        # Without checked_models (raw lint_overrides_payload output) degrades cleanly.
        raw_pass_md = pricing_overrides.render_lint_markdown(pass_res, lang="en")
        self.assertIn("[PASS]", raw_pass_md)
        self.assertIn("Checked models: -", raw_pass_md)
        raw_pass_md.encode("cp1252")

        warn_res = pricing_overrides.lint_overrides_payload(
            {"models": {"tiny": {"input": 0.0001, "output": 1.0}}}
        )
        en_warn = pricing_overrides.render_lint_markdown(warn_res, lang="en")
        self.assertIn("[WARN]", en_warn)
        self.assertIn("| Severity | Code | Model | Message |", en_warn)
        self.assertIn("unit_scale_suspect_low", en_warn)
        self._assert_table_cols(en_warn, 4)
        en_warn.encode("cp1252")

        zh_warn = pricing_overrides.render_lint_markdown(warn_res, lang="zh")
        self.assertIn("[警告]", zh_warn)
        self.assertIn("| 级别 | 错误码 | 模型 | 说明 |", zh_warn)
        self._assert_table_cols(zh_warn, 4)

        fail_res = pricing_overrides.lint_overrides_payload(
            {
                "models": {
                    "bad": {"input": -1.0, "output": 2.0},
                    "swapped": {"input": 2.0, "output": 10.0, "cache_read": 5.0},
                }
            }
        )
        en_fail = pricing_overrides.render_lint_markdown(fail_res, lang="en")
        self.assertIn("[FAIL]", en_fail)
        self.assertIn("invalid_rate", en_fail)
        self.assertIn("cache_read_exceeds_input", en_fail)
        self._assert_table_cols(en_fail, 4)
        en_fail.encode("cp1252")

        zh_fail = pricing_overrides.render_lint_markdown(fail_res, lang="zh")
        self.assertIn("[失败]", zh_fail)
        self._assert_table_cols(zh_fail, 4)

    def test_lint_markdown_degrades_malformed_and_polluted_counts(self) -> None:
        for bad in (None, [], "bad", 42, True):
            for lang in ("en", "zh"):
                with self.subTest(bad=bad, lang=lang):
                    md = pricing_overrides.render_lint_markdown(bad, lang=lang)
                    self.assertIn("[FAIL]" if lang == "en" else "[失败]", md)
                    if lang == "en":
                        md.encode("ascii")
                        md.encode("cp1252")

        polluted = {
            "ok": True,
            "checked_models": True,
            "error_count": float("nan"),
            "warning_count": float("inf"),
            "issues": [],
        }
        md_pol = pricing_overrides.render_lint_markdown(polluted, lang="en")
        self.assertIn("[PASS]", md_pol)
        self.assertIn("Checked models: -; Errors: 0; Warnings: 0", md_pol)
        for bad_tok in ("nan", "inf", "True"):
            self.assertNotIn(bad_tok, md_pol)
        md_pol.encode("cp1252")

        neg_str = {
            "ok": False,
            "checked_models": -3,
            "error_count": "99",
            "warning_count": -1,
            "issues": [],
        }
        md_neg = pricing_overrides.render_lint_markdown(neg_str, lang="en")
        self.assertIn("[FAIL]", md_neg)
        self.assertIn("Checked models: -; Errors: 0; Warnings: 0", md_neg)
        self.assertNotIn("99", md_neg)
        self.assertNotIn("-3", md_neg)

        warn_empty = {"ok": True, "warning_count": 2, "issues": []}
        md_we = pricing_overrides.render_lint_markdown(warn_empty, lang="en")
        self.assertIn("[WARN]", md_we)
        self.assertNotIn("| Severity |", md_we)

        bad_issue_item = {"ok": True, "issues": ["not-a-dict", {"severity": "other", "code": "c1"}]}
        md_bi = pricing_overrides.render_lint_markdown(bad_issue_item, lang="en")
        self.assertIn("[FAIL]", md_bi)
        self.assertIn("invalid_issue", md_bi)
        self._assert_table_cols(md_bi, 4)

        for bad_lang in ("fr", "EN", None, 1):
            with self.subTest(bad_lang=bad_lang):
                with self.assertRaises(ValueError):
                    pricing_overrides.render_lint_markdown(polluted, lang=bad_lang)  # type: ignore[arg-type]

    def test_cold_import_guard_zero_heavy_stdlib(self) -> None:
        with tempfile.TemporaryDirectory(prefix="tokens-ov-lint-cold-") as tmp:
            env = {
                "HOME": tmp,
                "XDG_CACHE_HOME": tmp,
                "PATH": os.environ.get("PATH", ""),
                "PYTHONPATH": str(SRC),
                "PYTHONIOENCODING": "utf-8",
            }
            for win_key in ("USERPROFILE", "SystemRoot", "PATHEXT"):
                if win_key in os.environ:
                    env[win_key] = os.environ[win_key]
            script = (
                "import json, sys\n"
                "import tokens_cli.config\n"
                "before = set(sys.modules)\n"
                "import tokens_cli.pricing_overrides\n"
                "delta = sorted(set(sys.modules) - before)\n"
                "forbidden = [m for m in ('tempfile', 'shutil', 'subprocess', 'urllib', 'random', 'hashlib') if m in delta]\n"
                "print(json.dumps({'forbidden': forbidden}))\n"
            )
            res = subprocess.run(
                [sys.executable, "-c", script],
                cwd=tmp,
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            info = json.loads(res.stdout)
            self.assertEqual(info["forbidden"], [])


class PricingOverridesDiscountTiersTests(unittest.TestCase):
    def test_suggest_discount_tiers_exact_decimal_and_schema(self) -> None:
        import math

        payload = {
            "schema_version": 1,
            "overrides": {
                "openai/gpt-5": {
                    "input": 1.25,
                    "output": 10.0,
                    "cache_read": 0.125,
                    "cache_write": None,
                    "reasoning": 15.0,
                },
                "local/free-model": {"free": True},
            },
        }
        snap = copy.deepcopy(payload)
        matrix = pricing_overrides.suggest_discount_tiers(
            payload,
            tiers=[50, 10, Decimal("12.5"), 10.0, Decimal("10.00"), 20],
        )
        self.assertEqual(payload, snap)
        self.assertEqual(matrix["schema"], "tokens.pricing_discount_tiers.v1")
        self.assertEqual(matrix["tiers_pct"], [0, 10, 12.5, 20, 50])
        self.assertEqual(matrix["model_count"], 2)
        self.assertEqual(list(matrix["models"].keys()), ["local/free-model", "openai/gpt-5"])

        gpt_tiers = matrix["models"]["openai/gpt-5"]["tiers"]
        self.assertEqual(gpt_tiers[0]["discount_pct"], 0)
        self.assertEqual(gpt_tiers[0]["factor"], 1.0)
        self.assertEqual(
            gpt_tiers[0]["rates"],
            {"input": 1.25, "output": 10.0, "cache_read": 0.125, "cache_write": None, "reasoning": 15.0},
        )
        # 12.5% off => factor = 0.875
        self.assertEqual(gpt_tiers[2]["discount_pct"], 12.5)
        self.assertEqual(gpt_tiers[2]["factor"], 0.875)
        self.assertEqual(gpt_tiers[2]["rates"]["input"], 1.09375)
        self.assertEqual(gpt_tiers[2]["rates"]["output"], 8.75)
        self.assertEqual(gpt_tiers[2]["rates"]["cache_read"], 0.109375)
        self.assertIsNone(gpt_tiers[2]["rates"]["cache_write"])
        self.assertEqual(gpt_tiers[2]["rates"]["reasoning"], 13.125)
        # 50% off
        self.assertEqual(gpt_tiers[4]["rates"]["input"], 0.625)
        self.assertEqual(gpt_tiers[4]["rates"]["reasoning"], 7.5)

        # Free model keeps 0.0 with positive sign (no -0.0).
        for te in matrix["models"]["local/free-model"]["tiers"]:
            for val in te["rates"].values():
                if val is not None:
                    self.assertEqual(val, 0.0)
                    self.assertGreater(math.copysign(1.0, val), 0.0)

        # Strictly JSON serializable with allow_nan=False.
        encoded = json.dumps(matrix, allow_nan=False)
        self.assertEqual(json.loads(encoded), matrix)

        # include_baseline=False omits 0% when not specified.
        no_base = pricing_overrides.suggest_discount_tiers(
            payload, tiers=(20, 40), include_baseline=False
        )
        self.assertEqual(no_base["tiers_pct"], [20, 40])

        # preset_pack_payload integration.
        preset = pricing_overrides.preset_pack_payload("local-ollama")
        preset_matrix = pricing_overrides.suggest_discount_tiers(preset)
        self.assertEqual(preset_matrix["tiers_pct"], [0, 10, 20, 30, 50])
        self.assertEqual(preset_matrix["model_count"], len(preset["overrides"]))

    def test_suggest_discount_tiers_validation_errors(self) -> None:
        good = {"m": {"input": 1.0, "output": 2.0}}
        bad_tiers_cases = (
            None,
            "10",
            b"10",
            123,
            {"10": 1},
            [True],
            [False],
            [float("nan")],
            [float("inf")],
            [float("-inf")],
            [Decimal("NaN")],
            [Decimal("Inf")],
            [-1],
            [-0.001],
            [100],
            [100.5],
            ["10"],
            [None],
        )
        for bad in bad_tiers_cases:
            with self.subTest(tiers=repr(bad)):
                with self.assertRaises(ValueError):
                    pricing_overrides.suggest_discount_tiers(good, tiers=bad)  # type: ignore[arg-type]

        with self.assertRaises(ValueError):
            pricing_overrides.suggest_discount_tiers(good, tiers=(), include_baseline=False)
        with self.assertRaises(ValueError):
            pricing_overrides.suggest_discount_tiers(good, include_baseline="yes")  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            pricing_overrides.suggest_discount_tiers({"m": {"input": -1, "output": 2}})

    def test_render_discount_tiers_markdown_en_zh_and_degradation(self) -> None:
        payload = {
            "overrides": {
                "anthropic/claude-sonnet-4-6": {
                    "input": 3.0,
                    "output": 15.0,
                    "cache_read": 0.3,
                    "reasoning": 12.0,
                }
            }
        }
        matrix = pricing_overrides.suggest_discount_tiers(payload, tiers=(10, 25, 50))
        snap = copy.deepcopy(matrix)

        en_md = pricing_overrides.render_discount_tiers_markdown(matrix, lang="en")
        self.assertEqual(matrix, snap)
        self.assertIn("### Pricing Discount Tiers", en_md)
        self.assertIn("USD / 1M tokens", en_md)
        self.assertIn("0% (Base)", en_md)
        self.assertIn("-10%", en_md)
        self.assertIn("-25%", en_md)
        self.assertIn("-50%", en_md)
        self.assertIn("`anthropic/claude-sonnet-4-6`", en_md)
        self.assertIn("$2.7", en_md)
        self.assertIn("$1.5", en_md)
        self.assertNotIn("\u2013", en_md)
        self.assertNotIn("\u2014", en_md)
        en_md.encode("ascii")
        en_md.encode("cp1252")
        PricingOverridesLintMarkdownTests._assert_table_cols(en_md, 6)

        zh_md = pricing_overrides.render_discount_tiers_markdown(matrix, lang="zh")
        self.assertIn("### 定价折扣阶梯", zh_md)
        self.assertIn("0% (基线)", zh_md)
        self.assertIn("输入", zh_md)
        self.assertIn("推理", zh_md)
        PricingOverridesLintMarkdownTests._assert_table_cols(zh_md, 6)

        for bad in (None, [], "bad", {}):
            for lang in ("en", "zh"):
                md = pricing_overrides.render_discount_tiers_markdown(bad, lang=lang)
                self.assertIn("Pricing Discount Tiers" if lang == "en" else "定价折扣阶梯", md)
                if lang == "en":
                    md.encode("cp1252")

        empty_md = pricing_overrides.render_discount_tiers_markdown(
            {"schema": "tokens.pricing_discount_tiers.v1", "tiers_pct": [0, 10], "models": {}}
        )
        self.assertIn("No models to display", empty_md)
        empty_md.encode("cp1252")

        bad_tier_vals = {
            "tiers_pct": [0, True, float("nan"), float("inf"), "10%"],
            "models": {
                "m": {
                    "tiers": [
                        {"discount_pct": 0, "rates": {"input": 1.0}},
                        {"discount_pct": True, "rates": {"input": float("nan")}},
                        {"discount_pct": 0, "rates": {"input": True}},
                        {"discount_pct": 0, "rates": {"input": "bad"}},
                        {"discount_pct": 0, "rates": {"input": 0.9}},
                    ]
                }
            },
        }
        md_bv = pricing_overrides.render_discount_tiers_markdown(bad_tier_vals, lang="en")
        self.assertNotIn("nan", md_bv.lower())
        self.assertNotIn("inf", md_bv.lower())
        self.assertNotIn("True", md_bv)
        PricingOverridesLintMarkdownTests._assert_table_cols(md_bv, 7)


class PricingOverridesRedTeamMarkdownTests(unittest.TestCase):
    def _evil_sample(self) -> str:
        return (
            "ok \x1b[31mCSI\x1b[0m "
            "\x1b]0;OSC_TITLE\x07 "
            "\x1b]0;OSC_UNTERM "
            "\x1b(Bafter "
            "\x1bP1qDCS_SECRET\x1b\\ "
            "\x1b_APC_SECRET\x1b\\ "
            "\x1b^PM_SECRET\x1b\\ "
            "\x1bXSOS_SECRET\x1b\\ "
            "\x9b31mC1CSI\x9b0m "
            "\x9d0;C1OSC_TERM\x07 "
            "\x9d0;C1OSC_UNTERM "
            "\x90C1DCS\x9c \x98C1SOS\x9c \x9eC1PM\x9c \x9fC1APC\x9c "
            "\u202eBIDI\u2066ISO\u2069\u200b\ufeff\u061c "
            "a\x00b\x85c\u2028d\u2029e\nf\rg "
            "file:/Users/alice/secret.log "
            "file:///Users/bob/topsecret.log "
            "\\\\fileserver\\shared folder\\payroll.xlsx "
            "//server/share/my file.txt "
            "//server/onlyshare "
            "C:\\Users\\Alice v2.0\\My Docs\\secret.log "
            "/Users/John Doe/my file.txt "
            "/opt/My Big Secret Repo/secret.py "
            "~/dotsecret "
            "~alice/sshkeys "
            "https://example.com/a/b "
            "http://example.com/opt/foo "
            "openai/gpt-5 "
            "anthropic/claude-sonnet-4-6 "
            "vendor/model "
            "2026/12/27 "
            "tbl|brk \\| esc \\\\| dbl `backtick`"
        )

    def _assert_sanitized(self, md: str, *, lang: str) -> None:
        forbidden = (
            "OSC_TITLE", "OSC_UNTERM", "(Bafter", "DCS_SECRET", "APC_SECRET",
            "PM_SECRET", "SOS_SECRET", "C1OSC_TERM", "C1OSC_UNTERM",
            "C1DCS", "C1SOS", "C1PM", "C1APC",
            "\x1b", "\x9b", "\x9d", "\x90", "\x98", "\x9e", "\x9f", "\x9c",
            "\x00", "\x85", "\u2028", "\u2029", "\u202e", "\u2066", "\u2069",
            "\u200b", "\ufeff", "\u061c", "`backtick`",
            "fileserver", "shared folder", "payroll.xlsx",
            "onlyshare", "Alice v2.0", "My Docs", "John Doe",
            "My Big Secret Repo", "secret.py", "secret.log", "topsecret.log",
            "dotsecret", "sshkeys",
        )
        for token in forbidden:
            self.assertNotIn(token, md, f"leaked {token!r} in:\n{md}")

        preserved = (
            "https://example.com/a/b",
            "http://example.com/opt/foo",
            "openai/gpt-5",
            "anthropic/claude-sonnet-4-6",
            "vendor/model",
            "2026/12/27",
        )
        for token in preserved:
            self.assertIn(token, md, f"lost safe token {token!r} in:\n{md}")

        if lang == "en":
            md.encode("ascii")
            md.encode("cp1252")

    def test_red_team_lint_and_discount_tiers_markdown(self) -> None:
        evil = self._evil_sample()
        lint_payload = {
            "ok": False,
            "checked_models": 1,
            "error_count": 1,
            "warning_count": 0,
            "issues": [
                {
                    "severity": "error",
                    "code": "red|team\\|`c`",
                    "model": "C:\\Users\\Alice v2.0\\My Docs\\secret.log openai/gpt-5",
                    "en": evil,
                    "zh": evil,
                }
            ],
        }
        matrix = {
            "tiers_pct": [0, 10],
            "models": {
                evil: {
                    "tiers": [
                        {"discount_pct": 0, "rates": {"input": 1.0}},
                        {"discount_pct": 10, "rates": {"input": 0.9}},
                    ]
                }
            },
        }
        for lang in ("en", "zh"):
            with self.subTest(lang=lang):
                lint_md = pricing_overrides.render_lint_markdown(lint_payload, lang=lang)
                self._assert_sanitized(lint_md, lang=lang)
                PricingOverridesLintMarkdownTests._assert_table_cols(lint_md, 4)

                tier_md = pricing_overrides.render_discount_tiers_markdown(matrix, lang=lang)
                self._assert_sanitized(tier_md, lang=lang)
                PricingOverridesLintMarkdownTests._assert_table_cols(tier_md, 4)

    def test_redos_timing_20kb_and_50kb(self) -> None:
        import time

        adversarial_units = (
            "/a " * 6000,
            "C:\\" + "word " * 4000,
            "//" + "seg/" * 5000,
            "file:///" + "dir " * 5000,
            "\x1b[" + "1;" * 10000,
            "\x1b]0;" + "x" * 20000,
            "\\|" * 10000,
        )
        for idx, blob in enumerate(adversarial_units):
            for size in (20_000, 50_000):
                sample = (blob * (size // max(len(blob), 1) + 1))[:size]
                lint_payload = {
                    "ok": False,
                    "issues": [{"severity": "error", "code": "c", "model": "m", "en": sample, "zh": sample}],
                }
                matrix = {
                    "tiers_pct": [0, 10],
                    "models": {sample: {"tiers": [{"rates": {"input": 1.0}}, {"rates": {"input": 0.9}}]}},
                }
                with self.subTest(unit=idx, size=size):
                    t0 = time.perf_counter()
                    pricing_overrides.render_lint_markdown(lint_payload, lang="en")
                    dt_lint = time.perf_counter() - t0
                    self.assertLess(dt_lint, 0.5, f"lint md took {dt_lint:.4f}s for unit {idx} size {size}")

                    t1 = time.perf_counter()
                    pricing_overrides.render_discount_tiers_markdown(matrix, lang="en")
                    dt_tier = time.perf_counter() - t1
                    self.assertLess(dt_tier, 0.5, f"tier md took {dt_tier:.4f}s for unit {idx} size {size}")


class PricingOverridesDiffAndMergeTests(unittest.TestCase):
    @staticmethod
    def _assert_no_neg_zero(obj: object) -> None:
        if isinstance(obj, float):
            assert math.isfinite(obj), f"non-finite float: {obj!r}"
            if obj == 0.0:
                assert math.copysign(1.0, obj) > 0.0, f"negative zero leaked: {obj!r}"
        elif isinstance(obj, dict):
            for v in obj.values():
                PricingOverridesDiffAndMergeTests._assert_no_neg_zero(v)
        elif isinstance(obj, list):
            for v in obj:
                PricingOverridesDiffAndMergeTests._assert_no_neg_zero(v)

    @staticmethod
    def _assert_all_tables_constant_cols(md: str) -> None:
        current_cols: int | None = None
        for ln in md.splitlines():
            if ln.startswith("| "):
                unescaped = ln.replace("\\\\", "").replace("\\|", "")
                cols = unescaped.count("|") - 1
                if current_cols is None:
                    current_cols = cols
                    assert cols >= 1, f"bad table line: {ln!r}"
                else:
                    assert cols == current_cols, (
                        f"expected {current_cols} cols, got {cols} in: {ln!r}\n---\n{md}"
                    )
            else:
                current_cols = None

    def _assert_contract(self, res: dict) -> str:
        self.assertEqual(res["schema"], pricing_overrides.OVERRIDE_DIFF_SCHEMA)
        self.assertEqual(res["schema"], "tokens.pricing_overrides_diff.v1")
        self.assertIn(res["strategy"], ("keep_existing", "prefer_incoming"))
        self.assertIsInstance(res["changed"], bool)
        self.assertEqual(
            set(res.keys()),
            {
                "schema",
                "strategy",
                "changed",
                "summary",
                "added",
                "updated",
                "skipped_conflicts",
                "unchanged",
                "rejected",
                "merged",
            },
        )
        s = res["summary"]
        self.assertEqual(
            s["incoming_models"],
            s["added"] + s["updated"] + s["unchanged"] + s["skipped_conflicts"],
        )
        self.assertEqual(s["merged_models"], s["base_models"] + s["added"])
        self.assertEqual(s["added"], len(res["added"]))
        self.assertEqual(s["updated"], len(res["updated"]))
        self.assertEqual(s["unchanged"], len(res["unchanged"]))
        self.assertEqual(s["skipped_conflicts"], len(res["skipped_conflicts"]))
        self.assertEqual(s["rejected_base"], len(res["rejected"]["base"]))
        self.assertEqual(s["rejected_incoming"], len(res["rejected"]["incoming"]))
        self.assertEqual(res["changed"], bool(res["added"] or res["updated"]))
        self._assert_no_neg_zero(res)
        encoded = json.dumps(res, allow_nan=False)
        self.assertEqual(json.loads(encoded), res)
        lint = pricing_overrides.lint_overrides_payload(res["merged"])
        self.assertTrue(lint["ok"], f"merged payload failed lint: {lint}")
        self.assertEqual(lint["error_count"], 0)
        return encoded

    def test_keep_existing_and_prefer_incoming_exact_decimal_and_purity(self) -> None:
        base = {
            "schema_version": 1,
            "models": {
                "keep-only": {"input": 1.0, "output": 2.0},
                "same-model": {"input": 0.3, "output": 0.1, "cache_read": 0.05},
                "OpenAI/GPT-5": {"input": 0.1, "output": 10.0, "cache_read": None, "note": "old"},
                "meta-only": {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0, "free": False},
            },
        }
        incoming = {
            "overrides": {
                "same-model": {"input": "0.30", "output": "0.100", "cache_read": "0.05"},
                "openai/gpt-5": {"input": 0.3, "output": 10.0, "cache_read": 0.25, "note": "new"},
                "meta-only": {"free": True, "note": "local"},
                "zhipu/glm-5.4": {"input": 0.5, "output": 2.0, "reasoning": 1.25},
            }
        }
        base_snap = copy.deepcopy(base)
        inc_snap = copy.deepcopy(incoming)

        # Default strategy is keep_existing
        keep = pricing_overrides.diff_and_merge_overrides(base, incoming)
        self._assert_contract(keep)
        self.assertEqual(base, base_snap)
        self.assertEqual(incoming, inc_snap)
        self.assertEqual(keep["strategy"], "keep_existing")
        self.assertTrue(keep["changed"])
        self.assertEqual(keep["summary"]["base_models"], 4)
        self.assertEqual(keep["summary"]["incoming_models"], 4)
        self.assertEqual(keep["summary"]["merged_models"], 5)
        self.assertEqual([x["model"] for x in keep["added"]], ["zhipu/glm-5.4"])
        self.assertEqual(keep["updated"], [])
        self.assertEqual(keep["unchanged"], ["same-model"])
        self.assertEqual(
            [x["model"] for x in keep["skipped_conflicts"]],
            ["OpenAI/GPT-5", "meta-only"],
        )
        # Base entry preserved on conflict, no case duplicate in merged["models"]
        self.assertIn("OpenAI/GPT-5", keep["merged"]["models"])
        self.assertNotIn("openai/gpt-5", keep["merged"]["models"])
        self.assertEqual(keep["merged"]["models"]["OpenAI/GPT-5"]["input"], 0.1)
        self.assertEqual(keep["merged"]["models"]["OpenAI/GPT-5"]["note"], "old")

        # Mutating returned merged dict must not leak back into inputs
        keep["merged"]["models"]["keep-only"]["input"] = 999.0
        self.assertEqual(base["models"]["keep-only"]["input"], 1.0)

        # prefer_incoming strategy
        pref = pricing_overrides.diff_and_merge_overrides(
            base, incoming, strategy="prefer_incoming"
        )
        self._assert_contract(pref)
        self.assertEqual(base, base_snap)
        self.assertEqual(incoming, inc_snap)
        self.assertEqual(pref["strategy"], "prefer_incoming")
        self.assertEqual(pref["skipped_conflicts"], [])
        self.assertEqual(pref["unchanged"], ["same-model"])
        self.assertEqual([x["model"] for x in pref["added"]], ["zhipu/glm-5.4"])
        self.assertEqual([x["model"] for x in pref["updated"]], ["OpenAI/GPT-5", "meta-only"])

        upd_gpt = pref["updated"][0]
        # Exact Decimal: 0.3 - 0.1 == 0.2 (not 0.19999999999999998)
        self.assertEqual(upd_gpt["rate_deltas"]["input"], 0.2)
        self.assertIsNone(upd_gpt["rate_deltas"]["cache_read"])
        self.assertNotIn("output", upd_gpt["rate_deltas"])
        self.assertEqual(pref["merged"]["models"]["OpenAI/GPT-5"]["input"], 0.3)
        self.assertEqual(pref["merged"]["models"]["OpenAI/GPT-5"]["cache_read"], 0.25)

        upd_meta = pref["updated"][1]
        self.assertEqual(upd_meta["rate_deltas"], {})
        self.assertTrue(upd_meta["after"]["free"])
        self.assertEqual(upd_meta["after"]["note"], "local")

        # Deterministic regardless of dict insertion order
        rev_base = {"schema_version": 1, "models": dict(reversed(list(base["models"].items())))}
        rev_inc = {"overrides": dict(reversed(list(incoming["overrides"].items())))}
        self.assertEqual(
            pricing_overrides.diff_and_merge_overrides(rev_base, rev_inc, strategy="prefer_incoming"),
            pref,
        )

    def test_invalid_strategy_and_empty_none_payloads(self) -> None:
        for bad_strat in ("replace", "", None, 123, True):
            with self.subTest(strategy=bad_strat):
                with self.assertRaises(ValueError):
                    pricing_overrides.diff_and_merge_overrides({}, {}, strategy=bad_strat)  # type: ignore[arg-type]

        for empty_a in (None, {}, {"schema_version": 1, "models": {}}, {"schema": 1, "overrides": {}}):
            for empty_b in (None, {}):
                res = pricing_overrides.diff_and_merge_overrides(empty_a, empty_b)
                self._assert_contract(res)
                self.assertFalse(res["changed"])
                self.assertEqual(res["merged"]["models"], {})
                self.assertEqual(res["rejected"], {"base": [], "incoming": []})

    def test_rejects_malformed_payloads_and_invalid_entries_safely(self) -> None:
        for bad_payload, expected_reason in (
            (["not-a-dict"], "invalid_payload"),
            ("bad", "invalid_payload"),
            (42, "invalid_payload"),
            (True, "invalid_payload"),
            ({"schema_version": 99, "models": {}}, "invalid_schema_version"),
            ({"schema": True, "overrides": {}}, "invalid_schema_version"),
            ({"schema": 1, "schema_version": 2, "models": {}}, "invalid_schema_version"),
            ({"models": {}, "overrides": {}}, "ambiguous_payload"),
            ({"schema_version": 1}, "missing_models"),
            ({"models": []}, "invalid_models"),
            ({"overrides": "bad"}, "invalid_overrides"),
        ):
            with self.subTest(bad_payload=bad_payload):
                res = pricing_overrides.diff_and_merge_overrides(
                    bad_payload, {"good": {"input": 1, "output": 2}}
                )
                self._assert_contract(res)
                self.assertEqual(res["rejected"]["base"], [{"model": None, "reason": expected_reason}])
                self.assertEqual(list(res["merged"]["models"].keys()), ["good"])

        dirty_incoming = {
            "models": {
                "good": {"input": 1.5, "output": 3.0},
                "My-Dup": {"input": 2.0, "output": 4.0},
                "my-dup": {"input": 2.5, "output": 5.0},
                "neg-rate": {"input": -1, "output": 2},
                "nan-rate": {"input": float("nan"), "output": 2},
                "inf-rate": {"input": float("inf"), "output": 2},
                "bool-rate": {"input": True, "output": 2},
                "neg-zero": {"input": -0.0, "output": 2},
                "huge-10-400": {"input": 10**400, "output": 2},
                "huge-10-5000": {"input": 10**5000, "output": 2},
                "str-rate": {"input": "abc", "output": 2},
                "bad-free": {"free": True, "input": 1.0},
                "bad-free-reasoning": {"free": True, "reasoning": 0.5},
                "bad-free-flag": {"free": "yes", "input": 0, "output": 0},
                "miss-out": {"input": 1.0},
                "not-dict": [1, 2, 3],
                "bad-note": {"input": 1, "output": 2, "note": "x\nline"},
                "   ": {"input": 1, "output": 2},
                123: {"input": 1, "output": 2},
                "bad\x00ctrl": {"input": 1, "output": 2},
            }
        }
        res = pricing_overrides.diff_and_merge_overrides(
            {"base-bad": {"input": float("nan"), "output": 1}, "base-ok": {"input": 1, "output": 1}},
            dirty_incoming,
        )
        self._assert_contract(res)
        self.assertEqual(res["summary"]["rejected_base"], 1)
        self.assertEqual(res["rejected"]["base"], [{"model": "base-bad", "reason": "invalid_rate"}])
        # Lower-case canonical "my-dup" wins over "My-Dup"; "My-Dup" rejected as duplicate_model_id
        self.assertEqual(sorted(res["merged"]["models"].keys()), ["base-ok", "good", "my-dup"])
        self.assertEqual(res["merged"]["models"]["my-dup"]["input"], 2.5)
        reasons_by_model = {item["model"]: item["reason"] for item in res["rejected"]["incoming"]}
        self.assertEqual(reasons_by_model["My-Dup"], "duplicate_model_id")
        self.assertEqual(reasons_by_model["neg-rate"], "invalid_rate")
        self.assertEqual(reasons_by_model["nan-rate"], "invalid_rate")
        self.assertEqual(reasons_by_model["inf-rate"], "invalid_rate")
        self.assertEqual(reasons_by_model["bool-rate"], "invalid_rate")
        self.assertEqual(reasons_by_model["neg-zero"], "invalid_rate")
        self.assertEqual(reasons_by_model["huge-10-400"], "invalid_rate")
        self.assertEqual(reasons_by_model["huge-10-5000"], "invalid_rate")
        self.assertEqual(reasons_by_model["str-rate"], "invalid_rate")
        self.assertEqual(reasons_by_model["bad-free"], "free_rate_conflict")
        self.assertEqual(reasons_by_model["bad-free-reasoning"], "free_rate_conflict")
        self.assertEqual(reasons_by_model["bad-free-flag"], "invalid_free_flag")
        self.assertEqual(reasons_by_model["miss-out"], "need_input_output")
        self.assertEqual(reasons_by_model["not-dict"], "invalid_override_entry")
        self.assertEqual(reasons_by_model["bad-note"], "invalid_note")
        self.assertIn("invalid_model_id", reasons_by_model.values())

    def test_render_override_diff_markdown_bilingual_empty_truncation_and_degradation(self) -> None:
        # Empty / no changes renders NO empty tables
        empty_report = pricing_overrides.diff_and_merge_overrides(
            {"m": {"input": 1, "output": 2}},
            {"m": {"input": "1.0", "output": 2.0}},
        )
        en_empty = pricing_overrides.render_override_diff_markdown(empty_report, lang="en")
        zh_empty = pricing_overrides.render_override_diff_markdown(empty_report, lang="zh")
        self.assertIn("[NO CHANGES]", en_empty)
        self.assertIn("No changes to apply.", en_empty)
        self.assertEqual([ln for ln in en_empty.splitlines() if ln.startswith("| ")], [])
        self.assertNotIn("\u2013", en_empty)
        self.assertNotIn("\u2014", en_empty)
        self.assertNotIn("\u2192", en_empty)
        en_empty.encode("ascii")
        en_empty.encode("cp1252")

        self.assertIn("[无变更]", zh_empty)
        self.assertIn("无变更", zh_empty)
        self.assertEqual([ln for ln in zh_empty.splitlines() if ln.startswith("| ")], [])
        self.assertIn("→", zh_empty)

        # Rich diff with added + updated + rejected
        base = {
            "m-upd": {"input": 0.1, "output": 1.0, "note": "v1"},
            "m-conf": {"input": 2.0, "output": 4.0},
        }
        inc = {
            "m-upd": {"input": 0.3, "output": 1.0, "cache_read": 0.05, "note": "v2"},
            "m-add-1": {"input": 1.0, "output": 2.0},
            "m-add-2": {"input": 3.0, "output": 6.0, "free": False},
            "m-add-3": {"free": True, "note": "local"},
            "m-bad": {"input": -1, "output": 2},
        }
        rep_pref = pricing_overrides.diff_and_merge_overrides(base, inc, strategy="prefer_incoming")
        snap = copy.deepcopy(rep_pref)
        en_md = pricing_overrides.render_override_diff_markdown(rep_pref, lang="en", max_rows=2)
        zh_md = pricing_overrides.render_override_diff_markdown(rep_pref, lang="zh", max_rows=2)
        self.assertEqual(rep_pref, snap)
        self.assertIn("[CHANGED]", en_md)
        self.assertIn("-> ", en_md)
        self.assertIn("+$0.2", en_md)
        self.assertIn("_+1 more added._", en_md)
        self.assertIn("`m-bad`", en_md)
        self.assertNotIn("\u2013", en_md)
        self.assertNotIn("\u2014", en_md)
        self.assertNotIn("\u2192", en_md)
        en_md.encode("ascii")
        en_md.encode("cp1252")
        self._assert_all_tables_constant_cols(en_md)

        self.assertIn("[有变更]", zh_md)
        self.assertIn("→", zh_md)
        self.assertIn("_另有 1 项新增。_", zh_md)
        self._assert_all_tables_constant_cols(zh_md)

        # keep_existing conflicts rendered even when changed == False
        rep_conf = pricing_overrides.diff_and_merge_overrides(
            {"m": {"input": 1, "output": 2}},
            {"m": {"input": 9, "output": 9}},
            strategy="keep_existing",
        )
        en_conf = pricing_overrides.render_override_diff_markdown(rep_conf, lang="en")
        self.assertIn("[NO CHANGES]", en_conf)
        self.assertIn("#### Skipped Conflicts", en_conf)
        en_conf.encode("cp1252")
        self._assert_all_tables_constant_cols(en_conf)

        # max_rows=0 shows no data rows and reports +N more
        en_zero = pricing_overrides.render_override_diff_markdown(rep_pref, lang="en", max_rows=0)
        self.assertNotIn("| Model | Input |", en_zero)
        self.assertIn("_+3 more added._", en_zero)
        en_zero.encode("cp1252")

        # Invalid args
        for bad_lang in ("fr", "EN", None, 1):
            with self.assertRaises(ValueError):
                pricing_overrides.render_override_diff_markdown(rep_pref, lang=bad_lang)  # type: ignore[arg-type]
        for bad_max in (-1, True, False, "5", 1.5, None):
            with self.assertRaises(ValueError):
                pricing_overrides.render_override_diff_markdown(rep_pref, max_rows=bad_max)  # type: ignore[arg-type]

        # Malformed report inputs degrade gracefully
        for bad in (None, [], "bad", 42, True):
            for lang in ("en", "zh"):
                md = pricing_overrides.render_override_diff_markdown(bad, lang=lang)
                self.assertIn("[INVALID]" if lang == "en" else "[异常]", md)
                if lang == "en":
                    md.encode("ascii")
                    md.encode("cp1252")

        # Polluted summary, NaN, Inf, -0.0, 10**400, 10**5000, non-dict items
        polluted = {
            "schema": pricing_overrides.OVERRIDE_DIFF_SCHEMA,
            "strategy": "keep_existing",
            "changed": True,
            "summary": {
                "base_models": True,
                "merged_models": -5,
                "added": float("nan"),
                "updated": float("inf"),
                "unchanged": "99",
                "skipped_conflicts": 10**400,
                "rejected_base": -1,
                "rejected_incoming": None,
            },
            "added": [
                "not-a-dict",
                {
                    "model": "m-weird",
                    "after": {
                        "input": float("nan"),
                        "output": float("inf"),
                        "cache_read": -0.0,
                        "cache_write": 10**400,
                        "reasoning": 10**5000,
                    },
                },
            ],
            "updated": [
                "not-a-dict",
                {
                    "model": "m-upd-weird",
                    "before": {"input": -0.0, "output": 10**400},
                    "after": {"input": float("nan"), "output": 10**5000},
                    "rate_deltas": {"input": float("inf"), "output": -0.0},
                },
            ],
            "skipped_conflicts": ["not-a-dict"],
            "rejected": {"base": ["not-a-dict"], "incoming": [{"model": "x", "reason": "bad"}]},
        }
        for lang in ("en", "zh"):
            md_pol = pricing_overrides.render_override_diff_markdown(polluted, lang=lang)
            self.assertNotIn("nan", md_pol.lower())
            self.assertNotIn("inf", md_pol.lower())
            self.assertNotIn("-0.0", md_pol)
            self.assertNotIn("True", md_pol)
            self._assert_all_tables_constant_cols(md_pol)
            if lang == "en":
                md_pol.encode("ascii")
                md_pol.encode("cp1252")

    def test_red_team_override_diff_markdown_and_tricky_paths(self) -> None:
        rt = PricingOverridesRedTeamMarkdownTests()
        evil = (
            rt._evil_sample()
            + " "
            + r"C:\Program Files (x86)\My.App v2\Node.js Projects\secret.json "
            + "/opt/My.App v2/Node.js Projects/config.yaml "
            + "/Users/Alice (Work)/My.App v2/secret.log "
            + "file:///C:/Program Files (x86)/My.App v2/a.txt "
            + r"\\server\share\Program Files (x86)\My.App v2\secret.xlsx "
            + "~alice/Node.js Projects/secret.env "
            + "zhipu/glm-5.4 2026/12/29"
        )
        report = {
            "schema": pricing_overrides.OVERRIDE_DIFF_SCHEMA,
            "strategy": "keep_existing",
            "changed": True,
            "summary": {
                "base_models": 1,
                "incoming_models": 1,
                "merged_models": 2,
                "added": 1,
                "updated": 1,
                "unchanged": 0,
                "skipped_conflicts": 1,
                "rejected_base": 0,
                "rejected_incoming": 1,
            },
            "added": [{"model": evil, "after": {"input": 1.0, "output": 2.0, "note": evil}}],
            "updated": [
                {
                    "model": "openai/gpt-5",
                    "before": {"input": 1.0, "output": 2.0, "note": evil},
                    "after": {"input": 2.0, "output": 2.0, "note": "ok|pipe\\`tick`"},
                    "rate_deltas": {"input": 1.0},
                }
            ],
            "skipped_conflicts": [
                {
                    "model": "zhipu/glm-5.4",
                    "existing": {"input": 1.0, "output": 2.0, "note": evil},
                    "incoming": {"input": 3.0, "output": 4.0, "note": evil},
                }
            ],
            "rejected": {"base": [], "incoming": [{"model": evil, "reason": "red|team\\`r`"}]},
        }
        tricky_leaks = (
            "Program Files",
            "(x86)",
            "My.App",
            "Node.js Projects",
            "secret.json",
            "config.yaml",
            "Alice (Work)",
            "secret.xlsx",
            "secret.env",
        )
        for lang in ("en", "zh"):
            with self.subTest(lang=lang):
                md = pricing_overrides.render_override_diff_markdown(report, lang=lang)
                rt._assert_sanitized(md, lang=lang)
                for leak in tricky_leaks:
                    self.assertNotIn(leak, md, f"leaked {leak!r} in:\n{md}")
                for kept in ("zhipu/glm-5.4", "2026/12/29"):
                    self.assertIn(kept, md, f"lost safe token {kept!r} in:\n{md}")
                self._assert_all_tables_constant_cols(md)

                # Verify upgraded path redaction also protects lint & discount tiers renderers.
                lint_md = pricing_overrides.render_lint_markdown(
                    {"ok": False, "issues": [{"severity": "error", "code": "c", "model": "m", "en": evil, "zh": evil}]},
                    lang=lang,
                )
                for leak in tricky_leaks:
                    self.assertNotIn(leak, lint_md, f"lint leaked {leak!r}")
                tier_md = pricing_overrides.render_discount_tiers_markdown(
                    {"tiers_pct": [0, 10], "models": {evil: {"tiers": [{"rates": {"input": 1}}, {"rates": {"input": 0.9}}]}}},
                    lang=lang,
                )
                for leak in tricky_leaks:
                    self.assertNotIn(leak, tier_md, f"tiers leaked {leak!r}")

    def test_redos_50kb_override_diff_markdown(self) -> None:
        import time

        adversarial_units = (
            "/a " * 6000,
            "C:\\" + "word " * 4000,
            "//" + "seg/" * 5000,
            "file:///" + "dir " * 5000,
            "file:///" + "a/b " * 5000,
            "Program Files (x86) My.App v2 " * 1000,
            "\x1b[" + "1;" * 10000,
            "\x1b]0;" + "x" * 20000,
            "\\|" * 10000,
        )
        for idx, blob in enumerate(adversarial_units):
            sample = (blob * (50_000 // max(len(blob), 1) + 1))[:50_000]
            report = {
                "schema": pricing_overrides.OVERRIDE_DIFF_SCHEMA,
                "strategy": "prefer_incoming",
                "changed": True,
                "added": [{"model": sample, "after": {"input": 1.0, "output": 2.0, "note": sample}}],
                "updated": [],
                "skipped_conflicts": [],
                "rejected": {"base": [], "incoming": [{"model": sample, "reason": "bad"}]},
            }
            with self.subTest(unit=idx):
                t0 = time.perf_counter()
                pricing_overrides.render_override_diff_markdown(report, lang="en")
                dt = time.perf_counter() - t0
                self.assertLess(dt, 0.5, f"diff md took {dt:.4f}s for unit {idx}")

    def test_cold_import_guard_no_calendar(self) -> None:
        with tempfile.TemporaryDirectory(prefix="tokens-ov-dm-cold-") as tmp:
            env = {
                "HOME": tmp,
                "XDG_CACHE_HOME": tmp,
                "PATH": os.environ.get("PATH", ""),
                "PYTHONPATH": str(SRC),
                "PYTHONIOENCODING": "utf-8",
            }
            for win_key in ("USERPROFILE", "SystemRoot", "PATHEXT"):
                if win_key in os.environ:
                    env[win_key] = os.environ[win_key]
            script = (
                "import json, sys\n"
                "import tokens_cli.config\n"
                "before = set(sys.modules)\n"
                "import tokens_cli.pricing_overrides\n"
                "delta = sorted(set(sys.modules) - before)\n"
                "forbidden = [m for m in ('tempfile', 'shutil', 'subprocess', 'urllib', 'calendar') if m in delta]\n"
                "print(json.dumps({'forbidden': forbidden}))\n"
            )
            res = subprocess.run(
                [sys.executable, "-c", script],
                cwd=tmp,
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual(json.loads(res.stdout)["forbidden"], [])

    def test_r168_tail_paths_dates_vendors_and_eof_escapes(self) -> None:
        cases = [
            ("err C:\\Program Files (x86)", "err [path]"),
            ("err /Users/alice/foo bar baz.txt", "err [path]"),
            ("err /Users/alice/notes with spaces.md", "err [path]"),
            ("err /home/alice/file.txt 2026/12/29", "err [path] 2026/12/29"),
            ("err /opt/Node.js Projects/app.js 2026/12/29", "err [path] 2026/12/29"),
            ("err /Users/alice/app.json myvendor/model-x", "err [path] myvendor/model-x"),
            ("err /opt/Node.js Projects/app.js and zhipu/glm-5.4", "err [path] and zhipu/glm-5.4"),
            ("err (/Users/alice/My.App v1/secret.json)", "err ([path])"),
            ("ok\x1b[31", "ok"),
            ("ok\x1b[38;5;", "ok"),
            ("ok\x9b31", "ok"),
            ("ok\x1b(", "ok"),
        ]
        for raw, expected in cases:
            with self.subTest(raw=raw):
                self.assertEqual(expected, pricing_overrides._rt_strip_and_redact(raw, "en"))


class PricingOverrideDiffCliTests(unittest.TestCase):
    """Read-only CLI tests for `tokens pricing override diff <file>`."""

    def _run_cli(self, argv, *, env_overrides_file=None, cp1252=False):
        from tokens_cli import pricing_catalog

        if cp1252:
            raw_out = io.BytesIO()
            out = io.TextIOWrapper(raw_out, encoding="cp1252", errors="strict")
        else:
            out = io.StringIO()
        err = io.StringIO()
        env_patch = {}
        if env_overrides_file is not None:
            env_patch[pricing_overrides.ENV_OVERRIDES_FILE] = str(env_overrides_file)
        with mock.patch.dict(os.environ, env_patch, clear=False):
            rc = pricing_catalog.run_cli(argv, stream=out, err_stream=err)
        if cp1252:
            out.flush()
            text = raw_out.getvalue().decode("cp1252")
        else:
            text = out.getvalue()
        return rc, text, err.getvalue()

    def test_diff_is_purely_read_only_and_supports_strategies(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base_file = Path(tmp) / "base-overrides.json"
            incoming_file = Path(tmp) / "incoming.json"

            incoming_payload = {
                "schema_version": 1,
                "overrides": {
                    "model-a": {"input": 2.0, "output": 8.0, "note": "updated rate"},
                    "model-b": {"input": 1.0, "output": 4.0},
                    "model-free": {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0, "free": True},
                },
            }
            incoming_file.write_text(json.dumps(incoming_payload), encoding="utf-8")

            # 1. Base file does not exist -> must NEVER create it!
            rc, out, err = self._run_cli(
                ["pricing", "override", "diff", str(incoming_file), "--json"],
                env_overrides_file=base_file,
            )
            self.assertEqual(rc, 0, err)
            self.assertFalse(base_file.exists(), "diff must not create overrides file")
            data = json.loads(out)
            self.assertEqual(data["schema"], pricing_overrides.OVERRIDE_DIFF_SCHEMA)
            self.assertEqual(data["strategy"], "keep_existing")
            self.assertEqual(data["summary"]["added"], 3)

            # 2. Seed base file with conflicting model-a and unchanged model-b.
            base_payload = {
                "schema": 1,
                "updated_at": "2026-12-01T00:00:00Z",
                "overrides": {
                    "model-a": {"input": 1.5, "output": 6.0, "cache_read": None, "cache_write": None, "free": False, "updated_at": "2026-12-01T00:00:00Z"},
                    "model-b": {"input": 1.0, "output": 4.0, "cache_read": None, "cache_write": None, "free": False, "updated_at": "2026-12-01T00:00:00Z"},
                },
            }
            base_bytes = json.dumps(base_payload).encode("utf-8")
            base_file.write_bytes(base_bytes)

            # keep-existing (default)
            rc, out_keep, err = self._run_cli(
                ["pricing", "override", "diff", str(incoming_file), "--strategy", "keep-existing", "--json"],
                env_overrides_file=base_file,
            )
            self.assertEqual(rc, 0, err)
            keep_data = json.loads(out_keep)
            self.assertEqual(keep_data["strategy"], "keep_existing")
            self.assertEqual(keep_data["summary"]["added"], 1)
            self.assertEqual(keep_data["summary"]["updated"], 0)
            self.assertEqual(keep_data["summary"]["skipped_conflicts"], 1)
            self.assertEqual(keep_data["summary"]["unchanged"], 1)
            self.assertEqual(base_file.read_bytes(), base_bytes)

            # prefer-incoming
            rc, out_inc, err = self._run_cli(
                ["pricing", "override", "diff", str(incoming_file), "--strategy", "prefer-incoming", "--json"],
                env_overrides_file=base_file,
            )
            self.assertEqual(rc, 0, err)
            inc_data = json.loads(out_inc)
            self.assertEqual(inc_data["strategy"], "prefer_incoming")
            self.assertEqual(inc_data["summary"]["added"], 1)
            self.assertEqual(inc_data["summary"]["updated"], 1)
            self.assertEqual(inc_data["summary"]["skipped_conflicts"], 0)
            self.assertEqual(inc_data["summary"]["unchanged"], 1)
            self.assertEqual(base_file.read_bytes(), base_bytes)

            # Markdown EN/ZH + plain EN/ZH + strict cp1252
            for argv, needle in (
                (["pricing", "override", "diff", str(incoming_file), "--strategy", "prefer-incoming", "--markdown", "--lang", "en"], "### Pricing Overrides Diff [CHANGED]"),
                (["pricing", "override", "diff", str(incoming_file), "--strategy", "prefer-incoming", "--markdown", "--lang", "zh"], "### 定价覆盖合并预览 [有变更]"),
                (["pricing", "override", "diff", str(incoming_file), "--lang", "en"], "Pricing Overrides Diff [CHANGED]"),
                (["pricing", "override", "diff", str(incoming_file), "--lang", "zh"], "定价覆盖合并预览 [有变更]"),
            ):
                with self.subTest(argv=argv):
                    rc, text, err = self._run_cli(argv, env_overrides_file=base_file, cp1252=True)
                    self.assertEqual(rc, 0, err)
                    if "--lang" in argv and argv[argv.index("--lang") + 1] == "en":
                        self.assertIn(needle, text)
                    self.assertNotIn(str(incoming_file), text)
                    self.assertNotIn(str(base_file), text)
                    self.assertEqual(base_file.read_bytes(), base_bytes)

    def test_diff_json_markdown_conflict_and_file_security_errors(self) -> None:
        from tokens_cli import pricing_catalog

        with tempfile.TemporaryDirectory() as tmp:
            base_file = Path(tmp) / "base.json"
            valid_file = Path(tmp) / "valid.json"
            valid_file.write_text('{"m": {"input": 1, "output": 2}}', encoding="utf-8")

            # Mutual exclusion: --json + --markdown
            for lang, needle in (("en", "--json and --markdown"), ("zh", "--json 和 --markdown")):
                stderr = io.StringIO()
                with mock.patch("sys.stderr", stderr), self.assertRaises(SystemExit) as caught:
                    pricing_catalog.run_cli(
                        ["pricing", "override", "diff", str(valid_file), "--json", "--markdown", "--lang", lang],
                        stream=io.StringIO(),
                        err_stream=stderr,
                    )
                self.assertEqual(caught.exception.code, 2)
                self.assertIn(needle, stderr.getvalue())

            # Missing file
            missing = Path(tmp) / "does-not-exist.json"
            rc, out, err = self._run_cli(
                ["pricing", "override", "diff", str(missing), "--lang", "en"],
                env_overrides_file=base_file,
            )
            self.assertEqual(rc, 1)
            self.assertEqual(out, "")
            self.assertIn("not found", err)
            self.assertNotIn("Traceback", err)
            self.assertNotIn(str(missing), err)

            # Directory instead of regular file
            rc, out, err = self._run_cli(
                ["pricing", "override", "diff", tmp, "--lang", "zh"],
                env_overrides_file=base_file,
            )
            self.assertEqual(rc, 1)
            self.assertIn("普通文件", err)
            self.assertNotIn("Traceback", err)

            # Symlink rejected
            link_path = Path(tmp) / "link.json"
            try:
                os.symlink(valid_file, link_path)
            except (OSError, NotImplementedError):
                link_path = None
            if link_path is not None:
                rc, out, err = self._run_cli(
                    ["pricing", "override", "diff", str(link_path), "--lang", "en"],
                    env_overrides_file=base_file,
                )
                self.assertEqual(rc, 1)
                self.assertIn("symbolic link", err)
                self.assertNotIn("Traceback", err)

            # FIFO rejected without blocking
            if hasattr(os, "mkfifo"):
                fifo_path = Path(tmp) / "pipe.json"
                os.mkfifo(fifo_path)
                rc, out, err = self._run_cli(
                    ["pricing", "override", "diff", str(fifo_path), "--lang", "en"],
                    env_overrides_file=base_file,
                )
                self.assertEqual(rc, 1)
                self.assertIn("regular file", err)

            # Oversized (> 1 MiB) rejected
            big_file = Path(tmp) / "big.json"
            big_file.write_bytes(b" " * (pricing_catalog.MAX_OVERRIDE_DIFF_BYTES + 1))
            rc, out, err = self._run_cli(
                ["pricing", "override", "diff", str(big_file), "--lang", "en"],
                env_overrides_file=base_file,
            )
            self.assertEqual(rc, 1)
            self.assertIn("1 MiB", err)

            # Invalid UTF-8
            bad_utf8 = Path(tmp) / "bad_utf8.json"
            bad_utf8.write_bytes(b"\xff\xfe\x00")
            rc, out, err = self._run_cli(
                ["pricing", "override", "diff", str(bad_utf8), "--lang", "en"],
                env_overrides_file=base_file,
            )
            self.assertEqual(rc, 1)
            self.assertIn("UTF-8", err)

            # Invalid JSON & non-finite NaN constant
            for name, content in (("bad.json", "{nope"), ("nan.json", '{"m": {"input": NaN, "output": 1}}')):
                p = Path(tmp) / name
                p.write_text(content, encoding="utf-8")
                rc, out, err = self._run_cli(
                    ["pricing", "override", "diff", str(p), "--lang", "en"],
                    env_overrides_file=base_file,
                )
                self.assertEqual(rc, 1)
                self.assertIn("valid JSON", err)
                self.assertNotIn("Traceback", err)

            # Top-level non-dict JSON
            arr_file = Path(tmp) / "array.json"
            arr_file.write_text("[1, 2, 3]", encoding="utf-8")
            rc, out, err = self._run_cli(
                ["pricing", "override", "diff", str(arr_file), "--lang", "en"],
                env_overrides_file=base_file,
            )
            self.assertEqual(rc, 1)
            self.assertIn("object", err)

    def test_diff_json_cp1252_with_cjk_note(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base_file = Path(tmp) / "base.json"
            incoming_file = Path(tmp) / "cjk.json"
            incoming_file.write_text(
                json.dumps({"m-cjk": {"input": 1.0, "output": 2.0, "note": "中文备注"}}, ensure_ascii=False),
                encoding="utf-8",
            )
            rc, text, err = self._run_cli(
                ["pricing", "override", "diff", str(incoming_file), "--json", "--lang", "zh"],
                env_overrides_file=base_file,
                cp1252=True,
            )
            self.assertEqual(rc, 0, err)
            parsed = json.loads(text)
            self.assertEqual(parsed["added"][0]["after"]["note"], "中文备注")

    def test_diff_plain_sanitizes_c1_bidi_and_host_paths(self) -> None:
        from tokens_cli import pricing_catalog

        posix_secret = "/" + "Users" + "/victim/secret.json"
        win_secret = "C:\\" + "Users" + "\\victim\\secret.json"
        hostile_report = {
            "strategy": "keep_existing",
            "changed": True,
            "summary": {
                "base_models": 0,
                "merged_models": 1,
                "added": 1,
                "updated": 0,
                "unchanged": 0,
                "skipped_conflicts": 0,
                "rejected_base": 0,
                "rejected_incoming": 1,
            },
            "added": [
                {
                    "model": f"m\x9b31m\u202e {posix_secret}",
                    "after": {"input": 1.0, "output": 2.0, "cache_read": None, "cache_write": None, "free": False},
                }
            ],
            "updated": [],
            "skipped_conflicts": [],
            "rejected": {
                "base": [],
                "incoming": [
                    {"model": f"bad\x9b31m\u202e-{win_secret}", "reason": f"bad {posix_secret}"}
                ],
            },
        }
        rendered = pricing_catalog._render_override_diff_plain(hostile_report, "en")
        for canary in ("\x9b", "31m", "\u202e", "victim", "secret.json"):
            self.assertNotIn(canary, rendered, msg=f"canary {canary!r} leaked in:\n{rendered}")
        rendered.encode("cp1252")

    def test_diff_accepts_utf8_bom_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base_file = Path(tmp) / "base.json"
            bom_file = Path(tmp) / "bom.json"
            payload = {"bom-model": {"input": 1.0, "output": 3.0}}
            bom_file.write_bytes(b"\xef\xbb\xbf" + json.dumps(payload).encode("utf-8"))
            rc, out, err = self._run_cli(
                ["pricing", "override", "diff", str(bom_file), "--json"],
                env_overrides_file=base_file,
            )
            self.assertEqual(rc, 0, err)
            data = json.loads(out)
            self.assertEqual(data["summary"]["added"], 1)
            self.assertEqual(data["added"][0]["model"], "bom-model")


if __name__ == "__main__":
    unittest.main()
