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


if __name__ == "__main__":
    unittest.main()
