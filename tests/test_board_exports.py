"""One short-lived Board export worker even with multiple repositories."""
from tests import _hermetic  # noqa: F401

from datetime import datetime, timezone
from pathlib import Path
import os
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from tokens_cli import config, tasks


class ExportBatchTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.repos = [str(root / name) for name in ("aa", "bb", "cc")]
        for repo in self.repos:
            (Path(repo) / ".taskboard").mkdir(parents=True)
        for p in (patch.object(config, "CACHE_DIR", str(root / "cache")),
                  patch.dict(os.environ, {"TOKENS_ATB_REPOS": ""}),
                  patch.object(tasks, "_LAST_REPOS", ()), patch.object(tasks, "_LISTENERS", [])):
            p.start()
            self.addCleanup(p.stop)

    def build(self, repos):
        return tasks.build_tasks(records=[], repos=repos, rates_table={}, now=datetime.now(timezone.utc),
                                 background=True)[0]

    def test_real_export_processes_never_overlap_or_restart_on_warm_read(self):
        # Exercise command splitting, cwd and the actual subprocess boundary.
        # An exclusive directory catches overlapping exports even on Windows.
        root = Path(self.repos[0]).parent
        script = root / "sample board.py"
        script.write_text(
            "from pathlib import Path\n"
            "import sys, time\n"
            "assert sys.argv[1:] == ['export', '--json']\n"
            "repo = Path.cwd()\n"
            "lock = repo.parent / 'active'\n"
            "lock.mkdir()\n"
            "try:\n"
            "    with (repo.parent / 'visits').open('a', encoding='utf-8') as log:\n"
            "        print(repo.name, file=log)\n"
            "    time.sleep(0.05)\n"
            "    print('{\"schema\":1,\"tasks\":[]}')\n"
            "finally:\n"
            "    lock.rmdir()\n",
            encoding="utf-8",
        )
        command = f'"{sys.executable}" -I -B "{script}"'
        completed, workers = threading.Event(), []

        def notify():
            workers.append(threading.current_thread())
            completed.set()

        tasks.add_refresh_listener(notify)
        with patch.dict(os.environ, {"TOKENS_ATB_CMD": command}):
            self.assertTrue(self.build(self.repos + self.repos)["loading"])
            self.assertTrue(completed.wait(15))
            workers[0].join(3)
            self.assertFalse(workers[0].is_alive())
            self.assertFalse(self.build(self.repos)["loading"])
        self.assertEqual(["aa", "bb", "cc"], (root / "visits").read_text(encoding="utf-8").splitlines())
        self.assertFalse((root / "active").exists())
        self.assertEqual(1, len(workers))
        self.assertFalse(tasks._PENDING)
        self.assertFalse(tasks._RUNNING)
        self.assertTrue(all(entry["error"] is None for entry in tasks._load_cache()["repos"].values()))

    def test_one_cache_replace_for_a_batch_preserves_existing_repos(self):
        previous = {"signature": 7, "fetched_at": 1, "export": None, "error": "atb_failed"}
        self.assertTrue(tasks._store_entries({"unrelated": previous}))
        finished = threading.Event()
        tasks.add_refresh_listener(finished.set)
        with patch.object(tasks, "_run_export", return_value=({"schema": 1, "tasks": []}, None)), \
                patch.object(tasks.os, "replace", wraps=os.replace) as commit:
            self.assertTrue(self.build(self.repos)["loading"])
            self.assertTrue(finished.wait(5))
            self.assertEqual(commit.call_count, 1)
        cache = tasks._load_cache()["repos"]
        self.assertEqual(cache.pop("unrelated"), previous)
        self.assertEqual(set(cache), set(self.repos))

    def test_cold_repos_run_serially_release_workers_and_request_one_scan(self):
        running, lock = set(), threading.Lock()
        gate, started, finished = threading.Event(), threading.Event(), threading.Event()
        workers, notices, overlaps, calls = set(), [], [], []

        def export(repo):
            with lock:
                workers.add(threading.current_thread())
                if running:
                    overlaps.append(repo)
                running.add(repo)
                calls.append(repo)
            started.set()
            gate.wait(10)
            with lock:
                running.remove(repo)
            return {"schema": 1, "tasks": []}, None

        def notice():
            notices.append(tasks.refresh_signature()[0])
            if not tasks._RUNNING:
                finished.set()

        tasks.add_refresh_listener(notice)
        with patch.object(tasks, "_run_export", side_effect=export):
            try:
                self.assertTrue(self.build(self.repos[:2])["loading"])
                self.assertTrue(started.wait(5))
                self.assertTrue(self.build(self.repos)["loading"])
            finally:
                gate.set()
            self.assertTrue(finished.wait(8))
            for worker in list(workers):
                worker.join(3)
                self.assertFalse(worker.is_alive())
        self.assertFalse(overlaps)
        self.assertCountEqual(self.repos, calls)
        self.assertEqual(len(notices), 1)
        self.assertEqual(len(workers), 1)
        self.assertEqual(set(tasks._load_cache()["repos"]), set(self.repos))
        self.assertFalse(tasks._RUNNING)

    def test_corrupted_export_cannot_strand_queue_or_expose_errors(self):
        done = threading.Event()
        tasks.add_refresh_listener(done.set)
        results = [RuntimeError("private"), ({"schema": 1, "tasks": []}, None), (None, "atb_schema")]
        with patch.object(tasks, "_run_export", side_effect=results):
            self.assertTrue(self.build(self.repos)["loading"])
            self.assertTrue(done.wait(5))
        self.assertFalse(tasks._PENDING)
        self.assertFalse(tasks._RUNNING)
        entries = tasks._load_cache()["repos"]
        self.assertEqual([entries[p]["error"] for p in self.repos], ["atb_failed", None, "atb_schema"])
        self.assertNotIn("private", str(entries[self.repos[0]]))

    def test_failure_to_publish_does_not_wake_loop_or_leave_temporary_files(self):
        done = threading.Event()
        owners = set()
        tasks.add_refresh_listener(done.set)
        before = tasks.refresh_signature()[0]
        def export(repo):
            owners.add(threading.current_thread())
            return {"schema": 1, "tasks": []}, None

        with patch.object(tasks, "_run_export", side_effect=export), patch.object(
                tasks.os, "replace", side_effect=PermissionError):
            self.assertTrue(self.build(self.repos)["loading"])
            for th in [th for th in threading.enumerate() if th.name == "tokens-atb-export"]:
                th.join(5)
        self.assertFalse(done.is_set())
        self.assertEqual(before, tasks.refresh_signature()[0])
        self.assertFalse(tasks._RUNNING)
        self.assertFalse(tasks._PENDING)
        self.assertFalse(list(Path(config.CACHE_DIR).glob("*.tmp")))
        self.assertEqual(len(owners), 1)
        self.assertFalse(next(iter(owners)).is_alive())

    def test_failure_to_create_worker_does_not_reserve_repos_forever(self):
        with patch.object(threading.Thread, "start", side_effect=RuntimeError):
            self.build(self.repos)
        self.assertFalse(tasks._PENDING)
        self.assertFalse(tasks._RUNNING)

    def _revalidate(self, updated=False, move_stamp=False, activity=False):
        repos = self.repos
        cached = {"schema": 1, "generated": "2025-01-01T01:10:00Z", "tasks": []}
        if activity:
            cached["tasks"] = [{"id": "T123", "sessions": [], "stale": False}]
        entries = {r: {"signature": tasks._taskboard_signature(r), "export": cached, "error": None,
                       "fetched_at": 0} for r in repos}
        self.assertTrue(tasks._store_entries(entries))
        before = tasks.refresh_signature()[0]
        notices, workers, calls = [], set(), []
        started = threading.Event()

        def export(repo):
            calls.append(repo)
            workers.add(threading.current_thread())
            started.set()
            result = dict(cached, generated="2026-01-01T01:10:00Z")
            if activity:
                result["excluded"] = [{"id": "unrelated"}]
                result["tasks"] = [dict(cached["tasks"][0], stale=True, file_activity_at=42)]
            if updated and repo == repos[0]:
                result["tasks"] = [{"id": "T123", "sessions": []}]
            if move_stamp and repo == repos[-1]:
                directory = Path(repo, ".taskboard")
                newer = directory.stat().st_mtime_ns + 5_000_000_000
                os.utime(directory, ns=(newer, newer))
            return result, None

        tasks.add_refresh_listener(lambda: notices.append(True))
        with patch.object(tasks, "_run_export", side_effect=export):
            block = self.build(repos)
            self.assertTrue(started.wait(5))
            worker = next(iter(workers))
            worker.join(5)
            self.assertFalse(worker.is_alive())
        self.assertTrue(block["available"])
        self.assertFalse(block["loading"])
        self.assertCountEqual(calls, repos)
        self.assertEqual(len(workers), 1)
        self.assertFalse(tasks._RUNNING)
        self.assertFalse(tasks._PENDING)
        self.assertEqual(len(notices), int(updated or move_stamp))
        self.assertEqual(tasks.refresh_signature()[0] - before, len(notices))
        self.assertTrue(all(row["fetched_at"] > 0 for row in tasks._load_cache()["repos"].values()))

    def test_renewing_a_timestamp_only_does_not_wake_scanner(self):
        self._revalidate()

    def test_unused_activity_and_exclusions_update_the_cache_without_a_rescan(self):
        self._revalidate(activity=True)
        for row in tasks._load_cache()["repos"].values():
            self.assertTrue(row["export"]["tasks"][0]["stale"])
            self.assertEqual(row["export"]["excluded"], [{"id": "unrelated"}])

    def test_every_billing_field_and_segment_change_remains_visible(self):
        base = dict(id="T123", title="test", status="doing", agent="tester",
                    merged=False, rework_count=0, sessions=[{"id": "sid", "usage": {"total": 1}}])
        changed = dict(id="T124", title="check", status="done", agent="helper",
                       merged=True, rework_count=1, sessions=[{"id": "sid", "usage": {"total": 2}}])
        for field, new in changed.items():
            with self.subTest(field=field):
                self.assertNotEqual(tasks._content({"schema": 1, "tasks": [base]}),
                                    tasks._content({"schema": 1, "tasks": [dict(base, **{field: new})]}))

    def test_real_change_after_ttl_still_wakes_once(self):
        self._revalidate(updated=True)

    def test_board_change_during_export_is_not_lost(self):
        self._revalidate(move_stamp=True)
