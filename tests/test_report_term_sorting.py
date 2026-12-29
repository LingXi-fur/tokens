from tests import _hermetic  # noqa: F401
import ast
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
sys.path.insert(0, str(SRC))

from tokens_cli import aggregate, config, readers, report_html, report_term

_ANSI_RE = re.compile(r"\033\[[0-9;]*m")


class _TtyStringIO(io.StringIO):
    def isatty(self):
        return True


def _spark_summary(total, model="claude-opus-5.5"):
    calls = 1 if (isinstance(total, (int, float)) and total > 0) else 0
    by_model = [(model, total)] if calls else []
    return {
        "total": total,
        "calls": calls,
        "by_model": by_model,
    }


def _render_report(mode, rows, focus_date, focus_label, lang="zh", tty=False, env=None):
    stream = _TtyStringIO() if tty else io.StringIO()
    patch_env = {} if env is None else env
    with mock.patch.dict(os.environ, patch_env, clear=True):
        with mock.patch("sys.stdout", stream):
            report_term.print_report(mode, rows, focus_date, focus_label, lang=lang)
    return stream.getvalue()


def _summary(*models):
    return {
        "total": sum(value for _, value in models),
        "calls": len(models),
        "by_model": list(models),
    }


class ReportTermModelSortingTests(unittest.TestCase):
    def test_top_columns_follow_user_token_totals_not_vendor_priority(self):
        rows = [
            (
                "2026-09-01",
                _summary(
                    ("glm-5.2", 1),
                    ("model-c", 80),
                    ("model-a", 120),
                ),
            ),
            (
                "2026-09-02",
                _summary(
                    ("model-b", 110),
                    ("model-c", 50),
                    ("deepseek-v4-pro", 2),
                ),
            ),
        ]
        self.assertEqual(
            ["model-c", "model-a", "model-b"],
            report_term._top_model_columns(rows),
        )

    def test_equal_totals_use_model_name_as_stable_tie_break(self):
        rows = [
            (
                "2026-09-01",
                _summary(
                    ("model-c", 100),
                    ("model-a", 100),
                    ("model-b", 100),
                    ("model-d", 90),
                ),
            ),
        ]
        self.assertEqual(
            ["model-a", "model-b", "model-c"],
            report_term._top_model_columns(rows),
        )

    def test_input_period_and_model_order_do_not_change_columns(self):
        forward = [
            ("2026-09-01", _summary(("model-c", 30), ("model-a", 60))),
            ("2026-09-02", _summary(("model-b", 60), ("model-c", 30))),
        ]
        reversed_input = [
            ("2026-09-02", _summary(("model-c", 30), ("model-b", 60))),
            ("2026-09-01", _summary(("model-a", 60), ("model-c", 30))),
        ]
        expected = ["model-a", "model-b", "model-c"]
        self.assertEqual(expected, report_term._top_model_columns(forward))
        self.assertEqual(expected, report_term._top_model_columns(reversed_input))

    def test_opencode_records_render_without_source_specific_labels(self):
        # OpenCode totals include reasoning in output while billing keeps it
        # separate; the terminal report only consumes normalized records.
        billing = readers._opencode_billing({
            "input": 10, "output": 15, "reasoning": 5,
            "cache_read": 3, "cache_write": 2,
        })
        record = {
            "source": "opencode", "date": "2026-11-10",
            "model": "deepseek-v4.1-flash",
            "input": 10, "output": 20, "cache_read": 3, "cache_write": 2,
            "total": 35, "session": "synthetic-session",
            "cwd": "/synthetic/private-project", "billing": billing,
        }
        rows = [("2026-11-10", aggregate.summarize([record]))]
        stdout = io.StringIO()
        with mock.patch("sys.stdout", stdout):
            report_term.print_report("day", rows, "2026-11-10", "Today", lang="en")
        text = stdout.getvalue()
        self.assertIn("deepseek-v4.1-flash", text)
        self.assertIn("Total tokens", text)
        self.assertIn("1 calls", text)
        self.assertNotIn("/synthetic/private-project", text)
        self.assertNotIn("synthetic-session", text)


class SparklineFunctionTests(unittest.TestCase):
    def test_empty_returns_empty(self):
        self.assertEqual("", report_term.sparkline([]))

    def test_linear_binning_across_eight_levels(self):
        self.assertEqual("▁▂▃▄▅▆▇█", report_term.sparkline([0, 1, 2, 3, 4, 5, 6, 7]))
        self.assertEqual(
            "▁▂▃▄▅▆▇█",
            report_term.sparkline([0, 100, 200, 300, 400, 500, 600, 700]),
        )
        self.assertEqual("▂▅█", report_term.sparkline([10, 50, 100]))
        self.assertEqual("███", report_term.sparkline([42, 42, 42]))
        self.assertEqual("▁█", report_term.sparkline([1, 1_000_000]))

    def test_all_zeros_returns_lowest_bars(self):
        self.assertEqual("▁▁▁▁", report_term.sparkline([0, 0, 0, 0]))

    def test_missing_values_render_as_middle_dot(self):
        self.assertEqual("···", report_term.sparkline([None, -1, -100]))
        self.assertEqual("▁··▁", report_term.sparkline([0, None, -5, 0]))
        self.assertEqual("▂·▅·█", report_term.sparkline([10, None, 50, -1, 100]))
        self.assertEqual("·█·", report_term.sparkline([float("nan"), 10, float("inf")]))

    def test_accepts_generator(self):
        self.assertEqual("▁█", report_term.sparkline(v for v in (0, 7)))


class ReportTermSparklineTests(unittest.TestCase):
    def test_hidden_when_fewer_than_three_periods(self):
        one_row = [("2026-11-01", _spark_summary(100))]
        two_rows = [
            ("2026-11-01", _spark_summary(100)),
            ("2026-11-10", _spark_summary(200)),
        ]
        for rows in (one_row, two_rows):
            zh = _render_report("day", rows, rows[-1][0], "今天", lang="zh")
            en = _render_report("day", rows, rows[-1][0], "Today", lang="en")
            self.assertNotIn("最近 ", zh)
            self.assertNotIn("峰值", zh)
            self.assertNotIn("Last ", en)
            self.assertNotIn("Peak", en)

    def test_caps_at_fourteen_periods_and_uses_window_peak(self):
        rows = [
            (f"2026-11-{day:02d}", _spark_summary(99_000_000 if day == 1 else day * 100_000))
            for day in range(1, 21)
        ]
        en = _render_report("day", rows, "2026-11-20", "Today", lang="en")
        spark_lines = [line for line in en.splitlines() if "Last 14 days" in line]
        self.assertEqual(1, len(spark_lines))
        line = spark_lines[0]
        # Peak inside 2026-11-07..2026-11-20 is 2,000,000 (2.0M), not day 1's 99M.
        self.assertIn("Peak 2.0M", line)
        parts = line.strip().split("  ")
        self.assertEqual("Last 14 days", parts[0])
        self.assertEqual(14, len(parts[1]))

    def test_calendar_gaps_render_missing_dot_and_suppress_delta(self):
        rows = [
            ("2026-11-01", _spark_summary(100)),
            ("2026-11-02", _spark_summary(200)),
            ("2026-11-04", _spark_summary(400)),
        ]
        zh = _render_report("day", rows, "2026-11-04", "今天", lang="zh")
        self.assertIn("  最近 4 天  ▃▅·█  峰值 400", zh)
        self.assertNotIn("较昨日", zh)

        week_rows = [
            ("2026-10-05", _spark_summary(100)),
            ("2026-10-12", _spark_summary(200)),
            ("2026-10-26", _spark_summary(400)),
        ]
        en_week = _render_report("week", week_rows, "2026-10-26", "This week", lang="en")
        self.assertIn("  Last 4 weeks  ▃▅·█  Peak 400", en_week)
        self.assertNotIn("vs last week", en_week)

        month_rows = [
            ("2026-07-01", _spark_summary(100)),
            ("2026-08-01", _spark_summary(200)),
            ("2026-10-01", _spark_summary(400)),
        ]
        zh_month = _render_report("month", month_rows, "2026-10-01", "本月", lang="zh")
        self.assertIn("  最近 4 个月  ▃▅·█  峰值 400", zh_month)
        self.assertNotIn("较上月", zh_month)

    def test_delta_percentage_up_down_zero_and_prev_zero(self):
        up_rows = [
            ("2026-11-01", _spark_summary(50)),
            ("2026-11-02", _spark_summary(100)),
            ("2026-11-03", _spark_summary(118)),
        ]
        self.assertIn(
            "  最近 3 天  ▄▇█  峰值 118 · 较昨日 ↑18%",
            _render_report("day", up_rows, "2026-11-03", "今天", lang="zh"),
        )
        self.assertIn(
            "  Last 3 days  ▄▇█  Peak 118 · vs yesterday ↑18%",
            _render_report("day", up_rows, "2026-11-03", "Today", lang="en"),
        )

        down_rows = [
            ("2026-11-01", _spark_summary(100)),
            ("2026-11-02", _spark_summary(200)),
            ("2026-11-03", _spark_summary(150)),
        ]
        self.assertIn(
            "  最近 3 天  ▅█▆  峰值 200 · 较昨日 ↓25%",
            _render_report("day", down_rows, "2026-11-03", "今天", lang="zh"),
        )

        flat_rows = [
            ("2026-11-01", _spark_summary(50)),
            ("2026-11-02", _spark_summary(100)),
            ("2026-11-03", _spark_summary(100)),
        ]
        self.assertIn(
            "  Last 3 days  ▅██  Peak 100 · vs yesterday 0%",
            _render_report("day", flat_rows, "2026-11-03", "Today", lang="en"),
        )

        prev_zero_rows = [
            ("2026-11-01", _spark_summary(100)),
            ("2026-11-02", _spark_summary(0)),
            ("2026-11-03", _spark_summary(50)),
        ]
        zh_prev_zero = _render_report("day", prev_zero_rows, "2026-11-03", "今天", lang="zh")
        self.assertIn("  最近 3 天  █▁▅  峰值 100\n", zh_prev_zero)
        self.assertNotIn("较昨日", zh_prev_zero)

    def test_all_zero_rows_show_lowest_bars_without_percentage(self):
        rows = [
            ("2026-11-01", _spark_summary(0)),
            ("2026-11-02", _spark_summary(0)),
            ("2026-11-03", _spark_summary(0)),
        ]
        zh = _render_report("day", rows, "2026-11-03", "今天", lang="zh")
        en = _render_report("day", rows, "2026-11-03", "Today", lang="en")
        self.assertIn("  最近 3 天  ▁▁▁  峰值 0\n", zh)
        self.assertNotIn("%", zh)
        self.assertIn("  Last 3 days  ▁▁▁  Peak 0\n", en)
        self.assertNotIn("%", en)

    def test_zh_and_en_localization_and_units(self):
        rows = [
            ("2026-10-05", _spark_summary(2_000_000)),
            ("2026-10-12", _spark_summary(10_000_000)),
            ("2026-10-19", _spark_summary(12_300_000)),
        ]
        zh = _render_report("week", rows, "2026-10-19", "本周", lang="zh")
        en = _render_report("week", rows, "2026-10-19", "This week", lang="en")
        self.assertIn("  最近 3 周  ▂▇█  峰值 1230.0万 · 较上周 ↑23%", zh)
        self.assertIn("  Last 3 weeks  ▂▇█  Peak 12.3M · vs last week ↑23%", en)

        month_rows = [
            ("2026-08-01", _spark_summary(100_000_000)),
            ("2026-09-01", _spark_summary(200_000_000)),
            ("2026-10-01", _spark_summary(150_000_000)),
        ]
        zh_m = _render_report("month", month_rows, "2026-10-01", "本月", lang="zh")
        en_m = _render_report("month", month_rows, "2026-10-01", "This month", lang="en")
        self.assertIn("  最近 3 个月  ▅█▆  峰值 2.0亿 · 较上月 ↓25%", zh_m)
        self.assertIn("  Last 3 months  ▅█▆  Peak 200.0M · vs last month ↓25%", en_m)

    def test_no_color_outputs_zero_escape_sequences(self):
        rows = [
            ("2026-11-01", _spark_summary(100)),
            ("2026-11-02", _spark_summary(200)),
            ("2026-11-03", _spark_summary(300)),
        ]
        plain = _render_report("day", rows, "2026-11-03", "Today", lang="en", tty=False)
        self.assertNotIn("\033", plain)
        self.assertIn("  Last 3 days  ▃▆█  Peak 300 · vs yesterday ↑50%", plain)

        no_color = _render_report(
            "day", rows, "2026-11-03", "Today", lang="en",
            tty=True, env={"NO_COLOR": "1", "TERM": "xterm-256color"},
        )
        self.assertNotIn("\033", no_color)
        self.assertEqual(plain, no_color)

        dumb = _render_report(
            "day", rows, "2026-11-03", "Today", lang="en",
            tty=True, env={"TERM": "dumb"},
        )
        self.assertNotIn("\033", dumb)
        self.assertEqual(plain, dumb)

        with mock.patch.multiple(
            report_term, BOLD="", DIM="", CYAN="", YELLOW="", GREEN="", RESET=""
        ):
            cleared = _render_report(
                "day", rows, "2026-11-03", "Today", lang="en",
                tty=True, env={"TERM": "xterm-256color"},
            )
        self.assertNotIn("\033", cleared)
        self.assertEqual(plain, cleared)

    def test_color_tty_dims_line_and_highlights_focus_bar(self):
        rows = [
            ("2026-11-01", _spark_summary(100)),
            ("2026-11-02", _spark_summary(200)),
            ("2026-11-03", _spark_summary(300)),
        ]
        colored = _render_report(
            "day", rows, "2026-11-02", "Focus", lang="en",
            tty=True, env={"TERM": "xterm-256color"},
        )
        plain = _render_report("day", rows, "2026-11-02", "Focus", lang="en", tty=False)
        self.assertEqual(plain, _ANSI_RE.sub("", colored))

        spark_line = next(line for line in colored.splitlines() if "Last 3 days" in line)
        expected = (
            f"  {report_term.DIM}Last 3 days  ▃"
            f"{report_term.RESET}{report_term.CYAN}▆{report_term.RESET}{report_term.DIM}█"
            f"  Peak 300 · vs yesterday ↑100%{report_term.RESET}"
        )
        self.assertEqual(expected, spark_line)

    def test_sparkline_appears_directly_below_headline_total(self):
        rows = [
            ("2026-11-01", _spark_summary(100)),
            ("2026-11-02", _spark_summary(200)),
            ("2026-11-03", _spark_summary(300)),
        ]
        text = _render_report("day", rows, "2026-11-03", "Today", lang="en")
        lines = text.splitlines()
        total_idx = next(i for i, line in enumerate(lines) if "Total tokens:" in line)
        model_idx = next(i for i, line in enumerate(lines) if "By model:" in line)
        self.assertEqual(total_idx + 1, model_idx - 1)
        self.assertIn("Last 3 days", lines[total_idx + 1])


class ReportTermPolishTests(unittest.TestCase):
    def test_share_bar_utf8_ascii_and_bounds(self):
        self.assertEqual("░░░░░░░░", report_term._bar(0, 8, unicode_ok=True))
        self.assertEqual("--------", report_term._bar(0, 8, unicode_ok=False))
        self.assertEqual("████░░░░", report_term._bar(0.5, 8, unicode_ok=True))
        self.assertEqual("####----", report_term._bar(0.5, 8, unicode_ok=False))
        self.assertEqual("████████", report_term._bar(1.0, 8, unicode_ok=True))
        self.assertEqual("########", report_term._bar(1.0, 8, unicode_ok=False))
        # Tiny positive share remains visible as 1 filled cell; invalid values clamp cleanly.
        self.assertEqual("█░░░░░░░", report_term._bar(0.001, 8, unicode_ok=True))
        self.assertEqual("#-------", report_term._bar(0.001, 8, unicode_ok=False))
        self.assertEqual("████████", report_term._bar(1.8, 8, unicode_ok=True))
        self.assertEqual("░░░░░░░░", report_term._bar(-0.3, 8, unicode_ok=True))
        self.assertEqual("░░░░░░░░", report_term._bar(float("nan"), 8, unicode_ok=True))
        self.assertEqual("░░░░░░░░", report_term._bar(float("inf"), 8, unicode_ok=True))
        self.assertEqual("░░░░░░░░", report_term._bar(None, 8, unicode_ok=True))
        self.assertEqual("░░░░░░░░", report_term._bar(True, 8, unicode_ok=True))
        self.assertEqual("", report_term._bar(0.5, 0, unicode_ok=True))

    def test_sparkline_ascii_fallback(self):
        self.assertEqual("", report_term.sparkline([], unicode_ok=False))
        self.assertEqual("____", report_term.sparkline([0, 0, 0, 0], unicode_ok=False))
        self.assertEqual("_,-:=+*#", report_term.sparkline([0, 1, 2, 3, 4, 5, 6, 7], unicode_ok=False))
        self.assertEqual("...", report_term.sparkline([None, -1, float("nan")], unicode_ok=False))
        self.assertEqual("_..#", report_term.sparkline([0, None, -5, 100], unicode_ok=False))
        for ch in report_term.sparkline([0, 1, 2, 3, 4, 5, 6, 7, None], unicode_ok=False):
            self.assertLess(ord(ch), 128)

    def test_stream_supports_unicode_detection(self):
        class _EncStream:
            def __init__(self, encoding):
                self.encoding = encoding

        self.assertTrue(report_term._stream_supports_unicode(_EncStream("utf-8")))
        self.assertTrue(report_term._stream_supports_unicode(_EncStream(None)))
        self.assertFalse(report_term._stream_supports_unicode(_EncStream("cp1252")))
        self.assertFalse(report_term._stream_supports_unicode(_EncStream("ascii")))
        self.assertFalse(report_term._stream_supports_unicode(_EncStream("latin-1")))
        self.assertFalse(report_term._stream_supports_unicode(_EncStream("unknown-codec-xyz")))

    def test_source_and_model_share_bars_and_zero_boundaries(self):
        rows = [
            (
                "2026-11-10",
                {
                    "total": 1000,
                    "calls": 4,
                    "by_model": [("claude-opus-5.5", 750), ("deepseek-v4-pro", 250)],
                    "by_source": [("claude", 750), ("opencode", 250)],
                    "cache_read": 0,
                    "cache_write": 0,
                },
            ),
        ]
        en = _render_report("day", rows, "2026-11-10", "Today", lang="en")
        self.assertIn("By model:", en)
        self.assertIn("By source:", en)
        self.assertIn("75.0%  ██████░░", en)
        self.assertIn("25.0%  ██░░░░░░", en)
        self.assertNotIn("Cache read:", en)

        # Single item and zero total must not divide by zero.
        single_zero = [
            (
                "2026-11-10",
                {
                    "total": 0,
                    "calls": 0,
                    "by_model": [("model-a", 0)],
                    "by_source": [("claude", 0)],
                    "cache_read": 0,
                },
            ),
        ]
        zero_out = _render_report("day", single_zero, "2026-11-10", "Today", lang="en")
        self.assertIn("Total tokens: 0", zero_out)
        self.assertIn("0.0%  ░░░░░░░░", zero_out)
        self.assertNotIn("Cache read:", zero_out)

        # Empty rows.
        empty_en = _render_report("day", [], "2026-11-10", "Today", lang="en")
        self.assertIn("No data in range", empty_en)
        empty_zh = _render_report("day", [], "2026-11-10", "今天", lang="zh")
        self.assertIn("范围内无数据", empty_zh)

    def test_cjk_display_width_and_column_alignment(self):
        self.assertEqual(8, report_term._display_width("中文模型"))
        self.assertEqual(4, report_term._display_width("日期"))
        self.assertEqual(8, report_term._display_width("总 token"))
        self.assertEqual(1, report_term._display_width("e\u0301"))

        rows = [
            (
                "2026-11-10",
                {
                    "total": 1000,
                    "calls": 2,
                    "by_model": [("中文模型", 600), ("ascii-m", 400)],
                    "by_source": [("本地来源", 600), ("codex", 400)],
                    "cache_read": 200,
                },
            ),
        ]
        zh = _render_report("day", rows, "2026-11-10", "今天", lang="zh")
        lines = zh.splitlines()

        # Breakdown bars must align at the exact same terminal display column.
        bar_cols = {
            report_term._display_width(line[:line.index("█")])
            for line in lines
            if "█" in line and ("%" in line)
        }
        self.assertEqual(1, len(bar_cols))

        # Trend table header, separator, and data row must share exact display width.
        header = next(line for line in lines if "总 token" in line and "趋势" in line)
        sep = next(line for line in lines if line.strip().startswith("───"))
        data_row = next(line for line in lines if line.lstrip().startswith("11-10"))
        self.assertEqual(
            report_term._display_width(header),
            report_term._display_width(sep),
        )
        # Strip trailing now marker before comparing trend bar end column.
        data_without_mark = data_row.split(" ◀")[0]
        self.assertEqual(
            report_term._display_width(sep),
            report_term._display_width(data_without_mark),
        )

    def test_cache_read_share_summary_honest_and_bounded(self):
        rows = [
            (
                "2026-11-10",
                {
                    "total": 1000,
                    "calls": 3,
                    "by_model": [("claude-opus-5.5", 1000)],
                    "by_source": [("claude", 1000)],
                    "cache_read": 375,
                    "cache_write": 50,
                },
            ),
        ]
        zh = _render_report("day", rows, "2026-11-10", "今天", lang="zh")
        en = _render_report("day", rows, "2026-11-10", "Today", lang="en")
        self.assertIn("缓存读取：375（占总 token 37.5%）", zh)
        self.assertIn("Cache read: 375 (37.5% of total)", en)

        # Invalid or out-of-bounds cache_read values must be suppressed.
        for bad_cache, total in (
            (0, 1000),
            (-10, 1000),
            (None, 1000),
            (True, 1000),
            (float("nan"), 1000),
            (float("inf"), 1000),
            (1001, 1000),
            (10, 0),
        ):
            self.assertIsNone(
                report_term._extract_cache_read_share({"total": total, "cache_read": bad_cache})
            )
            bad_rows = [
                (
                    "2026-11-10",
                    {
                        "total": total,
                        "calls": 1,
                        "by_model": [("m", total)],
                        "cache_read": bad_cache,
                    },
                ),
            ]
            out = _render_report("day", bad_rows, "2026-11-10", "Today", lang="en")
            self.assertNotIn("Cache read:", out)

    def test_windows_cp1252_strict_encoding_en_and_zh(self):
        rows = [
            (
                "2026-11-01",
                {
                    "total": 100,
                    "calls": 1,
                    "by_model": [("model-a", 100)],
                    "by_source": [("claude", 100)],
                    "cache_read": 20,
                },
            ),
            (
                "2026-11-02",
                {
                    "total": 200,
                    "calls": 2,
                    "by_model": [("model-a", 150), ("model-b", 50)],
                    "by_source": [("claude", 150), ("opencode", 50)],
                    "cache_read": 50,
                },
            ),
            (
                "2026-11-04",
                {
                    "total": 400,
                    "calls": 4,
                    "by_model": [("model-a", 300), ("model-b", 100)],
                    "by_source": [("claude", 300), ("opencode", 100)],
                    "cache_read": 100,
                },
            ),
        ]
        # EN on strict cp1252 stream must encode losslessly as pure ASCII.
        raw_en = io.BytesIO()
        stream_en = io.TextIOWrapper(raw_en, encoding="cp1252", errors="strict")
        with mock.patch.dict(os.environ, {}, clear=True):
            with mock.patch("sys.stdout", stream_en):
                report_term.print_report("day", rows, "2026-11-04", "Today", lang="en")
        stream_en.flush()
        text_en = raw_en.getvalue().decode("cp1252")
        self.assertTrue(text_en.isascii())
        self.assertIn("> Today: 11-04", text_en)
        self.assertIn("######--", text_en)
        self.assertIn("##------", text_en)
        self.assertIn("Cache read: 100 (25.0% of total)", text_en)
        self.assertIn("< now", text_en)
        self.assertNotIn("█", text_en)
        self.assertNotIn("░", text_en)

        # Consecutive rows produce ASCII delta arrow (+100%) and pipe separator.
        seq_rows = [
            ("2026-11-01", {"total": 100, "calls": 1, "by_model": [("m", 100)]}),
            ("2026-11-02", {"total": 200, "calls": 1, "by_model": [("m", 200)]}),
            ("2026-11-03", {"total": 150, "calls": 1, "by_model": [("m", 150)]}),
        ]
        raw_seq = io.BytesIO()
        stream_seq = io.TextIOWrapper(raw_seq, encoding="cp1252", errors="strict")
        with mock.patch.dict(os.environ, {}, clear=True):
            with mock.patch("sys.stdout", stream_seq):
                report_term.print_report("day", seq_rows, "2026-11-03", "Today", lang="en")
        stream_seq.flush()
        text_seq = raw_seq.getvalue().decode("cp1252")
        self.assertIn(" | vs yesterday -25%", text_seq)
        self.assertTrue(text_seq.isascii())

        # ZH and empty rows on strict cp1252 must never raise UnicodeEncodeError.
        for lang, sample in (("zh", rows), ("zh", []), ("en", [])):
            raw = io.BytesIO()
            stream = io.TextIOWrapper(raw, encoding="cp1252", errors="strict")
            with mock.patch.dict(os.environ, {}, clear=True):
                with mock.patch("sys.stdout", stream):
                    report_term.print_report("day", sample, "2026-11-04", "Today", lang=lang)
            stream.flush()
            self.assertTrue(raw.getvalue().decode("cp1252"))


def _render_cp1252(mode, rows, focus_date, focus_label, lang="en"):
    raw = io.BytesIO()
    stream = io.TextIOWrapper(raw, encoding="cp1252", errors="strict")
    with mock.patch.dict(os.environ, {}, clear=True):
        with mock.patch("sys.stdout", stream):
            report_term.print_report(mode, rows, focus_date, focus_label, lang=lang)
    stream.flush()
    return raw.getvalue().decode("cp1252")


class ReportTermDeltaAndPeakTests(unittest.TestCase):
    def test_delta_badge_up_down_flat_en_and_zh(self):
        up_rows = [
            ("2026-11-01", _spark_summary(1000)),
            ("2026-11-02", _spark_summary(1184)),
        ]
        self.assertIn("  vs prior: ↑ +18.4%", _render_report("day", up_rows, "2026-11-02", "Today", lang="en"))
        self.assertIn("  较上期：↑ +18.4%", _render_report("day", up_rows, "2026-11-02", "今天", lang="zh"))

        down_rows = [
            ("2026-11-01", _spark_summary(1000)),
            ("2026-11-02", _spark_summary(879)),
        ]
        self.assertIn("  vs prior: ↓ -12.1%", _render_report("day", down_rows, "2026-11-02", "Today", lang="en"))
        self.assertIn("  较上期：↓ -12.1%", _render_report("day", down_rows, "2026-11-02", "今天", lang="zh"))

        flat_rows = [
            ("2026-11-01", _spark_summary(500)),
            ("2026-11-02", _spark_summary(500)),
        ]
        self.assertIn("  vs prior: → 0.0%", _render_report("day", flat_rows, "2026-11-02", "Today", lang="en"))
        self.assertIn("  较上期：→ 0.0%", _render_report("day", flat_rows, "2026-11-02", "今天", lang="zh"))

        # Tiny difference rounding to 0.0% renders honestly as flat.
        tiny_rows = [
            ("2026-11-01", _spark_summary(10_000_000_000)),
            ("2026-11-02", _spark_summary(10_000_000_001)),
        ]
        self.assertIn("  vs prior: → 0.0%", _render_report("day", tiny_rows, "2026-11-02", "Today", lang="en"))

    def test_delta_badge_suppressed_for_empty_single_first_and_prior_zero(self):
        cases = [
            ([], "2026-11-01"),
            ([("2026-11-01", _spark_summary(100))], "2026-11-01"),
            ([("2026-11-01", _spark_summary(100)), ("2026-11-02", _spark_summary(200))], "2026-11-01"),
            ([("2026-11-01", _spark_summary(0)), ("2026-11-02", _spark_summary(200))], "2026-11-02"),
            ([("2026-11-01", _spark_summary(0)), ("2026-11-02", _spark_summary(0))], "2026-11-02"),
        ]
        for rows, focus_date in cases:
            en = _render_report("day", rows, focus_date, "Today", lang="en")
            zh = _render_report("day", rows, focus_date, "今天", lang="zh")
            self.assertNotIn("vs prior:", en)
            self.assertNotIn("较上期：", zh)

    def test_delta_badge_fallback_when_focus_date_missing_from_rows(self):
        rows = [
            ("2026-11-01", _spark_summary(100)),
            ("2026-11-02", _spark_summary(150)),
        ]
        en = _render_report("day", rows, "2026-11-05", "Today", lang="en")
        self.assertIn("  vs prior: ↑ +50.0%", en)

    def test_delta_and_peak_guards_for_huge_ints_bool_nan_inf_negative(self):
        # Arbitrarily large proportional ints compute exact delta without OverflowError.
        huge_rows = [
            ("2026-11-01", {"total": 10**400, "calls": 1, "by_model": []}),
            ("2026-11-02", {"total": 3 * 10**400, "calls": 1, "by_model": []}),
        ]
        self.assertEqual((200.0, "up"), report_term._compute_period_delta(huge_rows, 1))
        self.assertEqual(3 * 10**400, report_term._find_peak_total(huge_rows))

        # Extreme ratio overflowing IEEE float returns None instead of crashing or inf%.
        overflow_rows = [
            ("2026-11-01", {"total": 1, "calls": 1, "by_model": []}),
            ("2026-11-02", {"total": 10**400, "calls": 1, "by_model": []}),
        ]
        self.assertIsNone(report_term._compute_period_delta(overflow_rows, 1))
        overflow_out = _render_report("day", overflow_rows, "2026-11-02", "Today", lang="en")
        self.assertNotIn("vs prior:", overflow_out)
        self.assertNotIn("inf%", overflow_out)

        # bool, float (including NaN/inf/-inf), None, negative int, str, non-dict are rejected.
        bad_values = [True, False, 100.0, float("nan"), float("inf"), float("-inf"), None, -5, "100"]
        for bad in bad_values:
            bad_prev = [("2026-11-01", {"total": bad}), ("2026-11-02", {"total": 100})]
            bad_curr = [("2026-11-01", {"total": 100}), ("2026-11-02", {"total": bad})]
            self.assertIsNone(report_term._compute_period_delta(bad_prev, 1))
            self.assertIsNone(report_term._compute_period_delta(bad_curr, 1))
            self.assertIsNone(report_term._find_peak_total(bad_prev))
            self.assertIsNone(report_term._find_peak_total(bad_curr))
        self.assertIsNone(report_term._extract_int_total("not-a-dict"))
        self.assertIsNone(report_term._extract_int_total(None))

        # Rendered report with bool / NaN values omits delta badge and peak marker safely.
        for bad in (True, False, float("nan"), float("inf")):
            rows = [
                ("2026-11-01", {"total": bad, "calls": 1, "by_model": []}),
                ("2026-11-02", {"total": 100, "calls": 1, "by_model": []}),
            ]
            out = _render_report("day", rows, "2026-11-02", "Today", lang="en")
            self.assertNotIn("vs prior:", out)
            self.assertNotIn("★", out)

    def test_delta_badge_color_tty_matches_plain_when_stripped(self):
        cases = [
            ([("2026-11-01", _spark_summary(100)), ("2026-11-02", _spark_summary(125))], "vs prior: ↑ +25.0%"),
            ([("2026-11-01", _spark_summary(100)), ("2026-11-02", _spark_summary(80))], "vs prior: ↓ -20.0%"),
            ([("2026-11-01", _spark_summary(100)), ("2026-11-02", _spark_summary(100))], "vs prior: → 0.0%"),
        ]
        for rows, needle in cases:
            colored = _render_report(
                "day", rows, "2026-11-02", "Today", lang="en",
                tty=True, env={"TERM": "xterm-256color"},
            )
            plain = _render_report("day", rows, "2026-11-02", "Today", lang="en", tty=False)
            self.assertEqual(plain, _ANSI_RE.sub("", colored))
            self.assertIn(needle, plain)

    def test_peak_marker_thresholds_and_coexistence_with_now(self):
        # Fewer than 2 non-zero periods suppress peak marker.
        no_peak_cases = [
            [("2026-11-01", _spark_summary(100))],
            [("2026-11-01", _spark_summary(0)), ("2026-11-02", _spark_summary(0))],
            [("2026-11-01", _spark_summary(0)), ("2026-11-02", _spark_summary(100))],
            [("2026-11-01", _spark_summary(0)), ("2026-11-02", _spark_summary(0)), ("2026-11-03", _spark_summary(100))],
        ]
        for rows in no_peak_cases:
            self.assertNotIn("★", _render_report("day", rows, rows[-1][0], "Today", lang="en"))
            self.assertNotIn("★", _render_report("day", rows, rows[-1][0], "今天", lang="zh"))

        # Peak on a non-focus row marks only the peak row.
        rows_sep = [
            ("2026-11-01", _spark_summary(100)),
            ("2026-11-02", _spark_summary(300)),
            ("2026-11-03", _spark_summary(200)),
        ]
        en_sep = _render_report("day", rows_sep, "2026-11-03", "Today", lang="en")
        row1 = next(l for l in en_sep.splitlines() if l.lstrip().startswith("11-01"))
        row2 = next(l for l in en_sep.splitlines() if l.lstrip().startswith("11-02"))
        row3 = next(l for l in en_sep.splitlines() if l.lstrip().startswith("11-03"))
        self.assertNotIn("★", row1)
        self.assertTrue(row2.endswith("█ ★"))
        self.assertTrue(row3.endswith("◀ now"))
        self.assertNotIn("★", row3)

        # Peak on focus row coexists gracefully with ◀ now / ◀ 现在.
        rows_same = [
            ("2026-11-01", _spark_summary(100)),
            ("2026-11-02", _spark_summary(200)),
            ("2026-11-03", _spark_summary(400)),
        ]
        en_same = _render_report("day", rows_same, "2026-11-03", "Today", lang="en")
        zh_same = _render_report("day", rows_same, "2026-11-03", "今天", lang="zh")
        en_focus = next(l for l in en_same.splitlines() if l.lstrip().startswith("11-03"))
        zh_focus = next(l for l in zh_same.splitlines() if l.lstrip().startswith("11-03"))
        self.assertTrue(en_focus.endswith("◀ now ★"))
        self.assertTrue(zh_focus.endswith("◀ 现在 ★"))

    def test_peak_marker_preserves_cjk_column_alignment(self):
        rows = [
            (
                "2026-11-09",
                {
                    "total": 600,
                    "calls": 2,
                    "by_model": [("中文模型", 400), ("ascii-m", 200)],
                    "by_source": [("本地来源", 600)],
                },
            ),
            (
                "2026-11-10",
                {
                    "total": 1000,
                    "calls": 3,
                    "by_model": [("中文模型", 700), ("ascii-m", 300)],
                    "by_source": [("本地来源", 1000)],
                },
            ),
        ]
        zh = _render_report("day", rows, "2026-11-10", "今天", lang="zh")
        lines = zh.splitlines()
        header = next(l for l in lines if "总 token" in l and "趋势" in l)
        sep = next(l for l in lines if l.strip().startswith("───"))
        row_prev = next(l for l in lines if l.lstrip().startswith("11-09"))
        row_peak_now = next(l for l in lines if l.lstrip().startswith("11-10"))
        self.assertTrue(row_peak_now.endswith("◀ 现在 ★"))
        self.assertEqual(report_term._display_width(header), report_term._display_width(sep))
        self.assertEqual(report_term._display_width(sep), report_term._display_width(row_prev))
        self.assertEqual(
            report_term._display_width(sep),
            report_term._display_width(row_peak_now.split(" ◀")[0]),
        )

    def test_cp1252_strict_ascii_delta_and_peak_fallbacks(self):
        up_rows = [
            ("2026-11-01", _spark_summary(1000)),
            ("2026-11-02", _spark_summary(1184)),
        ]
        up_en = _render_cp1252("day", up_rows, "2026-11-02", "Today", lang="en")
        self.assertTrue(up_en.isascii())
        self.assertIn("  vs prior: ^ +18.4%", up_en)
        up_row2 = next(l for l in up_en.splitlines() if l.lstrip().startswith("11-02"))
        self.assertTrue(up_row2.endswith("< now *"))

        down_rows = [
            ("2026-11-01", _spark_summary(1000)),
            ("2026-11-02", _spark_summary(879)),
        ]
        down_en = _render_cp1252("day", down_rows, "2026-11-02", "Today", lang="en")
        self.assertTrue(down_en.isascii())
        self.assertIn("  vs prior: v -12.1%", down_en)
        down_row1 = next(l for l in down_en.splitlines() if l.lstrip().startswith("11-01"))
        down_row2 = next(l for l in down_en.splitlines() if l.lstrip().startswith("11-02"))
        self.assertTrue(down_row1.endswith("# *"))
        self.assertTrue(down_row2.endswith("< now"))

        flat_rows = [
            ("2026-11-01", _spark_summary(500)),
            ("2026-11-02", _spark_summary(500)),
        ]
        flat_en = _render_cp1252("day", flat_rows, "2026-11-02", "Today", lang="en")
        self.assertTrue(flat_en.isascii())
        self.assertIn("  vs prior: = 0.0%", flat_en)
        for glyph in ("↑", "↓", "→", "★", "◀"):
            self.assertNotIn(glyph, up_en)
            self.assertNotIn(glyph, down_en)
            self.assertNotIn(glyph, flat_en)

        # Narrow encoding lacking only the new glyphs must still fall back.
        self.assertIn("→", report_term._UNICODE_GLYPHS)
        self.assertIn("★", report_term._UNICODE_GLYPHS)

        # ZH strict cp1252 must never raise.
        zh_out = _render_cp1252("day", up_rows, "2026-11-02", "Today", lang="zh")
        self.assertIn("^ +18.4%", zh_out)
        self.assertIn("< ", zh_out)
        self.assertIn("*", zh_out)


class ReportTermInsightsTests(unittest.TestCase):
    def test_both_insights_bilingual_and_mode_labels(self):
        rows = [
            (
                "2026-11-01",
                {
                    "total": 1_000_000,
                    "calls": 2,
                    "by_model": [("claude-opus-5.5", 700_000), ("deepseek-v4-pro", 300_000)],
                },
            ),
            (
                "2026-11-02",
                {
                    "total": 1_800_000,
                    "calls": 3,
                    "by_model": [("claude-opus-5.5", 1_231_200), ("deepseek-v4-pro", 568_800)],
                },
            ),
        ]
        # avg = 1,400,000; top model share = 1,231,200 / 1,800,000 = 68.4%
        self.assertIn(
            "  Avg/day: 1.4M tok - Top model: claude-opus-5.5 (68.4%)",
            _render_report("day", rows, "2026-11-02", "Today", lang="en"),
        )
        self.assertIn(
            "  日均：140万 tok · 主力模型：claude-opus-5.5（68.4%）",
            _render_report("day", rows, "2026-11-02", "今天", lang="zh"),
        )
        self.assertIn(
            "  Avg/week: 1.4M tok - Top model: claude-opus-5.5 (68.4%)",
            _render_report("week", rows, "2026-11-02", "This week", lang="en"),
        )
        self.assertIn(
            "  周均：140万 tok · 主力模型：claude-opus-5.5（68.4%）",
            _render_report("week", rows, "2026-11-02", "本周", lang="zh"),
        )
        self.assertIn(
            "  Avg/month: 1.4M tok - Top model: claude-opus-5.5 (68.4%)",
            _render_report("month", rows, "2026-11-02", "This month", lang="en"),
        )
        self.assertIn(
            "  月均：140万 tok · 主力模型：claude-opus-5.5（68.4%）",
            _render_report("month", rows, "2026-11-02", "本月", lang="zh"),
        )
        self.assertIn(
            "  Avg/day: 1.4M tok - Top model: claude-opus-5.5 (68.4%)",
            _render_report("all", rows, "2026-11-02", "Today", lang="en"),
        )
        self.assertIn(
            "  Avg/period: 1.4M tok - Top model: claude-opus-5.5 (68.4%)",
            _render_report("custom", rows, "2026-11-02", "Period", lang="en"),
        )
        self.assertIn(
            "  期均：140万 tok · 主力模型：claude-opus-5.5（68.4%）",
            _render_report("custom", rows, "2026-11-02", "周期", lang="zh"),
        )

    def test_single_insight_and_silent_when_insufficient(self):
        # Avg only: 2 active days, 1 model on focus day.
        avg_only = [
            ("2026-11-01", _spark_summary(1000)),
            ("2026-11-02", _spark_summary(0)),
            ("2026-11-03", _spark_summary(2000)),
        ]
        en_avg = _render_report("day", avg_only, "2026-11-03", "Today", lang="en")
        zh_avg = _render_report("day", avg_only, "2026-11-03", "今天", lang="zh")
        self.assertIn("  Avg/day: 1.5K tok\n", en_avg)
        self.assertNotIn("Top model:", en_avg)
        self.assertIn("  日均：1500 tok\n", zh_avg)
        self.assertNotIn("主力模型：", zh_avg)

        # Top model only: 1 active day, 2 non-zero models.
        model_only = [
            ("2026-11-01", _summary(("model-a", 750), ("model-b", 250))),
        ]
        en_m = _render_report("day", model_only, "2026-11-01", "Today", lang="en")
        zh_m = _render_report("day", model_only, "2026-11-01", "今天", lang="zh")
        self.assertIn("  Top model: model-a (75.0%)\n", en_m)
        self.assertNotIn("Avg/day:", en_m)
        self.assertIn("  主力模型：model-a（75.0%）\n", zh_m)
        self.assertNotIn("日均：", zh_m)

        # Completely silent cases.
        silent_cases = [
            [],
            [("2026-11-01", _spark_summary(0)), ("2026-11-02", _spark_summary(0))],
            [("2026-11-01", _spark_summary(500))],
            [("2026-11-01", _spark_summary(0)), ("2026-11-02", _spark_summary(500))],
            [("2026-11-01", _summary(("model-a", 500), ("model-a", 500)))],
            [("2026-11-01", _summary(("model-a", 500), ("model-b", 0)))],
        ]
        for rows in silent_cases:
            focus_date = rows[-1][0] if rows else "2026-11-01"
            focus_row = rows[-1] if rows else None
            self.assertIsNone(report_term._compute_report_insights(rows, "day", focus_row))
            en = _render_report("day", rows, focus_date, "Today", lang="en")
            zh = _render_report("day", rows, focus_date, "今天", lang="zh")
            self.assertNotIn("Avg/", en)
            self.assertNotIn("Top model:", en)
            self.assertNotIn("日均：", zh)
            self.assertNotIn("主力模型：", zh)

    def test_tie_break_is_deterministic_lexicographic(self):
        fwd = ("2026-11-01", _summary(("model-b", 500), ("model-a", 500)))
        rev = ("2026-11-01", _summary(("model-a", 500), ("model-b", 500)))
        self.assertEqual(
            {"avg_tokens": None, "top_model": "model-a", "top_model_share_pct": 50.0},
            report_term._compute_report_insights([fwd], "day", fwd),
        )
        self.assertEqual(
            {"avg_tokens": None, "top_model": "model-a", "top_model_share_pct": 50.0},
            report_term._compute_report_insights([rev], "day", rev),
        )

    def test_huge_ints_and_invalid_values_never_overflow_or_leak(self):
        huge_a = 10**400
        huge_b = 3 * 10**400
        huge_rows = [
            (
                "2026-11-01",
                {
                    "total": huge_a,
                    "calls": 1,
                    "by_model": [("m1", huge_a)],
                },
            ),
            (
                "2026-11-02",
                {
                    "total": huge_b,
                    "calls": 2,
                    "by_model": [("m1", 2 * 10**400), ("m2", 10**400)],
                },
            ),
        ]
        insights = report_term._compute_report_insights(huge_rows, "day", huge_rows[1])
        self.assertEqual(2 * 10**400, insights["avg_tokens"])
        self.assertEqual("m1", insights["top_model"])
        self.assertEqual(66.7, insights["top_model_share_pct"])

        compact = report_term._format_compact_tokens(
            insights["avg_tokens"], report_term.TEXT["en"]["units"]
        )
        self.assertTrue(compact.endswith("B"))
        self.assertTrue(compact[:-1].isdigit())

        # Extreme ratio overflowing float in other code paths still renders safely.
        overflow_rows = [
            ("2026-11-01", {"total": 1, "calls": 1, "by_model": []}),
            ("2026-11-02", {"total": 10**400, "calls": 1, "by_model": []}),
        ]
        out = _render_report("day", overflow_rows, "2026-11-02", "Today", lang="en")
        self.assertIn("Avg/day: ", out)

        # Invalid totals and model values are safely skipped.
        bad_values = [True, False, 100.5, float("nan"), float("inf"), float("-inf"), None, -10, "100"]
        for bad in bad_values:
            bad_rows = [
                ("2026-11-01", {"total": bad, "by_model": [("m1", bad), ("m2", 100)]}),
                ("2026-11-02", {"total": 200, "by_model": [("m1", 200), ("m2", bad)]}),
            ]
            self.assertIsNone(
                report_term._compute_report_insights(bad_rows, "day", bad_rows[1])
            )
        # Malformed containers and dict-form focus_row.
        self.assertIsNone(report_term._compute_report_insights(["bad", None, (1,)], "day", None))
        direct = report_term._compute_report_insights(
            [], "day", {"by_model": [("a", 60), ("b", 40)]}
        )
        self.assertEqual(
            {"avg_tokens": None, "top_model": "a", "top_model_share_pct": 60.0},
            direct,
        )

    def test_model_label_sanitization_truncation_and_cp1252_safety(self):
        long_name = "claude-" + ("x" * 60)
        evil_row = (
            "2026-11-01",
            {
                "total": 1000,
                "calls": 2,
                "by_model": [
                    ("\x1b[31mclaude-evil\x1b[0m\r\n\t\x07\u202e", 700),
                    ("other-model", 300),
                ],
            },
        )
        insights = report_term._compute_report_insights([evil_row], "day", evil_row)
        self.assertEqual("claude-evil", insights["top_model"])
        self.assertEqual(70.0, insights["top_model_share_pct"])

        # ANSI-only name collapses to (unknown) cleanly.
        ansi_only = (
            "2026-11-01",
            {"total": 1000, "calls": 2, "by_model": [("\x1b[31m\x1b[0m", 800), ("b", 200)]},
        )
        self.assertEqual(
            "(unknown)",
            report_term._compute_report_insights([ansi_only], "day", ansi_only)["top_model"],
        )

        # Control-char spoof of same model merges into 1 distinct model.
        spoof = (
            "2026-11-01",
            {"total": 1000, "calls": 2, "by_model": [("same\x1b[0m", 600), ("same", 400)]},
        )
        self.assertIsNone(report_term._compute_report_insights([spoof], "day", spoof))

        # Unicode line/paragraph separators are stripped cleanly.
        self.assertEqual(
            "abc",
            report_term._sanitize_model_label("a\u2028b\u2029c"),
        )

        # Long-prefix distinct models (>40 chars) aggregate before truncation.
        long_alpha = "provider-very-long-model-name-prefix-alpha"
        long_beta = "provider-very-long-model-name-prefix-beta"
        long_pair = (
            "2026-11-01",
            {"total": 2000, "calls": 2, "by_model": [(long_alpha, 1005), (long_beta, 995)]},
        )
        # 1005 / 2000 = 50.25% -> exact half-up integer rounding yields 50.3% (not 50.2%).
        pair_insights = report_term._compute_report_insights([long_pair], "day", long_pair)
        self.assertEqual(report_term._sanitize_model_label(long_alpha), pair_insights["top_model"])
        self.assertEqual(50.3, pair_insights["top_model_share_pct"])

        # Long label is truncated with ASCII ellipsis.
        truncated = report_term._sanitize_model_label(long_name)
        self.assertEqual(report_term._INSIGHT_MODEL_MAX_LEN, len(truncated))
        self.assertTrue(truncated.endswith("..."))

        # EN cp1252 strict output stays pure ASCII; color TTY strips back to plain.
        rows = [
            ("2026-11-01", _summary(("claude-opus-5.5", 1000), ("deepseek-v4-pro", 500))),
            ("2026-11-02", _summary(("claude-opus-5.5", 1500), ("deepseek-v4-pro", 500))),
        ]
        en_cp1252 = _render_cp1252("day", rows, "2026-11-02", "Today", lang="en")
        self.assertTrue(en_cp1252.isascii())
        self.assertIn("  Avg/day: 1.8K tok - Top model: claude-opus-5.5 (75.0%)", en_cp1252)

        colored = _render_report(
            "day", rows, "2026-11-02", "Today", lang="en",
            tty=True, env={"TERM": "xterm-256color"},
        )
        plain = _render_report("day", rows, "2026-11-02", "Today", lang="en", tty=False)
        self.assertEqual(plain, _ANSI_RE.sub("", colored))

        zh_cp1252 = _render_cp1252("day", rows, "2026-11-02", "Today", lang="zh")
        self.assertIn("claude-opus-5.5", zh_cp1252)


def _split_md_row(line):
    cells = []
    cur = []
    bs = 0
    for ch in line:
        if ch == "\\":
            bs += 1
            cur.append(ch)
        elif ch == "|" and bs % 2 == 0:
            cells.append("".join(cur))
            cur = []
            bs = 0
        else:
            bs = 0
            cur.append(ch)
    cells.append("".join(cur))
    return cells


def _extract_md_tables(markdown):
    tables = []
    current = []
    for line in markdown.splitlines():
        if line.startswith("|"):
            current.append(line)
        elif current:
            tables.append(current)
            current = []
    if current:
        tables.append(current)
    return tables


def _isolated_python_env(home_dir):
    env = {
        "HOME": str(home_dir),
        "USERPROFILE": str(home_dir),
        "PYTHONNOUSERSITE": "1",
    }
    for key in ("SystemRoot", "PATHEXT", "TZ"):
        if key in os.environ:
            env[key] = os.environ[key]
    return env


class ReportTermLazyAggregateTests(unittest.TestCase):
    def test_ast_has_no_top_level_aggregate_import_and_defines_getattr(self):
        source_path = SRC / "tokens_cli" / "report_term.py"
        tree = ast.parse(source_path.read_text(encoding="utf-8"), filename=str(source_path))
        has_getattr = False
        for node in tree.body:
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertNotIn("aggregate", alias.name.split("."))
            elif isinstance(node, ast.ImportFrom):
                if node.module and "aggregate" in node.module.split("."):
                    self.fail(f"unexpected top-level import from {node.module}")
                for alias in node.names:
                    self.assertNotEqual("aggregate", alias.name)
            elif isinstance(node, ast.FunctionDef) and node.name == "__getattr__":
                has_getattr = True
        self.assertTrue(has_getattr)

    def test_subprocess_cold_import_skips_aggregate_and_caches_on_access(self):
        script = (
            "import json, sys; "
            "sys.path.insert(0, sys.argv[1]); "
            "before = set(sys.modules); "
            "import tokens_cli.report_term as rt; "
            "after_import = set(sys.modules) - before; "
            "rows = ["
            "('2026-11-01', {'total': 100, 'calls': 1, 'by_model': [('m', 100)]}), "
            "('2026-11-02', {'total': 200, 'calls': 2, 'by_model': [('m', 200)]}), "
            "('2026-11-03', {'total': 300, 'calls': 3, 'by_model': [('m', 300)]}), "
            "]; "
            "md = rt.render_markdown('day', rows, focus_date='2026-11-03', lang='en'); "
            "after_render = set(sys.modules) - before; "
            "in_dict_before = 'aggregate' in rt.__dict__; "
            "agg1 = rt.aggregate; "
            "in_dict_after = 'aggregate' in rt.__dict__; "
            "agg2 = rt.aggregate; "
            "missing_ok = False; "
            "\ntry:\n _ = rt.definitely_missing_attr_xyz\nexcept AttributeError:\n missing_ok = True\n"
            "print(json.dumps({"
            "'agg_after_import': 'tokens_cli.aggregate' in after_import, "
            "'agg_after_render': 'tokens_cli.aggregate' in after_render, "
            "'in_dict_before': in_dict_before, "
            "'in_dict_after': in_dict_after, "
            "'cached_same': agg1 is agg2 and rt.__dict__['aggregate'] is agg1, "
            "'missing_ok': missing_ok, "
            "'has_spark': 'Last 3 days' in md, "
            "}))"
        )
        with tempfile.TemporaryDirectory() as tmp:
            proc = subprocess.run(
                [sys.executable, "-S", "-c", script, str(SRC)],
                env=_isolated_python_env(tmp),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(0, proc.returncode, msg=proc.stderr or proc.stdout)
            payload = json.loads(proc.stdout.strip())
            self.assertFalse(payload["agg_after_import"])
            self.assertFalse(payload["agg_after_render"])
            self.assertFalse(payload["in_dict_before"])
            self.assertTrue(payload["in_dict_after"])
            self.assertTrue(payload["cached_same"])
            self.assertTrue(payload["missing_ok"])
            self.assertTrue(payload["has_spark"])

    def test_subprocess_month_sparkline_lazy_loads_aggregate(self):
        script = (
            "import json, sys; "
            "sys.path.insert(0, sys.argv[1]); "
            "before = set(sys.modules); "
            "import tokens_cli.report_term as rt; "
            "rows = ["
            "('2026-07-01', {'total': 100, 'calls': 1, 'by_model': [('m', 100)]}), "
            "('2026-08-01', {'total': 200, 'calls': 1, 'by_model': [('m', 200)]}), "
            "('2026-10-01', {'total': 400, 'calls': 1, 'by_model': [('m', 400)]}), "
            "]; "
            "md = rt.render_markdown('month', rows, focus_date='2026-10-01', lang='zh'); "
            "after = set(sys.modules) - before; "
            "print(json.dumps({'agg_loaded': 'tokens_cli.aggregate' in after, 'md': md}))"
        )
        with tempfile.TemporaryDirectory() as tmp:
            proc = subprocess.run(
                [sys.executable, "-S", "-c", script, str(SRC)],
                env=_isolated_python_env(tmp),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(0, proc.returncode, msg=proc.stderr or proc.stdout)
            payload = json.loads(proc.stdout.strip())
            self.assertTrue(payload["agg_loaded"])
            self.assertIn("最近 4 个月  ▃▅·█  峰值 400", payload["md"])
            self.assertIn("| 2026-10 |", payload["md"])


class ReportTermMarkdownTests(unittest.TestCase):
    def test_empty_and_malformed_rows_bilingual(self):
        self.assertEqual("范围内无数据\n", report_term.render_markdown("day", [], lang="zh"))
        self.assertEqual("No data in range\n", report_term.render_markdown("day", [], lang="en"))
        self.assertEqual(
            "## Today\n\nNo data in range\n",
            report_term.render_markdown("day", [], focus_label="Today", lang="en"),
        )
        self.assertEqual(
            "范围内无数据\n",
            report_term.render_markdown("day", [None, "bad", ("2026-11-01", "not-dict")], lang="zh"),
        )

    def test_single_period_omits_spark_delta_and_peak(self):
        rows = [
            (
                "2026-11-10",
                {
                    "total": 1200,
                    "calls": 3,
                    "by_model": [("claude-opus-5.5", 1200)],
                    "by_source": [("claude", 1200)],
                    "cache_read": 300,
                },
            ),
        ]
        en = report_term.render_markdown("day", rows, focus_date="2026-11-10", focus_label="Today", lang="en")
        self.assertIn("## Today: 11-10", en)
        self.assertIn("- **Total tokens: 1,200** (3 calls)", en)
        self.assertIn("- Cache read: 300 (25.0% of total)", en)
        self.assertNotIn("Last ", en)
        self.assertNotIn("vs prior:", en)
        self.assertNotIn("★", en)
        self.assertIn("◀ now", en)
        self.assertIn("### By model", en)
        self.assertIn("### By source", en)
        self.assertIn("### Trend history (Date)", en)

        zh = report_term.render_markdown("day", rows, focus_date="2026-11-10", focus_label="今天", lang="zh")
        self.assertIn("## 今天：11-10", zh)
        self.assertIn("- **总 token：1,200** (3 次调用)", zh)
        self.assertIn("- 缓存读取：300（占总 token 25.0%）", zh)
        self.assertIn("◀ 现在", zh)
        self.assertNotIn("★", zh)

    def test_multi_period_bilingual_full_features_and_peak_star(self):
        rows = [
            (
                "2026-11-01",
                {
                    "total": 900,
                    "calls": 2,
                    "by_model": [("claude-opus-5.5", 600), ("deepseek-v4-pro", 300)],
                    "by_source": [("claude", 600), ("opencode", 300)],
                },
            ),
            (
                "2026-11-02",
                {
                    "total": 1800,
                    "calls": 4,
                    "by_model": [("claude-opus-5.5", 1200), ("deepseek-v4-pro", 600)],
                    "by_source": [("claude", 1200), ("opencode", 600)],
                    "cache_read": 450,
                },
            ),
            (
                "2026-11-03",
                {
                    "total": 1200,
                    "calls": 3,
                    "by_model": [("claude-opus-5.5", 900), ("deepseek-v4-pro", 300)],
                    "by_source": [("claude", 900), ("opencode", 300)],
                    "cache_read": 300,
                },
            ),
        ]
        en = report_term.render_markdown("day", rows, focus_date="2026-11-03", focus_label="Today", lang="en")
        self.assertIn("## Today: 11-03", en)
        self.assertIn("- **Total tokens: 1,200** (3 calls)", en)
        self.assertIn("Last 3 days  ▅█▆  Peak 1.8K · vs yesterday ↓33%", en)
        self.assertIn("- Cache read: 300 (25.0% of total)", en)
        self.assertIn("- vs prior: ↓ -33.3%", en)
        self.assertIn("- Avg/day: 1.3K tok - Top model: claude-opus-5.5 (75.0%)", en)
        row_1102 = next(line for line in en.splitlines() if line.startswith("| 11-02 |"))
        row_1103 = next(line for line in en.splitlines() if line.startswith("| 11-03 |"))
        self.assertIn("★", row_1102)
        self.assertNotIn("◀ now", row_1102)
        self.assertIn("◀ now", row_1103)
        self.assertNotIn("★", row_1103)

        zh = report_term.render_markdown("day", rows, focus_date="2026-11-02", focus_label=None, lang="zh")
        self.assertTrue(zh.startswith("## 11-02\n"))
        self.assertIn("最近 3 天  ▅█▆  峰值 1800 · 较昨日 ↑100%", zh)
        self.assertIn("- 较上期：↑ +100.0%", zh)
        self.assertIn("日均：1300 tok · 主力模型：claude-opus-5.5（66.7%）", zh)
        zh_focus = next(line for line in zh.splitlines() if line.startswith("| 11-02 |"))
        self.assertIn("◀ 现在 ★", zh_focus)

        # Every table has consistent column count across header, separator, and data rows.
        tables = _extract_md_tables(en)
        self.assertEqual(3, len(tables))
        for table in tables:
            widths = {len(_split_md_row(line)) for line in table}
            self.assertEqual(1, len(widths))

    def test_sanitizes_ansi_osc_bidi_controls_and_escapes_table_delimiters(self):
        evil_model = "\x1b[31m\x1b]0;spoof\x07\x1b]8;;https://evil\x1b\\\u202e\u2066evil|col\\m\r\n\t\u2028\u2029z"
        evil_source = "\x1b[32msrc|inject\\x\n\u202e\x07"
        evil_focus = "\x1b[1mTitle\x1b]0;x\x07\n# injected|head\\end\u202e"
        evil_period = "2026-11-01\x1b[0m|p\\q\u202e\n"
        rows = [
            (
                evil_period,
                {
                    "total": 1000,
                    "calls": 2,
                    "by_model": [(evil_model, 700), ("safe-model", 300)],
                    "by_source": [(evil_source, 1000)],
                },
            ),
        ]
        md = report_term.render_markdown(
            "day", rows, focus_date=evil_period, focus_label=evil_focus, lang="en"
        )
        # No raw escape, BEL, bidi, or Unicode line separators anywhere.
        for bad in ("\x1b", "\x07", "\u202e", "\u2066", "\u2028", "\u2029", "\r"):
            self.assertNotIn(bad, md)
        # Headings and injected Markdown line breaks stay flattened onto a single heading line.
        self.assertFalse(any(line.startswith("# injected") for line in md.splitlines()))
        self.assertIn(r"evil\|col\\mz", md)
        self.assertIn(r"src\|inject\\x", md)
        self.assertIn(r"11-01\|p\\q", md)
        self.assertIn(r"Title# injected\|head\\end", md)

        # Strict column count check across all Markdown tables.
        tables = _extract_md_tables(md)
        self.assertEqual(3, len(tables))
        self.assertEqual(5, len(_split_md_row(tables[0][0])))  # | name | total | share | -> 5 splits
        self.assertEqual(5, len(_split_md_row(tables[1][0])))
        for table in tables:
            counts = {len(_split_md_row(line)) for line in table}
            self.assertEqual(1, len(counts), msg=table)

    def test_max_models_boundaries(self):
        rows = [
            (
                "2026-11-01",
                _summary(("m-a", 400), ("m-b", 300), ("m-c", 200), ("m-d", 100)),
            ),
        ]
        md_zero = report_term.render_markdown("day", rows, focus_date="2026-11-01", lang="en", max_models=0)
        trend_zero = _extract_md_tables(md_zero)[-1]
        self.assertEqual(["", " Date ", " Total tokens ", " Note ", ""], _split_md_row(trend_zero[0]))

        md_neg = report_term.render_markdown("day", rows, focus_date="2026-11-01", lang="en", max_models=-2)
        trend_neg = _extract_md_tables(md_neg)[-1]
        self.assertEqual(trend_zero, trend_neg)

        md_bool = report_term.render_markdown("day", rows, focus_date="2026-11-01", lang="en", max_models=False)
        self.assertEqual(trend_zero, _extract_md_tables(md_bool)[-1])

        md_one = report_term.render_markdown("day", rows, focus_date="2026-11-01", lang="en", max_models=1)
        trend_one = _extract_md_tables(md_one)[-1]
        self.assertEqual(["", " Date ", " Total tokens ", " m-a ", " Note ", ""], _split_md_row(trend_one[0]))

        md_three = report_term.render_markdown("day", rows, focus_date="2026-11-01", lang="en", max_models=3)
        trend_three = _extract_md_tables(md_three)[-1]
        self.assertEqual(
            ["", " Date ", " Total tokens ", " m-a ", " m-b ", " m-c ", " Note ", ""],
            _split_md_row(trend_three[0]),
        )
        self.assertNotIn(" m-d ", trend_three[0])

    def test_nan_negative_none_graceful_degradation_and_no_path_leak(self):
        record = {
            "source": "opencode",
            "date": "2026-11-10",
            "model": "deepseek-v4.1-flash",
            "input": 10,
            "output": 20,
            "cache_read": 3,
            "cache_write": 2,
            "total": 35,
            "session": "secret-session-id",
            "cwd": "/synthetic/private-project",
        }
        clean_rows = [("2026-11-10", aggregate.summarize([record]))]
        clean_md = report_term.render_markdown("day", clean_rows, focus_date="2026-11-10", lang="en")
        self.assertNotIn("/synthetic/private-project", clean_md)
        self.assertNotIn("secret-session-id", clean_md)
        self.assertIn("deepseek-v4.1-flash", clean_md)

        dirty_rows = [
            (
                "2026-11-09",
                {"total": float("nan"), "calls": -1, "by_model": [("m-a", float("nan"))], "by_source": [("s", -5)]},
            ),
            (
                "2026-11-10",
                {"total": 0, "calls": None, "by_model": [("m-a", 0)], "by_source": [("s", None)], "cache_read": 10},
            ),
            (
                "2026-11-11",
                {"total": -50, "calls": True, "by_model": [("m-a", float("inf"))], "cache_read": float("nan")},
            ),
        ]
        dirty_md = report_term.render_markdown("day", dirty_rows, focus_date="2026-11-10", lang="en")
        self.assertNotIn("nan", dirty_md.lower())
        self.assertNotIn("inf%", dirty_md.lower())
        self.assertNotIn("Cache read:", dirty_md)
        self.assertIn("| 11-09 | — |", dirty_md)
        self.assertIn("| 11-10 | 0 |", dirty_md)
        self.assertIn("| 11-11 | — |", dirty_md)
        self.assertIn("| m-a | 0 | 0.0% |", dirty_md)
        self.assertIn("| s | — | 0.0% |", dirty_md)

    def test_r153_falsy_aggregate_inf_max_models_string_values_and_overflow_pct(self):
        class _FalsyAggregate:
            def __bool__(self):
                return False

            def add_months(self, d, n):
                called.append((d, n))
                return aggregate.add_months(d, n)

        called = []
        month_rows = [
            ("2026-09-01", {"total": 100, "calls": 1, "by_model": [("m1", 100)]}),
            ("2026-10-01", {"total": 200, "calls": 2, "by_model": [("m1", 200)]}),
            ("2026-11-01", {"total": 300, "calls": 3, "by_model": [("m1", 300)]}),
        ]
        with mock.patch.dict(report_term.__dict__, {"aggregate": _FalsyAggregate()}):
            slots = report_term._sparkline_slots("month", month_rows)
        self.assertEqual(3, len(slots))
        self.assertTrue(called)

        # max_models=inf/-inf, string numbers, and extreme float ratios must not crash or emit inf%
        weird_rows = [
            ("2026-11-09", {"total": "1000", "calls": "2", "by_model": [("m1", "500")]}),
            ("2026-11-10", {"total": 1e-308, "calls": 1, "by_model": [("m1", 1e308)]}),
        ]
        for limit in (float("inf"), float("-inf")):
            md = report_term.render_markdown("day", weird_rows, focus_date="2026-11-10", lang="en", max_models=limit)
            self.assertNotIn("inf%", md.lower())
            self.assertNotIn("nan", md.lower())


class ReportHtmlGlassA11yPrintTests(unittest.TestCase):
    def _sample_rows_30(self):
        return [
            (
                f"2026-06-{d:02d}",
                {
                    "total": 100_000 + d * 5_000,
                    "calls": 10 + d,
                    "cache_read": 40_000 + d * 1_000,
                    "by_model": [
                        ("claude-sonnet-4-5", 60_000 + d * 3_000),
                        ("gpt-5-codex", 40_000 + d * 2_000),
                    ],
                    "by_source": [
                        ("claude", 60_000 + d * 3_000),
                        ("codex", 40_000 + d * 2_000),
                    ],
                },
            )
            for d in range(1, 31)
        ]

    def _render_html(self, mode, rows, focus_date, focus_label, all_sources, lang="en", discovery=None):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(config, "OUT_DIR", tmp):
            out = report_html.write_report(
                mode, rows, focus_date, focus_label, all_sources, lang=lang, discovery=discovery,
            )
            return Path(out).read_text(encoding="utf-8")

    def test_glass_a11y_media_queries_print_and_semantics_bilingual(self):
        rows = self._sample_rows_30()
        for lang, focus_label, expected_skip in (
            ("en", "Today", "Skip to content"),
            ("zh", "今天", "跳至正文内容"),
        ):
            with self.subTest(lang=lang):
                doc = self._render_html("day", rows, "2026-06-30", focus_label, ["claude", "codex"], lang=lang)
                style = doc.split("<style>", 1)[1].split("</style>", 1)[0]
                self.assertEqual(style.count("{"), style.count("}"))

                # Apple Liquid Glass accessibility media queries (pure CSS, 0 JS).
                self.assertIn("@media (prefers-reduced-transparency: reduce){", style)
                self.assertIn("@media (prefers-contrast: more){", style)
                self.assertRegex(style, r"@media \(prefers-reduced-motion:\s*reduce\)\{")
                self.assertIn("@media print{", style)

                # Reduced transparency switches glass surfaces to opaque theme token and drops blur.
                rt_block = style.split("@media (prefers-reduced-transparency: reduce){", 1)[1].split(
                    "@media (prefers-contrast: more){", 1
                )[0]
                self.assertIn("-webkit-backdrop-filter:none", rt_block)
                self.assertIn("backdrop-filter:none", rt_block)
                self.assertIn("background-image:none", rt_block)
                self.assertIn(".page-bg{background:var(--bg)}", rt_block)

                # High contrast adapts both light/dark themes and boosts borders, focus, peak stroke.
                hc_block = style.split("@media (prefers-contrast: more){", 1)[1].split("@page{", 1)[0]
                self.assertIn("@media (prefers-color-scheme: dark){", hc_block)
                self.assertIn("--ink:#000", hc_block)
                self.assertIn("--ink:#fff", hc_block)
                self.assertIn("border-width:1.5px", hc_block)
                self.assertIn(".bar.bar-peak{stroke:var(--ink);stroke-width:1.5}", hc_block)
                self.assertIn("outline:3px solid", hc_block)

                # Reduced motion suppresses transitions, animations, scroll smoothing, and pill transforms.
                rm_block = style.split("@media (prefers-reduced-motion:reduce){", 1)[1].split(
                    "@media (prefers-reduced-transparency: reduce){", 1
                )[0]
                self.assertIn("scroll-behavior:auto!important", rm_block)
                self.assertIn("transition:none!important", rm_block)
                self.assertIn("animation:none!important", rm_block)
                self.assertIn("transform:none", rm_block)

                # Print / PDF polish.
                print_block = style.split("@media print{", 1)[1]
                self.assertRegex(print_block, r"break-inside:\s*avoid")
                self.assertIn("page-break-inside:avoid", print_block)
                self.assertIn("break-after:avoid", print_block)
                self.assertIn("print-color-adjust:exact", print_block)
                self.assertIn("backdrop-filter:none", print_block)
                self.assertIn(".skip-link{display:none!important}", print_block)
                self.assertIn("svg{max-width:100%}", print_block)

                # Semantic landmarks, skip link, table headers, SVG roles, and unique ids.
                self.assertIn(f"<html lang={lang}>", doc)
                self.assertIn('<main class="wrap">', doc)
                self.assertIn(f'<a class="skip-link" href="#content">{expected_skip}</a>', doc)
                self.assertIn('id="content"', doc)
                self.assertIn('<th scope="col"', doc)
                self.assertIn('role="img"', doc)
                self.assertIn("aria-label=", doc)
                ids = re.findall(r'\bid="([^"]+)"', doc)
                self.assertEqual(len(ids), len(set(ids)), f"duplicate ids: {ids}")

                # Zero JS, zero inline handlers, zero external URLs, strict size budget (< 40 KB < 42 KB).
                low = doc.lower()
                self.assertNotIn("<script", low)
                self.assertIsNone(re.search(r"\son[a-z]+\s*=", low))
                self.assertNotIn("http://", low)
                self.assertNotIn("https://", low)
                self.assertNotIn("xmlns", low)
                size_bytes = len(doc.encode("utf-8"))
                self.assertLess(size_bytes, 40_000, f"30-day {lang} HTML exceeded 40KB: {size_bytes}")
                self.assertLess(size_bytes, 42 * 1024)

    def test_xss_escaping_and_malformed_values_degrade_safely(self):
        evil = '<script>alert(1)</script>" onmouseover="x'
        dirty_rows = [
            (
                evil,
                {
                    "total": float("nan"),
                    "calls": -3,
                    "cache_read": float("inf"),
                    "by_model": [(evil, float("inf")), ("ok", -1)],
                    "by_source": [(evil, None), ("claude", True)],
                },
            ),
            "not-a-tuple",
            ("2026-06-02", "not-a-dict"),
        ]
        doc = self._render_html("day", dirty_rows, "2026-06-02", evil, [evil], lang="en", discovery=evil)
        low = doc.lower()
        self.assertNotIn("<script", low)
        self.assertNotIn('onmouseover="x', low)
        self.assertNotIn("nan", low)
        self.assertNotIn("inf%", low)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", doc)
        self.assertIn('href="#content"', doc)

    def test_cold_import_skips_heavy_modules(self):
        script = (
            "import json, sys; "
            "sys.path.insert(0, sys.argv[1]); "
            "before = set(sys.modules); "
            "import tokens_cli.report_html; "
            "loaded = sorted(set(sys.modules) - before); "
            "print(json.dumps(loaded))"
        )
        with tempfile.TemporaryDirectory() as tmp:
            proc = subprocess.run(
                [sys.executable, "-S", "-c", script, str(SRC)],
                env=_isolated_python_env(tmp),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(0, proc.returncode, msg=proc.stderr or proc.stdout)
            loaded = set(json.loads(proc.stdout.strip()))
            for forbidden in (
                "sqlite3",
                "http",
                "ssl",
                "socket",
                "tokens_cli.aggregate",
                "tokens_cli.dashboard",
                "tokens_cli.readers",
            ):
                self.assertNotIn(forbidden, loaded)


if __name__ == "__main__":
    unittest.main()
