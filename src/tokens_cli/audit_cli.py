"""Explain changes in local token spending using the same windows as tokens diff."""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta
import json
import sys

from . import config, diff_cli
from .audit_core import findings_for


def build_audit(records, *, period="week", sources=None, today=None, tz_name=None, anonymize=False):
    diff = diff_cli.build_diff(records, period=period, sources=sources, today=today,
                               tz_name=tz_name, anonymize=anonymize)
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


def _demo(today, period, tz):
    from .compare_cli import _demo_records

    days = diff_cli.PERIOD_DAYS[period]
    current = _demo_records(today, tz)
    previous = _demo_records(today - timedelta(days=days), tz)
    # Keep the two synthetic samples disjoint even for a single-day window.
    return [current[0], current[0].copy(), previous[0]]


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
    for flag in ("demo", "json", "anonymize"):
        parser.add_argument("--" + flag, action="store_true")
    try:
        args = parser.parse_args(raw_argv)
    except SystemExit as exc:
        return exc.code
    try:
        tz, _ = diff_cli._resolve_tz(args.timezone)
    except ValueError:
        _safe_print("时区无效" if args.lang == "zh" else "Invalid timezone", file=sys.stderr)
        return 2
    today = today or datetime.now(tz).date()
    selected = [args.source] if args.source else None
    if args.demo:
        records = _demo(today, args.period, tz)
    elif records_loader is not None:
        records = records_loader()
    else:
        try:
            active, *_ = sources.resolve(selected or config.DEFAULT_SOURCES)
            records = readers.read_all(sources=active, use_cache=False)
        except readers.CollectionIncompleteError:
            _safe_print("用量读取不完整" if args.lang == "zh" else "Incomplete usage records", file=sys.stderr)
            return 1
    report = build_audit(records, period=args.period, today=today, sources=selected,
                         tz_name=args.timezone, anonymize=args.anonymize)
    report["demo"] = args.demo
    if args.json:
        enc = (getattr(sys.stdout, "encoding", None) or "utf-8").lower().replace("_", "-")
        _safe_print(json.dumps(report, ensure_ascii=(enc not in ("utf-8", "utf8")), indent=2))
    else:
        _safe_print("\n".join(_format(report, args.lang == "zh")))
    return 0
