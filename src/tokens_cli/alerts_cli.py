"""First-class read-only CLI for spend alerts (`tokens alerts`).

Subcommands:
  * ``tokens alerts`` / ``tokens alerts status``: read-only config, history,
    and recent sanitized events (never creates or modifies ``alerts-v1.json``).
  * ``tokens alerts simulate``: offline rule backtest against local logs
    (all 9 sources including ``ccr``) or ``--demo`` synthetic samples, with
    zero state writes, OS notifications, or network calls.
  * ``tokens alerts preview``: offline webhook URL validation (SSRF/private/HTTP
    blocking) and redacted payload preview for ``generic``, ``slack``,
    ``discord``, ``feishu``, ``wecom``, and ``dingtalk``.

Zero external dependencies, Python 3.9+, strictly offline and read-only.
"""
from __future__ import annotations

from datetime import datetime, time
from decimal import Decimal
import json
import re
import sys
import unicodedata
from typing import Any

from . import lang as lang_module

ACTIONS: tuple[str, ...] = ("status", "simulate", "preview")
TARGETS: tuple[str, ...] = ("generic", "slack", "discord", "feishu", "wecom", "dingtalk")
SEVERITIES: tuple[str, ...] = ("warning", "critical")

DEFAULT_HOURS = 24
MIN_HOURS = 1
MAX_HOURS = 8760
DEFAULT_TARGET = "generic"
DEFAULT_SEVERITY = "warning"
MAX_RECENT_DISPLAY = 10

STATUS_SCHEMA = "tokens.alerts_status.v1"
SIMULATE_SCHEMA = "tokens.alerts_simulate.v1"

_ASCII_INT_RE = re.compile(r"^[0-9]+$")
_VALUE_FLAGS_BEFORE_CMD = frozenset({
    "--since", "--until", "--days", "--weeks", "--months", "--source",
    "--output", "--timezone", "--lang", "--interval", "--port", "--format",
    "--limit", "--kind", "--theme", "--skin", "--period", "--metric",
    "--style", "--label", "--exclude", "--safety-margin",
    "--hours", "--threshold", "--webhook", "--target", "--severity",
})

_TEXT: dict[str, dict[str, str]] = {
    "en": {
        "prefix": "error: ",
        "help": (
            "usage: tokens alerts [status|simulate|preview] [options]\n"
            "\n"
            "Inspect spend alert configuration, backtest alert rules offline, "
            "and dry-run webhook payloads without writing state or sending network requests.\n"
            "\n"
            "actions:\n"
            "  status     Show read-only alert config, history stats, and recent events (default)\n"
            "  simulate   Backtest alert rules offline on local logs or --demo data\n"
            "  preview    Validate a webhook URL and preview the redacted JSON payload offline\n"
            "\n"
            "options:\n"
            "  --hours N                              History window in hours for status, 1..8760 (default: 24)\n"
            "  --threshold USD                        Absolute hourly USD threshold for simulate\n"
            "  --source NAME                          Filter log source for simulate (repeatable)\n"
            "  --demo                                 Use synthetic demo records for simulate\n"
            "  --webhook URL                          Target HTTPS webhook URL (required for preview)\n"
            "  --target {generic,slack,discord,feishu,wecom,dingtalk}\n"
            "                                         Payload format for preview (default: generic)\n"
            "  --severity {warning,critical}          Sample event severity for preview (default: warning)\n"
            "  --markdown                             Print GitHub-flavored Markdown output\n"
            "  --json                                 Print strict machine-readable JSON\n"
            "  --timezone ZONE                        IANA timezone override for simulate\n"
            "  --lang {en,zh}                         Output language\n"
            "  --no-cache                             Bypass reader cache for simulate\n"
            "  -h, --help                             Show this help message and exit\n"
            "\n"
            "Examples:\n"
            "  tokens alerts status --hours 24\n"
            "  tokens alerts simulate --demo --threshold 0.05 --markdown\n"
            "  tokens alerts preview --webhook https://alerts.example.org/hook --target slack --json\n"
            "  tokens alerts preview --webhook https://alerts.example.org/hook --target wecom --json\n"
        ),
        "help_status": (
            "usage: tokens alerts status [--hours N] [--markdown | --json] [--lang {en,zh}]\n"
            "\n"
            "Show read-only spend alert configuration, history statistics, and recent events.\n"
            "\n"
            "options:\n"
            "  --hours N       History window in hours, 1..8760 (default: 24)\n"
            "  --markdown      Print GitHub-flavored Markdown output\n"
            "  --json          Print strict machine-readable JSON\n"
            "  --lang {en,zh}  Output language\n"
            "  -h, --help      Show this help message and exit\n"
            "\n"
            "Examples:\n"
            "  tokens alerts status\n"
            "  tokens alerts status --hours 168 --json\n"
        ),
        "help_simulate": (
            "usage: tokens alerts simulate [--threshold USD] [--source NAME ...] [--demo]\n"
            "                              [--markdown | --json] [--timezone ZONE]\n"
            "                              [--lang {en,zh}] [--no-cache]\n"
            "\n"
            "Backtest spend alert rules offline with zero side effects.\n"
            "\n"
            "options:\n"
            "  --threshold USD  Absolute hourly USD threshold override (finite positive)\n"
            "  --source NAME    Log source to include (repeatable; supports all 9 sources incl. ccr)\n"
            "  --demo           Use deterministic synthetic demo records offline\n"
            "  --markdown       Print GitHub-flavored Markdown output\n"
            "  --json           Print strict machine-readable JSON\n"
            "  --timezone ZONE  IANA timezone override (e.g. UTC, Asia/Shanghai)\n"
            "  --lang {en,zh}   Output language\n"
            "  --no-cache       Bypass local reader cache\n"
            "  -h, --help       Show this help message and exit\n"
            "\n"
            "Examples:\n"
            "  tokens alerts simulate --demo --threshold 0.05\n"
            "  tokens alerts simulate --source claude --source ccr --json\n"
        ),
        "help_preview": (
            "usage: tokens alerts preview --webhook URL\n"
            "                             [--target {generic,slack,discord,feishu,wecom,dingtalk}]\n"
            "                             [--severity {warning,critical}]\n"
            "                             [--markdown | --json] [--lang {en,zh}]\n"
            "\n"
            "Validate a webhook URL and preview the redacted JSON payload completely offline.\n"
            "\n"
            "options:\n"
            "  --webhook URL                            HTTPS webhook URL to validate (required)\n"
            "  --target {generic,slack,discord,feishu,wecom,dingtalk}\n"
            "                                           Webhook payload format (default: generic)\n"
            "  --severity {warning,critical}            Sample alert severity (default: warning)\n"
            "  --markdown                               Print GitHub-flavored Markdown output\n"
            "  --json                                   Print strict machine-readable JSON\n"
            "  --lang {en,zh}                           Output language\n"
            "  -h, --help                               Show this help message and exit\n"
            "\n"
            "Examples:\n"
            "  tokens alerts preview --webhook https://alerts.example.org/hook\n"
            "  tokens alerts preview --webhook https://alerts.example.org/hook --target feishu --severity critical --json\n"
            "  tokens alerts preview --webhook https://alerts.example.org/hook --target wecom --json\n"
            "  tokens alerts preview --webhook https://alerts.example.org/hook --target dingtalk --markdown\n"
        ),
        "missing_value": "missing value for {flag}",
        "unexpected_args": "unrecognized argument: {args}",
        "invalid_action": "invalid alerts action {value!r}; choose from status, simulate, preview",
        "invalid_lang": "invalid value for --lang: {value!r}; choose from en, zh",
        "invalid_hours": "invalid value for --hours: {value!r}; expected an integer between 1 and 8760",
        "invalid_threshold": "invalid value for --threshold: {value!r}; expected a finite positive USD amount (0.000001..1000000)",
        "invalid_source": "invalid value for --source: {value!r}; choose from {choices}",
        "invalid_timezone": "invalid value for --timezone: {value!r}; expected an IANA zone name such as Europe/Berlin",
        "invalid_target": "invalid value for --target: {value!r}; choose from generic, slack, discord, feishu, wecom, dingtalk",
        "invalid_severity": "invalid value for --severity: {value!r}; choose from warning, critical",
        "missing_webhook": "missing required argument: --webhook",
        "conflict_json_markdown": "--json and --markdown cannot be used together",
        "flag_not_allowed": "{flag} is not supported for alerts {action}",
        "incomplete_collection": "Local log collection is incomplete; alert simulation was skipped.",
        "enabled_on": "enabled (TOKENS_ALERTS=1)",
        "enabled_off": "disabled (set TOKENS_ALERTS=1 to enable)",
        "status_title": "Spend alerts status",
        "status_line_state": "State:     {state}",
        "status_line_abs": "Threshold: {value}",
        "status_abs_off": "off (TOKENS_ALERT_SESSION_USD unset)",
        "status_line_rule": "Rule:      P99 x{mult} (min ${min_usd:.2f}, {days}d baseline), {win}m window, {cool}h cooldown",
        "status_line_history": "History ({hours}h): {in_window} in window / {total} stored | critical: {critical} | warning: {warning} | max: ${max_cost:,.2f}",
        "status_recent_header": "Recent events ({count}):",
        "status_recent_none": "Recent events: none.",
        "sim_title": "Spend alerts simulation",
        "sim_mode_demo": "demo (synthetic data)",
        "sim_mode_local": "local logs",
        "sim_line_mode": "Mode:      {mode}",
        "sim_line_sources": "Sources:   {sources}",
        "sim_line_tz": "Timezone:  {tz}",
        "sim_line_sessions": "Sessions:  {count} active in 60m window",
        "sim_line_thr": "Threshold: {value}",
        "sim_thr_p99": "P99 rule only (no absolute override)",
        "sim_line_summary": "Result:    would fire {fire} | cooldown suppressed {suppressed} | highest: {highest}",
        "sim_none": "No alerts would fire.",
        "sim_fire_header": "Would fire ({count}):",
        "sim_supp_header": "Suppressed by cooldown ({count}):",
        "prev_title": "Webhook dispatch preview (offline dry-run)",
        "prev_status_ready": "READY",
        "prev_status_rejected": "REJECTED",
        "prev_line_status": "Status:    {status}",
        "prev_line_target": "Target:    {target}",
        "prev_line_severity": "Severity:  {severity}",
        "prev_line_url": "URL check: {result}",
        "prev_url_ok": "ok (host: {host})",
        "prev_url_bad": "rejected ({reason})",
        "prev_line_bytes": "Payload:   {size} bytes",
        "prev_line_error": "Error:     {error}",
        "prev_md_title": "### Webhook Preview - `{badge}`",
        "prev_md_meta": "Target: `{target}` | Severity: `{severity}` | URL: `{url_status}` | Payload: {size} bytes",
        "prev_md_host": "Host: `{host}`",
        "prev_md_reason": "Rejection reason: `{reason}`",
        "prev_md_note": "Offline dry-run only; no network request or DNS lookup was performed.",
    },
    "zh": {
        "prefix": "参数错误：",
        "help": (
            "用法：tokens alerts [status|simulate|preview] [选项]\n"
            "\n"
            "只读查看花费告警配置与历史、离线回测告警规则，以及离线预览脱敏 Webhook 载荷；"
            "绝不写入状态文件或发起任何网络请求。\n"
            "\n"
            "子命令：\n"
            "  status     只读显示告警开关、阈值配置、窗口统计与最近事件（默认）\n"
            "  simulate   基于本地日志或 --demo 合成样本离线回测告警规则\n"
            "  preview    离线校验 Webhook URL（SSRF/内网/非 HTTPS 拦截）并预览脱敏载荷\n"
            "\n"
            "选项：\n"
            "  --hours N                              status 统计窗口小时数，1..8760（默认：24）\n"
            "  --threshold USD                        simulate 绝对小时美元阈值覆盖\n"
            "  --source NAME                          simulate 日志来源（可重复，含 ccr 等全部 9 源）\n"
            "  --demo                                 simulate 使用离线合成示例数据\n"
            "  --webhook URL                          preview 目标 HTTPS Webhook URL（必需）\n"
            "  --target {generic,slack,discord,feishu,wecom,dingtalk}\n"
            "                                         preview 载荷格式（默认：generic）\n"
            "  --severity {warning,critical}          preview 示例告警级别（默认：warning）\n"
            "  --markdown                             输出 GitHub 风格 Markdown\n"
            "  --json                                 输出严格机器可读 JSON\n"
            "  --timezone ZONE                        simulate 时区覆盖\n"
            "  --lang {en,zh}                         输出语言\n"
            "  --no-cache                             simulate 忽略本地解析缓存\n"
            "  -h, --help                             显示此帮助信息并退出\n"
            "\n"
            "示例：\n"
            "  tokens alerts status --hours 24\n"
            "  tokens alerts simulate --demo --threshold 0.05 --markdown\n"
            "  tokens alerts preview --webhook https://alerts.example.org/hook --target feishu --json\n"
            "  tokens alerts preview --webhook https://alerts.example.org/hook --target wecom --json\n"
        ),
        "help_status": (
            "用法：tokens alerts status [--hours N] [--markdown | --json] [--lang {en,zh}]\n"
            "\n"
            "只读显示花费告警配置、窗口统计与最近事件。\n"
            "\n"
            "选项：\n"
            "  --hours N       统计窗口小时数，1..8760（默认：24）\n"
            "  --markdown      输出 GitHub 风格 Markdown\n"
            "  --json          输出严格机器可读 JSON\n"
            "  --lang {en,zh}  输出语言\n"
            "  -h, --help      显示此帮助信息并退出\n"
            "\n"
            "示例：\n"
            "  tokens alerts status\n"
            "  tokens alerts status --hours 168 --json\n"
        ),
        "help_simulate": (
            "用法：tokens alerts simulate [--threshold USD] [--source NAME ...] [--demo]\n"
            "                             [--markdown | --json] [--timezone ZONE]\n"
            "                             [--lang {en,zh}] [--no-cache]\n"
            "\n"
            "纯只读离线回测花费告警规则，无任何副作用。\n"
            "\n"
            "选项：\n"
            "  --threshold USD  绝对小时美元阈值（有限正数）\n"
            "  --source NAME    日志来源（可重复，支持含 ccr 在内的全部 9 源）\n"
            "  --demo           使用离线确定性合成示例数据\n"
            "  --markdown       输出 GitHub 风格 Markdown\n"
            "  --json           输出严格机器可读 JSON\n"
            "  --timezone ZONE  IANA 时区覆盖（如 UTC、Asia/Shanghai）\n"
            "  --lang {en,zh}   输出语言\n"
            "  --no-cache       忽略本地解析缓存\n"
            "  -h, --help       显示此帮助信息并退出\n"
            "\n"
            "示例：\n"
            "  tokens alerts simulate --demo --threshold 0.05\n"
            "  tokens alerts simulate --source claude --source ccr --json\n"
        ),
        "help_preview": (
            "用法：tokens alerts preview --webhook URL\n"
            "                            [--target {generic,slack,discord,feishu,wecom,dingtalk}]\n"
            "                            [--severity {warning,critical}]\n"
            "                            [--markdown | --json] [--lang {en,zh}]\n"
            "\n"
            "完全离线校验 Webhook URL 并预览脱敏后的 JSON 载荷。\n"
            "\n"
            "选项：\n"
            "  --webhook URL                            待校验的 HTTPS Webhook URL（必需）\n"
            "  --target {generic,slack,discord,feishu,wecom,dingtalk}\n"
            "                                           Webhook 载荷格式（默认：generic）\n"
            "  --severity {warning,critical}            示例告警级别（默认：warning）\n"
            "  --markdown                               输出 GitHub 风格 Markdown\n"
            "  --json                                   输出严格机器可读 JSON\n"
            "  --lang {en,zh}                           输出语言\n"
            "  -h, --help                               显示此帮助信息并退出\n"
            "\n"
            "示例：\n"
            "  tokens alerts preview --webhook https://alerts.example.org/hook\n"
            "  tokens alerts preview --webhook https://alerts.example.org/hook --target feishu --severity critical --json\n"
            "  tokens alerts preview --webhook https://alerts.example.org/hook --target wecom --json\n"
            "  tokens alerts preview --webhook https://alerts.example.org/hook --target dingtalk --markdown\n"
        ),
        "missing_value": "{flag} 缺少参数值",
        "unexpected_args": "无法识别的参数：{args}",
        "invalid_action": "未知的 alerts 操作 {value!r}；可选：status、simulate、preview",
        "invalid_lang": "--lang 的值 {value!r} 无效；可选值：en、zh",
        "invalid_hours": "--hours 的值 {value!r} 无效；应为 1 到 8760 之间的整数",
        "invalid_threshold": "--threshold 的值 {value!r} 无效；应为有限的正数美元金额（0.000001..1000000）",
        "invalid_source": "--source 的值 {value!r} 无效；可选值：{choices}",
        "invalid_timezone": "--timezone 的值 {value!r} 无效；应为 IANA 时区名称，例如 Europe/Berlin",
        "invalid_target": "--target 的值 {value!r} 无效；可选值：generic、slack、discord、feishu、wecom、dingtalk",
        "invalid_severity": "--severity 的值 {value!r} 无效；可选值：warning、critical",
        "missing_webhook": "缺少必需参数：--webhook",
        "conflict_json_markdown": "--json 和 --markdown 不能同时使用",
        "flag_not_allowed": "alerts {action} 不支持参数 {flag}",
        "incomplete_collection": "本地日志采集不完整，已跳过告警回测。",
        "enabled_on": "已启用（TOKENS_ALERTS=1）",
        "enabled_off": "未启用（设置 TOKENS_ALERTS=1 开启）",
        "status_title": "花费告警状态",
        "status_line_state": "开关状态： {state}",
        "status_line_abs": "绝对阈值： {value}",
        "status_abs_off": "未设置（TOKENS_ALERT_SESSION_USD）",
        "status_line_rule": "检测规则： P99 x{mult}（下限 ${min_usd:.2f}，{days} 天基线），{win} 分钟窗口，{cool} 小时冷却",
        "status_line_history": "历史（{hours}h）：窗口内 {in_window} / 已存 {total} | 严重：{critical} | 警告：{warning} | 最高：${max_cost:,.2f}",
        "status_recent_header": "最近事件（{count}）：",
        "status_recent_none": "最近事件：暂无。",
        "sim_title": "花费告警离线回测",
        "sim_mode_demo": "demo（合成示例数据）",
        "sim_mode_local": "本地日志",
        "sim_line_mode": "数据模式： {mode}",
        "sim_line_sources": "来源范围： {sources}",
        "sim_line_tz": "当前时区： {tz}",
        "sim_line_sessions": "活跃会话： {count}（60 分钟窗口）",
        "sim_line_thr": "绝对阈值： {value}",
        "sim_thr_p99": "仅使用 P99 规则（未覆盖绝对阈值）",
        "sim_line_summary": "回测结果： 将触发 {fire} | 冷却抑制 {suppressed} | 最高级别：{highest}",
        "sim_none": "未触发任何告警。",
        "sim_fire_header": "将触发（{count}）：",
        "sim_supp_header": "冷却抑制（{count}）：",
        "prev_title": "Webhook 离线预览（dry-run）",
        "prev_status_ready": "就绪",
        "prev_status_rejected": "已拒绝",
        "prev_line_status": "状态：     {status}",
        "prev_line_target": "目标格式： {target}",
        "prev_line_severity": "告警级别： {severity}",
        "prev_line_url": "URL 校验： {result}",
        "prev_url_ok": "通过（主机：{host}）",
        "prev_url_bad": "已拒绝（{reason}）",
        "prev_line_bytes": "载荷大小： {size} 字节",
        "prev_line_error": "错误：     {error}",
        "prev_md_title": "### Webhook 预览 - `{badge}`",
        "prev_md_meta": "目标：`{target}` | 级别：`{severity}` | URL：`{url_status}` | 载荷：{size} 字节",
        "prev_md_host": "主机：`{host}`",
        "prev_md_reason": "拒绝原因：`{reason}`",
        "prev_md_note": "纯离线 dry-run 预览，未发起任何网络请求或 DNS 解析。",
    },
}


def _t(lang: str, key: str, **kwargs: Any) -> str:
    table = _TEXT["zh"] if lang == "zh" else _TEXT["en"]
    template = table.get(key, _TEXT["en"][key])
    return template.format(**kwargs) if kwargs else template


def _scrub_err_token(value: str, max_len: int = 64) -> str:
    cleaned = "".join(
        ch for ch in str(value)
        if ord(ch) >= 0x20 and ord(ch) != 0x7F and unicodedata.category(ch) not in ("Cc", "Cf", "Zl", "Zp")
    )
    cleaned = cleaned.replace("\r", " ").replace("\n", " ").replace("\t", " ").strip()
    if len(cleaned) > max_len:
        cleaned = cleaned[:max_len] + "..."
    return cleaned


def _err_line(lang: str, key: str, **kwargs: Any) -> str:
    body = _t(lang, key, **kwargs)
    return f"tokens alerts: {_t(lang, 'prefix')}{body}\n"


def _write_text_safe(stream: Any, text: str) -> None:
    try:
        stream.write(text)
    except UnicodeEncodeError:
        enc = getattr(stream, "encoding", None) or "ascii"
        safe = text.encode(enc, errors="replace").decode(enc, errors="replace")
        stream.write(safe)


def _write_json_safe(stream: Any, payload: Any) -> None:
    raw = json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    try:
        stream.write(raw)
    except UnicodeEncodeError:
        stream.write(json.dumps(payload, ensure_ascii=True, indent=2, allow_nan=False) + "\n")


def _resolve_error_lang(hint: str | None) -> str:
    try:
        return lang_module.resolve_lang(hint)
    except ValueError:
        return "en"


def _extract_lang_hint(raw: list[str]) -> str | None:
    value: str | None = None
    i = 0
    while i < len(raw):
        tok = raw[i]
        if tok == "--":
            break
        if tok == "--lang" and i + 1 < len(raw):
            value = raw[i + 1]
            i += 2
            continue
        if tok.startswith("--lang="):
            value = tok.split("=", 1)[1]
        i += 1
    return value


def _strip_alerts_command(raw: list[str]) -> list[str]:
    result: list[str] = []
    skipped = False
    i = 0
    n = len(raw)
    while i < n:
        tok = raw[i]
        if tok == "--":
            result.extend(raw[i:])
            break
        if not skipped and tok == "alerts":
            skipped = True
            i += 1
            continue
        if not skipped and tok in _VALUE_FLAGS_BEFORE_CMD and i + 1 < n:
            result.extend((tok, raw[i + 1]))
            i += 2
            continue
        result.append(tok)
        i += 1
    return result


def _parse_hours(raw: str) -> int | None:
    if not isinstance(raw, str):
        return None
    if not _ASCII_INT_RE.fullmatch(raw):
        return None
    value = int(raw)
    if value < MIN_HOURS or value > MAX_HOURS:
        return None
    return value


def _parse_threshold(raw: str) -> Decimal | None:
    if not isinstance(raw, str):
        return None
    if any(
        ord(ch) < 0x20 or ord(ch) == 0x7F or unicodedata.category(ch) in ("Cc", "Cf", "Zl", "Zp")
        for ch in raw
    ):
        return None
    from . import alerts

    return alerts._parse_positive_decimal(raw)


def _format_event_reason_en(item: dict[str, Any], alerts_mod: Any, threshold_usd: float | None) -> str:
    reason = item.get("reason")
    baseline = item.get("baseline")
    if reason == "absolute":
        if threshold_usd is not None and threshold_usd > 0:
            return f"absolute threshold (${threshold_usd:,.2f})"
        return "absolute threshold"
    if isinstance(baseline, (int, float)) and not isinstance(baseline, bool) and baseline > 0:
        return f"p99 spike (baseline ${baseline:,.2f})"
    return "p99 spike"


def _scrub_plain(value: Any, *, is_zh: bool, alerts_mod: Any, max_len: int = 256) -> str:
    text = alerts_mod._scrub_markdown_text(value, max_len=max_len)
    if not is_zh:
        text = alerts_mod._md_ensure_cp1252(text)
    return text


def _attach_demo_ccr_alert_sessions(
    records: list[dict[str, Any]],
    today: Any,
    tz: Any,
) -> list[dict[str, Any]]:
    """Attach synthetic session keys to sessionless demo CCR records for alert simulation.

    ``demo.py`` intentionally emits ``session=None`` for ``ccr`` to mirror the
    real ``ccr_usage.py`` contract, while ``alerts.simulate_alerts`` groups by
    session within the 60-minute window ending at ``12:00``.
    """
    out: list[dict[str, Any]] = []
    today_str = today.isoformat()
    today_window_ts = datetime.combine(today, time(11, 25), tzinfo=tz)
    window_start = datetime.combine(today, time(11, 0), tzinfo=tz)
    window_end = datetime.combine(today, time(12, 0), tzinfo=tz)
    has_today_ccr_in_window = False
    last_today_ccr_idx: int | None = None

    for rec in records:
        if rec.get("source") == "ccr" and not rec.get("session"):
            rec = dict(rec)
            rec["session"] = f"demo-ccr-{rec.get('date') or today_str}"
            if rec.get("date") == today_str:
                last_today_ccr_idx = len(out)
                raw_ts = str(rec.get("ts") or "")
                if raw_ts.endswith(("Z", "z")):
                    raw_ts = raw_ts[:-1] + "+00:00"
                try:
                    parsed = datetime.fromisoformat(raw_ts)
                except ValueError:
                    parsed = None
                if parsed is not None:
                    if parsed.tzinfo is None:
                        parsed = parsed.replace(tzinfo=tz)
                    if window_start < parsed <= window_end:
                        has_today_ccr_in_window = True
        out.append(rec)

    if last_today_ccr_idx is not None and not has_today_ccr_in_window:
        promoted = dict(out[last_today_ccr_idx])
        promoted["ts"] = today_window_ts.isoformat()
        out[last_today_ccr_idx] = promoted
    return out


def _render_status_plain(payload: dict[str, Any], *, lang: str, alerts_mod: Any) -> str:
    is_zh = lang == "zh"
    cfg = payload["config"]
    hist = payload["history"]
    recent = payload["recent"]
    by_sev = hist.get("by_severity", {})
    abs_usd = cfg.get("absolute_usd")
    abs_text = f"${abs_usd:,.2f}" if isinstance(abs_usd, (int, float)) else _t(lang, "status_abs_off")
    state_text = _t(lang, "enabled_on") if cfg.get("enabled") else _t(lang, "enabled_off")
    hours_val = int(hist.get("window_hours", DEFAULT_HOURS))

    lines = [
        _t(lang, "status_title"),
        _t(lang, "status_line_state", state=state_text),
        _t(lang, "status_line_abs", value=abs_text),
        _t(
            lang,
            "status_line_rule",
            mult=cfg.get("p99_multiplier", 3),
            min_usd=cfg.get("minimum_usd", 2.0),
            days=cfg.get("baseline_days", 14),
            win=cfg.get("window_minutes", 60),
            cool=cfg.get("cooldown_hours", 24),
        ),
        _t(
            lang,
            "status_line_history",
            hours=hours_val,
            in_window=hist.get("in_window", 0),
            total=hist.get("total", 0),
            critical=by_sev.get("critical", 0),
            warning=by_sev.get("warning", 0),
            max_cost=hist.get("max_cost", 0.0),
        ),
    ]
    if recent:
        lines.append(_t(lang, "status_recent_header", count=len(recent)))
        for entry in recent[:MAX_RECENT_DISPLAY]:
            sev = _scrub_plain(entry.get("severity", "warning"), is_zh=is_zh, alerts_mod=alerts_mod, max_len=16)
            src = _scrub_plain(entry.get("label") or entry.get("source") or "Unknown", is_zh=is_zh, alerts_mod=alerts_mod, max_len=64)
            cost_val = alerts_mod._safe_float(entry.get("cost"), default=0.0)
            at_val = _scrub_plain(entry.get("at") or "", is_zh=is_zh, alerts_mod=alerts_mod, max_len=32)
            if is_zh:
                detail = _scrub_plain(entry.get("message") or entry.get("reason") or "", is_zh=True, alerts_mod=alerts_mod)
            else:
                raw_msg = entry.get("message") or ""
                scrubbed_msg = alerts_mod._scrub_markdown_text(raw_msg, max_len=256)
                if scrubbed_msg and alerts_mod._is_cp1252_text(scrubbed_msg):
                    detail = alerts_mod._md_ensure_cp1252(scrubbed_msg)
                else:
                    detail = _format_event_reason_en(entry, alerts_mod, abs_usd)
            prefix = f"  - [{sev}] {src} ${cost_val:,.2f}"
            if at_val:
                prefix += f" ({at_val})"
            if detail:
                prefix += f": {detail}"
            lines.append(prefix)
    else:
        lines.append(_t(lang, "status_recent_none"))

    out = "\n".join(lines) + "\n"
    if not is_zh:
        out = alerts_mod._md_ensure_cp1252(out)
    return out


def _render_status_markdown(payload: dict[str, Any], *, lang: str, alerts_mod: Any) -> str:
    is_zh = lang == "zh"
    cfg = payload["config"]
    hist = payload["history"]
    recent = payload["recent"]
    abs_usd = cfg.get("absolute_usd")
    hours_val = int(hist.get("window_hours", DEFAULT_HOURS))
    if recent:
        md_input: dict[str, Any] = {
            **hist,
            "recent": recent,
            "threshold_usd": abs_usd,
        }
    else:
        md_input = {
            **hist,
            "threshold_usd": abs_usd,
        }
    body = alerts_mod.render_alerts_markdown(md_input, lang=lang, max_rows=MAX_RECENT_DISPLAY)
    state_label = "on" if cfg.get("enabled") else "off"
    if is_zh:
        state_zh = "启用" if cfg.get("enabled") else "未启用"
        thr_zh = f"${abs_usd:,.2f}" if isinstance(abs_usd, (int, float)) else "未设置"
        meta = f"开关：{state_zh}（`TOKENS_ALERTS=1`） | 绝对阈值：{thr_zh} | 窗口：{hours_val}h\n\n"
    else:
        thr_en = f"${abs_usd:,.2f}" if isinstance(abs_usd, (int, float)) else "off"
        meta = f"State: {state_label} (`TOKENS_ALERTS=1`) | Threshold: {thr_en} | Window: {hours_val}h\n\n"
    out = meta + body
    if not is_zh:
        out = alerts_mod._md_ensure_cp1252(out)
    return out


def _render_simulate_plain(payload: dict[str, Any], *, lang: str, alerts_mod: Any) -> str:
    is_zh = lang == "zh"
    thr_val = payload.get("threshold_usd")
    thr_text = f"${thr_val:,.2f}" if isinstance(thr_val, (int, float)) else _t(lang, "sim_thr_p99")
    mode_text = _t(lang, "sim_mode_demo") if payload.get("demo") else _t(lang, "sim_mode_local")
    sources = payload.get("sources") or []
    sources_text = ", ".join(str(s) for s in sources) if sources else "none"
    would_fire = payload.get("would_fire") or []
    suppressed = payload.get("suppressed") or []
    lines = [
        _t(lang, "sim_title"),
        _t(lang, "sim_line_mode", mode=mode_text),
        _t(lang, "sim_line_sources", sources=sources_text),
        _t(lang, "sim_line_tz", tz=payload.get("timezone", "local")),
        _t(lang, "sim_line_sessions", count=payload.get("session_count", 0)),
        _t(lang, "sim_line_thr", value=thr_text),
        _t(
            lang,
            "sim_line_summary",
            fire=len(would_fire),
            suppressed=len(suppressed),
            highest=payload.get("highest_severity", "none"),
        ),
    ]
    if would_fire:
        lines.append(_t(lang, "sim_fire_header", count=len(would_fire)))
        for item in would_fire[:MAX_RECENT_DISPLAY]:
            sev = _scrub_plain(item.get("severity", "warning"), is_zh=is_zh, alerts_mod=alerts_mod, max_len=16)
            src = _scrub_plain(item.get("label") or item.get("source") or "Unknown", is_zh=is_zh, alerts_mod=alerts_mod, max_len=64)
            cost_val = alerts_mod._safe_float(item.get("cost"), default=0.0)
            if is_zh:
                detail = _scrub_plain(item.get("message") or "", is_zh=True, alerts_mod=alerts_mod)
            else:
                detail = _format_event_reason_en(item, alerts_mod, thr_val)
            lines.append(f"  - [{sev}] {src} ${cost_val:,.2f}: {detail}")
    elif not suppressed:
        lines.append(_t(lang, "sim_none"))

    if suppressed:
        lines.append(_t(lang, "sim_supp_header", count=len(suppressed)))
        for item in suppressed[:MAX_RECENT_DISPLAY]:
            sev = _scrub_plain(item.get("severity", "warning"), is_zh=is_zh, alerts_mod=alerts_mod, max_len=16)
            src = _scrub_plain(item.get("label") or item.get("source") or "Unknown", is_zh=is_zh, alerts_mod=alerts_mod, max_len=64)
            cost_val = alerts_mod._safe_float(item.get("cost"), default=0.0)
            lines.append(f"  - [{sev}] {src} ${cost_val:,.2f} (cooldown)")

    out = "\n".join(lines) + "\n"
    if not is_zh:
        out = alerts_mod._md_ensure_cp1252(out)
    return out


def _render_preview_plain(payload: dict[str, Any], *, lang: str, alerts_mod: Any) -> str:
    is_zh = lang == "zh"
    ready = bool(payload.get("ready"))
    status_label = _t(lang, "prev_status_ready") if ready else _t(lang, "prev_status_rejected")
    url_valid = bool(payload.get("url_valid"))
    if url_valid:
        url_text = _t(lang, "prev_url_ok", host=payload.get("target_host") or "")
    else:
        url_text = _t(lang, "prev_url_bad", reason=payload.get("url_reason") or "invalid_url")
    lines = [
        _t(lang, "prev_title"),
        _t(lang, "prev_line_status", status=status_label),
        _t(lang, "prev_line_target", target=payload.get("target", "")),
        _t(lang, "prev_line_severity", severity=payload.get("severity", DEFAULT_SEVERITY)),
        _t(lang, "prev_line_url", result=url_text),
        _t(lang, "prev_line_bytes", size=payload.get("payload_bytes", 0)),
    ]
    if payload.get("error"):
        lines.append(_t(lang, "prev_line_error", error=payload["error"]))
    if payload.get("payload") is not None:
        lines.append(
            json.dumps(
                payload["payload"],
                ensure_ascii=not is_zh,
                indent=2,
                allow_nan=False,
            )
        )
    out = "\n".join(lines) + "\n"
    if not is_zh:
        out = alerts_mod._md_ensure_cp1252(out)
    return out


def _render_preview_markdown(payload: dict[str, Any], *, lang: str, alerts_mod: Any) -> str:
    is_zh = lang == "zh"
    ready = bool(payload.get("ready"))
    badge = _t(lang, "prev_status_ready") if ready else _t(lang, "prev_status_rejected")
    url_valid = bool(payload.get("url_valid"))
    url_status = "valid" if url_valid else "rejected"
    if is_zh:
        url_status = "通过" if url_valid else "已拒绝"
    lines = [
        _t(lang, "prev_md_title", badge=badge),
        "",
        _t(
            lang,
            "prev_md_meta",
            target=payload.get("target", ""),
            severity=payload.get("severity", DEFAULT_SEVERITY),
            url_status=url_status,
            size=payload.get("payload_bytes", 0),
        ),
    ]
    if url_valid and payload.get("target_host"):
        lines.append(_t(lang, "prev_md_host", host=payload["target_host"]))
    elif not url_valid:
        lines.append(_t(lang, "prev_md_reason", reason=payload.get("url_reason") or "invalid_url"))
    if payload.get("error"):
        lines.append(f"Error: `{payload['error']}`" if not is_zh else f"错误：`{payload['error']}`")
    if payload.get("payload") is not None:
        lines.append("")
        lines.append("```json")
        lines.append(
            json.dumps(
                payload["payload"],
                ensure_ascii=not is_zh,
                indent=2,
                allow_nan=False,
            )
        )
        lines.append("```")
    lines.append("")
    lines.append(_t(lang, "prev_md_note"))
    out = "\n".join(lines) + "\n"
    if not is_zh:
        out = alerts_mod._md_ensure_cp1252(out)
    return out


def _run_status(
    *,
    hours: int,
    as_json: bool,
    as_markdown: bool,
    active_lang: str,
    out: Any,
) -> int:
    from . import alerts

    cfg = alerts.doctor_status()
    state = alerts.load_state()
    history = alerts._summarize_history_from_state(state, window_hours=hours)
    raw_recent = state.get("recent") if isinstance(state, dict) else []
    recent = []
    for entry in alerts._public_recent(raw_recent if isinstance(raw_recent, list) else []):
        cleaned = dict(entry)
        cleaned["label"] = alerts._scrub_markdown_text(entry.get("label", ""), max_len=64)
        cleaned["message"] = alerts._scrub_markdown_text(entry.get("message", ""), max_len=512)
        if entry.get("at") is not None:
            cleaned["at"] = alerts._scrub_markdown_text(entry.get("at", ""), max_len=64)
        recent.append(cleaned)

    payload: dict[str, Any] = {
        "schema": STATUS_SCHEMA,
        "ok": True,
        "config": cfg,
        "history": history,
        "recent": recent,
    }
    if as_json:
        _write_json_safe(out, payload)
    elif as_markdown:
        _write_text_safe(out, _render_status_markdown(payload, lang=active_lang, alerts_mod=alerts))
    else:
        _write_text_safe(out, _render_status_plain(payload, lang=active_lang, alerts_mod=alerts))
    return 0


def _run_simulate(
    *,
    threshold_dec: Decimal | None,
    sources: list[str],
    use_demo: bool,
    tz_override: str | None,
    no_cache: bool,
    as_json: bool,
    as_markdown: bool,
    active_lang: str,
    out: Any,
    err: Any,
) -> int:
    from . import alerts, config, sources as source_registry

    valid_sources = set(source_registry.NAMES) | {"auto"}
    for name in sources:
        if name not in valid_sources:
            sep = "、" if active_lang == "zh" else ", "
            err.write(
                _err_line(
                    active_lang,
                    "invalid_source",
                    value=_scrub_err_token(name),
                    choices=sep.join(sorted(valid_sources)),
                )
            )
            return 2

    prev_tz = config.TZ
    try:
        if tz_override is not None:
            try:
                config.set_timezone(tz_override)
            except ValueError:
                err.write(_err_line(active_lang, "invalid_timezone", value=_scrub_err_token(tz_override)))
                return 2
        active_tz = config.TZ
        active_tz_name = config.timezone_name()

        if use_demo:
            from . import demo

            today = datetime.now(active_tz).date()
            now = datetime.combine(today, time(12, 0), tzinfo=active_tz)
            requested = [s for s in sources if s != "auto"]
            demo_selected = requested or list(demo.ALL_DEMO_SOURCES)
            active_sources = list(dict.fromkeys(demo_selected))
            records = demo.build_demo(
                today=today,
                sources=active_sources,
                include_extended_sources=True,
            )["records"]
            if "ccr" in active_sources:
                records = _attach_demo_ccr_alert_sessions(records, today, active_tz)
        else:
            from . import readers

            selected_sources, _detected, _skipped, _auto_used = source_registry.resolve(
                sources or config.DEFAULT_SOURCES
            )
            active_sources = list(selected_sources)
            now = datetime.now(active_tz)
            if selected_sources:
                try:
                    records = readers.read_all(
                        sources=selected_sources,
                        use_cache=not no_cache,
                    )
                except readers.CollectionIncompleteError:
                    err.write(f"tokens alerts: {_t(active_lang, 'incomplete_collection')}\n")
                    return 1
            else:
                records = []

        effective_thr = alerts.absolute_threshold() if threshold_dec is None else threshold_dec
        sim_result = alerts.simulate_alerts(
            records,
            now,
            absolute=threshold_dec,
            ignore_enabled=True,
        )
    finally:
        if tz_override is not None:
            config.TZ = prev_tz

    thr_float = (
        alerts._safe_float(effective_thr, default=None)
        if effective_thr is not None
        else None
    )
    payload: dict[str, Any] = dict(sim_result)
    payload["schema"] = SIMULATE_SCHEMA
    payload["ok"] = True
    payload["demo"] = bool(use_demo)
    payload["sources"] = active_sources
    payload["threshold_usd"] = thr_float
    payload["timezone"] = active_tz_name
    payload["evaluated_at"] = now.isoformat(timespec="seconds")

    if as_json:
        _write_json_safe(out, payload)
    elif as_markdown:
        md = alerts.render_alerts_markdown(payload, lang=active_lang, max_rows=MAX_RECENT_DISPLAY)
        _write_text_safe(out, md)
    else:
        _write_text_safe(out, _render_simulate_plain(payload, lang=active_lang, alerts_mod=alerts))
    return 0


def _run_preview(
    *,
    webhook_url: str,
    target: str,
    severity: str,
    as_json: bool,
    as_markdown: bool,
    active_lang: str,
    out: Any,
) -> int:
    from . import alerts

    cost = Decimal("12.50") if severity == alerts.SEVERITY_CRITICAL else Decimal("4.20")
    sample_event = alerts.AlertEvent(
        ("claude", "sample-preview-session"),
        cost,
        Decimal("1.20"),
        "p99",
        severity=severity,
    )
    preview = alerts.preview_webhook_dispatch(
        sample_event,
        webhook_url,
        target=target,
        lang=active_lang,
    )
    payload: dict[str, Any] = dict(preview)
    payload["ok"] = bool(preview.get("ready"))
    payload["severity"] = severity

    if as_json:
        _write_json_safe(out, payload)
    elif as_markdown:
        _write_text_safe(out, _render_preview_markdown(payload, lang=active_lang, alerts_mod=alerts))
    else:
        _write_text_safe(out, _render_preview_plain(payload, lang=active_lang, alerts_mod=alerts))
    return 0 if payload["ok"] else 1


def build_parser() -> Any:
    """Build an argparse representation (used for completion drift checks)."""
    import argparse

    parser = argparse.ArgumentParser(prog="tokens alerts", add_help=False)
    sub = parser.add_subparsers(dest="action")
    for name in ACTIONS:
        sub.add_parser(name, add_help=False)
    return parser


def run_cli(argv: list[str], *, stream: Any = None, err_stream: Any = None) -> int:
    """Entry point for ``tokens alerts [status|simulate|preview]``."""
    out = sys.stdout if stream is None else stream
    err = sys.stderr if err_stream is None else err_stream
    args = _strip_alerts_command(list(argv))
    active_lang = _resolve_error_lang(_extract_lang_hint(args))

    positionals: list[str] = []
    saw_help = False
    explicit_lang: str | None = None
    as_json = False
    as_markdown = False
    hours_raw: str | None = None
    threshold_raw: str | None = None
    sources: list[str] = []
    use_demo = False
    tz_override: str | None = None
    no_cache = False
    webhook_url: str | None = None
    target_raw: str | None = None
    severity_raw: str | None = None

    i = 0
    n = len(args)
    while i < n:
        tok = args[i]
        if tok == "--":
            positionals.extend(args[i + 1:])
            break
        if tok in ("-h", "--help"):
            saw_help = True
            i += 1
            continue
        if tok == "--json":
            as_json = True
            i += 1
            continue
        if tok == "--markdown":
            as_markdown = True
            i += 1
            continue
        if tok == "--demo":
            use_demo = True
            i += 1
            continue
        if tok == "--no-cache":
            no_cache = True
            i += 1
            continue
        if tok == "--lang":
            if i + 1 >= n:
                err.write(_err_line(active_lang, "missing_value", flag="--lang"))
                return 2
            explicit_lang = args[i + 1]
            i += 2
            continue
        if tok.startswith("--lang="):
            explicit_lang = tok.split("=", 1)[1]
            i += 1
            continue
        if tok == "--hours":
            if i + 1 >= n:
                err.write(_err_line(active_lang, "missing_value", flag="--hours"))
                return 2
            hours_raw = args[i + 1]
            i += 2
            continue
        if tok.startswith("--hours="):
            hours_raw = tok.split("=", 1)[1]
            i += 1
            continue
        if tok == "--threshold":
            if i + 1 >= n:
                err.write(_err_line(active_lang, "missing_value", flag="--threshold"))
                return 2
            threshold_raw = args[i + 1]
            i += 2
            continue
        if tok.startswith("--threshold="):
            threshold_raw = tok.split("=", 1)[1]
            i += 1
            continue
        if tok == "--source":
            if i + 1 >= n:
                err.write(_err_line(active_lang, "missing_value", flag="--source"))
                return 2
            sources.append(args[i + 1])
            i += 2
            continue
        if tok.startswith("--source="):
            sources.append(tok.split("=", 1)[1])
            i += 1
            continue
        if tok == "--timezone":
            if i + 1 >= n:
                err.write(_err_line(active_lang, "missing_value", flag="--timezone"))
                return 2
            tz_override = args[i + 1]
            i += 2
            continue
        if tok.startswith("--timezone="):
            tz_override = tok.split("=", 1)[1]
            i += 1
            continue
        if tok == "--webhook":
            if i + 1 >= n:
                err.write(_err_line(active_lang, "missing_value", flag="--webhook"))
                return 2
            webhook_url = args[i + 1]
            i += 2
            continue
        if tok.startswith("--webhook="):
            webhook_url = tok.split("=", 1)[1]
            i += 1
            continue
        if tok == "--target":
            if i + 1 >= n:
                err.write(_err_line(active_lang, "missing_value", flag="--target"))
                return 2
            target_raw = args[i + 1]
            i += 2
            continue
        if tok.startswith("--target="):
            target_raw = tok.split("=", 1)[1]
            i += 1
            continue
        if tok == "--severity":
            if i + 1 >= n:
                err.write(_err_line(active_lang, "missing_value", flag="--severity"))
                return 2
            severity_raw = args[i + 1]
            i += 2
            continue
        if tok.startswith("--severity="):
            severity_raw = tok.split("=", 1)[1]
            i += 1
            continue
        if tok.startswith("-"):
            err.write(_err_line(active_lang, "unexpected_args", args=_scrub_err_token(tok)))
            return 2
        positionals.append(tok)
        i += 1

    if explicit_lang is not None:
        try:
            active_lang = lang_module.resolve_lang(explicit_lang)
        except ValueError:
            err.write(_err_line(active_lang, "invalid_lang", value=_scrub_err_token(explicit_lang)))
            return 2

    if saw_help:
        action_hint = positionals[0] if positionals and positionals[0] in ACTIONS else None
        if action_hint == "status":
            _write_text_safe(out, _t(active_lang, "help_status"))
        elif action_hint == "simulate":
            _write_text_safe(out, _t(active_lang, "help_simulate"))
        elif action_hint == "preview":
            _write_text_safe(out, _t(active_lang, "help_preview"))
        else:
            _write_text_safe(out, _t(active_lang, "help"))
        return 0

    if not positionals:
        action = "status"
    else:
        action = positionals[0]
        if action not in ACTIONS:
            err.write(_err_line(active_lang, "invalid_action", value=_scrub_err_token(action)))
            return 2
        if len(positionals) > 1:
            extra = " ".join(_scrub_err_token(item) for item in positionals[1:])
            err.write(_err_line(active_lang, "unexpected_args", args=extra))
            return 2

    if as_json and as_markdown:
        err.write(_err_line(active_lang, "conflict_json_markdown"))
        return 2

    if action == "status":
        for flag, present in (
            ("--threshold", threshold_raw is not None),
            ("--source", bool(sources)),
            ("--demo", use_demo),
            ("--timezone", tz_override is not None),
            ("--no-cache", no_cache),
            ("--webhook", webhook_url is not None),
            ("--target", target_raw is not None),
            ("--severity", severity_raw is not None),
        ):
            if present:
                err.write(_err_line(active_lang, "flag_not_allowed", flag=flag, action=action))
                return 2
        hours = DEFAULT_HOURS
        if hours_raw is not None:
            parsed_hours = _parse_hours(hours_raw)
            if parsed_hours is None:
                err.write(_err_line(active_lang, "invalid_hours", value=_scrub_err_token(hours_raw)))
                return 2
            hours = parsed_hours
        return _run_status(
            hours=hours,
            as_json=as_json,
            as_markdown=as_markdown,
            active_lang=active_lang,
            out=out,
        )

    if action == "simulate":
        for flag, present in (
            ("--hours", hours_raw is not None),
            ("--webhook", webhook_url is not None),
            ("--target", target_raw is not None),
            ("--severity", severity_raw is not None),
        ):
            if present:
                err.write(_err_line(active_lang, "flag_not_allowed", flag=flag, action=action))
                return 2
        threshold_dec: Decimal | None = None
        if threshold_raw is not None:
            threshold_dec = _parse_threshold(threshold_raw)
            if threshold_dec is None:
                err.write(_err_line(active_lang, "invalid_threshold", value=_scrub_err_token(threshold_raw)))
                return 2
        return _run_simulate(
            threshold_dec=threshold_dec,
            sources=sources,
            use_demo=use_demo,
            tz_override=tz_override,
            no_cache=no_cache,
            as_json=as_json,
            as_markdown=as_markdown,
            active_lang=active_lang,
            out=out,
            err=err,
        )

    # action == "preview"
    for flag, present in (
        ("--hours", hours_raw is not None),
        ("--threshold", threshold_raw is not None),
        ("--source", bool(sources)),
        ("--demo", use_demo),
        ("--timezone", tz_override is not None),
        ("--no-cache", no_cache),
    ):
        if present:
            err.write(_err_line(active_lang, "flag_not_allowed", flag=flag, action=action))
            return 2
    if webhook_url is None:
        err.write(_err_line(active_lang, "missing_webhook"))
        return 2
    target = DEFAULT_TARGET if target_raw is None else target_raw.strip().lower()
    if target not in TARGETS:
        bad_target = target_raw or ""
        if "://" in bad_target or "=" in bad_target:
            from . import alerts

            bad_target = alerts._scrub_webhook_text(bad_target, max_len=64)
        err.write(_err_line(active_lang, "invalid_target", value=_scrub_err_token(bad_target)))
        return 2
    severity = DEFAULT_SEVERITY if severity_raw is None else severity_raw.strip().lower()
    if severity not in SEVERITIES:
        err.write(_err_line(active_lang, "invalid_severity", value=_scrub_err_token(severity_raw or "")))
        return 2
    return _run_preview(
        webhook_url=webhook_url,
        target=target,
        severity=severity,
        as_json=as_json,
        as_markdown=as_markdown,
        active_lang=active_lang,
        out=out,
    )
