"""End-to-end privacy canary test across all five log sources and artifacts.

Seeds a unique canary string into every conversation-body field of all five
supported local sources (Claude Code, Codex, Gemini CLI, OpenCode, Antigravity)
inside a temporary HOME, exercises every CLI report, JSON command, live-server
endpoint, cache file, and Node-rendered Cost CSV, and asserts the canary never
appears in raw, JSON-escaped, or base64 form.

Documented intentional title channel
------------------------------------
Per ``docs/data-and-privacy.html`` (#reports, #anonymize) and
``docs/zh/data-and-privacy.html`` (#records, #reports, #anonymized-report),
non-anonymized interactive dashboards (``dashboard.html``) and non-anonymized
``tokens serve`` (``/``, ``/api/snapshot``, and its non-anonymized recovery
cache ``live-snapshot/last.json``) may derive a short Claude session title from
the first line (<= 60 chars) of the first suitable Claude user message;
``--anonymize`` strips derived titles completely.

To keep both guarantees sharp:
- ``CANARY`` is placed in every body field across all five sources (including
  Claude's 2nd line, 2nd text block, 2nd user turn, assistant reply, thinking,
  tool arguments, tool output, summary event, and rate-limit error body) and
  must have **zero** occurrences everywhere without exception.
- ``CLAUDE_TITLE_CANARY`` is placed on line 1 of Claude's first user message
  and must have **zero** occurrences in all caches (``records-v8.json``,
  ``quota-v1.json``, ``outcomes-blame-v1.json``), ``--html``,
  ``--dashboard --anonymize``, ``serve --anonymize``, ``serve /api/status``,
  all ``--json`` commands, and Cost CSV; in non-anonymized dashboard/serve
  payloads it is whitelisted **only** in the documented session-title slots.
"""
from __future__ import annotations

from tests import _hermetic  # noqa: F401
from tests import _node

import base64
from contextlib import redirect_stdout
import copy
from datetime import datetime, timedelta, timezone
import http.client
import io
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from tokens_cli import (  # noqa: E402
    antigravity_usage,
    cli,
    config,
    dashboard_wire,
    live_dashboard,
    live_snapshot,
    outcomes,
    readers,
)

CANARY = "CANARY-7f3a9c-正文不许出现"
CLAUDE_TITLE_CANARY = "CANARY-TITLE-7f3a9c-首行正文"
ALL_SOURCES = ("claude", "codex", "gemini", "opencode", "antigravity", "cline")
CLAUDE_SID = "claude-canary-session-001"
GIT_EMAIL = "synthetic-canary@example.com"
GIT_NAME = "Synthetic Canary"

COST_CORE_JS = SRC / "tokens_cli" / "dashboard_assets" / "cost_core.js"
DASHBOARD_JS = SRC / "tokens_cli" / "dashboard_assets" / "dashboard.js"
HAVE_NODE = shutil.which("node") is not None


# ---------- Canary encoding & scanning helpers ----------

def _canary_patterns(needle: str) -> list[tuple[str, bytes]]:
    """Return (form_name, needle_bytes) for raw, JSON-escaped, and base64."""
    raw = needle.encode("utf-8")
    json_escaped_lower = json.dumps(needle, ensure_ascii=True)[1:-1]
    json_escaped_upper = re.sub(
        r"\\u([0-9a-f]{4})",
        lambda match: "\\u" + match.group(1).upper(),
        json_escaped_lower,
    )
    b64_full = base64.b64encode(raw).decode("ascii")
    b64_unpadded = b64_full.rstrip("=")
    patterns = [
        ("raw", raw),
        ("json_escaped", json_escaped_lower.encode("ascii")),
    ]
    if json_escaped_upper != json_escaped_lower:
        patterns.append(("json_escaped_upper", json_escaped_upper.encode("ascii")))
    patterns.append(("base64", b64_full.encode("ascii")))
    if b64_unpadded != b64_full:
        patterns.append(("base64_unpadded", b64_unpadded.encode("ascii")))
    # base64 encodes 3-byte groups, so text before the canary shifts every
    # character unless the prefix length is a multiple of 3. Encode the canary
    # at all three offsets and keep only the middle: the first group can mix
    # with prefix bytes and the last group with whatever follows.
    for offset in range(3):
        encoded = base64.b64encode(b"\0" * offset + raw).decode("ascii").rstrip("=")
        middle = encoded[4 if offset else 0:-4]
        patterns.append((f"base64_offset{offset}", middle.encode("ascii")))
    return patterns


def _snippet_around(blob: bytes, index: int, length: int, radius: int = 80) -> str:
    start = max(0, index - radius)
    end = min(len(blob), index + length + radius)
    excerpt = blob[start:end].decode("utf-8", errors="replace")
    return repr(excerpt)


def _find_canary_hits(data: bytes | str, needle: str) -> list[tuple[str, int, str]]:
    blob = data.encode("utf-8") if isinstance(data, str) else bytes(data)
    hits: list[tuple[str, int, str]] = []
    for form, pattern in _canary_patterns(needle):
        pos = blob.find(pattern)
        if pos != -1:
            hits.append((form, pos, _snippet_around(blob, pos, len(pattern))))
    return hits


def _assert_no_canary(
    test: unittest.TestCase,
    data: bytes | str,
    location: str,
    *,
    needle: str = CANARY,
) -> None:
    hits = _find_canary_hits(data, needle)
    if hits:
        details = "; ".join(
            f"form={form} at offset {pos}, context={snippet}"
            for form, pos, snippet in hits
        )
        test.fail(f"Privacy canary leaked in {location}: {details}")


# ---------- Dashboard wire extraction & documented title whitelist ----------

def _extract_embedded_wire(html: str) -> tuple[dict, str]:
    """Extract the embedded wire JSON object from rendered dashboard HTML."""
    for marker in ("const WIRE = ", "const WIRE=", "const RAW_DATA=", "const DATA="):
        start = html.find(marker)
        if start != -1:
            break
    else:
        raise AssertionError("Could not locate embedded dashboard wire in HTML")
    json_start = html.index("{", start + len(marker))
    decoder = json.JSONDecoder()
    wire, json_end = decoder.raw_decode(html, json_start)
    outside_html = html[:json_start] + html[json_end:]
    return wire, outside_html


def _strip_documented_claude_title_slots(payload: dict, claude_sid: str) -> dict:
    """Remove ONLY the documented Claude session-title slots from a payload copy.

    Documented in:
      - docs/data-and-privacy.html (#reports -> Interactive dashboard)
      - docs/zh/data-and-privacy.html (#records, #reports -> 交互式 Dashboard)
    """
    cleaned = copy.deepcopy(payload)
    day_details = cleaned.get("day_details")
    if isinstance(day_details, dict):
        for detail in day_details.values():
            if not isinstance(detail, dict):
                continue
            for key in ("sessions", "top_sessions"):
                rows = detail.get(key)
                if isinstance(rows, list):
                    for row in rows:
                        if isinstance(row, list) and len(row) >= 3 and row[2] == claude_sid:
                            row[0] = ""
            flow = detail.get("flow")
            if isinstance(flow, dict):
                model_sessions = flow.get("model_session")
                if isinstance(model_sessions, list):
                    for row in model_sessions:
                        if isinstance(row, list) and len(row) >= 3 and row[2] == claude_sid:
                            row[1] = ""
    return cleaned


# ---------- Protobuf helpers for synthetic Antigravity SQLite ----------

def _encode_varint(value: int) -> bytes:
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            break
    return bytes(out)


def _pb_varint(field_num: int, value: int) -> bytes:
    return _encode_varint((field_num << 3) | 0) + _encode_varint(value)


def _pb_bytes(field_num: int, payload: bytes) -> bytes:
    return _encode_varint((field_num << 3) | 2) + _encode_varint(len(payload)) + payload


def _pb_str(field_num: int, text: str) -> bytes:
    return _pb_bytes(field_num, text.encode("utf-8"))


# ---------- Synthetic fixture builders for all 5 sources ----------

def _git(repo: Path, *args: str, date_epoch: int | None = None) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env["GIT_AUTHOR_EMAIL"] = GIT_EMAIL
    env["GIT_AUTHOR_NAME"] = GIT_NAME
    env["GIT_COMMITTER_EMAIL"] = GIT_EMAIL
    env["GIT_COMMITTER_NAME"] = GIT_NAME
    if date_epoch is not None:
        stamp = f"{int(date_epoch)} +0000"
        env["GIT_AUTHOR_DATE"] = stamp
        env["GIT_COMMITTER_DATE"] = stamp
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        env=env,
        capture_output=True,
        check=True,
    )


def _build_synthetic_git_repo(repo_dir: Path, commit_epoch: int) -> Path:
    repo_dir.mkdir(parents=True, exist_ok=True)
    _git(repo_dir, "init", "-q")
    _git(repo_dir, "config", "user.email", GIT_EMAIL)
    _git(repo_dir, "config", "user.name", GIT_NAME)
    code_file = repo_dir / "a.py"
    code_file.write_text(
        f"# {CANARY}\ndef canary_helper():\n    return 42\n",
        encoding="utf-8",
    )
    _git(repo_dir, "add", "-A")
    _git(
        repo_dir,
        "commit",
        "-q",
        "-m",
        f"feat: synthetic commit containing {CANARY}",
        date_epoch=commit_epoch,
    )
    return code_file


def _write_claude_logs(
    home: Path,
    proj_dir: Path,
    proj_file: Path,
    ts_iso: str,
    epoch: int,
) -> list[Path]:
    log_path = home / ".claude" / "projects" / "-canary-proj" / f"{CLAUDE_SID}.jsonl"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    events = [
        # First user message: line 1 holds the title-channel canary; line 2 and
        # the second text block hold the body canary that must never appear.
        {
            "type": "user",
            "sessionId": CLAUDE_SID,
            "cwd": str(proj_dir),
            "timestamp": ts_iso,
            "message": {
                "role": "user",
                "content": [
                    {"type": "text", "text": f"{CLAUDE_TITLE_CANARY}\n第二行用户消息 {CANARY}"},
                    {"type": "text", "text": f"第二个文本块 {CANARY}"},
                ],
            },
        },
        # Assistant reply with thinking, prose, and tool_use (path + canary args).
        {
            "type": "assistant",
            "sessionId": CLAUDE_SID,
            "cwd": str(proj_dir),
            "timestamp": ts_iso,
            "requestId": "req_01CanaryTestRequest0001",
            "message": {
                "id": "msg_0123456789abcdefghij1234",
                "role": "assistant",
                "model": "claude-opus-5-5",
                "content": [
                    {"type": "thinking", "thinking": f"Claude思考过程 {CANARY}"},
                    {"type": "text", "text": f"Claude助手回复 {CANARY}"},
                    {
                        "type": "tool_use",
                        "id": "tu_canary_1",
                        "name": "Read",
                        "input": {
                            "file_path": str(proj_file),
                            "note": CANARY,
                            "command": f"echo {CANARY}",
                        },
                    },
                ],
                "usage": {
                    "input_tokens": 120,
                    "output_tokens": 45,
                    "cache_read_input_tokens": 300,
                    "cache_creation_input_tokens": 50,
                },
            },
        },
        # Tool result + second user message.
        {
            "type": "user",
            "sessionId": CLAUDE_SID,
            "cwd": str(proj_dir),
            "timestamp": ts_iso,
            "message": {
                "role": "user",
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": "tu_canary_1",
                        "content": f"Claude工具输出 {CANARY}",
                    },
                    {"type": "text", "text": f"Claude第二轮用户消息 {CANARY}"},
                ],
            },
        },
        # Large assistant line (>256 KB) to exercise the streaming ProjectionParser path.
        {
            "type": "assistant",
            "sessionId": CLAUDE_SID,
            "cwd": str(proj_dir),
            "timestamp": ts_iso,
            "requestId": "req_01CanaryTestRequest0002",
            "message": {
                "id": "msg_0123456789abcdefghij5678",
                "role": "assistant",
                "model": "claude-opus-5-5",
                "content": [
                    {"type": "text", "text": f"大行正文 {CANARY} " + ("a" * 270000)},
                ],
                "usage": {
                    "input_tokens": 80,
                    "output_tokens": 20,
                    "cache_read_input_tokens": 0,
                    "cache_creation_input_tokens": 0,
                },
            },
        },
        # Session summary event.
        {
            "type": "summary",
            "summary": f"Claude会话摘要 {CANARY}",
            "leafUuid": "leaf-canary-1",
        },
        # Rate-limit event for `quota --json` with canary in error body.
        {
            "type": "system",
            "error": "rate_limit",
            "isApiErrorMessage": True,
            "apiErrorStatus": 429,
            "timestamp": ts_iso,
            "quotaLimits": {
                "rateLimitType": "five_hour",
                "status": "rejected",
                "resetsAt": epoch + 3600,
            },
            "message": {"content": f"Claude限流正文 {CANARY}"},
        },
    ]
    log_path.write_text(
        "\n".join(json.dumps(ev, ensure_ascii=False) for ev in events) + "\n",
        encoding="utf-8",
    )
    return [log_path]


def _write_codex_logs(
    home: Path,
    proj_dir: Path,
    proj_file: Path,
    ts_iso: str,
    epoch: int,
) -> list[Path]:
    log_path = (
        home / ".codex" / "sessions" / "2026" / "11" / "10" / "rollout-canary.jsonl"
    )
    log_path.parent.mkdir(parents=True, exist_ok=True)
    usage1 = {
        "input_tokens": 100,
        "cached_input_tokens": 30,
        "cache_write_input_tokens": 0,
        "output_tokens": 50,
        "reasoning_output_tokens": 20,
        "total_tokens": 150,
    }
    usage2 = {
        "input_tokens": 60,
        "cached_input_tokens": 10,
        "cache_write_input_tokens": 0,
        "output_tokens": 40,
        "reasoning_output_tokens": 10,
        "total_tokens": 100,
    }
    events = [
        {
            "type": "session_meta",
            "timestamp": ts_iso,
            "payload": {
                "id": "codex-canary-thread-001",
                "model": "gpt-6.1-sol",
                "cwd": str(proj_dir),
                "instructions": f"Codex系统指令 {CANARY}",
                "summary": f"Codex会话摘要 {CANARY}",
                "title": f"Codex会话标题 {CANARY}",
            },
        },
        {
            "type": "turn_context",
            "timestamp": ts_iso,
            "payload": {
                "model": "gpt-6.1-sol",
                "cwd": str(proj_dir),
                "summary": f"Codex上下文摘要 {CANARY}",
            },
        },
        {
            "type": "event_msg",
            "timestamp": ts_iso,
            "payload": {"type": "user_message", "message": f"Codex用户消息 {CANARY}"},
        },
        {
            "type": "response_item",
            "timestamp": ts_iso,
            "payload": {
                "type": "message",
                "role": "user",
                "content": [{"type": "input_text", "text": f"Codex用户输入 {CANARY}"}],
            },
        },
        {
            "type": "response_item",
            "timestamp": ts_iso,
            "payload": {
                "type": "reasoning",
                "summary": [{"type": "summary_text", "text": f"Codex思考过程 {CANARY}"}],
            },
        },
        {
            "type": "response_item",
            "timestamp": ts_iso,
            "payload": {
                "type": "function_call",
                "name": "read_file",
                "call_id": "call_canary_1",
                "arguments": json.dumps(
                    {"path": str(proj_file), "note": CANARY, "command": f"echo {CANARY}"},
                    ensure_ascii=False,
                ),
            },
        },
        {
            "type": "response_item",
            "timestamp": ts_iso,
            "payload": {
                "type": "function_call_output",
                "call_id": "call_canary_1",
                "output": f"Codex工具输出 {CANARY}",
            },
        },
        {
            "type": "response_item",
            "timestamp": ts_iso,
            "payload": {
                "type": "message",
                "role": "assistant",
                "content": [{"type": "output_text", "text": f"Codex助手回复 {CANARY}"}],
            },
        },
        {
            "type": "event_msg",
            "timestamp": ts_iso,
            "payload": {
                "type": "token_count",
                "note": f"Codex附加正文 {CANARY}",
                "info": {
                    "last_token_usage": usage1,
                    "total_token_usage": usage1,
                },
                "rate_limits": {
                    "plan_type": "pro",
                    "limit_id": "codex",
                    "limit_name": "Codex",
                    "primary": {
                        "window_minutes": 300,
                        "used_percent": 25,
                        "resets_at": epoch + 3600,
                    },
                    "secondary": {
                        "window_minutes": 10080,
                        "used_percent": 12,
                        "resets_at": epoch + 86400,
                    },
                },
            },
        },
        {
            "type": "token_usage_record",
            "timestamp": ts_iso,
            "payload": {
                "response_id": "resp-codex-canary-2",
                "session_id": "codex-canary-thread-001",
                "thread_id": "codex-canary-thread-001",
                "text": f"Codex现代记录正文 {CANARY}",
                "usage": usage2,
            },
        },
    ]
    log_path.write_text(
        "\n".join(json.dumps(ev, ensure_ascii=False) for ev in events) + "\n",
        encoding="utf-8",
    )
    return [log_path]


def _write_gemini_logs(
    home: Path,
    proj_dir: Path,
    proj_file: Path,
    ts_iso: str,
) -> list[Path]:
    projects_path = home / ".gemini" / "projects.json"
    projects_path.parent.mkdir(parents=True, exist_ok=True)
    projects_path.write_text(
        json.dumps({"projects": {str(proj_dir): "canary-proj"}}, ensure_ascii=False),
        encoding="utf-8",
    )

    session_path = (
        home / ".gemini" / "tmp" / "canary-proj" / "chats" / "session-2026-11-10-canary.json"
    )
    session_path.parent.mkdir(parents=True, exist_ok=True)
    session_doc = {
        "sessionId": "gemini-canary-session-001",
        "title": f"Gemini会话标题 {CANARY}",
        "summary": f"Gemini会话摘要 {CANARY}",
        "messages": [
            {
                "type": "user",
                "timestamp": ts_iso,
                "content": f"Gemini用户消息 {CANARY}",
            },
            {
                "type": "gemini",
                "timestamp": ts_iso,
                "model": "gemini-3.5-pro",
                "content": f"Gemini助手回复 {CANARY}",
                "thoughts": [
                    {
                        "subject": f"Gemini思考主题 {CANARY}",
                        "description": f"Gemini思考详情 {CANARY}",
                    }
                ],
                "toolCalls": [
                    {
                        "name": "read_file",
                        "args": {
                            "file_path": str(proj_file),
                            "note": CANARY,
                            "command": f"echo {CANARY}",
                        },
                        "result": [
                            {
                                "functionResponse": {
                                    "response": {"output": f"Gemini工具输出 {CANARY}"}
                                }
                            }
                        ],
                    }
                ],
                "tokens": {
                    "input": 100,
                    "output": 40,
                    "cached": 200,
                    "thoughts": 15,
                    "tool": 0,
                    "total": 355,
                },
            },
        ],
    }
    session_path.write_text(
        json.dumps(session_doc, ensure_ascii=False),
        encoding="utf-8",
    )
    return [projects_path, session_path]


def _write_opencode_db(
    home: Path,
    proj_dir: Path,
    proj_file: Path,
    epoch_ms: int,
) -> list[Path]:
    db_path = home / ".local" / "share" / "opencode" / "opencode.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(db_path))
    try:
        con.executescript(
            """
            CREATE TABLE session_v2 (
                id TEXT PRIMARY KEY,
                project_id TEXT NOT NULL,
                slug TEXT NOT NULL,
                directory TEXT NOT NULL,
                title TEXT NOT NULL,
                summary TEXT NOT NULL,
                time_created INTEGER NOT NULL
            );
            CREATE TABLE session_message (
                id TEXT PRIMARY KEY,
                session_id TEXT NOT NULL,
                type TEXT NOT NULL,
                seq INTEGER NOT NULL,
                time_created INTEGER NOT NULL,
                time_updated INTEGER NOT NULL,
                data TEXT NOT NULL
            );
            """
        )
        con.execute(
            "INSERT INTO session_v2 VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                "opencode-canary-session-001",
                "prj_canary",
                "canary-slug",
                str(proj_dir),
                f"OpenCode会话标题 {CANARY}",
                f"OpenCode会话摘要 {CANARY}",
                epoch_ms,
            ),
        )
        rows = [
            (
                "user",
                {
                    "content": [{"type": "text", "text": f"OpenCode用户消息 {CANARY}"}],
                    "summary": f"OpenCode用户摘要 {CANARY}",
                    "time": {"created": epoch_ms},
                },
            ),
            (
                "assistant",
                {
                    "agent": "build",
                    "content": [
                        {"type": "reasoning", "text": f"OpenCode思考过程 {CANARY}"},
                        {"type": "text", "text": f"OpenCode助手回复 {CANARY}"},
                        {
                            "type": "tool_use",
                            "name": "read_file",
                            "input": {
                                "file_path": str(proj_file),
                                "note": CANARY,
                                "command": f"echo {CANARY}",
                            },
                        },
                        {"type": "tool_result", "output": f"OpenCode工具输出 {CANARY}"},
                    ],
                    "summary": f"OpenCode助手摘要 {CANARY}",
                    "model": {"id": "deepseek-v4.1-flash", "providerID": "opencode-go"},
                    "time": {"created": epoch_ms + 1000},
                    "tokens": {
                        "input": 110,
                        "output": 30,
                        "reasoning": 20,
                        "cache": {"read": 400, "write": 10},
                    },
                },
            ),
            (
                "compaction",
                {
                    "content": [{"type": "text", "text": f"OpenCode压缩摘要 {CANARY}"}],
                    "model": {"id": "deepseek-v4.1-flash", "providerID": "opencode-go"},
                    "time": {"created": epoch_ms + 2000},
                    "tokens": {
                        "input": 50,
                        "output": 15,
                        "reasoning": 5,
                        "cache": {"read": 100, "write": 0},
                    },
                },
            ),
        ]
        for idx, (kind, payload) in enumerate(rows):
            con.execute(
                "INSERT INTO session_message VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    f"msg_oc_{idx:03d}",
                    "opencode-canary-session-001",
                    kind,
                    idx,
                    epoch_ms + idx * 1000,
                    epoch_ms + idx * 1000,
                    json.dumps(payload, ensure_ascii=False),
                ),
            )
        con.commit()
    finally:
        con.close()
    return [db_path]


def _write_antigravity_dbs(
    home: Path,
    proj_file: Path,
    epoch: int,
) -> list[Path]:
    ag_dir = home / ".gemini" / "antigravity" / "conversations"
    ag_dir.mkdir(parents=True, exist_ok=True)
    conv_db = ag_dir / "conv-canary-001.db"
    summary_db = ag_dir / "conversation_summaries.db"

    # Step 0 metadata: timestamp (1.1), tool call (4.2 name, 4.3 JSON args with
    # valid Path evidence + canary content), plus user/assistant prose (19, 20).
    tool_args = json.dumps(
        {
            "Path": str(proj_file),
            "Note": CANARY,
            "Content": f"AG工具参数内容 {CANARY}",
            "Replacement": f"AG替换正文 {CANARY}",
        },
        ensure_ascii=False,
    )
    step0_meta = (
        _pb_bytes(1, _pb_varint(1, epoch))
        + _pb_bytes(4, _pb_str(2, "read_file") + _pb_str(3, tool_args))
        + _pb_str(19, f"AG元数据用户正文 {CANARY}")
        + _pb_str(20, f"AG元数据助手正文 {CANARY}")
    )

    # Step 0 payload: prose fields 19 & 20, plus field 140 tool execution with
    # 140.1 arg map, 140.2.3.9.2.1 file:/// link, and 140.2.7 output artifact.
    arg_map = b"".join(
        _pb_str(1, k) + _pb_str(2, v)
        for k, v in (
            ("Path", str(proj_file)),
            ("Note", CANARY),
            ("CommandLine", f"echo {CANARY}"),
        )
    )
    file_link = _pb_bytes(9, _pb_bytes(2, _pb_str(1, f"file://{proj_file}")))
    exec_body = _pb_bytes(1, arg_map) + _pb_bytes(
        2,
        _pb_bytes(3, file_link) + _pb_str(7, f"AG工具输出正文 {CANARY}"),
    )
    step0_payload = (
        _pb_str(19, f"AG载荷用户正文 {CANARY}")
        + _pb_str(20, f"AG载荷助手正文 {CANARY}")
        + _pb_bytes(140, exec_body)
    )

    # Step 1: pure text / thinking step.
    step1_meta = (
        _pb_bytes(1, _pb_varint(1, epoch + 60))
        + _pb_str(19, f"AG思考文本 {CANARY}")
        + _pb_str(20, f"AG第二轮助手回复 {CANARY}")
    )
    step1_payload = (
        _pb_str(19, f"AG第二轮用户正文 {CANARY}")
        + _pb_str(20, f"AG第二轮思考正文 {CANARY}")
    )

    # gen_metadata row: usage (1.4), model (1.19), kv pairs (1.20) including
    # canary values in extra non-whitelisted keys.
    usage_pb = (
        _pb_varint(1, 7)
        + _pb_varint(2, 120)
        + _pb_varint(3, 45)
        + _pb_varint(5, 500)
        + _pb_varint(9, 15)
        + _pb_varint(10, 30)
    )
    gen_inner = bytearray()
    gen_inner.extend(_pb_bytes(4, usage_pb))
    gen_inner.extend(_pb_str(19, "gemini-4-hydrogen"))
    for k, v in (
        ("request_id", "ag-req-canary-1"),
        ("cascade_id", "ag-cas-canary-001"),
        ("last_step_index", "0"),
        ("summary", f"AG摘要 {CANARY}"),
        ("prompt", f"AG提示词 {CANARY}"),
        ("thinking", f"AG推理 {CANARY}"),
    ):
        gen_inner.extend(_pb_bytes(20, _pb_str(1, k) + _pb_str(2, v)))
    gen_data = _pb_bytes(1, bytes(gen_inner))

    con = sqlite3.connect(str(conv_db))
    try:
        con.execute(
            "CREATE TABLE steps "
            "(idx INTEGER, step_payload BLOB, metadata BLOB, render_info BLOB)"
        )
        con.execute("CREATE TABLE gen_metadata (idx INTEGER, data BLOB, size INTEGER)")
        con.execute(
            "INSERT INTO steps VALUES (?, ?, ?, ?)",
            (0, step0_payload, step0_meta, f"AG渲染正文0 {CANARY}".encode("utf-8")),
        )
        con.execute(
            "INSERT INTO steps VALUES (?, ?, ?, ?)",
            (1, step1_payload, step1_meta, f"AG渲染正文1 {CANARY}".encode("utf-8")),
        )
        con.execute(
            "INSERT INTO gen_metadata VALUES (?, ?, ?)",
            (0, gen_data, len(gen_data)),
        )
        con.commit()
    finally:
        con.close()

    # conversation_summaries.db (must never be read or leaked).
    scon = sqlite3.connect(str(summary_db))
    try:
        scon.execute("CREATE TABLE summaries (id TEXT, title TEXT, summary TEXT)")
        scon.execute(
            "INSERT INTO summaries VALUES (?, ?, ?)",
            ("ag-cas-canary-001", f"AG摘要库标题 {CANARY}", f"AG摘要库正文 {CANARY}"),
        )
        scon.commit()
    finally:
        scon.close()

    return [conv_db, summary_db]


def _write_cline_logs(home: Path, epoch_ms: int) -> list[Path]:
    """Create synthetic Cline ui_messages.json and api_conversation_history.json."""
    task_dir = (
        home
        / ".config"
        / "Code"
        / "User"
        / "globalStorage"
        / "saoudrizwan.claude-dev"
        / "tasks"
        / "cline-canary-task-001"
    )
    task_dir.mkdir(parents=True, exist_ok=True)
    ui_messages = task_dir / "ui_messages.json"
    history = task_dir / "api_conversation_history.json"
    messages = [
        {
            "ts": epoch_ms,
            "type": "say",
            "say": "text",
            "text": f"Cline用户消息 {CANARY}",
        },
        {
            "ts": epoch_ms + 1000,
            "type": "say",
            "say": "api_req_started",
            "text": json.dumps(
                {
                    "request": f"Cline请求正文 {CANARY}",
                    "tokensIn": 180,
                    "tokensOut": 60,
                    "cacheWrites": 20,
                    "cacheReads": 40,
                    "model": "claude-sonnet-4.6",
                },
                ensure_ascii=False,
            ),
        },
        {
            "ts": epoch_ms + 2000,
            "type": "say",
            "say": "text",
            "text": f"Cline助手回复 {CANARY}",
        },
    ]
    ui_messages.write_text(json.dumps(messages, ensure_ascii=False), encoding="utf-8")
    history.write_text(
        json.dumps([{"role": "user", "content": f"Cline历史正文 {CANARY}"}], ensure_ascii=False),
        encoding="utf-8",
    )
    return [ui_messages, history]


def _write_kilocode_cursor_logs(home: Path, epoch_ms: int) -> list[Path]:
    """Create synthetic Kilo Code (Cursor) ui_messages.json and history."""
    task_dir = (
        home
        / ".config"
        / "Cursor"
        / "User"
        / "globalStorage"
        / "kilocode.kilo-code"
        / "tasks"
        / "kilocode-canary-task-001"
    )
    task_dir.mkdir(parents=True, exist_ok=True)
    ui_messages = task_dir / "ui_messages.json"
    history = task_dir / "api_conversation_history.json"
    messages = [
        {
            "ts": epoch_ms,
            "type": "say",
            "say": "text",
            "text": f"Kilo用户消息 {CANARY}",
        },
        {
            "ts": epoch_ms + 1000,
            "type": "say",
            "say": "api_req_started",
            "text": json.dumps(
                {
                    "request": f"Kilo请求正文 {CANARY}",
                    "tokensIn": 150,
                    "tokensOut": 45,
                    "cacheWrites": 15,
                    "cacheReads": 30,
                    "model": "claude-sonnet-4.6",
                },
                ensure_ascii=False,
            ),
        },
        {
            "ts": epoch_ms + 2000,
            "type": "say",
            "say": "text",
            "text": f"Kilo助手回复 {CANARY}",
        },
    ]
    ui_messages.write_text(json.dumps(messages, ensure_ascii=False), encoding="utf-8")
    history.write_text(
        json.dumps([{"role": "user", "content": f"Kilo历史正文 {CANARY}"}], ensure_ascii=False),
        encoding="utf-8",
    )
    return [ui_messages, history]


# ---------- Node.js Cost CSV runner (browser-free) ----------

def _generate_cost_csv_via_node(payload: dict) -> str:
    """Execute production cost_core.js + exportCostCSV() in Node without a browser."""
    node_script = r"""
const fs = require('fs');
const vm = require('vm');

const costCoreSrc = fs.readFileSync(process.argv[2], 'utf8');
const dashSrc = fs.readFileSync(process.argv[3], 'utf8');
const payload = JSON.parse(fs.readFileSync(process.argv[4], 'utf8'));

function extractFn(source, startMarker, endMarker) {
  const s = source.indexOf(startMarker);
  const e = source.indexOf(endMarker, s);
  if (s < 0 || e < 0) throw new Error('missing markers: ' + startMarker + ' .. ' + endMarker);
  return source.slice(s, e);
}

const csvCellSrc = extractFn(dashSrc, 'function csvCell(', 'const modalState=');
const exportCostSrc = extractFn(dashSrc, 'const COST_CSV_COLUMNS=', 'function costEditorModels(');

let captured = null;
const context = {
  DATA: payload,
  state: { gran: 'day', focusPeriod: null },
  rangeInfo: () => ({ since: payload.range && payload.range.since, until: payload.range && payload.range.until }),
  hasHiddenSources: () => false,
  costSourceLabel: (src) => (payload.source_labels && payload.source_labels[src]) || src,
  costT: (_zh, en) => en,
  toast: () => {},
  downloadBlob: (text, type, filename) => { captured = { text, type, filename }; },
};
vm.createContext(context);
vm.runInContext(costCoreSrc, context);
context.costExactMoney = (scaled) => context.CostCore.moneyExact(scaled);
context.costView = () => context.CostCore.compute(payload.cost, {
  days: new Set((payload.day || []).map(r => r.period)),
  models: new Set(payload.models || []),
  config: { v: 1, currency: 'USD', reference: true, prices: {} },
});
vm.runInContext(csvCellSrc + '\n' + exportCostSrc, context);
context.exportCostCSV();
if (!captured || typeof captured.text !== 'string') {
  throw new Error('exportCostCSV did not produce CSV output');
}
process.stdout.write(captured.text);
"""
    with tempfile.NamedTemporaryFile(
        mode="w", suffix=".json", encoding="utf-8", delete=False
    ) as tmp_payload:
        json.dump(payload, tmp_payload, ensure_ascii=False)
        payload_path = tmp_payload.name
    try:
        result = _node.run_node(
            node_script,
            str(COST_CORE_JS),
            str(DASHBOARD_JS),
            payload_path,
            cwd=ROOT,
            capture_output=True,
            encoding="utf-8",
            check=False,
        )
    finally:
        try:
            os.unlink(payload_path)
        except OSError:
            pass
    if result.returncode != 0:
        raise AssertionError(f"Node exportCostCSV failed: {result.stderr}")
    return result.stdout


# ---------- Live server request helper ----------

def _http_get(server: live_dashboard.LiveDashboardServer, path: str) -> tuple[int, bytes]:
    conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=3)
    try:
        conn.request("GET", path)
        resp = conn.getresponse()
        return resp.status, resp.read()
    finally:
        conn.close()


class PrivacyCanaryTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="tokens-privacy-canary-")
        self.addCleanup(self._tmp.cleanup)
        # Resolve symlinks (e.g. /var -> /private/var on macOS) so realpath
        # comparisons and live_snapshot O_NOFOLLOW checks stay consistent.
        self.root = Path(self._tmp.name).resolve()
        self.fake_home = self.root / "home"
        self.out_dir = self.root / "out"
        self.proj_dir = self.root / "canary-proj"
        self.cache_dir = self.fake_home / "Library" / "Caches" / "ai-cli-tokens"
        self.fake_home.mkdir(parents=True, exist_ok=True)
        self.out_dir.mkdir(parents=True, exist_ok=True)

        # Pick a date 10 days ago at 12:00Z:
        # - inside default --days 14 window (--html) and 30-day doctor window
        # - >= 7 days old so outcomes runs git blame and writes outcomes-blame-v1.json
        # - 12:00Z keeps the same calendar date in both UTC and Asia/Shanghai
        base_dt = (
            datetime.now(timezone.utc).replace(hour=12, minute=0, second=0, microsecond=0)
            - timedelta(days=10)
        )
        self.epoch = int(base_dt.timestamp())
        self.epoch_ms = self.epoch * 1000
        self.ts_iso = base_dt.strftime("%Y-%m-%dT%H:%M:%SZ")

        self.proj_file = _build_synthetic_git_repo(self.proj_dir, self.epoch)

        self.input_files: set[Path] = set()
        for created in (
            _write_claude_logs(self.fake_home, self.proj_dir, self.proj_file, self.ts_iso, self.epoch),
            _write_codex_logs(self.fake_home, self.proj_dir, self.proj_file, self.ts_iso, self.epoch),
            _write_gemini_logs(self.fake_home, self.proj_dir, self.proj_file, self.ts_iso),
            _write_opencode_db(self.fake_home, self.proj_dir, self.proj_file, self.epoch_ms),
            _write_antigravity_dbs(self.fake_home, self.proj_file, self.epoch),
            _write_cline_logs(self.fake_home, self.epoch_ms),
            _write_kilocode_cursor_logs(self.fake_home, self.epoch_ms),
        ):
            self.input_files.update(path.resolve() for path in created)

        cline_tasks_dir = (
            self.fake_home
            / ".config"
            / "Code"
            / "User"
            / "globalStorage"
            / "saoudrizwan.claude-dev"
            / "tasks"
        )
        kilocode_cursor_tasks_dir = (
            self.fake_home
            / ".config"
            / "Cursor"
            / "User"
            / "globalStorage"
            / "kilocode.kilo-code"
            / "tasks"
        )
        env_patch = mock.patch.dict(
            os.environ,
            {
                "HOME": str(self.fake_home),
                "USERPROFILE": str(self.fake_home),
                "XDG_DATA_HOME": str(self.fake_home / ".local" / "share"),
                "XDG_CACHE_HOME": str(self.fake_home / ".cache"),
                "TOKENS_ANTIGRAVITY_DIR": str(
                    self.fake_home / ".gemini" / "antigravity" / "conversations"
                ),
                "TOKENS_CLINE_DIR": os.pathsep.join(
                    (str(cline_tasks_dir), str(kilocode_cursor_tasks_dir))
                ),
                "TOKENS_PROJECT_ROOTS": "",
                "TOKENS_ATB_REPOS": "",
            },
            clear=False,
        )
        cfg_patch = mock.patch.multiple(
            config,
            HOME=str(self.fake_home),
            CLAUDE_PROJECTS=str(self.fake_home / ".claude" / "projects"),
            GEMINI_TMP=str(self.fake_home / ".gemini" / "tmp"),
            CODEX_SESSIONS=str(self.fake_home / ".codex" / "sessions"),
            CODEX_ARCHIVED_SESSIONS=str(self.fake_home / ".codex" / "archived_sessions"),
            OPENCODE_DB=str(self.fake_home / ".local" / "share" / "opencode" / "opencode.db"),
            CLINE_DIRS=(str(cline_tasks_dir), str(kilocode_cursor_tasks_dir)),
            CACHE_DIR=str(self.cache_dir),
            CACHE_FILE=str(self.cache_dir / "records-v8.json"),
            OUT_DIR=str(self.out_dir),
            SESSION_SUMMARY_FILE=str(self.out_dir / "session_summaries.json"),
            CCR_ROUTER_FILE=str(self.fake_home / ".claude-code-router" / "custom-router.js"),
            TZ=ZoneInfo("UTC"),
        )
        ag_patch = mock.patch.object(
            antigravity_usage,
            "ROOT",
            str(self.fake_home / ".gemini" / "antigravity" / "conversations"),
        )
        for patcher in (env_patch, cfg_patch, ag_patch):
            patcher.start()
            self.addCleanup(patcher.stop)

        outcomes._REPO_CACHE.clear()
        self.addCleanup(outcomes._REPO_CACHE.clear)

    def _run_cli(self, argv: list[str]) -> str:
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = cli.main(argv)
        self.assertEqual(0, code, f"cli.main({argv!r}) exited with {code}; stdout={buf.getvalue()!r}")
        return buf.getvalue()

    def _serve_and_fetch(self, *, anonymize: bool) -> tuple[dict[str, bytes], live_dashboard.LiveDashboard]:
        store = live_dashboard.create_snapshot_store(
            list(ALL_SOURCES), anonymize=anonymize, use_cache=True
        )
        dashboard = live_dashboard.LiveDashboard(
            list(ALL_SOURCES),
            anonymize=anonymize,
            use_cache=True,
            snapshot_store=store,
        )
        # Run exactly one synchronous scan instead of letting a background loop linger.
        dashboard.refresh(force=True)
        with mock.patch.object(dashboard, "start"):
            server = live_dashboard.LiveDashboardServer(0, dashboard, 3600)
        thread = threading.Thread(
            target=lambda: server.serve_forever(poll_interval=0.02),
            daemon=True,
        )
        thread.start()
        try:
            responses = {}
            for endpoint in ("/", "/api/status", "/api/snapshot", "/api/line"):
                status, body = _http_get(server, endpoint)
                self.assertEqual(200, status, f"GET {endpoint} (anonymize={anonymize}) returned {status}")
                responses[endpoint] = body
        finally:
            server.shutdown()
            server.server_close()
            thread.join(2)
        return responses, dashboard

    def _assert_title_canary_whitelisted_only(self, wire: dict, location: str) -> None:
        """Verify CLAUDE_TITLE_CANARY appears only in documented Claude title slots."""
        payload = dashboard_wire.decode_payload(wire)
        # First verify it actually flowed into the documented title slot when non-anonymized.
        raw_payload_json = json.dumps(payload, ensure_ascii=False)
        self.assertIn(
            CLAUDE_TITLE_CANARY,
            raw_payload_json,
            f"Expected documented Claude session title in {location} (sanity check)",
        )
        stripped = _strip_documented_claude_title_slots(payload, CLAUDE_SID)
        stripped_json = json.dumps(stripped, ensure_ascii=False)
        _assert_no_canary(
            self,
            stripped_json,
            f"{location} (outside documented Claude session-title slots)",
            needle=CLAUDE_TITLE_CANARY,
        )

    def test_scanner_detects_all_three_canary_forms_with_location_context(self):
        samples = {
            "raw": f'{{"body": "prefix {CANARY} suffix"}}',
            "json_escaped": json.dumps({"body": CANARY}, ensure_ascii=True),
            "base64": f'{{"blob": "{base64.b64encode(CANARY.encode("utf-8")).decode("ascii")}"}}',
        }
        # A prefix whose byte length is not a multiple of 3 shifts the base64
        # alphabet; offsets 1 and 2 must still be caught.
        for prefix in ("x", "xy", "Gemini用户消息 "):
            encoded = base64.b64encode((prefix + CANARY).encode("utf-8")).decode("ascii")
            samples[f"base64_offset{len(prefix.encode('utf-8')) % 3}"] = f'{{"blob": "{encoded}"}}'
        
        for expected_form, text in samples.items():
            with self.assertRaises(AssertionError) as ctx:
                _assert_no_canary(self, text, f"synthetic://{expected_form}")
            message = str(ctx.exception)
            self.assertIn(f"synthetic://{expected_form}", message)
            self.assertIn(expected_form, message)
            self.assertIn("context=", message)

    def test_canary_never_leaks_across_all_sources_artifacts_and_caches(self):
        # 1. Read all five sources (populates records-v8.json) + reverse checks.
        records = readers.read_all(sources=list(ALL_SOURCES), use_cache=True)
        by_source: dict[str, list[dict]] = {src: [] for src in ALL_SOURCES}
        for rec in records:
            if rec.get("source") in by_source:
                by_source[rec["source"]].append(rec)

        for src in ALL_SOURCES:
            self.assertGreater(
                len(by_source[src]),
                0,
                f"Reverse check failed: source {src!r} produced 0 records",
            )
            self.assertGreater(
                sum(r.get("total", 0) for r in by_source[src]),
                0,
                f"Reverse check failed: source {src!r} produced 0 total tokens",
            )

        # Reverse check: legitimate file-path evidence (`canary-proj/a.py`) inside
        # tool calls was actually parsed and attributed to the git repo root.
        expected_repo = str(self.proj_dir)
        ag_cwds = {r.get("cwd") for r in by_source["antigravity"]}
        self.assertIn(
            expected_repo,
            ag_cwds,
            f"Reverse check failed: Antigravity did not resolve tool-call path "
            f"{self.proj_file} to repo root {expected_repo}; got {ag_cwds!r}",
        )
        for src in ("claude", "gemini", "opencode"):
            self.assertIn(
                expected_repo,
                {r.get("cwd") for r in by_source[src]},
                f"Reverse check failed: {src} records missing expected cwd {expected_repo}",
            )
        cline_sessions = {r.get("session") for r in by_source["cline"]}
        for task_id in ("cline-canary-task-001", "kilocode-canary-task-001"):
            self.assertIn(
                task_id,
                cline_sessions,
                f"Reverse check failed: cline records missing {task_id}; got {cline_sessions!r}",
            )

        # 2. Run CLI report & JSON commands.
        stdout_html = self._run_cli(["day", "--html", "--output", str(self.out_dir)])
        stdout_dash = self._run_cli(["dashboard", "--output", str(self.out_dir)])
        stdout_dash_anon = self._run_cli(
            ["dashboard", "--anonymize", "--output", str(self.out_dir)]
        )
        stdout_outcomes = self._run_cli(["outcomes", "--json"])
        stdout_quota = self._run_cli(["quota", "--json"])
        stdout_doctor = self._run_cli(["doctor", "--json"])
        stdout_doctor_models = self._run_cli(["doctor", "--models", "--json"])

        # Sanity-check that JSON outputs actually contain real parsed data.
        outcomes_data = json.loads(stdout_outcomes)
        self.assertTrue(
            outcomes_data.get("projects"),
            "Reverse check failed: outcomes --json returned no projects",
        )
        self.assertTrue(
            any(
                proj.get("project") == expected_repo and proj.get("commits", 0) >= 1
                for proj in outcomes_data["projects"]
            ),
            f"Reverse check failed: expected git repo {expected_repo} with commits in outcomes --json; "
            f"got {outcomes_data['projects']!r}",
        )
        quota_data = json.loads(stdout_quota)
        self.assertGreater(
            quota_data.get("codex", {}).get("snapshot_count", 0),
            0,
            f"Reverse check failed: quota --json missing codex snapshots: {quota_data!r}",
        )
        self.assertTrue(
            quota_data.get("claude", {}).get("events"),
            f"Reverse check failed: quota --json missing claude rate_limit events: {quota_data!r}",
        )
        doctor_data = json.loads(stdout_doctor)
        discovered_sources = {
            row["source"]: row["files"] for row in doctor_data.get("sources", [])
        }
        for src in ALL_SOURCES:
            self.assertGreater(
                discovered_sources.get(src, 0),
                0,
                f"doctor --json did not discover synthetic files for {src}",
            )
        self.assertGreaterEqual(
            discovered_sources.get("cline", 0),
            2,
            f"doctor --json did not discover both Cline and Kilo Code/Cursor files: {discovered_sources!r}",
        )
        doctor_models_data = json.loads(stdout_doctor_models)
        self.assertGreater(doctor_models_data["totals"]["records"], 0)

        # Check all CLI stdouts for BOTH CANARY and CLAUDE_TITLE_CANARY.
        cli_stdouts = {
            "stdout:day --html": stdout_html,
            "stdout:dashboard": stdout_dash,
            "stdout:dashboard --anonymize": stdout_dash_anon,
            "stdout:outcomes --json": stdout_outcomes,
            "stdout:quota --json": stdout_quota,
            "stdout:doctor --json": stdout_doctor,
            "stdout:doctor --models --json": stdout_doctor_models,
        }
        for label, text in cli_stdouts.items():
            _assert_no_canary(self, text, label, needle=CANARY)
            _assert_no_canary(self, text, label, needle=CLAUDE_TITLE_CANARY)

        # 3. Exercise `tokens serve` endpoints (both non-anonymized and anonymized).
        serve_raw, _ = self._serve_and_fetch(anonymize=False)
        serve_anon, _ = self._serve_and_fetch(anonymize=True)

        # Sanity-check /api/status and /api/snapshot actually hold a real snapshot
        # with all five sources and our resolved repo path evidence.
        raw_status = json.loads(serve_raw["/api/status"])
        self.assertTrue(raw_status.get("has_snapshot"))
        raw_snap = json.loads(serve_raw["/api/snapshot"])
        self.assertTrue(raw_snap.get("has_snapshot"))
        self.assertIsInstance(raw_snap.get("wire"), dict)
        raw_decoded = dashboard_wire.decode_payload(raw_snap["wire"])
        self.assertEqual(
            set(ALL_SOURCES),
            set(raw_decoded["provenance"]["sources"].keys()),
            "Reverse check failed: live snapshot did not include all five sources",
        )
        self.assertTrue(
            any(row[2] == expected_repo for row in raw_decoded.get("top_cwds", [])),
            f"Reverse check failed: expected repo {expected_repo} missing from dashboard top_cwds",
        )

        anon_status = json.loads(serve_anon["/api/status"])
        self.assertTrue(anon_status.get("has_snapshot"))
        anon_snap = json.loads(serve_anon["/api/snapshot"])
        self.assertTrue(anon_snap.get("has_snapshot"))
        self.assertIsInstance(anon_snap.get("wire"), dict)

        # Main CANARY must never appear in any serve HTTP response.
        for endpoint, body in serve_raw.items():
            _assert_no_canary(self, body, f"serve(raw) GET {endpoint}", needle=CANARY)
        for endpoint, body in serve_anon.items():
            _assert_no_canary(self, body, f"serve(anonymize) GET {endpoint}", needle=CANARY)
            _assert_no_canary(
                self, body, f"serve(anonymize) GET {endpoint}", needle=CLAUDE_TITLE_CANARY
            )

        # Non-anonymized /api/status must never contain CLAUDE_TITLE_CANARY either.
        _assert_no_canary(
            self,
            serve_raw["/api/status"],
            "serve(raw) GET /api/status",
            needle=CLAUDE_TITLE_CANARY,
        )
        # Non-anonymized `/` and `/api/snapshot`: CLAUDE_TITLE_CANARY allowed ONLY in
        # the documented Claude session-title slots (docs/data-and-privacy.html#reports).
        serve_html_wire, serve_html_outside = _extract_embedded_wire(
            serve_raw["/"].decode("utf-8")
        )
        _assert_no_canary(
            self,
            serve_html_outside,
            "serve(raw) GET / (HTML outside embedded wire)",
            needle=CLAUDE_TITLE_CANARY,
        )
        self._assert_title_canary_whitelisted_only(serve_html_wire, "serve(raw) GET /")
        self._assert_title_canary_whitelisted_only(
            raw_snap["wire"], "serve(raw) GET /api/snapshot"
        )

        # 4. Generate Cost CSV via Node.js (browser-free) on both raw & anonymized payloads.
        if HAVE_NODE:
            for mode_label, wire in (
                ("cost-csv(raw)", raw_snap["wire"]),
                ("cost-csv(anonymize)", anon_snap["wire"]),
            ):
                decoded = dashboard_wire.decode_payload(wire)
                csv_text = _generate_cost_csv_via_node(decoded)
                self.assertIn("row_type,granularity,period", csv_text)
                self.assertIn("\nentry,", csv_text)
                self.assertIn("\nsummary,", csv_text)
                _assert_no_canary(self, csv_text, mode_label, needle=CANARY)
                _assert_no_canary(self, csv_text, mode_label, needle=CLAUDE_TITLE_CANARY)

        # 4b. Check `tokens export` across all kinds and new formats (json/jsonl/md).
        for kind in ("daily", "cost", "sessions"):
            for fmt in ("json", "jsonl", "md"):
                for extra in ([], ["--anonymize"]):
                    argv = ["export", "--kind", kind, "--format", fmt, *extra]
                    exported = self._run_cli(argv)
                    self.assertTrue(exported.strip(), argv)
                    label = f"export({kind},{fmt},{'anon' if extra else 'raw'})"
                    _assert_no_canary(self, exported, label, needle=CANARY)
                    _assert_no_canary(self, exported, label, needle=CLAUDE_TITLE_CANARY)

        # 5. Recursively scan EVERY file in temp HOME (excluding synthetic inputs)
        #    and EVERY file in output directory.
        expected_outputs = {
            (self.out_dir / "dashboard.html").resolve(),
            (self.out_dir / "dashboard-anonymized.html").resolve(),
        }
        expected_caches = {
            (self.cache_dir / "records-v8.json").resolve(),
            (self.cache_dir / "quota-v1.json").resolve(),
            (self.cache_dir / "outcomes-blame-v1.json").resolve(),
        }
        if live_snapshot._supported():
            expected_caches.add((self.cache_dir / "live-snapshot" / "last.json").resolve())

        scanned_files: set[Path] = set()
        for scan_root in (self.fake_home, self.out_dir):
            for dirpath, _dirnames, filenames in os.walk(scan_root):
                for name in sorted(filenames):
                    path = (Path(dirpath) / name).resolve()
                    if path in self.input_files:
                        continue
                    scanned_files.add(path)
                    raw_bytes = path.read_bytes()
                    label = str(path.relative_to(self.root))
                    # Main CANARY must have zero occurrences in every generated file.
                    _assert_no_canary(self, raw_bytes, label, needle=CANARY)

                    # Documented Claude title whitelist applies ONLY to non-anonymized
                    # dashboard.html and non-anonymized live-snapshot/last.json.
                    if path == (self.out_dir / "dashboard.html").resolve():
                        wire, outside = _extract_embedded_wire(raw_bytes.decode("utf-8"))
                        _assert_no_canary(
                            self,
                            outside,
                            f"{label} (HTML outside embedded wire)",
                            needle=CLAUDE_TITLE_CANARY,
                        )
                        self._assert_title_canary_whitelisted_only(wire, label)
                    elif path == (self.cache_dir / "live-snapshot" / "last.json").resolve():
                        doc = json.loads(raw_bytes.decode("utf-8"))
                        self._assert_title_canary_whitelisted_only(doc["wire"], label)
                        doc_without_wire = {k: v for k, v in doc.items() if k != "wire"}
                        _assert_no_canary(
                            self,
                            json.dumps(doc_without_wire, ensure_ascii=False),
                            f"{label} (envelope outside wire)",
                            needle=CLAUDE_TITLE_CANARY,
                        )
                    else:
                        _assert_no_canary(
                            self, raw_bytes, label, needle=CLAUDE_TITLE_CANARY
                        )

        self.assertTrue(
            any(
                path.parent == self.out_dir
                and path.name.startswith("report-day-")
                and path.name.endswith(".html")
                for path in scanned_files
            ),
            f"Expected report-day-*.html in {self.out_dir}; scanned={sorted(scanned_files)}",
        )
        for expected in sorted(expected_outputs | expected_caches):
            self.assertIn(
                expected,
                scanned_files,
                f"Expected generated artifact/cache was not produced or scanned: {expected}",
            )


if __name__ == "__main__":
    unittest.main()
