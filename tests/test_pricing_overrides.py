"""Tests for `tokens pricing override` (#168) — local custom model pricing overrides."""
from __future__ import annotations

from tests import _hermetic  # noqa: F401

from datetime import date, datetime, timezone
from decimal import Decimal
import io
import json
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


if __name__ == "__main__":
    unittest.main()
