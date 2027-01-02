"""Tests for ``tokens compare`` (offline what-if model cost simulator)."""
from __future__ import annotations

from tests import _hermetic  # noqa: F401

import contextlib
import csv
from datetime import date, datetime
from decimal import Decimal
import io
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import urllib.request
from zoneinfo import ZoneInfo

from tokens_cli import cli, compare_cli, config, outcomes, pricing_catalog, pricing_overrides, readers, sources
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


class CompareToolsAndFormatsTests(unittest.TestCase):
    def setUp(self):
        self.today = date(2026, 12, 23)
        self.orig_tz = config.TZ

    def tearDown(self):
        config.set_timezone(getattr(self.orig_tz, "key", "UTC"))

    def test_by_tool_decimal_math_pricing_honesty_and_cache_hit_rate(self):
        # glm-5.4: [1.40, 4.40, 0.26, 0, 4.40]
        # glm-5.3-flash: [0.15, 0.50, 0.03, 0, 0.50]
        recs = [
            # Claude Code: 2 fully priced calls (glm-5.4 dominant by tokens)
            _make_record(
                ts="2026-12-23T09:00:00Z", source="claude", model="glm-5.4",
                inp=500_000, out=100_000, cache_read=400_000, cache_write=100_000, reasoning=50_000,
            ),
            _make_record(
                ts="2026-12-23T10:00:00Z", source="claude", model="glm-5.3-flash",
                inp=100_000, out=20_000, cache_read=100_000, cache_write=0, reasoning=0,
            ),
            # Codex: 1 priced call + 1 unpriced call -> partial!
            _make_record(
                ts="2026-12-23T11:00:00Z", source="codex", model="glm-5.3-flash",
                inp=1_000_000, out=200_000, cache_read=800_000, cache_write=0, reasoning=0,
            ),
            _make_record(
                ts="2026-12-23T12:00:00Z", source="codex", model="private-unpriced-model",
                inp=4_000_000, out=1_000_000, cache_read=0, cache_write=0, reasoning=0,
            ),
            # Qwen Code: 1 unpriced call -> unpriced (cost_usd is None, never $0.00)
            _make_record(
                ts="2026-12-23T13:00:00Z", source="qwen", model="private-qwen-ft",
                inp=200_000, out=50_000,
            ),
            # Pi: output-only unpriced call -> cache_hit_rate denominator is 0 -> None
            _make_record(
                ts="2026-12-23T14:00:00Z", source="pi", model="private-pi-local",
                inp=0, out=100, cache_read=0, cache_write=0, reasoning=0,
            ),
        ]
        report = compare_cli.build_compare(
            recs, by="tool", period="day", today=self.today, tz_name="UTC",
        )
        self.assertEqual(report["by"], "tool")
        self.assertEqual(report["schema"], compare_cli.COMPARE_SCHEMA)
        by_src = {r["source"]: r for r in report["tools"]}

        # Claude Code exact Decimal checks
        expected_claude_cost = (
            Decimal(500_000) * Decimal("1.40")
            + Decimal(100_000) * Decimal("4.40")
            + Decimal(400_000) * Decimal("0.26")
            + Decimal(100_000) * Decimal("0")
            + Decimal(50_000) * Decimal("4.40")
            + Decimal(100_000) * Decimal("0.15")
            + Decimal(20_000) * Decimal("0.50")
            + Decimal(100_000) * Decimal("0.03")
        ) / Decimal(1_000_000)
        cl = by_src["claude"]
        self.assertEqual(cl["label"], "Claude Code")
        self.assertEqual(cl["calls"], 2)
        self.assertEqual(cl["priced_calls"], 2)
        self.assertEqual(cl["unpriced_calls"], 0)
        self.assertEqual(cl["pricing_status"], "full")
        self.assertEqual(cl["total_tokens"], 1_370_000)
        self.assertEqual(cl["unpriced_tokens"], 0)
        self.assertEqual(cl["top_model"], "glm-5.4")
        self.assertAlmostEqual(cl["cost_usd"], float(expected_claude_cost), places=6)
        self.assertAlmostEqual(
            cl["cost_per_1m_tokens"],
            float(expected_claude_cost * Decimal(1_000_000) / Decimal(1_370_000)),
            places=6,
        )
        self.assertAlmostEqual(cl["cost_per_call"], float(expected_claude_cost / Decimal(2)), places=6)
        self.assertAlmostEqual(cl["tokens_per_call"], 685_000.0, places=1)
        # cache_hit_rate = (400k + 100k) / ((500k+100k) + (400k+100k) + 100k) = 500k / 1200k
        self.assertAlmostEqual(cl["cache_hit_rate"], round(500_000 / 1_200_000, 6), places=6)

        # Codex partial pricing: $/1M and $/Call MUST NOT be diluted by unpriced tokens/calls!
        expected_codex_cost = (
            Decimal(1_000_000) * Decimal("0.15")
            + Decimal(200_000) * Decimal("0.50")
            + Decimal(800_000) * Decimal("0.03")
        ) / Decimal(1_000_000)
        cx = by_src["codex"]
        self.assertEqual(cx["label"], "Codex")
        self.assertEqual(cx["calls"], 2)
        self.assertEqual(cx["priced_calls"], 1)
        self.assertEqual(cx["unpriced_calls"], 1)
        self.assertEqual(cx["pricing_status"], "partial")
        self.assertEqual(cx["priced_tokens"], 2_000_000)
        self.assertEqual(cx["unpriced_tokens"], 5_000_000)
        self.assertEqual(cx["total_tokens"], 7_000_000)
        self.assertEqual(cx["top_model"], "private-unpriced-model")
        self.assertAlmostEqual(cx["cost_usd"], float(expected_codex_cost), places=6)
        self.assertAlmostEqual(
            cx["cost_per_1m_tokens"],
            float(expected_codex_cost * Decimal(1_000_000) / Decimal(2_000_000)),
            places=6,
        )
        self.assertAlmostEqual(cx["cost_per_call"], float(expected_codex_cost), places=6)

        # Qwen Code unpriced: never fabricated as $0.00
        qw = by_src["qwen"]
        self.assertEqual(qw["label"], "Qwen Code")
        self.assertEqual(qw["pricing_status"], "unpriced")
        self.assertIsNone(qw["cost_usd"])
        self.assertIsNone(qw["cost_per_1m_tokens"])
        self.assertIsNone(qw["cost_per_call"])
        self.assertEqual(qw["unpriced_calls"], 1)
        self.assertEqual(qw["unpriced_tokens"], 250_000)

        # Pi zero-denominator cache_hit_rate -> None
        pi = by_src["pi"]
        self.assertEqual(pi["label"], "Pi")
        self.assertIsNone(pi["cache_hit_rate"])

        # Codex has lower $/1M on priced tokens than Claude Code -> best_value_tool
        self.assertEqual(report["best_value_tool"], "codex")

    def test_by_tool_zero_records_and_best_value_threshold(self):
        empty = compare_cli.build_compare([], by="tool", period="week", today=self.today, tz_name="UTC")
        self.assertEqual(empty["by"], "tool")
        self.assertEqual(empty["tools"], [])
        self.assertIsNone(empty["best_value_tool"])
        self.assertEqual(empty["workload"]["actual_cost_usd"], 0.0)
        self.assertIn("No usage records", compare_cli.format_terminal(empty, lang="en"))
        self.assertIn("没有用量记录", compare_cli.format_terminal(empty, lang="zh"))
        self.assertIn("No usage records", compare_cli.format_markdown(empty, lang="en"))
        self.assertIn("没有用量记录", compare_cli.format_markdown(empty, lang="zh"))
        rows = list(csv.reader(io.StringIO(compare_cli.format_csv(empty), newline="")))
        self.assertEqual(len(rows), 1)

        # Only 1 priced tool (+ 1 unpriced tool) -> best_value_tool MUST be None
        one_priced = [
            _make_record(ts="2026-12-23T09:00:00Z", source="claude", model="glm-5.3-flash", inp=100_000, out=20_000),
            _make_record(ts="2026-12-23T10:00:00Z", source="qwen", model="unknown-ft", inp=100_000, out=20_000),
        ]
        r_one = compare_cli.build_compare(one_priced, by="tool", period="day", today=self.today, tz_name="UTC")
        self.assertIsNone(r_one["best_value_tool"])
        self.assertNotIn("[best value]", compare_cli.format_terminal(r_one, lang="en"))
        self.assertNotIn("（性价比最优）", compare_cli.format_markdown(r_one, lang="zh"))

        # Canonical labels cover every registered source
        all_src_recs = [
            _make_record(ts="2026-12-23T09:00:00Z", source=name, model="glm-5.3-flash", inp=1000)
            for name in sources.NAMES
        ]
        r_all = compare_cli.build_compare(all_src_recs, by="tool", period="day", today=self.today, tz_name="UTC")
        for row in r_all["tools"]:
            self.assertEqual(row["label"], sources.BY_NAME[row["source"]].label)

    def test_by_tool_sorts_top_source_filter_and_invalid_combos(self):
        recs = [
            # Expensive but small tokens, 1 call
            _make_record(ts="2026-12-23T09:00:00Z", source="claude", model="glm-5.4", inp=1_000_000, out=200_000),
            # Cheap, huge tokens, 2 calls
            _make_record(ts="2026-12-23T10:00:00Z", source="opencode", model="glm-5.3-flash", inp=2_000_000, out=100_000),
            _make_record(ts="2026-12-23T11:00:00Z", source="opencode", model="glm-5.3-flash", inp=1_000_000, out=50_000),
            # Medium spend, 3 calls
            _make_record(ts="2026-12-23T12:00:00Z", source="gemini", model="glm-5.3-flash", inp=100_000, out=100_000),
            _make_record(ts="2026-12-23T12:01:00Z", source="gemini", model="glm-5.3-flash", inp=100_000, out=100_000),
            _make_record(ts="2026-12-23T12:02:00Z", source="gemini", model="glm-5.3-flash", inp=100_000, out=100_000),
            # Unpriced tool
            _make_record(ts="2026-12-23T13:00:00Z", source="cline", model="private-cline", inp=500_000, out=50_000),
        ]
        # Default cost: highest spend first, unpriced last
        r_cost = compare_cli.build_compare(recs, by="tool", sort="cost", today=self.today, tz_name="UTC")
        self.assertEqual(r_cost["tools"][0]["source"], "claude")
        self.assertEqual(r_cost["tools"][-1]["source"], "cline")
        self.assertEqual(r_cost["best_value_tool"], "opencode")

        r_tokens = compare_cli.build_compare(recs, by="tool", sort="tokens", today=self.today, tz_name="UTC")
        self.assertEqual([t["source"] for t in r_tokens["tools"]], ["opencode", "claude", "gemini", "cline"])

        r_calls = compare_cli.build_compare(recs, by="tool", sort="calls", today=self.today, tz_name="UTC")
        self.assertEqual([t["source"] for t in r_calls["tools"]], ["gemini", "opencode", "claude", "cline"])

        r_rate = compare_cli.build_compare(recs, by="tool", sort="rate", today=self.today, tz_name="UTC")
        self.assertEqual(r_rate["tools"][0]["source"], "opencode")
        self.assertEqual(r_rate["tools"][-1]["source"], "cline")

        r_name = compare_cli.build_compare(recs, by="tool", sort="name", today=self.today, tz_name="UTC")
        self.assertEqual(
            [t["label"] for t in r_name["tools"]],
            ["Claude Code", "Cline", "Gemini CLI", "OpenCode"],
        )

        # --top 1 keeps best_value_tool over full set and does NOT tag non-winning row
        r_top1 = compare_cli.build_compare(recs, by="tool", sort="cost", top=1, today=self.today, tz_name="UTC")
        self.assertEqual([t["source"] for t in r_top1["tools"]], ["claude"])
        self.assertEqual(r_top1["best_value_tool"], "opencode")
        self.assertNotIn("[best value]", compare_cli.format_terminal(r_top1, lang="en"))
        self.assertNotIn(" (best value)", compare_cli.format_markdown(r_top1, lang="en"))

        # --source filter
        r_src = compare_cli.build_compare(
            recs, by="tool", sources=["claude", "gemini"], today=self.today, tz_name="UTC",
        )
        self.assertEqual({t["source"] for t in r_src["tools"]}, {"claude", "gemini"})

        # Invalid combinations exit 2 single-line EN & ZH (independent of flag order)
        invalid_cases = [
            (["compare", "--by", "bogus"], "invalid value for --by", "--by"),
            (["compare", "--by", "tool", "--sort", "delta"], "--by tool", "--by tool"),
            (["compare", "--sort", "delta", "--by", "tool"], "--by tool", "--by tool"),
            (["compare", "--by", "model", "--sort", "tokens"], "--by model", "--by model"),
            (["compare", "--by", "model", "--sort", "calls"], "--by model", "--by model"),
            (["compare", "--by", "model", "--sort", "rate"], "--by model", "--by model"),
        ]
        for argv, en_sub, zh_sub in invalid_cases:
            for lang, sub in (("en", en_sub), ("zh", zh_sub)):
                with self.subTest(argv=argv, lang=lang):
                    rc, out, err = _run_cli(argv + ["--lang", lang], today=self.today)
                    self.assertEqual(rc, 2)
                    self.assertEqual(out, "")
                    self.assertEqual(len(err.strip().splitlines()), 1)
                    self.assertIn(sub, err)

        # Direct API guards
        with self.assertRaises(ValueError):
            compare_cli.build_compare(recs, by="bogus", today=self.today, tz_name="UTC")
        with self.assertRaises(ValueError):
            compare_cli.build_compare(recs, by="tool", sort="delta", today=self.today, tz_name="UTC")
        with self.assertRaises(ValueError):
            compare_cli.build_compare(recs, by="model", sort="rate", today=self.today, tz_name="UTC")

    def test_formats_table_markdown_csv_json_and_json_flag_conflicts(self):
        # table == term, markdown == md
        rc1, out_table, err1 = _run_cli(["compare", "--demo", "--format", "table", "--lang", "en"], today=self.today)
        rc2, out_term, err2 = _run_cli(["compare", "--demo", "--format", "term", "--lang", "en"], today=self.today)
        self.assertEqual((rc1, rc2, err1, err2), (0, 0, "", ""))
        self.assertEqual(out_table, out_term)

        rc3, out_markdown, err3 = _run_cli(["compare", "--demo", "--format", "markdown", "--lang", "zh"], today=self.today)
        rc4, out_md, err4 = _run_cli(["compare", "--demo", "--format", "md", "--lang", "zh"], today=self.today)
        self.assertEqual((rc3, rc4, err3, err4), (0, 0, "", ""))
        self.assertEqual(out_markdown, out_md)

        # --json == --format json, and --json --format json succeeds
        rc5, out_j1, err5 = _run_cli(["compare", "--demo", "--by", "tool", "--json"], today=self.today)
        rc6, out_j2, err6 = _run_cli(["compare", "--demo", "--by", "tool", "--format", "json"], today=self.today)
        rc7, out_j3, err7 = _run_cli(["compare", "--demo", "--by", "tool", "--json", "--format", "json"], today=self.today)
        self.assertEqual((rc5, rc6, rc7, err5, err6, err7), (0, 0, 0, "", "", ""))
        p1, p2, p3 = json.loads(out_j1), json.loads(out_j2), json.loads(out_j3)
        self.assertEqual(p1, p2)
        self.assertEqual(p2, p3)
        self.assertEqual(p1["by"], "tool")
        self.assertNotIn("NaN", out_j1)
        self.assertNotIn("Infinity", out_j1)

        # --json with non-json --format conflicts (either flag order) -> exit 2 EN & ZH
        for fmt in ("csv", "table", "term", "md", "markdown"):
            for argv in (
                ["compare", "--demo", "--json", "--format", fmt],
                ["compare", "--demo", "--format", fmt, "--json"],
            ):
                for lang, marker in (("en", "--json cannot be combined"), ("zh", "--json 不能与")):
                    with self.subTest(argv=argv, lang=lang):
                        rc, out, err = _run_cli(argv + ["--lang", lang], today=self.today)
                        self.assertEqual(rc, 2)
                        self.assertEqual(out, "")
                        self.assertEqual(len(err.strip().splitlines()), 1)
                        self.assertIn(marker, err)

    def test_markdown_by_tool_escaping_bilingual_and_unpriced(self):
        weird_model = "evil\\|model`name\ninjected"
        recs = [
            _make_record(ts="2026-12-23T09:00:00Z", source="claude", model="glm-5.4", inp=200_000, out=50_000),
            _make_record(ts="2026-12-23T10:00:00Z", source="opencode", model="glm-5.3-flash", inp=200_000, out=50_000),
            _make_record(ts="2026-12-23T11:00:00Z", source="qwen", model=weird_model, inp=100_000, out=10_000),
        ]
        report = compare_cli.build_compare(recs, by="tool", period="week", today=self.today, tz_name="UTC")
        md_en = compare_cli.format_markdown(report, lang="en")
        self.assertIn("\\\\\\|", md_en)
        self.assertIn("\\`", md_en)
        self.assertNotIn("name\ninjected", md_en)
        self.assertIn("unpriced", md_en)
        self.assertIn("**OpenCode**", md_en)
        self.assertIn("full (best value)", md_en)

        md_zh = compare_cli.format_markdown(report, lang="zh")
        self.assertIn("工具横向对比", md_zh)
        self.assertIn("待定价", md_zh)
        self.assertIn("完整（性价比最优）", md_zh)

    def test_csv_rfc4180_and_formula_injection_protection(self):
        # 1. --by model CSV with negative delta numeric values & formula-like model names
        formula_models = [
            "glm-5.3-flash",
            "=SUM(A1:A2)",
            "+cmd|' /C calc'!A0",
            "-1+1",
            "@SUM(1+1)",
            "\t=1+1",
            "\r=1+1",
            "  =1+1",
            "\x00=1+1",
            "\tplain",
            "\rplain",
            'comma, "quote"\nnewline',
        ]
        rec = _make_record(ts="2026-12-23T09:00:00Z", model="glm-5.4", inp=1_000_000, out=200_000)
        model_report = compare_cli.build_compare(
            [rec], by="model", models=formula_models, period="day", today=self.today, tz_name="UTC",
        )
        csv_model = compare_cli.format_csv(model_report)
        self.assertFalse(csv_model.startswith("\ufeff"))
        self.assertIn("\r\n", csv_model)
        parsed_model = list(csv.reader(io.StringIO(csv_model, newline="")))
        self.assertEqual(
            parsed_model[0],
            [
                "model", "vendor", "known", "rate_source", "complete",
                "missing_parts", "simulated_cost_usd", "delta_usd",
                "delta_pct", "cheapest_complete",
            ],
        )
        rows_by_key = {row[0]: row for row in parsed_model[1:]}
        for payload in ("=SUM(A1:A2)", "+cmd|' /C calc'!A0", "-1+1", "@SUM(1+1)", "\t=1+1", "\r=1+1", "  =1+1", "\tplain", "\rplain"):
            with self.subTest(payload=payload):
                self.assertIn("'" + payload, rows_by_key)
        self.assertIn("'=1+1", rows_by_key)  # NUL stripped before formula check
        self.assertIn('comma, "quote"\nnewline', rows_by_key)

        # Negative numeric delta stays unprefixed numeric!
        flash_row = rows_by_key["glm-5.3-flash"]
        self.assertTrue(flash_row[7].startswith("-"), flash_row[7])
        self.assertFalse(flash_row[7].startswith("'"))
        self.assertTrue(flash_row[8].startswith("-"), flash_row[8])
        # Unknown model has empty numeric columns (never "$0.00" or "0")
        unk_row = rows_by_key["'=SUM(A1:A2)"]
        self.assertEqual(unk_row[6], "")
        self.assertEqual(unk_row[7], "")
        self.assertEqual(unk_row[8], "")

        # 2. --by tool CSV with formula-like top_model & source label
        tool_recs = [
            _make_record(ts="2026-12-23T09:00:00Z", source="=evil", model="@bad_model", inp=100_000),
            _make_record(ts="2026-12-23T10:00:00Z", source="claude", model="glm-5.3-flash", inp=100_000),
        ]
        tool_report = compare_cli.build_compare(tool_recs, by="tool", period="day", today=self.today, tz_name="UTC")
        csv_tool = compare_cli.format_csv(tool_report)
        self.assertFalse(csv_tool.startswith("\ufeff"))
        self.assertIn("\r\n", csv_tool)
        parsed_tool = list(csv.reader(io.StringIO(csv_tool, newline="")))
        self.assertEqual(
            parsed_tool[0],
            [
                "source", "label", "calls", "priced_calls", "unpriced_calls",
                "input_tokens", "output_tokens", "cache_read_tokens",
                "cache_write_tokens", "reasoning_tokens", "total_tokens",
                "priced_tokens", "unpriced_tokens", "cache_hit_rate",
                "pricing_status", "cost_usd", "cost_per_1m_tokens",
                "cost_per_call", "tokens_per_call", "top_model", "best_value",
            ],
        )
        t_by_src = {r[0]: r for r in parsed_tool[1:]}
        self.assertIn("'=evil", t_by_src)
        evil_row = t_by_src["'=evil"]
        self.assertEqual(evil_row[1], "'=evil")
        self.assertEqual(evil_row[14], "unpriced")
        self.assertEqual(evil_row[15], "")
        self.assertEqual(evil_row[16], "")
        self.assertEqual(evil_row[17], "")
        self.assertEqual(evil_row[19], "'@bad_model")

        # Via CLI stdout
        rc, out, err = _run_cli(["compare", "--demo", "--by", "tool", "--format", "csv"], today=self.today)
        self.assertEqual(rc, 0, err)
        self.assertEqual(err, "")
        self.assertFalse(out.startswith("\ufeff"))
        self.assertTrue(out.endswith("\r\n"))
        self.assertFalse(out.endswith("\r\n\n"))

    def test_by_tool_and_csv_cp1252_privacy_and_help(self):
        rec = _make_record(
            ts="2026-12-23T10:00:00Z",
            source="claude",
            model="claude-sonnet-5.5",
            inp=50_000,
            out=10_000,
            cwd="/synthetic/bob/secret-repo",
            session="secret-session-xyz",
            prompt="SUPER_SECRET_PROMPT_123",
        )
        for fmt in ("table", "term", "markdown", "md", "json", "csv"):
            for lang in ("en", "zh"):
                with self.subTest(fmt=fmt, lang=lang):
                    rc, out, err = _run_cli(
                        ["compare", "--by", "tool", "--format", fmt, "--lang", lang],
                        records_loader=lambda **_kw: [rec],
                        today=self.today,
                    )
                    self.assertEqual(rc, 0, err)
                    if lang == "en":
                        out.encode("cp1252")
                    for canary in ("secret-repo", "/synthetic/bob", "secret-session-xyz", "SUPER_SECRET_PROMPT_123"):
                        self.assertNotIn(canary, out)

        with mock.patch.object(socket, "create_connection", side_effect=AssertionError("network forbidden")), \
             mock.patch.object(urllib.request, "urlopen", side_effect=AssertionError("network forbidden")):
            rc, out, err = _run_cli(["compare", "--demo", "--by", "tool", "--format", "table"], today=self.today)
        self.assertEqual(rc, 0, err)
        self.assertIn("Tool comparison", out)

        # Help advertises new flags in EN and ZH
        for lang in ("en", "zh"):
            rc, out, err = _run_cli(["compare", "--help", "--lang", lang])
            self.assertEqual(rc, 0, err)
            for token in ("--by", "--json", "table", "markdown", "csv", "rate", "calls", "tokens"):
                self.assertIn(token, out)


class CompareHybridRoutingTests(unittest.TestCase):
    def setUp(self):
        self.today = date(2026, 12, 23)
        self.orig_tz = config.TZ

    def tearDown(self):
        config.set_timezone(getattr(self.orig_tz, "key", "UTC"))

    def test_route_exact_decimal_math_with_cache_buckets_and_lightness_order(self):
        # glm-5.4:       [1.40, 4.40, 0.26, 0, 4.40]
        # glm-5.3-flash: [0.15, 0.50, 0.03, 0, 0.50]
        # Lightness order: (output asc, total asc, model asc, ts asc)
        # Call A: out=10k, total=110k -> lightest (candidate)
        # Call B: out=20k, total=70k  -> 2nd lightest (candidate at ratio=0.5, 4*0.5=2)
        # Call C: out=20k, total=120k -> 3rd (same output as B, larger total -> kept flagship)
        # Call D: out=50k, total=200k -> heaviest (kept flagship)
        call_a = _make_record(
            ts="2026-12-23T12:00:00Z", model="glm-5.4",
            inp=50_000, out=10_000, cache_read=40_000, cache_write=5_000, reasoning=5_000,
        )
        call_b = _make_record(
            ts="2026-12-23T11:00:00Z", model="glm-5.4",
            inp=20_000, out=20_000, cache_read=20_000, cache_write=5_000, reasoning=5_000,
        )
        call_c = _make_record(
            ts="2026-12-23T10:00:00Z", model="glm-5.4",
            inp=50_000, out=20_000, cache_read=40_000, cache_write=5_000, reasoning=5_000,
        )
        call_d = _make_record(
            ts="2026-12-23T09:00:00Z", model="claude-opus-5.5",
            inp=100_000, out=50_000, cache_read=40_000, cache_write=10_000, reasoning=0,
        )

        def _cost(parts, rates):
            return sum(Decimal(p) * Decimal(r) for p, r in zip(parts, rates)) / Decimal(1_000_000)

        glm54 = ["1.40", "4.40", "0.26", "0", "4.40"]
        flash = ["0.15", "0.50", "0.03", "0", "0.50"]
        opus55 = ["4", "20", "0.20", "5", "0"]

        a_parts = [50_000, 10_000, 40_000, 5_000, 5_000]
        b_parts = [20_000, 20_000, 20_000, 5_000, 5_000]
        c_parts = [50_000, 20_000, 40_000, 5_000, 5_000]
        d_parts = [100_000, 50_000, 40_000, 10_000, 0]

        expected_base = _cost(a_parts, glm54) + _cost(b_parts, glm54) + _cost(c_parts, glm54) + _cost(d_parts, opus55)
        expected_hyb = _cost(a_parts, flash) + _cost(b_parts, flash) + _cost(c_parts, glm54) + _cost(d_parts, opus55)
        expected_sav = expected_base - expected_hyb
        expected_pct = round(float(expected_sav / expected_base * Decimal(100)), 1)

        report = compare_cli.build_compare(
            [call_d, call_c, call_a, call_b],
            route="glm-5.3-flash",
            ratio="0.5",
            today=self.today,
            tz_name="UTC",
        )
        self.assertEqual(report["by"], "route")
        self.assertEqual(report["schema"], compare_cli.COMPARE_SCHEMA)
        rt = report["routing"]
        self.assertEqual(rt["target_model"], "glm-5.3-flash")
        self.assertEqual(rt["ratio"], 0.5)
        self.assertEqual(rt["ratio_pct"], 50.0)
        self.assertEqual(rt["total_priced_calls"], 4)
        self.assertEqual(rt["candidate_light_calls"], 2)
        self.assertEqual(rt["routed_calls"], 2)
        self.assertEqual(rt["kept_flagship_calls"], 2)
        self.assertEqual(rt["already_cheaper_or_same"], 0)
        self.assertEqual(rt["skipped_missing_rate_calls"], 0)
        self.assertEqual(rt["target_missing_parts"], [])
        self.assertEqual(rt["unpriced_calls"], 0)
        self.assertEqual(rt["unpriced_tokens"], 0)
        self.assertAlmostEqual(rt["baseline_cost_usd"], float(expected_base), places=6)
        self.assertAlmostEqual(rt["hybrid_cost_usd"], float(expected_hyb), places=6)
        self.assertAlmostEqual(rt["savings_usd"], float(expected_sav), places=6)
        self.assertEqual(rt["savings_pct"], expected_pct)

        # Breakdown sorted by largest savings first: glm-5.4 then claude-opus-5.5
        self.assertEqual([m["model"] for m in report["models"]], ["glm-5.4", "claude-opus-5.5"])
        self.assertEqual(report["models"][0]["routed_calls"], 2)
        self.assertEqual(report["models"][0]["kept_calls"], 1)
        self.assertEqual(report["models"][1]["routed_calls"], 0)
        self.assertEqual(report["models"][1]["kept_calls"], 1)

        # --top 1 slices breakdown while preserving exact top-level totals
        r_top1 = compare_cli.build_compare(
            [call_d, call_c, call_a, call_b],
            route="glm-5.3-flash",
            ratio=0.5,
            top=1,
            today=self.today,
            tz_name="UTC",
        )
        self.assertEqual(len(r_top1["models"]), 1)
        self.assertEqual(r_top1["models"][0]["model"], "glm-5.4")
        self.assertAlmostEqual(r_top1["routing"]["savings_usd"], float(expected_sav), places=6)

        # --sort name sorts breakdown alphabetically
        r_name = compare_cli.build_compare(
            [call_d, call_c, call_a, call_b],
            route="glm-5.3-flash",
            ratio=0.5,
            sort="name",
            today=self.today,
            tz_name="UTC",
        )
        self.assertEqual([m["model"] for m in r_name["models"]], ["claude-opus-5.5", "glm-5.4"])

        # N=1 with ratio=0.1 clamps candidate_light_calls to at least 1
        r_one = compare_cli.build_compare(
            [call_a],
            route="glm-5.3-flash",
            ratio="0.1",
            today=self.today,
            tz_name="UTC",
        )
        self.assertEqual(r_one["routing"]["candidate_light_calls"], 1)
        self.assertEqual(r_one["routing"]["routed_calls"], 1)

    def test_route_smart_never_increases_cost_when_target_more_expensive(self):
        cheap_rec = _make_record(
            ts="2026-12-23T10:00:00Z", model="glm-5.3-flash",
            inp=100_000, out=20_000, cache_read=50_000, cache_write=0, reasoning=10_000,
        )
        same_rec = _make_record(
            ts="2026-12-23T11:00:00Z", model="glm-5.4",
            inp=100_000, out=30_000, cache_read=50_000, cache_write=0, reasoning=10_000,
        )
        report = compare_cli.build_compare(
            [cheap_rec, same_rec],
            route="glm-5.4",
            ratio="0.9",
            today=self.today,
            tz_name="UTC",
        )
        rt = report["routing"]
        self.assertEqual(rt["candidate_light_calls"], 2)
        self.assertEqual(rt["routed_calls"], 0)
        self.assertEqual(rt["kept_flagship_calls"], 2)
        self.assertEqual(rt["already_cheaper_or_same"], 2)
        self.assertEqual(rt["savings_usd"], 0.0)
        self.assertEqual(rt["savings_pct"], 0.0)
        self.assertEqual(rt["baseline_cost_usd"], rt["hybrid_cost_usd"])

        term_en = compare_cli.format_terminal(report, lang="en")
        term_en.encode("cp1252")
        self.assertIn("No savings:", term_en)
        self.assertIn("$0.00", term_en)
        term_zh = compare_cli.format_terminal(report, lang="zh")
        self.assertIn("无可节省金额", term_zh)

    def test_route_missing_target_rate_bucket_honesty(self):
        # claude-haiku-5.5 has reasoning=None; never assume $0 for non-zero reasoning!
        rs_rec = _make_record(
            ts="2026-12-23T09:00:00Z", model="gemini-4-neon",
            inp=100_000, out=10_000, cache_read=20_000, cache_write=0, reasoning=25_000,
        )
        no_rs_rec = _make_record(
            ts="2026-12-23T10:00:00Z", model="claude-opus-5.5",
            inp=100_000, out=20_000, cache_read=20_000, cache_write=10_000, reasoning=0,
        )
        # All candidates missing target rate -> 0 routed, $0 saved
        r_only = compare_cli.build_compare(
            [rs_rec], route="claude-haiku-5.5", ratio="0.5", today=self.today, tz_name="UTC",
        )
        self.assertEqual(r_only["routing"]["routed_calls"], 0)
        self.assertEqual(r_only["routing"]["skipped_missing_rate_calls"], 1)
        self.assertEqual(r_only["routing"]["target_missing_parts"], ["reasoning"])
        self.assertEqual(r_only["routing"]["savings_usd"], 0.0)
        self.assertIn("lacks rates for: reasoning", compare_cli.format_terminal(r_only, lang="en"))
        self.assertIn("缺少以下费率项", compare_cli.format_terminal(r_only, lang="zh"))

        # Mixed: rs_rec skipped honestly, no_rs_rec routed cleanly
        r_mix = compare_cli.build_compare(
            [rs_rec, no_rs_rec], route="claude-haiku-5.5", ratio="0.9", today=self.today, tz_name="UTC",
        )
        self.assertEqual(r_mix["routing"]["candidate_light_calls"], 2)
        self.assertEqual(r_mix["routing"]["routed_calls"], 1)
        self.assertEqual(r_mix["routing"]["skipped_missing_rate_calls"], 1)
        self.assertEqual(r_mix["routing"]["target_missing_parts"], ["reasoning"])
        self.assertGreater(r_mix["routing"]["savings_usd"], 0.0)
        self.assertIn("Note: 1 candidate call(s) kept", compare_cli.format_terminal(r_mix, lang="en"))
        self.assertIn("提示：1 条候选调用已保留", compare_cli.format_terminal(r_mix, lang="zh"))

    def test_route_mixed_priced_and_unpriced_and_zero_calls(self):
        priced = _make_record(
            ts="2026-12-23T09:00:00Z", model="glm-5.4",
            inp=100_000, out=20_000, cache_read=50_000, cache_write=0, reasoning=0,
        )
        unpriced = _make_record(
            ts="2026-12-23T10:00:00Z", model="my-private-local-ft",
            inp=300_000, out=100_000,
        )
        r_mix = compare_cli.build_compare(
            [priced, unpriced], route="glm-5.3-flash", ratio="0.5", today=self.today, tz_name="UTC",
        )
        rt = r_mix["routing"]
        self.assertEqual(rt["total_priced_calls"], 1)
        self.assertEqual(rt["routed_calls"], 1)
        self.assertEqual(rt["unpriced_calls"], 1)
        self.assertEqual(rt["unpriced_tokens"], 400_000)
        self.assertIn("Excluded: 1 unpriced call(s) (400,000 tokens)", compare_cli.format_terminal(r_mix, lang="en"))
        self.assertIn("已排除：1 条未定价调用", compare_cli.format_terminal(r_mix, lang="zh"))

        # Only unpriced records -> never fabricate $0 baseline
        r_unp = compare_cli.build_compare(
            [unpriced], route="glm-5.3-flash", ratio="0.5", today=self.today, tz_name="UTC",
        )
        self.assertIsNone(r_unp["workload"]["actual_cost_usd"])
        self.assertEqual(r_unp["routing"]["total_priced_calls"], 0)
        self.assertEqual(r_unp["routing"]["routed_calls"], 0)
        self.assertEqual(r_unp["routing"]["unpriced_calls"], 1)
        self.assertIsNone(r_unp["routing"]["savings_pct"])
        self.assertIn("No priced calls", compare_cli.format_terminal(r_unp, lang="en"))
        self.assertIn("没有可用于模拟路由的已定价调用", compare_cli.format_terminal(r_unp, lang="zh"))

        # Zero records
        r_empty = compare_cli.build_compare(
            [], route="glm-5.3-flash", ratio="0.5", today=self.today, tz_name="UTC",
        )
        self.assertEqual(r_empty["workload"]["requests"], 0)
        self.assertEqual(r_empty["routing"]["total_priced_calls"], 0)
        self.assertEqual(r_empty["routing"]["candidate_light_calls"], 0)
        self.assertEqual(r_empty["routing"]["routed_calls"], 0)
        self.assertEqual(r_empty["routing"]["savings_usd"], 0.0)
        self.assertIsNone(r_empty["routing"]["savings_pct"])
        self.assertEqual(len(list(csv.reader(io.StringIO(compare_cli.format_csv(r_empty), newline="")))), 1)

    def test_route_since_until_source_and_demo_filters(self):
        recs = [
            _make_record(ts="2026-12-20T10:00:00Z", source="claude", model="claude-opus-5.5", inp=50_000, out=10_000),
            _make_record(ts="2026-12-22T20:00:00Z", source="codex", model="gpt-6.2-sol", inp=50_000, out=20_000),
            _make_record(ts="2026-12-23T10:00:00Z", source="claude", model="claude-sonnet-5.5", inp=50_000, out=30_000),
        ]
        # --since/--until window in UTC excludes 2026-12-20
        rc, out, err = _run_cli(
            [
                "compare", "--route", "claude-haiku-5.5", "--ratio", "0.5",
                "--since", "2026-12-22", "--until", "2026-12-23",
                "--source", "codex", "--timezone", "UTC", "--json",
            ],
            records_loader=lambda **_kw: recs,
            today=self.today,
        )
        self.assertEqual(rc, 0, err)
        payload = json.loads(out)
        self.assertEqual(payload["period"], "custom")
        self.assertEqual(payload["days"], 2)
        self.assertEqual(payload["routing"]["total_priced_calls"], 1)
        self.assertEqual(payload["sources_filter"], ["codex"])

        # Same record 2026-12-22T20:00:00Z lands on 2026-12-23 in Asia/Shanghai
        rc_sh, out_sh, err_sh = _run_cli(
            [
                "compare", "--route", "claude-haiku-5.5", "--ratio", "0.5",
                "--since", "2026-12-23", "--until", "2026-12-23",
                "--timezone", "Asia/Shanghai", "--json",
            ],
            records_loader=lambda **_kw: recs,
            today=self.today,
        )
        self.assertEqual(rc_sh, 0, err_sh)
        self.assertEqual(json.loads(out_sh)["routing"]["total_priced_calls"], 2)

        # Single-sided --until with 0 matches must NOT invert period_start > period_end
        rc_u0, out_u0, err_u0 = _run_cli(
            [
                "compare", "--demo", "--route", "claude-haiku-5.5",
                "--until", "2026-01-01", "--timezone", "UTC", "--json",
            ],
            today=self.today,
        )
        self.assertEqual(rc_u0, 0, err_u0)
        p_u0 = json.loads(out_u0)
        self.assertEqual(p_u0["period_start"], "2026-01-01")
        self.assertEqual(p_u0["period_end"], "2026-01-01")
        self.assertEqual(p_u0["days"], 1)
        self.assertNotIn("all history", compare_cli.format_terminal(p_u0, lang="en"))

        # Single-sided --since keeps days consistent with displayed interval
        rc_s1, out_s1, err_s1 = _run_cli(
            [
                "compare", "--demo", "--route", "claude-haiku-5.5",
                "--since", "2026-01-01", "--timezone", "UTC", "--json",
            ],
            today=self.today,
        )
        self.assertEqual(rc_s1, 0, err_s1)
        p_s1 = json.loads(out_s1)
        self.assertEqual(p_s1["period_start"], "2026-01-01")
        self.assertEqual(p_s1["period_end"], "2026-12-23")
        self.assertEqual(p_s1["days"], (date(2026, 12, 23) - date(2026, 1, 1)).days + 1)

        # --demo never reads logs or network
        with mock.patch.object(readers, "read_all", side_effect=AssertionError("must not read logs")), \
             mock.patch.object(sources, "resolve", side_effect=AssertionError("must not resolve sources")), \
             mock.patch.object(socket, "create_connection", side_effect=AssertionError("network forbidden")), \
             mock.patch.object(urllib.request, "urlopen", side_effect=AssertionError("network forbidden")):
            rc_d, out_d, err_d = _run_cli(
                ["compare", "--demo", "--route", "claude-haiku-5.5", "--ratio", "0.5", "--format", "json"],
                today=self.today,
            )
        self.assertEqual(rc_d, 0, err_d)
        demo_data = json.loads(out_d)
        self.assertTrue(demo_data["demo"])
        self.assertEqual(demo_data["routing"]["routed_calls"], 2)
        self.assertGreater(demo_data["routing"]["savings_usd"], 0.0)

    def test_route_bad_inputs_and_conflicts_single_line_exit_2_en_and_zh(self):
        cases = [
            (["compare", "--route", "nonexistent-model-xyz"], "no pricing data", "缺少定价数据"),
            (["compare", "--route", "bad\nmodel\rname"], "no pricing data", "缺少定价数据"),
            (["compare", "--route", ""], "invalid value for --route", "--route"),
            (["compare", "--route", "   "], "invalid value for --route", "--route"),
            (["compare", "--route"], "missing value for --route", "缺少参数值"),
            (["compare", "--ratio"], "missing value for --ratio", "缺少参数值"),
            (["compare", "--ratio", "0.5"], "--ratio requires --route", "--ratio 必须与"),
            (["compare", "--by", "tool", "--route", "glm-5.3-flash"], "cannot be combined with --by tool", "不能与 --by tool"),
            (["compare", "--route", "glm-5.3-flash", "--by", "tool"], "cannot be combined with --by tool", "不能与 --by tool"),
            (["compare", "--route", "glm-5.3-flash", "--ratio", "0.05"], "invalid value for --ratio", "--ratio"),
            (["compare", "--route", "glm-5.3-flash", "--ratio", "0.95"], "invalid value for --ratio", "--ratio"),
            (["compare", "--route", "glm-5.3-flash", "--ratio", "0"], "invalid value for --ratio", "--ratio"),
            (["compare", "--route", "glm-5.3-flash", "--ratio", "1"], "invalid value for --ratio", "--ratio"),
            (["compare", "--route", "glm-5.3-flash", "--ratio", "-0.5"], "invalid value for --ratio", "--ratio"),
            (["compare", "--route", "glm-5.3-flash", "--ratio", "NaN"], "invalid value for --ratio", "--ratio"),
            (["compare", "--route", "glm-5.3-flash", "--ratio", "nan"], "invalid value for --ratio", "--ratio"),
            (["compare", "--route", "glm-5.3-flash", "--ratio", "Inf"], "invalid value for --ratio", "--ratio"),
            (["compare", "--route", "glm-5.3-flash", "--ratio", "-inf"], "invalid value for --ratio", "--ratio"),
            (["compare", "--route", "glm-5.3-flash", "--ratio", "Infinity"], "invalid value for --ratio", "--ratio"),
            (["compare", "--route", "glm-5.3-flash", "--ratio", "abc"], "invalid value for --ratio", "--ratio"),
            (["compare", "--route", "glm-5.3-flash", "--ratio", "0.5_0"], "invalid value for --ratio", "--ratio"),
            (["compare", "--route", "glm-5.3-flash", "--ratio", "０.５"], "invalid value for --ratio", "--ratio"),
            (["compare", "--route", "glm-5.3-flash", "--ratio", " 0.5 "], "invalid value for --ratio", "--ratio"),
            (["compare", "--route", "glm-5.3-flash", "--sort", "rate"], "--by model", "--by model"),
            (["compare", "--since", "not-a-date", "--demo"], "invalid value for --since", "--since"),
            (["compare", "--until", "2026-02-30", "--demo"], "invalid value for --until", "--until"),
            (["compare", "--since", "2026-12-25", "--until", "2026-12-20", "--demo"], "cannot be after --until", "不能晚于"),
            (["compare", "--demo", "--route", "glm-5.3-flash", "--json", "--format", "csv"], "--json cannot be combined", "--json 不能与"),
        ]
        for argv, en_sub, zh_sub in cases:
            for lang, sub in (("en", en_sub), ("zh", zh_sub)):
                with self.subTest(argv=argv, lang=lang):
                    full_argv = ["compare", "--lang", lang] + argv[1:]
                    rc, out, err = _run_cli(full_argv, today=self.today)
                    self.assertEqual(rc, 2)
                    self.assertEqual(out, "")
                    self.assertEqual(len(err.strip().splitlines()), 1)
                    self.assertIn(sub, err)

        # Boundary ratios 0.1 and 0.9 succeed
        for good_ratio in ("0.1", "0.9"):
            rc, _out, err = _run_cli(
                ["compare", "--demo", "--route", "glm-5.3-flash", "--ratio", good_ratio, "--json"],
                today=self.today,
            )
            self.assertEqual(rc, 0, err)

        # Direct API guards
        rec = _make_record(ts="2026-12-23T10:00:00Z", model="glm-5.4", inp=1000, out=1000)
        with self.assertRaises(ValueError):
            compare_cli.build_compare([rec], route="nonexistent-model-xyz", today=self.today, tz_name="UTC")
        with self.assertRaises(ValueError):
            compare_cli.build_compare([rec], route="  ", today=self.today, tz_name="UTC")
        with self.assertRaises(ValueError):
            compare_cli.build_compare([rec], by="tool", route="glm-5.3-flash", today=self.today, tz_name="UTC")
        with self.assertRaises(ValueError):
            compare_cli.build_compare([rec], ratio="0.5", today=self.today, tz_name="UTC")
        for bad_ratio in (0.05, 0.95, float("nan"), float("inf"), True, False, "bad"):
            with self.subTest(bad_ratio=bad_ratio), self.assertRaises(ValueError):
                compare_cli.build_compare([rec], route="glm-5.3-flash", ratio=bad_ratio, today=self.today, tz_name="UTC")

    def test_route_formats_escaping_csv_formula_privacy_cp1252_and_help(self):
        # Test hostile model names in Markdown escaping & CSV formula protection
        evil_orig = "=SUM(A1)|`bad`\nmodel"
        evil_target = "@evil_target"
        fake_rates = {
            evil_orig: [Decimal("10"), Decimal("50"), Decimal("1"), Decimal("0"), Decimal("50")],
            evil_target: [Decimal("0.1"), Decimal("0.5"), Decimal("0.01"), Decimal("0"), Decimal("0.5")],
        }
        rec = _make_record(
            ts="2026-12-23T10:00:00Z", model=evil_orig,
            inp=100_000, out=20_000,
            cwd="/synthetic/alice/secret-route-repo",
            session="secret-route-session",
            prompt="SECRET_ROUTE_PROMPT",
        )
        with mock.patch.object(outcomes, "_reference_rates", return_value=fake_rates), \
             mock.patch.object(outcomes, "_builtin_reference_rates", return_value=fake_rates):
            report = compare_cli.build_compare(
                [rec], route=evil_target, ratio="0.5", today=self.today, tz_name="UTC",
            )
        md_en = compare_cli.format_markdown(report, lang="en")
        self.assertIn("\\|", md_en)
        self.assertIn("\\`", md_en)
        self.assertNotIn("`bad`\nmodel", md_en)

        csv_out = compare_cli.format_csv(report)
        self.assertFalse(csv_out.startswith("\ufeff"))
        self.assertIn("\r\n", csv_out)
        parsed = list(csv.reader(io.StringIO(csv_out, newline="")))
        self.assertEqual(parsed[0][0], "model")
        self.assertTrue(parsed[1][0].startswith("'="))
        self.assertEqual(parsed[1][1], "'@evil_target")

        # All 4 formats + EN cp1252 + ZH + privacy canary on --demo / real loader
        for fmt in ("table", "term", "markdown", "md", "json", "csv"):
            for lang in ("en", "zh"):
                with self.subTest(fmt=fmt, lang=lang):
                    rc, out, err = _run_cli(
                        ["compare", "--route", "glm-5.3-flash", "--ratio", "0.5", "--format", fmt, "--lang", lang],
                        records_loader=lambda **_kw: [_make_record(
                            ts="2026-12-23T10:00:00Z", model="glm-5.4",
                            inp=50_000, out=10_000,
                            cwd="/synthetic/alice/secret-route-repo",
                            session="secret-route-session",
                            prompt="SECRET_ROUTE_PROMPT",
                        )],
                        today=self.today,
                    )
                    self.assertEqual(rc, 0, err)
                    if lang == "en":
                        out.encode("cp1252")
                    for canary in ("secret-route-repo", "/synthetic/alice", "secret-route-session", "SECRET_ROUTE_PROMPT"):
                        self.assertNotIn(canary, out)
                    if fmt == "json":
                        self.assertNotIn("NaN", out)
                        self.assertNotIn("Infinity", out)

        # table == term, markdown == md, --json == --format json
        rc1, t1, _ = _run_cli(["compare", "--demo", "--route", "claude-haiku-5.5", "--format", "table"], today=self.today)
        rc2, t2, _ = _run_cli(["compare", "--demo", "--route", "claude-haiku-5.5", "--format", "term"], today=self.today)
        self.assertEqual((rc1, rc2, t1), (0, 0, t2))
        rc3, m1, _ = _run_cli(["compare", "--demo", "--route", "claude-haiku-5.5", "--format", "markdown"], today=self.today)
        rc4, m2, _ = _run_cli(["compare", "--demo", "--route", "claude-haiku-5.5", "--format", "md"], today=self.today)
        self.assertEqual((rc3, rc4, m1), (0, 0, m2))
        rc5, j1, _ = _run_cli(["compare", "--demo", "--route", "claude-haiku-5.5", "--json"], today=self.today)
        rc6, j2, _ = _run_cli(["compare", "--demo", "--route", "claude-haiku-5.5", "--format", "json"], today=self.today)
        self.assertEqual((rc5, rc6, json.loads(j1)), (0, 0, json.loads(j2)))

        # Help advertises --route, --ratio, --since, --until
        for lang in ("en", "zh"):
            rc, out, err = _run_cli(["compare", "--help", "--lang", lang])
            self.assertEqual(rc, 0, err)
            for token in ("--route", "--ratio", "--since", "--until"):
                self.assertIn(token, out)

        # Subprocess smoke test in UTF-8
        with tempfile.TemporaryDirectory() as tmp:
            env = os.environ.copy()
            env["HOME"] = tmp
            env["USERPROFILE"] = tmp
            env["PYTHONPATH"] = str(SRC)
            env["PYTHONIOENCODING"] = "utf-8"
            proc = subprocess.run(
                [sys.executable, "-m", "tokens_cli", "compare", "--demo", "--route", "claude-haiku-5.5", "--lang", "zh"],
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=30,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("混合路由省钱模拟", proc.stdout)
            self.assertIn("可节省", proc.stdout)


class CompareAutoOptimizerTests(unittest.TestCase):
    def setUp(self):
        self.today = date(2026, 12, 23)
        self.orig_tz = config.TZ

    def tearDown(self):
        config.set_timezone(getattr(self.orig_tz, "key", "UTC"))

    def test_optimize_exact_decimal_ranking_tie_break_and_free_filtering(self):
        # Controlled rate table covering:
        # - flagship-a (vendor alpha): expensive
        # - mid-b (vendor beta): medium savings
        # - cheap-a (vendor alpha): tied best savings with cheap-b (alpha comes before beta alphabetically)
        # - cheap-b (vendor beta): tied best savings with cheap-a
        # - free-zero (vendor alpha): all zeros -> MUST be skipped
        # - cache-only (vendor alpha): input=0, output=0, cache_read=0.01 -> MUST be skipped
        # - neg-bad (vendor alpha): negative rate -> MUST be skipped
        # - all-none (vendor alpha): all None -> MUST be skipped
        # - alpha/cheap-a (vendor alpha): identical first-party alias -> MUST be deduped
        fake_rates = {
            "flagship-a": [Decimal("10"), Decimal("40"), Decimal("1"), Decimal("2"), Decimal("40")],
            "mid-b": [Decimal("2"), Decimal("8"), Decimal("0.2"), Decimal("0.5"), Decimal("8")],
            "cheap-b": [Decimal("0.2"), Decimal("1"), Decimal("0.02"), Decimal("0.1"), Decimal("1")],
            "cheap-a": [Decimal("0.2"), Decimal("1"), Decimal("0.02"), Decimal("0.1"), Decimal("1")],
            "anthropic/cheap-a": [Decimal("0.2"), Decimal("1"), Decimal("0.02"), Decimal("0.1"), Decimal("1")],
            "free-zero": [Decimal("0"), Decimal("0"), Decimal("0"), Decimal("0"), Decimal("0")],
            "cache-only": [Decimal("0"), Decimal("0"), Decimal("0.01"), Decimal("0"), Decimal("0")],
            "neg-bad": [Decimal("-1"), Decimal("0.5"), Decimal("0"), Decimal("0"), Decimal("0")],
            "all-none": [None, None, None, None, None],
            "pricier-c": [Decimal("20"), Decimal("80"), Decimal("2"), Decimal("4"), Decimal("80")],
        }
        fake_entries = {
            "flagship-a": {"vendor": "anthropic"},
            "mid-b": {"vendor": "openai"},
            "cheap-a": {"vendor": "anthropic"},
            "anthropic/cheap-a": {"vendor": "anthropic"},
            "cheap-b": {"vendor": "openai"},
            "free-zero": {"vendor": "anthropic"},
            "cache-only": {"vendor": "anthropic"},
            "neg-bad": {"vendor": "anthropic"},
            "all-none": {"vendor": "anthropic"},
            "pricier-c": {"vendor": "google"},
        }
        recs = [
            _make_record(
                ts="2026-12-23T10:00:00Z", model="flagship-a",
                inp=200_000, out=20_000, cache_read=100_000, cache_write=10_000, reasoning=5_000,
            ),
            _make_record(
                ts="2026-12-23T11:00:00Z", model="flagship-a",
                inp=300_000, out=80_000, cache_read=200_000, cache_write=20_000, reasoning=10_000,
            ),
        ]

        def _cost(parts, r):
            return sum(Decimal(p) * rate for p, rate in zip(parts, r)) / Decimal(1_000_000)

        p1 = [200_000, 20_000, 100_000, 10_000, 5_000]
        p2 = [300_000, 80_000, 200_000, 20_000, 10_000]
        expected_base = _cost(p1, fake_rates["flagship-a"]) + _cost(p2, fake_rates["flagship-a"])
        expected_hyb_cheap = _cost(p1, fake_rates["cheap-a"]) + _cost(p2, fake_rates["flagship-a"])
        expected_sav_cheap = expected_base - expected_hyb_cheap
        expected_pct_cheap = round(float(expected_sav_cheap / expected_base * Decimal(100)), 1)

        with mock.patch.object(outcomes, "_reference_rates", return_value=fake_rates), \
             mock.patch.object(outcomes, "_builtin_reference_rates", return_value=fake_rates), \
             mock.patch.object(pricing_catalog, "builtin_reference_entries", return_value=fake_entries), \
             mock.patch.object(pricing_catalog, "load_catalog", return_value=None), \
             mock.patch.object(pricing_overrides, "to_decimal_rates", return_value={}):
            report = compare_cli.build_compare(
                recs, optimize=True, ratio="0.5", today=self.today, tz_name="UTC",
            )

        self.assertEqual(report["by"], "optimize")
        self.assertEqual(report["top"], 5)
        opt = report["optimization"]
        self.assertEqual(opt["dominant_vendor"], "anthropic")
        # Eligible: flagship-a, mid-b, cheap-a, cheap-b, pricier-c (5 total; free/cache-only/neg/none/alias excluded)
        self.assertEqual(opt["candidates_evaluated"], 5)
        self.assertEqual(opt["candidates_saving"], 3)
        self.assertEqual(opt["total_priced_calls"], 2)
        self.assertEqual(opt["candidate_light_calls"], 1)
        self.assertAlmostEqual(opt["baseline_cost_usd"], float(expected_base), places=6)
        self.assertEqual(opt["best_model"], "cheap-a")
        self.assertAlmostEqual(opt["best_savings_usd"], float(expected_sav_cheap), places=6)
        self.assertEqual(opt["best_savings_pct"], expected_pct_cheap)

        top_recs = report["recommendations"]
        self.assertEqual([r["model"] for r in top_recs], ["cheap-a", "cheap-b", "mid-b"])
        self.assertEqual([r["rank"] for r in top_recs], [1, 2, 3])
        self.assertAlmostEqual(top_recs[0]["hybrid_cost_usd"], float(expected_hyb_cheap), places=6)
        self.assertAlmostEqual(top_recs[0]["savings_usd"], float(expected_sav_cheap), places=6)
        self.assertEqual(top_recs[0]["routed_calls"], 1)
        self.assertEqual(top_recs[0]["kept_calls"], 1)

        # --top 2 slices recommendations while keeping full candidates_saving count
        with mock.patch.object(outcomes, "_reference_rates", return_value=fake_rates), \
             mock.patch.object(outcomes, "_builtin_reference_rates", return_value=fake_rates), \
             mock.patch.object(pricing_catalog, "builtin_reference_entries", return_value=fake_entries), \
             mock.patch.object(pricing_catalog, "load_catalog", return_value=None), \
             mock.patch.object(pricing_overrides, "to_decimal_rates", return_value={}):
            r_top2 = compare_cli.build_compare(
                recs, optimize=True, ratio=0.5, top=2, today=self.today, tz_name="UTC",
            )
        self.assertEqual([r["model"] for r in r_top2["recommendations"]], ["cheap-a", "cheap-b"])
        self.assertEqual(r_top2["top"], 2)
        self.assertEqual(r_top2["optimization"]["candidates_saving"], 3)

    def test_optimize_same_vendor_picks_dominant_by_spend_not_calls(self):
        fake_rates = {
            "opus-x": [Decimal("10"), Decimal("50"), Decimal("1"), Decimal("2"), None],
            "haiku-x": [Decimal("0.5"), Decimal("2"), Decimal("0.05"), Decimal("0.1"), None],
            "cheap-other": [Decimal("0.1"), Decimal("0.4"), Decimal("0.01"), Decimal("0.02"), None],
        }
        fake_entries = {
            "opus-x": {"vendor": "anthropic"},
            "haiku-x": {"vendor": "anthropic"},
            "cheap-other": {"vendor": "openai"},
        }
        # 1 expensive anthropic call > 3 tiny openai calls in spend!
        recs = [
            _make_record(ts="2026-12-23T09:00:00Z", model="opus-x", inp=500_000, out=100_000),
            _make_record(ts="2026-12-23T10:00:00Z", model="cheap-other", inp=1_000, out=500),
            _make_record(ts="2026-12-23T10:01:00Z", model="cheap-other", inp=1_000, out=500),
            _make_record(ts="2026-12-23T10:02:00Z", model="cheap-other", inp=1_000, out=500),
        ]
        with mock.patch.object(outcomes, "_reference_rates", return_value=fake_rates), \
             mock.patch.object(outcomes, "_builtin_reference_rates", return_value=fake_rates), \
             mock.patch.object(pricing_catalog, "builtin_reference_entries", return_value=fake_entries), \
             mock.patch.object(pricing_catalog, "load_catalog", return_value=None), \
             mock.patch.object(pricing_overrides, "to_decimal_rates", return_value={}):
            r_all = compare_cli.build_compare(recs, optimize=True, ratio="0.9", today=self.today, tz_name="UTC")
            r_same = compare_cli.build_compare(
                recs, optimize=True, same_vendor=True, ratio="0.9", today=self.today, tz_name="UTC",
            )
        self.assertEqual(r_all["optimization"]["dominant_vendor"], "anthropic")
        self.assertEqual(r_all["recommendations"][0]["model"], "cheap-other")
        self.assertEqual(r_same["optimization"]["dominant_vendor"], "anthropic")
        self.assertTrue(r_same["optimization"]["same_vendor"])
        self.assertEqual([r["model"] for r in r_same["recommendations"]], ["haiku-x"])
        self.assertEqual(r_same["optimization"]["candidates_evaluated"], 2)

        # --same-vendor with no vendor metadata -> honest empty message
        with mock.patch.object(outcomes, "_reference_rates", return_value=fake_rates), \
             mock.patch.object(outcomes, "_builtin_reference_rates", return_value=fake_rates), \
             mock.patch.object(pricing_catalog, "builtin_reference_entries", return_value={}), \
             mock.patch.object(pricing_catalog, "load_catalog", return_value=None), \
             mock.patch.object(pricing_overrides, "to_decimal_rates", return_value={}):
            r_nov = compare_cli.build_compare(
                recs, optimize=True, same_vendor=True, ratio="0.5", today=self.today, tz_name="UTC",
            )
        self.assertIsNone(r_nov["optimization"]["dominant_vendor"])
        self.assertEqual(r_nov["recommendations"], [])
        self.assertEqual(r_nov["optimization"]["candidates_evaluated"], 0)
        self.assertIn("vendor metadata", compare_cli.format_terminal(r_nov, lang="en"))
        self.assertIn("未找到包含厂商信息", compare_cli.format_terminal(r_nov, lang="zh"))

    def test_optimize_already_cheapest_honest_empty_and_missing_bucket_skip(self):
        fake_rates = {
            "flagship": [Decimal("10"), Decimal("40"), Decimal("1"), Decimal("2"), Decimal("40")],
            "cheapest-no-rs": [Decimal("0.05"), Decimal("0.2"), Decimal("0.01"), Decimal("0"), None],
            "budget-full": [Decimal("0.2"), Decimal("0.8"), Decimal("0.02"), Decimal("0"), Decimal("0.8")],
        }
        fake_entries = {
            "flagship": {"vendor": "alpha"},
            "cheapest-no-rs": {"vendor": "beta"},
            "budget-full": {"vendor": "gamma"},
        }
        # Only reasoning>0 call -> cheapest-no-rs must be skipped honestly; budget-full wins!
        rs_rec = _make_record(
            ts="2026-12-23T09:00:00Z", model="flagship",
            inp=100_000, out=20_000, cache_read=50_000, cache_write=10_000, reasoning=15_000,
        )
        with mock.patch.object(outcomes, "_reference_rates", return_value=fake_rates), \
             mock.patch.object(outcomes, "_builtin_reference_rates", return_value=fake_rates), \
             mock.patch.object(pricing_catalog, "builtin_reference_entries", return_value=fake_entries), \
             mock.patch.object(pricing_catalog, "load_catalog", return_value=None), \
             mock.patch.object(pricing_overrides, "to_decimal_rates", return_value={}):
            r_rs = compare_cli.build_compare([rs_rec], optimize=True, today=self.today, tz_name="UTC")
        self.assertEqual([r["model"] for r in r_rs["recommendations"]], ["budget-full"])

        # Already on budget-full (with reasoning>0) -> no cheaper valid candidate -> empty!
        already = _make_record(
            ts="2026-12-23T09:00:00Z", model="budget-full",
            inp=100_000, out=20_000, cache_read=50_000, cache_write=10_000, reasoning=15_000,
        )
        with mock.patch.object(outcomes, "_reference_rates", return_value=fake_rates), \
             mock.patch.object(outcomes, "_builtin_reference_rates", return_value=fake_rates), \
             mock.patch.object(pricing_catalog, "builtin_reference_entries", return_value=fake_entries), \
             mock.patch.object(pricing_catalog, "load_catalog", return_value=None), \
             mock.patch.object(pricing_overrides, "to_decimal_rates", return_value={}):
            r_opt = compare_cli.build_compare([already], optimize=True, today=self.today, tz_name="UTC")
        self.assertEqual(r_opt["recommendations"], [])
        self.assertIsNone(r_opt["optimization"]["best_model"])
        self.assertEqual(r_opt["optimization"]["best_savings_usd"], 0.0)
        self.assertEqual(r_opt["optimization"]["best_savings_pct"], 0.0)
        term_en = compare_cli.format_terminal(r_opt, lang="en")
        term_en.encode("cp1252")
        self.assertIn("Already using the most cost-effective priced models in catalog", term_en)
        self.assertIn("当前已使用目录中最具性价比的定价模型", compare_cli.format_terminal(r_opt, lang="zh"))
        self.assertIn("Already using the most cost-effective priced models in catalog", compare_cli.format_markdown(r_opt, lang="en"))
        self.assertEqual(len(list(csv.reader(io.StringIO(compare_cli.format_csv(r_opt), newline="")))), 1)

    def test_optimize_unpriced_and_zero_calls(self):
        priced = _make_record(ts="2026-12-23T09:00:00Z", model="glm-5.4", inp=100_000, out=20_000)
        unpriced = _make_record(ts="2026-12-23T10:00:00Z", model="private-unpriced-xyz", inp=500_000, out=100_000)
        r_mix = compare_cli.build_compare([priced, unpriced], optimize=True, today=self.today, tz_name="UTC")
        opt = r_mix["optimization"]
        self.assertEqual(opt["total_priced_calls"], 1)
        self.assertEqual(opt["unpriced_calls"], 1)
        self.assertEqual(opt["unpriced_tokens"], 600_000)
        self.assertGreater(len(r_mix["recommendations"]), 0)
        self.assertIn("Excluded: 1 unpriced call(s) (600,000 tokens)", compare_cli.format_terminal(r_mix, lang="en"))
        self.assertIn("已排除：1 条未定价调用", compare_cli.format_terminal(r_mix, lang="zh"))

        r_only_unp = compare_cli.build_compare([unpriced], optimize=True, today=self.today, tz_name="UTC")
        self.assertIsNone(r_only_unp["workload"]["actual_cost_usd"])
        self.assertEqual(r_only_unp["optimization"]["total_priced_calls"], 0)
        self.assertEqual(r_only_unp["recommendations"], [])
        self.assertIn("No priced calls", compare_cli.format_terminal(r_only_unp, lang="en"))
        self.assertIn("没有可用于模拟路由的已定价调用", compare_cli.format_terminal(r_only_unp, lang="zh"))

        r_empty = compare_cli.build_compare([], optimize=True, today=self.today, tz_name="UTC")
        self.assertEqual(r_empty["workload"]["requests"], 0)
        self.assertEqual(r_empty["optimization"]["candidates_evaluated"], 0)
        self.assertEqual(r_empty["recommendations"], [])
        self.assertEqual(len(list(csv.reader(io.StringIO(compare_cli.format_csv(r_empty), newline="")))), 1)
        self.assertIn("No usage records", compare_cli.format_terminal(r_empty, lang="en"))
        self.assertIn("没有用量记录", compare_cli.format_markdown(r_empty, lang="zh"))

    def test_optimize_conflict_matrix_single_line_exit_2_en_and_zh(self):
        cases = [
            (["compare", "--optimize", "--route", "glm-5.3-flash"], "cannot be combined with --route", "不能与 --route"),
            (["compare", "--route", "glm-5.3-flash", "--optimize"], "cannot be combined with --route", "不能与 --route"),
            (["compare", "--optimize", "--by", "tool"], "cannot be combined with --by tool", "不能与 --by tool"),
            (["compare", "--by", "tool", "--optimize"], "cannot be combined with --by tool", "不能与 --by tool"),
            (["compare", "--optimize", "--models", "glm-5.3-flash"], "cannot be combined with --models", "不能与 --models"),
            (["compare", "--models", "glm-5.3-flash", "--optimize"], "cannot be combined with --models", "不能与 --models"),
            (["compare", "--same-vendor"], "--same-vendor requires --optimize", "--same-vendor 必须与"),
            (["compare", "--same-vendor", "--route", "glm-5.3-flash"], "--same-vendor requires --optimize", "--same-vendor 必须与"),
            (["compare", "--route", "glm-5.3-flash", "--same-vendor"], "--same-vendor requires --optimize", "--same-vendor 必须与"),
            (["compare", "--same-vendor", "--by", "tool"], "--same-vendor requires --optimize", "--same-vendor 必须与"),
            (["compare", "--by", "tool", "--same-vendor"], "--same-vendor requires --optimize", "--same-vendor 必须与"),
            (["compare", "--ratio", "0.5"], "--ratio requires --route", "--ratio 必须与"),
            (["compare", "--optimize", "--ratio", "0.05"], "invalid value for --ratio", "--ratio"),
            (["compare", "--optimize", "--ratio", "0.95"], "invalid value for --ratio", "--ratio"),
            (["compare", "--optimize", "--ratio", "NaN"], "invalid value for --ratio", "--ratio"),
            (["compare", "--optimize", "--ratio", "Inf"], "invalid value for --ratio", "--ratio"),
            (["compare", "--optimize", "--sort", "rate"], "--by model", "--by model"),
            (["compare", "--optimize", "--top", "0"], "invalid value for --top", "--top"),
            (["compare", "--optimize", "--top", "51"], "invalid value for --top", "--top"),
            (["compare", "--demo", "--optimize", "--json", "--format", "csv"], "--json cannot be combined", "--json 不能与"),
        ]
        for argv, en_sub, zh_sub in cases:
            for lang, sub in (("en", en_sub), ("zh", zh_sub)):
                with self.subTest(argv=argv, lang=lang):
                    full_argv = ["compare", "--lang", lang] + argv[1:]
                    rc, out, err = _run_cli(full_argv, today=self.today)
                    self.assertEqual(rc, 2)
                    self.assertEqual(out, "")
                    self.assertEqual(len(err.strip().splitlines()), 1)
                    self.assertIn(sub, err)

        # Boundary ratios and top succeed with --optimize
        for extra in (["--ratio", "0.1"], ["--ratio", "0.9"], ["--top", "1"], ["--top", "50"]):
            rc, _out, err = _run_cli(["compare", "--demo", "--optimize"] + extra + ["--json"], today=self.today)
            self.assertEqual(rc, 0, err)

        # Direct API guards
        rec = _make_record(ts="2026-12-23T10:00:00Z", model="glm-5.4", inp=1000, out=1000)
        for kwargs in (
            {"same_vendor": True},
            {"optimize": True, "route": "glm-5.3-flash"},
            {"optimize": True, "by": "tool"},
            {"optimize": True, "models": ["glm-5.3-flash"]},
            {"optimize": "yes"},
            {"same_vendor": "yes"},
            {"optimize": True, "ratio": "0.05"},
            {"ratio": "0.5"},
        ):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                compare_cli.build_compare([rec], today=self.today, tz_name="UTC", **kwargs)

    def test_optimize_formats_escaping_csv_formula_privacy_demo_cp1252_and_help(self):
        # Hostile candidate model & vendor names for Markdown escaping and CSV formula protection
        evil_base = "base-expensive"
        evil_model = "=SUM(A1)|`bad`\nmodel"
        evil_vendor = "@evil|vendor`"
        fake_rates = {
            evil_base: [Decimal("10"), Decimal("40"), Decimal("1"), Decimal("2"), Decimal("40")],
            evil_model: [Decimal("0.1"), Decimal("0.5"), Decimal("0.01"), Decimal("0"), Decimal("0.5")],
        }
        fake_entries = {
            evil_base: {"vendor": "alpha"},
            evil_model: {"vendor": evil_vendor},
        }
        rec = _make_record(
            ts="2026-12-23T10:00:00Z", model=evil_base,
            inp=100_000, out=20_000,
            cwd="/synthetic/alice/secret-opt-repo",
            session="secret-opt-session",
            prompt="SECRET_OPT_PROMPT",
        )
        with mock.patch.object(outcomes, "_reference_rates", return_value=fake_rates), \
             mock.patch.object(outcomes, "_builtin_reference_rates", return_value=fake_rates), \
             mock.patch.object(pricing_catalog, "builtin_reference_entries", return_value=fake_entries), \
             mock.patch.object(pricing_catalog, "load_catalog", return_value=None), \
             mock.patch.object(pricing_overrides, "to_decimal_rates", return_value={}):
            report = compare_cli.build_compare([rec], optimize=True, today=self.today, tz_name="UTC")

        md_en = compare_cli.format_markdown(report, lang="en")
        self.assertIn("\\|", md_en)
        self.assertIn("\\`", md_en)
        self.assertNotIn("`bad`\nmodel", md_en)

        csv_out = compare_cli.format_csv(report)
        self.assertFalse(csv_out.startswith("\ufeff"))
        self.assertIn("\r\n", csv_out)
        parsed = list(csv.reader(io.StringIO(csv_out, newline="")))
        self.assertEqual(parsed[0][0], "rank")
        self.assertEqual(parsed[0][1], "model")
        self.assertEqual(parsed[0][2], "vendor")
        self.assertTrue(parsed[1][1].startswith("'="))
        self.assertTrue(parsed[1][2].startswith("'@"))

        # --demo with zero log read & zero network guard across all formats & EN/ZH
        with mock.patch.object(readers, "read_all", side_effect=AssertionError("must not read logs")), \
             mock.patch.object(sources, "resolve", side_effect=AssertionError("must not resolve sources")), \
             mock.patch.object(socket, "create_connection", side_effect=AssertionError("network forbidden")), \
             mock.patch.object(urllib.request, "urlopen", side_effect=AssertionError("network forbidden")):
            for fmt in ("table", "term", "markdown", "md", "json", "csv"):
                for lang in ("en", "zh"):
                    with self.subTest(fmt=fmt, lang=lang):
                        rc, out, err = _run_cli(
                            ["compare", "--demo", "--optimize", "--format", fmt, "--lang", lang],
                            today=self.today,
                        )
                        self.assertEqual(rc, 0, err)
                        if lang == "en":
                            out.encode("cp1252")
                        if fmt == "json":
                            self.assertNotIn("NaN", out)
                            self.assertNotIn("Infinity", out)
                            data = json.loads(out)
                            self.assertTrue(data["demo"])
                            self.assertEqual(data["by"], "optimize")
                            self.assertGreater(len(data["recommendations"]), 0)

        # Privacy canary check with real records_loader
        for fmt in ("table", "markdown", "csv", "json"):
            rc, out, err = _run_cli(
                ["compare", "--optimize", "--same-vendor", "--format", fmt, "--lang", "en"],
                records_loader=lambda **_kw: [_make_record(
                    ts="2026-12-23T10:00:00Z", model="claude-opus-5.5",
                    inp=50_000, out=10_000,
                    cwd="/synthetic/alice/secret-opt-repo",
                    session="secret-opt-session",
                    prompt="SECRET_OPT_PROMPT",
                )],
                today=self.today,
            )
            self.assertEqual(rc, 0, err)
            out.encode("cp1252")
            for canary in ("secret-opt-repo", "/synthetic/alice", "secret-opt-session", "SECRET_OPT_PROMPT"):
                self.assertNotIn(canary, out)

        # table == term, markdown == md, --json == --format json
        rc1, t1, _ = _run_cli(["compare", "--demo", "--optimize", "--format", "table"], today=self.today)
        rc2, t2, _ = _run_cli(["compare", "--demo", "--optimize", "--format", "term"], today=self.today)
        self.assertEqual((rc1, rc2, t1), (0, 0, t2))
        rc3, m1, _ = _run_cli(["compare", "--demo", "--optimize", "--format", "markdown"], today=self.today)
        rc4, m2, _ = _run_cli(["compare", "--demo", "--optimize", "--format", "md"], today=self.today)
        self.assertEqual((rc3, rc4, m1), (0, 0, m2))
        rc5, j1, _ = _run_cli(["compare", "--demo", "--optimize", "--json"], today=self.today)
        rc6, j2, _ = _run_cli(["compare", "--demo", "--optimize", "--format", "json"], today=self.today)
        self.assertEqual((rc5, rc6, json.loads(j1)), (0, 0, json.loads(j2)))

        # --since/--until/--source filters work with --optimize
        rc_f, out_f, err_f = _run_cli(
            [
                "compare", "--demo", "--optimize", "--same-vendor",
                "--source", "claude", "--period", "month", "--json",
            ],
            today=self.today,
        )
        self.assertEqual(rc_f, 0, err_f)
        pf = json.loads(out_f)
        self.assertEqual(pf["sources_filter"], ["claude"])
        self.assertEqual(pf["optimization"]["dominant_vendor"], "anthropic")
        for row in pf["recommendations"]:
            self.assertEqual(row["vendor"], "anthropic")

        # Help advertises --optimize and --same-vendor in EN and ZH
        for lang in ("en", "zh"):
            rc, out, err = _run_cli(["compare", "--help", "--lang", lang])
            self.assertEqual(rc, 0, err)
            for token in ("--optimize", "--same-vendor", "--ratio"):
                self.assertIn(token, out)

        # Subprocess UTF-8 smoke test
        with tempfile.TemporaryDirectory() as tmp:
            env = os.environ.copy()
            env["HOME"] = tmp
            env["USERPROFILE"] = tmp
            env["PYTHONPATH"] = str(SRC)
            env["PYTHONIOENCODING"] = "utf-8"
            proc = subprocess.run(
                [sys.executable, "-m", "tokens_cli", "compare", "--demo", "--optimize", "--same-vendor", "--lang", "zh"],
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=30,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("自动混合路由优化器", proc.stdout)
            self.assertIn("最佳方案", proc.stdout)


class ComparePlanRoiTests(unittest.TestCase):
    def setUp(self):
        self.today = date(2026, 12, 23)
        self.orig_tz = config.TZ

    def tearDown(self):
        config.set_timezone(getattr(self.orig_tz, "key", "UTC"))

    def test_reference_plans_table_matches_spec(self):
        expected = {
            "claude": [
                ("Claude Pro", Decimal("20")),
                ("Claude Max 5x", Decimal("100")),
                ("Claude Max 20x", Decimal("200")),
            ],
            "codex": [
                ("ChatGPT Plus", Decimal("20")),
                ("ChatGPT Pro", Decimal("200")),
            ],
            "gemini": [
                ("Google AI Pro", Decimal("20")),
            ],
        }
        self.assertEqual(set(compare_cli.REFERENCE_PLANS.keys()), set(expected.keys()))
        for src, items in expected.items():
            self.assertEqual(list(compare_cli.REFERENCE_PLANS[src]), items)

    def test_exact_decimal_30d_normalization_and_verdict_boundaries(self):
        # glm-5.4 has exact rates: input=$1.40/1M, output=$4.40/1M.
        # 1M input = $1.40 -> 10M input = $14.00.
        def _rec_with_usd(usd_str: str, day: str = "2026-12-23", source: str = "claude"):
            # Use glm-5.4 input rate ($1.40/1M): pick exact tokens for desired USD.
            # Wait: compute tokens via Decimal so api_spend is exact.
            rate = Decimal("1.40")
            tokens = int((Decimal(usd_str) * Decimal(1_000_000)) / rate)
            assert Decimal(tokens) * rate / Decimal(1_000_000) == Decimal(usd_str), (usd_str, tokens)
            return _make_record(ts=f"{day}T10:00:00Z", model="glm-5.4", source=source, inp=tokens)

        # Window = 7 days, spend = $7.00 -> monthly equiv = 7 * 30 / 7 = $30.00.
        # Plan = $20 -> 1.5x, net +$10.00, subscription_wins.
        r_7d = compare_cli.build_compare(
            [_rec_with_usd("7.00", source="claude")],
            plan_roi=True,
            period="week",
            plans=["claude:Custom Pro=20"],
            today=self.today,
            tz_name="UTC",
        )
        self.assertEqual(r_7d["by"], "plan_roi")
        self.assertEqual(r_7d["days"], 7)
        row = r_7d["plans"][0]
        self.assertEqual(row["source"], "claude")
        self.assertEqual(row["api_spend_usd"], 7.0)
        self.assertEqual(row["monthly_equiv_api_usd"], 30.0)
        self.assertEqual(row["value_multiplier"], 1.5)
        self.assertEqual(row["net_savings_usd"], 10.0)
        self.assertEqual(row["verdict"], "subscription_wins")
        self.assertTrue(row["is_best_for_source"])
        self.assertFalse(row["reference"])

        # Exact threshold checks using 30-day window and $20 plan (exact USD multiples of $1.40).
        # 1) Exact 1.15x: spend = $23.00? Use custom plan price so spend=$14.00 is exact!
        # Actually: with spend = $14.00 over 30 days:
        #   - plan = $14 / 1.15 (not finite), instead use spend = $16.10 (= 1.15 * 14.00):
        #     16.10 / 1.40 = 11.5M tokens! Exact!
        r_win = compare_cli.build_compare(
            [_rec_with_usd("16.10")],
            plan_roi=True,
            period="month",
            plans=["EdgeWin=14"],
            today=self.today,
            tz_name="UTC",
        )
        self.assertEqual(r_win["plans"][0]["value_multiplier"], 1.15)
        self.assertEqual(r_win["plans"][0]["verdict"], "subscription_wins")

        # Just below 1.15x (exact Decimal, NOT rounded float):
        # plan = 14.0001 -> multiplier = 16.10 / 14.0001 = 1.14999178... -> breakeven
        r_just_under = compare_cli.build_compare(
            [_rec_with_usd("16.10")],
            plan_roi=True,
            period="month",
            plans=["EdgeJustUnder=14.0001"],
            today=self.today,
            tz_name="UTC",
        )
        self.assertEqual(r_just_under["plans"][0]["verdict"], "breakeven")

        # Exact 0.85x: spend = $11.90 (= 0.85 * 14.00 -> 8.5M tokens) -> api_cheaper
        r_lose = compare_cli.build_compare(
            [_rec_with_usd("11.90")],
            plan_roi=True,
            period="month",
            plans=["EdgeLose=14"],
            today=self.today,
            tz_name="UTC",
        )
        self.assertEqual(r_lose["plans"][0]["value_multiplier"], 0.85)
        self.assertEqual(r_lose["plans"][0]["verdict"], "api_cheaper")

        # Just above 0.85x: plan = 13.9999 -> multiplier = 11.90 / 13.9999 = 0.85000607... -> breakeven
        r_just_over = compare_cli.build_compare(
            [_rec_with_usd("11.90")],
            plan_roi=True,
            period="month",
            plans=["EdgeJustOver=13.9999"],
            today=self.today,
            tz_name="UTC",
        )
        self.assertEqual(r_just_over["plans"][0]["verdict"], "breakeven")

        # Custom --since/--until window of 10 days: $7.00 -> 7*30/10 = $21.00/30d
        r_custom = compare_cli.build_compare(
            [_rec_with_usd("7.00", day="2026-12-20")],
            plan_roi=True,
            since_override="2026-12-14",
            until_override="2026-12-23",
            plans=["Custom=20"],
            today=self.today,
            tz_name="UTC",
        )
        self.assertEqual(r_custom["period"], "custom")
        self.assertEqual(r_custom["plan_roi"]["window_days"], 10)
        self.assertEqual(r_custom["plans"][0]["monthly_equiv_api_usd"], 21.0)
        self.assertEqual(r_custom["plans"][0]["value_multiplier"], 1.05)
        self.assertEqual(r_custom["plans"][0]["verdict"], "breakeven")

        # --period all spanning 3 days (Dec 21..23): $14.00 -> 14*30/3 = $140.00/30d
        r_all = compare_cli.build_compare(
            [
                _rec_with_usd("7.00", day="2026-12-21"),
                _rec_with_usd("7.00", day="2026-12-23"),
            ],
            plan_roi=True,
            period="all",
            plans=["AllSpan=100"],
            today=self.today,
            tz_name="UTC",
        )
        self.assertEqual(r_all["plan_roi"]["window_days"], 3)
        self.assertEqual(r_all["plans"][0]["monthly_equiv_api_usd"], 140.0)
        self.assertEqual(r_all["plans"][0]["verdict"], "subscription_wins")

    def test_default_period_month_reference_matching_and_custom_override(self):
        # Default CLI --plan-roi uses --period month (unlike default week for other modes).
        rc, out, err = _run_cli(["compare", "--plan-roi", "--demo", "--json"], today=self.today)
        self.assertEqual(rc, 0, err)
        payload = json.loads(out)
        self.assertEqual(payload["by"], "plan_roi")
        self.assertEqual(payload["period"], "month")
        self.assertEqual(payload["plan_roi"]["window_days"], 30)
        self.assertFalse(payload["plan_roi"]["custom_plans"])
        self.assertEqual(payload["plan_roi"]["plans_evaluated"], 6)
        self.assertEqual(set(payload["plan_roi"]["sources_evaluated"]), {"claude", "codex", "gemini"})
        self.assertEqual(payload["plan_roi"]["sources_without_reference_plans"], ["opencode"])
        self.assertEqual(set(payload["best_plan_by_source"].keys()), {"claude", "codex", "gemini"})
        self.assertEqual(payload["best_plan_by_source"]["claude"]["name"], "Claude Pro")
        self.assertEqual(payload["best_plan_by_source"]["codex"]["name"], "ChatGPT Plus")
        self.assertEqual(payload["best_plan_by_source"]["gemini"]["name"], "Google AI Pro")
        self.assertTrue(all(r["reference"] for r in payload["plans"]))

        # Default mode remains week.
        rc_def, out_def, err_def = _run_cli(["compare", "--demo", "--json"], today=self.today)
        self.assertEqual(rc_def, 0, err_def)
        self.assertEqual(json.loads(out_def)["period"], "week")

        # Explicit --period week with --plan-roi overrides default month.
        rc_wk, out_wk, err_wk = _run_cli(
            ["compare", "--plan-roi", "--demo", "--period", "week", "--json"],
            today=self.today,
        )
        self.assertEqual(rc_wk, 0, err_wk)
        pwk = json.loads(out_wk)
        self.assertEqual(pwk["period"], "week")
        self.assertEqual(pwk["plan_roi"]["window_days"], 7)

        # Providing --plan evaluates ONLY specified plans (no reference plans mixed in).
        rc_c, out_c, err_c = _run_cli(
            [
                "compare", "--plan-roi", "--demo",
                "--plan", "All-in-One=50",
                "--plan", "CLAUDE:Team=30",
                "--plan", "claude:Team=30",  # exact duplicate deduped
                "--json",
            ],
            today=self.today,
        )
        self.assertEqual(rc_c, 0, err_c)
        pc = json.loads(out_c)
        self.assertTrue(pc["plan_roi"]["custom_plans"])
        self.assertEqual(pc["plan_roi"]["plans_evaluated"], 2)
        self.assertEqual(pc["plan_roi"]["sources_without_reference_plans"], [])
        self.assertTrue(all(not r["reference"] for r in pc["plans"]))
        by_src = {r["source"]: r for r in pc["plans"]}
        self.assertEqual(set(by_src.keys()), {"all", "claude"})
        self.assertGreater(by_src["all"]["api_spend_usd"], by_src["claude"]["api_spend_usd"])

    def test_unpriced_and_empty_window_honesty(self):
        # Mixed priced + unpriced records.
        records = [
            _make_record(ts="2026-12-23T09:00:00Z", model="glm-5.4", source="claude", inp=1_000_000),
            _make_record(ts="2026-12-23T10:00:00Z", model="mystery-unpriced-x", source="claude", inp=500_000),
            _make_record(ts="2026-12-23T11:00:00Z", model="mystery-unpriced-y", source="codex", inp=200_000),
        ]
        report = compare_cli.build_compare(
            records,
            plan_roi=True,
            period="month",
            today=self.today,
            tz_name="UTC",
        )
        self.assertEqual(report["plan_roi"]["unpriced_calls"], 2)
        self.assertEqual(report["plan_roi"]["unpriced_tokens"], 700_000)

        claude_rows = [r for r in report["plans"] if r["source"] == "claude"]
        self.assertEqual(claude_rows[0]["unpriced_calls"], 1)
        self.assertEqual(claude_rows[0]["api_spend_usd"], 1.4)
        self.assertIsNotNone(claude_rows[0]["value_multiplier"])

        # Codex has ONLY unpriced calls -> must NOT pretend $0 / api_cheaper!
        codex_rows = [r for r in report["plans"] if r["source"] == "codex"]
        for r in codex_rows:
            self.assertEqual(r["verdict"], "unpriced")
            self.assertIsNone(r["api_spend_usd"])
            self.assertIsNone(r["monthly_equiv_api_usd"])
            self.assertIsNone(r["value_multiplier"])
            self.assertIsNone(r["net_savings_usd"])
            self.assertFalse(r["is_best_for_source"])
        self.assertIn("claude", report["best_plan_by_source"])
        self.assertNotIn("codex", report["best_plan_by_source"])

        term_en = compare_cli.format_terminal(report, lang="en")
        self.assertIn("unpriced", term_en)
        self.assertIn("Excluded: 2 unpriced call(s) (700,000 tokens)", term_en)
        term_zh = compare_cli.format_terminal(report, lang="zh")
        self.assertIn("待定价", term_zh)
        self.assertIn("已排除：2 条未定价调用（700,000 token）", term_zh)

        # Unpriced-only across whole window.
        r_unp = compare_cli.build_compare(
            [_make_record(ts="2026-12-23T10:00:00Z", model="mystery-only", source="claude", inp=500_000)],
            plan_roi=True,
            period="month",
            today=self.today,
            tz_name="UTC",
        )
        self.assertEqual(r_unp["best_plan_by_source"], {})
        self.assertIn("No priced API calls", compare_cli.format_terminal(r_unp, lang="en"))
        self.assertIn("没有可用于计算订阅 ROI", compare_cli.format_terminal(r_unp, lang="zh"))

        # Empty window without --plan.
        r_empty = compare_cli.build_compare([], plan_roi=True, period="month", today=self.today, tz_name="UTC")
        self.assertEqual(r_empty["plans"], [])
        self.assertEqual(r_empty["best_plan_by_source"], {})
        self.assertIn("No usage records", compare_cli.format_terminal(r_empty, lang="en"))

        # Empty window with --plan and fixed 30d period -> 0 spend, api_cheaper.
        r_empty_plan = compare_cli.build_compare(
            [], plan_roi=True, period="month", plans=["Solo=20"], today=self.today, tz_name="UTC",
        )
        ep = r_empty_plan["plans"][0]
        self.assertEqual(ep["api_spend_usd"], 0.0)
        self.assertEqual(ep["monthly_equiv_api_usd"], 0.0)
        self.assertEqual(ep["value_multiplier"], 0.0)
        self.assertEqual(ep["net_savings_usd"], -20.0)
        self.assertEqual(ep["verdict"], "api_cheaper")

        # Empty window with --period all (window_days=0) -> no_data, no ZeroDivisionError.
        r_empty_all = compare_cli.build_compare(
            [], plan_roi=True, period="all", plans=["Solo=20"], today=self.today, tz_name="UTC",
        )
        ea = r_empty_all["plans"][0]
        self.assertEqual(r_empty_all["plan_roi"]["window_days"], 0)
        self.assertEqual(ea["verdict"], "no_data")
        self.assertIsNone(ea["value_multiplier"])
        self.assertIsNone(ea["monthly_equiv_api_usd"])

    def test_sort_and_top_preserve_best_plan_by_source(self):
        records = [
            _make_record(ts="2026-12-23T09:00:00Z", model="glm-5.4", source="claude", inp=20_000_000),  # $28
        ]
        r_top = compare_cli.build_compare(
            records,
            plan_roi=True,
            period="month",
            sort="name",
            top=1,
            today=self.today,
            tz_name="UTC",
        )
        # Alphabetical first is "Claude Max 20x", NOT the best ROI ("Claude Pro").
        self.assertEqual(len(r_top["plans"]), 1)
        self.assertEqual(r_top["plans"][0]["name"], "Claude Max 20x")
        self.assertFalse(r_top["plans"][0]["is_best_for_source"])
        # best_plan_by_source must still point to Claude Pro.
        self.assertEqual(r_top["best_plan_by_source"]["claude"]["name"], "Claude Pro")

        r_delta = compare_cli.build_compare(
            records, plan_roi=True, period="month", sort="delta", today=self.today, tz_name="UTC",
        )
        nets = [r["net_savings_usd"] for r in r_delta["plans"]]
        self.assertEqual(nets, sorted(nets, reverse=True))

    def test_plan_validation_and_conflicts_single_line_exit2(self):
        bad_specs = [
            "",
            "Pro",
            "Pro=",
            "=20",
            "   =20",
            "claude:=20",
            "claude:   =20",
            ":Pro=20",
            "bogus:Pro=20",
            "clau de:Pro=20",
            "Pro=0",
            "Pro=0.00",
            "Pro=-20",
            "Pro=+20",
            "Pro=NaN",
            "Pro=nan",
            "Pro=Inf",
            "Pro=inf",
            "Pro=-inf",
            "Pro=Infinity",
            "Pro=1e5",
            "Pro=1_000",
            "Pro=.5",
            "Pro=5.",
            "Pro= 20",
            "Pro=20 ",
            "Pro=1000001",
            "Pro=0.0000001",
            "Pro=２０",
            "Claude＝20",
            "ｃｌａｕｄｅ:Pro=20",
            "Pro=1０",
            "Pro\nBad=20",
            "Pro\rBad=20",
            "Pro\tBad=20",
            "Pro\x00Bad=20",
            "Pro\u2028Bad=20",
            "Pro\u200bBad=20",
            ("A" * 65) + "=20",
        ]
        for lang in ("en", "zh"):
            for spec in bad_specs:
                with self.subTest(lang=lang, spec=spec):
                    rc, out, err = _run_cli(
                        ["compare", "--plan-roi", "--demo", "--plan", spec, "--lang", lang],
                        today=self.today,
                    )
                    self.assertEqual(rc, 2)
                    self.assertEqual(out, "")
                    lines = [ln for ln in err.splitlines() if ln.strip()]
                    self.assertEqual(len(lines), 1, err)

        # --plan without --plan-roi and all conflict flags.
        conflict_argvs = [
            ["compare", "--demo", "--plan", "Pro=20"],
            ["compare", "--demo", "--plan-roi", "--route", "claude-haiku-5.5"],
            ["compare", "--demo", "--plan-roi", "--optimize"],
            ["compare", "--demo", "--plan-roi", "--same-vendor"],
            ["compare", "--demo", "--plan-roi", "--ratio", "0.5"],
            ["compare", "--demo", "--plan-roi", "--by", "tool"],
            ["compare", "--demo", "--plan-roi", "--models", "claude-opus-5.5"],
            ["compare", "--demo", "--plan-roi", "--sort", "tokens"],
            ["compare", "--demo", "--plan-roi", "--json", "--format", "table"],
        ]
        for lang in ("en", "zh"):
            for argv in conflict_argvs:
                with self.subTest(lang=lang, argv=argv):
                    rc, out, err = _run_cli(argv + ["--lang", lang], today=self.today)
                    self.assertEqual(rc, 2, (argv, err))
                    self.assertEqual(out, "")
                    lines = [ln for ln in err.splitlines() if ln.strip()]
                    self.assertEqual(len(lines), 1, err)

        # Programmatic build_compare enforces conflicts too.
        with self.assertRaises(ValueError):
            compare_cli.build_compare([], plans=["Pro=20"])
        with self.assertRaises(ValueError):
            compare_cli.build_compare([], plan_roi=True, route="claude-haiku-5.5")
        with self.assertRaises(ValueError):
            compare_cli.build_compare([], plan_roi=True, optimize=True)
        with self.assertRaises(ValueError):
            compare_cli.build_compare([], plan_roi=True, same_vendor=True)
        with self.assertRaises(ValueError):
            compare_cli.build_compare([], plan_roi=True, ratio="0.5")
        with self.assertRaises(ValueError):
            compare_cli.build_compare([], plan_roi=True, by="tool")
        with self.assertRaises(ValueError):
            compare_cli.build_compare([], plan_roi=True, models=["claude-opus-5.5"])
        with self.assertRaises(ValueError):
            compare_cli.build_compare([], plan_roi=True, plans=["Bad=NaN"])

    def test_formats_escaping_csv_formula_cp1252_privacy_tz_and_help(self):
        # Hostile plan names exercise Markdown escaping and CSV formula guard.
        records = [
            _make_record(
                ts="2026-12-22T23:00:00Z",
                model="glm-5.4",
                source="claude",
                inp=5_000_000,
                cwd="/secret/roi-path",
                session="roi-session-secret",
                prompt="ROI_PROMPT_CANARY",
            ),
        ]
        hostile_plans = [
            "+CMD|'/C calc'!A0=10",
            "claude:Pro|Tier`v1\\x=20",
        ]

        def _loader(sources=None, use_cache=True):
            return records

        # EN table cp1252 safety + disclaimer + privacy.
        rc_t, out_t, err_t = _run_cli(
            ["compare", "--plan-roi", "--format", "table", "--lang", "en",
             "--plan", hostile_plans[0], "--plan", hostile_plans[1]],
            records_loader=_loader,
            today=self.today,
        )
        self.assertEqual(rc_t, 0, err_t)
        out_t.encode("cp1252")
        self.assertIn("indicative USD/month list estimates", out_t)
        self.assertIn("rate-limit windows", out_t)
        for canary in ("/secret/roi-path", "roi-session-secret", "ROI_PROMPT_CANARY"):
            self.assertNotIn(canary, out_t)

        # table == term, markdown == md, --json == --format json.
        rc_term, out_term, _ = _run_cli(
            ["compare", "--plan-roi", "--demo", "--format", "term"], today=self.today,
        )
        rc_tbl, out_tbl, _ = _run_cli(
            ["compare", "--plan-roi", "--demo", "--format", "table"], today=self.today,
        )
        self.assertEqual((rc_term, rc_tbl, out_term), (0, 0, out_tbl))
        out_tbl.encode("cp1252")

        rc_md, out_md, err_md = _run_cli(
            ["compare", "--plan-roi", "--format", "markdown", "--lang", "en",
             "--plan", hostile_plans[0], "--plan", hostile_plans[1]],
            records_loader=_loader,
            today=self.today,
        )
        self.assertEqual(rc_md, 0, err_md)
        out_md.encode("cp1252")
        self.assertIn("Pro\\|Tier\\`v1\\\\x", out_md)
        self.assertIn("> Reference subscription prices", out_md)

        rc_md_alias, out_md_alias, _ = _run_cli(
            ["compare", "--plan-roi", "--demo", "--format", "md"], today=self.today,
        )
        rc_md_demo, out_md_demo, _ = _run_cli(
            ["compare", "--plan-roi", "--demo", "--format", "markdown"], today=self.today,
        )
        self.assertEqual((rc_md_alias, rc_md_demo, out_md_alias), (0, 0, out_md_demo))

        # CSV RFC 4180 + formula-injection neutralization.
        rc_csv, out_csv, err_csv = _run_cli(
            ["compare", "--plan-roi", "--format", "csv",
             "--plan", hostile_plans[0], "--plan", hostile_plans[1]],
            records_loader=_loader,
            today=self.today,
        )
        self.assertEqual(rc_csv, 0, err_csv)
        self.assertIn("\r\n", out_csv)
        parsed_csv = list(csv.DictReader(io.StringIO(out_csv)))
        self.assertEqual(len(parsed_csv), 2)
        plan_names = {row["plan"] for row in parsed_csv}
        self.assertIn("'+CMD|'/C calc'!A0", plan_names)
        for canary in ("/secret/roi-path", "roi-session-secret", "ROI_PROMPT_CANARY"):
            self.assertNotIn(canary, out_csv)

        # JSON allow_nan=False and alias equality.
        rc_j1, out_j1, _ = _run_cli(["compare", "--plan-roi", "--demo", "--json"], today=self.today)
        rc_j2, out_j2, _ = _run_cli(["compare", "--plan-roi", "--demo", "--format", "json"], today=self.today)
        self.assertEqual((rc_j1, rc_j2, json.loads(out_j1)), (0, 0, json.loads(out_j2)))

        # Timezone boundary: 2026-12-22T23:00:00Z is Dec 22 in UTC, Dec 23 in Asia/Shanghai.
        rc_u, out_u, err_u = _run_cli(
            ["compare", "--plan-roi", "--period", "day", "--timezone", "UTC", "--json"],
            records_loader=_loader,
            today=self.today,
        )
        rc_sh, out_sh, err_sh = _run_cli(
            ["compare", "--plan-roi", "--period", "day", "--timezone", "Asia/Shanghai", "--json"],
            records_loader=_loader,
            today=self.today,
        )
        self.assertEqual((rc_u, rc_sh), (0, 0), (err_u, err_sh))
        self.assertEqual(json.loads(out_u)["workload"]["requests"], 0)
        self.assertEqual(json.loads(out_sh)["workload"]["requests"], 1)

        # Help advertises --plan-roi and --plan in EN and ZH.
        for lang in ("en", "zh"):
            rc_h, out_h, err_h = _run_cli(["compare", "--help", "--lang", lang])
            self.assertEqual(rc_h, 0, err_h)
            self.assertIn("--plan-roi", out_h)
            self.assertIn("--plan", out_h)

        # Subprocess UTF-8 smoke test (ZH).
        with tempfile.TemporaryDirectory() as tmp:
            env = os.environ.copy()
            env["HOME"] = tmp
            env["USERPROFILE"] = tmp
            env["PYTHONPATH"] = str(SRC)
            env["PYTHONIOENCODING"] = "utf-8"
            proc = subprocess.run(
                [sys.executable, "-m", "tokens_cli", "compare", "--demo", "--plan-roi", "--lang", "zh"],
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=30,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("订阅制 vs API 回本 ROI", proc.stdout)
            self.assertIn("内置参考套餐价", proc.stdout)


class CompareTeamSeatsTests(unittest.TestCase):
    def setUp(self):
        self.today = date(2026, 12, 23)
        self.orig_tz = config.TZ

    def tearDown(self):
        config.set_timezone(getattr(self.orig_tz, "key", "UTC"))

    @staticmethod
    def _rec_with_usd(usd_str: str, day: str = "2026-12-23", source: str = "claude"):
        rate = Decimal("1.40")
        tokens = int((Decimal(usd_str) * Decimal(1_000_000)) / rate)
        assert Decimal(tokens) * rate / Decimal(1_000_000) == Decimal(usd_str), (usd_str, tokens)
        return _make_record(ts=f"{day}T10:00:00Z", model="glm-5.4", source=source, inp=tokens)

    def test_seats_one_is_byte_compatible_with_default_plan_roi(self):
        for fmt in ("table", "json", "markdown", "csv"):
            with self.subTest(fmt=fmt):
                rc_def, out_def, err_def = _run_cli(
                    ["compare", "--plan-roi", "--demo", "--format", fmt],
                    today=self.today,
                )
                rc_one, out_one, err_one = _run_cli(
                    ["compare", "--plan-roi", "--demo", "--seats", "1", "--format", fmt],
                    today=self.today,
                )
                self.assertEqual((rc_def, rc_one), (0, 0), (err_def, err_one))
                self.assertEqual(out_def, out_one)
                if fmt == "json":
                    payload = json.loads(out_one)
                    self.assertNotIn("seats", payload)
                    self.assertNotIn("team_summary", payload)
                    for row in payload["plans"]:
                        self.assertNotIn("team_monthly_api_usd", row)
                        self.assertNotIn("team_plan_monthly_usd", row)
                        self.assertNotIn("team_net_monthly_savings_usd", row)
                        self.assertNotIn("team_annual_savings_usd", row)
                elif fmt == "csv":
                    header = next(csv.reader(io.StringIO(out_one)))
                    self.assertNotIn("seats", header)
                    self.assertNotIn("team_annual_savings_usd", header)
                else:
                    self.assertNotIn("Team/yr", out_one)
                    self.assertNotIn("Seats:", out_one)

    def test_exact_decimal_team_scaling_and_annual_formula(self):
        # 7d window, $7.00 spend -> monthly equiv = $30.00/seat.
        # Plan = $20/seat -> net = +$10/seat, 1.5x, subscription_wins.
        # With 10 seats -> team API $300/mo, team plan $200/mo, team net +$100/mo, annual +$1,200/yr.
        r_single = compare_cli.build_compare(
            [self._rec_with_usd("7.00", source="claude")],
            plan_roi=True,
            period="week",
            plans=["claude:Custom Pro=20"],
            today=self.today,
            tz_name="UTC",
        )
        r_team = compare_cli.build_compare(
            [self._rec_with_usd("7.00", source="claude")],
            plan_roi=True,
            period="week",
            plans=["claude:Custom Pro=20"],
            seats=10,
            today=self.today,
            tz_name="UTC",
        )
        self.assertEqual(r_team["seats"], 10)
        row = r_team["plans"][0]
        self.assertEqual(row["value_multiplier"], r_single["plans"][0]["value_multiplier"])
        self.assertEqual(row["verdict"], r_single["plans"][0]["verdict"])
        self.assertEqual(row["team_monthly_api_usd"], 300.0)
        self.assertEqual(row["team_plan_monthly_usd"], 200.0)
        self.assertEqual(row["team_net_monthly_savings_usd"], 100.0)
        self.assertEqual(row["team_annual_savings_usd"], 1200.0)

        best = r_team["best_plan_by_source"]["claude"]
        self.assertEqual(best["team_monthly_api_usd"], 300.0)
        self.assertEqual(best["team_plan_monthly_usd"], 200.0)
        self.assertEqual(best["team_net_monthly_savings_usd"], 100.0)
        self.assertEqual(best["team_annual_savings_usd"], 1200.0)

        ts = r_team["team_summary"]
        self.assertEqual(ts["seats"], 10)
        self.assertEqual(ts["plan"], "Custom Pro")
        self.assertEqual(ts["source"], "claude")
        self.assertEqual(ts["verdict"], "subscription_wins")
        self.assertEqual(ts["team_monthly_api_usd"], 300.0)
        self.assertEqual(ts["team_plan_monthly_usd"], 200.0)
        self.assertEqual(ts["team_net_monthly_savings_usd"], 100.0)
        self.assertEqual(ts["team_annual_savings_usd"], 1200.0)
        self.assertEqual(ts["total_workload_team_monthly_api_usd"], 300.0)

        # Repeating-decimal precision check:
        # 9d custom window, $1.40 spend, 9 seats -> (1.40 * 30 * 9) / 9 = EXACTLY $42.00
        # (pre-rounding monthly_equiv 4.666667 * 9 would drift to 42.000003).
        r_repeat = compare_cli.build_compare(
            [self._rec_with_usd("1.40", day="2026-12-20")],
            plan_roi=True,
            since_override="2026-12-15",
            until_override="2026-12-23",
            plans=["Repeat=5"],
            seats=9,
            today=self.today,
            tz_name="UTC",
        )
        self.assertEqual(r_repeat["plan_roi"]["window_days"], 9)
        rr = r_repeat["plans"][0]
        self.assertEqual(rr["team_monthly_api_usd"], 42.0)
        self.assertEqual(rr["team_plan_monthly_usd"], 45.0)
        self.assertEqual(rr["team_net_monthly_savings_usd"], -3.0)
        self.assertEqual(rr["team_annual_savings_usd"], -36.0)
        self.assertEqual(rr["verdict"], "breakeven")

        # Upper boundary MAX_SEATS = 10000 + api_cheaper negative annual savings.
        r_max = compare_cli.build_compare(
            [self._rec_with_usd("14.00", source="claude")],
            plan_roi=True,
            period="month",
            plans=["Enterprise=20"],
            seats=10_000,
            today=self.today,
            tz_name="UTC",
        )
        rm = r_max["plans"][0]
        self.assertEqual(rm["verdict"], "api_cheaper")
        self.assertEqual(rm["team_monthly_api_usd"], 140_000.0)
        self.assertEqual(rm["team_plan_monthly_usd"], 200_000.0)
        self.assertEqual(rm["team_net_monthly_savings_usd"], -60_000.0)
        self.assertEqual(rm["team_annual_savings_usd"], -720_000.0)

    def test_unpriced_empty_and_top_slicing_honesty(self):
        # Mixed priced claude + unpriced-only codex.
        records = [
            _make_record(ts="2026-12-23T09:00:00Z", model="glm-5.4", source="claude", inp=20_000_000),  # $28
            _make_record(ts="2026-12-23T11:00:00Z", model="mystery-unpriced-z", source="codex", inp=200_000),
        ]
        r_mix = compare_cli.build_compare(
            records,
            plan_roi=True,
            period="month",
            seats=5,
            sort="name",
            top=1,
            today=self.today,
            tz_name="UTC",
        )
        # Alphabetical first is "ChatGPT Plus" (codex, unpriced) - must NOT pollute team_summary!
        self.assertEqual(len(r_mix["plans"]), 1)
        codex_row = r_mix["plans"][0]
        self.assertEqual(codex_row["source"], "codex")
        self.assertEqual(codex_row["verdict"], "unpriced")
        self.assertEqual(codex_row["team_plan_monthly_usd"], 100.0)
        self.assertIsNone(codex_row["team_monthly_api_usd"])
        self.assertIsNone(codex_row["team_net_monthly_savings_usd"])
        self.assertIsNone(codex_row["team_annual_savings_usd"])
        # team_summary still points to Claude Pro across ALL evaluated plans.
        self.assertEqual(r_mix["team_summary"]["source"], "claude")
        self.assertEqual(r_mix["team_summary"]["plan"], "Claude Pro")
        self.assertEqual(r_mix["team_summary"]["team_monthly_api_usd"], 140.0)
        self.assertEqual(r_mix["team_summary"]["team_plan_monthly_usd"], 100.0)
        self.assertEqual(r_mix["team_summary"]["team_net_monthly_savings_usd"], 40.0)
        self.assertEqual(r_mix["team_summary"]["team_annual_savings_usd"], 480.0)
        self.assertEqual(r_mix["team_summary"]["total_workload_team_monthly_api_usd"], 140.0)

        # Unpriced-only window -> no fake $0.00 team summary line.
        r_unp = compare_cli.build_compare(
            [_make_record(ts="2026-12-23T10:00:00Z", model="mystery-only", source="claude", inp=500_000)],
            plan_roi=True,
            period="month",
            seats=8,
            today=self.today,
            tz_name="UTC",
        )
        self.assertIsNone(r_unp["team_summary"]["plan"])
        self.assertIsNone(r_unp["team_summary"]["team_annual_savings_usd"])
        self.assertIsNone(r_unp["team_summary"]["total_workload_team_monthly_api_usd"])
        self.assertNotIn("Team (8 seats):", compare_cli.format_terminal(r_unp, lang="en"))
        self.assertNotIn("团队汇总", compare_cli.format_markdown(r_unp, lang="zh"))

        # Empty window with fixed 30d period and custom plan -> exact negative team cost.
        r_empty_month = compare_cli.build_compare(
            [], plan_roi=True, period="month", plans=["Solo=20"], seats=5,
            today=self.today, tz_name="UTC",
        )
        em = r_empty_month["plans"][0]
        self.assertEqual(em["team_monthly_api_usd"], 0.0)
        self.assertEqual(em["team_plan_monthly_usd"], 100.0)
        self.assertEqual(em["team_net_monthly_savings_usd"], -100.0)
        self.assertEqual(em["team_annual_savings_usd"], -1200.0)
        self.assertEqual(r_empty_month["team_summary"]["total_workload_team_monthly_api_usd"], 0.0)

        # Empty window with --period all (window_days=0) -> no_data, no ZeroDivisionError.
        r_empty_all = compare_cli.build_compare(
            [], plan_roi=True, period="all", plans=["Solo=20"], seats=5,
            today=self.today, tz_name="UTC",
        )
        ea = r_empty_all["plans"][0]
        self.assertEqual(ea["verdict"], "no_data")
        self.assertEqual(ea["team_plan_monthly_usd"], 100.0)
        self.assertIsNone(ea["team_monthly_api_usd"])
        self.assertIsNone(ea["team_net_monthly_savings_usd"])
        self.assertIsNone(ea["team_annual_savings_usd"])
        self.assertIsNone(r_empty_all["team_summary"]["plan"])

    def test_seats_validation_duplicates_conflicts_and_help(self):
        bad_seats = [
            "", "0", "00", "-1", "+5", "1.0", "2.5", "1e2", "1_000",
            "true", "False", " 5", "5 ", "10001", "５", "abc", "2\n3",
        ]
        for lang in ("en", "zh"):
            for raw in bad_seats:
                with self.subTest(lang=lang, seats=raw):
                    rc, out, err = _run_cli(
                        ["compare", "--plan-roi", "--demo", "--seats", raw, "--lang", lang],
                        today=self.today,
                    )
                    self.assertEqual(rc, 2)
                    self.assertEqual(out, "")
                    lines = [ln for ln in err.splitlines() if ln.strip()]
                    self.assertEqual(len(lines), 1, err)

        conflict_argvs = [
            ["compare", "--demo", "--seats", "1"],
            ["compare", "--demo", "--seats", "5"],
            ["compare", "--demo", "--seats=5"],
            ["compare", "--demo", "--plan-roi", "--seats"],
            ["compare", "--demo", "--plan-roi", "--seats", "2", "--seats", "3"],
            ["compare", "--demo", "--plan-roi", "--seats", "2", "--seats=2"],
            ["compare", "--demo", "--plan-roi", "--seats", "5", "--route", "claude-haiku-5.5"],
            ["compare", "--demo", "--plan-roi", "--seats", "5", "--optimize"],
            ["compare", "--demo", "--plan-roi", "--seats", "5", "--same-vendor"],
            ["compare", "--demo", "--plan-roi", "--seats", "5", "--ratio", "0.5"],
            ["compare", "--demo", "--plan-roi", "--seats", "5", "--by", "tool"],
            ["compare", "--demo", "--plan-roi", "--seats", "5", "--models", "claude-opus-5.5"],
            ["compare", "--demo", "--seats", "5", "--route", "claude-haiku-5.5"],
            ["compare", "--demo", "--seats", "5", "--optimize"],
            ["compare", "--demo", "--seats", "5", "--same-vendor"],
            ["compare", "--demo", "--seats", "5", "--ratio", "0.5"],
            ["compare", "--demo", "--seats", "5", "--by", "tool"],
            ["compare", "--demo", "--seats", "5", "--models", "claude-opus-5.5"],
        ]
        for lang in ("en", "zh"):
            for argv in conflict_argvs:
                with self.subTest(lang=lang, argv=argv):
                    rc, out, err = _run_cli(argv + ["--lang", lang], today=self.today)
                    self.assertEqual(rc, 2, (argv, err))
                    self.assertEqual(out, "")
                    lines = [ln for ln in err.splitlines() if ln.strip()]
                    self.assertEqual(len(lines), 1, err)

        # Programmatic validation.
        for bad_val in (0, -1, 10_001, True, False, 2.5, "5", None):
            with self.subTest(programmatic_seats=bad_val):
                with self.assertRaises(ValueError):
                    compare_cli.build_compare([], plan_roi=True, seats=bad_val)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            compare_cli.build_compare([], plan_roi=False, seats=5)

        # --help takes priority even with invalid --seats.
        for lang in ("en", "zh"):
            rc_h, out_h, err_h = _run_cli(["compare", "--seats", "bogus", "--help", "--lang", lang])
            self.assertEqual(rc_h, 0, err_h)
            self.assertIn("--seats", out_h)

    def test_formats_csv_formula_cp1252_privacy_tz_i18n_and_zh_smoke(self):
        # EN/ZH _TEXT keys and placeholders match exactly, and EN is pure ASCII.
        en_text = compare_cli._TEXT["en"]
        zh_text = compare_cli._TEXT["zh"]
        self.assertEqual(set(en_text.keys()), set(zh_text.keys()))
        placeholder_re = re.compile(r"\{([a-zA-Z_][a-zA-Z0-9_]*)\}")
        for key in en_text:
            self.assertEqual(
                set(placeholder_re.findall(en_text[key])),
                set(placeholder_re.findall(zh_text[key])),
                key,
            )
            if key != "dash":
                en_text[key].encode("ascii")

        records = [
            _make_record(
                ts="2026-12-22T23:00:00Z",
                model="glm-5.4",
                source="claude",
                inp=20_000_000,  # $28
                cwd="/secret/team-path",
                session="team-session-secret",
                prompt="TEAM_PROMPT_CANARY",
            ),
        ]
        hostile_plans = [
            "+CMD|'/C calc'!A0=10",
            "claude:Team|Pro`v1\\x=20",
        ]

        def _loader(sources=None, use_cache=True):
            return records

        # EN table: cp1252 safe, team summary line + Team/yr column, no canary leak.
        rc_t, out_t, err_t = _run_cli(
            ["compare", "--plan-roi", "--seats", "10", "--period", "month", "--format", "table",
             "--lang", "en", "--plan", hostile_plans[0], "--plan", hostile_plans[1]],
            records_loader=_loader,
            today=self.today,
        )
        self.assertEqual(rc_t, 0, err_t)
        out_t.encode("cp1252")
        self.assertIn("Seats:    10", out_t)
        self.assertIn("Team (10 seats):", out_t)
        self.assertIn("Team/yr", out_t)
        for canary in ("/secret/team-path", "team-session-secret", "TEAM_PROMPT_CANARY"):
            self.assertNotIn(canary, out_t)

        # EN markdown: cp1252 safe, escaped hostile plan name, Team/yr column.
        rc_md, out_md, err_md = _run_cli(
            ["compare", "--plan-roi", "--seats", "10", "--period", "month", "--format", "markdown",
             "--lang", "en", "--plan", hostile_plans[0], "--plan", hostile_plans[1]],
            records_loader=_loader,
            today=self.today,
        )
        self.assertEqual(rc_md, 0, err_md)
        out_md.encode("cp1252")
        self.assertIn("Team/yr", out_md)
        self.assertIn("Team\\|Pro\\`v1\\\\x", out_md)
        for canary in ("/secret/team-path", "team-session-secret", "TEAM_PROMPT_CANARY"):
            self.assertNotIn(canary, out_md)

        # CSV: RFC 4180 + formula guard + 5 team columns.
        rc_csv, out_csv, err_csv = _run_cli(
            ["compare", "--plan-roi", "--seats", "10", "--period", "month", "--format", "csv",
             "--plan", hostile_plans[0], "--plan", hostile_plans[1]],
            records_loader=_loader,
            today=self.today,
        )
        self.assertEqual(rc_csv, 0, err_csv)
        self.assertIn("\r\n", out_csv)
        parsed = list(csv.DictReader(io.StringIO(out_csv)))
        self.assertEqual(len(parsed), 2)
        self.assertEqual({r["plan"] for r in parsed}, {"'+CMD|'/C calc'!A0", "Team|Pro`v1\\x"})
        for r in parsed:
            self.assertEqual(r["seats"], "10")
            self.assertEqual(r["team_monthly_api_usd"], "280.0")
        self.assertEqual({r["plan"]: r["team_annual_savings_usd"] for r in parsed}["Team|Pro`v1\\x"], "960.0")
        for canary in ("/secret/team-path", "team-session-secret", "TEAM_PROMPT_CANARY"):
            self.assertNotIn(canary, out_csv)

        # JSON: allow_nan=False, --json == --format json.
        rc_j1, out_j1, err_j1 = _run_cli(
            ["compare", "--plan-roi", "--demo", "--seats", "10", "--json"], today=self.today,
        )
        rc_j2, out_j2, err_j2 = _run_cli(
            ["compare", "--plan-roi", "--demo", "--seats=10", "--format", "json"], today=self.today,
        )
        self.assertEqual((rc_j1, rc_j2), (0, 0), (err_j1, err_j2))
        j1 = json.loads(out_j1)
        j2 = json.loads(out_j2)
        self.assertEqual(j1, j2)
        self.assertEqual(j1["seats"], 10)
        self.assertEqual(j1["team_summary"]["seats"], 10)
        json.dumps(j1, allow_nan=False)

        # Timezone boundary.
        rc_u, out_u, err_u = _run_cli(
            ["compare", "--plan-roi", "--seats", "4", "--period", "day", "--timezone", "UTC", "--json"],
            records_loader=_loader,
            today=self.today,
        )
        rc_sh, out_sh, err_sh = _run_cli(
            ["compare", "--plan-roi", "--seats", "4", "--period", "day", "--timezone", "Asia/Shanghai", "--json"],
            records_loader=_loader,
            today=self.today,
        )
        self.assertEqual((rc_u, rc_sh), (0, 0), (err_u, err_sh))
        self.assertEqual(json.loads(out_u)["workload"]["requests"], 0)
        self.assertEqual(json.loads(out_sh)["workload"]["requests"], 1)

        # ZH subprocess UTF-8 smoke test.
        with tempfile.TemporaryDirectory() as tmp:
            env = os.environ.copy()
            env["HOME"] = tmp
            env["USERPROFILE"] = tmp
            env["PYTHONPATH"] = str(SRC)
            env["PYTHONIOENCODING"] = "utf-8"
            proc = subprocess.run(
                [sys.executable, "-m", "tokens_cli", "compare", "--demo", "--plan-roi", "--seats", "10", "--lang", "zh"],
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=30,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("席位：10 个", proc.stdout)
            self.assertIn("团队汇总（10 席位）", proc.stdout)
            self.assertIn("团队年省", proc.stdout)


class CompareBudgetFilterTests(unittest.TestCase):
    """``--under-usd LIMIT`` budget ceiling filter."""

    MODELS = ["glm-5.3-flash", "glm-5.4", "unknown-model-xyz"]

    def setUp(self):
        self.today = date(2026, 12, 23)
        self.orig_tz = config.TZ

    def tearDown(self):
        config.set_timezone(getattr(self.orig_tz, "key", "UTC"))

    def _records(self, inp=20_000_000):
        # glm-5.3-flash input $0.15/M -> $3.00 for 20M tokens; glm-5.4 $1.40/M -> $28.00.
        return [_make_record(ts="2026-12-23T10:00:00Z", model="glm-5.4", inp=inp)]

    def _build(self, **kwargs):
        kwargs.setdefault("models", self.MODELS)
        return compare_cli.build_compare(self._records(), today=self.today, tz_name="UTC", **kwargs)

    def test_absent_flag_is_byte_identical_and_adds_nothing(self):
        base = self._build()
        explicit_none = self._build(under_usd=None)
        self.assertEqual(base, explicit_none)
        self.assertNotIn("budget_filter", base)
        for row in base["models"]:
            self.assertNotIn("budget_headroom_usd", row)
            self.assertNotIn("budget_utilization_pct", row)
        for fmt in ("table", "json", "markdown", "csv"):
            with self.subTest(fmt=fmt):
                rc, out, err = _run_cli(["compare", "--demo", "--format", fmt], today=self.today)
                self.assertEqual(rc, 0, err)
                self.assertNotIn("budget", out.lower())
        self.assertEqual(
            compare_cli.format_csv(base).splitlines()[0],
            "model,vendor,known,rate_source,complete,missing_parts,simulated_cost_usd,"
            "delta_usd,delta_pct,cheapest_complete",
        )

    def test_exact_decimal_boundary_headroom_and_utilization(self):
        at_limit = self._build(under_usd="3")
        self.assertEqual([m["model"] for m in at_limit["models"]], ["glm-5.3-flash"])
        row = at_limit["models"][0]
        self.assertEqual(row["simulated_cost_usd"], 3.0)
        self.assertEqual(row["budget_headroom_usd"], 0.0)
        self.assertEqual(row["budget_utilization_pct"], 100.0)
        self.assertEqual(
            at_limit["budget_filter"],
            {"limit_usd": 3.0, "matched_count": 1, "excluded_count": 2},
        )
        self.assertEqual(at_limit["cheapest_complete"], "glm-5.3-flash")

        # One micro-dollar below: rounded display cost (3.0) would wrongly pass a
        # rounded comparison; the exact Decimal comparison must exclude it.
        just_under = self._build(under_usd="2.999999")
        self.assertEqual(just_under["models"], [])
        self.assertEqual(just_under["budget_filter"]["matched_count"], 0)
        self.assertEqual(just_under["budget_filter"]["excluded_count"], 3)
        self.assertIsNone(just_under["cheapest_complete"])

        # 20_000_003 tokens -> exact cost 3.00000045 (displays as 3.0) must NOT fit $3.
        over = compare_cli.build_compare(
            self._records(inp=20_000_003), models=self.MODELS, under_usd=Decimal("3"),
            today=self.today, tz_name="UTC",
        )
        self.assertEqual(over["models"], [])
        fits = compare_cli.build_compare(
            self._records(inp=20_000_003), models=self.MODELS, under_usd=Decimal("3.00000045"),
            today=self.today, tz_name="UTC",
        )
        self.assertEqual([m["model"] for m in fits["models"]], ["glm-5.3-flash"])

        both = self._build(under_usd=Decimal("28"))
        self.assertEqual([m["model"] for m in both["models"]], ["glm-5.3-flash", "glm-5.4"])
        by_name = {m["model"]: m for m in both["models"]}
        self.assertEqual(by_name["glm-5.3-flash"]["budget_headroom_usd"], 25.0)
        self.assertEqual(by_name["glm-5.3-flash"]["budget_utilization_pct"], 10.71)
        self.assertEqual(by_name["glm-5.4"]["budget_headroom_usd"], 0.0)
        self.assertEqual(by_name["glm-5.4"]["budget_utilization_pct"], 100.0)
        self.assertEqual(both["budget_filter"]["excluded_count"], 1)  # unknown model

    def test_filter_applies_before_top_and_follows_sort(self):
        models = ["glm-5.3-flash", "glm-5.4", "claude-haiku-5.5", "gpt-6-luna"]
        full = self._build(models=models)
        costs = {m["model"]: m["simulated_cost_usd"] for m in full["models"]}
        limit = Decimal("5")
        expected = [m for m in sorted(costs) if costs[m] <= 5]
        self.assertNotIn("glm-5.4", expected)
        self.assertGreaterEqual(len(expected), 2)

        top1 = self._build(models=models, under_usd=limit, top=1)
        self.assertEqual(len(top1["models"]), 1)
        # top applies AFTER filtering: the sole row is the cheapest in-budget model.
        self.assertEqual(top1["models"][0]["model"], full["models"][0]["model"])
        self.assertEqual(top1["budget_filter"]["matched_count"], len(expected))
        self.assertEqual(top1["budget_filter"]["excluded_count"], len(models) - len(expected))

        by_name = self._build(models=models, under_usd=limit, sort="name")
        self.assertEqual([m["model"] for m in by_name["models"]], expected)
        by_delta = self._build(models=models, under_usd=limit, sort="delta")
        self.assertEqual(
            sorted(m["model"] for m in by_delta["models"]), expected,
        )
        # top=1 with name sort skips over-budget models instead of showing them.
        name_top = self._build(models=models, under_usd=limit, sort="name", top=1)
        self.assertEqual(name_top["models"][0]["model"], expected[0])

    def test_empty_workload_and_unpriced_actual(self):
        report = compare_cli.build_compare(
            [], models=self.MODELS, under_usd="1", today=self.today, tz_name="UTC",
        )
        self.assertEqual(report["budget_filter"]["matched_count"], 2)
        for row in report["models"]:
            self.assertEqual(row["budget_headroom_usd"], 1.0)
            self.assertEqual(row["budget_utilization_pct"], 0.0)
        json.dumps(report, allow_nan=False)

    def test_no_match_is_honest_empty_table_exit_zero(self):
        for lang in ("en", "zh"):
            for fmt in ("table", "markdown", "csv", "json"):
                with self.subTest(lang=lang, fmt=fmt):
                    rc, out, err = _run_cli(
                        ["compare", "--demo", "--under-usd", "0.0001", "--format", fmt, "--lang", lang],
                        today=self.today,
                    )
                    self.assertEqual((rc, err), (0, ""))
                    if fmt == "json":
                        data = json.loads(out)
                        self.assertEqual(data["models"], [])
                        self.assertEqual(data["budget_filter"]["matched_count"], 0)
                        self.assertEqual(data["budget_filter"]["limit_usd"], 0.0001)
                        self.assertIsNone(data["cheapest_complete"])
                    elif fmt == "csv":
                        rows = list(csv.reader(io.StringIO(out)))
                        self.assertEqual(len(rows), 1)
                        self.assertEqual(rows[0][-2:], ["budget_headroom_usd", "budget_utilization_pct"])
                    else:
                        self.assertIn("$0.0001", out)
                        self.assertIn("--under-usd", out)
                        if lang == "en":
                            self.assertIn("No candidate model fits within the $0.0001 budget", out)
                            out.encode("cp1252")
                        else:
                            self.assertIn("预算", out)

    def test_output_formats_summary_line_and_csv_columns(self):
        rc, out, err = _run_cli(
            ["compare", "--demo", "--under-usd", "5", "--lang", "en"], today=self.today,
        )
        self.assertEqual(rc, 0, err)
        out.encode("cp1252")
        self.assertIn("Budget:   at most $5.00 (7 of 9 candidate model(s) within budget)", out)
        self.assertEqual(sum(1 for ln in out.splitlines() if ln.startswith("Budget:")), 1)

        rc, out_md, err = _run_cli(
            ["compare", "--demo", "--under-usd", "5", "--format", "md"], today=self.today,
        )
        self.assertEqual(rc, 0, err)
        out_md.encode("cp1252")
        self.assertIn("- Budget: at most $5.00 (7 of 9 candidate model(s) within budget)", out_md)

        rc, out_zh, err = _run_cli(
            ["compare", "--demo", "--under-usd=5", "--top", "2", "--lang", "zh"], today=self.today,
        )
        self.assertEqual(rc, 0, err)
        self.assertIn("预算：不超过 $5.00（9 个候选模型中 7 个符合）", out_zh)

        rc, out_csv, err = _run_cli(
            ["compare", "--demo", "--under-usd", "5", "--format", "csv"], today=self.today,
        )
        self.assertEqual(rc, 0, err)
        self.assertIn("\r\n", out_csv)
        parsed = list(csv.DictReader(io.StringIO(out_csv)))
        self.assertEqual(len(parsed), 7)
        for r in parsed:
            cost = Decimal(r["simulated_cost_usd"])
            self.assertLessEqual(cost, Decimal(5))
            self.assertAlmostEqual(float(r["budget_headroom_usd"]), float(5 - cost), places=6)
            self.assertAlmostEqual(float(r["budget_utilization_pct"]), float(cost / 5 * 100), places=1)

        rc, out_j, err = _run_cli(
            ["compare", "--demo", "--under-usd", "5", "--json", "--top", "3"], today=self.today,
        )
        self.assertEqual(rc, 0, err)
        data = json.loads(out_j)
        self.assertEqual(len(data["models"]), 3)
        self.assertEqual(data["budget_filter"], {"limit_usd": 5.0, "matched_count": 7, "excluded_count": 2})
        json.dumps(data, allow_nan=False)

    def test_csv_budget_columns_have_no_formula_injection_and_hostile_models_are_safe(self):
        hostile = "=CMD|'/C calc'!A0"
        report = compare_cli.build_compare(
            self._records(), models=["glm-5.3-flash", hostile], under_usd="10",
            today=self.today, tz_name="UTC",
        )
        out = compare_cli.format_csv(report)
        parsed = list(csv.DictReader(io.StringIO(out)))
        self.assertEqual([r["model"] for r in parsed], ["glm-5.3-flash"])
        self.assertEqual(parsed[0]["budget_headroom_usd"], "7.0")
        self.assertEqual(parsed[0]["budget_utilization_pct"], "30.0")
        for r in parsed:
            for value in r.values():
                self.assertFalse(value[:1] in ("=", "+", "@"), value)

    def test_validation_errors_are_single_line_en_and_zh(self):
        bad_values = [
            "", "0", "0.0", "00", "-0", "-1", "+1", "1e3", "1E3", "1_0", "NaN", "nan", "Inf", "-Inf",
            "Infinity", "abc", "true", "False", " 5", "5 ", "5.", ".5", "1,5", "$5", "５", "1.2.3",
            "1000000000.000001", "1000000001", "9" * 40, "2\n3", "0x10",
        ]
        for lang in ("en", "zh"):
            for raw in bad_values:
                with self.subTest(lang=lang, value=raw):
                    rc, out, err = _run_cli(
                        ["compare", "--demo", "--under-usd", raw, "--lang", lang], today=self.today,
                    )
                    self.assertEqual(rc, 2, (raw, err))
                    self.assertEqual(out, "")
                    lines = [ln for ln in err.splitlines() if ln.strip()]
                    self.assertEqual(len(lines), 1, err)
                    self.assertIn("--under-usd", lines[0])
        # Boundary values that must be accepted.
        for raw in ("0.000001", "1", "1000000000", "1000000000.00", "12.50"):
            with self.subTest(accepted=raw):
                rc, out, err = _run_cli(["compare", "--demo", "--under-usd", raw, "--json"], today=self.today)
                self.assertEqual(rc, 0, (raw, err))

        conflicts = [
            ["compare", "--demo", "--under-usd", "5", "--plan-roi"],
            ["compare", "--demo", "--under-usd", "5", "--by", "tool"],
            ["compare", "--demo", "--under-usd", "5", "--route", "claude-haiku-5.5"],
            ["compare", "--demo", "--under-usd", "5", "--optimize"],
            ["compare", "--demo", "--under-usd", "5", "--plan-roi", "--seats", "3"],
            ["compare", "--demo", "--under-usd", "5", "--duplicate"],
            ["compare", "--demo", "--under-usd", "5", "--under-usd", "5"],
            ["compare", "--demo", "--under-usd", "5", "--under-usd=6"],
            ["compare", "--demo", "--under-usd=5", "--under-usd", "5"],
            ["compare", "--demo", "--under-usd"],
            ["compare", "--demo", "--under-usd="],
        ]
        for lang in ("en", "zh"):
            for argv in conflicts:
                with self.subTest(lang=lang, argv=argv):
                    rc, out, err = _run_cli(argv + ["--lang", lang], today=self.today)
                    self.assertEqual(rc, 2, (argv, err))
                    self.assertEqual(out, "")
                    lines = [ln for ln in err.splitlines() if ln.strip()]
                    self.assertEqual(len(lines), 1, err)

    def test_programmatic_validation_and_conflicts_raise_value_error(self):
        for bad in (0, -1, 0.0, -0.0, True, False, "0", "-0", "abc", "1e3", float("nan"), float("inf"),
                    Decimal("NaN"), Decimal("Infinity"), Decimal("-0"), Decimal("0"),
                    1_000_000_001, Decimal("1000000000.01"), [], {}, b"5", "1000000001"):
            with self.subTest(bad=repr(bad)):
                with self.assertRaises(ValueError):
                    compare_cli.build_compare([], under_usd=bad, today=self.today, tz_name="UTC")
        for ok in (1, 1.5, "2.5", Decimal("0.000001"), 1_000_000_000):
            with self.subTest(ok=repr(ok)):
                report = compare_cli.build_compare([], under_usd=ok, today=self.today, tz_name="UTC")
                self.assertIn("budget_filter", report)
        for extra in ({"plan_roi": True}, {"by": "tool"}, {"route": "claude-haiku-5.5"}, {"optimize": True}):
            with self.subTest(extra=extra):
                with self.assertRaises(ValueError):
                    compare_cli.build_compare([], under_usd="5", today=self.today, tz_name="UTC", **extra)

    def test_help_takes_priority_and_documents_flag(self):
        for lang in ("en", "zh"):
            rc, out, err = _run_cli(["compare", "--under-usd", "bogus", "--help", "--lang", lang])
            self.assertEqual(rc, 0, err)
            self.assertIn("--under-usd LIMIT", out)
            rc, out, err = _run_cli(["compare", "--under-usd", "5", "--under-usd", "6", "--plan-roi", "-h"])
            self.assertEqual(rc, 0, err)

    def test_i18n_parity_for_budget_keys(self):
        en_text = compare_cli._TEXT["en"]
        zh_text = compare_cli._TEXT["zh"]
        self.assertEqual(set(en_text), set(zh_text))
        placeholder_re = re.compile(r"\{([a-zA-Z_][a-zA-Z0-9_]*)\}")
        keys = [k for k in en_text if "under_usd" in k or k.startswith("budget_")]
        self.assertGreaterEqual(len(keys), 9)
        for key in keys:
            self.assertEqual(
                set(placeholder_re.findall(en_text[key])),
                set(placeholder_re.findall(zh_text[key])),
                key,
            )
            en_text[key].encode("ascii")

    def test_timezone_does_not_change_budget_semantics(self):
        records = self._records()
        for tz_name in ("UTC", "Asia/Shanghai"):
            with self.subTest(tz=tz_name):
                report = compare_cli.build_compare(
                    records, models=self.MODELS, under_usd="3", period="all",
                    today=self.today, tz_name=tz_name,
                )
                self.assertEqual(report["budget_filter"]["matched_count"], 1)
                self.assertEqual(report["models"][0]["model"], "glm-5.3-flash")

    def test_help_does_not_import_heavy_stdlib_modules(self):
        import json
        import os
        import subprocess
        import sys
        import tempfile

        forbidden = ("urllib", "sqlite3", "subprocess", "logging", "http", "email", "shutil", "hashlib")
        src_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
        probe = (
            "import contextlib, io, json, sys\n"
            "import tokens_cli.cli as cli\n"
            "import tokens_cli.config\n"
            "before = set(sys.modules)\n"
            "with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):\n"
            "    try:\n"
            "        rc = cli.main(['compare', '--help'])\n"
            "    except SystemExit as exc:\n"
            "        rc = exc.code\n"
            "forbidden = sys.argv[1:]\n"
            "leaked = [m for m in forbidden if m in sys.modules and m not in before]\n"
            "print(json.dumps({'rc': rc, 'leaked': leaked}))\n"
        )
        with tempfile.TemporaryDirectory(prefix="tokens-compare-help-") as tmp:
            home = os.path.join(tmp, "home")
            os.makedirs(home)
            env = {
                "HOME": home,
                "USERPROFILE": home,
                "XDG_DATA_HOME": os.path.join(home, ".local", "share"),
                "XDG_CACHE_HOME": os.path.join(home, ".cache"),
                "PYTHONPATH": src_dir,
                "TZ": "UTC",
                "LANG": "C.UTF-8",
                "LC_ALL": "C.UTF-8",
                "PATH": "/usr/bin:/bin",
            }
            for hint in ("SystemRoot", "PATHEXT"):
                if hint in os.environ:
                    env[hint] = os.environ[hint]
            proc = subprocess.run(
                [sys.executable, "-c", probe, *forbidden],
                cwd=tmp,
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr[-800:])
            payload = json.loads(proc.stdout)
            self.assertEqual(payload["rc"], 0)
            self.assertEqual([], payload["leaked"], f"compare --help leaked stdlib module(s): {payload['leaked']}")


class CompareCacheWhatIfTests(unittest.TestCase):
    def setUp(self):
        self.today = date(2026, 12, 23)
        self.orig_tz = config.TZ

    def tearDown(self):
        config.set_timezone(getattr(self.orig_tz, "key", "UTC"))

    def test_exact_decimal_math_and_token_conservation(self):
        # glm-5.4: [1.40, 4.40, 0.26, 0, 4.40]
        # glm-5.3-flash: [0.15, 0.50, 0.03, 0, 0.50]
        rec = _make_record(
            ts="2026-12-23T12:00:00Z",
            model="glm-5.4",
            source="opencode",
            inp=600_000,
            out=200_000,
            cache_read=400_000,
            cache_write=300_000,
            reasoning=100_000,
        )
        # prompt_total = 1_000_000, actual cache hit = 40.0%
        expected_actual = (
            Decimal(600_000) * Decimal("1.40")
            + Decimal(200_000) * Decimal("4.40")
            + Decimal(400_000) * Decimal("0.26")
            + Decimal(300_000) * Decimal("0")
            + Decimal(100_000) * Decimal("4.40")
        ) / Decimal(1_000_000)

        for pct_str in ("0", "50", "75.5", "80", "100"):
            with self.subTest(pct=pct_str):
                pct = Decimal(pct_str)
                report = compare_cli.build_compare(
                    [rec],
                    period="day",
                    models=["glm-5.4", "glm-5.3-flash"],
                    cache_hit=pct_str,
                    today=self.today,
                    tz_name="UTC",
                )
                sim_cr = int((Decimal(1_000_000) * pct / Decimal(100)).to_integral_value())
                sim_inp = 1_000_000 - sim_cr
                self.assertEqual(sim_inp + sim_cr, 1_000_000)

                self.assertEqual(report["simulated_cache_hit_pct"], float(pct))
                self.assertEqual(report["actual_cache_hit_pct"], 40.0)
                meta = report["cache_simulation"]
                self.assertEqual(meta["prompt_tokens"], 1_000_000)
                self.assertEqual(meta["actual_input_tokens"], 600_000)
                self.assertEqual(meta["actual_cache_read_tokens"], 400_000)
                self.assertEqual(meta["simulated_input_tokens"], sim_inp)
                self.assertEqual(meta["simulated_cache_read_tokens"], sim_cr)
                self.assertEqual(meta["simulated_input_tokens"] + meta["simulated_cache_read_tokens"], meta["prompt_tokens"])

                # Actual workload remains untouched for honest delta comparison
                w = report["workload"]
                self.assertEqual(w["input_tokens"], 600_000)
                self.assertEqual(w["cache_read_tokens"], 400_000)
                self.assertEqual(w["output_tokens"], 200_000)
                self.assertEqual(w["cache_write_tokens"], 300_000)
                self.assertEqual(w["reasoning_tokens"], 100_000)
                self.assertAlmostEqual(w["actual_cost_usd"], float(expected_actual), places=6)

                expected_base = (
                    Decimal(sim_inp) * Decimal("1.40")
                    + Decimal(200_000) * Decimal("4.40")
                    + Decimal(sim_cr) * Decimal("0.26")
                    + Decimal(300_000) * Decimal("0")
                    + Decimal(100_000) * Decimal("4.40")
                ) / Decimal(1_000_000)
                expected_flash = (
                    Decimal(sim_inp) * Decimal("0.15")
                    + Decimal(200_000) * Decimal("0.50")
                    + Decimal(sim_cr) * Decimal("0.03")
                    + Decimal(300_000) * Decimal("0")
                    + Decimal(100_000) * Decimal("0.50")
                ) / Decimal(1_000_000)

                by_name = {m["model"]: m for m in report["models"]}
                self.assertAlmostEqual(by_name["glm-5.4"]["simulated_cost_usd"], float(expected_base), places=6)
                self.assertAlmostEqual(by_name["glm-5.4"]["delta_usd"], float(expected_base - expected_actual), places=6)
                self.assertAlmostEqual(by_name["glm-5.3-flash"]["simulated_cost_usd"], float(expected_flash), places=6)
                self.assertAlmostEqual(by_name["glm-5.3-flash"]["delta_usd"], float(expected_flash - expected_actual), places=6)

                # Strict finite JSON
                json.dumps(report, allow_nan=False)

    def test_honest_pricing_for_missing_cache_read_and_input_rates(self):
        rec = _make_record(
            ts="2026-12-23T12:00:00Z",
            model="glm-5.4",
            inp=500_000,
            out=100_000,
            cache_read=500_000,
            cache_write=0,
            reasoning=0,
        )
        fake_rates = {
            "glm-5.4": [Decimal("1.40"), Decimal("4.40"), Decimal("0.26"), Decimal("0"), Decimal("4.40")],
            "no-cache-read": [Decimal("2.00"), Decimal("4.00"), None, Decimal("0"), Decimal("0")],
            "no-input": [None, Decimal("4.00"), Decimal("0.20"), Decimal("0"), Decimal("0")],
        }
        with mock.patch.object(outcomes, "_reference_rates", return_value=fake_rates), \
             mock.patch.object(outcomes, "_builtin_reference_rates", return_value=fake_rates), \
             mock.patch.object(pricing_catalog, "builtin_reference_entries", return_value={}), \
             mock.patch.object(pricing_catalog, "load_catalog", return_value=None), \
             mock.patch.object(pricing_overrides, "to_decimal_rates", return_value={}):
            r80 = compare_cli.build_compare(
                [rec], period="day", models=["glm-5.4", "no-cache-read", "no-input"],
                cache_hit="80", today=self.today, tz_name="UTC",
            )
            by80 = {m["model"]: m for m in r80["models"]}
            self.assertFalse(by80["no-cache-read"]["complete"])
            self.assertEqual(by80["no-cache-read"]["missing_parts"], ["cache_read"])
            self.assertAlmostEqual(by80["no-cache-read"]["simulated_cost_usd"], 0.8, places=6)
            self.assertFalse(by80["no-input"]["complete"])
            self.assertEqual(by80["no-input"]["missing_parts"], ["input"])
            self.assertEqual(r80["cheapest_complete"], "glm-5.4")

            r0 = compare_cli.build_compare(
                [rec], period="day", models=["glm-5.4", "no-cache-read", "no-input"],
                cache_hit="0", today=self.today, tz_name="UTC",
            )
            by0 = {m["model"]: m for m in r0["models"]}
            self.assertTrue(by0["no-cache-read"]["complete"])
            self.assertEqual(by0["no-cache-read"]["missing_parts"], [])
            self.assertFalse(by0["no-input"]["complete"])
            self.assertEqual(by0["no-input"]["missing_parts"], ["input"])

            r100 = compare_cli.build_compare(
                [rec], period="day", models=["glm-5.4", "no-cache-read", "no-input"],
                cache_hit="100", today=self.today, tz_name="UTC",
            )
            by100 = {m["model"]: m for m in r100["models"]}
            self.assertFalse(by100["no-cache-read"]["complete"])
            self.assertEqual(by100["no-cache-read"]["missing_parts"], ["cache_read"])
            self.assertTrue(by100["no-input"]["complete"])
            self.assertEqual(by100["no-input"]["missing_parts"], [])

    def test_zero_prompt_tokens_and_empty_workload_boundaries(self):
        out_only = _make_record(
            ts="2026-12-23T12:00:00Z",
            model="glm-5.4",
            inp=0,
            out=100_000,
            cache_read=0,
            cache_write=0,
            reasoning=0,
        )
        r_out = compare_cli.build_compare(
            [out_only], period="day", models=["glm-5.4"],
            cache_hit="80", today=self.today, tz_name="UTC",
        )
        self.assertEqual(r_out["simulated_cache_hit_pct"], 80.0)
        self.assertIsNone(r_out["actual_cache_hit_pct"])
        self.assertEqual(r_out["cache_simulation"]["prompt_tokens"], 0)
        self.assertEqual(r_out["cache_simulation"]["simulated_input_tokens"], 0)
        self.assertEqual(r_out["cache_simulation"]["simulated_cache_read_tokens"], 0)
        self.assertAlmostEqual(r_out["models"][0]["simulated_cost_usd"], 0.44, places=6)
        self.assertAlmostEqual(r_out["models"][0]["delta_usd"], 0.0, places=6)

        term_en = compare_cli.format_terminal(r_out, lang="en")
        term_en.encode("cp1252")
        self.assertIn("Simulated cache hit: 80.0% (actual: n/a)", term_en)
        term_zh = compare_cli.format_terminal(r_out, lang="zh")
        self.assertIn("模拟缓存命中率：80.0%（实际：无）", term_zh)

        r_empty = compare_cli.build_compare(
            [], period="day", models=["glm-5.4"],
            cache_hit="80", today=self.today, tz_name="UTC",
        )
        self.assertEqual(r_empty["simulated_cache_hit_pct"], 80.0)
        self.assertIsNone(r_empty["actual_cache_hit_pct"])
        json.dumps(r_empty, allow_nan=False)

    def test_backwards_compatibility_omits_cache_simulation_keys_when_unset(self):
        rc, out, err = _run_cli(["compare", "--demo", "--format", "json"], today=self.today)
        self.assertEqual(rc, 0, err)
        payload = json.loads(out)
        self.assertNotIn("simulated_cache_hit_pct", payload)
        self.assertNotIn("actual_cache_hit_pct", payload)
        self.assertNotIn("cache_simulation", payload)

    def test_demo_integration_all_formats_and_modes(self):
        # Model mode: table, markdown, json, csv
        for fmt in ("table", "markdown", "json", "csv"):
            for lang in ("en", "zh"):
                with self.subTest(fmt=fmt, lang=lang):
                    rc, out, err = _run_cli(
                        ["compare", "--demo", "--cache-hit", "80", "--format", fmt, "--lang", lang],
                        today=self.today,
                    )
                    self.assertEqual(rc, 0, err)
                    if lang == "en":
                        out.encode("cp1252")
                    if fmt == "json":
                        payload = json.loads(out)
                        self.assertEqual(payload["simulated_cache_hit_pct"], 80.0)
                        self.assertIsInstance(payload["actual_cache_hit_pct"], float)
                        self.assertEqual(
                            payload["cache_simulation"]["simulated_input_tokens"]
                            + payload["cache_simulation"]["simulated_cache_read_tokens"],
                            payload["cache_simulation"]["prompt_tokens"],
                        )
                        json.dumps(payload, allow_nan=False)
                    elif fmt in ("table", "markdown"):
                        expected = "Simulated cache hit: 80.0%" if lang == "en" else "模拟缓存命中率：80.0%"
                        self.assertIn(expected, out)
                    elif fmt == "csv":
                        rows = list(csv.DictReader(io.StringIO(out)))
                        self.assertGreater(len(rows), 0)
                        self.assertIn("simulated_cost_usd", rows[0])
                        self.assertIn("delta_usd", rows[0])
                        for r in rows:
                            for value in r.values():
                                self.assertFalse(value[:1] in ("=", "+", "@"), value)

        # Seamless collaboration with --models, --under-usd, --route, --optimize, --plan-roi
        mode_argvs = [
            ["compare", "--demo", "--models", "glm-5.3-flash,claude-opus-5.5", "--cache-hit", "95", "--json"],
            ["compare", "--demo", "--under-usd", "5", "--cache-hit", "95", "--json"],
            ["compare", "--demo", "--route", "claude-haiku-5.5", "--cache-hit", "95", "--json"],
            ["compare", "--demo", "--optimize", "--top", "2", "--cache-hit", "95", "--json"],
            ["compare", "--demo", "--plan-roi", "--cache-hit", "95", "--json"],
        ]
        for argv in mode_argvs:
            with self.subTest(argv=argv):
                rc, out, err = _run_cli(argv, today=self.today)
                self.assertEqual(rc, 0, err)
                payload = json.loads(out)
                self.assertEqual(payload["simulated_cache_hit_pct"], 95.0)
                self.assertIn("cache_simulation", payload)
                json.dumps(payload, allow_nan=False)

    def test_validation_errors_single_line_en_and_zh(self):
        bad_values = [
            "", "-1", "-0", "-0.0", "-0.1", "100.1", "101", "1000", "NaN", "nan",
            "Inf", "-Inf", "Infinity", "abc", " 80", "80 ", "80.", ".5", "1e2",
            "1_0", "+80", "80%", "８０", "1.2.3", "2\n3", "0x10", "9" * 40,
        ]
        for lang in ("en", "zh"):
            for raw in bad_values:
                with self.subTest(lang=lang, value=raw):
                    rc, out, err = _run_cli(
                        ["compare", "--demo", "--cache-hit", raw, "--lang", lang],
                        today=self.today,
                    )
                    self.assertEqual(rc, 2, (raw, err))
                    self.assertEqual(out, "")
                    lines = [ln for ln in err.splitlines() if ln.strip()]
                    self.assertEqual(len(lines), 1, err)
                    self.assertIn("--cache-hit", lines[0])

        for raw in ("0", "0.0", "0.001", "50", "75.5", "100", "100.0"):
            with self.subTest(accepted=raw):
                rc, out, err = _run_cli(["compare", "--demo", "--cache-hit", raw, "--json"], today=self.today)
                self.assertEqual(rc, 0, (raw, err))

        conflicts = [
            ["compare", "--demo", "--cache-hit", "80", "--by", "tool"],
            ["compare", "--demo", "--cache-hit", "80", "--cache-hit", "90"],
            ["compare", "--demo", "--cache-hit", "80", "--cache-hit=80"],
            ["compare", "--demo", "--cache-hit=80", "--cache-hit", "80"],
            ["compare", "--demo", "--cache-hit"],
            ["compare", "--demo", "--cache-hit="],
        ]
        for lang in ("en", "zh"):
            for argv in conflicts:
                with self.subTest(lang=lang, argv=argv):
                    rc, out, err = _run_cli(argv + ["--lang", lang], today=self.today)
                    self.assertEqual(rc, 2, (argv, err))
                    self.assertEqual(out, "")
                    lines = [ln for ln in err.splitlines() if ln.strip()]
                    self.assertEqual(len(lines), 1, err)

    def test_programmatic_validation_and_help_and_i18n(self):
        for bad in (-1, -0.001, 100.001, 101, True, False, "-0", "-0.0", "abc", "1e2",
                    float("nan"), float("inf"), Decimal("NaN"), Decimal("Infinity"),
                    Decimal("-1"), Decimal("101"), [], {}, b"50"):
            with self.subTest(bad=repr(bad)):
                with self.assertRaises(ValueError):
                    compare_cli.build_compare([], cache_hit=bad, today=self.today, tz_name="UTC")

        for ok in (0, -0.0, Decimal("-0.0"), 0.0, 50, 75.5, "80", Decimal("100")):
            with self.subTest(ok=repr(ok)):
                report = compare_cli.build_compare([], cache_hit=ok, today=self.today, tz_name="UTC")
                self.assertIn("cache_simulation", report)
                json.dumps(report, allow_nan=False)

        with self.assertRaises(ValueError):
            compare_cli.build_compare([], by="tool", cache_hit=80, today=self.today, tz_name="UTC")

        for lang in ("en", "zh"):
            rc, out, err = _run_cli(["compare", "--cache-hit", "bogus", "--help", "--lang", lang])
            self.assertEqual(rc, 0, err)
            self.assertIn("--cache-hit PCT", out)
            if lang == "en":
                out.encode("cp1252")

        en_text = compare_cli._TEXT["en"]
        zh_text = compare_cli._TEXT["zh"]
        self.assertEqual(set(en_text), set(zh_text))
        placeholder_re = re.compile(r"\{([a-zA-Z_][a-zA-Z0-9_]*)\}")
        keys = [k for k in en_text if "cache_hit" in k]
        self.assertGreaterEqual(len(keys), 6)
        for key in keys:
            self.assertEqual(
                set(placeholder_re.findall(en_text[key])),
                set(placeholder_re.findall(zh_text[key])),
                key,
            )
            en_text[key].encode("ascii")

    def test_r157_cache_hit_honest_pricing_in_route_optimize_plan_roi(self):
        # Source model with input+output rates but NO cache_read rate must NEVER be silently
        # treated as $0 for simulated cache_read tokens in --route, --optimize, or --plan-roi.
        rates_no_cr = {
            "no-cache-model": [Decimal("10.0"), Decimal("20.0"), None, None, None],
            "cheap-full-model": [Decimal("0.5"), Decimal("1.5"), Decimal("0.05"), Decimal("0.6"), Decimal("1.5")],
        }
        recs = [
            _make_record(
                ts=f"{self.today.isoformat()}T12:00:00Z",
                model="no-cache-model",
                source="claude",
                inp=1_000_000,
                out=100_000,
                cache_read=0,
            ),
        ]
        # Under --cache-hit 80, sim_cache_read = 800_000 > 0, rate is None -> must be counted unpriced!
        with mock.patch("tokens_cli.outcomes._reference_rates", return_value=rates_no_cr), \
                mock.patch("tokens_cli.outcomes._builtin_reference_rates", return_value=rates_no_cr), \
                mock.patch("tokens_cli.pricing_catalog.builtin_reference_entries", return_value={}), \
                mock.patch("tokens_cli.pricing_catalog.load_catalog", return_value={}), \
                mock.patch("tokens_cli.pricing_overrides.to_decimal_rates", return_value={}):
            route_rep = compare_cli.build_compare(
                recs,
                route="cheap-full-model",
                cache_hit=80,
                today=self.today,
                tz_name="UTC",
            )
            self.assertEqual(route_rep["routing"]["unpriced_calls"], 1)
            self.assertEqual(route_rep["routing"]["total_priced_calls"], 0)
            self.assertEqual(route_rep["routing"]["baseline_cost_usd"], 0.0)

            opt_rep = compare_cli.build_compare(
                recs,
                optimize=True,
                cache_hit=80,
                today=self.today,
                tz_name="UTC",
            )
            self.assertEqual(opt_rep["optimization"]["unpriced_calls"], 1)
            self.assertEqual(opt_rep["optimization"]["total_priced_calls"], 0)

            roi_rep = compare_cli.build_compare(
                recs,
                plan_roi=True,
                cache_hit=80,
                today=self.today,
                tz_name="UTC",
            )
            self.assertEqual(roi_rep["plan_roi"]["unpriced_calls"], 1)
            self.assertTrue(roi_rep["plans"])
            for row in roi_rep["plans"]:
                self.assertEqual(row["priced_calls"], 0)
                self.assertEqual(row["unpriced_calls"], 1)
                self.assertEqual(row["verdict"], "unpriced")
                self.assertIsNone(row["api_spend_usd"])

        # Also verify missing input rate under --cache-hit 0 is marked unpriced (not $0).
        rates_no_inp = {
            "cache-only-model": [None, Decimal("10.0"), Decimal("1.0"), None, None],
        }
        recs_cr = [
            _make_record(
                ts=f"{self.today.isoformat()}T12:00:00Z",
                model="cache-only-model",
                source="claude",
                inp=0,
                out=100_000,
                cache_read=1_000_000,
            ),
        ]
        with mock.patch("tokens_cli.outcomes._reference_rates", return_value=rates_no_inp), \
                mock.patch("tokens_cli.outcomes._builtin_reference_rates", return_value=rates_no_inp), \
                mock.patch("tokens_cli.pricing_catalog.builtin_reference_entries", return_value={}), \
                mock.patch("tokens_cli.pricing_catalog.load_catalog", return_value={}), \
                mock.patch("tokens_cli.pricing_overrides.to_decimal_rates", return_value={}):
            roi_zero = compare_cli.build_compare(
                recs_cr,
                plan_roi=True,
                cache_hit=0,
                today=self.today,
                tz_name="UTC",
            )
            self.assertEqual(roi_zero["plan_roi"]["unpriced_calls"], 1)
            for row in roi_zero["plans"]:
                self.assertEqual(row["priced_calls"], 0)
                self.assertEqual(row["verdict"], "unpriced")


class CompareCacheSweepTests(unittest.TestCase):
    def setUp(self):
        self.today = date(2026, 12, 23)
        self.orig_tz = config.TZ

    def tearDown(self):
        config.set_timezone(getattr(self.orig_tz, "key", "UTC"))

    def _has_neg_zero(self, obj):
        import math

        if isinstance(obj, float):
            return obj == 0.0 and math.copysign(1.0, obj) < 0
        if isinstance(obj, dict):
            return any(self._has_neg_zero(v) for v in obj.values())
        if isinstance(obj, list):
            return any(self._has_neg_zero(v) for v in obj)
        return False

    def test_exact_decimal_conservation_and_monotonicity(self):
        # Model rates: [input, output, cache_read, cache_write, reasoning] per 1M
        rates = {
            "m-cheap-cache": [Decimal("3.00"), Decimal("15.00"), Decimal("0.30"), Decimal("3.75"), Decimal("15.00")],
            "m-same-cache": [Decimal("2.00"), Decimal("8.00"), Decimal("2.00"), Decimal("0.00"), Decimal("8.00")],
        }
        parts = [600_000, 100_000, 400_000, 50_000, 20_000]
        parts_snapshot = list(parts)
        models = ["m-cheap-cache", "m-same-cache"]
        models_snapshot = list(models)
        res = compare_cli.compute_cache_sweep(
            parts, models, rates, rates, {}, {},
        )
        # No input mutation
        self.assertEqual(parts, parts_snapshot)
        self.assertEqual(models, models_snapshot)
        self.assertEqual(res["points_pct"], [0, 25, 50, 75, 90])
        self.assertEqual(res["cacheable_tokens"], 1_000_000)
        self.assertEqual(res["actual_cache_hit_pct"], 40.0)
        self.assertTrue(res["complete"])
        self.assertFalse(res["partial"])

        cheap = res["models"][0]
        self.assertTrue(cheap["complete"])
        self.assertEqual(cheap["unpriced_points"], [])
        costs = [p["cost_usd"] for p in cheap["points"]]
        # Fixed non-cacheable cost:
        # output: 0.1 * 15 = 1.50; cw: 0.05 * 3.75 = 0.1875; rs: 0.02 * 15 = 0.30 => 1.9875
        # cacheable = 1M:
        #   0%:  3.00 + 1.9875 = 4.9875
        #   25%: 2.25 + 0.075 + 1.9875 = 4.3125
        #   50%: 1.50 + 0.15 + 1.9875 = 3.6375
        #   75%: 0.75 + 0.225 + 1.9875 = 2.9625
        #   90%: 0.30 + 0.27 + 1.9875 = 2.5575
        # actual (40%): 1.80 + 0.12 + 1.9875 = 3.9075
        self.assertEqual(cheap["actual_cost_usd"], 3.9075)
        self.assertEqual(costs, [4.9875, 4.3125, 3.6375, 2.9625, 2.5575])
        self.assertTrue(all(costs[i] >= costs[i + 1] for i in range(len(costs) - 1)))
        self.assertEqual(cheap["max_savings_usd"], round(4.9875 - 2.5575, 6))
        self.assertEqual(cheap["max_savings_pct"], round((4.9875 - 2.5575) / 4.9875 * 100, 2))
        for pt in cheap["points"]:
            self.assertEqual(pt["delta_vs_actual_usd"], round(pt["cost_usd"] - 3.9075, 6))

        same = res["models"][1]
        self.assertEqual([p["cost_usd"] for p in same["points"]], [same["actual_cost_usd"]] * 5)
        self.assertEqual(same["max_savings_usd"], 0.0)
        self.assertEqual(same["max_savings_pct"], 0.0)

        # Totals check (exact sum of both complete rows)
        totals = res["totals"]
        self.assertTrue(totals["complete"])
        self.assertFalse(totals["partial"])
        self.assertEqual(totals["row_count"], 2)
        self.assertEqual(totals["actual_cost_usd"], round(cheap["actual_cost_usd"] + same["actual_cost_usd"], 6))
        self.assertEqual(totals["max_savings_usd"], cheap["max_savings_usd"])

    def test_custom_points_dedupe_sort_and_invalid_values(self):
        rates = {"m": [Decimal("2"), Decimal("4"), Decimal("0.2"), Decimal("0"), Decimal("0")]}
        res = compare_cli.compute_cache_sweep(
            [1_000_000, 0, 0, 0, 0], ["m"], rates, rates, {}, {},
            points=[100, Decimal("0"), 50.0, 0, 50, Decimal("12.5")],
        )
        self.assertEqual(res["points_pct"], [0, 12.5, 50, 100])
        self.assertEqual(res["models"][0]["max_savings_usd"], 1.8)
        self.assertEqual(res["models"][0]["max_savings_pct"], 90.0)

        bad_points_list = [
            [],
            "50",
            b"50",
            {"pct": 50},
            [True],
            [False],
            [-1],
            [100.01],
            [float("nan")],
            [float("inf")],
            [float("-inf")],
            [Decimal("NaN")],
            [Decimal("Infinity")],
            ["50"],
            [None],
        ]
        for bad in bad_points_list:
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    compare_cli.compute_cache_sweep([100, 0, 0, 0, 0], ["m"], rates, rates, {}, {}, points=bad)

        for bad_parts in ([1, 2, 3], [True, 0, 0, 0, 0], [-1, 0, 0, 0, 0], "12345"):
            with self.subTest(bad_parts=bad_parts):
                with self.assertRaises(ValueError):
                    compare_cli.compute_cache_sweep(bad_parts, ["m"], rates, rates, {}, {})

    def test_honest_pricing_missing_cache_read_input_and_unknown_model(self):
        rates = {
            "no-cr": [Decimal("2.0"), Decimal("8.0"), None, Decimal("0"), Decimal("0")],
            "no-in": [None, Decimal("8.0"), Decimal("0.2"), Decimal("0"), Decimal("0")],
        }
        parts = [500_000, 100_000, 500_000, 0, 0]
        res = compare_cli.compute_cache_sweep(
            parts, ["no-cr", "no-in", "ghost-model"], rates, rates, {}, {},
            points=[0, 25, 50, 75, 90, 100],
        )
        self.assertFalse(res["complete"])
        self.assertTrue(res["partial"])
        self.assertFalse(res["totals"]["complete"])
        self.assertTrue(res["totals"]["partial"])
        self.assertIsNone(res["totals"]["actual_cost_usd"])
        self.assertIsNone(res["totals"]["max_savings_usd"])
        self.assertIsNone(res["totals"]["max_savings_pct"])

        no_cr, no_in, ghost = res["models"]
        # no-cr: actual has cache_read > 0 => None; 0% has sim_cr=0 => priced! Others => None.
        self.assertFalse(no_cr["complete"])
        self.assertIsNone(no_cr["actual_cost_usd"])
        self.assertEqual(no_cr["unpriced_points"], [25, 50, 75, 90, 100])
        self.assertEqual(no_cr["points"][0]["cost_usd"], 2.8)
        self.assertTrue(no_cr["points"][0]["complete"])
        for pt in no_cr["points"][1:]:
            self.assertIsNone(pt["cost_usd"])
            self.assertFalse(pt["complete"])
            self.assertEqual(pt["missing_parts"], ["cache_read"])
        self.assertIsNone(no_cr["max_savings_usd"])
        self.assertIsNone(no_cr["max_savings_pct"])

        # no-in: 100% has sim_input=0 => priced! 0..90% have sim_input > 0 => None.
        self.assertFalse(no_in["complete"])
        self.assertIsNone(no_in["actual_cost_usd"])
        self.assertEqual(no_in["unpriced_points"], [0, 25, 50, 75, 90])
        self.assertTrue(no_in["points"][-1]["complete"])
        self.assertEqual(no_in["points"][-1]["cost_usd"], 1.0)
        self.assertIsNone(no_in["max_savings_usd"])

        # ghost: unknown model
        self.assertFalse(ghost["known"])
        self.assertFalse(ghost["complete"])
        self.assertIsNone(ghost["actual_cost_usd"])
        self.assertEqual(ghost["unpriced_points"], [0, 25, 50, 75, 90, 100])
        self.assertIsNone(ghost["max_savings_usd"])

        # No cacheable tokens: missing cache_read/input rates do NOT fail pricing.
        res_nocache = compare_cli.compute_cache_sweep(
            [0, 500_000, 0, 0, 0], ["no-cr", "no-in"], rates, rates, {}, {},
        )
        self.assertTrue(res_nocache["complete"])
        self.assertIsNone(res_nocache["actual_cache_hit_pct"])
        for row in res_nocache["models"]:
            self.assertIsNone(row["actual_cache_hit_pct"])
            self.assertEqual(row["actual_cost_usd"], 4.0)
            self.assertEqual([p["cost_usd"] for p in row["points"]], [4.0] * 5)
            self.assertEqual(row["max_savings_usd"], 0.0)
            self.assertEqual(row["max_savings_pct"], 0.0)

    def test_cli_demo_all_six_formats_bilingual_cp1252_and_json_contract(self):
        for fmt in ("table", "term", "json", "markdown", "md", "csv"):
            for lang in ("en", "zh"):
                with self.subTest(fmt=fmt, lang=lang):
                    rc, out, err = _run_cli(
                        ["--cache-sweep", "--demo", "--format", fmt, "--lang", lang],
                        today=self.today,
                    )
                    self.assertEqual(rc, 0, msg=err)
                    self.assertEqual(err, "")
                    self.assertTrue(out.strip())
                    if lang == "en":
                        out.encode("cp1252")
                        self.assertNotIn("\u2013", out)
                        self.assertNotIn("\u2192", out)
                    if fmt == "json":
                        payload = json.loads(out)
                        json.dumps(payload, allow_nan=False)
                        self.assertFalse(self._has_neg_zero(payload))
                        self.assertEqual(payload["mode"], "cache_sweep")
                        self.assertEqual(payload["points_pct"], [0, 25, 50, 75, 90])
                        self.assertIn("cache_sweep", payload)
                        self.assertEqual(payload["cache_sweep"]["points_pct"], [0, 25, 50, 75, 90])
                        self.assertIn("totals", payload)
                        self.assertEqual(len(payload["models"]), len(payload["cache_sweep"]["models"]))
                    elif fmt in ("table", "term"):
                        for col in ("0%", "25%", "50%", "75%", "90%"):
                            self.assertIn(col, out)
                        self.assertIn("0%->90%", out)
                    elif fmt in ("markdown", "md"):
                        table_lines = [ln for ln in out.splitlines() if ln.startswith("|")]
                        self.assertGreaterEqual(len(table_lines), 4)
                        col_counts = {ln.count("|") for ln in table_lines}
                        self.assertEqual(len(col_counts), 1)
                    elif fmt == "csv":
                        rows = list(csv.reader(io.StringIO(out)))
                        self.assertGreaterEqual(len(rows), 2)
                        self.assertIn("cost_0pct_usd", rows[0])
                        self.assertIn("cost_90pct_usd", rows[0])
                        self.assertIn("max_savings_usd", rows[0])

        # --json shortcut and backward compatibility without --cache-sweep
        rc, out, _ = _run_cli(["--cache-sweep", "--demo", "--json"], today=self.today)
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out)["mode"], "cache_sweep")

        rc_base, out_base, _ = _run_cli(["--demo", "--json"], today=self.today)
        self.assertEqual(rc_base, 0)
        base_payload = json.loads(out_base)
        self.assertNotIn("mode", base_payload)
        self.assertNotIn("cache_sweep", base_payload)
        self.assertNotIn("points_pct", base_payload)
        self.assertNotIn("totals", base_payload)

    def test_markdown_and_csv_sanitization_and_na_display(self):
        evil_model = "=SUM(A1)|\\`bad\x1b[31mRED\x1b[0m\nline2"
        rates = {evil_model: [Decimal("1.0"), Decimal("2.0"), None, Decimal("0"), Decimal("0")]}
        with mock.patch("tokens_cli.outcomes._reference_rates", return_value=rates), \
                mock.patch("tokens_cli.outcomes._builtin_reference_rates", return_value=rates), \
                mock.patch("tokens_cli.pricing_catalog.builtin_reference_entries", return_value={}), \
                mock.patch("tokens_cli.pricing_catalog.load_catalog", return_value={}), \
                mock.patch("tokens_cli.pricing_overrides.to_decimal_rates", return_value={}):
            recs = [_make_record(ts=f"{self.today.isoformat()}T12:00:00Z", model="m", inp=500_000, out=100_000, cache_read=500_000)]
            rep = compare_cli.build_compare(
                recs, models=[evil_model], cache_sweep=True, today=self.today, tz_name="UTC",
            )
            md_en = compare_cli.format_markdown(rep, lang="en")
            md_zh = compare_cli.format_markdown(rep, lang="zh")
            self.assertNotIn("\x1b", md_en)
            self.assertNotIn("\x1b", md_zh)
            self.assertIn("n/a", md_en)
            self.assertIn("无定价", md_zh)
            self.assertNotIn("$0.00", md_en.split("\n\n")[1])
            md_en.encode("cp1252")
            table_lines = [ln for ln in md_en.splitlines() if ln.startswith("|")]
            # Escaped pipes must keep unescaped pipe count constant.
            unesc_counts = {len(re.findall(r"(?<!\\)\|", ln)) for ln in table_lines}
            self.assertEqual(len(unesc_counts), 1)
            self.assertNotIn("/secret/project", md_en)

            term_en = compare_cli.format_terminal(rep, lang="en")
            self.assertNotIn("\x1b", term_en)
            self.assertIn("Total (partial)", term_en)
            self.assertIn("n/a", term_en)
            term_en.encode("cp1252")

            csv_out = compare_cli.format_csv(rep)
            rows = list(csv.reader(io.StringIO(csv_out)))
            self.assertEqual(len(rows), 2)
            # Formula injection prefix guard
            self.assertTrue(rows[1][0].startswith("'="))
            # Unpriced 25%..90% cells must be empty strings, never "0"
            idx_25 = rows[0].index("cost_25pct_usd")
            idx_90 = rows[0].index("cost_90pct_usd")
            idx_sav = rows[0].index("max_savings_usd")
            self.assertEqual(rows[1][idx_25], "")
            self.assertEqual(rows[1][idx_90], "")
            self.assertEqual(rows[1][idx_sav], "")

    def test_conflict_flags_exit_2_bilingual(self):
        conflicts = [
            ["--cache-sweep", "--cache-hit", "80"],
            ["--cache-sweep", "--route", "claude-haiku-5.5"],
            ["--cache-sweep", "--optimize"],
            ["--cache-sweep", "--plan-roi"],
            ["--cache-sweep", "--by", "tool"],
            ["--cache-sweep", "--same-vendor"],
            ["--cache-sweep", "--ratio", "0.5"],
            ["--cache-sweep", "--plan", "Custom=20"],
            ["--cache-sweep", "--seats", "2"],
            ["--cache-sweep", "--under-usd", "5"],
        ]
        for args in conflicts:
            for lang in ("en", "zh"):
                with self.subTest(args=args, lang=lang):
                    rc, out, err = _run_cli(args + ["--lang", lang], today=self.today)
                    self.assertEqual(rc, 2)
                    self.assertEqual(out, "")
                    self.assertIn("--cache-sweep", err)
                    if lang == "en":
                        self.assertIn("cannot be combined", err)
                        err.encode("cp1252")
                    else:
                        self.assertIn("不能与", err)

    def test_hermetic_live_path_and_sort_top_filters(self):
        mock_recs = [
            _make_record(
                ts=f"{self.today.isoformat()}T10:00:00Z",
                source="claude",
                model="claude-opus-5.5",
                inp=400_000,
                out=100_000,
                cache_read=600_000,
            ),
        ]
        with mock.patch("tokens_cli.sources.resolve", return_value=(["claude"], [], [], False)) as m_res, \
                mock.patch("tokens_cli.readers.read_all", return_value=mock_recs) as m_read:
            rc, out, err = _run_cli(
                [
                    "--cache-sweep",
                    "--period", "month",
                    "--models", "claude-opus-5.5,claude-haiku-5.5,gpt-6-luna",
                    "--sort", "delta",
                    "--top", "2",
                    "--source", "claude",
                    "--timezone", "UTC",
                    "--no-cache",
                    "--json",
                ],
                today=self.today,
            )
            self.assertEqual(rc, 0, msg=err)
            m_res.assert_called_once()
            m_read.assert_called_once_with(sources=["claude"], use_cache=False)
            payload = json.loads(out)
            self.assertEqual(payload["mode"], "cache_sweep")
            self.assertEqual(payload["sort"], "delta")
            self.assertEqual(payload["top"], 2)
            self.assertEqual(len(payload["models"]), 2)
            self.assertEqual(payload["totals"]["row_count"], 2)
            # Sorted by max_savings_usd descending
            s0 = payload["models"][0]["max_savings_usd"]
            s1 = payload["models"][1]["max_savings_usd"]
            if s0 is not None and s1 is not None:
                self.assertGreaterEqual(s0, s1)
            self.assertNotIn("/secret/project", out)
            self.assertNotIn("CANARY_SECRET_PROMPT", out)

        # Also confirm --help lists --cache-sweep in EN and ZH without heavy imports
        for lang in ("en", "zh"):
            rc, out, err = _run_cli(["--help", "--lang", lang], today=self.today)
            self.assertEqual(rc, 0, msg=err)
            self.assertIn("--cache-sweep", out)

    def test_r161_strip_ansi_c1_bidi_newline_and_neg_zero_savings(self):
        # 7-bit unterminated OSC/DCS/APC/PM/SOS, 3-byte charset, 8-bit C1, bidi/Cf, whitespace
        vectors = [
            ("ok \x1b]0;EVIL_OSC", "ok "),
            ("ok \x1bPEVIL_DCS\x1b\\end", "ok end"),
            ("ok \x1bPEVIL_DCS_UNTERM", "ok "),
            ("ok \x1b_EVIL_APC\x1b\\end", "ok end"),
            ("ok \x1b^EVIL_PM_UNTERM", "ok "),
            ("ok \x1bXEVIL_SOS_UNTERM", "ok "),
            ("ok \x1b(Bafter", "ok after"),
            ("ok \x9b31mRED\x9b0m", "ok RED"),
            ("ok \x9d0;C1_OSC\x9cgood", "ok good"),
            ("ok \x90C1_DCS\x9cgood", "ok good"),
            ("ok \x9fC1_APC_UNTERM", "ok "),
            ("ok \u202e\u202c\u200b\u200f\u2066\ufeff\u061cclean", "ok clean"),
            ("pipe\nline2\r\nline3\tline4", "pipe line2 line3 line4"),
        ]
        for raw, expected in vectors:
            with self.subTest(raw=raw):
                cleaned = compare_cli._strip_ansi_and_ctrl(raw)
                self.assertEqual(cleaned, expected)
                for forbidden in ("EVIL_OSC", "EVIL_DCS", "EVIL_APC", "EVIL_PM", "EVIL_SOS", "C1_OSC", "C1_DCS", "C1_APC"):
                    self.assertNotIn(forbidden, cleaned)

        # Tiny negative values rounding to 0.00 / 0.0% must not render "-$0.00 (-0.0%)"
        self.assertEqual(compare_cli._fmt_sweep_savings(-0.0001, -0.01, "n/a"), "$0.00 (0.0%)")
        self.assertEqual(compare_cli._fmt_sweep_savings(-0.0, -0.0, "n/a"), "$0.00 (0.0%)")
        self.assertEqual(compare_cli._fmt_sweep_savings(-0.05, -0.5, "n/a"), "-$0.05 (-0.5%)")


class ModelMixSimulatorTests(unittest.TestCase):
    """Tests for simulate_model_mix and render_model_mix_markdown (#281)."""

    def _billing_record(
        self,
        model: str,
        inp: int = 0,
        out: int = 0,
        cache_read: int = 0,
        cache_write: int = 0,
        reasoning: int = 0,
        *,
        uncertain: bool = False,
        total_override=None,
    ):
        total = (inp + out + cache_read + cache_write + reasoning) if total_override is None else total_override
        return {
            "source": "claude",
            "model": model,
            "input": inp,
            "output": out,
            "cache_read": cache_read,
            "cache_write": cache_write,
            "reasoning": reasoning,
            "total": total,
            "billing": {
                "v": 1,
                "present": {
                    "input": True,
                    "output": True,
                    "cache_read": True,
                    "cache_write": True,
                    "thoughts": True,
                },
                "raw": {
                    "input": inp,
                    "output": out,
                    "cache_read": cache_read,
                    "cache_write": cache_write,
                    "thoughts": reasoning,
                },
                "parts": [inp, out, cache_read, cache_write, reasoning],
                "uncertain": uncertain,
                "reasons": [],
            },
        }

    def test_schema_constant_and_exact_decimal_math(self):
        import copy
        from decimal import Decimal
        import math

        self.assertEqual(compare_cli.MODEL_MIX_SCHEMA, "tokens.compare_model_mix.v1")
        rates = {
            "flagship": [Decimal("10"), Decimal("40"), Decimal("1"), Decimal("12"), Decimal("40")],
            "mid": [Decimal("2"), Decimal("8"), Decimal("0.2"), Decimal("2.4"), Decimal("8")],
            "budget": [Decimal("0.5"), Decimal("2"), Decimal("0.05"), Decimal("0.6"), Decimal("2")],
        }
        records = [
            self._billing_record("flagship", inp=1_000_000, out=500_000, cache_read=2_000_000, cache_write=100_000, reasoning=50_000),
        ]
        allocs = {"budget": 30, "flagship": 20, "mid": 50}
        snap_recs = copy.deepcopy(records)
        snap_allocs = copy.deepcopy(allocs)
        snap_rates = copy.deepcopy(rates)

        report = compare_cli.simulate_model_mix(records, allocs, rates_table=rates)
        self.assertEqual(records, snap_recs)
        self.assertEqual(allocs, snap_allocs)
        self.assertEqual(rates, snap_rates)
        self.assertEqual(report["schema"], compare_cli.MODEL_MIX_SCHEMA)
        self.assertEqual(report["status"], "ok")
        self.assertEqual(report["total_records"], 1)
        self.assertTrue(report["actual_complete"])
        self.assertEqual(report["actual_unpriced_records"], 0)
        self.assertTrue(report["mix_complete"])

        # actual = 1*10 + 0.5*40 + 2*1 + 0.1*12 + 0.05*40 = 10 + 20 + 2 + 1.2 + 2 = 35.2
        actual_expected = Decimal("35.2")
        mix_expected = (
            actual_expected * Decimal("0.2")
            + (actual_expected * Decimal("0.2")) * Decimal("0.5")
            + (actual_expected * Decimal("0.05")) * Decimal("0.3")
        )
        self.assertEqual(report["actual_cost_usd"], float(round(actual_expected, 6)))
        self.assertEqual(report["mix_cost_usd"], float(round(mix_expected, 6)))
        self.assertEqual(report["savings_usd"], float(round(actual_expected - mix_expected, 6)))
        expected_pct = round(float((actual_expected - mix_expected) / actual_expected * Decimal(100)), 2)
        self.assertEqual(report["savings_pct"], expected_pct)

        # Deterministic sort by (-weight_pct, model)
        self.assertEqual([row["model"] for row in report["allocations"]], ["mid", "budget", "flagship"])
        self.assertEqual([row["weight_pct"] for row in report["allocations"]], [50.0, 30.0, 20.0])

        # Bucket conservation
        for bucket in ("input", "output", "cache_read", "cache_write", "reasoning", "total"):
            self.assertEqual(
                sum(row["allocated_tokens"][bucket] for row in report["allocations"]),
                report["total_tokens"][bucket],
            )

        # Strict JSON (no NaN/Inf) and no -0.0
        dumped = json.dumps(report, allow_nan=False)
        self.assertNotIn("-0.0", dumped)
        for key in ("actual_cost_usd", "mix_cost_usd", "savings_usd", "savings_pct"):
            val = report[key]
            if val == 0:
                self.assertGreater(math.copysign(1.0, val), 0.0)

        # Sequence-of-tuples weights summing to 1.0 produce identical result
        report_frac = compare_cli.simulate_model_mix(
            records,
            [("flagship", 0.2), ("mid", 0.5), ("budget", 0.3)],
            rates_table=rates,
        )
        self.assertEqual(report_frac, report)

    def test_builtin_rates_and_equal_weight_tiebreak_conservation(self):
        from decimal import Decimal

        records = [
            self._billing_record("claude-opus-5.5", inp=1001, out=333, cache_read=777, cache_write=11, reasoning=0),
        ]
        report = compare_cli.simulate_model_mix(
            records,
            [
                ("claude-sonnet-5.5", Decimal("1")),
                ("claude-opus-5.5", Decimal("1")),
                ("claude-haiku-5.5", Decimal("1")),
            ],
        )
        self.assertEqual(report["status"], "ok")
        self.assertTrue(report["actual_complete"])
        self.assertTrue(report["mix_complete"])
        # Equal weights break ties alphabetically by model name
        self.assertEqual(
            [row["model"] for row in report["allocations"]],
            ["claude-haiku-5.5", "claude-opus-5.5", "claude-sonnet-5.5"],
        )
        for bucket in ("input", "output", "cache_read", "cache_write", "reasoning", "total"):
            self.assertEqual(
                sum(row["allocated_tokens"][bucket] for row in report["allocations"]),
                report["total_tokens"][bucket],
            )
        json.dumps(report, allow_nan=False)

        # Non-zero reasoning on Claude (missing reasoning slot) is honestly unpriced
        unpriced_reasoning = compare_cli.simulate_model_mix(
            [self._billing_record("claude-opus-5.5", inp=1001, out=333, reasoning=5)],
            {"claude-sonnet-5.5": 100},
        )
        self.assertFalse(unpriced_reasoning["actual_complete"])
        self.assertFalse(unpriced_reasoning["mix_complete"])
        self.assertIsNone(unpriced_reasoning["mix_cost_usd"])
        self.assertIsNone(unpriced_reasoning["savings_usd"])

    def test_honest_unpriced_missing_slots_and_billing_evidence(self):
        from decimal import Decimal

        rates = {
            "priced-a": [Decimal("2"), Decimal("4"), Decimal("0.2"), None, Decimal("4")],
            "missing-cw": [Decimal("1"), Decimal("2"), Decimal("0.1"), None, Decimal("2")],
        }
        # Zero cache_write => priced-a IS priceable even though slot 3 is None
        rec_no_cw = [self._billing_record("priced-a", inp=1_000_000, out=500_000)]
        ok_rep = compare_cli.simulate_model_mix(rec_no_cw, {"missing-cw": 100}, rates_table=rates)
        self.assertTrue(ok_rep["actual_complete"])
        self.assertTrue(ok_rep["mix_complete"])
        self.assertTrue(ok_rep["allocations"][0]["priced"])
        self.assertEqual(ok_rep["savings_pct"], 50.0)

        # Non-zero cache_write => missing-cw is honestly unpriced, never $0
        rec_with_cw = [self._billing_record("priced-a", inp=1_000_000, cache_write=100)]
        unp_rep = compare_cli.simulate_model_mix(rec_with_cw, {"missing-cw": 100}, rates_table=rates)
        self.assertFalse(unp_rep["actual_complete"])
        self.assertEqual(unp_rep["actual_unpriced_records"], 1)
        self.assertIsNone(unp_rep["actual_cost_usd"])
        self.assertFalse(unp_rep["mix_complete"])
        self.assertIsNone(unp_rep["mix_cost_usd"])
        self.assertIsNone(unp_rep["savings_usd"])
        self.assertIsNone(unp_rep["savings_pct"])
        self.assertFalse(unp_rep["allocations"][0]["priced"])
        self.assertIsNone(unp_rep["allocations"][0]["cost_usd"])
        self.assertIsNone(unp_rep["allocations"][0]["effective_usd_per_1m"])

        # Missing billing dict => actual_unpriced_records incremented, savings None
        no_billing_rec = [{"model": "priced-a", "input": 1000, "output": 500, "total": 1500}]
        nb_rep = compare_cli.simulate_model_mix(
            no_billing_rec,
            {"missing-cw": 100},
            rates_table=rates,
        )
        self.assertFalse(nb_rep["actual_complete"])
        self.assertEqual(nb_rep["actual_unpriced_records"], 1)
        self.assertIsNone(nb_rep["actual_cost_usd"])
        self.assertTrue(nb_rep["mix_complete"])
        self.assertIsNone(nb_rep["savings_usd"])
        self.assertIsNone(nb_rep["savings_pct"])

        # Zero-token priced record => actual == 0 => savings_pct is None, no -0.0
        zero_rec = [self._billing_record("priced-a")]
        z_rep = compare_cli.simulate_model_mix(zero_rec, {"missing-cw": 100}, rates_table=rates)
        self.assertEqual(z_rep["actual_cost_usd"], 0.0)
        self.assertEqual(z_rep["mix_cost_usd"], 0.0)
        self.assertEqual(z_rep["savings_usd"], 0.0)
        self.assertIsNone(z_rep["savings_pct"])

        # Unknown target model => mix_complete=False even if actual is priced
        unk_rep = compare_cli.simulate_model_mix(rec_no_cw, {"no-such-model": 100}, rates_table=rates)
        self.assertTrue(unk_rep["actual_complete"])
        self.assertFalse(unk_rep["mix_complete"])
        self.assertIsNone(unk_rep["mix_cost_usd"])
        self.assertIsNone(unk_rep["savings_usd"])

    def test_allocation_validation_and_malformed_records(self):
        from decimal import Decimal

        rates = {"m": [Decimal("1"), Decimal("1"), Decimal("1"), Decimal("1"), Decimal("1")]}
        bad_allocations = [
            {},
            [],
            None,
            "m:50",
            b"m:50",
            {"m"},
            [("m",)],
            [("m", 10, 20)],
            {"": 10},
            {"   ": 10},
            {123: 10},
            [("m", 50), (" m ", 50)],
            {"m": True},
            {"m": False},
            {"m": float("nan")},
            {"m": float("inf")},
            {"m": float("-inf")},
            {"m": 0},
            {"m": -1},
            {"m": 10**400},
            {"m": Decimal("NaN")},
            {"m": Decimal("Infinity")},
            {"m": Decimal("1e400")},
            {"m": "50"},
            {"m": None},
        ]
        for bad in bad_allocations:
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    compare_cli.simulate_model_mix([], bad, rates_table=rates)

        # Invalid rates_table type
        with self.assertRaises(ValueError):
            compare_cli.simulate_model_mix([], {"m": 100}, rates_table="bad")

        # Empty / all-malformed records => no_data
        empty_rep = compare_cli.simulate_model_mix([None, "bad", 123, 3.14], {"m": 100}, rates_table=rates)
        self.assertEqual(empty_rep["status"], "no_data")
        self.assertEqual(empty_rep["total_records"], 0)
        self.assertIsNone(empty_rep["mix_cost_usd"])
        self.assertIsNone(empty_rep["savings_usd"])

        # Malformed numeric fields inside record never crash or become NaN/10**400
        weird_recs = [
            {
                "model": "m",
                "input": True,
                "output": float("nan"),
                "cache_read": float("inf"),
                "cache_write": -50,
                "reasoning": 10**400,
                "total": 10**400,
            }
        ]
        weird_rep = compare_cli.simulate_model_mix(weird_recs, {"m": 100}, rates_table=rates)
        self.assertEqual(weird_rep["status"], "ok")
        self.assertEqual(weird_rep["total_tokens"]["total"], 0)
        self.assertFalse(weird_rep["actual_complete"])
        json.dumps(weird_rep, allow_nan=False)

    def test_markdown_bilingual_cards_and_no_empty_table(self):
        import copy
        from decimal import Decimal

        rates = {
            "big": [Decimal("10"), Decimal("30"), Decimal("1"), Decimal("12"), Decimal("30")],
            "small": [Decimal("1"), Decimal("3"), Decimal("0.1"), Decimal("1.2"), Decimal("3")],
        }
        records = [self._billing_record("big", inp=500_000, out=200_000)]
        report = compare_cli.simulate_model_mix(records, {"big": 30, "small": 70}, rates_table=rates)
        snap = copy.deepcopy(report)

        md_en = compare_cli.render_model_mix_markdown(report, lang="en")
        self.assertEqual(report, snap)
        md_en.encode("cp1252")
        md_en.encode("ascii")
        for forbidden in ("\u2013", "\u2014", "\u2192"):
            self.assertNotIn(forbidden, md_en)
        self.assertIn("| Model | Weight | Tokens | Est. cost | Eff. $/1M | Priced |", md_en)

        md_zh = compare_cli.render_model_mix_markdown(report, lang="zh")
        self.assertIn("| \u6a21\u578b | \u6743\u91cd | Tokens | \u9884\u4f30\u82b1\u8d39 | \u5747\u4ef7 $/1M | \u5b9a\u4ef7 |", md_zh)
        self.assertIn("\u5df2\u5b9a\u4ef7", md_zh)

        # No-data card must not render an empty table
        no_data = compare_cli.simulate_model_mix([], {"big": 100}, rates_table=rates)
        for lang, missing_tok in (("en", "-"), ("zh", "\u2014")):
            md_empty = compare_cli.render_model_mix_markdown(no_data, lang=lang)
            self.assertNotIn("| --- |", md_empty)
            if lang == "en":
                md_empty.encode("cp1252")
                md_empty.encode("ascii")
            self.assertIsNotNone(missing_tok)

        # Incomplete pricing emits honest warning note and missing placeholder
        inc_report = compare_cli.simulate_model_mix(
            records,
            {"big": 50, "missing-model": 50},
            rates_table=rates,
        )
        inc_en = compare_cli.render_model_mix_markdown(inc_report, lang="en")
        inc_en.encode("cp1252")
        self.assertIn("Incomplete pricing", inc_en)
        self.assertIn(" | - | - | no |", inc_en)
        inc_zh = compare_cli.render_model_mix_markdown(inc_report, lang="zh")
        self.assertIn("\u5b9a\u4ef7\u4e0d\u5b8c\u6574", inc_zh)
        self.assertIn(" | \u2014 | \u2014 | \u672a\u5b9a\u4ef7 |", inc_zh)

    def test_markdown_red_team_sanitization_paths_and_redos(self):
        import time

        evil_models = [
            "codex \x1b[31;42",
            "codex \x9b31;42",
            "codex \x1b(Bname\x1b(",
            "ok \x1b]0;OSC_EOF",
            "ok \x1bPDCS_EOF",
            "ok \x1b_APC_EOF",
            "ok \x1b^PM_EOF",
            "ok \x1bXSOS_EOF",
            "ok \x9d0;C1_OSC",
            "ok \x90C1_DCS",
            "ok \x9fC1_APC",
            "bidi\u202e\u200b\u200f\ufeffline1\nline2\u2028line3\u2029line4",
            r"pipe\|and`tick",
            r"C:\Program Files (x86)\My.App v2\sub dir\notes with spaces.md",
            r"C:\Program Files (x86)",
            r"C:\Program Files (x86)\My.App v2",
            "/Users/alice smith/Node.js Projects/foo bar baz.txt openai/gpt-5",
            "/Users/alice/My (Work)/app/secret.json zhipu/glm-5.4 2026/12/29 and/or",
            "(see /Users/bob/private.log)",
            "file:///Users/alice/notes with spaces.md",
            r"\\server\share\My.App v2\foo bar baz.txt",
            "~alice/docs/notes with spaces.md",
            "https://example.com/a/b",
        ]
        report = {
            "status": "ok",
            "total_records": 10**5000,
            "total_tokens": {"total": float("nan")},
            "actual_cost_usd": float("inf"),
            "actual_complete": False,
            "actual_unpriced_records": -0.0,
            "mix_cost_usd": -0.0,
            "mix_complete": True,
            "savings_usd": float("-inf"),
            "savings_pct": -0.0,
            "allocations": [
                None,
                "bad",
                *[
                    {
                        "model": m,
                        "weight_pct": float("nan") if i == 0 else -0.0 if i == 1 else 1.0,
                        "allocated_tokens": 10**5000 if i == 0 else {"total": 100},
                        "cost_usd": float("inf") if i == 0 else -0.0001,
                        "effective_usd_per_1m": -0.0,
                        "priced": "yes" if i == 0 else True,
                    }
                    for i, m in enumerate(evil_models)
                ],
            ],
        }
        md = compare_cli.render_model_mix_markdown(report, lang="en")
        md.encode("cp1252")
        md.encode("ascii")

        for leaked in (
            "31;42", "OSC_EOF", "DCS_EOF", "APC_EOF", "PM_EOF", "SOS_EOF",
            "C1_OSC", "C1_DCS", "C1_APC", "\x1b", "\x9b", "\x9d", "\u202e", "\u200b",
            "Program Files", "x86", "My.App", "Node.js", "notes with spaces.md",
            "foo bar baz.txt", "alice", "secret.json", "private.log", "server",
            "nan", "inf", "-$0.00", "-0.0%",
        ):
            self.assertNotIn(leaked, md)

        for preserved in (
            "https://example.com/a/b",
            "openai/gpt-5",
            "zhipu/glm-5.4",
            "2026/12/29",
            "and/or",
            "(see [redacted])",
        ):
            self.assertIn(preserved, md)

        # Constant column count on every table row (escaped '\' before '|')
        table_lines = [line for line in md.splitlines() if line.startswith("|")]
        self.assertGreater(len(table_lines), 2)
        for line in table_lines:
            # Count unescaped pipes
            unesc = 0
            idx = 0
            while idx < len(line):
                if line[idx] == "\\":
                    idx += 2
                    continue
                if line[idx] == "|":
                    unesc += 1
                idx += 1
            self.assertEqual(unesc, 7, line)

        # Malformed top-level report degrades safely without empty table
        for bad_rep in (None, "bad", 123, [], {}):
            bad_md = compare_cli.render_model_mix_markdown(bad_rep, lang="en")
            bad_md.encode("ascii")
            self.assertNotIn("| --- |", bad_md)

        # 50KB ReDoS budget < 0.5s
        adversarial = [
            "/Users/" + "a " * 25000,
            "/a/" * 17000,
            "C:\\" + "a " * 25000,
            "\x1b[" + "31;" * 16000,
            "\x1b]0;" + "a" * 50000,
            "\x1b]" * 25000,
            "/tmp/a " + "with " * 10000 + "b.txt",
        ]
        for payload in adversarial:
            t0 = time.monotonic()
            out_md = compare_cli.render_model_mix_markdown(
                {
                    "status": "ok",
                    "total_records": 1,
                    "total_tokens": {"total": 1},
                    "actual_complete": True,
                    "mix_complete": True,
                    "allocations": [
                        {
                            "model": payload,
                            "weight_pct": 100.0,
                            "allocated_tokens": 1,
                            "cost_usd": 0.01,
                            "effective_usd_per_1m": 10.0,
                            "priced": True,
                        }
                    ],
                },
                lang="en",
            )
            elapsed = time.monotonic() - t0
            self.assertLess(elapsed, 0.5, f"ReDoS budget exceeded: {elapsed:.3f}s")
            out_md.encode("cp1252")

    def test_compare_cli_cold_import_no_heavy_modules(self):
        import os
        import subprocess
        import sys

        env = {"PYTHONPATH": str(SRC)}
        for key in ("SystemRoot", "SYSTEMROOT", "PATH"):
            if key in os.environ:
                env[key] = os.environ[key]
        script = (
            "import sys\n"
            "import tokens_cli.compare_cli\n"
            "banned = ('subprocess', 'urllib', 'shutil', 'tempfile', 'calendar', 'sqlite3', 'hashlib')\n"
            "loaded = [m for m in banned if m in sys.modules]\n"
            "assert not loaded, f'unexpected heavy imports: {loaded}'\n"
        )
        proc = subprocess.run(
            [sys.executable, "-c", script],
            env=env,
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr or proc.stdout)

    def test_r170_bare_js_directory_redaction(self):
        for raw in (
            r"C:\Users\alice\Node.js Projects",
            r"C:\Users\alice\Node.js projects",
            "/Users/alice/Node.js Projects",
            "/Users/alice/Node.js projects",
        ):
            with self.subTest(raw=raw):
                self.assertEqual("[redacted]", compare_cli._redact_mix_local_paths(raw))
        self.assertEqual(
            "err [redacted] and zhipu/glm-5.4",
            compare_cli._redact_mix_local_paths("err /opt/Node.js Projects/app.js and zhipu/glm-5.4"),
        )


class CompareMixCliTests(unittest.TestCase):
    """CLI surfacing tests for ``tokens compare --mix SPEC`` (Wave 54)."""

    def setUp(self):
        self.today = date(2026, 12, 23)
        self.orig_tz = config.TZ

    def tearDown(self):
        config.set_timezone(getattr(self.orig_tz, "key", "UTC"))

    def _run_strict_cp1252(self, argv, **kwargs):
        out_buf = io.BytesIO()
        err_buf = io.BytesIO()
        out = io.TextIOWrapper(out_buf, encoding="cp1252", errors="strict")
        err = io.TextIOWrapper(err_buf, encoding="cp1252", errors="strict")
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = compare_cli.run_cli(argv, **kwargs)
        out.flush()
        err.flush()
        return (
            rc,
            out_buf.getvalue().decode("cp1252"),
            err_buf.getvalue().decode("cp1252"),
        )

    def test_mix_demo_table_md_json_en_and_zh(self):
        spec = "glm-5.4=70,glm-5.3-flash=30"
        rc, out_json, err = _run_cli(
            ["compare", "--demo", "--mix", spec, "--json"],
            today=self.today,
        )
        self.assertEqual(rc, 0, err)
        self.assertEqual(err, "")
        payload = json.loads(out_json)
        self.assertEqual(payload["schema"], compare_cli.MODEL_MIX_SCHEMA)
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["total_records"], 5)
        self.assertTrue(payload["mix_complete"])
        self.assertIsNotNone(payload["mix_cost_usd"])
        self.assertEqual(
            [row["model"] for row in payload["allocations"]],
            ["glm-5.4", "glm-5.3-flash"],
        )
        self.assertAlmostEqual(payload["allocations"][0]["weight_pct"], 70.0)
        self.assertAlmostEqual(payload["allocations"][1]["weight_pct"], 30.0)

        # --format json equivalence and repeatable --mix equivalence
        rc2, out_json2, err2 = _run_cli(
            [
                "compare", "--demo",
                "--mix", "glm-5.4=0.7",
                "--mix=glm-5.3-flash=0.3",
                "--format", "json",
            ],
            today=self.today,
        )
        self.assertEqual(rc2, 0, err2)
        self.assertEqual(json.loads(out_json2), payload)

        # Models lacking reasoning rates on demo workload report incomplete honestly
        rc_inc, out_inc, err_inc = _run_cli(
            ["compare", "--demo", "--mix", "claude-sonnet-5.5=70,claude-haiku-5.5=30", "--json"],
            today=self.today,
        )
        self.assertEqual(rc_inc, 0, err_inc)
        inc_payload = json.loads(out_inc)
        self.assertFalse(inc_payload["mix_complete"])
        self.assertIsNone(inc_payload["mix_cost_usd"])
        self.assertIsNone(inc_payload["savings_usd"])

        # Markdown EN/ZH
        rc_md_en, md_en, err_md_en = _run_cli(
            ["compare", "--demo", "--mix", spec, "--format", "md", "--lang", "en"],
            today=self.today,
        )
        self.assertEqual(rc_md_en, 0, err_md_en)
        self.assertTrue(md_en.startswith("### Model mix simulation\n"))
        self.assertIn("glm-5.4", md_en)
        self.assertIn("70.0%", md_en)
        md_en.encode("ascii")

        rc_md_zh, md_zh, err_md_zh = _run_cli(
            ["compare", "--demo", "--mix", spec, "--format", "md", "--lang", "zh"],
            today=self.today,
        )
        self.assertEqual(rc_md_zh, 0, err_md_zh)
        self.assertTrue(md_zh.startswith("### 多模型混合模拟\n"))
        self.assertIn("glm-5.3-flash", md_zh)

        # Plain table EN/ZH
        rc_tb_en, tb_en, err_tb_en = _run_cli(
            ["compare", "--demo", "--mix", spec, "--lang", "en"],
            today=self.today,
        )
        self.assertEqual(rc_tb_en, 0, err_tb_en)
        self.assertIn("Model mix simulation", tb_en)
        self.assertIn("Savings:", tb_en)
        self.assertIn("glm-5.4", tb_en)
        tb_en.encode("ascii")

        rc_tb_zh, tb_zh, err_tb_zh = _run_cli(
            ["compare", "--demo", "--mix", spec, "--lang", "zh"],
            today=self.today,
        )
        self.assertEqual(rc_tb_zh, 0, err_tb_zh)
        self.assertIn("多模型混合模拟", tb_zh)
        self.assertIn("预计节省：", tb_zh)

    def test_mix_ccr_source_window_and_unpriced_honesty(self):
        records = [
            _make_record(
                ts="2026-12-23T08:00:00Z",
                source="ccr",
                model="claude-sonnet-5.5",
                inp=100_000,
                out=20_000,
            ),
            _make_record(
                ts="2026-12-10T08:00:00Z",
                source="ccr",
                model="claude-sonnet-5.5",
                inp=500_000,
                out=100_000,
            ),
            _make_record(
                ts="2026-12-23T09:00:00Z",
                source="claude",
                model="claude-opus-5.5",
                inp=200_000,
                out=40_000,
            ),
        ]
        loader = mock.Mock(return_value=records)
        rc, out, err = _run_cli(
            [
                "compare", "--mix", "vendor/model:v1.2_a-b=60,claude-haiku-5.5=40",
                "--source", "ccr", "--period", "day", "--timezone", "UTC",
                "--no-cache", "--json",
            ],
            records_loader=loader,
            today=self.today,
        )
        self.assertEqual(rc, 0, err)
        loader.assert_called_once_with(sources=["ccr"], use_cache=False)
        data = json.loads(out)
        self.assertEqual(data["total_records"], 1)
        self.assertFalse(data["mix_complete"])
        self.assertIsNone(data["mix_cost_usd"])
        self.assertIsNone(data["savings_usd"])
        by_model = {r["model"]: r for r in data["allocations"]}
        self.assertFalse(by_model["vendor/model:v1.2_a-b"]["priced"])
        self.assertIsNone(by_model["vendor/model:v1.2_a-b"]["cost_usd"])
        self.assertTrue(by_model["claude-haiku-5.5"]["priced"])

        # Explicit --since / --until includes the older ccr record
        rc2, out2, err2 = _run_cli(
            [
                "compare", "--mix", "claude-haiku-5.5=100",
                "--source", "ccr", "--since", "2026-12-01", "--until", "2026-12-23",
                "--timezone", "Asia/Shanghai", "--json",
            ],
            records_loader=lambda **_kw: records,
            today=self.today,
        )
        self.assertEqual(rc2, 0, err2)
        self.assertEqual(json.loads(out2)["total_records"], 2)

    def test_mix_invalid_specs_exit_2_bilingual(self):
        bad_specs = [
            "",
            "   ",
            "claude-sonnet-5.5",
            "=50",
            "claude-sonnet-5.5=",
            "a=1=2",
            "a=1,,b=2",
            "a=1,",
            ",a=1",
            "a=0",
            "a=-10",
            "a=+10",
            "a=NaN",
            "a=Inf",
            "a=infinity",
            "a=1e3",
            "a=1_0",
            "a=1,a=2",
            "a=１０",
            "a\x1b[31m=1",
            "glm-5.4=50,glm-5.4\u202e=50",
            "a\u202e=1",
            "a\u200b=1",
            "\ufeffa=1",
            "a\u2028=1",
            "a\u2029=1",
            "x" * 129 + "=1",
            ",".join(f"m{i}=1" for i in range(33)),
            "a=1," * 1025,
        ]
        for lang, prefix in (("en", "error: "), ("zh", "参数错误：")):
            for spec in bad_specs:
                with self.subTest(lang=lang, spec=spec[:40]):
                    rc, out, err = _run_cli(
                        ["compare", "--demo", "--mix", spec, "--lang", lang],
                        today=self.today,
                    )
                    self.assertEqual(rc, 2)
                    self.assertEqual(out, "")
                    self.assertTrue(err.startswith(prefix), err)
                    self.assertEqual(len(err.splitlines()), 1, err)
                    self.assertNotIn("Traceback", err)

        # Duplicate across repeated flags
        rc_dup, out_dup, err_dup = _run_cli(
            ["compare", "--demo", "--mix", "a=1", "--mix", "a=2", "--lang", "zh"],
            today=self.today,
        )
        self.assertEqual(rc_dup, 2)
        self.assertEqual(out_dup, "")
        self.assertIn("参数错误：", err_dup)
        self.assertEqual(len(err_dup.splitlines()), 1)

    def test_mix_mutual_exclusions_exit_2_bilingual(self):
        conflicts = [
            ["--route", "claude-haiku-5.5"],
            ["--optimize"],
            ["--plan-roi"],
            ["--cache-sweep"],
            ["--under-usd", "5"],
            ["--by", "tool"],
            ["--same-vendor"],
            ["--ratio", "0.5"],
            ["--plan", "Pro=20"],
            ["--seats", "2"],
            ["--cache-hit", "50"],
            ["--models", "claude-haiku-5.5"],
            ["--format", "csv"],
        ]
        for lang, prefix in (("en", "error: "), ("zh", "参数错误：")):
            for extra in conflicts:
                with self.subTest(lang=lang, extra=extra):
                    rc, out, err = _run_cli(
                        ["compare", "--demo", "--mix", "claude-haiku-5.5=100", "--lang", lang, *extra],
                        today=self.today,
                    )
                    self.assertEqual(rc, 2)
                    self.assertEqual(out, "")
                    self.assertTrue(err.startswith(prefix), err)
                    self.assertEqual(len(err.splitlines()), 1, err)
                    self.assertNotIn("Traceback", err)

    def test_mix_terminal_sanitizes_ansi_bidi_and_host_paths(self):
        report = {
            "schema": compare_cli.MODEL_MIX_SCHEMA,
            "status": "ok",
            "total_records": 1,
            "total_tokens": {"input": 100, "output": 50, "cache_read": 0, "cache_write": 0, "reasoning": 0, "total": 150},
            "actual_cost_usd": 1.0,
            "actual_complete": True,
            "actual_priced_records": 1,
            "actual_unpriced_records": 0,
            "mix_cost_usd": 0.5,
            "mix_complete": True,
            "savings_usd": 0.5,
            "savings_pct": 50.0,
            "allocations": [
                {
                    "model": "\x1b[31m\x9b32m\u202e/Users/alice/secret/project",
                    "weight_pct": 100.0,
                    "allocated_tokens": {"total": 150},
                    "cost_usd": 0.5,
                    "effective_usd_per_1m": 3333.33,
                    "priced": True,
                }
            ],
        }
        rendered_en = compare_cli.format_model_mix_terminal(report, lang="en")
        rendered_en.encode("ascii")
        self.assertIn("[redacted]", rendered_en)
        self.assertNotIn("alice", rendered_en)
        self.assertNotIn("\x1b", rendered_en)
        self.assertNotIn("\x9b", rendered_en)
        self.assertNotIn("\u202e", rendered_en)

        rendered_zh = compare_cli.format_model_mix_terminal(report, lang="zh")
        self.assertIn("[redacted]", rendered_zh)
        self.assertNotIn("alice", rendered_zh)
        self.assertNotIn("\x1b", rendered_zh)
        self.assertNotIn("\u202e", rendered_zh)

    def test_mix_strict_cp1252_en_and_zh(self):
        spec = "claude-sonnet-5.5=60,claude-haiku-5.5=40"
        for lang in ("en", "zh"):
            for fmt_args in ([], ["--format", "md"], ["--json"]):
                with self.subTest(lang=lang, fmt_args=fmt_args):
                    rc, out, err = self._run_strict_cp1252(
                        ["compare", "--demo", "--mix", spec, "--lang", lang, *fmt_args],
                        today=self.today,
                    )
                    self.assertEqual(rc, 0, err)
                    self.assertEqual(err, "")
                    self.assertTrue(out.strip())
                    if fmt_args == ["--json"]:
                        parsed = json.loads(out)
                        self.assertEqual(parsed["schema"], compare_cli.MODEL_MIX_SCHEMA)
                    if lang == "en":
                        out.encode("ascii")

    def test_mix_cli_help_and_subprocess_windows_env(self):
        rc_help, help_out, help_err = _run_cli(["compare", "--help", "--lang", "en"])
        self.assertEqual(rc_help, 0, help_err)
        self.assertIn("--mix", help_out)

        with tempfile.TemporaryDirectory() as tmp:
            env = {
                "PYTHONPATH": str(SRC),
                "TOKENS_LANG": "en",
                "HOME": tmp,
                "USERPROFILE": tmp,
                "XDG_CACHE_HOME": os.path.join(tmp, "cache"),
                "XDG_CONFIG_HOME": os.path.join(tmp, "config"),
                "APPDATA": os.path.join(tmp, "appdata"),
                "LOCALAPPDATA": os.path.join(tmp, "localappdata"),
            }
            for key in ("SystemRoot", "SYSTEMROOT", "WINDIR", "PATHEXT", "COMSPEC", "PATH"):
                if key in os.environ:
                    env[key] = os.environ[key]
            proc = subprocess.run(
                [
                    sys.executable, "-m", "tokens_cli.cli",
                    "compare", "--demo", "--mix", "claude-sonnet-5.5=70,claude-haiku-5.5=30", "--json",
                ],
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=15,
                check=False,
            )
        self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)
        parsed = json.loads(proc.stdout)
        self.assertEqual(parsed["schema"], compare_cli.MODEL_MIX_SCHEMA)
        self.assertEqual(parsed["status"], "ok")

    def test_simulate_model_mix_actual_record_rates_vs_target_replay(self):
        from tokens_cli import config, outcomes, pricing_catalog

        with tempfile.TemporaryDirectory() as tmp:
            orig_cache_dir = config.CACHE_DIR
            config.CACHE_DIR = tmp
            outcomes._reference_rates._catalog_sig = None
            outcomes._reference_rates._cache = None
            outcomes._reference_rates._gemini_alias_keys = frozenset()
            try:
                pricing_catalog.save_catalog({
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
                        "deepseek/deepseek-v4.1-flash-free": {
                            "vendor": "deepseek",
                            "rates": ["0.5", "2", "", "", ""],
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
                }, cache_dir=tmp)
                outcomes._reference_rates._catalog_sig = None
                outcomes._reference_rates._cache = None
                rates_now = outcomes._reference_rates()

                records = [
                    {
                        "source": "antigravity", "model": "gemini-4-neon-s", "neon_reference": True,
                        "input": 1_000_000, "output": 0, "cache_read": 0, "cache_write": 0, "total": 1_000_000,
                        "billing": {"v": 1, "uncertain": False, "parts": [1_000_000, 0, 0, 0, 0]},
                    },
                    {
                        "source": "opencode", "model": "deepseek-v4.1-flash-free", "zen_free": True,
                        "input": 1_000_000, "output": 0, "cache_read": 0, "cache_write": 0, "total": 1_000_000,
                        "billing": {"v": 1, "uncertain": False, "parts": [1_000_000, 0, 0, 0, 0]},
                    },
                    {
                        "source": "codex", "model": "openai/gpt-bare-only",
                        "input": 1_000_000, "output": 0, "cache_read": 0, "cache_write": 0, "total": 1_000_000,
                        "billing": {"v": 1, "uncertain": False, "parts": [1_000_000, 0, 0, 0, 0]},
                    },
                    {
                        "source": "opencode", "model": "gemini-4-alias",
                        "input": 1_000_000, "output": 0, "cache_read": 0, "cache_write": 0, "total": 1_000_000,
                        "billing": {"v": 1, "uncertain": False, "parts": [1_000_000, 0, 0, 0, 0]},
                    },
                ]
                # Injected _RatesTable preserves LiteLLM gating, zen_free, neon_reference, and reverse bare lookup.
                rep = compare_cli.simulate_model_mix(
                    records, {"openai/gpt-bare-only": 100}, rates_table=rates_now,
                )
                self.assertEqual(3, rep["actual_priced_records"])
                self.assertEqual(1, rep["actual_unpriced_records"])
                # Actual priced: neon $3 + zen $0 + bare $2 = $5.0; mix replays all 4M onto openai/gpt-bare-only ($8.0).
                self.assertAlmostEqual(5.0, rep["actual_cost_usd"], places=6)
                self.assertTrue(rep["mix_complete"])
                self.assertAlmostEqual(8.0, rep["mix_cost_usd"], places=6)
                # Target model name alone never inherits antigravity neon_reference or zen_free,
                # whereas legitimate LiteLLM gemini/ alias targets price identically across
                # rates_table=None, injected _RatesTable, and plain dict.
                rep_target_blocked = compare_cli.simulate_model_mix(
                    records[:1], {"gemini-4-neon-s": 50, "deepseek-v4.1-flash-free": 50}, rates_table=rates_now,
                )
                alloc_by_model = {row["model"]: row for row in rep_target_blocked["allocations"]}
                self.assertFalse(rep_target_blocked["mix_complete"])
                self.assertFalse(alloc_by_model["gemini-4-neon-s"]["priced"])
                # deepseek-v4.1-flash-free uses OpenRouter catalog ($0.5/M * 0.5M = $0.25), never zen_free ($0).
                self.assertTrue(alloc_by_model["deepseek-v4.1-flash-free"]["priced"])
                self.assertAlmostEqual(0.25, alloc_by_model["deepseek-v4.1-flash-free"]["cost_usd"], places=6)

                gem_rec = {
                    "source": "gemini", "model": "gemini-4-alias",
                    "input": 1_000_000, "output": 0, "cache_read": 0, "cache_write": 0, "total": 1_000_000,
                    "billing": {"v": 1, "uncertain": False, "parts": [1_000_000, 0, 0, 0, 0]},
                }
                mix_default_gem = compare_cli.simulate_model_mix([gem_rec], {"gemini-4-alias": 100})
                mix_injected_gem = compare_cli.simulate_model_mix(
                    [gem_rec], {"gemini-4-alias": 100}, rates_table=rates_now,
                )
                mix_plain_gem = compare_cli.simulate_model_mix(
                    [gem_rec], {"gemini-4-alias": 100}, rates_table=dict(rates_now),
                )
                for res in (mix_default_gem, mix_injected_gem, mix_plain_gem):
                    self.assertTrue(res["actual_complete"])
                    self.assertAlmostEqual(1.5, res["actual_cost_usd"], places=6)
                    self.assertTrue(res["mix_complete"])
                    self.assertAlmostEqual(1.5, res["mix_cost_usd"], places=6)
                    self.assertAlmostEqual(0.0, res["savings_usd"], places=6)

                # Malformed _RatesTable: orphan catalog_bare_entries and all-None catalog entries
                # are dropped during sanitization and never shadow neon_reference or price 0-token rows.
                from decimal import Decimal
                corrupt_table = outcomes._RatesTable(
                    {
                        "gpt-orphan": "CORRUPT",
                        "gemini-4-neon-s": ["bad", -1, float("nan"), True, None],
                        "bad-bare": ["bad", None, None, None, None],
                        "claude-opus-5.5": [Decimal("4"), Decimal("20"), None, None, None],
                    },
                    catalog_keys={"gpt-orphan", "gemini-4-neon-s", "bad-bare"},
                    gemini_alias_keys={"gemini-4-neon-s"},
                    catalog_bare_entries={
                        "gpt-orphan": ("openai", [Decimal("2"), Decimal("8"), None, None, None], False),
                        "bad-bare": ("openai", ["bad", None, None, None, None], False),
                    },
                )
                sanitized_corrupt = compare_cli._sanitize_injected_rates_table(corrupt_table)
                self.assertNotIn("gpt-orphan", sanitized_corrupt)
                self.assertNotIn("gpt-orphan", sanitized_corrupt.catalog_bare_entries)
                self.assertNotIn("gemini-4-neon-s", sanitized_corrupt)
                self.assertNotIn("gemini-4-neon-s", sanitized_corrupt.catalog_keys)
                self.assertNotIn("bad-bare", sanitized_corrupt)
                self.assertNotIn("bad-bare", sanitized_corrupt.catalog_bare_entries)

                # Orphan bare entry stays unpriced; valid neon_reference is NOT shadowed by all-None catalog.
                orphan_rec = {
                    "source": "codex", "model": "openai/gpt-orphan",
                    "input": 1_000_000, "output": 0, "cache_read": 0, "cache_write": 0, "total": 1_000_000,
                    "billing": {"v": 1, "uncertain": False, "parts": [1_000_000, 0, 0, 0, 0]},
                }
                zero_bad_bare = {
                    "source": "codex", "model": "openai/bad-bare",
                    "input": 0, "output": 0, "cache_read": 0, "cache_write": 0, "total": 0,
                    "billing": {"v": 1, "uncertain": False, "parts": [0, 0, 0, 0, 0]},
                }
                rep_corrupt = compare_cli.simulate_model_mix(
                    [records[0], orphan_rec, zero_bad_bare],
                    {"claude-opus-5.5": 100},
                    rates_table=corrupt_table,
                )
                self.assertEqual(1, rep_corrupt["actual_priced_records"])
                self.assertEqual(2, rep_corrupt["actual_unpriced_records"])
                self.assertAlmostEqual(3.0, rep_corrupt["actual_cost_usd"], places=6)
            finally:
                config.CACHE_DIR = orig_cache_dir
                outcomes._reference_rates._catalog_sig = None
                outcomes._reference_rates._cache = None
                outcomes._reference_rates._gemini_alias_keys = frozenset()


if __name__ == "__main__":
    unittest.main()
