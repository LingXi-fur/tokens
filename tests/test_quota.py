"""Synthetic contracts for `tokens quota`.

All files and databases are temporary. Scanners receive synthetic JSONL with a
sentinel body string; tests assert the sentinel, cwd, and session never reach
text or JSON output.
"""
from tests import _hermetic  # noqa: F401
import io
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
sys.path.insert(0, str(SRC))

from tokens_cli import cli, config, quota  # noqa: E402

TZ = ZoneInfo("Asia/Shanghai")
NOW = datetime(2026, 11, 10, 18, 0, tzinfo=TZ)
SECRET = "SECRET BODY SENTINEL"


def snapshot(observed, used, minutes=300, resets=None, plan="plus",
             limit_id="codex", limit_name=None):
    return {
        "observed_at": observed.timestamp(),
        "plan_type": plan,
        "limit_id": limit_id,
        "limit_name": limit_name,
        "window_minutes": minutes,
        "used_percent": used,
        "resets_at": None if resets is None else resets.timestamp(),
    }


def window_of(plans, minutes, limit_name=None, plan_type="plus"):
    for plan in plans:
        if plan["plan_type"] != plan_type:
            continue
        for limit in plan["limits"]:
            if limit["limit_name"] != limit_name:
                continue
            for window in limit["windows"]:
                if window["window_minutes"] == minutes:
                    return window
    raise AssertionError(f"missing window {minutes}/{limit_name}")


def claude_record(at, model="claude-opus-5.5", request="claude-opus-5-5", total=100):
    return {
        "source": "claude",
        "ts": at.isoformat(),
        "model": model,
        "request_model": request,
        "total": total,
    }


def write_lines(path, objects):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        for obj in objects:
            handle.write(obj if isinstance(obj, str) else json.dumps(obj))
            handle.write("\n")


class CodexQuotaTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(quota.config, "TZ", TZ)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_windows_follow_minutes_not_primary_secondary_labels(self):
        now = NOW
        snapshots = [
            snapshot(now - timedelta(minutes=10), 20, minutes=300),
            snapshot(now, 42, minutes=300),
            snapshot(now, 61, minutes=10080, resets=now + timedelta(days=4)),
            # A primary window that is actually weekly must still be weekly.
            snapshot(now - timedelta(minutes=5), 9, minutes=10080,
                     resets=now + timedelta(days=4)),
            snapshot(now, 3, minutes=10080, resets=now + timedelta(days=4),
                     limit_name="gpt-reserve"),
        ]
        plans = quota.summarize_codex(snapshots, now)
        self.assertEqual(42, window_of(plans, 300)["used_percent"])
        self.assertEqual(61, window_of(plans, 10080)["used_percent"])
        self.assertEqual(3, window_of(plans, 10080, limit_name="gpt-reserve")["used_percent"])
        self.assertEqual({"gpt-reserve", None},
                         {limit["limit_name"] for plan in plans for limit in plan["limits"]})

    def test_plan_type_null_and_plus_share_one_limit_group(self):
        now = NOW
        plans = quota.summarize_codex([
            snapshot(now - timedelta(days=5), 15, minutes=10080,
                     resets=now + timedelta(days=1), plan=None),
            snapshot(now, 94, minutes=10080,
                     resets=now + timedelta(days=1), plan="plus"),
        ], now)
        self.assertEqual(1, len(plans))
        self.assertEqual("plus", plans[0]["plan_type"])
        self.assertEqual(1, len(plans[0]["limits"]))
        self.assertEqual(94, window_of(plans, 10080)["used_percent"])
        self.assertTrue(window_of(plans, 10080)["observed_at"].startswith("2026-11-10T18:00"))

    def test_epoch_and_iso_resets_are_both_supported(self):
        now = NOW
        epoch_window = quota.summarize_codex(
            [snapshot(now, 10, resets=now + timedelta(hours=2))], now)[0]["limits"][0]["windows"][0]
        iso_snapshot = snapshot(now, 10)
        iso_snapshot["resets_at"] = (now + timedelta(hours=3)).isoformat()
        iso_window = quota.summarize_codex([iso_snapshot], now)[0]["limits"][0]["windows"][0]
        self.assertIsNotNone(epoch_window["resets_at"])
        self.assertIsNotNone(iso_window["resets_at"])
        self.assertTrue(epoch_window["resets_at"].startswith("2026-11-10T20:00"))
        self.assertTrue(iso_window["resets_at"].startswith("2026-11-10T21:00"))

    def test_expired_window_drops_the_stale_percentage(self):
        now = NOW
        plans = quota.summarize_codex(
            [snapshot(now - timedelta(minutes=10), 99, resets=now - timedelta(minutes=1))],
            now)
        window = window_of(plans, 300)
        self.assertEqual("expired", window["status"])
        self.assertIsNone(window["used_percent"])
        self.assertEqual("expired", window["projection"]["status"])

    def test_velocity_needs_two_snapshots_and_five_minutes(self):
        now = NOW
        one = quota.summarize_codex([snapshot(now, 40)], now)
        self.assertIsNone(window_of(one, 300)["velocity_per_hour"])
        self.assertEqual("insufficient", window_of(one, 300)["projection"]["status"])

        too_short = quota.summarize_codex([
            snapshot(now - timedelta(minutes=2), 40),
            snapshot(now, 41),
        ], now)
        self.assertIsNone(window_of(too_short, 300)["velocity_per_hour"])

    def test_projection_before_and_after_reset(self):
        now = NOW
        rows = [snapshot(now - timedelta(minutes=10), 40),
                snapshot(now, 50)]
        hit = quota.summarize_codex(
            [dict(row, resets_at=(now + timedelta(hours=5)).timestamp()) for row in rows], now)
        self.assertEqual("hit", window_of(hit, 300)["projection"]["status"])
        safe = quota.summarize_codex(
            [dict(row, resets_at=(now + timedelta(minutes=30)).timestamp()) for row in rows], now)
        self.assertEqual("safe", window_of(safe, 300)["projection"]["status"])
        self.assertGreater(
            quota._epoch(window_of(safe, 300)["projection"]["projected_at"]),
            now.timestamp() + 30 * 60,
        )

    def test_non_dict_rate_limits_and_missing_timestamp_are_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "rollout-a.jsonl")
            write_lines(path, [
                {"timestamp": NOW.isoformat(), "payload": {"rate_limits": "not-a-dict"}},
                {"payload": {"rate_limits": {"primary": {"window_minutes": 300,
                                                          "used_percent": 5}}}},
                {"timestamp": NOW.isoformat(), "payload": {"rate_limits": {
                    "plan_type": "plus", "limit_id": "codex",
                    "primary": {"window_minutes": 300, "used_percent": 42,
                                "resets_at": (NOW + timedelta(hours=1)).timestamp()},
                }}},
            ])
            snapshots = quota._scan_codex_file(path)
        self.assertEqual(1, len(snapshots))
        self.assertEqual(42, snapshots[0]["used_percent"])
        self.assertEqual(300, snapshots[0]["window_minutes"])


class ClaudeQuotaTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(quota.config, "TZ", TZ)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_scanner_reads_quota_fields_and_passes_types_through(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "session.jsonl")
            write_lines(path, [
                {"timestamp": NOW.isoformat(), "error": "rate_limit",
                 "isApiErrorMessage": True, "apiErrorStatus": 429,
                 "quotaLimits": {"rateLimitType": "seven_day", "status": "rejected",
                                 "resetsAt": int((NOW + timedelta(days=2)).timestamp())},
                 "message": {"content": SECRET}},
                {"timestamp": (NOW - timedelta(hours=1)).isoformat(), "error": "rate_limit",
                 "isApiErrorMessage": True, "apiErrorStatus": 429,
                 "apiErrorParams": {"rate_limit_info": {
                     "rateLimitType": "five_hour", "resetsAt":
                         int((NOW + timedelta(hours=1)).timestamp())}}},
                {"timestamp": (NOW - timedelta(hours=2)).isoformat(), "error": "rate_limit",
                 "isApiErrorMessage": True, "apiErrorStatus": 429},
                {"timestamp": NOW.isoformat(), "error": "other", "message": SECRET},
            ])
            events = quota._scan_claude_file(path)
        self.assertEqual(3, len(events))
        self.assertEqual("seven_day", events[0]["type"])
        self.assertIsNotNone(events[0]["resets_at"])
        self.assertEqual("five_hour", events[1]["type"])
        self.assertIsNotNone(events[1]["resets_at"])
        self.assertIsNone(events[2]["resets_at"])
        self.assertNotIn(SECRET, json.dumps(events))

    def test_direct_records_exclude_ccr_backends(self):
        rows = [
            claude_record(NOW - timedelta(hours=1), total=100),
            claude_record(NOW - timedelta(hours=1), model="glm-5.3",
                          request="claude-opus-5-5", total=9999),
            claude_record(NOW - timedelta(hours=1), model="claude-opus-5.5",
                          request="anthropic/claude-ccr-h00", total=8888),
        ]
        direct = quota.direct_claude_records(rows)
        self.assertEqual([100], [row["total"] for row in direct])

    def test_capacity_median_min_max_and_sample_count(self):
        direct = [
            {"at": (NOW - timedelta(hours=6)).timestamp(), "total": 100},
            {"at": (NOW - timedelta(hours=4)).timestamp(), "total": 200},
            {"at": (NOW - timedelta(hours=2)).timestamp(), "total": 400},
        ]
        events = [
            {"at": (NOW - timedelta(hours=3)).timestamp(), "type": "five_hour",
             "resets_at": (NOW - timedelta(hours=2)).timestamp()},
            {"at": (NOW - timedelta(hours=1)).timestamp(), "type": "five_hour",
             "resets_at": NOW.timestamp()},
        ]
        summary = quota.summarize_claude(events, direct, NOW)
        self.assertEqual(2, summary["samples"]["count"])
        self.assertEqual(450, summary["samples"]["median"])
        self.assertEqual(300, summary["samples"]["min"])
        self.assertEqual(600, summary["samples"]["max"])

    def test_duplicate_events_collapse_and_windows_count_once(self):
        reset = NOW - timedelta(hours=1)
        direct = [
            {"at": (NOW - timedelta(hours=4)).timestamp(), "total": 100},
            {"at": (NOW - timedelta(hours=2)).timestamp(), "total": 200},
        ]
        duplicate = {"at": (NOW - timedelta(hours=1)).timestamp(), "type": "five_hour",
                     "resets_at": reset.timestamp()}
        summary = quota.summarize_claude([
            duplicate,
            dict(duplicate),
            {"at": (NOW - timedelta(minutes=50)).timestamp(), "type": "five_hour",
             "resets_at": reset.timestamp()},
        ], direct, NOW)
        self.assertEqual(1, summary["samples"]["count"])
        self.assertEqual(300, summary["samples"]["median"])
        self.assertEqual(2, len(summary["events"]))

    def test_only_five_hour_events_feed_five_hour_capacity(self):
        reset = NOW - timedelta(hours=1)
        direct = [{"at": (NOW - timedelta(hours=2)).timestamp(), "total": 500}]
        summary = quota.summarize_claude([
            {"at": (NOW - timedelta(hours=1)).timestamp(), "type": "seven_day",
             "resets_at": reset.timestamp()},
            {"at": (NOW - timedelta(hours=1)).timestamp(), "type": "five_hour",
             "resets_at": reset.timestamp()},
            {"at": (NOW - timedelta(hours=1)).timestamp(), "type": None,
             "resets_at": (NOW - timedelta(minutes=30)).timestamp()},
        ], direct, NOW)
        self.assertEqual(2, summary["samples"]["count"])
        self.assertEqual(3, len(summary["events"]))

    def test_velocity_denominator_is_capped_at_one_hour(self):
        direct = [
            {"at": (NOW - timedelta(hours=2)).timestamp(), "total": 1},
            {"at": (NOW - timedelta(minutes=6)).timestamp(), "total": 100},
            {"at": (NOW - timedelta(minutes=3)).timestamp(), "total": 100},
            {"at": NOW.timestamp(), "total": 100},
        ]
        current = quota.summarize_claude([], direct, NOW)["current"]
        # 300 tokens over the capped one-hour denominator, not over six minutes.
        self.assertAlmostEqual(300, current["velocity_per_hour"])
        self.assertLessEqual(current["velocity_per_hour"], 300 * 10)

    def test_safe_floor_can_raise_capacity_above_hit_samples(self):
        direct = [
            {"at": (NOW - timedelta(hours=12)).timestamp(), "total": 100},
            {"at": (NOW - timedelta(hours=11)).timestamp(), "total": 50},
            {"at": (NOW - timedelta(hours=4)).timestamp(), "total": 10},
        ]
        events = [{"at": (NOW - timedelta(hours=3)).timestamp(), "type": "five_hour",
                   "resets_at": (NOW - timedelta(hours=2)).timestamp()}]
        summary = quota.summarize_claude(events, direct, NOW)
        samples = summary["samples"]
        self.assertEqual("safe_floor", samples["basis"])
        self.assertEqual(150, samples["safe_floor"])
        self.assertEqual(1, samples["safe_windows"])
        self.assertEqual(150, summary["current"]["capacity_tokens"])

    def test_beyond_estimate_without_current_hit_has_no_projection(self):
        direct = [
            {"at": (NOW - timedelta(hours=12)).timestamp(), "total": 10},
            {"at": (NOW - timedelta(hours=4)).timestamp(), "total": 200},
        ]
        events = [{"at": (NOW - timedelta(hours=10)).timestamp(), "type": "five_hour",
                   "resets_at": (NOW - timedelta(hours=9)).timestamp()}]
        current = quota.summarize_claude(events, direct, NOW)["current"]
        self.assertFalse(current["has_hit"])
        self.assertEqual("beyond_estimate", current["projection"]["status"])
        self.assertIsNone(current["projection"]["projected_at"])

    def test_safe_floor_forecast_uses_past_floor_without_warning(self):
        direct = [
            {"at": (NOW - timedelta(hours=14)).timestamp(), "total": 100},
            {"at": (NOW - timedelta(hours=6)).timestamp(), "total": 400},
            {"at": (NOW - timedelta(hours=5)).timestamp(), "total": 400},
            {"at": (NOW - timedelta(minutes=40)).timestamp(), "total": 100},
            {"at": (NOW - timedelta(minutes=20)).timestamp(), "total": 100},
        ]
        events = [{"at": (NOW - timedelta(hours=10)).timestamp(), "type": "five_hour",
                   "resets_at": (NOW - timedelta(hours=9)).timestamp()}]
        summary = quota.summarize_claude(events, direct, NOW)
        self.assertEqual("safe_floor", summary["samples"]["basis"])
        current = summary["current"]
        self.assertEqual("past_floor", current["projection"]["status"])
        self.assertIsNotNone(current["projection"]["projected_at"])
        report = {
            "generated_at": NOW.isoformat(), "timezone": "Asia/Shanghai",
            "sources": ["claude"], "unsupported": [],
            "codex": {"selected": False, "kind": "official", "snapshot_count": 0,
                      "files": 0, "plans": []},
            "claude": {"selected": True, "files": 1, **summary},
            "opencode": {"selected": False, "kind": "none", "available": False,
                         "reason": "no_official_quota_data"},
            "parsed_files": 1,
        }
        stdout = io.StringIO()
        with mock.patch("sys.stdout", stdout):
            quota.print_report(report, lang="zh")
        text = stdout.getvalue()
        self.assertIn("不代表会撞线", text)
        self.assertIn("ℹ", text)
        self.assertNotIn("⚠", text)
        self.assertIn("按最近 1 小时速度", text)

    def test_hits_basis_forecast_still_reports_hit(self):
        direct = [
            {"at": (NOW - timedelta(hours=14)).timestamp(), "total": 1000},
            {"at": (NOW - timedelta(minutes=40)).timestamp(), "total": 100},
            {"at": (NOW - timedelta(minutes=20)).timestamp(), "total": 100},
        ]
        events = [{"at": (NOW - timedelta(hours=10)).timestamp(), "type": "five_hour",
                   "resets_at": (NOW - timedelta(hours=9)).timestamp()}]
        current = quota.summarize_claude(events, direct, NOW)["current"]
        self.assertEqual("hit", current["projection"]["status"])

    def test_window_younger_than_fifteen_minutes_is_insufficient(self):
        young = [
            {"at": (NOW - timedelta(minutes=10)).timestamp(), "total": 100},
            {"at": (NOW - timedelta(minutes=5)).timestamp(), "total": 100},
            {"at": NOW.timestamp(), "total": 100},
        ]
        current = quota.summarize_claude([], young, NOW)["current"]
        self.assertTrue(current["window_too_new"])
        self.assertIsNone(current["velocity_per_hour"])
        self.assertEqual("insufficient", current["projection"]["status"])

        older = [
            {"at": (NOW - timedelta(hours=14)).timestamp(), "total": 1000},
            {"at": (NOW - timedelta(minutes=20)).timestamp(), "total": 10},
            {"at": (NOW - timedelta(minutes=10)).timestamp(), "total": 10},
            {"at": NOW.timestamp(), "total": 10},
        ]
        events = [{"at": (NOW - timedelta(hours=10)).timestamp(), "type": "five_hour",
                   "resets_at": (NOW - timedelta(hours=9)).timestamp()}]
        current = quota.summarize_claude(events, older, NOW)["current"]
        self.assertFalse(current["window_too_new"])
        self.assertIsNotNone(current["velocity_per_hour"])
        self.assertNotEqual("insufficient", current["projection"]["status"])

    def test_current_window_with_hit_event_reports_hit(self):
        direct = [{"at": (NOW - timedelta(hours=4)).timestamp(), "total": 200}]
        events = [{"at": (NOW - timedelta(hours=1)).timestamp(), "type": "five_hour",
                   "resets_at": (NOW + timedelta(hours=4)).timestamp()}]
        current = quota.summarize_claude(events, direct, NOW)["current"]
        self.assertTrue(current["has_hit"])
        self.assertEqual("hit", current["projection"]["status"])

    def test_no_reset_events_merge_within_sixty_seconds(self):
        start = (NOW - timedelta(hours=1)).timestamp()
        events = [
            {"at": start, "type": None, "resets_at": None},
            {"at": start + 30, "type": None, "resets_at": None},
            {"at": start + 90, "type": None, "resets_at": None},
            {"at": start + 30, "type": "five_hour", "resets_at": None},
        ]
        deduped = quota._dedupe_events(events)
        self.assertEqual(3, len(deduped))
        self.assertEqual([start, start + 30, start + 90],
                         [event["at"] for event in deduped])

    def test_window_split_opens_new_window_at_exactly_five_hours(self):
        start = (NOW - timedelta(hours=10)).timestamp()
        direct = [
            {"at": start, "total": 1},
            {"at": start + quota.CLAUDE_WINDOW_SECONDS - 1, "total": 1},
            {"at": start + quota.CLAUDE_WINDOW_SECONDS, "total": 1},
        ]
        windows = quota._claude_windows(direct, until=NOW.timestamp())
        self.assertEqual(2, len(windows))
        self.assertEqual(start, windows[0]["start"])
        self.assertEqual(start + quota.CLAUDE_WINDOW_SECONDS, windows[1]["start"])
        self.assertEqual(2, len(windows[0]["rows"]))
        self.assertEqual(1, len(windows[1]["rows"]))

    def test_no_samples_and_current_window_inference(self):
        summary = quota.summarize_claude([], [], NOW)
        self.assertEqual(0, summary["samples"]["count"])
        self.assertIsNone(summary["samples"]["median"])
        self.assertIsNone(summary["current"])

        direct = [{"at": (NOW - timedelta(hours=4)).timestamp(), "total": 100},
                  {"at": (NOW - timedelta(hours=1)).timestamp(), "total": 200}]
        current = quota.summarize_claude([], direct, NOW)["current"]
        self.assertTrue(current["start"].startswith("2026-11-10T14:00"))
        self.assertTrue(current["end"].startswith("2026-11-10T19:00"))
        self.assertEqual(300, current["direct_tokens"])


class QuotaCollectionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.claude_root = self.root / "claude"
        self.codex_root = self.root / "codex"
        self.codex_archive = self.root / "codex-archive"
        self.cache_root = self.root / "cache"
        self.claude_file = self.claude_root / "project" / "session.jsonl"
        self.codex_file = self.codex_root / "2026" / "11" / "10" / "rollout-a.jsonl"
        self.claude_root.mkdir(parents=True)
        self.codex_root.mkdir(parents=True)
        self.codex_archive.mkdir()
        self.cache_root.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def _patches(self):
        return [
            mock.patch.object(config, "CLAUDE_PROJECTS", str(self.claude_root)),
            mock.patch.object(config, "CODEX_SESSIONS", str(self.codex_root)),
            mock.patch.object(config, "CODEX_ARCHIVED_SESSIONS", str(self.codex_archive)),
            mock.patch.object(config, "OPENCODE_DB", str(self.root / "missing-opencode.db")),
            mock.patch.object(config, "CACHE_DIR", str(self.cache_root)),
            mock.patch.object(quota.readers, "read_all", return_value=[]),
        ]

    def test_collection_output_is_private_and_covers_all_sources(self):
        write_lines(self.claude_file, [
            {"timestamp": (NOW - timedelta(minutes=10)).isoformat(),
             "error": "rate_limit", "isApiErrorMessage": True, "apiErrorStatus": 429,
             "sessionId": "ses_synthetic", "cwd": "/synthetic/private-project",
             "quotaLimits": {"rateLimitType": "five_hour", "status": "rejected",
                             "resetsAt": int((NOW + timedelta(hours=1)).timestamp())},
             "message": {"content": SECRET}},
            {"timestamp": (NOW - timedelta(minutes=5)).isoformat(),
             "message": {"content": SECRET}},
        ])
        write_lines(self.codex_file, [
            {"timestamp": NOW.isoformat(), "payload": {
                "rate_limits": {
                    "plan_type": "plus", "limit_id": "codex", "limit_name": None,
                    "primary": {"window_minutes": 300, "used_percent": 42,
                                "resets_at": (NOW + timedelta(hours=1)).timestamp()},
                    "secondary": {"window_minutes": 10080, "used_percent": 61,
                                  "resets_at": (NOW + timedelta(days=4)).timestamp()},
                },
                "content": SECRET,
            }},
        ])
        patches = self._patches()
        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5]:
            report = quota.collect(sources=["claude", "codex", "opencode"],
                                   use_cache=True, now=NOW)
            stdout = io.StringIO()
            with mock.patch("sys.stdout", stdout):
                quota.print_report(report, lang="en")
        text = stdout.getvalue()
        payload = json.dumps(report)
        for private in (SECRET, "/synthetic/private-project", "ses_synthetic"):
            self.assertNotIn(private, text)
            self.assertNotIn(private, payload)
        self.assertIn("Codex · plus", text)
        self.assertIn("Claude (estimate", text)
        self.assertIn("OpenCode: no local quota signal", text)
        self.assertEqual("official", report["codex"]["kind"])
        self.assertEqual("estimate", report["claude"]["kind"])
        self.assertEqual("none", report["opencode"]["kind"])

    def test_second_run_reuses_unchanged_file_cache(self):
        write_lines(self.claude_file, [
            {"timestamp": NOW.isoformat(), "error": "rate_limit",
             "isApiErrorMessage": True, "apiErrorStatus": 429,
             "quotaLimits": {"rateLimitType": "five_hour",
                             "resetsAt": int((NOW + timedelta(hours=1)).timestamp())}},
        ])
        patches = self._patches()
        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5]:
            with mock.patch.object(quota, "_scan_claude_file",
                                   wraps=quota._scan_claude_file) as scanner:
                quota.collect(sources=["claude"], use_cache=True, now=NOW)
                quota.collect(sources=["claude"], use_cache=True, now=NOW)
        self.assertEqual(1, scanner.call_count)
        self.assertTrue((self.cache_root / "quota-v1.json").is_file())

    def test_unchanged_rescan_skips_the_cache_write(self):
        write_lines(self.claude_file, [
            {"timestamp": NOW.isoformat(), "error": "rate_limit",
             "isApiErrorMessage": True, "apiErrorStatus": 429,
             "quotaLimits": {"rateLimitType": "five_hour",
                             "resetsAt": int((NOW + timedelta(hours=1)).timestamp())}},
        ])
        patches = self._patches()
        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5]:
            quota.collect(sources=["claude"], use_cache=True, now=NOW)
            with mock.patch.object(quota, "_save_cache",
                                   wraps=quota._save_cache) as save:
                quota.collect(sources=["claude"], use_cache=True, now=NOW)
            self.assertEqual(0, save.call_count)
            # A changed file must still be parsed and written back.
            write_lines(self.claude_file, [
                {"timestamp": NOW.isoformat(), "error": "rate_limit",
                 "isApiErrorMessage": True, "apiErrorStatus": 429,
                 "quotaLimits": {"rateLimitType": "five_hour",
                                 "resetsAt": int((NOW + timedelta(hours=2)).timestamp())}},
            ])
            # Same size as before: move mtime forward so coarse filesystem
            # clocks (Windows) still see the rewrite as a change.
            stat = os.stat(self.claude_file)
            os.utime(self.claude_file, ns=(stat.st_atime_ns,
                                           stat.st_mtime_ns + 2_000_000_000))
            with mock.patch.object(quota, "_save_cache",
                                   wraps=quota._save_cache) as save:
                quota.collect(sources=["claude"], use_cache=True, now=NOW)
            self.assertEqual(1, save.call_count)

    def test_prefilter_skips_json_loads_for_unrelated_lines(self):
        write_lines(self.claude_file, [
            {"timestamp": NOW.isoformat(), "message": {"content": SECRET}},
            {"timestamp": NOW.isoformat(), "error": "rate_limit",
             "isApiErrorMessage": True, "apiErrorStatus": 429},
        ])
        with mock.patch.object(quota.json, "loads", wraps=json.loads) as loads:
            events = quota._scan_claude_file(str(self.claude_file))
        self.assertEqual(1, loads.call_count)
        self.assertEqual(1, len(events))

    def test_text_and_json_share_the_same_numbers(self):
        snapshots = [
            snapshot(NOW - timedelta(minutes=10), 40, resets=NOW + timedelta(hours=5)),
            snapshot(NOW, 50, resets=NOW + timedelta(hours=5)),
        ]
        report = {
            "generated_at": NOW.isoformat(),
            "timezone": "Asia/Shanghai",
            "sources": ["codex"],
            "unsupported": [],
            "codex": {"selected": True, "kind": "official", "snapshot_count": 2,
                      "files": 1, "plans": quota.summarize_codex(snapshots, NOW)},
            "claude": {"selected": False, "kind": "estimate",
                       "samples": {"count": 0, "median": None, "min": None, "max": None},
                       "current": None, "events": [], "files": 0},
            "opencode": {"selected": False, "kind": "none", "available": False,
                         "reason": "no_official_quota_data"},
            "parsed_files": 1,
        }
        stdout = io.StringIO()
        with mock.patch("sys.stdout", stdout):
            quota.print_report(report, lang="zh")
        text = stdout.getvalue()
        self.assertIn("Codex · plus（官方）", text)
        self.assertIn("50%", text)
        self.assertIn("撞线", text)


class QuotaCliTests(unittest.TestCase):
    def test_quota_accepts_json_and_forwards_sources(self):
        report = {"generated_at": NOW.isoformat(), "timezone": "UTC",
                  "sources": ["codex"], "unsupported": [],
                  "codex": {"selected": True, "kind": "official", "snapshot_count": 0,
                            "files": 0, "plans": []},
                  "claude": {"selected": False, "kind": "estimate",
                             "samples": {"count": 0, "median": None, "min": None, "max": None},
                             "current": None, "events": [], "files": 0},
                  "opencode": {"selected": False, "kind": "none", "available": False,
                               "reason": "no_official_quota_data"},
                  "parsed_files": 0}
        stdout = io.StringIO()
        with mock.patch.object(cli.quota, "collect", return_value=report) as collect, \
                mock.patch("sys.stdout", stdout):
            result = cli.main(["quota", "--json", "--source", "codex"])
        self.assertEqual(0, result)
        collect.assert_called_once_with(sources=["codex"], use_cache=True)
        self.assertEqual([], json.loads(stdout.getvalue())["codex"]["plans"])

    def test_json_is_rejected_outside_quota_and_doctor_models(self):
        with mock.patch("sys.stderr", io.StringIO()):
            with self.assertRaises(SystemExit) as caught:
                cli.main(["day", "--json"])
        self.assertEqual(2, caught.exception.code)


if __name__ == "__main__":
    unittest.main()


class QuotaDashboardBlockTests(unittest.TestCase):
    """The HUD block must reuse quota's math and stay display-only."""

    def setUp(self):
        patcher = mock.patch.object(quota.config, "TZ", TZ)
        patcher.start()
        self.addCleanup(patcher.stop)

    def scan(self, snapshots=(), events=()):
        return {
            "claude_events": list(events),
            "codex_snapshots": list(snapshots),
            "claude_files": 1,
            "codex_files": 1,
            "parsed_files": len(snapshots) + len(events),
        }

    def test_collect_delegates_to_summarize_without_changing_the_report(self):
        scan = self.scan([
            snapshot(NOW - timedelta(minutes=10), 40, resets=NOW + timedelta(hours=5)),
        ])
        records = [claude_record(NOW - timedelta(minutes=30))]
        expected = quota.summarize_sources(["claude", "codex"], scan, records, NOW)
        with mock.patch.object(quota, "scan_rate_limits", return_value=scan), \
                mock.patch.object(quota.readers, "read_all", return_value=records):
            actual = quota.collect(sources=["claude", "codex"], now=NOW)
        self.assertEqual(expected, actual)

    def test_dashboard_snapshot_carries_codex_windows_and_statuses(self):
        snapshots = [
            snapshot(NOW - timedelta(minutes=10), 90,
                     resets=NOW + timedelta(hours=2)),
            snapshot(NOW - timedelta(minutes=5), 96,
                     resets=NOW + timedelta(hours=2)),
            snapshot(NOW - timedelta(minutes=5), 61, minutes=10080,
                     resets=NOW + timedelta(days=4)),
            # Eight days old: stale for a one-glance HUD, never for the CLI.
            snapshot(NOW - timedelta(days=8), 50, minutes=10080,
                     resets=NOW - timedelta(days=1)),
        ]
        block = quota.dashboard_snapshot({"codex"}, self.scan(snapshots), [], NOW)
        self.assertIsNotNone(block)
        self.assertIsNone(block["claude"])
        self.assertEqual(2, len(block["codex"]))
        five = block["codex"][0]
        self.assertEqual("5h", five["window"])
        self.assertEqual("current", five["status"])
        self.assertEqual("hit", five["projection"]["status"])
        self.assertEqual(96.0, five["used_percent"])
        week = block["codex"][1]
        self.assertEqual("week", week["window"])
        self.assertEqual(61.0, week["used_percent"])
        self.assertEqual("insufficient", week["projection"]["status"])

    def test_dashboard_snapshot_expired_and_empty(self):
        expired = snapshot(NOW - timedelta(minutes=10), 80,
                           resets=NOW - timedelta(minutes=1))
        block = quota.dashboard_snapshot({"codex"}, self.scan([expired]), [], NOW)
        row = block["codex"][0]
        self.assertEqual("expired", row["status"])
        self.assertIsNone(row["used_percent"])
        self.assertEqual("expired", row["projection"]["status"])
        self.assertIsNone(quota.dashboard_snapshot(
            {"codex", "claude"}, self.scan(), [], NOW))
        self.assertIsNone(quota.dashboard_snapshot(
            {"opencode"}, self.scan(), [], NOW))

    def test_dashboard_snapshot_has_claude_estimate_and_no_private_fields(self):
        scan = self.scan([], [])
        record = claude_record(NOW - timedelta(minutes=30), total=1234)
        record["cwd"] = "/synthetic/private-project"
        record["session"] = "ses_synthetic_private"
        block = quota.dashboard_snapshot({"claude"}, scan, [record], NOW)
        self.assertIsNotNone(block)
        self.assertEqual([], block["codex"])
        claude = block["claude"]
        self.assertEqual("safe_floor" if claude["basis"] == "safe_floor"
                         else claude["basis"], claude["basis"])
        self.assertIn("projection", claude)
        self.assertIn(claude["projection"]["status"],
                      {"hit", "safe", "flat", "insufficient", "past_floor",
                       "beyond_estimate", "no_estimate"})
        rendered = json.dumps(block, ensure_ascii=False)
        self.assertNotIn("/synthetic/private-project", rendered)
        self.assertNotIn("ses_synthetic_private", rendered)
        self.assertNotIn(SECRET, rendered)


class ClaudeOfficialQuotaTests(unittest.TestCase):
    """Synthetic Claude statusLine rate_limits caching, parsing, expiry, and fallback."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cache_root = Path(self.tmp.name) / "cache"
        self.cache_root.mkdir()
        self.patches = [
            mock.patch.object(quota.config, "TZ", TZ),
            mock.patch.object(config, "CACHE_DIR", str(self.cache_root)),
        ]
        for patcher in self.patches:
            patcher.start()

    def tearDown(self):
        for patcher in reversed(self.patches):
            patcher.stop()
        self.tmp.cleanup()

    def test_statusline_unix_epoch_and_iso_resets_both_parse_and_cache_privately(self):
        import stat
        from tokens_cli import line, live_snapshot

        five_reset = NOW + timedelta(hours=3)
        week_reset = NOW + timedelta(days=5)
        raw_epoch = json.dumps({
            "session_id": "ses_synthetic_secret",
            "transcript_path": "/synthetic/private/transcript.jsonl",
            "cwd": "/synthetic/private/repo",
            "cost": {"total_cost_usd": 1.25},
            "rate_limits": {
                "five_hour": {"used_percentage": 34.5, "resets_at": int(five_reset.timestamp())},
                "seven_day": {"used_percentage": 12.0, "resets_at": week_reset.isoformat()},
            },
            "extra_secret": SECRET,
        })
        parsed = line.parse_stdin_session(raw_epoch)
        self.assertIsNotNone(parsed)
        self.assertIn("rate_limits", parsed)
        self.assertEqual(34.5, parsed["rate_limits"]["five_hour"]["used_percentage"])
        self.assertAlmostEqual(five_reset.timestamp(), parsed["rate_limits"]["five_hour"]["resets_at"])
        self.assertEqual(12.0, parsed["rate_limits"]["seven_day"]["used_percentage"])
        self.assertAlmostEqual(week_reset.timestamp(), parsed["rate_limits"]["seven_day"]["resets_at"])

        sampled = (NOW - timedelta(minutes=5)).timestamp()
        saved = line.save_claude_quota_cache(parsed["rate_limits"], observed_at=sampled)
        self.assertTrue(saved)

        cache_file = self.cache_root / line.CLAUDE_QUOTA_CACHE_NAME
        self.assertTrue(cache_file.is_file())
        if os.name == "posix":
            self.assertEqual(0o600, stat.S_IMODE(cache_file.stat().st_mode))
        raw_cached = cache_file.read_text(encoding="utf-8")
        for private in ("ses_synthetic_secret", "/synthetic/private", SECRET, "transcript.jsonl"):
            self.assertNotIn(private, raw_cached)

        loaded = quota.load_claude_official_cache()
        self.assertIsNotNone(loaded)
        direct = [{"at": (NOW - timedelta(minutes=20)).timestamp(), "total": 500}]
        summary = quota.summarize_claude([], direct, NOW, official_cache=loaded)
        self.assertEqual("official", summary["kind"])
        self.assertEqual(2, len(summary["windows"]))
        w5, w7 = summary["windows"]
        self.assertEqual("5h", w5["window"])
        self.assertEqual("current", w5["status"])
        self.assertEqual(34.5, w5["used_percent"])
        self.assertTrue(w5["resets_at"].startswith("2026-11-10T21:00"))
        self.assertTrue(w5["observed_at"].startswith("2026-11-10T17:55"))
        self.assertEqual("week", w7["window"])
        self.assertEqual("current", w7["status"])
        self.assertEqual(12.0, w7["used_percent"])

        # Dashboard snapshot uses official 5h window and passes live_snapshot whitelist.
        scan = {
            "claude_events": [],
            "claude_official": loaded,
            "codex_snapshots": [],
            "opencode_events": [],
            "antigravity": None,
            "claude_files": 0,
            "codex_files": 0,
            "parsed_files": 0,
        }
        block = quota.dashboard_snapshot({"claude"}, scan, [], NOW)
        self.assertIsNotNone(block)
        self.assertEqual("official", block["claude"]["basis"])
        self.assertEqual(34.5, block["claude"]["used_percent"])
        self.assertEqual("current", block["claude"]["status"])
        self.assertEqual(2, len(block["entries"]))
        live_snapshot._quota_shape(block, ["claude"], {"name": "Asia/Shanghai"})

    def test_statusline_iso_z_resets_and_missing_fields_are_handled(self):
        from tokens_cli import line

        # Missing seven_day, missing resets_at on five_hour, plus invalid types.
        raw = json.dumps({
            "rate_limits": {
                "five_hour": {"used_percentage": 48},
                "seven_day": {"used_percentage": True, "resets_at": "not-a-date"},
            }
        })
        parsed = line.parse_stdin_session(raw)
        self.assertIsNotNone(parsed)
        self.assertEqual({"five_hour"}, set(parsed["rate_limits"]))
        self.assertEqual(48.0, parsed["rate_limits"]["five_hour"]["used_percentage"])
        self.assertIsNone(parsed["rate_limits"]["five_hour"]["resets_at"])

        # ISO string with Z suffix.
        raw_z = json.dumps({
            "rate_limits": {
                "five_hour": {"used_percentage": 20.0, "resets_at": "2026-11-10T13:00:00Z"},
            }
        })
        parsed_z = line.parse_stdin_session(raw_z)
        self.assertAlmostEqual(
            datetime(2026, 11, 10, 21, 0, tzinfo=TZ).timestamp(),
            parsed_z["rate_limits"]["five_hour"]["resets_at"],
        )

        # Invalid percentages (negative, string, bool, null) produce no rate_limits.
        for bad in (-1, "50", False, None, float("nan")):
            if isinstance(bad, float):
                # json.dumps(NaN) isn't standard JSON; test _parse_rate_limits directly.
                self.assertIsNone(line._parse_rate_limits({"five_hour": {"used_percentage": bad}}))
            else:
                res = line.parse_stdin_session(json.dumps({"rate_limits": {"five_hour": {"used_percentage": bad}}}))
                self.assertIsNone(res)

    def test_api_key_user_without_rate_limits_does_not_write_cache_and_falls_back(self):
        from tokens_cli import line

        for payload in (
            {"session_id": "ses-api-1", "cost": {"total_cost_usd": 0.42}},
            {"session_id": "ses-api-2", "rate_limits": None},
            {"session_id": "ses-api-3", "rate_limits": {}},
        ):
            parsed = line.parse_stdin_session(json.dumps(payload))
            self.assertIsNotNone(parsed)
            self.assertNotIn("rate_limits", parsed)

        self.assertFalse(line.save_claude_quota_cache(None))
        self.assertFalse(line.save_claude_quota_cache({}))
        self.assertFalse((self.cache_root / line.CLAUDE_QUOTA_CACHE_NAME).exists())

        direct = [{"at": (NOW - timedelta(hours=1)).timestamp(), "total": 500}]
        summary = quota.summarize_claude([], direct, NOW, official_cache=quota.load_claude_official_cache())
        self.assertEqual("estimate", summary["kind"])
        self.assertEqual([], summary["windows"])

        report = quota.summarize_sources(["claude"], {"claude_events": [], "claude_official": None},
                                         [claude_record(NOW - timedelta(hours=1), total=500)], NOW)
        for lang, marker in (("en", "estimate"), ("zh", "估算")):
            stdout = io.StringIO()
            with mock.patch("sys.stdout", stdout):
                quota.print_report(report, lang=lang)
            text = stdout.getvalue()
            self.assertIn(marker, text)
            self.assertIn("tokens line --stdin-session", text)

    def test_expired_official_cache_past_reset_and_stale_age(self):
        from tokens_cli import line

        # 1. five_hour past reset, seven_day still current.
        line.save_claude_quota_cache(
            {
                "five_hour": {"used_percentage": 88.0, "resets_at": (NOW - timedelta(minutes=1)).timestamp()},
                "seven_day": {"used_percentage": 25.0, "resets_at": (NOW + timedelta(days=3)).timestamp()},
            },
            observed_at=(NOW - timedelta(minutes=30)).timestamp(),
        )
        loaded = quota.load_claude_official_cache()
        summary = quota.summarize_claude([], [], NOW, official_cache=loaded)
        self.assertEqual("official", summary["kind"])
        w5, w7 = summary["windows"]
        self.assertEqual("expired", w5["status"])
        self.assertEqual("past_reset", w5["expired_reason"])
        self.assertIsNone(w5["used_percent"])
        self.assertEqual("current", w7["status"])
        self.assertEqual(25.0, w7["used_percent"])

        # 2. Missing resets_at, but observed_at is older than 5h -> expired as stale.
        line.save_claude_quota_cache(
            {"five_hour": {"used_percentage": 55.0, "resets_at": None}},
            observed_at=(NOW - timedelta(hours=5, minutes=1)).timestamp(),
        )
        stale_summary = quota.summarize_claude([], [], NOW, official_cache=quota.load_claude_official_cache())
        w_stale = stale_summary["windows"][0]
        self.assertEqual("expired", w_stale["status"])
        self.assertEqual("stale", w_stale["expired_reason"])
        self.assertIsNone(w_stale["used_percent"])

        report = quota.summarize_sources(["claude"], {"claude_events": [], "claude_official": quota.load_claude_official_cache()}, [], NOW)
        for lang, marker in (("en", "expired"), ("zh", "已过期")):
            stdout = io.StringIO()
            with mock.patch("sys.stdout", stdout):
                quota.print_report(report, lang=lang)
            self.assertIn(marker, stdout.getvalue())

    def test_malformed_and_out_of_range_rate_limits_never_write_dirty_cache(self):
        from tokens_cli import line

        cache_file = self.cache_root / line.CLAUDE_QUOTA_CACHE_NAME
        bad_inputs = [
            "{not-json",
            "[]",
            json.dumps({"rate_limits": "bad"}),
            json.dumps({"rate_limits": {"five_hour": "bad"}}),
            json.dumps({"rate_limits": {"five_hour": {"used_percentage": 100.1}}}),
            json.dumps({"rate_limits": {"five_hour": {"used_percentage": 50, "resets_at": "not-a-date"}}}),
            json.dumps({"rate_limits": {"five_hour": {"used_percentage": 50, "resets_at": True}}}),
            json.dumps({"rate_limits": {"five_hour": {"used_percentage": 50, "resets_at": -10}}}),
            json.dumps({"rate_limits": {"five_hour": {"used_percentage": 50, "resets_at": "1960-01-01T00:00:00Z"}}}),
        ]
        for raw in bad_inputs:
            parsed = line.parse_stdin_session(raw)
            if isinstance(parsed, dict) and parsed.get("rate_limits"):
                self.fail(f"expected malformed rate_limits to be rejected: {raw}")
            self.assertFalse(cache_file.exists())

        # Direct call with malformed resets_at or >100% also refuses to write.
        self.assertFalse(line.save_claude_quota_cache({"five_hour": {"used_percentage": 150}}))
        self.assertFalse(line.save_claude_quota_cache({"five_hour": {"used_percentage": 50, "resets_at": "bad"}}))
        self.assertFalse(cache_file.exists())

        # Undated corrupt cache file on disk (no resets_at and no observed_at) is rejected.
        cache_file.write_text(json.dumps({
            "v": 1,
            "windows": {"five_hour": {"used_percentage": 20.0}},
        }), encoding="utf-8")
        self.assertIsNone(quota.load_claude_official_cache())

        # Undated in-memory official_cache is treated as expired, never permanently current.
        undated = quota.summarize_claude_official(
            {"windows": {"five_hour": {"used_percentage": 20.0}}},
            NOW,
        )
        self.assertEqual(1, len(undated))
        self.assertEqual("expired", undated[0]["status"])
        self.assertIsNone(undated[0]["used_percent"])

    def test_expiry_across_dst_transitions_and_seven_day_staleness(self):
        from tokens_cli import line

        ny = ZoneInfo("America/New_York")
        with mock.patch.object(quota.config, "TZ", ny):
            # Spring-forward DST: 2026-03-08 02:00 EST jumps to 03:00 EDT.
            # Sampled at 00:30 EST (UTC 05:30). 5 physical hours later is 06:30 EDT (UTC 10:30).
            sampled_spring = datetime(2026, 3, 8, 0, 30, tzinfo=ny)
            reset_spring = datetime(2026, 3, 8, 6, 30, tzinfo=ny)
            self.assertEqual(5 * 3600, int(reset_spring.timestamp() - sampled_spring.timestamp()))
            line.save_claude_quota_cache(
                {"five_hour": {"used_percentage": 40.0, "resets_at": reset_spring.isoformat()}},
                observed_at=sampled_spring.timestamp(),
            )
            loaded = quota.load_claude_official_cache()
            # 1 second before reset (06:29:59 EDT): still current.
            before = quota.summarize_claude_official(loaded, reset_spring - timedelta(seconds=1))
            self.assertEqual("current", before[0]["status"])
            self.assertEqual(40.0, before[0]["used_percent"])
            # Exactly at reset (06:30:00 EDT): expired.
            at_reset = quota.summarize_claude_official(loaded, reset_spring)
            self.assertEqual("expired", at_reset[0]["status"])
            self.assertEqual("past_reset", at_reset[0]["expired_reason"])
            self.assertIsNone(at_reset[0]["used_percent"])

            # Fall-back DST: 2026-11-01 02:00 EDT falls back to 01:00 EST (25-hour day).
            # Sampled at 00:30 EDT (UTC 04:30) with no resets_at: 5 physical hours later is 04:30 EST (UTC 09:30).
            sampled_fall = datetime(2026, 11, 1, 0, 30, tzinfo=ny)
            line.save_claude_quota_cache(
                {
                    "five_hour": {"used_percentage": 30.0, "resets_at": None},
                    "seven_day": {"used_percentage": 15.0, "resets_at": None},
                },
                observed_at=sampled_fall.timestamp(),
            )
            loaded_fall = quota.load_claude_official_cache()
            # 4h59m elapsed (04:29 EST): five_hour still current despite wall-clock 00:30->04:29.
            at_4h59 = datetime(2026, 11, 1, 4, 29, tzinfo=ny)
            res_4h59 = quota.summarize_claude_official(loaded_fall, at_4h59)
            self.assertEqual("current", res_4h59[0]["status"])
            # 5h01m elapsed (04:31 EST): five_hour stale expired, seven_day still current.
            at_5h01 = datetime(2026, 11, 1, 4, 31, tzinfo=ny)
            res_5h01 = quota.summarize_claude_official(loaded_fall, at_5h01)
            self.assertEqual("expired", res_5h01[0]["status"])
            self.assertEqual("stale", res_5h01[0]["expired_reason"])
            self.assertIsNone(res_5h01[0]["used_percent"])
            self.assertEqual("current", res_5h01[1]["status"])
            self.assertEqual(15.0, res_5h01[1]["used_percent"])
            # 7 days + 1 second physical elapsed: seven_day also stale expired.
            at_7d01 = datetime.fromtimestamp(sampled_fall.timestamp() + 7 * 86400 + 1, ny)
            res_7d01 = quota.summarize_claude_official(loaded_fall, at_7d01)
            self.assertEqual("expired", res_7d01[1]["status"])
            self.assertEqual("stale", res_7d01[1]["expired_reason"])
            self.assertIsNone(res_7d01[1]["used_percent"])


class AntigravityQuotaTests(unittest.TestCase):
    """Mocked tests for optional `agy usage` CLI integration (never calls real agy)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cache_root = Path(self.tmp.name) / "cache"
        self.cache_root.mkdir()
        self.patches = [
            mock.patch.object(quota.config, "TZ", TZ),
            mock.patch.object(config, "CACHE_DIR", str(self.cache_root)),
            mock.patch.dict(os.environ, {quota.DISABLE_CLI_ENV: ""}),
        ]
        for patcher in self.patches:
            patcher.start()

    def tearDown(self):
        for patcher in reversed(self.patches):
            patcher.stop()
        self.tmp.cleanup()

    def test_agy_json_parsing_timeout_budget_and_five_minute_cache(self):
        import stat
        import subprocess

        sample_json = json.dumps({
            "groups": [
                {
                    "displayName": "Gemini Models",
                    "buckets": [
                        {
                            "bucketId": "gemini-5h",
                            "displayName": "Five Hour Limit",
                            "window": "5h",
                            "resetTime": (NOW + timedelta(hours=2)).isoformat(),
                            "remainingFraction": 0.72,
                        },
                        {
                            "bucketId": "gemini-weekly",
                            "displayName": "Weekly Limit",
                            "window": "weekly",
                            "resetTime": (NOW - timedelta(minutes=5)).isoformat(),
                            "remainingFraction": 0.40,
                        },
                    ],
                }
            ]
        })
        completed = subprocess.CompletedProcess(
            args=["/synthetic/bin/agy", "usage", "--json"],
            returncode=0, stdout=sample_json, stderr="",
        )
        with mock.patch.object(quota.shutil, "which", return_value="/synthetic/bin/agy"), \
                mock.patch.object(quota.subprocess, "run", return_value=completed) as run_mock:
            first = quota.collect_antigravity_quota(NOW, use_cache=True)
            second = quota.collect_antigravity_quota(NOW + timedelta(minutes=2), use_cache=True)
            expired_cache = quota.collect_antigravity_quota(NOW + timedelta(minutes=6), use_cache=True)

        self.assertEqual(2, run_mock.call_count)
        for call in run_mock.call_args_list:
            self.assertLessEqual(call.kwargs["timeout"], 3.0)
        self.assertEqual("official", first["kind"])
        self.assertFalse(first["cached"])
        self.assertEqual(2, len(first["windows"]))
        self.assertEqual("Gemini Models", first["windows"][0]["group"])
        self.assertEqual("5h", first["windows"][0]["window"])
        self.assertEqual(28.0, first["windows"][0]["used_percent"])
        self.assertEqual("expired", first["windows"][1]["status"])
        self.assertIsNone(first["windows"][1]["used_percent"])

        self.assertTrue(second["cached"])
        self.assertFalse(expired_cache["cached"])
        cache_file = self.cache_root / quota.ANTIGRAVITY_CACHE_NAME
        self.assertTrue(cache_file.is_file())
        if os.name == "posix":
            self.assertEqual(0o600, stat.S_IMODE(cache_file.stat().st_mode))

    def test_agy_text_fallback_when_json_flag_rejected(self):
        import subprocess

        bad_flag = subprocess.CompletedProcess(
            args=["/synthetic/bin/agy", "usage", "--json"],
            returncode=2, stdout="", stderr="unknown flag: --json",
        )
        plain = subprocess.CompletedProcess(
            args=["/synthetic/bin/agy", "usage"],
            returncode=0,
            stdout=(
                "Gemini Models\n"
                "  Five Hour Limit: 80% remaining  reset 2026-11-10T20:00:00+08:00\n"
                "  Weekly Limit: 15% used  reset 2026-11-17T08:00:00+08:00\n"
            ),
            stderr="",
        )
        with mock.patch.object(quota.shutil, "which", return_value="/synthetic/bin/agy"), \
                mock.patch.object(quota.subprocess, "run", side_effect=[bad_flag, plain]):
            res = quota.collect_antigravity_quota(NOW, use_cache=False)
        self.assertEqual("official", res["kind"])
        self.assertEqual(2, len(res["windows"]))
        self.assertEqual(20.0, res["windows"][0]["used_percent"])
        self.assertEqual("5h", res["windows"][0]["window"])
        self.assertEqual(15.0, res["windows"][1]["used_percent"])
        self.assertEqual("week", res["windows"][1]["window"])

    def test_agy_missing_disabled_and_timeout_skip_cleanly(self):
        import subprocess

        # 1. Missing from PATH
        with mock.patch.object(quota.shutil, "which", return_value=None), \
                mock.patch.object(quota.subprocess, "run", side_effect=AssertionError("must not run")):
            missing = quota.collect_antigravity_quota(NOW, use_cache=False)
        self.assertEqual("none", missing["kind"])
        self.assertEqual("agy_cli_not_found", missing["reason"])

        # 2. Disabled via env var
        with mock.patch.dict(os.environ, {quota.DISABLE_CLI_ENV: "1"}), \
                mock.patch.object(quota.shutil, "which", side_effect=AssertionError("must not search")), \
                mock.patch.object(quota.subprocess, "run", side_effect=AssertionError("must not run")):
            disabled = quota.collect_antigravity_quota(NOW, use_cache=False)
        self.assertEqual("none", disabled["kind"])
        self.assertEqual("external_cli_disabled", disabled["reason"])

        # 3. Timeout
        with mock.patch.object(quota.shutil, "which", return_value="/synthetic/bin/agy"), \
                mock.patch.object(quota.subprocess, "run",
                                  side_effect=subprocess.TimeoutExpired(["agy"], 3.0)):
            timed_out = quota.collect_antigravity_quota(NOW, use_cache=False)
        self.assertEqual("none", timed_out["kind"])
        self.assertEqual("agy_cli_timeout", timed_out["reason"])

        # 4. Non-zero exit code with "%" in stdout must never be parsed as official quota.
        err_proc = subprocess.CompletedProcess(
            args=["/synthetic/bin/agy", "usage", "--json"],
            returncode=1, stdout="Error: auth 100% failed", stderr="not logged in",
        )
        with mock.patch.object(quota.shutil, "which", return_value="/synthetic/bin/agy"), \
                mock.patch.object(quota.subprocess, "run", return_value=err_proc):
            failed = quota.collect_antigravity_quota(NOW, use_cache=False)
        self.assertEqual("none", failed["kind"])
        self.assertEqual("agy_cli_unavailable", failed["reason"])

        # 5. Corrupt cached antigravity windows (bool window_minutes / >100%) are filtered.
        cache_file = self.cache_root / quota.ANTIGRAVITY_CACHE_NAME
        cache_file.write_text(json.dumps({
            "v": 1,
            "observed_at": NOW.timestamp() - 10,
            "windows": [
                {"group": "Bad", "window": "5h", "window_minutes": True, "used_percent": 150, "resets_at": None},
                {"group": "Good", "window": "5h", "window_minutes": True, "used_percent": 25,
                 "resets_at": (NOW + timedelta(hours=1)).timestamp()},
            ],
        }), encoding="utf-8")
        cached = quota._load_antigravity_cache(NOW)
        self.assertIsNotNone(cached)
        self.assertEqual(1, len(cached["windows"]))
        self.assertEqual("Good", cached["windows"][0]["group"])
        self.assertIsNone(cached["windows"][0]["window_minutes"])


class OpenCodeQuotaTests(unittest.TestCase):
    """Synthetic SQLite tests for OpenCode local limit-hit event detection."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "opencode.db"
        self.patches = [
            mock.patch.object(quota.config, "TZ", TZ),
            mock.patch.object(config, "OPENCODE_DB", str(self.db_path)),
            mock.patch.object(config, "CACHE_DIR", str(Path(self.tmp.name) / "cache")),
        ]
        for patcher in self.patches:
            patcher.start()

    def tearDown(self):
        for patcher in reversed(self.patches):
            patcher.stop()
        self.tmp.cleanup()

    def test_opencode_v2_db_detects_limit_events_dedupes_and_stays_private(self):
        import sqlite3

        con = sqlite3.connect(str(self.db_path))
        con.execute("CREATE TABLE session_message (id TEXT PRIMARY KEY, time_created INTEGER, data TEXT)")
        t1 = int((NOW - timedelta(minutes=20)).timestamp() * 1000)
        t2 = t1 + 500  # sibling retry within 60s without model metadata
        rows = [
            ("m1", t1, json.dumps({
                "model": {"id": "glm-5.3", "providerID": "opencode-go"},
                "error": {
                    "type": "provider.go-limit",
                    "status": 429,
                    "retryAfterMs": 3600 * 1000,
                    "message": f"limit reached {SECRET}",
                    "response": {"body": SECRET},
                },
                "text": SECRET,
            })),
            ("m2", t2, json.dumps({
                "error": {
                    "type": "provider.go-limit",
                    "status": 429,
                    "retryAfterMs": 3599 * 1000,
                    "message": SECRET,
                },
            })),
            ("m3", t1 - 5000, json.dumps({
                "error": {"type": "provider.transport", "status": 500, "message": SECRET},
            })),
        ]
        con.executemany("INSERT INTO session_message VALUES (?, ?, ?)", rows)
        con.commit()
        con.close()

        report = quota.collect(sources=["opencode"], use_cache=True, now=NOW)
        oc = report["opencode"]
        self.assertEqual("event", oc["kind"])
        self.assertTrue(oc["available"])
        self.assertEqual(1, len(oc["events"]))
        ev = oc["events"][0]
        self.assertEqual("opencode-go", ev["provider"])
        self.assertEqual("provider.go-limit", ev["type"])
        self.assertIsNotNone(ev["resets_at"])
        self.assertNotIn(SECRET, json.dumps(report))

        stdout = io.StringIO()
        with mock.patch("sys.stdout", stdout):
            quota.print_report(report, lang="zh")
        text = stdout.getvalue()
        self.assertIn("撞限事件", text)
        self.assertIn("opencode-go", text)
        self.assertNotIn(SECRET, text)

    def test_opencode_empty_db_reports_no_local_signal(self):
        import sqlite3

        con = sqlite3.connect(str(self.db_path))
        con.execute("CREATE TABLE session_message (id TEXT PRIMARY KEY, time_created INTEGER, data TEXT)")
        con.commit()
        con.close()

        report = quota.collect(sources=["opencode"], use_cache=True, now=NOW)
        self.assertEqual("none", report["opencode"]["kind"])
        self.assertFalse(report["opencode"]["available"])
        self.assertEqual("provider_dependent_no_local_quota", report["opencode"]["reason"])

    def test_opencode_distinct_providers_within_60s_do_not_merge(self):
        t = (NOW - timedelta(minutes=10)).timestamp()
        deduped = quota._dedupe_opencode_events([
            {"at": t, "type": "rate_limit", "provider": "deepseek", "resets_at": None},
            {"at": t + 10, "type": "rate_limit", "provider": "glm", "resets_at": None},
        ])
        self.assertEqual(2, len(deduped))
        self.assertEqual(["deepseek", "glm"], [ev["provider"] for ev in deduped])


class GeminiAndUnifiedQuotaTests(unittest.TestCase):
    """Gemini no-signal reporting and unified 6-column en/zh output."""

    def setUp(self):
        self.patcher = mock.patch.object(quota.config, "TZ", TZ)
        self.patcher.start()

    def tearDown(self):
        self.patcher.stop()

    def test_gemini_and_unified_entries_output_in_en_and_zh(self):
        scan = {
            "claude_events": [],
            "claude_official": {
                "observed_at": (NOW - timedelta(minutes=10)).timestamp(),
                "windows": {
                    "five_hour": {
                        "used_percentage": 41.0,
                        "resets_at": (NOW + timedelta(hours=2)).timestamp(),
                        "observed_at": (NOW - timedelta(minutes=10)).timestamp(),
                    },
                },
            },
            "codex_snapshots": [
                snapshot(NOW - timedelta(minutes=5), 50, minutes=300, resets=NOW + timedelta(hours=3)),
            ],
            "opencode_events": [],
            "antigravity": {
                "kind": "none",
                "available": False,
                "reason": "agy_cli_not_found",
                "windows": [],
                "observed_at": None,
                "cached": False,
            },
            "claude_files": 0,
            "codex_files": 1,
            "parsed_files": 1,
        }
        report = quota.summarize_sources(
            ["claude", "codex", "antigravity", "gemini", "opencode"],
            scan, [], NOW,
        )
        self.assertEqual("none", report["gemini"]["kind"])
        self.assertEqual("no_local_quota_signal", report["gemini"]["reason"])
        self.assertEqual(["claude", "codex", "antigravity", "gemini", "opencode"],
                         [row["source"] for row in report["entries"]])

        for lang, expected_tokens in (
            ("en", ("Source | Window | Used % | Resets | Signal | Sampled",
                    "Claude Code", "41%", "official", "Gemini CLI: no local quota signal",
                    "Antigravity: no local quota signal")),
            ("zh", ("来源 | 窗口 | 已用 % | 重置时间 | 数据来源 | 采样时间",
                    "Claude Code", "41%", "官方", "Gemini CLI：该工具没有本地额度信号",
                    "Antigravity：该工具没有本地额度信号")),
        ):
            stdout = io.StringIO()
            with mock.patch("sys.stdout", stdout):
                quota.print_report(report, lang=lang)
            text = stdout.getvalue()
            for token in expected_tokens:
                self.assertIn(token, text)


class QuotaBurnPaceTests(unittest.TestCase):
    """Deterministic pace, projection, ETA, cp1252, and backward-compat tests."""

    def setUp(self):
        patcher = mock.patch.object(quota.config, "TZ", TZ)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_five_hour_warn_critical_and_ok_pace(self):
        window_seconds = 5 * 3600

        # 2h elapsed (40%), 56% used -> pace 1.4x, projected 140%, ETA 94m -> warn.
        resets_2h = NOW + timedelta(hours=3)
        warn = quota.compute_window_pace(56.0, resets_2h, window_seconds, NOW)
        self.assertIsNotNone(warn)
        self.assertEqual(40.0, warn["elapsed_pct"])
        self.assertEqual(1.4, warn["pace_ratio"])
        self.assertEqual(140.0, warn["projected_utilization_pct"])
        self.assertEqual(94, warn["eta_to_limit_minutes"])
        self.assertEqual("warn", warn["status_level"])

        # 2h elapsed (40%), 70% used -> pace 1.75x, projected 175%, ETA 51m -> critical.
        crit = quota.compute_window_pace(70.0, resets_2h, window_seconds, NOW)
        self.assertEqual(1.75, crit["pace_ratio"])
        self.assertEqual(175.0, crit["projected_utilization_pct"])
        self.assertEqual(51, crit["eta_to_limit_minutes"])
        self.assertEqual("critical", crit["status_level"])

        # 2.5h elapsed (50%), 29% used -> pace 0.58x, projected 58%, no ETA -> ok.
        resets_2h30 = NOW + timedelta(hours=2, minutes=30)
        ok = quota.compute_window_pace(29.0, resets_2h30, window_seconds, NOW)
        self.assertEqual(50.0, ok["elapsed_pct"])
        self.assertEqual(0.58, ok["pace_ratio"])
        self.assertEqual(58.0, ok["projected_utilization_pct"])
        self.assertIsNone(ok["eta_to_limit_minutes"])
        self.assertEqual("ok", ok["status_level"])

        # 4h elapsed (80%), 76% used -> projected 95% (<100), but used >= 75 -> warn.
        resets_1h = NOW + timedelta(hours=1)
        high_used = quota.compute_window_pace(76.0, resets_1h, window_seconds, NOW)
        self.assertIsNone(high_used["eta_to_limit_minutes"])
        self.assertEqual("warn", high_used["status_level"])

        # 4.5h elapsed (90%), 91% used -> used >= 90 -> critical even with ETA > 0.
        resets_30m = NOW + timedelta(minutes=30)
        very_high = quota.compute_window_pace(91.0, resets_30m, window_seconds, NOW)
        self.assertEqual("critical", very_high["status_level"])

        # Exact 1.0x pace at 50% elapsed -> projected 100.0%, warn.
        exact = quota.compute_window_pace(50.0, resets_2h30, window_seconds, NOW)
        self.assertEqual(1.0, exact["pace_ratio"])
        self.assertEqual(100.0, exact["projected_utilization_pct"])
        self.assertEqual("warn", exact["status_level"])

    def test_seven_day_window_pace_and_eta_formatting(self):
        window_seconds = 7 * 86400
        # 2d elapsed, 5d remaining, 50% used -> pace 1.75x, ETA = 2d (2880m).
        resets = NOW + timedelta(days=5)
        pace = quota.compute_window_pace(50.0, resets, window_seconds, NOW)
        self.assertIsNotNone(pace)
        self.assertAlmostEqual(28.6, pace["elapsed_pct"], places=1)
        self.assertEqual(1.75, pace["pace_ratio"])
        self.assertEqual(175.0, pace["projected_utilization_pct"])
        self.assertEqual(2880, pace["eta_to_limit_minutes"])
        self.assertEqual("warn", pace["status_level"])

        en_hint = quota._pace_hint(pace, quota._TEXT["en"], "en")
        zh_hint = quota._pace_hint(pace, quota._TEXT["zh"], "zh")
        self.assertEqual("pace 1.75x \u00b7 est. full in 2d", en_hint)
        self.assertEqual("节奏 1.75x \u00b7 预计 2 天后触顶", zh_hint)
        en_hint.encode("cp1252")

    def test_early_window_below_five_percent_suppresses_noise(self):
        window_seconds = 5 * 3600
        # 4m elapsed (1.3% < 5%), 15% used -> suppress pace_ratio/projected/ETA.
        resets = NOW + timedelta(seconds=window_seconds - 4 * 60)
        pace = quota.compute_window_pace(15.0, resets, window_seconds, NOW)
        self.assertIsNotNone(pace)
        self.assertEqual(1.3, pace["elapsed_pct"])
        self.assertIsNone(pace["pace_ratio"])
        self.assertIsNone(pace["projected_utilization_pct"])
        self.assertIsNone(pace["eta_to_limit_minutes"])
        self.assertEqual("ok", pace["status_level"])
        self.assertEqual("", quota._pace_hint(pace, quota._TEXT["en"], "en"))
        self.assertEqual("", quota._pace_hint(pace, quota._TEXT["zh"], "zh"))

        # High usage right after reset still reports critical / warn status_level.
        crit_early = quota.compute_window_pace(92.0, resets, window_seconds, NOW)
        self.assertIsNone(crit_early["pace_ratio"])
        self.assertEqual("critical", crit_early["status_level"])

        # Clock skew: resets_at further than window_seconds away clamps elapsed_pct to 0.0.
        skew = quota.compute_window_pace(10.0, NOW + timedelta(hours=6), window_seconds, NOW)
        self.assertEqual(0.0, skew["elapsed_pct"])
        self.assertIsNone(skew["pace_ratio"])
        self.assertIsNone(skew["projected_utilization_pct"])
        self.assertIsNone(skew["eta_to_limit_minutes"])

    def test_exhausted_and_zero_utilization_boundaries(self):
        window_seconds = 5 * 3600
        # 5% elapsed, 100% used -> projected capped at 999.9 (finite), exhausted, no ETA.
        resets_5pct = NOW + timedelta(seconds=window_seconds * 0.95)
        exh = quota.compute_window_pace(100.0, resets_5pct, window_seconds, NOW)
        self.assertEqual("exhausted", exh["status_level"])
        self.assertIsNone(exh["eta_to_limit_minutes"])
        self.assertEqual(999.9, exh["projected_utilization_pct"])
        self.assertEqual("", quota._pace_hint(exh, quota._TEXT["en"], "en"))

        # Over-100% utilization also yields exhausted and no ETA.
        over = quota.compute_window_pace(108.5, NOW + timedelta(hours=2), window_seconds, NOW)
        self.assertEqual("exhausted", over["status_level"])
        self.assertIsNone(over["eta_to_limit_minutes"])

        # 0% used at 50% elapsed -> pace_ratio None, projected 0.0, ok headroom.
        zero = quota.compute_window_pace(0.0, NOW + timedelta(hours=2, minutes=30), window_seconds, NOW)
        self.assertIsNone(zero["pace_ratio"])
        self.assertEqual(0.0, zero["projected_utilization_pct"])
        self.assertIsNone(zero["eta_to_limit_minutes"])
        self.assertEqual("ok", zero["status_level"])
        self.assertEqual("on pace \u00b7 ~100% headroom", quota._pace_hint(zero, quota._TEXT["en"], "en"))

        # JSON output never contains NaN or Infinity.
        serialized = json.dumps([exh, over, zero], allow_nan=False)
        self.assertNotIn("NaN", serialized)
        self.assertNotIn("Infinity", serialized)

    def test_missing_invalid_and_past_reset_return_none(self):
        resets = NOW + timedelta(hours=2)
        window_seconds = 5 * 3600
        bad_cases = [
            (None, resets, window_seconds, NOW),
            (-5.0, resets, window_seconds, NOW),
            (True, resets, window_seconds, NOW),
            (float("nan"), resets, window_seconds, NOW),
            (float("inf"), resets, window_seconds, NOW),
            (40.0, None, window_seconds, NOW),
            (40.0, "not-a-timestamp", window_seconds, NOW),
            (40.0, NOW, window_seconds, NOW),
            (40.0, NOW - timedelta(seconds=1), window_seconds, NOW),
            (40.0, resets, None, NOW),
            (40.0, resets, 0, NOW),
            (40.0, resets, -3600, NOW),
            (40.0, resets, True, NOW),
            (40.0, resets, window_seconds, None),
        ]
        for args in bad_cases:
            with self.subTest(args=args):
                self.assertIsNone(quota.compute_window_pace(*args))

        # ISO string with Z suffix and epoch now are both accepted.
        resets_utc = datetime(2026, 11, 10, 13, 0, tzinfo=ZoneInfo("UTC"))
        iso_res = quota.compute_window_pace(
            56.0, resets_utc.isoformat().replace("+00:00", "Z"), window_seconds, NOW.timestamp()
        )
        self.assertIsNotNone(iso_res)
        self.assertEqual(40.0, iso_res["elapsed_pct"])
        self.assertEqual(1.4, iso_res["pace_ratio"])

    def test_report_entries_text_cp1252_and_dashboard_snapshot_compatibility(self):
        from tokens_cli import live_snapshot

        scan = {
            "claude_events": [],
            "claude_official": {
                "observed_at": (NOW - timedelta(minutes=5)).timestamp(),
                "windows": {
                    "five_hour": {
                        "used_percentage": 56.0,
                        "resets_at": (NOW + timedelta(hours=3)).timestamp(),
                        "observed_at": (NOW - timedelta(minutes=5)).timestamp(),
                    },
                    "seven_day": {
                        "used_percentage": 20.0,
                        "resets_at": (NOW + timedelta(days=3, hours=12)).timestamp(),
                        "observed_at": (NOW - timedelta(minutes=5)).timestamp(),
                    },
                },
            },
            "codex_snapshots": [
                snapshot(NOW - timedelta(minutes=10), 62.0, minutes=300, resets=NOW + timedelta(hours=3)),
                snapshot(NOW, 70.0, minutes=300, resets=NOW + timedelta(hours=3)),
            ],
            "opencode_events": [],
            "antigravity": {
                "kind": "official",
                "available": True,
                "reason": None,
                "observed_at": NOW.isoformat(),
                "cached": False,
                "windows": [
                    {
                        "group": "Gemini",
                        "window": "5h",
                        "window_minutes": 300,
                        "status": "current",
                        "used_percent": 29.0,
                        "resets_at": (NOW + timedelta(hours=2, minutes=30)).isoformat(),
                        "observed_at": NOW.isoformat(),
                        "signal": "official",
                    },
                    {
                        "group": "Unknown",
                        "window": None,
                        "window_minutes": None,
                        "status": "current",
                        "used_percent": 40.0,
                        "resets_at": (NOW + timedelta(hours=2)).isoformat(),
                        "observed_at": NOW.isoformat(),
                        "signal": "official",
                    },
                ],
            },
            "claude_files": 0,
            "codex_files": 1,
            "parsed_files": 1,
        }
        report = quota.summarize_sources(["claude", "codex", "antigravity"], scan, [], NOW)
        # Strict JSON without NaN/Infinity.
        raw_json = json.dumps(report, allow_nan=False)
        parsed = json.loads(raw_json)
        self.assertEqual(1.4, parsed["claude"]["windows"][0]["pace"]["pace_ratio"])
        self.assertEqual(94, parsed["claude"]["windows"][0]["pace"]["eta_to_limit_minutes"])
        self.assertEqual("critical", parsed["codex"]["plans"][0]["limits"][0]["windows"][0]["pace"]["status_level"])
        self.assertEqual(0.58, parsed["antigravity"]["windows"][0]["pace"]["pace_ratio"])
        self.assertIsNone(parsed["antigravity"]["windows"][1]["pace"])
        self.assertIsNotNone(parsed["entries"][0]["pace"])

        # EN and ZH output render pace hints cleanly and EN hints are cp1252-safe.
        for lang, expected in (
            ("en", ("pace 1.4x \u00b7 est. full in 1h 34m", "pace 1.75x \u00b7 est. full in 51m",
                    "on pace \u00b7 ~42% headroom", "on pace \u00b7 ~60% headroom")),
            ("zh", ("节奏 1.4x \u00b7 预计 1 小时 34 分钟后触顶", "节奏 1.75x \u00b7 预计 51 分钟后触顶",
                    "节奏平稳 \u00b7 预计余量 42%", "节奏平稳 \u00b7 预计余量 60%")),
        ):
            stdout = io.StringIO()
            with mock.patch("sys.stdout", stdout):
                quota.print_report(report, lang=lang)
            text = stdout.getvalue()
            for token in expected:
                self.assertIn(token, text)
                if lang == "en":
                    token.encode("cp1252")

        # dashboard_snapshot strips incremental pace keys so live_snapshot whitelist passes.
        block = quota.dashboard_snapshot({"claude", "codex", "antigravity"}, scan, [], NOW)
        self.assertIsNotNone(block)
        live_snapshot._quota_shape(block, ["claude", "codex", "antigravity"], {"name": "Asia/Shanghai"})
        for entry in block["entries"]:
            self.assertNotIn("pace", entry)
        for row in block["codex"]:
            self.assertNotIn("pace", row)
        self.assertNotIn("pace", block["claude"])


class QuotaRecommendationTests(unittest.TestCase):
    """Deterministic multi-subscription smart tool switcher tests."""

    def setUp(self):
        patcher = mock.patch.object(quota.config, "TZ", TZ)
        patcher.start()
        self.addCleanup(patcher.stop)

    @staticmethod
    def _entry(source, used_percent, *, window="5h", status="current",
               signal="official", status_level=None, projected=None, eta=None,
               group=None):
        pace = None
        if any(value is not None for value in (status_level, projected, eta)):
            pace = {
                "status_level": status_level,
                "projected_utilization_pct": projected,
                "eta_to_limit_minutes": eta,
            }
        return {
            "source": source,
            "group": group,
            "window": window,
            "window_minutes": 300 if window == "5h" else 10080,
            "used_percent": used_percent,
            "resets_at": None,
            "signal": signal,
            "status": status,
            "observed_at": NOW.isoformat(),
            "reason": None,
            "pace": pace,
        }

    def _base_report(self, entries):
        return {
            "generated_at": NOW.isoformat(),
            "timezone": "Asia/Shanghai",
            "sources": ["claude", "codex", "antigravity"],
            "unsupported": [],
            "codex": {"selected": False, "kind": "official", "snapshot_count": 0, "files": 0, "plans": []},
            "claude": {"selected": False, "kind": "estimate", "samples": {"count": 0, "median": None, "min": None, "max": None}, "current": None, "events": [], "files": 0},
            "antigravity": {"selected": False, "kind": "none", "available": False, "reason": "agy_cli_not_found", "windows": [], "observed_at": None, "cached": False},
            "gemini": {"selected": False, "kind": "none", "available": False, "reason": "no_local_quota_signal", "windows": [], "events": []},
            "opencode": {"selected": False, "kind": "none", "available": False, "reason": "provider_dependent_no_local_quota", "events": []},
            "cline": {"selected": False, "kind": "none", "available": False, "reason": "no_local_quota_signal", "windows": [], "events": []},
            "entries": entries,
            "parsed_files": 0,
        }

    def test_fewer_than_two_comparable_tools_returns_none(self):
        self.assertIsNone(quota.recommend_best_tool(None))
        self.assertIsNone(quota.recommend_best_tool({}))
        self.assertIsNone(quota.recommend_best_tool({"entries": "not-a-list"}))
        self.assertIsNone(quota.recommend_best_tool({"entries": []}))
        # Multiple windows from a single tool still count as 1 tool.
        self.assertIsNone(quota.recommend_best_tool({"entries": [
            self._entry("codex", 20.0, window="5h"),
            self._entry("codex", 45.0, window="week"),
        ]}))
        # One real tool plus non-percentage tools (cline/gemini/opencode) returns None.
        self.assertIsNone(quota.recommend_best_tool({"entries": [
            self._entry("codex", 35.0, window="5h"),
            self._entry("cline", None, signal="none", status="unavailable"),
            self._entry("gemini", None, signal="none", status="unavailable"),
            self._entry("opencode", None, signal="event", status="hit"),
        ]}))

    def test_bottleneck_window_prevents_low_weekly_window_from_misleading_rank(self):
        report = self._base_report([
            # Tool A (claude): 7d is low (20%), but 5h is 92% critical!
            self._entry("claude", 20.0, window="week", status_level="ok", projected=40.0),
            self._entry("claude", 92.0, window="5h", status_level="critical", projected=160.0, eta=18),
            # Tool B (codex): 5h is 48% ok.
            self._entry("codex", 48.0, window="5h", status_level="ok", projected=72.0),
            # Tool C (antigravity): two warn windows at same 60%; lower ETA (35m) must win bottleneck.
            self._entry("antigravity", 60.0, window="week", status_level="warn", projected=110.0, eta=180),
            self._entry("antigravity", 60.0, window="5h", status_level="warn", projected=130.0, eta=35),
        ])
        rec = quota.recommend_best_tool(report)
        self.assertIsNotNone(rec)
        self.assertFalse(rec["all_healthy"])
        self.assertFalse(rec["all_exhausted"])
        self.assertEqual(["codex", "antigravity", "claude"], [r["source"] for r in rec["ranking"]])
        self.assertEqual("codex", rec["recommended"]["source"])
        self.assertEqual("Codex", rec["recommended"]["label"])
        self.assertEqual("5h", rec["recommended"]["window"])
        self.assertEqual(48.0, rec["recommended"]["used_percent"])
        self.assertEqual(52.0, rec["recommended"]["headroom_pct"])
        self.assertEqual("ok", rec["recommended"]["status_level"])

        # Tightest tool is claude (5h 92% critical), not misled by 7d 20%.
        self.assertEqual("claude", rec["avoid"]["source"])
        self.assertEqual("5h", rec["avoid"]["window"])
        self.assertEqual(92.0, rec["avoid"]["used_percent"])
        self.assertEqual("critical", rec["avoid"]["status_level"])
        self.assertEqual(18, rec["avoid"]["eta_to_limit_minutes"])

        # Antigravity bottleneck picked the 35m ETA window.
        agy_row = rec["ranking"][1]
        self.assertEqual("5h", agy_row["window"])
        self.assertEqual(35, agy_row["eta_to_limit_minutes"])
        json.dumps(rec, allow_nan=False)

    def test_deterministic_tie_breaking_uses_projected_then_source(self):
        report = self._base_report([
            self._entry("codex", 30.0, status_level="ok", projected=80.0),
            self._entry("claude", 30.0, status_level="ok", projected=55.0),
            self._entry("antigravity", 30.0, status_level="ok", projected=None),
        ])
        rec = quota.recommend_best_tool(report)
        self.assertEqual(["claude", "codex", "antigravity"], [r["source"] for r in rec["ranking"]])

        # Identical severity, used_percent, and projected break ties alphabetically by source.
        tied = self._base_report([
            self._entry("codex", 40.0, status_level="ok", projected=60.0),
            self._entry("antigravity", 40.0, status_level="ok", projected=60.0),
            self._entry("claude", 40.0, status_level="ok", projected=60.0),
        ])
        rec_tied = quota.recommend_best_tool(tied)
        self.assertEqual(["antigravity", "claude", "codex"], [r["source"] for r in rec_tied["ranking"]])

    def test_all_healthy_sets_avoid_none_and_renders_en_zh_cp1252(self):
        report = self._base_report([
            self._entry("claude", 42.0, status_level="ok", projected=68.0),
            self._entry("antigravity", 29.0, status_level="ok", projected=58.0),
        ])
        rec = quota.recommend_best_tool(report)
        self.assertTrue(rec["all_healthy"])
        self.assertFalse(rec["all_exhausted"])
        self.assertIsNone(rec["avoid"])
        self.assertEqual("antigravity", rec["recommended"]["source"])
        report["recommendation"] = rec

        stdout_en = io.StringIO()
        with mock.patch("sys.stdout", stdout_en):
            quota.print_report(report, lang="en")
        en_line = "Recommended now: Antigravity (29% used, most headroom)"
        self.assertIn(en_line, stdout_en.getvalue())
        en_line.encode("cp1252")

        stdout_zh = io.StringIO()
        with mock.patch("sys.stdout", stdout_zh):
            quota.print_report(report, lang="zh")
        self.assertIn("当前优先推荐：Antigravity（已用 29%，余量最充裕）", stdout_zh.getvalue())

    def test_avoid_with_and_without_eta_renders_en_zh_cp1252(self):
        report_eta = self._base_report([
            self._entry("antigravity", 29.0, status_level="ok", projected=58.0),
            self._entry("codex", 70.0, status_level="critical", projected=175.0, eta=51),
        ])
        report_eta["recommendation"] = quota.recommend_best_tool(report_eta)

        stdout_en = io.StringIO()
        with mock.patch("sys.stdout", stdout_en):
            quota.print_report(report_eta, lang="en")
        en_eta = "Recommended now: Antigravity (29% used) - pause Codex (70% used, est. full in 51m)"
        self.assertIn(en_eta, stdout_en.getvalue())
        en_eta.encode("cp1252")

        stdout_zh = io.StringIO()
        with mock.patch("sys.stdout", stdout_zh):
            quota.print_report(report_eta, lang="zh")
        self.assertIn("当前优先推荐：Antigravity（已用 29%）— 建议暂避 Codex（已用 70%，预计 51 分钟后触顶）", stdout_zh.getvalue())

        # Without ETA (e.g. warn based on used >= 75% or exhausted at 100%).
        report_no_eta = self._base_report([
            self._entry("claude", 22.0, status_level="ok", projected=40.0),
            self._entry("codex", 82.0, status_level="warn", projected=95.0, eta=None),
        ])
        report_no_eta["recommendation"] = quota.recommend_best_tool(report_no_eta)
        stdout_en2 = io.StringIO()
        with mock.patch("sys.stdout", stdout_en2):
            quota.print_report(report_no_eta, lang="en")
        en_no_eta = "Recommended now: Claude Code (22% used) - pause Codex (82% used)"
        self.assertIn(en_no_eta, stdout_en2.getvalue())
        en_no_eta.encode("cp1252")

        stdout_zh2 = io.StringIO()
        with mock.patch("sys.stdout", stdout_zh2):
            quota.print_report(report_no_eta, lang="zh")
        self.assertIn("当前优先推荐：Claude Code（已用 22%）— 建议暂避 Codex（已用 82%）", stdout_zh2.getvalue())

    def test_all_exhausted_renders_wait_message_and_sets_recommended_none(self):
        report = self._base_report([
            self._entry("claude", 100.0, status_level="exhausted"),
            self._entry("codex", 105.0, status_level="exhausted"),
            self._entry("antigravity", 95.0, status="hit"),
        ])
        rec = quota.recommend_best_tool(report)
        self.assertTrue(rec["all_exhausted"])
        self.assertFalse(rec["all_healthy"])
        self.assertIsNone(rec["recommended"])
        self.assertIsNotNone(rec["avoid"])
        self.assertEqual(0.0, rec["avoid"]["headroom_pct"])
        self.assertEqual("exhausted", rec["ranking"][0]["status_level"])
        report["recommendation"] = rec

        stdout_en = io.StringIO()
        with mock.patch("sys.stdout", stdout_en):
            quota.print_report(report, lang="en")
        en_line = "All tracked subscriptions are at 100% - wait for next reset"
        self.assertIn(en_line, stdout_en.getvalue())
        en_line.encode("cp1252")

        stdout_zh = io.StringIO()
        with mock.patch("sys.stdout", stdout_zh):
            quota.print_report(report, lang="zh")
        self.assertIn("所有已监测订阅均已触顶（100%）— 请等待下一窗口重置", stdout_zh.getvalue())

    def test_expired_and_invalid_numeric_guards_and_strict_json(self):
        entries = [
            # Expired windows must be ignored completely.
            self._entry("claude", 99.0, window="5h", status="expired"),
            self._entry("claude", 25.0, window="week", status="current"),
            # Invalid used_percent values must be skipped.
            self._entry("bad_bool", True),
            self._entry("bad_neg", -1.0),
            self._entry("bad_nan", float("nan")),
            self._entry("bad_inf", float("inf")),
            self._entry("bad_str", "50"),
            self._entry("bad_none_sig", 10.0, signal="none"),
            self._entry("only_expired", 80.0, status="expired"),
            # Valid second tool with malformed pace values (must be sanitized to None).
            {
                "source": "codex",
                "window": "5h",
                "window_minutes": 300,
                "used_percent": 60.0,
                "signal": "official",
                "status": "current",
                "pace": {
                    "status_level": "warn",
                    "projected_utilization_pct": float("nan"),
                    "eta_to_limit_minutes": True,
                },
            },
        ]
        rec = quota.recommend_best_tool(self._base_report(entries))
        self.assertIsNotNone(rec)
        self.assertEqual(["claude", "codex"], [r["source"] for r in rec["ranking"]])
        self.assertEqual("week", rec["recommended"]["window"])
        self.assertEqual(25.0, rec["recommended"]["used_percent"])
        self.assertIsNone(rec["avoid"]["projected_utilization_pct"])
        self.assertIsNone(rec["avoid"]["eta_to_limit_minutes"])
        raw = json.dumps(rec, allow_nan=False)
        self.assertNotIn("NaN", raw)
        self.assertNotIn("Infinity", raw)

        # If all remaining non-expired entries leave only 1 tool -> None.
        self.assertIsNone(quota.recommend_best_tool(self._base_report([
            self._entry("claude", 99.0, status="expired"),
            self._entry("codex", 50.0, status="current"),
        ])))

    def test_summarize_sources_and_dashboard_snapshot_isolation(self):
        from tokens_cli import live_snapshot

        # Single / no-signal sources omit "recommendation".
        empty_scan = {"claude_events": [], "codex_snapshots": [], "opencode_events": [],
                      "antigravity": None, "claude_files": 0, "codex_files": 0, "parsed_files": 0}
        cline_only = quota.summarize_sources(["cline"], empty_scan, [], NOW)
        self.assertNotIn("recommendation", cline_only)
        one_tool_scan = {
            **empty_scan,
            "codex_snapshots": [snapshot(NOW, 45.0, minutes=300, resets=NOW + timedelta(hours=3))],
            "codex_files": 1,
        }
        one_tool = quota.summarize_sources(["codex", "cline"], one_tool_scan, [], NOW)
        self.assertNotIn("recommendation", one_tool)

        # Two real tools attach "recommendation" to summarize_sources, but never to dashboard_snapshot.
        two_tool_scan = {
            **empty_scan,
            "claude_official": {
                "observed_at": (NOW - timedelta(minutes=5)).timestamp(),
                "windows": {
                    "five_hour": {
                        "used_percentage": 29.0,
                        "resets_at": (NOW + timedelta(hours=2, minutes=30)).timestamp(),
                        "observed_at": (NOW - timedelta(minutes=5)).timestamp(),
                    },
                },
            },
            "codex_snapshots": [
                snapshot(NOW - timedelta(minutes=10), 62.0, minutes=300, resets=NOW + timedelta(hours=3)),
                snapshot(NOW, 70.0, minutes=300, resets=NOW + timedelta(hours=3)),
            ],
            "codex_files": 1,
            "parsed_files": 1,
        }
        full_report = quota.summarize_sources(["claude", "codex", "cline"], two_tool_scan, [], NOW)
        self.assertIn("recommendation", full_report)
        self.assertEqual("claude", full_report["recommendation"]["recommended"]["source"])
        self.assertEqual("codex", full_report["recommendation"]["avoid"]["source"])
        self.assertEqual(51, full_report["recommendation"]["avoid"]["eta_to_limit_minutes"])
        json.dumps(full_report, allow_nan=False)

        block = quota.dashboard_snapshot({"claude", "codex", "cline"}, two_tool_scan, [], NOW)
        self.assertIsNotNone(block)
        self.assertNotIn("recommendation", block)
        live_snapshot._quota_shape(block, ["claude", "codex", "cline"], {"name": "Asia/Shanghai"})


class QuotaRunwayTests(unittest.TestCase):
    """Deterministic safe burn-rate runway and countdown planner tests."""

    def setUp(self):
        patcher = mock.patch.object(quota.config, "TZ", TZ)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_compute_window_runway_5h_and_7d_and_boundaries(self):
        # 5h window matching spec example: 46% used, 5h left -> 10.8%/h.
        five_h = quota.compute_window_runway(
            46.0, NOW + timedelta(hours=5), 5 * 3600, NOW)
        self.assertEqual({
            "remaining_pct": 54.0,
            "remaining_seconds": 18000,
            "remaining_minutes": 300,
            "safe_pct_per_hour": 10.8,
            "safe_pct_per_day": None,
        }, five_h)

        # 7d window matching spec example: 25% used, 7d left -> 10.7%/d.
        week = quota.compute_window_runway(
            25.0, NOW + timedelta(days=7), 7 * 86400, NOW)
        self.assertEqual({
            "remaining_pct": 75.0,
            "remaining_seconds": 604800,
            "remaining_minutes": 10080,
            "safe_pct_per_hour": 0.4,
            "safe_pct_per_day": 10.7,
        }, week)

        # 24h window computes both hourly and daily rates.
        daily = quota.compute_window_runway(
            40.0, NOW + timedelta(hours=12), 86400, NOW)
        self.assertEqual(60.0, daily["remaining_pct"])
        self.assertEqual(5.0, daily["safe_pct_per_hour"])
        self.assertEqual(120.0, daily["safe_pct_per_day"])

        # Clamp <5m on 5h window (299s -> safe_pct_per_hour is None); 300s is allowed.
        clamped_5m = quota.compute_window_runway(
            50.0, NOW + timedelta(seconds=299), 5 * 3600, NOW)
        self.assertEqual(299, clamped_5m["remaining_seconds"])
        self.assertEqual(5, clamped_5m["remaining_minutes"])
        self.assertIsNone(clamped_5m["safe_pct_per_hour"])
        self.assertIsNone(clamped_5m["safe_pct_per_day"])

        exact_5m = quota.compute_window_runway(
            50.0, NOW + timedelta(seconds=300), 5 * 3600, NOW)
        self.assertEqual(600.0, exact_5m["safe_pct_per_hour"])

        # Clamp <1h on 7d window (3599s -> safe_pct_per_day is None).
        clamped_1h = quota.compute_window_runway(
            75.0, NOW + timedelta(seconds=3599), 7 * 86400, NOW)
        self.assertIsNone(clamped_1h["safe_pct_per_day"])
        self.assertEqual(25.0, clamped_1h["safe_pct_per_hour"])

        exact_1h = quota.compute_window_runway(
            75.0, NOW + timedelta(seconds=3600), 7 * 86400, NOW)
        self.assertEqual(600.0, exact_1h["safe_pct_per_day"])
        self.assertEqual(25.0, exact_1h["safe_pct_per_hour"])

        # Tiny positive remaining time clamps remaining_seconds/minutes >= 1.
        tiny = quota.compute_window_runway(
            20.0, NOW + timedelta(seconds=20), 5 * 3600, NOW)
        self.assertEqual(20, tiny["remaining_seconds"])
        self.assertEqual(1, tiny["remaining_minutes"])
        self.assertIsNone(tiny["safe_pct_per_hour"])

        # Exhausted / over-100 clamps remaining_pct to 0.0 (never negative).
        exhausted = quota.compute_window_runway(
            100.0, NOW + timedelta(hours=2), 5 * 3600, NOW)
        self.assertEqual(0.0, exhausted["remaining_pct"])
        self.assertEqual(0.0, exhausted["safe_pct_per_hour"])

        over = quota.compute_window_runway(
            125.0, NOW + timedelta(days=2), 7 * 86400, NOW)
        self.assertEqual(0.0, over["remaining_pct"])
        self.assertEqual(0.0, over["safe_pct_per_day"])

        # Accepts ISO string and epoch timestamps equally.
        iso_res = quota.compute_window_runway(
            46.0, (NOW + timedelta(hours=5)).isoformat(), 5 * 3600, NOW.timestamp())
        self.assertEqual(five_h, iso_res)
        json.dumps(five_h, allow_nan=False)

    def test_compute_window_runway_rejects_invalid_and_expired_inputs(self):
        future = NOW + timedelta(hours=2)
        for bad_used in (True, False, -0.1, float("nan"), float("inf"), float("-inf"), "50", None):
            self.assertIsNone(quota.compute_window_runway(bad_used, future, 18000, NOW))
        for bad_window in (0, -300, True, False, float("nan"), float("inf"), "18000", None):
            self.assertIsNone(quota.compute_window_runway(20.0, future, bad_window, NOW))
        for bad_reset in (NOW, NOW - timedelta(seconds=1), None, "not-a-date", True, float("nan")):
            self.assertIsNone(quota.compute_window_runway(20.0, bad_reset, 18000, NOW))
        for bad_now in (None, "not-a-date", True, float("inf")):
            self.assertIsNone(quota.compute_window_runway(20.0, future, 18000, bad_now))

    def test_runway_attached_across_sources_and_omitted_on_no_signal_or_dashboard(self):
        from tokens_cli import live_snapshot

        scan = {
            "claude_events": [],
            "claude_official": {
                "observed_at": (NOW - timedelta(minutes=5)).timestamp(),
                "windows": {
                    "five_hour": {
                        "used_percentage": 46.0,
                        "resets_at": (NOW + timedelta(hours=5)).timestamp(),
                        "observed_at": (NOW - timedelta(minutes=5)).timestamp(),
                    },
                    "seven_day": {
                        "used_percentage": 25.0,
                        "resets_at": (NOW + timedelta(days=7)).timestamp(),
                        "observed_at": (NOW - timedelta(minutes=5)).timestamp(),
                    },
                },
            },
            "codex_snapshots": [
                snapshot(NOW, 46.0, minutes=300, resets=NOW + timedelta(hours=5)),
                snapshot(NOW - timedelta(minutes=10), 99.0, minutes=10080,
                         resets=NOW - timedelta(minutes=1)),
            ],
            "opencode_events": [],
            "antigravity": {
                "kind": "official",
                "available": True,
                "reason": None,
                "observed_at": NOW.isoformat(),
                "cached": False,
                "windows": [
                    {
                        "group": "Gemini",
                        "window": "week",
                        "window_minutes": 10080,
                        "status": "current",
                        "used_percent": 25.0,
                        "resets_at": (NOW + timedelta(days=7)).isoformat(),
                        "observed_at": NOW.isoformat(),
                        "signal": "official",
                    },
                    {
                        "group": "Unknown",
                        "window": None,
                        "window_minutes": None,
                        "status": "current",
                        "used_percent": 30.0,
                        "resets_at": (NOW + timedelta(hours=2)).isoformat(),
                        "observed_at": NOW.isoformat(),
                        "signal": "official",
                    },
                ],
            },
            "claude_files": 0,
            "codex_files": 1,
            "parsed_files": 1,
        }
        report = quota.summarize_sources(
            ["claude", "codex", "antigravity", "cline", "gemini"], scan, [], NOW)
        raw_json = json.dumps(report, allow_nan=False)
        parsed = json.loads(raw_json)

        # Official Claude windows.
        self.assertEqual(10.8, parsed["claude"]["windows"][0]["runway"]["safe_pct_per_hour"])
        self.assertEqual(10.7, parsed["claude"]["windows"][1]["runway"]["safe_pct_per_day"])
        # Codex current vs expired window.
        codex_windows = {w["window"]: w for w in parsed["codex"]["plans"][0]["limits"][0]["windows"]}
        self.assertEqual(10.8, codex_windows["5h"]["runway"]["safe_pct_per_hour"])
        self.assertIsNone(codex_windows["week"]["runway"])
        # Antigravity valid vs missing window_minutes.
        self.assertEqual(10.7, parsed["antigravity"]["windows"][0]["runway"]["safe_pct_per_day"])
        self.assertIsNone(parsed["antigravity"]["windows"][1]["runway"])

        # Entries omit "runway" when None (preserves exact dict shape for cline/gemini/expired).
        by_src_win = {(e["source"], e["window"]): e for e in parsed["entries"]}
        self.assertEqual(10.8, by_src_win[("claude", "5h")]["runway"]["safe_pct_per_hour"])
        self.assertEqual(10.7, by_src_win[("claude", "week")]["runway"]["safe_pct_per_day"])
        self.assertEqual(10.8, by_src_win[("codex", "5h")]["runway"]["safe_pct_per_hour"])
        self.assertNotIn("runway", by_src_win[("codex", "week")])
        self.assertEqual(10.7, by_src_win[("antigravity", "week")]["runway"]["safe_pct_per_day"])
        self.assertNotIn("runway", by_src_win[("antigravity", None)])
        self.assertNotIn("runway", by_src_win[("cline", None)])
        self.assertNotIn("runway", by_src_win[("gemini", None)])

        # dashboard_snapshot strictly strips "runway" everywhere.
        block = quota.dashboard_snapshot(
            {"claude", "codex", "antigravity", "cline", "gemini"}, scan, [], NOW)
        self.assertIsNotNone(block)
        live_snapshot._quota_shape(
            block, ["claude", "codex", "antigravity", "cline", "gemini"], {"name": "Asia/Shanghai"})
        for entry in block["entries"]:
            self.assertNotIn("runway", entry)
        for row in block["codex"]:
            self.assertNotIn("runway", row)
        self.assertNotIn("runway", block["claude"])

    def test_claude_estimate_current_attaches_runway_unless_hit_or_no_capacity(self):
        direct = [
            {"at": (NOW - timedelta(hours=12)).timestamp(), "total": 1000},
            {"at": (NOW - timedelta(hours=1)).timestamp(), "total": 200},
        ]
        summary_floor = quota.summarize_claude([], direct, NOW)
        current = summary_floor["current"]
        self.assertIsNotNone(current["runway"])
        self.assertEqual(80.0, current["runway"]["remaining_pct"])

        no_cap = quota.summarize_claude([], [{"at": (NOW - timedelta(hours=1)).timestamp(), "total": 200}], NOW)
        self.assertIsNone(no_cap["current"]["runway"])

        hit_events = [{"at": (NOW - timedelta(minutes=10)).timestamp(), "type": "five_hour",
                       "resets_at": (NOW + timedelta(hours=4)).timestamp()}]
        hit_summary = quota.summarize_claude(hit_events, direct, NOW)
        self.assertIsNone(hit_summary["current"]["runway"])

    def test_print_report_renders_runway_hints_en_zh_cp1252_and_silences_exhausted(self):
        scan = {
            "claude_events": [],
            "claude_official": {
                "observed_at": (NOW - timedelta(minutes=5)).timestamp(),
                "windows": {
                    "five_hour": {
                        "used_percentage": 46.0,
                        "resets_at": (NOW + timedelta(hours=5)).timestamp(),
                        "observed_at": (NOW - timedelta(minutes=5)).timestamp(),
                    },
                    "seven_day": {
                        "used_percentage": 25.0,
                        "resets_at": (NOW + timedelta(days=7)).timestamp(),
                        "observed_at": (NOW - timedelta(minutes=5)).timestamp(),
                    },
                },
            },
            "codex_snapshots": [
                snapshot(NOW, 100.0, minutes=300, resets=NOW + timedelta(hours=2)),
                snapshot(NOW, 50.0, minutes=10080, resets=NOW + timedelta(seconds=200)),
            ],
            "opencode_events": [],
            "antigravity": None,
            "claude_files": 0,
            "codex_files": 1,
            "parsed_files": 1,
        }
        report = quota.summarize_sources(["claude", "codex"], scan, [], NOW)

        out_en = io.StringIO()
        with mock.patch("sys.stdout", out_en):
            quota.print_report(report, lang="en")
        en_text = out_en.getvalue()
        for needle in ("safe 10.8%/h left", "safe 10.7%/d left"):
            self.assertIn(needle, en_text)
            needle.encode("cp1252")
        self.assertNotIn("safe 0%/h left", en_text)
        self.assertNotIn("safe 0%/d left", en_text)
        codex_section = en_text.split("Codex · plus", 1)[1]
        self.assertNotIn("safe ", codex_section)

        out_zh = io.StringIO()
        with mock.patch("sys.stdout", out_zh):
            quota.print_report(report, lang="zh")
        zh_text = out_zh.getvalue()
        self.assertIn("安全速率 10.8%/时", zh_text)
        self.assertIn("安全速率 10.7%/天", zh_text)
        codex_section_zh = zh_text.split("Codex · plus", 1)[1]
        self.assertNotIn("安全速率", codex_section_zh)


class QuotaFleetSummaryTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(quota.config, "TZ", TZ)
        patcher.start()
        self.addCleanup(patcher.stop)

    @staticmethod
    def _entry(source, used_percent, *, window="5h", resets_at=None,
               signal="official", status="current", group=None,
               has_hit=None):
        row = quota._entry(
            source,
            group=group,
            window=window,
            window_minutes=300 if window == "5h" else 10080 if window == "week" else None,
            used_percent=used_percent,
            resets_at=resets_at,
            signal=signal,
            status=status,
            observed_at=NOW.isoformat(),
        )
        if has_hit is not None:
            row["has_hit"] = has_hit
        return row

    def test_empty_and_invalid_inputs_return_zeroed_summary(self):
        expected = {
            "active_tools": 0,
            "healthy_tools": 0,
            "tight_tools": 0,
            "exhausted_tools": 0,
            "next_reset": None,
            "best_available": None,
        }
        for bad in (None, {}, 123, [], ["not-a-dict"]):
            self.assertEqual(expected, quota.summarize_quota_fleet(bad, now=NOW))
        only_noise = [
            self._entry("cline", None, signal="none", status="unavailable"),
            self._entry("codex", 90.0, status="expired", resets_at=(NOW - timedelta(minutes=5)).isoformat()),
            self._entry("claude", 50.0, status="current", resets_at=(NOW - timedelta(seconds=1)).isoformat()),
        ]
        self.assertEqual(expected, quota.summarize_quota_fleet(only_noise, now=NOW))

    def test_health_classification_uses_highest_active_window_and_boundaries(self):
        entries = [
            # Healthy tool (79.9 boundary; expired 99% window must be ignored).
            self._entry("claude", 99.0, window="5h", status="expired",
                        resets_at=(NOW - timedelta(minutes=1)).isoformat()),
            self._entry("claude", 79.9, window="week",
                        resets_at=(NOW + timedelta(hours=10)).isoformat()),
            # Tight tool (80.0 boundary; lower 5h window does not hide tight week window).
            self._entry("codex", 20.0, window="5h",
                        resets_at=(NOW + timedelta(hours=2)).isoformat()),
            self._entry("codex", 80.0, window="week",
                        resets_at=(NOW + timedelta(days=3)).isoformat()),
            # Exhausted via used_percent >= 100.
            self._entry("antigravity", 100.0, window="5h",
                        resets_at=(NOW + timedelta(hours=1, minutes=24)).isoformat()),
            # Exhausted via event hit without numeric percentage.
            self._entry("opencode", None, window=None, signal="event", status="hit",
                        resets_at=(NOW + timedelta(minutes=45)).isoformat()),
            # Exhausted via has_hit=True with sub-100 used_percent.
            self._entry("custom", 60.0, window="daily", has_hit=True,
                        resets_at=(NOW + timedelta(hours=5)).isoformat()),
            # Ignored invalid entries.
            self._entry("bad_bool", True, resets_at=(NOW + timedelta(minutes=5)).isoformat()),
            self._entry("bad_nan", float("nan"), resets_at=(NOW + timedelta(minutes=5)).isoformat()),
            self._entry("bad_inf", float("inf"), resets_at=(NOW + timedelta(minutes=5)).isoformat()),
            self._entry("bad_ninf", float("-inf"), resets_at=(NOW + timedelta(minutes=5)).isoformat()),
            self._entry("bad_neg", -5.0, resets_at=(NOW + timedelta(minutes=5)).isoformat()),
            self._entry("bad_str", "50", resets_at=(NOW + timedelta(minutes=5)).isoformat()),
            self._entry("bad_none", 10.0, signal="none"),
            self._entry("", 10.0),
        ]
        summary = quota.summarize_quota_fleet(entries, now=NOW)
        self.assertEqual(5, summary["active_tools"])
        self.assertEqual(1, summary["healthy_tools"])
        self.assertEqual(1, summary["tight_tools"])
        self.assertEqual(3, summary["exhausted_tools"])
        self.assertEqual("opencode", summary["next_reset"]["source"])
        self.assertEqual("OpenCode", summary["next_reset"]["label"])
        self.assertIsNone(summary["next_reset"]["window"])
        self.assertEqual(2700, summary["next_reset"]["remaining_seconds"])
        self.assertEqual(45, summary["next_reset"]["remaining_minutes"])
        # best_available reuses recommend_best_tool() and picks claude (79.9% vs codex 80.0%).
        self.assertEqual("claude", summary["best_available"]["source"])
        raw = json.dumps(summary, allow_nan=False)
        self.assertNotIn("NaN", raw)
        self.assertNotIn("Infinity", raw)

    def test_overflow_reset_epoch_and_zero_used_percent(self):
        entries = [
            self._entry("claude", 0.0, window="5h", resets_at=1e20),
            self._entry("codex", 25.0, window="5h",
                        resets_at=(NOW + timedelta(milliseconds=100)).isoformat()),
        ]
        summary = quota.summarize_quota_fleet(entries, now=NOW)
        self.assertEqual(2, summary["active_tools"])
        self.assertEqual(2, summary["healthy_tools"])
        self.assertEqual("codex", summary["next_reset"]["source"])
        self.assertEqual(1, summary["next_reset"]["remaining_seconds"])
        self.assertEqual(1, summary["next_reset"]["remaining_minutes"])
        self.assertEqual("claude", summary["best_available"]["source"])
        json.dumps(summary, allow_nan=False)

        # Only an overflow reset epoch -> next_reset safely None.
        only_overflow = quota.summarize_quota_fleet(
            [self._entry("claude", 10.0, resets_at=1e20)], now=NOW)
        self.assertEqual(1, only_overflow["active_tools"])
        self.assertIsNone(only_overflow["next_reset"])

    def test_next_reset_tie_break_is_deterministic_across_orders(self):
        reset_iso = (NOW + timedelta(hours=1, minutes=24)).isoformat()
        entries_a = [
            self._entry("codex", 40.0, window="5h", resets_at=reset_iso),
            self._entry("claude", 40.0, window="week", resets_at=reset_iso),
            self._entry("claude", 40.0, window="5h", resets_at=reset_iso),
        ]
        entries_b = list(reversed(entries_a))
        res_a = quota.summarize_quota_fleet(entries_a, now=NOW)
        res_b = quota.summarize_quota_fleet(entries_b, now=NOW)
        self.assertEqual(res_a, res_b)
        self.assertEqual("claude", res_a["next_reset"]["source"])
        self.assertEqual("Claude Code", res_a["next_reset"]["label"])
        self.assertEqual("5h", res_a["next_reset"]["window"])
        self.assertEqual(5040, res_a["next_reset"]["remaining_seconds"])
        self.assertEqual(84, res_a["next_reset"]["remaining_minutes"])

    def test_best_available_none_when_single_tool_or_all_exhausted(self):
        single = [self._entry("claude", 20.0, resets_at=(NOW + timedelta(hours=2)).isoformat())]
        s_res = quota.summarize_quota_fleet(single, now=NOW)
        self.assertEqual(1, s_res["active_tools"])
        self.assertEqual(1, s_res["healthy_tools"])
        self.assertIsNone(s_res["best_available"])

        exhausted = [
            self._entry("claude", 100.0, resets_at=(NOW + timedelta(hours=1)).isoformat()),
            self._entry("codex", 110.0, resets_at=(NOW + timedelta(hours=2)).isoformat()),
        ]
        e_res = quota.summarize_quota_fleet(exhausted, now=NOW)
        self.assertEqual(2, e_res["active_tools"])
        self.assertEqual(2, e_res["exhausted_tools"])
        self.assertIsNone(e_res["best_available"])
        self.assertEqual("claude", e_res["next_reset"]["source"])

    def test_summarize_sources_attaches_fleet_summary_and_keeps_contracts_isolated(self):
        from tokens_cli import live_snapshot

        scan = {
            "claude_events": [],
            "claude_official": {
                "observed_at": (NOW - timedelta(minutes=2)).timestamp(),
                "windows": {
                    "five_hour": {
                        "used_percentage": 35.0,
                        "resets_at": (NOW + timedelta(hours=1, minutes=24)).timestamp(),
                        "observed_at": (NOW - timedelta(minutes=2)).timestamp(),
                    },
                },
            },
            "codex_snapshots": [
                snapshot(NOW, 85.0, minutes=300, resets=NOW + timedelta(hours=3)),
            ],
            "opencode_events": [],
            "antigravity": None,
            "claude_files": 0,
            "codex_files": 1,
            "parsed_files": 1,
        }
        report = quota.summarize_sources(["claude", "codex", "cline"], scan, [], NOW)
        raw = json.dumps(report, allow_nan=False)
        parsed = json.loads(raw)
        fleet = parsed["fleet_summary"]
        self.assertEqual(2, fleet["active_tools"])
        self.assertEqual(1, fleet["healthy_tools"])
        self.assertEqual(1, fleet["tight_tools"])
        self.assertEqual(0, fleet["exhausted_tools"])
        self.assertEqual("claude", fleet["next_reset"]["source"])
        self.assertEqual(84, fleet["next_reset"]["remaining_minutes"])
        self.assertEqual("claude", fleet["best_available"]["source"])

        # _entry() exact key set for signal == "none" is untouched.
        cline_entry = next(e for e in parsed["entries"] if e["source"] == "cline")
        self.assertEqual(
            {"source", "group", "window", "window_minutes", "used_percent",
             "resets_at", "signal", "status", "observed_at", "reason"},
            set(cline_entry.keys()),
        )

        # dashboard_snapshot() never exposes fleet_summary.
        block = quota.dashboard_snapshot({"claude", "codex", "cline"}, scan, [], NOW)
        self.assertIsNotNone(block)
        self.assertNotIn("fleet_summary", block)
        live_snapshot._quota_shape(block, ["claude", "codex", "cline"], {"name": "Asia/Shanghai"})

        # CLI --json payload carries top-level fleet_summary.
        out = io.StringIO()
        with mock.patch.object(cli.source_registry, "resolve",
                               return_value=(["claude", "codex", "cline"], [], [], False)), \
                mock.patch.object(quota, "collect", return_value=report), \
                mock.patch("sys.stdout", out):
            rc = cli.main(["quota", "--json"])
        self.assertEqual(0, rc)
        cli_payload = json.loads(out.getvalue())
        self.assertEqual(fleet, cli_payload["fleet_summary"])

    def test_print_report_fleet_summary_en_zh_ascii_cp1252_and_threshold(self):
        base = {
            "generated_at": NOW.isoformat(),
            "timezone": "Asia/Shanghai",
            "sources": ["claude", "codex"],
            "unsupported": [],
            "codex": {"selected": False, "plans": []},
            "claude": {"selected": False, "samples": {"count": 0, "basis": "none"}, "events": []},
            "antigravity": {"selected": False},
            "gemini": {"selected": False},
            "opencode": {"selected": False},
            "cline": {"selected": False},
            "entries": [],
        }

        # Fewer than 2 active tools -> silent.
        one_report = dict(base, fleet_summary={
            "active_tools": 1, "healthy_tools": 1, "tight_tools": 0,
            "exhausted_tools": 0, "next_reset": None, "best_available": None,
        })
        for lang in ("en", "zh"):
            buf = io.StringIO()
            with mock.patch("sys.stdout", buf):
                quota.print_report(one_report, lang=lang)
            self.assertNotIn("Fleet:", buf.getvalue())
            self.assertNotIn("总览：", buf.getvalue())

        # 2+ active tools with reset + window.
        reset_report = dict(base, fleet_summary=quota.summarize_quota_fleet([
            self._entry("claude", 30.0, window="5h", resets_at=(NOW + timedelta(hours=1, minutes=24)).isoformat()),
            self._entry("antigravity", 50.0, window="week", resets_at=(NOW + timedelta(days=2)).isoformat()),
            self._entry("codex", 85.0, window="5h", resets_at=(NOW + timedelta(hours=3)).isoformat()),
        ], now=NOW))
        out_en = io.StringIO()
        with mock.patch("sys.stdout", out_en):
            quota.print_report(reset_report, lang="en")
        en_line = "Fleet: 2 healthy, 1 tight - Next reset: Claude Code (5h) in 1h 24m"
        self.assertIn(en_line, out_en.getvalue())
        self.assertTrue(en_line.isascii())
        en_line.encode("cp1252")

        out_zh = io.StringIO()
        with mock.patch("sys.stdout", out_zh):
            quota.print_report(reset_report, lang="zh")
        self.assertIn("总览：2 个健康，1 个偏紧 — 最近重置：Claude Code（5h），约 1 小时 24 分钟后", out_zh.getvalue())

        # 2+ active tools with reset and no window.
        no_win_report = dict(base, fleet_summary=quota.summarize_quota_fleet([
            self._entry("claude", 20.0, window=None, resets_at=(NOW + timedelta(minutes=30)).isoformat()),
            self._entry("codex", 100.0, window="5h", resets_at=None),
        ], now=NOW))
        buf_en = io.StringIO()
        with mock.patch("sys.stdout", buf_en):
            quota.print_report(no_win_report, lang="en")
        en_no_win = "Fleet: 1 healthy, 1 exhausted - Next reset: Claude Code in 30m"
        self.assertIn(en_no_win, buf_en.getvalue())
        self.assertTrue(en_no_win.isascii())
        en_no_win.encode("cp1252")

        buf_zh = io.StringIO()
        with mock.patch("sys.stdout", buf_zh):
            quota.print_report(no_win_report, lang="zh")
        self.assertIn("总览：1 个健康，1 个已满 — 最近重置：Claude Code，约 30 分钟后", buf_zh.getvalue())

        # 2+ active tools with no next_reset.
        no_reset_report = dict(base, fleet_summary=quota.summarize_quota_fleet([
            self._entry("claude", 20.0, resets_at=None),
            self._entry("codex", 40.0, resets_at=None),
        ], now=NOW))
        buf_en2 = io.StringIO()
        with mock.patch("sys.stdout", buf_en2):
            quota.print_report(no_reset_report, lang="en")
        self.assertIn("Fleet: 2 healthy", buf_en2.getvalue())
        self.assertNotIn("Next reset:", buf_en2.getvalue())

        buf_zh2 = io.StringIO()
        with mock.patch("sys.stdout", buf_zh2):
            quota.print_report(no_reset_report, lang="zh")
        self.assertIn("总览：2 个健康", buf_zh2.getvalue())
        self.assertNotIn("最近重置：", buf_zh2.getvalue())

    def test_median_exact_odd_even_boundaries(self):
        from decimal import Decimal

        self.assertIsNone(quota._median([]))
        self.assertEqual(42, quota._median([42]))
        self.assertIsInstance(quota._median([42]), int)
        self.assertEqual(200, quota._median([400, 100, 200]))
        self.assertIsInstance(quota._median([400, 100, 200]), int)
        self.assertEqual(250.0, quota._median([400, 100, 200, 300]))
        self.assertIsInstance(quota._median([400, 100, 200, 300]), float)
        self.assertEqual(0.5, quota._median([0, 1]))
        self.assertEqual(Decimal("1.65"), quota._median([Decimal("0.1"), Decimal("2.2"), Decimal("1.1"), Decimal("5.0")]))
        self.assertIsInstance(quota._median([Decimal("1.1"), Decimal("2.2")]), Decimal)
        self.assertEqual(2.5, quota._median([3.5, 1.5]))


class OfficialQuotaHeadroomAndMarkdownTests(unittest.TestCase):
    """Contracts for quota_official.forecast_window_headroom and render_official_quota_markdown."""

    def test_forecast_window_headroom_risk_levels_and_math(self):
        from tokens_cli import quota_official

        # Safe: 5h window, 2.5h elapsed (50%), 25% used -> 75% left, 30%/h safe, 50% projected.
        safe = quota_official.forecast_window_headroom(
            {
                "utilization": 25.0,
                "resets_at": (NOW + timedelta(hours=2, minutes=30)).isoformat(),
                "window_seconds": 5 * 3600,
            },
            now=NOW,
        )
        self.assertEqual(75.0, safe["remaining_pct"])
        self.assertEqual(2.5, safe["remaining_hours"])
        self.assertEqual(30.0, safe["safe_hourly_pct"])
        self.assertEqual(50.0, safe["projected_end_pct"])
        self.assertEqual("safe", safe["risk_level"])

        # Zero usage at 50% elapsed -> 100% left, projected 0.0%, safe.
        zero = quota_official.forecast_window_headroom(
            {
                "utilization": 0.0,
                "resets_at": (NOW + timedelta(hours=2, minutes=30)).timestamp(),
                "window_seconds": 5 * 3600,
            },
            now=NOW,
        )
        self.assertEqual(100.0, zero["remaining_pct"])
        self.assertEqual(40.0, zero["safe_hourly_pct"])
        self.assertEqual(0.0, zero["projected_end_pct"])
        self.assertEqual("safe", zero["risk_level"])

        # Caution via projection (100%..119.9%): 5h window, 2h elapsed (40%), 42% used -> 105% projected.
        caution_proj = quota_official.forecast_window_headroom(
            {
                "utilization": 42.0,
                "resets_at": NOW + timedelta(hours=3),
                "window_seconds": 5 * 3600,
            },
            now=NOW,
        )
        self.assertEqual(58.0, caution_proj["remaining_pct"])
        self.assertEqual(3.0, caution_proj["remaining_hours"])
        self.assertEqual(19.33, caution_proj["safe_hourly_pct"])
        self.assertEqual(105.0, caution_proj["projected_end_pct"])
        self.assertEqual("caution", caution_proj["risk_level"])

        # Caution via high utilization (>= 75% but projected < 100%).
        caution_used = quota_official.forecast_window_headroom(
            {
                "utilization": 76.0,
                "resets_at": NOW + timedelta(hours=1),
                "window_seconds": 5 * 3600,
            },
            now=NOW,
        )
        self.assertEqual(24.0, caution_used["remaining_pct"])
        self.assertEqual(24.0, caution_used["safe_hourly_pct"])
        self.assertEqual(95.0, caution_used["projected_end_pct"])
        self.assertEqual("caution", caution_used["risk_level"])

        # High via projected >= 120% (5h window, 40% elapsed, 56% used -> 140% projected).
        high_proj = quota_official.forecast_window_headroom(
            {
                "utilization": 56.0,
                "resets_at": NOW + timedelta(hours=3),
                "window_seconds": 5 * 3600,
            },
            now=NOW,
        )
        self.assertEqual(44.0, high_proj["remaining_pct"])
        self.assertEqual(14.67, high_proj["safe_hourly_pct"])
        self.assertEqual(140.0, high_proj["projected_end_pct"])
        self.assertEqual("high", high_proj["risk_level"])

        # High via used >= 90%.
        high_used = quota_official.forecast_window_headroom(
            {
                "utilization": 91.0,
                "resets_at": NOW + timedelta(minutes=30),
                "window_seconds": 5 * 3600,
            },
            now=NOW,
        )
        self.assertEqual(9.0, high_used["remaining_pct"])
        self.assertEqual(0.5, high_used["remaining_hours"])
        self.assertEqual(18.0, high_used["safe_hourly_pct"])
        self.assertEqual("high", high_used["risk_level"])

        # Exhausted: 100% used with future reset -> 0.0% remaining, 0.0%/h safe pace.
        exhausted = quota_official.forecast_window_headroom(
            {
                "utilization": 100.0,
                "resets_at": NOW + timedelta(hours=2),
                "window_seconds": 5 * 3600,
            },
            now=NOW,
        )
        self.assertEqual(0.0, exhausted["remaining_pct"])
        self.assertEqual(2.0, exhausted["remaining_hours"])
        self.assertEqual(0.0, exhausted["safe_hourly_pct"])
        self.assertEqual("exhausted", exhausted["risk_level"])

        # Very near 100% (99.96%) must stay "high", not "exhausted".
        near_full = quota_official.forecast_window_headroom(
            {
                "utilization": 99.96,
                "resets_at": NOW + timedelta(hours=1),
                "window_seconds": 5 * 3600,
            },
            now=NOW,
        )
        self.assertEqual("high", near_full["risk_level"])

        for result in (safe, zero, caution_proj, caution_used, high_proj, high_used, exhausted, near_full):
            raw = json.dumps(result, allow_nan=False)
            self.assertNotIn("NaN", raw)
            self.assertNotIn("Infinity", raw)
            self.assertNotIn("-0.0", raw)

    def test_forecast_window_headroom_early_reset_expired_and_pace_override(self):
        from tokens_cli import quota_official

        # Just reset (4m elapsed = 1.3% < 5%): projected_end_pct stays None, safe_hourly_pct computed.
        early = quota_official.forecast_window_headroom(
            {
                "utilization": 10.0,
                "resets_at": NOW + timedelta(seconds=5 * 3600 - 4 * 60),
                "window_seconds": 5 * 3600,
            },
            now=NOW,
        )
        self.assertEqual(90.0, early["remaining_pct"])
        self.assertIsNotNone(early["safe_hourly_pct"])
        self.assertIsNone(early["projected_end_pct"])
        self.assertEqual("safe", early["risk_level"])

        # Exact reset (remaining == 0) and past reset: no div-by-zero / Inf, safe_hourly_pct None.
        for delta in (timedelta(seconds=0), timedelta(minutes=-5)):
            expired = quota_official.forecast_window_headroom(
                {
                    "utilization": 40.0,
                    "resets_at": NOW + delta,
                    "window_seconds": 5 * 3600,
                },
                now=NOW,
            )
            self.assertEqual(60.0, expired["remaining_pct"])
            self.assertEqual(0.0, expired["remaining_hours"])
            self.assertIsNone(expired["safe_hourly_pct"])
            self.assertIsNone(expired["projected_end_pct"])
            self.assertEqual("unknown", expired["risk_level"])
            json.dumps(expired, allow_nan=False)

        # Explicit status="expired" or "stale" omits utilization-derived metrics.
        for st in ("expired", "stale"):
            res = quota_official.forecast_window_headroom(
                {
                    "used_percent": 50.0,
                    "status": st,
                    "resets_at": NOW + timedelta(hours=2),
                    "window_minutes": 300,
                },
                now=NOW,
            )
            self.assertIsNone(res["remaining_pct"])
            self.assertIsNone(res["safe_hourly_pct"])
            self.assertIsNone(res["projected_end_pct"])
            self.assertEqual("unknown", res["risk_level"])

        # Pre-computed pace dict with projected=None is respected honestly.
        paced_none = quota_official.forecast_window_headroom(
            {
                "utilization": 20.0,
                "resets_at": NOW + timedelta(hours=2),
                "window_seconds": 5 * 3600,
                "pace": {
                    "projected_utilization_pct": None,
                    "status_level": "ok",
                    "eta_to_limit_minutes": None,
                },
            },
            now=NOW,
        )
        self.assertIsNone(paced_none["projected_end_pct"])
        self.assertEqual("safe", paced_none["risk_level"])

        # Pre-computed pace dict with malformed NaN/bool does not leak or crash.
        paced_bad = quota_official.forecast_window_headroom(
            {
                "utilization": 20.0,
                "resets_at": NOW + timedelta(hours=2),
                "window_seconds": 5 * 3600,
                "pace": {
                    "projected_utilization_pct": float("nan"),
                    "status_level": "critical",
                    "eta_to_limit_minutes": True,
                },
            },
            now=NOW,
        )
        self.assertIsNone(paced_bad["projected_end_pct"])
        self.assertEqual("high", paced_bad["risk_level"])
        json.dumps(paced_bad, allow_nan=False)

        # Direct summarize_claude_official() output feeds straight in.
        cache = {
            "observed_at": (NOW - timedelta(minutes=2)).timestamp(),
            "windows": {
                "five_hour": {
                    "used_percentage": 30.0,
                    "resets_at": (NOW + timedelta(hours=2, minutes=30)).timestamp(),
                    "observed_at": (NOW - timedelta(minutes=2)).timestamp(),
                },
                "seven_day": {
                    "used_percentage": 50.0,
                    "resets_at": (NOW + timedelta(days=3, hours=12)).timestamp(),
                    "observed_at": (NOW - timedelta(minutes=2)).timestamp(),
                },
            },
        }
        summarized = quota_official.summarize_claude_official(cache, NOW, tz=TZ)
        h5 = quota_official.forecast_window_headroom(summarized[0], now=NOW)
        h7 = quota_official.forecast_window_headroom(summarized[1], now=NOW)
        self.assertEqual(70.0, h5["remaining_pct"])
        self.assertEqual(28.0, h5["safe_hourly_pct"])
        self.assertEqual(60.0, h5["projected_end_pct"])
        self.assertEqual("safe", h5["risk_level"])
        self.assertEqual(50.0, h7["remaining_pct"])
        self.assertEqual(84.0, h7["remaining_hours"])
        self.assertEqual(0.6, h7["safe_hourly_pct"])
        self.assertEqual(100.0, h7["projected_end_pct"])
        self.assertEqual("caution", h7["risk_level"])

    def test_forecast_window_headroom_rejects_bool_nan_inf_negative_and_overflow(self):
        from tokens_cli import quota_official

        for bad_input in (None, [], "bad", 42, True):
            self.assertEqual(
                {
                    "remaining_pct": None,
                    "remaining_hours": None,
                    "safe_hourly_pct": None,
                    "projected_end_pct": None,
                    "risk_level": "unknown",
                },
                quota_official.forecast_window_headroom(bad_input, now=NOW),
            )

        for bad_used in (True, False, float("nan"), float("inf"), float("-inf"), -0.1, 100.1, 150.0, "40", None):
            res = quota_official.forecast_window_headroom(
                {
                    "utilization": bad_used,
                    "resets_at": NOW + timedelta(hours=2),
                    "window_seconds": 5 * 3600,
                },
                now=NOW,
            )
            self.assertIsNone(res["remaining_pct"], msg=f"bad_used={bad_used!r}")
            self.assertIsNone(res["safe_hourly_pct"], msg=f"bad_used={bad_used!r}")
            self.assertIsNone(res["projected_end_pct"], msg=f"bad_used={bad_used!r}")
            self.assertEqual("unknown", res["risk_level"], msg=f"bad_used={bad_used!r}")
            json.dumps(res, allow_nan=False)

        # Malformed utilization must not silently fall back to used_percent.
        masked = quota_official.forecast_window_headroom(
            {"utilization": float("nan"), "used_percent": 20.0, "resets_at": NOW + timedelta(hours=2)},
            now=NOW,
        )
        self.assertIsNone(masked["remaining_pct"])
        self.assertEqual("unknown", masked["risk_level"])

        # Bad resets_at / window_seconds / now never raise or emit NaN/Inf.
        for bad_reset in (True, float("nan"), float("inf"), float("-inf"), "invalid"):
            res = quota_official.forecast_window_headroom(
                {"utilization": 30.0, "resets_at": bad_reset, "window_seconds": 5 * 3600},
                now=NOW,
            )
            self.assertEqual(70.0, res["remaining_pct"])
            self.assertIsNone(res["remaining_hours"])
            self.assertIsNone(res["safe_hourly_pct"])
            self.assertIsNone(res["projected_end_pct"])
            json.dumps(res, allow_nan=False)

        overflow = quota_official.forecast_window_headroom(
            {"utilization": 30.0, "resets_at": 1e20, "window_seconds": 5 * 3600},
            now=NOW,
        )
        self.assertEqual(70.0, overflow["remaining_pct"])
        json.dumps(overflow, allow_nan=False)

        bad_now = quota_official.forecast_window_headroom(
            {"utilization": 30.0, "resets_at": NOW + timedelta(hours=2), "window_seconds": 5 * 3600},
            now=float("nan"),
        )
        self.assertEqual(70.0, bad_now["remaining_pct"])
        self.assertIsNone(bad_now["remaining_hours"])
        json.dumps(bad_now, allow_nan=False)

    def test_render_official_quota_markdown_en_zh_and_multi_window_shapes(self):
        from tokens_cli import quota_official

        cache = {
            "observed_at": (NOW - timedelta(minutes=2)).timestamp(),
            "windows": {
                "five_hour": {
                    "used_percentage": 42.0,
                    "resets_at": (NOW + timedelta(hours=2)).timestamp(),
                    "observed_at": (NOW - timedelta(minutes=2)).timestamp(),
                },
                "seven_day": {
                    "used_percentage": 80.0,
                    "resets_at": (NOW + timedelta(days=2)).timestamp(),
                    "observed_at": (NOW - timedelta(minutes=2)).timestamp(),
                },
            },
        }
        summarized = quota_official.summarize_claude_official(cache, NOW, tz=TZ)
        md_en = quota_official.render_official_quota_markdown(summarized, lang="en", now=NOW)
        self.assertIn("| Window | Used | Remaining | Safe Pace/hr | Projected | Status |", md_en)
        self.assertIn("| 5h | 42.0% | 58.0% | 29.00%/h | 70.0% | safe |", md_en)
        self.assertIn("| week | 80.0% | 20.0% | 0.42%/h | 112.0% | caution |", md_en)

        md_zh = quota_official.render_official_quota_markdown(summarized, lang="zh", now=NOW)
        self.assertIn("| 窗口 | 已用 | 剩余 | 安全速率/小时 | 预计结束 | 状态 |", md_zh)
        self.assertIn("安全", md_zh)
        self.assertIn("谨慎", md_zh)

        # Multi-window dict including extra_usage without resets_at stays honest.
        multi = {
            "windows": {
                "five_hour": {
                    "utilization": 25.0,
                    "resets_at": (NOW + timedelta(hours=2, minutes=30)).isoformat(),
                },
                "seven_day": {
                    "utilization": 92.0,
                    "resets_at": (NOW + timedelta(days=1)).isoformat(),
                },
                "extra_usage": {
                    "used_percentage": 15.0,
                },
            }
        }
        snapshot_copy = json.dumps(multi, sort_keys=True)
        md_multi = quota_official.render_official_quota_markdown(multi, lang="en", now=NOW)
        self.assertEqual(snapshot_copy, json.dumps(multi, sort_keys=True))
        self.assertIn("| 5h |", md_multi)
        self.assertIn("| week |", md_multi)
        self.assertIn("| extra | 15.0% | 85.0% | \u2014 | \u2014 | safe |", md_multi)
        self.assertIn("| week | 92.0% | 8.0% | 0.33%/h | 107.3% | high |", md_multi)
        # Ensure deterministic ordering: 5h -> week -> extra.
        self.assertLess(md_multi.index("| 5h |"), md_multi.index("| week |"))
        self.assertLess(md_multi.index("| week |"), md_multi.index("| extra |"))

        # Top-level window keys dict also supported.
        top_level = {
            "five_hour": {"used_percentage": 100.0, "resets_at": (NOW + timedelta(hours=1)).isoformat()},
        }
        md_top = quota_official.render_official_quota_markdown(top_level, lang="zh-CN", now=NOW)
        self.assertIn("已耗尽", md_top)
        self.assertIn("0.00%/h", md_top)

    def test_render_official_quota_markdown_missing_stale_and_expired_honesty(self):
        from tokens_cli import quota_official

        for empty in (None, {}, [], "not-a-dict", 123, {"windows": "bad"}):
            en = quota_official.render_official_quota_markdown(empty, lang="en", now=NOW)
            zh = quota_official.render_official_quota_markdown(empty, lang="zh", now=NOW)
            self.assertIn("No official quota data cached yet.", en)
            self.assertIn("暂无官方配额缓存数据。", zh)

        # All expired/stale windows omit numeric percentages and show honest notice.
        stale_all = {
            "windows": [
                {
                    "window": "5h",
                    "status": "expired",
                    "expired_reason": "stale",
                    "used_percent": 88.0,
                    "resets_at": (NOW + timedelta(hours=2)).isoformat(),
                    "window_minutes": 300,
                },
                {
                    "window": "week",
                    "status": "current",
                    "used_percent": 77.0,
                    "resets_at": (NOW - timedelta(minutes=1)).isoformat(),
                    "window_minutes": 10080,
                },
            ]
        }
        en_stale = quota_official.render_official_quota_markdown(stale_all, lang="en", now=NOW)
        zh_stale = quota_official.render_official_quota_markdown(stale_all, lang="zh", now=NOW)
        self.assertNotIn("88.0%", en_stale)
        self.assertNotIn("77.0%", en_stale)
        self.assertIn("stale", en_stale)
        self.assertIn("expired", en_stale)
        self.assertIn("figures are omitted", en_stale)
        self.assertIn("已过期", zh_stale)
        self.assertIn("已省略过期数值", zh_stale)

        # Partial stale keeps fresh row intact and omits expired row's numbers.
        partial = [
            {
                "window": "5h",
                "status": "current",
                "used_percent": 30.0,
                "resets_at": (NOW + timedelta(hours=2, minutes=30)).isoformat(),
                "window_minutes": 300,
            },
            {
                "window": "week",
                "status": "expired",
                "expired_reason": "stale",
                "used_percent": 99.0,
                "resets_at": (NOW + timedelta(days=2)).isoformat(),
                "window_minutes": 10080,
            },
        ]
        md_partial = quota_official.render_official_quota_markdown(partial, lang="en", now=NOW)
        self.assertIn("30.0%", md_partial)
        self.assertNotIn("99.0%", md_partial)
        self.assertIn("Some cached windows are expired or stale", md_partial)

        # Top-level stale with empty windows shows stale notice instead of missing.
        md_top_stale = quota_official.render_official_quota_markdown({"stale": True, "windows": []}, lang="en", now=NOW)
        self.assertIn("expired or stale", md_top_stale)

    def test_render_official_quota_markdown_sanitizes_ansi_bidi_paths_and_table_injection(self):
        from tokens_cli import quota_official

        evil = [
            {
                "window": (
                    "5h\x1b[31m\x1b]8;;file:///Users/alice/secret\x07\x1b]0;bad\x1b\\"
                    "\x9b1m\u202e\u2066\u200b\ufeff\r\n"
                    "/Users/alice/private/repo /home/bob/x C:\\Users\\bob\\f.json "
                    "~/secret/cache file:///tmp/leak.json \\| injected"
                ),
                "utilization": 20.0,
                "resets_at": (NOW + timedelta(hours=2, minutes=30)).isoformat(),
                "window_seconds": 5 * 3600,
            },
            {
                "window": "\x1b[31m\u202e/Users/alice/only_path",
                "utilization": float("nan"),
                "resets_at": (NOW + timedelta(hours=2)).isoformat(),
                "window_seconds": 5 * 3600,
            },
            "not-a-dict-row",
            {"window": "bool_row", "utilization": True, "resets_at": float("inf")},
        ]
        md = quota_official.render_official_quota_markdown(evil, lang=None, now=NOW)
        for forbidden in (
            "\x1b",
            "\x9b",
            "\x07",
            "\u202e",
            "\u2066",
            "\u200b",
            "\ufeff",
            "/Users/alice",
            "/home/bob",
            "C:\\Users\\bob",
            "~/secret",
            "file:///tmp/leak.json",
            "NaN",
            "Infinity",
        ):
            self.assertNotIn(forbidden, md)
        # Escaped backslash followed by escaped pipe keeps exact 6 columns (7 unescaped pipes).
        self.assertIn("\\\\\\| injected", md)
        row_lines = [line for line in md.splitlines() if line.startswith("| ") and "---" not in line]
        self.assertEqual(4, len(row_lines))  # header + 3 valid dict rows
        for line in row_lines:
            # Verify no raw newlines broke the row and unescaped pipe count is 7.
            unescaped_pipes = 0
            i = 0
            while i < len(line):
                if line[i] == "\\":
                    i += 2
                    continue
                if line[i] == "|":
                    unescaped_pipes += 1
                i += 1
            self.assertEqual(7, unescaped_pipes, msg=f"bad column count in: {line!r}")

    def test_r156_unc_c1_space_paths_and_uppercase_file_uri_redaction(self):
        from tokens_cli import quota_official

        hostile_rows = [
            {
                "window": "//server/share/secret.txt",
                "utilization": 20.0,
                "resets_at": (NOW + timedelta(hours=2)).isoformat(),
                "window_seconds": 5 * 3600,
            },
            {
                "window": "\\\\server\\share\\secret.txt",
                "utilization": 25.0,
                "resets_at": (NOW + timedelta(hours=2)).isoformat(),
                "window_seconds": 5 * 3600,
            },
            {
                "window": "//Users/alice/secret.txt",
                "utilization": 30.0,
                "resets_at": (NOW + timedelta(hours=2)).isoformat(),
                "window_seconds": 5 * 3600,
            },
            {
                "window": "\x9d0;C1_OSC_LEAK\x9c\x90C1_DCS_LEAK\x9c\x9fC1_APC_LEAK\x9c\x9eC1_PM_LEAK\x9c\x1b(Bsafe_win",
                "utilization": 35.0,
                "resets_at": (NOW + timedelta(hours=2)).isoformat(),
                "window_seconds": 5 * 3600,
            },
            {
                "window": "C:\\Program Files\\Secret\\a.txt /Users/alice/My Documents/key.pem FILE://localhost/tmp/secret.json",
                "utilization": 40.0,
                "resets_at": (NOW + timedelta(hours=2)).isoformat(),
                "window_seconds": 5 * 3600,
            },
        ]
        md = quota_official.render_official_quota_markdown(hostile_rows, lang="en", now=NOW)
        for canary in (
            "server",
            "share",
            "secret",
            "alice",
            "C1_OSC_LEAK",
            "C1_DCS_LEAK",
            "C1_APC_LEAK",
            "C1_PM_LEAK",
            "(B",
            "Program",
            "Files",
            "Secret",
            "Documents",
            "key.pem",
            "FIL",
            "localhost",
            "\x9d",
            "\x90",
            "\x9f",
            "\x9e",
            "\x9c",
            "\x1b",
        ):
            self.assertNotIn(canary, md, msg=f"canary {canary!r} leaked in:\n{md}")
        self.assertIn("safe_win", md)


def _count_unescaped_pipes(line):
    count = 0
    i = 0
    while i < len(line):
        if line[i] == "\\":
            i += 2
            continue
        if line[i] == "|":
            count += 1
        i += 1
    return count


class QuotaFleetMarkdownTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(quota.config, "TZ", TZ)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_format_reset_countdown_granularities_and_boundaries(self):
        cases = [
            (0, "now", "已到期"),
            (0.0, "now", "已到期"),
            (0.5, "<1m", "<1分"),
            (30, "<1m", "<1分"),
            (59.9, "<1m", "<1分"),
            (60, "1m", "1分"),
            (2520, "42m", "42分"),
            (3599, "59m", "59分"),
            (3600, "1h", "1小时"),
            (3660, "1h 1m", "1小时 1分"),
            (11700, "3h 15m", "3小时 15分"),
            (86399, "23h 59m", "23小时 59分"),
            (86400, "1d", "1天"),
            (90000, "1d 1h", "1天 1小时"),
            (187200, "2d 4h", "2天 4小时"),
        ]
        for secs, exp_en, exp_zh in cases:
            en = quota.format_reset_countdown(secs, lang="en")
            zh = quota.format_reset_countdown(secs, lang="zh")
            self.assertEqual(exp_en, en, msg=f"seconds={secs}")
            self.assertEqual(exp_zh, zh, msg=f"seconds={secs}")
            en.encode("cp1252")

        for bad in (None, True, False, float("nan"), float("inf"), float("-inf"), -5, -0.01, "60"):
            en = quota.format_reset_countdown(bad, lang="en")
            zh = quota.format_reset_countdown(bad, lang="zh")
            self.assertEqual("\u2014", en, msg=f"bad={bad!r}")
            self.assertEqual("\u2014", zh, msg=f"bad={bad!r}")
            en.encode("cp1252")

        self.assertEqual("1h 1m", quota.format_reset_countdown(3660, lang=None))
        self.assertEqual("1小时 1分", quota.format_reset_countdown(3660, lang="zh-CN"))

    def test_render_quota_fleet_markdown_from_summarize_quota_fleet_en_zh(self):
        # Empty fleet
        empty_summary = quota.summarize_quota_fleet([], now=NOW)
        en_empty = quota.render_quota_fleet_markdown(empty_summary, lang="en")
        zh_empty = quota.render_quota_fleet_markdown(empty_summary, lang="zh")
        self.assertIn("### Quota Fleet Summary", en_empty)
        self.assertIn("**Status:** no data", en_empty)
        self.assertIn("**Active tools:** 0", en_empty)
        self.assertIn("No active quota signals found.", en_empty)
        en_empty.encode("cp1252")
        self.assertIn("### 配额舰队总览", zh_empty)
        self.assertIn("**状态：** 无数据", zh_empty)
        self.assertIn("暂无活跃的配额信号。", zh_empty)

        # Multi-tool summary directly from summarize_quota_fleet()
        entries = [
            {
                "source": "codex",
                "window": "5h",
                "signal": "official",
                "status": "current",
                "used_percent": 85.0,
                "resets_at": (NOW + timedelta(seconds=3660)).isoformat(),
            },
            {
                "source": "claude",
                "window": "5h",
                "signal": "estimate",
                "status": "current",
                "used_percent": 32.0,
                "resets_at": (NOW + timedelta(hours=3)).isoformat(),
            },
        ]
        summary = quota.summarize_quota_fleet(entries, now=NOW)
        md_en = quota.render_quota_fleet_markdown(summary, lang="en")
        md_zh = quota.render_quota_fleet_markdown(summary, lang="zh")
        md_en.encode("cp1252")
        self.assertIn("**Status:** tight", md_en)
        self.assertIn("**Active tools:** 2 (1 healthy, 1 tight)", md_en)
        self.assertIn("Codex (5h) in 1h 1m", md_en)
        self.assertIn("| Tool | Source Type | Peak Used | Status | Next Reset |", md_en)
        self.assertIn("| Claude Code |", md_en)
        self.assertIn("| Codex |", md_en)
        # Bare summary carries no signal field, so it must never fabricate "official".
        self.assertNotIn("| official |", md_en)
        self.assertIn("**状态：** 偏紧", md_zh)
        self.assertIn("Codex（5h）约 1小时 1分后", md_zh)
        self.assertIn("| 工具 | 数据来源 | 峰值占用 | 状态 | 下次重置 |", md_zh)
        for md in (md_en, md_zh):
            row_lines = [line for line in md.splitlines() if line.startswith("| ") and "---" not in line]
            self.assertGreaterEqual(len(row_lines), 3)
            for line in row_lines:
                self.assertEqual(6, _count_unescaped_pipes(line), msg=f"bad cols: {line!r}")

    def test_render_quota_fleet_markdown_from_summarize_sources_mixed_signals_and_missing(self):
        scan = {
            "claude_events": [
                {
                    "at": (NOW - timedelta(hours=10)).timestamp(),
                    "type": "five_hour",
                    "resets_at": (NOW - timedelta(hours=9)).timestamp(),
                }
            ],
            "claude_official": None,
            "codex_snapshots": [
                snapshot(NOW - timedelta(minutes=10), 80, resets=NOW + timedelta(hours=2, minutes=15)),
                snapshot(NOW, 90, resets=NOW + timedelta(hours=2, minutes=15)),
            ],
            "opencode_events": [],
            "antigravity": None,
            "claude_files": 1,
            "codex_files": 1,
            "parsed_files": 2,
        }
        records = [
            {"source": "claude", "ts": (NOW - timedelta(hours=12)).isoformat(),
             "model": "claude-opus-5.5", "request_model": "claude-opus-5-5", "total": 1000},
            {"source": "claude", "ts": (NOW - timedelta(minutes=40)).isoformat(),
             "model": "claude-opus-5.5", "request_model": "claude-opus-5-5", "total": 400},
        ]
        report = quota.summarize_sources(
            ["claude", "codex", "antigravity", "gemini", "opencode", "cline"],
            scan,
            records,
            NOW,
        )
        md_en = quota.render_quota_fleet_markdown(report, lang="en")
        md_zh = quota.render_quota_fleet_markdown(report, lang="zh")
        md_en.encode("cp1252")

        self.assertIn("| Codex | official | 90% | tight | 2h 15m |", md_en)
        self.assertIn("| Claude Code | estimate |", md_en)
        self.assertNotIn("| Claude Code | official |", md_en)
        self.assertIn("> No local quota signal: Antigravity, Cline, Gemini CLI, OpenCode", md_en)

        self.assertIn("| Codex | 官方 | 90% | 偏紧 | 2小时 15分 |", md_zh)
        self.assertIn("| Claude Code | 估算 |", md_zh)
        self.assertNotIn("| Claude Code | 官方 |", md_zh)
        self.assertIn("> 暂无本地配额信号：Antigravity、Cline、Gemini CLI、OpenCode", md_zh)

        # Codex (tight) must appear before Claude Code (healthy).
        self.assertLess(md_en.index("| Codex |"), md_en.index("| Claude Code |"))

    def test_render_quota_fleet_markdown_tools_shape_single_empty_and_malformed(self):
        for bad in (None, [], "not-a-dict", 123, {}):
            en = quota.render_quota_fleet_markdown(bad, lang="en")
            zh = quota.render_quota_fleet_markdown(bad, lang="zh")
            self.assertIn("No active quota signals found.", en)
            self.assertIn("暂无活跃的配额信号。", zh)
            en.encode("cp1252")

        # Single tool + malformed numeric values
        single = {
            "tools": [
                {
                    "source": "codex",
                    "signal": "official",
                    "peak_used": 100.0,
                    "remaining_seconds": 90000,
                },
                {
                    "source": "expired_tool",
                    "signal": "official",
                    "peak_used": 88.0,
                    "status": "expired",
                },
                {
                    "source": "bad_float_tool",
                    "signal": "estimate",
                    "peak_used": float("nan"),
                    "remaining_seconds": float("inf"),
                },
                {
                    "source": "bad_flag_tool",
                    "signal": "estimate",
                    "peak_used": True,
                    "remaining_seconds": False,
                },
                "not-a-dict",
            ],
            "active_tools": True,
            "healthy_tools": float("nan"),
            "tight_tools": -3,
            "exhausted_tools": 1,
            "unsupported": ["cline", "gemini"],
        }
        md = quota.render_quota_fleet_markdown(single, lang=None)
        md.encode("cp1252")
        self.assertIn("**Status:** exhausted", md)
        self.assertIn("| Codex | official | 100% | exhausted | 1d 1h |", md)
        self.assertIn("| expired_tool | official | \u2014 | expired | \u2014 |", md)
        self.assertIn("| bad_float_tool | estimate | \u2014 | \u2014 | \u2014 |", md)
        self.assertIn("| bad_flag_tool | estimate | \u2014 | \u2014 | \u2014 |", md)
        self.assertIn("> No local quota signal: Cline, Gemini CLI", md)
        for forbidden in ("NaN", "nan", "Infinity", "inf", "True", "False", "88%"):
            self.assertNotIn(forbidden, md)
        # Verify exact 5 columns on every table row.
        row_lines = [line for line in md.splitlines() if line.startswith("| ") and "---" not in line]
        self.assertEqual(5, len(row_lines))  # header + 4 valid rows
        for line in row_lines:
            self.assertEqual(6, _count_unescaped_pipes(line), msg=f"bad cols: {line!r}")

    def test_render_quota_fleet_markdown_sanitizes_ansi_c1_bidi_paths_and_table_injection(self):
        hostile = {
            "status": "\x1b[31m\x9d0;ST_LEAK\x9c/Users/alice/secret",
            "tools": [
                {
                    "label": (
                        "ToolA\x1b[31m\x1b]8;;file:///Users/alice/secret\x07\x1b]0;osc\x1b\\"
                        "\x9b1m\x9d0;C1_OSC\x9c\x90C1_DCS\x9c\x98C1_SOS\x9c\x9eC1_PM\x9c\x9fC1_APC\x9c"
                        "\x1b(B\u00ad\u061c\u200b\u202e\u2066\ufeff\ufff9\u2028\u2029\r\n"
                        "/Users/alice/My Documents/key.pem /home/bob/x C:\\Users\\bob\\f.json "
                        "C:\\Program Files\\Secret\\a.txt //server/share/s.txt "
                        "\\\\srv\\share\\k.txt //Users/alice/p.txt ~/secret/cache "
                        "FILE://localhost/tmp/leak.json \\| injected"
                    ),
                    "signal": "estimate",
                    "peak_used": 42.5,
                    "remaining_seconds": 3600,
                },
            ],
            "unsupported": [
                "\x1b[31m\u202e/Users/alice/only_path",
                "Safe\\|Tool",
            ],
        }
        md = quota.render_quota_fleet_markdown(hostile, lang="en")
        for canary in (
            "\x1b",
            "\x9b",
            "\x9d",
            "\x90",
            "\x98",
            "\x9e",
            "\x9f",
            "\x9c",
            "\x07",
            "\u00ad",
            "\u061c",
            "\u200b",
            "\u202e",
            "\u2066",
            "\ufeff",
            "\ufff9",
            "\u2028",
            "\u2029",
            "ST_LEAK",
            "C1_OSC",
            "C1_DCS",
            "C1_SOS",
            "C1_PM",
            "C1_APC",
            "(B",
            "alice",
            "bob",
            "Documents",
            "key.pem",
            "Program",
            "Files",
            "Secret",
            "server",
            "srv",
            "share",
            "~/secret",
            "FILE://",
            "localhost",
            "leak.json",
            "only_path",
        ):
            self.assertNotIn(canary, md, msg=f"canary {canary!r} leaked in:\n{md}")
        self.assertIn("ToolA \\\\\\| injected", md)
        self.assertIn("Safe\\\\\\|Tool", md)
        row_lines = [line for line in md.splitlines() if line.startswith("| ") and "---" not in line]
        self.assertEqual(2, len(row_lines))  # header + 1 tool row
        for line in row_lines:
            self.assertEqual(6, _count_unescaped_pipes(line), msg=f"bad cols: {line!r}")

    def test_render_quota_fleet_markdown_redos_20kb(self):
        import time

        payloads = [
            "\x1b[" + "1;" * 10000,
            "\x1b]" + "a" * 20000,
            "\x1bP" + "x" * 20000,
            "\x9d" + "a" * 20000,
            "/Users/" + "a/b " * 4000,
            "C:\\" + "dir\\" * 4000,
            "C:\\" + "a " * 10000,
            "file:" + "a" * 20000,
            "//" + "a/" * 5000,
            "\\\\" + "a\\" * 5000,
            "\u202e" * 20000,
            "a\\|b" * 4000,
        ]
        for idx, payload in enumerate(payloads):
            t0 = time.monotonic()
            md = quota.render_quota_fleet_markdown(
                {"tools": [{"label": payload, "signal": "estimate", "peak_used": 10}]},
                lang="en",
            )
            elapsed = time.monotonic() - t0
            self.assertLess(elapsed, 1.0, msg=f"payload {idx} took {elapsed:.3f}s")
            row_lines = [line for line in md.splitlines() if line.startswith("| ") and "---" not in line]
            self.assertEqual(2, len(row_lines))
            for line in row_lines:
                self.assertEqual(6, _count_unescaped_pipes(line), msg=f"bad cols for payload {idx}")

    def test_r159_multiword_space_paths_tilde_user_and_https_preservation(self):
        hostile_tools = [
            {"label": "/Users/alice/My Big Secret Repo/secret.py", "signal": "estimate", "peak_used": 10},
            {"label": "C:\\Users\\Alice Marie Smith\\My Docs\\secret.log", "signal": "estimate", "peak_used": 20},
            {"label": "\\\\fileserver\\shared folder\\payroll.xlsx", "signal": "estimate", "peak_used": 30},
            {"label": "~alice/my docs/key.pem", "signal": "estimate", "peak_used": 40},
            {"label": "https://example.com/a/b", "signal": "official", "peak_used": 50},
        ]
        md = quota.render_quota_fleet_markdown({"tools": hostile_tools}, lang="en")
        for canary in ("alice", "Big", "Secret", "Repo", "secret.py", "Alice", "Marie", "Smith", "Docs", "secret.log", "fileserver", "shared", "folder", "payroll", "key.pem"):
            self.assertNotIn(canary, md, md)
        self.assertIn("https://example.com/a/b", md)


class QuotaRoutingAdvisorTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(quota.config, "TZ", TZ)
        patcher.start()
        self.addCleanup(patcher.stop)

    @staticmethod
    def _assert_no_neg_zero(testcase, obj, path="$"):
        if isinstance(obj, float):
            import math
            testcase.assertFalse(
                obj == 0.0 and math.copysign(1.0, obj) < 0.0,
                msg=f"negative zero found at {path}",
            )
        elif isinstance(obj, dict):
            for key, val in obj.items():
                QuotaRoutingAdvisorTests._assert_no_neg_zero(testcase, val, f"{path}.{key}")
        elif isinstance(obj, (list, tuple)):
            for idx, val in enumerate(obj):
                QuotaRoutingAdvisorTests._assert_no_neg_zero(testcase, val, f"{path}[{idx}]")

    def test_recommend_next_tool_four_statuses_and_reset_zero(self):
        # 1. ready
        ready_in = {
            "tools": [
                {"tool": "claude", "source_type": "estimate", "peak_used_pct": 30.0, "reset_seconds": 3600},
                {"tool": "codex", "source_type": "official", "peak_used_pct": 82.0, "reset_seconds": 1800},
                {"tool": "opencode", "source_type": "limit_event", "peak_used_pct": 10.0, "reset_seconds": 600},
                {"tool": "gemini", "source_type": "unsupported"},
            ]
        }
        import copy
        snap_in = copy.deepcopy(ready_in)
        advice = quota.recommend_next_tool(ready_in)
        self.assertEqual(snap_in, ready_in)
        self.assertEqual("tokens.quota_routing_advice.v1", advice["schema"])
        self.assertEqual("ready", advice["status"])
        self.assertEqual("claude", advice["best_tool"])
        self.assertEqual(70.0, advice["best_headroom_pct"])
        self.assertIsNone(advice["next_reset_tool"])
        self.assertIsNone(advice["next_reset_seconds"])
        self.assertEqual(["claude"], [r["tool"] for r in advice["recommended"]])
        self.assertEqual(["codex"], [r["tool"] for r in advice["caution"]])
        self.assertEqual(["opencode"], [r["tool"] for r in advice["avoid"]])
        self.assertEqual(["gemini"], [r["tool"] for r in advice["unknown"]])
        json.dumps(advice, allow_nan=False)
        self._assert_no_neg_zero(self, advice)

        # 2. caution
        caution_adv = quota.recommend_next_tool({
            "tools": [
                {"tool": "codex", "source_type": "official", "peak_used_pct": 88.5},
                {"tool": "claude", "source_type": "estimate", "peak_used_pct": 95.0},
            ]
        })
        self.assertEqual("caution", caution_adv["status"])
        self.assertEqual("codex", caution_adv["best_tool"])
        self.assertEqual(11.5, caution_adv["best_headroom_pct"])
        self.assertEqual(["codex"], [r["tool"] for r in caution_adv["caution"]])
        self.assertEqual(["claude"], [r["tool"] for r in caution_adv["avoid"]])

        # 3. throttled (reset_seconds=0 MUST be preserved and win sort order!)
        throttled_adv = quota.recommend_next_tool({
            "tools": [
                {"tool": "no_reset", "source_type": "official", "status": "blocked"},
                {"tool": "later", "source_type": "official", "status": "exhausted", "reset_seconds": 120},
                {"tool": "due_now", "source_type": "official", "status": "throttled", "reset_seconds": 0},
                {"tool": "limited_hi", "source_type": "official", "status": "limited", "peak_used_pct": 99.0},
            ]
        })
        self.assertEqual("throttled", throttled_adv["status"])
        self.assertIsNone(throttled_adv["best_tool"])
        self.assertIsNone(throttled_adv["best_headroom_pct"])
        self.assertEqual("due_now", throttled_adv["next_reset_tool"])
        self.assertEqual(0.0, throttled_adv["next_reset_seconds"])
        self.assertEqual(
            ["due_now", "later", "limited_hi", "no_reset"],
            [r["tool"] for r in throttled_adv["avoid"]],
        )
        json.dumps(throttled_adv, allow_nan=False)

        # 4. no_signal
        no_sig = quota.recommend_next_tool({"tools": [{"tool": "gemini", "source_type": "unsupported"}]})
        self.assertEqual("no_signal", no_sig["status"])
        self.assertIsNone(no_sig["best_tool"])
        self.assertIsNone(no_sig["best_headroom_pct"])
        self.assertIsNone(no_sig["next_reset_tool"])
        self.assertIsNone(no_sig["next_reset_seconds"])
        self.assertEqual(["gemini"], [r["tool"] for r in no_sig["unknown"]])

    def test_recommend_next_tool_tier_boundaries_and_prefer_official_transitivity(self):
        # Closed/open interval boundaries: <75 recommended, [75,95) caution, >=95 avoid.
        bounds = quota.recommend_next_tool({
            "tools": [
                {"tool": "b_zero", "source_type": "official", "peak_used_pct": 0.0},
                {"tool": "b_7499", "source_type": "official", "peak_used_pct": 74.99},
                {"tool": "b_7500", "source_type": "official", "peak_used_pct": 75.0},
                {"tool": "b_9499", "source_type": "official", "peak_used_pct": 94.99},
                {"tool": "b_9500", "source_type": "official", "peak_used_pct": 95.0},
                {"tool": "b_1200", "source_type": "official", "peak_used_pct": 120.0},
            ]
        })
        self.assertEqual(["b_zero", "b_7499"], [r["tool"] for r in bounds["recommended"]])
        self.assertEqual(["b_7500", "b_9499"], [r["tool"] for r in bounds["caution"]])
        self.assertEqual({"b_9500", "b_1200"}, {r["tool"] for r in bounds["avoid"]})

        # prefer_official=True: diff 8pp and 10pp favor official; diff 10.1pp favors estimate.
        tools_10 = [
            {"tool": "est_tool", "source_type": "estimate", "peak_used_pct": 40.0},
            {"tool": "off_tool", "source_type": "official", "peak_used_pct": 50.0},
        ]
        adv_pref = quota.recommend_next_tool({"tools": tools_10}, prefer_official=True)
        adv_raw = quota.recommend_next_tool({"tools": tools_10}, prefer_official=False)
        self.assertEqual("off_tool", adv_pref["best_tool"])
        self.assertEqual("est_tool", adv_raw["best_tool"])

        adv_over = quota.recommend_next_tool({
            "tools": [
                {"tool": "est_tool", "source_type": "estimate", "peak_used_pct": 40.0},
                {"tool": "off_tool", "source_type": "official", "peak_used_pct": 50.1},
            ]
        }, prefer_official=True)
        self.assertEqual("est_tool", adv_over["best_tool"])

        # Transitivity check across all 6 permutations of 3 tools.
        import itertools
        trio = [
            {"tool": "est_low", "source_type": "estimate", "peak_used_pct": 30.0},
            {"tool": "off_mid", "source_type": "official", "peak_used_pct": 38.0},
            {"tool": "est_hi", "source_type": "estimate", "peak_used_pct": 42.0},
        ]
        orders = set()
        for perm in itertools.permutations(trio):
            res = quota.recommend_next_tool({"tools": list(perm)}, prefer_official=True)
            orders.add(tuple(r["tool"] for r in res["recommended"]))
        self.assertEqual({("off_mid", "est_low", "est_hi")}, orders)

    def test_recommend_next_tool_exclude_and_malformed_inputs(self):
        data = {
            "tools": [
                {"tool": "claude", "label": "Claude Code", "source_type": "official", "peak_used_pct": 10.0},
                {"tool": "codex", "source_type": "estimate", "peak_used_pct": 35.0},
                {"tool": "gemini", "source_type": "unsupported"},
            ]
        }
        adv = quota.recommend_next_tool(data, exclude={"CLAUDE", "Gemini"})
        self.assertEqual("codex", adv["best_tool"])
        self.assertEqual(["CLAUDE", "Gemini"], adv["excluded"])
        self.assertEqual([], adv["unknown"])

        # Invalid exclude types never crash and exclude nothing.
        for bad_ex in (None, "claude", b"claude", 123, [None, 42, ""]):
            res = quota.recommend_next_tool(data, exclude=bad_ex)
            self.assertEqual("claude", res["best_tool"], msg=f"bad_ex={bad_ex!r}")

        # Malformed top-level inputs degrade safely.
        for bad in (None, [], "str", 42, True, {}):
            res = quota.recommend_next_tool(bad)
            self.assertEqual("no_signal", res["status"])
            self.assertIsNone(res["best_tool"])
            json.dumps(res, allow_nan=False)

        # bool / NaN / Inf / -Inf / 10**400 / negative / -0.0
        nasty = quota.recommend_next_tool({
            "tools": [
                {"tool": "bad_nan", "source_type": "official", "peak_used_pct": float("nan"), "reset_seconds": float("inf")},
                {"tool": "bad_inf", "source_type": "official", "peak_used_pct": float("-inf"), "reset_seconds": -5},
                {"tool": "bad_bool", "source_type": "official", "peak_used_pct": True, "reset_seconds": False},
                {"tool": "bad_huge", "source_type": "official", "peak_used_pct": 10 ** 400, "reset_seconds": 10 ** 400},
                {"tool": "neg_zero", "source_type": "estimate", "peak_used_pct": -0.0, "reset_seconds": -0.0},
                "not-a-dict",
            ]
        })
        self.assertEqual("ready", nasty["status"])
        self.assertEqual("neg_zero", nasty["best_tool"])
        self.assertEqual(0.0, nasty["recommended"][0]["peak_used_pct"])
        self.assertEqual(0.0, nasty["recommended"][0]["reset_seconds"])
        self.assertEqual(100.0, nasty["best_headroom_pct"])
        self._assert_no_neg_zero(self, nasty)
        dumped = json.dumps(nasty, allow_nan=False)
        self.assertNotIn("-0.0", dumped)
        for forbidden in ("NaN", "Infinity", "-Infinity"):
            self.assertNotIn(forbidden, dumped)

    def test_recommend_next_tool_integration_with_fleet_and_summarize_sources(self):
        # 1. Real summarize_quota_fleet() (all exhausted -> throttled with next_reset)
        exhausted_entries = [
            {
                "source": "codex",
                "window": "5h",
                "signal": "official",
                "status": "current",
                "used_percent": 100.0,
                "resets_at": (NOW + timedelta(seconds=1800)).isoformat(),
            },
        ]
        fleet_exhausted = quota.summarize_quota_fleet(exhausted_entries, now=NOW)
        adv_ex = quota.recommend_next_tool(fleet_exhausted)
        self.assertEqual("throttled", adv_ex["status"])
        self.assertIsNone(adv_ex["best_tool"])
        self.assertEqual("codex", adv_ex["next_reset_tool"])
        self.assertEqual(1800.0, adv_ex["next_reset_seconds"])
        # Bare fleet summary carries no signal field: must NEVER fabricate "official".
        self.assertEqual("unsupported", adv_ex["avoid"][0]["source_type"])

        # 2. Real summarize_quota_fleet() (healthy + tight -> ready, bare honesty)
        mixed_entries = [
            {
                "source": "codex",
                "window": "5h",
                "signal": "official",
                "status": "current",
                "used_percent": 85.0,
                "resets_at": (NOW + timedelta(seconds=3600)).isoformat(),
            },
            {
                "source": "claude",
                "window": "5h",
                "signal": "estimate",
                "status": "current",
                "used_percent": 25.0,
                "resets_at": (NOW + timedelta(seconds=7200)).isoformat(),
            },
        ]
        fleet_mixed = quota.summarize_quota_fleet(mixed_entries, now=NOW)
        adv_mix = quota.recommend_next_tool(fleet_mixed)
        self.assertEqual("ready", adv_mix["status"])
        self.assertEqual("claude", adv_mix["best_tool"])
        self.assertEqual(75.0, adv_mix["best_headroom_pct"])
        self.assertEqual("unsupported", adv_mix["recommended"][0]["source_type"])

        # 3. Real summarize_sources() report (preserves official vs estimate vs unsupported vs expired event)
        scan = {
            "claude_events": [
                {
                    "at": (NOW - timedelta(hours=10)).timestamp(),
                    "type": "five_hour",
                    "resets_at": (NOW - timedelta(hours=9)).timestamp(),
                }
            ],
            "claude_official": None,
            "codex_snapshots": [
                snapshot(NOW - timedelta(minutes=10), 40, resets=NOW + timedelta(hours=2)),
                snapshot(NOW, 45, resets=NOW + timedelta(hours=2)),
            ],
            "opencode_events": [
                {
                    "at": (NOW - timedelta(hours=2)).timestamp(),
                    "type": "rate_limit",
                    "provider": "openai",
                    "resets_at": (NOW - timedelta(hours=1)).timestamp(),
                }
            ],
            "antigravity": None,
            "claude_files": 1,
            "codex_files": 1,
            "parsed_files": 2,
        }
        records = [
            {"source": "claude", "ts": (NOW - timedelta(hours=12)).isoformat(),
             "model": "claude-opus-5.5", "request_model": "claude-opus-5-5", "total": 1000},
            {"source": "claude", "ts": (NOW - timedelta(minutes=40)).isoformat(),
             "model": "claude-opus-5.5", "request_model": "claude-opus-5-5", "total": 400},
        ]
        report = quota.summarize_sources(
            ["claude", "codex", "antigravity", "gemini", "opencode", "cline"],
            scan,
            records,
            NOW,
        )
        adv_rep = quota.recommend_next_tool(report, prefer_official=True)
        self.assertEqual("ready", adv_rep["status"])
        self.assertEqual("codex", adv_rep["best_tool"])
        adv_rep_raw = quota.recommend_next_tool(report, prefer_official=False)
        self.assertEqual("claude", adv_rep_raw["best_tool"])
        by_tool = {r["tool"]: r for r in adv_rep["recommended"] + adv_rep["caution"] + adv_rep["avoid"] + adv_rep["unknown"]}
        self.assertEqual("official", by_tool["codex"]["source_type"])
        self.assertEqual("estimate", by_tool["claude"]["source_type"])
        # Expired opencode limit event must be unknown, NOT avoid!
        self.assertIn("opencode", [r["tool"] for r in adv_rep["unknown"]])
        self.assertNotIn("opencode", [r["tool"] for r in adv_rep["avoid"]])
        for missing in ("antigravity", "cline", "gemini"):
            self.assertIn(missing, [r["tool"] for r in adv_rep["unknown"]])

    def test_render_routing_advice_markdown_bilingual_and_cp1252_ascii(self):
        advice = quota.recommend_next_tool({
            "tools": [
                {"tool": "codex", "source_type": "official", "peak_used_pct": 20.0, "reset_seconds": 3660},
                {"tool": "claude", "source_type": "estimate", "peak_used_pct": 80.0, "reset_seconds": 1800},
                {"tool": "opencode", "source_type": "limit_event", "reset_seconds": 0},
                {"tool": "gemini", "source_type": "unsupported"},
            ]
        })
        en = quota.render_routing_advice_markdown(advice, lang="en")
        zh = quota.render_routing_advice_markdown(advice, lang="zh")
        en.encode("cp1252")
        for forbidden in ("\u2013", "\u2192", "\u2014"):
            self.assertNotIn(forbidden, en, msg=f"non-ASCII dash/arrow {forbidden!r} in EN:\n{en}")

        self.assertIn("### Quota Routing Advice", en)
        self.assertIn("**Status:** ready | **Recommended:** codex (80% headroom)", en)
        self.assertIn("| Tier | Tool | Source Type | Peak Used | Next Reset |", en)
        self.assertIn("| recommended | codex | official | 20% | 1h 1m |", en)
        self.assertIn("| caution | claude | estimate | 80% | 30m |", en)
        self.assertIn("| avoid | opencode | limit event | - | now |", en)
        self.assertIn("> No usable quota signal: gemini", en)

        self.assertIn("### 额度派活建议", zh)
        self.assertIn("**状态：** 可用 | **推荐工具：** codex（剩余 80%）", zh)
        self.assertIn("| 建议等级 | 工具 | 数据来源 | 峰值占用 | 下次重置 |", zh)
        self.assertIn("| 推荐 | codex | 官方 | 20% | 1小时 1分 |", zh)
        self.assertIn("| 谨慎 | claude | 估算 | 80% | 30分 |", zh)
        self.assertIn("| 避免 | opencode | 限流事件 | - | 已到期 |", zh)
        self.assertIn("> 无可用额度信号：gemini", zh)

        # Throttled card shows soonest reset countdown (including reset_seconds=0).
        thr = quota.recommend_next_tool({
            "tools": [{"tool": "codex", "source_type": "official", "status": "throttled", "reset_seconds": 0}]
        })
        thr_en = quota.render_routing_advice_markdown(thr, lang="en")
        thr_zh = quota.render_routing_advice_markdown(thr, lang="zh")
        thr_en.encode("cp1252")
        self.assertIn("**Status:** throttled | **Recommended:** - | **Next reset:** codex now", thr_en)
        self.assertIn("**状态：** 全线限流 | **推荐工具：** - | **最快重置：** codex 已到期", thr_zh)

        # Direct passthrough of malformed and raw fleet inputs.
        for bad in (None, [], "bad", 123):
            out_en = quota.render_routing_advice_markdown(bad, lang="en")
            out_zh = quota.render_routing_advice_markdown(bad, lang="zh")
            out_en.encode("cp1252")
            self.assertIn("No comparable quota signals available.", out_en)
            self.assertIn("暂无可用于排序的额度信号。", out_zh)

        for md in (en, zh, thr_en, thr_zh):
            row_lines = [line for line in md.splitlines() if line.startswith("| ") and "---" not in line]
            self.assertGreaterEqual(len(row_lines), 2)
            for line in row_lines:
                self.assertEqual(6, _count_unescaped_pipes(line), msg=f"bad cols: {line!r}")

    def test_render_routing_advice_markdown_red_team_sanitization_and_preservation(self):
        hostile_advice = {
            "schema": "tokens.quota_routing_advice.v1",
            "status": "ready",
            "best_tool": "ToolA\x1b[31m`code`\x9d0;ST_LEAK\x9c/Users/alice/secret",
            "best_headroom_pct": 50.0,
            "recommended": [
                {
                    "tool": (
                        "ToolA\x1b[31m\x1b]8;;file:///Users/alice/secret\x07\x1b]0;osc\x1b\\"
                        "\x9b1m\x9d0;C1_OSC\x9c\x90C1_DCS\x9c\x98C1_SOS\x9c\x9eC1_PM\x9c\x9fC1_APC\x9c"
                        "\x1b(B\u00ad\u061c\u200b\u202e\u2066\ufeff\ufff9\u2028\u2029\r\n"
                        "/Users/alice/My Big Secret Repo/secret.py "
                        "C:\\Program Files\\My.App Data\\secret.log "
                        "C:\\Users\\Alice.Smith\\My Docs\\key.pem "
                        "C:\\Users\\alice\\My Secret File.txt "
                        "\\\\fileserver\\shared folder\\payroll.xlsx "
                        "//server/share/s.txt "
                        "~/secret/cache ~bob/my docs/token.json "
                        "file:/tmp/one.json file:///Users/alice/three.json "
                        "`tick` \\| injected"
                    ),
                    "source_type": "official",
                    "peak_used_pct": 50.0,
                    "reset_seconds": 1800,
                },
                {
                    "tool": "https://example.com/a/b http://example.com/c/d openai/gpt-5 2026-12-29",
                    "source_type": "bogus|injected",
                    "peak_used_pct": 60.0,
                    "reset_seconds": float("nan"),
                },
            ],
            "caution": [],
            "avoid": [],
            "unknown": [
                {"tool": "\x1b[31m\u202e/Users/alice/only_path"},
                {"tool": "Safe\\|`Tool`"},
            ],
        }
        md = quota.render_routing_advice_markdown(hostile_advice, lang="en")
        for canary in (
            "\x1b", "\x9b", "\x9d", "\x90", "\x98", "\x9e", "\x9f", "\x9c", "\x07",
            "\u00ad", "\u061c", "\u200b", "\u202e", "\u2066", "\ufeff", "\ufff9",
            "\u2028", "\u2029", "`",
            "ST_LEAK", "C1_OSC", "C1_DCS", "C1_SOS", "C1_PM", "C1_APC", "(B",
            "alice", "bob", "Big", "Secret", "Repo", "secret.py",
            "Program", "Files", "My.App", "Data", "secret.log",
            "Alice.Smith", "Docs", "key.pem", "File.txt",
            "fileserver", "shared", "folder", "payroll",
            "server", "share", "s.txt", "token.json",
            "one.json", "three.json", "only_path",
            "bogus",
        ):
            self.assertNotIn(canary, md, msg=f"canary {canary!r} leaked in:\n{md}")

        self.assertIn("https://example.com/a/b", md)
        self.assertIn("http://example.com/c/d", md)
        self.assertIn("openai/gpt-5", md)
        self.assertIn("2026-12-29", md)
        self.assertIn("ToolA tick \\\\\\| injected", md)
        self.assertIn("Safe\\\\\\|Tool", md)
        self.assertIn("| unsupported | 60% | - |", md)

        row_lines = [line for line in md.splitlines() if line.startswith("| ") and "---" not in line]
        self.assertEqual(3, len(row_lines))
        for line in row_lines:
            self.assertEqual(6, _count_unescaped_pipes(line), msg=f"bad cols: {line!r}")

    def test_render_routing_advice_markdown_redos_20kb_and_50kb(self):
        import time

        for size_tag, size in (("20kb", 20000), ("50kb", 50000)):
            payloads = [
                "\x1b[" + "1;" * (size // 2),
                "\x1b]" + "a" * size,
                "\x1bP" + "x" * size,
                "\x9d" + "a" * size,
                "/Users/" + "a/b " * (size // 4),
                "C:\\" + "dir\\" * (size // 4),
                "C:\\" + "a.b " * (size // 4),
                "C:\\" + "a.b c\\" * (size // 6),
                "file:" + "a" * size,
                "//" + "a/" * (size // 2),
                "\\\\" + "a\\" * (size // 2),
                "\u202e" * size,
                "a\\|`b" * (size // 4),
            ]
            for idx, payload in enumerate(payloads):
                advice = {
                    "schema": "tokens.quota_routing_advice.v1",
                    "status": "ready",
                    "best_tool": payload,
                    "best_headroom_pct": 90.0,
                    "recommended": [
                        {"tool": payload, "source_type": "estimate", "peak_used_pct": 10.0, "reset_seconds": 60},
                    ],
                    "caution": [],
                    "avoid": [],
                    "unknown": [],
                }
                t0 = time.monotonic()
                md = quota.render_routing_advice_markdown(advice, lang="en")
                elapsed = time.monotonic() - t0
                self.assertLess(elapsed, 0.5, msg=f"{size_tag} payload {idx} took {elapsed:.3f}s")
                row_lines = [line for line in md.splitlines() if line.startswith("| ") and "---" not in line]
                self.assertEqual(2, len(row_lines), msg=f"{size_tag} payload {idx} rows:\n{md}")
                for line in row_lines:
                    self.assertEqual(6, _count_unescaped_pipes(line), msg=f"bad cols for {size_tag} payload {idx}")

    def test_quota_module_cold_import_stays_lightweight(self):
        import subprocess
        env = dict(os.environ, PYTHONPATH=str(SRC))
        proc = subprocess.run(
            [
                sys.executable,
                "-c",
                (
                    "import sys, tokens_cli.quota; "
                    "heavy = {'statistics', 'shutil', 'subprocess', 'urllib', 'tempfile'}; "
                    "loaded = sorted(heavy & set(sys.modules)); "
                    "assert not loaded, f'heavy top-level imports leaked: {loaded}'"
                ),
            ],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(0, proc.returncode, msg=proc.stderr or proc.stdout)

    def test_r165_dotted_posix_dir_and_unterminated_csi_eof(self):
        advice = quota.recommend_next_tool(
            {
                "tools": [
                    {
                        "tool": "/Users/alice smith/My.App v1/sub dir/secret.json openai/gpt-5",
                        "source_type": "official",
                        "peak_used_pct": 20.0,
                    },
                    {
                        "tool": "codex \x1b[31;42",
                        "source_type": "estimate",
                        "peak_used_pct": 40.0,
                    },
                    {
                        "tool": "/Users/John Doe/my file.txt openai/gpt-5",
                        "source_type": "estimate",
                        "peak_used_pct": 50.0,
                    },
                ]
            }
        )
        md = quota.render_routing_advice_markdown(advice, lang="en")
        md.encode("cp1252")
        for leaked in ("alice", "My.App", "v1", "sub dir", "secret.json", "John Doe", "my file.txt", "31;42", "\x1b"):
            self.assertNotIn(leaked, md, md)
        self.assertIn("openai/gpt-5", md, md)


class OfficialBatchBudgetTests(unittest.TestCase):
    """Contracts for quota_official.estimate_safe_batch_budget and render_batch_budget_markdown."""

    @staticmethod
    def _assert_no_neg_zero(testcase, obj, path="$"):
        import math
        if isinstance(obj, float):
            testcase.assertFalse(
                obj == 0.0 and math.copysign(1.0, obj) < 0.0,
                msg=f"negative zero found at {path}",
            )
        elif isinstance(obj, dict):
            for key, val in obj.items():
                OfficialBatchBudgetTests._assert_no_neg_zero(testcase, val, f"{path}.{key}")
        elif isinstance(obj, (list, tuple)):
            for idx, val in enumerate(obj):
                OfficialBatchBudgetTests._assert_no_neg_zero(testcase, val, f"{path}[{idx}]")

    def test_batch_budget_schema_validation_and_purity(self):
        import copy
        from tokens_cli import quota_official

        self.assertEqual(
            "tokens.official_batch_budget.v1",
            quota_official.OFFICIAL_BATCH_BUDGET_SCHEMA,
        )

        sample = {
            "windows": {
                "five_hour": {
                    "used_percentage": 40.0,
                    "resets_at": (NOW + timedelta(hours=2)).isoformat(),
                },
                "seven_day": {
                    "used_percentage": 30.0,
                    "resets_at": (NOW + timedelta(days=4)).isoformat(),
                },
            }
        }
        snapshot_in = copy.deepcopy(sample)
        res = quota_official.estimate_safe_batch_budget(sample, now=NOW)
        self.assertEqual(snapshot_in, sample)
        self.assertEqual("tokens.official_batch_budget.v1", res["schema"])
        self.assertEqual("go", res["verdict"])
        self.assertEqual("full", res["recommended_parallelism"])
        self.assertEqual(15.0, res["safety_margin_pct"])
        self.assertEqual(85.0, res["safe_ceiling_pct"])
        self.assertEqual("five_hour", res["binding_window"])
        self.assertEqual("5h", res["binding_label"])
        self.assertEqual(45.0, res["usable_headroom_pct"])
        self.assertEqual(22.5, res["safe_hourly_budget_pct"])
        self.assertEqual(2, res["active_windows"])
        self.assertEqual(0, res["expired_windows"])
        self.assertEqual(0, res["unusable_windows"])
        json.dumps(res, allow_nan=False)
        self._assert_no_neg_zero(self, res)

        # Invalid safety_margin_pct values raise ValueError.
        for idx, bad_margin in enumerate((
            True,
            False,
            float("nan"),
            float("inf"),
            float("-inf"),
            "15",
            None,
            [],
            -0.1,
            100.0,
            105,
            99.95,
            10 ** 400,
            10 ** 5000,
        )):
            with self.assertRaises(ValueError, msg=f"bad_margin case {idx} ({type(bad_margin).__name__})"):
                quota_official.estimate_safe_batch_budget(
                    sample,
                    safety_margin_pct=bad_margin,
                    now=NOW,
                )

        # Valid boundaries: 0.0, -0.0, 99.9.
        zero_m = quota_official.estimate_safe_batch_budget(
            sample, safety_margin_pct=-0.0, now=NOW
        )
        self.assertEqual(0.0, zero_m["safety_margin_pct"])
        self.assertEqual(100.0, zero_m["safe_ceiling_pct"])
        self._assert_no_neg_zero(self, zero_m)

        high_m = quota_official.estimate_safe_batch_budget(
            sample, safety_margin_pct=99.9, now=NOW
        )
        self.assertEqual(99.9, high_m["safety_margin_pct"])
        self.assertEqual(0.1, high_m["safe_ceiling_pct"])
        self.assertEqual("pause", high_m["verdict"])
        self.assertEqual("pause", high_m["recommended_parallelism"])

    def test_batch_budget_decisions_boundaries_and_tie_breaking(self):
        from tokens_cli import quota_official

        # 1. go -> full (usable 15.1 > 15.0, elapsed 80% -> projected 87.4% safe)
        go_res = quota_official.estimate_safe_batch_budget(
            [
                {
                    "window_key": "five_hour",
                    "window": "5h",
                    "utilization": 69.9,
                    "resets_at": (NOW + timedelta(hours=1)).isoformat(),
                    "window_seconds": 5 * 3600,
                }
            ],
            safety_margin_pct=15.0,
            now=NOW,
        )
        self.assertEqual("go", go_res["verdict"])
        self.assertEqual("full", go_res["recommended_parallelism"])
        self.assertEqual(15.1, go_res["usable_headroom_pct"])

        # 2. throttle + usable == 15.0 (elapsed 80% -> projected 87.5% safe) -> reduced
        red_edge = quota_official.estimate_safe_batch_budget(
            [
                {
                    "window_key": "five_hour",
                    "window": "5h",
                    "utilization": 70.0,
                    "resets_at": (NOW + timedelta(hours=1)).isoformat(),
                    "window_seconds": 5 * 3600,
                }
            ],
            safety_margin_pct=15.0,
            now=NOW,
        )
        self.assertEqual("throttle", red_edge["verdict"])
        self.assertEqual("reduced", red_edge["recommended_parallelism"])
        self.assertEqual(15.0, red_edge["usable_headroom_pct"])

        # 3. throttle + usable == 5.0 -> serial
        serial_edge = quota_official.estimate_safe_batch_budget(
            [
                {
                    "window_key": "five_hour",
                    "window": "5h",
                    "utilization": 80.0,
                    "resets_at": (NOW + timedelta(hours=2)).isoformat(),
                    "window_seconds": 5 * 3600,
                }
            ],
            safety_margin_pct=15.0,
            now=NOW,
        )
        self.assertEqual("throttle", serial_edge["verdict"])
        self.assertEqual("serial", serial_edge["recommended_parallelism"])
        self.assertEqual(5.0, serial_edge["usable_headroom_pct"])

        # 4. throttle + risk_level == high (high projection) even with wide headroom -> serial
        high_risk = quota_official.estimate_safe_batch_budget(
            [
                {
                    "window_key": "five_hour",
                    "window": "5h",
                    "utilization": 50.0,
                    "resets_at": (NOW + timedelta(hours=4)).isoformat(),
                    "window_seconds": 5 * 3600,
                }
            ],
            safety_margin_pct=15.0,
            now=NOW,
        )
        self.assertEqual("throttle", high_risk["verdict"])
        self.assertEqual("serial", high_risk["recommended_parallelism"])
        self.assertEqual("high", high_risk["windows"][0]["risk_level"])

        # 5. pause when used == safe_ceiling_pct
        pause_ceil = quota_official.estimate_safe_batch_budget(
            [
                {
                    "window_key": "seven_day",
                    "window": "week",
                    "utilization": 85.0,
                    "resets_at": (NOW + timedelta(days=2)).isoformat(),
                    "window_seconds": 7 * 86400,
                }
            ],
            safety_margin_pct=15.0,
            now=NOW,
        )
        self.assertEqual("pause", pause_ceil["verdict"])
        self.assertEqual("pause", pause_ceil["recommended_parallelism"])
        self.assertEqual(0.0, pause_ceil["usable_headroom_pct"])

        # 6. Cap safe_hourly_budget_pct at MAX_PROJECTED_UTILIZATION_PCT for tiny remaining time.
        tiny_rem = quota_official.estimate_safe_batch_budget(
            [
                {
                    "window_key": "five_hour",
                    "window": "5h",
                    "utilization": 10.0,
                    "resets_at": (NOW + timedelta(seconds=10)).isoformat(),
                    "window_seconds": 5 * 3600,
                }
            ],
            now=NOW,
        )
        self.assertEqual(
            quota_official.MAX_PROJECTED_UTILIZATION_PCT,
            tiny_rem["safe_hourly_budget_pct"],
        )

        # 7. Deterministic tie-breaking: shorter remaining_seconds beats None, then window_key.
        tied = quota_official.estimate_safe_batch_budget(
            [
                {"window_key": "z_no_reset", "window": "z", "utilization": 30.0},
                {
                    "window_key": "b_later",
                    "window": "b",
                    "utilization": 30.0,
                    "resets_at": (NOW + timedelta(hours=4)).isoformat(),
                },
                {
                    "window_key": "a_sooner",
                    "window": "a",
                    "utilization": 30.0,
                    "resets_at": (NOW + timedelta(hours=2)).isoformat(),
                },
                {
                    "window_key": "c_sooner_tie",
                    "window": "c",
                    "utilization": 30.0,
                    "resets_at": (NOW + timedelta(hours=2)).isoformat(),
                },
            ],
            now=NOW,
        )
        self.assertEqual(
            ["a_sooner", "c_sooner_tie", "b_later", "z_no_reset"],
            [w["window_key"] for w in tied["windows"]],
        )
        self.assertEqual("a_sooner", tied["binding_window"])

    def test_batch_budget_honesty_with_expired_unusable_and_malformed_inputs(self):
        from tokens_cli import quota_official

        for empty in (None, {}, [], "bad", 42, True, {"windows": "bad"}):
            res = quota_official.estimate_safe_batch_budget(empty, now=NOW)
            self.assertEqual("unknown", res["verdict"])
            self.assertEqual("unknown", res["recommended_parallelism"])
            self.assertIsNone(res["binding_window"])
            self.assertIsNone(res["binding_label"])
            self.assertIsNone(res["usable_headroom_pct"])
            self.assertIsNone(res["safe_hourly_budget_pct"])
            self.assertEqual(0, res["active_windows"])
            json.dumps(res, allow_nan=False)

        mixed_bad = {
            "windows": [
                {
                    "window_key": "stale_win",
                    "status": "stale",
                    "utilization": 90.0,
                    "resets_at": (NOW + timedelta(hours=2)).isoformat(),
                },
                {
                    "window_key": "past_win",
                    "status": "current",
                    "utilization": 70.0,
                    "resets_at": NOW.isoformat(),
                },
                {"window_key": "missing_pct", "resets_at": (NOW + timedelta(hours=2)).isoformat()},
                {"window_key": "nan_pct", "utilization": float("nan")},
                {"window_key": "inf_pct", "utilization": float("inf")},
                {"window_key": "bool_pct", "utilization": True},
                {"window_key": "huge_400", "utilization": 10 ** 400},
                {"window_key": "huge_5000", "utilization": 10 ** 5000},
                "not-a-dict",
            ]
        }
        res_bad = quota_official.estimate_safe_batch_budget(mixed_bad, now=NOW)
        self.assertEqual("unknown", res_bad["verdict"])
        self.assertEqual("unknown", res_bad["recommended_parallelism"])
        self.assertEqual(0, res_bad["active_windows"])
        self.assertEqual(2, res_bad["expired_windows"])
        self.assertEqual(6, res_bad["unusable_windows"])
        self.assertEqual([], res_bad["windows"])
        json.dumps(res_bad, allow_nan=False)
        self._assert_no_neg_zero(self, res_bad)

        # Bad now value must not crash or invent remaining hours.
        bad_now = quota_official.estimate_safe_batch_budget(
            [
                {
                    "window_key": "five_hour",
                    "utilization": 20.0,
                    "resets_at": (NOW + timedelta(hours=2)).isoformat(),
                }
            ],
            now=10 ** 400,
        )
        self.assertEqual("go", bad_now["verdict"])
        self.assertIsNone(bad_now["safe_hourly_budget_pct"])
        json.dumps(bad_now, allow_nan=False)

    def test_render_batch_budget_markdown_bilingual_cp1252_and_empty(self):
        import copy
        from tokens_cli import quota_official

        summary = {
            "windows": [
                {
                    "window_key": "five_hour",
                    "window": "5h",
                    "used_percent": 42.0,
                    "resets_at": (NOW + timedelta(hours=2)).isoformat(),
                    "window_minutes": 300,
                },
                {
                    "window_key": "seven_day",
                    "window": "week",
                    "used_percent": 80.0,
                    "resets_at": (NOW + timedelta(days=2)).isoformat(),
                    "window_minutes": 10080,
                },
                {
                    "window_key": "old_win",
                    "window": "old",
                    "status": "expired",
                    "used_percent": 99.0,
                },
                {
                    "window_key": "empty_win",
                    "window": "empty",
                    "used_percent": None,
                },
            ]
        }
        budget = quota_official.estimate_safe_batch_budget(summary, now=NOW)
        snap = copy.deepcopy(budget)
        en = quota_official.render_batch_budget_markdown(budget, lang="en")
        zh = quota_official.render_batch_budget_markdown(budget, lang="zh")
        self.assertEqual(snap, budget)

        # EN must be strictly pure ASCII / cp1252 safe.
        en.encode("cp1252")
        for forbidden in ("\u2013", "\u2014", "\u2192"):
            self.assertNotIn(forbidden, en, en)
        self.assertIn("### Official Quota Batch Budget", en)
        self.assertIn("**Verdict:** throttle | **Parallelism:** serial", en)
        self.assertIn("| Window | Used | Usable | Safe Rate/hr | Projected | Risk | Verdict |", en)
        self.assertIn("Skipped 1 expired window(s) and 1 unusable window(s)", en)
        self.assertNotIn("99.0%", en)

        self.assertIn("### 官方配额批处理预算", zh)
        self.assertIn("**结论：** 限速 | **并发建议：** 串行", zh)
        self.assertIn("| 窗口 | 已用 | 可用余量 | 安全速率/小时 | 预计结束 | 风险 | 结论 |", zh)
        self.assertIn("已跳过 1 个过期窗口、1 个不可用窗口", zh)

        for md in (en, zh):
            row_lines = [line for line in md.splitlines() if line.startswith("| ") and "---" not in line]
            self.assertEqual(3, len(row_lines))
            for line in row_lines:
                self.assertEqual(8, _count_unescaped_pipes(line), msg=f"bad cols: {line!r}")

        # Empty / malformed inputs render NO empty Markdown table.
        for bad in (None, [], "bad", 123, True, {}, {"windows": []}, {"windows": ["x"]}):
            out_en = quota_official.render_batch_budget_markdown(bad, lang="en")
            out_zh = quota_official.render_batch_budget_markdown(bad, lang="zh")
            out_en.encode("cp1252")
            self.assertNotIn("| --- |", out_en)
            self.assertNotIn("| --- |", out_zh)
            self.assertIn("**Binding:** -", out_en)
            self.assertIn("No active official quota windows available", out_en)
            self.assertIn("暂无活跃的官方配额窗口", out_zh)

        # Hostile numeric/enum values degrade safely without crashing.
        nasty = {
            "verdict": "bogus|injected",
            "recommended_parallelism": "evil\nline",
            "binding_label": 10 ** 5000,
            "usable_headroom_pct": float("nan"),
            "safe_hourly_budget_pct": 10 ** 400,
            "safety_margin_pct": float("inf"),
            "safe_ceiling_pct": -0.0,
            "expired_windows": 10 ** 5000,
            "unusable_windows": True,
            "windows": [
                {
                    "label": 10 ** 5000,
                    "used_pct": -0.0,
                    "usable_headroom_pct": float("nan"),
                    "safe_hourly_budget_pct": float("-inf"),
                    "projected_end_pct": 10 ** 400,
                    "risk_level": "bad|risk",
                    "verdict": "bad|verdict",
                }
            ],
        }
        nasty_en = quota_official.render_batch_budget_markdown(nasty, lang="en")
        nasty_en.encode("cp1252")
        for forbidden in ("bogus", "evil", "bad|risk", "bad|verdict", "NaN", "Infinity", "-0.0"):
            self.assertNotIn(forbidden, nasty_en, nasty_en)
        self.assertIn("| - | 0.0% | - | - | - | unknown | unknown |", nasty_en)

    def test_batch_budget_red_team_sanitizer_and_redos_50kb(self):
        import time
        from tokens_cli import quota_official

        hostile = {
            "verdict": "go",
            "recommended_parallelism": "full",
            "binding_label": (
                "Win\x1b[31;42\x1b]8;;file:///Users/alice/s\x07\x1b]0;o\x1b\\"
                "\x9b1m\x9d0;C1_OSC\x9c\x90C1_DCS\x9c\x98C1_SOS\x9c\x9eC1_PM\x9c\x9fC1_APC\x9c"
                "\x1b(B\u00ad\u061c\u200b\u202e\u2066\ufeff\ufff9\U0001bca0\U000e0001"
                "\u2028\u2029\r\n`tick` \\| injected"
            ),
            "usable_headroom_pct": 50.0,
            "safe_hourly_budget_pct": 10.0,
            "safety_margin_pct": 15.0,
            "safe_ceiling_pct": 85.0,
            "windows": [
                {
                    "label": (
                        "C:\\Program Files (x86)\\My.App v2\\secret.log "
                        "C:\\Program Files (x86) "
                        "/opt/My.App v2 "
                        "/opt/Node.js Projects "
                        "C:\\dev\\Node.js Projects\\secret.env "
                        "(/Users/alice/a.txt) "
                        "\\\\fileserver\\shared folder\\payroll.xlsx "
                        "//server/share/s.txt "
                        "~alice/my docs/key.pem "
                        "file:///Users/alice/three.json "
                        "\\| col_safe"
                    ),
                    "used_pct": 35.0,
                    "usable_headroom_pct": 50.0,
                    "safe_hourly_budget_pct": 10.0,
                    "projected_end_pct": 70.0,
                    "risk_level": "safe",
                    "verdict": "go",
                },
                {
                    "label": "https://example.com/a/b openai/gpt-5 2026/12/29 and/or \x1b(",
                    "used_pct": 20.0,
                    "usable_headroom_pct": 65.0,
                    "safe_hourly_budget_pct": 12.0,
                    "projected_end_pct": 40.0,
                    "risk_level": "safe",
                    "verdict": "go",
                },
            ],
        }
        md = quota_official.render_batch_budget_markdown(hostile, lang="en")
        md.encode("cp1252")
        for canary in (
            "\x1b", "\x9b", "\x9d", "\x90", "\x98", "\x9e", "\x9f", "\x9c", "\x07",
            "\u00ad", "\u061c", "\u200b", "\u202e", "\u2066", "\ufeff", "\ufff9",
            "\U0001bca0", "\U000e0001", "\u2028", "\u2029", "`",
            "31;42", "C1_OSC", "C1_DCS", "C1_SOS", "C1_PM", "C1_APC", "(B",
            "Program", "Files", "x86", "My.App", "v2", "secret.log",
            "Node.js", "Projects", "secret.env", "alice", "a.txt",
            "fileserver", "shared", "folder", "payroll", "server", "share", "s.txt",
            "key.pem", "three.json",
        ):
            self.assertNotIn(canary, md, msg=f"canary {canary!r} leaked in:\n{md}")

        self.assertIn("| https://example.com/a/b openai/gpt-5 2026/12/29 and/or |", md, md)
        for preserved in (
            "https://example.com/a/b",
            "openai/gpt-5",
            "2026/12/29",
            "and/or",
            "\\\\\\| injected",
            "\\\\\\| col_safe",
        ):
            self.assertIn(preserved, md, msg=f"missing preserved {preserved!r} in:\n{md}")

        row_lines = [line for line in md.splitlines() if line.startswith("| ") and "---" not in line]
        self.assertEqual(3, len(row_lines))
        for line in row_lines:
            self.assertEqual(8, _count_unescaped_pipes(line), msg=f"bad cols: {line!r}")

        size = 50000
        payloads = [
            "\x1b[" + "1;" * (size // 2),
            "\x1b]" + "a" * size,
            "\x1bP" + "x" * size,
            "\x9d" + "a" * size,
            "\x90" + "b" * size,
            "/Users/" + "a/b " * (size // 4),
            "C:\\" + "dir\\" * (size // 4),
            "C:\\" + "a " * (size // 2),
            "C:\\" + "a.b c\\" * (size // 6),
            "file:" + "a" * size,
            "//" + "a/" * (size // 2),
            "\\\\" + "a\\" * (size // 2),
            "\u202e" * size,
            "a\\|`b" * (size // 4),
        ]
        for idx, payload in enumerate(payloads):
            card = {
                "verdict": "go",
                "recommended_parallelism": "full",
                "binding_label": payload,
                "windows": [
                    {
                        "label": payload,
                        "used_pct": 10.0,
                        "usable_headroom_pct": 75.0,
                        "risk_level": "safe",
                        "verdict": "go",
                    }
                ],
            }
            t0 = time.monotonic()
            out = quota_official.render_batch_budget_markdown(card, lang="en")
            elapsed = time.monotonic() - t0
            self.assertLess(elapsed, 0.5, msg=f"payload {idx} took {elapsed:.3f}s")
            rows = [line for line in out.splitlines() if line.startswith("| ") and "---" not in line]
            self.assertEqual(2, len(rows))
            for line in rows:
                self.assertEqual(8, _count_unescaped_pipes(line), msg=f"bad cols for payload {idx}")

    def test_quota_official_cold_import_stays_lightweight(self):
        import subprocess
        env = dict(os.environ, PYTHONPATH=str(SRC))
        proc = subprocess.run(
            [
                sys.executable,
                "-c",
                (
                    "import sys, tokens_cli.quota_official; "
                    "heavy = {"
                    "'tokens_cli.readers', 'tokens_cli.quota', "
                    "'subprocess', 'urllib', 'shutil', 'tempfile', "
                    "'hashlib', 'calendar', 'unicodedata'"
                    "}; "
                    "loaded = sorted(heavy & set(sys.modules)); "
                    "assert not loaded, f'heavy imports leaked: {loaded}'"
                ),
            ],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(0, proc.returncode, msg=proc.stderr or proc.stdout)

    def test_r169_connector_filename_and_lowercase_js_dir_redaction(self):
        from tokens_cli import quota_official

        for raw in (
            "/Users/alice/notes with spaces.md",
            r"C:\Users\alice\notes with spaces.md",
            "/Users/alice/docs/my notes with spaces.md",
            r"\\server\share\notes with spaces.md",
            "~/notes with spaces.md",
            "file:///Users/alice/notes with spaces.md",
            r"C:\Users\alice\Node.js projects",
        ):
            with self.subTest(raw=raw):
                self.assertEqual("-", quota_official._md_cell(raw, fallback="-"))
        self.assertEqual(
            "https://example.com/ok report.txt",
            quota_official._md_cell("/Users/alice/docs https://example.com/ok report.txt", fallback="-"),
        )
        self.assertIn(
            "notes.md",
            quota_official._md_cell("see /Users/alice/a.txt and notes.md", fallback="-"),
        )
        for raw, expected in (
            ("err /opt/Node.js Projects/app.js and zhipu/glm-5.4", "err and zhipu/glm-5.4"),
            ("err /opt/Node.js Projects/app.js and 2026/12/29", "err and 2026/12/29"),
            ("err /opt/Node.js Projects/app.js and/or zhipu/glm-5.4", "err and/or zhipu/glm-5.4"),
            ("see /Users/alice/docs and openai/gpt-5 or zhipu/glm-5.4", "see and openai/gpt-5 or zhipu/glm-5.4"),
            ("see /Users/alice/docs and and/or fallback", "see and and/or fallback"),
        ):
            with self.subTest(raw=raw):
                self.assertEqual(expected, quota_official._md_cell(raw, fallback="-"))


class QuotaCliSurfaceTests(unittest.TestCase):
    """CLI tests for `tokens quota --route / --batch-budget / --markdown`."""

    @staticmethod
    def _sample_report(include_official=True):
        entries = []
        if include_official:
            entries.extend([
                {
                    "source": "codex",
                    "group": "plus",
                    "window": "5h",
                    "window_minutes": 300,
                    "used_percent": 30.0,
                    "resets_at": (NOW + timedelta(hours=2)).isoformat(),
                    "observed_at": NOW.isoformat(),
                    "signal": "official",
                    "status": "current",
                    "pace": None,
                },
                {
                    "source": "claude",
                    "group": None,
                    "window": "5h",
                    "window_minutes": 300,
                    "used_percent": 20.0,
                    "resets_at": (NOW + timedelta(hours=3)).isoformat(),
                    "observed_at": NOW.isoformat(),
                    "signal": "official",
                    "status": "current",
                    "pace": None,
                },
            ])
        else:
            entries.append({
                "source": "claude",
                "group": None,
                "window": "5h",
                "window_minutes": 300,
                "used_percent": 25.0,
                "resets_at": (NOW + timedelta(hours=3)).isoformat(),
                "observed_at": NOW.isoformat(),
                "signal": "estimate",
                "status": "current",
                "pace": None,
            })
        entries.append({
            "source": "opencode",
            "group": None,
            "window": None,
            "window_minutes": None,
            "used_percent": None,
            "resets_at": None,
            "observed_at": NOW.isoformat(),
            "signal": "none",
            "status": "unavailable",
            "pace": None,
        })
        return {
            "generated_at": NOW.isoformat(),
            "timezone": "UTC",
            "sources": ["claude", "codex", "opencode"],
            "unsupported": [],
            "entries": entries,
            "fleet_summary": quota.summarize_quota_fleet(entries, now=NOW),
        }

    def _run(self, argv, report):
        from tokens_cli import cli
        out = io.StringIO()
        err = io.StringIO()
        with (
            mock.patch("tokens_cli.cli.source_registry.resolve", return_value=(["claude", "codex", "opencode"], [], [], False)),
            mock.patch("tokens_cli.cli.quota.collect", return_value=report),
            mock.patch("sys.stdout", out),
            mock.patch("sys.stderr", err),
        ):
            rc = cli.main(argv)
        return rc, out.getvalue(), err.getvalue()

    def _run_cp1252(self, argv, report):
        from tokens_cli import cli
        raw = io.BytesIO()
        pipe = io.TextIOWrapper(raw, encoding="cp1252", errors="strict")
        err = io.StringIO()
        with (
            mock.patch("tokens_cli.cli.source_registry.resolve", return_value=(["claude", "codex", "opencode"], [], [], False)),
            mock.patch("tokens_cli.cli.quota.collect", return_value=report),
            mock.patch("sys.stdout", pipe),
            mock.patch("sys.stderr", err),
        ):
            rc = cli.main(argv)
        pipe.flush()
        return rc, raw.getvalue().decode("cp1252"), err.getvalue()

    def test_extract_official_windows_excludes_non_official(self):
        report = self._sample_report(include_official=False)
        self.assertEqual([], quota.extract_official_windows_for_budget(report))
        full = self._sample_report(include_official=True)
        full["entries"].append({
            "source": "gemini",
            "window": "daily",
            "window_minutes": 1440,
            "used_percent": 10.0,
            "signal": "estimate",
            "status": "current",
        })
        extracted = quota.extract_official_windows_for_budget(full)
        self.assertEqual(2, len(extracted))
        self.assertEqual({"codex", "claude"}, {item["source"] for item in extracted})
        self.assertTrue(all(item["signal"] == "official" for item in extracted))

    def test_quota_route_json_markdown_plain_and_exclude(self):
        report = self._sample_report(include_official=True)
        rc, out, err = self._run(["quota", "--route", "--json"], report)
        self.assertEqual(0, rc, err)
        data = json.loads(out)
        self.assertEqual("tokens.quota_routing_advice.v1", data["schema"])
        self.assertEqual("ready", data["status"])
        self.assertEqual("claude", data["best_tool"])

        rc, out, err = self._run(["quota", "--route", "--exclude", "claude,opencode", "--json"], report)
        self.assertEqual(0, rc, err)
        excluded_data = json.loads(out)
        self.assertEqual("codex", excluded_data["best_tool"])
        self.assertEqual(["claude", "opencode"], excluded_data["excluded"])

        rc, out_md_en, err = self._run(["quota", "--route", "--markdown", "--lang", "en"], report)
        self.assertEqual(0, rc, err)
        self.assertIn("### Quota Routing Advice", out_md_en)
        out_md_en.encode("cp1252")

        rc, out_md_zh, err = self._run(["quota", "--route", "--markdown", "--lang", "zh"], report)
        self.assertEqual(0, rc, err)
        self.assertIn("### 额度派活建议", out_md_zh)

        rc, out_txt_en, err = self._run(["quota", "--route", "--lang", "en"], report)
        self.assertEqual(0, rc, err)
        self.assertIn("Quota Routing Advice", out_txt_en)
        self.assertIn("Recommended: claude", out_txt_en)
        out_txt_en.encode("cp1252")

        rc, out_txt_zh, err = self._run(["quota", "--route", "--lang", "zh"], report)
        self.assertEqual(0, rc, err)
        self.assertIn("额度派活建议", out_txt_zh)

    def test_quota_batch_budget_official_only_and_safety_margin(self):
        report_official = self._sample_report(include_official=True)
        rc, out, err = self._run(["quota", "--batch-budget", "--safety-margin", "20", "--json"], report_official)
        self.assertEqual(0, rc, err)
        budget = json.loads(out)
        self.assertEqual("tokens.official_batch_budget.v1", budget["schema"])
        self.assertEqual(20.0, budget["safety_margin_pct"])
        self.assertEqual(80.0, budget["safe_ceiling_pct"])
        self.assertEqual(2, budget["active_windows"])
        self.assertEqual("go", budget["verdict"])

        # Estimate-only report must never invent official windows!
        report_est = self._sample_report(include_official=False)
        rc, out_est, err = self._run(["quota", "--batch-budget", "--json"], report_est)
        self.assertEqual(0, rc, err)
        est_budget = json.loads(out_est)
        self.assertEqual("unknown", est_budget["verdict"])
        self.assertEqual("unknown", est_budget["recommended_parallelism"])
        self.assertEqual(0, est_budget["active_windows"])
        self.assertEqual([], est_budget["windows"])

        rc, out_md_en, err = self._run(["quota", "--batch-budget", "--markdown", "--lang", "en"], report_official)
        self.assertEqual(0, rc, err)
        self.assertIn("### Official Quota Batch Budget", out_md_en)
        out_md_en.encode("cp1252")

        rc, out_md_zh, err = self._run(["quota", "--batch-budget", "--markdown", "--lang", "zh"], report_official)
        self.assertEqual(0, rc, err)
        self.assertIn("### 官方配额批处理预算", out_md_zh)

        rc, out_txt_en, err = self._run(["quota", "--batch-budget", "--lang", "en"], report_official)
        self.assertEqual(0, rc, err)
        self.assertIn("Official Quota Batch Budget", out_txt_en)
        out_txt_en.encode("cp1252")

        rc, out_txt_zh, err = self._run(["quota", "--batch-budget", "--lang", "zh"], report_official)
        self.assertEqual(0, rc, err)
        self.assertIn("官方配额批处理预算", out_txt_zh)

    def test_quota_fleet_markdown(self):
        report = self._sample_report(include_official=True)
        rc, out_en, err = self._run(["quota", "--markdown", "--lang", "en"], report)
        self.assertEqual(0, rc, err)
        self.assertIn("### Quota Fleet Summary", out_en)

        rc, out_zh, err = self._run(["quota", "--markdown", "--lang", "zh"], report)
        self.assertEqual(0, rc, err)
        self.assertIn("### 配额舰队总览", out_zh)

    def test_quota_flag_conflicts_and_validation_en_zh(self):
        from tokens_cli import cli

        cases = (
            (["quota", "--route", "--batch-budget", "--lang", "en"], "--route and --batch-budget"),
            (["quota", "--route", "--batch-budget", "--lang", "zh"], "--route 和 --batch-budget"),
            (["quota", "--json", "--markdown", "--lang", "en"], "--json and --markdown"),
            (["quota", "--route", "--json", "--markdown", "--lang", "zh"], "--json 和 --markdown"),
            (["quota", "--exclude", "codex", "--lang", "en"], "--exclude requires quota --route"),
            (["quota", "--exclude", "codex", "--lang", "zh"], "--exclude 只能用于 quota --route"),
            (["quota", "--safety-margin", "20", "--lang", "en"], "--safety-margin requires quota --batch-budget"),
            (["quota", "--safety-margin", "20", "--lang", "zh"], "--safety-margin 只能用于 quota --batch-budget"),
            (["quota", "--batch-budget", "--safety-margin", "nan", "--lang", "en"], "between 0 and 99.9"),
            (["quota", "--batch-budget", "--safety-margin", "inf", "--lang", "en"], "between 0 and 99.9"),
            (["quota", "--batch-budget", "--safety-margin", "-1", "--lang", "en"], "between 0 and 99.9"),
            (["quota", "--batch-budget", "--safety-margin", "100", "--lang", "en"], "between 0 and 99.9"),
            (["quota", "--batch-budget", "--safety-margin", "100", "--lang", "zh"], "0 到 99.9"),
            (["doctor", "--route", "--lang", "en"], "--route requires quota"),
            (["doctor", "--batch-budget", "--lang", "en"], "--batch-budget requires quota"),
            (["doctor", "--markdown", "--lang", "en"], "doctor --paths, doctor --ccr, quota, or digest --compare"),
        )
        for argv, needle in cases:
            with self.subTest(argv=argv):
                err = io.StringIO()
                with mock.patch("sys.stderr", err), self.assertRaises(SystemExit) as caught:
                    cli.main(argv)
                self.assertEqual(2, caught.exception.code)
                self.assertIn(needle, err.getvalue())

    def test_quota_cli_cp1252_pipe_safety_en_and_zh(self):
        report = self._sample_report(include_official=True)
        for argv in (
            ["quota", "--route", "--lang", "en"],
            ["quota", "--route", "--lang", "zh"],
            ["quota", "--route", "--markdown", "--lang", "en"],
            ["quota", "--route", "--markdown", "--lang", "zh"],
            ["quota", "--batch-budget", "--lang", "en"],
            ["quota", "--batch-budget", "--lang", "zh"],
            ["quota", "--batch-budget", "--markdown", "--lang", "en"],
            ["quota", "--batch-budget", "--markdown", "--lang", "zh"],
            ["quota", "--markdown", "--lang", "en"],
            ["quota", "--markdown", "--lang", "zh"],
            ["quota", "--route", "--json", "--lang", "en"],
            ["quota", "--batch-budget", "--json", "--lang", "en"],
        ):
            with self.subTest(argv=argv):
                rc, text, err = self._run_cp1252(argv, report)
                self.assertEqual(0, rc, err)
                self.assertTrue(text.strip())

    def test_quota_auto_used_suppresses_discovery_in_markdown_and_cp1252_zh(self):
        from tokens_cli import cli, sources as source_registry

        report = self._sample_report(include_official=True)
        detected = [source_registry.BY_NAME["codex"]]
        skipped = [{"label": "Gemini CLI", "reason": "not_found", "docs_path": "~/.gemini/tmp"}]

        # 1. --markdown / --route --markdown / --batch-budget --markdown must NOT emit discovery line.
        for argv, heading in (
            (["quota", "--markdown", "--lang", "en"], "### Quota Fleet Summary"),
            (["quota", "--route", "--markdown", "--lang", "en"], "### Quota Routing Advice"),
            (["quota", "--batch-budget", "--markdown", "--lang", "en"], "### Official Quota Batch Budget"),
        ):
            with self.subTest(md_argv=argv):
                out = io.StringIO()
                err = io.StringIO()
                with (
                    mock.patch("tokens_cli.cli.source_registry.resolve", return_value=(["codex"], detected, skipped, True)),
                    mock.patch("tokens_cli.cli.quota.collect", return_value=report),
                    mock.patch("sys.stdout", out),
                    mock.patch("sys.stderr", err),
                ):
                    rc = cli.main(argv)
                self.assertEqual(0, rc, err.getvalue())
                text = out.getvalue()
                self.assertTrue(text.startswith(heading), f"unexpected leading line: {text!r}")
                self.assertNotIn("Auto-detected", text)
                self.assertNotIn("Detected:", text)

        # 2. Strict cp1252 + --lang zh + auto_used=True must not crash on discovery_text.
        for argv in (
            ["quota", "--route", "--lang", "zh"],
            ["quota", "--batch-budget", "--lang", "zh"],
            ["quota", "--markdown", "--lang", "zh"],
            ["quota", "--route", "--markdown", "--lang", "zh"],
            ["quota", "--batch-budget", "--markdown", "--lang", "zh"],
        ):
            with self.subTest(zh_cp1252_argv=argv):
                raw = io.BytesIO()
                pipe = io.TextIOWrapper(raw, encoding="cp1252", errors="strict")
                err = io.StringIO()
                with (
                    mock.patch("tokens_cli.cli.source_registry.resolve", return_value=(["codex"], detected, skipped, True)),
                    mock.patch("tokens_cli.cli.quota.collect", return_value=report),
                    mock.patch("sys.stdout", pipe),
                    mock.patch("sys.stderr", err),
                ):
                    rc = cli.main(argv)
                pipe.flush()
                self.assertEqual(0, rc, err.getvalue())
                decoded = raw.getvalue().decode("cp1252")
                self.assertTrue(decoded.strip())

    def test_print_batch_budget_redacts_host_paths_in_group_label(self):
        posix_path = "/" + "Users" + "/victim/secret.json"
        win_path = "C:\\" + "Users" + "\\victim\\secret.json"
        budget = {
            "verdict": "go",
            "recommended_parallelism": "full",
            "safety_margin_pct": 15.0,
            "safe_ceiling_pct": 85.0,
            "binding_window": f"codex:{posix_path}:5h",
            "binding_label": f"Codex ({posix_path}) 5h",
            "usable_headroom_pct": 50.0,
            "safe_hourly_budget_pct": 25.0,
            "expired_windows": 0,
            "unusable_windows": 0,
            "windows": [
                {
                    "label": f"Codex ({win_path}) 5h",
                    "used_pct": 35.0,
                    "usable_headroom_pct": 50.0,
                    "safe_hourly_budget_pct": 25.0,
                    "projected_end_pct": 60.0,
                    "risk_level": "safe",
                    "verdict": "go",
                }
            ],
        }
        out = io.StringIO()
        with mock.patch("sys.stdout", out):
            quota.print_batch_budget(budget, lang="en")
        rendered = out.getvalue()
        self.assertNotIn("victim", rendered)
        self.assertNotIn("secret.json", rendered)
        rendered.encode("cp1252")

    def test_redact_md_paths_12500_urls_linear_time(self) -> None:
        import time
        from tokens_cli import quota_official

        urls = [f"http://a/{i}" for i in range(12500)]
        payload = " ".join(urls)
        t0 = time.perf_counter()
        result = quota_official._redact_md_paths(payload)
        elapsed = time.perf_counter() - t0
        self.assertLess(elapsed, 0.5, f"quota_official._redact_md_paths took {elapsed:.3f}s")
        self.assertEqual(result, payload)
        self.assertNotIn("\x00", result)

    def test_redact_md_paths_strips_null_and_blocks_forged_or_huge_placeholder(self) -> None:
        from tokens_cli import quota_official

        huge_digits = "9" * 5000
        raw = (
            f"https://u:p@example.org/0 \x00U0\x00 \x00U{huge_digits}\x00 "
            "https://example.org/1 /synthetic/secret.json"
        )
        result = quota_official._redact_md_paths(raw)
        self.assertEqual(result.count("https://example.org/0"), 1)
        self.assertNotIn("u:p@", result)
        self.assertIn("https://example.org/1", result)
        self.assertNotIn("\x00", result)
        self.assertNotIn("secret.json", result)





