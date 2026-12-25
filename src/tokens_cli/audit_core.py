"""Pure finding extraction and efficiency diagnostics for aggregated usage diffs."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
import math
import re
from typing import Any, Dict, List, Optional, Tuple

_SAFE_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._+-]{0,63}")
_CTRL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]+")
_WS_RE = re.compile(r"\s+")
_SEVERITY_RANK = {"high": 0, "medium": 1, "low": 2}
_SCOPE_RANK = {"model": 0, "source": 1, "project": 2}
_MILLION = Decimal(1_000_000)
_HUNDRED = Decimal(100)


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
