"""Local monthly & daily spend budget tracking (pure stdlib, 100% offline).

Stores only numeric limits, warning percentage, and a UTC timestamp in
``budget-v1.json`` inside ``config.CACHE_DIR`` (mode ``0600`` on POSIX,
atomic ``os.replace()``).  Never reads message bodies and never makes network
requests.
"""
from __future__ import annotations

import calendar
from datetime import datetime, timedelta
from decimal import Decimal
import json
import math
import os
import re
import sys
import tempfile

from . import config, lang as lang_module

CACHE_NAME = "budget-v1.json"
BUDGET_SCHEMA = 1
DEFAULT_WARN_PERCENT = 80
MAX_BUDGET_USD = 1_000_000_000.0
PROGRESS_WIDTH = 20

_VALUE_FLAGS_BEFORE_BUDGET = frozenset({
    "--since", "--until", "--days", "--weeks", "--months", "--source",
    "--output", "--timezone", "--lang", "--interval", "--port", "--format",
    "--limit", "--kind", "--theme",
})
_ACTIONS = ("status", "set", "clear", "check")
_CHECK_FAIL_ON = ("over", "warn")
_CHECK_FORMATS = ("term", "json", "github-summary")
EXIT_OK = 0
EXIT_USAGE = 2
EXIT_WARN = 10
EXIT_OVER = 11

# Deterministic synthetic dataset for `tokens budget check --demo` (never reads logs or disk).
_DEMO_MONTHLY_USD = 100.0
_DEMO_DAILY_USD = 10.0
_DEMO_WARN_PERCENT = 80
_DEMO_MONTH_SPENT_USD = 84.50
_DEMO_TODAY_SPENT_USD = 6.40
_DEMO_MONTH_PRICED_TOKENS = 14_200_000
_DEMO_TODAY_PRICED_TOKENS = 980_000
_DEMO_MONTH_UNPRICED_TOKENS = 125_000
_DEMO_TODAY_UNPRICED_TOKENS = 25_000
_DEMO_BY_SOURCE = (
    {"source": "claude", "spent_usd": 52.30, "priced_tokens": 8_600_000, "unpriced_tokens": 0},
    {"source": "codex", "spent_usd": 21.40, "priced_tokens": 3_700_000, "unpriced_tokens": 0},
    {"source": "gemini", "spent_usd": 7.80, "priced_tokens": 1_400_000, "unpriced_tokens": 100_000},
    {"source": "opencode", "spent_usd": 3.00, "priced_tokens": 500_000, "unpriced_tokens": 25_000},
)
_TOP_SOURCES_DISPLAY_LIMIT = 4
_MD_ESCAPE_RE = re.compile(r"([\\`*_{}\[\]()#+\-!|~<>])")

_BUDGET_TEXT = {
    "en": {
        "not_configured": "No budget configured yet.",
        "configure_hint": "Set one with: tokens budget set --monthly 100",
        "title": "Spend budget ({month}, {days_elapsed}/{days_in_month} days, {days_left} left)",
        "monthly_line": "  Monthly:  {bar}  {spent} / {limit} ({pct}%)",
        "daily_line": "  Today:    {bar}  {spent} / {limit} ({pct}%)",
        "today_spent": "  Today:    {spent}",
        "month_spent": "  Monthly:  {spent}",
        "pace_line": "  Pace:     {burn}/day · Projected month-end: {projected}",
        "cap_hit_reached": "{sep} Monthly cap reached",
        "cap_hit_date": "{sep} Est. cap hit: {day} ({days}d)",
        "sources_line": "  Sources:  {items}",
        "warn_badge": "⚠ At or above {warn_pct}% warning threshold",
        "unpriced_note": "  Note: {tokens:,} tokens this month have no official reference price and are excluded from USD totals.",
        "estimate_note": "  Estimated with official reference prices, not actual billing.",
        "config_path": "  Config:   {path}",
        "set_ok": "Saved budget to {path}",
        "set_monthly": "  Monthly limit: {value}",
        "set_daily": "  Daily limit:   {value}",
        "set_warn": "  Warn at:       {value}%",
        "cleared": "Removed budget config: {path}",
        "clear_missing": "No budget config to remove ({path}).",
        "err_need_limit": "specify at least one of --monthly or --daily",
        "err_incomplete": "Local log collection is incomplete; budget spend could not be computed.",
        "err_format_conflict": "--json cannot be combined with --format {fmt}",
        "check_demo_tag": " [Demo]",
        "check_verdict_ok": "PASS",
        "check_verdict_warn": "WARN",
        "check_verdict_over": "OVER",
        "check_verdict_unconfigured": "UNCONFIGURED",
        "check_heading": "Spend budget check: {verdict}{demo_tag} ({month}, {days_elapsed}/{days_in_month} days, {days_left} left)",
        "check_unconfigured_heading": "Spend budget check: {verdict}{demo_tag}",
        "check_unconfigured_hint": "  Set one with tokens budget set --monthly 100 or pass --monthly / --daily.",
        "check_policy": "  Policy:   --fail-on {fail_on} (exit {exit_code})",
        "check_reasons": "  Reasons:  {reasons}",
        "reason_monthly_over": "Monthly spend reached or exceeded limit",
        "reason_daily_over": "Daily spend reached or exceeded limit",
        "reason_monthly_warn": "Monthly spend reached warning threshold",
        "reason_daily_warn": "Daily spend reached warning threshold",
        "reason_unconfigured": "No budget limits configured",
        "gh_title": "### tokens budget check — {verdict}{demo_tag}",
        "gh_headers": "| Scope | Spent | Limit | Utilization | Status |",
        "gh_sep": "| --- | ---: | ---: | ---: | --- |",
        "gh_monthly_row": "| Monthly ({month}) | {spent} | {limit} | {pct} | {status} |",
        "gh_daily_row": "| Daily ({day}) | {spent} | {limit} | {pct} | {status} |",
        "gh_pace": "- Pace: {burn}/day · Projected month-end: {projected} ({days_elapsed}/{days_in_month} days elapsed, {days_left} left)",
        "gh_cap_hit_reached": " · Monthly cap reached",
        "gh_cap_hit_date": " · Est. cap hit: {day} ({days}d)",
        "gh_sources": "- Top sources: {items}",
        "gh_policy": "- Fail policy: `--fail-on {fail_on}` (exit {exit_code})",
        "gh_triggers": "- Triggers: {codes}",
        "gh_warn_pct": "- Warning threshold: {warn_pct}%",
        "gh_unpriced": "- Note: {tokens:,} tokens this month have no official reference price and are excluded from USD totals.",
        "gh_estimate": "- Estimated with official reference prices, not actual billing.",
        "gh_unconfigured": "No budget limits are configured. Run `tokens budget set --monthly 100` or pass `--monthly` / `--daily`.",
    },
    "zh": {
        "not_configured": "尚未设置预算。",
        "configure_hint": "可用命令设置：tokens budget set --monthly 100",
        "title": "花费预算（{month}，已过 {days_elapsed}/{days_in_month} 天，剩余 {days_left} 天）",
        "monthly_line": "  本月：{bar}  {spent} / {limit}（{pct}%）",
        "daily_line": "  今日：{bar}  {spent} / {limit}（{pct}%）",
        "today_spent": "  今日：{spent}",
        "month_spent": "  本月：{spent}",
        "pace_line": "  日均：{burn}/天 · 预计月末：{projected}",
        "cap_hit_reached": "{sep} 已达本月上限",
        "cap_hit_date": "{sep} 预计触顶：{day}（{days} 天后）",
        "sources_line": "  来源构成：{items}",
        "warn_badge": "⚠ 已达到或超过 {warn_pct}% 提醒阈值",
        "unpriced_note": "  说明：本月另有 {tokens:,} token 缺少官方参考价，未计入美元金额。",
        "estimate_note": "  金额按官方参考价估算，不是实际扣费。",
        "config_path": "  配置：{path}",
        "set_ok": "已保存预算配置：{path}",
        "set_monthly": "  月度上限：{value}",
        "set_daily": "  每日上限：{value}",
        "set_warn": "  提醒阈值：{value}%",
        "cleared": "已删除预算配置：{path}",
        "clear_missing": "没有需要删除的预算配置（{path}）。",
        "err_need_limit": "请至少指定 --monthly 或 --daily 其中一项",
        "err_incomplete": "本地日志读取不完整，无法计算当前预算花费。",
        "err_format_conflict": "--json 不能与 --format {fmt} 同时使用",
        "check_demo_tag": " [示例]",
        "check_verdict_ok": "PASS",
        "check_verdict_warn": "WARN",
        "check_verdict_over": "OVER",
        "check_verdict_unconfigured": "UNCONFIGURED",
        "check_heading": "花费预算门禁：{verdict}{demo_tag}（{month}，已过 {days_elapsed}/{days_in_month} 天，剩余 {days_left} 天）",
        "check_unconfigured_heading": "花费预算门禁：{verdict}{demo_tag}",
        "check_unconfigured_hint": "  可用 tokens budget set --monthly 100 设置，或传入 --monthly / --daily 临时上限。",
        "check_policy": "  策略：--fail-on {fail_on}（退出码 {exit_code}）",
        "check_reasons": "  原因：{reasons}",
        "reason_monthly_over": "本月花费已达到或超过月度上限",
        "reason_daily_over": "今日花费已达到或超过每日上限",
        "reason_monthly_warn": "本月花费已达到提醒阈值",
        "reason_daily_warn": "今日花费已达到提醒阈值",
        "reason_unconfigured": "尚未配置预算上限",
        "gh_title": "### tokens budget check — {verdict}{demo_tag}",
        "gh_headers": "| 范围 | 花费 | 上限 | 占比 | 状态 |",
        "gh_sep": "| --- | ---: | ---: | ---: | --- |",
        "gh_monthly_row": "| 本月（{month}） | {spent} | {limit} | {pct} | {status} |",
        "gh_daily_row": "| 今日（{day}） | {spent} | {limit} | {pct} | {status} |",
        "gh_pace": "- 日均：{burn}/天 · 预计月末：{projected}（已过 {days_elapsed}/{days_in_month} 天，剩余 {days_left} 天）",
        "gh_cap_hit_reached": " · 已达本月上限",
        "gh_cap_hit_date": " · 预计触顶：{day}（{days} 天后）",
        "gh_sources": "- 主要来源：{items}",
        "gh_policy": "- 失败策略：`--fail-on {fail_on}`（退出码 {exit_code}）",
        "gh_triggers": "- 触发项：{codes}",
        "gh_warn_pct": "- 提醒阈值：{warn_pct}%",
        "gh_unpriced": "- 说明：本月另有 {tokens:,} token 缺少官方参考价，未计入美元金额。",
        "gh_estimate": "- 金额按官方参考价估算，不是实际扣费。",
        "gh_unconfigured": "尚未配置预算上限。请运行 `tokens budget set --monthly 100` 或传入 `--monthly` / `--daily`。",
    },
}

_BUDGET_HELP = {
    "en": {
        "description": (
            "Track local monthly and daily estimated USD spend against personal "
            "budgets, with progress bars, pace projections, and {budget} statusLine integration."
        ),
        "action_help": "budget action (default: status)",
        "status_help": "show current month and today spend vs configured budget",
        "set_help": "set or update monthly/daily USD budget limits and warning threshold",
        "clear_help": "remove the saved budget configuration",
        "check_help": "evaluate spend limits as a read-only CI/cron/pre-push gate",
        "source": "log source; repeat to combine sources (default: auto)",
        "timezone": "IANA timezone, for example Europe/Berlin",
        "monthly": "monthly budget limit in USD (finite positive number)",
        "daily": "daily budget limit in USD (finite positive number)",
        "warn_pct": "warning threshold percentage (integer 1..100, default: 80)",
        "warn_override": "ephemeral warning threshold percentage (integer 1..100)",
        "monthly_override": "ephemeral monthly limit in USD for this check only (not saved)",
        "daily_override": "ephemeral daily limit in USD for this check only (not saved)",
        "fail_on": "exit nonzero on over (exit 11) or warn (exit 10; default: over)",
        "format": "output format: term, json, or github-summary (default: term)",
        "allow_unconfigured": "exit 0 with unconfigured status instead of exit 2 when no limits are set",
        "demo": "use deterministic synthetic demo data without reading local logs or config",
        "json": "print machine-readable JSON",
        "lang": "output language (en or zh)",
        "help": "show this help message and exit",
        "ex_budget": (
            "Examples:\n"
            "  tokens budget status\n"
            "  tokens budget set --monthly 100\n"
            "  tokens budget set --daily 10 --warn-pct 85\n"
            "  tokens budget check --fail-on warn\n"
            "  tokens budget clear"
        ),
        "ex_status": (
            "Examples:\n"
            "  tokens budget status\n"
            "  tokens budget status --source claude --json"
        ),
        "ex_set": (
            "Examples:\n"
            "  tokens budget set --monthly 100\n"
            "  tokens budget set --daily 10 --warn-pct 85 --json"
        ),
        "ex_clear": (
            "Examples:\n"
            "  tokens budget clear\n"
            "  tokens budget clear --json"
        ),
        "ex_check": (
            "Examples:\n"
            "  tokens budget check\n"
            "  tokens budget check --monthly 150 --daily 20 --fail-on warn\n"
            "  tokens budget check --demo --format github-summary\n"
            "  tokens budget check --allow-unconfigured --json"
        ),
    },
    "zh": {
        "description": (
            "在本地跟踪本月与今日估算美元花费的预算进度、日均燃烧率与月末预测，"
            "并在状态栏通过 {budget} 展示及 ≥80% 提醒。"
        ),
        "action_help": "预算操作（默认：status）",
        "status_help": "查看本月与今日花费相对预算的进度",
        "set_help": "设置或更新月度/每日美元预算上限与提醒阈值",
        "clear_help": "删除已保存的预算配置",
        "check_help": "作为只读 CI/cron/git hook 门禁检查预算是否超限或触发告警",
        "source": "日志来源；可重复指定以合并多个来源（默认：auto）",
        "timezone": "IANA 时区，例如 Europe/Berlin",
        "monthly": "月度预算上限（美元，有限正数）",
        "daily": "每日预算上限（美元，有限正数）",
        "warn_pct": "提醒阈值百分比（1..100 整数，默认 80）",
        "warn_override": "仅本次检查生效的临时提醒阈值百分比（1..100 整数）",
        "monthly_override": "仅本次检查生效的临时月度上限（美元，不写入磁盘）",
        "daily_override": "仅本次检查生效的临时每日上限（美元，不写入磁盘）",
        "fail_on": "失败策略：over（超限退出 11）或 warn（告警退出 10，默认：over）",
        "format": "输出格式：term、json 或 github-summary（默认：term）",
        "allow_unconfigured": "未配置预算时返回退出码 0（unconfigured），而非退出码 2",
        "demo": "使用确定性示例数据，不读取本地日志或预算配置",
        "json": "输出机器可读 JSON",
        "lang": "输出语言（en 或 zh）",
        "help": "显示此帮助信息并退出",
        "ex_budget": (
            "示例：\n"
            "  tokens budget status\n"
            "  tokens budget set --monthly 100\n"
            "  tokens budget set --daily 10 --warn-pct 85\n"
            "  tokens budget check --fail-on warn\n"
            "  tokens budget clear"
        ),
        "ex_status": (
            "示例：\n"
            "  tokens budget status\n"
            "  tokens budget status --source claude --json"
        ),
        "ex_set": (
            "示例：\n"
            "  tokens budget set --monthly 100\n"
            "  tokens budget set --daily 10 --warn-pct 85 --json"
        ),
        "ex_clear": (
            "示例：\n"
            "  tokens budget clear\n"
            "  tokens budget clear --json"
        ),
        "ex_check": (
            "示例：\n"
            "  tokens budget check\n"
            "  tokens budget check --monthly 150 --daily 20 --fail-on warn\n"
            "  tokens budget check --demo --format github-summary\n"
            "  tokens budget check --allow-unconfigured --json"
        ),
    },
}

_ISO_DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}\Z")


def _text(lang, key, **kwargs):
    template = _BUDGET_TEXT["zh" if lang == "zh" else "en"][key]
    return template.format(**kwargs) if kwargs else template


def _help(lang, key):
    return _BUDGET_HELP["zh" if lang == "zh" else "en"][key]


def _utc_now(now=None):
    from datetime import timezone
    dt = datetime.now(timezone.utc) if now is None else now.astimezone(timezone.utc)
    return dt.isoformat(timespec="seconds").replace("+00:00", "Z")


def _clean_text(value, max_len=64):
    if not isinstance(value, str):
        return ""
    cleaned = re.sub(r"[\x00-\x1f\x7f]", "", value).strip()
    return cleaned[:max_len]


def budget_config_path(cache_dir=None):
    return os.path.join(config.CACHE_DIR if cache_dir is None else cache_dir, CACHE_NAME)


def _valid_positive_usd(value):
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    num = float(value)
    if not math.isfinite(num) or num <= 0.0 or num > MAX_BUDGET_USD:
        return False
    return num


def _valid_warn_percent(value):
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    if not (1 <= value <= 100):
        return None
    return value


def _sanitize_budget_config(data):
    if not isinstance(data, dict) or data.get("schema") != BUDGET_SCHEMA:
        return None
    monthly = _valid_positive_usd(data.get("monthly_usd"))
    daily = _valid_positive_usd(data.get("daily_usd"))
    if monthly is False or daily is False:
        return None
    if monthly is None and daily is None:
        return None
    raw_warn = data.get("warn_percent", DEFAULT_WARN_PERCENT)
    warn_percent = _valid_warn_percent(raw_warn)
    if warn_percent is None:
        return None
    updated_at = _clean_text(data.get("updated_at") or "", 40)
    if not updated_at:
        return None
    return {
        "schema": BUDGET_SCHEMA,
        "monthly_usd": monthly,
        "daily_usd": daily,
        "warn_percent": warn_percent,
        "updated_at": updated_at,
    }


def load_budget(cache_dir=None):
    """Read-only load of ``budget-v1.json``; returns None if absent or invalid."""
    path = budget_config_path(cache_dir=cache_dir)
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError, RecursionError):
        return None
    return _sanitize_budget_config(data)


def save_budget(cfg, cache_dir=None):
    """Atomically write ``budget-v1.json`` with ``0600`` permissions on POSIX."""
    clean = _sanitize_budget_config(cfg)
    if clean is None:
        raise ValueError("invalid_budget_config")
    path = budget_config_path(cache_dir=cache_dir)
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".budget-", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(clean, handle, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
            handle.write("\n")
            handle.flush()
            try:
                os.fsync(handle.fileno())
            except OSError:
                pass
        if os.name == "posix":
            os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, path)
    except BaseException:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise
    return path


def clear_budget(cache_dir=None):
    """Idempotently remove ``budget-v1.json``. Returns True if a file was removed."""
    path = budget_config_path(cache_dir=cache_dir)
    try:
        os.unlink(path)
        return True
    except FileNotFoundError:
        return False


def update_budget(*, monthly_usd=None, daily_usd=None, warn_percent=None,
                  cache_dir=None, now=None):
    """Update saved budget config, preserving unspecified fields."""
    existing = load_budget(cache_dir=cache_dir) or {}
    next_monthly = existing.get("monthly_usd") if monthly_usd is None else monthly_usd
    next_daily = existing.get("daily_usd") if daily_usd is None else daily_usd
    next_warn = (
        existing.get("warn_percent", DEFAULT_WARN_PERCENT)
        if warn_percent is None
        else warn_percent
    )
    if next_monthly is None and next_daily is None:
        raise ValueError("need_limit")
    cfg = {
        "schema": BUDGET_SCHEMA,
        "monthly_usd": next_monthly,
        "daily_usd": next_daily,
        "warn_percent": next_warn,
        "updated_at": _utc_now(now),
    }
    path = save_budget(cfg, cache_dir=cache_dir)
    return cfg, path


def progress_bar(percent, width=PROGRESS_WIDTH):
    """Render a deterministic ASCII progress bar clamped to [0, 100]."""
    safe_width = max(1, int(width))
    if percent is None or not math.isfinite(percent) or percent <= 0:
        filled = 0
    else:
        clamped = min(100.0, float(percent))
        filled = int(round(clamped / 100.0 * safe_width))
    filled = max(0, min(safe_width, filled))
    return "[" + ("#" * filled) + ("-" * (safe_width - filled)) + "]"


def _format_usd(amount, *, trim_whole=False):
    if amount is None or not math.isfinite(amount):
        return "—"
    if trim_whole and amount == int(amount):
        return f"${int(amount):,}"
    if 0.0 < amount < 0.01:
        return "<$0.01"
    return f"${amount:,.2f}"


def _source_label(source_name):
    from . import sources as source_registry

    entry = source_registry.BY_NAME.get(source_name)
    return entry.label if entry is not None else source_name


def _escape_md(text):
    cleaned = re.sub(r"[\x00-\x1f\x7f\r\n]+", " ", str(text)).strip()
    return _MD_ESCAPE_RE.sub(r"\\\1", cleaned)


def _stream_separator(stream=None):
    target = sys.stdout if stream is None else stream
    encoding = getattr(target, "encoding", None) or "utf-8"
    try:
        "·".encode(encoding)
    except (LookupError, UnicodeEncodeError):
        return "|"
    return "·"


def _project_cap_hit(today, days_in_month, monthly_usd, month_spent_usd, daily_burn_usd):
    """Return ``(projected_cap_day, days_until_cap)`` for the current calendar month."""
    if monthly_usd is None:
        return None, None
    if month_spent_usd >= monthly_usd:
        return today.isoformat(), 0
    if daily_burn_usd <= 0.0:
        return None, None
    remaining = Decimal(str(monthly_usd)) - Decimal(str(month_spent_usd))
    burn = Decimal(str(daily_burn_usd))
    if remaining <= 0 or burn <= 0:
        return today.isoformat(), 0
    days_needed = int(math.ceil(remaining / burn))
    if today.day + days_needed <= days_in_month:
        return (today + timedelta(days=days_needed)).isoformat(), days_needed
    return None, None


def _format_cap_hit_suffix(projected_cap_day, days_until_cap, *, lang="en", sep="·", markdown=False):
    if not projected_cap_day or days_until_cap is None:
        return ""
    if days_until_cap == 0:
        if markdown:
            return _text(lang, "gh_cap_hit_reached")
        return " " + _text(lang, "cap_hit_reached", sep=sep)
    if markdown:
        return _text(lang, "gh_cap_hit_date", day=projected_cap_day, days=days_until_cap)
    return " " + _text(lang, "cap_hit_date", sep=sep, day=projected_cap_day, days=days_until_cap)


def _format_sources_items(by_source, *, sep="·", markdown=False, limit=_TOP_SOURCES_DISPLAY_LIMIT):
    rows = [
        row for row in (by_source or ())
        if isinstance(row, dict) and float(row.get("spent_usd") or 0.0) > 0.0
    ][:limit]
    if not rows:
        return ""
    parts = []
    for row in rows:
        label = _source_label(str(row.get("source") or "unknown"))
        if markdown:
            label = _escape_md(label)
        spent = _format_usd(float(row.get("spent_usd") or 0.0))
        share = float(row.get("share_pct") or 0.0)
        parts.append(f"{label} {spent} ({share:.1f}%)")
    return f" {sep} ".join(parts)


def compute_status(records, *, today, tz_name=None, budget_cfg=None, cache_dir=None):
    """Compute current month & today estimated spend, burn rate, attribution, and projection."""
    from . import outcomes

    rates_table = outcomes._reference_rates()
    month_str = today.strftime("%Y-%m")
    today_str = today.isoformat()
    month_start = f"{month_str}-01"
    days_in_month = calendar.monthrange(today.year, today.month)[1]
    days_elapsed = max(1, today.day)
    days_left = max(0, days_in_month - today.day)

    month_cost = Decimal(0)
    today_cost = Decimal(0)
    month_priced_tokens = 0
    month_unpriced_tokens = 0
    today_priced_tokens = 0
    today_unpriced_tokens = 0
    source_buckets = {}

    for record in records or ():
        if not isinstance(record, dict):
            continue
        day = record.get("date")
        if not isinstance(day, str) or not _ISO_DAY_RE.match(day):
            continue
        if day < month_start or day > today_str:
            continue
        is_today = (day == today_str)
        raw_source = record.get("source")
        source_name = _clean_text(raw_source, 64) if isinstance(raw_source, str) else ""
        if not source_name:
            source_name = "unknown"
        bucket = source_buckets.get(source_name)
        if bucket is None:
            bucket = {"cost": Decimal(0), "priced_tokens": 0, "unpriced_tokens": 0}
            source_buckets[source_name] = bucket

        raw_total = record.get("total")
        row_tokens = (
            raw_total
            if not isinstance(raw_total, bool) and isinstance(raw_total, int) and raw_total > 0
            else 0
        )
        parts, rates = outcomes._model_rates(record, rates_table)
        if parts is None:
            month_unpriced_tokens += row_tokens
            bucket["unpriced_tokens"] += row_tokens
            if is_today:
                today_unpriced_tokens += row_tokens
            continue
        row_cost = Decimal(0)
        for part, rate in zip(parts, rates):
            if part > 0:
                row_cost += Decimal(part) * rate
        row_usd = row_cost / Decimal(1_000_000)
        month_cost += row_usd
        month_priced_tokens += row_tokens
        bucket["cost"] += row_usd
        bucket["priced_tokens"] += row_tokens
        if is_today:
            today_cost += row_usd
            today_priced_tokens += row_tokens

    month_spent_usd = round(float(month_cost), 6)
    today_spent_usd = round(float(today_cost), 6)
    daily_burn_usd = round(month_spent_usd / days_elapsed, 6)
    projected_month_usd = round(month_spent_usd / days_elapsed * days_in_month, 6)

    by_source = []
    for src, bucket in source_buckets.items():
        src_cost = bucket["cost"]
        src_spent = round(float(src_cost), 6)
        src_priced = bucket["priced_tokens"]
        src_unpriced = bucket["unpriced_tokens"]
        if src_spent <= 0.0 and src_unpriced <= 0:
            continue
        if month_spent_usd > 0.0 and src_spent > 0.0 and month_cost > 0:
            share_pct = round(float(src_cost / month_cost * Decimal(100)), 1)
        else:
            share_pct = 0.0
        by_source.append({
            "source": src,
            "spent_usd": src_spent,
            "share_pct": share_pct,
            "priced_tokens": src_priced,
            "unpriced_tokens": src_unpriced,
        })
    by_source.sort(key=lambda row: (-row["spent_usd"], -row["unpriced_tokens"], row["source"]))

    cfg = budget_cfg if budget_cfg is not None else None
    configured = cfg is not None
    monthly_usd = cfg["monthly_usd"] if configured else None
    daily_usd = cfg["daily_usd"] if configured else None
    warn_percent = cfg["warn_percent"] if configured else DEFAULT_WARN_PERCENT
    updated_at = cfg["updated_at"] if configured else None

    projected_cap_day, days_until_cap = _project_cap_hit(
        today, days_in_month, monthly_usd, month_spent_usd, daily_burn_usd
    )

    month_percent = (
        round(month_spent_usd / monthly_usd * 100.0, 1)
        if monthly_usd is not None else None
    )
    daily_percent = (
        round(today_spent_usd / daily_usd * 100.0, 1)
        if daily_usd is not None else None
    )
    warn = bool(
        (month_percent is not None and month_percent >= warn_percent)
        or (daily_percent is not None and daily_percent >= warn_percent)
    )

    return {
        "schema": BUDGET_SCHEMA,
        "configured": configured,
        "config_path": budget_config_path(cache_dir=cache_dir),
        "timezone": tz_name or config.timezone_name(),
        "month": month_str,
        "today": today_str,
        "days_elapsed": days_elapsed,
        "days_in_month": days_in_month,
        "days_left": days_left,
        "monthly_usd": monthly_usd,
        "month_spent_usd": month_spent_usd,
        "month_percent": month_percent,
        "daily_usd": daily_usd,
        "today_spent_usd": today_spent_usd,
        "daily_percent": daily_percent,
        "warn_percent": warn_percent,
        "warn": warn,
        "daily_burn_usd": daily_burn_usd,
        "projected_month_usd": projected_month_usd,
        "projected_cap_day": projected_cap_day,
        "days_until_cap": days_until_cap,
        "by_source": by_source,
        "unpriced_tokens": month_unpriced_tokens,
        "today_unpriced_tokens": today_unpriced_tokens,
        "priced_tokens": month_priced_tokens,
        "today_priced_tokens": today_priced_tokens,
        "updated_at": updated_at,
    }


def format_status(report, lang="en", stream=None):
    """Format a budget status dict for terminal output."""
    if not report.get("configured"):
        return "\n".join([
            _text(lang, "not_configured"),
            _text(lang, "configure_hint"),
        ])

    sep = _stream_separator(stream)
    lines = [
        _text(
            lang,
            "title",
            month=report["month"],
            days_elapsed=report["days_elapsed"],
            days_in_month=report["days_in_month"],
            days_left=report["days_left"],
        )
    ]
    if report["monthly_usd"] is not None:
        pct = report["month_percent"]
        lines.append(_text(
            lang,
            "monthly_line",
            bar=progress_bar(pct),
            spent=_format_usd(report["month_spent_usd"]),
            limit=_format_usd(report["monthly_usd"], trim_whole=True),
            pct=f"{pct:.1f}" if pct is not None else "0.0",
        ))
    else:
        lines.append(_text(lang, "month_spent", spent=_format_usd(report["month_spent_usd"])))

    if report["daily_usd"] is not None:
        pct = report["daily_percent"]
        lines.append(_text(
            lang,
            "daily_line",
            bar=progress_bar(pct),
            spent=_format_usd(report["today_spent_usd"]),
            limit=_format_usd(report["daily_usd"], trim_whole=True),
            pct=f"{pct:.1f}" if pct is not None else "0.0",
        ))
    else:
        lines.append(_text(lang, "today_spent", spent=_format_usd(report["today_spent_usd"])))

    pace_line = _text(
        lang,
        "pace_line",
        burn=_format_usd(report["daily_burn_usd"]),
        projected=_format_usd(report["projected_month_usd"]),
    )
    if sep != "·":
        pace_line = pace_line.replace("·", sep)
    pace_line += _format_cap_hit_suffix(
        report.get("projected_cap_day"),
        report.get("days_until_cap"),
        lang=lang,
        sep=sep,
    )
    lines.append(pace_line)
    sources_items = _format_sources_items(report.get("by_source"), sep=sep)
    if sources_items:
        lines.append(_text(lang, "sources_line", items=sources_items))
    if report["warn"]:
        lines.append("  " + _text(lang, "warn_badge", warn_pct=report["warn_percent"]))
    if report["unpriced_tokens"] > 0:
        lines.append(_text(lang, "unpriced_note", tokens=report["unpriced_tokens"]))
    lines.append(_text(lang, "estimate_note"))
    return "\n".join(lines)


def resolve_effective_budget(
    saved_cfg,
    *,
    monthly_usd=None,
    daily_usd=None,
    warn_percent=None,
    demo=False,
):
    """Merge saved (or demo) limits with ephemeral overrides without writing disk."""
    overrides = {}
    if monthly_usd is not None:
        overrides["monthly_usd"] = monthly_usd
    if daily_usd is not None:
        overrides["daily_usd"] = daily_usd
    if warn_percent is not None:
        overrides["warn_percent"] = warn_percent

    if demo:
        base_monthly = _DEMO_MONTHLY_USD
        base_daily = _DEMO_DAILY_USD
        base_warn = _DEMO_WARN_PERCENT
    elif saved_cfg is not None:
        base_monthly = saved_cfg["monthly_usd"]
        base_daily = saved_cfg["daily_usd"]
        base_warn = saved_cfg["warn_percent"]
    else:
        base_monthly = None
        base_daily = None
        base_warn = DEFAULT_WARN_PERCENT

    next_monthly = base_monthly if monthly_usd is None else monthly_usd
    next_daily = base_daily if daily_usd is None else daily_usd
    next_warn = base_warn if warn_percent is None else warn_percent
    if next_monthly is None and next_daily is None:
        return None, overrides
    return {
        "schema": BUDGET_SCHEMA,
        "monthly_usd": next_monthly,
        "daily_usd": next_daily,
        "warn_percent": next_warn,
        "updated_at": None if demo else (saved_cfg["updated_at"] if saved_cfg else None),
    }, overrides


def build_demo_status(*, today, tz_name=None, budget_cfg=None):
    """Build a deterministic offline demo spend status without reading logs or cache."""
    month_str = today.strftime("%Y-%m")
    today_str = today.isoformat()
    days_in_month = calendar.monthrange(today.year, today.month)[1]
    days_elapsed = max(1, today.day)
    days_left = max(0, days_in_month - today.day)

    month_spent_usd = _DEMO_MONTH_SPENT_USD
    today_spent_usd = _DEMO_TODAY_SPENT_USD
    daily_burn_usd = round(month_spent_usd / days_elapsed, 6)
    projected_month_usd = round(month_spent_usd / days_elapsed * days_in_month, 6)

    configured = budget_cfg is not None
    monthly_usd = budget_cfg["monthly_usd"] if configured else None
    daily_usd = budget_cfg["daily_usd"] if configured else None
    warn_percent = budget_cfg["warn_percent"] if configured else _DEMO_WARN_PERCENT
    projected_cap_day, days_until_cap = _project_cap_hit(
        today, days_in_month, monthly_usd, month_spent_usd, daily_burn_usd
    )
    demo_total = Decimal(str(month_spent_usd))
    by_source = [
        {
            "source": row["source"],
            "spent_usd": round(float(row["spent_usd"]), 6),
            "share_pct": (
                round(float(Decimal(str(row["spent_usd"])) / demo_total * Decimal(100)), 1)
                if demo_total > 0 and row["spent_usd"] > 0
                else 0.0
            ),
            "priced_tokens": row["priced_tokens"],
            "unpriced_tokens": row["unpriced_tokens"],
        }
        for row in _DEMO_BY_SOURCE
    ]
    by_source.sort(key=lambda row: (-row["spent_usd"], -row["unpriced_tokens"], row["source"]))
    month_percent = (
        round(month_spent_usd / monthly_usd * 100.0, 1)
        if monthly_usd is not None else None
    )
    daily_percent = (
        round(today_spent_usd / daily_usd * 100.0, 1)
        if daily_usd is not None else None
    )
    warn = bool(
        (month_percent is not None and month_percent >= warn_percent)
        or (daily_percent is not None and daily_percent >= warn_percent)
    )

    return {
        "schema": BUDGET_SCHEMA,
        "configured": configured,
        "timezone": tz_name or config.timezone_name(),
        "month": month_str,
        "today": today_str,
        "days_elapsed": days_elapsed,
        "days_in_month": days_in_month,
        "days_left": days_left,
        "monthly_usd": monthly_usd,
        "month_spent_usd": month_spent_usd,
        "month_percent": month_percent,
        "daily_usd": daily_usd,
        "today_spent_usd": today_spent_usd,
        "daily_percent": daily_percent,
        "warn_percent": warn_percent,
        "warn": warn,
        "daily_burn_usd": daily_burn_usd,
        "projected_month_usd": projected_month_usd,
        "projected_cap_day": projected_cap_day,
        "days_until_cap": days_until_cap,
        "by_source": by_source,
        "unpriced_tokens": _DEMO_MONTH_UNPRICED_TOKENS,
        "today_unpriced_tokens": _DEMO_TODAY_UNPRICED_TOKENS,
        "priced_tokens": _DEMO_MONTH_PRICED_TOKENS,
        "today_priced_tokens": _DEMO_TODAY_PRICED_TOKENS,
        "updated_at": None,
    }


def compute_check(
    status_report,
    *,
    fail_on="over",
    allow_unconfigured=False,
    demo=False,
    ephemeral_overrides=None,
):
    """Evaluate a privacy-safe spend gate verdict from a status dict.

    Boundary semantics:
    - ``over`` triggers inclusively when ``spent >= limit`` for monthly or daily.
    - ``warn`` triggers inclusively when ``percent >= warn_percent`` (consistent
      with ``compute_status``) and the corresponding scope is not already ``over``.
    """
    configured = bool(status_report.get("configured"))
    monthly_usd = status_report.get("monthly_usd")
    daily_usd = status_report.get("daily_usd")
    warn_percent = status_report.get("warn_percent", DEFAULT_WARN_PERCENT)
    month_spent_usd = status_report.get("month_spent_usd", 0.0)
    today_spent_usd = status_report.get("today_spent_usd", 0.0)
    month_percent = status_report.get("month_percent")
    daily_percent = status_report.get("daily_percent")

    reasons = []
    if not configured:
        status = "unconfigured"
        reasons.append("unconfigured")
        exit_code = EXIT_OK if allow_unconfigured else EXIT_USAGE
    else:
        monthly_over = monthly_usd is not None and month_spent_usd >= monthly_usd
        daily_over = daily_usd is not None and today_spent_usd >= daily_usd
        monthly_warn = (
            not monthly_over
            and month_percent is not None
            and month_percent >= warn_percent
        )
        daily_warn = (
            not daily_over
            and daily_percent is not None
            and daily_percent >= warn_percent
        )
        if monthly_over:
            reasons.append("monthly_over")
        if daily_over:
            reasons.append("daily_over")
        if monthly_warn:
            reasons.append("monthly_warn")
        if daily_warn:
            reasons.append("daily_warn")

        if monthly_over or daily_over:
            status = "over"
            exit_code = EXIT_OVER
        elif monthly_warn or daily_warn:
            status = "warn"
            exit_code = EXIT_WARN if fail_on == "warn" else EXIT_OK
        else:
            status = "ok"
            exit_code = EXIT_OK

    return {
        "schema": BUDGET_SCHEMA,
        "action": "check",
        "status": status,
        "exit_code": exit_code,
        "fail_on": fail_on,
        "reasons": reasons,
        "timezone": status_report.get("timezone"),
        "month": status_report.get("month"),
        "today": status_report.get("today"),
        "days_elapsed": status_report.get("days_elapsed"),
        "days_in_month": status_report.get("days_in_month"),
        "days_left": status_report.get("days_left"),
        "limits": {
            "monthly_usd": monthly_usd,
            "daily_usd": daily_usd,
            "warn_percent": warn_percent,
        },
        "spend": {
            "month_usd": month_spent_usd,
            "today_usd": today_spent_usd,
            "month_percent": month_percent,
            "daily_percent": daily_percent,
            "daily_burn_usd": status_report.get("daily_burn_usd", 0.0),
        },
        "projected_month_usd": status_report.get("projected_month_usd", 0.0),
        "projected_cap_day": status_report.get("projected_cap_day"),
        "days_until_cap": status_report.get("days_until_cap"),
        "by_source": list(status_report.get("by_source") or ()),
        "unpriced_tokens": status_report.get("unpriced_tokens", 0),
        "today_unpriced_tokens": status_report.get("today_unpriced_tokens", 0),
        "priced_tokens": status_report.get("priced_tokens", 0),
        "today_priced_tokens": status_report.get("today_priced_tokens", 0),
        "demo": bool(demo),
        "ephemeral_overrides": dict(ephemeral_overrides or {}),
    }


def _scope_badge(reasons, limit, over_code, warn_code):
    if limit is None:
        return "—"
    if over_code in reasons:
        return "OVER"
    if warn_code in reasons:
        return "WARN"
    return "OK"


def format_check_term(result, lang="en", stream=None):
    """Format a ``budget check`` verdict for terminal output (never leaks paths)."""
    status = result["status"]
    verdict = _text(lang, f"check_verdict_{status}")
    demo_tag = _text(lang, "check_demo_tag") if result.get("demo") else ""
    if status == "unconfigured":
        return "\n".join([
            _text(lang, "check_unconfigured_heading", verdict=verdict, demo_tag=demo_tag),
            _text(lang, "check_unconfigured_hint"),
            _text(lang, "check_policy", fail_on=result["fail_on"], exit_code=result["exit_code"]),
        ])

    sep = _stream_separator(stream)
    limits = result["limits"]
    spend = result["spend"]
    lines = [
        _text(
            lang,
            "check_heading",
            verdict=verdict,
            demo_tag=demo_tag,
            month=result["month"],
            days_elapsed=result["days_elapsed"],
            days_in_month=result["days_in_month"],
            days_left=result["days_left"],
        )
    ]
    if limits["monthly_usd"] is not None:
        pct = spend["month_percent"]
        lines.append(_text(
            lang,
            "monthly_line",
            bar=progress_bar(pct),
            spent=_format_usd(spend["month_usd"]),
            limit=_format_usd(limits["monthly_usd"], trim_whole=True),
            pct=f"{pct:.1f}" if pct is not None else "0.0",
        ))
    else:
        lines.append(_text(lang, "month_spent", spent=_format_usd(spend["month_usd"])))

    if limits["daily_usd"] is not None:
        pct = spend["daily_percent"]
        lines.append(_text(
            lang,
            "daily_line",
            bar=progress_bar(pct),
            spent=_format_usd(spend["today_usd"]),
            limit=_format_usd(limits["daily_usd"], trim_whole=True),
            pct=f"{pct:.1f}" if pct is not None else "0.0",
        ))
    else:
        lines.append(_text(lang, "today_spent", spent=_format_usd(spend["today_usd"])))

    pace_line = _text(
        lang,
        "pace_line",
        burn=_format_usd(spend["daily_burn_usd"]),
        projected=_format_usd(result["projected_month_usd"]),
    )
    if sep != "·":
        pace_line = pace_line.replace("·", sep)
    pace_line += _format_cap_hit_suffix(
        result.get("projected_cap_day"),
        result.get("days_until_cap"),
        lang=lang,
        sep=sep,
    )
    lines.append(pace_line)
    sources_items = _format_sources_items(result.get("by_source"), sep=sep)
    if sources_items:
        lines.append(_text(lang, "sources_line", items=sources_items))
    lines.append(_text(lang, "check_policy", fail_on=result["fail_on"], exit_code=result["exit_code"]))
    if result["reasons"]:
        sep = "；" if lang == "zh" else "; "
        human_reasons = sep.join(_text(lang, f"reason_{code}") for code in result["reasons"])
        lines.append(_text(lang, "check_reasons", reasons=human_reasons))
    if result["unpriced_tokens"] > 0:
        lines.append(_text(lang, "unpriced_note", tokens=result["unpriced_tokens"]))
    lines.append(_text(lang, "estimate_note"))
    return "\n".join(lines)


def format_check_github_summary(result, lang="en"):
    """Format a ``budget check`` verdict as GitHub Actions Job Summary Markdown."""
    status = result["status"]
    verdict = _text(lang, f"check_verdict_{status}")
    demo_tag = _text(lang, "check_demo_tag") if result.get("demo") else ""
    title = _text(lang, "gh_title", verdict=verdict, demo_tag=demo_tag)
    if status == "unconfigured":
        return "\n".join([
            title,
            "",
            _text(lang, "gh_unconfigured"),
            "",
            _text(lang, "gh_policy", fail_on=result["fail_on"], exit_code=result["exit_code"]),
        ])

    limits = result["limits"]
    spend = result["spend"]
    reasons = result["reasons"]

    m_limit = _format_usd(limits["monthly_usd"], trim_whole=True) if limits["monthly_usd"] is not None else "—"
    m_pct = f"{spend['month_percent']:.1f}%" if spend["month_percent"] is not None else "—"
    m_status = _scope_badge(reasons, limits["monthly_usd"], "monthly_over", "monthly_warn")

    d_limit = _format_usd(limits["daily_usd"], trim_whole=True) if limits["daily_usd"] is not None else "—"
    d_pct = f"{spend['daily_percent']:.1f}%" if spend["daily_percent"] is not None else "—"
    d_status = _scope_badge(reasons, limits["daily_usd"], "daily_over", "daily_warn")

    lines = [
        title,
        "",
        _text(lang, "gh_headers"),
        _text(lang, "gh_sep"),
        _text(
            lang,
            "gh_monthly_row",
            month=result["month"],
            spent=_format_usd(spend["month_usd"]),
            limit=m_limit,
            pct=m_pct,
            status=m_status,
        ),
        _text(
            lang,
            "gh_daily_row",
            day=result["today"],
            spent=_format_usd(spend["today_usd"]),
            limit=d_limit,
            pct=d_pct,
            status=d_status,
        ),
        "",
        _text(
            lang,
            "gh_pace",
            burn=_format_usd(spend["daily_burn_usd"]),
            projected=_format_usd(result["projected_month_usd"]),
            days_elapsed=result["days_elapsed"],
            days_in_month=result["days_in_month"],
            days_left=result["days_left"],
        ) + _format_cap_hit_suffix(
            result.get("projected_cap_day"),
            result.get("days_until_cap"),
            lang=lang,
            markdown=True,
        ),
    ]
    sources_items = _format_sources_items(result.get("by_source"), markdown=True)
    if sources_items:
        lines.append(_text(lang, "gh_sources", items=sources_items))
    lines.append(_text(lang, "gh_policy", fail_on=result["fail_on"], exit_code=result["exit_code"]))
    if reasons:
        codes = ", ".join(f"`{code}`" for code in reasons)
        lines.append(_text(lang, "gh_triggers", codes=codes))
    lines.append(_text(lang, "gh_warn_pct", warn_pct=limits["warn_percent"]))
    if result["unpriced_tokens"] > 0:
        lines.append(_text(lang, "gh_unpriced", tokens=result["unpriced_tokens"]))
    lines.append(_text(lang, "gh_estimate"))
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# CLI parsing and dispatch
# ---------------------------------------------------------------------------

def _parse_positive_usd_arg(value):
    import argparse

    try:
        num = float(value)
    except ValueError:
        num = None
    if num is None or not math.isfinite(num) or num <= 0.0 or num > MAX_BUDGET_USD:
        raise argparse.ArgumentTypeError(f"expected a finite positive USD amount (got {value!r})")
    return num


def _parse_warn_pct_arg(value):
    import argparse

    try:
        num = int(value)
    except ValueError:
        num = None
    if num is None or not (1 <= num <= 100):
        raise argparse.ArgumentTypeError(f"expected an integer between 1 and 100 (got {value!r})")
    return num


def build_parser(lang="en"):
    import argparse
    from . import sources as source_registry
    from .cli import parser_class

    text = lambda key: _help(lang, key)  # noqa: E731
    parser = parser_class(lang)(
        prog="tokens budget",
        description=text("description"),
        epilog=text("ex_budget"),
        add_help=False,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--lang", choices=lang_module.SUPPORTED, default=None, help=text("lang"))
    parser.add_argument("-h", "--help", action="help", help=text("help"))
    subparsers = parser.add_subparsers(dest="action", required=True, help=text("action_help"))

    p_status = subparsers.add_parser(
        "status",
        help=text("status_help"),
        description=text("status_help"),
        epilog=text("ex_status"),
        add_help=False,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_status.add_argument("--source", action="append",
                          choices=sorted(source_registry.NAMES) + ["auto"],
                          help=text("source"))
    p_status.add_argument("--timezone", metavar="ZONE", help=text("timezone"))
    p_status.add_argument("--json", action="store_true", help=text("json"))
    p_status.add_argument("--lang", choices=lang_module.SUPPORTED, default=argparse.SUPPRESS,
                          help=text("lang"))
    p_status.add_argument("-h", "--help", action="help", help=text("help"))

    p_set = subparsers.add_parser(
        "set",
        help=text("set_help"),
        description=text("set_help"),
        epilog=text("ex_set"),
        add_help=False,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_set.add_argument("--monthly", type=_parse_positive_usd_arg, default=None,
                       metavar="USD", help=text("monthly"))
    p_set.add_argument("--daily", type=_parse_positive_usd_arg, default=None,
                       metavar="USD", help=text("daily"))
    p_set.add_argument("--warn-pct", type=_parse_warn_pct_arg, default=None,
                       metavar="PCT", help=text("warn_pct"))
    p_set.add_argument("--json", action="store_true", help=text("json"))
    p_set.add_argument("--lang", choices=lang_module.SUPPORTED, default=argparse.SUPPRESS,
                       help=text("lang"))
    p_set.add_argument("-h", "--help", action="help", help=text("help"))

    p_clear = subparsers.add_parser(
        "clear",
        help=text("clear_help"),
        description=text("clear_help"),
        epilog=text("ex_clear"),
        add_help=False,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_clear.add_argument("--json", action="store_true", help=text("json"))
    p_clear.add_argument("--lang", choices=lang_module.SUPPORTED, default=argparse.SUPPRESS,
                         help=text("lang"))
    p_clear.add_argument("-h", "--help", action="help", help=text("help"))

    p_check = subparsers.add_parser(
        "check",
        help=text("check_help"),
        description=text("check_help"),
        epilog=text("ex_check"),
        add_help=False,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_check.add_argument("--fail-on", choices=_CHECK_FAIL_ON, default="over",
                         help=text("fail_on"))
    p_check.add_argument("--monthly", type=_parse_positive_usd_arg, default=None,
                         metavar="USD", help=text("monthly_override"))
    p_check.add_argument("--daily", type=_parse_positive_usd_arg, default=None,
                         metavar="USD", help=text("daily_override"))
    p_check.add_argument("--warn", "--warn-pct", dest="warn_pct",
                         type=_parse_warn_pct_arg, default=None,
                         metavar="PCT", help=text("warn_override"))
    p_check.add_argument("--format", choices=_CHECK_FORMATS, default=None,
                         help=text("format"))
    p_check.add_argument("--json", action="store_true", help=text("json"))
    p_check.add_argument("--allow-unconfigured", action="store_true",
                         help=text("allow_unconfigured"))
    p_check.add_argument("--demo", action="store_true", help=text("demo"))
    p_check.add_argument("--source", action="append",
                         choices=sorted(source_registry.NAMES) + ["auto"],
                         help=text("source"))
    p_check.add_argument("--timezone", metavar="ZONE", help=text("timezone"))
    p_check.add_argument("--lang", choices=lang_module.SUPPORTED, default=argparse.SUPPRESS,
                         help=text("lang"))
    p_check.add_argument("-h", "--help", action="help", help=text("help"))

    return parser


def _strip_budget_command(raw_argv):
    result = []
    removed = False
    i = 0
    n = len(raw_argv)
    while i < n:
        tok = raw_argv[i]
        if not removed:
            if tok == "--":
                if i + 1 < n and raw_argv[i + 1] == "budget":
                    removed = True
                    result.extend(raw_argv[i + 2:])
                    break
                result.extend(raw_argv[i:])
                break
            if tok in _VALUE_FLAGS_BEFORE_BUDGET and i + 1 < n:
                result.append(tok)
                result.append(raw_argv[i + 1])
                i += 2
                continue
            if tok == "budget":
                removed = True
                i += 1
                continue
        result.append(tok)
        i += 1
    return result


def _default_status_action(stripped):
    """Insert implicit ``status`` when no action is given (except top-level --help)."""
    i = 0
    n = len(stripped)
    saw_help = False
    first_pos_idx = None
    while i < n:
        tok = stripped[i]
        if tok == "--":
            break
        if tok in ("-h", "--help"):
            saw_help = True
            i += 1
            continue
        if tok in ("--lang", "--source", "--timezone") and i + 1 < n:
            i += 2
            continue
        if tok.startswith(("--lang=", "--source=", "--timezone=")):
            i += 1
            continue
        if tok.startswith("-"):
            i += 1
            continue
        first_pos_idx = i
        break
    if first_pos_idx is not None:
        return stripped
    if saw_help:
        return stripped
    return ["status", *stripped]


def run_cli(argv, *, stream=None, err_stream=None):
    """Entry point for ``tokens budget [status|set|clear|check]``."""
    from .cli import cli_error_language, cli_lang_hint, cli_message

    out = sys.stdout if stream is None else stream
    err = sys.stderr if err_stream is None else err_stream
    raw = list(argv)
    hint_lang = cli_error_language(cli_lang_hint(raw))
    parser = build_parser(hint_lang)
    args = parser.parse_args(_default_status_action(_strip_budget_command(raw)))
    try:
        resolved_lang = lang_module.resolve_lang(getattr(args, "lang", None))
    except ValueError as exc:
        parser.error(str(exc))
    parser.lang = resolved_lang

    action = args.action
    if action == "set":
        try:
            cfg, path = update_budget(
                monthly_usd=args.monthly,
                daily_usd=args.daily,
                warn_percent=args.warn_pct,
            )
        except ValueError:
            parser.error(_text(resolved_lang, "err_need_limit"))
        if args.json:
            payload = dict(cfg)
            payload["path"] = path
            out.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
            return 0
        out.write(_text(resolved_lang, "set_ok", path=path) + "\n")
        if cfg["monthly_usd"] is not None:
            out.write(_text(resolved_lang, "set_monthly",
                            value=_format_usd(cfg["monthly_usd"], trim_whole=True)) + "\n")
        if cfg["daily_usd"] is not None:
            out.write(_text(resolved_lang, "set_daily",
                            value=_format_usd(cfg["daily_usd"], trim_whole=True)) + "\n")
        out.write(_text(resolved_lang, "set_warn", value=cfg["warn_percent"]) + "\n")
        return 0

    if action == "clear":
        path = budget_config_path()
        removed = clear_budget()
        msg = _text(resolved_lang, "cleared" if removed else "clear_missing", path=path)
        if args.json:
            out.write(json.dumps({
                "ok": True,
                "removed": removed,
                "path": path,
                "message": msg,
            }, ensure_ascii=False, indent=2) + "\n")
            return 0
        out.write(msg + "\n")
        return 0

    if action == "status":
        if args.timezone:
            try:
                config.set_timezone(args.timezone)
            except ValueError:
                parser.fail("invalid_value", flag="--timezone", value=repr(args.timezone),
                            expected=cli_message(resolved_lang, "expected_timezone"))
        cfg = load_budget()
        today = datetime.now(config.TZ).date()
        tz_name = config.timezone_name()
        if cfg is None and not args.json:
            out.write(format_status(compute_status([], today=today, tz_name=tz_name, budget_cfg=None),
                                    lang=resolved_lang) + "\n")
            return 0
        from . import readers, sources as source_registry
        selected_sources, _detected, _skipped, _auto = source_registry.resolve(
            args.source or config.DEFAULT_SOURCES)
        if selected_sources:
            try:
                records = readers.read_all(sources=selected_sources, use_cache=True)
            except readers.CollectionIncompleteError:
                err.write(_text(resolved_lang, "err_incomplete") + "\n")
                return 1
        else:
            records = []
        report = compute_status(records, today=today, tz_name=tz_name, budget_cfg=cfg)
        if args.json:
            out.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
        else:
            out.write(format_status(report, lang=resolved_lang, stream=out) + "\n")
        return 0

    if action == "check":
        if args.json and args.format is not None and args.format != "json":
            parser.error(_text(resolved_lang, "err_format_conflict", fmt=args.format))
        output_format = "json" if args.json else (args.format or "term")
        if args.timezone:
            try:
                config.set_timezone(args.timezone)
            except ValueError:
                parser.fail("invalid_value", flag="--timezone", value=repr(args.timezone),
                            expected=cli_message(resolved_lang, "expected_timezone"))
        today = datetime.now(config.TZ).date()
        tz_name = config.timezone_name()
        if args.demo:
            effective_cfg, overrides = resolve_effective_budget(
                None,
                monthly_usd=args.monthly,
                daily_usd=args.daily,
                warn_percent=args.warn_pct,
                demo=True,
            )
            status_report = build_demo_status(today=today, tz_name=tz_name, budget_cfg=effective_cfg)
        else:
            saved_cfg = load_budget()
            effective_cfg, overrides = resolve_effective_budget(
                saved_cfg,
                monthly_usd=args.monthly,
                daily_usd=args.daily,
                warn_percent=args.warn_pct,
                demo=False,
            )
            if effective_cfg is None:
                days_in_month = calendar.monthrange(today.year, today.month)[1]
                status_report = {
                    "schema": BUDGET_SCHEMA,
                    "configured": False,
                    "timezone": tz_name,
                    "month": today.strftime("%Y-%m"),
                    "today": today.isoformat(),
                    "days_elapsed": max(1, today.day),
                    "days_in_month": days_in_month,
                    "days_left": max(0, days_in_month - today.day),
                    "monthly_usd": None,
                    "month_spent_usd": 0.0,
                    "month_percent": None,
                    "daily_usd": None,
                    "today_spent_usd": 0.0,
                    "daily_percent": None,
                    "warn_percent": DEFAULT_WARN_PERCENT,
                    "warn": False,
                    "daily_burn_usd": 0.0,
                    "projected_month_usd": 0.0,
                    "projected_cap_day": None,
                    "days_until_cap": None,
                    "by_source": [],
                    "unpriced_tokens": 0,
                    "today_unpriced_tokens": 0,
                    "priced_tokens": 0,
                    "today_priced_tokens": 0,
                    "updated_at": None,
                }
            else:
                from . import readers, sources as source_registry
                selected_sources, _detected, _skipped, _auto = source_registry.resolve(
                    args.source or config.DEFAULT_SOURCES)
                if selected_sources:
                    try:
                        # Strictly read-only: never load or write the scan cache.
                        records = readers.read_all(sources=selected_sources, use_cache=False)
                    except readers.CollectionIncompleteError:
                        err.write(_text(resolved_lang, "err_incomplete") + "\n")
                        return EXIT_USAGE
                else:
                    records = []
                status_report = compute_status(records, today=today, tz_name=tz_name,
                                               budget_cfg=effective_cfg)

        result = compute_check(
            status_report,
            fail_on=args.fail_on,
            allow_unconfigured=args.allow_unconfigured,
            demo=args.demo,
            ephemeral_overrides=overrides,
        )
        if output_format == "json":
            out.write(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
        elif output_format == "github-summary":
            out.write(format_check_github_summary(result, lang=resolved_lang) + "\n")
        else:
            out.write(format_check_term(result, lang=resolved_lang, stream=out) + "\n")
        return result["exit_code"]

    parser.error(f"unknown action: {action}")
