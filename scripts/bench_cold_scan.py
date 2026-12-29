#!/usr/bin/env python3
"""Repeatable synthetic multi-source cold-scan benchmark and CI regression gate.

Generates only synthetic logs under an isolated temporary directory, redirects
every config path, env override, and cache path at that directory, then
measures cold, warm, and incremental reads. No real logs or user cache files
are read.
"""
from __future__ import annotations

import argparse
from contextlib import closing
import cProfile
import json
import math
import os
import pstats
import shutil
import sqlite3
import sys
import tempfile
import time
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

try:
    import resource
except ImportError:  # pragma: no cover - Windows fallback
    resource = None  # type: ignore[assignment]

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from tokens_cli import ccr_usage, config, readers  # noqa: E402

SUPPORTED_SOURCES = ("claude", "codex", "gemini", "opencode", "cline", "pi", "qwen")
EXTENDED_SOURCES = ("ccr",)
SELECTABLE_SOURCES = SUPPORTED_SOURCES + EXTENDED_SOURCES
_CCR_NOISE_RATIO = 9  # /v1/messages noise rows per direct-routed row

_BASE_EPOCH_MS = 1794304800000  # 2026-11-10T10:00:00Z
_BASE_ISO = "2026-11-10T10:00:00Z"
_OPENCODE_SCHEMA = """
CREATE TABLE session_v2 (id text PRIMARY KEY, project_id text NOT NULL, slug text NOT NULL,
  directory text NOT NULL, time_created integer NOT NULL);
CREATE TABLE session_message (id text PRIMARY KEY, session_id text NOT NULL, type text NOT NULL,
  seq integer NOT NULL, time_created integer NOT NULL, time_updated integer NOT NULL, data text NOT NULL);
"""
_CCR_SCHEMA = """
CREATE TABLE usage_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    request_id TEXT NOT NULL DEFAULT '',
    client TEXT NOT NULL DEFAULT 'unknown',
    method TEXT NOT NULL,
    path TEXT NOT NULL,
    model TEXT NOT NULL DEFAULT 'unknown',
    logical_model TEXT NOT NULL DEFAULT '',
    provider TEXT NOT NULL DEFAULT 'unknown',
    credential_id TEXT NOT NULL DEFAULT '',
    status_code INTEGER NOT NULL DEFAULT 0,
    duration_ms INTEGER NOT NULL DEFAULT 0,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    cache_read_tokens INTEGER NOT NULL DEFAULT 0,
    cache_write_tokens INTEGER NOT NULL DEFAULT 0,
    total_tokens INTEGER NOT NULL DEFAULT 0,
    cost_usd REAL,
    cost_source TEXT NOT NULL DEFAULT ''
);
CREATE INDEX usage_events_path_idx ON usage_events(path);
CREATE INDEX usage_events_created_at_idx ON usage_events(created_at);
"""
_CCR_INSERT_SQL = """
INSERT INTO usage_events (
    created_at, request_id, client, method, path, model,
    logical_model, provider, credential_id, status_code,
    duration_ms, input_tokens, output_tokens,
    cache_read_tokens, cache_write_tokens, total_tokens
) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
"""

_REDIRECTED_ENV_KEYS = (
    "CLAUDE_CONFIG_DIR",
    "CODEX_HOME",
    "GEMINI_CLI_HOME",
    "XDG_DATA_HOME",
    "XDG_CONFIG_HOME",
    "XDG_CACHE_HOME",
    "OPENCODE_DB",
    "TOKENS_ANTIGRAVITY_DIR",
    "TOKENS_CLINE_DIR",
    "PI_CODING_AGENT_DIR",
    "TOKENS_QWEN_DIR",
    "QWEN_HOME",
    "TOKENS_CCR_DB",
    "TOKENS_CCR_INCLUDE_ANTHROPIC",
    "TOKENS_PROJECT_ROOTS",
)

_REDIRECTED_CONFIG_KEYS = (
    "HOME",
    "CLAUDE_PROJECTS",
    "CODEX_SESSIONS",
    "CODEX_ARCHIVED_SESSIONS",
    "GEMINI_TMP",
    "OPENCODE_DB",
    "CLINE_DIRS",
    "PI_SESSIONS_DIR",
    "QWEN_TMP_DIR",
    "CACHE_DIR",
    "CACHE_FILE",
    "CCR_ROUTER_FILE",
    "OUT_DIR",
    "SESSION_SUMMARY_FILE",
    "TZ",
)


def _assistant_line(index: int, tokens: int = 100) -> str:
    return json.dumps({
        "type": "assistant",
        "timestamp": _BASE_ISO,
        "sessionId": f"bench-{index % 100:03d}",
        "cwd": "/synthetic/bench",
        "message": {
            "id": f"msg_{index:024d}",
            "model": "claude-opus-5.5",
            "usage": {
                "input_tokens": tokens,
                "output_tokens": tokens // 2,
                "cache_read_input_tokens": tokens * 2,
                "cache_creation_input_tokens": 1,
            },
        },
    }) + "\n"


def _user_line(index: int, size: int = 80) -> str:
    return json.dumps({
        "type": "user",
        "timestamp": "2026-11-10T10:00:01Z",
        "sessionId": f"bench-{index % 100:03d}",
        "cwd": "/synthetic/bench",
        "message": {"role": "user", "content": "synthetic non-usage line " + ("x" * size)},
    }) + "\n"


def _write_file(path: Path, target_bytes: int, start_index: int) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    written = 0
    index = start_index
    with path.open("w", encoding="utf-8") as handle:
        while written < target_bytes:
            user = _user_line(index, size=1000)
            handle.write(user)
            written += len(user)
            if index % 10 == 0:
                assistant = _assistant_line(index)
                handle.write(assistant)
                written += len(assistant)
            index += 1
    return index


def generate(root: Path, small_files: int, small_lines: int, big_mb: list[int]) -> None:
    """Generate synthetic Claude JSONL logs (kept for backwards compatibility)."""
    index = 0
    for number in range(small_files):
        path = root / f"project-{number % 50:02d}" / f"small-{number:04d}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", encoding="utf-8") as handle:
            for _ in range(small_lines):
                handle.write(_assistant_line(index))
                index += 1
    for number, megabytes in enumerate(big_mb, 1):
        if megabytes <= 0:
            continue
        path = root / "big" / f"big-{number}.jsonl"
        index = _write_file(path, megabytes * 1024 * 1024, index)


def _codex_event(index: int, thread_id: str, tokens: int = 100) -> str:
    return json.dumps({
        "type": "token_usage_record",
        "timestamp": _BASE_ISO,
        "payload": {
            "response_id": f"resp-{index:08d}",
            "session_id": thread_id,
            "thread_id": thread_id,
            "usage": {
                "input_tokens": tokens,
                "cached_input_tokens": tokens // 4,
                "cache_write_input_tokens": 0,
                "output_tokens": tokens // 2,
                "reasoning_output_tokens": tokens // 5,
                "total_tokens": tokens + (tokens // 2),
            },
        },
    }) + "\n"


def _generate_codex(root: Path, small_files: int, small_lines: int) -> None:
    sessions = root / "sessions" / "2026" / "11" / "10"
    sessions.mkdir(parents=True, exist_ok=True)
    index = 0
    for number in range(small_files):
        thread_id = f"codex-{number:04d}"
        path = sessions / f"rollout-{number:04d}.jsonl"
        with path.open("w", encoding="utf-8") as handle:
            handle.write(json.dumps({
                "type": "session_meta",
                "timestamp": _BASE_ISO,
                "payload": {"id": thread_id},
            }) + "\n")
            handle.write(json.dumps({
                "type": "turn_context",
                "timestamp": _BASE_ISO,
                "payload": {"model": "synthetic-codex"},
            }) + "\n")
            for _ in range(small_lines):
                handle.write(_codex_event(index, thread_id))
                index += 1


def _gemini_message(index: int, tokens: int = 100) -> dict[str, Any]:
    out = tokens // 2
    thoughts = 10
    return {
        "id": f"gem-msg-{index:08d}",
        "timestamp": _BASE_ISO,
        "type": "gemini",
        "model": "gemini-2.5-pro",
        "tokens": {
            "input": tokens,
            "output": out,
            "cached": tokens // 5,
            "thoughts": thoughts,
            "tool": 0,
            "total": tokens + out + thoughts,
        },
    }


def _generate_gemini(root: Path, small_files: int, small_lines: int) -> None:
    tmp_root = root / "tmp"
    index = 0
    for number in range(small_files):
        chats = tmp_root / f"project-{number % 50:02d}" / "chats"
        chats.mkdir(parents=True, exist_ok=True)
        path = chats / f"session-{number:04d}.jsonl"
        with path.open("w", encoding="utf-8") as handle:
            handle.write(json.dumps({"sessionId": f"gem-{number:04d}"}) + "\n")
            for _ in range(small_lines):
                handle.write(json.dumps(_gemini_message(index)) + "\n")
                index += 1


def _opencode_message_data(index: int, tokens: int = 100) -> str:
    return json.dumps({
        "model": {"id": "deepseek-v4.1-flash", "providerID": "opencode-go"},
        "time": {"created": _BASE_EPOCH_MS + index},
        "tokens": {
            "input": tokens,
            "output": tokens // 5,
            "reasoning": 30,
            "cache": {"read": tokens * 2, "write": 5},
        },
    })


def _generate_opencode(root: Path, small_files: int, small_lines: int) -> None:
    root.mkdir(parents=True, exist_ok=True)
    db_path = root / "opencode.db"
    with closing(sqlite3.connect(str(db_path))) as con:
        con.executescript(_OPENCODE_SCHEMA)
        index = 0
        for number in range(small_files):
            ses_id = f"ses_{number:04d}"
            con.execute(
                "INSERT INTO session_v2 VALUES (?,?,?,?,?)",
                (ses_id, "prj", f"slug-{number}", "/synthetic/bench", _BASE_EPOCH_MS + number),
            )
            for seq in range(small_lines):
                con.execute(
                    "INSERT INTO session_message VALUES (?,?,?,?,?,?,?)",
                    (
                        f"msg_{index:08d}",
                        ses_id,
                        "assistant",
                        seq,
                        _BASE_EPOCH_MS + index,
                        _BASE_EPOCH_MS + index,
                        _opencode_message_data(index),
                    ),
                )
                index += 1
        con.commit()


def _cline_entry(index: int, tokens: int = 100) -> dict[str, Any]:
    return {
        "type": "say",
        "say": "api_req_started",
        "ts": _BASE_EPOCH_MS + index,
        "text": json.dumps({
            "model": "claude-sonnet-4",
            "tokensIn": tokens,
            "tokensOut": tokens // 2,
            "cacheReads": tokens * 2,
            "cacheWrites": 10,
        }),
    }


def _generate_cline(root: Path, small_files: int, small_lines: int) -> None:
    tasks = root / "tasks"
    tasks.mkdir(parents=True, exist_ok=True)
    index = 0
    for number in range(small_files):
        task_dir = tasks / f"task-{number:04d}"
        task_dir.mkdir(parents=True, exist_ok=True)
        entries = []
        for _ in range(small_lines):
            entries.append(_cline_entry(index))
            index += 1
        ui_path = task_dir / "ui_messages.json"
        with ui_path.open("w", encoding="utf-8") as handle:
            json.dump(entries, handle)


def _pi_message(index: int, parent_id: str, tokens: int = 100) -> str:
    out = tokens // 2
    cache_read = tokens * 2
    cache_write = 10
    return json.dumps({
        "type": "message",
        "id": f"pi-msg-{index:08d}",
        "parentId": parent_id,
        "timestamp": _BASE_ISO,
        "message": {
            "role": "assistant",
            "model": "claude-sonnet-4",
            "provider": "anthropic",
            "usage": {
                "input": tokens,
                "output": out,
                "cacheRead": cache_read,
                "cacheWrite": cache_write,
                "totalTokens": tokens + out + cache_read + cache_write,
            },
        },
    }) + "\n"


def _generate_pi(root: Path, small_files: int, small_lines: int) -> None:
    sessions = root / "sessions"
    index = 0
    for number in range(small_files):
        proj = sessions / f"project-{number % 50:02d}"
        proj.mkdir(parents=True, exist_ok=True)
        path = proj / f"session-{number:04d}.jsonl"
        mc_id = f"mc-{number:04d}"
        with path.open("w", encoding="utf-8") as handle:
            handle.write(json.dumps({"type": "session", "id": f"pi-{number:04d}"}) + "\n")
            handle.write(json.dumps({
                "type": "model_change",
                "id": mc_id,
                "parentId": None,
                "modelId": "claude-sonnet-4",
                "provider": "anthropic",
            }) + "\n")
            for _ in range(small_lines):
                handle.write(_pi_message(index, mc_id))
                index += 1


def _qwen_message(index: int, tokens: int = 100) -> dict[str, Any]:
    out = tokens // 2
    thoughts = 10
    return {
        "id": f"qw-msg-{index:08d}",
        "type": "gemini",
        "timestamp": _BASE_ISO,
        "model": "qwen3-coder-plus",
        "tokens": {
            "input": tokens,
            "output": out,
            "cached": tokens // 5,
            "thoughts": thoughts,
            "tool": 0,
            "total": tokens + out + thoughts,
        },
    }


def _generate_qwen(root: Path, small_files: int, small_lines: int) -> None:
    index = 0
    for number in range(small_files):
        chats = root / f"project-{number % 50:02d}" / "chats"
        chats.mkdir(parents=True, exist_ok=True)
        messages = []
        for _ in range(small_lines):
            messages.append(_qwen_message(index))
            index += 1
        path = chats / f"session-{number:04d}.json"
        with path.open("w", encoding="utf-8") as handle:
            json.dump({"sessionId": f"qwen-{number:04d}", "messages": messages}, handle)


def _ccr_direct_row(index: int, tokens: int = 100) -> tuple[Any, ...]:
    out = tokens // 2
    cache_read = tokens * 2
    cache_write = 10
    total = tokens + out + cache_read + cache_write
    return (
        _BASE_ISO,
        f"ccr-req-{index:08d}",
        "synthetic",
        "POST",
        "/v1/chat/completions",
        "claude-opus-5-5",
        "zhipu/glm-5.4",
        "zhipu",
        "",
        200,
        250,
        tokens,
        out,
        cache_read,
        cache_write,
        total,
    )


def _ccr_noise_row(index: int, tokens: int = 500) -> tuple[Any, ...]:
    out = tokens // 2
    cache_read = tokens * 2
    cache_write = 50
    total = tokens + out + cache_read + cache_write
    return (
        _BASE_ISO,
        f"ccr-anth-{index:08d}",
        "synthetic",
        "POST",
        "/v1/messages",
        "claude-opus-5-5",
        "",
        "anthropic",
        "",
        200,
        120,
        tokens,
        out,
        cache_read,
        cache_write,
        total,
    )


def _generate_ccr(root: Path, small_files: int, small_lines: int) -> None:
    root.mkdir(parents=True, exist_ok=True)
    db_path = root / "usage.sqlite"
    direct_count = max(0, small_files) * max(0, small_lines)
    batch_size = 5000
    with closing(sqlite3.connect(str(db_path))) as con:
        con.execute("PRAGMA journal_mode=WAL")
        con.executescript(_CCR_SCHEMA)
        if direct_count > 0:
            batch: list[tuple[Any, ...]] = []
            noise_index = 0
            for index in range(direct_count):
                for _ in range(_CCR_NOISE_RATIO):
                    batch.append(_ccr_noise_row(noise_index))
                    noise_index += 1
                    if len(batch) >= batch_size:
                        con.executemany(_CCR_INSERT_SQL, batch)
                        batch.clear()
                batch.append(_ccr_direct_row(index))
                if len(batch) >= batch_size:
                    con.executemany(_CCR_INSERT_SQL, batch)
                    batch.clear()
            if batch:
                con.executemany(_CCR_INSERT_SQL, batch)
        con.commit()


def _generate_source(
    source: str,
    root: Path,
    small_files: int,
    small_lines: int,
    big_mb: list[int],
) -> None:
    if source == "claude":
        generate(root, small_files, small_lines, big_mb)
    elif source == "codex":
        _generate_codex(root, small_files, small_lines)
    elif source == "gemini":
        _generate_gemini(root, small_files, small_lines)
    elif source == "opencode":
        _generate_opencode(root, small_files, small_lines)
    elif source == "cline":
        _generate_cline(root, small_files, small_lines)
    elif source == "pi":
        _generate_pi(root, small_files, small_lines)
    elif source == "qwen":
        _generate_qwen(root, small_files, small_lines)
    elif source == "ccr":
        _generate_ccr(root, small_files, small_lines)
    else:  # pragma: no cover - guarded by CLI parser
        raise ValueError(f"unsupported source: {source}")


def _append_incremental(source: str, root: Path) -> None:
    inc_index = 10_000_000
    if source == "claude":
        big_dir = root / "big"
        big_files = sorted(big_dir.glob("*.jsonl")) if big_dir.is_dir() else []
        if big_files:
            target = big_files[0]
        else:
            existing = sorted(root.rglob("*.jsonl")) if root.is_dir() else []
            if existing:
                target = existing[0]
            else:
                target = root / "project-00" / "incremental.jsonl"
                target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("a", encoding="utf-8") as handle:
            handle.write(_assistant_line(inc_index))
        return

    if source == "codex":
        sessions = root / "sessions"
        existing = sorted(sessions.rglob("rollout-*.jsonl")) if sessions.is_dir() else []
        if existing:
            target = existing[0]
            with target.open("a", encoding="utf-8") as handle:
                handle.write(_codex_event(inc_index, "codex-0000"))
        else:
            target = sessions / "2026" / "11" / "10" / "rollout-inc.jsonl"
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("w", encoding="utf-8") as handle:
                handle.write(json.dumps({
                    "type": "session_meta",
                    "timestamp": _BASE_ISO,
                    "payload": {"id": "codex-inc"},
                }) + "\n")
                handle.write(json.dumps({
                    "type": "turn_context",
                    "timestamp": _BASE_ISO,
                    "payload": {"model": "synthetic-codex"},
                }) + "\n")
                handle.write(_codex_event(inc_index, "codex-inc"))
        return

    if source == "gemini":
        tmp_root = root / "tmp"
        existing = sorted(tmp_root.rglob("session-*.jsonl")) if tmp_root.is_dir() else []
        if existing:
            with existing[0].open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(_gemini_message(inc_index)) + "\n")
        else:
            target = tmp_root / "project-00" / "chats" / "session-inc.jsonl"
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("w", encoding="utf-8") as handle:
                handle.write(json.dumps({"sessionId": "gem-inc"}) + "\n")
                handle.write(json.dumps(_gemini_message(inc_index)) + "\n")
        return

    if source == "opencode":
        db_path = root / "opencode.db"
        if not db_path.is_file():
            _generate_opencode(root, 0, 0)
        with closing(sqlite3.connect(str(db_path))) as con:
            row = con.execute("SELECT id FROM session_v2 ORDER BY id LIMIT 1").fetchone()
            if row is not None:
                ses_id = row[0]
            else:
                ses_id = "ses_inc"
                con.execute(
                    "INSERT INTO session_v2 VALUES (?,?,?,?,?)",
                    (ses_id, "prj", "slug-inc", "/synthetic/bench", _BASE_EPOCH_MS + inc_index),
                )
            con.execute(
                "INSERT INTO session_message VALUES (?,?,?,?,?,?,?)",
                (
                    f"msg_{inc_index:08d}",
                    ses_id,
                    "assistant",
                    inc_index,
                    _BASE_EPOCH_MS + inc_index,
                    _BASE_EPOCH_MS + inc_index,
                    _opencode_message_data(inc_index),
                ),
            )
            con.commit()
        return

    if source == "cline":
        tasks = root / "tasks"
        existing = sorted(tasks.rglob("ui_messages.json")) if tasks.is_dir() else []
        if existing:
            target = existing[0]
            with target.open("r", encoding="utf-8") as handle:
                entries = json.load(handle)
        else:
            target = tasks / "task-inc" / "ui_messages.json"
            target.parent.mkdir(parents=True, exist_ok=True)
            entries = []
        entries.append(_cline_entry(inc_index))
        with target.open("w", encoding="utf-8") as handle:
            json.dump(entries, handle)
        return

    if source == "pi":
        sessions = root / "sessions"
        existing = sorted(sessions.rglob("session-*.jsonl")) if sessions.is_dir() else []
        if existing:
            with existing[0].open("a", encoding="utf-8") as handle:
                handle.write(_pi_message(inc_index, "mc-0000"))
        else:
            target = sessions / "project-00" / "session-inc.jsonl"
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("w", encoding="utf-8") as handle:
                handle.write(json.dumps({"type": "session", "id": "pi-inc"}) + "\n")
                handle.write(json.dumps({
                    "type": "model_change",
                    "id": "mc-inc",
                    "parentId": None,
                    "modelId": "claude-sonnet-4",
                    "provider": "anthropic",
                }) + "\n")
                handle.write(_pi_message(inc_index, "mc-inc"))
        return

    if source == "qwen":
        existing = sorted(root.rglob("session-*.json")) if root.is_dir() else []
        if existing:
            target = existing[0]
            with target.open("r", encoding="utf-8") as handle:
                payload = json.load(handle)
        else:
            target = root / "project-00" / "chats" / "session-inc.json"
            target.parent.mkdir(parents=True, exist_ok=True)
            payload = {"sessionId": "qwen-inc", "messages": []}
        payload.setdefault("messages", []).append(_qwen_message(inc_index))
        with target.open("w", encoding="utf-8") as handle:
            json.dump(payload, handle)
        return

    if source == "ccr":
        db_path = root / "usage.sqlite"
        if not db_path.is_file():
            _generate_ccr(root, 0, 0)
        with closing(sqlite3.connect(str(db_path))) as con:
            con.execute("PRAGMA journal_mode=WAL")
            con.execute(_CCR_INSERT_SQL, _ccr_direct_row(inc_index))
            con.commit()
        return

    raise ValueError(f"unsupported source: {source}")  # pragma: no cover


def _peak_mb() -> float | None:
    if resource is None:
        return None
    try:
        value = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    except Exception:
        return None
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value < 0
    ):
        return None
    if sys.platform == "darwin":
        return round(float(value) / (1024 * 1024), 3)
    return round(float(value) / 1024, 3)


def _records_per_sec(records: int, seconds: float) -> float:
    if records <= 0 or not math.isfinite(seconds) or seconds <= 0.0:
        return 0.0
    rate = float(records) / float(seconds)
    return round(rate, 2) if math.isfinite(rate) else 0.0


def _build_measure_result(
    label: str,
    elapsed: float,
    records: list[dict[str, Any]],
    profiler: cProfile.Profile | None = None,
) -> dict[str, Any]:
    count = len(records)
    result: dict[str, Any] = {
        "label": label,
        "seconds": elapsed,
        "ms": round(elapsed * 1000.0, 3),
        "records": count,
        "tokens": sum(int(record["total"]) for record in records),
        "records_per_sec": _records_per_sec(count, elapsed),
        "peak_rss_mb": _peak_mb(),
    }
    if profiler is not None:
        stats = pstats.Stats(profiler)
        ranked = sorted(stats.stats.items(), key=lambda item: item[1][3], reverse=True)
        result["profile"] = "\n".join(
            f"{key[2]}  cumulative={entry[3]:.3f}s  calls={entry[1]}"
            for key, entry in ranked[:10]
        )
    return result


def _measure(
    label: str,
    *,
    sources: list[str] | None = None,
    profile: bool = False,
) -> dict[str, Any]:
    target_sources = list(sources) if sources is not None else ["claude"]
    profiler = cProfile.Profile() if profile else None
    if profiler is not None:
        profiler.enable()
    started = time.perf_counter()
    records = readers.read_all(sources=target_sources, use_cache=True)
    elapsed = time.perf_counter() - started
    if profiler is not None:
        profiler.disable()
    return _build_measure_result(label, elapsed, records, profiler)


def _measure_ccr(
    label: str,
    db_path: Path,
    *,
    profile: bool = False,
) -> dict[str, Any]:
    resolved = ccr_usage.resolve_db_path() if os.environ.get(ccr_usage.ENV_DB) else ""
    target = resolved or str(db_path)
    profiler = cProfile.Profile() if profile else None
    if profiler is not None:
        profiler.enable()
    started = time.perf_counter()
    records, _partial = ccr_usage.parse_state(target)
    elapsed = time.perf_counter() - started
    if profiler is not None:
        profiler.disable()
    return _build_measure_result(label, elapsed, records, profiler)


def _parse_sources_arg(raw: str) -> list[str]:
    parts = [item.strip().lower() for item in raw.split(",")]
    if not raw.strip() or any(not part for part in parts):
        raise ValueError(
            f"invalid --sources value; choose from {', '.join(SELECTABLE_SOURCES)}"
        )
    selected: list[str] = []
    seen: set[str] = set()
    for part in parts:
        if part not in SELECTABLE_SOURCES:
            raise ValueError(
                f"unknown source '{part}'; choose from {', '.join(SELECTABLE_SOURCES)}"
            )
        if part in seen:
            raise ValueError(f"duplicate source '{part}' in --sources")
        seen.add(part)
        selected.append(part)
    return selected


def _parse_big_mb(tokens: list[str]) -> list[int]:
    if not tokens:
        return []
    # Allow `--big-mb ""` (or whitespace-only) to disable big files.
    if len(tokens) == 1 and not tokens[0].strip():
        return []
    out: list[int] = []
    for raw in tokens:
        text = raw.strip()
        if not text:
            raise ValueError("invalid --big-mb value: empty element")
        try:
            value = int(text)
        except ValueError as exc:
            raise ValueError(f"invalid --big-mb integer: '{raw}'") from exc
        if value < 0:
            raise ValueError(f"--big-mb values must be >= 0, got {value}")
        out.append(value)
    return out


def _parse_budget(raw: str | None, flag: str) -> float | None:
    if raw is None:
        return None
    try:
        value = float(raw)
    except ValueError as exc:
        raise ValueError(f"invalid {flag} value: '{raw}'") from exc
    if not math.isfinite(value) or value < 0.0 or (
        value == 0.0 and math.copysign(1.0, value) < 0.0
    ):
        raise ValueError(f"{flag} must be a finite number >= 0")
    return value


def _format_rss(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.1f}"


def _format_budget_status(
    violations: list[dict[str, Any]],
    budgets_configured: bool,
) -> str:
    if violations:
        metrics = ", ".join(str(v["metric"]) for v in violations)
        return f"FAIL ({metrics})"
    if budgets_configured:
        return "PASS"
    return "PASS (no budget)"


def _format_ms_range(values: list[float]) -> tuple[float, str]:
    finite = [float(v) for v in values if math.isfinite(v)]
    if not finite:
        return 0.0, "0.0-0.0"
    ordered = sorted(finite)
    mid = len(ordered) // 2
    if len(ordered) % 2 == 1:
        median_val = ordered[mid]
    else:
        median_val = (ordered[mid - 1] + ordered[mid]) / 2.0
    return median_val, f"{ordered[0]:.1f}-{ordered[-1]:.1f}"


def _format_markdown(
    selected_sources: list[str],
    per_source_raw: dict[str, tuple[dict[str, Any], dict[str, Any], dict[str, Any]]],
    cold: dict[str, Any],
    peak_rss_mb: float | None,
    violations: list[dict[str, Any]],
    *,
    budget_cold_ms: float | None,
    budget_warm_ms: float | None,
    budget_inc_ms: float | None = None,
    budget_rss_mb: float | None,
) -> str:
    budgets_configured = any(
        b is not None for b in (budget_cold_ms, budget_warm_ms, budget_inc_ms, budget_rss_mb)
    )
    budget_status = _format_budget_status(violations, budgets_configured)
    rss_label = f"{_format_rss(peak_rss_mb)} MB" if peak_rss_mb is not None else "n/a"

    lines = [
        "| Source | Records | Median ms | Min-Max ms | Records/s |",
        "| --- | ---: | ---: | ---: | ---: |",
    ]
    for source in selected_sources:
        s_cold, _s_warm, _s_inc = per_source_raw[source]
        median_ms, range_ms = _format_ms_range([float(s_cold["ms"])])
        rate = _records_per_sec(int(s_cold["records"]), float(s_cold["seconds"]))
        lines.append(
            f"| {source} | {int(s_cold['records'])} | {median_ms:.1f} | "
            f"{range_ms} | {rate:.1f} |"
        )

    total_records = int(cold["records"])
    total_median_ms, total_range_ms = _format_ms_range([float(cold["ms"])])
    total_rate = _records_per_sec(total_records, float(cold["seconds"]))
    lines.append(
        f"| Total | {total_records} | {total_median_ms:.1f} | "
        f"{total_range_ms} | {total_rate:.1f} |"
    )
    lines.append("")
    lines.append(f"- Peak RSS MB: {rss_label}")
    lines.append(f"- Budget Status: {budget_status}")
    output = "\n".join(lines)
    output.encode("ascii")
    return output


class _OnceAction(argparse.Action):
    def __call__(self, parser, namespace, values, option_string=None):
        seen = getattr(namespace, "_seen_flags", None)
        if seen is None:
            seen = set()
            setattr(namespace, "_seen_flags", seen)
        if self.dest in seen:
            parser.error(f"duplicate option: {option_string or self.dest}")
        seen.add(self.dest)
        setattr(namespace, self.dest, values)


class _OnceStoreTrueAction(argparse.Action):
    def __init__(self, option_strings, dest, default=False, **kwargs):
        super().__init__(
            option_strings=option_strings,
            dest=dest,
            nargs=0,
            default=default,
            **kwargs,
        )

    def __call__(self, parser, namespace, values, option_string=None):
        seen = getattr(namespace, "_seen_flags", None)
        if seen is None:
            seen = set()
            setattr(namespace, "_seen_flags", seen)
        if self.dest in seen:
            parser.error(f"duplicate option: {option_string or self.dest}")
        seen.add(self.dest)
        setattr(namespace, self.dest, True)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--small-files", type=int, default=3000, action=_OnceAction)
    parser.add_argument("--small-lines", type=int, default=20, action=_OnceAction)
    parser.add_argument("--big-mb", type=str, nargs="*", default=["30", "60", "120"], action=_OnceAction)
    source_group = parser.add_mutually_exclusive_group()
    source_group.add_argument(
        "--sources",
        type=str,
        default=None,
        action=_OnceAction,
        help=f"Comma-separated sources ({','.join(SELECTABLE_SOURCES)}); default: claude",
    )
    source_group.add_argument(
        "--all-sources",
        action=_OnceStoreTrueAction,
        help="Benchmark all supported synthetic sources",
    )
    output_group = parser.add_mutually_exclusive_group()
    output_group.add_argument(
        "--json",
        action=_OnceStoreTrueAction,
        help="Emit strict JSON summary without host paths",
    )
    output_group.add_argument(
        "--markdown",
        action=_OnceStoreTrueAction,
        help="Emit pure-ASCII GitHub Step Summary Markdown table without host paths",
    )
    parser.add_argument("--budget-cold-ms", type=str, default=None, action=_OnceAction, help="Fail (exit 1) if cold_ms exceeds MS")
    parser.add_argument("--budget-warm-ms", type=str, default=None, action=_OnceAction, help="Fail (exit 1) if warm_ms exceeds MS")
    parser.add_argument("--budget-inc-ms", type=str, default=None, action=_OnceAction, help="Fail (exit 1) if incremental_ms exceeds MS")
    parser.add_argument(
        "--budget-rss-mb",
        type=str,
        default=None,
        action=_OnceAction,
        help="Fail (exit 1) if peak_rss_mb exceeds MB (skipped when RSS is unavailable)",
    )
    parser.add_argument("--keep", action=_OnceStoreTrueAction)
    return parser


def _snapshot_state() -> tuple[dict[str, Any], tuple[Any, ...], dict[str, str | None]]:
    old_config = {key: getattr(config, key) for key in _REDIRECTED_CONFIG_KEYS}
    old_rules = readers._ccr_rules_cache
    old_env = {key: os.environ.get(key) for key in _REDIRECTED_ENV_KEYS}
    return old_config, old_rules, old_env


def _restore_state(
    old_config: dict[str, Any],
    old_rules: tuple[Any, ...],
    old_env: dict[str, str | None],
) -> None:
    for key, value in old_config.items():
        setattr(config, key, value)
    readers._ccr_rules_cache = old_rules
    for key, value in old_env.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value


def _configure_sandbox(sandbox: Path, cache_dir: Path) -> dict[str, Path]:
    roots = {
        "claude": sandbox / "claude",
        "codex": sandbox / "codex",
        "gemini": sandbox / "gemini",
        "opencode": sandbox / "opencode",
        "cline": sandbox / "cline",
        "pi": sandbox / "pi",
        "qwen": sandbox / "qwen",
        "ccr": sandbox / "ccr",
    }
    home_dir = sandbox / "home"
    out_dir = sandbox / "out"
    xdg_data = sandbox / "xdg-data"
    xdg_config = sandbox / "xdg-config"
    for directory in (home_dir, out_dir, cache_dir, xdg_data, xdg_config):
        directory.mkdir(parents=True, exist_ok=True)
    for directory in roots.values():
        directory.mkdir(parents=True, exist_ok=True)

    config.HOME = str(home_dir)
    config.CLAUDE_PROJECTS = str(roots["claude"])
    config.CODEX_SESSIONS = str(roots["codex"] / "sessions")
    config.CODEX_ARCHIVED_SESSIONS = str(roots["codex"] / "archived_sessions")
    config.GEMINI_TMP = str(roots["gemini"] / "tmp")
    config.OPENCODE_DB = str(roots["opencode"] / "opencode.db")
    config.CLINE_DIRS = (str(roots["cline"] / "tasks"),)
    config.PI_SESSIONS_DIR = str(roots["pi"] / "sessions")
    config.QWEN_TMP_DIR = str(roots["qwen"])
    config.CACHE_DIR = str(cache_dir)
    config.CACHE_FILE = str(cache_dir / "records-v8.json")
    config.CCR_ROUTER_FILE = str(sandbox / "missing-router.js")
    config.OUT_DIR = str(out_dir)
    config.SESSION_SUMMARY_FILE = str(out_dir / "session_summaries.json")
    readers._ccr_rules_cache = ("", [])

    if config.timezone_name() == "system local time":
        try:
            config.TZ = ZoneInfo("UTC")
        except ZoneInfoNotFoundError:
            pass

    os.environ["CLAUDE_CONFIG_DIR"] = ""
    os.environ["CODEX_HOME"] = ""
    os.environ["GEMINI_CLI_HOME"] = ""
    os.environ["XDG_DATA_HOME"] = str(xdg_data)
    os.environ["XDG_CONFIG_HOME"] = str(xdg_config)
    os.environ["XDG_CACHE_HOME"] = str(cache_dir)
    os.environ["OPENCODE_DB"] = ""
    os.environ["TOKENS_ANTIGRAVITY_DIR"] = ""
    os.environ["TOKENS_CLINE_DIR"] = str(roots["cline"] / "tasks")
    os.environ["PI_CODING_AGENT_DIR"] = str(roots["pi"])
    os.environ["TOKENS_QWEN_DIR"] = str(roots["qwen"])
    os.environ["QWEN_HOME"] = ""
    os.environ["TOKENS_CCR_DB"] = str(roots["ccr"] / "usage.sqlite")
    os.environ["TOKENS_CCR_INCLUDE_ANTHROPIC"] = ""
    os.environ["TOKENS_PROJECT_ROOTS"] = ""
    return roots


def _public_phase(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "seconds": round(float(item["seconds"]), 6),
        "ms": round(float(item["ms"]), 3),
        "records": int(item["records"]),
        "tokens": int(item["tokens"]),
        "records_per_sec": _records_per_sec(int(item["records"]), float(item["seconds"])),
        "peak_rss_mb": item["peak_rss_mb"],
    }


def _aggregate_phase(label: str, items: list[dict[str, Any]]) -> dict[str, Any]:
    total_seconds = sum(float(item["seconds"]) for item in items)
    total_records = sum(int(item["records"]) for item in items)
    total_tokens = sum(int(item["tokens"]) for item in items)
    rss_values = [item["peak_rss_mb"] for item in items if item["peak_rss_mb"] is not None]
    peak_rss = max(rss_values) if rss_values else None
    return {
        "label": label,
        "seconds": total_seconds,
        "ms": round(total_seconds * 1000.0, 3),
        "records": total_records,
        "tokens": total_tokens,
        "records_per_sec": _records_per_sec(total_records, total_seconds),
        "peak_rss_mb": peak_rss,
    }


def _run_source_bench(
    source: str,
    root: Path,
    cache_dir: Path,
    small_files: int,
    small_lines: int,
    big_mb: list[int],
    *,
    profile_cold: bool = False,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    source_cache = cache_dir / source
    source_cache.mkdir(parents=True, exist_ok=True)
    config.CACHE_DIR = str(source_cache)
    config.CACHE_FILE = str(source_cache / "records-v8.json")
    _generate_source(source, root, small_files, small_lines, big_mb)

    if source == "ccr":
        db_path = root / "usage.sqlite"
        cold = _measure_ccr("cold", db_path, profile=profile_cold)
        warm = _measure_ccr("warm", db_path)
        # Keep a read snapshot open so SQLite preserves the live -wal sidecar
        # across the incremental commit and read.
        wal_anchor = sqlite3.connect(
            ccr_usage._ro_uri(str(db_path), immutable=False), uri=True, timeout=2
        )
        try:
            wal_anchor.execute("BEGIN")
            wal_anchor.execute("SELECT COUNT(*) FROM usage_events").fetchone()
            _append_incremental(source, root)
            incremental = _measure_ccr("incremental", db_path)
        finally:
            wal_anchor.close()
        return cold, warm, incremental

    cold = _measure("cold", sources=[source], profile=profile_cold)
    warm = _measure("warm", sources=[source])
    _append_incremental(source, root)
    incremental = _measure("incremental", sources=[source])
    return cold, warm, incremental


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    try:
        if args.small_files < 0:
            raise ValueError("--small-files must be >= 0")
        if args.small_lines < 0:
            raise ValueError("--small-lines must be >= 0")
        big_mb = _parse_big_mb(list(args.big_mb))
        if args.all_sources:
            selected_sources = list(SUPPORTED_SOURCES)
        elif args.sources is not None:
            selected_sources = _parse_sources_arg(args.sources)
        else:
            selected_sources = ["claude"]
        budget_cold_ms = _parse_budget(args.budget_cold_ms, "--budget-cold-ms")
        budget_warm_ms = _parse_budget(args.budget_warm_ms, "--budget-warm-ms")
        budget_inc_ms = _parse_budget(args.budget_inc_ms, "--budget-inc-ms")
        budget_rss_mb = _parse_budget(args.budget_rss_mb, "--budget-rss-mb")
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    sandbox = Path(tempfile.mkdtemp(prefix="tokens-cold-scan-"))
    cache_dir = sandbox / "cache"
    old_config, old_rules, old_env = _snapshot_state()
    try:
        roots = _configure_sandbox(sandbox, cache_dir)
        profile_default = (not args.json) and (not args.markdown) and selected_sources == ["claude"]

        per_source_raw: dict[str, tuple[dict[str, Any], dict[str, Any], dict[str, Any]]] = {}
        for source in selected_sources:
            per_source_raw[source] = _run_source_bench(
                source,
                roots[source],
                cache_dir,
                args.small_files,
                args.small_lines,
                big_mb,
                profile_cold=profile_default,
            )

        if len(selected_sources) == 1:
            cold, warm, incremental = per_source_raw[selected_sources[0]]
        else:
            cold = _aggregate_phase("cold", [per_source_raw[s][0] for s in selected_sources])
            warm = _aggregate_phase("warm", [per_source_raw[s][1] for s in selected_sources])
            incremental = _aggregate_phase(
                "incremental", [per_source_raw[s][2] for s in selected_sources]
            )

        rss_candidates = [
            item["peak_rss_mb"]
            for item in (cold, warm, incremental)
            if item["peak_rss_mb"] is not None
        ]
        overall_peak_rss_mb = max(rss_candidates) if rss_candidates else None

        violations: list[dict[str, Any]] = []
        if budget_cold_ms is not None and cold["ms"] > budget_cold_ms:
            violations.append({
                "metric": "cold_ms",
                "actual_ms": round(float(cold["ms"]), 3),
                "budget_ms": round(float(budget_cold_ms), 3),
            })
        if budget_warm_ms is not None and warm["ms"] > budget_warm_ms:
            violations.append({
                "metric": "warm_ms",
                "actual_ms": round(float(warm["ms"]), 3),
                "budget_ms": round(float(budget_warm_ms), 3),
            })
        if budget_inc_ms is not None and incremental["ms"] > budget_inc_ms:
            violations.append({
                "metric": "incremental_ms",
                "actual_ms": round(float(incremental["ms"]), 3),
                "budget_ms": round(float(budget_inc_ms), 3),
            })
        if (
            budget_rss_mb is not None
            and overall_peak_rss_mb is not None
            and overall_peak_rss_mb > budget_rss_mb
        ):
            violations.append({
                "metric": "peak_rss_mb",
                "actual_mb": round(float(overall_peak_rss_mb), 3),
                "budget_mb": round(float(budget_rss_mb), 3),
            })

        if args.json:
            per_source_payload: dict[str, Any] = {}
            for source in selected_sources:
                s_cold, s_warm, s_inc = per_source_raw[source]
                per_source_payload[source] = {
                    "cold_ms": round(float(s_cold["ms"]), 3),
                    "warm_ms": round(float(s_warm["ms"]), 3),
                    "incremental_ms": round(float(s_inc["ms"]), 3),
                    "records": int(s_cold["records"]),
                    "tokens": int(s_cold["tokens"]),
                    "incremental_records": int(s_inc["records"]),
                    "incremental_tokens": int(s_inc["tokens"]),
                    "records_per_sec": _records_per_sec(
                        int(s_cold["records"]), float(s_cold["seconds"])
                    ),
                    "peak_rss_mb": s_inc["peak_rss_mb"],
                    "phases": {
                        "cold": _public_phase(s_cold),
                        "warm": _public_phase(s_warm),
                        "incremental": _public_phase(s_inc),
                    },
                }
            payload: dict[str, Any] = {
                "schema_version": 1,
                "platform": sys.platform,
                "sources": list(selected_sources),
                "params": {
                    "small_files": args.small_files,
                    "small_lines": args.small_lines,
                    "big_mb": big_mb,
                },
                "cold_ms": round(float(cold["ms"]), 3),
                "warm_ms": round(float(warm["ms"]), 3),
                "incremental_ms": round(float(incremental["ms"]), 3),
                "records": int(cold["records"]),
                "tokens": int(cold["tokens"]),
                "incremental_records": int(incremental["records"]),
                "incremental_tokens": int(incremental["tokens"]),
                "records_per_sec": _records_per_sec(
                    int(cold["records"]), float(cold["seconds"])
                ),
                "peak_rss_mb": incremental["peak_rss_mb"],
                "phases": {
                    "cold": _public_phase(cold),
                    "warm": _public_phase(warm),
                    "incremental": _public_phase(incremental),
                },
                "per_source": per_source_payload,
                "budget": {
                    "cold_ms": budget_cold_ms,
                    "warm_ms": budget_warm_ms,
                    "inc_ms": budget_inc_ms,
                    "rss_mb": budget_rss_mb,
                    "passed": not violations,
                    "violations": violations,
                },
            }
            print(json.dumps(payload, indent=2, allow_nan=False))
        elif args.markdown:
            print(
                _format_markdown(
                    selected_sources,
                    per_source_raw,
                    cold,
                    overall_peak_rss_mb,
                    violations,
                    budget_cold_ms=budget_cold_ms,
                    budget_warm_ms=budget_warm_ms,
                    budget_inc_ms=budget_inc_ms,
                    budget_rss_mb=budget_rss_mb,
                )
            )
        else:
            for item in (cold, warm, incremental):
                print(
                    f"{item['label']}: {item['seconds']:.3f}s "
                    f"records={item['records']} tokens={item['tokens']} "
                    f"records_per_sec={item['records_per_sec']:.1f} "
                    f"peak_rss_mb={_format_rss(item['peak_rss_mb'])}"
                )
            if len(selected_sources) > 1:
                print("\nper source:")
                for source in selected_sources:
                    s_cold, s_warm, s_inc = per_source_raw[source]
                    print(
                        f"  {source}: cold={s_cold['ms']:.1f}ms warm={s_warm['ms']:.1f}ms "
                        f"incremental={s_inc['ms']:.1f}ms records={s_cold['records']} "
                        f"records_per_sec={s_cold['records_per_sec']:.1f} "
                        f"peak_rss_mb={_format_rss(s_inc['peak_rss_mb'])}"
                    )
            if profile_default:
                print("\ntop functions (cold, cumulative):")
                print(cold.get("profile", ""))

        if violations:
            for violation in violations:
                if violation["metric"] == "peak_rss_mb":
                    print(
                        f"budget exceeded: {violation['metric']}="
                        f"{violation['actual_mb']:.3f}MB > {violation['budget_mb']:.3f}MB",
                        file=sys.stderr,
                    )
                else:
                    print(
                        f"budget exceeded: {violation['metric']}="
                        f"{violation['actual_ms']:.3f}ms > {violation['budget_ms']:.3f}ms",
                        file=sys.stderr,
                    )
            return 1
        return 0
    finally:
        _restore_state(old_config, old_rules, old_env)
        if args.keep:
            stream = sys.stderr if (args.json or args.markdown) else sys.stdout
            print(f"kept synthetic sandbox: {sandbox}", file=stream)
        else:
            shutil.rmtree(sandbox, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
