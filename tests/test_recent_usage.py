"""Only synthetic times, counters and model indices enter the lookback."""
from tests import _hermetic  # noqa: F401

import json
from datetime import datetime, timedelta, timezone
from unittest import TestCase, mock

from tokens_cli import config, dashboard_payload, recent_usage


class RecentUsageTests(TestCase):
    def setUp(self):
        self.zone = timezone(timedelta(hours=8))
        patch = mock.patch.object(config, "TZ", self.zone)
        patch.start()
        self.addCleanup(patch.stop)
        self.point = datetime(2026, 7, 2, 0, 15, 47, tzinfo=self.zone)
        self.end = recent_usage.minute(self.point.isoformat())
        self.model = ("codex", "gpt-5.4")
        self.cut = self.point.replace(second=0)

    def test_minute_boundaries_midnight_no_extra_call_and_empty_gaps(self):
        agg = recent_usage.RecentUsage(self.end)
        for age in (-1, 0, 1, 5, 6, 15, 16, 60, 61, 180, 181, 360, 361):
            dt = self.cut - timedelta(minutes=age) + timedelta(seconds=59, microseconds=999999)
            agg.add(dt.date().isoformat(), dt, self.model, 100, [3, 4, 90, 2, 1])
        agg.seal({self.model: 2})
        result = agg.report(self.end)
        self.assertEqual(result["unplaced"], [])
        self.assertEqual([(r[0], r[4]) for r in result["rows"]],
                         [(0, 2), (1, 1), (2, 1), (3, 1), (11, 1), (12, 1),
                          (35, 1), (36, 1), (71, 1)])
        self.assertEqual(result["rows"][0], [0, "2026-07-02", 2, 200, 2, [6, 8, 180, 4, 2]])
        self.assertEqual(result["rows"][3][1], "2026-07-01")
        self.assertEqual(agg.report(self.end + 1)["rows"][0][4], 2)
        self.assertEqual(agg.report(self.end + 400)["rows"], [])
        self.assertIn("unavailable", agg.report(self.end - 1))
        self.assertNotIn("codex", json.dumps(result))
        self.assertNotIn("gpt", repr(agg.__dict__))

    def test_unknown_time_or_breakdown_stays_unknown(self):
        agg = recent_usage.RecentUsage(self.end)
        earlier = self.cut - timedelta(minutes=2)
        for timestamp, pieces in ((earlier, [1, 1, 0, 0, 0]), (earlier, None),
                                  (None, None), (earlier - timedelta(days=1), None)):
            agg.add("2026-07-02", timestamp, self.model, 2, pieces)
        agg.seal({self.model: 0})
        result = agg.report(self.end)
        self.assertEqual(result["unplaced"], [("2026-07-02", 2)])
        self.assertEqual(result["rows"], [[0, "2026-07-02", 0, 4, 2, None]])
        result["rows"].clear()
        self.assertEqual(len(agg.report(self.end)["rows"]), 1)

    def test_repeated_hour_is_two_distinct_instants(self):
        # Explicit offsets keep this case independent of a Windows tzdata wheel.
        first = datetime.fromisoformat("2026-11-01T01:30:00-04:00")
        second = datetime.fromisoformat("2026-11-01T01:30:00-05:00")
        end = recent_usage.minute(second.isoformat()) + 1
        agg = recent_usage.RecentUsage(end)
        for stamp in (first, second):
            agg.add("2026-11-01", stamp, self.model, 2, None)
        agg.seal({self.model: 0})
        self.assertEqual([r[0] for r in agg.report(end)["rows"]], [0, 12])

    def test_bounded_storage_does_not_display_a_partial_result(self):
        with mock.patch.object(recent_usage, "MAX_KEYS", 2):
            agg = recent_usage.RecentUsage(self.end)
            for age in [1, 1, 2, 3]:
                agg.add("2026-07-02", self.cut - timedelta(minutes=age), self.model, 2, None)
            agg.seal({self.model: 0})
            self.assertEqual(agg.report(self.end), {"unavailable": "limit"})
            self.assertFalse(agg._minutes)

    def test_optional_collection_never_changes_the_wire_or_identity(self):
        records = [dict(source="codex", model=self.model[1], date="2026-07-02",
                        ts=(self.cut - timedelta(minutes=1)).isoformat(),
                        cwd="/synthetic/private", session="sensitive-synthetic",
                        total=42, input=24, output=8, cache_read=10, cache_write=0,
                        billing={"v": 1, "parts": [24, 8, 10, 0, 0], "uncertain": False})]
        opts = dict(sources=["codex"], generated_at=self.point, session_titles={},
                    include_quota=False, include_budget=False, include_pricing_overrides=False)
        baseline = dashboard_payload.build_payload(records, **opts)
        agg = recent_usage.RecentUsage(self.end)
        actual = dashboard_payload.build_payload(records, recent=agg, **opts)
        self.assertEqual(actual, baseline)
        self.assertEqual(agg.report(self.end)["rows"], [[0, "2026-07-02", 0, 42, 1, [24, 8, 10, 0, 0]]])
        observer = mock.Mock()
        dashboard_payload.build_payload(records, anonymize=True, recent=observer, **opts)
        self.assertFalse(observer.mock_calls)
