"""Environment diagnostics without reading log contents.

`collect` stays content-free. `collect_models`, used only by
`tokens doctor --models`, reuses the normal reader/cache path to explain how
each Claude request name was attributed to a model and to summarize OpenCode
records without exposing message bodies.

`collect_pricing_coverage` reuses the same aggregated reader path and asks
`outcomes._reference_rates` / `outcomes._model_rates` whether each record can
be priced, so the doctor report and the cost ledger can never disagree about
what is unpriced.  It never sees message bodies: only source, model, date and
token totals leave the reader.
"""
import os
import shutil
import sqlite3
import unicodedata
from datetime import datetime, timedelta

from . import alerts, aggregate, config, outcomes, readers, sources as source_registry

BASIS_HEX_ALIAS = "hex_alias"
BASIS_LOGGED = "logged"
BASIS_NATIVE_DIRECT = "native_direct"
BASIS_ROUTER_RULE = "router_rule"
BASIS_OPENCODE_LOGGED = "opencode_logged"

# OpenCode records have no request_model; the request column stays explicit.
OPENCODE_REQUEST = "-"
_MODEL_SOURCES = ("claude", "opencode")

# Pricing coverage looks back over a fixed inclusive window (today + 29 days),
# the same convention day mode uses, and never enumerates every model.
PRICING_WINDOW_DAYS = 30
PRICING_TOP_MODELS = 10
REASON_UNKNOWN_MODEL = "unknown_model"
REASON_MISSING_RATE = "missing_component"
REASON_UNVERIFIABLE = "unverifiable_billing"


def _active_root(source, roots):
    """Primary root to display: prefer an existing readable root, then existing."""
    check = os.path.isfile if source.root_kind == "file" else os.path.isdir
    first_existing = None
    for candidate in roots:
        if not check(candidate):
            continue
        if os.access(candidate, os.R_OK):
            return candidate
        if first_existing is None:
            first_existing = candidate
    return first_existing if first_existing is not None else source.root()


def collect(sources=None):
    selected = list(sources) if sources is not None else list(readers.SOURCES)
    source_rows = []
    for source in selected:
        files_fn, _ = readers.SOURCES[source]
        entry = source_registry.BY_NAME[source]
        error = None
        try:
            files = files_fn()
        except readers.CollectionIncompleteError as exc:
            files, error = [], exc.reason
        except OSError:
            files, error = [], "discovery_failed"
        readable = sum(os.path.isfile(path) and os.access(path, os.R_OK) for path in files)
        exists, _source_readable, source_roots = source_registry.source_presence(entry)
        root = _active_root(entry, source_roots)
        source_rows.append({
            "source": source,
            "root": root,
            "roots": list(source_roots),
            "exists": exists,
            "files": len(files),
            "readable": readable,
            **({"error": error} if error else {}),
            **({"archive_exists": os.path.isdir(config.CODEX_ARCHIVED_SESSIONS),
                "compressed_files": sum(path.endswith(".zst") for path in files),
                "decompressor_available": bool(shutil.which("zstd"))}
               if source == "codex" else {}),
        })
    return {
        "timezone": config.timezone_name(),
        "output": config.OUT_DIR,
        "output_parent_writable": _parent_writable(config.OUT_DIR),
        "cache": config.CACHE_FILE,
        "cache_parent_writable": _parent_writable(config.CACHE_FILE),
        "alerts": alerts.doctor_status(),
        "sources": source_rows,
        "discovery": _discovery_rows(),
    }


def _discovery_rows():
    rows = []
    for source in source_registry.SOURCES:
        exists, readable, roots = source_registry.source_presence(source)
        root = _active_root(source, roots)
        files = 0
        if exists:
            try:
                files = len(source.files())
            except (readers.CollectionIncompleteError, OSError):
                files = 0
        rows.append({
            "source": source.name,
            "label": source.label,
            "root": root,
            "roots": list(roots),
            "exists": exists,
            "readable": readable,
            "files": files,
        })
    return rows


def collect_models(sources=None, since=None, until=None, use_cache=True):
    """Group model attribution for Claude and, when enabled, OpenCode.

    Uses the normal reader entry point so the existing cache, completeness
    checks, and timezone semantics apply. Only aggregated fields are returned;
    cwd, session ids, message bodies, and project labels never leave the
    reader. The default selection stays Claude-only.
    """
    selected = (list(sources) if sources is not None
                else [source.name for source in source_registry.SOURCES])
    enabled = {source: source in selected for source in _MODEL_SOURCES}
    records = readers.read_all(sources=selected, use_cache=use_cache) if selected else []

    claude = ([record for record in records
               if isinstance(record, dict) and record.get("source") == "claude"]
              if enabled["claude"] else [])
    opencode = ([record for record in records
                 if isinstance(record, dict) and record.get("source") == "opencode"]
                if enabled["opencode"] else [])
    opencode_produced = len(opencode)
    if since or until:
        claude = aggregate.filter_range(claude, since=since, until=until)
        opencode = aggregate.filter_range(opencode, since=since, until=until)

    groups = {}
    for record in claude:
        model = record.get("model")
        request = record.get("request_model", model)
        day = record.get("date")
        if not isinstance(request, str) or not isinstance(model, str) or not isinstance(day, str):
            continue
        _add_group(groups, "claude", request, model, day,
                   record.get("total", 0), _basis(request, model))
    for record in opencode:
        model = record.get("model")
        day = record.get("date")
        if not isinstance(model, str) or not isinstance(day, str):
            continue
        _add_group(groups, "opencode", OPENCODE_REQUEST, model, day,
                   record.get("total", 0), BASIS_OPENCODE_LOGGED)

    source_rank = {source: index for index, source in enumerate(_MODEL_SOURCES)}
    rows = sorted(groups.values(),
                  key=lambda row: (source_rank.get(row["source"], len(source_rank)),
                                   -row["tokens"], row["model"], row["request"]))

    source_totals = {}
    for source in _MODEL_SOURCES:
        if not enabled[source]:
            continue
        source_rows = [row for row in rows if row["source"] == source]
        source_totals[source] = {
            "groups": len(source_rows),
            "records": sum(row["records"] for row in source_rows),
            "tokens": sum(row["tokens"] for row in source_rows),
        }

    report = {
        "timezone": config.timezone_name(),
        "since": since,
        "until": until,
        "sources": selected,
        "router": {
            "path": config.CCR_ROUTER_FILE,
            "exists": os.path.isfile(config.CCR_ROUTER_FILE),
            "rules": [[needle, backend] for needle, backend in readers._ccr_rules()],
        },
        "totals": {
            "groups": len(rows),
            "records": sum(row["records"] for row in rows),
            "tokens": sum(row["tokens"] for row in rows),
        },
        "source_totals": source_totals,
        "groups": rows,
    }
    if enabled["opencode"]:
        report["opencode_health"] = _opencode_health(config.OPENCODE_DB, opencode_produced)
    return report


def collect_pricing_coverage(sources=None, days=PRICING_WINDOW_DAYS,
                             use_cache=True, now=None):
    """Price coverage for the last ``days`` days, in the user's timezone.

    Uses the normal reader entry point (aggregated records only) and the same
    price table and per-record decision as the cost ledger, so "unpriced" here
    means exactly what it means on the dashboard and in `tokens outcomes`.
    """
    selected = (list(sources) if sources is not None
                else [source.name for source in source_registry.SOURCES])
    records = readers.read_all(sources=selected, use_cache=use_cache) if selected else []
    today = (now or datetime.now(config.TZ)).date()
    since = (today - timedelta(days=max(1, days) - 1)).isoformat()
    until = today.isoformat()
    rates_table = outcomes._reference_rates()

    per_source = {}
    unpriced_models = {}
    for record in records:
        if not isinstance(record, dict):
            continue
        source, day = record.get("source"), record.get("date")
        if not isinstance(source, str) or not isinstance(day, str):
            continue
        if day < since or day > until:
            continue
        total = record.get("total")
        if isinstance(total, bool) or not isinstance(total, int) or total < 0:
            continue
        bucket = per_source.get(source)
        if bucket is None:
            bucket = per_source[source] = {
                "source": source,
                "label": _source_label(source),
                "tokens": 0, "priced_tokens": 0, "unpriced_tokens": 0,
                "calls": 0, "unpriced_calls": 0,
            }
        bucket["tokens"] += total
        bucket["calls"] += 1
        _parts, rates = outcomes._model_rates(record, rates_table)
        if rates is not None:
            bucket["priced_tokens"] += total
            continue
        bucket["unpriced_tokens"] += total
        bucket["unpriced_calls"] += 1
        model = record.get("model")
        model = model if isinstance(model, str) and model else "unknown"
        reason, missing = _pricing_reason(record, rates_table)
        entry = unpriced_models.setdefault((source, model), {
            "source": source,
            "label": bucket["label"],
            "model": model,
            "calls": 0,
            "tokens": 0,
            "first": day,
            "last": day,
            "reason": reason,
            "missing_rates": list(missing),
        })
        entry["calls"] += 1
        entry["tokens"] += total
        entry["first"] = min(entry["first"], day)
        entry["last"] = max(entry["last"], day)
        if reason != REASON_MISSING_RATE:
            entry["missing_rates"] = []
        elif not entry["missing_rates"]:
            entry["missing_rates"] = list(missing)

    source_rows = []
    for source in selected:
        row = per_source.get(source)
        if row is None:
            continue
        row["priced_ratio"] = (row["priced_tokens"] / row["tokens"]) if row["tokens"] else 1.0
        source_rows.append(row)
    source_rows.sort(key=lambda row: (-row["tokens"], row["source"]))

    ranked = sorted(unpriced_models.values(),
                    key=lambda row: (-row["tokens"], row["source"], row["model"]))
    totals = {
        "tokens": sum(row["tokens"] for row in source_rows),
        "priced_tokens": sum(row["priced_tokens"] for row in source_rows),
        "unpriced_tokens": sum(row["unpriced_tokens"] for row in source_rows),
        "calls": sum(row["calls"] for row in source_rows),
        "unpriced_calls": sum(row["unpriced_calls"] for row in source_rows),
    }
    totals["priced_ratio"] = (totals["priced_tokens"] / totals["tokens"]
                              if totals["tokens"] else 1.0)
    return {
        "days": days,
        "since": since,
        "until": until,
        "timezone": config.timezone_name(),
        "totals": totals,
        "sources": source_rows,
        "unpriced_model_count": len(ranked),
        "unpriced_models": ranked[:PRICING_TOP_MODELS],
    }


def _source_label(source):
    registered = source_registry.BY_NAME.get(source)
    return registered.label if registered is not None else source


def _pricing_reason(record, rates_table):
    """Why `_model_rates` refused this record: name, component, or evidence."""
    model = record.get("model")
    rates = rates_table.get(model) if isinstance(model, str) else None
    if rates is None:
        return REASON_UNKNOWN_MODEL, []
    parts, uncertain = readers.billing_view(record)
    if uncertain:
        return REASON_UNVERIFIABLE, []
    if len(rates) != len(parts):
        return REASON_UNKNOWN_MODEL, []
    missing = [name for name, part, rate in zip(readers.BILLING_COMPONENTS, parts, rates)
               if rate is None and part]
    if missing:
        return REASON_MISSING_RATE, missing
    # Rates cover every used component, so _model_rates would have priced it;
    # keep the fallback explicit instead of guessing.
    return REASON_UNVERIFIABLE, []


def _add_group(groups, source, request, model, day, total, basis):
    group = groups.get((source, request, model))
    if group is None:
        group = groups[(source, request, model)] = {
            "source": source,
            "request": request,
            "model": model,
            "basis": basis,
            "records": 0,
            "tokens": 0,
            "first": day,
            "last": day,
        }
    group["records"] += 1
    group["tokens"] += total
    group["first"] = min(group["first"], day)
    group["last"] = max(group["last"], day)


def _opencode_health(path, records):
    """Count assistant messages and skipped reasons through a read-only query.

    Only aggregate counts are returned. Message bodies are never selected, and
    missing/foreign databases become an explicit status instead of an error.
    """
    health = {
        "path": path,
        "exists": os.path.isfile(path),
        "status": "ok",
        "assistant_messages": 0,
        "invalid_json": 0,
        "no_tokens": 0,
        "records": records,
    }
    if not health["exists"]:
        health["status"] = "missing"
        return health
    connection = None
    try:
        connection = readers._opencode_connect(path)
        row = connection.execute(
            "SELECT COUNT(*), "
            "COALESCE(SUM(CASE WHEN json_valid(data)=0 THEN 1 ELSE 0 END),0), "
            "COALESCE(SUM(CASE WHEN json_valid(data) THEN "
            "CASE WHEN json_type(data,'$.tokens') IS NOT 'object' THEN 1 ELSE 0 END "
            "ELSE 0 END),0) "
            "FROM session_message WHERE type='assistant'"
        ).fetchone()
    except sqlite3.Error as exc:
        message = str(exc).lower()
        if "no such table" in message:
            health["status"] = "missing_table"
        elif "not a database" in message or "encrypted" in message:
            health["status"] = "invalid_database"
        else:
            health["status"] = "unreadable"
        return health
    finally:
        if connection is not None:
            connection.close()
    health["assistant_messages"], health["invalid_json"], health["no_tokens"] = row
    return health


def _basis(request, model):
    """Explain one attribution using the reader's actual precedence."""
    if readers._CCR_HEX_ALIAS_RE.fullmatch(request):
        return BASIS_HEX_ALIAS
    if request == model:
        return BASIS_LOGGED
    if model == readers._native_model_identity(request):
        return BASIS_NATIVE_DIRECT
    return BASIS_ROUTER_RULE


_MODELS_TEXT = {
    "en": {
        "timezone": "Timezone",
        "window": "Window",
        "all_dates": "all dates",
        "router": "Router",
        "rules": "{n} rules",
        "not_found": "not found; no routing rules applied",
        "request": "request → model",
        "basis": "basis",
        "records": "records",
        "tokens": "tokens",
        "span": "first..last",
        "summary": "{groups} groups, {records} records, {tokens} tokens",
        "empty": "No Claude records matched.",
        "empty_source": "No records matched for {source}.",
        "source_header": "{source}:",
        "source_labels": {"claude": "Claude", "opencode": "OpenCode"},
        "opencode_health": (
            "opencode: {messages:,} assistant messages → {records:,} records "
            "(skipped: {no_tokens:,} no tokens, {invalid_json:,} invalid json)"
        ),
        "opencode_missing": "opencode: database not found — {path}",
        "opencode_invalid_database": "opencode: not a SQLite database — {path}",
        "opencode_missing_table": "opencode: missing session_message table — {path}",
        "opencode_unreadable": "opencode: database unreadable — {path}",
    },
    "zh": {
        "timezone": "时区",
        "window": "日期范围",
        "all_dates": "全部日期",
        "router": "路由文件",
        "rules": "{n} 条规则",
        "not_found": "不存在；未应用任何路由规则",
        "request": "请求 → 归属",
        "basis": "依据",
        "records": "记录",
        "tokens": "token",
        "span": "首次..最近",
        "summary": "{groups} 组，{records} 条记录，{tokens} token",
        "empty": "没有匹配的 Claude 记录。",
        "empty_source": "{source} 没有匹配的记录。",
        "source_header": "{source}：",
        "source_labels": {"claude": "Claude", "opencode": "OpenCode"},
        "opencode_health": (
            "opencode：{messages:,} 条 assistant 消息 → {records:,} 条记录"
            "（跳过：{no_tokens:,} 条无 tokens，{invalid_json:,} 条非法 JSON）"
        ),
        "opencode_missing": "opencode：数据库不存在 — {path}",
        "opencode_invalid_database": "opencode：不是 SQLite 数据库 — {path}",
        "opencode_missing_table": "opencode：缺少 session_message 表 — {path}",
        "opencode_unreadable": "opencode：数据库无法读取 — {path}",
    },
}


def print_models(report, lang="en"):
    """Print the attribution table; columns stay obvious in either language."""
    text = _MODELS_TEXT.get(lang, _MODELS_TEXT["en"])
    print("tokens doctor --models")
    print(f"  {text['timezone']}: {report['timezone']}")
    print(f"  {text['window']}: {_window(report, text)}")
    router = report["router"]
    status = (text["rules"].format(n=len(router["rules"]))
              if router["exists"] else text["not_found"])
    print(f"  {text['router']}: {router['path']} ({status})")
    for needle, backend in router["rules"]:
        print(f"    {needle} → {backend}")

    source_totals = report.get("source_totals")
    if not isinstance(source_totals, dict) or not source_totals:
        # Backward-compatible fallback for reports collected before sources.
        source_totals = {"claude": report["totals"]}
    blocks = [source for source in _MODEL_SOURCES if source in source_totals]

    if blocks == ["claude"]:
        # Keep the original single-source layout unchanged.
        print()
        _print_table(report["groups"], text, text["empty"])
        print()
        print("  " + _summary_line(report["totals"], text))
    else:
        for source in blocks:
            label = text["source_labels"].get(source, source)
            rows = [row for row in report["groups"] if row.get("source") == source]
            print()
            print(f"  {text['source_header'].format(source=label)}")
            _print_table(rows, text, text["empty_source"].format(source=label))
            print("  " + _summary_line(source_totals[source], text))
        health = report.get("opencode_health")
        if health is not None:
            print()
            print("  " + _opencode_health_line(health, text))


def _print_table(rows, text, empty_message):
    if not rows:
        print(f"  {empty_message}")
        return
    labels = [f"{row['request']} → {row['model']}" for row in rows]
    request_width = max([_display_width(text["request"])]
                        + [_display_width(label) for label in labels])
    basis_width = max([_display_width(text["basis"])]
                      + [_display_width(row["basis"]) for row in rows])
    records_width = max(_display_width(text["records"]),
                        len(str(max(row["records"] for row in rows))))
    tokens_width = max(_display_width(text["tokens"]),
                       len(str(max(row["tokens"] for row in rows))))
    print(f"  {_pad(text['request'], request_width)}  "
          f"{_pad(text['basis'], basis_width)}  "
          f"{_rpad(text['records'], records_width)}  "
          f"{_rpad(text['tokens'], tokens_width)}  {text['span']}")
    for label, row in zip(labels, rows):
        print(f"  {_pad(label, request_width)}  "
              f"{_pad(row['basis'], basis_width)}  "
              f"{row['records']:>{records_width}}  "
              f"{row['tokens']:>{tokens_width}}  "
              f"{row['first']}..{row['last']}")


def _summary_line(totals, text):
    return text["summary"].format(
        groups=totals["groups"], records=totals["records"],
        tokens=f"{totals['tokens']:,}")


def _opencode_health_line(health, text):
    status = health.get("status")
    if status == "ok":
        return text["opencode_health"].format(
            messages=health["assistant_messages"],
            records=health["records"],
            no_tokens=health["no_tokens"],
            invalid_json=health["invalid_json"],
        )
    key = {
        "missing": "opencode_missing",
        "invalid_database": "opencode_invalid_database",
        "missing_table": "opencode_missing_table",
    }.get(status, "opencode_unreadable")
    return text[key].format(path=health["path"])


def _window(report, text):
    if report["since"] and report["until"]:
        return f"{report['since']}..{report['until']}"
    if report["since"]:
        return f"{report['since']}.."
    if report["until"]:
        return f"..{report['until']}"
    return text["all_dates"]


def _display_width(value):
    return sum(2 if unicodedata.east_asian_width(char) in "WF" else 1 for char in value)


def _pad(value, width):
    return value + " " * max(0, width - _display_width(value))


def _rpad(value, width):
    return " " * max(0, width - _display_width(value)) + value


def _parent_writable(path):
    parent = os.path.abspath(os.path.dirname(path))
    probe = parent
    while not os.path.exists(probe):
        next_probe = os.path.dirname(probe)
        if next_probe == probe:
            return False
        probe = next_probe
    return os.path.isdir(probe) and os.access(probe, os.W_OK)


_COMPONENT_LABELS = {
    "en": {"input": "input", "output": "output", "cache_read": "cache read",
           "cache_write": "cache write", "thoughts": "reasoning"},
    "zh": {"input": "输入", "output": "输出", "cache_read": "缓存读",
           "cache_write": "缓存写", "thoughts": "推理"},
}

_PRICING_TEXT = {
    "en": {
        "title": "Pricing coverage (last {days} days, {since}..{until})",
        "source": "source", "tokens": "tokens", "priced": "priced",
        "unpriced": "unpriced", "share": "priced share",
        "top": "Unpriced models (top {limit} by tokens):",
        "model": "model", "calls": "calls", "span": "first..last",
        "all_priced": "all priced",
        "no_usage": "no usage in this window",
        "reason_unknown_model": "name not in the price table",
        "reason_missing_component": "price table has no rate for: {parts}",
        "reason_unverifiable_billing": "usage evidence is incomplete; cannot price",
        "tip_prices": "Set your own rates in the dashboard under Cost ledger → Set unit prices.",
        "tip_report": "When reporting to the project, the model name alone is enough.",
        "more": "… and {n} more unpriced models",
    },
    "zh": {
        "title": "定价覆盖（最近 {days} 天，{since}..{until}）",
        "source": "来源", "tokens": "token", "priced": "已定价",
        "unpriced": "待定价", "share": "已定价占比",
        "top": "待定价模型（按 token 前 {limit} 个）：",
        "model": "模型", "calls": "次调用", "span": "首次..末次",
        "all_priced": "全部已定价",
        "no_usage": "该窗口内没有用量",
        "reason_unknown_model": "名字不在价格表",
        "reason_missing_component": "价格表缺分量：{parts}",
        "reason_unverifiable_billing": "用量证据不完整，无法定价",
        "tip_prices": "可以在看板「费用账本 → 设置单价」里自己填价。",
        "tip_report": "报给项目时，只需要提供模型名。",
        "more": "…另有 {n} 个待定价模型未列出",
    },
}


def print_pricing_coverage(coverage, lang="en"):
    """Print the pricing coverage section; one line when everything is priced."""
    text = _PRICING_TEXT.get(lang, _PRICING_TEXT["en"])
    header = text["title"].format(days=coverage["days"], since=coverage["since"],
                                  until=coverage["until"])
    totals = coverage["totals"]
    print()
    if not totals["tokens"]:
        print(f"  {header}: {text['no_usage']}")
        return
    if coverage["unpriced_model_count"] == 0:
        print(f"  {header}: {text['all_priced']}")
        return
    print(f"  {header}:")
    rows = coverage["sources"]
    source_width = max([_display_width(text["source"])]
                       + [_display_width(row["label"]) for row in rows])
    number_widths = [
        max(_display_width(text["tokens"]),
            max(len(f"{row['tokens']:,}") for row in rows)),
        max(_display_width(text["priced"]),
            max(len(f"{row['priced_tokens']:,}") for row in rows)),
        max(_display_width(text["unpriced"]),
            max(len(f"{row['unpriced_tokens']:,}") for row in rows)),
        max(_display_width(text["share"]), len("100.0%")),
    ]
    print(f"    {_pad(text['source'], source_width)}  "
          f"{_rpad(text['tokens'], number_widths[0])}  "
          f"{_rpad(text['priced'], number_widths[1])}  "
          f"{_rpad(text['unpriced'], number_widths[2])}  "
          f"{_rpad(text['share'], number_widths[3])}")
    for row in rows:
        print(f"    {_pad(row['label'], source_width)}  "
              f"{row['tokens']:>{number_widths[0]},}  "
              f"{row['priced_tokens']:>{number_widths[1]},}  "
              f"{row['unpriced_tokens']:>{number_widths[2]},}  "
              f"{row['priced_ratio'] * 100:>{number_widths[3] - 1}.1f}%")
    models = coverage["unpriced_models"]
    print()
    print("  " + text["top"].format(limit=PRICING_TOP_MODELS))
    label_width = max([_display_width(text["source"])]
                      + [_display_width(row["label"]) for row in models])
    model_width = max([_display_width(text["model"])]
                      + [_display_width(row["model"]) for row in models])
    calls_width = max([_display_width(text["calls"])]
                      + [len(str(row["calls"])) for row in models])
    tokens_width = max([_display_width(text["tokens"])]
                       + [len(f"{row['tokens']:,}") for row in models])
    for row in models:
        reason = text["reason_" + row["reason"]]
        if row["reason"] == REASON_MISSING_RATE and row["missing_rates"]:
            parts = ", ".join(_COMPONENT_LABELS.get(lang, _COMPONENT_LABELS["en"])
                              .get(name, name) for name in row["missing_rates"])
            reason = reason.format(parts=parts)
        print(f"    {_pad(row['label'], label_width)}  "
              f"{_pad(row['model'], model_width)}  "
              f"{row['calls']:>{calls_width}} {text['calls']}  "
              f"{row['tokens']:>{tokens_width},} {text['tokens']}  "
              f"{row['first']}..{row['last']}  {reason}")
    hidden = coverage["unpriced_model_count"] - len(models)
    if hidden > 0:
        print("    " + text["more"].format(n=hidden))
    print()
    print("  " + text["tip_prices"])
    print("  " + text["tip_report"])


def print_report(report, coverage=None, lang="en"):
    print("tokens doctor")
    print(f"  Timezone: {report['timezone']}")
    print(f"  Output:   {report['output']} ({_status(report['output_parent_writable'])})")
    print(f"  Cache:    {report['cache']} ({_status(report['cache_parent_writable'])})")
    roots = config.project_roots()
    print(f"  Project roots: {os.pathsep.join(roots) if roots else '(none)'}")
    alert_state = report.get("alerts") or alerts.doctor_status()
    if alert_state.get("enabled"):
        threshold = (f"${alert_state['absolute_usd']:,.2f}"
                     if alert_state.get("absolute_usd") is not None else "off")
        print(f"  Alerts:   on (absolute {threshold}; "
              f"P99 x{alert_state['p99_multiplier']} over {alert_state['baseline_days']}d, "
              f"minimum ${alert_state['minimum_usd']:,.2f})")
    else:
        print("  Alerts:   off (set TOKENS_ALERTS=1 to enable)")
    print("  Sources:")
    for row in report["sources"]:
        if row.get("error"):
            status = "incomplete discovery (" + row["error"] + ")"
        elif not row["exists"] and not row.get("archive_exists"):
            status = "not found"
        elif not row["files"]:
            status = "no log files"
        else:
            status = f"{row['readable']}/{row['files']} readable files"
        print(f"    {row['source']:<7} {status} — {row['root']}")
        if row["source"] == "codex":
            support = "available" if row["decompressor_available"] else "unavailable"
            print(f"            {row['compressed_files']} compressed archives; zstd {support}")
    print("  Source discovery:")
    for row in report.get("discovery", []):
        state = "found" if row["exists"] else "not found"
        if row["exists"] and not row["readable"]:
            state = "unreadable"
        print(f"    {row['label']:<12} {state:<9} {row['root']} ({row['files']} candidates)")
    if coverage is not None:
        print_pricing_coverage(coverage, lang=lang)


def _status(ok):
    return "writable" if ok else "not writable"
