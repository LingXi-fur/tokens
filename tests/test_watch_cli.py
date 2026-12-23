"""Offline and terminal tests for tokens_cli.watch_cli."""

from __future__ import annotations

import contextlib
import io
import re
import sys
import unittest
from typing import Any, Callable, Dict, List, Optional, Tuple
from unittest import mock

from tests import _hermetic  # noqa: F401
from tokens_cli import watch_cli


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


@contextlib.contextmanager
def _patch_fetch_line(mock_fn: Callable[..., Any]):
    """Mock fetch_line on both tokens_cli.line and tokens_cli.watch_cli."""
    with contextlib.ExitStack() as stack:
        patched = False
        try:
            from tokens_cli import line as line_mod
        except Exception:
            line_mod = None
        if line_mod is not None and hasattr(line_mod, "fetch_line"):
            stack.enter_context(
                mock.patch.object(line_mod, "fetch_line", side_effect=mock_fn)
            )
            patched = True
        if hasattr(watch_cli, "fetch_line"):
            stack.enter_context(
                mock.patch.object(watch_cli, "fetch_line", side_effect=mock_fn)
            )
            patched = True
        if not patched:
            raise AssertionError("Could not locate fetch_line to mock")
        yield


def _resolve_cli_runner() -> Callable[[List[str]], Any]:
    """Locate the public CLI entry point supporting the watch subcommand."""
    try:
        import tokens_cli as pkg
    except Exception:
        pkg = None
    if pkg is not None and callable(getattr(pkg, "run_cli", None)):
        return lambda argv: pkg.run_cli(["watch", *argv])

    try:
        from tokens_cli import cli as cli_mod
    except Exception:
        cli_mod = None
    if cli_mod is not None and callable(getattr(cli_mod, "run_cli", None)):
        return lambda argv: cli_mod.run_cli(["watch", *argv])

    for attr in ("main", "run_watch", "run"):
        fn = getattr(watch_cli, attr, None)
        if callable(fn):
            return lambda argv, _fn=fn: _fn(list(argv))

    raise AssertionError("Could not locate watch CLI entry point")


def _invoke_watch_non_tty(argv: List[str]) -> Tuple[int, str, str]:
    """Invoke the watch CLI with non-TTY streams and capture exit code/output."""
    runner = _resolve_cli_runner()
    stdin_buf = _NonTtyStringIO("")
    stdout_buf = _NonTtyStringIO()
    stderr_buf = _NonTtyStringIO()
    exit_code = 0

    with mock.patch.object(sys, "stdin", stdin_buf), \
            contextlib.redirect_stdout(stdout_buf), \
            contextlib.redirect_stderr(stderr_buf):
        try:
            result = runner(argv)
            if isinstance(result, int):
                exit_code = result
        except SystemExit as exc:
            if exc.code is None:
                exit_code = 0
            elif isinstance(exc.code, int):
                exit_code = exc.code
            else:
                exit_code = 1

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
            return_value=_make_snapshot(tokens=15000, cost_usd=0.85)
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
            return_value=_make_snapshot(
                tokens=42000,
                cost_usd=1.23,
                top_source_label="Claude",
            )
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
        mock_fetch = mock.Mock(return_value=None)
        with _patch_fetch_line(mock_fetch):
            code, stdout, stderr = _invoke_watch_non_tty(
                ["--once", "--port", "8765", "--lang", "en"]
            )

        combined = f"{stdout}\n{stderr}"
        self.assertEqual(code, 1)
        self.assertEqual(mock_fetch.call_count, 1)
        self._assert_no_control_chars(combined)
        self.assertIn("tokens serve", combined.lower())


if __name__ == "__main__":
    unittest.main()
