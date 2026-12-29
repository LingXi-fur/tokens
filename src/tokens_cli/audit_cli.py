"""Explain changes in local token spending using the same windows as tokens diff."""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta
import json
import sys

from . import config, diff_cli
from .audit_core import (
    _CACHE_GRADE_EN,
    _CACHE_GRADE_ZH,
    _md_cache_pct,
    _md_cache_ratio,
    _md_cache_usd,
    _redact_embedded_paths,
    _strip_ansi_bidi_ctrl,
    analyze_cache_efficiency,
    findings_for,
    render_cache_efficiency_markdown,
)


def build_audit(
    records,
    *,
    period="week",
    sources=None,
    today=None,
    tz_name=None,
    anonymize=False,
    demo=False,
):
    diff = diff_cli.build_diff(
        records,
        period=period,
        sources=sources,
        today=today,
        tz_name=tz_name,
        anonymize=anonymize,
        demo=demo,
    )
    # Only pass through aggregate fields. The per-model and per-tool rows
    # may contain identifiers, even when the caller set anonymize.
    findings = findings_for(diff, anonymize=anonymize)
    return {
        "schema": 1,
        "period": period,
        "windows": diff["windows"],
        "timezone": diff["timezone"],
        "metrics": diff["metrics"],
        "partial": any(f["code"] == "unpriced" for f in findings),
        "anonymized": anonymize,
        "findings": findings,
    }


def _demo_source_records(anchor_day, tz, sources):
    from . import demo

    generated = demo.generate_records(now=anchor_day, days=1, sources=sources)
    normalized = []
    for rec in generated:
        row = dict(rec)
        raw_ts = row.get("ts")
        if isinstance(raw_ts, str) and raw_ts:
            try:
                iso = raw_ts[:-1] + "+00:00" if raw_ts.endswith("Z") else raw_ts
                dt = datetime.fromisoformat(iso).replace(tzinfo=tz)
                row["ts"] = dt.isoformat()
                row["date"] = dt.date().isoformat()
            except ValueError:
                pass
        normalized.append(row)
    return normalized


def _demo(today, period, tz, sources=None):
    from .compare_cli import _demo_records

    days = diff_cli.PERIOD_DAYS[period]
    if not sources:
        current = _demo_records(today, tz)
        previous = _demo_records(today - timedelta(days=days), tz)
        # Keep the two synthetic samples disjoint even for a single-day window.
        return [current[0], current[0].copy(), previous[0]]
    current = _demo_source_records(today, tz, sources)
    previous = _demo_source_records(today - timedelta(days=days), tz, sources)
    # Keep current strictly heavier than previous and disjoint across windows.
    return current + [current[0].copy()] + [previous[0]]


def _demo_cache_roi(today, tz, sources=None):
    from .compare_cli import _demo_records

    if not sources:
        return _demo_records(today, tz)
    return _demo_source_records(today, tz, sources)


def _filter_period_records(records, *, period="week", sources=None, today=None, tz=None):
    windows = diff_cli.resolve_windows(period, today=today, tz=tz)
    cur_window = windows["current"]
    cur_since = cur_window["since"]
    cur_until = cur_window["until"]
    allowed = set(sources) if sources else None
    matched = []
    for record in records:
        if not isinstance(record, dict):
            continue
        source = str(record.get("source") or "unknown")
        if allowed is not None and source not in allowed:
            continue
        rec_day = diff_cli._local_day(record, tz=tz)
        if not rec_day or not (cur_since <= rec_day <= cur_until):
            continue
        matched.append(record)
    return matched, cur_window


def _clean_term_label(value, *, fallback="-"):
    if value is None:
        return fallback
    cleaned = " ".join(_redact_embedded_paths(_strip_ansi_bidi_ctrl(str(value))).split()).strip()
    return cleaned or fallback


def _cache_grade_label(value, zh):
    mapping = _CACHE_GRADE_ZH if zh else _CACHE_GRADE_EN
    if value is None:
        return mapping["no_data"]
    code = _strip_ansi_bidi_ctrl(str(value)).lower()
    return mapping.get(code, _clean_term_label(value, fallback=mapping["no_data"]))


def _format_cache_roi(report, zh, *, demo=False, window=None, period=None, max_rows=10):
    def tr(english, chinese):
        return chinese if zh else english

    dash = "-" if not zh else "—"
    overall = report.get("overall") if isinstance(report.get("overall"), dict) else {}
    tool_rows = [r for r in (report.get("by_tool") or ()) if isinstance(r, dict)]
    model_rows = [r for r in (report.get("by_model") or ()) if isinstance(r, dict)]
    grade_label = _cache_grade_label(overall.get("grade"), zh)
    lines = [f"{tr('Prompt Cache ROI Scorecard', '提示词缓存 ROI 评分卡')} [{grade_label}]"]
    if demo:
        lines.append(tr("Demo - synthetic data", "演示 · 合成数据"))
    if isinstance(window, dict) and window.get("since") and window.get("until"):
        suffix = f" ({period})" if period else ""
        lines.append(f"{tr('Window', '统计窗口')}: {window['since']} .. {window['until']}{suffix}")

    total_records = int(report.get("total_records") or 0)
    cacheable = int(overall.get("cacheable_tokens") or 0)
    cache_write = int(overall.get("cache_write_tokens") or 0)
    if total_records == 0 and cacheable == 0 and cache_write == 0 and not tool_rows and not model_rows:
        lines.append(tr("No cache usage data available to score.", "暂无可用于评分的缓存使用数据。"))
    else:
        hit_txt = _md_cache_pct(overall.get("cache_hit_pct"), fallback=dash)
        ratio_txt = _md_cache_ratio(overall.get("write_amortization_ratio"), fallback=dash)
        net_val = overall.get("net_savings_usd")
        net_txt = tr("unpriced", "未定价") if net_val is None else _md_cache_usd(net_val, fallback=dash)
        roi_val = overall.get("net_roi_pct")
        parts = [
            f"{tr('Hit rate', '命中率')}: {hit_txt}",
            f"{tr('Write ratio', '写回读比')}: {ratio_txt}",
            f"{tr('Net saved', '净省金额')}: {net_txt}",
        ]
        if roi_val is not None:
            parts.append(f"{tr('Net ROI', '净 ROI')}: {roi_val:.1f}%")
        lines.append((" | " if not zh else " · ").join(parts))

        unpriced_records = int(report.get("unpriced_records") or 0)
        unpriced_tokens = int(report.get("unpriced_tokens") or 0)
        if not report.get("complete") or unpriced_records > 0 or unpriced_tokens > 0 or net_val is None:
            if unpriced_records > 0 or unpriced_tokens > 0:
                lines.append(tr(
                    f"Incomplete pricing: {unpriced_records:,} record(s), {unpriced_tokens:,} token(s) excluded from USD.",
                    f"定价提示：{unpriced_records:,} 条记录、{unpriced_tokens:,} 个 token 未完整定价，未计入金额指标。",
                ))
            else:
                lines.append(tr(
                    "Incomplete pricing: USD metrics unavailable.",
                    "定价提示：费率不完整，金额指标暂不可用。",
                ))

        def _append_section(title, rows, key):
            if not rows:
                return
            lines.append("")
            lines.append(title)
            for row in rows[:max_rows]:
                name = _clean_term_label(row.get(key), fallback=dash)
                r_hit = _md_cache_pct(row.get("cache_hit_pct"), fallback=dash)
                r_ratio = _md_cache_ratio(row.get("write_amortization_ratio"), fallback=dash)
                r_net_val = row.get("net_savings_usd")
                r_net = tr("unpriced", "未定价") if r_net_val is None else _md_cache_usd(r_net_val, fallback=dash)
                r_grade = _cache_grade_label(row.get("grade"), zh)
                lines.append(f"  {name}  {r_hit}  {r_ratio}  {r_net}  [{r_grade}]")

        _append_section(tr("By Tool:", "按工具："), tool_rows, "tool")
        _append_section(tr("By Model:", "按模型："), model_rows, "model")

    output = "\n".join(lines)
    if not zh:
        output = output.encode("ascii", errors="replace").decode("ascii")
    return output


def _format(report, zh):
    def tr(english, chinese):
        return chinese if zh else english

    cur, prev = (report["windows"][k] for k in ("current", "previous"))
    costs = report["metrics"]["cost_usd"]
    head = tr("Partial estimate", "部分估算") if report["partial"] else tr("Estimated cost", "估算费用")
    if report.get("demo"):
        yield tr("Demo · synthetic data", "演示 · 合成数据")
    yield f"{cur['since']} – {cur['until']}  vs  {prev['since']} – {prev['until']}"
    def amount(key):
        totals = report["metrics"]
        if (not totals["requests"][key] or
                totals["unpriced_tokens"][key] >= totals["total_tokens"][key]):
            return "—"
        return f"${costs[key]:,.4f}"
    yield f"{head}  {amount('current')}  ·  {tr('Previous', '上期')}  {amount('previous')}"
    if report["partial"]:
        yield tr("Increases include only fully priced tools and models.",
                 "只比较两期单价都完整的工具和模型。")
    for row in report["findings"]:
        code = row["code"]
        if code == "unpriced":
            yield tr("Excluded unpriced tokens (current / previous)", "未定价用量已排除（本期 / 上期）") + (
                f"  {row['current']:,} / {row['previous']:,} tokens")
        elif code == "insufficient_data":
            yield tr("Missing usage in one or both periods. No comparison.",
                     "至少一个时段没有用量记录，暂不比较。")
        elif code == "cache_drop":
            yield tr(f"Cache hit rate fell {row['points']:.1f} percentage points.",
                     f"缓存命中率下降 {row['points']:.1f} 个百分点。")
        elif code in ("source_increase", "model_increase"):
            label = tr("Tool", "工具") if code == "source_increase" else tr("Model", "模型")
            yield f"{label}  {row['name']}  +${row['usd']:,.4f}"
    if not report["findings"]:
        yield tr("No notable changes detected.", "未发现明显变化。")
    if sum(f["code"].endswith("_increase") for f in report["findings"]) > 1:
        yield tr("Tool and model changes overlap. Do not add them together.",
                 "工具和模型是同一用量的两个视角，增量不能相加。")
    yield tr("Try", "试算") + f"  tokens compare --period {report['period']}" + (" --demo" if report.get("demo") else "")


def _safe_print(text, *, file=None):
    stream = sys.stdout if file is None else file
    try:
        stream.write(text + "\n")
    except UnicodeEncodeError:
        encoding = getattr(stream, "encoding", None) or "ascii"
        safe = text.encode(encoding, errors="replace").decode(encoding, errors="replace")
        stream.write(safe + "\n")


def run_cli(raw_argv, *, records_loader=None, today=None):
    from . import readers, sources

    parser = argparse.ArgumentParser(prog="tokens audit", description=__doc__)
    parser.add_argument("command", choices=["audit"], help=argparse.SUPPRESS)
    parser.add_argument("--period", choices=diff_cli.PERIOD_DAYS, default="week")
    parser.add_argument("--lang", choices=("zh", "en"), default="en")
    parser.add_argument("--source", choices=sorted(sources.NAMES))
    parser.add_argument("--timezone")
    for flag in ("demo", "json", "anonymize", "cache-roi", "markdown", "no-cache"):
        parser.add_argument("--" + flag, action="store_true")
    try:
        args = parser.parse_args(raw_argv)
    except SystemExit as exc:
        return exc.code
    zh = args.lang == "zh"
    if args.json and args.markdown:
        _safe_print(
            "--json 和 --markdown 不能同时使用" if zh else "--json and --markdown cannot be used together",
            file=sys.stderr,
        )
        return 2
    if args.markdown and not args.cache_roi:
        _safe_print(
            "--markdown 需要与 --cache-roi 联用" if zh else "--markdown requires --cache-roi",
            file=sys.stderr,
        )
        return 2
    try:
        tz, _ = diff_cli._resolve_tz(args.timezone)
    except ValueError:
        _safe_print("时区无效" if zh else "Invalid timezone", file=sys.stderr)
        return 2
    today = today or datetime.now(tz).date()
    selected = [args.source] if args.source else None
    if args.demo:
        records = (
            _demo_cache_roi(today, tz, sources=selected)
            if args.cache_roi
            else _demo(today, args.period, tz, sources=selected)
        )
    elif records_loader is not None:
        records = records_loader()
    else:
        try:
            active, *_ = sources.resolve(selected or config.DEFAULT_SOURCES)
            records = readers.read_all(sources=active, use_cache=False)
        except readers.CollectionIncompleteError:
            _safe_print("用量读取不完整" if zh else "Incomplete usage records", file=sys.stderr)
            return 1
    if args.cache_roi:
        from . import outcomes

        period_records, cur_window = _filter_period_records(
            records, period=args.period, sources=selected, today=today, tz=tz,
        )
        rates_table = (
            outcomes._builtin_reference_rates()
            if args.demo
            else outcomes._reference_rates()
        )
        roi_report = analyze_cache_efficiency(
            period_records, rates_table=rates_table, anonymize=args.anonymize,
        )
        if args.json:
            enc = (getattr(sys.stdout, "encoding", None) or "utf-8").lower().replace("_", "-")
            _safe_print(
                json.dumps(
                    roi_report,
                    ensure_ascii=(enc not in ("utf-8", "utf8")),
                    indent=2,
                    allow_nan=False,
                )
            )
        elif args.markdown:
            _safe_print(render_cache_efficiency_markdown(roi_report, lang=args.lang))
        else:
            _safe_print(
                _format_cache_roi(
                    roi_report, zh, demo=args.demo, window=cur_window, period=args.period,
                )
            )
        return 0
    report = build_audit(records, period=args.period, today=today, sources=selected,
                         tz_name=args.timezone, anonymize=args.anonymize, demo=args.demo)
    report["demo"] = args.demo
    if args.json:
        enc = (getattr(sys.stdout, "encoding", None) or "utf-8").lower().replace("_", "-")
        _safe_print(json.dumps(report, ensure_ascii=(enc not in ("utf-8", "utf8")), indent=2))
    else:
        _safe_print("\n".join(_format(report, zh)))
    return 0
