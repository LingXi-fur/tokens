"""CSV, JSON, JSONL, and Markdown export for local token usage, costs, and sessions.

Aligns column names, currency, pending-pricing semantics, and CSV injection
protection with the dashboard exports in ``dashboard_assets/dashboard.js`` and
reuses the existing Python pricing helpers (``outcomes._reference_rates``,
``tasks._price``) and anonymization helpers (``dashboard_payload._ReportAliases``).
"""
from __future__ import annotations

from collections import defaultdict
from decimal import Decimal
import json
import os
import re
import sys
import tempfile

from . import aggregate, dashboard_payload, outcomes, readers, tasks

EXPORT_SCHEMA = 1
KINDS = ("daily", "cost", "sessions")
DEFAULT_KIND = "daily"
FORMATS = ("csv", "json", "jsonl", "md")
CURRENCY = "USD"
COST_PARTS = dashboard_payload.COST_COMPONENTS
SOURCE_LABELS = dashboard_payload.SOURCE_LABELS

# Exact 1:1 match with COST_CSV_COLUMNS in dashboard_assets/dashboard.js.
COST_COLUMNS = (
    "row_type",
    "granularity",
    "period",
    "source",
    "model",
    "source_label",
    "currency",
    "status",
    "input_tokens",
    "output_tokens",
    "cache_read_tokens",
    "cache_write_tokens",
    "thoughts_tokens",
    "input_rate",
    "output_rate",
    "cache_read_rate",
    "cache_write_rate",
    "thoughts_rate",
    "estimated_cost",
    "total_calls",
    "unknown_calls",
    "unknown_tokens",
    "invalid_rows",
    "total_incomplete",
    "full_estimate",
    "priced_subtotal",
)

# Aligned with exportDailyCSV (usage columns) + COST_CSV_COLUMNS (source/cost).
DAILY_COLUMNS = (
    "date",
    "source",
    "source_label",
    "model",
    "total_tokens",
    "recorded_calls",
    "input",
    "output",
    "cache_read",
    "cache_write",
    "thoughts",
    "component_coverage",
    "currency",
    "status",
    "estimated_cost",
)

SESSION_COLUMNS = (
    "session_id",
    "source",
    "source_label",
    "project",
    "project_path",
    "first_date",
    "last_date",
    "models",
    "total_tokens",
    "recorded_calls",
    "input_tokens",
    "output_tokens",
    "cache_read_tokens",
    "cache_write_tokens",
    "thoughts_tokens",
    "currency",
    "status",
    "estimated_cost",
)

COLUMNS_BY_KIND = {
    "daily": DAILY_COLUMNS,
    "cost": COST_COLUMNS,
    "sessions": SESSION_COLUMNS,
}

# Mirrors csvCell() in dashboard_assets/dashboard.js: prefix "'" before any
# formula leader (= + - @), even after leading ASCII/control/Unicode whitespace.
_FORMULA_PREFIX_RE = re.compile(
    r"^[ \t\r\n\x00-\x1f\x7f\u00a0\u1680\u2000-\u200f\u2028-\u202f\u205f\u3000\ufeff]*[=+\-@]"
)
_CSV_QUOTE_RE = re.compile(r'["\r\n,]')
_SESSION_ID_PREFIX_LEN = 8


def csv_cell(value):
    """Escape one CSV cell per RFC 4180 with spreadsheet formula protection."""
    if value is None:
        text = ""
    elif isinstance(value, bool):
        text = "true" if value else "false"
    else:
        # Python 3.9/3.10 CSV readers reject NUL. Normalize before checking
        # for a formula so removing a prefix cannot expose a formula leader.
        text = str(value).replace("\x00", "")
    if _FORMULA_PREFIX_RE.match(text):
        text = "'" + text
    if _CSV_QUOTE_RE.search(text):
        return '"' + text.replace('"', '""') + '"'
    return text


def _source_label(source):
    return SOURCE_LABELS.get(source, source or "")


def _format_rate(rate):
    if rate is None:
        return None
    return format(rate, "f")


def _format_exact_money(amount):
    """Exact decimal string matching CostCore.moneyExact (max 12 decimals)."""
    if amount is None:
        return None
    if amount <= 0:
        return "0"
    text = format(amount, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def _period_label(since, until):
    if since and until:
        return f"{since}..{until}"
    if since:
        return f"{since}.."
    if until:
        return f"..{until}"
    return "ALL"


def _safe_reported_total(record):
    raw_total = record.get("total")
    if isinstance(raw_total, bool) or not isinstance(raw_total, int) or raw_total < 0:
        return 0, True
    return raw_total, False


def _overflow_models(records, anonymize):
    if not anonymize:
        return set()
    model_registry, _ = dashboard_payload._model_registry(records)
    return {
        name for name, canonical in model_registry.items()
        if canonical == dashboard_payload.OTHER_MODEL
        and name != dashboard_payload.OTHER_MODEL
    }


def _resolve_model(record, anonymize, overflow_names):
    raw_model = dashboard_payload._record_model(record)
    if anonymize and (raw_model in overflow_names or raw_model == dashboard_payload.OTHER_MODEL):
        return dashboard_payload.OTHER_MODEL, True
    return raw_model, False


def _default_rates_table(anonymize):
    try:
        return outcomes._reference_rates(include_overrides=not anonymize)
    except TypeError:
        return outcomes._reference_rates()


def build_daily_rows(records, *, since=None, until=None, anonymize=False,
                     rates_table=None):
    """Aggregate records by (date, source, model) with 5-part tokens and cost."""
    records = tuple(records)
    overflow_names = _overflow_models(records, anonymize)
    filtered = aggregate.filter_range(records, since=since, until=until)
    if not filtered:
        return []

    rates_table = _default_rates_table(anonymize) if rates_table is None else rates_table
    buckets = {}

    for record in filtered:
        day = record["date"]
        source = record.get("source") or "unknown"
        model, hidden = _resolve_model(record, anonymize, overflow_names)
        reported, bad_total = _safe_reported_total(record)

        key = (day, source, model)
        bucket = buckets.get(key)
        if bucket is None:
            bucket = {
                "total_tokens": 0,
                "recorded_calls": 0,
                "trusted_calls": 0,
                "trusted_tokens": 0,
                "uncertain_calls": 0,
                "hidden": False,
                "parts": [0, 0, 0, 0, 0],
                "priced_calls": 0,
                "unpriced_calls": 0,
                "cost": Decimal(0),
            }
            buckets[key] = bucket

        bucket["total_tokens"] += reported
        bucket["recorded_calls"] += 1

        if hidden:
            bucket["hidden"] = True
            bucket["uncertain_calls"] += 1
            continue

        parts, uncertain = readers.billing_view(record)
        if uncertain or bad_total:
            bucket["uncertain_calls"] += 1
            continue

        bucket["trusted_calls"] += 1
        bucket["trusted_tokens"] += reported
        for idx, value in enumerate(parts):
            bucket["parts"][idx] += value

        price = tasks._price(record, rates_table)
        if price is None:
            bucket["unpriced_calls"] += 1
        else:
            bucket["priced_calls"] += 1
            bucket["cost"] += price

    rows = []
    # Sort date descending, then source ascending, then model ascending
    # (matches exportDailyCSV's newest-first ordering in dashboard.js).
    ordered_keys = sorted(buckets.keys(), key=lambda item: (item[1], item[2]))
    ordered_keys.sort(key=lambda item: item[0], reverse=True)

    for day, source, model in ordered_keys:
        bucket = buckets[(day, source, model)]
        trusted = bucket["trusted_calls"]
        uncertain = bucket["uncertain_calls"]
        hidden = bucket["hidden"]

        if trusted == 0:
            coverage = "unknown"
            part_values = [None, None, None, None, None]
        else:
            complete = (
                uncertain == 0
                and not hidden
                and bucket["trusted_tokens"] == bucket["total_tokens"]
                and trusted == bucket["recorded_calls"]
            )
            coverage = "complete" if complete else "partial"
            part_values = list(bucket["parts"])

        if hidden:
            status = "hidden"
            estimated_cost = None
        elif trusted == 0:
            status = "unknown"
            estimated_cost = None
        elif bucket["unpriced_calls"] > 0:
            status = "pending"
            estimated_cost = None
        elif uncertain > 0 or bucket["trusted_tokens"] != bucket["total_tokens"]:
            status = "partial"
            estimated_cost = _format_exact_money(bucket["cost"])
        else:
            status = "priced_reference"
            estimated_cost = _format_exact_money(bucket["cost"])

        rows.append({
            "date": day,
            "source": source,
            "source_label": _source_label(source),
            "model": model,
            "total_tokens": bucket["total_tokens"],
            "recorded_calls": bucket["recorded_calls"],
            "input": part_values[0],
            "output": part_values[1],
            "cache_read": part_values[2],
            "cache_write": part_values[3],
            "thoughts": part_values[4],
            "component_coverage": coverage,
            "currency": CURRENCY,
            "status": status,
            "estimated_cost": estimated_cost,
        })
    return rows


def build_cost_rows(records, *, since=None, until=None, anonymize=False,
                    rates_table=None):
    """Aggregate records by (source, model) matching dashboard.js exportCostCSV."""
    records = tuple(records)
    overflow_names = _overflow_models(records, anonymize)
    filtered = aggregate.filter_range(records, since=since, until=until)
    if not filtered:
        return []

    rates_table = _default_rates_table(anonymize) if rates_table is None else rates_table
    period = _period_label(since, until)
    granularity = "day"

    by_model = {}
    total_calls = 0
    total_tokens = 0
    unknown_calls = 0
    unknown_tokens = 0
    invalid_rows = 0
    total_incomplete = False

    for record in filtered:
        source = record.get("source") or "unknown"
        model, hidden = _resolve_model(record, anonymize, overflow_names)
        reported, bad_total = _safe_reported_total(record)
        if bad_total:
            total_incomplete = True

        total_calls += 1
        total_tokens += reported

        if hidden:
            unknown_calls += 1
            unknown_tokens += reported
            continue

        # Update unanimous bucket evidence before bad_total / uncertain early
        # continues so mixed buckets strictly match dashboard_payload.py.
        key = (source, model)
        bucket = by_model.get(key)
        if bucket is None:
            bucket = {
                "parts": [0, 0, 0, 0, 0],
                "calls": 0,
                "tokens": 0,
                "hidden": False,
                "record_hidden": bool(record.get("hidden")),
                "zen_free": (source == "opencode" and record.get("zen_free") is True),
                "hydrogen_reference": (
                    source == "antigravity"
                    and model == "gemini-4-hydrogen-tiered-high"
                    and record.get("hydrogen_reference") is True
                ),
                "neon_reference": (
                    source == "antigravity"
                    and model == "gemini-4-neon-s"
                    and record.get("neon_reference") is True
                ),
            }
            by_model[key] = bucket
        else:
            if record.get("hidden"):
                bucket["record_hidden"] = True
            if record.get("zen_free") is not True:
                bucket["zen_free"] = False
            if record.get("hydrogen_reference") is not True:
                bucket["hydrogen_reference"] = False
            if record.get("neon_reference") is not True:
                bucket["neon_reference"] = False

        if bad_total:
            unknown_calls += 1
            unknown_tokens += reported
            continue

        parts, uncertain = readers.billing_view(record)
        if uncertain:
            unknown_calls += 1
            unknown_tokens += reported
            continue

        for idx, value in enumerate(parts):
            bucket["parts"][idx] += value
        bucket["calls"] += 1
        bucket["tokens"] += reported

    entries = []
    million = Decimal(1_000_000)
    for (source, model), bucket in by_model.items():
        if not any(v > 0 for v in bucket["parts"]):
            continue
        hidden = bucket["hidden"]
        if hidden or bucket["record_hidden"]:
            rates = None
        else:
            bucket_record = {
                "source": source,
                "model": model,
                "hidden": False,
            }
            if bucket["zen_free"]:
                bucket_record["zen_free"] = True
            if bucket["hydrogen_reference"]:
                bucket_record["hydrogen_reference"] = True
            if bucket["neon_reference"]:
                bucket_record["neon_reference"] = True
            rates = outcomes._record_rates(bucket_record, rates_table)
        valid_rates = (
            not hidden
            and rates is not None
            and len(rates) == len(bucket["parts"])
        )
        full_priced = valid_rates and all(
            not (part and rate is None)
            for part, rate in zip(bucket["parts"], rates)
        )
        if full_priced:
            cost = sum(
                (
                    Decimal(part) * rate
                    for part, rate in zip(bucket["parts"], rates)
                    if rate is not None and part
                ),
                Decimal(0),
            ) / million
        else:
            cost = Decimal(0)
        if valid_rates:
            rate_texts = [_format_rate(rate) for rate in rates]
        else:
            rate_texts = [None, None, None, None, None]
        status = (
            "hidden" if hidden
            else ("priced_reference" if full_priced else "pending")
        )
        entries.append({
            "source": source,
            "model": model,
            "parts": bucket["parts"],
            "rate_texts": rate_texts,
            "full_priced": full_priced,
            "cost": cost,
            "status": status,
        })

    # Matches CostCore.compute sort: cost desc, token sum desc, model asc, source asc.
    entries.sort(
        key=lambda item: (
            -item["cost"],
            -sum(item["parts"]),
            item["model"],
            item["source"],
        )
    )

    subtotal = Decimal(0)
    priced_count = 0
    pending_count = 0
    for entry in entries:
        if entry["full_priced"]:
            subtotal += entry["cost"]
            priced_count += 1
        else:
            pending_count += 1

    any_priced = priced_count > 0
    full_estimate = (
        not total_incomplete
        and len(entries) > 0
        and pending_count == 0
        and unknown_calls == 0
        and unknown_tokens == 0
        and invalid_rows == 0
    )

    rows = []
    for entry in entries:
        rows.append({
            "row_type": "entry",
            "granularity": granularity,
            "period": period,
            "source": entry["source"],
            "model": entry["model"],
            "source_label": _source_label(entry["source"]),
            "currency": CURRENCY,
            "status": entry["status"],
            "input_tokens": entry["parts"][0],
            "output_tokens": entry["parts"][1],
            "cache_read_tokens": entry["parts"][2],
            "cache_write_tokens": entry["parts"][3],
            "thoughts_tokens": entry["parts"][4],
            "input_rate": entry["rate_texts"][0],
            "output_rate": entry["rate_texts"][1],
            "cache_read_rate": entry["rate_texts"][2],
            "cache_write_rate": entry["rate_texts"][3],
            "thoughts_rate": entry["rate_texts"][4],
            "estimated_cost": (
                _format_exact_money(entry["cost"]) if entry["full_priced"] else None
            ),
            "total_calls": None,
            "unknown_calls": None,
            "unknown_tokens": None,
            "invalid_rows": None,
            "total_incomplete": None,
            "full_estimate": None,
            "priced_subtotal": None,
        })

    rows.append({
        "row_type": "summary",
        "granularity": granularity,
        "period": period,
        "source": "",
        "model": "",
        "source_label": "",
        "currency": "",
        "status": "summary" if entries else "no_entries",
        "input_tokens": None,
        "output_tokens": None,
        "cache_read_tokens": None,
        "cache_write_tokens": None,
        "thoughts_tokens": None,
        "input_rate": None,
        "output_rate": None,
        "cache_read_rate": None,
        "cache_write_rate": None,
        "thoughts_rate": None,
        "estimated_cost": None,
        "total_calls": total_calls,
        "unknown_calls": unknown_calls,
        "unknown_tokens": unknown_tokens,
        "invalid_rows": invalid_rows,
        "total_incomplete": total_incomplete,
        "full_estimate": full_estimate,
        "priced_subtotal": _format_exact_money(subtotal) if any_priced else None,
    })
    return rows


def build_session_rows(records, *, since=None, until=None, anonymize=False,
                       aliases=None, rates_table=None):
    """Aggregate records by (source, session). Never reads conversation content."""
    records = tuple(records)
    overflow_names = _overflow_models(records, anonymize)
    filtered = aggregate.filter_range(records, since=since, until=until)
    if not filtered:
        return []

    rates_table = _default_rates_table(anonymize) if rates_table is None else rates_table
    if anonymize and aliases is None:
        aliases = dashboard_payload._ReportAliases()

    buckets = {}
    for record in filtered:
        raw_sid = record.get("session")
        if not isinstance(raw_sid, str) or not raw_sid:
            continue
        source = record.get("source") or "unknown"
        day = record["date"]
        model, hidden = _resolve_model(record, anonymize, overflow_names)
        reported, bad_total = _safe_reported_total(record)
        raw_cwd = record.get("cwd")

        key = (source, raw_sid)
        bucket = buckets.get(key)
        if bucket is None:
            bucket = {
                "first_date": day,
                "last_date": day,
                "models": defaultdict(int),
                "cwds": defaultdict(int),
                "total_tokens": 0,
                "recorded_calls": 0,
                "trusted_calls": 0,
                "trusted_tokens": 0,
                "uncertain_calls": 0,
                "hidden": False,
                "parts": [0, 0, 0, 0, 0],
                "priced_calls": 0,
                "unpriced_calls": 0,
                "cost": Decimal(0),
            }
            buckets[key] = bucket

        if day < bucket["first_date"]:
            bucket["first_date"] = day
        if day > bucket["last_date"]:
            bucket["last_date"] = day
        bucket["models"][model] += reported
        if isinstance(raw_cwd, str) and raw_cwd:
            bucket["cwds"][raw_cwd] += reported
        bucket["total_tokens"] += reported
        bucket["recorded_calls"] += 1

        if hidden:
            bucket["hidden"] = True
            bucket["uncertain_calls"] += 1
            continue

        parts, uncertain = readers.billing_view(record)
        if uncertain or bad_total:
            bucket["uncertain_calls"] += 1
            continue

        bucket["trusted_calls"] += 1
        bucket["trusted_tokens"] += reported
        for idx, value in enumerate(parts):
            bucket["parts"][idx] += value

        price = tasks._price(record, rates_table)
        if price is None:
            bucket["unpriced_calls"] += 1
        else:
            bucket["priced_calls"] += 1
            bucket["cost"] += price

    rows = []
    for (source, raw_sid), bucket in buckets.items():
        if anonymize:
            session_id = aliases.get("session", raw_sid)
        else:
            session_id = raw_sid[:_SESSION_ID_PREFIX_LEN]

        if bucket["cwds"]:
            dominant_cwd = sorted(
                bucket["cwds"].items(),
                key=lambda item: (-item[1], item[0]),
            )[0][0]
            if anonymize:
                project_alias = aliases.get("project", dominant_cwd)
                project = project_alias
                project_path = project_alias
            else:
                project = dashboard_payload._short_cwd(dominant_cwd)
                project_path = dominant_cwd
        else:
            project = ""
            project_path = ""

        model_list = ";".join(
            name for name, _ in sorted(
                bucket["models"].items(),
                key=lambda item: (-item[1], item[0]),
            )
        )

        trusted = bucket["trusted_calls"]
        uncertain = bucket["uncertain_calls"]
        hidden = bucket["hidden"]
        part_values = list(bucket["parts"]) if trusted > 0 else [None, None, None, None, None]

        if hidden and bucket["priced_calls"] == 0:
            status = "hidden"
            estimated_cost = None
        elif trusted == 0:
            status = "unknown"
            estimated_cost = None
        elif bucket["priced_calls"] == 0:
            status = "pending"
            estimated_cost = None
        elif (
            bucket["unpriced_calls"] > 0
            or uncertain > 0
            or hidden
            or bucket["trusted_tokens"] != bucket["total_tokens"]
        ):
            status = "partial"
            estimated_cost = _format_exact_money(bucket["cost"])
        else:
            status = "priced_reference"
            estimated_cost = _format_exact_money(bucket["cost"])

        rows.append({
            "session_id": session_id,
            "source": source,
            "source_label": _source_label(source),
            "project": project,
            "project_path": project_path,
            "first_date": bucket["first_date"],
            "last_date": bucket["last_date"],
            "models": model_list,
            "total_tokens": bucket["total_tokens"],
            "recorded_calls": bucket["recorded_calls"],
            "input_tokens": part_values[0],
            "output_tokens": part_values[1],
            "cache_read_tokens": part_values[2],
            "cache_write_tokens": part_values[3],
            "thoughts_tokens": part_values[4],
            "currency": CURRENCY,
            "status": status,
            "estimated_cost": estimated_cost,
        })

    # Sort last_date desc, total_tokens desc, source asc, session_id asc.
    rows.sort(key=lambda row: (row["source"], row["session_id"]))
    rows.sort(key=lambda row: row["total_tokens"], reverse=True)
    rows.sort(key=lambda row: row["last_date"], reverse=True)
    return rows


def build_rows(records, *, kind=DEFAULT_KIND, since=None, until=None,
               anonymize=False, aliases=None, rates_table=None):
    """Build export rows for the requested kind."""
    if kind == "daily":
        return build_daily_rows(
            records, since=since, until=until, anonymize=anonymize,
            rates_table=rates_table,
        )
    if kind == "cost":
        return build_cost_rows(
            records, since=since, until=until, anonymize=anonymize,
            rates_table=rates_table,
        )
    if kind == "sessions":
        return build_session_rows(
            records, since=since, until=until, anonymize=anonymize,
            aliases=aliases, rates_table=rates_table,
        )
    raise ValueError(f"unsupported export kind: {kind!r}")


# Markdown export columns intentionally omit project_path on sessions so local
# absolute directory paths are never emitted in GFM reports.
MD_COLUMNS_BY_KIND = {
    "daily": (
        "date",
        "source_label",
        "model",
        "total_tokens",
        "recorded_calls",
        "input",
        "output",
        "cache_read",
        "cache_write",
        "thoughts",
        "component_coverage",
        "status",
        "estimated_cost",
    ),
    "cost": (
        "row_type",
        "period",
        "source_label",
        "model",
        "status",
        "input_tokens",
        "output_tokens",
        "cache_read_tokens",
        "cache_write_tokens",
        "thoughts_tokens",
        "estimated_cost",
        "total_calls",
        "unknown_calls",
        "unknown_tokens",
        "full_estimate",
        "priced_subtotal",
    ),
    "sessions": (
        "session_id",
        "source_label",
        "project",
        "first_date",
        "last_date",
        "models",
        "total_tokens",
        "recorded_calls",
        "input_tokens",
        "output_tokens",
        "cache_read_tokens",
        "cache_write_tokens",
        "thoughts_tokens",
        "status",
        "estimated_cost",
    ),
}

_MD_NUMERIC_COLUMNS = frozenset({
    "total_tokens",
    "recorded_calls",
    "input",
    "output",
    "cache_read",
    "cache_write",
    "thoughts",
    "input_tokens",
    "output_tokens",
    "cache_read_tokens",
    "cache_write_tokens",
    "thoughts_tokens",
    "estimated_cost",
    "total_calls",
    "unknown_calls",
    "unknown_tokens",
    "invalid_rows",
    "priced_subtotal",
})

_MD_TEXT = {
    "en": {
        "title_daily": "Daily Token Usage",
        "title_cost": "Cost Summary (USD Reference)",
        "title_sessions": "Session Usage",
        "empty": "No matching records.",
        "col": {
            "date": "Date",
            "source_label": "Source",
            "model": "Model",
            "total_tokens": "Total Tokens",
            "recorded_calls": "Calls",
            "input": "Input",
            "output": "Output",
            "cache_read": "Cache Read",
            "cache_write": "Cache Write",
            "thoughts": "Thoughts",
            "component_coverage": "Coverage",
            "status": "Status",
            "estimated_cost": "Est. Cost (USD)",
            "row_type": "Type",
            "period": "Period",
            "input_tokens": "Input",
            "output_tokens": "Output",
            "cache_read_tokens": "Cache Read",
            "cache_write_tokens": "Cache Write",
            "thoughts_tokens": "Thoughts",
            "total_calls": "Total Calls",
            "unknown_calls": "Unknown Calls",
            "unknown_tokens": "Unknown Tokens",
            "full_estimate": "Full Estimate",
            "priced_subtotal": "Priced Subtotal (USD)",
            "session_id": "Session",
            "project": "Project",
            "first_date": "First Date",
            "last_date": "Last Date",
            "models": "Models",
        },
    },
    "zh": {
        "title_daily": "每日 Token 用量",
        "title_cost": "费用汇总（USD 参考价）",
        "title_sessions": "会话用量",
        "empty": "无匹配记录。",
        "col": {
            "date": "日期",
            "source_label": "来源",
            "model": "模型",
            "total_tokens": "总 Token",
            "recorded_calls": "调用次数",
            "input": "输入",
            "output": "输出",
            "cache_read": "缓存读",
            "cache_write": "缓存写",
            "thoughts": "思考",
            "component_coverage": "分量完整度",
            "status": "状态",
            "estimated_cost": "估算花费 (USD)",
            "row_type": "类型",
            "period": "周期",
            "input_tokens": "输入",
            "output_tokens": "输出",
            "cache_read_tokens": "缓存读",
            "cache_write_tokens": "缓存写",
            "thoughts_tokens": "思考",
            "total_calls": "总调用",
            "unknown_calls": "未知调用",
            "unknown_tokens": "未知 Token",
            "full_estimate": "完整估算",
            "priced_subtotal": "已定价小计 (USD)",
            "session_id": "会话",
            "project": "项目",
            "first_date": "起始日期",
            "last_date": "结束日期",
            "models": "模型",
        },
    },
}

_MD_LINEBREAK_RE = re.compile(r"\r\n|[\r\n\u0085\u2028\u2029]")


def _escape_json_line_separators(text):
    """Escape Unicode line breaks so JSONL rows stay strictly one line."""
    return (
        text.replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
        .replace("\u0085", "\\u0085")
    )


def md_cell(value):
    """Escape one cell value for safe rendering inside a GFM table."""
    if value is None:
        return "—"
    if isinstance(value, bool):
        return "true" if value else "false"
    text = str(value).replace("\x00", "")
    text = _MD_LINEBREAK_RE.sub(" ", text)
    # Escape backslashes before inserting escapes for pipes and backticks.
    text = text.replace("\\", "\\\\").replace("|", "\\|").replace("`", "\\`")
    return text


def format_csv(columns, rows, *, bom=True):
    """Render columns and row dicts as RFC 4180 CSV with optional UTF-8 BOM."""
    lines = [",".join(csv_cell(col) for col in columns)]
    for row in rows:
        lines.append(",".join(csv_cell(row.get(col)) for col in columns))
    body = "\n".join(lines) + "\n"
    return ("\ufeff" + body) if bom else body


def format_json(columns, rows, *, kind=DEFAULT_KIND):
    """Render row dicts as a single UTF-8 JSON object with ordered columns."""
    payload = {
        "schema": EXPORT_SCHEMA,
        "kind": kind,
        "columns": list(columns),
        "rows": [{col: row.get(col) for col in columns} for row in rows],
    }
    return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"


def format_jsonl(columns, rows):
    """Render row dicts as JSON Lines preserving column key order."""
    if not rows:
        return ""
    lines = [
        _escape_json_line_separators(
            json.dumps(
                {col: row.get(col) for col in columns},
                ensure_ascii=False,
                separators=(",", ":"),
            )
        )
        for row in rows
    ]
    return "\n".join(lines) + "\n"


def format_markdown(rows, *, kind=DEFAULT_KIND, lang="en"):
    """Render export rows as a GitHub-flavored Markdown table."""
    if kind not in MD_COLUMNS_BY_KIND:
        raise ValueError(f"unsupported export kind: {kind!r}")
    locale = _MD_TEXT["zh"] if lang == "zh" else _MD_TEXT["en"]
    title = locale[f"title_{kind}"]
    lines = [f"## {title}", ""]
    if not rows:
        lines.append(locale["empty"])
        return "\n".join(lines) + "\n"

    columns = MD_COLUMNS_BY_KIND[kind]
    headers = [md_cell(locale["col"].get(col, col)) for col in columns]
    align = ["---:" if col in _MD_NUMERIC_COLUMNS else "---" for col in columns]
    lines.append("| " + " | ".join(headers) + " |")
    lines.append("| " + " | ".join(align) + " |")
    for row in rows:
        cells = [md_cell(row.get(col)) for col in columns]
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines) + "\n"


def render_export(records, *, kind=DEFAULT_KIND, fmt="csv", since=None,
                  until=None, anonymize=False, bom=True, aliases=None,
                  rates_table=None, lang="en"):
    """Build and serialize one export payload."""
    if kind not in COLUMNS_BY_KIND:
        raise ValueError(f"unsupported export kind: {kind!r}")
    if fmt not in FORMATS:
        raise ValueError(f"unsupported export format: {fmt!r}")
    columns = COLUMNS_BY_KIND[kind]
    rows = build_rows(
        records, kind=kind, since=since, until=until,
        anonymize=anonymize, aliases=aliases, rates_table=rates_table,
    )
    if fmt == "json":
        return format_json(columns, rows, kind=kind)
    if fmt == "jsonl":
        return format_jsonl(columns, rows)
    if fmt == "md":
        return format_markdown(rows, kind=kind, lang=lang)
    return format_csv(columns, rows, bom=bom)


def _write_text_atomic(output, text):
    abs_output = os.path.abspath(output)
    parent = os.path.dirname(abs_output)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="",
            dir=parent or ".",
            prefix=".export-",
            suffix=".tmp",
            delete=False,
        ) as handle:
            tmp_path = handle.name
            handle.write(text)
        os.replace(tmp_path, abs_output)
        tmp_path = None
    finally:
        if tmp_path is not None:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def run_export(records, *, kind=DEFAULT_KIND, fmt="csv", since=None,
               until=None, anonymize=False, bom=True, output=None, lang="en"):
    """Write export to stdout or FILE and return CLI exit code."""
    text = render_export(
        records, kind=kind, fmt=fmt, since=since, until=until,
        anonymize=anonymize, bom=bom, lang=lang,
    )
    if output:
        try:
            _write_text_atomic(output, text)
        except OSError as exc:
            print(f"Could not write export file: {exc}", file=sys.stderr)
            return 1
    else:
        sys.stdout.write(text)
        sys.stdout.flush()
    return 0
