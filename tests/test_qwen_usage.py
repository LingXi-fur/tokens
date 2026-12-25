"""Synthetic unit and integration tests for the ``qwen`` (QwenLM/qwen-code) source."""
from tests import _hermetic  # noqa: F401
from datetime import datetime, timezone
import io
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import unittest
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
    quota,
    qwen_usage,
    readers,
    sources,
    wrapped_cli,
)

EXPECTED_RECORD_KEYS = {
    "source",
    "ts",
    "date",
    "model",
    "input",
    "output",
    "cache_read",
    "cache_write",
    "total",
    "session",
    "billing",
}


def _write_json(path: Path, payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")


def _write_jsonl(path: Path, lines: list) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    rendered = []
    for item in lines:
        rendered.append(item if isinstance(item, str) else json.dumps(item))
    path.write_text("\n".join(rendered) + "\n", encoding="utf-8")


class QwenPathAndDisplayTests(unittest.TestCase):
    def test_precedence_and_cross_platform_resolution(self):
        env_default = {"HOME": "/home/alice"}
        self.assertEqual(
            "/home/alice/.qwen/tmp",
            config.resolve_qwen_dir(env=env_default, home="/home/alice", platform="linux"),
        )
        self.assertEqual(
            "/home/alice/.qwen/usage",
            config.resolve_qwen_usage_dir(env=env_default, home="/home/alice", platform="linux"),
        )
        env_home = {"HOME": "/home/alice", "QWEN_HOME": "/opt/qwen-home"}
        self.assertEqual(
            "/opt/qwen-home/tmp",
            config.resolve_qwen_dir(env=env_home, home="/home/alice", platform="linux"),
        )
        self.assertEqual(
            "/opt/qwen-home/usage",
            config.resolve_qwen_usage_dir(env=env_home, home="/home/alice", platform="linux"),
        )
        env_override = {
            "HOME": "/home/alice",
            "QWEN_HOME": "/opt/qwen-home",
            "TOKENS_QWEN_DIR": "/custom/qwen-dir",
        }
        self.assertEqual(
            "/custom/qwen-dir",
            config.resolve_qwen_dir(env=env_override, home="/home/alice", platform="linux"),
        )
        self.assertEqual(
            "/custom/qwen-dir/usage",
            config.resolve_qwen_usage_dir(env=env_override, home="/home/alice", platform="linux"),
        )
        self.assertEqual(
            r"C:\Users\alice\.qwen\tmp",
            config.resolve_qwen_dir(env={}, home=r"C:\Users\alice", platform="win32"),
        )

    def test_display_path_redacts_home_cleanly(self):
        self.assertEqual(
            "~/.qwen/tmp",
            sources.display_path("qwen", env={"HOME": "/home/realuser"}, platform="linux"),
        )
        self.assertEqual(
            r"%USERPROFILE%\.qwen\tmp",
            sources.display_path("qwen", env={"USERPROFILE": r"C:\Users\runneradmin"}, platform="win32"),
        )
        self.assertEqual(
            "~/my-qwen/tmp",
            sources.display_path(
                "qwen",
                env={"HOME": "/Users/alice", "QWEN_HOME": "/Users/alice/my-qwen"},
                platform="darwin",
            ),
        )
        self.assertEqual(
            "~/custom-qwen",
            sources.display_path(
                "qwen",
                env={"HOME": "/Users/alice", "TOKENS_QWEN_DIR": "/Users/alice/custom-qwen"},
                platform="darwin",
            ),
        )
        # Case-insensitive Windows redaction.
        self.assertEqual(
            r"%USERPROFILE%\qwen-custom",
            sources.display_path(
                "qwen",
                env={
                    "USERPROFILE": r"C:\Users\Alice",
                    "TOKENS_QWEN_DIR": r"c:\users\alice\qwen-custom",
                },
                platform="win32",
            ),
        )
        # Boundary safety: /Users/alice2 must not be redacted against /Users/alice.
        self.assertEqual(
            "/Users/alice2/qwen",
            sources.display_path(
                "qwen",
                env={"HOME": "/Users/alice", "TOKENS_QWEN_DIR": "/Users/alice2/qwen"},
                platform="linux",
            ),
        )


class QwenDiscoveryTests(unittest.TestCase):
    def test_discovery_finds_sessions_and_usage_logs_and_skips_unsafe_entries(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            qwen_dir = root / "qwen"
            outside = root / "outside"
            outside.mkdir()

            sess_ok = qwen_dir / "tmp" / "proj-a" / "chats" / "session-001.json"
            usage_ok = qwen_dir / "usage" / "token-usage-2026-12.jsonl"
            direct_usage_ok = qwen_dir / "token-usage-2026-11.jsonl"
            outside_file = outside / "session-escape.json"
            ignored_json = qwen_dir / "tmp" / "proj-a" / "session-wrong-dir.json"
            ignored_jsonl = qwen_dir / "usage" / "other.jsonl"

            _write_json(sess_ok, {"sessionId": "s1", "messages": []})
            _write_jsonl(usage_ok, [])
            _write_jsonl(direct_usage_ok, [])
            _write_json(outside_file, {"sessionId": "esc", "messages": []})
            _write_json(ignored_json, {"sessionId": "ign", "messages": []})
            _write_jsonl(ignored_jsonl, [])

            # Symlinks (file escaping root + dir escaping root) must be skipped.
            sym_file = qwen_dir / "tmp" / "proj-a" / "chats" / "session-sym.json"
            sym_dir = qwen_dir / "tmp" / "sym-dir"
            try:
                sym_file.symlink_to(outside_file)
                sym_dir.symlink_to(outside)
            except (OSError, NotImplementedError):
                pass

            # FIFO must be skipped.
            fifo_path = qwen_dir / "tmp" / "proj-a" / "chats" / "session-fifo.json"
            if hasattr(os, "mkfifo"):
                try:
                    os.mkfifo(fifo_path)
                except OSError:
                    pass

            # Unreadable regular file must be skipped (when not running as root).
            unreadable = qwen_dir / "tmp" / "proj-a" / "chats" / "session-unreadable.json"
            _write_json(unreadable, {"sessionId": "no", "messages": []})
            unreadable_skipped = False
            try:
                os.chmod(unreadable, 0)
                unreadable_skipped = not os.access(unreadable, os.R_OK)
            except OSError:
                pass

            try:
                with mock.patch.dict(
                    os.environ,
                    {"TOKENS_QWEN_DIR": str(qwen_dir), "QWEN_HOME": ""},
                    clear=False,
                ):
                    found = qwen_usage.discover()
            finally:
                try:
                    os.chmod(unreadable, stat.S_IRUSR | stat.S_IWUSR)
                except OSError:
                    pass

            expected = [str(sess_ok), str(direct_usage_ok), str(usage_ok)]
            if not unreadable_skipped:
                expected.insert(1, str(unreadable))
            # Session JSON comes before usage JSONL.
            self.assertEqual(expected, found)


class QwenParseAndIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.qwen_home = self.root / "qwen-home"
        self.tmp_dir = self.qwen_home / "tmp"
        self.usage_dir = self.qwen_home / "usage"
        self.cache_dir = self.root / "cache"
        self.patches = [
            mock.patch.object(config, "QWEN_TMP_DIR", str(self.tmp_dir)),
            mock.patch.object(config, "CACHE_DIR", str(self.cache_dir)),
            mock.patch.object(config, "CACHE_FILE", str(self.cache_dir / "cache.json")),
            mock.patch.dict(
                os.environ,
                {"TOKENS_QWEN_DIR": "", "QWEN_HOME": str(self.qwen_home)},
                clear=False,
            ),
        ]
        for patcher in self.patches:
            patcher.start()

    def tearDown(self):
        for patcher in reversed(self.patches):
            patcher.stop()
        self.tmp.cleanup()

    def test_session_json_matches_gemini_semantics_and_privacy(self):
        sess = self.tmp_dir / "projhash" / "chats" / "session-abc.json"
        _write_json(
            sess,
            {
                "sessionId": "qwen-sess-1",
                "cwd": "/Users/secret/my-repo",
                "messages": [
                    {
                        "id": "u1",
                        "type": "user",
                        "timestamp": "2026-12-20T12:00:00Z",
                        "content": "SECRET_USER_PROMPT",
                    },
                    {
                        "id": "m1",
                        "type": "gemini",
                        "timestamp": "2026-12-20T12:00:05.000Z",
                        "model": "deepseek/deepseek-chat",
                        "content": "SECRET_ASSISTANT_BODY",
                        "thoughts": [{"subject": "SECRET_THOUGHT", "description": "secret"}],
                        "toolCalls": [{"name": "shell", "args": {"cmd": "SECRET_CMD"}}],
                        "tokens": {
                            "input": 1000,
                            "output": 200,
                            "cached": 400,
                            "thoughts": 50,
                            "tool": 0,
                            "total": 1250,
                        },
                    },
                    # Duplicate valid id must be ignored.
                    {
                        "id": "m1",
                        "type": "gemini",
                        "timestamp": "2026-12-20T12:00:06Z",
                        "model": "qwen3-coder-plus",
                        "tokens": {
                            "input": 9999,
                            "output": 9999,
                            "cached": 0,
                            "thoughts": 0,
                            "tool": 0,
                            "total": 19998,
                        },
                    },
                    # Assistant role + reseller prefix preserved + unattributed tool marks uncertain.
                    {
                        "id": "m2",
                        "role": "assistant",
                        "timestamp": "2026-12-20T12:01:00Z",
                        "model": "openrouter/qwen/qwen3-coder",
                        "tokens": {
                            "input": 300,
                            "output": 40,
                            "cached": 0,
                            "thoughts": 0,
                            "tool": 10,
                            "total": 350,
                        },
                    },
                ],
            },
        )

        # Compare m1 directly against gemini_parse on identical payload!
        gemini_file = self.root / "gemini-ref.json"
        _write_json(
            gemini_file,
            {
                "sessionId": "qwen-sess-1",
                "messages": [
                    {
                        "id": "m1",
                        "type": "gemini",
                        "timestamp": "2026-12-20T12:00:05.000Z",
                        "model": "qwen3-coder-plus",
                        "tokens": {
                            "input": 1000,
                            "output": 200,
                            "cached": 400,
                            "thoughts": 50,
                            "tool": 0,
                            "total": 1250,
                        },
                    }
                ],
            },
        )
        gem_rec = readers.gemini_parse(str(gemini_file))[0]

        with mock.patch.object(config, "TZ", timezone.utc):
            records, partial = qwen_usage.parse_state(str(sess))

        self.assertEqual(0, partial)
        self.assertEqual(2, len(records))

        r1, r2 = records
        for rec in records:
            self.assertEqual(EXPECTED_RECORD_KEYS, set(rec))
            self.assertEqual("qwen", rec["source"])
            self.assertEqual("qwen-sess-1", rec["session"])
            self.assertTrue(readers._cached_billing_valid(rec["billing"], "qwen"))

        # Exact Gemini billing/token semantics parity for m1!
        for field in ("input", "output", "cache_read", "cache_write", "total"):
            self.assertEqual(gem_rec[field], r1[field], field)
        self.assertEqual(gem_rec["billing"]["parts"], r1["billing"]["parts"])
        self.assertEqual(gem_rec["billing"]["uncertain"], r1["billing"]["uncertain"])
        self.assertEqual(([600, 200, 400, 0, 50], False), readers.billing_view(r1))
        self.assertEqual("deepseek-chat", r1["model"])
        self.assertEqual("qwen/qwen3-coder-plus", qwen_usage._normalize_model("qwen/qwen3-coder-plus"))
        self.assertEqual("openrouter/qwen/qwen3-coder", qwen_usage._normalize_model("openrouter/qwen/qwen3-coder"))
        self.assertEqual("azure/qwen-max", qwen_usage._normalize_model("azure/qwen-max"))

        # m2 preserves reseller prefix and marks tool>0 uncertain.
        self.assertEqual("openrouter/qwen/qwen3-coder", r2["model"])
        self.assertTrue(r2["billing"]["uncertain"])
        self.assertIn("unattributed_tool", r2["billing"]["reasons"])
        self.assertEqual(([0, 0, 0, 0, 0], True), readers.billing_view(r2))

        # Privacy canary: none of these strings appear anywhere in serialized records.
        blob = json.dumps(records)
        for canary in ("SECRET_USER_PROMPT", "SECRET_ASSISTANT_BODY", "SECRET_THOUGHT", "SECRET_CMD", "/Users/secret"):
            self.assertNotIn(canary, blob)

    def test_session_json_validation_and_deferred_dedup(self):
        sess = self.tmp_dir / "projhash" / "chats" / "fallback-stem.json"
        raw_text = (
            '{"messages": ['
            '{"id": "bad-bool", "type": "gemini", "timestamp": "2026-12-20T12:00:00Z", "tokens": {"input": true, "output": 1, "cached": 0, "thoughts": 0, "tool": 0, "total": 2}},'
            '{"id": "bad-nan", "type": "gemini", "timestamp": "2026-12-20T12:00:01Z", "tokens": {"input": NaN, "output": 1, "cached": 0, "thoughts": 0, "tool": 0, "total": 1}},'
            '{"id": "bad-neg", "type": "gemini", "timestamp": "2026-12-20T12:00:02Z", "tokens": {"input": -5, "output": 1, "cached": 0, "thoughts": 0, "tool": 0, "total": 1}},'
            '{"id": "bad-zero", "type": "gemini", "timestamp": "2026-12-20T12:00:03Z", "tokens": {"input": 0, "output": 0, "cached": 0, "thoughts": 0, "tool": 0, "total": 0}},'
            '{"id": "no-ts", "type": "gemini", "tokens": {"input": 10, "output": 5, "cached": 0, "thoughts": 0, "tool": 0, "total": 15}},'
            '{"id": "shadow", "type": "gemini", "timestamp": "2026-12-20T12:00:04Z", "tokens": {"input": 0, "output": 0, "cached": 0, "thoughts": 0, "tool": 0, "total": 0}},'
            '{"id": "shadow", "type": "gemini", "timestamp": "2026-12-20T12:00:05Z", "model": "azure/qwen-max", "tokens": {"input": 10, "output": 5, "cached": 0, "thoughts": 0, "tool": 0, "total": 15}},'
            '{"id": "shadow", "type": "gemini", "timestamp": "2026-12-20T12:00:06Z", "tokens": {"input": 99, "output": 99, "cached": 0, "thoughts": 0, "tool": 0, "total": 198}}'
            ']}'
        )
        sess.parent.mkdir(parents=True, exist_ok=True)
        sess.write_text(raw_text, encoding="utf-8")

        before_missing = qwen_usage.MISSING_TIME_COUNT
        before_zero = qwen_usage.ZERO_TOKEN_COUNT
        records, partial = qwen_usage.parse_state(str(sess))
        self.assertEqual(1, len(records))
        self.assertEqual("fallback-stem", records[0]["session"])
        self.assertEqual("azure/qwen-max", records[0]["model"])
        self.assertEqual(15, records[0]["total"])
        # bad-bool, bad-nan, bad-neg, no-ts -> 4 partial; bad-zero + first shadow -> 2 zero
        self.assertEqual(4, partial)
        self.assertEqual(before_missing + 1, qwen_usage.MISSING_TIME_COUNT)
        self.assertEqual(before_zero + 2, qwen_usage.ZERO_TOKEN_COUNT)

    def test_usage_jsonl_formats_and_malformed_skipping(self):
        log = self.usage_dir / "token-usage-2026-12.jsonl"
        _write_jsonl(
            log,
            [
                "",
                "{not valid json",
                "[]",
                '{"timestamp":"2026-12-20T12:00:00Z","usage":{"input_tokens":NaN,"output_tokens":5,"total_tokens":5}}',
                '{"timestamp":"2026-12-20T12:00:00Z","usage":{"input_tokens":Infinity,"output_tokens":5,"total_tokens":5}}',
                {"timestamp": "2026-12-20T12:00:00Z", "usage": {"input_tokens": True, "output_tokens": 5}},
                {"timestamp": "2026-12-20T12:00:00Z", "usage": {"input_tokens": -1, "output_tokens": 5}},
                {"timestamp": "2026-12-20T12:00:00Z", "usage": {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}},
                # OpenAI/DashScope-style: input includes cached, total = input + output
                {
                    "id": "req-1",
                    "timestamp": "2026-12-20T12:00:01Z",
                    "sessionId": "s-oai",
                    "model": "qwen3-coder-plus",
                    "usage": {
                        "input_tokens": 100,
                        "output_tokens": 20,
                        "cached_tokens": 40,
                        "total_tokens": 120,
                    },
                },
                # Duplicate req-1 skipped
                {
                    "id": "req-1",
                    "timestamp": "2026-12-20T12:00:02Z",
                    "sessionId": "s-oai",
                    "model": "qwen3-coder-plus",
                    "usage": {"input_tokens": 999, "output_tokens": 1, "total_tokens": 1000},
                },
                # Anthropic-style: separate cache_read_input_tokens & cache_creation_input_tokens
                {
                    "request_id": "req-2",
                    "timestamp": "2026-12-20T12:00:03Z",
                    "session_id": "s-ant",
                    "model": "qwen-max",
                    "usage": {
                        "input_tokens": 100,
                        "output_tokens": 20,
                        "cache_read_input_tokens": 40,
                        "cache_creation_input_tokens": 10,
                        "total_tokens": 170,
                    },
                },
                # Conflicting cached_tokens vs cache_read_input_tokens -> partial++
                {
                    "timestamp": "2026-12-20T12:00:04Z",
                    "usage": {
                        "input_tokens": 100,
                        "output_tokens": 20,
                        "cached_tokens": 40,
                        "cache_read_input_tokens": 50,
                    },
                },
            ],
        )

        with mock.patch.object(config, "TZ", timezone.utc):
            records, partial = qwen_usage.parse_state(str(log))

        self.assertEqual(2, len(records))
        # corrupt + [] + NaN + Infinity + bool + negative + conflict = 7
        self.assertEqual(7, partial)

        r_oai, r_ant = records
        for rec in records:
            self.assertEqual(EXPECTED_RECORD_KEYS, set(rec))
            self.assertEqual("qwen", rec["source"])
            self.assertTrue(readers._cached_billing_valid(rec["billing"], "qwen"))

        self.assertEqual("s-oai", r_oai["session"])
        self.assertEqual(([60, 20, 40, 0, 0], False), readers.billing_view(r_oai))
        self.assertEqual(120, r_oai["total"])

        self.assertEqual("s-ant", r_ant["session"])
        self.assertEqual(([100, 20, 40, 10, 0], False), readers.billing_view(r_ant))
        self.assertEqual(170, r_ant["total"])

    def test_read_all_dedups_session_json_vs_usage_jsonl_and_cache_roundtrips(self):
        sess = self.tmp_dir / "proj-a" / "chats" / "session-1.json"
        _write_json(
            sess,
            {
                "sessionId": "shared-sess",
                "messages": [
                    {
                        "id": "m1",
                        "type": "gemini",
                        "timestamp": "2026-12-20T12:00:00Z",
                        "model": "qwen3-coder-plus",
                        "tokens": {
                            "input": 200,
                            "output": 50,
                            "cached": 80,
                            "thoughts": 10,
                            "tool": 0,
                            "total": 260,
                        },
                    }
                ],
            },
        )
        usage_log = self.usage_dir / "token-usage-2026-12.jsonl"
        _write_jsonl(
            usage_log,
            [
                # Duplicate of session-1 m1 -> must NOT double-count!
                {
                    "timestamp": "2026-12-20T12:00:00Z",
                    "sessionId": "shared-sess",
                    "model": "qwen3-coder-plus",
                    "usage": {"input_tokens": 200, "output_tokens": 60, "total_tokens": 260},
                },
                # Distinct request -> must be retained!
                {
                    "timestamp": "2026-12-20T12:05:00Z",
                    "sessionId": "shared-sess",
                    "model": "qwen3-coder-plus",
                    "usage": {"input_tokens": 100, "output_tokens": 25, "total_tokens": 125},
                },
            ],
        )

        with mock.patch.object(config, "TZ", timezone.utc):
            cold = readers.read_all(sources=["qwen"], use_cache=True)
            warm = readers.read_all(sources=["qwen"], use_cache=True)

        self.assertEqual(2, len(cold))
        self.assertEqual(cold, warm)
        # Session JSON record wins with thoughts=10 intact!
        self.assertEqual(([120, 50, 80, 0, 10], False), readers.billing_view(cold[0]))
        self.assertEqual(([100, 25, 0, 0, 0], False), readers.billing_view(cold[1]))

    def test_dual_timezone_date_bucketing(self):
        sess = self.tmp_dir / "proj-tz" / "chats" / "session-tz.json"
        _write_json(
            sess,
            {
                "sessionId": "tz-sess",
                "messages": [
                    {
                        "id": "m1",
                        "type": "gemini",
                        "timestamp": "2026-12-20T20:00:00Z",
                        "model": "qwen3-coder-plus",
                        "tokens": {
                            "input": 50,
                            "output": 10,
                            "cached": 0,
                            "thoughts": 0,
                            "tool": 0,
                            "total": 60,
                        },
                    }
                ],
            },
        )
        with mock.patch.object(config, "TZ", timezone.utc):
            utc_recs = qwen_usage.parse(str(sess))
        with mock.patch.object(config, "TZ", ZoneInfo("Asia/Shanghai")):
            sh_recs = qwen_usage.parse(str(sess))

        self.assertEqual("2026-12-20", utc_recs[0]["date"])
        self.assertEqual("2026-12-21", sh_recs[0]["date"])

    def test_registry_labels_colors_completion_and_doctor_redaction(self):
        meta = sources.BY_NAME["qwen"]
        self.assertEqual("Qwen Code", meta.label)
        self.assertEqual("Qwen", meta.short_label)
        self.assertEqual("#AF52DE", meta.color)
        self.assertNotIn("qwen", quota.DEFAULT_SOURCES)
        self.assertEqual("Qwen Code", card.SOURCE_LABELS["qwen"])
        self.assertEqual("Qwen", line.SHORT_SOURCE_LABELS["qwen"])
        self.assertEqual("Qwen Code", wrapped_cli._SOURCE_LABELS["qwen"])
        # Distinct colors across all sources that declare one.
        colors = [s.color for s in sources.SOURCES if s.color]
        self.assertEqual(len(colors), len(set(colors)))
        for shell in ("bash", "zsh", "fish"):
            self.assertIn("qwen", completion_cli.generate(shell))

        # Doctor redacts HOME cleanly on qwen lines!
        fake_home = str(self.root / "fake-home")
        fake_qwen = os.path.join(fake_home, "custom-qwen")
        sess = Path(fake_qwen) / "tmp" / "hash" / "chats" / "session-doc.json"
        _write_json(
            sess,
            {
                "sessionId": "doc-sess",
                "cwd": "/Users/secret/project",
                "messages": [
                    {
                        "id": "d1",
                        "type": "gemini",
                        "timestamp": "2026-12-20T12:00:00Z",
                        "model": "qwen3-coder-plus",
                        "content": "SECRET_DOCTOR_CONTENT",
                        "tokens": {
                            "input": 20,
                            "output": 5,
                            "cached": 0,
                            "thoughts": 0,
                            "tool": 0,
                            "total": 25,
                        },
                    }
                ],
            },
        )
        with mock.patch.dict(
            os.environ,
            {
                "HOME": fake_home,
                "USERPROFILE": fake_home,
                "TOKENS_QWEN_DIR": "",
                "QWEN_HOME": fake_qwen,
            },
            clear=False,
        ):
            report = doctor.collect(sources=["qwen"])
            buf = io.StringIO()
            with mock.patch("sys.stdout", buf):
                doctor.print_report(report)
        text = buf.getvalue()
        src_rows = {row["source"]: row for row in report["sources"]}
        self.assertEqual(1, src_rows["qwen"]["files"])
        self.assertEqual(1, src_rows["qwen"]["readable"])
        expected_display = (
            "%USERPROFILE%\\custom-qwen\\tmp"
            if os.name == "nt"
            else "~/custom-qwen/tmp"
        )
        qwen_lines = [
            ln for ln in text.splitlines()
            if ln.lstrip().startswith(("qwen ", "Qwen Code "))
        ]
        self.assertEqual(2, len(qwen_lines), text)
        for ln in qwen_lines:
            self.assertIn(expected_display, ln)
            self.assertNotIn("fake-home", ln)
        self.assertNotIn("SECRET_DOCTOR_CONTENT", text)
        self.assertNotIn("/Users/secret/project", text)

    def test_corrupt_top_level_session_json_raises(self):
        bad = self.tmp_dir / "hash" / "chats" / "session-bad.json"
        bad.parent.mkdir(parents=True, exist_ok=True)
        bad.write_text("[1, 2, 3]", encoding="utf-8")
        with self.assertRaises(readers.CorruptSourceFile):
            qwen_usage.parse_state(str(bad))

        bad2 = self.tmp_dir / "hash" / "chats" / "session-bad2.json"
        bad2.write_text('{"messages": "not-a-list"}', encoding="utf-8")
        with self.assertRaises(readers.CorruptSourceFile):
            qwen_usage.parse_state(str(bad2))

    def test_jsonl_invalid_entry_does_not_shadow_valid_request_id(self):
        usage_file = self.tmp_dir / "usage" / "token-usage-2026-12.jsonl"
        usage_file.parent.mkdir(parents=True, exist_ok=True)
        lines = [
            json.dumps({
                "requestId": "req-shadow-1",
                "sessionId": "s-shadow",
                "timestamp": "not-a-timestamp",
                "model": "qwen3-coder-plus",
                "usage": {"input_tokens": 500, "output_tokens": 100},
            }),
            json.dumps({
                "requestId": "req-shadow-1",
                "sessionId": "s-shadow",
                "timestamp": "2026-12-20T10:00:00Z",
                "model": "qwen3-coder-plus",
                "usage": {"input_tokens": 500, "output_tokens": 100},
            }),
        ]
        usage_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
        records, partial = qwen_usage.parse_state(str(usage_file))
        self.assertEqual(1, len(records))
        self.assertEqual(1, partial)
        self.assertEqual("qwen3-coder-plus", records[0]["model"])
        self.assertEqual(600, records[0]["total"])

    def test_hardening_empty_non_utf8_huge_ints_and_permissions(self):
        # Empty session JSON raises CorruptSourceFile; empty usage JSONL returns ([], 0).
        empty_json = self.tmp_dir / "hash" / "chats" / "session-empty.json"
        empty_json.parent.mkdir(parents=True, exist_ok=True)
        empty_json.write_bytes(b"")
        with self.assertRaises(readers.CorruptSourceFile):
            qwen_usage.parse_state(str(empty_json))

        empty_jsonl = self.usage_dir / "token-usage-empty.jsonl"
        empty_jsonl.parent.mkdir(parents=True, exist_ok=True)
        empty_jsonl.write_bytes(b"")
        self.assertEqual(([], 0), qwen_usage.parse_state(str(empty_jsonl)))

        # Huge integer (>4300 digits) in session JSON raises CorruptSourceFile cleanly
        # on Python builds with int_max_str_digits (3.9.14+), and is handled safely on
        # older Python 3.9 builds.
        huge_json = self.tmp_dir / "hash" / "chats" / "session-huge.json"
        huge_json.write_text(
            '{"messages":[{"type":"gemini","timestamp":"2026-12-20T12:00:00Z","tokens":{"input":'
            + ("9" * 4500)
            + ',"output":1,"cached":0,"thoughts":0,"tool":0,"total":1}}]}',
            encoding="utf-8",
        )
        if hasattr(sys, "get_int_max_str_digits"):
            with self.assertRaises(readers.CorruptSourceFile):
                qwen_usage.parse_state(str(huge_json))
        else:
            qwen_usage.parse_state(str(huge_json))
            with mock.patch("tokens_cli.qwen_usage.json.loads", side_effect=ValueError("int_max_str_digits")):
                with self.assertRaises(readers.CorruptSourceFile):
                    qwen_usage.parse_state(str(huge_json))

        # Truncated UTF-8 bytes inside session JSON message body do not drop valid records.
        utf8_json = self.tmp_dir / "hash" / "chats" / "session-utf8.json"
        utf8_json.write_bytes(
            b'{"sessionId":"s-utf8","messages":['
            b'{"id":"u1","type":"user","content":"\xff\xfe"},'
            b'{"id":"m1","type":"gemini","timestamp":"2026-12-20T12:00:00Z","model":"qwen3-coder-plus",'
            b'"tokens":{"input":40,"output":10,"cached":0,"thoughts":0,"tool":0,"total":50}},'
            b'{"id":"ts-huge","type":"gemini","timestamp":' + (b"9" * 400) + b','
            b'"tokens":{"input":10,"output":5,"cached":0,"thoughts":0,"tool":0,"total":15}}'
            b']}'
        )
        sess_recs, sess_partial = qwen_usage.parse_state(str(utf8_json))
        self.assertEqual(1, len(sess_recs))
        self.assertEqual(50, sess_recs[0]["total"])
        self.assertEqual(1, sess_partial)

        # Truncated UTF-8, huge int, bool, negative, NaN/Infinity, huge timestamp in JSONL.
        hard_jsonl = self.usage_dir / "token-usage-hard.jsonl"
        hard_jsonl.write_bytes(
            b'{"timestamp":"2026-12-20T12:00:00Z","usage":{"input_tokens":10,"output_tokens":5},"note":"\xff\xfe"}\n'
            b'{"timestamp":"2026-12-20T12:00:00Z","note":"\xff\n'
            b'{"timestamp":"2026-12-20T12:00:01Z","usage":{"input_tokens":9007199254740993,"output_tokens":1}}\n'
            b'{"timestamp":"2026-12-20T12:00:02Z","usage":{"input_tokens":' + (b"9" * 4500) + b',"output_tokens":1}}\n'
            b'{"timestamp":' + (b"9" * 400) + b',"usage":{"input_tokens":10,"output_tokens":2}}\n'
            b'{"timestamp":"2026-12-20T12:00:03Z","usage":{"input_tokens":true,"output_tokens":2}}\n'
            b'{"timestamp":"2026-12-20T12:00:04Z","usage":{"input_tokens":-10,"output_tokens":2}}\n'
            b'{"timestamp":"2026-12-20T12:00:05Z","usage":{"input_tokens":NaN,"output_tokens":2}}\n'
            b'{"timestamp":"2026-12-20T12:00:06Z","usage":{"input_tokens":Infinity,"output_tokens":2}}\n'
            b'{"timestamp":"2026-12-20T12:00:07Z","model":"qwen-max","usage":{"input_tokens":20,"output_tokens":5,"total_tokens":25}}\n'
        )
        jl_recs, jl_partial = qwen_usage.parse_state(str(hard_jsonl))
        self.assertEqual(2, len(jl_recs))
        self.assertEqual(15, jl_recs[0]["total"])
        self.assertEqual(25, jl_recs[1]["total"])
        self.assertEqual(8, jl_partial)

        # Permission error on a directory during discover does not abort scanning sibling dirs.
        denied_dir = self.tmp_dir / "denied-dir"
        denied_dir.mkdir(parents=True, exist_ok=True)
        real_scandir = os.scandir

        def flaky_scandir(path="."):
            if os.fspath(path) == str(denied_dir):
                raise PermissionError("access denied")
            return real_scandir(path)

        with mock.patch("os.scandir", side_effect=flaky_scandir):
            found = qwen_usage.discover()
        self.assertIn(str(utf8_json), found)
        self.assertIn(str(hard_jsonl), found)

        # PermissionError reading one file in read_all skips that file without crashing scan.
        real_open = open

        def flaky_open(path, *args, **kwargs):
            if os.fspath(path) == str(utf8_json):
                raise PermissionError("cannot read")
            return real_open(path, *args, **kwargs)

        report = {}
        with mock.patch("builtins.open", side_effect=flaky_open):
            all_recs = readers.read_all(sources=["qwen"], use_cache=False, collection_report=report)
        self.assertEqual(2, len(all_recs))
        self.assertEqual(1, report.get("skipped", {}).get("qwen", {}).get("read_failed"))
        expected_parse_errors = 2 if hasattr(sys, "get_int_max_str_digits") else 1
        self.assertEqual(expected_parse_errors, report.get("skipped", {}).get("qwen", {}).get("parse_error"))


if __name__ == "__main__":
    unittest.main()
