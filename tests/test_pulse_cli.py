"""Black-box acceptance tests for tokens_cli.pulse_cli."""

from tests import _hermetic  # noqa: F401

import contextlib
from datetime import datetime, timezone
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from tokens_cli import pulse_cli, readers, sources

_REPORT_KEYS = {
    "schema",
    "demo",
    "days",
    "as_of",
    "tokens",
    "calls",
    "active_days",
    "grid",
    "pace",
}
_PACE_KEYS = {
    "today_tokens",
    "today_calls",
    "sample_days",
    "median_tokens",
    "median_calls",
}
_CELL_KEYS = {"tokens", "calls"}
_DEMO_AS_OF_JSON = "2026-09-24T16:30+00:00"
_DEMO_AS_OF_TERM = "2026-09-24 16:30"


def _has_cjk(text):
    return any("\u4e00" <= ch <= "\u9fff" for ch in text)


class PulseCliAcceptanceTests(unittest.TestCase):
    def _invoke(self, argv, *, records_loader=None, now=None):
        stdout = io.StringIO()
        stderr = io.StringIO()
        with mock.patch.object(
            readers, "read_all", side_effect=AssertionError("readers accessed")
        ):
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                rc = pulse_cli.run_cli(argv, records_loader=records_loader, now=now)
        return rc, stdout.getvalue(), stderr.getvalue()

    def test_demo_reproducible_and_no_readers(self):
        # Demo must ignore both readers.read_all and any injected records_loader.
        def fail_loader():
            raise AssertionError("records_loader called in demo mode")

        json_argv = ["pulse", "--demo", "--timezone", "UTC", "--format", "json"]
        rc1, out1, err1 = self._invoke(json_argv, records_loader=fail_loader)
        rc2, out2, err2 = self._invoke(json_argv, records_loader=fail_loader)
        self.assertEqual((rc1, rc2, err1, err2), (0, 0, "", ""))
        self.assertEqual(out1, out2)
        report = json.loads(out1)
        self.assertIs(report["demo"], True)
        self.assertEqual(report["days"], 28)
        self.assertEqual(report["as_of"], _DEMO_AS_OF_JSON)
        self.assertGreater(report["tokens"], 0)
        self.assertGreater(report["calls"], 0)
        self.assertEqual(report["active_days"], 25)  # 3 intentional gaps

        term_argv = ["pulse", "--demo", "--timezone", "UTC"]
        trc1, tout1, terr1 = self._invoke(term_argv)
        trc2, tout2, terr2 = self._invoke(term_argv)
        self.assertEqual((trc1, trc2, terr1, terr2), (0, 0, "", ""))
        self.assertTrue(tout1.strip())
        self.assertEqual(tout1, tout2)

    def test_demo_bilingual_term_output(self):
        en_rc, en_out, en_err = self._invoke(
            ["pulse", "--demo", "--timezone", "UTC", "--lang", "en"]
        )
        zh_rc, zh_out, zh_err = self._invoke(
            ["pulse", "--demo", "--timezone", "UTC", "--lang", "zh"]
        )
        zh_rc2, zh_out2, _ = self._invoke(
            ["pulse", "--demo", "--timezone", "UTC", "--lang", "zh"]
        )
        self.assertEqual((en_rc, zh_rc, zh_rc2), (0, 0, 0))
        self.assertEqual((en_err, zh_err), ("", ""))
        self.assertEqual(zh_out, zh_out2)
        self.assertNotEqual(en_out, zh_out)
        self.assertIn(_DEMO_AS_OF_TERM, en_out)
        self.assertIn(_DEMO_AS_OF_TERM, zh_out)
        self.assertIn("28", en_out)
        self.assertIn("28", zh_out)
        self.assertFalse(_has_cjk(en_out))
        self.assertTrue(_has_cjk(zh_out))

    def test_records_loader_converts_timezone_and_skips_invalid(self):
        now = datetime(2026, 9, 24, 16, 30, tzinfo=timezone.utc)
        records = [
            {"ts": "2026-09-24T10:15:00-02:00", "total": 120},
            {"ts": "2026-09-24T16:31:00+00:00", "total": 999},
            {"ts": "2026-09-24", "total": 500},
            {"ts": "2026-09-24T12:00:00Z", "total": True},
        ]
        rc, out, err = self._invoke(
            ["pulse", "--timezone", "UTC", "--format", "json"],
            records_loader=lambda: list(records),
            now=now,
        )
        self.assertEqual((rc, err), (0, ""))
        report = json.loads(out)
        self.assertIs(report["demo"], False)
        self.assertEqual(report["as_of"], _DEMO_AS_OF_JSON)
        self.assertEqual(report["tokens"], 120)
        self.assertEqual(report["calls"], 1)
        self.assertEqual(report["active_days"], 1)
        # 10:15-02:00 converts to 12:15 UTC before bucketing.
        self.assertEqual(
            report["grid"][now.weekday()][12], {"tokens": 120, "calls": 1}
        )
        self.assertEqual(
            sum(cell["tokens"] for row in report["grid"] for cell in row), 120
        )
        self.assertEqual(
            report["pace"],
            {
                "today_tokens": 120,
                "today_calls": 1,
                "sample_days": 0,
                "median_tokens": None,
                "median_calls": None,
            },
        )

    def test_source_filtering(self):
        all_sources = sorted(sources.NAMES)
        selected = all_sources[0]
        other = all_sources[1] if len(all_sources) > 1 else "other-source"
        now = datetime(2026, 9, 24, 16, 30, tzinfo=timezone.utc)
        records = [
            {"source": selected, "ts": "2026-09-24T12:00:00Z", "total": 100},
            {"source": other, "ts": "2026-09-24T13:00:00Z", "total": 900},
            {"ts": "2026-09-24T14:00:00Z", "total": 50},
        ]
        rc, out, err = self._invoke(
            ["pulse", "--source", selected, "--timezone", "UTC", "--format", "json"],
            records_loader=lambda: list(records),
            now=now,
        )
        self.assertEqual((rc, err), (0, ""))
        report = json.loads(out)
        # A record without attribution must not count toward an explicit source.
        self.assertEqual(report["tokens"], 100)
        self.assertEqual(report["calls"], 1)

        rc_all, out_all, err_all = self._invoke(
            ["pulse", "--demo", "--timezone", "UTC", "--format", "json"]
        )
        rc_sel, out_sel, err_sel = self._invoke(
            [
                "pulse",
                "--demo",
                "--source",
                selected,
                "--timezone",
                "UTC",
                "--format",
                "json",
            ]
        )
        self.assertEqual((rc_all, rc_sel, err_all, err_sel), (0, 0, "", ""))
        all_demo = json.loads(out_all)
        sel_demo = json.loads(out_sel)
        self.assertGreater(sel_demo["tokens"], 0)
        if len(all_sources) > 1:
            self.assertLess(sel_demo["tokens"], all_demo["tokens"])

    def test_json_schema_and_canary_isolation(self):
        canary = "CANARY_PRIVATE_7f3a9d"
        now = datetime(2026, 9, 24, 16, 30, tzinfo=timezone.utc)
        records = [
            {
                "ts": "2026-09-24T11:00:00Z",
                "total": 250,
                "prompt": canary,
                "path": canary,
                "cwd": canary,
                "email": canary,
                "session_id": canary,
            },
            {"ts": f"bad-{canary}", "total": 50},
            {"ts": "2026-09-24T12:00:00Z", "total": canary},
            {"ts": "2026-09-24T13:00:00Z", "total": False, "note": canary},
        ]
        rc, out, err = self._invoke(
            ["pulse", "--days", "14", "--timezone", "UTC", "--format", "json"],
            records_loader=lambda: list(records),
            now=now,
        )
        self.assertEqual((rc, err), (0, ""))
        self.assertNotIn(canary, out)
        report = json.loads(out)
        self.assertEqual(set(report.keys()), _REPORT_KEYS)
        self.assertEqual(report["schema"], 1)
        self.assertIs(type(report["schema"]), int)
        self.assertIs(report["demo"], False)
        self.assertEqual(report["days"], 14)
        self.assertIs(type(report["days"]), int)
        for key in ("tokens", "calls", "active_days"):
            self.assertIs(type(report[key]), int)
        self.assertEqual((report["tokens"], report["calls"]), (250, 1))
        self.assertEqual(len(report["grid"]), 7)
        for row in report["grid"]:
            self.assertEqual(len(row), 24)
            for cell in row:
                self.assertEqual(set(cell.keys()), _CELL_KEYS)
                self.assertIs(type(cell["tokens"]), int)
                self.assertIs(type(cell["calls"]), int)
        pace = report["pace"]
        self.assertEqual(set(pace.keys()), _PACE_KEYS)
        for key in ("today_tokens", "today_calls", "sample_days"):
            self.assertIs(type(pace[key]), int)

    def test_output_file_and_stdout_dash(self):
        dash_rc, dash_out, dash_err = self._invoke(
            ["pulse", "--demo", "--timezone", "UTC", "--format", "json", "--output", "-"]
        )
        self.assertEqual((dash_rc, dash_err), (0, ""))
        dash_report = json.loads(dash_out)
        with tempfile.TemporaryDirectory() as tmpdir:
            for fmt in ("json", "html", "svg", "term"):
                with self.subTest(fmt=fmt):
                    target = Path(tmpdir) / f"pulse.{fmt}"
                    rc, out, err = self._invoke(
                        [
                            "pulse",
                            "--demo",
                            "--timezone",
                            "UTC",
                            "--format",
                            fmt,
                            "--output",
                            str(target),
                        ]
                    )
                    self.assertEqual((rc, out, err), (0, "", ""))
                    self.assertTrue(target.is_file())
                    text = target.read_text(encoding="utf-8")
                    self.assertTrue(text.strip())
                    if fmt == "json":
                        self.assertEqual(json.loads(text), dash_report)
                    elif fmt == "html":
                        self.assertIn("<html", text.lower())
                    elif fmt == "svg":
                        lower = text.lower()
                        self.assertIn("<svg", lower)
                        self.assertIn("</svg>", lower)
                    else:
                        self.assertIn(_DEMO_AS_OF_TERM, text)

    def test_invalid_arguments(self):
        cases = (
            ["pulse", "--demo", "--days", "7"],
            ["pulse", "--demo", "--format", "csv"],
            ["pulse", "--demo", "--lang", "fr"],
            ["pulse", "--demo", "--source", "not-a-valid-source-xyz"],
            ["--demo"],
        )
        for argv in cases:
            with self.subTest(argv=argv):
                rc, out, err = self._invoke(argv)
                self.assertEqual(rc, 2)
                self.assertEqual(out, "")
                self.assertTrue(err.strip())
                self.assertNotIn("Traceback", err)

    def test_failure_paths_do_not_leak(self):
        tz_canary = "TZ_SECRET_CANARY_8842"
        for lang in ("en", "zh"):
            with self.subTest(case="timezone", lang=lang):
                rc, out, err = self._invoke(
                    ["pulse", "--demo", "--timezone", tz_canary, "--lang", lang]
                )
                self.assertEqual(rc, 2)
                self.assertEqual(out, "")
                self.assertTrue(err.strip())
                self.assertNotIn(tz_canary, err)
                self.assertNotIn("Traceback", err)
                if lang == "zh":
                    self.assertTrue(_has_cjk(err))

        with tempfile.TemporaryDirectory() as tmpdir:
            path_canary = "PATH_SECRET_CANARY_9917"
            target = Path(tmpdir) / path_canary
            target.mkdir()
            for lang in ("en", "zh"):
                with self.subTest(case="output", lang=lang):
                    rc, out, err = self._invoke(
                        [
                            "pulse",
                            "--demo",
                            "--timezone",
                            "UTC",
                            "--lang",
                            lang,
                            "--output",
                            str(target),
                        ]
                    )
                    self.assertEqual(rc, 1)
                    self.assertEqual(out, "")
                    self.assertTrue(err.strip())
                    self.assertNotIn(path_canary, err)
                    self.assertNotIn(tmpdir, err)
                    self.assertNotIn("Traceback", err)
                    if lang == "zh":
                        self.assertTrue(_has_cjk(err))


if __name__ == "__main__":
    unittest.main()
