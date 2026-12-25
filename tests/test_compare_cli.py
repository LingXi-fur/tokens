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


if __name__ == "__main__":
    unittest.main()
