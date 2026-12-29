"""Tests for `tokens heatmap` (adaptive privacy-safe SVG contribution heatmap)."""
from __future__ import annotations

from tests import _hermetic  # noqa: F401

import contextlib
from datetime import date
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
import xml.etree.ElementTree as ET

from tokens_cli import cli, config, heatmap_cli, outcomes, readers

SRC_DIR = Path(__file__).resolve().parents[1] / "src"
SVG_NS = "{http://www.w3.org/2000/svg}"


def _parse_svg(svg_text: str) -> ET.Element:
    root = ET.fromstring(svg_text)
    if root.tag != f"{SVG_NS}svg":
        raise AssertionError(f"Expected SVG root tag, got {root.tag}")
    return root


def _assert_safe_svg(testcase: unittest.TestCase, svg_text: str) -> ET.Element:
    root = _parse_svg(svg_text)
    testcase.assertEqual("img", root.attrib.get("role"))
    testcase.assertTrue(root.attrib.get("aria-label"))
    title = root.find(f"{SVG_NS}title")
    testcase.assertIsNotNone(title)

    # Zero scripts, images, foreignObjects, blur filters, or external URLs.
    for forbidden in ("script", "image", "foreignObject", "filter", "feGaussianBlur"):
        testcase.assertIsNone(root.find(f".//{SVG_NS}{forbidden}"), f"forbidden tag: {forbidden}")
    without_xmlns = svg_text.replace('xmlns="http://www.w3.org/2000/svg"', "")
    testcase.assertNotIn("http://", without_xmlns)
    testcase.assertNotIn("https://", without_xmlns)
    return root


def _pick_priced_model() -> tuple[str, tuple]:
    rates = outcomes._builtin_reference_rates()
    for model in ("claude-sonnet-4.6", "gpt-5.3-codex", "gemini-2.5-pro"):
        if model in rates:
            return model, rates[model]
    for model, rate_tuple in sorted(rates.items()):
        if (
            isinstance(rate_tuple, (tuple, list))
            and len(rate_tuple) >= 2
            and rate_tuple[0] is not None
            and rate_tuple[1] is not None
        ):
            return model, rate_tuple
    raise AssertionError("No priced model found")


def _make_record(
    *,
    day_str: str | None = None,
    ts: str | None = None,
    source: str = "claude",
    model: str = "unknown-unpriced-xyz",
    input_tok: int = 1000,
    output_tok: int = 500,
    cache_read: int = 0,
    cache_write: int = 0,
    thoughts: int = 0,
    total: int | None = None,
    extra: dict | None = None,
) -> dict:
    if total is None:
        total = input_tok + output_tok + cache_read + cache_write + thoughts
    components = list(readers.BILLING_COMPONENTS)
    values = {
        "input": input_tok,
        "output": output_tok,
        "cache_read": cache_read,
        "cache_write": cache_write,
        "thoughts": thoughts,
    }
    parts = [values.get(c, 0) for c in components]
    rec: dict = {
        "source": source,
        "model": model,
        "input": input_tok,
        "output": output_tok,
        "cache_read": cache_read,
        "cache_write": cache_write,
        "total": total,
        "billing": {
            "v": readers.BILLING_SCHEMA,
            "parts": parts,
            "uncertain": False,
        },
    }
    if day_str is not None:
        rec["date"] = day_str
    if ts is not None:
        rec["ts"] = ts
    if extra:
        rec.update(extra)
    return rec


def _run_cli(argv: list[str], *, records_loader=None, today: date | None = None) -> tuple[int, str, str]:
    out = io.StringIO()
    err = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = heatmap_cli.run_cli(argv, records_loader=records_loader, today=today)
    return rc, out.getvalue(), err.getvalue()


class HeatmapThemesAndSvgTests(unittest.TestCase):
    def test_all_four_themes_render_valid_safe_svg(self) -> None:
        anchor = date(2026, 12, 23)
        for theme in ("auto", "light", "dark", "glass"):
            with self.subTest(theme=theme):
                rc, out, err = _run_cli(
                    ["heatmap", "--demo", "--theme", theme, "--timezone", "UTC"],
                    today=anchor,
                )
                self.assertEqual(rc, 0, err)
                self.assertEqual(err, "")
                root = _assert_safe_svg(self, out)
                if theme == "auto":
                    self.assertIn("@media (prefers-color-scheme: dark)", out)
                else:
                    self.assertNotIn("@media (prefers-color-scheme: dark)", out)
                if theme == "glass":
                    self.assertIn("glass-bg", out)
                    self.assertIn("glass-border", out)
                    self.assertNotIn("feGaussianBlur", out)
                # Ensure viewBox matches width/height.
                w = root.attrib["width"]
                h = root.attrib["height"]
                self.assertEqual(root.attrib["viewBox"], f"0 0 {w} {h}")

    def test_weeks_scaling_and_exact_window(self) -> None:
        anchor = date(2026, 12, 23)
        widths = {}
        for weeks in (4, 20, 52):
            with self.subTest(weeks=weeks):
                rc_j, out_j, err_j = _run_cli(
                    ["heatmap", "--demo", "--weeks", str(weeks), "--json", "--timezone", "UTC"],
                    today=anchor,
                )
                self.assertEqual(rc_j, 0, err_j)
                payload = json.loads(out_j)
                self.assertEqual(payload["weeks"], weeks)
                start_d = date.fromisoformat(payload["window"]["start"])
                end_d = date.fromisoformat(payload["window"]["end"])
                self.assertEqual(start_d.weekday(), 0)  # Monday aligned
                self.assertEqual(end_d, anchor)
                self.assertEqual(len(payload["days"]), (end_d - start_d).days + 1)
                max_col = max((date.fromisoformat(d["date"]) - start_d).days // 7 for d in payload["days"])
                self.assertEqual(max_col, weeks - 1)

                rc_s, out_s, err_s = _run_cli(
                    ["heatmap", "--demo", "--weeks", str(weeks), "--timezone", "UTC"],
                    today=anchor,
                )
                self.assertEqual(rc_s, 0, err_s)
                root = _assert_safe_svg(self, out_s)
                widths[weeks] = int(root.attrib["width"])
        self.assertGreater(widths[52], widths[20])

    def test_bilingual_en_and_zh_svg_and_help(self) -> None:
        anchor = date(2026, 12, 23)
        rc_en, out_en, _ = _run_cli(["heatmap", "--demo", "--lang", "en", "--timezone", "UTC"], today=anchor)
        self.assertEqual(rc_en, 0)
        _assert_safe_svg(self, out_en)
        self.assertIn("AI Coding Activity", out_en)
        self.assertIn("Demo", out_en)
        self.assertIn("TOP TOOLS", out_en)
        self.assertIn("TOP MODELS", out_en)
        self.assertIn("github.com/LingXi-fur/tokens", out_en)

        rc_zh, out_zh, _ = _run_cli(["heatmap", "--demo", "--lang", "zh", "--timezone", "UTC"], today=anchor)
        self.assertEqual(rc_zh, 0)
        _assert_safe_svg(self, out_zh)
        self.assertIn("AI 编码活跃度", out_zh)
        self.assertIn("示例", out_zh)
        self.assertIn("常用工具", out_zh)
        self.assertIn("常用模型", out_zh)

        rc_h_en, help_en, _ = _run_cli(["heatmap", "--help", "--lang", "en"])
        self.assertEqual(rc_h_en, 0)
        self.assertIn("--weeks", help_en)
        self.assertIn("glass", help_en)

        rc_h_zh, help_zh, _ = _run_cli(["heatmap", "--help", "--lang", "zh"])
        self.assertEqual(rc_h_zh, 0)
        self.assertIn("展示周数", help_zh)
        self.assertIn("glass", help_zh)


class HeatmapValidationTests(unittest.TestCase):
    def test_invalid_weeks_rejected_exit_2(self) -> None:
        for bad in ("0", "3", "53", "-5", "abc", "20.5"):
            with self.subTest(weeks=bad):
                rc, out, err = _run_cli(["heatmap", "--demo", "--weeks", bad, "--lang", "en"])
                self.assertEqual(rc, 2)
                self.assertEqual(out, "")
                self.assertEqual(len(err.strip().splitlines()), 1)
                self.assertIn("--weeks", err)

        rc_zh, _, err_zh = _run_cli(["heatmap", "--demo", "--weeks", "99", "--lang", "zh"])
        self.assertEqual(rc_zh, 2)
        self.assertEqual(len(err_zh.strip().splitlines()), 1)
        self.assertIn("参数错误", err_zh)

    def test_invalid_flags_and_values_exit_2(self) -> None:
        cases = [
            ["heatmap", "--demo", "--theme", "neon", "--lang", "en"],
            ["heatmap", "--demo", "--source", "bogus", "--lang", "en"],
            ["heatmap", "--demo", "--timezone", "Mars/Olympus", "--lang", "en"],
            ["heatmap", "--demo", "--lang", "fr"],
            ["heatmap", "--demo", "--output", "bad\x00.svg", "--lang", "en"],
            ["heatmap", "--demo", "--output", "dir/", "--lang", "en"],
            ["heatmap", "--demo", "--weeks"],
            ["heatmap", "--demo", "--unknown-flag"],
        ]
        for argv in cases:
            with self.subTest(argv=argv):
                rc, out, err = _run_cli(argv)
                self.assertEqual(rc, 2)
                self.assertEqual(out, "")
                self.assertEqual(len(err.strip().splitlines()), 1)

    def test_timezone_never_mutates_global_env_or_config(self) -> None:
        before_env = os.environ.get("TZ")
        before_cfg = config.TZ
        rc, _, err = _run_cli(
            ["heatmap", "--demo", "--timezone", "Asia/Tokyo", "--json"],
            today=date(2026, 12, 23),
        )
        self.assertEqual(rc, 0, err)
        self.assertEqual(os.environ.get("TZ"), before_env)
        self.assertIs(config.TZ, before_cfg)


class HeatmapDataAndHonestyTests(unittest.TestCase):
    def test_demo_never_reads_local_logs_and_is_deterministic(self) -> None:
        def _boom(**_kwargs):
            raise AssertionError("real reader must never be called in --demo mode")

        anchor = date(2026, 12, 23)
        with mock.patch.object(readers, "read_all", side_effect=_boom):
            rc1, out1, err1 = _run_cli(
                ["heatmap", "--demo", "--json", "--timezone", "UTC"],
                records_loader=_boom,
                today=anchor,
            )
            rc2, out2, err2 = _run_cli(
                ["heatmap", "--demo", "--json", "--timezone", "UTC"],
                records_loader=_boom,
                today=anchor,
            )
        self.assertEqual(rc1, 0, err1)
        self.assertEqual(rc2, 0, err2)
        self.assertEqual(out1, out2)
        data = json.loads(out1)
        self.assertEqual(data["schema"], 1)
        self.assertTrue(data["demo"])
        self.assertGreater(data["totals"]["tokens"], 0)
        self.assertGreater(data["totals"]["requests"], 0)
        self.assertTrue(data["totals"]["cost_priced"])
        self.assertGreater(data["totals"]["cost_usd"], 0)
        self.assertEqual(data["totals"]["unpriced_tokens"], 0)

    def test_json_schema_1_contract(self) -> None:
        anchor = date(2026, 12, 23)
        rc, out, err = _run_cli(["heatmap", "--demo", "--json", "--timezone", "UTC"], today=anchor)
        self.assertEqual(rc, 0, err)
        data = json.loads(out)
        self.assertEqual(
            set(data.keys()),
            {"schema", "metric", "weeks", "window", "totals", "days", "top_tools", "top_models", "demo"},
        )
        self.assertEqual(data["schema"], 1)
        self.assertEqual(data["metric"], "tokens")
        self.assertEqual(set(data["window"].keys()), {"start", "end", "timezone"})
        self.assertEqual(
            set(data["totals"].keys()),
            {
                "tokens", "requests", "total_calls", "cost_usd", "total_cost_usd",
                "cost_priced", "unpriced_tokens",
                "active_days", "current_streak", "current_streak_days",
                "longest_streak", "longest_streak_days",
                "peak_day", "peak_tokens", "peak_calls", "peak_cost_usd",
                "peak_metric_day", "peak_cost_partial",
            },
        )
        self.assertEqual(data["totals"]["total_calls"], data["totals"]["requests"])
        self.assertEqual(data["totals"]["total_cost_usd"], data["totals"]["cost_usd"])
        self.assertEqual(data["totals"]["current_streak_days"], data["totals"]["current_streak"])
        self.assertEqual(data["totals"]["longest_streak_days"], data["totals"]["longest_streak"])
        for day in data["days"]:
            self.assertEqual(
                set(day.keys()),
                {"date", "tokens", "requests", "calls", "cost_usd", "cost_priced", "unpriced_tokens", "level"},
            )
            self.assertEqual(day["calls"], day["requests"])
            self.assertIn(day["level"], (0, 1, 2, 3, 4))
        for tool in data["top_tools"]:
            self.assertTrue({"source", "label", "tokens", "requests", "calls", "cost_usd", "cost_priced", "unpriced_tokens", "share_pct"} <= set(tool.keys()))
        for mdl in data["top_models"]:
            self.assertTrue({"model", "tokens", "requests", "calls", "cost_usd", "cost_priced", "unpriced_tokens", "share_pct"} <= set(mdl.keys()))

    def test_unpriced_and_partial_cost_honesty(self) -> None:
        anchor = date(2026, 12, 23)
        priced_model, _rates = _pick_priced_model()

        # 100% unpriced records -> never fake $0.00!
        unpriced_only = [
            _make_record(day_str="2026-12-22", model="mystery-unpriced-99", input_tok=5000, output_tok=2000),
        ]
        rc_j, out_j, _ = _run_cli(
            ["heatmap", "--json", "--timezone", "UTC"],
            records_loader=lambda **_k: unpriced_only,
            today=anchor,
        )
        self.assertEqual(rc_j, 0)
        data = json.loads(out_j)
        self.assertFalse(data["totals"]["cost_priced"])
        self.assertIsNone(data["totals"]["cost_usd"])
        self.assertEqual(data["totals"]["unpriced_tokens"], 7000)

        rc_en, svg_en, _ = _run_cli(
            ["heatmap", "--lang", "en", "--timezone", "UTC"],
            records_loader=lambda **_k: unpriced_only,
            today=anchor,
        )
        self.assertEqual(rc_en, 0)
        _assert_safe_svg(self, svg_en)
        self.assertIn("unpriced", svg_en)
        self.assertNotIn("$0.00", svg_en)

        rc_zh, svg_zh, _ = _run_cli(
            ["heatmap", "--lang", "zh", "--timezone", "UTC"],
            records_loader=lambda **_k: unpriced_only,
            today=anchor,
        )
        self.assertEqual(rc_zh, 0)
        _assert_safe_svg(self, svg_zh)
        self.assertIn("待定价", svg_zh)
        self.assertNotIn("$0.00", svg_zh)

        # Partial pricing -> ~ prefix + partial note.
        mixed = [
            _make_record(day_str="2026-12-22", model=priced_model, input_tok=100_000, output_tok=20_000),
            _make_record(day_str="2026-12-23", model="mystery-unpriced-99", input_tok=10_000, output_tok=5_000),
        ]
        rc_mj, out_mj, _ = _run_cli(
            ["heatmap", "--json", "--timezone", "UTC"],
            records_loader=lambda **_k: mixed,
            today=anchor,
        )
        self.assertEqual(rc_mj, 0)
        mixed_data = json.loads(out_mj)
        self.assertTrue(mixed_data["totals"]["cost_priced"])
        self.assertEqual(mixed_data["totals"]["unpriced_tokens"], 15_000)
        self.assertGreater(mixed_data["totals"]["cost_usd"], 0)

        rc_m, svg_m, _ = _run_cli(
            ["heatmap", "--lang", "en", "--timezone", "UTC"],
            records_loader=lambda **_k: mixed,
            today=anchor,
        )
        self.assertEqual(rc_m, 0)
        _assert_safe_svg(self, svg_m)
        self.assertIn("~$", svg_m)
        self.assertIn("partial", svg_m)

    def test_empty_records_render_honest_zero_grid(self) -> None:
        anchor = date(2026, 12, 23)
        rc_j, out_j, _ = _run_cli(
            ["heatmap", "--json", "--timezone", "UTC"],
            records_loader=lambda **_k: [],
            today=anchor,
        )
        self.assertEqual(rc_j, 0)
        data = json.loads(out_j)
        self.assertEqual(data["totals"]["tokens"], 0)
        self.assertEqual(data["totals"]["requests"], 0)
        self.assertEqual(data["totals"]["active_days"], 0)
        self.assertEqual(data["totals"]["current_streak"], 0)
        self.assertEqual(data["totals"]["longest_streak"], 0)
        self.assertIsNone(data["totals"]["peak_day"])
        self.assertEqual(data["totals"]["peak_tokens"], 0)

        rc_en, svg_en, _ = _run_cli(
            ["heatmap", "--lang", "en", "--timezone", "UTC"],
            records_loader=lambda **_k: [],
            today=anchor,
        )
        self.assertEqual(rc_en, 0)
        _assert_safe_svg(self, svg_en)
        self.assertIn("No local activity in this window", svg_en)

        rc_zh, svg_zh, _ = _run_cli(
            ["heatmap", "--lang", "zh", "--timezone", "UTC"],
            records_loader=lambda **_k: [],
            today=anchor,
        )
        self.assertEqual(rc_zh, 0)
        _assert_safe_svg(self, svg_zh)
        self.assertIn("该时间窗口内暂无活动记录", svg_zh)

    def test_streak_peak_and_year_boundary_plus_timezone_shift(self) -> None:
        # Cross year boundary: Dec 29, 30, 31, Jan 1, Jan 2 (5-day streak)
        # plus earlier longer 6-day streak Nov 10..15.
        records = [
            *[_make_record(day_str=f"2026-11-{d:02d}", input_tok=1000, output_tok=0) for d in range(10, 16)],
            _make_record(day_str="2026-12-29", input_tok=2000, output_tok=0),
            _make_record(day_str="2026-12-30", input_tok=3000, output_tok=0),
            _make_record(day_str="2026-12-31", input_tok=9000, output_tok=0),
            _make_record(day_str="2027-01-01", input_tok=4000, output_tok=0),
            _make_record(day_str="2027-01-02", input_tok=5000, output_tok=0),
        ]
        data = heatmap_cli.build_heatmap(records, weeks=12, today=date(2027, 1, 2), tz_name="UTC")
        self.assertEqual(data["totals"]["active_days"], 11)
        self.assertEqual(data["totals"]["current_streak"], 5)
        self.assertEqual(data["totals"]["longest_streak"], 6)
        self.assertEqual(data["totals"]["peak_day"], "2026-12-31")
        self.assertEqual(data["totals"]["peak_tokens"], 9000)

        # Timezone shift: 2026-12-22T20:00:00Z is Dec 22 in UTC, Dec 23 in Asia/Shanghai.
        tz_records = [
            _make_record(ts="2026-12-22T20:00:00Z", input_tok=5000, output_tok=0),
        ]
        utc_data = heatmap_cli.build_heatmap(tz_records, weeks=4, today=date(2026, 12, 23), tz_name="UTC")
        sh_data = heatmap_cli.build_heatmap(tz_records, weeks=4, today=date(2026, 12, 23), tz_name="Asia/Shanghai")
        self.assertEqual(utc_data["totals"]["peak_day"], "2026-12-22")
        self.assertEqual(sh_data["totals"]["peak_day"], "2026-12-23")

    def test_source_filtering(self) -> None:
        anchor = date(2026, 12, 23)
        recs = [
            _make_record(day_str="2026-12-22", source="claude", input_tok=1000, output_tok=0),
            _make_record(day_str="2026-12-22", source="codex", input_tok=5000, output_tok=0),
            _make_record(day_str="2026-12-22", source="gemini", input_tok=9000, output_tok=0),
        ]
        rc, out, err = _run_cli(
            ["heatmap", "--source", "claude", "--source", "codex", "--json", "--timezone", "UTC"],
            records_loader=lambda **_k: recs,
            today=anchor,
        )
        self.assertEqual(rc, 0, err)
        data = json.loads(out)
        self.assertEqual(data["totals"]["tokens"], 6000)
        self.assertEqual({t["source"] for t in data["top_tools"]}, {"claude", "codex"})


class HeatmapPrivacyAndIoTests(unittest.TestCase):
    def test_privacy_canary_never_leaks_and_xml_escaped(self) -> None:
        canaries = [
            "/Users/secret/my-private-repo",
            "SECRET_REPO_NAME_9988",
            "sess-canary-deadbeef-1234",
            "PROMPT_CANARY_API_KEY_xyz",
            "/tmp/confidential/file.py",
        ]
        dirty_model = 'claude-<script>&"\'\x00\x07model'
        recs = [
            _make_record(
                day_str="2026-12-22",
                model=dirty_model,
                input_tok=3000,
                output_tok=1000,
                extra={
                    "project": canaries[0],
                    "repo": canaries[1],
                    "session_id": canaries[2],
                    "prompt": canaries[3],
                    "cwd": canaries[4],
                    "file": canaries[4],
                },
            )
        ]
        anchor = date(2026, 12, 23)
        rc_s, svg, err_s = _run_cli(
            ["heatmap", "--timezone", "UTC"],
            records_loader=lambda **_k: recs,
            today=anchor,
        )
        self.assertEqual(rc_s, 0, err_s)
        _assert_safe_svg(self, svg)
        for canary in canaries:
            self.assertNotIn(canary, svg)
        self.assertNotIn("<script>", svg)
        self.assertNotIn("\x00", svg)
        self.assertNotIn("\x07", svg)

        rc_j, jtext, err_j = _run_cli(
            ["heatmap", "--json", "--timezone", "UTC"],
            records_loader=lambda **_k: recs,
            today=anchor,
        )
        self.assertEqual(rc_j, 0, err_j)
        for canary in canaries:
            self.assertNotIn(canary, jtext)
        self.assertNotIn("\x00", jtext)
        self.assertNotIn("\x07", jtext)

    def test_atomic_output_write_mode_and_stdout_dash(self) -> None:
        anchor = date(2026, 12, 23)
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "nested" / "heatmap.svg"
            rc, out, err = _run_cli(
                ["heatmap", "--demo", "--output", str(target), "--timezone", "UTC"],
                today=anchor,
            )
            self.assertEqual(rc, 0, err)
            self.assertIn(str(target), out)
            self.assertTrue(target.is_file())
            content = target.read_text(encoding="utf-8")
            _assert_safe_svg(self, content)
            if os.name == "posix":
                mode = stat.S_IMODE(target.stat().st_mode)
                self.assertEqual(mode, 0o644)

        rc_dash, out_dash, err_dash = _run_cli(
            ["heatmap", "--demo", "--output", "-", "--timezone", "UTC"],
            today=anchor,
        )
        self.assertEqual(rc_dash, 0, err_dash)
        _assert_safe_svg(self, out_dash)

    def test_cli_dispatch_and_utf8_subprocess(self) -> None:
        self.assertIn("heatmap", cli.RANGES)
        self.assertIn("heatmap_cli", cli._LAZY_MODULES)

        env = os.environ.copy()
        env["PYTHONPATH"] = str(SRC_DIR)
        res = subprocess.run(
            [sys.executable, "-m", "tokens_cli", "heatmap", "--demo", "--theme", "glass", "--lang", "zh", "--output", "-"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env,
            check=False,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        _assert_safe_svg(self, res.stdout)
        self.assertIn("AI 编码活跃度", res.stdout)
        self.assertIn("示例", res.stdout)

    def test_empty_and_whitespace_timezone_rejected_exit_2(self) -> None:
        for bad_tz in ("", "   "):
            for lang, marker in (("en", "--timezone"), ("zh", "参数错误")):
                with self.subTest(tz=bad_tz, lang=lang):
                    rc, out, err = _run_cli(
                        ["heatmap", "--demo", "--timezone", bad_tz, "--lang", lang]
                    )
                    self.assertEqual(rc, 2)
                    self.assertEqual(out, "")
                    self.assertEqual(len(err.strip().splitlines()), 1)
                    self.assertIn(marker, err)

    def test_strict_ascii_digits_weeks_rejected_exit_2(self) -> None:
        for bad in ("2_0", "+20", " 20 ", "٢٠"):
            with self.subTest(weeks=bad):
                rc, out, err = _run_cli(["heatmap", "--demo", "--weeks", bad, "--lang", "en"])
                self.assertEqual(rc, 2)
                self.assertEqual(out, "")
                self.assertEqual(len(err.strip().splitlines()), 1)
                self.assertIn("--weeks", err)

    def test_sanitize_text_strips_xml_noncharacters_and_weight_600(self) -> None:
        dirty = "ok\ufffe\uffff\ufdd0\U0001fffe\ud800end"
        cleaned = heatmap_cli._sanitize_text(dirty)
        self.assertEqual(cleaned, "okend")

        rc, svg, err = _run_cli(["heatmap", "--demo", "--timezone", "UTC"], today=date(2026, 12, 23))
        self.assertEqual(rc, 0, err)
        _assert_safe_svg(self, svg)
        self.assertNotIn('font-weight="650"', svg)
        self.assertIn('font-weight="600"', svg)


class HeatmapMetricsTests(unittest.TestCase):
    def test_all_metrics_themes_and_langs_render_safe_svg(self) -> None:
        anchor = date(2026, 12, 23)
        for metric in ("tokens", "cost", "calls"):
            for theme in ("auto", "light", "dark", "glass"):
                for lang in ("en", "zh"):
                    with self.subTest(metric=metric, theme=theme, lang=lang):
                        rc, out, err = _run_cli(
                            [
                                "heatmap", "--demo",
                                "--metric", metric,
                                "--theme", theme,
                                "--lang", lang,
                                "--timezone", "UTC",
                            ],
                            today=anchor,
                        )
                        self.assertEqual(rc, 0, err)
                        self.assertEqual(err, "")
                        _assert_safe_svg(self, out)
                        self.assertIn("font-variant-numeric:tabular-nums", out)
                        if theme == "auto":
                            self.assertIn("@media (prefers-color-scheme: dark)", out)
                        if theme == "glass":
                            self.assertIn("glass-bg", out)
                            self.assertIn("glass-border", out)
                            self.assertIn('y1="1" x2="', out)
                        if lang == "en":
                            self.assertIn("Active ", out)
                            self.assertIn("Streak ", out)
                            self.assertIn("Best ", out)
                        else:
                            self.assertIn("活跃 ", out)
                            self.assertIn("连续 ", out)
                            self.assertIn("最长 ", out)
                        if metric == "cost":
                            self.assertIn("Cost" if lang == "en" else "花费", out)
                        elif metric == "calls":
                            self.assertIn("Calls" if lang == "en" else "调用", out)

    def test_demo_metrics_produce_distinct_rich_levels(self) -> None:
        anchor = date(2026, 12, 23)
        payloads = {}
        for metric in ("tokens", "cost", "calls"):
            rc, out, err = _run_cli(
                ["heatmap", "--demo", "--metric", metric, "--json", "--timezone", "UTC"],
                today=anchor,
            )
            self.assertEqual(rc, 0, err)
            data = json.loads(out)
            self.assertEqual(data["metric"], metric)
            self.assertEqual({d["level"] for d in data["days"]}, {0, 1, 2, 3, 4})
            payloads[metric] = data

        # Totals remain consistent across metric views.
        self.assertEqual(payloads["tokens"]["totals"]["tokens"], payloads["cost"]["totals"]["tokens"])
        self.assertEqual(payloads["tokens"]["totals"]["total_calls"], payloads["calls"]["totals"]["total_calls"])
        self.assertEqual(payloads["tokens"]["totals"]["total_cost_usd"], payloads["cost"]["totals"]["total_cost_usd"])
        # Demo cost & calls views should highlight different intensity patterns.
        cost_levels = [d["level"] for d in payloads["cost"]["days"]]
        calls_levels = [d["level"] for d in payloads["calls"]["days"]]
        self.assertNotEqual(cost_levels, calls_levels)

    def test_metric_cost_unpriced_only_and_partial_honesty(self) -> None:
        anchor = date(2026, 12, 23)
        priced_model, _rates = _pick_priced_model()

        unpriced_only = [
            _make_record(day_str="2026-12-22", model="mystery-unpriced-99", input_tok=5000, output_tok=2000),
            _make_record(day_str="2026-12-23", model="mystery-unpriced-88", input_tok=3000, output_tok=1000),
        ]
        rc_j, out_j, _ = _run_cli(
            ["heatmap", "--metric", "cost", "--json", "--timezone", "UTC"],
            records_loader=lambda **_k: unpriced_only,
            today=anchor,
        )
        self.assertEqual(rc_j, 0)
        data = json.loads(out_j)
        self.assertFalse(data["totals"]["cost_priced"])
        self.assertIsNone(data["totals"]["cost_usd"])
        self.assertIsNone(data["totals"]["total_cost_usd"])
        self.assertEqual(data["totals"]["unpriced_tokens"], 11_000)
        self.assertTrue(all(d["level"] == 0 for d in data["days"]))

        for lang, marker, overlay in (
            ("en", "unpriced", "Unpriced · no reference rate"),
            ("zh", "待定价", "待定价 · 暂无参考价"),
        ):
            rc_s, svg, err = _run_cli(
                ["heatmap", "--metric", "cost", "--lang", lang, "--timezone", "UTC"],
                records_loader=lambda **_k: unpriced_only,
                today=anchor,
            )
            self.assertEqual(rc_s, 0, err)
            _assert_safe_svg(self, svg)
            self.assertIn(marker, svg)
            self.assertIn(overlay, svg)
            self.assertNotIn("$0.00", svg)

        # Partial pricing: priced day gets level > 0, unpriced-only day stays level 0.
        mixed = [
            _make_record(day_str="2026-12-21", model=priced_model, input_tok=100_000, output_tok=20_000),
            _make_record(day_str="2026-12-22", model="mystery-unpriced-99", input_tok=10_000, output_tok=5_000),
        ]
        rc_mj, out_mj, _ = _run_cli(
            ["heatmap", "--metric", "cost", "--json", "--timezone", "UTC"],
            records_loader=lambda **_k: mixed,
            today=anchor,
        )
        self.assertEqual(rc_mj, 0)
        mixed_data = json.loads(out_mj)
        by_date = {d["date"]: d for d in mixed_data["days"]}
        self.assertGreater(by_date["2026-12-21"]["level"], 0)
        self.assertEqual(by_date["2026-12-22"]["level"], 0)
        self.assertFalse(by_date["2026-12-22"]["cost_priced"])
        self.assertIsNone(by_date["2026-12-22"]["cost_usd"])

        rc_ms, svg_m, _ = _run_cli(
            ["heatmap", "--metric", "cost", "--lang", "en", "--timezone", "UTC"],
            records_loader=lambda **_k: mixed,
            today=anchor,
        )
        self.assertEqual(rc_ms, 0)
        _assert_safe_svg(self, svg_m)
        self.assertIn("~$", svg_m)
        self.assertIn("15.0K unpriced tokens", svg_m)

    def test_streak_ending_yesterday_and_broken_streak(self) -> None:
        # Active yesterday + 2 days before -> current streak is 3 days even with today empty.
        ending_yesterday = [
            _make_record(day_str="2026-12-10", input_tok=1000, output_tok=0),
            _make_record(day_str="2026-12-11", input_tok=1000, output_tok=0),
            _make_record(day_str="2026-12-12", input_tok=1000, output_tok=0),
            _make_record(day_str="2026-12-13", input_tok=1000, output_tok=0),
            _make_record(day_str="2026-12-20", input_tok=1000, output_tok=0),
            _make_record(day_str="2026-12-21", input_tok=1000, output_tok=0),
            _make_record(day_str="2026-12-22", input_tok=1000, output_tok=0),
        ]
        d_yest = heatmap_cli.build_heatmap(ending_yesterday, weeks=4, today=date(2026, 12, 23), tz_name="UTC")
        self.assertEqual(d_yest["totals"]["active_days"], 7)
        self.assertEqual(d_yest["totals"]["current_streak_days"], 3)
        self.assertEqual(d_yest["totals"]["longest_streak_days"], 4)

        # Same records evaluated one day later (2-day gap) -> current streak resets to 0.
        d_broken = heatmap_cli.build_heatmap(ending_yesterday, weeks=4, today=date(2026, 12, 24), tz_name="UTC")
        self.assertEqual(d_broken["totals"]["active_days"], 7)
        self.assertEqual(d_broken["totals"]["current_streak_days"], 0)
        self.assertEqual(d_broken["totals"]["longest_streak_days"], 4)

    def test_invalid_metric_exit_2_and_help(self) -> None:
        for bad in ("usd", "requests", "", "COST"):
            with self.subTest(metric=bad):
                rc, out, err = _run_cli(["heatmap", "--demo", "--metric", bad, "--lang", "en"])
                self.assertEqual(rc, 2)
                self.assertEqual(out, "")
                self.assertEqual(len(err.strip().splitlines()), 1)
                self.assertIn("--metric", err)

        rc_zh, out_zh, err_zh = _run_cli(["heatmap", "--demo", "--metric", "bogus", "--lang", "zh"])
        self.assertEqual(rc_zh, 2)
        self.assertEqual(out_zh, "")
        self.assertEqual(len(err_zh.strip().splitlines()), 1)
        self.assertIn("参数错误", err_zh)

        rc_h_en, help_en, _ = _run_cli(["heatmap", "--help", "--lang", "en"])
        self.assertEqual(rc_h_en, 0)
        self.assertIn("--metric", help_en)

        rc_h_zh, help_zh, _ = _run_cli(["heatmap", "--help", "--lang", "zh"])
        self.assertEqual(rc_h_zh, 0)
        self.assertIn("--metric", help_zh)

    def test_privacy_canaries_across_cost_and_calls_metrics(self) -> None:
        canaries = [
            "/Users/secret/private-proj",
            "SECRET_REPO_XYZ",
            "sess-secret-999",
            "PROMPT_SECRET_TOKEN",
        ]
        recs = [
            _make_record(
                day_str="2026-12-22",
                model='claude-<image>&"\'model',
                input_tok=4000,
                output_tok=1000,
                extra={
                    "project": canaries[0],
                    "repo": canaries[1],
                    "session_id": canaries[2],
                    "prompt": canaries[3],
                },
            )
        ]
        for metric in ("cost", "calls"):
            for as_json in (False, True):
                argv = ["heatmap", "--metric", metric, "--timezone", "UTC"]
                if as_json:
                    argv.append("--json")
                rc, out, err = _run_cli(
                    argv,
                    records_loader=lambda **_k: recs,
                    today=date(2026, 12, 23),
                )
                self.assertEqual(rc, 0, err)
                for canary in canaries:
                    self.assertNotIn(canary, out)
                if not as_json:
                    _assert_safe_svg(self, out)

    def test_windows_cp1252_stdio_safety(self) -> None:
        class _Cp1252Buffer(io.TextIOWrapper):
            def __init__(self) -> None:
                super().__init__(io.BytesIO(), encoding="cp1252", errors="strict", newline="\n")

            def text(self) -> str:
                self.flush()
                return self.buffer.getvalue().decode(self.encoding)

        env_patch = {k: v for k, v in os.environ.items() if k != "PYTHONIOENCODING"}
        with mock.patch.dict(os.environ, env_patch, clear=True):
            out_buf = _Cp1252Buffer()
            err_buf = _Cp1252Buffer()
            with contextlib.redirect_stdout(out_buf), contextlib.redirect_stderr(err_buf):
                rc = heatmap_cli.run_cli(
                    ["heatmap", "--demo", "--metric", "cost", "--lang", "zh", "--timezone", "UTC"],
                    today=date(2026, 12, 23),
                )
            self.assertEqual(rc, 0, err_buf.text())
            _assert_safe_svg(self, out_buf.text())
            self.assertIn("活跃", out_buf.text())

            out_err_buf = _Cp1252Buffer()
            err_err_buf = _Cp1252Buffer()
            with contextlib.redirect_stdout(out_err_buf), contextlib.redirect_stderr(err_err_buf):
                rc2 = heatmap_cli.run_cli(
                    ["heatmap", "--demo", "--metric", "invalid", "--lang", "zh"],
                )
            self.assertEqual(rc2, 2)
            self.assertIn("参数错误", err_err_buf.text())

    def test_calls_levels_diverge_from_tokens_levels(self) -> None:
        # Day A: 1 huge token call; Day B: 10 tiny token calls.
        recs = [
            _make_record(day_str="2026-12-21", input_tok=500_000, output_tok=0),
            *[
                _make_record(day_str="2026-12-22", input_tok=1_000, output_tok=0)
                for _ in range(10)
            ],
        ]
        anchor = date(2026, 12, 23)
        tok_data = heatmap_cli.build_heatmap(recs, weeks=4, metric="tokens", today=anchor, tz_name="UTC")
        call_data = heatmap_cli.build_heatmap(recs, weeks=4, metric="calls", today=anchor, tz_name="UTC")
        tok_by_day = {d["date"]: d["level"] for d in tok_data["days"]}
        call_by_day = {d["date"]: d["level"] for d in call_data["days"]}
        self.assertGreater(tok_by_day["2026-12-21"], tok_by_day["2026-12-22"])
        self.assertGreater(call_by_day["2026-12-22"], call_by_day["2026-12-21"])
        self.assertNotEqual(
            [d["level"] for d in tok_data["days"]],
            [d["level"] for d in call_data["days"]],
        )

    def test_single_day_gap_breaks_streak(self) -> None:
        # Only 2026-12-22 is missing -> longest streak must be 2, not 3.
        recs = [
            _make_record(day_str="2026-12-20", input_tok=1000, output_tok=0),
            _make_record(day_str="2026-12-21", input_tok=1000, output_tok=0),
            _make_record(day_str="2026-12-23", input_tok=1000, output_tok=0),
        ]
        data = heatmap_cli.build_heatmap(recs, weeks=4, today=date(2026, 12, 23), tz_name="UTC")
        self.assertEqual(data["totals"]["active_days"], 3)
        self.assertEqual(data["totals"]["current_streak_days"], 1)
        self.assertEqual(data["totals"]["longest_streak_days"], 2)

    def test_cost_includes_cache_and_thoughts_decimal_exactness(self) -> None:
        from decimal import Decimal

        rates = outcomes._reference_rates()
        recs = [
            _make_record(
                day_str="2026-12-21",
                source="claude",
                model="claude-sonnet-4.6",
                input_tok=100_000,
                output_tok=20_000,
                cache_read=200_000,
                cache_write=50_000,
            ),
            _make_record(
                day_str="2026-12-22",
                source="gemini",
                model="gemini-2.5-pro",
                input_tok=80_000,
                output_tok=10_000,
                cache_read=160_000,
                thoughts=40_000,
            ),
        ]
        million = Decimal(1_000_000)
        expected = Decimal(0)
        for rec in recs:
            parts, model_rates = outcomes._model_rates(rec, rates)
            assert parts is not None and model_rates
            expected += sum(
                (Decimal(int(p or 0)) * r for p, r in zip(parts, model_rates) if r is not None and p),
                Decimal(0),
            ) / million

        # Sanity: cache_read, cache_write, and thoughts must contribute non-zero cost.
        io_only = sum(
            (Decimal(int(rec["input"])) * rates[rec["model"]][0] + Decimal(int(rec["output"])) * rates[rec["model"]][1]) / million
            for rec in recs
        )
        self.assertGreater(expected, io_only)

        data = heatmap_cli.build_heatmap(recs, weeks=4, metric="cost", today=date(2026, 12, 23), tz_name="UTC")
        self.assertTrue(data["totals"]["cost_priced"])
        self.assertEqual(data["totals"]["unpriced_tokens"], 0)
        self.assertEqual(data["totals"]["total_cost_usd"], round(float(expected), 6))

    def test_same_day_mixed_peak_and_breakdown_honesty(self) -> None:
        anchor = date(2026, 12, 23)
        priced_model, _rates = _pick_priced_model()
        recs = [
            # Smaller priced-only day so 2026-12-22 is unambiguously the cost peak.
            _make_record(day_str="2026-12-21", source="claude", model=priced_model, input_tok=10_000, output_tok=2_000),
            # Peak day mixes priced + unpriced under the same tool ("claude").
            _make_record(day_str="2026-12-22", source="claude", model=priced_model, input_tok=200_000, output_tok=40_000),
            _make_record(day_str="2026-12-22", source="claude", model="mystery-unpriced-99", input_tok=10_000, output_tok=5_000),
        ]
        data = heatmap_cli.build_heatmap(recs, weeks=4, metric="cost", today=anchor, tz_name="UTC")
        self.assertTrue(data["totals"]["peak_cost_partial"])
        self.assertEqual(data["totals"]["peak_metric_day"], "2026-12-22")

        for lang, unpriced_label in (("en", "unpriced"), ("zh", "待定价")):
            svg = heatmap_cli.render_svg(data, theme="light", lang=lang)
            root = _assert_safe_svg(self, svg)
            texts = [el.text or "" for el in root.findall(f".//{SVG_NS}text")]
            # Peak note carries ~ prefix.
            peak_prefix = "Peak: 2026-12-22 · ~$" if lang == "en" else "峰值：2026-12-22 · ~$"
            self.assertTrue(any(t.startswith(peak_prefix) for t in texts), texts)

            # Row-level breakdown check: Claude Code is partially priced -> ~100.0%.
            claude_idx = texts.index("Claude Code")
            self.assertEqual(texts[claude_idx + 1], "~100.0%")
            # Unpriced model row shows unpriced/待定价 instead of 0.0%.
            mystery_idx = texts.index("mystery-unpriced-99")
            self.assertEqual(texts[mystery_idx + 1], unpriced_label)

    def test_demo_all_nine_sources_no_silent_fallback_and_default_baseline(self) -> None:
        from tokens_cli import sources as source_registry

        anchor = date(2026, 12, 23)
        self.assertEqual(set(source_registry.NAMES), set(heatmap_cli._SOURCE_LABELS_FALLBACK.keys()))

        # Default demo (None or ["auto"]) keeps exact original 3-source catalog.
        default_recs = heatmap_cli.build_demo_records(weeks=8, today=anchor, tz_name="UTC")
        auto_recs = heatmap_cli.build_demo_records(weeks=8, today=anchor, tz_name="UTC", sources=["auto"])
        self.assertEqual(default_recs, auto_recs)
        self.assertEqual({"claude", "codex", "gemini"}, {r["source"] for r in default_recs})

        # Unknown source must NEVER silently fall back to claude/codex/gemini.
        self.assertEqual([], heatmap_cli.build_demo_records(weeks=8, today=anchor, tz_name="UTC", sources=["bogus"]))

        with mock.patch.object(readers, "read_all", side_effect=AssertionError("must not read logs")):
            for src in source_registry.NAMES:
                with self.subTest(source=src):
                    rc1, out1, err1 = _run_cli(
                        ["heatmap", "--demo", "--source", src, "--weeks", "8", "--json", "--timezone", "UTC"],
                        today=anchor,
                    )
                    rc2, out2, err2 = _run_cli(
                        ["heatmap", "--demo", "--source", src, "--weeks", "8", "--json", "--timezone", "UTC"],
                        today=anchor,
                    )
                    self.assertEqual((0, 0), (rc1, rc2), err1 + err2)
                    self.assertEqual(out1, out2)
                    data = json.loads(out1)
                    self.assertTrue(data["demo"])
                    self.assertGreater(data["totals"]["requests"], 0)
                    self.assertGreater(data["totals"]["tokens"], 0)
                    self.assertTrue(data["totals"]["cost_priced"])
                    self.assertGreater(data["totals"]["cost_usd"], 0)
                    self.assertEqual(0, data["totals"]["unpriced_tokens"])
                    self.assertEqual([src], [t["source"] for t in data["top_tools"]])
                    self.assertEqual(source_registry.BY_NAME[src].label, data["top_tools"][0]["label"])

            # Verify ccr billing contract (fresh input + cache_read, no cache_write/thoughts) and SVG rendering.
            ccr_recs = heatmap_cli.build_demo_records(weeks=4, today=anchor, tz_name="UTC", sources=["ccr"])
            self.assertTrue(ccr_recs)
            self.assertEqual({"ccr"}, {r["source"] for r in ccr_recs})
            for rec in ccr_recs:
                self.assertEqual(rec["total"], rec["input"] + rec["output"] + rec["cache_read"] + rec["cache_write"])
                self.assertEqual(rec["total"], sum(rec["billing"]["parts"]))
                self.assertEqual(0, rec["billing"]["parts"][4])

            for metric in ("tokens", "cost", "calls"):
                rc_s, svg_s, err_s = _run_cli(
                    ["heatmap", "--demo", "--source", "ccr", "--metric", metric, "--weeks", "8", "--timezone", "UTC"],
                    today=anchor,
                )
                self.assertEqual(0, rc_s, err_s)
                _assert_safe_svg(self, svg_s)
                self.assertIn("Claude Code Router", svg_s)


if __name__ == "__main__":
    unittest.main()
