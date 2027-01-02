"""Optional, privacy-preserving public pricing catalog (stdlib only).

Hard guarantees:
- Zero network requests by default: regular CLI commands and ``tokens serve``
  startup only read the local cache (``pricing-catalog-v1.json``) if present.
- Whole-catalog static HTTPS GET only: never sends query parameters, user model
  names, cookies, or auth headers.  ``TOKENS_OFFLINE=1`` disables all fetches.
- Strict decimal rate validation (USD per 1M tokens, ``0 <= rate <= 1e9``, at
  most 6 decimal places).  Invalid, negative, NaN, or infinite values are
  dropped.
- Local cache is written atomically with ``0600`` permissions on POSIX.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import errno
import gzip
import io
import json
import os
import re
import socket
import stat
import sys
import tempfile
import urllib.error
import urllib.request
from urllib.parse import urlsplit

from . import config, lang as lang_module

CACHE_NAME = "pricing-catalog-v1.json"
CATALOG_SCHEMA = 1

OFFICIAL_URL = "https://lingxi-fur.github.io/tokens/pricing.json"
LITELLM_URL = "https://raw.githubusercontent.com/BerriAI/litellm/main/model_prices_and_context_window.json"
OPENROUTER_URL = "https://openrouter.ai/api/v1/models"

ENV_OFFICIAL_URL = "TOKENS_PRICING_OFFICIAL_URL"
ENV_LITELLM_URL = "TOKENS_PRICING_LITELLM_URL"
ENV_OPENROUTER_URL = "TOKENS_PRICING_OPENROUTER_URL"
ENV_OFFLINE = "TOKENS_OFFLINE"

FETCH_TIMEOUT_SECONDS = 10
MAX_RESPONSE_BYTES = 16 * 1024 * 1024
MAX_OVERRIDE_DIFF_BYTES = 1 * 1024 * 1024
MAX_RATE = Decimal("1000000000")
_PER_MILLION = Decimal("1000000")
_QUANT_6 = Decimal("0.000001")
RATE_RE = re.compile(r"^\d{1,12}(\.\d{1,6})?\Z")

VALID_SOURCES = ("official", "litellm", "openrouter", "all")
FIRST_PARTY_VENDOR_PREFIXES = (
    "anthropic/",
    "openai/",
    "gemini/",
    "google/",
    "deepseek/",
    "moonshot/",
    "zai/",
    "zhipu/",
    "stepfun/",
)
_SORTED_FIRST_PARTY_PREFIXES = tuple(sorted(FIRST_PARTY_VENDOR_PREFIXES))
VERTEX_AI_PREFIX = "vertex_ai/"
VERTEX_AI_FIRST_PARTY_BARE_PREFIXES = ("gemini-", "claude-")
DEFAULT_SEARCH_LIMIT = 20
_OFFICIAL_LABEL = "tokens pricing.json"
_BUILTIN_OFFICIAL_LABEL = "built-in official"
_LITELLM_LABEL = "LiteLLM"
_OPENROUTER_LABEL = "OpenRouter"

_VALUE_FLAGS_BEFORE_PRICING = frozenset({
    "--since", "--until", "--days", "--weeks", "--months", "--source",
    "--output", "--timezone", "--lang", "--interval", "--port", "--format",
    "--limit", "--kind", "--theme",
})

_BUILTIN_RATE_RE = re.compile(
    r"'([^']+)'\s*:\s*\{vendor:'([^']*)',"
    r"(?:date:'([^']*)',)?rates:\['([^']*)','([^']*)','([^']*)','([^']*)','([^']*)'\]"
)
_BUILTIN_ALIAS_BLOCK_RE = re.compile(r"const COST_ALIASES=\{(.*?)\n\};", re.S)
_BUILTIN_ALIAS_RE = re.compile(r"'([^']+)'\s*:\s*'([^']+)'")

_PRICING_TEXT = {
    "en": {
        "offline_disabled": "Public pricing fetch is disabled because TOKENS_OFFLINE=1 is set.",
        "fetch_failed": "Could not fetch any public pricing catalog source.",
        "updated": "Updated pricing catalog ({total} models) from: {sources}.",
        "updated_path": "Saved cache to {path}",
        "status_present": "Pricing catalog: {total} models cached (updated {updated_at}).",
        "status_missing": "Pricing catalog: not cached yet. Run `tokens pricing update` to fetch public rates.",
        "status_sources": "  Sources: {sources}",
        "status_path": "  Cache:   {path}",
        "status_offline": "  Network: disabled (TOKENS_OFFLINE=1)",
        "cleared": "Removed pricing catalog cache: {path}",
        "clear_missing": "No pricing catalog cache to remove ({path}).",
        "unknown_source": "invalid --source {value}; choose from official, litellm, openrouter, all",
        "search_empty_query": "search query must not be empty",
        "search_bad_limit": "invalid --limit {value}; must be a positive integer",
        "search_none": "No pricing entries matched {query!r}.",
        "search_header_model": "model",
        "search_header_source": "source",
        "search_header_vendor": "vendor",
        "search_header_input": "in",
        "search_header_output": "out",
        "search_header_cache_read": "cache_r",
        "search_header_cache_write": "cache_w",
        "search_header_thoughts": "think",
        "search_unit": "USD per 1M tokens ({shown}/{total} matches for {query!r})",
        "search_more": "... showing {shown} of {total} matches (use --limit N to show more)",
        "search_hint_update": "Hint: local pricing catalog not cached yet; run `tokens pricing update` to include LiteLLM/OpenRouter rates.",
        "ov_set_ok": "Saved pricing override for {model} ({summary}) to {path}",
        "ov_set_free": "free ($0 / 1M)",
        "ov_set_rates": "in={inp} out={out} cache_r={cr} cache_w={cw} USD/1M",
        "ov_list_empty": "No custom pricing overrides configured.",
        "ov_list_header": "Custom pricing overrides ({count}, USD per 1M tokens):",
        "ov_list_path": "  File: {path}",
        "ov_list_corrupt": "Warning: override file could not be read and was ignored ({warning}).",
        "ov_removed": "Removed pricing override for {model}.",
        "ov_remove_missing": "No pricing override found for {model}.",
        "ov_cleared": "Cleared {count} pricing override(s) and removed {path}.",
        "ov_clear_missing": "No pricing overrides file to remove ({path}).",
        "ov_err_model": "invalid model ID: must be 1..160 non-whitespace characters without control characters",
        "ov_err_rate": "invalid {field} rate: must be a finite number in [0, 100000] with at most 6 decimal places",
        "ov_err_need_rates": "specify --free or both --input and --output",
        "ov_err_free_conflict": "--free cannot be combined with non-zero rate flags",
        "ov_err_json_markdown": "--json and --markdown cannot be used together",
        "ov_err_diff_missing": "override diff file not found",
        "ov_err_diff_symlink": "override diff path must not be a symbolic link",
        "ov_err_diff_not_regular": "override diff path must be a regular file",
        "ov_err_diff_too_large": "override diff file exceeds the 1 MiB limit",
        "ov_err_diff_permission": "permission denied reading override diff file",
        "ov_err_diff_read": "failed to read override diff file",
        "ov_err_diff_utf8": "override diff file is not valid UTF-8",
        "ov_err_diff_json": "override diff file is not valid JSON",
        "ov_err_diff_object": "override diff JSON top-level value must be an object",
        "ov_diff_title_changed": "Pricing Overrides Diff [CHANGED]",
        "ov_diff_title_unchanged": "Pricing Overrides Diff [NO CHANGES]",
        "ov_diff_summary": (
            "  Strategy: {strategy} | Base: {base} -> Merged: {merged} | "
            "Added: {added} | Updated: {updated} | Unchanged: {unchanged} | "
            "Conflicts: {conflicts} | Rejected: {rej_base}/{rej_inc}"
        ),
        "ov_diff_none": "  No changes to apply.",
        "ov_diff_added": "  Added:",
        "ov_diff_updated": "  Updated:",
        "ov_diff_conflicts": "  Skipped conflicts:",
        "ov_diff_rejected": "  Rejected:",
        "ov_diff_more": "  ... +{count} more",
        "ov_diff_src_base": "base",
        "ov_diff_src_incoming": "incoming",
        "ov_header_type": "mode",
        "ov_mode_free": "free",
        "ov_mode_custom": "custom",
        "cov_err_days": "invalid --days {value}; expected an integer between 1 and 3650",
        "cov_incomplete": "Local log collection is incomplete; pricing coverage audit was skipped.",
    },
    "zh": {
        "offline_disabled": "已设置 TOKENS_OFFLINE=1，已禁止拉取公开价目表。",
        "fetch_failed": "未能从任何公开价目表源拉取到有效数据。",
        "updated": "已更新公开价目表（共 {total} 个模型），来源：{sources}。",
        "updated_path": "缓存已保存到 {path}",
        "status_present": "公开价目表：已缓存 {total} 个模型（更新时间 {updated_at}）。",
        "status_missing": "公开价目表：尚未缓存。可运行 `tokens pricing update` 显式拉取。",
        "status_sources": "  来源：{sources}",
        "status_path": "  缓存：{path}",
        "status_offline": "  联网：已禁用（TOKENS_OFFLINE=1）",
        "cleared": "已清理公开价目表缓存：{path}",
        "clear_missing": "没有需要清理的公开价目表缓存（{path}）。",
        "unknown_source": "--source 值 {value} 无效；可选：official、litellm、openrouter、all",
        "search_empty_query": "搜索词不能为空",
        "search_bad_limit": "--limit 值 {value} 无效；必须是正整数",
        "search_none": "没有匹配 {query!r} 的定价记录。",
        "search_header_model": "模型",
        "search_header_source": "来源",
        "search_header_vendor": "厂商",
        "search_header_input": "输入",
        "search_header_output": "输出",
        "search_header_cache_read": "缓存读",
        "search_header_cache_write": "缓存写",
        "search_header_thoughts": "推理",
        "search_unit": "美元 / 百万 token（匹配 {query!r}，显示 {shown}/{total}）",
        "search_more": "... 已显示 {shown}/{total} 条匹配（可用 --limit N 显示更多）",
        "search_hint_update": "提示：本地公开价目表尚未缓存；可运行 `tokens pricing update` 以纳入 LiteLLM / OpenRouter 单价。",
        "ov_set_ok": "已保存 {model} 的自定义定价（{summary}）：{path}",
        "ov_set_free": "免费（$0 / 百万 token）",
        "ov_set_rates": "输入={inp} 输出={out} 缓存读={cr} 缓存写={cw} 美元/百万 token",
        "ov_list_empty": "尚未配置自定义模型定价覆盖。",
        "ov_list_header": "自定义模型定价覆盖（共 {count} 项，美元 / 百万 token）：",
        "ov_list_path": "  文件：{path}",
        "ov_list_corrupt": "警告：覆盖文件无法读取，已安全忽略（{warning}）。",
        "ov_removed": "已移除 {model} 的自定义定价覆盖。",
        "ov_remove_missing": "未找到 {model} 的自定义定价覆盖。",
        "ov_cleared": "已清空 {count} 项自定义定价覆盖并删除 {path}。",
        "ov_clear_missing": "没有需要清理的自定义定价覆盖文件（{path}）。",
        "ov_err_model": "模型 ID 无效：必须是 1..160 个字符、非纯空白且不含控制字符",
        "ov_err_rate": "{field} 单价无效：必须是 [0, 100000] 内的有限数字，最多 6 位小数",
        "ov_err_need_rates": "请指定 --free，或同时指定 --input 和 --output",
        "ov_err_free_conflict": "--free 不能与非零单价参数同时使用",
        "ov_err_json_markdown": "--json 和 --markdown 不能同时使用",
        "ov_err_diff_missing": "找不到指定的定价覆盖对比文件",
        "ov_err_diff_symlink": "定价覆盖对比文件不能是符号链接",
        "ov_err_diff_not_regular": "定价覆盖对比路径必须是普通文件",
        "ov_err_diff_too_large": "定价覆盖对比文件超过 1 MiB 大小上限",
        "ov_err_diff_permission": "无权读取定价覆盖对比文件",
        "ov_err_diff_read": "读取定价覆盖对比文件失败",
        "ov_err_diff_utf8": "定价覆盖对比文件不是有效的 UTF-8 文本",
        "ov_err_diff_json": "定价覆盖对比文件不是有效的 JSON",
        "ov_err_diff_object": "定价覆盖对比 JSON 顶层必须是对象",
        "ov_diff_title_changed": "定价覆盖合并预览 [有变更]",
        "ov_diff_title_unchanged": "定价覆盖合并预览 [无变更]",
        "ov_diff_summary": (
            "  策略：{strategy} | 基线：{base} -> 合并后：{merged} | "
            "新增：{added} | 更新：{updated} | 未变：{unchanged} | "
            "冲突跳过：{conflicts} | 拒绝：{rej_base}/{rej_inc}"
        ),
        "ov_diff_none": "  无变更，合并结果与基线一致。",
        "ov_diff_added": "  新增：",
        "ov_diff_updated": "  更新：",
        "ov_diff_conflicts": "  冲突跳过：",
        "ov_diff_rejected": "  已拒绝：",
        "ov_diff_more": "  ... 另有 {count} 项",
        "ov_diff_src_base": "基线",
        "ov_diff_src_incoming": "待合并",
        "ov_header_type": "模式",
        "ov_mode_free": "免费",
        "ov_mode_custom": "自定义",
        "cov_err_days": "--days 的值 {value} 无效；应为 1 到 3650 之间的整数",
        "cov_incomplete": "本地日志采集不完整，已跳过定价覆盖审计。",
    },
}

_PRICING_HELP = {
    "en": {
        "description": (
            "Manage the optional local public pricing catalog cache. "
            "Regular commands never make network requests; only explicit "
            "`tokens pricing update` fetches whole static public JSON files "
            "with zero query parameters or user model names."
        ),
        "action_help": "pricing catalog action",
        "update_help": "explicitly download and cache public pricing catalogs",
        "status_help": "show local pricing catalog cache status (read-only, offline)",
        "search_help": "search built-in official rates and cached catalog offline",
        "clear_help": "delete the local pricing catalog cache file",
        "query_help": "case-insensitive substring to match model name or vendor",
        "limit": "maximum number of results to display (default: 20)",
        "source": "catalog source to fetch (default: all)",
        "json": "print machine-readable JSON",
        "lang": "output language (en or zh)",
        "help": "show this help message and exit",
        "ex_pricing": (
            "Examples:\n"
            "  tokens pricing status\n"
            "  tokens pricing coverage --demo\n"
            "  tokens pricing search claude\n"
            "  tokens pricing update\n"
            "  tokens pricing clear"
        ),
        "ex_update": (
            "Examples:\n"
            "  tokens pricing update\n"
            "  tokens pricing update --source litellm --json"
        ),
        "ex_status": (
            "Examples:\n"
            "  tokens pricing status\n"
            "  tokens pricing status --json"
        ),
        "ex_search": (
            "Examples:\n"
            "  tokens pricing search claude\n"
            "  tokens pricing search deepseek --limit 10 --json"
        ),
        "ex_clear": (
            "Examples:\n"
            "  tokens pricing clear\n"
            "  tokens pricing clear --json"
        ),
        "override_help": "manage local custom model pricing overrides (offline)",
        "override_action_help": "pricing override action",
        "ov_set_help": "set custom USD/1M rates or mark a model as free",
        "ov_list_help": "list saved custom model pricing overrides",
        "ov_remove_help": "remove one custom model pricing override",
        "ov_clear_help": "remove all custom model pricing overrides",
        "ov_diff_help": "preview diff/merge of an incoming overrides JSON file (read-only)",
        "ov_diff_file_help": "path to incoming overrides JSON file (max 1 MiB, regular file)",
        "ov_diff_strategy_help": "conflict resolution strategy (default: keep-existing)",
        "ov_diff_markdown_help": "print a GitHub-flavored Markdown diff card",
        "ov_model_help": "exact model identifier (max 160 chars)",
        "ov_input_help": "input rate in USD per 1M tokens (0..100000)",
        "ov_output_help": "output rate in USD per 1M tokens (0..100000)",
        "ov_cache_read_help": "optional cache read rate in USD per 1M tokens",
        "ov_cache_write_help": "optional cache write rate in USD per 1M tokens",
        "ov_free_help": "mark model as free (explicitly sets all rates to 0)",
        "ov_anonymize_help": "omit local override file path from output",
        "ex_override": (
            "Examples:\n"
            "  tokens pricing override set gemini-4-helium --input 2.5 --output 10\n"
            "  tokens pricing override set deepseek-v4.1-flash-free --free\n"
            "  tokens pricing override list --json\n"
            "  tokens pricing override diff incoming.json --strategy prefer-incoming\n"
            "  tokens pricing override remove gemini-4-helium\n"
            "  tokens pricing override clear"
        ),
        "ex_ov_set": (
            "Examples:\n"
            "  tokens pricing override set gemini-4-helium --input 2.5 --output 10 --cache-read 0.25\n"
            "  tokens pricing override set deepseek-v4.1-flash-free --free --json"
        ),
        "ex_ov_list": (
            "Examples:\n"
            "  tokens pricing override list\n"
            "  tokens pricing override list --json --anonymize"
        ),
        "ex_ov_remove": (
            "Examples:\n"
            "  tokens pricing override remove gemini-4-helium"
        ),
        "ex_ov_clear": (
            "Examples:\n"
            "  tokens pricing override clear"
        ),
        "ex_ov_diff": (
            "Examples:\n"
            "  tokens pricing override diff incoming.json\n"
            "  tokens pricing override diff incoming.json --strategy prefer-incoming --markdown\n"
            "  tokens pricing override diff incoming.json --json"
        ),
        "coverage_help": "audit offline model pricing coverage by tier (read-only)",
        "cov_days_help": "look back over the last N days, 1..3650 (default: 30)",
        "cov_source_help": "filter log source (repeatable; supports all 9 sources incl. ccr)",
        "cov_demo_help": "use deterministic synthetic demo data (no local logs, catalog, or overrides)",
        "cov_unpriced_help": "show only unpriced model rows while keeping total coverage summary",
        "cov_strict_help": "exit 1 when any unpriced usage or unpriced model is present",
        "cov_no_cache_help": "bypass local reader cache when scanning logs (ignored with --demo)",
        "cov_markdown_help": "print GitHub-flavored Markdown tables",
        "ex_coverage": (
            "Examples:\n"
            "  tokens pricing coverage\n"
            "  tokens pricing coverage --demo --markdown\n"
            "  tokens pricing coverage --days 7 --source claude --source ccr --unpriced --strict\n"
            "  tokens pricing coverage --demo --json"
        ),
    },
    "zh": {
        "description": (
            "管理可选的本地公开价目表缓存。常规命令默认零联网；仅显式运行 "
            "`tokens pricing update` 时才拉取整份静态公开 JSON（不带任何查询参数或用户模型名）。"
        ),
        "action_help": "价目表操作",
        "update_help": "显式下载并缓存公开价目表",
        "status_help": "查看本地公开价目表缓存状态（只读、离线）",
        "search_help": "离线搜索内置官方参考价与本地缓存价目表",
        "clear_help": "删除本地公开价目表缓存文件",
        "query_help": "按模型名或厂商进行不区分大小写的子串匹配",
        "limit": "最多显示的结果条数（默认：20）",
        "source": "要拉取的价目表源（默认：all）",
        "json": "输出机器可读 JSON",
        "lang": "输出语言（en 或 zh）",
        "help": "显示此帮助信息并退出",
        "ex_pricing": (
            "示例：\n"
            "  tokens pricing status\n"
            "  tokens pricing coverage --demo\n"
            "  tokens pricing search claude\n"
            "  tokens pricing update\n"
            "  tokens pricing clear"
        ),
        "ex_update": (
            "示例：\n"
            "  tokens pricing update\n"
            "  tokens pricing update --source litellm --json"
        ),
        "ex_status": (
            "示例：\n"
            "  tokens pricing status\n"
            "  tokens pricing status --json"
        ),
        "ex_search": (
            "示例：\n"
            "  tokens pricing search claude\n"
            "  tokens pricing search deepseek --limit 10 --json"
        ),
        "ex_clear": (
            "示例：\n"
            "  tokens pricing clear\n"
            "  tokens pricing clear --json"
        ),
        "override_help": "管理本地自定义模型定价覆盖（离线）",
        "override_action_help": "定价覆盖操作",
        "ov_set_help": "设置自定义美元/百万 token 单价或标记为免费模型",
        "ov_list_help": "列出已保存的自定义模型定价覆盖",
        "ov_remove_help": "移除单个自定义模型定价覆盖",
        "ov_clear_help": "清空全部自定义模型定价覆盖",
        "ov_diff_help": "只读预览导入定价覆盖 JSON 文件的差异与合并结果",
        "ov_diff_file_help": "待对比的定价覆盖 JSON 文件路径（普通文件，不超过 1 MiB）",
        "ov_diff_strategy_help": "冲突处理策略（默认：keep-existing）",
        "ov_diff_markdown_help": "输出 GitHub 风格 Markdown 差异卡片",
        "ov_model_help": "精确模型标识（最多 160 字符）",
        "ov_input_help": "输入单价（美元 / 百万 token，0..100000）",
        "ov_output_help": "输出单价（美元 / 百万 token，0..100000）",
        "ov_cache_read_help": "可选缓存读单价（美元 / 百万 token）",
        "ov_cache_write_help": "可选缓存写单价（美元 / 百万 token）",
        "ov_free_help": "标记为免费模型（显式将所有单价设为 0）",
        "ov_anonymize_help": "在输出中省略本地覆盖文件路径",
        "ex_override": (
            "示例：\n"
            "  tokens pricing override set gemini-4-helium --input 2.5 --output 10\n"
            "  tokens pricing override set deepseek-v4.1-flash-free --free\n"
            "  tokens pricing override list --json\n"
            "  tokens pricing override diff incoming.json --strategy prefer-incoming\n"
            "  tokens pricing override remove gemini-4-helium\n"
            "  tokens pricing override clear"
        ),
        "ex_ov_set": (
            "示例：\n"
            "  tokens pricing override set gemini-4-helium --input 2.5 --output 10 --cache-read 0.25\n"
            "  tokens pricing override set deepseek-v4.1-flash-free --free --json"
        ),
        "ex_ov_list": (
            "示例：\n"
            "  tokens pricing override list\n"
            "  tokens pricing override list --json --anonymize"
        ),
        "ex_ov_remove": (
            "示例：\n"
            "  tokens pricing override remove gemini-4-helium"
        ),
        "ex_ov_clear": (
            "示例：\n"
            "  tokens pricing override clear"
        ),
        "ex_ov_diff": (
            "示例：\n"
            "  tokens pricing override diff incoming.json\n"
            "  tokens pricing override diff incoming.json --strategy prefer-incoming --markdown\n"
            "  tokens pricing override diff incoming.json --json"
        ),
        "coverage_help": "离线审计本地或演示用量中各模型的定价覆盖分层（只读）",
        "cov_days_help": "统计最近 N 天，范围 1..3650（默认：30）",
        "cov_source_help": "按日志来源筛选（可重复，支持含 ccr 在内的全部 9 个来源）",
        "cov_demo_help": "使用确定性合成演示数据（不读取本机日志、缓存价目表或自定义覆盖）",
        "cov_unpriced_help": "仅展示待定价模型明细（仍保留总覆盖率摘要）",
        "cov_strict_help": "存在任何待定价用量或模型时返回退出码 1（便于 CI 门禁）",
        "cov_no_cache_help": "扫描日志时忽略本地解析缓存（--demo 下忽略）",
        "cov_markdown_help": "输出 GitHub 风格 Markdown 表格",
        "ex_coverage": (
            "示例：\n"
            "  tokens pricing coverage\n"
            "  tokens pricing coverage --demo --markdown\n"
            "  tokens pricing coverage --days 7 --source claude --source ccr --unpriced --strict\n"
            "  tokens pricing coverage --demo --json"
        ),
    },
}


def _text(lang, key, **kwargs):
    template = _PRICING_TEXT["zh" if lang == "zh" else "en"][key]
    return template.format(**kwargs) if kwargs else template


def _help(lang, key):
    return _PRICING_HELP["zh" if lang == "zh" else "en"][key]


def _utc_now(now=None):
    dt = datetime.now(timezone.utc) if now is None else now.astimezone(timezone.utc)
    return dt.isoformat(timespec="seconds").replace("+00:00", "Z")


def is_offline(env=None):
    """Return True when TOKENS_OFFLINE disables all outbound catalog fetches."""
    source = os.environ if env is None else env
    raw = str(source.get(ENV_OFFLINE, "")).strip().lower()
    return raw in ("1", "true", "yes", "on")


def catalog_cache_path(cache_dir=None):
    return os.path.join(config.CACHE_DIR if cache_dir is None else cache_dir, CACHE_NAME)


def validate_rate(value):
    """Validate a USD-per-1M-tokens decimal rate string.

    Returns ``""`` for empty/None, normalized decimal string if valid, or
    ``None`` when invalid (negative, NaN, Inf, scientific notation, overflow,
    or >6 decimal places).
    """
    if value is None or value == "":
        return ""
    if isinstance(value, bool):
        return None
    text = str(value).strip()
    if text == "":
        return ""
    if not RATE_RE.match(text):
        return None
    try:
        dec = Decimal(text)
    except InvalidOperation:
        return None
    if not dec.is_finite() or dec < 0 or dec > MAX_RATE:
        return None
    return text


def _per_token_to_per_million(value):
    """Convert a per-token USD price (str/int/float) to USD-per-1M string.

    Returns ``""`` for None/empty, a validated decimal string matching
    ``RATE_RE``, or ``None`` for invalid/negative/NaN/infinite values.
    """
    if value is None or value == "":
        return ""
    if isinstance(value, bool):
        return None
    if not isinstance(value, (int, float, str, Decimal)):
        return None
    text = str(value).strip()
    if text == "":
        return ""
    try:
        dec = Decimal(text)
    except InvalidOperation:
        return None
    if not dec.is_finite() or dec < 0:
        return None
    scaled = dec * _PER_MILLION
    if not scaled.is_finite() or scaled < 0 or scaled > MAX_RATE:
        return None
    quantized = scaled.quantize(_QUANT_6, rounding=ROUND_HALF_UP)
    if quantized > MAX_RATE:
        return None
    formatted = format(quantized, "f")
    if "." in formatted:
        formatted = formatted.rstrip("0").rstrip(".")
    if not formatted:
        formatted = "0"
    return validate_rate(formatted)


def _clean_text(value, max_len=120):
    if not isinstance(value, str):
        return ""
    cleaned = re.sub(r"[\x00-\x1f\x7f]", "", value).strip()
    return cleaned[:max_len]


def _normalize_entry(vendor, rates, catalog_id, catalog_label, date_str, tier):
    if not isinstance(rates, list) or len(rates) != 5:
        return None
    if not any(r != "" for r in rates):
        return None
    return {
        "vendor": _clean_text(vendor, 64).lower() or "catalog",
        "rates": rates,
        "catalog": _clean_text(catalog_id, 40),
        "catalog_label": _clean_text(catalog_label, 64),
        "date": _clean_text(date_str, 32),
        "tier": _clean_text(tier, 160),
    }


def _validate_https_static_url(url):
    if not isinstance(url, str) or not url.strip():
        raise ValueError("empty_url")
    parts = urlsplit(url.strip())
    if parts.scheme != "https" or not parts.netloc:
        raise ValueError("https_required")
    if parts.query or parts.fragment:
        raise ValueError("query_forbidden")
    return url.strip()


class _HttpsOnlyRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _validate_https_static_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _https_get_json(url, timeout=FETCH_TIMEOUT_SECONDS, max_bytes=MAX_RESPONSE_BYTES):
    """Fetch one static public JSON document over HTTPS with zero query params."""
    clean_url = _validate_https_static_url(url)
    request = urllib.request.Request(
        clean_url,
        headers={
            "Accept": "application/json",
            "Accept-Encoding": "gzip",
            "User-Agent": "tokens-pricing-catalog",
        },
        method="GET",
    )
    opener = urllib.request.build_opener(_HttpsOnlyRedirectHandler())
    with opener.open(request, timeout=timeout) as response:
        status = getattr(response, "status", None)
        if status is None:
            status = response.getcode()
        if status != 200:
            raise ValueError(f"http_{status}")
        chunks = []
        total = 0
        while True:
            chunk = response.read(min(65536, max_bytes - total + 1))
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise ValueError("response_too_large")
            chunks.append(chunk)
        encoding = response.headers.get("Content-Encoding", "").strip().lower()
    body = b"".join(chunks)
    if encoding == "gzip":
        # Bound decoded bytes independently of the transport limit above.
        with gzip.GzipFile(fileobj=io.BytesIO(body)) as stream:
            body = stream.read(max_bytes + 1)
        if len(body) > max_bytes:
            raise ValueError("response_too_large")
    elif encoding not in ("", "identity"):
        raise ValueError("unsupported_encoding")
    return json.loads(body.decode("utf-8"))


def parse_official_catalog(data, fallback_date=None):
    """Parse ``docs/pricing.json`` format into normalized price entries."""
    if not isinstance(data, dict):
        return {}
    raw_prices = data.get("prices")
    if not isinstance(raw_prices, dict):
        return {}
    default_date = _clean_text(data.get("date") or fallback_date or "", 32)
    out = {}
    for model, spec in raw_prices.items():
        if not isinstance(model, str) or not model.strip() or not isinstance(spec, dict):
            continue
        raw_rates = spec.get("rates")
        if not isinstance(raw_rates, list) or len(raw_rates) != 5:
            continue
        clean_rates = []
        valid = True
        for val in raw_rates:
            parsed = validate_rate(val)
            if parsed is None:
                valid = False
                break
            clean_rates.append(parsed)
        if not valid:
            continue
        entry = _normalize_entry(
            vendor=spec.get("vendor") or "official",
            rates=clean_rates,
            catalog_id="official_catalog",
            catalog_label=_OFFICIAL_LABEL,
            date_str=spec.get("date") or default_date,
            tier=spec.get("tier") or f"Catalog rate ({_OFFICIAL_LABEL})",
        )
        if entry is not None:
            out[model.strip()] = entry
    return out


def first_party_bare_name(model_name):
    """Return bare model suffix when *model_name* has a first-party vendor prefix.

    Only prefixes in ``FIRST_PARTY_VENDOR_PREFIXES`` are eligible; third-party
    resellers (``bedrock/``, ``azure/``, ``together_ai/``, etc.) return
    ``None`` to avoid regional/reseller price skew. ``vertex_ai/gemini-*`` and
    ``vertex_ai/claude-*`` are handled separately at lower priority by
    :func:`vertex_ai_bare_name`.
    """
    if not isinstance(model_name, str) or not model_name:
        return None
    for prefix in FIRST_PARTY_VENDOR_PREFIXES:
        if model_name.startswith(prefix):
            bare = model_name[len(prefix):]
            if bare and "/" not in bare:
                return bare
            return None
    return None


def vertex_ai_bare_name(model_name):
    """Return bare suffix for ``vertex_ai/gemini-*`` or ``vertex_ai/claude-*``.

    Used strictly as a lower-priority fallback after official curated rates,
    exact bare LiteLLM entries, and ``FIRST_PARTY_VENDOR_PREFIXES`` (since
    models such as ``gemini-3-pro-preview`` may appear only under
    ``vertex_ai/`` in LiteLLM).
    """
    if not isinstance(model_name, str) or not model_name:
        return None
    if not model_name.lower().startswith(VERTEX_AI_PREFIX):
        return None
    bare = model_name[len(VERTEX_AI_PREFIX):]
    if bare and "/" not in bare and bare.lower().startswith(VERTEX_AI_FIRST_PARTY_BARE_PREFIXES):
        return bare.lower()
    return None


def parse_litellm_catalog(data, fallback_date=None):
    """Parse LiteLLM ``model_prices_and_context_window.json`` entries."""
    if not isinstance(data, dict):
        return {}
    date_str = _clean_text(fallback_date or "", 32)
    ordered_items = sorted(
        ((k, v) for k, v in data.items() if isinstance(k, str)),
        key=lambda kv: kv[0],
    )
    out = {}
    for model, spec in ordered_items:
        if not model.strip() or model == "sample_spec":
            continue
        if not isinstance(spec, dict):
            continue
        raw_slots = (
            spec.get("input_cost_per_token"),
            spec.get("output_cost_per_token"),
            spec.get("cache_read_input_token_cost"),
            spec.get("cache_creation_input_token_cost"),
            spec.get("output_cost_per_reasoning_token"),
        )
        clean_rates = []
        valid = True
        for val in raw_slots:
            parsed = _per_token_to_per_million(val)
            if parsed is None:
                valid = False
                break
            clean_rates.append(parsed)
        if not valid:
            continue
        # Require at least one concrete input/output rate to avoid empty shells.
        if clean_rates[0] == "" and clean_rates[1] == "":
            continue
        vendor = spec.get("litellm_provider") or "litellm"
        entry = _normalize_entry(
            vendor=vendor,
            rates=clean_rates,
            catalog_id="litellm",
            catalog_label=_LITELLM_LABEL,
            date_str=date_str,
            tier=f"Catalog rate ({_LITELLM_LABEL})",
        )
        if entry is not None:
            out[model.strip()] = entry
    # Second pass: index bare names for directly priced first-party vendor prefixes only,
    # never overwriting an exact bare entry or expanding alias-only entries.
    for key in sorted(list(out)):
        entry = out[key]
        bare = first_party_bare_name(key)
        if bare and bare not in out:
            out[bare] = {**entry, "rates": list(entry["rates"])}
    # Third pass: resolve explicit Gemini aliases only against a directly priced entry.
    # No suffix guessing, reseller fallback, alias chains or tier flattening.
    for name, spec in ordered_items:
        if not (re.fullmatch(r"gemini/gemini-[a-zA-Z0-9._-]+", name)
                and isinstance(spec, dict) and set(spec) == {"alias_of"}):
            continue
        target = spec["alias_of"]
        if not isinstance(target, str) or not re.fullmatch(r"gemini/gemini-[a-zA-Z0-9._-]+", target):
            continue
        raw = data.get(target)
        priced = out.get(target)
        if (not isinstance(raw, dict) or "alias_of" in raw or not priced
                or priced["vendor"] != "gemini" or not all(priced["rates"][:2])
                or any("_above_" in str(k) or "tier" in str(k).lower() for k in raw)):
            continue
        alias = dict(priced, rates=list(priced["rates"]), tier=f"LiteLLM alias → {target}")
        out.setdefault(name, alias)
        bare = name.split("/", 1)[1]
        if bare not in data:
            out.setdefault(bare, dict(alias, rates=list(alias["rates"])))
    # Fourth pass: lower-priority fallback for vertex_ai/gemini-* and
    # vertex_ai/claude-* when no exact, first-party bare key, or explicit alias exists.
    for key in sorted(list(out)):
        entry = out[key]
        bare = vertex_ai_bare_name(key)
        if bare and bare not in out:
            out[bare] = {**entry, "rates": list(entry["rates"])}
    return out


def parse_openrouter_catalog(data, fallback_date=None):
    """Parse OpenRouter ``/api/v1/models`` response into normalized entries."""
    if not isinstance(data, dict):
        return {}
    items = data.get("data")
    if not isinstance(items, list):
        return {}
    date_str = _clean_text(fallback_date or "", 32)
    out = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        model = item.get("id")
        pricing = item.get("pricing")
        if not isinstance(model, str) or not model.strip() or not isinstance(pricing, dict):
            continue
        raw_slots = (
            pricing.get("prompt"),
            pricing.get("completion"),
            pricing.get("input_cache_read"),
            pricing.get("input_cache_write"),
            pricing.get("internal_reasoning"),
        )
        clean_rates = []
        valid = True
        for val in raw_slots:
            parsed = _per_token_to_per_million(val)
            if parsed is None:
                valid = False
                break
            clean_rates.append(parsed)
        if not valid:
            continue
        if clean_rates[0] == "" and clean_rates[1] == "":
            continue
        model_id = model.strip()
        vendor = model_id.split("/", 1)[0] if "/" in model_id else "openrouter"
        entry = _normalize_entry(
            vendor=vendor,
            rates=clean_rates,
            catalog_id="openrouter",
            catalog_label=_OPENROUTER_LABEL,
            date_str=date_str,
            tier=f"Catalog rate ({_OPENROUTER_LABEL})",
        )
        if entry is not None:
            out[model_id] = entry
    return out


def _sanitize_cached_catalog(data):
    if not isinstance(data, dict) or data.get("schema") != CATALOG_SCHEMA:
        return None
    raw_prices = data.get("prices")
    if not isinstance(raw_prices, dict):
        return None
    updated_at = data.get("updated_at")
    if not isinstance(updated_at, str) or not updated_at:
        return None
    clean_prices = {}
    for model, spec in raw_prices.items():
        if not isinstance(model, str) or not model or not isinstance(spec, dict):
            continue
        raw_rates = spec.get("rates")
        if not isinstance(raw_rates, list) or len(raw_rates) != 5:
            continue
        clean_rates = []
        ok = True
        for val in raw_rates:
            parsed = validate_rate(val)
            if parsed is None:
                ok = False
                break
            clean_rates.append(parsed)
        if not ok:
            continue
        entry = _normalize_entry(
            vendor=spec.get("vendor") or "catalog",
            rates=clean_rates,
            catalog_id=spec.get("catalog") or "catalog",
            catalog_label=spec.get("catalog_label") or spec.get("catalog") or "Catalog",
            date_str=spec.get("date") or "",
            tier=spec.get("tier") or "",
        )
        if entry is not None:
            clean_prices[model] = entry
    raw_sources = data.get("sources")
    sources = [s for s in raw_sources if isinstance(s, str)] if isinstance(raw_sources, list) else []
    return {
        "schema": CATALOG_SCHEMA,
        "updated_at": _clean_text(updated_at, 40),
        "sources": sources,
        "prices": clean_prices,
    }


def load_catalog(cache_dir=None):
    """Read-only load of ``pricing-catalog-v1.json``; returns None if absent/invalid."""
    path = catalog_cache_path(cache_dir=cache_dir)
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError, RecursionError):
        return None
    return _sanitize_cached_catalog(data)


def save_catalog(catalog, cache_dir=None):
    """Atomically write ``pricing-catalog-v1.json`` with ``0600`` mode on POSIX."""
    clean = _sanitize_cached_catalog(catalog)
    if clean is None:
        raise ValueError("invalid_catalog")
    path = catalog_cache_path(cache_dir=cache_dir)
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".pricing-catalog-", suffix=".tmp", dir=directory)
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


def clear_catalog(cache_dir=None):
    """Delete ``pricing-catalog-v1.json`` if it exists. Returns True if removed."""
    path = catalog_cache_path(cache_dir=cache_dir)
    try:
        os.unlink(path)
        return True
    except FileNotFoundError:
        return False


def _source_urls(env=None):
    source = os.environ if env is None else env
    return {
        "official": source.get(ENV_OFFICIAL_URL) or OFFICIAL_URL,
        "litellm": source.get(ENV_LITELLM_URL) or LITELLM_URL,
        "openrouter": source.get(ENV_OPENROUTER_URL) or OPENROUTER_URL,
    }


def _classify_fetch_error(exc):
    """Return a concise sanitized error reason without URLs or headers."""
    if isinstance(exc, (TimeoutError, socket.timeout)):
        return "timeout"
    if isinstance(exc, urllib.error.HTTPError):
        code = getattr(exc, "code", None)
        if isinstance(code, int):
            return f"http_{code}"
        return "http_error"
    if isinstance(exc, urllib.error.URLError):
        reason = getattr(exc, "reason", None)
        if isinstance(reason, (TimeoutError, socket.timeout)):
            return "timeout"
        if isinstance(reason, str) and "timed out" in reason.lower():
            return "timeout"
        return "network_error"
    if isinstance(exc, json.JSONDecodeError):
        return "invalid_json"
    if isinstance(exc, ValueError):
        text = str(exc).strip()
        if text in (
            "empty_url",
            "https_required",
            "query_forbidden",
            "response_too_large",
            "unsupported_encoding",
        ):
            return text
        if re.match(r"^http_\d{3}\Z", text):
            return text
    return _clean_text(type(exc).__name__, 40)


def update_catalog(source="all", cache_dir=None, fetcher=None, env=None, now=None, lang="en"):
    """Explicitly fetch static public pricing JSONs and update local cache."""
    if source not in VALID_SOURCES:
        raise ValueError(f"unknown_source:{source}")
    if is_offline(env=env):
        return {
            "ok": False,
            "error": "offline_disabled",
            "message": _text(lang, "offline_disabled"),
            "updated_at": None,
            "sources": [],
            "errors": {},
            "total_count": 0,
            "path": catalog_cache_path(cache_dir=cache_dir),
        }

    fetch = _https_get_json if fetcher is None else fetcher
    urls = _source_urls(env=env)
    updated_at = _utc_now(now)
    date_part = updated_at[:10]

    parsers = {
        "official": parse_official_catalog,
        "litellm": parse_litellm_catalog,
        "openrouter": parse_openrouter_catalog,
    }

    parsed_by_source = {}
    errors = {}

    def _fetch_one(name):
        try:
            raw = fetch(urls[name])
            entries = parsers[name](raw, fallback_date=date_part)
            if not entries:
                return name, None, "empty_catalog"
            return name, entries, None
        except Exception as exc:
            return name, None, _classify_fetch_error(exc)

    def _record_result(name, entries, err):
        if err is not None:
            errors[name] = err
            return False
        parsed_by_source[name] = entries
        return True

    if source == "all":
        # Fetch official and LiteLLM in parallel so worst-case latency is
        # bounded by a single request timeout rather than the sum of both.
        with ThreadPoolExecutor(max_workers=2) as pool:
            f_official = pool.submit(_fetch_one, "official")
            f_litellm = pool.submit(_fetch_one, "litellm")
            _record_result(*f_official.result())
            litellm_ok = _record_result(*f_litellm.result())
        if not litellm_ok:
            _record_result(*_fetch_one("openrouter"))
    else:
        _record_result(*_fetch_one(source))

    succeeded = [name for name in ("official", "litellm", "openrouter") if name in parsed_by_source]
    if not succeeded:
        return {
            "ok": False,
            "error": "fetch_failed",
            "message": _text(lang, "fetch_failed"),
            "updated_at": None,
            "sources": [],
            "errors": errors,
            "total_count": 0,
            "path": catalog_cache_path(cache_dir=cache_dir),
        }

    # Merge in ascending priority so official curated pricing always wins.
    merged = {}
    for name in ("openrouter", "litellm", "official"):
        if name in parsed_by_source:
            merged.update(parsed_by_source[name])

    catalog = {
        "schema": CATALOG_SCHEMA,
        "updated_at": updated_at,
        "sources": succeeded,
        "prices": merged,
    }
    saved_path = save_catalog(catalog, cache_dir=cache_dir)
    return {
        "ok": True,
        "updated_at": updated_at,
        "sources": succeeded,
        "errors": errors,
        "total_count": len(merged),
        "path": saved_path,
        "message": _text(lang, "updated", total=len(merged), sources=", ".join(succeeded)),
    }


def builtin_reference_entries():
    """Return normalized built-in official reference entries from cost_core.js."""
    cached = getattr(builtin_reference_entries, "_cache", None)
    if cached is not None:
        return cached
    entries = {}
    try:
        path = os.path.join(
            os.path.dirname(os.path.abspath(__file__)),
            "dashboard_assets", "cost_core.js",
        )
        with open(path, "r", encoding="utf-8") as handle:
            source = handle.read()
        for match in _BUILTIN_RATE_RE.finditer(source):
            model, vendor, date_str, r0, r1, r2, r3, r4 = match.groups()
            entry = _normalize_entry(
                vendor=vendor or "official",
                rates=[r0, r1, r2, r3, r4],
                catalog_id="official",
                catalog_label=_BUILTIN_OFFICIAL_LABEL,
                date_str=date_str or "",
                tier="Built-in official",
            )
            if entry is not None:
                entries[model] = entry
        alias_block = _BUILTIN_ALIAS_BLOCK_RE.search(source)
        if alias_block:
            for match in _BUILTIN_ALIAS_RE.finditer(alias_block.group(1)):
                alias, target = match.groups()
                if target in entries and alias not in entries:
                    target_entry = entries[target]
                    entries[alias] = {
                        **target_entry,
                        "rates": list(target_entry["rates"]),
                        "tier": f"Alias of {target}",
                    }
    except OSError:
        pass
    builtin_reference_entries._cache = entries
    return entries


def builtin_reference_names():
    """Return the set of model names and aliases built into cost_core.js."""
    cached = getattr(builtin_reference_names, "_cache", None)
    if cached is not None:
        return cached
    builtin_reference_names._cache = frozenset(builtin_reference_entries())
    return builtin_reference_names._cache


def _validate_catalog_spec(spec):
    if not isinstance(spec, dict):
        return None
    raw_rates = spec.get("rates")
    if not isinstance(raw_rates, list) or len(raw_rates) != 5:
        return None
    clean_rates = []
    for val in raw_rates:
        parsed = validate_rate(val)
        if parsed is None:
            return None
        clean_rates.append(parsed)
    return _normalize_entry(
        vendor=spec.get("vendor") or "catalog",
        rates=clean_rates,
        catalog_id=spec.get("catalog") or "catalog",
        catalog_label=spec.get("catalog_label") or spec.get("catalog") or "Catalog",
        date_str=spec.get("date") or "",
        tier=spec.get("tier") or "",
    )


def _build_vertex_bare_index(raw_prices):
    """Build a single-pass ``bare -> sorted matching vertex_ai/* keys`` index."""
    index = {}
    prefix_len = len(VERTEX_AI_PREFIX)
    for key in raw_prices:
        if not isinstance(key, str) or len(key) <= prefix_len:
            continue
        first = key[0]
        if first != "v" and first != "V":
            continue
        bare = vertex_ai_bare_name(key)
        if bare is not None:
            index.setdefault(bare, []).append(key)
    for keys in index.values():
        if len(keys) > 1:
            keys.sort()
    return index


def _lookup_catalog_in_prices(raw_prices, model_name, vertex_index_box=None):
    if model_name in raw_prices:
        return _validate_catalog_spec(raw_prices[model_name])
    if "/" in model_name:
        bare = first_party_bare_name(model_name)
        if not bare:
            return None
        spec = raw_prices.get(bare)
        if not isinstance(spec, dict):
            return None
        vendor = _clean_text(spec.get("vendor") or "", 64).lower()
        if vendor != model_name.partition("/")[0]:
            return None
        return _validate_catalog_spec(spec)
    # Forward bare-name expansion: directly priced first-party vendor prefixes first.
    for prefix in _SORTED_FIRST_PARTY_PREFIXES:
        candidate = raw_prices.get(prefix + model_name)
        if candidate is None:
            continue
        entry = _validate_catalog_spec(candidate)
        if entry is not None:
            return entry
    # Lower-priority fallback for vertex_ai/gemini-* and vertex_ai/claude-*.
    if model_name == model_name.lower() and model_name.startswith(VERTEX_AI_FIRST_PARTY_BARE_PREFIXES):
        if vertex_index_box is not None:
            index = vertex_index_box[0]
            if index is None:
                index = _build_vertex_bare_index(raw_prices)
                vertex_index_box[0] = index
            keys = index.get(model_name) or ()
        else:
            prefix_len = len(VERTEX_AI_PREFIX)
            matches = [
                key for key in raw_prices
                if isinstance(key, str) and len(key) > prefix_len
                and (key[0] == "v" or key[0] == "V")
                and vertex_ai_bare_name(key) == model_name
            ]
            keys = sorted(matches) if len(matches) > 1 else matches
        for key in keys:
            entry = _validate_catalog_spec(raw_prices[key])
            if entry is not None:
                return entry
    return None


def lookup_catalog_entry(catalog, model_name):
    """Look up a validated entry for *model_name* in *catalog*.

    Precedence:
    1. Exact key match in ``catalog["prices"]``.
    2. Reverse first-party prefix lookup: a first-party prefixed name
       (``openai/gpt-foo``) falls back to an exact bare entry (``gpt-foo``)
       whose vendor matches the prefix.
    3. Forward bare-name expansion (for bare names without ``/``):
       a) first-party prefixed keys (``FIRST_PARTY_VENDOR_PREFIXES``, sorted
          deterministically), e.g. OpenRouter ``deepseek/deepseek-foo``;
       b) lower-priority ``vertex_ai/gemini-*`` or ``vertex_ai/claude-*``
          fallback (sorted deterministically).
    Third-party resellers (``bedrock/``, ``azure/``, ``together_ai/``, etc.)
    never expand in either direction and require their own exact rates.
    """
    if not isinstance(catalog, dict) or not isinstance(model_name, str) or not model_name:
        return None
    raw_prices = catalog.get("prices")
    if not isinstance(raw_prices, dict):
        return None
    return _lookup_catalog_in_prices(raw_prices, model_name)


def filter_catalog_for_models(catalog, model_names, builtin_names=None, *, include_overrides=True):
    """Trim *catalog* down to models present in the report and absent from COST_REFERENCE.

    When *include_overrides* is True (default), user overrides from
    ``pricing-overrides-v1.json`` are also included for any matching report
    model (tagged ``catalog="user_override"``), taking precedence over both
    built-in ``COST_REFERENCE`` and cached public catalogs even when no public
    catalog cache exists yet. Returns ``None`` when neither a valid catalog
    cache nor any user overrides exist; otherwise returns
    ``{"updated_at": ..., "prices": {...}}``.
    """
    if include_overrides:
        from . import pricing_overrides

        override_store = pricing_overrides.load_overrides()
        override_entries = pricing_overrides.to_catalog_entries(override_store)
    else:
        override_store = {"updated_at": None, "overrides": {}}
        override_entries = {}
    has_catalog = isinstance(catalog, dict) and isinstance(catalog.get("prices"), dict)
    if not has_catalog and not override_entries:
        return None
    raw_prices = catalog.get("prices") if has_catalog else {}
    builtin = builtin_reference_names() if builtin_names is None else set(builtin_names)
    matched = {}
    seen = set()
    vertex_index_box = [None]
    for name in model_names or ():
        if not isinstance(name, str) or not name or name in seen:
            continue
        seen.add(name)
        if name in override_entries:
            matched[name] = override_entries[name]
            continue
        if not has_catalog:
            continue
        if name in builtin:
            continue
        bare = first_party_bare_name(name)
        if bare and bare in builtin and name not in raw_prices:
            continue
        entry = _lookup_catalog_in_prices(raw_prices, name, vertex_index_box)
        if entry is not None:
            matched[name] = entry
    updated_at = (
        _clean_text(override_store.get("updated_at") or "", 40)
        if override_entries and not has_catalog
        else _clean_text(
            (catalog.get("updated_at") if has_catalog else None)
            or override_store.get("updated_at")
            or "",
            40,
        )
    )
    return {
        "updated_at": updated_at,
        "prices": matched,
    }


def _display_source(entry):
    catalog_id = (entry.get("catalog") or "").strip().lower()
    if catalog_id in ("official", "official_catalog"):
        return "official"
    return catalog_id or "catalog"


def search_catalog(query, *, limit=DEFAULT_SEARCH_LIMIT, cache_dir=None):
    """Offline case-insensitive substring search across built-in, cached, and overridden rates."""
    from . import pricing_overrides

    if not isinstance(query, str) or not query.strip():
        raise ValueError("empty_query")
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        raise ValueError("invalid_limit")

    q = query.strip()
    q_lower = q.lower()
    catalog = load_catalog(cache_dir=cache_dir)

    merged = {}
    if catalog is not None:
        for model, spec in catalog["prices"].items():
            entry = _validate_catalog_spec(spec)
            if entry is not None:
                merged[model] = entry
    # Built-in official reference rates win over cached catalogs.
    for model, entry in builtin_reference_entries().items():
        merged[model] = entry
    # User overrides take highest precedence.
    for model, entry in pricing_overrides.to_catalog_entries(cache_dir=cache_dir).items():
        merged[model] = entry

    matches = []
    for model, entry in merged.items():
        vendor = entry["vendor"]
        if q_lower in model.lower() or q_lower in vendor.lower():
            source_name = _display_source(entry)
            model_lower = model.lower()
            source_rank = 0 if source_name == "user_override" else (1 if source_name == "official" else 2)
            sort_key = (
                0 if model_lower == q_lower else (1 if model_lower.startswith(q_lower) else 2),
                source_rank,
                model_lower,
            )
            rates = entry["rates"]
            matches.append((sort_key, {
                "model": model,
                "vendor": vendor,
                "source": source_name,
                "rates": {
                    "input": rates[0] if rates[0] != "" else None,
                    "output": rates[1] if rates[1] != "" else None,
                    "cache_read": rates[2] if rates[2] != "" else None,
                    "cache_write": rates[3] if rates[3] != "" else None,
                    "thoughts": rates[4] if rates[4] != "" else None,
                },
                "date": entry.get("date") or "",
            }))

    matches.sort(key=lambda item: item[0])
    total_matches = len(matches)
    results = [item[1] for item in matches[:limit]]
    return {
        "query": q,
        "cached": catalog is not None,
        "updated_at": catalog["updated_at"] if catalog is not None else None,
        "catalog_count": len(catalog["prices"]) if catalog is not None else 0,
        "total_matches": total_matches,
        "limit": limit,
        "results": results,
    }


def _display_width(value):
    import unicodedata
    return sum(2 if unicodedata.east_asian_width(ch) in "WF" else 1 for ch in value)


def _pad(value, width):
    return value + " " * max(0, width - _display_width(value))


def _rpad(value, width):
    return " " * max(0, width - _display_width(value)) + value


def _fmt_rate(value):
    return "-" if value is None or value == "" else str(value)


def status_summary(cache_dir=None, env=None):
    """Read-only status payload for ``tokens pricing status --json``."""
    path = catalog_cache_path(cache_dir=cache_dir)
    catalog = load_catalog(cache_dir=cache_dir)
    offline = is_offline(env=env)
    if catalog is None:
        return {
            "exists": False,
            "path": path,
            "updated_at": None,
            "sources": [],
            "total_count": 0,
            "offline": offline,
        }
    return {
        "exists": True,
        "path": path,
        "updated_at": catalog["updated_at"],
        "sources": list(catalog["sources"]),
        "total_count": len(catalog["prices"]),
        "offline": offline,
    }


# ---------------------------------------------------------------------------
# CLI parsing and dispatch
# ---------------------------------------------------------------------------

def _positive_int(raw):
    import argparse
    try:
        value = int(raw)
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid positive integer: {raw!r}")
    if value < 1:
        raise argparse.ArgumentTypeError(f"must be >= 1, got {value}")
    return value


def _scrub_cli_token(raw, max_len=64):
    text = re.sub(
        r"\x1b(?:\[[0-?]*[ -/]*[@-~]?|\][^\x07\x1b]*(?:\x07|\x1b\\)?|[PX^_][^\x1b]*(?:\x1b\\)?|[@-Z\\-_])",
        "",
        str(raw),
    )
    text = re.sub(r"[\x00-\x1f\x7f-\x9f]", "", text).strip()
    if len(text) > max_len:
        text = text[:max_len] + "..."
    return repr(text)


def _make_coverage_days_type(lang):
    import argparse

    def _parse_days(raw):
        text = str(raw).strip()
        if not text or len(text) > 12 or not re.fullmatch(r"[0-9]+", text, re.ASCII):
            raise argparse.ArgumentTypeError(
                _text(lang, "cov_err_days", value=_scrub_cli_token(raw))
            )
        value = int(text)
        if value < 1 or value > 3650:
            raise argparse.ArgumentTypeError(
                _text(lang, "cov_err_days", value=_scrub_cli_token(raw))
            )
        return value

    return _parse_days


def build_parser(lang="en"):
    import argparse
    from . import sources as source_registry
    from .cli import parser_class

    text = lambda key: _help(lang, key)  # noqa: E731
    parser = parser_class(lang)(
        prog="tokens pricing",
        description=text("description"),
        epilog=text("ex_pricing"),
        add_help=False,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--lang", choices=lang_module.SUPPORTED, default=None, help=text("lang"))
    parser.add_argument("-h", "--help", action="help", help=text("help"))
    subparsers = parser.add_subparsers(dest="action", required=True, help=text("action_help"))

    p_update = subparsers.add_parser(
        "update",
        help=text("update_help"),
        description=text("update_help"),
        epilog=text("ex_update"),
        add_help=False,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_update.add_argument("--source", choices=VALID_SOURCES, default="all", help=text("source"))
    p_update.add_argument("--json", action="store_true", help=text("json"))
    p_update.add_argument("--lang", choices=lang_module.SUPPORTED, default=argparse.SUPPRESS,
                          help=text("lang"))
    p_update.add_argument("-h", "--help", action="help", help=text("help"))

    p_status = subparsers.add_parser(
        "status",
        help=text("status_help"),
        description=text("status_help"),
        epilog=text("ex_status"),
        add_help=False,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_status.add_argument("--json", action="store_true", help=text("json"))
    p_status.add_argument("--lang", choices=lang_module.SUPPORTED, default=argparse.SUPPRESS,
                          help=text("lang"))
    p_status.add_argument("-h", "--help", action="help", help=text("help"))

    p_search = subparsers.add_parser(
        "search",
        help=text("search_help"),
        description=text("search_help"),
        epilog=text("ex_search"),
        add_help=False,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_search.add_argument("query", help=text("query_help"))
    p_search.add_argument("--limit", type=_positive_int, default=DEFAULT_SEARCH_LIMIT,
                          help=text("limit"))
    p_search.add_argument("--json", action="store_true", help=text("json"))
    p_search.add_argument("--lang", choices=lang_module.SUPPORTED, default=argparse.SUPPRESS,
                          help=text("lang"))
    p_search.add_argument("-h", "--help", action="help", help=text("help"))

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

    p_override = subparsers.add_parser(
        "override",
        help=text("override_help"),
        description=text("override_help"),
        epilog=text("ex_override"),
        add_help=False,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_override.add_argument("--lang", choices=lang_module.SUPPORTED, default=argparse.SUPPRESS,
                            help=text("lang"))
    p_override.add_argument("-h", "--help", action="help", help=text("help"))
    ov_subparsers = p_override.add_subparsers(
        dest="override_action", required=True, help=text("override_action_help"),
    )

    p_ov_set = ov_subparsers.add_parser(
        "set",
        help=text("ov_set_help"),
        description=text("ov_set_help"),
        epilog=text("ex_ov_set"),
        add_help=False,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_ov_set.add_argument("model", help=text("ov_model_help"))
    p_ov_set.add_argument("--input", dest="input_rate", default=None, help=text("ov_input_help"))
    p_ov_set.add_argument("--output", dest="output_rate", default=None, help=text("ov_output_help"))
    p_ov_set.add_argument("--cache-read", dest="cache_read", default=None, help=text("ov_cache_read_help"))
    p_ov_set.add_argument("--cache-write", dest="cache_write", default=None, help=text("ov_cache_write_help"))
    p_ov_set.add_argument("--free", action="store_true", help=text("ov_free_help"))
    p_ov_set.add_argument("--json", action="store_true", help=text("json"))
    p_ov_set.add_argument("--lang", choices=lang_module.SUPPORTED, default=argparse.SUPPRESS,
                          help=text("lang"))
    p_ov_set.add_argument("-h", "--help", action="help", help=text("help"))

    p_ov_list = ov_subparsers.add_parser(
        "list",
        help=text("ov_list_help"),
        description=text("ov_list_help"),
        epilog=text("ex_ov_list"),
        add_help=False,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_ov_list.add_argument("--anonymize", action="store_true", help=text("ov_anonymize_help"))
    p_ov_list.add_argument("--json", action="store_true", help=text("json"))
    p_ov_list.add_argument("--lang", choices=lang_module.SUPPORTED, default=argparse.SUPPRESS,
                           help=text("lang"))
    p_ov_list.add_argument("-h", "--help", action="help", help=text("help"))

    p_ov_remove = ov_subparsers.add_parser(
        "remove",
        help=text("ov_remove_help"),
        description=text("ov_remove_help"),
        epilog=text("ex_ov_remove"),
        add_help=False,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_ov_remove.add_argument("model", help=text("ov_model_help"))
    p_ov_remove.add_argument("--json", action="store_true", help=text("json"))
    p_ov_remove.add_argument("--lang", choices=lang_module.SUPPORTED, default=argparse.SUPPRESS,
                             help=text("lang"))
    p_ov_remove.add_argument("-h", "--help", action="help", help=text("help"))

    p_ov_clear = ov_subparsers.add_parser(
        "clear",
        help=text("ov_clear_help"),
        description=text("ov_clear_help"),
        epilog=text("ex_ov_clear"),
        add_help=False,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_ov_clear.add_argument("--json", action="store_true", help=text("json"))
    p_ov_clear.add_argument("--lang", choices=lang_module.SUPPORTED, default=argparse.SUPPRESS,
                            help=text("lang"))
    p_ov_clear.add_argument("-h", "--help", action="help", help=text("help"))

    p_ov_diff = ov_subparsers.add_parser(
        "diff",
        help=text("ov_diff_help"),
        description=text("ov_diff_help"),
        epilog=text("ex_ov_diff"),
        add_help=False,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_ov_diff.add_argument("file", help=text("ov_diff_file_help"))
    p_ov_diff.add_argument(
        "--strategy",
        choices=("keep-existing", "prefer-incoming"),
        default="keep-existing",
        help=text("ov_diff_strategy_help"),
    )
    p_ov_diff.add_argument("--markdown", action="store_true", help=text("ov_diff_markdown_help"))
    p_ov_diff.add_argument("--json", action="store_true", help=text("json"))
    p_ov_diff.add_argument("--lang", choices=lang_module.SUPPORTED, default=argparse.SUPPRESS,
                           help=text("lang"))
    p_ov_diff.add_argument("-h", "--help", action="help", help=text("help"))

    p_coverage = subparsers.add_parser(
        "coverage",
        help=text("coverage_help"),
        description=text("coverage_help"),
        epilog=text("ex_coverage"),
        add_help=False,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_coverage.add_argument(
        "--days",
        type=_make_coverage_days_type(lang),
        default=30,
        help=text("cov_days_help"),
    )
    p_coverage.add_argument(
        "--source",
        action="append",
        choices=source_registry.NAMES,
        default=None,
        help=text("cov_source_help"),
    )
    p_coverage.add_argument("--demo", action="store_true", help=text("cov_demo_help"))
    p_coverage.add_argument("--unpriced", action="store_true", help=text("cov_unpriced_help"))
    p_coverage.add_argument("--strict", action="store_true", help=text("cov_strict_help"))
    p_coverage.add_argument("--no-cache", action="store_true", help=text("cov_no_cache_help"))
    p_coverage.add_argument("--markdown", action="store_true", help=text("cov_markdown_help"))
    p_coverage.add_argument("--json", action="store_true", help=text("json"))
    p_coverage.add_argument("--lang", choices=lang_module.SUPPORTED, default=argparse.SUPPRESS,
                            help=text("lang"))
    p_coverage.add_argument("-h", "--help", action="help", help=text("help"))

    return parser


def _strip_pricing_command(raw_argv):
    result = []
    removed = False
    i = 0
    n = len(raw_argv)
    while i < n:
        tok = raw_argv[i]
        if not removed:
            if tok == "--":
                if i + 1 < n and raw_argv[i + 1] == "pricing":
                    removed = True
                    result.extend(raw_argv[i + 2:])
                    break
                result.extend(raw_argv[i:])
                break
            if tok in _VALUE_FLAGS_BEFORE_PRICING and i + 1 < n:
                result.append(tok)
                result.append(raw_argv[i + 1])
                i += 2
                continue
            if tok == "pricing":
                removed = True
                i += 1
                continue
        result.append(tok)
        i += 1
    return result


def run_cli(argv, *, stream=None, err_stream=None):
    """Entry point for ``tokens pricing <update|status|search|clear>``."""
    from .cli import cli_error_language, cli_lang_hint

    out = sys.stdout if stream is None else stream
    err = sys.stderr if err_stream is None else err_stream
    raw = list(argv)
    parser = build_parser(cli_error_language(cli_lang_hint(raw)))
    args = parser.parse_args(_strip_pricing_command(raw))
    try:
        resolved_lang = lang_module.resolve_lang(getattr(args, "lang", None))
    except ValueError as exc:
        parser.error(str(exc))

    action = args.action
    if action == "status":
        payload = status_summary()
        if args.json:
            out.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
            return 0
        if payload["exists"]:
            out.write(_text(resolved_lang, "status_present",
                            total=payload["total_count"],
                            updated_at=payload["updated_at"]) + "\n")
            if payload["sources"]:
                out.write(_text(resolved_lang, "status_sources",
                                sources=", ".join(payload["sources"])) + "\n")
        else:
            out.write(_text(resolved_lang, "status_missing") + "\n")
        out.write(_text(resolved_lang, "status_path", path=payload["path"]) + "\n")
        if payload["offline"]:
            out.write(_text(resolved_lang, "status_offline") + "\n")
        return 0

    if action == "search":
        if not args.query.strip():
            parser.error(_text(resolved_lang, "search_empty_query"))
        try:
            payload = search_catalog(args.query, limit=args.limit)
        except ValueError as exc:
            if str(exc) == "empty_query":
                parser.error(_text(resolved_lang, "search_empty_query"))
            parser.error(_text(resolved_lang, "search_bad_limit", value=args.limit))
        if args.json:
            out.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
            return 0
        results = payload["results"]
        if not results:
            out.write(_text(resolved_lang, "search_none", query=payload["query"]) + "\n")
        else:
            out.write(_text(
                resolved_lang,
                "search_unit",
                shown=len(results),
                total=payload["total_matches"],
                query=payload["query"],
            ) + "\n")
            headers = (
                _text(resolved_lang, "search_header_model"),
                _text(resolved_lang, "search_header_source"),
                _text(resolved_lang, "search_header_vendor"),
                _text(resolved_lang, "search_header_input"),
                _text(resolved_lang, "search_header_output"),
                _text(resolved_lang, "search_header_cache_read"),
                _text(resolved_lang, "search_header_cache_write"),
                _text(resolved_lang, "search_header_thoughts"),
            )
            rows = [
                (
                    row["model"],
                    row["source"],
                    row["vendor"],
                    _fmt_rate(row["rates"]["input"]),
                    _fmt_rate(row["rates"]["output"]),
                    _fmt_rate(row["rates"]["cache_read"]),
                    _fmt_rate(row["rates"]["cache_write"]),
                    _fmt_rate(row["rates"]["thoughts"]),
                )
                for row in results
            ]
            widths = [
                max([_display_width(headers[i])] + [_display_width(r[i]) for r in rows])
                for i in range(8)
            ]
            out.write(
                f"  {_pad(headers[0], widths[0])}  {_pad(headers[1], widths[1])}  "
                f"{_pad(headers[2], widths[2])}  {_rpad(headers[3], widths[3])}  "
                f"{_rpad(headers[4], widths[4])}  {_rpad(headers[5], widths[5])}  "
                f"{_rpad(headers[6], widths[6])}  {_rpad(headers[7], widths[7])}\n"
            )
            for r in rows:
                out.write(
                    f"  {_pad(r[0], widths[0])}  {_pad(r[1], widths[1])}  "
                    f"{_pad(r[2], widths[2])}  {_rpad(r[3], widths[3])}  "
                    f"{_rpad(r[4], widths[4])}  {_rpad(r[5], widths[5])}  "
                    f"{_rpad(r[6], widths[6])}  {_rpad(r[7], widths[7])}\n"
                )
            if payload["total_matches"] > len(results):
                out.write(_text(
                    resolved_lang,
                    "search_more",
                    shown=len(results),
                    total=payload["total_matches"],
                ) + "\n")
        if not payload["cached"]:
            out.write(_text(resolved_lang, "search_hint_update") + "\n")
        return 0

    if action == "clear":
        path = catalog_cache_path()
        removed = clear_catalog()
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

    if action == "update":
        result = update_catalog(source=args.source, lang=resolved_lang)
        if args.json:
            out.write(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
            return 0 if result["ok"] else 1
        if result["ok"]:
            out.write(result["message"] + "\n")
            out.write(_text(resolved_lang, "updated_path", path=result["path"]) + "\n")
            return 0
        err.write(result["message"] + "\n")
        return 1

    if action == "override":
        return _run_override_cli(args, parser, resolved_lang, out, err_stream=err)

    if action == "coverage":
        return _run_coverage_cli(args, parser, resolved_lang, out, err_stream=err)

    parser.error(f"unknown action: {action}")


def _write_safe(stream, text):
    try:
        stream.write(text)
    except UnicodeEncodeError:
        encoding = getattr(stream, "encoding", None) or "ascii"
        safe = text.encode(encoding, errors="replace").decode(encoding, errors="replace")
        stream.write(safe)


def _write_json_safe(stream, payload):
    raw = json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    try:
        stream.write(raw)
    except UnicodeEncodeError:
        stream.write(json.dumps(payload, ensure_ascii=True, indent=2, allow_nan=False) + "\n")


def _reject_json_constant(token):
    raise ValueError(f"non-finite JSON constant: {token}")


def _read_override_diff_json(path):
    """Safely read a regular UTF-8 JSON object file (<= 1 MiB, no symlinks)."""
    try:
        if os.path.islink(path):
            return None, "ov_err_diff_symlink"
        lst = os.lstat(path)
    except FileNotFoundError:
        return None, "ov_err_diff_missing"
    except PermissionError:
        return None, "ov_err_diff_permission"
    except OSError as exc:
        if exc.errno in (errno.ENOENT, errno.ENOTDIR):
            return None, "ov_err_diff_missing"
        if exc.errno in (errno.EACCES, errno.EPERM):
            return None, "ov_err_diff_permission"
        if exc.errno == errno.ELOOP:
            return None, "ov_err_diff_symlink"
        return None, "ov_err_diff_read"

    if stat.S_ISLNK(lst.st_mode):
        return None, "ov_err_diff_symlink"
    if not stat.S_ISREG(lst.st_mode):
        return None, "ov_err_diff_not_regular"
    if lst.st_size > MAX_OVERRIDE_DIFF_BYTES:
        return None, "ov_err_diff_too_large"

    flags = (
        os.O_RDONLY
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_BINARY", 0)
        | getattr(os, "O_NONBLOCK", 0)
    )
    fd = None
    try:
        fd = os.open(path, flags)
        fst = os.fstat(fd)
        if not stat.S_ISREG(fst.st_mode):
            return None, "ov_err_diff_not_regular"
        if fst.st_size > MAX_OVERRIDE_DIFF_BYTES:
            return None, "ov_err_diff_too_large"
        chunks = []
        total = 0
        limit = MAX_OVERRIDE_DIFF_BYTES + 1
        while total < limit:
            chunk = os.read(fd, min(65536, limit - total))
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
        if total > MAX_OVERRIDE_DIFF_BYTES:
            return None, "ov_err_diff_too_large"
        raw = b"".join(chunks)
    except FileNotFoundError:
        return None, "ov_err_diff_missing"
    except IsADirectoryError:
        return None, "ov_err_diff_not_regular"
    except PermissionError:
        return None, "ov_err_diff_permission"
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            return None, "ov_err_diff_symlink"
        if exc.errno == errno.EISDIR:
            return None, "ov_err_diff_not_regular"
        if exc.errno in (errno.ENOENT, errno.ENOTDIR):
            return None, "ov_err_diff_missing"
        if exc.errno in (errno.EACCES, errno.EPERM):
            return None, "ov_err_diff_permission"
        return None, "ov_err_diff_read"
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass

    try:
        text_data = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return None, "ov_err_diff_utf8"

    try:
        parsed = json.loads(text_data, parse_constant=_reject_json_constant)
    except (ValueError, RecursionError):
        return None, "ov_err_diff_json"

    if not isinstance(parsed, dict):
        return None, "ov_err_diff_object"
    return parsed, None


def _render_override_diff_plain(diff_report, resolved_lang, *, max_rows=20):
    from . import pricing_overrides

    summary = diff_report.get("summary") or {}
    has_changes = bool(diff_report.get("changed"))
    title = _text(
        resolved_lang,
        "ov_diff_title_changed" if has_changes else "ov_diff_title_unchanged",
    )
    lines = [
        title,
        _text(
            resolved_lang,
            "ov_diff_summary",
            strategy=diff_report.get("strategy", "-"),
            base=summary.get("base_models", 0),
            merged=summary.get("merged_models", 0),
            added=summary.get("added", 0),
            updated=summary.get("updated", 0),
            unchanged=summary.get("unchanged", 0),
            conflicts=summary.get("skipped_conflicts", 0),
            rej_base=summary.get("rejected_base", 0),
            rej_inc=summary.get("rejected_incoming", 0),
        ),
    ]
    added = diff_report.get("added") or []
    updated = diff_report.get("updated") or []
    conflicts = diff_report.get("skipped_conflicts") or []
    rejected = diff_report.get("rejected") or {}
    rej_rows = [
        (_text(resolved_lang, "ov_diff_src_base"), item)
        for item in (rejected.get("base") or [])
    ] + [
        (_text(resolved_lang, "ov_diff_src_incoming"), item)
        for item in (rejected.get("incoming") or [])
    ]
    if not added and not updated and not conflicts and not rej_rows:
        lines.append(_text(resolved_lang, "ov_diff_none"))
        return "\n".join(lines) + "\n"

    def _entry_summary(entry):
        if not isinstance(entry, dict):
            return "-"
        if entry.get("free") is True:
            return "free ($0)" if resolved_lang == "en" else "免费 ($0)"
        parts = []
        for short, field in (("in", "input"), ("out", "output"), ("cr", "cache_read"), ("cw", "cache_write")):
            val = entry.get(field)
            if val is None and field in ("cache_read", "cache_write"):
                continue
            raw_rate = pricing_overrides.format_rate_str(val)
            parts.append(f"{short}=${raw_rate}" if raw_rate else f"{short}=-")
        return ", ".join(parts) if parts else "-"

    def _clean_plain_token(value):
        raw = "" if value is None else str(value)
        cleaned = pricing_overrides._rt_strip_and_redact(raw, resolved_lang, redact_paths=True)
        return cleaned[:160] or "-"

    if added:
        lines.append(_text(resolved_lang, "ov_diff_added"))
        for item in added[:max_rows]:
            lines.append(f"    + {_clean_plain_token(item.get('model'))}: {_entry_summary(item.get('after'))}")
        if len(added) > max_rows:
            lines.append(_text(resolved_lang, "ov_diff_more", count=len(added) - max_rows))
    if updated:
        lines.append(_text(resolved_lang, "ov_diff_updated"))
        for item in updated[:max_rows]:
            lines.append(
                f"    ~ {_clean_plain_token(item.get('model'))}: "
                f"{_entry_summary(item.get('before'))} -> {_entry_summary(item.get('after'))}"
            )
        if len(updated) > max_rows:
            lines.append(_text(resolved_lang, "ov_diff_more", count=len(updated) - max_rows))
    if conflicts:
        lines.append(_text(resolved_lang, "ov_diff_conflicts"))
        for item in conflicts[:max_rows]:
            lines.append(
                f"    ! {_clean_plain_token(item.get('model'))}: "
                f"{_entry_summary(item.get('existing'))} vs {_entry_summary(item.get('incoming'))}"
            )
        if len(conflicts) > max_rows:
            lines.append(_text(resolved_lang, "ov_diff_more", count=len(conflicts) - max_rows))
    if rej_rows:
        lines.append(_text(resolved_lang, "ov_diff_rejected"))
        for src_label, item in rej_rows[:max_rows]:
            model = _clean_plain_token(item.get("model") if isinstance(item, dict) else None)
            reason = _clean_plain_token(item.get("reason") if isinstance(item, dict) else "invalid_entry")
            lines.append(f"    x [{src_label}] {model}: {reason}")
        if len(rej_rows) > max_rows:
            lines.append(_text(resolved_lang, "ov_diff_more", count=len(rej_rows) - max_rows))

    return "\n".join(lines) + "\n"


def _run_override_cli(args, parser, resolved_lang, out, *, err_stream=None):
    """Dispatch ``tokens pricing override <set|list|remove|clear|diff>``."""
    from . import pricing_overrides

    err = sys.stderr if err_stream is None else err_stream
    ov_action = args.override_action
    if ov_action == "set":
        try:
            model = pricing_overrides.validate_model_id(args.model)
        except ValueError:
            parser.error(_text(resolved_lang, "ov_err_model"))
        if args.free:
            for field, raw_val in (
                ("--input", args.input_rate),
                ("--output", args.output_rate),
                ("--cache-read", args.cache_read),
                ("--cache-write", args.cache_write),
            ):
                if raw_val is not None:
                    try:
                        parsed = pricing_overrides.validate_rate(raw_val, allow_none=False)
                    except ValueError:
                        parser.error(_text(resolved_lang, "ov_err_rate", field=field))
                    if parsed != 0.0:
                        parser.error(_text(resolved_lang, "ov_err_free_conflict"))
        else:
            if args.input_rate is None or args.output_rate is None:
                parser.error(_text(resolved_lang, "ov_err_need_rates"))
            for field, raw_val, allow_none in (
                ("--input", args.input_rate, False),
                ("--output", args.output_rate, False),
                ("--cache-read", args.cache_read, True),
                ("--cache-write", args.cache_write, True),
            ):
                try:
                    pricing_overrides.validate_rate(raw_val, allow_none=allow_none)
                except ValueError:
                    parser.error(_text(resolved_lang, "ov_err_rate", field=field))
        try:
            entry, path = pricing_overrides.set_override(
                model,
                input_rate=args.input_rate,
                output_rate=args.output_rate,
                cache_read=args.cache_read,
                cache_write=args.cache_write,
                free=bool(args.free),
            )
        except ValueError as exc:
            code = str(exc)
            if code == "invalid_model_id":
                parser.error(_text(resolved_lang, "ov_err_model"))
            if code == "free_rate_conflict":
                parser.error(_text(resolved_lang, "ov_err_free_conflict"))
            if code == "need_input_output":
                parser.error(_text(resolved_lang, "ov_err_need_rates"))
            parser.error(_text(resolved_lang, "ov_err_rate", field="rate"))

        summary = (
            _text(resolved_lang, "ov_set_free")
            if entry["free"]
            else _text(
                resolved_lang,
                "ov_set_rates",
                inp=_fmt_rate(pricing_overrides.format_rate_str(entry["input"])),
                out=_fmt_rate(pricing_overrides.format_rate_str(entry["output"])),
                cr=_fmt_rate(pricing_overrides.format_rate_str(entry["cache_read"])),
                cw=_fmt_rate(pricing_overrides.format_rate_str(entry["cache_write"])),
            )
        )
        message = _text(resolved_lang, "ov_set_ok", model=entry["model"], summary=summary, path=path)
        if args.json:
            payload = {
                "ok": True,
                "action": "set",
                "override": entry,
                "path": path,
                "message": message,
            }
            out.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
            return 0
        out.write(message + "\n")
        return 0

    if ov_action == "list":
        store, warning = pricing_overrides.load_overrides_with_warning()
        path = pricing_overrides.overrides_path()
        items = [
            {"model": model, "source": pricing_overrides.OVERRIDE_CATALOG_ID, **spec}
            for model, spec in sorted(store["overrides"].items())
        ]
        if args.json:
            payload = {
                "schema": pricing_overrides.OVERRIDES_SCHEMA,
                "count": len(items),
                "updated_at": store["updated_at"],
                "overrides": items,
            }
            if not args.anonymize:
                payload["path"] = path
            if warning is not None:
                payload["warning"] = warning
            out.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
            return 0
        if warning is not None:
            out.write(_text(resolved_lang, "ov_list_corrupt", warning=warning) + "\n")
        if not items:
            out.write(_text(resolved_lang, "ov_list_empty") + "\n")
            if not args.anonymize:
                out.write(_text(resolved_lang, "ov_list_path", path=path) + "\n")
            return 0
        out.write(_text(resolved_lang, "ov_list_header", count=len(items)) + "\n")
        headers = (
            _text(resolved_lang, "search_header_model"),
            _text(resolved_lang, "ov_header_type"),
            _text(resolved_lang, "search_header_input"),
            _text(resolved_lang, "search_header_output"),
            _text(resolved_lang, "search_header_cache_read"),
            _text(resolved_lang, "search_header_cache_write"),
        )
        rows = [
            (
                item["model"],
                _text(resolved_lang, "ov_mode_free" if item["free"] else "ov_mode_custom"),
                _fmt_rate(pricing_overrides.format_rate_str(item["input"])),
                _fmt_rate(pricing_overrides.format_rate_str(item["output"])),
                _fmt_rate(pricing_overrides.format_rate_str(item["cache_read"])),
                _fmt_rate(pricing_overrides.format_rate_str(item["cache_write"])),
            )
            for item in items
        ]
        widths = [
            max([_display_width(headers[i])] + [_display_width(r[i]) for r in rows])
            for i in range(6)
        ]
        out.write(
            f"  {_pad(headers[0], widths[0])}  {_pad(headers[1], widths[1])}  "
            f"{_rpad(headers[2], widths[2])}  {_rpad(headers[3], widths[3])}  "
            f"{_rpad(headers[4], widths[4])}  {_rpad(headers[5], widths[5])}\n"
        )
        for r in rows:
            out.write(
                f"  {_pad(r[0], widths[0])}  {_pad(r[1], widths[1])}  "
                f"{_rpad(r[2], widths[2])}  {_rpad(r[3], widths[3])}  "
                f"{_rpad(r[4], widths[4])}  {_rpad(r[5], widths[5])}\n"
            )
        if not args.anonymize:
            out.write(_text(resolved_lang, "ov_list_path", path=path) + "\n")
        return 0

    if ov_action == "remove":
        try:
            model = pricing_overrides.validate_model_id(args.model)
        except ValueError:
            parser.error(_text(resolved_lang, "ov_err_model"))
        removed, path = pricing_overrides.remove_override(model)
        msg = _text(resolved_lang, "ov_removed" if removed else "ov_remove_missing", model=model)
        if args.json:
            out.write(json.dumps({
                "ok": True,
                "action": "remove",
                "model": model,
                "removed": removed,
                "path": path,
                "message": msg,
            }, ensure_ascii=False, indent=2) + "\n")
            return 0
        out.write(msg + "\n")
        return 0

    if ov_action == "clear":
        count, existed, path = pricing_overrides.clear_overrides()
        msg = (
            _text(resolved_lang, "ov_cleared", count=count, path=path)
            if existed
            else _text(resolved_lang, "ov_clear_missing", path=path)
        )
        if args.json:
            out.write(json.dumps({
                "ok": True,
                "action": "clear",
                "removed": existed,
                "removed_count": count,
                "path": path,
                "message": msg,
            }, ensure_ascii=False, indent=2) + "\n")
            return 0
        out.write(msg + "\n")
        return 0

    if ov_action == "diff":
        if args.json and args.markdown:
            parser.error(_text(resolved_lang, "ov_err_json_markdown"))
        incoming_payload, read_err_key = _read_override_diff_json(args.file)
        if read_err_key is not None:
            err_msg = _text(resolved_lang, read_err_key)
            prefix = "参数错误：" if resolved_lang == "zh" else "error: "
            _write_safe(err, f"{prefix}{err_msg}\n")
            return 1
        strategy_map = {
            "keep-existing": "keep_existing",
            "prefer-incoming": "prefer_incoming",
        }
        strategy = strategy_map[args.strategy]
        base_store, base_warning = pricing_overrides.load_overrides_with_warning()
        diff_report = pricing_overrides.diff_and_merge_overrides(
            base_store,
            incoming_payload,
            strategy=strategy,
        )
        if args.json:
            payload = dict(diff_report)
            if base_warning is not None:
                payload["base_warning"] = base_warning
            _write_json_safe(out, payload)
            return 0
        if args.markdown:
            md_card = pricing_overrides.render_override_diff_markdown(
                diff_report,
                lang=resolved_lang,
            )
            _write_safe(out, md_card)
            return 0
        if base_warning is not None:
            _write_safe(out, _text(resolved_lang, "ov_list_corrupt", warning=base_warning) + "\n")
        _write_safe(out, _render_override_diff_plain(diff_report, resolved_lang))
        return 0

    parser.error(f"unknown override action: {ov_action}")


def _run_coverage_cli(args, parser, resolved_lang, out, *, err_stream=None):
    """Dispatch ``tokens pricing coverage`` (100% offline, read-only)."""
    from . import pricing_coverage, readers

    err = sys.stderr if err_stream is None else err_stream
    if args.json and args.markdown:
        parser.error(_text(resolved_lang, "ov_err_json_markdown"))

    sources_filter = list(dict.fromkeys(args.source)) if args.source else None
    try:
        report = pricing_coverage.collect_coverage(
            sources=sources_filter,
            days=args.days,
            demo=bool(args.demo),
            unpriced_only=bool(args.unpriced),
            use_cache=not bool(args.no_cache),
        )
    except readers.CollectionIncompleteError:
        _write_safe(err, f"tokens pricing coverage: {_text(resolved_lang, 'cov_incomplete')}\n")
        return 1

    if args.json:
        _write_json_safe(out, report)
    elif args.markdown:
        _write_safe(out, pricing_coverage.render_markdown(report, lang=resolved_lang))
    else:
        _write_safe(out, pricing_coverage.render_plain(report, lang=resolved_lang))

    has_unpriced = (
        report["totals"]["unpriced_tokens"] > 0
        or report["totals"]["unpriced_model_count"] > 0
    )
    return 1 if (args.strict and has_unpriced) else 0
