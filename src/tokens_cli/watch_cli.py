"""Terminal live watcher for loopback ``/api/line`` snapshots.

Reads snapshots solely via ``.line.fetch_line`` (127.0.0.1) without scanning
local log files or touching quota networks. Supports offline synthetic demo
mode, bilingual output (English and Chinese), TTY alternate-screen rendering,
and single-frame plain output when not attached to a TTY.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import math
import os
import re
import shutil
import sys
import time
import unicodedata

from .line import fetch_line


DEFAULT_PORT = 8765
DEFAULT_INTERVAL = 3.0
DEFAULT_WIDTH = 80
MIN_WIDTH = 20
MAX_RATE_WINDOW_SECONDS = 86400.0
DASH = "-"

_ALT_SCREEN_ENTER = "\x1b[?1049h\x1b[?25l"
_ALT_SCREEN_EXIT = "\x1b[?25h\x1b[?1049l"
_SCREEN_HOME_CLEAR = "\x1b[H\x1b[2J"

# Strip ANSI CSI, OSC, DCS/SOS/PM/APC, 2-byte ESC sequences, and 8-bit CSI.
_ANSI_ESCAPE_RE = re.compile(
    r"\x1b(?:"
    r"\[[0-?]*[ -/]*[@-~]"
    r"|\][^\x07\x1b]*(?:\x07|\x1b\\)?"
    r"|[PX^_][^\x1b]*(?:\x1b\\)?"
    r"|[@-Z\\-_]"
    r")"
    r"|\x9b[0-?]*[ -/]*[@-~]"
)

_BIDI_CONTROLS = frozenset(
    "\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069"
)

_STRINGS = {
    "en": {
        "title": "tokens watch",
        "demo_banner": "[DEMO - SYNTHETIC DATA]",
        "reported_at": "Reported at",
        "today_tokens": "Today tokens",
        "token_rate": "Token rate",
        "est_cost": "Est. cost",
        "cost_rate": "Cost rate",
        "unpriced_share": "Unpriced share",
        "top_tool": "Top tool",
        "budget": "Budget",
        "month": "Month",
        "day": "Day",
        "warn": "[WARN]",
        "status": "Status",
        "hint": "Hint",
        "unavailable": "Data unavailable",
        "serve_hint": "Start 'tokens serve' first to provide /api/line snapshots.",
        "quit_hint": "Press q or Ctrl+C to quit",
    },
    "zh": {
        "title": "tokens watch",
        "demo_banner": "[演示 - 合成数据]",
        "reported_at": "上报时间",
        "today_tokens": "今日用量",
        "token_rate": "消耗速率",
        "est_cost": "估算费用",
        "cost_rate": "费用速率",
        "unpriced_share": "待定价份额",
        "top_tool": "首要工具",
        "budget": "预算",
        "month": "月度",
        "day": "当日",
        "warn": "[预警]",
        "status": "状态",
        "hint": "提示",
        "unavailable": "数据不可用",
        "serve_hint": "请先启动 tokens serve 以提供 /api/line 快照。",
        "quit_hint": "按 q 或 Ctrl+C 退出",
    },
}


def _sanitize_text(value) -> str:
    """Remove terminal escape sequences and control characters from text."""
    if value is None:
        return ""
    text = str(value)
    text = _ANSI_ESCAPE_RE.sub("", text)
    cleaned = []
    for ch in text:
        code = ord(ch)
        if ch in ("\t", "\r", "\n"):
            cleaned.append(" ")
        elif code < 0x20 or (0x7F <= code <= 0x9F) or ch in _BIDI_CONTROLS:
            continue
        else:
            cleaned.append(ch)
    return " ".join("".join(cleaned).split())


def _char_width(ch: str) -> int:
    """Return approximate terminal display width for a single character."""
    if unicodedata.combining(ch):
        return 0
    if unicodedata.east_asian_width(ch) in ("W", "F"):
        return 2
    return 1


def _display_width(text: str) -> int:
    """Return approximate terminal display width for a string."""
    return sum(_char_width(ch) for ch in text)


def _pad_right(text: str, target_width: int) -> str:
    """Pad text on the right with ASCII spaces to reach target display width."""
    pad = target_width - _display_width(text)
    if pad <= 0:
        return text
    return text + (" " * pad)


def _truncate_line(text: str, max_width: int) -> str:
    """Truncate text to fit within max_width terminal display columns."""
    if _display_width(text) <= max_width:
        return text
    if max_width <= 3:
        out = []
        used = 0
        for ch in text:
            w = _char_width(ch)
            if used + w > max_width:
                break
            out.append(ch)
            used += w
        return "".join(out)
    limit = max_width - 3
    out = []
    used = 0
    for ch in text:
        w = _char_width(ch)
        if used + w > limit:
            break
        out.append(ch)
        used += w
    return "".join(out) + "..."


def _finite_number(value):
    """Return float if value is a finite non-bool int/float, else None."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        val = float(value)
    except OverflowError:
        return None
    return val if math.isfinite(val) else None


def _non_negative_number(value):
    """Return float if value is a finite non-negative number, else None."""
    val = _finite_number(value)
    if val is None or val < 0.0:
        return None
    return val


def _has_snapshot(snapshot) -> bool:
    """Return True if snapshot is a dict representing a valid snapshot."""
    return isinstance(snapshot, dict) and bool(snapshot.get("has_snapshot"))


def _parse_timestamp(value):
    """Parse an ISO-8601 string or epoch seconds into a comparable tuple."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        val = _finite_number(value)
        return ("epoch", val) if val is not None else None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        if text.endswith(("Z", "z")):
            text = text[:-1] + "+00:00"
        try:
            return ("dt", datetime.fromisoformat(text))
        except ValueError:
            return None
    return None


def _elapsed_seconds(previous_ts, current_ts):
    """Return elapsed seconds (current - previous) or None if invalid."""
    prev_parsed = _parse_timestamp(previous_ts)
    cur_parsed = _parse_timestamp(current_ts)
    if prev_parsed is None or cur_parsed is None:
        return None
    if prev_parsed[0] != cur_parsed[0]:
        return None
    if prev_parsed[0] == "epoch":
        diff = cur_parsed[1] - prev_parsed[1]
        return diff if math.isfinite(diff) else None
    prev_dt, cur_dt = prev_parsed[1], cur_parsed[1]
    if (prev_dt.tzinfo is None) != (cur_dt.tzinfo is None):
        return None
    return (cur_dt - prev_dt).total_seconds()


def _compute_rates(current, previous):
    """Compute (tokens_per_min, usd_per_hour) from two snapshots.

    Rates are computed only when both snapshots are valid, share the same
    calendar day, have a positive elapsed time within 24 hours, and have
    non-negative deltas. Cost rate additionally requires complete pricing
    coverage (unpriced_share == 0) in both snapshots.
    """
    if not _has_snapshot(current) or not _has_snapshot(previous):
        return None, None

    if current.get("timezone") != previous.get("timezone"):
        return None, None
    cur_day = current.get("day")
    prev_day = previous.get("day")
    if not (isinstance(cur_day, str) and cur_day and cur_day == prev_day):
        return None, None

    dt_sec = _elapsed_seconds(
        previous.get("generated_at"),
        current.get("generated_at"),
    )
    if dt_sec is None or dt_sec < 1.0 or dt_sec > MAX_RATE_WINDOW_SECONDS:
        return None, None

    tokens_per_min = None
    cur_tokens = _non_negative_number(current.get("tokens"))
    prev_tokens = _non_negative_number(previous.get("tokens"))
    if cur_tokens is not None and prev_tokens is not None:
        delta_tokens = cur_tokens - prev_tokens
        if delta_tokens < 0.0:
            return None, None
        tokens_per_min = delta_tokens * 60.0 / dt_sec

    usd_per_hour = None
    cur_cost = _non_negative_number(current.get("cost_usd"))
    prev_cost = _non_negative_number(previous.get("cost_usd"))
    cur_unpriced = _finite_number(current.get("unpriced_share"))
    prev_unpriced = _finite_number(previous.get("unpriced_share"))
    full_coverage = (
        cur_unpriced is not None
        and prev_unpriced is not None
        and cur_unpriced == 0.0
        and prev_unpriced == 0.0
    )
    if full_coverage and cur_cost is not None and prev_cost is not None:
        delta_cost = cur_cost - prev_cost
        if delta_cost >= 0.0:
            usd_per_hour = delta_cost * 3600.0 / dt_sec

    return tokens_per_min, usd_per_hour


def _format_tokens(value) -> str:
    """Format token count with thousands separators."""
    num = _non_negative_number(value)
    if num is None:
        return DASH
    return f"{int(round(num)):,}"


def _format_token_rate(rate) -> str:
    """Format tokens/min rate or dash when unavailable."""
    val = _non_negative_number(rate)
    if val is None:
        return DASH
    if val >= 100.0:
        return f"{val:,.0f} /min"
    return f"{val:,.1f} /min"


def _format_cost(value) -> str:
    """Format USD cost amount."""
    val = _non_negative_number(value)
    if val is None:
        return DASH
    if 0.0 < val < 0.01:
        return f"${val:.4f}"
    return f"${val:,.2f}"


def _format_cost_rate(rate) -> str:
    """Format USD/h rate or dash when unavailable."""
    val = _non_negative_number(rate)
    if val is None:
        return DASH
    if 0.0 < val < 0.01:
        return f"${val:.4f}/h"
    return f"${val:,.2f}/h"


def _format_share(value) -> str:
    """Format a 0..1 share (or percentage) as a percentage string."""
    val = _finite_number(value)
    if val is None or val < 0.0:
        return DASH
    if 0 < val < 0.001:
        return "<0.1%"
    pct = val * 100.0 if val <= 1.0 else val
    return f"{pct:.1f}%"


def _format_budget_limit(amount: float) -> str:
    """Format a budget limit concisely."""
    if amount == int(amount):
        return f"${int(amount):,}"
    return f"${amount:,.2f}"


def _format_budget_line(budget_data, strings) -> str:
    """Format budget details when configured, or return empty string."""
    if not isinstance(budget_data, dict):
        return ""
    parts = []
    monthly_limit = _finite_number(budget_data.get("monthly_usd"))
    if monthly_limit is not None and monthly_limit > 0.0:
        spent = _finite_number(budget_data.get("month_spent_usd"))
        pct = _finite_number(budget_data.get("month_percent"))
        if pct is None and spent is not None:
            pct = spent / monthly_limit * 100.0
        entry = (
            f"{strings['month']} "
            f"{_format_cost(spent)}/{_format_budget_limit(monthly_limit)}"
        )
        if pct is not None:
            entry = f"{entry} ({round(pct)}%)"
        parts.append(entry)

    daily_limit = _finite_number(budget_data.get("daily_usd"))
    if daily_limit is not None and daily_limit > 0.0:
        spent = _finite_number(budget_data.get("today_spent_usd"))
        pct = _finite_number(budget_data.get("daily_percent"))
        if pct is None and spent is not None:
            pct = spent / daily_limit * 100.0
        entry = (
            f"{strings['day']} "
            f"{_format_cost(spent)}/{_format_budget_limit(daily_limit)}"
        )
        if pct is not None:
            entry = f"{entry} ({round(pct)}%)"
        parts.append(entry)

    if not parts:
        return ""
    text = " | ".join(parts)
    if budget_data.get("warn"):
        text = f"{text} {strings['warn']}"
    return text


def _format_reported_at(snapshot) -> str:
    """Format snapshot reported timestamp and optional timezone."""
    raw_ts = snapshot.get("generated_at")
    ts_text = _sanitize_text(raw_ts) if raw_ts is not None else ""
    if not ts_text:
        return DASH
    tz_text = _sanitize_text(snapshot.get("timezone"))
    if tz_text and tz_text not in ts_text:
        return f"{ts_text} ({tz_text})"
    return ts_text


def _format_top_tool(snapshot) -> str:
    """Format primary tool label and optional share."""
    label = _sanitize_text(snapshot.get("top_source_label"))
    if not label:
        label = _sanitize_text(snapshot.get("top_source"))
    if not label:
        return DASH
    share_text = _format_share(snapshot.get("top_share"))
    if share_text != DASH:
        return f"{label} ({share_text})"
    return label


def render_frame(current, previous=None, *, width=DEFAULT_WIDTH, lang="en") -> str:
    """Pure function that renders a single ASCII-bordered watch frame.

    Returns a printable string free of ANSI escape sequences.
    """
    lang_key = lang if lang in _STRINGS else "en"
    strings = _STRINGS[lang_key]
    if isinstance(width, bool):
        cols = DEFAULT_WIDTH
    else:
        try:
            cols = max(MIN_WIDTH, int(width))
        except (TypeError, ValueError):
            cols = DEFAULT_WIDTH

    heavy_rule = "=" * cols
    light_rule = "-" * cols
    is_demo = isinstance(current, dict) and bool(current.get("demo"))

    title_parts = [strings["title"]]
    if _has_snapshot(current):
        day_text = _sanitize_text(current.get("day"))
        if day_text:
            title_parts.append(day_text)
    if is_demo:
        title_parts.append(strings["demo_banner"])

    lines = [
        heavy_rule,
        _truncate_line(" | ".join(title_parts), cols),
        light_rule,
    ]

    if not _has_snapshot(current):
        err = ""
        if isinstance(current, dict):
            err = _sanitize_text(current.get("error"))
        status_val = strings["unavailable"]
        if err:
            status_val = f"{status_val} ({err})"
        rows = [
            (strings["status"], status_val),
            (strings["hint"], strings["serve_hint"]),
        ]
    else:
        tokens_per_min, usd_per_hour = _compute_rates(current, previous)
        rows = [
            (strings["reported_at"], _format_reported_at(current)),
            (strings["today_tokens"], _format_tokens(current.get("tokens"))),
            (strings["token_rate"], _format_token_rate(tokens_per_min)),
            (strings["est_cost"], _format_cost(current.get("cost_usd"))),
            (strings["cost_rate"], _format_cost_rate(usd_per_hour)),
            (strings["unpriced_share"], _format_share(current.get("unpriced_share"))),
            (strings["top_tool"], _format_top_tool(current)),
        ]
        budget_text = _format_budget_line(current.get("budget"), strings)
        if budget_text:
            rows.append((strings["budget"], budget_text))

    label_width = max(_display_width(label) for label, _ in rows)
    for label, value in rows:
        row_text = f"{_pad_right(label, label_width)}: {value}"
        lines.append(_truncate_line(row_text, cols))

    lines.append(heavy_rule)
    return "\n".join(lines)


def _build_demo_snapshot(step: int, interval: float) -> dict:
    """Build an offline synthetic snapshot for ``--demo`` mode."""
    base_dt = datetime(2026, 1, 15, 10, 0, 0, tzinfo=timezone.utc)
    elapsed = step * interval
    cur_dt = base_dt + timedelta(seconds=elapsed)
    tokens = 128400 + int(step * 950)
    cost_usd = round(1.62 + step * 0.012, 4)
    month_spent = round(42.50 + step * 0.012, 2)
    monthly_limit = 100.0
    return {
        "has_snapshot": True,
        "demo": True,
        "day": cur_dt.strftime("%Y-%m-%d"),
        "timezone": "UTC",
        "cost_usd": cost_usd,
        "month_cost_usd": month_spent,
        "tokens": tokens,
        "top_source": "claude_code",
        "top_source_label": "Claude Code",
        "top_share": 0.68,
        "unpriced_share": 0.0,
        "delta_pct": 12.5,
        "baseline_days": 7,
        "generated_at": cur_dt.isoformat(),
        "budget": {
            "monthly_usd": monthly_limit,
            "month_spent_usd": month_spent,
            "month_percent": round(month_spent / monthly_limit * 100.0, 1),
            "daily_usd": None,
            "today_spent_usd": cost_usd,
            "daily_percent": None,
            "warn_percent": 80.0,
            "warn": False,
        },
    }


def _poll_snapshot(port: int, *, demo: bool, step: int, interval: float):
    """Fetch a live snapshot from loopback or generate a synthetic demo one.

    Returns ``(snapshot_dict, ok_bool)``.
    """
    if demo:
        return _build_demo_snapshot(step, interval), True
    try:
        data, err = fetch_line(port=port)
    except Exception as exc:  # pragma: no cover - defensive guard
        return {"has_snapshot": False, "error": type(exc).__name__}, False
    if err or not _has_snapshot(data):
        return {"has_snapshot": False, "error": err or "no_snapshot"}, False
    return data, True


def _is_tty(stream) -> bool:
    """Return True if stream is an interactive TTY."""
    isatty = getattr(stream, "isatty", None)
    if not callable(isatty):
        return False
    try:
        return bool(isatty())
    except Exception:
        return False


def _terminal_width() -> int:
    """Return current terminal column width with a safe fallback."""
    try:
        cols = shutil.get_terminal_size(fallback=(DEFAULT_WIDTH, 24)).columns
        return max(MIN_WIDTH, int(cols))
    except Exception:
        return DEFAULT_WIDTH


def _safe_write(stream, text: str) -> None:
    """Write text safely, replacing unencodable characters on non-UTF-8 streams."""
    try:
        stream.write(text)
    except UnicodeEncodeError:
        encoding = getattr(stream, "encoding", None) or "ascii"
        safe = text.encode(encoding, errors="replace").decode(encoding, errors="replace")
        stream.write(safe)


def _enable_windows_ansi() -> None:
    """Best-effort enable ANSI escape processing on Windows consoles."""
    if os.name != "nt":
        return
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32
        handle = kernel32.GetStdHandle(-11)  # STD_OUTPUT_HANDLE
        mode = ctypes.c_uint32()
        if kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            kernel32.SetConsoleMode(handle, mode.value | 0x0004)
    except Exception:
        pass


def _wait_or_quit_windows(seconds: float) -> bool:
    """Sleep up to ``seconds`` on Windows; return True if user requested quit."""
    try:
        import msvcrt
    except ImportError:
        time.sleep(seconds)
        return False
    deadline = time.monotonic() + seconds
    while True:
        while msvcrt.kbhit():
            ch = msvcrt.getwch()
            if ch in ("q", "Q", "\x03"):
                return True
        remaining = deadline - time.monotonic()
        if remaining <= 0.0:
            return False
        time.sleep(min(0.05, remaining))


def _wait_or_quit_posix(seconds: float, stdin_fd) -> bool:
    """Sleep up to ``seconds`` on POSIX; return True if user requested quit."""
    if stdin_fd is None:
        time.sleep(seconds)
        return False
    import select

    deadline = time.monotonic() + seconds
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0.0:
            return False
        try:
            ready, _, _ = select.select([stdin_fd], [], [], remaining)
        except (OSError, ValueError):
            time.sleep(remaining)
            return False
        if ready:
            try:
                data = os.read(stdin_fd, 1)
            except OSError:
                return False
            if not data or data in (b"q", b"Q", b"\x03"):
                return True


def _run_live_tty(port: int, interval: float, lang: str, demo: bool) -> int:
    """Run the interactive alternate-screen watch loop on a TTY."""
    _enable_windows_ansi()
    stdout = sys.stdout
    stdin = sys.stdin
    strings = _STRINGS[lang if lang in _STRINGS else "en"]

    stdin_fd = None
    old_termios = None
    import signal
    import threading

    handlers = {}
    previous = None
    step = 0

    def terminate(signum, _frame):
        raise SystemExit(128 + signum)

    try:
        if os.name != "nt" and _is_tty(stdin):
            import termios
            import tty

            if threading.current_thread() is threading.main_thread():
                for sig in (signal.SIGTERM, signal.SIGHUP):
                    if signal.getsignal(sig) == signal.SIG_DFL:
                        handlers[sig] = signal.signal(sig, terminate)
            stdin_fd = stdin.fileno()
            old_termios = termios.tcgetattr(stdin_fd)
            tty.setcbreak(stdin_fd)
        stdout.write(_ALT_SCREEN_ENTER)
        stdout.flush()
        while True:
            current, ok = _poll_snapshot(
                port,
                demo=demo,
                step=step,
                interval=interval,
            )
            step += 1

            cols = _terminal_width()
            frame = render_frame(current, previous if ok else None, width=cols, lang=lang)
            previous = current if ok else None
            footer = _truncate_line(strings["quit_hint"], cols)
            _safe_write(stdout, _SCREEN_HOME_CLEAR + frame + "\n" + footer + "\n")
            stdout.flush()

            if os.name == "nt":
                should_quit = _wait_or_quit_windows(interval)
            else:
                should_quit = _wait_or_quit_posix(interval, stdin_fd)
            if should_quit:
                return 0
    except KeyboardInterrupt:
        return 0
    finally:
        try:
            stdout.write(_ALT_SCREEN_EXIT)
            stdout.flush()
        except Exception:
            pass
        if old_termios is not None and stdin_fd is not None:
            try:
                import termios

                termios.tcsetattr(stdin_fd, termios.TCSANOW, old_termios)
            except Exception:
                pass
        for sig, handler in handlers.items():
            signal.signal(sig, handler)


def _build_parser() -> argparse.ArgumentParser:
    """Construct the CLI argument parser for ``tokens watch``."""
    parser = argparse.ArgumentParser(
        prog="tokens watch",
        description="Watch live /api/line snapshots from loopback tokens serve.",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=DEFAULT_PORT,
        help=f"Loopback port for tokens serve (default: {DEFAULT_PORT}).",
    )
    parser.add_argument(
        "--interval",
        type=float,
        default=DEFAULT_INTERVAL,
        help=f"Refresh interval in seconds (default: {DEFAULT_INTERVAL:g}).",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="Render a single frame without entering alternate screen and exit.",
    )
    parser.add_argument(
        "--demo",
        action="store_true",
        help="Run completely offline using synthetic demo snapshots.",
    )
    parser.add_argument(
        "--lang",
        choices=("en", "zh"),
        default="en",
        help="Display language: en or zh (default: en).",
    )
    return parser


def run_cli(raw_argv=None) -> int:
    """Entry point for ``tokens watch`` CLI."""
    argv = list(sys.argv[1:] if raw_argv is None else raw_argv)
    if "watch" in argv:
        argv.remove("watch")

    parser = _build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        code = exc.code
        return int(code) if isinstance(code, int) else (0 if code is None else 1)

    if not (1 <= args.port <= 65535):
        sys.stderr.write("error: --port must be between 1 and 65535\n")
        return 2
    if not math.isfinite(args.interval) or not 1 <= args.interval <= 3600:
        sys.stderr.write("error: --interval must be between 1 and 3600 seconds\n")
        return 2

    interactive = _is_tty(sys.stdout) and _is_tty(sys.stdin)
    if args.once or not interactive:
        current, ok = _poll_snapshot(
            args.port,
            demo=args.demo,
            step=0,
            interval=args.interval,
        )
        width = _terminal_width() if interactive else DEFAULT_WIDTH
        frame = render_frame(current, None, width=width, lang=args.lang)
        _safe_write(sys.stdout, frame + "\n")
        sys.stdout.flush()
        return 0 if ok else 1

    return _run_live_tty(
        port=args.port,
        interval=args.interval,
        lang=args.lang,
        demo=args.demo,
    )


if __name__ == "__main__":
    raise SystemExit(run_cli(sys.argv[1:]))
