"""Tests for `tokens badge` (local, privacy-safe SVG badges)."""
from tests import _hermetic  # noqa: F401

import contextlib
from datetime import date
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import urllib.request
import xml.etree.ElementTree as ET

from tokens_cli import badge_cli, cli, config, outcomes, readers

SRC_DIR = Path(__file__).resolve().parents[1] / "src"
SVG_NS = "{http://www.w3.org/2000/svg}"
JSON_CONTRACT_PATH = (
    Path(__file__).resolve().parent / "fixtures" / "json_contracts" / "badge.json"
)


def _parse_svg(svg_text):
    root = ET.fromstring(svg_text)
    if root.tag != f"{SVG_NS}svg":
        raise AssertionError(f"Expected SVG root tag, got {root.tag}")
    return root


def _assert_safe_svg(
    testcase,
    svg_text,
    *,
    expected_rx=None,
    expected_palette=None,
    expect_auto=None,
):
    root = _parse_svg(svg_text)
    testcase.assertEqual("img", root.attrib.get("role"))
    testcase.assertTrue(root.attrib.get("aria-label"))
    title = root.find(f"{SVG_NS}title")
    testcase.assertIsNotNone(title)
    testcase.assertEqual(root.attrib.get("aria-label"), title.text)

    # Zero scripts, images, foreignObjects, gradients, filters, or external URLs.
    for forbidden in (
        "script",
        "image",
        "foreignObject",
        "linearGradient",
        "radialGradient",
        "filter",
    ):
        testcase.assertIsNone(root.find(f".//{SVG_NS}{forbidden}"), f"forbidden tag: {forbidden}")
    without_xmlns = svg_text.replace('xmlns="http://www.w3.org/2000/svg"', "")
    testcase.assertNotIn("http://", without_xmlns)
    testcase.assertNotIn("https://", without_xmlns)

    if expected_rx is not None:
        clip_rect = root.find(f".//{SVG_NS}clipPath/{SVG_NS}rect")
        testcase.assertIsNotNone(clip_rect)
        testcase.assertEqual(str(expected_rx), clip_rect.attrib.get("rx"))

    if expected_palette is not None:
        testcase.assertIn(expected_palette["label_bg"], svg_text.lower())
        testcase.assertIn(expected_palette["value_bg"], svg_text.lower())

    if expect_auto is True:
        style_el = root.find(f"{SVG_NS}style")
        testcase.assertIsNotNone(style_el)
        css = style_el.text or ""
        testcase.assertIn("@media (prefers-color-scheme: dark)", css)
        testcase.assertIn("--lbg:", css)
        testcase.assertIn("var(--lbg)", css)
    elif expect_auto is False:
        testcase.assertNotIn("@media (prefers-color-scheme: dark)", svg_text)
        testcase.assertIsNone(root.find(f"{SVG_NS}style"))
    return root


def _pick_priced_model():
    rates = outcomes._reference_rates()
    for model, rate_tuple in sorted(rates.items()):
        if (
            isinstance(rate_tuple, (tuple, list))
            and len(rate_tuple) >= 2
            and rate_tuple[0] is not None
            and rate_tuple[1] is not None
        ):
            return model, rate_tuple
    raise AssertionError("No priced model found in reference catalog")


def _make_record(
    *,
    day_str=None,
    ts=None,
    source="claude",
    model="unknown-unpriced-xyz",
    input_tok=1000,
    output_tok=500,
    cache_read=0,
    cache_write=0,
    total=None,
    canary=None,
):
    if total is None:
        total = input_tok + output_tok + cache_read + cache_write
    parts = [input_tok, output_tok, cache_read, cache_write, 0]
    while len(parts) < len(readers.BILLING_COMPONENTS):
        parts.append(0)
    parts = parts[:len(readers.BILLING_COMPONENTS)]
    rec = {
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
    if canary is not None:
        rec["project"] = f"/secret/path/{canary}"
        rec["cwd"] = f"/home/dev/{canary}"
        rec["session_id"] = f"sess-{canary}"
        rec["prompt"] = f"private prompt {canary}"
        rec["title"] = f"secret title {canary}"
    return rec


class BadgeCliTests(unittest.TestCase):
    def setUp(self):
        self._orig_tz = config.TZ

    def tearDown(self):
        config.TZ = self._orig_tz

    def _run(self, argv, *, records_loader=None, today=None):
        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch.object(
                urllib.request,
                "urlopen",
                side_effect=AssertionError("network call forbidden"),
            ),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            rc = badge_cli.run_cli(
                argv,
                records_loader=records_loader,
                today=today,
            )
        return rc, out.getvalue(), err.getvalue()

    def test_fast_path_detection(self):
        self.assertTrue(cli._is_badge_argv(["badge"]))
        self.assertTrue(cli._is_badge_argv(["badge", "--demo"]))
        self.assertTrue(cli._is_badge_argv(["--metric", "cost", "badge"]))
        self.assertTrue(cli._is_badge_argv(["--label", "foo", "badge"]))
        self.assertFalse(cli._is_badge_argv(["diff", "--label", "badge"]))
        self.assertFalse(cli._is_badge_argv(["day", "--since", "7d"]))
        self.assertIn("badge", cli.RANGES)
        self.assertEqual(".badge_cli", cli._LAZY_MODULES["badge_cli"])

    def test_demo_all_metrics_periods_styles_themes(self):
        for metric in badge_cli.VALID_METRICS:
            for period in badge_cli.VALID_PERIODS:
                for style in badge_cli.VALID_STYLES:
                    for theme in badge_cli.VALID_THEMES:
                        with self.subTest(
                            metric=metric, period=period, style=style, theme=theme
                        ):
                            with mock.patch.object(
                                readers,
                                "read_all",
                                side_effect=AssertionError("demo must not scan logs"),
                            ):
                                rc, out, err = self._run([
                                    "badge",
                                    "--demo",
                                    "--metric", metric,
                                    "--period", period,
                                    "--style", style,
                                    "--theme", theme,
                                ])
                            self.assertEqual(0, rc, err)
                            self.assertEqual("", err)
                            palette = None
                            if theme != "auto":
                                palette = (
                                    badge_cli.GLASS_PALETTES[theme]
                                    if style == "glass"
                                    else badge_cli.PALETTES[theme]
                                )
                            root = _assert_safe_svg(
                                self,
                                out,
                                expected_rx=badge_cli.STYLE_RX[style],
                                expected_palette=palette,
                                expect_auto=(theme == "auto"),
                            )
                            if style == "glass":
                                lines = root.findall(f".//{SVG_NS}line")
                                self.assertGreaterEqual(len(lines), 3)
                                self.assertTrue(
                                    any(ln.attrib.get("stroke-linecap") == "round" for ln in lines)
                                )
                                self.assertIn("tabular-nums", out)

    def test_demo_deterministic_and_localized(self):
        rc1, out1, err1 = self._run(["badge", "--demo", "--metric", "tokens", "--period", "month"])
        rc2, out2, err2 = self._run(["badge", "--demo", "--metric", "tokens", "--period", "month"])
        self.assertEqual((0, 0), (rc1, rc2))
        self.assertEqual("", err1 + err2)
        self.assertEqual(out1, out2)
        self.assertIn("124.8M", out1)

        rc_cost, out_cost, _ = self._run(["badge", "--demo", "--metric", "cost", "--period", "month"])
        self.assertEqual(0, rc_cost)
        self.assertIn("$40.30", out_cost)

        rc_cache, out_cache, _ = self._run(["badge", "--demo", "--metric", "cache", "--period", "month"])
        self.assertEqual(0, rc_cache)
        self.assertIn("84%", out_cache)

        rc_en, out_en, _ = self._run(["badge", "--demo", "--metric", "streak", "--lang", "en"])
        rc_zh, out_zh, _ = self._run(["badge", "--demo", "--metric", "streak", "--lang", "zh"])
        self.assertEqual((0, 0), (rc_en, rc_zh))
        self.assertIn("18d", out_en)
        self.assertIn("18 天", out_zh)
        self.assertIn("连续编码", out_zh)

    def test_custom_label_xml_escaping_and_cjk_width(self):
        special_label = 'AI <tokens> & "cost" \'live\''
        rc, out, err = self._run([
            "badge", "--demo", "--label", special_label, "--style", "pill", "--theme", "light",
        ])
        self.assertEqual(0, rc, err)
        root = _assert_safe_svg(self, out, expected_rx=10, expected_palette=badge_cli.PALETTES["light"])
        self.assertIn("&lt;tokens&gt;", out)
        self.assertIn("&amp;", out)
        self.assertIn("&quot;cost&quot;", out)
        self.assertIn("&apos;live&apos;", out)
        self.assertIn(special_label, root.attrib["aria-label"])

        cjk_label = "人工智能编程累计用量"
        ascii_label = "tokens"
        rc_cjk, out_cjk, _ = self._run(["badge", "--demo", "--label", cjk_label])
        rc_asc, out_asc, _ = self._run(["badge", "--demo", "--label", ascii_label])
        self.assertEqual((0, 0), (rc_cjk, rc_asc))
        w_cjk = int(_assert_safe_svg(self, out_cjk).attrib["width"])
        w_asc = int(_assert_safe_svg(self, out_asc).attrib["width"])
        self.assertGreater(w_cjk, w_asc + 60)

        # Verify CJK text is wider than its narrow ASCII character count * 6px.
        label_w, _value_w, total_w, _height = badge_cli.badge_dimensions(cjk_label, "124.8M")
        self.assertGreater(label_w, len(cjk_label) * 11)
        self.assertEqual(w_cjk, total_w)

    def test_output_file_atomic_write_and_stdout_dash(self):
        with tempfile.TemporaryDirectory() as tmp:
            out_file = Path(tmp) / "nested" / "badges" / "tokens.svg"
            rc, out, err = self._run([
                "badge", "--demo", "--output", str(out_file),
            ])
            self.assertEqual(0, rc, err)
            self.assertEqual("", out)
            self.assertEqual("", err)
            content = out_file.read_text(encoding="utf-8")
            _assert_safe_svg(self, content)
            # No leftover temp files.
            leftovers = [p.name for p in out_file.parent.iterdir() if p.name != out_file.name]
            self.assertEqual([], leftovers)

            # Directory target fails cleanly with exit 1.
            rc_dir, _out_dir, err_dir = self._run([
                "badge", "--demo", "--output", str(tmp),
            ])
            self.assertEqual(1, rc_dir)
            self.assertTrue(err_dir.strip())

        rc_dash, out_dash, err_dash = self._run(["badge", "--demo", "--output", "-"])
        self.assertEqual(0, rc_dash, err_dash)
        _assert_safe_svg(self, out_dash)

    def test_json_contract_and_no_raw_svg(self):
        contract = json.loads(JSON_CONTRACT_PATH.read_text(encoding="utf-8"))
        rc, out, err = self._run(["badge", "--demo", "--metric", "tokens", "--json"])
        self.assertEqual(0, rc, err)
        self.assertNotIn("<svg", out)
        payload = json.loads(out)
        self.assertEqual(set(contract.keys()), set(payload.keys()))
        self.assertEqual(1, payload["schema"])
        self.assertEqual("tokens", payload["metric"])
        self.assertEqual("month", payload["period"])
        self.assertEqual("flat", payload["style"])
        self.assertEqual("dark", payload["theme"])
        self.assertTrue(payload["demo"])
        self.assertEqual(0, payload["unpriced_tokens"])
        self.assertIsInstance(payload["width"], int)
        self.assertIsInstance(payload["height"], int)
        self.assertEqual(20, payload["height"])

    def test_unpriced_cost_honesty_and_zero_requests(self):
        today = date(2026, 12, 23)
        unpriced = [_make_record(day_str="2026-12-23", model="custom-unpriced-v99", input_tok=5000, output_tok=1000)]

        # EN: all tokens unpriced with requests > 0 => "unpriced", raw=None
        rc, out_en, err = self._run(
            ["badge", "--metric", "cost", "--lang", "en", "--json"],
            records_loader=lambda **kw: unpriced,
            today=today,
        )
        self.assertEqual(0, rc, err)
        meta_en = json.loads(out_en)
        self.assertEqual("unpriced", meta_en["value"])
        self.assertIsNone(meta_en["raw"])
        self.assertEqual(6000, meta_en["unpriced_tokens"])
        self.assertNotEqual("$0.00", meta_en["value"])

        # ZH: all tokens unpriced with requests > 0 => "待定价"
        rc_zh, out_zh, _ = self._run(
            ["badge", "--metric", "cost", "--lang", "zh"],
            records_loader=lambda **kw: unpriced,
            today=today,
        )
        self.assertEqual(0, rc_zh)
        self.assertIn("待定价", out_zh)
        self.assertNotIn("$0.00", out_zh)

        # Zero requests => $0.00
        rc_zero, out_zero, _ = self._run(
            ["badge", "--metric", "cost", "--json"],
            records_loader=lambda **kw: [],
            today=today,
        )
        self.assertEqual(0, rc_zero)
        meta_zero = json.loads(out_zero)
        self.assertEqual("$0.00", meta_zero["value"])
        self.assertEqual(0.0, meta_zero["raw"])
        self.assertEqual(0, meta_zero["unpriced_tokens"])

    def test_priced_cost_and_mixed_unpriced_tokens(self):
        model, rates = _pick_priced_model()
        today = date(2026, 12, 23)
        records = [
            _make_record(day_str="2026-12-23", model=model, input_tok=1_000_000, output_tok=1_000_000),
            _make_record(day_str="2026-12-23", model="unknown-unpriced-xyz", input_tok=250, output_tok=50),
        ]
        expected_usd = float(rates[0] + rates[1])
        rc, out, err = self._run(
            ["badge", "--metric", "cost", "--json"],
            records_loader=lambda **kw: records,
            today=today,
        )
        self.assertEqual(0, rc, err)
        meta = json.loads(out)
        self.assertAlmostEqual(expected_usd, meta["raw"], places=4)
        self.assertEqual(300, meta["unpriced_tokens"])
        self.assertTrue(meta["value"].startswith("$"))

    def test_cache_metric_and_zero_denom(self):
        today = date(2026, 12, 23)
        rc_empty, out_empty, _ = self._run(
            ["badge", "--metric", "cache", "--json"],
            records_loader=lambda **kw: [],
            today=today,
        )
        self.assertEqual(0, rc_empty)
        meta_empty = json.loads(out_empty)
        self.assertEqual("—", meta_empty["value"])
        self.assertIsNone(meta_empty["raw"])

        records = [
            _make_record(day_str="2026-12-23", input_tok=100, cache_read=800, cache_write=100, output_tok=50),
        ]
        rc, out, _ = self._run(
            ["badge", "--metric", "cache", "--json"],
            records_loader=lambda **kw: records,
            today=today,
        )
        self.assertEqual(0, rc)
        meta = json.loads(out)
        self.assertEqual("80%", meta["value"])
        self.assertAlmostEqual(0.8, meta["raw"], places=4)

    def test_streak_metric_today_yesterday_and_broken(self):
        today = date(2026, 12, 23)
        # 5 consecutive days ending today (including > 30 day check via 35 days).
        records_35 = [
            _make_record(day_str=date.fromordinal(today.toordinal() - i).isoformat(), input_tok=10, output_tok=5)
            for i in range(35)
        ]
        rc, out, _ = self._run(
            ["badge", "--metric", "streak", "--period", "month", "--json"],
            records_loader=lambda **kw: records_35,
            today=today,
        )
        self.assertEqual(0, rc)
        meta = json.loads(out)
        self.assertEqual(35, meta["raw"])
        self.assertEqual("35d", meta["value"])

        # Ending yesterday still counts.
        records_yest = [
            _make_record(day_str="2026-12-22", input_tok=10, output_tok=5),
            _make_record(day_str="2026-12-21", input_tok=10, output_tok=5),
            _make_record(day_str="2026-12-19", input_tok=10, output_tok=5),
        ]
        rc_y, out_y, _ = self._run(
            ["badge", "--metric", "streak", "--json"],
            records_loader=lambda **kw: records_yest,
            today=today,
        )
        self.assertEqual(0, rc_y)
        self.assertEqual(2, json.loads(out_y)["raw"])

        # Gap of 2 days breaks streak to 0.
        records_broken = [_make_record(day_str="2026-12-20", input_tok=10, output_tok=5)]
        rc_b, out_b, _ = self._run(
            ["badge", "--metric", "streak", "--json"],
            records_loader=lambda **kw: records_broken,
            today=today,
        )
        self.assertEqual(0, rc_b)
        self.assertEqual(0, json.loads(out_b)["raw"])

    def test_period_and_source_filtering(self):
        today = date(2026, 12, 23)
        records = [
            _make_record(day_str="2026-12-23", source="claude", input_tok=100, output_tok=0),
            _make_record(day_str="2026-12-20", source="codex", input_tok=200, output_tok=0),
            _make_record(day_str="2026-12-01", source="claude", input_tok=400, output_tok=0),
            _make_record(day_str="2026-10-01", source="claude", input_tok=800, output_tok=0),
        ]
        for period, expected in (("day", 100), ("week", 300), ("month", 700), ("all", 1500)):
            with self.subTest(period=period):
                rc, out, _ = self._run(
                    ["badge", "--metric", "tokens", "--period", period, "--json"],
                    records_loader=lambda **kw: records,
                    today=today,
                )
                self.assertEqual(0, rc)
                self.assertEqual(expected, json.loads(out)["raw"])

        rc_src, out_src, _ = self._run(
            ["badge", "--metric", "tokens", "--period", "all", "--source", "codex", "--json"],
            records_loader=lambda **kw: records,
            today=today,
        )
        self.assertEqual(0, rc_src)
        self.assertEqual(200, json.loads(out_src)["raw"])

    def test_timezone_honored(self):
        # 2026-12-22T20:00:00Z is 2026-12-22 in UTC, 2026-12-23 in Asia/Shanghai!
        records = [_make_record(ts="2026-12-22T20:00:00Z", input_tok=500, output_tok=0)]
        today = date(2026, 12, 23)

        rc_utc, out_utc, _ = self._run(
            ["badge", "--metric", "tokens", "--period", "day", "--timezone", "UTC", "--json"],
            records_loader=lambda **kw: records,
            today=today,
        )
        rc_sh, out_sh, _ = self._run(
            ["badge", "--metric", "tokens", "--period", "day", "--timezone", "Asia/Shanghai", "--json"],
            records_loader=lambda **kw: records,
            today=today,
        )
        self.assertEqual((0, 0), (rc_utc, rc_sh))
        self.assertEqual(0, json.loads(out_utc)["raw"])
        self.assertEqual(500, json.loads(out_sh)["raw"])

    def test_privacy_canary_never_leaks(self):
        canary = "CANARY_BADGE_9f8e7d6c5b4a"
        today = date(2026, 12, 23)
        records = [
            _make_record(day_str="2026-12-23", source="claude", input_tok=1200, output_tok=300, canary=canary),
        ]
        for metric in badge_cli.VALID_METRICS:
            rc_svg, svg_out, _ = self._run(
                ["badge", "--metric", metric],
                records_loader=lambda **kw: records,
                today=today,
            )
            rc_json, json_out, _ = self._run(
                ["badge", "--metric", metric, "--json"],
                records_loader=lambda **kw: records,
                today=today,
            )
            self.assertEqual((0, 0), (rc_svg, rc_json))
            self.assertNotIn(canary, svg_out)
            self.assertNotIn(canary, json_out)
            self.assertNotIn("/secret/path/", svg_out)
            self.assertNotIn("/secret/path/", json_out)
            self.assertNotIn("sess-", json_out)

    def test_token_formatting_boundaries(self):
        self.assertEqual("0", badge_cli._format_tokens(0))
        self.assertEqual("950", badge_cli._format_tokens(950))
        self.assertEqual("1.0K", badge_cli._format_tokens(1_000))
        self.assertEqual("892.4K", badge_cli._format_tokens(892_400))
        self.assertEqual("1.0M", badge_cli._format_tokens(999_999))
        self.assertEqual("124.8M", badge_cli._format_tokens(124_800_000))
        self.assertEqual("1.0B", badge_cli._format_tokens(999_999_999))
        self.assertEqual("2.3B", badge_cli._format_tokens(2_300_000_000))

    def test_validation_errors_single_line_exit_2_en_and_zh(self):
        bad_cases = [
            ["badge", "--metric", "bogus"],
            ["badge", "--period", "decade"],
            ["badge", "--style", "neon"],
            ["badge", "--theme", "rainbow"],
            ["badge", "--source", "not-a-tool"],
            ["badge", "--lang", "fr"],
            ["badge", "--timezone", "Mars/Olympus"],
            ["badge", "--label", ""],
            ["badge", "--label", "   "],
            ["badge", "--label", "bad\nlabel"],
            ["badge", "--output", ""],
            ["badge", "--output", "   "],
            ["badge", "--output", "bad\npath.svg"],
            ["badge", "--output", "trailing/"],
            ["badge", "--metric"],
            ["badge", "--unknown-flag"],
        ]
        for argv in bad_cases:
            with self.subTest(lang="en", argv=argv):
                rc, out, err = self._run(argv)
                self.assertEqual(2, rc, f"{argv}: rc={rc} err={err!r}")
                self.assertEqual("", out)
                lines = [ln for ln in err.splitlines() if ln.strip()]
                self.assertEqual(1, len(lines), err)

        zh_cases = [
            ["badge", "--metric", "bogus", "--lang", "zh"],
            ["badge", "--period", "decade", "--lang", "zh"],
            ["badge", "--style", "neon", "--lang", "zh"],
            ["badge", "--theme", "rainbow", "--lang", "zh"],
            ["badge", "--label", "bad\x00label", "--lang", "zh"],
            ["badge", "--output", "bad\tpath.svg", "--lang", "zh"],
            ["badge", "--timezone", "Mars/Olympus", "--lang", "zh"],
            ["badge", "--unknown-flag", "--lang", "zh"],
        ]
        for argv in zh_cases:
            with self.subTest(lang="zh", argv=argv):
                rc, out, err = self._run(argv)
                self.assertEqual(2, rc, f"{argv}: rc={rc} err={err!r}")
                self.assertEqual("", out)
                lines = [ln for ln in err.splitlines() if ln.strip()]
                self.assertEqual(1, len(lines), err)
                self.assertTrue(lines[0].startswith("参数错误："), err)

        # Confirm invalid --style and --theme messages list glass and auto.
        for lang_args in ([], ["--lang", "zh"]):
            rc_s, _out_s, err_s = self._run(["badge", "--style", "neon"] + lang_args)
            rc_t, _out_t, err_t = self._run(["badge", "--theme", "rainbow"] + lang_args)
            self.assertEqual((2, 2), (rc_s, rc_t))
            self.assertIn("glass", err_s)
            self.assertIn("auto", err_t)

    def test_glass_style_and_auto_theme_contracts(self):
        # Byte-for-byte backward compatibility for default flat + dark.
        expected_default = (
            '<svg xmlns="http://www.w3.org/2000/svg" width="127" height="20" '
            'viewBox="0 0 127 20" role="img" aria-label="AI tokens: 124.8M">'
            '<title>AI tokens: 124.8M</title>'
            '<clipPath id="r"><rect width="127" height="20" rx="4" fill="#fff"/></clipPath>'
            '<g clip-path="url(#r)"><rect width="70" height="20" fill="#1c1c1e"/>'
            '<rect x="70" width="57" height="20" fill="#0a84ff"/></g>'
            '<rect x="0.25" y="0.25" width="126.50" height="19.50" rx="4" '
            'fill="none" stroke="#3a3a3c" stroke-width="0.5"/>'
            '<g text-anchor="middle" font-family="Verdana, Geneva, &quot;DejaVu Sans&quot;, '
            '&quot;PingFang SC&quot;, &quot;Hiragino Sans GB&quot;, &quot;Microsoft YaHei&quot;, '
            'sans-serif" font-size="11" font-weight="500">'
            '<text x="35.0" y="14" fill="#f5f5f7">AI tokens</text>'
            '<text x="98.5" y="14" fill="#ffffff">124.8M</text></g></svg>\n'
        )
        rc_def, out_def, err_def = self._run(["badge", "--demo"])
        self.assertEqual(0, rc_def, err_def)
        self.assertEqual(expected_default, out_def)

        # Glass + explicit dark/light contain direct palette colors, zero @media.
        for theme in ("dark", "light"):
            svg, w, h = badge_cli.render_svg("AI tokens", "124.8M", style="glass", theme=theme)
            self.assertEqual((127, 20), (w, h))
            root = _assert_safe_svg(
                self,
                svg,
                expected_rx=10,
                expected_palette=badge_cli.GLASS_PALETTES[theme],
                expect_auto=False,
            )
            spec_lines = [
                ln for ln in root.findall(f".//{SVG_NS}line")
                if ln.attrib.get("stroke-linecap") == "round"
            ]
            self.assertEqual(2, len(spec_lines))
            self.assertIn("tabular-nums", svg)

        # Auto theme across all 3 styles embeds both light and dark palettes.
        for style in badge_cli.VALID_STYLES:
            with self.subTest(style=style):
                svg, _w, _h = badge_cli.render_svg("AI tokens", "124.8M", style=style, theme="auto")
                _assert_safe_svg(
                    self,
                    svg,
                    expected_rx=badge_cli.STYLE_RX[style],
                    expect_auto=True,
                )
                palettes = badge_cli.GLASS_PALETTES if style == "glass" else badge_cli.PALETTES
                for mode in ("light", "dark"):
                    self.assertIn(palettes[mode]["label_bg"], svg.lower())
                    self.assertIn(palettes[mode]["value_bg"], svg.lower())

        # Narrowest possible glass badge stays geometrically valid.
        narrow_svg, narrow_w, _h = badge_cli.render_svg("a", "1", style="glass", theme="auto")
        narrow_root = _assert_safe_svg(self, narrow_svg, expected_rx=10, expect_auto=True)
        self.assertGreaterEqual(narrow_w, badge_cli.MIN_SEGMENT_WIDTH * 2)
        for ln in narrow_root.findall(f".//{SVG_NS}line"):
            if ln.attrib.get("stroke-linecap") == "round":
                self.assertLess(float(ln.attrib["x1"]), float(ln.attrib["x2"]))

        # JSON contract preserves exact keys/types with style=glass, theme=auto.
        contract = json.loads(JSON_CONTRACT_PATH.read_text(encoding="utf-8"))
        rc_j, out_j, err_j = self._run([
            "badge", "--demo", "--style", "glass", "--theme", "auto", "--json",
        ])
        self.assertEqual(0, rc_j, err_j)
        payload = json.loads(out_j)
        self.assertEqual(set(contract.keys()), set(payload.keys()))
        self.assertEqual("glass", payload["style"])
        self.assertEqual("auto", payload["theme"])
        self.assertNotIn("<svg", out_j)

    def test_help_en_and_zh(self):
        rc_en, out_en, err_en = self._run(["badge", "--help"])
        self.assertEqual(0, rc_en, err_en)
        self.assertIn("--metric", out_en)
        self.assertIn("--demo", out_en)
        self.assertIn("glass", out_en)
        self.assertIn("auto", out_en)

        rc_zh, out_zh, err_zh = self._run(["badge", "--help", "--lang", "zh"])
        self.assertEqual(0, rc_zh, err_zh)
        self.assertIn("示例", out_zh)
        self.assertIn("徽章", out_zh)
        self.assertIn("glass", out_zh)
        self.assertIn("auto", out_zh)

    def test_cp1252_zh_output_help_and_error(self):
        # Default Windows pipe (no PYTHONIOENCODING) switches to UTF-8 so ZH text works.
        cases = [
            (["tokens", "badge", "--demo", "--lang", "zh", "--metric", "streak"], 0, "18 天", ""),
            (["tokens", "badge", "--demo", "--lang", "zh", "--metric", "streak", "--style", "glass", "--theme", "auto"], 0, "18 天", ""),
            (["tokens", "badge", "--demo", "--lang", "zh", "--metric", "streak", "--json"], 0, "连续编码", ""),
            (["tokens", "badge", "--lang", "zh", "--help"], 0, "示例", ""),
            (["tokens", "badge", "--metric", "bogus", "--lang", "zh"], 2, "", "参数错误："),
        ]
        for argv, expected_rc, out_needle, err_needle in cases:
            with self.subTest(argv=argv, override=""), io.BytesIO() as out_raw, io.BytesIO() as err_raw:
                with io.TextIOWrapper(out_raw, encoding="cp1252") as out_stream, \
                        io.TextIOWrapper(err_raw, encoding="cp1252") as err_stream, \
                        mock.patch.object(sys, "platform", "win32"), \
                        mock.patch.object(sys, "argv", argv), \
                        mock.patch.object(sys, "stdout", out_stream), \
                        mock.patch.object(sys, "stderr", err_stream), \
                        mock.patch.dict(os.environ, {"PYTHONIOENCODING": ""}):
                    rc = cli.main()
                    out_stream.flush()
                    err_stream.flush()
                    self.assertEqual(expected_rc, rc)
                    out_text = out_raw.getvalue().decode("utf-8")
                    err_text = err_raw.getvalue().decode("utf-8")
                    if out_needle:
                        self.assertIn(out_needle, out_text)
                    if err_needle:
                        self.assertIn(err_needle, err_text)
                    self.assertEqual("utf-8", out_stream.encoding)
                    self.assertEqual("utf-8", err_stream.encoding)

        # Explicit PYTHONIOENCODING must be honored (never overridden to UTF-8).
        with io.BytesIO() as out_raw, io.BytesIO() as err_raw:
            with io.TextIOWrapper(out_raw, encoding="cp1252") as out_stream, \
                    io.TextIOWrapper(err_raw, encoding="cp1252") as err_stream, \
                    mock.patch.object(sys, "platform", "win32"), \
                    mock.patch.object(sys, "argv", ["tokens", "badge", "--demo", "--lang", "en", "--metric", "streak"]), \
                    mock.patch.object(sys, "stdout", out_stream), \
                    mock.patch.object(sys, "stderr", err_stream), \
                    mock.patch.dict(os.environ, {"PYTHONIOENCODING": "cp1252"}):
                rc = cli.main()
                out_stream.flush()
                err_stream.flush()
                self.assertEqual(0, rc)
                self.assertEqual("cp1252", out_stream.encoding)
                self.assertEqual("cp1252", err_stream.encoding)
                self.assertIn("18d", out_raw.getvalue().decode("cp1252"))

    def test_subprocess_cli_dispatch_and_demo(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = os.environ.copy()
            env["HOME"] = tmp
            env["USERPROFILE"] = tmp
            env["PYTHONPATH"] = str(SRC_DIR)
            proc = subprocess.run(
                [sys.executable, "-m", "tokens_cli", "badge", "--demo", "--style", "pill", "--theme", "light"],
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=30,
            )
            self.assertEqual(0, proc.returncode, proc.stderr)
            self.assertEqual("", proc.stderr)
            _assert_safe_svg(
                self,
                proc.stdout,
                expected_rx=10,
                expected_palette=badge_cli.PALETTES["light"],
            )


            proc_glass = subprocess.run(
                [sys.executable, "-m", "tokens_cli", "badge", "--demo", "--style", "glass", "--theme", "auto"],
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=30,
            )
            self.assertEqual(0, proc_glass.returncode, proc_glass.stderr)
            self.assertEqual("", proc_glass.stderr)
            _assert_safe_svg(
                self,
                proc_glass.stdout,
                expected_rx=10,
                expect_auto=True,
            )

    def test_demo_source_all_nine_sources_and_static_default_preserved(self):
        from tokens_cli import sources as source_registry

        anchor = date(2026, 12, 23)
        contract = json.loads(JSON_CONTRACT_PATH.read_text(encoding="utf-8"))

        with mock.patch.object(readers, "read_all", side_effect=AssertionError("demo must not scan logs")):
            # --demo --source auto keeps the exact static default values.
            rc_auto, out_auto, err_auto = self._run(
                ["badge", "--demo", "--source", "auto", "--metric", "tokens", "--period", "month", "--json"],
                today=anchor,
            )
            self.assertEqual(0, rc_auto, err_auto)
            self.assertEqual(124_800_000, json.loads(out_auto)["raw"])

            by_source_cost = {}
            for src in source_registry.NAMES:
                for metric in badge_cli.VALID_METRICS:
                    with self.subTest(source=src, metric=metric):
                        rc1, out1, err1 = self._run(
                            [
                                "badge", "--demo", "--source", src,
                                "--metric", metric, "--period", "month",
                                "--timezone", "UTC", "--json",
                            ],
                            today=anchor,
                        )
                        rc2, out2, err2 = self._run(
                            [
                                "badge", "--demo", "--source", src,
                                "--metric", metric, "--period", "month",
                                "--timezone", "UTC", "--json",
                            ],
                            today=anchor,
                        )
                        self.assertEqual((0, 0), (rc1, rc2), err1 + err2)
                        self.assertEqual(out1, out2)
                        meta = json.loads(out1)
                        self.assertEqual(set(contract.keys()), set(meta.keys()))
                        self.assertTrue(meta["demo"])
                        self.assertEqual(0, meta["unpriced_tokens"])
                        self.assertIsNotNone(meta["raw"])
                        self.assertGreater(meta["raw"], 0)
                        if metric == "cost":
                            self.assertTrue(meta["value"].startswith("$"))
                            by_source_cost[src] = meta["raw"]

            # Source filtering genuinely differentiates sources rather than returning static demo values.
            self.assertNotEqual(by_source_cost["ccr"], by_source_cost["claude"])
            self.assertNotEqual(by_source_cost["ccr"], float(badge_cli.DEMO_VALUES["cost"]["month"]))

            # SVG renders cleanly for ccr under Asia/Shanghai as well.
            rc_svg, svg_out, err_svg = self._run(
                [
                    "badge", "--demo", "--source", "ccr",
                    "--metric", "cost", "--style", "glass", "--theme", "auto",
                    "--timezone", "Asia/Shanghai",
                ],
                today=anchor,
            )
            self.assertEqual(0, rc_svg, err_svg)
            _assert_safe_svg(self, svg_out, expected_rx=10, expect_auto=True)

    def test_demo_source_isolated_from_local_pricing_overrides_and_catalog(self):
        from tokens_cli import pricing_catalog, pricing_overrides

        anchor = date(2026, 12, 23)

        # 1. Zero calls to local pricing overrides/catalog disk helpers in --demo mode.
        with mock.patch.object(
            pricing_overrides, "override_file_signature",
            side_effect=AssertionError("demo must not probe pricing-overrides-v1.json"),
        ), mock.patch.object(
            pricing_overrides, "to_decimal_rates",
            side_effect=AssertionError("demo must not read pricing-overrides-v1.json"),
        ), mock.patch.object(
            pricing_catalog, "catalog_cache_path",
            side_effect=AssertionError("demo must not probe pricing-catalog-v1.json"),
        ), mock.patch.object(
            pricing_catalog, "load_catalog",
            side_effect=AssertionError("demo must not read pricing-catalog-v1.json"),
        ):
            rc_c, out_c, err_c = self._run(
                ["badge", "--demo", "--source", "ccr", "--metric", "cost", "--timezone", "UTC", "--json"],
                today=anchor,
            )
            rc_t, out_t, err_t = self._run(
                ["badge", "--demo", "--source", "ccr", "--metric", "tokens", "--timezone", "UTC", "--json"],
                today=anchor,
            )
        self.assertEqual((0, 0), (rc_c, rc_t), err_c + err_t)
        baseline_cost = json.loads(out_c)
        baseline_tok = json.loads(out_t)
        self.assertEqual(0, baseline_cost["unpriced_tokens"])
        self.assertEqual(0, baseline_tok["unpriced_tokens"])

        # 2. Planted poisoned overrides ($999 full override & partial None cache_read) and
        #    poisoned catalog cache must have zero effect on --demo --source ccr.
        with tempfile.TemporaryDirectory() as tmp:
            ov_path = Path(tmp) / "pricing-overrides-v1.json"
            cat_path = Path(tmp) / "pricing-catalog-v1.json"
            cat_path.write_text(
                json.dumps({
                    "schema": pricing_catalog.CATALOG_SCHEMA,
                    "updated_at": "2026-12-23T00:00:00Z",
                    "sources": ["poison"],
                    "prices": {
                        "glm-5.4": {
                            "vendor": "poison",
                            "rates": ["999", "999", "999", "999", "999"],
                            "catalog": "poison",
                            "catalog_label": "Poison",
                            "date": "2026-12-23",
                            "tier": "Poison",
                        },
                    },
                }),
                encoding="utf-8",
            )
            with mock.patch.dict(os.environ, {pricing_overrides.ENV_OVERRIDES_FILE: str(ov_path)}), \
                 mock.patch.object(pricing_catalog, "catalog_cache_path", return_value=str(cat_path)):
                try:
                    # 2a. Full $999 override
                    pricing_overrides.set_override(
                        "glm-5.4", input_rate=999, output_rate=999, cache_read=999, cache_write=999,
                    )
                    outcomes._reference_rates._catalog_sig = None
                    rc1, o1, e1 = self._run(
                        ["badge", "--demo", "--source", "ccr", "--metric", "cost", "--timezone", "UTC", "--json"],
                        today=anchor,
                    )
                    self.assertEqual(0, rc1, e1)
                    self.assertEqual(baseline_cost, json.loads(o1))

                    # 2b. Partial override with missing cache_read (None)
                    pricing_overrides.set_override("glm-5.4", input_rate=1.0, output_rate=2.0)
                    outcomes._reference_rates._catalog_sig = None
                    rc2, o2, e2 = self._run(
                        ["badge", "--demo", "--source", "ccr", "--metric", "cost", "--timezone", "UTC", "--json"],
                        today=anchor,
                    )
                    rc3, o3, e3 = self._run(
                        ["badge", "--demo", "--source", "ccr", "--metric", "tokens", "--timezone", "UTC", "--json"],
                        today=anchor,
                    )
                    self.assertEqual((0, 0), (rc2, rc3), e2 + e3)
                    self.assertEqual(baseline_cost, json.loads(o2))
                    self.assertEqual(baseline_tok, json.loads(o3))
                finally:
                    outcomes._reference_rates._catalog_sig = None


if __name__ == "__main__":
    unittest.main()
