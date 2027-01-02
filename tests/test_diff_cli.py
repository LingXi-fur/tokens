"""Comprehensive offline tests for `tokens diff` (#141)."""
from __future__ import annotations

from tests import _hermetic  # noqa: F401

import contextlib
from datetime import date
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest import mock
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from tokens_cli import cli, config, diff_cli, readers  # noqa: E402


def _make_record(
    *,
    ts: str,
    day: str,
    source: str,
    model: str,
    inp: int = 0,
    out: int = 0,
    cache_read: int = 0,
    cache_write: int = 0,
    reasoning: int = 0,
    cwd: str = "/synthetic/secret-project",
    session: str = "secret-session-12345678",
    include_billing: bool = True,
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
        "cwd": cwd,
        "session": session,
        "title": "SENSITIVE_PROMPT_TEXT",
    }
    if include_billing:
        rec["billing"] = {
            "v": readers.BILLING_SCHEMA,
            "parts": [inp, out, cache_read, cache_write, reasoning],
            "uncertain": False,
        }
    return rec


def _sample_records() -> list[dict]:
    # Anchor today = 2026-12-23
    # week: current 2026-12-17..2026-12-23, previous 2026-12-10..2026-12-16
    return [
        # Current week: Claude priced + unpriced model
        _make_record(
            ts="2026-12-23T10:00:00Z",
            day="2026-12-23",
            source="claude",
            model="claude-sonnet-5",  # $2 in / $10 out / $0.20 cr / $2.50 cw per 1M
            inp=1_000_000,
            out=100_000,
            cache_read=1_000_000,
            cache_write=0,
        ),
        _make_record(
            ts="2026-12-20T12:00:00Z",
            day="2026-12-20",
            source="gemini",
            model="unpriced-custom-model-xyz",
            inp=200_000,
            out=50_000,
        ),
        # Previous week: Claude half the volume
        _make_record(
            ts="2026-12-12T08:00:00Z",
            day="2026-12-12",
            source="claude",
            model="claude-sonnet-5",
            inp=500_000,
            out=100_000,
            cache_read=0,
            cache_write=0,
        ),
        # Prior to previous week (excluded from week diff, included in month diff)
        _make_record(
            ts="2026-11-10T09:00:00Z",
            day="2026-11-10",
            source="openai",
            model="gpt-5.5",
            inp=100_000,
            out=10_000,
        ),
    ]


class DiffWindowAndMathTests(unittest.TestCase):
    def test_resolve_windows_day_week_month(self):
        today = date(2026, 12, 23)
        w_day = diff_cli.resolve_windows("day", today=today)
        self.assertEqual({"since": "2026-12-23", "until": "2026-12-23"}, w_day["current"])
        self.assertEqual({"since": "2026-12-22", "until": "2026-12-22"}, w_day["previous"])

        w_week = diff_cli.resolve_windows("week", today=today)
        self.assertEqual({"since": "2026-12-17", "until": "2026-12-23"}, w_week["current"])
        self.assertEqual({"since": "2026-12-10", "until": "2026-12-16"}, w_week["previous"])

        w_month = diff_cli.resolve_windows("month", today=today)
        self.assertEqual({"since": "2026-11-24", "until": "2026-12-23"}, w_month["current"])
        self.assertEqual({"since": "2026-10-25", "until": "2026-11-23"}, w_month["previous"])

    def test_midnight_timezone_boundary_slicing(self):
        # 2026-12-22T22:30:00Z is 2026-12-22 in UTC, but 2026-12-23 06:30 in Asia/Shanghai.
        rec = _make_record(
            ts="2026-12-22T22:30:00Z",
            day="2026-12-22",
            source="claude",
            model="claude-sonnet-5",
            inp=100_000,
            out=10_000,
        )
        old_tz = config.TZ
        try:
            config.set_timezone("UTC")
            r_utc = diff_cli.build_diff([rec], period="day", today=date(2026, 12, 23))
            self.assertEqual(0, r_utc["metrics"]["requests"]["current"])
            self.assertEqual(1, r_utc["metrics"]["requests"]["previous"])

            config.set_timezone("Asia/Shanghai")
            r_sh = diff_cli.build_diff([rec], period="day", today=date(2026, 12, 23))
            self.assertEqual(1, r_sh["metrics"]["requests"]["current"])
            self.assertEqual(0, r_sh["metrics"]["requests"]["previous"])
        finally:
            config.TZ = old_tz

    def test_tz_name_honored_without_mutating_config_tz_and_stale_date_guard(self):
        # 2026-12-22T22:30:00Z is 2026-12-22 in UTC, 2026-12-23 in Asia/Shanghai.
        # Give it a stale date="2026-12-20" to verify valid ts is not dropped by the date pre-filter.
        rec = _make_record(
            ts="2026-12-22T22:30:00Z",
            day="2026-12-20",
            source="claude",
            model="claude-sonnet-5",
            inp=1_000_000,
        )
        old_tz = config.TZ
        try:
            config.set_timezone("UTC")
            r_sh = diff_cli.build_diff(
                [rec], period="day", today=date(2026, 12, 23), tz_name="Asia/Shanghai"
            )
            self.assertEqual("Asia/Shanghai", r_sh["timezone"])
            self.assertEqual(1, r_sh["metrics"]["requests"]["current"])
            self.assertAlmostEqual(2.0, r_sh["metrics"]["cost_usd"]["current"], places=6)
            # Global config.TZ must remain untouched.
            self.assertEqual("UTC", config.timezone_name())

            # resolve_windows anchor honors tz when today is omitted.
            with mock.patch.object(diff_cli, "datetime") as mock_dt:
                from datetime import datetime as real_dt, timezone as real_tz
                mock_dt.now.side_effect = lambda tz=None: (
                    real_dt(2026, 12, 22, 22, 30, tzinfo=real_tz.utc).astimezone(tz)
                    if tz else real_dt(2026, 12, 22, 22, 30)
                )
                w_utc = diff_cli.resolve_windows("day", tz="UTC")
                self.assertEqual("UTC", mock_dt.now.call_args[0][0].key)
                self.assertEqual("2026-12-22", w_utc["current"]["until"])
                w_sh = diff_cli.resolve_windows("day", tz="Asia/Shanghai")
                self.assertEqual("Asia/Shanghai", mock_dt.now.call_args[0][0].key)
                self.assertEqual("2026-12-23", w_sh["current"]["until"])
        finally:
            config.TZ = old_tz

    def test_alias_resolved_rates_used_in_bucket_cost(self):
        from decimal import Decimal
        from tokens_cli import outcomes

        rec = _make_record(
            ts="2026-12-23T10:00:00Z",
            day="2026-12-23",
            source="antigravity",
            model="custom-alias-name",
            inp=1_000_000,
            out=100_000,
        )
        alias_rates = [Decimal("4"), Decimal("20"), Decimal("0.20"), Decimal("5"), None]
        with mock.patch.object(
            outcomes, "_model_rates",
            return_value=([1_000_000, 100_000, 0, 0, 0], alias_rates),
        ):
            report = diff_cli.build_diff([rec], period="day", today=date(2026, 12, 23))
        self.assertEqual(0, report["metrics"]["unpriced_tokens"]["current"])
        self.assertAlmostEqual(6.0, report["metrics"]["cost_usd"]["current"], places=6)
        self.assertAlmostEqual(6.0, report["sources"][0]["current_cost_usd"], places=6)
        self.assertAlmostEqual(6.0, report["models"][0]["current_cost_usd"], places=6)

    def test_metrics_cost_unpriced_and_cache_hit_rate(self):
        old_tz = config.TZ
        try:
            config.set_timezone("UTC")
            report = diff_cli.build_diff(
                _sample_records(), period="week", today=date(2026, 12, 23)
            )
        finally:
            config.TZ = old_tz

        m = report["metrics"]
        # Current week: claude 2,100,000 + gemini 250,000 = 2,350,000
        # Previous week: claude 600,000
        self.assertEqual(2_350_000, m["total_tokens"]["current"])
        self.assertEqual(600_000, m["total_tokens"]["previous"])
        self.assertEqual(1_750_000, m["total_tokens"]["delta"])
        self.assertAlmostEqual(291.7, m["total_tokens"]["delta_pct"], places=1)

        # Spend (claude-sonnet-5: $2/M in, $10/M out, $0.20/M cache_read):
        # cur = 1*2 + 0.1*10 + 1*0.2 = 3.20; prev = 0.5*2 + 0.1*10 = 2.00
        self.assertAlmostEqual(3.20, m["cost_usd"]["current"], places=6)
        self.assertAlmostEqual(2.00, m["cost_usd"]["previous"], places=6)
        self.assertAlmostEqual(1.20, m["cost_usd"]["delta"], places=6)
        self.assertAlmostEqual(60.0, m["cost_usd"]["delta_pct"], places=1)

        # Unpriced tokens tracked honestly (gemini unpriced model = 250,000).
        self.assertEqual(250_000, m["unpriced_tokens"]["current"])
        self.assertEqual(0, m["unpriced_tokens"]["previous"])

        # Cache hit rate: cur = 1_000_000 / (1_200_000 + 1_000_000 + 0) = 0.454545
        self.assertAlmostEqual(1_000_000 / 2_200_000, m["cache_hit_rate"]["current"], places=6)
        # prev = 0 / 500_000 = 0.0 -> delta_pct is None when prev == 0
        self.assertEqual(0.0, m["cache_hit_rate"]["previous"])
        self.assertIsNone(m["cache_hit_rate"]["delta_pct"])

        # Per-source sorted by abs(delta_tokens) desc: claude (+1.5M) before gemini (+250k)
        self.assertEqual(["claude", "gemini"], [r["source"] for r in report["sources"]])
        # Top model movers sorted by abs(delta_cost_usd) desc: claude-sonnet-5 ($1.20) first
        self.assertEqual("claude-sonnet-5", report["models"][0]["model"])

    def test_zero_previous_and_zero_both_and_source_filter(self):
        only_cur = [_make_record(
            ts="2026-12-23T10:00:00Z", day="2026-12-23",
            source="claude", model="claude-sonnet-5", inp=100_000,
        )]
        r = diff_cli.build_diff(only_cur, period="day", today=date(2026, 12, 23))
        self.assertIsNone(r["metrics"]["total_tokens"]["delta_pct"])
        self.assertIsNone(r["metrics"]["cost_usd"]["delta_pct"])
        term = diff_cli.format_terminal(r, lang="en")
        self.assertIn("new", term)

        empty = diff_cli.build_diff([], period="week", today=date(2026, 12, 23))
        self.assertEqual(0, empty["metrics"]["total_tokens"]["current"])
        self.assertIsNone(empty["metrics"]["cache_hit_rate"]["current"])
        self.assertIn("No usage records", diff_cli.format_terminal(empty, lang="en"))
        self.assertIn("没有用量记录", diff_cli.format_terminal(empty, lang="zh"))

        filtered = diff_cli.build_diff(
            _sample_records(), period="week", sources=["gemini"], today=date(2026, 12, 23)
        )
        self.assertEqual(["gemini"], [s["source"] for s in filtered["sources"]])
        self.assertEqual(0.0, filtered["metrics"]["cost_usd"]["current"])
        self.assertEqual(250_000, filtered["metrics"]["unpriced_tokens"]["current"])

    def test_empty_token_count_is_not_an_empty_report(self):
        rows = [
            {"source": "claude", "date": "2026-03-01", "total": 0},
            {"source": "claude", "date": "2026-02-30", "total": 100},
        ]
        report = diff_cli.build_diff(rows, period="week", today=date(2026, 3, 1))
        self.assertEqual(1, report["metrics"]["requests"]["current"])
        self.assertEqual(0, report["metrics"]["total_tokens"]["current"])
        for render in (diff_cli.format_terminal, diff_cli.format_markdown):
            self.assertNotIn("No usage records", render(report, lang="en"))

    def test_format_markdown_and_privacy_canary(self):
        report = diff_cli.build_diff(
            _sample_records(), period="week", anonymize=True, today=date(2026, 12, 23)
        )
        self.assertTrue(report["anonymized"])
        md_en = diff_cli.format_markdown(report, lang="en")
        md_zh = diff_cli.format_markdown(report, lang="zh")
        term_en = diff_cli.format_terminal(report, lang="en")
        term_zh = diff_cli.format_terminal(report, lang="zh")
        as_json = json.dumps(report)

        for text in (md_en, md_zh, term_en, term_zh, as_json):
            self.assertNotIn("/synthetic/", text)
            self.assertNotIn("secret-project", text)
            self.assertNotIn("secret-session-12345678", text)
            self.assertNotIn("SENSITIVE_PROMPT_TEXT", text)

        self.assertIn("| Metric |", md_en)
        self.assertIn("|---|---:|---:|---:|---:|", md_en)
        self.assertIn("| 指标 |", md_zh)
        self.assertIn("### 主要变动模型", md_zh)

    def test_reasoning_tokens_from_billing_parts_and_raw_and_md_escape(self):
        # Real readers omit top-level "reasoning": Gemini/OpenCode store thoughts in
        # billing.parts[4], while Codex stores reasoning in billing.raw["reasoning"].
        opencode_rec = {
            "ts": "2026-12-23T10:00:00Z",
            "date": "2026-12-23",
            "source": "opencode",
            "model": "claude-sonnet-5",
            "input": 1000,
            "output": 700,
            "cache_read": 0,
            "cache_write": 0,
            "total": 1700,
            "billing": {
                "v": readers.BILLING_SCHEMA,
                "parts": [1000, 300, 0, 0, 400],
                "uncertain": False,
            },
        }
        codex_rec = {
            "ts": "2026-12-23T11:00:00Z",
            "date": "2026-12-23",
            "source": "codex",
            "model": "unpriced|pipe`model",
            "input": 2000,
            "output": 800,
            "cache_read": 0,
            "cache_write": 0,
            "total": 2800,
            "billing": {
                "v": readers.BILLING_SCHEMA,
                "parts": [2000, 800, 0, 0, 0],
                "uncertain": False,
                "raw": {"reasoning": 250},
            },
        }
        report = diff_cli.build_diff(
            [opencode_rec, codex_rec], period="day", today=date(2026, 12, 23)
        )
        self.assertEqual(650, report["metrics"]["reasoning_tokens"]["current"])
        md = diff_cli.format_markdown(report, lang="en")
        self.assertIn(r"unpriced\|pipe\`model", md)


class DiffCliEntrypointTests(unittest.TestCase):
    def test_cli_json_markdown_zero_network_and_bad_inputs(self):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(
            urllib.request, "urlopen", side_effect=AssertionError("network forbidden")
        ), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = diff_cli.run_cli(
                ["diff", "--period", "week", "--json", "--timezone", "UTC"],
                records_loader=lambda **_kw: _sample_records(),
                today=date(2026, 12, 23),
            )
        self.assertEqual(0, rc, err.getvalue())
        payload = json.loads(out.getvalue())
        self.assertEqual(1, payload["schema"])
        self.assertEqual("week", payload["period"])
        self.assertEqual("UTC", payload["timezone"])

        # Bad inputs return localized single-line exit 2.
        for bad_argv, expected_substr in (
            (["diff", "--period", "year"], "error: invalid value for --period"),
            (["diff", "--period", "year", "--lang", "zh"], "参数错误：--period"),
            (["diff", "--source", "bogus"], "error: invalid value for --source"),
            (["diff", "--json", "--markdown"], "cannot be used together"),
            (["diff", "--json", "--markdown", "--lang", "zh"], "不能同时使用"),
            (["diff", "--bogus"], "unrecognized argument"),
            (["diff", "--timezone", "Mars/Olympus"], "invalid value for --timezone"),
            (["diff", "--timezone", "Mars/Olympus", "--lang", "zh"], "参数错误：--timezone"),
        ):
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                rc = diff_cli.run_cli(bad_argv, records_loader=lambda **_kw: [])
            self.assertEqual(2, rc, f"expected rc=2 for {bad_argv}, got {rc}")
            self.assertEqual(1, len(err.getvalue().strip().splitlines()), err.getvalue())
            self.assertIn(expected_substr, err.getvalue())

    def test_lazy_fast_path_registration_and_help(self):
        env = os.environ.copy()
        env["PYTHONPATH"] = str(SRC)
        proc = subprocess.run(
            [sys.executable, "-c", (
                "import sys; from tokens_cli import cli; "
                "assert cli._is_diff_argv(['diff', '--json']); "
                "assert cli._is_diff_argv(['--period', 'month', 'diff']); "
                "assert 'tokens_cli.diff_cli' not in sys.modules; "
                "assert 'diff_cli' in cli._LAZY_MODULES"
            )],
            cwd=str(ROOT),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        self.assertEqual(0, proc.returncode, proc.stderr)

        help_proc = subprocess.run(
            [sys.executable, "-m", "tokens_cli", "diff", "--help"],
            cwd=str(ROOT),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        self.assertEqual(0, help_proc.returncode, help_proc.stderr)
        self.assertIn("--period", help_proc.stdout)
        self.assertIn("--markdown", help_proc.stdout)
        self.assertIn("--json", help_proc.stdout)

        zh_help = subprocess.run(
            [sys.executable, "-m", "tokens_cli", "diff", "--help", "--lang", "zh"],
            cwd=str(ROOT),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        self.assertEqual(0, zh_help.returncode, zh_help.stderr)
        self.assertIn("对比本期与上一等长周期", zh_help.stdout)

    def test_bucket_cost_and_build_diff_unified_record_rates_and_backward_compat(self):
        import tempfile
        from decimal import Decimal
        from tokens_cli import outcomes, pricing_catalog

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
                    "sources": ["litellm"],
                    "prices": {
                        "gpt-bare-only": {
                            "vendor": "openai",
                            "rates": ["2", "8", "", "", ""],
                            "catalog": "litellm",
                            "catalog_label": "LiteLLM",
                            "date": "2026-12-26",
                            "tier": "Catalog rate (LiteLLM)",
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

                # Legacy string-key fallback uses outcomes._record_rates (reverse bare ok, unsourced gemini alias blocked, None/plain dict safe).
                self.assertEqual(
                    Decimal("2"),
                    diff_cli._bucket_cost({"priced_parts": {"openai/gpt-bare-only": [1_000_000, 0, 0, 0, 0]}}, rates_now),
                )
                self.assertEqual(
                    Decimal("0"),
                    diff_cli._bucket_cost({"priced_parts": {"gemini-4-alias": [1_000_000, 0, 0, 0, 0]}}, rates_now),
                )
                self.assertEqual(
                    Decimal("0"),
                    diff_cli._bucket_cost({"priced_parts": {"openai/gpt-bare-only": [1_000_000, 0, 0, 0, 0]}}, None),
                )
                self.assertEqual(
                    Decimal("5"),
                    diff_cli._bucket_cost(
                        {"priced_parts": {"custom-plain": [1_000_000, 0, 0, 0, 0]}},
                        {"custom-plain": [Decimal("5"), Decimal("10"), None, None, None]},
                    ),
                )
                # Full build_diff with neon_reference + zen_free + LiteLLM blocked record.
                day = "2026-12-26"
                recs = [
                    {**_make_record(ts=f"{day}T10:00:00Z", day=day, source="antigravity", model="gemini-4-neon-s", inp=1_000_000), "neon_reference": True},
                    {**_make_record(ts=f"{day}T10:05:00Z", day=day, source="opencode", model="deepseek-v4.1-flash-free", inp=1_000_000), "zen_free": True},
                    _make_record(ts=f"{day}T10:10:00Z", day=day, source="opencode", model="gemini-4-alias", inp=500_000),
                ]
                rep = diff_cli.build_diff(recs, period="day", today=date(2026, 12, 26), tz_name="UTC")
                self.assertAlmostEqual(3.0, rep["metrics"]["cost_usd"]["current"], places=6)
                self.assertEqual(500_000, rep["metrics"]["unpriced_tokens"]["current"])
            finally:
                config.CACHE_DIR = orig_cache_dir
                outcomes._reference_rates._catalog_sig = None
                outcomes._reference_rates._cache = None
                outcomes._reference_rates._gemini_alias_keys = frozenset()


if __name__ == "__main__":
    unittest.main()
