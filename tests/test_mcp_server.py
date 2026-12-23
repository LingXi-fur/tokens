"""Tests for `tokens mcp` zero-dependency local read-only MCP server."""
from __future__ import annotations

from tests import _hermetic  # noqa: F401
from datetime import datetime, timedelta, timezone
import io
import json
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
            mock.patch.object(config, "CCR_ROUTER_FILE", str(self.home / "missing-ccr-router.js")),
            mock.patch.dict(os.environ, {
                "TOKENS_ANTIGRAVITY_DIR": str(self.agy_dir),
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
        self.assertEqual(len(cl_msgs[1]["result"]["tools"]), 8)
        self.assertEqual(len(cl_msgs[2]["result"]["resources"]), 5)
        today_payload = json.loads(cl_msgs[3]["result"]["contents"][0]["text"])
        self.assertEqual(today_payload["period"], "day")
        self.assertEqual(len(cl_msgs[4]["result"]["prompts"]), 3)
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
                "tokens://budget/status",
                "tokens://models/top",
                "tokens://pricing/health",
            ],
        )
        for res_def in resources:
            self.assertEqual(res_def["mimeType"], "application/json")

        # Read all 5 resources and verify schema + zero leaks.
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

        budget = payloads["tokens://budget/status"]
        self.assertTrue(budget["configured"])
        self.assertEqual(budget["monthly_usd"], 80.0)
        self.assertEqual(budget["daily_usd"], 8.0)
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
        self.assertEqual(health["unpriced_model_count"], 1)
        self.assertEqual(health["unpriced_models"], ["synthetic-unpriced-alpha"])
        self.assertEqual(health["unpriced_tokens"], 500)
        self.assertNotIn("path", health)
        self.assertNotIn("http://", health_text)
        self.assertNotIn("https://", health_text)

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
            ["weekly-spend-review", "model-switch-advisor", "budget-health-check"],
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

        # Invalid prompt name or invalid arguments -> -32602
        for bad_params in (
            "bad",
            {},
            {"name": ""},
            {"name": 123},
            {"name": "weekly-spend-review", "arguments": []},
            {"name": "does-not-exist", "arguments": {}},
            {"name": "weekly-spend-review", "arguments": {"lang": "fr"}},
            {"name": "weekly-spend-review", "arguments": {"period": "all"}},
            {"name": "weekly-spend-review", "arguments": {"extra": 1}},
            {"name": "model-switch-advisor", "arguments": {"target_model": ""}},
            {"name": "model-switch-advisor", "arguments": {"target_model": "nonexistent-model-xyz"}},
            {"name": "model-switch-advisor", "arguments": {"period": "year"}},
            {"name": "budget-health-check", "arguments": {"lang": "jp"}},
            {"name": "budget-health-check", "arguments": {"period": "week"}},
        ):
            err = self._call({
                "jsonrpc": "2.0",
                "id": 85,
                "method": "prompts/get",
                "params": bad_params,
            })
            self.assertEqual(err["error"]["code"], -32602, bad_params)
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
                    "assert 'tokens_cli.compare_cli' not in sys.modules"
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
            {"jsonrpc": "2.0", "id": 11, "method": "resources/list"},
            {"jsonrpc": "2.0", "id": 12, "method": "resources/read", "params": {"uri": "tokens://pricing/health"}},
            {"jsonrpc": "2.0", "id": 13, "method": "prompts/list"},
            {"jsonrpc": "2.0", "id": 14, "method": "prompts/get", "params": {"name": "budget-health-check", "arguments": {"lang": "en"}}},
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
        self.assertEqual([r["id"] for r in responses], [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14])
        self.assertEqual(len(responses[2]["result"]["tools"]), 8)
        self.assertEqual(responses[3]["result"]["structuredContent"]["requests"], 3)
        self.assertEqual(len(responses[4]["result"]["structuredContent"]["buckets"]), 7)
        self.assertTrue(responses[5]["result"]["structuredContent"]["read_only_cache"])
        self.assertIn("bundled_official_model_count", responses[6]["result"]["structuredContent"])
        self.assertNotIn("config_path", responses[7]["result"]["structuredContent"])
        self.assertEqual(responses[8]["result"]["structuredContent"]["period"], "week")
        self.assertFalse(responses[9]["result"]["isError"])
        self.assertEqual(responses[9]["result"]["structuredContent"]["target_model"], "claude-sonnet-4.6")
        self.assertEqual(len(responses[10]["result"]["resources"]), 5)
        health = json.loads(responses[11]["result"]["contents"][0]["text"])
        self.assertNotIn("path", health)
        self.assertNotIn("http://", responses[11]["result"]["contents"][0]["text"])
        self.assertNotIn("https://", responses[11]["result"]["contents"][0]["text"])
        self.assertEqual(len(responses[12]["result"]["prompts"]), 3)
        self.assertIn("Budget Status", responses[13]["result"]["messages"][0]["content"]["text"])


if __name__ == "__main__":
    unittest.main()
