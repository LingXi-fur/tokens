"""Top-spending sessions leaderboard (`tokens top`).

Ranks sessions by estimated reference USD spend over today (by default) or any
explicit date range, reusing ``outcomes._reference_rates`` and
``outcomes._model_rates`` so pricing stays identical to the cost ledger and
outcomes report.

Privacy:
- Never reads conversation content or titles.
- Exposes at most the first 8 characters of a session id (or a keyed
  ``_ReportAliases`` pseudonym under ``--anonymize``).
- Exposes only the last directory name of ``cwd`` (or a keyed pseudonym under
  ``--anonymize``), or ``—`` when absent.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal
import os
import unicodedata

from . import config, outcomes, sources as source_registry

TOP_SCHEMA = 1
DEFAULT_LIMIT = 10
SESSION_ID_PREFIX_LEN = 8
LOW_CACHE_READ_THRESHOLD = 0.50

BOLD = "\033[1m"
DIM = "\033[2m"
CYAN = "\033[36m"
YELLOW = "\033[33m"
RESET = "\033[0m"

_TEXT = {
    "zh": {
        "title_today": "最烧钱的会话 · 今日（{day}）",
        "title_day": "最烧钱的会话（{day}）",
        "title_range": "最烧钱的会话（{since} ~ {until}）",
        "title_until": "最烧钱的会话（截至 {until}）",
        "total_spend": "估算花费 {spend}",
        "empty": "范围内无会话数据",
        "col_rank": "排名",
        "col_session": "会话",
        "col_spend": "花费",
        "col_share": "占比",
        "col_source": "来源",
        "col_model": "主要模型",
        "col_project": "项目",
        "col_time": "时段",
        "col_tokens": "Token",
        "col_cache": "缓存读",
        "period_today": "今日",
        "period_range": "该时段",
        "summary_one": "前 {shown} 个会话占{period}花费 {pct}（共 {total} {session_word}）",
        "summary_many": "前 {shown} 个会话占{period}花费 {pct}（共 {total} {session_word}）",
        "summary_zero": "共 {total} {session_word}，估算花费 $0.00",
        "unpriced_suffix": "；另有 {tokens} token 未估价",
        "dash": "—",
    },
    "en": {
        "title_today": "Top sessions · Today ({day})",
        "title_day": "Top sessions ({day})",
        "title_range": "Top sessions ({since} ~ {until})",
        "title_until": "Top sessions (through {until})",
        "total_spend": "Estimated spend {spend}",
        "empty": "No sessions in range",
        "col_rank": "#",
        "col_session": "Session",
        "col_spend": "Spend",
        "col_share": "Share",
        "col_source": "Tool",
        "col_model": "Model",
        "col_project": "Project",
        "col_time": "Time",
        "col_tokens": "Tokens",
        "col_cache": "Cache",
        "period_today": "today's",
        "period_range": "period",
        "summary_one": "Top {shown} session accounts for {pct} of {period} spend ({total} {session_word} total)",
        "summary_many": "Top {shown} sessions account for {pct} of {period} spend ({total} {session_word} total)",
        "summary_zero": "{total} {session_word} total, $0.00 estimated spend",
        "unpriced_suffix": "; plus {tokens} unpriced tokens",
        "dash": "—",
    },
}


def _local_dt(iso_ts):
    """Parse an ISO-8601 timestamp into the reporting timezone (``config.TZ``)."""
    if not isinstance(iso_ts, str) or not iso_ts:
        return None
    try:
        dt = datetime.fromisoformat(iso_ts.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=config.TZ)
    return dt.astimezone(config.TZ)


def _norm_cwd(cwd):
    if not isinstance(cwd, str):
        return None
    cleaned = cwd.strip().replace("\\", "/").rstrip("/")
    if not cleaned:
        return None
    if len(cleaned) == 2 and cleaned[1] == ":" and cleaned[0].isalpha():
        return None
    return cleaned


def _project_basename(cwd):
    cleaned = _norm_cwd(cwd)
    if not cleaned:
        return None
    name = cleaned.rsplit("/", 1)[-1]
    return name or None


def _source_label(source):
    entry = source_registry.BY_NAME.get(source)
    return entry.label if entry is not None else source


def _format_time_span(start_dt, last_dt, single_day):
    if start_dt is None or last_dt is None:
        return "—"
    if single_day:
        return f"{start_dt:%H:%M}–{last_dt:%H:%M}"
    if start_dt.date() == last_dt.date():
        return f"{start_dt:%m-%d %H:%M}–{last_dt:%H:%M}"
    return f"{start_dt:%m-%d %H:%M}–{last_dt:%m-%d %H:%M}"


def _resolve_range(since, until, today):
    """Resolve effective (since, until, is_today) for ``tokens top``.

    Default (neither bound given) is today in the reporting timezone. A lone
    ``--since`` extends through today; a lone ``--until`` includes everything
    up to ``until``.
    """
    today_str = today.isoformat() if isinstance(today, date) else str(today)
    if not since and not until:
        return today_str, today_str, True
    if since and until:
        return since, until, (since == today_str and until == today_str)
    if since:
        return since, today_str, (since == today_str)
    return None, until, False


def _price_buckets(priced_buckets, rates_table=None):
    """Compute exact USD cost per model from accumulated integer part sums."""
    from collections.abc import Mapping

    model_costs = {}
    million = Decimal(1_000_000)
    for key, part_sums in priced_buckets.items():
        if isinstance(key, tuple) and len(key) == 2:
            model, rates = key
        else:
            model = key.get("model") if isinstance(key, dict) else key
            if not isinstance(rates_table, Mapping):
                rates = None
            elif isinstance(key, dict):
                rates = outcomes._record_rates(key, rates_table)
            else:
                rates = outcomes._record_rates({"model": key}, rates_table)
        if not rates:
            continue
        amount = sum(
            (Decimal(part) * rate for part, rate in zip(part_sums, rates)
             if rate is not None and part),
            Decimal(0),
        ) / million
        model_costs[model] = model_costs.get(model, Decimal(0)) + amount
    return model_costs


def build_top(records, since=None, until=None, limit=DEFAULT_LIMIT,
              anonymize=False, aliases=None, today=None):
    """Build the top-spending sessions report for the selected range."""
    if today is None:
        today = datetime.now(config.TZ).date()
    eff_since, eff_until, is_today = _resolve_range(since, until, today)
    single_day = bool(eff_since and eff_until and eff_since == eff_until)

    # ±1 day string guard avoids parsing ISO timestamps for records far outside
    # the window while remaining exact across any timezone offset.
    since_guard = (
        (date.fromisoformat(eff_since) - timedelta(days=1)).isoformat()
        if eff_since else None
    )
    until_guard = (
        (date.fromisoformat(eff_until) + timedelta(days=1)).isoformat()
        if eff_until else None
    )

    try:
        rates_table = outcomes._reference_rates(include_overrides=not anonymize)
    except TypeError:
        rates_table = outcomes._reference_rates()

    sessions = {}
    range_priced_buckets = {}
    range_tokens = 0
    range_cache_read = 0
    range_unpriced_tokens = 0
    range_unpriced_models = set()

    for record in records:
        if not isinstance(record, dict):
            continue
        raw_date = record.get("date")
        if isinstance(raw_date, str) and len(raw_date) == 10:
            if since_guard and raw_date < since_guard:
                continue
            if until_guard and raw_date > until_guard:
                continue

        local_dt = _local_dt(record.get("ts"))
        rec_day = (local_dt.date().isoformat() if local_dt is not None
                   else (raw_date if isinstance(raw_date, str) else None))
        if not rec_day:
            continue
        if eff_since and rec_day < eff_since:
            continue
        if eff_until and rec_day > eff_until:
            continue

        total = record.get("total", 0) or 0
        if isinstance(total, bool) or not isinstance(total, int) or total < 0:
            total = 0
        cache_read = record.get("cache_read", 0) or 0
        if isinstance(cache_read, bool) or not isinstance(cache_read, int) or cache_read < 0:
            cache_read = 0
        if cache_read > total:
            cache_read = total

        source = record.get("source") or "unknown"
        model = record.get("model") or ""
        parts, rates = outcomes._model_rates(record, rates_table)

        range_tokens += total
        range_cache_read += cache_read
        if parts is None or rates is None:
            range_unpriced_tokens += total
            if model:
                range_unpriced_models.add(model)
        else:
            pb_key = (model, tuple(rates))
            bucket = range_priced_buckets.get(pb_key)
            if bucket is None:
                range_priced_buckets[pb_key] = list(parts)
            else:
                for i, part in enumerate(parts):
                    bucket[i] += part

        # Codex stores its rollout id in native_session while keeping session=None.
        sid = record.get("session") or record.get("native_session")
        if not sid:
            continue
        sid = str(sid)
        key = (source, sid)
        entry = sessions.get(key)
        if entry is None:
            entry = sessions[key] = {
                "source": source,
                "sid": sid,
                "start": local_dt,
                "last": local_dt,
                "tokens": 0,
                "cache_read": 0,
                "unpriced_tokens": 0,
                "calls": 0,
                "cwds": {},
                "model_tokens": {},
                "priced_buckets": {},
            }

        entry["tokens"] += total
        entry["cache_read"] += cache_read
        entry["calls"] += 1
        if local_dt is not None:
            if entry["start"] is None or local_dt < entry["start"]:
                entry["start"] = local_dt
            if entry["last"] is None or local_dt > entry["last"]:
                entry["last"] = local_dt

        norm_cwd = _norm_cwd(record.get("cwd"))
        if norm_cwd:
            entry["cwds"][norm_cwd] = entry["cwds"].get(norm_cwd, 0) + total
        if model:
            entry["model_tokens"][model] = entry["model_tokens"].get(model, 0) + total

        if parts is None or rates is None:
            entry["unpriced_tokens"] += total
        else:
            pb_key = (model, tuple(rates))
            s_bucket = entry["priced_buckets"].get(pb_key)
            if s_bucket is None:
                entry["priced_buckets"][pb_key] = list(parts)
            else:
                for i, part in enumerate(parts):
                    s_bucket[i] += part

    total_cost = sum(_price_buckets(range_priced_buckets, rates_table).values(), Decimal(0))

    scored = []
    for entry in sessions.values():
        model_costs = _price_buckets(entry["priced_buckets"], rates_table)
        cost = sum(model_costs.values(), Decimal(0))
        entry["cost"] = cost
        if cost > 0 and model_costs:
            primary_model = min(
                model_costs,
                key=lambda m: (-model_costs[m], -entry["model_tokens"].get(m, 0), m),
            )
        elif entry["model_tokens"]:
            primary_model = min(
                entry["model_tokens"],
                key=lambda m: (-entry["model_tokens"][m], m),
            )
        else:
            primary_model = ""
        entry["model"] = config.pretty_model(primary_model)
        if entry["cwds"]:
            entry["cwd"] = min(
                entry["cwds"],
                key=lambda c: (-entry["cwds"][c], c),
            )
        else:
            entry["cwd"] = None
        scored.append(entry)

    scored.sort(key=lambda e: (-e["cost"], -e["tokens"], e["source"], e["sid"]))
    top_entries = scored[:limit]

    if anonymize and aliases is None:
        from . import dashboard_payload
        aliases = dashboard_payload._ReportAliases()

    top_cost = sum((e["cost"] for e in top_entries), Decimal(0))
    rows = []
    for rank, entry in enumerate(top_entries, 1):
        sid = entry["sid"]
        cwd = entry["cwd"]
        if anonymize and aliases is not None:
            shown_sid = aliases.get("session", sid)
            shown_project = aliases.get("project", cwd) if cwd else None
        else:
            shown_sid = sid[:SESSION_ID_PREFIX_LEN]
            shown_project = _project_basename(cwd) if cwd else None

        tokens = entry["tokens"]
        cache_read = entry["cache_read"]
        cache_read_share = round(cache_read / tokens, 6) if tokens > 0 else 0.0
        cost = entry["cost"]
        cost_share = round(float(cost / total_cost), 6) if total_cost > 0 else 0.0
        low_cache = tokens > 0 and cache_read_share < LOW_CACHE_READ_THRESHOLD

        start_dt = entry["start"]
        last_dt = entry["last"]
        rows.append({
            "rank": rank,
            "session": shown_sid,
            "source": entry["source"],
            "source_label": _source_label(entry["source"]),
            "model": entry["model"],
            "project": shown_project,
            "cost_usd": round(float(cost), 6),
            "cost_share": cost_share,
            "tokens": tokens,
            "cache_read": cache_read,
            "cache_read_share": cache_read_share,
            "low_cache_read": low_cache,
            "unpriced_tokens": entry["unpriced_tokens"],
            "calls": entry["calls"],
            "start": start_dt.isoformat(timespec="seconds") if start_dt else None,
            "last": last_dt.isoformat(timespec="seconds") if last_dt else None,
            "time_span": _format_time_span(start_dt, last_dt, single_day),
        })

    return {
        "schema": TOP_SCHEMA,
        "range": {
            "since": eff_since,
            "until": eff_until,
            "is_today": is_today,
            "timezone": config.timezone_name(),
        },
        "limit": limit,
        "anonymized": bool(anonymize),
        "totals": {
            "sessions": len(scored),
            "shown": len(rows),
            "cost_usd": round(float(total_cost), 6),
            "top_cost_usd": round(float(top_cost), 6),
            "top_share": round(float(top_cost / total_cost), 6) if total_cost > 0 else 0.0,
            "tokens": range_tokens,
            "cache_read": range_cache_read,
            "cache_read_share": round(range_cache_read / range_tokens, 6) if range_tokens > 0 else 0.0,
            "unpriced_tokens": range_unpriced_tokens,
            "unpriced_models": sorted(range_unpriced_models),
        },
        "sessions": rows,
    }


def _dw(text):
    """Approximate terminal cell width accounting for East Asian wide chars."""
    return sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1 for ch in text)


def _clip(text, max_width):
    if _dw(text) <= max_width:
        return text
    if max_width <= 1:
        return "…"
    out = []
    width = 0
    for ch in text:
        cw = 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
        if width + cw > max_width - 1:
            break
        out.append(ch)
        width += cw
    return "".join(out) + "…"


def _pad(text, width, align="left"):
    pad = max(0, width - _dw(text))
    if align == "right":
        return " " * pad + text
    return text + " " * pad


def _fmt_money(value, unpriced_only=False, dash="—"):
    if unpriced_only and value == 0:
        return dash
    if 0 < value < 0.005:
        return "<$0.01"
    return f"${value:,.2f}"


def _fmt_tokens(n):
    if n >= 1_000_000_000:
        return f"{n / 1_000_000_000:.2f}B"
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    if n >= 1_000:
        return f"{n / 1_000:.1f}K"
    return str(n)


def _session_word(lang, count):
    if lang == "zh":
        return "个会话"
    return "session" if count == 1 else "sessions"


def _fmt_summary_pct(share):
    pct = share * 100
    if 0 < pct < 1:
        return f"{pct:.1f}%"
    return f"{pct:.0f}%"


def _title(report, text):
    scope = report["range"]
    since = scope.get("since")
    until = scope.get("until")
    if scope.get("is_today") and since:
        return text["title_today"].format(day=since)
    if since and until and since == until:
        return text["title_day"].format(day=since)
    if since and until:
        return text["title_range"].format(since=since, until=until)
    return text["title_until"].format(until=until or "")


def format_report(report, lang="zh", color=None):
    """Render the terminal leaderboard as a string."""
    text = _TEXT.get(lang, _TEXT["en"])
    use_color = (not os.environ.get("NO_COLOR")) if color is None else bool(color)
    b = BOLD if use_color else ""
    d = DIM if use_color else ""
    c = CYAN if use_color else ""
    y = YELLOW if use_color else ""
    r = RESET if use_color else ""

    totals = report["totals"]
    rows = report["sessions"]
    title = _title(report, text)
    lines = [""]

    if not rows:
        lines.append(f"{b}{c}■ {title}{r}")
        lines.append(f"  {d}{text['empty']}{r}")
        if totals["unpriced_tokens"] > 0:
            suffix = text["unpriced_suffix"].lstrip("；; ")
            unpriced_str = f"{totals['unpriced_tokens']:,}"
            lines.append(f"  {d}{suffix.format(tokens=unpriced_str)}{r}")
        lines.append("")
        return "\n".join(lines)

    spend_label = text["total_spend"].format(spend=_fmt_money(totals["cost_usd"]))
    lines.append(f"{b}{c}■ {title}{r}  {d}{spend_label}{r}")
    lines.append("")

    dash = text["dash"]
    prepared = []
    for row in rows:
        unpriced_only = row["cost_usd"] == 0 and row["unpriced_tokens"] > 0
        spend_str = _fmt_money(row["cost_usd"], unpriced_only=unpriced_only, dash=dash)
        share_str = (
            f"{row['cost_share'] * 100:.1f}%"
            if totals["cost_usd"] > 0 else dash
        )
        proj_str = _clip(row["project"] or dash, 20)
        model_str = _clip(row["model"] or dash, 28)
        tok_str = _fmt_tokens(row["tokens"])
        cache_str = f"{row['cache_read_share'] * 100:.1f}%" if row["tokens"] > 0 else dash
        prepared.append({
            "rank": str(row["rank"]),
            "session": row["session"],
            "spend": spend_str,
            "unpriced_only": unpriced_only,
            "share": share_str,
            "source": row["source_label"],
            "model": model_str,
            "project": proj_str,
            "time": row["time_span"],
            "tokens": tok_str,
            "cache": cache_str,
            "low_cache": row["low_cache_read"],
        })

    cols = [
        ("rank", text["col_rank"], "right"),
        ("session", text["col_session"], "left"),
        ("spend", text["col_spend"], "right"),
        ("share", text["col_share"], "right"),
        ("source", text["col_source"], "left"),
        ("model", text["col_model"], "left"),
        ("project", text["col_project"], "left"),
        ("time", text["col_time"], "left"),
        ("tokens", text["col_tokens"], "right"),
        ("cache", text["col_cache"], "right"),
    ]
    widths = {}
    for key, header, _ in cols:
        widths[key] = max(_dw(header), max(_dw(item[key]) for item in prepared))

    header_line = "  " + "  ".join(_pad(header, widths[key], align) for key, header, align in cols)
    sep_line = "  " + "  ".join("-" * widths[key] for key, _, _ in cols)
    lines.append(header_line)
    lines.append(f"{d}{sep_line}{r}")

    for item in prepared:
        cells = []
        for key, _, align in cols:
            padded = _pad(item[key], widths[key], align)
            if key == "spend":
                cell = f"{d}{padded}{r}" if item["unpriced_only"] else f"{b}{padded}{r}"
            elif key == "cache":
                if item["low_cache"]:
                    cell = f"{y}{padded}{r}"
                else:
                    cell = f"{d}{padded}{r}"
            elif key == "project" and item[key] == dash:
                cell = f"{d}{padded}{r}"
            else:
                cell = padded
            cells.append(cell)
        lines.append("  " + "  ".join(cells))

    lines.append("")
    period = text["period_today"] if report["range"]["is_today"] else text["period_range"]
    total_sessions = totals["sessions"]
    shown = totals["shown"]
    if totals["cost_usd"] > 0:
        pct = _fmt_summary_pct(totals["top_share"])
        # zh has no plural forms; both keys share one template so the i18n parity gate holds.
        session_word = _session_word(lang, total_sessions)
        template = text["summary_one"] if shown == 1 else text["summary_many"]
        summary = template.format(
            shown=shown, period=period, pct=pct,
            total=total_sessions, session_word=session_word,
        )
    else:
        summary = text["summary_zero"].format(
            total=total_sessions, session_word=_session_word(lang, total_sessions),
        )

    if totals["unpriced_tokens"] > 0:
        summary += text["unpriced_suffix"].format(
            tokens=f"{totals['unpriced_tokens']:,}",
        )
    lines.append(f"  {summary}")
    lines.append("")
    return "\n".join(lines)


def print_report(report, lang="zh", color=None):
    print(format_report(report, lang=lang, color=color))
