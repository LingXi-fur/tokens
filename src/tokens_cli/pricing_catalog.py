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
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import gzip
import io
import json
import os
import re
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
MAX_RATE = Decimal("1000000000")
_PER_MILLION = Decimal("1000000")
_QUANT_6 = Decimal("0.000001")
RATE_RE = re.compile(r"^\d{1,12}(\.\d{1,6})?\Z")

VALID_SOURCES = ("official", "litellm", "openrouter", "all")
_OFFICIAL_LABEL = "tokens pricing.json"
_LITELLM_LABEL = "LiteLLM"
_OPENROUTER_LABEL = "OpenRouter"

_VALUE_FLAGS_BEFORE_PRICING = frozenset({
    "--since", "--until", "--days", "--weeks", "--months", "--source",
    "--output", "--timezone", "--lang", "--interval", "--port", "--format",
    "--limit", "--kind", "--theme",
})

_BUILTIN_RATE_RE = re.compile(
    r"'([^']+)'\s*:\s*\{vendor:'[^']*',"
    r"(?:date:'[^']*',)?rates:\['([^']*)','([^']*)','([^']*)','([^']*)','([^']*)'\]"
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
        "clear_help": "delete the local pricing catalog cache file",
        "source": "catalog source to fetch (default: all)",
        "json": "print machine-readable JSON",
        "lang": "output language (en or zh)",
        "help": "show this help message and exit",
        "ex_pricing": (
            "Examples:\n"
            "  tokens pricing status\n"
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
        "ex_clear": (
            "Examples:\n"
            "  tokens pricing clear\n"
            "  tokens pricing clear --json"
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
        "clear_help": "删除本地公开价目表缓存文件",
        "source": "要拉取的价目表源（默认：all）",
        "json": "输出机器可读 JSON",
        "lang": "输出语言（en 或 zh）",
        "help": "显示此帮助信息并退出",
        "ex_pricing": (
            "示例：\n"
            "  tokens pricing status\n"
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
        "ex_clear": (
            "示例：\n"
            "  tokens pricing clear\n"
            "  tokens pricing clear --json"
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


def parse_litellm_catalog(data, fallback_date=None):
    """Parse LiteLLM ``model_prices_and_context_window.json`` entries."""
    if not isinstance(data, dict):
        return {}
    date_str = _clean_text(fallback_date or "", 32)
    out = {}
    for model, spec in data.items():
        if not isinstance(model, str) or not model.strip() or model == "sample_spec":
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
    # Resolve explicit Gemini aliases only against a directly priced entry.
    # No suffix guessing, reseller fallback, alias chains or tier flattening.
    for name, spec in data.items():
        if not (isinstance(name, str) and re.fullmatch(r"gemini/gemini-[a-zA-Z0-9._-]+", name)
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
    succeeded = []
    errors = {}

    def _try_source(name):
        try:
            raw = fetch(urls[name])
            entries = parsers[name](raw, fallback_date=date_part)
            if not entries:
                errors[name] = "empty_catalog"
                return False
            parsed_by_source[name] = entries
            succeeded.append(name)
            return True
        except Exception as exc:
            errors[name] = _clean_text(type(exc).__name__, 40)
            return False

    if source == "all":
        _try_source("official")
        if not _try_source("litellm"):
            _try_source("openrouter")
    else:
        _try_source(source)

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


def builtin_reference_names():
    """Return the set of model names and aliases built into cost_core.js."""
    cached = getattr(builtin_reference_names, "_cache", None)
    if cached is not None:
        return cached
    names = set()
    try:
        path = os.path.join(
            os.path.dirname(os.path.abspath(__file__)),
            "dashboard_assets", "cost_core.js",
        )
        with open(path, "r", encoding="utf-8") as handle:
            source = handle.read()
        for match in _BUILTIN_RATE_RE.finditer(source):
            names.add(match.group(1))
        alias_block = _BUILTIN_ALIAS_BLOCK_RE.search(source)
        if alias_block:
            for match in _BUILTIN_ALIAS_RE.finditer(alias_block.group(1)):
                alias, target = match.groups()
                if target in names:
                    names.add(alias)
    except OSError:
        pass
    builtin_reference_names._cache = frozenset(names)
    return builtin_reference_names._cache


def filter_catalog_for_models(catalog, model_names, builtin_names=None):
    """Trim *catalog* down to models present in the report and absent from COST_REFERENCE.

    Returns ``None`` when no valid catalog cache exists; otherwise returns
    ``{"updated_at": ..., "prices": {...}}``.
    """
    if not isinstance(catalog, dict):
        return None
    raw_prices = catalog.get("prices")
    if not isinstance(raw_prices, dict):
        return None
    builtin = builtin_reference_names() if builtin_names is None else set(builtin_names)
    matched = {}
    for name in model_names or ():
        if not isinstance(name, str) or not name or name in builtin:
            continue
        spec = raw_prices.get(name)
        if not isinstance(spec, dict):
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
            vendor=spec.get("vendor") or "catalog",
            rates=clean_rates,
            catalog_id=spec.get("catalog") or "catalog",
            catalog_label=spec.get("catalog_label") or spec.get("catalog") or "Catalog",
            date_str=spec.get("date") or "",
            tier=spec.get("tier") or "",
        )
        if entry is not None:
            matched[name] = entry
    return {
        "updated_at": _clean_text(catalog.get("updated_at") or "", 40),
        "prices": matched,
    }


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

def build_parser(lang="en"):
    import argparse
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
    """Entry point for ``tokens pricing <update|status|clear>``."""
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

    parser.error(f"unknown action: {action}")
