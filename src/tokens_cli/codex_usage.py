"""Bounded Codex usage projection, archive streaming and event identity.

Only usage metadata leaves this module. Conversation content is never retained.
"""
import collections
import hashlib
import json
import math
import os
import selectors
import shutil
import subprocess
import threading
import time

from . import _claude_json, config, readers

MAX_RECORDS = 100_000
MAX_RETAINED_BYTES = 64 * 1024 * 1024
MAX_DECOMPRESSED_BYTES = 4 * 1024 * 1024 * 1024
ARCHIVE_TIMEOUT = 120
# Windows selectors use select.select(), which only accepts sockets;
# pipe handles raise WinError 10038.  Use the blocking thread fallback there.
_HAS_SET_BLOCKING = hasattr(os, "set_blocking") and os.name != "nt"
CHUNK_BYTES = 64 * 1024
# Small lines carrying relevant Codex event types can use the C JSON decoder;
# larger lines keep the bounded projection parser so giant content is never
# materialized in memory.
MAX_LINE_BYTES = 4 * 1024 * 1024
FAST_JSON_BYTES = 256 * 1024
PREFILTER_NON_USAGE = True
_DEFAULT_PROJECTION_PARSER = _claude_json.ProjectionParser
_RELEVANT_MARKERS = (
    b'"session_meta"',
    b'"turn_context"',
    b'"token_usage_record"',
    b'"token_count"',
)
# Lowercase ASCII letters (0x61..0x7a) and '_' (0x5f) could theoretically be
# \u00XX-escaped in synthetic JSON; fall back to full parsing if seen.
_ESCAPED_ASCII_MARKERS = (b"\\u006", b"\\u007", b"\\u005f", b"\\u005F")
_DRAIN_OVERLAP = 24


class _NeedsSlowReparse(Exception):
    """Internal signal: a >4 MiB line had a relevant marker past the buffered prefix."""


USAGE_FIELDS = (
    "input_tokens", "output_tokens", "cached_input_tokens",
    "cache_write_input_tokens", "reasoning_output_tokens", "total_tokens",
)
# Standard producer fields; cache_write_input_tokens is optional in older logs.
ANCHOR_FIELDS = tuple(name for name in USAGE_FIELDS if name != "cache_write_input_tokens")


def _fail(reason, *, conflict_kind=None, mismatch_kind=None):
    from .readers import CollectionIncompleteError
    raise CollectionIncompleteError("codex", reason, conflict_kind=conflict_kind,
                                    mismatch_kind=mismatch_kind)


def _text(value):
    return value if isinstance(value, str) and value else None


def _signature(value):
    return tuple(value.get(k, 0) for k in USAGE_FIELDS)


def identity(*parts):
    return hashlib.sha256(json.dumps(parts, separators=(",", ":")).encode()).hexdigest()


def discover():
    paths, seen = [], set()
    for root in (config.CODEX_SESSIONS, config.CODEX_ARCHIVED_SESSIONS):
        try:
            os.stat(root)
        except FileNotFoundError:
            continue
        except OSError:
            _fail("discovery_failed")
        def onerror(error):
            _fail("discovery_failed")
        for base, directories, names in os.walk(root, followlinks=False, onerror=onerror):
            directories[:] = sorted(d for d in directories if not d.startswith("."))
            for name in sorted(names):
                if not name.startswith("rollout-") or not name.endswith((".jsonl", ".jsonl.zst")):
                    continue
                path = os.path.join(base, name)
                try:
                    st = os.lstat(path)
                except OSError:
                    _fail("stat_failed")
                # Reject unsafe aliases at collection time rather than following them.
                key = (st.st_dev, st.st_ino)
                if key not in seen:
                    seen.add(key)
                    paths.append(path)
    return paths


def _chunks(reader, compressed):
    if not compressed:
        while reader.remaining:
            yield reader.read_chunk()
        return
    if ARCHIVE_TIMEOUT <= 0:
        _fail("decompression_limit")
    executable = shutil.which("zstd")
    if not executable:
        _fail("decompressor_unavailable")
    process = None
    try:
        # Feed only bytes from the verified initial-length reader, never a path.
        process = subprocess.Popen(
            [executable, "-q", "-d", "-c"], stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        )
        if not _HAS_SET_BLOCKING:
            yield from _blocking_zstd_chunks(reader, process)
            return
        os.set_blocking(process.stdout.fileno(), False)
        os.set_blocking(process.stdin.fileno(), False)
        total, pending = 0, b""
        deadline = time.monotonic() + ARCHIVE_TIMEOUT
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ)
            selector.register(process.stdin, selectors.EVENT_WRITE)
            output_done = False
            while not output_done:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    _fail("decompression_limit")
                ready = selector.select(remaining)
                if not ready:
                    _fail("decompression_limit")
                for key, _ in ready:
                    if key.fileobj is process.stdin:
                        if not pending and reader.remaining:
                            pending = reader.read_chunk()
                        if pending:
                            written = os.write(process.stdin.fileno(), pending)
                            pending = pending[written:]
                        if not pending and not reader.remaining:
                            selector.unregister(process.stdin)
                            process.stdin.close()
                    else:
                        chunk = os.read(process.stdout.fileno(), CHUNK_BYTES)
                        if not chunk:
                            output_done = True
                            break
                        total += len(chunk)
                        if total > MAX_DECOMPRESSED_BYTES:
                            _fail("decompression_limit")
                        yield chunk
        if process.wait(timeout=max(0.01, deadline - time.monotonic())) != 0:
            _fail("decompression_failed")
    except (OSError, ValueError, NotImplementedError, subprocess.TimeoutExpired):
        _fail("decompression_failed")
    finally:
        if process is not None:
            process.stdout.close()
            process.stdin.close()
            if process.poll() is None:
                process.kill()
            process.wait()


def _blocking_zstd_chunks(reader, process):
    """Stream zstd over blocking pipes on Windows.

    Python 3.9 lacks os.set_blocking there, and Windows selectors only wait on
    sockets, so a writer thread feeds stdin while this thread reads stdout.
    """
    errors = []

    def writer():
        try:
            while reader.remaining:
                process.stdin.write(reader.read_chunk())
                process.stdin.flush()
            process.stdin.close()
        except (BrokenPipeError, OSError, ValueError) as exc:
            errors.append(exc)

    # wait(timeout=...) alone cannot interrupt a stalled stdout.read().
    # Terminating the child releases both pipe ends, including a blocked writer.
    deadline = time.monotonic() + ARCHIVE_TIMEOUT
    expired = threading.Event()

    def expire():
        # Windows 3.9's monotonic clock can lag a timer by one tick.
        expired.set()
        process.kill()

    watchdog = threading.Timer(ARCHIVE_TIMEOUT, expire)
    watchdog.daemon = True
    thread = threading.Thread(target=writer, daemon=True)
    thread.start()
    watchdog.start()
    total = 0
    try:
        while True:
            chunk = process.stdout.read(CHUNK_BYTES)
            if expired.is_set() or time.monotonic() >= deadline:
                _fail("decompression_limit")
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_DECOMPRESSED_BYTES:
                _fail("decompression_limit")
            yield chunk
        try:
            status = process.wait(timeout=max(0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            _fail("decompression_limit")
        if expired.is_set() or time.monotonic() >= deadline:
            _fail("decompression_limit")
        if errors or status != 0:
            _fail("decompression_failed")
    finally:
        watchdog.cancel()
        watchdog.join()
        if process.poll() is None:
            process.kill()
            process.wait()
        thread.join(timeout=1)


def _events(chunks, *, allow_prefilter=True):
    prefix = bytearray()
    parser = None
    bad = False
    draining = False
    drain_tail = b""
    fast_enabled = _claude_json.ProjectionParser is _DEFAULT_PROJECTION_PARSER
    prefilter = fast_enabled and allow_prefilter and PREFILTER_NON_USAGE

    def has_marker_buf(buf):
        if (b'"token_count"' in buf
                or b'"token_usage_record"' in buf
                or b'"session_meta"' in buf
                or b'"turn_context"' in buf):
            return True
        if b"\\u00" in buf:
            for esc in _ESCAPED_ASCII_MARKERS:
                if esc in buf:
                    return True
        return False

    def start_parser():
        candidate = _claude_json.ProjectionParser(profile="codex")
        with memoryview(prefix) as full_view:
            for offset in range(0, len(full_view), CHUNK_BYTES):
                with full_view[offset:offset + CHUNK_BYTES] as part:
                    candidate.feed(part)
        prefix.clear()
        return candidate

    def project_fast(obj):
        if not isinstance(obj, dict):
            return None
        payload = obj.get("payload")
        if not isinstance(payload, dict):
            return None
        kind = obj.get("type")
        if kind == "session_meta" or kind == "turn_context":
            return obj
        if kind == "token_usage_record":
            usage = payload.get("usage")
            if isinstance(usage, dict):
                projected_payload = dict(payload)
                projected_payload["usage"] = {
                    k: usage[k] for k in USAGE_FIELDS if k in usage
                }
                return {
                    "type": kind,
                    "timestamp": obj.get("timestamp"),
                    "payload": projected_payload,
                }
            return obj
        if kind == "event_msg":
            subkind = payload.get("type")
            if subkind == "turn_context":
                return obj
            if subkind == "token_count":
                info = payload.get("info")
                if isinstance(info, dict):
                    projected_info = {}
                    for info_key in ("last_token_usage", "total_token_usage"):
                        if info_key in info:
                            val = info[info_key]
                            projected_info[info_key] = (
                                {k: val[k] for k in USAGE_FIELDS if k in val}
                                if isinstance(val, dict)
                                else val
                            )
                    return {
                        "type": kind,
                        "timestamp": obj.get("timestamp"),
                        "payload": {"type": "token_count", "info": projected_info},
                    }
                return obj
        return None

    def decode_bytes_fast(raw):
        try:
            if raw[0] > 0x7F or raw[-1] > 0x7F:
                decoded = json.loads(raw.decode("utf-8", "replace").strip())
            else:
                decoded = json.loads(raw)
        except UnicodeDecodeError:
            try:
                decoded = json.loads(raw.decode("utf-8", "replace").strip())
            except (TypeError, ValueError, RecursionError):
                decoded = None
        except (TypeError, ValueError, RecursionError):
            decoded = None
        return project_fast(decoded) if decoded is not None else None

    def decode_prefix():
        if not prefix:
            return None
        if fast_enabled:
            if prefilter and not has_marker_buf(prefix):
                prefix.clear()
                return None
            if len(prefix) <= FAST_JSON_BYTES:
                projected = decode_bytes_fast(prefix)
                prefix.clear()
                return projected
        candidate = start_parser()
        return candidate.finish_line()

    for chunk in chunks:
        start = 0
        chunk_len = len(chunk)
        while start < chunk_len:
            end = chunk.find(b"\n", start)
            finished = end >= 0
            stop = end if finished else chunk_len
            if draining:
                piece = chunk[start:stop]
                if drain_tail:
                    probe = drain_tail + piece[:_DRAIN_OVERLAP]
                    if has_marker_buf(probe):
                        raise _NeedsSlowReparse()
                if piece and has_marker_buf(piece):
                    raise _NeedsSlowReparse()
                if finished:
                    draining = False
                    drain_tail = b""
                elif piece:
                    if len(piece) >= _DRAIN_OVERLAP:
                        drain_tail = piece[-_DRAIN_OVERLAP:]
                    else:
                        drain_tail = (drain_tail + piece)[-_DRAIN_OVERLAP:]
                start = stop + 1 if finished else stop
                continue
            if not bad:
                piece_len = stop - start
                if finished and parser is None and not prefix:
                    if piece_len:
                        if prefilter:
                            if (chunk.find(b'"token_count"', start, stop) < 0
                                    and chunk.find(b'"token_usage_record"', start, stop) < 0
                                    and chunk.find(b'"session_meta"', start, stop) < 0
                                    and chunk.find(b'"turn_context"', start, stop) < 0
                                    and chunk.find(b"\\u00", start, stop) < 0):
                                start = stop + 1
                                continue
                        if fast_enabled and piece_len <= FAST_JSON_BYTES:
                            projected = decode_bytes_fast(chunk[start:stop])
                            if projected is not None:
                                yield projected
                            start = stop + 1
                            continue
                try:
                    if parser is None and len(prefix) + piece_len <= MAX_LINE_BYTES:
                        if piece_len:
                            prefix.extend(memoryview(chunk)[start:stop])
                    else:
                        if parser is None:
                            if prefilter and not has_marker_buf(prefix):
                                # Giant (>4 MiB) line with no relevant marker in the
                                # prefix: drain in O(1) memory while watching for a
                                # late marker (which triggers an exact slow reparse).
                                tail = bytes(prefix[-_DRAIN_OVERLAP:])
                                prefix.clear()
                                piece = chunk[start:stop]
                                if has_marker_buf(tail + piece[:_DRAIN_OVERLAP]) or (
                                        piece and has_marker_buf(piece)):
                                    raise _NeedsSlowReparse()
                                if not finished:
                                    draining = True
                                    drain_tail = (
                                        piece[-_DRAIN_OVERLAP:]
                                        if len(piece) >= _DRAIN_OVERLAP
                                        else (tail + piece)[-_DRAIN_OVERLAP:]
                                    )
                                start = stop + 1 if finished else stop
                                continue
                            parser = start_parser()
                        parser.feed(memoryview(chunk)[start:stop])
                    if finished:
                        if parser is None:
                            projected = decode_prefix()
                            if projected is not None:
                                yield projected
                        else:
                            yield parser.finish_line()
                except _claude_json.BadJSON:
                    bad = True
                    parser = None
                    prefix.clear()
                except _claude_json.ProjectionLimit as exc:
                    prefix.clear()
                    _fail(exc.reason)
            if finished:
                parser = None
                prefix.clear()
                bad = False
            start = stop + 1 if finished else stop
    if not bad and not draining:
        if parser is not None:
            try:
                yield parser.finish_line()
            except _claude_json.BadJSON:
                pass  # An append-in-progress tail is retried on the next scan.
            except _claude_json.ProjectionLimit as exc:
                _fail(exc.reason)
        elif prefix:
            try:
                projected = decode_prefix()
                if projected is not None:
                    yield projected
            except _claude_json.BadJSON:
                pass  # An append-in-progress tail is retried on the next scan.
            except _claude_json.ProjectionLimit as exc:
                _fail(exc.reason)


def _complete_usage(usage):
    """Require explicit standard counters, with no bools, floats or nulls."""
    return (isinstance(usage, dict) and all(name in usage for name in ANCHOR_FIELDS)
            and all(type(value) is int and value >= 0 for value in usage.values()))


def parse_state(path, *, _change=None, _allow_prefilter=True):
    from . import readers
    modern, old = [], []
    new_seen, old_seen = {}, {}
    legacy_anchor_cache = {}
    real_path = None
    session, model = None, None
    retained = 0
    # Only the last legacy anchor and its complete cumulative-evidence flag.
    prior = None

    def append(target, item):
        nonlocal retained
        retained += readers._encoded_retained_bytes(item)
        if len(modern) + len(old) >= MAX_RECORDS:
            _fail("record_limit")
        if retained > MAX_RETAINED_BYTES:
            _fail("retained_bytes_limit")
        target.append(item)

    try:
        with readers._SafeReader(path, source="codex") as reader:
            for obj in _events(
                _chunks(reader, str(path).endswith(".zst")),
                allow_prefilter=_allow_prefilter,
            ):
                if not isinstance(obj, dict) or not isinstance(obj.get("payload"), dict):
                    continue
                payload = obj["payload"]
                kind = obj.get("type")
                if kind == "session_meta":
                    next_session = _text(payload.get("id")) or _text(payload.get("session_id")) or session
                    next_model = _text(payload.get("model")) or model
                    if (next_session, next_model) != (session, model):
                        prior = None
                    session, model = next_session, next_model
                    continue
                if kind == "turn_context" or (kind == "event_msg" and payload.get("type") == "turn_context"):
                    next_model = _text(payload.get("model")) or model
                    if next_model != model:
                        prior = None
                    model = next_model
                    continue
                is_new = kind == "token_usage_record"
                if is_new:
                    # Modern persist is unordered against legacy accounting;
                    # it must not reset legacy adjacency evidence.
                    usage = payload.get("usage")
                elif kind == "event_msg" and payload.get("type") == "token_count":
                    info = payload.get("info")
                    if not isinstance(info, dict):
                        prior = None
                        continue
                    usage = info.get("last_token_usage")
                else:
                    continue
                if not isinstance(usage, dict) or not usage:
                    if is_new:
                        _fail("usage_invalid")
                    prior = None
                    continue
                ts = obj.get("timestamp")
                date = readers._to_local_date(ts)
                if not date:
                    _fail("usage_invalid")
                # Modern persisted usage keeps the strict integer contract.
                # Legacy display values allow non-None evidence through so the
                # shared sanitizer can zero the whole record and billing can
                # mark it uncertain; missing required legacy counters still fail.
                for name, value in usage.items():
                    if is_new:
                        if not (type(value) is int and 0 <= value <= 9007199254740991):
                            _fail("usage_invalid")
                    elif value is None and name not in ("input_tokens", "cached_input_tokens"):
                        _fail("usage_invalid")
                # Invalid numeric evidence is kept as an uncertain record:
                # readers._sanitize_token_record zeroes every token field and
                # billing records the invalid component.  No NaN/Infinity/
                # float/bool/negative value may enter totals.
                raw_inp = usage.get("input_tokens", 0)
                raw_outp = usage.get("output_tokens", 0)
                raw_cached = usage.get("cached_input_tokens", 0)
                raw_total = usage.get("total_tokens")
                inp = None if raw_inp is None else readers._safe_tokens(raw_inp)
                outp = None if raw_outp is None else readers._safe_tokens(raw_outp)
                cached = None if raw_cached is None else readers._safe_tokens(raw_cached)
                total = readers._safe_tokens(raw_total) if raw_total is not None else None
                invalid = ((inp is None and raw_inp is not None)
                           or (outp is None and raw_outp is not None)
                           or (cached is None and raw_cached is not None)
                           or (raw_total is not None and total is None))
                if invalid:
                    inp = outp = cached = 0
                    total = 0
                elif total is None or (not is_new and not total):
                    if inp is None or outp is None:
                        _fail("usage_invalid")
                    total = inp + outp
                record = {
                    "source": "codex", "ts": ts, "date": date,
                    "model": model or "codex-unknown", "input": inp,
                    "output": outp, "cache_read": cached, "cache_write": 0,
                    "total": total,
                    "session": None, "native_session": session,
                    "billing": readers._codex_billing(usage),
                }
                readers._sanitize_token_record(record, "codex")
                signature = _signature(usage)
                if is_new:
                    sid = _text(payload.get("thread_id")) or _text(payload.get("session_id")) or session
                    response = _text(payload.get("response_id"))
                    if not sid or not response:
                        _fail("usage_identity_missing")
                    key = identity("response", sid, response)
                    if key in new_seen:
                        if new_seen[key] != (signature, record["model"], record["billing"]):
                            _fail("usage_conflict", conflict_kind="modern_response_mismatch")
                        continue
                    append(modern, (record, key, signature))
                    new_seen[key] = (signature, record["model"], record["billing"])
                else:
                    cumulative = info.get("total_token_usage")
                    key = None
                    adjacent, prior = prior, None
                    if isinstance(cumulative, dict) and cumulative:
                        if any(type(v) is not int or v < 0 for v in cumulative.values()):
                            _fail("usage_invalid")
                        # Real producers recompute cumulative counters downward
                        # mid-session; a lower total is a new ledger baseline,
                        # not a conflict. Per-anchor dedup and anchor-mismatch
                        # checks still guard against double counting within
                        # either baseline.
                        # Session-less legacy logs retain their own file identity only.
                        if session:
                            anchor_scope = session
                        else:
                            if real_path is None:
                                real_path = os.path.realpath(path)
                            anchor_scope = real_path
                        cum_sig = _signature(cumulative)
                        cache_key = (anchor_scope, cum_sig)
                        anchor = legacy_anchor_cache.get(cache_key)
                        if anchor is None:
                            anchor = identity("legacy", anchor_scope, cum_sig)
                            legacy_anchor_cache[cache_key] = anchor
                        prior = (anchor, _complete_usage(cumulative))
                        current = (signature, record["model"], record["billing"])
                        if anchor in old_seen:
                            # v17 first-sight accounting: real producers
                            # rewrite the same cumulative snapshot after a
                            # resume — including across a model change — so a
                            # repeated anchor keeps the first record's usage,
                            # model and billing and ignores every later one.
                            # Zero/estimate state updates stay recognized for
                            # adjacency bookkeeping; dedup still guarantees the
                            # anchor counts exactly once.
                            continue
                        key = anchor
                        old_seen[anchor] = current
                    append(old, (record, key, signature))
            stable = reader.finish()
            if _change is not None:
                _change.append(reader.initial_change)
            opened = reader.initial
    except _NeedsSlowReparse:
        return parse_state(path, _change=_change, _allow_prefilter=False)
    except readers.CollectionIncompleteError:
        raise
    except OSError:
        _fail("read_failed")
    if modern and old:
        # Union accounting: modern entries whose (usage, model, billing) value
        # matches a legacy entry mirror it and are absorbed; the surplus has
        # no legacy evidence and joins the ledger as an independent
        # consumption (real producers persist incomplete responses in the
        # modern format only).
        def mirror_key(item):
            record = item[0]
            return (item[2], record["model"],
                    json.dumps(record["billing"], sort_keys=True))
        surplus = collections.Counter(map(mirror_key, modern))
        surplus -= collections.Counter(map(mirror_key, old))
        buckets = {}
        for item in modern:
            buckets.setdefault(mirror_key(item), []).append(item)
        for key, count in surplus.items():
            for source in buckets[key][:count]:
                append(old, source)
    # After absorption the legacy list holds the whole union; modern-only
    # files have no legacy evidence, so their records remain the record.
    chosen = old or modern
    return [r for r, _, _ in chosen], [k for _, k, _ in chosen], opened, stable
