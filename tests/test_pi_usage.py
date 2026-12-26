from tests import _hermetic  # noqa: F401
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from tokens_cli import (  # noqa: E402
    card,
    completion_cli,
    config,
    doctor,
    line,
    pi_usage,
    quota,
    readers,
    sources,
    wrapped_cli,
)


def _write_jsonl(path: Path, entries) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        entry if isinstance(entry, str) else json.dumps(entry, ensure_ascii=False)
        for entry in entries
    ]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


class PiDiscoveryTests(unittest.TestCase):
    def test_platform_default_paths_and_env_override(self):
        self.assertEqual(
            "/synthetic/home/.pi/agent/sessions",
            config.resolve_pi_sessions_dir(env={}, home="/synthetic/home", platform="linux"),
        )
        self.assertEqual(
            "/synthetic/home/.pi/agent/sessions",
            config.resolve_pi_sessions_dir(env={}, home="/synthetic/home", platform="darwin"),
        )
        self.assertEqual(
            r"C:\SyntheticUser\.pi\agent\sessions",
            config.resolve_pi_sessions_dir(env={}, home=r"C:\SyntheticUser", platform="win32"),
        )
        self.assertEqual(
            "/custom/pi/sessions",
            config.resolve_pi_sessions_dir(
                env={"PI_CODING_AGENT_DIR": "/custom/pi"},
                home="/synthetic/home",
                platform="linux",
            ),
        )
        self.assertEqual(
            r"D:\custom-pi\sessions",
            config.resolve_pi_sessions_dir(
                env={"PI_CODING_AGENT_DIR": r"D:\custom-pi"},
                home=r"C:\SyntheticUser",
                platform="win32",
            ),
        )

    def test_display_path_is_compact_and_never_leaks_home(self):
        darwin_hint = sources.display_path("pi", env={"HOME": "/Users/realuser"}, platform="darwin")
        linux_hint = sources.display_path("pi", env={"HOME": "/home/realuser"}, platform="linux")
        win_hint = sources.display_path(
            "pi", env={"USERPROFILE": r"C:\Users\runneradmin"}, platform="win32"
        )
        self.assertEqual("~/.pi/agent/sessions", darwin_hint)
        self.assertEqual("~/.pi/agent/sessions", linux_hint)
        self.assertEqual(r"%USERPROFILE%\.pi\agent\sessions", win_hint)
        self.assertNotIn("realuser", darwin_hint)
        self.assertNotIn("realuser", linux_hint)
        self.assertNotIn("runneradmin", win_hint)

        # Override inside HOME / USERPROFILE is compacted.
        self.assertEqual(
            "~/my-pi/sessions",
            sources.display_path(
                "pi",
                env={"HOME": "/Users/alice", "PI_CODING_AGENT_DIR": "/Users/alice/my-pi"},
                platform="darwin",
            ),
        )
        self.assertEqual(
            r"%USERPROFILE%\my-pi\sessions",
            sources.display_path(
                "pi",
                env={
                    "USERPROFILE": r"C:\Users\Alice",
                    "PI_CODING_AGENT_DIR": r"c:\users\alice\my-pi",
                },
                platform="win32",
            ),
        )
        self.assertEqual(
            "/synthetic/pi/sessions",
            sources.display_path(
                "pi",
                env={"HOME": "/Users/alice", "PI_CODING_AGENT_DIR": "/synthetic/pi"},
                platform="linux",
            ),
        )

    def test_discover_recursive_override_and_symlink_safety(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            agent_dir = root / "pi-agent"
            sessions_dir = agent_dir / "sessions"
            outside = root / "outside.jsonl"
            outside.write_text("{}\n", encoding="utf-8")
            outside_dir = root / "outside-dir"
            outside_dir.mkdir()
            (outside_dir / "escape.jsonl").write_text("{}\n", encoding="utf-8")

            f_nested = _write_jsonl(
                sessions_dir / "--Users-demo-repo--" / "2026-12-20T10-00-00_s1.jsonl",
                [],
            )
            f_direct = _write_jsonl(agent_dir / "--direct--" / "s2.jsonl", [])
            f_top = _write_jsonl(agent_dir / "s3.jsonl", [])
            # Non-jsonl file must be ignored.
            (sessions_dir / "notes.txt").write_text("ignore", encoding="utf-8")

            # Symlinks escaping root must be skipped safely.
            try:
                os.symlink(outside, sessions_dir / "escape-file.jsonl")
                os.symlink(outside_dir, sessions_dir / "escape-dir")
            except (OSError, NotImplementedError):
                pass

            with mock.patch.dict(os.environ, {"PI_CODING_AGENT_DIR": str(agent_dir)}, clear=False), \
                    mock.patch("builtins.open", side_effect=AssertionError("discover must not open files")):
                found = pi_usage.discover()

            self.assertEqual(sorted([str(f_nested), str(f_direct), str(f_top)]), found)
            self.assertFalse(any("escape" in p for p in found))
            self.assertFalse(any("notes.txt" in p for p in found))

    def test_hermetic_isolates_pi_coding_agent_dir(self):
        env_val = os.environ.get("PI_CODING_AGENT_DIR", "")
        self.assertTrue(env_val)
        self.assertIn("tokens-tests-cache-", env_val)
        self.assertFalse(os.path.exists(env_val))


class PiParseAndPrivacyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.agent_dir = self.root / "pi-agent"
        self.sessions_dir = self.agent_dir / "sessions"
        self.cache_dir = self.root / "cache"
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.patches = [
            mock.patch.object(config, "PI_SESSIONS_DIR", str(self.sessions_dir)),
            mock.patch.object(config, "CACHE_DIR", str(self.cache_dir)),
            mock.patch.object(config, "CACHE_FILE", str(self.cache_dir / "records-v8.json")),
            mock.patch.object(config, "TZ", ZoneInfo("UTC")),
            mock.patch.dict(os.environ, {"PI_CODING_AGENT_DIR": str(self.agent_dir)}, clear=False),
        ]
        for patcher in self.patches:
            patcher.start()

    def tearDown(self):
        for patcher in reversed(self.patches):
            patcher.stop()
        self.tmp.cleanup()

    def test_tree_model_inheritance_dedup_normalization_and_privacy(self):
        ts_ms = int(datetime(2026, 12, 20, 10, 5, 0, tzinfo=timezone.utc).timestamp() * 1000)
        log = _write_jsonl(
            self.sessions_dir / "--Users-alice-secret-repo--" / "2026-12-20_fallback-stem.jsonl",
            [
                {
                    "type": "session",
                    "version": 3,
                    "id": "pi-session-001",
                    "timestamp": "2026-12-20T10:00:00.000Z",
                    "cwd": "/Users/alice/SECRET_CWD_PATH",
                },
                {
                    "type": "model_change",
                    "id": "mc-1",
                    "parentId": None,
                    "timestamp": "2026-12-20T10:00:01Z",
                    "provider": "anthropic",
                    "modelId": "anthropic/claude-sonnet-4.6",
                },
                {
                    "type": "message",
                    "id": "u-1",
                    "parentId": "mc-1",
                    "timestamp": "2026-12-20T10:00:02.000Z",
                    "message": {
                        "role": "user",
                        "content": [{"type": "text", "text": "SECRET_USER_PROMPT"}],
                    },
                },
                # Branch A turn 1: no inline model -> inherits mc-1 ("claude-sonnet-4.6")
                {
                    "type": "message",
                    "id": "a-1",
                    "parentId": "u-1",
                    "timestamp": "2026-12-20T10:00:05.5Z",  # 1-digit frac (Py3.9 test)
                    "message": {
                        "role": "assistant",
                        "content": [
                            {"type": "thinking", "thinking": "SECRET_THINKING"},
                            {"type": "text", "text": "SECRET_ASSISTANT_PROSE"},
                            {"type": "toolCall", "arguments": {"cmd": "SECRET_TOOL_ARG"}},
                        ],
                        "usage": {
                            "input": 100,
                            "output": 50,
                            "cacheRead": 200,
                            "cacheWrite": 30,
                            "totalTokens": 380,
                        },
                    },
                },
                # Exact duplicate entry id -> deduplicated.
                {
                    "type": "message",
                    "id": "a-1",
                    "parentId": "u-1",
                    "timestamp": "2026-12-20T10:00:05.5Z",
                    "message": {
                        "role": "assistant",
                        "usage": {
                            "input": 999,
                            "output": 999,
                            "totalTokens": 1998,
                        },
                    },
                },
                # Branch B forks from u-1 and changes model.
                {
                    "type": "model_change",
                    "id": "mc-2",
                    "parentId": "u-1",
                    "timestamp": "2026-12-20T10:01:00.000Z",
                    "provider": "openai",
                    "modelId": "gpt-5.1",
                },
                # Branch B turn: inherits mc-2 ("gpt-5.1"), totalTokens=0 computed from components.
                {
                    "type": "message",
                    "id": "a-2",
                    "parentId": "mc-2",
                    "timestamp": "2026-12-20T10:01:10.1234Z",  # 4-digit frac (Py3.9 test)
                    "message": {
                        "role": "assistant",
                        "content": "SECRET_BRANCH_B",
                        "usage": {
                            "input": 40,
                            "output": 10,
                            "cacheRead": 5,
                            "cacheWrite": 2,
                            "totalTokens": 0,
                        },
                    },
                },
                # Branch A turn 2 AFTER mc-2 in file order -> MUST still inherit mc-1 ("claude-sonnet-4.6"), NOT mc-2!
                {
                    "type": "message",
                    "id": "a-3",
                    "parentId": "a-1",
                    "timestamp": None,
                    "message": {
                        "role": "assistant",
                        "timestamp": ts_ms,  # epoch ms fallback
                        "usage": {"input": 20, "output": 5},
                    },
                },
                # Inline model with reseller prefix preserved; uppercase first-party stripped.
                {
                    "type": "message",
                    "id": "a-4",
                    "parentId": "a-3",
                    "timestamp": "2026-12-20T10:06:00.000Z",
                    "message": {
                        "role": "assistant",
                        "provider": "bedrock",
                        "model": "bedrock/anthropic.claude-sonnet-4.6",
                        "usage": {"input": 10, "output": 4, "totalTokens": 14},
                    },
                },
                {
                    "type": "message",
                    "id": "a-5",
                    "parentId": "a-4",
                    "timestamp": "2026-12-20T10:07:00.000Z",
                    "message": {
                        "role": "assistant",
                        "model": "ANTHROPIC/claude-opus-4.6",
                        "usage": {"input": 15, "output": 5, "totalTokens": 20},
                    },
                },
                # Orphan parentId falls back to last seen model_change ("gpt-5.1").
                {
                    "type": "message",
                    "id": "a-6",
                    "parentId": "missing-node",
                    "timestamp": "2026-12-20T10:08:00.000Z",
                    "message": {
                        "role": "assistant",
                        "usage": {"input": 7, "output": 3, "totalTokens": 10},
                    },
                },
            ],
        )

        records, partial = pi_usage.parse_state(str(log))
        self.assertEqual(0, partial)
        self.assertEqual(6, len(records))

        r0, r1, r2, r3, r4, r5 = records
        for rec in records:
            self.assertEqual(readers._RECORD_FIELDS, set(rec.keys()))
            self.assertNotIn("cwd", rec)
            self.assertEqual("pi", rec["source"])
            self.assertEqual("pi-session-001", rec["session"])
            self.assertTrue(readers._cached_billing_valid(rec["billing"], "pi"))

        self.assertEqual("claude-sonnet-4.6", r0["model"])
        self.assertEqual(380, r0["total"])
        self.assertEqual([100, 50, 200, 30, 0], r0["billing"]["parts"])
        self.assertFalse(r0["billing"]["uncertain"])
        self.assertEqual(([100, 50, 200, 30, 0], False), readers.billing_view(r0))

        self.assertEqual("gpt-5.1", r1["model"])
        self.assertEqual(57, r1["total"])
        self.assertEqual([40, 10, 5, 2, 0], r1["billing"]["parts"])

        self.assertEqual("claude-sonnet-4.6", r2["model"])
        self.assertEqual(25, r2["total"])
        self.assertEqual("2026-12-20", r2["date"])

        self.assertEqual("bedrock/anthropic.claude-sonnet-4.6", r3["model"])
        self.assertEqual("claude-opus-4.6", r4["model"])
        self.assertEqual("gpt-5.1", r5["model"])

        serialized = json.dumps(records, ensure_ascii=False)
        for canary in (
            "SECRET_CWD_PATH",
            "SECRET_USER_PROMPT",
            "SECRET_THINKING",
            "SECRET_ASSISTANT_PROSE",
            "SECRET_TOOL_ARG",
            "SECRET_BRANCH_B",
        ):
            self.assertNotIn(canary, serialized)

    def test_malformed_lines_zero_negative_and_cyclic_parents(self):
        log = _write_jsonl(
            self.sessions_dir / "fallback-name.jsonl",
            [
                "",
                "{corrupt json",
                "[]",
                "123",
                # Cyclic parentIds must terminate cleanly and fall back to "unknown".
                {"type": "message", "id": "c-1", "parentId": "c-2", "timestamp": "2026-12-20T12:00:00Z", "message": {"role": "user", "content": "hi"}},
                {"type": "message", "id": "c-2", "parentId": "c-1", "timestamp": "2026-12-20T12:00:01Z", "message": {"role": "assistant", "usage": {"input": 10, "output": 2}}},
                # Zero-token assistant entry -> skipped without incrementing partial.
                {"type": "message", "id": "z-1", "timestamp": "2026-12-20T12:00:02Z", "message": {"role": "assistant", "usage": {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0, "totalTokens": 0}}},
                # Negative / bool / float / string tokens -> skipped & partial++.
                {"type": "message", "id": "bad-neg", "timestamp": "2026-12-20T12:00:03Z", "message": {"role": "assistant", "usage": {"input": -1, "output": 5}}},
                {"type": "message", "id": "bad-bool", "timestamp": "2026-12-20T12:00:04Z", "message": {"role": "assistant", "usage": {"input": True, "output": 5}}},
                {"type": "message", "id": "bad-float", "timestamp": "2026-12-20T12:00:05Z", "message": {"role": "assistant", "usage": {"input": 1.5, "output": 5}}},
                {"type": "message", "id": "bad-str", "timestamp": "2026-12-20T12:00:06Z", "message": {"role": "assistant", "usage": {"input": "10", "output": 5}}},
                # Missing timestamp -> skipped & partial++ & MISSING_TIME_COUNT++.
                {"type": "message", "id": "no-ts", "message": {"role": "assistant", "usage": {"input": 10, "output": 2}}},
                # Invalid/zero/missing-ts entry must NOT shadow a later valid entry with the same id.
                {"type": "message", "id": "shadow-id", "timestamp": "2026-12-20T12:00:07Z", "message": {"role": "assistant", "usage": {"input": 0, "output": 0}}},
                {"type": "message", "id": "shadow-id", "timestamp": "2026-12-20T12:00:08Z", "message": {"role": "assistant", "usage": {"input": 8, "output": 4}}},
                {"type": "message", "id": "shadow-id", "timestamp": "2026-12-20T12:00:09Z", "message": {"role": "assistant", "usage": {"input": 99, "output": 99}}},
            ],
        )
        before_missing = pi_usage.MISSING_TIME_COUNT
        before_zero = pi_usage.ZERO_TOKEN_COUNT
        records, partial = pi_usage.parse_state(str(log))
        self.assertEqual(2, len(records))
        self.assertEqual("fallback-name", records[0]["session"])
        self.assertEqual("unknown", records[0]["model"])
        self.assertEqual(12, records[0]["total"])
        self.assertEqual(12, records[1]["total"])
        # 3 corrupt lines + 4 invalid token entries + 1 missing ts = 8
        self.assertEqual(8, partial)
        self.assertEqual(before_missing + 1, pi_usage.MISSING_TIME_COUNT)
        self.assertEqual(before_zero + 2, pi_usage.ZERO_TOKEN_COUNT)

    def test_dual_timezone_date_bucketing(self):
        # 2026-12-20T20:00:00Z -> 2026-12-20 in UTC, 2026-12-21 in Asia/Shanghai.
        log = _write_jsonl(
            self.sessions_dir / "tz.jsonl",
            [
                {
                    "type": "message",
                    "id": "tz-1",
                    "timestamp": "2026-12-20T20:00:00Z",
                    "message": {
                        "role": "assistant",
                        "model": "claude-sonnet-4.6",
                        "usage": {"input": 10, "output": 5, "totalTokens": 15},
                    },
                }
            ],
        )
        with mock.patch.object(config, "TZ", ZoneInfo("UTC")):
            utc_recs = pi_usage.parse(str(log))
        with mock.patch.object(config, "TZ", ZoneInfo("Asia/Shanghai")):
            sh_recs = pi_usage.parse(str(log))
        self.assertEqual("2026-12-20", utc_recs[0]["date"])
        self.assertTrue(utc_recs[0]["ts"].endswith("+00:00"))
        self.assertEqual("2026-12-21", sh_recs[0]["date"])
        self.assertTrue(sh_recs[0]["ts"].endswith("+08:00"))

    def test_read_all_cache_roundtrip_and_source_registry_metadata(self):
        _write_jsonl(
            self.sessions_dir / "--repo--" / "s1.jsonl",
            [
                {"type": "session", "id": "sess-cache", "timestamp": "2026-12-20T09:00:00Z"},
                {
                    "type": "message",
                    "id": "m1",
                    "timestamp": "2026-12-20T09:01:00Z",
                    "message": {
                        "role": "assistant",
                        "model": "gpt-5.1",
                        "usage": {"input": 50, "output": 20, "cacheRead": 10, "cacheWrite": 5},
                    },
                },
            ],
        )
        cold = readers.read_all(sources=["pi"], use_cache=True)
        warm = readers.read_all(sources=["pi"], use_cache=True)
        self.assertEqual(1, len(cold))
        self.assertEqual(cold, warm)
        self.assertEqual(85, cold[0]["total"])

        meta = sources.BY_NAME["pi"]
        self.assertEqual("Pi", meta.label)
        self.assertEqual("Pi", meta.short_label)
        self.assertTrue(meta.color.startswith("#"))
        self.assertFalse(meta.quota_supported)
        self.assertNotIn("pi", quota.DEFAULT_SOURCES)
        self.assertEqual("Pi", card.SOURCE_LABELS["pi"])
        self.assertEqual("Pi", line.SHORT_SOURCE_LABELS["pi"])
        self.assertEqual("Pi", wrapped_cli._SOURCE_LABELS["pi"])
        for shell in completion_cli.SHELLS:
            self.assertIn("pi", completion_cli.generate(shell))

    def test_doctor_discovers_pi_and_uses_compact_display_path(self):
        fake_home = str(self.root / "fake-home")
        fake_agent = str(Path(fake_home) / "custom-pi")
        _write_jsonl(
            Path(fake_agent) / "sessions" / "--proj--" / "doc.jsonl",
            [
                {
                    "type": "session",
                    "id": "doc-sess",
                    "timestamp": "2026-12-20T12:00:00Z",
                    "cwd": "/Users/secret/project",
                },
                {
                    "type": "message",
                    "id": "d1",
                    "timestamp": "2026-12-20T12:00:05Z",
                    "message": {
                        "role": "assistant",
                        "content": "SECRET_DOCTOR_CONTENT",
                        "model": "claude-sonnet-4.6",
                        "usage": {"input": 100, "output": 20},
                    },
                },
            ],
        )
        with mock.patch.dict(
            os.environ,
            {"HOME": fake_home, "USERPROFILE": fake_home, "PI_CODING_AGENT_DIR": fake_agent},
            clear=False,
        ):
            report = doctor.collect(sources=["pi"])
            buf = io.StringIO()
            with mock.patch("sys.stdout", buf):
                doctor.print_report(report)
        text = buf.getvalue()
        src_rows = {row["source"]: row for row in report["sources"]}
        self.assertTrue(src_rows["pi"]["exists"])
        self.assertEqual(1, src_rows["pi"]["files"])
        self.assertEqual(1, src_rows["pi"]["readable"])
        expected_display = (
            "%USERPROFILE%\\custom-pi\\sessions"
            if os.name == "nt"
            else "~/custom-pi/sessions"
        )
        self.assertIn(expected_display, text)
        pi_lines = [
            ln for ln in text.splitlines()
            if ln.lstrip().startswith(("pi ", "Pi "))
        ]
        self.assertEqual(2, len(pi_lines), text)
        for ln in pi_lines:
            self.assertIn(expected_display, ln)
            self.assertNotIn("fake-home", ln)
        self.assertNotIn("SECRET_DOCTOR_CONTENT", text)
        self.assertNotIn("/Users/secret/project", text)

    def test_hardening_non_utf8_empty_non_finite_huge_ints_and_permissions(self):
        # Empty file returns cleanly with 0 partial.
        empty_log = self.sessions_dir / "empty.jsonl"
        empty_log.parent.mkdir(parents=True, exist_ok=True)
        empty_log.write_bytes(b"")
        self.assertEqual(([], 0), pi_usage.parse_state(str(empty_log)))

        # Truncated UTF-8, NaN/Infinity, bool/neg/huge tokens, and huge int timestamp.
        huge_ts_line = '{"type":"message","id":"ts-huge","timestamp":' + ("9" * 400) + ',"message":{"role":"assistant","usage":{"input":10,"output":2}}}'
        bad_bytes_log = self.sessions_dir / "hardening.jsonl"
        payload = (
            b'{"type":"message","id":"bad-utf8","timestamp":"2026-12-20T12:00:00Z","message":{"role":"assistant","content":"\xff\xfe","usage":{"input":12,"output":3}}}\n'
            b'{"type":"message","id":"bad-utf8-broken","content":"\xff\n'
            b'{"type":"message","id":"nan-tok","timestamp":"2026-12-20T12:00:01Z","message":{"role":"assistant","usage":{"input":NaN,"output":5}}}\n'
            b'{"type":"message","id":"inf-tok","timestamp":"2026-12-20T12:00:02Z","message":{"role":"assistant","usage":{"input":Infinity,"output":5}}}\n'
            b'{"type":"message","id":"neg-inf","timestamp":"2026-12-20T12:00:03Z","message":{"role":"assistant","usage":{"input":-Infinity,"output":5}}}\n'
            b'{"type":"message","id":"huge-tok","timestamp":"2026-12-20T12:00:04Z","message":{"role":"assistant","usage":{"input":9007199254740993,"output":1}}}\n'
            b'{"type":"message","id":"neg-ts","timestamp":-1000,"message":{"role":"assistant","usage":{"input":10,"output":2}}}\n'
            b'{"type":"message","id":"bool-ts","timestamp":true,"message":{"role":"assistant","usage":{"input":10,"output":2}}}\n'
            b'{"type":"message","id":"nan-ts","timestamp":NaN,"message":{"role":"assistant","usage":{"input":10,"output":2}}}\n'
            + huge_ts_line.encode("utf-8") + b"\n"
            b'{"type":"message","id":"huge-int-digits","timestamp":"2026-12-20T12:00:05Z","message":{"role":"assistant","usage":{"input":' + (b"9" * 4500) + b',"output":1}}}\n'
            b'{"type":"message","id":"good-after","timestamp":"2026-12-20T12:00:06Z","message":{"role":"assistant","model":"gpt-5.1","usage":{"input":20,"output":5,"cacheRead":2,"cacheWrite":1}}}\n'
        )
        bad_bytes_log.write_bytes(payload)

        records, partial = pi_usage.parse_state(str(bad_bytes_log))
        self.assertEqual(2, len(records))
        self.assertEqual(15, records[0]["total"])
        self.assertEqual(28, records[1]["total"])
        self.assertEqual("gpt-5.1", records[1]["model"])
        # 10 malformed/invalid lines: broken utf8, nan, inf, -inf, huge-tok, neg-ts, bool-ts, nan-ts, huge-ts, huge-int-digits
        self.assertEqual(10, partial)

        # Permission error on a directory during discover does not abort scanning sibling dirs.
        good_dir = self.sessions_dir / "good-dir"
        denied_dir = self.sessions_dir / "denied-dir"
        good_dir.mkdir(parents=True, exist_ok=True)
        denied_dir.mkdir(parents=True, exist_ok=True)
        good_file = _write_jsonl(
            good_dir / "ok.jsonl",
            [
                {
                    "type": "message",
                    "id": "m-ok",
                    "timestamp": "2026-12-20T12:10:00Z",
                    "message": {"role": "assistant", "usage": {"input": 7, "output": 3}},
                }
            ],
        )

        real_scandir = os.scandir

        def flaky_scandir(path="."):
            if os.fspath(path) == str(denied_dir):
                raise PermissionError("access denied")
            return real_scandir(path)

        with mock.patch("os.scandir", side_effect=flaky_scandir):
            found = pi_usage.discover()
        self.assertIn(str(good_file), found)

        # PermissionError reading one file via read_all records read_failed and keeps sibling records.
        real_open = open

        def flaky_open(path, *args, **kwargs):
            if os.fspath(path) == str(bad_bytes_log):
                raise PermissionError("cannot read")
            return real_open(path, *args, **kwargs)

        report = {}
        with mock.patch("builtins.open", side_effect=flaky_open):
            all_recs = readers.read_all(sources=["pi"], use_cache=False, collection_report=report)
        self.assertEqual(1, len(all_recs))
        self.assertEqual(10, all_recs[0]["total"])
        self.assertEqual(1, report.get("skipped", {}).get("pi", {}).get("read_failed"))

    def test_discover_handles_bind_mount_dir_inode_cycle(self):
        nested = self.sessions_dir / "a" / "b"
        nested.mkdir(parents=True, exist_ok=True)
        f_ok = _write_jsonl(nested / "loop.jsonl", [])
        # Simulate two distinct paths sharing the same directory inode.
        fake_stat_result = os.stat(nested)
        real_stat = os.stat

        def aliased_stat(path, *args, **kwargs):
            if os.fspath(path) == str(self.sessions_dir / "a"):
                return fake_stat_result
            return real_stat(path, *args, **kwargs)

        with mock.patch("os.stat", side_effect=aliased_stat):
            found = pi_usage.discover()
        self.assertEqual([], found)
        self.assertTrue(f_ok.exists())


class PiRootInspectorTests(unittest.TestCase):
    def test_empty_defaults_and_privacy_contract_all_platforms(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake_home = Path(tmp) / "synthetic-alice"
            for plat, env in (
                ("darwin", {}),
                ("linux", {}),
                ("win32", {}),
            ):
                home_arg = r"C:\SyntheticUser" if plat == "win32" else str(fake_home)
                report = pi_usage.inspect_pi_roots(
                    home=home_arg,
                    env=env,
                    platform_name=plat,
                )
                self.assertEqual(
                    {"source", "configured_override", "roots", "summary"},
                    set(report.keys()),
                )
                self.assertEqual("pi", report["source"])
                self.assertFalse(report["configured_override"])
                self.assertEqual(1, len(report["roots"]))
                self.assertEqual(
                    {
                        "total_candidates": 1,
                        "existing_roots": 0,
                        "unique_active_roots": 0,
                        "deduped_roots": 0,
                        "total_session_files": 0,
                    },
                    report["summary"],
                )
                row = report["roots"][0]
                self.assertEqual(
                    {"source_kind", "exists", "session_file_count", "deduped_duplicate"},
                    set(row.keys()),
                )
                self.assertEqual("default", row["source_kind"])
                self.assertFalse(row["exists"])
                self.assertEqual(0, row["session_file_count"])
                self.assertFalse(row["deduped_duplicate"])

                serialized = json.dumps(report, allow_nan=False)
                for forbidden in (
                    str(fake_home),
                    "synthetic-alice",
                    "SyntheticUser",
                    "/Users/",
                    "/home/",
                    "C:\\",
                    ".pi",
                ):
                    self.assertNotIn(forbidden, serialized)

    def test_deterministic_order_env_override_and_dedup_invariants(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake_home = root / "home-private"
            default_sessions = fake_home / ".pi" / "agent" / "sessions"
            custom_dir = root / "env-custom-secret"

            _write_jsonl(default_sessions / "--proj--" / "s1.jsonl", [])
            f_custom = _write_jsonl(custom_dir / "sessions" / "--p--" / "c1.jsonl", [])
            _write_jsonl(custom_dir / "direct.jsonl", [])
            (custom_dir / "notes.txt").write_text("ignore", encoding="utf-8")

            outside = root / "outside-secret.jsonl"
            outside.write_text("{}\n", encoding="utf-8")

            # Hardlink of c1.jsonl inside default_sessions must NOT double-count.
            hl_ok = False
            hl_target = default_sessions / "--proj--" / "hardlink-c1.jsonl"
            try:
                os.link(f_custom, hl_target)
                hl_ok = True
            except (OSError, NotImplementedError):
                hl_ok = False

            # Escaping symlink & self-loop symlink inside custom_dir must be skipped.
            try:
                os.symlink(outside, custom_dir / "escape.jsonl")
                os.symlink(custom_dir, custom_dir / "self-loop")
            except (OSError, NotImplementedError):
                pass

            # Symlinked alias root pointing to custom_dir must be flagged deduped_duplicate.
            alias_root = root / "alias-pi"
            symlink_ok = False
            try:
                os.symlink(custom_dir, alias_root)
                symlink_ok = True
            except (OSError, NotImplementedError):
                symlink_ok = False

            is_win = sys.platform == "win32"
            test_platform = "win32" if is_win else "linux"
            env_sep = ";" if is_win else ":"
            override_entries = [str(custom_dir)]
            if symlink_ok:
                override_entries.append(str(alias_root))
            override_entries.append(str(default_sessions))
            env_map = {"PI_CODING_AGENT_DIR": env_sep.join(override_entries)}

            with mock.patch("builtins.open", side_effect=AssertionError("inspect_pi_roots must never open files")):
                report = pi_usage.inspect_pi_roots(
                    home=str(fake_home),
                    env=env_map,
                    platform_name=test_platform,
                )

            self.assertEqual("pi", report["source"])
            self.assertTrue(report["configured_override"])
            expected_env_count = len(override_entries)
            expected_total = expected_env_count + 1
            self.assertEqual(expected_total, len(report["roots"]))
            self.assertEqual(
                ["env"] * expected_env_count + ["default"],
                [r["source_kind"] for r in report["roots"]],
            )

            # Entry 0 owns custom_dir (2 jsonl files: c1.jsonl + direct.jsonl).
            self.assertTrue(report["roots"][0]["exists"])
            self.assertEqual(2, report["roots"][0]["session_file_count"])
            self.assertFalse(report["roots"][0]["deduped_duplicate"])

            if symlink_ok:
                self.assertTrue(report["roots"][1]["exists"])
                self.assertTrue(report["roots"][1]["deduped_duplicate"])
                self.assertEqual(0, report["roots"][1]["session_file_count"])

            # Explicit env entry for default_sessions owns s1.jsonl (hardlink deduped).
            default_env_row = report["roots"][expected_env_count - 1]
            self.assertTrue(default_env_row["exists"])
            self.assertFalse(default_env_row["deduped_duplicate"])
            self.assertEqual(1, default_env_row["session_file_count"])

            # Trailing default row is deduped against the earlier env entry.
            default_row = report["roots"][-1]
            self.assertTrue(default_row["exists"])
            self.assertTrue(default_row["deduped_duplicate"])
            self.assertEqual(0, default_row["session_file_count"])

            summary = report["summary"]
            self.assertEqual(expected_total, summary["total_candidates"])
            self.assertEqual(3, summary["total_session_files"])
            self.assertEqual(
                summary["existing_roots"],
                summary["unique_active_roots"] + summary["deduped_roots"],
            )
            if hl_ok:
                self.assertEqual(3, summary["total_session_files"])

            serialized = json.dumps(report, allow_nan=False)
            for forbidden in (
                str(root),
                "home-private",
                "env-custom-secret",
                "alias-pi",
                "outside-secret",
                "/Users/",
                "/home/",
                "C:\\",
            ):
                self.assertNotIn(forbidden, serialized)

    def test_symlink_loop_dangling_nul_and_permission_errors_degrade_safely(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            loop_a = root / "loop-a"
            loop_b = root / "loop-b"
            dangling = root / "dangling"
            denied = root / "denied"
            denied.mkdir()
            reg_file = root / "not-a-dir"
            reg_file.write_text("x", encoding="utf-8")

            try:
                os.symlink(loop_b, loop_a)
                os.symlink(loop_a, loop_b)
                os.symlink(root / "does-not-exist", dangling)
            except (OSError, NotImplementedError):
                pass

            env_val = os.pathsep.join(
                [str(loop_a), str(dangling), str(denied), str(reg_file), "bad\x00path"]
            )
            real_scandir = os.scandir

            def flaky_scandir(path="."):
                if os.fspath(path) == str(denied):
                    raise PermissionError("access denied")
                return real_scandir(path)

            with mock.patch("os.scandir", side_effect=flaky_scandir), \
                    mock.patch("builtins.open", side_effect=AssertionError("must never open files")):
                report = pi_usage.inspect_pi_roots(
                    home=str(root / "empty-home"),
                    env={"PI_CODING_AGENT_DIR": env_val},
                )

            self.assertTrue(report["configured_override"])
            env_rows = [r for r in report["roots"] if r["source_kind"] == "env"]
            self.assertEqual(5, len(env_rows))
            for idx in (0, 1, 3, 4):
                self.assertFalse(env_rows[idx]["exists"])
                self.assertEqual(0, env_rows[idx]["session_file_count"])
                self.assertFalse(env_rows[idx]["deduped_duplicate"])
            self.assertTrue(env_rows[2]["exists"])
            self.assertEqual(0, env_rows[2]["session_file_count"])
            self.assertFalse(env_rows[2]["deduped_duplicate"])
            self.assertEqual(
                report["summary"]["existing_roots"],
                report["summary"]["unique_active_roots"] + report["summary"]["deduped_roots"],
            )

            serialized = json.dumps(report, allow_nan=False)
            self.assertNotIn(str(root), serialized)
            self.assertNotIn("loop-a", serialized)
            self.assertNotIn("dangling", serialized)
            self.assertNotIn("bad", serialized)

    def test_windows_override_separator_and_separator_only(self):
        sep_only = pi_usage.inspect_pi_roots(
            home=r"C:\SyntheticUser",
            env={"PI_CODING_AGENT_DIR": ";;;   ;"},
            platform_name="win32",
        )
        self.assertFalse(sep_only["configured_override"])
        self.assertEqual(1, sep_only["summary"]["total_candidates"])

        multi = pi_usage.inspect_pi_roots(
            home=r"C:\SyntheticUser",
            env={"PI_CODING_AGENT_DIR": r"D:\one;D:\two;   "},
            platform_name="win32",
        )
        self.assertTrue(multi["configured_override"])
        self.assertEqual(3, multi["summary"]["total_candidates"])
        self.assertEqual(["env", "env", "default"], [r["source_kind"] for r in multi["roots"]])
        serialized = json.dumps(multi, allow_nan=False)
        self.assertNotIn(r"D:\one", serialized)
        self.assertNotIn(r"D:\two", serialized)
        self.assertNotIn(r"C:\SyntheticUser", serialized)


class TestPiUsageFastPath(unittest.TestCase):
    def test_lazy_import_isolated_empty_home(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = {
                "HOME": tmp,
                "USERPROFILE": tmp,
                "PYTHONPATH": str(ROOT / "src"),
                "PATH": os.environ.get("PATH", ""),
            }
            for hint in ("SystemRoot", "PATHEXT"):
                if hint in os.environ:
                    env[hint] = os.environ[hint]
            code = (
                "import sys\n"
                "import tokens_cli.config\n"
                "before = set(sys.modules)\n"
                "import tokens_cli.pi_usage as m\n"
                "forbidden = ('urllib.request', 'http.client', 'ssl', 'socket', "
                "'concurrent.futures', 'decimal', 'sqlite3', "
                "'tokens_cli.pricing_catalog', 'tokens_cli.readers')\n"
                "loaded = [name for name in forbidden if name in sys.modules and name not in before]\n"
                "assert not loaded, f'eagerly imported: {loaded}'\n"
                "assert m.pricing_catalog is sys.modules['tokens_cli.pricing_catalog']\n"
                "assert m.__dict__['pricing_catalog'] is m.pricing_catalog\n"
                "assert m.readers is sys.modules['tokens_cli.readers']\n"
                "assert m.__dict__['readers'] is m.readers\n"
            )
            proc = subprocess.run(
                [sys.executable, "-c", code],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(0, proc.returncode, proc.stderr or proc.stdout)

    def test_preserves_unicode_escapes_and_long_corrupt_partial_counts(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "prefilter.jsonl"
            noise = json.dumps({"type": "custom", "payload": "x" * 300})
            long_corrupt = "{" + ("not-valid-json " * 20) + "}"
            long_nan = '{"type":"custom","val":NaN,"payload":"' + ("x" * 200) + '"}'
            escaped_session = r'{"type":"\u0073ession","id":"pi-esc-session"}'
            escaped_model = r'{"type":"\u006dodel_change","id":"mc-1","modelId":"gpt-5.1"}'
            escaped_parent = r'{"type":"custom","id":"p-1","parent\u0049d":"mc-1","payload":"' + ("z" * 200) + '"}'
            escaped_usage = (
                r'{"type":"message","id":"a-esc","parentId":"p-1",'
                r'"timestamp":"2026-12-20T12:00:00Z",'
                r'"message":{"role":"assistant","\u0075sage":{"input":12,"output":8,"totalTokens":20}}}'
            )
            lines = [noise, long_corrupt, long_nan, escaped_session, escaped_model, escaped_parent, escaped_usage]
            log.write_text("\n".join(lines) + "\n", encoding="utf-8")

            records, partial = pi_usage.parse_state(str(log))

            self.assertEqual(2, partial)
            self.assertEqual(1, len(records))
            self.assertEqual("pi-esc-session", records[0]["session"])
            self.assertEqual("gpt-5.1", records[0]["model"])
            self.assertEqual(20, records[0]["total"])


if __name__ == "__main__":
    unittest.main()
