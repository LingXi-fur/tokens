"""Offline "what-if" model cost simulator (`tokens compare`).

Replays your exact local token & cache workload (input, output, cache read,
cache write, and reasoning tokens) across candidate models using built-in
official USD reference rates plus any already-cached local pricing catalog.

Guarantees:
- Strictly read-only and zero network access.
- 100% pricing honesty: missing vendor rate slots for non-zero workload
  buckets are never treated as $0; affected models are marked
  ``complete: false`` with ``missing_parts`` listed explicitly.
- Never emits local file paths, working directories, session IDs, or prompts.
- Localized single-line exit-2 validation errors (EN and ZH).
"""
from __future__ import annotations

import argparse
from datetime import date, datetime, timedelta, tzinfo
from decimal import Decimal, InvalidOperation, ROUND_HALF_EVEN
import io
import json
import math
import re
import sys
import unicodedata
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple, Union

from . import config, lang as lang_module

COMPARE_SCHEMA = 1
MODEL_MIX_SCHEMA = "tokens.compare_model_mix.v1"
VALID_PERIODS = ("day", "week", "month", "all")
PERIOD_DAYS = {
    "day": 1,
    "week": 7,
    "month": 30,
}
VALID_BYS = ("model", "tool")
VALID_FORMATS = ("table", "term", "json", "markdown", "md", "csv")
VALID_MODEL_SORTS = ("cost", "delta", "name")
VALID_TOOL_SORTS = ("cost", "tokens", "calls", "rate", "name")
VALID_SORTS = ("cost", "delta", "tokens", "calls", "rate", "name")
MAX_TOP = 50

_FORMAT_ALIASES = {
    "term": "table",
    "table": "table",
    "md": "markdown",
    "markdown": "markdown",
    "json": "json",
    "csv": "csv",
}

# Spreadsheet formula injection guard (mirrors export_cli.csv_cell plus
# raw leading tab/CR protection).
_CSV_FORMULA_RE = re.compile(
    r"^[ \t\r\n\x00-\x1f\x7f\u00a0\u1680\u2000-\u200f\u2028-\u202f\u205f\u3000\ufeff]*[=+\-@]"
)

# Curated benchmark basket spanning Anthropic, OpenAI, Google, and DeepSeek
# (flagship + budget). Every name is checked against the active rate table at
# runtime so defaults never silently invent prices.
DEFAULT_BASKET = (
    "claude-opus-5.5",
    "claude-sonnet-5.5",
    "claude-haiku-5.5",
    "gpt-6.2-sol",
    "gpt-6-luna",
    "gemini-4-neon",
    "gemini-2.5-flash",
    "deepseek-v4.1-flash",
    "glm-5.3-flash",
)

# Public slot names aligned with the workload payload keys. Slot 4 maps to
# ``thoughts`` in readers.BILLING_COMPONENTS.
PART_NAMES = ("input", "output", "cache_read", "cache_write", "reasoning")
_MILLION = Decimal(1_000_000)
_DEFAULT_ROUTE_RATIO = Decimal("0.5")
_DEFAULT_OPTIMIZE_TOP = 5
_MIN_ROUTE_RATIO = Decimal("0.1")
_MAX_ROUTE_RATIO = Decimal("0.9")

# Reference monthly subscription prices (USD/month). Indicative list rates
# only; pure dollar ROI ignores rolling rate-limit windows and bundled features.
REFERENCE_PLANS: Dict[str, Tuple[Tuple[str, Decimal], ...]] = {
    "claude": (
        ("Claude Pro", Decimal("20")),
        ("Claude Max 5x", Decimal("100")),
        ("Claude Max 20x", Decimal("200")),
    ),
    "codex": (
        ("ChatGPT Plus", Decimal("20")),
        ("ChatGPT Pro", Decimal("200")),
    ),
    "gemini": (
        ("Google AI Pro", Decimal("20")),
    ),
}

_SUBSCRIPTION_MONTH_DAYS = Decimal(30)
_ROI_WIN_THRESHOLD = Decimal("1.15")
_ROI_LOSE_THRESHOLD = Decimal("0.85")
_PLAN_PRICE_RE = re.compile(r"^[0-9]+(?:\.[0-9]+)?$")
_PLAN_SOURCE_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
_PLAN_MIN_PRICE_USD = Decimal("0.000001")
_PLAN_MAX_PRICE_USD = Decimal("1000000")
_PLAN_MAX_NAME_LEN = 64
MAX_SEATS = 10_000
_MONTHS_PER_YEAR = Decimal(12)
_UNDER_USD_RE = re.compile(r"^[0-9]+(?:\.[0-9]+)?$")
_UNDER_USD_MAX = Decimal(1_000_000_000)
_UNDER_USD_MAX_LEN = 64
_CACHE_HIT_RE = re.compile(r"^[0-9]+(?:\.[0-9]+)?$")
_CACHE_HIT_MAX_LEN = 32
_HUNDRED = Decimal(100)
_MIX_WEIGHT_RE = re.compile(r"^[0-9]+(?:\.[0-9]+)?\Z")
_MAX_MIX_ITEMS = 32
_MAX_MIX_SPEC_LEN = 4096
_MAX_MIX_MODEL_LEN = 128
_MAX_MIX_WEIGHT_LEN = 64
DEFAULT_CACHE_SWEEP_POINTS: Tuple[int, ...] = (0, 25, 50, 75, 90)
_ANSI_ESCAPE_RE = re.compile(
    r"\x1b(?:"
    r"\[[0-?]*[ -/]*[@-~]"
    r"|\][^\x07\x1b]*(?:\x07|\x1b\\)?"
    r"|[PX^_][^\x1b]*(?:\x1b\\)?"
    r"|[()*+][ -~]"
    r"|[@-Z\\-_]"
    r")"
    r"|\x9b[0-?]*[ -/]*[@-~]"
    r"|\x9d[^\x07\x9c\x1b]*(?:\x07|\x9c|\x1b\\)?"
    r"|[\x90\x98\x9e\x9f][^\x9c\x1b]*(?:\x9c|\x1b\\)?"
)

_VALUE_FLAGS = frozenset({
    "--by", "--period", "--since", "--until", "--models", "--mix", "--source",
    "--format", "--sort", "--top", "--route", "--ratio", "--plan",
    "--seats", "--under-usd", "--cache-hit", "--lang", "--timezone",
})

_TEXT = {
    "en": {
        "prefix": "error: ",
        "title": "Model cost simulation ({period})",
        "title_demo": "Model cost simulation ({period}, demo)",
        "title_tool": "Tool comparison ({period})",
        "title_tool_demo": "Tool comparison ({period}, demo)",
        "title_route": "Hybrid routing simulation ({period})",
        "title_route_demo": "Hybrid routing simulation ({period}, demo)",
        "title_optimize": "Auto hybrid routing optimizer ({period})",
        "title_optimize_demo": "Auto hybrid routing optimizer ({period}, demo)",
        "title_plan_roi": "Subscription vs API ROI ({period})",
        "title_plan_roi_demo": "Subscription vs API ROI ({period}, demo)",
        "title_cache_sweep": "Prompt cache hit sweep ({period})",
        "title_cache_sweep_demo": "Prompt cache hit sweep ({period}, demo)",
        "window_line": "Window:   {since} .. {until} ({days}d)",
        "window_line_all": "Window:   {since} .. {until} (all history)",
        "plan_roi_window_line": "Scale:    30d monthly equiv. (from {days}d window)",
        "plan_roi_window_line_unknown": "Scale:    30d monthly equiv. (window length unavailable)",
        "seats_line": "Seats:    {seats} (team scaling; annual = 12 x monthly net)",
        "plan_roi_team_summary": "Team ({seats} seats): {plan} ({source}); API {api}/mo vs plan {plan_cost}/mo; net {net_mo}/mo ({net_yr}/yr)",
        "plan_roi_source_all": "All tools",
        "plan_roi_headline_win": "Subscription wins: {plan} ({source}, {price}/mo) vs {api}/30d API ({mult}x, saves {savings}/mo).",
        "plan_roi_headline_even": "Breakeven: {plan} ({source}, {price}/mo) vs {api}/30d API ({mult}x, net {savings}/mo).",
        "plan_roi_headline_api": "API is cheaper: {plan} ({source}, {price}/mo) vs {api}/30d API ({mult}x, net {savings}/mo).",
        "plan_roi_headline_unpriced": "No priced API calls available to compute subscription ROI.",
        "plan_roi_headline_empty": "No built-in reference plans matched active sources in this window.",
        "plan_roi_note_no_ref": "No built-in reference plan for active source(s): {sources} (pass --plan SOURCE:NAME=USD).",
        "plan_roi_note_custom": "Evaluating {count} custom plan(s) only; built-in reference plans omitted.",
        "plan_roi_note_unpriced": "Excluded: {calls} unpriced call(s) ({tokens} tokens) not included in API spend.",
        "source_line": "Sources:  {sources}",
        "sort_line": "Sort:     {sort}",
        "top_line": "Limit:    top {top}",
        "budget_line": "Budget:   at most {limit} ({matched} of {total} candidate model(s) within budget)",
        "budget_none": "No candidate model fits within the {limit} budget; raise --under-usd or add cheaper models with --models.",
        "cache_hit_line": "Simulated cache hit: {sim} (actual: {actual})",
        "cache_hit_na": "n/a",
        "cache_sweep_line": "Sweep:    {points} (conserves input + cache_read; keeps output, cache_write, reasoning)",
        "cache_sweep_na": "n/a",
        "cache_sweep_total": "Total",
        "cache_sweep_total_partial": "Total (partial)",
        "col_actual": "Actual",
        "col_save_sweep": "Save ({lo}%->{hi}%)",
        "route_target_line": "Target:   {target} (lightest {ratio}% by output, then total tokens)",
        "optimize_ratio_line": "Strategy: lightest {ratio}% of calls by output, then total tokens",
        "optimize_vendor_line": "Vendor:   {vendor} (dominant spend)",
        "optimize_vendor_same_line": "Vendor:   {vendor} (dominant spend; --same-vendor filter active)",
        "optimize_headline": "Best option: route the lightest {ratio}% of calls to {target} ({vendor}) to save {savings} (-{pct}%)!",
        "optimize_headline_nopct": "Best option: route the lightest {ratio}% of calls to {target} ({vendor}) to save {savings}!",
        "optimize_headline_empty": "Already using the most cost-effective priced models in catalog.",
        "optimize_headline_no_vendor": "No priced calls with vendor metadata found for --same-vendor filtering.",
        "optimize_summary_line": "Baseline: {baseline} | Evaluated: {evaluated} priced candidate(s) | Saving options: {winners}",
        "route_headline": "Routing the lightest {ratio}% of calls to {target} saves {savings} (-{pct}%)!",
        "route_headline_nopct": "Routing the lightest {ratio}% of calls to {target} saves {savings}!",
        "route_headline_none": "No savings: {target} is already at least as expensive on the lightest {ratio}% of calls (0 routed, $0.00 saved).",
        "route_headline_missing": "No savings: candidate calls were kept on their original models because {target} lacks rates for: {parts}.",
        "route_headline_no_priced": "No priced calls available in this window to simulate routing.",
        "route_summary_line": "Baseline: {baseline} -> Hybrid: {hybrid} | Routed: {routed}/{total} priced calls (kept: {kept})",
        "route_note_missing": "Note: {count} candidate call(s) kept on original model (target lacks rates for: {parts}).",
        "route_note_cheaper": "Note: {count} candidate call(s) kept on original model (already same model or cheaper).",
        "route_note_unpriced": "Excluded: {calls} unpriced call(s) ({tokens} tokens) not included in routing savings.",
        "best_value_line": "Best:     {tool} (lowest $/1M priced tokens)",
        "sort_cost": "cost",
        "sort_delta": "delta",
        "sort_tokens": "tokens",
        "sort_calls": "calls",
        "sort_rate": "rate ($/1M)",
        "sort_name": "name",
        "best_tag": " [best]",
        "best_md_tag": " (best)",
        "best_value_tag": " [best value]",
        "best_value_md_tag": " (best value)",
        "workload_line": (
            "Workload: {inp} in / {out} out / {cr} cache_read / "
            "{cw} cache_write / {rs} reasoning ({reqs} req)"
        ),
        "actual_line": "Actual:   {cost}",
        "actual_unpriced_suffix": " (+{unpriced} unpriced tokens excluded)",
        "actual_unpriced_only": "unpriced ({unpriced} tokens)",
        "col_model": "Model",
        "col_sim_cost": "Sim. Cost",
        "col_vs_actual": "vs Actual",
        "col_delta": "Delta",
        "col_change": "Change",
        "col_coverage": "Coverage",
        "col_tool": "Tool",
        "col_calls": "Calls",
        "col_tokens": "Tokens",
        "col_cache_hit": "Cache Hit",
        "col_cost": "Cost",
        "col_per_1m": "$/1M",
        "col_per_call": "$/Call",
        "col_top_model": "Top Model",
        "col_status": "Status",
        "col_orig_model": "Original Model",
        "col_rank": "Rank",
        "col_vendor": "Vendor",
        "col_routed": "Routed",
        "col_baseline": "Baseline",
        "col_hybrid": "Hybrid",
        "col_savings": "Savings",
        "col_plan": "Plan",
        "col_source": "Source",
        "col_plan_price": "Plan/mo",
        "col_api_window": "API (window)",
        "col_api_30d": "API/30d",
        "col_multiple": "Multiple",
        "col_net_savings": "Net Savings",
        "col_team_annual": "Team/yr",
        "col_verdict": "Verdict",
        "verdict_subscription_wins": "sub wins",
        "verdict_breakeven": "breakeven",
        "verdict_api_cheaper": "API cheaper",
        "verdict_unpriced": "unpriced",
        "verdict_no_data": "no data",
        "cov_full": "full",
        "cov_partial": "partial ({parts})",
        "cov_unknown": "unknown",
        "tool_status_full": "full",
        "tool_status_partial": "partial ({priced}/{calls})",
        "tool_status_unpriced": "unpriced",
        "tool_cost_unpriced": "unpriced",
        "part_input": "input",
        "part_output": "output",
        "part_cache_read": "cache_read",
        "part_cache_write": "cache_write",
        "part_reasoning": "reasoning",
        "dash": "—",
        "empty": "No usage records found in this window.",
        "footnote": (
            "Simulated with official USD/1M reference rates (plus local catalog cache). "
            "Partial rows omit missing rate buckets instead of assuming $0. "
            "Replays identical token counts without modeling tokenization or quality differences."
        ),
        "footnote_demo": (
            "Synthetic demo workload only; no local AI CLI logs were read. "
            "Partial rows omit missing rate buckets instead of assuming $0."
        ),
        "footnote_tool": (
            "Estimated with official USD/1M reference rates (plus local catalog cache). "
            "Effective $/1M and $/Call are calculated strictly over priced records; unpriced records are never treated as $0."
        ),
        "footnote_tool_demo": (
            "Synthetic demo workload only; no local AI CLI logs were read. "
            "Effective $/1M and $/Call are calculated strictly over priced records."
        ),
        "footnote_route": (
            "Smart routing keeps calls on their original model when the target is not cheaper "
            "or lacks a rate bucket for non-zero tokens. Simulated offline with official USD/1M "
            "reference rates (plus local catalog cache)."
        ),
        "footnote_route_demo": (
            "Synthetic demo workload only; no local AI CLI logs were read. "
            "Smart routing keeps calls on their original model when the target is not cheaper "
            "or lacks a rate bucket for non-zero tokens."
        ),
        "footnote_optimize": (
            "Scans all locally priced models with positive input or output rates (zero-price entries excluded). "
            "Smart routing keeps calls on their original model when a candidate is not cheaper or lacks a rate bucket "
            "for non-zero tokens. Simulated offline with official USD/1M reference rates (plus local catalog cache and overrides)."
        ),
        "footnote_optimize_demo": (
            "Synthetic demo workload only; no local AI CLI logs were read. "
            "Scans locally priced models with positive input or output rates (zero-price entries excluded). "
            "Smart routing keeps calls on their original model when a candidate is not cheaper or lacks a rate bucket."
        ),
        "footnote_plan_roi": (
            "Reference subscription prices are indicative USD/month list estimates (verify current vendor pricing). "
            "Pure dollar math ignores rolling rate-limit windows (e.g. 5h/weekly caps), priority access, and bundled features. "
            "Thresholds: >=1.15x sub wins, <=0.85x API cheaper, otherwise breakeven."
        ),
        "footnote_plan_roi_demo": (
            "Synthetic demo workload only; no local AI CLI logs were read. "
            "Reference subscription prices are indicative USD/month list estimates. "
            "Pure dollar math ignores rolling rate-limit windows (e.g. 5h/weekly caps), priority access, and bundled features."
        ),
        "footnote_cache_sweep": (
            "Exact Decimal conservation over input + cache_read tokens using offline USD/1M reference rates "
            "(plus local catalog cache). Missing rate buckets are shown as n/a instead of $0."
        ),
        "footnote_cache_sweep_demo": (
            "Synthetic demo workload only; no local AI CLI logs were read. "
            "Exact Decimal conservation over input + cache_read tokens; missing rate buckets are shown as n/a instead of $0."
        ),
        "help_desc": (
            "Compare candidate model costs on your workload, simulate hybrid routing savings, "
            "auto-rank the best lightweight routing targets, compare subscription vs API ROI, "
            "or compare tools side by side, using offline official reference rates."
        ),
        "help_by": "comparison mode: model (default, what-if cost simulation) or tool (side-by-side by source tool)",
        "help_period": "workload window: day (1d), week (7d, default; month with --plan-roi), month (30d), or all",
        "help_since": "inclusive start date (YYYY-MM-DD or relative date)",
        "help_until": "inclusive end date (YYYY-MM-DD or relative date)",
        "help_models": "comma-separated candidate model names (repeatable); default uses a curated benchmark basket",
        "help_mix": (
            "simulate a weighted multi-model mix: MODEL=WEIGHT,... (repeatable; max 32 models; "
            "positive finite weights; cannot combine with --route, --optimize, --plan-roi, --cache-sweep, --under-usd, or --by tool)"
        ),
        "help_source": "limit workload to a tool source (repeatable)",
        "help_format": "output format: table (default, alias: term), json, markdown (alias: md), or csv",
        "help_json": "shortcut for --format json (conflicts with any other --format)",
        "help_sort": (
            "sort order; --by model: cost (default, cheapest first), delta, name; "
            "--by tool: cost (default, highest spend first), tokens, calls, rate (lowest $/1M first), name"
        ),
        "help_top": "limit output to the first N ranked rows (1-50; default 5 with --optimize)",
        "help_route": "simulate two-tier hybrid routing of the lightest calls to this cheaper model (cannot combine with --by tool or --optimize)",
        "help_optimize": "auto-scan locally priced models and rank top hybrid routing savings (cannot combine with --route, --by tool, or --models)",
        "help_same_vendor": "with --optimize, restrict recommendations to the same vendor as your dominant spend",
        "help_ratio": "fraction of lightest priced calls to route with --route or --optimize (0.1 to 0.9, default: 0.5)",
        "help_plan_roi": "compare subscription plans vs 30-day normalized API spend (default --period month)",
        "help_plan": "custom subscription plan for --plan-roi: NAME=USD or SOURCE:NAME=USD (repeatable; replaces reference plans)",
        "help_seats": "number of team seats for --plan-roi (integer 1-10000, default: 1)",
        "help_under_usd": (
            "keep only models whose simulated total cost is at most LIMIT USD "
            "(positive decimal up to 1000000000; applied before --top; unknown models never match and "
            "partial-rate models are compared on priced buckets only; "
            "cannot combine with --plan-roi, --by tool, --route, or --optimize)"
        ),
        "help_cache_hit": (
            "simulate prompt cache hit rate PCT (0 to 100, e.g. 80 or 75.5) over input + cache_read tokens; "
            "keeps output, cache_write, and reasoning unchanged (cannot combine with --by tool)"
        ),
        "help_cache_sweep": (
            "sweep prompt cache hit rate sensitivity across 0%%, 25%%, 50%%, 75%%, and 90%% "
            "(cannot combine with --cache-hit, --route, --optimize, --plan-roi, or --by tool)"
        ),
        "help_demo": "use a deterministic sample workload without reading local AI CLI logs",
        "help_lang": "output language (en or zh)",
        "help_timezone": "IANA timezone name (e.g. UTC, Asia/Shanghai)",
        "help_no_cache": "bypass the reader cache",
        "help_examples": (
            "Examples:\n"
            "  tokens compare --demo\n"
            "  tokens compare --demo --mix claude-sonnet-5.5=70,claude-haiku-5.5=30\n"
            "  tokens compare --demo --mix claude-sonnet-5.5=0.7 --mix deepseek-v4.1-flash=0.3 --format md\n"
            "  tokens compare --demo --cache-hit 80\n"
            "  tokens compare --demo --cache-sweep\n"
            "  tokens compare --demo --optimize\n"
            "  tokens compare --demo --optimize --same-vendor --ratio 0.5\n"
            "  tokens compare --demo --plan-roi\n"
            "  tokens compare --demo --plan-roi --seats 10\n"
            "  tokens compare --demo --plan-roi --plan \"claude:Claude Max=100\" --plan \"All-in-One=60\"\n"
            "  tokens compare --demo --route claude-haiku-5.5 --ratio 0.5\n"
            "  tokens compare --route glm-5.3-flash --period month --format markdown\n"
            "  tokens compare --by tool --demo --sort rate\n"
            "  tokens compare --by tool --format csv\n"
            "  tokens compare --period month --sort delta --top 5\n"
            "  tokens compare --demo --under-usd 5 --top 3\n"
            "  tokens compare --period month --format markdown\n"
            "  tokens compare --models claude-opus-5.5,gpt-6-luna,deepseek-v4.1-flash --json"
        ),
        "err_invalid_by": "invalid value for --by: {value}; choose from model, tool",
        "err_invalid_period": "invalid value for --period: {value}; choose from day, week, month, all",
        "err_invalid_date": "invalid value for {flag}: {value}; expected YYYY-MM-DD or a relative date",
        "err_invalid_date_range": "--since ({since}) cannot be after --until ({until})",
        "err_invalid_format": "invalid value for --format: {value}; choose from table, json, markdown, csv (aliases: term, md)",
        "err_invalid_sort": "invalid value for --sort: {value}; choose from cost, delta, tokens, calls, rate, name",
        "err_sort_for_by": "invalid value for --sort with --by {by}: {value}; choose from {choices}",
        "err_json_format_conflict": "--json cannot be combined with --format {value}; use --format json or omit --format",
        "err_invalid_top": "invalid value for --top: {value}; expected an integer from 1 to 50",
        "err_invalid_route": "invalid value for --route: {value}; provide a non-empty model name",
        "err_unpriced_route": "routing target model {model} has no pricing data; refusing to assume $0",
        "err_invalid_ratio": "invalid value for --ratio: {value}; expected a number between 0.1 and 0.9",
        "err_route_by_tool_conflict": "--route cannot be combined with --by tool",
        "err_ratio_requires_route": "--ratio requires --route <model> or --optimize",
        "err_optimize_route_conflict": "--optimize cannot be combined with --route",
        "err_optimize_by_tool_conflict": "--optimize cannot be combined with --by tool",
        "err_optimize_models_conflict": "--optimize cannot be combined with --models",
        "err_same_vendor_requires_optimize": "--same-vendor requires --optimize",
        "err_invalid_plan": "invalid value for --plan: {value}; expected NAME=USD or SOURCE:NAME=USD with a positive finite ASCII price and valid source",
        "err_plan_requires_plan_roi": "--plan requires --plan-roi",
        "err_invalid_seats": "invalid value for --seats: {value}; expected an integer from 1 to 10000",
        "err_duplicate_seats": "--seats may only be specified once",
        "err_invalid_under_usd": "invalid value for --under-usd: {value}; expected a positive decimal USD amount up to 1000000000",
        "err_duplicate_under_usd": "--under-usd may only be specified once",
        "err_under_usd_plan_roi_conflict": "--under-usd cannot be combined with --plan-roi",
        "err_under_usd_by_tool_conflict": "--under-usd cannot be combined with --by tool",
        "err_under_usd_route_conflict": "--under-usd cannot be combined with --route",
        "err_under_usd_optimize_conflict": "--under-usd cannot be combined with --optimize",
        "err_invalid_cache_hit": "invalid value for --cache-hit: {value}; expected a finite ASCII decimal between 0 and 100",
        "err_duplicate_cache_hit": "--cache-hit may only be specified once",
        "err_cache_hit_by_tool_conflict": "--cache-hit cannot be combined with --by tool",
        "err_cache_sweep_cache_hit_conflict": "--cache-sweep cannot be combined with --cache-hit",
        "err_cache_sweep_route_conflict": "--cache-sweep cannot be combined with --route",
        "err_cache_sweep_optimize_conflict": "--cache-sweep cannot be combined with --optimize",
        "err_cache_sweep_plan_roi_conflict": "--cache-sweep cannot be combined with --plan-roi",
        "err_cache_sweep_by_tool_conflict": "--cache-sweep cannot be combined with --by tool",
        "err_cache_sweep_same_vendor_conflict": "--cache-sweep cannot be combined with --same-vendor",
        "err_cache_sweep_ratio_conflict": "--cache-sweep cannot be combined with --ratio",
        "err_cache_sweep_plan_conflict": "--cache-sweep cannot be combined with --plan",
        "err_cache_sweep_seats_conflict": "--cache-sweep cannot be combined with --seats",
        "err_cache_sweep_under_usd_conflict": "--cache-sweep cannot be combined with --under-usd",
        "err_seats_requires_plan_roi": "--seats requires --plan-roi",
        "err_plan_roi_route_conflict": "--plan-roi cannot be combined with --route",
        "err_plan_roi_optimize_conflict": "--plan-roi cannot be combined with --optimize",
        "err_plan_roi_same_vendor_conflict": "--plan-roi cannot be combined with --same-vendor",
        "err_plan_roi_ratio_conflict": "--plan-roi cannot be combined with --ratio",
        "err_plan_roi_by_tool_conflict": "--plan-roi cannot be combined with --by tool",
        "err_plan_roi_models_conflict": "--plan-roi cannot be combined with --models",
        "err_invalid_models": "invalid value for --models: {value}; provide one or more comma-separated model names",
        "err_invalid_mix": "invalid value for --mix: {value}; {reason}",
        "err_mix_reason_empty": "provide one or more MODEL=WEIGHT entries",
        "err_mix_reason_len": "spec or model name exceeds allowed length",
        "err_mix_reason_item": "each entry must be non-empty MODEL=WEIGHT with a single '='",
        "err_mix_reason_model": "model name must be non-empty and free of control characters",
        "err_mix_reason_weight": "weight must be a positive finite ASCII decimal number",
        "err_mix_reason_duplicate": "duplicate model name in --mix",
        "err_mix_reason_max_items": "at most 32 models are allowed in --mix",
        "err_mix_reason_overflow": "weight sum is out of finite range",
        "err_mix_route_conflict": "--mix cannot be combined with --route",
        "err_mix_optimize_conflict": "--mix cannot be combined with --optimize",
        "err_mix_plan_roi_conflict": "--mix cannot be combined with --plan-roi",
        "err_mix_cache_sweep_conflict": "--mix cannot be combined with --cache-sweep",
        "err_mix_under_usd_conflict": "--mix cannot be combined with --under-usd",
        "err_mix_by_tool_conflict": "--mix cannot be combined with --by tool",
        "err_mix_same_vendor_conflict": "--mix cannot be combined with --same-vendor",
        "err_mix_ratio_conflict": "--mix cannot be combined with --ratio",
        "err_mix_plan_conflict": "--mix cannot be combined with --plan",
        "err_mix_seats_conflict": "--mix cannot be combined with --seats",
        "err_mix_cache_hit_conflict": "--mix cannot be combined with --cache-hit",
        "err_mix_models_conflict": "--mix cannot be combined with --models",
        "err_mix_format_csv_conflict": "--mix does not support --format csv; choose from table, md, json",
        "err_invalid_source": "invalid value for --source: {value}; choose from {choices}",
        "err_invalid_lang": "invalid value for --lang: {value}; choose from en, zh",
        "err_invalid_tz": "invalid value for --timezone: {value}; expected an IANA zone name such as Europe/Berlin",
        "err_missing_value": "missing value for {flag}",
        "err_unrecognized": "unrecognized argument: {args}",
        "err_incomplete": "Local log collection is incomplete; no comparison report was produced.",
    },
    "zh": {
        "prefix": "参数错误：",
        "title": "模型成本模拟（{period}）",
        "title_demo": "模型成本模拟（{period}，演示数据）",
        "title_tool": "工具横向对比（{period}）",
        "title_tool_demo": "工具横向对比（{period}，演示数据）",
        "title_route": "混合路由省钱模拟（{period}）",
        "title_route_demo": "混合路由省钱模拟（{period}，演示数据）",
        "title_optimize": "自动混合路由优化器（{period}）",
        "title_optimize_demo": "自动混合路由优化器（{period}，演示数据）",
        "title_plan_roi": "订阅制 vs API 回本 ROI（{period}）",
        "title_plan_roi_demo": "订阅制 vs API 回本 ROI（{period}，演示数据）",
        "title_cache_sweep": "提示词缓存命中率敏感度扫描（{period}）",
        "title_cache_sweep_demo": "提示词缓存命中率敏感度扫描（{period}，演示数据）",
        "window_line": "周期：{since} .. {until}（{days} 天）",
        "window_line_all": "周期：{since} .. {until}（全部历史）",
        "plan_roi_window_line": "折算口径：按 30 天月化（统计窗口：{days} 天）",
        "plan_roi_window_line_unknown": "折算口径：按 30 天月化（无法确定窗口天数）",
        "seats_line": "席位：{seats} 个（团队缩放；年省 = 12 × 月净省）",
        "plan_roi_team_summary": "团队汇总（{seats} 席位）：{plan}（{source}）；API {api}/月 对比套餐 {plan_cost}/月；月净差 {net_mo}（年净差 {net_yr}）",
        "plan_roi_source_all": "全部工具",
        "plan_roi_headline_win": "订阅划算：{plan}（{source}，{price}/月）对比 {api}/30天 API（{mult}x，月省 {savings}）。",
        "plan_roi_headline_even": "基本持平：{plan}（{source}，{price}/月）对比 {api}/30天 API（{mult}x，净差 {savings}）。",
        "plan_roi_headline_api": "API 更省：{plan}（{source}，{price}/月）对比 {api}/30天 API（{mult}x，净差 {savings}）。",
        "plan_roi_headline_unpriced": "该周期内没有可用于计算订阅 ROI 的已定价 API 调用。",
        "plan_roi_headline_empty": "该周期内活跃来源无匹配的内置参考套餐。",
        "plan_roi_note_no_ref": "以下活跃来源无内置参考套餐：{sources}（可通过 --plan 来源:名称=金额 指定）。",
        "plan_roi_note_custom": "仅评估 {count} 个自定义套餐；已忽略内置参考套餐。",
        "plan_roi_note_unpriced": "已排除：{calls} 条未定价调用（{tokens} token），未计入 API 等效花费。",
        "source_line": "来源：{sources}",
        "sort_line": "排序：{sort}",
        "top_line": "数量：前 {top}",
        "budget_line": "预算：不超过 {limit}（{total} 个候选模型中 {matched} 个符合）",
        "budget_none": "没有任何候选模型的总成本在 {limit} 预算内；请调高 --under-usd，或用 --models 加入更便宜的模型。",
        "cache_hit_line": "模拟缓存命中率：{sim}（实际：{actual}）",
        "cache_hit_na": "无",
        "cache_sweep_line": "扫频点：{points}（守恒重分配 input + cache_read；保持 output、cache_write、reasoning 不变）",
        "cache_sweep_na": "无定价",
        "cache_sweep_total": "合计",
        "cache_sweep_total_partial": "合计（部分）",
        "col_actual": "实际",
        "col_save_sweep": "{lo}%->{hi}% 可省",
        "route_target_line": "目标模型：{target}（按输出 token、再按总 token 取最轻 {ratio}%）",
        "optimize_ratio_line": "策略：按输出 token、再按总 token 取最轻 {ratio}% 调用",
        "optimize_vendor_line": "主力厂商：{vendor}（当前最大花费）",
        "optimize_vendor_same_line": "主力厂商：{vendor}（当前最大花费；已开启 --same-vendor 同厂筛选）",
        "optimize_headline": "最佳方案：把最轻 {ratio}% 的调用路由到 {target}（{vendor}），可节省 {savings}（-{pct}%）！",
        "optimize_headline_nopct": "最佳方案：把最轻 {ratio}% 的调用路由到 {target}（{vendor}），可节省 {savings}！",
        "optimize_headline_empty": "当前已使用目录中最具性价比的定价模型。",
        "optimize_headline_no_vendor": "未找到包含厂商信息的已定价调用，无法执行 --same-vendor 同厂筛选。",
        "optimize_summary_line": "基线：{baseline} | 已评估候选：{evaluated} 个非零定价模型 | 可省钱方案：{winners} 个",
        "route_headline": "把最轻 {ratio}% 的调用路由到 {target} 可节省 {savings}（-{pct}%）！",
        "route_headline_nopct": "把最轻 {ratio}% 的调用路由到 {target} 可节省 {savings}！",
        "route_headline_none": "无可节省金额：最轻 {ratio}% 的调用在 {target} 上不更便宜（切流 0 条，节省 $0.00）。",
        "route_headline_missing": "无可节省金额：目标模型 {target} 缺少以下费率项，候选调用已保留在原模型：{parts}。",
        "route_headline_no_priced": "该周期内没有可用于模拟路由的已定价调用。",
        "route_summary_line": "基线：{baseline} -> 混合路由：{hybrid} | 已切流：{routed}/{total} 条已定价调用（保留原模型：{kept}）",
        "route_note_missing": "提示：{count} 条候选调用已保留在原模型（目标模型缺少费率项：{parts}）。",
        "route_note_cheaper": "提示：{count} 条候选调用已保留在原模型（已为目标模型或原价更低）。",
        "route_note_unpriced": "已排除：{calls} 条未定价调用（{tokens} token），未计入路由节省计算。",
        "best_value_line": "性价比最优：{tool}（已定价 token 的 $/百万 最低）",
        "sort_cost": "成本",
        "sort_delta": "差额",
        "sort_tokens": "Token",
        "sort_calls": "请求数",
        "sort_rate": "单价（$/百万）",
        "sort_name": "名称",
        "best_tag": " [最优]",
        "best_md_tag": "（最优）",
        "best_value_tag": " [性价比最优]",
        "best_value_md_tag": "（性价比最优）",
        "workload_line": (
            "负载：{inp} 输入 / {out} 输出 / {cr} 缓存读 / "
            "{cw} 缓存写 / {rs} 推理（{reqs} 次请求）"
        ),
        "actual_line": "实际：{cost}",
        "actual_unpriced_suffix": "（不含 {unpriced} 未估价 token）",
        "actual_unpriced_only": "待定价（{unpriced} token）",
        "col_model": "模型",
        "col_sim_cost": "模拟花费",
        "col_vs_actual": "对比实际",
        "col_delta": "差额",
        "col_change": "幅度",
        "col_coverage": "覆盖度",
        "col_tool": "工具",
        "col_calls": "请求数",
        "col_tokens": "Token",
        "col_cache_hit": "缓存命中率",
        "col_cost": "费用",
        "col_per_1m": "$/百万",
        "col_per_call": "单次费用",
        "col_top_model": "主要模型",
        "col_status": "状态",
        "col_orig_model": "原模型",
        "col_rank": "排名",
        "col_vendor": "厂商",
        "col_routed": "已路由",
        "col_baseline": "原价",
        "col_hybrid": "路由后",
        "col_savings": "节省",
        "col_plan": "套餐",
        "col_source": "来源",
        "col_plan_price": "月费",
        "col_api_window": "窗口 API",
        "col_api_30d": "30天等效",
        "col_multiple": "倍数",
        "col_net_savings": "净省",
        "col_team_annual": "团队年省",
        "col_verdict": "结论",
        "verdict_subscription_wins": "订阅划算",
        "verdict_breakeven": "持平",
        "verdict_api_cheaper": "API 更省",
        "verdict_unpriced": "待定价",
        "verdict_no_data": "无数据",
        "cov_full": "完整",
        "cov_partial": "部分估算（{parts}）",
        "cov_unknown": "未收录",
        "tool_status_full": "完整",
        "tool_status_partial": "部分定价（{priced}/{calls}）",
        "tool_status_unpriced": "待定价",
        "tool_cost_unpriced": "待定价",
        "part_input": "输入",
        "part_output": "输出",
        "part_cache_read": "缓存读",
        "part_cache_write": "缓存写",
        "part_reasoning": "推理",
        "dash": "—",
        "empty": "该周期内没有用量记录。",
        "footnote": (
            "基于官方 USD/百万 token 参考价（及本地缓存价目表）离线模拟。"
            "标记为“部分估算”的模型缺少对应费率项，不会按 $0 伪造。"
            "仅回放相同 token 数量，未计入分词器与输出质量差异。"
        ),
        "footnote_demo": (
            "仅使用确定性合成示例负载，未读取任何本机 AI CLI 日志。"
            "标记为“部分估算”的模型缺少对应费率项，不会按 $0 伪造。"
        ),
        "footnote_tool": (
            "基于官方 USD/百万 token 参考价（及本地缓存价目表）估算。"
            "有效 $/百万 与单次费用仅按已定价记录计算，未定价记录绝不按 $0 伪造。"
        ),
        "footnote_tool_demo": (
            "仅使用确定性合成示例负载，未读取任何本机 AI CLI 日志。"
            "有效 $/百万 与单次费用仅按已定价记录计算。"
        ),
        "footnote_route": (
            "智能路由在目标模型不更便宜或缺少非零 token 对应费率项时保留原模型。"
            "基于官方 USD/百万 token 参考价（及本地缓存价目表）离线模拟。"
        ),
        "footnote_route_demo": (
            "仅使用确定性合成示例负载，未读取任何本机 AI CLI 日志。"
            "智能路由在目标模型不更便宜或缺少非零 token 对应费率项时保留原模型。"
        ),
        "footnote_optimize": (
            "自动扫描本地所有输入或输出费率大于 0 的已定价模型（已过滤 $0 免费/测试项）。"
            "智能路由在候选模型不更便宜或缺少非零 token 对应费率项时保留原模型。"
            "基于官方 USD/百万 token 参考价（及本地缓存价目表与用户覆盖表）离线模拟。"
        ),
        "footnote_optimize_demo": (
            "仅使用确定性合成示例负载，未读取任何本机 AI CLI 日志。"
            "自动扫描本地所有输入或输出费率大于 0 的已定价模型（已过滤 $0 免费/测试项）。"
            "智能路由在候选模型不更便宜或缺少非零 token 对应费率项时保留原模型。"
        ),
        "footnote_plan_roi": (
            "内置参考套餐价为公开 USD/月 估算值（请以各厂商最新官方定价为准）。"
            "纯金额回本未计入 5 小时/周等滚动速率窗口、优先级及附带功能。"
            "判定阈值：>=1.15x 订阅划算，<=0.85x API 更省，其余为持平。"
        ),
        "footnote_plan_roi_demo": (
            "仅使用确定性合成示例负载，未读取任何本机 AI CLI 日志。"
            "内置参考套餐价为公开 USD/月 估算值；纯金额回本未计入滚动速率窗口及附带功能。"
        ),
        "footnote_cache_sweep": (
            "基于官方 USD/百万 token 参考价（及本地缓存价目表），按精确 Decimal 守恒重分配 input + cache_read。"
            "缺失费率项显示为“无定价”，绝不按 $0 伪造。"
        ),
        "footnote_cache_sweep_demo": (
            "仅使用确定性合成示例负载，未读取任何本机 AI CLI 日志。"
            "按精确 Decimal 守恒重分配 input + cache_read；缺失费率项显示为“无定价”，绝不按 $0 伪造。"
        ),
        "help_desc": "使用本地官方参考价，离线模拟不同模型的成本、自动推荐最佳混合路由方案、对比订阅制与 API 按量回本 ROI、模拟指定目标路由省钱效果或横向对比各来源工具。",
        "help_by": "对比维度：model（默认，模型成本模拟）或 tool（按来源工具横向对比）",
        "help_period": "统计周期：day（1天）、week（7天，默认；--plan-roi 下默认为 month）、month（30天）或 all（全部）",
        "help_since": "起始日期（含，YYYY-MM-DD 或相对日期）",
        "help_until": "结束日期（含，YYYY-MM-DD 或相对日期）",
        "help_models": "逗号分隔的候选模型名（可重复）；默认使用精选对比组合",
        "help_mix": (
            "模拟加权多模型混合路由：MODEL=WEIGHT,...（可重复；最多 32 个模型；"
            "权重须为正有限数字；不可与 --route、--optimize、--plan-roi、--cache-sweep、--under-usd 或 --by tool 同时使用）"
        ),
        "help_source": "仅统计指定工具来源（可重复）",
        "help_format": "输出格式：table（默认，别名 term）、json、markdown（别名 md）或 csv",
        "help_json": "--format json 的快捷参数（不可与非 json 的 --format 同时使用）",
        "help_sort": (
            "排序方式；--by model：cost（默认，模拟花费最低优先）、delta、name；"
            "--by tool：cost（默认，花费最高优先）、tokens、calls、rate（$/百万 最低优先）、name"
        ),
        "help_top": "仅显示排序后的前 N 行（1-50；--optimize 下默认为 5）",
        "help_route": "模拟将最轻调用路由到该轻量模型（不可与 --by tool 或 --optimize 同时使用）",
        "help_optimize": "自动扫描本地已定价模型并按省钱额排序推荐混合路由方案（不可与 --route、--by tool 或 --models 同时使用）",
        "help_same_vendor": "配合 --optimize 使用，仅推荐与当前最大花费厂商同厂的轻量模型",
        "help_ratio": "配合 --route 或 --optimize 使用的轻量调用切流比例（0.1 到 0.9，默认：0.5）",
        "help_plan_roi": "对比订阅套餐月费与 30 天月化 API 等效花费（默认 --period month）",
        "help_plan": "配合 --plan-roi 使用的自定义套餐：NAME=USD 或 SOURCE:NAME=USD（可重复；指定后仅评估自定义套餐）",
        "help_seats": "配合 --plan-roi 使用的团队席位数（整数 1-10000，默认：1）",
        "help_under_usd": (
            "仅保留模拟总成本不超过 LIMIT 美元的模型（正十进制数，最大 1000000000；先筛选再应用 --top；"
            "未收录的模型不会匹配，部分估算模型仅按已有费率项比较；"
            "不可与 --plan-roi、--by tool、--route 或 --optimize 同时使用）"
        ),
        "help_cache_hit": (
            "模拟提示词缓存命中率 PCT（0 到 100，例如 80 或 75.5），按比例重分配 input + cache_read token，"
            "保持输出、缓存写与推理 token 不变（不可与 --by tool 同时使用）"
        ),
        "help_cache_sweep": (
            "扫描提示词缓存命中率 0%% / 25%% / 50%% / 75%% / 90%% 敏感度曲线"
            "（不可与 --cache-hit、--route、--optimize、--plan-roi 或 --by tool 同时使用）"
        ),
        "help_demo": "使用确定性示例负载，不读取本机 AI CLI 日志",
        "help_lang": "输出语言（en 或 zh）",
        "help_timezone": "IANA 时区名称（例如 UTC、Asia/Shanghai）",
        "help_no_cache": "跳过读取器缓存",
        "help_examples": (
            "示例：\n"
            "  tokens compare --demo\n"
            "  tokens compare --demo --mix claude-sonnet-5.5=70,claude-haiku-5.5=30\n"
            "  tokens compare --demo --mix claude-sonnet-5.5=0.7 --mix deepseek-v4.1-flash=0.3 --format md\n"
            "  tokens compare --demo --cache-hit 80\n"
            "  tokens compare --demo --cache-sweep\n"
            "  tokens compare --demo --optimize\n"
            "  tokens compare --demo --optimize --same-vendor --ratio 0.5\n"
            "  tokens compare --demo --plan-roi\n"
            "  tokens compare --demo --plan-roi --seats 10\n"
            "  tokens compare --demo --plan-roi --plan \"claude:Claude Max=100\" --plan \"All-in-One=60\"\n"
            "  tokens compare --demo --route claude-haiku-5.5 --ratio 0.5\n"
            "  tokens compare --route glm-5.3-flash --period month --format markdown\n"
            "  tokens compare --by tool --demo --sort rate\n"
            "  tokens compare --by tool --format csv\n"
            "  tokens compare --period month --sort delta --top 5\n"
            "  tokens compare --demo --under-usd 5 --top 3\n"
            "  tokens compare --period month --format markdown\n"
            "  tokens compare --models claude-opus-5.5,gpt-6-luna,deepseek-v4.1-flash --json"
        ),
        "err_invalid_by": "--by 的值 {value} 无效；可选值：model、tool",
        "err_invalid_period": "--period 的值 {value} 无效；可选值：day、week、month、all",
        "err_invalid_date": "{flag} 的值 {value} 无效；应为 YYYY-MM-DD 或相对日期",
        "err_invalid_date_range": "--since（{since}）不能晚于 --until（{until}）",
        "err_invalid_format": "--format 的值 {value} 无效；可选值：table、json、markdown、csv（别名：term、md）",
        "err_invalid_sort": "--sort 的值 {value} 无效；可选值：cost、delta、tokens、calls、rate、name",
        "err_sort_for_by": "--by {by} 下 --sort 的值 {value} 无效；可选值：{choices}",
        "err_json_format_conflict": "--json 不能与 --format {value} 同时使用；请使用 --format json 或省略 --format",
        "err_invalid_top": "--top 的值 {value} 无效；应为 1 到 50 之间的整数",
        "err_invalid_route": "--route 的值 {value} 无效；请提供非空模型名",
        "err_unpriced_route": "路由目标模型 {model} 缺少定价数据，拒绝按 $0 估算",
        "err_invalid_ratio": "--ratio 的值 {value} 无效；应为 0.1 到 0.9 之间的数字",
        "err_route_by_tool_conflict": "--route 不能与 --by tool 同时使用",
        "err_ratio_requires_route": "--ratio 必须与 --route <模型名> 或 --optimize 同时使用",
        "err_optimize_route_conflict": "--optimize 不能与 --route 同时使用",
        "err_optimize_by_tool_conflict": "--optimize 不能与 --by tool 同时使用",
        "err_optimize_models_conflict": "--optimize 不能与 --models 同时使用",
        "err_same_vendor_requires_optimize": "--same-vendor 必须与 --optimize 同时使用",
        "err_invalid_plan": "--plan 的值 {value} 无效；应为 NAME=USD 或 SOURCE:NAME=USD，价格须为正有限 ASCII 十进制数且来源有效",
        "err_plan_requires_plan_roi": "--plan 必须与 --plan-roi 同时使用",
        "err_invalid_seats": "--seats 的值 {value} 无效；应为 1 到 10000 之间的整数",
        "err_duplicate_seats": "--seats 不能重复指定",
        "err_invalid_under_usd": "--under-usd 的值 {value} 无效；应为不超过 1000000000 的正十进制美元金额",
        "err_duplicate_under_usd": "--under-usd 不能重复指定",
        "err_under_usd_plan_roi_conflict": "--under-usd 不能与 --plan-roi 同时使用",
        "err_under_usd_by_tool_conflict": "--under-usd 不能与 --by tool 同时使用",
        "err_under_usd_route_conflict": "--under-usd 不能与 --route 同时使用",
        "err_under_usd_optimize_conflict": "--under-usd 不能与 --optimize 同时使用",
        "err_invalid_cache_hit": "--cache-hit 的值 {value} 无效；应为 0 到 100 之间的有限 ASCII 十进制数",
        "err_duplicate_cache_hit": "--cache-hit 不能重复指定",
        "err_cache_hit_by_tool_conflict": "--cache-hit 不能与 --by tool 同时使用",
        "err_cache_sweep_cache_hit_conflict": "--cache-sweep 不能与 --cache-hit 同时使用",
        "err_cache_sweep_route_conflict": "--cache-sweep 不能与 --route 同时使用",
        "err_cache_sweep_optimize_conflict": "--cache-sweep 不能与 --optimize 同时使用",
        "err_cache_sweep_plan_roi_conflict": "--cache-sweep 不能与 --plan-roi 同时使用",
        "err_cache_sweep_by_tool_conflict": "--cache-sweep 不能与 --by tool 同时使用",
        "err_cache_sweep_same_vendor_conflict": "--cache-sweep 不能与 --same-vendor 同时使用",
        "err_cache_sweep_ratio_conflict": "--cache-sweep 不能与 --ratio 同时使用",
        "err_cache_sweep_plan_conflict": "--cache-sweep 不能与 --plan 同时使用",
        "err_cache_sweep_seats_conflict": "--cache-sweep 不能与 --seats 同时使用",
        "err_cache_sweep_under_usd_conflict": "--cache-sweep 不能与 --under-usd 同时使用",
        "err_seats_requires_plan_roi": "--seats 必须与 --plan-roi 同时使用",
        "err_plan_roi_route_conflict": "--plan-roi 不能与 --route 同时使用",
        "err_plan_roi_optimize_conflict": "--plan-roi 不能与 --optimize 同时使用",
        "err_plan_roi_same_vendor_conflict": "--plan-roi 不能与 --same-vendor 同时使用",
        "err_plan_roi_ratio_conflict": "--plan-roi 不能与 --ratio 同时使用",
        "err_plan_roi_by_tool_conflict": "--plan-roi 不能与 --by tool 同时使用",
        "err_plan_roi_models_conflict": "--plan-roi 不能与 --models 同时使用",
        "err_invalid_models": "--models 的值 {value} 无效；请提供一个或多个逗号分隔的模型名",
        "err_invalid_mix": "--mix 的值 {value} 无效：{reason}",
        "err_mix_reason_empty": "请提供一个或多个 MODEL=WEIGHT 配置项",
        "err_mix_reason_len": "参数字符串或模型名超出允许长度",
        "err_mix_reason_item": "每一项必须是非空的 MODEL=WEIGHT 且仅包含一个 '='",
        "err_mix_reason_model": "模型名不能为空且不能包含控制字符",
        "err_mix_reason_weight": "权重必须是正有限 ASCII 十进制数字",
        "err_mix_reason_duplicate": "--mix 中存在重复模型名",
        "err_mix_reason_max_items": "--mix 最多支持 32 个模型",
        "err_mix_reason_overflow": "权重总和超出有限数值范围",
        "err_mix_route_conflict": "--mix 不能与 --route 同时使用",
        "err_mix_optimize_conflict": "--mix 不能与 --optimize 同时使用",
        "err_mix_plan_roi_conflict": "--mix 不能与 --plan-roi 同时使用",
        "err_mix_cache_sweep_conflict": "--mix 不能与 --cache-sweep 同时使用",
        "err_mix_under_usd_conflict": "--mix 不能与 --under-usd 同时使用",
        "err_mix_by_tool_conflict": "--mix 不能与 --by tool 同时使用",
        "err_mix_same_vendor_conflict": "--mix 不能与 --same-vendor 同时使用",
        "err_mix_ratio_conflict": "--mix 不能与 --ratio 同时使用",
        "err_mix_plan_conflict": "--mix 不能与 --plan 同时使用",
        "err_mix_seats_conflict": "--mix 不能与 --seats 同时使用",
        "err_mix_cache_hit_conflict": "--mix 不能与 --cache-hit 同时使用",
        "err_mix_models_conflict": "--mix 不能与 --models 同时使用",
        "err_mix_format_csv_conflict": "--mix 不支持 --format csv；可选值：table、md、json",
        "err_invalid_source": "--source 的值 {value} 无效；可选值：{choices}",
        "err_invalid_lang": "--lang 的值 {value} 无效；可选值：en、zh",
        "err_invalid_tz": "--timezone 的值 {value} 无效；应为 IANA 时区名称，例如 Europe/Berlin",
        "err_missing_value": "{flag} 缺少参数值",
        "err_unrecognized": "无法识别的参数：{args}",
        "err_incomplete": "本地日志采集不完整，未能生成模型成本模拟报告。",
    },
}

_PERIOD_LABELS = {
    "en": {"day": "today", "week": "7d", "month": "30d", "all": "all", "custom": "custom"},
    "zh": {"day": "今日", "week": "近 7 天", "month": "近 30 天", "all": "全部", "custom": "自定义"},
}


def _t(lang: str, key: str, **kwargs: Any) -> str:
    template = _TEXT["zh" if lang == "zh" else "en"][key]
    return template.format(**kwargs) if kwargs else template


def _lang_hint(raw_argv: Sequence[str]) -> Optional[str]:
    found = None
    i = 0
    while i < len(raw_argv):
        tok = raw_argv[i]
        if tok == "--":
            break
        if tok == "--lang" and i + 1 < len(raw_argv):
            found = raw_argv[i + 1]
            i += 2
            continue
        if tok.startswith("--lang="):
            found = tok.split("=", 1)[1]
        i += 1
    return found


def _error_lang(hint: Optional[str]) -> str:
    if hint in lang_module.SUPPORTED:
        return hint
    try:
        return lang_module.resolve_lang()
    except Exception:
        return "en"


def _safe_write_line(stream: Any, text: str) -> None:
    """Write ``text`` followed by a newline, replacing unencodable chars on narrow pipes."""
    line = text if text.endswith("\n") else text + "\n"
    try:
        stream.write(line)
    except UnicodeEncodeError:
        encoding = getattr(stream, "encoding", None) or "ascii"
        safe = line.encode(encoding, errors="replace").decode(encoding, errors="replace")
        stream.write(safe)


def _safe_write_json(stream: Any, payload: Any) -> None:
    """Write strict JSON (``allow_nan=False``), falling back to ASCII escapes on narrow pipes."""
    text = json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    try:
        stream.write(text)
    except UnicodeEncodeError:
        ascii_text = json.dumps(payload, ensure_ascii=True, indent=2, allow_nan=False) + "\n"
        stream.write(ascii_text)


def _fail(lang: str, key: str, **kwargs: Any) -> int:
    _safe_write_line(sys.stderr, f"{_t(lang, 'prefix')}{_t(lang, key, **kwargs)}")
    return 2


def _resolve_tz(tz: Optional[Union[tzinfo, str]] = None) -> Tuple[tzinfo, str]:
    if tz is None or tz == "":
        return config.TZ, config.timezone_name()
    if isinstance(tz, tzinfo):
        return tz, getattr(tz, "key", str(tz))
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
    try:
        resolved = ZoneInfo(tz)
    except (ZoneInfoNotFoundError, ValueError, KeyError) as exc:
        raise ValueError(f"Unknown timezone: {tz}") from exc
    return resolved, getattr(resolved, "key", tz)


def _safe_int(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return 0
    return value


def _reasoning_tokens(record: Dict[str, Any]) -> int:
    direct = _safe_int(record.get("reasoning"))
    if direct:
        return direct
    billing = record.get("billing")
    if isinstance(billing, dict):
        b_parts = billing.get("parts")
        if isinstance(b_parts, (list, tuple)) and len(b_parts) > 4:
            val = _safe_int(b_parts[4])
            if val:
                return val
        raw = billing.get("raw")
        if isinstance(raw, dict):
            for key in ("reasoning", "thoughts"):
                val = _safe_int(raw.get(key))
                if val:
                    return val
    return 0


def _local_day(
    record: Dict[str, Any],
    tz: Optional[Union[tzinfo, str]] = None,
) -> Optional[str]:
    tz_obj, _tz_label = _resolve_tz(tz)
    ts = record.get("ts")
    if isinstance(ts, str) and ts:
        try:
            dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        except ValueError:
            dt = None
        if dt is not None:
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=tz_obj)
            else:
                dt = dt.astimezone(tz_obj)
            return dt.date().isoformat()
    raw_date = record.get("date")
    if isinstance(raw_date, str) and len(raw_date) == 10:
        try:
            return date.fromisoformat(raw_date).isoformat()
        except ValueError:
            return None
    return None


def resolve_window(
    period: str,
    today: Optional[date] = None,
    tz: Optional[Union[tzinfo, str]] = None,
) -> Tuple[Optional[str], Optional[str], Optional[int], date]:
    """Return ``(since_iso, until_iso, days, anchor_date)`` for ``period``."""
    if period not in VALID_PERIODS:
        raise ValueError(f"invalid period: {period!r}")
    tz_obj, _tz_label = _resolve_tz(tz)
    anchor = today or datetime.now(tz_obj).date()
    if period == "all":
        return None, None, None, anchor
    days = PERIOD_DAYS[period]
    since = (anchor - timedelta(days=days - 1)).isoformat()
    until = anchor.isoformat()
    return since, until, days, anchor


def _parse_models_value(raw: str) -> List[str]:
    items: List[str] = []
    for piece in raw.split(","):
        name = piece.strip()
        if name:
            items.append(name)
    return items


def _safe_mix_err_value(raw: str) -> str:
    cleaned = _strip_mix_ansi_and_ctrl(str(raw))
    if len(cleaned) > 64:
        cleaned = cleaned[:61] + "..."
    return repr(cleaned)


def _parse_mix_spec_value(
    raw: str,
    seen_models: set,
    existing_count: int,
) -> Tuple[Optional[List[Tuple[str, Decimal]]], Optional[str]]:
    """Strictly parse a ``MODEL=WEIGHT,...`` spec in O(N) time with no ReDoS."""
    if not isinstance(raw, str):
        return None, "err_mix_reason_empty"
    if len(raw) > _MAX_MIX_SPEC_LEN:
        return None, "err_mix_reason_len"
    if any(unicodedata.category(ch) in ("Cc", "Cf", "Zl", "Zp") for ch in raw):
        return None, "err_mix_reason_model"
    stripped = raw.strip()
    if not stripped:
        return None, "err_mix_reason_empty"
    parts = stripped.split(",")
    if existing_count + len(parts) > _MAX_MIX_ITEMS:
        return None, "err_mix_reason_max_items"

    parsed: List[Tuple[str, Decimal]] = []
    for entry in parts:
        item = entry.strip()
        if not item:
            return None, "err_mix_reason_item"
        model_raw, sep, weight_raw = item.partition("=")
        if sep != "=" or "=" in weight_raw:
            return None, "err_mix_reason_item"
        model_name = model_raw.strip()
        if not model_name:
            return None, "err_mix_reason_model"
        if len(model_name) > _MAX_MIX_MODEL_LEN:
            return None, "err_mix_reason_len"
        if model_name in seen_models:
            return None, "err_mix_reason_duplicate"

        weight_str = weight_raw.strip()
        if (
            not weight_str
            or len(weight_str) > _MAX_MIX_WEIGHT_LEN
            or not weight_str.isascii()
            or not _MIX_WEIGHT_RE.fullmatch(weight_str)
        ):
            return None, "err_mix_reason_weight"
        try:
            weight_dec = Decimal(weight_str)
        except InvalidOperation:
            return None, "err_mix_reason_weight"
        if not weight_dec.is_finite() or weight_dec <= 0:
            return None, "err_mix_reason_weight"
        try:
            weight_f = float(weight_dec)
        except OverflowError:
            return None, "err_mix_reason_weight"
        if not math.isfinite(weight_f) or weight_f <= 0.0:
            return None, "err_mix_reason_weight"

        seen_models.add(model_name)
        parsed.append((model_name, weight_dec))
    return parsed, None


def _parse_top_value(raw: str) -> Optional[int]:
    if not isinstance(raw, str) or not raw or not raw.isascii() or not raw.isdigit():
        return None
    value = int(raw)
    if 1 <= value <= MAX_TOP:
        return value
    return None


def _parse_seats_value(raw: str) -> Optional[int]:
    if not isinstance(raw, str) or not raw or not raw.isascii() or not raw.isdigit():
        return None
    value = int(raw)
    if 1 <= value <= MAX_SEATS:
        return value
    return None


def _coerce_seats(seats: Any) -> int:
    if isinstance(seats, bool) or not isinstance(seats, int):
        raise ValueError(f"invalid seats: {seats!r}")
    if seats < 1 or seats > MAX_SEATS:
        raise ValueError(f"invalid seats: {seats!r}")
    return seats


def _parse_under_usd_value(raw: str) -> Optional[Decimal]:
    """Strict ASCII positive decimal in ``(0, 1_000_000_000]``; no sign, exponent, or spaces."""
    if not isinstance(raw, str) or not raw or len(raw) > _UNDER_USD_MAX_LEN:
        return None
    if not raw.isascii() or not _UNDER_USD_RE.fullmatch(raw):
        return None
    try:
        value = Decimal(raw)
    except InvalidOperation:
        return None
    if not value.is_finite() or value <= 0 or value > _UNDER_USD_MAX:
        return None
    return value


def _coerce_under_usd(under_usd: Union[Decimal, int, float, str, None]) -> Optional[Decimal]:
    if under_usd is None:
        return None
    if isinstance(under_usd, bool):
        raise ValueError(f"invalid under_usd: {under_usd!r}")
    if isinstance(under_usd, str):
        parsed = _parse_under_usd_value(under_usd)
        if parsed is None:
            raise ValueError(f"invalid under_usd: {under_usd!r}")
        return parsed
    if isinstance(under_usd, Decimal):
        val = under_usd
    elif isinstance(under_usd, (int, float)):
        try:
            val = Decimal(str(under_usd))
        except InvalidOperation as exc:
            raise ValueError(f"invalid under_usd: {under_usd!r}") from exc
    else:
        raise ValueError(f"invalid under_usd: {under_usd!r}")
    if not val.is_finite() or val <= 0 or val > _UNDER_USD_MAX:
        raise ValueError(f"invalid under_usd: {under_usd!r}")
    return val


def _parse_cache_hit_value(raw: str) -> Optional[Decimal]:
    """Strict ASCII decimal percentage in ``[0, 100]``; no sign, exponent, or spaces."""
    if not isinstance(raw, str) or not raw or len(raw) > _CACHE_HIT_MAX_LEN:
        return None
    if not raw.isascii() or not _CACHE_HIT_RE.fullmatch(raw):
        return None
    try:
        value = Decimal(raw)
    except InvalidOperation:
        return None
    if not value.is_finite() or value < 0 or value > _HUNDRED:
        return None
    return Decimal(0) if value == 0 else value


def _coerce_cache_hit(cache_hit: Union[Decimal, int, float, str, None]) -> Optional[Decimal]:
    if cache_hit is None:
        return None
    if isinstance(cache_hit, bool):
        raise ValueError(f"invalid cache_hit: {cache_hit!r}")
    if isinstance(cache_hit, str):
        parsed = _parse_cache_hit_value(cache_hit)
        if parsed is None:
            raise ValueError(f"invalid cache_hit: {cache_hit!r}")
        return parsed
    if isinstance(cache_hit, Decimal):
        val = cache_hit
    elif isinstance(cache_hit, (int, float)):
        try:
            val = Decimal(str(cache_hit))
        except InvalidOperation as exc:
            raise ValueError(f"invalid cache_hit: {cache_hit!r}") from exc
    else:
        raise ValueError(f"invalid cache_hit: {cache_hit!r}")
    if not val.is_finite() or val < 0 or val > _HUNDRED:
        raise ValueError(f"invalid cache_hit: {cache_hit!r}")
    if isinstance(cache_hit, float) and math.copysign(1.0, cache_hit) < 0:
        val = Decimal(0)
    return Decimal(0) if val == 0 else val


def _apply_cache_hit(parts: Sequence[int], pct: Decimal) -> List[int]:
    """Redistribute input + cache_read tokens to match ``pct``% hit rate.

    Strictly conserves ``sim_input + sim_cache_read == input + cache_read``
    while keeping output, cache_write, and reasoning tokens untouched.
    """
    inp = parts[0]
    out = parts[1]
    cr = parts[2]
    cw = parts[3]
    rs = parts[4]
    prompt_total = inp + cr
    if prompt_total <= 0:
        return [0, out, 0, cw, rs]
    raw_cr = int((Decimal(prompt_total) * pct / _HUNDRED).to_integral_value(rounding=ROUND_HALF_EVEN))
    sim_cr = max(0, min(prompt_total, raw_cr))
    sim_inp = prompt_total - sim_cr
    return [sim_inp, out, sim_cr, cw, rs]


def _has_missing_rate_for_parts(
    parts: Sequence[int],
    rates: Sequence[Optional[Decimal]],
) -> bool:
    """Return True if any non-zero token bucket lacks a vendor rate."""
    return any(part > 0 and rate is None for part, rate in zip(parts, rates))


def _prompt_cache_hit_pct(inp: int, cache_read: int) -> Optional[float]:
    prompt_total = inp + cache_read
    if prompt_total <= 0:
        return None
    return _safe_round_decimal(Decimal(cache_read) * _HUNDRED / Decimal(prompt_total), 2)


def _attach_cache_simulation(
    report: Dict[str, Any],
    *,
    actual_inp: int,
    actual_cr: int,
    sim_inp: int,
    sim_cr: int,
    target_pct: Decimal,
) -> None:
    sim_pct = _safe_round_decimal(target_pct, 4)
    actual_pct = _prompt_cache_hit_pct(actual_inp, actual_cr)
    report["simulated_cache_hit_pct"] = sim_pct
    report["actual_cache_hit_pct"] = actual_pct
    report["cache_simulation"] = {
        "simulated_cache_hit_pct": sim_pct,
        "actual_cache_hit_pct": actual_pct,
        "prompt_tokens": actual_inp + actual_cr,
        "actual_input_tokens": actual_inp,
        "actual_cache_read_tokens": actual_cr,
        "simulated_input_tokens": sim_inp,
        "simulated_cache_read_tokens": sim_cr,
    }


def _coerce_cache_sweep_points(
    points: Optional[Sequence[Union[int, float, Decimal]]],
) -> List[Decimal]:
    """Validate, deduplicate, and sort cache-hit sweep percentages ascending."""
    if points is None:
        return [Decimal(p) for p in DEFAULT_CACHE_SWEEP_POINTS]
    if isinstance(points, (str, bytes, bytearray, dict)):
        raise ValueError(f"invalid cache sweep points: {points!r}")
    try:
        raw_items = list(points)
    except TypeError as exc:
        raise ValueError(f"invalid cache sweep points: {points!r}") from exc
    if not raw_items:
        raise ValueError("cache sweep points must not be empty")
    seen: Dict[Decimal, Decimal] = {}
    for item in raw_items:
        if isinstance(item, bool) or not isinstance(item, (int, float, Decimal)):
            raise ValueError(f"invalid cache sweep point: {item!r}")
        if isinstance(item, Decimal):
            val = item
        else:
            try:
                val = Decimal(str(item))
            except InvalidOperation as exc:
                raise ValueError(f"invalid cache sweep point: {item!r}") from exc
        if not val.is_finite() or val < 0 or val > _HUNDRED:
            raise ValueError(f"invalid cache sweep point: {item!r}")
        if val == 0:
            val = Decimal(0)
        if val not in seen:
            seen[val] = val
    return sorted(seen.values())


def _format_point_pct(pct: Decimal) -> Union[int, float]:
    if pct == pct.to_integral_value():
        return int(pct)
    rounded = _safe_round_decimal(pct, 4)
    return 0.0 if rounded is None else rounded


def _fmt_sweep_point_label(value: Union[int, float]) -> str:
    if isinstance(value, int):
        return f"{value}%"
    if value == int(value):
        return f"{int(value)}%"
    text = f"{value:.4f}".rstrip("0").rstrip(".")
    return f"{text}%"


def _summarize_cache_sweep_totals(
    rows: Sequence[Dict[str, Any]],
    sweep_points: Sequence[Decimal],
    exact_map: Optional[Dict[str, Tuple[Optional[Decimal], List[Optional[Decimal]]]]] = None,
) -> Dict[str, Any]:
    """Summarize exact Decimal totals across displayed cache-sweep rows."""
    row_count = len(rows)
    all_rows_complete = all(bool(r.get("complete")) for r in rows)
    actual_all_complete = row_count > 0 and all(r.get("actual_cost_usd") is not None for r in rows)

    if row_count == 0:
        actual_total_usd: Optional[float] = 0.0
    elif actual_all_complete:
        if exact_map is not None:
            actual_sum = sum(
                (exact_map[r["model"]][0] for r in rows if exact_map[r["model"]][0] is not None),
                Decimal(0),
            )
        else:
            actual_sum = sum(
                (Decimal(str(r["actual_cost_usd"])) for r in rows),
                Decimal(0),
            )
        actual_total_usd = _safe_round_decimal(actual_sum, 6)
    else:
        actual_total_usd = None

    point_totals: List[Dict[str, Any]] = []
    exact_point_totals: List[Optional[Decimal]] = []
    for idx, pct_dec in enumerate(sweep_points):
        pct_out = _format_point_pct(pct_dec)
        pt_complete = all(bool(r["points"][idx]["complete"]) for r in rows)
        if row_count == 0:
            pt_sum: Optional[Decimal] = Decimal(0)
            pt_cost_usd: Optional[float] = 0.0
            delta_usd: Optional[float] = 0.0
        elif pt_complete:
            if exact_map is not None:
                pt_sum = sum(
                    (exact_map[r["model"]][1][idx] for r in rows if exact_map[r["model"]][1][idx] is not None),
                    Decimal(0),
                )
            else:
                pt_sum = sum(
                    (Decimal(str(r["points"][idx]["cost_usd"])) for r in rows),
                    Decimal(0),
                )
            pt_cost_usd = _safe_round_decimal(pt_sum, 6)
            if actual_all_complete:
                if exact_map is not None:
                    act_sum = sum(
                        (exact_map[r["model"]][0] for r in rows if exact_map[r["model"]][0] is not None),
                        Decimal(0),
                    )
                else:
                    act_sum = sum(
                        (Decimal(str(r["actual_cost_usd"])) for r in rows),
                        Decimal(0),
                    )
                delta_usd = _safe_round_decimal(pt_sum - act_sum, 6)
            else:
                delta_usd = None
        else:
            pt_sum = None
            pt_cost_usd = None
            delta_usd = None
        exact_point_totals.append(pt_sum)
        point_totals.append({
            "cache_hit_pct": pct_out,
            "cost_usd": pt_cost_usd,
            "delta_vs_actual_usd": delta_usd,
            "complete": pt_complete,
        })

    if row_count == 0:
        max_savings_usd: Optional[float] = 0.0
        max_savings_pct: Optional[float] = None
    elif (
        exact_point_totals
        and exact_point_totals[0] is not None
        and exact_point_totals[-1] is not None
    ):
        lo_total = exact_point_totals[0]
        hi_total = exact_point_totals[-1]
        savings_dec = lo_total - hi_total
        max_savings_usd = _safe_round_decimal(savings_dec, 6)
        max_savings_pct = (
            _safe_round_decimal(savings_dec / lo_total * _HUNDRED, 2)
            if lo_total > 0
            else None
        )
    else:
        max_savings_usd = None
        max_savings_pct = None

    return {
        "row_count": row_count,
        "complete": all_rows_complete,
        "partial": not all_rows_complete,
        "actual_cost_usd": actual_total_usd,
        "points": point_totals,
        "max_savings_usd": max_savings_usd,
        "max_savings_pct": max_savings_pct,
    }


def compute_cache_sweep(
    workload_parts: Sequence[int],
    models: Sequence[str],
    rates_table: Dict[str, List[Optional[Decimal]]],
    builtin_rates: Dict[str, List[Optional[Decimal]]],
    builtin_entries: Dict[str, Dict[str, Any]],
    catalog: Optional[Dict[str, Any]],
    *,
    overrides: Optional[Dict[str, List[Optional[Decimal]]]] = None,
    points: Optional[Sequence[Union[int, float, Decimal]]] = None,
    _exact_out: Optional[Dict[str, Tuple[Optional[Decimal], List[Optional[Decimal]]]]] = None,
) -> Dict[str, Any]:
    """Compute exact Decimal prompt-cache hit-rate sensitivity curves.

    Reuses ``_apply_cache_hit`` conservation over ``input + cache_read`` tokens
    and ``_has_missing_rate_for_parts`` honest pricing so missing vendor rate
    slots are never silently treated as ``$0``.
    """
    if isinstance(workload_parts, (str, bytes)) or len(workload_parts) != len(PART_NAMES):
        raise ValueError(f"invalid workload_parts: expected {len(PART_NAMES)} integers")
    parts: List[int] = []
    for raw_part in workload_parts:
        if isinstance(raw_part, bool) or not isinstance(raw_part, int) or raw_part < 0:
            raise ValueError(f"invalid workload_parts entry: {raw_part!r}")
        parts.append(raw_part)

    sweep_points = _coerce_cache_sweep_points(points)
    points_pct_out = [_format_point_pct(p) for p in sweep_points]
    actual_inp = parts[0]
    actual_cr = parts[2]
    cacheable_tokens = actual_inp + actual_cr
    actual_cache_hit_pct = _prompt_cache_hit_pct(actual_inp, actual_cr)

    candidate_models = _dedupe_keep_order(models)
    exact_map: Dict[str, Tuple[Optional[Decimal], List[Optional[Decimal]]]] = {}
    rows: List[Dict[str, Any]] = []

    for model in candidate_models:
        rates, rate_source, vendor = _resolve_model_rates(
            model, rates_table, builtin_rates, builtin_entries, catalog,
            overrides=overrides,
        )
        known = rates is not None and len(rates) == len(PART_NAMES)
        if not known:
            actual_missing: List[str] = []
            actual_cost_dec: Optional[Decimal] = None
            actual_complete = False
        else:
            assert rates is not None
            actual_missing = [
                slot_name
                for slot_name, tokens, rate in zip(PART_NAMES, parts, rates)
                if tokens > 0 and rate is None
            ]
            if _has_missing_rate_for_parts(parts, rates):
                actual_cost_dec = None
                actual_complete = False
            else:
                actual_cost_dec = sum(
                    (Decimal(tokens) * rate for tokens, rate in zip(parts, rates)
                     if tokens > 0 and rate is not None),
                    Decimal(0),
                ) / _MILLION
                actual_complete = True

        point_entries: List[Dict[str, Any]] = []
        point_exact_costs: List[Optional[Decimal]] = []
        unpriced_points: List[Union[int, float]] = []
        missing_union = set(actual_missing)

        for pct_dec, pct_out in zip(sweep_points, points_pct_out):
            if not known:
                pt_missing: List[str] = []
                pt_complete = False
                pt_cost_dec: Optional[Decimal] = None
            else:
                assert rates is not None
                sim_parts = _apply_cache_hit(parts, pct_dec)
                pt_missing = [
                    slot_name
                    for slot_name, tokens, rate in zip(PART_NAMES, sim_parts, rates)
                    if tokens > 0 and rate is None
                ]
                missing_union.update(pt_missing)
                if _has_missing_rate_for_parts(sim_parts, rates):
                    pt_complete = False
                    pt_cost_dec = None
                else:
                    pt_complete = True
                    pt_cost_dec = sum(
                        (Decimal(tokens) * rate for tokens, rate in zip(sim_parts, rates)
                         if tokens > 0 and rate is not None),
                        Decimal(0),
                    ) / _MILLION

            if not pt_complete:
                unpriced_points.append(pct_out)

            delta_vs_actual_usd: Optional[float] = None
            if pt_cost_dec is not None and actual_cost_dec is not None:
                delta_vs_actual_usd = _safe_round_decimal(pt_cost_dec - actual_cost_dec, 6)

            point_exact_costs.append(pt_cost_dec)
            point_entries.append({
                "cache_hit_pct": pct_out,
                "cost_usd": _safe_round_decimal(pt_cost_dec, 6) if pt_cost_dec is not None else None,
                "delta_vs_actual_usd": delta_vs_actual_usd,
                "complete": pt_complete,
                "missing_parts": pt_missing,
            })

        lo_cost = point_exact_costs[0] if point_exact_costs else None
        hi_cost = point_exact_costs[-1] if point_exact_costs else None
        if lo_cost is not None and hi_cost is not None:
            savings_dec = lo_cost - hi_cost
            max_savings_usd: Optional[float] = _safe_round_decimal(savings_dec, 6)
            max_savings_pct: Optional[float] = (
                _safe_round_decimal(savings_dec / lo_cost * _HUNDRED, 2)
                if lo_cost > 0
                else None
            )
        else:
            max_savings_usd = None
            max_savings_pct = None

        row_complete = bool(known and actual_complete and all(p["complete"] for p in point_entries))
        missing_ordered = [slot for slot in PART_NAMES if slot in missing_union]
        exact_map[model] = (actual_cost_dec, point_exact_costs)
        if _exact_out is not None:
            _exact_out[model] = (actual_cost_dec, point_exact_costs)

        rows.append({
            "model": model,
            "label": model,
            "vendor": vendor,
            "known": known,
            "rate_source": rate_source,
            "complete": row_complete,
            "missing_parts": missing_ordered,
            "unpriced_points": unpriced_points,
            "cacheable_tokens": cacheable_tokens,
            "actual_cache_hit_pct": actual_cache_hit_pct,
            "actual_cost_usd": _safe_round_decimal(actual_cost_dec, 6) if actual_cost_dec is not None else None,
            "points": point_entries,
            "max_savings_usd": max_savings_usd,
            "max_savings_pct": max_savings_pct,
        })

    totals = _summarize_cache_sweep_totals(rows, sweep_points, exact_map=exact_map)
    return {
        "points_pct": points_pct_out,
        "cacheable_tokens": cacheable_tokens,
        "actual_cache_hit_pct": actual_cache_hit_pct,
        "complete": totals["complete"],
        "partial": totals["partial"],
        "models": rows,
        "totals": totals,
    }


def _parse_ratio_value(raw: str) -> Optional[Decimal]:
    if not isinstance(raw, str) or not raw or not raw.isascii() or "_" in raw:
        return None
    if raw != raw.strip():
        return None
    try:
        value = Decimal(raw)
    except InvalidOperation:
        return None
    if not value.is_finite():
        return None
    if value < _MIN_ROUTE_RATIO or value > _MAX_ROUTE_RATIO:
        return None
    return value


def _coerce_ratio(ratio: Union[Decimal, int, float, str, None]) -> Decimal:
    if ratio is None:
        return _DEFAULT_ROUTE_RATIO
    if isinstance(ratio, bool):
        raise ValueError(f"invalid ratio: {ratio!r}")
    if isinstance(ratio, Decimal):
        val = ratio
    elif isinstance(ratio, str):
        parsed = _parse_ratio_value(ratio)
        if parsed is None:
            raise ValueError(f"invalid ratio: {ratio!r}")
        return parsed
    elif isinstance(ratio, (int, float)):
        try:
            val = Decimal(str(ratio))
        except InvalidOperation as exc:
            raise ValueError(f"invalid ratio: {ratio!r}") from exc
    else:
        raise ValueError(f"invalid ratio: {ratio!r}")
    if not val.is_finite() or val < _MIN_ROUTE_RATIO or val > _MAX_ROUTE_RATIO:
        raise ValueError(f"invalid ratio: {ratio!r}")
    return val


def _has_bad_plan_chars(text: str) -> bool:
    """Reject control, format, line-separator, and fullwidth characters."""
    for ch in text:
        code = ord(ch)
        if code < 0x20 or code == 0x7F:
            return True
        if unicodedata.category(ch) in ("Cc", "Cf", "Zl", "Zp"):
            return True
        if unicodedata.east_asian_width(ch) == "F":
            return True
    return False


def _parse_plan_spec(
    raw: str,
    valid_sources: Optional[Sequence[str]] = None,
) -> Optional[Dict[str, Any]]:
    """Parse ``NAME=USD`` or ``SOURCE:NAME=USD`` strictly as positive ASCII Decimal."""
    if not isinstance(raw, str) or not raw:
        return None
    if _has_bad_plan_chars(raw):
        return None
    lhs, sep, price_raw = raw.partition("=")
    if not sep or not price_raw:
        return None
    if not price_raw.isascii() or not _PLAN_PRICE_RE.fullmatch(price_raw):
        return None
    try:
        price_dec = Decimal(price_raw)
    except InvalidOperation:
        return None
    if not price_dec.is_finite() or price_dec <= 0:
        return None
    if price_dec < _PLAN_MIN_PRICE_USD or price_dec > _PLAN_MAX_PRICE_USD:
        return None
    price_f = float(price_dec)
    if not math.isfinite(price_f) or round(price_f, 6) <= 0.0:
        return None

    source: Optional[str] = None
    name_raw = lhs
    if ":" in lhs:
        src_raw, _colon, name_raw = lhs.partition(":")
        if src_raw != src_raw.strip():
            return None
        src_clean = src_raw.lower()
        if not src_clean or not src_clean.isascii() or not _PLAN_SOURCE_RE.fullmatch(src_clean):
            return None
        if valid_sources is not None and src_clean not in valid_sources:
            return None
        source = src_clean

    name_clean = name_raw.strip()
    if not name_clean or len(name_clean) > _PLAN_MAX_NAME_LEN:
        return None

    return {
        "source": source,
        "name": name_clean,
        "monthly_price_usd": price_dec,
        "reference": False,
    }


def _coerce_plan_specs(
    plans: Sequence[Union[str, Dict[str, Any]]],
    valid_sources: Optional[Sequence[str]] = None,
) -> List[Dict[str, Any]]:
    """Validate and deduplicate programmatic plan specifications."""
    parsed_list: List[Dict[str, Any]] = []
    seen = set()
    for item in plans:
        if isinstance(item, str):
            parsed = _parse_plan_spec(item, valid_sources=valid_sources)
            if parsed is None:
                raise ValueError(f"invalid plan spec: {item!r}")
        elif isinstance(item, dict):
            raw_src = item.get("source")
            if raw_src is None or raw_src == "":
                src_clean: Optional[str] = None
            elif isinstance(raw_src, str):
                if _has_bad_plan_chars(raw_src) or raw_src != raw_src.strip():
                    raise ValueError(f"invalid plan source: {raw_src!r}")
                src_clean = raw_src.lower()
                if not src_clean.isascii() or not _PLAN_SOURCE_RE.fullmatch(src_clean):
                    raise ValueError(f"invalid plan source: {raw_src!r}")
                if valid_sources is not None and src_clean not in valid_sources:
                    raise ValueError(f"invalid plan source: {raw_src!r}")
            else:
                raise ValueError(f"invalid plan source: {raw_src!r}")
            raw_name = item.get("name")
            if not isinstance(raw_name, str) or _has_bad_plan_chars(raw_name):
                raise ValueError(f"invalid plan name: {raw_name!r}")
            name_clean = raw_name.strip()
            if not name_clean or len(name_clean) > _PLAN_MAX_NAME_LEN:
                raise ValueError(f"invalid plan name: {raw_name!r}")
            raw_price = item.get("monthly_price_usd")
            if isinstance(raw_price, bool):
                raise ValueError(f"invalid plan price: {raw_price!r}")
            if isinstance(raw_price, Decimal):
                price_dec = raw_price
            elif isinstance(raw_price, str):
                if _has_bad_plan_chars(raw_price) or not raw_price.isascii() or not _PLAN_PRICE_RE.fullmatch(raw_price):
                    raise ValueError(f"invalid plan price: {raw_price!r}")
                try:
                    price_dec = Decimal(raw_price)
                except InvalidOperation as exc:
                    raise ValueError(f"invalid plan price: {raw_price!r}") from exc
            elif isinstance(raw_price, (int, float)):
                if isinstance(raw_price, float) and not math.isfinite(raw_price):
                    raise ValueError(f"invalid plan price: {raw_price!r}")
                try:
                    price_dec = Decimal(str(raw_price))
                except InvalidOperation as exc:
                    raise ValueError(f"invalid plan price: {raw_price!r}") from exc
            else:
                raise ValueError(f"invalid plan price: {raw_price!r}")
            if (
                not price_dec.is_finite()
                or price_dec <= 0
                or price_dec < _PLAN_MIN_PRICE_USD
                or price_dec > _PLAN_MAX_PRICE_USD
            ):
                raise ValueError(f"invalid plan price: {raw_price!r}")
            price_f = float(price_dec)
            if not math.isfinite(price_f) or round(price_f, 6) <= 0.0:
                raise ValueError(f"invalid plan price: {raw_price!r}")
            parsed = {
                "source": src_clean,
                "name": name_clean,
                "monthly_price_usd": price_dec,
                "reference": bool(item.get("reference", False)),
            }
        else:
            raise ValueError(f"invalid plan spec: {item!r}")

        dedupe_key = (parsed["source"], parsed["name"], parsed["monthly_price_usd"])
        if dedupe_key not in seen:
            seen.add(dedupe_key)
            parsed_list.append(parsed)
    return parsed_list


def _safe_round_decimal(value: Decimal, digits: int) -> Optional[float]:
    if not value.is_finite():
        return None
    try:
        raw_f = float(value)
    except OverflowError:
        return None
    if not math.isfinite(raw_f):
        return None
    rounded = round(raw_f, digits)
    if not math.isfinite(rounded):
        return None
    return 0.0 if rounded == 0 else rounded


def _plan_verdict(multiplier: Decimal) -> str:
    if multiplier >= _ROI_WIN_THRESHOLD:
        return "subscription_wins"
    if multiplier <= _ROI_LOSE_THRESHOLD:
        return "api_cheaper"
    return "breakeven"


def _parse_date_bound(raw: str, today: date, *, bound: str) -> Optional[str]:
    if not isinstance(raw, str) or not raw.strip():
        return None
    from . import cli as cli_module

    try:
        parsed = cli_module.parse_relative_date(raw.strip(), today, bound=bound)
    except ValueError:
        return None
    return parsed.isoformat() if isinstance(parsed, date) else None


class _UnpricedRouteError(ValueError):
    """Raised when a --route target model has no pricing data."""


def _resolve_route_target(
    route_model: str,
    rates_table: Dict[str, List[Optional[Decimal]]],
    builtin_rates: Dict[str, List[Optional[Decimal]]],
    builtin_entries: Dict[str, Dict[str, Any]],
    catalog: Optional[Dict[str, Any]],
    overrides: Optional[Dict[str, List[Optional[Decimal]]]] = None,
) -> Tuple[List[Optional[Decimal]], Optional[str], Optional[str]]:
    rates, rate_source, vendor = _resolve_model_rates(
        route_model, rates_table, builtin_rates, builtin_entries, catalog,
        overrides=overrides,
    )
    if rates is None or len(rates) != len(PART_NAMES) or all(r is None for r in rates):
        raise _UnpricedRouteError(f"unpriced route target: {route_model}")
    return rates, rate_source, vendor


def _dedupe_keep_order(items: Sequence[str]) -> List[str]:
    seen = set()
    out: List[str] = []
    for item in items:
        if item not in seen:
            seen.add(item)
            out.append(item)
    return out


def _resolve_model_rates(
    model: str,
    rates_table: Dict[str, List[Optional[Decimal]]],
    builtin_rates: Dict[str, List[Optional[Decimal]]],
    builtin_entries: Dict[str, Dict[str, Any]],
    catalog: Optional[Dict[str, Any]],
    overrides: Optional[Dict[str, List[Optional[Decimal]]]] = None,
) -> Tuple[Optional[List[Optional[Decimal]]], Optional[str], Optional[str]]:
    """Resolve ``(rates, rate_source, vendor)`` strictly read-only."""
    from . import pricing_catalog, pricing_overrides

    if overrides and model in overrides:
        return overrides[model], pricing_overrides.OVERRIDE_CATALOG_ID, pricing_overrides.OVERRIDE_VENDOR

    def _vendor_for(name: str) -> Optional[str]:
        entry = builtin_entries.get(name)
        if entry is not None:
            v = entry.get("vendor")
            if isinstance(v, str) and v:
                return v
        if isinstance(catalog, dict):
            cat_entry = pricing_catalog.lookup_catalog_entry(catalog, name)
            if cat_entry is not None:
                v = cat_entry.get("vendor")
                if isinstance(v, str) and v:
                    return v
        return None

    if model in builtin_rates:
        return builtin_rates[model], "builtin", _vendor_for(model)
    if model in rates_table:
        return rates_table[model], "catalog", _vendor_for(model)

    # First-party provider prefix fallback (e.g. anthropic/claude-opus-5.5),
    # matching pricing_catalog.lookup_catalog_entry's vendor guard.
    bare = pricing_catalog.first_party_bare_name(model)
    if bare:
        if overrides and bare in overrides:
            return overrides[bare], pricing_overrides.OVERRIDE_CATALOG_ID, pricing_overrides.OVERRIDE_VENDOR
        prefix = model.partition("/")[0].lower()
        if bare in builtin_rates:
            vendor = _vendor_for(bare)
            if vendor and vendor.lower() == prefix:
                return builtin_rates[bare], "builtin", vendor
        if bare in rates_table:
            vendor = _vendor_for(bare)
            if vendor and vendor.lower() == prefix:
                return rates_table[bare], "catalog", vendor
    return None, None, None


def _simulate_model(
    model: str,
    workload_parts: Sequence[int],
    actual_cost: Optional[Decimal],
    rates_table: Dict[str, List[Optional[Decimal]]],
    builtin_rates: Dict[str, List[Optional[Decimal]]],
    builtin_entries: Dict[str, Dict[str, Any]],
    catalog: Optional[Dict[str, Any]],
    overrides: Optional[Dict[str, List[Optional[Decimal]]]] = None,
    exact_costs: Optional[Dict[str, Decimal]] = None,
) -> Dict[str, Any]:
    rates, rate_source, vendor = _resolve_model_rates(
        model, rates_table, builtin_rates, builtin_entries, catalog,
        overrides=overrides,
    )
    if rates is None or len(rates) != len(PART_NAMES):
        return {
            "model": model,
            "label": model,
            "vendor": None,
            "known": False,
            "rate_source": None,
            "complete": False,
            "missing_parts": [],
            "rates_per_m": None,
            "simulated_cost_usd": None,
            "delta_usd": None,
            "delta_pct": None,
        }

    missing_parts: List[str] = []
    sim_cost = Decimal(0)
    rates_per_m: Dict[str, Optional[float]] = {}
    for slot_name, tokens, rate in zip(PART_NAMES, workload_parts, rates):
        if rate is None:
            rates_per_m[slot_name] = None
            if tokens > 0:
                missing_parts.append(slot_name)
        else:
            rates_per_m[slot_name] = float(rate)
            if tokens > 0:
                sim_cost += Decimal(tokens) * rate / _MILLION

    complete = len(missing_parts) == 0
    if exact_costs is not None:
        exact_costs[model] = sim_cost
    sim_cost_f = round(float(sim_cost), 6)
    delta_usd: Optional[float] = None
    delta_pct: Optional[float] = None
    if actual_cost is not None:
        delta_usd = round(float(sim_cost - actual_cost), 6)
        if actual_cost > 0:
            delta_pct = round(float((sim_cost - actual_cost) / actual_cost * Decimal(100)), 1)

    return {
        "model": model,
        "label": model,
        "vendor": vendor,
        "known": True,
        "rate_source": rate_source,
        "complete": complete,
        "missing_parts": missing_parts,
        "rates_per_m": rates_per_m,
        "simulated_cost_usd": sim_cost_f,
        "delta_usd": delta_usd,
        "delta_pct": delta_pct,
    }


def _demo_records(today: date, tz_obj: tzinfo) -> List[Dict[str, Any]]:
    """Return a deterministic sample workload with cache & reasoning tokens."""
    def _rec(days_ago: int, source: str, model: str, inp: int, out: int,
             cr: int, cw: int, rs: int) -> Dict[str, Any]:
        day = today - timedelta(days=days_ago)
        dt = datetime(day.year, day.month, day.day, 10, 0, tzinfo=tz_obj)
        total = inp + out + cr + cw + rs
        return {
            "source": source,
            "ts": dt.isoformat(),
            "date": day.isoformat(),
            "model": model,
            "input": inp,
            "output": out,
            "cache_read": cr,
            "cache_write": cw,
            "reasoning": rs,
            "total": total,
            "billing": {
                "v": 1,
                "present": {
                    "input": True, "output": True,
                    "cache_read": True, "cache_write": True, "thoughts": True,
                },
                "raw": {
                    "input": inp, "output": out,
                    "cache_read": cr, "cache_write": cw, "thoughts": rs,
                },
                "parts": [inp, out, cr, cw, rs],
                "uncertain": False,
                "reasons": [],
            },
        }

    return [
        _rec(0, "claude", "claude-sonnet-5.5", 180_000, 62_000, 1_400_000, 140_000, 0),
        _rec(1, "claude", "claude-opus-5.5", 95_000, 38_000, 820_000, 80_000, 0),
        _rec(2, "gemini", "gemini-4-neon", 120_000, 44_000, 560_000, 0, 28_000),
        _rec(3, "codex", "gpt-6.2-sol", 110_000, 36_000, 640_000, 50_000, 0),
        _rec(4, "opencode", "deepseek-v4.1-flash", 140_000, 55_000, 420_000, 0, 19_000),
    ]


def _source_label(source: str) -> str:
    from . import sources as source_registry

    entry = source_registry.BY_NAME.get(source)
    return entry.label if entry is not None else (source or "unknown")


def _extract_replay_parts(record: Dict[str, Any], readers_mod: Any) -> Tuple[List[int], int]:
    b_parts, uncertain = readers_mod.billing_view(record)
    if not uncertain:
        replay_parts = list(b_parts)
    else:
        replay_parts = [
            _safe_int(record.get("input")),
            _safe_int(record.get("output")),
            _safe_int(record.get("cache_read")),
            _safe_int(record.get("cache_write")),
            _reasoning_tokens(record),
        ]
    rec_total = _safe_int(record.get("total"))
    if rec_total == 0 and any(replay_parts):
        rec_total = sum(replay_parts)
    return replay_parts, rec_total


def _filter_window_records(
    records: Sequence[Dict[str, Any]],
    *,
    allowed_sources: Optional[set],
    since: Optional[str],
    until: Optional[str],
    tz_obj: tzinfo,
) -> Tuple[List[Tuple[Dict[str, Any], str, str]], Optional[str], Optional[str]]:
    min_guard = (date.fromisoformat(since) - timedelta(days=1)).isoformat() if since else None
    max_guard = (date.fromisoformat(until) + timedelta(days=1)).isoformat() if until else None
    min_day: Optional[str] = None
    max_day: Optional[str] = None
    matched: List[Tuple[Dict[str, Any], str, str]] = []

    for record in records:
        if not isinstance(record, dict):
            continue
        source = str(record.get("source") or "unknown")
        if allowed_sources is not None and source not in allowed_sources:
            continue

        raw_ts = record.get("ts")
        if not (isinstance(raw_ts, str) and raw_ts):
            raw_date = record.get("date")
            if isinstance(raw_date, str) and len(raw_date) == 10:
                if min_guard and raw_date < min_guard:
                    continue
                if max_guard and raw_date > max_guard:
                    continue

        rec_day = _local_day(record, tz=tz_obj)
        if not rec_day:
            continue
        if since is not None and rec_day < since:
            continue
        if until is not None and rec_day > until:
            continue

        if min_day is None or rec_day < min_day:
            min_day = rec_day
        if max_day is None or rec_day > max_day:
            max_day = rec_day
        matched.append((record, source, rec_day))

    return matched, min_day, max_day


def _cache_hit_rate(inp: int, cache_read: int, cache_write: int) -> Optional[float]:
    denom = inp + cache_read + cache_write
    if denom <= 0:
        return None
    return round(float(Decimal(cache_read) / Decimal(denom)), 6)


def _compute_period_bounds(
    since: Optional[str],
    until: Optional[str],
    days: Optional[int],
    min_day: Optional[str],
    max_day: Optional[str],
    anchor: date,
) -> Tuple[str, str, int]:
    if since is not None and until is None:
        period_start = since
        period_end = max(since, max_day or anchor.isoformat())
        computed_days = days if days is not None else (
            (date.fromisoformat(period_end) - date.fromisoformat(period_start)).days + 1
        )
        return period_start, period_end, computed_days
    if since is None and until is not None:
        period_start = min(min_day, until) if min_day is not None else until
        period_end = until
        computed_days = days if days is not None else (
            (date.fromisoformat(period_end) - date.fromisoformat(period_start)).days + 1
        )
        return period_start, period_end, computed_days
    period_start = since if since is not None else (min_day or anchor.isoformat())
    period_end = until if until is not None else (max_day or anchor.isoformat())
    if days is None and min_day and max_day:
        computed_days = (date.fromisoformat(max_day) - date.fromisoformat(min_day)).days + 1
    else:
        computed_days = days if days is not None else 0
    return period_start, period_end, computed_days


def _build_tool_rows(
    matched: Sequence[Tuple[Dict[str, Any], str, str]],
    rates_table: Dict[str, List[Optional[Decimal]]],
    outcomes_mod: Any,
    readers_mod: Any,
) -> Tuple[List[Dict[str, Any]], List[int], int, int, Decimal, int, int, int, set]:
    parts_acc = [0, 0, 0, 0, 0]
    total_tokens = 0
    requests = 0
    actual_cost_dec = Decimal(0)
    actual_priced_requests = 0
    actual_priced_tokens = 0
    actual_unpriced_tokens = 0
    actual_models_seen = set()

    buckets: Dict[str, Dict[str, Any]] = {}
    for record, source, _rec_day in matched:
        requests += 1
        rec_model = str(record.get("model") or "unknown")
        actual_models_seen.add(rec_model)

        replay_parts, rec_total = _extract_replay_parts(record, readers_mod)
        for idx in range(5):
            parts_acc[idx] += replay_parts[idx]
        total_tokens += rec_total

        bucket = buckets.get(source)
        if bucket is None:
            bucket = {
                "source": source,
                "calls": 0,
                "priced_calls": 0,
                "unpriced_calls": 0,
                "parts": [0, 0, 0, 0, 0],
                "total_tokens": 0,
                "priced_tokens": 0,
                "unpriced_tokens": 0,
                "cost_dec": Decimal(0),
                "model_tokens": {},
                "model_calls": {},
            }
            buckets[source] = bucket

        bucket["calls"] += 1
        for idx in range(5):
            bucket["parts"][idx] += replay_parts[idx]
        bucket["total_tokens"] += rec_total
        bucket["model_tokens"][rec_model] = bucket["model_tokens"].get(rec_model, 0) + rec_total
        bucket["model_calls"][rec_model] = bucket["model_calls"].get(rec_model, 0) + 1

        priced_parts, resolved_rates = outcomes_mod._model_rates(record, rates_table)
        if priced_parts is not None and resolved_rates is not None:
            actual_priced_requests += 1
            actual_priced_tokens += rec_total
            rec_cost = sum(
                (Decimal(part) * rate for part, rate in zip(priced_parts, resolved_rates)
                 if rate is not None and part),
                Decimal(0),
            ) / _MILLION
            actual_cost_dec += rec_cost
            bucket["priced_calls"] += 1
            bucket["priced_tokens"] += rec_total
            bucket["cost_dec"] += rec_cost
        else:
            actual_unpriced_tokens += rec_total
            bucket["unpriced_calls"] += 1
            bucket["unpriced_tokens"] += rec_total

    tool_rows: List[Dict[str, Any]] = []
    for source, b in buckets.items():
        inp, out, cr, cw, rs = b["parts"]
        calls = b["calls"]
        priced_calls = b["priced_calls"]
        unpriced_calls = b["unpriced_calls"]
        priced_tokens = b["priced_tokens"]
        unpriced_tokens = b["unpriced_tokens"]
        b_total = b["total_tokens"]
        cost_dec: Decimal = b["cost_dec"]

        if calls == 0:
            pricing_status = "empty"
        elif priced_calls == 0:
            pricing_status = "unpriced"
        elif unpriced_calls == 0:
            pricing_status = "full"
        else:
            pricing_status = "partial"

        if priced_calls > 0:
            cost_usd: Optional[float] = round(float(cost_dec), 6)
            cost_per_call: Optional[float] = round(float(cost_dec / Decimal(priced_calls)), 6)
            cost_per_1m: Optional[float] = (
                round(float(cost_dec * _MILLION / Decimal(priced_tokens)), 6)
                if priced_tokens > 0
                else None
            )
        else:
            cost_usd = None
            cost_per_call = None
            cost_per_1m = None

        tokens_per_call: Optional[float] = (
            round(float(Decimal(b_total) / Decimal(calls)), 1) if calls > 0 else None
        )

        top_model: Optional[str] = None
        if b["model_tokens"]:
            top_model = min(
                b["model_tokens"].keys(),
                key=lambda m: (-b["model_tokens"][m], -b["model_calls"][m], m),
            )

        tool_rows.append({
            "source": source,
            "label": _source_label(source),
            "calls": calls,
            "priced_calls": priced_calls,
            "unpriced_calls": unpriced_calls,
            "input_tokens": inp,
            "output_tokens": out,
            "cache_read_tokens": cr,
            "cache_write_tokens": cw,
            "reasoning_tokens": rs,
            "total_tokens": b_total,
            "priced_tokens": priced_tokens,
            "unpriced_tokens": unpriced_tokens,
            "cache_hit_rate": _cache_hit_rate(inp, cr, cw),
            "pricing_status": pricing_status,
            "cost_usd": cost_usd,
            "cost_per_1m_tokens": cost_per_1m,
            "cost_per_call": cost_per_call,
            "tokens_per_call": tokens_per_call,
            "top_model": top_model,
        })

    return (
        tool_rows,
        parts_acc,
        total_tokens,
        requests,
        actual_cost_dec,
        actual_priced_requests,
        actual_priced_tokens,
        actual_unpriced_tokens,
        actual_models_seen,
    )


def _build_route_report(
    matched: Sequence[Tuple[Dict[str, Any], str, str]],
    *,
    route_model: str,
    ratio_dec: Decimal,
    target_rates: List[Optional[Decimal]],
    target_rate_source: Optional[str],
    target_vendor: Optional[str],
    rates_table: Dict[str, List[Optional[Decimal]]],
    outcomes_mod: Any,
    readers_mod: Any,
    sort: str,
    top: Optional[int],
    period: str,
    period_start: str,
    period_end: str,
    computed_days: int,
    tz_label: str,
    demo: bool,
    allowed_sources: Optional[set],
    cache_hit: Optional[Decimal] = None,
) -> Dict[str, Any]:
    parts_acc = [0, 0, 0, 0, 0]
    sim_inp_acc = 0
    sim_cr_acc = 0
    total_tokens = 0
    requests = 0
    actual_cost_dec = Decimal(0)
    baseline_cost_dec = Decimal(0)
    actual_priced_tokens = 0
    unpriced_calls = 0
    unpriced_tokens = 0
    actual_models_seen = set()
    priced_calls: List[Dict[str, Any]] = []

    for record, _source, _rec_day in matched:
        requests += 1
        rec_model = str(record.get("model") or "unknown")
        actual_models_seen.add(rec_model)

        replay_parts, rec_total = _extract_replay_parts(record, readers_mod)
        for idx in range(5):
            parts_acc[idx] += replay_parts[idx]
        total_tokens += rec_total
        if cache_hit is not None:
            replay_sim = _apply_cache_hit(replay_parts, cache_hit)
            sim_inp_acc += replay_sim[0]
            sim_cr_acc += replay_sim[2]

        priced_parts, resolved_rates = outcomes_mod._model_rates(record, rates_table)
        eff_parts = (
            _apply_cache_hit(priced_parts, cache_hit)
            if (priced_parts is not None and cache_hit is not None)
            else (list(priced_parts) if priced_parts is not None else None)
        )
        if (
            priced_parts is not None
            and resolved_rates is not None
            and eff_parts is not None
            and not _has_missing_rate_for_parts(eff_parts, resolved_rates)
        ):
            actual_call_cost = sum(
                (Decimal(part) * rate for part, rate in zip(priced_parts, resolved_rates)
                 if rate is not None and part),
                Decimal(0),
            ) / _MILLION
            actual_cost_dec += actual_call_cost
            if cache_hit is not None:
                orig_cost = sum(
                    (Decimal(part) * rate for part, rate in zip(eff_parts, resolved_rates)
                     if rate is not None and part),
                    Decimal(0),
                ) / _MILLION
            else:
                orig_cost = actual_call_cost
            actual_priced_tokens += rec_total
            baseline_cost_dec += orig_cost
            priced_calls.append({
                "model": rec_model,
                "ts": str(record.get("ts") or record.get("date") or ""),
                "parts": eff_parts,
                "output_tokens": int(eff_parts[1]),
                "total_tokens": rec_total,
                "orig_cost": orig_cost,
            })
        else:
            unpriced_calls += 1
            unpriced_tokens += rec_total

    # Deterministic lightness ranking: output tokens asc, total tokens asc,
    # then (model, ts) for stable tie-breaking.
    priced_calls.sort(key=lambda c: (c["output_tokens"], c["total_tokens"], c["model"], c["ts"]))
    n_priced = len(priced_calls)
    if n_priced > 0:
        raw_count = int((Decimal(n_priced) * ratio_dec).to_integral_value(rounding=ROUND_HALF_EVEN))
        candidate_light_calls = max(1, min(n_priced, raw_count))
    else:
        candidate_light_calls = 0

    hybrid_cost_dec = Decimal(0)
    routed_calls = 0
    kept_flagship_calls = 0
    already_cheaper_or_same = 0
    skipped_missing_rate_calls = 0
    target_missing_parts_set = set()
    by_model: Dict[str, Dict[str, Any]] = {}

    for idx, call in enumerate(priced_calls):
        orig_model = call["model"]
        bucket = by_model.get(orig_model)
        if bucket is None:
            bucket = {
                "model": orig_model,
                "total_calls": 0,
                "candidate_calls": 0,
                "routed_calls": 0,
                "kept_calls": 0,
                "already_cheaper_or_same": 0,
                "skipped_missing_rate_calls": 0,
                "baseline_cost_dec": Decimal(0),
                "hybrid_cost_dec": Decimal(0),
            }
            by_model[orig_model] = bucket

        orig_cost: Decimal = call["orig_cost"]
        bucket["total_calls"] += 1
        bucket["baseline_cost_dec"] += orig_cost

        effective_cost = orig_cost
        if idx < candidate_light_calls:
            bucket["candidate_calls"] += 1
            if orig_model == route_model:
                already_cheaper_or_same += 1
                bucket["already_cheaper_or_same"] += 1
                kept_flagship_calls += 1
                bucket["kept_calls"] += 1
            else:
                missing_parts = [
                    PART_NAMES[slot_idx]
                    for slot_idx, (tok, rate) in enumerate(zip(call["parts"], target_rates))
                    if tok > 0 and rate is None
                ]
                if missing_parts:
                    target_missing_parts_set.update(missing_parts)
                    skipped_missing_rate_calls += 1
                    bucket["skipped_missing_rate_calls"] += 1
                    kept_flagship_calls += 1
                    bucket["kept_calls"] += 1
                else:
                    target_cost = sum(
                        (Decimal(part) * rate for part, rate in zip(call["parts"], target_rates)
                         if rate is not None and part),
                        Decimal(0),
                    ) / _MILLION
                    if target_cost < orig_cost:
                        routed_calls += 1
                        bucket["routed_calls"] += 1
                        effective_cost = target_cost
                    else:
                        already_cheaper_or_same += 1
                        bucket["already_cheaper_or_same"] += 1
                        kept_flagship_calls += 1
                        bucket["kept_calls"] += 1
        else:
            kept_flagship_calls += 1
            bucket["kept_calls"] += 1

        hybrid_cost_dec += effective_cost
        bucket["hybrid_cost_dec"] += effective_cost

    savings_dec = baseline_cost_dec - hybrid_cost_dec
    if n_priced > 0:
        actual_cost_json: Optional[float] = round(float(actual_cost_dec), 6)
    elif requests == 0:
        actual_cost_json = 0.0
    else:
        actual_cost_json = None

    savings_pct: Optional[float] = (
        round(float(savings_dec / baseline_cost_dec * Decimal(100)), 1)
        if baseline_cost_dec > 0
        else None
    )

    breakdown_rows: List[Dict[str, Any]] = []
    for b in by_model.values():
        b_savings_dec = b["baseline_cost_dec"] - b["hybrid_cost_dec"]
        b_pct: Optional[float] = (
            round(float(b_savings_dec / b["baseline_cost_dec"] * Decimal(100)), 1)
            if b["baseline_cost_dec"] > 0
            else None
        )
        breakdown_rows.append({
            "model": b["model"],
            "total_calls": b["total_calls"],
            "candidate_calls": b["candidate_calls"],
            "routed_calls": b["routed_calls"],
            "kept_calls": b["kept_calls"],
            "already_cheaper_or_same": b["already_cheaper_or_same"],
            "skipped_missing_rate_calls": b["skipped_missing_rate_calls"],
            "baseline_cost_usd": round(float(b["baseline_cost_dec"]), 6),
            "hybrid_cost_usd": round(float(b["hybrid_cost_dec"]), 6),
            "savings_usd": round(float(b_savings_dec), 6),
            "savings_pct": b_pct,
        })

    if sort == "name":
        breakdown_rows.sort(key=lambda r: (r["model"].lower(), r["model"]))
    else:
        breakdown_rows.sort(key=lambda r: (-r["savings_usd"], -r["baseline_cost_usd"], r["model"]))

    if top is not None:
        breakdown_rows = breakdown_rows[:top]

    route_report: Dict[str, Any] = {
        "schema": COMPARE_SCHEMA,
        "by": "route",
        "period": period,
        "period_start": period_start,
        "period_end": period_end,
        "days": computed_days,
        "timezone": tz_label,
        "demo": bool(demo),
        "sources_filter": sorted(allowed_sources) if allowed_sources is not None else [],
        "workload": {
            "input_tokens": parts_acc[0],
            "output_tokens": parts_acc[1],
            "cache_read_tokens": parts_acc[2],
            "cache_write_tokens": parts_acc[3],
            "reasoning_tokens": parts_acc[4],
            "total_tokens": total_tokens,
            "requests": requests,
            "actual_cost_usd": actual_cost_json,
            "actual_priced_tokens": actual_priced_tokens,
            "actual_unpriced_tokens": unpriced_tokens,
            "actual_models": sorted(actual_models_seen),
        },
        "routing": {
            "target_model": route_model,
            "target_vendor": target_vendor,
            "target_rate_source": target_rate_source,
            "target_rates_per_m": {
                name: (float(rate) if rate is not None else None)
                for name, rate in zip(PART_NAMES, target_rates)
            },
            "ratio": float(ratio_dec),
            "ratio_pct": round(float(ratio_dec * Decimal(100)), 1),
            "strategy": "lightest_output_then_total",
            "baseline_cost_usd": round(float(baseline_cost_dec), 6),
            "hybrid_cost_usd": round(float(hybrid_cost_dec), 6),
            "savings_usd": round(float(savings_dec), 6),
            "savings_pct": savings_pct,
            "total_priced_calls": n_priced,
            "candidate_light_calls": candidate_light_calls,
            "routed_calls": routed_calls,
            "kept_flagship_calls": kept_flagship_calls,
            "already_cheaper_or_same": already_cheaper_or_same,
            "skipped_missing_rate_calls": skipped_missing_rate_calls,
            "target_missing_parts": sorted(target_missing_parts_set),
            "unpriced_calls": unpriced_calls,
            "unpriced_tokens": unpriced_tokens,
        },
        "models": breakdown_rows,
        "sort": sort,
        "top": top,
    }
    if cache_hit is not None:
        _attach_cache_simulation(
            route_report,
            actual_inp=parts_acc[0],
            actual_cr=parts_acc[2],
            sim_inp=sim_inp_acc,
            sim_cr=sim_cr_acc,
            target_pct=cache_hit,
        )
    return route_report


def _collect_optimize_candidates(
    rates_table: Dict[str, List[Optional[Decimal]]],
    builtin_rates: Dict[str, List[Optional[Decimal]]],
    builtin_entries: Dict[str, Dict[str, Any]],
    catalog: Optional[Dict[str, Any]],
    overrides: Optional[Dict[str, List[Optional[Decimal]]]] = None,
    *,
    dominant_vendor: Optional[str] = None,
    same_vendor: bool = False,
) -> List[Tuple[str, List[Optional[Decimal]], Optional[str], Optional[str]]]:
    """Return eligible priced routing candidates sorted by model name.

    Honesty rules:
    - Requires at least one positive headline rate (``input > 0`` or
      ``output > 0``), skipping $0/free/test entries so they never dominate
      the leaderboard.
    - Rejects any candidate containing a negative rate.
    - Deduplicates first-party provider-prefixed aliases (e.g.
      ``zhipu/glm-5.3-flash`` when ``glm-5.3-flash`` exists with identical
      rates and vendor).
    - When ``same_vendor`` is True, restricts candidates to those matching
      ``dominant_vendor`` case-insensitively.
    """
    from . import pricing_catalog

    eligible_map: Dict[str, Tuple[List[Optional[Decimal]], Optional[str], Optional[str]]] = {}
    for model_name in sorted(rates_table.keys()):
        if not isinstance(model_name, str) or not model_name.strip():
            continue
        rates, rate_source, vendor = _resolve_model_rates(
            model_name, rates_table, builtin_rates, builtin_entries, catalog,
            overrides=overrides,
        )
        if rates is None or len(rates) != len(PART_NAMES):
            continue
        if any(r is not None and r < 0 for r in rates):
            continue
        inp_rate, out_rate = rates[0], rates[1]
        if not ((inp_rate is not None and inp_rate > 0) or (out_rate is not None and out_rate > 0)):
            continue
        eligible_map[model_name] = (rates, rate_source, vendor)

    vendor_filter = dominant_vendor.lower() if (same_vendor and dominant_vendor) else None
    if same_vendor and not vendor_filter:
        return []

    candidates: List[Tuple[str, List[Optional[Decimal]], Optional[str], Optional[str]]] = []
    for model_name in sorted(eligible_map.keys()):
        rates, rate_source, vendor = eligible_map[model_name]
        bare = pricing_catalog.first_party_bare_name(model_name)
        if bare and bare in eligible_map:
            bare_rates, _bare_src, bare_vendor = eligible_map[bare]
            if bare_rates == rates and (bare_vendor or "").lower() == (vendor or "").lower():
                continue
        if vendor_filter is not None:
            if not vendor or vendor.lower() != vendor_filter:
                continue
        candidates.append((model_name, rates, rate_source, vendor))
    return candidates


def _build_optimize_report(
    matched: Sequence[Tuple[Dict[str, Any], str, str]],
    *,
    ratio_dec: Decimal,
    rates_table: Dict[str, List[Optional[Decimal]]],
    builtin_rates: Dict[str, List[Optional[Decimal]]],
    builtin_entries: Dict[str, Dict[str, Any]],
    catalog: Optional[Dict[str, Any]],
    overrides: Optional[Dict[str, List[Optional[Decimal]]]],
    outcomes_mod: Any,
    readers_mod: Any,
    same_vendor: bool,
    sort: str,
    top: int,
    period: str,
    period_start: str,
    period_end: str,
    computed_days: int,
    tz_label: str,
    demo: bool,
    allowed_sources: Optional[set],
    cache_hit: Optional[Decimal] = None,
) -> Dict[str, Any]:
    parts_acc = [0, 0, 0, 0, 0]
    sim_inp_acc = 0
    sim_cr_acc = 0
    total_tokens = 0
    requests = 0
    actual_cost_dec = Decimal(0)
    baseline_cost_dec = Decimal(0)
    actual_priced_tokens = 0
    unpriced_calls = 0
    unpriced_tokens = 0
    actual_models_seen = set()
    priced_calls: List[Dict[str, Any]] = []
    vendor_spend: Dict[str, Decimal] = {}
    vendor_calls: Dict[str, int] = {}
    vendor_cache: Dict[str, Optional[str]] = {}

    for record, _source, _rec_day in matched:
        requests += 1
        rec_model = str(record.get("model") or "unknown")
        actual_models_seen.add(rec_model)

        replay_parts, rec_total = _extract_replay_parts(record, readers_mod)
        for idx in range(5):
            parts_acc[idx] += replay_parts[idx]
        total_tokens += rec_total
        if cache_hit is not None:
            replay_sim = _apply_cache_hit(replay_parts, cache_hit)
            sim_inp_acc += replay_sim[0]
            sim_cr_acc += replay_sim[2]

        priced_parts, resolved_rates = outcomes_mod._model_rates(record, rates_table)
        eff_parts = (
            _apply_cache_hit(priced_parts, cache_hit)
            if (priced_parts is not None and cache_hit is not None)
            else (list(priced_parts) if priced_parts is not None else None)
        )
        if (
            priced_parts is not None
            and resolved_rates is not None
            and eff_parts is not None
            and not _has_missing_rate_for_parts(eff_parts, resolved_rates)
        ):
            actual_call_cost = sum(
                (Decimal(part) * rate for part, rate in zip(priced_parts, resolved_rates)
                 if rate is not None and part),
                Decimal(0),
            ) / _MILLION
            actual_cost_dec += actual_call_cost
            if cache_hit is not None:
                orig_cost = sum(
                    (Decimal(part) * rate for part, rate in zip(eff_parts, resolved_rates)
                     if rate is not None and part),
                    Decimal(0),
                ) / _MILLION
            else:
                orig_cost = actual_call_cost
            actual_priced_tokens += rec_total
            baseline_cost_dec += orig_cost
            priced_calls.append({
                "model": rec_model,
                "ts": str(record.get("ts") or record.get("date") or ""),
                "parts": eff_parts,
                "output_tokens": int(eff_parts[1]),
                "total_tokens": rec_total,
                "orig_cost": orig_cost,
            })
            if rec_model not in vendor_cache:
                _r, _s, v = _resolve_model_rates(
                    rec_model, rates_table, builtin_rates, builtin_entries, catalog,
                    overrides=overrides,
                )
                vendor_cache[rec_model] = v
            rec_vendor = vendor_cache[rec_model]
            if isinstance(rec_vendor, str) and rec_vendor:
                vendor_spend[rec_vendor] = vendor_spend.get(rec_vendor, Decimal(0)) + orig_cost
                vendor_calls[rec_vendor] = vendor_calls.get(rec_vendor, 0) + 1
        else:
            unpriced_calls += 1
            unpriced_tokens += rec_total

    dominant_vendor: Optional[str] = None
    if vendor_spend:
        dominant_vendor = min(
            vendor_spend.keys(),
            key=lambda v: (-vendor_spend[v], -vendor_calls[v], v),
        )

    priced_calls.sort(key=lambda c: (c["output_tokens"], c["total_tokens"], c["model"], c["ts"]))
    n_priced = len(priced_calls)
    if n_priced > 0:
        raw_count = int((Decimal(n_priced) * ratio_dec).to_integral_value(rounding=ROUND_HALF_EVEN))
        candidate_light_calls = max(1, min(n_priced, raw_count))
    else:
        candidate_light_calls = 0

    if n_priced > 0:
        actual_cost_json: Optional[float] = round(float(actual_cost_dec), 6)
    elif requests == 0:
        actual_cost_json = 0.0
    else:
        actual_cost_json = None

    winners: List[Tuple[Decimal, Decimal, str, Dict[str, Any]]] = []
    candidates_evaluated = 0
    if n_priced > 0:
        candidates = _collect_optimize_candidates(
            rates_table, builtin_rates, builtin_entries, catalog,
            overrides=overrides,
            dominant_vendor=dominant_vendor,
            same_vendor=same_vendor,
        )
        candidates_evaluated = len(candidates)

        kept_tail_calls = n_priced - candidate_light_calls
        light_prepared: List[Tuple[str, int, Tuple[Tuple[int, Decimal], ...], Decimal]] = []
        for call in priced_calls[:candidate_light_calls]:
            mask = 0
            nz_pairs: List[Tuple[int, Decimal]] = []
            for slot_idx, tok in enumerate(call["parts"]):
                if tok > 0:
                    mask |= (1 << slot_idx)
                    nz_pairs.append((slot_idx, Decimal(tok)))
            light_prepared.append((call["model"], mask, tuple(nz_pairs), call["orig_cost"]))

        for cand_model, cand_rates, cand_rate_source, cand_vendor in candidates:
            none_mask = 0
            for slot_idx, rate in enumerate(cand_rates):
                if rate is None:
                    none_mask |= (1 << slot_idx)

            savings_dec = Decimal(0)
            routed_calls = 0
            kept_calls = kept_tail_calls
            already_cheaper_or_same = 0
            skipped_missing_rate_calls = 0
            missing_parts_mask = 0

            for c_model, c_mask, nz_pairs, orig_cost in light_prepared:
                if c_model == cand_model:
                    already_cheaper_or_same += 1
                    kept_calls += 1
                    continue
                overlap = c_mask & none_mask
                if overlap:
                    missing_parts_mask |= overlap
                    skipped_missing_rate_calls += 1
                    kept_calls += 1
                    continue
                target_cost = sum(
                    (tok_dec * cand_rates[slot_idx] for slot_idx, tok_dec in nz_pairs),
                    Decimal(0),
                ) / _MILLION
                if target_cost < orig_cost:
                    routed_calls += 1
                    savings_dec += orig_cost - target_cost
                else:
                    already_cheaper_or_same += 1
                    kept_calls += 1

            if savings_dec > 0 and routed_calls > 0:
                hybrid_cost_dec = baseline_cost_dec - savings_dec
                savings_pct: Optional[float] = (
                    round(float(savings_dec / baseline_cost_dec * Decimal(100)), 1)
                    if baseline_cost_dec > 0
                    else None
                )
                missing_parts = [
                    PART_NAMES[slot_idx]
                    for slot_idx in range(len(PART_NAMES))
                    if missing_parts_mask & (1 << slot_idx)
                ]
                row = {
                    "rank": 0,
                    "model": cand_model,
                    "vendor": cand_vendor,
                    "rate_source": cand_rate_source,
                    "rates_per_m": {
                        name: (float(rate) if rate is not None else None)
                        for name, rate in zip(PART_NAMES, cand_rates)
                    },
                    "routed_calls": routed_calls,
                    "kept_calls": kept_calls,
                    "already_cheaper_or_same": already_cheaper_or_same,
                    "skipped_missing_rate_calls": skipped_missing_rate_calls,
                    "target_missing_parts": missing_parts,
                    "baseline_cost_usd": round(float(baseline_cost_dec), 6),
                    "hybrid_cost_usd": round(float(hybrid_cost_dec), 6),
                    "savings_usd": round(float(savings_dec), 6),
                    "savings_pct": savings_pct,
                }
                winners.append((savings_dec, hybrid_cost_dec, cand_model, row))

    winners.sort(key=lambda item: (-item[0], item[1], item[2]))
    top_rows: List[Dict[str, Any]] = []
    for idx, (_sav, _hyb, _name, row) in enumerate(winners[:top], start=1):
        row["rank"] = idx
        top_rows.append(row)

    best_row = top_rows[0] if top_rows else None
    best_savings_pct: Optional[float]
    if best_row is not None:
        best_savings_pct = best_row["savings_pct"]
    elif n_priced > 0 and baseline_cost_dec > 0:
        best_savings_pct = 0.0
    else:
        best_savings_pct = None

    opt_report: Dict[str, Any] = {
        "schema": COMPARE_SCHEMA,
        "by": "optimize",
        "period": period,
        "period_start": period_start,
        "period_end": period_end,
        "days": computed_days,
        "timezone": tz_label,
        "demo": bool(demo),
        "sources_filter": sorted(allowed_sources) if allowed_sources is not None else [],
        "workload": {
            "input_tokens": parts_acc[0],
            "output_tokens": parts_acc[1],
            "cache_read_tokens": parts_acc[2],
            "cache_write_tokens": parts_acc[3],
            "reasoning_tokens": parts_acc[4],
            "total_tokens": total_tokens,
            "requests": requests,
            "actual_cost_usd": actual_cost_json,
            "actual_priced_tokens": actual_priced_tokens,
            "actual_unpriced_tokens": unpriced_tokens,
            "actual_models": sorted(actual_models_seen),
        },
        "optimization": {
            "ratio": float(ratio_dec),
            "ratio_pct": round(float(ratio_dec * Decimal(100)), 1),
            "same_vendor": bool(same_vendor),
            "dominant_vendor": dominant_vendor,
            "strategy": "lightest_output_then_total",
            "baseline_cost_usd": round(float(baseline_cost_dec), 6),
            "total_priced_calls": n_priced,
            "candidate_light_calls": candidate_light_calls,
            "unpriced_calls": unpriced_calls,
            "unpriced_tokens": unpriced_tokens,
            "candidates_evaluated": candidates_evaluated,
            "candidates_saving": len(winners),
            "best_model": best_row["model"] if best_row is not None else None,
            "best_savings_usd": best_row["savings_usd"] if best_row is not None else 0.0,
            "best_savings_pct": best_savings_pct,
        },
        "recommendations": top_rows,
        "sort": sort,
        "top": top,
    }
    if cache_hit is not None:
        _attach_cache_simulation(
            opt_report,
            actual_inp=parts_acc[0],
            actual_cr=parts_acc[2],
            sim_inp=sim_inp_acc,
            sim_cr=sim_cr_acc,
            target_pct=cache_hit,
        )
    return opt_report


def _build_plan_roi_report(
    matched: Sequence[Tuple[Dict[str, Any], str, str]],
    *,
    plan_specs: Optional[List[Dict[str, Any]]],
    seats: int = 1,
    rates_table: Dict[str, List[Optional[Decimal]]],
    outcomes_mod: Any,
    readers_mod: Any,
    sort: str,
    top: Optional[int],
    period: str,
    period_start: str,
    period_end: str,
    computed_days: int,
    tz_label: str,
    demo: bool,
    allowed_sources: Optional[set],
    cache_hit: Optional[Decimal] = None,
) -> Dict[str, Any]:
    seats_dec = Decimal(seats)
    is_team = seats > 1
    parts_acc = [0, 0, 0, 0, 0]
    sim_inp_acc = 0
    sim_cr_acc = 0
    total_tokens = 0
    requests = 0
    actual_cost_dec = Decimal(0)
    sim_api_cost_dec = Decimal(0)
    actual_priced_requests = 0
    actual_priced_tokens = 0
    unpriced_calls = 0
    unpriced_tokens = 0
    actual_models_seen = set()
    source_buckets: Dict[str, Dict[str, Any]] = {}

    for record, source, _rec_day in matched:
        requests += 1
        rec_model = str(record.get("model") or "unknown")
        actual_models_seen.add(rec_model)

        replay_parts, rec_total = _extract_replay_parts(record, readers_mod)
        for idx in range(5):
            parts_acc[idx] += replay_parts[idx]
        total_tokens += rec_total
        if cache_hit is not None:
            replay_sim = _apply_cache_hit(replay_parts, cache_hit)
            sim_inp_acc += replay_sim[0]
            sim_cr_acc += replay_sim[2]

        bucket = source_buckets.get(source)
        if bucket is None:
            bucket = {
                "calls": 0,
                "priced_calls": 0,
                "unpriced_calls": 0,
                "priced_tokens": 0,
                "unpriced_tokens": 0,
                "api_spend_dec": Decimal(0),
            }
            source_buckets[source] = bucket
        bucket["calls"] += 1

        priced_parts, resolved_rates = outcomes_mod._model_rates(record, rates_table)
        eff_parts = (
            _apply_cache_hit(priced_parts, cache_hit)
            if (priced_parts is not None and cache_hit is not None)
            else (list(priced_parts) if priced_parts is not None else None)
        )
        if (
            priced_parts is not None
            and resolved_rates is not None
            and eff_parts is not None
            and not _has_missing_rate_for_parts(eff_parts, resolved_rates)
        ):
            rec_cost = sum(
                (Decimal(part) * rate for part, rate in zip(priced_parts, resolved_rates)
                 if rate is not None and part),
                Decimal(0),
            ) / _MILLION
            if cache_hit is not None:
                eff_cost = sum(
                    (Decimal(part) * rate for part, rate in zip(eff_parts, resolved_rates)
                     if rate is not None and part),
                    Decimal(0),
                ) / _MILLION
            else:
                eff_cost = rec_cost
            actual_priced_requests += 1
            actual_priced_tokens += rec_total
            actual_cost_dec += rec_cost
            sim_api_cost_dec += eff_cost
            bucket["priced_calls"] += 1
            bucket["priced_tokens"] += rec_total
            bucket["api_spend_dec"] += eff_cost
        else:
            unpriced_calls += 1
            unpriced_tokens += rec_total
            bucket["unpriced_calls"] += 1
            bucket["unpriced_tokens"] += rec_total

    if actual_priced_requests > 0:
        actual_cost_json: Optional[float] = _safe_round_decimal(actual_cost_dec, 6)
    elif requests == 0:
        actual_cost_json = 0.0
    else:
        actual_cost_json = None

    custom_plans_provided = plan_specs is not None
    effective_specs: List[Dict[str, Any]] = []
    sources_no_ref: List[str] = []
    if custom_plans_provided:
        effective_specs = list(plan_specs or [])
    else:
        # Auto-match built-in reference plans only for active sources with usage.
        active_sources = sorted(s for s, b in source_buckets.items() if b["calls"] > 0)
        for src in active_sources:
            if src in REFERENCE_PLANS:
                for p_name, p_price in REFERENCE_PLANS[src]:
                    effective_specs.append({
                        "source": src,
                        "name": p_name,
                        "monthly_price_usd": p_price,
                        "reference": True,
                    })
            else:
                sources_no_ref.append(src)

    plan_entries: List[Tuple[Optional[Decimal], Optional[Decimal], Decimal, str, str, Dict[str, Any]]] = []
    sources_evaluated_set = set()
    for spec in effective_specs:
        raw_src = spec["source"]
        plan_name = spec["name"]
        price_dec: Decimal = spec["monthly_price_usd"]
        is_ref = bool(spec.get("reference", False))

        if raw_src is None:
            src_key = "all"
            src_label = ""
            b_calls = requests
            b_priced_calls = actual_priced_requests
            b_unpriced_calls = unpriced_calls
            b_priced_tokens = actual_priced_tokens
            b_unpriced_tokens = unpriced_tokens
            spend_dec = sim_api_cost_dec
        else:
            src_key = raw_src
            src_label = _source_label(raw_src)
            b = source_buckets.get(raw_src)
            if b is None:
                b_calls = 0
                b_priced_calls = 0
                b_unpriced_calls = 0
                b_priced_tokens = 0
                b_unpriced_tokens = 0
                spend_dec = Decimal(0)
            else:
                b_calls = b["calls"]
                b_priced_calls = b["priced_calls"]
                b_unpriced_calls = b["unpriced_calls"]
                b_priced_tokens = b["priced_tokens"]
                b_unpriced_tokens = b["unpriced_tokens"]
                spend_dec = b["api_spend_dec"]

        sources_evaluated_set.add(src_key)

        mult_dec: Optional[Decimal] = None
        net_dec: Optional[Decimal] = None
        monthly_equiv_dec: Optional[Decimal] = None
        api_spend_json: Optional[float] = None
        monthly_equiv_json: Optional[float] = None
        mult_json: Optional[float] = None
        net_json: Optional[float] = None

        if computed_days <= 0:
            verdict = "no_data"
            if b_priced_calls > 0:
                api_spend_json = _safe_round_decimal(spend_dec, 6)
            elif b_calls == 0:
                api_spend_json = 0.0
        elif b_priced_calls == 0 and b_unpriced_calls > 0:
            verdict = "unpriced"
        else:
            monthly_equiv_dec = spend_dec * _SUBSCRIPTION_MONTH_DAYS / Decimal(computed_days)
            mult_dec = monthly_equiv_dec / price_dec
            net_dec = monthly_equiv_dec - price_dec
            verdict = _plan_verdict(mult_dec)
            api_spend_json = _safe_round_decimal(spend_dec, 6)
            monthly_equiv_json = _safe_round_decimal(monthly_equiv_dec, 6)
            mult_json = _safe_round_decimal(mult_dec, 4)
            net_json = _safe_round_decimal(net_dec, 6)

        row = {
            "source": src_key,
            "source_label": src_label,
            "name": plan_name,
            "reference": is_ref,
            "monthly_price_usd": _safe_round_decimal(price_dec, 6),
            "calls": b_calls,
            "priced_calls": b_priced_calls,
            "unpriced_calls": b_unpriced_calls,
            "priced_tokens": b_priced_tokens,
            "unpriced_tokens": b_unpriced_tokens,
            "api_spend_usd": api_spend_json,
            "monthly_equiv_api_usd": monthly_equiv_json,
            "value_multiplier": mult_json,
            "net_savings_usd": net_json,
            "verdict": verdict,
            "is_best_for_source": False,
        }
        if is_team:
            team_plan_monthly_dec = price_dec * seats_dec
            if monthly_equiv_dec is not None and net_dec is not None:
                team_monthly_api_dec = (
                    spend_dec * _SUBSCRIPTION_MONTH_DAYS * seats_dec
                ) / Decimal(computed_days)
                team_net_monthly_dec = team_monthly_api_dec - team_plan_monthly_dec
                team_annual_dec = _MONTHS_PER_YEAR * team_net_monthly_dec
                row["team_monthly_api_usd"] = _safe_round_decimal(team_monthly_api_dec, 6)
                row["team_plan_monthly_usd"] = _safe_round_decimal(team_plan_monthly_dec, 6)
                row["team_net_monthly_savings_usd"] = _safe_round_decimal(team_net_monthly_dec, 6)
                row["team_annual_savings_usd"] = _safe_round_decimal(team_annual_dec, 6)
            else:
                row["team_monthly_api_usd"] = None
                row["team_plan_monthly_usd"] = _safe_round_decimal(team_plan_monthly_dec, 6)
                row["team_net_monthly_savings_usd"] = None
                row["team_annual_savings_usd"] = None
        plan_entries.append((mult_dec, net_dec, price_dec, src_key, plan_name, row))

    # Determine best_plan_by_source and best overall team plan across ALL evaluated plans before sorting/slicing.
    best_entry_by_source: Dict[str, Tuple[Decimal, Decimal, Decimal, str, Dict[str, Any]]] = {}
    best_overall_entry: Optional[Tuple[Decimal, Decimal, Decimal, str, str, Dict[str, Any]]] = None
    for entry in plan_entries:
        mult_dec, net_dec, price_dec, src_key, plan_name, row = entry
        if mult_dec is None or net_dec is None:
            continue
        cur = best_entry_by_source.get(src_key)
        cand_rank = (-mult_dec, -net_dec, price_dec, plan_name.lower(), plan_name)
        if cur is None:
            best_entry_by_source[src_key] = (mult_dec, net_dec, price_dec, plan_name, row)
        else:
            cur_rank = (-cur[0], -cur[1], cur[2], cur[3].lower(), cur[3])
            if cand_rank < cur_rank:
                best_entry_by_source[src_key] = (mult_dec, net_dec, price_dec, plan_name, row)
        overall_rank = (-mult_dec, -net_dec, price_dec, src_key, plan_name.lower(), plan_name)
        if best_overall_entry is None:
            best_overall_entry = entry
        else:
            cur_overall_rank = (
                -best_overall_entry[0],
                -best_overall_entry[1],
                best_overall_entry[2],
                best_overall_entry[3],
                best_overall_entry[4].lower(),
                best_overall_entry[4],
            )
            if overall_rank < cur_overall_rank:
                best_overall_entry = entry

    best_plan_by_source: Dict[str, Dict[str, Any]] = {}
    for src_key in sorted(best_entry_by_source.keys()):
        _m, _n, _p, _nm, best_row = best_entry_by_source[src_key]
        best_row["is_best_for_source"] = True
        best_entry_payload: Dict[str, Any] = {
            "name": best_row["name"],
            "reference": best_row["reference"],
            "monthly_price_usd": best_row["monthly_price_usd"],
            "monthly_equiv_api_usd": best_row["monthly_equiv_api_usd"],
            "value_multiplier": best_row["value_multiplier"],
            "net_savings_usd": best_row["net_savings_usd"],
            "verdict": best_row["verdict"],
        }
        if is_team:
            best_entry_payload["team_monthly_api_usd"] = best_row["team_monthly_api_usd"]
            best_entry_payload["team_plan_monthly_usd"] = best_row["team_plan_monthly_usd"]
            best_entry_payload["team_net_monthly_savings_usd"] = best_row["team_net_monthly_savings_usd"]
            best_entry_payload["team_annual_savings_usd"] = best_row["team_annual_savings_usd"]
        best_plan_by_source[src_key] = best_entry_payload

    if sort == "delta":
        plan_entries.sort(
            key=lambda e: (
                0 if e[1] is not None else 1,
                -(e[1] if e[1] is not None else Decimal(0)),
                -(e[0] if e[0] is not None else Decimal(0)),
                e[2],
                e[3],
                e[4].lower(),
                e[4],
            )
        )
    elif sort == "name":
        plan_entries.sort(key=lambda e: (e[4].lower(), e[4], e[3], e[2]))
    else:
        plan_entries.sort(
            key=lambda e: (
                0 if e[0] is not None else 1,
                -(e[0] if e[0] is not None else Decimal(0)),
                -(e[1] if e[1] is not None else Decimal(0)),
                e[2],
                e[3],
                e[4].lower(),
                e[4],
            )
        )

    plan_rows = [e[5] for e in plan_entries]
    if top is not None:
        plan_rows = plan_rows[:top]

    report: Dict[str, Any] = {
        "schema": COMPARE_SCHEMA,
        "by": "plan_roi",
        "period": period,
        "period_start": period_start,
        "period_end": period_end,
        "days": computed_days,
        "timezone": tz_label,
        "demo": bool(demo),
        "sources_filter": sorted(allowed_sources) if allowed_sources is not None else [],
        "workload": {
            "input_tokens": parts_acc[0],
            "output_tokens": parts_acc[1],
            "cache_read_tokens": parts_acc[2],
            "cache_write_tokens": parts_acc[3],
            "reasoning_tokens": parts_acc[4],
            "total_tokens": total_tokens,
            "requests": requests,
            "actual_cost_usd": actual_cost_json,
            "actual_priced_tokens": actual_priced_tokens,
            "actual_unpriced_tokens": unpriced_tokens,
            "actual_models": sorted(actual_models_seen),
        },
        "plan_roi": {
            "normalization_days": int(_SUBSCRIPTION_MONTH_DAYS),
            "window_days": computed_days,
            "custom_plans": custom_plans_provided,
            "win_threshold": float(_ROI_WIN_THRESHOLD),
            "lose_threshold": float(_ROI_LOSE_THRESHOLD),
            "unpriced_calls": unpriced_calls,
            "unpriced_tokens": unpriced_tokens,
            "plans_evaluated": len(plan_entries),
            "sources_evaluated": sorted(sources_evaluated_set),
            "sources_without_reference_plans": sources_no_ref,
        },
        "plans": plan_rows,
        "best_plan_by_source": best_plan_by_source,
        "sort": sort,
        "top": top,
    }
    if is_team:
        if computed_days > 0 and actual_priced_requests > 0:
            total_team_api_json: Optional[float] = _safe_round_decimal(
                (sim_api_cost_dec * _SUBSCRIPTION_MONTH_DAYS * seats_dec) / Decimal(computed_days), 6
            )
        elif computed_days > 0 and requests == 0:
            total_team_api_json = 0.0
        else:
            total_team_api_json = None
        if best_overall_entry is not None:
            best_r = best_overall_entry[5]
            team_summary: Dict[str, Any] = {
                "seats": seats,
                "plan": best_r["name"],
                "source": best_r["source"],
                "verdict": best_r["verdict"],
                "team_monthly_api_usd": best_r["team_monthly_api_usd"],
                "team_plan_monthly_usd": best_r["team_plan_monthly_usd"],
                "team_net_monthly_savings_usd": best_r["team_net_monthly_savings_usd"],
                "team_annual_savings_usd": best_r["team_annual_savings_usd"],
                "total_workload_team_monthly_api_usd": total_team_api_json,
            }
        else:
            team_summary = {
                "seats": seats,
                "plan": None,
                "source": None,
                "verdict": None,
                "team_monthly_api_usd": None,
                "team_plan_monthly_usd": None,
                "team_net_monthly_savings_usd": None,
                "team_annual_savings_usd": None,
                "total_workload_team_monthly_api_usd": total_team_api_json,
            }
        report["seats"] = seats
        report["team_summary"] = team_summary
    if cache_hit is not None:
        _attach_cache_simulation(
            report,
            actual_inp=parts_acc[0],
            actual_cr=parts_acc[2],
            sim_inp=sim_inp_acc,
            sim_cr=sim_cr_acc,
            target_pct=cache_hit,
        )
    return report


def build_compare(
    records: Sequence[Dict[str, Any]],
    *,
    by: str = "model",
    period: str = "week",
    models: Optional[Sequence[str]] = None,
    sources: Optional[Sequence[str]] = None,
    sort: str = "cost",
    top: Optional[int] = None,
    route: Optional[str] = None,
    optimize: bool = False,
    same_vendor: bool = False,
    ratio: Union[Decimal, int, float, str, None] = None,
    plan_roi: bool = False,
    plans: Optional[Sequence[Union[str, Dict[str, Any]]]] = None,
    seats: int = 1,
    under_usd: Union[Decimal, int, float, str, None] = None,
    cache_hit: Union[Decimal, int, float, str, None] = None,
    cache_sweep: bool = False,
    since_override: Optional[str] = None,
    until_override: Optional[str] = None,
    demo: bool = False,
    today: Optional[date] = None,
    tz_name: Optional[str] = None,
) -> Dict[str, Any]:
    """Build the structured offline model simulation, tool comparison, hybrid routing, optimizer, or plan ROI payload."""
    from . import outcomes, pricing_catalog, pricing_overrides, readers, sources as source_registry

    if by not in VALID_BYS:
        raise ValueError(f"invalid by: {by!r}")
    if not isinstance(optimize, bool):
        raise ValueError(f"invalid optimize: {optimize!r}")
    if not isinstance(same_vendor, bool):
        raise ValueError(f"invalid same_vendor: {same_vendor!r}")
    if not isinstance(plan_roi, bool):
        raise ValueError(f"invalid plan_roi: {plan_roi!r}")
    if not isinstance(cache_sweep, bool):
        raise ValueError(f"invalid cache_sweep: {cache_sweep!r}")
    seats_val = _coerce_seats(seats)
    budget_limit = _coerce_under_usd(under_usd)
    cache_hit_dec = _coerce_cache_hit(cache_hit)
    if cache_sweep:
        if cache_hit_dec is not None:
            raise ValueError("--cache-sweep cannot be combined with --cache-hit")
        if route is not None:
            raise ValueError("--cache-sweep cannot be combined with --route")
        if optimize:
            raise ValueError("--cache-sweep cannot be combined with --optimize")
        if plan_roi:
            raise ValueError("--cache-sweep cannot be combined with --plan-roi")
        if by == "tool":
            raise ValueError("--cache-sweep cannot be combined with --by tool")
        if same_vendor:
            raise ValueError("--cache-sweep cannot be combined with --same-vendor")
        if ratio is not None:
            raise ValueError("--cache-sweep cannot be combined with --ratio")
        if plans is not None:
            raise ValueError("--cache-sweep cannot be combined with --plan")
        if seats_val != 1:
            raise ValueError("--cache-sweep cannot be combined with --seats")
        if budget_limit is not None:
            raise ValueError("--cache-sweep cannot be combined with --under-usd")
    if cache_hit_dec is not None and by == "tool":
        raise ValueError("--cache-hit cannot be combined with --by tool")
    if budget_limit is not None:
        if plan_roi:
            raise ValueError("--under-usd cannot be combined with --plan-roi")
        if by == "tool":
            raise ValueError("--under-usd cannot be combined with --by tool")
        if route is not None:
            raise ValueError("--under-usd cannot be combined with --route")
        if optimize:
            raise ValueError("--under-usd cannot be combined with --optimize")
    if plans is not None and not plan_roi:
        raise ValueError("--plan requires --plan-roi")
    if seats_val != 1 and not plan_roi:
        raise ValueError("--seats requires --plan-roi")
    parsed_plans: Optional[List[Dict[str, Any]]] = None
    if plan_roi:
        if route is not None:
            raise ValueError("--plan-roi cannot be combined with --route")
        if optimize:
            raise ValueError("--plan-roi cannot be combined with --optimize")
        if same_vendor:
            raise ValueError("--plan-roi cannot be combined with --same-vendor")
        if ratio is not None:
            raise ValueError("--plan-roi cannot be combined with --ratio")
        if by == "tool":
            raise ValueError("--plan-roi cannot be combined with --by tool")
        if models is not None:
            raise ValueError("--plan-roi cannot be combined with --models")
        if plans is not None:
            parsed_plans = _coerce_plan_specs(plans, valid_sources=sorted(source_registry.NAMES))
            if not parsed_plans:
                raise ValueError("--plan requires at least one valid plan specification")
        route_model: Optional[str] = None
        ratio_dec = _DEFAULT_ROUTE_RATIO
    elif same_vendor and not optimize:
        raise ValueError("--same-vendor requires --optimize")
    elif optimize:
        if route is not None:
            raise ValueError("--optimize cannot be combined with --route")
        if by == "tool":
            raise ValueError("--optimize cannot be combined with --by tool")
        if models is not None:
            raise ValueError("--optimize cannot be combined with --models")
        route_model = None
        ratio_dec = _coerce_ratio(ratio)
    elif route is not None:
        if not isinstance(route, str) or not route.strip():
            raise ValueError(f"invalid route: {route!r}")
        if by == "tool":
            raise ValueError("--route cannot be combined with --by tool")
        route_model = route.strip()
        ratio_dec = _coerce_ratio(ratio)
    else:
        if ratio is not None:
            raise ValueError("--ratio requires --route or --optimize")
        route_model = None
        ratio_dec = _DEFAULT_ROUTE_RATIO

    valid_sorts = VALID_MODEL_SORTS if by == "model" else VALID_TOOL_SORTS
    if sort not in valid_sorts:
        raise ValueError(f"invalid sort: {sort!r}")
    if top is not None and (isinstance(top, bool) or not isinstance(top, int) or top < 1 or top > MAX_TOP):
        raise ValueError(f"invalid top: {top!r}")

    tz_obj, tz_label = _resolve_tz(tz_name)
    if since_override is not None or until_override is not None:
        anchor = today or datetime.now(tz_obj).date()
        since = since_override
        until = until_override
        if since is not None and until is not None:
            if since > until:
                raise ValueError(f"since ({since}) after until ({until})")
            days: Optional[int] = (date.fromisoformat(until) - date.fromisoformat(since)).days + 1
        else:
            days = None
        effective_period = "custom"
    else:
        since, until, days, anchor = resolve_window(period, today=today, tz=tz_obj)
        effective_period = period
    allowed_sources = set(sources) if sources else None

    builtin_rates = outcomes._builtin_reference_rates()
    rates_table = builtin_rates if demo else outcomes._reference_rates()
    matched, min_day, max_day = _filter_window_records(
        records, allowed_sources=allowed_sources, since=since, until=until, tz_obj=tz_obj,
    )
    period_start, period_end, computed_days = _compute_period_bounds(
        since, until, days, min_day, max_day, anchor,
    )

    if plan_roi:
        return _build_plan_roi_report(
            matched,
            plan_specs=parsed_plans,
            seats=seats_val,
            rates_table=rates_table,
            outcomes_mod=outcomes,
            readers_mod=readers,
            sort=sort,
            top=top,
            period=effective_period,
            period_start=period_start,
            period_end=period_end,
            computed_days=computed_days,
            tz_label=tz_label,
            demo=demo,
            allowed_sources=allowed_sources,
            cache_hit=cache_hit_dec,
        )

    if optimize:
        builtin_entries = pricing_catalog.builtin_reference_entries()
        catalog = None if demo else pricing_catalog.load_catalog()
        override_rates = {} if demo else pricing_overrides.to_decimal_rates()
        return _build_optimize_report(
            matched,
            ratio_dec=ratio_dec,
            rates_table=rates_table,
            builtin_rates=builtin_rates,
            builtin_entries=builtin_entries,
            catalog=catalog,
            overrides=override_rates,
            outcomes_mod=outcomes,
            readers_mod=readers,
            same_vendor=same_vendor,
            sort=sort,
            top=top if top is not None else _DEFAULT_OPTIMIZE_TOP,
            period=effective_period,
            period_start=period_start,
            period_end=period_end,
            computed_days=computed_days,
            tz_label=tz_label,
            demo=demo,
            allowed_sources=allowed_sources,
            cache_hit=cache_hit_dec,
        )

    if route_model is not None:
        builtin_entries = pricing_catalog.builtin_reference_entries()
        catalog = None if demo else pricing_catalog.load_catalog()
        override_rates = {} if demo else pricing_overrides.to_decimal_rates()
        target_rates, target_rate_source, target_vendor = _resolve_route_target(
            route_model, rates_table, builtin_rates, builtin_entries, catalog,
            overrides=override_rates,
        )
        return _build_route_report(
            matched,
            route_model=route_model,
            ratio_dec=ratio_dec,
            target_rates=target_rates,
            target_rate_source=target_rate_source,
            target_vendor=target_vendor,
            rates_table=rates_table,
            outcomes_mod=outcomes,
            readers_mod=readers,
            sort=sort,
            top=top,
            period=effective_period,
            period_start=period_start,
            period_end=period_end,
            computed_days=computed_days,
            tz_label=tz_label,
            demo=demo,
            allowed_sources=allowed_sources,
            cache_hit=cache_hit_dec,
        )

    if by == "tool":
        (
            tool_rows,
            parts_acc,
            total_tokens,
            requests,
            actual_cost_dec,
            actual_priced_requests,
            actual_priced_tokens,
            actual_unpriced_tokens,
            actual_models_seen,
        ) = _build_tool_rows(matched, rates_table, outcomes, readers)

        if actual_priced_requests > 0:
            actual_cost_json: Optional[float] = round(float(actual_cost_dec), 6)
        elif requests == 0:
            actual_cost_json = 0.0
        else:
            actual_cost_json = None

        # Only annotate best_value_tool when at least 2 tools have priced unit cost.
        priced_tools = [r for r in tool_rows if r["cost_per_1m_tokens"] is not None]
        best_value_tool: Optional[str] = None
        if len(priced_tools) >= 2:
            best_row = min(
                priced_tools,
                key=lambda r: (
                    r["cost_per_1m_tokens"],
                    0 if r["pricing_status"] == "full" else 1,
                    r["source"],
                ),
            )
            best_value_tool = best_row["source"]

        if sort == "tokens":
            tool_rows.sort(key=lambda r: (-r["total_tokens"], -r["calls"], r["source"]))
        elif sort == "calls":
            tool_rows.sort(key=lambda r: (-r["calls"], -r["total_tokens"], r["source"]))
        elif sort == "rate":
            tool_rows.sort(key=lambda r: (
                0 if r["cost_per_1m_tokens"] is not None else 1,
                r["cost_per_1m_tokens"] if r["cost_per_1m_tokens"] is not None else float("inf"),
                0 if r["pricing_status"] == "full" else 1,
                r["source"],
            ))
        elif sort == "name":
            tool_rows.sort(key=lambda r: (r["label"].lower(), r["source"]))
        else:
            # Default for --by tool: highest spend first, unpriced last.
            tool_rows.sort(key=lambda r: (
                0 if r["cost_usd"] is not None else 1,
                -(r["cost_usd"] if r["cost_usd"] is not None else 0.0),
                -r["total_tokens"],
                r["source"],
            ))

        if top is not None:
            tool_rows = tool_rows[:top]

        return {
            "schema": COMPARE_SCHEMA,
            "by": "tool",
            "period": effective_period,
            "period_start": period_start,
            "period_end": period_end,
            "days": computed_days,
            "timezone": tz_label,
            "demo": bool(demo),
            "sources_filter": sorted(allowed_sources) if allowed_sources is not None else [],
            "workload": {
                "input_tokens": parts_acc[0],
                "output_tokens": parts_acc[1],
                "cache_read_tokens": parts_acc[2],
                "cache_write_tokens": parts_acc[3],
                "reasoning_tokens": parts_acc[4],
                "total_tokens": total_tokens,
                "requests": requests,
                "actual_cost_usd": actual_cost_json,
                "actual_priced_tokens": actual_priced_tokens,
                "actual_unpriced_tokens": actual_unpriced_tokens,
                "actual_models": sorted(actual_models_seen),
            },
            "tools": tool_rows,
            "best_value_tool": best_value_tool,
            "sort": sort,
            "top": top,
        }

    builtin_entries = pricing_catalog.builtin_reference_entries()
    catalog = None if demo else pricing_catalog.load_catalog()
    override_rates = {} if demo else pricing_overrides.to_decimal_rates()

    parts_acc = [0, 0, 0, 0, 0]
    total_tokens = 0
    requests = 0
    actual_cost_dec = Decimal(0)
    actual_priced_requests = 0
    actual_priced_tokens = 0
    actual_unpriced_tokens = 0
    actual_models_seen = set()

    for record, _source, _rec_day in matched:
        requests += 1
        rec_model = str(record.get("model") or "unknown")
        actual_models_seen.add(rec_model)

        replay_parts, rec_total = _extract_replay_parts(record, readers)
        for idx in range(5):
            parts_acc[idx] += replay_parts[idx]
        total_tokens += rec_total

        priced_parts, resolved_rates = outcomes._model_rates(record, rates_table)
        if priced_parts is not None and resolved_rates is not None:
            actual_priced_requests += 1
            actual_priced_tokens += rec_total
            rec_cost = sum(
                (Decimal(part) * rate for part, rate in zip(priced_parts, resolved_rates)
                 if rate is not None and part),
                Decimal(0),
            ) / _MILLION
            actual_cost_dec += rec_cost
        else:
            actual_unpriced_tokens += rec_total

    if actual_priced_requests > 0:
        actual_cost_opt: Optional[Decimal] = actual_cost_dec
        actual_cost_json = round(float(actual_cost_dec), 6)
    elif requests == 0:
        actual_cost_opt = Decimal(0)
        actual_cost_json = 0.0
    else:
        actual_cost_opt = None
        actual_cost_json = None

    if models is not None:
        candidate_models = _dedupe_keep_order(models)
    else:
        candidate_models = [m for m in DEFAULT_BASKET if m in rates_table]

    if cache_sweep:
        sweep_exact: Dict[str, Tuple[Optional[Decimal], List[Optional[Decimal]]]] = {}
        sweep_data = compute_cache_sweep(
            parts_acc,
            candidate_models,
            rates_table,
            builtin_rates,
            builtin_entries,
            catalog,
            overrides=override_rates,
            _exact_out=sweep_exact,
        )
        sweep_rows = list(sweep_data["models"])
        if sort == "delta":
            sweep_rows.sort(
                key=lambda row: (
                    0 if row["max_savings_usd"] is not None else 1,
                    -(row["max_savings_usd"] if row["max_savings_usd"] is not None else 0.0),
                    0 if row["actual_cost_usd"] is not None else 1,
                    row["actual_cost_usd"] if row["actual_cost_usd"] is not None else float("inf"),
                    row["model"],
                )
            )
        elif sort == "name":
            sweep_rows.sort(key=lambda row: (row["model"].lower(), row["model"]))
        else:
            sweep_rows.sort(
                key=lambda row: (
                    0 if row["actual_cost_usd"] is not None else 1,
                    row["actual_cost_usd"] if row["actual_cost_usd"] is not None else float("inf"),
                    0 if row["complete"] else 1,
                    row["model"],
                )
            )
        if top is not None:
            sweep_rows = sweep_rows[:top]
        sweep_points = [Decimal(p) for p in DEFAULT_CACHE_SWEEP_POINTS]
        sweep_totals = _summarize_cache_sweep_totals(sweep_rows, sweep_points, exact_map=sweep_exact)
        sweep_payload = {
            "points_pct": sweep_data["points_pct"],
            "cacheable_tokens": sweep_data["cacheable_tokens"],
            "actual_cache_hit_pct": sweep_data["actual_cache_hit_pct"],
            "complete": sweep_totals["complete"],
            "partial": sweep_totals["partial"],
            "models": sweep_rows,
            "totals": sweep_totals,
        }
        return {
            "schema": COMPARE_SCHEMA,
            "by": "model",
            "mode": "cache_sweep",
            "period": effective_period,
            "period_start": period_start,
            "period_end": period_end,
            "days": computed_days,
            "timezone": tz_label,
            "demo": bool(demo),
            "sources_filter": sorted(allowed_sources) if allowed_sources is not None else [],
            "workload": {
                "input_tokens": parts_acc[0],
                "output_tokens": parts_acc[1],
                "cache_read_tokens": parts_acc[2],
                "cache_write_tokens": parts_acc[3],
                "reasoning_tokens": parts_acc[4],
                "total_tokens": total_tokens,
                "requests": requests,
                "actual_cost_usd": actual_cost_json,
                "actual_priced_tokens": actual_priced_tokens,
                "actual_unpriced_tokens": actual_unpriced_tokens,
                "actual_models": sorted(actual_models_seen),
            },
            "cache_sweep": sweep_payload,
            "points_pct": sweep_data["points_pct"],
            "models": sweep_rows,
            "totals": sweep_totals,
            "sort": sort,
            "top": top,
        }

    if cache_hit_dec is not None:
        sim_parts = _apply_cache_hit(parts_acc, cache_hit_dec)
    else:
        sim_parts = parts_acc

    exact_costs: Dict[str, Decimal] = {}
    model_rows = [
        _simulate_model(
            name,
            sim_parts,
            actual_cost_opt,
            rates_table,
            builtin_rates,
            builtin_entries,
            catalog,
            overrides=override_rates,
            exact_costs=exact_costs if budget_limit is not None else None,
        )
        for name in candidate_models
    ]
    # Always determine cheapest_complete over the full candidate set before sorting/slicing.
    cheapest_rows = sorted(
        model_rows,
        key=lambda row: (
            0 if row["known"] else 1,
            row["simulated_cost_usd"] if row["simulated_cost_usd"] is not None else float("inf"),
            0 if row["complete"] else 1,
            row["model"],
        ),
    )
    cheapest_complete: Optional[str] = None
    for row in cheapest_rows:
        if row["known"] and row["complete"]:
            cheapest_complete = row["model"]
            break

    if sort == "delta":
        model_rows.sort(
            key=lambda row: (
                0 if row["known"] else 1,
                0 if row["delta_usd"] is not None else 1,
                row["delta_usd"] if row["delta_usd"] is not None else float("inf"),
                row["simulated_cost_usd"] if row["simulated_cost_usd"] is not None else float("inf"),
                0 if row["complete"] else 1,
                row["model"],
            )
        )
    elif sort == "name":
        model_rows.sort(key=lambda row: (row["model"].lower(), row["model"]))
    else:
        model_rows = cheapest_rows

    budget_filter: Optional[Dict[str, Any]] = None
    if budget_limit is not None:
        # Exact Decimal comparison on the unrounded simulated cost. Unknown
        # models have no cost and never match; partial-rate models are compared
        # on their priced buckets only, exactly as shown (Coverage flags them).
        within = {name for name, cost in exact_costs.items() if cost <= budget_limit}
        total_candidates = len(model_rows)
        model_rows = [row for row in model_rows if row["model"] in within]
        for row in model_rows:
            cost_dec = exact_costs[row["model"]]
            row["budget_headroom_usd"] = _safe_round_decimal(budget_limit - cost_dec, 6)
            row["budget_utilization_pct"] = _safe_round_decimal(cost_dec / budget_limit * Decimal(100), 2)
        if cheapest_complete is not None and cheapest_complete not in within:
            cheapest_complete = None
        budget_filter = {
            "limit_usd": float(budget_limit),
            "matched_count": len(model_rows),
            "excluded_count": total_candidates - len(model_rows),
        }

    if top is not None:
        model_rows = model_rows[:top]

    report: Dict[str, Any] = {
        "schema": COMPARE_SCHEMA,
        "by": "model",
        "period": effective_period,
        "period_start": period_start,
        "period_end": period_end,
        "days": computed_days,
        "timezone": tz_label,
        "demo": bool(demo),
        "sources_filter": sorted(allowed_sources) if allowed_sources is not None else [],
        "workload": {
            "input_tokens": parts_acc[0],
            "output_tokens": parts_acc[1],
            "cache_read_tokens": parts_acc[2],
            "cache_write_tokens": parts_acc[3],
            "reasoning_tokens": parts_acc[4],
            "total_tokens": total_tokens,
            "requests": requests,
            "actual_cost_usd": actual_cost_json,
            "actual_priced_tokens": actual_priced_tokens,
            "actual_unpriced_tokens": actual_unpriced_tokens,
            "actual_models": sorted(actual_models_seen),
        },
        "models": model_rows,
        "cheapest_complete": cheapest_complete,
        "sort": sort,
        "top": top,
    }
    if budget_filter is not None:
        report["budget_filter"] = budget_filter
    if cache_hit_dec is not None:
        _attach_cache_simulation(
            report,
            actual_inp=parts_acc[0],
            actual_cr=parts_acc[2],
            sim_inp=sim_parts[0],
            sim_cr=sim_parts[2],
            target_pct=cache_hit_dec,
        )
    return report


def _display_width(value: str) -> int:
    width = 0
    for ch in value:
        width += 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
    return width


def _pad(value: str, width: int) -> str:
    return value + " " * max(0, width - _display_width(value))


def _rpad(value: str, width: int) -> str:
    return " " * max(0, width - _display_width(value)) + value


def _clean_label(value: Any) -> str:
    return (
        str(value)
        .replace("\x00", "")
        .replace("\r\n", " ")
        .replace("\r", " ")
        .replace("\n", " ")
        .replace("\u2028", " ")
        .replace("\u2029", " ")
        .replace("\u0085", " ")
    )


def _md_cell(value: Any) -> str:
    return _clean_label(value).replace("\\", "\\\\").replace("|", "\\|").replace("`", "\\`")


def _strip_ansi_and_ctrl(value: Any) -> str:
    text = _ANSI_ESCAPE_RE.sub("", str(value))
    text = (
        text.replace("\r\n", " ")
        .replace("\r", " ")
        .replace("\n", " ")
        .replace("\t", " ")
        .replace("\u2028", " ")
        .replace("\u2029", " ")
        .replace("\u0085", " ")
    )
    return "".join(
        ch for ch in text
        if unicodedata.category(ch) not in ("Cc", "Cf", "Zl", "Zp")
    )


def _sweep_md_cell(value: Any) -> str:
    return _md_cell(_strip_ansi_and_ctrl(value))


def _fmt_sweep_savings(usd: Optional[float], pct: Optional[float], na_text: str) -> str:
    if usd is None:
        return na_text
    usd_disp = round(float(usd), 2)
    if usd_disp == 0.0:
        usd_disp = 0.0
    base = f"-${abs(usd_disp):,.2f}" if usd_disp < 0 else _fmt_usd(usd_disp)
    if pct is not None:
        pct_disp = round(float(pct), 1)
        if pct_disp == 0.0:
            pct_disp = 0.0
        return f"{base} ({pct_disp:.1f}%)"
    return base


def _fmt_int(value: int) -> str:
    return f"{int(value):,}"


def _fmt_usd(value: float) -> str:
    return f"${value:,.2f}"


def _fmt_limit_usd(value: float) -> str:
    """Format a budget limit without hiding sub-cent precision."""
    text = format(Decimal(repr(float(value))), "f")
    whole, _, frac = text.partition(".")
    frac = frac.rstrip("0").ljust(2, "0")
    return f"${int(whole):,}.{frac}"


def _fmt_signed_usd(value: float) -> str:
    if value > 0:
        return f"+${value:,.2f}"
    if value < 0:
        return f"-${abs(value):,.2f}"
    return "$0.00"


def _fmt_pct(value: float) -> str:
    sign = "+" if value > 0 else ""
    return f"{sign}{value:.1f}%"


def _fmt_coverage(row: Dict[str, Any], lang: str) -> str:
    if not row["known"]:
        return _t(lang, "cov_unknown")
    if row["complete"]:
        return _t(lang, "cov_full")
    sep = "、" if lang == "zh" else ", "
    labels = [_t(lang, f"part_{part}") for part in row["missing_parts"]]
    return _t(lang, "cov_partial", parts=sep.join(labels))


def _fmt_actual_line(workload: Dict[str, Any], lang: str) -> str:
    actual = workload["actual_cost_usd"]
    unpriced = workload["actual_unpriced_tokens"]
    if actual is None:
        return _t(lang, "actual_line", cost=_t(lang, "actual_unpriced_only", unpriced=_fmt_int(unpriced)))
    cost_s = _fmt_usd(actual)
    if unpriced > 0:
        cost_s += _t(lang, "actual_unpriced_suffix", unpriced=_fmt_int(unpriced))
    return _t(lang, "actual_line", cost=cost_s)


def _fmt_vs_actual(row: Dict[str, Any], dash: str) -> str:
    if not row["known"] or row["delta_usd"] is None:
        return dash
    base = _fmt_signed_usd(row["delta_usd"])
    if row["delta_pct"] is not None:
        return f"{base} ({_fmt_pct(row['delta_pct'])})"
    return base


def _fmt_hit_rate(rate: Optional[float], dash: str) -> str:
    if rate is None:
        return dash
    return f"{rate * 100:.1f}%"


def _fmt_cache_hit_pct(value: Optional[float], lang: str) -> str:
    if value is None:
        return _t(lang, "cache_hit_na")
    one_dp = f"{value:.1f}"
    if float(one_dp) == value:
        return f"{one_dp}%"
    text = f"{value:.4f}".rstrip("0").rstrip(".")
    return f"{text}%"


def _fmt_unit_usd(value: Optional[float], dash: str) -> str:
    if value is None:
        return dash
    if value < 0.01 and value > 0:
        return f"${value:,.4f}"
    return f"${value:,.2f}"


def _fmt_tool_status(row: Dict[str, Any], lang: str) -> str:
    status = row["pricing_status"]
    if status == "full":
        return _t(lang, "tool_status_full")
    if status == "partial":
        return _t(lang, "tool_status_partial", priced=_fmt_int(row["priced_calls"]), calls=_fmt_int(row["calls"]))
    return _t(lang, "tool_status_unpriced")


def _csv_text_cell(value: Any) -> str:
    if value is None:
        return ""
    text = str(value).replace("\x00", "")
    if text and (text[0] in ("\t", "\r") or _CSV_FORMULA_RE.match(text)):
        return "'" + text
    return text


def _csv_num_cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _fmt_ratio_pct(value: float) -> str:
    if value == int(value):
        return f"{int(value)}"
    return f"{value:.1f}"


def _route_note_lines(routing: Dict[str, Any], lang: str) -> Tuple[str, List[str]]:
    sep = "、" if lang == "zh" else ", "
    ratio_s = _fmt_ratio_pct(routing["ratio_pct"])
    target = _clean_label(routing["target_model"])
    missing_parts = routing.get("target_missing_parts") or []
    parts_s = sep.join(_t(lang, f"part_{p}") for p in missing_parts)

    if routing["total_priced_calls"] == 0:
        headline = _t(lang, "route_headline_no_priced")
    elif routing["routed_calls"] > 0:
        savings_s = _fmt_usd(routing["savings_usd"])
        if routing["savings_pct"] is not None:
            headline = _t(
                lang,
                "route_headline",
                ratio=ratio_s,
                target=target,
                savings=savings_s,
                pct=f"{routing['savings_pct']:.1f}",
            )
        else:
            headline = _t(lang, "route_headline_nopct", ratio=ratio_s, target=target, savings=savings_s)
    elif routing["skipped_missing_rate_calls"] > 0:
        headline = _t(lang, "route_headline_missing", target=target, parts=parts_s)
    else:
        headline = _t(lang, "route_headline_none", ratio=ratio_s, target=target)

    notes: List[str] = []
    if routing["total_priced_calls"] > 0:
        notes.append(_t(
            lang,
            "route_summary_line",
            baseline=_fmt_usd(routing["baseline_cost_usd"]),
            hybrid=_fmt_usd(routing["hybrid_cost_usd"]),
            routed=_fmt_int(routing["routed_calls"]),
            total=_fmt_int(routing["total_priced_calls"]),
            kept=_fmt_int(routing["kept_flagship_calls"]),
        ))
    if routing["skipped_missing_rate_calls"] > 0 and routing["routed_calls"] > 0:
        notes.append(_t(
            lang,
            "route_note_missing",
            count=_fmt_int(routing["skipped_missing_rate_calls"]),
            parts=parts_s,
        ))
    if routing["already_cheaper_or_same"] > 0 and routing["routed_calls"] > 0:
        notes.append(_t(
            lang,
            "route_note_cheaper",
            count=_fmt_int(routing["already_cheaper_or_same"]),
        ))
    if routing["unpriced_calls"] > 0:
        notes.append(_t(
            lang,
            "route_note_unpriced",
            calls=_fmt_int(routing["unpriced_calls"]),
            tokens=_fmt_int(routing["unpriced_tokens"]),
        ))
    return headline, notes


def _optimize_note_lines(opt: Dict[str, Any], recs: Sequence[Dict[str, Any]], lang: str) -> Tuple[str, List[str]]:
    ratio_s = _fmt_ratio_pct(opt["ratio_pct"])
    dash = _t(lang, "dash")
    if opt["total_priced_calls"] == 0:
        headline = _t(lang, "route_headline_no_priced")
    elif opt.get("same_vendor") and not opt.get("dominant_vendor"):
        headline = _t(lang, "optimize_headline_no_vendor")
    elif recs:
        best = recs[0]
        target = _clean_label(best["model"])
        vendor = _clean_label(best["vendor"] or dash)
        savings_s = _fmt_usd(best["savings_usd"])
        if best["savings_pct"] is not None:
            headline = _t(
                lang,
                "optimize_headline",
                ratio=ratio_s,
                target=target,
                vendor=vendor,
                savings=savings_s,
                pct=f"{best['savings_pct']:.1f}",
            )
        else:
            headline = _t(
                lang,
                "optimize_headline_nopct",
                ratio=ratio_s,
                target=target,
                vendor=vendor,
                savings=savings_s,
            )
    else:
        headline = _t(lang, "optimize_headline_empty")

    notes: List[str] = []
    if opt["total_priced_calls"] > 0:
        notes.append(_t(
            lang,
            "optimize_summary_line",
            baseline=_fmt_usd(opt["baseline_cost_usd"]),
            evaluated=_fmt_int(opt["candidates_evaluated"]),
            winners=_fmt_int(opt["candidates_saving"]),
        ))
    if opt["unpriced_calls"] > 0:
        notes.append(_t(
            lang,
            "route_note_unpriced",
            calls=_fmt_int(opt["unpriced_calls"]),
            tokens=_fmt_int(opt["unpriced_tokens"]),
        ))
    return headline, notes


def _fmt_plan_verdict(row: Dict[str, Any], lang: str) -> str:
    label = _t(lang, f"verdict_{row['verdict']}")
    if row.get("is_best_for_source"):
        return label + _t(lang, "best_tag")
    return label


def _plan_roi_note_lines(report: Dict[str, Any], lang: str) -> Tuple[str, List[str]]:
    meta = report["plan_roi"]
    plans = report["plans"]
    priced_rows = [r for r in plans if r["value_multiplier"] is not None and r["net_savings_usd"] is not None]
    if priced_rows:
        top_row = max(
            priced_rows,
            key=lambda r: (r["value_multiplier"], r["net_savings_usd"], -r["monthly_price_usd"]),
        )
        src_disp = _clean_label(top_row["source_label"] or _t(lang, "plan_roi_source_all"))
        plan_disp = _clean_label(top_row["name"])
        price_s = _fmt_usd(top_row["monthly_price_usd"])
        api_s = _fmt_usd(top_row["monthly_equiv_api_usd"])
        mult_s = f"{top_row['value_multiplier']:.2f}"
        if top_row["verdict"] == "subscription_wins":
            headline = _t(
                lang,
                "plan_roi_headline_win",
                plan=plan_disp,
                source=src_disp,
                price=price_s,
                api=api_s,
                mult=mult_s,
                savings=_fmt_usd(top_row["net_savings_usd"]),
            )
        elif top_row["verdict"] == "api_cheaper":
            headline = _t(
                lang,
                "plan_roi_headline_api",
                plan=plan_disp,
                source=src_disp,
                price=price_s,
                api=api_s,
                mult=mult_s,
                savings=_fmt_signed_usd(top_row["net_savings_usd"]),
            )
        else:
            headline = _t(
                lang,
                "plan_roi_headline_even",
                plan=plan_disp,
                source=src_disp,
                price=price_s,
                api=api_s,
                mult=mult_s,
                savings=_fmt_signed_usd(top_row["net_savings_usd"]),
            )
    elif meta["unpriced_calls"] > 0:
        headline = _t(lang, "plan_roi_headline_unpriced")
    else:
        headline = _t(lang, "plan_roi_headline_empty")

    notes: List[str] = []
    if meta.get("custom_plans"):
        notes.append(_t(lang, "plan_roi_note_custom", count=_fmt_int(meta["plans_evaluated"])))
    no_ref = meta.get("sources_without_reference_plans") or []
    if no_ref:
        sep = "、" if lang == "zh" else ", "
        notes.append(_t(lang, "plan_roi_note_no_ref", sources=sep.join(_clean_label(s) for s in no_ref)))
    if meta["unpriced_calls"] > 0:
        notes.append(_t(
            lang,
            "plan_roi_note_unpriced",
            calls=_fmt_int(meta["unpriced_calls"]),
            tokens=_fmt_int(meta["unpriced_tokens"]),
        ))
    return headline, notes


def _team_summary_line(report: Dict[str, Any], lang: str) -> Optional[str]:
    summary = report.get("team_summary")
    if not isinstance(summary, dict):
        return None
    if summary.get("plan") is None or summary.get("team_monthly_api_usd") is None:
        return None
    src_raw = summary.get("source")
    if src_raw == "all" or not src_raw:
        src_disp = _clean_label(_t(lang, "plan_roi_source_all"))
    else:
        src_disp = _clean_label(_source_label(str(src_raw)))
    return _t(
        lang,
        "plan_roi_team_summary",
        seats=_fmt_int(summary["seats"]),
        plan=_clean_label(str(summary["plan"])),
        source=src_disp,
        api=_fmt_usd(summary["team_monthly_api_usd"]),
        plan_cost=_fmt_usd(summary["team_plan_monthly_usd"]),
        net_mo=_fmt_signed_usd(summary["team_net_monthly_savings_usd"]),
        net_yr=_fmt_signed_usd(summary["team_annual_savings_usd"]),
    )


def _header_lines(report: Dict[str, Any], lang: str) -> List[str]:
    mode = report.get("by")
    is_tool = mode == "tool"
    is_route = mode == "route"
    is_optimize = mode == "optimize"
    is_plan_roi = mode == "plan_roi"
    is_cache_sweep = report.get("mode") == "cache_sweep"
    period_label = _PERIOD_LABELS[lang].get(report["period"], report["period"])
    if is_tool:
        title_key = "title_tool_demo" if report.get("demo") else "title_tool"
    elif is_route:
        title_key = "title_route_demo" if report.get("demo") else "title_route"
    elif is_optimize:
        title_key = "title_optimize_demo" if report.get("demo") else "title_optimize"
    elif is_plan_roi:
        title_key = "title_plan_roi_demo" if report.get("demo") else "title_plan_roi"
    elif is_cache_sweep:
        title_key = "title_cache_sweep_demo" if report.get("demo") else "title_cache_sweep"
    else:
        title_key = "title_demo" if report.get("demo") else "title"
    lines = [_t(lang, title_key, period=period_label)]
    if report["period"] == "all":
        lines.append(_t(lang, "window_line_all", since=report["period_start"], until=report["period_end"]))
    elif report["days"] > 0:
        lines.append(_t(lang, "window_line", since=report["period_start"], until=report["period_end"], days=report["days"]))
    else:
        lines.append(_t(lang, "window_line_all", since=report["period_start"], until=report["period_end"]))
    if report.get("sources_filter"):
        lines.append(_t(lang, "source_line", sources=", ".join(report["sources_filter"])))
    if is_plan_roi:
        w_days = report["plan_roi"]["window_days"]
        if w_days > 0:
            lines.append(_t(lang, "plan_roi_window_line", days=w_days))
        else:
            lines.append(_t(lang, "plan_roi_window_line_unknown"))
        if int(report.get("seats", 1)) > 1:
            lines.append(_t(lang, "seats_line", seats=_fmt_int(report["seats"])))
    if is_route:
        routing = report["routing"]
        lines.append(_t(
            lang,
            "route_target_line",
            target=_clean_label(routing["target_model"]),
            ratio=_fmt_ratio_pct(routing["ratio_pct"]),
        ))
    if is_optimize:
        opt = report["optimization"]
        lines.append(_t(lang, "optimize_ratio_line", ratio=_fmt_ratio_pct(opt["ratio_pct"])))
        if opt.get("dominant_vendor"):
            v_key = "optimize_vendor_same_line" if opt.get("same_vendor") else "optimize_vendor_line"
            lines.append(_t(lang, v_key, vendor=_clean_label(opt["dominant_vendor"])))
    sort_mode = report.get("sort") or "cost"
    if sort_mode != "cost":
        sort_label = _t(lang, f"sort_{sort_mode}") if sort_mode in VALID_SORTS else str(sort_mode)
        lines.append(_t(lang, "sort_line", sort=sort_label))
    top_limit = report.get("top")
    if isinstance(top_limit, int) and not isinstance(top_limit, bool):
        lines.append(_t(lang, "top_line", top=top_limit))
    budget = report.get("budget_filter")
    if isinstance(budget, dict):
        lines.append(_t(
            lang,
            "budget_line",
            limit=_fmt_limit_usd(budget["limit_usd"]),
            matched=_fmt_int(budget["matched_count"]),
            total=_fmt_int(budget["matched_count"] + budget["excluded_count"]),
        ))
    if "simulated_cache_hit_pct" in report:
        lines.append(_t(
            lang,
            "cache_hit_line",
            sim=_fmt_cache_hit_pct(report.get("simulated_cache_hit_pct"), lang),
            actual=_fmt_cache_hit_pct(report.get("actual_cache_hit_pct"), lang),
        ))
    if is_cache_sweep:
        pts_labels = ", ".join(_fmt_sweep_point_label(p) for p in report.get("points_pct", DEFAULT_CACHE_SWEEP_POINTS))
        lines.append(_t(lang, "cache_sweep_line", points=pts_labels))
    if is_tool and report.get("best_value_tool"):
        best_src = report["best_value_tool"]
        best_label = _clean_label(_source_label(best_src))
        lines.append(_t(lang, "best_value_line", tool=best_label))
    w = report["workload"]
    lines.append(_t(
        lang, "workload_line",
        inp=_fmt_int(w["input_tokens"]),
        out=_fmt_int(w["output_tokens"]),
        cr=_fmt_int(w["cache_read_tokens"]),
        cw=_fmt_int(w["cache_write_tokens"]),
        rs=_fmt_int(w["reasoning_tokens"]),
        reqs=_fmt_int(w["requests"]),
    ))
    if w["requests"] > 0:
        lines.append(_fmt_actual_line(w, lang))
    return lines


def format_terminal(report: Dict[str, Any], lang: str = "en") -> str:
    """Render an aligned bilingual terminal model or tool comparison table."""
    lang = "zh" if lang == "zh" else "en"
    dash = _t(lang, "dash")
    lines = _header_lines(report, lang)
    w = report["workload"]
    if w["requests"] == 0:
        lines.extend(["", _t(lang, "empty")])
        return "\n".join(lines)

    if report.get("mode") == "cache_sweep":
        na_text = _t(lang, "cache_sweep_na")
        pts = list(report.get("points_pct") or DEFAULT_CACHE_SWEEP_POINTS)
        lo_lbl = pts[0] if pts else 0
        hi_lbl = pts[-1] if pts else 0
        headers: List[str] = [_t(lang, "col_model"), _t(lang, "col_actual")]
        headers.extend(_fmt_sweep_point_label(p) for p in pts)
        headers.append(_t(lang, "col_save_sweep", lo=lo_lbl, hi=hi_lbl))
        sweep_table: List[List[str]] = []
        for row in report["models"]:
            cells = [
                _strip_ansi_and_ctrl(row["label"]),
                _fmt_usd(row["actual_cost_usd"]) if row["actual_cost_usd"] is not None else na_text,
            ]
            for pt in row["points"]:
                cells.append(_fmt_usd(pt["cost_usd"]) if pt["complete"] and pt["cost_usd"] is not None else na_text)
            cells.append(_fmt_sweep_savings(row["max_savings_usd"], row["max_savings_pct"], na_text))
            sweep_table.append(cells)
        totals = report.get("totals")
        if isinstance(totals, dict) and report["models"]:
            total_lbl = _t(lang, "cache_sweep_total" if totals.get("complete") else "cache_sweep_total_partial")
            total_cells = [
                total_lbl,
                _fmt_usd(totals["actual_cost_usd"]) if totals.get("actual_cost_usd") is not None else na_text,
            ]
            for pt in totals.get("points", ()):
                total_cells.append(_fmt_usd(pt["cost_usd"]) if pt.get("complete") and pt.get("cost_usd") is not None else na_text)
            total_cells.append(_fmt_sweep_savings(totals.get("max_savings_usd"), totals.get("max_savings_pct"), na_text))
            sweep_table.append(total_cells)
        ncols = len(headers)
        widths = [
            max([_display_width(headers[i])] + [_display_width(r[i]) for r in sweep_table])
            for i in range(ncols)
        ]
        lines.append("")
        hdr_parts = [_pad(headers[0], widths[0])]
        hdr_parts.extend(_rpad(headers[i], widths[i]) for i in range(1, ncols))
        lines.append("  " + "  ".join(hdr_parts))
        for r in sweep_table:
            row_parts = [_pad(r[0], widths[0])]
            row_parts.extend(_rpad(r[i], widths[i]) for i in range(1, ncols))
            lines.append("  " + "  ".join(row_parts))
        footnote_key = "footnote_cache_sweep_demo" if report.get("demo") else "footnote_cache_sweep"
        lines.extend(["", _t(lang, footnote_key)])
        return "\n".join(lines)

    if report.get("by") == "plan_roi":
        is_team = int(report.get("seats", 1)) > 1
        headline, notes = _plan_roi_note_lines(report, lang)
        lines.extend(["", f"  {headline}"])
        if is_team:
            team_line = _team_summary_line(report, lang)
            if team_line is not None:
                lines.append(f"  {team_line}")
        for note in notes:
            lines.append(f"  {note}")
        if report["plans"]:
            roi_table: List[Tuple[str, ...]] = []
            for row in report["plans"]:
                plan_s = _clean_label(row["name"])
                src_s = _clean_label(row["source_label"] or _t(lang, "plan_roi_source_all"))
                price_s = _fmt_usd(row["monthly_price_usd"])
                api_w_s = _fmt_usd(row["api_spend_usd"]) if row["api_spend_usd"] is not None else dash
                api_m_s = _fmt_usd(row["monthly_equiv_api_usd"]) if row["monthly_equiv_api_usd"] is not None else dash
                mult_s = f"{row['value_multiplier']:.2f}x" if row["value_multiplier"] is not None else dash
                net_s = _fmt_signed_usd(row["net_savings_usd"]) if row["net_savings_usd"] is not None else dash
                verdict_s = _fmt_plan_verdict(row, lang)
                if is_team:
                    t_yr_val = row.get("team_annual_savings_usd")
                    t_yr_s = _fmt_signed_usd(t_yr_val) if t_yr_val is not None else dash
                    roi_table.append((plan_s, src_s, price_s, api_w_s, api_m_s, mult_s, net_s, t_yr_s, verdict_s))
                else:
                    roi_table.append((plan_s, src_s, price_s, api_w_s, api_m_s, mult_s, net_s, verdict_s))
            if is_team:
                headers_p: Tuple[str, ...] = (
                    _t(lang, "col_plan"),
                    _t(lang, "col_source"),
                    _t(lang, "col_plan_price"),
                    _t(lang, "col_api_window"),
                    _t(lang, "col_api_30d"),
                    _t(lang, "col_multiple"),
                    _t(lang, "col_net_savings"),
                    _t(lang, "col_team_annual"),
                    _t(lang, "col_verdict"),
                )
            else:
                headers_p = (
                    _t(lang, "col_plan"),
                    _t(lang, "col_source"),
                    _t(lang, "col_plan_price"),
                    _t(lang, "col_api_window"),
                    _t(lang, "col_api_30d"),
                    _t(lang, "col_multiple"),
                    _t(lang, "col_net_savings"),
                    _t(lang, "col_verdict"),
                )
            ncols = len(headers_p)
            widths_p = [
                max([_display_width(headers_p[i])] + [_display_width(r[i]) for r in roi_table])
                for i in range(ncols)
            ]
            lines.append("")
            if is_team:
                lines.append(
                    f"  {_pad(headers_p[0], widths_p[0])}  {_pad(headers_p[1], widths_p[1])}  "
                    f"{_rpad(headers_p[2], widths_p[2])}  {_rpad(headers_p[3], widths_p[3])}  "
                    f"{_rpad(headers_p[4], widths_p[4])}  {_rpad(headers_p[5], widths_p[5])}  "
                    f"{_rpad(headers_p[6], widths_p[6])}  {_rpad(headers_p[7], widths_p[7])}  "
                    f"{headers_p[8]}"
                )
                for r in roi_table:
                    lines.append(
                        f"  {_pad(r[0], widths_p[0])}  {_pad(r[1], widths_p[1])}  "
                        f"{_rpad(r[2], widths_p[2])}  {_rpad(r[3], widths_p[3])}  "
                        f"{_rpad(r[4], widths_p[4])}  {_rpad(r[5], widths_p[5])}  "
                        f"{_rpad(r[6], widths_p[6])}  {_rpad(r[7], widths_p[7])}  "
                        f"{r[8]}"
                    )
            else:
                lines.append(
                    f"  {_pad(headers_p[0], widths_p[0])}  {_pad(headers_p[1], widths_p[1])}  "
                    f"{_rpad(headers_p[2], widths_p[2])}  {_rpad(headers_p[3], widths_p[3])}  "
                    f"{_rpad(headers_p[4], widths_p[4])}  {_rpad(headers_p[5], widths_p[5])}  "
                    f"{_rpad(headers_p[6], widths_p[6])}  {headers_p[7]}"
                )
                for r in roi_table:
                    lines.append(
                        f"  {_pad(r[0], widths_p[0])}  {_pad(r[1], widths_p[1])}  "
                        f"{_rpad(r[2], widths_p[2])}  {_rpad(r[3], widths_p[3])}  "
                        f"{_rpad(r[4], widths_p[4])}  {_rpad(r[5], widths_p[5])}  "
                        f"{_rpad(r[6], widths_p[6])}  {r[7]}"
                    )
        footnote_key = "footnote_plan_roi_demo" if report.get("demo") else "footnote_plan_roi"
        lines.extend(["", _t(lang, footnote_key)])
        return "\n".join(lines)

    if report.get("by") == "optimize":
        opt = report["optimization"]
        recs = report["recommendations"]
        headline, notes = _optimize_note_lines(opt, recs, lang)
        lines.extend(["", f"  {headline}"])
        for note in notes:
            lines.append(f"  {note}")
        if recs:
            opt_table: List[Tuple[str, str, str, str, str, str, str]] = []
            for row in recs:
                rank_s = f"#{row['rank']}"
                model_s = _clean_label(row["model"])
                vendor_s = _clean_label(row["vendor"] or dash)
                routed_s = _fmt_int(row["routed_calls"])
                hyb_s = _fmt_usd(row["hybrid_cost_usd"])
                sav_s = f"-{_fmt_usd(row['savings_usd'])}"
                pct_s = f"-{row['savings_pct']:.1f}%" if row["savings_pct"] is not None else dash
                opt_table.append((rank_s, model_s, vendor_s, routed_s, hyb_s, sav_s, pct_s))
            headers_o = (
                _t(lang, "col_rank"),
                _t(lang, "col_model"),
                _t(lang, "col_vendor"),
                _t(lang, "col_routed"),
                _t(lang, "col_hybrid"),
                _t(lang, "col_savings"),
                _t(lang, "col_change"),
            )
            widths_o = [
                max([_display_width(headers_o[i])] + [_display_width(r[i]) for r in opt_table])
                for i in range(7)
            ]
            lines.append("")
            lines.append(
                f"  {_rpad(headers_o[0], widths_o[0])}  {_pad(headers_o[1], widths_o[1])}  "
                f"{_pad(headers_o[2], widths_o[2])}  {_rpad(headers_o[3], widths_o[3])}  "
                f"{_rpad(headers_o[4], widths_o[4])}  {_rpad(headers_o[5], widths_o[5])}  {headers_o[6]}"
            )
            for r in opt_table:
                lines.append(
                    f"  {_rpad(r[0], widths_o[0])}  {_pad(r[1], widths_o[1])}  "
                    f"{_pad(r[2], widths_o[2])}  {_rpad(r[3], widths_o[3])}  "
                    f"{_rpad(r[4], widths_o[4])}  {_rpad(r[5], widths_o[5])}  {r[6]}"
                )
        footnote_key = "footnote_optimize_demo" if report.get("demo") else "footnote_optimize"
        lines.extend(["", _t(lang, footnote_key)])
        return "\n".join(lines)

    if report.get("by") == "route":
        routing = report["routing"]
        headline, notes = _route_note_lines(routing, lang)
        lines.extend(["", f"  {headline}"])
        for note in notes:
            lines.append(f"  {note}")
        if report["models"]:
            route_table: List[Tuple[str, str, str, str, str, str]] = []
            for row in report["models"]:
                model_s = _clean_label(row["model"])
                calls_s = _fmt_int(row["total_calls"])
                routed_s = _fmt_int(row["routed_calls"])
                base_s = _fmt_usd(row["baseline_cost_usd"])
                hyb_s = _fmt_usd(row["hybrid_cost_usd"])
                if row["savings_usd"] > 0:
                    sav_s = f"-{_fmt_usd(row['savings_usd'])}"
                    if row["savings_pct"] is not None:
                        sav_s += f" (-{row['savings_pct']:.1f}%)"
                else:
                    sav_s = "$0.00"
                route_table.append((model_s, calls_s, routed_s, base_s, hyb_s, sav_s))
            headers_r = (
                _t(lang, "col_orig_model"),
                _t(lang, "col_calls"),
                _t(lang, "col_routed"),
                _t(lang, "col_baseline"),
                _t(lang, "col_hybrid"),
                _t(lang, "col_savings"),
            )
            widths_r = [
                max([_display_width(headers_r[i])] + [_display_width(r[i]) for r in route_table])
                for i in range(6)
            ]
            lines.append("")
            lines.append(
                f"  {_pad(headers_r[0], widths_r[0])}  {_rpad(headers_r[1], widths_r[1])}  "
                f"{_rpad(headers_r[2], widths_r[2])}  {_rpad(headers_r[3], widths_r[3])}  "
                f"{_rpad(headers_r[4], widths_r[4])}  {headers_r[5]}"
            )
            for r in route_table:
                lines.append(
                    f"  {_pad(r[0], widths_r[0])}  {_rpad(r[1], widths_r[1])}  "
                    f"{_rpad(r[2], widths_r[2])}  {_rpad(r[3], widths_r[3])}  "
                    f"{_rpad(r[4], widths_r[4])}  {r[5]}"
                )
        footnote_key = "footnote_route_demo" if report.get("demo") else "footnote_route"
        lines.extend(["", _t(lang, footnote_key)])
        return "\n".join(lines)

    if report.get("by") == "tool":
        best_src = report.get("best_value_tool")
        tool_table: List[Tuple[str, str, str, str, str, str, str, str, str]] = []
        for row in report["tools"]:
            is_best = bool(best_src and row["source"] == best_src)
            label_s = _clean_label(row["label"])
            calls_s = _fmt_int(row["calls"])
            toks_s = _fmt_int(row["total_tokens"])
            hit_s = _fmt_hit_rate(row["cache_hit_rate"], dash)
            cost_s = _fmt_usd(row["cost_usd"]) if row["cost_usd"] is not None else _t(lang, "tool_cost_unpriced")
            per_1m_s = _fmt_unit_usd(row["cost_per_1m_tokens"], dash)
            per_call_s = _fmt_unit_usd(row["cost_per_call"], dash)
            top_m_s = _clean_label(row["top_model"]) if row.get("top_model") else dash
            status_s = _fmt_tool_status(row, lang) + (_t(lang, "best_value_tag") if is_best else "")
            tool_table.append((label_s, calls_s, toks_s, hit_s, cost_s, per_1m_s, per_call_s, top_m_s, status_s))

        headers = (
            _t(lang, "col_tool"),
            _t(lang, "col_calls"),
            _t(lang, "col_tokens"),
            _t(lang, "col_cache_hit"),
            _t(lang, "col_cost"),
            _t(lang, "col_per_1m"),
            _t(lang, "col_per_call"),
            _t(lang, "col_top_model"),
            _t(lang, "col_status"),
        )
        widths = [
            max([_display_width(headers[i])] + [_display_width(r[i]) for r in tool_table])
            for i in range(9)
        ]
        lines.append("")
        lines.append(
            f"  {_pad(headers[0], widths[0])}  {_rpad(headers[1], widths[1])}  "
            f"{_rpad(headers[2], widths[2])}  {_rpad(headers[3], widths[3])}  "
            f"{_rpad(headers[4], widths[4])}  {_rpad(headers[5], widths[5])}  "
            f"{_rpad(headers[6], widths[6])}  {_pad(headers[7], widths[7])}  {headers[8]}"
        )
        for r in tool_table:
            lines.append(
                f"  {_pad(r[0], widths[0])}  {_rpad(r[1], widths[1])}  "
                f"{_rpad(r[2], widths[2])}  {_rpad(r[3], widths[3])}  "
                f"{_rpad(r[4], widths[4])}  {_rpad(r[5], widths[5])}  "
                f"{_rpad(r[6], widths[6])}  {_pad(r[7], widths[7])}  {r[8]}"
            )
        footnote_key = "footnote_tool_demo" if report.get("demo") else "footnote_tool"
        lines.extend(["", _t(lang, footnote_key)])
        return "\n".join(lines)

    cheapest_complete = report.get("cheapest_complete")
    table_rows: List[Tuple[str, str, str, str]] = []
    for row in report["models"]:
        is_best = bool(cheapest_complete and row["model"] == cheapest_complete and row["known"] and row["complete"])
        model_s = _clean_label(row["label"])
        sim_s = _fmt_usd(row["simulated_cost_usd"]) if row["known"] and row["simulated_cost_usd"] is not None else dash
        vs_s = _fmt_vs_actual(row, dash)
        cov_s = _fmt_coverage(row, lang) + (_t(lang, "best_tag") if is_best else "")
        table_rows.append((model_s, sim_s, vs_s, cov_s))

    headers = (
        _t(lang, "col_model"),
        _t(lang, "col_sim_cost"),
        _t(lang, "col_vs_actual"),
        _t(lang, "col_coverage"),
    )
    widths = [
        max([_display_width(headers[i])] + [_display_width(r[i]) for r in table_rows])
        for i in range(4)
    ]

    lines.append("")
    lines.append(
        f"  {_pad(headers[0], widths[0])}  {_rpad(headers[1], widths[1])}  "
        f"{_rpad(headers[2], widths[2])}  {headers[3]}"
    )
    for model_s, sim_s, vs_s, cov_s in table_rows:
        lines.append(
            f"  {_pad(model_s, widths[0])}  {_rpad(sim_s, widths[1])}  "
            f"{_rpad(vs_s, widths[2])}  {cov_s}"
        )

    budget = report.get("budget_filter")
    if isinstance(budget, dict) and not table_rows:
        lines.extend(["", _t(lang, "budget_none", limit=_fmt_limit_usd(budget["limit_usd"]))])

    footnote_key = "footnote_demo" if report.get("demo") else "footnote"
    lines.extend(["", _t(lang, footnote_key)])
    return "\n".join(lines)


def format_markdown(report: Dict[str, Any], lang: str = "en") -> str:
    """Render an escaped GitHub-flavored Markdown comparison table."""
    lang = "zh" if lang == "zh" else "en"
    dash = _t(lang, "dash")
    header = _header_lines(report, lang)
    lines = [f"## {header[0]}", ""]
    for meta in header[1:]:
        cleaned_meta = ": ".join(part.strip() for part in meta.split(":", 1)) if ":" in meta else meta
        lines.append(f"- {_md_cell(cleaned_meta)}")
    lines.append("")

    if report["workload"]["requests"] == 0:
        lines.append(_t(lang, "empty"))
        return "\n".join(lines)

    if report.get("mode") == "cache_sweep":
        na_text = _t(lang, "cache_sweep_na")
        pts = list(report.get("points_pct") or DEFAULT_CACHE_SWEEP_POINTS)
        lo_lbl = pts[0] if pts else 0
        hi_lbl = pts[-1] if pts else 0
        md_headers = [_t(lang, "col_model"), _t(lang, "col_actual")]
        md_headers.extend(_fmt_sweep_point_label(p) for p in pts)
        md_headers.append(_t(lang, "col_save_sweep", lo=lo_lbl, hi=hi_lbl))
        lines.append("| " + " | ".join(_sweep_md_cell(h) for h in md_headers) + " |")
        aligns = ["---"] + ["---:"] * (len(md_headers) - 1)
        lines.append("|" + "|".join(aligns) + "|")
        for row in report["models"]:
            cells = [
                f"`{_sweep_md_cell(row['label'])}`",
                _fmt_usd(row["actual_cost_usd"]) if row["actual_cost_usd"] is not None else na_text,
            ]
            for pt in row["points"]:
                cells.append(_fmt_usd(pt["cost_usd"]) if pt["complete"] and pt["cost_usd"] is not None else na_text)
            cells.append(_sweep_md_cell(_fmt_sweep_savings(row["max_savings_usd"], row["max_savings_pct"], na_text)))
            lines.append("| " + " | ".join(cells) + " |")
        totals = report.get("totals")
        if isinstance(totals, dict) and report["models"]:
            total_lbl = _t(lang, "cache_sweep_total" if totals.get("complete") else "cache_sweep_total_partial")
            total_cells = [
                f"**{_sweep_md_cell(total_lbl)}**",
                _fmt_usd(totals["actual_cost_usd"]) if totals.get("actual_cost_usd") is not None else na_text,
            ]
            for pt in totals.get("points", ()):
                total_cells.append(_fmt_usd(pt["cost_usd"]) if pt.get("complete") and pt.get("cost_usd") is not None else na_text)
            total_cells.append(_sweep_md_cell(_fmt_sweep_savings(totals.get("max_savings_usd"), totals.get("max_savings_pct"), na_text)))
            lines.append("| " + " | ".join(total_cells) + " |")
        footnote_key = "footnote_cache_sweep_demo" if report.get("demo") else "footnote_cache_sweep"
        lines.extend(["", f"> {_t(lang, footnote_key)}"])
        return "\n".join(lines)

    if report.get("by") == "plan_roi":
        is_team = int(report.get("seats", 1)) > 1
        headline, notes = _plan_roi_note_lines(report, lang)
        lines.append(f"**{_md_cell(headline)}**")
        if is_team:
            team_line = _team_summary_line(report, lang)
            if team_line is not None:
                lines.append(f"- {_md_cell(team_line)}")
        for note in notes:
            lines.append(f"- {_md_cell(note)}")
        lines.append("")
        if report["plans"]:
            if is_team:
                lines.extend([
                    (
                        f"| {_t(lang, 'col_plan')} | {_t(lang, 'col_source')} | "
                        f"{_t(lang, 'col_plan_price')} | {_t(lang, 'col_api_window')} | "
                        f"{_t(lang, 'col_api_30d')} | {_t(lang, 'col_multiple')} | "
                        f"{_t(lang, 'col_net_savings')} | {_t(lang, 'col_team_annual')} | "
                        f"{_t(lang, 'col_verdict')} |"
                    ),
                    "|---|---|---:|---:|---:|---:|---:|---:|---|",
                ])
            else:
                lines.extend([
                    (
                        f"| {_t(lang, 'col_plan')} | {_t(lang, 'col_source')} | "
                        f"{_t(lang, 'col_plan_price')} | {_t(lang, 'col_api_window')} | "
                        f"{_t(lang, 'col_api_30d')} | {_t(lang, 'col_multiple')} | "
                        f"{_t(lang, 'col_net_savings')} | {_t(lang, 'col_verdict')} |"
                    ),
                    "|---|---|---:|---:|---:|---:|---:|---|",
                ])
            for row in report["plans"]:
                plan_raw = _md_cell(row["name"])
                plan_s = f"**{plan_raw}**" if row.get("is_best_for_source") else plan_raw
                src_s = _md_cell(row["source_label"] or _t(lang, "plan_roi_source_all"))
                price_s = _fmt_usd(row["monthly_price_usd"])
                api_w_s = _fmt_usd(row["api_spend_usd"]) if row["api_spend_usd"] is not None else dash
                api_m_s = _fmt_usd(row["monthly_equiv_api_usd"]) if row["monthly_equiv_api_usd"] is not None else dash
                mult_s = f"{row['value_multiplier']:.2f}x" if row["value_multiplier"] is not None else dash
                net_s = _fmt_signed_usd(row["net_savings_usd"]) if row["net_savings_usd"] is not None else dash
                verdict_raw = _t(lang, f"verdict_{row['verdict']}")
                if row.get("is_best_for_source"):
                    verdict_raw += _t(lang, "best_md_tag")
                verdict_s = _md_cell(verdict_raw)
                if is_team:
                    t_yr_val = row.get("team_annual_savings_usd")
                    t_yr_s = _fmt_signed_usd(t_yr_val) if t_yr_val is not None else dash
                    lines.append(
                        f"| {plan_s} | {src_s} | {price_s} | {api_w_s} | "
                        f"{api_m_s} | {mult_s} | {net_s} | {t_yr_s} | {verdict_s} |"
                    )
                else:
                    lines.append(
                        f"| {plan_s} | {src_s} | {price_s} | {api_w_s} | "
                        f"{api_m_s} | {mult_s} | {net_s} | {verdict_s} |"
                    )
        footnote_key = "footnote_plan_roi_demo" if report.get("demo") else "footnote_plan_roi"
        lines.extend(["", f"> {_t(lang, footnote_key)}"])
        return "\n".join(lines)

    if report.get("by") == "optimize":
        opt = report["optimization"]
        recs = report["recommendations"]
        headline, notes = _optimize_note_lines(opt, recs, lang)
        lines.append(f"**{_md_cell(headline)}**")
        for note in notes:
            lines.append(f"- {_md_cell(note)}")
        lines.append("")
        if recs:
            lines.extend([
                (
                    f"| {_t(lang, 'col_rank')} | {_t(lang, 'col_model')} | "
                    f"{_t(lang, 'col_vendor')} | {_t(lang, 'col_routed')} | "
                    f"{_t(lang, 'col_hybrid')} | {_t(lang, 'col_savings')} | "
                    f"{_t(lang, 'col_change')} |"
                ),
                "|---:|---|---|---:|---:|---:|---:|",
            ])
            for row in recs:
                rank_s = f"#{row['rank']}"
                model_code = f"`{_md_cell(row['model'])}`"
                model_s = f"**{model_code}**" if row["rank"] == 1 else model_code
                vendor_s = _md_cell(row["vendor"] or dash)
                routed_s = _fmt_int(row["routed_calls"])
                hyb_s = _fmt_usd(row["hybrid_cost_usd"])
                sav_s = f"-{_fmt_usd(row['savings_usd'])}"
                pct_s = f"-{row['savings_pct']:.1f}%" if row["savings_pct"] is not None else dash
                lines.append(f"| {rank_s} | {model_s} | {vendor_s} | {routed_s} | {hyb_s} | {sav_s} | {pct_s} |")
        footnote_key = "footnote_optimize_demo" if report.get("demo") else "footnote_optimize"
        lines.extend(["", f"> {_t(lang, footnote_key)}"])
        return "\n".join(lines)

    if report.get("by") == "route":
        routing = report["routing"]
        headline, notes = _route_note_lines(routing, lang)
        lines.append(f"**{_md_cell(headline)}**")
        for note in notes:
            lines.append(f"- {_md_cell(note)}")
        lines.append("")
        if report["models"]:
            lines.extend([
                (
                    f"| {_t(lang, 'col_orig_model')} | {_t(lang, 'col_calls')} | "
                    f"{_t(lang, 'col_routed')} | {_t(lang, 'col_baseline')} | "
                    f"{_t(lang, 'col_hybrid')} | {_t(lang, 'col_savings')} | "
                    f"{_t(lang, 'col_change')} |"
                ),
                "|---|---:|---:|---:|---:|---:|---:|",
            ])
            for row in report["models"]:
                model_s = f"`{_md_cell(row['model'])}`"
                calls_s = _fmt_int(row["total_calls"])
                routed_s = _fmt_int(row["routed_calls"])
                base_s = _fmt_usd(row["baseline_cost_usd"])
                hyb_s = _fmt_usd(row["hybrid_cost_usd"])
                sav_s = f"-{_fmt_usd(row['savings_usd'])}" if row["savings_usd"] > 0 else "$0.00"
                pct_s = f"-{row['savings_pct']:.1f}%" if row["savings_usd"] > 0 and row["savings_pct"] is not None else dash
                lines.append(f"| {model_s} | {calls_s} | {routed_s} | {base_s} | {hyb_s} | {sav_s} | {pct_s} |")
        footnote_key = "footnote_route_demo" if report.get("demo") else "footnote_route"
        lines.extend(["", f"> {_t(lang, footnote_key)}"])
        return "\n".join(lines)

    if report.get("by") == "tool":
        lines.extend([
            (
                f"| {_t(lang, 'col_tool')} | {_t(lang, 'col_calls')} | "
                f"{_t(lang, 'col_tokens')} | {_t(lang, 'col_cache_hit')} | "
                f"{_t(lang, 'col_cost')} | {_t(lang, 'col_per_1m')} | "
                f"{_t(lang, 'col_per_call')} | {_t(lang, 'col_top_model')} | "
                f"{_t(lang, 'col_status')} |"
            ),
            "|---|---:|---:|---:|---:|---:|---:|---|---|",
        ])
        best_src = report.get("best_value_tool")
        for row in report["tools"]:
            is_best = bool(best_src and row["source"] == best_src)
            raw_label = _md_cell(row["label"])
            label_s = f"**{raw_label}**" if is_best else raw_label
            calls_s = _fmt_int(row["calls"])
            toks_s = _fmt_int(row["total_tokens"])
            hit_s = _fmt_hit_rate(row["cache_hit_rate"], dash)
            cost_s = _fmt_usd(row["cost_usd"]) if row["cost_usd"] is not None else _md_cell(_t(lang, "tool_cost_unpriced"))
            per_1m_s = _fmt_unit_usd(row["cost_per_1m_tokens"], dash)
            per_call_s = _fmt_unit_usd(row["cost_per_call"], dash)
            top_m_s = f"`{_md_cell(row['top_model'])}`" if row.get("top_model") else dash
            status_raw = _fmt_tool_status(row, lang) + (_t(lang, "best_value_md_tag") if is_best else "")
            status_s = _md_cell(status_raw)
            lines.append(
                f"| {label_s} | {calls_s} | {toks_s} | {hit_s} | {cost_s} | "
                f"{per_1m_s} | {per_call_s} | {top_m_s} | {status_s} |"
            )
        footnote_key = "footnote_tool_demo" if report.get("demo") else "footnote_tool"
        lines.extend(["", f"> {_t(lang, footnote_key)}"])
        return "\n".join(lines)

    lines.extend([
        (
            f"| {_t(lang, 'col_model')} | {_t(lang, 'col_sim_cost')} | "
            f"{_t(lang, 'col_delta')} | {_t(lang, 'col_change')} | {_t(lang, 'col_coverage')} |"
        ),
        "|---|---:|---:|---:|---|",
    ])
    cheapest_complete = report.get("cheapest_complete")
    for row in report["models"]:
        is_best = bool(cheapest_complete and row["model"] == cheapest_complete and row["known"] and row["complete"])
        model_code = f"`{_md_cell(row['label'])}`"
        model_s = f"**{model_code}**" if is_best else model_code
        if row["known"] and row["simulated_cost_usd"] is not None:
            sim_s = _fmt_usd(row["simulated_cost_usd"])
        else:
            sim_s = dash
        delta_s = _fmt_signed_usd(row["delta_usd"]) if row["known"] and row["delta_usd"] is not None else dash
        pct_s = _fmt_pct(row["delta_pct"]) if row["known"] and row["delta_pct"] is not None else dash
        cov_raw = _fmt_coverage(row, lang) + (_t(lang, "best_md_tag") if is_best else "")
        cov_s = _md_cell(cov_raw)
        lines.append(f"| {model_s} | {sim_s} | {delta_s} | {pct_s} | {cov_s} |")

    budget = report.get("budget_filter")
    if isinstance(budget, dict) and not report["models"]:
        lines.extend(["", _md_cell(_t(lang, "budget_none", limit=_fmt_limit_usd(budget["limit_usd"])))])

    footnote_key = "footnote_demo" if report.get("demo") else "footnote"
    lines.extend(["", f"> {_t(lang, footnote_key)}"])
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Multi-model mix simulator and bilingual Markdown card
# ---------------------------------------------------------------------------

_MIX_PATH_STOP_CHARS = frozenset("'\"<>|;,]}`")
_MIX_PATH_STRONG_CONNECTORS = frozenset({
    "and", "or", "see", "via", "is", "was", "then", "also",
})
_MIX_PATH_WEAK_CONNECTORS = frozenset({
    "with", "from", "for", "to", "in", "on", "at", "by", "of",
})
_MIX_KNOWN_MODEL_PREFIXES = frozenset({
    "openai", "anthropic", "google", "deepseek", "zhipu", "mistral",
    "meta", "qwen", "cohere", "moonshot", "xai", "nvidia", "bedrock",
    "azure", "vertex", "openrouter",
})
_MIX_DATE_SLASH_RE = re.compile(r"^\d{4}/\d{1,2}/\d{1,2}$")
_MIX_PATH_EXT_RE = re.compile(r"\.[A-Za-z0-9]{1,8}$")
_MIX_FILE_EXT_RE = re.compile(
    r"\.(?:txt|log|json|jsonl|py|js|ts|tsx|jsx|md|yml|yaml|toml|csv|xml|html|css|"
    r"pdf|xlsx|docx|pem|key|env|sh|cfg|ini|conf|db|sqlite|zip|tar|gz|bin|exe|dmg|pkg)$",
    re.IGNORECASE,
)
_MIX_ARCH_TAG_RE = re.compile(r"^\((?:x86|x64|arm64|32-bit|64-bit)\)$", re.IGNORECASE)
_MIX_VERSION_TAG_RE = re.compile(r"^v\d+(?:\.\d+)*$", re.IGNORECASE)
_MIX_LEFT_PREFIX_CHARS = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_.:-"
)
_MIX_POSIX_ROOT_NAMES = (
    r"Users|home|root|tmp|var|private|etc|opt|usr|Library|System|Volumes|mnt|media"
)
_MIX_PATH_START_RE = re.compile(
    r"(?i)"
    r"(?P<url>\bhttps?://[^\s'\"<>|;,)\]`\\]+)"
    r"|(?P<file>\bfile:[^\s'\"<>|;,)\]`]*)"
    r"|(?P<unc>\\\\[^\\/\s'\"<>|;,)\]`]+\\[^\\/\s'\"<>|;,)\]`]+(?:\\[^\s'\"<>|;,)\]`]*)?)"
    r"|(?P<uncfwd>//[^\\/\s'\"<>|;,)\]`]+/[^\\/\s'\"<>|;,)\]`]+(?:/[^\s'\"<>|;,)\]`]*)?)"
    r"|(?P<win>(?<![A-Za-z0-9])[A-Za-z]:[\\/][^\s'\"<>|;,)\]`]*)"
    rf"|(?P<winroot>\\(?:{_MIX_POSIX_ROOT_NAMES})(?:\\[^\s'\"<>|;,)\]`]*|\b))"
    rf"|(?P<posixroot>/(?:{_MIX_POSIX_ROOT_NAMES})(?:/[^\s'\"<>|;,)\]`]*|\b))"
    r"|(?P<tilde>(?<![A-Za-z0-9_~-])~[^\s/\\:'\"<>|;,)\]`~]{0,64}[\\/][^\s'\"<>|;,)\]`]*)"
    r"|(?P<posixmulti>(?<![A-Za-z0-9_.\-:])/(?:[^\s/'\"<>|;,)\]`]+/)+[^\s'\"<>|;,)\]`]*)"
)
_MIX_PATH_PREFIX_STOP = re.compile(
    r"(?i)^(?:https?://|file:|sk-|gh[pousr]_|Bearer\b|token=|api[_-]?key=|password=|secret=)"
)


def _is_safe_mix_token_int(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return False
    try:
        return math.isfinite(float(value))
    except OverflowError:
        return False


def _safe_mix_token_int(value: Any) -> int:
    return value if _is_safe_mix_token_int(value) else 0


def _coerce_mix_weight(raw: Any, model_name: str) -> Decimal:
    if isinstance(raw, bool):
        raise ValueError(f"invalid weight for {model_name!r}: bool is not allowed")
    if isinstance(raw, int):
        try:
            as_float = float(raw)
        except OverflowError as exc:
            raise ValueError(f"invalid weight for {model_name!r}: value out of range") from exc
        if not math.isfinite(as_float) or raw <= 0:
            raise ValueError(f"invalid weight for {model_name!r}: must be finite and > 0")
        return Decimal(raw)
    if isinstance(raw, float):
        if not math.isfinite(raw) or raw <= 0.0:
            raise ValueError(f"invalid weight for {model_name!r}: must be finite and > 0")
        return Decimal(str(raw))
    if isinstance(raw, Decimal):
        if not raw.is_finite() or raw <= 0:
            raise ValueError(f"invalid weight for {model_name!r}: must be finite and > 0")
        try:
            as_float = float(raw)
        except OverflowError as exc:
            raise ValueError(f"invalid weight for {model_name!r}: value out of range") from exc
        if not math.isfinite(as_float) or as_float <= 0.0:
            raise ValueError(f"invalid weight for {model_name!r}: must be finite and > 0")
        return raw
    raise ValueError(f"invalid weight for {model_name!r}: expected int, float, or Decimal")


def _parse_mix_allocations(allocations: Any) -> List[Tuple[str, Decimal]]:
    from collections.abc import Mapping, Sequence as AbcSequence

    if isinstance(allocations, Mapping):
        raw_items = list(allocations.items())
    elif isinstance(allocations, AbcSequence) and not isinstance(allocations, (str, bytes, bytearray)):
        raw_items = []
        for entry in allocations:
            if not isinstance(entry, (tuple, list)) or len(entry) != 2:
                raise ValueError("invalid allocation entry: expected (model, weight) pair")
            raw_items.append((entry[0], entry[1]))
    else:
        raise ValueError("invalid allocations: expected mapping or sequence of (model, weight) pairs")

    if not raw_items:
        raise ValueError("invalid allocations: must not be empty")

    parsed: List[Tuple[str, Decimal]] = []
    seen = set()
    for raw_model, raw_weight in raw_items:
        if not isinstance(raw_model, str):
            raise ValueError("invalid model name in allocations: expected string")
        model_name = raw_model.strip()
        if not model_name:
            raise ValueError("invalid model name in allocations: must not be empty")
        if model_name in seen:
            raise ValueError(f"duplicate model allocation: {model_name!r}")
        seen.add(model_name)
        weight_dec = _coerce_mix_weight(raw_weight, model_name)
        parsed.append((model_name, weight_dec))
    return parsed


def _sanitize_mix_rate_slot(raw: Any) -> Optional[Decimal]:
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        try:
            if not math.isfinite(float(raw)) or raw < 0:
                return None
        except OverflowError:
            return None
        return Decimal(raw)
    if isinstance(raw, float):
        if not math.isfinite(raw) or raw < 0.0:
            return None
        return Decimal(str(raw))
    if isinstance(raw, Decimal):
        if not raw.is_finite() or raw < 0:
            return None
        try:
            if not math.isfinite(float(raw)):
                return None
        except OverflowError:
            return None
        return raw
    return None


def _sanitize_injected_rates_table(rates_table: Any) -> Dict[str, List[Optional[Decimal]]]:
    from collections.abc import Mapping
    from . import outcomes

    if not isinstance(rates_table, Mapping):
        raise ValueError("invalid rates_table: expected mapping or None")
    is_rates_table = isinstance(rates_table, outcomes._RatesTable)
    raw_override_keys = (
        rates_table.override_keys
        if is_rates_table and isinstance(getattr(rates_table, "override_keys", None), (set, frozenset))
        else frozenset()
    )
    raw_catalog_keys = (
        rates_table.catalog_keys
        if is_rates_table and isinstance(getattr(rates_table, "catalog_keys", None), (set, frozenset))
        else frozenset()
    )
    raw_gemini_alias_keys = (
        rates_table.gemini_alias_keys
        if is_rates_table and isinstance(getattr(rates_table, "gemini_alias_keys", None), (set, frozenset))
        else frozenset()
    )
    raw_bare_entries = (
        rates_table.catalog_bare_entries
        if is_rates_table and isinstance(getattr(rates_table, "catalog_bare_entries", None), Mapping)
        else {}
    )

    cleaned: Dict[str, List[Optional[Decimal]]] = {}
    for model_key, raw_rates in rates_table.items():
        if not isinstance(model_key, str) or not isinstance(raw_rates, (list, tuple)):
            continue
        if len(raw_rates) != len(PART_NAMES):
            continue
        sanitized = [_sanitize_mix_rate_slot(slot) for slot in raw_rates]
        # Mirror outcomes._parse_catalog_rates: never retain all-None catalog
        # entries that would shadow step-4 family estimates or price 0-token rows.
        if (
            is_rates_table
            and model_key in raw_catalog_keys
            and model_key not in raw_override_keys
            and not any(slot is not None for slot in sanitized)
        ):
            continue
        cleaned[model_key] = sanitized

    if is_rates_table:
        cleaned_override_keys = frozenset(k for k in raw_override_keys if k in cleaned)
        cleaned_catalog_keys = frozenset(
            k for k in raw_catalog_keys if k in cleaned and k not in cleaned_override_keys
        )
        cleaned_gemini_alias_keys = frozenset(
            k for k in raw_gemini_alias_keys if k in cleaned_catalog_keys
        )
        valid_bare_keys = cleaned_catalog_keys | cleaned_override_keys
        cleaned_bare: Dict[str, Tuple[str, List[Optional[Decimal]], bool]] = {}
        for bare_key, entry in raw_bare_entries.items():
            if (
                not isinstance(bare_key, str)
                or not bare_key
                or "/" in bare_key
                or bare_key not in valid_bare_keys
                or not isinstance(entry, tuple)
                or len(entry) != 3
                or not isinstance(entry[0], str)
                or not isinstance(entry[1], (list, tuple))
                or len(entry[1]) != len(PART_NAMES)
            ):
                continue
            vendor = entry[0].strip().lower()
            if not vendor:
                continue
            bare_rates = [_sanitize_mix_rate_slot(slot) for slot in entry[1]]
            if not any(slot is not None for slot in bare_rates):
                continue
            cleaned_bare[bare_key] = (vendor, bare_rates, bool(entry[2]))
        return outcomes._RatesTable(
            cleaned,
            override_keys=cleaned_override_keys,
            catalog_keys=cleaned_catalog_keys,
            gemini_alias_keys=cleaned_gemini_alias_keys,
            catalog_bare_entries=cleaned_bare,
        )
    return cleaned


def _apportion_mix_bucket(total: int, weight_fracs: Sequence[Decimal]) -> List[int]:
    """Deterministically conserve integer bucket totals via largest remainder."""
    if total <= 0 or not weight_fracs:
        return [0] * len(weight_fracs)
    total_dec = Decimal(total)
    floors: List[int] = []
    remainders: List[Tuple[Decimal, int]] = []
    for idx, frac in enumerate(weight_fracs):
        exact = total_dec * frac
        floored = int(exact)
        floors.append(floored)
        remainders.append((exact - Decimal(floored), idx))
    leftover = total - sum(floors)
    if leftover > 0:
        remainders.sort(key=lambda item: (-item[0], item[1]))
        for _, idx in remainders[:leftover]:
            floors[idx] += 1
    return floors


def _empty_token_bucket() -> Dict[str, int]:
    return {
        "input": 0,
        "output": 0,
        "cache_read": 0,
        "cache_write": 0,
        "reasoning": 0,
        "total": 0,
    }


def simulate_model_mix(
    records: Sequence[Any],
    allocations: Union[Dict[str, Union[float, int, Decimal]], Sequence[Tuple[str, Union[float, int, Decimal]]]],
    *,
    rates_table: Optional[Dict[str, Any]] = None,
    demo: bool = False,
) -> Dict[str, Any]:
    """Simulate a weighted multi-model routing mix using exact ``Decimal`` math.

    Strictly read-only: never mutates ``records``, ``allocations``, or
    ``rates_table``. Follows honest ``billing v=1`` pricing so missing vendor
    rate slots for non-zero token buckets are never fabricated as ``$0``.
    """
    from . import outcomes, pricing_catalog, pricing_overrides, readers

    if records is None or isinstance(records, (str, bytes, bytearray)):
        raise ValueError("invalid records: expected sequence of record dicts")
    try:
        record_iter = iter(records)
    except TypeError as exc:
        raise ValueError("invalid records: expected iterable of record dicts") from exc

    parsed_allocs = _parse_mix_allocations(allocations)
    try:
        total_weight = sum((w for _, w in parsed_allocs), Decimal(0))
    except InvalidOperation as exc:
        raise ValueError("invalid allocations: weight sum overflow") from exc
    if not total_weight.is_finite() or total_weight <= 0:
        raise ValueError("invalid allocations: weight sum must be finite and > 0")

    normalized: List[Tuple[str, Decimal, Decimal]] = []
    for model_name, weight_dec in parsed_allocs:
        try:
            frac = weight_dec / total_weight
            pct = weight_dec * _HUNDRED / total_weight
        except InvalidOperation as exc:
            raise ValueError(f"invalid weight normalization for {model_name!r}") from exc
        if not frac.is_finite() or not pct.is_finite():
            raise ValueError(f"invalid weight normalization for {model_name!r}")
        normalized.append((model_name, frac, pct))
    normalized.sort(key=lambda item: (-item[2], item[0]))

    use_injected = rates_table is not None
    if use_injected:
        active_rates = _sanitize_injected_rates_table(rates_table)
        builtin_rates: Dict[str, List[Optional[Decimal]]] = {}
        builtin_entries: Dict[str, Dict[str, Any]] = {}
        catalog: Optional[Dict[str, Any]] = None
        override_rates: Optional[Dict[str, List[Optional[Decimal]]]] = None
    elif demo:
        builtin_rates = outcomes._builtin_reference_rates()
        active_rates = builtin_rates
        builtin_entries = pricing_catalog.builtin_reference_entries()
        catalog = None
        override_rates = {}
    else:
        active_rates = outcomes._reference_rates()
        builtin_rates = outcomes._builtin_reference_rates()
        builtin_entries = pricing_catalog.builtin_reference_entries()
        catalog = pricing_catalog.load_catalog()
        override_rates = pricing_overrides.to_decimal_rates()

    parts_acc = [0, 0, 0, 0, 0]
    total_records = 0
    actual_cost_dec = Decimal(0)
    actual_priced_records = 0
    actual_unpriced_records = 0

    for record in record_iter:
        if not isinstance(record, dict):
            continue
        total_records += 1

        b_parts, uncertain = readers.billing_view(record)
        if not uncertain and all(_is_safe_mix_token_int(p) for p in b_parts):
            replay_parts = list(b_parts)
        else:
            replay_parts = [
                _safe_mix_token_int(record.get("input")),
                _safe_mix_token_int(record.get("output")),
                _safe_mix_token_int(record.get("cache_read")),
                _safe_mix_token_int(record.get("cache_write")),
                _safe_mix_token_int(_reasoning_tokens(record)),
            ]
        for idx in range(len(PART_NAMES)):
            parts_acc[idx] += replay_parts[idx]

        priced_parts, resolved_rates = outcomes._model_rates(record, active_rates)
        if (
            priced_parts is not None
            and resolved_rates is not None
            and all(_is_safe_mix_token_int(p) for p in priced_parts)
        ):
            rec_cost = sum(
                (Decimal(part) * rate for part, rate in zip(priced_parts, resolved_rates)
                 if rate is not None and part),
                Decimal(0),
            ) / _MILLION
            if rec_cost.is_finite():
                actual_cost_dec += rec_cost
                actual_priced_records += 1
            else:
                actual_unpriced_records += 1
        else:
            actual_unpriced_records += 1

    total_tokens_sum = sum(parts_acc)
    total_tokens = {
        "input": parts_acc[0],
        "output": parts_acc[1],
        "cache_read": parts_acc[2],
        "cache_write": parts_acc[3],
        "reasoning": parts_acc[4],
        "total": total_tokens_sum,
    }

    if total_records == 0:
        alloc_out = [
            {
                "model": model_name,
                "weight_pct": _safe_round_decimal(pct, 4),
                "allocated_tokens": _empty_token_bucket(),
                "cost_usd": None,
                "effective_usd_per_1m": None,
                "priced": False,
            }
            for model_name, _frac, pct in normalized
        ]
        return {
            "schema": MODEL_MIX_SCHEMA,
            "status": "no_data",
            "total_records": 0,
            "total_tokens": total_tokens,
            "actual_cost_usd": None,
            "actual_complete": False,
            "actual_priced_records": 0,
            "actual_unpriced_records": 0,
            "mix_cost_usd": None,
            "mix_complete": False,
            "savings_usd": None,
            "savings_pct": None,
            "allocations": alloc_out,
        }

    actual_complete = actual_unpriced_records == 0
    if actual_priced_records > 0:
        actual_cost_usd = _safe_round_decimal(actual_cost_dec, 6)
    elif actual_complete:
        actual_cost_usd = 0.0
    else:
        actual_cost_usd = None

    weight_fracs = [frac for _, frac, _ in normalized]
    apportioned = [_apportion_mix_bucket(parts_acc[idx], weight_fracs) for idx in range(len(PART_NAMES))]

    mix_cost_dec = Decimal(0)
    mix_complete = True
    alloc_out = []

    for row_idx, (model_name, frac, pct) in enumerate(normalized):
        alloc_bucket = {
            "input": apportioned[0][row_idx],
            "output": apportioned[1][row_idx],
            "cache_read": apportioned[2][row_idx],
            "cache_write": apportioned[3][row_idx],
            "reasoning": apportioned[4][row_idx],
        }
        alloc_bucket["total"] = sum(alloc_bucket.values())

        if use_injected:
            target_rec: Dict[str, Any] = {"model": model_name}
            if outcomes._GEMINI_ALIAS_MODEL_RE.match(model_name):
                target_rec["source"] = "gemini"
            rates: Optional[List[Optional[Decimal]]] = outcomes._record_rates(
                target_rec, active_rates,
            )
        else:
            rates, _rate_source, _vendor = _resolve_model_rates(
                model_name, active_rates, builtin_rates, builtin_entries, catalog,
                overrides=override_rates,
            )

        if rates is None or len(rates) != len(PART_NAMES) or _has_missing_rate_for_parts(parts_acc, rates):
            priced = False
            cost_usd = None
            eff_usd = None
            mix_complete = False
        else:
            cost_dec = Decimal(0)
            for part_tokens, rate in zip(parts_acc, rates):
                if part_tokens > 0 and rate is not None:
                    cost_dec += Decimal(part_tokens) * frac * rate / _MILLION
            if not cost_dec.is_finite():
                priced = False
                cost_usd = None
                eff_usd = None
                mix_complete = False
            else:
                priced = True
                mix_cost_dec += cost_dec
                cost_usd = _safe_round_decimal(cost_dec, 6)
                total_alloc_dec = Decimal(total_tokens_sum) * frac
                if total_alloc_dec > 0:
                    eff_usd = _safe_round_decimal(cost_dec * _MILLION / total_alloc_dec, 6)
                else:
                    eff_usd = None

        alloc_out.append({
            "model": model_name,
            "weight_pct": _safe_round_decimal(pct, 4),
            "allocated_tokens": alloc_bucket,
            "cost_usd": cost_usd,
            "effective_usd_per_1m": eff_usd,
            "priced": priced,
        })

    if mix_complete and mix_cost_dec.is_finite():
        mix_cost_usd = _safe_round_decimal(mix_cost_dec, 6)
    else:
        mix_cost_usd = None
        if not mix_cost_dec.is_finite():
            mix_complete = False

    savings_usd: Optional[float] = None
    savings_pct: Optional[float] = None
    if (
        actual_complete
        and mix_complete
        and actual_cost_dec.is_finite()
        and mix_cost_dec.is_finite()
        and actual_cost_usd is not None
        and mix_cost_usd is not None
    ):
        diff_dec = actual_cost_dec - mix_cost_dec
        savings_usd = _safe_round_decimal(diff_dec, 6)
        if actual_cost_dec > 0:
            savings_pct = _safe_round_decimal(diff_dec / actual_cost_dec * _HUNDRED, 2)

    return {
        "schema": MODEL_MIX_SCHEMA,
        "status": "ok",
        "total_records": total_records,
        "total_tokens": total_tokens,
        "actual_cost_usd": actual_cost_usd,
        "actual_complete": actual_complete,
        "actual_priced_records": actual_priced_records,
        "actual_unpriced_records": actual_unpriced_records,
        "mix_cost_usd": mix_cost_usd,
        "mix_complete": mix_complete,
        "savings_usd": savings_usd,
        "savings_pct": savings_pct,
        "allocations": alloc_out,
    }


def _strip_mix_ansi_and_ctrl(text: str) -> str:
    """Single-pass O(N) stripper for 7/8-bit ANSI (incl. EOF-truncated) and controls."""
    n = len(text)
    out: List[str] = []
    i = 0
    while i < n:
        ch = text[i]
        code = ord(ch)
        if ch == "\x1b":
            if i + 1 >= n:
                break
            nxt = text[i + 1]
            if nxt == "[":
                i += 2
                while i < n and 0x30 <= ord(text[i]) <= 0x3F:
                    i += 1
                while i < n and 0x20 <= ord(text[i]) <= 0x2F:
                    i += 1
                if i < n and 0x40 <= ord(text[i]) <= 0x7E:
                    i += 1
                continue
            if nxt == "]":
                i += 2
                while i < n:
                    c = text[i]
                    if c == "\x07":
                        i += 1
                        break
                    if c == "\x1b":
                        if i + 1 < n and text[i + 1] == "\\":
                            i += 2
                        break
                    i += 1
                continue
            if nxt in ("P", "X", "^", "_"):
                i += 2
                while i < n:
                    if text[i] == "\x1b":
                        if i + 1 < n and text[i + 1] == "\\":
                            i += 2
                        break
                    i += 1
                continue
            if nxt in ("(", ")", "*", "+"):
                i += 2
                if i < n and 0x20 <= ord(text[i]) <= 0x7E:
                    i += 1
                continue
            if 0x40 <= ord(nxt) <= 0x5F or nxt in ("\\", "-", "_"):
                i += 2
                continue
            i += 1
            continue
        if code == 0x9B:
            i += 1
            while i < n and 0x30 <= ord(text[i]) <= 0x3F:
                i += 1
            while i < n and 0x20 <= ord(text[i]) <= 0x2F:
                i += 1
            if i < n and 0x40 <= ord(text[i]) <= 0x7E:
                i += 1
            continue
        if code == 0x9D:
            i += 1
            while i < n:
                c = text[i]
                if c == "\x07" or ord(c) == 0x9C:
                    i += 1
                    break
                if c == "\x1b":
                    if i + 1 < n and text[i + 1] == "\\":
                        i += 2
                    break
                i += 1
            continue
        if code in (0x90, 0x98, 0x9E, 0x9F):
            i += 1
            while i < n:
                c = text[i]
                if ord(c) == 0x9C:
                    i += 1
                    break
                if c == "\x1b":
                    if i + 1 < n and text[i + 1] == "\\":
                        i += 2
                    break
                i += 1
            continue
        if ch == "\r":
            if i + 1 < n and text[i + 1] == "\n":
                i += 2
            else:
                i += 1
            out.append(" ")
            continue
        if ch in ("\n", "\t", "\x85", "\u2028", "\u2029"):
            out.append(" ")
            i += 1
            continue
        if unicodedata.category(ch) in ("Cc", "Cf", "Zl", "Zp"):
            i += 1
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _is_mix_non_path_slash_tok(tok: str) -> bool:
    if _MIX_DATE_SLASH_RE.match(tok):
        return True
    low = tok.lower()
    if low == "and/or":
        return True
    if "\\" not in tok and tok.count("/") == 1:
        left, _, right = tok.partition("/")
        if left and right and left.lower() in _MIX_KNOWN_MODEL_PREFIXES:
            return True
    return False


def _peek_mix_path_continuation(text: str, start: int, max_words: int = 6) -> bool:
    """Bounded O(1) lookahead to allow connectors inside multi-word filenames."""
    n = len(text)
    idx = start
    for _ in range(max_words):
        ws_start = idx
        while idx < n and text[idx].isspace():
            idx += 1
        if idx == ws_start or idx >= n:
            return False
        if text[idx] in _MIX_PATH_STOP_CHARS or text[idx] == ")":
            return False
        tok_start = idx
        while idx < n and not text[idx].isspace() and text[idx] not in _MIX_PATH_STOP_CHARS and text[idx] != ")":
            idx += 1
        tok = text[tok_start:idx]
        if not tok:
            return False
        if _MIX_PATH_PREFIX_STOP.match(tok) or _is_mix_non_path_slash_tok(tok):
            return False
        if tok.lower() in _MIX_PATH_STRONG_CONNECTORS:
            return False
        if "/" in tok or "\\" in tok:
            return True
        if _MIX_PATH_EXT_RE.search(tok):
            return True
        if tok.endswith("."):
            return False
    return False


def _consume_mix_path_tail(text: str, start: int, initial_paren_depth: int = 0) -> int:
    """Consume space-separated multi-word path segments in O(N) time."""
    n = len(text)
    best_end = start
    idx = start
    plain_run = 0
    paren_depth = max(0, initial_paren_depth)
    prev_tok = text[:start].rsplit(None, 1)[-1] if start > 0 else ""

    if paren_depth > 0 and idx < n and text[idx] == ")":
        tok_start = idx
        while idx < n and not text[idx].isspace() and text[idx] not in _MIX_PATH_STOP_CHARS:
            ch = text[idx]
            if ch == "(":
                paren_depth += 1
            elif ch == ")":
                if paren_depth > 0:
                    paren_depth -= 1
                else:
                    break
            idx += 1
        if idx > tok_start:
            best_end = idx
            prev_tok = text[tok_start:idx]

    while idx < n:
        ws_start = idx
        while idx < n and text[idx].isspace():
            idx += 1
        if idx == ws_start or idx >= n:
            break
        if text[idx] in _MIX_PATH_STOP_CHARS:
            break
        if text[idx] == ")" and paren_depth == 0:
            break
        tok_start = idx
        while idx < n and not text[idx].isspace() and text[idx] not in _MIX_PATH_STOP_CHARS:
            ch = text[idx]
            if ch == "(":
                paren_depth += 1
            elif ch == ")":
                if paren_depth > 0:
                    paren_depth -= 1
                else:
                    break
            idx += 1
        tok = text[tok_start:idx]
        if not tok:
            break
        if _MIX_PATH_PREFIX_STOP.match(tok) or _is_mix_non_path_slash_tok(tok):
            break
        tok_low = tok.lower()
        if tok_low in _MIX_PATH_STRONG_CONNECTORS:
            break
        if tok_low in _MIX_PATH_WEAK_CONNECTORS:
            if _MIX_FILE_EXT_RE.search(prev_tok):
                break
            if not _peek_mix_path_continuation(text, idx):
                break
            plain_run += 1
            if plain_run > 6:
                break
            prev_tok = tok
            continue
        if "/" in tok or "\\" in tok:
            best_end = idx
            plain_run = 0
            prev_tok = tok
            continue
        if _MIX_PATH_EXT_RE.search(tok):
            best_end = idx
            plain_run = 0
            prev_tok = tok
            continue
        if _MIX_ARCH_TAG_RE.match(tok):
            best_end = idx
            plain_run = 0
            prev_tok = tok
            continue
        if (
            _MIX_VERSION_TAG_RE.match(tok)
            and _MIX_PATH_EXT_RE.search(prev_tok)
            and not _MIX_FILE_EXT_RE.search(prev_tok)
        ):
            best_end = idx
            plain_run = 0
            prev_tok = tok
            continue
        prev_leaf = prev_tok.rsplit("\\", 1)[-1].rsplit("/", 1)[-1].rstrip(".,:").lower()
        if (
            prev_leaf.endswith((".js", ".ts"))
            and tok.isalpha()
            and len(tok) >= 2
            and tok_low not in _MIX_PATH_STRONG_CONNECTORS
            and tok_low not in _MIX_PATH_WEAK_CONNECTORS
        ):
            best_end = idx
            plain_run = 0
            prev_tok = tok
            continue
        if tok.endswith("."):
            break
        plain_run += 1
        if plain_run > 6:
            break
        prev_tok = tok
    return best_end


def _redact_mix_local_paths(text: str) -> str:
    """Redact local filesystem paths in strictly linear time while keeping URLs and model IDs."""
    if not text:
        return ""
    out: List[str] = []
    cursor = 0
    n = len(text)
    while cursor < n:
        match = _MIX_PATH_START_RE.search(text, cursor)
        if match is None:
            out.append(text[cursor:])
            break
        group = match.lastgroup
        start = match.start()
        end = match.end()
        if group == "url":
            out.append(text[cursor:end])
            cursor = end
            continue
        if group == "posixroot":
            left = start
            while left > cursor and text[left - 1] in _MIX_LEFT_PREFIX_CHARS:
                left -= 1
            start = left
        head_seg = text[start:end]
        init_depth = max(0, head_seg.count("(") - head_seg.count(")"))
        end = _consume_mix_path_tail(text, end, initial_paren_depth=init_depth)
        out.append(text[cursor:start])
        out.append("[redacted]")
        cursor = end
    return "".join(out)


def _sanitize_mix_md_cell(value: Any, *, lang: str) -> str:
    if value is None:
        return ""
    text = _strip_mix_ansi_and_ctrl(str(value))
    text = _redact_mix_local_paths(text)
    text = text.replace("\\", "\\\\").replace("|", "\\|").replace("`", "\\`")
    if lang == "en":
        text = text.replace("\u2013", "-").replace("\u2014", "-").replace("\u2192", "->")
        text = text.encode("ascii", "replace").decode("ascii")
    return text.strip()


def _safe_mix_float(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        num = float(value)
    except (ValueError, TypeError, OverflowError, InvalidOperation):
        return None
    if not math.isfinite(num):
        return None
    return 0.0 if num == 0.0 else num


def _safe_mix_int(value: Any) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        if value < 0:
            return None
        try:
            if not math.isfinite(float(value)):
                return None
        except OverflowError:
            return None
        return value
    return None


def _fmt_mix_usd(value: Any, na_text: str) -> str:
    num = _safe_mix_float(value)
    if num is None:
        return na_text
    disp = round(num, 2)
    if disp == 0.0:
        disp = 0.0
    if disp < 0:
        return f"-${abs(disp):,.2f}"
    return f"${disp:,.2f}"


def _fmt_mix_unit_usd(value: Any, na_text: str) -> str:
    num = _safe_mix_float(value)
    if num is None:
        return na_text
    if 0.0 < abs(num) < 0.01:
        disp = round(num, 4)
        if disp == 0.0:
            disp = 0.0
        return f"-${abs(disp):,.4f}" if disp < 0 else f"${disp:,.4f}"
    disp = round(num, 2)
    if disp == 0.0:
        disp = 0.0
    return f"-${abs(disp):,.2f}" if disp < 0 else f"${disp:,.2f}"


def _fmt_mix_pct(value: Any, na_text: str) -> str:
    num = _safe_mix_float(value)
    if num is None:
        return na_text
    disp = round(num, 1)
    if disp == 0.0:
        disp = 0.0
    return f"{disp:.1f}%"


def _fmt_mix_weight(value: Any, na_text: str) -> str:
    num = _safe_mix_float(value)
    if num is None:
        return na_text
    one_dp = f"{num:.1f}"
    if float(one_dp) == num:
        return f"{one_dp}%"
    trimmed = f"{num:.4f}".rstrip("0").rstrip(".")
    if trimmed == "-0":
        trimmed = "0"
    return f"{trimmed}%"


def _extract_mix_total_tokens(value: Any) -> Optional[int]:
    if isinstance(value, dict):
        return _safe_mix_int(value.get("total"))
    return _safe_mix_int(value)


def render_model_mix_markdown(report: Any, *, lang: str = "en") -> str:
    """Render a compact bilingual GitHub Markdown card for ``simulate_model_mix``."""
    lang_key = "zh" if isinstance(lang, str) and lang.strip().lower().startswith("zh") else "en"
    na = "\u2014" if lang_key == "zh" else "-"
    title = "### \u591a\u6a21\u578b\u6df7\u5408\u6a21\u62df" if lang_key == "zh" else "### Model mix simulation"

    if not isinstance(report, dict) or report.get("status") == "no_data":
        empty_msg = (
            "\u6682\u65e0\u53ef\u7528\u4e8e\u6a21\u62df\u7684\u7528\u91cf\u8bb0\u5f55\u3002"
            if lang_key == "zh"
            else "No usage records found to simulate."
        )
        return f"{title}\n\n{empty_msg}"

    raw_allocs = report.get("allocations")
    valid_rows: List[Dict[str, Any]] = []
    if isinstance(raw_allocs, (list, tuple)):
        for row in raw_allocs:
            if isinstance(row, dict):
                valid_rows.append(row)

    total_records = _safe_mix_int(report.get("total_records"))
    if (total_records is None or total_records == 0) and not valid_rows:
        empty_msg = (
            "\u6682\u65e0\u53ef\u7528\u4e8e\u6a21\u62df\u7684\u7528\u91cf\u8bb0\u5f55\u3002"
            if lang_key == "zh"
            else "No usage records found to simulate."
        )
        return f"{title}\n\n{empty_msg}"

    total_tok = _extract_mix_total_tokens(report.get("total_tokens"))
    rec_s = f"{total_records:,}" if total_records is not None else na
    tok_s = f"{total_tok:,}" if total_tok is not None else na
    actual_complete = report.get("actual_complete") is True
    mix_complete = report.get("mix_complete") is True
    unpriced_recs = _safe_mix_int(report.get("actual_unpriced_records"))

    actual_s = _fmt_mix_usd(report.get("actual_cost_usd"), na)
    if actual_s != na and not actual_complete:
        actual_s += " (\u4e0d\u5b8c\u6574)" if lang_key == "zh" else " (incomplete)"
    mix_s = _fmt_mix_usd(report.get("mix_cost_usd"), na)
    savings_s = _fmt_mix_usd(report.get("savings_usd"), na)
    pct_s = _fmt_mix_pct(report.get("savings_pct"), na)
    if savings_s != na and pct_s != na:
        savings_disp = f"{savings_s} ({pct_s})"
    else:
        savings_disp = savings_s

    if lang_key == "zh":
        summary = (
            f"\u6c47\u603b\uff1a{rec_s} \u6761\u8bb0\u5f55 | {tok_s} tokens"
            f" | \u5b9e\u9645\u53c2\u8003\uff1a{actual_s}"
            f" | \u6df7\u5408\u6a21\u62df\uff1a{mix_s}"
            f" | \u9884\u8ba1\u8282\u7701\uff1a{savings_disp}"
        )
    else:
        summary = (
            f"Summary: {rec_s} records | {tok_s} tokens"
            f" | Actual ref: {actual_s}"
            f" | Mix sim: {mix_s}"
            f" | Savings: {savings_disp}"
        )

    lines = [title, "", summary]

    if not actual_complete or not mix_complete:
        notes: List[str] = []
        if not actual_complete:
            if unpriced_recs is not None and unpriced_recs > 0:
                notes.append(
                    f"\u5b9e\u9645\u8bb0\u5f55\u4e2d\u6709 {unpriced_recs:,} \u6761\u672a\u5b9a\u4ef7"
                    if lang_key == "zh"
                    else f"{unpriced_recs:,} unpriced actual record(s)"
                )
            else:
                notes.append(
                    "\u5b9e\u9645\u8bb0\u5f55\u5b9a\u4ef7\u4e0d\u5b8c\u6574"
                    if lang_key == "zh"
                    else "actual pricing incomplete"
                )
        if not mix_complete:
            notes.append(
                "\u90e8\u5206\u76ee\u6807\u6a21\u578b\u7f3a\u5931\u53c2\u8003\u8d39\u7387"
                if lang_key == "zh"
                else "missing target model rate(s)"
            )
        if lang_key == "zh":
            notes_s = "\uff1b".join(notes)
            lines.append(
                f"\u63d0\u793a\uff1a\u5b9a\u4ef7\u4e0d\u5b8c\u6574\uff08{notes_s}\uff1b\u7f3a\u5931\u8d39\u7387\u4e0d\u4f1a\u88ab\u89c6\u4e3a $0\uff09\u3002"
            )
        else:
            lines.append(
                f"Note: Incomplete pricing ({'; '.join(notes)}; missing rates are never treated as $0)."
            )

    if valid_rows:
        lines.append("")
        if lang_key == "zh":
            lines.append("| \u6a21\u578b | \u6743\u91cd | Tokens | \u9884\u4f30\u82b1\u8d39 | \u5747\u4ef7 $/1M | \u5b9a\u4ef7 |")
        else:
            lines.append("| Model | Weight | Tokens | Est. cost | Eff. $/1M | Priced |")
        lines.append("| --- | ---: | ---: | ---: | ---: | :---: |")

        for row in valid_rows:
            raw_model = row.get("model")
            model_s = _sanitize_mix_md_cell(raw_model, lang=lang_key) or na
            weight_s = _fmt_mix_weight(row.get("weight_pct"), na)
            alloc_tok = _extract_mix_total_tokens(row.get("allocated_tokens"))
            alloc_tok_s = f"{alloc_tok:,}" if alloc_tok is not None else na
            priced = row.get("priced") is True
            cost_s = _fmt_mix_usd(row.get("cost_usd"), na) if priced else na
            eff_s = _fmt_mix_unit_usd(row.get("effective_usd_per_1m"), na) if priced else na
            if lang_key == "zh":
                priced_s = "\u5df2\u5b9a\u4ef7" if priced else "\u672a\u5b9a\u4ef7"
            else:
                priced_s = "yes" if priced else "no"
            lines.append(
                f"| {model_s} | {weight_s} | {alloc_tok_s} | {cost_s} | {eff_s} | {priced_s} |"
            )

    return "\n".join(lines)


def _sanitize_mix_plain_text(value: Any, *, lang: str) -> str:
    if value is None:
        return ""
    text = _strip_mix_ansi_and_ctrl(str(value))
    text = _redact_mix_local_paths(text)
    if lang == "en":
        text = text.replace("\u2013", "-").replace("\u2014", "-").replace("\u2192", "->")
        text = text.encode("ascii", "replace").decode("ascii")
    return text.strip()


def format_model_mix_terminal(report: Any, *, lang: str = "en") -> str:
    """Render a compact bilingual plain-terminal summary/table for ``simulate_model_mix``."""
    lang_key = "zh" if isinstance(lang, str) and lang.strip().lower().startswith("zh") else "en"
    na = "\u2014" if lang_key == "zh" else "-"
    title = "\u591a\u6a21\u578b\u6df7\u5408\u6a21\u62df" if lang_key == "zh" else "Model mix simulation"

    if not isinstance(report, dict) or report.get("status") == "no_data":
        empty_msg = (
            "\u6682\u65e0\u53ef\u7528\u4e8e\u6a21\u62df\u7684\u7528\u91cf\u8bb0\u5f55\u3002"
            if lang_key == "zh"
            else "No usage records found to simulate."
        )
        return f"{title}\n\n{empty_msg}"

    raw_allocs = report.get("allocations")
    valid_rows: List[Dict[str, Any]] = []
    if isinstance(raw_allocs, (list, tuple)):
        for row in raw_allocs:
            if isinstance(row, dict):
                valid_rows.append(row)

    total_records = _safe_mix_int(report.get("total_records"))
    if (total_records is None or total_records == 0) and not valid_rows:
        empty_msg = (
            "\u6682\u65e0\u53ef\u7528\u4e8e\u6a21\u62df\u7684\u7528\u91cf\u8bb0\u5f55\u3002"
            if lang_key == "zh"
            else "No usage records found to simulate."
        )
        return f"{title}\n\n{empty_msg}"

    total_tok = _extract_mix_total_tokens(report.get("total_tokens"))
    rec_s = f"{total_records:,}" if total_records is not None else na
    tok_s = f"{total_tok:,}" if total_tok is not None else na
    actual_complete = report.get("actual_complete") is True
    mix_complete = report.get("mix_complete") is True
    unpriced_recs = _safe_mix_int(report.get("actual_unpriced_records"))

    actual_s = _fmt_mix_usd(report.get("actual_cost_usd"), na)
    if actual_s != na and not actual_complete:
        actual_s += " (\u4e0d\u5b8c\u6574)" if lang_key == "zh" else " (incomplete)"
    mix_s = _fmt_mix_usd(report.get("mix_cost_usd"), na)
    savings_s = _fmt_mix_usd(report.get("savings_usd"), na)
    pct_s = _fmt_mix_pct(report.get("savings_pct"), na)
    savings_disp = f"{savings_s} ({pct_s})" if savings_s != na and pct_s != na else savings_s

    lines: List[str] = [title]
    if lang_key == "zh":
        lines.append(f"\u6c47\u603b\uff1a    {rec_s} \u6761\u8bb0\u5f55 | {tok_s} tokens")
        lines.append(f"\u5b9e\u9645\u53c2\u8003\uff1a{actual_s} | \u6df7\u5408\u6a21\u62df\uff1a{mix_s} | \u9884\u8ba1\u8282\u7701\uff1a{savings_disp}")
    else:
        lines.append(f"Workload: {rec_s} records | {tok_s} tokens")
        lines.append(f"Actual:   {actual_s} | Mix sim: {mix_s} | Savings: {savings_disp}")

    if not actual_complete or not mix_complete:
        notes: List[str] = []
        if not actual_complete:
            if unpriced_recs is not None and unpriced_recs > 0:
                notes.append(
                    f"\u5b9e\u9645\u8bb0\u5f55\u4e2d\u6709 {unpriced_recs:,} \u6761\u672a\u5b9a\u4ef7"
                    if lang_key == "zh"
                    else f"{unpriced_recs:,} unpriced actual record(s)"
                )
            else:
                notes.append(
                    "\u5b9e\u9645\u8bb0\u5f55\u5b9a\u4ef7\u4e0d\u5b8c\u6574"
                    if lang_key == "zh"
                    else "actual pricing incomplete"
                )
        if not mix_complete:
            notes.append(
                "\u90e8\u5206\u76ee\u6807\u6a21\u578b\u7f3a\u5931\u53c2\u8003\u8d39\u7387"
                if lang_key == "zh"
                else "missing target model rate(s)"
            )
        if lang_key == "zh":
            notes_s = "\uff1b".join(notes)
            lines.append(
                f"\u63d0\u793a\uff1a\u5b9a\u4ef7\u4e0d\u5b8c\u6574\uff08{notes_s}\uff1b\u7f3a\u5931\u8d39\u7387\u4e0d\u4f1a\u88ab\u89c6\u4e3a $0\uff09\u3002"
            )
        else:
            lines.append(
                f"Note: Incomplete pricing ({'; '.join(notes)}; missing rates are never treated as $0)."
            )

    if valid_rows:
        if lang_key == "zh":
            headers = ("\u6a21\u578b", "\u6743\u91cd", "Tokens", "\u9884\u4f30\u82b1\u8d39", "\u5747\u4ef7 $/1M", "\u5b9a\u4ef7")
        else:
            headers = ("Model", "Weight", "Tokens", "Est. cost", "Eff. $/1M", "Priced")

        table_rows: List[Tuple[str, str, str, str, str, str]] = []
        for row in valid_rows:
            model_s = _sanitize_mix_plain_text(row.get("model"), lang=lang_key) or na
            weight_s = _fmt_mix_weight(row.get("weight_pct"), na)
            alloc_tok = _extract_mix_total_tokens(row.get("allocated_tokens"))
            alloc_tok_s = f"{alloc_tok:,}" if alloc_tok is not None else na
            priced = row.get("priced") is True
            cost_s = _fmt_mix_usd(row.get("cost_usd"), na) if priced else na
            eff_s = _fmt_mix_unit_usd(row.get("effective_usd_per_1m"), na) if priced else na
            if lang_key == "zh":
                priced_s = "\u5df2\u5b9a\u4ef7" if priced else "\u672a\u5b9a\u4ef7"
            else:
                priced_s = "yes" if priced else "no"
            table_rows.append((model_s, weight_s, alloc_tok_s, cost_s, eff_s, priced_s))

        widths = [
            max(_display_width(headers[col]), max(_display_width(r[col]) for r in table_rows))
            for col in range(len(headers))
        ]

        def _fmt_row(cells: Tuple[str, ...]) -> str:
            return "  ".join([
                _pad(cells[0], widths[0]),
                _rpad(cells[1], widths[1]),
                _rpad(cells[2], widths[2]),
                _rpad(cells[3], widths[3]),
                _rpad(cells[4], widths[4]),
                _pad(cells[5], widths[5]),
            ]).rstrip()

        lines.append("")
        lines.append(_fmt_row(headers))
        lines.append("  ".join("-" * w for w in widths))
        for r in table_rows:
            lines.append(_fmt_row(r))

    out = "\n".join(lines)
    if lang_key == "en":
        out = out.encode("ascii", "replace").decode("ascii")
    return out


def format_csv(report: Dict[str, Any]) -> str:
    """Render RFC 4180 CSV with formula-injection protection on text cells."""
    import csv
    buf = io.StringIO(newline="")
    writer = csv.writer(buf, lineterminator="\r\n")
    if report.get("mode") == "cache_sweep":
        pts = list(report.get("points_pct") or DEFAULT_CACHE_SWEEP_POINTS)
        csv_headers = [
            "model", "vendor", "known", "rate_source", "complete",
            "missing_parts", "unpriced_points", "cacheable_tokens",
            "actual_cache_hit_pct", "actual_cost_usd",
        ]
        csv_headers.extend(f"cost_{str(p).replace('.', '_')}pct_usd" for p in pts)
        csv_headers.extend(["max_savings_usd", "max_savings_pct"])
        writer.writerow(csv_headers)
        for row in report["models"]:
            csv_row = [
                _csv_text_cell(row["model"]),
                _csv_text_cell(row["vendor"]),
                _csv_num_cell(row["known"]),
                _csv_text_cell(row["rate_source"]),
                _csv_num_cell(row["complete"]),
                _csv_text_cell(";".join(row["missing_parts"])),
                _csv_text_cell(";".join(str(p) for p in row["unpriced_points"])),
                _csv_num_cell(row["cacheable_tokens"]),
                _csv_num_cell(row["actual_cache_hit_pct"]),
                _csv_num_cell(row["actual_cost_usd"]),
            ]
            for pt in row["points"]:
                csv_row.append(_csv_num_cell(pt["cost_usd"] if pt["complete"] else None))
            csv_row.extend([
                _csv_num_cell(row["max_savings_usd"]),
                _csv_num_cell(row["max_savings_pct"]),
            ])
            writer.writerow(csv_row)
    elif report.get("by") == "plan_roi":
        meta = report["plan_roi"]
        seats_val = int(report.get("seats", 1))
        is_team = seats_val > 1
        csv_headers = [
            "source", "source_label", "plan", "reference", "monthly_price_usd",
            "window_days", "calls", "priced_calls", "unpriced_calls",
            "priced_tokens", "unpriced_tokens", "api_spend_usd",
            "monthly_equiv_api_usd", "value_multiplier", "net_savings_usd",
            "verdict", "is_best_for_source",
        ]
        if is_team:
            csv_headers.extend([
                "seats", "team_monthly_api_usd", "team_plan_monthly_usd",
                "team_net_monthly_savings_usd", "team_annual_savings_usd",
            ])
        writer.writerow(csv_headers)
        for row in report["plans"]:
            src_label_out = row["source_label"] or "All tools"
            csv_row = [
                _csv_text_cell(row["source"]),
                _csv_text_cell(src_label_out),
                _csv_text_cell(row["name"]),
                _csv_num_cell(row["reference"]),
                _csv_num_cell(row["monthly_price_usd"]),
                _csv_num_cell(meta["window_days"]),
                _csv_num_cell(row["calls"]),
                _csv_num_cell(row["priced_calls"]),
                _csv_num_cell(row["unpriced_calls"]),
                _csv_num_cell(row["priced_tokens"]),
                _csv_num_cell(row["unpriced_tokens"]),
                _csv_num_cell(row["api_spend_usd"]),
                _csv_num_cell(row["monthly_equiv_api_usd"]),
                _csv_num_cell(row["value_multiplier"]),
                _csv_num_cell(row["net_savings_usd"]),
                _csv_text_cell(row["verdict"]),
                _csv_num_cell(row["is_best_for_source"]),
            ]
            if is_team:
                csv_row.extend([
                    _csv_num_cell(seats_val),
                    _csv_num_cell(row.get("team_monthly_api_usd")),
                    _csv_num_cell(row.get("team_plan_monthly_usd")),
                    _csv_num_cell(row.get("team_net_monthly_savings_usd")),
                    _csv_num_cell(row.get("team_annual_savings_usd")),
                ])
            writer.writerow(csv_row)
    elif report.get("by") == "optimize":
        opt = report["optimization"]
        writer.writerow([
            "rank", "model", "vendor", "rate_source", "ratio", "routed_calls",
            "kept_calls", "already_cheaper_or_same", "skipped_missing_rate_calls",
            "target_missing_parts", "baseline_cost_usd", "hybrid_cost_usd",
            "savings_usd", "savings_pct",
        ])
        for row in report["recommendations"]:
            writer.writerow([
                _csv_num_cell(row["rank"]),
                _csv_text_cell(row["model"]),
                _csv_text_cell(row["vendor"]),
                _csv_text_cell(row["rate_source"]),
                _csv_num_cell(opt["ratio"]),
                _csv_num_cell(row["routed_calls"]),
                _csv_num_cell(row["kept_calls"]),
                _csv_num_cell(row["already_cheaper_or_same"]),
                _csv_num_cell(row["skipped_missing_rate_calls"]),
                _csv_text_cell(";".join(row["target_missing_parts"])),
                _csv_num_cell(row["baseline_cost_usd"]),
                _csv_num_cell(row["hybrid_cost_usd"]),
                _csv_num_cell(row["savings_usd"]),
                _csv_num_cell(row["savings_pct"]),
            ])
    elif report.get("by") == "route":
        routing = report["routing"]
        writer.writerow([
            "model", "target_model", "ratio", "total_calls", "candidate_calls",
            "routed_calls", "kept_calls", "already_cheaper_or_same",
            "skipped_missing_rate_calls", "baseline_cost_usd", "hybrid_cost_usd",
            "savings_usd", "savings_pct",
        ])
        for row in report["models"]:
            writer.writerow([
                _csv_text_cell(row["model"]),
                _csv_text_cell(routing["target_model"]),
                _csv_num_cell(routing["ratio"]),
                _csv_num_cell(row["total_calls"]),
                _csv_num_cell(row["candidate_calls"]),
                _csv_num_cell(row["routed_calls"]),
                _csv_num_cell(row["kept_calls"]),
                _csv_num_cell(row["already_cheaper_or_same"]),
                _csv_num_cell(row["skipped_missing_rate_calls"]),
                _csv_num_cell(row["baseline_cost_usd"]),
                _csv_num_cell(row["hybrid_cost_usd"]),
                _csv_num_cell(row["savings_usd"]),
                _csv_num_cell(row["savings_pct"]),
            ])
    elif report.get("by") == "tool":
        writer.writerow([
            "source", "label", "calls", "priced_calls", "unpriced_calls",
            "input_tokens", "output_tokens", "cache_read_tokens",
            "cache_write_tokens", "reasoning_tokens", "total_tokens",
            "priced_tokens", "unpriced_tokens", "cache_hit_rate",
            "pricing_status", "cost_usd", "cost_per_1m_tokens",
            "cost_per_call", "tokens_per_call", "top_model", "best_value",
        ])
        best_src = report.get("best_value_tool")
        for row in report["tools"]:
            writer.writerow([
                _csv_text_cell(row["source"]),
                _csv_text_cell(row["label"]),
                _csv_num_cell(row["calls"]),
                _csv_num_cell(row["priced_calls"]),
                _csv_num_cell(row["unpriced_calls"]),
                _csv_num_cell(row["input_tokens"]),
                _csv_num_cell(row["output_tokens"]),
                _csv_num_cell(row["cache_read_tokens"]),
                _csv_num_cell(row["cache_write_tokens"]),
                _csv_num_cell(row["reasoning_tokens"]),
                _csv_num_cell(row["total_tokens"]),
                _csv_num_cell(row["priced_tokens"]),
                _csv_num_cell(row["unpriced_tokens"]),
                _csv_num_cell(row["cache_hit_rate"]),
                _csv_text_cell(row["pricing_status"]),
                _csv_num_cell(row["cost_usd"]),
                _csv_num_cell(row["cost_per_1m_tokens"]),
                _csv_num_cell(row["cost_per_call"]),
                _csv_num_cell(row["tokens_per_call"]),
                _csv_text_cell(row["top_model"]),
                _csv_num_cell(bool(best_src and row["source"] == best_src)),
            ])
    else:
        has_budget = isinstance(report.get("budget_filter"), dict)
        model_headers = [
            "model", "vendor", "known", "rate_source", "complete",
            "missing_parts", "simulated_cost_usd", "delta_usd",
            "delta_pct", "cheapest_complete",
        ]
        if has_budget:
            model_headers.extend(["budget_headroom_usd", "budget_utilization_pct"])
        writer.writerow(model_headers)
        cheapest = report.get("cheapest_complete")
        for row in report["models"]:
            model_cells = [
                _csv_text_cell(row["model"]),
                _csv_text_cell(row["vendor"]),
                _csv_num_cell(row["known"]),
                _csv_text_cell(row["rate_source"]),
                _csv_num_cell(row["complete"]),
                _csv_text_cell(";".join(row["missing_parts"])),
                _csv_num_cell(row["simulated_cost_usd"]),
                _csv_num_cell(row["delta_usd"]),
                _csv_num_cell(row["delta_pct"]),
                _csv_num_cell(bool(cheapest and row["model"] == cheapest and row["known"] and row["complete"])),
            ]
            if has_budget:
                model_cells.extend([
                    _csv_num_cell(row.get("budget_headroom_usd")),
                    _csv_num_cell(row.get("budget_utilization_pct")),
                ])
            writer.writerow(model_cells)
    return buf.getvalue()


def _build_help_parser(lang: str) -> argparse.ArgumentParser:
    import os

    def _terminal_width(default: int = 80) -> int:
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

    class _FastRawDescriptionHelpFormatter(argparse.RawDescriptionHelpFormatter):
        def __init__(self, prog: str, indent_increment: int = 2, max_help_position: int = 24, width: Optional[int] = None) -> None:
            if width is None:
                width = _terminal_width() - 2
            super().__init__(prog, indent_increment=indent_increment, max_help_position=max_help_position, width=width)

    parser = argparse.ArgumentParser(
        prog="tokens compare",
        description=_t(lang, "help_desc"),
        formatter_class=_FastRawDescriptionHelpFormatter,
        epilog=_t(lang, "help_examples"),
    )
    parser.add_argument("--by", choices=VALID_BYS, default="model", help=_t(lang, "help_by"))
    parser.add_argument("--period", choices=VALID_PERIODS, default="week", help=_t(lang, "help_period"))
    parser.add_argument("--since", metavar="DATE", help=_t(lang, "help_since"))
    parser.add_argument("--until", metavar="DATE", help=_t(lang, "help_until"))
    parser.add_argument("--models", metavar="M1,M2,...", action="append", help=_t(lang, "help_models"))
    parser.add_argument("--mix", metavar="MODEL=WEIGHT,...", action="append", help=_t(lang, "help_mix"))
    parser.add_argument("--source", action="append", help=_t(lang, "help_source"))
    parser.add_argument("--format", choices=VALID_FORMATS, default="table", help=_t(lang, "help_format"))
    parser.add_argument("--json", action="store_true", help=_t(lang, "help_json"))
    parser.add_argument("--sort", choices=VALID_SORTS, default="cost", help=_t(lang, "help_sort"))
    parser.add_argument("--top", metavar="N", help=_t(lang, "help_top"))
    parser.add_argument("--route", metavar="MODEL", help=_t(lang, "help_route"))
    parser.add_argument("--optimize", action="store_true", help=_t(lang, "help_optimize"))
    parser.add_argument("--same-vendor", action="store_true", help=_t(lang, "help_same_vendor"))
    parser.add_argument("--ratio", metavar="FLOAT", help=_t(lang, "help_ratio"))
    parser.add_argument("--plan-roi", action="store_true", help=_t(lang, "help_plan_roi"))
    parser.add_argument("--plan", metavar="SPEC", action="append", help=_t(lang, "help_plan"))
    parser.add_argument("--seats", metavar="N", help=_t(lang, "help_seats"))
    parser.add_argument("--under-usd", metavar="LIMIT", help=_t(lang, "help_under_usd"))
    parser.add_argument("--cache-hit", metavar="PCT", help=_t(lang, "help_cache_hit"))
    parser.add_argument("--cache-sweep", action="store_true", help=_t(lang, "help_cache_sweep"))
    parser.add_argument("--demo", action="store_true", help=_t(lang, "help_demo"))
    parser.add_argument("--lang", choices=lang_module.SUPPORTED, help=_t(lang, "help_lang"))
    parser.add_argument("--timezone", metavar="ZONE", help=_t(lang, "help_timezone"))
    parser.add_argument("--no-cache", action="store_true", help=_t(lang, "help_no_cache"))
    return parser


def _parse_argv(raw_argv: Sequence[str], valid_sources: Sequence[str]) -> Tuple[Optional[Dict[str, Any]], int]:
    lang = _error_lang(_lang_hint(raw_argv))
    args_list = list(raw_argv)
    tokens: List[str] = []
    removed_cmd = False
    i = 0
    while i < len(args_list):
        tok = args_list[i]
        if tok in ("-h", "--help"):
            _build_help_parser(lang).print_help()
            return None, 0
        if not removed_cmd and tok == "compare":
            removed_cmd = True
            i += 1
            continue
        tokens.append(tok)
        if tok in _VALUE_FLAGS and i + 1 < len(args_list):
            tokens.append(args_list[i + 1])
            i += 2
            continue
        i += 1

    opts: Dict[str, Any] = {
        "by": "model",
        "period": "week",
        "since": None,
        "until": None,
        "models": None,
        "mix": None,
        "sources": [],
        "format": "table",
        "sort": "cost",
        "top": None,
        "route": None,
        "optimize": False,
        "same_vendor": False,
        "ratio": None,
        "plan_roi": False,
        "plans": None,
        "seats": 1,
        "under_usd": None,
        "cache_hit": None,
        "cache_sweep": False,
        "demo": False,
        "lang": None,
        "timezone": None,
        "no_cache": False,
    }
    collected_models: List[str] = []
    collected_mix: List[Tuple[str, Decimal]] = []
    seen_mix_models: set = set()
    collected_plans: List[Dict[str, Any]] = []
    saw_models = False
    saw_mix = False
    saw_period = False
    saw_plans = False
    saw_seats = False
    saw_under = False
    saw_cache_hit = False
    saw_json = False
    saw_ratio = False
    format_raw: Optional[str] = None

    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok == "--demo":
            opts["demo"] = True
            i += 1
            continue
        if tok == "--no-cache":
            opts["no_cache"] = True
            i += 1
            continue
        if tok == "--json":
            saw_json = True
            i += 1
            continue
        if tok == "--optimize":
            opts["optimize"] = True
            i += 1
            continue
        if tok == "--same-vendor":
            opts["same_vendor"] = True
            i += 1
            continue
        if tok == "--plan-roi":
            opts["plan_roi"] = True
            i += 1
            continue
        if tok == "--cache-sweep":
            opts["cache_sweep"] = True
            i += 1
            continue
        if tok in _VALUE_FLAGS:
            if i + 1 >= len(tokens):
                return None, _fail(lang, "err_missing_value", flag=tok)
            flag, value = tok, tokens[i + 1]
            i += 2
        elif any(tok.startswith(f + "=") for f in _VALUE_FLAGS):
            flag, value = tok.split("=", 1)
            i += 1
        else:
            return None, _fail(lang, "err_unrecognized", args=tok)

        if flag == "--by":
            if value not in VALID_BYS:
                return None, _fail(lang, "err_invalid_by", value=repr(value))
            opts["by"] = value
        elif flag == "--period":
            if value not in VALID_PERIODS:
                return None, _fail(lang, "err_invalid_period", value=repr(value))
            saw_period = True
            opts["period"] = value
        elif flag == "--since":
            opts["since"] = value
        elif flag == "--until":
            opts["until"] = value
        elif flag == "--format":
            if value not in VALID_FORMATS:
                return None, _fail(lang, "err_invalid_format", value=repr(value))
            format_raw = value
        elif flag == "--sort":
            if value not in VALID_SORTS:
                return None, _fail(lang, "err_invalid_sort", value=repr(value))
            opts["sort"] = value
        elif flag == "--top":
            parsed_top = _parse_top_value(value)
            if parsed_top is None:
                return None, _fail(lang, "err_invalid_top", value=repr(value))
            opts["top"] = parsed_top
        elif flag == "--route":
            if not value or not value.strip():
                return None, _fail(lang, "err_invalid_route", value=repr(value))
            opts["route"] = value.strip()
        elif flag == "--ratio":
            saw_ratio = True
            parsed_ratio = _parse_ratio_value(value)
            if parsed_ratio is None:
                return None, _fail(lang, "err_invalid_ratio", value=repr(value))
            opts["ratio"] = parsed_ratio
        elif flag == "--plan":
            saw_plans = True
            parsed_plan = _parse_plan_spec(value, valid_sources=valid_sources)
            if parsed_plan is None:
                return None, _fail(lang, "err_invalid_plan", value=repr(value))
            collected_plans.append(parsed_plan)
        elif flag == "--seats":
            if saw_seats:
                return None, _fail(lang, "err_duplicate_seats")
            saw_seats = True
            parsed_seats = _parse_seats_value(value)
            if parsed_seats is None:
                return None, _fail(lang, "err_invalid_seats", value=repr(value))
            opts["seats"] = parsed_seats
        elif flag == "--under-usd":
            if saw_under:
                return None, _fail(lang, "err_duplicate_under_usd")
            saw_under = True
            parsed_under = _parse_under_usd_value(value)
            if parsed_under is None:
                return None, _fail(lang, "err_invalid_under_usd", value=repr(value))
            opts["under_usd"] = parsed_under
        elif flag == "--cache-hit":
            if saw_cache_hit:
                return None, _fail(lang, "err_duplicate_cache_hit")
            saw_cache_hit = True
            parsed_cache_hit = _parse_cache_hit_value(value)
            if parsed_cache_hit is None:
                return None, _fail(lang, "err_invalid_cache_hit", value=repr(value))
            opts["cache_hit"] = parsed_cache_hit
        elif flag == "--models":
            saw_models = True
            parsed = _parse_models_value(value)
            if not parsed:
                return None, _fail(lang, "err_invalid_models", value=repr(value))
            collected_models.extend(parsed)
        elif flag == "--mix":
            saw_mix = True
            parsed_mix, err_reason_key = _parse_mix_spec_value(
                value, seen_mix_models, len(collected_mix),
            )
            if parsed_mix is None:
                return None, _fail(
                    lang,
                    "err_invalid_mix",
                    value=_safe_mix_err_value(value),
                    reason=_t(lang, err_reason_key or "err_mix_reason_item"),
                )
            collected_mix.extend(parsed_mix)
        elif flag == "--source":
            if value != "auto" and value not in valid_sources:
                sep = "、" if lang == "zh" else ", "
                choices = sep.join(sorted(valid_sources) + ["auto"])
                return None, _fail(lang, "err_invalid_source", value=repr(value), choices=choices)
            opts["sources"].append(value)
        elif flag == "--lang":
            if value not in lang_module.SUPPORTED:
                return None, _fail(lang, "err_invalid_lang", value=repr(value))
            opts["lang"] = value
            lang = value
        elif flag == "--timezone":
            opts["timezone"] = value

    if saw_json:
        if format_raw is not None and _FORMAT_ALIASES[format_raw] != "json":
            return None, _fail(lang, "err_json_format_conflict", value=repr(format_raw))
        opts["format"] = "json"
    else:
        opts["format"] = _FORMAT_ALIASES[format_raw] if format_raw is not None else "table"

    if saw_mix:
        if opts["route"] is not None:
            return None, _fail(lang, "err_mix_route_conflict")
        if opts["optimize"]:
            return None, _fail(lang, "err_mix_optimize_conflict")
        if opts["plan_roi"]:
            return None, _fail(lang, "err_mix_plan_roi_conflict")
        if opts["cache_sweep"]:
            return None, _fail(lang, "err_mix_cache_sweep_conflict")
        if saw_under:
            return None, _fail(lang, "err_mix_under_usd_conflict")
        if opts["by"] == "tool":
            return None, _fail(lang, "err_mix_by_tool_conflict")
        if opts["same_vendor"]:
            return None, _fail(lang, "err_mix_same_vendor_conflict")
        if saw_ratio:
            return None, _fail(lang, "err_mix_ratio_conflict")
        if saw_plans:
            return None, _fail(lang, "err_mix_plan_conflict")
        if saw_seats:
            return None, _fail(lang, "err_mix_seats_conflict")
        if saw_cache_hit:
            return None, _fail(lang, "err_mix_cache_hit_conflict")
        if saw_models:
            return None, _fail(lang, "err_mix_models_conflict")
        if opts["format"] == "csv":
            return None, _fail(lang, "err_mix_format_csv_conflict")
        try:
            mix_sum = sum((w for _, w in collected_mix), Decimal(0))
        except InvalidOperation:
            return None, _fail(
                lang,
                "err_invalid_mix",
                value="...",
                reason=_t(lang, "err_mix_reason_overflow"),
            )
        if not mix_sum.is_finite() or mix_sum <= 0:
            return None, _fail(
                lang,
                "err_invalid_mix",
                value="...",
                reason=_t(lang, "err_mix_reason_overflow"),
            )
        opts["mix"] = collected_mix

    if opts["cache_sweep"]:
        if saw_cache_hit:
            return None, _fail(lang, "err_cache_sweep_cache_hit_conflict")
        if opts["route"] is not None:
            return None, _fail(lang, "err_cache_sweep_route_conflict")
        if opts["optimize"]:
            return None, _fail(lang, "err_cache_sweep_optimize_conflict")
        if opts["plan_roi"]:
            return None, _fail(lang, "err_cache_sweep_plan_roi_conflict")
        if opts["by"] == "tool":
            return None, _fail(lang, "err_cache_sweep_by_tool_conflict")
        if opts["same_vendor"]:
            return None, _fail(lang, "err_cache_sweep_same_vendor_conflict")
        if saw_ratio:
            return None, _fail(lang, "err_cache_sweep_ratio_conflict")
        if saw_plans:
            return None, _fail(lang, "err_cache_sweep_plan_conflict")
        if saw_seats:
            return None, _fail(lang, "err_cache_sweep_seats_conflict")
        if saw_under:
            return None, _fail(lang, "err_cache_sweep_under_usd_conflict")
    if saw_cache_hit and opts["by"] == "tool":
        return None, _fail(lang, "err_cache_hit_by_tool_conflict")
    if saw_under:
        if opts["plan_roi"]:
            return None, _fail(lang, "err_under_usd_plan_roi_conflict")
        if opts["by"] == "tool":
            return None, _fail(lang, "err_under_usd_by_tool_conflict")
        if opts["route"] is not None:
            return None, _fail(lang, "err_under_usd_route_conflict")
        if opts["optimize"]:
            return None, _fail(lang, "err_under_usd_optimize_conflict")
    if saw_plans and not opts["plan_roi"]:
        return None, _fail(lang, "err_plan_requires_plan_roi")
    if saw_seats and not opts["plan_roi"]:
        return None, _fail(lang, "err_seats_requires_plan_roi")
    if opts["plan_roi"]:
        if opts["route"] is not None:
            return None, _fail(lang, "err_plan_roi_route_conflict")
        if opts["optimize"]:
            return None, _fail(lang, "err_plan_roi_optimize_conflict")
        if opts["same_vendor"]:
            return None, _fail(lang, "err_plan_roi_same_vendor_conflict")
        if saw_ratio:
            return None, _fail(lang, "err_plan_roi_ratio_conflict")
        if opts["by"] == "tool":
            return None, _fail(lang, "err_plan_roi_by_tool_conflict")
        if saw_models:
            return None, _fail(lang, "err_plan_roi_models_conflict")
        if not saw_period:
            opts["period"] = "month"
        if saw_plans:
            opts["plans"] = _coerce_plan_specs(collected_plans, valid_sources=valid_sources)
    else:
        if opts["same_vendor"] and not opts["optimize"]:
            return None, _fail(lang, "err_same_vendor_requires_optimize")
        if opts["optimize"]:
            if opts["route"] is not None:
                return None, _fail(lang, "err_optimize_route_conflict")
            if opts["by"] == "tool":
                return None, _fail(lang, "err_optimize_by_tool_conflict")
            if saw_models:
                return None, _fail(lang, "err_optimize_models_conflict")
        if opts["route"] is not None and opts["by"] == "tool":
            return None, _fail(lang, "err_route_by_tool_conflict")
        if saw_ratio and opts["route"] is None and not opts["optimize"]:
            return None, _fail(lang, "err_ratio_requires_route")

    valid_sorts = VALID_MODEL_SORTS if opts["by"] == "model" else VALID_TOOL_SORTS
    if opts["sort"] not in valid_sorts:
        sep = "、" if lang == "zh" else ", "
        return None, _fail(
            lang,
            "err_sort_for_by",
            by=opts["by"],
            value=repr(opts["sort"]),
            choices=sep.join(valid_sorts),
        )

    if saw_models:
        opts["models"] = _dedupe_keep_order(collected_models)
    opts["lang"] = opts["lang"] or lang
    return opts, 0


def run_cli(
    raw_argv: Sequence[str],
    *,
    records_loader: Optional[Callable[..., List[Dict[str, Any]]]] = None,
    today: Optional[date] = None,
) -> int:
    """Entry point for ``tokens compare``."""
    from . import sources as source_registry

    valid_sources = sorted(source_registry.NAMES)
    opts, rc = _parse_argv(raw_argv, valid_sources)
    if opts is None:
        return rc

    if opts["timezone"]:
        try:
            config.set_timezone(opts["timezone"])
        except ValueError:
            return _fail(opts["lang"], "err_invalid_tz", value=repr(opts["timezone"]))

    tz_obj, _tz_label = _resolve_tz(opts["timezone"])
    anchor = today or datetime.now(tz_obj).date()

    since_bound: Optional[str] = None
    until_bound: Optional[str] = None
    if opts["since"] is not None:
        since_bound = _parse_date_bound(opts["since"], anchor, bound="since")
        if since_bound is None:
            return _fail(opts["lang"], "err_invalid_date", flag="--since", value=repr(opts["since"]))
    if opts["until"] is not None:
        until_bound = _parse_date_bound(opts["until"], anchor, bound="until")
        if until_bound is None:
            return _fail(opts["lang"], "err_invalid_date", flag="--until", value=repr(opts["until"]))
    if since_bound is not None and until_bound is not None and since_bound > until_bound:
        return _fail(opts["lang"], "err_invalid_date_range", since=since_bound, until=until_bound)

    if opts["route"] is not None:
        from . import outcomes, pricing_catalog, pricing_overrides
        builtin_rates = outcomes._builtin_reference_rates()
        try:
            _resolve_route_target(
                opts["route"],
                builtin_rates if opts["demo"] else outcomes._reference_rates(),
                builtin_rates,
                pricing_catalog.builtin_reference_entries(),
                None if opts["demo"] else pricing_catalog.load_catalog(),
                overrides={} if opts["demo"] else pricing_overrides.to_decimal_rates(),
            )
        except _UnpricedRouteError:
            return _fail(opts["lang"], "err_unpriced_route", model=repr(opts["route"]))

    if opts["demo"]:
        records = _demo_records(anchor, tz_obj)
        explicit_sources = list(dict.fromkeys(s for s in opts["sources"] if s != "auto"))
        source_filter = explicit_sources or None
        if source_filter:
            from . import demo as demo_mod
            base_sources = {rec["source"] for rec in records}
            missing_sources = list(dict.fromkeys(
                name for name in source_filter
                if name in demo_mod.ALL_DEMO_SOURCES and name not in base_sources
            ))
            if missing_sources:
                extra_records = demo_mod.generate_records(
                    now=anchor,
                    days=7,
                    sources=missing_sources,
                )
                for rec in extra_records:
                    row = dict(rec)
                    raw_ts = row.get("ts")
                    if isinstance(raw_ts, str) and raw_ts:
                        try:
                            iso = raw_ts[:-1] + "+00:00" if raw_ts.endswith("Z") else raw_ts
                            dt = datetime.fromisoformat(iso).replace(tzinfo=tz_obj)
                            row["ts"] = dt.isoformat()
                            row["date"] = dt.date().isoformat()
                        except ValueError:
                            pass
                    records.append(row)
    else:
        selected_sources, _detected, _skipped, _auto = source_registry.resolve(
            opts["sources"] or config.DEFAULT_SOURCES
        )
        if records_loader is not None:
            records = records_loader(sources=selected_sources, use_cache=not opts["no_cache"])
        else:
            from . import readers
            try:
                records = readers.read_all(sources=selected_sources, use_cache=not opts["no_cache"])
            except readers.CollectionIncompleteError:
                print(_t(opts["lang"], "err_incomplete"), file=sys.stderr)
                return 1
        source_filter = selected_sources if opts["sources"] else None

    if opts["mix"] is not None:
        if since_bound is not None or until_bound is not None:
            since = since_bound
            until = until_bound
        else:
            since, until, _days, _anchor = resolve_window(opts["period"], today=anchor, tz=tz_obj)
        allowed_sources = set(source_filter) if source_filter else None
        matched, _min_day, _max_day = _filter_window_records(
            records, allowed_sources=allowed_sources, since=since, until=until, tz_obj=tz_obj,
        )
        matched_records = [rec for rec, _src, _day in matched]
        try:
            mix_report = simulate_model_mix(matched_records, opts["mix"], demo=opts["demo"])
        except ValueError as exc:
            return _fail(
                opts["lang"],
                "err_invalid_mix",
                value="...",
                reason=_safe_mix_err_value(str(exc)),
            )
        fmt = opts["format"]
        if fmt == "json":
            _safe_write_json(sys.stdout, mix_report)
        elif fmt == "markdown":
            _safe_write_line(sys.stdout, render_model_mix_markdown(mix_report, lang=opts["lang"]))
        else:
            _safe_write_line(sys.stdout, format_model_mix_terminal(mix_report, lang=opts["lang"]))
        return 0

    try:
        report = build_compare(
            records,
            by=opts["by"],
            period=opts["period"],
            models=opts["models"],
            sources=source_filter,
            sort=opts["sort"],
            top=opts["top"],
            route=opts["route"],
            optimize=opts["optimize"],
            same_vendor=opts["same_vendor"],
            ratio=opts["ratio"],
            plan_roi=opts["plan_roi"],
            plans=opts["plans"],
            seats=opts["seats"],
            under_usd=opts["under_usd"],
            cache_hit=opts["cache_hit"],
            cache_sweep=opts["cache_sweep"],
            since_override=since_bound,
            until_override=until_bound,
            demo=opts["demo"],
            today=anchor,
            tz_name=opts["timezone"],
        )
    except _UnpricedRouteError:
        return _fail(opts["lang"], "err_unpriced_route", model=repr(opts["route"]))

    fmt = opts["format"]
    if fmt == "json":
        print(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False))
    elif fmt == "markdown":
        print(format_markdown(report, lang=opts["lang"]))
    elif fmt == "csv":
        sys.stdout.write(format_csv(report))
    else:
        print(format_terminal(report, lang=opts["lang"]))
    return 0
