#!/usr/bin/env python3
"""Command-line interface for local AI CLI token analytics."""
import calendar
import importlib
import json
import re
import sys
from datetime import date, datetime, timedelta

from . import __version__, lang as lang_module

RANGES = ["day", "week", "month", "all", "dashboard", "demo", "serve", "doctor", "quota",
            "outcomes", "line", "service", "digest", "top", "export"]

_LAZY_MODULES = {
    "aggregate": ".aggregate",
    "config": ".config",
    "demo": ".demo",
    "digest": ".digest",
    "doctor": ".doctor",
    "export_cli": ".export_cli",
    "live_dashboard": ".live_dashboard",
    "outcomes": ".outcomes",
    "quota": ".quota",
    "readers": ".readers",
    "report_dashboard": ".report_dashboard",
    "report_html": ".report_html",
    "report_term": ".report_term",
    "service": ".service",
    "source_registry": ".sources",
    "top": ".top",
}

_VALUE_FLAGS = frozenset({
    "--since", "--until", "--days", "--weeks", "--months", "--source",
    "--output", "--timezone", "--lang", "--interval", "--port", "--format",
    "--limit",
    "--kind",
})


def __getattr__(name):
    if name == "argparse":
        mod = importlib.import_module("argparse")
        globals()[name] = mod
        return mod
    module_name = _LAZY_MODULES.get(name)
    if module_name is not None:
        mod = importlib.import_module(module_name, __package__)
        globals()[name] = mod
        return mod
    if name == "open_url":
        fn = importlib.import_module(".opener", __package__).open_url
        globals()[name] = fn
        return fn
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def _ensure_cli_imports():
    if "argparse" not in globals():
        __getattr__("argparse")
    for name in _LAZY_MODULES:
        if name not in globals():
            __getattr__(name)
    if "open_url" not in globals():
        __getattr__("open_url")


def _first_positional(raw_argv):
    i = 0
    n = len(raw_argv)
    first_positional = None
    while i < n:
        tok = raw_argv[i]
        if tok == "--version":
            return None
        if tok == "--":
            if i + 1 < n and first_positional is None:
                first_positional = raw_argv[i + 1]
            break
        if tok in _VALUE_FLAGS:
            i += 2
            continue
        if tok.startswith("-"):
            i += 1
            continue
        if first_positional is None:
            first_positional = tok
        i += 1
    return first_positional


def _is_line_argv(raw_argv):
    """Return True when argv invokes the fast-path `tokens line` command."""
    return _first_positional(raw_argv) == "line"


def _is_service_argv(raw_argv):
    """Return True when argv invokes the `tokens service` subcommand."""
    return _first_positional(raw_argv) == "service"


def compute_window(mode, now, days, weeks, months):
    _ensure_cli_imports()
    if mode == "day":
        since = (now - timedelta(days=days - 1)).isoformat()
        focus = now.isoformat()
        label = "Today"
    elif mode == "week":
        ws = aggregate.week_start(now)
        since = (ws - timedelta(weeks=weeks - 1)).isoformat()
        focus = ws.isoformat()
        label = "This week"
    elif mode == "month":
        ms = aggregate.month_start(now)
        since = aggregate.add_months(ms, -(months - 1)).isoformat()
        focus = ms.isoformat()
        label = "This month"
    else:
        since = None
        focus = now.isoformat()
        label = "Today"
    return since, focus, label


def build_parser():
    _ensure_cli_imports()
    parser = argparse.ArgumentParser(
        prog="tokens",
        description="Local-first token usage analytics for Claude Code, Gemini CLI, Codex, OpenCode, and Antigravity.",
    )
    parser.add_argument("range", nargs="?", default="day", choices=RANGES,
                        help="report range or command (default: day)")
    parser.add_argument(
        "--since",
        metavar="DATE",
        help=(
            "inclusive start date (YYYY-MM-DD, YYYY-MM, today, yesterday, "
            "Nd/Nw/Nm such as 7d/2w/3m, this-week, last-week, this-month, "
            "last-month, or 今天/昨天/本周/上周/本月/上月)"
        ),
    )
    parser.add_argument(
        "--until",
        metavar="DATE",
        help=(
            "inclusive end date (same formats as --since; period names and "
            "YYYY-MM resolve to the period's last day)"
        ),
    )
    parser.add_argument("--days", type=_positive_int, default=14, help="days shown in day mode")
    parser.add_argument("--weeks", type=_positive_int, default=8, help="weeks shown in week mode")
    parser.add_argument("--months", type=_positive_int, default=6, help="months shown in month mode")
    parser.add_argument("--source", action="append",
                        choices=sorted(source_registry.NAMES) + ["auto"],
                        help="log source; repeat to combine sources (default: auto)")
    parser.add_argument("--html", action="store_true", help="write a static HTML report")
    parser.add_argument("--dashboard", action="store_true", help="write the interactive offline dashboard")
    parser.add_argument("--anonymize", action="store_true",
                        help="pseudonymize identifiers in dashboard, demo, serve, digest, top, or export mode")
    parser.add_argument("--open", action="store_true", help="open generated HTML in the default browser")
    parser.add_argument("--output", metavar="PATH",
                        help="output directory (default: ./out); with digest or export, a file path")
    parser.add_argument("--timezone", metavar="ZONE", help="IANA timezone, for example Europe/Berlin")
    parser.add_argument("--lang", choices=lang_module.SUPPORTED,
                        help="terminal and static HTML language (en or zh; default: system locale)")
    parser.add_argument("--no-cache", action="store_true", help="ignore the file cache and re-read logs")
    parser.add_argument("--models", action="store_true",
                        help="with doctor, show how Claude request names map to models")
    parser.add_argument("--json", action="store_true",
                        help="with doctor, quota, outcomes, line, or top, print machine-readable JSON")
    parser.add_argument("--limit", type=_positive_int, default=None,
                        help="with top, maximum number of sessions to show (default: 10)")
    parser.add_argument("--kind", choices=export_cli.KINDS,
                        help="with export, dataset to export: daily, cost, or sessions (default: daily)")
    parser.add_argument("--csv", action="store_true",
                        help="with export, write RFC 4180 CSV (default)")
    parser.add_argument("--jsonl", action="store_true",
                        help="with export, write JSON Lines instead of CSV")
    parser.add_argument("--no-bom", action="store_true",
                        help="with export --csv, omit the UTF-8 BOM")
    parser.add_argument("--format", metavar="TEMPLATE",
                        help="with line, custom template using {cost} {session_cost} {tokens} {top} {top_share} {delta} {age} {unpriced} {quota}")
    parser.add_argument("--day", action="store_true",
                        help="with digest, report only today")
    parser.add_argument("--copy", action="store_true",
                        help="with digest, copy the Markdown to the clipboard")
    parser.add_argument("--interval", type=_positive_float, default=300.0,
                        help="live Dashboard check interval in seconds (default: 300)")
    parser.add_argument("--port", type=_port, default=8765,
                        help="live Dashboard loopback port for serve/line; 0 chooses a free port (default: 8765)")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return parser


def _positive_int(value):
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return number


def _positive_float(value):
    number = float(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return number


def _port(value):
    number = int(value)
    if number < 0 or number > 65535:
        raise argparse.ArgumentTypeError("must be between 0 and 65535")
    return number


_DATE_FORMATS_HELP = (
    "YYYY-MM-DD, YYYY-MM, today, yesterday, Nd/Nw/Nm (e.g. 7d, 2w, 3m), "
    "this-week, last-week, this-month, last-month, "
    "or Chinese aliases 今天/昨天/本周/上周/本月/上月"
)
_ISO_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}", re.ASCII)
_ISO_MONTH_RE = re.compile(r"(\d{4})-(\d{2})", re.ASCII)
_RELATIVE_OFFSET_RE = re.compile(r"([1-9]\d*)([dwm])", re.ASCII)
_RELATIVE_ALIASES = {
    "today": "today",
    "今天": "today",
    "yesterday": "yesterday",
    "昨天": "yesterday",
    "this-week": "this-week",
    "本周": "this-week",
    "last-week": "last-week",
    "上周": "last-week",
    "this-month": "this-month",
    "本月": "this-month",
    "last-month": "last-month",
    "上月": "last-month",
}


def _month_bounds(year, month):
    last_day = calendar.monthrange(year, month)[1]
    return date(year, month, 1), date(year, month, last_day)


def _subtract_months(anchor, months):
    month_index = anchor.year * 12 + (anchor.month - 1) - months
    year, month0 = divmod(month_index, 12)
    month = month0 + 1
    if year < 1:
        raise ValueError("date out of range")
    day = min(anchor.day, calendar.monthrange(year, month)[1])
    return date(year, month, day)


def parse_relative_date(text, today, *, bound="since"):
    """Parse an absolute or relative date string relative to ``today``.

    ``bound`` selects the interval endpoint for period expressions
    (``YYYY-MM``, ``this-week``, ``last-week``, ``this-month``, ``last-month``
    and their Chinese aliases): ``"since"`` returns the start date and
    ``"until"`` returns the inclusive end date.
    """
    if bound not in ("since", "until"):
        raise ValueError(f"unsupported bound: {bound!r}")
    if not isinstance(text, str):
        raise ValueError("date must be a string")
    if isinstance(today, datetime):
        today = today.date()

    raw = text.strip()
    if not raw:
        raise ValueError("empty date")

    if _ISO_DATE_RE.fullmatch(raw):
        return date.fromisoformat(raw)

    month_match = _ISO_MONTH_RE.fullmatch(raw)
    if month_match:
        year = int(month_match.group(1))
        month = int(month_match.group(2))
        if year < 1 or not (1 <= month <= 12):
            raise ValueError(f"invalid month: {raw}")
        start, end = _month_bounds(year, month)
        return start if bound == "since" else end

    key = raw.lower()
    canonical = _RELATIVE_ALIASES.get(key)
    if canonical is not None:
        try:
            if canonical == "today":
                return today
            if canonical == "yesterday":
                return today - timedelta(days=1)
            if canonical == "this-week":
                start = today - timedelta(days=today.weekday())
                return start if bound == "since" else start + timedelta(days=6)
            if canonical == "last-week":
                start = today - timedelta(days=today.weekday() + 7)
                return start if bound == "since" else start + timedelta(days=6)
            if canonical == "this-month":
                start, end = _month_bounds(today.year, today.month)
                return start if bound == "since" else end
            if canonical == "last-month":
                if today.month == 1:
                    year, month = today.year - 1, 12
                else:
                    year, month = today.year, today.month - 1
                start, end = _month_bounds(year, month)
                return start if bound == "since" else end
        except OverflowError as exc:
            raise ValueError(f"date out of range: {raw}") from exc

    offset_match = _RELATIVE_OFFSET_RE.fullmatch(key)
    if offset_match:
        amount = int(offset_match.group(1))
        unit = offset_match.group(2)
        try:
            if unit == "d":
                return today - timedelta(days=amount - 1)
            if unit == "w":
                return today - timedelta(days=amount * 7 - 1)
            return _subtract_months(today, amount)
        except OverflowError as exc:
            raise ValueError(f"date offset out of range: {raw}") from exc

    raise ValueError(f"unsupported date: {raw}")


def _date(value, flag, parser, today=None):
    if value is None:
        return None
    if today is None:
        _ensure_cli_imports()
        today = datetime.now(config.TZ).date()
    bound = "until" if flag == "--until" else "since"
    try:
        return parse_relative_date(value, today, bound=bound).isoformat()
    except ValueError:
        parser.error(f"{flag} must be {_DATE_FORMATS_HELP}")


def _configure(args, parser):
    if args.output and args.range not in ("digest", "export"):
        config.set_output_dir(args.output)
    if args.timezone:
        try:
            config.set_timezone(args.timezone)
        except ValueError as exc:
            parser.error(str(exc))
    today = (
        datetime.now(config.TZ).date()
        if (args.since is not None or args.until is not None)
        else None
    )
    args.since = _date(args.since, "--since", parser, today=today)
    args.until = _date(args.until, "--until", parser, today=today)
    try:
        args.lang = lang_module.resolve_lang(args.lang)
    except ValueError as exc:
        parser.error(str(exc))
    if args.since and args.until and args.since > args.until:
        parser.error("--since must not be after --until")
    if args.anonymize and not (
        args.dashboard or args.range in ("dashboard", "demo", "serve", "digest", "top", "export")
    ):
        parser.error("--anonymize requires dashboard, demo, serve, digest, top, or export mode")
    if args.models and args.range != "doctor":
        parser.error("--models requires doctor mode")
    if args.format is not None and args.range != "line":
        parser.error("--format requires line mode")
    if args.limit is not None and args.range != "top":
        parser.error("--limit requires top mode")
    if args.json and not (args.range in ("doctor", "quota", "outcomes", "line", "top")):
        parser.error("--json requires doctor, quota, outcomes, line, or top")
    if args.kind is not None and args.range != "export":
        parser.error("--kind requires export mode")
    if (args.csv or args.jsonl) and args.range != "export":
        parser.error("--csv and --jsonl require export mode")
    if args.no_bom and args.range != "export":
        parser.error("--no-bom requires export mode")
    if args.csv and args.jsonl:
        parser.error("--csv and --jsonl cannot be used together")
    if args.day and args.range != "digest":
        parser.error("--day requires digest mode")
    if args.copy and args.range != "digest":
        parser.error("--copy requires digest mode")


def _open_generated(path):
    try:
        opened = report_dashboard.open_path(path)
    except OSError as exc:
        print(f"Could not open the browser: {exc}", file=sys.stderr)
        return
    if opened is False:
        print(f"Could not open the browser automatically. Open this file: {path}", file=sys.stderr)


def _no_records_message(sources, lang="en"):
    if lang == "zh":
        print("未找到受支持的 token 日志。", file=sys.stderr)
        for source in sources:
            registered = source_registry.BY_NAME.get(source)
            print(f"  {source}: {registered.root() if registered else '未知来源'}",
                  file=sys.stderr)
        print(
            "请运行 `tokens doctor`（源码检出可用 `./run doctor`）逐项检查来源。",
            file=sys.stderr,
        )
        print(
            "也可以运行 `tokens demo --open`（或 `./run demo --open`）体验离线合成示例。",
            file=sys.stderr,
        )
        return
    print("No supported token logs were found.", file=sys.stderr)
    for source in sources:
        registered = source_registry.BY_NAME.get(source)
        print(f"  {source}: {registered.root() if registered else 'unknown source'}",
              file=sys.stderr)
    print(
        "Run `tokens doctor` (or `./run doctor` in a source checkout) "
        "for a source-by-source check.",
        file=sys.stderr,
    )
    print(
        "Try the private synthetic demo with `tokens demo --open` "
        "(or `./run demo --open`).",
        file=sys.stderr,
    )


COLD_START_HINT_DELAY = 3.0
COLD_START_HINT_TEXT = {
    "zh": {
        "reading": "正在首次读取日志，可能需要几秒钟…",
    },
    "en": {
        "reading": "Reading logs for the first time, this may take a few seconds...",
    },
}


def _stream_is_tty(stream):
    isatty = getattr(stream, "isatty", None)
    if not callable(isatty):
        return False
    try:
        return bool(isatty())
    except (OSError, ValueError):
        return False


class _ColdStartHint:
    """Print one progress line to TTY stderr if log reading exceeds ``delay`` seconds.

    Never prints when stderr is not a TTY, and is never entered by ``tokens line``.
    """

    def __init__(self, lang="en", *, delay=None, stream=None):
        self.lang = "zh" if lang == "zh" else "en"
        self.delay = COLD_START_HINT_DELAY if delay is None else delay
        self.stream = sys.stderr if stream is None else stream
        self._timer = None
        self._lock = None
        self._done = False
        self.emitted = False

    def __enter__(self):
        if self.delay is None or self.delay < 0 or not _stream_is_tty(self.stream):
            return self
        import threading
        self._lock = threading.Lock()
        timer = threading.Timer(self.delay, self._emit)
        timer.daemon = True
        self._timer = timer
        timer.start()
        return self

    def _emit(self):
        with self._lock:
            if self._done:
                return
            msg = COLD_START_HINT_TEXT[self.lang]["reading"]
            try:
                print(msg, file=self.stream, flush=True)
                self.emitted = True
            except OSError:
                pass

    def __exit__(self, exc_type, exc, tb):
        if self._timer is not None:
            with self._lock:
                self._done = True
            self._timer.cancel()
        return False


def main(argv=None):
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if _is_line_argv(raw_argv):
        from . import line as line_module
        return line_module.run_cli(raw_argv)
    if _is_service_argv(raw_argv):
        service_module = globals().get("service") or __getattr__("service")
        return service_module.run_cli(raw_argv)
    _ensure_cli_imports()
    parser = build_parser()
    args = parser.parse_args(raw_argv)
    _configure(args, parser)
    if args.range == "line":
        # Abbreviated flags such as `--po 9000 line` miss the fast path above;
        # `tokens line` must still never fall back to scanning logs.
        from . import line as line_module
        line_argv = ["line", "--port", str(args.port)]
        if args.format is not None:
            line_argv += ["--format", args.format]
        if args.json:
            line_argv.append("--json")
        if args.lang:
            line_argv += ["--lang", args.lang]
        return line_module.run_cli(line_argv)
    if args.range == "service":
        # Abbreviated flags such as `--la zh service` miss the fast path above;
        # `tokens service` must still never fall back to scanning logs.
        return service.run_cli(raw_argv)
    selected_sources, detected, skipped, auto_used = source_registry.resolve(
        args.source or config.DEFAULT_SOURCES)
    discovery_text = (source_registry.format_detection(detected, skipped, args.lang)
                      if auto_used else None)
    if discovery_text and not args.json and args.range not in ("demo", "digest", "export"):
        print(discovery_text, flush=True)

    if args.range == "export":
        if selected_sources:
            try:
                with _ColdStartHint(args.lang):
                    records = readers.read_all(sources=selected_sources,
                                               use_cache=not args.no_cache)
            except readers.CollectionIncompleteError:
                print(
                    "Local log collection is incomplete; no export was written. "
                    "Check log readability and collection limits, then retry.",
                    file=sys.stderr,
                )
                return 1
        else:
            records = []
        return export_cli.run_export(
            records,
            kind=args.kind or export_cli.DEFAULT_KIND,
            fmt="jsonl" if args.jsonl else "csv",
            since=args.since,
            until=args.until,
            anonymize=args.anonymize,
            bom=not args.no_bom,
            output=args.output,
        )

    if args.range == "doctor":
        if not args.models:
            env_report = doctor.collect(sources=selected_sources)
            # Print the cheap environment section first: coverage reads every
            # source, which can take seconds on large logs, and an incomplete
            # collection must not hide the diagnostics that were already known.
            if not args.json:
                doctor.print_report(env_report, lang=args.lang)
                print(flush=True)
            try:
                if selected_sources:
                    with _ColdStartHint(args.lang):
                        records = readers.read_all(sources=selected_sources,
                                                   use_cache=not args.no_cache)
                else:
                    records = []
                now = datetime.now(config.TZ)
                coverage = doctor.collect_pricing_coverage(
                    sources=selected_sources,
                    use_cache=not args.no_cache,
                    now=now,
                    records=records,
                )
                attribution = doctor.collect_attribution_coverage(
                    sources=selected_sources,
                    use_cache=not args.no_cache,
                    now=now,
                    records=records,
                )
            except readers.CollectionIncompleteError:
                print(
                    "Local log collection is incomplete; pricing coverage was skipped. "
                    "Check log readability and collection limits, then retry.",
                    file=sys.stderr,
                )
                if args.json:
                    payload = dict(env_report)
                    payload["pricing_coverage"] = None
                    payload["pricing_coverage_error"] = "incomplete_collection"
                    payload["attribution_coverage"] = None
                    payload["attribution_coverage_error"] = "incomplete_collection"
                    if auto_used:
                        payload["sources_detected"] = [source.name for source in detected]
                        payload["sources_skipped"] = skipped
                    print(json.dumps(payload, ensure_ascii=False, indent=2))
                return 1
            if args.json:
                payload = dict(env_report)
                payload["pricing_coverage"] = coverage
                payload["attribution_coverage"] = attribution
                if auto_used:
                    payload["sources_detected"] = [source.name for source in detected]
                    payload["sources_skipped"] = skipped
                print(json.dumps(payload, ensure_ascii=False, indent=2))
            else:
                doctor.print_pricing_coverage(coverage, lang=args.lang)
                doctor.print_attribution_coverage(attribution, lang=args.lang)
            return 0
        try:
            with _ColdStartHint(args.lang):
                report = doctor.collect_models(
                    sources=selected_sources,
                    since=args.since,
                    until=args.until,
                    use_cache=not args.no_cache,
                )
        except readers.CollectionIncompleteError:
            print(
                "Local log collection is incomplete; no model attribution was produced. "
                "Check log readability and collection limits, then retry.",
                file=sys.stderr,
            )
            return 1
        if auto_used:
            report["sources_detected"] = [source.name for source in detected]
            report["sources_skipped"] = skipped
        if args.json:
            print(json.dumps(report, ensure_ascii=False, indent=2))
        else:
            doctor.print_models(report, lang=args.lang)
        return 0

    if args.range == "quota":
        if not selected_sources:
            _no_records_message(selected_sources)
            return 1
        try:
            with _ColdStartHint(args.lang):
                report = quota.collect(
                    sources=selected_sources,
                    use_cache=not args.no_cache,
                )
        except readers.CollectionIncompleteError:
            print(
                "Local log collection is incomplete; no quota report was produced. "
                "Check log readability and collection limits, then retry.",
                file=sys.stderr,
            )
            return 1
        if auto_used:
            report["sources_detected"] = [source.name for source in detected]
            report["sources_skipped"] = skipped
        if args.json:
            print(json.dumps(report, ensure_ascii=False, indent=2))
        else:
            quota.print_report(report, lang=args.lang)
        return 0

    if args.range == "serve":
        if not selected_sources:
            _no_records_message(selected_sources)
            return 1
        try:
            server = live_dashboard.create_server(
                args.port,
                selected_sources,
                since=args.since,
                until=args.until,
                anonymize=args.anonymize,
                use_cache=not args.no_cache,
                interval=args.interval,
            )
        except OSError as exc:
            print(f"Could not start the live Dashboard: {exc}", file=sys.stderr)
            return 1
        host, port = server.server_address
        url = f"http://{host}:{port}/"
        print(f"Live Dashboard: {url}", flush=True)
        print(f"Checking local logs every {args.interval:g} seconds. Press Ctrl+C to stop.",
              flush=True)
        if args.open:
            try:
                opened = open_url(url)
            except OSError as exc:
                print(f"Could not open the browser: {exc}", file=sys.stderr)
            else:
                if opened is False:
                    print(f"Could not open the browser automatically. Open this URL: {url}", file=sys.stderr)
        try:
            server.serve_forever(poll_interval=0.25)
        except KeyboardInterrupt:
            print("\nLive Dashboard stopped.")
        finally:
            server.server_close()
        return 0

    if args.range == "digest":
        return digest.run(args, selected_sources, args.lang)

    if args.range == "outcomes":
        if not selected_sources:
            _no_records_message(selected_sources)
            return 1
        try:
            with _ColdStartHint(args.lang):
                records = readers.read_all(sources=selected_sources,
                                           use_cache=not args.no_cache)
        except readers.CollectionIncompleteError:
            print(
                "Local log collection is incomplete; no outcomes report was produced. "
                "Check log readability and collection limits, then retry.",
                file=sys.stderr,
            )
            return 1
        if not records:
            _no_records_message(selected_sources)
            return 1
        records_key = (outcomes.records_fingerprint(args.since, args.until)
                       if not args.no_cache else None)
        report = outcomes.build_outcomes(records, since=args.since,
                                         until=args.until,
                                         records_key=records_key)
        if args.json:
            print(json.dumps(report, ensure_ascii=False, indent=2))
        else:
            outcomes.print_report(report, lang=args.lang)
        return 0

    if args.range == "top":
        if not selected_sources:
            _no_records_message(selected_sources, lang=args.lang)
            return 1
        try:
            with _ColdStartHint(args.lang):
                records = readers.read_all(sources=selected_sources,
                                           use_cache=not args.no_cache)
        except readers.CollectionIncompleteError:
            print(
                "Local log collection is incomplete; no top-sessions report was produced. "
                "Check log readability and collection limits, then retry.",
                file=sys.stderr,
            )
            return 1
        if not records:
            _no_records_message(selected_sources, lang=args.lang)
            return 1
        report = top.build_top(
            records,
            since=args.since,
            until=args.until,
            limit=args.limit or top.DEFAULT_LIMIT,
            anonymize=args.anonymize,
        )
        if args.json:
            print(json.dumps(report, ensure_ascii=False, indent=2))
        else:
            top.print_report(report, lang=args.lang)
        return 0

    if args.range == "demo":
        today = datetime.now(config.TZ).date()
        demo_sources = ([name for name in (args.source or []) if name != "auto"]
                        or list(demo.DEMO_SOURCES))
        bundle = demo.build_demo(today=today, sources=demo_sources)
        path = report_dashboard.write_dashboard(
            bundle["records"],
            since=args.since or bundle["since"],
            until=args.until or bundle["until"],
            sources=bundle["sources"],
            anonymize=args.anonymize,
            filename="dashboard-demo.html",
            generated_at=bundle["generated_at"],
            session_titles=bundle["session_titles"],
            demo=True,
        )
        print(f"Synthetic demo Dashboard: {path}")
        print("Uses generated sample data only; no local AI CLI logs were read.")
        if args.open:
            _open_generated(path)
        return 0

    now = datetime.now(config.TZ).date()
    mode = args.range
    if not selected_sources:
        _no_records_message(selected_sources)
        return 1
    collection_report = {}
    try:
        with _ColdStartHint(args.lang):
            records = readers.read_all(sources=selected_sources,
                                       use_cache=not args.no_cache,
                                       collection_report=collection_report)
    except readers.CollectionIncompleteError:
        print(
            "Local log collection is incomplete; no report was written. "
            "Check log readability and collection limits, then retry.",
            file=sys.stderr,
        )
        return 1
    if not records:
        # A skipped file is not "no logs": keep the dashboard so data health
        # can explain what was omitted. Other modes still point to doctor.
        if not ((args.dashboard or mode == "dashboard")
                and collection_report.get("skipped")):
            _no_records_message(selected_sources)
            return 1

    if args.dashboard or mode == "dashboard":
        path = report_dashboard.write_dashboard(
            records,
            since=args.since,
            until=args.until,
            sources=selected_sources,
            anonymize=args.anonymize,
            collection_report=collection_report,
        )
        print(f"Dashboard: {path}")
        if args.open:
            _open_generated(path)
        return 0

    since = args.since or compute_window(mode, now, args.days, args.weeks, args.months)[0]
    until = args.until or now.isoformat()
    recs = aggregate.filter_range(records, since=since, until=until)

    if mode == "day":
        rows = aggregate.by_day(recs)
    elif mode == "week":
        rows = aggregate.by_week(recs)
    elif mode == "month":
        rows = aggregate.by_month(recs)
    else:
        rows = aggregate.by_day(recs)

    _, focus, label = compute_window(mode, now, args.days, args.weeks, args.months)
    if args.lang == "zh":
        label = {"Today": "今天", "This week": "本周", "This month": "本月"}.get(label, label)
    all_sources = sorted({record["source"] for record in recs}) or sorted({record["source"] for record in records})
    report_term.print_report(mode, rows, focus, label, lang=args.lang)

    if args.html:
        path = report_html.write_report(mode, rows, focus, label, all_sources,
                                        lang=args.lang, discovery=discovery_text)
        print(f"HTML report: {path}")
        if args.open:
            _open_generated(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
