"""Compact privacy and rendering checks for Pulse SVG and HTML outputs."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
import unittest
from datetime import datetime, timedelta, timezone

from tests import _hermetic  # noqa: F401
from tokens_cli.pulse_core import build_pulse
from tokens_cli.pulse_html import render_html
from tokens_cli.pulse_svg import render_svg

NOW = datetime(2026, 9, 24, 16, 30, tzinfo=timezone(timedelta(hours=9), "JST"))
RECORDS = [
    {"ts": "2026-09-24T04:15:00Z", "total": 987654, "id": "sess-SECRET99", "label": "<script>alert('x')</script>"},
    {"ts": "2026-09-23T02:00:00Z", "total": 246810, "account": "acct-ID7788", "note": "<img src=x onerror=alert(1)>"},
    {"ts": "2026-09-22T09:00:00-05:00", "total": 123456, "source": "evil-label", "tz": "UTC"},
]
IDS = ("sess-SECRET99", "acct-ID7788", "evil-label", "<script>alert", "onerror=alert")

class PulseRenderTests(unittest.TestCase):
    def _assert_offline(self, doc: str) -> None:
        urls = re.findall(r"https?://[^\s\"'<>]+", doc)
        self.assertTrue(all(u.startswith("http://www.w3.org/") for u in urls), urls)
        self.assertEqual([b for b in ("@import", "fetch(", "XMLHttpRequest", "<link ") if b in doc], [])
        self.assertIsNone(re.search(r"""(?:src|href)\s*=\s*["']//""", doc))

    def test_svg_hides_private_fields_allows_summary(self) -> None:
        svg = render_svg(build_pulse(RECORDS, now=NOW), lang="en")
        self.assertEqual(ET.fromstring(svg).tag, "{http://www.w3.org/2000/svg}svg")
        hidden = ("987654", "987,654", "246810", "246,810", "123456", "123,456", "1357920", "1,357,920",
                  "2026", "16:30", "04:15", "+09:00", "-05:00", "JST", "UTC", "<script", *IDS)
        self.assertEqual([s for s in hidden if s in svg], [])
        self.assertEqual([a for a in ("13:00", "28", "3") if a not in svg], [])
        self._assert_offline(svg)

    def test_svg_invariant_to_scale_and_zero_bucket_record(self) -> None:
        base = build_pulse(RECORDS, now=NOW)
        scaled = build_pulse([{**r, "total": r["total"] * 7} for r in RECORDS], now=NOW)
        zero_same = build_pulse(RECORDS + [{"ts": "2026-09-24T04:45:00Z", "total": 0}], now=NOW)
        for lang in ("en", "zh"):
            base_svg = render_svg(base, lang=lang)
            self.assertEqual(render_svg(scaled, lang=lang), base_svg)
            self.assertEqual(render_svg(zero_same, lang=lang), base_svg)

    def test_html_has_exact_usage_without_ids_or_xss(self) -> None:
        report = build_pulse(RECORDS, now=NOW)
        html = render_html(report, lang="en")
        for val in (report["tokens"], 987654, 246810, 123456):
            self.assertTrue(str(val) in html or f"{val:,}" in html, val)
        self.assertEqual([s for s in IDS if s in html], [])
        self._assert_offline(html)

    def test_bilingual_rendering(self) -> None:
        report = build_pulse(RECORDS, now=NOW)
        svg_en, svg_zh = render_svg(report, lang="en"), render_svg(report, lang="zh")
        self.assertEqual([p for p in ("Observed usage rhythm", "WINDOW", "ACTIVE DAYS", "PEAK HOUR") if p not in svg_en], [])
        self.assertEqual([p for p in ("使用节律分布", "统计周期", "活跃天数", "高峰时段") if p not in svg_zh], [])
        html_en, html_zh = render_html(report, lang="en"), render_html(report, lang="zh")
        self.assertIn("Usage by weekday and hour", html_en)
        self.assertRegex(html_zh, r'<html[^>]+lang="zh')
        self.assertNotEqual(html_en, html_zh)
        self._assert_offline(html_zh)

    def test_empty_and_missing_sample(self) -> None:
        empty, few = build_pulse([], now=NOW), build_pulse(RECORDS[:2], now=NOW)
        self.assertEqual(empty["active_days"], 0)
        self.assertLess(few["pace"]["sample_days"], 3)
        self.assertEqual((empty["pace"]["median_tokens"], few["pace"]["median_tokens"], few["pace"]["median_calls"]), (None, None, None))
        self.assertIn("No observed usage recorded in this window", render_svg(empty, lang="en"))
        self.assertIn("当前周期内暂无使用记录", render_svg(empty, lang="zh"))
        docs = [render_html(rep, lang=lang) for rep in (empty, few) for lang in ("en", "zh")]
        self.assertEqual([k for d in docs for k in ("NaN", "Infinity") if k in d], [])

    def test_demo_labels(self) -> None:
        plain, demo = build_pulse(RECORDS, now=NOW), build_pulse(RECORDS, now=NOW, demo=True)
        self.assertNotIn("DEMO · SYNTHETIC", render_svg(plain, lang="en"))
        self.assertNotIn("DEMO / SYNTHETIC", render_html(plain, lang="en"))
        self.assertIn("DEMO · SYNTHETIC", render_svg(demo, lang="en"))
        self.assertIn("演示 · 合成数据", render_svg(demo, lang="zh"))
        self.assertIn("DEMO / SYNTHETIC", render_html(demo, lang="en"))
        zh_html = render_html(demo, lang="zh")
        self.assertTrue("演示" in zh_html and "合成" in zh_html)

if __name__ == "__main__":
    unittest.main()
