"""Offline and terminal tests for tokens_cli.watch_cli."""

from __future__ import annotations

import contextlib
from decimal import Decimal
import errno
import io
import json
import os
import re
import stat
import sys
import tempfile
import unittest
from typing import Any, Callable, Dict, List, Optional, Tuple
from unittest import mock

from tests import _hermetic  # noqa: F401
from tokens_cli import budget_cli, watch_cli


_BOX_DRAWING_RE = re.compile(r"[\u2500-\u257f]")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_DASH_RE = re.compile(r"[-—–]")
_NAN_INF_RE = re.compile(r"\b(?:nan|inf|infinity)\b", re.IGNORECASE)


class _NonTtyStringIO(io.StringIO):
    """StringIO stream that explicitly reports isatty() as False."""

    def isatty(self) -> bool:
        return False


def _make_snapshot(**overrides: Any) -> Dict[str, Any]:
    """Build a valid watch snapshot matching the /api/line contract."""
    snap: Dict[str, Any] = {
        "has_snapshot": True,
        "day": "2026-11-12",
        "timezone": "UTC",
        "cost_usd": 1.00,
        "month_cost_usd": 12.50,
        "tokens": 10000,
        "top_source": "claude_code",
        "top_source_label": "Claude",
        "top_share": 0.75,
        "unpriced_share": 0.0,
        "delta_pct": 10.0,
        "baseline_days": 7,
        "generated_at": "2026-11-12T10:00:00+00:00",
        "budget": None,
    }
    snap.update(overrides)
    return snap


def _find_control_chars(text: str) -> List[str]:
    """Return any raw C0/C1 control characters (excluding newline)."""
    found: List[str] = []
    for ch in text:
        code = ord(ch)
        if (code < 32 and ch != "\n") or (0x7F <= code <= 0x9F):
            found.append(repr(ch))
    return found


def _patch_fetch_line(mock_fn: Callable[..., Any]):
    return mock.patch.object(watch_cli, "fetch_line", side_effect=mock_fn)


def _invoke_watch_non_tty(argv: List[str]) -> Tuple[int, str, str]:
    """Invoke the watch CLI with non-TTY streams and capture exit code/output."""
    stdin_buf = _NonTtyStringIO("")
    stdout_buf = _NonTtyStringIO()
    stderr_buf = _NonTtyStringIO()
    exit_code = 0

    with mock.patch.object(sys, "stdin", stdin_buf), \
            contextlib.redirect_stdout(stdout_buf), \
            contextlib.redirect_stderr(stderr_buf):
        exit_code = watch_cli.run_cli(["watch", *argv])

    return exit_code, stdout_buf.getvalue(), stderr_buf.getvalue()


class WatchCliTests(unittest.TestCase):
    """Hermetic offline tests for watch_cli rendering and CLI behavior."""

    def _assert_no_control_chars(self, text: str) -> None:
        bad = _find_control_chars(text)
        self.assertEqual(
            bad,
            [],
            f"Unexpected control characters leaked into output: {bad!r}",
        )

    def test_render_frame_handles_empty_and_none_snapshots(self) -> None:
        cases: List[Optional[Dict[str, Any]]] = [
            None,
            {},
            {"has_snapshot": False},
            {
                "has_snapshot": True,
                "day": None,
                "timezone": None,
                "cost_usd": None,
                "month_cost_usd": None,
                "tokens": None,
                "top_source": None,
                "top_source_label": None,
                "top_share": None,
                "unpriced_share": None,
                "delta_pct": None,
                "baseline_days": None,
                "generated_at": None,
                "budget": None,
            },
        ]
        for snap in cases:
            with self.subTest(snap=snap):
                frame = watch_cli.render_frame(snap, None, width=80, lang="en")
                self.assertIsInstance(frame, str)
                self.assertTrue(frame.strip())
                self._assert_no_control_chars(frame)
                self.assertIsNone(_NAN_INF_RE.search(frame))

    def test_render_frame_sanitizes_control_characters(self) -> None:
        malicious = _make_snapshot(
            day="2026-11-12\x1b[2J",
            timezone="UTC\x1b[1m\x07",
            top_source="claude\x00\r\x1b[31m",
            top_source_label="\x1b[31mClaude\x1b[0m\x1b]0;injected\x07\r\x9b2J",
            generated_at="2026-11-12T10:00:00+00:00\x1b[K",
        )
        for lang in ("en", "zh"):
            with self.subTest(lang=lang):
                frame = watch_cli.render_frame(malicious, None, width=80, lang=lang)
                self.assertIsInstance(frame, str)
                self.assertTrue(frame.strip())
                self._assert_no_control_chars(frame)
                self.assertNotIn("\x1b", frame)

    def test_render_frame_computes_rates_for_valid_same_day_delta(self) -> None:
        previous = _make_snapshot(
            day="2026-11-12",
            generated_at="2026-11-12T10:00:00+00:00",
            tokens=10000,
            cost_usd=1.00,
            unpriced_share=0.0,
        )
        current = _make_snapshot(
            day="2026-11-12",
            generated_at="2026-11-12T10:10:00+00:00",
            tokens=22000,
            cost_usd=1.75,
            unpriced_share=0.0,
        )
        # Over 10 minutes: +12,000 tokens -> 1,200 tok/min; +$0.75 -> $4.50/h.
        frame_with_prev = watch_cli.render_frame(
            current, previous, width=80, lang="en"
        )
        frame_without_prev = watch_cli.render_frame(
            current, None, width=80, lang="en"
        )
        self._assert_no_control_chars(frame_with_prev)
        self.assertNotEqual(frame_with_prev, frame_without_prev)
        self.assertIsNotNone(
            re.search(r"(?:1,?200|1\.20?\s*[kK])", frame_with_prev),
            f"Expected tokens/min rate (~1200) in frame:\n{frame_with_prev}",
        )
        self.assertIsNotNone(
            re.search(r"4\.50?", frame_with_prev),
            f"Expected USD/h rate (~4.50) in frame:\n{frame_with_prev}",
        )

    def test_render_frame_suppresses_rates_when_time_does_not_advance(self) -> None:
        current = _make_snapshot(
            day="2026-11-12",
            generated_at="2026-11-12T10:10:00+00:00",
            tokens=22000,
            cost_usd=1.75,
            unpriced_share=0.0,
        )
        previous_duplicate = _make_snapshot(
            day="2026-11-12",
            generated_at="2026-11-12T10:10:00+00:00",
            tokens=10000,
            cost_usd=1.00,
            unpriced_share=0.0,
        )
        previous_backwards = _make_snapshot(
            day="2026-11-12",
            generated_at="2026-11-12T10:20:00+00:00",
            tokens=10000,
            cost_usd=1.00,
            unpriced_share=0.0,
        )
        for label, prev in (
            ("duplicate_timestamp", previous_duplicate),
            ("backwards_timestamp", previous_backwards),
        ):
            with self.subTest(case=label):
                frame = watch_cli.render_frame(current, prev, width=80, lang="en")
                self._assert_no_control_chars(frame)
                self.assertIsNone(_NAN_INF_RE.search(frame))
                self.assertIsNotNone(_DASH_RE.search(frame))
                self.assertIsNone(
                    re.search(r"(?:1,?200|1\.20?\s*[kK])", frame),
                    f"Fake tokens/min rate leaked for {label}:\n{frame}",
                )
                self.assertIsNone(
                    re.search(r"4\.50?", frame),
                    f"Fake USD/h rate leaked for {label}:\n{frame}",
                )

    def test_render_frame_suppresses_rates_across_day_and_unpriced(self) -> None:
        prev_day = _make_snapshot(
            day="2026-11-11",
            generated_at="2026-11-11T23:55:00+00:00",
            tokens=10000,
            cost_usd=1.00,
            unpriced_share=0.0,
        )
        next_day = _make_snapshot(
            day="2026-11-12",
            generated_at="2026-11-12T00:05:00+00:00",
            tokens=22000,
            cost_usd=1.75,
            unpriced_share=0.0,
        )
        cross_day_frame = watch_cli.render_frame(
            next_day, prev_day, width=80, lang="en"
        )
        self._assert_no_control_chars(cross_day_frame)
        self.assertIsNotNone(_DASH_RE.search(cross_day_frame))
        self.assertIsNone(re.search(r"(?:1,?200|1\.20?\s*[kK])", cross_day_frame))
        self.assertIsNone(re.search(r"4\.50?", cross_day_frame))

        prev_priced = _make_snapshot(
            day="2026-11-12",
            generated_at="2026-11-12T10:00:00+00:00",
            tokens=10000,
            cost_usd=1.00,
            unpriced_share=0.0,
        )
        curr_unpriced = _make_snapshot(
            day="2026-11-12",
            generated_at="2026-11-12T10:10:00+00:00",
            tokens=22000,
            cost_usd=1.75,
            unpriced_share=0.25,
        )
        unpriced_frame = watch_cli.render_frame(
            curr_unpriced, prev_priced, width=80, lang="en"
        )
        self._assert_no_control_chars(unpriced_frame)
        self.assertIsNotNone(_DASH_RE.search(unpriced_frame))
        self.assertIsNone(
            re.search(r"4\.50?", unpriced_frame),
            f"USD/h rate should be suppressed when unpriced_share > 0:\n{unpriced_frame}",
        )

    def test_render_frame_bilingual_and_ascii_borders(self) -> None:
        snap = _make_snapshot(tokens=42000, cost_usd=1.23, top_source_label="Claude")
        frame_en = watch_cli.render_frame(snap, None, width=80, lang="en")
        frame_zh = watch_cli.render_frame(snap, None, width=80, lang="zh")
        frame_narrow = watch_cli.render_frame(snap, None, width=60, lang="en")

        for frame in (frame_en, frame_zh, frame_narrow):
            self.assertIsInstance(frame, str)
            self.assertTrue(frame.strip())
            self._assert_no_control_chars(frame)
            self.assertIsNone(
                _BOX_DRAWING_RE.search(frame),
                f"Expected pure ASCII borders or borderless output:\n{frame}",
            )

        self.assertNotEqual(frame_en, frame_zh)
        self.assertIsNotNone(
            _CJK_RE.search(frame_zh),
            f"Expected Chinese labels in lang='zh' output:\n{frame_zh}",
        )

    def test_non_tty_outputs_single_frame_without_ansi(self) -> None:
        mock_fetch = mock.Mock(
            return_value=(_make_snapshot(tokens=15000, cost_usd=0.85), None)
        )
        with _patch_fetch_line(mock_fetch):
            code, stdout, stderr = _invoke_watch_non_tty(
                ["--interval", "1", "--lang", "en"]
            )

        self.assertEqual(code, 0, f"Unexpected failure; stderr={stderr!r}")
        self.assertEqual(mock_fetch.call_count, 1)
        self.assertTrue(stdout.strip())
        self._assert_no_control_chars(stdout)
        self.assertNotIn("\x1b", stdout)

    def test_demo_mode_is_offline_and_marked_synthetic(self) -> None:
        def _forbid_network(*args: Any, **kwargs: Any) -> Any:
            raise AssertionError("fetch_line must not be called in --demo mode")

        mock_fetch = mock.Mock(side_effect=_forbid_network)
        with _patch_fetch_line(mock_fetch):
            code_en, out_en, err_en = _invoke_watch_non_tty(
                ["--demo", "--once", "--lang", "en"]
            )
            code_zh, out_zh, err_zh = _invoke_watch_non_tty(
                ["--demo", "--once", "--lang", "zh"]
            )

        self.assertEqual(code_en, 0, f"EN demo failed; stderr={err_en!r}")
        self.assertEqual(code_zh, 0, f"ZH demo failed; stderr={err_zh!r}")
        self.assertEqual(mock_fetch.call_count, 0)
        self._assert_no_control_chars(out_en)
        self._assert_no_control_chars(out_zh)
        self.assertIsNotNone(
            re.search(
                r"(?:demo|synthetic|sample|simulated|mock)", out_en, re.IGNORECASE
            ),
            f"Expected synthetic/demo marker in EN demo output:\n{out_en}",
        )
        self.assertIsNotNone(
            re.search(r"(?:演示|合成|示例|模拟|demo)", out_zh, re.IGNORECASE),
            f"Expected synthetic/demo marker in ZH demo output:\n{out_zh}",
        )

    def test_once_mode_renders_mocked_snapshot_and_returns_zero(self) -> None:
        mock_fetch = mock.Mock(
            return_value=(_make_snapshot(
                tokens=42000,
                cost_usd=1.23,
                top_source_label="Claude",
            ), None)
        )
        with _patch_fetch_line(mock_fetch):
            code, stdout, stderr = _invoke_watch_non_tty(
                ["--once", "--port", "8765", "--lang", "en"]
            )

        self.assertEqual(code, 0, f"Unexpected failure; stderr={stderr!r}")
        self.assertEqual(mock_fetch.call_count, 1)
        self.assertTrue(stdout.strip())
        self._assert_no_control_chars(stdout)
        self.assertIn("Claude", stdout)
        self.assertIn("1.23", stdout)

    def test_once_mode_connection_failure_returns_one_with_serve_hint(self) -> None:
        mock_fetch = mock.Mock(return_value=(None, "unavailable"))
        with _patch_fetch_line(mock_fetch):
            code, stdout, stderr = _invoke_watch_non_tty(
                ["--once", "--port", "8765", "--lang", "en"]
            )

        combined = f"{stdout}\n{stderr}"
        self.assertEqual(code, 1)
        self.assertEqual(mock_fetch.call_count, 1)
        self._assert_no_control_chars(combined)
        self.assertIn("tokens serve", combined.lower())

    def test_compute_rates_and_render_reject_booleans(self) -> None:
        previous = _make_snapshot(
            day="2026-11-12",
            generated_at="2026-11-12T10:00:00+00:00",
            tokens=0,
            cost_usd=0.0,
            unpriced_share=0.0,
        )
        current = _make_snapshot(
            day="2026-11-12",
            generated_at="2026-11-12T10:10:00+00:00",
            tokens=True,
            cost_usd=True,
            unpriced_share=False,
        )
        self.assertEqual(watch_cli._compute_rates(current, previous), (None, None))
        frame = watch_cli.render_frame(current, previous, width=True, lang="en")
        self.assertTrue(len(frame.splitlines()[0]) == watch_cli.DEFAULT_WIDTH)
        self.assertIn("Token rate", frame)
        self.assertNotIn("0.1 /min", frame)
        self.assertNotIn("6.00/h", frame)

    def test_run_cli_zh_cp1252_stream_does_not_crash(self) -> None:
        raw_out = io.BytesIO()
        raw_err = io.BytesIO()
        stdout_cp1252 = io.TextIOWrapper(raw_out, encoding="cp1252", errors="strict")
        stderr_cp1252 = io.TextIOWrapper(raw_err, encoding="cp1252", errors="strict")
        stdin_buf = _NonTtyStringIO("")
        with mock.patch.object(sys, "stdin", stdin_buf), \
                mock.patch.object(sys, "stdout", stdout_cp1252), \
                mock.patch.object(sys, "stderr", stderr_cp1252):
            code = watch_cli.run_cli(["watch", "--demo", "--once", "--lang", "zh"])
        stdout_cp1252.flush()
        stderr_cp1252.flush()
        self.assertEqual(code, 0)
        decoded = raw_out.getvalue().decode("cp1252")
        self.assertIn("tokens watch", decoded)

    def test_readonly_budget_loading_and_degradation(self) -> None:
        cases: List[Tuple[str, Any, Optional[Dict[str, Any]]]] = [
            ("missing", None, None),
            ("empty_dict", {}, None),
            ("non_dict", "not-a-dict", None),
            ("negative_limit", {"monthly_usd": -10.0, "warn_percent": 80}, None),
            ("zero_limit", {"daily_usd": 0, "warn_percent": 80}, None),
            ("nan_limit", {"monthly_usd": float("nan"), "warn_percent": 80}, None),
            ("bool_limit", {"monthly_usd": True, "warn_percent": 80}, None),
            (
                "monthly_only",
                {
                    "schema": 1,
                    "monthly_usd": 100.0,
                    "daily_usd": None,
                    "warn_percent": 80,
                    "updated_at": "2026-11-12T00:00:00Z",
                    "path": "/secret/local/budget-v1.json",
                },
                {"monthly_usd": 100.0, "daily_usd": None, "warn_percent": 80.0},
            ),
            (
                "both_limits_bad_warn",
                {"monthly_usd": 200.0, "daily_usd": 10.0, "warn_percent": 999},
                {"monthly_usd": 200.0, "daily_usd": 10.0, "warn_percent": 80.0},
            ),
        ]
        for label, raw, expected in cases:
            with self.subTest(case=label):
                with mock.patch.object(budget_cli, "load_budget", return_value=raw), \
                        mock.patch.object(
                            budget_cli,
                            "save_budget",
                            side_effect=AssertionError("save_budget must not be called"),
                        ):
                    got = watch_cli._load_readonly_budget_config()
                    self.assertEqual(got, expected)

        with mock.patch.object(budget_cli, "load_budget", side_effect=OSError("boom")):
            self.assertIsNone(watch_cli._load_readonly_budget_config())

    def test_budget_bar_statuses_and_no_budget_flag(self) -> None:
        base_snap = _make_snapshot(cost_usd=6.4, month_cost_usd=42.5, budget=None)
        status_cases = [
            ({"monthly_usd": 100.0, "daily_usd": None, "warn_percent": 80.0}, "[OK]"),
            ({"monthly_usd": 50.0, "daily_usd": None, "warn_percent": 80.0}, "[WARN]"),
            ({"monthly_usd": 40.0, "daily_usd": None, "warn_percent": 80.0}, "[OVER]"),
            ({"monthly_usd": None, "daily_usd": 10.0, "warn_percent": 80.0}, "[OK]"),
            ({"monthly_usd": None, "daily_usd": 8.0, "warn_percent": 80.0}, "[WARN]"),
            ({"monthly_usd": None, "daily_usd": 5.0, "warn_percent": 80.0}, "[OVER]"),
        ]
        for cfg, expected_badge in status_cases:
            with self.subTest(cfg=cfg, expected=expected_badge):
                for lang in ("en", "zh"):
                    frame = watch_cli.render_frame(
                        base_snap, None, width=80, lang=lang, budget_cfg=cfg
                    )
                    self.assertIn(expected_badge, frame)
                    self.assertIsNotNone(re.search(r"\[[#-]{8,10}\]", frame))
                    self._assert_no_control_chars(frame)

        # --no-budget suppresses both disk read and budget row
        snap_with_budget = _make_snapshot(
            cost_usd=6.4,
            month_cost_usd=42.5,
            budget={
                "monthly_usd": 100.0,
                "month_spent_usd": 42.5,
                "month_percent": 42.5,
                "daily_usd": 10.0,
                "today_spent_usd": 6.4,
                "daily_percent": 64.0,
                "warn_percent": 80.0,
                "warn": False,
            },
        )
        with _patch_fetch_line(mock.Mock(return_value=(snap_with_budget, None))), \
                mock.patch.object(
                    budget_cli,
                    "load_budget",
                    side_effect=AssertionError("load_budget must not be called with --no-budget"),
                ):
            code, stdout, stderr = _invoke_watch_non_tty(["--once", "--no-budget"])
        self.assertEqual(code, 0, f"stderr={stderr!r}")
        self.assertNotIn("Budget", stdout)

    def test_burn_rate_calculation_and_midnight_clamp(self) -> None:
        midnight = _make_snapshot(
            day="2026-11-12",
            timezone="UTC",
            generated_at="2026-11-12T00:00:00+00:00",
            cost_usd=1.0,
        )
        rate, eod = watch_cli._compute_burn_rate(midnight)
        self.assertEqual(rate, 4.0)
        self.assertEqual(eod, 96.0)

        early = _make_snapshot(
            day="2026-11-12",
            timezone="UTC",
            generated_at="2026-11-12T00:05:00+00:00",
            cost_usd=0.5,
        )
        rate, eod = watch_cli._compute_burn_rate(early)
        self.assertEqual(rate, 2.0)
        self.assertEqual(eod, 48.0)

        midday = _make_snapshot(
            day="2026-11-12",
            timezone="UTC",
            generated_at="2026-11-12T10:00:00+00:00",
            cost_usd=1.62,
        )
        rate, eod = watch_cli._compute_burn_rate(midday)
        self.assertAlmostEqual(rate, 0.162, places=6)
        self.assertAlmostEqual(eod, 3.888, places=6)
        frame_en = watch_cli.render_frame(midday, None, width=80, lang="en")
        frame_zh = watch_cli.render_frame(midday, None, width=80, lang="zh")
        self.assertIn("Burn", frame_en)
        self.assertIn("$0.16/h", frame_en)
        self.assertIn("Est EOD $3.89", frame_en)
        self.assertIn("燃烧率", frame_zh)
        self.assertIn("预计当日 $3.89", frame_zh)

        zero_cost = _make_snapshot(
            day="2026-11-12",
            timezone="UTC",
            generated_at="2026-11-12T12:00:00+00:00",
            cost_usd=0.0,
        )
        self.assertEqual(watch_cli._compute_burn_rate(zero_cost), (0.0, 0.0))

        # Invalid or mismatched inputs return (None, None)
        self.assertEqual(
            watch_cli._compute_burn_rate(_make_snapshot(cost_usd=True)), (None, None)
        )
        self.assertEqual(
            watch_cli._compute_burn_rate(_make_snapshot(cost_usd=float("nan"))),
            (None, None),
        )
        self.assertEqual(
            watch_cli._compute_burn_rate(
                _make_snapshot(day="2026-11-11", generated_at="2026-11-12T10:00:00+00:00")
            ),
            (None, None),
        )

    def test_burn_rate_respects_snapshot_timezone(self) -> None:
        # 2026-11-12T02:00:00+00:00 == 2026-11-12T10:00:00+08:00 in Asia/Shanghai
        snap = _make_snapshot(
            day="2026-11-12",
            timezone="Asia/Shanghai",
            generated_at="2026-11-12T02:00:00+00:00",
            cost_usd=2.50,
        )
        rate, eod = watch_cli._compute_burn_rate(snap)
        if rate is not None:
            self.assertAlmostEqual(rate, 0.25, places=6)
            self.assertAlmostEqual(eod, 6.0, places=6)

    def test_alert_usd_validation_and_exit_two(self) -> None:
        for valid, expected in (
            ("10", Decimal("10")),
            ("1.50", Decimal("1.50")),
            ("0.25", Decimal("0.25")),
            (".5", Decimal("0.5")),
        ):
            with self.subTest(valid=valid):
                self.assertEqual(watch_cli.parse_alert_usd(valid), expected)

        invalid_values = [
            "",
            "0",
            "0.0",
            "0.00",
            "-1",
            "-0.50",
            "+1",
            "NaN",
            "nan",
            "inf",
            "-inf",
            "Infinity",
            "1e2",
            "1_000",
            "１０",
            "$10",
            "10.",
            ".",
            " 10",
            "10 ",
            "abc",
            "1000000001",
        ]
        for bad in invalid_values:
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    watch_cli.parse_alert_usd(bad)

        for bad in ("-5", "0", "NaN", "inf", "１０"):
            with self.subTest(cli_bad=bad, lang="en"):
                code, stdout, stderr = _invoke_watch_non_tty(
                    ["--demo", "--once", "--alert-usd", bad, "--lang", "en"]
                )
                self.assertEqual(code, 2, f"bad={bad!r} stdout={stdout!r} stderr={stderr!r}")
                self.assertEqual(stdout, "")
                self.assertEqual(len(stderr.strip().splitlines()), 1)
                self.assertIn("--alert-usd", stderr)

            with self.subTest(cli_bad=bad, lang="zh"):
                code, stdout, stderr = _invoke_watch_non_tty(
                    ["--demo", "--once", "--alert-usd", bad, "--lang", "zh"]
                )
                self.assertEqual(code, 2, f"bad={bad!r} stdout={stdout!r} stderr={stderr!r}")
                self.assertEqual(stdout, "")
                self.assertEqual(len(stderr.strip().splitlines()), 1)
                self.assertIsNotNone(_CJK_RE.search(stderr))

    def test_alert_banner_exact_decimal_boundary_and_bilingual(self) -> None:
        snap = _make_snapshot(cost_usd=1.00)
        below = watch_cli.render_frame(
            snap, None, width=80, lang="en", alert_usd=Decimal("1.01")
        )
        equal_en = watch_cli.render_frame(
            snap, None, width=80, lang="en", alert_usd=Decimal("1.00")
        )
        equal_zh = watch_cli.render_frame(
            snap, None, width=80, lang="zh", alert_usd=Decimal("1.00")
        )
        equal_compact = watch_cli.render_frame(
            snap, None, width=50, lang="en", alert_usd=Decimal("1.00"), compact=True
        )
        self.assertNotIn("ALERT:", below)
        self.assertIn("ALERT: spend $1.00 reached limit $1.00", equal_en)
        self.assertIn("告警：花费 $1.00 已达到上限 $1.00", equal_zh)
        self.assertIn("ALERT $1.00>=$1.00", equal_compact)
        for frame in (below, equal_en, equal_zh, equal_compact):
            self._assert_no_control_chars(frame)

    def test_bell_tracker_edge_triggered(self) -> None:
        tracker = watch_cli._BellTracker(enabled=True)
        self.assertFalse(tracker.update(False, ok=True))
        self.assertTrue(tracker.update(True, ok=True))
        self.assertFalse(tracker.update(True, ok=True))
        # Transient poll failure must not reset active state or re-ring
        self.assertFalse(tracker.update(False, ok=False))
        self.assertFalse(tracker.update(True, ok=True))
        # Dropping below threshold and crossing again rings once more
        self.assertFalse(tracker.update(False, ok=True))
        self.assertTrue(tracker.update(True, ok=True))
        self.assertFalse(tracker.update(True, ok=True))

        disabled = watch_cli._BellTracker(enabled=False)
        self.assertFalse(disabled.update(True, ok=True))

    def test_bell_live_tty_rings_once_across_multiple_alert_frames(self) -> None:
        snaps = [
            (_make_snapshot(cost_usd=0.50), True),
            (_make_snapshot(cost_usd=1.20), True),
            (_make_snapshot(cost_usd=1.50), True),
            ({"has_snapshot": False, "error": "timeout"}, False),
            (_make_snapshot(cost_usd=2.00), True),
        ]
        poll_iter = iter(snaps)
        quit_answers = iter([False, False, False, False, True])
        stdout_buf = _NonTtyStringIO()
        stdin_buf = _NonTtyStringIO()

        with mock.patch.object(sys, "stdout", stdout_buf), \
                mock.patch.object(sys, "stdin", stdin_buf), \
                mock.patch.object(watch_cli, "_poll_snapshot", side_effect=lambda *a, **k: next(poll_iter)), \
                mock.patch.object(watch_cli, "_load_readonly_budget_config", return_value=None), \
                mock.patch.object(watch_cli, "_wait_or_quit_posix", side_effect=lambda *a, **k: next(quit_answers)), \
                mock.patch.object(watch_cli, "_wait_or_quit_windows", side_effect=lambda *a, **k: next(quit_answers)):
            code = watch_cli._run_live_tty(
                port=8765,
                interval=1.0,
                lang="en",
                demo=False,
                alert_usd=Decimal("1.00"),
                bell=True,
                compact=True,
            )

        self.assertEqual(code, 0)
        out = stdout_buf.getvalue()
        self.assertEqual(out.count("\a"), 1, f"Expected exactly 1 bell; got {out.count(chr(7))}")

    def test_bell_once_and_json_behavior(self) -> None:
        code_hit, out_hit, _ = _invoke_watch_non_tty(
            ["--demo", "--once", "--alert-usd", "1.00", "--bell"]
        )
        self.assertEqual(code_hit, 0)
        self.assertEqual(out_hit.count("\a"), 1)

        code_miss, out_miss, _ = _invoke_watch_non_tty(
            ["--demo", "--once", "--alert-usd", "9.99", "--bell"]
        )
        self.assertEqual(code_miss, 0)
        self.assertEqual(out_miss.count("\a"), 0)

        code_json, out_json, _ = _invoke_watch_non_tty(
            ["--demo", "--once", "--json", "--alert-usd", "1.00", "--bell"]
        )
        self.assertEqual(code_json, 0)
        self.assertNotIn("\a", out_json)
        data = json.loads(out_json)
        self.assertTrue(data["alert_triggered"])

    def test_compact_mode_narrow_width_and_cp1252_ascii(self) -> None:
        snap = _make_snapshot(
            cost_usd=2.50,
            month_cost_usd=60.0,
            top_source_label="Claude Code Extra Long Name",
            budget=None,
        )
        cfg = {"monthly_usd": 100.0, "daily_usd": 5.0, "warn_percent": 80.0}
        for width in (40, 50, 56):
            with self.subTest(width=width):
                frame_en = watch_cli.render_frame(
                    snap,
                    None,
                    width=width,
                    lang="en",
                    budget_cfg=cfg,
                    alert_usd=Decimal("1.00"),
                    compact=True,
                )
                for line in frame_en.splitlines():
                    self.assertLessEqual(
                        watch_cli._display_width(line),
                        width,
                        f"Line exceeded width {width}: {line!r}",
                    )
                frame_en.encode("ascii")
                frame_en.encode("cp1252")
                self._assert_no_control_chars(frame_en)

                frame_zh = watch_cli.render_frame(
                    snap,
                    None,
                    width=width,
                    lang="zh",
                    budget_cfg=cfg,
                    alert_usd=Decimal("1.00"),
                    compact=True,
                )
                for line in frame_zh.splitlines():
                    self.assertLessEqual(watch_cli._display_width(line), width)
                self._assert_no_control_chars(frame_zh)

        # CLI --compact caps non-TTY frame width under 60 columns and stays cp1252-safe
        raw_out = io.BytesIO()
        raw_err = io.BytesIO()
        stdout_cp1252 = io.TextIOWrapper(raw_out, encoding="cp1252", errors="strict")
        stderr_cp1252 = io.TextIOWrapper(raw_err, encoding="cp1252", errors="strict")
        stdin_buf = _NonTtyStringIO("")
        with mock.patch.object(sys, "stdin", stdin_buf), \
                mock.patch.object(sys, "stdout", stdout_cp1252), \
                mock.patch.object(sys, "stderr", stderr_cp1252):
            code = watch_cli.run_cli(
                ["watch", "--demo", "--once", "--compact", "--alert-usd", "1.00"]
            )
        stdout_cp1252.flush()
        stderr_cp1252.flush()
        self.assertEqual(code, 0)
        decoded = raw_out.getvalue().decode("cp1252")
        self.assertIn("ALERT", decoded)
        for line in decoded.splitlines():
            self.assertLess(watch_cli._display_width(line), 60)

    def test_json_output_fields_no_nan_and_no_path_leak(self) -> None:
        fake_path = os.path.join("secret_home_dir", "budget-v1.json")
        raw_cfg = {
            "monthly_usd": 100.0,
            "daily_usd": 5.0,
            "warn_percent": 80,
            "path": fake_path,
            "updated_at": "2026-11-12T00:00:00Z",
        }
        snap = _make_snapshot(
            cost_usd=2.50,
            month_cost_usd=85.0,
            generated_at="2026-11-12T10:00:00+00:00",
            budget=None,
        )
        with _patch_fetch_line(mock.Mock(return_value=(snap, None))), \
                mock.patch.object(budget_cli, "load_budget", return_value=raw_cfg):
            code, stdout, stderr = _invoke_watch_non_tty(
                ["--once", "--json", "--alert-usd", "2.00"]
            )
        self.assertEqual(code, 0, f"stderr={stderr!r}")
        self.assertIsNone(_NAN_INF_RE.search(stdout))
        self.assertNotIn("secret_home_dir", stdout)
        self.assertNotIn("budget-v1.json", stdout)
        data = json.loads(stdout)
        self.assertTrue(data["has_snapshot"])
        self.assertEqual(data["budget"]["status"], "warn")
        self.assertEqual(data["budget"]["monthly_usd"], 100.0)
        self.assertEqual(data["budget"]["daily_usd"], 5.0)
        self.assertAlmostEqual(data["burn_rate_usd_per_hour"], 0.25, places=6)
        self.assertAlmostEqual(data["est_eod_usd"], 6.0, places=6)
        self.assertEqual(data["alert_usd"], 2.0)
        self.assertTrue(data["alert_triggered"])

        # Unavailable snapshot returns exit 1 with stable JSON fields
        with _patch_fetch_line(mock.Mock(return_value=(None, "unavailable"))), \
                mock.patch.object(budget_cli, "load_budget", return_value=None):
            err_code, err_out, _ = _invoke_watch_non_tty(["--once", "--json"])
        self.assertEqual(err_code, 1)
        err_data = json.loads(err_out)
        self.assertFalse(err_data["has_snapshot"])
        self.assertIsNone(err_data["budget"])
        self.assertIsNone(err_data["burn_rate_usd_per_hour"])
        self.assertFalse(err_data["alert_triggered"])

    def test_budget_formatting_handles_extreme_overflow_and_inf_percent(self) -> None:
        extreme = _make_snapshot(
            cost_usd=1e308,
            month_cost_usd=1e308,
            budget={"monthly_usd": 0.01, "daily_usd": 0.01},
        )
        payload = watch_cli.build_payload(extreme)
        self.assertEqual(payload["budget"]["status"], "over")
        self.assertIsNone(payload["budget"]["month_percent"])
        self.assertIsNone(payload["budget"]["daily_percent"])

        for lang in ("en", "zh"):
            for compact in (False, True):
                frame = watch_cli.render_frame(
                    extreme,
                    None,
                    width=56 if compact else 80,
                    lang=lang,
                    compact=compact,
                )
                self._assert_no_control_chars(frame)
                self.assertIsNone(_NAN_INF_RE.search(frame))

        line = watch_cli._format_budget_line(
            payload["budget"], watch_cli._strings_for("en")
        )
        self.assertTrue(line.endswith("[OVER]"))
        self.assertIsNone(_NAN_INF_RE.search(line))

        bad_pct = {
            "monthly_usd": 100.0,
            "month_spent_usd": 50.0,
            "month_percent": float("inf"),
            "daily_usd": 10.0,
            "today_spent_usd": 5.0,
            "daily_percent": float("nan"),
            "status": "warn",
        }
        safe_line = watch_cli._format_budget_line(
            bad_pct, watch_cli._strings_for("en")
        )
        self.assertIn("[WARN]", safe_line)
        self.assertIsNone(_NAN_INF_RE.search(safe_line))

    def test_compact_dual_budget_preserves_status_badge_without_truncation(self) -> None:
        cfg = {"monthly_usd": 100.0, "daily_usd": 5.0, "warn_percent": 80.0}
        status_cases = [
            (2.0, 42.5, "[OK]"),
            (4.5, 85.0, "[WARN]"),
            (6.0, 105.0, "[OVER]"),
        ]
        for width in (56, 50, 40):
            for today_cost, month_cost, badge in status_cases:
                snap = _make_snapshot(
                    cost_usd=today_cost,
                    month_cost_usd=month_cost,
                    budget=None,
                )
                for lang in ("en", "zh"):
                    with self.subTest(width=width, badge=badge, lang=lang):
                        frame = watch_cli.render_frame(
                            snap,
                            None,
                            width=width,
                            lang=lang,
                            budget_cfg=cfg,
                            compact=True,
                        )
                        self.assertIn(badge, frame, f"Badge missing:\n{frame}")
                        label = "Budget" if lang == "en" else "预算"
                        budget_lines = frame.splitlines()
                        idx = next(
                            i for i, l in enumerate(budget_lines) if l.startswith(label)
                        )
                        self.assertNotIn("...", budget_lines[idx])
                        self.assertNotIn("...", budget_lines[idx + 1])
                        self.assertIn(badge, budget_lines[idx])
                        for line in budget_lines:
                            self.assertLessEqual(
                                watch_cli._display_width(line), width
                            )
                        if lang == "en":
                            frame.encode("ascii")
                            frame.encode("cp1252")

    def test_sparkline_utf8_ascii_and_cp1252_fallback(self) -> None:
        hourly = [0, 0, 50, 200, 800, 400, 100, 0, 0, 0, 0, 0]
        snap = _make_snapshot(hourly_tokens=hourly, tokens=1550)

        utf8_spark = watch_cli._render_sparkline(hourly, unicode_ok=True)
        ascii_spark = watch_cli._render_sparkline(hourly, unicode_ok=False)
        self.assertEqual(len(utf8_spark), len(hourly))
        self.assertEqual(len(ascii_spark), len(hourly))
        self.assertTrue(all(ch in watch_cli.SPARKLINE_UNICODE for ch in utf8_spark))
        self.assertTrue(all(ch in watch_cli.SPARKLINE_ASCII for ch in ascii_spark))
        self.assertEqual(utf8_spark[4], watch_cli.SPARKLINE_UNICODE[-1])
        self.assertEqual(ascii_spark[4], watch_cli.SPARKLINE_ASCII[-1])
        ascii_spark.encode("ascii")
        ascii_spark.encode("cp1252")

        # cp1252 stdout triggers strict ASCII sparkline fallback without errors
        for lang in ("en", "zh"):
            raw_out = io.BytesIO()
            raw_err = io.BytesIO()
            stdout_cp1252 = io.TextIOWrapper(raw_out, encoding="cp1252", errors="strict")
            stderr_cp1252 = io.TextIOWrapper(raw_err, encoding="cp1252", errors="strict")
            stdin_buf = _NonTtyStringIO("")
            with _patch_fetch_line(mock.Mock(return_value=(snap, None))), \
                    mock.patch.object(sys, "stdin", stdin_buf), \
                    mock.patch.object(sys, "stdout", stdout_cp1252), \
                    mock.patch.object(sys, "stderr", stderr_cp1252):
                code = watch_cli.run_cli(["watch", "--once", "--lang", lang])
            stdout_cp1252.flush()
            stderr_cp1252.flush()
            self.assertEqual(code, 0)
            decoded = raw_out.getvalue().decode("cp1252")
            self.assertIn(ascii_spark, decoded)
            self.assertFalse(any(ch in decoded for ch in watch_cli.SPARKLINE_UNICODE))

    def test_sparkline_edge_cases_and_malformed_bucket_guards(self) -> None:
        # All zeros -> flat baseline, no division by zero, no fake peak label
        zeros = [0] * 12
        self.assertEqual(
            watch_cli._render_sparkline(zeros, unicode_ok=True),
            watch_cli.SPARKLINE_UNICODE[0] * 12,
        )
        self.assertEqual(
            watch_cli._render_sparkline(zeros, unicode_ok=False),
            watch_cli.SPARKLINE_ASCII[0] * 12,
        )
        zero_snap = _make_snapshot(hourly_tokens=zeros, tokens=0)
        zero_meta = watch_cli._extract_activity_sparkline(zero_snap)
        self.assertEqual(zero_meta["peak_value"], 0)
        self.assertIsNone(zero_meta["peak_label"])
        zero_frame = watch_cli.render_frame(zero_snap, None, width=80, lang="en")
        self.assertIn(watch_cli.SPARKLINE_UNICODE[0] * 12, zero_frame)
        self.assertNotIn("Peak ", zero_frame)

        # Single peak bucket hits maximum glyph
        single_peak = [0, 0, 0, 42, 0, 0]
        sp_utf8 = watch_cli._render_sparkline(single_peak, unicode_ok=True)
        self.assertEqual(sp_utf8[3], watch_cli.SPARKLINE_UNICODE[-1])
        self.assertEqual(sp_utf8[0], watch_cli.SPARKLINE_UNICODE[0])

        # Huge finite float values do not overflow or emit NaN/Inf
        huge = [0.0, 1e308, 5e307, 1e308]
        huge_spark = watch_cli._render_sparkline(huge, unicode_ok=True)
        self.assertEqual(len(huge_spark), 4)
        self.assertEqual(huge_spark[1], watch_cli.SPARKLINE_UNICODE[-1])
        self.assertIsNone(_NAN_INF_RE.search(huge_spark))

        # Mixed invalid values (negatives, NaN, Inf, bool, string, None, 10**400)
        mixed = [
            -10,
            float("nan"),
            float("inf"),
            float("-inf"),
            True,
            False,
            "bad",
            None,
            10**400,
            500,
            0,
        ]
        mixed_snap = _make_snapshot(hourly_tokens=mixed, tokens=500)
        mixed_meta = watch_cli._extract_activity_sparkline(mixed_snap)
        self.assertEqual(mixed_meta["buckets"], [0, 0, 0, 0, 0, 0, 0, 0, 0, 500, 0])
        self.assertEqual(mixed_meta["peak_value"], 500)
        self.assertEqual(mixed_meta["peak_label"], "09:00")

        # All-invalid series gracefully omitted (never fabricated)
        all_bad = _make_snapshot(
            hourly_tokens=[True, False, -5, float("nan"), float("inf"), "nope"]
        )
        self.assertIsNone(watch_cli._extract_activity_sparkline(all_bad))
        self.assertIsNone(
            watch_cli._extract_activity_sparkline(_make_snapshot(hourly_tokens=[]))
        )
        self.assertIsNone(watch_cli._extract_activity_sparkline(_make_snapshot()))

        # Daily fallback series (capped to last 14 days) with sanitized labels
        daily = [
            {"day": f"2026-12-{d:02d}", "tokens": d * 1000}
            for d in range(1, 21)
        ]
        daily_snap = _make_snapshot(day="2026-12-20", daily_tokens=daily)
        daily_meta = watch_cli._extract_activity_sparkline(daily_snap)
        self.assertEqual(daily_meta["unit"], "day")
        self.assertEqual(len(daily_meta["buckets"]), 14)
        self.assertEqual(daily_meta["peak_label"], "12-20")
        self.assertEqual(daily_meta["peak_value"], 20000)

        # Control chars inside peak labels are stripped
        evil_daily = _make_snapshot(
            daily_tokens=[{"label": "\x1b[31m12-25\x07\r", "tokens": 999}]
        )
        evil_frame = watch_cli.render_frame(evil_daily, None, width=80, lang="en")
        self._assert_no_control_chars(evil_frame)
        self.assertIn("Peak 12-25", evil_frame)

    def test_tokens_per_hour_clamp_peak_and_bilingual_formatting(self) -> None:
        midnight = _make_snapshot(
            day="2026-12-25",
            timezone="UTC",
            generated_at="2026-12-25T00:00:00+00:00",
            tokens=10000,
        )
        early = _make_snapshot(
            day="2026-12-25",
            timezone="UTC",
            generated_at="2026-12-25T00:05:00+00:00",
            tokens=35500,
        )
        midday = _make_snapshot(
            day="2026-12-25",
            timezone="UTC",
            generated_at="2026-12-25T10:00:00+00:00",
            tokens=1420000,
            hourly_tokens=[0] * 15 + [500000] + [0] * 8,
        )
        # 0.25h midnight clamp prevents explosion/division by zero
        self.assertEqual(watch_cli._compute_tokens_per_hour(midnight), 40000.0)
        self.assertEqual(watch_cli._compute_tokens_per_hour(early), 142000.0)
        self.assertEqual(watch_cli._compute_tokens_per_hour(midday), 142000.0)

        self.assertEqual(
            watch_cli._format_tokens_per_hour(142000.0, lang="en"),
            "142K tok/h",
        )
        self.assertEqual(
            watch_cli._format_tokens_per_hour(142000.0, lang="zh"),
            "14.2万 tok/时",
        )
        self.assertEqual(
            watch_cli._format_tokens_per_hour(1_250_000.0, lang="en"),
            "1.2M tok/h",
        )
        self.assertEqual(
            watch_cli._format_tokens_per_hour(850.0, lang="en"),
            "850 tok/h",
        )
        self.assertEqual(
            watch_cli._format_tokens_per_hour(850.0, lang="zh"),
            "850 tok/时",
        )

        # Invalid/mismatched snapshots return None
        self.assertIsNone(
            watch_cli._compute_tokens_per_hour(_make_snapshot(tokens=True))
        )
        self.assertIsNone(
            watch_cli._compute_tokens_per_hour(_make_snapshot(tokens=-1))
        )
        self.assertIsNone(
            watch_cli._compute_tokens_per_hour(_make_snapshot(tokens=float("nan")))
        )
        self.assertIsNone(
            watch_cli._compute_tokens_per_hour(
                _make_snapshot(day="2026-12-24", generated_at="2026-12-25T10:00:00+00:00")
            )
        )

        frame_en = watch_cli.render_frame(midday, None, width=80, lang="en")
        frame_zh = watch_cli.render_frame(midday, None, width=80, lang="zh")
        self.assertIn("142K tok/h", frame_en)
        self.assertIn("Peak 15:00", frame_en)
        self.assertIn("14.2万 tok/时", frame_zh)
        self.assertIn("峰值 15:00", frame_zh)
        self._assert_no_control_chars(frame_en)
        self._assert_no_control_chars(frame_zh)

    def test_compact_sparkline_width_and_no_sparkline_flag(self) -> None:
        hourly = [0, 0, 100, 400, 1200, 3000, 8500, 14000, 22000, 31000, 19000, 5000] + [0] * 12
        snap = _make_snapshot(
            day="2026-12-25",
            generated_at="2026-12-25T12:00:00+00:00",
            tokens=104200,
            hourly_tokens=hourly,
        )
        for width in (56, 40):
            with self.subTest(width=width):
                frame_en = watch_cli.render_frame(
                    snap, None, width=width, lang="en", compact=True
                )
                frame_zh = watch_cli.render_frame(
                    snap, None, width=width, lang="zh", compact=True
                )
                for line in frame_en.splitlines():
                    self.assertLessEqual(
                        watch_cli._display_width(line),
                        width,
                        f"EN line exceeded {width}: {line!r}",
                    )
                for line in frame_zh.splitlines():
                    self.assertLessEqual(
                        watch_cli._display_width(line),
                        width,
                        f"ZH line exceeded {width}: {line!r}",
                    )
                frame_en.encode("ascii")
                frame_en.encode("cp1252")
                self.assertIn("Pk 09:00", frame_en)
                self.assertIn("峰 09:00", frame_zh)

        # --no-sparkline omits activity row and sets JSON field to None
        code_txt, out_txt, err_txt = _invoke_watch_non_tty(
            ["--demo", "--once", "--no-sparkline", "--lang", "en"]
        )
        self.assertEqual(code_txt, 0, f"stderr={err_txt!r}")
        self.assertNotIn("Activity", out_txt)
        self.assertNotIn("Peak ", out_txt)
        self.assertIn("Velocity", out_txt)

        code_json, out_json, err_json = _invoke_watch_non_tty(
            ["--demo", "--once", "--json", "--no-sparkline"]
        )
        self.assertEqual(code_json, 0, f"stderr={err_json!r}")
        data_no_spark = json.loads(out_json)
        self.assertIsNone(data_no_spark["activity_sparkline"])
        self.assertIsNotNone(data_no_spark["tokens_per_hour"])

    def test_demo_end_to_end_sparkline_velocity_and_json_contract(self) -> None:
        code_en, out_en, err_en = _invoke_watch_non_tty(
            ["--demo", "--once", "--lang", "en"]
        )
        code_zh, out_zh, err_zh = _invoke_watch_non_tty(
            ["--demo", "--once", "--lang", "zh"]
        )
        code_json, out_json, err_json = _invoke_watch_non_tty(
            ["--demo", "--once", "--json"]
        )
        self.assertEqual(code_en, 0, f"stderr={err_en!r}")
        self.assertEqual(code_zh, 0, f"stderr={err_zh!r}")
        self.assertEqual(code_json, 0, f"stderr={err_json!r}")

        self.assertIn("Velocity", out_en)
        self.assertIn("Activity", out_en)
        self.assertIn("Peak 09:00", out_en)
        self.assertTrue(any(ch in out_en for ch in watch_cli.SPARKLINE_UNICODE))

        self.assertIn("吞吐速率", out_zh)
        self.assertIn("活跃走势", out_zh)
        self.assertIn("峰值 09:00", out_zh)
        self.assertTrue(any(ch in out_zh for ch in watch_cli.SPARKLINE_UNICODE))

        self.assertNotIn("\a", out_json)
        self.assertIsNone(_NAN_INF_RE.search(out_json))
        payload = json.loads(out_json)
        self.assertEqual(payload["tokens_per_hour"], 12840.0)
        spark = payload["activity_sparkline"]
        self.assertIsInstance(spark, dict)
        self.assertEqual(spark["unit"], "hour")
        self.assertEqual(len(spark["buckets"]), 24)
        self.assertTrue(all(isinstance(b, int) and not isinstance(b, bool) and b >= 0 for b in spark["buckets"]))
        self.assertEqual(sum(spark["buckets"]), payload["tokens"])
        self.assertEqual(spark["peak_label"], "09:00")
        self.assertEqual(spark["peak_value"], max(spark["buckets"]))
        self.assertNotIn(os.path.expanduser("~"), out_json)
        # Re-serialize strictly with allow_nan=False
        json.dumps(payload, allow_nan=False)

        # Unavailable snapshot exposes null fields cleanly
        with _patch_fetch_line(mock.Mock(return_value=(None, "unavailable"))), \
                mock.patch.object(budget_cli, "load_budget", return_value=None):
            err_code, err_out, _ = _invoke_watch_non_tty(["--once", "--json"])
        self.assertEqual(err_code, 1)
        err_data = json.loads(err_out)
        self.assertIsNone(err_data["activity_sparkline"])
        self.assertIsNone(err_data["tokens_per_hour"])

    def test_alert_tokens_validation_and_exit_two(self) -> None:
        for valid, expected in (
            ("1", 1),
            ("500", 500),
            ("500000", 500_000),
            ("500k", 500_000),
            ("500K", 500_000),
            ("1.5M", 1_500_000),
            ("1.5m", 1_500_000),
            ("2.5b", 2_500_000_000),
            ("2.5B", 2_500_000_000),
            (".5k", 500),
            ("1.500k", 1_500),
            ("1000b", 1_000_000_000_000),
            ("1000000000000", 1_000_000_000_000),
        ):
            with self.subTest(valid=valid):
                self.assertEqual(watch_cli.parse_alert_tokens(valid), expected)

        invalid_values: List[Any] = [
            None,
            True,
            100,
            "",
            "0",
            "0k",
            "0.0M",
            "-1",
            "-500k",
            "+500",
            "NaN",
            "nan",
            "inf",
            "-inf",
            "Infinity",
            "1e5",
            "1_000",
            "1.5",
            "1.2345k",
            "0.0001k",
            "５００k",
            "500ｋ",
            "500kb",
            "500g",
            "500t",
            "500.",
            "500.k",
            ".k",
            ".",
            " 500k",
            "500k ",
            "1000000000001",
            "1001b",
            "9" * 65,
            "abc",
        ]
        for bad in invalid_values:
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    watch_cli.parse_alert_tokens(bad)

        for bad in ("0", "-500", "-500k", "-inf", "NaN", "inf", "0.5", "500k\n", "500\rk", "５００k", "1_000", "10g", "1001b"):
            with self.subTest(cli_bad=bad, lang="en"):
                code, stdout, stderr = _invoke_watch_non_tty(
                    ["--demo", "--once", "--alert-tokens", bad, "--lang", "en"]
                )
                self.assertEqual(code, 2, f"bad={bad!r} stdout={stdout!r} stderr={stderr!r}")
                self.assertEqual(stdout, "")
                self.assertEqual(len(stderr.strip().splitlines()), 1)
                self.assertIn("--alert-tokens", stderr)

            with self.subTest(cli_bad=bad, lang="zh"):
                code, stdout, stderr = _invoke_watch_non_tty(
                    ["--demo", "--once", "--alert-tokens", bad, "--lang", "zh"]
                )
                self.assertEqual(code, 2, f"bad={bad!r} stdout={stdout!r} stderr={stderr!r}")
                self.assertEqual(stdout, "")
                self.assertEqual(len(stderr.strip().splitlines()), 1)
                self.assertIn("--alert-tokens", stderr)
                self.assertIsNotNone(_CJK_RE.search(stderr))

        for bad in ("-inf", "-1e5"):
            for lang in ("en", "zh"):
                with self.subTest(usd_cli_bad=bad, lang=lang):
                    code, stdout, stderr = _invoke_watch_non_tty(
                        ["--demo", "--once", "--alert-usd", bad, "--lang", lang]
                    )
                    self.assertEqual(code, 2, f"stdout={stdout!r} stderr={stderr!r}")
                    self.assertEqual(stdout, "")
                    self.assertEqual(len(stderr.strip().splitlines()), 1)
                    self.assertIn("--alert-usd", stderr)
                    if lang == "zh":
                        self.assertIsNotNone(_CJK_RE.search(stderr))

        for lang in ("en", "zh"):
            with self.subTest(cli_bad="-500k", eq_form=True, lang=lang):
                code, stdout, stderr = _invoke_watch_non_tty(
                    ["--demo", "--once", "--alert-tokens=-500k", "--lang", lang]
                )
                self.assertEqual(code, 2, f"stdout={stdout!r} stderr={stderr!r}")
                self.assertEqual(stdout, "")
                self.assertEqual(len(stderr.strip().splitlines()), 1)
                self.assertIn("--alert-tokens", stderr)
                if lang == "zh":
                    self.assertIsNotNone(_CJK_RE.search(stderr))

    def test_alert_tokens_and_combined_banner_bell_and_json(self) -> None:
        snap = _make_snapshot(cost_usd=1.62, tokens=100_000)

        # Boundary checks: exact >= triggers, limit + 1 does not
        below_tok = watch_cli.render_frame(
            snap, None, width=80, lang="en", alert_tokens=100_001
        )
        tok_en = watch_cli.render_frame(
            snap, None, width=80, lang="en", alert_tokens=100_000
        )
        tok_zh = watch_cli.render_frame(
            snap, None, width=80, lang="zh", alert_tokens=100_000
        )
        tok_compact = watch_cli.render_frame(
            snap, None, width=50, lang="en", alert_tokens=100_000, compact=True
        )
        self.assertNotIn("ALERT:", below_tok)
        self.assertIn("ALERT: tokens 100,000 reached limit 100,000", tok_en)
        self.assertIn("告警：用量 100,000 已达到上限 100,000", tok_zh)
        self.assertIn("ALERT 100,000>=100,000", tok_compact)

        # Combined USD + tokens merged banner
        both_en = watch_cli.render_frame(
            snap, None, width=80, lang="en", alert_usd=Decimal("1.50"), alert_tokens=100_000
        )
        both_zh = watch_cli.render_frame(
            snap, None, width=80, lang="zh", alert_usd=Decimal("1.50"), alert_tokens=100_000
        )
        both_compact = watch_cli.render_frame(
            snap, None, width=50, lang="en", alert_usd=Decimal("1.50"), alert_tokens=100_000, compact=True
        )
        self.assertIn("ALERT: spend $1.62 >= $1.50 | tokens 100,000 >= 100,000", both_en)
        self.assertIn("告警：花费 $1.62 >= $1.50 | 用量 100,000 >= 100,000", both_zh)
        self.assertIn("ALERT $1.62>=$1.50 | 100,000>=100,000", both_compact)
        self.assertEqual(both_en.count("ALERT:"), 1)
        for frame in (below_tok, tok_en, tok_zh, tok_compact, both_en, both_zh, both_compact):
            self._assert_no_control_chars(frame)

        # Invalid snapshot token values must not trigger token alert
        for bad_tok in (True, False, -1, float("nan"), float("inf"), "bad", None):
            with self.subTest(bad_tok=bad_tok):
                state = watch_cli._evaluate_alert(
                    _make_snapshot(tokens=bad_tok), None, 1
                )
                self.assertFalse(state["tokens_triggered"])
                self.assertFalse(state["triggered"])
                self.assertEqual(state["reasons"], [])

        # Live TTY bell rings once on token crossing, stays silent when USD also crosses
        snaps = [
            (_make_snapshot(cost_usd=0.50, tokens=50_000), True),
            (_make_snapshot(cost_usd=0.80, tokens=110_000), True),  # tokens triggers -> ring #1
            (_make_snapshot(cost_usd=2.00, tokens=120_000), True),  # both active -> silent
            ({"has_snapshot": False, "error": "timeout"}, False),   # transient err -> silent
            (_make_snapshot(cost_usd=0.50, tokens=50_000), True),   # clears
            (_make_snapshot(cost_usd=2.00, tokens=50_000), True),   # usd triggers -> ring #2
        ]
        poll_iter = iter(snaps)
        quit_answers = iter([False, False, False, False, False, True])
        stdout_buf = _NonTtyStringIO()
        stdin_buf = _NonTtyStringIO()
        with mock.patch.object(sys, "stdout", stdout_buf), \
                mock.patch.object(sys, "stdin", stdin_buf), \
                mock.patch.object(watch_cli, "_poll_snapshot", side_effect=lambda *a, **k: next(poll_iter)), \
                mock.patch.object(watch_cli, "_load_readonly_budget_config", return_value=None), \
                mock.patch.object(watch_cli, "_wait_or_quit_posix", side_effect=lambda *a, **k: next(quit_answers)), \
                mock.patch.object(watch_cli, "_wait_or_quit_windows", side_effect=lambda *a, **k: next(quit_answers)):
            code = watch_cli._run_live_tty(
                port=8765,
                interval=1.0,
                lang="en",
                demo=False,
                alert_usd=Decimal("1.50"),
                alert_tokens=100_000,
                bell=True,
                compact=True,
            )
        self.assertEqual(code, 0)
        self.assertEqual(stdout_buf.getvalue().count("\a"), 2)

        # --once --bell on demo (128,400 tokens, $1.62)
        code_hit, out_hit, _ = _invoke_watch_non_tty(
            ["--demo", "--once", "--alert-tokens", "100k", "--bell"]
        )
        self.assertEqual(code_hit, 0)
        self.assertEqual(out_hit.count("\a"), 1)

        code_miss, out_miss, _ = _invoke_watch_non_tty(
            ["--demo", "--once", "--alert-tokens", "500k", "--bell"]
        )
        self.assertEqual(code_miss, 0)
        self.assertEqual(out_miss.count("\a"), 0)

        # --json forbids bell and reports alert_tokens, alert_tokens_triggered, alert_reasons
        json_cases = [
            (["--demo", "--once", "--json", "--bell", "--alert-usd", "5", "--alert-tokens", "500k"], False, False, []),
            (["--demo", "--once", "--json", "--bell", "--alert-usd", "1", "--alert-tokens", "500k"], True, False, ["usd"]),
            (["--demo", "--once", "--json", "--bell", "--alert-usd", "5", "--alert-tokens", "100k"], True, True, ["tokens"]),
            (["--demo", "--once", "--json", "--bell", "--alert-usd", "1", "--alert-tokens", "100k"], True, True, ["usd", "tokens"]),
        ]
        for argv, exp_triggered, exp_tok_triggered, exp_reasons in json_cases:
            with self.subTest(argv=argv):
                code_j, out_j, err_j = _invoke_watch_non_tty(argv)
                self.assertEqual(code_j, 0, f"stderr={err_j!r}")
                self.assertNotIn("\a", out_j)
                data = json.loads(out_j)
                self.assertEqual(data["alert_triggered"], exp_triggered)
                self.assertEqual(data["alert_tokens_triggered"], exp_tok_triggered)
                self.assertEqual(data["alert_reasons"], exp_reasons)
                self.assertIsInstance(data["alert_tokens"], int)
                json.dumps(data, allow_nan=False)

    def test_efficiency_hud_computation_and_guards(self) -> None:
        # Direct cache_hit_rate valid boundaries
        self.assertEqual(
            watch_cli._compute_cache_hit_rate(_make_snapshot(cache_hit_rate=0.0)), 0.0
        )
        self.assertEqual(
            watch_cli._compute_cache_hit_rate(_make_snapshot(cache_hit_rate=0.842)), 0.842
        )
        self.assertEqual(
            watch_cli._compute_cache_hit_rate(_make_snapshot(cache_hit_rate=1.0)), 1.0
        )
        # Invalid direct cache_hit_rate must return None (even if token fields exist)
        for bad_rate in (-0.01, 1.01, True, False, float("nan"), float("inf"), "0.842"):
            with self.subTest(bad_rate=bad_rate):
                snap = _make_snapshot(
                    cache_hit_rate=bad_rate,
                    input_tokens=100,
                    cache_read_tokens=900,
                    cache_write_tokens=0,
                )
                self.assertIsNone(watch_cli._compute_cache_hit_rate(snap))

        # Derived from token breakdown
        self.assertAlmostEqual(
            watch_cli._compute_cache_hit_rate(
                _make_snapshot(
                    input_tokens=15800,
                    cache_read_tokens=84200,
                    cache_write_tokens=0,
                )
            ),
            0.842,
            places=6,
        )
        self.assertAlmostEqual(
            watch_cli._compute_cache_hit_rate(
                _make_snapshot(input=1000, cache_read=4000, cache_write=0)
            ),
            0.8,
            places=6,
        )
        self.assertAlmostEqual(
            watch_cli._compute_cache_hit_rate(
                _make_snapshot(input_tokens=1000, cache_read_tokens=3000)
            ),
            0.75,
            places=6,
        )
        # Explicit cache_hit_rate=None falls back cleanly to token breakdown
        self.assertAlmostEqual(
            watch_cli._compute_cache_hit_rate(
                _make_snapshot(
                    cache_hit_rate=None,
                    input_tokens=15800,
                    cache_read_tokens=84200,
                    cache_write_tokens=0,
                )
            ),
            0.842,
            places=6,
        )
        # Missing/zero/invalid breakdown returns None
        for bad_snap in (
            _make_snapshot(),
            _make_snapshot(input_tokens=0, cache_read_tokens=0, cache_write_tokens=0),
            _make_snapshot(input_tokens=True, cache_read_tokens=500),
            _make_snapshot(input_tokens=100, cache_read_tokens=500, cache_write_tokens=-1),
            _make_snapshot(input_tokens=100, cache_read_tokens=float("nan")),
            _make_snapshot(input_tokens=100, cache_read_tokens=10**400),
            _make_snapshot(input_tokens=1e308, cache_read_tokens=1e308, cache_write_tokens=0),
        ):
            with self.subTest(bad_snap=bad_snap):
                self.assertIsNone(watch_cli._compute_cache_hit_rate(bad_snap))

        # effective_usd_per_1m valid and guarded cases
        self.assertEqual(
            watch_cli._compute_effective_usd_per_1m(
                _make_snapshot(tokens=1_000_000, cost_usd=1.82, unpriced_share=0.0)
            ),
            1.82,
        )
        self.assertEqual(
            watch_cli._compute_effective_usd_per_1m(
                _make_snapshot(tokens=10_000, cost_usd=0.0, unpriced_share=0.0)
            ),
            0.0,
        )
        self.assertEqual(
            watch_cli._compute_effective_usd_per_1m(
                _make_snapshot(tokens=1_000_000, cost_usd=0.005, unpriced_share=0.0)
            ),
            0.005,
        )
        missing_unpriced = _make_snapshot(tokens=10_000, cost_usd=1.0)
        missing_unpriced.pop("unpriced_share", None)
        for bad_eff in (
            missing_unpriced,
            _make_snapshot(tokens=10_000, cost_usd=1.0, unpriced_share=None),
            _make_snapshot(tokens=10_000, cost_usd=1.0, unpriced_share=-0.1),
            _make_snapshot(tokens=10_000, cost_usd=1.0, unpriced_share=float("nan")),
            _make_snapshot(tokens=10_000, cost_usd=1.0, unpriced_share=float("inf")),
            _make_snapshot(tokens=10_000, cost_usd=1.0, unpriced_share=False),
            _make_snapshot(tokens=0, cost_usd=0.0),
            _make_snapshot(tokens=None, cost_usd=1.0),
            _make_snapshot(tokens=True, cost_usd=1.0),
            _make_snapshot(tokens=10_000, cost_usd=None),
            _make_snapshot(tokens=10_000, cost_usd=True),
            _make_snapshot(tokens=10_000, cost_usd=-0.5),
            _make_snapshot(tokens=10_000, cost_usd=float("nan")),
            _make_snapshot(tokens=10_000, cost_usd=float("inf")),
            _make_snapshot(tokens=10_000, cost_usd=1.0, unpriced_share=0.25),
            _make_snapshot(tokens=10_000, cost_usd=1.0, unpriced_share=True),
            _make_snapshot(tokens=1, cost_usd=1e308, unpriced_share=0.0),
        ):
            with self.subTest(bad_eff=bad_eff):
                self.assertIsNone(watch_cli._compute_effective_usd_per_1m(bad_eff))

        # Render EN/ZH exact format and cp1252 safety
        snap_both = _make_snapshot(
            tokens=1_000_000,
            cost_usd=1.82,
            unpriced_share=0.0,
            cache_hit_rate=0.842,
        )
        frame_en = watch_cli.render_frame(snap_both, None, width=80, lang="en")
        frame_zh = watch_cli.render_frame(snap_both, None, width=80, lang="zh")
        self.assertRegex(frame_en, r"Efficiency\s+: cache 84\.2% \u00b7 \$1\.82/1M")
        self.assertRegex(frame_zh, r"效率\s+: 缓存 84\.2% \u00b7 \$1\.82/百万")
        frame_en.encode("cp1252")
        self._assert_no_control_chars(frame_en)
        self._assert_no_control_chars(frame_zh)

        # Partial rendering (cache only / price only) and full omission
        snap_cache_only = _make_snapshot(tokens=0, cost_usd=None, cache_hit_rate=0.842)
        en_cache = watch_cli.render_frame(snap_cache_only, None, width=80, lang="en")
        self.assertIn("cache 84.2%", en_cache)
        self.assertNotIn("/1M", en_cache)

        snap_price_only = _make_snapshot(tokens=1_000_000, cost_usd=1.82, unpriced_share=0.0)
        en_price = watch_cli.render_frame(snap_price_only, None, width=80, lang="en")
        self.assertIn("$1.82/1M", en_price)
        self.assertNotIn("cache ", en_price)

        snap_none = _make_snapshot(tokens=0, cost_usd=None)
        en_none = watch_cli.render_frame(snap_none, None, width=80, lang="en")
        zh_none = watch_cli.render_frame(snap_none, None, width=80, lang="zh")
        self.assertNotIn("Efficiency", en_none)
        self.assertNotIn("效率", zh_none)

    def test_compact_widths_56_40_20_and_cp1252_with_alerts_and_efficiency(self) -> None:
        hourly = [0, 0, 100, 400, 1200, 3000, 8500, 14000, 22000, 31000, 19000, 5000] + [0] * 12
        snap = _make_snapshot(
            day="2026-12-26",
            generated_at="2026-12-26T12:00:00+00:00",
            tokens=1_000_000,
            cost_usd=1.82,
            month_cost_usd=60.0,
            unpriced_share=0.0,
            cache_hit_rate=0.842,
            hourly_tokens=hourly,
            budget=None,
        )
        cfg = {"monthly_usd": 100.0, "daily_usd": 5.0, "warn_percent": 80.0}
        for width in (56, 40, 20):
            with self.subTest(width=width):
                frame_en = watch_cli.render_frame(
                    snap,
                    None,
                    width=width,
                    lang="en",
                    budget_cfg=cfg,
                    alert_usd=Decimal("1.00"),
                    alert_tokens=500_000,
                    compact=True,
                )
                frame_zh = watch_cli.render_frame(
                    snap,
                    None,
                    width=width,
                    lang="zh",
                    budget_cfg=cfg,
                    alert_usd=Decimal("1.00"),
                    alert_tokens=500_000,
                    compact=True,
                )
                for line in frame_en.splitlines():
                    self.assertLessEqual(
                        watch_cli._display_width(line),
                        width,
                        f"EN line exceeded {width}: {line!r}",
                    )
                for line in frame_zh.splitlines():
                    self.assertLessEqual(
                        watch_cli._display_width(line),
                        width,
                        f"ZH line exceeded {width}: {line!r}",
                    )
                frame_en.encode("ascii")
                frame_en.encode("cp1252")
                self._assert_no_control_chars(frame_en)
                self._assert_no_control_chars(frame_zh)
                self.assertIsNone(_NAN_INF_RE.search(frame_en))
                self.assertIsNone(_NAN_INF_RE.search(frame_zh))

    def test_demo_end_to_end_efficiency_and_json_contract(self) -> None:
        code_en, out_en, err_en = _invoke_watch_non_tty(
            ["--demo", "--once", "--lang", "en"]
        )
        code_zh, out_zh, err_zh = _invoke_watch_non_tty(
            ["--demo", "--once", "--lang", "zh"]
        )
        code_json, out_json, err_json = _invoke_watch_non_tty(
            ["--demo", "--once", "--json"]
        )
        self.assertEqual(code_en, 0, f"stderr={err_en!r}")
        self.assertEqual(code_zh, 0, f"stderr={err_zh!r}")
        self.assertEqual(code_json, 0, f"stderr={err_json!r}")

        self.assertIn("Efficiency", out_en)
        self.assertIn("cache ", out_en)
        self.assertIn("/1M", out_en)
        eff_line_en = next(l for l in out_en.splitlines() if l.startswith("Efficiency"))
        eff_line_en.encode("cp1252")

        # Full EN demo frame under strict cp1252 stdout falls back sparkline cleanly
        raw_out = io.BytesIO()
        raw_err = io.BytesIO()
        stdout_cp1252 = io.TextIOWrapper(raw_out, encoding="cp1252", errors="strict")
        stderr_cp1252 = io.TextIOWrapper(raw_err, encoding="cp1252", errors="strict")
        stdin_buf = _NonTtyStringIO("")
        with mock.patch.object(sys, "stdin", stdin_buf), \
                mock.patch.object(sys, "stdout", stdout_cp1252), \
                mock.patch.object(sys, "stderr", stderr_cp1252):
            cp_code = watch_cli.run_cli(["watch", "--demo", "--once", "--lang", "en"])
        stdout_cp1252.flush()
        stderr_cp1252.flush()
        self.assertEqual(cp_code, 0)
        cp_decoded = raw_out.getvalue().decode("cp1252")
        self.assertIn("Efficiency", cp_decoded)
        self.assertIn("cache ", cp_decoded)
        self.assertIn("/1M", cp_decoded)

        self.assertIn("效率", out_zh)
        self.assertIn("缓存 ", out_zh)
        self.assertIn("/百万", out_zh)

        self.assertNotIn("\a", out_json)
        self.assertIsNone(_NAN_INF_RE.search(out_json))
        payload = json.loads(out_json)
        self.assertIsInstance(payload["cache_hit_rate"], float)
        self.assertGreater(payload["cache_hit_rate"], 0.0)
        self.assertLessEqual(payload["cache_hit_rate"], 1.0)
        self.assertIsInstance(payload["effective_usd_per_1m"], float)
        self.assertGreater(payload["effective_usd_per_1m"], 0.0)
        self.assertIsNone(payload["alert_tokens"])
        self.assertFalse(payload["alert_tokens_triggered"])
        self.assertEqual(payload["alert_reasons"], [])
        self.assertFalse(payload["alert_triggered"])
        self.assertNotIn(os.path.expanduser("~"), out_json)
        json.dumps(payload, allow_nan=False)

        with _patch_fetch_line(mock.Mock(return_value=(None, "unavailable"))), \
                mock.patch.object(budget_cli, "load_budget", return_value=None):
            err_code, err_out, _ = _invoke_watch_non_tty(
                ["--once", "--json", "--alert-tokens", "100k"]
            )
        self.assertEqual(err_code, 1)
        err_data = json.loads(err_out)
        self.assertIsNone(err_data["cache_hit_rate"])
        self.assertIsNone(err_data["effective_usd_per_1m"])
        self.assertEqual(err_data["alert_tokens"], 100_000)
        self.assertFalse(err_data["alert_tokens_triggered"])
        self.assertEqual(err_data["alert_reasons"], [])
        self.assertFalse(err_data["alert_triggered"])
        self.assertEqual(
            err_data["anomaly"],
            {
                "is_spike": False,
                "multiplier": None,
                "baseline_tokens": None,
                "current_tokens": None,
            },
        )

    def test_compute_burn_anomaly_detection_and_noise_floor(self) -> None:
        quiet = {
            "is_spike": False,
            "multiplier": None,
            "baseline_tokens": None,
            "current_tokens": None,
        }
        # Cold start & insufficient non-zero historical buckets
        for series in (
            None,
            [],
            [0] * 24,
            [100_000],
            [10_000, 100_000],
            [10_000, 10_000, 100_000],
            [0] * 21 + [10_000, 10_000, 100_000],
        ):
            with self.subTest(cold_series=series):
                self.assertEqual(
                    watch_cli.compute_burn_anomaly(series, None, None), quiet
                )

        # Below noise floor (< 50,000) even with 40x multiplier
        below_floor = watch_cli.compute_burn_anomaly(
            [1_000, 1_000, 1_000, 40_000], None, None
        )
        self.assertFalse(below_floor["is_spike"])
        self.assertEqual(below_floor["multiplier"], 40.0)
        self.assertEqual(below_floor["baseline_tokens"], 1_000.0)
        self.assertEqual(below_floor["current_tokens"], 40_000.0)

        # Below multiplier threshold (< 2.5x) even above 50,000 tokens
        below_mult = watch_cli.compute_burn_anomaly(
            [40_000, 40_000, 40_000, 99_999], None, None
        )
        self.assertFalse(below_mult["is_spike"])
        self.assertLess(below_mult["multiplier"], 2.5)

        # Exact threshold boundary: >= 2.5x AND >= 50,000
        exact = watch_cli.compute_burn_anomaly(
            [20_000, 20_000, 20_000, 50_000], None, None
        )
        self.assertTrue(exact["is_spike"])
        self.assertEqual(exact["multiplier"], 2.5)
        self.assertEqual(exact["baseline_tokens"], 20_000.0)
        self.assertEqual(exact["current_tokens"], 50_000.0)

        # Full-day 24h array with trailing future zeros (demo-like shape)
        day_series = [0] * 5 + [10_000, 12_000, 11_000, 80_000] + [0] * 15
        day_spike = watch_cli.compute_burn_anomaly(day_series, 15_000, 0.5)
        self.assertTrue(day_spike["is_spike"])
        self.assertEqual(day_spike["baseline_tokens"], 11_000.0)
        self.assertEqual(day_spike["current_tokens"], 80_000.0)
        self.assertAlmostEqual(day_spike["multiplier"], 7.27, places=2)

        # Spike triggered by hourly rate when trailing bucket is 0
        rate_spike = watch_cli.compute_burn_anomaly(
            [10_000, 10_000, 10_000, 0], 64_000, 1.2
        )
        self.assertTrue(rate_spike["is_spike"])
        self.assertEqual(rate_spike["multiplier"], 6.4)
        self.assertEqual(rate_spike["current_tokens"], 64_000.0)

        # Dict bucket entries supported
        dict_series = [
            {"hour": 6, "tokens": 20_000},
            {"hour": 7, "tokens": 20_000},
            {"hour": 8, "tokens": 20_000},
            {"hour": 9, "tokens": 64_000},
        ]
        dict_spike = watch_cli.compute_burn_anomaly(dict_series, None, None)
        self.assertTrue(dict_spike["is_spike"])
        self.assertEqual(dict_spike["multiplier"], 3.2)

        # Malformed values (bool, NaN, Inf, negative, string, overflow) stay safe
        bad_series = [
            True,
            False,
            -50_000,
            float("nan"),
            float("inf"),
            float("-inf"),
            "bad",
            None,
            10_000,
            10_000,
            10_000,
            10_000,
        ]
        for bad_rate, bad_usd in (
            (True, False),
            (float("nan"), float("nan")),
            (float("inf"), float("-inf")),
            (-999_999, -5.0),
            ("bad", None),
        ):
            with self.subTest(bad_rate=bad_rate, bad_usd=bad_usd):
                res = watch_cli.compute_burn_anomaly(bad_series, bad_rate, bad_usd)
                self.assertFalse(res["is_spike"])
                json.dumps(res, allow_nan=False)

        overflow_res = watch_cli.compute_burn_anomaly(
            [1e308, 1e308, 1e308, 1e308, 1e308], 1e308, 1e308
        )
        self.assertFalse(overflow_res["is_spike"])
        json.dumps(overflow_res, allow_nan=False)

    def test_anomaly_hud_bilingual_compact_cp1252_and_payload(self) -> None:
        # Baseline median = 20,000, current active bucket = 64,000 -> 3.2x spike
        hourly = [0] * 6 + [20_000, 20_000, 20_000, 64_000] + [0] * 14
        snap = _make_snapshot(
            day="2026-12-26",
            generated_at="2026-12-26T10:00:00+00:00",
            tokens=124_000,
            cost_usd=1.62,
            hourly_tokens=hourly,
        )
        payload = watch_cli.build_payload(snap)
        self.assertTrue(payload["anomaly"]["is_spike"])
        self.assertEqual(payload["anomaly"]["multiplier"], 3.2)
        self.assertEqual(payload["anomaly"]["baseline_tokens"], 20_000.0)
        self.assertEqual(payload["anomaly"]["current_tokens"], 64_000.0)
        json.dumps(payload, allow_nan=False)

        frame_en = watch_cli.render_frame(snap, None, width=80, lang="en")
        frame_en_ascii = watch_cli.render_frame(
            snap, None, width=80, lang="en", unicode_ok=False
        )
        frame_zh = watch_cli.render_frame(snap, None, width=80, lang="zh")
        self.assertIn("SPIKE 3.2x", frame_en)
        self.assertIn("突增 3.2x", frame_zh)
        burn_line_en = next(l for l in frame_en.splitlines() if l.startswith("Burn"))
        burn_line_en.encode("cp1252")
        frame_en_ascii.encode("cp1252")
        self._assert_no_control_chars(frame_en)
        self._assert_no_control_chars(frame_zh)

        # Compact narrow pane with large dollar amounts wraps without truncating spike
        big_snap = _make_snapshot(
            day="2026-12-26",
            generated_at="2026-12-26T10:00:00+00:00",
            tokens=124_000,
            cost_usd=123.40,
            hourly_tokens=hourly,
        )
        for width in (56, 40):
            comp_en = watch_cli.render_frame(
                big_snap, None, width=width, lang="en", compact=True
            )
            comp_zh = watch_cli.render_frame(
                big_snap, None, width=width, lang="zh", compact=True
            )
            self.assertIn("SPIKE 3.2x", comp_en)
            self.assertIn("突增 3.2x", comp_zh)
            comp_en.encode("ascii")
            comp_en.encode("cp1252")
            for line in comp_en.splitlines():
                self.assertLessEqual(watch_cli._display_width(line), width)
            for line in comp_zh.splitlines():
                self.assertLessEqual(watch_cli._display_width(line), width)

        # Spike remains visible even when cost_usd is missing (None)
        no_cost_snap = _make_snapshot(cost_usd=None, hourly_tokens=hourly)
        self.assertIn("SPIKE 3.2x", watch_cli.render_frame(no_cost_snap, None, lang="en"))
        self.assertIn("突增 3.2x", watch_cli.render_frame(no_cost_snap, None, lang="zh"))

        # Demo mode stays calm (no false spike banner)
        code_d, out_d, _ = _invoke_watch_non_tty(["--demo", "--once", "--lang", "en"])
        self.assertEqual(code_d, 0)
        self.assertNotIn("SPIKE", out_d)
        code_dj, out_dj, _ = _invoke_watch_non_tty(["--demo", "--once", "--json"])
        self.assertEqual(code_dj, 0)
        demo_payload = json.loads(out_dj)
        self.assertFalse(demo_payload["anomaly"]["is_spike"])

    def test_export_snapshot_validation_rejects_unsafe_paths_exit_two(self) -> None:
        with tempfile.TemporaryDirectory(prefix="watch-export-val-") as tmp:
            real_dir = os.path.join(tmp, "real_dir")
            os.makedirs(real_dir)
            real_file = os.path.join(real_dir, "target.json")
            with open(real_file, "w", encoding="utf-8") as handle:
                handle.write("original")

            link_file = os.path.join(tmp, "link.json")
            dangling_link = os.path.join(tmp, "dangling.json")
            link_dir = os.path.join(tmp, "link_dir")
            os.symlink(real_file, link_file)
            os.symlink(os.path.join(tmp, "missing.json"), dangling_link)
            os.symlink(real_dir, link_dir)

            bad_paths = [
                "",
                "   ",
                "bad\x00.json",
                "bad\n.json",
                "bad\r.json",
                "bad\x1b[31m.json",
                "bad\u202e.json",
                tmp + os.sep,
                real_dir,
                link_file,
                dangling_link,
                os.path.join(link_dir, "out.json"),
                os.path.join(link_dir, "..", "real_dir", "out.json"),
            ]
            for bad in bad_paths:
                for lang in ("en", "zh"):
                    with self.subTest(bad=bad, lang=lang):
                        code, stdout, stderr = _invoke_watch_non_tty(
                            ["--demo", "--once", "--export-snapshot", bad, "--lang", lang]
                        )
                        self.assertEqual(
                            code, 2, f"bad={bad!r} stdout={stdout!r} stderr={stderr!r}"
                        )
                        self.assertEqual(stdout, "")
                        self.assertEqual(len(stderr.strip().splitlines()), 1)
                        self.assertIn("--export-snapshot", stderr)
                        self.assertNotIn(tmp, stderr)
                        self.assertNotIn("real_dir", stderr)
                        if lang == "zh":
                            self.assertIsNotNone(_CJK_RE.search(stderr))
                        else:
                            self.assertIsNone(_CJK_RE.search(stderr))

            # Target file must remain completely untouched
            with open(real_file, "r", encoding="utf-8") as handle:
                self.assertEqual(handle.read(), "original")

    def test_export_snapshot_json_markdown_atomic_perms_and_privacy(self) -> None:
        hourly = [0] * 6 + [20_000, 20_000, 20_000, 64_000] + [0] * 14
        secret_snap = _make_snapshot(
            day="2026-12-26",
            generated_at="2026-12-26T10:00:00+00:00",
            tokens=124_000,
            cost_usd=1.62,
            unpriced_share=0.0,
            cache_hit_rate=0.842,
            hourly_tokens=hourly,
            path="/Users/alice/secret/log.jsonl",
            cwd="/Users/alice/private-repo",
            username="alice",
            session_id="sess-secret-123",
            prompt="top secret prompt body",
        )
        raw_cfg = {
            "monthly_usd": 100.0,
            "daily_usd": 10.0,
            "warn_percent": 80.0,
            "path": "/Users/alice/.cache/budget-v1.json",
        }
        with tempfile.TemporaryDirectory(prefix="watch-export-ok-") as tmp:
            json_path = os.path.join(tmp, "nested", "status.json")
            txt_path = os.path.join(tmp, "status.out")
            md_en_path = os.path.join(tmp, "card_en.md")
            md_zh_path = os.path.join(tmp, "card_zh.MARKDOWN")

            with _patch_fetch_line(mock.Mock(return_value=(secret_snap, None))), \
                    mock.patch.object(budget_cli, "load_budget", return_value=raw_cfg):
                for out_path, lang in (
                    (json_path, "en"),
                    (txt_path, "en"),
                    (md_en_path, "en"),
                    (md_zh_path, "zh"),
                ):
                    code, _, err = _invoke_watch_non_tty(
                        [
                            "--once",
                            "--alert-usd", "1.00",
                            "--export-snapshot", out_path,
                            "--lang", lang,
                        ]
                    )
                    self.assertEqual(code, 0, f"path={out_path} err={err!r}")

            # Verify POSIX 0600 permissions and no leftover temp files
            if os.name == "posix":
                for p in (json_path, txt_path, md_en_path, md_zh_path):
                    mode = stat.S_IMODE(os.lstat(p).st_mode)
                    self.assertEqual(mode, 0o600, f"{p}: expected 0600, got {oct(mode)}")
            for root, _dirs, files in os.walk(tmp):
                self.assertFalse(
                    any(name.endswith(".tmp") for name in files),
                    f"Leftover temp file in {root}: {files}",
                )

            # Verify strict JSON contents and zero privacy leakage
            for p in (json_path, txt_path):
                with open(p, "r", encoding="utf-8") as handle:
                    raw_text = handle.read()
                self.assertIsNone(_NAN_INF_RE.search(raw_text))
                for forbidden in (
                    "/Users/alice",
                    "private-repo",
                    "sess-secret-123",
                    "top secret prompt body",
                    "budget-v1.json",
                    tmp,
                ):
                    self.assertNotIn(forbidden, raw_text)
                data = json.loads(raw_text)
                json.dumps(data, allow_nan=False)
                self.assertEqual(data["schema"], 1)
                self.assertTrue(data["anomaly"]["is_spike"])
                self.assertEqual(data["anomaly"]["multiplier"], 3.2)
                self.assertEqual(data["budget"]["status"], "ok")
                self.assertEqual(data["efficiency"]["cache_hit_rate"], 0.842)
                self.assertIsNotNone(data["activity"])
                self.assertTrue(data["alert_triggered"])

            # Verify bilingual Markdown status cards
            with open(md_en_path, "r", encoding="utf-8") as handle:
                md_en = handle.read()
            with open(md_zh_path, "r", encoding="utf-8") as handle:
                md_zh = handle.read()
            self.assertIn("# tokens watch", md_en)
            self.assertIn("SPIKE 3.2x", md_en)
            self.assertIn("ALERT: spend", md_en)
            self.assertIn("cache 84.2%", md_en)
            self.assertIn("突增 3.2x", md_zh)
            self.assertIn("告警：花费", md_zh)
            self.assertIn("缓存 84.2%", md_zh)
            for forbidden in ("/Users/alice", "sess-secret-123", "top secret prompt body", tmp):
                self.assertNotIn(forbidden, md_en)
                self.assertNotIn(forbidden, md_zh)

            # Unavailable snapshot updates file cleanly and returns exit 1
            unavail_path = os.path.join(tmp, "unavail.json")
            with _patch_fetch_line(mock.Mock(return_value=(None, "unavailable"))), \
                    mock.patch.object(budget_cli, "load_budget", return_value=None):
                u_code, _, _ = _invoke_watch_non_tty(
                    ["--once", "--export-snapshot", unavail_path]
                )
            self.assertEqual(u_code, 1)
            with open(unavail_path, "r", encoding="utf-8") as handle:
                u_data = json.loads(handle.read())
            self.assertFalse(u_data["has_snapshot"])
            self.assertFalse(u_data["anomaly"]["is_spike"])

    def test_export_snapshot_live_tty_updates_and_blocks_symlink_swap(self) -> None:
        with tempfile.TemporaryDirectory(prefix="watch-export-tty-") as tmp:
            out_path = os.path.join(tmp, "live.json")
            snaps = [
                (_make_snapshot(tokens=10_000, cost_usd=0.50), True),
                (_make_snapshot(tokens=25_000, cost_usd=1.25), True),
            ]
            poll_iter = iter(snaps)
            quit_answers = iter([False, True])
            stdout_buf = _NonTtyStringIO()
            stdin_buf = _NonTtyStringIO()
            with mock.patch.object(sys, "stdout", stdout_buf), \
                    mock.patch.object(sys, "stdin", stdin_buf), \
                    mock.patch.object(watch_cli, "_poll_snapshot", side_effect=lambda *a, **k: next(poll_iter)), \
                    mock.patch.object(watch_cli, "_load_readonly_budget_config", return_value=None), \
                    mock.patch.object(watch_cli, "_wait_or_quit_posix", side_effect=lambda *a, **k: next(quit_answers)), \
                    mock.patch.object(watch_cli, "_wait_or_quit_windows", side_effect=lambda *a, **k: next(quit_answers)):
                code = watch_cli._run_live_tty(
                    port=8765,
                    interval=1.0,
                    lang="en",
                    demo=False,
                    export_snapshot=out_path,
                )
            self.assertEqual(code, 0)
            with open(out_path, "r", encoding="utf-8") as handle:
                data = json.loads(handle.read())
            self.assertEqual(data["tokens"], 25_000)
            self.assertEqual(data["cost_usd"], 1.25)

            # Swap target to symlink mid-run -> aborts with exit 2 and single-line error
            os.unlink(out_path)
            decoy = os.path.join(tmp, "decoy.json")
            with open(decoy, "w", encoding="utf-8") as handle:
                handle.write("untouched")
            os.symlink(decoy, out_path)
            stderr_buf = _NonTtyStringIO()
            with mock.patch.object(sys, "stdout", _NonTtyStringIO()), \
                    mock.patch.object(sys, "stdin", _NonTtyStringIO()), \
                    mock.patch.object(sys, "stderr", stderr_buf), \
                    mock.patch.object(watch_cli, "_poll_snapshot", return_value=(snaps[0][0], True)), \
                    mock.patch.object(watch_cli, "_load_readonly_budget_config", return_value=None):
                swap_code = watch_cli._run_live_tty(
                    port=8765,
                    interval=1.0,
                    lang="en",
                    demo=False,
                    export_snapshot=out_path,
                )
            self.assertEqual(swap_code, 2)
            self.assertNotIn(tmp, stderr_buf.getvalue())
            with open(decoy, "r", encoding="utf-8") as handle:
                self.assertEqual(handle.read(), "untouched")

    def test_export_snapshot_dir_fd_macos_tmp_parent_and_error_separation(self) -> None:
        # P2-1: missing/../link_dir and missing/../real_dir rejected BEFORE makedirs
        with tempfile.TemporaryDirectory(prefix="watch-export-dotdot-") as tmp:
            real_dir = os.path.join(tmp, "real_dir")
            os.makedirs(real_dir)
            link_dir = os.path.join(tmp, "link_dir")
            os.symlink(real_dir, link_dir)
            nonexist_dir = os.path.join(tmp, "nonexist")
            for sub in ("link_dir", "real_dir"):
                bad_path = os.path.join(nonexist_dir, "..", sub, "out.json")
                for lang in ("en", "zh"):
                    with self.subTest(bad_path=bad_path, lang=lang):
                        code, stdout, stderr = _invoke_watch_non_tty(
                            ["--demo", "--once", "--export-snapshot", bad_path, "--lang", lang]
                        )
                        self.assertEqual(code, 2, f"stderr={stderr!r}")
                        self.assertEqual(stdout, "")
                        self.assertEqual(len(stderr.strip().splitlines()), 1)
                        self.assertNotIn(tmp, stderr)
                        self.assertFalse(
                            os.path.exists(nonexist_dir),
                            f"makedirs leaked empty dir {nonexist_dir}",
                        )

        # P1-1: live POSIX dir_fd + O_NOFOLLOW path executes and enforces 0o600 under umask 000
        if os.name == "posix" and hasattr(os, "O_NOFOLLOW") and hasattr(os, "O_DIRECTORY"):
            self.assertTrue(watch_cli._supports_dir_fd_atomic_replace())
            with tempfile.TemporaryDirectory(prefix="watch-export-dirfd-") as tmp:
                out_path = os.path.join(tmp, "dirfd.json")
                with open(out_path, "w", encoding="utf-8") as handle:
                    handle.write("{}")
                os.chmod(out_path, 0o644)

                seen_flags: List[int] = []
                real_os_open = os.open

                def spy_open(path, flags, mode=0o777, *args, **kwargs):
                    seen_flags.append(flags)
                    return real_os_open(path, flags, mode, *args, **kwargs)

                old_umask = os.umask(0o000)
                try:
                    # Keep dir_fd branch active while spy wrapper replaces os.open identity.
                    with mock.patch.object(
                        watch_cli, "_supports_dir_fd_atomic_replace", return_value=True
                    ), mock.patch.object(os, "open", side_effect=spy_open):
                        code, _, err = _invoke_watch_non_tty(
                            ["--demo", "--once", "--export-snapshot", out_path]
                        )
                finally:
                    os.umask(old_umask)

                self.assertEqual(code, 0, f"stderr={err!r}")
                self.assertTrue(
                    any((f & os.O_DIRECTORY) and (f & os.O_NOFOLLOW) for f in seen_flags),
                    f"Expected parent dir_fd O_DIRECTORY|O_NOFOLLOW open, got flags={seen_flags!r}",
                )
                self.assertTrue(
                    any((f & os.O_CREAT) and (f & os.O_EXCL) and (f & os.O_NOFOLLOW) for f in seen_flags),
                    f"Expected temp O_CREAT|O_EXCL|O_NOFOLLOW open, got flags={seen_flags!r}",
                )
                mode = stat.S_IMODE(os.lstat(out_path).st_mode)
                self.assertEqual(mode, 0o600, f"Expected 0o600 under umask 000, got {oct(mode)}")

            # P1-2: direct child under macOS /tmp system symlink directory succeeds with 0o600
            if sys.platform == "darwin":
                tmp_target = os.path.join(
                    "/tmp",
                    f"tokens-watch-r128-{os.getpid()}-{os.urandom(6).hex()}.json",
                )
                try:
                    t_code, _, t_err = _invoke_watch_non_tty(
                        ["--demo", "--once", "--export-snapshot", tmp_target]
                    )
                    self.assertEqual(t_code, 0, f"macOS /tmp export failed: stderr={t_err!r}")
                    self.assertEqual(stat.S_IMODE(os.lstat(tmp_target).st_mode), 0o600)
                finally:
                    try:
                        os.unlink(tmp_target)
                    except OSError:
                        pass

        # P1-2: PermissionError / EROFS during open returns exit 1 (not exit 2)
        with tempfile.TemporaryDirectory(prefix="watch-export-eacces-") as tmp:
            denied_path = os.path.join(tmp, "denied.json")
            use_dir_fd = hasattr(os, "O_DIRECTORY") and hasattr(os, "O_NOFOLLOW")
            # On Windows Python 3.9, tempfile.mkstemp retries PermissionError up to
            # TMP_MAX (2^31-1) times when the directory is still writable, so patch
            # tempfile.mkstemp directly on the non-dir_fd fallback path.
            for err_exc in (
                PermissionError(errno.EACCES, "permission denied"),
                OSError(errno.EROFS, "read-only fs"),
            ):
                for lang in ("en", "zh"):
                    with self.subTest(exc=err_exc, lang=lang):
                        fail_ctx = (
                            mock.patch.object(os, "open", side_effect=err_exc)
                            if use_dir_fd
                            else mock.patch.object(tempfile, "mkstemp", side_effect=err_exc)
                        )
                        with mock.patch.object(
                            watch_cli, "_supports_dir_fd_atomic_replace", return_value=use_dir_fd
                        ), fail_ctx:
                            code, stdout, stderr = _invoke_watch_non_tty(
                                ["--demo", "--once", "--export-snapshot", denied_path, "--lang", lang]
                            )
                        self.assertEqual(code, 1, f"stderr={stderr!r}")
                        self.assertEqual(stdout, "")
                        self.assertEqual(len(stderr.strip().splitlines()), 1)
                        self.assertNotIn(tmp, stderr)
                        if lang == "zh":
                            self.assertIsNotNone(_CJK_RE.search(stderr))
                        else:
                            self.assertIsNone(_CJK_RE.search(stderr))

        # P2-2: _ExportPathError isolates allow_nan=False ValueError from path errors
        with tempfile.TemporaryDirectory(prefix="watch-export-nan-") as tmp:
            nan_path = os.path.join(tmp, "nan.json")
            poisoned = watch_cli.build_payload(_make_snapshot())
            poisoned["tokens"] = float("nan")
            with self.assertRaises(ValueError) as ctx:
                watch_cli._export_snapshot_file(nan_path, poisoned, lang="en")
            self.assertNotIsInstance(ctx.exception, watch_cli._ExportPathError)

            with mock.patch.object(
                watch_cli, "_export_snapshot_file", side_effect=ValueError("nan")
            ):
                code, stdout, stderr = _invoke_watch_non_tty(
                    ["--demo", "--once", "--export-snapshot", nan_path, "--lang", "en"]
                )
            self.assertEqual(code, 1, f"stderr={stderr!r}")
            self.assertEqual(stdout, "")
            self.assertIn("failed to write", stderr)



def _spike_snapshot(**overrides: Any) -> Dict[str, Any]:
    base = _make_snapshot(
        tokens=1_200_000,
        cost_usd=4.82,
        hourly_tokens=[10_000, 12_000, 11_000, 10_500, 200_000],
    )
    base.update(overrides)
    return base


class WatchOnelineTicksTests(unittest.TestCase):
    """Tests for ``--oneline`` rendering and ``--max-ticks`` polling."""

    def _fetch_ok(self, **snap: Any):
        return _patch_fetch_line(lambda port=None: (_make_snapshot(**snap), None))

    def test_oneline_example_shape_is_single_ascii_line(self) -> None:
        snap = _make_snapshot(tokens=1_200_000, cost_usd=4.82)
        line = watch_cli.render_oneline(
            snap,
            budget_cfg={"daily_usd": 7.77},
            lang="en",
        )
        self.assertTrue(line.startswith("tokens: 1.2M tok | $4.82 | "), line)
        self.assertRegex(line, r"\| [0-9.]+k? tok/h \| 62% cap$")
        self.assertNotIn("\n", line)
        self.assertNotIn("\r", line)
        line.encode("cp1252")
        line.encode("ascii")

    def test_oneline_zh_is_single_line_chinese(self) -> None:
        line = watch_cli.render_oneline(
            _make_snapshot(tokens=1_200_000, cost_usd=4.82),
            budget_cfg={"daily_usd": 7.77},
            lang="zh",
        )
        self.assertTrue(line.startswith("用量: 1.2M tok | $4.82 | "), line)
        self.assertIn("tok/时", line)
        self.assertTrue(line.endswith("预算 62%"), line)
        self.assertNotIn("\n", line)

    def test_oneline_alert_and_spike_markers(self) -> None:
        for lang, alert, spike in (("en", "ALERT", "SPIKE"), ("zh", "告警", "突增")):
            with self.subTest(lang=lang):
                quiet = watch_cli.render_oneline(_make_snapshot(), lang=lang)
                self.assertNotIn(alert, quiet)
                self.assertNotIn(spike, quiet)
                alerted = watch_cli.render_oneline(
                    _make_snapshot(cost_usd=3.0),
                    alert_usd=Decimal("2"),
                    lang=lang,
                )
                self.assertIn(f"| {alert}", alerted)
                over = watch_cli.render_oneline(
                    _make_snapshot(cost_usd=3.0),
                    budget_cfg={"daily_usd": 2.0},
                    lang=lang,
                )
                self.assertIn(alert, over)
                self.assertIn("150%", over)
                spiking = watch_cli.render_oneline(_spike_snapshot(), lang=lang)
                self.assertRegex(spiking, spike + r" [0-9]+\.[0-9]x$")
                for text in (alerted, over, spiking):
                    self.assertNotIn("\n", text)

    def test_oneline_unavailable_and_hostile_inputs_stay_single_line(self) -> None:
        for lang in ("en", "zh"):
            for snap in (None, {}, {"has_snapshot": False, "error": "a\nb\x1b[2J"}):
                with self.subTest(lang=lang, snap=snap):
                    line = watch_cli.render_oneline(snap, lang=lang)
                    self.assertTrue(line)
                    self.assertNotIn("\n", line)
                    self.assertNotIn("\x1b", line)
        hostile = _make_snapshot(
            tokens=float("nan"), cost_usd=float("inf"), top_source="x\ny\x1b[31m"
        )
        line = watch_cli.render_oneline(hostile, lang="en")
        self.assertNotIn("\n", line)
        self.assertIsNone(_NAN_INF_RE.search(line))

    def test_oneline_count_formatting_boundaries(self) -> None:
        fmt = watch_cli._format_oneline_count
        self.assertEqual(fmt(0), "0")
        self.assertEqual(fmt(999), "999")
        self.assertEqual(fmt(1_000), "1k")
        self.assertEqual(fmt(1_250), "1.2k")
        self.assertEqual(fmt(420_000), "420k")
        self.assertEqual(fmt(999_950), "1M")
        self.assertEqual(fmt(1_200_000), "1.2M")
        self.assertEqual(fmt(2_500_000_000), "2.5B")
        self.assertEqual(fmt(None), "-")
        self.assertEqual(fmt(True), "-")
        self.assertEqual(fmt(float("nan")), "-")
        self.assertEqual(fmt(-5), "-")

    def test_parse_max_ticks_strictness(self) -> None:
        self.assertEqual(watch_cli.parse_max_ticks("1"), 1)
        self.assertEqual(watch_cli.parse_max_ticks("100000"), 100000)
        self.assertEqual(watch_cli.parse_max_ticks(7), 7)
        for bad in (
            True, False, None, 0, -1, 100001, 1.0, "0", "-3", "100001", "", " 3",
            "3 ", "+3", "1.5", "1e3", "1_0", "abc", "\uff11", "9" * 30,
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    watch_cli.parse_max_ticks(bad)

    def test_oneline_once_demo_cli_en_zh(self) -> None:
        for lang in ("en", "zh"):
            with self.subTest(lang=lang):
                code, out, err = _invoke_watch_non_tty(
                    ["--demo", "--oneline", "--once", "--lang", lang]
                )
                self.assertEqual(code, 0, err)
                self.assertEqual(err, "")
                self.assertTrue(out.endswith("\n"))
                self.assertEqual(out.count("\n"), 1)
                self.assertIn("|", out)
                if lang == "en":
                    out.encode("cp1252")
                    self.assertIsNone(_CJK_RE.search(out))
                else:
                    self.assertIsNotNone(_CJK_RE.search(out))

    def test_oneline_unavailable_exit_one_single_line(self) -> None:
        with _patch_fetch_line(lambda port=None: (None, "connection_refused")):
            code, out, _err = _invoke_watch_non_tty(["--oneline", "--once"])
        self.assertEqual(code, 1)
        self.assertEqual(out, "tokens: data unavailable\n")

    def test_oneline_non_tty_without_ticks_samples_once(self) -> None:
        calls = []
        with _patch_fetch_line(lambda port=None: (calls.append(1) or _make_snapshot(), None)):
            code, out, _err = _invoke_watch_non_tty(["--oneline"])
        self.assertEqual(code, 0)
        self.assertEqual(len(calls), 1)
        self.assertEqual(out.count("\n"), 1)

    def test_oneline_conflicts_are_single_line_exit_two(self) -> None:
        for lang, needle in (("en", "error:"), ("zh", "错误：")):
            for flag in ("--json", "--compact"):
                with self.subTest(lang=lang, flag=flag):
                    code, out, err = _invoke_watch_non_tty(
                        ["--demo", "--oneline", flag, "--lang", lang]
                    )
                    self.assertEqual(code, 2)
                    self.assertEqual(out, "")
                    self.assertEqual(err.count("\n"), 1)
                    self.assertTrue(err.startswith(needle), err)
                    self.assertIn("--oneline", err)

    def test_max_ticks_invalid_values_single_line_exit_two(self) -> None:
        cases = [
            ["--max-ticks", "0"],
            ["--max-ticks", "-1"],
            ["--max-ticks", "100001"],
            ["--max-ticks", "1.5"],
            ["--max-ticks", "abc"],
            ["--max-ticks", "True"],
            ["--max-ticks="],
            ["--max-ticks=0"],
            ["--max-ticks"],
            ["--max-ticks", "--demo"],
            ["--max-ticks", "2", "--max-ticks", "3"],
            ["--max-ticks=2", "--max-ticks", "2"],
        ]
        for lang, needle in (("en", "error:"), ("zh", "错误：")):
            for argv in cases:
                with self.subTest(lang=lang, argv=argv):
                    code, out, err = _invoke_watch_non_tty([*argv, "--lang", lang])
                    self.assertEqual(code, 2)
                    self.assertEqual(out, "")
                    self.assertEqual(err.count("\n"), 1, err)
                    self.assertTrue(err.startswith(needle), err)
                    self.assertIn("--max-ticks", err)

    def test_max_ticks_conflicts_with_once(self) -> None:
        for lang, needle in (("en", "error:"), ("zh", "错误：")):
            with self.subTest(lang=lang):
                code, out, err = _invoke_watch_non_tty(
                    ["--demo", "--once", "--max-ticks", "2", "--lang", lang]
                )
                self.assertEqual(code, 2)
                self.assertEqual(out, "")
                self.assertEqual(err.count("\n"), 1)
                self.assertTrue(err.startswith(needle))
                self.assertIn("--once", err)

    def test_help_takes_priority_over_new_flag_errors(self) -> None:
        for argv in (
            ["--help", "--max-ticks", "0"],
            ["--max-ticks", "--help"],
            ["--oneline", "--json", "--help"],
            ["--max-ticks", "2", "--once", "-h"],
        ):
            with self.subTest(argv=argv):
                code, out, err = _invoke_watch_non_tty(argv)
                self.assertEqual(code, 0)
                self.assertEqual(err, "")
                self.assertIn("--oneline", out)
                self.assertIn("--max-ticks", out)

    def test_max_ticks_runs_exact_n_samples_without_trailing_sleep(self) -> None:
        for n in (1, 3):
            with self.subTest(n=n):
                calls = []

                def fake_fetch(port=None, _calls=calls):
                    _calls.append(1)
                    return _make_snapshot(tokens=1000 * len(_calls)), None

                with _patch_fetch_line(fake_fetch), \
                        mock.patch.object(watch_cli.time, "sleep") as sleeper, \
                        mock.patch.object(watch_cli, "_load_readonly_budget_config", return_value=None):
                    code, out, err = _invoke_watch_non_tty(
                        ["--oneline", "--max-ticks", str(n), "--interval", "1"]
                    )
                self.assertEqual(code, 0, err)
                self.assertEqual(len(calls), n)
                self.assertEqual(sleeper.call_count, n - 1)
                self.assertEqual(len(out.splitlines()), n)
                self.assertEqual(out.count("\n"), n)

    def test_max_ticks_plain_frames_without_oneline(self) -> None:
        with mock.patch.object(watch_cli.time, "sleep") as sleeper:
            code, out, err = _invoke_watch_non_tty(
                ["--demo", "--max-ticks", "2", "--interval", "1", "--lang", "en"]
            )
        self.assertEqual(code, 0, err)
        self.assertEqual(sleeper.call_count, 1)
        self.assertEqual(out.count("tokens watch |"), 2)
        self.assertNotIn("\x1b", out)

    def test_max_ticks_exports_snapshot_every_tick(self) -> None:
        with tempfile.TemporaryDirectory(prefix="watch-ticks-") as tmp:
            out_path = os.path.join(tmp, "snap.json")
            real_export = watch_cli._export_snapshot_file
            seen = []

            def spy(path, payload, *, lang="en"):
                seen.append(payload["tokens"])
                return real_export(path, payload, lang=lang)

            with mock.patch.object(watch_cli, "_export_snapshot_file", side_effect=spy), \
                    mock.patch.object(watch_cli.time, "sleep") as sleeper:
                code, out, err = _invoke_watch_non_tty(
                    [
                        "--demo", "--oneline", "--max-ticks", "3", "--interval", "1",
                        "--export-snapshot", out_path,
                    ]
                )
            self.assertEqual(code, 0, err)
            self.assertEqual(len(seen), 3)
            self.assertEqual(sleeper.call_count, 2)
            self.assertEqual(len(out.splitlines()), 3)
            with open(out_path, "r", encoding="utf-8") as handle:
                self.assertEqual(json.loads(handle.read())["tokens"], seen[-1])

    def test_max_ticks_export_failure_stops_early(self) -> None:
        with mock.patch.object(
            watch_cli, "_export_snapshot_file", side_effect=OSError("disk")
        ), mock.patch.object(watch_cli.time, "sleep") as sleeper:
            with tempfile.TemporaryDirectory(prefix="watch-ticks-") as tmp:
                code, out, err = _invoke_watch_non_tty(
                    [
                        "--demo", "--oneline", "--max-ticks", "4",
                        "--export-snapshot", os.path.join(tmp, "x.json"),
                    ]
                )
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertEqual(err.count("\n"), 1)
        sleeper.assert_not_called()

    def test_max_ticks_keyboard_interrupt_is_graceful(self) -> None:
        with mock.patch.object(watch_cli.time, "sleep", side_effect=KeyboardInterrupt):
            code, out, _err = _invoke_watch_non_tty(
                ["--demo", "--oneline", "--max-ticks", "5"]
            )
        self.assertEqual(code, 0)
        self.assertEqual(len(out.splitlines()), 1)

    def test_max_ticks_live_tty_stops_after_n_without_extra_wait(self) -> None:
        polls = []

        def fake_poll(*_a, **_k):
            polls.append(1)
            return _make_snapshot(), True

        stdout_buf = _NonTtyStringIO()
        with mock.patch.object(sys, "stdout", stdout_buf), \
                mock.patch.object(sys, "stdin", _NonTtyStringIO()), \
                mock.patch.object(watch_cli, "_poll_snapshot", side_effect=fake_poll), \
                mock.patch.object(watch_cli, "_load_readonly_budget_config", return_value=None), \
                mock.patch.object(watch_cli, "_wait_or_quit_posix", return_value=False) as wait_posix, \
                mock.patch.object(watch_cli, "_wait_or_quit_windows", return_value=False) as wait_win:
            code = watch_cli._run_live_tty(
                port=8765, interval=1.0, lang="en", demo=False, max_ticks=3
            )
        self.assertEqual(code, 0)
        self.assertEqual(len(polls), 3)
        self.assertEqual(wait_posix.call_count + wait_win.call_count, 2)

    def test_legacy_once_abbreviations_still_resolve(self) -> None:
        for flag in ("--o", "--on", "--onc"):
            with self.subTest(flag=flag):
                code, out, _err = _invoke_watch_non_tty(["--demo", flag, "--lang", "en"])
                self.assertEqual(code, 0)
                self.assertIn("tokens watch |", out)

    def test_new_string_keys_parity_and_ascii_en(self) -> None:
        en = watch_cli._STRINGS["en"]
        zh = watch_cli._STRINGS["zh"]
        self.assertEqual(set(en), set(zh))
        formatter = __import__("string").Formatter()
        for key in en:
            en_ph = {f for _l, f, _s, _c in formatter.parse(en[key]) if f}
            zh_ph = {f for _l, f, _s, _c in formatter.parse(zh[key]) if f}
            self.assertEqual(en_ph, zh_ph, key)
        for key in (
            "err_max_ticks", "err_max_ticks_once", "err_oneline_conflict",
            "err_compact_conflict",
            "oneline_prefix", "oneline_unavailable", "oneline_tokens",
            "oneline_rate", "oneline_cap", "oneline_alert",
        ):
            en[key].encode("cp1252")
            self.assertIsNone(_CJK_RE.search(en[key]), key)

    def test_watch_oneline_and_json_avoid_heavy_stdlib_imports(self) -> None:
        import subprocess
        from pathlib import Path

        src_dir = str(Path(__file__).resolve().parents[1] / "src")
        forbidden = (
            "statistics",
            "fractions",
            "random",
            "bisect",
            "shutil",
            "fnmatch",
            "zlib",
            "bz2",
            "lzma",
        )
        probe = (
            "import json, sys\n"
            "before = set(sys.modules)\n"
            "from tokens_cli import cli\n"
            "code = cli.main(sys.argv[1:])\n"
            "added = sorted(set(sys.modules) - before)\n"
            "assert code == 0, f'exit={code}'\n"
            "print('__WATCH_IMPORTS__:' + json.dumps(added), file=sys.stderr)\n"
        )
        with tempfile.TemporaryDirectory(prefix="watch-imports-") as tmp_home:
            env = {
                "PATH": os.environ.get("PATH", ""),
                "HOME": tmp_home,
                "USERPROFILE": tmp_home,
                "PYTHONPATH": src_dir,
                "TZ": "UTC",
            }
            for win_key in ("SystemRoot", "SYSTEMROOT", "PATHEXT", "COMSPEC"):
                if win_key in os.environ:
                    env[win_key] = os.environ[win_key]
            for argv in (
                ["watch", "--demo", "--once", "--oneline"],
                ["watch", "--demo", "--json"],
            ):
                with self.subTest(argv=argv):
                    proc = subprocess.run(
                        [sys.executable, "-c", probe, *argv],
                        env=env,
                        capture_output=True,
                        text=True,
                        check=True,
                    )
                    payload_line = next(
                        (
                            line[len("__WATCH_IMPORTS__:"):]
                            for line in proc.stderr.splitlines()
                            if line.startswith("__WATCH_IMPORTS__:")
                        ),
                        None,
                    )
                    self.assertIsNotNone(payload_line, f"missing probe output: {proc.stderr!r}")
                    added = set(json.loads(payload_line))
                    leaked = sorted(added.intersection(forbidden))
                    self.assertEqual([], leaked, f"unexpected stdlib imports for {argv}: {leaked}")

    def test_terminal_width_prefers_columns_then_os_terminal_size(self) -> None:
        with mock.patch.dict(os.environ, {"COLUMNS": "112"}, clear=False):
            self.assertEqual(watch_cli._terminal_width(), 112)
        with mock.patch.dict(os.environ, {"COLUMNS": "5"}, clear=False):
            self.assertEqual(watch_cli._terminal_width(), watch_cli.MIN_WIDTH)
        for bad in ("", "0", "-10", "wide"):
            with self.subTest(columns=bad), \
                    mock.patch.dict(os.environ, {"COLUMNS": bad}, clear=False), \
                    mock.patch("os.get_terminal_size", return_value=os.terminal_size((96, 24))):
                self.assertEqual(watch_cli._terminal_width(), 96)
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("COLUMNS", None)
            with mock.patch("os.get_terminal_size", side_effect=OSError("not a tty")):
                self.assertEqual(watch_cli._terminal_width(), watch_cli.DEFAULT_WIDTH)

    def test_median_exact_odd_even_and_empty(self) -> None:
        with self.assertRaises(ValueError):
            watch_cli._median([])
        self.assertEqual(watch_cli._median([30, 10, 20]), 20)
        self.assertEqual(watch_cli._median([10, 20, 30, 40]), 25.0)
        self.assertIsInstance(watch_cli._median([10, 20]), float)
        dec_med = watch_cli._median([Decimal("1.1"), Decimal("2.2"), Decimal("5.0"), Decimal("0.1")])
        self.assertEqual(dec_med, Decimal("1.65"))
        self.assertIsInstance(dec_med, Decimal)


class WatchCompactQuietHudTests(unittest.TestCase):
    """Tests for compact 3-4 line HUD and ``--quiet`` alert-only mode."""

    def test_compact_hud_3_to_4_lines_en_zh_and_width_48(self) -> None:
        with mock.patch.dict(os.environ, {"COLUMNS": "48"}, clear=False):
            for lang in ("en", "zh"):
                with self.subTest(lang=lang, alert=False):
                    code, out, err = _invoke_watch_non_tty(
                        ["--demo", "--once", "--compact", "--lang", lang]
                    )
                    self.assertEqual(code, 0, err)
                    self.assertEqual(err, "")
                    lines = out.splitlines()
                    self.assertEqual(len(lines), 3, out)
                    self.assertIn("$1.62", lines[0])
                    self.assertIn("[OK]", lines[0])
                    self.assertIn("tok", lines[1])
                    self.assertIn("%", lines[1])
                    for line in lines:
                        self.assertLessEqual(watch_cli._display_width(line), 56)
                    if lang == "en":
                        out.encode("ascii")
                        out.encode("cp1252")
                        self.assertIn("cache ", lines[1])
                        self.assertIn("Pk 09:00", lines[2])
                    else:
                        self.assertIn("缓存 ", lines[1])
                        self.assertIn("峰 09:00", lines[2])

                with self.subTest(lang=lang, alert=True):
                    code, out, err = _invoke_watch_non_tty(
                        [
                            "--demo", "--once", "--compact",
                            "--alert-usd", "1.00", "--lang", lang,
                        ]
                    )
                    self.assertEqual(code, 0, err)
                    lines = out.splitlines()
                    self.assertEqual(len(lines), 4, out)
                    if lang == "en":
                        out.encode("ascii")
                        out.encode("cp1252")
                        self.assertIn("ALERT $1.62>=$1.00", lines[3])
                    else:
                        self.assertIn("告警 $1.62>=$1.00", lines[3])

        # Explicit 48-col rendering keeps every line <= 48 display columns
        hourly = [0] * 6 + [20_000, 20_000, 20_000, 64_000] + [0] * 14
        snap = _make_snapshot(
            day="2026-12-26",
            generated_at="2026-12-26T10:00:00+00:00",
            tokens=124_000,
            cost_usd=1.82,
            cache_hit_rate=0.842,
            hourly_tokens=hourly,
            budget={"monthly_usd": 100.0, "month_spent_usd": 42.5, "month_percent": 42.5, "status": "ok"},
        )
        for lang in ("en", "zh"):
            frame = watch_cli.render_frame(
                snap, None, width=48, lang=lang, alert_usd=Decimal("1.50"), compact=True
            )
            lines = frame.splitlines()
            self.assertEqual(len(lines), 4, frame)
            for line in lines:
                self.assertLessEqual(watch_cli._display_width(line), 48, line)
            if lang == "en":
                frame.encode("ascii")
                frame.encode("cp1252")
                self.assertIn("SPIKE 3.2x", lines[2])
            else:
                self.assertIn("突增 3.2x", lines[2])

    def test_compact_unavailable_is_concise_and_narrow(self) -> None:
        with _patch_fetch_line(mock.Mock(return_value=(None, "offline"))):
            code_en, out_en, _ = _invoke_watch_non_tty(["--compact", "--once", "--lang", "en"])
            code_zh, out_zh, _ = _invoke_watch_non_tty(["--compact", "--once", "--lang", "zh"])
        self.assertEqual(code_en, 1)
        self.assertEqual(code_zh, 1)
        self.assertEqual(len(out_en.splitlines()), 2)
        self.assertEqual(len(out_zh.splitlines()), 2)
        out_en.encode("ascii")
        out_en.encode("cp1252")
        self.assertIn("tokens serve", out_en)
        self.assertIn("tokens serve", out_zh)

    def test_compact_conflicts_with_json_and_oneline_exit_two(self) -> None:
        for lang, needle in (("en", "error:"), ("zh", "错误：")):
            for argv in (
                ["--demo", "--compact", "--json", "--lang", lang],
                ["--demo", "--compact", "--oneline", "--lang", lang],
            ):
                with self.subTest(lang=lang, argv=argv):
                    code, out, err = _invoke_watch_non_tty(argv)
                    self.assertEqual(code, 2)
                    self.assertEqual(out, "")
                    self.assertEqual(err.count("\n"), 1, err)
                    self.assertTrue(err.startswith(needle), err)
                    self.assertIn("--compact", err)

    def test_quiet_once_mode_all_triggers_and_silence(self) -> None:
        # Calm demo snapshot stays completely silent on stdout
        code, out, err = _invoke_watch_non_tty(["--demo", "--once", "--quiet"])
        self.assertEqual(code, 0, err)
        self.assertEqual(out, "")
        self.assertEqual(err, "")

        # Unavailable snapshot stays silent on stdout with exit 1
        with _patch_fetch_line(mock.Mock(return_value=(None, "unavailable"))):
            code_u, out_u, _ = _invoke_watch_non_tty(["--once", "--quiet"])
        self.assertEqual(code_u, 1)
        self.assertEqual(out_u, "")

        # Each alert trigger emits output
        cases = [
            ("usd_alert", _make_snapshot(cost_usd=2.50), ["--alert-usd", "2.00"]),
            ("tok_alert", _make_snapshot(tokens=250_000), ["--alert-tokens", "200k"]),
            (
                "budget_warn",
                _make_snapshot(
                    cost_usd=8.50,
                    budget={"daily_usd": 10.0, "today_spent_usd": 8.50, "daily_percent": 85.0},
                ),
                [],
            ),
            (
                "budget_over",
                _make_snapshot(
                    cost_usd=12.0,
                    budget={"daily_usd": 10.0, "today_spent_usd": 12.0, "daily_percent": 120.0},
                ),
                [],
            ),
            ("spike", _spike_snapshot(), []),
        ]
        for label, snap, extra in cases:
            with self.subTest(trigger=label):
                with _patch_fetch_line(mock.Mock(return_value=(snap, None))), \
                        mock.patch.object(budget_cli, "load_budget", return_value=None):
                    c, o, e = _invoke_watch_non_tty(["--once", "--quiet", *extra])
                self.assertEqual(c, 0, e)
                self.assertTrue(o.strip(), f"expected output for {label}")

    def test_quiet_with_json_compact_oneline_and_no_budget(self) -> None:
        # --quiet --json: calm -> empty stdout; triggered -> valid JSON
        code_q, out_q, err_q = _invoke_watch_non_tty(["--demo", "--once", "--quiet", "--json"])
        self.assertEqual(code_q, 0, err_q)
        self.assertEqual(out_q, "")

        code_a, out_a, err_a = _invoke_watch_non_tty(
            ["--demo", "--once", "--quiet", "--json", "--alert-usd", "1.00"]
        )
        self.assertEqual(code_a, 0, err_a)
        self.assertTrue(json.loads(out_a)["alert_triggered"])

        # --quiet --compact
        code_cq, out_cq, _ = _invoke_watch_non_tty(["--demo", "--once", "--quiet", "--compact"])
        self.assertEqual(code_cq, 0)
        self.assertEqual(out_cq, "")

        code_ca, out_ca, _ = _invoke_watch_non_tty(
            ["--demo", "--once", "--quiet", "--compact", "--alert-tokens", "100k"]
        )
        self.assertEqual(code_ca, 0)
        self.assertEqual(len(out_ca.splitlines()), 4)
        self.assertIn("ALERT 128,400>=100,000", out_ca)

        # --quiet --oneline
        code_oq, out_oq, _ = _invoke_watch_non_tty(["--demo", "--once", "--quiet", "--oneline"])
        self.assertEqual(code_oq, 0)
        self.assertEqual(out_oq, "")

        code_oa, out_oa, _ = _invoke_watch_non_tty(
            ["--demo", "--once", "--quiet", "--oneline", "--alert-usd", "1.00"]
        )
        self.assertEqual(code_oa, 0)
        self.assertEqual(out_oa.count("\n"), 1)
        self.assertIn("ALERT", out_oa)

        # --no-budget prevents budget warn/over from waking --quiet
        over_snap = _make_snapshot(
            cost_usd=12.0,
            budget={"daily_usd": 10.0, "today_spent_usd": 12.0, "daily_percent": 120.0},
        )
        with _patch_fetch_line(mock.Mock(return_value=(over_snap, None))):
            code_nb, out_nb, _ = _invoke_watch_non_tty(["--once", "--quiet", "--no-budget"])
        self.assertEqual(code_nb, 0)
        self.assertEqual(out_nb, "")

    def test_quiet_max_ticks_filters_calm_and_exports_every_tick(self) -> None:
        snaps = [
            (_make_snapshot(tokens=10_000, cost_usd=0.50), None),
            (_make_snapshot(tokens=20_000, cost_usd=2.50), None),
            (_spike_snapshot(tokens=300_000, cost_usd=0.80), None),
            (_make_snapshot(tokens=310_000, cost_usd=0.90), None),
        ]
        poll_iter = iter(snaps)
        exported_tokens: List[int] = []
        real_export = watch_cli._export_snapshot_file

        def spy_export(path, payload, *, lang="en"):
            exported_tokens.append(payload["tokens"])
            return real_export(path, payload, lang=lang)

        with tempfile.TemporaryDirectory(prefix="watch-quiet-") as tmp:
            out_path = os.path.join(tmp, "quiet.json")
            with _patch_fetch_line(lambda port=None: next(poll_iter)), \
                    mock.patch.object(watch_cli, "_load_readonly_budget_config", return_value=None), \
                    mock.patch.object(watch_cli, "_export_snapshot_file", side_effect=spy_export), \
                    mock.patch.object(watch_cli.time, "sleep") as sleeper:
                code, out, err = _invoke_watch_non_tty(
                    [
                        "--quiet", "--oneline", "--max-ticks", "4",
                        "--interval", "1", "--alert-usd", "2.00",
                        "--export-snapshot", out_path,
                    ]
                )
            self.assertEqual(code, 0, err)
            self.assertEqual(sleeper.call_count, 3)
            self.assertEqual(exported_tokens, [10_000, 20_000, 300_000, 310_000])
            lines = out.splitlines()
            self.assertEqual(len(lines), 2, out)
            self.assertIn("ALERT", lines[0])
            self.assertIn("SPIKE", lines[1])
            with open(out_path, "r", encoding="utf-8") as handle:
                self.assertEqual(json.loads(handle.read())["tokens"], 310_000)

    def test_quiet_help_and_live_tty_silence(self) -> None:
        code, out, err = _invoke_watch_non_tty(["--compact", "--json", "--help"])
        self.assertEqual(code, 0, err)
        self.assertIn("--compact", out)
        self.assertIn("--quiet", out)

        snaps = [
            (_make_snapshot(cost_usd=0.50), True),
            (_make_snapshot(cost_usd=2.50), True),
            (_make_snapshot(cost_usd=0.60), True),
        ]
        poll_iter = iter(snaps)
        quit_answers = iter([False, False, True])
        stdout_buf = _NonTtyStringIO()
        with mock.patch.object(sys, "stdout", stdout_buf), \
                mock.patch.object(sys, "stdin", _NonTtyStringIO()), \
                mock.patch.object(watch_cli, "_poll_snapshot", side_effect=lambda *a, **k: next(poll_iter)), \
                mock.patch.object(watch_cli, "_load_readonly_budget_config", return_value=None), \
                mock.patch.object(watch_cli, "_wait_or_quit_posix", side_effect=lambda *a, **k: next(quit_answers)), \
                mock.patch.object(watch_cli, "_wait_or_quit_windows", side_effect=lambda *a, **k: next(quit_answers)):
            tty_code = watch_cli._run_live_tty(
                port=8765,
                interval=1.0,
                lang="en",
                demo=False,
                alert_usd=Decimal("2.00"),
                compact=True,
                quiet=True,
            )
        self.assertEqual(tty_code, 0)
        rendered = stdout_buf.getvalue()
        self.assertEqual(rendered.count(watch_cli._SCREEN_HOME_CLEAR), 1)
        self.assertIn("ALERT $2.50>=$2.00", rendered)


class WatchBurnRunwayTrendTests(unittest.TestCase):
    """Tests for budget runway estimation and burn velocity trend helpers."""

    def test_compute_budget_runway_priority_and_unconfigured(self) -> None:
        import copy

        snap = _make_snapshot(
            cost_usd=2.50,
            generated_at="2026-11-12T10:00:00+00:00",
        )
        snap_before = copy.deepcopy(snap)
        cfg = {"monthly_usd": 100.0, "daily_usd": 10.0}
        cfg_before = copy.deepcopy(cfg)

        # daily_budget takes precedence over alert_usd
        got = watch_cli.compute_budget_runway(
            snap, budget_cfg=cfg, alert_usd=Decimal("5.00")
        )
        self.assertIsNotNone(got)
        assert got is not None
        self.assertEqual(got["basis"], "daily_budget")
        self.assertEqual(got["limit_usd"], 10.0)
        self.assertEqual(got["cost_usd"], 2.5)
        self.assertEqual(got["remaining_usd"], 7.5)
        self.assertEqual(got["burn_rate_usd_per_hour"], 0.25)
        self.assertEqual(got["runway_hours"], 30.0)
        self.assertEqual(got["runway_seconds"], 108000)
        self.assertEqual(got["status"], "healthy")
        self.assertEqual(snap, snap_before)
        self.assertEqual(cfg, cfg_before)

        # Fallback to alert_usd when no daily_usd (monthly_usd alone is ignored)
        alert_only = watch_cli.compute_budget_runway(
            snap, budget_cfg={"monthly_usd": 100.0}, alert_usd=Decimal("4.00")
        )
        self.assertIsNotNone(alert_only)
        assert alert_only is not None
        self.assertEqual(alert_only["basis"], "alert_usd")
        self.assertEqual(alert_only["limit_usd"], 4.0)
        self.assertEqual(alert_only["remaining_usd"], 1.5)
        self.assertEqual(alert_only["runway_hours"], 6.0)
        self.assertEqual(alert_only["status"], "healthy")

        # Neither daily_usd nor alert_usd -> None (never fabricate)
        self.assertIsNone(watch_cli.compute_budget_runway(snap))
        self.assertIsNone(
            watch_cli.compute_budget_runway(snap, budget_cfg={"monthly_usd": 100.0})
        )
        self.assertIsNone(
            watch_cli.compute_budget_runway(snap, budget_cfg={"daily_usd": None})
        )

    def test_compute_budget_runway_statuses_and_guards(self) -> None:
        # Exhausted (equal and over)
        for cost in (5.0, 6.25):
            snap = _make_snapshot(cost_usd=cost, generated_at="2026-11-12T10:00:00+00:00")
            res = watch_cli.compute_budget_runway(snap, budget_cfg={"daily_usd": 5.0})
            self.assertIsNotNone(res)
            assert res is not None
            self.assertEqual(res["status"], "exhausted")
            self.assertEqual(res["remaining_usd"], 0.0)
            self.assertEqual(res["runway_hours"], 0.0)
            self.assertEqual(res["runway_seconds"], 0)

        # Idle (zero burn rate must not divide by zero or fake 0h)
        idle_snap = _make_snapshot(cost_usd=0.0, generated_at="2026-11-12T10:00:00+00:00")
        idle = watch_cli.compute_budget_runway(idle_snap, budget_cfg={"daily_usd": 5.0})
        self.assertIsNotNone(idle)
        assert idle is not None
        self.assertEqual(idle["status"], "idle")
        self.assertIsNone(idle["runway_hours"])
        self.assertIsNone(idle["runway_seconds"])
        self.assertEqual(idle["remaining_usd"], 5.0)

        # Critical (< 1.0h): cost=4.80 at 10h -> 0.48/h, rem=0.20 -> 0.4167h
        crit_snap = _make_snapshot(cost_usd=4.80, generated_at="2026-11-12T10:00:00+00:00")
        crit = watch_cli.compute_budget_runway(crit_snap, budget_cfg={"daily_usd": 5.0})
        assert crit is not None
        self.assertEqual(crit["status"], "critical")
        self.assertAlmostEqual(crit["runway_hours"], 0.4167, places=4)

        # Tight (1.0h <= runway < 3.0h): cost=4.50 at 10h -> 0.45/h, rem=0.50 -> 1.1111h
        tight_snap = _make_snapshot(cost_usd=4.50, generated_at="2026-11-12T10:00:00+00:00")
        tight = watch_cli.compute_budget_runway(tight_snap, budget_cfg={"daily_usd": 5.0})
        assert tight is not None
        self.assertEqual(tight["status"], "tight")
        self.assertAlmostEqual(tight["runway_hours"], 1.1111, places=4)

        # Healthy (>= 3.0h)
        healthy_snap = _make_snapshot(cost_usd=2.00, generated_at="2026-11-12T10:00:00+00:00")
        healthy = watch_cli.compute_budget_runway(healthy_snap, budget_cfg={"daily_usd": 5.0})
        assert healthy is not None
        self.assertEqual(healthy["status"], "healthy")
        self.assertEqual(healthy["runway_hours"], 15.0)

        # Negative zero normalized and strict JSON
        neg_zero_snap = _make_snapshot(cost_usd=-0.0, generated_at="2026-11-12T10:00:00+00:00")
        nz = watch_cli.compute_budget_runway(neg_zero_snap, budget_cfg={"daily_usd": 5.0})
        assert nz is not None
        self.assertNotIn("-0.0", json.dumps(nz, allow_nan=False))

        # Unavailable / malformed / bool / NaN / Inf / negative inputs
        for bad_snap in (
            None,
            {},
            {"has_snapshot": False, "cost_usd": 1.0},
            _make_snapshot(cost_usd=None),
            _make_snapshot(cost_usd=True),
            _make_snapshot(cost_usd=False),
            _make_snapshot(cost_usd=-1.0),
            _make_snapshot(cost_usd=float("nan")),
            _make_snapshot(cost_usd=float("inf")),
            _make_snapshot(cost_usd="2.0"),
        ):
            with self.subTest(bad_snap=bad_snap):
                self.assertIsNone(
                    watch_cli.compute_budget_runway(bad_snap, budget_cfg={"daily_usd": 5.0})
                )

        valid_snap = _make_snapshot(cost_usd=1.0, generated_at="2026-11-12T10:00:00+00:00")
        for bad_limit in (None, False, True, 0, -5.0, float("nan"), float("inf"), "5.0"):
            with self.subTest(bad_limit=bad_limit):
                self.assertIsNone(
                    watch_cli.compute_budget_runway(
                        valid_snap,
                        budget_cfg={"daily_usd": bad_limit},
                        alert_usd=bad_limit,
                    )
                )

    def test_format_budget_runway_bilingual_and_cp1252(self) -> None:
        cases = [
            ({"status": "exhausted"}, "over", "over", "已超额", "已超额"),
            ({"status": "idle"}, "idle", "idle", "空闲", "空闲"),
            ({"status": "critical", "runway_seconds": 30}, "<1m left", "<1m", "<1分余量", "<1分"),
            ({"status": "critical", "runway_seconds": 2700}, "~45m left", "~45m", "余量~45分", "~45分"),
            ({"status": "tight", "runway_seconds": 8100}, "~2h 15m left", "~2h15m", "余量~2小时15分", "~2时15分"),
            ({"status": "healthy", "runway_seconds": 10800}, "~3h left", "~3h", "余量~3小时", "~3时"),
            ({"status": "healthy", "runway_seconds": 360000}, ">99h left", ">99h", ">99小时", ">99小时"),
        ]
        for runway, en_full, en_cmp, zh_full, zh_cmp in cases:
            with self.subTest(runway=runway):
                got_en = watch_cli.format_budget_runway(runway, lang="en", compact=False)
                got_en_c = watch_cli.format_budget_runway(runway, lang="en", compact=True)
                got_zh = watch_cli.format_budget_runway(runway, lang="zh", compact=False)
                got_zh_c = watch_cli.format_budget_runway(runway, lang="zh", compact=True)
                self.assertEqual(got_en, en_full)
                self.assertEqual(got_en_c, en_cmp)
                self.assertEqual(got_zh, zh_full)
                self.assertEqual(got_zh_c, zh_cmp)
                got_en.encode("ascii")
                got_en.encode("cp1252")
                got_en_c.encode("ascii")
                got_en_c.encode("cp1252")

        for bad in (None, {}, {"status": "healthy"}, {"status": "healthy", "runway_seconds": float("nan")}):
            self.assertEqual(watch_cli.format_budget_runway(bad), "")

    def test_compute_burn_trend_poll_and_hourly_fallback(self) -> None:
        import copy

        prev = _make_snapshot(cost_usd=1.00, generated_at="2026-11-12T10:00:00+00:00")
        cur_up = _make_snapshot(cost_usd=1.20, generated_at="2026-11-12T10:00:00+00:00")
        cur_copy = copy.deepcopy(cur_up)
        prev_copy = copy.deepcopy(prev)

        up = watch_cli.compute_burn_trend(cur_up, prev)
        self.assertEqual(up, {"direction": "up", "delta_pct": 20.0, "source": "poll"})
        self.assertEqual(cur_up, cur_copy)
        self.assertEqual(prev, prev_copy)

        cur_down = _make_snapshot(cost_usd=0.75, generated_at="2026-11-12T10:00:00+00:00")
        self.assertEqual(
            watch_cli.compute_burn_trend(cur_down, prev),
            {"direction": "down", "delta_pct": -25.0, "source": "poll"},
        )

        # Deadzone (< 5.0% -> flat) and exact boundary (5.0% -> up / down)
        self.assertEqual(
            watch_cli.compute_burn_trend(
                _make_snapshot(cost_usd=1.04, generated_at="2026-11-12T10:00:00+00:00"), prev
            ),
            {"direction": "flat", "delta_pct": 4.0, "source": "poll"},
        )
        self.assertEqual(
            watch_cli.compute_burn_trend(
                _make_snapshot(cost_usd=0.951, generated_at="2026-11-12T10:00:00+00:00"), prev
            ),
            {"direction": "flat", "delta_pct": -4.9, "source": "poll"},
        )
        self.assertEqual(
            watch_cli.compute_burn_trend(
                _make_snapshot(cost_usd=1.05, generated_at="2026-11-12T10:00:00+00:00"), prev
            ),
            {"direction": "up", "delta_pct": 5.0, "source": "poll"},
        )
        self.assertEqual(
            watch_cli.compute_burn_trend(
                _make_snapshot(cost_usd=0.95, generated_at="2026-11-12T10:00:00+00:00"), prev
            ),
            {"direction": "down", "delta_pct": -5.0, "source": "poll"},
        )

        # Zero baseline -> positive (no ZeroDivisionError, delta_pct=None) and both zero
        zero_prev = _make_snapshot(cost_usd=0.0, generated_at="2026-11-12T10:00:00+00:00")
        self.assertEqual(
            watch_cli.compute_burn_trend(cur_up, zero_prev),
            {"direction": "up", "delta_pct": None, "source": "poll"},
        )
        self.assertEqual(
            watch_cli.compute_burn_trend(zero_prev, zero_prev),
            {"direction": "flat", "delta_pct": 0.0, "source": "poll"},
        )

        # Tiny negative rounding to -0.0 must normalize to 0.0
        big_prev = _make_snapshot(cost_usd=1000.0, generated_at="2026-11-12T10:00:00+00:00")
        tiny_down = _make_snapshot(cost_usd=999.9, generated_at="2026-11-12T10:00:00+00:00")
        flat_nz = watch_cli.compute_burn_trend(tiny_down, big_prev)
        self.assertEqual(flat_nz, {"direction": "flat", "delta_pct": 0.0, "source": "poll"})
        self.assertNotIn("-0.0", json.dumps(flat_nz, allow_nan=False))

        # Hourly fallback (including trailing zero future hours and dict buckets)
        self.assertEqual(
            watch_cli.compute_burn_trend(_make_snapshot(hourly_tokens=[100, 150, 0, 0])),
            {"direction": "up", "delta_pct": 50.0, "source": "hourly"},
        )
        self.assertEqual(
            watch_cli.compute_burn_trend(
                _make_snapshot(hourly_tokens=[{"tokens": 200}, {"tokens": 100}])
            ),
            {"direction": "down", "delta_pct": -50.0, "source": "hourly"},
        )
        self.assertEqual(
            watch_cli.compute_burn_trend(_make_snapshot(hourly_tokens=[0, 100])),
            {"direction": "up", "delta_pct": None, "source": "hourly"},
        )
        self.assertEqual(
            watch_cli.compute_burn_trend(_make_snapshot(hourly_tokens=[0, 0, 0])),
            {"direction": "flat", "delta_pct": 0.0, "source": "hourly"},
        )
        # Insufficient / malformed inputs -> None
        self.assertIsNone(watch_cli.compute_burn_trend(None))
        self.assertIsNone(watch_cli.compute_burn_trend(_make_snapshot(hourly_tokens=[100, 0, 0])))
        self.assertIsNone(watch_cli.compute_burn_trend(_make_snapshot(hourly_tokens=[True, float("nan")])))
        self.assertIsNone(watch_cli.compute_burn_trend(_make_snapshot()))

        # Malformed previous falls back cleanly to hourly
        self.assertEqual(
            watch_cli.compute_burn_trend(
                _make_snapshot(hourly_tokens=[100, 120]),
                _make_snapshot(cost_usd=float("nan")),
            ),
            {"direction": "up", "delta_pct": 20.0, "source": "hourly"},
        )

        # Glyphs (ASCII vs Unicode)
        self.assertEqual(watch_cli.format_burn_trend_glyph(up, unicode_ok=False), "^")
        self.assertEqual(watch_cli.format_burn_trend_glyph({"direction": "down"}, unicode_ok=False), "v")
        self.assertEqual(watch_cli.format_burn_trend_glyph({"direction": "flat"}, unicode_ok=False), "=")
        self.assertEqual(watch_cli.format_burn_trend_glyph(up, unicode_ok=True), "\u2191")
        self.assertEqual(watch_cli.format_burn_trend_glyph({"direction": "down"}, unicode_ok=True), "\u2193")
        self.assertEqual(watch_cli.format_burn_trend_glyph({"direction": "flat"}, unicode_ok=True), "\u2192")
        self.assertEqual(watch_cli.format_burn_trend_glyph(None), "")

    def test_runway_and_trend_hud_json_and_oneline_integration(self) -> None:
        # Tight daily budget (cost=4.50 at 10:00 -> 0.45/h, limit=5.00 -> ~1.1111h = ~1h 7m left)
        snap = _make_snapshot(
            cost_usd=4.50,
            tokens=450_000,
            generated_at="2026-11-12T10:00:00+00:00",
            hourly_tokens=[0] * 8 + [20_000, 30_000] + [0] * 14,
            cache_hit_rate=0.75,
        )
        cfg = {"daily_usd": 5.0}

        # build_payload / --json contract
        payload = watch_cli.build_payload(snap, budget_cfg=cfg)
        self.assertEqual(payload["budget_runway"]["status"], "tight")
        self.assertEqual(payload["budget_runway"]["basis"], "daily_budget")
        self.assertEqual(payload["burn_trend"], {"direction": "up", "delta_pct": 50.0, "source": "hourly"})
        dumped = json.dumps(payload, allow_nan=False)
        self.assertNotIn("-0.0", dumped)
        self.assertIsNone(_NAN_INF_RE.search(dumped))

        # CLI --json unavailable -> null runway & trend
        with _patch_fetch_line(mock.Mock(return_value=(None, "offline"))), \
                mock.patch.object(budget_cli, "load_budget", return_value=None):
            err_code, err_out, _ = _invoke_watch_non_tty(["--once", "--json"])
        self.assertEqual(err_code, 1)
        err_data = json.loads(err_out)
        self.assertIsNone(err_data["budget_runway"])
        self.assertIsNone(err_data["burn_trend"])

        # CLI --demo --json includes burn_trend and null budget_runway
        d_code, d_out, d_err = _invoke_watch_non_tty(["--demo", "--once", "--json"])
        self.assertEqual(d_code, 0, d_err)
        d_data = json.loads(d_out)
        self.assertIsNone(d_data["budget_runway"])
        self.assertIsInstance(d_data["burn_trend"], dict)
        self.assertEqual(d_data["burn_trend"]["source"], "hourly")
        self.assertNotIn("-0.0", d_out)

        # Standard render_frame EN (cp1252-safe) and ZH (Unicode arrow + ASCII fallback)
        frame_en = watch_cli.render_frame(snap, None, width=80, lang="en", budget_cfg=cfg)
        burn_en = next(l for l in frame_en.splitlines() if l.startswith("Burn"))
        burn_en.encode("cp1252")
        self.assertIn("^", burn_en)
        self.assertIn("~1h 7m left", burn_en)
        self.assertEqual(_find_control_chars(frame_en), [])

        frame_zh = watch_cli.render_frame(
            snap, None, width=80, lang="zh", budget_cfg=cfg, unicode_ok=True
        )
        burn_zh = next(l for l in frame_zh.splitlines() if l.startswith("燃烧率"))
        self.assertIn("\u2191", burn_zh)
        self.assertIn("余量~1小时7分", burn_zh)
        frame_zh_ascii = watch_cli.render_frame(
            snap, None, width=80, lang="zh", budget_cfg=cfg, unicode_ok=False
        )
        self.assertIn("^", frame_zh_ascii)

        # Compact HUD stays 3-4 lines, bounded width, EN strictly ASCII/cp1252
        for lang in ("en", "zh"):
            comp = watch_cli.render_frame(
                snap, None, width=56, lang=lang, budget_cfg=cfg, compact=True
            )
            lines = comp.splitlines()
            self.assertIn(len(lines), (3, 4), comp)
            for line in lines:
                self.assertLessEqual(watch_cli._display_width(line), 56, line)
            self.assertEqual(_find_control_chars(comp), [])
            if lang == "en":
                comp.encode("ascii")
                comp.encode("cp1252")
                self.assertIn("~1h7m", lines[1])
                self.assertIn("^", lines[1])
            else:
                self.assertIn("~1时7分", lines[1])
                self.assertIn("^", lines[1])

        # Oneline stays single line with trend glyph and actionable runway
        ol_en = watch_cli.render_oneline(snap, None, lang="en", budget_cfg=cfg)
        ol_zh = watch_cli.render_oneline(snap, None, lang="zh", budget_cfg=cfg)
        self.assertNotIn("\n", ol_en)
        self.assertNotIn("\n", ol_zh)
        ol_en.encode("ascii")
        ol_en.encode("cp1252")
        self.assertIn("tok/h ^", ol_en)
        self.assertIn("~1h7m", ol_en)
        self.assertIn("tok/时 ^", ol_zh)
        self.assertIn("~1时7分", ol_zh)

    def test_r162_runway_seconds_overflow_guard(self) -> None:
        # Huge daily limit / tiny burn rate (~1e306 hours) must not raise OverflowError.
        snap = _make_snapshot(cost_usd=1.0, generated_at="2026-11-12T10:00:00+00:00")
        res = watch_cli.compute_budget_runway(snap, budget_cfg={"daily_usd": 1e306})
        self.assertIsNotNone(res)
        assert res is not None
        self.assertEqual(res["status"], "healthy")
        self.assertIsNone(res["runway_hours"])
        self.assertIsNone(res["runway_seconds"])
        json.dumps(res, allow_nan=False)


class WatchSessionSummaryTests(unittest.TestCase):
    """Offline tests for summarize_watch_window and render_watch_summary_markdown."""

    def test_empty_and_malformed_windows_return_honest_no_data(self) -> None:
        self.assertEqual(
            watch_cli.WATCH_WINDOW_SUMMARY_SCHEMA,
            "tokens.watch_window_summary.v1",
        )
        cases: List[Any] = [
            None,
            [],
            (),
            "not-a-list",
            {"tokens": 100},
            42,
            [None, {}, "bad", 123, {"has_snapshot": False, "tokens": 500}],
            [
                {"tokens": True, "cost_usd": False},
                {"tokens": -10, "cost_usd": -1.0},
                {"tokens": float("nan"), "cost_usd": float("inf")},
                {"tokens": 10**400, "cost_usd": 10**5000},
            ],
        ]
        for raw in cases:
            with self.subTest(raw=raw):
                summary = watch_cli.summarize_watch_window(raw)
                self.assertEqual(summary["schema"], watch_cli.WATCH_WINDOW_SUMMARY_SCHEMA)
                self.assertEqual(summary["status"], "no_data")
                self.assertEqual(summary["samples_count"], 0)
                self.assertEqual(summary["duration_seconds"], 0.0)
                self.assertEqual(summary["delta_tokens"], 0)
                self.assertIsNone(summary["delta_cost_usd"])
                self.assertIsNone(summary["peak_burn_tokens_per_hr"])
                self.assertIsNone(summary["avg_burn_tokens_per_hr"])
                self.assertIsNone(summary["peak_burn_usd_per_hr"])
                self.assertEqual(summary["spike_count"], 0)
                self.assertEqual(summary["series_tokens"], [])
                self.assertFalse(summary["has_unpriced"])
                self.assertIsNone(summary["final_runway"])
                self.assertIsNone(summary["final_trend"])
                dumped = json.dumps(summary, allow_nan=False)
                self.assertNotIn("-0.0", dumped)

    def test_real_and_simplified_snapshots_sorted_with_exact_decimal_cost(self) -> None:
        import copy

        # Out-of-order real /api/line snapshots with floating-point sensitive cost values.
        snaps = [
            _make_snapshot(
                day="2026-12-29",
                timezone="UTC",
                generated_at="2026-12-29T02:00:00+00:00",
                tokens=40_000,
                cost_usd=0.3,
                unpriced_share=0.0,
            ),
            _make_snapshot(
                day="2026-12-29",
                timezone="UTC",
                generated_at="2026-12-29T00:00:00+00:00",
                tokens=10_000,
                cost_usd=0.1,
                unpriced_share=0.0,
            ),
            _make_snapshot(
                day="2026-12-29",
                timezone="UTC",
                generated_at="2026-12-29T01:00:00+00:00",
                tokens=20_000,
                cost_usd=0.2,
                unpriced_share=0.0,
            ),
            {"has_snapshot": False, "error": "transient"},
            None,
        ]
        snaps_copy = copy.deepcopy(snaps)
        summary = watch_cli.summarize_watch_window(snaps, budget_usd=1.0)
        self.assertEqual(snaps, snaps_copy)

        self.assertEqual(summary["status"], "ok")
        self.assertEqual(summary["samples_count"], 3)
        self.assertEqual(summary["duration_seconds"], 7200.0)
        self.assertEqual(summary["start_tokens"], 10_000)
        self.assertEqual(summary["end_tokens"], 40_000)
        self.assertEqual(summary["delta_tokens"], 30_000)
        self.assertEqual(summary["start_cost_usd"], 0.1)
        self.assertEqual(summary["end_cost_usd"], 0.3)
        self.assertEqual(summary["delta_cost_usd"], 0.2)
        self.assertEqual(summary["avg_burn_tokens_per_hr"], 15_000.0)
        self.assertEqual(summary["peak_burn_tokens_per_hr"], 20_000.0)
        self.assertEqual(summary["peak_burn_usd_per_hr"], 0.1)
        self.assertEqual(summary["spike_count"], 0)
        self.assertEqual(summary["series_tokens"], [10_000, 20_000, 40_000])
        self.assertFalse(summary["has_unpriced"])
        self.assertIsInstance(summary["final_runway"], dict)
        self.assertEqual(summary["final_runway"]["basis"], "daily_budget")
        self.assertIsInstance(summary["final_trend"], dict)
        self.assertEqual(summary["final_trend"]["source"], "poll")
        dumped = json.dumps(summary, allow_nan=False)
        self.assertNotIn("-0.0", dumped)

        # Simplified nested today / totals + sources fallback snapshots.
        nested = [
            {
                "captured_at": 1_700_000_000,
                "today": {"tokens": 500, "cost_usd": 0.05},
            },
            {
                "ts": 1_700_003_600,
                "totals": {"tokens": 1_500, "cost_usd": 0.15, "unpriced_tokens": 20},
            },
            {
                "timestamp": "2023-11-15T00:13:20Z",
                "sources": {
                    "claude": {"tokens": 1_200, "cost_usd": 0.12},
                    "codex": {"tokens": 1_300, "cost_usd": 0.13},
                },
            },
        ]
        nested_sum = watch_cli.summarize_watch_window(nested, budget_usd=2.0)
        self.assertEqual(nested_sum["status"], "ok")
        self.assertEqual(nested_sum["samples_count"], 3)
        self.assertEqual(nested_sum["delta_tokens"], 2_000)
        self.assertEqual(nested_sum["delta_cost_usd"], 0.2)
        self.assertTrue(nested_sum["has_unpriced"])
        self.assertIsInstance(nested_sum["final_runway"], dict)
        json.dumps(nested_sum, allow_nan=False)

    def test_midnight_reset_non_monotonic_and_unpriced_missing_cost(self) -> None:
        # Counter resets across midnight: 10k -> 15k (+5k) -> 2k (reset) -> 6k (+4k) = +9k.
        snaps = [
            {"ts": 1000, "tokens": 10_000, "cost_usd": 1.0},
            {"ts": 2000, "tokens": 15_000, "cost_usd": 1.5},
            {"ts": 3000, "tokens": 2_000, "cost_usd": 0.2},
            {"ts": 4000, "tokens": 6_000, "cost_usd": 0.6},
        ]
        s = watch_cli.summarize_watch_window(snaps)
        self.assertEqual(s["delta_tokens"], 9_000)
        self.assertEqual(s["delta_cost_usd"], 0.9)
        self.assertFalse(s["has_unpriced"])

        # Missing pricing sets has_unpriced=True and delta_cost_usd=None.
        unpriced = [
            {"ts": 100, "tokens": 1_000},
            {"ts": 400, "tokens": 2_000},
        ]
        su = watch_cli.summarize_watch_window(unpriced)
        self.assertTrue(su["has_unpriced"])
        self.assertIsNone(su["delta_cost_usd"])
        self.assertIsNone(su["peak_burn_usd_per_hr"])

        # Huge unpriced_tokens int does not overflow.
        huge_unpriced = [{"ts": 100, "tokens": 1_000, "cost_usd": 0.1, "unpriced_tokens": 10**400}]
        sh = watch_cli.summarize_watch_window(huge_unpriced)
        self.assertTrue(sh["has_unpriced"])
        self.assertEqual(sh["duration_seconds"], 0.0)
        self.assertIsNone(sh["avg_burn_tokens_per_hr"])
        self.assertIsNone(sh["peak_burn_tokens_per_hr"])

    def test_spike_detection_tiny_dt_capping_series_limit_and_bad_budget(self) -> None:
        # Exactly 2.5x median of 3 positive steps -> NOT a spike (strictly > 2.5x).
        exact = [
            {"ts": 0, "tokens": 0},
            {"ts": 3600, "tokens": 100},
            {"ts": 7200, "tokens": 200},
            {"ts": 10800, "tokens": 450},
        ]
        self.assertEqual(watch_cli.summarize_watch_window(exact)["spike_count"], 0)

        # Strictly > 2.5x median -> spike counted (two spikes over median 100).
        spiky = [
            {"ts": 0, "tokens": 0},
            {"ts": 3600, "tokens": 100},
            {"ts": 7200, "tokens": 200},
            {"ts": 10800, "tokens": 300},
            {"ts": 14400, "tokens": 600},
            {"ts": 18000, "tokens": 1100},
        ]
        sp = watch_cli.summarize_watch_window(spiky)
        self.assertEqual(sp["spike_count"], 2)
        self.assertEqual(sp["peak_burn_tokens_per_hr"], 500.0)

        # Fewer than 3 positive steps -> 0 spikes.
        few = [
            {"ts": 0, "tokens": 0},
            {"ts": 3600, "tokens": 100},
            {"ts": 7200, "tokens": 1000},
        ]
        self.assertEqual(watch_cli.summarize_watch_window(few)["spike_count"], 0)

        # Tiny positive dt_sec caps rate instead of emitting Inf/NaN.
        tiny_dt = [
            {"ts": 1.0, "tokens": 0, "cost_usd": 0.0},
            {"ts": 1.0 + 1e-12, "tokens": 1_000_000, "cost_usd": 100.0},
        ]
        st = watch_cli.summarize_watch_window(tiny_dt)
        self.assertLessEqual(st["peak_burn_tokens_per_hr"], 1e15)
        self.assertLessEqual(st["peak_burn_usd_per_hr"], 1e12)
        json.dumps(st, allow_nan=False)

        # Series capped at 24 points.
        long_snaps = [{"ts": i * 60, "tokens": i * 1000} for i in range(60)]
        sl = watch_cli.summarize_watch_window(long_snaps)
        self.assertEqual(len(sl["series_tokens"]), 24)
        self.assertEqual(max(sl["series_tokens"]), 59_000)

        # Invalid budget_usd values yield final_runway=None.
        valid_snap = _make_snapshot(cost_usd=1.0, generated_at="2026-12-29T10:00:00+00:00")
        for bad_budget in (None, True, False, 0, -5.0, float("nan"), float("inf"), "10", 10**400):
            with self.subTest(bad_budget=bad_budget):
                res = watch_cli.summarize_watch_window([valid_snap], budget_usd=bad_budget)
                self.assertIsNone(res["final_runway"])

    def test_render_watch_summary_markdown_bilingual_and_immutability(self) -> None:
        import copy

        empty = watch_cli.summarize_watch_window([])
        empty_en = watch_cli.render_watch_summary_markdown(empty, lang="en")
        empty_zh = watch_cli.render_watch_summary_markdown(empty, lang="zh")
        empty_en.encode("ascii")
        empty_en.encode("cp1252")
        self.assertNotIn("| Metric |", empty_en)
        self.assertNotIn("| 指标 |", empty_zh)
        self.assertIn("No valid", empty_en)
        self.assertIn("暂无有效", empty_zh)

        snaps = [
            _make_snapshot(
                day="2026-12-29",
                generated_at="2026-12-29T01:00:00+00:00",
                tokens=10_000,
                cost_usd=0.5,
                unpriced_share=0.0,
            ),
            _make_snapshot(
                day="2026-12-29",
                generated_at="2026-12-29T02:30:00+00:00",
                tokens=40_000,
                cost_usd=1.5,
                unpriced_share=0.1,
            ),
        ]
        summary = watch_cli.summarize_watch_window(snaps, budget_usd=5.0)
        summary_copy = copy.deepcopy(summary)

        md_en = watch_cli.render_watch_summary_markdown(summary, lang="en")
        md_zh = watch_cli.render_watch_summary_markdown(summary, lang="zh")
        self.assertEqual(summary, summary_copy)

        md_en.encode("ascii")
        md_en.encode("cp1252")
        for forbidden in ("\u2013", "\u2014", "\u2192"):
            self.assertNotIn(forbidden, md_en)
        self.assertIn("Sparkline: `", md_en)
        spark_en = md_en.split("Sparkline: `", 1)[1].split("`", 1)[0]
        self.assertTrue(spark_en)
        self.assertTrue(set(spark_en).issubset(set("._-=+*#")))
        self.assertIn("excludes unpriced", md_en)

        self.assertIn("走势缩略图：`", md_zh)
        spark_zh = md_zh.split("走势缩略图：`", 1)[1].split("`", 1)[0]
        self.assertTrue(spark_zh)
        self.assertTrue(set(spark_zh).issubset(set(watch_cli.SPARKLINE_UNICODE)))
        self.assertIn("未定价", md_zh)

        # Missing fields use "-" in EN and "—" in ZH.
        sparse = {
            "status": "ok",
            "samples_count": 1,
            "duration_seconds": 0.0,
            "delta_tokens": None,
            "delta_cost_usd": None,
            "avg_burn_tokens_per_hr": None,
            "peak_burn_tokens_per_hr": None,
            "peak_burn_usd_per_hr": None,
            "spike_count": 0,
            "series_tokens": [],
            "has_unpriced": False,
            "final_runway": None,
            "final_trend": None,
        }
        s_en = watch_cli.render_watch_summary_markdown(sparse, lang="en")
        s_zh = watch_cli.render_watch_summary_markdown(sparse, lang="zh")
        s_en.encode("ascii")
        self.assertIn("| Token delta | - |", s_en)
        self.assertIn("| Token 增量 | \u2014 |", s_zh)

    def test_red_team_sanitizer_paths_ansi_bidi_malformed_and_redos(self) -> None:
        import time

        # Terminated & unterminated 7/8-bit ANSI, charset EOF, bidi/Cf, line breaks, markdown escapes.
        dirty = (
            "ok \x1b[31mRED\x1b[0m \x1b]0;t\x07 \x1bP1$r\x1b\\ "
            "\x1b(B \x9d0;o\x9c \x90d\x9c \x98s\x9c \x9ep\x9c \x9fa\x9c "
            "\u202eX\u202c\u200b\ufeff a\nb\rc\u2028d\u2029e "
            "pipe|col `tick` \\sl \x1b[31"
        )
        cleaned = watch_cli._sanitize_summary_markdown_text(dirty)
        self.assertNotIn("\x1b", cleaned)
        self.assertNotIn("\x9b", cleaned)
        self.assertNotIn("\u202e", cleaned)
        self.assertNotIn("\u200b", cleaned)
        self.assertNotIn("\ufeff", cleaned)
        self.assertNotIn("\n", cleaned)
        self.assertNotIn("\u2028", cleaned)
        self.assertNotIn("\u2029", cleaned)
        self.assertIn("\\|", cleaned)
        self.assertIn("\\`", cleaned)
        self.assertIn("\\\\", cleaned)

        for eof_seq in ("\x1b[", "\x9b31", "\x1b(", "\x9d0;eof", "\x9feoi"):
            self.assertEqual(watch_cli._sanitize_summary_markdown_text("x" + eof_seq), "x")

        # Path redaction covering WIN/POSIX/file:///UNC/~user/ and no-trailing-slash multi-word paths.
        path_cases = [
            (r"hit C:\Program Files (x86) done", ("Program", "x86"), ("done",)),
            (r"at C:\Program Files (x86)\My.App v2\sub dir\my file.json openai/gpt-5", ("Program", "My.App", "my file.json"), ("openai/gpt-5",)),
            ("/Users/alice smith/My.App v2/Node.js Projects", ("alice", "My.App", "Node.js", "Projects"), ()),
            ("/Users/alice/foo bar baz.txt", ("alice", "foo bar baz.txt"), ()),
            ("/home/bob/Node.js Projects zhipu/glm-5.4", ("bob", "Node.js", "Projects"), ("zhipu/glm-5.4",)),
            ("file:///Users/alice/secret dir/foo bar baz.txt", ("alice", "secret dir", "foo bar baz.txt"), ()),
            (r"\\server\share\Program Files (x86)\data.db", ("server", "share", "Program", "data.db"), ()),
            ("~alice/Node.js Projects/app", ("alice", "Node.js", "Projects"), ()),
            ("(see /Users/bob/private.log)", ("bob", "private.log"), ("(see [redacted])",)),
            ("keep https://example.com/a/b openai/gpt-5 zhipu/glm-5.4 2026/12/29 and/or", (), ("https://example.com/a/b", "openai/gpt-5", "zhipu/glm-5.4", "2026/12/29", "and/or")),
        ]
        for raw, leaked_tokens, kept_tokens in path_cases:
            with self.subTest(raw=raw):
                out = watch_cli._sanitize_summary_markdown_text(raw)
                for bad in leaked_tokens:
                    self.assertNotIn(bad, out, out)
                for good in kept_tokens:
                    self.assertIn(good, out, out)

        # Malformed summary rendering degrades safely without crashing or emitting NaN/Inf/-0.0.
        malformed_summary = {
            "status": "ok",
            "samples_count": 2,
            "duration_seconds": 10**5000,
            "delta_tokens": 10**400,
            "delta_cost_usd": float("nan"),
            "avg_burn_tokens_per_hr": float("inf"),
            "peak_burn_tokens_per_hr": -0.0,
            "peak_burn_usd_per_hr": True,
            "spike_count": "bad",
            "series_tokens": [10**5000, float("nan"), float("inf"), True, -5, 10, 50],
            "has_unpriced": True,
            "final_runway": {"status": "healthy", "runway_seconds": 10**5000},
            "final_trend": {"direction": "up\x1b[31m|col|/Users/alice/a.txt", "delta_pct": float("nan")},
        }
        md_en = watch_cli.render_watch_summary_markdown(malformed_summary, lang="en")
        md_en.encode("ascii")
        self.assertIsNone(_NAN_INF_RE.search(md_en))
        self.assertNotIn("\x1b", md_en)
        self.assertNotIn("alice", md_en)
        self.assertNotIn("-0.0", md_en)
        for line in md_en.splitlines():
            if line.startswith("|"):
                unescaped_pipes = len(re.findall(r"(?<!\\)\|", line))
                self.assertEqual(unescaped_pipes, 3, line)

        # 50KB ReDoS budget (< 0.5s each).
        redos_inputs = [
            "\x1b[" + "3;" * 25000,
            "\x1b]" + "a" * 50000,
            "\x1bP" + "a" * 50000,
            "/" + "a/" * 25000,
            "/Users/" + "a " * 25000,
            "C:\\" + "a " * 25000,
            "file:///" + "a/" * 25000,
            "(" * 25000 + "/Users/alice/a.txt",
        ]
        for payload in redos_inputs:
            t0 = time.monotonic()
            watch_cli._sanitize_summary_markdown_text(payload)
            elapsed = time.monotonic() - t0
            self.assertLess(elapsed, 0.5, f"ReDoS budget exceeded: {elapsed:.4f}s")

    def test_watch_cli_cold_import_and_release_path_hygiene(self) -> None:
        import pathlib
        import subprocess

        # Clean subprocess cold import must not pull heavy stdlib modules.
        code = (
            "import sys; "
            "import tokens_cli.watch_cli; "
            "bad = [m for m in ('subprocess', 'shutil', 'tempfile', 'calendar', 'sqlite3', 'hashlib') if m in sys.modules]; "
            "assert not bad, f'Heavy top-level imports leaked: {bad}'"
        )
        env = dict(os.environ)
        src_dir = str(pathlib.Path(__file__).resolve().parents[1] / "src")
        env["PYTHONPATH"] = src_dir + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
        proc = subprocess.run(
            [sys.executable, "-c", code],
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)

        # Release hygiene: watch_cli.py must not contain sample user-home path literals.
        watch_path = pathlib.Path(watch_cli.__file__).resolve()
        source_text = watch_path.read_text(encoding="utf-8")
        sample_home_re = re.compile(r"(?:/Users/[A-Za-z0-9._-]+|/home/[A-Za-z0-9._-]+|[A-Za-z]:\\Users\\[A-Za-z0-9._-]+)")
        hits = sample_home_re.findall(source_text)
        self.assertEqual(hits, [], f"Forbidden sample user-home path literals in watch_cli.py: {hits}")

    def test_r169_nested_has_snapshot_connector_paths_url_boundary_and_zh_cn(self) -> None:
        # P2-1: has_snapshot=True with nested today/totals still populates runway & trend
        snaps = [
            {
                "has_snapshot": True,
                "generated_at": "2026-12-29T10:00:00Z",
                "timezone": "UTC",
                "day": "2026-12-29",
                "today": {"tokens": 1000, "cost_usd": 0.1},
            },
            {
                "has_snapshot": True,
                "generated_at": "2026-12-29T10:30:00Z",
                "timezone": "UTC",
                "day": "2026-12-29",
                "today": {"tokens": 3000, "cost_usd": 0.3},
            },
        ]
        summary = watch_cli.summarize_watch_window(snaps, budget_usd=10.0)
        self.assertIsNotNone(summary["final_runway"])
        self.assertIsNotNone(summary["final_trend"])
        self.assertIn("监控会话摘要", watch_cli.render_watch_summary_markdown(summary, lang="zh-CN"))

        # P1-1 + P2-2 + P2-3: connector filenames, lowercase Node.js projects, URL boundary
        for raw in (
            "/Users/alice/notes with spaces.md",
            r"C:\Users\alice\notes with spaces.md",
            "/Users/alice/docs/my notes with spaces.md",
            r"\\server\share\notes with spaces.md",
            "~/notes with spaces.md",
            "file:///Users/alice/notes with spaces.md",
            r"C:\Users\alice\Node.js projects",
        ):
            with self.subTest(raw=raw):
                self.assertEqual("[redacted]", watch_cli._sanitize_summary_markdown_text(raw))
        self.assertEqual(
            "[redacted] https://example.com/ok report.txt",
            watch_cli._sanitize_summary_markdown_text("/Users/alice/docs https://example.com/ok report.txt"),
        )
        self.assertIn(
            "notes.md",
            watch_cli._sanitize_summary_markdown_text("see /Users/alice/a.txt and notes.md"),
        )


class WatchSummaryCliTests(unittest.TestCase):
    """CLI surfacing tests for ``tokens watch --summary [--markdown|--json]`` (Wave 54)."""

    def _invoke_strict_cp1252(self, argv: List[str]) -> Tuple[int, str, str]:
        stdin_buf = _NonTtyStringIO("")
        out_raw = io.BytesIO()
        err_raw = io.BytesIO()
        stdout_buf = io.TextIOWrapper(out_raw, encoding="cp1252", errors="strict")
        stderr_buf = io.TextIOWrapper(err_raw, encoding="cp1252", errors="strict")
        with mock.patch.object(sys, "stdin", stdin_buf), \
                contextlib.redirect_stdout(stdout_buf), \
                contextlib.redirect_stderr(stderr_buf):
            rc = watch_cli.run_cli(["watch", *argv])
        stdout_buf.flush()
        stderr_buf.flush()
        return (
            rc,
            out_raw.getvalue().decode("cp1252"),
            err_raw.getvalue().decode("cp1252"),
        )

    def test_once_json_contract_preserved_without_summary(self) -> None:
        rc, out, err = _invoke_watch_non_tty(["--demo", "--once", "--json"])
        self.assertEqual(rc, 0, err)
        data = json.loads(out)
        self.assertNotEqual(data.get("schema"), watch_cli.WATCH_WINDOW_SUMMARY_SCHEMA)
        self.assertTrue(data["has_snapshot"])
        self.assertIn("tokens", data)
        self.assertIn("cost_usd", data)

    def test_summary_once_plain_md_json_en_and_zh(self) -> None:
        # --once --summary --json emits pure summary JSON
        rc_j, out_j, err_j = _invoke_watch_non_tty(["--demo", "--once", "--summary", "--json"])
        self.assertEqual(rc_j, 0, err_j)
        self.assertEqual(len(out_j.strip().splitlines()), 1)
        data_j = json.loads(out_j)
        self.assertEqual(data_j["schema"], watch_cli.WATCH_WINDOW_SUMMARY_SCHEMA)
        self.assertEqual(data_j["status"], "ok")
        self.assertEqual(data_j["samples_count"], 1)

        # --once --summary --markdown emits pure Markdown (no frame lines)
        rc_m, out_m, err_m = _invoke_watch_non_tty(["--demo", "--once", "--summary", "--markdown", "--lang", "en"])
        self.assertEqual(rc_m, 0, err_m)
        self.assertTrue(out_m.startswith("## Watch Session Summary\n"))
        self.assertNotIn("[DEMO - SYNTHETIC DATA]", out_m)
        self.assertNotIn("\x1b", out_m)
        out_m.encode("ascii")

        rc_mz, out_mz, err_mz = _invoke_watch_non_tty(["--demo", "--once", "--summary", "--markdown", "--lang", "zh"])
        self.assertEqual(rc_mz, 0, err_mz)
        self.assertTrue(out_mz.startswith("## 监控会话摘要\n"))
        self.assertNotIn("[演示 - 合成数据]", out_mz)

        # --once --summary plain appends summary block below frame
        rc_p, out_p, err_p = _invoke_watch_non_tty(["--demo", "--once", "--summary", "--lang", "en"])
        self.assertEqual(rc_p, 0, err_p)
        self.assertIn("[DEMO - SYNTHETIC DATA]", out_p)
        self.assertIn("Watch Session Summary", out_p)
        self.assertIn("1 sample", out_p)
        summary_part = out_p[out_p.index("Watch Session Summary"):]
        summary_part.encode("ascii")

        rc_pz, out_pz, err_pz = _invoke_watch_non_tty(["--demo", "--once", "--summary", "--lang", "zh"])
        self.assertEqual(rc_pz, 0, err_pz)
        self.assertIn("[演示 - 合成数据]", out_pz)
        self.assertIn("监控会话摘要", out_pz)
        self.assertIn("1 次采样", out_pz)

    def test_summary_max_ticks_multi_sample(self) -> None:
        with mock.patch.object(watch_cli.time, "sleep"):
            rc_j, out_j, err_j = _invoke_watch_non_tty(
                ["--demo", "--max-ticks", "2", "--interval", "1", "--summary", "--json"]
            )
            self.assertEqual(rc_j, 0, err_j)
            data = json.loads(out_j)
            self.assertEqual(data["schema"], watch_cli.WATCH_WINDOW_SUMMARY_SCHEMA)
            self.assertEqual(data["samples_count"], 2)
            self.assertGreater(data["delta_tokens"], 0)

            rc_m, out_m, err_m = _invoke_watch_non_tty(
                ["--demo", "--max-ticks", "2", "--interval", "1", "--summary", "--markdown", "--lang", "en"]
            )
            self.assertEqual(rc_m, 0, err_m)
            self.assertTrue(out_m.startswith("## Watch Session Summary\n"))
            self.assertIn("2 samples", out_m)
            self.assertNotIn("[DEMO", out_m)

            rc_p, out_p, err_p = _invoke_watch_non_tty(
                ["--demo", "--max-ticks", "2", "--interval", "1", "--summary", "--lang", "en"]
            )
            self.assertEqual(rc_p, 0, err_p)
            self.assertIn("Watch Session Summary", out_p)
            self.assertIn("2 samples", out_p)

    def test_summary_keyboard_interrupt_emits_summary(self) -> None:
        with mock.patch.object(watch_cli.time, "sleep", side_effect=KeyboardInterrupt):
            rc_j, out_j, err_j = _invoke_watch_non_tty(
                ["--demo", "--max-ticks", "5", "--interval", "1", "--summary", "--json"]
            )
            self.assertEqual(rc_j, 0, err_j)
            parsed = json.loads(out_j)
            self.assertEqual(parsed["schema"], watch_cli.WATCH_WINDOW_SUMMARY_SCHEMA)
            self.assertEqual(parsed["samples_count"], 1)

            rc_m, out_m, err_m = _invoke_watch_non_tty(
                ["--demo", "--max-ticks", "5", "--interval", "1", "--summary", "--markdown", "--lang", "en"]
            )
            self.assertEqual(rc_m, 0, err_m)
            self.assertTrue(out_m.startswith("## Watch Session Summary\n"))

            rc_p, out_p, err_p = _invoke_watch_non_tty(
                ["--demo", "--max-ticks", "5", "--interval", "1", "--summary", "--lang", "zh"]
            )
            self.assertEqual(rc_p, 0, err_p)
            self.assertIn("监控会话摘要", out_p)

    def test_summary_flag_validation_errors_exit_2(self) -> None:
        cases = [
            (["--markdown", "--lang", "en"], "error: --markdown requires --summary"),
            (["--markdown", "--lang", "zh"], "错误：--markdown 必须与 --summary 同时使用"),
            (["--summary", "--markdown", "--json", "--lang", "en"], "error: --markdown cannot be combined with --json"),
            (["--summary", "--markdown", "--json", "--lang", "zh"], "错误：--markdown 不能与 --json 同时使用"),
        ]
        for argv, needle in cases:
            with self.subTest(argv=argv):
                rc, out, err = _invoke_watch_non_tty(argv)
                self.assertEqual(rc, 2)
                self.assertEqual(out, "")
                self.assertIn(needle, err)
                self.assertEqual(len(err.splitlines()), 1)

    def test_summary_plain_sanitizes_control_and_host_paths(self) -> None:
        raw = "\x1b[31m\x9b1m\u202e/Users/alice/private/repo notes.md"
        cleaned = watch_cli._sanitize_summary_plain_text(raw)
        self.assertEqual(cleaned, "[redacted]")
        self.assertNotIn("alice", cleaned)
        self.assertNotIn("\x1b", cleaned)
        self.assertNotIn("\x9b", cleaned)
        self.assertNotIn("\u202e", cleaned)

        # Plain output does not backslash-escape pipes or backticks
        self.assertEqual(watch_cli._sanitize_summary_plain_text("a|b`c"), "a|b`c")

    def test_summary_live_tty_prints_after_alt_screen_exit(self) -> None:
        class _FakeTty(io.StringIO):
            def isatty(self) -> bool:
                return True

        out = _FakeTty()
        stdin = _FakeTty()
        with mock.patch.object(sys, "stdout", out), \
                mock.patch.object(sys, "stdin", stdin), \
                mock.patch.object(watch_cli.os, "name", "nt"), \
                mock.patch.object(watch_cli, "_wait_or_quit_windows", return_value=True):
            rc = watch_cli.run_cli(["watch", "--demo", "--summary", "--lang", "en"])
        self.assertEqual(rc, 0)
        text = out.getvalue()
        exit_idx = text.find(watch_cli._ALT_SCREEN_EXIT)
        summary_idx = text.find("Watch Session Summary")
        self.assertNotEqual(exit_idx, -1)
        self.assertGreater(summary_idx, exit_idx)

    def test_summary_strict_cp1252_en_and_zh(self) -> None:
        for lang in ("en", "zh"):
            for extra in ([], ["--markdown"], ["--json"]):
                with self.subTest(lang=lang, extra=extra):
                    rc, out, err = self._invoke_strict_cp1252(
                        ["--demo", "--once", "--summary", "--lang", lang, *extra]
                    )
                    self.assertEqual(rc, 0, err)
                    self.assertEqual(err, "")
                    self.assertTrue(out.strip())
                    if extra == ["--json"]:
                        parsed = json.loads(out)
                        self.assertEqual(parsed["schema"], watch_cli.WATCH_WINDOW_SUMMARY_SCHEMA)
                    if lang == "en":
                        if extra == ["--markdown"] or extra == ["--json"]:
                            out.encode("ascii")
                        else:
                            out.encode("cp1252")
                            out[out.index("Watch Session Summary"):].encode("ascii")

    def test_sanitize_summary_core_12500_urls_linear_time(self) -> None:
        import time

        urls = [f"http://a/{i}" for i in range(12500)]
        payload = " ".join(urls)
        t0 = time.perf_counter()
        result = watch_cli._sanitize_summary_core(payload)
        elapsed = time.perf_counter() - t0
        self.assertLess(elapsed, 0.5, f"watch_cli._sanitize_summary_core took {elapsed:.3f}s")
        self.assertEqual(result, payload)
        self.assertNotIn("\x00", result)

    def test_sanitize_summary_core_url_userinfo_and_order_preserved(self) -> None:
        raw = "https://bob:s3cr3t@example.org/0 https://example.org/1 /synthetic/local/path.json https://example.org/2"
        cleaned = watch_cli._sanitize_summary_core(raw)
        self.assertIn("https://[redacted]@example.org/0", cleaned)
        self.assertNotIn("s3cr3t", cleaned)
        self.assertIn("https://example.org/1", cleaned)
        self.assertIn("https://example.org/2", cleaned)
        self.assertNotIn("path.json", cleaned)
        self.assertNotIn("\x00", cleaned)

    def test_source_without_demo_fails_loudly_en_and_zh(self) -> None:
        for lang, expected in (
            ("en", "--source requires --demo"),
            ("zh", "--source"),
        ):
            with self.subTest(lang=lang):
                out, err = io.StringIO(), io.StringIO()
                with (
                    mock.patch.object(
                        watch_cli,
                        "fetch_line",
                        side_effect=AssertionError("must not fetch live line when --source lacks --demo"),
                    ),
                    contextlib.redirect_stdout(out),
                    contextlib.redirect_stderr(err),
                ):
                    rc = watch_cli.run_cli(["watch", "--source", "ccr", "--once", "--json", "--lang", lang])
                self.assertEqual(rc, 2)
                self.assertEqual(out.getvalue(), "")
                err_lines = err.getvalue().splitlines()
                self.assertEqual(len(err_lines), 1)
                self.assertIn(expected, err_lines[0])
                if lang == "en":
                    err.getvalue().encode("cp1252")


if __name__ == "__main__":
    unittest.main()
