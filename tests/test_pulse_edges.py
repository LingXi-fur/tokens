import io
import json
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from zoneinfo import ZoneInfo

from tests import _hermetic  # noqa: F401
from tokens_cli import config, pulse_cli, pulse_core, readers, sources


class PulseEdgesTest(unittest.TestCase):
    @staticmethod
    def _run_json(argv, *, records_loader=None, now=None):
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = pulse_cli.run_cli(argv, records_loader=records_loader, now=now)
        return code, json.loads(buf.getvalue())

    def test_dst_fallback_repeated_hour_absolute_time(self):
        tz = ZoneInfo("America/New_York")
        now = datetime(2024, 11, 3, 1, 15, tzinfo=tz, fold=1)
        self.assertEqual(now.utcoffset(), timedelta(hours=-5))
        records = [
            {"ts": "2024-11-03T01:55:00-04:00", "total": 100},
            {"ts": "2024-11-03T01:10:00-05:00", "total": 10},
            {"ts": "2024-11-03T01:16:00-05:00", "total": 999},
        ]
        report = pulse_core.build_pulse(records, now=now, days=14)
        self.assertEqual(report["as_of"], "2024-11-03T01:15-05:00")
        self.assertEqual((report["tokens"], report["calls"]), (110, 2))
        self.assertEqual(report["grid"][6][1], {"tokens": 110, "calls": 2})
        pace = report["pace"]
        self.assertEqual((pace["today_tokens"], pace["today_calls"]), (110, 2))

    def test_pace_previous_seven_calendar_days_and_half_median(self):
        now = datetime(2026, 9, 24, 12, 0, tzinfo=timezone.utc)
        records = [
            {"ts": "2026-09-23T12:01:00Z", "total": 99},
            {"ts": "2026-09-22T10:00:00Z", "total": 10},
            {"ts": "2026-09-21T11:00:00Z", "total": 10},
            {"ts": "2026-09-21T12:00:00Z", "total": 11},
            {"ts": "2026-09-20T08:00:00Z", "total": 10},
            {"ts": "2026-09-20T09:00:00Z", "total": 15},
            {"ts": "2026-09-20T10:00:00Z", "total": 15},
            {"ts": "2026-09-16T09:00:00Z", "total": 500},
            {"ts": "2026-09-15T09:00:00Z", "total": 500},
            {"ts": "2026-09-14T09:00:00Z", "total": 500},
        ]
        report = pulse_core.build_pulse(records, now=now, days=14)
        pace = report["pace"]
        self.assertEqual((report["active_days"], pace["sample_days"]), (7, 4))
        self.assertEqual((pace["median_tokens"], pace["median_calls"]), (15.5, 1.5))

    def test_cli_source_filter_excludes_missing_source(self):
        src = sorted(sources.NAMES)[0]
        now = datetime(2026, 9, 24, 12, 0, tzinfo=timezone.utc)
        records = [
            {"ts": "2026-09-24T10:00:00Z", "total": 10},
            {"ts": "2026-09-24T10:01:00Z", "total": 20, "source": None},
            {"ts": "2026-09-24T10:02:00Z", "total": 30, "source": "other"},
            {"ts": "2026-09-24T10:03:00Z", "total": 7, "source": src},
        ]
        argv = ["pulse", "--format", "json", "--source", src]
        code, report = self._run_json(argv, records_loader=lambda: records, now=now)
        self.assertEqual((code, report["tokens"], report["calls"]), (0, 7, 1))

    def test_cli_empty_discovery_and_single_source_no_cache(self):
        now = datetime(2026, 9, 24, 12, 0, tzinfo=timezone.utc)
        with patch.object(sources, "resolve", return_value=([],)) as res, patch.object(readers, "read_all") as read:
            code, report = self._run_json(["pulse", "--format", "json"], now=now)
        self.assertEqual((code, report["tokens"], report["calls"]), (0, 0, 0))
        res.assert_called_once_with(config.DEFAULT_SOURCES)
        read.assert_not_called()

        src = sorted(sources.NAMES)[0]
        rows = [{"ts": "2026-09-24T11:00:00Z", "total": 5, "source": src}]
        with patch.object(sources, "resolve", return_value=([src],)) as res, patch.object(readers, "read_all", return_value=rows) as read:
            code, report = self._run_json(["pulse", "--format", "json", "--source", src], now=now)
        self.assertEqual((code, report["tokens"], report["calls"]), (0, 5, 1))
        res.assert_called_once_with([src])
        read.assert_called_once_with(sources=[src], use_cache=False)
