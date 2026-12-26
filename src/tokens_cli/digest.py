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
             "cost": float(row.get("cost") or 0)}
            for row in block.get("sources") or []]
    return _sorted_rows(rows, "name")


def _model_rows(block):
    rows = [{"name": row.get("model") or "unknown",
             "cost": float(row.get("cost") or 0)}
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


def run(args, sources, lang):
    """CLI entry point: print Markdown and optionally copy/write it."""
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
    readers_mod = globals().get("readers") or __getattr__("readers")
    try:
        from . import cli
        with cli._ColdStartHint(lang):
            records = readers_mod.read_all(sources=sources, use_cache=not args.no_cache)
    except readers_mod.CollectionIncompleteError:
        print("Local log collection is incomplete; no digest was produced.",
              file=sys.stderr)
        return 1
    if not records:
        from . import cli
        cli._no_records_message(sources, lang=lang)
        return 1
    markdown = build_digest(
        records, since, until, lang=lang, anonymize=args.anonymize,
        previous_since=previous_since, previous_until=previous_until)
    print(markdown)
    if args.output:
        try:
            path = os.path.expanduser(args.output)
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(markdown + "\n")
        except OSError as exc:
            print(f"Could not write {args.output}: {exc}", file=sys.stderr)
            return 1
    if args.copy and not copy_to_clipboard(markdown):
        print(TEXT.get(lang, TEXT["en"])["copy_failed"], file=sys.stderr)
    return 0
