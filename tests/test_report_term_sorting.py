from tests import _hermetic  # noqa: F401
import io
import os
import re
import sys
import unittest
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
sys.path.insert(0, str(SRC))

from tokens_cli import aggregate, readers, report_term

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


if __name__ == "__main__":
    unittest.main()
