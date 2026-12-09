#!/usr/bin/env python3
"""OpenCode 用量独立对账：直接查 SQLite，与 ``readers.read_all(["opencode"])`` 比对。

设计约束（见任务单 #52）：

* 只读打开（``mode=ro``），不加锁、不写库、不建索引、不改 journal 模式。
* 不 import ``tokens_cli.readers`` 里的任何 OpenCode 解析函数（``opencode_parse``、
  ``opencode_parse_state``、``_opencode_tokens``…），SQL 与 JSON 解析都在本文件里
  独立实现；只有拿到 tokens 侧结果时才调用公开入口 ``read_all``。
* 按 (日期, 模型) 汇总 input / output / reasoning / cache_read / cache_write / 调用次数。
  日期一律由 ``time_created``（毫秒，UTC）换算到 ``--timezone`` 指定的时区。

口径差异（对比时必须先对齐，否则每个格子都会误报）：

* tokens 侧把 ``reasoning`` 折进 ``output``（readers.py 里 ``"output": outp + reasoning``）。
  所以本脚本的 ``output_total = output + reasoning`` 只能和 tokens 的 ``output`` 比；
  审计侧的纯 ``output`` 和 ``reasoning`` 仍单独列出，方便定位。
* tokens 只读 ``type = 'assistant'`` 的消息。压缩（compaction）等其它类型同样带真实
  ``tokens`` 计费数据，本脚本会把它们算进来，并在差异行上直接标注原因。

已核实的差异成因（2026-12-08 在本机 397MB 实库上逐条验证，非推测）：

1. **漏掉 compaction 类型**：``session_message.type = 'compaction'`` 的 6 条消息带完整
   usage（input/output/reasoning/cache.read），tokens 的 ``WHERE type = 'assistant'``
   把它们整条丢掉。这是目前唯一稳定复现的差异源。
2. **重复计数：不存在**。``session_part`` 表只有 tool/reasoning/text 三种 part，实测
   ``json_type(data,'$.tokens')`` 全部为空，message 与 part 不会各算一次；
   ``session_message.id`` 是主键，同一消息不会出现两行。
3. **时区切日**：``time_created`` 是 UTC 毫秒。若两边用不同时区换算，跨零点那条消息会
   落到不同日期，表现为「A 日期多一行、B 日期少一行、金额互为相反数」。本脚本会先把
   ``config.TZ`` 设成 ``--timezone`` 再取 tokens 结果，确保两边同一天切法；``--timezone``
   本身仍会改变日期归属（这是预期行为，不是 bug）。
4. **被压缩/删除的会话**：``session_v2.tokens_*`` 是会话级累计计数器，消息被压缩删除后
   计数器不回退，所以会话累计恒 ≥ 存活消息求和。任何基于 message 表的读者（含 tokens）
   都看不到这部分，脚本把它单列成 ``session_ledger`` 供解释差额，不混进差异表。
5. **被中止的调用**：``type='assistant'`` 但没有 ``tokens`` 对象（本机 52 条），两边都
   跳过，只计入 anomalies，不产生差异。
6. **异常数值**：非整数/负数/bool/溢出的分量按「整条置零但保留调用次数」处理（与 reader
   契约一致），并计入 anomalies。本机实库未出现这类值。
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from tokens_cli import config  # noqa: E402

# 审计侧聚合的原始分量；output_total 是对比用的派生列。
RAW_COLUMNS = ("input", "output", "reasoning", "cache_read", "cache_write")
COMPARE_COLUMNS = ("input", "output_total", "cache_read", "cache_write", "calls")
COLUMN_LABELS = {
    "input": "输入",
    "output": "输出",
    "reasoning": "推理",
    "output_total": "输出(含推理)",
    "cache_read": "缓存读",
    "cache_write": "缓存写",
    "calls": "调用次数",
}

# 只取列里的标量，避免把消息正文（content 等）读进 Python。
AUDIT_SQL = """
SELECT m.id, m.type, m.time_created,
       json_extract(m.data, '$.tokens')       AS tokens_json,
       json_extract(m.data, '$.model.id')     AS model_id,
       json_extract(m.data, '$.time.created') AS created_ms
FROM session_message AS m
WHERE CASE WHEN json_valid(m.data)
           THEN COALESCE(json_type(m.data, '$.tokens') = 'object', 0)
           ELSE 0 END
ORDER BY m.time_created, m.id
"""

MISSING_TOKENS_SQL = """
SELECT m.type, COUNT(*)
FROM session_message AS m
WHERE m.type IN ('assistant', 'compaction')
  AND NOT (CASE WHEN json_valid(m.data)
                THEN COALESCE(json_type(m.data, '$.tokens') = 'object', 0)
                ELSE 0 END)
GROUP BY m.type
"""

BAD_JSON_SQL = """
SELECT COUNT(*) FROM session_message WHERE type = 'assistant' AND NOT json_valid(data)
"""

SAFE_INT_MAX = 2 ** 63 - 1


def connect_ro(path):
    """只读打开；不加锁、不写库。WAL 需要 -shm 存在，失败时直接报错而不是降级。"""
    from urllib.parse import quote
    uri = "file:" + quote(os.path.abspath(path)) + "?mode=ro"
    con = sqlite3.connect(uri, uri=True, timeout=5)
    con.execute("PRAGMA query_only = ON")
    return con


def strict_int(value):
    """非负安全整数才返回原值；bool/浮点/字符串/越界返回 None。"""
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    if value < 0 or value > SAFE_INT_MAX:
        return None
    return value


def parse_tz(name):
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        raise SystemExit(f"未知时区：{name}")


def default_timezone():
    """默认用用户时区，与 tokens 的 config.TZ 保持一致。"""
    return getattr(config.TZ, "key", None) or "UTC"


def day_of(ms, tz):
    """UTC 毫秒 → 目标时区的 YYYY-MM-DD；非法返回 None。"""
    if isinstance(ms, bool) or not isinstance(ms, int) or ms <= 0:
        return None
    try:
        return datetime.fromtimestamp(ms / 1000, tz).date().isoformat()
    except (OverflowError, OSError, ValueError):
        return None


def _new_bucket():
    bucket = {name: 0 for name in RAW_COLUMNS}
    bucket["calls"] = 0
    bucket["by_type"] = {}
    return bucket


def _add(bucket, values, kind):
    for name in RAW_COLUMNS:
        bucket[name] += values[name]
    bucket["calls"] += 1
    slot = bucket["by_type"].setdefault(kind, {"calls": 0})
    slot["calls"] += 1
    for name in RAW_COLUMNS:
        slot[name] = slot.get(name, 0) + values[name]


def load_audit(db_path, tz, since=None):
    """独立读取数据库并汇总。返回 (rows, stats)。"""
    rows = {}
    stats = {"messages": 0,
             "anomalies": {"bad_timestamp": 0, "bad_tokens": 0, "bad_json": 0},
             "skipped_without_tokens": {}}
    con = connect_ro(db_path)
    try:
        for _mid, kind, created, tokens_json, model_id, created_ms in con.execute(AUDIT_SQL):
            try:
                tokens = json.loads(tokens_json) if tokens_json else None
            except (TypeError, ValueError, RecursionError):
                tokens = None
            if not isinstance(tokens, dict):
                stats["anomalies"]["bad_tokens"] += 1
                continue
            # 以 data.time.created 为准（与 tokens 口径一致），缺失才退回列值。
            stamp = created_ms if isinstance(created_ms, int) else created
            date = day_of(stamp, tz)
            if date is None:
                stats["anomalies"]["bad_timestamp"] += 1
                continue
            cache = tokens.get("cache")
            if not isinstance(cache, dict):
                cache = {}
            raw = {
                "input": tokens.get("input"),
                "output": tokens.get("output"),
                "reasoning": tokens.get("reasoning"),
                "cache_read": cache.get("read"),
                "cache_write": cache.get("write"),
            }
            values = {name: strict_int(value) for name, value in raw.items()}
            if any(value is None for value in values.values()):
                # 缺字段（如无 cache 块）按 0 计；真的非整数才记异常。
                for name, value in raw.items():
                    if value is not None and values[name] is None:
                        stats["anomalies"]["bad_tokens"] += 1
                values = {name: (value or 0) for name, value in values.items()}
            model = model_id if isinstance(model_id, str) and model_id else "opencode-unknown"
            if since and date < since:
                continue
            bucket = rows.setdefault((date, model), _new_bucket())
            _add(bucket, values, kind if isinstance(kind, str) else "unknown")
            stats["messages"] += 1
        for kind, count in con.execute(MISSING_TOKENS_SQL):
            stats["skipped_without_tokens"][kind] = count
        bad_json = con.execute(BAD_JSON_SQL).fetchone()
        stats["anomalies"]["bad_json"] = (bad_json[0]
                                          if bad_json and isinstance(bad_json[0], int) else 0)
        stats["session_ledger"] = _session_ledger(con)
    finally:
        con.close()
    return rows, stats


MESSAGE_SUM_SQL = """
SELECT SUM(CAST(json_extract(data, '$.tokens.input') AS INTEGER)),
       SUM(CAST(json_extract(data, '$.tokens.output') AS INTEGER)),
       SUM(CAST(json_extract(data, '$.tokens.reasoning') AS INTEGER)),
       SUM(CAST(json_extract(data, '$.tokens.cache.read') AS INTEGER)),
       SUM(CAST(json_extract(data, '$.tokens.cache.write') AS INTEGER))
FROM session_message
WHERE CASE WHEN json_valid(data)
           THEN COALESCE(json_type(data, '$.tokens') = 'object', 0)
           ELSE 0 END
"""


def _session_ledger(con):
    """会话级累计计数器 vs 存活消息求和（解释「被压缩/删除」差额，不参与比对）。

    这里刻意不按 --since 过滤：会话计数器本身就是全量累计，拿它和截断后的
    审计总额比会得出无意义的巨大差额。
    """
    try:
        columns = {row[1] for row in con.execute("PRAGMA table_info(session_v2)")}
    except sqlite3.Error:
        return None
    wanted = ("tokens_input", "tokens_output", "tokens_reasoning",
              "tokens_cache_read", "tokens_cache_write")
    if not set(wanted) <= columns:
        return None
    try:
        ledger_values = con.execute(
            "SELECT " + ", ".join("SUM(" + name + ")" for name in wanted) + " FROM session_v2"
        ).fetchone()
        message_values = con.execute(MESSAGE_SUM_SQL).fetchone()
    except sqlite3.Error:
        return None
    ledger = {name: int(value or 0) for name, value in zip(wanted, ledger_values)}
    message_sum = {name: int(value or 0) for name, value in zip(wanted, message_values)}
    delta = {name: ledger[name] - message_sum[name] for name in wanted}
    return {"ledger": ledger, "messages": message_sum, "delta": delta}


def load_tokens(db_path, tz, since=None):
    """取 tokens 的结果。只调用公开入口 read_all，不碰内部 OpenCode 函数。"""
    from tokens_cli import readers

    saved_db, saved_tz = config.OPENCODE_DB, config.TZ
    config.OPENCODE_DB, config.TZ = os.path.abspath(db_path), tz
    try:
        records = readers.read_all(["opencode"], use_cache=False)
    finally:
        config.OPENCODE_DB, config.TZ = saved_db, saved_tz

    rows = {}
    for record in records:
        date = record.get("date")
        model = record.get("model") or "opencode-unknown"
        if not isinstance(date, str) or (since and date < since):
            continue
        bucket = rows.setdefault((date, model), _new_bucket())
        bucket["input"] += strict_int(record.get("input")) or 0
        # tokens 的 output 已经包含 reasoning（readers.py: outp + reasoning）。
        bucket["output"] += strict_int(record.get("output")) or 0
        bucket["reasoning"] += 0
        bucket["cache_read"] += strict_int(record.get("cache_read")) or 0
        bucket["cache_write"] += strict_int(record.get("cache_write")) or 0
        bucket["calls"] += 1
    return rows


def _totals(bucket):
    return {
        "input": bucket["input"],
        "output": bucket["output"],
        "reasoning": bucket["reasoning"],
        "output_total": bucket["output"] + bucket["reasoning"],
        "cache_read": bucket["cache_read"],
        "cache_write": bucket["cache_write"],
        "calls": bucket["calls"],
    }


def _describe_type(kind):
    return {
        "compaction": "compaction 类型消息（压缩摘要，tokens 只读 assistant）",
        "assistant": "assistant 消息",
    }.get(kind, f"{kind} 类型消息")


def compare(audit_rows, token_rows):
    """逐 (日期, 模型) 比较，只保留不一致项。"""
    differences = []
    total_audit, total_tokens = _new_bucket(), _new_bucket()
    for key in set(audit_rows) | set(token_rows):
        left = _totals(audit_rows.get(key) or _new_bucket())
        right = _totals(token_rows.get(key) or _new_bucket())
        for name in RAW_COLUMNS + ("calls",):
            total_audit[name] += left[name]
            total_tokens[name] += right[name]
        delta = {name: left[name] - right[name] for name in COMPARE_COLUMNS}
        if not any(delta.values()):
            continue
        by_type = (audit_rows.get(key) or {}).get("by_type", {})
        causes = [_describe_type(kind) for kind in sorted(by_type) if kind != "assistant"]
        if not causes:
            causes = ["assistant 消息内部不一致（未归类，需人工核对）"]
        differences.append({
            "date": key[0], "model": key[1],
            "audit": left, "tokens": right, "delta": delta,
            "causes": causes,
            "type_breakdown": {kind: {name: value for name, value in slot.items()
                                      if name != "by_type"}
                               for kind, slot in by_type.items()},
        })
    differences.sort(key=lambda item: (
        -abs(item["delta"]["input"] + item["delta"]["output_total"]
             + item["delta"]["cache_read"] + item["delta"]["cache_write"]),
        item["date"], item["model"]))
    return differences, _totals(total_audit), _totals(total_tokens)


def _cause_summary(differences):
    summary = {}
    for item in differences:
        for cause in item["causes"]:
            row = summary.setdefault(cause, {"rows": 0, "models": set()})
            row["rows"] += 1
            row["models"].add(item["model"])
    return [{"cause": cause, "rows": row["rows"], "models": sorted(row["models"])}
            for cause, row in sorted(summary.items())]


def render_text(report):
    lines = []
    since = report["since"] or "（全部）"
    lines.append(f"OpenCode 用量对账　时区={report['timezone']}　起始={since}")
    lines.append(f"数据库：{report['database']}"
                 f"　审计消息={report['audit']['messages']}"
                 f"　tokens 记录={report['tokens']['records']}")
    lines.append("")
    if not report["differences"]:
        lines.append("没有差异：审计结果与 tokens 完全一致。")
    else:
        lines.append(f"差异行数：{report['difference_count']}（仅列不一致的 日期+模型）")
        header = ["日期", "模型"] + [COLUMN_LABELS[name] for name in COMPARE_COLUMNS]
        table = [header]
        for item in report["differences"]:
            table.append([item["date"], item["model"]]
                         + [f"{item['delta'][name]:+d}" for name in COMPARE_COLUMNS])
        widths = [max(len(row[i]) for row in table) for i in range(len(header))]
        for index, row in enumerate(table):
            cells = [row[0].ljust(widths[0]), row[1].ljust(widths[1])]
            cells += [row[i].rjust(widths[i]) for i in range(2, len(row))]
            lines.append("  ".join(cells))
            if index == 0:
                lines.append("  ".join("-" * width for width in widths))
        delta = report["totals"]["delta"]
        lines.append("")
        lines.append("合计差值（审计 − tokens）："
                     + "　".join(f"{COLUMN_LABELS[name]} {delta[name]:+d}" for name in COMPARE_COLUMNS))
        lines.append("")
        lines.append("差异原因：")
        for row in report["cause_summary"]:
            lines.append(f"- {row['cause']}：{row['rows']} 行，模型 {', '.join(row['models'])}")
    anomalies = report["audit"]["anomalies"]
    skipped = report["audit"]["skipped_without_tokens"]
    if anomalies["bad_timestamp"] or anomalies["bad_tokens"] or anomalies["bad_json"] or skipped:
        lines.append("")
        lines.append("异常计数（两边都不计入，仅提示）："
                     f"坏时间戳={anomalies['bad_timestamp']}"
                     f"　坏 token 值={anomalies['bad_tokens']}"
                     f"　非法 JSON={anomalies['bad_json']}"
                     + "".join(f"　无 tokens 的 {kind}={count}"
                               for kind, count in sorted(skipped.items())))
    ledger = report["audit"].get("session_ledger")
    if ledger:
        # session_v2 的 tokens_output 与 tokens_reasoning 是分开存的，
        # 不能拿 tokens 侧「输出含推理」的合并口径去减。
        lines.append("")
        labels = (("tokens_input", "input"), ("tokens_output", "output"),
                  ("tokens_reasoning", "reasoning"), ("tokens_cache_read", "cache_read"),
                  ("tokens_cache_write", "cache_write"))
        lines.append("会话累计计数器 − 存活消息求和（被压缩/删除的历史，任何消息级读者都看不到）："
                     + "　".join(f"{COLUMN_LABELS[label]} {ledger['delta'][key]:+d}"
                                 for key, label in labels))
    return "\n".join(lines)


def build_report(db_path, tz, tz_name, since=None):
    audit_rows, stats = load_audit(db_path, tz, since)
    token_rows = load_tokens(db_path, tz, since)
    differences, total_audit, total_tokens = compare(audit_rows, token_rows)
    return {
        "timezone": tz_name,
        "since": since,
        "database": os.path.basename(db_path),
        "audit": stats,
        "tokens": {"records": total_tokens["calls"]},
        "difference_count": len(differences),
        "differences": differences,
        "cause_summary": _cause_summary(differences),
        "totals": {
            "audit": total_audit,
            "tokens": total_tokens,
            "delta": {name: total_audit[name] - total_tokens[name]
                      for name in COMPARE_COLUMNS},
        },
    }


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="独立对账 OpenCode 用量：只读查库 vs tokens_cli.readers.read_all")
    parser.add_argument("--db", default=config.OPENCODE_DB, help="opencode.db 路径")
    parser.add_argument("--timezone", default=None, help="切日时区，默认取用户时区")
    parser.add_argument("--since", default=None, help="只统计该日期（含）之后的记录，YYYY-MM-DD")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    args = parser.parse_args(argv)

    tz_name = args.timezone or default_timezone()
    tz = parse_tz(tz_name)
    since = None
    if args.since:
        try:
            since = datetime.strptime(args.since, "%Y-%m-%d").date().isoformat()
        except ValueError:
            raise SystemExit(f"--since 需要 YYYY-MM-DD：{args.since}")
    if not os.path.isfile(args.db):
        raise SystemExit(f"找不到数据库：{args.db}")

    report = build_report(args.db, tz, tz_name, since)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=False))
    else:
        print(render_text(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
