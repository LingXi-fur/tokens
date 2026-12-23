"""Local monthly & daily spend budget tracking (pure stdlib, 100% offline).

Stores only numeric limits, warning percentage, and a UTC timestamp in
``budget-v1.json`` inside ``config.CACHE_DIR`` (mode ``0600`` on POSIX,
atomic ``os.replace()``).  Never reads message bodies and never makes network
requests.
"""
import calendar
from datetime import datetime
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
_ACTIONS = ("status", "set", "clear")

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
        "source": "log source; repeat to combine sources (default: auto)",
        "timezone": "IANA timezone, for example Europe/Berlin",
        "monthly": "monthly budget limit in USD (finite positive number)",
        "daily": "daily budget limit in USD (finite positive number)",
        "warn_pct": "warning threshold percentage (integer 1..100, default: 80)",
        "json": "print machine-readable JSON",
        "lang": "output language (en or zh)",
        "help": "show this help message and exit",
        "ex_budget": (
            "Examples:\n"
            "  tokens budget status\n"
            "  tokens budget set --monthly 100\n"
            "  tokens budget set --daily 10 --warn-pct 85\n"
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
        "source": "日志来源；可重复指定以合并多个来源（默认：auto）",
        "timezone": "IANA 时区，例如 Europe/Berlin",
        "monthly": "月度预算上限（美元，有限正数）",
        "daily": "每日预算上限（美元，有限正数）",
        "warn_pct": "提醒阈值百分比（1..100 整数，默认 80）",
        "json": "输出机器可读 JSON",
        "lang": "输出语言（en 或 zh）",
        "help": "显示此帮助信息并退出",
        "ex_budget": (
            "示例：\n"
            "  tokens budget status\n"
            "  tokens budget set --monthly 100\n"
            "  tokens budget set --daily 10 --warn-pct 85\n"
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


def compute_status(records, *, today, tz_name=None, budget_cfg=None, cache_dir=None):
    """Compute current month & today estimated spend, burn rate, and projection."""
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

    for record in records or ():
        if not isinstance(record, dict):
            continue
        day = record.get("date")
        if not isinstance(day, str) or not _ISO_DAY_RE.match(day):
            continue
        if day < month_start or day > today_str:
            continue
        is_today = (day == today_str)
        raw_total = record.get("total")
        row_tokens = (
            raw_total
            if not isinstance(raw_total, bool) and isinstance(raw_total, int) and raw_total > 0
            else 0
        )
        parts, rates = outcomes._model_rates(record, rates_table)
        if parts is None:
            month_unpriced_tokens += row_tokens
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
        if is_today:
            today_cost += row_usd
            today_priced_tokens += row_tokens

    month_spent_usd = round(float(month_cost), 6)
    today_spent_usd = round(float(today_cost), 6)
    daily_burn_usd = round(month_spent_usd / days_elapsed, 6)
    projected_month_usd = round(month_spent_usd / days_elapsed * days_in_month, 6)

    cfg = budget_cfg if budget_cfg is not None else None
    configured = cfg is not None
    monthly_usd = cfg["monthly_usd"] if configured else None
    daily_usd = cfg["daily_usd"] if configured else None
    warn_percent = cfg["warn_percent"] if configured else DEFAULT_WARN_PERCENT
    updated_at = cfg["updated_at"] if configured else None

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
        "unpriced_tokens": month_unpriced_tokens,
        "today_unpriced_tokens": today_unpriced_tokens,
        "priced_tokens": month_priced_tokens,
        "today_priced_tokens": today_priced_tokens,
        "updated_at": updated_at,
    }


def format_status(report, lang="en"):
    """Format a budget status dict for terminal output."""
    if not report.get("configured"):
        return "\n".join([
            _text(lang, "not_configured"),
            _text(lang, "configure_hint"),
        ])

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

    lines.append(_text(
        lang,
        "pace_line",
        burn=_format_usd(report["daily_burn_usd"]),
        projected=_format_usd(report["projected_month_usd"]),
    ))
    if report["warn"]:
        lines.append("  " + _text(lang, "warn_badge", warn_pct=report["warn_percent"]))
    if report["unpriced_tokens"] > 0:
        lines.append(_text(lang, "unpriced_note", tokens=report["unpriced_tokens"]))
    lines.append(_text(lang, "estimate_note"))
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
    """Entry point for ``tokens budget [status|set|clear]``."""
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
            out.write(format_status(report, lang=resolved_lang) + "\n")
        return 0

    parser.error(f"unknown action: {action}")
