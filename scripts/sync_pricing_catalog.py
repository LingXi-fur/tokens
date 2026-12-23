#!/usr/bin/env python3
"""Offline validator and LiteLLM sync tool for ``docs/pricing.json`` (stdlib only).

Safety guarantees:
- ``--check`` is strictly offline and read-only.
- ``--sync-from <path>`` reads a local JSON file with zero network access.
- Outbound HTTPS happens ONLY when ``--fetch`` is explicitly passed, using a
  static HTTPS URL with zero query parameters, fragments, cookies, or headers
  containing user data.
- ``--dry-run`` is the default when syncing; ``docs/pricing.json`` is only
  modified when ``--write`` is passed explicitly.
- ``date`` is only bumped when catalog entries actually change (idempotent).
"""
from __future__ import annotations

import argparse
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import json
import os
from pathlib import Path
import re
import sys
import tempfile
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple
import urllib.request
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CATALOG_PATH = ROOT / "docs" / "pricing.json"
DEFAULT_LITELLM_URL = (
    "https://raw.githubusercontent.com/BerriAI/litellm/main/"
    "model_prices_and_context_window.json"
)
CATALOG_SCHEMA = 1
FETCH_TIMEOUT_SECONDS = 15
MAX_RESPONSE_BYTES = 24 * 1024 * 1024
MAX_RATE = Decimal("1000000000")
_PER_MILLION = Decimal("1000000")
_QUANT_6 = Decimal("0.000001")

RATE_RE = re.compile(r"^\d{1,12}(\.\d{1,6})?\Z")
VENDOR_KEY_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*\Z")
ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}\Z")
MODEL_KEY_RE = re.compile(r"^[a-z0-9][a-z0-9._:/-]*\Z")
CONTROL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f]")

ALLOWED_LITELLM_MODES = frozenset({"chat", "completion", "responses"})

# Curated first-party AI coding model families (normalized lowercase keys).
_FAMILY_PATTERNS = (
    re.compile(r"^claude-"),
    re.compile(r"^gpt-"),
    re.compile(r"^o1(?:$|-|\.)"),
    re.compile(r"^o3(?:$|-|\.)"),
    re.compile(r"^o4(?:$|-|\.)"),
    re.compile(r"^codex-"),
    re.compile(r"^gemini-"),
    re.compile(r"^deepseek-"),
    re.compile(r"^qwen"),
    re.compile(r"^kimi-"),
    re.compile(r"^glm-"),
    re.compile(r"^grok-"),
    re.compile(r"^mistral-"),
    re.compile(r"^codestral"),
)

_NON_CHAT_NAME_RE = re.compile(
    r"(?:embed|embedding|whisper|tts|dall-e|imagen|veo|sora|"
    r"moderation|rerank|realtime|audio|transcribe|image|video|speech|ocr|"
    r"guard|batch|ft:|fine-tune)",
    re.IGNORECASE,
)

# Map LiteLLM provider names -> curated docs/pricing.json vendor IDs.
_VENDOR_MAP: Dict[str, str] = {
    "anthropic": "anthropic",
    "openai": "openai",
    "vertex_ai-language-models": "google",
    "gemini": "google",
    "google": "google",
    "deepseek": "deepseek",
    "moonshot": "moonshot",
    "kimi": "moonshot",
    "zai": "zai",
    "zhipu": "zai",
    "zhipuai": "zai",
    "stepfun": "stepfun",
    "xai": "xai",
    "mistral": "mistral",
    "dashscope": "alibaba",
    "alibaba": "alibaba",
    "qwen": "alibaba",
}

# Only used if a newly imported curated model needs a vendor entry not yet present.
_DEFAULT_VENDORS: Dict[str, Dict[str, str]] = {
    "anthropic": {
        "label": "Anthropic",
        "url": "https://platform.claude.com/docs/en/about-claude/pricing",
    },
    "openai": {
        "label": "OpenAI",
        "url": "https://developers.openai.com/api/docs/pricing",
    },
    "google": {
        "label": "Google",
        "url": "https://aistudio.google.com/docs/pricing",
    },
    "deepseek": {
        "label": "DeepSeek",
        "url": "https://api-docs.deepseek.com/quick_start/pricing",
    },
    "moonshot": {
        "label": "Moonshot AI",
        "url": "https://platform.kimi.ai/docs/pricing",
    },
    "zai": {
        "label": "Z.ai",
        "url": "https://docs.z.ai/guides/overview/pricing",
    },
    "stepfun": {
        "label": "StepFun",
        "url": "https://platform.stepfun.ai/docs/en/guides/pricing/details",
    },
    "xai": {
        "label": "xAI",
        "url": "https://docs.x.ai/docs/models",
    },
    "mistral": {
        "label": "Mistral AI",
        "url": "https://docs.mistral.ai/getting-started/models/models_overview/",
    },
    "alibaba": {
        "label": "Alibaba Qwen",
        "url": "https://www.alibabacloud.com/help/en/model-studio/getting-started/models",
    },
}

_MODEL_PREFIX_VENDOR: Tuple[Tuple[str, str], ...] = (
    ("claude-", "anthropic"),
    ("gpt-", "openai"),
    ("o1", "openai"),
    ("o3", "openai"),
    ("o4", "openai"),
    ("codex-", "openai"),
    ("gemini-", "google"),
    ("deepseek-", "deepseek"),
    ("kimi-", "moonshot"),
    ("glm-", "zai"),
    ("grok-", "xai"),
    ("mistral-", "mistral"),
    ("codestral", "mistral"),
    ("qwen", "alibaba"),
)

_SLOT_NAMES = ("input", "output", "cache_read", "cache_write", "reasoning")


def _today_iso(as_of: Optional[str] = None) -> str:
    if as_of:
        if not is_valid_iso_date_or_timestamp(as_of):
            raise ValueError(f"invalid --as-of date: {as_of!r}")
        return as_of[:10]
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def is_valid_iso_date_or_timestamp(value: Any) -> bool:
    if not isinstance(value, str) or not value or value != value.strip():
        return False
    if ISO_DATE_RE.match(value):
        try:
            date.fromisoformat(value)
        except ValueError:
            return False
        return True
    candidate = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        datetime.fromisoformat(candidate)
    except ValueError:
        return False
    return True


def _validate_https_static_url(url: str) -> str:
    if not isinstance(url, str) or not url.strip():
        raise ValueError("URL must be a non-empty HTTPS string")
    clean = url.strip()
    parts = urlsplit(clean)
    if parts.scheme != "https" or not parts.netloc:
        raise ValueError(f"HTTPS URL required: {clean!r}")
    if parts.query or parts.fragment:
        raise ValueError(f"URL query/fragment forbidden: {clean!r}")
    return clean


class _HttpsOnlyRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _validate_https_static_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch_json_https(
    url: str,
    timeout: int = FETCH_TIMEOUT_SECONDS,
    max_bytes: int = MAX_RESPONSE_BYTES,
) -> Any:
    clean_url = _validate_https_static_url(url)
    request = urllib.request.Request(
        clean_url,
        headers={
            "Accept": "application/json",
            "User-Agent": "tokens-pricing-sync",
        },
        method="GET",
    )
    opener = urllib.request.build_opener(_HttpsOnlyRedirectHandler())
    with opener.open(request, timeout=timeout) as response:
        status = getattr(response, "status", None)
        if status is None:
            status = response.getcode()
        if status != 200:
            raise ValueError(f"unexpected HTTP status: {status}")
        chunks: List[bytes] = []
        total = 0
        while True:
            chunk = response.read(min(65536, max_bytes - total + 1))
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise ValueError("response exceeds maximum allowed size")
            chunks.append(chunk)
    return _load_json_strict(b"".join(chunks).decode("utf-8"))


def _load_json_strict(raw_text: str) -> Any:
    """Parse JSON rejecting NaN/Infinity constants and duplicate object keys."""

    def _reject_constant(token: str) -> Any:
        raise ValueError(f"non-standard JSON constant forbidden: {token}")

    def _reject_dupes(pairs: List[Tuple[str, Any]]) -> Dict[str, Any]:
        obj: Dict[str, Any] = {}
        for key, value in pairs:
            if key in obj:
                raise ValueError(f"duplicate JSON key: {key!r}")
            obj[key] = value
        return obj

    return json.loads(
        raw_text,
        parse_constant=_reject_constant,
        object_pairs_hook=_reject_dupes,
    )


def _validate_rate_string(value: Any, allow_empty: bool = True) -> Optional[str]:
    """Validate a per-1M USD rate string in docs/pricing.json."""
    if isinstance(value, bool) or not isinstance(value, str):
        return None
    if value == "":
        return "" if allow_empty else None
    if value != value.strip() or not RATE_RE.match(value):
        return None
    try:
        dec = Decimal(value)
    except InvalidOperation:
        return None
    if not dec.is_finite() or dec < 0 or dec > MAX_RATE:
        return None
    return value


def _rate_decimal(value: str) -> Optional[Decimal]:
    if value == "":
        return None
    return Decimal(value)


def _format_decimal_rate(dec: Decimal) -> str:
    quantized = dec.quantize(_QUANT_6, rounding=ROUND_HALF_UP)
    formatted = format(quantized, "f")
    if "." in formatted:
        formatted = formatted.rstrip("0").rstrip(".")
    return formatted or "0"


def _per_token_to_per_million(value: Any) -> Optional[str]:
    """Convert LiteLLM per-token rate to per-1M USD decimal string."""
    if value is None or value == "":
        return ""
    if isinstance(value, bool) or not isinstance(value, (int, float, str, Decimal)):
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
    formatted = _format_decimal_rate(quantized)
    return _validate_rate_string(formatted, allow_empty=False)


def _rates_equal(left: Sequence[str], right: Sequence[str]) -> bool:
    if len(left) != len(right):
        return False
    for a, b in zip(left, right):
        da = _rate_decimal(a)
        db = _rate_decimal(b)
        if da != db:
            return False
    return True


def is_curated_model_key(model_key: str) -> bool:
    if not model_key or model_key != model_key.strip() or model_key != model_key.lower():
        return False
    if _NON_CHAT_NAME_RE.search(model_key):
        return False
    # Exclude provider-prefixed LiteLLM duplicates like "bedrock/anthropic.claude-...".
    if "/" in model_key:
        return False
    return any(pattern.search(model_key) for pattern in _FAMILY_PATTERNS)


def _infer_vendor(model_key: str, raw_provider: Any) -> Optional[str]:
    if isinstance(raw_provider, str):
        provider_key = raw_provider.strip().lower()
        if provider_key in _VENDOR_MAP:
            return _VENDOR_MAP[provider_key]
    for prefix, vendor in _MODEL_PREFIX_VENDOR:
        if model_key.startswith(prefix):
            return vendor
    return None


def validate_catalog(data: Any, raw_text: Optional[str] = None) -> List[str]:
    """Validate a ``docs/pricing.json`` payload; return list of violation strings."""
    errors: List[str] = []
    if raw_text is not None and "/Users/" in raw_text:
        errors.append("catalog contains forbidden local path substring '/Users/'")
    if not isinstance(data, dict):
        return errors + ["top-level value must be a JSON object"]

    required_top = ("schema", "date", "currency", "vendors", "prices")
    for key in required_top:
        if key not in data:
            errors.append(f"missing required top-level key: {key!r}")

    schema = data.get("schema")
    if isinstance(schema, bool) or schema != CATALOG_SCHEMA:
        errors.append(f"schema must be integer {CATALOG_SCHEMA}, got {schema!r}")

    top_date = data.get("date")
    if not is_valid_iso_date_or_timestamp(top_date):
        errors.append(f"date must be valid ISO date/timestamp, got {top_date!r}")

    currency = data.get("currency")
    if not isinstance(currency, str) or currency != "USD":
        errors.append(f"currency must be 'USD', got {currency!r}")

    vendors = data.get("vendors")
    valid_vendor_ids: set[str] = set()
    if not isinstance(vendors, dict) or not vendors:
        errors.append("vendors must be a non-empty object")
    else:
        for vid, vspec in vendors.items():
            if not isinstance(vid, str) or not VENDOR_KEY_RE.match(vid):
                errors.append(f"vendors.{vid!r}: invalid vendor key")
                continue
            valid_vendor_ids.add(vid)
            if not isinstance(vspec, dict):
                errors.append(f"vendors.{vid}: must be an object")
                continue
            label = vspec.get("label")
            if not isinstance(label, str) or not label.strip():
                errors.append(f"vendors.{vid}.label: must be a non-empty string")
            vdate = vspec.get("date")
            if not is_valid_iso_date_or_timestamp(vdate):
                errors.append(f"vendors.{vid}.date: invalid ISO date/timestamp {vdate!r}")
            vurl = vspec.get("url")
            try:
                _validate_https_static_url(vurl)
            except ValueError as exc:
                errors.append(f"vendors.{vid}.url: {exc}")

    prices = data.get("prices")
    if not isinstance(prices, dict) or not prices:
        errors.append("prices must be a non-empty object")
        return errors

    seen_normalized: Dict[str, str] = {}
    for model, spec in prices.items():
        if not isinstance(model, str) or not model:
            errors.append(f"prices.{model!r}: model key must be a non-empty string")
            continue
        if model != model.strip():
            errors.append(f"prices.{model!r}: model key has leading/trailing whitespace")
        if model != model.lower():
            errors.append(f"prices.{model!r}: model key must be lowercase")
        if CONTROL_CHAR_RE.search(model):
            errors.append(f"prices.{model!r}: model key contains control characters")
        elif not MODEL_KEY_RE.match(model):
            errors.append(f"prices.{model!r}: model key contains invalid characters")

        norm = model.strip().lower()
        if norm in seen_normalized:
            errors.append(
                f"prices.{model!r}: duplicate normalized model key (conflicts with {seen_normalized[norm]!r})"
            )
        else:
            seen_normalized[norm] = model

        if not isinstance(spec, dict):
            errors.append(f"prices.{model}: entry must be an object")
            continue

        vendor = spec.get("vendor")
        if not isinstance(vendor, str) or not vendor.strip():
            errors.append(f"prices.{model}.vendor: must be a non-empty string")
        elif valid_vendor_ids and vendor not in valid_vendor_ids:
            errors.append(f"prices.{model}.vendor: unknown vendor {vendor!r}")

        mdate = spec.get("date")
        if not is_valid_iso_date_or_timestamp(mdate):
            errors.append(f"prices.{model}.date: invalid ISO date/timestamp {mdate!r}")

        raw_rates = spec.get("rates")
        if not isinstance(raw_rates, list) or len(raw_rates) != 5:
            errors.append(f"prices.{model}.rates: must be a 5-element array")
        else:
            clean_rates: List[Optional[str]] = []
            for idx, val in enumerate(raw_rates):
                slot = _SLOT_NAMES[idx]
                parsed = _validate_rate_string(val, allow_empty=True)
                if parsed is None:
                    errors.append(
                        f"prices.{model}.rates[{idx}] ({slot}): invalid rate {val!r}"
                    )
                clean_rates.append(parsed)
            if (
                len(clean_rates) == 5
                and clean_rates[0] == ""
                and clean_rates[1] == ""
            ):
                errors.append(
                    f"prices.{model}.rates: at least one of input/output must be specified"
                )

        if "tier" in spec and not isinstance(spec["tier"], str):
            errors.append(f"prices.{model}.tier: must be a string")

    return errors


def check_catalog_file(path: Path) -> List[str]:
    try:
        raw_text = path.read_text(encoding="utf-8")
    except OSError as exc:
        return [f"cannot read {path}: {exc}"]
    try:
        data = _load_json_strict(raw_text)
    except ValueError as exc:
        return [f"invalid JSON in {path}: {exc}"]
    return validate_catalog(data, raw_text=raw_text)


def parse_litellm_candidates(
    raw_data: Any,
    *,
    as_of: str,
) -> Tuple[Dict[str, Dict[str, Any]], int]:
    """Parse curated coding model candidates from LiteLLM pricing JSON.

    Returns ``(candidates_by_model_key, skipped_count)``.
    """
    if not isinstance(raw_data, dict):
        raise ValueError("LiteLLM payload must be a JSON object")

    candidates: Dict[str, Dict[str, Any]] = {}
    skipped = 0
    for raw_key, spec in raw_data.items():
        if raw_key == "sample_spec" or not isinstance(raw_key, str) or not isinstance(spec, dict):
            skipped += 1
            continue
        model_key = raw_key.strip().lower()
        if not MODEL_KEY_RE.match(model_key) or not is_curated_model_key(model_key):
            skipped += 1
            continue

        mode = spec.get("mode")
        if mode is not None and str(mode).strip().lower() not in ALLOWED_LITELLM_MODES:
            skipped += 1
            continue

        raw_slots = (
            spec.get("input_cost_per_token"),
            spec.get("output_cost_per_token"),
            spec.get("cache_read_input_token_cost"),
            spec.get("cache_creation_input_token_cost"),
            spec.get("output_cost_per_reasoning_token"),
        )
        rates: List[str] = []
        valid = True
        for val in raw_slots:
            parsed = _per_token_to_per_million(val)
            if parsed is None:
                valid = False
                break
            rates.append(parsed)
        if not valid:
            skipped += 1
            continue

        # Require at least one non-empty input/output rate and reject zero-both rows.
        in_dec = _rate_decimal(rates[0])
        out_dec = _rate_decimal(rates[1])
        if in_dec is None and out_dec is None:
            skipped += 1
            continue
        if (in_dec or Decimal("0")) == 0 and (out_dec or Decimal("0")) == 0:
            skipped += 1
            continue

        vendor = _infer_vendor(model_key, spec.get("litellm_provider"))
        if vendor is None:
            skipped += 1
            continue

        if model_key in candidates:
            # Prefer deterministic first match after sorting; skip duplicates.
            skipped += 1
            continue

        candidates[model_key] = {
            "vendor": vendor,
            "date": as_of,
            "rates": rates,
            "tier": "Catalog rate (LiteLLM)",
        }

    return dict(sorted(candidates.items())), skipped


def sync_catalog_data(
    existing: Dict[str, Any],
    litellm_raw: Any,
    *,
    as_of: str,
    update_existing: bool = False,
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Merge LiteLLM candidates into an existing ``docs/pricing.json`` object."""
    baseline_errors = validate_catalog(existing)
    if baseline_errors:
        raise ValueError("existing catalog is invalid: " + "; ".join(baseline_errors))

    candidates, skipped = parse_litellm_candidates(litellm_raw, as_of=as_of)

    vendors = {
        k: dict(v) for k, v in sorted(existing["vendors"].items())
    }
    prices = {
        k: dict(v, rates=list(v["rates"]))
        for k, v in sorted(existing["prices"].items())
    }

    added: List[Dict[str, Any]] = []
    updated: List[Dict[str, Any]] = []
    unchanged = 0

    for model_key, candidate in candidates.items():
        vendor = candidate["vendor"]
        if model_key not in prices:
            if vendor not in vendors:
                meta = _DEFAULT_VENDORS.get(vendor)
                if not meta:
                    skipped += 1
                    continue
                vendors[vendor] = {
                    "label": meta["label"],
                    "date": as_of,
                    "url": meta["url"],
                }
            prices[model_key] = candidate
            added.append({
                "model": model_key,
                "vendor": vendor,
                "rates": list(candidate["rates"]),
            })
            continue

        current = prices[model_key]
        if update_existing and not _rates_equal(current["rates"], candidate["rates"]):
            old_rates = list(current["rates"])
            updated_entry = dict(current)
            updated_entry["date"] = as_of
            updated_entry["rates"] = list(candidate["rates"])
            if not updated_entry.get("tier"):
                updated_entry["tier"] = candidate["tier"]
            prices[model_key] = updated_entry
            if current["vendor"] in vendors:
                vendors[current["vendor"]]["date"] = as_of
            updated.append({
                "model": model_key,
                "vendor": current["vendor"],
                "old_rates": old_rates,
                "new_rates": list(candidate["rates"]),
            })
        else:
            unchanged += 1

    changed = bool(added or updated)
    result = {
        "schema": CATALOG_SCHEMA,
        "date": as_of if changed else existing["date"],
        "currency": existing["currency"],
        "vendors": dict(sorted(vendors.items())),
        "prices": dict(sorted(prices.items())),
    }

    final_errors = validate_catalog(result)
    if final_errors:
        raise ValueError("merged catalog failed validation: " + "; ".join(final_errors))

    summary = {
        "changed": changed,
        "date": result["date"],
        "as_of": as_of,
        "total_models": len(result["prices"]),
        "added": added,
        "updated": updated,
        "unchanged": unchanged,
        "skipped": skipped,
        "update_existing": update_existing,
    }
    return result, summary


def render_summary_markdown(summary: Dict[str, Any]) -> str:
    added = summary["added"]
    updated = summary["updated"]
    lines = [
        "## Pricing catalog refresh summary",
        "",
        f"- Date: `{summary['date']}`",
        f"- Mode: `{'update-existing' if summary['update_existing'] else 'add-missing-only'}`",
        f"- Added: **{len(added)}**",
        f"- Updated: **{len(updated)}**",
        f"- Unchanged existing: {summary['unchanged']}",
        f"- Skipped upstream entries: {summary['skipped']}",
        f"- Total curated models: {summary['total_models']}",
        "",
    ]
    if added:
        lines.extend([
            "### Added models",
            "",
            "| Model | Vendor | Input | Output | Cache Read | Cache Write | Reasoning |",
            "|---|---|---:|---:|---:|---:|---:|",
        ])
        for item in added:
            r = [v if v != "" else "—" for v in item["rates"]]
            lines.append(
                f"| `{item['model']}` | `{item['vendor']}` | {r[0]} | {r[1]} | {r[2]} | {r[3]} | {r[4]} |"
            )
        lines.append("")
    if updated:
        lines.extend([
            "### Updated models",
            "",
            "| Model | Old (in/out/cr/cw/rs) | New (in/out/cr/cw/rs) |",
            "|---|---|---|",
        ])
        for item in updated:
            old_s = " / ".join(v if v != "" else "—" for v in item["old_rates"])
            new_s = " / ".join(v if v != "" else "—" for v in item["new_rates"])
            lines.append(f"| `{item['model']}` | {old_s} | {new_s} |")
        lines.append("")
    if not added and not updated:
        lines.append("No catalog changes detected.")
        lines.append("")
    else:
        lines.extend([
            "> Note: When merging new models or rate updates into `docs/pricing.json`,",
            "> keep `src/tokens_cli/dashboard_assets/cost_core.js` (`COST_REFERENCE`) in sync",
            "> so `tests.test_pricing_catalog.test_docs_pricing_json_matches_builtin_cost_reference` stays green.",
            "",
        ])
    return "\n".join(lines)


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".pricing-sync-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Validate docs/pricing.json offline or sync curated coding models from LiteLLM."
    )
    parser.add_argument(
        "--check",
        nargs="?",
        const=str(DEFAULT_CATALOG_PATH),
        metavar="PATH",
        help="validate a pricing.json file offline (default: docs/pricing.json)",
    )
    parser.add_argument(
        "--catalog",
        type=Path,
        default=DEFAULT_CATALOG_PATH,
        help="target catalog path for sync operations (default: docs/pricing.json)",
    )
    sync_group = parser.add_mutually_exclusive_group()
    sync_group.add_argument(
        "--sync-from",
        metavar="PATH",
        help="sync from a local LiteLLM JSON file (offline, zero network)",
    )
    sync_group.add_argument(
        "--fetch",
        action="store_true",
        help="explicitly fetch LiteLLM pricing JSON over HTTPS",
    )
    parser.add_argument(
        "--url",
        default=DEFAULT_LITELLM_URL,
        help="HTTPS source URL used with --fetch (default: LiteLLM model_prices_and_context_window.json)",
    )
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument(
        "--add-missing-only",
        action="store_true",
        default=True,
        help="preserve existing curated entries and only add missing models (default)",
    )
    mode_group.add_argument(
        "--update-existing",
        action="store_true",
        help="also update rates for existing models when upstream rates differ",
    )
    write_group = parser.add_mutually_exclusive_group()
    write_group.add_argument(
        "--dry-run",
        action="store_true",
        help="show summary without writing changes (default)",
    )
    write_group.add_argument(
        "--write",
        action="store_true",
        help="write merged catalog atomically when changes are present",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="optional output path when using --write (defaults to --catalog)",
    )
    parser.add_argument(
        "--summary-md",
        type=Path,
        default=None,
        help="optional path to write a Markdown summary of changes",
    )
    parser.add_argument(
        "--as-of",
        default=None,
        metavar="YYYY-MM-DD",
        help="override date stamp applied when entries change (default: today UTC)",
    )
    return parser


def main(
    argv: Optional[Sequence[str]] = None,
    *,
    fetcher: Callable[[str], Any] = fetch_json_https,
) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.check is None and args.sync_from is None and not args.fetch:
        parser.error("specify --check, --sync-from <path>, or --fetch")

    if args.check is not None:
        check_path = Path(args.check)
        errors = check_catalog_file(check_path)
        if errors:
            for err in errors:
                print(f"error: {err}", file=sys.stderr)
            print(
                f"FAILED: {check_path} has {len(errors)} validation error(s)",
                file=sys.stderr,
            )
            return 1
        data = _load_json_strict(check_path.read_text(encoding="utf-8"))
        print(
            f"OK: {check_path} valid "
            f"(schema={data['schema']}, date={data['date']}, "
            f"vendors={len(data['vendors'])}, models={len(data['prices'])})"
        )
        if args.sync_from is None and not args.fetch:
            return 0

    try:
        as_of = _today_iso(args.as_of)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    catalog_path: Path = args.catalog
    if args.summary_md is not None:
        protected = (catalog_path, args.sync_from, args.output, args.check)
        try:
            summary_path = args.summary_md.resolve()
            for item in protected:
                if item is None:
                    continue
                other = Path(item).resolve()
                if summary_path == other or (
                    summary_path.exists() and other.exists() and summary_path.samefile(other)
                ):
                    print("error: --summary-md must use a separate path", file=sys.stderr)
                    return 1
        except (OSError, RuntimeError) as exc:
            print(f"error: cannot resolve summary path: {exc}", file=sys.stderr)
            return 1
    skip_target_check = False
    if args.check is not None:
        try:
            cp = Path(args.check).resolve()
            tp = catalog_path.resolve()
            skip_target_check = cp == tp or (
                cp.exists() and tp.exists() and cp.samefile(tp)
            )
        except (OSError, RuntimeError):
            skip_target_check = False
    if not skip_target_check:
        target_errors = check_catalog_file(catalog_path)
        if target_errors:
            for err in target_errors:
                print(f"error: {err}", file=sys.stderr)
            print(
                f"FAILED: {catalog_path} has {len(target_errors)} validation error(s)",
                file=sys.stderr,
            )
            return 1

    try:
        existing_raw = catalog_path.read_text(encoding="utf-8")
        existing = _load_json_strict(existing_raw)
    except (OSError, ValueError) as exc:
        print(f"error: cannot load catalog {catalog_path}: {exc}", file=sys.stderr)
        return 1

    try:
        if args.sync_from is not None:
            source_path = Path(args.sync_from)
            litellm_raw = _load_json_strict(source_path.read_text(encoding="utf-8"))
        else:
            litellm_raw = fetcher(args.url)
    except (OSError, ValueError) as exc:
        print(f"error: cannot load LiteLLM source: {exc}", file=sys.stderr)
        return 1

    try:
        merged, summary = sync_catalog_data(
            existing,
            litellm_raw,
            as_of=as_of,
            update_existing=bool(args.update_existing),
        )
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    summary_md = render_summary_markdown(summary)
    if args.summary_md is not None:
        _atomic_write_text(args.summary_md, summary_md)

    if args.write and summary["changed"]:
        dest = args.output if args.output is not None else catalog_path
        rendered = json.dumps(merged, ensure_ascii=False, indent=2) + "\n"
        _atomic_write_text(dest, rendered)
        print(
            f"UPDATED: {dest} "
            f"(+{len(summary['added'])} added, ~{len(summary['updated'])} updated, "
            f"date={summary['date']})"
        )
    elif args.write:
        print(f"UNCHANGED: {catalog_path} (no diff; date={summary['date']})")
    else:
        print(
            f"DRY-RUN: +{len(summary['added'])} added, ~{len(summary['updated'])} updated, "
            f"{summary['unchanged']} unchanged, {summary['skipped']} skipped"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
