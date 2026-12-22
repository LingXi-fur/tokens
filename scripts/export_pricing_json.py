#!/usr/bin/env python3
"""Export COST_REFERENCE from dashboard_assets/cost_core.js to docs/pricing.json.

Single source of truth: cost_core.js remains authoritative, and docs/pricing.json
is hosted by GitHub Pages as the static curated pricing catalog.
"""
import argparse
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
COST_CORE = SRC / "tokens_cli" / "dashboard_assets" / "cost_core.js"
DEFAULT_OUT = ROOT / "docs" / "pricing.json"

sys.path.insert(0, str(SRC))
from tokens_cli import pricing_catalog  # noqa: E402

_TOP_DATE_RE = re.compile(r"const COST_REFERENCE=\{\s*date:'([^']+)',\s*currency:'([^']+)'")
_VENDOR_BLOCK_RE = re.compile(r"vendors:\{(.*?)\n\s*\},\s*\n\s*prices:\{", re.S)
_VENDOR_ENTRY_RE = re.compile(
    r"([a-z0-9_-]+):\{label:'([^']*)',date:'([^']*)',url:'([^']*)'\}"
)
_PRICES_BLOCK_RE = re.compile(r"prices:\{(.*?)\n\s*\}\s*\n\};", re.S)
_PRICE_ENTRY_RE = re.compile(
    r"'([^']+)'\s*:\s*\{vendor:'([^']*)',"
    r"(?:date:'([^']*)',)?rates:\['([^']*)','([^']*)','([^']*)','([^']*)','([^']*)'\]"
    r"(?:,tier:'([^']*)')?\}"
)


def extract_pricing_json(cost_core_text):
    top = _TOP_DATE_RE.search(cost_core_text)
    if not top:
        raise ValueError("Could not find COST_REFERENCE header in cost_core.js")
    default_date, currency = top.groups()

    vblock = _VENDOR_BLOCK_RE.search(cost_core_text)
    if not vblock:
        raise ValueError("Could not find COST_REFERENCE.vendors in cost_core.js")
    vendors = {}
    for match in _VENDOR_ENTRY_RE.finditer(vblock.group(1)):
        key, label, vdate, url = match.groups()
        vendors[key] = {"label": label, "date": vdate, "url": url}

    pblock = _PRICES_BLOCK_RE.search(cost_core_text)
    if not pblock:
        raise ValueError("Could not find COST_REFERENCE.prices in cost_core.js")
    prices = {}
    for match in _PRICE_ENTRY_RE.finditer(pblock.group(1)):
        model, vendor, mdate, r0, r1, r2, r3, r4, tier = match.groups()
        rates = []
        for raw in (r0, r1, r2, r3, r4):
            clean = pricing_catalog.validate_rate(raw)
            if clean is None:
                raise ValueError(f"Invalid rate {raw!r} for model {model!r}")
            rates.append(clean)
        vendor_date = vendors.get(vendor, {}).get("date", default_date)
        prices[model] = {
            "vendor": vendor,
            "date": mdate or vendor_date,
            "rates": rates,
            "tier": tier or "",
        }
    if not prices:
        raise ValueError("No prices parsed from COST_REFERENCE.prices")
    return {
        "schema": pricing_catalog.CATALOG_SCHEMA,
        "date": default_date,
        "currency": currency,
        "vendors": dict(sorted(vendors.items())),
        "prices": dict(sorted(prices.items())),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUT, help="Output JSON path")
    args = parser.parse_args(argv)
    source = COST_CORE.read_text(encoding="utf-8")
    payload = extract_pricing_json(source)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    args.output.write_text(text, encoding="utf-8", newline="\n")
    print(f"{args.output} ({len(payload['prices'])} models)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
