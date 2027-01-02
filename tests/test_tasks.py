"""Synthetic atb joins; no test reads a real taskboard or session store."""
from tests import _hermetic  # noqa: F401
import json
import os
from datetime import datetime, timezone
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from tokens_cli import config, outcomes, readers, tasks

NOW = datetime(2026, 11, 20, 12, 0, tzinfo=timezone.utc)


def record(session, ts, total=1000, parts=(600, 400, 0, 0, 0),
           source="claude", cwd="/synthetic/repo", model="claude-sonnet-5.5"):
    return {
        "source": source, "ts": ts, "date": ts[:10], "model": model,
        "input": parts[0], "output": parts[1], "cache_read": parts[2],
        "cache_write": parts[3], "total": total, "session": session,
        "cwd": cwd,
    }


def segment(adapter, sid, start, end, *, last=None, usage=None,
            basis="worktree"):
    return {
        "adapter": adapter, "id": sid, "from": start, "to": end,
        "last_active_at": last or end, "basis": basis,
        "usage": usage if usage is not None else {
            "input": 600, "output": 400, "total": 1000},
    }


def task(tid, agent, sessions, *, merged=True, rework=0, title="Synthetic task",
         status="done"):
    return {
        "id": tid, "title": title, "agent": agent, "status": status,
        "merged": merged, "rework_count": rework, "sessions": sessions,
    }


def export(tasks_list, schema=1, repo="/synthetic/repo"):
    return {"schema": schema, "generated": NOW.isoformat(), "repo": repo,
            "target": "main", "tasks": tasks_list}


class TasksTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.cache = self.root / "cache"
        self.repo = self.root / "repo"
        (self.repo / ".taskboard").mkdir(parents=True)
        patches = (
            mock.patch.object(config, "CACHE_DIR", str(self.cache)),
            mock.patch.object(config, "TZ", timezone.utc),
            mock.patch.object(tasks, "_RUNNING", set()),
        )
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        self.env = mock.patch.dict(os.environ, {
            "TOKENS_ATB_REPOS": str(self.repo),
        }, clear=False)
        self.env.start()
        self.addCleanup(self.env.stop)

    def fake_command(self, payload, *, sleep=0, code=0, gate_file=None):
        previous = os.environ.get("TOKENS_ATB_CMD")
        self.addCleanup(lambda: os.environ.__setitem__("TOKENS_ATB_CMD", previous)
                        if previous is not None
                        else os.environ.pop("TOKENS_ATB_CMD", None))
        try:
            (self.cache / "atb-tasks-v1.json").unlink()
        except OSError:
            pass
        script = self.root / "fake_atb.py"
        wait_block = ""
        if gate_file is not None:
            gate_path = str(gate_file)
            self.addCleanup(lambda p=gate_path: Path(p).touch() if Path(p).parent.exists() else None)
            wait_block = (
                "import os\n"
                f"_deadline = time.monotonic() + 30.0\n"
                f"while not os.path.exists({gate_path!r}) and time.monotonic() < _deadline:\n"
                "    time.sleep(0.01)\n"
            )
        script.write_text(
            "import json,sys,time\n"
            + wait_block
            + f"time.sleep({sleep!r})\n"
            + f"print({json.dumps(json.dumps(payload))})\n"
            + f"sys.exit({code})\n",
            encoding="utf-8",
        )
        os.environ["TOKENS_ATB_CMD"] = f'{sys.executable} "{script}"'

    def build(self, records, **kwargs):
        return tasks.build_tasks(
            records=records, repos=[self.repo],
            rates_table=outcomes._reference_rates(), now=kwargs.pop("now", NOW),
            **kwargs)

    def test_index_parses_only_sessions_used_by_a_board_and_keeps_order(self):
        expected = {("codex", "native-1")}
        def unused():
            self.fail("A board with no segments should never walk the records")
            yield None
        self.assertFalse(tasks._record_index(unused(), {}))
        first = dict(record("redacted", "2026-11-19T12:00:01Z", source="codex"), native_session="native-1")
        later = dict(first, ts="2026-11-19T12:00:02Z")
        other = [dict(first, native_session="other"), dict(first, source="opencode"),
                 dict(first, native_session=["bad"]), None, dict(first, total=True)]
        with mock.patch.object(tasks, "_epoch", wraps=tasks._epoch) as clock:
            index = tasks._record_index(iter([later, *other, first]), expected)
            self.assertEqual(clock.call_count, 2)
        self.assertEqual(set(index), expected)
        self.assertEqual([x for _, x in index["codex", "native-1"]], [first, later])

    def test_adapter_mapping_and_agent_rows(self):
        self.fake_command(export([
            task("T1", "opencode", [
                segment("opencode", "ses_1", "2026-11-19T10:00:00Z",
                        "2026-11-19T10:10:00Z")]),
            task("T2", "claude-window", [
                segment("claude-code", "claude-1", "2026-11-19T11:00:00Z",
                        "2026-11-19T11:10:00Z")]),
            task("T3", "codex-window", [
                segment("codex", "codex-1", "2026-11-19T12:00:00Z",
                        "2026-11-19T12:10:00Z")]),
        ]))
        records = [
            record("ses_1", "2026-11-19T10:05:00Z", source="opencode",
                   model="deepseek-v4-pro"),
            record("claude-1", "2026-11-19T11:05:00Z"),
            dict(record("ignored", "2026-11-19T12:05:00Z", source="codex",
                        model="gpt-5.6-sol"), native_session="codex-1"),
        ]
        block, reasons = self.build(records)
        self.assertTrue(block["available"])
        self.assertEqual(0, block["evidence"]["time_window"])
        rows = {row["agent"]: row for row in block["agents"]}
        self.assertEqual({"opencode", "claude-window", "codex-window"},
                         set(rows))
        self.assertEqual([], list(reasons))
        self.assertTrue(all(task["matched_segments"] == 1
                            for task in block["tasks"]))

    def test_segments_are_half_open_and_final_segment_includes_to(self):
        self.fake_command(export([
            task("T1", "w", [
                segment("claude-code", "s", "2026-11-19T10:00:00Z",
                        "2026-11-19T10:30:00Z", last="2026-11-19T11:00:00Z",
                        usage={"input": 0, "output": 1, "total": 1})]),
            task("T2", "w", [
                segment("claude-code", "s", "2026-11-19T10:30:00Z",
                        "2026-11-19T11:00:00Z",
                        usage={"input": 30, "output": 20, "total": 50})]),
        ]))
        records = [
            record("s", "2026-11-19T10:00:00Z", total=10,
                   parts=(6, 4, 0, 0, 0)),
            record("s", "2026-11-19T10:30:00Z", total=20,
                   parts=(12, 8, 0, 0, 0)),
            record("s", "2026-11-19T11:00:00Z", total=30,
                   parts=(18, 12, 0, 0, 0)),
        ]
        block, reasons = self.build(records)
        rows = {row["id"]: row for row in block["tasks"]}
        self.assertEqual(10, rows["T1"]["tokens"])
        self.assertEqual(50, rows["T2"]["tokens"], "boundary goes to the next segment; final includes to")
        self.assertEqual(1, reasons["atb_usage_mismatch"])

    def test_command_keeps_windows_backslashes(self):
        windows = tasks._split_command(
            r'"C:\Program Files\Python\python.exe" "D:\a\fake atb.py" --x', windows=True)
        self.assertEqual(
            [r"C:\Program Files\Python\python.exe", r"D:\a\fake atb.py", "--x"], windows)
        self.assertEqual(
            ["/usr/bin/python3", "/tmp/fake atb.py"],
            tasks._split_command('/usr/bin/python3 "/tmp/fake atb.py"', windows=False))

    def test_missing_schema_and_failure_reasons(self):
        self.fake_command(export([], schema=2))
        block, reasons = self.build([])
        self.assertIsNone(block)
        self.assertEqual(1, reasons["atb_schema"])
        self.fake_command({}, code=3)
        block, reasons = self.build([])
        self.assertIsNone(block)
        self.assertEqual(1, reasons["atb_failed"])
        try:
            (self.cache / "atb-tasks-v1.json").unlink()
        except OSError:
            pass
        with mock.patch.object(tasks, "_command", return_value=None):
            block, reasons = self.build([])
        self.assertIsNone(block)
        self.assertEqual(1, reasons["atb_missing"])

    def test_timeout_is_a_failure(self):
        self.fake_command(export([]), sleep=2)
        with mock.patch.object(tasks, "ATB_TIMEOUT_SECONDS", 0.1):
            block, reasons = self.build([])
        self.assertIsNone(block)
        self.assertEqual(1, reasons["atb_failed"])

    def test_repo_without_taskboard_is_skipped_and_env_repo_is_called(self):
        (self.repo / ".taskboard").rmdir()
        self.fake_command(export([]))
        block, reasons = self.build([])
        self.assertIsNone(block)
        self.assertFalse(reasons)
        (self.repo / ".taskboard").mkdir()
        extra = self.root / "extra"
        (extra / ".taskboard").mkdir(parents=True)
        os.environ["TOKENS_ATB_REPOS"] = str(extra)
        block, reasons = self.build([], background=False)
        self.assertTrue(block["available"])

    def test_anonymized_titles_are_removed(self):
        self.fake_command(export([task("T1", "a", [
            segment("claude-code", "s", "2026-11-19T10:00:00Z",
                    "2026-11-19T10:10:00Z")], title="Secret title")]))
        records = [record("s", "2026-11-19T10:05:00Z")]
        plain, _ = self.build(records)
        secret, _ = self.build(records, anonymize=True)
        self.assertEqual("Secret title", plain["tasks"][0]["title"])
        self.assertNotIn("title", secret["tasks"][0])
        self.assertNotIn("Secret title", json.dumps(secret))

    def test_outcomes_integration_carries_block_schema_and_reasons(self):
        self.fake_command(export([task("T1", "a", [
            segment("claude-code", "s", "2026-11-19T10:00:00Z",
                    "2026-11-19T10:10:00Z",
                    usage={"input": 0, "output": 1, "total": 1})])]))
        records = [record("s", "2026-11-19T10:05:00Z", cwd=str(self.repo))]
        block = outcomes.build_outcomes(records, now=NOW)
        self.assertEqual(3, block["schema"])
        self.assertTrue(block["tasks"]["available"])
        self.assertEqual("T1", block["tasks"]["tasks"][0]["id"])
        self.assertGreaterEqual(block["reasons"].get("atb_usage_mismatch", 0), 1)

    def test_terminal_table_formats_agent_rows(self):
        import io
        from tokens_cli import outcomes
        block={"available": True, "agents": [{
            "agent": "opencode", "tasks": 5, "merged_tasks": 4,
            "avg_cost_merged": 8.5, "median_cost_merged": 2.1,
            "rework_rate": 0.2, "avg_tokens": 1234567.0, "avg_rework": 0.4,
            "unmatched_tasks": 1}]}
        out=io.StringIO()
        with mock.patch("sys.stdout", out):
            outcomes._print_task_table(block, outcomes._STATUS_TEXT["zh"])
        text=out.getvalue()
        self.assertIn("按 agent（来自 atb）", text)
        self.assertIn("opencode", text)
        self.assertIn("20.0%", text)
        self.assertIn("$8.50", text)

    def test_background_returns_loading_then_cached_result(self):
        gate = self.root / "release-bg-1"
        self.fake_command(export([task("T1", "a", [
            segment("claude-code", "s", "2026-11-19T10:00:00Z",
                    "2026-11-19T10:10:00Z")])]), gate_file=gate)
        records = [record("s", "2026-11-19T10:05:00Z")]
        block, _ = self.build(records, background=True)
        self.assertFalse(block["available"])
        self.assertTrue(block["loading"])
        gate.touch()
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline:
            block, _ = self.build(records, background=True)
            if block["available"]:
                break
            time.sleep(0.05)
        self.assertTrue(block["available"])

    def test_finished_background_export_notifies_listeners(self):
        import threading
        gate = self.root / "release-bg-2"
        self.fake_command(export([task("T1", "a", [
            segment("claude-code", "s", "2026-11-19T10:00:00Z",
                    "2026-11-19T10:10:00Z")])]), gate_file=gate)
        done = threading.Event()
        tasks.add_refresh_listener(done.set)
        self.addCleanup(tasks.remove_refresh_listener, done.set)
        block, _ = self.build([record("s", "2026-11-19T10:05:00Z")],
                              background=True)
        self.assertTrue(block["loading"])
        gate.touch()
        self.assertTrue(done.wait(20), "serve must be told the export is cached")
        block, _ = self.build([record("s", "2026-11-19T10:05:00Z")],
                              background=True)
        self.assertTrue(block["available"])
        self.assertFalse(block["loading"])
        tasks.remove_refresh_listener(done.set)
        self.assertNotIn(done.set, tasks._LISTENERS)

    def test_refresh_signature_tracks_exports_and_taskboard(self):
        import os
        import threading
        gate = self.root / "release-bg-3"
        self.fake_command(export([task("T1", "a", [
            segment("claude-code", "s", "2026-11-19T10:00:00Z",
                    "2026-11-19T10:10:00Z")])]), gate_file=gate)
        done = threading.Event()
        tasks.add_refresh_listener(done.set)
        self.addCleanup(tasks.remove_refresh_listener, done.set)
        self.build([record("s", "2026-11-19T10:05:00Z")], background=True)
        before = tasks.refresh_signature()
        self.assertEqual(1, len(before[1]), "the built repository is tracked")
        gate.touch()
        self.assertTrue(done.wait(20))
        after_export = tasks.refresh_signature()
        self.assertNotEqual(before, after_export)
        board = os.path.join(before[1][0][0], ".taskboard")
        stamp = os.stat(board).st_mtime_ns + 5_000_000_000
        os.utime(board, ns=(stamp, stamp))
        self.assertNotEqual(after_export, tasks.refresh_signature())

    def test_opencode_reasoning_aligned_no_mismatch_and_real_diff_reported(self):
        # OpenCode stores output + reasoning in record["output"] while atb omits
        # reasoning (and nested cache in segmented events).  Reasoning here is
        # 50% of input + pure_output, well above 5%, yet must not mismatch.
        aligned_rec = {
            "source": "opencode", "ts": "2026-11-19T10:05:00Z",
            "date": "2026-11-19", "model": "deepseek-v4-pro",
            "input": 1000, "output": 1200,  # 200 pure output + 1000 reasoning
            "cache_read": 50000, "cache_write": 0, "total": 52200,
            "session": "ses_oc_1", "cwd": "/synthetic/repo",
            "billing": readers._opencode_billing({
                "input": 1000, "output": 200, "reasoning": 1000,
                "cache_read": 50000, "cache_write": 0,
            }),
        }
        # session_v2-style segment (atb reports cache_read/cache_write too,
        # still without reasoning).
        full_rec = {
            "source": "opencode", "ts": "2026-11-19T11:05:00Z",
            "date": "2026-11-19", "model": "deepseek-v4-pro",
            "input": 2000, "output": 1500,  # 500 pure output + 1000 reasoning
            "cache_read": 8000, "cache_write": 100, "total": 11600,
            "session": "ses_oc_2", "cwd": "/synthetic/repo",
            "billing": readers._opencode_billing({
                "input": 2000, "output": 500, "reasoning": 1000,
                "cache_read": 8000, "cache_write": 100,
            }),
        }
        # Genuine 10% discrepancy after stripping reasoning must still report.
        real_diff_rec = {
            "source": "opencode", "ts": "2026-11-19T12:05:00Z",
            "date": "2026-11-19", "model": "deepseek-v4-pro",
            "input": 1100, "output": 1220,  # 220 pure output + 1000 reasoning
            "cache_read": 5000, "cache_write": 0, "total": 7320,
            "session": "ses_oc_3", "cwd": "/synthetic/repo",
            "billing": readers._opencode_billing({
                "input": 1100, "output": 220, "reasoning": 1000,
                "cache_read": 5000, "cache_write": 0,
            }),
        }
        self.fake_command(export([
            task("T1", "opencode", [
                segment("opencode", "ses_oc_1", "2026-11-19T10:00:00Z",
                        "2026-11-19T10:10:00Z",
                        usage={"input": 1000, "output": 200, "total": 1200}),
            ]),
            task("T2", "opencode", [
                segment("opencode", "ses_oc_2", "2026-11-19T11:00:00Z",
                        "2026-11-19T11:10:00Z",
                        usage={"input": 2000, "output": 500,
                               "cache_read": 8000, "cache_write": 100,
                               "total": 10600}),
            ]),
            task("T3", "opencode", [
                segment("opencode", "ses_oc_3", "2026-11-19T12:00:00Z",
                        "2026-11-19T12:10:00Z",
                        usage={"input": 1000, "output": 200, "total": 1200}),
            ]),
        ]))
        block, reasons = self.build([aligned_rec, full_rec, real_diff_rec])
        rows = {row["id"]: row for row in block["tasks"]}
        # Alignment must not alter task token totals (reasoning stays counted).
        self.assertEqual(52200, rows["T1"]["tokens"])
        self.assertEqual(11600, rows["T2"]["tokens"])
        self.assertEqual(7320, rows["T3"]["tokens"])
        self.assertEqual(1, reasons["atb_usage_mismatch"])

    def test_gemini_thoughts_and_native_total_alignment(self):
        # Case A: atb passes native tokens.total (includes thoughts + tool).
        rec_native = {
            "source": "gemini", "ts": "2026-11-19T10:05:00Z",
            "date": "2026-11-19", "model": "gemini-2.5-pro",
            "input": 1000, "output": 900,  # 300 output + 600 thoughts
            "cache_read": 4000, "cache_write": 0, "total": 6100,  # +200 tool
            "session": "gem_1", "cwd": "/synthetic/repo",
            "billing": readers._gemini_billing({
                "input": 1000, "output": 300, "cached": 4000,
                "thoughts": 600, "tool": 200, "total": 6100,
            }),
        }
        # Case B: atb omits raw total so usage.total == input + pure_output + cache_read,
        # even when tool > 0 marks billing uncertain (raw.output still available).
        rec_sum = {
            "source": "gemini", "ts": "2026-11-19T11:05:00Z",
            "date": "2026-11-19", "model": "gemini-2.5-pro",
            "input": 1000, "output": 900,
            "cache_read": 4000, "cache_write": 0, "total": 6100,
            "session": "gem_2", "cwd": "/synthetic/repo",
            "billing": readers._gemini_billing({
                "input": 1000, "output": 300, "cached": 4000,
                "thoughts": 600, "tool": 200, "total": 6100,
            }),
        }
        # Case C: real 10% total mismatch must still report.
        rec_bad = dict(rec_native, ts="2026-11-19T12:05:00Z", session="gem_3",
                       total=6800)
        self.fake_command(export([
            task("T1", "gemini", [
                segment("gemini-cli", "gem_1", "2026-11-19T10:00:00Z",
                        "2026-11-19T10:10:00Z",
                        usage={"input": 1000, "output": 300,
                               "cache_read": 4000, "total": 6100}),
            ]),
            task("T2", "gemini", [
                segment("gemini-cli", "gem_2", "2026-11-19T11:00:00Z",
                        "2026-11-19T11:10:00Z",
                        usage={"input": 1000, "output": 300,
                               "cache_read": 4000, "total": 5300}),
            ]),
            task("T3", "gemini", [
                segment("gemini-cli", "gem_3", "2026-11-19T12:00:00Z",
                        "2026-11-19T12:10:00Z",
                        usage={"input": 1000, "output": 300,
                               "cache_read": 4000, "total": 6100}),
            ]),
        ]))
        _, reasons = self.build([rec_native, rec_sum, rec_bad])
        self.assertEqual(1, reasons["atb_usage_mismatch"])

    def test_codex_cached_input_double_count_and_fixed_total(self):
        # Codex native input_tokens (10000) includes cached_input_tokens (9000);
        # tokens sets record["total"] = input + output = 10500.
        codex_billing = readers._codex_billing({
            "input_tokens": 10000, "output_tokens": 500,
            "cached_input_tokens": 9000, "reasoning_output_tokens": 100,
            "total_tokens": 10500,
        })
        def codex_rec(sid, ts, total=10500, inp=10000, outp=500, cached=9000):
            return {
                "source": "codex", "ts": ts, "date": ts[:10],
                "model": "gpt-5.6-sol", "input": inp, "output": outp,
                "cache_read": cached, "cache_write": 0, "total": total,
                "session": None, "native_session": sid, "cwd": "/synthetic/repo",
                "billing": codex_billing,
            }

        self.fake_command(export([
            # Current atb codex adapter: total = input + output + cache_read = 19500.
            task("T1", "codex", [
                segment("codex", "cx_1", "2026-11-19T10:00:00Z",
                        "2026-11-19T10:10:00Z",
                        usage={"input": 10000, "output": 500,
                               "cache_read": 9000, "cache_write": 0,
                               "total": 19500}),
            ]),
            # Fixed atb codex adapter: total = input + output = 10500 (no double count).
            task("T2", "codex", [
                segment("codex", "cx_2", "2026-11-19T11:00:00Z",
                        "2026-11-19T11:10:00Z",
                        usage={"input": 10000, "output": 500,
                               "cache_read": 9000, "cache_write": 0,
                               "total": 10500}),
            ]),
            # Genuine 6% discrepancy must still trigger the 5% guard.
            task("T3", "codex", [
                segment("codex", "cx_3", "2026-11-19T12:00:00Z",
                        "2026-11-19T12:10:00Z",
                        usage={"input": 10000, "output": 500,
                               "cache_read": 9000, "cache_write": 0,
                               "total": 19500}),
            ]),
        ]))
        records = [
            codex_rec("cx_1", "2026-11-19T10:05:00Z"),
            codex_rec("cx_2", "2026-11-19T11:05:00Z"),
            codex_rec("cx_3", "2026-11-19T12:05:00Z", total=11200, inp=10700,
                      cached=9500),
        ]
        _, reasons = self.build(records)
        self.assertEqual(1, reasons["atb_usage_mismatch"])

    def test_five_percent_threshold_stays_strict(self):
        # 5% exact does not trigger; 6% triggers.
        self.fake_command(export([
            task("T1", "claude", [
                segment("claude-code", "c1", "2026-11-19T10:00:00Z",
                        "2026-11-19T10:10:00Z",
                        usage={"input": 600, "output": 400, "total": 1000}),
            ]),
            task("T2", "claude", [
                segment("claude-code", "c2", "2026-11-19T11:00:00Z",
                        "2026-11-19T11:10:00Z",
                        usage={"input": 600, "output": 400, "total": 1000}),
            ]),
        ]))
        records = [
            record("c1", "2026-11-19T10:05:00Z", total=1050, parts=(650, 400, 0, 0, 0)),
            record("c2", "2026-11-19T11:05:00Z", total=1060, parts=(660, 400, 0, 0, 0)),
        ]
        _, reasons = self.build(records)
        self.assertEqual(1, reasons["atb_usage_mismatch"])

    def test_all_eight_sources_adapter_mapping_and_unknown_not_guessed(self):
        from tokens_cli import sources as source_registry
        expected_sources = {s.name for s in source_registry.SOURCES}
        self.assertEqual(expected_sources, set(tasks.ADAPTER_SOURCES.values()))
        self.assertEqual(9, len(expected_sources))
        expected_map = {
            "claude-code": "claude",
            "codex": "codex",
            "gemini-cli": "gemini",
            "opencode": "opencode",
            "antigravity": "antigravity",
            "cline": "cline",
            "roo": "cline",
            "roo-code": "cline",
            "kilo": "cline",
            "kilo-code": "cline",
            "pi": "pi",
            "pi-coding-agent": "pi",
            "qwen": "qwen",
            "qwen-code": "qwen",
            "ccr": "ccr",
            "claude-code-router": "ccr",
        }
        self.assertEqual(expected_map, tasks.ADAPTER_SOURCES)
        self.assertIsNone(tasks.ADAPTER_SOURCES.get("custom-plugin-agent"))
        self.assertIsNone(tasks.ADAPTER_SOURCES.get("unknown"))
        self.assertIsNone(tasks.ADAPTER_SOURCES.get("cline-custom"))

        self.fake_command(export([
            task("T-cline", "a-cline", [
                segment("cline", "cl-1", "2026-11-19T10:00:00Z", "2026-11-19T10:10:00Z")]),
            task("T-roo", "a-roo", [
                segment("roo-code", "ro-1", "2026-11-19T10:00:00Z", "2026-11-19T10:10:00Z")]),
            task("T-kilo", "a-kilo", [
                segment("kilo-code", "ki-1", "2026-11-19T10:00:00Z", "2026-11-19T10:10:00Z")]),
            task("T-roo-short", "a-roo-s", [
                segment("roo", "ro-2", "2026-11-19T10:00:00Z", "2026-11-19T10:10:00Z")]),
            task("T-kilo-short", "a-kilo-s", [
                segment("kilo", "ki-2", "2026-11-19T10:00:00Z", "2026-11-19T10:10:00Z")]),
            task("T-pi", "a-pi", [
                segment("pi-coding-agent", "pi-1", "2026-11-19T10:00:00Z", "2026-11-19T10:10:00Z")]),
            task("T-pi-short", "a-pi-s", [
                segment("pi", "pi-2", "2026-11-19T10:00:00Z", "2026-11-19T10:10:00Z")]),
            task("T-qwen", "a-qwen", [
                segment("qwen-code", "qw-1", "2026-11-19T10:00:00Z", "2026-11-19T10:10:00Z")]),
            task("T-qwen-short", "a-qwen-s", [
                segment("qwen", "qw-2", "2026-11-19T10:00:00Z", "2026-11-19T10:10:00Z")]),
            task("T-ccr", "a-ccr", [
                segment("claude-code-router", "ccr-1", "2026-11-19T10:00:00Z", "2026-11-19T10:10:00Z")]),
            task("T-ccr-short", "a-ccr-s", [
                segment("ccr", "ccr-2", "2026-11-19T10:00:00Z", "2026-11-19T10:10:00Z")]),
            task("T-unknown", "a-unk", [
                segment("mystery-plugin", "my-1", "2026-11-19T10:00:00Z", "2026-11-19T10:10:00Z")]),
        ]))
        records = [
            record("cl-1", "2026-11-19T10:05:00Z", source="cline"),
            record("ro-1", "2026-11-19T10:05:00Z", source="cline"),
            record("ki-1", "2026-11-19T10:05:00Z", source="cline"),
            record("ro-2", "2026-11-19T10:05:00Z", source="cline"),
            record("ki-2", "2026-11-19T10:05:00Z", source="cline"),
            record("pi-1", "2026-11-19T10:05:00Z", source="pi"),
            record("pi-2", "2026-11-19T10:05:00Z", source="pi"),
            record("qw-1", "2026-11-19T10:05:00Z", source="qwen"),
            record("qw-2", "2026-11-19T10:05:00Z", source="qwen"),
            record("ccr-1", "2026-11-19T10:05:00Z", source="ccr"),
            record("ccr-2", "2026-11-19T10:05:00Z", source="ccr"),
            record("my-1", "2026-11-19T10:05:00Z", source="mystery-plugin"),
        ]
        block, _ = self.build(records, include_analytics=True)
        by_id = {row["id"]: row for row in block["tasks"]}
        for tid in ("T-cline", "T-roo", "T-kilo", "T-roo-short", "T-kilo-short",
                    "T-pi", "T-pi-short", "T-qwen", "T-qwen-short",
                    "T-ccr", "T-ccr-short"):
            self.assertEqual(1, by_id[tid]["matched_segments"], tid)
        self.assertEqual(0, by_id["T-unknown"]["matched_segments"])
        lb = {row["agent"]: row for row in block["agent_leaderboard"]}
        self.assertEqual("cline", lb["a-cline"]["source"])
        self.assertEqual("cline", lb["a-roo"]["source"])
        self.assertEqual("cline", lb["a-kilo"]["source"])
        self.assertEqual("pi", lb["a-pi"]["source"])
        self.assertEqual("qwen", lb["a-qwen"]["source"])
        self.assertEqual("ccr", lb["a-ccr"]["source"])
        self.assertIsNone(lb["a-unk"]["source"])

    def test_summarize_agent_efficiency_metrics_sorting_and_edges(self):
        from decimal import Decimal
        self.assertEqual([], tasks.summarize_agent_efficiency([]))
        self.assertEqual([], tasks.summarize_agent_efficiency(None))

        rows = [
            # Multi-source priced agent with exact Decimal sum (0.1 + 0.2 = 0.3)
            {"id": "1", "agent": "alpha", "source": "claude", "status": "done",
             "merged": True, "cost": Decimal("0.10"), "priced": True,
             "tokens": 1000, "cache_read": 400},
            {"id": "2", "agent": "alpha", "source": "codex", "status": "open",
             "merged": False, "cost": Decimal("0.20"), "priced": True,
             "tokens": 2000, "cache_read": 1100},
            # Higher total spend agent (mixed priced + unpriced)
            {"id": "3", "agent": "beta", "source": "cline", "status": "completed",
             "merged": False, "cost": Decimal("2.50"), "priced": True,
             "tokens": 1000, "cache_read": 0},
            {"id": "4", "agent": "beta", "source": "cline", "status": "failed",
             "merged": False, "cost": None, "priced": False,
             "tokens": 500, "cache_read": None},
            # All-unpriced agents: sorted by total_tasks desc, then agent asc
            {"id": "5", "agent": "zeta", "source": "pi", "status": "done",
             "merged": False, "cost": None, "priced": False,
             "tokens": 400, "cache_read": 500},  # unbounded cache_read > tokens
            {"id": "6", "agent": "gamma", "source": "qwen", "status": "done",
             "merged": False, "cost": None, "priced": False,
             "tokens": 0, "cache_read": 0},  # zero denominator
            {"id": "7", "agent": "gamma", "source": "qwen", "status": "in_progress",
             "merged": False, "cost": None, "priced": False,
             "tokens": 0, "cache_read": 0},
            # Equal total spend tie-breaker: total_tasks desc, then agent asc
            {"id": "8", "agent": "delta", "source": "opencode", "status": "merged",
             "merged": True, "cost": Decimal("0.30"), "priced": True,
             "tokens": 600},  # missing cache_read key -> None
        ]
        board = tasks.summarize_agent_efficiency(rows)
        self.assertEqual(["beta", "alpha", "delta", "gamma", "zeta"],
                         [r["agent"] for r in board])

        beta = board[0]
        self.assertEqual("cline", beta["source"])
        self.assertEqual(2, beta["total_tasks"])
        self.assertEqual(1, beta["completed_tasks"])
        self.assertEqual(0.5, beta["completion_rate"])
        self.assertEqual(1, beta["priced_tasks"])
        self.assertEqual(1, beta["unpriced_tasks"])
        self.assertEqual(2.5, beta["total_usd"])
        self.assertEqual(2.5, beta["median_usd_per_task"])
        self.assertEqual(750.0, beta["avg_tokens_per_task"])
        self.assertEqual(0.0, beta["cache_read_share"])

        alpha = board[1]
        self.assertIsNone(alpha["source"])
        self.assertEqual(0.3, alpha["total_usd"])
        self.assertEqual(0.15, alpha["median_usd_per_task"])
        self.assertEqual(0.5, alpha["cache_read_share"])

        delta = board[2]
        self.assertEqual(1, delta["completed_tasks"])
        self.assertEqual(1.0, delta["completion_rate"])
        self.assertIsNone(delta["cache_read_share"])

        gamma = board[3]
        self.assertIsNone(gamma["total_usd"])
        self.assertIsNone(gamma["median_usd_per_task"])
        self.assertIsNone(gamma["cache_read_share"])
        self.assertEqual(0, gamma["priced_tasks"])
        self.assertEqual(2, gamma["unpriced_tasks"])

        zeta = board[4]
        self.assertIsNone(zeta["total_usd"])
        self.assertIsNone(zeta["cache_read_share"])
        json.dumps(board, allow_nan=False)

    def test_detect_runaway_tasks_thresholds_and_anonymize_canary(self):
        from decimal import Decimal
        # Empty / all unpriced
        self.assertEqual([], tasks.detect_runaway_tasks([]))
        self.assertEqual([], tasks.detect_runaway_tasks([
            {"id": "U1", "agent": "a", "status": "done", "cost": None, "priced": False},
        ]))
        # 1-2 tasks with $5.00 floor (median >= cost/3 so never falsely flagged)
        self.assertEqual([], tasks.detect_runaway_tasks([
            {"id": "S1", "agent": "a", "status": "done", "cost": Decimal("6.00"), "priced": True},
        ]))
        # Floor ($5.00) beats 3 * median ($3.00); median of [1,1,1,5,6] = 1.00
        floor_rows = [
            {"id": "T1", "agent": "a", "status": "done", "cost": Decimal("1.00"),
             "priced": True, "title": "Normal 1"},
            {"id": "T2", "agent": "a", "status": "done", "cost": Decimal("1.00"),
             "priced": True, "title": "Normal 2"},
            {"id": "T2b", "agent": "a", "status": "done", "cost": Decimal("1.00"),
             "priced": True, "title": "Normal 3"},
            {"id": "T3", "agent": "b", "status": "failed", "cost": Decimal("6.00"),
             "priced": True, "title": "SECRET_CANARY_TITLE /Users/alice/secret ses_999"},
            {"id": "T4", "agent": "b", "status": "done", "cost": Decimal("5.00"),
             "priced": True, "title": "Exact floor boundary"},
        ]
        plain = tasks.detect_runaway_tasks(floor_rows, anonymize=False)
        self.assertEqual(1, len(plain))
        self.assertEqual("T3", plain[0]["task_id"])
        self.assertEqual(6.0, plain[0]["cost_usd"])
        self.assertEqual(6.0, plain[0]["multiple_of_median"])
        self.assertEqual("failed", plain[0]["status"])
        self.assertIn("SECRET_CANARY_TITLE", plain[0]["title"])

        anon = tasks.detect_runaway_tasks(floor_rows, anonymize=True)
        self.assertEqual(1, len(anon))
        self.assertNotIn("title", anon[0])
        serialized = json.dumps(anon, allow_nan=False)
        self.assertNotIn("SECRET_CANARY_TITLE", serialized)
        self.assertNotIn("/Users/alice", serialized)
        self.assertNotIn("ses_999", serialized)

        # 3 * median ($12.00) beats floor ($5.00); median of [4,4,4,4,10,12,12.01] = 4.00
        scaled_rows = [
            {"id": "M1", "agent": "a", "status": "done", "cost": Decimal("4.00"), "priced": True},
            {"id": "M2", "agent": "a", "status": "done", "cost": Decimal("4.00"), "priced": True},
            {"id": "M2b", "agent": "a", "status": "done", "cost": Decimal("4.00"), "priced": True},
            {"id": "M2c", "agent": "a", "status": "done", "cost": Decimal("4.00"), "priced": True},
            {"id": "M3", "agent": "a", "status": "done", "cost": Decimal("10.00"), "priced": True},
            {"id": "M4", "agent": "a", "status": "done", "cost": Decimal("12.00"), "priced": True},
            {"id": "M5", "agent": "a", "status": "done", "cost": Decimal("12.01"), "priced": True},
        ]
        scaled = tasks.detect_runaway_tasks(scaled_rows)
        self.assertEqual(["M5"], [r["task_id"] for r in scaled])
        self.assertEqual(3.0, scaled[0]["multiple_of_median"])

        # Zero median avoids divide-by-zero / Inf / NaN
        zero_median = [
            {"id": "Z1", "agent": "a", "status": "done", "cost": Decimal("0.00"), "priced": True},
            {"id": "Z2", "agent": "a", "status": "done", "cost": Decimal("0.00"), "priced": True},
            {"id": "Z3", "agent": "a", "status": "done", "cost": Decimal("5.50"), "priced": True},
            {"id": "BAD", "agent": "a", "status": "done", "cost": float("nan"), "priced": True},
            {"id": "INF", "agent": "a", "status": "done", "cost": float("inf"), "priced": True},
        ]
        zero_flagged = tasks.detect_runaway_tasks(zero_median)
        self.assertEqual(["Z3"], [r["task_id"] for r in zero_flagged])
        self.assertIsNone(zero_flagged[0]["multiple_of_median"])
        json.dumps(zero_flagged, allow_nan=False)

    def test_build_tasks_analytics_json_safe_and_live_snapshot_compat(self):
        from tokens_cli import live_snapshot
        # Use claude-sonnet-4-5 ($3/$15 per 1M) for predictable high cost.
        self.fake_command(export([
            task("T-cheap-1", "worker-a", [
                segment("claude-code", "s1", "2026-11-19T10:00:00Z", "2026-11-19T10:10:00Z")],
                title="Cheap 1"),
            task("T-cheap-2", "worker-a", [
                segment("claude-code", "s2", "2026-11-19T10:00:00Z", "2026-11-19T10:10:00Z")],
                title="Cheap 2"),
            task("T-runaway", "worker-b", [
                segment("cline", "s3", "2026-11-19T10:00:00Z", "2026-11-19T10:10:00Z")],
                title="SUPER_SECRET_RUNAWAY", status="failed", merged=False),
            task("T-unpriced", "worker-c", [
                segment("qwen-code", "s4", "2026-11-19T10:00:00Z", "2026-11-19T10:10:00Z")],
                title="Unpriced model"),
        ]))
        records = [
            dict(
                record("s1", "2026-11-19T10:05:00Z", total=1000,
                       parts=(600, 400, 0, 0, 0), model="claude-sonnet-5.5"),
                billing=readers._claude_billing({
                    "input_tokens": 600, "output_tokens": 400,
                    "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0,
                }),
            ),
            dict(
                record("s2", "2026-11-19T10:05:00Z", total=1000,
                       parts=(600, 400, 0, 0, 0), model="claude-sonnet-5.5"),
                billing=readers._claude_billing({
                    "input_tokens": 600, "output_tokens": 400,
                    "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0,
                }),
            ),
            dict(
                record("s3", "2026-11-19T10:05:00Z", source="cline", total=1_000_000,
                       parts=(200_000, 500_000, 300_000, 0, 0), model="claude-sonnet-5.5"),
                billing=readers._cline_billing({
                    "tokensIn": 200_000, "tokensOut": 500_000,
                    "cacheReads": 300_000, "cacheWrites": 0,
                }),
            ),
            record("s4", "2026-11-19T10:05:00Z", source="qwen", total=5000,
                   parts=(4000, 1000, 0, 0, 0), model="nonexistent-unpriced-model-xyz"),
        ]
        # Default build_tasks stays 100% compatible with live_snapshot._tasks_shape.
        legacy, _ = self.build(records)
        legacy_anon, _ = self.build(records, anonymize=True)
        live_snapshot._tasks_shape(legacy)
        live_snapshot._tasks_shape(legacy_anon)
        self.assertNotIn("agent_leaderboard", legacy)
        self.assertNotIn("runaway_tasks", legacy)

        # Opt-in include_analytics=True adds leaderboard & runaway_tasks.
        rich, _ = self.build(records, include_analytics=True, anonymize=True)
        raw_json = json.dumps(rich, allow_nan=False)
        self.assertNotIn("SUPER_SECRET_RUNAWAY", raw_json)
        self.assertNotIn("s3", [r.get("task_id") for r in rich["runaway_tasks"]])
        lb = {r["agent"]: r for r in rich["agent_leaderboard"]}
        self.assertEqual("cline", lb["worker-b"]["source"])
        self.assertEqual(0.3, lb["worker-b"]["cache_read_share"])
        self.assertIsNone(lb["worker-c"]["total_usd"])
        self.assertEqual(1, lb["worker-c"]["unpriced_tasks"])
        self.assertEqual(["T-runaway"], [r["task_id"] for r in rich["runaway_tasks"]])
        self.assertNotIn("title", rich["runaway_tasks"][0])

        # Verify loading=True branch compatibility as well.
        import threading
        gate = self.root / "release-loading-compat"
        self.fake_command(export([]), gate_file=gate)
        done = threading.Event()
        tasks.add_refresh_listener(done.set)
        self.addCleanup(tasks.remove_refresh_listener, done.set)
        loading_legacy, _ = self.build(records, background=True)
        live_snapshot._tasks_shape(loading_legacy)
        self.assertNotIn("agent_leaderboard", loading_legacy)
        loading_rich, _ = self.build(records, background=True, include_analytics=True)
        self.assertEqual([], loading_rich["agent_leaderboard"])
        self.assertEqual([], loading_rich["runaway_tasks"])
        gate.touch()
        self.assertTrue(done.wait(20))
