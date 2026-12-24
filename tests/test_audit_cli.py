"""Accuracy, privacy, and CLI safety tests for tokens_cli.audit_cli."""

from __future__ import annotations

import contextlib
from datetime import date
import io
import json
import unittest
from unittest import mock

from tests import _hermetic  # noqa: F401
from tests.test_diff_cli import _make_record, _sample_records
from tokens_cli import audit_cli, config


ANCHOR_TODAY = date(2026, 12, 23)


def _run_cli_capture(
    argv: list[str],
    *,
    records_loader=None,
    today: date | None = ANCHOR_TODAY,
) -> tuple[object, str, str]:
    """Run audit_cli.run_cli and capture stdout, stderr, and return code."""
    stdout_buf = io.StringIO()
    stderr_buf = io.StringIO()
    with contextlib.redirect_stdout(stdout_buf), contextlib.redirect_stderr(stderr_buf):
        rc = audit_cli.run_cli(argv, records_loader=records_loader, today=today)
    return rc, stdout_buf.getvalue(), stderr_buf.getvalue()


def _finding_codes(payload: dict) -> list[str]:
    """Extract finding codes while verifying the findings contract."""
    findings = payload.get("findings")
    if not isinstance(findings, list):
        raise AssertionError(f"Expected findings list, got {type(findings).__name__}")
    codes: list[str] = []
    for item in findings:
        if not isinstance(item, dict):
            raise AssertionError(f"Expected dict finding, got {type(item).__name__}")
        code = item.get("code")
        if not isinstance(code, str) or not code.strip():
            raise AssertionError(f"Finding missing non-empty string code: {item!r}")
        codes.append(code)
    return codes


def _metric_value(metric: object, key: str):
    """Safely read a named field from a diff metric dict if present."""
    if isinstance(metric, dict) and key in metric:
        return metric[key]
    return None


class AuditAccuracyAndPrivacyTests(unittest.TestCase):
    """Robust unit tests covering audit_cli accuracy, privacy, and CLI behavior."""

    def test_unpriced_only_is_not_free(self):
        unknown = _make_record(ts="2026-12-23T12:00:00Z", day="2026-12-23",
                               source="claude", model="no-such-price", inp=50_000)
        rc, out, _ = _run_cli_capture(["audit", "--timezone", "UTC"], records_loader=lambda: [unknown])
        self.assertEqual(rc, 0)
        self.assertIn("Partial estimate", out)
        self.assertNotIn("$0.00", out)

    def test_schema_windows_and_two_period_slicing(self) -> None:
        result = audit_cli.build_audit(
            _sample_records(),
            period="week",
            today=ANCHOR_TODAY,
        )

        # Output must be strictly JSON-serializable and expose core schema keys.
        serialized = json.dumps(result)
        self.assertIsInstance(serialized, str)
        self.assertEqual(1, result.get("schema"))
        self.assertEqual("week", result.get("period"))
        self.assertEqual(
            {"since": "2026-12-17", "until": "2026-12-23"},
            result["windows"]["current"],
        )
        self.assertEqual(
            {"since": "2026-12-10", "until": "2026-12-16"},
            result["windows"]["previous"],
        )

        metrics = result["metrics"]
        for key in (
            "total_tokens",
            "requests",
            "cost_usd",
            "unpriced_tokens",
            "cache_hit_rate",
        ):
            self.assertIn(key, metrics)
        _finding_codes(result)

        # Midnight timezone boundary: 2026-12-22T22:30:00Z is 2026-12-22 in UTC
        # (previous day) and 2026-12-23 in Asia/Shanghai (current day).
        boundary_rec = _make_record(
            ts="2026-12-22T22:30:00Z",
            day="2026-12-22",
            source="claude",
            model="claude-sonnet-5",
            inp=100_000,
            out=10_000,
        )
        old_tz = config.TZ
        try:
            utc_res = audit_cli.build_audit(
                [boundary_rec],
                period="day",
                today=ANCHOR_TODAY,
                tz_name="UTC",
            )
            self.assertEqual(old_tz, config.TZ)

            shanghai_res = audit_cli.build_audit(
                [boundary_rec],
                period="day",
                today=ANCHOR_TODAY,
                tz_name="Asia/Shanghai",
            )
            self.assertEqual(old_tz, config.TZ)
        finally:
            self.assertEqual(old_tz, config.TZ)

        self.assertEqual(
            {"since": "2026-12-23", "until": "2026-12-23"},
            utc_res["windows"]["current"],
        )
        self.assertEqual(
            {"since": "2026-12-22", "until": "2026-12-22"},
            utc_res["windows"]["previous"],
        )
        self.assertNotEqual(
            utc_res["metrics"]["requests"],
            shanghai_res["metrics"]["requests"],
        )
        if _metric_value(utc_res["metrics"]["requests"], "current") is not None:
            self.assertEqual(0, utc_res["metrics"]["requests"]["current"])
            self.assertEqual(1, utc_res["metrics"]["requests"]["previous"])
            self.assertEqual(1, shanghai_res["metrics"]["requests"]["current"])
            self.assertEqual(0, shanghai_res["metrics"]["requests"]["previous"])

    def test_unpriced_and_uncertain_pricing_emits_unpriced_finding(self) -> None:
        # Case 1: Current period contains an unpriced model.
        cur_unpriced = audit_cli.build_audit(
            _sample_records(),
            period="week",
            today=ANCHOR_TODAY,
        )
        self.assertIn("unpriced", _finding_codes(cur_unpriced))

        # Case 2: Only previous period contains an unpriced model.
        prev_only_unpriced_records = [
            _make_record(
                ts="2026-12-22T10:00:00Z",
                day="2026-12-22",
                source="claude",
                model="claude-sonnet-5",
                inp=500_000,
                out=50_000,
            ),
            _make_record(
                ts="2026-12-12T10:00:00Z",
                day="2026-12-12",
                source="gemini",
                model="unpriced-previous-model-abc",
                inp=300_000,
                out=30_000,
            ),
        ]
        prev_unpriced = audit_cli.build_audit(
            prev_only_unpriced_records,
            period="week",
            today=ANCHOR_TODAY,
        )
        self.assertIn("unpriced", _finding_codes(prev_unpriced))

        # Case 3: Uncertain billing metadata and missing billing block must be handled safely.
        uncertain_unpriced = _make_record(
            ts="2026-12-22T11:00:00Z",
            day="2026-12-22",
            source="claude",
            model="unpriced-uncertain-model",
            inp=250_000,
            out=25_000,
        )
        uncertain_unpriced["billing"]["uncertain"] = True
        no_billing_rec = _make_record(
            ts="2026-12-13T11:00:00Z",
            day="2026-12-13",
            source="claude",
            model="claude-sonnet-5",
            inp=100_000,
            out=10_000,
            include_billing=False,
        )
        uncertain_res = audit_cli.build_audit(
            [uncertain_unpriced, no_billing_rec],
            period="week",
            today=ANCHOR_TODAY,
        )
        json.dumps(uncertain_res)
        self.assertEqual(1, uncertain_res["schema"])
        self.assertIn("unpriced", _finding_codes(uncertain_res))

        # Case 4: Fully priced records in both periods should not emit unpriced.
        fully_priced = [
            _make_record(
                ts="2026-12-22T10:00:00Z",
                day="2026-12-22",
                source="claude",
                model="claude-sonnet-5",
                inp=400_000,
                out=40_000,
            ),
            _make_record(
                ts="2026-12-12T10:00:00Z",
                day="2026-12-12",
                source="claude",
                model="claude-sonnet-5",
                inp=400_000,
                out=40_000,
            ),
        ]
        priced_res = audit_cli.build_audit(
            fully_priced,
            period="week",
            today=ANCHOR_TODAY,
        )
        self.assertNotIn("unpriced", _finding_codes(priced_res))

    def test_empty_and_incomplete_data_handling(self) -> None:
        empty_res = audit_cli.build_audit([], period="week", today=ANCHOR_TODAY)
        json.dumps(empty_res)
        self.assertEqual(1, empty_res["schema"])
        self.assertEqual("week", empty_res["period"])
        self.assertIn("windows", empty_res)
        self.assertIn("metrics", empty_res)
        _finding_codes(empty_res)

        for lang in ("en", "zh"):
            rc, out, _ = _run_cli_capture(
                ["audit", "--period", "week", "--lang", lang],
                records_loader=lambda: [],
            )
            self.assertIn(rc, (0, None))
            self.assertTrue(out.strip(), f"Expected non-empty output for --lang {lang}")

        # Incomplete data: only current period populated, previous period empty.
        cur_only = [
            _make_record(
                ts="2026-12-21T09:00:00Z",
                day="2026-12-21",
                source="claude",
                model="claude-sonnet-5",
                inp=100_000,
                out=20_000,
            )
        ]
        cur_only_res = audit_cli.build_audit(cur_only, period="week", today=ANCHOR_TODAY)
        json.dumps(cur_only_res)
        self.assertEqual(1, cur_only_res["schema"])
        _finding_codes(cur_only_res)

        # Incomplete data: only previous period populated, current period empty.
        prev_only = [
            _make_record(
                ts="2026-12-12T09:00:00Z",
                day="2026-12-12",
                source="claude",
                model="claude-sonnet-5",
                inp=100_000,
                out=20_000,
            )
        ]
        prev_only_res = audit_cli.build_audit(prev_only, period="week", today=ANCHOR_TODAY)
        json.dumps(prev_only_res)
        self.assertEqual(1, prev_only_res["schema"])
        _finding_codes(prev_only_res)

    def test_privacy_no_paths_sessions_or_prompt_text(self) -> None:
        secret_cwd = "/Users/private-dev/confidential-repo"
        secret_session = "session-private-uuid-987654321"
        secret_title = "CONFIDENTIAL_USER_PROMPT_PAYLOAD"

        records = _sample_records() + [
            _make_record(
                ts="2026-12-22T15:00:00Z",
                day="2026-12-22",
                source="claude",
                model="claude-sonnet-5",
                inp=800_000,
                out=80_000,
                cwd=secret_cwd,
                session=secret_session,
            )
        ]
        records[-1]["title"] = secret_title

        forbidden = (
            "/synthetic/secret-project",
            "secret-session-12345678",
            "SENSITIVE_PROMPT_TEXT",
            secret_cwd,
            secret_session,
            secret_title,
        )

        for anonymize in (False, True):
            payload = audit_cli.build_audit(
                records,
                period="week",
                today=ANCHOR_TODAY,
                anonymize=anonymize,
            )
            dumped = json.dumps(payload)
            for token in forbidden:
                self.assertNotIn(token, dumped)

        for argv in (
            ["audit", "--period", "week", "--json"],
            ["audit", "--period", "week", "--lang", "en"],
            ["audit", "--period", "week", "--lang", "zh"],
            ["audit", "--period", "week", "--anonymize", "--lang", "en"],
        ):
            rc, out, _ = _run_cli_capture(argv, records_loader=lambda: list(records))
            self.assertIn(rc, (0, None))
            for token in forbidden:
                self.assertNotIn(token, out)

    def test_anonymize_hides_models_and_custom_sources(self) -> None:
        custom_source = "corp-internal-gateway-tool"
        private_model = "custom-private-model-omega-99"
        known_model = "claude-sonnet-5"

        records = [
            _make_record(
                ts="2026-12-22T10:00:00Z",
                day="2026-12-22",
                source=custom_source,
                model=private_model,
                inp=2_000_000,
                out=200_000,
            ),
            _make_record(
                ts="2026-12-21T10:00:00Z",
                day="2026-12-21",
                source="claude",
                model=known_model,
                inp=3_000_000,
                out=300_000,
            ),
            _make_record(
                ts="2026-12-12T10:00:00Z",
                day="2026-12-12",
                source="claude",
                model=known_model,
                inp=200_000,
                out=20_000,
            ),
        ]

        anon_payload = audit_cli.build_audit(
            records,
            period="week",
            today=ANCHOR_TODAY,
            anonymize=True,
        )
        self.assertEqual(1, anon_payload["schema"])
        _finding_codes(anon_payload)
        dumped = json.dumps(anon_payload)
        for sensitive in (custom_source, private_model, known_model):
            self.assertNotIn(sensitive, dumped)

        for argv in (
            ["audit", "--period", "week", "--anonymize", "--json"],
            ["audit", "--period", "week", "--anonymize", "--lang", "en"],
            ["audit", "--period", "week", "--anonymize", "--lang", "zh"],
        ):
            rc, out, _ = _run_cli_capture(argv, records_loader=lambda: list(records))
            self.assertIn(rc, (0, None))
            for sensitive in (custom_source, private_model, known_model):
                self.assertNotIn(sensitive, out)

    def test_cache_drop_threshold_and_minimum_request_guard(self) -> None:
        def _make_period_batch(
            *,
            count: int,
            day: str,
            inp: int,
            cache_read: int,
        ) -> list[dict]:
            return [
                _make_record(
                    ts=f"{day}T10:{idx:02d}:00Z",
                    day=day,
                    source="claude",
                    model="claude-sonnet-5",
                    inp=inp,
                    out=1_000,
                    cache_read=cache_read,
                )
                for idx in range(count)
            ]

        # Below minimum request threshold (< 10 requests in each period) despite large drop.
        below_min = _make_period_batch(
            count=9,
            day="2026-12-12",
            inp=20_000,
            cache_read=80_000,
        ) + _make_period_batch(
            count=9,
            day="2026-12-22",
            inp=90_000,
            cache_read=10_000,
        )
        below_min_codes = _finding_codes(
            audit_cli.build_audit(below_min, period="week", today=ANCHOR_TODAY)
        )
        self.assertFalse(any("cache" in code.lower() for code in below_min_codes))

        # Enough requests (>= 10), but drop is only 10 percentage points (< 15pp).
        small_drop = _make_period_batch(
            count=12,
            day="2026-12-12",
            inp=50_000,
            cache_read=50_000,
        ) + _make_period_batch(
            count=12,
            day="2026-12-22",
            inp=60_000,
            cache_read=40_000,
        )
        small_drop_codes = _finding_codes(
            audit_cli.build_audit(small_drop, period="week", today=ANCHOR_TODAY)
        )
        self.assertFalse(any("cache" in code.lower() for code in small_drop_codes))

        # Qualifying drop: >= 10 requests in both periods and 60pp cache hit drop (>= 15pp).
        qualifying_drop = _make_period_batch(
            count=12,
            day="2026-12-12",
            inp=20_000,
            cache_read=80_000,
        ) + _make_period_batch(
            count=12,
            day="2026-12-22",
            inp=80_000,
            cache_read=20_000,
        )
        qualifying_codes = _finding_codes(
            audit_cli.build_audit(qualifying_drop, period="week", today=ANCHOR_TODAY)
        )
        self.assertTrue(
            any("cache" in code.lower() for code in qualifying_codes),
            f"Expected a cache drop finding code, got {qualifying_codes!r}",
        )

    def test_demo_mode_offline_and_does_not_read_logs(self) -> None:
        def _forbidden_loader():
            raise AssertionError("records_loader must not be called in --demo mode")

        with mock.patch(
            "tokens_cli.readers.read_all",
            side_effect=AssertionError("readers.read_all must not be called in --demo mode"),
        ):
            rc_json, out_json, _ = _run_cli_capture(
                ["audit", "--demo", "--json"],
                records_loader=_forbidden_loader,
            )
            self.assertIn(rc_json, (0, None))
            parsed = json.loads(out_json)
            self.assertEqual(1, parsed.get("schema"))
            self.assertIn("period", parsed)
            self.assertIn("windows", parsed)
            self.assertIn("metrics", parsed)
            _finding_codes(parsed)

            for lang in ("en", "zh"):
                rc_txt, out_txt, _ = _run_cli_capture(
                    ["audit", "--demo", "--lang", lang],
                    records_loader=_forbidden_loader,
                )
                self.assertIn(rc_txt, (0, None))
                self.assertTrue(out_txt.strip())

    def test_control_characters_sanitized_in_terminal_output(self) -> None:
        poisoned_model = "\x1b[31mFAKE_RED\x1b[0m\x07\x08\r\x00\x9b2J-model"
        poisoned_source = "tool-\x1b]0;PWNED_TITLE\x07\r"
        records = [
            _make_record(
                ts="2026-12-22T12:00:00Z",
                day="2026-12-22",
                source=poisoned_source,
                model=poisoned_model,
                inp=500_000,
                out=50_000,
                cwd="/tmp/\x1b[31msecret",
                session="sess-\x07\x1b[2J",
            ),
            _make_record(
                ts="2026-12-12T12:00:00Z",
                day="2026-12-12",
                source="claude",
                model="claude-sonnet-5",
                inp=100_000,
                out=10_000,
            ),
        ]

        # JSON aggregation must remain valid JSON.
        payload = audit_cli.build_audit(records, period="week", today=ANCHOR_TODAY)
        json.dumps(payload)

        # Rendered terminal output must not pass through untrusted control sequences.
        for lang in ("en", "zh"):
            rc, out, _ = _run_cli_capture(
                ["audit", "--period", "week", "--lang", lang],
                records_loader=lambda: list(records),
            )
            self.assertIn(rc, (0, None))
            for bad_seq in ("\x1b[31m", "\x1b]0;", "\x07", "\x08", "\x00", "\x9b", "\r"):
                self.assertNotIn(bad_seq, out)

    def test_cli_source_filter_read_all_and_deterministic_findings(self) -> None:
        records = _sample_records()

        # Filtering to --source claude excludes the unpriced gemini record.
        rc, out, _ = _run_cli_capture(
            ["audit", "--period", "week", "--source", "claude", "--json"],
            records_loader=lambda: list(records),
        )
        self.assertIn(rc, (0, None))
        claude_payload = json.loads(out)
        self.assertEqual(1, claude_payload["schema"])
        self.assertNotIn("unpriced", _finding_codes(claude_payload))

        # Findings ordering must be stable regardless of input record order.
        forward = audit_cli.build_audit(records, period="week", today=ANCHOR_TODAY)
        reverse = audit_cli.build_audit(
            list(reversed(records)),
            period="week",
            today=ANCHOR_TODAY,
        )
        self.assertEqual(_finding_codes(forward), _finding_codes(reverse))

        # Bilingual terminal output should include actionable next-step guidance.
        for lang in ("en", "zh"):
            rc_lang, out_lang, _ = _run_cli_capture(
                ["audit", "--period", "week", "--lang", lang],
                records_loader=lambda: list(records),
            )
            self.assertIn(rc_lang, (0, None))
            self.assertIn("tokens", out_lang.lower())

        # Default real-data path must read logs via readers.read_all(use_cache=False).
        with mock.patch("tokens_cli.readers.read_all", return_value=[]) as mock_read:
            rc_default, out_default, _ = _run_cli_capture(
                ["audit", "--period", "week", "--json"],
                records_loader=None,
            )
            self.assertIn(rc_default, (0, None))
            json.loads(out_default)
            mock_read.assert_called_once()
            _, kwargs = mock_read.call_args
            self.assertIs(False, kwargs.get("use_cache"))

    def test_run_cli_zh_cp1252_stream_does_not_crash(self) -> None:
        raw_out = io.BytesIO()
        raw_err = io.BytesIO()
        out_cp = io.TextIOWrapper(raw_out, encoding="cp1252", errors="strict")
        err_cp = io.TextIOWrapper(raw_err, encoding="cp1252", errors="strict")
        with contextlib.redirect_stdout(out_cp), contextlib.redirect_stderr(err_cp):
            rc = audit_cli.run_cli(
                ["audit", "--demo", "--lang", "zh"],
                today=ANCHOR_TODAY,
            )
            rc_err = audit_cli.run_cli(
                ["audit", "--demo", "--lang", "zh", "--timezone", "Mars/Olympus"],
                today=ANCHOR_TODAY,
            )
        out_cp.flush()
        err_cp.flush()
        self.assertEqual(rc, 0)
        self.assertEqual(rc_err, 2)
        self.assertIn("tokens compare", raw_out.getvalue().decode("cp1252"))
        self.assertTrue(raw_err.getvalue().decode("cp1252").strip())


if __name__ == "__main__":
    unittest.main()
