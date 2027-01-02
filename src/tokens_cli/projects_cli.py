"""Fast, zero-git-blame local project spend and token leaderboard (`tokens projects`).

Groups local AI coding usage by project/repository basename (never full paths,
session IDs, or conversation text), reusing ``outcomes`` official reference
pricing (including local user overrides outside ``--demo`` and ``--anonymize``).
100% offline, strictly read-only, Python 3.9+, stdlib only.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, tzinfo
from decimal import Decimal, ROUND_HALF_UP
import json
import re
import sys
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple
import unicodedata
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import config, lang as lang_module, outcomes, sources as source_registry

PROJECTS_SCHEMA = 1
VALID_PERIODS = ("day", "week", "month", "all")
VALID_SORTS = ("cost", "tokens", "calls")
VALID_FORMATS = ("term", "md", "json")
DEFAULT_PERIOD = "week"
DEFAULT_SORT = "cost"
DEFAULT_FORMAT = "term"
DEFAULT_LIMIT = 15
MAX_LIMIT = 100
UNASSIGNED_KEY = "(unassigned)"

_ASCII_INT_RE = re.compile(r"^[0-9]+$")
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_CONTROL_BIDI_RE = re.compile(
    r"[\x00-\x1f\x7f-\x9f\u200e\u200f\u202a-\u202e\u2066-\u2069\ufeff]"
)
_VALUE_FLAGS_BEFORE_CMD = frozenset({
    "--since", "--until", "--days", "--weeks", "--months", "--source",
    "--output", "--timezone", "--lang", "--interval", "--port", "--format",
    "--limit", "--kind", "--theme", "--period", "--sort",
})

_TEXT: Dict[str, Dict[str, str]] = {
    "en": {
        "title": "Project spend & token leaderboard ({window})",
        "title_demo": "Project spend & token leaderboard ({window}) [Demo]",
        "empty": "No usage records found in this window.",
        "col_rank": "#",
        "col_project": "Project",
        "col_spend": "Spend",
        "col_share": "Share",
        "col_tokens": "Tokens",
        "col_calls": "Calls",
        "col_cache": "Cache",
        "col_tool": "Top Tool",
        "col_model": "Top Model",
        "unassigned": "(unassigned)",
        "unpriced": "unpriced",
        "dash": "—",
        "summary": "Total: {projects} projects · {tokens} tokens · {calls} calls · Est. spend {spend}",
        "unpriced_note": "Note: {tokens} tokens have no official reference rate and are excluded from USD totals.",
        "truncated_note": "Showing top {shown} of {total} projects (sorted by {sort}).",
        "estimate_note": "Estimated with official reference rates, not actual billing.",
        "demo_note": "Synthetic demo dataset (no local logs were read).",
        "err_flag": "invalid argument: {detail}",
        "err_incomplete": "Local log collection is incomplete; project totals could not be computed.",
        "help": (
            "usage: tokens projects [options]\n\n"
            "Show a fast local spend & token leaderboard grouped by project basename.\n\n"
            "options:\n"
            "  --period day|week|month|all   Date window (default: week)\n"
            "  --since DATE                  Inclusive start date (YYYY-MM-DD or relative)\n"
            "  --until DATE                  Inclusive end date (YYYY-MM-DD or relative)\n"
            "  --sort cost|tokens|calls      Ranking metric (default: cost)\n"
            "  --limit N                     Max projects to show, 1..100 (default: 15)\n"
            "  --source NAME                 Filter source (repeatable)\n"
            "  --format term|md|json         Output format (default: term)\n"
            "  --json                        Shorthand for --format json\n"
            "  --anonymize                   Pseudonymize project, tool, and model names\n"
            "  --demo                        Render deterministic synthetic data offline\n"
            "  --timezone ZONE               IANA timezone (e.g. UTC, Asia/Shanghai)\n"
            "  --lang en|zh                  Output language\n"
            "  --no-cache                    Bypass local reader cache\n"
            "  -h, --help                    Show this help message and exit\n"
        ),
    },
    "zh": {
        "title": "项目花费与 Token 排行榜（{window}）",
        "title_demo": "项目花费与 Token 排行榜（{window}）[示例]",
        "empty": "该时间范围内暂无用量记录。",
        "col_rank": "#",
        "col_project": "项目",
        "col_spend": "估算花费",
        "col_share": "占比",
        "col_tokens": "Token",
        "col_calls": "调用",
        "col_cache": "缓存读",
        "col_tool": "主工具",
        "col_model": "主模型",
        "unassigned": "（未归属）",
        "unpriced": "待定价",
        "dash": "—",
        "summary": "汇总：{projects} 个项目 · {tokens} token · {calls} 次调用 · 估算花费 {spend}",
        "unpriced_note": "说明：另有 {tokens} token 暂无官方参考价，未计入美元总额。",
        "truncated_note": "已显示前 {shown} / 共 {total} 个项目（按 {sort} 排序）。",
        "estimate_note": "按官方参考单价估算，非实际账单。",
        "demo_note": "当前为离线合成示例数据，未读取任何本地日志。",
        "err_flag": "参数无效：{detail}",
        "err_incomplete": "本地日志采集不完整，无法计算项目汇总。",
        "help": (
            "用法：tokens projects [选项]\n\n"
            "按项目目录名快速汇总本地 AI 编程花费与 Token 排行榜（不运行 git blame）。\n\n"
            "选项：\n"
            "  --period day|week|month|all   统计窗口（默认：week）\n"
            "  --since DATE                  起始日期（含，YYYY-MM-DD 或相对日期）\n"
            "  --until DATE                  结束日期（含，YYYY-MM-DD 或相对日期）\n"
            "  --sort cost|tokens|calls      排序口径（默认：cost）\n"
            "  --limit N                     最多显示项目数，1..100（默认：15）\n"
            "  --source NAME                 按工具源筛选（可重复）\n"
            "  --format term|md|json         输出格式（默认：term）\n"
            "  --json                        等同于 --format json\n"
            "  --anonymize                   对项目、工具与模型名做假名化\n"
            "  --demo                        使用离线合成示例数据\n"
            "  --timezone ZONE               IANA 时区（如 UTC、Asia/Shanghai）\n"
            "  --lang en|zh                  输出语言\n"
            "  --no-cache                    忽略本地解析缓存\n"
            "  -h, --help                    显示此帮助并退出\n"
        ),
    },
}


def _t(lang: str, key: str, **kwargs: Any) -> str:
    table = _TEXT["zh"] if lang == "zh" else _TEXT["en"]
    template = table.get(key, _TEXT["en"][key])
    return template.format(**kwargs) if kwargs else template


def _sanitize_label(value: Any, max_len: int = 80) -> str:
    if not isinstance(value, str):
        return ""
    cleaned = _CONTROL_BIDI_RE.sub("", value).strip()
    if len(cleaned) > max_len:
        cleaned = cleaned[: max_len - 1] + "…"
    return cleaned


def _project_basename(cwd: Any) -> Optional[str]:
    if not isinstance(cwd, str):
        return None
    cleaned = cwd.strip().replace("\\", "/").rstrip("/")
    if not cleaned:
        return None
    if len(cleaned) == 2 and cleaned[1] == ":" and cleaned[0].isalpha():
        return None
    base = _sanitize_label(cleaned.rsplit("/", 1)[-1], max_len=64)
    if not base or base in (".", ".."):
        return None
    return base


def _resolve_tz(tz_name: Optional[str]) -> Tuple[tzinfo, str]:
    if tz_name is None:
        return config.TZ, getattr(config, "TZ_NAME", "local")
    if not isinstance(tz_name, str) or not tz_name.strip():
        raise ValueError("timezone must be a non-empty IANA zone name")
    clean = tz_name.strip()
    try:
        return ZoneInfo(clean), clean
    except (ZoneInfoNotFoundError, KeyError, ValueError):
        raise ValueError(f"unknown timezone: {clean}")


def _record_day(record: Dict[str, Any], tz: tzinfo) -> Optional[str]:
    ts = record.get("ts")
    if isinstance(ts, str) and ts:
        try:
            iso = ts[:-1] + "+00:00" if ts.endswith("Z") else ts
            dt = datetime.fromisoformat(iso)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=tz)
            else:
                dt = dt.astimezone(tz)
            return dt.date().isoformat()
        except ValueError:
            pass
    raw_date = record.get("date")
    if isinstance(raw_date, str) and _ISO_DATE_RE.match(raw_date):
        return raw_date
    return None


def _safe_nonneg_int(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return 0
    return value


def _round_usd(amount: Decimal) -> float:
    return float(amount.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP))


def _format_usd(amount: Optional[float], lang: str, partial: bool = False) -> str:
    if amount is None:
        return _t(lang, "unpriced")
    prefix = "~" if partial else ""
    if amount >= 100:
        return f"{prefix}${amount:,.2f}"
    if amount >= 1 or amount == 0:
        return f"{prefix}${amount:.2f}"
    if amount >= 0.01:
        return f"{prefix}${amount:.3f}"
    return f"{prefix}${amount:.4f}"


def _format_tokens(count: int) -> str:
    if count >= 1_000_000_000:
        return f"{count / 1_000_000_000:.2f}B"
    if count >= 1_000_000:
        return f"{count / 1_000_000:.2f}M"
    if count >= 1_000:
        return f"{count / 1_000:.1f}K"
    return str(count)


def _display_width(text: str) -> int:
    width = 0
    for ch in text:
        width += 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
    return width


def _pad(text: str, width: int, align: str = "left") -> str:
    gap = max(0, width - _display_width(text))
    return (" " * gap + text) if align == "right" else (text + " " * gap)


def _escape_md(text: str) -> str:
    return (
        text.replace("\\", "\\\\")
        .replace("|", "\\|")
        .replace("`", "\\`")
        .replace("\r", " ")
        .replace("\n", " ")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


def _safe_write(text: str, stream: Any = None) -> None:
    out = sys.stdout if stream is None else stream
    enc = getattr(out, "encoding", None) or "utf-8"
    try:
        out.write(text)
    except UnicodeEncodeError:
        safe = text.encode(enc, errors="replace").decode(enc, errors="replace")
        out.write(safe)


def _source_label(source: str) -> str:
    entry = source_registry.BY_NAME.get(source)
    return entry.label if entry is not None else _sanitize_label(source, 32) or "unknown"


def _demo_records(
    today_date: date,
    tz: tzinfo,
    sources: Optional[Sequence[str]] = None,
) -> List[Dict[str, Any]]:
    """Deterministic offline synthetic multi-project workload (never reads disk)."""
    specs = [
        ("payments-api", "claude", "claude-sonnet-4.6", 0, 180_000, 32_000, 920_000, 45_000, "demo-s1"),
        ("payments-api", "claude", "claude-sonnet-4.6", 1, 140_000, 26_000, 740_000, 30_000, "demo-s2"),
        ("payments-api", "codex", "gpt-5.3-codex", 2, 100_000, 22_000, 120_000, 0, "demo-s3"),
        ("mobile-app", "codex", "gpt-5.3-codex", 0, 80_000, 24_000, 110_000, 0, "demo-s4"),
        ("mobile-app", "gemini", "gemini-2.5-pro", 3, 110_000, 19_000, 150_000, 0, "demo-s5"),
        ("docs-site", "opencode", "deepseek-v4-pro", 1, 120_000, 18_000, 80_000, 0, "demo-s6"),
        ("ml-pipeline", "pi", "claude-sonnet-4.6", 4, 90_000, 15_000, 240_000, 10_000, "demo-s7"),
        (None, "qwen", "demo-unpriced-preview", 0, 40_000, 8_000, 0, 0, "demo-s8"),
    ]
    if sources:
        # Extended synthetic sources are included only when explicitly requested
        # so the default `--demo` 8-record baseline stays unchanged. CCR has no
        # cwd/session in real ccr_usage.py, so keep proj=None and session=None.
        extended_specs = [
            ("orbit-notes", "antigravity", "gemini-4-neon", 0, 95_000, 17_000, 210_000, 0, "demo-s9"),
            ("quiet-api", "cline", "claude-sonnet-5.5", 0, 110_000, 21_000, 320_000, 18_000, "demo-s10"),
            (None, "ccr", "glm-5.4", 0, 85_000, 16_000, 260_000, 12_000, None),
            (None, "ccr", "deepseek-v4-flash", 1, 60_000, 12_000, 140_000, 0, None),
        ]
        requested = {str(s).strip().lower() for s in sources}
        specs = specs + [row for row in extended_specs if row[1] in requested]
    out: List[Dict[str, Any]] = []
    for idx, (proj, src, model, offset, non_cached_inp, out_tok, cr, cw, sid) in enumerate(specs):
        day = today_date - timedelta(days=offset)
        parts = [non_cached_inp, out_tok, cr, cw, 0]
        total = sum(parts)
        ts = datetime(day.year, day.month, day.day, 10 + (idx % 6), 15, tzinfo=tz).isoformat()
        rec: Dict[str, Any] = {
            "source": src,
            "ts": ts,
            "date": day.isoformat(),
            "model": model,
            "input": (
                non_cached_inp
                if src in ("claude", "opencode", "pi", "antigravity", "cline", "ccr")
                else (non_cached_inp + cr)
            ),
            "output": out_tok,
            "cache_read": cr,
            "cache_write": cw,
            "total": total,
            "session": sid,
            "billing": {"v": 1, "uncertain": False, "parts": parts},
        }
        if proj is not None:
            rec["cwd"] = f"/demo/{proj}"
        out.append(rec)
    return out


def _resolve_window(
    period: str,
    since: Optional[str],
    until: Optional[str],
    today_date: date,
) -> Tuple[Optional[str], Optional[str]]:
    if since is not None or until is not None:
        eff_since = since
        eff_until = until if until is not None else today_date.isoformat()
        if eff_since is not None and eff_until is not None and eff_since > eff_until:
            raise ValueError(f"start date ({eff_since}) is after end date ({eff_until})")
        return eff_since, eff_until
    if period == "all":
        return None, None
    days_map = {"day": 1, "week": 7, "month": 30}
    span = days_map[period]
    start = today_date - timedelta(days=span - 1)
    return start.isoformat(), today_date.isoformat()


def _price_buckets(
    priced_buckets: Dict[Any, List[int]],
    rates_table: Optional[Dict[str, Tuple[Optional[Decimal], ...]]] = None,
) -> Decimal:
    from collections.abc import Mapping

    million = Decimal(1_000_000)
    total = Decimal(0)
    for key, part_sums in priced_buckets.items():
        if isinstance(key, tuple) and len(key) == 2:
            _model, rates = key
        elif not isinstance(rates_table, Mapping):
            rates = None
        elif isinstance(key, dict):
            rates = outcomes._record_rates(key, rates_table)
        else:
            rates = outcomes._record_rates({"model": key}, rates_table)
        if not rates:
            continue
        for part, rate in zip(part_sums, rates):
            if rate is not None and part:
                total += Decimal(part) * rate / million
    return total


def build_projects(
    records: Iterable[Dict[str, Any]],
    *,
    period: str = DEFAULT_PERIOD,
    since: Optional[str] = None,
    until: Optional[str] = None,
    sources: Optional[Sequence[str]] = None,
    sort_by: str = DEFAULT_SORT,
    limit: int = DEFAULT_LIMIT,
    today: Optional[date] = None,
    tz_name: Optional[str] = None,
    anonymize: bool = False,
    demo: bool = False,
) -> Dict[str, Any]:
    """Pure offline aggregation of local usage grouped by project basename."""
    if period not in VALID_PERIODS:
        raise ValueError(f"invalid period: {period}")
    if sort_by not in VALID_SORTS:
        raise ValueError(f"invalid sort: {sort_by}")
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1 or limit > MAX_LIMIT:
        raise ValueError(f"limit must be an integer between 1 and {MAX_LIMIT}")

    tz, resolved_tz_name = _resolve_tz(tz_name)
    today_date = today if isinstance(today, date) else datetime.now(tz).date()
    eff_since, eff_until = _resolve_window(period, since, until, today_date)

    allowed_sources: Optional[set] = None
    normalized_sources: List[str] = []
    if sources:
        allowed_sources = set()
        for src in sources:
            key = str(src).strip().lower()
            if key not in source_registry.BY_NAME:
                raise ValueError(f"unknown source: {src}")
            if key not in allowed_sources:
                allowed_sources.add(key)
                normalized_sources.append(key)

    if demo:
        rates_table = outcomes._builtin_reference_rates()
    else:
        try:
            rates_table = outcomes._reference_rates(include_overrides=not anonymize)
        except TypeError:
            rates_table = outcomes._reference_rates()

    buckets: Dict[str, Dict[str, Any]] = {}
    total_tokens = 0
    total_calls = 0
    total_cache_read = 0
    total_unpriced_tokens = 0
    total_priced_calls = 0
    total_cost_dec = Decimal(0)

    for record in records:
        if not isinstance(record, dict):
            continue
        source = str(record.get("source") or "unknown").strip().lower()
        if allowed_sources is not None and source not in allowed_sources:
            continue
        rec_day = _record_day(record, tz)
        if rec_day is None:
            continue
        if eff_since is not None and rec_day < eff_since:
            continue
        if eff_until is not None and rec_day > eff_until:
            continue

        total = _safe_nonneg_int(record.get("total"))
        cache_read = min(_safe_nonneg_int(record.get("cache_read")), total)
        raw_model = record.get("model") if isinstance(record.get("model"), str) else ""
        model = _sanitize_label(raw_model, max_len=96) or "unknown"
        base = _project_basename(record.get("cwd"))
        proj_key = base if base is not None else UNASSIGNED_KEY
        is_unassigned = base is None

        entry = buckets.get(proj_key)
        if entry is None:
            entry = buckets[proj_key] = {
                "project": proj_key,
                "unassigned": is_unassigned,
                "tokens": 0,
                "calls": 0,
                "cache_read": 0,
                "unpriced_tokens": 0,
                "priced_calls": 0,
                "days": set(),
                "sessions": set(),
                "tool_tokens": {},
                "model_tokens": {},
                "priced_buckets": {},
            }

        entry["tokens"] += total
        entry["calls"] += 1
        entry["cache_read"] += cache_read
        entry["days"].add(rec_day)
        sid = record.get("session") or record.get("native_session")
        if isinstance(sid, str) and sid:
            entry["sessions"].add((source, sid))
        entry["tool_tokens"][source] = entry["tool_tokens"].get(source, 0) + total
        entry["model_tokens"][model] = entry["model_tokens"].get(model, 0) + total

        total_tokens += total
        total_calls += 1
        total_cache_read += cache_read

        parts, resolved_rates = outcomes._model_rates(record, rates_table)
        if parts is None or resolved_rates is None:
            entry["unpriced_tokens"] += total
            total_unpriced_tokens += total
        else:
            entry["priced_calls"] += 1
            total_priced_calls += 1
            pb_key = (raw_model, tuple(resolved_rates))
            pb = entry["priced_buckets"].get(pb_key)
            if pb is None:
                entry["priced_buckets"][pb_key] = list(parts)
            else:
                for i, part in enumerate(parts):
                    pb[i] += part

    rows_raw: List[Dict[str, Any]] = []
    for entry in buckets.values():
        has_priced = entry["priced_calls"] > 0
        cost_dec = _price_buckets(entry["priced_buckets"], rates_table) if has_priced else None
        if cost_dec is not None:
            total_cost_dec += cost_dec
        top_tool = max(
            entry["tool_tokens"].items(),
            key=lambda kv: (kv[1], kv[0]),
        )[0] if entry["tool_tokens"] else "unknown"
        top_model = max(
            entry["model_tokens"].items(),
            key=lambda kv: (kv[1], kv[0]),
        )[0] if entry["model_tokens"] else "unknown"
        cache_pct = (
            round((entry["cache_read"] / entry["tokens"]) * 100.0, 1)
            if entry["tokens"] > 0 else None
        )
        rows_raw.append({
            "project": entry["project"],
            "unassigned": entry["unassigned"],
            "cost_dec": cost_dec,
            "cost_usd": _round_usd(cost_dec) if cost_dec is not None else None,
            "partial_pricing": bool(has_priced and entry["unpriced_tokens"] > 0),
            "unpriced_tokens": entry["unpriced_tokens"],
            "tokens": entry["tokens"],
            "calls": entry["calls"],
            "sessions": len(entry["sessions"]),
            "active_days": len(entry["days"]),
            "cache_hit_pct": cache_pct,
            "top_tool": top_tool,
            "top_model": top_model,
        })

    if sort_by == "cost":
        rows_raw.sort(
            key=lambda r: (
                0 if r["cost_dec"] is not None else 1,
                -(r["cost_dec"] if r["cost_dec"] is not None else Decimal(-1)),
                -r["tokens"],
                -r["calls"],
                r["project"],
            )
        )
    elif sort_by == "tokens":
        rows_raw.sort(key=lambda r: (-r["tokens"], -r["calls"], r["project"]))
    else:
        rows_raw.sort(key=lambda r: (-r["calls"], -r["tokens"], r["project"]))

    total_cost_usd = _round_usd(total_cost_dec) if total_priced_calls > 0 else None
    tool_aliases: Dict[str, str] = {}
    model_aliases: Dict[str, str] = {}
    proj_rank = 0

    projects_out: List[Dict[str, Any]] = []
    for idx, row in enumerate(rows_raw[:limit], start=1):
        name = row["project"]
        top_tool = row["top_tool"]
        top_model = row["top_model"]
        if anonymize:
            if not row["unassigned"]:
                proj_rank += 1
                name = f"project-{proj_rank}"
            if top_tool not in tool_aliases:
                tool_aliases[top_tool] = f"tool-{len(tool_aliases) + 1}"
            top_tool = tool_aliases[top_tool]
            if top_model not in model_aliases:
                model_aliases[top_model] = f"model-{len(model_aliases) + 1}"
            top_model = model_aliases[top_model]

        cost_share = (
            round(float(row["cost_dec"] / total_cost_dec * Decimal(100)), 1)
            if row["cost_dec"] is not None and total_cost_dec > 0
            else None
        )
        token_share = (
            round((row["tokens"] / total_tokens) * 100.0, 1)
            if total_tokens > 0 else 0.0
        )
        projects_out.append({
            "rank": idx,
            "project": name,
            "unassigned": row["unassigned"],
            "cost_usd": row["cost_usd"],
            "cost_share_pct": cost_share,
            "partial_pricing": row["partial_pricing"],
            "unpriced_tokens": row["unpriced_tokens"],
            "tokens": row["tokens"],
            "token_share_pct": token_share,
            "calls": row["calls"],
            "sessions": row["sessions"],
            "active_days": row["active_days"],
            "cache_hit_pct": row["cache_hit_pct"],
            "top_tool": top_tool,
            "top_model": top_model,
        })

    return {
        "schema": PROJECTS_SCHEMA,
        "period": "custom" if (since is not None or until is not None) else period,
        "sort": sort_by,
        "limit": limit,
        "anonymized": bool(anonymize),
        "demo": bool(demo),
        "sources_filter": [] if anonymize else normalized_sources,
        "window": {
            "since": eff_since,
            "until": eff_until,
            "timezone": resolved_tz_name,
        },
        "totals": {
            "projects_total": len(rows_raw),
            "projects_shown": len(projects_out),
            "cost_usd": total_cost_usd,
            "partial_pricing": bool(total_priced_calls > 0 and total_unpriced_tokens > 0),
            "tokens": total_tokens,
            "unpriced_tokens": total_unpriced_tokens,
            "calls": total_calls,
            "cache_hit_pct": (
                round((total_cache_read / total_tokens) * 100.0, 1)
                if total_tokens > 0 else None
            ),
        },
        "projects": projects_out,
    }


def _window_label(payload: Dict[str, Any], lang: str) -> str:
    win = payload["window"]
    since_val = win.get("since")
    until_val = win.get("until")
    if since_val and until_val:
        return since_val if since_val == until_val else f"{since_val} ~ {until_val}"
    if since_val:
        return f"{since_val} ~"
    if until_val:
        return f"~ {until_val}"
    return "全部历史" if lang == "zh" else "All history"


def _row_project_display(row: Dict[str, Any], lang: str) -> str:
    if row.get("unassigned"):
        return _t(lang, "unassigned")
    return str(row.get("project") or _t(lang, "unassigned"))


def _row_tool_display(row: Dict[str, Any], anonymized: bool) -> str:
    raw = str(row.get("top_tool") or "unknown")
    return raw if anonymized else _source_label(raw)


def format_term(payload: Dict[str, Any], lang: str = "en") -> str:
    win = _window_label(payload, lang)
    title_key = "title_demo" if payload.get("demo") else "title"
    lines: List[str] = [_t(lang, title_key, window=win)]
    rows = payload.get("projects") or []
    totals = payload["totals"]
    if not rows:
        lines.append(_t(lang, "empty"))
        if payload.get("demo"):
            lines.append(_t(lang, "demo_note"))
        return "\n".join(lines) + "\n"

    headers = [
        _t(lang, "col_rank"),
        _t(lang, "col_project"),
        _t(lang, "col_spend"),
        _t(lang, "col_share"),
        _t(lang, "col_tokens"),
        _t(lang, "col_calls"),
        _t(lang, "col_cache"),
        _t(lang, "col_tool"),
        _t(lang, "col_model"),
    ]
    aligns = ("right", "left", "right", "right", "right", "right", "right", "left", "left")
    anon = bool(payload.get("anonymized"))
    dash = _t(lang, "dash")

    table_rows: List[List[str]] = []
    for row in rows:
        share_pct = row["cost_share_pct"] if payload["sort"] == "cost" else row["token_share_pct"]
        share_str = f"{share_pct:.1f}%" if share_pct is not None else dash
        cache_str = f"{row['cache_hit_pct']:.1f}%" if row["cache_hit_pct"] is not None else dash
        table_rows.append([
            str(row["rank"]),
            _row_project_display(row, lang),
            _format_usd(row["cost_usd"], lang, partial=bool(row["partial_pricing"])),
            share_str,
            _format_tokens(row["tokens"]),
            str(row["calls"]),
            cache_str,
            _row_tool_display(row, anon),
            str(row["top_model"]),
        ])

    widths = [_display_width(h) for h in headers]
    for r in table_rows:
        for i, cell in enumerate(r):
            widths[i] = max(widths[i], _display_width(cell))

    lines.append("  ".join(_pad(h, widths[i], aligns[i]) for i, h in enumerate(headers)))
    lines.append("  ".join("-" * w for w in widths))
    for r in table_rows:
        lines.append("  ".join(_pad(cell, widths[i], aligns[i]) for i, cell in enumerate(r)))

    lines.append("")
    lines.append(
        _t(
            lang,
            "summary",
            projects=totals["projects_total"],
            tokens=_format_tokens(totals["tokens"]),
            calls=totals["calls"],
            spend=_format_usd(totals["cost_usd"], lang, partial=bool(totals["partial_pricing"])),
        )
    )
    if totals["projects_total"] > totals["projects_shown"]:
        lines.append(
            _t(
                lang,
                "truncated_note",
                shown=totals["projects_shown"],
                total=totals["projects_total"],
                sort=payload["sort"],
            )
        )
    if totals["unpriced_tokens"] > 0:
        lines.append(_t(lang, "unpriced_note", tokens=_format_tokens(totals["unpriced_tokens"])))
    lines.append(_t(lang, "estimate_note"))
    if payload.get("demo"):
        lines.append(_t(lang, "demo_note"))
    return "\n".join(lines) + "\n"


def format_md(payload: Dict[str, Any], lang: str = "en") -> str:
    win = _window_label(payload, lang)
    title_key = "title_demo" if payload.get("demo") else "title"
    lines: List[str] = [f"### {_escape_md(_t(lang, title_key, window=win))}", ""]
    rows = payload.get("projects") or []
    totals = payload["totals"]
    if not rows:
        lines.append(_t(lang, "empty"))
        return "\n".join(lines) + "\n"

    headers = [
        _t(lang, "col_rank"),
        _t(lang, "col_project"),
        _t(lang, "col_spend"),
        _t(lang, "col_share"),
        _t(lang, "col_tokens"),
        _t(lang, "col_calls"),
        _t(lang, "col_cache"),
        _t(lang, "col_tool"),
        _t(lang, "col_model"),
    ]
    lines.append("| " + " | ".join(_escape_md(h) for h in headers) + " |")
    lines.append("| ---: | :--- | ---: | ---: | ---: | ---: | ---: | :--- | :--- |")
    anon = bool(payload.get("anonymized"))
    dash = _t(lang, "dash")
    for row in rows:
        share_pct = row["cost_share_pct"] if payload["sort"] == "cost" else row["token_share_pct"]
        share_str = f"{share_pct:.1f}%" if share_pct is not None else dash
        cache_str = f"{row['cache_hit_pct']:.1f}%" if row["cache_hit_pct"] is not None else dash
        cells = [
            str(row["rank"]),
            _escape_md(_row_project_display(row, lang)),
            _escape_md(_format_usd(row["cost_usd"], lang, partial=bool(row["partial_pricing"]))),
            share_str,
            _format_tokens(row["tokens"]),
            str(row["calls"]),
            cache_str,
            _escape_md(_row_tool_display(row, anon)),
            _escape_md(str(row["top_model"])),
        ]
        lines.append("| " + " | ".join(cells) + " |")

    lines.append("")
    lines.append(
        _escape_md(
            _t(
                lang,
                "summary",
                projects=totals["projects_total"],
                tokens=_format_tokens(totals["tokens"]),
                calls=totals["calls"],
                spend=_format_usd(totals["cost_usd"], lang, partial=bool(totals["partial_pricing"])),
            )
        )
    )
    if totals["unpriced_tokens"] > 0:
        lines.append(
            _escape_md(_t(lang, "unpriced_note", tokens=_format_tokens(totals["unpriced_tokens"])))
        )
    if payload.get("demo"):
        lines.append(_escape_md(_t(lang, "demo_note")))
    return "\n".join(lines) + "\n"


def _strip_cmd_token(raw_argv: Sequence[str]) -> List[str]:
    out: List[str] = []
    skipped = False
    i = 0
    argv = list(raw_argv)
    while i < len(argv):
        tok = argv[i]
        if not skipped and tok == "projects":
            skipped = True
            i += 1
            continue
        if not skipped and tok in _VALUE_FLAGS_BEFORE_CMD and i + 1 < len(argv):
            out.append(tok)
            out.append(argv[i + 1])
            i += 2
            continue
        out.append(tok)
        i += 1
    return out


def _detect_early_lang(argv: Sequence[str]) -> str:
    for i, tok in enumerate(argv):
        if tok == "--lang" and i + 1 < len(argv):
            cand = argv[i + 1].strip().lower()
            if cand in ("en", "zh"):
                return cand
        elif tok.startswith("--lang="):
            cand = tok.split("=", 1)[1].strip().lower()
            if cand in ("en", "zh"):
                return cand
    return lang_module.resolve_lang(None)


def _parse_strict_limit(raw: str) -> int:
    if not isinstance(raw, str) or not _ASCII_INT_RE.fullmatch(raw):
        raise ValueError(f"--limit must be an ASCII positive integer between 1 and {MAX_LIMIT}")
    val = int(raw)
    if val < 1 or val > MAX_LIMIT:
        raise ValueError(f"--limit must be between 1 and {MAX_LIMIT}")
    return val


def _parse_date_flag(raw: str, bound: str, today_date: date) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError(f"--{bound} requires a date")
    from . import cli as cli_module
    parsed = cli_module.parse_relative_date(raw.strip(), today_date, bound=bound)
    if parsed is None:
        raise ValueError(f"invalid --{bound} date: {raw}")
    return parsed


def _parse_argv(argv: Sequence[str]) -> Dict[str, Any]:
    opts: Dict[str, Any] = {
        "help": False,
        "period": DEFAULT_PERIOD,
        "since": None,
        "until": None,
        "sort": DEFAULT_SORT,
        "limit": DEFAULT_LIMIT,
        "sources": [],
        "format": None,
        "json_flag": False,
        "anonymize": False,
        "demo": False,
        "timezone": None,
        "lang": None,
        "no_cache": False,
    }
    i = 0
    tokens = list(argv)
    while i < len(tokens):
        tok = tokens[i]
        if tok in ("-h", "--help"):
            opts["help"] = True
            i += 1
            continue
        if tok == "--json":
            opts["json_flag"] = True
            i += 1
            continue
        if tok == "--anonymize":
            opts["anonymize"] = True
            i += 1
            continue
        if tok == "--demo":
            opts["demo"] = True
            i += 1
            continue
        if tok == "--no-cache":
            opts["no_cache"] = True
            i += 1
            continue

        if "=" in tok and tok.startswith("--"):
            flag, val = tok.split("=", 1)
        else:
            flag, val = tok, None

        if flag in ("--period", "--since", "--until", "--sort", "--limit",
                    "--source", "--format", "--timezone", "--lang"):
            if val is None:
                if i + 1 >= len(tokens):
                    raise ValueError(f"{flag} requires a value")
                val = tokens[i + 1]
                i += 2
            else:
                i += 1
            if flag == "--period":
                low = val.strip().lower()
                if low not in VALID_PERIODS:
                    raise ValueError(f"invalid --period: {val} (expected day|week|month|all)")
                opts["period"] = low
            elif flag == "--since":
                opts["since"] = val
            elif flag == "--until":
                opts["until"] = val
            elif flag == "--sort":
                low = val.strip().lower()
                if low not in VALID_SORTS:
                    raise ValueError(f"invalid --sort: {val} (expected cost|tokens|calls)")
                opts["sort"] = low
            elif flag == "--limit":
                opts["limit"] = _parse_strict_limit(val)
            elif flag == "--source":
                low = val.strip().lower()
                if low not in source_registry.BY_NAME:
                    raise ValueError(f"unknown --source: {val}")
                opts["sources"].append(low)
            elif flag == "--format":
                low = val.strip().lower()
                if low not in VALID_FORMATS:
                    raise ValueError(f"invalid --format: {val} (expected term|md|json)")
                opts["format"] = low
            elif flag == "--timezone":
                _resolve_tz(val)
                opts["timezone"] = val.strip()
            elif flag == "--lang":
                low = val.strip().lower()
                if low not in ("en", "zh"):
                    raise ValueError(f"invalid --lang: {val} (expected en|zh)")
                opts["lang"] = low
            continue

        raise ValueError(f"unrecognized argument: {tok}")

    if opts["json_flag"] and opts["format"] not in (None, "json"):
        raise ValueError("cannot combine --json with --format " + str(opts["format"]))
    opts["format"] = "json" if opts["json_flag"] else (opts["format"] or DEFAULT_FORMAT)
    return opts


def run_cli(
    raw_argv: Sequence[str],
    *,
    records_loader: Optional[Callable[..., Any]] = None,
    today: Optional[date] = None,
) -> int:
    """CLI entrypoint for `tokens projects`."""
    args = _strip_cmd_token(raw_argv)
    early_lang = _detect_early_lang(args)
    try:
        opts = _parse_argv(args)
    except ValueError as exc:
        _safe_write(_t(early_lang, "err_flag", detail=str(exc)) + "\n", sys.stderr)
        return 2

    lang = lang_module.resolve_lang(opts["lang"])
    if opts["help"]:
        _safe_write(_t(lang, "help"), sys.stdout)
        return 0

    tz, _tz_name = _resolve_tz(opts["timezone"])
    today_date = today if isinstance(today, date) else datetime.now(tz).date()

    try:
        eff_since = _parse_date_flag(opts["since"], "since", today_date) if opts["since"] is not None else None
        eff_until = _parse_date_flag(opts["until"], "until", today_date) if opts["until"] is not None else None
        _resolve_window(opts["period"], eff_since, eff_until, today_date)
    except ValueError as exc:
        _safe_write(_t(lang, "err_flag", detail=str(exc)) + "\n", sys.stderr)
        return 2

    if opts["demo"]:
        records = _demo_records(today_date, tz, sources=opts["sources"] or None)
    else:
        if records_loader is not None:
            records = records_loader(
                sources=opts["sources"] or None,
                use_cache=not opts["no_cache"],
            )
        else:
            from . import readers
            try:
                records = readers.read_all(
                    sources=opts["sources"] or None,
                    use_cache=not opts["no_cache"],
                    strict=True,
                )
            except readers.CollectionIncompleteError:
                _safe_write(_t(lang, "err_incomplete") + "\n", sys.stderr)
                return 1

    payload = build_projects(
        records,
        period=opts["period"],
        since=eff_since,
        until=eff_until,
        sources=opts["sources"] or None,
        sort_by=opts["sort"],
        limit=opts["limit"],
        today=today_date,
        tz_name=opts["timezone"],
        anonymize=opts["anonymize"],
        demo=opts["demo"],
    )

    if opts["format"] == "json":
        enc = getattr(sys.stdout, "encoding", None) or "utf-8"
        ascii_only = enc.lower().replace("_", "-") not in ("utf-8", "utf8")
        _safe_write(
            json.dumps(payload, ensure_ascii=ascii_only, indent=2) + "\n",
            sys.stdout,
        )
    elif opts["format"] == "md":
        _safe_write(format_md(payload, lang=lang), sys.stdout)
    else:
        _safe_write(format_term(payload, lang=lang), sys.stdout)
    return 0
