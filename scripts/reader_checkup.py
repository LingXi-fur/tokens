#!/usr/bin/env python3
"""Read-only reader check-up for Gemini CLI, OpenCode and Antigravity.

The script compares each reader's records with an independent sum taken from
the same local store, and lists field/event names that carried usage but are
not handled.  It prints only counts, dates, field names and token totals —
never message text, paths, prompts or session ids.
"""
from __future__ import annotations

import argparse
import collections
import glob
import importlib.util
import json
import os
import sqlite3
import subprocess
import sys
from datetime import date, datetime, timedelta
from urllib.parse import quote

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if os.path.join(ROOT, "src") not in sys.path:
    sys.path.insert(0, os.path.join(ROOT, "src"))

from tokens_cli import antigravity_usage as ag  # noqa: E402
from tokens_cli import config, readers  # noqa: E402


# ---- minimal, independent protobuf reader (Antigravity) --------------------
def _varint(buf, pos):
    value = shift = 0
    while True:
        if pos >= len(buf) or shift >= 70:
            raise ValueError("bad varint")
        byte = buf[pos]
        pos += 1
        value |= (byte & 0x7F) << shift
        if byte < 0x80:
            return value, pos
        shift += 7


def _fields(buf):
    pos = 0
    while pos < len(buf):
        key, pos = _varint(buf, pos)
        field, wire = key >> 3, key & 7
        if not field:
            raise ValueError("field 0")
        if wire == 0:
            value, pos = _varint(buf, pos)
        elif wire == 2:
            size, pos = _varint(buf, pos)
            value = buf[pos:pos + size]
            if pos + size > len(buf):
                raise ValueError("truncated")
            pos += size
        elif wire == 1:
            value = buf[pos:pos + 8]
            pos += 8
        elif wire == 5:
            value = buf[pos:pos + 4]
            pos += 4
        else:
            raise ValueError("wire")
        yield field, wire, value


def _usage(blob):
    inp = outp = cached = 0
    extra = collections.Counter()
    for field, wire, value in _fields(blob):
        if wire != 0:
            continue
        if field == 2:
            inp = value
        elif field == 3:
            outp = value
        elif field == 5:
            cached = value
        else:
            extra[field] += 1
    return inp, outp, cached, extra


def _gen_row(blob):
    outer = None
    for field, wire, value in _fields(blob):
        if field == 1 and wire == 2:
            outer = value
            break
    if outer is None:
        return None
    usage = model = None
    kv = {}
    extra = collections.Counter()
    for field, wire, value in _fields(outer):
        if wire != 2:
            extra[field] += 1
            continue
        if field == 4:
            usage = value
        elif field == 19:
            try:
                model = value.decode("utf-8")
            except UnicodeDecodeError:
                model = None
        elif field == 20:
            name = val = None
            for f, w, v in _fields(value):
                if f == 1 and w == 2:
                    name = v.decode("utf-8", "replace")
                elif f == 2 and w == 2:
                    val = v
            if name is not None:
                kv[name] = val
        else:
            extra[field] += 1
    if usage is None:
        return None
    return usage, model, kv, extra


def _connect_ro(path):
    uri = "file:" + quote(os.path.abspath(path)) + "?mode=ro"
    return sqlite3.connect(uri, uri=True, timeout=2)


def _day(stamp):
    return readers._to_local_date(stamp)


# ---- per-source collectors --------------------------------------------------
def check_gemini(since30):
    files = readers.gemini_files()
    result = {
        "files": len(files), "records": 0, "skipped": 0,
        "skip_reasons": collections.Counter(),
        "message_types": collections.Counter(),
        "top_level_fields": collections.Counter(),
        "token_keys": collections.Counter(),
        "usage_fields": collections.Counter(),
        "reader_by_day": collections.Counter(),
        "record_days": collections.Counter(),
        "raw_by_day": collections.Counter(),
    }
    for path in files:
        try:
            records, partial = readers.gemini_parse_state(path)
        except (OSError, readers.CorruptSourceFile):
            result["skipped"] += 1
            result["skip_reasons"]["file_unreadable"] += 1
            continue
        result["skipped"] += partial
        if partial:
            result["skip_reasons"]["partial_messages"] += partial
        for record in records:
            day = record.get("date")
            if day and day >= since30:
                result["records"] += 1
                result["record_days"][day] += 1
                result["reader_by_day"][day] += int(record.get("total") or 0)
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as handle:
                data = json.load(handle)
        except (OSError, ValueError, RecursionError):
            continue
        if not isinstance(data, dict):
            continue
        result["top_level_fields"].update(data.keys())
        for message in data.get("messages") or []:
            if not isinstance(message, dict):
                continue
            kind = message.get("type")
            result["message_types"][kind] += 1
            tokens = message.get("tokens")
            if not isinstance(tokens, dict):
                continue
            result["token_keys"].update(tokens.keys())
            for key in ("input", "output", "cached", "thoughts", "tool"):
                if key in tokens:
                    result["usage_fields"][key] += 1
            if kind != "gemini":
                continue
            stamp = message.get("timestamp")
            day = _day(stamp)
            if not day or day < since30:
                continue
            inp = tokens.get("input", 0)
            outp = tokens.get("output", 0)
            cached = tokens.get("cached", 0)
            thoughts = tokens.get("thoughts", 0)
            tool = tokens.get("tool", 0)
            total = tokens.get("total") or (inp + outp + cached + thoughts + tool)
            if all(isinstance(v, int) and not isinstance(v, bool) and v >= 0
                   for v in (inp, outp, cached, thoughts, tool, total)):
                result["raw_by_day"][day] += total
    return result


def check_opencode(since30):
    result = {
        "database": os.path.basename(config.OPENCODE_DB),
        "session_rows": 0, "message_rows": 0, "records": 0, "skipped": 0,
        "skip_reasons": collections.Counter(),
        "message_types": collections.Counter(),
        "top_level_fields": collections.Counter(),
        "token_keys": collections.Counter(),
        "model_keys": collections.Counter(),
        "reader_by_day": collections.Counter(),
        "record_days": collections.Counter(),
        "audit_by_day": collections.Counter(),
        "audit": None,
    }
    path = config.OPENCODE_DB
    if not os.path.isfile(path):
        return result
    try:
        con = readers._opencode_connect(path)
    except sqlite3.Error:
        return result
    try:
        result["session_rows"] = con.execute("SELECT COUNT(*) FROM session_v2").fetchone()[0]
        result["message_rows"] = con.execute(
            "SELECT COUNT(*) FROM session_message").fetchone()[0]
        result["message_types"] = collections.Counter(dict(con.execute(
            "SELECT type, COUNT(*) FROM session_message GROUP BY type")))
        result["top_level_fields"] = collections.Counter(dict(con.execute(
            "SELECT key, COUNT(*) FROM session_message, json_each(data) "
            "WHERE json_valid(data) GROUP BY key")))
        result["token_keys"] = collections.Counter(dict(con.execute(
            "SELECT key, COUNT(*) FROM session_message, "
            "json_each(json_extract(data, '$.tokens')) "
            "WHERE json_valid(data) AND json_type(data, '$.tokens')='object' "
            "GROUP BY key")))
        result["model_keys"] = collections.Counter(dict(con.execute(
            "SELECT key, COUNT(*) FROM session_message, "
            "json_each(json_extract(data, '$.model')) "
            "WHERE json_valid(data) AND json_type(data, '$.model')='object' "
            "GROUP BY key")))
        result["skip_reasons"]["invalid_json"] = con.execute(
            "SELECT COUNT(*) FROM session_message WHERE NOT json_valid(data)").fetchone()[0]
        result["skip_reasons"]["assistant_without_tokens"] = con.execute(
            "SELECT COUNT(*) FROM session_message WHERE type IN "
            "('assistant','compaction') AND json_valid(data) AND "
            "COALESCE(json_type(data,'$.tokens')='object',0)=0").fetchone()[0]
    except sqlite3.Error:
        pass
    finally:
        con.close()
    try:
        records, partial = readers.opencode_parse_state(path)
    except (OSError, readers.CorruptSourceFile):
        result["skip_reasons"]["file_unreadable"] += 1
        records, partial = [], 0
    result["skipped"] += partial
    for record in records:
        day = record.get("date")
        if day and day >= since30:
            result["records"] += 1
            result["record_days"][day] += 1
            result["reader_by_day"][day] += int(record.get("total") or 0)
    # The independent audit script owns the raw SQL sum; import it instead of
    # duplicating its SQL here.  It never imports reader internals.
    try:
        spec = importlib.util.spec_from_file_location(
            "audit_opencode", os.path.join(ROOT, "scripts", "audit_opencode.py"))
        audit = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(audit)
        report = audit.build_report(path, config.TZ, config.timezone_name(),
                                    since30)
        result["audit"] = {
            "messages": report["audit"]["messages"],
            "anomalies": report["audit"]["anomalies"],
            "skipped_without_tokens": report["audit"]["skipped_without_tokens"],
        }
        audit_rows, _stats = audit.load_audit(path, config.TZ, since30)
        for (day, _model), bucket in audit_rows.items():
            if day and day >= since30:
                result["audit_by_day"][day] += (
                    bucket["input"] + bucket["output"] + bucket["reasoning"]
                    + bucket["cache_read"] + bucket["cache_write"])
        result["reconcile_differences"] = [
            {"date": item["date"], "delta": item["delta"]}
            for item in report.get("differences", [])[:20]
        ]
    except Exception:
        pass
    return result


def check_antigravity(since30):
    dbs = ag.discover()
    result = {
        "sessions": len(dbs), "records": 0, "skipped": 0,
        "skip_reasons": collections.Counter(),
        "gen_usage_fields": collections.Counter(),
        "gen_outer_fields": collections.Counter(),
        "kv_keys": collections.Counter(),
        "step_types": collections.Counter(),
        "reader_by_day": collections.Counter(),
        "record_days": collections.Counter(),
        "raw_by_day": collections.Counter(),
    }
    for path in dbs:
        try:
            records, partial = ag.parse_state(path)
        except (OSError, readers.CorruptSourceFile):
            result["skip_reasons"]["file_unreadable"] += 1
            continue
        result["skipped"] += partial
        if partial:
            result["skip_reasons"]["partial_rows"] += partial
        for record in records:
            day = record.get("date")
            if day and day >= since30:
                result["records"] += 1
                result["record_days"][day] += 1
                result["reader_by_day"][day] += int(record.get("total") or 0)
        con = None
        try:
            con = _connect_ro(path)
            steps = con.execute("SELECT idx, metadata FROM steps").fetchall()
            gens = con.execute("SELECT data FROM gen_metadata").fetchall()
            types = con.execute("SELECT step_type, COUNT(*) FROM steps "
                                "GROUP BY step_type").fetchall()
        except (sqlite3.Error, OSError):
            continue
        finally:
            if con is not None:
                con.close()
        result["step_types"].update(dict(types))
        timestamps = {}
        for idx, meta in steps:
            if type(idx) is not int or not isinstance(meta, (bytes, bytearray)):
                continue
            try:
                for field, wire, value in _fields(bytes(meta)):
                    if field == 1 and wire == 2:
                        for inner, inner_wire, inner_value in _fields(value):
                            if inner == 1 and inner_wire == 0 and inner_value > 0:
                                timestamps[idx] = inner_value
                                break
                        break
            except ValueError:
                pass
        seen = set()
        for (data,) in gens:
            if not isinstance(data, (bytes, bytearray)):
                result["skipped"] += 1
                result["skip_reasons"]["blob_not_bytes"] += 1
                continue
            try:
                parsed = _gen_row(bytes(data))
            except ValueError:
                result["skipped"] += 1
                result["skip_reasons"]["bad_protobuf"] += 1
                continue
            if parsed is None:
                result["skipped"] += 1
                result["skip_reasons"]["missing_usage"] += 1
                continue
            usage, model, kv, extra = parsed
            result["gen_outer_fields"].update(extra)
            inp, outp, cached, usage_extra = _usage(usage)
            result["gen_usage_fields"].update(usage_extra)
            result["kv_keys"].update(kv.keys())
            if inp + outp + cached == 0:
                continue
            request_id = kv.get("request_id")
            if request_id is not None:
                text = request_id.decode("utf-8", "replace")
                if text in seen:
                    result["skip_reasons"]["duplicate_request"] += 1
                    continue
                seen.add(text)
            raw_step = kv.get("last_step_index")
            step_index = None
            if raw_step is not None:
                try:
                    step_index = int(raw_step.decode("ascii"))
                except (UnicodeDecodeError, ValueError):
                    step_index = None
            unix_sec = timestamps.get(step_index)
            if not unix_sec:
                result["skipped"] += 1
                result["skip_reasons"]["missing_time"] += 1
                continue
            try:
                stamp = datetime.fromtimestamp(unix_sec, tz=__import__("datetime").timezone.utc).strftime(
                    "%Y-%m-%dT%H:%M:%SZ")
            except (OverflowError, OSError, ValueError):
                continue
            day = _day(stamp)
            if day and day >= since30:
                result["raw_by_day"][day] += inp + outp + cached
    return result


# ---- reporting --------------------------------------------------------------
def _diff(reader, raw):
    days = {}
    for day in sorted(set(reader) | set(raw)):
        r = reader.get(day, 0)
        w = raw.get(day, 0)
        if w:
            if abs(r - w) / w > 0.01:
                days[day] = {"reader": r, "raw": w,
                             "delta_pct": round((r - w) / w * 100, 2)}
        elif r:
            days[day] = {"reader": r, "raw": 0, "delta_pct": None}
    return days


def _clean(value):
    if isinstance(value, collections.Counter):
        return dict(value.most_common(30))
    if isinstance(value, dict):
        return {str(k): _clean(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_clean(v) for v in value]
    return value


def build(days=30):
    span = max(1, int(days))
    today = datetime.now(config.TZ).date()
    since_main = (today - timedelta(days=span - 1)).isoformat()
    since7 = (today - timedelta(days=6)).isoformat()
    window_specs = [(since_main, f"{span}d")]
    if span != 7:
        window_specs.append((since7, "7d"))
    earliest = min(start for start, _ in window_specs)

    def windows(reader_by_day, raw_by_day):
        out = {}
        for start, label in window_specs:
            subset_reader = {d: v for d, v in reader_by_day.items() if d >= start}
            subset_raw = {d: v for d, v in raw_by_day.items() if d >= start}
            out[label] = {
                "reader_tokens": sum(subset_reader.values()),
                "raw_tokens": sum(subset_raw.values()),
                "bad_days": _diff(subset_reader, subset_raw),
            }
        return out

    def counts(record_days):
        out = {}
        for start, label in window_specs:
            out[label] = {"records": sum(v for d, v in record_days.items()
                                         if d >= start)}
        return out

    gemini = check_gemini(earliest)
    gemini["window_counts"] = counts(gemini.pop("record_days"))
    gemini["reconcile"] = windows(gemini.pop("reader_by_day"),
                                  gemini.pop("raw_by_day"))
    opencode = check_opencode(earliest)
    opencode["window_counts"] = counts(opencode.pop("record_days"))
    # OpenCode audit already compared per day; compare reader vs audit by day.
    opencode["reconcile"] = windows(opencode.pop("reader_by_day"),
                                    opencode.pop("audit_by_day"))
    antigravity = check_antigravity(earliest)
    antigravity["window_counts"] = counts(antigravity.pop("record_days"))
    antigravity["reconcile"] = windows(antigravity.pop("reader_by_day"),
                                       antigravity.pop("raw_by_day"))
    return {"timezone": config.timezone_name(), "since": since_main,
            "sources": {"gemini": gemini, "opencode": opencode,
                        "antigravity": antigravity}}


def render(report):
    lines = [f"reader check-up · {report['timezone']} · since {report['since']}"]
    for name, source in report["sources"].items():
        lines.append("")
        lines.append(f"{name}: ")
        keep = ("files", "sessions", "session_rows", "message_rows",
                "records", "window_counts", "skipped", "skip_reasons", "message_types",
                "token_keys", "usage_fields", "step_types",
                "gen_usage_fields", "kv_keys", "reconcile")
        for key in keep:
            if key in source and source[key] not in ({}, None, 0):
                lines.append(f"  {key}: {json.dumps(_clean(source[key]), ensure_ascii=False)}")
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--days", type=int, default=30)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    report = build(days=args.days)
    if args.json:
        print(json.dumps(_clean(report), ensure_ascii=False, indent=2))
    else:
        print(render(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
