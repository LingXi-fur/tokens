"""Read-only Antigravity conversation SQLite usage reader.

Only usage metadata (token counts, model name, step timestamp, and opaque IDs)
and tool-call file references (paths/URLs, used solely to attribute a session
to one local git repository) are extracted. Message text and summaries are
never extracted or retained.

Session attribution (tokens #51, #56, extended by #59)
----------------------------------------------------
Antigravity logs carry no workspace directory. For every conversation DB the
reader scans tool-call arguments and executed-tool file links. A path counts
only when it exists on this machine; the ``.git`` ancestor may be a directory
or a file (linked worktrees). ``Cwd`` arguments of command tools are directory
candidates handled by exactly the same rules — it is explicit working-directory
evidence, not a stronger vote:

1. Git rule (highest priority): if every path with a ``.git`` ancestor falls
   inside exactly one repository, that repository root becomes the record
   ``cwd``.
2. Project roots: when the git rule yields no single repository, paths are
   matched against ``TOKENS_PROJECT_ROOTS`` (absolute directories whose
   first-level children are projects, configured in ``config.project_roots``).
   Only paths under a configured root are considered here; other existing
   paths are ignored just like non-repository paths in the git rule. If those
   in-root paths all belong to one first-level child of one root, that child
   becomes ``cwd``. Nested roots use the most specific (longest) root, and
   the first-level child must be a directory (a root-level file is not a
   project child).

Several repositories/project children, several different ``Cwd`` values, or a
``Cwd`` in one project beside file evidence in another are conflicts and leave
``cwd`` empty (``None``) — attribution never guesses or takes a majority vote.
No valid path leaves ``cwd`` empty as well. Two path groups never count as
evidence: Antigravity's own data directory (``~/.gemini``, including brains and
temporary files) and anything outside every configured root without a ``.git``
ancestor (for example OS temp directories). Placeholder URLs such as
``file:///absolute/path/to/file#L1-L2`` do not exist here and are ignored.
Only tool metadata is read for evidence; assistant/user message text is never
inspected. A non-git ``cwd`` still counts as "outside git" in outcomes (no
commits or lines), but the dashboard's project lens groups by it.
"""
from __future__ import annotations

import contextlib
from datetime import datetime, timezone
import json
import os
import re
import sqlite3
import stat
from urllib.parse import quote, urlparse
from urllib.request import url2pathname

from . import config, readers

def resolve_default_roots(home: str | None = None) -> tuple[str, str]:
    """Default Antigravity conversation directories: App/IDE and CLI (`agy`)."""
    base = os.path.expanduser("~") if home is None else home
    return (
        os.path.normpath(os.path.join(base, ".gemini", "antigravity", "conversations")),
        os.path.normpath(os.path.join(base, ".gemini", "antigravity-cli", "conversations")),
    )


def resolve_roots(env=None, home: str | None = None) -> tuple[str, ...]:
    """Effective Antigravity conversation roots.

    When ``TOKENS_ANTIGRAVITY_DIR`` is set and non-empty, only that directory
    is scanned; otherwise both the App/IDE and CLI (`agy`) defaults are returned.
    """
    env_map = os.environ if env is None else env
    override = env_map.get("TOKENS_ANTIGRAVITY_DIR")
    if override:
        return (os.path.normpath(override),)
    return resolve_default_roots(home=home)


ROOT, CLI_ROOT = resolve_default_roots()

# Module-level counter for records skipped due to missing/unmatched step timestamps
# (exposed for future `doctor` diagnostics).
MISSING_TIME_COUNT = 0

_WIRE_VARINT = 0
_WIRE_FIXED64 = 1
_WIRE_BYTES = 2
_WIRE_FIXED32 = 5


class _BadProtobuf(Exception):
    """Raised when a protobuf payload is truncated, malformed, or uses an unknown wire type."""


def _read_varint(buf: bytes, pos: int) -> tuple[int, int]:
    result = 0
    shift = 0
    end = len(buf)
    while True:
        if pos >= end or shift >= 70:
            raise _BadProtobuf("truncated or oversized varint")
        byte = buf[pos]
        pos += 1
        result |= (byte & 0x7F) << shift
        if byte < 0x80:
            return result, pos
        shift += 7


def _iter_fields(buf: bytes):
    """Yield (field_number, wire_type, value) from a protobuf message."""
    pos = 0
    end = len(buf)
    while pos < end:
        byte = buf[pos]
        if byte < 0x80:
            key = byte
            pos += 1
        else:
            key, pos = _read_varint(buf, pos)
        field_num = key >> 3
        wire_type = key & 7
        if field_num == 0:
            raise _BadProtobuf("invalid field number 0")
        if wire_type == _WIRE_VARINT:
            if pos < end:
                byte = buf[pos]
                if byte < 0x80:
                    pos += 1
                    yield field_num, wire_type, byte
                    continue
            val, pos = _read_varint(buf, pos)
            yield field_num, wire_type, val
        elif wire_type == _WIRE_FIXED64:
            if pos + 8 > end:
                raise _BadProtobuf("truncated fixed64")
            yield field_num, wire_type, buf[pos : pos + 8]
            pos += 8
        elif wire_type == _WIRE_FIXED32:
            if pos + 4 > end:
                raise _BadProtobuf("truncated fixed32")
            yield field_num, wire_type, buf[pos : pos + 4]
            pos += 4
        elif wire_type == _WIRE_BYTES:
            if pos < end:
                byte = buf[pos]
                if byte < 0x80:
                    length = byte
                    pos += 1
                else:
                    length, pos = _read_varint(buf, pos)
            else:
                raise _BadProtobuf("truncated or oversized varint")
            if length < 0 or pos + length > end:
                raise _BadProtobuf("truncated length-delimited field")
            yield field_num, wire_type, buf[pos : pos + length]
            pos += length
        else:
            raise _BadProtobuf(f"unknown wire type {wire_type}")


def _connect_ro(path: str) -> sqlite3.Connection:
    uri = "file:" + quote(os.path.abspath(path)) + "?mode=ro"
    try:
        return sqlite3.connect(uri, uri=True, timeout=2)
    except sqlite3.Error:
        try:
            return sqlite3.connect(uri + "&immutable=1", uri=True, timeout=2)
        except sqlite3.Error as exc:
            readers._raise_sqlite_failure(exc, "antigravity")


def _decode_utf8(raw: bytes) -> str | None:
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return None
    return text if text else None


# Protobuf fields used as file evidence. Field numbers were verified against
# local Antigravity conversation databases (2026-12) and are parsed with the
# module's own varint reader — never by regexing the whole blob:
#
#   steps.metadata   1.1        Unix seconds of the step (existing timestamp).
#   steps.metadata   4          Tool call: 4.2 = tool name, 4.3 = JSON arguments
#                               (read_file {"Path": ...}, run_command
#                               {"CommandLine": ...}, edit/write_file {"Target": ...}).
#   steps.step_payload 140      Tool execution record:
#                       140.1      argument key/value map, value at subfield 2;
#                       140.2.6    google.protobuf.Any typed tool input
#                                  (6.1 type URL, 6.2 payload);
#                       140.2.3.9.2.1  file:/// link of the file the tool
#                                  operated on (URL-encoded, optional #L..
#                                  line fragment).
#
# Fields 19/20 (user/assistant prose) and 140.2.7 (system output artifact) are
# deliberately ignored: they are text/derived output, not tool input evidence.

#: ``file:///...`` URLs inside tool arguments/results.
_FILE_URL_RE = re.compile(r"file:///[^\s)\]\"'<>]+", re.IGNORECASE)
#: Absolute POSIX path tokens inside commands and JSON string values.
_ABS_PATH_RE = re.compile(r"(?<![\w:])/(?:[^\s\"'<>|;*?]+)")


def _iter_top_level_spans(buf: bytes):
    """Yield ``(field, wire_type, value)`` without copying big blobs.

    For length-delimited fields ``value`` is ``(start, length)`` so callers can
    slice only the interesting field; varint fields yield the decoded integer.
    """
    pos = 0
    end = len(buf)
    while pos < end:
        byte = buf[pos]
        if byte < 0x80:
            key = byte
            pos += 1
        else:
            key, pos = _read_varint(buf, pos)
        field_num = key >> 3
        wire_type = key & 7
        if field_num == 0:
            raise _BadProtobuf("invalid field number 0")
        if wire_type == _WIRE_VARINT:
            if pos < end:
                byte = buf[pos]
                if byte < 0x80:
                    pos += 1
                    yield field_num, wire_type, byte
                    continue
            value, pos = _read_varint(buf, pos)
            yield field_num, wire_type, value
        elif wire_type == _WIRE_FIXED64:
            if pos + 8 > end:
                raise _BadProtobuf("truncated fixed64")
            yield field_num, wire_type, None
            pos += 8
        elif wire_type == _WIRE_FIXED32:
            if pos + 4 > end:
                raise _BadProtobuf("truncated fixed32")
            yield field_num, wire_type, None
            pos += 4
        elif wire_type == _WIRE_BYTES:
            if pos < end:
                byte = buf[pos]
                if byte < 0x80:
                    length = byte
                    pos += 1
                else:
                    length, pos = _read_varint(buf, pos)
            else:
                raise _BadProtobuf("truncated or oversized varint")
            if length < 0 or pos + length > end:
                raise _BadProtobuf("truncated length-delimited field")
            yield field_num, wire_type, (pos, length)
            pos += length
        else:
            raise _BadProtobuf(f"unknown wire type {wire_type}")


_IS_POSIX_SEP = os.sep == "/"
# Protobuf wire tag for field 140, wire type 2 (length-delimited): (140 << 3) | 2 = 1122 -> 0xE2 0x08.
_FIELD_140_TAG = b"\xe2\x08"
# Above this size, use SQLite incremental BLOB I/O (Python 3.11+) so giant
# ignored protobuf fields (e.g. gen_metadata field 1.2, step_payload 140.2.7)
# are skipped with seek() instead of copied into Python bytes.
_BLOBOPEN_THRESHOLD = 16384
_BLOB_PEEK_BYTES = 256


class _BlobReader:
    """Small buffered reader over a SQLite Blob handle for fast protobuf varint skipping."""

    __slots__ = ("bl", "end", "pos", "buf", "buf_start", "buf_end")

    def __init__(self, bl, end: int):
        self.bl = bl
        self.end = end
        self.pos = 0
        self.buf = b""
        self.buf_start = 0
        self.buf_end = 0

    def _fill(self, limit: int) -> None:
        want = min(_BLOB_PEEK_BYTES, limit - self.pos)
        if want <= 0:
            raise _BadProtobuf("truncated or oversized varint")
        self.bl.seek(self.pos)
        data = self.bl.read(want)
        if not data:
            raise _BadProtobuf("truncated or oversized varint")
        self.buf = data
        self.buf_start = self.pos
        self.buf_end = self.pos + len(data)

    def read_varint(self, limit: int) -> int:
        pos = self.pos
        if pos >= limit:
            raise _BadProtobuf("truncated or oversized varint")
        if not (self.buf_start <= pos < self.buf_end):
            self._fill(limit)
        byte = self.buf[pos - self.buf_start]
        pos += 1
        if byte < 0x80:
            self.pos = pos
            return byte
        result = byte & 0x7F
        shift = 7
        while True:
            if pos >= limit or shift >= 70:
                raise _BadProtobuf("truncated or oversized varint")
            if pos >= self.buf_end:
                self.pos = pos
                self._fill(limit)
            byte = self.buf[pos - self.buf_start]
            pos += 1
            result |= (byte & 0x7F) << shift
            if byte < 0x80:
                self.pos = pos
                return result
            shift += 7

    def read_bytes(self, length: int, limit: int) -> bytes:
        pos = self.pos
        new_pos = pos + length
        if length < 0 or new_pos > limit:
            raise _BadProtobuf("truncated length-delimited field")
        if length == 0:
            return b""
        if self.buf_start <= pos and new_pos <= self.buf_end:
            self.pos = new_pos
            return self.buf[pos - self.buf_start : new_pos - self.buf_start]
        self.bl.seek(pos)
        data = self.bl.read(length)
        if len(data) != length:
            raise _BadProtobuf("truncated length-delimited field")
        self.pos = new_pos
        return data

    def skip_wire(self, wire_type: int, limit: int) -> None:
        if wire_type == _WIRE_VARINT:
            self.read_varint(limit)
        elif wire_type == _WIRE_FIXED64:
            if self.pos + 8 > limit:
                raise _BadProtobuf("truncated fixed64")
            self.pos += 8
        elif wire_type == _WIRE_FIXED32:
            if self.pos + 4 > limit:
                raise _BadProtobuf("truncated fixed32")
            self.pos += 4
        elif wire_type == _WIRE_BYTES:
            length = self.read_varint(limit)
            if length < 0 or self.pos + length > limit:
                raise _BadProtobuf("truncated length-delimited field")
            self.pos += length
        else:
            raise _BadProtobuf(f"unknown wire type {wire_type}")


def _execution_texts_from_field140_part(part: int, part_value: bytes):
    """Yield path-bearing strings from ``140.2.6`` (Any) or ``140.2.3`` (view)."""
    if not _has_path_bytes(part_value):
        return
    if part == 6:
        for any_field, any_wire, any_span in _iter_top_level_spans(part_value):
            if any_field == 2 and any_wire == _WIRE_BYTES:
                as_, al = any_span
                any_value = part_value[as_ : as_ + al]
                if _has_path_bytes(any_value):
                    yield from _iter_nested_strings(any_value)
    elif part == 3:
        for view, view_wire, view_span in _iter_top_level_spans(part_value):
            if view != 9 or view_wire != _WIRE_BYTES:
                continue
            vs, vl = view_span
            view_value = part_value[vs : vs + vl]
            if not _has_path_bytes(view_value):
                continue
            for link, link_wire, link_span in _iter_top_level_spans(view_value):
                if link != 2 or link_wire != _WIRE_BYTES:
                    continue
                ls, ll = link_span
                link_value = view_value[ls : ls + ll]
                for item, item_wire, item_span in _iter_top_level_spans(link_value):
                    if item == 1 and item_wire == _WIRE_BYTES:
                        its, itl = item_span
                        item_value = link_value[its : its + itl]
                        if _has_path_bytes(item_value):
                            decoded = _decode_utf8(item_value)
                            if decoded is not None:
                                yield decoded


def _execution_texts_blob(bl, end: int):
    """Yield path-bearing strings from a SQLite Blob handle on ``step_payload``.

    Seeks past non-140 top-level fields and past ``140.2.7`` (system output
    artifacts) without copying ignored megabytes into Python.
    """
    br = _BlobReader(bl, end)
    while br.pos < end:
        key = br.read_varint(end)
        field_num = key >> 3
        wire_type = key & 7
        if field_num == 0:
            raise _BadProtobuf("invalid field number 0")
        if field_num != 140 or wire_type != _WIRE_BYTES:
            br.skip_wire(wire_type, end)
            continue
        len140 = br.read_varint(end)
        end140 = br.pos + len140
        if len140 < 0 or end140 > end:
            raise _BadProtobuf("truncated length-delimited field")
        while br.pos < end140:
            k1 = br.read_varint(end140)
            f1 = k1 >> 3
            wt1 = k1 & 7
            if f1 == 0:
                raise _BadProtobuf("invalid field number 0")
            if f1 == 1 and wt1 == _WIRE_BYTES:
                l1 = br.read_varint(end140)
                sub_bytes = br.read_bytes(l1, end140)
                if _has_path_bytes(sub_bytes):
                    for k_arg, kw_arg, entry_span in _iter_top_level_spans(sub_bytes):
                        if k_arg == 2 and kw_arg == _WIRE_BYTES:
                            es, el = entry_span
                            entry = sub_bytes[es : es + el]
                            if _has_path_bytes(entry):
                                decoded = _decode_utf8(entry)
                                if decoded is not None:
                                    yield decoded
            elif f1 == 2 and wt1 == _WIRE_BYTES:
                l2 = br.read_varint(end140)
                end2 = br.pos + l2
                if l2 < 0 or end2 > end140:
                    raise _BadProtobuf("truncated length-delimited field")
                while br.pos < end2:
                    k2 = br.read_varint(end2)
                    f2 = k2 >> 3
                    wt2 = k2 & 7
                    if f2 == 0:
                        raise _BadProtobuf("invalid field number 0")
                    if (f2 == 6 or f2 == 3) and wt2 == _WIRE_BYTES:
                        lp = br.read_varint(end2)
                        part_value = br.read_bytes(lp, end2)
                        yield from _execution_texts_from_field140_part(f2, part_value)
                    else:
                        br.skip_wire(wt2, end2)
            else:
                br.skip_wire(wt1, end140)


def _has_path_bytes(buf: bytes) -> bool:
    """Fast ASCII precheck: valid UTF-8 for rooted paths or file: URLs must contain '/', '\\\\', or '%2'."""
    if _IS_POSIX_SEP:
        return b"/" in buf or b"%2" in buf
    return b"/" in buf or b"\\" in buf or b"%2" in buf


def _has_path_chars(text: str) -> bool:
    if _IS_POSIX_SEP:
        return "/" in text or "%2" in text
    return "/" in text or "\\" in text or "%2" in text


def _iter_nested_strings(buf: bytes, depth: int = 0):
    """Yield UTF-8 strings from a protobuf message (iterative, bounded depth)."""
    if depth > 8:
        return
    posix = _IS_POSIX_SEP
    stack = [(buf, depth)]
    while stack:
        cur, cur_depth = stack.pop()
        pos = 0
        end = len(cur)
        children = []
        while pos < end:
            byte = cur[pos]
            if byte < 0x80:
                key = byte
                pos += 1
            else:
                key, pos = _read_varint(cur, pos)
            field_num = key >> 3
            wire_type = key & 7
            if field_num == 0:
                raise _BadProtobuf("invalid field number 0")
            if wire_type == _WIRE_VARINT:
                if pos < end and cur[pos] < 0x80:
                    pos += 1
                else:
                    _, pos = _read_varint(cur, pos)
            elif wire_type == _WIRE_FIXED64:
                if pos + 8 > end:
                    raise _BadProtobuf("truncated fixed64")
                pos += 8
            elif wire_type == _WIRE_FIXED32:
                if pos + 4 > end:
                    raise _BadProtobuf("truncated fixed32")
                pos += 4
            elif wire_type == _WIRE_BYTES:
                if pos < end:
                    byte = cur[pos]
                    if byte < 0x80:
                        length = byte
                        pos += 1
                    else:
                        length, pos = _read_varint(cur, pos)
                else:
                    raise _BadProtobuf("truncated or oversized varint")
                if length < 0 or pos + length > end:
                    raise _BadProtobuf("truncated length-delimited field")
                if length > 0:
                    sub = cur[pos : pos + length]
                    if b"/" in sub or b"%2" in sub or (not posix and b"\\" in sub):
                        try:
                            decoded = sub.decode("utf-8")
                        except UnicodeDecodeError:
                            if cur_depth < 8:
                                children.append((sub, cur_depth + 1))
                        else:
                            if len(decoded) <= _MAX_EVIDENCE_TEXT:
                                yield decoded
                pos += length
            else:
                raise _BadProtobuf(f"unknown wire type {wire_type}")
        if children:
            for item in reversed(children):
                stack.append(item)


#: Argument-name fragments that can carry a path/command. File *content* and
#: replacement text are excluded: code that merely mentions a path is not
#: evidence of which project the session worked on.
_EVIDENCE_ARG_HINTS = ("path", "target", "command", "cmd", "cwd", "file",
                       "url", "uri", "dir")
#: Ignore very long strings (file contents); paths and commands are short.
_MAX_EVIDENCE_TEXT = 8192


def _iter_json_evidence(value, key: str | None = None):
    """Yield path/command-bearing strings from decoded tool arguments."""
    if isinstance(value, str):
        if key is None or any(hint in key.lower() for hint in _EVIDENCE_ARG_HINTS):
            yield value
    elif isinstance(value, dict):
        for name, item in value.items():
            yield from _iter_json_evidence(item, name if isinstance(name, str) else key)
    elif isinstance(value, list):
        for item in value:
            yield from _iter_json_evidence(item, key)


def _tool_call_texts_from_field4(field4_bytes: bytes, *, skip_decode: bool = False):
    """Yield tool-argument strings from a single ``steps.metadata`` field 4 message."""
    for sub_field, sub_wire, sub_value in _iter_top_level_spans(field4_bytes):
        if skip_decode or sub_field != 3 or sub_wire != _WIRE_BYTES:
            continue
        start, length = sub_value
        if length == 0:
            continue
        raw_arg = field4_bytes[start : start + length]
        if not _has_path_bytes(raw_arg):
            continue
        decoded = _decode_utf8(raw_arg)
        if decoded is None:
            continue
        try:
            parsed = json.loads(decoded)
        except (TypeError, ValueError):
            if len(decoded) <= _MAX_EVIDENCE_TEXT:
                yield decoded
        else:
            for item in _iter_json_evidence(parsed):
                if len(item) <= _MAX_EVIDENCE_TEXT:
                    yield item


def _tool_call_texts(meta: bytes):
    """Yield tool-argument strings from ``steps.metadata`` field 4.3."""
    for field, wire_type, value in _iter_top_level_spans(meta):
        if field != 4 or wire_type != _WIRE_BYTES:
            continue
        start, length = value
        yield from _tool_call_texts_from_field4(meta[start : start + length])


def _execution_texts(payload: bytes):
    """Yield path-bearing strings from ``steps.step_payload`` field 140."""
    if _FIELD_140_TAG not in payload or not _has_path_bytes(payload):
        return
    for field, wire_type, value in _iter_top_level_spans(payload):
        if field != 140 or wire_type != _WIRE_BYTES:
            continue
        start, length = value
        f140 = payload[start : start + length]
        if not _has_path_bytes(f140):
            continue
        for sub_field, sub_wire, sub_value in _iter_top_level_spans(f140):
            if sub_field == 1 and sub_wire == _WIRE_BYTES:
                # 140.1 argument map: entries have key=1, value=2.
                s1, l1 = sub_value
                sub_bytes = f140[s1 : s1 + l1]
                if not _has_path_bytes(sub_bytes):
                    continue
                for key, key_wire, entry_span in _iter_top_level_spans(sub_bytes):
                    if key == 2 and key_wire == _WIRE_BYTES:
                        es, el = entry_span
                        entry = sub_bytes[es : es + el]
                        if _has_path_bytes(entry):
                            decoded = _decode_utf8(entry)
                            if decoded is not None:
                                yield decoded
            elif sub_field == 2 and sub_wire == _WIRE_BYTES:
                s2, l2 = sub_value
                sub_bytes = f140[s2 : s2 + l2]
                if not _has_path_bytes(sub_bytes):
                    continue
                for part, part_wire, part_span in _iter_top_level_spans(sub_bytes):
                    if part == 6 and part_wire == _WIRE_BYTES:
                        # 140.2.6 google.protobuf.Any: payload at subfield 2.
                        ps, pl = part_span
                        part_value = sub_bytes[ps : ps + pl]
                        if not _has_path_bytes(part_value):
                            continue
                        for any_field, any_wire, any_span in _iter_top_level_spans(part_value):
                            if any_field == 2 and any_wire == _WIRE_BYTES:
                                as_, al = any_span
                                any_value = part_value[as_ : as_ + al]
                                if _has_path_bytes(any_value):
                                    yield from _iter_nested_strings(any_value)
                    elif part == 3 and part_wire == _WIRE_BYTES:
                        # 140.2.3 result view: file link at 3.9.2.1.
                        ps, pl = part_span
                        part_value = sub_bytes[ps : ps + pl]
                        if not _has_path_bytes(part_value):
                            continue
                        for view, view_wire, view_span in _iter_top_level_spans(part_value):
                            if view != 9 or view_wire != _WIRE_BYTES:
                                continue
                            vs, vl = view_span
                            view_value = part_value[vs : vs + vl]
                            if not _has_path_bytes(view_value):
                                continue
                            for link, link_wire, link_span in _iter_top_level_spans(view_value):
                                if link != 2 or link_wire != _WIRE_BYTES:
                                    continue
                                ls, ll = link_span
                                link_value = view_value[ls : ls + ll]
                                for item, item_wire, item_span in _iter_top_level_spans(link_value):
                                    if item == 1 and item_wire == _WIRE_BYTES:
                                        its, itl = item_span
                                        item_value = link_value[its : its + itl]
                                        if _has_path_bytes(item_value):
                                            decoded = _decode_utf8(item_value)
                                            if decoded is not None:
                                                yield decoded


def _path_candidates(text: str):
    """Yield raw path/URL candidates from one tool-call string.

    The whole string is tried too, so a JSON value such as
    ``/srv/My Project/file.py`` keeps its spaces.
    """
    yield text
    if ":///" in text:
        for match in _FILE_URL_RE.finditer(text):
            yield match.group(0)
    if "/" in text:
        for match in _ABS_PATH_RE.finditer(text):
            yield match.group(0)


def _normalise_path(raw: str) -> str | None:
    """Decode/normalise a candidate; drop fragments and non-absolute input."""
    if not raw or "\x00" in raw:
        return None
    if raw[:5].lower() == "file:":
        parsed = urlparse(raw)
        if parsed.netloc and parsed.netloc.lower() != "localhost":
            return None  # remote/UNC file URLs are never local evidence
        # url2pathname percent-decodes and, on Windows, turns
        # ``/C:/data/x`` or ``/c%3A/data/x`` into a drive path (C: data x).
        path = url2pathname(parsed.path)
    else:
        path = raw.split("#", 1)[0]
    path = path.strip()
    if not config._is_rooted_path(path):
        return None
    if os.sep == "/" and path.startswith("//"):
        path = "/" + path.lstrip("/")
    return path


def _canonical_repo(root: str) -> str:
    """Map a linked worktree to its repository's main root.

    A linked worktree has a ``.git`` *file* with ``gitdir:`` pointing at
    ``<main>/.git/worktrees/<name>``. Worktrees of one repository must count
    as the same repository, otherwise a session that visits both would look
    like it touched two repositories and lose attribution.
    """
    marker = os.path.join(root, ".git")
    if not os.path.isfile(marker):
        return root
    try:
        with open(marker, "r", encoding="utf-8", errors="replace") as handle:
            content = handle.read(4096)
    except OSError:
        return root
    for line in content.splitlines():
        if not line.startswith("gitdir:"):
            continue
        gitdir = line.split(":", 1)[1].strip()
        if not gitdir:
            return root
        if not os.path.isabs(gitdir):
            gitdir = os.path.join(root, gitdir)
        try:
            gitdir = os.path.realpath(gitdir)
        except (OSError, ValueError):
            return root
        if os.path.basename(gitdir) == ".git":
            return os.path.dirname(gitdir)
        if os.path.basename(os.path.dirname(gitdir)) == "worktrees":
            main_git = os.path.dirname(os.path.dirname(gitdir))
            if os.path.basename(main_git) == ".git":
                return os.path.dirname(main_git)
        return root
    return root


def _resolve_path(
    raw: str,
    path_cache: dict[str, tuple[str, bool] | None],
) -> tuple[str, bool] | None:
    """Resolve a raw candidate to ``(realpath, is_dir)`` if it exists."""
    path = _normalise_path(raw)
    if path is None:
        return None
    candidates = [path]
    trimmed = path.rstrip(".,;:")
    if trimmed and trimmed != path:
        candidates.append(trimmed)
    for candidate in candidates:
        if candidate in path_cache:
            resolved = path_cache[candidate]
        else:
            resolved = None
            try:
                mode = os.stat(candidate).st_mode
            except (OSError, ValueError):
                mode = 0
            if mode:
                try:
                    resolved = (os.path.realpath(candidate),
                                stat.S_ISDIR(mode))
                except (OSError, ValueError):
                    resolved = None
            path_cache[candidate] = resolved
        if resolved is not None:
            return resolved
    return None


def _repo_root(
    real_path: str,
    is_dir: bool,
    dir_cache: dict[str, str | None],
) -> str | None:
    """Nearest ancestor holding ``.git``, canonicalised to the main root."""
    base = real_path if is_dir else os.path.dirname(real_path)
    visited: list[str] = []
    result: str | None = None
    current = base
    while True:
        if current in dir_cache:
            result = dir_cache[current]
            break
        visited.append(current)
        marker = os.path.join(current, ".git")
        try:
            mode = os.stat(marker).st_mode
        except OSError:
            mode = 0
        if stat.S_ISDIR(mode) or stat.S_ISREG(mode):
            result = _canonical_repo(current)
            break
        parent = os.path.dirname(current)
        if parent == current:
            result = None
            break
        current = parent
    for directory in visited:
        dir_cache[directory] = result
    return result


def _project_for_candidate(
    raw: str,
    roots: list[str],
    path_cache: dict[str, tuple[str, bool] | None],
    project_cache: dict[str, str | None],
    child_cache: dict[str, bool],
) -> str | None:
    """First-level project directory under a configured root, if any.

    ``roots`` are absolute, existing directories. A candidate outside every
    root, equal to a root itself, or directly inside a root without a
    first-level directory (a root-level file) is not project evidence.
    """
    resolved = _resolve_path(raw, path_cache)
    if resolved is None:
        return None
    real = resolved[0]
    if real in project_cache:
        return project_cache[real]
    project = config.project_child(real, roots, child_cache)
    project_cache[real] = project
    return project


def _ignored_evidence_prefixes() -> tuple[str, ...]:
    """Directories that are tool state, never project evidence.

    Antigravity keeps its own conversations, brains and temporary files under
    ``~/.gemini`` (default ``~/.gemini/antigravity/conversations``). When a user
    configures a broad root such as ``$HOME``, those paths would otherwise name
    ``.gemini`` as a "project"; they are ignored instead. Paths outside every
    configured root and without a ``.git`` ancestor are already ignored by the
    attribution rules (for example OS temp directories), so they need no entry
    here and a project can still live in a temporary checkout.
    """
    candidates = [
        *_get_roots(),
        os.path.join(os.path.expanduser("~"), ".gemini"),
    ]
    prefixes: set[str] = set()
    for candidate in candidates:
        try:
            real = os.path.realpath(os.path.abspath(os.fspath(candidate)))
        except (OSError, ValueError):
            continue
        if real and os.path.dirname(real) != real:
            prefixes.add(real)
    return tuple(prefixes)


def _normalise_ignored_prefixes(
    prefixes: tuple[str, ...],
) -> tuple[tuple[str, str], ...]:
    out = []
    for prefix in prefixes:
        norm_prefix = os.path.normcase(os.path.normpath(prefix))
        sep_prefix = norm_prefix if norm_prefix.endswith(os.sep) else norm_prefix + os.sep
        out.append((norm_prefix, sep_prefix))
    return tuple(out)


def _is_ignored_norm(real: str, norm_prefixes: tuple[tuple[str, str], ...]) -> bool:
    if not norm_prefixes:
        return False
    norm_real = os.path.normcase(os.path.normpath(real))
    for norm_prefix, sep_prefix in norm_prefixes:
        if norm_real == norm_prefix or norm_real.startswith(sep_prefix):
            return True
    return False


def _is_ignored_evidence(real: str, prefixes: tuple[str, ...]) -> bool:
    return _is_ignored_norm(real, _normalise_ignored_prefixes(prefixes))


_SCAN_CACHE: dict | None = None


@contextlib.contextmanager
def scan_cache():
    """Share filesystem/project-root lookup caches across DBs in one read_all() scan."""
    global _SCAN_CACHE
    if _SCAN_CACHE is not None:
        yield
        return
    roots = sorted(config.project_roots(), key=len, reverse=True)
    ignored = _ignored_evidence_prefixes()
    state = {
        "roots": roots,
        "norm_ignored": _normalise_ignored_prefixes(ignored),
        "path_cache": {},
        "dir_cache": {},
        "project_cache": {},
        "child_cache": {},
    }
    _SCAN_CACHE = state
    try:
        yield
    finally:
        _SCAN_CACHE = None


def _project_for_real(
    real: str,
    roots: list[str],
    project_cache: dict[str, str | None],
    child_cache: dict[str, bool],
) -> str | None:
    if real in project_cache:
        return project_cache[real]
    project = config.project_child(real, roots, child_cache)
    project_cache[real] = project
    return project


def _candidate_targets(
    raw: str,
    roots: list[str],
    path_cache: dict[str, tuple[str, bool] | None],
    dir_cache: dict[str, str | None],
    project_cache: dict[str, str | None],
    child_cache: dict[str, bool],
    ignored: tuple[str, ...],
) -> tuple[str | None, str | None]:
    """Resolve one candidate to its single repo and project-child evidence.

    ``Cwd`` values from command tools are ordinary directory candidates here:
    they resolve like a file path, so the same single-repository / single-child
    rules apply. A Cwd in another project conflicts with file evidence (both
    enter the sets and the session stays ambiguous); multiple different Cwds do
    the same.
    """
    resolved = _resolve_path(raw, path_cache)
    if resolved is None:
        return None, None
    real, is_dir = resolved
    if _is_ignored_evidence(real, ignored):
        return None, None
    repo = _repo_root(real, is_dir, dir_cache)
    project = (_project_for_real(real, roots, project_cache, child_cache)
               if roots else None)
    return repo, project


def _extract_steps(
    con: sqlite3.Connection,
) -> tuple[dict[int, int], int, str | None]:
    """Read steps once: timestamps, damage count, and the session's cwd.

    Returns ``(step_ts, partial, cwd)``. A metadata blob that fails to decode
    as protobuf is counted as a partially damaged record. ``cwd`` is the single
    repository root evidenced by tool-call file paths, or — when the git rule
    finds no single repository — the single first-level project directory
    under ``TOKENS_PROJECT_ROOTS``. Anything ambiguous stays ``None``.
    """
    step_ts: dict[int, int] = {}
    partial = 0
    repos: set[str] = set()
    projects: set[str] = set()
    ambiguous = False
    if _SCAN_CACHE is not None:
        roots = _SCAN_CACHE["roots"]
        norm_ignored = _SCAN_CACHE["norm_ignored"]
        path_cache = _SCAN_CACHE["path_cache"]
        dir_cache = _SCAN_CACHE["dir_cache"]
        project_cache = _SCAN_CACHE["project_cache"]
        child_cache = _SCAN_CACHE["child_cache"]
    else:
        # Most-specific root wins when roots are nested.
        roots = sorted(config.project_roots(), key=len, reverse=True)
        norm_ignored = _normalise_ignored_prefixes(_ignored_evidence_prefixes())
        path_cache: dict[str, tuple[str, bool] | None] = {}
        dir_cache: dict[str, str | None] = {}
        project_cache: dict[str, str | None] = {}
        child_cache: dict[str, bool] = {}

    seen_texts: set[str] = set()
    seen_raws: set[str] = set()

    def record_text(text: str) -> None:
        nonlocal ambiguous
        if ambiguous or not _has_path_chars(text) or text in seen_texts:
            return
        seen_texts.add(text)
        for raw in _path_candidates(text):
            if raw in seen_raws:
                continue
            seen_raws.add(raw)
            resolved = _resolve_path(raw, path_cache)
            if resolved is None:
                continue
            real, is_dir = resolved
            if _is_ignored_norm(real, norm_ignored):
                continue
            repo = _repo_root(real, is_dir, dir_cache)
            if repo is not None:
                repos.add(repo)
                if len(repos) > 1:
                    ambiguous = True
                    return
                if projects:
                    repo_project = (
                        _project_for_candidate(
                            repo, roots, path_cache, project_cache, child_cache
                        )
                        if roots
                        else None
                    )
                    if projects != {repo_project}:
                        ambiguous = True
                        return
            elif roots:
                project = _project_for_real(real, roots, project_cache, child_cache)
                if project is not None:
                    # Project children from files inside a repository
                    # (including sibling worktrees of that repo) are
                    # not independent project evidence; only non-git
                    # paths can conflict with a single repository.
                    projects.add(project)
                    if len(projects) > 1:
                        ambiguous = True
                        return
                    if len(repos) == 1:
                        repo_only = next(iter(repos))
                        repo_project = _project_for_candidate(
                            repo_only, roots, path_cache, project_cache, child_cache
                        )
                        if projects != {repo_project}:
                            ambiguous = True
                            return

    use_blobopen = hasattr(con, "blobopen")
    if use_blobopen:
        step_query = (
            "SELECT rowid, idx, metadata, "
            f"CASE WHEN typeof(step_payload)='blob' AND length(step_payload)<={_BLOBOPEN_THRESHOLD} "
            "THEN step_payload ELSE NULL END, "
            "CASE WHEN typeof(step_payload)='blob' THEN length(step_payload) ELSE 0 END "
            "FROM steps"
        )
    else:
        step_query = "SELECT NULL, idx, metadata, step_payload, 0 FROM steps"

    for rowid, idx, meta, payload, pl_len in con.execute(step_query):
        if type(idx) is not int:
            continue
        if isinstance(meta, (bytes, bytearray)):
            meta_bytes = meta if type(meta) is bytes else bytes(meta)
            try:
                tool_spans: list[tuple[int, int]] = []
                for f1, wt1, val1 in _iter_top_level_spans(meta_bytes):
                    if f1 == 1 and wt1 == _WIRE_BYTES:
                        s1, l1 = val1
                        for f2, wt2, val2 in _iter_top_level_spans(
                            meta_bytes[s1 : s1 + l1]
                        ):
                            if f2 == 1 and wt2 == _WIRE_VARINT and val2 > 0:
                                step_ts[idx] = val2
                                break
                    elif f1 == 4 and wt1 == _WIRE_BYTES:
                        tool_spans.append(val1)
                for s4, l4 in tool_spans:
                    for text in _tool_call_texts_from_field4(
                        meta_bytes[s4 : s4 + l4], skip_decode=ambiguous
                    ):
                        record_text(text)
            except _BadProtobuf:
                partial += 1
        if not ambiguous:
            if isinstance(payload, (bytes, bytearray)):
                try:
                    pl_bytes = payload if type(payload) is bytes else bytes(payload)
                    for text in _execution_texts(pl_bytes):
                        record_text(text)
                        if ambiguous:
                            break
                except _BadProtobuf:
                    # Damaged execution payloads never affect usage accounting.
                    pass
            elif use_blobopen and pl_len > _BLOBOPEN_THRESHOLD and rowid is not None:
                try:
                    with con.blobopen("steps", "step_payload", rowid, readonly=True) as bl:
                        for text in _execution_texts_blob(bl, pl_len):
                            record_text(text)
                            if ambiguous:
                                break
                except _BadProtobuf:
                    # Damaged execution payloads never affect usage accounting.
                    pass

    if len(repos) == 1:
        repo = next(iter(repos))
        # A single repository only wins when no other project contradicts it:
        # a Cwd/file in a non-git project beside this repository is a conflict,
        # otherwise the session would be credited to the repository while a
        # real project reference points elsewhere. The only acceptable project
        # evidence is the first-level child that actually contains the repo.
        repo_project = (_project_for_candidate(
            repo, roots, path_cache, project_cache, child_cache)
            if roots else None)
        cwd = repo if not projects or projects == {repo_project} else None
    elif not repos and len(projects) == 1:
        cwd = next(iter(projects))
    else:
        cwd = None
    return step_ts, partial, cwd


def _parse_usage(raw_usage: bytes) -> tuple[int, int, int] | None:
    """Decode field 1.4: (input=1.4.2, output=1.4.3, cache_read=1.4.5).

    1.4.9 and 1.4.10 are output sub-breakdowns and are intentionally ignored
    so they are never double-counted.
    """
    inp = 0
    outp = 0
    cache_read = 0
    for f, wt, val in _iter_fields(raw_usage):
        if wt != _WIRE_VARINT:
            continue
        if f == 2:
            inp = val
        elif f == 3:
            outp = val
        elif f == 5:
            cache_read = val
    return inp, outp, cache_read


def _parse_kv_entry(raw_kv: bytes) -> tuple[str | None, bytes | None]:
    key = None
    val = None
    val_seen = False
    for f, wt, v in _iter_fields(raw_kv):
        if f == 1 and wt == _WIRE_BYTES:
            key = _decode_utf8(v)
        elif f == 2 and wt == _WIRE_BYTES:
            # Reject duplicate value fields instead of letting last-wins spoof evidence.
            val = None if val_seen else v
            val_seen = True
    return key, val


# Only keep a boolean for a known Antigravity selector. Never copy generic
# provider metadata into the records cache or expose the raw enum in a report.
_NEON_NAMES = ("gemini-4-neon", "gemini-4-neon-s")
_HYDROGEN_HIGH = "gemini-4-hydrogen-tiered-high"


def _remember_usage_key(kv, key, value):
    if key not in ("request_id", "cascade_id", "last_step_index", "model_enum"):
        return
    if key == "model_enum" and (key in kv or value is None):
        kv[key] = b""  # Duplicate or missing evidence cannot authorize a reference.
    elif value is not None:
        kv[key] = value


def _finish_gen_row(
    usage_bytes: bytes | None,
    model: str | None,
    kv: dict[str, bytes],
) -> dict | None:
    if usage_bytes is None:
        return None

    usage = _parse_usage(usage_bytes)
    if usage is None:
        return None

    inp, outp, cache_read = usage
    request_id = _decode_utf8(kv["request_id"]) if "request_id" in kv else None
    cascade_id = _decode_utf8(kv["cascade_id"]) if "cascade_id" in kv else None

    step_index: int | None = None
    if "last_step_index" in kv:
        raw_idx = kv["last_step_index"]
        try:
            step_index = int(raw_idx.decode("ascii"))
        except (UnicodeDecodeError, ValueError):
            step_index = None

    return {
        "usage": (inp, outp, cache_read),
        "model": model or "antigravity-unknown",
        **({"_neon_slot": kv.get("model_enum") == b"MODEL_PLACEHOLDER_M535"}
           if model in _NEON_NAMES else {}),
        **({"hydrogen_reference": kv.get("model_enum") == b"MODEL_PLACEHOLDER_M530"}
           if model == _HYDROGEN_HIGH else {}),
        "request_id": request_id,
        "cascade_id": cascade_id,
        "step_index": step_index,
    }


def _parse_gen_row(raw_data: bytes) -> dict | None:
    """Parse one gen_metadata.data blob. Returns None if malformed or lacking 1.4."""
    outer_1: bytes | None = None
    for f, wt, val in _iter_top_level_spans(raw_data):
        if f == 1 and wt == _WIRE_BYTES:
            s, l = val
            outer_1 = raw_data[s : s + l]
            break
    if outer_1 is None:
        return None

    usage_bytes: bytes | None = None
    model: str | None = None
    kv: dict[str, bytes] = {}

    for f, wt, val in _iter_top_level_spans(outer_1):
        if f == 4 and wt == _WIRE_BYTES:
            s, l = val
            usage_bytes = outer_1[s : s + l]
        elif f == 19 and wt == _WIRE_BYTES:
            s, l = val
            model = _decode_utf8(outer_1[s : s + l])
        elif f == 20 and wt == _WIRE_BYTES:
            s, l = val
            k, v = _parse_kv_entry(outer_1[s : s + l])
            _remember_usage_key(kv, k, v)

    return _finish_gen_row(usage_bytes, model, kv)


def _parse_gen_row_blob(bl) -> dict | None:
    """Parse one gen_metadata.data SQLite Blob handle, skipping ignored large fields."""
    end = len(bl)
    br = _BlobReader(bl, end)
    inner_end: int | None = None
    while br.pos < end:
        key = br.read_varint(end)
        f = key >> 3
        wt = key & 7
        if f == 0:
            raise _BadProtobuf("invalid field number 0")
        if f == 1 and wt == _WIRE_BYTES:
            ln = br.read_varint(end)
            inner_end = br.pos + ln
            if ln < 0 or inner_end > end:
                raise _BadProtobuf("truncated length-delimited field")
            break
        br.skip_wire(wt, end)
    if inner_end is None:
        return None

    usage_bytes: bytes | None = None
    model: str | None = None
    kv: dict[str, bytes] = {}

    while br.pos < inner_end:
        key = br.read_varint(inner_end)
        f = key >> 3
        wt = key & 7
        if f == 0:
            raise _BadProtobuf("invalid field number 0")
        if wt == _WIRE_BYTES and (f == 4 or f == 19 or f == 20):
            ln = br.read_varint(inner_end)
            val = br.read_bytes(ln, inner_end)
            if f == 4:
                usage_bytes = val
            elif f == 19:
                model = _decode_utf8(val)
            else:
                k, v = _parse_kv_entry(val)
                _remember_usage_key(kv, k, v)
        else:
            br.skip_wire(wt, inner_end)

    return _finish_gen_row(usage_bytes, model, kv)


def _get_roots() -> tuple[str, ...]:
    override = os.environ.get("TOKENS_ANTIGRAVITY_DIR")
    if override:
        return (override,)
    roots: list[str] = []
    seen: set[str] = set()
    for candidate in (ROOT, CLI_ROOT):
        if not candidate:
            continue
        norm = os.path.normcase(os.path.normpath(candidate))
        if norm in seen:
            continue
        seen.add(norm)
        roots.append(candidate)
    return tuple(roots)


def _get_root() -> str:
    roots = _get_roots()
    return roots[0] if roots else ROOT


def _db_freshness(path: str, st: os.stat_result) -> tuple[int, int]:
    """Return (latest_mtime_ns, total_bytes) including any sibling SQLite WAL."""
    mtime_ns = st.st_mtime_ns
    size = st.st_size
    try:
        wal = os.stat(path + "-wal")
    except OSError:
        return mtime_ns, size
    return max(mtime_ns, wal.st_mtime_ns), size + wal.st_size


def discover() -> list[str]:
    """List *.db files across Antigravity conversation directories without opening them.

    Deduplicates symlinks, hardlinks, and same-named conversation DB copies
    appearing across App/IDE and CLI roots (keeping the fresher copy when
    distinct files share a conversation filename).
    """
    paths: list[str] = []
    seen_real: set[str] = set()
    seen_inodes: set[tuple[int, int]] = set()
    by_name: dict[str, tuple[int, tuple[int, int]]] = {}
    for root in _get_roots():
        try:
            names = sorted(os.listdir(root))
        except OSError:
            continue
        for name in names:
            if not name.endswith(".db") or name == "conversation_summaries.db":
                continue
            full = os.path.join(root, name)
            try:
                st = os.stat(full)
            except OSError:
                continue
            if not stat.S_ISREG(st.st_mode):
                continue
            try:
                real = os.path.normcase(os.path.realpath(full))
            except OSError:
                real = os.path.normcase(os.path.abspath(full))
            if real in seen_real:
                continue
            inode = (st.st_dev, st.st_ino) if st.st_ino else None
            if inode is not None and inode in seen_inodes:
                continue
            seen_real.add(real)
            if inode is not None:
                seen_inodes.add(inode)
            name_key = os.path.normcase(name)
            freshness = _db_freshness(full, st)
            prev = by_name.get(name_key)
            if prev is not None:
                prev_idx, prev_freshness = prev
                if freshness > prev_freshness:
                    paths[prev_idx] = full
                    by_name[name_key] = (prev_idx, freshness)
                continue
            by_name[name_key] = (len(paths), freshness)
            paths.append(full)
    return paths


def parse_state(path: str) -> tuple[list[dict], int]:
    """Parse one conversation DB.

    Returns (records, partial).  A database that is not SQLite or lacks the
    expected schema raises CorruptSourceFile (the whole file is unusable);
    locks and WAL/availability errors stay retryable OSError read failures.
    Individual rows that fail to decode as protobuf count as ``partial``.
    """
    global MISSING_TIME_COUNT

    if os.path.basename(path) == "conversation_summaries.db":
        return [], 0

    out: list[dict] = []
    partial = 0
    seen_requests: set[str] = set()

    con = _connect_ro(path)

    try:
        step_ts, bad_steps, cwd = _extract_steps(con)
        partial += bad_steps
        use_blobopen = hasattr(con, "blobopen")
        if use_blobopen:
            gen_query = (
                "SELECT rowid, "
                f"CASE WHEN typeof(data)='blob' AND length(data)>{_BLOBOPEN_THRESHOLD} "
                "THEN NULL ELSE data END, "
                "typeof(data)='blob' FROM gen_metadata"
            )
        else:
            gen_query = "SELECT NULL, data, 0 FROM gen_metadata"
        for rowid, raw_data, is_blob in con.execute(gen_query):
            if raw_data is not None:
                if not isinstance(raw_data, (bytes, bytearray)):
                    partial += 1
                    continue
                try:
                    parsed = _parse_gen_row(
                        raw_data if type(raw_data) is bytes else bytes(raw_data)
                    )
                except _BadProtobuf:
                    partial += 1
                    continue
            elif use_blobopen and is_blob and rowid is not None:
                try:
                    with con.blobopen("gen_metadata", "data", rowid, readonly=True) as bl:
                        parsed = _parse_gen_row_blob(bl)
                except _BadProtobuf:
                    partial += 1
                    continue
            else:
                partial += 1
                continue
            if parsed is None:
                partial += 1
                continue

            inp, outp, cache_read = parsed["usage"]
            if inp + outp + cache_read == 0:
                continue

            req_id = parsed["request_id"]
            if req_id is not None:
                if req_id in seen_requests:
                    continue
                seen_requests.add(req_id)

            step_idx = parsed["step_index"]
            unix_sec = step_ts.get(step_idx) if step_idx is not None else None
            if unix_sec is None or unix_sec <= 0:
                MISSING_TIME_COUNT += 1
                continue

            try:
                ts = datetime.fromtimestamp(unix_sec, tz=timezone.utc).strftime(
                    "%Y-%m-%dT%H:%M:%SZ"
                )
            except (OverflowError, OSError, ValueError):
                MISSING_TIME_COUNT += 1
                continue

            date = readers._to_local_date(ts)
            if not date:
                MISSING_TIME_COUNT += 1
                continue

            billing = readers._antigravity_billing({
                "input": inp,
                "output": outp,
                "cache_read": cache_read,
            })
            out.append({
                "source": "antigravity",
                "ts": ts,
                "date": date,
                "model": parsed["model"],
                **({key: parsed[key] for key in ("_neon_slot", "hydrogen_reference")
                    if key in parsed}),
                "input": inp,
                "output": outp,
                "cache_read": cache_read,
                "cache_write": 0,
                "total": inp + outp + cache_read,
                "session": parsed["cascade_id"],
                "cwd": cwd,
                "billing": billing,
            })
    except sqlite3.Error as exc:
        readers._raise_sqlite_failure(exc, "antigravity")
    finally:
        con.close()
    return out, partial


def resolve_selector_references(records):
    """Require consistent variant evidence, plus a base observation for Neon.

    A selector is only an estimate of the family, never a distinct official
    rate for the variant. Recompute on warm reads, including after removing
    the last base observation. Do not mutate records shared with the cache.
    """
    base_seen = False
    base_ok = True
    variants, hydrogen = [], []
    for index, row in enumerate(records):
        if row.get("source") != "antigravity":
            continue
        if row.get("model") == _HYDROGEN_HIGH:
            hydrogen.append(index)
            continue
        if row.get("model") not in _NEON_NAMES:
            continue
        item = dict(row)
        item.pop("neon_reference", None)
        matches = item.pop("_neon_slot", False) is True
        records[index] = item
        if item["model"] == "gemini-4-neon":
            base_seen = True
            base_ok &= matches
        else:
            variants.append((item, matches))
    if not all(records[i].get("hydrogen_reference") is True for i in hydrogen):
        # Mixed selectors must not yield different raw CLI and dashboard costs.
        for i in hydrogen:
            records[i] = dict(records[i], hydrogen_reference=False)
    if base_seen and base_ok and all(matches for _, matches in variants):
        for item, _ in variants:
            item["neon_reference"] = True


def parse(path: str) -> list[dict]:
    return parse_state(path)[0]
