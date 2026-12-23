from tests import _hermetic  # noqa: F401

import contextlib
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


if __name__ == "__main__":
    unittest.main()
