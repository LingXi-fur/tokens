"""Pure finding extraction for aggregated usage diffs."""

from __future__ import annotations

from decimal import Decimal
import math
import re
from typing import Any, Dict, List, Optional

_SAFE_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._+-]{0,63}")


def _finite(val: Any) -> Optional[float]:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return None
    fval = float(val)
    return fval if math.isfinite(fval) else None


def _count(val: Any) -> int:
    if type(val) is int:
        return max(0, val)
    num = _finite(val)
    return int(num) if num is not None and num > 0 else 0


def _sub(mapping: Dict[str, Any], key: str) -> Dict[str, Any]:
    val = mapping.get(key)
    return val if isinstance(val, dict) else {}


def _safe_name(row: Dict[str, Any], id_key: str, alias: str, anon: bool) -> str:
    if anon:
        return alias
    raw = row.get("label")
    raw = row.get(id_key) if raw is None or raw == "" else raw
    if not isinstance(raw, str) or ".." in raw or raw != raw.strip() or not _SAFE_ID_RE.fullmatch(raw):
        return alias
    return raw


def _top_increase(rows: Any, id_key: str, code: str, alias: str, anon: bool) -> Optional[Dict[str, Any]]:
    if not isinstance(rows, list):
        return None
    best: Optional[tuple] = None
    for row in rows:
        if not isinstance(row, dict):
            continue
        if _finite(row.get("current_unpriced_tokens", 0)) != 0.0 or _finite(row.get("previous_unpriced_tokens", 0)) != 0.0:
            continue
        delta = _finite(row.get("delta_cost_usd"))
        if delta is None or delta <= 0.0:
            continue
        cand = (-delta, str(row.get(id_key) or ""), row, delta)
        if best is None or cand[:2] < best[:2]:
            best = cand
    return None if best is None else {"code": code, "name": _safe_name(best[2], id_key, alias, anon), "usd": best[3]}


def findings_for(diff: Dict[str, Any], anonymize: bool = False) -> List[Dict[str, Any]]:
    """Return structured, sanitized findings for an aggregated diff payload."""
    findings: List[Dict[str, Any]] = []
    if not isinstance(diff, dict):
        return findings
    metrics = _sub(diff, "metrics")
    anon = bool(anonymize) or bool(diff.get("anonymized"))
    unpriced = _sub(metrics, "unpriced_tokens")
    cur_u, prev_u = _count(unpriced.get("current")), _count(unpriced.get("previous"))
    if cur_u > 0 or prev_u > 0:
        findings.append({"code": "unpriced", "current": cur_u, "previous": prev_u})
    reqs = _sub(metrics, "requests")
    cur_r, prev_r = _count(reqs.get("current")), _count(reqs.get("previous"))
    if cur_r == 0 or prev_r == 0:
        findings.append({"code": "insufficient_data"})
        return findings
    for rows_key, id_key, code, alias in (("sources", "source", "source_increase", "Tool"), ("models", "model", "model_increase", "Model")):
        item = _top_increase(diff.get(rows_key), id_key, code, alias, anon)
        if item is not None:
            findings.append(item)
    findings.sort(key=lambda item: -item.get("usd", float("inf")))
    hit = _sub(metrics, "cache_hit_rate")
    cur_h, prev_h = _finite(hit.get("current")), _finite(hit.get("previous"))
    if cur_r >= 10 and prev_r >= 10 and cur_h is not None and prev_h is not None and 0.0 <= cur_h <= 1.0 and 0.0 <= prev_h <= 1.0:
        drop_pp = (Decimal(str(prev_h)) - Decimal(str(cur_h))) * Decimal(100)
        if drop_pp >= Decimal(15):
            findings.append({"code": "cache_drop", "points": float(round(drop_pp, 4))})
    return findings
