"""Comprehensive offline tests for `tokens wrapped` (#149)."""
from __future__ import annotations

from tests import _hermetic  # noqa: F401

import contextlib
from datetime import date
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
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from tokens_cli import cli, readers, wrapped_cli  # noqa: E402

SVG_NS = "{http://www.w3.org/2000/svg}"


def _make_record(
    *,
    ts: str | None,
    day: str,
    source: str,
    model: str,
    inp: int = 0,
    out: int = 0,
    cache_read: int = 0,
    cache_write: int = 0,
    reasoning: int = 0,
    uncertain: bool = False,
    include_billing: bool = True,
    extra: dict | None = None,
) -> dict:
    total = inp + out + cache_read + cache_write + reasoning
    rec: dict = {
        "date": day,
        "source": source,
        "model": model,
        "input": inp,
        "output": out,
        "cache_read": cache_read,
        "cache_write": cache_write,
        "reasoning": reasoning,
        "total": total,
    }
    if ts is not None:
        rec["ts"] = ts
    if include_billing:
        rec["billing"] = {
            "v": readers.BILLING_SCHEMA,
            "parts": [inp, out, cache_read, cache_write, reasoning],
            "uncertain": uncertain,
        }
    if extra:
        rec.update(extra)
    return rec


def _run_cli(
    argv: list[str],
    *,
    records: list[dict] | None = None,
    today: date = date(2026, 12, 23),
) -> tuple[int, str, str]:
    out_buf, err_buf = io.StringIO(), io.StringIO()
    loader = (lambda **_kw: list(records)) if records is not None else None
    with contextlib.redirect_stdout(out_buf), contextlib.redirect_stderr(err_buf):
        rc = wrapped_cli.run_cli(argv, records_loader=loader, today=today)
    return rc, out_buf.getvalue(), err_buf.getvalue()


class WrappedAnalyticsTests(unittest.TestCase):
    def test_periods_week_month_year_all(self) -> None:
        today = date(2026, 12, 23)
        recs = [
            _make_record(ts="2025-06-15T10:00:00Z", day="2025-06-15", source="claude",
                         model="claude-sonnet-5.5", inp=1000, out=200),
            _make_record(ts="2026-03-10T10:00:00Z", day="2026-03-10", source="claude",
                         model="claude-sonnet-5.5", inp=2000, out=300),
            _make_record(ts="2026-12-05T10:00:00Z", day="2026-12-05", source="codex",
                         model="gpt-5.3-codex", inp=3000, out=400),
            _make_record(ts="2026-12-20T10:00:00Z", day="2026-12-20", source="gemini",
                         model="gemini-2.5-pro", inp=4000, out=500),
        ]
        r_week = wrapped_cli.build_wrapped(recs, period="week", today=today, tz="UTC")
        self.assertEqual("2026-12-17", r_week["period_start"])
        self.assertEqual("2026-12-23", r_week["period_end"])
        self.assertEqual(1, r_week["requests"])
        self.assertEqual(4500, r_week["total_tokens"])

        r_month = wrapped_cli.build_wrapped(recs, period="month", today=today, tz="UTC")
        self.assertEqual("2026-12-01", r_month["period_start"])
        self.assertEqual("2026-12-23", r_month["period_end"])
        self.assertEqual(2, r_month["requests"])

        r_year = wrapped_cli.build_wrapped(recs, period="year", today=today, tz="UTC")
        self.assertEqual("2026-01-01", r_year["period_start"])
        self.assertEqual("2026-12-23", r_year["period_end"])
        self.assertEqual(3, r_year["requests"])

        r_all = wrapped_cli.build_wrapped(recs, period="all", today=today, tz="UTC")
        self.assertEqual("2025-06-15", r_all["period_start"])
        self.assertEqual("2026-12-20", r_all["period_end"])
        self.assertEqual(4, r_all["requests"])

    def test_streaks_today_yesterday_grace_and_broken(self) -> None:
        today = date(2026, 12, 23)
        # Longest streak: Dec 1..4 (4 days), current streak ending today: Dec 22..23 (2 days)
        recs = [
            _make_record(ts=f"2026-12-{d:02d}T12:00:00Z", day=f"2026-12-{d:02d}",
                         source="claude", model="claude-sonnet-5.5", inp=100)
            for d in (1, 2, 3, 4, 10, 22, 23)
        ]
        r = wrapped_cli.build_wrapped(recs, period="month", today=today, tz="UTC")
        self.assertEqual(7, r["active_days"])
        self.assertEqual(4, r["longest_streak_days"])
        self.assertEqual(2, r["current_streak_days"])

        # Active yesterday (Dec 22) keeps current streak alive.
        recs_y = [rec for rec in recs if rec["date"] != "2026-12-23"]
        r_y = wrapped_cli.build_wrapped(recs_y, period="month", today=today, tz="UTC")
        self.assertEqual(4, r_y["longest_streak_days"])
        self.assertEqual(1, r_y["current_streak_days"])

        # Idle since Dec 21 drops current streak to 0.
        recs_b = [rec for rec in recs if rec["date"] not in ("2026-12-22", "2026-12-23")]
        r_b = wrapped_cli.build_wrapped(recs_b, period="month", today=today, tz="UTC")
        self.assertEqual(4, r_b["longest_streak_days"])
        self.assertEqual(0, r_b["current_streak_days"])

    def test_timezone_shifts_day_weekday_hour_and_persona(self) -> None:
        # 2026-12-22T18:30:00Z is Tuesday 18:30 in UTC (Evening Shipper)
        # and Wednesday 02:30 in Asia/Shanghai (Night Owl)!
        recs = [
            _make_record(ts="2026-12-22T18:30:00Z", day="2026-12-22",
                         source="claude", model="claude-sonnet-5.5", inp=5000, out=1000)
        ]
        today = date(2026, 12, 23)

        r_utc = wrapped_cli.build_wrapped(recs, period="week", today=today, tz="UTC", lang="en")
        self.assertEqual("2026-12-22", r_utc["peak_day"]["date"])
        self.assertEqual("Tuesday", r_utc["busiest_weekday"])
        self.assertEqual(18, r_utc["peak_hour"])
        self.assertEqual("evening_shipper", r_utc["coding_persona_id"])
        self.assertEqual("Evening Shipper", r_utc["coding_persona"])

        r_sh = wrapped_cli.build_wrapped(recs, period="week", today=today, tz="Asia/Shanghai", lang="zh")
        self.assertEqual("2026-12-23", r_sh["peak_day"]["date"])
        self.assertEqual("周三", r_sh["busiest_weekday"])
        self.assertEqual(2, r_sh["peak_hour"])
        self.assertEqual("night_owl", r_sh["coding_persona_id"])
        self.assertEqual("夜猫子", r_sh["coding_persona"])

    def test_all_four_personas_en_and_zh(self) -> None:
        today = date(2026, 12, 23)
        cases = (
            (5, "early_bird", "Early Bird", "早起鸟"),
            (11, "early_bird", "Early Bird", "早起鸟"),
            (12, "daytime_builder", "Daytime Builder", "白天构建者"),
            (17, "daytime_builder", "Daytime Builder", "白天构建者"),
            (18, "evening_shipper", "Evening Shipper", "晚间发布者"),
            (22, "evening_shipper", "Evening Shipper", "晚间发布者"),
            (23, "night_owl", "Night Owl", "夜猫子"),
            (0, "night_owl", "Night Owl", "夜猫子"),
            (4, "night_owl", "Night Owl", "夜猫子"),
        )
        for hour, pid, en_name, zh_name in cases:
            with self.subTest(hour=hour):
                recs = [_make_record(ts=f"2026-12-23T{hour:02d}:15:00Z", day="2026-12-23",
                                     source="claude", model="claude-sonnet-5.5", inp=100)]
                r_en = wrapped_cli.build_wrapped(recs, period="week", today=today, tz="UTC", lang="en")
                r_zh = wrapped_cli.build_wrapped(recs, period="week", today=today, tz="UTC", lang="zh")
                self.assertEqual(pid, r_en["coding_persona_id"])
                self.assertEqual(en_name, r_en["coding_persona"])
                self.assertEqual(zh_name, r_zh["coding_persona"])

    def test_records_without_ts_do_not_fabricate_peak_hour(self) -> None:
        recs = [_make_record(ts=None, day="2026-12-23", source="claude",
                             model="claude-sonnet-5.5", inp=1000)]
        r = wrapped_cli.build_wrapped(recs, period="week", today=date(2026, 12, 23), tz="UTC")
        self.assertIsNone(r["peak_hour"])
        self.assertIsNone(r["coding_persona"])
        self.assertIsNone(r["coding_persona_id"])
        self.assertEqual("2026-12-23", r["peak_day"]["date"])

    def test_alias_resolved_pricing_and_unpriced_honesty(self) -> None:
        # claude-opus-5-5-medium is a COST_ALIASES entry -> claude-opus-5.5
        # Rates: $4 in / $20 out / $0.20 cache_read / $5 cache_write per 1M
        # Cache savings diff: $4.00 - $0.20 = $3.80 per 1M cache_read tokens
        recs = [
            _make_record(
                ts="2026-12-23T10:00:00Z", day="2026-12-23",
                source="claude", model="claude-opus-5-5-medium",
                inp=1_000_000, out=500_000, cache_read=1_000_000, cache_write=0,
            ),
            # Completely unknown model: must be unpriced (zero cost, zero cache savings).
            _make_record(
                ts="2026-12-23T11:00:00Z", day="2026-12-23",
                source="gemini", model="totally-unknown-model-999",
                inp=200_000, out=50_000, cache_read=100_000,
            ),
            # Uncertain billing flag on a known model: must be treated as unpriced!
            _make_record(
                ts="2026-12-23T12:00:00Z", day="2026-12-23",
                source="claude", model="claude-sonnet-5.5",
                inp=100_000, cache_read=100_000, uncertain=True,
            ),
        ]
        r = wrapped_cli.build_wrapped(recs, period="week", today=date(2026, 12, 23), tz="UTC")
        # Priced cost = 4 + 10 + 0.20 = $14.20
        self.assertAlmostEqual(14.20, r["cost_usd"], places=6)
        # Alias-resolved cache savings = 1M * (4.00 - 0.20) / 1M = $3.80
        self.assertAlmostEqual(3.80, r["cache_savings_usd"], places=6)
        # Unpriced tokens = 350_000 (unknown) + 200_000 (uncertain) = 550_000
        self.assertEqual(550_000, r["unpriced_tokens"])
        # Top model groups alias to canonical name claude-opus-5.5
        self.assertEqual("claude-opus-5.5", r["top_models"][0]["model"])
        self.assertAlmostEqual(14.20, r["top_models"][0]["cost_usd"], places=6)

    def test_top_models_capped_at_five_and_anonymized(self) -> None:
        today = date(2026, 12, 23)
        model_names = [f"secret-custom-model-{i}" for i in range(7)]
        recs = [
            _make_record(
                ts="2026-12-23T14:00:00Z", day="2026-12-23",
                source="claude", model=name, inp=(i + 1) * 1000,
            )
            for i, name in enumerate(model_names)
        ]
        r = wrapped_cli.build_wrapped(recs, period="week", today=today, tz="UTC", anonymize=True)
        self.assertTrue(r["anonymized"])
        self.assertEqual(5, len(r["top_models"]))
        self.assertEqual(["model-1", "model-2", "model-3", "model-4", "model-5"],
                         [m["model"] for m in r["top_models"]])
        self.assertEqual(["Model 1", "Model 2", "Model 3", "Model 4", "Model 5"],
                         [m["label"] for m in r["top_models"]])
        for fmt in ("json", "term", "md", "svg"):
            if fmt == "json":
                rendered = json.dumps(r, ensure_ascii=False)
            elif fmt == "term":
                rendered = wrapped_cli.format_terminal(r, lang="en")
            elif fmt == "md":
                rendered = wrapped_cli.format_markdown(r, lang="en")
            else:
                rendered = wrapped_cli.format_svg(r, theme="dark", lang="en")
            for name in model_names:
                self.assertNotIn(name, rendered, f"raw model leaked in {fmt}")

    def test_empty_dataset(self) -> None:
        r = wrapped_cli.build_wrapped([], period="year", today=date(2026, 12, 23), tz="UTC")
        self.assertEqual(0, r["requests"])
        self.assertEqual(0, r["total_tokens"])
        self.assertEqual(0, r["active_days"])
        self.assertEqual(0, r["longest_streak_days"])
        self.assertEqual(0, r["current_streak_days"])
        self.assertIsNone(r["peak_day"])
        self.assertIsNone(r["busiest_weekday"])
        self.assertIsNone(r["peak_hour"])
        self.assertIsNone(r["coding_persona"])
        self.assertIsNone(r["cache_hit_rate"])
        self.assertEqual([], r["top_sources"])
        self.assertEqual([], r["top_models"])
        # All renderers handle empty data cleanly.
        self.assertIn("No usage", wrapped_cli.format_terminal(r, lang="en"))
        self.assertIn("No usage", wrapped_cli.format_markdown(r, lang="en"))
        root = ET.fromstring(wrapped_cli.format_svg(r, theme="light", lang="zh"))
        self.assertEqual(f"{SVG_NS}svg", root.tag)


class WrappedFormatsAndCliTests(unittest.TestCase):
    def test_demo_never_scans_local_logs_and_is_deterministic(self) -> None:
        with mock.patch.object(readers, "read_all", side_effect=AssertionError("must not read logs")):
            rc1, out1, err1 = _run_cli(["wrapped", "--demo", "--format", "json", "--period", "year"])
            rc2, out2, err2 = _run_cli(["wrapped", "--demo", "--format", "json", "--period", "year"])
        self.assertEqual(0, rc1, err1)
        self.assertEqual(0, rc2, err2)
        self.assertEqual(out1, out2)
        data = json.loads(out1)
        self.assertTrue(data["demo"])
        self.assertGreater(data["requests"], 50)
        self.assertGreater(data["cost_usd"], 0)
        self.assertGreater(data["unpriced_tokens"], 0)
        self.assertGreater(data["cache_savings_usd"], 0)
        self.assertGreater(len(data["top_sources"]), 1)
        self.assertEqual(5, len(data["top_models"]))

    def test_svg_dark_and_light_valid_xml_no_external_urls(self) -> None:
        for theme in ("dark", "light"):
            for lang in ("en", "zh"):
                with self.subTest(theme=theme, lang=lang):
                    rc, svg, err = _run_cli([
                        "wrapped", "--demo", "--format", "svg",
                        "--theme", theme, "--lang", lang, "--anonymize",
                    ])
                    self.assertEqual(0, rc, err)
                    root = ET.fromstring(svg)
                    self.assertEqual(f"{SVG_NS}svg", root.tag)
                    self.assertEqual("1200", root.attrib["width"])
                    self.assertEqual("630", root.attrib["height"])
                    self.assertEqual("0 0 1200 630", root.attrib["viewBox"])
                    # Zero external URLs (only SVG XML namespace allowed).
                    urls = re.findall(r"https?://[^\s\"'<>]+", svg)
                    self.assertEqual(["http://www.w3.org/2000/svg"], urls)
                    for forbidden in ("<script", "<image", "<foreignObject", "filter=", "linearGradient"):
                        self.assertNotIn(forbidden, svg)

    def test_svg_skins_matrix_purity_distinctness_and_compat(self) -> None:
        canary = "WRAPPED_SKIN_CANARY_77b42"
        recs = [
            _make_record(
                ts="2026-12-23T21:00:00Z", day="2026-12-23",
                source="claude", model="claude-sonnet-5.5",
                inp=12000, out=3000, cache_read=40000,
                extra={"cwd": f"/secret/{canary}", "project": canary, "session_id": canary},
            ),
            _make_record(
                ts="2026-12-22T14:00:00Z", day="2026-12-22",
                source="codex", model="gpt-5.3-codex",
                inp=8000, out=2000, cache_read=15000,
            ),
        ]
        for theme in ("dark", "light"):
            rc_def, svg_def, err_def = _run_cli([
                "wrapped", "--format", "svg", "--theme", theme, "--period", "week",
            ], records=recs)
            self.assertEqual(0, rc_def, err_def)

            rendered: dict[str, str] = {}
            for skin in wrapped_cli.VALID_SKINS:
                rc, svg, err = _run_cli([
                    "wrapped", "--format", "svg", "--theme", theme, "--skin", skin, "--period", "week",
                ], records=recs)
                self.assertEqual(0, rc, err)
                root = ET.fromstring(svg)
                self.assertEqual(f"{SVG_NS}svg", root.tag)
                self.assertEqual("1200", root.attrib["width"])
                self.assertEqual("630", root.attrib["height"])
                urls = re.findall(r"https?://[^\s\"'<>]+", svg)
                self.assertEqual(["http://www.w3.org/2000/svg"], urls)
                for forbidden in (
                    "<script", "<image", "<foreignObject", "filter=",
                    "linearGradient", "radialGradient", "feGaussianBlur", "@import", canary,
                ):
                    self.assertNotIn(forbidden, svg)
                if theme == "light":
                    self.assertIsNone(
                        re.search(r'fill\s*=\s*"#(?:fff|ffffff|white)"', svg, re.IGNORECASE)
                    )
                rendered[skin] = svg

            self.assertEqual(svg_def, rendered["classic"])
            self.assertEqual(4, len(set(rendered.values())))
            self.assertIn('rx="32"', rendered["glass"])
            self.assertIn('stroke-width="0.75"', rendered["glass"])
            self.assertIn("M0 6.5H1200", rendered["titanium"])
            self.assertIn('stroke-width="1.25"', rendered["titanium"])
            self.assertNotIn('rx="32"', rendered["ink"])
            self.assertNotIn("M0 6.5H1200", rendered["ink"])
            self.assertNotIn('stroke-linecap="round"', rendered["ink"])
            self.assertIn('rx="12"', rendered["ink"])

    def test_svg_escapes_xml_special_chars_and_md_escapes_cells(self) -> None:
        recs = [
            _make_record(
                ts="2026-12-23T20:00:00Z", day="2026-12-23",
                source="claude", model='vendor/<tag>&"name"|pipe\nnewline',
                inp=5000,
            )
        ]
        r = wrapped_cli.build_wrapped(recs, period="week", today=date(2026, 12, 23), tz="UTC")
        svg = wrapped_cli.format_svg(r, theme="dark", lang="en")
        ET.fromstring(svg)  # must parse without XML errors
        md = wrapped_cli.format_markdown(r, lang="en")
        self.assertIn("\\|pipe", md)
        # Ensure the table row does not contain a raw newline inside the model cell.
        model_rows = [line for line in md.splitlines() if "vendor/" in line]
        self.assertEqual(1, len(model_rows))

    def test_privacy_canary_never_leaks_in_any_format(self) -> None:
        canary = "WRAPPED_PRIVACY_CANARY_99182736"
        recs = [
            _make_record(
                ts="2026-12-23T21:00:00Z", day="2026-12-23",
                source="claude", model="claude-sonnet-5.5",
                inp=5000, out=1000, cache_read=2000,
                extra={
                    "cwd": f"/synthetic/fake/{canary}",
                    "project": canary,
                    "session": f"sess-{canary}",
                    "session_id": f"sid-{canary}",
                    "title": f"Prompt {canary}",
                    "prompt": canary,
                    "message": canary,
                    "path": f"/tmp/{canary}.jsonl",
                    "raw": {"note": canary},
                },
            )
        ]
        for fmt in ("term", "md", "svg", "json"):
            with self.subTest(fmt=fmt):
                rc, out, err = _run_cli(["wrapped", "--format", fmt, "--period", "week"], records=recs)
                self.assertEqual(0, rc, err)
                self.assertNotIn(canary, out)
                self.assertNotIn(canary, err)

    def test_output_atomic_file_and_stdout_dash(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "nested" / "wrapped.svg"
            rc, out, err = _run_cli([
                "wrapped", "--demo", "--format", "svg", "--output", str(target),
            ])
            self.assertEqual(0, rc, err)
            self.assertTrue(target.is_file())
            self.assertIn(str(target), out)
            # No leftover temp files.
            leftovers = [p.name for p in target.parent.iterdir() if p.name.startswith(".tokens-wrapped-")]
            self.assertEqual([], leftovers)
            ET.fromstring(target.read_text(encoding="utf-8"))

            rc_dash, out_dash, err_dash = _run_cli([
                "wrapped", "--demo", "--format", "svg", "--output", "-",
            ])
            self.assertEqual(0, rc_dash, err_dash)
            ET.fromstring(out_dash)
            self.assertEqual(target.read_text(encoding="utf-8"), out_dash)

    def test_zero_network_guard(self) -> None:
        with mock.patch.object(urllib.request, "urlopen", side_effect=AssertionError("network blocked")), \
                mock.patch.object(socket, "create_connection", side_effect=AssertionError("socket blocked")):
            for fmt in ("term", "md", "svg", "json"):
                rc, _out, err = _run_cli(["wrapped", "--demo", "--format", fmt])
                self.assertEqual(0, rc, err)

    def test_localized_help_and_exit_2_errors(self) -> None:
        rc_en, out_en, err_en = _run_cli(["wrapped", "--help"])
        self.assertEqual(0, rc_en, err_en)
        self.assertIn("tokens wrapped", out_en)
        self.assertIn("--period", out_en)
        self.assertIn("--format", out_en)
        self.assertIn("--skin", out_en)
        self.assertIn("Examples:", out_en)

        rc_zh, out_zh, err_zh = _run_cli(["wrapped", "--help", "--lang", "zh"])
        self.assertEqual(0, rc_zh, err_zh)
        self.assertIn("--skin", out_zh)
        self.assertIn("示例", out_zh)
        self.assertNotIn("Examples:", out_zh)

        bad_cases = (
            (["wrapped", "--period", "decade"], "error: ", "参数错误："),
            (["wrapped", "--format", "pdf"], "error: ", "参数错误："),
            (["wrapped", "--theme", "neon"], "error: ", "参数错误："),
            (["wrapped", "--skin", "chrome"], "error: ", "参数错误："),
            (["wrapped", "--source", "unknown_cli"], "error: ", "参数错误："),
            (["wrapped", "--timezone", "Mars/Olympus"], "error: ", "参数错误："),
            (["wrapped", "--period"], "error: ", "参数错误："),
            (["wrapped", "--bogus-flag"], "error: ", "参数错误："),
        )
        for argv, en_prefix, zh_prefix in bad_cases:
            with self.subTest(argv=argv):
                rc, _out, err = _run_cli([*argv, "--lang", "en"])
                self.assertEqual(2, rc)
                self.assertEqual(1, len(err.strip().splitlines()))
                self.assertTrue(err.startswith(en_prefix), err)

                rc_z, _out_z, err_z = _run_cli([*argv, "--lang", "zh"])
                self.assertEqual(2, rc_z)
                self.assertEqual(1, len(err_z.strip().splitlines()))
                self.assertTrue(err_z.startswith(zh_prefix), err_z)

        rc_lang, _out_l, err_l = _run_cli(["wrapped", "--lang", "xx"])
        self.assertEqual(2, rc_lang)
        self.assertEqual(1, len(err_l.strip().splitlines()))

        rc_hl, _out_hl, err_hl = _run_cli(["wrapped", "--help", "--lang", "xx"])
        self.assertEqual(2, rc_hl)
        self.assertEqual(1, len(err_hl.strip().splitlines()))

    def test_windows_cp1252_safety(self) -> None:
        r = wrapped_cli.build_wrapped(
            wrapped_cli.build_demo_records(period="month", today=date(2026, 12, 23), tz="UTC"),
            period="month", today=date(2026, 12, 23), tz="UTC", demo=True, lang="en",
        )
        ascii_term = wrapped_cli.format_terminal(r, lang="en", unicode_ok=False)
        # Must encode strictly in cp1252 without any UnicodeEncodeError.
        encoded = ascii_term.encode("cp1252")
        self.assertGreater(len(encoded), 100)

        env = os.environ.copy()
        env["PYTHONPATH"] = str(SRC)
        env["PYTHONIOENCODING"] = "cp1252"
        env["TZ"] = "UTC"
        with tempfile.TemporaryDirectory() as home:
            env["HOME"] = home
            env["USERPROFILE"] = home
            proc = subprocess.run(
                [sys.executable, "-m", "tokens_cli", "wrapped", "--demo", "--lang", "en"],
                env=env, capture_output=True, timeout=30,
            )
        self.assertEqual(0, proc.returncode, proc.stderr.decode("cp1252", errors="replace"))
        decoded = proc.stdout.decode("cp1252")
        self.assertIn("tokens wrapped", decoded)

    def test_cli_fast_path_dispatch_and_source_filter(self) -> None:
        self.assertIn("wrapped", cli.RANGES)
        self.assertEqual(".wrapped_cli", cli._LAZY_MODULES["wrapped_cli"])
        self.assertTrue(cli._is_wrapped_argv(["wrapped", "--demo"]))
        self.assertTrue(cli._is_wrapped_argv(["--format", "svg", "wrapped"]))
        self.assertTrue(cli._is_wrapped_argv(["--skin", "glass", "wrapped"]))
        self.assertTrue(cli._is_wrapped_argv(["--period", "month", "wrapped"]))

        rc, out, err = _run_cli(["wrapped", "--demo", "--source", "claude", "--format", "json"])
        self.assertEqual(0, rc, err)
        data = json.loads(out)
        self.assertEqual(["claude"], data["sources_filter"])
        self.assertEqual(["claude"], [s["source"] for s in data["top_sources"]])

    def test_bilingual_docs_and_cli_module_invocation(self) -> None:
        for rel in ("docs/cli.html", "docs/zh/cli.html"):
            text = (ROOT / rel).read_text(encoding="utf-8")
            self.assertIn('id="wrapped"', text)
            self.assertIn("tokens wrapped", text)

        out_buf = io.StringIO()
        with contextlib.redirect_stdout(out_buf):
            rc = cli.main(["wrapped", "--demo", "--format", "json", "--period", "week"])
        self.assertEqual(0, rc)
        data = json.loads(out_buf.getvalue())
        self.assertEqual(1, data["schema"])
        self.assertEqual("week", data["period"])

    def test_demo_all_nine_sources_parity_and_default_baseline(self) -> None:
        from tokens_cli import sources as source_registry

        anchor = date(2026, 12, 23)
        self.assertEqual(set(source_registry.NAMES), set(wrapped_cli._SOURCE_LABELS.keys()))

        # Default demo (no --source) preserves the original 4-source catalog + unpriced slice.
        default_recs = wrapped_cli.build_demo_records(period="year", today=anchor, tz="UTC")
        self.assertEqual({"claude", "codex", "gemini", "opencode"}, {r["source"] for r in default_recs})

        # Unknown source returns empty cleanly without falling back.
        self.assertEqual([], wrapped_cli.build_demo_records(period="year", today=anchor, tz="UTC", sources=["bogus"]))

        with mock.patch.object(readers, "read_all", side_effect=AssertionError("must not read logs")):
            for src in source_registry.NAMES:
                with self.subTest(source=src):
                    rc1, out1, err1 = _run_cli(
                        ["wrapped", "--demo", "--source", src, "--format", "json", "--period", "month", "--timezone", "UTC"],
                        today=anchor,
                    )
                    rc2, out2, err2 = _run_cli(
                        ["wrapped", "--demo", "--source", src, "--format", "json", "--period", "month", "--timezone", "UTC"],
                        today=anchor,
                    )
                    self.assertEqual((0, 0), (rc1, rc2), err1 + err2)
                    self.assertEqual(out1, out2)
                    payload = json.loads(out1)
                    self.assertTrue(payload["demo"])
                    self.assertEqual([src], payload["sources_filter"])
                    self.assertGreater(payload["requests"], 0)
                    self.assertGreater(payload["total_tokens"], 0)
                    self.assertGreater(payload["cost_usd"], 0)
                    self.assertGreater(payload["cache_savings_usd"], 0)
                    self.assertEqual([src], [row["source"] for row in payload["top_sources"]])
                    self.assertEqual(wrapped_cli._SOURCE_LABELS[src], payload["top_sources"][0]["label"])
                    if src in ("antigravity", "cline", "pi", "qwen", "ccr"):
                        self.assertEqual(0, payload["unpriced_tokens"])

            # SVG renders cleanly for ccr alone and for all 9 sources combined.
            rc_ccr_svg, ccr_svg, err_ccr_svg = _run_cli(
                ["wrapped", "--demo", "--source", "ccr", "--format", "svg", "--timezone", "UTC"],
                today=anchor,
            )
            self.assertEqual(0, rc_ccr_svg, err_ccr_svg)
            ET.fromstring(ccr_svg)
            self.assertIn("Claude Code Router", ccr_svg)

            all_argv = ["wrapped", "--demo", "--format", "svg", "--timezone", "UTC"]
            for src in source_registry.NAMES:
                all_argv.extend(["--source", src])
            rc_all_svg, all_svg, err_all_svg = _run_cli(all_argv, today=anchor)
            self.assertEqual(0, rc_all_svg, err_all_svg)
            ET.fromstring(all_svg)
            self.assertIn("Other", all_svg)


if __name__ == "__main__":
    unittest.main()
