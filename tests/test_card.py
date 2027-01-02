from tests import _hermetic  # noqa: F401

from contextlib import redirect_stderr, redirect_stdout
from datetime import date, datetime, timezone
from decimal import Decimal
import io
import os
from pathlib import Path
import re
import tempfile
import unittest
from unittest import mock
import xml.etree.ElementTree as ET

from tokens_cli import card, cli, config


def _record(
    day,
    *,
    source="claude",
    model="claude-opus-5.5",
    inp=100_000,
    out=20_000,
    cache_read=1_000_000,
    cache_write=10_000,
    thoughts=0,
    session="secret-session-id-9f8e7d",
    cwd="/synthetic/secret-project-name",
    extra=None,
):
    parts = [inp, out, cache_read, cache_write, thoughts]
    total = sum(parts)
    rec = {
        "source": source,
        "ts": f"{day}T12:00:00+00:00",
        "date": day,
        "model": model,
        "input": inp,
        "output": out,
        "cache_read": cache_read,
        "cache_write": cache_write,
        "total": total,
        "session": session,
        "cwd": cwd,
        "billing": {
            "v": 1,
            "present": {
                "input": True,
                "output": True,
                "cache_read": True,
                "cache_write": True,
                "thoughts": bool(thoughts),
            },
            "raw": {
                "input": inp,
                "output": out,
                "cache_read": cache_read,
                "cache_write": cache_write,
                "thoughts": thoughts,
            },
            "parts": parts,
            "uncertain": False,
            "reasons": [],
        },
    }
    if thoughts:
        rec["thoughts"] = thoughts
    if extra:
        rec.update(extra)
    return rec


def _strip_svg_xmlns(svg_text):
    return svg_text.replace('xmlns="http://www.w3.org/2000/svg"', "")


class CardTests(unittest.TestCase):
    def test_valid_xml_and_dimensions_and_zero_external_refs(self):
        records = [
            _record("2026-12-20", source="claude", model="claude-opus-5.5"),
            _record("2026-12-21", source="codex", model="gpt-5.3-codex", cache_read=200_000),
            _record("2026-12-22", source="gemini", model="gemini-2.5-pro",
                    inp=50_000, out=10_000, cache_read=100_000, cache_write=0, thoughts=5_000),
        ]
        svg = card.build_card(
            records,
            since="2026-12-01",
            until="2026-12-22",
            theme="dark",
            lang="en",
            today=date(2026, 12, 22),
        )
        root = ET.fromstring(svg)
        self.assertTrue(root.tag.endswith("svg"))
        self.assertEqual(root.attrib.get("width"), "1200")
        self.assertEqual(root.attrib.get("height"), "630")
        self.assertEqual(root.attrib.get("viewBox"), "0 0 1200 630")

        without_ns = _strip_svg_xmlns(svg)
        self.assertNotIn("http://", without_ns)
        self.assertNotIn("https://", without_ns)
        self.assertNotIn("@import", svg)
        self.assertNotIn("<script", svg.lower())
        self.assertNotIn("<image", svg.lower())
        self.assertNotIn("linearGradient", svg)
        self.assertNotIn("radialGradient", svg)
        self.assertNotIn("<filter", svg.lower())
        self.assertNotIn("feGaussianBlur", svg)
        self.assertNotIn("monospace", svg.lower())
        self.assertIn("github.com/LingXi-fur/tokens", svg)

    def test_dark_and_light_theme_palettes(self):
        records = [_record("2026-12-22")]
        dark_svg = card.build_card(
            records, since="2026-12-01", until="2026-12-22", theme="dark"
        )
        self.assertIn('fill="#000000"', dark_svg)
        self.assertIn('fill="#1C1C1E"', dark_svg)
        self.assertIn('fill="#0A84FF"', dark_svg)
        self.assertIn('fill="#F5F5F7"', dark_svg)

        light_svg = card.build_card(
            records, since="2026-12-01", until="2026-12-22", theme="light"
        )
        ET.fromstring(light_svg)
        self.assertIn('fill="#E8E8ED"', light_svg)
        self.assertIn('fill="#F6F6F8"', light_svg)
        self.assertIn('fill="#1D1D1F"', light_svg)
        self.assertIn('fill="#0066CC"', light_svg)
        self.assertIsNone(
            re.search(r'fill\s*=\s*"#(?:fff|ffffff|white)"', light_svg, re.IGNORECASE)
        )
        self.assertIsNone(
            re.search(r'fill\s*=\s*"white"', light_svg, re.IGNORECASE)
        )

    def test_priced_spend_and_cache_savings_math(self):
        # claude-opus-5.5 rates: input=4, output=20, cache_read=0.20, cache_write=5
        # cost = (100k*4 + 20k*20 + 1M*0.20 + 10k*5) / 1M = 0.4 + 0.4 + 0.2 + 0.05 = $1.05
        # cache_savings = 1M * (4 - 0.20) / 1M = $3.80
        records = [
            _record(
                "2026-12-22",
                source="claude",
                model="claude-opus-5.5",
                inp=100_000,
                out=20_000,
                cache_read=1_000_000,
                cache_write=10_000,
            )
        ]
        summary = card.build_summary(records, "2026-12-22", "2026-12-22")
        self.assertTrue(summary["has_pricing"])
        self.assertEqual(summary["total_cost"], Decimal("1.05"))
        self.assertEqual(summary["cache_savings"], Decimal("3.80"))

        svg_en = card.render_svg(summary, theme="dark", lang="en")
        self.assertIn("1.05", svg_en)
        self.assertIn("Estimated cache savings $3.80", svg_en)
        self.assertNotIn("Saved ~", svg_en)
        self.assertIn("Estimated spend", svg_en)

        svg_zh = card.render_svg(summary, theme="dark", lang="zh")
        self.assertIn("1.05", svg_zh)
        self.assertIn("缓存估算价差 $3.80", svg_zh)
        self.assertNotIn("约省", svg_zh)
        self.assertIn("估算花费", svg_zh)

    def test_unpriced_fallback_to_tokens_headline(self):
        records = [
            _record(
                "2026-12-22",
                source="claude",
                model="unknown-future-model-x",
                inp=500_000,
                out=100_000,
                cache_read=400_000,
                cache_write=0,
            )
        ]
        summary = card.build_summary(records, "2026-12-01", "2026-12-22")
        self.assertFalse(summary["has_pricing"])
        self.assertEqual(summary["cache_savings"], Decimal(0))

        svg = card.render_svg(summary, theme="dark", lang="en")
        ET.fromstring(svg)
        self.assertIn("Total tokens", svg)
        self.assertIn("1.0M", svg)
        self.assertNotIn("Estimated spend", svg)
        self.assertNotIn("Estimated cache savings", svg)
        self.assertNotIn("Saved ~", svg)
        self.assertIn("Cache read 40.0%", svg)
        self.assertIn("no reference price", svg)

    def test_tool_and_model_caps_and_other_bucket(self):
        sources = ("claude", "codex", "gemini", "opencode", "antigravity")
        records = []
        for idx, src in enumerate(sources):
            records.append(
                _record(
                    "2026-12-22",
                    source=src,
                    model=f"unpriced-model-{idx + 1}",
                    inp=(6 - idx) * 100_000,
                    out=10_000,
                    cache_read=0,
                    cache_write=0,
                )
            )
        summary = card.build_summary(records, "2026-12-22", "2026-12-22")
        svg = card.render_svg(summary, theme="dark", lang="en")
        ET.fromstring(svg)
        self.assertIn("Antigravity", svg)
        self.assertNotIn(">Other<", svg)
        # A sixth source still fits the layout by merging the tail.
        extra = _record("2026-12-22", source="extension", model="unpriced-model-6",
                        inp=1000, out=0, cache_read=0, cache_write=0)
        overflow = card.build_card(records + [extra], since="2026-12-22", until="2026-12-22")
        self.assertIn(">Other<", overflow)
        self.assertNotIn(">extension<", overflow)
        self.assertIn("unpriced-model-1", svg)
        self.assertIn("unpriced-model-4", svg)
        self.assertNotIn("unpriced-model-5", svg)

    def test_empty_period_renders_valid_svg(self):
        svg = card.build_card([], since="2026-12-01", until="2026-12-22", lang="zh")
        ET.fromstring(svg)
        self.assertIn("此时间段内暂无用量", svg)

    def test_privacy_canary_never_appears(self):
        cwd_canary = "CANARY-PROJECT-91c2e"
        path_canary = "/synthetic/CANARY-REPO-PATH-44d8a/sub"
        sid_canary = "CANARY-SESSION-ID-77b1f"
        title_canary = "CANARY-SESSION-TITLE-33a0d"
        body_canary = "CANARY-CONVERSATION-BODY-88f2c"
        records = [
            _record(
                "2026-12-22",
                source="claude",
                model="claude-opus-5.5",
                session=sid_canary,
                cwd=path_canary,
                extra={
                    "project": cwd_canary,
                    "title": title_canary,
                    "text": body_canary,
                    "message": {"content": body_canary},
                    "summary": body_canary,
                },
            )
        ]
        for lang in ("en", "zh"):
            for theme in ("dark", "light"):
                svg = card.build_card(
                    records,
                    since="2026-12-01",
                    until="2026-12-22",
                    theme=theme,
                    lang=lang,
                )
                for needle in (cwd_canary, path_canary, sid_canary, title_canary, body_canary):
                    self.assertNotIn(needle, svg)

    def test_xml_escaping_handles_special_chars(self):
        records = [
            _record(
                "2026-12-22",
                source="claude",
                model='weird-<model>&"test"',
            )
        ]
        svg = card.build_card(records, since="2026-12-22", until="2026-12-22")
        ET.fromstring(svg)
        self.assertIn("&lt;model&gt;", svg)
        self.assertIn("&amp;", svg)

    def test_cli_demo_deterministic_and_stdout(self):
        fixed_now = datetime(2026, 12, 22, 10, 0, tzinfo=timezone.utc)
        with mock.patch("tokens_cli.card.datetime") as card_dt, \
             mock.patch("tokens_cli.readers.read_all", side_effect=AssertionError("must not read logs")):
            card_dt.now.return_value = fixed_now
            out1 = io.StringIO()
            with redirect_stdout(out1):
                rc1 = cli.main(["card", "--demo", "--output", "-", "--timezone", "UTC", "--lang", "en"])
            out2 = io.StringIO()
            with redirect_stdout(out2):
                rc2 = cli.main(["card", "--demo", "--output", "-", "--timezone", "UTC", "--lang", "en"])
        self.assertEqual(rc1, 0)
        self.assertEqual(rc2, 0)
        svg1 = out1.getvalue()
        svg2 = out2.getvalue()
        self.assertEqual(svg1, svg2)
        self.assertTrue(svg1.startswith("<svg "))
        ET.fromstring(svg1)

    def test_cli_output_file_and_default_out_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            explicit = os.path.join(tmp, "nested", "share.svg")
            out = io.StringIO()
            with redirect_stdout(out):
                rc = cli.main(["card", "--demo", "--output", explicit, "--lang", "zh"])
            self.assertEqual(rc, 0)
            self.assertIn(explicit, out.getvalue())
            ET.fromstring(Path(explicit).read_text(encoding="utf-8"))

            default_dir = os.path.join(tmp, "default_out")
            old_out = config.OUT_DIR
            try:
                config.set_output_dir(default_dir)
                out_def = io.StringIO()
                with redirect_stdout(out_def):
                    rc_def = cli.main(["card", "--demo", "--lang", "en"])
                self.assertEqual(rc_def, 0)
                expected = os.path.join(default_dir, card.DEFAULT_FILENAME)
                self.assertTrue(os.path.isfile(expected))
                self.assertIn(expected, out_def.getvalue())
                ET.fromstring(Path(expected).read_text(encoding="utf-8"))
            finally:
                config.set_output_dir(old_out)

    def test_cli_help_and_flag_validation(self):
        for lang in ("en", "zh"):
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = cli.main(["card", "--help", "--lang", lang])
            self.assertEqual(rc, 0)
            text = buf.getvalue()
            for flag in ("--since", "--until", "--source", "--output", "--theme", "--skin", "--lang", "--demo", "--timezone"):
                self.assertIn(flag, text)

        for bad_argv in (
            ["card", "--theme", "neon"],
            ["card", "--skin", "chrome"],
            ["day", "--theme", "dark"],
            ["day", "--skin", "glass"],
            ["day", "--demo"],
        ):
            err = io.StringIO()
            with redirect_stderr(err):
                with self.assertRaises(SystemExit) as ctx:
                    cli.main(bad_argv)
            self.assertEqual(ctx.exception.code, 2)
            self.assertEqual(1, len(err.getvalue().strip().splitlines()))

    def test_demo_badge_shown_only_for_demo_cards_in_en_and_zh(self):
        fixed_now = datetime(2026, 12, 22, 10, 0, tzinfo=timezone.utc)
        for lang, expected_badge, expected_aria in (
            ("en", "DEMO · Synthetic data", "tokens synthetic demo usage summary card"),
            ("zh", "演示 · 合成数据", "tokens 合成演示用量摘要卡片"),
        ):
            for theme in ("dark", "light"):
                with mock.patch("tokens_cli.card.datetime") as card_dt:
                    card_dt.now.return_value = fixed_now
                    buf = io.StringIO()
                    with redirect_stdout(buf):
                        rc = cli.main([
                            "card", "--demo", "--output", "-",
                            "--timezone", "UTC", "--lang", lang, "--theme", theme,
                        ])
                self.assertEqual(rc, 0)
                demo_svg = buf.getvalue()
                root = ET.fromstring(demo_svg)
                self.assertEqual(root.attrib.get("width"), "1200")
                self.assertEqual(root.attrib.get("height"), "630")
                self.assertEqual(root.attrib.get("aria-label"), expected_aria)
                self.assertIn(expected_badge, demo_svg)
                if theme == "light":
                    self.assertIsNone(
                        re.search(r'fill\s*=\s*"#(?:fff|ffffff|white)"', demo_svg, re.IGNORECASE)
                    )

        real_records = [_record("2026-12-22")]
        for lang, expected_aria in (
            ("en", "tokens usage summary card"),
            ("zh", "tokens 用量摘要卡片"),
        ):
            real_svg = card.build_card(
                real_records,
                since="2026-12-01",
                until="2026-12-22",
                lang=lang,
            )
            root = ET.fromstring(real_svg)
            self.assertEqual(root.attrib.get("aria-label"), expected_aria)
            self.assertNotIn("DEMO · Synthetic data", real_svg)
            self.assertNotIn("演示 · 合成数据", real_svg)

    def test_footer_avoids_absolute_privacy_claims_and_cache_pill_has_padding(self):
        records = [_record("2026-12-22", cache_read=1_000_000)]
        for lang in ("en", "zh"):
            svg = card.build_card(
                records, since="2026-12-01", until="2026-12-22", lang=lang
            )
            ET.fromstring(svg)
            for forbidden in ("100% local", "zero upload", "100% 本地", "零上传"):
                self.assertNotIn(forbidden, svg)
            # Cache pill rect at x="84" y="290" should leave generous breathing room
            rect_match = re.search(r'<rect x="84" y="290" width="(\d+)" height="32"', svg)
            text_match = re.search(r'<text x="114" y="311"[^>]*>([^<]+)</text>', svg)
            self.assertIsNotNone(rect_match)
            self.assertIsNotNone(text_match)
            pill_w = int(rect_match.group(1))
            pill_text = text_match.group(1)
            self.assertGreaterEqual(pill_w - card._visual_px(pill_text, 13), 48)

    def test_full_share_rounding_avoids_101_and_keeps_truncated_models_unforced(self):
        # Largest-remainder rounding prevents 101% totals for complete partitions
        self.assertEqual(
            card._format_full_share_pcts([0.336, 0.198, 0.196, 0.163, 0.107]),
            ["34%", "20%", "19%", "16%", "11%"],
        )
        self.assertEqual(
            card._format_full_share_pcts([1 / 3, 1 / 3, 1 / 3]),
            ["34%", "33%", "33%"],
        )
        # Tiny (<1%) shares stay "<1%" and remaining integer shares stay <= 99%
        self.assertEqual(card._format_full_share_pcts([0.996, 0.004]), ["99%", "<1%"])
        self.assertEqual(
            card._format_full_share_pcts([0.504, 0.492, 0.004]),
            ["50%", "49%", "<1%"],
        )
        # Incomplete lists are never forced to sum to 100%
        self.assertEqual(card._format_full_share_pcts([0.40, 0.30]), ["40%", "30%"])

        # End-to-end check on deterministic demo card: tools sum to 100%, top 4 models stay < 100%
        fixed_now = datetime(2026, 12, 22, 10, 0, tzinfo=timezone.utc)
        with mock.patch("tokens_cli.card.datetime") as card_dt:
            card_dt.now.return_value = fixed_now
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = cli.main([
                    "card", "--demo", "--output", "-", "--timezone", "UTC", "--lang", "en",
                ])
        self.assertEqual(rc, 0)
        svg = buf.getvalue()
        root = ET.fromstring(svg)
        ns = {"svg": "http://www.w3.org/2000/svg"}

        tool_pcts = []
        model_pcts = []
        for elem in root.findall(".//svg:text", ns):
            y = elem.attrib.get("y")
            text = (elem.text or "").strip()
            if y in ("212", "236", "260") and text.endswith("%"):
                tool_pcts.append(int(text[:-1]))
            elif y in ("350", "396", "442", "488") and "·" in text:
                pct_str = text.split("·")[-1].strip()
                self.assertTrue(pct_str.endswith("%"))
                model_pcts.append(int(pct_str[:-1]))

        self.assertEqual(len(tool_pcts), 5)
        self.assertEqual(sum(tool_pcts), 100)
        self.assertEqual(len(model_pcts), 4)
        self.assertLess(sum(model_pcts), 100)

    def test_skins_matrix_purity_distinctness_and_compat(self):
        canary = "CARD_SKIN_CANARY_55c91"
        records = [
            _record("2026-12-20", source="claude", model="claude-opus-5.5",
                    session=canary, cwd=f"/secret/{canary}",
                    extra={"project": canary, "title": canary}),
            _record("2026-12-21", source="codex", model="gpt-5.3-codex", cache_read=200_000),
        ]
        for theme in ("dark", "light"):
            default_svg = card.build_card(
                records, since="2026-12-01", until="2026-12-22", theme=theme
            )
            classic_svg = card.build_card(
                records, since="2026-12-01", until="2026-12-22", theme=theme, skin="classic"
            )
            self.assertEqual(default_svg, classic_svg)

            rendered = {}
            for skin in card.VALID_SKINS:
                svg = card.build_card(
                    records, since="2026-12-01", until="2026-12-22", theme=theme, skin=skin
                )
                root = ET.fromstring(svg)
                self.assertEqual(root.attrib.get("width"), "1200")
                self.assertEqual(root.attrib.get("height"), "630")
                without_ns = _strip_svg_xmlns(svg)
                for forbidden in (
                    "http://", "https://", "@import", "linearGradient",
                    "radialGradient", "feGaussianBlur", canary,
                ):
                    self.assertNotIn(forbidden, without_ns)
                for forbidden_ci in ("<script", "<image", "<foreignobject", "<filter", "monospace"):
                    self.assertNotIn(forbidden_ci, svg.lower())
                if theme == "light":
                    self.assertIsNone(
                        re.search(r'fill\s*=\s*"#(?:fff|ffffff|white)"', svg, re.IGNORECASE)
                    )
                rendered[skin] = svg

            # Every skin produces a visually distinct card.
            self.assertEqual(len(set(rendered.values())), 4)
            # Signature pure-vector surface details per skin.
            self.assertIn('rx="32"', rendered["glass"])
            self.assertIn('stroke-width="0.75"', rendered["glass"])
            self.assertIn('stroke-linecap="round"', rendered["glass"])
            self.assertIn("M0 6.5H1200", rendered["titanium"])
            self.assertIn('stroke-width="1.25"', rendered["titanium"])
            self.assertNotIn('rx="32"', rendered["ink"])
            self.assertNotIn("M0 6.5H1200", rendered["ink"])
            self.assertNotIn('stroke-linecap="round"', rendered["ink"])
            self.assertIn('rx="14"', rendered["ink"])

    def test_cli_skin_flag_and_localized_errors(self):
        fixed_now = datetime(2026, 12, 22, 10, 0, tzinfo=timezone.utc)
        with mock.patch("tokens_cli.card.datetime") as card_dt:
            card_dt.now.return_value = fixed_now
            out_classic = io.StringIO()
            out_glass = io.StringIO()
            with redirect_stdout(out_classic):
                rc1 = cli.main(["card", "--demo", "--output", "-", "--timezone", "UTC", "--skin", "classic"])
            with redirect_stdout(out_glass):
                rc2 = cli.main(["card", "--demo", "--output", "-", "--timezone", "UTC", "--skin", "glass"])
        self.assertEqual((rc1, rc2), (0, 0))
        self.assertNotEqual(out_classic.getvalue(), out_glass.getvalue())
        ET.fromstring(out_glass.getvalue())

        for argv, expected in (
            (["card", "--skin", "chrome", "--lang", "en"], "error: invalid value for --skin"),
            (["card", "--skin", "chrome", "--lang", "zh"], "参数错误：--skin 的值"),
            (["day", "--skin", "glass", "--lang", "en"], "error: --skin requires card or wrapped mode"),
            (["day", "--skin", "glass", "--lang", "zh"], "参数错误：--skin 只能用于 card 或 wrapped 模式"),
        ):
            err = io.StringIO()
            with redirect_stderr(err):
                with self.assertRaises(SystemExit) as ctx:
                    cli.main(argv)
            self.assertEqual(ctx.exception.code, 2)
            lines = err.getvalue().strip().splitlines()
            self.assertEqual(len(lines), 1)
            self.assertIn(expected, lines[0])

    def test_cli_demo_all_nine_sources_and_default_baseline(self):
        from tokens_cli import sources as source_registry

        fixed_now = datetime(2026, 12, 22, 10, 0, tzinfo=timezone.utc)
        self.assertEqual(set(source_registry.NAMES), set(card.SOURCE_LABELS.keys()))

        with mock.patch("tokens_cli.card.datetime") as card_dt, \
             mock.patch("tokens_cli.readers.read_all", side_effect=AssertionError("must not read logs")):
            card_dt.now.return_value = fixed_now

            # Default --demo keeps the 5-source baseline (no extended sources).
            base_buf = io.StringIO()
            with redirect_stdout(base_buf):
                rc_base = cli.main(["card", "--demo", "--output", "-", "--timezone", "UTC", "--lang", "en"])
            self.assertEqual(rc_base, 0)
            self.assertNotIn("Claude Code Router", base_buf.getvalue())

            # Every one of the 9 registered sources renders a priced, deterministic SVG.
            for src in source_registry.NAMES:
                with self.subTest(source=src):
                    out1, out2 = io.StringIO(), io.StringIO()
                    with redirect_stdout(out1):
                        rc1 = cli.main([
                            "card", "--demo", "--source", src,
                            "--output", "-", "--timezone", "UTC", "--lang", "en",
                        ])
                    with redirect_stdout(out2):
                        rc2 = cli.main([
                            "card", "--demo", "--source", src,
                            "--output", "-", "--timezone", "UTC", "--lang", "en",
                        ])
                    self.assertEqual((rc1, rc2), (0, 0))
                    svg = out1.getvalue()
                    self.assertEqual(svg, out2.getvalue())
                    root = ET.fromstring(svg)
                    self.assertEqual(root.attrib.get("width"), "1200")
                    self.assertEqual(root.attrib.get("height"), "630")
                    self.assertIn("Estimated spend", svg)
                    self.assertIn(card.SOURCE_LABELS[src], svg)

            # Combined all-9 sources (including duplicate --source ccr) collapses cleanly.
            all_argv = ["card", "--demo", "--output", "-", "--timezone", "UTC", "--lang", "en"]
            for src in source_registry.NAMES:
                all_argv.extend(["--source", src])
            all_argv.extend(["--source", "ccr"])
            all_buf = io.StringIO()
            with redirect_stdout(all_buf):
                rc_all = cli.main(all_argv)
            self.assertEqual(rc_all, 0)
            ET.fromstring(all_buf.getvalue())
            self.assertIn(">Other<", all_buf.getvalue())

    def test_build_summary_cache_savings_uses_unified_record_rates(self):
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
                            "rates": ["2", "8", "0.2", "", ""],
                            "catalog": "litellm",
                            "catalog_label": "LiteLLM",
                            "date": "2026-12-26",
                            "tier": "Catalog rate (LiteLLM)",
                        },
                        "deepseek/deepseek-v4.1-flash-free": {
                            "vendor": "deepseek",
                            "rates": ["0.5", "2", "0.05", "", ""],
                            "catalog": "openrouter",
                            "catalog_label": "OpenRouter",
                            "date": "2026-12-26",
                            "tier": "Catalog rate (OpenRouter)",
                        },
                        "gemini-4-alias": {
                            "vendor": "gemini",
                            "rates": ["1.5", "7.5", "0.15", "", "7.5"],
                            "catalog": "litellm",
                            "catalog_label": "LiteLLM",
                            "date": "2026-12-26",
                            "tier": "LiteLLM alias → gemini/gemini-base",
                        },
                    },
                }, cache_dir=tmp)
                outcomes._reference_rates._catalog_sig = None
                outcomes._reference_rates._cache = None

                day = "2026-12-26"
                records = [
                    {**_record(day, source="antigravity", model="gemini-4-neon-s", inp=1_000_000, out=0, cache_read=1_000_000, cache_write=0), "neon_reference": True},
                    {**_record(day, source="antigravity", model="gemini-4-hydrogen-tiered-high", inp=1_000_000, out=0, cache_read=1_000_000, cache_write=0), "hydrogen_reference": True},
                    {**_record(day, source="opencode", model="deepseek-v4.1-flash-free", inp=1_000_000, out=0, cache_read=1_000_000, cache_write=0), "zen_free": True},
                    _record(day, source="codex", model="openai/gpt-bare-only", inp=1_000_000, out=0, cache_read=1_000_000, cache_write=0),
                    _record(day, source="opencode", model="gemini-4-alias", inp=1_000_000, out=0, cache_read=1_000_000, cache_write=0),
                ]
                summary = card.build_summary(records, day, day)
                # Spend: neon $3.15 + hydrogen $1.575 + zen $0 + bare $2.20 = $6.925
                # Cache savings: neon $2.85 + hydrogen $1.425 + zen $0 + bare $1.80 = $6.075
                self.assertAlmostEqual(6.925, float(summary["total_cost"]), places=6)
                self.assertAlmostEqual(6.075, float(summary["cache_savings"]), places=6)
                self.assertEqual(2_000_000, summary["unpriced_tokens"])
            finally:
                config.CACHE_DIR = orig_cache_dir
                outcomes._reference_rates._catalog_sig = None
                outcomes._reference_rates._cache = None
                outcomes._reference_rates._gemini_alias_keys = frozenset()


if __name__ == "__main__":
    unittest.main()
