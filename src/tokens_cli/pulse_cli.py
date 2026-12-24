"""Render local usage pulse across weekday and hour buckets."""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta
import json
import sys

from . import config, diff_cli
from .pulse_core import ALLOWED_DAYS, build_pulse

_DEMO_NOW = (2026, 9, 24, 16, 30)
_FORMATS = ("term", "html", "svg", "json")
_HEAT = ".:-=+*#@"
_LABELS_EN = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
_LABELS_ZH = ("一 ", "二 ", "三 ", "四 ", "五 ", "六 ", "日 ")


def _demo_records(now, days, tz, selected=None):
    from . import sources
    # Weekday peaks: 10:00 (calls) and 15:00 (tokens); weekends peak evenings.
    wk = (
        (8, 0.9, 620),
        (9, 2.8, 680),
        (10, 5.8, 1120),
        (11, 2.9, 860),
        (12, 0.9, 780),
        (13, 1.1, 1650),
        (14, 2.1, 2550),
        (15, 3.8, 3150),
        (16, 2.2, 2250),
        (17, 1.0, 1480),
        (18, 0.6, 760),
        (19, 0.4, 1250),
        (20, 0.4, 1450),
        (21, 0.25, 1050),
    )
    we = (
        (10, 0.4, 820),
        (11, 0.6, 980),
        (13, 0.6, 1220),
        (15, 0.8, 1580),
        (17, 1.1, 1750),
        (18, 1.6, 1480),
        (19, 3.2, 1320),
        (20, 4.6, 1920),
        (21, 3.2, 3150),
        (22, 1.4, 2200),
        (23, 0.4, 1380),
    )
    rest = {9, 12, 18, 30, 41, 54, 62, 74, 80}
    wd_rhythm = (0.95, 1.04, 1.08, 1.01, 0.87, 0.96, 1.04)
    week_wave = (1.00, 0.92, 1.08, 0.96, 1.12, 0.88)
    styles = (
        (0.88, 1.12, 0.92, 0.88),
        (1.00, 1.00, 1.00, 1.04),
        (1.12, 0.90, 1.14, 1.18),
        (0.84, 1.04, 1.06, 0.95),
    )
    all_names = sorted(sources.NAMES)
    active = [selected] if selected else all_names
    records = []
    for name in active:
        idx = all_names.index(name) if name in all_names else 0
        c_scale, m_bias, a_bias, t_scale = styles[idx % 4]
        for offset in range(days):
            if offset in rest:
                continue
            day = now.date() - timedelta(days=offset)
            wd = day.weekday()
            seed = day.toordinal() * 2654435761 ^ (idx + 1) * 40503
            # Today runs ~35-55% above the prior 7-day baseline median.
            factor = 1.36 if offset == 0 else wd_rhythm[wd] * week_wave[(offset // 7) % 6] * (0.92 + ((seed & 15) / 100.0))
            acc = ((seed >> 4) & 31) / 32.0
            for hour, base_calls, tpc in (wk if wd < 5 else we):
                hs = (seed ^ hour * 2246822519) & 0xFFFFFFFF
                acc += base_calls * c_scale * (m_bias if hour < 13 else a_bias) * factor * (0.84 + (((hs >> 3) & 31) / 100.0) if offset else 1.0)
                count, acc = int(acc), acc - int(acc)
                for k in range(count):
                    ks = (hs + k * 3266489917) & 0xFFFFFFFF
                    stamp = datetime(day.year, day.month, day.day, hour, (k * 29 + (hs % 15)) % 60, tzinfo=tz)
                    if offset == 0 and stamp > now:
                        continue
                    total = max(1, int(round(tpc * t_scale * (0.72 + ((ks & 63) / 110.0)))))
                    records.append({"source": name, "ts": stamp.isoformat(), "total": total})
            # Rare late-night calls keep nocturnal hours sparse.
            if offset and seed % 17 == 0:
                l_stamp = datetime(day.year, day.month, day.day, (0, 1, 2, 23)[(seed >> 8) & 3], (seed >> 10) % 60, tzinfo=tz)
                records.append({"source": name, "ts": l_stamp.isoformat(), "total": max(1, int(round((480 + ((seed >> 12) % 950)) * t_scale)))})
    return records


def _heat_char(value, peak):
    if value <= 0 or peak <= 0:
        return "."
    if value >= peak:
        return _HEAT[-1]
    return _HEAT[1 + (value * (len(_HEAT) - 2) // peak)]


def _format_pace(pace, tr):
    today_tok, today_calls = pace["today_tokens"], pace["today_calls"]
    samples = pace["sample_days"]
    med_tok, med_calls = pace["median_tokens"], pace["median_calls"]
    if med_tok is None or med_calls is None:
        yield tr(
            f"Today {today_tok:,} tokens · {today_calls:,} calls (samples: {samples}d; median unavailable)",
            f"今日 {today_tok:,} tokens · {today_calls:,} 次（样本 {samples} 天，暂缺中位数）")
        return
    pct = f" ({round((today_tok - med_tok) * 100 / med_tok):+d}%)" if med_tok > 0 else ""
    yield tr(
        f"Today {today_tok:,} vs median {med_tok:,} tokens{pct} · {today_calls:,} vs {med_calls:,} calls",
        f"今日 {today_tok:,} 对比中位数 {med_tok:,} tokens{pct} · {today_calls:,} 对比 {med_calls:,} 次")
    yield tr(
        f"{samples} days with records in the previous week, through the same minute",
        f"过去 7 天中有记录的 {samples} 天，均截至同一时刻")


def _format_term(report, zh):
    def tr(english, chinese):
        return chinese if zh else english

    yield tr("Pulse · Demo (synthetic data)", "Pulse · 演示（合成数据）") if report["demo"] else "Pulse"
    as_of = report["as_of"].replace("T", " ")
    yield tr(f"Last {report['days']}d · as of {as_of}", f"近 {report['days']} 天 · 截至 {as_of}")
    yield tr(
        f"Total {report['tokens']:,} tokens · {report['calls']:,} calls · {report['active_days']} active days",
        f"总计 {report['tokens']:,} tokens · {report['calls']:,} 次 · 活跃 {report['active_days']} 天")
    if not report["tokens"] and not report["calls"]:
        yield tr("No usage records in this window.", "该时段没有用量记录。")
        yield tr("Try: tokens pulse --demo", "试试：tokens pulse --demo")
        yield tr("Observed usage only, not working hours.", "仅记录观测到的用量，不代表工作时长。")
        return
    yield from _format_pace(report["pace"], tr)
    labels = _LABELS_ZH if zh else _LABELS_EN
    peak, peak_day, peak_hour = max(
        ((c["tokens"], d, h) for d, row in enumerate(report["grid"]) for h, c in enumerate(row)),
        key=lambda item: item[0],
    )
    yield "    00    06    12    18  23"
    for day_idx, row in enumerate(report["grid"]):
        yield f"{labels[day_idx]} {''.join(_heat_char(c['tokens'], peak) for c in row)}"
    yield tr("    .=0 .. @=peak", "    .=0 .. @=峰值")
    if peak > 0:
        day_name = labels[peak_day].strip()
        yield tr(
            f"Peak: {day_name} {peak_hour:02d}:00 ({peak:,} tokens)",
            f"峰值：周{day_name} {peak_hour:02d}:00（{peak:,} tokens）")
    yield tr("Observed usage only, not working hours.", "仅记录观测到的用量，不代表工作时长。")


def _safe_print(text, *, file=None):
    stream = sys.stdout if file is None else file
    try:
        stream.write(text + "\n")
    except UnicodeEncodeError:
        encoding = getattr(stream, "encoding", None) or "ascii"
        safe = text.encode(encoding, errors="replace").decode(encoding, errors="replace")
        stream.write(safe + "\n")


def _render_output(report, fmt, lang, to_stdout):
    if fmt == "json":
        enc = (getattr(sys.stdout, "encoding", None) or "utf-8").lower().replace("_", "-")
        ensure_ascii = to_stdout and enc not in ("utf-8", "utf8")
        return json.dumps(report, ensure_ascii=ensure_ascii, indent=2)
    if fmt == "html":
        from .pulse_html import render_html
        return render_html(report, lang=lang)
    if fmt == "svg":
        from .pulse_svg import render_svg
        return render_svg(report, lang=lang)
    return "\n".join(_format_term(report, lang == "zh"))


def run_cli(raw_argv, *, records_loader=None, now=None):
    from . import readers, sources

    parser = argparse.ArgumentParser(prog="tokens pulse", description=__doc__)
    parser.add_argument("command", choices=["pulse"], help=argparse.SUPPRESS)
    parser.add_argument("--days", type=int, choices=ALLOWED_DAYS, default=28, help="Calendar days including today (default: 28)")
    parser.add_argument("--format", choices=_FORMATS, default="term",
                        help="HTML is interactive. SVG hides usage totals and dates.")
    parser.add_argument("--lang", choices=("en", "zh"), default="en")
    parser.add_argument("--source", choices=sorted(sources.NAMES))
    parser.add_argument("--timezone", help="IANA reporting zone (default: system zone, UTC for demo)")
    parser.add_argument("--output", help="Write a UTF-8 file. Default: stdout")
    parser.add_argument("--demo", action="store_true", help="Try a fixed synthetic example without reading logs")
    try:
        args = parser.parse_args(raw_argv)
    except SystemExit as exc:
        return exc.code
    zh = args.lang == "zh"
    try:
        tz, _ = diff_cli._resolve_tz(args.timezone or ("UTC" if args.demo else None))
    except ValueError:
        _safe_print("时区无效" if zh else "Invalid timezone", file=sys.stderr)
        return 2
    if args.demo:
        now = datetime(*_DEMO_NOW, tzinfo=tz)
        records = _demo_records(now, args.days, tz, args.source)
    else:
        now = datetime.now(tz) if now is None else (now.replace(tzinfo=tz) if now.tzinfo is None else now.astimezone(tz))
        if records_loader is not None:
            records = records_loader()
        else:
            selected = [args.source] if args.source else None
            try:
                active, *_ = sources.resolve(selected or config.DEFAULT_SOURCES)
                records = readers.read_all(sources=active, use_cache=False) if active else []
            except readers.CollectionIncompleteError:
                _safe_print("用量读取不完整" if zh else "Incomplete usage records", file=sys.stderr)
                return 1
        if args.source is not None:
            records = (r for r in records if isinstance(r, dict) and r.get("source") == args.source)
    report = build_pulse(records, now=now, days=args.days, demo=args.demo)
    to_stdout = args.output in (None, "-")
    content = _render_output(report, args.format, args.lang, to_stdout)
    if to_stdout:
        _safe_print(content)
        return 0
    from .wrapped_cli import _atomic_write
    try:
        _atomic_write(args.output, content if content.endswith("\n") else content + "\n")
    except (OSError, ValueError):
        _safe_print("写入失败" if zh else "Failed to write output file", file=sys.stderr)
        return 1
    return 0
