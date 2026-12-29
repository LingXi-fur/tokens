"""Short, pasteable Markdown digest of spend and output.

The digest reuses the existing aggregation: ``outcomes`` owns the cost ledger,
project/tool/model tables and session windows, while token totals come from the
same report records.  Section order, labels and the "notable" rules are a fixed
table, so the same data always renders the same Markdown.  The document stays
under 30 lines.
"""
from __future__ import annotations

import collections
from decimal import Decimal
import math
import os
import re
import sys
from datetime import date, datetime, timedelta

from . import config

_ANSI_RE = re.compile(
    r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[PX^_][^\x1b]*\x1b\\|[@-Z\\-_])"
)
_CTRL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]+")
_BIDI_RE = re.compile(r"[\u061c\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff]+")
_WS_RE = re.compile(r"\s+")
_DRIVE_ROOT_RE = re.compile(r"^[A-Za-z]:$")


def __getattr__(name):
    if name == "platform":
        import platform as _mod
    elif name == "shutil":
        import shutil as _mod
    elif name == "subprocess":
        import subprocess as _mod
    elif name == "outcomes":
        from . import outcomes as _mod
    elif name == "readers":
        from . import readers as _mod
    else:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    globals()[name] = _mod
    return _mod

#: Default period length for a digest.
DEFAULT_DAYS = 7

#: Fixed notable-rule order.  The first two rules that fire are shown; these
#: are predicates with fixed messages, never generated prose.
NOTABLE_RULES = (
    "tool_doubled",
    "unpriced_tokens",
    "single_session",
    "unassigned_cost",
)

#: Thresholds for the fixed rules.
UNPRICED_SHARE = 0.10
SESSION_SHARE = 0.20
UNASSIGNED_SHARE = 0.30

TEXT = {
    "en": {
        "weekly": "AI coding weekly digest",
        "daily": "AI coding daily digest",
        "spend": "Estimated spend",
        "tokens": "tokens",
        "vs_previous": "vs previous {days}d",
        "no_change": "no change",
        "new": "new",
        "tools": "Top 3 tools by spend",
        "models": "Top 3 models by spend",
        "projects": "Top 5 projects by spend",
        "project_line": "- {name}: ${cost:,.2f} · {commits} commits · {surviving:,} retained lines",
        "project_line_plain": "- {name}: ${cost:,.2f}",
        "notable": "Worth noting",
        "nothing_notable": "- Nothing notable this period.",
        "rule_tool_doubled": "- {tool} spend doubled or more vs the previous period (${cost:,.2f}).",
        "rule_unpriced": "- Unpriced models cover {pct:.1f}% of tokens.",
        "rule_session": "- One session accounts for {pct:.1f}% of spend.",
        "rule_unassigned": "- Spend outside any project is {pct:.1f}% of the total.",
        "footnote": "> Estimated with official reference prices, not actual billing.",
        "no_project": "(no project)",
        "copy_failed": "No clipboard tool found; the digest was not copied.",
        "invalid_range": "Start date ({since}) must not be after end date ({until}).",
    },
    "zh": {
        "weekly": "AI 编程周报",
        "daily": "AI 编程日报",
        "spend": "估算花费",
        "tokens": "token",
        "vs_previous": "较上期 {days} 天",
        "no_change": "持平",
        "new": "新增",
        "tools": "花费前 3 工具",
        "models": "花费前 3 模型",
        "projects": "花费前 5 项目",
        "project_line": "- {name}：${cost:,.2f} · {commits} 次提交 · {surviving:,} 行留存",
        "project_line_plain": "- {name}：${cost:,.2f}",
        "notable": "值得注意",
        "nothing_notable": "- 本期没有需要特别注意的变化。",
        "rule_tool_doubled": "- {tool} 花费较上期翻倍或更多（${cost:,.2f}）。",
        "rule_unpriced": "- 待定价模型占 {pct:.1f}% 的 token。",
        "rule_session": "- 有单个会话占总花费的 {pct:.1f}%。",
        "rule_unassigned": "- 未归属项目的花费占 {pct:.1f}%。",
        "footnote": "> 金额按官方参考价估算，不是实际扣费。",
        "no_project": "（未归属项目）",
        "copy_failed": "没有找到剪贴板工具，未复制。",
        "invalid_range": "起始日期（{since}）不能晚于结束日期（{until}）。",
    },
}


def resolve_period(day=False, since=None, until=None, today=None):
    """Return ``(since, until, previous_since, previous_until)`` ISO dates."""
    today = today or datetime.now(config.TZ).date()
    if day:
        start = finish = today
    else:
        finish = date.fromisoformat(until) if until else today
        start = (date.fromisoformat(since) if since
                 else finish - timedelta(days=DEFAULT_DAYS - 1))
    days = (finish - start).days + 1
    previous_until = start - timedelta(days=1)
    previous_since = previous_until - timedelta(days=days - 1)
    return (start.isoformat(), finish.isoformat(),
            previous_since.isoformat(), previous_until.isoformat())


def _window(records, since, until):
    return [record for record in records
            if isinstance(record, dict)
            and isinstance(record.get("date"), str)
            and since <= record["date"] <= until]


def _token_total(records):
    return sum(int(record.get("total") or 0) for record in records)


def _priced_windows(records, rates):
    outcomes_mod = globals().get("outcomes") or __getattr__("outcomes")
    reasons = collections.defaultdict(int)
    return outcomes_mod._session_windows(records, rates, reasons)


def _unpriced_tokens(records, rates):
    outcomes_mod = globals().get("outcomes") or __getattr__("outcomes")
    unpriced = 0
    for record in records:
        parts, _rates = outcomes_mod._model_rates(record, rates)
        if parts is None:
            unpriced += int(record.get("total") or 0)
    return unpriced


def _block(records, since, until, now):
    outcomes_mod = globals().get("outcomes") or __getattr__("outcomes")
    return outcomes_mod.build_outcomes(records, since=since, until=until, now=now)


def _sorted_rows(rows, key):
    result = sorted(rows, key=lambda row: (-row["cost"], str(row[key])))
    return result


def _tool_rows(block):
    rows = [{"name": row.get("source") or "unknown",
             "cost": float(row.get("cost") or 0),
             "tokens": int(row.get("tokens") or 0)}
            for row in block.get("sources") or []]
    return _sorted_rows(rows, "name")


def _model_rows(block):
    rows = [{"name": row.get("model") or "unknown",
             "cost": float(row.get("cost") or 0),
             "tokens": int(row.get("tokens") or 0)}
            for row in block.get("models") or []]
    return _sorted_rows(rows, "name")


def _project_rows(block):
    outcomes_mod = globals().get("outcomes") or __getattr__("outcomes")
    rows = []
    for row in block.get("projects") or []:
        label = row.get("project")
        if label == outcomes_mod.NO_CWD_LABEL:
            continue
        rows.append({
            "label": label,
            "cost": float(row.get("cost") or 0),
            "tokens": int(row.get("tokens") or 0),
            "repo": bool(row.get("repo")),
            "commits": row.get("commits") or 0,
            "surviving": int(row.get("surviving") or 0),
        })
    return _sorted_rows(rows, "label")


def _previous_spend(records, rates):
    """Compute total and per-tool spend for the previous period without git."""
    outcomes_mod = globals().get("outcomes") or __getattr__("outcomes")
    windows = _priced_windows(records, rates)
    total = Decimal(0)
    by_tool = collections.defaultdict(Decimal)
    for window in windows.values():
        total += window["cost"]
        for source, cost in window["source_costs"].items():
            by_tool[source] += cost
    return (outcomes_mod._money(total),
            {source: outcomes_mod._money(cost) for source, cost in by_tool.items()})


def _delta(current, previous):
    """Percentage change, or markers when the previous period was empty."""
    if previous > 0:
        return (current - previous) / previous * 100, False
    if current > 0:
        return None, True
    return None, False


def build_data(records, since, until, now=None,
               previous_since=None, previous_until=None):
    """Collect every number the Markdown needs (no formatting, no aliases)."""
    now = now or datetime.now(config.TZ)
    current = _window(records, since, until)
    if previous_since is None or previous_until is None:
        _, _, previous_since, previous_until = resolve_period(
            since=since, until=until)
    previous = _window(records, previous_since, previous_until)
    current_block = _block(current, since, until, now)

    total_cost = float(current_block["totals"].get("cost") or 0)
    total_tokens = _token_total(current)

    outcomes_mod = globals().get("outcomes") or __getattr__("outcomes")
    rates = outcomes_mod._reference_rates()
    previous_cost, previous_tools = _previous_spend(previous, rates)
    tools = _tool_rows(current_block)
    models = _model_rows(current_block)
    projects = _project_rows(current_block)
    for row in tools + models:
        row["share"] = row["cost"] / total_cost if total_cost > 0 else 0.0

    unpriced = _unpriced_tokens(current, rates)
    windows = _priced_windows(current, rates)
    session_max = max((float(window["cost"]) for window in windows.values()),
                      default=0.0)
    unassigned = sum(float(row.get("cost") or 0)
                     for row in current_block.get("projects") or []
                     if row.get("project") == outcomes_mod.NO_CWD_LABEL)

    notable = _notable(tools=tools, previous_tools=previous_tools,
                       total_cost=total_cost, total_tokens=total_tokens,
                       unpriced=unpriced, session_max=session_max,
                       unassigned=unassigned)
    delta_pct, delta_new = _delta(total_cost, previous_cost)
    return {
        "since": since, "until": until,
        "days": (date.fromisoformat(until) - date.fromisoformat(since)).days + 1,
        "total_cost": total_cost, "previous_cost": previous_cost,
        "total_tokens": total_tokens,
        "delta_pct": delta_pct, "delta_new": delta_new,
        "tools": tools, "models": models, "projects": projects,
        "unpriced_tokens": unpriced, "session_max_cost": session_max,
        "unassigned_cost": unassigned,
        "notable": notable,
        "previous_since": previous_since, "previous_until": previous_until,
    }


def _notable(*, tools, previous_tools, total_cost, total_tokens,
             unpriced, session_max, unassigned):
    """Apply the fixed rule table in order; return at most two rules."""
    fired = []
    doubled = [row for row in tools
               if previous_tools.get(row["name"], 0) > 0
               and Decimal(str(row["cost"])) >= Decimal(str(previous_tools[row["name"]])) * 2]
    if doubled:
        fired.append(("tool_doubled", doubled[0]))
    if (total_tokens > 0
            and Decimal(unpriced) > Decimal(total_tokens) * Decimal(str(UNPRICED_SHARE))):
        fired.append(("unpriced_tokens", unpriced / total_tokens))
    total_cost_dec = Decimal(str(total_cost))
    if (total_cost > 0
            and Decimal(str(session_max)) > total_cost_dec * Decimal(str(SESSION_SHARE))):
        fired.append(("single_session", session_max / total_cost))
    if (total_cost > 0
            and Decimal(str(unassigned)) > total_cost_dec * Decimal(str(UNASSIGNED_SHARE))):
        fired.append(("unassigned_cost", unassigned / total_cost))
    return fired[:2]


def _fmt_tokens(value):
    value = int(value)
    if value >= 1_000_000_000:
        return f"{value / 1_000_000_000:.2f}B"
    if value >= 1_000_000:
        return f"{value / 1_000_000:.1f}M"
    if value >= 1_000:
        return f"{value / 1_000:.1f}k"
    return str(value)


def _project_name(label, aliases):
    if aliases is not None:
        return aliases.get("project", label)
    text = str(label).replace("\\", "/").rstrip("/")
    return os.path.basename(text) or text


def _row_line(row, lang):
    separator = "：" if lang == "zh" else ": "
    return (f"- {row['name']}{separator}${row['cost']:,.2f}"
            f" · {row['share'] * 100:.1f}%")


def render(data, lang="en", aliases=None):
    """Render one digest from the fixed text table."""
    text = TEXT.get(lang, TEXT["en"])
    lines = [
        f"## {text['daily'] if data['days'] == 1 else text['weekly']}"
        f" · {data['since']} → {data['until']}"
    ]
    if data["delta_new"]:
        change = text["new"]
    elif data["delta_pct"] is None:
        change = text["no_change"]
    else:
        change = f"{data['delta_pct']:+.1f}%"
    lines.append(
        f"**{text['spend']}** ${data['total_cost']:,.2f}"
        f" · **{_fmt_tokens(data['total_tokens'])}** {text['tokens']}"
        f" · {text['vs_previous'].format(days=data['days'])} {change}")
    lines.append("")

    lines.append(f"### {text['tools']}")
    if data["tools"]:
        lines.extend(_row_line(row, lang) for row in data["tools"][:3])
    else:
        lines.append("—")
    lines.append("")

    lines.append(f"### {text['models']}")
    if data["models"]:
        lines.extend(_row_line(row, lang) for row in data["models"][:3])
    else:
        lines.append("—")
    lines.append("")

    lines.append(f"### {text['projects']}")
    if data["projects"]:
        for row in data["projects"][:5]:
            name = _project_name(row["label"], aliases)
            if row["repo"]:
                lines.append(text["project_line"].format(
                    name=name, cost=row["cost"], commits=row["commits"],
                    surviving=row["surviving"]))
            else:
                lines.append(text["project_line_plain"].format(
                    name=name, cost=row["cost"]))
    else:
        lines.append("—")
    lines.append("")

    lines.append(f"### {text['notable']}")
    if not data["notable"]:
        lines.append(text["nothing_notable"])
    for rule, value in data["notable"]:
        if rule == "tool_doubled":
            lines.append(text["rule_tool_doubled"].format(
                tool=value["name"], cost=value["cost"]))
        elif rule == "unpriced_tokens":
            lines.append(text["rule_unpriced"].format(pct=value * 100))
        elif rule == "single_session":
            lines.append(text["rule_session"].format(pct=value * 100))
        elif rule == "unassigned_cost":
            lines.append(text["rule_unassigned"].format(pct=value * 100))

    lines.append("")
    lines.append(text["footnote"])
    return "\n".join(lines)


def _finite_float(value, default=None):
    if isinstance(value, bool):
        return default
    if isinstance(value, Decimal):
        if not value.is_finite():
            return default
        try:
            fval = float(value)
        except (OverflowError, ValueError):
            return default
    elif isinstance(value, (int, float)):
        try:
            fval = float(value)
        except (OverflowError, ValueError):
            return default
    else:
        return default
    if not math.isfinite(fval):
        return default
    return 0.0 if fval == 0.0 else fval


def _non_neg_int(value, default=0):
    fval = _finite_float(value, default=None)
    if fval is None or fval < 0.0:
        return default
    return int(fval)


def _clean_text(value, *, escape_pipe=False):
    if value is None:
        return ""
    text = _ANSI_RE.sub("", str(value))
    text = _BIDI_RE.sub("", text)
    text = _CTRL_RE.sub(" ", text)
    text = _WS_RE.sub(" ", text).strip()
    if escape_pipe:
        text = text.replace("|", "/")
    return text


def _alias_lookup(raw, prefix, is_anon, seen_map, fallback="unknown", *, escape_pipe=False):
    cleaned_raw = _clean_text(raw, escape_pipe=escape_pipe)
    if is_anon:
        key = str(raw) if raw is not None else fallback
        if key not in seen_map:
            seen_map[key] = f"{prefix}-{len(seen_map) + 1}"
        return seen_map[key]
    return cleaned_raw or fallback


def _safe_project_label(label, aliases, is_anon, seen_map, *, escape_pipe=False):
    if aliases is not None:
        aliased = None
        if isinstance(aliases, dict):
            aliased = aliases.get(label)
        else:
            try:
                aliased = aliases.get("project", label)
            except (KeyError, TypeError):
                aliased = None
        if aliased:
            return _clean_text(aliased, escape_pipe=escape_pipe) or "(no project)"
    if is_anon:
        key = str(label) if label is not None else "(no project)"
        if key not in seen_map:
            seen_map[key] = f"Project-{len(seen_map) + 1}"
        return seen_map[key]
    if label is None:
        return "(no project)"
    raw_str = str(label)
    normalized = raw_str.replace("\\", "/").rstrip("/")
    if normalized.startswith("//"):
        parts = [part for part in normalized.lstrip("/").split("/") if part]
        if len(parts) <= 2:
            return "(no project)"
    base = os.path.basename(normalized)
    if not base or _DRIVE_ROOT_RE.match(base):
        return "(no project)"
    base = base.replace("/", "").replace("\\", "")
    return _clean_text(base, escape_pipe=escape_pipe) or "(no project)"


def _pricing_state(data):
    """Return ``(cost_usd, total_tokens, unpriced_tokens, status)`` honestly."""
    total_tokens = _non_neg_int(data.get("total_tokens"), 0)
    unpriced_tokens = _non_neg_int(data.get("unpriced_tokens"), 0)
    raw_cost = _finite_float(data.get("total_cost"), default=None)
    if raw_cost is not None and raw_cost < 0.0:
        raw_cost = None
    if total_tokens == 0 and unpriced_tokens == 0 and (raw_cost is None or raw_cost == 0.0):
        return (0.0 if raw_cost is not None else None), 0, 0, "empty"
    if unpriced_tokens > 0 and (raw_cost is None or (raw_cost == 0.0 and unpriced_tokens >= total_tokens)):
        return None, total_tokens, unpriced_tokens, "unpriced"
    if unpriced_tokens > 0:
        return raw_cost, total_tokens, unpriced_tokens, "partial"
    if raw_cost is None:
        return None, total_tokens, 0, "unpriced"
    return raw_cost, total_tokens, 0, "priced"


def render_oneline(data, lang="en", aliases=None):
    """Render a strict single-line, privacy-safe digest summary."""
    payload = data if isinstance(data, dict) else {}
    is_zh = lang == "zh"
    is_anon = bool(payload.get("anonymized")) or aliases is not None
    tool_map = {}

    since = _clean_text(payload.get("since"), escape_pipe=True)
    until = _clean_text(payload.get("until"), escape_pipe=True)
    if since and until:
        period_str = since if since == until else f"{since}..{until}"
    else:
        period_str = since or until or "—"

    cost_usd, total_tokens, unpriced_tokens, pricing_status = _pricing_state(payload)
    if pricing_status == "unpriced":
        if unpriced_tokens > 0:
            tok_u = _fmt_tokens(unpriced_tokens)
            cost_str = f"未定价（{tok_u}）" if is_zh else f"unpriced ({tok_u})"
        else:
            cost_str = "未定价" if is_zh else "unpriced"
    elif pricing_status == "partial":
        tok_u = _fmt_tokens(unpriced_tokens)
        cost_str = (
            f"估 ${cost_usd:,.2f}（含 {tok_u} 未定价）"
            if is_zh
            else f"${cost_usd:,.2f} est (+{tok_u} unpriced)"
        )
    elif pricing_status == "empty":
        cost_str = "$0.00"
    else:
        cost_str = f"${cost_usd:,.2f}"

    tokens_str = f"{_fmt_tokens(total_tokens)} tok"

    raw_tools = payload.get("tools")
    top_tool = None
    if isinstance(raw_tools, list):
        for item in raw_tools:
            if isinstance(item, dict):
                top_tool = item
                break
    top_label = "主力：" if is_zh else "Top: "
    if top_tool is not None:
        tool_name = _alias_lookup(
            top_tool.get("name"), "Tool", is_anon, tool_map,
            fallback="unknown", escape_pipe=True,
        )
        share = _finite_float(top_tool.get("share"), default=None)
        if share is None and cost_usd is not None and cost_usd > 0.0:
            t_cost = _finite_float(top_tool.get("cost"), default=None)
            if t_cost is not None and t_cost >= 0.0:
                share = t_cost / cost_usd
        if share is not None and 0.0 <= share <= 1.0 and (cost_usd is not None and cost_usd > 0.0 or total_tokens > 0):
            top_str = f"{top_label}{tool_name} {share * 100:.0f}%"
        else:
            top_str = f"{top_label}{tool_name}"
    else:
        top_str = f"{top_label}—"

    delta_pct = _finite_float(payload.get("delta_pct"), default=None)
    delta_new = bool(payload.get("delta_new"))
    if pricing_status == "unpriced":
        delta_str = "—"
    elif delta_new:
        delta_str = "较上期 新增" if is_zh else "new vs prev"
    elif delta_pct is not None:
        rounded = round(delta_pct)
        if rounded == 0:
            delta_str = "较上期 持平" if is_zh else "0% vs prev"
        else:
            delta_str = f"较上期 {delta_pct:+.0f}%" if is_zh else f"{delta_pct:+.0f}% vs prev"
    else:
        delta_str = "持平" if is_zh else "no change"

    return " | ".join((period_str, cost_str, tokens_str, top_str, delta_str))


def render_json_payload(data, aliases=None):
    """Build a strict-JSON-safe, schema-versioned digest dict."""
    payload = data if isinstance(data, dict) else {}
    is_anon = bool(payload.get("anonymized")) or aliases is not None
    tool_map = {}
    model_map = {}
    project_map = {}

    since = _clean_text(payload.get("since")) or None
    until = _clean_text(payload.get("until")) or None
    prev_since = _clean_text(payload.get("previous_since")) or None
    prev_until = _clean_text(payload.get("previous_until")) or None
    days = _non_neg_int(payload.get("days"), 0)

    cost_usd, total_tokens, unpriced_tokens, pricing_status = _pricing_state(payload)
    prev_cost = _finite_float(payload.get("previous_cost"), default=None)
    if prev_cost is not None and prev_cost < 0.0:
        prev_cost = None

    delta_pct = _finite_float(payload.get("delta_pct"), default=None)
    delta_new = bool(payload.get("delta_new"))
    if pricing_status == "unpriced":
        delta_pct_out = None
        delta_new_out = False
        direction = "unknown"
    elif delta_new:
        delta_pct_out = None
        delta_new_out = True
        direction = "new"
    elif delta_pct is not None:
        delta_pct_out = round(delta_pct, 4)
        delta_pct_out = 0.0 if delta_pct_out == 0.0 else delta_pct_out
        delta_new_out = False
        if delta_pct_out > 0.0:
            direction = "up"
        elif delta_pct_out < 0.0:
            direction = "down"
        else:
            direction = "flat"
    else:
        delta_pct_out = None
        delta_new_out = False
        direction = "flat"

    def _convert_rows(raw_rows, prefix, seen_map, fallback):
        out = []
        if not isinstance(raw_rows, list):
            return out
        for row in raw_rows:
            if not isinstance(row, dict):
                continue
            name = _alias_lookup(row.get("name"), prefix, is_anon, seen_map, fallback=fallback)
            r_cost = _finite_float(row.get("cost"), default=0.0)
            if r_cost < 0.0:
                r_cost = 0.0
            share = _finite_float(row.get("share"), default=None)
            if share is None:
                share = (r_cost / cost_usd) if (cost_usd is not None and cost_usd > 0.0) else 0.0
            if share < 0.0:
                share = 0.0
            elif share > 1.0:
                share = 1.0
            out.append({
                "name": name,
                "cost_usd": round(r_cost, 6),
                "share": round(share, 6),
            })
        return out

    tools = _convert_rows(payload.get("tools"), "Tool", tool_map, "unknown")
    models = _convert_rows(payload.get("models"), "Model", model_map, "unknown")

    projects = []
    raw_projects = payload.get("projects")
    if isinstance(raw_projects, list):
        for row in raw_projects:
            if not isinstance(row, dict):
                continue
            p_cost = _finite_float(row.get("cost"), default=0.0)
            if p_cost < 0.0:
                p_cost = 0.0
            projects.append({
                "name": _safe_project_label(row.get("label"), aliases, is_anon, project_map),
                "cost_usd": round(p_cost, 6),
                "repo": bool(row.get("repo")),
                "commits": _non_neg_int(row.get("commits"), 0),
                "surviving": _non_neg_int(row.get("surviving"), 0),
            })

    notable = []
    raw_notable = payload.get("notable")
    if isinstance(raw_notable, list):
        for entry in raw_notable:
            if not isinstance(entry, (tuple, list)) or len(entry) != 2:
                continue
            rule, value = entry
            if rule == "tool_doubled" and isinstance(value, dict):
                t_name = _alias_lookup(value.get("name"), "Tool", is_anon, tool_map, fallback="unknown")
                t_cost = _finite_float(value.get("cost"), default=0.0)
                if t_cost < 0.0:
                    t_cost = 0.0
                notable.append({
                    "rule": "tool_doubled",
                    "tool": t_name,
                    "cost_usd": round(t_cost, 6),
                })
            elif rule in ("unpriced_tokens", "single_session", "unassigned_cost"):
                share = _finite_float(value, default=None)
                if share is not None and share >= 0.0:
                    notable.append({
                        "rule": rule,
                        "share": round(min(1.0, share), 6),
                    })

    return {
        "schema_version": 1,
        "anonymized": is_anon,
        "period": {
            "since": since,
            "until": until,
            "days": days,
            "previous_since": prev_since,
            "previous_until": prev_until,
        },
        "totals": {
            "cost_usd": round(cost_usd, 6) if cost_usd is not None else None,
            "previous_cost_usd": round(prev_cost, 6) if prev_cost is not None else None,
            "tokens": total_tokens,
            "unpriced_tokens": unpriced_tokens,
            "has_unpriced": unpriced_tokens > 0,
            "pricing_status": pricing_status,
        },
        "delta": {
            "pct": delta_pct_out,
            "is_new": delta_new_out,
            "direction": direction,
        },
        "top_tool": dict(tools[0]) if tools else None,
        "top_model": dict(models[0]) if models else None,
        "tools": tools,
        "models": models,
        "projects": projects,
        "notable": notable,
    }


def render_json(data, aliases=None):
    """Serialize ``render_json_payload`` to strict JSON (``allow_nan=False``)."""
    import json

    return json.dumps(
        render_json_payload(data, aliases=aliases),
        ensure_ascii=False,
        allow_nan=False,
        indent=2,
    )


# --- GitHub Markdown summary card -------------------------------------------------

_MD_RAW_LIMIT = 2048      # characters of any raw value ever inspected
_MD_LABEL_LIMIT = 160     # displayed characters of a name/label
_MD_SCAN_MAX = 2000       # rows ever inspected per table
_MD_TABLE_ROWS = {"tools": 10, "models": 5, "projects": 5}
_MD_PATH = "(path)"
_MD_CACHE = {}

_MD_TEXT = {
    "en": {
        "title": "AI Coding Digest",
        "tokens": "Tokens", "spend": "Est. spend", "vs": "vs prev {days}d",
        "vs_plain": "vs prev", "new": "new", "unpriced": "unpriced",
        "partial": "partial", "partial_note": "partial; +{tok} tokens unpriced",
        "unpriced_note": "unpriced ({tok} tokens)", "priced_only": "priced only",
        "empty": "No usage recorded in this period.",
        "tools": "Tools", "models": "Models", "projects": "Projects",
        "head": {
            "tools": ("Tool", "Tokens", "Est. Spend", "Share"),
            "models": ("Model", "Tokens", "Est. Spend", "Share"),
            "projects": ("Project", "Tokens", "Est. Spend", "Share"),
        },
        "footnote": "> Estimated with official reference prices, not actual billing.",
    },
    "zh": {
        "title": "AI 编程用量摘要",
        "tokens": "总 Tokens", "spend": "估算花费", "vs": "较上期 {days} 天",
        "vs_plain": "较上期", "new": "新增", "unpriced": "无定价",
        "partial": "部分定价", "partial_note": "部分定价，另有 {tok} tokens 无定价",
        "unpriced_note": "无定价（{tok} tokens）", "priced_only": "仅已定价部分",
        "empty": "本期暂无用量记录。",
        "tools": "工具", "models": "模型", "projects": "项目",
        "head": {
            "tools": ("工具", "Tokens", "估算花费", "占比"),
            "models": ("模型", "Tokens", "估算花费", "占比"),
            "projects": ("项目", "Tokens", "估算花费", "占比"),
        },
        "footnote": "> 金额按官方参考价估算，不是实际扣费。",
    },
}


def _md_regexes():
    """Compile (once, lazily) the bounded patterns used by the Markdown card."""
    cached = _MD_CACHE.get("re")
    if cached is not None:
        return cached
    flags = re.ASCII
    path_start = re.compile(
        r"(?<![A-Za-z0-9_])[Ff][Ii][Ll][Ee]:/{1,3}"
        r"|(?<![A-Za-z0-9_:/\\])(?:\\{2,}|/{2})"
        r"|(?<![A-Za-z0-9])[A-Za-z]:[\\/]+"
        r"|(?<![A-Za-z0-9_.~/\\-])~(?:[A-Za-z_][\w.-]{0,31})?[\\/]+"
        r"|(?<![A-Za-z0-9_.~/\\-])(?:(?<!:)/+|(?<=:)/(?!/))",
        flags,
    )
    new_path_or_url = re.compile(
        r"(?:[Ff][Ii][Ll][Ee]:/{1,3}|(?:https?|ftp|ssh)://|[A-Za-z]:[\\/]"
        r"|~(?:[A-Za-z_][\w.-]{0,31})?[\\/]|\\{2,}|/{2}|/)",
        flags,
    )
    ext_word = re.compile(
        r"[^\\/\s|`'\"<>,;]{1,64}\.[A-Za-z][A-Za-z0-9]{0,7}",
        flags,
    )
    model_or_date = re.compile(
        r"(?:\d{4}/\d{1,2}/\d{1,2}|[\w.-]{1,64}/[\w-]{1,64}(?:\.\d[\w-]*){0,4})",
        flags,
    )
    cf = re.compile(
        "[\u00ad\u0600-\u0605\u061c\u06dd\u070f\u08e2\u180e\u200b-\u200f"
        "\u202a-\u202e\u2060-\u206f\ufeff\ufff9-\ufffb\ud800-\udfff"
        "\U000110bd\U000110cd\U0001bca0-\U0001bca3\U0001d173-\U0001d17a"
        "\U000e0000-\U000e007f]+")
    ansi = re.compile(
        "\x1b\\[[0-?]{0,64}[ -/]{0,16}[@-~]?"          # 7-bit CSI
        "|\x1b\\][^\x07\x1b\x9c]{0,4096}(?:\x07|\x9c|\x1b\\\\)?"   # 7-bit OSC
        "|\x1b[PX^_][^\x1b\x9c]{0,4096}(?:\x9c|\x1b\\\\)?"         # DCS/SOS/PM/APC
        "|\x1b[()*+][ -~]?"                              # charset designation
        "|\x1b[ -/]{0,8}[0-~]?"                          # other escapes
        "|\x9b[0-?]{0,64}[ -/]{0,16}[@-~]?"              # 8-bit CSI
        "|\x9d[^\x07\x1b\x9c]{0,4096}(?:\x07|\x9c|\x1b\\\\)?"      # 8-bit OSC
        "|[\x90\x98\x9e\x9f][^\x1b\x9c]{0,4096}(?:\x9c|\x1b\\\\)?"  # 8-bit DCS...
    )
    compiled = {
        "path_start": path_start,
        "new_path": new_path_or_url,
        "ext_word": ext_word,
        "model_date": model_or_date,
        "cf": cf,
        "ansi": ansi,
        "ws": re.compile(r"\s+"),
        "ctl": re.compile("[\x00-\x1f\x7f-\x9f]+"),
        "brk": re.compile("[\r\n\t\x0b\x0c\x85\u2028\u2029]"),
    }
    _MD_CACHE["re"] = compiled
    return compiled


_MD_POSIX_ROOTS = frozenset({
    "Users", "home", "tmp", "var", "etc", "opt", "root", "mnt", "Volumes",
    "private", "usr", "srv", "Library", "Applications", "proc", "dev",
})
_MD_PATH_STOP = frozenset(" \t\r\n|`'\"<>,;")


def _md_scan_word(text, pos, n):
    end = pos
    while end < n and text[end] not in _MD_PATH_STOP:
        end += 1
    return end


def _md_is_standalone_model(text, start, end, n, rx):
    tok = text[start:end]
    if not rx["model_date"].fullmatch(tok):
        return False
    if end >= n or text[end] != " ":
        return True
    nxt = end
    while nxt < n and text[nxt] == " ":
        nxt += 1
    if nxt >= n or text[nxt] in _MD_PATH_STOP:
        return True
    if rx["new_path"].match(text, nxt):
        return True
    nxt_end = _md_scan_word(text, nxt, n)
    t2 = text[nxt:nxt_end]
    if rx["model_date"].fullmatch(t2):
        return True
    if rx["ext_word"].fullmatch(t2):
        return False
    if "/" in t2 or "\\" in t2:
        return False
    return True


def _md_has_sep_ahead(text, pos, n, rx):
    """Bounded O(1) lookahead: does a separator continue the current segment?"""
    cur = pos
    for _ in range(4):
        while cur < n and text[cur] == " ":
            cur += 1
        if cur >= n or text[cur] in _MD_PATH_STOP:
            return False
        if rx["new_path"].match(text, cur):
            return False
        w_end = _md_scan_word(text, cur, n)
        tok = text[cur:w_end]
        if _md_is_standalone_model(text, cur, w_end, n, rx):
            return False
        if "\\" in tok or "/" in tok:
            return True
        cur = w_end
    return False


def _md_redact_paths(text, rx):
    """Mask host/UNC/file/tilde/POSIX paths in strict linear time."""
    n = len(text)
    if n == 0:
        return text
    path_start = rx["path_start"]
    new_path = rx["new_path"]
    ext_word = rx["ext_word"]
    out = []
    pos = 0
    while pos < n:
        match = path_start.search(text, pos)
        if match is None:
            out.append(text[pos:])
            break
        start = match.start()
        sep_end = match.end()
        prefix = text[start:sep_end]
        is_file = prefix[:5].lower() == "file:"
        is_unc = prefix.startswith(("\\\\", "//"))
        is_win = len(prefix) >= 2 and prefix[1] == ":" and prefix[0].isascii() and prefix[0].isalpha()
        is_tilde = prefix.startswith("~")
        is_posix = not (is_file or is_unc or is_win or is_tilde)

        cur = sep_end
        segments = 0
        first_seg = ""
        last_good = sep_end

        while cur < n and segments < 24:
            if text[cur] in _MD_PATH_STOP:
                break
            seg_start = cur
            words = 0
            seg_has_sep = False
            seg_end = cur
            while cur < n and words < 7:
                # Advance to next separator or stop char within current word.
                w_start = cur
                hit_sep = False
                while cur < n and text[cur] not in _MD_PATH_STOP:
                    ch = text[cur]
                    if ch == "/" or ch == "\\":
                        hit_sep = True
                        break
                    cur += 1
                if cur == w_start:
                    if hit_sep:
                        seg_has_sep = True
                    break
                word = text[w_start:cur]
                words += 1
                seg_end = cur
                if hit_sep:
                    seg_has_sep = True
                    break
                if cur >= n or text[cur] != " ":
                    break
                # Decide whether to continue across a space inside the segment.
                if ext_word.fullmatch(word):
                    if not _md_has_sep_ahead(text, cur, n, rx):
                        break
                nxt = cur
                while nxt < n and text[nxt] == " ":
                    nxt += 1
                if nxt >= n or text[nxt] in _MD_PATH_STOP:
                    break
                if new_path.match(text, nxt):
                    break
                nxt_end = _md_scan_word(text, nxt, n)
                if _md_is_standalone_model(text, nxt, nxt_end, n, rx):
                    break
                cur = nxt

            if seg_end == seg_start and not seg_has_sep:
                break
            if seg_end > seg_start:
                segments += 1
                if segments == 1:
                    first_seg = text[seg_start:seg_end]
                last_good = seg_end
            if seg_has_sep:
                while cur < n and (text[cur] == "/" or text[cur] == "\\"):
                    cur += 1
                last_good = cur
            else:
                break

        accept = False
        if is_file or is_win or is_tilde:
            accept = True
        elif is_unc:
            accept = segments >= 1
        elif is_posix:
            accept = segments >= 2 or (segments == 1 and first_seg in _MD_POSIX_ROOTS)

        if accept:
            out.append(text[pos:start])
            out.append(_MD_PATH)
            pos = last_good
        else:
            out.append(text[pos:sep_end])
            pos = sep_end

    return "".join(out)


def _md_plain(value, *, redact=True, limit=_MD_LABEL_LIMIT):
    """Return ``value`` as one safe line of plain text (no Markdown escaping)."""
    if not isinstance(value, str):
        return ""
    text = value[:_MD_RAW_LIMIT]
    rx = _md_regexes()
    text = rx["brk"].sub(" ", text)
    text = rx["cf"].sub("", text)
    text = rx["ansi"].sub("", text)
    text = rx["cf"].sub("", rx["ctl"].sub("", text))
    text = rx["ws"].sub(" ", text).strip()
    if redact:
        text = _md_redact_paths(text, rx)
        text = rx["ws"].sub(" ", text).strip()
    if limit and len(text) > limit:
        text = text[:limit - 3].rstrip() + "..."
    return text


def _md_escape(text):
    """Escape one table-cell/inline string so it cannot add columns or markup."""
    return (text.replace("\\", "\\\\").replace("|", "\\|").replace("`", "\\`")
            .replace("[", "\\[").replace("]", "\\]")
            .replace("<", "&lt;").replace(">", "&gt;"))


def _md_money(value):
    if value >= 1e12:
        return "$>1,000,000,000,000"
    return f"${value:,.2f}"


def _md_nonneg(value):
    number = _finite_float(value, default=None)
    if number is None or number < 0.0:
        return None
    return number + 0.0


def _md_rows(raw, limit):
    """Return the top ``limit`` dict rows as ``(row, cost)``, cost-descending."""
    if not isinstance(raw, (list, tuple)):
        return []
    ranked = []
    for index, row in enumerate(raw[:_MD_SCAN_MAX]):
        if isinstance(row, dict):
            cost = _md_nonneg(row.get("cost")) or 0.0
            ranked.append((-cost, index, row, cost))
    ranked.sort(key=lambda item: (item[0], item[1]))
    return [(row, cost) for _neg, _idx, row, cost in ranked[:limit]]


def _md_project_name(label, aliases, is_anon, seen):
    """Project display name; reuses ``_safe_project_label`` semantics."""
    if not isinstance(label, str):
        label = None
    try:
        if aliases is not None or is_anon:
            lookup = aliases
            if isinstance(aliases, dict):
                lookup = {key: _md_plain(val, redact=True) for key, val in aliases.items()}
            name = _safe_project_label(label, lookup, True, seen)
        else:
            clean = _md_plain(label, redact=False, limit=_MD_RAW_LIMIT) if label else label
            name = _safe_project_label(clean, None, False, seen)
    except Exception:
        name = "(no project)"
    return _md_plain(name) or "(no project)"


def _md_period(payload):
    since = _md_plain(payload.get("since"), limit=32)
    until = _md_plain(payload.get("until"), limit=32)
    if since and until:
        return since if since == until else f"{since}..{until}"
    return since or until


def _render_markdown(data, lang, aliases):
    payload = data if isinstance(data, dict) else {}
    zh = isinstance(lang, str) and lang.lower().startswith("zh")
    text = _MD_TEXT["zh" if zh else "en"]
    is_anon = (bool(payload.get("anonymize")) or bool(payload.get("anonymized"))
               or aliases is not None)
    cost_usd, total_tokens, unpriced_tokens, status = _pricing_state(payload)
    cost_usd = None if cost_usd is None else cost_usd + 0.0

    period = _md_period(payload)
    title = f"### {text['title']}"
    if period:
        title += f" ({_md_escape(period)})"
    lines = [title, ""]

    tool_seen, model_seen, project_seen = {}, {}, {}
    tables = []
    for key, source, limit in (("tools", "tools", _MD_TABLE_ROWS["tools"]),
                               ("models", "models", _MD_TABLE_ROWS["models"]),
                               ("projects", "projects", _MD_TABLE_ROWS["projects"])):
        out = []
        for row, cost in _md_rows(payload.get(source), limit):
            if key == "projects":
                name = _md_project_name(row.get("label"), aliases, is_anon, project_seen)
            else:
                seen = tool_seen if key == "tools" else model_seen
                clean = _md_plain(row.get("name"))
                name = _alias_lookup(clean if clean else None,
                                     "Tool" if key == "tools" else "Model",
                                     is_anon, seen)
                name = _md_plain(name) or "unknown"
            tokens = _md_nonneg(row.get("tokens"))
            share = _md_nonneg(row.get("share"))
            if share is None and cost_usd is not None and cost_usd > 0.0:
                share = cost / cost_usd
            if share is not None:
                share = min(share, 1.0)
            unpriced_row = (status == "unpriced"
                            or (status == "partial" and cost == 0.0 and (tokens or 0) > 0))
            spend_cell = text["unpriced"] if unpriced_row else _md_money(cost)
            share_cell = ("-" if status == "unpriced" or share is None
                          else f"{share * 100:.1f}%")
            tokens_cell = "-" if tokens is None else _fmt_tokens(int(tokens))
            out.append((_md_escape(name), tokens_cell, spend_cell, share_cell))
        if out:
            tables.append((key, out))

    if status == "empty" and not tables:
        lines.append(text["empty"])
        return "\n".join(lines)

    # overview ---------------------------------------------------------------
    if status == "unpriced":
        spend = text["unpriced_note"].format(tok=_fmt_tokens(unpriced_tokens)) \
            if unpriced_tokens > 0 else text["unpriced"]
    elif status == "partial":
        note = text["partial_note"].format(tok=_fmt_tokens(unpriced_tokens))
        spend = f"{_md_money(cost_usd)} ({note})" if not zh \
            else f"{_md_money(cost_usd)}（{note}）"
    elif cost_usd is None:
        spend = "-"
    else:
        spend = _md_money(cost_usd)
    parts = [f"**{text['tokens']}** {_fmt_tokens(total_tokens)}",
             f"**{text['spend']}** {spend}"]

    delta = None
    pct = _finite_float(payload.get("delta_pct"), default=None)
    if status not in ("unpriced", "empty") and cost_usd is not None:
        if bool(payload.get("delta_new")):
            delta = text["new"]
        elif pct is not None:
            if abs(pct) >= 1e6:
                delta = (">+" if pct > 0 else "<-") + "1000000%"
            else:
                rounded = round(pct, 1) + 0.0
                delta = "0.0%" if rounded == 0.0 else f"{rounded:+.1f}%"
            if status == "partial":
                delta += f" ({text['priced_only']})"
    if delta is not None:
        days = _non_neg_int(payload.get("days"), 0)
        label = text["vs"].format(days=days) if 0 < days <= 3660 else text["vs_plain"]
        parts.append(f"**{label}** {delta}")
    lines.append(" · ".join(parts))

    for key, rows in tables:
        head = text["head"][key]
        lines.append("")
        lines.append(f"**{text[key]}**")
        lines.append("")
        lines.append("| " + " | ".join(head) + " |")
        lines.append("| --- | ---: | ---: | ---: |")
        for row in rows:
            lines.append("| " + " | ".join(row) + " |")

    lines.append("")
    lines.append(text["footnote"])
    return "\n".join(lines)


def render_markdown(data, *, lang="en", aliases=None):
    """Render a compact, injection-safe GitHub Markdown summary card.

    Pricing honesty follows ``_pricing_state``: unpriced tokens are never shown
    as ``$0.00`` and no delta is rendered without a trustworthy spend.  Every
    free-text value is stripped of terminal/bidi/control sequences, host paths
    are masked and table-breaking characters are escaped.  English output is
    ``cp1252``-safe.
    """
    try:
        out = _render_markdown(data, lang, aliases)
    except Exception:
        zh = isinstance(lang, str) and lang.lower().startswith("zh")
        text = _MD_TEXT["zh" if zh else "en"]
        out = f"### {text['title']}\n\n{text['empty']}"
    if not (isinstance(lang, str) and lang.lower().startswith("zh")):
        out = out.encode("cp1252", "replace").decode("cp1252")
    return out


# --- Period comparison ------------------------------------------------------------

DIGEST_COMPARE_SCHEMA = "tokens.digest_compare.v1"

_CMP_STATUS_ZH = {
    "new": "新增",
    "dropped": "退出",
    "up": "上升",
    "down": "下降",
    "flat": "持平",
}

_CMP_TEXT = {
    "en": {
        "title": "AI Usage Period Comparison",
        "empty": "No usage data to compare.",
        "tokens": "Tokens",
        "spend": "Est. spend",
        "unpriced": "unpriced",
        "partial_note": (
            "> Partial pricing: unpriced tokens are excluded from spend deltas; "
            "reference prices are not actual billing."
        ),
        "footnote": "> Estimated with official reference prices, not actual billing.",
        "sections": (
            ("by_tool", "By Tool", "Tool"),
            ("by_model", "By Model", "Model"),
            ("by_project", "By Project", "Project"),
        ),
        "cols": ("Prev", "Curr", "Delta", "Spend Delta", "Status"),
        "more": "+{count} more",
        "arrow": "->",
        "dash": "-",
        "sep": ": ",
        "comma": ", ",
        "lparen": " (",
        "rparen": ")",
    },
    "zh": {
        "title": "AI 用量周期对比",
        "empty": "暂无可对比的用量数据。",
        "tokens": "Tokens",
        "spend": "参考花费",
        "unpriced": "未定价",
        "partial_note": (
            "> 部分定价提示：未定价 tokens 未计入花费差值；参考价并非实际扣费。"
        ),
        "footnote": "> 金额按官方参考价估算，不是实际扣费。",
        "sections": (
            ("by_tool", "按工具", "工具"),
            ("by_model", "按模型", "模型"),
            ("by_project", "按项目", "项目"),
        ),
        "cols": ("上期", "本期", "变化", "花费变化", "状态"),
        "more": "另有 {count} 项",
        "arrow": "→",
        "dash": "—",
        "sep": "：",
        "comma": "，",
        "lparen": "（",
        "rparen": "）",
    },
}


def _cmp_clean_zero(value):
    if value is None:
        return None
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return None
    fval = float(value)
    if not math.isfinite(fval):
        return None
    return 0.0 if fval == 0.0 else fval


def _cmp_dec(value):
    """Return a finite, float-representable non-negative Decimal or None."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, Decimal):
        if not value.is_finite():
            return None
        try:
            fval = float(value)
        except (OverflowError, ValueError):
            return None
        if not math.isfinite(fval) or value < 0:
            return None
        return Decimal(0) if value == 0 else value
    if isinstance(value, int):
        if value < 0:
            return None
        try:
            fval = float(value)
        except (OverflowError, ValueError):
            return None
        return Decimal(value) if math.isfinite(fval) else None
    if isinstance(value, float):
        if not math.isfinite(value) or value < 0.0:
            return None
        return Decimal(0) if value == 0.0 else Decimal(str(value))
    return None


def _cmp_round_dec(value, places=6):
    if value is None:
        return None
    from decimal import ROUND_HALF_UP

    try:
        if not value.is_finite():
            return None
        fval = float(value)
        if not math.isfinite(fval):
            return None
        if abs(fval) < 1e15:
            q = value.quantize(Decimal(10) ** (-places), rounding=ROUND_HALF_UP)
            fval = float(q)
        if not math.isfinite(fval):
            return None
        return 0.0 if fval == 0.0 else fval
    except (ArithmeticError, OverflowError, ValueError):
        return None


def _cmp_dec_delta(cur_dec, prev_dec, places=6):
    if cur_dec is None or prev_dec is None:
        return None
    try:
        return _cmp_round_dec(cur_dec - prev_dec, places=places)
    except (ArithmeticError, OverflowError, ValueError):
        return None


def _cmp_dec_pct(cur_dec, prev_dec, places=4):
    if cur_dec is None or prev_dec is None or prev_dec <= 0:
        return None
    try:
        pct = ((cur_dec - prev_dec) / prev_dec) * Decimal(100)
        return _cmp_round_dec(pct, places=places)
    except (ArithmeticError, OverflowError, ValueError):
        return None


def _cmp_nonneg_int(value, default=0):
    dec = _cmp_dec(value)
    if dec is None:
        return default
    try:
        fval = float(dec)
        if not math.isfinite(fval) or fval < 0.0:
            return default
        return int(fval)
    except (OverflowError, ValueError):
        return default


def _cmp_pos_int(value):
    val = _cmp_nonneg_int(value, default=0)
    return val if val > 0 else None


def _cmp_normalize_aliases(aliases):
    if aliases is None:
        return None
    if isinstance(aliases, dict):
        cleaned = {}
        for key, val in aliases.items():
            if isinstance(key, str):
                cleaned[key] = _md_plain(val, redact=True)
        return cleaned
    return aliases


def _cmp_period_label(raw_since, raw_until):
    since = _md_plain(raw_since, limit=32) if isinstance(raw_since, str) else ""
    until = _md_plain(raw_until, limit=32) if isinstance(raw_until, str) else ""
    if since and until:
        return since if since == until else f"{since}..{until}"
    return since or until or None


def _cmp_extract_period(raw):
    """Normalize a ``build_data`` or ``render_json_payload`` dict safely."""
    if not isinstance(raw, dict):
        return {
            "tokens": 0,
            "cost_dec": None,
            "cost_usd": None,
            "unpriced_tokens": 0,
            "complete": True,
            "period_days": None,
            "pricing_status": "empty",
            "has_unpriced": False,
            "period_label": None,
            "tools": [],
            "models": [],
            "projects": [],
        }

    is_json_schema = (
        isinstance(raw.get("totals"), dict)
        or isinstance(raw.get("period"), dict)
        or "schema_version" in raw
    )
    if is_json_schema:
        totals = raw.get("totals") if isinstance(raw.get("totals"), dict) else {}
        period = raw.get("period") if isinstance(raw.get("period"), dict) else {}
        since = period.get("since") if "since" in period else raw.get("since")
        until = period.get("until") if "until" in period else raw.get("until")
        period_days = _cmp_pos_int(period.get("days") if "days" in period else raw.get("days"))
        tokens = _cmp_nonneg_int(totals.get("tokens") if "tokens" in totals else raw.get("total_tokens"))
        unpriced = _cmp_nonneg_int(
            totals.get("unpriced_tokens") if "unpriced_tokens" in totals else raw.get("unpriced_tokens")
        )
        raw_cost_val = (
            totals.get("cost_usd") if "cost_usd" in totals
            else totals.get("cost") if "cost" in totals
            else raw.get("total_cost") if "total_cost" in raw
            else raw.get("cost_usd")
        )
        cost_dec = _cmp_dec(raw_cost_val)
        raw_status = totals.get("pricing_status") if isinstance(totals.get("pricing_status"), str) else None
        has_unpriced_flag = bool(totals.get("has_unpriced")) if isinstance(totals.get("has_unpriced"), bool) else False
        explicit_complete = (
            raw.get("complete") if isinstance(raw.get("complete"), bool)
            else totals.get("complete") if isinstance(totals.get("complete"), bool)
            else None
        )
    else:
        since = raw.get("since")
        until = raw.get("until")
        period_days = _cmp_pos_int(raw.get("days"))
        tokens = _cmp_nonneg_int(raw.get("total_tokens"))
        unpriced = _cmp_nonneg_int(raw.get("unpriced_tokens"))
        cost_dec = _cmp_dec(raw.get("total_cost") if "total_cost" in raw else raw.get("cost_usd"))
        raw_status = None
        has_unpriced_flag = False
        explicit_complete = raw.get("complete") if isinstance(raw.get("complete"), bool) else None

    if tokens == 0 and unpriced == 0 and (cost_dec is None or cost_dec == 0):
        pricing_status = "empty"
        final_cost_dec = Decimal(0) if cost_dec == 0 else None
        has_unpriced = has_unpriced_flag
    elif raw_status == "unpriced" or (
        unpriced > 0 and (cost_dec is None or (cost_dec == 0 and unpriced >= tokens))
    ):
        pricing_status = "unpriced"
        final_cost_dec = None
        has_unpriced = True
    elif raw_status == "partial" or unpriced > 0 or has_unpriced_flag:
        pricing_status = "partial"
        final_cost_dec = cost_dec
        has_unpriced = True
    elif cost_dec is None:
        pricing_status = "unpriced"
        final_cost_dec = None
        has_unpriced = True
    else:
        pricing_status = "priced"
        final_cost_dec = cost_dec
        has_unpriced = False

    if explicit_complete is not None:
        complete = explicit_complete and not (pricing_status == "unpriced")
    else:
        complete = not has_unpriced

    return {
        "tokens": tokens,
        "cost_dec": final_cost_dec,
        "cost_usd": _cmp_round_dec(final_cost_dec, places=6),
        "unpriced_tokens": unpriced,
        "complete": complete,
        "period_days": period_days,
        "pricing_status": pricing_status,
        "has_unpriced": has_unpriced,
        "period_label": _cmp_period_label(since, until),
        "tools": raw.get("tools") if isinstance(raw.get("tools"), (list, tuple)) else [],
        "models": raw.get("models") if isinstance(raw.get("models"), (list, tuple)) else [],
        "projects": raw.get("projects") if isinstance(raw.get("projects"), (list, tuple)) else [],
    }


def _cmp_row_map(rows, *, kind, pricing_status, aliases, is_anon, seen_map):
    """Aggregate dimension rows into ``{safe_name: {tokens, cost_dec, has_cost}}``."""
    agg = {}
    for row in rows[:_MD_SCAN_MAX]:
        if not isinstance(row, dict):
            continue
        if kind == "projects":
            raw_label = row.get("label") if "label" in row else row.get("name")
            name = _md_project_name(raw_label, aliases, is_anon, seen_map)
        else:
            prefix = "Tool" if kind == "tools" else "Model"
            clean = _md_plain(row.get("name"), redact=True)
            name = _alias_lookup(clean if clean else None, prefix, is_anon, seen_map, fallback="unknown")
            name = _md_plain(name, redact=True) or "unknown"

        tokens = _cmp_nonneg_int(row.get("tokens"), default=0)
        raw_cost = row.get("cost_usd") if "cost_usd" in row else row.get("cost")
        cost_dec = _cmp_dec(raw_cost)
        if pricing_status == "unpriced":
            cost_dec = None
        elif pricing_status == "partial" and cost_dec == 0 and tokens > 0:
            cost_dec = None

        entry = agg.get(name)
        if entry is None:
            agg[name] = {
                "tokens": tokens,
                "cost_dec": cost_dec,
                "has_unpriced_row": cost_dec is None and tokens > 0,
            }
        else:
            entry["tokens"] += tokens
            if cost_dec is not None:
                if entry["cost_dec"] is None:
                    entry["cost_dec"] = cost_dec
                else:
                    entry["cost_dec"] += cost_dec
            elif tokens > 0:
                entry["has_unpriced_row"] = True
    return agg


def _cmp_merge_dimension(cur_map, prev_map):
    names = sorted(set(cur_map) | set(prev_map))
    out = []
    for name in names:
        cur_e = cur_map.get(name)
        prev_e = prev_map.get(name)
        cur_tok = cur_e["tokens"] if cur_e is not None else 0
        prev_tok = prev_e["tokens"] if prev_e is not None else 0

        cur_cost_dec = cur_e["cost_dec"] if cur_e is not None else None
        prev_cost_dec = prev_e["cost_dec"] if prev_e is not None else None
        # Treat an absent row as $0.00 when the other period has a valid cost.
        if cur_e is None and prev_cost_dec is not None:
            cur_cost_dec = Decimal(0)
        if prev_e is None and cur_cost_dec is not None:
            prev_cost_dec = Decimal(0)

        delta_tok = cur_tok - prev_tok
        delta_tok_pct = _cmp_dec_pct(Decimal(cur_tok), Decimal(prev_tok), places=4)
        cur_cost_out = _cmp_round_dec(cur_cost_dec, places=6)
        prev_cost_out = _cmp_round_dec(prev_cost_dec, places=6)
        delta_cost_out = _cmp_dec_delta(cur_cost_dec, prev_cost_dec, places=6)

        cur_present = cur_tok > 0 or (cur_cost_out is not None and cur_cost_out > 0.0)
        prev_present = prev_tok > 0 or (prev_cost_out is not None and prev_cost_out > 0.0)
        if cur_present and not prev_present:
            row_status = "new"
        elif prev_present and not cur_present:
            row_status = "dropped"
        elif not cur_present and not prev_present:
            row_status = "flat"
        elif delta_cost_out is not None and delta_cost_out > 0.0:
            row_status = "up"
        elif delta_cost_out is not None and delta_cost_out < 0.0:
            row_status = "down"
        elif delta_tok > 0:
            row_status = "up"
        elif delta_tok < 0:
            row_status = "down"
        else:
            row_status = "flat"

        out.append({
            "name": name,
            "current_tokens": cur_tok,
            "previous_tokens": prev_tok,
            "delta_tokens": delta_tok,
            "delta_tokens_pct": delta_tok_pct,
            "current_cost_usd": cur_cost_out,
            "previous_cost_usd": prev_cost_out,
            "delta_cost_usd": delta_cost_out,
            "status": row_status,
        })

    out.sort(key=lambda r: (
        -abs(r["delta_cost_usd"] if r["delta_cost_usd"] is not None else 0.0),
        -abs(r["delta_tokens"]),
        r["name"],
    ))
    return out


def compare_digests(current_data, previous_data, *, aliases=None, anonymize=False):
    """Compare two digest payloads (``build_data`` or ``render_json_payload``).

    Pure and read-only: never mutates ``current_data``, ``previous_data`` or a
    dict ``aliases`` map.  Returns a strictly JSON-safe dict following
    ``DIGEST_COMPARE_SCHEMA`` (``allow_nan=False``, no ``-0.0``).
    """
    cur_raw_flag = isinstance(current_data, dict) and (
        bool(current_data.get("anonymize")) or bool(current_data.get("anonymized"))
    )
    prev_raw_flag = isinstance(previous_data, dict) and (
        bool(previous_data.get("anonymize")) or bool(previous_data.get("anonymized"))
    )
    is_anon = bool(anonymize) or (aliases is not None) or cur_raw_flag or prev_raw_flag
    safe_aliases = _cmp_normalize_aliases(aliases)

    cur = _cmp_extract_period(current_data)
    prev = _cmp_extract_period(previous_data)

    has_data = (
        cur["tokens"] > 0
        or prev["tokens"] > 0
        or (cur["cost_usd"] is not None and cur["cost_usd"] > 0.0)
        or (prev["cost_usd"] is not None and prev["cost_usd"] > 0.0)
    )
    pricing_partial = bool(cur["has_unpriced"] or prev["has_unpriced"])
    both_cost_valid = (
        cur["cost_dec"] is not None
        and prev["cost_dec"] is not None
        and cur["pricing_status"] != "unpriced"
        and prev["pricing_status"] != "unpriced"
    )
    delta_tokens = cur["tokens"] - prev["tokens"]
    delta_tokens_pct = _cmp_dec_pct(Decimal(cur["tokens"]), Decimal(prev["tokens"]), places=4)
    delta_cost = _cmp_dec_delta(cur["cost_dec"], prev["cost_dec"], places=6) if both_cost_valid else None
    delta_cost_pct = _cmp_dec_pct(cur["cost_dec"], prev["cost_dec"], places=4) if both_cost_valid else None

    tool_seen, model_seen, project_seen = {}, {}, {}
    by_tool = _cmp_merge_dimension(
        _cmp_row_map(cur["tools"], kind="tools", pricing_status=cur["pricing_status"],
                     aliases=safe_aliases, is_anon=is_anon, seen_map=tool_seen),
        _cmp_row_map(prev["tools"], kind="tools", pricing_status=prev["pricing_status"],
                     aliases=safe_aliases, is_anon=is_anon, seen_map=tool_seen),
    )
    by_model = _cmp_merge_dimension(
        _cmp_row_map(cur["models"], kind="models", pricing_status=cur["pricing_status"],
                     aliases=safe_aliases, is_anon=is_anon, seen_map=model_seen),
        _cmp_row_map(prev["models"], kind="models", pricing_status=prev["pricing_status"],
                     aliases=safe_aliases, is_anon=is_anon, seen_map=model_seen),
    )
    by_project = _cmp_merge_dimension(
        _cmp_row_map(cur["projects"], kind="projects", pricing_status=cur["pricing_status"],
                     aliases=safe_aliases, is_anon=is_anon, seen_map=project_seen),
        _cmp_row_map(prev["projects"], kind="projects", pricing_status=prev["pricing_status"],
                     aliases=safe_aliases, is_anon=is_anon, seen_map=project_seen),
    )

    result = {
        "schema": DIGEST_COMPARE_SCHEMA,
        "status": "ok" if has_data else "no_data",
        "pricing_partial": pricing_partial,
        "anonymized": is_anon,
        "current": {
            "tokens": cur["tokens"],
            "cost_usd": cur["cost_usd"],
            "unpriced_tokens": cur["unpriced_tokens"],
            "complete": cur["complete"],
            "period_days": cur["period_days"],
        },
        "previous": {
            "tokens": prev["tokens"],
            "cost_usd": prev["cost_usd"],
            "unpriced_tokens": prev["unpriced_tokens"],
            "complete": prev["complete"],
            "period_days": prev["period_days"],
        },
        "delta": {
            "tokens": delta_tokens,
            "tokens_pct": delta_tokens_pct,
            "cost_usd": delta_cost,
            "cost_pct": delta_cost_pct,
        },
        "by_tool": by_tool,
        "by_model": by_model,
        "by_project": by_project,
    }
    if cur["period_label"] or prev["period_label"]:
        result["periods"] = {
            "current": cur["period_label"],
            "previous": prev["period_label"],
        }
    return result


def _cmp_clamp_rows(max_rows):
    if isinstance(max_rows, bool) or not isinstance(max_rows, int):
        return 8
    return max(1, min(100, max_rows))


def _cmp_fmt_signed_tokens(value):
    number = _finite_float(value, default=None)
    if number is None:
        return "-"
    if abs(number) >= 1e12:
        return "+>1T" if number > 0.0 else "->1T"
    iv = int(number)
    if iv == 0:
        return "0"
    sign = "+" if iv > 0 else "-"
    return f"{sign}{_fmt_tokens(abs(iv))}"


def _cmp_fmt_opt_tokens(value):
    number = _finite_float(value, default=None)
    if number is None or number < 0.0:
        return None
    if number >= 1e12:
        return ">1T"
    return _fmt_tokens(int(number))


def _cmp_fmt_signed_money(value):
    number = _cmp_clean_zero(value)
    if number is None:
        return None
    if number == 0.0:
        return "$0.00"
    sign = "+" if number > 0.0 else "-"
    return f"{sign}{_md_money(abs(number))}"


def _cmp_fmt_opt_money(value):
    number = _cmp_clean_zero(value)
    if number is None or number < 0.0:
        return None
    return _md_money(number)


def _cmp_fmt_pct(value, dash):
    number = _cmp_clean_zero(value)
    if number is None:
        return dash
    if abs(number) >= 1e6:
        return (">+" if number > 0.0 else "<-") + "1000000%"
    rounded = round(number, 1)
    rounded = 0.0 if rounded == 0.0 else rounded
    return "0.0%" if rounded == 0.0 else f"{rounded:+.1f}%"


def _render_digest_comparison_markdown(comparison, lang, max_rows):
    zh = isinstance(lang, str) and lang.lower().startswith("zh")
    text = _CMP_TEXT["zh" if zh else "en"]
    limit = _cmp_clamp_rows(max_rows)
    payload = comparison if isinstance(comparison, dict) else {}

    title = f"### {text['title']}"
    periods = payload.get("periods") if isinstance(payload.get("periods"), dict) else {}
    p_prev = _md_plain(periods.get("previous"), limit=64) if isinstance(periods.get("previous"), str) else ""
    p_cur = _md_plain(periods.get("current"), limit=64) if isinstance(periods.get("current"), str) else ""
    if p_prev and p_cur:
        title += f" ({_md_escape(p_prev)} {text['arrow']} {_md_escape(p_cur)})"
    elif p_cur:
        title += f" ({_md_escape(p_cur)})"

    status = payload.get("status") if isinstance(payload.get("status"), str) else ""
    cur = payload.get("current") if isinstance(payload.get("current"), dict) else {}
    prev = payload.get("previous") if isinstance(payload.get("previous"), dict) else {}
    delta = payload.get("delta") if isinstance(payload.get("delta"), dict) else {}

    cur_tok = _cmp_fmt_opt_tokens(cur.get("tokens"))
    prev_tok = _cmp_fmt_opt_tokens(prev.get("tokens"))
    cur_cost = _cmp_fmt_opt_money(cur.get("cost_usd"))
    prev_cost = _cmp_fmt_opt_money(prev.get("cost_usd"))
    delta_tok_val = _finite_float(delta.get("tokens"), default=None)
    delta_cost_val = _cmp_clean_zero(delta.get("cost_usd"))

    has_section_rows = False
    tables = []
    for key, heading, name_col in text["sections"]:
        raw_rows = payload.get(key)
        if not isinstance(raw_rows, (list, tuple)):
            continue
        valid_rows = [row for row in raw_rows[:_MD_SCAN_MAX] if isinstance(row, dict)]
        if not valid_rows:
            continue
        has_section_rows = True
        extra = max(0, len(valid_rows) - limit)
        if len(raw_rows) > _MD_SCAN_MAX:
            extra += sum(1 for row in raw_rows[_MD_SCAN_MAX:] if isinstance(row, dict))
        rendered_rows = []
        for row in valid_rows[:limit]:
            name = _md_escape(_md_plain(row.get("name"), redact=True) or "unknown")
            r_prev = _cmp_fmt_opt_tokens(row.get("previous_tokens")) or text["dash"]
            r_cur = _cmp_fmt_opt_tokens(row.get("current_tokens")) or text["dash"]
            r_dtok = _cmp_fmt_signed_tokens(row.get("delta_tokens")) if row.get("delta_tokens") is not None else text["dash"]
            r_dcost = _cmp_fmt_signed_money(row.get("delta_cost_usd")) or text["dash"]
            raw_st = row.get("status") if isinstance(row.get("status"), str) else "flat"
            if raw_st not in _CMP_STATUS_ZH:
                raw_st = "flat"
            r_status = _CMP_STATUS_ZH[raw_st] if zh else raw_st
            rendered_rows.append((name, r_prev, r_cur, r_dtok, r_dcost, r_status))
        tables.append((heading, name_col, rendered_rows, extra))

    cur_tok_n = _finite_float(cur.get("tokens"), default=0.0) or 0.0
    prev_tok_n = _finite_float(prev.get("tokens"), default=0.0) or 0.0
    cur_cost_n = _cmp_clean_zero(cur.get("cost_usd")) or 0.0
    prev_cost_n = _cmp_clean_zero(prev.get("cost_usd")) or 0.0
    is_empty = (
        status == "no_data"
        or (not status and cur_tok_n == 0.0 and prev_tok_n == 0.0 and cur_cost_n == 0.0 and prev_cost_n == 0.0)
    )
    if is_empty and not has_section_rows:
        return f"{title}\n\n{text['empty']}"

    lines = [title, ""]

    dash = text["dash"]
    tok_prev_s = prev_tok if prev_tok is not None else dash
    tok_cur_s = cur_tok if cur_tok is not None else dash
    tok_delta_s = _cmp_fmt_signed_tokens(delta_tok_val) if delta_tok_val is not None else dash
    tok_pct_s = _cmp_fmt_pct(delta.get("tokens_pct"), dash)
    lines.append(
        f"- **{text['tokens']}**{text['sep']}{tok_prev_s} {text['arrow']} {tok_cur_s}"
        f"{text['lparen']}{tok_delta_s}{text['comma']}{tok_pct_s}{text['rparen']}"
    )

    cur_unpriced = _cmp_nonneg_int(cur.get("unpriced_tokens"), default=0)
    prev_unpriced = _cmp_nonneg_int(prev.get("unpriced_tokens"), default=0)
    cur_complete = cur.get("complete") if isinstance(cur.get("complete"), bool) else True
    prev_complete = prev.get("complete") if isinstance(prev.get("complete"), bool) else True
    pricing_partial = (
        bool(payload.get("pricing_partial"))
        or cur_unpriced > 0
        or prev_unpriced > 0
        or not cur_complete
        or not prev_complete
    )

    cost_prev_s = prev_cost if prev_cost is not None else (text["unpriced"] if prev_unpriced > 0 else dash)
    cost_cur_s = cur_cost if cur_cost is not None else (text["unpriced"] if cur_unpriced > 0 else dash)
    cost_delta_s = _cmp_fmt_signed_money(delta_cost_val) or dash
    cost_pct_s = _cmp_fmt_pct(delta.get("cost_pct"), dash)
    lines.append(
        f"- **{text['spend']}**{text['sep']}{cost_prev_s} {text['arrow']} {cost_cur_s}"
        f"{text['lparen']}{cost_delta_s}{text['comma']}{cost_pct_s}{text['rparen']}"
    )

    for heading, name_col, rows, extra in tables:
        lines.append("")
        lines.append(f"**{heading}**")
        lines.append("")
        lines.append("| " + " | ".join((name_col, *text["cols"])) + " |")
        lines.append("| --- | ---: | ---: | ---: | ---: | --- |")
        for row in rows:
            lines.append("| " + " | ".join(row) + " |")
        if extra > 0:
            lines.append(text["more"].format(count=extra))

    lines.append("")
    lines.append(text["partial_note"] if pricing_partial else text["footnote"])
    return "\n".join(lines)


def render_digest_comparison_markdown(comparison, *, lang="en", max_rows=8):
    """Render a compact, injection-safe bilingual period comparison card.

    English output uses pure ASCII templates (``->``, ``-``) and is
    ``cp1252``-safe.  Chinese output supports ``lang="zh"`` / ``"zh-CN"``.
    """
    zh = isinstance(lang, str) and lang.lower().startswith("zh")
    try:
        out = _render_digest_comparison_markdown(comparison, lang, max_rows)
    except Exception:
        text = _CMP_TEXT["zh" if zh else "en"]
        out = f"### {text['title']}\n\n{text['empty']}"
    if not zh:
        out = out.encode("cp1252", "replace").decode("cp1252")
    return out



def build_digest(records, since, until, lang="en", anonymize=False, now=None,
                 previous_since=None, previous_until=None):
    data = build_data(records, since, until, now=now,
                      previous_since=previous_since,
                      previous_until=previous_until)
    aliases = None
    if anonymize:
        from .dashboard_payload import _ReportAliases
        aliases = _ReportAliases()
    return render(data, lang=lang, aliases=aliases)


def copy_to_clipboard(text, system=None):
    """Copy ``text`` with the platform clipboard tool; False when unavailable."""
    if not system:
        platform_mod = globals().get("platform") or __getattr__("platform")
        system = platform_mod.system()
    if system == "Darwin":
        candidates = [["pbcopy"]]
    elif system.startswith("Windows"):
        candidates = [["clip"]]
    else:
        candidates = [["wl-copy"], ["xclip", "-selection", "clipboard"]]
    shutil_mod = globals().get("shutil") or __getattr__("shutil")
    subprocess_mod = globals().get("subprocess") or __getattr__("subprocess")
    for command in candidates:
        if shutil_mod.which(command[0]) is None:
            continue
        try:
            subprocess_mod.run(command, input=text.encode("utf-8"), check=True)
        except (OSError, subprocess_mod.SubprocessError):
            continue
        return True
    return False


def _print_safe(text):
    """Print text with encoding fallback so cp1252 streams never crash."""
    try:
        print(text)
    except UnicodeEncodeError:
        encoding = getattr(sys.stdout, "encoding", None) or "ascii"
        safe = text.encode(encoding, errors="replace").decode(encoding, errors="replace")
        print(safe)


def _write_text_atomic(output, text):
    """Atomically write UTF-8 text, refusing symlink or directory targets."""
    import tempfile

    expanded = os.path.expanduser(output)
    if os.path.islink(expanded):
        raise OSError("refusing to overwrite symlink")
    abs_output = os.path.abspath(expanded)
    if os.path.islink(abs_output):
        raise OSError("refusing to overwrite symlink")
    if os.path.isdir(abs_output):
        raise OSError("target is a directory")
    parent = os.path.dirname(abs_output)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=parent or ".",
            prefix=".digest-",
            suffix=".tmp",
            delete=False,
        ) as handle:
            tmp_path = handle.name
            handle.write(text)
        if os.path.islink(abs_output):
            raise OSError("refusing to overwrite symlink")
        os.replace(tmp_path, abs_output)
        tmp_path = None
    finally:
        if tmp_path is not None:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def run(args, sources, lang):
    """CLI entry point: print Markdown (or comparison) and optionally copy/write it."""
    if args.day and (args.since or args.until):
        print("--day cannot be combined with --since/--until", file=sys.stderr)
        return 2
    since, until, previous_since, previous_until = resolve_period(
        day=args.day, since=args.since, until=args.until)
    if since > until:
        print(TEXT.get(lang, TEXT["en"])["invalid_range"].format(
            since=since, until=until), file=sys.stderr)
        return 2
    if not sources:
        from . import cli
        cli._no_records_message(sources, lang=lang)
        return 1
    is_compare = bool(getattr(args, "compare", False))
    is_json = bool(getattr(args, "json", False))
    readers_mod = globals().get("readers") or __getattr__("readers")
    try:
        from . import cli
        with cli._ColdStartHint(lang, enabled=not is_json):
            records = readers_mod.read_all(sources=sources, use_cache=not args.no_cache)
    except readers_mod.CollectionIncompleteError:
        print("Local log collection is incomplete; no digest was produced.",
              file=sys.stderr)
        return 1
    if not records:
        from . import cli
        cli._no_records_message(sources, lang=lang)
        return 1
    if is_compare:
        now = datetime.now(config.TZ)
        current_data = build_data(
            records, since, until, now=now,
            previous_since=previous_since, previous_until=previous_until)
        _, _, prev_prev_since, prev_prev_until = resolve_period(
            since=previous_since, until=previous_until)
        previous_data = build_data(
            records, previous_since, previous_until, now=now,
            previous_since=prev_prev_since, previous_until=prev_prev_until)
        comparison = compare_digests(
            current_data, previous_data,
            aliases=None, anonymize=bool(args.anonymize))
        if is_json:
            import json
            rendered = json.dumps(
                comparison, ensure_ascii=False, indent=2, allow_nan=False)
            try:
                print(rendered)
            except UnicodeEncodeError:
                print(json.dumps(
                    comparison, ensure_ascii=True, indent=2, allow_nan=False))
        else:
            rendered = render_digest_comparison_markdown(comparison, lang=lang)
            _print_safe(rendered)
    else:
        rendered = build_digest(
            records, since, until, lang=lang, anonymize=args.anonymize,
            previous_since=previous_since, previous_until=previous_until)
        _print_safe(rendered)
    if args.output:
        try:
            _write_text_atomic(args.output, rendered + "\n")
        except OSError as exc:
            print(f"Could not write {args.output}: {exc}", file=sys.stderr)
            return 1
    if args.copy and not copy_to_clipboard(rendered):
        print(TEXT.get(lang, TEXT["en"])["copy_failed"], file=sys.stderr)
    return 0
