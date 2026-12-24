"""Tests for ``tokens compare`` (offline what-if model cost simulator)."""
from __future__ import annotations

from tests import _hermetic  # noqa: F401

import contextlib
from datetime import date, datetime
from decimal import Decimal
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import urllib.request
from zoneinfo import ZoneInfo

from tokens_cli import cli, compare_cli, config, outcomes, pricing_catalog, readers, sources
from tests import test_json_contracts

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
CONTRACT_PATH = ROOT / "tests" / "fixtures" / "json_contracts" / "compare.json"


def _make_record(
    *,
    ts: str,
    model: str,
    source: str = "claude",
    inp: int = 0,
    out: int = 0,
    cache_read: int = 0,
    cache_write: int = 0,
    reasoning: int = 0,
    cwd: str = "/secret/project/canary-path",
    session: str = "canary-session-999",
    prompt: str = "CANARY_SECRET_PROMPT_DO_NOT_LEAK",
    uncertain: bool = False,
) -> dict:
    total = inp + out + cache_read + cache_write + reasoning
    day = ts[:10]
    parts = [0, 0, 0, 0, 0] if uncertain else [inp, out, cache_read, cache_write, reasoning]
    return {
        "source": source,
        "ts": ts,
        "date": day,
        "model": model,
        "input": inp,
        "output": out,
        "cache_read": cache_read,
        "cache_write": cache_write,
        "reasoning": reasoning,
        "total": total,
        "cwd": cwd,
        "session": session,
        "prompt": prompt,
        "billing": {
            "v": 1,
            "present": {
                "input": True, "output": True,
                "cache_read": True, "cache_write": True, "thoughts": True,
            },
            "raw": {
                "input": inp, "output": out,
                "cache_read": cache_read, "cache_write": cache_write, "thoughts": reasoning,
            },
            "parts": parts,
            "uncertain": uncertain,
            "reasons": ["synthetic_uncertain"] if uncertain else [],
        },
    }


def _run_cli(argv, **kwargs):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = compare_cli.run_cli(argv, **kwargs)
    return rc, out.getvalue(), err.getvalue()


class CompareSimulationTests(unittest.TestCase):
    def setUp(self):
        self.today = date(2026, 12, 23)
        self.orig_tz = config.TZ

    def tearDown(self):
        config.set_timezone(getattr(self.orig_tz, "key", "UTC"))

    def test_default_basket_models_all_exist_in_builtin_rates(self):
        rates = outcomes._builtin_reference_rates()
        self.assertGreaterEqual(len(compare_cli.DEFAULT_BASKET), 5)
        for model in compare_cli.DEFAULT_BASKET:
            with self.subTest(model=model):
                self.assertIn(model, rates)

    def test_exact_simulation_math_across_all_five_buckets(self):
        # glm-5.3-flash has all 5 slots non-None: [0.15, 0.50, 0.03, 0, 0.50]
        # glm-5.4 has all 5 slots non-None: [1.40, 4.40, 0.26, 0, 4.40]
        rec = _make_record(
            ts="2026-12-23T12:00:00Z",
            model="glm-5.4",
            source="opencode",
            inp=1_000_000,
            out=200_000,
            cache_read=500_000,
            cache_write=300_000,
            reasoning=100_000,
        )
        report = compare_cli.build_compare(
            [rec],
            period="day",
            models=["glm-5.4", "glm-5.3-flash"],
            today=self.today,
            tz_name="UTC",
        )
        expected_actual = (
            Decimal(1_000_000) * Decimal("1.40")
            + Decimal(200_000) * Decimal("4.40")
            + Decimal(500_000) * Decimal("0.26")
            + Decimal(300_000) * Decimal("0")
            + Decimal(100_000) * Decimal("4.40")
        ) / Decimal(1_000_000)
        expected_flash = (
            Decimal(1_000_000) * Decimal("0.15")
            + Decimal(200_000) * Decimal("0.50")
            + Decimal(500_000) * Decimal("0.03")
            + Decimal(300_000) * Decimal("0")
            + Decimal(100_000) * Decimal("0.50")
        ) / Decimal(1_000_000)

        w = report["workload"]
        self.assertEqual(w["input_tokens"], 1_000_000)
        self.assertEqual(w["output_tokens"], 200_000)
        self.assertEqual(w["cache_read_tokens"], 500_000)
        self.assertEqual(w["cache_write_tokens"], 300_000)
        self.assertEqual(w["reasoning_tokens"], 100_000)
        self.assertEqual(w["total_tokens"], 2_100_000)
        self.assertEqual(w["requests"], 1)
        self.assertAlmostEqual(w["actual_cost_usd"], float(expected_actual), places=6)
        self.assertEqual(w["actual_unpriced_tokens"], 0)

        # Sorted cheapest first
        self.assertEqual([m["model"] for m in report["models"]], ["glm-5.3-flash", "glm-5.4"])
        self.assertEqual(report["cheapest_complete"], "glm-5.3-flash")

        flash = report["models"][0]
        self.assertTrue(flash["known"])
        self.assertTrue(flash["complete"])
        self.assertEqual(flash["missing_parts"], [])
        self.assertAlmostEqual(flash["simulated_cost_usd"], float(expected_flash), places=6)
        self.assertAlmostEqual(flash["delta_usd"], float(expected_flash - expected_actual), places=6)
        expected_pct = round(float((expected_flash - expected_actual) / expected_actual * 100), 1)
        self.assertEqual(flash["delta_pct"], expected_pct)

        base = report["models"][1]
        self.assertAlmostEqual(base["delta_usd"], 0.0, places=6)
        self.assertEqual(base["delta_pct"], 0.0)

    def test_partial_rate_honesty_and_unknown_model_sorting(self):
        # Workload has BOTH cache_write > 0 AND reasoning > 0:
        # - claude-sonnet-5.5 lacks reasoning -> missing_parts=["reasoning"]
        # - gemini-4-neon lacks cache_write -> missing_parts=["cache_write"]
        # - glm-5.3-flash has all 5 -> complete=True
        # - gpt-5.5 lacks cache_write AND reasoning -> missing_parts=["cache_write", "reasoning"]
        # - unknown-model-xyz -> known=False, sorted last
        rec = _make_record(
            ts="2026-12-23T09:00:00Z",
            model="glm-5.3-flash",
            inp=100_000,
            out=20_000,
            cache_read=50_000,
            cache_write=10_000,
            reasoning=5_000,
        )
        report = compare_cli.build_compare(
            [rec],
            period="week",
            models=[
                "unknown-model-xyz",
                "claude-sonnet-5.5",
                "gemini-4-neon",
                "glm-5.3-flash",
                "gpt-5.5",
            ],
            today=self.today,
            tz_name="UTC",
        )
        by_name = {m["model"]: m for m in report["models"]}

        self.assertFalse(by_name["claude-sonnet-5.5"]["complete"])
        self.assertEqual(by_name["claude-sonnet-5.5"]["missing_parts"], ["reasoning"])

        self.assertFalse(by_name["gemini-4-neon"]["complete"])
        self.assertEqual(by_name["gemini-4-neon"]["missing_parts"], ["cache_write"])

        self.assertFalse(by_name["gpt-5.5"]["complete"])
        self.assertEqual(by_name["gpt-5.5"]["missing_parts"], ["cache_write", "reasoning"])

        self.assertTrue(by_name["glm-5.3-flash"]["complete"])
        self.assertEqual(by_name["glm-5.3-flash"]["missing_parts"], [])

        unk = by_name["unknown-model-xyz"]
        self.assertFalse(unk["known"])
        self.assertFalse(unk["complete"])
        self.assertIsNone(unk["simulated_cost_usd"])
        self.assertIsNone(unk["delta_usd"])
        self.assertIsNone(unk["delta_pct"])
        self.assertIsNone(unk["rates_per_m"])

        # Unknown must be last; known models sorted ascending by simulated_cost_usd
        self.assertEqual(report["models"][-1]["model"], "unknown-model-xyz")
        known_costs = [m["simulated_cost_usd"] for m in report["models"][:-1]]
        self.assertEqual(known_costs, sorted(known_costs))
        self.assertEqual(report["cheapest_complete"], "glm-5.3-flash")

        # Terminal & markdown outputs visibly flag partial and unknown
        term_en = compare_cli.format_terminal(report, lang="en")
        self.assertIn("partial (reasoning)", term_en)
        self.assertIn("partial (cache_write)", term_en)
        self.assertIn("unknown", term_en)
        term_zh = compare_cli.format_terminal(report, lang="zh")
        self.assertIn("部分估算（推理）", term_zh)
        self.assertIn("部分估算（缓存写）", term_zh)
        self.assertIn("未收录", term_zh)

    def test_missing_rate_with_zero_tokens_is_complete(self):
        rec = _make_record(
            ts="2026-12-23T09:00:00Z",
            model="claude-sonnet-5.5",
            inp=50_000,
            out=10_000,
            cache_read=20_000,
            cache_write=0,
            reasoning=0,
        )
        report = compare_cli.build_compare(
            [rec],
            period="day",
            models=["claude-sonnet-5.5", "deepseek-v4.1-flash"],
            today=self.today,
            tz_name="UTC",
        )
        for row in report["models"]:
            self.assertTrue(row["complete"], row)
            self.assertEqual(row["missing_parts"], [])

    def test_unpriced_and_empty_workload_honesty(self):
        # All unpriced workload -> actual_cost_usd is None, delta_usd/pct are None
        unpriced = _make_record(
            ts="2026-12-23T10:00:00Z",
            model="my-private-finetune",
            inp=100_000,
            out=50_000,
        )
        report = compare_cli.build_compare(
            [unpriced],
            period="week",
            models=["claude-haiku-5.5"],
            today=self.today,
            tz_name="UTC",
        )
        self.assertIsNone(report["workload"]["actual_cost_usd"])
        self.assertEqual(report["workload"]["actual_unpriced_tokens"], 150_000)
        self.assertIsNone(report["models"][0]["delta_usd"])
        self.assertIsNone(report["models"][0]["delta_pct"])
        self.assertIn("unpriced", compare_cli.format_terminal(report, lang="en"))
        self.assertIn("待定价", compare_cli.format_terminal(report, lang="zh"))

        # Empty workload -> actual_cost_usd is 0.0, delta_pct is None
        empty = compare_cli.build_compare(
            [],
            period="week",
            models=["claude-haiku-5.5"],
            today=self.today,
            tz_name="UTC",
        )
        self.assertEqual(empty["workload"]["requests"], 0)
        self.assertEqual(empty["workload"]["actual_cost_usd"], 0.0)
        self.assertIsNone(empty["models"][0]["delta_pct"])
        self.assertIn("No usage records", compare_cli.format_terminal(empty, lang="en"))
        self.assertIn("没有用量记录", compare_cli.format_terminal(empty, lang="zh"))

    def test_cached_catalog_readonly_lookup_and_prefix_guard(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache_dir = Path(tmp)
            catalog = {
                "schema": pricing_catalog.CATALOG_SCHEMA,
                "updated_at": "2026-12-23T00:00:00Z",
                "sources": ["official"],
                "prices": {
                    "acme/custom-fast": {
                        "vendor": "acme",
                        "rates": ["0.50", "1.50", "0.05", "", ""],
                        "catalog": "official",
                        "catalog_label": "Official",
                        "date": "2026-12-01",
                        "tier": "Standard",
                    }
                },
            }
            saved_path = pricing_catalog.save_catalog(catalog, cache_dir=cache_dir)
            with mock.patch.object(
                pricing_catalog, "catalog_cache_path",
                return_value=saved_path,
            ), mock.patch.object(
                pricing_catalog, "load_catalog",
                return_value=catalog,
            ):
                # Force outcomes._reference_rates cache refresh
                outcomes._reference_rates._catalog_sig = None
                rec = _make_record(
                    ts="2026-12-23T12:00:00Z",
                    model="claude-haiku-5.5",
                    inp=1_000_000,
                    out=1_000_000,
                )
                report = compare_cli.build_compare(
                    [rec],
                    period="day",
                    models=[
                        "acme/custom-fast",
                        "anthropic/claude-haiku-5.5",
                        "openrouter/claude-haiku-5.5",
                    ],
                    today=self.today,
                    tz_name="UTC",
                )
                outcomes._reference_rates._catalog_sig = None
                by_name = {m["model"]: m for m in report["models"]}
                self.assertTrue(by_name["acme/custom-fast"]["known"])
                self.assertEqual(by_name["acme/custom-fast"]["rate_source"], "catalog")
                self.assertAlmostEqual(by_name["acme/custom-fast"]["simulated_cost_usd"], 2.0, places=6)

                # First-party prefix resolves; reseller prefix does NOT
                self.assertTrue(by_name["anthropic/claude-haiku-5.5"]["known"])
                self.assertEqual(by_name["anthropic/claude-haiku-5.5"]["rate_source"], "builtin")
                self.assertFalse(by_name["openrouter/claude-haiku-5.5"]["known"])

    def test_period_windows_and_timezone_bucketing(self):
        # 2026-12-22T20:00:00Z is 2026-12-22 in UTC, but 2026-12-23T04:00:00+08:00 in Asia/Shanghai!
        recs = [
            _make_record(ts="2026-12-22T20:00:00Z", model="claude-haiku-5.5", inp=1000, out=100),
            _make_record(ts="2026-12-18T12:00:00Z", model="claude-haiku-5.5", inp=2000, out=200),
            _make_record(ts="2026-12-01T12:00:00Z", model="claude-haiku-5.5", inp=4000, out=400),
            _make_record(ts="2026-09-01T12:00:00Z", model="claude-haiku-5.5", inp=8000, out=800),
        ]

        r_day_utc = compare_cli.build_compare(
            recs, period="day", models=["claude-haiku-5.5"],
            today=self.today, tz_name="UTC",
        )
        self.assertEqual(r_day_utc["workload"]["requests"], 0)

        r_day_sh = compare_cli.build_compare(
            recs, period="day", models=["claude-haiku-5.5"],
            today=self.today, tz_name="Asia/Shanghai",
        )
        self.assertEqual(r_day_sh["workload"]["requests"], 1)
        self.assertEqual(r_day_sh["workload"]["input_tokens"], 1000)

        r_week = compare_cli.build_compare(
            recs, period="week", models=["claude-haiku-5.5"],
            today=self.today, tz_name="UTC",
        )
        self.assertEqual(r_week["workload"]["requests"], 2)
        self.assertEqual(r_week["workload"]["input_tokens"], 3000)

        r_month = compare_cli.build_compare(
            recs, period="month", models=["claude-haiku-5.5"],
            today=self.today, tz_name="UTC",
        )
        self.assertEqual(r_month["workload"]["requests"], 3)
        self.assertEqual(r_month["workload"]["input_tokens"], 7000)

        r_all = compare_cli.build_compare(
            recs, period="all", models=["claude-haiku-5.5"],
            today=self.today, tz_name="UTC",
        )
        self.assertEqual(r_all["workload"]["requests"], 4)
        self.assertEqual(r_all["workload"]["input_tokens"], 15000)
        self.assertEqual(r_all["period_start"], "2026-09-01")
        self.assertEqual(r_all["period_end"], "2026-12-22")

    def test_source_filter(self):
        recs = [
            _make_record(ts="2026-12-23T10:00:00Z", source="claude", model="claude-sonnet-5.5", inp=1000),
            _make_record(ts="2026-12-23T10:00:00Z", source="codex", model="gpt-6.2-sol", inp=2000),
            _make_record(ts="2026-12-23T10:00:00Z", source="gemini", model="gemini-4-neon", inp=4000),
        ]
        report = compare_cli.build_compare(
            recs,
            period="week",
            sources=["claude", "gemini"],
            models=["claude-haiku-5.5"],
            today=self.today,
            tz_name="UTC",
        )
        self.assertEqual(report["sources_filter"], ["claude", "gemini"])
        self.assertEqual(report["workload"]["requests"], 2)
        self.assertEqual(report["workload"]["input_tokens"], 5000)

    def test_demo_never_scans_local_logs(self):
        with mock.patch.object(readers, "read_all", side_effect=AssertionError("must not read logs")), \
             mock.patch.object(sources, "resolve", side_effect=AssertionError("must not resolve sources")):
            rc, out, err = _run_cli(["compare", "--demo", "--format", "json"], today=self.today)
        self.assertEqual(rc, 0, err)
        self.assertEqual(err, "")
        data = json.loads(out)
        self.assertTrue(data["demo"])
        self.assertGreater(data["workload"]["requests"], 0)
        self.assertGreater(data["workload"]["cache_write_tokens"], 0)
        self.assertGreater(data["workload"]["reasoning_tokens"], 0)

    def test_markdown_escaping_and_json_contract(self):
        rec = _make_record(
            ts="2026-12-23T10:00:00Z",
            model="claude-sonnet-5.5",
            inp=50_000,
            out=10_000,
            cache_read=20_000,
            cache_write=5_000,
            reasoning=1_000,
        )
        weird = "evil\\|model`name\ninjected"
        report = compare_cli.build_compare(
            [rec],
            period="week",
            models=["glm-5.3-flash", weird],
            today=self.today,
            tz_name="UTC",
        )
        md = compare_cli.format_markdown(report, lang="en")
        self.assertIn("\\\\\\|", md)
        self.assertIn("\\`", md)
        self.assertNotIn("name\ninjected", md)

        # Contract fixture check on --demo JSON output
        contract = json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))
        rc, out, err = _run_cli(["compare", "--demo", "--format", "json"], today=self.today)
        self.assertEqual(rc, 0, err)
        payload = json.loads(out)
        self.assertEqual([], test_json_contracts.validate(payload, contract))

    def test_privacy_canary_no_leak_in_any_format(self):
        rec = _make_record(
            ts="2026-12-23T10:00:00Z",
            model="claude-sonnet-5.5",
            inp=50_000,
            out=10_000,
            cwd="/synthetic/alice/super-secret-repo",
            session="secret-sess-id-abc123",
            prompt="SUPER_SECRET_PROMPT_XYZ",
        )
        for fmt in ("term", "md", "json"):
            for lang in ("en", "zh"):
                with self.subTest(fmt=fmt, lang=lang):
                    rc, out, err = _run_cli(
                        ["compare", "--format", fmt, "--lang", lang],
                        records_loader=lambda **_kw: [rec],
                        today=self.today,
                    )
                    self.assertEqual(rc, 0, err)
                    for canary in (
                        "super-secret-repo",
                        "/synthetic/alice",
                        "secret-sess-id-abc123",
                        "SUPER_SECRET_PROMPT_XYZ",
                    ):
                        self.assertNotIn(canary, out)

    def test_zero_network_guard(self):
        with mock.patch.object(socket, "create_connection", side_effect=AssertionError("network forbidden")), \
             mock.patch.object(urllib.request, "urlopen", side_effect=AssertionError("network forbidden")):
            rc, out, err = _run_cli(["compare", "--demo", "--format", "term"], today=self.today)
        self.assertEqual(rc, 0, err)
        self.assertIn("Model cost simulation", out)

    def test_bad_inputs_single_line_exit_2_en_and_zh(self):
        cases = [
            (["compare", "--period", "century"], "invalid value for --period", "--period"),
            (["compare", "--format", "xml"], "invalid value for --format", "--format"),
            (["compare", "--sort", "speed"], "invalid value for --sort", "--sort"),
            (["compare", "--top", "0"], "invalid value for --top", "--top"),
            (["compare", "--top", "-1"], "invalid value for --top", "--top"),
            (["compare", "--top", "51"], "invalid value for --top", "--top"),
            (["compare", "--top", "2.5"], "invalid value for --top", "--top"),
            (["compare", "--top", "+3"], "invalid value for --top", "--top"),
            (["compare", "--top", "abc"], "invalid value for --top", "--top"),
            (["compare", "--top", "٢"], "invalid value for --top", "--top"),
            (["compare", "--top", "５"], "invalid value for --top", "--top"),
            (["compare", "--top", "²"], "invalid value for --top", "--top"),
            (["compare", "--models", ""], "invalid value for --models", "--models"),
            (["compare", "--models", " , , "], "invalid value for --models", "--models"),
            (["compare", "--source", "bogus"], "invalid value for --source", "--source"),
            (["compare", "--lang", "fr"], "invalid value for --lang", "--lang"),
            (["compare", "--timezone", "Mars/Olympus"], "invalid value for --timezone", "--timezone"),
            (["compare", "--models"], "missing value for --models", "缺少参数值"),
            (["compare", "--sort"], "missing value for --sort", "缺少参数值"),
            (["compare", "--top"], "missing value for --top", "缺少参数值"),
            (["compare", "--bogus"], "unrecognized argument", "无法识别的参数"),
        ]
        for argv, en_sub, zh_sub in cases:
            with self.subTest(argv=argv, lang="en"):
                en_argv = argv if "--lang" in argv else ["compare", "--lang", "en"] + argv[1:]
                rc, out, err = _run_cli(en_argv)
                self.assertEqual(rc, 2)
                self.assertEqual(out, "")
                self.assertEqual(len(err.strip().splitlines()), 1)
                self.assertIn(en_sub, err)
            with self.subTest(argv=argv, lang="zh"):
                # For --lang fr, pass --lang fr alone (no overriding --lang zh)
                zh_argv = argv if "--lang" in argv else ["compare", "--lang", "zh"] + argv[1:]
                rc, out, err = _run_cli(zh_argv)
                self.assertEqual(rc, 2)
                self.assertEqual(out, "")
                self.assertEqual(len(err.strip().splitlines()), 1)
                if "--lang" not in argv:
                    self.assertIn("参数错误：", err)
                    self.assertIn(zh_sub, err)

    def test_incomplete_collection_exits_1(self):
        def _boom(**_kw):
            raise readers.CollectionIncompleteError("claude", "read_failed")

        with mock.patch.object(readers, "read_all", side_effect=_boom):
            rc, _out, err = _run_cli(["compare", "--lang", "en"])
        self.assertEqual(rc, 1)
        self.assertIn("incomplete", err.lower())

    def test_help_and_cli_fast_path_dispatch(self):
        for lang, marker in (("en", "Examples:"), ("zh", "示例：")):
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                rc = cli.main(["compare", "--help", "--lang", lang])
            self.assertEqual(rc, 0)
            self.assertEqual(err.getvalue(), "")
            help_text = out.getvalue()
            self.assertIn(marker, help_text)
            self.assertIn("--sort", help_text)
            self.assertIn("--top", help_text)

        self.assertTrue(cli._is_compare_argv(["compare", "--demo"]))
        self.assertTrue(cli._is_compare_argv(["--lang", "zh", "compare", "--models", "gpt-6-luna"]))
        self.assertFalse(cli._is_compare_argv(["doctor", "--models", "--json"]))
        self.assertIn("compare", cli.RANGES)

        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = cli.main(["compare", "--demo", "--format", "json"])
        self.assertEqual(rc, 0)
        self.assertEqual(err.getvalue(), "")
        self.assertEqual(json.loads(out.getvalue())["schema"], compare_cli.COMPARE_SCHEMA)

    def test_en_output_cp1252_safe_and_subprocess_utf8(self):
        for fmt in ("term", "md", "json"):
            rc, out, err = _run_cli(["compare", "--demo", "--format", fmt, "--lang", "en"], today=self.today)
            self.assertEqual(rc, 0, err)
            out.encode("cp1252")  # must not raise UnicodeEncodeError on Windows cp1252

        with tempfile.TemporaryDirectory() as tmp:
            env = os.environ.copy()
            env["HOME"] = tmp
            env["USERPROFILE"] = tmp
            env["PYTHONPATH"] = str(SRC)
            env["PYTHONIOENCODING"] = "utf-8"
            proc = subprocess.run(
                [sys.executable, "-m", "tokens_cli", "compare", "--demo", "--lang", "zh", "--format", "term"],
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=30,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("模型成本模拟", proc.stdout)
            self.assertIn("部分估算", proc.stdout)

    def test_sort_top_and_best_value_highlighting(self):
        rec = _make_record(
            ts="2026-12-23T09:00:00Z",
            model="glm-5.4",
            inp=100_000,
            out=20_000,
            cache_read=50_000,
            cache_write=10_000,
            reasoning=5_000,
        )
        models = ["unknown-z", "glm-5.4", "claude-sonnet-5.5", "glm-5.3-flash"]

        # Default cost order == explicit --sort cost
        r_default = compare_cli.build_compare([rec], period="week", models=models, today=self.today, tz_name="UTC")
        r_cost = compare_cli.build_compare([rec], period="week", models=models, sort="cost", today=self.today, tz_name="UTC")
        self.assertEqual([m["model"] for m in r_default["models"]], [m["model"] for m in r_cost["models"]])
        self.assertEqual(r_default["sort"], "cost")
        self.assertIsNone(r_default["top"])
        self.assertEqual(r_default["cheapest_complete"], "glm-5.3-flash")

        # --sort delta: largest savings (most negative delta_usd) first, unknown last
        r_delta = compare_cli.build_compare([rec], period="week", models=models, sort="delta", today=self.today, tz_name="UTC")
        self.assertEqual(r_delta["models"][-1]["model"], "unknown-z")
        deltas = [m["delta_usd"] for m in r_delta["models"][:-1]]
        self.assertEqual(deltas, sorted(deltas))
        self.assertEqual(r_delta["cheapest_complete"], "glm-5.3-flash")

        # --sort name: alphabetical by model id, cheapest_complete preserved over full set
        r_name = compare_cli.build_compare([rec], period="week", models=models, sort="name", today=self.today, tz_name="UTC")
        self.assertEqual(
            [m["model"] for m in r_name["models"]],
            ["claude-sonnet-5.5", "glm-5.3-flash", "glm-5.4", "unknown-z"],
        )
        self.assertEqual(r_name["cheapest_complete"], "glm-5.3-flash")

        # --top 2 slices after sorting while preserving cheapest_complete over full set
        r_name_top2 = compare_cli.build_compare([rec], period="week", models=models, sort="name", top=2, today=self.today, tz_name="UTC")
        self.assertEqual([m["model"] for m in r_name_top2["models"]], ["claude-sonnet-5.5", "glm-5.3-flash"])
        self.assertEqual(r_name_top2["top"], 2)
        self.assertEqual(r_name_top2["cheapest_complete"], "glm-5.3-flash")

        r_name_top1 = compare_cli.build_compare([rec], period="week", models=models, sort="name", top=1, today=self.today, tz_name="UTC")
        self.assertEqual([m["model"] for m in r_name_top1["models"]], ["claude-sonnet-5.5"])
        self.assertEqual(r_name_top1["cheapest_complete"], "glm-5.3-flash")
        # Partial row must NOT be highlighted even though it is the only row returned
        self.assertNotIn("[best]", compare_cli.format_terminal(r_name_top1, lang="en"))
        self.assertNotIn(" (best)", compare_cli.format_markdown(r_name_top1, lang="en"))

        # Unpriced workload: --sort delta falls back cleanly to simulated_cost_usd ascending
        unpriced = _make_record(ts="2026-12-23T09:00:00Z", model="private-model", inp=100_000, out=20_000)
        r_unpriced = compare_cli.build_compare(
            [unpriced], period="week", models=["unknown-z", "glm-5.4", "glm-5.3-flash"],
            sort="delta", today=self.today, tz_name="UTC",
        )
        self.assertEqual([m["model"] for m in r_unpriced["models"]], ["glm-5.3-flash", "glm-5.4", "unknown-z"])

        # Highlighting in EN and ZH terminal + markdown (EN cp1252-safe!)
        term_en = compare_cli.format_terminal(r_delta, lang="en")
        term_en.encode("cp1252")
        self.assertIn("Sort:     delta", term_en)
        self.assertIn("full [best]", term_en)
        term_zh = compare_cli.format_terminal(r_delta, lang="zh")
        self.assertIn("排序：差额", term_zh)
        self.assertIn("完整 [最优]", term_zh)

        md_en = compare_cli.format_markdown(r_name_top2, lang="en")
        md_en.encode("cp1252")
        self.assertIn("Limit: top 2", md_en)
        self.assertIn("**`glm-5.3-flash`**", md_en)
        self.assertIn("full (best)", md_en)
        md_zh = compare_cli.format_markdown(r_name_top2, lang="zh")
        self.assertIn("数量：前 2", md_zh)
        self.assertIn("**`glm-5.3-flash`**", md_zh)
        self.assertIn("完整（最优）", md_zh)

        # CLI --demo with --sort/--top passes JSON contract check
        contract = json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))
        rc, out, err = _run_cli(["compare", "--demo", "--sort", "delta", "--top", "3", "--format", "json"], today=self.today)
        self.assertEqual(rc, 0, err)
        payload = json.loads(out)
        self.assertEqual(len(payload["models"]), 3)
        self.assertEqual(payload["sort"], "delta")
        self.assertEqual(payload["top"], 3)
        self.assertEqual([], test_json_contracts.validate(payload, contract))

        # Direct API validation guards
        with self.assertRaises(ValueError):
            compare_cli.build_compare([rec], sort="invalid", today=self.today, tz_name="UTC")
        for bad_top in (0, -1, 51, True, False):
            with self.subTest(bad_top=bad_top), self.assertRaises(ValueError):
                compare_cli.build_compare([rec], top=bad_top, today=self.today, tz_name="UTC")

        # --top boundary values 1 and 50 succeed
        for good_top in ("1", "50"):
            rc, _out, err = _run_cli(["compare", "--demo", "--top", good_top, "--format", "json"], today=self.today)
            self.assertEqual(rc, 0, err)


if __name__ == "__main__":
    unittest.main()
