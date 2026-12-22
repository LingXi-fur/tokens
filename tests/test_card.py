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
        self.assertIn("Saved ~$3.80 via prompt cache", svg_en)
        self.assertIn("Estimated spend", svg_en)

        svg_zh = card.render_svg(summary, theme="dark", lang="zh")
        self.assertIn("1.05", svg_zh)
        self.assertIn("提示缓存约省 $3.80", svg_zh)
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
        self.assertNotIn("Saved ~", svg)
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
        self.assertIn("Other", svg)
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
            for flag in ("--since", "--until", "--source", "--output", "--theme", "--lang", "--demo", "--timezone"):
                self.assertIn(flag, text)

        for bad_argv in (
            ["card", "--theme", "neon"],
            ["day", "--theme", "dark"],
            ["day", "--demo"],
        ):
            err = io.StringIO()
            with redirect_stderr(err):
                with self.assertRaises(SystemExit) as ctx:
                    cli.main(bad_argv)
            self.assertEqual(ctx.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
