from tests import _hermetic  # noqa: F401

import contextlib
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
    cli,
    config,
    dashboard_payload,
    dashboard_wire,
    line,
    live_dashboard,
    outcomes,
    pricing_catalog,
    readers,
)

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"


def _make_record(day, model, inp, *, source="claude", ts=None):
    rec = {
        "date": day,
        "source": source,
        "model": model,
        "input": inp,
        "output": 0,
        "cache_read": 0,
        "cache_write": 0,
        "thoughts": 0,
        "total": inp,
        "billing": {
            "v": readers.BILLING_SCHEMA,
            "parts": [inp, 0, 0, 0, 0],
            "uncertain": False,
        },
    }
    if ts is not None:
        rec["timestamp"] = ts
    return rec


def _run_cli(argv):
    stdout = io.StringIO()
    stderr = io.StringIO()
    code = 0
    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        try:
            code = cli.main(argv)
        except SystemExit as exc:
            code = exc.code if isinstance(exc.code, int) else 1
    return code, stdout.getvalue(), stderr.getvalue()


class _TempCacheMixin:
    def setUp(self):
        super().setUp()
        self._tmp = tempfile.TemporaryDirectory(prefix="tokens-budget-test-")
        self.cache_dir = self._tmp.name
        self._cache_patch = mock.patch.object(config, "CACHE_DIR", self.cache_dir)
        self._cache_patch.start()
        self.addCleanup(self._cache_patch.stop)
        self.addCleanup(self._tmp.cleanup)


class BudgetConfigTests(_TempCacheMixin, unittest.TestCase):
    def test_set_status_clear_lifecycle_and_permissions(self):
        code, out, err = _run_cli(["budget", "set", "--monthly", "100", "--daily", "12.5", "--json"])
        self.assertEqual(0, code, err)
        self.assertEqual("", err)
        saved = json.loads(out)
        self.assertEqual(1, saved["schema"])
        self.assertEqual(100.0, saved["monthly_usd"])
        self.assertEqual(12.5, saved["daily_usd"])
        self.assertEqual(80, saved["warn_percent"])
        self.assertTrue(saved["updated_at"].endswith("Z"))

        cfg_path = Path(self.cache_dir) / budget_cli.CACHE_NAME
        self.assertTrue(cfg_path.is_file())
        if os.name == "posix":
            mode = stat.S_IMODE(cfg_path.stat().st_mode)
            self.assertEqual(0o600, mode)
        leftovers = [p.name for p in Path(self.cache_dir).iterdir() if p.name.startswith(".budget-")]
        self.assertEqual([], leftovers)

        on_disk = json.loads(cfg_path.read_text(encoding="utf-8"))
        self.assertEqual(
            {"schema", "monthly_usd", "daily_usd", "warn_percent", "updated_at"},
            set(on_disk.keys()),
        )

        # Partial update preserves unspecified fields.
        code, out, err = _run_cli(["budget", "set", "--warn-pct", "90", "--json"])
        self.assertEqual(0, code, err)
        updated = json.loads(out)
        self.assertEqual(100.0, updated["monthly_usd"])
        self.assertEqual(12.5, updated["daily_usd"])
        self.assertEqual(90, updated["warn_percent"])

        code, out, err = _run_cli(["budget", "set", "--daily", "20", "--json"])
        self.assertEqual(0, code, err)
        updated2 = json.loads(out)
        self.assertEqual(100.0, updated2["monthly_usd"])
        self.assertEqual(20.0, updated2["daily_usd"])
        self.assertEqual(90, updated2["warn_percent"])

        # Clear is idempotent.
        code, out, err = _run_cli(["budget", "clear", "--json"])
        self.assertEqual(0, code, err)
        self.assertTrue(json.loads(out)["removed"])
        self.assertFalse(cfg_path.exists())

        code, out, err = _run_cli(["budget", "clear", "--json"])
        self.assertEqual(0, code, err)
        self.assertFalse(json.loads(out)["removed"])

    def test_unconfigured_status_prints_localized_hint(self):
        code, out, err = _run_cli(["budget"])
        self.assertEqual(0, code, err)
        self.assertIn("tokens budget set --monthly 100", out)

        code, out, err = _run_cli(["budget", "status", "--lang", "zh"])
        self.assertEqual(0, code, err)
        self.assertIn("tokens budget set --monthly 100", out)
        self.assertIn("尚未设置预算", out)

        with mock.patch("tokens_cli.sources.resolve", return_value=([], [], [], False)):
            code, out, err = _run_cli(["budget", "--json"])
        self.assertEqual(0, code, err)
        data = json.loads(out)
        self.assertFalse(data["configured"])
        self.assertIsNone(data["monthly_usd"])
        self.assertIsNone(data["daily_usd"])
        self.assertFalse(data["warn"])

    def test_invalid_arguments_exit_2_single_line(self):
        bad_cases = [
            ["budget", "set"],
            ["budget", "set", "--warn-pct", "90"],
            ["budget", "set", "--monthly", "0"],
            ["budget", "set", "--monthly", "-5"],
            ["budget", "set", "--monthly=inf"],
            ["budget", "set", "--monthly=-inf"],
            ["budget", "set", "--monthly", "nan"],
            ["budget", "set", "--daily", "0"],
            ["budget", "set", "--daily", "-1"],
            ["budget", "set", "--daily=inf"],
            ["budget", "set", "--daily", "nan"],
            ["budget", "set", "--warn-pct", "0"],
            ["budget", "set", "--warn-pct", "101"],
            ["budget", "set", "--warn-pct", "80.5"],
            ["budget", "set", "--monthly", "abc"],
            ["budget", "bogus"],
        ]
        for argv in bad_cases:
            with self.subTest(argv=argv):
                code, _out, err = _run_cli(argv)
                self.assertEqual(2, code, f"expected exit 2 for {argv}, got {code}")
                lines = [ln for ln in err.splitlines() if ln.strip()]
                self.assertEqual(1, len(lines), f"expected single-line stderr for {argv}: {err!r}")

    def test_chinese_error_localization(self):
        code, _out, err = _run_cli(["budget", "set", "--monthly", "-5", "--lang", "zh"])
        self.assertEqual(2, code)
        self.assertIn("参数错误：", err)

        code, _out, err = _run_cli(["budget", "set", "--warn-pct", "85", "--lang", "zh"])
        self.assertEqual(2, code)
        self.assertIn("参数错误：", err)

    def test_corrupt_or_invalid_config_treated_as_unconfigured(self):
        cfg_path = Path(self.cache_dir) / budget_cli.CACHE_NAME
        for raw in (
            "{bad json",
            json.dumps({"schema": 2, "monthly_usd": 100, "updated_at": "2026-12-01T00:00:00Z"}),
            json.dumps({"schema": 1, "monthly_usd": -10, "updated_at": "2026-12-01T00:00:00Z"}),
            json.dumps({"schema": 1, "monthly_usd": None, "daily_usd": None, "updated_at": "2026-12-01T00:00:00Z"}),
            json.dumps({"schema": 1, "monthly_usd": 100, "warn_percent": 101, "updated_at": "2026-12-01T00:00:00Z"}),
            json.dumps({"schema": 1, "monthly_usd": 100, "warn_percent": True, "updated_at": "2026-12-01T00:00:00Z"}),
        ):
            cfg_path.write_text(raw, encoding="utf-8")
            self.assertIsNone(budget_cli.load_budget(cache_dir=self.cache_dir))
            self.assertIsNone(line.load_budget_config(cache_dir=self.cache_dir))


class BudgetMathTests(_TempCacheMixin, unittest.TestCase):
    def _pick_priced_model(self):
        table = outcomes._reference_rates()
        for model, rates in sorted(table.items()):
            if rates[0] is not None and rates[0] > 0:
                return model, rates[0]
        self.fail("no built-in priced model found")

    def test_monthly_daily_burn_projection_and_unpriced_tokens(self):
        model, input_rate = self._pick_priced_model()
        # Construct records so exact USD is easy to verify.
        # Cost for 1_000_000 input tokens = input_rate USD.
        today = date(2026, 12, 10)  # 10/31 days elapsed, 21 left
        records = [
            # Prior month: must be excluded.
            _make_record("2026-11-30", model, 10_000_000),
            # Earlier this month.
            _make_record("2026-12-02", model, 2_000_000),
            # Today (priced).
            _make_record("2026-12-10", model, 1_000_000),
            # Today (unpriced).
            _make_record("2026-12-10", "unknown-unpriced-xyz", 500_000),
        ]
        expected_today = float(input_rate)
        expected_month = float(input_rate * Decimal(3))
        monthly_limit = round(expected_month / 0.85, 6)  # ~85% used -> warn=True
        cfg = {
            "schema": 1,
            "monthly_usd": monthly_limit,
            "daily_usd": round(expected_today * 2.0, 6),
            "warn_percent": 80,
            "updated_at": "2026-12-10T00:00:00Z",
        }
        report = budget_cli.compute_status(records, today=today, tz_name="UTC", budget_cfg=cfg)
        self.assertTrue(report["configured"])
        self.assertEqual("2026-12", report["month"])
        self.assertEqual(10, report["days_elapsed"])
        self.assertEqual(31, report["days_in_month"])
        self.assertEqual(21, report["days_left"])
        self.assertAlmostEqual(expected_today, report["today_spent_usd"], places=4)
        self.assertAlmostEqual(expected_month, report["month_spent_usd"], places=4)
        self.assertAlmostEqual(expected_month / 10.0, report["daily_burn_usd"], places=4)
        self.assertAlmostEqual(expected_month / 10.0 * 31.0, report["projected_month_usd"], places=4)
        self.assertGreaterEqual(report["month_percent"], 80.0)
        self.assertTrue(report["warn"])
        self.assertEqual(500_000, report["unpriced_tokens"])
        self.assertEqual(500_000, report["today_unpriced_tokens"])
        self.assertEqual(3_000_000, report["priced_tokens"])

        rendered_en = budget_cli.format_status(report, lang="en")
        self.assertIn("[", rendered_en)
        self.assertIn("⚠", rendered_en)
        self.assertIn("500,000", rendered_en)
        rendered_zh = budget_cli.format_status(report, lang="zh")
        self.assertIn("⚠", rendered_zh)
        self.assertIn("预计月末", rendered_zh)

    def test_cached_catalog_rates_are_used(self):
        fake_model = "synthetic-catalog-model-budget"
        catalog = {
            "schema": 1,
            "updated_at": "2026-12-10T00:00:00Z",
            "sources": ["official"],
            "prices": {
                fake_model: {
                    "vendor": "synthetic",
                    "rates": ["2.5", "0", "0", "0", "0"],
                    "catalog": "official_catalog",
                    "catalog_label": "tokens pricing.json",
                    "date": "2026-12-10",
                    "tier": "test",
                }
            },
        }
        pricing_catalog.save_catalog(catalog, cache_dir=self.cache_dir)
        records = [
            _make_record("2026-12-10", fake_model, 2_000_000),
        ]
        report = budget_cli.compute_status(records, today=date(2026, 12, 10), tz_name="UTC")
        self.assertAlmostEqual(5.0, report["month_spent_usd"], places=6)
        self.assertEqual(0, report["unpriced_tokens"])

    def test_progress_bar_is_ascii_and_clamped(self):
        self.assertEqual("[----------]", budget_cli.progress_bar(0, width=10))
        self.assertEqual("[##########]", budget_cli.progress_bar(100, width=10))
        self.assertEqual("[##########]", budget_cli.progress_bar(250, width=10))
        self.assertEqual("[----------]", budget_cli.progress_bar(-5, width=10))
        bar = budget_cli.progress_bar(42, width=10)
        self.assertTrue(all(ch in "[]#-" for ch in bar))
        self.assertEqual("[####------]", bar)

    def test_by_source_sorting_shares_and_unpriced_only(self):
        fake_model = "synthetic-attr-model"
        pricing_catalog.save_catalog({
            "schema": 1,
            "updated_at": "2026-12-10T00:00:00Z",
            "sources": ["official"],
            "prices": {
                fake_model: {
                    "vendor": "synthetic",
                    "rates": ["10", "0", "0", "0", "0"],
                    "catalog": "official_catalog",
                    "catalog_label": "tokens pricing.json",
                    "date": "2026-12-10",
                    "tier": "test",
                }
            },
        }, cache_dir=self.cache_dir)

        today = date(2026, 12, 10)
        records = [
            # Prior month record must be excluded from by_source.
            _make_record("2026-11-30", fake_model, 5_000_000, source="gemini"),
            # Current month multi-source records:
            # claude: $20.00 (50.0%)
            _make_record("2026-12-05", fake_model, 2_000_000, source="claude"),
            # codex: $10.00 (25.0%)
            _make_record("2026-12-06", fake_model, 1_000_000, source="codex"),
            # opencode: $10.00 (25.0%) + unpriced tokens -> must sort before codex on tie-break!
            _make_record("2026-12-07", fake_model, 1_000_000, source="opencode"),
            _make_record("2026-12-07", "unpriced-a", 100_000, source="opencode"),
            # unpriced-only sources sorted by (-unpriced_tokens, source)
            _make_record("2026-12-08", "unpriced-b", 300_000, source="pi"),
            _make_record("2026-12-08", "unpriced-c", 300_000, source="cline"),
            # zero-token zero-cost source must be omitted.
            _make_record("2026-12-09", fake_model, 0, source="qwen"),
        ]
        report = budget_cli.compute_status(records, today=today, tz_name="UTC")
        self.assertEqual(
            [row["source"] for row in report["by_source"]],
            ["claude", "opencode", "codex", "cline", "pi"],
        )
        by_map = {row["source"]: row for row in report["by_source"]}
        self.assertEqual(by_map["claude"], {
            "source": "claude",
            "spent_usd": 20.0,
            "share_pct": 50.0,
            "priced_tokens": 2_000_000,
            "unpriced_tokens": 0,
        })
        self.assertEqual(by_map["opencode"], {
            "source": "opencode",
            "spent_usd": 10.0,
            "share_pct": 25.0,
            "priced_tokens": 1_000_000,
            "unpriced_tokens": 100_000,
        })
        self.assertEqual(by_map["codex"]["spent_usd"], 10.0)
        self.assertEqual(by_map["codex"]["share_pct"], 25.0)
        self.assertEqual(by_map["cline"]["spent_usd"], 0.0)
        self.assertEqual(by_map["cline"]["share_pct"], 0.0)
        self.assertEqual(by_map["cline"]["unpriced_tokens"], 300_000)
        self.assertEqual(by_map["pi"]["spent_usd"], 0.0)
        self.assertEqual(by_map["pi"]["share_pct"], 0.0)
        self.assertEqual(by_map["pi"]["unpriced_tokens"], 300_000)

        # Unpriced-only month (month_spent_usd == 0) must keep share_pct == 0.0.
        only_unpriced = [
            _make_record("2026-12-10", "unknown-x", 400_000, source="gemini"),
            _make_record("2026-12-10", "unknown-y", 200_000, source="claude"),
        ]
        u_report = budget_cli.compute_status(only_unpriced, today=today, tz_name="UTC")
        self.assertEqual(0.0, u_report["month_spent_usd"])
        self.assertEqual([r["source"] for r in u_report["by_source"]], ["gemini", "claude"])
        self.assertTrue(all(r["share_pct"] == 0.0 for r in u_report["by_source"]))

    def test_projected_cap_day_boundaries_and_leap_year(self):
        # Already at limit -> today, 0
        self.assertEqual(
            ("2026-12-10", 0),
            budget_cli._project_cap_hit(date(2026, 12, 10), 31, 100.0, 100.0, 10.0),
        )
        # Already over limit -> today, 0
        self.assertEqual(
            ("2026-12-10", 0),
            budget_cli._project_cap_hit(date(2026, 12, 10), 31, 100.0, 125.0, 12.5),
        )
        # Exact hit on last day of month (29 + 2 == 31)
        self.assertEqual(
            ("2026-12-31", 2),
            budget_cli._project_cap_hit(date(2026, 12, 29), 31, 100.0, 96.0, 2.0),
        )
        # One day past last day of month (29 + 3 == 32 > 31) -> None
        self.assertEqual(
            (None, None),
            budget_cli._project_cap_hit(date(2026, 12, 29), 31, 100.0, 94.0, 2.0),
        )
        # On track well under monthly cap -> None
        self.assertEqual(
            (None, None),
            budget_cli._project_cap_hit(date(2026, 12, 10), 31, 500.0, 50.0, 5.0),
        )
        # Zero burn -> None
        self.assertEqual(
            (None, None),
            budget_cli._project_cap_hit(date(2026, 12, 10), 31, 100.0, 0.0, 0.0),
        )
        # Unconfigured monthly limit -> None
        self.assertEqual(
            (None, None),
            budget_cli._project_cap_hit(date(2026, 12, 10), 31, None, 50.0, 5.0),
        )
        # Leap year Feb 29 exact hit (2024 is a leap year: 29 days in Feb)
        self.assertEqual(
            ("2024-02-29", 2),
            budget_cli._project_cap_hit(date(2024, 2, 27), 29, 60.0, 56.0, 2.0),
        )
        # Leap year Feb 29 overflow -> None
        self.assertEqual(
            (None, None),
            budget_cli._project_cap_hit(date(2024, 2, 27), 29, 60.0, 54.0, 2.0),
        )
        # Exact Decimal check avoids float (1.0 - 0.7) / 0.3 == 1.0000000000000002
        self.assertEqual(
            ("2026-12-11", 1),
            budget_cli._project_cap_hit(date(2026, 12, 10), 31, 1.0, 0.7, 0.3),
        )

        # End-to-end through compute_status on leap day window
        leap_model = "synthetic-leap-model"
        pricing_catalog.save_catalog({
            "schema": 1,
            "updated_at": "2024-02-27T00:00:00Z",
            "sources": ["official"],
            "prices": {
                leap_model: {
                    "vendor": "synthetic",
                    "rates": ["1", "0", "0", "0", "0"],
                    "catalog": "official_catalog",
                    "catalog_label": "tokens pricing.json",
                    "date": "2024-02-27",
                    "tier": "test",
                }
            },
        }, cache_dir=self.cache_dir)
        cfg = {
            "schema": 1,
            "monthly_usd": 58.0,
            "daily_usd": None,
            "warn_percent": 80,
            "updated_at": "2024-02-27T00:00:00Z",
        }
        # $54 over 27 days -> $2.00/day -> $4 remaining -> 2 days -> 2024-02-29
        rep = budget_cli.compute_status(
            [_make_record("2024-02-10", leap_model, 54_000_000, source="claude")],
            today=date(2024, 2, 27),
            tz_name="UTC",
            budget_cfg=cfg,
        )
        self.assertEqual(29, rep["days_in_month"])
        self.assertEqual("2024-02-29", rep["projected_cap_day"])
        self.assertEqual(2, rep["days_until_cap"])

    def test_status_and_check_formatting_cap_hit_sources_and_escaping(self):
        base = {
            "schema": 1,
            "configured": True,
            "timezone": "UTC",
            "month": "2026-12",
            "today": "2026-12-24",
            "days_elapsed": 24,
            "days_in_month": 31,
            "days_left": 7,
            "monthly_usd": 100.0,
            "month_spent_usd": 84.50,
            "month_percent": 84.5,
            "daily_usd": 10.0,
            "today_spent_usd": 6.40,
            "daily_percent": 64.0,
            "warn_percent": 80,
            "warn": True,
            "daily_burn_usd": 3.520833,
            "projected_month_usd": 109.145833,
            "projected_cap_day": "2026-12-29",
            "days_until_cap": 5,
            "by_source": [
                {"source": "claude", "spent_usd": 52.30, "share_pct": 61.9, "priced_tokens": 100, "unpriced_tokens": 0},
                {"source": "codex", "spent_usd": 21.40, "share_pct": 25.3, "priced_tokens": 50, "unpriced_tokens": 0},
                {"source": "gemini", "spent_usd": 7.80, "share_pct": 9.2, "priced_tokens": 30, "unpriced_tokens": 0},
                {"source": "opencode", "spent_usd": 2.00, "share_pct": 2.4, "priced_tokens": 20, "unpriced_tokens": 0},
                {"source": "qwen", "spent_usd": 1.00, "share_pct": 1.2, "priced_tokens": 10, "unpriced_tokens": 0},
                {"source": "pi", "spent_usd": 0.0, "share_pct": 0.0, "priced_tokens": 0, "unpriced_tokens": 500},
            ],
            "unpriced_tokens": 500,
            "today_unpriced_tokens": 0,
            "priced_tokens": 210,
            "today_priced_tokens": 10,
            "updated_at": None,
        }
        status_en = budget_cli.format_status(base, lang="en")
        self.assertIn("Est. cap hit: 2026-12-29 (5d)", status_en)
        self.assertIn("Sources:  Claude Code $52.30 (61.9%) · Codex $21.40 (25.3%)", status_en)
        self.assertNotIn("Qwen Code", status_en)  # top 4 only
        self.assertNotIn("Pi $0.00", status_en)   # spend > 0 only

        status_zh = budget_cli.format_status(base, lang="zh")
        self.assertIn("预计触顶：2026-12-29（5 天后）", status_zh)
        self.assertIn("来源构成：Claude Code $52.30 (61.9%)", status_zh)

        # ASCII stream falls back to '|' instead of '·'
        class _AsciiStream(io.StringIO):
            encoding = "ascii"

        status_ascii = budget_cli.format_status(base, lang="en", stream=_AsciiStream())
        self.assertIn("| Est. cap hit: 2026-12-29 (5d)", status_ascii)
        self.assertIn("Claude Code $52.30 (61.9%) | Codex $21.40 (25.3%)", status_ascii)

        # cp1252 encoding safety for English Sources + cap-hit lines
        for line_text in status_en.splitlines():
            if "Sources:" in line_text or "Pace:" in line_text:
                line_text.encode("cp1252")

        # Already reached cap -> Monthly cap reached / 已达本月上限
        reached = dict(base, projected_cap_day="2026-12-24", days_until_cap=0, month_spent_usd=100.0, month_percent=100.0)
        self.assertIn("Monthly cap reached", budget_cli.format_status(reached, lang="en"))
        self.assertIn("已达本月上限", budget_cli.format_status(reached, lang="zh"))

        # On track -> no cap-hit suffix
        on_track = dict(base, projected_cap_day=None, days_until_cap=None)
        self.assertNotIn("Est. cap hit", budget_cli.format_status(on_track, lang="en"))
        self.assertNotIn("Monthly cap reached", budget_cli.format_status(on_track, lang="en"))
        self.assertNotIn("预计触顶", budget_cli.format_status(on_track, lang="zh"))
        self.assertNotIn("已达本月上限", budget_cli.format_status(on_track, lang="zh"))

        # Check term + GitHub summary (including markdown escaping of hostile source label)
        check_res = budget_cli.compute_check(base)
        term_en = budget_cli.format_check_term(check_res, lang="en")
        self.assertIn("Est. cap hit: 2026-12-29 (5d)", term_en)
        self.assertIn("Sources:  Claude Code $52.30 (61.9%)", term_en)
        term_zh = budget_cli.format_check_term(check_res, lang="zh")
        self.assertIn("预计触顶：2026-12-29（5 天后）", term_zh)
        self.assertIn("来源构成：", term_zh)

        hostile = dict(
            base,
            by_source=[
                {"source": "bad*tool_[x]|y<z>", "spent_usd": 50.0, "share_pct": 100.0, "priced_tokens": 10, "unpriced_tokens": 0},
            ],
        )
        gh_res = budget_cli.compute_check(hostile)
        gh_en = budget_cli.format_check_github_summary(gh_res, lang="en")
        self.assertIn("· Est. cap hit: 2026-12-29 (5d)", gh_en)
        self.assertIn(r"- Top sources: bad\*tool\_\[x\]\|y\<z\> $50.00 (100.0%)", gh_en)
        gh_zh = budget_cli.format_check_github_summary(budget_cli.compute_check(reached), lang="zh")
        self.assertIn("· 已达本月上限", gh_zh)
        self.assertIn("- 主要来源：Claude Code $52.30 (61.9%)", gh_zh)

        # Unpriced-only -> no Sources bullet / line
        no_priced = dict(base, by_source=[
            {"source": "pi", "spent_usd": 0.0, "share_pct": 0.0, "priced_tokens": 0, "unpriced_tokens": 500},
        ])
        no_priced_check = budget_cli.compute_check(no_priced)
        self.assertNotIn("Sources:", budget_cli.format_check_term(no_priced_check, lang="en"))
        self.assertNotIn("Top sources:", budget_cli.format_check_github_summary(no_priced_check, lang="en"))


class LineBudgetIntegrationTests(_TempCacheMixin, unittest.TestCase):
    def test_format_budget_variants(self):
        self.assertEqual("", line.format_budget(None))
        self.assertEqual("", line.format_budget({}))
        self.assertEqual(
            "$42.10/$100 (42%)",
            line.format_budget({
                "monthly_usd": 100.0,
                "month_spent_usd": 42.1,
                "month_percent": 42.1,
                "daily_usd": None,
                "today_spent_usd": 3.0,
                "daily_percent": None,
                "warn_percent": 80,
                "warn": False,
            }),
        )
        self.assertEqual(
            "⚠ $85.00/$100 (85%)",
            line.format_budget({
                "monthly_usd": 100.0,
                "month_spent_usd": 85.0,
                "month_percent": 85.0,
                "daily_usd": None,
                "today_spent_usd": 10.0,
                "daily_percent": None,
                "warn_percent": 80,
                "warn": True,
            }),
        )
        # Daily fallback when only daily is configured.
        self.assertEqual(
            "$3.50/$10 (35%)",
            line.format_budget({
                "monthly_usd": None,
                "month_spent_usd": 42.1,
                "month_percent": None,
                "daily_usd": 10.0,
                "today_spent_usd": 3.5,
                "daily_percent": 35.0,
                "warn_percent": 80,
                "warn": False,
            }),
        )
        self.assertEqual(
            "⚠ $9.25/$10.50 (88%)",
            line.format_budget({
                "monthly_usd": None,
                "month_spent_usd": 42.1,
                "month_percent": None,
                "daily_usd": 10.5,
                "today_spent_usd": 9.25,
                "daily_percent": 88.1,
                "warn_percent": 80,
                "warn": True,
            }),
        )

    def test_format_line_budget_placeholder_and_default_unchanged(self):
        now = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
        base = {
            "has_snapshot": True,
            "cost_usd": 5.0,
            "tokens": 1000,
            "top_source": "claude",
            "top_source_label": "Claude",
            "top_share": 1.0,
            "unpriced_share": 0.0,
            "delta_pct": None,
            "generated_at": "2026-12-10T11:59:00+00:00",
            "budget": {
                "monthly_usd": 100.0,
                "month_spent_usd": 42.1,
                "month_percent": 42.1,
                "daily_usd": None,
                "today_spent_usd": 5.0,
                "daily_percent": None,
                "warn_percent": 80,
                "warn": False,
            },
        }
        # Default format is unchanged even when budget is present.
        self.assertEqual(
            "$5.00 today · Claude 100%",
            line.format_line(base, lang="en", now=now),
        )
        # Custom template renders {budget}.
        self.assertEqual(
            "$5.00 | $42.10/$100 (42%)",
            line.format_line(base, fmt="{cost} | {budget}", now=now),
        )
        # No budget renders empty string.
        no_budget = dict(base, budget=None)
        self.assertEqual("", line.format_line(no_budget, fmt="{budget}", now=now))

    def test_help_lists_budget_placeholder(self):
        for lang in ("en", "zh"):
            code, out, _err = _run_cli(["line", "--help", "--lang", lang])
            self.assertEqual(0, code)
            self.assertIn("{budget}", out)
            self.assertIn("{budget}", cli._HELP_TEXT[lang]["format"])

    def test_live_dashboard_line_includes_budget_from_memory_only(self):
        table = outcomes._reference_rates()
        model = next(m for m, r in sorted(table.items()) if r[0] is not None and r[0] > 0)
        rate = float(table[model][0])
        records = [
            _make_record("2026-11-28", model, 5_000_000, ts="2026-11-28T10:00:00Z"),
            _make_record("2026-12-03", model, 2_000_000, ts="2026-12-03T10:00:00Z"),
            _make_record("2026-12-10", model, 1_000_000, ts="2026-12-10T10:00:00Z"),
        ]
        payload = dashboard_payload.build_payload(
            records,
            since="2026-11-01",
            until="2026-12-10",
            sources=["claude"],
            generated_at=datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc),
            include_quota=False,
            atb_background=True,
        )
        wire = dashboard_wire.encode_payload(payload)
        dash = live_dashboard.LiveDashboard(["claude"])
        dash._wire = wire
        dash._has_snapshot = True
        dash._checked_at = "2026-12-10T12:00:00+00:00"

        with mock.patch("tokens_cli.readers.read_all", side_effect=AssertionError("must not scan logs")):
            # Unconfigured -> budget is None.
            data_none = dash.line()
            self.assertIsNone(data_none["budget"])

            # Configure budget -> immediately reflected without rescanning.
            monthly_limit = round(rate * 3.0 / 0.85, 6)
            budget_cli.update_budget(
                monthly_usd=monthly_limit,
                daily_usd=round(rate * 2.0, 6),
                warn_percent=80,
                cache_dir=self.cache_dir,
            )
            data_set = dash.line()
            b = data_set["budget"]
            self.assertIsInstance(b, dict)
            self.assertEqual(
                {
                    "monthly_usd", "month_spent_usd", "month_percent",
                    "daily_usd", "today_spent_usd", "daily_percent",
                    "warn_percent", "warn",
                },
                set(b.keys()),
            )
            self.assertAlmostEqual(rate * 3.0, b["month_spent_usd"], places=4)
            self.assertAlmostEqual(rate, b["today_spent_usd"], places=4)
            self.assertTrue(b["warn"])
            self.assertEqual(80, b["warn_percent"])

            # Clear budget -> immediately returns None again.
            budget_cli.clear_budget(cache_dir=self.cache_dir)
            self.assertIsNone(dash.line()["budget"])


class BudgetLazyAndSubprocessTests(unittest.TestCase):
    def test_budget_cli_is_lazy_loaded(self):
        self.assertEqual(".budget_cli", cli._LAZY_MODULES["budget_cli"])
        self.assertIn("budget", cli.RANGES)
        env = os.environ.copy()
        env["PYTHONPATH"] = str(SRC)
        # `tokens line --help` must not import budget_cli.
        proc = subprocess.run(
            [sys.executable, "-c",
             "import sys\n"
             "from tokens_cli import cli\n"
             "try:\n"
             "    sys.argv = ['tokens', 'line', '--help']\n"
             "    cli.main()\n"
             "except SystemExit:\n"
             "    pass\n"
             "assert 'tokens_cli.budget_cli' not in sys.modules\n"],
            env=env, capture_output=True, text=True, encoding="utf-8", timeout=30,
        )
        self.assertEqual(0, proc.returncode, proc.stderr)
        self.assertIn("tokens: —", proc.stdout)
        # `tokens budget --help` must not import heavy report/reader modules.
        proc2 = subprocess.run(
            [sys.executable, "-c",
             "import sys\n"
             "from tokens_cli import cli\n"
             "try:\n"
             "    sys.argv = ['tokens', 'budget', '--help']\n"
             "    cli.main()\n"
             "except SystemExit:\n"
             "    pass\n"
             "assert 'tokens_cli.budget_cli' in sys.modules\n"
             "for mod in ('tokens_cli.readers', 'tokens_cli.report_dashboard', 'tokens_cli.outcomes'):\n"
             "    assert mod not in sys.modules, mod\n"],
            env=env, capture_output=True, text=True, encoding="utf-8", timeout=30,
        )
        self.assertEqual(0, proc2.returncode, proc2.stderr)

    def test_subprocess_end_to_end_isolated_home(self):
        with tempfile.TemporaryDirectory(prefix="tokens-budget-e2e-") as tmp:
            env = os.environ.copy()
            env.update(
                HOME=tmp,
                USERPROFILE=tmp,
                XDG_CACHE_HOME=os.path.join(tmp, ".cache"),
                LOCALAPPDATA=os.path.join(tmp, ".cache"),
                PYTHONPATH=str(SRC),
                TOKENS_OFFLINE="1",
            )
            cmd = [sys.executable, "-m", "tokens_cli.cli"]
            p1 = subprocess.run([*cmd, "budget", "set", "--monthly", "50", "--json"],
                                env=env, capture_output=True, text=True, encoding="utf-8", timeout=30)
            self.assertEqual(0, p1.returncode, p1.stderr)
            p2 = subprocess.run([*cmd, "budget", "status", "--json"],
                                env=env, capture_output=True, text=True, encoding="utf-8", timeout=30)
            self.assertEqual(0, p2.returncode, p2.stderr)
            status = json.loads(p2.stdout)
            self.assertTrue(status["configured"])
            self.assertEqual(50.0, status["monthly_usd"])
            p3 = subprocess.run([*cmd, "budget", "clear", "--json"],
                                env=env, capture_output=True, text=True, encoding="utf-8", timeout=30)
            self.assertEqual(0, p3.returncode, p3.stderr)
            self.assertTrue(json.loads(p3.stdout)["removed"])


class BudgetCheckTests(_TempCacheMixin, unittest.TestCase):
    def _pick_priced_model(self):
        table = outcomes._reference_rates()
        for model, rates in sorted(table.items()):
            if rates[0] is not None and rates[0] > 0:
                return model, rates[0]
        self.fail("no built-in priced model found")

    def _run_check_with_records(self, argv, records, *, fixed_now=None):
        now_dt = fixed_now or datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
        real_read_all = mock.Mock(return_value=records)

        class _FrozenDateTime(datetime):
            @classmethod
            def now(cls, tz=None):
                return now_dt.astimezone(tz) if tz is not None else now_dt.replace(tzinfo=None)

        with (
            mock.patch.object(budget_cli, "datetime", _FrozenDateTime),
            mock.patch("tokens_cli.sources.resolve", return_value=(["claude"], ["claude"], [], False)),
            mock.patch("tokens_cli.readers.read_all", real_read_all),
        ):
            code, out, err = _run_cli(argv)
        return code, out, err, real_read_all

    def test_exit_codes_ok_warn_over_and_exact_boundary(self):
        model, rate = self._pick_priced_model()
        # 1M tokens -> exact `rate` USD today & month.
        unit = float(rate)
        records = [_make_record("2026-12-10", model, 1_000_000)]

        # OK (50% monthly, 50% daily) -> exit 0 for both fail-on policies.
        for fail_on in ("over", "warn"):
            code, out, err, read_mock = self._run_check_with_records(
                ["budget", "check", "--monthly", str(unit * 2.0), "--daily", str(unit * 2.0),
                 "--fail-on", fail_on, "--json"],
                records,
            )
            self.assertEqual(0, code, err)
            data = json.loads(out)
            self.assertEqual("ok", data["status"])
            self.assertEqual(0, data["exit_code"])
            self.assertEqual([], data["reasons"])
            self.assertEqual(fail_on, data["fail_on"])
            read_mock.assert_called_once_with(sources=["claude"], use_cache=False)

        # WARN (85% monthly, 50% daily) -> exit 0 on --fail-on over, exit 10 on --fail-on warn.
        warn_monthly = round(unit / 0.85, 6)
        code, out, err, _ = self._run_check_with_records(
            ["budget", "check", "--monthly", str(warn_monthly), "--daily", str(unit * 2.0),
             "--fail-on", "over", "--json"],
            records,
        )
        self.assertEqual(0, code, err)
        data = json.loads(out)
        self.assertEqual("warn", data["status"])
        self.assertEqual(0, data["exit_code"])
        self.assertEqual(["monthly_warn"], data["reasons"])

        code, out, err, _ = self._run_check_with_records(
            ["budget", "check", "--monthly", str(warn_monthly), "--daily", str(unit * 2.0),
             "--fail-on", "warn", "--json"],
            records,
        )
        self.assertEqual(10, code, err)
        data = json.loads(out)
        self.assertEqual("warn", data["status"])
        self.assertEqual(10, data["exit_code"])
        self.assertEqual(["monthly_warn"], data["reasons"])

        # OVER exact inclusive boundary (monthly spent == monthly limit) -> exit 11.
        code, out, err, _ = self._run_check_with_records(
            ["budget", "check", "--monthly", str(unit), "--fail-on", "over", "--json"],
            records,
        )
        self.assertEqual(11, code, err)
        data = json.loads(out)
        self.assertEqual("over", data["status"])
        self.assertEqual(11, data["exit_code"])
        self.assertEqual(["monthly_over"], data["reasons"])

        # Daily OVER with monthly WARN -> exit 11 even when --fail-on warn.
        code, out, err, _ = self._run_check_with_records(
            ["budget", "check", "--monthly", str(warn_monthly), "--daily", str(unit * 0.5),
             "--fail-on", "warn", "--json"],
            records,
        )
        self.assertEqual(11, code, err)
        data = json.loads(out)
        self.assertEqual("over", data["status"])
        self.assertEqual(11, data["exit_code"])
        self.assertEqual(["daily_over", "monthly_warn"], data["reasons"])

        # --warn-pct alias matches --warn.
        code, out, err, _ = self._run_check_with_records(
            ["budget", "check", "--monthly", str(unit * 2.0), "--warn-pct", "50",
             "--fail-on", "warn", "--json"],
            records,
        )
        self.assertEqual(10, code, err)
        self.assertEqual(["monthly_warn"], json.loads(out)["reasons"])

        # Warning percentage at 100% with spend just below limit is warn, not over.
        near_limit = round(unit / 0.9996, 6)
        code, out, err, _ = self._run_check_with_records(
            ["budget", "check", "--monthly", str(near_limit), "--warn", "100",
             "--fail-on", "warn", "--json"],
            records,
        )
        self.assertEqual(10, code, err)
        self.assertEqual("warn", json.loads(out)["status"])

    def test_unconfigured_and_allow_unconfigured(self):
        with mock.patch("tokens_cli.readers.read_all", side_effect=AssertionError("must not read logs")):
            # Without --allow-unconfigured -> exit 2 across formats.
            code, out, err = _run_cli(["budget", "check", "--json"])
            self.assertEqual(2, code, err)
            data = json.loads(out)
            self.assertEqual("unconfigured", data["status"])
            self.assertEqual(2, data["exit_code"])
            self.assertEqual(["unconfigured"], data["reasons"])

            # --warn alone does not configure limits.
            code, out, err = _run_cli(["budget", "check", "--warn", "70", "--json"])
            self.assertEqual(2, code, err)
            self.assertEqual("unconfigured", json.loads(out)["status"])

            code, out, err = _run_cli(["budget", "check", "--format", "github-summary"])
            self.assertEqual(2, code, err)
            self.assertIn("### tokens budget check — UNCONFIGURED", out)

            code, out, err = _run_cli(["budget", "check", "--lang", "zh"])
            self.assertEqual(2, code, err)
            self.assertIn("UNCONFIGURED", out)

            # With --allow-unconfigured -> exit 0.
            code, out, err = _run_cli(["budget", "check", "--allow-unconfigured", "--json"])
            self.assertEqual(0, code, err)
            data = json.loads(out)
            self.assertEqual("unconfigured", data["status"])
            self.assertEqual(0, data["exit_code"])

    def test_invalid_check_args_and_incomplete_collection_exit_2(self):
        bad_cases = [
            ["budget", "check", "--monthly", "0"],
            ["budget", "check", "--monthly", "-10"],
            ["budget", "check", "--monthly=inf"],
            ["budget", "check", "--daily", "nan"],
            ["budget", "check", "--warn", "0"],
            ["budget", "check", "--warn", "101"],
            ["budget", "check", "--warn", "75.5"],
            ["budget", "check", "--fail-on", "never"],
            ["budget", "check", "--format", "yaml"],
            ["budget", "check", "--json", "--format", "term"],
            ["budget", "check", "--json", "--format", "github-summary"],
            ["budget", "check", "--timezone", "Not/A_Zone"],
        ]
        for argv in bad_cases:
            with self.subTest(argv=argv):
                code, out, err = _run_cli(argv)
                self.assertEqual(2, code, f"expected 2 for {argv}, got {code}")
                self.assertEqual("", out)
                lines = [ln for ln in err.splitlines() if ln.strip()]
                self.assertEqual(1, len(lines), f"expected single-line stderr for {argv}: {err!r}")

        # Chinese conflict error.
        code, out, err = _run_cli(["budget", "check", "--json", "--format", "term", "--lang", "zh"])
        self.assertEqual(2, code)
        self.assertEqual("", out)
        self.assertIn("参数错误：", err)
        self.assertIn("--json", err)

        # Matching --json and --format json is accepted.
        code, out, err = _run_cli(["budget", "check", "--demo", "--json", "--format", "json"])
        self.assertEqual(0, code, err)
        self.assertEqual("check", json.loads(out)["action"])

        # CollectionIncompleteError -> exit 2.
        with (
            mock.patch("tokens_cli.sources.resolve", return_value=(["claude"], ["claude"], [], False)),
            mock.patch("tokens_cli.readers.read_all",
                       side_effect=readers.CollectionIncompleteError("claude", "json_number_limit")),
        ):
            code, out, err = _run_cli(["budget", "check", "--monthly", "100"])
        self.assertEqual(2, code)
        self.assertEqual("", out)
        self.assertEqual(1, len([ln for ln in err.splitlines() if ln.strip()]))

    def test_ephemeral_overrides_never_write_or_modify_budget_config(self):
        model, rate = self._pick_priced_model()
        records = [_make_record("2026-12-10", model, 1_000_000)]
        cfg_path = Path(self.cache_dir) / budget_cli.CACHE_NAME
        self.assertFalse(cfg_path.exists())

        # Absent config remains absent after check with overrides.
        code, out, err, _ = self._run_check_with_records(
            ["budget", "check", "--monthly", str(float(rate) * 2.0), "--warn", "75", "--json"],
            records,
        )
        self.assertEqual(0, code, err)
        self.assertFalse(cfg_path.exists())
        data = json.loads(out)
        self.assertEqual({"monthly_usd": float(rate) * 2.0, "warn_percent": 75},
                         data["ephemeral_overrides"])

        # Existing config stays byte-for-byte identical when overridden.
        budget_cli.update_budget(
            monthly_usd=100.0,
            daily_usd=10.0,
            warn_percent=80,
            cache_dir=self.cache_dir,
        )
        before_bytes = cfg_path.read_bytes()
        code, out, err, _ = self._run_check_with_records(
            ["budget", "check", "--monthly", str(float(rate) * 0.5), "--json"],
            records,
        )
        self.assertEqual(11, code, err)
        self.assertEqual(before_bytes, cfg_path.read_bytes())
        data = json.loads(out)
        self.assertEqual(float(rate) * 0.5, data["limits"]["monthly_usd"])
        self.assertEqual(10.0, data["limits"]["daily_usd"])
        self.assertEqual(80, data["limits"]["warn_percent"])
        self.assertEqual({"monthly_usd": float(rate) * 0.5}, data["ephemeral_overrides"])

    def test_demo_formats_bilingual_and_never_reads_logs_or_config(self):
        with (
            mock.patch.object(budget_cli, "load_budget",
                              side_effect=AssertionError("demo must not read config")),
            mock.patch.object(budget_cli, "save_budget",
                              side_effect=AssertionError("demo must not write config")),
            mock.patch("tokens_cli.readers.read_all",
                       side_effect=AssertionError("demo must not read logs")),
        ):
            # JSON schema contract.
            code, out, err = _run_cli(["budget", "check", "--demo", "--json"])
            self.assertEqual(0, code, err)
            data = json.loads(out)
            self.assertEqual(1, data["schema"])
            self.assertEqual("check", data["action"])
            self.assertEqual("warn", data["status"])
            self.assertEqual(0, data["exit_code"])
            self.assertEqual("over", data["fail_on"])
            self.assertEqual(["monthly_warn"], data["reasons"])
            self.assertTrue(data["demo"])
            self.assertEqual({}, data["ephemeral_overrides"])
            for key in ("limits", "spend", "projected_month_usd", "projected_cap_day",
                        "days_until_cap", "by_source", "unpriced_tokens"):
                self.assertIn(key, data)
            self.assertEqual(125_000, data["unpriced_tokens"])
            self.assertAlmostEqual(
                budget_cli._DEMO_MONTH_SPENT_USD,
                sum(row["spent_usd"] for row in data["by_source"]),
                places=6,
            )
            self.assertEqual(
                budget_cli._DEMO_MONTH_PRICED_TOKENS,
                sum(row["priced_tokens"] for row in data["by_source"]),
            )
            self.assertEqual(
                budget_cli._DEMO_MONTH_UNPRICED_TOKENS,
                sum(row["unpriced_tokens"] for row in data["by_source"]),
            )
            self.assertEqual("claude", data["by_source"][0]["source"])
            self.assertNotIn("config_path", data)

            # Demo with ephemeral override triggers exit 11.
            code, out, err = _run_cli(["budget", "check", "--demo", "--monthly", "50", "--json"])
            self.assertEqual(11, code, err)
            over_data = json.loads(out)
            self.assertEqual("over", over_data["status"])
            self.assertEqual({"monthly_usd": 50.0}, over_data["ephemeral_overrides"])

            # Term EN & ZH.
            code, term_en, err = _run_cli(["budget", "check", "--demo", "--lang", "en"])
            self.assertEqual(0, code, err)
            self.assertIn("WARN", term_en)
            self.assertIn("[Demo]", term_en)
            self.assertIn("125,000", term_en)
            self.assertIn("Projected month-end", term_en)

            code, term_zh, err = _run_cli(["budget", "check", "--demo", "--lang", "zh"])
            self.assertEqual(0, code, err)
            self.assertIn("WARN", term_zh)
            self.assertIn("[示例]", term_zh)
            self.assertIn("125,000", term_zh)
            self.assertIn("预计月末", term_zh)

            # GitHub Summary EN & ZH.
            code, gh_en, err = _run_cli(["budget", "check", "--demo", "--format", "github-summary", "--lang", "en"])
            self.assertEqual(0, code, err)
            self.assertTrue(gh_en.startswith("### tokens budget check — WARN [Demo]"))
            self.assertIn("| Monthly (", gh_en)
            self.assertIn("84.5%", gh_en)
            self.assertIn("125,000", gh_en)
            self.assertIn("- Top sources: Claude Code $52.30 (61.9%)", gh_en)

            code, gh_zh, err = _run_cli(["budget", "check", "--demo", "--format", "github-summary", "--lang", "zh"])
            self.assertEqual(0, code, err)
            self.assertTrue(gh_zh.startswith("### tokens budget check — WARN [示例]"))
            self.assertIn("| 本月（", gh_zh)
            self.assertIn("125,000", gh_zh)
            self.assertIn("- 主要来源：Claude Code $52.30 (61.9%)", gh_zh)

    def test_privacy_canary_no_paths_sessions_or_prompts(self):
        model, rate = self._pick_priced_model()
        safe_limit = max(100.0, float(rate) * 5.0)
        budget_cli.update_budget(monthly_usd=safe_limit, daily_usd=safe_limit, cache_dir=self.cache_dir)
        secret_session = "sess-canary-9f8e7d6c5b"
        secret_prompt = "TOP_SECRET_PROMPT_DO_NOT_LEAK"
        rec = _make_record("2026-12-10", model, 1_000_000)
        rec["session_id"] = secret_session
        rec["prompt"] = secret_prompt

        for fmt in ("term", "json", "github-summary"):
            code, out, err, _ = self._run_check_with_records(
                ["budget", "check", "--format", fmt],
                [rec],
            )
            self.assertEqual(0, code, err)
            for canary in (self.cache_dir, budget_cli.CACHE_NAME, secret_session, secret_prompt):
                self.assertNotIn(canary, out, f"leaked {canary!r} in format={fmt}")

    def test_unpriced_only_honesty(self):
        records = [_make_record("2026-12-10", "unknown-unpriced-only-model", 750_000)]
        for fmt in ("term", "github-summary"):
            code, out, err, _ = self._run_check_with_records(
                ["budget", "check", "--monthly", "100", "--format", fmt],
                records,
            )
            self.assertEqual(0, code, err)
            self.assertIn("750,000", out)
            self.assertIn("excluded from USD totals", out)

        code, out, err, _ = self._run_check_with_records(
            ["budget", "check", "--monthly", "100", "--json"],
            records,
        )
        self.assertEqual(0, code, err)
        data = json.loads(out)
        self.assertEqual(0.0, data["spend"]["month_usd"])
        self.assertEqual(750_000, data["unpriced_tokens"])

    def test_dual_timezone_month_boundary(self):
        model, rate = self._pick_priced_model()
        unit = float(rate)
        # 2026-11-30T22:00:00Z is 2026-11-30 in UTC, 2026-12-01 in Asia/Shanghai.
        instant = datetime(2026, 11, 30, 22, 0, tzinfo=timezone.utc)
        nov_records = [_make_record("2026-11-30", model, 2_000_000)]
        dec_records = [_make_record("2026-12-01", model, 1_000_000)]

        prev_tz = config.timezone_name()
        self.addCleanup(lambda: config.set_timezone(prev_tz))

        code_utc, out_utc, err_utc, _ = self._run_check_with_records(
            ["budget", "check", "--timezone", "UTC", "--monthly", str(unit * 1.5), "--json"],
            nov_records,
            fixed_now=instant,
        )
        self.assertEqual(11, code_utc, err_utc)
        d_utc = json.loads(out_utc)
        self.assertEqual("2026-11", d_utc["month"])
        self.assertEqual("2026-11-30", d_utc["today"])
        self.assertEqual(30, d_utc["days_in_month"])

        code_sh, out_sh, err_sh, _ = self._run_check_with_records(
            ["budget", "check", "--timezone", "Asia/Shanghai", "--monthly", str(unit * 1.5), "--json"],
            dec_records,
            fixed_now=instant,
        )
        self.assertEqual(0, code_sh, err_sh)
        d_sh = json.loads(out_sh)
        self.assertEqual("2026-12", d_sh["month"])
        self.assertEqual("2026-12-01", d_sh["today"])
        self.assertEqual(31, d_sh["days_in_month"])

    def test_help_and_isolated_subprocess_read_only(self):
        code, out_en, err = _run_cli(["budget", "check", "--help"])
        self.assertEqual(0, code, err)
        self.assertIn("--fail-on", out_en)
        self.assertIn("github-summary", out_en)

        code, out_zh, err = _run_cli(["budget", "check", "--help", "--lang", "zh"])
        self.assertEqual(0, code, err)
        self.assertIn("失败策略", out_zh)

        with tempfile.TemporaryDirectory(prefix="tokens-budget-check-e2e-") as tmp:
            cache_dir = Path(tmp) / ".cache"
            env = os.environ.copy()
            env.update(
                HOME=tmp,
                USERPROFILE=tmp,
                XDG_CACHE_HOME=str(cache_dir),
                LOCALAPPDATA=str(cache_dir),
                PYTHONPATH=str(SRC),
                TOKENS_OFFLINE="1",
            )
            cmd = [sys.executable, "-m", "tokens_cli.cli"]
            p_demo = subprocess.run(
                [*cmd, "budget", "check", "--demo", "--format", "github-summary"],
                env=env, capture_output=True, text=True, encoding="utf-8", timeout=30,
            )
            self.assertEqual(0, p_demo.returncode, p_demo.stderr)
            self.assertIn("### tokens budget check — WARN [Demo]", p_demo.stdout)
            self.assertFalse(cache_dir.exists())

            p_ephem = subprocess.run(
                [*cmd, "budget", "check", "--monthly", "150", "--json"],
                env=env, capture_output=True, text=True, encoding="utf-8", timeout=30,
            )
            self.assertEqual(0, p_ephem.returncode, p_ephem.stderr)
            self.assertEqual("ok", json.loads(p_ephem.stdout)["status"])
            self.assertFalse(cache_dir.exists())


class BudgetPerToolTests(_TempCacheMixin, unittest.TestCase):
    def _pick_priced_model(self):
        table = outcomes._reference_rates()
        for model, rates in sorted(table.items()):
            if rates[0] is not None and rates[0] > 0:
                return model, rates[0]
        self.fail("no built-in priced model found")

    def _run_with_records(self, argv, records, *, sources=None, auto=True, fixed_now=None):
        now_dt = fixed_now or datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
        resolved = list(sources) if sources is not None else ["claude", "codex", "gemini"]

        class _FrozenDateTime(datetime):
            @classmethod
            def now(cls, tz=None):
                return now_dt.astimezone(tz) if tz is not None else now_dt.replace(tzinfo=None)

        def _fake_resolve(requested=None):
            req = list(requested or ["auto"])
            is_auto = "auto" in req
            if is_auto:
                return resolved, [], [], True
            return req, [], [], False

        with (
            mock.patch.object(budget_cli, "datetime", _FrozenDateTime),
            mock.patch("tokens_cli.sources.resolve", side_effect=_fake_resolve),
            mock.patch("tokens_cli.readers.read_all", return_value=records),
        ):
            return _run_cli(argv)

    def test_set_partial_updates_clear_tool_and_permissions(self):
        cfg_path = Path(self.cache_dir) / budget_cli.CACHE_NAME

        # --tool alone counts as a valid limit (no global monthly/daily required).
        code, out, err = _run_cli(["budget", "set", "--tool", "claude=60", "--json"])
        self.assertEqual(0, code, err)
        self.assertEqual("", err)
        saved = json.loads(out)
        self.assertIsNone(saved["monthly_usd"])
        self.assertIsNone(saved["daily_usd"])
        self.assertEqual({"claude": 60.0}, saved["tool_monthly_usd"])
        self.assertEqual(80, saved["warn_percent"])
        if os.name == "posix":
            self.assertEqual(0o600, stat.S_IMODE(cfg_path.stat().st_mode))
        self.assertEqual([], [p.name for p in Path(self.cache_dir).iterdir() if p.name.startswith(".budget-")])

        # Adding another tool and global limit preserves existing claude cap.
        code, out, err = _run_cli([
            "budget", "set", "--monthly", "100", "--tool", "codex=40", "--tool", "gemini=20.5", "--json",
        ])
        self.assertEqual(0, code, err)
        updated = json.loads(out)
        self.assertEqual(100.0, updated["monthly_usd"])
        self.assertEqual({"claude": 60.0, "codex": 40.0, "gemini": 20.5}, updated["tool_monthly_usd"])

        # Updating warn-pct preserves global and all per-tool caps.
        code, out, err = _run_cli(["budget", "set", "--warn-pct", "85", "--json"])
        self.assertEqual(0, code, err)
        updated2 = json.loads(out)
        self.assertEqual(100.0, updated2["monthly_usd"])
        self.assertEqual(85, updated2["warn_percent"])
        self.assertEqual({"claude": 60.0, "codex": 40.0, "gemini": 20.5}, updated2["tool_monthly_usd"])

        # Terminal output EN & ZH mentions per-tool limits cleanly.
        code, out_en, err = _run_cli(["budget", "set", "--tool", "claude=55"])
        self.assertEqual(0, code, err)
        self.assertIn("Tool limit (Claude Code): $55/mo", out_en)
        code, out_zh, err = _run_cli(["budget", "set", "--tool", "claude=55", "--lang", "zh"])
        self.assertEqual(0, code, err)
        self.assertIn("工具上限（Claude Code）：$55/月", out_zh)

        # --clear-tool removes only the named tool, keeping globals and other tools.
        code, out, err = _run_cli(["budget", "set", "--clear-tool", "codex", "--json"])
        self.assertEqual(0, code, err)
        after_clear = json.loads(out)
        self.assertEqual(100.0, after_clear["monthly_usd"])
        self.assertEqual({"claude": 55.0, "gemini": 20.5}, after_clear["tool_monthly_usd"])

        # Clearing remaining tools omits empty tool_monthly_usd key on disk.
        code, out, err = _run_cli([
            "budget", "set", "--clear-tool", "claude", "--clear-tool", "gemini", "--json",
        ])
        self.assertEqual(0, code, err)
        on_disk = json.loads(cfg_path.read_text(encoding="utf-8"))
        self.assertNotIn("tool_monthly_usd", on_disk)
        self.assertEqual(100.0, on_disk["monthly_usd"])

        # Clearing the sole remaining tool cap when no global limit exists exits 2 and preserves file.
        budget_cli.clear_budget(cache_dir=self.cache_dir)
        budget_cli.update_budget(tool_monthly_usd={"claude": 30.0}, cache_dir=self.cache_dir)
        before_bytes = cfg_path.read_bytes()
        code, _out, err = _run_cli(["budget", "set", "--clear-tool", "claude"])
        self.assertEqual(2, code)
        self.assertEqual(before_bytes, cfg_path.read_bytes())
        self.assertEqual(1, len([ln for ln in err.splitlines() if ln.strip()]))

    def test_invalid_tool_specs_and_conflicts_exit_2_en_zh(self):
        bad_cases = [
            ["budget", "set", "--tool", "claude"],
            ["budget", "set", "--tool", "claude="],
            ["budget", "set", "--tool", "=60"],
            ["budget", "set", "--tool", "unknown_tool=60"],
            ["budget", "set", "--tool", "Claude=60"],
            ["budget", "set", "--tool", "claude=６０"],
            ["budget", "set", "--tool", "claude=0"],
            ["budget", "set", "--tool", "claude=-10"],
            ["budget", "set", "--tool", "claude=nan"],
            ["budget", "set", "--tool", "claude=inf"],
            ["budget", "set", "--tool", "claude=1000000001"],
            ["budget", "set", "--tool", "claude=abc"],
            ["budget", "set", "--tool", "claude= 60"],
            ["budget", "set", "--clear-tool", "nonexistent"],
            ["budget", "set", "--tool", "claude=60", "--clear-tool", "claude"],
            ["budget", "check", "--tool", "claude"],
            ["budget", "check", "--tool", "bad=10"],
            ["budget", "check", "--tool", "claude=６０"],
            ["budget", "check", "--tool", "claude=inf"],
            ["budget", "check", "--tool", "claude=0"],
        ]
        for argv in bad_cases:
            with self.subTest(argv=argv):
                code, out, err = _run_cli(argv)
                self.assertEqual(2, code, f"expected 2 for {argv}, got {code}")
                self.assertEqual("", out)
                lines = [ln for ln in err.splitlines() if ln.strip()]
                self.assertEqual(1, len(lines), f"expected single-line stderr for {argv}: {err!r}")

        for zh_argv in (
            ["budget", "set", "--tool", "claude=６０", "--lang", "zh"],
            ["budget", "set", "--tool", "claude=60", "--clear-tool", "claude", "--lang", "zh"],
            ["budget", "set", "--tool", "bad=10", "--lang", "zh"],
            ["budget", "set", "--tool", "claude", "--lang", "zh"],
        ):
            with self.subTest(argv=zh_argv):
                code, out, err = _run_cli(zh_argv)
                self.assertEqual(2, code)
                self.assertEqual("", out)
                self.assertIn("参数错误：", err)
                self.assertEqual(1, len([ln for ln in err.splitlines() if ln.strip()]))

    def test_corrupt_tool_monthly_usd_rejected(self):
        cfg_path = Path(self.cache_dir) / budget_cli.CACHE_NAME
        for bad_tools in (
            ["claude"],
            {"unknown": 10.0},
            {"claude": 0},
            {"claude": -5},
            {"claude": True},
            {"claude": "60"},
            {"claude": 1_000_000_001},
        ):
            with self.subTest(bad_tools=bad_tools):
                cfg_path.write_text(
                    json.dumps({
                        "schema": 1,
                        "monthly_usd": 100.0,
                        "daily_usd": None,
                        "warn_percent": 80,
                        "tool_monthly_usd": bad_tools,
                        "updated_at": "2026-12-10T00:00:00Z",
                    }),
                    encoding="utf-8",
                )
                self.assertIsNone(budget_cli.load_budget(cache_dir=self.cache_dir))

        # Empty dict is accepted as backward-compatible.
        cfg_path.write_text(
            json.dumps({
                "schema": 1,
                "monthly_usd": 100.0,
                "daily_usd": None,
                "warn_percent": 80,
                "tool_monthly_usd": {},
                "updated_at": "2026-12-10T00:00:00Z",
            }),
            encoding="utf-8",
        )
        loaded = budget_cli.load_budget(cache_dir=self.cache_dir)
        self.assertIsNotNone(loaded)
        self.assertNotIn("tool_monthly_usd", loaded)

    def test_status_check_warn_over_sorting_ephemeral_and_source_filter(self):
        model, rate = self._pick_priced_model()
        unit = float(rate)
        # claude: 2 * unit, codex: 1 * unit, gemini: unpriced 250k tokens
        records = [
            _make_record("2026-12-05", model, 2_000_000, source="claude"),
            _make_record("2026-12-06", model, 1_000_000, source="codex"),
            _make_record("2026-12-07", "unpriced-gemini-xyz", 250_000, source="gemini"),
        ]
        # Configure: claude over (limit = 2*unit -> 100%), codex warn (limit = unit/0.85 -> 85%),
        # gemini ok (limit = 10 -> 0%, unpriced=250k).
        codex_limit = round(unit / 0.85, 6)
        cfg_path = Path(self.cache_dir) / budget_cli.CACHE_NAME
        budget_cli.update_budget(
            monthly_usd=round(unit * 100.0, 6),
            tool_monthly_usd={
                "claude": round(unit * 2.0, 6),
                "codex": codex_limit,
                "gemini": 10.0,
            },
            cache_dir=self.cache_dir,
        )
        saved_bytes = cfg_path.read_bytes()

        # status --json: tool_budgets sorted by (-percent, source), global warn=True.
        code, out, err = self._run_with_records(["budget", "status", "--json"], records)
        self.assertEqual(0, code, err)
        st = json.loads(out)
        self.assertTrue(st["warn"])
        self.assertEqual(["claude", "codex", "gemini"], [r["source"] for r in st["tool_budgets"]])
        by_tool = {r["source"]: r for r in st["tool_budgets"]}
        self.assertEqual(
            {"source", "limit_usd", "spent_usd", "percent", "warn", "over", "unpriced_tokens"},
            set(by_tool["claude"].keys()),
        )
        self.assertTrue(by_tool["claude"]["over"])
        self.assertTrue(by_tool["claude"]["warn"])
        self.assertFalse(by_tool["codex"]["over"])
        self.assertTrue(by_tool["codex"]["warn"])
        self.assertFalse(by_tool["gemini"]["over"])
        self.assertFalse(by_tool["gemini"]["warn"])
        self.assertEqual(250_000, by_tool["gemini"]["unpriced_tokens"])

        # status EN/ZH formatting & Windows cp1252 safety for EN output.
        code, st_en, err = self._run_with_records(["budget", "status", "--lang", "en"], records)
        self.assertEqual(0, code, err)
        self.assertIn("Tools:", st_en)
        self.assertIn("Claude Code", st_en)
        self.assertIn("[OVER]", st_en)
        self.assertIn("[WARN]", st_en)
        for ln in st_en.splitlines():
            if "Tools:" in ln or "Claude Code" in ln or "Codex" in ln or "Gemini CLI" in ln:
                ln.encode("cp1252")

        code, st_zh, err = self._run_with_records(["budget", "status", "--lang", "zh"], records)
        self.assertEqual(0, code, err)
        self.assertIn("工具上限：", st_zh)

        # check -> OVER (exit 11) with tool_over:claude + tool_warn:codex.
        code, out, err = self._run_with_records(["budget", "check", "--json"], records)
        self.assertEqual(11, code, err)
        chk = json.loads(out)
        self.assertEqual("over", chk["status"])
        self.assertEqual(["tool_over:claude", "tool_warn:codex"], chk["reasons"])
        self.assertEqual(chk["tool_monthly_usd"], chk["limits"]["tool_monthly_usd"])

        # check --source codex -> WARN only (exit 10 with --fail-on warn, exit 0 with over).
        code, out, err = self._run_with_records(
            ["budget", "check", "--source", "codex", "--fail-on", "warn", "--json"], records
        )
        self.assertEqual(10, code, err)
        chk_codex = json.loads(out)
        self.assertEqual("warn", chk_codex["status"])
        self.assertEqual(["codex"], [r["source"] for r in chk_codex["tool_budgets"]])
        self.assertEqual(["tool_warn:codex"], chk_codex["reasons"])

        code, out, err = self._run_with_records(
            ["budget", "check", "--source", "codex", "--fail-on", "over", "--json"], records
        )
        self.assertEqual(0, code, err)
        self.assertEqual("warn", json.loads(out)["status"])

        # check --source gemini -> OK (exit 0).
        code, out, err = self._run_with_records(
            ["budget", "check", "--source", "gemini", "--fail-on", "warn", "--json"], records
        )
        self.assertEqual(0, code, err)
        self.assertEqual("ok", json.loads(out)["status"])

        # Ephemeral --tool override never modifies saved config on disk.
        code, out, err = self._run_with_records(
            ["budget", "check", "--tool", f"claude={unit * 10.0}", "--source", "claude", "--json"],
            records,
        )
        self.assertEqual(0, code, err)
        self.assertEqual(saved_bytes, cfg_path.read_bytes())
        ephem = json.loads(out)
        self.assertEqual("ok", ephem["status"])
        self.assertEqual({"tool_monthly_usd": {"claude": unit * 10.0}}, ephem["ephemeral_overrides"])

        # Ephemeral --tool alone works with no config file on disk and never creates one.
        budget_cli.clear_budget(cache_dir=self.cache_dir)
        self.assertFalse(cfg_path.exists())
        code, out, err = self._run_with_records(
            ["budget", "check", "--tool", f"claude={unit}", "--json"], records
        )
        self.assertEqual(11, code, err)
        self.assertFalse(cfg_path.exists())
        self.assertEqual(["tool_over:claude"], json.loads(out)["reasons"])

    def test_term_cp1252_github_summary_escaping_and_demo_tool_override(self):
        # Demo claude spend is $52.30; --tool claude=40 -> OVER (exit 11).
        code, gh_en, err = _run_cli([
            "budget", "check", "--demo", "--tool", "claude=40", "--format", "github-summary",
        ])
        self.assertEqual(11, code, err)
        self.assertIn("| Tool: Claude Code (", gh_en)
        self.assertIn("| $52.30 | $40 | 130.8% | OVER |", gh_en)
        self.assertIn("`tool_over:claude`", gh_en)

        code, gh_zh, err = _run_cli([
            "budget", "check", "--demo", "--tool", "claude=60", "--fail-on", "warn",
            "--format", "github-summary", "--lang", "zh",
        ])
        self.assertEqual(10, code, err)
        self.assertIn("| 工具：Claude Code（", gh_zh)
        self.assertIn("`tool_warn:claude`", gh_zh)

        # Demo --source filter restricts tool_budgets.
        code, out, err = _run_cli([
            "budget", "check", "--demo", "--tool", "claude=40", "--source", "codex", "--json",
        ])
        self.assertEqual(0, code, err)
        demo_filtered = json.loads(out)
        self.assertEqual([], demo_filtered["tool_budgets"])
        self.assertEqual("warn", demo_filtered["status"])  # global demo monthly is 84.5%

        # Term output EN is cp1252 safe for tool lines and reasons.
        code, term_en, err = _run_cli(["budget", "check", "--demo", "--tool", "claude=40"])
        self.assertEqual(11, code, err)
        self.assertIn("Tools:", term_en)
        self.assertIn("Claude Code monthly spend reached or exceeded limit", term_en)
        for ln in term_en.splitlines():
            if "Tools:" in ln or "Claude Code" in ln or "Reasons:" in ln:
                ln.encode("cp1252")

        # Markdown escaping for hostile tool source label in format_check_github_summary.
        fake_result = {
            "schema": 1,
            "action": "check",
            "status": "over",
            "exit_code": 11,
            "fail_on": "over",
            "reasons": ["tool_over:bad*tool_[x]|y<z>"],
            "timezone": "UTC",
            "month": "2026-12",
            "today": "2026-12-10",
            "days_elapsed": 10,
            "days_in_month": 31,
            "days_left": 21,
            "limits": {"monthly_usd": None, "daily_usd": None, "warn_percent": 80, "tool_monthly_usd": {}},
            "tool_monthly_usd": {},
            "tool_budgets": [{
                "source": "bad*tool_[x]|y<z>",
                "limit_usd": 10.0,
                "spent_usd": 12.0,
                "percent": 120.0,
                "warn": True,
                "over": True,
                "unpriced_tokens": 0,
            }],
            "spend": {"month_usd": 12.0, "today_usd": 1.0, "month_percent": None, "daily_percent": None, "daily_burn_usd": 1.2},
            "projected_month_usd": 37.2,
            "projected_cap_day": None,
            "days_until_cap": None,
            "by_source": [],
            "unpriced_tokens": 0,
            "today_unpriced_tokens": 0,
            "priced_tokens": 100,
            "today_priced_tokens": 10,
            "demo": False,
            "ephemeral_overrides": {},
        }
        escaped_gh = budget_cli.format_check_github_summary(fake_result, lang="en")
        self.assertIn(r"| Tool: bad\*tool\_\[x\]\|y\<z\> (2026-12) | $12.00 | $10 | 120.0% | OVER |", escaped_gh)

        # Help output covers --tool and --clear-tool in both EN and ZH.
        for lang in ("en", "zh"):
            code, help_set, _ = _run_cli(["budget", "set", "--help", "--lang", lang])
            self.assertEqual(0, code)
            self.assertIn("--tool", help_set)
            self.assertIn("--clear-tool", help_set)
            code, help_chk, _ = _run_cli(["budget", "check", "--help", "--lang", lang])
            self.assertEqual(0, code)
            self.assertIn("--tool", help_chk)


class BudgetForecastTests(_TempCacheMixin, unittest.TestCase):
    _MODEL = "synthetic-forecast-model"

    def setUp(self):
        super().setUp()
        pricing_catalog.save_catalog({
            "schema": 1,
            "updated_at": "2026-12-10T00:00:00Z",
            "sources": ["official"],
            "prices": {
                self._MODEL: {
                    "vendor": "synthetic",
                    "rates": ["1", "0", "0", "0", "0"],
                    "catalog": "official_catalog",
                    "catalog_label": "tokens pricing.json",
                    "date": "2026-12-10",
                    "tier": "test",
                }
            },
        }, cache_dir=self.cache_dir)

    def _rec(self, day, usd, *, source="claude"):
        return _make_record(day, self._MODEL, int(Decimal(str(usd)) * Decimal(1_000_000)), source=source)

    def _assert_all_finite(self, payload):
        self.assertIsInstance(payload, dict)
        for key, value in payload.items():
            if isinstance(value, float):
                self.assertTrue(math.isfinite(value), f"{key}={value!r} is not finite")

    def test_safe_daily_runway_calendar_boundaries_overage_and_unconfigured(self):
        cfg_100 = {
            "schema": 1,
            "monthly_usd": 100.0,
            "daily_usd": None,
            "warn_percent": 80,
            "updated_at": "2026-12-01T00:00:00Z",
        }
        # Start of month (day 1 of 31): remaining_days=31, ($100 - $31) / 31 = $2.225806
        rep_start = budget_cli.compute_status(
            [self._rec("2026-12-01", 31)], today=date(2026, 12, 1), tz_name="UTC", budget_cfg=cfg_100
        )
        fc_start = rep_start["forecast"]
        self.assertEqual(31, fc_start["remaining_days"])
        self.assertAlmostEqual(69.0 / 31.0, fc_start["safe_daily_allowance_usd"], places=6)
        self.assertEqual(0.0, fc_start["overage_usd"])
        self._assert_all_finite(fc_start)

        # Mid-month (day 10 of 31): remaining_days=22, ($100 - $56) / 22 = $2.0
        rep_mid = budget_cli.compute_status(
            [self._rec("2026-12-05", 56)], today=date(2026, 12, 10), tz_name="UTC", budget_cfg=cfg_100
        )
        fc_mid = rep_mid["forecast"]
        self.assertEqual(22, fc_mid["remaining_days"])
        self.assertEqual(2.0, fc_mid["safe_daily_allowance_usd"])
        self.assertEqual(0.0, fc_mid["overage_usd"])
        self.assertIn("Safe runway: $2.00/day across 22 days left", budget_cli.format_status(rep_mid, lang="en"))
        self.assertIn("安全日均额度：$2.00/天（本月剩余 22 天）", budget_cli.format_status(rep_mid, lang="zh"))

        # Last day of month (Dec 31): remaining_days=1, no division by zero
        rep_last = budget_cli.compute_status(
            [self._rec("2026-12-31", 80)], today=date(2026, 12, 31), tz_name="UTC", budget_cfg=cfg_100
        )
        fc_last = rep_last["forecast"]
        self.assertEqual(1, fc_last["remaining_days"])
        self.assertEqual(20.0, fc_last["safe_daily_allowance_usd"])
        self.assertEqual(0.0, fc_last["overage_usd"])
        self.assertIn("Safe runway: $20.00/day across 1 day left", budget_cli.format_status(rep_last, lang="en"))

        # Leap year Feb 28 (2 days left) & Feb 29 (1 day left)
        rep_leap_28 = budget_cli.compute_status(
            [self._rec("2024-02-10", 80)], today=date(2024, 2, 28), tz_name="UTC", budget_cfg=cfg_100
        )
        self.assertEqual(2, rep_leap_28["forecast"]["remaining_days"])
        self.assertEqual(10.0, rep_leap_28["forecast"]["safe_daily_allowance_usd"])

        rep_leap_29 = budget_cli.compute_status(
            [self._rec("2024-02-10", 80)], today=date(2024, 2, 29), tz_name="UTC", budget_cfg=cfg_100
        )
        self.assertEqual(1, rep_leap_29["forecast"]["remaining_days"])
        self.assertEqual(20.0, rep_leap_29["forecast"]["safe_daily_allowance_usd"])

        # Non-leap Feb 28 (1 day left)
        rep_nonleap = budget_cli.compute_status(
            [self._rec("2026-02-10", 80)], today=date(2026, 2, 28), tz_name="UTC", budget_cfg=cfg_100
        )
        self.assertEqual(1, rep_nonleap["forecast"]["remaining_days"])
        self.assertEqual(20.0, rep_nonleap["forecast"]["safe_daily_allowance_usd"])

        # Exact cap (spent == limit): allowance=0.0, overage=0.0
        rep_exact = budget_cli.compute_status(
            [self._rec("2026-12-10", 100)], today=date(2026, 12, 10), tz_name="UTC", budget_cfg=cfg_100
        )
        self.assertEqual(0.0, rep_exact["forecast"]["safe_daily_allowance_usd"])
        self.assertEqual(0.0, rep_exact["forecast"]["overage_usd"])

        # Over budget: allowance=0.0, overage=spent-limit
        rep_over = budget_cli.compute_status(
            [self._rec("2026-12-10", 123.45)], today=date(2026, 12, 10), tz_name="UTC", budget_cfg=cfg_100
        )
        self.assertEqual(0.0, rep_over["forecast"]["safe_daily_allowance_usd"])
        self.assertEqual(23.45, rep_over["forecast"]["overage_usd"])
        self.assertIn("Over monthly budget by $23.45", budget_cli.format_status(rep_over, lang="en"))
        self.assertIn("已超出月度预算 $23.45", budget_cli.format_status(rep_over, lang="zh"))

        # Decimal precision check: 1.0 - 0.7 = 0.3 exactly, / 10 days = 0.03
        cfg_dec = dict(cfg_100, monthly_usd=1.0)
        rep_dec = budget_cli.compute_status(
            [self._rec("2026-12-22", 0.7)], today=date(2026, 12, 22), tz_name="UTC", budget_cfg=cfg_dec
        )
        self.assertEqual(10, rep_dec["forecast"]["remaining_days"])
        self.assertEqual(0.03, rep_dec["forecast"]["safe_daily_allowance_usd"])

        # Unconfigured monthly limit: allowance=None, overage=None, remaining_days still set
        rep_none = budget_cli.compute_status(
            [self._rec("2026-12-10", 10)], today=date(2026, 12, 10), tz_name="UTC", budget_cfg=None
        )
        self.assertEqual(22, rep_none["forecast"]["remaining_days"])
        self.assertIsNone(rep_none["forecast"]["safe_daily_allowance_usd"])
        self.assertIsNone(rep_none["forecast"]["overage_usd"])

    def test_7d_pace_trend_and_cross_month_window(self):
        today = date(2026, 12, 20)
        # Helper to fill prior [today-13..today-7] and recent [today-6..today] with given daily USD.
        def _run_trend(prior_total, recent_total, cur_today=today):
            recs = []
            if prior_total > 0:
                recs.append(self._rec((cur_today - timedelta_days(10)).isoformat(), prior_total))
            if recent_total > 0:
                recs.append(self._rec((cur_today - timedelta_days(2)).isoformat(), recent_total))
            return budget_cli.compute_status(recs, today=cur_today, tz_name="UTC")

        def timedelta_days(n):
            from datetime import timedelta
            return timedelta(days=n)

        # Accelerating (+20% > +15%)
        rep_acc = _run_trend(70, 84)
        self.assertEqual("accelerating", rep_acc["forecast"]["pace_trend"])
        self.assertEqual(20.0, rep_acc["forecast"]["trend_pct"])
        self.assertEqual(12.0, rep_acc["forecast"]["recent_7d_avg_usd"])
        self.assertEqual(10.0, rep_acc["forecast"]["prior_7d_avg_usd"])

        # Cooling (-20% < -15%)
        rep_cool = _run_trend(70, 56)
        self.assertEqual("cooling", rep_cool["forecast"]["pace_trend"])
        self.assertEqual(-20.0, rep_cool["forecast"]["trend_pct"])
        self.assertEqual(8.0, rep_cool["forecast"]["recent_7d_avg_usd"])
        self.assertEqual(10.0, rep_cool["forecast"]["prior_7d_avg_usd"])

        # Steady exact boundaries (+15.0% and -15.0% are steady, not accelerating/cooling)
        rep_steady_hi = _run_trend(100, 115)
        self.assertEqual("steady", rep_steady_hi["forecast"]["pace_trend"])
        self.assertEqual(15.0, rep_steady_hi["forecast"]["trend_pct"])

        rep_steady_lo = _run_trend(100, 85)
        self.assertEqual("steady", rep_steady_lo["forecast"]["pace_trend"])
        self.assertEqual(-15.0, rep_steady_lo["forecast"]["trend_pct"])

        # Just outside threshold -> accelerating / cooling
        rep_just_over = _run_trend(100, 115.01)
        self.assertEqual("accelerating", rep_just_over["forecast"]["pace_trend"])
        rep_just_under = _run_trend(100, 84.99)
        self.assertEqual("cooling", rep_just_under["forecast"]["pace_trend"])

        # Insufficient data when prior 7d is 0 or no records
        rep_zero = _run_trend(0, 50)
        self.assertEqual("insufficient_data", rep_zero["forecast"]["pace_trend"])
        self.assertIsNone(rep_zero["forecast"]["trend_pct"])
        self.assertEqual(0.0, rep_zero["forecast"]["prior_7d_avg_usd"])
        self.assertGreater(rep_zero["forecast"]["recent_7d_avg_usd"], 0.0)

        rep_empty = budget_cli.compute_status([], today=today, tz_name="UTC")
        self.assertEqual("insufficient_data", rep_empty["forecast"]["pace_trend"])
        self.assertIsNone(rep_empty["forecast"]["trend_pct"])
        self.assertEqual(0.0, rep_empty["forecast"]["recent_7d_avg_usd"])
        self.assertEqual(0.0, rep_empty["forecast"]["prior_7d_avg_usd"])

        # Cross-month window: today = 2026-12-05 -> prior 7d is 2026-11-22..2026-11-28.
        # Prior-month priced spend feeds trend, MUST NOT leak into month_spent_usd / by_source / unpriced.
        cross_records = [
            self._rec("2026-11-25", 70, source="gemini"),
            _make_record("2026-11-25", "unpriced-nov", 999_999, source="gemini"),
            self._rec("2026-12-03", 105, source="claude"),
        ]
        rep_cross = budget_cli.compute_status(cross_records, today=date(2026, 12, 5), tz_name="UTC")
        self.assertEqual(105.0, rep_cross["month_spent_usd"])
        self.assertEqual(0, rep_cross["unpriced_tokens"])
        self.assertEqual(["claude"], [r["source"] for r in rep_cross["by_source"]])
        self.assertEqual("accelerating", rep_cross["forecast"]["pace_trend"])
        self.assertEqual(50.0, rep_cross["forecast"]["trend_pct"])
        self.assertEqual(15.0, rep_cross["forecast"]["recent_7d_avg_usd"])
        self.assertEqual(10.0, rep_cross["forecast"]["prior_7d_avg_usd"])

    def test_weekday_weighted_forecast_vs_linear_and_incomplete_history(self):
        # 2026-12: Dec 1 is Tue. Through Dec 7 (Mon): 5 weekdays (Tue-Fri, Mon) + 2 weekend days (Sat-Sun).
        # Remaining Dec 8..31 (24 days): 18 weekdays + 6 weekend days.
        records = [
            self._rec("2026-12-01", 10),  # Tue
            self._rec("2026-12-02", 10),  # Wed
            self._rec("2026-12-03", 10),  # Thu
            self._rec("2026-12-04", 10),  # Fri
            self._rec("2026-12-05", 1),   # Sat
            self._rec("2026-12-06", 1),   # Sun
            self._rec("2026-12-07", 10),  # Mon
        ]
        rep = budget_cli.compute_status(records, today=date(2026, 12, 7), tz_name="UTC")
        fc = rep["forecast"]
        # Weekday avg = 50/5 = 10, weekend avg = 2/2 = 1.
        # Month total = 52; remaining: 18 weekdays + 6 weekend days -> 52 + 180 + 6 = 238.0
        # Linear: 52 / 7 * 31 = 230.285714 (underestimates because 75% of remaining days are weekdays vs 71.4% elapsed)
        self.assertEqual(10.0, fc["weekday_avg_usd"])
        self.assertEqual(1.0, fc["weekend_avg_usd"])
        self.assertEqual(238.0, fc["weekday_weighted_projected_usd"])
        self.assertNotAlmostEqual(rep["projected_month_usd"], fc["weekday_weighted_projected_usd"], places=1)
        self._assert_all_finite(fc)

        # Only weekdays elapsed (2026-06-05 Fri: Jun 1..5 are Mon..Fri) -> None (never fabricated).
        rep_wd_only = budget_cli.compute_status(
            [self._rec("2026-06-02", 20)], today=date(2026, 6, 5), tz_name="UTC"
        )
        self.assertIsNone(rep_wd_only["forecast"]["weekday_weighted_projected_usd"])
        self.assertIsNone(rep_wd_only["forecast"]["weekend_avg_usd"])
        self.assertEqual(4.0, rep_wd_only["forecast"]["weekday_avg_usd"])

        # Only weekend days elapsed (2026-08-02 Sun: Aug 1..2 are Sat..Sun) -> None.
        rep_we_only = budget_cli.compute_status(
            [self._rec("2026-08-01", 8)], today=date(2026, 8, 2), tz_name="UTC"
        )
        self.assertIsNone(rep_we_only["forecast"]["weekday_weighted_projected_usd"])
        self.assertIsNone(rep_we_only["forecast"]["weekday_avg_usd"])
        self.assertEqual(4.0, rep_we_only["forecast"]["weekend_avg_usd"])

        # Last day of month: remaining weekdays=0, remaining weekends=0 -> equals actual month spend.
        rep_eom = budget_cli.compute_status(
            [self._rec("2026-12-01", 40), self._rec("2026-12-05", 12)],
            today=date(2026, 12, 31),
            tz_name="UTC",
        )
        self.assertEqual(52.0, rep_eom["forecast"]["weekday_weighted_projected_usd"])

    def test_outputs_cp1252_ascii_github_summary_demo_and_mcp_compat(self):
        from tokens_cli import mcp_server

        # Demo across start, mid, and end of month stays finite and deterministic.
        for d in (date(2026, 12, 1), date(2026, 12, 15), date(2026, 12, 31), date(2024, 2, 29)):
            cfg = {"schema": 1, "monthly_usd": 100.0, "daily_usd": 10.0, "warn_percent": 80, "updated_at": None}
            demo_st = budget_cli.build_demo_status(today=d, tz_name="UTC", budget_cfg=cfg)
            fc = demo_st["forecast"]
            self._assert_all_finite(fc)
            self.assertEqual(
                max(1, demo_st["days_in_month"] - d.day + 1),
                fc["remaining_days"],
            )
            if d.day == 1:
                self.assertIsNone(fc["weekday_weighted_projected_usd"])
            else:
                self.assertIsNotNone(fc["weekday_weighted_projected_usd"])

        # CLI demo JSON, EN/ZH term, and github-summary.
        code, out_json, err = _run_cli(["budget", "check", "--demo", "--json"])
        self.assertEqual(0, code, err)
        data = json.loads(out_json)
        fc = data["forecast"]
        for key in (
            "remaining_days", "safe_daily_allowance_usd", "overage_usd",
            "pace_trend", "trend_pct", "recent_7d_avg_usd", "prior_7d_avg_usd",
            "weekday_weighted_projected_usd", "weekday_avg_usd", "weekend_avg_usd",
        ):
            self.assertIn(key, fc)
        self._assert_all_finite(fc)

        code, out_en, err = _run_cli(["budget", "check", "--demo", "--lang", "en"])
        self.assertEqual(0, code, err)
        self.assertIn("Safe runway:", out_en)
        self.assertIn("Forecast:", out_en)
        for ln in out_en.splitlines():
            if "Safe runway:" in ln or "Over monthly budget" in ln or "Forecast:" in ln:
                ln.encode("cp1252")

        code, out_zh, err = _run_cli(["budget", "check", "--demo", "--lang", "zh"])
        self.assertEqual(0, code, err)
        self.assertIn("安全日均额度：", out_zh)
        self.assertIn("预测：", out_zh)

        code, gh_en, err = _run_cli(["budget", "check", "--demo", "--format", "github-summary", "--lang", "en"])
        self.assertEqual(0, code, err)
        self.assertIn("- Safe runway:", gh_en)
        self.assertIn("Weighted forecast:", gh_en)

        code, gh_zh, err = _run_cli(["budget", "check", "--demo", "--format", "github-summary", "--lang", "zh"])
        self.assertEqual(0, code, err)
        self.assertIn("- 安全日均额度：", gh_zh)
        self.assertIn("工作日加权预测：", gh_zh)

        # Over-budget github-summary & term EN/ZH + ASCII fallback.
        code, gh_over_en, err = _run_cli([
            "budget", "check", "--demo", "--monthly", "50", "--format", "github-summary", "--lang", "en",
        ])
        self.assertEqual(11, code, err)
        self.assertIn("- Over monthly budget by $34.50", gh_over_en)
        code, gh_over_zh, err = _run_cli([
            "budget", "check", "--demo", "--monthly", "50", "--format", "github-summary", "--lang", "zh",
        ])
        self.assertEqual(11, code, err)
        self.assertIn("- 已超出月度预算 $34.50", gh_over_zh)

        class _AsciiStream(io.StringIO):
            encoding = "ascii"

        demo_res = budget_cli.compute_check(
            budget_cli.build_demo_status(
                today=date(2026, 12, 25),
                tz_name="UTC",
                budget_cfg={"schema": 1, "monthly_usd": 100.0, "daily_usd": 10.0, "warn_percent": 80, "updated_at": None},
            ),
            demo=True,
        )
        ascii_term = budget_cli.format_check_term(demo_res, lang="en", stream=_AsciiStream())
        self.assertIn(" | Weighted forecast:", ascii_term)
        ascii_term.encode("ascii")

        # Unconfigured check JSON includes uniform forecast object.
        code, unconf_json, err = _run_cli(["budget", "check", "--allow-unconfigured", "--json"])
        self.assertEqual(0, code, err)
        unconf_fc = json.loads(unconf_json)["forecast"]
        self.assertIsNone(unconf_fc["safe_daily_allowance_usd"])
        self.assertIsNone(unconf_fc["overage_usd"])
        self.assertEqual("insufficient_data", unconf_fc["pace_trend"])

        # Legacy dict without forecast renders cleanly.
        self.assertEqual([], budget_cli._format_forecast_lines(None))

        # MCP compatibility: additive forecast present, config_path stripped.
        budget_cli.update_budget(monthly_usd=100.0, cache_dir=self.cache_dir)
        now_dt = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)
        recs = [
            self._rec("2026-12-03", 10),
            self._rec("2026-12-12", 20),
        ]
        with (
            mock.patch("tokens_cli.mcp_server._resolve_sources", return_value=["claude"]),
            mock.patch("tokens_cli.readers.read_all", return_value=recs),
        ):
            mcp_payload = mcp_server._tool_budget_status({"timezone": "UTC"}, now=now_dt)
        self.assertNotIn("config_path", mcp_payload)
        self.assertIn("forecast", mcp_payload)
        self.assertEqual(17, mcp_payload["forecast"]["remaining_days"])
        self.assertEqual("accelerating", mcp_payload["forecast"]["pace_trend"])

    def test_decimal_overflow_last_day_rounding_bool_guard_and_json_strict(self):
        from tokens_cli import pricing_overrides

        # P1-1: _round_dec never raises InvalidOperation and always returns finite float (no -0.0).
        self.assertEqual(1e22, budget_cli._round_dec(Decimal("1e22"), 6))
        self.assertEqual(1e27, budget_cli._round_dec(Decimal("1e27"), 1))
        self.assertEqual(0.0, budget_cli._round_dec(Decimal("1e400"), 6))
        self.assertEqual(0.0, budget_cli._round_dec(Decimal("Infinity"), 6))
        self.assertEqual(0.0, budget_cli._round_dec(Decimal("-Infinity"), 1))
        self.assertEqual(0.0, budget_cli._round_dec(Decimal("NaN"), 6))
        neg_zero = budget_cli._round_dec(Decimal("-0.00000001"), 6)
        self.assertEqual(0.0, neg_zero)
        self.assertFalse(math.copysign(1.0, neg_zero) < 0.0)

        # P1-1 end-to-end: legitimate pricing_overrides with extreme ratio (trend_pct_dec ~ 1e28).
        pricing_overrides.set_override(
            "m-cheap-r109",
            input_rate=Decimal("0.000001"),
            output_rate=Decimal("0"),
            cache_dir=self.cache_dir,
        )
        pricing_overrides.set_override(
            "m-exp-r109",
            input_rate=Decimal("100000"),
            output_rate=Decimal("0"),
            cache_dir=self.cache_dir,
        )
        extreme_records = [
            _make_record("2026-12-03", "m-cheap-r109", 1),
            _make_record("2026-12-12", "m-exp-r109", 10**15),
        ]
        rep_extreme = budget_cli.compute_status(extreme_records, today=date(2026, 12, 15), tz_name="UTC")
        self.assertEqual("accelerating", rep_extreme["forecast"]["pace_trend"])
        self._assert_all_finite(rep_extreme["forecast"])
        json.dumps(rep_extreme, allow_nan=False)

        # P2-2: last day of month half-cent rounding matches month_spent_usd exactly (no $0.000001 drift).
        pricing_overrides.set_override(
            "m-half-r109",
            input_rate=Decimal("1"),
            output_rate=Decimal("0"),
            cache_dir=self.cache_dir,
        )
        half_records = [
            _make_record("2026-12-01", "m-half-r109", 52_000_000),
            _make_record("2026-12-05", "m-half-r109", 500_000),  # 0.50 USD
            _make_record("2026-12-06", "m-half-r109", 0),
        ]
        rep_half_exact = budget_cli.compute_status(half_records, today=date(2026, 12, 31), tz_name="UTC")
        self.assertEqual(rep_half_exact["month_spent_usd"], rep_half_exact["forecast"]["weekday_weighted_projected_usd"])

        # Direct half-microcent case (52.0000005): month_spent_usd=52.0 (ROUND_HALF_EVEN).
        pricing_overrides.set_override(
            "m-micro-r109",
            input_rate=Decimal("0.000001"),
            output_rate=Decimal("0"),
            cache_dir=self.cache_dir,
        )
        micro_records = [
            _make_record("2026-12-01", "m-half-r109", 52_000_000),
            _make_record("2026-12-05", "m-micro-r109", 500_000),  # 0.0000005 USD
        ]
        rep_micro = budget_cli.compute_status(micro_records, today=date(2026, 12, 31), tz_name="UTC")
        self.assertEqual(rep_micro["month_spent_usd"], rep_micro["forecast"]["weekday_weighted_projected_usd"])

        # P2-3: bool values in malformed forecast dict are strictly ignored.
        malformed = {
            "remaining_days": True,
            "safe_daily_allowance_usd": True,
            "overage_usd": True,
            "pace_trend": "accelerating",
            "trend_pct": True,
            "weekday_weighted_projected_usd": True,
        }
        self.assertEqual([], budget_cli._format_forecast_lines(malformed, lang="en"))
        self.assertEqual([], budget_cli._format_forecast_lines(malformed, lang="zh"))

        # P2-3 + P3-2: singular/plural day wording for EN runway.
        one_day = {"remaining_days": 1, "safe_daily_allowance_usd": 5.0, "overage_usd": 0.0}
        two_days = {"remaining_days": 2, "safe_daily_allowance_usd": 5.0, "overage_usd": 0.0}
        self.assertEqual(["  Safe runway: $5.00/day across 1 day left"], budget_cli._format_forecast_lines(one_day, lang="en"))
        self.assertEqual(["  Safe runway: $5.00/day across 2 days left"], budget_cli._format_forecast_lines(two_days, lang="en"))
        self.assertEqual(["- Safe runway: $5.00/day across 1 day left"], budget_cli._format_forecast_lines(one_day, lang="en", markdown=True))
        self.assertEqual(["- Safe runway: $5.00/day across 2 days left"], budget_cli._format_forecast_lines(two_days, lang="en", markdown=True))


class BudgetHistoryLedgerTests(_TempCacheMixin, unittest.TestCase):
    _MODEL = "synthetic-history-model"

    def setUp(self):
        super().setUp()
        pricing_catalog.save_catalog({
            "schema": 1,
            "updated_at": "2026-02-15T00:00:00Z",
            "sources": ["official"],
            "prices": {
                self._MODEL: {
                    "vendor": "synthetic",
                    "rates": ["1", "0", "0", "0", "0"],
                    "catalog": "official_catalog",
                    "catalog_label": "tokens pricing.json",
                    "date": "2026-02-15",
                    "tier": "test",
                }
            },
        }, cache_dir=self.cache_dir)

    def _rec(self, day, usd, *, source="claude"):
        return _make_record(day, self._MODEL, int(Decimal(str(usd)) * Decimal(1_000_000)), source=source)

    def _assert_no_neg_zero_or_nonfinite(self, obj):
        if isinstance(obj, float):
            self.assertTrue(math.isfinite(obj), f"non-finite float: {obj!r}")
            self.assertFalse(obj == 0.0 and math.copysign(1.0, obj) < 0.0, f"negative zero: {obj!r}")
        elif isinstance(obj, dict):
            for k, v in obj.items():
                self._assert_no_neg_zero_or_nonfinite(k)
                self._assert_no_neg_zero_or_nonfinite(v)
        elif isinstance(obj, list):
            for item in obj:
                self._assert_no_neg_zero_or_nonfinite(item)

    def test_cross_year_6_and_12_month_calendar_lookback(self):
        today = date(2026, 2, 15)
        self.assertEqual(
            ["2025-09", "2025-10", "2025-11", "2025-12", "2026-01", "2026-02"],
            budget_cli._month_sequence(today, 6),
        )
        self.assertEqual(
            [
                "2025-03", "2025-04", "2025-05", "2025-06", "2025-07", "2025-08",
                "2025-09", "2025-10", "2025-11", "2025-12", "2026-01", "2026-02",
            ],
            budget_cli._month_sequence(today, 12),
        )
        self.assertEqual(["2026-02"], budget_cli._month_sequence(today, 1))
        # Leap-year lookback includes 2024-02 cleanly.
        self.assertEqual(
            ["2024-01", "2024-02", "2024-03"],
            budget_cli._month_sequence(date(2024, 3, 31), 3),
        )

        # Records outside [2025-09-01, 2026-02-15] must be ignored.
        # Older history months must NOT leak into current month spend, by_source, or unpriced_tokens.
        cfg = {"schema": 1, "monthly_usd": 100.0, "daily_usd": None, "warn_percent": 80, "updated_at": "2026-02-01T00:00:00Z"}
        records = [
            self._rec("2025-08-31", 999, source="codex"),  # excluded (too old)
            self._rec("2026-02-16", 888, source="codex"),  # excluded (future)
            self._rec("2025-09-10", 50, source="claude"),
            _make_record("2025-09-11", "unpriced-old", 123_456, source="claude"),
            self._rec("2025-10-05", 100, source="claude"),  # exact cap -> OVER (breaks streak)
            self._rec("2025-11-20", 80, source="claude"),   # exact 80% -> WARN (under cap)
            self._rec("2025-12-15", 0, source="claude"),    # zero spend month
            self._rec("2026-01-25", 40, source="claude"),   # prior month = 0 -> mom_delta_pct=None
            self._rec("2026-02-10", 50, source="claude"),   # +25.0% MoM
        ]
        rep = budget_cli.compute_status(records, today=today, tz_name="UTC", budget_cfg=cfg, history_months=6)
        self.assertEqual(50.0, rep["month_spent_usd"])
        self.assertEqual(0, rep["unpriced_tokens"])
        self.assertEqual(["claude"], [r["source"] for r in rep["by_source"]])

        history = rep["history"]
        summary = rep["history_summary"]
        self.assertEqual(6, len(history))
        self.assertEqual(
            ["2025-09", "2025-10", "2025-11", "2025-12", "2026-01", "2026-02"],
            [r["month"] for r in history],
        )
        self.assertEqual(["ok", "over", "warn", "ok", "ok", "ok"], [r["status"] for r in history])
        self.assertEqual([None, 100.0, -20.0, -100.0, None, 25.0], [r["mom_delta_pct"] for r in history])
        self.assertEqual([123_456, 0, 0, 0, 0, 0], [r["unpriced_tokens"] for r in history])
        self.assertEqual([False, False, False, False, False, True], [r["is_current_month"] for r in history])
        self.assertEqual(
            {
                "months_requested": 6,
                "total_spend_usd": 320.0,
                "avg_monthly_usd": round(320.0 / 6.0, 6),
                "months_under_cap": 5,
                "months_over_cap": 1,
                "under_budget_streak_months": 4,
                "net_variance_usd": 280.0,
            },
            summary,
        )
        self._assert_no_neg_zero_or_nonfinite(rep)
        json.dumps(rep, allow_nan=False)

    def test_decimal_precision_streak_breaks_and_negative_variance(self):
        cfg = {"schema": 1, "monthly_usd": 0.3, "daily_usd": None, "warn_percent": 80, "updated_at": "2026-02-01T00:00:00Z"}
        today = date(2026, 2, 15)
        # 0.1 + 0.2 == 0.3 exactly in Decimal (float would be 0.30000000000000004).
        # 2025-12: 0.2 (ok)
        # 2026-01: 0.1 + 0.2 = 0.3 (exact cap -> over)
        # 2026-02: 0.5 (over -> active streak is 0)
        records = [
            self._rec("2025-12-01", "0.2"),
            self._rec("2026-01-01", "0.1"),
            self._rec("2026-01-02", "0.2"),
            self._rec("2026-02-01", "0.5"),
        ]
        rep = budget_cli.compute_status(records, today=today, tz_name="UTC", budget_cfg=cfg, history_months=3)
        self.assertEqual(["ok", "over", "over"], [r["status"] for r in rep["history"]])
        self.assertEqual(0.3, rep["history"][1]["spend_usd"])
        self.assertEqual(100.0, rep["history"][1]["percent"])
        self.assertEqual(50.0, rep["history"][1]["mom_delta_pct"])
        self.assertEqual(0, rep["history_summary"]["under_budget_streak_months"])
        self.assertEqual(1, rep["history_summary"]["months_under_cap"])
        self.assertEqual(2, rep["history_summary"]["months_over_cap"])
        # Total = 1.0, total limit = 0.9 -> net_variance = -0.1
        self.assertEqual(-0.1, rep["history_summary"]["net_variance_usd"])
        rendered_en = budget_cli.format_status(rep, lang="en")
        self.assertIn("Under-budget streak: 0 months", rendered_en)
        self.assertIn("Cumulative overspend: -$0.10", rendered_en)
        rendered_zh = budget_cli.format_status(rep, lang="zh")
        self.assertIn("连续达标：0 个月", rendered_zh)
        self.assertIn("累计超支：-$0.10", rendered_zh)

        # Full streak (all months under cap) + exact zero variance edge ($0.00 -> +$0.00, no -0.0).
        cfg_full = dict(cfg, monthly_usd=100.0)
        recs_full = [self._rec("2026-01-10", 50), self._rec("2026-02-10", 50)]
        rep_full = budget_cli.compute_status(recs_full, today=today, tz_name="UTC", budget_cfg=cfg_full, history_months=2)
        self.assertEqual(2, rep_full["history_summary"]["under_budget_streak_months"])
        self.assertEqual(0.0, rep_full["history"][1]["mom_delta_pct"])
        self.assertEqual(100.0, rep_full["history_summary"]["net_variance_usd"])

        # Singular 1-month streak and heading in EN.
        rep_one = budget_cli.compute_status([self._rec("2026-02-10", 50)], today=today, tz_name="UTC", budget_cfg=cfg_full, history_months=1)
        rendered_one = budget_cli.format_status(rep_one, lang="en")
        self.assertIn("Monthly history (last 1 month):", rendered_one)
        self.assertIn("Under-budget streak: 1 month", rendered_one)

    def test_unconfigured_graceful_degradation_and_cli_reads_history(self):
        today = date(2026, 2, 15)
        now_dt = datetime(2026, 2, 15, 12, 0, tzinfo=timezone.utc)
        recs = [
            self._rec("2026-01-10", 20),
            self._rec("2026-02-10", 30),
        ]
        rep = budget_cli.compute_status(recs, today=today, tz_name="UTC", budget_cfg=None, history_months=3)
        self.assertFalse(rep["configured"])
        self.assertEqual(["unconfigured", "unconfigured", "unconfigured"], [r["status"] for r in rep["history"]])
        self.assertTrue(all(r["limit_usd"] is None and r["percent"] is None for r in rep["history"]))
        self.assertIsNone(rep["history_summary"]["under_budget_streak_months"])
        self.assertIsNone(rep["history_summary"]["net_variance_usd"])
        self.assertEqual(0, rep["history_summary"]["months_under_cap"])
        self.assertEqual(0, rep["history_summary"]["months_over_cap"])
        self.assertEqual(50.0, rep["history_summary"]["total_spend_usd"])

        class _FrozenDateTime(datetime):
            @classmethod
            def now(cls, tz=None):
                return now_dt.astimezone(tz) if tz is not None else now_dt.replace(tzinfo=None)

        with (
            mock.patch.object(budget_cli, "datetime", _FrozenDateTime),
            mock.patch("tokens_cli.sources.resolve", return_value=(["claude"], ["claude"], [], False)),
            mock.patch("tokens_cli.readers.read_all", return_value=recs),
        ):
            code, out_en, err = _run_cli(["budget", "status", "--history", "3", "--lang", "en"])
            self.assertEqual(0, code, err)
            self.assertIn("No budget configured yet.", out_en)
            self.assertIn("Monthly history (last 3 months):", out_en)
            self.assertIn("Total: $50.00", out_en)
            self.assertNotIn("Under-budget streak", out_en)

            code, out_zh, err = _run_cli(["budget", "status", "--history", "3", "--lang", "zh"])
            self.assertEqual(0, code, err)
            self.assertIn("近 3 个月预算历史：", out_zh)
            self.assertIn("合计：$50.00", out_zh)

            # Without --history, unconfigured fast-path still prints 2 lines without reading logs.
            with mock.patch("tokens_cli.readers.read_all", side_effect=AssertionError("must not read")):
                code, out_plain, err = _run_cli(["budget", "status", "--lang", "en"])
            self.assertEqual(0, code, err)
            self.assertEqual(2, len(out_plain.strip().splitlines()))

    def test_source_filter_demo_default_json_unchanged_and_mcp_compat(self):
        from tokens_cli import mcp_server

        now_dt = datetime(2026, 2, 15, 12, 0, tzinfo=timezone.utc)
        recs = [
            self._rec("2026-01-10", 40, source="claude"),
            self._rec("2026-01-10", 60, source="codex"),
            self._rec("2026-02-10", 50, source="claude"),
            self._rec("2026-02-10", 70, source="codex"),
        ]
        budget_cli.update_budget(monthly_usd=100.0, cache_dir=self.cache_dir)

        class _FrozenDateTime(datetime):
            @classmethod
            def now(cls, tz=None):
                return now_dt.astimezone(tz) if tz is not None else now_dt.replace(tzinfo=None)

        def _fake_read_all(*, sources=None, use_cache=True):
            return [r for r in recs if sources is None or r["source"] in sources]

        with (
            mock.patch.object(budget_cli, "datetime", _FrozenDateTime),
            mock.patch(
                "tokens_cli.sources.resolve",
                side_effect=lambda req: (list(req), list(req), [], False),
            ),
            mock.patch("tokens_cli.readers.read_all", side_effect=_fake_read_all),
        ):
            # Default JSON (no --history) must NOT contain history keys.
            code, plain_json, err = _run_cli(["budget", "status", "--source", "claude", "--json"])
            self.assertEqual(0, code, err)
            plain_data = json.loads(plain_json)
            self.assertNotIn("history", plain_data)
            self.assertNotIn("history_summary", plain_data)

            # With --history 2 and --source claude: only claude counts ($40, $50).
            code, hist_json, err = _run_cli(["budget", "status", "--source", "claude", "--history", "2", "--json"])
            self.assertEqual(0, code, err)
            hist_data = json.loads(hist_json)
            self.assertEqual([40.0, 50.0], [r["spend_usd"] for r in hist_data["history"]])
            self.assertEqual(90.0, hist_data["history_summary"]["total_spend_usd"])
            self.assertEqual(2, hist_data["history_summary"]["under_budget_streak_months"])

        # --demo is deterministic, never reads logs, and supports --source filtering and implicit status.
        with mock.patch("tokens_cli.readers.read_all", side_effect=AssertionError("demo must not read logs")):
            code1, demo_j1, err = _run_cli(["budget", "--demo", "--history", "--json"])
            self.assertEqual(0, code1, err)
            code2, demo_j2, err = _run_cli(["budget", "status", "--demo", "--history=6", "--json"])
            self.assertEqual(0, code2, err)
            self.assertEqual(demo_j1, demo_j2)
            d = json.loads(demo_j1)
            self.assertEqual(6, len(d["history"]))
            self.assertEqual(d["month_spent_usd"], d["history"][-1]["spend_usd"])
            self.assertEqual(4, d["history_summary"]["under_budget_streak_months"])
            self._assert_no_neg_zero_or_nonfinite(d)

            code_12, demo_12, err = _run_cli(["budget", "--demo", "--history", "12", "--json"])
            self.assertEqual(0, code_12, err)
            d12 = json.loads(demo_12)
            self.assertEqual(12, len(d12["history"]))
            self.assertEqual(12, d12["history_summary"]["months_requested"])

            # --demo --source filters history proportionally and zero-match source yields 0.0.
            code_src, demo_src, err = _run_cli(["budget", "status", "--demo", "--source", "claude", "--history", "3", "--json"])
            self.assertEqual(0, code_src, err)
            ds = json.loads(demo_src)
            self.assertEqual(52.3, ds["history"][-1]["spend_usd"])

            code_zero, demo_zero, err = _run_cli(["budget", "status", "--demo", "--source", "pi", "--history", "3", "--json"])
            self.assertEqual(0, code_zero, err)
            dz = json.loads(demo_zero)
            self.assertTrue(all(r["spend_usd"] == 0.0 and r["mom_delta_pct"] is None for r in dz["history"]))

            # --demo without --history keeps history keys absent.
            code_nh, demo_nh, err = _run_cli(["budget", "status", "--demo", "--json"])
            self.assertEqual(0, code_nh, err)
            self.assertNotIn("history", json.loads(demo_nh))

        # MCP compatibility: default payload unchanged (no history keys).
        with (
            mock.patch("tokens_cli.mcp_server._resolve_sources", return_value=["claude"]),
            mock.patch("tokens_cli.readers.read_all", return_value=recs),
        ):
            mcp_payload = mcp_server._tool_budget_status({"timezone": "UTC"}, now=now_dt)
        self.assertNotIn("history", mcp_payload)
        self.assertNotIn("history_summary", mcp_payload)
        self.assertNotIn("config_path", mcp_payload)

    def test_invalid_history_args_and_subcommand_misuse_exit_2_en_zh(self):
        bad_cases = [
            ["budget", "status", "--history", "0"],
            ["budget", "status", "--history", "-1"],
            ["budget", "status", "--history=-3"],
            ["budget", "status", "--history", "13"],
            ["budget", "status", "--history", "99"],
            ["budget", "status", "--history", "3.5"],
            ["budget", "status", "--history", "abc"],
            ["budget", "status", "--history", "+6"],
            ["budget", "status", "--history", "６"],
            ["budget", "status", "--history="],
            ["budget", "status", "--history", ""],
            ["budget", "set", "--monthly", "100", "--history"],
            ["budget", "clear", "--history"],
            ["budget", "check", "--history"],
            ["budget", "check", "--history", "6"],
        ]
        for argv in bad_cases:
            with self.subTest(argv=argv, lang="en"):
                code, _out, err = _run_cli(argv)
                self.assertEqual(2, code, f"expected exit 2 for {argv}, got {code}")
                lines = [ln for ln in err.splitlines() if ln.strip()]
                self.assertEqual(1, len(lines), f"expected single-line stderr for {argv}: {err!r}")
            with self.subTest(argv=argv, lang="zh"):
                code, _out, err = _run_cli([*argv, "--lang", "zh"])
                self.assertEqual(2, code, f"expected exit 2 for {argv} (zh), got {code}")
                lines = [ln for ln in err.splitlines() if ln.strip()]
                self.assertEqual(1, len(lines), f"expected single-line stderr for {argv} (zh): {err!r}")
                self.assertIn("参数错误：", err)

    def test_cp1252_ascii_degradation_utf8_bars_bool_guard_and_i18n_parity(self):
        class _Utf8Stream(io.StringIO):
            encoding = "utf-8"

        class _Cp1252Stream(io.StringIO):
            encoding = "cp1252"

        class _AsciiStream(io.StringIO):
            encoding = "ascii"

        demo = budget_cli.build_demo_status(
            today=date(2026, 2, 15),
            tz_name="UTC",
            budget_cfg={"schema": 1, "monthly_usd": 100.0, "daily_usd": 10.0, "warn_percent": 80, "updated_at": None},
            history_months=6,
        )
        utf8_lines = "\n".join(budget_cli._format_history_lines(demo["history"], demo["history_summary"], lang="en", stream=_Utf8Stream()))
        self.assertIn("█", utf8_lines)
        self.assertIn("░", utf8_lines)
        self.assertIn("·", utf8_lines)

        cp1252_lines = "\n".join(budget_cli._format_history_lines(demo["history"], demo["history_summary"], lang="en", stream=_Cp1252Stream()))
        self.assertNotIn("█", cp1252_lines)
        self.assertNotIn("░", cp1252_lines)
        self.assertIn("#", cp1252_lines)
        self.assertIn("-", cp1252_lines)
        cp1252_lines.encode("cp1252")

        ascii_lines = "\n".join(budget_cli._format_history_lines(demo["history"], demo["history_summary"], lang="en", stream=_AsciiStream()))
        self.assertNotIn("█", ascii_lines)
        self.assertNotIn("·", ascii_lines)
        self.assertNotIn("—", ascii_lines)
        self.assertIn(" | ", ascii_lines)
        ascii_lines.encode("ascii")

        # Bool guard for malformed dicts.
        malformed = [{
            "month": "2026-02",
            "spend_usd": True,
            "percent": True,
            "mom_delta_pct": True,
            "status": "ok",
            "is_current_month": True,
        }]
        bad_summary = {
            "months_requested": True,
            "under_budget_streak_months": True,
            "net_variance_usd": True,
            "avg_monthly_usd": True,
            "total_spend_usd": True,
        }
        out_malformed = "\n".join(budget_cli._format_history_lines(malformed, bad_summary, lang="en"))
        self.assertIn("$0.00", out_malformed)
        self.assertNotIn("Under-budget streak", out_malformed)
        self.assertNotIn("Cumulative", out_malformed)

        # _BUDGET_TEXT & _BUDGET_HELP key + format-placeholder parity (EN vs ZH).
        import re as _re
        ph_re = _re.compile(r"\{([a-zA-Z0-9_]+)(?:![rsa])?(?::[^}]*)?\}")
        for mapping in (budget_cli._BUDGET_TEXT, budget_cli._BUDGET_HELP):
            self.assertEqual(set(mapping["en"].keys()), set(mapping["zh"].keys()))
            for key in mapping["en"]:
                self.assertEqual(
                    set(ph_re.findall(mapping["en"][key])),
                    set(ph_re.findall(mapping["zh"][key])),
                    f"placeholder mismatch for key {key!r}",
                )

        # Help output covers --history in both EN and ZH.
        for lang in ("en", "zh"):
            code, help_out, _ = _run_cli(["budget", "status", "--help", "--lang", lang])
            self.assertEqual(0, code)
            self.assertIn("--history", help_out)


class TestBudgetStatusExports(_TempCacheMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        orig_tz = config.timezone_name()
        self.addCleanup(config.set_timezone, orig_tz)
        config.set_timezone("UTC")

    def test_status_format_aliases_defaults_and_conflicts_en_zh(self):
        code, term_default, err = _run_cli(["budget", "status", "--demo"])
        self.assertEqual(0, code, err)
        code, term_explicit, err = _run_cli(["budget", "status", "--demo", "--format", "term"])
        self.assertEqual(0, code, err)
        self.assertEqual(term_default, term_explicit)

        code, json_flag, err = _run_cli(["budget", "status", "--demo", "--json"])
        self.assertEqual(0, code, err)
        code, json_fmt, err = _run_cli(["budget", "status", "--demo", "--format", "json"])
        self.assertEqual(0, code, err)
        code, json_both, err = _run_cli(["budget", "status", "--demo", "--json", "--format", "json"])
        self.assertEqual(0, code, err)
        self.assertEqual(json_flag, json_fmt)
        self.assertEqual(json_flag, json_both)

        code, md_full, err = _run_cli(["budget", "status", "--demo", "--format", "markdown"])
        self.assertEqual(0, code, err)
        code, md_alias, err = _run_cli(["budget", "status", "--demo", "--format", "md"])
        self.assertEqual(0, code, err)
        self.assertEqual(md_full, md_alias)

        # Implicit status action with --format (both space and = forms).
        code, imp_csv, err = _run_cli(["budget", "--demo", "--format", "csv"])
        self.assertEqual(0, code, err)
        self.assertTrue(imp_csv.startswith("scope,period,spend_usd,limit_usd,percent,status\r\n"))
        code, imp_md, err = _run_cli(["budget", "--demo", "--format=markdown", "--history", "3"])
        self.assertEqual(0, code, err)
        self.assertIn("#### Monthly history (last 3 months)", imp_md)

        # Order-independent --json vs non-json --format conflicts, invalid formats, subcommand misuse.
        bad_cases = [
            ["budget", "status", "--demo", "--json", "--format", "term"],
            ["budget", "status", "--demo", "--format", "term", "--json"],
            ["budget", "status", "--demo", "--json", "--format", "markdown"],
            ["budget", "status", "--demo", "--format", "markdown", "--json"],
            ["budget", "status", "--demo", "--json", "--format", "md"],
            ["budget", "status", "--demo", "--format", "md", "--json"],
            ["budget", "status", "--demo", "--json", "--format", "csv"],
            ["budget", "status", "--demo", "--format", "csv", "--json"],
            ["budget", "status", "--format", "yaml"],
            ["budget", "status", "--format", "github-summary"],
            ["budget", "status", "--format=html"],
            ["budget", "status", "--format", ""],
            ["budget", "set", "--monthly", "100", "--format", "csv"],
            ["budget", "clear", "--format", "markdown"],
            ["budget", "check", "--demo", "--format", "csv"],
        ]
        for argv in bad_cases:
            with self.subTest(argv=argv, lang="en"):
                code, _out, err = _run_cli(argv)
                self.assertEqual(2, code, f"expected exit 2 for {argv}, got {code}")
                lines = [ln for ln in err.splitlines() if ln.strip()]
                self.assertEqual(1, len(lines), f"expected single-line stderr for {argv}: {err!r}")
            with self.subTest(argv=argv, lang="zh"):
                code, _out, err = _run_cli([*argv, "--lang", "zh"])
                self.assertEqual(2, code, f"expected exit 2 for {argv} (zh), got {code}")
                lines = [ln for ln in err.splitlines() if ln.strip()]
                self.assertEqual(1, len(lines), f"expected single-line stderr for {argv} (zh): {err!r}")
                self.assertIn("参数错误：", err)

        # Help parity and preservation of budget check --format choices.
        for lang in ("en", "zh"):
            code, status_help, _ = _run_cli(["budget", "status", "--help", "--lang", lang])
            self.assertEqual(0, code)
            self.assertIn("--format", status_help)
            self.assertIn("markdown", status_help)
            self.assertIn("csv", status_help)
            code, check_help, _ = _run_cli(["budget", "check", "--help", "--lang", lang])
            self.assertEqual(0, code)
            self.assertIn("github-summary", check_help)
            self.assertIn("markdown", check_help)
            self.assertIn("md", check_help)

        # budget check --format github-summary remains intact.
        code, gh_out, err = _run_cli(["budget", "check", "--demo", "--format", "github-summary"])
        self.assertEqual(0, code, err)
        self.assertIn("### tokens budget check", gh_out)

    def test_status_markdown_export_bilingual_history_tools_escaping_and_cp1252(self):
        # EN & ZH with history, demo mode, cp1252 safety for EN.
        code, md_en, err = _run_cli(["budget", "status", "--demo", "--history", "6", "--format", "markdown", "--lang", "en"])
        self.assertEqual(0, code, err)
        md_en.encode("cp1252")
        self.assertIn("### tokens budget status (", md_en)
        self.assertIn("| Scope | Spent | Limit | Utilization | Status |", md_en)
        self.assertIn("| Monthly (", md_en)
        self.assertIn("| Daily (", md_en)
        self.assertIn("Pace:", md_en)
        self.assertIn("Safe runway:", md_en)
        self.assertIn("7d trend:", md_en)
        self.assertIn("Weighted forecast:", md_en)
        self.assertIn("#### Monthly history (last 6 months)", md_en)
        self.assertIn("| Month | Spent | Limit | Utilization | MoM | Unpriced Tokens | Status |", md_en)
        self.assertIn("Under-budget streak: 4 months", md_en)
        self.assertNotIn("⚠", md_en)
        self.assertNotIn("█", md_en)
        self.assertNotIn(self.cache_dir, md_en)

        code, md_zh, err = _run_cli(["budget", "status", "--demo", "--history", "6", "--format", "md", "--lang", "zh"])
        self.assertEqual(0, code, err)
        self.assertIn("### 花费预算（", md_zh)
        self.assertIn("| 范围 | 花费 | 上限 | 占比 | 状态 |", md_zh)
        self.assertIn("安全日均额度：", md_zh)
        self.assertIn("#### 近 6 个月预算历史", md_zh)
        self.assertIn("| 月份 | 花费 | 上限 | 占比 | 环比 | 未定价 token | 状态 |", md_zh)
        self.assertIn("连续达标：4 个月", md_zh)
        self.assertNotIn(self.cache_dir, md_zh)

        # Single-month history heading uses singular form in EN.
        code, md_one, err = _run_cli(["budget", "status", "--demo", "--history", "1", "--format", "markdown"])
        self.assertEqual(0, code, err)
        self.assertIn("#### Monthly history (last 1 month)", md_one)

        # Without --history, omits history section.
        code, md_no_hist, err = _run_cli(["budget", "status", "--demo", "--format", "markdown"])
        self.assertEqual(0, code, err)
        self.assertNotIn("Monthly history", md_no_hist)
        self.assertNotIn("Under-budget streak", md_no_hist)

        # Over-budget + per-tool rows + hostile cell escaping + config_path leak guard.
        hostile_report = {
            "schema": 1,
            "configured": True,
            "config_path": "/secret/local/budget-v1.json",
            "month": "2026-12|evil",
            "today": "2026-12-26`x",
            "days_elapsed": 26,
            "days_in_month": 31,
            "days_left": 5,
            "monthly_usd": 100.0,
            "month_spent_usd": 120.0,
            "month_percent": 120.0,
            "daily_usd": 10.0,
            "today_spent_usd": 12.0,
            "daily_percent": 120.0,
            "tool_budgets": [
                {
                    "source": "bad|tool`name\\x\nline",
                    "limit_usd": 40.0,
                    "spent_usd": 52.3,
                    "percent": 130.8,
                    "warn": True,
                    "over": True,
                    "unpriced_tokens": 0,
                },
            ],
            "warn_percent": 80,
            "warn": True,
            "daily_burn_usd": 4.62,
            "projected_month_usd": 143.22,
            "projected_cap_day": "2026-12-26",
            "days_until_cap": 0,
            "forecast": {
                "remaining_days": 6,
                "safe_daily_allowance_usd": 0.0,
                "overage_usd": 20.0,
                "pace_trend": "accelerating",
                "trend_pct": 25.0,
                "weekday_weighted_projected_usd": 145.0,
            },
            "by_source": [
                {
                    "source": "a|b`c\\d\ne",
                    "spent_usd": 52.3,
                    "share_pct": 43.6,
                    "priced_tokens": 1000,
                    "unpriced_tokens": 0,
                },
            ],
            "unpriced_tokens": True,  # malformed bool must be ignored safely
            "history": [
                {
                    "month": "2026-12|m",
                    "spend_usd": True,
                    "limit_usd": float("nan"),
                    "percent": float("inf"),
                    "status": "ok",
                    "mom_delta_pct": -0.0,
                    "unpriced_tokens": True,
                    "is_current_month": True,
                },
            ],
            "history_summary": {
                "months_requested": True,
                "under_budget_streak_months": True,
                "net_variance_usd": float("nan"),
                "avg_monthly_usd": True,
                "total_spend_usd": True,
            },
        }
        rendered = budget_cli.format_status_markdown(hostile_report, lang="en")
        rendered.encode("cp1252")
        self.assertNotIn("/secret/local/budget-v1.json", rendered)
        self.assertIn("bad\\|tool\\`name\\\\x line", rendered)
        self.assertIn("a\\|b\\`c\\\\d e", rendered)
        self.assertIn("2026-12\\|evil", rendered)
        self.assertIn("2026-12-26\\`x", rendered)
        self.assertIn("2026-12\\|m*", rendered)
        self.assertIn("Over monthly budget by $20.00", rendered)
        self.assertIn("+0.0%", rendered)
        self.assertNotIn("-0.0%", rendered)
        self.assertNotIn("Under-budget streak", rendered)
        self.assertNotIn("tokens this month have no official reference price", rendered)
        # Ensure escaped pipe never splits a table row unexpectedly.
        for line in rendered.splitlines():
            if line.startswith("| Tool:"):
                raw_unescaped_pipes = len(
                    [i for i, ch in enumerate(line) if ch == "|" and (i == 0 or line[i - 1] != "\\")]
                )
                self.assertEqual(6, raw_unescaped_pipes, line)

        # Unconfigured markdown (EN & ZH).
        unconf = budget_cli.compute_status([], today=date(2026, 12, 26), tz_name="UTC", budget_cfg=None)
        unconf_en = budget_cli.format_status_markdown(unconf, lang="en")
        unconf_en.encode("cp1252")
        self.assertIn("UNCONFIGURED", unconf_en)
        self.assertIn("tokens budget set --monthly 100", unconf_en)
        unconf_zh = budget_cli.format_status_markdown(unconf, lang="zh")
        self.assertIn("未配置", unconf_zh)

    def test_status_csv_export_rfc4180_headers_formula_guard_and_numeric_safety(self):
        import csv as _csv

        # Summary CSV (without --history): exact header, CRLF, no BOM, no trailing extra LF.
        code, csv_sum, err = _run_cli(["budget", "status", "--demo", "--format", "csv"])
        self.assertEqual(0, code, err)
        self.assertFalse(csv_sum.startswith("\ufeff"))
        self.assertTrue(csv_sum.endswith("\r\n"))
        self.assertFalse(csv_sum.endswith("\r\n\r\n"))
        self.assertNotIn("\n", csv_sum.replace("\r\n", ""))
        sum_rows = list(_csv.reader(io.StringIO(csv_sum, newline="")))
        self.assertEqual(["scope", "period", "spend_usd", "limit_usd", "percent", "status"], sum_rows[0])
        self.assertEqual("monthly", sum_rows[1][0])
        self.assertEqual("84.5", sum_rows[1][2])
        self.assertEqual("100.0", sum_rows[1][3])
        self.assertEqual("84.5", sum_rows[1][4])
        self.assertEqual("warn", sum_rows[1][5])
        self.assertEqual("daily", sum_rows[2][0])
        self.assertEqual("ok", sum_rows[2][5])

        # History CSV (with --history 6): exact header, 6 rows, oldest-to-newest, current month flag.
        code, csv_hist, err = _run_cli(["budget", "status", "--demo", "--history", "6", "--format", "csv"])
        self.assertEqual(0, code, err)
        self.assertFalse(csv_hist.startswith("\ufeff"))
        self.assertTrue(csv_hist.endswith("\r\n"))
        self.assertNotIn("\n", csv_hist.replace("\r\n", ""))
        hist_rows = list(_csv.reader(io.StringIO(csv_hist, newline="")))
        self.assertEqual(
            ["month", "spend_usd", "limit_usd", "percent", "status", "mom_delta_pct", "unpriced_tokens", "is_current_month"],
            hist_rows[0],
        )
        self.assertEqual(7, len(hist_rows))
        self.assertEqual("", hist_rows[1][5])  # first month has no MoM delta
        self.assertEqual(["false"] * 5 + ["true"], [r[7] for r in hist_rows[1:]])
        self.assertTrue(any(r[4] == "over" for r in hist_rows[1:]))
        # All numeric columns parse cleanly without NaN/Inf/-0.0.
        for row in hist_rows[1:]:
            for col in (1, 2, 3, 5):
                val = row[col]
                if val != "":
                    self.assertNotEqual("-0.0", val)
                    num = float(val)
                    self.assertTrue(math.isfinite(num))

        # Per-tool rows + formula injection protection on text columns + numeric purity.
        hostile_summary = {
            "configured": True,
            "month": "=CMD|' /C calc'!A0",
            "today": "+SUM(1,2)",
            "month_spent_usd": -0.0,
            "monthly_usd": 1e-6,
            "month_percent": float("nan"),
            "today_spent_usd": float("inf"),
            "daily_usd": True,
            "daily_percent": -12.3,
            "warn_percent": 80,
            "tool_budgets": [
                {
                    "source": "claude",
                    "spent_usd": 52.3,
                    "limit_usd": 40.0,
                    "percent": 130.8,
                    "warn": True,
                    "over": True,
                },
            ],
        }
        s_csv = budget_cli.format_status_csv(hostile_summary)
        s_rows = list(_csv.reader(io.StringIO(s_csv, newline="")))
        self.assertEqual("'=CMD|' /C calc'!A0", s_rows[1][1])
        self.assertEqual("0.0", s_rows[1][2])
        self.assertEqual("0.000001", s_rows[1][3])
        self.assertEqual("", s_rows[1][4])
        self.assertEqual("'+SUM(1,2)", s_rows[2][1])
        self.assertEqual("", s_rows[2][2])
        self.assertEqual("", s_rows[2][3])
        self.assertEqual("-12.3", s_rows[2][4])
        self.assertEqual("tool:claude", s_rows[3][0])
        self.assertEqual("over", s_rows[3][5])

        # History formula injection guard across all trigger characters.
        hostile_hist = {
            "configured": True,
            "history": [
                {"month": "=1+1", "spend_usd": 1.0, "limit_usd": 2.0, "percent": 50.0, "status": "-bad", "mom_delta_pct": -5.5, "unpriced_tokens": 0, "is_current_month": False},
                {"month": "@SUM(A1)", "spend_usd": -0.0, "limit_usd": None, "percent": float("inf"), "status": "\tevil", "mom_delta_pct": float("nan"), "unpriced_tokens": True, "is_current_month": True},
                {"month": "\rCR", "spend_usd": Decimal("0.000001"), "limit_usd": Decimal("10"), "percent": Decimal("-0.0"), "status": "\ufeff=x", "mom_delta_pct": None, "unpriced_tokens": 42, "is_current_month": False},
            ],
        }
        h_csv = budget_cli.format_status_csv(hostile_hist)
        h_rows = list(_csv.reader(io.StringIO(h_csv, newline="")))
        self.assertEqual("'=1+1", h_rows[1][0])
        self.assertEqual("'-bad", h_rows[1][4])
        self.assertEqual("-5.5", h_rows[1][5])
        self.assertEqual("'@SUM(A1)", h_rows[2][0])
        self.assertEqual("0.0", h_rows[2][1])
        self.assertEqual("", h_rows[2][3])
        self.assertEqual("'\tevil", h_rows[2][4])
        self.assertEqual("", h_rows[2][6])
        self.assertEqual("true", h_rows[2][7])
        self.assertEqual("'\rCR", h_rows[3][0])
        self.assertEqual("0.000001", h_rows[3][1])
        self.assertEqual("0.0", h_rows[3][3])
        self.assertEqual("'\ufeff=x", h_rows[3][4])
        self.assertEqual("42", h_rows[3][6])

    def test_status_exports_with_saved_config_and_unconfigured_real_records(self):
        import csv as _csv

        pricing_catalog.save_catalog({
            "schema": 1,
            "updated_at": "2026-12-26T00:00:00Z",
            "sources": ["official"],
            "prices": {
                "synthetic-export-model": {
                    "vendor": "synthetic",
                    "rates": ["10", "0", "0", "0", "0"],
                    "catalog": "official_catalog",
                    "catalog_label": "tokens pricing.json",
                    "date": "2026-12-26",
                    "tier": "test",
                }
            },
        }, cache_dir=self.cache_dir)

        today = datetime.now(config.TZ).date()
        today_str = today.isoformat()
        recs = [
            _make_record(today_str, "synthetic-export-model", 1_000_000, source="claude"),
            _make_record(today_str, "synthetic-export-model", 500_000, source="codex"),
        ]

        # Unconfigured real records MUST still be read for markdown and csv exports.
        with (
            mock.patch("tokens_cli.sources.resolve", return_value=(["claude", "codex"], ["claude", "codex"], [], True)),
            mock.patch("tokens_cli.readers.read_all", return_value=recs),
        ):
            code, md_unconf, err = _run_cli(["budget", "status", "--format", "markdown"])
            self.assertEqual(0, code, err)
            self.assertIn("UNCONFIGURED", md_unconf)
            self.assertIn("$15.00 | — | — | UNCONFIGURED", md_unconf)
            code, csv_unconf, err = _run_cli(["budget", "status", "--format", "csv"])
            self.assertEqual(0, code, err)
            rows = list(_csv.reader(io.StringIO(csv_unconf, newline="")))
            self.assertEqual("unconfigured", rows[1][5])
            self.assertEqual("15.0", rows[1][2])
            self.assertEqual("", rows[1][3])

        # Configured with monthly/daily/per-tool limits: exports include tool rows and never leak path.
        budget_cli.update_budget(
            monthly_usd=100.0,
            daily_usd=10.0,
            tool_monthly_usd={"claude": 50.0, "codex": 25.0},
            warn_percent=80,
        )
        with (
            mock.patch("tokens_cli.sources.resolve", return_value=(["claude", "codex"], ["claude", "codex"], [], True)),
            mock.patch("tokens_cli.readers.read_all", return_value=recs),
        ):
            code, md_cfg, err = _run_cli(["budget", "status", "--format", "markdown"])
            self.assertEqual(0, code, err)
            self.assertIn("Tool: Claude Code", md_cfg)
            self.assertIn("Tool: Codex (", md_cfg)
            self.assertNotIn(self.cache_dir, md_cfg)
            md_cfg.encode("cp1252")

            code, csv_cfg, err = _run_cli(["budget", "status", "--format", "csv"])
            self.assertEqual(0, code, err)
            rows = list(_csv.reader(io.StringIO(csv_cfg, newline="")))
            scopes = [r[0] for r in rows[1:]]
            self.assertEqual(["monthly", "daily", "tool:claude", "tool:codex"], scopes)
            self.assertNotIn(self.cache_dir, csv_cfg)


class TestBudgetSmartSuggest(_TempCacheMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        orig_tz = config.timezone_name()
        self.addCleanup(config.set_timezone, orig_tz)
        config.set_timezone("UTC")

    def _save_simple_catalog(self, rate="10"):
        pricing_catalog.save_catalog({
            "schema": 1,
            "updated_at": "2026-12-26T00:00:00Z",
            "sources": ["official"],
            "prices": {
                "synthetic-suggest-model": {
                    "vendor": "synthetic",
                    "rates": [rate, "0", "0", "0", "0"],
                    "catalog": "official_catalog",
                    "catalog_label": "tokens pricing.json",
                    "date": "2026-12-26",
                    "tier": "test",
                }
            },
        }, cache_dir=self.cache_dir)

    def test_round_up_tier_boundaries_and_monotonicity(self):
        self.assertIsNone(budget_cli._round_up_tier(Decimal("0")))
        self.assertIsNone(budget_cli._round_up_tier(Decimal("-5")))
        self.assertIsNone(budget_cli._round_up_tier(Decimal("NaN")))
        self.assertIsNone(budget_cli._round_up_tier(Decimal("Infinity")))

        cases = [
            ("0.0001", 1),
            ("1", 1),
            ("1.0001", 2),
            ("2", 2),
            ("2.01", 5),
            ("5", 5),
            ("5.01", 10),
            ("10", 10),
            ("10.01", 15),
            ("24.99", 25),
            ("25", 25),
            ("25.01", 30),
            ("49.99", 50),
            ("50", 50),
            ("74.83", 75),
            ("75", 75),
            ("75.01", 80),
            ("80", 80),
            ("80.01", 100),
            ("100", 100),
            ("100.01", 125),
            ("120.90", 125),
            ("125", 125),
            ("125.01", 150),
            ("200.01", 250),
            ("999", 1000),
            ("1000", 1000),
            ("1000.01", 1250),
            ("1000000000", 1_000_000_000),
            ("9999999999", 1_000_000_000),
        ]
        for raw, expected in cases:
            with self.subTest(raw=raw):
                self.assertEqual(expected, budget_cli._round_up_tier(Decimal(raw)))

        # Monotonicity across buffer percentages 0 <= 20 <= 50 <= 100.
        prev_d = prev_m = 0
        prev_tools = {}
        for buf in (0, 20, 50, 100):
            rep = budget_cli.build_demo_status(
                today=date(2026, 12, 26),
                tz_name="UTC",
                budget_cfg=None,
                suggest_buffer=buf,
            )
            sug = rep["suggestion"]
            self.assertTrue(sug["has_data"])
            self.assertEqual(buf, sug["buffer_percent"])
            self.assertGreaterEqual(sug["daily_usd"], prev_d)
            self.assertGreaterEqual(sug["monthly_usd"], prev_m)
            for src, val in sug["tool_monthly_usd"].items():
                self.assertGreaterEqual(val, prev_tools.get(src, 0))
                prev_tools[src] = val
            prev_d = sug["daily_usd"]
            prev_m = sug["monthly_usd"]

    def test_exact_decimal_math_and_bool_guards(self):
        # Exact decimal boundary: daily = 0.1 + 0.2 = 0.3 over 1 day, dim = 30 -> monthly = 9.0.
        # Buffer 0 -> daily 1, monthly 9 -> 10.
        sug = budget_cli._compute_suggestion(
            month_cost=Decimal("0.1") + Decimal("0.2"),
            days_elapsed=1,
            days_in_month=30,
            source_buckets={
                "claude": {"cost": Decimal("0.2")},
                "codex": {"cost": Decimal("0.1")},
            },
            buffer_percent=0,
        )
        self.assertTrue(sug["has_data"])
        self.assertEqual("current_month_pace", sug["basis"])
        self.assertEqual(0.3, sug["observed_daily_usd"])
        self.assertEqual(9.0, sug["observed_monthly_usd"])
        self.assertEqual(1, sug["daily_usd"])
        self.assertEqual(10, sug["monthly_usd"])
        self.assertEqual({"claude": 10, "codex": 5}, sug["tool_monthly_usd"])
        self.assertEqual(
            "tokens budget set --daily 1 --monthly 10 --tool claude=10 --tool codex=5",
            sug["command"],
        )

        # Generated command must be directly accepted by `tokens budget set`.
        cmd_argv = sug["command"].split()[1:]  # drop leading 'tokens'
        code, _out, err = _run_cli(cmd_argv)
        self.assertEqual(0, code, err)
        saved = budget_cli.load_budget(cache_dir=self.cache_dir)
        self.assertEqual(1.0, saved["daily_usd"])
        self.assertEqual(10.0, saved["monthly_usd"])
        self.assertEqual({"claude": 10.0, "codex": 5.0}, saved["tool_monthly_usd"])

        # Bool / out-of-range guards in Python API.
        for bad_buf in (True, False, -1, 101, 20.5, "20"):
            with self.subTest(bad_buf=bad_buf):
                with self.assertRaises(ValueError):
                    budget_cli._compute_suggestion(
                        month_cost=Decimal("10"),
                        days_elapsed=1,
                        days_in_month=30,
                        source_buckets={},
                        buffer_percent=bad_buf,
                    )
                with self.assertRaises(ValueError):
                    budget_cli.compute_status([], today=date(2026, 12, 26), tz_name="UTC", suggest_buffer=bad_buf)
                with self.assertRaises(ValueError):
                    budget_cli.build_demo_status(today=date(2026, 12, 26), tz_name="UTC", suggest_buffer=bad_buf)

    def test_unconfigured_strictly_read_only_and_zero_writes(self):
        # Point CACHE_DIR to a non-existent directory to guarantee zero writes and zero mkdir.
        missing_dir = os.path.join(self.cache_dir, "never-created-subdir")
        today = date(2026, 12, 10)
        fixed_now = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)

        class _FrozenDateTime(datetime):
            @classmethod
            def now(cls, tz=None):
                return fixed_now.astimezone(tz) if tz is not None else fixed_now.replace(tzinfo=None)

        # Save catalog in real temp dir BEFORE switching CACHE_DIR, or use built-in priced model.
        table = outcomes._reference_rates()
        model = next(m for m, r in sorted(table.items()) if r[0] is not None and r[0] > 0)
        rate = table[model][0]
        recs = [
            _make_record("2026-12-05", model, 2_000_000, source="claude"),
            _make_record("2026-12-10", model, 1_000_000, source="codex"),
        ]
        read_mock = mock.Mock(return_value=recs)
        with (
            mock.patch.object(config, "CACHE_DIR", missing_dir),
            mock.patch.object(budget_cli, "datetime", _FrozenDateTime),
            mock.patch("tokens_cli.sources.resolve", return_value=(["claude", "codex"], ["claude", "codex"], [], True)),
            mock.patch("tokens_cli.readers.read_all", read_mock),
            mock.patch("os.makedirs", side_effect=AssertionError("must not create directories")),
        ):
            code, out_json, err = _run_cli(["budget", "status", "--suggest", "--buffer", "20", "--json"])
            self.assertEqual(0, code, err)
            code, out_term_en, err = _run_cli(["budget", "status", "--suggest", "--lang", "en"])
            self.assertEqual(0, code, err)
            code, out_term_zh, err = _run_cli(["budget", "status", "--suggest", "--lang", "zh"])
            self.assertEqual(0, code, err)
            code, out_md, err = _run_cli(["budget", "status", "--suggest", "--format", "md"])
            self.assertEqual(0, code, err)
            code, out_csv, err = _run_cli(["budget", "status", "--suggest", "--format", "csv"])
            self.assertEqual(0, code, err)

        self.assertFalse(os.path.exists(missing_dir))
        self.assertTrue(all(call.kwargs.get("use_cache") is False for call in read_mock.call_args_list))

        data = json.loads(out_json)
        self.assertFalse(data["configured"])
        sug = data["suggestion"]
        self.assertTrue(sug["has_data"])
        self.assertEqual("current_month_pace", sug["basis"])
        self.assertEqual(20, sug["buffer_percent"])
        expected_total = rate * Decimal(3)
        self.assertAlmostEqual(float(expected_total / Decimal(10)), sug["observed_daily_usd"], places=5)
        self.assertAlmostEqual(float(expected_total * Decimal(31) / Decimal(10)), sug["observed_monthly_usd"], places=5)
        self.assertIsInstance(sug["daily_usd"], int)
        self.assertIsInstance(sug["monthly_usd"], int)
        self.assertEqual({"claude", "codex"}, set(sug["tool_monthly_usd"].keys()))
        self.assertTrue(sug["command"].startswith("tokens budget set --daily "))

        self.assertIn("Suggested budget (+20% buffer, current month pace):", out_term_en)
        self.assertIn("Apply:", out_term_en)
        self.assertIn("智能推荐预算（含 20% 安全余量，基于本月节奏）：", out_term_zh)
        self.assertIn("应用：", out_term_zh)
        self.assertIn("#### Suggested budget (+20% buffer, current month pace)", out_md)
        out_md.encode("cp1252")
        self.assertTrue(out_csv.startswith("scope,observed_usd,suggested_usd,buffer_percent,basis,has_data\r\n"))

        # Without --suggest, `budget status --json` must NOT include "suggestion".
        with (
            mock.patch.object(budget_cli, "datetime", _FrozenDateTime),
            mock.patch("tokens_cli.sources.resolve", return_value=([], [], [], False)),
        ):
            code, default_json, err = _run_cli(["budget", "status", "--json"])
            self.assertEqual(0, code, err)
            self.assertNotIn("suggestion", json.loads(default_json))

    def test_recent_14d_fallback_and_zero_spend_honesty(self):
        self._save_simple_catalog(rate="10")
        # Dec 1 with spend in late November -> uses recent_14d fallback.
        recs_nov = [
            _make_record("2026-11-25", "synthetic-suggest-model", 1_400_000, source="claude"),
            _make_record("2026-11-28", "synthetic-suggest-model", 1_400_000, source="gemini"),
        ]
        rep = budget_cli.compute_status(recs_nov, today=date(2026, 12, 1), tz_name="UTC", suggest_buffer=20)
        sug = rep["suggestion"]
        self.assertTrue(sug["has_data"])
        self.assertEqual("recent_14d", sug["basis"])
        self.assertEqual(14, sug["window_days"])
        # $28 / 14d = $2.00/day; * 1.2 = $2.40 -> $5. Monthly: $62 * 1.2 = $74.40 -> $75.
        self.assertEqual(2.0, sug["observed_daily_usd"])
        self.assertEqual(62.0, sug["observed_monthly_usd"])
        self.assertEqual(5, sug["daily_usd"])
        self.assertEqual(75, sug["monthly_usd"])
        # Each tool has 50% share: 62 * 0.5 * 1.2 = 37.2 -> $40.
        self.assertEqual({"claude": 40, "gemini": 40}, sug["tool_monthly_usd"])

        # Zero spend (empty and unpriced-only) -> honestly return None / no recommendation.
        for label, empty_recs in (
            ("empty", []),
            ("unpriced_only", [_make_record("2026-12-10", "unknown-unpriced-xyz", 500_000, source="claude")]),
        ):
            with self.subTest(label=label):
                rep_empty = budget_cli.compute_status(
                    empty_recs, today=date(2026, 12, 10), tz_name="UTC", suggest_buffer=20
                )
                sug_e = rep_empty["suggestion"]
                self.assertFalse(sug_e["has_data"])
                self.assertEqual("no_spend", sug_e["basis"])
                self.assertEqual(0, sug_e["window_days"])
                self.assertEqual(0.0, sug_e["observed_daily_usd"])
                self.assertEqual(0.0, sug_e["observed_monthly_usd"])
                self.assertIsNone(sug_e["daily_usd"])
                self.assertIsNone(sug_e["monthly_usd"])
                self.assertEqual({}, sug_e["tool_monthly_usd"])
                self.assertIsNone(sug_e["command"])

                term_en = budget_cli.format_status(rep_empty, lang="en")
                self.assertIn("No priced spend observed yet; no budget limits recommended.", term_en)
                self.assertNotIn("Apply:", term_en)
                term_en.encode("ascii")

                term_zh = budget_cli.format_status(rep_empty, lang="zh")
                self.assertIn("暂无已计价消费记录，暂不生成预算推荐。", term_zh)
                self.assertNotIn("应用：", term_zh)

                md_en = budget_cli.format_status_markdown(rep_empty, lang="en")
                self.assertIn("No priced spend observed yet; no budget limits recommended.", md_en)
                md_en.encode("cp1252")

                import csv as _csv
                csv_out = budget_cli.format_status_csv(rep_empty)
                rows = list(_csv.reader(io.StringIO(csv_out, newline="")))
                self.assertEqual(["daily", "0.0", "", "20", "no_spend", "false"], rows[1])
                self.assertEqual(["monthly", "0.0", "", "20", "no_spend", "false"], rows[2])
                self.assertEqual(3, len(rows))

    def test_command_injection_defense_and_invalid_cli_flags(self):
        self._save_simple_catalog(rate="10")
        recs = [
            _make_record("2026-12-10", "synthetic-suggest-model", 1_000_000, source="claude"),
            _make_record("2026-12-10", "synthetic-suggest-model", 1_000_000, source="claude; rm -rf /"),
            _make_record("2026-12-10", "synthetic-suggest-model", 1_000_000, source="$(id)"),
            _make_record("2026-12-10", "synthetic-suggest-model", 1_000_000, source="=CMD|' /C calc'!A0"),
        ]
        rep = budget_cli.compute_status(recs, today=date(2026, 12, 10), tz_name="UTC", suggest_buffer=20)
        sug = rep["suggestion"]
        # Only canonical whitelisted tool 'claude' may appear in tool_monthly_usd and command.
        self.assertEqual(["claude"], list(sug["tool_monthly_usd"].keys()))
        self.assertNotIn("rm -rf", sug["command"])
        self.assertNotIn("$(id)", sug["command"])
        self.assertNotIn("CMD", sug["command"])
        self.assertIn("--tool claude=", sug["command"])

        # Direct call to _build_suggest_command with hostile input ignores non-whitelisted names.
        self.assertIsNone(budget_cli._build_suggest_command(None, None, {"evil;ls": 50, "claude": True}))

        # Strict CLI validation (EN & ZH, exit 2, single-line stderr).
        bad_cases = [
            ["budget", "status", "--buffer", "20"],
            ["budget", "--buffer", "20"],
            ["budget", "status", "--suggest", "--buffer", "10", "--buffer", "20"],
            ["budget", "status", "--suggest", "--buffer", "-1"],
            ["budget", "status", "--suggest", "--buffer=-1"],
            ["budget", "status", "--suggest", "--buffer", "101"],
            ["budget", "status", "--suggest", "--buffer", "20.5"],
            ["budget", "status", "--suggest", "--buffer", "abc"],
            ["budget", "status", "--suggest", "--buffer", "true"],
            ["budget", "status", "--suggest", "--buffer", "False"],
            ["budget", "status", "--suggest", "--buffer", "nan"],
            ["budget", "status", "--suggest", "--buffer", "inf"],
            ["budget", "status", "--suggest", "--buffer", ""],
            ["budget", "status", "--suggest", "--buffer="],
            ["budget", "status", "--suggest", "--buffer", "２０"],
            ["budget", "status", "--suggest", "--json", "--format", "csv"],
            ["budget", "set", "--monthly", "100", "--suggest"],
            ["budget", "set", "--monthly", "100", "--buffer", "20"],
            ["budget", "clear", "--suggest"],
            ["budget", "check", "--suggest"],
            ["budget", "check", "--buffer", "20"],
        ]
        for argv in bad_cases:
            with self.subTest(argv=argv, lang="en"):
                code, _out, err = _run_cli(argv)
                self.assertEqual(2, code, f"expected exit 2 for {argv}, got {code}")
                lines = [ln for ln in err.splitlines() if ln.strip()]
                self.assertEqual(1, len(lines), f"expected single-line stderr for {argv}: {err!r}")
            with self.subTest(argv=argv, lang="zh"):
                code, _out, err = _run_cli([*argv, "--lang", "zh"])
                self.assertEqual(2, code, f"expected exit 2 for {argv} (zh), got {code}")
                lines = [ln for ln in err.splitlines() if ln.strip()]
                self.assertEqual(1, len(lines), f"expected single-line stderr for {argv} (zh): {err!r}")
                self.assertIn("参数错误：", err)

    def test_demo_formats_implicit_status_source_filter_and_ascii_safety(self):
        import csv as _csv

        class _AsciiStream(io.StringIO):
            encoding = "ascii"

        # Implicit status + `--buffer=25` + demo source filter.
        code, raw_json, err = _run_cli(["budget", "--demo", "--source", "claude", "--buffer=25", "--suggest", "--json"])
        self.assertEqual(0, code, err)
        data = json.loads(raw_json)
        sug = data["suggestion"]
        self.assertTrue(sug["has_data"])
        self.assertEqual(25, sug["buffer_percent"])
        self.assertEqual(["claude"], list(sug["tool_monthly_usd"].keys()))
        self.assertIn("--tool claude=", sug["command"])
        self.assertNotIn("codex", sug["command"])

        # Term ASCII stream degradation (suggestion block uses '|' and pure ASCII).
        buf = _AsciiStream()
        code = budget_cli.run_cli(["budget", "status", "--demo", "--suggest", "--lang", "en"], stream=buf)
        self.assertEqual(0, code)
        ascii_out = buf.getvalue()
        sug_start = ascii_out.index("Suggested budget (+20% buffer, current month pace):")
        sug_block = ascii_out[sug_start:]
        sug_block.encode("ascii")
        self.assertIn(" | ", sug_block)
        self.assertIn("Suggested budget (+20% buffer, current month pace):", sug_block)

        # Markdown (full + alias) EN/ZH + cp1252 + hostile dict safety.
        code, md_en, err = _run_cli(["budget", "status", "--demo", "--suggest", "--format", "markdown", "--lang", "en"])
        self.assertEqual(0, code, err)
        code, md_alias, err = _run_cli(["budget", "status", "--demo", "--suggest", "--format", "md", "--lang", "en"])
        self.assertEqual(0, code, err)
        self.assertEqual(md_en, md_alias)
        md_en.encode("cp1252")
        self.assertIn("#### Suggested budget (+20% buffer, current month pace)", md_en)
        self.assertIn("| Daily |", md_en)
        self.assertIn("| Monthly |", md_en)
        self.assertIn("| Tool: Claude Code |", md_en)
        self.assertIn("- Apply: `tokens budget set --daily ", md_en)
        self.assertNotIn(self.cache_dir, md_en)

        code, md_zh, err = _run_cli(["budget", "status", "--demo", "--suggest", "--format", "md", "--lang", "zh"])
        self.assertEqual(0, code, err)
        self.assertIn("#### 智能推荐预算（含 20% 安全余量，基于本月节奏）", md_zh)
        self.assertIn("- 应用：`tokens budget set --daily ", md_zh)

        # CSV RFC 4180 + formula safety + numeric purity.
        code, csv_demo, err = _run_cli(["budget", "status", "--demo", "--suggest", "--format", "csv"])
        self.assertEqual(0, code, err)
        self.assertFalse(csv_demo.startswith("\ufeff"))
        self.assertTrue(csv_demo.endswith("\r\n"))
        self.assertNotIn("\n", csv_demo.replace("\r\n", ""))
        rows = list(_csv.reader(io.StringIO(csv_demo, newline="")))
        self.assertEqual(["scope", "observed_usd", "suggested_usd", "buffer_percent", "basis", "has_data"], rows[0])
        self.assertEqual("daily", rows[1][0])
        self.assertEqual("monthly", rows[2][0])
        self.assertEqual(["tool:claude", "tool:codex", "tool:gemini", "tool:opencode"], [r[0] for r in rows[3:]])

        hostile_csv = budget_cli.format_status_csv({
            "configured": False,
            "suggestion": {
                "has_data": True,
                "basis": "=CMD|' /C calc'!A0",
                "buffer_percent": True,
                "observed_daily_usd": -0.0,
                "daily_usd": float("nan"),
                "observed_monthly_usd": float("inf"),
                "monthly_usd": True,
                "tool_monthly_usd": {"claude": 50},
            },
        })
        h_rows = list(_csv.reader(io.StringIO(hostile_csv, newline="")))
        self.assertEqual("0.0", h_rows[1][1])
        self.assertEqual("", h_rows[1][2])
        self.assertEqual("", h_rows[1][3])
        self.assertEqual("'=CMD|' /C calc'!A0", h_rows[1][4])
        self.assertEqual("", h_rows[2][1])
        self.assertEqual("", h_rows[2][2])

        # Help output covers --suggest and --buffer in both EN and ZH.
        for lang in ("en", "zh"):
            code, help_out, _ = _run_cli(["budget", "status", "--help", "--lang", lang])
            self.assertEqual(0, code)
            self.assertIn("--suggest", help_out)
            self.assertIn("--buffer", help_out)


class TestBudgetCheckMarkdownAndMutex(_TempCacheMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        orig_tz = config.timezone_name()
        self.addCleanup(config.set_timezone, orig_tz)
        config.set_timezone("UTC")

    def _assert_table_rows_intact(self, md_text):
        table_rows = [ln for ln in md_text.splitlines() if ln.startswith("|")]
        self.assertGreaterEqual(len(table_rows), 4, md_text)
        for row in table_rows:
            unescaped = [
                i for i, ch in enumerate(row)
                if ch == "|" and (i == 0 or row[i - 1] != "\\")
            ]
            # 5 columns -> 6 unescaped pipe delimiters (leading + 4 inner + trailing).
            self.assertEqual(6, len(unescaped), f"broken table row: {row!r}")

    def test_check_format_aliases_defaults_duplicates_and_conflicts_en_zh(self):
        code, term_def, err = _run_cli(["budget", "check", "--demo"])
        self.assertEqual(0, code, err)
        code, term_exp, err = _run_cli(["budget", "check", "--demo", "--format", "term"])
        self.assertEqual(0, code, err)
        self.assertEqual(term_def, term_exp)

        code, json_flag, err = _run_cli(["budget", "check", "--demo", "--json"])
        self.assertEqual(0, code, err)
        code, json_fmt, err = _run_cli(["budget", "check", "--demo", "--format", "json"])
        self.assertEqual(0, code, err)
        code, json_both, err = _run_cli(["budget", "check", "--demo", "--json", "--format", "json"])
        self.assertEqual(0, code, err)
        self.assertEqual(json_flag, json_fmt)
        self.assertEqual(json_flag, json_both)
        json.loads(json_fmt, parse_constant=lambda c: (_ for _ in ()).throw(AssertionError(c)))

        for lang in ("en", "zh"):
            code_m, md_full, err_m = _run_cli(["budget", "check", "--demo", "--format", "markdown", "--lang", lang])
            self.assertEqual(0, code_m, err_m)
            code_a, md_alias, err_a = _run_cli(["budget", "check", "--demo", "--format", "md", "--lang", lang])
            self.assertEqual(0, code_a, err_a)
            self.assertEqual(md_full, md_alias)
            if lang == "en":
                md_full.encode("ascii")
                md_full.encode("cp1252")

        bad_cases = [
            ["budget", "check", "--demo", "--format", "term", "--format", "term"],
            ["budget", "check", "--demo", "--format", "json", "--format", "markdown"],
            ["budget", "check", "--demo", "--format", "md", "--format", "markdown"],
            ["budget", "check", "--demo", "--format", "github-summary", "--format", "md"],
            ["budget", "check", "--demo", "--json", "--format", "markdown"],
            ["budget", "check", "--demo", "--format", "markdown", "--json"],
            ["budget", "check", "--demo", "--json", "--format", "md"],
            ["budget", "check", "--demo", "--format", "md", "--json"],
            ["budget", "check", "--demo", "--format", "yaml"],
            ["budget", "check", "--demo", "--format", "csv"],
            ["budget", "check", "--demo", "--format="],
            ["budget", "check", "--demo", "--format", "bad\u2028line"],
        ]
        for argv in bad_cases:
            with self.subTest(argv=argv, lang="en"):
                code, out, err = _run_cli(argv)
                self.assertEqual(2, code, f"expected 2 for {argv}, got {code}")
                self.assertEqual("", out)
                lines = [ln for ln in err.splitlines() if ln.strip()]
                self.assertEqual(1, len(lines), f"expected single-line stderr for {argv}: {err!r}")
            with self.subTest(argv=argv, lang="zh"):
                code, out, err = _run_cli([*argv, "--lang", "zh"])
                self.assertEqual(2, code, f"expected 2 for {argv} (zh), got {code}")
                self.assertEqual("", out)
                lines = [ln for ln in err.splitlines() if ln.strip()]
                self.assertEqual(1, len(lines), f"expected single-line stderr for {argv} (zh): {err!r}")
                self.assertIn("参数错误：", err)

    def test_check_markdown_bilingual_cards_exit_codes_and_demo_read_only(self):
        with (
            mock.patch.object(budget_cli, "load_budget", side_effect=AssertionError("demo must not read config")),
            mock.patch.object(budget_cli, "save_budget", side_effect=AssertionError("demo must not write config")),
            mock.patch("tokens_cli.readers.read_all", side_effect=AssertionError("demo must not read logs")),
        ):
            # PASS (monthly=200, daily=20, tool claude=100 -> all under 80% warn)
            code, md_pass, err = _run_cli([
                "budget", "check", "--demo", "--monthly", "200", "--daily", "20",
                "--tool", "claude=100", "--format", "markdown", "--lang", "en",
            ])
            self.assertEqual(0, code, err)
            md_pass.encode("ascii")
            md_pass.encode("cp1252")
            self.assertTrue(md_pass.startswith("### tokens budget check - PASS [Demo]"))
            self.assertIn("| Scope | Spent | Limit | Pct | Status |", md_pass)
            self.assertIn("| Monthly (", md_pass)
            self.assertIn("| Daily (", md_pass)
            self.assertIn("| Tool: Claude Code (", md_pass)
            self.assertIn("| PASS |", md_pass)
            self.assertNotIn("| EXCEEDED |", md_pass)
            self._assert_table_rows_intact(md_pass)

            # WARN -> exit 0 on over, exit 10 on warn
            code, md_warn, err = _run_cli([
                "budget", "check", "--demo", "--fail-on", "warn", "--format", "md", "--lang", "en",
            ])
            self.assertEqual(10, code, err)
            md_warn.encode("ascii")
            self.assertTrue(md_warn.startswith("### tokens budget check - WARN [Demo]"))
            self.assertIn("| WARN |", md_warn)
            self.assertIn("125,000", md_warn)
            self._assert_table_rows_intact(md_warn)

            # EXCEEDED (monthly + daily + tool) -> exit 11 EN & ZH
            code, md_over_en, err = _run_cli([
                "budget", "check", "--demo", "--monthly", "50", "--daily", "5",
                "--tool", "claude=40", "--format", "markdown", "--lang", "en",
            ])
            self.assertEqual(11, code, err)
            md_over_en.encode("ascii")
            md_over_en.encode("cp1252")
            self.assertTrue(md_over_en.startswith("### tokens budget check - EXCEEDED [Demo]"))
            self.assertEqual(3, md_over_en.count("| EXCEEDED |"))
            self.assertIn("`monthly_over`", md_over_en)
            self.assertIn("`daily_over`", md_over_en)
            self.assertIn("`tool_over:claude`", md_over_en)
            self._assert_table_rows_intact(md_over_en)

            code, md_over_zh, err = _run_cli([
                "budget", "check", "--demo", "--monthly", "50", "--daily", "5",
                "--tool", "claude=40", "--format", "md", "--lang", "zh",
            ])
            self.assertEqual(11, code, err)
            self.assertTrue(md_over_zh.startswith("### 花费预算门禁 - EXCEEDED [示例]"))
            self.assertIn("| 范围 | 花费 | 上限 | 占比 | 状态 |", md_over_zh)
            self.assertIn("| 本月（", md_over_zh)
            self.assertIn("| 今日（", md_over_zh)
            self.assertIn("| 工具：Claude Code（", md_over_zh)
            self.assertEqual(3, md_over_zh.count("| EXCEEDED |"))
            self.assertIn("- 失败策略：`--fail-on over`（退出码 11）", md_over_zh)
            self._assert_table_rows_intact(md_over_zh)

        # Unconfigured with and without --allow-unconfigured
        with mock.patch("tokens_cli.readers.read_all", side_effect=AssertionError("must not read logs")):
            code, md_unconf, err = _run_cli(["budget", "check", "--format", "markdown", "--lang", "en"])
            self.assertEqual(2, code, err)
            md_unconf.encode("ascii")
            self.assertTrue(md_unconf.startswith("### tokens budget check - UNCONFIGURED"))
            code, md_unconf_ok, err = _run_cli([
                "budget", "check", "--allow-unconfigured", "--format", "md", "--lang", "zh",
            ])
            self.assertEqual(0, code, err)
            self.assertTrue(md_unconf_ok.startswith("### 花费预算门禁 - UNCONFIGURED"))
            self.assertIn("尚未配置预算上限", md_unconf_ok)

    def test_check_markdown_sanitizes_hostile_cells_bools_and_paths(self):
        hostile = {
            "schema": 1,
            "action": "check",
            "status": "over",
            "exit_code": 11,
            "fail_on": "over`x\ny",
            "reasons": ["monthly_over", "tool_over:bad|tool`name\nline\u2028z"],
            "timezone": "UTC",
            "month": "2026-12|evil\nline",
            "today": "2026-12-26`day\r\nx",
            "days_elapsed": True,
            "days_in_month": 31,
            "days_left": True,
            "config_path": "/secret/local/budget-v1.json",
            "limits": {
                "monthly_usd": 100.0,
                "daily_usd": None,
                "warn_percent": True,
                "tool_monthly_usd": {},
            },
            "tool_monthly_usd": {},
            "tool_budgets": [
                {
                    "source": "bad|tool`name\\x\nline\u0085\u2029z",
                    "limit_usd": 40.0,
                    "spent_usd": 52.3,
                    "percent": float("nan"),
                    "warn": False,
                    "over": False,  # derived from spent >= limit
                },
            ],
            "spend": {
                "month_usd": 120.0,
                "today_usd": float("inf"),
                "month_percent": 120.0,
                "daily_percent": True,
                "daily_burn_usd": float("nan"),
            },
            "projected_month_usd": True,
            "projected_cap_day": "2026-12-26|cap\nx",
            "days_until_cap": 0,
            "forecast": {
                "remaining_days": 6,
                "safe_daily_allowance_usd": 0.0,
                "overage_usd": 20.0,
                "pace_trend": "accelerating",
                "trend_pct": 25.0,
                "weekday_weighted_projected_usd": 145.0,
            },
            "by_source": [
                {"source": "a|b`c\\d\ne", "spent_usd": 52.3, "share_pct": 43.6},
            ],
            "unpriced_tokens": True,
            "demo": False,
        }
        rendered = budget_cli.format_check_markdown(hostile, lang="en")
        rendered.encode("ascii")
        rendered.encode("cp1252")
        self.assertNotIn("/secret/local/budget-v1.json", rendered)
        self.assertIn("2026-12\\|evil line", rendered)
        self.assertIn("2026-12-26\\`day x", rendered)
        self.assertIn("bad\\|tool\\`name\\\\x line z", rendered)
        self.assertIn("| EXCEEDED |", rendered)
        self.assertIn("a\\|b\\`c\\\\d e $52.30 (43.6%)", rendered)
        self.assertIn("; Monthly cap reached", rendered)
        self.assertIn("- Over monthly budget by $20.00", rendered)
        self.assertNotIn("tokens this month have no official reference price", rendered)
        self._assert_table_rows_intact(rendered)
        # No raw control characters or Unicode line separators may survive.
        for bad_ch in ("\r", "\u0085", "\u2028", "\u2029", "\x00"):
            self.assertNotIn(bad_ch, rendered)

    def test_status_suggest_and_history_mutually_exclusive_en_zh(self):
        cases = [
            ["budget", "status", "--suggest", "--history"],
            ["budget", "status", "--history", "--suggest"],
            ["budget", "status", "--suggest", "--history", "6"],
            ["budget", "status", "--history=3", "--suggest"],
            ["budget", "status", "--demo", "--suggest", "--history", "--format", "csv"],
            ["budget", "status", "--demo", "--suggest", "--history", "6", "--format", "json"],
            ["budget", "status", "--demo", "--suggest", "--history", "6", "--format", "markdown"],
            ["budget", "status", "--demo", "--suggest", "--history", "6", "--format", "term"],
            ["budget", "--suggest", "--history", "--format", "csv"],
        ]
        with mock.patch("tokens_cli.readers.read_all", side_effect=AssertionError("must fail before reading logs")):
            for argv in cases:
                with self.subTest(argv=argv, lang="en"):
                    code, out, err = _run_cli(argv)
                    self.assertEqual(2, code, f"expected 2 for {argv}, got {code}")
                    self.assertEqual("", out)
                    lines = [ln for ln in err.splitlines() if ln.strip()]
                    self.assertEqual(1, len(lines), f"expected single-line stderr: {err!r}")
                    self.assertIn("--suggest", err)
                    self.assertIn("--history", err)
                with self.subTest(argv=argv, lang="zh"):
                    code, out, err = _run_cli([*argv, "--lang", "zh"])
                    self.assertEqual(2, code, f"expected 2 for {argv} (zh), got {code}")
                    self.assertEqual("", out)
                    lines = [ln for ln in err.splitlines() if ln.strip()]
                    self.assertEqual(1, len(lines), f"expected single-line stderr: {err!r}")
                    self.assertIn("参数错误：", err)
                    self.assertIn("--suggest", err)
                    self.assertIn("--history", err)

    def test_days_in_month_leap_and_common_years(self):
        import calendar

        for year in (1900, 2000, 2024, 2025, 2026, 2100, 2400):
            for month in range(1, 13):
                with self.subTest(year=year, month=month):
                    self.assertEqual(
                        calendar.monthrange(year, month)[1],
                        budget_cli._days_in_month(year, month),
                    )
        self.assertEqual(29, budget_cli._days_in_month(2000, 2))
        self.assertEqual(29, budget_cli._days_in_month(2024, 2))
        self.assertEqual(28, budget_cli._days_in_month(2100, 2))
        self.assertEqual(28, budget_cli._days_in_month(2026, 2))
        for bad_month in (-1, 0, 13):
            with self.assertRaises(ValueError):
                budget_cli._days_in_month(2026, bad_month)


class BudgetWeekdayForecastTests(_TempCacheMixin, unittest.TestCase):
    def test_weekday_weekend_exact_math_friday_and_monday(self):
        # December 2026: Dec 1 is Tuesday.
        # Build exact daily totals: $5.00 on weekdays (Mon-Fri), $1.00 on weekends (Sat-Sun).
        daily = {}
        for day_num in range(1, 32):
            cur = date(2026, 12, day_num)
            daily[cur.isoformat()] = Decimal("5.00") if cur.weekday() < 5 else Decimal("1.00")

        # Total Dec 2026 has 23 weekdays and 8 weekend days -> 23*5 + 8*1 = 123.00 exactly.
        for today in (date(2026, 12, 11), date(2026, 12, 14)):  # Friday, Monday
            with self.subTest(today=today.isoformat()):
                wf = budget_cli.compute_weekday_forecast(
                    daily,
                    today=today,
                    monthly_usd=150.0,
                    unpriced_tokens=0,
                )
                self.assertEqual("weekday_weekend", wf["method"])
                self.assertEqual(31, wf["days_in_month"])
                self.assertEqual(today.day, wf["elapsed_days"])
                self.assertEqual(31 - today.day, wf["remaining_days"])
                self.assertEqual(23, wf["elapsed_weekdays"] + wf["remaining_weekdays"])
                self.assertEqual(8, wf["elapsed_weekend_days"] + wf["remaining_weekend_days"])
                self.assertEqual(5.0, wf["weekday_avg_usd"])
                self.assertEqual(1.0, wf["weekend_avg_usd"])
                self.assertEqual(123.0, wf["projected_month_usd"])
                # Linear pace differs significantly from exact $123.00 weekday/weekend projection.
                self.assertGreater(abs(wf["linear_projected_month_usd"] - 123.0), 3.0)
                self.assertEqual(82.0, wf["projected_pct"])
                self.assertEqual(-27.0, wf["projected_delta_usd"])
                # Headroom covers remaining weekend spend at $1/d, leaving extra per weekday.
                rem_wd = wf["remaining_weekdays"]
                rem_we = wf["remaining_weekend_days"]
                expected_safe = round((150.0 - wf["month_spent_usd"] - rem_we * 1.0) / rem_wd, 6)
                self.assertEqual(expected_safe, wf["safe_remaining_weekday_usd"])
                self.assertTrue(wf["priced_only"])
                self.assertEqual(0, wf["unpriced_tokens"])

        # Friday Dec 11: 9 weekdays + 2 weekend days elapsed ($47), 14 weekdays + 6 weekends left.
        wf_fri = budget_cli.compute_weekday_forecast(daily, today=date(2026, 12, 11))
        self.assertEqual(9, wf_fri["elapsed_weekdays"])
        self.assertEqual(2, wf_fri["elapsed_weekend_days"])
        self.assertEqual(14, wf_fri["remaining_weekdays"])
        self.assertEqual(6, wf_fri["remaining_weekend_days"])
        self.assertEqual(47.0, wf_fri["month_spent_usd"])
        self.assertEqual(76.0, wf_fri["projected_remaining_usd"])
        self.assertIsNone(wf_fri["monthly_usd"])
        self.assertIsNone(wf_fri["projected_pct"])
        self.assertIsNone(wf_fri["projected_delta_usd"])
        self.assertIsNone(wf_fri["safe_remaining_weekday_usd"])

        # Monday Dec 14: 10 weekdays + 4 weekend days elapsed ($54), 13 weekdays + 4 weekends left.
        wf_mon = budget_cli.compute_weekday_forecast(daily, today=date(2026, 12, 14))
        self.assertEqual(10, wf_mon["elapsed_weekdays"])
        self.assertEqual(4, wf_mon["elapsed_weekend_days"])
        self.assertEqual(13, wf_mon["remaining_weekdays"])
        self.assertEqual(4, wf_mon["remaining_weekend_days"])
        self.assertEqual(54.0, wf_mon["month_spent_usd"])
        self.assertEqual(69.0, wf_mon["projected_remaining_usd"])

    def test_linear_fallback_early_month_and_month_end_boundary(self):
        # Dec 1, 2026 is Tuesday (weekday only).
        wf_wd_only = budget_cli.compute_weekday_forecast(
            {"2026-12-01": Decimal("10.00")},
            today=date(2026, 12, 1),
            monthly_usd=100.0,
        )
        self.assertEqual("linear_fallback", wf_wd_only["method"])
        self.assertEqual(1, wf_wd_only["elapsed_weekdays"])
        self.assertEqual(0, wf_wd_only["elapsed_weekend_days"])
        self.assertEqual(10.0, wf_wd_only["weekday_avg_usd"])
        self.assertIsNone(wf_wd_only["weekend_avg_usd"])
        self.assertEqual(310.0, wf_wd_only["projected_month_usd"])
        self.assertEqual(310.0, wf_wd_only["linear_projected_month_usd"])
        self.assertEqual(300.0, wf_wd_only["projected_remaining_usd"])
        self.assertEqual(310.0, wf_wd_only["projected_pct"])
        self.assertEqual(210.0, wf_wd_only["projected_delta_usd"])
        # Remaining budget $90 minus est. 8 weekend days * $10 = $10 across 22 remaining weekdays.
        self.assertEqual(round(10.0 / 22.0, 6), wf_wd_only["safe_remaining_weekday_usd"])

        # Nov 1, 2026 is Sunday (weekend only).
        wf_we_only = budget_cli.compute_weekday_forecast(
            {"2026-11-01": Decimal("2.00")},
            today=date(2026, 11, 1),
        )
        self.assertEqual("linear_fallback", wf_we_only["method"])
        self.assertEqual(0, wf_we_only["elapsed_weekdays"])
        self.assertEqual(1, wf_we_only["elapsed_weekend_days"])
        self.assertIsNone(wf_we_only["weekday_avg_usd"])
        self.assertEqual(2.0, wf_we_only["weekend_avg_usd"])
        self.assertEqual(60.0, wf_we_only["projected_month_usd"])
        self.assertEqual(60.0, wf_we_only["linear_projected_month_usd"])

        # Month-end last day (2026-12-31): remaining == 0, safe_remaining_weekday_usd == None.
        full_month = {
            date(2026, 12, d).isoformat(): Decimal("3.00")
            for d in range(1, 32)
        }
        wf_end = budget_cli.compute_weekday_forecast(
            full_month,
            today=date(2026, 12, 31),
            monthly_usd=93.0,
        )
        self.assertEqual("weekday_weekend", wf_end["method"])
        self.assertEqual(0, wf_end["remaining_weekdays"])
        self.assertEqual(0, wf_end["remaining_weekend_days"])
        self.assertEqual(0.0, wf_end["projected_remaining_usd"])
        self.assertEqual(93.0, wf_end["projected_month_usd"])
        self.assertEqual(100.0, wf_end["projected_pct"])
        self.assertEqual(0.0, wf_end["projected_delta_usd"])
        self.assertEqual(1.0, math.copysign(1.0, wf_end["projected_delta_usd"]))
        self.assertIsNone(wf_end["safe_remaining_weekday_usd"])

    def test_budget_overspend_and_safe_weekday_clamping(self):
        daily = {}
        for d in range(1, 12):
            cur = date(2026, 12, d)
            daily[cur.isoformat()] = Decimal("10.00") if cur.weekday() < 5 else Decimal("4.00")
        # Dec 1..11: 9 weekdays ($90) + 2 weekend days ($8) = $98 spent.
        # Projected: $98 + 14*10 + 6*4 = $262.

        # Case 1: monthly budget $110 -> remaining budget $12 < est. remaining weekend $24 -> safe weekday 0.0.
        wf_tight = budget_cli.compute_weekday_forecast(daily, today=date(2026, 12, 11), monthly_usd=110.0)
        self.assertGreater(wf_tight["projected_delta_usd"], 0.0)
        self.assertEqual(152.0, wf_tight["projected_delta_usd"])
        self.assertEqual(0.0, wf_tight["safe_remaining_weekday_usd"])

        # Case 2: already over budget ($50) -> safe weekday 0.0.
        wf_over = budget_cli.compute_weekday_forecast(daily, today=date(2026, 12, 11), monthly_usd=50.0)
        self.assertEqual(0.0, wf_over["safe_remaining_weekday_usd"])
        self.assertEqual(212.0, wf_over["projected_delta_usd"])

        # Case 3: budget $130 -> remaining $32 - est weekend $24 = $8 across 14 weekdays.
        wf_room = budget_cli.compute_weekday_forecast(daily, today=date(2026, 12, 11), monthly_usd=130.0)
        self.assertEqual(round(8.0 / 14.0, 6), wf_room["safe_remaining_weekday_usd"])

    def test_demo_formats_bilingual_cp1252_and_zero_path_leak(self):
        fake_now = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)
        with (
            mock.patch.object(budget_cli, "datetime") as mock_dt,
            mock.patch("tokens_cli.readers.read_all", side_effect=AssertionError("must not read logs")),
        ):
            mock_dt.now.return_value = fake_now
            code, out_json, err = _run_cli(["budget", "status", "--forecast", "--demo", "--json"])
            self.assertEqual(0, code, err)
            code, out_implicit, err = _run_cli(["budget", "--forecast", "--demo", "--json"])
            self.assertEqual(0, code, err)
            code, out_term_en, err = _run_cli(["budget", "status", "--forecast", "--demo", "--lang", "en"])
            self.assertEqual(0, code, err)
            code, out_term_zh, err = _run_cli(["budget", "status", "--forecast", "--demo", "--lang", "zh"])
            self.assertEqual(0, code, err)
            code, out_md_en, err = _run_cli(["budget", "status", "--forecast", "--demo", "--format", "markdown", "--lang", "en"])
            self.assertEqual(0, code, err)
            code, out_md_zh, err = _run_cli(["budget", "status", "--forecast", "--demo", "--format", "md", "--lang", "zh"])
            self.assertEqual(0, code, err)
            code, out_csv, err = _run_cli(["budget", "status", "--forecast", "--demo", "--format", "csv"])
            self.assertEqual(0, code, err)
            code, plain_json, err = _run_cli(["budget", "status", "--demo", "--json"])
            self.assertEqual(0, code, err)

        self.assertEqual(out_json, out_implicit)
        self.assertNotIn("weekday_forecast", json.loads(plain_json))

        data = json.loads(out_json)
        self.assertNotIn("config_path", data)
        # Re-dump strictly with allow_nan=False.
        json.dumps(data, allow_nan=False)
        wf = data["weekday_forecast"]
        self.assertEqual("weekday_weekend", wf["method"])
        self.assertGreater(wf["weekday_avg_usd"], wf["weekend_avg_usd"])
        self.assertEqual(budget_cli._DEMO_MONTH_UNPRICED_TOKENS, wf["unpriced_tokens"])
        self.assertTrue(wf["priced_only"])
        self.assertNotIn(self.cache_dir, out_json)

        # EN forecast output and markdown must be cp1252-encodable and contain honest unpriced notice.
        "\n".join(budget_cli._format_weekday_forecast_lines(wf, lang="en")).encode("cp1252")
        out_md_en.encode("cp1252")
        self.assertIn("Month-end forecast (weekday/weekend model):", out_term_en)
        self.assertIn("priced usage only", out_term_en)
        self.assertIn("#### Month-end forecast (weekday/weekend model)", out_md_en)
        self.assertIn("priced usage only", out_md_en)
        self.assertIn("| Bucket | Elapsed | Remaining | Spent | Avg/day |", out_md_en)

        # ZH outputs.
        self.assertIn("月末花费预测（工作日/周末差异化模型）：", out_term_zh)
        self.assertIn("预测仅覆盖已计价用量", out_term_zh)
        self.assertIn("#### 月末花费预测（工作日/周末差异化模型）", out_md_zh)
        self.assertIn("| 分桶 | 已过天数 | 剩余天数 | 已花费 | 日均 |", out_md_zh)
        self.assertIn("预测仅覆盖已计价用量", out_md_zh)

        # No cache path leakage in any format.
        for rendered in (out_term_en, out_term_zh, out_md_en, out_md_zh, out_csv):
            self.assertNotIn(self.cache_dir, rendered)
            self.assertNotIn("budget-v1.json", rendered)

        # CSV format checks: CRLF, no BOM, expected rows.
        self.assertFalse(out_csv.startswith("\ufeff"))
        self.assertIn("\r\n", out_csv)
        csv_lines = [ln for ln in out_csv.split("\r\n") if ln]
        self.assertEqual("metric,value,method,month,as_of,priced_only", csv_lines[0])
        self.assertTrue(any(ln.startswith("projected_month_usd,") for ln in csv_lines[1:]))
        self.assertTrue(any(ln.startswith(f"unpriced_tokens,{budget_cli._DEMO_MONTH_UNPRICED_TOKENS},") for ln in csv_lines[1:]))

        # ascii stream separator fallback.
        class _AsciiStream(io.StringIO):
            encoding = "ascii"

        ascii_out = _AsciiStream()
        rendered_ascii = "\n".join(budget_cli._format_weekday_forecast_lines(wf, lang="en", stream=ascii_out))
        rendered_ascii.encode("ascii")
        self.assertIn(" | linear ", rendered_ascii)

    def test_forecast_reads_logs_readonly_with_unpriced_and_unconfigured(self):
        # Pick a built-in priced model so USD totals are deterministic and exact.
        rates_table = outcomes._reference_rates()
        model = None
        input_rate = None
        for candidate, rates in sorted(rates_table.items()):
            if rates and rates[0] > 0:
                model = candidate
                input_rate = rates[0]
                break
        self.assertIsNotNone(model, "no built-in priced model found")

        # Record priced weekday + weekend spend plus an unpriced record.
        fake_now = datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc)
        records = [
            _make_record("2026-12-01", model, 1_000_000),  # Tuesday (1 weekday unit)
            _make_record("2026-12-05", model, 1_000_000),  # Saturday (1 weekend unit)
            _make_record("2026-12-08", "unknown-unpriced-model", 50_000),
        ]
        # Verify unconfigured status --forecast still reads logs with use_cache=False.
        with (
            mock.patch.object(budget_cli, "datetime") as mock_dt,
            mock.patch("tokens_cli.sources.resolve", return_value=(["codex"], ["codex"], [], True)),
            mock.patch("tokens_cli.readers.read_all", return_value=records) as mock_read,
        ):
            mock_dt.now.return_value = fake_now
            code, out_term, err = _run_cli(["budget", "status", "--forecast", "--lang", "en"])
            self.assertEqual(0, code, err)
            mock_read.assert_called_once()
            self.assertFalse(mock_read.call_args.kwargs.get("use_cache"))
            self.assertIn("No budget configured yet.", out_term)
            self.assertIn("Month-end forecast (weekday/weekend model):", out_term)
            self.assertIn("50,000 unpriced tokens excluded", out_term)

            code, out_json, err = _run_cli(["budget", "status", "--forecast", "--json"])
            self.assertEqual(0, code, err)
            wf = json.loads(out_json)["weekday_forecast"]
            self.assertEqual("weekday_weekend", wf["method"])
            self.assertEqual(50_000, wf["unpriced_tokens"])
            self.assertEqual(round(float(input_rate), 6), wf["weekday_spent_usd"])
            self.assertEqual(round(float(input_rate), 6), wf["weekend_spent_usd"])
            self.assertIsNone(wf["monthly_usd"])
            self.assertIsNone(wf["safe_remaining_weekday_usd"])

    def test_forecast_csv_formula_injection_guard(self):
        hostile = {
            "configured": True,
            "weekday_forecast": {
                "method": "=CMD|'/C calc'!A0",
                "month": "+2026-12",
                "as_of": "@2026-12-11",
                "elapsed_weekdays": 9,
                "elapsed_weekend_days": 2,
                "remaining_weekdays": 14,
                "remaining_weekend_days": 6,
                "weekday_spent_usd": 45.0,
                "weekend_spent_usd": 2.0,
                "weekday_avg_usd": 5.0,
                "weekend_avg_usd": 1.0,
                "month_spent_usd": 47.0,
                "projected_remaining_usd": 76.0,
                "projected_month_usd": 123.0,
                "linear_projected_month_usd": float("nan"),
                "monthly_usd": 150.0,
                "projected_pct": 82.0,
                "projected_delta_usd": -27.0,
                "safe_remaining_weekday_usd": 6.928571,
                "unpriced_tokens": 0,
                "priced_only": True,
            },
        }
        rendered = budget_cli.format_status_csv(hostile)
        self.assertIn("'=CMD|'/C calc'!A0", rendered)
        self.assertIn("'+2026-12", rendered)
        self.assertIn("'@2026-12-11", rendered)
        self.assertNotIn("nan", rendered.lower())

    def test_forecast_invalid_flags_and_conflicts_exit_2_en_zh(self):
        conflict_cases = [
            (["budget", "status", "--forecast", "--forecast"], "--forecast"),
            (["budget", "status", "--forecast", "--suggest"], "--suggest"),
            (["budget", "status", "--suggest", "--forecast"], "--suggest"),
            (["budget", "status", "--forecast", "--history"], "--history"),
            (["budget", "status", "--history", "6", "--forecast"], "--history"),
            (["budget", "status", "--forecast", "--json", "--format", "csv"], "--format"),
            (["budget", "set", "--monthly", "100", "--forecast"], "--forecast"),
            (["budget", "clear", "--forecast"], "--forecast"),
        ]
        with mock.patch("tokens_cli.readers.read_all", side_effect=AssertionError("must fail before reading logs")):
            for argv, needle in conflict_cases:
                with self.subTest(argv=argv, lang="en"):
                    code, out, err = _run_cli(argv)
                    self.assertEqual(2, code, f"expected 2 for {argv}, got {code}")
                    self.assertEqual("", out)
                    lines = [ln for ln in err.splitlines() if ln.strip()]
                    self.assertEqual(1, len(lines), f"expected single-line stderr: {err!r}")
                    self.assertIn(needle, err)
                with self.subTest(argv=argv, lang="zh"):
                    code, out, err = _run_cli([*argv, "--lang", "zh"])
                    self.assertEqual(2, code, f"expected 2 for {argv} (zh), got {code}")
                    self.assertEqual("", out)
                    lines = [ln for ln in err.splitlines() if ln.strip()]
                    self.assertEqual(1, len(lines), f"expected single-line stderr: {err!r}")
                    self.assertIn("参数错误：", err)
                    self.assertIn(needle, err)


class BudgetCheckForecastTests(_TempCacheMixin, unittest.TestCase):
    def _base_status(self, **overrides):
        base = {
            "schema": 1,
            "configured": True,
            "timezone": "UTC",
            "month": "2026-12",
            "today": "2026-12-15",
            "days_elapsed": 15,
            "days_in_month": 31,
            "days_left": 16,
            "monthly_usd": 100.0,
            "month_spent_usd": 85.0,
            "month_percent": 85.0,
            "daily_usd": 10.0,
            "today_spent_usd": 5.0,
            "daily_percent": 50.0,
            "tool_monthly_usd": {},
            "tool_budgets": [],
            "warn_percent": 80,
            "warn": True,
            "daily_burn_usd": 5.666667,
            "projected_month_usd": 175.666667,
            "projected_cap_day": "2026-12-18",
            "days_until_cap": 3,
            "forecast": None,
            "by_source": [
                {"source": "claude", "spent_usd": 60.0, "share_pct": 70.6, "priced_tokens": 100, "unpriced_tokens": 0},
                {"source": "codex", "spent_usd": 25.0, "share_pct": 29.4, "priced_tokens": 50, "unpriced_tokens": 0},
            ],
            "unpriced_tokens": 0,
            "today_unpriced_tokens": 0,
            "priced_tokens": 150,
            "today_priced_tokens": 10,
            "updated_at": None,
            "weekday_forecast": {
                "method": "weekday_weekend",
                "month": "2026-12",
                "as_of": "2026-12-15",
                "days_in_month": 31,
                "elapsed_days": 15,
                "remaining_days": 16,
                "elapsed_weekdays": 11,
                "elapsed_weekend_days": 4,
                "remaining_weekdays": 12,
                "remaining_weekend_days": 4,
                "weekday_spent_usd": 77.0,
                "weekend_spent_usd": 8.0,
                "weekday_avg_usd": 7.0,
                "weekend_avg_usd": 2.0,
                "month_spent_usd": 85.0,
                "projected_remaining_usd": 45.0,
                "projected_month_usd": 130.0,
                "linear_projected_month_usd": 175.666667,
                "monthly_usd": 100.0,
                "projected_pct": 130.0,
                "projected_delta_usd": 30.0,
                "safe_remaining_weekday_usd": 0.583333,
                "unpriced_tokens": 0,
                "priced_only": True,
            },
        }
        base.update(overrides)
        return base

    def test_backward_compat_without_forecast_flag(self):
        status = self._base_status()
        res = budget_cli.compute_check(status, fail_on="over")
        self.assertNotIn("forecast_gate", res)
        self.assertNotIn("weekday_forecast", res)
        self.assertEqual("warn", res["status"])
        self.assertEqual(budget_cli.EXIT_OK, res["exit_code"])
        self.assertEqual(["monthly_warn"], res["reasons"])
        self.assertNotIn("Forecast gate", budget_cli.format_check_term(res, lang="en"))
        self.assertNotIn("Forecast gate", budget_cli.format_check_github_summary(res, lang="en"))
        self.assertNotIn("Forecast gate", budget_cli.format_check_markdown(res, lang="en"))

        fake_now = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)
        with (
            mock.patch.object(budget_cli, "datetime") as mock_dt,
            mock.patch("tokens_cli.readers.read_all", side_effect=AssertionError("must not read logs")),
        ):
            mock_dt.now.return_value = fake_now
            code, out, err = _run_cli(["budget", "check", "--demo", "--json"])
        self.assertEqual(0, code, err)
        data = json.loads(out)
        self.assertNotIn("forecast_gate", data)
        self.assertNotIn("weekday_forecast", data)

    def test_compute_check_forecast_over_escalates_warn_and_no_mutation(self):
        status = self._base_status()
        snapshot = json.loads(json.dumps(status))
        res = budget_cli.compute_check(status, fail_on="over", forecast_gate=True)
        self.assertEqual(snapshot, status)
        self.assertTrue(res["forecast_gate"])
        self.assertEqual(status["weekday_forecast"], res["weekday_forecast"])
        self.assertIsNot(status["weekday_forecast"], res["weekday_forecast"])
        self.assertEqual("over", res["status"])
        self.assertEqual(budget_cli.EXIT_OVER, res["exit_code"])
        self.assertEqual(["monthly_warn", "forecast_over"], res["reasons"])
        json.dumps(res, allow_nan=False)

    def test_compute_check_forecast_warn_and_exact_boundaries(self):
        # Projected 85.0% with warn_percent=80 -> forecast_warn.
        wf_warn = dict(self._base_status()["weekday_forecast"], projected_month_usd=85.0, projected_pct=85.0, projected_delta_usd=-15.0)
        status = self._base_status(month_spent_usd=50.0, month_percent=50.0, warn=False, weekday_forecast=wf_warn)
        res_over_policy = budget_cli.compute_check(status, fail_on="over", forecast_gate=True)
        self.assertEqual("warn", res_over_policy["status"])
        self.assertEqual(budget_cli.EXIT_OK, res_over_policy["exit_code"])
        self.assertEqual(["forecast_warn"], res_over_policy["reasons"])
        res_warn_policy = budget_cli.compute_check(status, fail_on="warn", forecast_gate=True)
        self.assertEqual("warn", res_warn_policy["status"])
        self.assertEqual(budget_cli.EXIT_WARN, res_warn_policy["exit_code"])
        self.assertEqual(["forecast_warn"], res_warn_policy["reasons"])

        # Exact inclusive boundary: projected == monthly -> forecast_over.
        wf_eq_cap = dict(wf_warn, projected_month_usd=100.0, projected_pct=100.0, projected_delta_usd=0.0)
        res_eq_cap = budget_cli.compute_check(
            self._base_status(month_spent_usd=50.0, month_percent=50.0, weekday_forecast=wf_eq_cap),
            fail_on="over",
            forecast_gate=True,
        )
        self.assertEqual("over", res_eq_cap["status"])
        self.assertEqual(budget_cli.EXIT_OVER, res_eq_cap["exit_code"])
        self.assertEqual(["forecast_over"], res_eq_cap["reasons"])

        # Exact inclusive boundary: projected_pct == warn_percent (with projected_pct=None fallback).
        wf_eq_warn = dict(wf_warn, projected_month_usd=80.0, projected_pct=None, projected_delta_usd=-20.0)
        res_eq_warn = budget_cli.compute_check(
            self._base_status(month_spent_usd=50.0, month_percent=50.0, weekday_forecast=wf_eq_warn),
            fail_on="warn",
            forecast_gate=True,
        )
        self.assertEqual("warn", res_eq_warn["status"])
        self.assertEqual(budget_cli.EXIT_WARN, res_eq_warn["exit_code"])
        self.assertEqual(["forecast_warn"], res_eq_warn["reasons"])

        # Below warn_percent -> ok.
        wf_ok = dict(wf_warn, projected_month_usd=79.99, projected_pct=79.99, projected_delta_usd=-20.01)
        res_ok = budget_cli.compute_check(
            self._base_status(month_spent_usd=50.0, month_percent=50.0, weekday_forecast=wf_ok),
            fail_on="warn",
            forecast_gate=True,
        )
        self.assertEqual("ok", res_ok["status"])
        self.assertEqual(budget_cli.EXIT_OK, res_ok["exit_code"])
        self.assertEqual([], res_ok["reasons"])

    def test_compute_check_forecast_no_noise_on_monthly_over_daily_only_unconfigured(self):
        # monthly_over already fired -> no redundant forecast_over / forecast_warn.
        already_over = self._base_status(month_spent_usd=105.0, month_percent=105.0)
        res_over = budget_cli.compute_check(already_over, fail_on="over", forecast_gate=True)
        self.assertEqual(["monthly_over"], res_over["reasons"])
        self.assertTrue(res_over["forecast_gate"])
        self.assertIsInstance(res_over["weekday_forecast"], dict)

        # daily_usd-only (monthly_usd is None) -> no forecast trigger.
        daily_only = self._base_status(monthly_usd=None, month_percent=None, warn=False)
        res_daily = budget_cli.compute_check(daily_only, fail_on="warn", forecast_gate=True)
        self.assertEqual("ok", res_daily["status"])
        self.assertEqual([], res_daily["reasons"])
        self.assertTrue(res_daily["forecast_gate"])
        self.assertIsInstance(res_daily["weekday_forecast"], dict)

        # unconfigured with/without allow_unconfigured.
        unconf = self._base_status(configured=False, monthly_usd=None, daily_usd=None, month_percent=None, daily_percent=None)
        res_u_fail = budget_cli.compute_check(unconf, allow_unconfigured=False, forecast_gate=True)
        self.assertEqual("unconfigured", res_u_fail["status"])
        self.assertEqual(budget_cli.EXIT_USAGE, res_u_fail["exit_code"])
        self.assertTrue(res_u_fail["forecast_gate"])
        self.assertIsInstance(res_u_fail["weekday_forecast"], dict)
        res_u_ok = budget_cli.compute_check(unconf, allow_unconfigured=True, forecast_gate=True)
        self.assertEqual("unconfigured", res_u_ok["status"])
        self.assertEqual(budget_cli.EXIT_OK, res_u_ok["exit_code"])
        self.assertTrue(res_u_ok["forecast_gate"])

    def test_compute_check_forecast_malformed_inputs_safe(self):
        bad_forecasts = [
            None,
            "not-a-dict",
            {},
            {"projected_month_usd": None},
            {"projected_month_usd": True},
            {"projected_month_usd": False},
            {"projected_month_usd": float("nan")},
            {"projected_month_usd": float("inf")},
            {"projected_month_usd": float("-inf")},
            {"projected_month_usd": -10.0},
            {"projected_month_usd": "130.0"},
        ]
        for bad_wf in bad_forecasts:
            with self.subTest(bad_wf=bad_wf):
                status = self._base_status(
                    month_spent_usd=50.0,
                    month_percent=50.0,
                    warn=False,
                    weekday_forecast=bad_wf,
                )
                res = budget_cli.compute_check(status, fail_on="warn", forecast_gate=True)
                self.assertEqual("ok", res["status"])
                self.assertEqual(budget_cli.EXIT_OK, res["exit_code"])
                self.assertEqual([], res["reasons"])
                self.assertTrue(res["forecast_gate"])
                dumped = json.dumps(res, allow_nan=False)
                self.assertNotIn("-0.0", dumped)
                # Renderers must not crash or fabricate $0.00 forecast gate line.
                self.assertNotIn("Forecast gate", budget_cli.format_check_term(res, lang="en"))
                self.assertNotIn("Forecast gate", budget_cli.format_check_github_summary(res, lang="en"))
                self.assertNotIn("Forecast gate", budget_cli.format_check_markdown(res, lang="en"))

        # Negative zero must be normalized to +0.0.
        wf_neg_zero = dict(self._base_status()["weekday_forecast"], projected_month_usd=-0.0, projected_pct=-0.0)
        res_nz = budget_cli.compute_check(
            self._base_status(month_spent_usd=0.0, month_percent=0.0, warn=False, weekday_forecast=wf_neg_zero),
            fail_on="warn",
            forecast_gate=True,
        )
        self.assertEqual(1.0, math.copysign(1.0, res_nz["weekday_forecast"]["projected_month_usd"]))
        self.assertNotIn("-0.0", json.dumps(res_nz, allow_nan=False))

    def test_cli_demo_all_formats_bilingual_and_cp1252(self):
        fake_now = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)
        with (
            mock.patch.object(budget_cli, "datetime") as mock_dt,
            mock.patch("tokens_cli.readers.read_all", side_effect=AssertionError("must not read logs")),
        ):
            mock_dt.now.return_value = fake_now
            code_j, out_j, err_j = _run_cli(["budget", "check", "--forecast", "--demo", "--json"])
            code_t_en, out_t_en, err_t_en = _run_cli(["budget", "check", "--forecast", "--demo", "--lang", "en"])
            code_t_zh, out_t_zh, err_t_zh = _run_cli(["budget", "check", "--forecast", "--demo", "--lang", "zh"])
            code_g_en, out_g_en, err_g_en = _run_cli(["budget", "check", "--forecast", "--demo", "--format", "github-summary", "--lang", "en"])
            code_g_zh, out_g_zh, err_g_zh = _run_cli(["budget", "check", "--forecast", "--demo", "--format", "github-summary", "--lang", "zh"])
            code_m_en, out_m_en, err_m_en = _run_cli(["budget", "check", "--forecast", "--demo", "--format", "markdown", "--lang", "en"])
            code_m_zh, out_m_zh, err_m_zh = _run_cli(["budget", "check", "--forecast", "--demo", "--format", "md", "--lang", "zh"])

        for c, e in (
            (code_j, err_j),
            (code_t_en, err_t_en),
            (code_t_zh, err_t_zh),
            (code_g_en, err_g_en),
            (code_g_zh, err_g_zh),
            (code_m_en, err_m_en),
            (code_m_zh, err_m_zh),
        ):
            self.assertEqual(budget_cli.EXIT_OVER, c, e)
            self.assertEqual("", e)

        data = json.loads(out_j)
        json.dumps(data, allow_nan=False)
        self.assertTrue(data["forecast_gate"])
        self.assertEqual("over", data["status"])
        self.assertIn("forecast_over", data["reasons"])
        self.assertEqual("weekday_weekend", data["weekday_forecast"]["method"])

        # EN outputs must be strictly cp1252-encodable.
        out_t_en.encode("cp1252")
        out_g_en.encode("cp1252")
        out_m_en.encode("cp1252")
        self.assertIn("Forecast gate (weekday/weekend):", out_t_en)
        self.assertIn("Projected month-end spend reached or exceeded monthly limit", out_t_en)
        self.assertIn("- Forecast gate (weekday/weekend):", out_g_en)
        self.assertIn("`forecast_over`", out_g_en)
        self.assertIn("- Forecast gate (weekday/weekend):", out_m_en)
        self.assertIn("`forecast_over`", out_m_en)

        # ZH outputs.
        self.assertIn("预测门禁（工作日/周末）：", out_t_zh)
        self.assertIn("预计月末花费将达到或超过月度上限", out_t_zh)
        self.assertIn("- 预测门禁（工作日/周末）：", out_g_zh)
        self.assertIn("- 预测门禁（工作日/周末）：", out_m_zh)

        # Constant Markdown table column counts and no cache path leak.
        for rendered in (out_j, out_t_en, out_t_zh, out_g_en, out_g_zh, out_m_en, out_m_zh):
            self.assertNotIn(self.cache_dir, rendered)
            self.assertNotIn("budget-v1.json", rendered)
        for md in (out_g_en, out_g_zh, out_m_en, out_m_zh):
            table_rows = [ln for ln in md.splitlines() if ln.startswith("|")]
            self.assertTrue(table_rows)
            col_counts = {ln.count("|") for ln in table_rows}
            self.assertEqual(1, len(col_counts), f"inconsistent table columns: {table_rows}")

        # ASCII stream fallback separator.
        class _AsciiStream(io.StringIO):
            encoding = "ascii"

        term_ascii = budget_cli.format_check_term(data, lang="en", stream=_AsciiStream())
        term_ascii.encode("ascii")
        self.assertIn(" | weekday ", term_ascii)

    def test_cli_live_readonly_hermetic_and_no_config_write(self):
        rates_table = outcomes._reference_rates()
        model = next(m for m, r in sorted(rates_table.items()) if r and r[0] > 0)
        rate = float(rates_table[model][0])

        # Dec 1..15, 2026: 11 weekdays, 4 weekend days; 12 weekdays + 4 weekend days left.
        # Heavy weekday spend puts month-to-date under cap (e.g. 85%) while weekday projection >= 100%.
        monthly_limit = round(rate * 100.0 / 0.85, 6)
        # Put 80 units on weekday Dec 1 + 20 units on weekend Dec 5 -> 100 units total = 85% of monthly_limit.
        # Weekday avg = 80/11, weekend avg = 20/4 = 5.
        # Projected = 100 + 12*(80/11) + 4*5 = 207.27 > 117.65 -> forecast_over!
        records = [
            _make_record("2026-12-01", model, 80_000_000),  # Tuesday
            _make_record("2026-12-05", model, 20_000_000),  # Saturday
        ]
        fake_now = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)
        cfg_path = Path(self.cache_dir) / budget_cli.CACHE_NAME
        with (
            mock.patch.object(budget_cli, "datetime") as mock_dt,
            mock.patch("tokens_cli.sources.resolve", return_value=(["claude"], ["claude"], [], True)),
            mock.patch("tokens_cli.readers.read_all", return_value=records) as mock_read,
        ):
            mock_dt.now.return_value = fake_now
            code, out, err = _run_cli([
                "budget", "check", "--forecast",
                "--monthly", str(monthly_limit),
                "--json",
            ])
        self.assertEqual(budget_cli.EXIT_OVER, code, err)
        self.assertEqual("", err)
        mock_read.assert_called_once()
        self.assertFalse(mock_read.call_args.kwargs.get("use_cache"))
        self.assertFalse(cfg_path.exists())
        data = json.loads(out)
        self.assertTrue(data["forecast_gate"])
        self.assertEqual("over", data["status"])
        self.assertIn("monthly_warn", data["reasons"])
        self.assertIn("forecast_over", data["reasons"])
        self.assertEqual("weekday_weekend", data["weekday_forecast"]["method"])

    def test_budget_cli_top_level_imports_stay_lightweight(self):
        env = os.environ.copy()
        env["PYTHONPATH"] = str(SRC)
        proc = subprocess.run(
            [
                sys.executable,
                "-c",
                "import sys\n"
                "import tokens_cli.budget_cli\n"
                "for mod in ('calendar', 'shutil', 'tempfile', 'subprocess', 'urllib'):\n"
                "    assert mod not in sys.modules, mod\n",
            ],
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )
        self.assertEqual(0, proc.returncode, proc.stderr)


class BudgetSetDryRunTests(_TempCacheMixin, unittest.TestCase):
    def test_without_dry_run_remains_backward_compatible(self):
        code, out, err = _run_cli(["budget", "set", "--monthly", "100", "--daily", "12.5", "--json"])
        self.assertEqual(0, code, err)
        self.assertEqual("", err)
        saved = json.loads(out)
        self.assertEqual(
            {"schema", "monthly_usd", "daily_usd", "warn_percent", "updated_at", "path"},
            set(saved.keys()),
        )
        self.assertEqual(1, saved["schema"])
        self.assertEqual(100.0, saved["monthly_usd"])
        self.assertEqual(12.5, saved["daily_usd"])
        self.assertEqual(80, saved["warn_percent"])
        self.assertTrue(saved["updated_at"].endswith("Z"))
        cfg_path = Path(self.cache_dir) / budget_cli.CACHE_NAME
        self.assertTrue(cfg_path.is_file())
        self.assertEqual(saved["path"], str(cfg_path))

    def test_dry_run_never_creates_missing_parent_dir_or_file(self):
        missing_parent = Path(self.cache_dir) / "nested" / "does-not-exist"
        missing_cfg = missing_parent / budget_cli.CACHE_NAME
        self.assertFalse(missing_parent.exists())
        self.assertFalse(missing_cfg.exists())

        with mock.patch.object(config, "CACHE_DIR", str(missing_parent)), \
             mock.patch.object(budget_cli, "save_budget", side_effect=AssertionError("must not save")):
            code_term, out_term, err_term = _run_cli([
                "budget", "set",
                "--monthly", "200",
                "--daily", "15",
                "--tool", "claude=80",
                "--dry-run",
            ])
            code_json, out_json, err_json = _run_cli([
                "budget", "set",
                "--monthly", "200",
                "--daily", "15",
                "--tool", "claude=80",
                "--dry-run",
                "--json",
            ])

        self.assertEqual(0, code_term, err_term)
        self.assertEqual("", err_term)
        self.assertEqual(0, code_json, err_json)
        self.assertEqual("", err_json)
        self.assertFalse(missing_cfg.exists())
        self.assertFalse(missing_parent.exists())
        self.assertFalse((Path(self.cache_dir) / "nested").exists())

        # Strict JSON safety, keys, and zero host path leakage.
        data = json.loads(out_json)
        reencoded = json.dumps(data, allow_nan=False)
        self.assertNotIn("-0.0", reencoded)
        self.assertNotIn("-0.0", out_json)
        self.assertEqual(
            {
                "schema", "action", "dry_run", "saved", "changed",
                "before", "after", "changes",
                "monthly_usd", "daily_usd", "warn_percent", "tool_monthly_usd",
            },
            set(data.keys()),
        )
        self.assertEqual(budget_cli.BUDGET_SCHEMA, data["schema"])
        self.assertEqual("set", data["action"])
        self.assertTrue(data["dry_run"])
        self.assertFalse(data["saved"])
        self.assertTrue(data["changed"])
        self.assertEqual(200.0, data["monthly_usd"])
        self.assertEqual(15.0, data["daily_usd"])
        self.assertEqual(80, data["warn_percent"])
        self.assertEqual({"claude": 80.0}, data["tool_monthly_usd"])
        self.assertEqual(
            [
                {"field": "monthly_usd", "before": None, "after": 200.0},
                {"field": "daily_usd", "before": None, "after": 15.0},
                {"field": "tool_monthly_usd.claude", "before": None, "after": 80.0},
            ],
            data["changes"],
        )
        for rendered in (out_term, out_json):
            self.assertNotIn(str(missing_parent), rendered)
            self.assertNotIn(self.cache_dir, rendered)
            self.assertNotIn(budget_cli.CACHE_NAME, rendered)
        out_term.encode("cp1252")
        self.assertNotIn("\u2192", out_term)
        self.assertNotIn("\u2013", out_term)
        self.assertIn("[DRY-RUN]", out_term)
        self.assertIn("No changes written", out_term)
        self.assertIn("monthly_usd: unset -> $200.00", out_term)
        self.assertIn("daily_usd: unset -> $15.00", out_term)
        self.assertIn("tool claude: unset -> $80.00", out_term)

    def test_dry_run_existing_config_content_and_mtime_unchanged(self):
        cfg, cfg_path = budget_cli.update_budget(
            monthly_usd=100.0,
            daily_usd=10.0,
            warn_percent=80,
            tool_monthly_usd={"codex": 50.0, "gemini": 30.0},
            cache_dir=self.cache_dir,
            now=datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc),
        )
        self.assertEqual(100.0, cfg["monthly_usd"])
        raw_before = Path(cfg_path).read_bytes()
        stat_before = Path(cfg_path).stat()

        with mock.patch.object(budget_cli, "save_budget", side_effect=AssertionError("must not save")):
            # Update monthly, warn-pct, add claude, clear codex.
            code, out, err = _run_cli([
                "budget", "set",
                "--monthly", "200",
                "--warn-pct", "90",
                "--tool", "claude=80",
                "--tool", "gemini=45",
                "--clear-tool", "codex",
                "--dry-run",
                "--json",
            ])
            self.assertEqual(0, code, err)
            self.assertEqual("", err)
            data = json.loads(out)
            self.assertTrue(data["changed"])
            self.assertFalse(data["saved"])
            self.assertTrue(data["dry_run"])
            self.assertEqual(
                [
                    {"field": "monthly_usd", "before": 100.0, "after": 200.0},
                    {"field": "warn_percent", "before": 80, "after": 90},
                    {"field": "tool_monthly_usd.claude", "before": None, "after": 80.0},
                    {"field": "tool_monthly_usd.codex", "before": 50.0, "after": None},
                    {"field": "tool_monthly_usd.gemini", "before": 30.0, "after": 45.0},
                ],
                data["changes"],
            )
            self.assertEqual(["claude", "gemini"], list(data["after"]["tool_monthly_usd"].keys()))
            self.assertEqual(["claude", "gemini"], list(data["tool_monthly_usd"].keys()))
            self.assertNotIn(self.cache_dir, out)
            self.assertNotIn(budget_cli.CACHE_NAME, out)

            # Term output EN + ZH.
            code_en, term_en, err_en = _run_cli([
                "budget", "set",
                "--monthly", "200",
                "--tool", "claude=80",
                "--clear-tool", "codex",
                "--dry-run",
                "--lang", "en",
            ])
            code_zh, term_zh, err_zh = _run_cli([
                "budget", "set",
                "--monthly", "200",
                "--tool", "claude=80",
                "--clear-tool", "codex",
                "--dry-run",
                "--lang", "zh",
            ])
            self.assertEqual(0, code_en, err_en)
            self.assertEqual(0, code_zh, err_zh)
            term_en.encode("cp1252")
            self.assertNotIn("\u2192", term_en)
            self.assertNotIn("\u2013", term_en)
            self.assertIn("monthly_usd: $100.00 -> $200.00", term_en)
            self.assertIn("tool claude: unset -> $80.00", term_en)
            self.assertIn("tool codex: $50.00 -> removed", term_en)
            self.assertIn("[演练]", term_zh)
            self.assertIn("未写入磁盘", term_zh)
            self.assertIn("monthly_usd: $100.00 -> $200.00", term_zh)
            self.assertIn("tool claude: 未设置 -> $80.00", term_zh)
            self.assertIn("tool codex: $50.00 -> 已移除", term_zh)
            for rendered in (term_en, term_zh):
                self.assertNotIn(self.cache_dir, rendered)
                self.assertNotIn(budget_cli.CACHE_NAME, rendered)

            # Idempotent update reports no changes.
            code_id_j, id_json, err_id_j = _run_cli([
                "budget", "set", "--monthly", "100", "--warn-pct", "80", "--dry-run", "--json",
            ])
            code_id_en, id_en, err_id_en = _run_cli([
                "budget", "set", "--monthly", "100", "--dry-run", "--lang", "en",
            ])
            code_id_zh, id_zh, err_id_zh = _run_cli([
                "budget", "set", "--clear-tool", "pi", "--dry-run", "--lang", "zh",
            ])
            self.assertEqual(0, code_id_j, err_id_j)
            self.assertEqual(0, code_id_en, err_id_en)
            self.assertEqual(0, code_id_zh, err_id_zh)
            id_data = json.loads(id_json)
            self.assertFalse(id_data["changed"])
            self.assertEqual([], id_data["changes"])
            self.assertEqual(id_data["before"], id_data["after"])
            id_en.encode("cp1252")
            self.assertIn("No changes", id_en)
            self.assertIn("无变更", id_zh)

        self.assertEqual(raw_before, Path(cfg_path).read_bytes())
        stat_after = Path(cfg_path).stat()
        self.assertEqual(stat_before.st_mtime_ns, stat_after.st_mtime_ns)
        self.assertEqual(stat_before.st_size, stat_after.st_size)

    def test_plan_budget_update_pure_no_mutation_and_validation(self):
        original = {
            "schema": 1,
            "monthly_usd": 100,
            "daily_usd": None,
            "warn_percent": 80,
            "tool_monthly_usd": {"codex": 40, "claude": 60},
            "updated_at": "2026-12-01T00:00:00Z",
        }
        snapshot_copy = json.loads(json.dumps(original))

        with mock.patch.object(budget_cli, "load_budget", side_effect=AssertionError("must not read disk")), \
             mock.patch.object(budget_cli, "save_budget", side_effect=AssertionError("must not write disk")):
            plan = budget_cli.plan_budget_update(
                tool_monthly_usd={"qwen": 25.0, "antigravity": 15.0},
                clear_tools=["codex"],
                warn_percent=85,
                cache_dir="/nonexistent/should-not-be-touched",
                current_cfg=original,
            )

        self.assertEqual(snapshot_copy, original)
        self.assertEqual(["claude", "codex"], list(plan["before"]["tool_monthly_usd"].keys()))
        self.assertEqual(["antigravity", "claude", "qwen"], list(plan["after"]["tool_monthly_usd"].keys()))
        self.assertTrue(plan["changed"])
        self.assertEqual(
            [
                {"field": "warn_percent", "before": 80, "after": 85},
                {"field": "tool_monthly_usd.antigravity", "before": None, "after": 15.0},
                {"field": "tool_monthly_usd.codex", "before": 40.0, "after": None},
                {"field": "tool_monthly_usd.qwen", "before": None, "after": 25.0},
            ],
            plan["changes"],
        )
        # Mutating returned snapshots must not mutate input.
        plan["before"]["tool_monthly_usd"]["claude"] = 999.0
        self.assertEqual(60, original["tool_monthly_usd"]["claude"])
        # Strict JSON safety.
        encoded = json.dumps(plan, allow_nan=False)
        self.assertNotIn("-0.0", encoded)

        # Minimal current_cfg without updated_at is supported.
        minimal_plan = budget_cli.plan_budget_update(
            daily_usd=10.0,
            current_cfg={"monthly_usd": 100.0},
        )
        self.assertEqual(100.0, minimal_plan["before"]["monthly_usd"])
        self.assertEqual(10.0, minimal_plan["after"]["daily_usd"])

        # Corrupt current_cfg behaves like unconfigured.
        corrupt_plan = budget_cli.plan_budget_update(
            monthly_usd=50.0,
            current_cfg={"schema": 2, "monthly_usd": 999.0},
        )
        self.assertIsNone(corrupt_plan["before"]["monthly_usd"])
        self.assertEqual(50.0, corrupt_plan["after"]["monthly_usd"])

        # Programmatic invalid inputs raise ValueError matching update_budget semantics.
        for kwargs in (
            {"current_cfg": {}},
            {"warn_percent": 90, "current_cfg": {}},
            {"clear_tools": ["claude"], "current_cfg": {"tool_monthly_usd": {"claude": 50.0}}},
            {"tool_monthly_usd": {"claude": 50.0}, "clear_tools": ["claude"], "current_cfg": {}},
            {"tool_monthly_usd": {"not-a-source": 50.0}, "current_cfg": {}},
            {"monthly_usd": -1.0, "current_cfg": {}},
            {"monthly_usd": -0.0, "current_cfg": {}},
            {"monthly_usd": float("nan"), "current_cfg": {}},
            {"monthly_usd": float("inf"), "current_cfg": {}},
            {"warn_percent": 0, "monthly_usd": 10.0, "current_cfg": {}},
            {"warn_percent": 101, "monthly_usd": 10.0, "current_cfg": {}},
            {"warn_percent": True, "monthly_usd": 10.0, "current_cfg": {}},
        ):
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(ValueError):
                    budget_cli.plan_budget_update(**kwargs)

    def test_dry_run_invalid_arguments_exit_2_zero_writes(self):
        missing_parent = Path(self.cache_dir) / "never-created"
        bad_cases = [
            ["budget", "set", "--dry-run"],
            ["budget", "set", "--warn-pct", "90", "--dry-run"],
            ["budget", "set", "--monthly", "-5", "--dry-run"],
            ["budget", "set", "--monthly", "0", "--dry-run"],
            ["budget", "set", "--monthly=nan", "--dry-run"],
            ["budget", "set", "--monthly=inf", "--dry-run"],
            ["budget", "set", "--daily", "-1", "--dry-run"],
            ["budget", "set", "--tool", "bogus=10", "--dry-run"],
            ["budget", "set", "--tool", "claude=-5", "--dry-run"],
            ["budget", "set", "--tool", "claude=10", "--clear-tool", "claude", "--dry-run"],
            ["budget", "set", "--monthly", "100", "--warn-pct", "0", "--dry-run"],
            ["budget", "set", "--monthly", "100", "--warn-pct", "101", "--dry-run"],
            ["budget", "set", "--dry-run", "--lang", "zh"],
        ]
        with mock.patch.object(config, "CACHE_DIR", str(missing_parent)), \
             mock.patch.object(budget_cli, "save_budget", side_effect=AssertionError("must not save")):
            for argv in bad_cases:
                with self.subTest(argv=argv):
                    code, _out, err = _run_cli(argv)
                    self.assertEqual(2, code, f"expected exit 2 for {argv}, got {code}: {err!r}")
                    lines = [ln for ln in err.splitlines() if ln.strip()]
                    self.assertEqual(1, len(lines), f"expected single-line stderr for {argv}: {err!r}")
                    self.assertFalse(missing_parent.exists())

    def test_dry_run_help_and_cold_import_hygiene(self):
        code_en, help_en, _ = _run_cli(["budget", "set", "--help", "--lang", "en"])
        code_zh, help_zh, _ = _run_cli(["budget", "set", "--help", "--lang", "zh"])
        self.assertEqual(0, code_en)
        self.assertEqual(0, code_zh)
        self.assertIn("--dry-run", help_en)
        self.assertIn("--dry-run", help_zh)
        self.assertIn("不写入磁盘", help_zh)
        help_en.encode("cp1252")

        env = os.environ.copy()
        env["PYTHONPATH"] = str(SRC)
        proc = subprocess.run(
            [
                sys.executable,
                "-c",
                "import sys\n"
                "import tokens_cli.budget_cli\n"
                "for mod in ('calendar', 'shutil', 'tempfile', 'subprocess', 'urllib'):\n"
                "    assert mod not in sys.modules, mod\n",
            ],
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )
        self.assertEqual(0, proc.returncode, proc.stderr)

        # Non-finite values in manually constructed plans stay cp1252-safe in EN
        nan_out = budget_cli.format_set_dry_run(
            {
                "changed": True,
                "changes": [{"field": "monthly_usd", "before": float("nan"), "after": 100.0}],
                "summary": {},
            },
            lang="en",
        )
        nan_out.encode("cp1252")
        self.assertIn("- -> $100.00", nan_out)


if __name__ == "__main__":
    unittest.main()
