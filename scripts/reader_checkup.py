#!/usr/bin/env python3
"""Read-only reader check-up for the local usage sources.

The script compares each reader's records with an independent sum taken from
the same local store, and lists field/event names that carried usage but are
not handled.  It prints only counts, dates, field names and token totals —
never message text, paths, prompts or session ids.

Sources: gemini, opencode, antigravity (default) plus claude, codex, pi, qwen,
ccr (opt in with ``--sources``).  A source whose store cannot be counted
independently is reported as ``unsupported`` rather than faked.
"""
from __future__ import annotations

import argparse
import collections
import glob
import importlib.util
import json
import os
import re
import sqlite3
import subprocess
import sys
from datetime import date, datetime, timedelta
from datetime import datetime as _datetime, timezone as _timezone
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
        "unhandled": collections.Counter(),
        "status": "ok" if files else "missing",
    }
    for path in files:
        try:
            records, partial = readers.gemini_parse_state(path)
        except (OSError, readers.CorruptSourceFile):
            result["skipped"] += 1
            result["skip_reasons"]["file_unreadable"] += 1
            result["status"] = "error"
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
            _count_unhandled(result["unhandled"], tokens, _GEMINI_KEYS)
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
        "unhandled": collections.Counter(),
        "status": "ok",
    }
    path = config.OPENCODE_DB
    if not os.path.isfile(path):
        result["status"] = "missing"
        return result
    try:
        con = readers._opencode_connect(path)
    except sqlite3.Error:
        result["status"] = "error"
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
        unhandled_rows = con.execute(
            "SELECT je.key, COUNT(*) FROM session_message, "
            "json_each(json_extract(data, '$.tokens')) AS je "
            "WHERE json_valid(data) AND json_type(data, '$.tokens')='object' "
            "AND je.type IN ('integer', 'real') GROUP BY je.key").fetchall()
        for key, count in unhandled_rows:
            if key not in _OPENCODE_KEYS:
                result["unhandled"][_safe_name(key)] += count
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
        result["status"] = "error"
    finally:
        con.close()
    try:
        records, partial = readers.opencode_parse_state(path)
    except (OSError, readers.CorruptSourceFile):
        result["skip_reasons"]["file_unreadable"] += 1
        result["status"] = "error"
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
        result["status"] = "error"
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
        "unhandled": collections.Counter(),
        "status": "ok" if dbs else "missing",
    }
    for path in dbs:
        try:
            records, partial = ag.parse_state(path)
        except (OSError, readers.CorruptSourceFile):
            result["skip_reasons"]["file_unreadable"] += 1
            result["status"] = "error"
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
            for field, count in usage_extra.items():
                result["unhandled"]["usage_field_%d" % field] += count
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


# ---- shared helpers for the opt-in sources -----------------------------------
_GEMINI_KEYS = frozenset(("input", "output", "cached", "thoughts", "tool", "total"))
_OPENCODE_KEYS = frozenset(("input", "output", "reasoning", "cache", "total"))
_CLAUDE_KEYS = frozenset(("input_tokens", "output_tokens",
                          "cache_read_input_tokens", "cache_creation_input_tokens"))
_CODEX_KEYS = frozenset(("input_tokens", "output_tokens", "cached_input_tokens",
                         "cache_write_input_tokens", "reasoning_output_tokens",
                         "total_tokens"))
_PI_KEYS = frozenset(("input", "output", "cacheRead", "cacheWrite", "totalTokens"))
_QWEN_JSON_KEYS = _GEMINI_KEYS
_QWEN_JSONL_KEYS = frozenset(("input_tokens", "output_tokens", "cached_tokens",
                              "cache_read_input_tokens",
                              "cache_creation_input_tokens", "total_tokens"))
_CCR_TOKEN_KEYS = frozenset(("input_tokens", "output_tokens",
                             "cache_read_tokens", "cache_write_tokens",
                             "total_tokens"))
_NAME_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")
_FRACTION_RE = re.compile(r"\.(\d+)")
_SAFE_MAX = 2 ** 53 - 1


def _safe_name(name):
    """Field names come from untrusted logs; only short identifiers survive."""
    return name if isinstance(name, str) and _NAME_RE.match(name) else "<other>"


def _count_unhandled(counter, container, handled):
    """Count numeric (usage-like) keys of ``container`` that the reader ignores."""
    for key, value in container.items():
        if key in handled or isinstance(value, bool):
            continue
        if isinstance(value, (int, float)):
            counter[_safe_name(key)] += 1


def _uint(value):
    return type(value) is int and 0 <= value <= _SAFE_MAX


def _stamp_day(value):
    """ISO string (naive = UTC) or epoch-ms number -> local YYYY-MM-DD."""
    if isinstance(value, bool):
        return None
    try:
        if isinstance(value, (int, float)):
            if value != value or value <= 0 or value == float("inf"):
                return None
            moment = _datetime.fromtimestamp(value / 1000.0, tz=_timezone.utc)
        elif isinstance(value, str):
            text = value.strip()
            if not text:
                return None
            if text[-1:] in ("Z", "z"):
                text = text[:-1] + "+00:00"
            text = _FRACTION_RE.sub(
                lambda m: "." + (m.group(1) + "000000")[:6], text, count=1)
            moment = _datetime.fromisoformat(text)
            if moment.tzinfo is None:
                moment = moment.replace(tzinfo=_timezone.utc)
        else:
            return None
        return moment.astimezone(config.TZ).date().isoformat()
    except (OverflowError, OSError, ValueError):
        return None


def _blank(files, status=None):
    return {
        "files": len(files), "records": 0, "skipped": 0,
        "skip_reasons": collections.Counter(),
        "event_types": collections.Counter(),
        "unhandled": collections.Counter(),
        "reader_by_day": collections.Counter(),
        "record_days": collections.Counter(),
        "raw_by_day": collections.Counter(),
        "status": status or ("ok" if files else "missing"),
    }


def _add_records(result, records, since30):
    for record in records:
        day = record.get("date")
        if day and day >= since30:
            result["records"] += 1
            result["record_days"][day] += 1
            result["reader_by_day"][day] += int(record.get("total") or 0)


def _discover(result, finder):
    try:
        return finder()
    except (OSError, readers.CollectionIncompleteError):
        result["status"] = "error"
        result["skip_reasons"]["discovery_failed"] += 1
        return []


def _reject_constant(value):
    raise ValueError("non-standard json constant")


def _json_lines(path):
    """Yield decoded JSON objects of a JSONL file; bad lines are skipped."""
    with open(path, "r", encoding="utf-8", errors="replace") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                yield json.loads(line, parse_constant=_reject_constant)
            except (ValueError, RecursionError):
                continue


# ---- Claude Code ------------------------------------------------------------
def check_claude(since30):
    result = _blank([])
    files = _discover(result, readers.claude_files)
    result["files"] = len(files)
    if result["status"] != "error":
        result["status"] = "ok" if files else "missing"
    for path in files:
        try:
            records = readers.claude_parse(path)
        except (OSError, readers.CorruptSourceFile, readers.CollectionIncompleteError):
            result["skipped"] += 1
            result["skip_reasons"]["file_unreadable"] += 1
            result["status"] = "error"
            continue
        _add_records(result, records, since30)
        seen = set()
        try:
            for event in _json_lines(path):
                if not isinstance(event, dict):
                    continue
                result["event_types"][_safe_name(event.get("type"))] += 1
                if event.get("type") != "assistant":
                    continue
                message = event.get("message")
                if not isinstance(message, dict):
                    continue
                model = message.get("model")
                if not isinstance(model, str) or not model or model == "<synthetic>":
                    continue
                usage = message.get("usage") or {}
                if not isinstance(usage, dict):
                    continue
                _count_unhandled(result["unhandled"], usage, _CLAUDE_KEYS)
                stamp = event.get("timestamp")
                day = _day(stamp)
                if not day:
                    continue
                values = [usage.get(key, 0) for key in sorted(_CLAUDE_KEYS)]
                try:
                    total = sum(values)
                    mid = message.get("id")
                    dedup = mid if mid else (stamp, model, tuple(values))
                    hash(dedup)
                except TypeError:
                    continue
                if dedup in seen:
                    continue
                seen.add(dedup)
                if not all(_uint(v) for v in values):
                    total = 0
                if day >= since30:
                    result["raw_by_day"][day] += total
        except OSError:
            continue
    return result


# ---- Codex ------------------------------------------------------------------
def _codex_total(usage, modern):
    """Per-event total with the reader's contract; ``None`` = event unusable."""
    parts = {key: usage.get(key, 0)
             for key in ("input_tokens", "output_tokens", "cached_input_tokens")}
    raw_total = usage.get("total_tokens")
    values = list(parts.values()) + ([] if raw_total is None else [raw_total])
    if any(v is not None and not _uint(v) for v in values):
        return 0
    if raw_total is None or (not modern and not raw_total):
        if parts["input_tokens"] is None or parts["output_tokens"] is None:
            return None
        return parts["input_tokens"] + parts["output_tokens"]
    return raw_total


def _codex_raw(path, since30, extras):
    """Independent per-file sum; returns (by_day, kinds) or None when mixed."""
    by_day = collections.Counter()
    kinds = set()
    session = None
    seen_modern, seen_legacy = set(), set()
    for event in _json_lines(path):
        payload = event.get("payload") if isinstance(event, dict) else None
        if not isinstance(payload, dict):
            continue
        kind = event.get("type")
        if kind == "session_meta":
            cand = payload.get("id")
            if not (isinstance(cand, str) and cand):
                cand = payload.get("session_id")
            if isinstance(cand, str) and cand:
                session = cand
            continue
        modern = kind == "token_usage_record"
        if modern:
            usage = payload.get("usage")
        elif kind == "event_msg" and payload.get("type") == "token_count":
            info = payload.get("info")
            usage = info.get("last_token_usage") if isinstance(info, dict) else None
        else:
            continue
        kinds.add("modern" if modern else "legacy")
        if not isinstance(usage, dict) or not usage:
            continue
        _count_unhandled(extras, usage, _CODEX_KEYS)
        day = _day(event.get("timestamp"))
        total = _codex_total(usage, modern)
        if not day or total is None:
            continue
        if modern:
            sid = payload.get("thread_id")
            if not (isinstance(sid, str) and sid):
                sid = payload.get("session_id")
            if not (isinstance(sid, str) and sid):
                sid = session
            response = payload.get("response_id")
            if not (isinstance(sid, str) and sid and isinstance(response, str) and response):
                continue
            if (sid, response) in seen_modern:
                continue
            seen_modern.add((sid, response))
        else:
            cumulative = info.get("total_token_usage")
            if isinstance(cumulative, dict) and cumulative and all(
                    _uint(v) for v in cumulative.values()):
                anchor = (session or path, tuple(
                    cumulative.get(key, 0) for key in sorted(_CODEX_KEYS)))
                if anchor in seen_legacy:
                    continue
                seen_legacy.add(anchor)
        if day >= since30:
            by_day[day] += total
    return by_day, kinds


def check_codex(since30):
    result = _blank([])
    files = _discover(result, readers.codex_files)
    result["files"] = len(files)
    if result["status"] != "error":
        result["status"] = "ok" if files else "missing"
    audited = 0
    for path in files:
        if path.endswith(".zst"):
            result["skip_reasons"]["unsupported_compressed"] += 1
            continue
        try:
            raw, kinds = _codex_raw(path, since30, result["unhandled"])
        except OSError:
            result["skipped"] += 1
            result["skip_reasons"]["file_unreadable"] += 1
            result["status"] = "error"
            continue
        if len(kinds) > 1:
            # Modern + legacy in one file is merged by the reader's union
            # accounting, which has no independent equivalent.
            result["skip_reasons"]["unsupported_mixed_formats"] += 1
            continue
        for kind in kinds:
            result["event_types"][kind] += 1
        audited += 1
        try:
            records = readers.codex_parse(path)
        except (OSError, readers.CollectionIncompleteError):
            result["skipped"] += 1
            result["skip_reasons"]["file_unreadable"] += 1
            result["status"] = "error"
            continue
        _add_records(result, records, since30)
        result["raw_by_day"].update(raw)
    if files and not audited and result["status"] == "ok":
        result["status"] = "unsupported"
    return result


# ---- Pi ---------------------------------------------------------------------
def check_pi(since30):
    result = _blank([])
    files = _discover(result, readers.pi_files)
    result["files"] = len(files)
    if result["status"] != "error":
        result["status"] = "ok" if files else "missing"
    for path in files:
        try:
            records, partial = readers.pi_parse_state(path)
        except (OSError, readers.CorruptSourceFile):
            result["skipped"] += 1
            result["skip_reasons"]["file_unreadable"] += 1
            result["status"] = "error"
            continue
        result["skipped"] += partial
        if partial:
            result["skip_reasons"]["partial_lines"] += partial
        _add_records(result, records, since30)
        seen = set()
        try:
            for entry in _json_lines(path):
                if not isinstance(entry, dict):
                    continue
                result["event_types"][_safe_name(entry.get("type"))] += 1
                message = entry.get("message")
                if (entry.get("type") != "message" or not isinstance(message, dict)
                        or message.get("role") != "assistant"
                        or not isinstance(message.get("usage"), dict)):
                    continue
                usage = message["usage"]
                _count_unhandled(result["unhandled"], usage, _PI_KEYS)
                entry_id = entry.get("id") if isinstance(entry.get("id"), str) else None
                if entry_id and entry_id in seen:
                    continue
                present = {k: usage[k] for k in _PI_KEYS if usage.get(k) is not None}
                if not all(_uint(v) for v in present.values()):
                    continue
                parts = sum(present.get(k, 0)
                            for k in ("input", "output", "cacheRead", "cacheWrite"))
                total = present.get("totalTokens", 0)
                if not total and not parts:
                    continue
                total = total or parts
                day = _stamp_day(entry.get("timestamp")) or _stamp_day(
                    message.get("timestamp"))
                if not day:
                    continue
                if entry_id:
                    seen.add(entry_id)
                if day >= since30:
                    result["raw_by_day"][day] += total
        except OSError:
            continue
    return result


# ---- Qwen Code --------------------------------------------------------------
def _qwen_json_raw(path, since30, result):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            data = json.load(handle)
    except (OSError, ValueError, RecursionError):
        return
    messages = data.get("messages") if isinstance(data, dict) else None
    if not isinstance(messages, list):
        return
    seen = set()
    for message in messages:
        if not isinstance(message, dict) or (
                message.get("type") not in ("gemini", "assistant")
                and message.get("role") != "assistant"):
            continue
        tokens = message.get("tokens")
        if not isinstance(tokens, dict):
            continue
        _count_unhandled(result["unhandled"], tokens, _QWEN_JSON_KEYS)
        msg_id = message.get("id") if isinstance(message.get("id"), str) else None
        if msg_id and msg_id in seen:
            continue
        present = {k: tokens[k] for k in _QWEN_JSON_KEYS if k in tokens}
        if not all(_uint(v) for v in present.values()):
            continue
        if not any(present.values()):
            continue
        day = _stamp_day(message.get("timestamp"))
        if not day:
            continue
        if msg_id:
            seen.add(msg_id)
        total = present.get("total", 0) or sum(
            present.get(k, 0) for k in ("input", "output", "thoughts", "tool"))
        if day >= since30:
            result["raw_by_day"][day] += total


def _qwen_jsonl_raw(path, since30, result):
    seen = set()
    for entry in _json_lines(path):
        usage = entry.get("usage") if isinstance(entry, dict) else None
        if not isinstance(usage, dict):
            continue
        _count_unhandled(result["unhandled"], usage, _QWEN_JSONL_KEYS)
        req = next((entry[k] for k in ("requestId", "request_id", "id")
                    if isinstance(entry.get(k), str) and entry[k]), None)
        if req and req in seen:
            continue
        present = {k: usage[k] for k in _QWEN_JSONL_KEYS if usage.get(k) is not None}
        if not all(_uint(v) for v in present.values()):
            continue
        if ("cached_tokens" in present and "cache_read_input_tokens" in present
                and present["cached_tokens"] != present["cache_read_input_tokens"]):
            continue
        inp = present.get("input_tokens", 0)
        outp = present.get("output_tokens", 0)
        cached = present.get("cached_tokens", present.get("cache_read_input_tokens", 0))
        write = present.get("cache_creation_input_tokens", 0)
        if not (inp or outp or cached or write or present.get("total_tokens", 0)):
            continue
        day = _stamp_day(entry.get("timestamp"))
        if not day:
            continue
        if "total_tokens" in present:
            total = present["total_tokens"]
        elif cached and "cache_read_input_tokens" in present and (
                "cached_tokens" not in present):
            total = inp + outp + cached + write
        else:
            total = inp + outp + write
        if req:
            seen.add(req)
        if day >= since30:
            result["raw_by_day"][day] += total


def check_qwen(since30):
    result = _blank([])
    files = _discover(result, readers.qwen_files)
    result["files"] = len(files)
    if result["status"] != "error":
        result["status"] = "ok" if files else "missing"
    for path in files:
        jsonl = path.lower().endswith(".jsonl")
        result["event_types"]["usage_jsonl" if jsonl else "session_json"] += 1
        try:
            records, partial = readers.qwen_parse_state(path)
        except (OSError, readers.CorruptSourceFile):
            result["skipped"] += 1
            result["skip_reasons"]["file_unreadable"] += 1
            result["status"] = "error"
            continue
        result["skipped"] += partial
        if partial:
            result["skip_reasons"]["partial_rows"] += partial
        _add_records(result, records, since30)
        try:
            (_qwen_jsonl_raw if jsonl else _qwen_json_raw)(path, since30, result)
        except OSError:
            continue
    return result


# ---- Claude Code Router (CCR) -----------------------------------------------
def _ccr_include_anthropic():
    raw = os.environ.get("TOKENS_CCR_INCLUDE_ANTHROPIC", "")
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _ccr_raw(path, since30, result):
    """Independent read-only SQLite count for CCR ``usage_events``."""
    include_anth = _ccr_include_anthropic()
    wal_path = path + "-wal"
    wal_exists = os.path.isfile(wal_path)
    base_uri = "file:" + quote(os.path.abspath(path)) + "?mode=ro"
    con = None
    try:
        try:
            uri = base_uri if wal_exists else base_uri + "&immutable=1"
            con = sqlite3.connect(uri, uri=True, timeout=2)
            info = con.execute("PRAGMA table_info(usage_events)").fetchall()
        except sqlite3.Error:
            if con is not None:
                con.close()
            con = sqlite3.connect(base_uri + "&immutable=1", uri=True, timeout=2)
            info = con.execute("PRAGMA table_info(usage_events)").fetchall()
        if not info:
            return
        cols = {str(row[1]) for row in info if len(row) > 1 and isinstance(row[1], str)}
        path_nullable = any(
            len(row) > 3 and row[1] == "path" and not bool(row[3])
            for row in info
        )
        for col in sorted(cols):
            if col not in _CCR_TOKEN_KEYS and "token" in col.lower():
                result["unhandled"][_safe_name(col)] += 1
        for req in ("created_at", "model", "input_tokens", "output_tokens"):
            if req not in cols:
                return
        order_expr = "id" if "id" in cols else "rowid"
        select_sql = ", ".join([
            order_expr,
            "created_at",
            "request_id" if "request_id" in cols else "''",
            "path" if "path" in cols else "NULL",
            "input_tokens",
            "output_tokens",
            "cache_read_tokens" if "cache_read_tokens" in cols else "NULL",
            "cache_write_tokens" if "cache_write_tokens" in cols else "NULL",
            "total_tokens" if "total_tokens" in cols else "NULL",
            "status_code" if "status_code" in cols else "200",
        ])
        has_status = "status_code" in cols
        status_cond = "status_code >= 200 AND status_code <= 299" if has_status else ""
        if "path" in cols and not include_anth:
            suffix = f" AND {status_cond}" if status_cond else ""
            branches = [
                f"SELECT {select_sql} FROM usage_events WHERE path < ?{suffix}",
                f"SELECT {select_sql} FROM usage_events WHERE path > ?{suffix}",
            ]
            if path_nullable:
                branches.append(
                    f"SELECT {select_sql} FROM usage_events WHERE path IS NULL{suffix}"
                )
            sql = " UNION ALL ".join(branches)
            params = ("/v1/messages", "/v1/messages")
        else:
            where = f" WHERE {status_cond}" if status_cond else ""
            sql = f"SELECT {select_sql} FROM usage_events{where}"
            params = ()
        rows = con.execute(sql, params).fetchall()
    except sqlite3.Error:
        return
    finally:
        if con is not None:
            con.close()

    rows = sorted(
        rows,
        key=lambda row: (
            0 if type(row[0]) is int else 1,
            row[0] if type(row[0]) is int else 0,
            str(row[1]) if row[1] is not None else "",
        ),
    )

    seen = set()
    for _ord, created_at, req_id, raw_path, raw_in, raw_out, raw_cr, raw_cw, raw_tot, status in rows:
        if not include_anth and isinstance(raw_path, str):
            if raw_path.strip().split("?", 1)[0].rstrip("/") == "/v1/messages":
                continue
        if has_status and (type(status) is not int or status < 200 or status > 299):
            continue
        rid = req_id.strip() if isinstance(req_id, str) else ""
        if rid and rid in seen:
            continue
        if not _uint(raw_in) or not _uint(raw_out):
            continue
        cr = 0
        if "cache_read_tokens" in cols and raw_cr is not None:
            if not _uint(raw_cr):
                continue
            cr = raw_cr
        cw = 0
        if "cache_write_tokens" in cols and raw_cw is not None:
            if not _uint(raw_cw):
                continue
            cw = raw_cw
        tot_raw = 0
        if "total_tokens" in cols and raw_tot is not None:
            if not _uint(raw_tot):
                continue
            tot_raw = raw_tot
        row_total = raw_in + raw_out + cr + cw
        if row_total == 0 or not _uint(row_total):
            continue
        ts_val = created_at
        if isinstance(ts_val, (int, float)) and not isinstance(ts_val, bool):
            if ts_val == ts_val and 0 < ts_val < 1e11:
                ts_val = ts_val * 1000.0
        day = _stamp_day(ts_val)
        if not day:
            continue
        if rid:
            seen.add(rid)
        if day >= since30:
            result["raw_by_day"][day] += row_total


def check_ccr(since30):
    from tokens_cli import ccr_usage

    result = _blank([])
    files = _discover(result, ccr_usage.discover)
    result["files"] = len(files)
    if result["status"] != "error":
        result["status"] = "ok" if files else "missing"
    for path in files:
        mode = "all" if _ccr_include_anthropic() else "non_anthropic"
        result["event_types"][mode] += 1
        try:
            records, partial = ccr_usage.parse_state(path)
        except (OSError, readers.CorruptSourceFile):
            result["skipped"] += 1
            result["skip_reasons"]["file_unreadable"] += 1
            result["status"] = "error"
            continue
        result["skipped"] += partial
        if partial:
            result["skip_reasons"]["partial_rows"] += partial
        _add_records(result, records, since30)
        _ccr_raw(path, since30, result)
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


CHECKS = {
    "gemini": (check_gemini, "raw_by_day"),
    "opencode": (check_opencode, "audit_by_day"),
    "antigravity": (check_antigravity, "raw_by_day"),
    "claude": (check_claude, "raw_by_day"),
    "codex": (check_codex, "raw_by_day"),
    "pi": (check_pi, "raw_by_day"),
    "qwen": (check_qwen, "raw_by_day"),
    "ccr": (check_ccr, "raw_by_day"),
}
DEFAULT_SOURCES = ("gemini", "opencode", "antigravity")
SCHEMA = 1


def _summary(source, label):
    window = source["reconcile"][label]
    return {
        "status": source.get("status", "ok"),
        "days_compared": window["days_compared"],
        "mismatch_days": [dict(date=day, **item)
                          for day, item in sorted(window["bad_days"].items())],
        "unhandled_fields": {name: int(count) for name, count in sorted(
            (_safe_name(str(k)), v) for k, v in source.get("unhandled", {}).items())},
        "reader_total": int(window["reader_tokens"]),
        "raw_total": int(window["raw_tokens"]),
    }


def build(days=30, sources=None):
    span = max(1, int(days))
    names = tuple(sources) if sources else DEFAULT_SOURCES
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
                "days_compared": len(set(subset_reader) | set(subset_raw)),
                "bad_days": _diff(subset_reader, subset_raw),
            }
        return out

    def counts(record_days):
        out = {}
        for start, label in window_specs:
            out[label] = {"records": sum(v for d, v in record_days.items()
                                         if d >= start)}
        return out

    report = {"timezone": config.timezone_name(), "since": since_main,
              "days": span, "sources": {}}
    for name in sorted(names, key=list(CHECKS).index):
        check, raw_key = CHECKS[name]
        source = check(earliest)
        source["window_counts"] = counts(source.pop("record_days"))
        # OpenCode's audit already compares per day; reader vs audit by day.
        source["reconcile"] = windows(source.pop("reader_by_day"),
                                      source.pop(raw_key))
        source["summary"] = _summary(source, f"{span}d")
        report["sources"][name] = source
    return report


def machine_report(report):
    """Stable, path-free JSON document (schema 1)."""
    return {"schema": SCHEMA, "timezone": report["timezone"],
            "since": report["since"], "days": report["days"],
            "sources": {name: source["summary"]
                        for name, source in report["sources"].items()}}


def needs_attention(report):
    """True when any source has a mismatch day, unhandled field or an error."""
    return any(item["mismatch_days"] or item["unhandled_fields"]
               or item["status"] == "error"
               for item in machine_report(report)["sources"].values())


def render(report):
    lines = [f"reader check-up · {report['timezone']} · since {report['since']}"]
    for name, source in report["sources"].items():
        lines.append("")
        lines.append(f"{name}: ")
        summary = source.get("summary")
        if summary:
            lines.append(f"  status: {summary['status']}")
            if summary["unhandled_fields"]:
                lines.append("  unhandled_fields: " + json.dumps(
                    summary["unhandled_fields"], ensure_ascii=False))
        keep = ("files", "sessions", "session_rows", "message_rows",
                "records", "window_counts", "skipped", "skip_reasons", "message_types",
                "event_types", "token_keys", "usage_fields", "step_types",
                "gen_usage_fields", "kv_keys", "reconcile")
        for key in keep:
            if key in source and source[key] not in ({}, None, 0):
                lines.append(f"  {key}: {json.dumps(_clean(source[key]), ensure_ascii=False)}")
    return "\n".join(lines)


def parse_sources(value, parser):
    """Validate ``--sources``; unknown or repeated names exit with code 2."""
    if value is None:
        return DEFAULT_SOURCES
    names = [item.strip() for item in value.split(",")]
    if names == ["all"]:
        return tuple(CHECKS)
    for name in names:
        if name not in CHECKS:
            parser.error("unknown source %s (choose from %s, or 'all')"
                         % (_safe_name(name), ", ".join(CHECKS)))
    duplicates = sorted({n for n in names if names.count(n) > 1})
    if duplicates:
        parser.error("duplicate source: " + ", ".join(duplicates))
    return tuple(names)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--days", type=int, default=30)
    parser.add_argument(
        "--sources", metavar="a,b,c",
        help="comma-separated sources to check, from: %s; or 'all'. Default: %s "
             "(the other sources are opt in). Unknown or repeated names exit 2."
             % (", ".join(CHECKS), ",".join(DEFAULT_SOURCES)))
    parser.add_argument(
        "--json", action="store_true",
        help="print a stable machine-readable summary (schema %d): per source "
             "status, days_compared, mismatch_days, unhandled_fields, "
             "reader_total, raw_total" % SCHEMA)
    parser.add_argument(
        "--strict", action="store_true",
        help="exit 1 if any checked source has a mismatch day, an unhandled "
             "field or status 'error' (for CI)")
    args = parser.parse_args(argv)
    names = parse_sources(args.sources, parser)
    report = build(days=args.days, sources=names)
    if args.json:
        print(json.dumps(machine_report(report), allow_nan=False, indent=2,
                         sort_keys=True))
    else:
        print(render(report))
    return 1 if args.strict and needs_attention(report) else 0


if __name__ == "__main__":
    raise SystemExit(main())
