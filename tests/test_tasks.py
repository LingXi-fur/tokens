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
