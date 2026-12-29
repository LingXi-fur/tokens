"""Local monthly & daily spend budget tracking (pure stdlib, 100% offline).

Stores only numeric limits, warning percentage, and a UTC timestamp in
``budget-v1.json`` inside ``config.CACHE_DIR`` (mode ``0600`` on POSIX,
atomic ``os.replace()``).  Never reads message bodies and never makes network
requests.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import io
import json
import math
import os
import re
import sys

from . import config, lang as lang_module

CACHE_NAME = "budget-v1.json"
BUDGET_SCHEMA = 1
DEFAULT_WARN_PERCENT = 80
MAX_BUDGET_USD = 1_000_000_000.0
PROGRESS_WIDTH = 20
DEFAULT_HISTORY_MONTHS = 6
MAX_HISTORY_MONTHS = 12
HISTORY_BAR_WIDTH = 8
DEFAULT_SUGGEST_BUFFER_PERCENT = 20
MAX_SUGGEST_BUFFER_PERCENT = 100

_MONTH_DAYS = (31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31)


def _days_in_month(year: int, month: int) -> int:
    """Return the number of days in ``(year, month)`` without importing ``calendar``."""
    if not 1 <= month <= 12:
        raise ValueError(f"bad month number {month}; must be 1-12")
    if month == 2 and (year % 4 == 0 and (year % 100 != 0 or year % 400 == 0)):
        return 29
    return _MONTH_DAYS[month - 1]

_VALUE_FLAGS_BEFORE_BUDGET = frozenset({
    "--since", "--until", "--days", "--weeks", "--months", "--source",
    "--output", "--timezone", "--lang", "--interval", "--port", "--format",
    "--limit", "--kind", "--theme",
})
_ACTIONS = ("status", "set", "clear", "check")
_CHECK_FAIL_ON = ("over", "warn")
_CHECK_FORMATS = ("term", "json", "github-summary", "markdown", "md")
_STATUS_FORMATS = ("term", "json", "markdown", "md", "csv")
_CSV_FORMULA_RE = re.compile(
    r"^[ \t\r\n\x00-\x1f\x7f\u00a0\u1680\u2000-\u200f\u2028-\u202f\u205f\u3000\ufeff]*[=+\-@]"
)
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
# Offsets 0..11 months back from the current month (0 = current month).
_DEMO_HISTORY_FACTORS = (
    Decimal("1.00"),   # 0m:  $84.50 (WARN vs $100)
    Decimal("0.88"),   # -1m: $74.36 (OK)
    Decimal("0.94"),   # -2m: $79.43 (OK)
    Decimal("0.72"),   # -3m: $60.84 (OK)
    Decimal("1.28"),   # -4m: $108.16 (OVER, breaks streak -> 4-month streak)
    Decimal("0.81"),   # -5m: $68.45 (OK)
    Decimal("0.76"),   # -6m: $64.22 (OK)
    Decimal("1.05"),   # -7m: $88.73 (WARN)
    Decimal("0.65"),   # -8m: $54.93 (OK)
    Decimal("1.22"),   # -9m: $103.09 (OVER)
    Decimal("0.84"),   # -10m: $70.98 (OK)
    Decimal("0.70"),   # -11m: $59.15 (OK)
)
_DEMO_HISTORY_UNPRICED = (
    _DEMO_MONTH_UNPRICED_TOKENS,
    90_000, 65_000, 40_000, 110_000, 50_000,
    35_000, 80_000, 20_000, 95_000, 45_000, 30_000,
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
        "runway_safe": "  Safe runway: {allowance}/day across {days} days left",
        "runway_safe_one": "  Safe runway: {allowance}/day across {days} day left",
        "runway_over": "  Over monthly budget by {overage}",
        "forecast_line": "  Forecast: {body}",
        "trend_accelerating": "accelerating",
        "trend_cooling": "cooling",
        "trend_steady": "steady",
        "forecast_trend_part": "7d trend: {label} ({pct} vs prior 7d)",
        "forecast_weighted_part": "Weighted forecast: {projected}",
        "sources_line": "  Sources:  {items}",
        "warn_badge": "⚠ At or above {warn_pct}% warning threshold",
        "unpriced_note": "  Note: {tokens:,} tokens this month have no official reference price and are excluded from USD totals.",
        "estimate_note": "  Estimated with official reference prices, not actual billing.",
        "config_path": "  Config:   {path}",
        "set_ok": "Saved budget to {path}",
        "set_monthly": "  Monthly limit: {value}",
        "set_daily": "  Daily limit:   {value}",
        "set_tool": "  Tool limit ({label}): {value}/mo",
        "set_warn": "  Warn at:       {value}%",
        "set_dry_run_header": "[DRY-RUN] Budget update preview (No changes written):",
        "set_dry_run_no_changes": "  No changes.",
        "set_dry_run_unset": "unset",
        "set_dry_run_removed": "removed",
        "set_dry_run_change": "  {label}: {old} -> {new}",
        "tools_heading": "  Tools:",
        "tool_line": "    {label:<12} {bar}  {spent} / {limit} ({pct}%){badge}",
        "cleared": "Removed budget config: {path}",
        "clear_missing": "No budget config to remove ({path}).",
        "err_need_limit": "specify at least one of --monthly, --daily, or --tool",
        "err_tool_format": "invalid --tool value {value!r}; expected SOURCE=USD",
        "err_tool_source": "unknown source {source!r}; choose from {choices}",
        "err_tool_amount": "invalid USD limit {amount!r} for {source}; expected a finite ASCII positive number (<= {max_usd})",
        "err_tool_conflict": "cannot both set and clear tool budget for: {tools}",
        "err_history_months": "invalid --history value {value!r}; expected an ASCII integer between 1 and {max_months}",
        "err_incomplete": "Local log collection is incomplete; budget spend could not be computed.",
        "err_format_conflict": "--json cannot be combined with --format {fmt}",
        "err_format_duplicate": "--format cannot be specified more than once",
        "err_format_invalid": "invalid --format value {value!r}; choose from {choices}",
        "err_suggest_history_conflict": "--suggest cannot be combined with --history",
        "err_forecast_duplicate": "--forecast cannot be specified more than once",
        "err_forecast_suggest_conflict": "--forecast cannot be combined with --suggest",
        "err_forecast_history_conflict": "--forecast cannot be combined with --history",
        "wf_method_weekday_weekend": "weekday/weekend model",
        "wf_method_linear_fallback": "linear fallback; need both weekday and weekend data",
        "wf_heading": "  Month-end forecast ({method}):",
        "wf_weekday_line": "    Weekday:  {avg}/day ({spent} across {elapsed}d, {rem}d left)",
        "wf_weekend_line": "    Weekend:  {avg}/day ({spent} across {elapsed}d, {rem}d left)",
        "wf_projected_line": "    Projected: {projected} (remaining {remaining} {sep} linear {linear})",
        "wf_budget_over": "    Budget:   {pct}% of {limit} (projected overspend +{delta})",
        "wf_budget_under": "    Budget:   {pct}% of {limit} (projected headroom {delta})",
        "wf_budget_exact": "    Budget:   {pct}% of {limit} (on target)",
        "wf_safe_weekday": "    Safe weekday: {allowance}/day across {days} weekdays left (after est. weekend spend)",
        "wf_safe_weekday_one": "    Safe weekday: {allowance}/day across {days} weekday left (after est. weekend spend)",
        "wf_priced_only": "    Note: Forecast covers priced usage only ({tokens:,} unpriced tokens excluded).",
        "wf_md_heading": "#### Month-end forecast ({method})",
        "wf_md_headers": "| Bucket | Elapsed | Remaining | Spent | Avg/day |",
        "wf_md_sep": "| --- | ---: | ---: | ---: | ---: |",
        "wf_md_row": "| {bucket} | {elapsed} | {rem} | {spent} | {avg} |",
        "wf_md_bucket_weekday": "Weekday",
        "wf_md_bucket_weekend": "Weekend",
        "wf_md_projected": "- Projected month-end: {projected} (remaining {remaining}; linear ref {linear})",
        "wf_md_budget_over": "- Budget impact: {pct}% of {limit} (projected overspend +{delta})",
        "wf_md_budget_under": "- Budget impact: {pct}% of {limit} (projected headroom {delta})",
        "wf_md_budget_exact": "- Budget impact: {pct}% of {limit} (on target)",
        "wf_md_safe_weekday": "- Safe remaining weekday allowance: {allowance}/day across {days} weekdays left (after est. weekend spend)",
        "wf_md_safe_weekday_one": "- Safe remaining weekday allowance: {allowance}/day across {days} weekday left (after est. weekend spend)",
        "wf_md_priced_only": "- Forecast covers priced usage only ({tokens:,} unpriced tokens excluded).",
        "err_buffer_percent": "invalid --buffer value {value!r}; expected an ASCII integer between 0 and {max_pct}",
        "err_buffer_requires_suggest": "--buffer can only be used together with --suggest",
        "err_buffer_duplicate": "--buffer cannot be specified more than once",
        "suggest_basis_current_month_pace": "current month pace",
        "suggest_basis_recent_14d": "recent 14d",
        "suggest_heading": "  Suggested budget (+{buffer_pct}% buffer, {basis}):",
        "suggest_heading_empty": "  Suggested budget (+{buffer_pct}% buffer):",
        "suggest_no_data": "    No priced spend observed yet; no budget limits recommended.",
        "suggest_daily_line": "    Daily:    {limit} (observed {observed}/day)",
        "suggest_monthly_line": "    Monthly:  {limit} (projected {observed}/mo)",
        "suggest_tools_line": "    Tools:    {items}",
        "suggest_tool_item": "{label} {limit}/mo",
        "suggest_apply_line": "    Apply:    {cmd}",
        "suggest_md_heading": "#### Suggested budget (+{buffer_pct}% buffer, {basis})",
        "suggest_md_heading_empty": "#### Suggested budget (+{buffer_pct}% buffer)",
        "suggest_md_no_data": "No priced spend observed yet; no budget limits recommended.",
        "suggest_md_headers": "| Scope | Observed | Suggested |",
        "suggest_md_sep": "| --- | ---: | ---: |",
        "suggest_md_daily_row": "| Daily | {observed}/day | {limit} |",
        "suggest_md_monthly_row": "| Monthly | {observed}/mo | {limit} |",
        "suggest_md_tool_row": "| Tool: {label} | — | {limit}/mo |",
        "suggest_md_apply": "- Apply: `{cmd}`",
        "history_heading": "  Monthly history (last {months} months):",
        "history_heading_one": "  Monthly history (last {months} month):",
        "history_streak": "Under-budget streak: {streak} months",
        "history_streak_one": "Under-budget streak: {streak} month",
        "history_variance_headroom": "Cumulative headroom: {amount}",
        "history_variance_over": "Cumulative overspend: {amount}",
        "history_avg": "Avg: {amount}/mo",
        "history_total": "Total: {amount}",
        "check_demo_tag": " [Demo]",
        "check_verdict_ok": "PASS",
        "check_verdict_warn": "WARN",
        "check_verdict_over": "OVER",
        "check_verdict_unconfigured": "UNCONFIGURED",
        "check_heading": "Spend budget check: {verdict}{demo_tag} ({month}, {days_elapsed}/{days_in_month} days, {days_left} left)",
        "check_unconfigured_heading": "Spend budget check: {verdict}{demo_tag}",
        "check_unconfigured_hint": "  Set one with tokens budget set --monthly 100 or pass --monthly / --daily / --tool SOURCE=USD.",
        "check_policy": "  Policy:   --fail-on {fail_on} (exit {exit_code})",
        "check_reasons": "  Reasons:  {reasons}",
        "reason_monthly_over": "Monthly spend reached or exceeded limit",
        "reason_daily_over": "Daily spend reached or exceeded limit",
        "reason_monthly_warn": "Monthly spend reached warning threshold",
        "reason_daily_warn": "Daily spend reached warning threshold",
        "reason_tool_over": "{label} monthly spend reached or exceeded limit",
        "reason_tool_warn": "{label} monthly spend reached warning threshold",
        "reason_forecast_over": "Projected month-end spend reached or exceeded monthly limit",
        "reason_forecast_warn": "Projected month-end spend reached warning threshold",
        "reason_unconfigured": "No budget limits configured",
        "check_wf_method_weekday_weekend": "weekday/weekend",
        "check_wf_method_linear_fallback": "linear fallback",
        "check_wf_budget_part": " ({pct}% of {limit})",
        "check_wf_split_part": "{sep} weekday {wd_avg}/day, weekend {we_avg}/day",
        "check_wf_split_wd_only": "{sep} weekday {wd_avg}/day",
        "check_wf_split_we_only": "{sep} weekend {we_avg}/day",
        "check_wf_line": "  Forecast gate ({method}): {projected}{budget_part}{split_part}",
        "gh_wf_line": "- Forecast gate ({method}): {projected}{budget_part}{split_part}",
        "check_md_wf_line": "- Forecast gate ({method}): {projected}{budget_part}{split_part}",
        "gh_title": "### tokens budget check — {verdict}{demo_tag}",
        "gh_headers": "| Scope | Spent | Limit | Utilization | Status |",
        "gh_sep": "| --- | ---: | ---: | ---: | --- |",
        "gh_monthly_row": "| Monthly ({month}) | {spent} | {limit} | {pct} | {status} |",
        "gh_daily_row": "| Daily ({day}) | {spent} | {limit} | {pct} | {status} |",
        "gh_tool_row": "| Tool: {label} ({month}) | {spent} | {limit} | {pct} | {status} |",
        "gh_pace": "- Pace: {burn}/day · Projected month-end: {projected} ({days_elapsed}/{days_in_month} days elapsed, {days_left} left)",
        "gh_cap_hit_reached": " · Monthly cap reached",
        "gh_cap_hit_date": " · Est. cap hit: {day} ({days}d)",
        "gh_runway_safe": "- Safe runway: {allowance}/day across {days} days left",
        "gh_runway_safe_one": "- Safe runway: {allowance}/day across {days} day left",
        "gh_runway_over": "- Over monthly budget by {overage}",
        "gh_forecast_line": "- {body}",
        "gh_sources": "- Top sources: {items}",
        "gh_policy": "- Fail policy: `--fail-on {fail_on}` (exit {exit_code})",
        "gh_triggers": "- Triggers: {codes}",
        "gh_warn_pct": "- Warning threshold: {warn_pct}%",
        "gh_unpriced": "- Note: {tokens:,} tokens this month have no official reference price and are excluded from USD totals.",
        "gh_estimate": "- Estimated with official reference prices, not actual billing.",
        "gh_unconfigured": "No budget limits are configured. Run `tokens budget set --monthly 100` or pass `--monthly` / `--daily` / `--tool SOURCE=USD`.",
        "check_md_demo_tag": " [Demo]",
        "check_md_title": "### tokens budget check - {verdict}{demo_tag}",
        "check_md_unconfigured": "No budget limits are configured. Run `tokens budget set --monthly 100` or pass `--monthly` / `--daily` / `--tool SOURCE=USD`.",
        "check_md_headers": "| Scope | Spent | Limit | Pct | Status |",
        "check_md_sep": "| --- | ---: | ---: | ---: | --- |",
        "check_md_monthly_row": "| Monthly ({month}) | {spent} | {limit} | {pct} | {status} |",
        "check_md_daily_row": "| Daily ({day}) | {spent} | {limit} | {pct} | {status} |",
        "check_md_tool_row": "| Tool: {label} ({month}) | {spent} | {limit} | {pct} | {status} |",
        "check_md_pace": "- Pace: {burn}/day; Projected month-end: {projected} ({days_elapsed}/{days_in_month} days elapsed, {days_left} left)",
        "check_md_cap_hit_reached": "; Monthly cap reached",
        "check_md_cap_hit_date": "; Est. cap hit: {day} ({days}d)",
        "check_md_sources": "- Top sources: {items}",
        "check_md_policy": "- Fail policy: `--fail-on {fail_on}` (exit {exit_code})",
        "check_md_triggers": "- Triggers: {codes}",
        "check_md_warn_pct": "- Warning threshold: {warn_pct}%",
        "check_md_unpriced": "- Note: {tokens:,} tokens this month have no official reference price and are excluded from USD totals.",
        "check_md_estimate": "- Estimated with official reference prices, not actual billing.",
        "status_md_title": "### tokens budget status ({month}, {days_elapsed}/{days_in_month} days, {days_left} left)",
        "status_md_unconfigured_title": "### tokens budget status — UNCONFIGURED",
        "status_md_unconfigured": "No budget limits are configured. Run `tokens budget set --monthly 100`.",
        "status_md_history_heading": "#### Monthly history (last {months} months)",
        "status_md_history_heading_one": "#### Monthly history (last {months} month)",
        "status_md_history_headers": "| Month | Spent | Limit | Utilization | MoM | Unpriced Tokens | Status |",
        "status_md_history_sep": "| --- | ---: | ---: | ---: | ---: | ---: | --- |",
        "status_md_warn": "- Status: At or above {warn_pct}% warning threshold",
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
        "runway_safe": "  安全日均额度：{allowance}/天（本月剩余 {days} 天）",
        "runway_safe_one": "  安全日均额度：{allowance}/天（本月剩余 {days} 天）",
        "runway_over": "  已超出月度预算 {overage}",
        "forecast_line": "  预测：{body}",
        "trend_accelerating": "加速",
        "trend_cooling": "降温",
        "trend_steady": "平稳",
        "forecast_trend_part": "近7日趋势：{label}（{pct}）",
        "forecast_weighted_part": "工作日加权预测：{projected}",
        "sources_line": "  来源构成：{items}",
        "warn_badge": "⚠ 已达到或超过 {warn_pct}% 提醒阈值",
        "unpriced_note": "  说明：本月另有 {tokens:,} token 缺少官方参考价，未计入美元金额。",
        "estimate_note": "  金额按官方参考价估算，不是实际扣费。",
        "config_path": "  配置：{path}",
        "set_ok": "已保存预算配置：{path}",
        "set_monthly": "  月度上限：{value}",
        "set_daily": "  每日上限：{value}",
        "set_tool": "  工具上限（{label}）：{value}/月",
        "set_warn": "  提醒阈值：{value}%",
        "set_dry_run_header": "[演练] 预算更新预览（未写入磁盘）：",
        "set_dry_run_no_changes": "  无变更。",
        "set_dry_run_unset": "未设置",
        "set_dry_run_removed": "已移除",
        "set_dry_run_change": "  {label}: {old} -> {new}",
        "tools_heading": "  工具上限：",
        "tool_line": "    {label:<12} {bar}  {spent} / {limit}（{pct}%）{badge}",
        "cleared": "已删除预算配置：{path}",
        "clear_missing": "没有需要删除的预算配置（{path}）。",
        "err_need_limit": "请至少指定 --monthly、--daily 或 --tool 其中一项",
        "err_tool_format": "无效的 --tool 参数 {value!r}；应为 SOURCE=USD",
        "err_tool_source": "未知来源 {source!r}；可选：{choices}",
        "err_tool_amount": "{source} 的美元上限 {amount!r} 无效；请输入有限的 ASCII 正数（<= {max_usd}）",
        "err_tool_conflict": "不能同时设置并清除同一工具的预算：{tools}",
        "err_history_months": "无效的 --history 参数 {value!r}；请输入 1 到 {max_months} 之间的 ASCII 整数",
        "err_incomplete": "本地日志读取不完整，无法计算当前预算花费。",
        "err_format_conflict": "--json 不能与 --format {fmt} 同时使用",
        "err_format_duplicate": "--format 不能重复指定",
        "err_format_invalid": "无效的 --format 参数 {value!r}；可选：{choices}",
        "err_suggest_history_conflict": "--suggest 不能与 --history 同时使用",
        "err_forecast_duplicate": "--forecast 不能重复指定",
        "err_forecast_suggest_conflict": "--forecast 不能与 --suggest 同时使用",
        "err_forecast_history_conflict": "--forecast 不能与 --history 同时使用",
        "wf_method_weekday_weekend": "工作日/周末差异化模型",
        "wf_method_linear_fallback": "线性回退；需同时包含工作日与周末数据",
        "wf_heading": "  月末花费预测（{method}）：",
        "wf_weekday_line": "    工作日：  {avg}/天（已过 {elapsed} 天合计 {spent}，剩余 {rem} 天）",
        "wf_weekend_line": "    周末：    {avg}/天（已过 {elapsed} 天合计 {spent}，剩余 {rem} 天）",
        "wf_projected_line": "    预计月末：{projected}（预计剩余 {remaining} {sep} 线性参考 {linear}）",
        "wf_budget_over": "    预算对比：占 {limit} 的 {pct}%（预计超支 +{delta}）",
        "wf_budget_under": "    预算对比：占 {limit} 的 {pct}%（预计结余 {delta}）",
        "wf_budget_exact": "    预算对比：占 {limit} 的 {pct}%（预计持平）",
        "wf_safe_weekday": "    安全工作日日均：{allowance}/天（扣减预计周末开销，剩余 {days} 个工作日）",
        "wf_safe_weekday_one": "    安全工作日日均：{allowance}/天（扣减预计周末开销，剩余 {days} 个工作日）",
        "wf_priced_only": "    说明：预测仅覆盖已计价用量（已排除 {tokens:,} 个未定价 token）。",
        "wf_md_heading": "#### 月末花费预测（{method}）",
        "wf_md_headers": "| 分桶 | 已过天数 | 剩余天数 | 已花费 | 日均 |",
        "wf_md_sep": "| --- | ---: | ---: | ---: | ---: |",
        "wf_md_row": "| {bucket} | {elapsed} | {rem} | {spent} | {avg} |",
        "wf_md_bucket_weekday": "工作日",
        "wf_md_bucket_weekend": "周末",
        "wf_md_projected": "- 预计月末：{projected}（预计剩余 {remaining}；线性参考 {linear}）",
        "wf_md_budget_over": "- 预算对比：占 {limit} 的 {pct}%（预计超支 +{delta}）",
        "wf_md_budget_under": "- 预算对比：占 {limit} 的 {pct}%（预计结余 {delta}）",
        "wf_md_budget_exact": "- 预算对比：占 {limit} 的 {pct}%（预计持平）",
        "wf_md_safe_weekday": "- 安全工作日日均：{allowance}/天（扣减预计周末开销，剩余 {days} 个工作日）",
        "wf_md_safe_weekday_one": "- 安全工作日日均：{allowance}/天（扣减预计周末开销，剩余 {days} 个工作日）",
        "wf_md_priced_only": "- 预测仅覆盖已计价用量（已排除 {tokens:,} 个未定价 token）。",
        "err_buffer_percent": "无效的 --buffer 参数 {value!r}；请输入 0 到 {max_pct} 之间的 ASCII 整数",
        "err_buffer_requires_suggest": "--buffer 只能与 --suggest 同时使用",
        "err_buffer_duplicate": "--buffer 不能重复指定",
        "suggest_basis_current_month_pace": "本月节奏",
        "suggest_basis_recent_14d": "近 14 日花费",
        "suggest_heading": "  智能推荐预算（含 {buffer_pct}% 安全余量，基于{basis}）：",
        "suggest_heading_empty": "  智能推荐预算（含 {buffer_pct}% 安全余量）：",
        "suggest_no_data": "    暂无已计价消费记录，暂不生成预算推荐。",
        "suggest_daily_line": "    每日：{limit}（当前日均 {observed}/天）",
        "suggest_monthly_line": "    月度：{limit}（预计月末 {observed}/月）",
        "suggest_tools_line": "    工具：{items}",
        "suggest_tool_item": "{label} {limit}/月",
        "suggest_apply_line": "    应用：{cmd}",
        "suggest_md_heading": "#### 智能推荐预算（含 {buffer_pct}% 安全余量，基于{basis}）",
        "suggest_md_heading_empty": "#### 智能推荐预算（含 {buffer_pct}% 安全余量）",
        "suggest_md_no_data": "暂无已计价消费记录，暂不生成预算推荐。",
        "suggest_md_headers": "| 范围 | 当前参考 | 推荐上限 |",
        "suggest_md_sep": "| --- | ---: | ---: |",
        "suggest_md_daily_row": "| 每日 | {observed}/天 | {limit} |",
        "suggest_md_monthly_row": "| 月度 | {observed}/月 | {limit} |",
        "suggest_md_tool_row": "| 工具：{label} | — | {limit}/月 |",
        "suggest_md_apply": "- 应用：`{cmd}`",
        "history_heading": "  近 {months} 个月预算历史：",
        "history_heading_one": "  近 {months} 个月预算历史：",
        "history_streak": "连续达标：{streak} 个月",
        "history_streak_one": "连续达标：{streak} 个月",
        "history_variance_headroom": "累计结余：{amount}",
        "history_variance_over": "累计超支：{amount}",
        "history_avg": "月均：{amount}/月",
        "history_total": "合计：{amount}",
        "check_demo_tag": " [示例]",
        "check_verdict_ok": "PASS",
        "check_verdict_warn": "WARN",
        "check_verdict_over": "OVER",
        "check_verdict_unconfigured": "UNCONFIGURED",
        "check_heading": "花费预算门禁：{verdict}{demo_tag}（{month}，已过 {days_elapsed}/{days_in_month} 天，剩余 {days_left} 天）",
        "check_unconfigured_heading": "花费预算门禁：{verdict}{demo_tag}",
        "check_unconfigured_hint": "  可用 tokens budget set --monthly 100 设置，或传入 --monthly / --daily / --tool SOURCE=USD 临时上限。",
        "check_policy": "  策略：--fail-on {fail_on}（退出码 {exit_code}）",
        "check_reasons": "  原因：{reasons}",
        "reason_monthly_over": "本月花费已达到或超过月度上限",
        "reason_daily_over": "今日花费已达到或超过每日上限",
        "reason_monthly_warn": "本月花费已达到提醒阈值",
        "reason_daily_warn": "今日花费已达到提醒阈值",
        "reason_tool_over": "{label} 本月花费已达到或超过工具上限",
        "reason_tool_warn": "{label} 本月花费已达到工具提醒阈值",
        "reason_forecast_over": "预计月末花费将达到或超过月度上限",
        "reason_forecast_warn": "预计月末花费将达到提醒阈值",
        "reason_unconfigured": "尚未配置预算上限",
        "check_wf_method_weekday_weekend": "工作日/周末",
        "check_wf_method_linear_fallback": "线性回退",
        "check_wf_budget_part": "（占 {limit} 的 {pct}%）",
        "check_wf_split_part": "{sep} 工作日 {wd_avg}/天，周末 {we_avg}/天",
        "check_wf_split_wd_only": "{sep} 工作日 {wd_avg}/天",
        "check_wf_split_we_only": "{sep} 周末 {we_avg}/天",
        "check_wf_line": "  预测门禁（{method}）：{projected}{budget_part}{split_part}",
        "gh_wf_line": "- 预测门禁（{method}）：{projected}{budget_part}{split_part}",
        "check_md_wf_line": "- 预测门禁（{method}）：{projected}{budget_part}{split_part}",
        "gh_title": "### tokens budget check — {verdict}{demo_tag}",
        "gh_headers": "| 范围 | 花费 | 上限 | 占比 | 状态 |",
        "gh_sep": "| --- | ---: | ---: | ---: | --- |",
        "gh_monthly_row": "| 本月（{month}） | {spent} | {limit} | {pct} | {status} |",
        "gh_daily_row": "| 今日（{day}） | {spent} | {limit} | {pct} | {status} |",
        "gh_tool_row": "| 工具：{label}（{month}） | {spent} | {limit} | {pct} | {status} |",
        "gh_pace": "- 日均：{burn}/天 · 预计月末：{projected}（已过 {days_elapsed}/{days_in_month} 天，剩余 {days_left} 天）",
        "gh_cap_hit_reached": " · 已达本月上限",
        "gh_cap_hit_date": " · 预计触顶：{day}（{days} 天后）",
        "gh_runway_safe": "- 安全日均额度：{allowance}/天（本月剩余 {days} 天）",
        "gh_runway_safe_one": "- 安全日均额度：{allowance}/天（本月剩余 {days} 天）",
        "gh_runway_over": "- 已超出月度预算 {overage}",
        "gh_forecast_line": "- {body}",
        "gh_sources": "- 主要来源：{items}",
        "gh_policy": "- 失败策略：`--fail-on {fail_on}`（退出码 {exit_code}）",
        "gh_triggers": "- 触发项：{codes}",
        "gh_warn_pct": "- 提醒阈值：{warn_pct}%",
        "gh_unpriced": "- 说明：本月另有 {tokens:,} token 缺少官方参考价，未计入美元金额。",
        "gh_estimate": "- 金额按官方参考价估算，不是实际扣费。",
        "gh_unconfigured": "尚未配置预算上限。请运行 `tokens budget set --monthly 100` 或传入 `--monthly` / `--daily` / `--tool SOURCE=USD`。",
        "check_md_demo_tag": " [示例]",
        "check_md_title": "### 花费预算门禁 - {verdict}{demo_tag}",
        "check_md_unconfigured": "尚未配置预算上限。请运行 `tokens budget set --monthly 100` 或传入 `--monthly` / `--daily` / `--tool SOURCE=USD`。",
        "check_md_headers": "| 范围 | 花费 | 上限 | 占比 | 状态 |",
        "check_md_sep": "| --- | ---: | ---: | ---: | --- |",
        "check_md_monthly_row": "| 本月（{month}） | {spent} | {limit} | {pct} | {status} |",
        "check_md_daily_row": "| 今日（{day}） | {spent} | {limit} | {pct} | {status} |",
        "check_md_tool_row": "| 工具：{label}（{month}） | {spent} | {limit} | {pct} | {status} |",
        "check_md_pace": "- 日均：{burn}/天；预计月末：{projected}（已过 {days_elapsed}/{days_in_month} 天，剩余 {days_left} 天）",
        "check_md_cap_hit_reached": "；已达本月上限",
        "check_md_cap_hit_date": "；预计触顶：{day}（{days} 天后）",
        "check_md_sources": "- 主要来源：{items}",
        "check_md_policy": "- 失败策略：`--fail-on {fail_on}`（退出码 {exit_code}）",
        "check_md_triggers": "- 触发项：{codes}",
        "check_md_warn_pct": "- 提醒阈值：{warn_pct}%",
        "check_md_unpriced": "- 说明：本月另有 {tokens:,} token 缺少官方参考价，未计入美元金额。",
        "check_md_estimate": "- 金额按官方参考价估算，不是实际扣费。",
        "status_md_title": "### 花费预算（{month}，已过 {days_elapsed}/{days_in_month} 天，剩余 {days_left} 天）",
        "status_md_unconfigured_title": "### 花费预算 — 未配置",
        "status_md_unconfigured": "尚未配置预算上限。请运行 `tokens budget set --monthly 100`。",
        "status_md_history_heading": "#### 近 {months} 个月预算历史",
        "status_md_history_heading_one": "#### 近 {months} 个月预算历史",
        "status_md_history_headers": "| 月份 | 花费 | 上限 | 占比 | 环比 | 未定价 token | 状态 |",
        "status_md_history_sep": "| --- | ---: | ---: | ---: | ---: | ---: | --- |",
        "status_md_warn": "- 状态：已达到或超过 {warn_pct}% 提醒阈值",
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
        "set_help": "set or update monthly/daily/per-tool USD budget limits and warning threshold",
        "clear_help": "remove the saved budget configuration",
        "check_help": "evaluate spend limits (global and per-tool) as a read-only CI/cron/pre-push gate",
        "source": "log source; repeat to combine sources (default: auto)",
        "timezone": "IANA timezone, for example Europe/Berlin",
        "monthly": "monthly budget limit in USD (finite positive number)",
        "daily": "daily budget limit in USD (finite positive number)",
        "tool_limit": "per-tool monthly limit as SOURCE=USD; repeat for multiple tools",
        "clear_tool": "remove a saved per-tool monthly limit by source name; repeatable",
        "warn_pct": "warning threshold percentage (integer 1..100, default: 80)",
        "dry_run": "preview planned budget changes without writing to disk",
        "warn_override": "ephemeral warning threshold percentage (integer 1..100)",
        "monthly_override": "ephemeral monthly limit in USD for this check only (not saved)",
        "daily_override": "ephemeral daily limit in USD for this check only (not saved)",
        "tool_limit_override": "ephemeral per-tool monthly limit as SOURCE=USD (not saved); repeatable",
        "fail_on": "exit nonzero on over (exit 11) or warn (exit 10; default: over)",
        "format": "output format: term, json, github-summary, or markdown (alias: md) (default: term)",
        "status_format": "output format: term, json, markdown (alias: md), or csv (default: term)",
        "allow_unconfigured": "exit 0 with unconfigured status instead of exit 2 when no limits are set",
        "history": "show multi-month budget history ledger and streak summary (ASCII integer 1..12, default: 6)",
        "suggest": "recommend daily, monthly, and per-tool budgets from recent spend (read-only)",
        "forecast": "project month-end spend with weekday/weekend split (read-only)",
        "forecast_check": "evaluate weekday/weekend month-end forecast as part of the spend gate (read-only)",
        "buffer": "safety margin percentage for --suggest (ASCII integer 0..100, default: 20)",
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
            "  tokens budget status --forecast --demo\n"
            "  tokens budget status --suggest --buffer 20\n"
            "  tokens budget status --history\n"
            "  tokens budget status --demo --history 12 --format markdown\n"
            "  tokens budget status --demo --history 6 --format csv\n"
            "  tokens budget status --source claude --json"
        ),
        "ex_set": (
            "Examples:\n"
            "  tokens budget set --monthly 100\n"
            "  tokens budget set --tool claude=60 --tool codex=40\n"
            "  tokens budget set --clear-tool codex\n"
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
            "  tokens budget check --tool claude=60 --fail-on warn\n"
            "  tokens budget check --demo --format markdown\n"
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
        "set_help": "设置或更新月度/每日/按工具美元预算上限与提醒阈值",
        "clear_help": "删除已保存的预算配置",
        "check_help": "作为只读 CI/cron/git hook 门禁检查全局与按工具预算是否超限或触发告警",
        "source": "日志来源；可重复指定以合并多个来源（默认：auto）",
        "timezone": "IANA 时区，例如 Europe/Berlin",
        "monthly": "月度预算上限（美元，有限正数）",
        "daily": "每日预算上限（美元，有限正数）",
        "tool_limit": "按工具月度上限（格式 SOURCE=USD，可重复指定）",
        "clear_tool": "移除已保存的单个工具月度上限（可重复指定）",
        "warn_pct": "提醒阈值百分比（1..100 整数，默认 80）",
        "dry_run": "仅预览拟议的预算变更，不写入磁盘",
        "warn_override": "仅本次检查生效的临时提醒阈值百分比（1..100 整数）",
        "monthly_override": "仅本次检查生效的临时月度上限（美元，不写入磁盘）",
        "daily_override": "仅本次检查生效的临时每日上限（美元，不写入磁盘）",
        "tool_limit_override": "仅本次检查生效的临时工具月度上限（SOURCE=USD，不写入磁盘，可重复指定）",
        "fail_on": "失败策略：over（超限退出 11）或 warn（告警退出 10，默认：over）",
        "format": "输出格式：term、json、github-summary 或 markdown（别名 md）（默认：term）",
        "status_format": "输出格式：term、json、markdown（别名 md）或 csv（默认：term）",
        "allow_unconfigured": "未配置预算时返回退出码 0（unconfigured），而非退出码 2",
        "history": "显示多月预算达标历史账本与守约连胜统计（1..12 ASCII 整数，默认 6）",
        "suggest": "基于近期花费只读推荐每日、月度及按工具预算上限",
        "forecast": "按工作日/周末差异化预测月末花费（只读）",
        "forecast_check": "将工作日/周末月末花费预测纳入预算门禁判定（只读）",
        "buffer": "配合 --suggest 使用的安全余量百分比（0..100 ASCII 整数，默认：20）",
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
            "  tokens budget status --forecast --demo\n"
            "  tokens budget status --suggest --buffer 20\n"
            "  tokens budget status --history\n"
            "  tokens budget status --demo --history 12 --format markdown\n"
            "  tokens budget status --demo --history 6 --format csv\n"
            "  tokens budget status --source claude --json"
        ),
        "ex_set": (
            "示例：\n"
            "  tokens budget set --monthly 100\n"
            "  tokens budget set --tool claude=60 --tool codex=40\n"
            "  tokens budget set --clear-tool codex\n"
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
            "  tokens budget check --tool claude=60 --fail-on warn\n"
            "  tokens budget check --demo --format markdown\n"
            "  tokens budget check --demo --format github-summary\n"
            "  tokens budget check --allow-unconfigured --json"
        ),
    },
}

_ISO_DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}\Z")
_ASCII_UINT_RE = re.compile(r"^[0-9]+\Z", re.ASCII)
_ASCII_POSITIVE_USD_RE = re.compile(
    r"^(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?\Z",
    re.ASCII,
)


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


def _valid_tool_monthly_usd(value):
    if value is None:
        return {}
    if not isinstance(value, dict):
        return False
    if not value:
        return {}
    from . import sources as source_registry

    cleaned = {}
    for raw_name, raw_limit in value.items():
        if not isinstance(raw_name, str) or raw_name not in source_registry.NAMES:
            return False
        limit = _valid_positive_usd(raw_limit)
        if limit is None or limit is False:
            return False
        cleaned[raw_name] = limit
    return {name: cleaned[name] for name in sorted(cleaned)}


def _sanitize_budget_config(data):
    if not isinstance(data, dict) or data.get("schema") != BUDGET_SCHEMA:
        return None
    monthly = _valid_positive_usd(data.get("monthly_usd"))
    daily = _valid_positive_usd(data.get("daily_usd"))
    tool_monthly = _valid_tool_monthly_usd(data.get("tool_monthly_usd"))
    if monthly is False or daily is False or tool_monthly is False:
        return None
    if monthly is None and daily is None and not tool_monthly:
        return None
    raw_warn = data.get("warn_percent", DEFAULT_WARN_PERCENT)
    warn_percent = _valid_warn_percent(raw_warn)
    if warn_percent is None:
        return None
    updated_at = _clean_text(data.get("updated_at") or "", 40)
    if not updated_at:
        return None
    clean = {
        "schema": BUDGET_SCHEMA,
        "monthly_usd": monthly,
        "daily_usd": daily,
        "warn_percent": warn_percent,
        "updated_at": updated_at,
    }
    if tool_monthly:
        clean["tool_monthly_usd"] = tool_monthly
    return clean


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
    import tempfile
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


def _budget_snapshot(cfg):
    base = cfg if isinstance(cfg, dict) else {}
    raw_tools = base.get("tool_monthly_usd") or {}
    tools = {name: raw_tools[name] for name in sorted(raw_tools)}
    return {
        "monthly_usd": base.get("monthly_usd"),
        "daily_usd": base.get("daily_usd"),
        "warn_percent": base.get("warn_percent", DEFAULT_WARN_PERCENT),
        "tool_monthly_usd": tools,
    }


def _normalize_current_cfg(current_cfg):
    if not isinstance(current_cfg, dict) or not current_cfg:
        return None
    if "updated_at" in current_cfg:
        return _sanitize_budget_config(current_cfg)
    candidate = dict(current_cfg)
    candidate.setdefault("schema", BUDGET_SCHEMA)
    candidate["updated_at"] = "1970-01-01T00:00:00Z"
    return _sanitize_budget_config(candidate)


def _merge_budget_config(existing, *, monthly_usd=None, daily_usd=None,
                         warn_percent=None, tool_monthly_usd=None,
                         clear_tools=None):
    base = existing if isinstance(existing, dict) else {}
    next_monthly = base.get("monthly_usd") if monthly_usd is None else monthly_usd
    next_daily = base.get("daily_usd") if daily_usd is None else daily_usd
    next_warn = (
        base.get("warn_percent", DEFAULT_WARN_PERCENT)
        if warn_percent is None
        else warn_percent
    )
    next_tools = dict(base.get("tool_monthly_usd") or {})
    if clear_tools:
        for src in clear_tools:
            next_tools.pop(src, None)
    if tool_monthly_usd:
        validated_updates = _valid_tool_monthly_usd(tool_monthly_usd)
        if validated_updates is False:
            raise ValueError("invalid_tool_monthly_usd")
        next_tools.update(validated_updates)
    if clear_tools and tool_monthly_usd:
        overlap = set(clear_tools) & set(tool_monthly_usd)
        if overlap:
            raise ValueError("tool_conflict")
    next_tools = {name: next_tools[name] for name in sorted(next_tools)}
    if next_monthly is None and next_daily is None and not next_tools:
        raise ValueError("need_limit")
    candidate = {
        "schema": BUDGET_SCHEMA,
        "monthly_usd": next_monthly,
        "daily_usd": next_daily,
        "warn_percent": next_warn,
        "updated_at": "1970-01-01T00:00:00Z",
    }
    if next_tools:
        candidate["tool_monthly_usd"] = next_tools
    clean = _sanitize_budget_config(candidate)
    if clean is None:
        raise ValueError("invalid_budget_config")
    return clean


def plan_budget_update(*, monthly_usd=None, daily_usd=None, warn_percent=None,
                       tool_monthly_usd=None, clear_tools=None,
                       cache_dir=None, current_cfg=None):
    """Return a read-only preview and field-level diff for a budget update.

    Never calls ``save_budget()``, never creates directories or files, and
    never mutates ``current_cfg``.
    """
    if current_cfg is None:
        existing = load_budget(cache_dir=cache_dir)
    else:
        existing = _normalize_current_cfg(current_cfg)
    before = _budget_snapshot(existing)
    merged = _merge_budget_config(
        existing,
        monthly_usd=monthly_usd,
        daily_usd=daily_usd,
        warn_percent=warn_percent,
        tool_monthly_usd=tool_monthly_usd,
        clear_tools=clear_tools,
    )
    after = _budget_snapshot(merged)
    changes = []
    for field in ("monthly_usd", "daily_usd", "warn_percent"):
        if before[field] != after[field]:
            changes.append({
                "field": field,
                "before": before[field],
                "after": after[field],
            })
    for src in sorted(set(before["tool_monthly_usd"]) | set(after["tool_monthly_usd"])):
        old_val = before["tool_monthly_usd"].get(src)
        new_val = after["tool_monthly_usd"].get(src)
        if old_val != new_val:
            changes.append({
                "field": f"tool_monthly_usd.{src}",
                "before": old_val,
                "after": new_val,
            })
    return {
        "before": before,
        "after": after,
        "changed": bool(changes),
        "changes": changes,
    }


def format_set_dry_run(plan, lang="en"):
    """Format a ``plan_budget_update()`` result for terminal display.

    Uses pure ASCII separators (``->``) in English output so it is safe on
    Windows ``cp1252`` streams, and never prints host filesystem paths.
    """
    lines = [_text(lang, "set_dry_run_header")]
    changes = plan.get("changes") or []
    if not changes:
        lines.append(_text(lang, "set_dry_run_no_changes"))
        return "\n".join(lines)
    unset_label = _text(lang, "set_dry_run_unset")
    removed_label = _text(lang, "set_dry_run_removed")
    for item in changes:
        field = item["field"]
        old_val = item["before"]
        new_val = item["after"]
        if field == "warn_percent":
            label = "warn_percent"
            old_txt = unset_label if old_val is None else f"{old_val}%"
            new_txt = removed_label if new_val is None else f"{new_val}%"
        elif field.startswith("tool_monthly_usd."):
            label = f"tool {field.split('.', 1)[1]}"
            old_txt = unset_label if old_val is None else _format_usd(old_val, fallback="-" if lang == "en" else "—")
            new_txt = removed_label if new_val is None else _format_usd(new_val, fallback="-" if lang == "en" else "—")
        else:
            label = field
            old_txt = unset_label if old_val is None else _format_usd(old_val, fallback="-" if lang == "en" else "—")
            new_txt = removed_label if new_val is None else _format_usd(new_val, fallback="-" if lang == "en" else "—")
        lines.append(_text(lang, "set_dry_run_change", label=label, old=old_txt, new=new_txt))
    return "\n".join(lines)


def update_budget(*, monthly_usd=None, daily_usd=None, warn_percent=None,
                  tool_monthly_usd=None, clear_tools=None,
                  cache_dir=None, now=None):
    """Update saved budget config, preserving unspecified fields."""
    existing = load_budget(cache_dir=cache_dir) or {}
    cfg = _merge_budget_config(
        existing,
        monthly_usd=monthly_usd,
        daily_usd=daily_usd,
        warn_percent=warn_percent,
        tool_monthly_usd=tool_monthly_usd,
        clear_tools=clear_tools,
    )
    cfg["updated_at"] = _utc_now(now)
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


def _format_usd(amount, *, trim_whole=False, fallback="—"):
    if amount is None or not math.isfinite(amount):
        return fallback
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


def _md_cell(value):
    if value is None:
        return ""
    cleaned = re.sub(r"[\x00-\x1f\x7f\r\n\u0085\u2028\u2029]+", " ", str(value)).strip()
    return cleaned.replace("\\", "\\\\").replace("|", "\\|").replace("`", "\\`")


def _csv_text_cell(value):
    if value is None:
        return ""
    text = str(value).replace("\x00", "")
    if text and (text[0] in ("\t", "\r") or _CSV_FORMULA_RE.match(text)):
        return "'" + text
    return text


def _csv_num_cell(value):
    if value is None or isinstance(value, bool):
        return ""
    if isinstance(value, int):
        return str(value)
    if isinstance(value, Decimal):
        if not value.is_finite():
            return ""
        num = float(value)
        if not math.isfinite(num):
            return ""
    elif isinstance(value, float):
        if not math.isfinite(value):
            return ""
        num = value
    else:
        return ""
    if num == 0.0:
        return "0.0"
    text = repr(num)
    if "e" in text or "E" in text:
        text = f"{num:.6f}".rstrip("0")
        if text.endswith("."):
            text += "0"
        if text in ("-0.0", "-0"):
            return "0.0"
    return text


def _budget_row_status(limit_usd, spent_usd, percent, warn_percent):
    if not _is_finite_number(limit_usd) or float(limit_usd) <= 0.0:
        return "unconfigured"
    spent_val = float(spent_usd) if _is_finite_number(spent_usd) else 0.0
    if spent_val >= float(limit_usd):
        return "over"
    warn_val = float(warn_percent) if _is_finite_number(warn_percent) else float(DEFAULT_WARN_PERCENT)
    if _is_finite_number(percent) and float(percent) >= warn_val:
        return "warn"
    return "ok"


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


_TREND_THRESHOLD_PCT = Decimal("15")
_ZERO = Decimal(0)
_SIX_PLACES = Decimal("0.000001")
_ONE_PLACE = Decimal("0.1")
_CENT = Decimal("0.01")


def _round_dec(value, places=6):
    """Round a Decimal to a finite float (never raises InvalidOperation, never NaN/Inf/-0.0)."""
    if not isinstance(value, Decimal) or not value.is_finite():
        return 0.0
    quant = _SIX_PLACES if places == 6 else (_ONE_PLACE if places == 1 else Decimal(1).scaleb(-places))
    try:
        num = float(value.quantize(quant, rounding=ROUND_HALF_UP))
    except InvalidOperation:
        num = float(value)
    if not math.isfinite(num):
        return 0.0
    return 0.0 if num == 0.0 else num


def _is_finite_number(value):
    return not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value)


def _compute_forecast(
    daily_totals,
    *,
    today,
    month_cost,
    monthly_usd,
    month_spent_usd,
):
    """Compute Decimal-exact safe daily runway, 7d pace trend, and weekday-weighted forecast."""
    days_in_month = _days_in_month(today.year, today.month)
    # Excludes already-completed past days; includes today so last day of month is 1 (never 0).
    remaining_days = max(1, days_in_month - today.day + 1)

    if monthly_usd is not None:
        limit_dec = Decimal(str(monthly_usd))
        spent_dec = Decimal(str(month_spent_usd))
        if spent_dec > limit_dec:
            safe_daily_allowance_usd = 0.0
            overage_usd = _round_dec(spent_dec - limit_dec, 6)
        else:
            safe_daily_allowance_usd = _round_dec((limit_dec - spent_dec) / Decimal(remaining_days), 6)
            overage_usd = 0.0
    else:
        safe_daily_allowance_usd = None
        overage_usd = None

    # 7-day rolling pace trend: recent [today-6d..today] vs prior [today-13d..today-7d].
    recent_sum = _ZERO
    prior_sum = _ZERO
    for offset in range(7):
        recent_key = (today - timedelta(days=offset)).isoformat()
        prior_key = (today - timedelta(days=offset + 7)).isoformat()
        recent_sum += daily_totals.get(recent_key, _ZERO)
        prior_sum += daily_totals.get(prior_key, _ZERO)
    recent_avg_dec = recent_sum / Decimal(7)
    prior_avg_dec = prior_sum / Decimal(7)

    if prior_sum <= _ZERO:
        pace_trend = "insufficient_data"
        trend_pct = None
    else:
        # Factor of 1/7 cancels exactly, avoiding repeating-decimal error on exact +/-15% boundaries.
        trend_pct_dec = (recent_sum - prior_sum) / prior_sum * Decimal(100)
        if trend_pct_dec > _TREND_THRESHOLD_PCT:
            pace_trend = "accelerating"
        elif trend_pct_dec < -_TREND_THRESHOLD_PCT:
            pace_trend = "cooling"
        else:
            pace_trend = "steady"
        trend_pct = _round_dec(trend_pct_dec, 1)

    # Weekday / weekend weighted monthly forecast over current calendar month.
    elapsed_weekdays = 0
    elapsed_weekends = 0
    remaining_weekdays = 0
    remaining_weekends = 0
    weekday_spend = _ZERO
    weekend_spend = _ZERO

    for day_num in range(1, days_in_month + 1):
        cur = date(today.year, today.month, day_num)
        is_weekday = cur.weekday() < 5
        if day_num <= today.day:
            day_cost = daily_totals.get(cur.isoformat(), _ZERO)
            if is_weekday:
                elapsed_weekdays += 1
                weekday_spend += day_cost
            else:
                elapsed_weekends += 1
                weekend_spend += day_cost
        else:
            if is_weekday:
                remaining_weekdays += 1
            else:
                remaining_weekends += 1

    weekday_avg_dec = weekday_spend / Decimal(elapsed_weekdays) if elapsed_weekdays >= 1 else None
    weekend_avg_dec = weekend_spend / Decimal(elapsed_weekends) if elapsed_weekends >= 1 else None
    if weekday_avg_dec is not None and weekend_avg_dec is not None:
        if remaining_weekdays == 0 and remaining_weekends == 0:
            # Last day of month: match month_spent_usd rounding exactly (no half-cent drift).
            weekday_weighted_projected_usd = (
                0.0 if month_spent_usd == 0.0 else month_spent_usd
            )
        else:
            weighted_proj_dec = (
                month_cost
                + (weekday_spend * Decimal(remaining_weekdays)) / Decimal(elapsed_weekdays)
                + (weekend_spend * Decimal(remaining_weekends)) / Decimal(elapsed_weekends)
            )
            weekday_weighted_projected_usd = _round_dec(weighted_proj_dec, 6)
    else:
        weekday_weighted_projected_usd = None

    return {
        "remaining_days": remaining_days,
        "safe_daily_allowance_usd": safe_daily_allowance_usd,
        "overage_usd": overage_usd,
        "pace_trend": pace_trend,
        "trend_pct": trend_pct,
        "recent_7d_avg_usd": _round_dec(recent_avg_dec, 6),
        "prior_7d_avg_usd": _round_dec(prior_avg_dec, 6),
        "weekday_weighted_projected_usd": weekday_weighted_projected_usd,
        "weekday_avg_usd": _round_dec(weekday_avg_dec, 6) if weekday_avg_dec is not None else None,
        "weekend_avg_usd": _round_dec(weekend_avg_dec, 6) if weekend_avg_dec is not None else None,
    }


def _build_demo_daily_totals(today):
    """Build deterministic synthetic daily USD totals for ``--demo`` forecasts."""
    daily_totals = {}
    recent_start = today - timedelta(days=6)
    window_start = today - timedelta(days=13)
    month_total_dec = Decimal(str(_DEMO_MONTH_SPENT_USD))
    today_dec = Decimal(str(_DEMO_TODAY_SPENT_USD))

    daily_totals[today.isoformat()] = today_dec

    # Distribute remaining demo month spend across earlier days of the current month.
    if today.day >= 2:
        earlier_target = month_total_dec - today_dec
        weights = []
        for day_num in range(1, today.day):
            cur = date(today.year, today.month, day_num)
            base_w = Decimal("1.0") if cur.weekday() < 5 else Decimal("0.35")
            ramp_w = Decimal("1.0") if cur >= recent_start else Decimal("0.72")
            weights.append((cur, base_w * ramp_w))
        weight_sum = sum((w for _cur, w in weights), _ZERO)
        allocated = _ZERO
        best_day = None
        best_weight = Decimal("-1")
        for cur, w in weights:
            amt = (earlier_target * w / weight_sum).quantize(_CENT, rounding=ROUND_HALF_UP)
            daily_totals[cur.isoformat()] = amt
            allocated += amt
            if w > best_weight:
                best_weight = w
                best_day = cur.isoformat()
        remainder = earlier_target - allocated
        if best_day is not None and remainder != _ZERO:
            daily_totals[best_day] = daily_totals[best_day] + remainder

    # Fill prior-month days inside the 14-day rolling trend window so early-month demos stay realistic.
    month_start = date(today.year, today.month, 1)
    cur = window_start
    while cur < month_start:
        base_amt = Decimal("3.20") if cur.weekday() < 5 else Decimal("1.10")
        ramp_w = Decimal("1.0") if cur >= recent_start else Decimal("0.72")
        daily_totals[cur.isoformat()] = (base_amt * ramp_w).quantize(_CENT, rounding=ROUND_HALF_UP)
        cur += timedelta(days=1)

    return daily_totals


def _nonneg_dec(value):
    if isinstance(value, Decimal):
        return value if (value.is_finite() and value > _ZERO) else _ZERO
    if _is_finite_number(value) and float(value) > 0.0:
        return Decimal(str(value))
    return _ZERO


def compute_weekday_forecast(
    daily_totals,
    *,
    today,
    monthly_usd=None,
    unpriced_tokens=0,
):
    """Compute Decimal-exact month-end spend forecast split by weekday vs weekend.

    Uses ``weekday_weekend`` model when both weekday (Mon-Fri) and weekend
    (Sat-Sun) elapsed days exist in the current calendar month; otherwise falls
    back honestly to ``linear_fallback`` using overall daily pace.
    """
    days_in_month = _days_in_month(today.year, today.month)
    totals = daily_totals if isinstance(daily_totals, dict) else {}

    elapsed_weekdays = 0
    elapsed_weekend_days = 0
    remaining_weekdays = 0
    remaining_weekend_days = 0
    weekday_spent = _ZERO
    weekend_spent = _ZERO

    for day_num in range(1, days_in_month + 1):
        cur = date(today.year, today.month, day_num)
        is_weekday = cur.weekday() < 5
        if day_num <= today.day:
            day_cost = _nonneg_dec(totals.get(cur.isoformat(), _ZERO))
            if is_weekday:
                elapsed_weekdays += 1
                weekday_spent += day_cost
            else:
                elapsed_weekend_days += 1
                weekend_spent += day_cost
        else:
            if is_weekday:
                remaining_weekdays += 1
            else:
                remaining_weekend_days += 1

    elapsed_days = elapsed_weekdays + elapsed_weekend_days
    remaining_days = remaining_weekdays + remaining_weekend_days
    month_spent_dec = weekday_spent + weekend_spent

    linear_projected_dec = (
        (month_spent_dec * Decimal(days_in_month)) / Decimal(elapsed_days)
        if elapsed_days > 0
        else _ZERO
    )
    weekday_avg_dec = weekday_spent / Decimal(elapsed_weekdays) if elapsed_weekdays > 0 else None
    weekend_avg_dec = weekend_spent / Decimal(elapsed_weekend_days) if elapsed_weekend_days > 0 else None

    if elapsed_weekdays > 0 and elapsed_weekend_days > 0:
        method = "weekday_weekend"
        if remaining_weekdays == 0 and remaining_weekend_days == 0:
            projected_remaining_dec = _ZERO
            projected_month_dec = month_spent_dec
            est_rem_weekend_dec = _ZERO
        else:
            est_rem_weekday_dec = (
                (weekday_spent * Decimal(remaining_weekdays)) / Decimal(elapsed_weekdays)
            )
            est_rem_weekend_dec = (
                (weekend_spent * Decimal(remaining_weekend_days)) / Decimal(elapsed_weekend_days)
            )
            projected_remaining_dec = est_rem_weekday_dec + est_rem_weekend_dec
            projected_month_dec = month_spent_dec + projected_remaining_dec
    else:
        method = "linear_fallback"
        if remaining_days == 0:
            projected_remaining_dec = _ZERO
            projected_month_dec = month_spent_dec
            est_rem_weekend_dec = _ZERO
        else:
            projected_month_dec = linear_projected_dec
            projected_remaining_dec = projected_month_dec - month_spent_dec
            est_rem_weekend_dec = (
                (weekend_spent * Decimal(remaining_weekend_days)) / Decimal(elapsed_weekend_days)
                if elapsed_weekend_days > 0
                else (
                    (month_spent_dec * Decimal(remaining_weekend_days)) / Decimal(elapsed_days)
                    if elapsed_days > 0
                    else _ZERO
                )
            )

    if monthly_usd is not None and _is_finite_number(monthly_usd) and float(monthly_usd) > 0.0:
        limit_val = float(monthly_usd)
        limit_dec = Decimal(str(limit_val))
        projected_pct = _round_dec(projected_month_dec / limit_dec * Decimal(100), 1)
        projected_delta_usd = _round_dec(projected_month_dec - limit_dec, 6)
        if remaining_weekdays <= 0:
            safe_remaining_weekday_usd = None
        else:
            remaining_budget_dec = limit_dec - month_spent_dec
            if remaining_budget_dec <= _ZERO:
                safe_remaining_weekday_usd = 0.0
            else:
                weekday_budget_dec = remaining_budget_dec - est_rem_weekend_dec
                if weekday_budget_dec <= _ZERO:
                    safe_remaining_weekday_usd = 0.0
                else:
                    safe_remaining_weekday_usd = _round_dec(
                        weekday_budget_dec / Decimal(remaining_weekdays), 6
                    )
    else:
        limit_val = None
        projected_pct = None
        projected_delta_usd = None
        safe_remaining_weekday_usd = None

    clean_unpriced = (
        unpriced_tokens
        if not isinstance(unpriced_tokens, bool) and isinstance(unpriced_tokens, int) and unpriced_tokens > 0
        else 0
    )

    return {
        "method": method,
        "month": today.strftime("%Y-%m"),
        "as_of": today.isoformat(),
        "days_in_month": days_in_month,
        "elapsed_days": elapsed_days,
        "remaining_days": remaining_days,
        "elapsed_weekdays": elapsed_weekdays,
        "elapsed_weekend_days": elapsed_weekend_days,
        "remaining_weekdays": remaining_weekdays,
        "remaining_weekend_days": remaining_weekend_days,
        "weekday_spent_usd": _round_dec(weekday_spent, 6),
        "weekend_spent_usd": _round_dec(weekend_spent, 6),
        "weekday_avg_usd": _round_dec(weekday_avg_dec, 6) if weekday_avg_dec is not None else None,
        "weekend_avg_usd": _round_dec(weekend_avg_dec, 6) if weekend_avg_dec is not None else None,
        "month_spent_usd": _round_dec(month_spent_dec, 6),
        "projected_remaining_usd": _round_dec(projected_remaining_dec, 6),
        "projected_month_usd": _round_dec(projected_month_dec, 6),
        "linear_projected_month_usd": _round_dec(linear_projected_dec, 6),
        "monthly_usd": limit_val,
        "projected_pct": projected_pct,
        "projected_delta_usd": projected_delta_usd,
        "safe_remaining_weekday_usd": safe_remaining_weekday_usd,
        "unpriced_tokens": clean_unpriced,
        "priced_only": True,
    }


def _format_weekday_forecast_lines(wf, *, lang="en", stream=None):
    """Render weekday/weekend month-end forecast section for terminal output."""
    if not isinstance(wf, dict):
        return []
    sep = _stream_separator(stream)
    dash = "—" if sep == "·" else "-"
    method = wf.get("method")
    method_key = (
        "wf_method_weekday_weekend"
        if method == "weekday_weekend"
        else "wf_method_linear_fallback"
    )
    lines = [_text(lang, "wf_heading", method=_text(lang, method_key))]

    def _safe_int(key):
        val = wf.get(key)
        return val if (not isinstance(val, bool) and isinstance(val, int) and val >= 0) else 0

    def _safe_usd(key):
        val = wf.get(key)
        return _format_usd(float(val)) if _is_finite_number(val) else dash

    lines.append(_text(
        lang,
        "wf_weekday_line",
        avg=_safe_usd("weekday_avg_usd"),
        spent=_format_usd(float(wf["weekday_spent_usd"])) if _is_finite_number(wf.get("weekday_spent_usd")) else _format_usd(0.0),
        elapsed=_safe_int("elapsed_weekdays"),
        rem=_safe_int("remaining_weekdays"),
    ))
    lines.append(_text(
        lang,
        "wf_weekend_line",
        avg=_safe_usd("weekend_avg_usd"),
        spent=_format_usd(float(wf["weekend_spent_usd"])) if _is_finite_number(wf.get("weekend_spent_usd")) else _format_usd(0.0),
        elapsed=_safe_int("elapsed_weekend_days"),
        rem=_safe_int("remaining_weekend_days"),
    ))
    lines.append(_text(
        lang,
        "wf_projected_line",
        projected=_format_usd(float(wf["projected_month_usd"])) if _is_finite_number(wf.get("projected_month_usd")) else _format_usd(0.0),
        remaining=_format_usd(float(wf["projected_remaining_usd"])) if _is_finite_number(wf.get("projected_remaining_usd")) else _format_usd(0.0),
        linear=_format_usd(float(wf["linear_projected_month_usd"])) if _is_finite_number(wf.get("linear_projected_month_usd")) else _format_usd(0.0),
        sep=sep,
    ))

    limit = wf.get("monthly_usd")
    if _is_finite_number(limit) and float(limit) > 0.0:
        pct = float(wf["projected_pct"]) if _is_finite_number(wf.get("projected_pct")) else 0.0
        delta = float(wf["projected_delta_usd"]) if _is_finite_number(wf.get("projected_delta_usd")) else 0.0
        limit_str = _format_usd(float(limit), trim_whole=True)
        pct_str = f"{pct:.1f}"
        if delta > 0.0:
            lines.append(_text(lang, "wf_budget_over", pct=pct_str, limit=limit_str, delta=_format_usd(delta)))
        elif delta < 0.0:
            lines.append(_text(lang, "wf_budget_under", pct=pct_str, limit=limit_str, delta=_format_usd(abs(delta))))
        else:
            lines.append(_text(lang, "wf_budget_exact", pct=pct_str, limit=limit_str))

        safe_wd = wf.get("safe_remaining_weekday_usd")
        rem_wd = _safe_int("remaining_weekdays")
        if _is_finite_number(safe_wd) and rem_wd > 0:
            key = "wf_safe_weekday_one" if rem_wd == 1 else "wf_safe_weekday"
            lines.append(_text(lang, key, allowance=_format_usd(float(safe_wd)), days=rem_wd))

    raw_unpriced = wf.get("unpriced_tokens")
    if not isinstance(raw_unpriced, bool) and isinstance(raw_unpriced, int) and raw_unpriced > 0:
        lines.append(_text(lang, "wf_priced_only", tokens=raw_unpriced))
    return lines


def _format_weekday_forecast_markdown(wf, *, lang="en"):
    """Render weekday/weekend month-end forecast section as GFM Markdown."""
    if not isinstance(wf, dict):
        return []
    method = wf.get("method")
    method_key = (
        "wf_method_weekday_weekend"
        if method == "weekday_weekend"
        else "wf_method_linear_fallback"
    )

    def _safe_int(key):
        val = wf.get(key)
        return val if (not isinstance(val, bool) and isinstance(val, int) and val >= 0) else 0

    def _safe_usd(key):
        val = wf.get(key)
        return _md_cell(_format_usd(float(val))) if _is_finite_number(val) else "—"

    lines = [
        "",
        _text(lang, "wf_md_heading", method=_text(lang, method_key)),
        "",
        _text(lang, "wf_md_headers"),
        _text(lang, "wf_md_sep"),
        _text(
            lang,
            "wf_md_row",
            bucket=_md_cell(_text(lang, "wf_md_bucket_weekday")),
            elapsed=_safe_int("elapsed_weekdays"),
            rem=_safe_int("remaining_weekdays"),
            spent=_md_cell(_format_usd(float(wf["weekday_spent_usd"])) if _is_finite_number(wf.get("weekday_spent_usd")) else _format_usd(0.0)),
            avg=_safe_usd("weekday_avg_usd"),
        ),
        _text(
            lang,
            "wf_md_row",
            bucket=_md_cell(_text(lang, "wf_md_bucket_weekend")),
            elapsed=_safe_int("elapsed_weekend_days"),
            rem=_safe_int("remaining_weekend_days"),
            spent=_md_cell(_format_usd(float(wf["weekend_spent_usd"])) if _is_finite_number(wf.get("weekend_spent_usd")) else _format_usd(0.0)),
            avg=_safe_usd("weekend_avg_usd"),
        ),
        "",
        _text(
            lang,
            "wf_md_projected",
            projected=_md_cell(_format_usd(float(wf["projected_month_usd"])) if _is_finite_number(wf.get("projected_month_usd")) else _format_usd(0.0)),
            remaining=_md_cell(_format_usd(float(wf["projected_remaining_usd"])) if _is_finite_number(wf.get("projected_remaining_usd")) else _format_usd(0.0)),
            linear=_md_cell(_format_usd(float(wf["linear_projected_month_usd"])) if _is_finite_number(wf.get("linear_projected_month_usd")) else _format_usd(0.0)),
        ),
    ]

    limit = wf.get("monthly_usd")
    if _is_finite_number(limit) and float(limit) > 0.0:
        pct = float(wf["projected_pct"]) if _is_finite_number(wf.get("projected_pct")) else 0.0
        delta = float(wf["projected_delta_usd"]) if _is_finite_number(wf.get("projected_delta_usd")) else 0.0
        limit_str = _md_cell(_format_usd(float(limit), trim_whole=True))
        pct_str = _md_cell(f"{pct:.1f}")
        if delta > 0.0:
            lines.append(_text(lang, "wf_md_budget_over", pct=pct_str, limit=limit_str, delta=_md_cell(_format_usd(delta))))
        elif delta < 0.0:
            lines.append(_text(lang, "wf_md_budget_under", pct=pct_str, limit=limit_str, delta=_md_cell(_format_usd(abs(delta)))))
        else:
            lines.append(_text(lang, "wf_md_budget_exact", pct=pct_str, limit=limit_str))

        safe_wd = wf.get("safe_remaining_weekday_usd")
        rem_wd = _safe_int("remaining_weekdays")
        if _is_finite_number(safe_wd) and rem_wd > 0:
            key = "wf_md_safe_weekday_one" if rem_wd == 1 else "wf_md_safe_weekday"
            lines.append(_text(lang, key, allowance=_md_cell(_format_usd(float(safe_wd))), days=rem_wd))

    raw_unpriced = wf.get("unpriced_tokens")
    if not isinstance(raw_unpriced, bool) and isinstance(raw_unpriced, int) and raw_unpriced > 0:
        lines.append(_text(lang, "wf_md_priced_only", tokens=raw_unpriced))
    return lines


def _format_forecast_lines(forecast, *, lang="en", sep="·", markdown=False):
    if not isinstance(forecast, dict):
        return []
    lines = []
    remaining_days = forecast.get("remaining_days")
    allowance = forecast.get("safe_daily_allowance_usd")
    overage = forecast.get("overage_usd")

    if _is_finite_number(overage) and overage > 0.0:
        key = "gh_runway_over" if markdown else "runway_over"
        lines.append(_text(lang, key, overage=_format_usd(float(overage))))
    elif (
        _is_finite_number(allowance)
        and not isinstance(remaining_days, bool)
        and isinstance(remaining_days, int)
        and remaining_days >= 1
    ):
        if remaining_days == 1:
            key = "gh_runway_safe_one" if markdown else "runway_safe_one"
        else:
            key = "gh_runway_safe" if markdown else "runway_safe"
        lines.append(_text(
            lang,
            key,
            allowance=_format_usd(float(allowance)),
            days=remaining_days,
        ))

    parts = []
    pace_trend = forecast.get("pace_trend")
    trend_pct = forecast.get("trend_pct")
    if pace_trend in ("accelerating", "cooling", "steady") and _is_finite_number(trend_pct):
        label = _text(lang, f"trend_{pace_trend}")
        pct_str = f"{float(trend_pct):+.1f}%"
        parts.append(_text(lang, "forecast_trend_part", label=label, pct=pct_str))

    ww_proj = forecast.get("weekday_weighted_projected_usd")
    if _is_finite_number(ww_proj):
        parts.append(_text(lang, "forecast_weighted_part", projected=_format_usd(float(ww_proj))))

    if parts:
        body = f" {sep} ".join(parts)
        key = "gh_forecast_line" if markdown else "forecast_line"
        lines.append(_text(lang, key, body=body))
    return lines


def _month_sequence(today, months):
    """Return ``months`` calendar keys (``YYYY-MM``) oldest-to-newest ending at ``today``."""
    count = max(1, min(MAX_HISTORY_MONTHS, int(months)))
    base_idx = today.year * 12 + (today.month - 1)
    seq = []
    for delta in range(-(count - 1), 1):
        idx = base_idx + delta
        year, month = idx // 12, (idx % 12) + 1
        seq.append(f"{year:04d}-{month:02d}")
    return seq


def _stream_bar_chars(stream=None):
    target = sys.stdout if stream is None else stream
    encoding = getattr(target, "encoding", None) or "utf-8"
    try:
        "█░".encode(encoding)
    except (LookupError, UnicodeEncodeError):
        return "#", "-"
    return "█", "░"


def _history_bar(fill_ratio, *, width=HISTORY_BAR_WIDTH, stream=None):
    safe_width = max(1, int(width))
    fill_ch, empty_ch = _stream_bar_chars(stream)
    if fill_ratio is None or not math.isfinite(fill_ratio) or fill_ratio <= 0.0:
        filled = 0
    else:
        clamped = min(1.0, float(fill_ratio))
        filled = int(round(clamped * safe_width))
    filled = max(0, min(safe_width, filled))
    return (fill_ch * filled) + (empty_ch * (safe_width - filled))


def _compute_history(
    month_seq,
    month_totals,
    month_unpriced,
    *,
    current_month,
    monthly_usd,
    warn_percent,
):
    """Aggregate pure-Decimal multi-month budget compliance ledger and streak stats."""
    limit_dec = Decimal(str(monthly_usd)) if monthly_usd is not None else None
    history = []
    total_dec = _ZERO
    prev_spend_dec = None

    for month_key in month_seq:
        spend_dec = month_totals.get(month_key, _ZERO)
        if not isinstance(spend_dec, Decimal):
            spend_dec = Decimal(str(spend_dec))
        unpriced = int(month_unpriced.get(month_key, 0))
        spend_usd = _round_dec(spend_dec, 6)

        if limit_dec is not None:
            pct_val = _round_dec(spend_dec / limit_dec * Decimal(100), 1)
            if spend_dec >= limit_dec:
                status = "over"
            elif pct_val >= warn_percent:
                status = "warn"
            else:
                status = "ok"
        else:
            pct_val = None
            status = "unconfigured"

        if prev_spend_dec is None or prev_spend_dec <= _ZERO:
            mom_delta_pct = None
        else:
            mom_delta_pct = _round_dec(
                (spend_dec - prev_spend_dec) / prev_spend_dec * Decimal(100), 1
            )

        history.append({
            "month": month_key,
            "spend_usd": spend_usd,
            "limit_usd": monthly_usd,
            "percent": pct_val,
            "status": status,
            "mom_delta_pct": mom_delta_pct,
            "unpriced_tokens": unpriced,
            "is_current_month": month_key == current_month,
        })
        total_dec += spend_dec
        prev_spend_dec = spend_dec

    count = len(month_seq)
    total_spend_usd = _round_dec(total_dec, 6)
    avg_monthly_usd = _round_dec(total_dec / Decimal(count), 6) if count > 0 else 0.0

    if limit_dec is not None:
        months_under_cap = sum(1 for row in history if row["status"] != "over")
        months_over_cap = sum(1 for row in history if row["status"] == "over")
        streak = 0
        for row in reversed(history):
            if row["status"] == "over":
                break
            streak += 1
        under_budget_streak_months = streak
        net_variance_usd = _round_dec(limit_dec * Decimal(count) - total_dec, 6)
    else:
        months_under_cap = 0
        months_over_cap = 0
        under_budget_streak_months = None
        net_variance_usd = None

    summary = {
        "months_requested": count,
        "total_spend_usd": total_spend_usd,
        "avg_monthly_usd": avg_monthly_usd,
        "months_under_cap": months_under_cap,
        "months_over_cap": months_over_cap,
        "under_budget_streak_months": under_budget_streak_months,
        "net_variance_usd": net_variance_usd,
    }
    return history, summary


def _build_demo_history(today, history_months, *, monthly_usd, warn_percent, sources_filter=None):
    """Build deterministic synthetic multi-month budget history for ``--demo``."""
    month_seq = _month_sequence(today, history_months)
    full_spend = sum((Decimal(str(r["spent_usd"])) for r in _DEMO_BY_SOURCE), _ZERO)
    full_unpriced = sum(r["unpriced_tokens"] for r in _DEMO_BY_SOURCE)

    if sources_filter is None:
        base_spend = full_spend
        cur_unpriced = full_unpriced
    else:
        allowed = set(sources_filter)
        base_spend = sum(
            (Decimal(str(r["spent_usd"])) for r in _DEMO_BY_SOURCE if r["source"] in allowed),
            _ZERO,
        )
        cur_unpriced = sum(r["unpriced_tokens"] for r in _DEMO_BY_SOURCE if r["source"] in allowed)

    unpriced_ratio = (
        Decimal(cur_unpriced) / Decimal(full_unpriced) if full_unpriced > 0 else _ZERO
    )
    month_totals = {}
    month_unpriced = {}
    total_len = len(month_seq)
    for idx, month_key in enumerate(month_seq):
        offset = total_len - 1 - idx
        factor = _DEMO_HISTORY_FACTORS[offset] if offset < len(_DEMO_HISTORY_FACTORS) else Decimal("0.80")
        month_totals[month_key] = (base_spend * factor).quantize(_CENT, rounding=ROUND_HALF_UP)
        if offset == 0:
            month_unpriced[month_key] = cur_unpriced
        else:
            raw_u = _DEMO_HISTORY_UNPRICED[offset] if offset < len(_DEMO_HISTORY_UNPRICED) else 40_000
            month_unpriced[month_key] = (
                raw_u
                if sources_filter is None
                else int((Decimal(raw_u) * unpriced_ratio).quantize(Decimal(1), rounding=ROUND_HALF_UP))
            )

    return _compute_history(
        month_seq,
        month_totals,
        month_unpriced,
        current_month=today.strftime("%Y-%m"),
        monthly_usd=monthly_usd,
        warn_percent=warn_percent,
    )


def _format_history_lines(history, history_summary, *, lang="en", stream=None):
    """Render compact aligned multi-month budget history ledger for terminal output."""
    if not isinstance(history, list) or not history:
        return []
    sep = _stream_separator(stream)
    dash = "—" if sep == "·" else "-"
    months_n = len(history)
    if isinstance(history_summary, dict):
        raw_n = history_summary.get("months_requested")
        if not isinstance(raw_n, bool) and isinstance(raw_n, int) and raw_n >= 1:
            months_n = raw_n

    heading_key = "history_heading_one" if months_n == 1 else "history_heading"
    lines = [_text(lang, heading_key, months=months_n)]

    has_limit = any(_is_finite_number(row.get("percent")) for row in history if isinstance(row, dict))
    max_spend = max(
        (float(row["spend_usd"]) for row in history if isinstance(row, dict) and _is_finite_number(row.get("spend_usd"))),
        default=0.0,
    )

    prepared = []
    for row in history:
        if not isinstance(row, dict):
            continue
        month = str(row.get("month") or "")
        is_cur = bool(row.get("is_current_month"))
        month_col = f"{month}*" if is_cur else f"{month} "

        raw_spend = row.get("spend_usd")
        spend_val = float(raw_spend) if _is_finite_number(raw_spend) else 0.0
        spend_str = _format_usd(spend_val)

        raw_pct = row.get("percent")
        pct_val = float(raw_pct) if _is_finite_number(raw_pct) else None
        pct_str = f"{pct_val:.1f}%" if pct_val is not None else dash

        if has_limit and pct_val is not None:
            fill_ratio = pct_val / 100.0
        elif max_spend > 0.0:
            fill_ratio = spend_val / max_spend
        else:
            fill_ratio = 0.0
        bar = _history_bar(fill_ratio, width=HISTORY_BAR_WIDTH, stream=stream)

        raw_mom = row.get("mom_delta_pct")
        if _is_finite_number(raw_mom):
            mom_val = float(raw_mom)
            if mom_val == 0.0:
                mom_val = 0.0
            mom_str = f"{mom_val:+.1f}%"
        else:
            mom_str = dash

        status = row.get("status")
        badge = f"[{status.upper()}]" if status in ("ok", "warn", "over") else f"[{dash}]"
        prepared.append((month_col, bar, spend_str, pct_str, mom_str, badge))

    if not prepared:
        return []

    spend_w = max(7, max(len(r[2]) for r in prepared))
    pct_w = max(6, max(len(r[3]) for r in prepared))
    mom_w = max(7, max(len(r[4]) for r in prepared))

    for month_col, bar, spend_str, pct_str, mom_str, badge in prepared:
        if has_limit:
            lines.append(
                f"    {month_col}  {bar}  {spend_str:>{spend_w}}  {pct_str:>{pct_w}}  {mom_str:>{mom_w}}  {badge}"
            )
        else:
            lines.append(
                f"    {month_col}  {bar}  {spend_str:>{spend_w}}  {mom_str:>{mom_w}}  {badge}"
            )

    if isinstance(history_summary, dict):
        parts = []
        streak = history_summary.get("under_budget_streak_months")
        variance = history_summary.get("net_variance_usd")
        total_spend = history_summary.get("total_spend_usd")
        avg_spend = history_summary.get("avg_monthly_usd")

        if not isinstance(streak, bool) and isinstance(streak, int) and streak >= 0:
            s_key = "history_streak_one" if streak == 1 else "history_streak"
            parts.append(_text(lang, s_key, streak=streak))
        elif _is_finite_number(total_spend):
            parts.append(_text(lang, "history_total", amount=_format_usd(float(total_spend))))

        if _is_finite_number(variance):
            var_val = float(variance)
            if var_val < 0.0:
                amt = "-" + _format_usd(abs(var_val))
                parts.append(_text(lang, "history_variance_over", amount=amt))
            else:
                amt = "+" + _format_usd(0.0 if var_val == 0.0 else var_val)
                parts.append(_text(lang, "history_variance_headroom", amount=amt))

        if _is_finite_number(avg_spend):
            parts.append(_text(lang, "history_avg", amount=_format_usd(float(avg_spend))))

        if parts:
            lines.append(f"    {f' {sep} '.join(parts)}")
    return lines


_SUGGEST_SMALL_TIERS = (
    Decimal(1), Decimal(2), Decimal(5),
    Decimal(10), Decimal(15), Decimal(20), Decimal(25),
    Decimal(30), Decimal(40), Decimal(50), Decimal(60),
    Decimal(75), Decimal(80), Decimal(100),
)
_SUGGEST_SCALE_MULTIPLIERS = (
    Decimal("1"),
    Decimal("1.25"),
    Decimal("1.5"),
    Decimal("2"),
    Decimal("2.5"),
    Decimal("3"),
    Decimal("4"),
    Decimal("5"),
    Decimal("6"),
    Decimal("7.5"),
    Decimal("8"),
    Decimal("10"),
)
_SAFE_TOOL_NAME_RE = re.compile(r"^[a-z0-9_-]+\Z", re.ASCII)


def _validate_buffer_percent(value):
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("invalid_buffer_percent")
    if not (0 <= value <= MAX_SUGGEST_BUFFER_PERCENT):
        raise ValueError("invalid_buffer_percent")
    return value


def _round_up_tier(value):
    """Round a positive Decimal up to a human-friendly integer USD tier."""
    if not isinstance(value, Decimal) or not value.is_finite() or value <= _ZERO:
        return None
    max_int = int(MAX_BUDGET_USD)
    if value >= Decimal(max_int):
        return max_int
    for tier in _SUGGEST_SMALL_TIERS:
        if value <= tier:
            return int(tier)
    scale = Decimal(100)
    while value > scale * Decimal(10):
        scale *= Decimal(10)
    for mult in _SUGGEST_SCALE_MULTIPLIERS:
        candidate = mult * scale
        if candidate >= value:
            result = int(candidate)
            return max_int if result > max_int else result
    result = int(scale * Decimal(10))
    return max_int if result > max_int else result


def _build_suggest_command(daily_usd, monthly_usd, tool_monthly_usd):
    """Build a strictly whitelisted copy-pasteable ``tokens budget set`` command."""
    if daily_usd is None and monthly_usd is None and not tool_monthly_usd:
        return None
    from . import sources as source_registry

    max_int = int(MAX_BUDGET_USD)
    parts = ["tokens", "budget", "set"]
    if not isinstance(daily_usd, bool) and isinstance(daily_usd, int) and 1 <= daily_usd <= max_int:
        parts.extend(["--daily", str(daily_usd)])
    if not isinstance(monthly_usd, bool) and isinstance(monthly_usd, int) and 1 <= monthly_usd <= max_int:
        parts.extend(["--monthly", str(monthly_usd)])
    if isinstance(tool_monthly_usd, dict):
        for src in sorted(tool_monthly_usd):
            if (
                isinstance(src, str)
                and src in source_registry.NAMES
                and _SAFE_TOOL_NAME_RE.match(src)
            ):
                limit_val = tool_monthly_usd[src]
                if not isinstance(limit_val, bool) and isinstance(limit_val, int) and 1 <= limit_val <= max_int:
                    parts.extend(["--tool", f"{src}={limit_val}"])
    if len(parts) == 3:
        return None
    return " ".join(parts)


def _compute_suggestion(
    *,
    month_cost,
    days_elapsed,
    days_in_month,
    source_buckets,
    recent_14d_cost=_ZERO,
    recent_source_costs=None,
    buffer_percent=DEFAULT_SUGGEST_BUFFER_PERCENT,
):
    """Compute Decimal-exact read-only budget recommendations from observed spend."""
    from . import sources as source_registry

    buffer_pct = _validate_buffer_percent(buffer_percent)
    m_cost = month_cost if isinstance(month_cost, Decimal) and month_cost.is_finite() else _ZERO
    r_cost = (
        recent_14d_cost
        if isinstance(recent_14d_cost, Decimal) and recent_14d_cost.is_finite()
        else _ZERO
    )

    if m_cost > _ZERO:
        basis = "current_month_pace"
        window_days = max(1, int(days_elapsed))
        base_total = m_cost
        tool_costs = {
            src: bucket["cost"]
            for src, bucket in (source_buckets or {}).items()
            if isinstance(bucket, dict)
            and isinstance(bucket.get("cost"), Decimal)
            and bucket["cost"].is_finite()
            and bucket["cost"] > _ZERO
        }
    elif r_cost > _ZERO:
        basis = "recent_14d"
        window_days = 14
        base_total = r_cost
        tool_costs = {
            src: cost
            for src, cost in (recent_source_costs or {}).items()
            if isinstance(cost, Decimal) and cost.is_finite() and cost > _ZERO
        }
    else:
        return {
            "has_data": False,
            "basis": "no_spend",
            "window_days": 0,
            "buffer_percent": buffer_pct,
            "observed_daily_usd": 0.0,
            "observed_monthly_usd": 0.0,
            "daily_usd": None,
            "monthly_usd": None,
            "tool_monthly_usd": {},
            "command": None,
        }

    dim = max(1, int(days_in_month))
    base_daily = base_total / Decimal(window_days)
    base_monthly = base_total * Decimal(dim) / Decimal(window_days)
    multiplier = Decimal(1) + Decimal(buffer_pct) / Decimal(100)

    daily_usd = _round_up_tier(base_daily * multiplier)
    monthly_usd = _round_up_tier(base_monthly * multiplier)

    tool_monthly_usd = {}
    for src in sorted(tool_costs):
        if not isinstance(src, str) or src not in source_registry.NAMES or not _SAFE_TOOL_NAME_RE.match(src):
            continue
        share = tool_costs[src] / base_total
        tool_limit = _round_up_tier(base_monthly * share * multiplier)
        if tool_limit is not None:
            tool_monthly_usd[src] = tool_limit

    return {
        "has_data": True,
        "basis": basis,
        "window_days": window_days,
        "buffer_percent": buffer_pct,
        "observed_daily_usd": _round_dec(base_daily, 6),
        "observed_monthly_usd": _round_dec(base_monthly, 6),
        "daily_usd": daily_usd,
        "monthly_usd": monthly_usd,
        "tool_monthly_usd": tool_monthly_usd,
        "command": _build_suggest_command(daily_usd, monthly_usd, tool_monthly_usd),
    }


def _safe_md_inline_code(value):
    cleaned = re.sub(r"[\x00-\x1f\x7f\r\n\u0085\u2028\u2029`]+", " ", str(value)).strip()
    return cleaned


def _format_suggestion_lines(suggestion, *, lang="en", stream=None):
    if not isinstance(suggestion, dict):
        return []
    raw_buf = suggestion.get("buffer_percent", DEFAULT_SUGGEST_BUFFER_PERCENT)
    buffer_pct = (
        raw_buf
        if not isinstance(raw_buf, bool) and isinstance(raw_buf, int) and 0 <= raw_buf <= MAX_SUGGEST_BUFFER_PERCENT
        else DEFAULT_SUGGEST_BUFFER_PERCENT
    )
    if not suggestion.get("has_data"):
        return [
            _text(lang, "suggest_heading_empty", buffer_pct=buffer_pct),
            _text(lang, "suggest_no_data"),
        ]

    basis_key = suggestion.get("basis")
    if basis_key not in ("current_month_pace", "recent_14d"):
        basis_key = "current_month_pace"
    basis_label = _text(lang, f"suggest_basis_{basis_key}")
    sep = _stream_separator(stream)
    lines = [_text(lang, "suggest_heading", buffer_pct=buffer_pct, basis=basis_label)]

    daily_lim = suggestion.get("daily_usd")
    if _is_finite_number(daily_lim) and float(daily_lim) > 0.0:
        obs_d = suggestion.get("observed_daily_usd")
        obs_d_val = float(obs_d) if _is_finite_number(obs_d) else 0.0
        lines.append(_text(
            lang,
            "suggest_daily_line",
            limit=_format_usd(float(daily_lim), trim_whole=True),
            observed=_format_usd(obs_d_val),
        ))

    monthly_lim = suggestion.get("monthly_usd")
    if _is_finite_number(monthly_lim) and float(monthly_lim) > 0.0:
        obs_m = suggestion.get("observed_monthly_usd")
        obs_m_val = float(obs_m) if _is_finite_number(obs_m) else 0.0
        lines.append(_text(
            lang,
            "suggest_monthly_line",
            limit=_format_usd(float(monthly_lim), trim_whole=True),
            observed=_format_usd(obs_m_val),
        ))

    tool_map = suggestion.get("tool_monthly_usd")
    if isinstance(tool_map, dict) and tool_map:
        items = []
        for src in sorted(tool_map):
            val = tool_map[src]
            if not _is_finite_number(val) or float(val) <= 0.0:
                continue
            items.append(_text(
                lang,
                "suggest_tool_item",
                label=_source_label(str(src)),
                limit=_format_usd(float(val), trim_whole=True),
            ))
        if items:
            lines.append(_text(lang, "suggest_tools_line", items=f" {sep} ".join(items)))

    cmd = suggestion.get("command")
    if isinstance(cmd, str) and cmd.strip():
        lines.append(_text(lang, "suggest_apply_line", cmd=_clean_text(cmd, 512)))
    return lines


def _format_suggestion_markdown(suggestion, *, lang="en"):
    if not isinstance(suggestion, dict):
        return []
    raw_buf = suggestion.get("buffer_percent", DEFAULT_SUGGEST_BUFFER_PERCENT)
    buffer_pct = (
        raw_buf
        if not isinstance(raw_buf, bool) and isinstance(raw_buf, int) and 0 <= raw_buf <= MAX_SUGGEST_BUFFER_PERCENT
        else DEFAULT_SUGGEST_BUFFER_PERCENT
    )
    if not suggestion.get("has_data"):
        return [
            "",
            _text(lang, "suggest_md_heading_empty", buffer_pct=buffer_pct),
            "",
            _text(lang, "suggest_md_no_data"),
        ]

    basis_key = suggestion.get("basis")
    if basis_key not in ("current_month_pace", "recent_14d"):
        basis_key = "current_month_pace"
    basis_label = _text(lang, f"suggest_basis_{basis_key}")
    lines = [
        "",
        _text(lang, "suggest_md_heading", buffer_pct=buffer_pct, basis=basis_label),
        "",
        _text(lang, "suggest_md_headers"),
        _text(lang, "suggest_md_sep"),
    ]

    daily_lim = suggestion.get("daily_usd")
    if _is_finite_number(daily_lim) and float(daily_lim) > 0.0:
        obs_d = suggestion.get("observed_daily_usd")
        obs_d_val = float(obs_d) if _is_finite_number(obs_d) else 0.0
        lines.append(_text(
            lang,
            "suggest_md_daily_row",
            observed=_md_cell(_format_usd(obs_d_val)),
            limit=_md_cell(_format_usd(float(daily_lim), trim_whole=True)),
        ))

    monthly_lim = suggestion.get("monthly_usd")
    if _is_finite_number(monthly_lim) and float(monthly_lim) > 0.0:
        obs_m = suggestion.get("observed_monthly_usd")
        obs_m_val = float(obs_m) if _is_finite_number(obs_m) else 0.0
        lines.append(_text(
            lang,
            "suggest_md_monthly_row",
            observed=_md_cell(_format_usd(obs_m_val)),
            limit=_md_cell(_format_usd(float(monthly_lim), trim_whole=True)),
        ))

    tool_map = suggestion.get("tool_monthly_usd")
    if isinstance(tool_map, dict):
        for src in sorted(tool_map):
            val = tool_map[src]
            if not _is_finite_number(val) or float(val) <= 0.0:
                continue
            lines.append(_text(
                lang,
                "suggest_md_tool_row",
                label=_md_cell(_source_label(str(src))),
                limit=_md_cell(_format_usd(float(val), trim_whole=True)),
            ))

    cmd = suggestion.get("command")
    if isinstance(cmd, str) and cmd.strip():
        lines.extend(["", _text(lang, "suggest_md_apply", cmd=_safe_md_inline_code(cmd))])
    return lines


def _format_sources_items(by_source, *, sep="·", markdown=False, limit=_TOP_SOURCES_DISPLAY_LIMIT,
                          escape_fn=None):
    rows = [
        row for row in (by_source or ())
        if isinstance(row, dict) and _is_finite_number(row.get("spent_usd")) and float(row.get("spent_usd")) > 0.0
    ][:limit]
    if not rows:
        return ""
    parts = []
    for row in rows:
        label = _source_label(str(row.get("source") or "unknown"))
        if escape_fn is not None:
            label = escape_fn(label)
        elif markdown:
            label = _escape_md(label)
        spent = _format_usd(float(row.get("spent_usd") or 0.0))
        raw_share = row.get("share_pct")
        share = float(raw_share) if _is_finite_number(raw_share) else 0.0
        parts.append(f"{label} {spent} ({share:.1f}%)")
    return f" {sep} ".join(parts)


def _compute_tool_budgets(tool_monthly, source_buckets, warn_percent, sources_filter=None):
    if not tool_monthly:
        return []
    allowed = set(sources_filter) if sources_filter is not None else None
    rows = []
    for src in sorted(tool_monthly):
        if allowed is not None and src not in allowed:
            continue
        limit_usd = tool_monthly[src]
        bucket = source_buckets.get(src)
        src_spent = round(float(bucket["cost"]), 6) if bucket is not None else 0.0
        src_unpriced = bucket["unpriced_tokens"] if bucket is not None else 0
        pct = round(src_spent / limit_usd * 100.0, 1)
        tool_over = bool(src_spent >= limit_usd)
        tool_warn = bool(pct >= warn_percent)
        rows.append({
            "source": src,
            "limit_usd": limit_usd,
            "spent_usd": src_spent,
            "percent": pct,
            "warn": tool_warn,
            "over": tool_over,
            "unpriced_tokens": src_unpriced,
        })
    rows.sort(key=lambda row: (-row["percent"], row["source"]))
    return rows


def _format_tool_budget_lines(tool_budgets, lang="en"):
    if not tool_budgets:
        return []
    lines = [_text(lang, "tools_heading")]
    for row in tool_budgets:
        pct = row.get("percent")
        pct_val = pct if isinstance(pct, (int, float)) and math.isfinite(pct) else 0.0
        badge = " [OVER]" if row.get("over") else (" [WARN]" if row.get("warn") else "")
        lines.append(_text(
            lang,
            "tool_line",
            label=_source_label(str(row.get("source") or "unknown")),
            bar=progress_bar(pct_val),
            spent=_format_usd(row.get("spent_usd")),
            limit=_format_usd(row.get("limit_usd"), trim_whole=True),
            pct=f"{pct_val:.1f}",
            badge=badge,
        ))
    return lines


def _format_reason_text(code, lang="en"):
    if code.startswith("tool_over:"):
        src = code.split(":", 1)[1]
        return _text(lang, "reason_tool_over", label=_source_label(src))
    if code.startswith("tool_warn:"):
        src = code.split(":", 1)[1]
        return _text(lang, "reason_tool_warn", label=_source_label(src))
    return _text(lang, f"reason_{code}")


def compute_status(records, *, today, tz_name=None, budget_cfg=None, cache_dir=None,
                   sources_filter=None, history_months=None, suggest_buffer=None,
                   include_forecast=False):
    """Compute current month & today estimated spend, burn rate, attribution, and projection."""
    from . import outcomes

    if suggest_buffer is not None:
        suggest_buffer = _validate_buffer_percent(suggest_buffer)

    rates_table = outcomes._reference_rates()
    month_str = today.strftime("%Y-%m")
    today_str = today.isoformat()
    month_start = f"{month_str}-01"
    days_in_month = _days_in_month(today.year, today.month)
    days_elapsed = max(1, today.day)
    days_left = max(0, days_in_month - today.day)

    month_cost = Decimal(0)
    today_cost = Decimal(0)
    month_priced_tokens = 0
    month_unpriced_tokens = 0
    today_priced_tokens = 0
    today_unpriced_tokens = 0
    source_buckets = {}
    recent_14d_cost = _ZERO
    recent_source_costs = {} if suggest_buffer is not None else None
    daily_totals = {}
    window_start = (today - timedelta(days=13)).isoformat()
    earliest_day = month_start if month_start < window_start else window_start
    history_seq = None
    month_totals = None
    month_unpriced = None
    if history_months is not None:
        history_seq = _month_sequence(today, history_months)
        month_totals = {m: _ZERO for m in history_seq}
        month_unpriced = {m: 0 for m in history_seq}
        history_earliest = f"{history_seq[0]}-01"
        if history_earliest < earliest_day:
            earliest_day = history_earliest

    for record in records or ():
        if not isinstance(record, dict):
            continue
        day = record.get("date")
        if not isinstance(day, str) or not _ISO_DAY_RE.match(day):
            continue
        if day < earliest_day or day > today_str:
            continue
        in_month = (day >= month_start)
        is_today = (day == today_str)
        in_trend_window = (day >= window_start)
        month_key = day[:7] if month_totals is not None else None

        raw_total = record.get("total")
        row_tokens = (
            raw_total
            if not isinstance(raw_total, bool) and isinstance(raw_total, int) and raw_total > 0
            else 0
        )
        parts, rates = outcomes._model_rates(record, rates_table)
        if parts is None:
            if month_unpriced is not None and month_key in month_unpriced:
                month_unpriced[month_key] += row_tokens
            if in_month:
                raw_source = record.get("source")
                source_name = _clean_text(raw_source, 64) if isinstance(raw_source, str) else ""
                if not source_name:
                    source_name = "unknown"
                bucket = source_buckets.get(source_name)
                if bucket is None:
                    bucket = {"cost": Decimal(0), "priced_tokens": 0, "unpriced_tokens": 0}
                    source_buckets[source_name] = bucket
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
        if month_totals is not None and month_key in month_totals:
            month_totals[month_key] += row_usd
        if in_trend_window or in_month:
            daily_totals[day] = daily_totals.get(day, _ZERO) + row_usd
        if in_trend_window and recent_source_costs is not None:
            raw_source = record.get("source")
            r_source_name = _clean_text(raw_source, 64) if isinstance(raw_source, str) else ""
            if not r_source_name:
                r_source_name = "unknown"
            recent_14d_cost += row_usd
            recent_source_costs[r_source_name] = recent_source_costs.get(r_source_name, _ZERO) + row_usd
        if in_month:
            raw_source = record.get("source")
            source_name = _clean_text(raw_source, 64) if isinstance(raw_source, str) else ""
            if not source_name:
                source_name = "unknown"
            bucket = source_buckets.get(source_name)
            if bucket is None:
                bucket = {"cost": Decimal(0), "priced_tokens": 0, "unpriced_tokens": 0}
                source_buckets[source_name] = bucket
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
    tool_monthly_usd = dict(cfg.get("tool_monthly_usd") or {}) if configured else {}
    tool_monthly_usd = {name: tool_monthly_usd[name] for name in sorted(tool_monthly_usd)}
    warn_percent = cfg["warn_percent"] if configured else DEFAULT_WARN_PERCENT
    updated_at = cfg["updated_at"] if configured else None

    tool_budgets = _compute_tool_budgets(
        tool_monthly_usd, source_buckets, warn_percent, sources_filter=sources_filter
    )

    projected_cap_day, days_until_cap = _project_cap_hit(
        today, days_in_month, monthly_usd, month_spent_usd, daily_burn_usd
    )
    forecast = _compute_forecast(
        daily_totals,
        today=today,
        month_cost=month_cost,
        monthly_usd=monthly_usd,
        month_spent_usd=month_spent_usd,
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
        or any(row["warn"] or row["over"] for row in tool_budgets)
    )

    report = {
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
        "tool_monthly_usd": tool_monthly_usd,
        "tool_budgets": tool_budgets,
        "warn_percent": warn_percent,
        "warn": warn,
        "daily_burn_usd": daily_burn_usd,
        "projected_month_usd": projected_month_usd,
        "projected_cap_day": projected_cap_day,
        "days_until_cap": days_until_cap,
        "forecast": forecast,
        "by_source": by_source,
        "unpriced_tokens": month_unpriced_tokens,
        "today_unpriced_tokens": today_unpriced_tokens,
        "priced_tokens": month_priced_tokens,
        "today_priced_tokens": today_priced_tokens,
        "updated_at": updated_at,
    }
    if history_seq is not None:
        history, history_summary = _compute_history(
            history_seq,
            month_totals,
            month_unpriced,
            current_month=month_str,
            monthly_usd=monthly_usd,
            warn_percent=warn_percent,
        )
        report["history"] = history
        report["history_summary"] = history_summary
    if suggest_buffer is not None:
        report["suggestion"] = _compute_suggestion(
            month_cost=month_cost,
            days_elapsed=days_elapsed,
            days_in_month=days_in_month,
            source_buckets=source_buckets,
            recent_14d_cost=recent_14d_cost,
            recent_source_costs=recent_source_costs,
            buffer_percent=suggest_buffer,
        )
    if include_forecast:
        report["weekday_forecast"] = compute_weekday_forecast(
            daily_totals,
            today=today,
            monthly_usd=monthly_usd,
            unpriced_tokens=month_unpriced_tokens,
        )
    return report


def format_status(report, lang="en", stream=None):
    """Format a budget status dict for terminal output."""
    if not report.get("configured"):
        lines = [
            _text(lang, "not_configured"),
            _text(lang, "configure_hint"),
        ]
        history_lines = _format_history_lines(
            report.get("history"),
            report.get("history_summary"),
            lang=lang,
            stream=stream,
        )
        if history_lines:
            lines.extend(history_lines)
        suggestion_lines = _format_suggestion_lines(
            report.get("suggestion"),
            lang=lang,
            stream=stream,
        )
        if suggestion_lines:
            lines.extend(suggestion_lines)
        wf_lines = _format_weekday_forecast_lines(
            report.get("weekday_forecast"),
            lang=lang,
            stream=stream,
        )
        if wf_lines:
            lines.extend(wf_lines)
        if history_lines or suggestion_lines or wf_lines:
            raw_unpriced = report.get("unpriced_tokens")
            if not isinstance(raw_unpriced, bool) and isinstance(raw_unpriced, int) and raw_unpriced > 0:
                lines.append(_text(lang, "unpriced_note", tokens=raw_unpriced))
            lines.append(_text(lang, "estimate_note"))
        return "\n".join(lines)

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

    lines.extend(_format_tool_budget_lines(report.get("tool_budgets"), lang=lang))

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
    lines.extend(_format_forecast_lines(report.get("forecast"), lang=lang, sep=sep))
    sources_items = _format_sources_items(report.get("by_source"), sep=sep)
    if sources_items:
        lines.append(_text(lang, "sources_line", items=sources_items))
    if report["warn"]:
        lines.append("  " + _text(lang, "warn_badge", warn_pct=report["warn_percent"]))
    lines.extend(_format_history_lines(
        report.get("history"),
        report.get("history_summary"),
        lang=lang,
        stream=stream,
    ))
    lines.extend(_format_suggestion_lines(
        report.get("suggestion"),
        lang=lang,
        stream=stream,
    ))
    lines.extend(_format_weekday_forecast_lines(
        report.get("weekday_forecast"),
        lang=lang,
        stream=stream,
    ))
    if report["unpriced_tokens"] > 0:
        lines.append(_text(lang, "unpriced_note", tokens=report["unpriced_tokens"]))
    lines.append(_text(lang, "estimate_note"))
    return "\n".join(lines)


def _format_status_history_markdown(history, history_summary, *, lang="en"):
    if not isinstance(history, list) or not history:
        return []
    months_n = len(history)
    if isinstance(history_summary, dict):
        raw_n = history_summary.get("months_requested")
        if not isinstance(raw_n, bool) and isinstance(raw_n, int) and raw_n >= 1:
            months_n = raw_n
    heading_key = "status_md_history_heading_one" if months_n == 1 else "status_md_history_heading"
    lines = [
        "",
        _text(lang, heading_key, months=months_n),
        "",
        _text(lang, "status_md_history_headers"),
        _text(lang, "status_md_history_sep"),
    ]
    for row in history:
        if not isinstance(row, dict):
            continue
        raw_month = str(row.get("month") or "")
        is_cur = bool(row.get("is_current_month"))
        month_cell = _md_cell(f"{raw_month}*" if is_cur else raw_month)

        raw_spend = row.get("spend_usd")
        spend_val = float(raw_spend) if _is_finite_number(raw_spend) else 0.0
        spend_cell = _md_cell(_format_usd(spend_val))

        raw_limit = row.get("limit_usd")
        limit_cell = _md_cell(_format_usd(float(raw_limit), trim_whole=True) if _is_finite_number(raw_limit) else "—")

        raw_pct = row.get("percent")
        pct_cell = _md_cell(f"{float(raw_pct):.1f}%" if _is_finite_number(raw_pct) else "—")

        raw_mom = row.get("mom_delta_pct")
        if _is_finite_number(raw_mom):
            mom_val = float(raw_mom)
            if mom_val == 0.0:
                mom_val = 0.0
            mom_cell = _md_cell(f"{mom_val:+.1f}%")
        else:
            mom_cell = "—"

        raw_u = row.get("unpriced_tokens")
        unpriced_val = (
            raw_u
            if not isinstance(raw_u, bool) and isinstance(raw_u, int) and raw_u >= 0
            else 0
        )
        unpriced_cell = _md_cell(f"{unpriced_val:,}")

        raw_status = row.get("status")
        status_cell = _md_cell(raw_status.upper() if raw_status in ("ok", "warn", "over") else "—")
        lines.append(
            f"| {month_cell} | {spend_cell} | {limit_cell} | {pct_cell} | {mom_cell} | {unpriced_cell} | {status_cell} |"
        )

    if isinstance(history_summary, dict):
        parts = []
        streak = history_summary.get("under_budget_streak_months")
        variance = history_summary.get("net_variance_usd")
        total_spend = history_summary.get("total_spend_usd")
        avg_spend = history_summary.get("avg_monthly_usd")

        if not isinstance(streak, bool) and isinstance(streak, int) and streak >= 0:
            s_key = "history_streak_one" if streak == 1 else "history_streak"
            parts.append(_text(lang, s_key, streak=streak))
        elif _is_finite_number(total_spend):
            parts.append(_text(lang, "history_total", amount=_format_usd(float(total_spend))))

        if _is_finite_number(variance):
            var_val = float(variance)
            if var_val < 0.0:
                amt = "-" + _format_usd(abs(var_val))
                parts.append(_text(lang, "history_variance_over", amount=amt))
            else:
                amt = "+" + _format_usd(0.0 if var_val == 0.0 else var_val)
                parts.append(_text(lang, "history_variance_headroom", amount=amt))

        if _is_finite_number(avg_spend):
            parts.append(_text(lang, "history_avg", amount=_format_usd(float(avg_spend))))

        if parts:
            lines.extend(["", f"- {' · '.join(parts)}"])
    return lines


def format_status_markdown(report, lang="en"):
    """Format a budget status dict as clean GFM Markdown (cp1252-safe in EN, no local paths)."""
    configured = bool(report.get("configured"))
    raw_warn_pct = report.get("warn_percent")
    warn_pct = (
        raw_warn_pct
        if not isinstance(raw_warn_pct, bool) and isinstance(raw_warn_pct, int)
        else DEFAULT_WARN_PERCENT
    )
    month_str = _md_cell(report.get("month") or "")
    today_str = _md_cell(report.get("today") or "")
    raw_days_elapsed = report.get("days_elapsed")
    days_elapsed = (
        raw_days_elapsed
        if not isinstance(raw_days_elapsed, bool) and isinstance(raw_days_elapsed, int)
        else 1
    )
    raw_days_in_month = report.get("days_in_month")
    days_in_month = (
        raw_days_in_month
        if not isinstance(raw_days_in_month, bool) and isinstance(raw_days_in_month, int)
        else 30
    )
    raw_days_left = report.get("days_left")
    days_left = (
        raw_days_left
        if not isinstance(raw_days_left, bool) and isinstance(raw_days_left, int)
        else 0
    )

    raw_month_limit = report.get("monthly_usd")
    month_limit = float(raw_month_limit) if _is_finite_number(raw_month_limit) else None
    raw_month_spent = report.get("month_spent_usd")
    month_spent = float(raw_month_spent) if _is_finite_number(raw_month_spent) else 0.0
    raw_month_pct = report.get("month_percent")
    month_pct = float(raw_month_pct) if _is_finite_number(raw_month_pct) else None

    raw_daily_limit = report.get("daily_usd")
    daily_limit = float(raw_daily_limit) if _is_finite_number(raw_daily_limit) else None
    raw_today_spent = report.get("today_spent_usd")
    today_spent = float(raw_today_spent) if _is_finite_number(raw_today_spent) else 0.0
    raw_daily_pct = report.get("daily_percent")
    daily_pct = float(raw_daily_pct) if _is_finite_number(raw_daily_pct) else None

    if not configured:
        lines = [
            _text(lang, "status_md_unconfigured_title"),
            "",
            _text(lang, "status_md_unconfigured"),
            "",
            _text(lang, "gh_headers"),
            _text(lang, "gh_sep"),
            _text(
                lang,
                "gh_monthly_row",
                month=month_str,
                spent=_md_cell(_format_usd(month_spent)),
                limit="—",
                pct="—",
                status="UNCONFIGURED",
            ),
            _text(
                lang,
                "gh_daily_row",
                day=today_str,
                spent=_md_cell(_format_usd(today_spent)),
                limit="—",
                pct="—",
                status="UNCONFIGURED",
            ),
        ]
    else:
        m_status_code = _budget_row_status(month_limit, month_spent, month_pct, warn_pct)
        m_status = m_status_code.upper() if m_status_code in ("ok", "warn", "over") else "—"
        d_status_code = _budget_row_status(daily_limit, today_spent, daily_pct, warn_pct)
        d_status = d_status_code.upper() if d_status_code in ("ok", "warn", "over") else "—"
        lines = [
            _text(
                lang,
                "status_md_title",
                month=month_str,
                days_elapsed=days_elapsed,
                days_in_month=days_in_month,
                days_left=days_left,
            ),
            "",
            _text(lang, "gh_headers"),
            _text(lang, "gh_sep"),
            _text(
                lang,
                "gh_monthly_row",
                month=month_str,
                spent=_md_cell(_format_usd(month_spent)),
                limit=_md_cell(_format_usd(month_limit, trim_whole=True) if month_limit is not None else "—"),
                pct=_md_cell(f"{month_pct:.1f}%" if month_pct is not None else "—"),
                status=_md_cell(m_status),
            ),
            _text(
                lang,
                "gh_daily_row",
                day=today_str,
                spent=_md_cell(_format_usd(today_spent)),
                limit=_md_cell(_format_usd(daily_limit, trim_whole=True) if daily_limit is not None else "—"),
                pct=_md_cell(f"{daily_pct:.1f}%" if daily_pct is not None else "—"),
                status=_md_cell(d_status),
            ),
        ]
        for row in report.get("tool_budgets") or ():
            if not isinstance(row, dict):
                continue
            t_label = _md_cell(_source_label(str(row.get("source") or "unknown")))
            t_raw_limit = row.get("limit_usd")
            t_limit = _md_cell(_format_usd(float(t_raw_limit), trim_whole=True) if _is_finite_number(t_raw_limit) else "—")
            t_raw_spent = row.get("spent_usd")
            t_spent = _md_cell(_format_usd(float(t_raw_spent) if _is_finite_number(t_raw_spent) else 0.0))
            t_raw_pct = row.get("percent")
            t_pct = _md_cell(f"{float(t_raw_pct):.1f}%" if _is_finite_number(t_raw_pct) else "—")
            t_status = (
                "OVER" if row.get("over")
                else ("WARN" if row.get("warn") else "OK")
            )
            lines.append(_text(
                lang,
                "gh_tool_row",
                label=t_label,
                month=month_str,
                spent=t_spent,
                limit=t_limit,
                pct=t_pct,
                status=_md_cell(t_status),
            ))

        raw_burn = report.get("daily_burn_usd")
        burn_val = float(raw_burn) if _is_finite_number(raw_burn) else 0.0
        raw_proj = report.get("projected_month_usd")
        proj_val = float(raw_proj) if _is_finite_number(raw_proj) else 0.0
        lines.extend([
            "",
            _text(
                lang,
                "gh_pace",
                burn=_md_cell(_format_usd(burn_val)),
                projected=_md_cell(_format_usd(proj_val)),
                days_elapsed=days_elapsed,
                days_in_month=days_in_month,
                days_left=days_left,
            ) + _format_cap_hit_suffix(
                report.get("projected_cap_day"),
                report.get("days_until_cap"),
                lang=lang,
                markdown=True,
            ),
        ])
        lines.extend(_format_forecast_lines(report.get("forecast"), lang=lang, markdown=True))
        sources_items = _format_sources_items(report.get("by_source"), escape_fn=_md_cell)
        if sources_items:
            lines.append(_text(lang, "gh_sources", items=sources_items))
        if report.get("warn"):
            lines.append(_text(lang, "status_md_warn", warn_pct=warn_pct))
        lines.append(_text(lang, "gh_warn_pct", warn_pct=warn_pct))

    lines.extend(_format_status_history_markdown(
        report.get("history"),
        report.get("history_summary"),
        lang=lang,
    ))
    lines.extend(_format_suggestion_markdown(
        report.get("suggestion"),
        lang=lang,
    ))
    lines.extend(_format_weekday_forecast_markdown(
        report.get("weekday_forecast"),
        lang=lang,
    ))

    raw_unpriced = report.get("unpriced_tokens")
    unpriced_tokens = (
        raw_unpriced
        if not isinstance(raw_unpriced, bool) and isinstance(raw_unpriced, int) and raw_unpriced > 0
        else 0
    )
    footer = []
    if unpriced_tokens > 0:
        footer.append(_text(lang, "gh_unpriced", tokens=unpriced_tokens))
    footer.append(_text(lang, "gh_estimate"))
    lines.append("")
    lines.extend(footer)
    return "\n".join(lines)


def format_status_csv(report):
    """Format a budget status dict as RFC 4180 CSV (UTF-8, CRLF, no BOM, formula-safe)."""
    import csv
    buf = io.StringIO(newline="")
    writer = csv.writer(buf, lineterminator="\r\n")
    wf = report.get("weekday_forecast")
    if isinstance(wf, dict):
        writer.writerow(["metric", "value", "method", "month", "as_of", "priced_only"])
        method_cell = _csv_text_cell(wf.get("method") or "linear_fallback")
        month_cell = _csv_text_cell(wf.get("month") or "")
        as_of_cell = _csv_text_cell(wf.get("as_of") or "")
        priced_cell = "true" if wf.get("priced_only", True) else "false"
        metric_keys = (
            "elapsed_weekdays",
            "elapsed_weekend_days",
            "remaining_weekdays",
            "remaining_weekend_days",
            "weekday_spent_usd",
            "weekend_spent_usd",
            "weekday_avg_usd",
            "weekend_avg_usd",
            "month_spent_usd",
            "projected_remaining_usd",
            "projected_month_usd",
            "linear_projected_month_usd",
            "monthly_usd",
            "projected_pct",
            "projected_delta_usd",
            "safe_remaining_weekday_usd",
            "unpriced_tokens",
        )
        for key in metric_keys:
            writer.writerow([
                _csv_text_cell(key),
                _csv_num_cell(wf.get(key)),
                method_cell,
                month_cell,
                as_of_cell,
                priced_cell,
            ])
        return buf.getvalue()

    suggestion = report.get("suggestion")
    if isinstance(suggestion, dict):
        writer.writerow([
            "scope", "observed_usd", "suggested_usd",
            "buffer_percent", "basis", "has_data",
        ])
        raw_buf = suggestion.get("buffer_percent", DEFAULT_SUGGEST_BUFFER_PERCENT)
        buf_cell = (
            str(raw_buf)
            if not isinstance(raw_buf, bool) and isinstance(raw_buf, int)
            else ""
        )
        basis_val = suggestion.get("basis")
        basis_cell = _csv_text_cell(basis_val if isinstance(basis_val, str) and basis_val else "no_spend")
        has_data_cell = "true" if bool(suggestion.get("has_data")) else "false"
        writer.writerow([
            "daily",
            _csv_num_cell(suggestion.get("observed_daily_usd")),
            _csv_num_cell(suggestion.get("daily_usd")),
            buf_cell,
            basis_cell,
            has_data_cell,
        ])
        writer.writerow([
            "monthly",
            _csv_num_cell(suggestion.get("observed_monthly_usd")),
            _csv_num_cell(suggestion.get("monthly_usd")),
            buf_cell,
            basis_cell,
            has_data_cell,
        ])
        tool_map = suggestion.get("tool_monthly_usd")
        if isinstance(tool_map, dict):
            for src in sorted(tool_map):
                writer.writerow([
                    _csv_text_cell(f"tool:{src}"),
                    "",
                    _csv_num_cell(tool_map[src]),
                    buf_cell,
                    basis_cell,
                    has_data_cell,
                ])
        return buf.getvalue()

    if "history" in report and isinstance(report.get("history"), list):
        writer.writerow([
            "month", "spend_usd", "limit_usd", "percent",
            "status", "mom_delta_pct", "unpriced_tokens", "is_current_month",
        ])
        for row in report["history"]:
            if not isinstance(row, dict):
                continue
            status_val = row.get("status")
            clean_status = status_val if isinstance(status_val, str) and status_val else "unconfigured"
            raw_u = row.get("unpriced_tokens")
            unpriced_cell = (
                str(raw_u)
                if not isinstance(raw_u, bool) and isinstance(raw_u, int) and raw_u >= 0
                else ""
            )
            writer.writerow([
                _csv_text_cell(row.get("month") or ""),
                _csv_num_cell(row.get("spend_usd")),
                _csv_num_cell(row.get("limit_usd")),
                _csv_num_cell(row.get("percent")),
                _csv_text_cell(clean_status),
                _csv_num_cell(row.get("mom_delta_pct")),
                unpriced_cell,
                "true" if bool(row.get("is_current_month")) else "false",
            ])
        return buf.getvalue()

    writer.writerow(["scope", "period", "spend_usd", "limit_usd", "percent", "status"])
    raw_warn_pct = report.get("warn_percent")
    warn_pct = (
        raw_warn_pct
        if not isinstance(raw_warn_pct, bool) and isinstance(raw_warn_pct, int)
        else DEFAULT_WARN_PERCENT
    )
    month_str = report.get("month") or ""
    today_str = report.get("today") or ""
    configured = bool(report.get("configured"))

    if configured:
        monthly_status = _budget_row_status(
            report.get("monthly_usd"),
            report.get("month_spent_usd"),
            report.get("month_percent"),
            warn_pct,
        )
        daily_status = _budget_row_status(
            report.get("daily_usd"),
            report.get("today_spent_usd"),
            report.get("daily_percent"),
            warn_pct,
        )
    else:
        monthly_status = "unconfigured"
        daily_status = "unconfigured"

    writer.writerow([
        "monthly",
        _csv_text_cell(month_str),
        _csv_num_cell(report.get("month_spent_usd")),
        _csv_num_cell(report.get("monthly_usd")),
        _csv_num_cell(report.get("month_percent")),
        _csv_text_cell(monthly_status),
    ])
    writer.writerow([
        "daily",
        _csv_text_cell(today_str),
        _csv_num_cell(report.get("today_spent_usd")),
        _csv_num_cell(report.get("daily_usd")),
        _csv_num_cell(report.get("daily_percent")),
        _csv_text_cell(daily_status),
    ])
    for row in report.get("tool_budgets") or ():
        if not isinstance(row, dict):
            continue
        src = str(row.get("source") or "unknown")
        t_status = (
            "over" if row.get("over")
            else ("warn" if row.get("warn") else _budget_row_status(
                row.get("limit_usd"), row.get("spent_usd"), row.get("percent"), warn_pct
            ))
        )
        writer.writerow([
            _csv_text_cell(f"tool:{src}"),
            _csv_text_cell(month_str),
            _csv_num_cell(row.get("spent_usd")),
            _csv_num_cell(row.get("limit_usd")),
            _csv_num_cell(row.get("percent")),
            _csv_text_cell(t_status),
        ])
    return buf.getvalue()


def resolve_effective_budget(
    saved_cfg,
    *,
    monthly_usd=None,
    daily_usd=None,
    warn_percent=None,
    tool_monthly_usd=None,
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
    clean_tool_overrides = {}
    if tool_monthly_usd:
        clean_tool_overrides = {
            name: tool_monthly_usd[name] for name in sorted(tool_monthly_usd)
        }
        overrides["tool_monthly_usd"] = dict(clean_tool_overrides)

    if demo:
        base_monthly = _DEMO_MONTHLY_USD
        base_daily = _DEMO_DAILY_USD
        base_warn = _DEMO_WARN_PERCENT
        base_tools = {}
    elif saved_cfg is not None:
        base_monthly = saved_cfg["monthly_usd"]
        base_daily = saved_cfg["daily_usd"]
        base_warn = saved_cfg["warn_percent"]
        base_tools = dict(saved_cfg.get("tool_monthly_usd") or {})
    else:
        base_monthly = None
        base_daily = None
        base_warn = DEFAULT_WARN_PERCENT
        base_tools = {}

    next_monthly = base_monthly if monthly_usd is None else monthly_usd
    next_daily = base_daily if daily_usd is None else daily_usd
    next_warn = base_warn if warn_percent is None else warn_percent
    next_tools = dict(base_tools)
    next_tools.update(clean_tool_overrides)
    next_tools = {name: next_tools[name] for name in sorted(next_tools)}
    if next_monthly is None and next_daily is None and not next_tools:
        return None, overrides
    effective = {
        "schema": BUDGET_SCHEMA,
        "monthly_usd": next_monthly,
        "daily_usd": next_daily,
        "warn_percent": next_warn,
        "updated_at": None if demo else (saved_cfg["updated_at"] if saved_cfg else None),
    }
    if next_tools:
        effective["tool_monthly_usd"] = next_tools
    return effective, overrides


def build_demo_status(*, today, tz_name=None, budget_cfg=None, sources_filter=None,
                      history_months=None, suggest_buffer=None,
                      include_forecast=False):
    """Build a deterministic offline demo spend status without reading logs or cache."""
    if suggest_buffer is not None:
        suggest_buffer = _validate_buffer_percent(suggest_buffer)
    month_str = today.strftime("%Y-%m")
    today_str = today.isoformat()
    days_in_month = _days_in_month(today.year, today.month)
    days_elapsed = max(1, today.day)
    days_left = max(0, days_in_month - today.day)

    month_spent_usd = _DEMO_MONTH_SPENT_USD
    today_spent_usd = _DEMO_TODAY_SPENT_USD
    daily_burn_usd = round(month_spent_usd / days_elapsed, 6)
    projected_month_usd = round(month_spent_usd / days_elapsed * days_in_month, 6)

    configured = budget_cfg is not None
    monthly_usd = budget_cfg["monthly_usd"] if configured else None
    daily_usd = budget_cfg["daily_usd"] if configured else None
    tool_monthly_usd = dict(budget_cfg.get("tool_monthly_usd") or {}) if configured else {}
    tool_monthly_usd = {name: tool_monthly_usd[name] for name in sorted(tool_monthly_usd)}
    warn_percent = budget_cfg["warn_percent"] if configured else _DEMO_WARN_PERCENT
    projected_cap_day, days_until_cap = _project_cap_hit(
        today, days_in_month, monthly_usd, month_spent_usd, daily_burn_usd
    )
    demo_total = Decimal(str(month_spent_usd))
    demo_daily_totals = _build_demo_daily_totals(today)
    forecast = _compute_forecast(
        demo_daily_totals,
        today=today,
        month_cost=demo_total,
        monthly_usd=monthly_usd,
        month_spent_usd=month_spent_usd,
    )
    demo_buckets = {
        row["source"]: {
            "cost": Decimal(str(row["spent_usd"])),
            "priced_tokens": row["priced_tokens"],
            "unpriced_tokens": row["unpriced_tokens"],
        }
        for row in _DEMO_BY_SOURCE
    }
    tool_budgets = _compute_tool_budgets(
        tool_monthly_usd, demo_buckets, warn_percent, sources_filter=sources_filter
    )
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
        or any(row["warn"] or row["over"] for row in tool_budgets)
    )

    report = {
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
        "tool_monthly_usd": tool_monthly_usd,
        "tool_budgets": tool_budgets,
        "warn_percent": warn_percent,
        "warn": warn,
        "daily_burn_usd": daily_burn_usd,
        "projected_month_usd": projected_month_usd,
        "projected_cap_day": projected_cap_day,
        "days_until_cap": days_until_cap,
        "forecast": forecast,
        "by_source": by_source,
        "unpriced_tokens": _DEMO_MONTH_UNPRICED_TOKENS,
        "today_unpriced_tokens": _DEMO_TODAY_UNPRICED_TOKENS,
        "priced_tokens": _DEMO_MONTH_PRICED_TOKENS,
        "today_priced_tokens": _DEMO_TODAY_PRICED_TOKENS,
        "updated_at": None,
    }
    if history_months is not None:
        history, history_summary = _build_demo_history(
            today,
            history_months,
            monthly_usd=monthly_usd,
            warn_percent=warn_percent,
            sources_filter=sources_filter,
        )
        report["history"] = history
        report["history_summary"] = history_summary
    if suggest_buffer is not None:
        if sources_filter is None:
            suggest_buckets = demo_buckets
            suggest_month_cost = demo_total
        else:
            allowed_src = set(sources_filter)
            suggest_buckets = {
                src: bucket for src, bucket in demo_buckets.items() if src in allowed_src
            }
            suggest_month_cost = sum(
                (bucket["cost"] for bucket in suggest_buckets.values()),
                _ZERO,
            )
        report["suggestion"] = _compute_suggestion(
            month_cost=suggest_month_cost,
            days_elapsed=days_elapsed,
            days_in_month=days_in_month,
            source_buckets=suggest_buckets,
            buffer_percent=suggest_buffer,
        )
    if include_forecast:
        report["weekday_forecast"] = compute_weekday_forecast(
            demo_daily_totals,
            today=today,
            monthly_usd=monthly_usd,
            unpriced_tokens=_DEMO_MONTH_UNPRICED_TOKENS,
        )
    return report


def _forecast_nonneg_decimal(value):
    """Return a finite non-negative Decimal for forecast gate checks, or None."""
    if isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        if not value.is_finite() or value < _ZERO:
            return None
        return _ZERO if value == _ZERO else value
    if isinstance(value, (int, float)):
        num = float(value)
        if not math.isfinite(num) or num < 0.0:
            return None
        return _ZERO if num == 0.0 else Decimal(str(value))
    return None


def _sanitize_forecast_copy(raw_wf):
    """Return a shallow copy of weekday_forecast with non-finite floats -> None and -0.0 -> 0.0."""
    if not isinstance(raw_wf, dict):
        return None
    cleaned = {}
    for key, val in raw_wf.items():
        if isinstance(val, float):
            if not math.isfinite(val):
                cleaned[key] = None
            elif val == 0.0:
                cleaned[key] = 0.0
            else:
                cleaned[key] = val
        else:
            cleaned[key] = val
    return cleaned


def _forecast_projected_pct_decimal(wf, proj_dec, limit_dec):
    """Read projected_pct/projected_percent from wf or compute Decimal ratio."""
    raw_pct = wf.get("projected_pct")
    if raw_pct is None:
        raw_pct = wf.get("projected_percent")
    pct_dec = _forecast_nonneg_decimal(raw_pct)
    if pct_dec is None and limit_dec is not None and limit_dec > _ZERO:
        pct_dec = (proj_dec / limit_dec) * Decimal(100)
    return pct_dec


def compute_check(
    status_report,
    *,
    fail_on="over",
    allow_unconfigured=False,
    demo=False,
    ephemeral_overrides=None,
    forecast_gate=False,
):
    """Evaluate a privacy-safe spend gate verdict from a status dict.

    Boundary semantics:
    - ``over`` triggers inclusively when ``spent >= limit`` for monthly or daily.
    - ``warn`` triggers inclusively when ``percent >= warn_percent`` (consistent
      with ``compute_status``) and the corresponding scope is not already ``over``.
    - When ``forecast_gate=True`` and ``monthly_usd`` is configured, a valid
      ``weekday_forecast.projected_month_usd`` escalates to ``forecast_over``
      (``EXIT_OVER``) when ``>= monthly_usd`` or ``forecast_warn`` when projected
      utilization ``>= warn_percent`` (skipped when ``monthly_over`` already fired).
    """
    configured = bool(status_report.get("configured"))
    monthly_usd = status_report.get("monthly_usd")
    daily_usd = status_report.get("daily_usd")
    tool_monthly_usd = dict(status_report.get("tool_monthly_usd") or {})
    tool_monthly_usd = {name: tool_monthly_usd[name] for name in sorted(tool_monthly_usd)}
    tool_budgets = list(status_report.get("tool_budgets") or ())
    warn_percent = status_report.get("warn_percent", DEFAULT_WARN_PERCENT)
    month_spent_usd = status_report.get("month_spent_usd", 0.0)
    today_spent_usd = status_report.get("today_spent_usd", 0.0)
    month_percent = status_report.get("month_percent")
    daily_percent = status_report.get("daily_percent")
    wf_copy = _sanitize_forecast_copy(status_report.get("weekday_forecast")) if forecast_gate else None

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

        tool_over_any = False
        tool_warn_any = False
        for row in tool_budgets:
            src = row["source"]
            t_limit = row.get("limit_usd")
            t_spent = row.get("spent_usd", 0.0)
            t_pct = row.get("percent")
            t_over = bool(row.get("over") or (t_limit is not None and t_spent >= t_limit))
            t_warn = bool(
                not t_over
                and (row.get("warn") or (t_pct is not None and t_pct >= warn_percent))
            )
            if t_over:
                reasons.append(f"tool_over:{src}")
                tool_over_any = True
            elif t_warn:
                reasons.append(f"tool_warn:{src}")
                tool_warn_any = True

        forecast_over = False
        forecast_warn = False
        if forecast_gate and not monthly_over and wf_copy is not None:
            monthly_dec = _forecast_nonneg_decimal(monthly_usd)
            proj_dec = _forecast_nonneg_decimal(wf_copy.get("projected_month_usd"))
            if monthly_dec is not None and monthly_dec > _ZERO and proj_dec is not None:
                if proj_dec >= monthly_dec:
                    forecast_over = True
                    reasons.append("forecast_over")
                else:
                    warn_dec = _forecast_nonneg_decimal(warn_percent)
                    pct_dec = _forecast_projected_pct_decimal(wf_copy, proj_dec, monthly_dec)
                    if warn_dec is not None and pct_dec is not None and pct_dec >= warn_dec:
                        forecast_warn = True
                        reasons.append("forecast_warn")

        if monthly_over or daily_over or tool_over_any or forecast_over:
            status = "over"
            exit_code = EXIT_OVER
        elif monthly_warn or daily_warn or tool_warn_any or forecast_warn:
            status = "warn"
            exit_code = EXIT_WARN if fail_on == "warn" else EXIT_OK
        else:
            status = "ok"
            exit_code = EXIT_OK

    result = {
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
            "tool_monthly_usd": tool_monthly_usd,
        },
        "tool_monthly_usd": tool_monthly_usd,
        "tool_budgets": tool_budgets,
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
        "forecast": (
            dict(status_report["forecast"])
            if isinstance(status_report.get("forecast"), dict)
            else None
        ),
        "by_source": list(status_report.get("by_source") or ()),
        "unpriced_tokens": status_report.get("unpriced_tokens", 0),
        "today_unpriced_tokens": status_report.get("today_unpriced_tokens", 0),
        "priced_tokens": status_report.get("priced_tokens", 0),
        "today_priced_tokens": status_report.get("today_priced_tokens", 0),
        "demo": bool(demo),
        "ephemeral_overrides": dict(ephemeral_overrides or {}),
    }
    if forecast_gate:
        result["forecast_gate"] = True
        result["weekday_forecast"] = wf_copy
    return result


def _scope_badge(reasons, limit, over_code, warn_code):
    if limit is None:
        return "—"
    if over_code in reasons:
        return "OVER"
    if warn_code in reasons:
        return "WARN"
    return "OK"


def _format_check_forecast_gate_line(result, *, lang="en", sep=";", markdown=False, template_key="check_wf_line"):
    """Render one restrained summary line for ``budget check --forecast``."""
    if not result.get("forecast_gate"):
        return None
    wf = result.get("weekday_forecast")
    if not isinstance(wf, dict):
        return None
    proj_dec = _forecast_nonneg_decimal(wf.get("projected_month_usd"))
    if proj_dec is None:
        return None
    method_key = (
        "check_wf_method_weekday_weekend"
        if wf.get("method") == "weekday_weekend"
        else "check_wf_method_linear_fallback"
    )
    fmt_cell = _md_cell if markdown else (lambda s: s)
    projected_str = fmt_cell(_format_usd(float(proj_dec)))

    raw_limit = wf.get("monthly_usd")
    if raw_limit is None and isinstance(result.get("limits"), dict):
        raw_limit = result["limits"].get("monthly_usd")
    limit_dec = _forecast_nonneg_decimal(raw_limit)
    budget_part = ""
    if limit_dec is not None and limit_dec > _ZERO:
        pct_dec = _forecast_projected_pct_decimal(wf, proj_dec, limit_dec)
        if pct_dec is not None:
            budget_part = _text(
                lang,
                "check_wf_budget_part",
                pct=fmt_cell(f"{float(pct_dec):.1f}"),
                limit=fmt_cell(_format_usd(float(limit_dec), trim_whole=True)),
            )

    wd_dec = _forecast_nonneg_decimal(wf.get("weekday_avg_usd"))
    we_dec = _forecast_nonneg_decimal(wf.get("weekend_avg_usd"))
    sep_token = f" {sep}" if sep in ("·", "|") else sep
    if wd_dec is not None and we_dec is not None:
        split_part = _text(
            lang,
            "check_wf_split_part",
            sep=sep_token,
            wd_avg=fmt_cell(_format_usd(float(wd_dec))),
            we_avg=fmt_cell(_format_usd(float(we_dec))),
        )
    elif wd_dec is not None:
        split_part = _text(
            lang,
            "check_wf_split_wd_only",
            sep=sep_token,
            wd_avg=fmt_cell(_format_usd(float(wd_dec))),
        )
    elif we_dec is not None:
        split_part = _text(
            lang,
            "check_wf_split_we_only",
            sep=sep_token,
            we_avg=fmt_cell(_format_usd(float(we_dec))),
        )
    else:
        split_part = ""

    return _text(
        lang,
        template_key,
        method=_text(lang, method_key),
        projected=projected_str,
        budget_part=budget_part,
        split_part=split_part,
    )


def format_check_term(result, lang="en", stream=None):
    """Format a ``budget check`` verdict for terminal output (never leaks paths)."""
    status = result["status"]
    verdict = _text(lang, f"check_verdict_{status}")
    demo_tag = _text(lang, "check_demo_tag") if result.get("demo") else ""
    sep = _stream_separator(stream)
    if status == "unconfigured":
        lines = [
            _text(lang, "check_unconfigured_heading", verdict=verdict, demo_tag=demo_tag),
            _text(lang, "check_unconfigured_hint"),
        ]
        wf_line = _format_check_forecast_gate_line(
            result, lang=lang, sep=sep, markdown=False, template_key="check_wf_line"
        )
        if wf_line is not None:
            lines.append(wf_line)
        lines.append(_text(lang, "check_policy", fail_on=result["fail_on"], exit_code=result["exit_code"]))
        return "\n".join(lines)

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

    lines.extend(_format_tool_budget_lines(result.get("tool_budgets"), lang=lang))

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
    lines.extend(_format_forecast_lines(result.get("forecast"), lang=lang, sep=sep))
    wf_line = _format_check_forecast_gate_line(
        result, lang=lang, sep=sep, markdown=False, template_key="check_wf_line"
    )
    if wf_line is not None:
        lines.append(wf_line)
    sources_items = _format_sources_items(result.get("by_source"), sep=sep)
    if sources_items:
        lines.append(_text(lang, "sources_line", items=sources_items))
    lines.append(_text(lang, "check_policy", fail_on=result["fail_on"], exit_code=result["exit_code"]))
    if result["reasons"]:
        sep = "；" if lang == "zh" else "; "
        human_reasons = sep.join(_format_reason_text(code, lang) for code in result["reasons"])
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
        lines = [
            title,
            "",
            _text(lang, "gh_unconfigured"),
            "",
        ]
        wf_line = _format_check_forecast_gate_line(
            result, lang=lang, sep=";", markdown=True, template_key="gh_wf_line"
        )
        if wf_line is not None:
            lines.append(wf_line)
        lines.append(_text(lang, "gh_policy", fail_on=result["fail_on"], exit_code=result["exit_code"]))
        return "\n".join(lines)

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
    ]
    for row in result.get("tool_budgets") or ():
        t_label = _escape_md(_source_label(str(row.get("source") or "unknown")))
        t_limit = _format_usd(row.get("limit_usd"), trim_whole=True)
        t_spent = _format_usd(row.get("spent_usd"))
        t_pct = f"{row['percent']:.1f}%" if row.get("percent") is not None else "—"
        t_status = "OVER" if row.get("over") else ("WARN" if row.get("warn") else "OK")
        lines.append(_text(
            lang,
            "gh_tool_row",
            label=t_label,
            month=result["month"],
            spent=t_spent,
            limit=t_limit,
            pct=t_pct,
            status=t_status,
        ))
    lines.extend([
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
    ])
    lines.extend(_format_forecast_lines(result.get("forecast"), lang=lang, markdown=True))
    wf_line = _format_check_forecast_gate_line(
        result, lang=lang, sep=";", markdown=True, template_key="gh_wf_line"
    )
    if wf_line is not None:
        lines.append(wf_line)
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


def _md_check_scope_badge(reasons, limit, over_code, warn_code, *, dash="-"):
    if not _is_finite_number(limit) or float(limit) <= 0.0:
        return dash
    if over_code in reasons:
        return "EXCEEDED"
    if warn_code in reasons:
        return "WARN"
    return "PASS"


def format_check_markdown(result, lang="en"):
    """Format a ``budget check`` verdict as a restrained GFM card (EN pure ASCII, table-safe)."""
    status = str(result.get("status") or "unconfigured")
    verdict_map = {
        "ok": "PASS",
        "warn": "WARN",
        "over": "EXCEEDED",
        "unconfigured": "UNCONFIGURED",
    }
    verdict = verdict_map.get(status, "UNCONFIGURED")
    demo_tag = _text(lang, "check_md_demo_tag") if result.get("demo") else ""
    title = _text(lang, "check_md_title", verdict=verdict, demo_tag=demo_tag)
    fail_on = _safe_md_inline_code(result.get("fail_on") or "over")
    raw_exit = result.get("exit_code")
    exit_code = raw_exit if not isinstance(raw_exit, bool) and isinstance(raw_exit, int) else 0
    if status == "unconfigured":
        lines = [
            title,
            "",
            _text(lang, "check_md_unconfigured"),
            "",
        ]
        wf_line = _format_check_forecast_gate_line(
            result, lang=lang, sep=";", markdown=True, template_key="check_md_wf_line"
        )
        if wf_line is not None:
            lines.append(wf_line)
        lines.append(_text(lang, "check_md_policy", fail_on=fail_on, exit_code=exit_code))
        return "\n".join(lines)

    dash = "-" if lang != "zh" else "—"
    limits = result.get("limits") if isinstance(result.get("limits"), dict) else {}
    spend = result.get("spend") if isinstance(result.get("spend"), dict) else {}
    raw_reasons = result.get("reasons")
    reasons = [str(code) for code in raw_reasons] if isinstance(raw_reasons, list) else []
    month_str = _md_cell(result.get("month") or "")
    today_str = _md_cell(result.get("today") or "")

    raw_warn = limits.get("warn_percent")
    warn_pct = (
        raw_warn
        if not isinstance(raw_warn, bool) and isinstance(raw_warn, int)
        else DEFAULT_WARN_PERCENT
    )
    raw_days_elapsed = result.get("days_elapsed")
    days_elapsed = (
        raw_days_elapsed
        if not isinstance(raw_days_elapsed, bool) and isinstance(raw_days_elapsed, int)
        else 1
    )
    raw_days_in_month = result.get("days_in_month")
    days_in_month = (
        raw_days_in_month
        if not isinstance(raw_days_in_month, bool) and isinstance(raw_days_in_month, int)
        else 30
    )
    raw_days_left = result.get("days_left")
    days_left = (
        raw_days_left
        if not isinstance(raw_days_left, bool) and isinstance(raw_days_left, int)
        else 0
    )

    m_limit_val = float(limits["monthly_usd"]) if _is_finite_number(limits.get("monthly_usd")) else None
    m_spent_val = float(spend["month_usd"]) if _is_finite_number(spend.get("month_usd")) else 0.0
    m_pct_val = float(spend["month_percent"]) if _is_finite_number(spend.get("month_percent")) else None
    m_limit = _md_cell(_format_usd(m_limit_val, trim_whole=True)) if m_limit_val is not None else dash
    m_pct = _md_cell(f"{m_pct_val:.1f}%") if m_pct_val is not None else dash
    m_status = _md_check_scope_badge(reasons, m_limit_val, "monthly_over", "monthly_warn", dash=dash)

    d_limit_val = float(limits["daily_usd"]) if _is_finite_number(limits.get("daily_usd")) else None
    d_spent_val = float(spend["today_usd"]) if _is_finite_number(spend.get("today_usd")) else 0.0
    d_pct_val = float(spend["daily_percent"]) if _is_finite_number(spend.get("daily_percent")) else None
    d_limit = _md_cell(_format_usd(d_limit_val, trim_whole=True)) if d_limit_val is not None else dash
    d_pct = _md_cell(f"{d_pct_val:.1f}%") if d_pct_val is not None else dash
    d_status = _md_check_scope_badge(reasons, d_limit_val, "daily_over", "daily_warn", dash=dash)

    lines = [
        title,
        "",
        _text(lang, "check_md_headers"),
        _text(lang, "check_md_sep"),
        _text(
            lang,
            "check_md_monthly_row",
            month=month_str,
            spent=_md_cell(_format_usd(m_spent_val)),
            limit=m_limit,
            pct=m_pct,
            status=_md_cell(m_status),
        ),
        _text(
            lang,
            "check_md_daily_row",
            day=today_str,
            spent=_md_cell(_format_usd(d_spent_val)),
            limit=d_limit,
            pct=d_pct,
            status=_md_cell(d_status),
        ),
    ]
    for row in result.get("tool_budgets") or ():
        if not isinstance(row, dict):
            continue
        t_label = _md_cell(_source_label(str(row.get("source") or "unknown")))
        t_raw_limit = row.get("limit_usd")
        t_limit = (
            _md_cell(_format_usd(float(t_raw_limit), trim_whole=True))
            if _is_finite_number(t_raw_limit)
            else dash
        )
        t_spent_val = float(row["spent_usd"]) if _is_finite_number(row.get("spent_usd")) else 0.0
        t_spent = _md_cell(_format_usd(t_spent_val))
        t_pct = _md_cell(f"{float(row['percent']):.1f}%") if _is_finite_number(row.get("percent")) else dash
        t_code = (
            "over" if row.get("over")
            else ("warn" if row.get("warn") else _budget_row_status(
                row.get("limit_usd"), row.get("spent_usd"), row.get("percent"), warn_pct
            ))
        )
        t_status = {"over": "EXCEEDED", "warn": "WARN", "ok": "PASS"}.get(t_code, dash)
        lines.append(_text(
            lang,
            "check_md_tool_row",
            label=t_label,
            month=month_str,
            spent=t_spent,
            limit=t_limit,
            pct=t_pct,
            status=_md_cell(t_status),
        ))

    burn_val = float(spend["daily_burn_usd"]) if _is_finite_number(spend.get("daily_burn_usd")) else 0.0
    proj_val = (
        float(result["projected_month_usd"])
        if _is_finite_number(result.get("projected_month_usd"))
        else 0.0
    )
    cap_suffix = ""
    raw_cap_day = result.get("projected_cap_day")
    raw_days_cap = result.get("days_until_cap")
    if (
        isinstance(raw_cap_day, str)
        and raw_cap_day.strip()
        and not isinstance(raw_days_cap, bool)
        and isinstance(raw_days_cap, int)
    ):
        if raw_days_cap == 0:
            cap_suffix = _text(lang, "check_md_cap_hit_reached")
        else:
            cap_suffix = _text(
                lang,
                "check_md_cap_hit_date",
                day=_md_cell(raw_cap_day),
                days=raw_days_cap,
            )
    lines.extend([
        "",
        _text(
            lang,
            "check_md_pace",
            burn=_md_cell(_format_usd(burn_val)),
            projected=_md_cell(_format_usd(proj_val)),
            days_elapsed=days_elapsed,
            days_in_month=days_in_month,
            days_left=days_left,
        ) + cap_suffix,
    ])
    forecast_lines = _format_forecast_lines(result.get("forecast"), lang=lang, sep="|", markdown=True)
    for fc_line in forecast_lines:
        lines.append(fc_line.replace(" | ", "; "))
    wf_line = _format_check_forecast_gate_line(
        result, lang=lang, sep=";", markdown=True, template_key="check_md_wf_line"
    )
    if wf_line is not None:
        lines.append(wf_line)
    source_parts = []
    for row in (result.get("by_source") or ()):
        if not isinstance(row, dict):
            continue
        if not _is_finite_number(row.get("spent_usd")) or float(row["spent_usd"]) <= 0.0:
            continue
        label = _md_cell(_source_label(str(row.get("source") or "unknown")))
        spent_str = _md_cell(_format_usd(float(row["spent_usd"])))
        raw_share = row.get("share_pct")
        share_val = float(raw_share) if _is_finite_number(raw_share) else 0.0
        source_parts.append(f"{label} {spent_str} ({share_val:.1f}%)")
        if len(source_parts) >= _TOP_SOURCES_DISPLAY_LIMIT:
            break
    if source_parts:
        lines.append(_text(lang, "check_md_sources", items=", ".join(source_parts)))
    lines.append(_text(lang, "check_md_policy", fail_on=fail_on, exit_code=exit_code))
    if reasons:
        codes = ", ".join(f"`{_safe_md_inline_code(code)}`" for code in reasons)
        lines.append(_text(lang, "check_md_triggers", codes=codes))
    lines.append(_text(lang, "check_md_warn_pct", warn_pct=warn_pct))
    raw_unpriced = result.get("unpriced_tokens")
    unpriced_tokens = (
        raw_unpriced
        if not isinstance(raw_unpriced, bool) and isinstance(raw_unpriced, int) and raw_unpriced > 0
        else 0
    )
    if unpriced_tokens > 0:
        lines.append(_text(lang, "check_md_unpriced", tokens=unpriced_tokens))
    lines.append(_text(lang, "check_md_estimate"))
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# CLI parsing and dispatch
# ---------------------------------------------------------------------------

def _parse_tool_limit_specs(specs, lang, parser):
    """Parse repeatable ``SOURCE=USD`` strings strictly (canonical source, ASCII finite >0)."""
    from . import sources as source_registry

    if not specs:
        return {}
    choices = ", ".join(sorted(source_registry.NAMES))
    parsed = {}
    for raw in specs:
        if not isinstance(raw, str) or "=" not in raw:
            parser.error(_text(lang, "err_tool_format", value=raw))
        src_name, usd_raw = raw.split("=", 1)
        if src_name not in source_registry.NAMES:
            parser.error(_text(lang, "err_tool_source", source=src_name, choices=choices))
        if not _ASCII_POSITIVE_USD_RE.match(usd_raw):
            parser.error(_text(
                lang, "err_tool_amount", amount=usd_raw, source=src_name,
                max_usd=f"{int(MAX_BUDGET_USD):,}",
            ))
        try:
            num = float(usd_raw)
        except ValueError:
            num = None
        if num is None or not math.isfinite(num) or num <= 0.0 or num > MAX_BUDGET_USD:
            parser.error(_text(
                lang, "err_tool_amount", amount=usd_raw, source=src_name,
                max_usd=f"{int(MAX_BUDGET_USD):,}",
            ))
        parsed[src_name] = num
    return {name: parsed[name] for name in sorted(parsed)}


def _parse_clear_tool_specs(specs, lang, parser):
    """Validate repeatable ``--clear-tool SOURCE`` names strictly."""
    from . import sources as source_registry

    if not specs:
        return []
    choices = ", ".join(sorted(source_registry.NAMES))
    cleaned = []
    for raw in specs:
        if not isinstance(raw, str) or raw not in source_registry.NAMES:
            parser.error(_text(lang, "err_tool_source", source=raw, choices=choices))
        if raw not in cleaned:
            cleaned.append(raw)
    return cleaned


def _parse_positive_usd_arg(value):
    import argparse

    try:
        num = float(value)
    except ValueError:
        num = None
    if num is None or not math.isfinite(num) or num <= 0.0 or num > MAX_BUDGET_USD:
        raise argparse.ArgumentTypeError(f"expected a finite positive USD amount (got {value!r})")
    return num


def _parse_buffer_percent_value(raw_list, suggest_enabled, lang, parser):
    """Validate ``--buffer PCT`` strictly (requires ``--suggest``, no repeats, ASCII int 0..100)."""
    if not raw_list:
        return DEFAULT_SUGGEST_BUFFER_PERCENT if suggest_enabled else None
    if len(raw_list) > 1:
        parser.error(_text(lang, "err_buffer_duplicate"))
    if not suggest_enabled:
        parser.error(_text(lang, "err_buffer_requires_suggest"))
    raw = raw_list[0]
    if isinstance(raw, int) and not isinstance(raw, bool):
        if 0 <= raw <= MAX_SUGGEST_BUFFER_PERCENT:
            return raw
        parser.error(_text(lang, "err_buffer_percent", value=raw, max_pct=MAX_SUGGEST_BUFFER_PERCENT))
    if not isinstance(raw, str) or not _ASCII_UINT_RE.match(raw):
        parser.error(_text(lang, "err_buffer_percent", value=raw, max_pct=MAX_SUGGEST_BUFFER_PERCENT))
    num = int(raw)
    if not (0 <= num <= MAX_SUGGEST_BUFFER_PERCENT):
        parser.error(_text(lang, "err_buffer_percent", value=raw, max_pct=MAX_SUGGEST_BUFFER_PERCENT))
    return num


def _parse_history_months_value(raw, lang, parser):
    """Validate ``--history [MONTHS]`` strictly as an ASCII integer in 1..12."""
    if raw is None:
        return None
    if isinstance(raw, int) and not isinstance(raw, bool):
        if 1 <= raw <= MAX_HISTORY_MONTHS:
            return raw
        parser.error(_text(lang, "err_history_months", value=raw, max_months=MAX_HISTORY_MONTHS))
    if not isinstance(raw, str) or not _ASCII_UINT_RE.match(raw):
        parser.error(_text(lang, "err_history_months", value=raw, max_months=MAX_HISTORY_MONTHS))
    num = int(raw)
    if not (1 <= num <= MAX_HISTORY_MONTHS):
        parser.error(_text(lang, "err_history_months", value=raw, max_months=MAX_HISTORY_MONTHS))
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


def _parse_check_format(raw_list, lang, parser):
    """Validate optional ``--format`` on ``budget check`` (reject duplicates & invalid values)."""
    if not raw_list:
        return None
    if len(raw_list) > 1:
        parser.error(_text(lang, "err_format_duplicate"))
    raw = raw_list[0]
    if raw not in _CHECK_FORMATS:
        safe_val = (
            str(raw)
            .replace("\u0085", "\\u0085")
            .replace("\u2028", "\\u2028")
            .replace("\u2029", "\\u2029")
        )
        parser.error(_text(
            lang, "err_format_invalid", value=safe_val, choices=", ".join(_CHECK_FORMATS),
        ))
    return raw


def _terminal_width(default=80):
    cols_env = os.environ.get("COLUMNS")
    if cols_env:
        try:
            cols = int(cols_env)
            if cols > 0:
                return cols
        except ValueError:
            pass
    for stream in (sys.__stdout__, sys.stdout):
        if stream is None:
            continue
        try:
            cols = os.get_terminal_size(stream.fileno()).columns
            if cols > 0:
                return cols
        except (AttributeError, OSError, ValueError):
            continue
    return default


def build_parser(lang="en"):
    import argparse
    from . import sources as source_registry
    from .cli import parser_class

    class _FastRawDescriptionHelpFormatter(argparse.RawDescriptionHelpFormatter):
        def __init__(self, prog, indent_increment=2, max_help_position=24, width=None):
            if width is None:
                width = _terminal_width() - 2
            super().__init__(
                prog,
                indent_increment=indent_increment,
                max_help_position=max_help_position,
                width=width,
            )

    formatter_cls = _FastRawDescriptionHelpFormatter
    text = lambda key: _help(lang, key)  # noqa: E731
    parser = parser_class(lang)(
        prog="tokens budget",
        description=text("description"),
        epilog=text("ex_budget"),
        add_help=False,
        formatter_class=formatter_cls,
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
        formatter_class=formatter_cls,
    )
    p_status.add_argument("--source", action="append",
                          choices=sorted(source_registry.NAMES) + ["auto"],
                          help=text("source"))
    p_status.add_argument("--timezone", metavar="ZONE", help=text("timezone"))
    p_status.add_argument("--history", nargs="?", const=str(DEFAULT_HISTORY_MONTHS),
                          default=None, metavar="MONTHS", type=str, help=text("history"))
    p_status.add_argument("--suggest", action="store_true", help=text("suggest"))
    p_status.add_argument("--forecast", action="count", default=0, help=text("forecast"))
    p_status.add_argument("--buffer", action="append", default=[],
                          metavar="PCT", type=str, help=text("buffer"))
    p_status.add_argument("--format", choices=_STATUS_FORMATS, default=None,
                          help=text("status_format"))
    p_status.add_argument("--demo", action="store_true", help=text("demo"))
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
        formatter_class=formatter_cls,
    )
    p_set.add_argument("--monthly", type=_parse_positive_usd_arg, default=None,
                       metavar="USD", help=text("monthly"))
    p_set.add_argument("--daily", type=_parse_positive_usd_arg, default=None,
                       metavar="USD", help=text("daily"))
    p_set.add_argument("--tool", action="append", default=[],
                       metavar="SOURCE=USD", help=text("tool_limit"))
    p_set.add_argument("--clear-tool", action="append", default=[],
                       metavar="SOURCE", help=text("clear_tool"))
    p_set.add_argument("--warn-pct", type=_parse_warn_pct_arg, default=None,
                       metavar="PCT", help=text("warn_pct"))
    p_set.add_argument("--dry-run", action="store_true", help=text("dry_run"))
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
        formatter_class=formatter_cls,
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
        formatter_class=formatter_cls,
    )
    p_check.add_argument("--fail-on", choices=_CHECK_FAIL_ON, default="over",
                         help=text("fail_on"))
    p_check.add_argument("--monthly", type=_parse_positive_usd_arg, default=None,
                         metavar="USD", help=text("monthly_override"))
    p_check.add_argument("--daily", type=_parse_positive_usd_arg, default=None,
                         metavar="USD", help=text("daily_override"))
    p_check.add_argument("--tool", action="append", default=[],
                         metavar="SOURCE=USD", help=text("tool_limit_override"))
    p_check.add_argument("--warn", "--warn-pct", dest="warn_pct",
                         type=_parse_warn_pct_arg, default=None,
                         metavar="PCT", help=text("warn_override"))
    p_check.add_argument("--format", action="append", default=[], metavar="FORMAT",
                         type=str, help=text("format"))
    p_check.add_argument("--json", action="store_true", help=text("json"))
    p_check.add_argument("--allow-unconfigured", action="store_true",
                         help=text("allow_unconfigured"))
    p_check.add_argument("--forecast", action="store_true",
                         help=text("forecast_check"))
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
        if tok in ("--lang", "--source", "--timezone", "--format", "--buffer") and i + 1 < n:
            i += 2
            continue
        if tok.startswith(("--lang=", "--source=", "--timezone=", "--history=", "--format=", "--buffer=")):
            i += 1
            continue
        if tok == "--history":
            if i + 1 < n and not stripped[i + 1].startswith("-"):
                i += 2
            else:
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
        tool_limits = _parse_tool_limit_specs(args.tool, resolved_lang, parser)
        clear_tools = _parse_clear_tool_specs(args.clear_tool, resolved_lang, parser)
        overlap = sorted(set(tool_limits) & set(clear_tools))
        if overlap:
            parser.error(_text(resolved_lang, "err_tool_conflict", tools=", ".join(overlap)))
        if args.dry_run:
            try:
                plan = plan_budget_update(
                    monthly_usd=args.monthly,
                    daily_usd=args.daily,
                    warn_percent=args.warn_pct,
                    tool_monthly_usd=tool_limits or None,
                    clear_tools=clear_tools or None,
                )
            except ValueError:
                parser.error(_text(resolved_lang, "err_need_limit"))
            if args.json:
                after = plan["after"]
                payload = {
                    "schema": BUDGET_SCHEMA,
                    "action": "set",
                    "dry_run": True,
                    "saved": False,
                    "changed": plan["changed"],
                    "before": plan["before"],
                    "after": after,
                    "changes": plan["changes"],
                    "monthly_usd": after["monthly_usd"],
                    "daily_usd": after["daily_usd"],
                    "warn_percent": after["warn_percent"],
                    "tool_monthly_usd": dict(after["tool_monthly_usd"]),
                }
                out.write(json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n")
                return 0
            out.write(format_set_dry_run(plan, lang=resolved_lang) + "\n")
            return 0
        try:
            cfg, path = update_budget(
                monthly_usd=args.monthly,
                daily_usd=args.daily,
                warn_percent=args.warn_pct,
                tool_monthly_usd=tool_limits or None,
                clear_tools=clear_tools or None,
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
        for src, limit_usd in sorted((cfg.get("tool_monthly_usd") or {}).items()):
            out.write(_text(
                resolved_lang,
                "set_tool",
                label=_source_label(src),
                value=_format_usd(limit_usd, trim_whole=True),
            ) + "\n")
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
        if args.json and args.format is not None and args.format != "json":
            parser.error(_text(resolved_lang, "err_format_conflict", fmt=args.format))
        if args.forecast > 1:
            parser.error(_text(resolved_lang, "err_forecast_duplicate"))
        include_forecast = args.forecast == 1
        if args.suggest and args.history is not None:
            parser.error(_text(resolved_lang, "err_suggest_history_conflict"))
        if include_forecast and args.suggest:
            parser.error(_text(resolved_lang, "err_forecast_suggest_conflict"))
        if include_forecast and args.history is not None:
            parser.error(_text(resolved_lang, "err_forecast_history_conflict"))
        output_format = "json" if args.json else (args.format or "term")
        if output_format == "md":
            output_format = "markdown"
        history_months = _parse_history_months_value(args.history, resolved_lang, parser)
        suggest_buffer = _parse_buffer_percent_value(
            args.buffer, args.suggest, resolved_lang, parser
        )
        if args.timezone:
            try:
                config.set_timezone(args.timezone)
            except ValueError:
                parser.fail("invalid_value", flag="--timezone", value=repr(args.timezone),
                            expected=cli_message(resolved_lang, "expected_timezone"))
        today = datetime.now(config.TZ).date()
        tz_name = config.timezone_name()
        if args.demo:
            demo_sources_filter = (
                [s for s in args.source if s != "auto"]
                if args.source and "auto" not in args.source
                else None
            )
            effective_cfg, _overrides = resolve_effective_budget(None, demo=True)
            report = build_demo_status(
                today=today,
                tz_name=tz_name,
                budget_cfg=effective_cfg,
                sources_filter=demo_sources_filter,
                history_months=history_months,
                suggest_buffer=suggest_buffer,
                include_forecast=include_forecast,
            )
            if output_format == "json":
                out.write(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n")
            elif output_format == "markdown":
                out.write(format_status_markdown(report, lang=resolved_lang) + "\n")
            elif output_format == "csv":
                out.write(format_status_csv(report))
            else:
                out.write(format_status(report, lang=resolved_lang, stream=out) + "\n")
            return 0
        cfg = load_budget()
        if (
            cfg is None
            and output_format == "term"
            and history_months is None
            and suggest_buffer is None
            and not include_forecast
        ):
            out.write(format_status(compute_status([], today=today, tz_name=tz_name, budget_cfg=None),
                                    lang=resolved_lang) + "\n")
            return 0
        from . import readers, sources as source_registry
        selected_sources, _detected, _skipped, _auto = source_registry.resolve(
            args.source or config.DEFAULT_SOURCES)
        if selected_sources:
            try:
                # --suggest / --forecast are strictly read-only: never load or write the scan cache.
                records = readers.read_all(
                    sources=selected_sources,
                    use_cache=(suggest_buffer is None and not include_forecast),
                )
            except readers.CollectionIncompleteError:
                err.write(_text(resolved_lang, "err_incomplete") + "\n")
                return 1
        else:
            records = []
        report = compute_status(
            records,
            today=today,
            tz_name=tz_name,
            budget_cfg=cfg,
            sources_filter=None if _auto else selected_sources,
            history_months=history_months,
            suggest_buffer=suggest_buffer,
            include_forecast=include_forecast,
        )
        if output_format == "json":
            out.write(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n")
        elif output_format == "markdown":
            out.write(format_status_markdown(report, lang=resolved_lang) + "\n")
        elif output_format == "csv":
            out.write(format_status_csv(report))
        else:
            out.write(format_status(report, lang=resolved_lang, stream=out) + "\n")
        return 0

    if action == "check":
        requested_format = _parse_check_format(args.format, resolved_lang, parser)
        if args.json and requested_format is not None and requested_format != "json":
            parser.error(_text(resolved_lang, "err_format_conflict", fmt=requested_format))
        output_format = "json" if args.json else (requested_format or "term")
        if output_format == "md":
            output_format = "markdown"
        if args.timezone:
            try:
                config.set_timezone(args.timezone)
            except ValueError:
                parser.fail("invalid_value", flag="--timezone", value=repr(args.timezone),
                            expected=cli_message(resolved_lang, "expected_timezone"))
        tool_overrides = _parse_tool_limit_specs(args.tool, resolved_lang, parser)
        include_forecast = bool(args.forecast)
        today = datetime.now(config.TZ).date()
        tz_name = config.timezone_name()
        if args.demo:
            demo_sources_filter = (
                [s for s in args.source if s != "auto"]
                if args.source and "auto" not in args.source
                else None
            )
            effective_cfg, overrides = resolve_effective_budget(
                None,
                monthly_usd=args.monthly,
                daily_usd=args.daily,
                warn_percent=args.warn_pct,
                tool_monthly_usd=tool_overrides or None,
                demo=True,
            )
            status_report = build_demo_status(
                today=today,
                tz_name=tz_name,
                budget_cfg=effective_cfg,
                sources_filter=demo_sources_filter,
                include_forecast=include_forecast,
            )
        else:
            saved_cfg = load_budget()
            effective_cfg, overrides = resolve_effective_budget(
                saved_cfg,
                monthly_usd=args.monthly,
                daily_usd=args.daily,
                warn_percent=args.warn_pct,
                tool_monthly_usd=tool_overrides or None,
                demo=False,
            )
            if effective_cfg is None:
                days_in_month = _days_in_month(today.year, today.month)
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
                    "tool_monthly_usd": {},
                    "tool_budgets": [],
                    "warn_percent": DEFAULT_WARN_PERCENT,
                    "warn": False,
                    "daily_burn_usd": 0.0,
                    "projected_month_usd": 0.0,
                    "projected_cap_day": None,
                    "days_until_cap": None,
                    "forecast": _compute_forecast(
                        {},
                        today=today,
                        month_cost=_ZERO,
                        monthly_usd=None,
                        month_spent_usd=0.0,
                    ),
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
                status_report = compute_status(
                    records,
                    today=today,
                    tz_name=tz_name,
                    budget_cfg=effective_cfg,
                    sources_filter=None if _auto else selected_sources,
                    include_forecast=include_forecast,
                )

        result = compute_check(
            status_report,
            fail_on=args.fail_on,
            allow_unconfigured=args.allow_unconfigured,
            demo=args.demo,
            ephemeral_overrides=overrides,
            forecast_gate=include_forecast,
        )
        if output_format == "json":
            out.write(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + "\n")
        elif output_format == "github-summary":
            out.write(format_check_github_summary(result, lang=resolved_lang) + "\n")
        elif output_format == "markdown":
            out.write(format_check_markdown(result, lang=resolved_lang) + "\n")
        else:
            out.write(format_check_term(result, lang=resolved_lang, stream=out) + "\n")
        return result["exit_code"]

    parser.error(f"unknown action: {action}")
