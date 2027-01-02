"""Pure finding extraction and efficiency diagnostics for aggregated usage diffs."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import math
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple


def __getattr__(name: str) -> Any:
    if name == "hashlib":
        import hashlib as _mod

        globals()[name] = _mod
        return _mod
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

_SAFE_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._+-]{0,63}")
_SAFE_MODEL_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._+-]{0,63}(?:/[A-Za-z0-9][A-Za-z0-9 ._+-]{0,63})?")
_ISO_TS_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2}[Tt ]\d{2}:\d{2}(?::\d{2})?)"
    r"(?:\.(\d+))?"
    r"(Z|z|[+-]\d{2}:?\d{2})?$"
)
_CTRL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]+")
_WS_RE = re.compile(r"\s+")
_SEVERITY_RANK = {"high": 0, "medium": 1, "low": 2}
_SCOPE_RANK = {"model": 0, "source": 1, "project": 2}
_MILLION = Decimal(1_000_000)
_HUNDRED = Decimal(100)
_ZERO = Decimal(0)
_ONE = Decimal(1)
_HALF = Decimal("0.5")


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


def _non_neg_finite(val: Any) -> Optional[float]:
    try:
        fval = _finite(val)
    except OverflowError:
        return None
    if fval is None or fval < 0.0:
        return None
    return fval


def _rate_value(val: Any) -> Optional[float]:
    fval = _non_neg_finite(val)
    if fval is None or fval > 1.0:
        return None
    return fval


def _safe_decimal(val: float) -> Optional[Decimal]:
    try:
        dec = Decimal(str(val))
    except (InvalidOperation, ValueError):
        return None
    return dec if dec.is_finite() else None


def _safe_round_float(val: Decimal, ndigits: int) -> Optional[float]:
    try:
        fval = round(float(val), ndigits)
    except (InvalidOperation, OverflowError, ValueError):
        return None
    return fval if math.isfinite(fval) else None


def _clean_single_line(text: str) -> str:
    cleaned = _CTRL_RE.sub(" ", text)
    return _WS_RE.sub(" ", cleaned).strip()


def _clean_en(text: str) -> str:
    single = _clean_single_line(text)
    return single.encode("cp1252", errors="replace").decode("cp1252")


def _pair_non_neg(metrics: Dict[str, Any], key: str) -> Tuple[Optional[float], Optional[float]]:
    sub = _sub(metrics, key)
    return _non_neg_finite(sub.get("current")), _non_neg_finite(sub.get("previous"))


def _derive_cache_rate(metrics: Dict[str, Any], slot: str) -> Optional[float]:
    read = _non_neg_finite(_sub(metrics, "cache_read_tokens").get(slot))
    inp = _non_neg_finite(_sub(metrics, "input_tokens").get(slot))
    if read is None or inp is None:
        return None
    write_raw = _sub(metrics, "cache_write_tokens").get(slot)
    if write_raw is None:
        write = 0.0
    else:
        write = _non_neg_finite(write_raw)
        if write is None:
            return None
    d_read = _safe_decimal(read)
    d_inp = _safe_decimal(inp)
    d_write = _safe_decimal(write)
    if d_read is None or d_inp is None or d_write is None:
        return None
    denom = d_inp + d_read + d_write
    if denom <= 0:
        return None
    return _safe_round_float(d_read / denom, 6)


def _pair_cache_rate(metrics: Dict[str, Any]) -> Tuple[Optional[float], Optional[float]]:
    cur: Optional[float] = None
    prev: Optional[float] = None
    for key in ("cache_read_rate", "cache_hit_rate"):
        sub = _sub(metrics, key)
        if cur is None:
            cur = _rate_value(sub.get("current"))
        if prev is None:
            prev = _rate_value(sub.get("previous"))
        if cur is not None and prev is not None:
            return cur, prev
    if cur is None:
        cur = _derive_cache_rate(metrics, "current")
    if prev is None:
        prev = _derive_cache_rate(metrics, "previous")
    return cur, prev


def _grade_for(score: int) -> str:
    if score >= 95:
        return "A+"
    if score >= 85:
        return "A"
    if score >= 70:
        return "B"
    if score >= 55:
        return "C"
    return "D"


def _top_spend_driver(
    diff: Dict[str, Any],
    total_delta_usd: float,
    anon: bool,
) -> Optional[Dict[str, Any]]:
    d_total = _safe_decimal(total_delta_usd)
    if d_total is None or d_total <= 0:
        return None
    best: Optional[Tuple[Any, ...]] = None
    for rows_key, id_key, scope, alias in (
        ("models", "model", "model", "Model"),
        ("sources", "source", "source", "Tool"),
        ("projects", "project", "project", "Project"),
    ):
        rows = diff.get(rows_key)
        if not isinstance(rows, list):
            continue
        scope_rank = _SCOPE_RANK[scope]
        for row in rows:
            if not isinstance(row, dict):
                continue
            cur_u = _non_neg_finite(row.get("current_unpriced_tokens", 0))
            prev_u = _non_neg_finite(row.get("previous_unpriced_tokens", 0))
            if cur_u != 0.0 or prev_u != 0.0:
                continue
            delta = _non_neg_finite(row.get("delta_cost_usd"))
            if delta is None or delta <= 0.0:
                continue
            d_delta = _safe_decimal(delta)
            if d_delta is None:
                continue
            try:
                share = d_delta / d_total
            except (InvalidOperation, ZeroDivisionError):
                continue
            if not share.is_finite() or share < Decimal("0.50"):
                continue
            share_pct = _safe_round_float(share * _HUNDRED, 2)
            delta_rounded = _safe_round_float(d_delta, 6)
            if share_pct is None or delta_rounded is None:
                continue
            tie_id = str(row.get(id_key) or "")
            cand = (-share_pct, -delta_rounded, scope_rank, tie_id, scope, row, id_key, alias, share, delta_rounded, share_pct)
            if best is None or cand[:4] < best[:4]:
                best = cand
    if best is None:
        return None
    _, _, _, _, scope, row, id_key, alias, share, delta_rounded, share_pct = best
    return {
        "scope": scope,
        "name": _safe_name(row, id_key, alias, anon),
        "delta_usd": delta_rounded,
        "share": share,
        "share_pct": share_pct,
    }


def _scope_zh(scope: str) -> str:
    if scope == "model":
        return "模型"
    if scope == "source":
        return "工具"
    return "项目"


def _scope_en(scope: str) -> str:
    if scope == "model":
        return "model"
    if scope == "source":
        return "tool"
    return "project"


def analyze_efficiency(diff: Dict[str, Any], *, anonymize: bool = False) -> Dict[str, Any]:
    """Compute a deterministic efficiency score, deductions, and bilingual recommendations."""
    anon = bool(anonymize)
    if not isinstance(diff, dict):
        return {
            "schema": 1,
            "score": None,
            "grade": None,
            "anonymized": anon,
            "deductions": [],
            "recommendations": [],
            "summary": {"has_data": False, "deduction_total": 0, "finding_count": 0},
        }

    anon = anon or bool(diff.get("anonymized"))
    metrics = _sub(diff, "metrics")

    cur_r, _prev_r = _pair_non_neg(metrics, "requests")
    cur_tok, prev_tok = _pair_non_neg(metrics, "total_tokens")
    cur_cost, prev_cost = _pair_non_neg(metrics, "cost_usd")
    cur_u, _prev_u = _pair_non_neg(metrics, "unpriced_tokens")
    cur_cache, prev_cache = _pair_cache_rate(metrics)

    has_data = any(
        (
            cur_r is not None and cur_r > 0.0,
            cur_tok is not None and cur_tok > 0.0,
            cur_cost is not None and cur_cost > 0.0,
            cur_u is not None and cur_u > 0.0,
            cur_cache is not None,
        )
    )
    if not has_data:
        return {
            "schema": 1,
            "score": None,
            "grade": None,
            "anonymized": anon,
            "deductions": [],
            "recommendations": [],
            "summary": {"has_data": False, "deduction_total": 0, "finding_count": 0},
        }

    deductions: List[Dict[str, Any]] = []
    recommendations: List[Dict[str, Any]] = []

    def _add_issue(
        code: str,
        points: int,
        severity: str,
        detail: str,
        en: str,
        zh: str,
        evidence: Dict[str, Any],
    ) -> None:
        pts = max(0, int(points))
        if pts <= 0:
            return
        deductions.append({"code": code, "points": pts, "detail": _clean_en(detail)})
        recommendations.append(
            {
                "code": code,
                "severity": severity,
                "en": _clean_en(en),
                "zh": _clean_single_line(zh),
                "evidence": evidence,
            }
        )

    # 1. Cache efficiency degradation / low hit rate
    if cur_cache is not None:
        d_cur_cache = _safe_decimal(cur_cache)
        d_prev_cache = _safe_decimal(prev_cache) if prev_cache is not None else None
        drop_pp_dec: Optional[Decimal] = None
        if d_cur_cache is not None and d_prev_cache is not None:
            diff_pp = (d_prev_cache - d_cur_cache) * _HUNDRED
            if diff_pp.is_finite():
                drop_pp_dec = diff_pp
        low_cache = d_cur_cache is not None and d_cur_cache < Decimal("0.40")
        dropped_cache = drop_pp_dec is not None and drop_pp_dec >= Decimal(10)
        if low_cache or dropped_cache:
            low_pts = 0
            if low_cache and d_cur_cache is not None:
                if d_cur_cache < Decimal("0.15"):
                    low_pts = 20
                elif d_cur_cache < Decimal("0.25"):
                    low_pts = 15
                else:
                    low_pts = 10
            drop_pts = 0
            if dropped_cache and drop_pp_dec is not None:
                if drop_pp_dec >= Decimal(25):
                    drop_pts = 15
                elif drop_pp_dec >= Decimal(15):
                    drop_pts = 10
                else:
                    drop_pts = 6
            pts = min(25, low_pts + drop_pts)
            cur_pct = _safe_round_float(d_cur_cache * _HUNDRED, 1) if d_cur_cache is not None else None
            prev_pct = _safe_round_float(d_prev_cache * _HUNDRED, 1) if d_prev_cache is not None else None
            drop_pp_val = _safe_round_float(drop_pp_dec, 4) if drop_pp_dec is not None and drop_pp_dec > 0 else None
            drop_pct_disp = _safe_round_float(drop_pp_dec, 1) if drop_pp_dec is not None and drop_pp_dec > 0 else None
            if cur_pct is not None:
                severe = (
                    pts >= 18
                    or (d_cur_cache is not None and d_cur_cache < Decimal("0.15"))
                    or (drop_pp_dec is not None and drop_pp_dec >= Decimal(20))
                )
                sev = "high" if severe else "medium"
                if low_cache and dropped_cache and prev_pct is not None and drop_pct_disp is not None:
                    detail = f"Cache read rate is {cur_pct:.1f}% (down {drop_pct_disp:.1f}pp from {prev_pct:.1f}%)"
                    en = (
                        f"Cache read rate is {cur_pct:.1f}%, down {drop_pct_disp:.1f}pp from {prev_pct:.1f}%. "
                        "Keep system prompts stable and reuse longer sessions to restore cache hits."
                    )
                    zh = (
                        f"缓存读取率仅 {cur_pct:.1f}%（较上期 {prev_pct:.1f}% 下降 {drop_pct_disp:.1f} 个百分点）。"
                        "建议保持系统提示词前缀稳定并复用长会话以提升命中率。"
                    )
                elif dropped_cache and prev_pct is not None and drop_pct_disp is not None:
                    detail = f"Cache read rate fell {drop_pct_disp:.1f}pp from {prev_pct:.1f}% to {cur_pct:.1f}%"
                    en = (
                        f"Cache read rate dropped {drop_pct_disp:.1f}pp ({prev_pct:.1f}% -> {cur_pct:.1f}%). "
                        "Check for frequent prompt prefix churn or shorter sessions."
                    )
                    zh = (
                        f"缓存读取率下降 {drop_pct_disp:.1f} 个百分点（{prev_pct:.1f}% -> {cur_pct:.1f}%）。"
                        "请排查提示词前缀频繁变动或会话切分过短。"
                    )
                else:
                    detail = f"Cache read rate is {cur_pct:.1f}% (below 40.0% target)"
                    en = (
                        f"Cache read rate is {cur_pct:.1f}%, below the 40.0% target. "
                        "Batch related tasks with a stable prefix to reduce uncached input tokens."
                    )
                    zh = (
                        f"缓存读取率为 {cur_pct:.1f}%，低于 40.0% 目标值。"
                        "建议合并相关任务并复用稳定前缀以降低非缓存输入消耗。"
                    )
                _add_issue(
                    "cache_efficiency",
                    pts,
                    sev,
                    detail,
                    en,
                    zh,
                    {
                        "current_rate": round(cur_cache, 6),
                        "previous_rate": round(prev_cache, 6) if prev_cache is not None else None,
                        "drop_pp": drop_pp_val,
                        "threshold_rate": 0.4,
                        "threshold_drop_pp": 10.0,
                    },
                )

    # 2. Spend spike driver attribution
    if cur_cost is not None and prev_cost is not None and prev_cost > 0.0 and cur_cost > prev_cost:
        d_cur_cost = _safe_decimal(cur_cost)
        d_prev_cost = _safe_decimal(prev_cost)
        if d_cur_cost is not None and d_prev_cost is not None and d_prev_cost > 0:
            d_total_delta = d_cur_cost - d_prev_cost
            try:
                total_cost_pct_dec = (d_total_delta / d_prev_cost) * _HUNDRED
            except (InvalidOperation, ZeroDivisionError):
                total_cost_pct_dec = None
            total_delta_f = _safe_round_float(d_total_delta, 6)
            total_cost_pct_f = _safe_round_float(total_cost_pct_dec, 2) if total_cost_pct_dec is not None else None
            if (
                total_cost_pct_dec is not None
                and total_cost_pct_dec.is_finite()
                and total_cost_pct_dec >= Decimal(25)
                and total_delta_f is not None
                and total_delta_f > 0.0
                and total_cost_pct_f is not None
            ):
                driver = _top_spend_driver(diff, total_delta_f, anon)
                if driver is not None:
                    share = driver["share"]
                    if total_cost_pct_dec >= Decimal(100) or share >= Decimal("0.80"):
                        pts = 18
                    elif total_cost_pct_dec >= Decimal(50) or share >= Decimal("0.65"):
                        pts = 14
                    else:
                        pts = 10
                    sev = "high" if (pts >= 18 or (total_cost_pct_dec >= Decimal(75) and share >= Decimal("0.65"))) else "medium"
                    scope = driver["scope"]
                    name = driver["name"]
                    share_pct = driver["share_pct"]
                    driver_delta = driver["delta_usd"]
                    detail = (
                        f"Spend rose {total_cost_pct_f:.1f}% (+${total_delta_f:.2f}); "
                        f"{_scope_en(scope)} {name} drove {share_pct:.1f}% (+${driver_delta:.2f})"
                    )
                    en = (
                        f"Total spend rose {total_cost_pct_f:.1f}% (+${total_delta_f:.2f}); "
                        f"{_scope_en(scope)} {name} drove {share_pct:.1f}% (+${driver_delta:.2f}) of the increase. "
                        "Inspect high-cost workloads or switch routine tasks to a lower-cost tier."
                    )
                    zh = (
                        f"总花费上涨 {total_cost_pct_f:.1f}%（+${total_delta_f:.2f}），"
                        f"其中{_scope_zh(scope)} {name} 贡献了 {share_pct:.1f}%（+${driver_delta:.2f}）的增幅。"
                        "建议复查高开销任务，并将常规任务切换至更经济的模型档位。"
                    )
                    _add_issue(
                        "spend_driver",
                        pts,
                        sev,
                        detail,
                        en,
                        zh,
                        {
                            "scope": scope,
                            "driver": name,
                            "driver_delta_usd": driver_delta,
                            "total_delta_usd": total_delta_f,
                            "total_cost_change_pct": total_cost_pct_f,
                            "share_pct": share_pct,
                            "threshold_cost_pct": 25.0,
                            "threshold_share_pct": 50.0,
                        },
                    )

    # 3. Unpriced blind spot tax
    if cur_u is not None and cur_tok is not None and cur_tok > 0.0:
        d_cur_u = _safe_decimal(cur_u)
        d_cur_tok = _safe_decimal(cur_tok)
        if d_cur_u is not None and d_cur_tok is not None and d_cur_tok > 0:
            try:
                unpriced_ratio = d_cur_u / d_cur_tok
            except (InvalidOperation, ZeroDivisionError):
                unpriced_ratio = None
            if unpriced_ratio is not None and unpriced_ratio.is_finite() and unpriced_ratio >= Decimal("0.10"):
                unpriced_pct = _safe_round_float(unpriced_ratio * _HUNDRED, 2)
                if unpriced_pct is not None:
                    if unpriced_ratio >= Decimal("0.50"):
                        pts = 25
                    elif unpriced_ratio >= Decimal("0.25"):
                        pts = 18
                    else:
                        pts = 10
                    sev = "high" if unpriced_ratio >= Decimal("0.30") else "medium"
                    u_int = int(cur_u)
                    tok_int = int(cur_tok)
                    detail = f"{unpriced_pct:.1f}% of current tokens ({u_int:,} / {tok_int:,}) are unpriced"
                    en = (
                        f"{unpriced_pct:.1f}% of current tokens ({u_int:,} / {tok_int:,}) are unpriced. "
                        "Run tokens pricing update or add custom rates with tokens pricing override."
                    )
                    zh = (
                        f"本期有 {unpriced_pct:.1f}% 的 token（{u_int:,} / {tok_int:,}）未定价。"
                        "请运行 tokens pricing update 更新价格表，或使用 tokens pricing override 补全单价。"
                    )
                    _add_issue(
                        "unpriced_blindspot",
                        pts,
                        sev,
                        detail,
                        en,
                        zh,
                        {
                            "unpriced_tokens": u_int,
                            "total_tokens": tok_int,
                            "unpriced_pct": unpriced_pct,
                            "threshold_pct": 10.0,
                        },
                    )

    # 4. Unit cost creep ($/1M tokens)
    if (
        cur_cost is not None
        and prev_cost is not None
        and prev_cost > 0.0
        and cur_tok is not None
        and cur_tok > 0.0
        and prev_tok is not None
        and prev_tok > 0.0
    ):
        d_cur_cost = _safe_decimal(cur_cost)
        d_prev_cost = _safe_decimal(prev_cost)
        d_cur_tok = _safe_decimal(cur_tok)
        d_prev_tok = _safe_decimal(prev_tok)
        if (
            d_cur_cost is not None
            and d_prev_cost is not None
            and d_cur_tok is not None
            and d_prev_tok is not None
            and d_cur_tok > 0
            and d_prev_tok > 0
        ):
            try:
                cur_unit = (d_cur_cost / d_cur_tok) * _MILLION
                prev_unit = (d_prev_cost / d_prev_tok) * _MILLION
                unit_pct_dec = ((cur_unit - prev_unit) / prev_unit) * _HUNDRED if prev_unit > 0 else None
            except (InvalidOperation, ZeroDivisionError):
                cur_unit = None
                prev_unit = None
                unit_pct_dec = None
            if (
                cur_unit is not None
                and prev_unit is not None
                and unit_pct_dec is not None
                and cur_unit.is_finite()
                and prev_unit.is_finite()
                and unit_pct_dec.is_finite()
                and unit_pct_dec >= Decimal(25)
            ):
                cur_u_f = _safe_round_float(cur_unit, 4)
                prev_u_f = _safe_round_float(prev_unit, 4)
                delta_u_f = _safe_round_float(cur_unit - prev_unit, 4)
                unit_pct_f = _safe_round_float(unit_pct_dec, 2)
                if cur_u_f is not None and prev_u_f is not None and delta_u_f is not None and unit_pct_f is not None:
                    if unit_pct_dec >= Decimal(75):
                        pts = 20
                    elif unit_pct_dec >= Decimal(45):
                        pts = 15
                    else:
                        pts = 10
                    sev = "high" if unit_pct_dec >= Decimal(60) else "medium"
                    detail = f"Effective unit cost rose {unit_pct_f:.1f}% (${prev_u_f:.2f} -> ${cur_u_f:.2f} per 1M tokens)"
                    en = (
                        f"Effective cost rose {unit_pct_f:.1f}% from ${prev_u_f:.2f} to ${cur_u_f:.2f} per 1M tokens "
                        f"(+${delta_u_f:.2f}/1M). Review model mix and prompt caching efficiency."
                    )
                    zh = (
                        f"每百万 token 有效成本上涨 {unit_pct_f:.1f}%（${prev_u_f:.2f} -> ${cur_u_f:.2f}，"
                        f"+${delta_u_f:.2f}/1M）。请检查是否切换至更贵模型或缓存变冷。"
                    )
                    _add_issue(
                        "unit_cost_creep",
                        pts,
                        sev,
                        detail,
                        en,
                        zh,
                        {
                            "current_usd_per_1m": cur_u_f,
                            "previous_usd_per_1m": prev_u_f,
                            "delta_usd_per_1m": delta_u_f,
                            "change_pct": unit_pct_f,
                            "threshold_pct": 25.0,
                        },
                    )

    deduction_by_code = {item["code"]: item["points"] for item in deductions}
    recommendations.sort(
        key=lambda rec: (
            _SEVERITY_RANK.get(rec["severity"], 99),
            -deduction_by_code.get(rec["code"], 0),
            rec["code"],
        )
    )
    deductions.sort(key=lambda item: (-item["points"], item["code"]))

    total_deduction = sum(item["points"] for item in deductions)
    score = max(0, min(100, 100 - total_deduction))
    return {
        "schema": 1,
        "score": score,
        "grade": _grade_for(score),
        "anonymized": anon,
        "deductions": deductions,
        "recommendations": recommendations,
        "summary": {
            "has_data": True,
            "deduction_total": total_deduction,
            "finding_count": len(recommendations),
        },
    }


def _to_finite_decimal(val: Any) -> Optional[Decimal]:
    """Convert int/float/Decimal to a finite Decimal, rejecting bool/NaN/Inf."""
    if isinstance(val, bool):
        return None
    if isinstance(val, Decimal):
        return val if val.is_finite() else None
    if isinstance(val, int):
        try:
            return Decimal(val)
        except (InvalidOperation, ValueError):
            return None
    if isinstance(val, float):
        if not math.isfinite(val):
            return None
        try:
            dec = Decimal(str(val))
        except (InvalidOperation, ValueError):
            return None
        return dec if dec.is_finite() else None
    return None


def _safe_model_label(raw: Any) -> str:
    """Return a sanitized model identifier allowing at most one vendor/model slash."""
    if not isinstance(raw, str) or ".." in raw or raw != raw.strip():
        return "Model"
    if not _SAFE_MODEL_ID_RE.fullmatch(raw):
        return "Model"
    return raw


def _has_invalid_token_field(record: Dict[str, Any]) -> bool:
    """Return True if any present token field is bool, negative, non-numeric, or non-finite."""
    for key in ("input", "output", "cache_read", "cache_write", "reasoning", "total"):
        if key not in record or record[key] is None:
            continue
        val = record[key]
        if isinstance(val, bool) or not isinstance(val, (int, float)):
            return True
        if isinstance(val, float) and (not math.isfinite(val) or val < 0.0):
            return True
        if isinstance(val, int) and val < 0:
            return True
    return False


def _resolve_rates_table(rates_table: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    if rates_table is not None:
        return rates_table if isinstance(rates_table, dict) else {}
    from . import outcomes

    return outcomes._reference_rates()


def _extract_priced_record(
    record: Dict[str, Any],
    rates_table: Dict[str, Any],
) -> Tuple[Optional[List[int]], Optional[List[Optional[Decimal]]], Optional[Decimal]]:
    """Validate one record against billing evidence and reference rates."""
    if _has_invalid_token_field(record):
        return None, None, None
    model = record.get("model")
    if not isinstance(model, str) or not isinstance(rates_table, dict):
        return None, None, None
    from . import outcomes

    entry = outcomes._record_rates(record, rates_table)
    if not isinstance(entry, (list, tuple)) or len(entry) != 5:
        return None, None, None

    parts, raw_rates = outcomes._model_rates(record, rates_table)
    if parts is None or raw_rates is None or len(parts) != 5 or len(raw_rates) != 5:
        return None, None, None
    checked_rates: List[Optional[Decimal]] = []
    for raw_r in raw_rates:
        if raw_r is None:
            checked_rates.append(None)
            continue
        dec_r = _to_finite_decimal(raw_r)
        if dec_r is None or dec_r < _ZERO:
            return None, None, None
        checked_rates.append(dec_r)
    cost_dec = _ZERO
    for part, rate in zip(parts, checked_rates):
        if isinstance(part, bool) or not isinstance(part, int) or part < 0:
            return None, None, None
        if part and rate is None:
            return None, None, None
        if part and rate is not None:
            cost_dec += Decimal(part) * rate
    if not cost_dec.is_finite():
        return None, None, None
    return parts, checked_rates, cost_dec / _MILLION


def _parse_iso_utc(raw_ts: Any) -> Optional[datetime]:
    """Parse an ISO-8601 timestamp string into a UTC-aware datetime (Py3.9 safe)."""
    if not isinstance(raw_ts, str):
        return None
    text = raw_ts.strip()
    if not text or _CTRL_RE.search(text):
        return None
    match = _ISO_TS_RE.match(text)
    if match:
        base, frac, tz_part = match.groups()
        base = base.replace("t", "T").replace(" ", "T")
        text = f"{base}.{(frac + '000000')[:6]}" if frac is not None else base
        if tz_part:
            if tz_part in ("Z", "z"):
                text += "+00:00"
            elif len(tz_part) == 5 and ":" not in tz_part:
                text += f"{tz_part[:3]}:{tz_part[3:]}"
            else:
                text += tz_part
    elif text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except (ValueError, OverflowError):
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    try:
        return dt.astimezone(timezone.utc)
    except (OverflowError, ValueError):
        return None


def _hash_session_key(source: str, session_id: str) -> str:
    """Return a deterministic, irreversible short SHA-256 session alias."""
    hashlib_mod = globals().get("hashlib") or __getattr__("hashlib")
    payload = f"{source}\x00{session_id}".encode("utf-8", errors="replace")
    return f"s_{hashlib_mod.sha256(payload).hexdigest()[:8]}"


def _is_record_sequence(records: Any) -> bool:
    if records is None or isinstance(records, (str, bytes, bytearray, dict)):
        return False
    return hasattr(records, "__iter__")


def _decimal_median(values: List[Decimal]) -> Decimal:
    if not values:
        return _ZERO
    ordered = sorted(values)
    mid = len(ordered) // 2
    if len(ordered) % 2 == 1:
        return ordered[mid]
    return (ordered[mid - 1] + ordered[mid]) / Decimal(2)


def _format_utc_iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def analyze_model_opportunities(
    records: Sequence[Dict[str, Any]],
    *,
    target_cache_hit: float = 0.5,
    min_spend_usd: float = 0.01,
    rates_table: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Build a deterministic per-model cache optimization matrix using Decimal math."""
    raw_target = _to_finite_decimal(target_cache_hit)
    target_dec = _HALF if raw_target is None else max(_ZERO, min(_ONE, raw_target))
    raw_min_spend = _to_finite_decimal(min_spend_usd)
    min_spend_dec = Decimal("0.01") if raw_min_spend is None else max(_ZERO, raw_min_spend)

    target_f = _safe_round_float(target_dec, 6)
    min_spend_f = _safe_round_float(min_spend_dec, 6)
    out_target = 0.5 if target_f is None else target_f
    out_min_spend = 0.01 if min_spend_f is None else min_spend_f

    if not _is_record_sequence(records):
        return {
            "schema": 1,
            "target_cache_hit": out_target,
            "min_spend_usd": out_min_spend,
            "models": [],
            "summary": {
                "model_count": 0,
                "eligible_count": 0,
                "skipped_records": 0,
                "unpriced_records": 0,
                "total_spend_usd": 0.0,
                "total_potential_cache_savings_usd": 0.0,
            },
        }

    table = _resolve_rates_table(rates_table)
    buckets: Dict[str, Dict[str, Any]] = {}
    skipped = 0
    unpriced = 0

    for record in records:
        if not isinstance(record, dict):
            skipped += 1
            continue
        model = record.get("model")
        if not isinstance(model, str) or not model.strip():
            skipped += 1
            continue
        parts, rates, cost_dec = _extract_priced_record(record, table)
        if parts is None or rates is None or cost_dec is None:
            unpriced += 1
            continue
        inp, out, cache_read, cache_write, reasoning = parts
        rec_tokens = inp + out + cache_read + cache_write + reasoning
        acc = buckets.get(model)
        if acc is None:
            acc = {
                "calls": 0,
                "tokens": 0,
                "input_tokens": 0,
                "output_tokens": 0,
                "cache_read_tokens": 0,
                "cache_write_tokens": 0,
                "reasoning_tokens": 0,
                "spend_dec": _ZERO,
                "rate_slices": {},
            }
            buckets[model] = acc
        acc["calls"] += 1
        acc["tokens"] += rec_tokens
        acc["input_tokens"] += inp
        acc["output_tokens"] += out
        acc["cache_read_tokens"] += cache_read
        acc["cache_write_tokens"] += cache_write
        acc["reasoning_tokens"] += reasoning
        acc["spend_dec"] += cost_dec
        in_rate = rates[0]
        cr_rate = rates[2]
        if in_rate is not None and cr_rate is not None and cr_rate < in_rate:
            rkey = (in_rate, cr_rate)
            sl = acc["rate_slices"].get(rkey)
            if sl is None:
                acc["rate_slices"][rkey] = [inp, cache_read, cache_write]
            else:
                sl[0] += inp
                sl[1] += cache_read
                sl[2] += cache_write

    ranked_rows: List[Tuple[Tuple[Any, ...], Dict[str, Any], Decimal, Decimal]] = []
    for raw_model, acc in buckets.items():
        spend_dec: Decimal = acc["spend_dec"]
        if spend_dec < min_spend_dec:
            continue
        tokens = acc["tokens"]
        inp = acc["input_tokens"]
        out = acc["output_tokens"]
        cache_read = acc["cache_read_tokens"]
        cache_write = acc["cache_write_tokens"]
        prompt_tokens = inp + cache_read + cache_write

        savings_dec = _ZERO
        if prompt_tokens > 0 and (Decimal(cache_read) / Decimal(prompt_tokens)) < target_dec:
            for (in_rate, cr_rate), (sl_inp, sl_cr, sl_cw) in acc["rate_slices"].items():
                sl_prompt = sl_inp + sl_cr + sl_cw
                if sl_prompt <= 0 or sl_inp <= 0:
                    continue
                d_prompt = Decimal(sl_prompt)
                d_cr = Decimal(sl_cr)
                current_hit = d_cr / d_prompt
                if current_hit >= target_dec:
                    continue
                extra_needed = target_dec * d_prompt - d_cr
                if extra_needed <= _ZERO:
                    continue
                shiftable = min(Decimal(sl_inp), extra_needed)
                slice_saving = shiftable * (in_rate - cr_rate) / _MILLION
                if slice_saving.is_finite() and slice_saving > _ZERO:
                    savings_dec += slice_saving

        spend_f = _safe_round_float(spend_dec, 6)
        savings_f = _safe_round_float(savings_dec, 6)
        if spend_f is None or savings_f is None:
            continue
        if savings_f <= 0.0:
            savings_f = 0.0
            savings_dec = _ZERO

        eff_usd_per_1m = (
            _safe_round_float((spend_dec / Decimal(tokens)) * _MILLION, 4)
            if tokens > 0
            else None
        )
        cache_hit_rate = (
            _safe_round_float(Decimal(cache_read) / Decimal(prompt_tokens), 6)
            if prompt_tokens > 0
            else None
        )
        output_to_input = (
            _safe_round_float(Decimal(out) / Decimal(inp), 6)
            if inp > 0
            else None
        )

        row = {
            "model": _safe_model_label(raw_model),
            "calls": acc["calls"],
            "tokens": tokens,
            "input_tokens": inp,
            "output_tokens": out,
            "cache_read_tokens": cache_read,
            "cache_write_tokens": cache_write,
            "reasoning_tokens": acc["reasoning_tokens"],
            "spend_usd": spend_f,
            "effective_usd_per_1m": eff_usd_per_1m,
            "cache_hit_rate": cache_hit_rate,
            "output_to_input_ratio": output_to_input,
            "potential_cache_savings_usd": savings_f,
            "cache_optimization_eligible": savings_f > 0.0,
        }
        sort_key = (-savings_dec, -spend_dec, -tokens, raw_model)
        ranked_rows.append((sort_key, row, spend_dec, savings_dec))

    ranked_rows.sort(key=lambda item: item[0])
    models = [item[1] for item in ranked_rows]
    total_spend_dec = sum((item[2] for item in ranked_rows), _ZERO)
    total_savings_dec = sum((item[3] for item in ranked_rows), _ZERO)
    total_spend_f = _safe_round_float(total_spend_dec, 6)
    total_savings_f = _safe_round_float(total_savings_dec, 6)

    return {
        "schema": 1,
        "target_cache_hit": out_target,
        "min_spend_usd": out_min_spend,
        "models": models,
        "summary": {
            "model_count": len(models),
            "eligible_count": sum(1 for m in models if m["cache_optimization_eligible"]),
            "skipped_records": skipped,
            "unpriced_records": unpriced,
            "total_spend_usd": 0.0 if total_spend_f is None else total_spend_f,
            "total_potential_cache_savings_usd": 0.0 if total_savings_f is None else total_savings_f,
        },
    }


def detect_expensive_sessions(
    records: Sequence[Dict[str, Any]],
    *,
    min_cost_usd: float = 5.0,
    median_multiplier: float = 3.0,
    top: int = 10,
    rates_table: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Detect high-spend outlier sessions with irreversible privacy-safe session aliases."""
    raw_min_cost = _to_finite_decimal(min_cost_usd)
    min_cost_dec = Decimal("5.0") if raw_min_cost is None else max(_ZERO, raw_min_cost)
    raw_mult = _to_finite_decimal(median_multiplier)
    mult_dec = Decimal("3.0") if raw_mult is None else max(_ZERO, raw_mult)
    top_limit = 10 if (isinstance(top, bool) or not isinstance(top, int)) else max(0, top)

    min_cost_f = _safe_round_float(min_cost_dec, 6)
    mult_f = _safe_round_float(mult_dec, 6)
    out_min_cost = 5.0 if min_cost_f is None else min_cost_f
    out_mult = 3.0 if mult_f is None else mult_f

    if not _is_record_sequence(records):
        return {
            "schema": 1,
            "min_cost_usd": out_min_cost,
            "median_multiplier": out_mult,
            "top": top_limit,
            "threshold_usd": out_min_cost,
            "median_session_spend_usd": 0.0,
            "sessions": [],
            "summary": {
                "total_sessions": 0,
                "priced_sessions": 0,
                "outlier_count": 0,
                "skipped_records": 0,
                "unpriced_records": 0,
                "threshold_usd": out_min_cost,
                "median_session_spend_usd": 0.0,
                "total_outlier_spend_usd": 0.0,
            },
        }

    table = _resolve_rates_table(rates_table)
    sessions_map: Dict[Tuple[str, str], Dict[str, Any]] = {}
    all_session_keys = set()
    skipped = 0
    unpriced = 0

    for record in records:
        if not isinstance(record, dict):
            skipped += 1
            continue
        raw_source = record.get("source")
        raw_session = record.get("session")
        if raw_session is None:
            raw_session = record.get("session_id")
        if not isinstance(raw_source, str) or not raw_source.strip():
            skipped += 1
            continue
        if not isinstance(raw_session, str) or not raw_session.strip():
            skipped += 1
            continue
        skey = (raw_source, raw_session)
        all_session_keys.add(skey)
        parts, _rates, cost_dec = _extract_priced_record(record, table)
        if parts is None or cost_dec is None:
            unpriced += 1
            continue
        rec_tokens = sum(parts)
        dt = _parse_iso_utc(record.get("ts"))
        acc = sessions_map.get(skey)
        if acc is None:
            acc = {
                "session_key": _hash_session_key(raw_source, raw_session),
                "source": _safe_name({"source": raw_source}, "source", "Tool", anon=False),
                "calls": 0,
                "tokens": 0,
                "spend_dec": _ZERO,
                "first_dt": None,
                "last_dt": None,
            }
            sessions_map[skey] = acc
        acc["calls"] += 1
        acc["tokens"] += rec_tokens
        acc["spend_dec"] += cost_dec
        if dt is not None:
            if acc["first_dt"] is None or dt < acc["first_dt"]:
                acc["first_dt"] = dt
            if acc["last_dt"] is None or dt > acc["last_dt"]:
                acc["last_dt"] = dt

    spends = [acc["spend_dec"] for acc in sessions_map.values()]
    median_dec = _decimal_median(spends)
    threshold_dec = max(min_cost_dec, mult_dec * median_dec)
    median_f = _safe_round_float(median_dec, 6)
    threshold_f = _safe_round_float(threshold_dec, 6)
    out_median = 0.0 if median_f is None else median_f
    out_threshold = out_min_cost if threshold_f is None else threshold_f

    outliers: List[Tuple[Tuple[Any, ...], Dict[str, Any], Decimal]] = []
    for acc in sessions_map.values():
        spend_dec = acc["spend_dec"]
        if spend_dec < threshold_dec:
            continue
        spend_f = _safe_round_float(spend_dec, 6)
        if spend_f is None:
            continue
        calls = acc["calls"]
        tokens = acc["tokens"]
        avg_tokens = _safe_round_float(Decimal(tokens) / Decimal(calls), 2) if calls > 0 else 0.0
        first_dt: Optional[datetime] = acc["first_dt"]
        last_dt: Optional[datetime] = acc["last_dt"]
        duration_sec: Optional[float] = None
        if first_dt is not None and last_dt is not None:
            raw_dur = (last_dt - first_dt).total_seconds()
            if math.isfinite(raw_dur) and raw_dur >= 0.0:
                duration_sec = round(raw_dur, 3)

        row = {
            "session_key": acc["session_key"],
            "source": acc["source"],
            "calls": calls,
            "tokens": tokens,
            "avg_tokens_per_call": 0.0 if avg_tokens is None else avg_tokens,
            "spend_usd": spend_f,
            "first_ts": _format_utc_iso(first_dt) if first_dt is not None else None,
            "last_ts": _format_utc_iso(last_dt) if last_dt is not None else None,
            "duration_seconds": duration_sec,
            "is_outlier": True,
        }
        sort_key = (-spend_dec, -tokens, -calls, acc["session_key"], acc["source"])
        outliers.append((sort_key, row, spend_dec))

    outliers.sort(key=lambda item: item[0])
    total_outlier_spend_dec = sum((item[2] for item in outliers), _ZERO)
    total_outlier_spend_f = _safe_round_float(total_outlier_spend_dec, 6)
    selected = [item[1] for item in outliers[:top_limit]] if top_limit > 0 else []

    return {
        "schema": 1,
        "min_cost_usd": out_min_cost,
        "median_multiplier": out_mult,
        "top": top_limit,
        "threshold_usd": out_threshold,
        "median_session_spend_usd": out_median,
        "sessions": selected,
        "summary": {
            "total_sessions": len(all_session_keys),
            "priced_sessions": len(sessions_map),
            "outlier_count": len(outliers),
            "skipped_records": skipped,
            "unpriced_records": unpriced,
            "threshold_usd": out_threshold,
            "median_session_spend_usd": out_median,
            "total_outlier_spend_usd": 0.0 if total_outlier_spend_f is None else total_outlier_spend_f,
        },
    }


def _norm_zero(val: Optional[float]) -> Optional[float]:
    if val is None:
        return None
    return 0.0 if val == 0.0 else val


def _pct_change_float(
    current: Optional[Decimal],
    prior: Optional[Decimal],
    ndigits: int = 2,
) -> Optional[float]:
    if current is None or prior is None or prior <= _ZERO:
        return None
    if not current.is_finite() or not prior.is_finite():
        return None
    try:
        pct = ((current - prior) / prior) * _HUNDRED
    except (InvalidOperation, ZeroDivisionError):
        return None
    if not pct.is_finite():
        return None
    return _norm_zero(_safe_round_float(pct, ndigits))


def _summarize_efficiency_period(
    records: Any,
    rates_table: Dict[str, Any],
) -> Dict[str, Any]:
    calls = 0
    tokens = 0
    input_tokens = 0
    cache_read_tokens = 0
    cache_write_tokens = 0
    spend_dec = _ZERO
    by_model: Dict[str, Decimal] = {}
    skipped = 0
    unpriced = 0

    if _is_record_sequence(records):
        for record in records:
            if not isinstance(record, dict):
                skipped += 1
                continue
            model = record.get("model")
            if not isinstance(model, str) or not model.strip():
                skipped += 1
                continue
            parts, _rates, cost_dec = _extract_priced_record(record, rates_table)
            if parts is None or cost_dec is None:
                unpriced += 1
                continue
            inp, out, cache_read, cache_write, reasoning = parts
            rec_tokens = inp + out + cache_read + cache_write + reasoning
            calls += 1
            tokens += rec_tokens
            input_tokens += inp
            cache_read_tokens += cache_read
            cache_write_tokens += cache_write
            spend_dec += cost_dec
            by_model[model] = by_model.get(model, _ZERO) + cost_dec

    has_data = calls > 0
    prompt_tokens = input_tokens + cache_read_tokens + cache_write_tokens

    eff_unit_dec: Optional[Decimal] = None
    if tokens > 0 and spend_dec.is_finite():
        try:
            cand = (spend_dec / Decimal(tokens)) * _MILLION
            if cand.is_finite():
                eff_unit_dec = cand
        except (InvalidOperation, ZeroDivisionError):
            eff_unit_dec = None

    cache_hit_dec: Optional[Decimal] = None
    if prompt_tokens > 0:
        try:
            cand = Decimal(cache_read_tokens) / Decimal(prompt_tokens)
            if cand.is_finite():
                cache_hit_dec = cand
        except (InvalidOperation, ZeroDivisionError):
            cache_hit_dec = None

    spend_f = _norm_zero(_safe_round_float(spend_dec, 6)) if spend_dec.is_finite() else None
    eff_unit_f = _norm_zero(_safe_round_float(eff_unit_dec, 4)) if eff_unit_dec is not None else None
    cache_hit_f = _norm_zero(_safe_round_float(cache_hit_dec, 6)) if cache_hit_dec is not None else None

    score: Optional[int] = None
    grade: Optional[str] = None
    if has_data:
        single_diff = {
            "schema": 1,
            "anonymized": False,
            "metrics": {
                "requests": {"current": calls, "previous": None},
                "total_tokens": {"current": tokens, "previous": None},
                "cost_usd": {"current": spend_f, "previous": None},
                "unpriced_tokens": {"current": 0, "previous": 0},
                "cache_hit_rate": {"current": cache_hit_f, "previous": None},
            },
            "models": [],
            "sources": [],
            "projects": [],
        }
        eff_res = analyze_efficiency(single_diff, anonymize=False)
        score = eff_res.get("score")
        grade = eff_res.get("grade")

    return {
        "summary": {
            "calls": calls,
            "tokens": tokens,
            "spend_usd": spend_f,
            "effective_usd_per_1m": eff_unit_f,
            "cache_hit_rate": cache_hit_f,
            "efficiency_score": score,
            "grade": grade,
            "skipped_records": skipped,
            "unpriced_records": unpriced,
        },
        "spend_dec": spend_dec,
        "eff_unit_dec": eff_unit_dec,
        "cache_hit_dec": cache_hit_dec,
        "by_model": by_model,
    }


def _classify_period_trend(
    cur_calls: int,
    prior_calls: int,
    cur_score: Optional[int],
    prior_score: Optional[int],
    cur_unit_dec: Optional[Decimal],
    prior_unit_dec: Optional[Decimal],
    cache_pp_dec: Optional[Decimal],
) -> str:
    if cur_calls <= 0 or prior_calls <= 0 or cur_score is None or prior_score is None:
        return "insufficient_data"
    score_delta = cur_score - prior_score
    if score_delta != 0:
        return "improved" if score_delta > 0 else "regressed"
    if cur_unit_dec is not None and prior_unit_dec is not None and cur_unit_dec.is_finite() and prior_unit_dec.is_finite():
        if prior_unit_dec > _ZERO:
            try:
                unit_pct = ((cur_unit_dec - prior_unit_dec) / prior_unit_dec) * _HUNDRED
            except (InvalidOperation, ZeroDivisionError):
                unit_pct = None
            if unit_pct is not None and unit_pct.is_finite():
                if unit_pct <= -_ONE:
                    return "improved"
                if unit_pct >= _ONE:
                    return "regressed"
        elif cur_unit_dec > _ZERO:
            return "regressed"
    if cache_pp_dec is not None and cache_pp_dec.is_finite():
        if cache_pp_dec >= _ONE:
            return "improved"
        if cache_pp_dec <= -_ONE:
            return "regressed"
    return "steady"


def compare_efficiency_periods(
    current_records: Sequence[Dict[str, Any]],
    prior_records: Sequence[Dict[str, Any]],
    *,
    top_movers: int = 5,
    rates_table: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Compare efficiency and exact Decimal cost metrics across two record periods."""
    top_limit = 5 if (isinstance(top_movers, bool) or not isinstance(top_movers, int)) else max(0, top_movers)
    table = _resolve_rates_table(rates_table)

    cur_data = _summarize_efficiency_period(current_records, table)
    prior_data = _summarize_efficiency_period(prior_records, table)

    cur_summary: Dict[str, Any] = cur_data["summary"]
    prior_summary: Dict[str, Any] = prior_data["summary"]
    cur_spend_dec: Decimal = cur_data["spend_dec"]
    prior_spend_dec: Decimal = prior_data["spend_dec"]
    cur_unit_dec: Optional[Decimal] = cur_data["eff_unit_dec"]
    prior_unit_dec: Optional[Decimal] = prior_data["eff_unit_dec"]
    cur_cache_dec: Optional[Decimal] = cur_data["cache_hit_dec"]
    prior_cache_dec: Optional[Decimal] = prior_data["cache_hit_dec"]

    spend_delta_f: Optional[float] = None
    if cur_spend_dec.is_finite() and prior_spend_dec.is_finite():
        spend_delta_f = _norm_zero(_safe_round_float(cur_spend_dec - prior_spend_dec, 6))
    spend_pct = _pct_change_float(cur_spend_dec, prior_spend_dec, 2)

    tokens_delta = cur_summary["tokens"] - prior_summary["tokens"]
    tokens_pct = _pct_change_float(Decimal(cur_summary["tokens"]), Decimal(prior_summary["tokens"]), 2)

    eff_delta_f: Optional[float] = None
    eff_delta_pct: Optional[float] = None
    if cur_unit_dec is not None and prior_unit_dec is not None:
        eff_delta_f = _norm_zero(_safe_round_float(cur_unit_dec - prior_unit_dec, 4))
        eff_delta_pct = _pct_change_float(cur_unit_dec, prior_unit_dec, 2)

    cache_pp_dec: Optional[Decimal] = None
    cache_pp_f: Optional[float] = None
    if cur_cache_dec is not None and prior_cache_dec is not None:
        try:
            cand = (cur_cache_dec - prior_cache_dec) * _HUNDRED
            if cand.is_finite():
                cache_pp_dec = cand
                cache_pp_f = _norm_zero(_safe_round_float(cand, 4))
        except InvalidOperation:
            cache_pp_dec = None
            cache_pp_f = None

    cur_score: Optional[int] = cur_summary["efficiency_score"]
    prior_score: Optional[int] = prior_summary["efficiency_score"]
    cur_grade: Optional[str] = cur_summary["grade"]
    prior_grade: Optional[str] = prior_summary["grade"]

    score_delta: Optional[int] = (
        cur_score - prior_score
        if cur_score is not None and prior_score is not None
        else None
    )
    grade_change: Optional[str] = (
        f"{prior_grade}->{cur_grade}"
        if prior_grade is not None and cur_grade is not None
        else None
    )

    trend = _classify_period_trend(
        cur_summary["calls"],
        prior_summary["calls"],
        cur_score,
        prior_score,
        cur_unit_dec,
        prior_unit_dec,
        cache_pp_dec,
    )

    cur_models: Dict[str, Decimal] = cur_data["by_model"]
    prior_models: Dict[str, Decimal] = prior_data["by_model"]
    all_models = set(cur_models.keys()) | set(prior_models.keys())
    ranked_movers: List[Tuple[Tuple[Any, ...], Dict[str, Any]]] = []
    for raw_model in all_models:
        cur_m = cur_models.get(raw_model, _ZERO)
        prior_m = prior_models.get(raw_model, _ZERO)
        if not cur_m.is_finite() or not prior_m.is_finite():
            continue
        delta_m = cur_m - prior_m
        if delta_m == _ZERO or not delta_m.is_finite():
            continue
        cur_f = _norm_zero(_safe_round_float(cur_m, 6))
        prior_f = _norm_zero(_safe_round_float(prior_m, 6))
        delta_f = _norm_zero(_safe_round_float(delta_m, 6))
        if cur_f is None or prior_f is None or delta_f is None or delta_f == 0.0:
            continue
        safe_label = _safe_name({"model": raw_model}, "model", "Model", anon=False)
        mover = {
            "model": safe_label,
            "current_spend_usd": cur_f,
            "prior_spend_usd": prior_f,
            "delta_spend_usd": delta_f,
            "delta_pct": _pct_change_float(cur_m, prior_m, 2),
        }
        sort_key = (-abs(delta_m), -cur_m, -prior_m, safe_label, raw_model)
        ranked_movers.append((sort_key, mover))

    ranked_movers.sort(key=lambda item: item[0])
    movers = [item[1] for item in ranked_movers[:top_limit]] if top_limit > 0 else []

    return {
        "schema": 1,
        "current": cur_summary,
        "prior": prior_summary,
        "deltas": {
            "spend_usd": spend_delta_f,
            "spend_pct": spend_pct,
            "tokens": tokens_delta,
            "tokens_pct": tokens_pct,
            "effective_usd_per_1m": eff_delta_f,
            "effective_usd_per_1m_pct": eff_delta_pct,
            "cache_hit_rate_pp": cache_pp_f,
            "efficiency_score_delta": score_delta,
            "grade_change": grade_change,
            "trend": trend,
        },
        "top_movers": movers,
    }


_MD_ANSI_RE = re.compile(
    r"\x1b(?:"
    r"\[[0-?]*[ -/]*[@-~]?"
    r"|\][^\x07\x1b]*(?:\x07|\x1b\\)?"
    r"|[PX^_][^\x1b]*(?:\x1b\\)?"
    r"|[()*+][ -~]"
    r"|[@-Z\\-_]"
    r")"
)
_MD_BIDI_RE = re.compile(r"[\u061c\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff]+")
_MD_SEV_EN = {"high": "HIGH", "medium": "MEDIUM", "low": "LOW"}
_MD_SEV_ZH = {"high": "高", "medium": "中", "low": "低"}
_MD_TREND_ZH = {
    "improved": "改善",
    "regressed": "回退",
    "steady": "持平",
    "insufficient_data": "数据不足",
}
_MD_TREND_EN = {
    "improved": "improved",
    "regressed": "regressed",
    "steady": "steady",
    "insufficient_data": "insufficient data",
}


def _md_cell(value: Any, *, fallback: str = "—") -> str:
    """Sanitize untrusted text for safe single-cell Markdown table output."""
    if value is None:
        return fallback
    text = _MD_ANSI_RE.sub("", str(value))
    text = _MD_BIDI_RE.sub("", text)
    text = _CTRL_RE.sub(" ", text)
    text = _WS_RE.sub(" ", text).strip()
    if not text:
        return fallback
    # Escape backslashes before pipes so `\|` cannot escape the cell separator.
    return text.replace("\\", "\\\\").replace("|", "\\|")


def _md_line(value: Any) -> str:
    if value is None:
        return ""
    text = _MD_ANSI_RE.sub("", str(value))
    text = _MD_BIDI_RE.sub("", text)
    text = _CTRL_RE.sub(" ", text)
    return _WS_RE.sub(" ", text).strip()


def _md_score(value: Any) -> Optional[int]:
    fval = _non_neg_finite(value)
    if fval is None or fval > 100.0:
        return None
    return int(round(fval))


def _md_pct(rate: Optional[float]) -> str:
    return f"{rate * 100:.1f}%" if rate is not None else "—"


def _md_usd(value: Optional[float]) -> str:
    return f"${value:,.2f}" if value is not None else "—"


def _md_int_fmt(value: Any) -> str:
    fval = _non_neg_finite(value)
    if fval is None:
        return "—"
    return f"{int(fval):,}"


def _md_arrow(delta: Optional[float]) -> str:
    if delta is None:
        return ""
    if delta > 0.0:
        return "↑ "
    if delta < 0.0:
        return "↓ "
    return "→ "


def _md_extract_ratio(mapping: Dict[str, Any], direct_keys: Tuple[str, ...], num_key: str, denom_keys: Tuple[str, ...]) -> Optional[float]:
    for key in direct_keys:
        rate = _rate_value(mapping.get(key))
        if rate is not None:
            return rate
    num = _non_neg_finite(mapping.get(num_key))
    if num is None:
        return None
    for dkey in denom_keys:
        denom = _non_neg_finite(mapping.get(dkey))
        if denom is not None and denom > 0.0:
            ratio = num / denom
            if math.isfinite(ratio) and 0.0 <= ratio <= 1.0:
                return ratio
    return None


def _render_single_efficiency_md(report: Dict[str, Any], is_zh: bool) -> str:
    summary = _sub(report, "summary")
    score = _md_score(report.get("score"))
    raw_grade = _md_cell(report.get("grade"), fallback="")
    grade = raw_grade if raw_grade else None

    raw_deductions = report.get("deductions")
    deductions = [d for d in raw_deductions if isinstance(d, dict)] if isinstance(raw_deductions, list) else []
    ded_by_code: Dict[str, int] = {}
    for item in deductions:
        code = _md_line(item.get("code"))
        pts = _count(item.get("points"))
        if code:
            ded_by_code[code] = pts
    ded_total = _count(summary.get("deduction_total"))
    if ded_total == 0 and ded_by_code:
        ded_total = sum(ded_by_code.values())

    raw_recs = report.get("recommendations")
    recs = [r for r in raw_recs if isinstance(r, dict)] if isinstance(raw_recs, list) else []

    cache_rate = _rate_value(report.get("cache_hit_rate"))
    if cache_rate is None:
        cache_rate = _rate_value(summary.get("cache_hit_rate"))
    if cache_rate is None:
        for rec in recs:
            if rec.get("code") == "cache_efficiency":
                cache_rate = _rate_value(_sub(rec, "evidence").get("current_rate"))
                if cache_rate is not None:
                    break

    reasoning_rate = _md_extract_ratio(report, ("reasoning_share", "reasoning_rate"), "reasoning_tokens", ("total_tokens", "tokens"))
    if reasoning_rate is None:
        reasoning_rate = _md_extract_ratio(summary, ("reasoning_share", "reasoning_rate"), "reasoning_tokens", ("total_tokens", "tokens"))

    output_rate = _md_extract_ratio(report, ("output_share", "output_rate"), "output_tokens", ("total_tokens", "tokens"))
    if output_rate is None:
        output_rate = _md_extract_ratio(summary, ("output_share", "output_rate"), "output_tokens", ("total_tokens", "tokens"))

    has_data = bool(summary.get("has_data")) or score is not None or bool(recs) or bool(deductions)
    unpriced_tokens = _count(summary.get("unpriced_tokens"))
    unpriced_records = _count(summary.get("unpriced_records"))
    unpriced_rec_found = False
    for rec in recs:
        if rec.get("code") == "unpriced_blindspot":
            unpriced_rec_found = True
            ev = _sub(rec, "evidence")
            if unpriced_tokens == 0:
                unpriced_tokens = _count(ev.get("unpriced_tokens"))

    title = "### 效率评分卡" if is_zh else "### Efficiency Scorecard"
    lines = [title, ""]
    if not has_data:
        lines.append("数据不足，暂无法生成效率评分。" if is_zh else "Insufficient data to score efficiency.")
        return "\n".join(lines)

    if score is not None:
        if is_zh:
            grade_part = f"（{grade}）" if grade else ""
            lines.append(f"**评分：** {score} / 100{grade_part} · **扣分：** -{ded_total}")
        else:
            grade_part = f" ({grade})" if grade else ""
            lines.append(f"**Score:** {score} / 100{grade_part} · **Deductions:** -{ded_total}")
    else:
        lines.append("**评分：** 暂无" if is_zh else "**Score:** N/A")

    lines.append("")
    if is_zh:
        lines.append("| 指标 | 数值 |")
        lines.append("| :--- | ---: |")
        score_cell = f"{score} / 100 ({grade})" if (score is not None and grade) else (f"{score} / 100" if score is not None else "—")
        lines.append(f"| 效率评分 | {_md_cell(score_cell)} |")
        lines.append(f"| 缓存命中率 | {_md_pct(cache_rate)} |")
        if reasoning_rate is not None:
            lines.append(f"| 推理占比 | {_md_pct(reasoning_rate)} |")
        if output_rate is not None:
            lines.append(f"| 输出占比 | {_md_pct(output_rate)} |")
        lines.append(f"| 扣分合计 | -{ded_total} |")
    else:
        lines.append("| Metric | Value |")
        lines.append("| :--- | ---: |")
        score_cell = f"{score} / 100 ({grade})" if (score is not None and grade) else (f"{score} / 100" if score is not None else "—")
        lines.append(f"| Efficiency score | {_md_cell(score_cell)} |")
        lines.append(f"| Cache hit rate | {_md_pct(cache_rate)} |")
        if reasoning_rate is not None:
            lines.append(f"| Reasoning share | {_md_pct(reasoning_rate)} |")
        if output_rate is not None:
            lines.append(f"| Output share | {_md_pct(output_rate)} |")
        lines.append(f"| Deductions | -{ded_total} |")

    if unpriced_rec_found or unpriced_tokens > 0 or unpriced_records > 0:
        lines.append("")
        if is_zh:
            detail_parts = []
            if unpriced_tokens > 0:
                detail_parts.append(f"{unpriced_tokens:,} 个 token")
            if unpriced_records > 0:
                detail_parts.append(f"{unpriced_records:,} 条记录")
            detail_str = "、".join(detail_parts) if detail_parts else "部分用量"
            lines.append(f"> 定价提示：存在未定价用量（{detail_str}），费用估算为部分结果。")
        else:
            detail_parts = []
            if unpriced_tokens > 0:
                detail_parts.append(f"{unpriced_tokens:,} token(s)")
            if unpriced_records > 0:
                detail_parts.append(f"{unpriced_records:,} record(s)")
            detail_str = ", ".join(detail_parts) if detail_parts else "some usage"
            lines.append(f"> Pricing note: {detail_str} unpriced; cost estimates are partial.")

    lines.append("")
    lines.append("**主要优化机会**" if is_zh else "**Top opportunities**")
    if not recs:
        lines.append("- 未发现明显效率问题。" if is_zh else "- No efficiency issues detected.")
    else:
        anon = bool(report.get("anonymized"))
        for rec in recs[:5]:
            code = _md_line(rec.get("code"))
            sev_key = _md_line(rec.get("severity")).lower()
            sev_label = (_MD_SEV_ZH if is_zh else _MD_SEV_EN).get(sev_key, sev_key.upper() or "INFO")
            msg = _md_cell(rec.get("zh") if is_zh else rec.get("en"), fallback="")
            if not msg:
                msg = _md_cell(rec.get("en") if is_zh else rec.get("zh"), fallback=code or "—")
            if anon and code == "spend_driver":
                ev = _sub(rec, "evidence")
                scope = _md_line(ev.get("scope"))
                pct_val = _finite(ev.get("share_pct"))
                alias_lbl = (
                    ("模型" if scope == "model" else "工具" if scope == "source" else "项目" if scope == "project" else "主要项")
                    if is_zh
                    else (scope.capitalize() if scope in ("model", "source", "project") else "Primary driver")
                )
                if pct_val is not None:
                    msg = f"{alias_lbl} 贡献了 {pct_val:.1f}% 增幅" if is_zh else f"{alias_lbl} drove {pct_val:.1f}% of the spend increase"
                else:
                    msg = f"{alias_lbl} 贡献了主要花费增幅" if is_zh else f"{alias_lbl} drove the primary spend increase"
            pts = ded_by_code.get(code, 0)
            pts_suffix = f" (-{pts})" if pts > 0 else ""
            lines.append(f"- [{_md_cell(sev_label)}] {msg}{pts_suffix}")

    lines.append("")
    lines.append("> 基于参考价格估算，非实际账单。" if is_zh else "> Estimated from reference pricing, not actual billing.")
    return "\n".join(lines)


def _render_comparison_efficiency_md(report: Dict[str, Any], is_zh: bool) -> str:
    cur = _sub(report, "current")
    prior = _sub(report, "prior")
    deltas = _sub(report, "deltas")
    anon = bool(report.get("anonymized"))

    cur_calls = _count(cur.get("calls"))
    prior_calls = _count(prior.get("calls"))
    cur_unpriced_rec = _count(cur.get("unpriced_records"))
    prior_unpriced_rec = _count(prior.get("unpriced_records"))
    cur_unpriced_tok = _count(cur.get("unpriced_tokens"))
    prior_unpriced_tok = _count(prior.get("unpriced_tokens"))
    cur_unpriced = cur_unpriced_rec + cur_unpriced_tok
    prior_unpriced = prior_unpriced_rec + prior_unpriced_tok

    title = "### 效率对比评分卡" if is_zh else "### Efficiency Comparison"
    lines = [title, ""]
    if cur_calls == 0 and prior_calls == 0 and cur_unpriced == 0 and prior_unpriced == 0:
        lines.append("双期均无可用数据，暂无法生成对比评分卡。" if is_zh else "No data in either period to compare.")
        return "\n".join(lines)

    cur_score = _md_score(cur.get("efficiency_score"))
    prior_score = _md_score(prior.get("efficiency_score"))
    cur_grade = _md_cell(cur.get("grade"), fallback="") or None
    prior_grade = _md_cell(prior.get("grade"), fallback="") or None
    score_delta = _finite(deltas.get("efficiency_score_delta"))
    trend_raw = _md_line(deltas.get("trend")).lower()
    trend_label = (_MD_TREND_ZH if is_zh else _MD_TREND_EN).get(trend_raw, _md_cell(trend_raw, fallback="—"))

    def _fmt_score_badge(sc: Optional[int], gr: Optional[str]) -> str:
        if sc is None:
            return "—"
        return f"{sc} ({gr})" if gr else str(sc)

    cur_badge = _fmt_score_badge(cur_score, cur_grade)
    prior_badge = _fmt_score_badge(prior_score, prior_grade)
    score_delta_cell = "—"
    if score_delta is not None:
        sd_int = int(round(score_delta))
        score_delta_cell = f"{_md_arrow(score_delta)}{sd_int:+d}" if sd_int != 0 else "→ 0"

    if is_zh:
        lines.append(f"**评分：** {_md_cell(cur_badge)} 对比 {_md_cell(prior_badge)} · {score_delta_cell} · **趋势：** {trend_label}")
    else:
        lines.append(f"**Score:** {_md_cell(cur_badge)} vs {_md_cell(prior_badge)} · {score_delta_cell} · **Trend:** {trend_label}")

    cur_spend = _non_neg_finite(cur.get("spend_usd"))
    prior_spend = _non_neg_finite(prior.get("spend_usd"))
    spend_delta = _finite(deltas.get("spend_usd"))
    spend_pct = _finite(deltas.get("spend_pct"))

    def _spend_cell(val: Optional[float], calls: int, unpriced: int) -> str:
        if unpriced > 0 and (val is None or calls == 0):
            return "未定价" if is_zh else "unpriced"
        if val is None:
            return ("未定价" if is_zh else "unpriced") if calls > 0 else "—"
        if unpriced > 0:
            return f"估 {_md_usd(val)}" if is_zh else f"{_md_usd(val)} est"
        return _md_usd(val)

    def _fmt_delta_usd(d_usd: Optional[float], d_pct: Optional[float], *, suppress: bool = False) -> str:
        if suppress or d_usd is None:
            return "—"
        arrow = _md_arrow(d_usd)
        sign = "+" if d_usd > 0.0 else ("-" if d_usd < 0.0 else "")
        base = f"{arrow}{sign}${abs(d_usd):,.2f}"
        if d_pct is not None:
            base += f" ({d_pct:+.1f}%)"
        return base

    cur_unit = _non_neg_finite(cur.get("effective_usd_per_1m"))
    prior_unit = _non_neg_finite(prior.get("effective_usd_per_1m"))
    unit_delta = _finite(deltas.get("effective_usd_per_1m"))
    unit_pct = _finite(deltas.get("effective_usd_per_1m_pct"))

    cur_tok = _non_neg_finite(cur.get("tokens"))
    prior_tok = _non_neg_finite(prior.get("tokens"))
    tok_delta = _finite(deltas.get("tokens"))
    tok_pct = _finite(deltas.get("tokens_pct"))
    tok_delta_cell = "—"
    if tok_delta is not None:
        tok_delta_cell = f"{_md_arrow(tok_delta)}{int(tok_delta):+,}"
        if tok_pct is not None:
            tok_delta_cell += f" ({tok_pct:+.1f}%)"

    cur_cache = _rate_value(cur.get("cache_hit_rate"))
    prior_cache = _rate_value(prior.get("cache_hit_rate"))
    cache_pp = _finite(deltas.get("cache_hit_rate_pp"))
    cache_delta_cell = f"{_md_arrow(cache_pp)}{cache_pp:+.1f}pp" if cache_pp is not None else "—"

    cur_reason = _md_extract_ratio(cur, ("reasoning_share", "reasoning_rate"), "reasoning_tokens", ("tokens", "total_tokens"))
    prior_reason = _md_extract_ratio(prior, ("reasoning_share", "reasoning_rate"), "reasoning_tokens", ("tokens", "total_tokens"))
    cur_out = _md_extract_ratio(cur, ("output_share", "output_rate"), "output_tokens", ("tokens", "total_tokens"))
    prior_out = _md_extract_ratio(prior, ("output_share", "output_rate"), "output_tokens", ("tokens", "total_tokens"))

    suppress_spend_delta = (
        cur_spend is None
        or prior_spend is None
        or (cur_unpriced > 0 and cur_calls == 0)
        or (prior_unpriced > 0 and prior_calls == 0)
    )

    lines.append("")
    if is_zh:
        lines.append("| 指标 | 本期 | 上期 | 变化 |")
        lines.append("| :--- | ---: | ---: | ---: |")
        lines.append(f"| 效率评分 | {_md_cell(cur_badge)} | {_md_cell(prior_badge)} | {_md_cell(score_delta_cell)} |")
        lines.append(
            f"| 估算花费 | {_spend_cell(cur_spend, cur_calls, cur_unpriced)} "
            f"| {_spend_cell(prior_spend, prior_calls, prior_unpriced)} "
            f"| {_fmt_delta_usd(spend_delta, spend_pct, suppress=suppress_spend_delta)} |"
        )
        lines.append(f"| 单位成本 ($/1M) | {_md_usd(cur_unit)} | {_md_usd(prior_unit)} | {_fmt_delta_usd(unit_delta, unit_pct)} |")
        lines.append(f"| Token 总量 | {_md_int_fmt(cur_tok)} | {_md_int_fmt(prior_tok)} | {_md_cell(tok_delta_cell)} |")
        lines.append(f"| 缓存命中率 | {_md_pct(cur_cache)} | {_md_pct(prior_cache)} | {_md_cell(cache_delta_cell)} |")
        if cur_reason is not None or prior_reason is not None:
            r_delta = f"{_md_arrow(cur_reason - prior_reason)}{(cur_reason - prior_reason) * 100:+.1f}pp" if (cur_reason is not None and prior_reason is not None) else "—"
            lines.append(f"| 推理占比 | {_md_pct(cur_reason)} | {_md_pct(prior_reason)} | {r_delta} |")
        if cur_out is not None or prior_out is not None:
            o_delta = f"{_md_arrow(cur_out - prior_out)}{(cur_out - prior_out) * 100:+.1f}pp" if (cur_out is not None and prior_out is not None) else "—"
            lines.append(f"| 输出占比 | {_md_pct(cur_out)} | {_md_pct(prior_out)} | {o_delta} |")
    else:
        lines.append("| Metric | Current | Prior | Delta |")
        lines.append("| :--- | ---: | ---: | ---: |")
        lines.append(f"| Efficiency score | {_md_cell(cur_badge)} | {_md_cell(prior_badge)} | {_md_cell(score_delta_cell)} |")
        lines.append(
            f"| Spend | {_spend_cell(cur_spend, cur_calls, cur_unpriced)} "
            f"| {_spend_cell(prior_spend, prior_calls, prior_unpriced)} "
            f"| {_fmt_delta_usd(spend_delta, spend_pct, suppress=suppress_spend_delta)} |"
        )
        lines.append(f"| Effective $/1M | {_md_usd(cur_unit)} | {_md_usd(prior_unit)} | {_fmt_delta_usd(unit_delta, unit_pct)} |")
        lines.append(f"| Tokens | {_md_int_fmt(cur_tok)} | {_md_int_fmt(prior_tok)} | {_md_cell(tok_delta_cell)} |")
        lines.append(f"| Cache hit rate | {_md_pct(cur_cache)} | {_md_pct(prior_cache)} | {_md_cell(cache_delta_cell)} |")
        if cur_reason is not None or prior_reason is not None:
            r_delta = f"{_md_arrow(cur_reason - prior_reason)}{(cur_reason - prior_reason) * 100:+.1f}pp" if (cur_reason is not None and prior_reason is not None) else "—"
            lines.append(f"| Reasoning share | {_md_pct(cur_reason)} | {_md_pct(prior_reason)} | {r_delta} |")
        if cur_out is not None or prior_out is not None:
            o_delta = f"{_md_arrow(cur_out - prior_out)}{(cur_out - prior_out) * 100:+.1f}pp" if (cur_out is not None and prior_out is not None) else "—"
            lines.append(f"| Output share | {_md_pct(cur_out)} | {_md_pct(prior_out)} | {o_delta} |")

    if cur_unpriced > 0 or prior_unpriced > 0:
        lines.append("")

        def _unpriced_period_desc(rec_cnt: int, tok_cnt: int) -> str:
            parts = []
            if rec_cnt > 0:
                parts.append(f"{rec_cnt:,} 条记录" if is_zh else f"{rec_cnt:,} record(s)")
            if tok_cnt > 0:
                parts.append(f"{tok_cnt:,} 个 token" if is_zh else f"{tok_cnt:,} token(s)")
            if not parts:
                return "0"
            return "、".join(parts) if is_zh else ", ".join(parts)

        cur_desc = _unpriced_period_desc(cur_unpriced_rec, cur_unpriced_tok)
        prior_desc = _unpriced_period_desc(prior_unpriced_rec, prior_unpriced_tok)
        if is_zh:
            lines.append(
                f"> 定价提示：存在未定价用量（本期 {cur_desc}；上期 {prior_desc}），未计入花费统计。"
            )
        else:
            lines.append(
                f"> Pricing note: unpriced usage excluded from spend totals (current: {cur_desc}; prior: {prior_desc})."
            )

    raw_movers = report.get("top_movers")
    movers = [m for m in raw_movers if isinstance(m, dict)] if isinstance(raw_movers, list) else []
    if movers:
        lines.append("")
        lines.append("**主要变动模型**" if is_zh else "**Top model movers**")
        if is_zh:
            lines.append("| 模型 | 本期 | 上期 | 变化 |")
        else:
            lines.append("| Model | Current | Prior | Delta |")
        lines.append("| :--- | ---: | ---: | ---: |")
        for idx, mover in enumerate(movers[:5], start=1):
            label = f"Model-{idx}" if anon else _md_cell(mover.get("model"), fallback="Model")
            m_cur = _non_neg_finite(mover.get("current_spend_usd"))
            m_prior = _non_neg_finite(mover.get("prior_spend_usd"))
            m_delta = _finite(mover.get("delta_spend_usd"))
            m_pct = _finite(mover.get("delta_pct"))
            if m_pct is None and m_prior == 0.0 and (m_cur or 0.0) > 0.0:
                m_delta_cell = f"{_md_arrow(m_delta)}新增" if is_zh else f"{_md_arrow(m_delta)}new"
            else:
                m_delta_cell = _fmt_delta_usd(m_delta, m_pct)
            lines.append(f"| {label} | {_md_usd(m_cur)} | {_md_usd(m_prior)} | {m_delta_cell} |")

    lines.append("")
    lines.append("> 基于参考价格估算，非实际账单。" if is_zh else "> Estimated from reference pricing, not actual billing.")
    return "\n".join(lines)


def render_efficiency_markdown(report: Dict[str, Any], lang: str = "en") -> str:
    """Render an ``analyze_efficiency`` or ``compare_efficiency_periods`` report as Markdown."""
    is_zh = lang == "zh"
    if not isinstance(report, dict):
        title = "### 效率评分卡" if is_zh else "### Efficiency Scorecard"
        body = "数据不足，暂无法生成效率评分。" if is_zh else "Insufficient data to score efficiency."
        return f"{title}\n\n{body}"
    is_comparison = isinstance(report.get("current"), dict) and (
        isinstance(report.get("prior"), dict) or isinstance(report.get("deltas"), dict)
    )
    if is_comparison:
        return _render_comparison_efficiency_md(report, is_zh=is_zh)
    return _render_single_efficiency_md(report, is_zh=is_zh)


_SAVINGS_SHORT_MAX_OUTPUT = 200
_SAVINGS_SHORT_MAX_CONTEXT = 4000
_SAVINGS_REASONING_RATIO = 3
_SAVINGS_LEVER_ORDER = ("cache_optimization", "short_turn_routing", "reasoning_overhead")
_SAVINGS_CONF_EN = {"high": "HIGH", "medium": "MEDIUM", "low": "LOW"}
_SAVINGS_CONF_ZH = {"high": "高", "medium": "中", "low": "低"}
_SAVINGS_LEVER_LABEL_EN = {
    "cache_optimization": "Cache optimization",
    "short_turn_routing": "Short-turn routing",
    "reasoning_overhead": "Reasoning overhead",
}
_SAVINGS_LEVER_LABEL_ZH = {
    "cache_optimization": "缓存命中优化",
    "short_turn_routing": "短轮次降级路由",
    "reasoning_overhead": "高推理开销诊断",
}
_SAVINGS_KNOWN_FAMILIES = (
    ("claude-", "claude"),
    ("gpt-", "gpt"),
    ("gemini-", "gemini"),
    ("deepseek-", "deepseek"),
    ("glm-", "glm"),
    ("kimi-", "kimi"),
    ("step-", "step"),
    ("qwen-", "qwen"),
    ("llama-", "llama"),
    ("mistral-", "mistral"),
    ("mixtral-", "mistral"),
)
_MD_C1_ESC_RE = re.compile(
    r"\x9b[0-?]*[ -/]*[@-~]?"
    r"|\x9d[^\x07\x1b\x9c]*(?:\x07|\x1b\\|\x9c)?"
    r"|[\x90\x98\x9e\x9f][^\x1b\x9c]*(?:\x1b\\|\x9c)?"
)
_MD_CF_RE = re.compile(
    r"[\u00ad\u0600-\u0605\u061c\u06dd\u070f\u0890-\u0891\u08e2\u180e"
    r"\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff\ufff9-\ufffb]+"
)
_MD_CTRL_SEP_RE = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]+")
_MD_PATH_SEG = r"[^\s\\/`\"'<>|,;\])\n]"
_MD_PATH_SEG_NOPAREN = r"[^\s\\/`\"'<>|,;\])(\n]"
_MD_PATH_PAREN_GRP = r"\([^\s\\/`\"'<>|,;\])(\n]{0,32}\)"
_MD_PATH_NOT_START = (
    r"(?!(?i:file:|https?://|ftp://)"
    r"|[A-Za-z]:[\\/]|\\\\|//|~[A-Za-z0-9._-]{0,32}[\\/]|/"
    r"|\d{4}/\d{2}/\d{2}\b"
    r"|(?i:openai|anthropic|google|meta-llama|deepseek|mistral|qwen|zhipu|xai|cohere|openrouter|vendor)/)"
)
_MD_PATH_KNOWN_EXT = (
    r"(?<!\.py)(?<!\.js)(?<!\.ts)(?<!\.md)(?<!\.sh)(?<!\.db)(?<!\.gz)"
    r"(?<!\.log)(?<!\.txt)(?<!\.yml)(?<!\.csv)(?<!\.xml)(?<!\.css)(?<!\.pdf)"
    r"(?<!\.pem)(?<!\.key)(?<!\.env)(?<!\.cfg)(?<!\.ini)(?<!\.zip)(?<!\.tar)"
    r"(?<!\.bin)(?<!\.exe)(?<!\.tsx)(?<!\.jsx)"
    r"(?<!\.json)(?<!\.yaml)(?<!\.toml)(?<!\.html)(?<!\.xlsx)(?<!\.docx)(?<!\.conf)"
    r"(?<!\.jsonl)"
)
_MD_PATH_DIR_WORD = rf"(?:{_MD_PATH_SEG_NOPAREN}|{_MD_PATH_PAREN_GRP})+"
_MD_PATH_WIN_DIR = rf"{_MD_PATH_DIR_WORD}(?:[ ]{_MD_PATH_NOT_START}{_MD_PATH_DIR_WORD}){{0,4}}"
_MD_PATH_POSIX_EXT_CONT = (
    rf"(?=[ ]{_MD_PATH_NOT_START}{_MD_PATH_DIR_WORD}(?:[ ]{_MD_PATH_NOT_START}{_MD_PATH_DIR_WORD}){{0,2}}[\\/]"
    rf"(?:{_MD_PATH_DIR_WORD}(?:[ ]{_MD_PATH_NOT_START}{_MD_PATH_DIR_WORD}){{0,2}}[\\/]"
    rf"|{_MD_PATH_SEG}{{1,64}}(?:\.[A-Za-z0-9]{{1,8}}\b|_[A-Za-z0-9])))"
)
_MD_PATH_POSIX_DIR = (
    rf"{_MD_PATH_DIR_WORD}"
    rf"(?:(?:{_MD_PATH_KNOWN_EXT}|{_MD_PATH_POSIX_EXT_CONT})[ ]{_MD_PATH_NOT_START}{_MD_PATH_DIR_WORD}){{0,4}}"
)
_MD_PATH_DIR_STEP = rf"(?:{_MD_PATH_WIN_DIR}\\|{_MD_PATH_POSIX_DIR}/)"
_MD_PATH_TAIL = (
    rf"{_MD_PATH_DIR_WORD}"
    rf"(?:{_MD_PATH_KNOWN_EXT}(?:[ ]{_MD_PATH_NOT_START}{_MD_PATH_DIR_WORD}){{0,2}}"
    rf"[ ]{_MD_PATH_NOT_START}{_MD_PATH_DIR_WORD}\.[A-Za-z0-9]{{1,8}})?"
)
_MD_PATH_FILE_RE = re.compile(
    rf"\b(?i:file:)(?://|/)[^\s\\/`\"'<>|,;\])\n]*(?:(?:\\|/){_MD_PATH_DIR_STEP}*({_MD_PATH_TAIL})?)?"
)
_MD_PATH_UNC_RE = re.compile(
    rf"(?<![A-Za-z0-9:])(?:\\\\|//){_MD_PATH_SEG}+(?:\\|/)"
    rf"{_MD_PATH_DIR_STEP}*({_MD_PATH_TAIL}(?:\\|/)?)?"
)
_MD_PATH_WIN_RE = re.compile(
    rf"(?<![A-Za-z0-9_])[A-Za-z]:[\\/]{_MD_PATH_DIR_STEP}*{_MD_PATH_TAIL}"
)
_MD_PATH_TILDE_RE = re.compile(
    rf"(?<![A-Za-z0-9._:-])~[A-Za-z0-9._-]*[\\/]{_MD_PATH_DIR_STEP}*{_MD_PATH_TAIL}"
)
_MD_PATH_POSIX_ROOT_RE = re.compile(
    r"(?<![A-Za-z0-9._:/-])/(?i:Users|home|private|tmp|var|etc|opt|mnt|Volumes|srv|root|proc|sys|usr|lib|bin)/"
    rf"(?:{_MD_PATH_POSIX_DIR}/)*{_MD_PATH_TAIL}"
)
_MD_PATH_WIN_ROOT_BS_RE = re.compile(
    r"\\(?i:Users|home|private|tmp|var|etc|opt|root|Library|System)\\"
    rf"(?:{_MD_PATH_WIN_DIR}\\)*{_MD_PATH_TAIL}"
)
_MD_PATH_POSIX_MULTI_RE = re.compile(
    rf"(?<![A-Za-z0-9._:/-])/(?:{_MD_PATH_POSIX_DIR}/)+{_MD_PATH_TAIL}"
)


def _strip_ansi_bidi_ctrl(text: str) -> str:
    cleaned = _MD_ANSI_RE.sub("", text)
    cleaned = _MD_C1_ESC_RE.sub("", cleaned)
    cleaned = _MD_CF_RE.sub("", cleaned)
    cleaned = _MD_CTRL_SEP_RE.sub(" ", cleaned)
    return _WS_RE.sub(" ", cleaned).strip()


def _redact_embedded_paths(text: str) -> str:
    out = _MD_PATH_FILE_RE.sub("[path]", text)
    out = _MD_PATH_UNC_RE.sub("[path]", out)
    out = _MD_PATH_WIN_RE.sub("[path]", out)
    out = _MD_PATH_TILDE_RE.sub("[path]", out)
    out = _MD_PATH_POSIX_ROOT_RE.sub("[path]", out)
    out = _MD_PATH_WIN_ROOT_BS_RE.sub("[path]", out)
    out = _MD_PATH_POSIX_MULTI_RE.sub("[path]", out)
    return out


def _md_radar_line(value: Any) -> str:
    if value is None:
        return ""
    cleaned = _strip_ansi_bidi_ctrl(str(value))
    if not cleaned:
        return ""
    return _redact_embedded_paths(cleaned)


def _md_radar_cell(value: Any, *, fallback: str = "—") -> str:
    cleaned = _md_radar_line(value)
    if not cleaned:
        return fallback
    return cleaned.replace("\\", "\\\\").replace("|", "\\|")


def _md_radar_usd(value: Any) -> str:
    fval = _non_neg_finite(value)
    if fval is None:
        return "—"
    if fval == 0.0:
        return "$0.00"
    if fval < 0.0001:
        return f"${fval:,.6f}"
    if fval < 0.01:
        return f"${fval:,.4f}"
    return f"${fval:,.2f}"


def _clean_radar_en(text: str) -> str:
    redacted = _redact_embedded_paths(_strip_ansi_bidi_ctrl(text))
    return redacted.encode("cp1252", errors="replace").decode("cp1252")


def _clean_radar_zh(text: str) -> str:
    return _redact_embedded_paths(_strip_ansi_bidi_ctrl(text))


def _validate_target_cache_hit(target_cache_hit: Any) -> Decimal:
    dec = _to_finite_decimal(target_cache_hit)
    if dec is None or dec < _ZERO or dec > _ONE:
        raise ValueError("target_cache_hit must be a finite number between 0.0 and 1.0")
    return dec


def _record_token_count(record: Dict[str, Any]) -> int:
    if _has_invalid_token_field(record):
        return 0
    total = record.get("total")
    if type(total) is int and total >= 0:
        return total
    billing = record.get("billing")
    if isinstance(billing, dict):
        parts = billing.get("parts")
        if isinstance(parts, list) and len(parts) == 5:
            if all(type(p) is int and p >= 0 for p in parts):
                return sum(parts)
    acc = 0
    for key in ("input", "output", "cache_read", "cache_write", "reasoning"):
        val = record.get(key)
        if type(val) is int and val >= 0:
            acc += val
    return acc


def _model_vendor_and_family(model: str) -> Tuple[str, str]:
    raw = model.strip()
    if "/" in raw:
        vendor, _, tail = raw.partition("/")
        vendor_key = vendor.strip().lower()
    else:
        vendor_key = ""
        tail = raw
    low = tail.strip().lower()
    for prefix, family in _SAVINGS_KNOWN_FAMILIES:
        if low.startswith(prefix):
            return vendor_key, family
    if "-" in low:
        head = low.split("-", 1)[0]
        if head:
            return vendor_key, head
    if "_" in low:
        head = low.split("_", 1)[0]
        if head:
            return vendor_key, head
    return vendor_key, low


def _validate_rate_entry(raw_entry: Any) -> Optional[List[Optional[Decimal]]]:
    if not isinstance(raw_entry, (list, tuple)) or len(raw_entry) != 5:
        return None
    checked: List[Optional[Decimal]] = []
    for raw_r in raw_entry:
        if raw_r is None:
            checked.append(None)
            continue
        dec_r = _to_finite_decimal(raw_r)
        if dec_r is None or dec_r < _ZERO:
            return None
        checked.append(dec_r)
    return checked


def _build_family_candidates(
    rates_table: Dict[str, Any],
) -> Dict[str, List[Tuple[str, str, List[Optional[Decimal]]]]]:
    by_family: Dict[str, List[Tuple[str, str, List[Optional[Decimal]]]]] = {}
    if not isinstance(rates_table, dict):
        return by_family
    for raw_model, raw_entry in rates_table.items():
        if not isinstance(raw_model, str) or not raw_model.strip():
            continue
        checked = _validate_rate_entry(raw_entry)
        if checked is None:
            continue
        vendor_key, family = _model_vendor_and_family(raw_model)
        if not family:
            continue
        by_family.setdefault(family, []).append((raw_model, vendor_key, checked))
    for family in by_family:
        by_family[family].sort(key=lambda item: item[0])
    return by_family


def _best_economy_candidate(
    model: str,
    parts: List[int],
    current_cost_dec: Decimal,
    family_candidates: Dict[str, List[Tuple[str, str, List[Optional[Decimal]]]]],
) -> Optional[Tuple[str, Decimal]]:
    vendor_key, family = _model_vendor_and_family(model)
    cands = family_candidates.get(family)
    if not cands:
        return None
    best_model: Optional[str] = None
    best_cost: Optional[Decimal] = None
    best_vendor_mismatch = 1
    for cand_model, cand_vendor, cand_rates in cands:
        if cand_model == model:
            continue
        cand_cost = _ZERO
        complete = True
        for part, rate in zip(parts, cand_rates):
            if part and rate is None:
                complete = False
                break
            if part and rate is not None:
                cand_cost += Decimal(part) * rate
        if not complete or not cand_cost.is_finite():
            continue
        cand_usd = cand_cost / _MILLION
        if not cand_usd.is_finite() or cand_usd >= current_cost_dec:
            continue
        vendor_mismatch = 0 if cand_vendor == vendor_key else 1
        if best_cost is None or (
            cand_usd < best_cost
            or (cand_usd == best_cost and vendor_mismatch < best_vendor_mismatch)
            or (
                cand_usd == best_cost
                and vendor_mismatch == best_vendor_mismatch
                and cand_model < (best_model or "")
            )
        ):
            best_cost = cand_usd
            best_model = cand_model
            best_vendor_mismatch = vendor_mismatch
    if best_model is None or best_cost is None:
        return None
    return best_model, current_cost_dec - best_cost


def _dec_to_clean_float(val: Decimal, ndigits: int = 6) -> float:
    if not val.is_finite():
        return 0.0
    rounded = _safe_round_float(val, ndigits)
    if rounded is None:
        return 0.0
    norm = _norm_zero(rounded)
    return 0.0 if norm is None else norm


def _savings_lever_sort_key(item: Tuple[Decimal, Decimal, Dict[str, Any]]) -> Tuple[Any, ...]:
    savings_dec, diag_cost_dec, lever = item
    code = str(lever.get("code") or "")
    order = _SAVINGS_LEVER_ORDER.index(code) if code in _SAVINGS_LEVER_ORDER else len(_SAVINGS_LEVER_ORDER)
    return (-savings_dec, -diag_cost_dec, order, code)


def estimate_savings_potential(
    records: Sequence[Dict[str, Any]],
    rates_table: Optional[Dict[str, Any]] = None,
    *,
    target_cache_hit: float = 0.75,
    anonymize: bool = False,
) -> Dict[str, Any]:
    """Estimate deterministic, honestly priced FinOps savings levers from local records."""
    target_dec = _validate_target_cache_hit(target_cache_hit)
    target_f = _dec_to_clean_float(target_dec, 6)
    target_pct_disp = _dec_to_clean_float(target_dec * _HUNDRED, 1)
    anon = bool(anonymize)

    table = _resolve_rates_table(rates_table)
    family_candidates = _build_family_candidates(table)

    total_spend_dec = _ZERO
    priced_records = 0
    unpriced_records = 0
    unpriced_tokens = 0

    cache_savings_dec = _ZERO
    cache_affected = 0
    cache_aff_inp = 0
    cache_aff_cr = 0
    cache_model_savings: Dict[str, Decimal] = {}

    routing_savings_dec = _ZERO
    routing_affected = 0
    routing_pairs: Dict[Tuple[str, str], List[Any]] = {}

    reas_cost_dec = _ZERO
    reas_affected = 0
    reas_tokens_total = 0
    reas_output_total = 0
    reas_model_costs: Dict[str, Decimal] = {}

    if _is_record_sequence(records):
        for record in records:
            if not isinstance(record, dict):
                continue
            tok_count = _record_token_count(record)
            raw_model = record.get("model")
            if not isinstance(raw_model, str) or not raw_model.strip():
                if tok_count > 0:
                    unpriced_records += 1
                    unpriced_tokens += tok_count
                continue
            parts, rates, cost_dec = _extract_priced_record(record, table)
            if parts is None or rates is None or cost_dec is None:
                unpriced_records += 1
                unpriced_tokens += tok_count
                continue
            priced_records += 1
            total_spend_dec += cost_dec
            inp, out, cache_read, _cache_write, reasoning = parts
            in_rate, _out_rate, cr_rate, _cw_rate, reas_rate = rates

            # 1. Cache optimization: input + cache_read > 0, hit < target, cr_rate < in_rate
            prompt_ic = inp + cache_read
            if (
                prompt_ic > 0
                and in_rate is not None
                and cr_rate is not None
                and cr_rate < in_rate
            ):
                d_prompt = Decimal(prompt_ic)
                d_cr = Decimal(cache_read)
                cur_hit = d_cr / d_prompt
                if cur_hit < target_dec:
                    shiftable = min(Decimal(inp), target_dec * d_prompt - d_cr)
                    if shiftable > _ZERO:
                        saving = shiftable * (in_rate - cr_rate) / _MILLION
                        if saving.is_finite() and saving > _ZERO:
                            cache_savings_dec += saving
                            cache_affected += 1
                            cache_aff_inp += inp
                            cache_aff_cr += cache_read
                            cache_model_savings[raw_model] = cache_model_savings.get(raw_model, _ZERO) + saving

            # 2. Short-turn routing: short output and small context to cheaper same-family model
            if out <= _SAVINGS_SHORT_MAX_OUTPUT and prompt_ic <= _SAVINGS_SHORT_MAX_CONTEXT and cost_dec > _ZERO:
                cand = _best_economy_candidate(raw_model, parts, cost_dec, family_candidates)
                if cand is not None:
                    cand_model, route_saving = cand
                    if route_saving.is_finite() and route_saving > _ZERO:
                        routing_savings_dec += route_saving
                        routing_affected += 1
                        pkey = (raw_model, cand_model)
                        entry = routing_pairs.get(pkey)
                        if entry is None:
                            routing_pairs[pkey] = [1, route_saving]
                        else:
                            entry[0] += 1
                            entry[1] += route_saving

            # 3. Reasoning overhead diagnostic: reasoning > 0 and reasoning > 3 * max(output, 1)
            if reasoning > 0 and reasoning > _SAVINGS_REASONING_RATIO * max(out, 1) and reas_rate is not None:
                r_cost = Decimal(reasoning) * reas_rate / _MILLION
                if r_cost.is_finite() and r_cost > _ZERO:
                    reas_cost_dec += r_cost
                    reas_affected += 1
                    reas_tokens_total += reasoning
                    reas_output_total += out
                    reas_model_costs[raw_model] = reas_model_costs.get(raw_model, _ZERO) + r_cost

    # Alias map for anonymization so model references stay consistent within one report
    anon_alias_map: Dict[str, str] = {}

    def _display_model(raw: str, *, prefix: str = "Model") -> str:
        if not anon:
            return _safe_model_label(raw)
        existing = anon_alias_map.get(raw)
        if existing is not None:
            return existing
        alias = f"{prefix}-{len(anon_alias_map) + 1}"
        anon_alias_map[raw] = alias
        return alias

    # Lever 1 payload
    cache_saving_f = _dec_to_clean_float(cache_savings_dec, 6)
    cache_total_ic = cache_aff_inp + cache_aff_cr
    cur_cache_hit_f: Optional[float] = None
    if cache_total_ic > 0:
        cur_cache_hit_f = _dec_to_clean_float(Decimal(cache_aff_cr) / Decimal(cache_total_ic), 6)
    cache_top_models = [
        _display_model(m)
        for m, _s in sorted(cache_model_savings.items(), key=lambda kv: (-kv[1], kv[0]))[:5]
    ]
    cache_conf = "high" if cache_affected >= 5 else ("medium" if cache_affected > 0 else "low")
    if cache_affected > 0 and cur_cache_hit_f is not None:
        cur_pct_disp = _dec_to_clean_float(Decimal(str(cur_cache_hit_f)) * _HUNDRED, 1)
        cache_en = (
            f"{cache_affected} call(s) averaged {cur_pct_disp:.1f}% cache hit; "
            f"lifting to {target_pct_disp:.1f}% could save {_md_radar_usd(cache_saving_f)}."
        )
        cache_zh = (
            f"{cache_affected} 次调用平均缓存命中率为 {cur_pct_disp:.1f}%，"
            f"提升至 {target_pct_disp:.1f}% 预计可省 {_md_radar_usd(cache_saving_f)}。"
        )
    else:
        cache_en = f"No eligible priced calls fell below the {target_pct_disp:.1f}% cache hit target."
        cache_zh = f"未发现低于 {target_pct_disp:.1f}% 目标缓存命中率的可优化已定价调用。"
    cache_lever = {
        "code": "cache_optimization",
        "estimated_savings_usd": cache_saving_f,
        "affected_records": cache_affected,
        "confidence": cache_conf,
        "diagnostic": False,
        "en": _clean_radar_en(cache_en),
        "zh": _clean_radar_zh(cache_zh),
        "evidence": {
            "target_cache_hit": target_f,
            "current_cache_hit_rate": cur_cache_hit_f,
            "input_tokens": cache_aff_inp,
            "cache_read_tokens": cache_aff_cr,
            "models": cache_top_models,
        },
    }

    # Lever 2 payload
    routing_saving_f = _dec_to_clean_float(routing_savings_dec, 6)
    sorted_routes = sorted(routing_pairs.items(), key=lambda kv: (-kv[1][1], -kv[1][0], kv[0]))[:5]
    route_rows = []
    for (src_m, dst_m), (cnt, sav_d) in sorted_routes:
        route_rows.append(
            {
                "from_model": _display_model(src_m),
                "to_model": _display_model(dst_m, prefix="Economy"),
                "calls": cnt,
                "estimated_savings_usd": _dec_to_clean_float(sav_d, 6),
            }
        )
    routing_conf = "medium" if routing_affected > 0 else "low"
    if routing_affected > 0 and route_rows:
        top_r = route_rows[0]
        routing_en = (
            f"{routing_affected} short turn(s) (output <= {_SAVINGS_SHORT_MAX_OUTPUT}, "
            f"context <= {_SAVINGS_SHORT_MAX_CONTEXT}) could route to cheaper same-family models "
            f"(e.g. {top_r['from_model']} -> {top_r['to_model']}), saving up to {_md_radar_usd(routing_saving_f)}."
        )
        routing_zh = (
            f"{routing_affected} 次短轮次调用（输出 <= {_SAVINGS_SHORT_MAX_OUTPUT}，"
            f"上下文 <= {_SAVINGS_SHORT_MAX_CONTEXT}）可路由至同族经济模型"
            f"（如 {top_r['from_model']} -> {top_r['to_model']}），最高预计可省 {_md_radar_usd(routing_saving_f)}。"
        )
    else:
        routing_en = "No short-turn calls had a cheaper same-family model candidate in the rate table."
        routing_zh = "费率表中未发现可替代现有短轮次调用的更便宜同族候选模型。"
    routing_lever = {
        "code": "short_turn_routing",
        "estimated_savings_usd": routing_saving_f,
        "affected_records": routing_affected,
        "confidence": routing_conf,
        "diagnostic": False,
        "en": _clean_radar_en(routing_en),
        "zh": _clean_radar_zh(routing_zh),
        "evidence": {
            "max_output_tokens": _SAVINGS_SHORT_MAX_OUTPUT,
            "max_context_tokens": _SAVINGS_SHORT_MAX_CONTEXT,
            "routes": route_rows,
        },
    }

    # Lever 3 payload (diagnostic only: never assume 100% of reasoning tokens can be removed)
    reas_cost_f = _dec_to_clean_float(reas_cost_dec, 6)
    reas_top_models = [
        _display_model(m)
        for m, _c in sorted(reas_model_costs.items(), key=lambda kv: (-kv[1], kv[0]))[:5]
    ]
    if reas_affected > 0:
        reas_en = (
            f"{reas_affected} call(s) had reasoning > {_SAVINGS_REASONING_RATIO}x output "
            f"({reas_tokens_total:,} reasoning tokens, {_md_radar_usd(reas_cost_f)} reasoning spend); "
            "diagnostic only—not assumed 100% removable."
        )
        reas_zh = (
            f"{reas_affected} 次调用推理 token 超过输出的 {_SAVINGS_REASONING_RATIO} 倍"
            f"（共 {reas_tokens_total:,} 推理 token，推理成本 {_md_radar_usd(reas_cost_f)}）；"
            "仅作诊断提示，不假定可全部节省。"
        )
    else:
        reas_en = f"No priced calls exceeded { _SAVINGS_REASONING_RATIO }x reasoning-to-output ratio."
        reas_zh = f"未发现推理 token 超过输出 {_SAVINGS_REASONING_RATIO} 倍的已定价调用。"
    reas_lever = {
        "code": "reasoning_overhead",
        "estimated_savings_usd": 0.0,
        "affected_records": reas_affected,
        "confidence": "low",
        "diagnostic": True,
        "en": _clean_radar_en(reas_en),
        "zh": _clean_radar_zh(reas_zh),
        "evidence": {
            "ratio_threshold": _SAVINGS_REASONING_RATIO,
            "reasoning_tokens": reas_tokens_total,
            "output_tokens": reas_output_total,
            "reasoning_cost_usd": reas_cost_f,
            "diagnostic_only": True,
            "models": reas_top_models,
        },
    }

    lever_entries = [
        (cache_savings_dec, _ZERO, cache_lever),
        (routing_savings_dec, _ZERO, routing_lever),
        (_ZERO, reas_cost_dec, reas_lever),
    ]
    lever_entries.sort(key=_savings_lever_sort_key)
    levers = [item[2] for item in lever_entries]

    raw_total_savings_dec = cache_savings_dec + routing_savings_dec
    levers_overlap = raw_total_savings_dec > total_spend_dec and total_spend_dec > _ZERO
    total_savings_dec = min(total_spend_dec, raw_total_savings_dec) if total_spend_dec > _ZERO else _ZERO

    total_spend_f = _dec_to_clean_float(total_spend_dec, 6)
    total_savings_f = _dec_to_clean_float(total_savings_dec, 6)
    savings_pct_f = 0.0
    if total_spend_dec > _ZERO and total_savings_dec > _ZERO:
        savings_pct_f = _dec_to_clean_float((total_savings_dec / total_spend_dec) * _HUNDRED, 2)

    return {
        "schema_version": 1,
        "anonymized": anon,
        "target_cache_hit": target_f,
        "total_priced_spend_usd": total_spend_f,
        "total_estimated_savings_usd": total_savings_f,
        "savings_pct": savings_pct_f,
        "levers_overlap": levers_overlap,
        "priced_records": priced_records,
        "unpriced_records": unpriced_records,
        "unpriced_tokens": unpriced_tokens,
        "levers": levers,
    }


def render_savings_radar_markdown(report: Dict[str, Any], lang: str = "en") -> str:
    """Render an ``estimate_savings_potential`` report as a compact bilingual Markdown card."""
    is_zh = lang == "zh"
    title = "### 省钱雷达" if is_zh else "### Savings Radar"
    if not isinstance(report, dict):
        body = "数据不足，暂无法生成省钱雷达估算。" if is_zh else "Insufficient data to estimate savings potential."
        return f"{title}\n\n{body}"

    priced_records = _count(report.get("priced_records"))
    unpriced_records = _count(report.get("unpriced_records"))
    unpriced_tokens = _count(report.get("unpriced_tokens"))
    raw_levers = report.get("levers")
    levers = [lv for lv in raw_levers if isinstance(lv, dict)] if isinstance(raw_levers, list) else []

    if priced_records == 0 and unpriced_records == 0 and unpriced_tokens == 0 and not levers:
        body = "数据不足，暂无法生成省钱雷达估算。" if is_zh else "Insufficient data to estimate savings potential."
        return f"{title}\n\n{body}"

    total_spend = _non_neg_finite(report.get("total_priced_spend_usd"))
    total_savings = _non_neg_finite(report.get("total_estimated_savings_usd"))
    savings_pct = _non_neg_finite(report.get("savings_pct"))
    target_hit = _rate_value(report.get("target_cache_hit"))
    levers_overlap = bool(report.get("levers_overlap"))

    unpriced_only = priced_records == 0 and (unpriced_records > 0 or unpriced_tokens > 0)
    lines = [title, ""]
    if unpriced_only:
        if is_zh:
            lines.append("**预计可省：** 未定价 · **已定价花费：** 未定价")
        else:
            lines.append("**Estimated savings:** unpriced · **Priced spend:** unpriced")
    else:
        sav_txt = _md_radar_usd(total_savings)
        spend_txt = _md_radar_usd(total_spend)
        pct_txt = f"{savings_pct:.1f}%" if savings_pct is not None else "—"
        target_part = ""
        if target_hit is not None:
            target_part = (
                f" · **目标缓存命中率：** {target_hit * 100:.1f}%"
                if is_zh
                else f" · **Target cache hit:** {target_hit * 100:.1f}%"
            )
        if is_zh:
            lines.append(f"**预计可省：** {sav_txt} / {spend_txt}（{pct_txt}）{target_part}")
        else:
            lines.append(f"**Estimated savings:** {sav_txt} / {spend_txt} ({pct_txt}){target_part}")

    if levers:
        lines.append("")
        if is_zh:
            lines.append("| 优化杠杆 | 预计可省 | 调用数 | 置信度 | 说明 |")
        else:
            lines.append("| Lever | Est. Savings | Calls | Confidence | Summary |")
        lines.append("| :--- | ---: | ---: | :---: | :--- |")
        for lv in levers:
            code_raw = _strip_ansi_bidi_ctrl(str(lv.get("code") or "")).lower()
            label_map = _SAVINGS_LEVER_LABEL_ZH if is_zh else _SAVINGS_LEVER_LABEL_EN
            label = label_map.get(code_raw) or _md_radar_cell(lv.get("code"), fallback="—")
            sav_val = _non_neg_finite(lv.get("estimated_savings_usd"))
            ev = _sub(lv, "evidence")
            if code_raw == "reasoning_overhead" or bool(lv.get("diagnostic")) or bool(ev.get("diagnostic_only")):
                reas_cost = _non_neg_finite(ev.get("reasoning_cost_usd"))
                if reas_cost is not None and reas_cost > 0.0:
                    sav_cell = (
                        f"{_md_radar_usd(0.0 if sav_val is None else sav_val)}（推理成本：{_md_radar_usd(reas_cost)}）"
                        if is_zh
                        else f"{_md_radar_usd(0.0 if sav_val is None else sav_val)} (diag: {_md_radar_usd(reas_cost)})"
                    )
                else:
                    sav_cell = _md_radar_usd(0.0 if sav_val is None else sav_val)
            else:
                sav_cell = _md_radar_usd(sav_val)
            calls_cell = _md_int_fmt(lv.get("affected_records"))
            conf_raw = _strip_ansi_bidi_ctrl(str(lv.get("confidence") or "")).lower()
            conf_map = _SAVINGS_CONF_ZH if is_zh else _SAVINGS_CONF_EN
            conf_cell = _md_radar_cell(conf_map.get(conf_raw, conf_raw.upper() if conf_raw else "—"))
            summary_raw = lv.get("zh") if is_zh else lv.get("en")
            summary_cell = _md_radar_cell(summary_raw, fallback="")
            if not summary_cell:
                summary_cell = _md_radar_cell(lv.get("en") if is_zh else lv.get("zh"), fallback="—")
            lines.append(f"| {label} | {_md_radar_cell(sav_cell)} | {calls_cell} | {conf_cell} | {summary_cell} |")

    if unpriced_records > 0 or unpriced_tokens > 0:
        lines.append("")
        parts_desc = []
        if unpriced_records > 0:
            parts_desc.append(f"{unpriced_records:,} 条记录" if is_zh else f"{unpriced_records:,} record(s)")
        if unpriced_tokens > 0:
            parts_desc.append(f"{unpriced_tokens:,} 个 token" if is_zh else f"{unpriced_tokens:,} token(s)")
        joined = "、".join(parts_desc) if is_zh else ", ".join(parts_desc)
        if is_zh:
            lines.append(f"> 定价提示：存在未定价用量（{joined}），已从省钱估算中排除。")
        else:
            lines.append(f"> Pricing note: {joined} unpriced; excluded from savings estimates.")

    if levers_overlap:
        lines.append("")
        if is_zh:
            lines.append("> 说明：多个优化杠杆可能作用于同一批调用，总预计可省金额已以已定价花费为上限。")
        else:
            lines.append("> Note: Savings levers may overlap on the same calls; total is capped at priced spend.")

    lines.append("")
    lines.append("> 基于参考价格估算，非实际账单。" if is_zh else "> Estimated from reference pricing, not actual billing.")
    return "\n".join(lines)


_CACHE_SCHEMA = "tokens.cache_efficiency.v1"
_CACHE_BUCKETS = ("input", "output", "cache_read", "cache_write", "reasoning")
_CACHE_GRADE_EN = {
    "excellent": "EXCELLENT",
    "good": "GOOD",
    "fair": "FAIR",
    "low": "LOW",
    "negative_roi": "NEGATIVE ROI",
    "no_data": "NO DATA",
}
_CACHE_GRADE_ZH = {
    "excellent": "优秀",
    "good": "良好",
    "fair": "一般",
    "low": "偏低",
    "negative_roi": "写入反亏",
    "no_data": "暂无数据",
}
_CACHE_SEVENTY = Decimal(70)
_CACHE_FORTY = Decimal(40)
_CACHE_FIFTEEN = Decimal(15)


def _safe_finite_float(val: Any) -> Optional[float]:
    """Convert int/float/Decimal to a finite signed float, rejecting bool/NaN/Inf/overflow."""
    if isinstance(val, bool):
        return None
    if not isinstance(val, (int, float, Decimal)):
        return None
    if isinstance(val, Decimal) and not val.is_finite():
        return None
    try:
        fval = float(val)
    except (InvalidOperation, OverflowError, ValueError, TypeError):
        return None
    if not math.isfinite(fval):
        return None
    return _norm_zero(fval)


def _dec_to_opt_float(val: Optional[Decimal], ndigits: int = 6) -> Optional[float]:
    if val is None or not val.is_finite():
        return None
    rounded = _safe_round_float(val, ndigits)
    if rounded is None:
        return None
    return _norm_zero(rounded)


def _alpha_label(index: int) -> str:
    """Map 0 -> 'A', 25 -> 'Z', 26 -> 'AA' for deterministic anonymization."""
    n = index + 1
    chars: List[str] = []
    while n > 0:
        n, rem = divmod(n - 1, 26)
        chars.append(chr(ord("A") + rem))
    return "".join(reversed(chars))


def _new_cache_stats() -> Dict[str, Any]:
    return {
        "cacheable_tokens": 0,
        "cache_read_tokens": 0,
        "cache_write_tokens": 0,
        "priced_records": 0,
        "unpriced_records": 0,
        "unpriced_tokens": 0,
        "gross_read_savings_dec": _ZERO,
        "write_premium_dec": _ZERO,
        "net_savings_dec": _ZERO,
        "uncached_baseline_dec": _ZERO,
    }


def _parse_cache_record_tokens(record: Dict[str, Any]) -> Optional[List[int]]:
    """Strictly parse 5 non-negative non-bool integer token buckets from a record."""
    total_val: Optional[int] = None
    if "total" in record and record["total"] is not None:
        raw_total = record["total"]
        if type(raw_total) is not int or raw_total < 0:
            return None
        total_val = raw_total

    saw_top_bucket = False
    top_parts: List[int] = []
    for key in _CACHE_BUCKETS:
        if key not in record or record[key] is None:
            top_parts.append(0)
            continue
        raw_b = record[key]
        if type(raw_b) is not int or raw_b < 0:
            return None
        saw_top_bucket = True
        top_parts.append(raw_b)

    if "billing" in record and record["billing"] is not None:
        billing = record["billing"]
        if not isinstance(billing, dict):
            return None
        version = billing.get("v")
        if type(version) is not int or version != 1:
            return None
        uncertain = billing.get("uncertain", True)
        if not isinstance(uncertain, bool) or uncertain:
            return None
        raw_parts = billing.get("parts")
        if not isinstance(raw_parts, (list, tuple)) or len(raw_parts) != 5:
            return None
        parts: List[int] = []
        for p in raw_parts:
            if type(p) is not int or p < 0:
                return None
            parts.append(p)
        if total_val is not None and sum(parts) != total_val:
            return None
        return parts

    if not saw_top_bucket:
        return None
    if total_val is not None and sum(top_parts) != total_val:
        return None
    return top_parts


def _cache_group_label(raw: Any, *, fallback: str = "unknown") -> str:
    if not isinstance(raw, str):
        return fallback
    cleaned = _redact_embedded_paths(_strip_ansi_bidi_ctrl(raw))
    return cleaned if cleaned else fallback


def _cache_grade(
    cacheable_tokens: int,
    cache_write_tokens: int,
    cache_hit_pct_dec: Optional[Decimal],
    net_savings_dec: Optional[Decimal],
) -> str:
    if cacheable_tokens <= 0 and cache_write_tokens <= 0:
        return "no_data"
    if net_savings_dec is not None and net_savings_dec < _ZERO:
        return "negative_roi"
    if cache_hit_pct_dec is not None and cache_hit_pct_dec >= _CACHE_SEVENTY:
        return "excellent"
    if cache_hit_pct_dec is not None and cache_hit_pct_dec >= _CACHE_FORTY:
        return "good"
    if cache_hit_pct_dec is not None and cache_hit_pct_dec >= _CACHE_FIFTEEN:
        return "fair"
    return "low"


def _finalize_cache_bucket(
    stats: Dict[str, Any],
    *,
    name_key: Optional[str] = None,
    name_value: Optional[str] = None,
) -> Dict[str, Any]:
    cacheable = int(stats["cacheable_tokens"])
    cache_read = int(stats["cache_read_tokens"])
    cache_write = int(stats["cache_write_tokens"])

    hit_pct_dec: Optional[Decimal] = None
    if cacheable > 0:
        hit_pct_dec = (Decimal(cache_read) / Decimal(cacheable)) * _HUNDRED

    amort_dec: Optional[Decimal] = None
    if cache_write > 0:
        amort_dec = Decimal(cache_read) / Decimal(cache_write)

    has_priced = int(stats["priced_records"]) > 0
    gross_dec: Optional[Decimal] = stats["gross_read_savings_dec"] if has_priced else None
    premium_dec: Optional[Decimal] = stats["write_premium_dec"] if has_priced else None
    net_dec: Optional[Decimal] = stats["net_savings_dec"] if has_priced else None
    baseline_dec: Decimal = stats["uncached_baseline_dec"]
    roi_pct_dec: Optional[Decimal] = None
    if has_priced and net_dec is not None and baseline_dec > _ZERO:
        roi_pct_dec = (net_dec / baseline_dec) * _HUNDRED

    grade = _cache_grade(cacheable, cache_write, hit_pct_dec, net_dec)

    payload: Dict[str, Any] = {}
    if name_key is not None:
        payload[name_key] = name_value
    payload.update(
        {
            "cacheable_tokens": cacheable,
            "cache_read_tokens": cache_read,
            "cache_write_tokens": cache_write,
            "cache_hit_pct": _dec_to_opt_float(hit_pct_dec, 4),
            "write_amortization_ratio": _dec_to_opt_float(amort_dec, 4),
            "gross_read_savings_usd": _dec_to_opt_float(gross_dec, 6),
            "write_premium_usd": _dec_to_opt_float(premium_dec, 6),
            "net_savings_usd": _dec_to_opt_float(net_dec, 6),
            "net_roi_pct": _dec_to_opt_float(roi_pct_dec, 4),
            "grade": grade,
        }
    )
    return payload


def _accumulate_cache_stats(
    stats: Dict[str, Any],
    inp: int,
    cache_read: int,
    cache_write: int,
    total_tokens: int,
    priced: bool,
    gross_dec: Decimal,
    premium_dec: Decimal,
    net_dec: Decimal,
    baseline_dec: Decimal,
) -> None:
    stats["cacheable_tokens"] += inp + cache_read
    stats["cache_read_tokens"] += cache_read
    stats["cache_write_tokens"] += cache_write
    if priced:
        stats["priced_records"] += 1
        stats["gross_read_savings_dec"] += gross_dec
        stats["write_premium_dec"] += premium_dec
        stats["net_savings_dec"] += net_dec
        stats["uncached_baseline_dec"] += baseline_dec
    else:
        stats["unpriced_records"] += 1
        stats["unpriced_tokens"] += total_tokens


def analyze_cache_efficiency(
    records: Sequence[Dict[str, Any]],
    rates_table: Optional[Dict[str, Any]] = None,
    *,
    anonymize: bool = False,
) -> Dict[str, Any]:
    """Compute an offline exact-Decimal prompt-cache ROI and write-amortization scorecard."""
    anon = bool(anonymize)
    rates_dict: Optional[Dict[str, Any]] = rates_table if isinstance(rates_table, dict) else None

    overall_stats = _new_cache_stats()
    tool_buckets: Dict[str, Dict[str, Any]] = {}
    model_buckets: Dict[str, Dict[str, Any]] = {}
    total_records = 0

    if _is_record_sequence(records):
        from . import outcomes

        for record in records:
            if not isinstance(record, dict):
                continue
            parts = _parse_cache_record_tokens(record)
            if parts is None:
                continue
            inp, out, cache_read, cache_write, reasoning = parts
            total_tokens = inp + out + cache_read + cache_write + reasoning
            total_records += 1

            raw_source = record.get("source")
            tool_key = raw_source.strip() if isinstance(raw_source, str) and raw_source.strip() else "unknown"
            raw_model = record.get("model")
            model_key = raw_model.strip() if isinstance(raw_model, str) and raw_model.strip() else "unknown"

            priced = False
            gross_dec = _ZERO
            premium_dec = _ZERO
            net_dec = _ZERO
            baseline_dec = _ZERO

            if rates_dict is not None and isinstance(raw_model, str) and raw_model.strip():
                checked = _validate_rate_entry(outcomes._record_rates(record, rates_dict))
                if checked is None and model_key != raw_model:
                    checked = _validate_rate_entry(
                        outcomes._record_rates(dict(record, model=model_key), rates_dict)
                    )
                if checked is not None:
                    in_rate, _out_rate, cr_rate, cw_rate, _reas_rate = checked
                    missing_required = (
                        (cache_read > 0 and (in_rate is None or cr_rate is None))
                        or (cache_write > 0 and (in_rate is None or cw_rate is None))
                        or (inp > 0 and in_rate is None)
                    )
                    if not missing_required:
                        in_r = _ZERO if in_rate is None else in_rate
                        if cache_read > 0 and cr_rate is not None:
                            gross_dec = (in_r - cr_rate) * Decimal(cache_read) / _MILLION
                        if cache_write > 0 and cw_rate is not None:
                            premium_dec = (cw_rate - in_r) * Decimal(cache_write) / _MILLION
                        net_dec = gross_dec - premium_dec
                        baseline_dec = Decimal(inp + cache_read + cache_write) * in_r / _MILLION
                        if (
                            gross_dec.is_finite()
                            and premium_dec.is_finite()
                            and net_dec.is_finite()
                            and baseline_dec.is_finite()
                        ):
                            priced = True

            _accumulate_cache_stats(
                overall_stats, inp, cache_read, cache_write, total_tokens,
                priced, gross_dec, premium_dec, net_dec, baseline_dec,
            )
            t_stats = tool_buckets.setdefault(tool_key, _new_cache_stats())
            _accumulate_cache_stats(
                t_stats, inp, cache_read, cache_write, total_tokens,
                priced, gross_dec, premium_dec, net_dec, baseline_dec,
            )
            m_stats = model_buckets.setdefault(model_key, _new_cache_stats())
            _accumulate_cache_stats(
                m_stats, inp, cache_read, cache_write, total_tokens,
                priced, gross_dec, premium_dec, net_dec, baseline_dec,
            )

    def _build_rows(
        buckets: Dict[str, Dict[str, Any]],
        *,
        name_key: str,
        anon_prefix: str,
    ) -> List[Dict[str, Any]]:
        if anon:
            ordered = sorted(
                buckets.items(),
                key=lambda kv: (-kv[1]["cache_read_tokens"], kv[0]),
            )
            return [
                _finalize_cache_bucket(
                    stats,
                    name_key=name_key,
                    name_value=f"{anon_prefix} {_alpha_label(idx)}",
                )
                for idx, (_raw, stats) in enumerate(ordered)
            ]
        display_entries = [
            (_cache_group_label(raw), raw, stats) for raw, stats in buckets.items()
        ]
        display_entries.sort(key=lambda item: (-item[2]["cache_read_tokens"], item[0], item[1]))
        return [
            _finalize_cache_bucket(stats, name_key=name_key, name_value=label)
            for label, _raw, stats in display_entries
        ]

    priced_records = int(overall_stats["priced_records"])
    unpriced_records = int(overall_stats["unpriced_records"])
    unpriced_tokens = int(overall_stats["unpriced_tokens"])
    complete = rates_dict is not None and priced_records > 0 and unpriced_records == 0

    return {
        "schema": _CACHE_SCHEMA,
        "anonymized": anon,
        "complete": complete,
        "total_records": total_records,
        "priced_records": priced_records,
        "unpriced_records": unpriced_records,
        "unpriced_tokens": unpriced_tokens,
        "overall": _finalize_cache_bucket(overall_stats),
        "by_tool": _build_rows(tool_buckets, name_key="tool", anon_prefix="Tool"),
        "by_model": _build_rows(model_buckets, name_key="model", anon_prefix="Model"),
    }


def _md_cache_cell(value: Any, *, fallback: str = "-") -> str:
    if value is None:
        return fallback
    cleaned = _redact_embedded_paths(_strip_ansi_bidi_ctrl(str(value)))
    cleaned = cleaned.replace("`", "")
    cleaned = _WS_RE.sub(" ", cleaned).strip()
    if not cleaned:
        return fallback
    return cleaned.replace("\\", "\\\\").replace("|", "\\|")


def _md_cache_usd(value: Any, *, fallback: str) -> str:
    fval = _safe_finite_float(value)
    if fval is None:
        return fallback
    if fval == 0.0:
        return "$0.00"
    sign = "-" if fval < 0.0 else ""
    mag = abs(fval)
    if mag < 0.0001:
        return f"{sign}${mag:,.6f}"
    if mag < 0.01:
        return f"{sign}${mag:,.4f}"
    return f"{sign}${mag:,.2f}"


def _md_cache_pct(value: Any, *, fallback: str) -> str:
    fval = _safe_finite_float(value)
    if fval is None:
        return fallback
    return f"{fval:.1f}%"


def _md_cache_ratio(value: Any, *, fallback: str) -> str:
    fval = _safe_finite_float(value)
    if fval is None or fval < 0.0:
        return fallback
    return f"{fval:.2f}x"


def _md_cache_grade(value: Any, *, is_zh: bool, fallback: str) -> str:
    if value is None:
        return fallback
    code = _strip_ansi_bidi_ctrl(str(value)).lower()
    mapping = _CACHE_GRADE_ZH if is_zh else _CACHE_GRADE_EN
    if code in mapping:
        return mapping[code]
    return _md_cache_cell(value, fallback=fallback)


def _normalize_max_rows(max_rows: Any) -> int:
    if isinstance(max_rows, bool) or not isinstance(max_rows, int) or max_rows <= 0:
        return 10
    return min(max_rows, 100)


def _clean_cache_en(text: str) -> str:
    return text.encode("cp1252", errors="replace").decode("cp1252")


def render_cache_efficiency_markdown(
    report: Dict[str, Any],
    *,
    lang: str = "en",
    max_rows: int = 10,
) -> str:
    """Render an ``analyze_cache_efficiency`` report as a bilingual Markdown scorecard."""
    is_zh = isinstance(lang, str) and lang.strip().lower().startswith("zh")
    dash = "—" if is_zh else "-"
    limit = _normalize_max_rows(max_rows)
    title_base = "### 提示词缓存 ROI 评分卡" if is_zh else "### Prompt Cache ROI Scorecard"
    no_data_label = _CACHE_GRADE_ZH["no_data"] if is_zh else _CACHE_GRADE_EN["no_data"]

    if not isinstance(report, dict):
        body = "暂无可用于评分的缓存使用数据。" if is_zh else "No cache usage data available to score."
        return f"{title_base} [{no_data_label}]\n\n{body}"

    overall = _sub(report, "overall")
    raw_tools = report.get("by_tool")
    raw_models = report.get("by_model")
    tool_rows = [r for r in raw_tools if isinstance(r, dict)] if isinstance(raw_tools, list) else []
    model_rows = [r for r in raw_models if isinstance(r, dict)] if isinstance(raw_models, list) else []

    total_records = _count(report.get("total_records"))
    cacheable = _count(overall.get("cacheable_tokens"))
    cache_write = _count(overall.get("cache_write_tokens"))
    grade_label = _md_cache_grade(overall.get("grade"), is_zh=is_zh, fallback=no_data_label)

    is_empty = (not overall and not tool_rows and not model_rows) or (
        total_records == 0
        and cacheable == 0
        and cache_write == 0
        and not tool_rows
        and not model_rows
    )
    if is_empty:
        body = "暂无可用于评分的缓存使用数据。" if is_zh else "No cache usage data available to score."
        return f"{title_base} [{no_data_label}]\n\n{body}"

    lines = [f"{title_base} [{grade_label}]", ""]

    hit_txt = _md_cache_pct(overall.get("cache_hit_pct"), fallback=dash)
    ratio_txt = _md_cache_ratio(overall.get("write_amortization_ratio"), fallback=dash)
    net_fval = _safe_finite_float(overall.get("net_savings_usd"))
    if net_fval is None:
        net_txt = "未定价" if is_zh else "unpriced"
    else:
        net_txt = _md_cache_usd(net_fval, fallback=dash)
    roi_fval = _safe_finite_float(overall.get("net_roi_pct"))

    if is_zh:
        summary_parts = [
            f"**命中率：** {hit_txt}",
            f"**写回读比：** {ratio_txt}",
            f"**净省金额：** {net_txt}",
        ]
        if roi_fval is not None:
            summary_parts.append(f"**净 ROI：** {roi_fval:.1f}%")
        lines.append(" · ".join(summary_parts))
    else:
        summary_parts = [
            f"**Hit rate:** {hit_txt}",
            f"**Write ratio:** {ratio_txt}",
            f"**Net saved:** {net_txt}",
        ]
        if roi_fval is not None:
            summary_parts.append(f"**Net ROI:** {roi_fval:.1f}%")
        lines.append(" | ".join(summary_parts))

    unpriced_records = _count(report.get("unpriced_records"))
    unpriced_tokens = _count(report.get("unpriced_tokens"))
    complete = bool(report.get("complete"))
    if not complete or unpriced_records > 0 or unpriced_tokens > 0 or net_fval is None:
        if unpriced_records > 0 or unpriced_tokens > 0:
            desc_parts = []
            if unpriced_records > 0:
                desc_parts.append(f"{unpriced_records:,} 条记录" if is_zh else f"{unpriced_records:,} record(s)")
            if unpriced_tokens > 0:
                desc_parts.append(f"{unpriced_tokens:,} 个 token" if is_zh else f"{unpriced_tokens:,} token(s)")
            joined = "、".join(desc_parts) if is_zh else ", ".join(desc_parts)
            if is_zh:
                lines.append(f"> 定价提示：存在未完整定价的缓存用量（{joined}），金额指标仅反映已定价子集或暂不可用。")
            else:
                lines.append(f"> Incomplete pricing: {joined} missing required cache rates; USD metrics exclude unpriced usage.")
        else:
            if is_zh:
                lines.append("> 定价提示：未提供完整费率表，金额指标暂不可用。")
            else:
                lines.append("> Incomplete pricing: rate table missing or incomplete; USD metrics unavailable.")

    def _append_table(heading: str, rows: List[Dict[str, Any]], key_order: Tuple[str, ...]) -> None:
        if not rows:
            return
        lines.append("")
        lines.append(heading)
        lines.append("")
        if is_zh:
            lines.append("| 名称 | 命中率 | 写回读比 | 净省金额 | 评级 |")
        else:
            lines.append("| Name | Hit Rate | Write Ratio | Net Saved | Grade |")
        lines.append("| :--- | ---: | ---: | ---: | :---: |")
        for row in rows[:limit]:
            raw_name = None
            for k in key_order:
                if row.get(k) is not None and row.get(k) != "":
                    raw_name = row.get(k)
                    break
            name_cell = _md_cache_cell(raw_name, fallback=dash)
            hit_cell = _md_cache_cell(_md_cache_pct(row.get("cache_hit_pct"), fallback=dash), fallback=dash)
            ratio_cell = _md_cache_cell(_md_cache_ratio(row.get("write_amortization_ratio"), fallback=dash), fallback=dash)
            row_net = _safe_finite_float(row.get("net_savings_usd"))
            net_cell = (
                ("未定价" if is_zh else "unpriced")
                if row_net is None
                else _md_cache_cell(_md_cache_usd(row_net, fallback=dash), fallback=dash)
            )
            grade_cell = _md_cache_cell(_md_cache_grade(row.get("grade"), is_zh=is_zh, fallback=dash), fallback=dash)
            lines.append(f"| {name_cell} | {hit_cell} | {ratio_cell} | {net_cell} | {grade_cell} |")

    _append_table("#### 按工具" if is_zh else "#### By Tool", tool_rows, ("tool", "name"))
    _append_table("#### 按模型" if is_zh else "#### By Model", model_rows, ("model", "name"))

    output = "\n".join(lines)
    return output if is_zh else _clean_cache_en(output)
