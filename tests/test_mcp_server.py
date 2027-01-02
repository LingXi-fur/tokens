"""Tests for `tokens mcp` zero-dependency local read-only MCP server."""
from __future__ import annotations

from tests import _hermetic  # noqa: F401
from datetime import datetime, timedelta, timezone
import io
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from tokens_cli import (
    __version__,
    cli,
    config,
    mcp_server,
    pricing_catalog,
    quota,
    sources as source_registry,
)

CANARY = "CANARY_SECRET_TRANSCRIPT_9f8e7d6c"
PATH_CANARY = "CANARY_LOCAL_PATH_a1b2c3d4"


def _write_claude_fixture(claude_projects: Path, now_dt: datetime):
    project_dir = claude_projects / f"synth-{PATH_CANARY}"
    project_dir.mkdir(parents=True, exist_ok=True)
    log_path = project_dir / f"session-{PATH_CANARY}.jsonl"

    today_ts = now_dt.replace(hour=10, minute=15, second=0, microsecond=0).astimezone(timezone.utc)
    yesterday_ts = (now_dt - timedelta(days=1)).replace(
        hour=9, minute=30, second=0, microsecond=0
    ).astimezone(timezone.utc)
    old_ts = (now_dt - timedelta(days=45)).replace(
        hour=8, minute=0, second=0, microsecond=0
    ).astimezone(timezone.utc)

    rows = [
        {
            "type": "user",
            "timestamp": today_ts.isoformat().replace("+00:00", "Z"),
            "sessionId": f"sess-{CANARY}",
            "cwd": f"/synthetic/{PATH_CANARY}/repo",
            "message": {"role": "user", "content": f"secret prompt {CANARY}"},
        },
        {
            "type": "assistant",
            "timestamp": today_ts.isoformat().replace("+00:00", "Z"),
            "sessionId": f"sess-{CANARY}",
            "cwd": f"/synthetic/{PATH_CANARY}/repo",
            "requestId": "req-today-1",
            "message": {
                "id": "msg-today-1",
                "role": "assistant",
                "model": "claude-sonnet-4.6",
                "content": [{"type": "text", "text": f"assistant answer {CANARY}"}],
                "usage": {
                    "input_tokens": 1000,
                    "output_tokens": 500,
                    "cache_read_input_tokens": 200,
                    "cache_creation_input_tokens": 100,
                },
            },
        },
        {
            "type": "assistant",
            "timestamp": yesterday_ts.isoformat().replace("+00:00", "Z"),
            "sessionId": f"sess-{CANARY}",
            "cwd": f"/synthetic/{PATH_CANARY}/repo",
            "requestId": "req-yday-1",
            "message": {
                "id": "msg-yday-1",
                "role": "assistant",
                "model": "synthetic-unpriced-alpha",
                "content": [{"type": "text", "text": f"unpriced answer {CANARY}"}],
                "usage": {
                    "input_tokens": 400,
                    "output_tokens": 100,
                    "cache_read_input_tokens": 0,
                    "cache_creation_input_tokens": 0,
                },
            },
        },
        {
            "type": "assistant",
            "timestamp": old_ts.isoformat().replace("+00:00", "Z"),
            "sessionId": f"sess-{CANARY}",
            "cwd": f"/synthetic/{PATH_CANARY}/repo",
            "requestId": "req-old-1",
            "message": {
                "id": "msg-old-1",
                "role": "assistant",
                "model": "claude-sonnet-4.6",
                "content": [{"type": "text", "text": f"old answer {CANARY}"}],
                "usage": {
                    "input_tokens": 2000,
                    "output_tokens": 1000,
                    "cache_read_input_tokens": 0,
                    "cache_creation_input_tokens": 0,
                },
            },
        },
    ]
    log_path.write_text(
        "\n".join(json.dumps(r) for r in rows) + "\n",
        encoding="utf-8",
    )


def _write_codex_fixture(codex_sessions: Path, now_dt: datetime):
    day_dir = codex_sessions / now_dt.strftime("%Y") / now_dt.strftime("%m") / now_dt.strftime("%d")
    day_dir.mkdir(parents=True, exist_ok=True)
    log_path = day_dir / f"rollout-{PATH_CANARY}.jsonl"

    ts = now_dt.replace(hour=11, minute=0, second=0, microsecond=0).astimezone(timezone.utc)
    ts_str = ts.isoformat().replace("+00:00", "Z")
    rows = [
        {
            "timestamp": ts_str,
            "type": "session_meta",
            "payload": {
                "id": f"codex-sess-{CANARY}",
                "cwd": f"/synthetic/{PATH_CANARY}/codex-repo",
            },
        },
        {
            "timestamp": ts_str,
            "type": "turn_context",
            "payload": {
                "model": "gpt-5.3-codex",
                "cwd": f"/synthetic/{PATH_CANARY}/codex-repo",
            },
        },
        {
            "timestamp": ts_str,
            "type": "response_item",
            "payload": {
                "type": "message",
                "role": "user",
                "content": [{"type": "input_text", "text": f"codex prompt {CANARY}"}],
            },
        },
        {
            "timestamp": ts_str,
            "type": "event_msg",
            "payload": {
                "type": "token_count",
                "info": {
                    "last_token_usage": {
                        "input_tokens": 800,
                        "cached_input_tokens": 200,
                        "output_tokens": 300,
                        "reasoning_output_tokens": 50,
                        "total_tokens": 1100,
                    },
                    "total_token_usage": {
                        "input_tokens": 800,
                        "cached_input_tokens": 200,
                        "output_tokens": 300,
                        "reasoning_output_tokens": 50,
                        "total_tokens": 1100,
                    },
                },
            },
        },
    ]
    log_path.write_text(
        "\n".join(json.dumps(r) for r in rows) + "\n",
        encoding="utf-8",
    )


def _write_quota_caches(cache_dir: Path, now_dt: datetime):
    cache_dir.mkdir(parents=True, exist_ok=True)
    obs = (now_dt - timedelta(minutes=2)).astimezone(timezone.utc)
    reset_5h = (now_dt + timedelta(hours=3)).astimezone(timezone.utc)
    reset_wk = (now_dt + timedelta(days=5)).astimezone(timezone.utc)

    claude_quota = {
        "v": 1,
        "observed_at": obs.timestamp(),
        "windows": {
            "five_hour": {
                "used_percentage": 34.5,
                "resets_at": reset_5h.timestamp(),
                "observed_at": obs.timestamp(),
            },
            "seven_day": {
                "used_percentage": 12.0,
                "resets_at": reset_wk.timestamp(),
                "observed_at": obs.timestamp(),
            },
        },
    }
    (cache_dir / "claude-quota-v1.json").write_text(
        json.dumps(claude_quota),
        encoding="utf-8",
    )

    agy_quota = {
        "v": quota.ANTIGRAVITY_CACHE_SCHEMA,
        "observed_at": obs.timestamp(),
        "windows": [
            {
                "group": "Gemini Pro",
                "window": "5h",
                "window_minutes": 300,
                "used_percent": 22.0,
                "resets_at": reset_5h.timestamp(),
            }
        ],
    }
    (cache_dir / quota.ANTIGRAVITY_CACHE_NAME).write_text(
        json.dumps(agy_quota),
        encoding="utf-8",
    )

    codex_cache = {
        "v": quota.CACHE_SCHEMA,
        "files": {
            f"/synthetic/{PATH_CANARY}/codex/rollout.jsonl": {
                "size": 100,
                "mtime_ns": 1,
                "kind": "codex",
                "extra": None,
                "items": [
                    {
                        "observed_at": obs.timestamp(),
                        "plan_type": "plus",
                        "limit_id": "codex",
                        "limit_name": None,
                        "window_minutes": 300,
                        "used_percent": 41.0,
                        "resets_at": reset_5h.timestamp(),
                    }
                ],
            }
        },
    }
    (cache_dir / "quota-v1.json").write_text(
        json.dumps(codex_cache),
        encoding="utf-8",
    )


def _write_pricing_cache(cache_dir: Path, now_dt: datetime):
    cache_dir.mkdir(parents=True, exist_ok=True)
    updated_at = now_dt.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    catalog = {
        "schema": pricing_catalog.CATALOG_SCHEMA,
        "updated_at": updated_at,
        "sources": ["official"],
        "prices": {
            "synthetic-cached-model": {
                "vendor": "synthetic",
                "rates": ["1.5", "6.0", "0.15", "", ""],
                "catalog": "official",
                "catalog_label": "tokens pricing.json",
                "date": updated_at[:10],
                "tier": "",
            }
        },
    }
    (cache_dir / pricing_catalog.CACHE_NAME).write_text(
        json.dumps(catalog),
        encoding="utf-8",
    )


def _snapshot_dir(root: Path) -> dict[str, bytes]:
    if not root.exists():
        return {}
    snap = {}
    for item in sorted(root.rglob("*")):
        if item.is_file():
            snap[str(item.relative_to(root))] = item.read_bytes()
    return snap


def _frame_content_length(payload: dict) -> bytes:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    return f"Content-Length: {len(body)}\r\n\r\n".encode("ascii") + body


def _parse_content_length_stream(raw: bytes) -> list[dict]:
    messages = []
    pos = 0
    while pos < len(raw):
        sep = raw.find(b"\r\n\r\n", pos)
        if sep == -1:
            break
        header = raw[pos:sep].decode("ascii")
        length = int(header.split(":", 1)[1].strip())
        body_start = sep + 4
        body = raw[body_start:body_start + length]
        messages.append(json.loads(body.decode("utf-8")))
        pos = body_start + length
    return messages


def _make_isolated_env(home_dir: Path, cache_dir: Path) -> dict[str, str]:
    env = os.environ.copy()
    env["HOME"] = str(home_dir)
    env["USERPROFILE"] = str(home_dir)
    env.pop("TOKENS_CLINE_DIR", None)
    env["APPDATA"] = str(home_dir / "AppData" / "Roaming")
    env["XDG_CONFIG_HOME"] = str(home_dir / ".config")
    env["XDG_CACHE_HOME"] = str(cache_dir)
    env["LOCALAPPDATA"] = str(cache_dir)
    env["XDG_DATA_HOME"] = str(home_dir / ".local" / "share")
    env["CLAUDE_CONFIG_DIR"] = str(home_dir / ".claude")
    env["CODEX_HOME"] = str(home_dir / ".codex")
    env["GEMINI_CLI_HOME"] = str(home_dir / "gemini-home")
    env["TOKENS_ANTIGRAVITY_DIR"] = str(home_dir / "missing-antigravity")
    env["TOKENS_QWEN_DIR"] = str(home_dir / "missing-qwen")
    env.pop("QWEN_HOME", None)
    env["PI_CODING_AGENT_DIR"] = str(home_dir / "missing-pi")
    env.pop("TOKENS_PRICING_OVERRIDES_FILE", None)
    env["TOKENS_QUOTA_DISABLE_CLI"] = "1"
    env["TOKENS_OFFLINE"] = "1"
    src_path = str(Path(__file__).resolve().parent.parent / "src")
    existing_pp = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{src_path}{os.pathsep}{existing_pp}" if existing_pp else src_path
    return env


class McpServerUnitTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.home = self.root / "home"
        self.cache = self.root / "cache"
        self.claude_projects = self.home / ".claude" / "projects"
        self.codex_sessions = self.home / ".codex" / "sessions"
        self.codex_archived = self.home / ".codex" / "archived_sessions"
        self.gemini_tmp = self.home / ".gemini" / "tmp"
        self.opencode_db = self.home / ".local" / "share" / "opencode" / "opencode.db"
        self.agy_dir = self.home / "missing-agy"
        self.qwen_home = self.home / ".qwen"
        self.now_dt = datetime.now(config.TZ)

        _write_claude_fixture(self.claude_projects, self.now_dt)
        _write_codex_fixture(self.codex_sessions, self.now_dt)
        _write_quota_caches(self.cache, self.now_dt)
        _write_pricing_cache(self.cache, self.now_dt)

        self._patches = [
            mock.patch.object(config, "HOME", str(self.home)),
            mock.patch.object(config, "CACHE_DIR", str(self.cache)),
            mock.patch.object(config, "CLAUDE_PROJECTS", str(self.claude_projects)),
            mock.patch.object(config, "CODEX_SESSIONS", str(self.codex_sessions)),
            mock.patch.object(config, "CODEX_ARCHIVED_SESSIONS", str(self.codex_archived)),
            mock.patch.object(config, "GEMINI_TMP", str(self.gemini_tmp)),
            mock.patch.object(config, "OPENCODE_DB", str(self.opencode_db)),
            mock.patch.object(config, "QWEN_TMP_DIR", str(self.qwen_home / "tmp")),
            mock.patch.object(config, "CCR_ROUTER_FILE", str(self.home / "missing-ccr-router.js")),
            mock.patch.dict(os.environ, {
                "TOKENS_ANTIGRAVITY_DIR": str(self.agy_dir),
                "TOKENS_QWEN_DIR": "",
                "QWEN_HOME": str(self.qwen_home),
                "TOKENS_PRICING_OVERRIDES_FILE": "",
                "TOKENS_QUOTA_DISABLE_CLI": "1",
            }, clear=False),
            mock.patch("urllib.request.urlopen", side_effect=AssertionError("network forbidden")),
            mock.patch("subprocess.run", side_effect=AssertionError("subprocess forbidden")),
        ]
        for patcher in self._patches:
            patcher.start()

    def tearDown(self):
        for patcher in reversed(self._patches):
            patcher.stop()
        self._tmp.cleanup()

    def _call(self, payload: dict) -> dict | None:
        return mcp_server.handle_message(json.dumps(payload, ensure_ascii=False))

    def _assert_no_leaks(self, obj):
        text = json.dumps(obj, ensure_ascii=False)
        self.assertNotIn(CANARY, text)
        self.assertNotIn(PATH_CANARY, text)
        self.assertNotIn(str(self.cache), text)
        self.assertNotIn(str(self.home), text)

    def test_protocol_lifecycle_and_errors(self):
        init = self._call({
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "test"}},
        })
        self.assertEqual(init["id"], 1)
        self.assertEqual(init["result"]["protocolVersion"], "2025-03-26")
        self.assertEqual(
            init["result"]["capabilities"],
            {
                "tools": {},
                "resources": {"subscribe": False, "listChanged": False},
                "prompts": {"listChanged": False},
            },
        )
        self.assertEqual(init["result"]["serverInfo"], {"name": "ai-cli-tokens", "version": __version__})

        init_fallback = self._call({"jsonrpc": "2.0", "id": 2, "method": "initialize", "params": {}})
        self.assertEqual(init_fallback["result"]["protocolVersion"], "2024-11-05")

        # Notifications must never produce a response.
        self.assertIsNone(self._call({"jsonrpc": "2.0", "method": "notifications/initialized"}))
        self.assertIsNone(self._call({"jsonrpc": "2.0", "method": "notifications/unknown"}))

        ping = self._call({"jsonrpc": "2.0", "id": "p1", "method": "ping"})
        self.assertEqual(ping, {"jsonrpc": "2.0", "id": "p1", "result": {}})

        listed = self._call({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
        tools = listed["result"]["tools"]
        tool_names = [t["name"] for t in tools]
        self.assertEqual(
            tool_names,
            [
                "tokens_usage_summary",
                "tokens_daily_usage",
                "tokens_quota_status",
                "tokens_pricing_status",
                "tokens_budget_status",
                "tokens_period_diff",
                "tokens_compare_models",
                "tokens_cost_audit",
                "tokens_project_breakdown",
            ],
        )
        for tool in tools:
            self.assertEqual(tool["inputSchema"]["type"], "object")
            self.assertIn("properties", tool["inputSchema"])
            self.assertFalse(tool["inputSchema"].get("additionalProperties", True))

        # Malformed JSON -> -32700
        parse_err = mcp_server.handle_message("{not valid json")
        self.assertEqual(parse_err["error"]["code"], -32700)
        self.assertIsNone(parse_err["id"])

        # Invalid Request -> -32600
        self.assertEqual(mcp_server.handle_message("[]")["error"]["code"], -32600)
        self.assertEqual(self._call({"jsonrpc": "1.0", "id": 4, "method": "ping"})["error"]["code"], -32600)
        self.assertEqual(self._call({"jsonrpc": "2.0", "id": True, "method": "ping"})["error"]["code"], -32600)

        # Method not found -> -32601
        self.assertEqual(self._call({"jsonrpc": "2.0", "id": 5, "method": "nope/method"})["error"]["code"], -32601)

        # Invalid tools/call envelope -> -32602
        self.assertEqual(
            self._call({"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": "bad"})["error"]["code"],
            -32602,
        )
        self.assertEqual(
            self._call({"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": "tokens_pricing_status", "arguments": []}})["error"]["code"],
            -32602,
        )

        # Unknown tool -> isError: True
        unknown_tool = self._call({
            "jsonrpc": "2.0",
            "id": 8,
            "method": "tools/call",
            "params": {"name": "does_not_exist", "arguments": {}},
        })
        self.assertTrue(unknown_tool["result"]["isError"])

    def test_usage_summary_periods_source_anonymize_and_privacy(self):
        before = _snapshot_dir(self.cache)

        res_week = self._call({
            "jsonrpc": "2.0",
            "id": 10,
            "method": "tools/call",
            "params": {"name": "tokens_usage_summary", "arguments": {"period": "week"}},
        })
        self._assert_no_leaks(res_week)
        result = res_week["result"]
        self.assertFalse(result["isError"])
        data = result["structuredContent"]
        self.assertEqual(json.loads(result["content"][0]["text"]), data)
        self.assertEqual(data["period"], "week")
        self.assertEqual(data["requests"], 3)  # claude today + claude yday + codex today
        self.assertEqual(data["tokens"]["total"], 1800 + 500 + 1100)
        self.assertEqual(data["tokens"]["reasoning"], 50)
        self.assertGreater(data["cost_usd"], 0)
        self.assertEqual(data["pricing"]["priced_models"], 2)
        self.assertEqual(data["pricing"]["unpriced_models"], 1)
        self.assertEqual({row["source"] for row in data["by_source"]}, {"claude", "codex"})
        self.assertLessEqual(len(data["top_models"]), 15)

        res_day = self._call({
            "jsonrpc": "2.0",
            "id": 11,
            "method": "tools/call",
            "params": {"name": "tokens_usage_summary", "arguments": {"period": "day", "source": "claude"}},
        })
        self._assert_no_leaks(res_day)
        day_data = res_day["result"]["structuredContent"]
        self.assertEqual(day_data["requests"], 1)
        self.assertEqual(day_data["tokens"]["total"], 1800)
        self.assertEqual(day_data["tokens"]["cache_read"], 200)
        self.assertEqual(day_data["tokens"]["cache_write"], 100)

        res_all = self._call({
            "jsonrpc": "2.0",
            "id": 12,
            "method": "tools/call",
            "params": {"name": "tokens_usage_summary", "arguments": {"period": "all"}},
        })
        self.assertEqual(res_all["result"]["structuredContent"]["requests"], 4)

        res_anon = self._call({
            "jsonrpc": "2.0",
            "id": 13,
            "method": "tools/call",
            "params": {"name": "tokens_usage_summary", "arguments": {"period": "week", "anonymize": True}},
        })
        self._assert_no_leaks(res_anon)
        anon_data = res_anon["result"]["structuredContent"]
        self.assertTrue(anon_data["anonymized"])
        model_names = [row["model"] for row in anon_data["top_models"]]
        self.assertTrue(all(name.startswith("Model-") for name in model_names))
        self.assertNotIn("claude-sonnet-4.6", model_names)
        self.assertNotIn("gpt-5.3-codex", model_names)

        # Validation errors -> isError: True
        for bad_args in (
            {"period": "year"},
            {"source": "nonexistent"},
            {"anonymize": "yes"},
            {"extra": 1},
        ):
            bad = self._call({
                "jsonrpc": "2.0",
                "id": 14,
                "method": "tools/call",
                "params": {"name": "tokens_usage_summary", "arguments": bad_args},
            })
            self.assertTrue(bad["result"]["isError"], bad_args)

        # Strictly read-only: cache directory untouched.
        self.assertEqual(before, _snapshot_dir(self.cache))

    def test_daily_usage_and_validation(self):
        before = _snapshot_dir(self.cache)
        res = self._call({
            "jsonrpc": "2.0",
            "id": 20,
            "method": "tools/call",
            "params": {"name": "tokens_daily_usage", "arguments": {"days": 7}},
        })
        self._assert_no_leaks(res)
        data = res["result"]["structuredContent"]
        self.assertEqual(data["days"], 7)
        self.assertEqual(len(data["buckets"]), 7)
        dates = [b["date"] for b in data["buckets"]]
        self.assertEqual(dates, sorted(dates))
        today_bucket = data["buckets"][-1]
        self.assertEqual(today_bucket["requests"], 2)
        self.assertEqual(today_bucket["total_tokens"], 2900)
        self.assertGreater(today_bucket["cost_usd"], 0)
        yday_bucket = data["buckets"][-2]
        self.assertEqual(yday_bucket["requests"], 1)
        self.assertEqual(yday_bucket["total_tokens"], 500)

        res_codex = self._call({
            "jsonrpc": "2.0",
            "id": 21,
            "method": "tools/call",
            "params": {"name": "tokens_daily_usage", "arguments": {"days": 3, "source": "codex"}},
        })
        codex_buckets = res_codex["result"]["structuredContent"]["buckets"]
        self.assertEqual(len(codex_buckets), 3)
        self.assertEqual(codex_buckets[-1]["total_tokens"], 1100)
        self.assertEqual(codex_buckets[-2]["total_tokens"], 0)

        for bad_args in ({"days": 0}, {"days": 91}, {"days": True}, {"days": "7"}, {"source": "bad"}):
            bad = self._call({
                "jsonrpc": "2.0",
                "id": 22,
                "method": "tools/call",
                "params": {"name": "tokens_daily_usage", "arguments": bad_args},
            })
            self.assertTrue(bad["result"]["isError"], bad_args)

        self.assertEqual(before, _snapshot_dir(self.cache))

    def test_quota_status_read_only_cache_no_leaks(self):
        before = _snapshot_dir(self.cache)
        res = self._call({
            "jsonrpc": "2.0",
            "id": 30,
            "method": "tools/call",
            "params": {"name": "tokens_quota_status", "arguments": {}},
        })
        self._assert_no_leaks(res)
        data = res["result"]["structuredContent"]
        self.assertTrue(data["read_only_cache"])
        by_src = {row["source"]: row for row in data["sources"]}
        self.assertEqual(by_src["claude"]["status"], "current")
        self.assertEqual(by_src["claude"]["signal"], "official")
        self.assertEqual(len(by_src["claude"]["windows"]), 2)
        self.assertEqual(by_src["codex"]["status"], "current")
        self.assertEqual(by_src["codex"]["signal"], "official")
        self.assertEqual(by_src["codex"]["windows"][0]["used_percent"], 41.0)
        self.assertEqual(by_src["antigravity"]["status"], "current")
        self.assertEqual(by_src["antigravity"]["windows"][0]["used_percent"], 22.0)
        self.assertEqual(by_src["gemini"]["status"], "unavailable")
        self.assertEqual(by_src["opencode"]["status"], "unavailable")

        filtered = self._call({
            "jsonrpc": "2.0",
            "id": 31,
            "method": "tools/call",
            "params": {"name": "tokens_quota_status", "arguments": {"source": "codex"}},
        })
        self.assertEqual(len(filtered["result"]["structuredContent"]["sources"]), 1)
        self.assertEqual(before, _snapshot_dir(self.cache))

    def test_pricing_status_present_and_missing(self):
        res = self._call({
            "jsonrpc": "2.0",
            "id": 40,
            "method": "tools/call",
            "params": {"name": "tokens_pricing_status", "arguments": {}},
        })
        self._assert_no_leaks(res)
        data = res["result"]["structuredContent"]
        self.assertTrue(data["cache_present"])
        self.assertIsNotNone(data["fetched_at"])
        self.assertEqual(data["sources"], ["official"])
        self.assertEqual(data["total_cached_models"], 1)
        self.assertGreater(data["bundled_official_model_count"], 0)
        self.assertEqual(data["user_overrides_count"], 0)
        self.assertEqual(data["user_free_overrides_count"], 0)
        self.assertNotIn("path", data)

        (self.cache / pricing_catalog.CACHE_NAME).unlink()
        missing = self._call({
            "jsonrpc": "2.0",
            "id": 41,
            "method": "tools/call",
            "params": {"name": "tokens_pricing_status", "arguments": {}},
        })
        missing_data = missing["result"]["structuredContent"]
        self.assertFalse(missing_data["cache_present"])
        self.assertIsNone(missing_data["fetched_at"])
        self.assertEqual(missing_data["total_cached_models"], 0)
        self.assertGreater(missing_data["bundled_official_model_count"], 0)
        self.assertEqual(missing_data["user_overrides_count"], 0)
        self.assertEqual(missing_data["user_free_overrides_count"], 0)
        self.assertNotIn("path", missing_data)

    def test_ndjson_and_content_length_framing(self):
        ndjson_in = (
            b"\n"
            + json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}).encode("utf-8") + b"\n"
            + json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}).encode("utf-8") + b"\n"
            + json.dumps({"jsonrpc": "2.0", "id": 2, "method": "ping"}).encode("utf-8") + b"\n"
            + b"{bad-json\n"
        )
        out_buf = io.BytesIO()
        err_buf = io.StringIO()
        rc = mcp_server.serve_stdio(in_stream=io.BytesIO(ndjson_in), out_stream=out_buf, err_stream=err_buf)
        self.assertEqual(rc, 0)
        self.assertEqual(err_buf.getvalue(), "")
        lines = [json.loads(line.decode("utf-8")) for line in out_buf.getvalue().splitlines()]
        self.assertEqual(len(lines), 3)
        self.assertEqual(lines[0]["id"], 1)
        self.assertEqual(lines[1]["id"], 2)
        self.assertEqual(lines[2]["error"]["code"], -32700)

        # Content-Length framing including multi-byte UTF-8 characters.
        cl_in = (
            _frame_content_length({
                "jsonrpc": "2.0",
                "id": "utf8-测试",
                "method": "initialize",
                "params": {"protocolVersion": "2024-11-05"},
            })
            + _frame_content_length({"jsonrpc": "2.0", "method": "notifications/initialized"})
            + _frame_content_length({"jsonrpc": "2.0", "id": 9, "method": "tools/list"})
            + _frame_content_length({"jsonrpc": "2.0", "id": 10, "method": "resources/list"})
            + _frame_content_length({
                "jsonrpc": "2.0",
                "id": 11,
                "method": "resources/read",
                "params": {"uri": "tokens://summary/today"},
            })
            + _frame_content_length({"jsonrpc": "2.0", "id": 12, "method": "prompts/list"})
            + _frame_content_length({
                "jsonrpc": "2.0",
                "id": 13,
                "method": "prompts/get",
                "params": {"name": "weekly-spend-review", "arguments": {"lang": "zh"}},
            })
            + _frame_content_length({
                "jsonrpc": "2.0",
                "id": 14,
                "method": "tools/call",
                "params": {"name": "tokens_compare_models", "arguments": {"to": "claude-sonnet-4.6", "period": "week"}},
            })
        )
        cl_out = io.BytesIO()
        rc2 = mcp_server.serve_stdio(in_stream=io.BytesIO(cl_in), out_stream=cl_out, err_stream=io.StringIO())
        self.assertEqual(rc2, 0)
        cl_msgs = _parse_content_length_stream(cl_out.getvalue())
        self.assertEqual(len(cl_msgs), 7)
        self.assertEqual(cl_msgs[0]["id"], "utf8-测试")
        self.assertEqual(len(cl_msgs[1]["result"]["tools"]), 9)
        self.assertEqual(len(cl_msgs[2]["result"]["resources"]), 8)
        today_payload = json.loads(cl_msgs[3]["result"]["contents"][0]["text"])
        self.assertEqual(today_payload["period"], "day")
        self.assertEqual(len(cl_msgs[4]["result"]["prompts"]), 4)
        self.assertIn("复盘", cl_msgs[5]["result"]["messages"][0]["content"]["text"])
        self.assertFalse(cl_msgs[6]["result"]["isError"])
        self.assertEqual(cl_msgs[6]["result"]["structuredContent"]["target_model"], "claude-sonnet-4.6")
        self._assert_no_leaks(cl_msgs)

        # Truncated Content-Length body emits -32700 cleanly.
        trunc_out = io.BytesIO()
        mcp_server.serve_stdio(
            in_stream=io.BytesIO(b"Content-Length: 50\r\n\r\n{}"),
            out_stream=trunc_out,
            err_stream=io.StringIO(),
        )
        trunc_msgs = _parse_content_length_stream(trunc_out.getvalue())
        self.assertEqual(trunc_msgs[0]["error"]["code"], -32700)

    def test_budget_status_configured_unconfigured_validation_and_privacy(self):
        from tokens_cli import budget_cli

        # Unconfigured budget still returns honest spend, burn rate, and no local path.
        before = _snapshot_dir(self.cache)
        unconf = self._call({
            "jsonrpc": "2.0",
            "id": 50,
            "method": "tools/call",
            "params": {"name": "tokens_budget_status", "arguments": {}},
        })
        self._assert_no_leaks(unconf)
        self.assertFalse(unconf["result"]["isError"])
        udata = unconf["result"]["structuredContent"]
        self.assertFalse(udata["configured"])
        self.assertNotIn("config_path", udata)
        self.assertIsNone(udata["monthly_usd"])
        self.assertIsNone(udata["daily_usd"])
        self.assertGreater(udata["month_spent_usd"], 0)
        self.assertGreater(udata["daily_burn_usd"], 0)
        self.assertGreater(udata["projected_month_usd"], 0)
        self.assertIn("projected_cap_day", udata)
        self.assertIn("days_until_cap", udata)
        self.assertIsNone(udata["projected_cap_day"])
        self.assertIsNone(udata["days_until_cap"])
        self.assertIsInstance(udata["by_source"], list)
        self.assertGreater(len(udata["by_source"]), 0)
        for row in udata["by_source"]:
            self.assertEqual(
                {"source", "spent_usd", "share_pct", "priced_tokens", "unpriced_tokens"},
                set(row.keys()),
            )
        self.assertEqual(udata["unpriced_tokens"], 500 if self.now_dt.day > 1 else 0)

        # Configure budget and query with source filter & explicit timezone.
        budget_cli.update_budget(
            monthly_usd=100.0,
            daily_usd=10.0,
            warn_percent=80,
            cache_dir=str(self.cache),
            now=self.now_dt,
        )
        snap_after_set = _snapshot_dir(self.cache)

        conf = self._call({
            "jsonrpc": "2.0",
            "id": 51,
            "method": "tools/call",
            "params": {"name": "tokens_budget_status", "arguments": {"timezone": "UTC", "source": "claude"}},
        })
        self._assert_no_leaks(conf)
        cdata = conf["result"]["structuredContent"]
        self.assertTrue(cdata["configured"])
        self.assertNotIn("config_path", cdata)
        self.assertEqual(cdata["timezone"], "UTC")
        self.assertEqual(cdata["source_filter"], "claude")
        self.assertEqual(cdata["monthly_usd"], 100.0)
        self.assertEqual(cdata["daily_usd"], 10.0)
        self.assertEqual(cdata["warn_percent"], 80)
        self.assertIsNotNone(cdata["month_percent"])
        self.assertIsNotNone(cdata["daily_percent"])
        self.assertIn("projected_cap_day", cdata)
        self.assertIn("days_until_cap", cdata)
        self.assertEqual([row["source"] for row in cdata["by_source"]], ["claude"])
        self.assertEqual(snap_after_set, _snapshot_dir(self.cache))

        # Validation errors -> isError: True
        for bad_args in (
            {"timezone": "Mars/Olympus"},
            {"timezone": ""},
            {"timezone": 123},
            {"source": "nonexistent"},
            {"extra": True},
        ):
            bad = self._call({
                "jsonrpc": "2.0",
                "id": 52,
                "method": "tools/call",
                "params": {"name": "tokens_budget_status", "arguments": bad_args},
            })
            self.assertTrue(bad["result"]["isError"], bad_args)

        # Confirm unconfigured snapshot was untouched before set.
        self.assertEqual(set(before.keys()) | {budget_cli.CACHE_NAME}, set(snap_after_set.keys()))

    def test_budget_status_per_tool_parity_and_no_config_path(self):
        from tokens_cli import budget_cli

        budget_cli.update_budget(
            monthly_usd=100.0,
            tool_monthly_usd={"claude": 0.0001, "codex": 50.0},
            cache_dir=str(self.cache),
            now=self.now_dt,
        )
        snap = _snapshot_dir(self.cache)

        # Tool call without source filter returns both configured tools.
        res_all = self._call({
            "jsonrpc": "2.0",
            "id": 53,
            "method": "tools/call",
            "params": {"name": "tokens_budget_status", "arguments": {}},
        })
        self._assert_no_leaks(res_all)
        self.assertFalse(res_all["result"]["isError"])
        data = res_all["result"]["structuredContent"]
        self.assertNotIn("config_path", data)
        self.assertEqual(data["tool_monthly_usd"], {"claude": 0.0001, "codex": 50.0})
        self.assertEqual([row["source"] for row in data["tool_budgets"]], ["claude", "codex"])
        claude_row = data["tool_budgets"][0]
        self.assertEqual(
            {"source", "limit_usd", "spent_usd", "percent", "warn", "over", "unpriced_tokens"},
            set(claude_row.keys()),
        )
        self.assertTrue(claude_row["over"])
        self.assertTrue(data["warn"])

        # Tool call with source filter evaluates only that tool's cap.
        res_codex = self._call({
            "jsonrpc": "2.0",
            "id": 54,
            "method": "tools/call",
            "params": {"name": "tokens_budget_status", "arguments": {"source": "codex"}},
        })
        self._assert_no_leaks(res_codex)
        codex_data = res_codex["result"]["structuredContent"]
        self.assertNotIn("config_path", codex_data)
        self.assertEqual([row["source"] for row in codex_data["tool_budgets"]], ["codex"])
        self.assertFalse(codex_data["tool_budgets"][0]["over"])

        # Resource tokens://budget/status exposes identical additive keys and strips config_path.
        res_uri = self._call({
            "jsonrpc": "2.0",
            "id": 55,
            "method": "resources/read",
            "params": {"uri": "tokens://budget/status"},
        })
        self._assert_no_leaks(res_uri)
        uri_data = json.loads(res_uri["result"]["contents"][0]["text"])
        self.assertNotIn("config_path", uri_data)
        self.assertEqual(uri_data["tool_monthly_usd"], {"claude": 0.0001, "codex": 50.0})
        self.assertEqual([row["source"] for row in uri_data["tool_budgets"]], ["claude", "codex"])

        # Strictly read-only.
        self.assertEqual(snap, _snapshot_dir(self.cache))

    def test_audit_is_private_by_default_and_readonly(self):
        before = _snapshot_dir(self.cache)
        for period in ("day", "week", "month", "bad"):
            res = self._call({
                "jsonrpc": "2.0", "id": 66, "method": "tools/call",
                "params": {"name": "tokens_cost_audit", "arguments": {"period": period}},
            })
            self._assert_no_leaks(res)
            self.assertEqual(res["result"]["isError"], period == "bad", res)
            if period != "bad":
                data = res["result"]["structuredContent"]
                self.assertEqual(data["period"], period)
                self.assertIn("findings", data)
                self.assertIn("unpriced_tokens", data["metrics"])
        self.assertEqual(before, _snapshot_dir(self.cache))

    def test_period_diff_windows_source_timezone_anonymize_and_privacy(self):
        before = _snapshot_dir(self.cache)

        for period in ("day", "week", "month"):
            res = self._call({
                "jsonrpc": "2.0",
                "id": 60,
                "method": "tools/call",
                "params": {"name": "tokens_period_diff", "arguments": {"period": period}},
            })
            self._assert_no_leaks(res)
            self.assertFalse(res["result"]["isError"])
            data = res["result"]["structuredContent"]
            self.assertEqual(data["period"], period)
            self.assertIn("metrics", data)
            self.assertIn("sources", data)
            self.assertIn("models", data)
            self.assertIn("unpriced_tokens", data["metrics"])
            self.assertIn("cache_hit_rate", data["metrics"])

        # day window: today has claude (1800) + codex (1100) = 2900; yesterday has claude (500 unpriced).
        day_res = self._call({
            "jsonrpc": "2.0",
            "id": 61,
            "method": "tools/call",
            "params": {"name": "tokens_period_diff", "arguments": {"period": "day", "source": "claude", "timezone": "UTC"}},
        })
        self._assert_no_leaks(day_res)
        day_data = day_res["result"]["structuredContent"]
        self.assertEqual(day_data["metrics"]["total_tokens"]["current"], 1800)
        self.assertEqual(day_data["metrics"]["total_tokens"]["previous"], 500)
        self.assertEqual(day_data["metrics"]["unpriced_tokens"]["previous"], 500)
        self.assertEqual(day_data["sources_filter"], ["claude"])
        self.assertEqual(day_data["timezone"], "UTC")

        # anonymize=True must pseudonymize both model and label in movers list.
        anon_res = self._call({
            "jsonrpc": "2.0",
            "id": 62,
            "method": "tools/call",
            "params": {"name": "tokens_period_diff", "arguments": {"period": "week", "anonymize": True}},
        })
        self._assert_no_leaks(anon_res)
        anon_data = anon_res["result"]["structuredContent"]
        self.assertTrue(anon_data["anonymized"])
        self.assertGreater(len(anon_data["models"]), 0)
        for row in anon_data["models"]:
            self.assertTrue(row["model"].startswith("Model-"), row)
            self.assertTrue(row["label"].startswith("Model-"), row)
        dumped_anon = json.dumps(anon_data, ensure_ascii=False)
        self.assertNotIn("claude-sonnet-4.6", dumped_anon)
        self.assertNotIn("gpt-5.3-codex", dumped_anon)

        # Validation errors -> isError: True
        for bad_args in (
            {"period": "all"},
            {"period": "year"},
            {"source": "bogus"},
            {"timezone": "Mars/Olympus"},
            {"anonymize": "yes"},
            {"extra": 1},
        ):
            bad = self._call({
                "jsonrpc": "2.0",
                "id": 63,
                "method": "tools/call",
                "params": {"name": "tokens_period_diff", "arguments": bad_args},
            })
            self.assertTrue(bad["result"]["isError"], bad_args)

        # Fixed-offset config.TZ (e.g. UTC+08:00) must not crash diff_cli ZoneInfo lookup.
        with mock.patch.object(config, "TZ", timezone(timedelta(hours=8))):
            offset_res = self._call({
                "jsonrpc": "2.0",
                "id": 64,
                "method": "tools/call",
                "params": {"name": "tokens_period_diff", "arguments": {"period": "week"}},
            })
            self.assertFalse(offset_res["result"]["isError"], offset_res)
            self.assertEqual(offset_res["result"]["structuredContent"]["period"], "week")

        self.assertEqual(before, _snapshot_dir(self.cache))

    def test_resources_list_read_errors_and_privacy(self):
        from tokens_cli import budget_cli

        budget_cli.update_budget(
            monthly_usd=80.0,
            daily_usd=8.0,
            warn_percent=75,
            cache_dir=str(self.cache),
            now=self.now_dt,
        )
        before = _snapshot_dir(self.cache)

        # Invalid params type on resources/list -> -32602
        bad_list = self._call({"jsonrpc": "2.0", "id": 70, "method": "resources/list", "params": []})
        self.assertEqual(bad_list["error"]["code"], -32602)

        listed = self._call({"jsonrpc": "2.0", "id": 71, "method": "resources/list"})
        resources = listed["result"]["resources"]
        uris = [r["uri"] for r in resources]
        self.assertEqual(
            uris,
            [
                "tokens://summary/today",
                "tokens://summary/week",
                "tokens://summary/month",
                "tokens://budget/status",
                "tokens://models/top",
                "tokens://pricing/health",
                "tokens://pricing/coverage",
                "tokens://projects/top",
            ],
        )
        for res_def in resources:
            self.assertEqual(res_def["mimeType"], "application/json")

        # Read all 8 resources and verify schema + zero leaks.
        payloads = {}
        for idx, uri in enumerate(uris, start=1):
            resp = self._call({
                "jsonrpc": "2.0",
                "id": 71 + idx,
                "method": "resources/read",
                "params": {"uri": uri},
            })
            self._assert_no_leaks(resp)
            self.assertNotIn("error", resp, resp)
            contents = resp["result"]["contents"]
            self.assertEqual(len(contents), 1)
            self.assertEqual(contents[0]["uri"], uri)
            self.assertEqual(contents[0]["mimeType"], "application/json")
            payloads[uri] = json.loads(contents[0]["text"])

        today = payloads["tokens://summary/today"]
        self.assertEqual(today["period"], "day")
        self.assertEqual(today["requests"], 2)  # claude today + codex today
        self.assertIsNotNone(today["cache_hit_rate"])
        self.assertGreater(today["cost_usd"], 0)

        week = payloads["tokens://summary/week"]
        self.assertEqual(week["period"], "week")
        self.assertEqual(week["requests"], 3)
        self.assertIsNotNone(week["cache_hit_rate"])

        month = payloads["tokens://summary/month"]
        self.assertEqual(month["period"], "month")
        self.assertEqual(month["requests"], 3)
        self.assertIsNotNone(month["cache_hit_rate"])
        self.assertEqual(set(today.keys()), set(month.keys()))

        budget = payloads["tokens://budget/status"]
        self.assertTrue(budget["configured"])
        self.assertEqual(budget["monthly_usd"], 80.0)
        self.assertEqual(budget["daily_usd"], 8.0)
        self.assertIn("projected_cap_day", budget)
        self.assertIn("days_until_cap", budget)
        self.assertIsInstance(budget["by_source"], list)
        self.assertGreater(len(budget["by_source"]), 0)
        self.assertNotIn("config_path", budget)

        models_top = payloads["tokens://models/top"]
        self.assertEqual(models_top["period"], "month")
        self.assertEqual(models_top["requests"], 3)
        model_names = {m["model"] for m in models_top["models"]}
        self.assertIn("claude-sonnet-4.6", model_names)
        self.assertIn("gpt-5.3-codex", model_names)
        for m in models_top["models"]:
            self.assertIn("priced", m)
            self.assertIn("cost_usd", m)

        health = payloads["tokens://pricing/health"]
        health_text = json.dumps(health, ensure_ascii=False)
        self.assertEqual(health["catalog_schema"], pricing_catalog.CATALOG_SCHEMA)
        self.assertTrue(health["cache_present"])
        self.assertEqual(health["total_cached_models"], 1)
        self.assertGreater(health["bundled_official_model_count"], 0)
        self.assertEqual(health["user_overrides_count"], 0)
        self.assertEqual(health["user_free_overrides_count"], 0)
        self.assertEqual(health["unpriced_model_count"], 1)
        self.assertEqual(health["unpriced_models"], ["synthetic-unpriced-alpha"])
        self.assertEqual(health["unpriced_tokens"], 500)
        self.assertNotIn("path", health)
        self.assertNotIn("http://", health_text)
        self.assertNotIn("https://", health_text)

        coverage = payloads["tokens://pricing/coverage"]
        coverage_text = json.dumps(coverage, ensure_ascii=False, allow_nan=False)
        self.assertEqual(coverage["schema_version"], 1)
        self.assertFalse(coverage["demo"])
        self.assertEqual(coverage["days"], 30)
        self.assertIsNone(coverage["sources_filter"])
        self.assertFalse(coverage["unpriced_only"])
        self.assertTrue(coverage["catalog_cached"])
        self.assertEqual(coverage["totals"]["tokens"], 1800 + 500 + 1100)
        self.assertEqual(coverage["totals"]["priced_tokens"], 2900)
        self.assertEqual(coverage["totals"]["unpriced_tokens"], 500)
        self.assertEqual(coverage["totals"]["unpriced_model_count"], 1)
        self.assertEqual(
            set(coverage["tiers"].keys()),
            {"override", "official", "catalog", "estimate", "free", "unpriced"},
        )
        self.assertFalse(coverage["models_truncated"])
        self.assertEqual(coverage["total_model_rows"], len(coverage["models"]))
        self.assertNotIn("path", coverage)
        self.assertNotIn("cache_path", coverage)
        self.assertNotIn("config_path", coverage)
        self.assertNotIn("http://", coverage_text)
        self.assertNotIn("https://", coverage_text)

        projects_top = payloads["tokens://projects/top"]
        projects_top_text = json.dumps(projects_top, ensure_ascii=False)
        self.assertEqual(projects_top["period"], "week")
        self.assertEqual(projects_top["sort"], "cost")
        self.assertEqual(projects_top["limit"], 10)
        self.assertTrue(projects_top["anonymized"])
        self.assertEqual(projects_top["sources_filter"], [])
        self.assertGreater(len(projects_top["projects"]), 0)
        for forbidden in (
            "codex-repo",
            '"repo"',
            "claude-sonnet-4.6",
            "gpt-5.3-codex",
            "synthetic-unpriced-alpha",
            '"claude"',
            '"codex"',
        ):
            self.assertNotIn(forbidden, projects_top_text)
        for row in projects_top["projects"]:
            self.assertTrue(row["unassigned"] or row["project"].startswith("project-"), row)
            self.assertTrue(row["top_tool"].startswith("tool-"), row)
            self.assertTrue(row["top_model"].startswith("model-"), row)
            self.assertIsInstance(row["sessions"], int)

        # Unknown / malformed / non-string URIs -> -32602
        for bad_params in (
            "bad",
            {},
            {"uri": ""},
            {"uri": "   "},
            {"uri": 123},
            {"uri": None},
            {"uri": "tokens://unknown/resource"},
            {"uri": f"file://{self.home}/secret"},
        ):
            err = self._call({
                "jsonrpc": "2.0",
                "id": 79,
                "method": "resources/read",
                "params": bad_params,
            })
            self.assertEqual(err["error"]["code"], -32602, bad_params)
            self._assert_no_leaks(err)
            self.assertNotIn("Traceback", err["error"]["message"])

        self.assertEqual(before, _snapshot_dir(self.cache))

    def test_prompts_list_get_bilingual_errors_and_privacy(self):
        from tokens_cli import compare_cli, outcomes

        before = _snapshot_dir(self.cache)
        rates_table = outcomes._reference_rates()
        target_model = next(m for m in compare_cli.DEFAULT_BASKET if m in rates_table)

        bad_list = self._call({"jsonrpc": "2.0", "id": 80, "method": "prompts/list", "params": "bad"})
        self.assertEqual(bad_list["error"]["code"], -32602)

        listed = self._call({"jsonrpc": "2.0", "id": 81, "method": "prompts/list"})
        prompts = listed["result"]["prompts"]
        self.assertEqual(
            [p["name"] for p in prompts],
            ["weekly-spend-review", "model-switch-advisor", "budget-health-check", "project-spend-breakdown"],
        )

        # weekly-spend-review (en default + zh + explicit period)
        for args, expected_needle in (
            ({}, "Aggregate Summary"),
            ({"lang": "en", "period": "month"}, "Period-over-Period Diff"),
            ({"lang": "zh", "period": "day"}, "聚合用量摘要"),
        ):
            res = self._call({
                "jsonrpc": "2.0",
                "id": 82,
                "method": "prompts/get",
                "params": {"name": "weekly-spend-review", "arguments": args},
            })
            self._assert_no_leaks(res)
            self.assertNotIn("error", res, res)
            msg = res["result"]["messages"][0]
            self.assertEqual(msg["role"], "user")
            self.assertEqual(msg["content"]["type"], "text")
            self.assertIn(expected_needle, msg["content"]["text"])
            self.assertNotIn("config_path", msg["content"]["text"])

        # model-switch-advisor (without and with target_model, en + zh)
        for args, expected_needle in (
            ({}, "benchmark_candidates"),
            ({"lang": "zh"}, "基准候选"),
            ({"target_model": target_model, "period": "week", "lang": "en"}, target_model),
            ({"target_model": target_model, "period": "month", "lang": "zh"}, "离线成本模拟"),
        ):
            res = self._call({
                "jsonrpc": "2.0",
                "id": 83,
                "method": "prompts/get",
                "params": {"name": "model-switch-advisor", "arguments": args},
            })
            self._assert_no_leaks(res)
            self.assertNotIn("error", res, res)
            text = res["result"]["messages"][0]["content"]["text"]
            self.assertIn(expected_needle, text)
            self.assertNotIn("http://", text)
            self.assertNotIn("https://", text)

        # budget-health-check (en + zh)
        for args, expected_needle in (
            ({}, "Budget Status"),
            ({"lang": "zh"}, "预算状态"),
        ):
            res = self._call({
                "jsonrpc": "2.0",
                "id": 84,
                "method": "prompts/get",
                "params": {"name": "budget-health-check", "arguments": args},
            })
            self._assert_no_leaks(res)
            self.assertNotIn("error", res, res)
            text = res["result"]["messages"][0]["content"]["text"]
            self.assertIn(expected_needle, text)
            self.assertNotIn("config_path", text)

        # project-spend-breakdown (en default anonymized + zh + anonymize=false basename only)
        for args, expected_needle, expect_anon in (
            ({}, "Project Spend Breakdown", True),
            ({"lang": "zh", "period": "month"}, "项目花费分布", True),
            ({"lang": "en", "period": "week", "anonymize": "false"}, '"project": "repo"', False),
            ({"lang": "zh", "period": "week", "anonymize": False}, '"project": "repo"', False),
        ):
            res = self._call({
                "jsonrpc": "2.0",
                "id": 84,
                "method": "prompts/get",
                "params": {"name": "project-spend-breakdown", "arguments": args},
            })
            self._assert_no_leaks(res)
            self.assertNotIn("error", res, res)
            text = res["result"]["messages"][0]["content"]["text"]
            self.assertIn(expected_needle, text)
            self.assertNotIn("/synthetic/", text)
            if expect_anon:
                self.assertNotIn('"project": "repo"', text)
                self.assertNotIn("claude-sonnet-4.6", text)
                self.assertNotIn("gpt-5.3-codex", text)

        # Invalid prompt name or invalid arguments -> -32602 (never echo untrusted input)
        sentinel = "SENTINEL_UNTRUSTED_9988"
        for bad_params in (
            "bad",
            {},
            {"name": ""},
            {"name": 123},
            {"name": "weekly-spend-review", "arguments": []},
            {"name": "does-not-exist", "arguments": {}},
            {"name": f"bad-{sentinel}", "arguments": {}},
            {"name": "weekly-spend-review", "arguments": {"lang": "fr"}},
            {"name": "weekly-spend-review", "arguments": {"period": "all"}},
            {"name": "weekly-spend-review", "arguments": {"extra": 1}},
            {"name": "model-switch-advisor", "arguments": {"target_model": ""}},
            {"name": "model-switch-advisor", "arguments": {"target_model": "nonexistent-model-xyz"}},
            {"name": "model-switch-advisor", "arguments": {"period": "year"}},
            {"name": "budget-health-check", "arguments": {"lang": "jp"}},
            {"name": "budget-health-check", "arguments": {"period": "week"}},
            {"name": "project-spend-breakdown", "arguments": {"period": "year"}},
            {"name": "project-spend-breakdown", "arguments": {"lang": f"fr-{sentinel}"}},
            {"name": "project-spend-breakdown", "arguments": {"anonymize": "yes"}},
            {"name": "project-spend-breakdown", "arguments": {"anonymize": 1}},
            {"name": "project-spend-breakdown", "arguments": {f"extra_{sentinel}": 1}},
        ):
            err = self._call({
                "jsonrpc": "2.0",
                "id": 85,
                "method": "prompts/get",
                "params": bad_params,
            })
            self.assertEqual(err["error"]["code"], -32602, bad_params)
            self.assertNotIn(sentinel, err["error"]["message"])
            self._assert_no_leaks(err)

        self.assertEqual(before, _snapshot_dir(self.cache))

    def test_compare_models_tool_filters_unpriced_errors_and_privacy(self):
        from tokens_cli import compare_cli, outcomes

        before = _snapshot_dir(self.cache)
        rates_table = outcomes._reference_rates()
        target_model = next(m for m in compare_cli.DEFAULT_BASKET if m in rates_table)

        # Valid target model across all week workload.
        res = self._call({
            "jsonrpc": "2.0",
            "id": 90,
            "method": "tools/call",
            "params": {"name": "tokens_compare_models", "arguments": {"to": target_model, "period": "week"}},
        })
        self._assert_no_leaks(res)
        self.assertFalse(res["result"]["isError"], res)
        data = res["result"]["structuredContent"]
        self.assertEqual(data["target_model"], target_model)
        self.assertIsNone(data["from_model"])
        self.assertEqual(data["workload"]["requests"], 3)
        self.assertEqual(data["workload"]["actual_unpriced_tokens"], 500)
        self.assertEqual(len(data["models"]), 1)
        self.assertTrue(data["models"][0]["known"])
        self.assertIsNotNone(data["models"][0]["simulated_cost_usd"])

        # Filter by from_model (priced source model) + source + timezone.
        filt = self._call({
            "jsonrpc": "2.0",
            "id": 91,
            "method": "tools/call",
            "params": {
                "name": "tokens_compare_models",
                "arguments": {
                    "to": target_model,
                    "from_model": "claude-sonnet-4.6",
                    "period": "all",
                    "source": "claude",
                    "timezone": "UTC",
                },
            },
        })
        self._assert_no_leaks(filt)
        self.assertFalse(filt["result"]["isError"], filt)
        fdata = filt["result"]["structuredContent"]
        self.assertEqual(fdata["from_model"], "claude-sonnet-4.6")
        self.assertEqual(fdata["timezone"], "UTC")
        self.assertEqual(fdata["sources_filter"], ["claude"])
        self.assertEqual(fdata["workload"]["requests"], 2)  # today + 45d ago
        self.assertEqual(fdata["workload"]["actual_models"], ["claude-sonnet-4.6"])
        self.assertEqual(fdata["workload"]["actual_unpriced_tokens"], 0)
        self.assertIsNotNone(fdata["models"][0]["delta_usd"])

        # Unpriced workload honesty: actual_cost_usd/delta_usd/delta_pct must be None.
        unpriced = self._call({
            "jsonrpc": "2.0",
            "id": 92,
            "method": "tools/call",
            "params": {
                "name": "tokens_compare_models",
                "arguments": {
                    "to": target_model,
                    "from_model": "synthetic-unpriced-alpha",
                    "period": "week",
                },
            },
        })
        self._assert_no_leaks(unpriced)
        self.assertFalse(unpriced["result"]["isError"], unpriced)
        udata = unpriced["result"]["structuredContent"]
        self.assertEqual(udata["workload"]["requests"], 1)
        self.assertIsNone(udata["workload"]["actual_cost_usd"])
        self.assertEqual(udata["workload"]["actual_unpriced_tokens"], 500)
        self.assertIsNone(udata["models"][0]["delta_usd"])
        self.assertIsNone(udata["models"][0]["delta_pct"])

        # Unknown target model and validation errors -> isError: True
        for bad_args in (
            {},
            {"to": ""},
            {"to": "   "},
            {"to": "unknown-fantasy-model-999"},
            {"to": target_model, "from_model": ""},
            {"to": target_model, "period": "year"},
            {"to": target_model, "source": "bogus"},
            {"to": target_model, "timezone": "Mars/Olympus"},
            {"to": target_model, "extra": 1},
        ):
            bad = self._call({
                "jsonrpc": "2.0",
                "id": 93,
                "method": "tools/call",
                "params": {"name": "tokens_compare_models", "arguments": bad_args},
            })
            self.assertTrue(bad["result"]["isError"], bad_args)
            self._assert_no_leaks(bad)

        # Fixed-offset config.TZ must not crash compare_cli ZoneInfo lookup.
        with mock.patch.object(config, "TZ", timezone(timedelta(hours=8))):
            offset_res = self._call({
                "jsonrpc": "2.0",
                "id": 94,
                "method": "tools/call",
                "params": {"name": "tokens_compare_models", "arguments": {"to": target_model, "period": "week"}},
            })
            self.assertFalse(offset_res["result"]["isError"], offset_res)

        # Unknown target_model must not echo raw caller string in ToolArgumentError.
        raw_probe = "SENTINEL_UNSAFE\r\n\x00_TARGET_" + ("X" * 100)
        probe_res = self._call({
            "jsonrpc": "2.0",
            "id": 95,
            "method": "tools/call",
            "params": {"name": "tokens_compare_models", "arguments": {"to": raw_probe, "period": "week"}},
        })
        self.assertTrue(probe_res["result"]["isError"])
        err_text = probe_res["result"]["content"][0]["text"]
        self.assertNotIn("SENTINEL_UNSAFE", err_text)
        self.assertNotIn("\r", err_text)
        self.assertNotIn("\n", err_text)
        self.assertNotIn("\x00", err_text)

        # workload.actual_models entries must be sanitized & truncated to 120 chars.
        dirty_model = "bad\r\n\x00" + ("m" * 160)
        fake_report = {
            "models": [{"known": True}],
            "workload": {"actual_models": [dirty_model]},
        }
        with mock.patch("tokens_cli.compare_cli.build_compare", return_value=fake_report):
            sanitized = mcp_server._tool_compare_models(
                {"to": target_model, "period": "week"},
                now=datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc),
            )
        actual_models = sanitized["workload"]["actual_models"]
        self.assertEqual(len(actual_models), 1)
        self.assertLessEqual(len(actual_models[0]), 120)
        self.assertNotIn("\r", actual_models[0])
        self.assertNotIn("\n", actual_models[0])
        self.assertNotIn("\x00", actual_models[0])

        self.assertEqual(before, _snapshot_dir(self.cache))

    def test_pricing_overrides_reflected_in_status_health_summary_and_compare(self):
        from tokens_cli import outcomes, pricing_overrides

        outcomes._reference_rates._catalog_sig = None
        outcomes._reference_rates._cache = None

        # Set one --free override for the previously unpriced model in claude fixture
        # (yesterday: 400 input, 100 output -> 500 total tokens) and one custom rate override.
        pricing_overrides.set_override(
            "synthetic-unpriced-alpha",
            free=True,
            cache_dir=str(self.cache),
            now=self.now_dt,
        )
        pricing_overrides.set_override(
            "custom-synth-pro",
            input_rate="10.0",
            output_rate="20.0",
            cache_read="1.0",
            cache_write="2.0",
            cache_dir=str(self.cache),
            now=self.now_dt,
        )
        before = _snapshot_dir(self.cache)

        status_res = self._call({
            "jsonrpc": "2.0",
            "id": 100,
            "method": "tools/call",
            "params": {"name": "tokens_pricing_status", "arguments": {}},
        })
        self._assert_no_leaks(status_res)
        status_data = status_res["result"]["structuredContent"]
        self.assertEqual(status_data["user_overrides_count"], 2)
        self.assertEqual(status_data["user_free_overrides_count"], 1)
        self.assertNotIn("path", status_data)

        health_res = self._call({
            "jsonrpc": "2.0",
            "id": 101,
            "method": "resources/read",
            "params": {"uri": "tokens://pricing/health"},
        })
        self._assert_no_leaks(health_res)
        health_data = json.loads(health_res["result"]["contents"][0]["text"])
        self.assertEqual(health_data["user_overrides_count"], 2)
        self.assertEqual(health_data["user_free_overrides_count"], 1)
        self.assertEqual(health_data["unpriced_model_count"], 0)
        self.assertEqual(health_data["unpriced_tokens"], 0)
        self.assertNotIn("path", health_data)

        # tokens_usage_summary reflects the --free override immediately (0 unpriced, $0 cost for alpha).
        summary_res = self._call({
            "jsonrpc": "2.0",
            "id": 102,
            "method": "tools/call",
            "params": {"name": "tokens_usage_summary", "arguments": {"period": "week", "source": "claude"}},
        })
        self._assert_no_leaks(summary_res)
        summary_data = summary_res["result"]["structuredContent"]
        self.assertEqual(summary_data["pricing"]["unpriced_models"], 0)
        self.assertEqual(summary_data["pricing"]["unpriced_tokens"], 0)
        alpha_row = next(m for m in summary_data["top_models"] if m["model"] == "synthetic-unpriced-alpha")
        self.assertTrue(alpha_row["priced"])
        self.assertEqual(alpha_row["cost_usd"], 0.0)

        # tokens_compare_models replays synthetic-unpriced-alpha against custom-synth-pro override.
        # 400 input * $10/1M + 100 output * $20/1M = $0.004 + $0.002 = $0.006.
        cmp_res = self._call({
            "jsonrpc": "2.0",
            "id": 103,
            "method": "tools/call",
            "params": {
                "name": "tokens_compare_models",
                "arguments": {
                    "to": "custom-synth-pro",
                    "from_model": "synthetic-unpriced-alpha",
                    "period": "week",
                    "source": "claude",
                },
            },
        })
        self._assert_no_leaks(cmp_res)
        self.assertFalse(cmp_res["result"]["isError"], cmp_res)
        cmp_data = cmp_res["result"]["structuredContent"]
        self.assertEqual(cmp_data["workload"]["actual_cost_usd"], 0.0)
        self.assertEqual(cmp_data["workload"]["actual_unpriced_tokens"], 0)
        self.assertAlmostEqual(cmp_data["models"][0]["simulated_cost_usd"], 0.006, places=6)
        self.assertAlmostEqual(cmp_data["models"][0]["delta_usd"], 0.006, places=6)

        # Also test custom rate override applied directly to actual usage record.
        pricing_overrides.set_override(
            "synthetic-unpriced-alpha",
            input_rate="5.0",
            output_rate="10.0",
            cache_read="0.0",
            cache_write="0.0",
            cache_dir=str(self.cache),
            now=self.now_dt,
        )
        outcomes._reference_rates._catalog_sig = None
        outcomes._reference_rates._cache = None
        summary_custom = self._call({
            "jsonrpc": "2.0",
            "id": 104,
            "method": "tools/call",
            "params": {"name": "tokens_usage_summary", "arguments": {"period": "week", "source": "claude"}},
        })
        alpha_custom = next(
            m for m in summary_custom["result"]["structuredContent"]["top_models"]
            if m["model"] == "synthetic-unpriced-alpha"
        )
        # 400 * $5/1M + 100 * $10/1M = $0.002 + $0.001 = $0.003.
        self.assertTrue(alpha_custom["priced"])
        self.assertAlmostEqual(alpha_custom["cost_usd"], 0.003, places=6)

        # Snapshot check confirms MCP never modified pricing overrides file or cache.
        ov_before = before[pricing_overrides.CACHE_NAME]
        self.assertNotEqual(
            ov_before,
            (self.cache / pricing_overrides.CACHE_NAME).read_bytes(),
        )
        # Clean cache signature so subsequent tests see fresh state.
        outcomes._reference_rates._catalog_sig = None
        outcomes._reference_rates._cache = None

    def test_qwen_source_filtering_across_mcp_tools_and_month_resource(self):
        from tokens_cli import compare_cli, outcomes

        qwen_sess = self.qwen_home / "tmp" / f"proj-{PATH_CANARY}" / "chats" / f"session-{PATH_CANARY}.json"
        qwen_sess.parent.mkdir(parents=True, exist_ok=True)
        today_ts = self.now_dt.replace(hour=12, minute=0, second=0, microsecond=0).astimezone(timezone.utc)
        mid_ts = (self.now_dt - timedelta(days=15)).replace(
            hour=10, minute=0, second=0, microsecond=0
        ).astimezone(timezone.utc)
        old_ts = (self.now_dt - timedelta(days=45)).replace(
            hour=8, minute=0, second=0, microsecond=0
        ).astimezone(timezone.utc)
        qwen_sess.write_text(
            json.dumps({
                "sessionId": f"qwen-sess-{CANARY}",
                "cwd": f"/synthetic/{PATH_CANARY}/qwen-repo",
                "messages": [
                    {
                        "id": "q-u1",
                        "type": "user",
                        "timestamp": today_ts.isoformat().replace("+00:00", "Z"),
                        "content": f"secret qwen prompt {CANARY}",
                    },
                    {
                        "id": "q-m1",
                        "type": "gemini",
                        "timestamp": today_ts.isoformat().replace("+00:00", "Z"),
                        "model": "qwen3-coder-plus",
                        "content": f"secret qwen reply {CANARY}",
                        "tokens": {
                            "input": 1000,
                            "output": 200,
                            "cached": 400,
                            "thoughts": 50,
                            "tool": 0,
                            "total": 1250,
                        },
                    },
                    {
                        "id": "q-m2",
                        "type": "gemini",
                        "timestamp": mid_ts.isoformat().replace("+00:00", "Z"),
                        "model": "qwen3-coder-plus",
                        "content": f"secret mid qwen reply {CANARY}",
                        "tokens": {
                            "input": 600,
                            "output": 100,
                            "cached": 200,
                            "thoughts": 0,
                            "tool": 0,
                            "total": 700,
                        },
                    },
                    {
                        "id": "q-m3",
                        "type": "gemini",
                        "timestamp": old_ts.isoformat().replace("+00:00", "Z"),
                        "model": "qwen3-coder-plus",
                        "content": f"secret old qwen reply {CANARY}",
                        "tokens": {
                            "input": 5000,
                            "output": 1000,
                            "cached": 0,
                            "thoughts": 0,
                            "tool": 0,
                            "total": 6000,
                        },
                    },
                ],
            }),
            encoding="utf-8",
        )
        before = _snapshot_dir(self.cache)

        # tokens://summary/month includes today + yesterday (claude) + today (codex) + today & 15d ago (qwen) = 5;
        # excludes both 45d-ago records!
        month_res = self._call({
            "jsonrpc": "2.0",
            "id": 110,
            "method": "resources/read",
            "params": {"uri": "tokens://summary/month"},
        })
        self._assert_no_leaks(month_res)
        month_data = json.loads(month_res["result"]["contents"][0]["text"])
        self.assertEqual(month_data["period"], "month")
        self.assertEqual(month_data["requests"], 5)
        self.assertEqual(month_data["tokens"]["total"], 1800 + 500 + 1100 + 1250 + 700)
        self.assertEqual({row["source"] for row in month_data["by_source"]}, {"claude", "codex", "qwen"})
        self.assertIsNotNone(month_data["cache_hit_rate"])

        # 1. tokens_usage_summary filtered by qwen
        sum_res = self._call({
            "jsonrpc": "2.0",
            "id": 111,
            "method": "tools/call",
            "params": {"name": "tokens_usage_summary", "arguments": {"period": "month", "source": "qwen"}},
        })
        self._assert_no_leaks(sum_res)
        self.assertFalse(sum_res["result"]["isError"], sum_res)
        sum_data = sum_res["result"]["structuredContent"]
        self.assertEqual(sum_data["source_filter"], "qwen")
        self.assertEqual(sum_data["requests"], 2)
        self.assertEqual(sum_data["tokens"]["total"], 1950)
        self.assertEqual([row["source"] for row in sum_data["by_source"]], ["qwen"])

        # 2. tokens_daily_usage filtered by qwen
        daily_res = self._call({
            "jsonrpc": "2.0",
            "id": 112,
            "method": "tools/call",
            "params": {"name": "tokens_daily_usage", "arguments": {"days": 7, "source": "qwen"}},
        })
        self._assert_no_leaks(daily_res)
        self.assertFalse(daily_res["result"]["isError"], daily_res)
        daily_data = daily_res["result"]["structuredContent"]
        self.assertEqual(daily_data["source_filter"], "qwen")
        self.assertEqual(daily_data["buckets"][-1]["requests"], 1)
        self.assertEqual(daily_data["buckets"][-1]["total_tokens"], 1250)

        # 3. tokens_period_diff filtered by qwen
        diff_res = self._call({
            "jsonrpc": "2.0",
            "id": 113,
            "method": "tools/call",
            "params": {"name": "tokens_period_diff", "arguments": {"period": "month", "source": "qwen"}},
        })
        self._assert_no_leaks(diff_res)
        self.assertFalse(diff_res["result"]["isError"], diff_res)
        diff_data = diff_res["result"]["structuredContent"]
        self.assertEqual(diff_data["sources_filter"], ["qwen"])
        self.assertEqual(diff_data["metrics"]["total_tokens"]["current"], 1950)
        self.assertEqual(diff_data["metrics"]["total_tokens"]["previous"], 6000)

        # 4. tokens_compare_models filtered by qwen
        rates_table = outcomes._reference_rates()
        target_model = next(m for m in compare_cli.DEFAULT_BASKET if m in rates_table)
        cmp_res = self._call({
            "jsonrpc": "2.0",
            "id": 114,
            "method": "tools/call",
            "params": {
                "name": "tokens_compare_models",
                "arguments": {"to": target_model, "period": "month", "source": "qwen"},
            },
        })
        self._assert_no_leaks(cmp_res)
        self.assertFalse(cmp_res["result"]["isError"], cmp_res)
        cmp_data = cmp_res["result"]["structuredContent"]
        self.assertEqual(cmp_data["sources_filter"], ["qwen"])
        self.assertEqual(cmp_data["workload"]["requests"], 2)

        # 5. tokens_cost_audit filtered by qwen
        audit_res = self._call({
            "jsonrpc": "2.0",
            "id": 115,
            "method": "tools/call",
            "params": {"name": "tokens_cost_audit", "arguments": {"period": "month", "source": "qwen"}},
        })
        self._assert_no_leaks(audit_res)
        self.assertFalse(audit_res["result"]["isError"], audit_res)
        audit_data = audit_res["result"]["structuredContent"]
        self.assertEqual(audit_data["period"], "month")
        self.assertEqual(audit_data["metrics"]["total_tokens"]["current"], 1950)
        self.assertEqual(audit_data["metrics"]["total_tokens"]["previous"], 6000)

        self.assertEqual(before, _snapshot_dir(self.cache))

    def test_project_breakdown_defaults_filters_timezone_sanitization_and_readonly(self):
        # Add synthetic qwen fixture alongside claude and codex.
        qwen_sess = self.qwen_home / "tmp" / f"proj-{PATH_CANARY}" / "chats" / f"session-{PATH_CANARY}.json"
        qwen_sess.parent.mkdir(parents=True, exist_ok=True)
        today_ts = self.now_dt.replace(hour=12, minute=0, second=0, microsecond=0).astimezone(timezone.utc)
        qwen_sess.write_text(
            json.dumps({
                "sessionId": f"qwen-sess-{CANARY}",
                "cwd": f"/synthetic/{PATH_CANARY}/qwen-repo",
                "messages": [
                    {
                        "id": "qp-u1",
                        "type": "user",
                        "timestamp": today_ts.isoformat().replace("+00:00", "Z"),
                        "content": f"secret qwen prompt {CANARY}",
                    },
                    {
                        "id": "qp-m1",
                        "type": "gemini",
                        "timestamp": today_ts.isoformat().replace("+00:00", "Z"),
                        "model": "qwen3-coder-plus",
                        "content": f"secret qwen reply {CANARY}",
                        "tokens": {
                            "input": 1000,
                            "output": 200,
                            "cached": 400,
                            "thoughts": 50,
                            "tool": 0,
                            "total": 1250,
                        },
                    },
                ],
            }),
            encoding="utf-8",
        )
        before = _snapshot_dir(self.cache)
        orig_tz_env = os.environ.get("TZ")

        # 1. Default anonymize=True hides repo, tool, and model names.
        from tokens_cli import readers
        with mock.patch.object(readers, "read_all", wraps=readers.read_all) as read_spy:
            res_default = self._call({
                "jsonrpc": "2.0",
                "id": 120,
                "method": "tools/call",
                "params": {"name": "tokens_project_breakdown", "arguments": {}},
            })
        self.assertEqual(read_spy.call_args.kwargs.get("use_cache"), False)
        self._assert_no_leaks(res_default)
        self.assertFalse(res_default["result"]["isError"], res_default)
        ddata = res_default["result"]["structuredContent"]
        self.assertEqual(ddata["period"], "week")
        self.assertEqual(ddata["sort"], "cost")
        self.assertEqual(ddata["limit"], 10)
        self.assertTrue(ddata["anonymized"])
        self.assertEqual(ddata["sources_filter"], [])
        self.assertEqual(ddata["totals"]["projects_total"], 2)
        dtext = json.dumps(ddata, ensure_ascii=False)
        for hidden in (
            "codex-repo",
            "qwen-repo",
            '"repo"',
            "claude-sonnet-4.6",
            "gpt-5.3-codex",
            "qwen3-coder-plus",
            '"claude"',
            '"codex"',
            '"qwen"',
            "/synthetic/",
        ):
            self.assertNotIn(hidden, dtext)
        for row in ddata["projects"]:
            self.assertTrue(row["unassigned"] or row["project"].startswith("project-"), row)
            self.assertTrue(row["top_tool"].startswith("tool-"), row)
            self.assertTrue(row["top_model"].startswith("model-"), row)
            self.assertIsInstance(row["sessions"], int)

        # 2. anonymize=False shows basename ONLY (never full paths, never prompts/session IDs).
        res_named = self._call({
            "jsonrpc": "2.0",
            "id": 121,
            "method": "tools/call",
            "params": {
                "name": "tokens_project_breakdown",
                "arguments": {"period": "week", "sort": "tokens", "limit": 1, "anonymize": False},
            },
        })
        self._assert_no_leaks(res_named)
        self.assertFalse(res_named["result"]["isError"], res_named)
        ndata = res_named["result"]["structuredContent"]
        self.assertFalse(ndata["anonymized"])
        self.assertEqual(ndata["sort"], "tokens")
        self.assertEqual(ndata["limit"], 1)
        self.assertEqual(ndata["totals"]["projects_total"], 2)
        self.assertEqual(ndata["totals"]["projects_shown"], 1)
        self.assertNotIn("/synthetic/", json.dumps(ndata, ensure_ascii=False))
        # codex (1100) + qwen (1250) = 2350 unassigned > claude repo (2300).
        self.assertEqual(ndata["projects"][0]["project"], "(unassigned)")
        self.assertEqual(ndata["projects"][0]["tokens"], 2350)

        # 2b. Multiple named projects verify basename-only, sort, and limit truncation.
        multi_records = [
            {
                "source": "claude",
                "ts": "2026-12-23T12:00:00Z",
                "date": "2026-12-23",
                "model": "claude-sonnet-4.6",
                "input": 200, "output": 100, "cache_read": 0, "cache_write": 0, "total": 300,
                "cwd": f"/synthetic/{PATH_CANARY}/alpha-proj",
                "session": f"s-a-{CANARY}",
                "billing": {"v": 1, "uncertain": False, "parts": [200, 100, 0, 0, 0]},
            },
            {
                "source": "codex",
                "ts": "2026-12-23T13:00:00Z",
                "date": "2026-12-23",
                "model": "gpt-5.3-codex",
                "input": 500, "output": 200, "cache_read": 0, "cache_write": 0, "total": 700,
                "cwd": f"/synthetic/{PATH_CANARY}/beta-proj",
                "session": f"s-b-{CANARY}",
                "billing": {"v": 1, "uncertain": False, "parts": [500, 200, 0, 0, 0]},
            },
            {
                "source": "qwen",
                "ts": "2026-12-23T14:00:00Z",
                "date": "2026-12-23",
                "model": "qwen3-coder-plus",
                "input": 100, "output": 50, "cache_read": 0, "cache_write": 0, "total": 150,
                "cwd": f"/synthetic/{PATH_CANARY}/gamma-proj",
                "session": f"s-g-{CANARY}",
                "billing": {"v": 1, "uncertain": False, "parts": [100, 50, 0, 0, 0]},
            },
        ]
        probe_multi_now = datetime(2026, 12, 24, 0, 30, tzinfo=timezone.utc)
        with mock.patch("tokens_cli.readers.read_all", return_value=multi_records):
            multi_named = mcp_server._tool_project_breakdown(
                {"period": "week", "sort": "tokens", "limit": 2, "anonymize": False},
                now=probe_multi_now,
            )
            multi_anon = mcp_server._tool_project_breakdown(
                {"period": "week", "sort": "tokens", "limit": 2, "anonymize": True},
                now=probe_multi_now,
            )
        self._assert_no_leaks(multi_named)
        self._assert_no_leaks(multi_anon)
        self.assertEqual(multi_named["totals"]["projects_total"], 3)
        self.assertEqual(multi_named["totals"]["projects_shown"], 2)
        self.assertEqual([r["project"] for r in multi_named["projects"]], ["beta-proj", "alpha-proj"])
        self.assertEqual([r["project"] for r in multi_anon["projects"]], ["project-1", "project-2"])
        self.assertNotIn("alpha-proj", json.dumps(multi_anon))
        self.assertNotIn("beta-proj", json.dumps(multi_anon))
        self.assertNotIn("gamma-proj", json.dumps(multi_anon))

        # 3. sort="calls" and source="qwen" (both anonymized and non-anonymized).
        res_qwen_anon = self._call({
            "jsonrpc": "2.0",
            "id": 122,
            "method": "tools/call",
            "params": {"name": "tokens_project_breakdown", "arguments": {"source": "qwen"}},
        })
        self._assert_no_leaks(res_qwen_anon)
        qadata = res_qwen_anon["result"]["structuredContent"]
        self.assertTrue(qadata["anonymized"])
        self.assertEqual(qadata["sources_filter"], [])
        self.assertEqual(qadata["totals"]["tokens"], 1250)
        self.assertNotIn("qwen-repo", json.dumps(qadata, ensure_ascii=False))
        self.assertNotIn("qwen3-coder-plus", json.dumps(qadata, ensure_ascii=False))

        res_qwen_named = self._call({
            "jsonrpc": "2.0",
            "id": 123,
            "method": "tools/call",
            "params": {
                "name": "tokens_project_breakdown",
                "arguments": {"source": "qwen", "sort": "calls", "anonymize": False},
            },
        })
        self._assert_no_leaks(res_qwen_named)
        qndata = res_qwen_named["result"]["structuredContent"]
        self.assertEqual(qndata["sources_filter"], ["qwen"])
        self.assertEqual(qndata["sort"], "calls")
        self.assertEqual(qndata["projects"][0]["project"], "(unassigned)")
        self.assertTrue(qndata["projects"][0]["unassigned"])
        self.assertEqual(qndata["projects"][0]["top_tool"], "qwen")
        self.assertEqual(qndata["projects"][0]["top_model"], "qwen3-coder-plus")

        # 4. Timezone boundary check (UTC vs Asia/Shanghai) without mutating os.environ["TZ"].
        boundary_records = [
            {
                "source": "claude",
                "ts": "2026-12-23T18:00:00Z",  # 2026-12-23 UTC, 2026-12-24 02:00 Asia/Shanghai
                "date": "2026-12-23",
                "model": "claude-sonnet-4.6",
                "input": 100,
                "output": 50,
                "cache_read": 0,
                "cache_write": 0,
                "total": 150,
                "cwd": "/synthetic/tz-proj",
                "session": f"tz-sess-{CANARY}",
                "billing": {"v": 1, "uncertain": False, "parts": [100, 50, 0, 0, 0]},
            }
        ]
        probe_now = datetime(2026, 12, 24, 0, 30, tzinfo=timezone.utc)
        with mock.patch("tokens_cli.readers.read_all", return_value=boundary_records) as mock_read:
            utc_out = mcp_server._tool_project_breakdown(
                {"period": "day", "timezone": "UTC", "anonymize": False},
                now=probe_now,
            )
            sh_out = mcp_server._tool_project_breakdown(
                {"period": "day", "timezone": "Asia/Shanghai", "anonymize": False},
                now=probe_now,
            )
        self.assertEqual(mock_read.call_args.kwargs.get("use_cache"), False)
        self.assertEqual(utc_out["window"]["timezone"], "UTC")
        self.assertEqual(utc_out["totals"]["calls"], 0)
        self.assertEqual(sh_out["window"]["timezone"], "Asia/Shanghai")
        self.assertEqual(sh_out["totals"]["calls"], 1)
        self.assertEqual(sh_out["projects"][0]["project"], "tz-proj")
        self.assertEqual(os.environ.get("TZ"), orig_tz_env)

        # 5. Fixed-offset config.TZ works without crashing.
        with mock.patch.object(config, "TZ", timezone(timedelta(hours=8))):
            fixed_res = self._call({
                "jsonrpc": "2.0",
                "id": 124,
                "method": "tools/call",
                "params": {"name": "tokens_project_breakdown", "arguments": {"period": "week"}},
            })
            self.assertFalse(fixed_res["result"]["isError"], fixed_res)

        # 6. Sanitization check strips full paths, CR/LF/NUL/bidi, and caps lengths.
        dirty_report = {
            "schema": 1,
            "period": "week",
            "sort": "cost",
            "limit": 10,
            "anonymized": False,
            "demo": False,
            "sources_filter": ["claude\r\n\x00"],
            "window": {"since": "2026-12-18", "until": "2026-12-24", "timezone": "UTC\x00\u202e"},
            "totals": {"projects_total": 2, "projects_shown": 2, "cost_usd": 0.1, "tokens": 100, "calls": 1},
            "projects": [
                {
                    "rank": 1,
                    "project": "/synthetic/alice/secret\r\n\x00\u202erepo",
                    "unassigned": False,
                    "top_tool": "clau\x00de\n" + ("t" * 40),
                    "top_model": "mod\r\n\x00" + ("m" * 120),
                },
                {
                    "rank": 2,
                    "project": "C:\\Users\\alice\\win-repo",
                    "unassigned": False,
                    "top_tool": "codex",
                    "top_model": "gpt-5.3-codex",
                },
            ],
        }
        with mock.patch("tokens_cli.projects_cli.build_projects", return_value=dirty_report):
            san = mcp_server._tool_project_breakdown({"anonymize": False}, now=probe_now)
        self.assertEqual(san["projects"][0]["project"], "secretrepo")
        self.assertEqual(san["projects"][1]["project"], "win-repo")
        self.assertLessEqual(len(san["projects"][0]["top_tool"]), 32)
        self.assertLessEqual(len(san["projects"][0]["top_model"]), 96)
        self.assertNotIn("\x00", json.dumps(san))
        self.assertNotIn("\r", json.dumps(san))
        self.assertNotIn("\n", json.dumps(san))
        self.assertNotIn("\u202e", json.dumps(san))

        # 7. Validation errors -> isError=True without echoing untrusted sentinel input.
        sentinel = "SENTINEL_UNSAFE_PROJ_7766"
        for bad_args in (
            {"period": "year"},
            {"sort": "sessions"},
            {"limit": 0},
            {"limit": 51},
            {"limit": True},
            {"limit": "5"},
            {"source": f"bogus-{sentinel}"},
            {"timezone": ""},
            {"timezone": f"Mars/{sentinel}"},
            {"anonymize": "true"},
            {f"extra_{sentinel}": 1},
        ):
            bad = self._call({
                "jsonrpc": "2.0",
                "id": 125,
                "method": "tools/call",
                "params": {"name": "tokens_project_breakdown", "arguments": bad_args},
            })
            self.assertTrue(bad["result"]["isError"], bad_args)
            self.assertNotIn(sentinel, bad["result"]["content"][0]["text"])
            self._assert_no_leaks(bad)

        # Strictly read-only: cache directory untouched.
        self.assertEqual(before, _snapshot_dir(self.cache))


class McpServerCliSubprocessTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.home = self.root / "home"
        self.cache = self.root / "cache"
        self.now_dt = datetime.now(config.TZ)
        _write_claude_fixture(self.home / ".claude" / "projects", self.now_dt)
        _write_codex_fixture(self.home / ".codex" / "sessions", self.now_dt)
        self.env = _make_isolated_env(self.home, self.cache)

    def tearDown(self):
        self._tmp.cleanup()

    def test_print_config_and_help_bilingual(self):
        for client in ("claude", "cursor", "generic"):
            proc = subprocess.run(
                [sys.executable, "-m", "tokens_cli", "mcp", "--print-config", "--client", client],
                env=self.env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=15,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(proc.stderr, "")
            cfg = json.loads(proc.stdout)
            self.assertEqual(cfg, {"mcpServers": {"tokens": {"command": "tokens", "args": ["mcp"]}}})

        en_help = subprocess.run(
            [sys.executable, "-m", "tokens_cli", "mcp", "--help", "--lang", "en"],
            env=self.env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=15,
            check=False,
        )
        self.assertEqual(en_help.returncode, 0)
        self.assertIn("--print-config", en_help.stdout)
        self.assertIn("Examples:", en_help.stdout)

        zh_help = subprocess.run(
            [sys.executable, "-m", "tokens_cli", "mcp", "--help", "--lang", "zh"],
            env=self.env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=15,
            check=False,
        )
        self.assertEqual(zh_help.returncode, 0)
        self.assertIn("--print-config", zh_help.stdout)
        self.assertIn("示例", zh_help.stdout)

        # Ensure lazy fast path: --print-config never imports readers or quota.
        lazy_check = subprocess.run(
            [
                sys.executable,
                "-c",
                (
                    "import sys; from tokens_cli import cli; "
                    "rc = cli.main(['mcp', '--print-config']); "
                    "assert rc == 0; "
                    "assert 'tokens_cli.readers' not in sys.modules; "
                    "assert 'tokens_cli.quota' not in sys.modules; "
                    "assert 'tokens_cli.compare_cli' not in sys.modules; "
                    "assert 'tokens_cli.projects_cli' not in sys.modules"
                ),
            ],
            env=self.env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=15,
            check=False,
        )
        self.assertEqual(lazy_check.returncode, 0, lazy_check.stderr)

    def test_cp1252_zh_help_and_print_config(self):
        # Default Windows pipe (no PYTHONIOENCODING) switches to UTF-8 so ZH help works.
        for argv, expect_exit, needle in (
            (["tokens", "mcp", "--help", "--lang", "zh"], True, "零联网"),
            (["tokens", "mcp", "--print-config", "--client", "cursor"], False, "mcpServers"),
        ):
            with self.subTest(argv=argv, override=""), io.BytesIO() as out_raw, io.BytesIO() as err_raw:
                with io.TextIOWrapper(out_raw, encoding="cp1252") as out_stream, \
                        io.TextIOWrapper(err_raw, encoding="cp1252") as err_stream, \
                        mock.patch.object(sys, "platform", "win32"), \
                        mock.patch.object(sys, "argv", argv), \
                        mock.patch.object(sys, "stdout", out_stream), \
                        mock.patch.object(sys, "stderr", err_stream), \
                        mock.patch.dict(os.environ, {"PYTHONIOENCODING": ""}):
                    if expect_exit:
                        with self.assertRaises(SystemExit) as exit_info:
                            cli.main()
                        self.assertEqual(0, exit_info.exception.code)
                    else:
                        self.assertEqual(0, cli.main())
                    out_stream.flush()
                    err_stream.flush()
                    self.assertEqual("utf-8", out_stream.encoding)
                    self.assertEqual("utf-8", err_stream.encoding)
                    self.assertEqual(b"", err_raw.getvalue())
                    self.assertIn(needle, out_raw.getvalue().decode("utf-8"))

        # Explicit PYTHONIOENCODING must be honored (never overridden to UTF-8).
        with io.BytesIO() as out_raw, io.BytesIO() as err_raw:
            with io.TextIOWrapper(out_raw, encoding="cp1252") as out_stream, \
                    io.TextIOWrapper(err_raw, encoding="cp1252") as err_stream, \
                    mock.patch.object(sys, "platform", "win32"), \
                    mock.patch.object(sys, "argv", ["tokens", "mcp", "--print-config", "--client", "cursor"]), \
                    mock.patch.object(sys, "stdout", out_stream), \
                    mock.patch.object(sys, "stderr", err_stream), \
                    mock.patch.dict(os.environ, {"PYTHONIOENCODING": "cp1252"}):
                self.assertEqual(0, cli.main())
                out_stream.flush()
                err_stream.flush()
                self.assertEqual("cp1252", out_stream.encoding)
                self.assertEqual("cp1252", err_stream.encoding)
                self.assertEqual(b"", err_raw.getvalue())
                self.assertIn("mcpServers", out_raw.getvalue().decode("cp1252"))

    def test_stdio_end_to_end_subprocess(self):
        requests = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "ping"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "tokens_usage_summary", "arguments": {"period": "week"}}},
            {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "tokens_daily_usage", "arguments": {"days": 7}}},
            {"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {"name": "tokens_quota_status", "arguments": {}}},
            {"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": "tokens_pricing_status", "arguments": {}}},
            {"jsonrpc": "2.0", "id": 8, "method": "tools/call", "params": {"name": "tokens_budget_status", "arguments": {}}},
            {"jsonrpc": "2.0", "id": 9, "method": "tools/call", "params": {"name": "tokens_period_diff", "arguments": {"period": "week"}}},
            {"jsonrpc": "2.0", "id": 10, "method": "tools/call", "params": {"name": "tokens_compare_models", "arguments": {"to": "claude-sonnet-4.6", "period": "week"}}},
            {"jsonrpc": "2.0", "id": 11, "method": "tools/call", "params": {"name": "tokens_project_breakdown", "arguments": {"period": "week"}}},
            {"jsonrpc": "2.0", "id": 12, "method": "resources/list"},
            {"jsonrpc": "2.0", "id": 13, "method": "resources/read", "params": {"uri": "tokens://pricing/health"}},
            {"jsonrpc": "2.0", "id": 14, "method": "resources/read", "params": {"uri": "tokens://projects/top"}},
            {"jsonrpc": "2.0", "id": 15, "method": "prompts/list"},
            {"jsonrpc": "2.0", "id": 16, "method": "prompts/get", "params": {"name": "budget-health-check", "arguments": {"lang": "en"}}},
            {"jsonrpc": "2.0", "id": 17, "method": "prompts/get", "params": {"name": "project-spend-breakdown", "arguments": {"lang": "zh"}}},
            {"jsonrpc": "2.0", "id": 18, "method": "resources/read", "params": {"uri": "tokens://pricing/coverage"}},
            {"jsonrpc": "2.0", "id": 19, "method": "tools/call", "params": {"name": "tokens_pricing_status", "arguments": {"include_coverage": True, "unpriced_only": True}}},
        ]
        stdin_text = "\n".join(json.dumps(r) for r in requests) + "\n"
        proc = subprocess.run(
            [sys.executable, "-m", "tokens_cli", "mcp"],
            input=stdin_text,
            env=self.env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=20,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stderr, "")
        self.assertNotIn(CANARY, proc.stdout)
        self.assertNotIn(PATH_CANARY, proc.stdout)

        responses = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
        self.assertEqual([r["id"] for r in responses], list(range(1, 20)))
        self.assertEqual(len(responses[2]["result"]["tools"]), 9)
        self.assertEqual(responses[3]["result"]["structuredContent"]["requests"], 3)
        self.assertEqual(len(responses[4]["result"]["structuredContent"]["buckets"]), 7)
        self.assertTrue(responses[5]["result"]["structuredContent"]["read_only_cache"])
        self.assertIn("bundled_official_model_count", responses[6]["result"]["structuredContent"])
        self.assertNotIn("coverage", responses[6]["result"]["structuredContent"])
        self.assertNotIn("config_path", responses[7]["result"]["structuredContent"])
        self.assertEqual(responses[8]["result"]["structuredContent"]["period"], "week")
        self.assertFalse(responses[9]["result"]["isError"])
        self.assertEqual(responses[9]["result"]["structuredContent"]["target_model"], "claude-sonnet-4.6")
        self.assertFalse(responses[10]["result"]["isError"])
        self.assertTrue(responses[10]["result"]["structuredContent"]["anonymized"])
        self.assertEqual(len(responses[11]["result"]["resources"]), 8)
        health = json.loads(responses[12]["result"]["contents"][0]["text"])
        self.assertNotIn("path", health)
        self.assertEqual(health["user_overrides_count"], 0)
        self.assertEqual(health["user_free_overrides_count"], 0)
        self.assertNotIn("http://", responses[12]["result"]["contents"][0]["text"])
        self.assertNotIn("https://", responses[12]["result"]["contents"][0]["text"])
        projects_top = json.loads(responses[13]["result"]["contents"][0]["text"])
        self.assertTrue(projects_top["anonymized"])
        self.assertNotIn("codex-repo", responses[13]["result"]["contents"][0]["text"])
        self.assertEqual(len(responses[14]["result"]["prompts"]), 4)
        self.assertIn("Budget Status", responses[15]["result"]["messages"][0]["content"]["text"])
        self.assertIn("项目花费分布", responses[16]["result"]["messages"][0]["content"]["text"])
        cov_res = json.loads(responses[17]["result"]["contents"][0]["text"])
        self.assertEqual(cov_res["days"], 30)
        self.assertEqual(cov_res["totals"]["unpriced_model_count"], 1)
        self.assertNotIn(str(self.home), responses[17]["result"]["contents"][0]["text"])
        self.assertNotIn(str(self.cache), responses[17]["result"]["contents"][0]["text"])
        self.assertFalse(responses[18]["result"]["isError"])
        cov_tool = responses[18]["result"]["structuredContent"]["coverage"]
        self.assertTrue(cov_tool["unpriced_only"])
        self.assertEqual([row["model"] for row in cov_tool["models"]], ["synthetic-unpriced-alpha"])

    def test_tool_source_filter_descriptions_include_ccr(self) -> None:
        tools = mcp_server._tool_definitions()
        expected = {
            "tokens_usage_summary",
            "tokens_daily_usage",
            "tokens_budget_status",
            "tokens_period_diff",
            "tokens_compare_models",
            "tokens_project_breakdown",
        }
        matched = set()
        for tool in tools:
            if tool["name"] in expected:
                desc = tool["inputSchema"]["properties"]["source"]["description"]
                self.assertIn("qwen, ccr", desc, f"{tool['name']} missing ccr in source description")
                matched.add(tool["name"])
        self.assertEqual(expected, matched)


class McpWave58AnalyticsTests(unittest.TestCase):
    def _now(self) -> datetime:
        return datetime(2026, 12, 20, 12, 0, 0, tzinfo=timezone.utc)

    def _call_tool_rpc(self, name: str, arguments: dict) -> dict:
        raw = json.dumps({
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        })
        resp = mcp_server.handle_message(raw)
        self.assertIsNotNone(resp)
        # Strict JSON round-trip check (no NaN/Inf).
        encoded = json.dumps(resp, allow_nan=False)
        return json.loads(encoded)

    def test_surface_counts_unchanged(self) -> None:
        self.assertEqual(len(mcp_server._tool_definitions()), 9)
        self.assertEqual(len(mcp_server._resource_definitions()), 8)
        self.assertEqual(len(mcp_server._prompt_definitions()), 4)

    def test_quota_status_default_unchanged(self) -> None:
        now = self._now()
        with mock.patch.object(quota, "load_claude_official_cache", return_value=None), \
                mock.patch.object(quota, "_load_antigravity_cache", return_value=None), \
                mock.patch.object(quota, "_load_cache", return_value={}):
            res = mcp_server._tool_quota_status({}, now=now)
        self.assertEqual(
            set(res.keys()),
            {"generated_at", "timezone", "source_filter", "read_only_cache", "sources"},
        )
        self.assertNotIn("routing_advice", res)
        self.assertNotIn("batch_budget", res)

    def test_quota_status_include_routing_and_exclude_tools(self) -> None:
        now = self._now()
        obs = (now - timedelta(minutes=2)).timestamp()
        reset_5h = (now + timedelta(hours=3)).timestamp()
        codex_entry = {
            "kind": "codex",
            "items": [{
                "observed_at": obs,
                "plan_type": "plus",
                "limit_id": "codex",
                "limit_name": None,
                "window_minutes": 300,
                "used_percent": 22.0,
                "resets_at": reset_5h,
            }],
        }
        claude_official = {
            "v": 1,
            "observed_at": obs,
            "windows": {
                "five_hour": {
                    "used_percentage": 12.0,
                    "resets_at": reset_5h,
                    "observed_at": obs,
                },
            },
        }
        with mock.patch.object(quota, "load_claude_official_cache", return_value=claude_official), \
                mock.patch.object(quota, "_load_antigravity_cache", return_value=None), \
                mock.patch.object(quota, "_load_cache", return_value={"synth-codex": codex_entry}):
            res = mcp_server._tool_quota_status({"include_routing": True}, now=now)
            res_excl = mcp_server._tool_quota_status(
                {"include_routing": True, "exclude_tools": ["claude"]},
                now=now,
            )
        json.dumps(res, allow_nan=False)
        json.dumps(res_excl, allow_nan=False)
        self.assertIn("routing_advice", res)
        self.assertNotIn("batch_budget", res)
        advice = res["routing_advice"]
        self.assertEqual(advice["best_tool"], "claude")
        self.assertEqual(res_excl["routing_advice"]["best_tool"], "codex")
        self.assertEqual(res_excl["routing_advice"]["excluded"], ["claude"])

    def test_quota_status_include_batch_budget_official_only(self) -> None:
        now = self._now()
        obs = (now - timedelta(minutes=5)).timestamp()
        reset_5h = (now + timedelta(hours=4)).timestamp()
        codex_entry = {
            "kind": "codex",
            "items": [{
                "observed_at": obs,
                "plan_type": "plus",
                "limit_id": "codex",
                "limit_name": None,
                "window_minutes": 300,
                "used_percent": 10.0,
                "resets_at": reset_5h,
            }],
        }
        with mock.patch.object(quota, "load_claude_official_cache", return_value=None), \
                mock.patch.object(quota, "_load_antigravity_cache", return_value=None), \
                mock.patch.object(quota, "_load_cache", return_value={"synth-codex": codex_entry}):
            res = mcp_server._tool_quota_status(
                {"include_batch_budget": True, "safety_margin_pct": 20.0},
                now=now,
            )
        encoded = json.dumps(res, allow_nan=False)
        parsed = json.loads(encoded)
        self.assertNotIn("routing_advice", parsed)
        self.assertIn("batch_budget", parsed)
        budget = parsed["batch_budget"]
        self.assertEqual(budget["safety_margin_pct"], 20.0)
        self.assertEqual(budget["safe_ceiling_pct"], 80.0)
        self.assertEqual(budget["usable_headroom_pct"], 70.0)
        self.assertEqual(budget["safe_hourly_budget_pct"], 17.5)
        self.assertEqual(budget["verdict"], "go")

    def test_quota_status_include_batch_budget_no_official_windows_no_fabrication(self) -> None:
        now = self._now()
        with mock.patch.object(quota, "load_claude_official_cache", return_value=None), \
                mock.patch.object(quota, "_load_antigravity_cache", return_value=None), \
                mock.patch.object(quota, "_load_cache", return_value={}):
            res = mcp_server._tool_quota_status({"include_batch_budget": True}, now=now)
        json.dumps(res, allow_nan=False)
        budget = res["batch_budget"]
        self.assertEqual(budget["verdict"], "unknown")
        self.assertIsNone(budget["usable_headroom_pct"])
        self.assertEqual(budget["windows"], [])

    def test_quota_status_validation_errors(self) -> None:
        bad_cases = [
            {"include_routing": "yes"},
            {"include_batch_budget": 1},
            {"exclude_tools": "claude"},
            {"exclude_tools": [123]},
            {"exclude_tools": ["   "]},
            {"exclude_tools": [f"tool-{i}" for i in range(mcp_server.MAX_EXCLUDE_TOOLS + 1)]},
            {"exclude_tools": ["x" * (mcp_server.MAX_EXCLUDE_TOOL_LEN + 1)]},
            {"safety_margin_pct": -0.1},
            {"safety_margin_pct": 100.0},
            {"safety_margin_pct": 99.95},
            {"safety_margin_pct": float("nan")},
            {"safety_margin_pct": float("inf")},
            {"safety_margin_pct": float("-inf")},
            {"safety_margin_pct": True},
            {"safety_margin_pct": "15"},
            {"safety_margin_pct": None},
        ]
        for args in bad_cases:
            with self.subTest(args=args):
                with self.assertRaises(mcp_server.ToolArgumentError):
                    mcp_server._tool_quota_status(args, now=self._now())

        # Also verify RPC surface returns isError=True for invalid numeric range.
        rpc_resp = self._call_tool_rpc(
            "tokens_quota_status",
            {"include_batch_budget": True, "safety_margin_pct": 120},
        )
        self.assertTrue(rpc_resp["result"]["isError"])

    def test_cost_audit_default_unchanged_and_include_cache_roi(self) -> None:
        now = self._now()
        ts_today = now.isoformat().replace("+00:00", "Z")
        records = [
            {
                "source": "claude",
                "model": "claude-sonnet-4.6",
                "date": now.date().isoformat(),
                "ts": ts_today,
                "input": 1000,
                "output": 200,
                "cache_read": 4000,
                "cache_write": 500,
                "total": 5700,
            },
            {
                "source": "claude",
                "model": "synthetic-unpriced-xyz",
                "date": now.date().isoformat(),
                "ts": ts_today,
                "input": 500,
                "output": 100,
                "cache_read": 1000,
                "cache_write": 0,
                "total": 1600,
            },
        ]
        claude_source = next(s for s in source_registry.SOURCES if s.name == "claude")
        with mock.patch("tokens_cli.sources.detect", return_value=([claude_source], [])), \
                mock.patch("tokens_cli.readers.read_all", return_value=records):
            default_res = mcp_server._tool_cost_audit({"period": "week"}, now=now)
            roi_anon = mcp_server._tool_cost_audit(
                {"period": "week", "include_cache_roi": True},
                now=now,
            )
            roi_named = mcp_server._tool_cost_audit(
                {"period": "week", "include_cache_roi": True, "anonymize": False},
                now=now,
            )
        self.assertNotIn("cache_efficiency", default_res)
        self.assertIn("cache_efficiency", roi_anon)
        self.assertIn("cache_efficiency", roi_named)
        json.dumps(roi_anon, allow_nan=False)
        json.dumps(roi_named, allow_nan=False)

        anon_text = json.dumps(roi_anon["cache_efficiency"], allow_nan=False)
        self.assertNotIn("synthetic-unpriced-xyz", anon_text)
        self.assertNotIn("claude-sonnet-4.6", anon_text)
        self.assertEqual(roi_anon["cache_efficiency"]["unpriced_records"], 1)
        self.assertEqual(roi_named["cache_efficiency"]["unpriced_records"], 1)

        with mock.patch("tokens_cli.readers.read_all") as read_mock:
            for bad in ("true", 1, None):
                with self.subTest(bad=bad):
                    with self.assertRaises(mcp_server.ToolArgumentError):
                        mcp_server._tool_cost_audit({"include_cache_roi": bad}, now=now)
            read_mock.assert_not_called()
        with self.assertRaises(mcp_server.ToolArgumentError):
            mcp_server._tool_period_diff({"include_cache_roi": True}, now=now)


class McpWave67PricingCoverageTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.home = self.root / "home"
        self.cache = self.root / "cache"
        self.home.mkdir(parents=True, exist_ok=True)
        self.cache.mkdir(parents=True, exist_ok=True)
        self.now_dt = datetime(2026, 12, 24, 12, 0, 0, tzinfo=timezone.utc)
        _write_pricing_cache(self.cache, self.now_dt)

        self._patches = [
            mock.patch.object(config, "HOME", str(self.home)),
            mock.patch.object(config, "CACHE_DIR", str(self.cache)),
            mock.patch.dict(os.environ, {"TOKENS_PRICING_OVERRIDES_FILE": ""}, clear=False),
            mock.patch("urllib.request.urlopen", side_effect=AssertionError("network forbidden")),
            mock.patch("subprocess.run", side_effect=AssertionError("subprocess forbidden")),
        ]
        for patcher in self._patches:
            patcher.start()

    def tearDown(self) -> None:
        for patcher in reversed(self._patches):
            patcher.stop()
        self._tmp.cleanup()

    def _call_rpc(self, payload: dict, *, err_stream: io.StringIO | None = None) -> dict:
        resp = mcp_server.handle_message(
            json.dumps(payload, ensure_ascii=False),
            err_stream=err_stream,
        )
        self.assertIsNotNone(resp)
        encoded = json.dumps(resp, ensure_ascii=False, allow_nan=False)
        return json.loads(encoded)

    @staticmethod
    def _make_record(
        *,
        source: str,
        model: str,
        day: str,
        ts: str | None = None,
        inp: int = 600,
        out: int = 400,
        cache_read: int = 0,
        cache_write: int = 0,
        thoughts: int = 0,
        zen_free: bool = False,
        hydrogen_reference: bool = False,
    ) -> dict:
        from tokens_cli import readers

        parts = [inp, out, cache_read, cache_write, thoughts]
        rec: dict = {
            "source": source,
            "date": day,
            "ts": ts or f"{day}T12:00:00Z",
            "model": model,
            "input": inp,
            "output": out,
            "cache_read": cache_read,
            "cache_write": cache_write,
            "total": sum(parts),
            "billing": {
                "v": readers.BILLING_SCHEMA,
                "present": {},
                "raw": {},
                "parts": parts,
                "uncertain": False,
                "reasons": [],
            },
        }
        if zen_free:
            rec["zen_free"] = True
        if hydrogen_reference:
            rec["hydrogen_reference"] = True
        return rec

    def test_pricing_status_schema_and_surface_invariants(self) -> None:
        tools = mcp_server._tool_definitions()
        self.assertEqual(len(tools), 9)
        tool = next(t for t in tools if t["name"] == "tokens_pricing_status")
        schema = tool["inputSchema"]
        self.assertEqual(schema["type"], "object")
        self.assertFalse(schema["additionalProperties"])
        props = schema["properties"]
        self.assertEqual(
            set(props.keys()),
            {"include_coverage", "days", "sources", "unpriced_only", "timezone"},
        )
        self.assertEqual(props["include_coverage"]["type"], "boolean")
        self.assertFalse(props["include_coverage"]["default"])
        self.assertEqual(props["days"]["type"], "integer")
        self.assertEqual(props["days"]["minimum"], 1)
        self.assertEqual(props["days"]["maximum"], 3650)
        self.assertEqual(props["days"]["default"], 30)
        self.assertEqual(props["sources"]["type"], "array")
        self.assertEqual(props["sources"]["minItems"], 1)
        self.assertEqual(props["sources"]["maxItems"], 9)
        self.assertEqual(
            props["sources"]["items"]["enum"],
            ["claude", "gemini", "codex", "opencode", "antigravity", "cline", "pi", "qwen", "ccr"],
        )
        self.assertEqual(props["unpriced_only"]["type"], "boolean")
        self.assertFalse(props["unpriced_only"]["default"])
        self.assertEqual(props["timezone"]["type"], "string")
        self.assertEqual(props["timezone"]["maxLength"], mcp_server.MAX_TIMEZONE_LEN)

        resources = mcp_server._resource_definitions()
        self.assertEqual(len(resources), 8)
        uris = [r["uri"] for r in resources]
        self.assertEqual(
            uris.index("tokens://pricing/coverage"),
            uris.index("tokens://pricing/health") + 1,
        )
        cov_def = next(r for r in resources if r["uri"] == "tokens://pricing/coverage")
        self.assertEqual(cov_def["mimeType"], "application/json")
        self.assertEqual(len(mcp_server._prompt_definitions()), 4)

    def test_default_and_include_coverage_false_zero_log_io_and_backwards_compat(self) -> None:
        from tokens_cli import pricing_coverage

        before = _snapshot_dir(self.cache)
        expected_keys = {
            "cache_present",
            "fetched_at",
            "sources",
            "total_cached_models",
            "bundled_official_model_count",
            "user_overrides_count",
            "user_free_overrides_count",
            "offline",
        }
        with mock.patch("tokens_cli.readers.read_all", side_effect=AssertionError("must not read logs")), \
                mock.patch("tokens_cli.sources.detect", side_effect=AssertionError("must not scan sources")), \
                mock.patch.object(
                    pricing_coverage,
                    "collect_coverage",
                    side_effect=AssertionError("must not run coverage"),
                ):
            res_default = mcp_server._tool_pricing_status({}, now=self.now_dt)
            res_false = mcp_server._tool_pricing_status(
                {
                    "include_coverage": False,
                    "days": 14,
                    "sources": ["claude", "ccr"],
                    "unpriced_only": True,
                    "timezone": "UTC",
                },
                now=self.now_dt,
            )

        self.assertEqual(set(res_default.keys()), expected_keys)
        self.assertEqual(res_default, res_false)
        self.assertNotIn("coverage", res_default)
        self.assertEqual(before, _snapshot_dir(self.cache))

    def test_include_coverage_six_tiers_days_sources_ccr_and_unpriced_only(self) -> None:
        from tokens_cli import pricing_overrides

        pricing_overrides.set_override(
            "custom-override-paid",
            input_rate="2.0",
            output_rate="8.0",
            cache_dir=str(self.cache),
            now=self.now_dt,
        )
        pricing_catalog.save_catalog(
            {
                "schema": pricing_catalog.CATALOG_SCHEMA,
                "updated_at": "2026-12-24T00:00:00Z",
                "sources": ["litellm"],
                "prices": {
                    "anthropic/claude-catalog-x": {
                        "vendor": "anthropic",
                        "rates": ["2", "8", "0.2", "2.5", ""],
                        "catalog": "litellm",
                        "catalog_label": "LiteLLM",
                        "date": "2026-12-24",
                        "tier": "Catalog rate (LiteLLM)",
                    },
                },
            },
            cache_dir=str(self.cache),
        )
        before = _snapshot_dir(self.cache)

        records = [
            self._make_record(source="claude", model="custom-override-paid", day="2026-12-24", inp=600, out=400),
            self._make_record(source="codex", model="gpt-5.3-codex", day="2026-12-24", inp=700, out=400),
            self._make_record(source="ccr", model="anthropic/claude-catalog-x", day="2026-12-23", inp=500, out=400),
            self._make_record(
                source="antigravity",
                model="gemini-4-hydrogen-tiered-high",
                day="2026-12-23",
                inp=500,
                out=300,
                hydrogen_reference=True,
            ),
            self._make_record(
                source="opencode",
                model="deepseek-v4.1-flash-free",
                day="2026-12-22",
                inp=400,
                out=300,
                zen_free=True,
            ),
            self._make_record(source="claude", model="mystery-unpriced-v9", day="2026-12-22", inp=300, out=200),
            # 40 days ago: excluded at days=30, included at days=60.
            self._make_record(source="claude", model="old-unpriced-40d", day="2026-11-14", inp=900, out=100),
        ]
        all_detected = list(source_registry.SOURCES)

        with mock.patch("tokens_cli.sources.detect", return_value=(all_detected, [])), \
                mock.patch("tokens_cli.readers.read_all", return_value=records) as read_mock:
            full = mcp_server._tool_pricing_status(
                {"include_coverage": True, "timezone": "UTC"},
                now=self.now_dt,
            )
            self.assertEqual(read_mock.call_args.kwargs.get("use_cache"), False)

            wide = mcp_server._tool_pricing_status(
                {"include_coverage": True, "days": 60, "timezone": "UTC"},
                now=self.now_dt,
            )
            filtered = mcp_server._tool_pricing_status(
                {
                    "include_coverage": True,
                    "sources": ["ccr", "claude", "ccr"],
                    "timezone": "UTC",
                },
                now=self.now_dt,
            )
            unpriced_only = mcp_server._tool_pricing_status(
                {
                    "include_coverage": True,
                    "unpriced_only": True,
                    "timezone": "UTC",
                },
                now=self.now_dt,
            )

        # Strict JSON serialization without NaN/Inf.
        for payload in (full, wide, filtered, unpriced_only):
            raw_json = json.dumps(payload, ensure_ascii=False, allow_nan=False)
            self.assertNotIn(str(self.home), raw_json)
            self.assertNotIn(str(self.cache), raw_json)

        cov = full["coverage"]
        self.assertEqual(cov["days"], 30)
        self.assertEqual(cov["since"], "2026-11-25")
        self.assertEqual(cov["until"], "2026-12-24")
        self.assertEqual(cov["timezone"], "UTC")
        self.assertFalse(cov["demo"])
        self.assertFalse(cov["unpriced_only"])
        self.assertEqual(cov["totals"]["tokens"], 5000)
        self.assertEqual(cov["totals"]["priced_tokens"], 4500)
        self.assertEqual(cov["totals"]["unpriced_tokens"], 500)
        self.assertEqual(cov["totals"]["unpriced_model_count"], 1)
        self.assertEqual(cov["tiers"]["override"]["tokens"], 1000)
        self.assertEqual(cov["tiers"]["official"]["tokens"], 1100)
        self.assertEqual(cov["tiers"]["catalog"]["tokens"], 900)
        self.assertEqual(cov["tiers"]["estimate"]["tokens"], 800)
        self.assertEqual(cov["tiers"]["free"]["tokens"], 700)
        self.assertEqual(cov["tiers"]["unpriced"]["tokens"], 500)
        self.assertEqual(
            sum(cov["tiers"][t]["tokens"] for t in cov["tiers"]),
            cov["totals"]["tokens"],
        )
        self.assertEqual(cov["total_model_rows"], 6)
        self.assertFalse(cov["models_truncated"])
        self.assertFalse(cov["unpriced_models_truncated"])
        self.assertFalse(cov["recommendations_truncated"])
        self.assertTrue(any(r.get("model") == "mystery-unpriced-v9" for r in cov["recommendations"]))

        # days=60 includes the 40d-old record.
        self.assertEqual(wide["coverage"]["totals"]["tokens"], 6000)
        self.assertEqual(wide["coverage"]["totals"]["unpriced_model_count"], 2)

        # sources deduplicates while preserving order and includes ccr.
        fcov = filtered["coverage"]
        self.assertEqual(fcov["sources_filter"], ["ccr", "claude"])
        self.assertEqual(fcov["totals"]["tokens"], 1000 + 900 + 500)
        self.assertEqual(fcov["tiers"]["catalog"]["tokens"], 900)
        self.assertEqual(fcov["tiers"]["override"]["tokens"], 1000)
        self.assertEqual(fcov["tiers"]["unpriced"]["tokens"], 500)
        self.assertEqual(fcov["tiers"]["official"]["tokens"], 0)
        self.assertEqual({row["source"] for row in fcov["sources"]}, {"ccr", "claude"})

        # unpriced_only restricts coverage.models to unpriced rows while preserving full totals/tiers/sources/recs.
        ucov = unpriced_only["coverage"]
        self.assertTrue(ucov["unpriced_only"])
        self.assertEqual([row["model"] for row in ucov["models"]], ["mystery-unpriced-v9"])
        self.assertTrue(all(row["tier"] == "unpriced" for row in ucov["models"]))
        self.assertEqual(ucov["total_model_rows"], 1)
        self.assertEqual(ucov["totals"], cov["totals"])
        self.assertEqual(ucov["tiers"], cov["tiers"])
        self.assertEqual(ucov["sources"], cov["sources"])
        self.assertEqual(ucov["unpriced_models"], cov["unpriced_models"])
        self.assertEqual(ucov["recommendations"], cov["recommendations"])

        # Zero file writes.
        self.assertEqual(before, _snapshot_dir(self.cache))

    def test_coverage_timezone_boundary_and_fixed_offset_tz(self) -> None:
        boundary_records = [
            self._make_record(
                source="claude",
                model="claude-sonnet-4.6",
                day="2026-12-23",
                ts="2026-12-23T18:00:00Z",  # 2026-12-23 UTC, 2026-12-24 02:00 Asia/Shanghai
                inp=200,
                out=100,
            ),
        ]
        probe_now = datetime(2026, 12, 24, 0, 30, tzinfo=timezone.utc)
        orig_tz_env = os.environ.get("TZ")

        with mock.patch("tokens_cli.readers.read_all", return_value=boundary_records):
            utc_res = mcp_server._tool_pricing_status(
                {"include_coverage": True, "days": 1, "sources": ["claude"], "timezone": "UTC"},
                now=probe_now,
            )
            sh_res = mcp_server._tool_pricing_status(
                {"include_coverage": True, "days": 1, "sources": ["claude"], "timezone": "Asia/Shanghai"},
                now=probe_now,
            )

        self.assertEqual(utc_res["coverage"]["timezone"], "UTC")
        self.assertEqual(utc_res["coverage"]["since"], "2026-12-24")
        self.assertEqual(utc_res["coverage"]["until"], "2026-12-24")
        self.assertEqual(utc_res["coverage"]["totals"]["calls"], 0)

        self.assertEqual(sh_res["coverage"]["timezone"], "Asia/Shanghai")
        self.assertEqual(sh_res["coverage"]["since"], "2026-12-24")
        self.assertEqual(sh_res["coverage"]["until"], "2026-12-24")
        self.assertEqual(sh_res["coverage"]["totals"]["calls"], 1)
        self.assertEqual(sh_res["coverage"]["totals"]["tokens"], 300)
        self.assertEqual(os.environ.get("TZ"), orig_tz_env)

        # Fixed-offset config.TZ must work cleanly when timezone arg is omitted.
        with mock.patch.object(config, "TZ", timezone(timedelta(hours=8))), \
                mock.patch("tokens_cli.readers.read_all", return_value=boundary_records):
            fixed_res = mcp_server._tool_pricing_status(
                {"include_coverage": True, "days": 7, "sources": ["claude"]},
                now=probe_now,
            )
        self.assertEqual(fixed_res["coverage"]["totals"]["calls"], 1)

        # P3-1: surrounding whitespace & compact offsets (+0000, -0500, .5+00) work on Py 3.9+ without mutating input.
        import copy

        compact_records = [
            self._make_record(source="claude", model="claude-sonnet-4.6", day="2026-12-23", ts=" 2026-12-23T18:00:00Z ", inp=100, out=50),
            self._make_record(source="claude", model="claude-sonnet-4.6", day="2026-12-23", ts="2026-12-23T18:00:00+0000", inp=100, out=50),
            self._make_record(source="claude", model="claude-sonnet-4.6", day="2026-12-23", ts="2026-12-23T13:00:00-0500", inp=100, out=50),
            self._make_record(source="claude", model="claude-sonnet-4.6", day="2026-12-23", ts="2026-12-23T18:00:00.5+00", inp=100, out=50),
        ]
        snapshot_in = copy.deepcopy(compact_records)
        with mock.patch("tokens_cli.readers.read_all", return_value=compact_records):
            compact_sh = mcp_server._tool_pricing_status(
                {"include_coverage": True, "days": 1, "sources": ["claude"], "timezone": "Asia/Shanghai"},
                now=probe_now,
            )
        self.assertEqual(compact_sh["coverage"]["totals"]["calls"], 4)
        self.assertEqual(compact_sh["coverage"]["totals"]["tokens"], 600)
        self.assertEqual(compact_records, snapshot_in)

    def test_coverage_truncation_bounds_protect_llm_context(self) -> None:
        from tokens_cli import pricing_coverage

        # 30 priced (via official claude-sonnet-4.6 split across sources/overrides? Use 30 overrides + 35 unpriced).
        from tokens_cli import pricing_overrides

        for idx in range(30):
            pricing_overrides.set_override(
                f"paid-model-{idx:02d}",
                input_rate="1.0",
                output_rate="2.0",
                cache_dir=str(self.cache),
                now=self.now_dt,
            )
        records = [
            self._make_record(source="claude", model=f"paid-model-{idx:02d}", day="2026-12-24", inp=100 + idx, out=50)
            for idx in range(30)
        ] + [
            self._make_record(source="claude", model=f"unpriced-model-{idx:02d}", day="2026-12-24", inp=200 + idx, out=50)
            for idx in range(35)
        ]

        with mock.patch("tokens_cli.readers.read_all", return_value=records):
            full = mcp_server._tool_pricing_status(
                {"include_coverage": True, "sources": ["claude"], "timezone": "UTC"},
                now=self.now_dt,
            )
            unpriced = mcp_server._tool_pricing_status(
                {"include_coverage": True, "sources": ["claude"], "unpriced_only": True, "timezone": "UTC"},
                now=self.now_dt,
            )

        cov = full["coverage"]
        self.assertEqual(len(cov["models"]), mcp_server.MAX_COVERAGE_MODELS)
        self.assertEqual(cov["total_model_rows"], 65)
        self.assertTrue(cov["models_truncated"])
        self.assertEqual(len(cov["unpriced_models"]), mcp_server.MAX_COVERAGE_UNPRICED_MODELS)
        self.assertTrue(cov["unpriced_models_truncated"])
        self.assertEqual(cov["totals"]["model_count"], 65)
        self.assertEqual(cov["totals"]["unpriced_model_count"], 35)
        self.assertLessEqual(len(cov["recommendations"]), mcp_server.MAX_COVERAGE_RECOMMENDATIONS)

        ucov = unpriced["coverage"]
        self.assertEqual(len(ucov["models"]), 35)
        self.assertEqual(ucov["total_model_rows"], 35)
        self.assertFalse(ucov["models_truncated"])
        self.assertEqual(len(ucov["unpriced_models"]), mcp_server.MAX_COVERAGE_UNPRICED_MODELS)
        self.assertTrue(ucov["unpriced_models_truncated"])

        # Also verify recommendations truncation when > MAX_COVERAGE_RECOMMENDATIONS.
        fake_report = pricing_coverage.collect_coverage(
            records=[], sources=["claude"], days=30, now=self.now_dt.date(),
        )
        fake_report["recommendations"] = [
            {
                "kind": "search_catalog",
                "model": f"m-{i}",
                "reason": "unknown_model",
                "missing_parts": [],
                "command": f"tokens pricing search m-{i}",
            }
            for i in range(25)
        ]
        with mock.patch("tokens_cli.readers.read_all", return_value=[]), \
                mock.patch.object(pricing_coverage, "collect_coverage", return_value=fake_report):
            rec_capped = mcp_server._tool_pricing_status(
                {"include_coverage": True, "sources": ["claude"], "timezone": "UTC"},
                now=self.now_dt,
            )
        self.assertEqual(len(rec_capped["coverage"]["recommendations"]), mcp_server.MAX_COVERAGE_RECOMMENDATIONS)
        self.assertTrue(rec_capped["coverage"]["recommendations_truncated"])

    def test_coverage_path_hygiene_forbidden_keys_and_numeric_safety(self) -> None:
        from tokens_cli import pricing_coverage

        dirty_records = [
            self._make_record(source="claude", model=f"{self.home}/secret/local.gguf", day="2026-12-24", inp=500, out=100),
            self._make_record(source="claude", model=f"custom:{self.cache}/pricing-catalog-v1.json", day="2026-12-24", inp=400, out=100),
            self._make_record(source="claude", model="/Users/alice/private/model", day="2026-12-24", inp=300, out=100),
            self._make_record(source="claude", model="/home/bob/weights/llama", day="2026-12-24", inp=250, out=100),
            self._make_record(source="claude", model=r"C:\Users\carol\models\qwen.bin", day="2026-12-24", inp=200, out=100),
            self._make_record(source="claude", model="x/Us\u200bers/dave/smuggled", day="2026-12-24", inp=150, out=100),
            self._make_record(source="claude", model="dirty\r\n\x00\u202e" + ("m" * 220), day="2026-12-24", inp=100, out=100),
        ]
        with mock.patch("tokens_cli.readers.read_all", return_value=dirty_records):
            res = mcp_server._tool_pricing_status(
                {"include_coverage": True, "sources": ["claude"], "timezone": "UTC"},
                now=self.now_dt,
            )

        cov = res["coverage"]
        serialized = json.dumps(cov, ensure_ascii=False, allow_nan=False)
        for forbidden in (
            str(self.home),
            str(self.cache),
            "/Users/",
            "/home/",
            "C:\\Users\\",
            "alice",
            "bob",
            "carol",
            "dave",
            "\x00",
            "\r",
            "\n",
            "\u202e",
            "\u200b",
        ):
            self.assertNotIn(forbidden, serialized)
        for row in cov["models"]:
            self.assertLessEqual(len(row["model"]), mcp_server.MAX_COVERAGE_MODEL_LEN)

        # Negative zero normalization (-0.0 -> 0.0) and forbidden path key stripping.
        fake_neg_zero = pricing_coverage.collect_coverage(
            records=[], sources=["claude"], days=30, now=self.now_dt.date(),
        )
        fake_neg_zero["totals"]["priced_ratio"] = -0.0
        fake_neg_zero["tiers"]["override"]["token_ratio"] = -0.0
        fake_neg_zero["cache_path"] = str(self.cache)
        fake_neg_zero["config_path"] = str(self.home)
        fake_neg_zero["path"] = "/Users/alice/secret"
        with mock.patch("tokens_cli.readers.read_all", return_value=[]), \
                mock.patch.object(pricing_coverage, "collect_coverage", return_value=fake_neg_zero):
            norm_res = mcp_server._tool_pricing_status(
                {"include_coverage": True, "sources": ["claude"], "timezone": "UTC"},
                now=self.now_dt,
            )
        ncov = norm_res["coverage"]
        self.assertEqual(math.copysign(1.0, ncov["totals"]["priced_ratio"]), 1.0)
        self.assertEqual(math.copysign(1.0, ncov["tiers"]["override"]["token_ratio"]), 1.0)
        self.assertNotIn("-0.0", json.dumps(ncov, allow_nan=False))
        self.assertNotIn("cache_path", ncov)
        self.assertNotIn("config_path", ncov)
        self.assertNotIn("path", ncov)

        # Non-finite float rejected cleanly (never emits NaN).
        fake_nan = pricing_coverage.collect_coverage(
            records=[], sources=["claude"], days=30, now=self.now_dt.date(),
        )
        fake_nan["totals"]["priced_ratio"] = float("nan")
        with mock.patch("tokens_cli.readers.read_all", return_value=[]), \
                mock.patch.object(pricing_coverage, "collect_coverage", return_value=fake_nan):
            err_buf = io.StringIO()
            nan_resp = self._call_rpc(
                {
                    "jsonrpc": "2.0",
                    "id": 99,
                    "method": "tools/call",
                    "params": {"name": "tokens_pricing_status", "arguments": {"include_coverage": True, "sources": ["claude"]}},
                },
                err_stream=err_buf,
            )
        self.assertEqual(nan_resp["error"]["code"], mcp_server.INTERNAL_ERROR)

    def test_fail_fast_validation_before_any_disk_io(self) -> None:
        from tokens_cli import pricing_coverage, pricing_overrides

        sentinel = "SENTINEL_UNSAFE_COV_8877"
        bad_cases = [
            {"include_coverage": "yes"},
            {"include_coverage": 1},
            {"include_coverage": None},
            {"days": True},
            {"days": False},
            {"days": 0},
            {"days": -5},
            {"days": 3651},
            {"days": "30"},
            {"days": 7.5},
            {"days": None},
            {"include_coverage": False, "days": 0},
            {"include_coverage": False, "days": True},
            {"include_coverage": False, "days": 3651},
            {"sources": "claude"},
            {"sources": []},
            {"include_coverage": True, "sources": []},
            {"include_coverage": False, "sources": []},
            {"sources": 123},
            {"sources": [123]},
            {"sources": [None]},
            {"sources": [""]},
            {"sources": ["   "]},
            {"sources": [f"bogus-{sentinel}"]},
            {"sources": ["claude"] * 10},
            {"include_coverage": False, "sources": ["bogus"]},
            {"unpriced_only": 1},
            {"unpriced_only": "true"},
            {"unpriced_only": None},
            {"timezone": ""},
            {"timezone": "   "},
            {"timezone": 123},
            {"timezone": True},
            {"timezone": f"Mars/{sentinel}"},
            {"timezone": "A" * 500},
            {"include_coverage": False, "timezone": "A" * 500},
            {"timezone": "a/" * 500 + "b"},
            {"include_coverage": False, "timezone": "a/" * 500 + "b"},
            {"timezone": "America/../UTC"},
            {"timezone": "America//Chicago"},
            {"timezone": "America\\Chicago"},
            {"timezone": "A/B/C/D/E"},
            {"timezone": "UTC\x00"},
            {"include_coverage": False, "timezone": "Mars/Olympus"},
            {f"extra_{sentinel}": 1},
        ]

        with mock.patch.object(pricing_catalog, "status_summary") as status_mock, \
                mock.patch.object(pricing_overrides, "load_overrides") as ov_mock, \
                mock.patch("tokens_cli.sources.detect") as detect_mock, \
                mock.patch("tokens_cli.readers.read_all") as read_mock, \
                mock.patch.object(pricing_coverage, "collect_coverage") as cov_mock:
            for args in bad_cases:
                with self.subTest(args=args):
                    with self.assertRaises(mcp_server.ToolArgumentError):
                        mcp_server._tool_pricing_status(args, now=self.now_dt)
                    rpc = self._call_rpc({
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "tools/call",
                        "params": {"name": "tokens_pricing_status", "arguments": args},
                    })
                    self.assertNotIn("error", rpc, args)
                    self.assertTrue(rpc["result"]["isError"], args)
                    err_text = rpc["result"]["content"][0]["text"]
                    self.assertNotIn(sentinel, err_text)
                    self.assertNotIn("tzdata", err_text)
                    self.assertNotIn("site-packages", err_text)
                    self.assertNotIn(str(self.home), err_text)
                    self.assertNotIn(str(self.cache), err_text)
            status_mock.assert_not_called()
            ov_mock.assert_not_called()
            detect_mock.assert_not_called()
            read_mock.assert_not_called()
            cov_mock.assert_not_called()

    def test_collection_incomplete_error_graceful_rpc_response(self) -> None:
        from tokens_cli import readers

        claude_source = next(s for s in source_registry.SOURCES if s.name == "claude")
        with mock.patch("tokens_cli.sources.detect", return_value=([claude_source], [])), \
                mock.patch(
                    "tokens_cli.readers.read_all",
                    side_effect=readers.CollectionIncompleteError("claude", "unsafe_file"),
                ):
            tool_err = io.StringIO()
            tool_resp = self._call_rpc(
                {
                    "jsonrpc": "2.0",
                    "id": 201,
                    "method": "tools/call",
                    "params": {"name": "tokens_pricing_status", "arguments": {"include_coverage": True}},
                },
                err_stream=tool_err,
            )
            res_err = io.StringIO()
            res_resp = self._call_rpc(
                {
                    "jsonrpc": "2.0",
                    "id": 202,
                    "method": "resources/read",
                    "params": {"uri": "tokens://pricing/coverage"},
                },
                err_stream=res_err,
            )

        for resp, err_buf in ((tool_resp, tool_err), (res_resp, res_err)):
            self.assertEqual(resp["error"]["code"], mcp_server.INTERNAL_ERROR)
            self.assertEqual(resp["error"]["message"], "Internal error (CollectionIncompleteError)")
            self.assertNotIn("Traceback", resp["error"]["message"])
            self.assertNotIn(str(self.home), resp["error"]["message"])
            self.assertNotIn(str(self.cache), resp["error"]["message"])
            self.assertIn("CollectionIncompleteError", err_buf.getvalue())
            self.assertNotIn(str(self.home), err_buf.getvalue())

    def test_pricing_coverage_resource_parity_and_readonly(self) -> None:
        before = _snapshot_dir(self.cache)
        records = [
            self._make_record(source="claude", model="claude-sonnet-4.6", day="2026-12-24", inp=1000, out=500),
            self._make_record(source="ccr", model="synthetic-unpriced-ccr", day="2026-12-23", inp=300, out=200),
        ]
        all_detected = list(source_registry.SOURCES)
        with mock.patch("tokens_cli.sources.detect", return_value=(all_detected, [])), \
                mock.patch("tokens_cli.readers.read_all", return_value=records) as read_mock:
            res_payload = mcp_server._resource_pricing_coverage(now=self.now_dt)
            tool_payload = mcp_server._tool_pricing_status({"include_coverage": True}, now=self.now_dt)
            self.assertEqual(read_mock.call_args.kwargs.get("use_cache"), False)

        self.assertEqual(res_payload, tool_payload["coverage"])
        self.assertEqual(res_payload["days"], 30)
        self.assertEqual(res_payload["totals"]["tokens"], 2000)
        self.assertEqual(res_payload["totals"]["priced_tokens"], 1500)
        self.assertEqual(res_payload["totals"]["unpriced_tokens"], 500)
        self.assertEqual(before, _snapshot_dir(self.cache))

    def test_r190_p1_2_spaced_paths_file_uri_and_non_ascii_home_smuggling(self) -> None:
        non_ascii_home = "/opt/\u7528\u6237\u7a7a\u95f4"
        spaced_records = [
            self._make_record(
                source="claude",
                model="/Users/alice/Application Support/SecretProject/weights.gguf",
                day="2026-12-24",
                inp=900,
                out=100,
            ),
            self._make_record(
                source="claude",
                model=f"{self.home}/My Secret Folder/token.key",
                day="2026-12-24",
                inp=800,
                out=100,
            ),
            self._make_record(
                source="claude",
                model=f"custom:{self.home}/My Secret Folder/token.key",
                day="2026-12-24",
                inp=750,
                out=100,
            ),
            self._make_record(
                source="claude",
                model="/home/bob/My Secret Dir/weights.bin",
                day="2026-12-24",
                inp=700,
                out=100,
            ),
            self._make_record(
                source="claude",
                model=r"C:\Users\carol\My Documents\secret_key.gguf",
                day="2026-12-24",
                inp=650,
                out=100,
            ),
            self._make_record(
                source="claude",
                model=r"custom:C:\Users\carol\My Documents\secret_key.gguf",
                day="2026-12-24",
                inp=600,
                out=100,
            ),
            self._make_record(
                source="claude",
                model="file:///Users/eve/secret.pem",
                day="2026-12-24",
                inp=550,
                out=100,
            ),
            self._make_record(
                source="claude",
                model="prefix:/Users/alice/Application Support/SecretProject/weights.gguf",
                day="2026-12-24",
                inp=500,
                out=100,
            ),
            self._make_record(
                source="claude",
                model="foo/Us\u200bers/grace/Application Support/secret.gguf",
                day="2026-12-24",
                inp=450,
                out=100,
            ),
            self._make_record(
                source="claude",
                model="custom:/opt/\u7528\u6237\u200b\u7a7a\u95f4/My Secret Dir/secret_key.gguf",
                day="2026-12-24",
                inp=400,
                out=100,
            ),
        ]

        with mock.patch.dict(os.environ, {"HOME": non_ascii_home}, clear=False), \
                mock.patch("tokens_cli.readers.read_all", return_value=spaced_records):
            res = mcp_server._tool_pricing_status(
                {"include_coverage": True, "sources": ["claude"], "timezone": "UTC"},
                now=self.now_dt,
            )

        cov = res["coverage"]
        serialized = json.dumps(cov, ensure_ascii=False, allow_nan=False)
        for forbidden in (
            str(self.home),
            str(self.cache),
            non_ascii_home,
            "{U+7528}",
            "Application Support",
            "SecretProject",
            "weights.gguf",
            "My Secret Folder",
            "token.key",
            "My Secret Dir",
            "weights.bin",
            "My Documents",
            "secret_key.gguf",
            "secret.pem",
            "secret.gguf",
            "fil[path]",
            "prefi[path]",
            "/Users/",
            "/home/",
            "C:\\Users\\",
            "alice",
            "bob",
            "carol",
            "eve",
            "grace",
        ):
            self.assertNotIn(forbidden, serialized)

        # Verify file:///Users/... becomes exactly [path] and prefix:/Users/... becomes prefix:[path].
        sanitized_models = {row["model"] for row in cov["models"]}
        self.assertIn("[path]", sanitized_models)
        self.assertIn("prefix:[path]", sanitized_models)
        self.assertIn("custom:[path]", sanitized_models)
        self.assertIn("foo[path]", sanitized_models)

    def test_r190_p2_2_single_quote_model_recommendation_preserves_shlex_integrity(self) -> None:
        import shlex

        quote_model = "'" * 160
        records = [
            self._make_record(source="claude", model=quote_model, day="2026-12-24", inp=500, out=100),
        ]
        with mock.patch("tokens_cli.readers.read_all", return_value=records):
            res = mcp_server._tool_pricing_status(
                {"include_coverage": True, "sources": ["claude"], "timezone": "UTC"},
                now=self.now_dt,
            )

        recs = res["coverage"]["recommendations"]
        override_recs = [r for r in recs if r.get("kind") == "set_override"]
        search_recs = [r for r in recs if r.get("kind") == "search_catalog"]
        self.assertEqual(len(override_recs), 1)
        self.assertEqual(len(search_recs), 1)
        for rec in (override_recs[0], search_recs[0]):
            cmd = rec["command"]
            self.assertLessEqual(len(cmd), mcp_server.MAX_COVERAGE_CMD_LEN)
            argv = shlex.split(cmd)
            self.assertIn(quote_model, argv)
        override_argv = shlex.split(override_recs[0]["command"])
        self.assertIn("--input", override_argv)
        self.assertIn("--output", override_argv)


if __name__ == "__main__":
    unittest.main()
