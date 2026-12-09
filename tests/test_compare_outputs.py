"""Unit checks for scripts/compare_outputs.py's canonicalizer and diff."""

from tests import _hermetic  # noqa: F401

import copy
import importlib.util
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "compare_outputs.py"
SPEC = importlib.util.spec_from_file_location("compare_outputs", SCRIPT)
compare = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(compare)


class CompareOutputsTests(unittest.TestCase):
    def _document(self, stamp: str) -> dict:
        return {
            "outcomes": {"days": [{"day": "2026-12-08", "total": 10}]},
            "payload": {
                "generated": "2026-12-09 09:00",
                "snapshot": {"id": stamp},
                "quota": {
                    "generated_at": stamp,
                    "claude": {"projection": {"projected_at": stamp}},
                },
            },
            "wire": "wire",
        }

    def test_masks_only_documented_time_derived_fields(self):
        first = self._document("2026-12-09T00:00:00Z")
        second = self._document("2026-12-09T00:00:03Z")
        compare._mask_times(first)
        compare._mask_times(second)
        self.assertEqual([], compare._diff_paths(first, second))
        self.assertEqual("<snapshot-id>", first["payload"]["snapshot"]["id"])
        self.assertEqual("<time>", first["payload"]["quota"]["generated_at"])
        # Real data timestamps are never masked.
        self.assertEqual("2026-12-08", first["outcomes"]["days"][0]["day"])

    def test_a_real_difference_is_reported(self):
        first = self._document("a")
        second = copy.deepcopy(first)
        second["outcomes"]["days"][0]["total"] = 11
        differences = compare._diff_paths(first, second)
        self.assertEqual(1, len(differences))
        self.assertIn("/outcomes/days[0]/total", differences[0])


if __name__ == "__main__":
    unittest.main()
