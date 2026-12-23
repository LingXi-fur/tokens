import json
import os
from unittest.mock import patch
import unittest
from collections.abc import Mapping
from datetime import datetime, timezone

from tests import _hermetic  # noqa: F401
from tokens_cli import quota


def _field(item, name):
    if isinstance(item, Mapping):
        return item[name]
    return getattr(item, name)


def _envelope(groups, *, status="SUCCESS", command_name="usage",
              response="human-readable text 17%"):
    return {
        "status": status,
        "response": response,
        "command": {
            "name": command_name,
            "data": {"groups": groups},
        },
    }


class AgyUsageEnvelopeTests(unittest.TestCase):
    def _parse(self, payload, aware_datetime):
        return quota.parse_agy_usage(json.dumps(payload), aware_datetime)

    def test_timeout_budget_is_bounded(self):
        for raw, expected in [("25", 25), ("", 3), ("0", 3), ("31", 3), ("nan", 3), ("x", 3)]:
            with self.subTest(raw=raw), patch.dict(os.environ, {"TOKENS_AGY_TIMEOUT_SECONDS": raw}):
                self.assertEqual(quota.agy_timeout(), expected)

    def test_multiple_groups_and_windows(self):
        aware_datetime = datetime(2029, 12, 31, 12, 0, tzinfo=timezone.utc)
        payload = {
            "status": "SUCCESS",
            "response": "human-readable text 17%",
            "command": {
                "name": "usage",
                "data": {
                    "groups": [
                        {
                            "name": "Gemini Models",
                            "buckets": [
                                {
                                    "window": "weekly",
                                    "remaining_fraction": 0.8,
                                    "reset_time": "2030-01-02T03:04:05Z",
                                },
                                {
                                    "window": "5h",
                                    "remaining_fraction": 0.9,
                                },
                            ],
                        },
                        {
                            "name": "Other Models",
                            "buckets": [
                                {
                                    "window": "5h",
                                    "remaining_fraction": 1,
                                },
                            ],
                        },
                    ],
                },
            },
        }

        items = self._parse(payload, aware_datetime)
        self.assertIsInstance(items, list)
        self.assertEqual(len(items), 3)

        by_key = {
            (_field(item, "group"), _field(item, "window")): item
            for item in items
        }
        expected_percentages = {
            ("Gemini Models", "week"): 20,
            ("Gemini Models", "5h"): 10,
            ("Other Models", "5h"): 0,
        }
        self.assertEqual(set(by_key), set(expected_percentages))

        for (group, window), expected_percent in expected_percentages.items():
            item = by_key[(group, window)]
            with self.subTest(group=group, window=window):
                self.assertEqual(_field(item, "status"), "current")
                used_percent = _field(item, "used_percent")
                self.assertAlmostEqual(
                    used_percent, expected_percent, places=2
                )
                self.assertGreaterEqual(used_percent, 0)
                self.assertLessEqual(used_percent, 100)

    def test_zero_usage_is_reported_as_zero_percent(self):
        aware_datetime = datetime(2029, 12, 31, tzinfo=timezone.utc)
        payload = _envelope([
            {
                "name": "Gemini Models",
                "buckets": [
                    {
                        "window": "5h",
                        "remaining_fraction": 1,
                        "reset_time": "2030-01-02T03:04:05Z",
                    },
                ],
            },
        ])

        items = self._parse(payload, aware_datetime)
        self.assertEqual(len(items), 1)
        item = items[0]
        self.assertEqual(_field(item, "group"), "Gemini Models")
        self.assertEqual(_field(item, "window"), "5h")
        self.assertEqual(_field(item, "status"), "current")
        self.assertAlmostEqual(_field(item, "used_percent"), 0, places=2)

    def test_past_reset_time_marks_bucket_expired(self):
        aware_datetime = datetime(2029, 6, 1, 12, 0, tzinfo=timezone.utc)
        payload = _envelope([
            {
                "name": "Gemini Models",
                "buckets": [
                    {
                        "window": "weekly",
                        "remaining_fraction": 0.8,
                        "reset_time": "2029-01-01T00:00:00Z",
                    },
                    {
                        "window": "5h",
                        "remaining_fraction": 0.4,
                        "reset_time": "2030-01-01T00:00:00Z",
                    },
                ],
            },
        ])

        items = self._parse(payload, aware_datetime)
        self.assertEqual(len(items), 2)

        by_window = {_field(item, "window"): item for item in items}
        self.assertEqual(set(by_window), {"week", "5h"})

        expired = by_window["week"]
        self.assertEqual(_field(expired, "group"), "Gemini Models")
        self.assertEqual(_field(expired, "status"), "expired")
        self.assertIsNone(_field(expired, "used_percent"))

        current = by_window["5h"]
        self.assertEqual(_field(current, "group"), "Gemini Models")
        self.assertEqual(_field(current, "status"), "current")
        self.assertAlmostEqual(
            _field(current, "used_percent"), 60, places=2
        )

    def test_error_status_falls_back_to_empty(self):
        aware_datetime = datetime(2029, 12, 31, tzinfo=timezone.utc)
        payload = _envelope(
            [
                {
                    "name": "Gemini Models",
                    "buckets": [
                        {
                            "window": "weekly",
                            "remaining_fraction": 0.8,
                            "reset_time": "2030-01-02T03:04:05Z",
                        },
                    ],
                },
            ],
            status="ERROR",
            response="human-readable text 17%",
        )

        self.assertEqual(self._parse(payload, aware_datetime), [])

    def test_non_usage_structured_json_falls_back_to_empty(self):
        aware_datetime = datetime(2029, 12, 31, tzinfo=timezone.utc)
        valid_groups = [
            {
                "name": "Gemini Models",
                "buckets": [
                    {
                        "window": "weekly",
                        "remaining_fraction": 0.8,
                        "reset_time": "2030-01-02T03:04:05Z",
                    },
                ],
            },
        ]
        payloads = {
            "missing command": {
                "status": "SUCCESS",
                "response": "human-readable text 17%",
            },
            "different command": _envelope(
                valid_groups,
                command_name="status",
                response="human-readable text 17%",
            ),
        }

        for name, payload in payloads.items():
            with self.subTest(kind=name):
                self.assertEqual(
                    self._parse(payload, aware_datetime),
                    [],
                )

    def test_empty_groups_falls_back_to_empty(self):
        aware_datetime = datetime(2029, 12, 31, tzinfo=timezone.utc)
        payload = _envelope(
            [],
            response="human-readable text 17%",
        )

        self.assertEqual(self._parse(payload, aware_datetime), [])


if __name__ == "__main__":
    unittest.main()
