import json
import unittest
from datetime import datetime, timedelta, timezone

from tests import _hermetic  # noqa: F401
from tokens_cli.pulse_core import build_pulse

TZ_POS9 = timezone(timedelta(hours=9))
TZ_NEG5 = timezone(timedelta(hours=-5))
NOW = datetime(2026, 9, 24, 16, 30, tzinfo=TZ_POS9)  # Thursday


class PulseCoreBoundaryTests(unittest.TestCase):
    def test_cross_timezone_and_naive_bucketing(self):
        records = [
            {"ts": "2026-09-23T23:30:00Z", "total": 100},  # Thu 08:30+09
            {"ts": "2026-09-24T00:15:00+02:00", "total": 200},  # Thu 07:15+09
            {"ts": "2026-09-24T09:15:00", "total": 50},  # naive -> Thu 09:15+09
        ]
        res = build_pulse(records, now=NOW)
        self.assertEqual(res["as_of"], "2026-09-24T16:30+09:00")
        self.assertEqual(res["grid"][3][7], {"tokens": 200, "calls": 1})
        self.assertEqual(res["grid"][3][8], {"tokens": 100, "calls": 1})
        self.assertEqual(res["grid"][3][9], {"tokens": 50, "calls": 1})
        self.assertEqual((res["pace"]["today_tokens"], res["pace"]["today_calls"]), (350, 3))
        neg_now = datetime(2026, 9, 24, 16, 30, tzinfo=TZ_NEG5)
        neg = build_pulse([{"ts": "2026-09-24T02:00:00Z", "total": 7}], now=neg_now)
        self.assertEqual(neg["grid"][2][21], {"tokens": 7, "calls": 1})  # Wed 21:00-05

    def test_week_start_monday_to_sunday(self):
        records = [
            {"ts": "2026-09-21T01:00:00+09:00", "total": 11},  # Mon
            {"ts": "2026-09-14T01:30:00+09:00", "total": 33},  # prev Mon
            {"ts": "2026-09-20T23:00:00+09:00", "total": 22},  # Sun
        ]
        grid = build_pulse(records, now=NOW)["grid"]
        self.assertEqual([len(row) for row in grid], [24] * 7)
        self.assertEqual(grid[0][1], {"tokens": 44, "calls": 2})
        self.assertEqual(grid[6][23], {"tokens": 22, "calls": 1})

    def test_same_time_median_skips_missing_days(self):
        # Active prior days: Sep 19 (100, 5), 20 (20, 4), 22 (10, 2), 23 (40, 1).
        records = [
            {"ts": "2026-09-23T16:30:00+09:00", "total": 40},
            {"ts": "2026-09-23T18:00:00+09:00", "total": 999},  # after HH:MM
            {"ts": "2026-09-22T09:00:00+09:00", "total": 4},
            {"ts": "2026-09-22T10:00:00+09:00", "total": 6},
            *[{"ts": f"2026-09-20T{h:02d}:00:00+09:00", "total": 5} for h in range(8, 12)],
            *[{"ts": f"2026-09-19T{h:02d}:00:00+09:00", "total": 20} for h in range(7, 12)],
        ]
        pace = build_pulse(records, now=NOW)["pace"]
        self.assertEqual(pace["sample_days"], 4)
        self.assertEqual((pace["median_tokens"], pace["median_calls"]), (30, 3))

    def test_active_day_with_only_later_records_counts_as_zero(self):
        records = [
            {"ts": "2026-09-23T17:00:00+09:00", "total": 500},
            {"ts": "2026-09-22T10:00:00+09:00", "total": 20},
            {"ts": "2026-09-21T19:00:00+09:00", "total": 300},
        ]
        pace = build_pulse(records, now=NOW)["pace"]
        self.assertEqual(pace["sample_days"], 3)
        self.assertEqual((pace["median_tokens"], pace["median_calls"]), (0, 0))

    def test_insufficient_samples_returns_none_medians(self):
        records = [
            {"ts": "2026-09-23T10:00:00+09:00", "total": 10},
            {"ts": "2026-09-22T10:00:00+09:00", "total": 20},
            {"ts": "2026-09-24T10:00:00+09:00", "total": 7},
        ]
        pace = build_pulse(records, now=NOW)["pace"]
        self.assertEqual((pace["sample_days"], pace["today_tokens"], pace["today_calls"]), (2, 7, 1))
        self.assertIsNone(pace["median_tokens"])
        self.assertIsNone(pace["median_calls"])

    def test_skips_missing_date_only_malformed_and_invalid_totals(self):
        bad_ts = [{"total": 50}, {"ts": None, "total": 50}, {"ts": "", "total": 50},
                  {"ts": "2026-09-24", "total": 50}, {"ts": "bad-ts", "total": 50}]
        bad_tot = [{"ts": "2026-09-24T10:00:00+09:00", "total": v}
                   for v in (True, False, -1, 1.5, "5", None)]
        records = [{"ts": "2026-09-24T10:00:00+09:00", "total": 15},
                   {"ts": "2026-09-24T10:00:00+09:00"}, *bad_ts, *bad_tot]
        res = build_pulse(records, now=NOW)
        self.assertEqual((res["tokens"], res["calls"], res["active_days"]), (15, 1, 1))

    def test_skips_future_and_out_of_range_records(self):
        records = [
            {"ts": "2026-09-10T23:55:00+09:00", "total": 1000},  # outside 14d
            {"ts": "2026-09-11T00:05:00+09:00", "total": 10},  # inside 14d
            {"ts": "2026-09-24T16:30:00+09:00", "total": 20},  # exact now
            {"ts": "2026-09-24T16:31:00+09:00", "total": 2000},  # future
            {"ts": "2026-09-25T00:00:00+09:00", "total": 3000},  # future day
        ]
        res = build_pulse(records, now=NOW, days=14)
        self.assertEqual((res["tokens"], res["calls"], res["active_days"]), (30, 2, 2))
        self.assertEqual((res["pace"]["today_tokens"], res["pace"]["today_calls"]), (20, 1))

    def test_privacy_canary_and_exact_schema_keys(self):
        records = [{"ts": "2026-09-24T11:00:00+09:00", "total": 42,
                    "path": "/Users/alice/secret", "prompt": "CANARY_PROMPT",
                    "email": "alice@example.com", "source": "CANARY_SRC"}]
        res = build_pulse(records, now=NOW)
        self.assertEqual(set(res), {"schema", "demo", "days", "as_of", "tokens",
                                    "calls", "active_days", "grid", "pace"})
        self.assertEqual(set(res["pace"]), {"today_tokens", "today_calls", "sample_days",
                                            "median_tokens", "median_calls"})
        self.assertEqual((res["schema"], res["days"]), (1, 28))
        self.assertIs(res["demo"], False)
        payload = json.dumps(res)
        for canary in ("CANARY", "alice", "/Users", "secret"):
            self.assertNotIn(canary, payload)

    def test_totals_conservation(self):
        records = [
            {"ts": "2026-09-23T23:30:00Z", "total": 120},
            {"ts": "2026-09-21T08:00:00+09:00", "total": 0},
            {"ts": "2026-09-18T14:20:00+09:00", "total": 80},
            {"ts": "2026-09-24T18:00:00+09:00", "total": 500},  # future
            {"ts": "2026-09-24", "total": 500},  # date-only
        ]
        res = build_pulse(records, now=NOW)
        cells = [cell for row in res["grid"] for cell in row]
        self.assertEqual((res["tokens"], res["calls"], res["active_days"]), (200, 3, 3))
        self.assertEqual(sum(c["tokens"] for c in cells), res["tokens"])
        self.assertEqual(sum(c["calls"] for c in cells), res["calls"])
        for cell in cells:
            self.assertEqual(set(cell), {"tokens", "calls"})
            self.assertIs(type(cell["tokens"]), int)
            self.assertIs(type(cell["calls"]), int)
