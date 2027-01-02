"""Accuracy, privacy, and CLI safety tests for tokens_cli.audit_cli."""

from __future__ import annotations

import contextlib
import copy
from datetime import date
from decimal import Decimal
import io
import json
import re
import unittest
from unittest import mock

from tests import _hermetic  # noqa: F401
from tests.test_diff_cli import _make_record, _sample_records
from tokens_cli import audit_cli, audit_core, config, diff_cli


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


def _base_diff(**overrides) -> dict:
    payload = {
        "schema": 1,
        "anonymized": False,
        "metrics": {
            "requests": {"current": 40, "previous": 40},
            "total_tokens": {"current": 2_000_000, "previous": 2_000_000},
            "cost_usd": {"current": 10.0, "previous": 10.0},
            "unpriced_tokens": {"current": 0, "previous": 0},
            "cache_hit_rate": {"current": 0.72, "previous": 0.70},
        },
        "sources": [],
        "models": [],
        "projects": [],
    }
    payload.update(overrides)
    return payload


class AuditEfficiencyTests(unittest.TestCase):
    """Comprehensive tests for audit_core.analyze_efficiency."""

    def _assert_contract(self, result: dict) -> None:
        raw = json.dumps(result, allow_nan=False)
        self.assertIsInstance(raw, str)
        self.assertEqual(1, result.get("schema"))
        self.assertIn("score", result)
        self.assertIn("grade", result)
        self.assertIn("anonymized", result)
        self.assertIsInstance(result.get("deductions"), list)
        self.assertIsInstance(result.get("recommendations"), list)
        self.assertIsInstance(result.get("summary"), dict)
        sev_rank = {"high": 0, "medium": 1, "low": 2}
        prev_key = None
        ded_map = {}
        for ded in result["deductions"]:
            self.assertIsInstance(ded["code"], str)
            self.assertIsInstance(ded["points"], int)
            self.assertGreater(ded["points"], 0)
            detail = ded["detail"]
            self.assertEqual(detail, detail.strip())
            self.assertNotRegex(detail, r"[\x00-\x1f\x7f-\x9f]")
            detail.encode("cp1252", errors="strict")
            ded_map[ded["code"]] = ded["points"]
        for rec in result["recommendations"]:
            self.assertIn(rec["severity"], sev_rank)
            for lang_key in ("en", "zh"):
                text = rec[lang_key]
                self.assertIsInstance(text, str)
                self.assertTrue(text.strip())
                self.assertNotRegex(text, r"[\x00-\x1f\x7f-\x9f]")
            rec["en"].encode("cp1252", errors="strict")
            self.assertIsInstance(rec["evidence"], dict)
            json.dumps(rec["evidence"], allow_nan=False)
            key = (sev_rank[rec["severity"]], -ded_map[rec["code"]], rec["code"])
            if prev_key is not None:
                self.assertLessEqual(prev_key, key)
            prev_key = key

    def test_perfect_score_aplus(self) -> None:
        res = audit_core.analyze_efficiency(_base_diff())
        self._assert_contract(res)
        self.assertEqual(100, res["score"])
        self.assertEqual("A+", res["grade"])
        self.assertEqual([], res["deductions"])
        self.assertEqual([], res["recommendations"])
        self.assertTrue(res["summary"]["has_data"])
        self.assertEqual(0, res["summary"]["deduction_total"])

    def test_empty_and_malformed_inputs(self) -> None:
        for bad in (
            None,
            [],
            "not-a-dict",
            123,
            {},
            {"metrics": "invalid"},
            {
                "metrics": {
                    "requests": {"current": 0, "previous": 12},
                    "total_tokens": {"current": 0, "previous": 500_000},
                    "cost_usd": {"current": 0.0, "previous": 5.0},
                    "unpriced_tokens": {"current": 0, "previous": 0},
                    "cache_hit_rate": {"current": None, "previous": 0.6},
                }
            },
            {
                "metrics": {
                    "requests": {"current": True, "previous": False},
                    "total_tokens": {"current": float("nan"), "previous": float("inf")},
                    "cost_usd": {"current": -10.0, "previous": float("-inf")},
                    "unpriced_tokens": {"current": True, "previous": -1},
                    "cache_read_rate": {"current": 1.5, "previous": -0.2},
                    "cache_hit_rate": {"current": float("nan"), "previous": True},
                }
            },
            {
                "metrics": {
                    "requests": {"current": 10**400, "previous": 10**400},
                    "total_tokens": {"current": 10**400, "previous": 1},
                    "cost_usd": {"current": 10**400, "previous": 1},
                    "unpriced_tokens": {"current": 10**400, "previous": 0},
                }
            },
        ):
            res = audit_core.analyze_efficiency(bad)  # type: ignore[arg-type]
            self._assert_contract(res)
            self.assertIsNone(res["score"])
            self.assertIsNone(res["grade"])
            self.assertFalse(res["summary"]["has_data"])
            self.assertEqual([], res["deductions"])
            self.assertEqual([], res["recommendations"])

    def test_extreme_finite_floats_stay_strict_json(self) -> None:
        extreme = {
            "metrics": {
                "requests": {"current": 5, "previous": 5},
                "total_tokens": {"current": 1e-300, "previous": 1e300},
                "cost_usd": {"current": 1e300, "previous": 1e-300},
                "unpriced_tokens": {"current": 0, "previous": 0},
                "cache_hit_rate": {"current": 0.8, "previous": 0.8},
            },
            "models": [
                {
                    "model": "claude-sonnet-5",
                    "delta_cost_usd": 1e300,
                    "current_unpriced_tokens": 0,
                    "previous_unpriced_tokens": 0,
                }
            ],
        }
        res = audit_core.analyze_efficiency(extreme)
        self._assert_contract(res)
        self.assertIsNotNone(res["score"])
        self.assertGreaterEqual(res["score"], 0)
        self.assertLessEqual(res["score"], 100)

    def test_cache_efficiency_rules_and_fallback_derivation(self) -> None:
        # Healthy boundary: 0.40 with 0.09 drop -> no deduction.
        healthy = _base_diff()
        healthy["metrics"]["cache_hit_rate"] = {"current": 0.40, "previous": 0.49}
        res_ok = audit_core.analyze_efficiency(healthy)
        self._assert_contract(res_ok)
        self.assertEqual(100, res_ok["score"])

        # Exact 10pp drop while staying >= 0.40 -> 6pt deduction (grade A).
        drop_only = _base_diff()
        drop_only["metrics"]["cache_hit_rate"] = {"current": 0.50, "previous": 0.60}
        res_drop = audit_core.analyze_efficiency(drop_only)
        self._assert_contract(res_drop)
        self.assertEqual(94, res_drop["score"])
        self.assertEqual("A", res_drop["grade"])
        self.assertEqual(["cache_efficiency"], [d["code"] for d in res_drop["deductions"]])
        self.assertAlmostEqual(10.0, res_drop["recommendations"][0]["evidence"]["drop_pp"], places=4)

        # Low rate without previous rate -> deduction.
        low_only = _base_diff()
        low_only["metrics"]["cache_hit_rate"] = {"current": 0.35, "previous": None}
        res_low = audit_core.analyze_efficiency(low_only)
        self._assert_contract(res_low)
        self.assertEqual(90, res_low["score"])
        self.assertEqual("medium", res_low["recommendations"][0]["severity"])

        # Combined severe low + big drop -> capped at 25pt, severity high.
        severe = _base_diff()
        severe["metrics"]["cache_read_rate"] = {"current": 0.12, "previous": 0.62}
        severe["metrics"]["cache_hit_rate"] = {"current": 0.90, "previous": 0.90}
        res_severe = audit_core.analyze_efficiency(severe)
        self._assert_contract(res_severe)
        self.assertEqual(75, res_severe["score"])
        self.assertEqual("B", res_severe["grade"])
        self.assertEqual("high", res_severe["recommendations"][0]["severity"])
        self.assertEqual(25, res_severe["deductions"][0]["points"])

        # Derived cache rate from raw token counters when rate keys are absent.
        derived = {
            "metrics": {
                "requests": {"current": 20, "previous": 20},
                "total_tokens": {"current": 1_000_000, "previous": 1_000_000},
                "input_tokens": {"current": 800_000, "previous": 300_000},
                "cache_read_tokens": {"current": 200_000, "previous": 700_000},
                "cache_write_tokens": {"current": 0, "previous": 0},
                "cost_usd": {"current": 10.0, "previous": 10.0},
                "unpriced_tokens": {"current": 0, "previous": 0},
            }
        }
        res_derived = audit_core.analyze_efficiency(derived)
        self._assert_contract(res_derived)
        self.assertEqual(["cache_efficiency"], [d["code"] for d in res_derived["deductions"]])
        self.assertAlmostEqual(0.2, res_derived["recommendations"][0]["evidence"]["current_rate"], places=4)
        self.assertAlmostEqual(0.7, res_derived["recommendations"][0]["evidence"]["previous_rate"], places=4)

    def test_spend_driver_attribution_and_guards(self) -> None:
        # Total spend +40% (10 -> 14), model accounts for +3.0 / +4.0 = 75%.
        # Keep unit cost flat by scaling tokens +40% too.
        spike = _base_diff(
            metrics={
                "requests": {"current": 50, "previous": 40},
                "total_tokens": {"current": 2_800_000, "previous": 2_000_000},
                "cost_usd": {"current": 14.0, "previous": 10.0},
                "unpriced_tokens": {"current": 0, "previous": 0},
                "cache_hit_rate": {"current": 0.70, "previous": 0.70},
            },
            models=[
                {
                    "model": "claude-opus-4",
                    "label": "Claude Opus 4",
                    "delta_cost_usd": 3.0,
                    "current_unpriced_tokens": 0,
                    "previous_unpriced_tokens": 0,
                },
                {
                    "model": "claude-sonnet-5",
                    "delta_cost_usd": 1.0,
                    "current_unpriced_tokens": 0,
                    "previous_unpriced_tokens": 0,
                },
            ],
        )
        res = audit_core.analyze_efficiency(spike)
        self._assert_contract(res)
        self.assertEqual(["spend_driver"], [d["code"] for d in res["deductions"]])
        ev = res["recommendations"][0]["evidence"]
        self.assertEqual("model", ev["scope"])
        self.assertEqual("Claude Opus 4", ev["driver"])
        self.assertAlmostEqual(75.0, ev["share_pct"], places=2)

        # Deterministic ordering when input rows are reversed.
        spike_rev = dict(spike, models=list(reversed(spike["models"])))
        self.assertEqual(res, audit_core.analyze_efficiency(spike_rev))

        # Project driver path sanitization even when anonymize=False.
        proj_spike = _base_diff(
            metrics=spike["metrics"],
            projects=[
                {
                    "project": "/Users/alice/private-repo",
                    "delta_cost_usd": 3.5,
                    "current_unpriced_tokens": 0,
                    "previous_unpriced_tokens": 0,
                }
            ],
        )
        res_proj = audit_core.analyze_efficiency(proj_spike, anonymize=False)
        self._assert_contract(res_proj)
        dumped_proj = json.dumps(res_proj, allow_nan=False)
        self.assertNotIn("/Users/alice/private-repo", dumped_proj)
        self.assertEqual("Project", res_proj["recommendations"][0]["evidence"]["driver"])

        # Spend increase < 25% -> no spend_driver.
        small = _base_diff(
            metrics={
                "requests": {"current": 40, "previous": 40},
                "total_tokens": {"current": 2_400_000, "previous": 2_000_000},
                "cost_usd": {"current": 12.0, "previous": 10.0},
                "unpriced_tokens": {"current": 0, "previous": 0},
                "cache_hit_rate": {"current": 0.70, "previous": 0.70},
            },
            models=[{"model": "claude-opus-4", "delta_cost_usd": 2.0}],
        )
        self.assertEqual([], audit_core.analyze_efficiency(small)["deductions"])

        # Share < 50% or row has unpriced/bool/NaN -> no spend_driver.
        dispersed = _base_diff(
            metrics=spike["metrics"],
            models=[
                {"model": "m1", "delta_cost_usd": 1.8},
                {"model": "m2", "delta_cost_usd": 3.5, "current_unpriced_tokens": 10},
                {"model": "m3", "delta_cost_usd": 3.5, "previous_unpriced_tokens": True},
                {"model": "m4", "delta_cost_usd": float("nan")},
                {"model": "m5", "delta_cost_usd": True},
            ],
        )
        self.assertEqual([], audit_core.analyze_efficiency(dispersed)["deductions"])

    def test_unpriced_blindspot_thresholds(self) -> None:
        # 9.9% unpriced -> no deduction.
        below = _base_diff()
        below["metrics"]["unpriced_tokens"] = {"current": 198_000, "previous": 0}
        self.assertEqual([], audit_core.analyze_efficiency(below)["deductions"])

        # Exact 10.0% -> 10pt medium, suggests update & override.
        exact = _base_diff()
        exact["metrics"]["unpriced_tokens"] = {"current": 200_000, "previous": 0}
        res = audit_core.analyze_efficiency(exact)
        self._assert_contract(res)
        self.assertEqual(90, res["score"])
        self.assertEqual("A", res["grade"])
        rec = res["recommendations"][0]
        self.assertEqual("unpriced_blindspot", rec["code"])
        self.assertEqual("medium", rec["severity"])
        self.assertIn("tokens pricing update", rec["en"])
        self.assertIn("tokens pricing override", rec["en"])
        self.assertIn("tokens pricing update", rec["zh"])
        self.assertIn("tokens pricing override", rec["zh"])

        # 55% unpriced -> 25pt high.
        heavy = _base_diff()
        heavy["metrics"]["unpriced_tokens"] = {"current": 1_100_000, "previous": 0}
        res_heavy = audit_core.analyze_efficiency(heavy)
        self._assert_contract(res_heavy)
        self.assertEqual(75, res_heavy["score"])
        self.assertEqual("high", res_heavy["recommendations"][0]["severity"])

    def test_unit_cost_creep_and_combined_grade_d(self) -> None:
        # Proportional spend + token growth -> flat $/1M -> no unit_cost_creep.
        flat = _base_diff(
            metrics={
                "requests": {"current": 80, "previous": 40},
                "total_tokens": {"current": 4_000_000, "previous": 2_000_000},
                "cost_usd": {"current": 20.0, "previous": 10.0},
                "unpriced_tokens": {"current": 0, "previous": 0},
                "cache_hit_rate": {"current": 0.70, "previous": 0.70},
            }
        )
        self.assertEqual([], audit_core.analyze_efficiency(flat)["deductions"])

        # Exact +25% $/1M ($5.00 -> $6.25 per 1M).
        creep = _base_diff(
            metrics={
                "requests": {"current": 40, "previous": 40},
                "total_tokens": {"current": 2_000_000, "previous": 2_000_000},
                "cost_usd": {"current": 12.5, "previous": 10.0},
                "unpriced_tokens": {"current": 0, "previous": 0},
                "cache_hit_rate": {"current": 0.70, "previous": 0.70},
            }
        )
        res_creep = audit_core.analyze_efficiency(creep)
        self._assert_contract(res_creep)
        self.assertEqual(["unit_cost_creep"], [d["code"] for d in res_creep["deductions"]])
        ev = res_creep["recommendations"][0]["evidence"]
        self.assertAlmostEqual(5.0, ev["previous_usd_per_1m"], places=4)
        self.assertAlmostEqual(6.25, ev["current_usd_per_1m"], places=4)
        self.assertAlmostEqual(25.0, ev["change_pct"], places=2)

        # All 4 severe deductions combine to score < 55 (grade D) and sort deterministically.
        worst = _base_diff(
            metrics={
                "requests": {"current": 60, "previous": 40},
                "total_tokens": {"current": 2_000_000, "previous": 2_000_000},
                "cost_usd": {"current": 22.0, "previous": 10.0},
                "unpriced_tokens": {"current": 1_200_000, "previous": 0},
                "cache_hit_rate": {"current": 0.10, "previous": 0.65},
            },
            models=[
                {
                    "model": "expensive-model-pro",
                    "delta_cost_usd": 11.0,
                    "current_unpriced_tokens": 0,
                    "previous_unpriced_tokens": 0,
                }
            ],
        )
        res_worst = audit_core.analyze_efficiency(worst)
        self._assert_contract(res_worst)
        self.assertEqual("D", res_worst["grade"])
        self.assertEqual(12, res_worst["score"])
        self.assertEqual(
            ["cache_efficiency", "unpriced_blindspot", "unit_cost_creep", "spend_driver"],
            [r["code"] for r in res_worst["recommendations"]],
        )
        self.assertEqual(4, res_worst["summary"]["finding_count"])

    def test_grade_boundaries(self) -> None:
        self.assertEqual("A+", audit_core._grade_for(100))
        self.assertEqual("A+", audit_core._grade_for(95))
        self.assertEqual("A", audit_core._grade_for(94))
        self.assertEqual("A", audit_core._grade_for(85))
        self.assertEqual("B", audit_core._grade_for(84))
        self.assertEqual("B", audit_core._grade_for(70))
        self.assertEqual("C", audit_core._grade_for(69))
        self.assertEqual("C", audit_core._grade_for(55))
        self.assertEqual("D", audit_core._grade_for(54))
        self.assertEqual("D", audit_core._grade_for(0))

    def test_anonymize_privacy_canary_and_control_chars(self) -> None:
        secret_model = "CANARY-PRIVATE-MODEL-999"
        secret_source = "CANARY-INTERNAL-TOOL-888"
        secret_project = "CANARY-SECRET-PROJECT-777"
        secret_label = "CANARY-LABEL-666"
        poisoned = {
            "anonymized": False,
            "metrics": {
                "requests": {"current": 40, "previous": 40},
                "total_tokens": {"current": 2_000_000, "previous": 2_000_000},
                "cost_usd": {"current": 20.0, "previous": 10.0},
                "unpriced_tokens": {"current": 0, "previous": 0},
                "cache_hit_rate": {"current": 0.20, "previous": 0.70},
            },
            "models": [{"model": secret_model, "label": secret_label, "delta_cost_usd": 9.0}],
            "sources": [{"source": secret_source, "delta_cost_usd": 9.0}],
            "projects": [{"project": secret_project, "delta_cost_usd": 9.0}],
        }
        for res in (
            audit_core.analyze_efficiency(poisoned, anonymize=True),
            audit_core.analyze_efficiency(dict(poisoned, anonymized=True), anonymize=False),
        ):
            self._assert_contract(res)
            self.assertTrue(res["anonymized"])
            dumped = json.dumps(res, allow_nan=False)
            for canary in (secret_model, secret_source, secret_project, secret_label):
                self.assertNotIn(canary, dumped)

        # Control characters in names must never pass into output.
        ctrl_diff = _base_diff(
            metrics=poisoned["metrics"],
            models=[{"model": "\x1b[31mFAKE\x07\r\n", "label": "bad\x1b]0;title\x07", "delta_cost_usd": 9.0}],
        )
        res_ctrl = audit_core.analyze_efficiency(ctrl_diff, anonymize=False)
        self._assert_contract(res_ctrl)
        self.assertEqual("Model", next(r for r in res_ctrl["recommendations"] if r["code"] == "spend_driver")["evidence"]["driver"])

    def test_integration_with_build_diff_and_findings_for_regression(self) -> None:
        records = _sample_records()
        diff = diff_cli.build_diff(records, period="week", today=ANCHOR_TODAY, anonymize=False)
        findings_before = audit_core.findings_for(diff, anonymize=False)
        eff = audit_core.analyze_efficiency(diff, anonymize=False)
        findings_after = audit_core.findings_for(diff, anonymize=False)
        self._assert_contract(eff)
        self.assertEqual(findings_before, findings_after)
        self.assertIsNotNone(eff["score"])
        self.assertIn(eff["grade"], ("A+", "A", "B", "C", "D"))


class ModelOpportunitiesTests(unittest.TestCase):
    """Comprehensive tests for audit_core.analyze_model_opportunities."""

    def _assert_contract(self, result: dict) -> None:
        raw = json.dumps(result, allow_nan=False)
        self.assertIsInstance(raw, str)
        self.assertEqual(1, result.get("schema"))
        self.assertIsInstance(result.get("models"), list)
        self.assertIsInstance(result.get("summary"), dict)
        for row in result["models"]:
            self.assertIsInstance(row["model"], str)
            self.assertNotRegex(row["model"], r"[\x00-\x1f\x7f-\x9f]")
            self.assertGreaterEqual(row["calls"], 1)
            self.assertGreaterEqual(row["spend_usd"], 0.0)
            self.assertGreaterEqual(row["potential_cache_savings_usd"], 0.0)
            self.assertIsInstance(row["cache_optimization_eligible"], bool)

    def test_exact_decimal_matrix_and_deterministic_sorting(self) -> None:
        # claude-sonnet-5: $2 in / $10 out / $0.20 cr / $2.50 cw per 1M
        # gpt-5.5:         $5 in / $30 out / $0.50 cr per 1M
        records = [
            _make_record(
                ts="2026-12-23T10:00:00Z",
                day="2026-12-23",
                source="claude",
                model="claude-sonnet-5",
                inp=1_000_000,
                out=200_000,
                cache_read=0,
            ),
            _make_record(
                ts="2026-12-23T11:00:00Z",
                day="2026-12-23",
                source="openai",
                model="gpt-5.5",
                inp=1_000_000,
                out=100_000,
                cache_read=0,
            ),
            # Already above 50% target (75% hit) -> $0 savings
            _make_record(
                ts="2026-12-23T12:00:00Z",
                day="2026-12-23",
                source="google",
                model="gemini-4-neon",  # $3 in / $15 out / $0.15 cr
                inp=250_000,
                out=50_000,
                cache_read=750_000,
            ),
        ]
        res = audit_core.analyze_model_opportunities(records, target_cache_hit=0.5, min_spend_usd=0.01)
        self._assert_contract(res)
        self.assertEqual(res, audit_core.analyze_model_opportunities(list(reversed(records)), target_cache_hit=0.5, min_spend_usd=0.01))
        self.assertEqual(["gpt-5.5", "claude-sonnet-5", "gemini-4-neon"], [r["model"] for r in res["models"]])

        gpt = res["models"][0]
        self.assertEqual(1, gpt["calls"])
        self.assertEqual(1_100_000, gpt["tokens"])
        # spend = 1*5 + 0.1*30 = $8.00
        self.assertAlmostEqual(8.0, gpt["spend_usd"], places=6)
        self.assertAlmostEqual(8.0 / 1.1, gpt["effective_usd_per_1m"], places=4)
        self.assertAlmostEqual(0.0, gpt["cache_hit_rate"], places=6)
        self.assertAlmostEqual(0.1, gpt["output_to_input_ratio"], places=6)
        # savings = 0.5M * (5.0 - 0.5) / 1M = $2.25
        self.assertAlmostEqual(2.25, gpt["potential_cache_savings_usd"], places=6)
        self.assertTrue(gpt["cache_optimization_eligible"])

        sonnet = res["models"][1]
        # spend = 1*2 + 0.2*10 = $4.00; savings = 0.5M * (2.0 - 0.2) / 1M = $0.90
        self.assertAlmostEqual(4.0, sonnet["spend_usd"], places=6)
        self.assertAlmostEqual(0.2, sonnet["output_to_input_ratio"], places=6)
        self.assertAlmostEqual(0.9, sonnet["potential_cache_savings_usd"], places=6)
        self.assertTrue(sonnet["cache_optimization_eligible"])

        gem = res["models"][2]
        self.assertAlmostEqual(0.75, gem["cache_hit_rate"], places=6)
        self.assertEqual(0.0, gem["potential_cache_savings_usd"])
        self.assertFalse(gem["cache_optimization_eligible"])

        self.assertEqual(3, res["summary"]["model_count"])
        self.assertEqual(2, res["summary"]["eligible_count"])
        self.assertAlmostEqual(3.15, res["summary"]["total_potential_cache_savings_usd"], places=6)

    def test_guards_equal_rate_cache_write_cap_and_exact_target_boundary(self) -> None:
        custom_rates = {
            "equal-cache": [Decimal("4"), Decimal("10"), Decimal("4"), None, None],
            "worse-cache": [Decimal("2"), Decimal("10"), Decimal("3"), None, None],
            "no-cache-price": [Decimal("2"), Decimal("10"), None, None, None],
            "good-cache": [Decimal("2"), Decimal("10"), Decimal("0.2"), Decimal("2.5"), None],
            "bad-nan": [Decimal("NaN"), Decimal("10"), Decimal("0.2"), None, None],
            "bad-neg": [Decimal("-2"), Decimal("10"), Decimal("0.2"), None, None],
            "bad-bool": [True, Decimal("10"), Decimal("0.2"), None, None],
            "bad-inf": [Decimal("Infinity"), Decimal("10"), Decimal("0.2"), None, None],
        }
        records = [
            _make_record(ts="2026-12-23T10:00:00Z", day="2026-12-23", source="claude", model="equal-cache", inp=1_000_000),
            _make_record(ts="2026-12-23T10:00:00Z", day="2026-12-23", source="claude", model="worse-cache", inp=1_000_000),
            _make_record(ts="2026-12-23T10:00:00Z", day="2026-12-23", source="claude", model="no-cache-price", inp=1_000_000),
            # Exact target boundary (50% hit rate when target=0.5)
            _make_record(ts="2026-12-23T10:00:00Z", day="2026-12-23", source="claude", model="good-cache", inp=500_000, cache_read=500_000),
            # Invalid rates must be skipped cleanly
            _make_record(ts="2026-12-23T10:00:00Z", day="2026-12-23", source="claude", model="bad-nan", inp=100_000),
            _make_record(ts="2026-12-23T10:00:00Z", day="2026-12-23", source="claude", model="bad-neg", inp=100_000),
            _make_record(ts="2026-12-23T10:00:00Z", day="2026-12-23", source="claude", model="bad-bool", inp=100_000),
            _make_record(ts="2026-12-23T10:00:00Z", day="2026-12-23", source="claude", model="bad-inf", inp=100_000),
        ]
        res = audit_core.analyze_model_opportunities(
            records,
            target_cache_hit=0.5,
            min_spend_usd=0.01,
            rates_table=custom_rates,
        )
        self._assert_contract(res)
        self.assertEqual(4, res["summary"]["unpriced_records"])
        self.assertEqual(0, res["summary"]["eligible_count"])
        for row in res["models"]:
            self.assertEqual(0.0, row["potential_cache_savings_usd"])
            self.assertFalse(row["cache_optimization_eligible"])

        # cache_write heavy record caps shiftable tokens at fresh input_tokens (500k, not 1M)
        cw_rec = _make_record(
            ts="2026-12-23T10:00:00Z",
            day="2026-12-23",
            source="claude",
            model="good-cache",
            inp=500_000,
            cache_read=0,
            cache_write=1_500_000,
        )
        res_cw = audit_core.analyze_model_opportunities(
            [cw_rec],
            target_cache_hit=0.5,
            min_spend_usd=0.01,
            rates_table=custom_rates,
        )
        self._assert_contract(res_cw)
        # prompt=2M, needed=1M, shiftable=min(500k, 1M)=500k -> 0.5 * (2.0 - 0.2) = $0.90
        self.assertAlmostEqual(0.9, res_cw["models"][0]["potential_cache_savings_usd"], places=6)

        # inp == 0 -> output_to_input_ratio is None, savings == 0.0
        zero_inp = _make_record(
            ts="2026-12-23T10:00:00Z",
            day="2026-12-23",
            source="claude",
            model="good-cache",
            inp=0,
            out=100_000,
        )
        res_z = audit_core.analyze_model_opportunities([zero_inp], rates_table=custom_rates)
        self._assert_contract(res_z)
        self.assertIsNone(res_z["models"][0]["output_to_input_ratio"])
        self.assertEqual(0.0, res_z["models"][0]["potential_cache_savings_usd"])

    def test_malformed_inputs_min_spend_and_privacy(self) -> None:
        custom_rates = {
            "zhipu/glm-5.4": [Decimal("2"), Decimal("8"), Decimal("0.2"), None, None],
            "/Users/alice/private-model": [Decimal("2"), Decimal("8"), Decimal("0.2"), None, None],
            "bad\x1b[31mmodel": [Decimal("2"), Decimal("8"), Decimal("0.2"), None, None],
            "cheap": [Decimal("1"), Decimal("1"), Decimal("0.1"), None, None],
        }
        for bad in (None, "not-a-list", {}, 123, []):
            res = audit_core.analyze_model_opportunities(bad, rates_table=custom_rates)  # type: ignore[arg-type]
            self._assert_contract(res)
            self.assertEqual([], res["models"])

        # Bad kwargs safely fallback/clamp
        res_kw = audit_core.analyze_model_opportunities(
            [],
            target_cache_hit=True,  # type: ignore[arg-type]
            min_spend_usd=float("nan"),
            rates_table=custom_rates,
        )
        self._assert_contract(res_kw)
        self.assertEqual(0.5, res_kw["target_cache_hit"])
        self.assertEqual(0.01, res_kw["min_spend_usd"])

        bad_bool = _make_record(ts="2026-12-23T10:00:00Z", day="2026-12-23", source="claude", model="zhipu/glm-5.4", inp=100_000)
        bad_bool["input"] = True
        bad_nan = _make_record(ts="2026-12-23T10:00:00Z", day="2026-12-23", source="claude", model="zhipu/glm-5.4", inp=100_000)
        bad_nan["output"] = float("nan")
        bad_inf = _make_record(ts="2026-12-23T10:00:00Z", day="2026-12-23", source="claude", model="zhipu/glm-5.4", inp=100_000)
        bad_inf["total"] = float("inf")
        bad_neg = _make_record(ts="2026-12-23T10:00:00Z", day="2026-12-23", source="claude", model="zhipu/glm-5.4", inp=100_000)
        bad_neg["cache_read"] = -5
        uncertain = _make_record(ts="2026-12-23T10:00:00Z", day="2026-12-23", source="claude", model="zhipu/glm-5.4", inp=100_000)
        uncertain["billing"]["uncertain"] = True
        no_billing = _make_record(ts="2026-12-23T10:00:00Z", day="2026-12-23", source="claude", model="zhipu/glm-5.4", inp=100_000, include_billing=False)

        records = [
            None,
            "oops",
            {"source": "claude"},
            bad_bool,
            bad_nan,
            bad_inf,
            bad_neg,
            uncertain,
            no_billing,
            # Below min_spend_usd (0.005 < 0.01)
            _make_record(ts="2026-12-23T10:00:00Z", day="2026-12-23", source="claude", model="cheap", inp=5_000),
            # Exact vendor/model name allowed; path/control-char names sanitized
            _make_record(
                ts="2026-12-23T10:00:00Z",
                day="2026-12-23",
                source="claude",
                model="zhipu/glm-5.4",
                inp=500_000,
                cwd="/Users/secret/path",
                session="SECRET_SESS_XYZ",
            ),
            _make_record(
                ts="2026-12-23T10:00:00Z",
                day="2026-12-23",
                source="claude",
                model="/Users/alice/private-model",
                inp=100_000,
            ),
            _make_record(
                ts="2026-12-23T10:00:00Z",
                day="2026-12-23",
                source="claude",
                model="bad\x1b[31mmodel",
                inp=100_000,
            ),
            _make_record(
                ts="2026-12-23T10:00:00Z",
                day="2026-12-23",
                source="claude",
                model="unpriced-unknown-999",
                inp=100_000,
            ),
        ]
        res = audit_core.analyze_model_opportunities(records, min_spend_usd=0.01, rates_table=custom_rates)  # type: ignore[arg-type]
        self._assert_contract(res)
        self.assertEqual(3, res["summary"]["skipped_records"])
        self.assertEqual(7, res["summary"]["unpriced_records"])
        models_out = [m["model"] for m in res["models"]]
        self.assertIn("zhipu/glm-5.4", models_out)
        self.assertEqual(2, models_out.count("Model"))
        dumped = json.dumps(res, allow_nan=False)
        for canary in ("/Users/secret/path", "SECRET_SESS_XYZ", "SENSITIVE_PROMPT_TEXT", "/Users/alice/private-model", "\x1b[31m", "cheap"):
            self.assertNotIn(canary, dumped)

    def test_r133_regressions_malformed_rates_tiny_savings_and_dotdot_model(self) -> None:
        # P2-1: malformed rates_table entries must never raise TypeError
        malformed_rates = {
            "m-int": 123,
            "m-str": "bad",
            "m-short": [Decimal("1")],
            "m-dict": {"a": 1},
            "tiny": [Decimal("1"), Decimal("1"), Decimal("0.9"), None, None],
            "vendor/../secret-model": [Decimal("2"), Decimal("10"), Decimal("0.2"), None, None],
            "foo..bar": [Decimal("2"), Decimal("10"), Decimal("0.2"), None, None],
        }
        recs = [
            _make_record(ts="2026-12-23T10:00:00Z", day="2026-12-23", source="claude", model="m-int", inp=100_000),
            _make_record(ts="2026-12-23T10:00:00Z", day="2026-12-23", source="claude", model="m-str", inp=100_000),
            _make_record(ts="2026-12-23T10:00:00Z", day="2026-12-23", source="claude", model="m-short", inp=100_000),
            _make_record(ts="2026-12-23T10:00:00Z", day="2026-12-23", source="claude", model="m-dict", inp=100_000),
            # P2-2: savings = 0.5 * 0.1 / 1e6 = 5e-8 -> rounds to 0.0 -> eligible MUST be False
            _make_record(ts="2026-12-23T10:00:00Z", day="2026-12-23", source="claude", model="tiny", inp=1),
            # M9: '..' traversal model names must sanitize to "Model"
            _make_record(ts="2026-12-23T10:00:00Z", day="2026-12-23", source="claude", model="vendor/../secret-model", inp=100_000),
            _make_record(ts="2026-12-23T10:00:00Z", day="2026-12-23", source="claude", model="foo..bar", inp=100_000),
        ]
        res = audit_core.analyze_model_opportunities(recs, min_spend_usd=0.0, rates_table=malformed_rates)
        self._assert_contract(res)
        self.assertEqual(4, res["summary"]["unpriced_records"])
        self.assertEqual(3, res["summary"]["model_count"])
        tiny_row = next(r for r in res["models"] if r["model"] == "tiny")
        self.assertEqual(0.0, tiny_row["potential_cache_savings_usd"])
        self.assertFalse(tiny_row["cache_optimization_eligible"])
        self.assertEqual(2, sum(1 for r in res["models"] if r["model"] == "Model"))
        dumped = json.dumps(res, allow_nan=False)
        for forbidden in ("..", "secret-model", "foo..bar"):
            self.assertNotIn(forbidden, dumped)

        # Verify summary savings matches per-row rounded savings when only tiny row present
        tiny_only = audit_core.analyze_model_opportunities([recs[4]], min_spend_usd=0.0, rates_table=malformed_rates)
        self._assert_contract(tiny_only)
        self.assertEqual(0, tiny_only["summary"]["eligible_count"])
        self.assertEqual(0.0, tiny_only["summary"]["total_potential_cache_savings_usd"])


class ExpensiveSessionsTests(unittest.TestCase):
    """Comprehensive tests for audit_core.detect_expensive_sessions."""

    def _assert_contract(self, result: dict) -> None:
        raw = json.dumps(result, allow_nan=False)
        self.assertIsInstance(raw, str)
        self.assertEqual(1, result.get("schema"))
        self.assertIsInstance(result.get("sessions"), list)
        self.assertIsInstance(result.get("summary"), dict)
        for row in result["sessions"]:
            self.assertRegex(row["session_key"], r"^s_[0-9a-f]{8}$")
            self.assertNotRegex(row["source"], r"[\x00-\x1f\x7f-\x9f]")
            self.assertTrue(row["is_outlier"])
            self.assertGreaterEqual(row["calls"], 1)
            self.assertGreaterEqual(row["spend_usd"], 0.0)
            self.assertGreaterEqual(row["avg_tokens_per_call"], 0.0)
            if row["duration_seconds"] is not None:
                self.assertGreaterEqual(row["duration_seconds"], 0.0)

    def test_outlier_thresholds_exact_boundaries_and_single_session(self) -> None:
        rates = {"m": [Decimal("1"), Decimal("1"), Decimal("0.1"), None, None]}

        # Case 1: single session ($10) -> threshold = max(5, 3*10) = 30 -> NOT an outlier
        lone = [_make_record(ts="2026-12-23T10:00:00Z", day="2026-12-23", source="claude", model="m", inp=10_000_000, session="only")]
        r_lone = audit_core.detect_expensive_sessions(lone, min_cost_usd=5.0, median_multiplier=3.0, rates_table=rates)
        self._assert_contract(r_lone)
        self.assertAlmostEqual(10.0, r_lone["median_session_spend_usd"], places=6)
        self.assertAlmostEqual(30.0, r_lone["threshold_usd"], places=6)
        self.assertEqual(0, r_lone["summary"]["outlier_count"])
        self.assertEqual([], r_lone["sessions"])

        # Case 2: min_cost_usd dominates (median = $1, 3*1 = $3 < $5 -> threshold = $5)
        batch_min = [
            _make_record(ts="2026-12-23T10:00:00Z", day="2026-12-23", source="claude", model="m", inp=1_000_000, session=f"s{i}")
            for i in range(4)
        ] + [
            _make_record(ts="2026-12-23T10:00:00Z", day="2026-12-23", source="claude", model="m", inp=4_999_999, session="just-below"),
            _make_record(ts="2026-12-23T10:00:00Z", day="2026-12-23", source="claude", model="m", inp=5_000_000, session="exact-hit"),
        ]
        r_min = audit_core.detect_expensive_sessions(batch_min, min_cost_usd=5.0, median_multiplier=3.0, rates_table=rates)
        self._assert_contract(r_min)
        self.assertAlmostEqual(1.0, r_min["median_session_spend_usd"], places=6)
        self.assertAlmostEqual(5.0, r_min["threshold_usd"], places=6)
        self.assertEqual(1, r_min["summary"]["outlier_count"])
        self.assertAlmostEqual(5.0, r_min["sessions"][0]["spend_usd"], places=6)

        # Case 3: median_multiplier dominates (median = $4, 3*4 = $12 > $5 -> threshold = $12)
        batch_mult = [
            _make_record(ts="2026-12-23T10:00:00Z", day="2026-12-23", source="claude", model="m", inp=4_000_000, session=f"b{i}")
            for i in range(4)
        ] + [
            _make_record(ts="2026-12-23T10:00:00Z", day="2026-12-23", source="claude", model="m", inp=10_000_000, session="under-12"),
            _make_record(ts="2026-12-23T10:00:00Z", day="2026-12-23", source="claude", model="m", inp=12_000_000, session="at-12"),
        ]
        r_mult = audit_core.detect_expensive_sessions(batch_mult, min_cost_usd=5.0, median_multiplier=3.0, rates_table=rates)
        self._assert_contract(r_mult)
        self.assertAlmostEqual(4.0, r_mult["median_session_spend_usd"], places=6)
        self.assertAlmostEqual(12.0, r_mult["threshold_usd"], places=6)
        self.assertEqual(1, r_mult["summary"]["outlier_count"])
        self.assertAlmostEqual(12.0, r_mult["sessions"][0]["spend_usd"], places=6)

    def test_grouping_duration_tz_independence_and_top_limit(self) -> None:
        rates = {"m": [Decimal("1"), Decimal("1"), Decimal("0.1"), None, None]}
        # Same session_id across different sources must stay separate!
        records = [
            _make_record(ts="2026-12-23T10:00:00Z", day="2026-12-23", source="claude", model="m", inp=1_000_000, session="norm-1"),
            _make_record(ts="2026-12-23T10:00:00Z", day="2026-12-23", source="claude", model="m", inp=1_000_000, session="norm-2"),
            _make_record(ts="2026-12-23T10:00:00Z", day="2026-12-23", source="claude", model="m", inp=1_000_000, session="norm-3"),
            # Outlier A under claude (spans midnight + mixed +08:00 / Z offsets -> 1800s)
            _make_record(ts="2026-12-23T06:00:00+08:00", day="2026-12-23", source="claude", model="m", inp=4_000_000, session="shared-id"),
            _make_record(ts="2026-12-22T22:30:00Z", day="2026-12-22", source="claude", model="m", inp=6_000_000, session="shared-id"),
            # Outlier B under codex (uses session_id fallback key, no ts)
            {
                "source": "codex",
                "model": "m",
                "session_id": "shared-id",
                "input": 8_000_000,
                "output": 0,
                "cache_read": 0,
                "cache_write": 0,
                "reasoning": 0,
                "total": 8_000_000,
                "billing": {"v": 1, "parts": [8_000_000, 0, 0, 0, 0], "uncertain": False},
            },
        ]
        # Replace billing v with readers.BILLING_SCHEMA via helper
        records[-1]["billing"]["v"] = _make_record(ts="2026-12-23T10:00:00Z", day="2026-12-23", source="codex", model="m")["billing"]["v"]

        res = audit_core.detect_expensive_sessions(records, min_cost_usd=5.0, median_multiplier=3.0, top=1, rates_table=rates)
        self._assert_contract(res)
        self.assertEqual(5, res["summary"]["total_sessions"])
        self.assertEqual(5, res["summary"]["priced_sessions"])
        self.assertEqual(2, res["summary"]["outlier_count"])
        self.assertAlmostEqual(18.0, res["summary"]["total_outlier_spend_usd"], places=6)
        self.assertEqual(1, len(res["sessions"]))

        top_s = res["sessions"][0]
        self.assertEqual("claude", top_s["source"])
        self.assertEqual(2, top_s["calls"])
        self.assertEqual(10_000_000, top_s["tokens"])
        self.assertAlmostEqual(5_000_000.0, top_s["avg_tokens_per_call"], places=2)
        self.assertEqual("2026-12-22T22:00:00Z", top_s["first_ts"])
        self.assertEqual("2026-12-22T22:30:00Z", top_s["last_ts"])
        self.assertAlmostEqual(1800.0, top_s["duration_seconds"], places=3)

        # Deterministic across reversed input order and top=0 returns empty slice with full summary
        res_all_fwd = audit_core.detect_expensive_sessions(records, min_cost_usd=5.0, median_multiplier=3.0, top=10, rates_table=rates)
        res_all_rev = audit_core.detect_expensive_sessions(list(reversed(records)), min_cost_usd=5.0, median_multiplier=3.0, top=10, rates_table=rates)
        self.assertEqual(res_all_fwd, res_all_rev)
        self.assertNotEqual(res_all_fwd["sessions"][0]["session_key"], res_all_fwd["sessions"][1]["session_key"])
        self.assertIsNone(res_all_fwd["sessions"][1]["first_ts"])
        self.assertIsNone(res_all_fwd["sessions"][1]["duration_seconds"])

        res_zero_top = audit_core.detect_expensive_sessions(records, min_cost_usd=5.0, median_multiplier=3.0, top=0, rates_table=rates)
        self.assertEqual([], res_zero_top["sessions"])
        self.assertEqual(2, res_zero_top["summary"]["outlier_count"])

    def test_privacy_canary_unpriced_excluded_from_median_and_malformed(self) -> None:
        rates = {"m": [Decimal("1"), Decimal("1"), Decimal("0.1"), None, None]}
        secret_session = "SECRET-SESSION-UUID-998877"
        secret_cwd = "/Users/alice/top-secret-repo"
        secret_source = "/Users/alice/private-tool\x1b[31m"
        secret_title = "PRIVATE_PROMPT_CONTENT_DO_NOT_LEAK"

        records = [
            None,
            "bad",
            {"source": "claude"},
            # Many unpriced records must NOT drag median down to $0
            *[
                _make_record(ts="2026-12-23T10:00:00Z", day="2026-12-23", source="claude", model="unpriced-xyz", inp=100, session=f"u{i}")
                for i in range(10)
            ],
            _make_record(ts="2026-12-23T10:00:00Z", day="2026-12-23", source="claude", model="m", inp=4_000_000, session="p1"),
            _make_record(ts="2026-12-23T10:00:00Z", day="2026-12-23", source="claude", model="m", inp=4_000_000, session="p2"),
            _make_record(
                ts="2026-12-23T10:00:00Z",
                day="2026-12-23",
                source=secret_source,
                model="m",
                inp=20_000_000,
                cwd=secret_cwd,
                session=secret_session,
            ),
        ]
        records[-1]["title"] = secret_title

        res = audit_core.detect_expensive_sessions(
            records,  # type: ignore[arg-type]
            min_cost_usd=5.0,
            median_multiplier=3.0,
            rates_table=rates,
        )
        self._assert_contract(res)
        self.assertEqual(3, res["summary"]["skipped_records"])
        self.assertEqual(10, res["summary"]["unpriced_records"])
        self.assertAlmostEqual(4.0, res["median_session_spend_usd"], places=6)
        self.assertAlmostEqual(12.0, res["threshold_usd"], places=6)
        self.assertEqual(1, res["summary"]["outlier_count"])
        self.assertEqual("Tool", res["sessions"][0]["source"])

        dumped = json.dumps(res, allow_nan=False)
        for canary in (secret_session, secret_cwd, secret_source, secret_title, "alice", "SENSITIVE_PROMPT_TEXT", "\x1b[31m"):
            self.assertNotIn(canary, dumped)

        # Malformed records & kwargs never crash
        for bad in (None, "str", {}, 42, []):
            empty = audit_core.detect_expensive_sessions(bad, rates_table=rates)  # type: ignore[arg-type]
            self._assert_contract(empty)
            self.assertEqual([], empty["sessions"])
        bad_kw = audit_core.detect_expensive_sessions(
            [],
            min_cost_usd=float("nan"),
            median_multiplier=True,  # type: ignore[arg-type]
            top=False,  # type: ignore[arg-type]
            rates_table=rates,
        )
        self._assert_contract(bad_kw)
        self.assertEqual(5.0, bad_kw["min_cost_usd"])
        self.assertEqual(3.0, bad_kw["median_multiplier"])
        self.assertEqual(10, bad_kw["top"])

        # Stability check: session_key depends only on (source, session_id)
        expected_alias = re.compile(r"^s_[0-9a-f]{8}$")
        self.assertRegex(res["sessions"][0]["session_key"], expected_alias)
        res_subset = audit_core.detect_expensive_sessions(
            [records[-1]],
            min_cost_usd=1.0,
            median_multiplier=0.5,
            rates_table=rates,
        )
        self.assertEqual(res["sessions"][0]["session_key"], res_subset["sessions"][0]["session_key"])

    def test_r133_parse_iso_utc_py39_fractional_and_colonless_offset(self) -> None:
        dt_ns = audit_core._parse_iso_utc("2026-12-23T10:00:00.123456789Z")
        self.assertIsNotNone(dt_ns)
        self.assertEqual("2026-12-23T10:00:00.123456Z", audit_core._format_utc_iso(dt_ns))  # type: ignore[arg-type]

        dt_one = audit_core._parse_iso_utc("2026-12-23T10:00:00.5Z")
        self.assertIsNotNone(dt_one)
        self.assertEqual("2026-12-23T10:00:00.500000Z", audit_core._format_utc_iso(dt_one))  # type: ignore[arg-type]

        dt_five_off = audit_core._parse_iso_utc("2026-12-23T18:00:00.12345+0800")
        self.assertIsNotNone(dt_five_off)
        self.assertEqual("2026-12-23T10:00:00.123450Z", audit_core._format_utc_iso(dt_five_off))  # type: ignore[arg-type]

        dt_nocolon = audit_core._parse_iso_utc("2026-12-23T18:00:00+0800")
        self.assertIsNotNone(dt_nocolon)
        self.assertEqual("2026-12-23T10:00:00Z", audit_core._format_utc_iso(dt_nocolon))  # type: ignore[arg-type]

        # End-to-end duration check with mixed fractional & colonless offset timestamps
        rates = {"m": [Decimal("1"), Decimal("1"), Decimal("0.1"), None, None]}
        recs = [
            _make_record(ts="2026-12-23T10:00:00.5Z", day="2026-12-23", source="claude", model="m", inp=1_000_000, session="n1"),
            _make_record(ts="2026-12-23T10:00:00Z", day="2026-12-23", source="claude", model="m", inp=1_000_000, session="n2"),
            _make_record(ts="2026-12-23T18:00:00.123456789+0800", day="2026-12-23", source="claude", model="m", inp=5_000_000, session="span"),
            _make_record(ts="2026-12-23T10:01:00.623456Z", day="2026-12-23", source="claude", model="m", inp=5_000_000, session="span"),
        ]
        res = audit_core.detect_expensive_sessions(recs, min_cost_usd=5.0, median_multiplier=3.0, rates_table=rates)
        self._assert_contract(res)
        self.assertEqual(1, res["summary"]["outlier_count"])
        self.assertAlmostEqual(60.5, res["sessions"][0]["duration_seconds"], places=3)


class PeriodDeltaTests(unittest.TestCase):
    """Comprehensive tests for audit_core.compare_efficiency_periods."""

    def _assert_contract(self, result: dict) -> None:
        raw = json.dumps(result, allow_nan=False)
        self.assertIsInstance(raw, str)
        self.assertEqual(1, result.get("schema"))
        for side in ("current", "prior"):
            block = result[side]
            for key in (
                "calls",
                "tokens",
                "spend_usd",
                "effective_usd_per_1m",
                "cache_hit_rate",
                "efficiency_score",
                "grade",
            ):
                self.assertIn(key, block)
        deltas = result["deltas"]
        for key in (
            "spend_usd",
            "spend_pct",
            "tokens",
            "tokens_pct",
            "effective_usd_per_1m",
            "effective_usd_per_1m_pct",
            "cache_hit_rate_pp",
            "efficiency_score_delta",
            "grade_change",
            "trend",
        ):
            self.assertIn(key, deltas)
        self.assertIn(
            deltas["trend"],
            ("improved", "regressed", "steady", "insufficient_data"),
        )
        self.assertIsInstance(result["top_movers"], list)
        prev_abs = None
        for mover in result["top_movers"]:
            for key in (
                "model",
                "current_spend_usd",
                "prior_spend_usd",
                "delta_spend_usd",
                "delta_pct",
            ):
                self.assertIn(key, mover)
            self.assertIsInstance(mover["model"], str)
            self.assertNotRegex(mover["model"], r"[\x00-\x1f\x7f-\x9f]")
            self.assertNotIn("/", mover["model"])
            self.assertNotIn("..", mover["model"])
            cur_abs = abs(mover["delta_spend_usd"])
            if prev_abs is not None:
                self.assertGreaterEqual(prev_abs, cur_abs)
            prev_abs = cur_abs

    def test_exact_decimal_deltas_improvement_and_symmetry(self) -> None:
        rates = {
            "alpha": [Decimal("2"), Decimal("10"), Decimal("0.2"), None, None],
            "beta": [Decimal("5"), Decimal("20"), Decimal("0.5"), None, None],
        }
        # Prior: poor cache (0.10 hit -> score 80, grade B), high spend
        prior = [
            _make_record(ts="2026-12-12T10:00:00Z", day="2026-12-12", source="claude", model="alpha", inp=900_000, out=100_000, cache_read=100_000),
            # alpha spend = 0.9*2 + 0.1*10 + 0.1*0.2 = 2.82; tokens = 1_100_000
            _make_record(ts="2026-12-12T11:00:00Z", day="2026-12-12", source="openai", model="beta", inp=900_000, out=100_000, cache_read=100_000),
            # beta spend = 0.9*5 + 0.1*20 + 0.1*0.5 = 6.55; tokens = 1_100_000
        ]
        # Current: strong cache (0.75 hit -> score 100, grade A+), beta drops dramatically
        current = [
            _make_record(ts="2026-12-22T10:00:00Z", day="2026-12-22", source="claude", model="alpha", inp=250_000, out=100_000, cache_read=750_000),
            # alpha spend = 0.25*2 + 0.1*10 + 0.75*0.2 = 1.65; tokens = 1_100_000
            _make_record(ts="2026-12-22T11:00:00Z", day="2026-12-22", source="openai", model="beta", inp=250_000, out=100_000, cache_read=750_000),
            # beta spend = 0.25*5 + 0.1*20 + 0.75*0.5 = 3.625; tokens = 1_100_000
        ]
        prior_snap = copy.deepcopy(prior)
        current_snap = copy.deepcopy(current)
        rates_snap = copy.deepcopy(rates)

        res = audit_core.compare_efficiency_periods(current, prior, top_movers=5, rates_table=rates)
        self._assert_contract(res)
        self.assertEqual(prior_snap, prior)
        self.assertEqual(current_snap, current)
        self.assertEqual(rates_snap, rates)

        self.assertEqual(2, res["current"]["calls"])
        self.assertEqual(2, res["prior"]["calls"])
        self.assertEqual(2_200_000, res["current"]["tokens"])
        self.assertEqual(2_200_000, res["prior"]["tokens"])
        self.assertAlmostEqual(5.275, res["current"]["spend_usd"], places=6)
        self.assertAlmostEqual(9.37, res["prior"]["spend_usd"], places=6)
        self.assertAlmostEqual(0.75, res["current"]["cache_hit_rate"], places=6)
        self.assertAlmostEqual(0.10, res["prior"]["cache_hit_rate"], places=6)
        self.assertEqual(100, res["current"]["efficiency_score"])
        self.assertEqual("A+", res["current"]["grade"])
        self.assertEqual(80, res["prior"]["efficiency_score"])
        self.assertEqual("B", res["prior"]["grade"])

        d = res["deltas"]
        self.assertAlmostEqual(-4.095, d["spend_usd"], places=6)
        self.assertAlmostEqual(-43.7, d["spend_pct"], places=2)
        self.assertEqual(0, d["tokens"])
        self.assertAlmostEqual(0.0, d["tokens_pct"], places=2)
        self.assertAlmostEqual(65.0, d["cache_hit_rate_pp"], places=4)
        self.assertEqual(20, d["efficiency_score_delta"])
        self.assertEqual("B->A+", d["grade_change"])
        self.assertEqual("improved", d["trend"])

        # beta moved by -2.925, alpha moved by -1.17
        self.assertEqual(["beta", "alpha"], [m["model"] for m in res["top_movers"]])
        self.assertAlmostEqual(-2.925, res["top_movers"][0]["delta_spend_usd"], places=6)
        self.assertAlmostEqual(-1.17, res["top_movers"][1]["delta_spend_usd"], places=6)

        # Symmetry check
        rev = audit_core.compare_efficiency_periods(prior, current, top_movers=5, rates_table=rates)
        self._assert_contract(rev)
        self.assertEqual(res["current"], rev["prior"])
        self.assertEqual(res["prior"], rev["current"])
        self.assertEqual("regressed", rev["deltas"]["trend"])
        self.assertEqual(-20, rev["deltas"]["efficiency_score_delta"])
        self.assertEqual("A+->B", rev["deltas"]["grade_change"])
        self.assertAlmostEqual(4.095, rev["deltas"]["spend_usd"], places=6)

    def test_trend_tiebreakers_steady_and_zero_division_guards(self) -> None:
        rates = {
            "cheap": [Decimal("1"), Decimal("1"), Decimal("0.1"), None, None],
            "pricey": [Decimal("5"), Decimal("5"), Decimal("0.5"), None, None],
            "free": [Decimal("0"), Decimal("0"), Decimal("0"), None, None],
        }
        # Score tied (both 100 A+ with 60% cache), unit cost drops $5 -> $1 => improved
        prior_hi = [_make_record(ts="2026-12-12T10:00:00Z", day="2026-12-12", source="claude", model="pricey", inp=400_000, cache_read=600_000)]
        cur_lo = [_make_record(ts="2026-12-22T10:00:00Z", day="2026-12-22", source="claude", model="cheap", inp=400_000, cache_read=600_000)]
        res_imp = audit_core.compare_efficiency_periods(cur_lo, prior_hi, rates_table=rates)
        self._assert_contract(res_imp)
        self.assertEqual(0, res_imp["deltas"]["efficiency_score_delta"])
        self.assertEqual("improved", res_imp["deltas"]["trend"])

        res_reg = audit_core.compare_efficiency_periods(prior_hi, cur_lo, rates_table=rates)
        self._assert_contract(res_reg)
        self.assertEqual("regressed", res_reg["deltas"]["trend"])

        # Identical periods => steady, empty top_movers
        res_steady = audit_core.compare_efficiency_periods(cur_lo, cur_lo, rates_table=rates)
        self._assert_contract(res_steady)
        self.assertEqual("steady", res_steady["deltas"]["trend"])
        self.assertEqual(0.0, res_steady["deltas"]["spend_usd"])
        self.assertEqual(0.0, res_steady["deltas"]["spend_pct"])
        self.assertEqual([], res_steady["top_movers"])

        # Prior empty => insufficient_data, pcts None (no ZeroDivisionError), new model delta_pct None
        res_no_prior = audit_core.compare_efficiency_periods(cur_lo, [], rates_table=rates)
        self._assert_contract(res_no_prior)
        self.assertEqual("insufficient_data", res_no_prior["deltas"]["trend"])
        self.assertIsNone(res_no_prior["deltas"]["spend_pct"])
        self.assertIsNone(res_no_prior["deltas"]["tokens_pct"])
        self.assertIsNone(res_no_prior["deltas"]["effective_usd_per_1m_pct"])
        self.assertIsNone(res_no_prior["deltas"]["efficiency_score_delta"])
        self.assertIsNone(res_no_prior["deltas"]["grade_change"])
        self.assertEqual(1, len(res_no_prior["top_movers"]))
        self.assertIsNone(res_no_prior["top_movers"][0]["delta_pct"])

        # Current empty => insufficient_data, spend_pct -100.0, dropped model delta_pct -100.0
        res_no_cur = audit_core.compare_efficiency_periods([], prior_hi, rates_table=rates)
        self._assert_contract(res_no_cur)
        self.assertEqual("insufficient_data", res_no_cur["deltas"]["trend"])
        self.assertAlmostEqual(-100.0, res_no_cur["deltas"]["spend_pct"], places=2)
        self.assertAlmostEqual(-100.0, res_no_cur["deltas"]["tokens_pct"], places=2)
        self.assertAlmostEqual(-100.0, res_no_cur["top_movers"][0]["delta_pct"], places=2)

        # Both empty
        res_empty = audit_core.compare_efficiency_periods([], [], rates_table=rates)
        self._assert_contract(res_empty)
        self.assertEqual("insufficient_data", res_empty["deltas"]["trend"])
        self.assertIsNone(res_empty["deltas"]["spend_pct"])
        self.assertEqual([], res_empty["top_movers"])

        # Zero-rate model => spend_pct and effective_usd_per_1m_pct are None
        free_rec = [_make_record(ts="2026-12-22T10:00:00Z", day="2026-12-22", source="claude", model="free", inp=500_000, cache_read=500_000)]
        res_free = audit_core.compare_efficiency_periods(free_rec, free_rec, rates_table=rates)
        self._assert_contract(res_free)
        self.assertIsNone(res_free["deltas"]["spend_pct"])
        self.assertIsNone(res_free["deltas"]["effective_usd_per_1m_pct"])
        self.assertEqual("steady", res_free["deltas"]["trend"])
        self.assertEqual([], res_free["top_movers"])

    def test_top_movers_limit_tiebreak_malformed_and_privacy(self) -> None:
        rates = {
            "m-a": [Decimal("1"), Decimal("1"), Decimal("0.1"), None, None],
            "m-b": [Decimal("1"), Decimal("1"), Decimal("0.1"), None, None],
            "m-c": [Decimal("1"), Decimal("1"), Decimal("0.1"), None, None],
            "/Users/alice/secret-model": [Decimal("2"), Decimal("2"), Decimal("0.2"), None, None],
            "vendor/slash-model": [Decimal("2"), Decimal("2"), Decimal("0.2"), None, None],
            "ctrl\x1b[31m\x07model": [Decimal("2"), Decimal("2"), Decimal("0.2"), None, None],
            "foo..bar": [Decimal("2"), Decimal("2"), Decimal("0.2"), None, None],
            "bad-nan": [Decimal("NaN"), Decimal("1"), Decimal("0.1"), None, None],
            "bad-inf": [Decimal("Infinity"), Decimal("1"), Decimal("0.1"), None, None],
            "bad-neg": [Decimal("-1"), Decimal("1"), Decimal("0.1"), None, None],
            "bad-bool": [True, Decimal("1"), Decimal("0.1"), None, None],
            "bad-int": 42,
            "bad-short": [Decimal("1")],
            "huge": [Decimal("1e500"), Decimal("1"), Decimal("0.1"), None, None],
        }
        bad_bool = _make_record(ts="2026-12-22T10:00:00Z", day="2026-12-22", source="claude", model="m-a", inp=100)
        bad_bool["input"] = True
        bad_nan = _make_record(ts="2026-12-22T10:00:00Z", day="2026-12-22", source="claude", model="m-a", inp=100)
        bad_nan["output"] = float("nan")
        bad_neg = _make_record(ts="2026-12-22T10:00:00Z", day="2026-12-22", source="claude", model="m-a", inp=100)
        bad_neg["cache_read"] = -5
        uncertain = _make_record(ts="2026-12-22T10:00:00Z", day="2026-12-22", source="claude", model="m-a", inp=100)
        uncertain["billing"]["uncertain"] = True

        cur = [
            None,
            "bad",
            {"source": "claude"},
            bad_bool,
            bad_nan,
            bad_neg,
            uncertain,
            _make_record(ts="2026-12-22T10:00:00Z", day="2026-12-22", source="claude", model="bad-nan", inp=100_000),
            _make_record(ts="2026-12-22T10:00:00Z", day="2026-12-22", source="claude", model="bad-inf", inp=100_000),
            _make_record(ts="2026-12-22T10:00:00Z", day="2026-12-22", source="claude", model="bad-neg", inp=100_000),
            _make_record(ts="2026-12-22T10:00:00Z", day="2026-12-22", source="claude", model="bad-bool", inp=100_000),
            _make_record(ts="2026-12-22T10:00:00Z", day="2026-12-22", source="claude", model="bad-int", inp=100_000),
            _make_record(ts="2026-12-22T10:00:00Z", day="2026-12-22", source="claude", model="bad-short", inp=100_000),
            # Valid movers with deterministic ties and privacy-sensitive names
            _make_record(
                ts="2026-12-22T10:00:00Z",
                day="2026-12-22",
                source="claude",
                model="/Users/alice/secret-model",
                inp=5_000_000,
                cwd="/Users/alice/top-secret-repo",
                session="SECRET-SESSION-XYZ",
            ),
            _make_record(ts="2026-12-22T10:00:00Z", day="2026-12-22", source="claude", model="vendor/slash-model", inp=4_000_000),
            _make_record(ts="2026-12-22T10:00:00Z", day="2026-12-22", source="claude", model="ctrl\x1b[31m\x07model", inp=3_000_000),
            _make_record(ts="2026-12-22T10:00:00Z", day="2026-12-22", source="claude", model="foo..bar", inp=2_000_000),
            _make_record(ts="2026-12-22T10:00:00Z", day="2026-12-22", source="claude", model="m-a", inp=1_000_000),
            _make_record(ts="2026-12-22T10:00:00Z", day="2026-12-22", source="claude", model="m-b", inp=1_000_000),
            _make_record(ts="2026-12-22T10:00:00Z", day="2026-12-22", source="claude", model="m-c", inp=500_000),
        ]
        cur[13]["title"] = "CONFIDENTIAL_PROMPT_TEXT"

        res = audit_core.compare_efficiency_periods(cur, [], top_movers=3, rates_table=rates)  # type: ignore[arg-type]
        self._assert_contract(res)
        self.assertEqual(3, len(res["top_movers"]))
        self.assertEqual(["Model", "Model", "Model"], [m["model"] for m in res["top_movers"]])
        self.assertEqual(3, res["current"]["skipped_records"])
        self.assertEqual(10, res["current"]["unpriced_records"])

        dumped = json.dumps(res, allow_nan=False)
        for canary in (
            "/Users/alice/secret-model",
            "/Users/alice/top-secret-repo",
            "SECRET-SESSION-XYZ",
            "CONFIDENTIAL_PROMPT_TEXT",
            "vendor/slash-model",
            "foo..bar",
            "\x1b[31m",
            "\x07",
            "alice",
        ):
            self.assertNotIn(canary, dumped)

        # Deterministic tie-break order regardless of record ordering
        fwd = audit_core.compare_efficiency_periods(cur, [], top_movers=10, rates_table=rates)  # type: ignore[arg-type]
        rev = audit_core.compare_efficiency_periods(list(reversed(cur)), [], top_movers=10, rates_table=rates)  # type: ignore[arg-type]
        self.assertEqual(fwd, rev)
        self.assertEqual(["m-a", "m-b", "m-c"], [m["model"] for m in fwd["top_movers"][-3:]])

        # top_movers=0 and invalid top_movers kwargs
        zero = audit_core.compare_efficiency_periods(cur, [], top_movers=0, rates_table=rates)  # type: ignore[arg-type]
        self.assertEqual([], zero["top_movers"])
        bad_top = audit_core.compare_efficiency_periods(cur, [], top_movers=True, rates_table=rates)  # type: ignore[arg-type]
        self.assertEqual(5, len(bad_top["top_movers"]))

        # Non-sequence inputs and huge finite Decimal stay strict JSON
        for bad in (None, "str", {}, 123):
            empty = audit_core.compare_efficiency_periods(bad, bad, rates_table=rates)  # type: ignore[arg-type]
            self._assert_contract(empty)
            self.assertEqual("insufficient_data", empty["deltas"]["trend"])

        huge_rec = [_make_record(ts="2026-12-22T10:00:00Z", day="2026-12-22", source="claude", model="huge", inp=1_000_000)]
        res_huge = audit_core.compare_efficiency_periods(huge_rec, [], rates_table=rates)
        self._assert_contract(res_huge)
        self.assertIsNone(res_huge["current"]["spend_usd"])
        self.assertEqual([], res_huge["top_movers"])


class DigestOnelineAndJsonTests(unittest.TestCase):
    """Tests for digest.render_oneline, render_json_payload, and render_json."""

    def _sample_data(self, **overrides):
        base = {
            "since": "2026-04-01",
            "until": "2026-04-07",
            "days": 7,
            "previous_since": "2026-03-25",
            "previous_until": "2026-03-31",
            "total_cost": 14.2,
            "previous_cost": 12.68,
            "total_tokens": 3_800_000,
            "delta_pct": 11.99,
            "delta_new": False,
            "tools": [
                {"name": "Claude Code", "cost": 8.804, "share": 0.62},
                {"name": "Codex", "cost": 5.396, "share": 0.38},
            ],
            "models": [
                {"name": "claude-sonnet-4", "cost": 8.804, "share": 0.62},
                {"name": "gpt-5.6-luna", "cost": 5.396, "share": 0.38},
            ],
            "projects": [
                {"label": "/Users/alice/secret-repo", "cost": 14.2, "repo": True, "commits": 4, "surviving": 120},
            ],
            "unpriced_tokens": 0,
            "notable": [("tool_doubled", {"name": "Claude Code", "cost": 8.804})],
        }
        base.update(overrides)
        return base

    def test_oneline_en_and_zh_and_single_day(self):
        from tokens_cli import digest

        data = self._sample_data()
        en = digest.render_oneline(data, lang="en")
        zh = digest.render_oneline(data, lang="zh")
        self.assertEqual("2026-04-01..2026-04-07 | $14.20 | 3.8M tok | Top: Claude Code 62% | +12% vs prev", en)
        self.assertEqual("2026-04-01..2026-04-07 | $14.20 | 3.8M tok | 主力：Claude Code 62% | 较上期 +12%", zh)

        daily = digest.render_oneline(self._sample_data(since="2026-04-07", until="2026-04-07", days=1), lang="en")
        self.assertTrue(daily.startswith("2026-04-07 | $14.20 | "))

    def test_oneline_empty_and_deltas(self):
        from tokens_cli import digest

        empty = {
            "since": "2026-04-01",
            "until": "2026-04-07",
            "days": 7,
            "total_cost": 0.0,
            "total_tokens": 0,
            "unpriced_tokens": 0,
            "delta_pct": None,
            "delta_new": False,
            "tools": [],
        }
        self.assertEqual("2026-04-01..2026-04-07 | $0.00 | 0 tok | Top: — | no change", digest.render_oneline(empty, lang="en"))
        self.assertEqual("2026-04-01..2026-04-07 | $0.00 | 0 tok | 主力：— | 持平", digest.render_oneline(empty, lang="zh"))

        down = digest.render_oneline(self._sample_data(delta_pct=-25.4), lang="en")
        self.assertTrue(down.endswith("| -25% vs prev"))

        flat = digest.render_oneline(self._sample_data(delta_pct=0.0), lang="en")
        self.assertTrue(flat.endswith("| 0% vs prev"))
        flat_zh = digest.render_oneline(self._sample_data(delta_pct=0.0), lang="zh")
        self.assertTrue(flat_zh.endswith("| 较上期 持平"))

        new_en = digest.render_oneline(self._sample_data(delta_pct=None, delta_new=True), lang="en")
        self.assertTrue(new_en.endswith("| new vs prev"))
        new_zh = digest.render_oneline(self._sample_data(delta_pct=None, delta_new=True), lang="zh")
        self.assertTrue(new_zh.endswith("| 较上期 新增"))

        none_delta = digest.render_oneline(self._sample_data(delta_pct=None, delta_new=False), lang="en")
        self.assertTrue(none_delta.endswith("| no change"))

        nan_delta = digest.render_oneline(self._sample_data(delta_pct=float("nan")), lang="en")
        self.assertTrue(nan_delta.endswith("| no change"))

    def test_oneline_honest_pricing(self):
        from tokens_cli import digest

        partial = self._sample_data(unpriced_tokens=125_000)
        en_partial = digest.render_oneline(partial, lang="en")
        zh_partial = digest.render_oneline(partial, lang="zh")
        self.assertIn("$14.20 est (+125.0k unpriced)", en_partial)
        self.assertIn("估 $14.20（含 125.0k 未定价）", zh_partial)

        all_unpriced = self._sample_data(total_cost=0.0, total_tokens=500_000, unpriced_tokens=500_000, delta_pct=0.0)
        en_unpriced = digest.render_oneline(all_unpriced, lang="en")
        zh_unpriced = digest.render_oneline(all_unpriced, lang="zh")
        self.assertIn("unpriced (500.0k)", en_unpriced)
        self.assertNotIn("$0.00", en_unpriced)
        self.assertTrue(en_unpriced.endswith("| —"))
        self.assertIn("未定价（500.0k）", zh_unpriced)
        self.assertNotIn("$0.00", zh_unpriced)

        missing_cost = self._sample_data(total_cost=None, unpriced_tokens=0)
        en_missing = digest.render_oneline(missing_cost, lang="en")
        self.assertIn(" | unpriced | ", en_missing)
        self.assertNotIn("$0.00", en_missing)

    def test_oneline_privacy_and_sanitization(self):
        from tokens_cli import digest
        from tokens_cli.dashboard_payload import _ReportAliases

        anon_data = self._sample_data(anonymized=True)
        anon_line = digest.render_oneline(anon_data, lang="en")
        self.assertNotIn("Claude Code", anon_line)
        self.assertNotIn("secret-repo", anon_line)
        self.assertIn("Top: Tool-1", anon_line)

        alias_line = digest.render_oneline(self._sample_data(), lang="en", aliases=_ReportAliases())
        self.assertNotIn("Claude Code", alias_line)
        self.assertIn("Top: Tool-1", alias_line)

        dirty = self._sample_data(
            since="2026-04-01\nBAD|PIPE",
            tools=[{"name": "\x1b[31mEvil\r\nTool|Injected\x07", "cost": 14.2, "share": 1.0}],
        )
        cleaned = digest.render_oneline(dirty, lang="en")
        self.assertNotIn("\n", cleaned)
        self.assertNotIn("\r", cleaned)
        self.assertNotIn("\x1b", cleaned)
        self.assertNotIn("\x07", cleaned)
        self.assertEqual(4, cleaned.count(" | "))

        # Malformed input never crashes
        for bad in (None, "str", 123, {"total_cost": float("inf"), "total_tokens": float("nan")}):
            out = digest.render_oneline(bad)  # type: ignore[arg-type]
            self.assertIsInstance(out, str)
            self.assertNotIn("\n", out)

    def test_json_payload_contract_privacy_and_honesty(self):
        from tokens_cli import digest
        from tokens_cli.dashboard_payload import _ReportAliases

        payload = digest.render_json_payload(self._sample_data())
        self.assertEqual(1, payload["schema_version"])
        self.assertFalse(payload["anonymized"])
        for key in ("period", "totals", "delta", "top_tool", "top_model", "tools", "models", "projects", "notable"):
            self.assertIn(key, payload)
        self.assertEqual("priced", payload["totals"]["pricing_status"])
        self.assertEqual("up", payload["delta"]["direction"])
        self.assertEqual("secret-repo", payload["projects"][0]["name"])
        raw_json = digest.render_json(self._sample_data())
        self.assertNotIn("/Users/alice", raw_json)
        parsed = json.loads(raw_json)
        self.assertEqual(payload, parsed)

        # Windows path and root path never leak host paths
        win_data = self._sample_data(projects=[
            {"label": r"C:\Users\alice\win-repo", "cost": 1.0, "repo": False, "commits": 0, "surviving": 0},
            {"label": "C:\\", "cost": 0.5, "repo": False, "commits": 0, "surviving": 0},
            {"label": "/", "cost": 0.25, "repo": False, "commits": 0, "surviving": 0},
        ])
        win_json = digest.render_json(win_data)
        self.assertNotIn("Users", win_json)
        self.assertNotIn("C:\\", win_json)
        win_payload = json.loads(win_json)
        self.assertEqual(["win-repo", "(no project)", "(no project)"], [p["name"] for p in win_payload["projects"]])

        # Anonymized masks tools, models, projects, and notable references consistently
        anon_payload = digest.render_json_payload(self._sample_data(anonymized=True))
        anon_json = json.dumps(anon_payload, allow_nan=False)
        for canary in ("Claude Code", "Codex", "claude-sonnet-4", "gpt-5.6-luna", "secret-repo", "/Users/alice"):
            self.assertNotIn(canary, anon_json)
        self.assertEqual("Tool-1", anon_payload["top_tool"]["name"])
        self.assertEqual("Tool-1", anon_payload["notable"][0]["tool"])
        self.assertEqual("Project-1", anon_payload["projects"][0]["name"])

        alias_payload = digest.render_json_payload(self._sample_data(), aliases=_ReportAliases())
        self.assertTrue(alias_payload["anonymized"])
        self.assertTrue(alias_payload["projects"][0]["name"].startswith("Project-"))
        self.assertEqual("Tool-1", alias_payload["top_tool"]["name"])

        # Unpriced honesty and NaN/Inf sanitization
        unpriced = digest.render_json_payload(self._sample_data(
            total_cost=0.0, total_tokens=1000, unpriced_tokens=1000, delta_pct=float("nan"),
            previous_cost=float("inf"),
        ))
        self.assertEqual("unpriced", unpriced["totals"]["pricing_status"])
        self.assertIsNone(unpriced["totals"]["cost_usd"])
        self.assertIsNone(unpriced["totals"]["previous_cost_usd"])
        self.assertEqual("unknown", unpriced["delta"]["direction"])
        json.dumps(unpriced, allow_nan=False)


class AuditCoreLazyHashlibAndMarkdownTests(unittest.TestCase):
    """Tests for lazy hashlib loading and render_efficiency_markdown."""

    def test_audit_core_does_not_eagerly_import_hashlib(self):
        import ast
        import os
        from pathlib import Path
        import subprocess
        import sys
        import tempfile

        repo_root = Path(__file__).resolve().parents[1]
        src_dir = repo_root / "src"
        audit_core_path = src_dir / "tokens_cli" / "audit_core.py"

        tree = ast.parse(audit_core_path.read_text(encoding="utf-8"), filename=str(audit_core_path))
        top_imports = set()
        for node in tree.body:
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top_imports.add(alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                top_imports.add(node.module.split(".")[0])
        self.assertNotIn("hashlib", top_imports)

        probe = (
            "import importlib, json, sys\n"
            "importlib.import_module('tokens_cli.audit_core')\n"
            "print(json.dumps('hashlib' in sys.modules))\n"
        )
        with tempfile.TemporaryDirectory(prefix="tokens-audit-lazy-") as tmp:
            home = os.path.join(tmp, "home")
            os.makedirs(home)
            env = {
                "HOME": home,
                "USERPROFILE": home,
                "XDG_DATA_HOME": os.path.join(home, ".local", "share"),
                "XDG_CACHE_HOME": os.path.join(home, ".cache"),
                "PYTHONPATH": str(src_dir),
                "TZ": "UTC",
                "LANG": "C.UTF-8",
                "LC_ALL": "C.UTF-8",
                "PATH": "/usr/bin:/bin",
            }
            for hint in ("SystemRoot", "PATHEXT"):
                if hint in os.environ:
                    env[hint] = os.environ[hint]
            proc = subprocess.run(
                [sys.executable, "-c", probe],
                cwd=tmp,
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(0, proc.returncode, proc.stderr[-800:])
            self.assertFalse(json.loads(proc.stdout), "audit_core eagerly imported hashlib")

        # PEP 562 compatibility and lazy helper behavior
        import hashlib as std_hashlib
        self.assertIs(audit_core.hashlib, std_hashlib)
        key = audit_core._hash_session_key("claude", "sess-123")
        self.assertRegex(key, r"^s_[0-9a-f]{8}$")
        self.assertEqual(key, audit_core._hash_session_key("claude", "sess-123"))

    def test_render_efficiency_markdown_single_period(self):
        diff = {
            "schema": 1,
            "anonymized": False,
            "metrics": {
                "requests": {"current": 50, "previous": 40},
                "total_tokens": {"current": 1_000_000, "previous": 800_000},
                "cost_usd": {"current": 12.0, "previous": 6.0},
                "unpriced_tokens": {"current": 250_000, "previous": 0},
                "cache_hit_rate": {"current": 0.22, "previous": 0.50},
            },
            "models": [
                {"model": "claude-opus", "delta_cost_usd": 5.0, "current_unpriced_tokens": 0, "previous_unpriced_tokens": 0},
            ],
            "sources": [],
            "projects": [],
        }
        report = audit_core.analyze_efficiency(diff)
        report["reasoning_share"] = 0.125
        report["output_share"] = 0.30

        en = audit_core.render_efficiency_markdown(report, lang="en")
        zh = audit_core.render_efficiency_markdown(report, lang="zh")

        self.assertIn("### Efficiency Scorecard", en)
        self.assertIn(f"{report['score']} / 100 ({report['grade']})", en)
        self.assertIn("22.0%", en)
        self.assertIn("12.5%", en)
        self.assertIn("30.0%", en)
        self.assertIn("Pricing note:", en)
        self.assertIn("250,000 token(s)", en)
        self.assertIn("[HIGH]", en)

        self.assertIn("### 效率评分卡", zh)
        self.assertIn("缓存命中率", zh)
        self.assertIn("推理占比", zh)
        self.assertIn("输出占比", zh)
        self.assertIn("定价提示：", zh)

        empty_report = audit_core.analyze_efficiency(None)  # type: ignore[arg-type]
        self.assertIn("Insufficient data", audit_core.render_efficiency_markdown(empty_report, lang="en"))
        self.assertIn("数据不足", audit_core.render_efficiency_markdown(empty_report, lang="zh"))

    def test_render_efficiency_markdown_comparison_and_injection(self):
        rates = {
            "m-alpha": [3.0, 15.0, 0.3, 3.75, 15.0],
            "m-beta": [1.0, 5.0, 0.1, 1.25, 5.0],
        }
        cur = [
            _make_record(ts="2026-12-22T10:00:00Z", day="2026-12-22", source="claude", model="m-alpha", inp=200_000, cache_read=800_000, out=50_000),
            _make_record(ts="2026-12-22T11:00:00Z", day="2026-12-22", source="claude", model="unpriced-x", inp=100_000),
        ]
        prior = [
            _make_record(ts="2026-12-15T10:00:00Z", day="2026-12-15", source="claude", model="m-alpha", inp=900_000, cache_read=100_000, out=50_000),
        ]
        cmp_report = audit_core.compare_efficiency_periods(cur, prior, rates_table=rates)
        en = audit_core.render_efficiency_markdown(cmp_report, lang="en")
        zh = audit_core.render_efficiency_markdown(cmp_report, lang="zh")

        self.assertIn("### Efficiency Comparison", en)
        self.assertIn("↑", en)
        self.assertIn("↓", en)
        self.assertIn("m-alpha", en)
        self.assertIn("Pricing note:", en)
        self.assertIn("current: 1 record(s); prior: 0", en)

        self.assertIn("### 效率对比评分卡", zh)
        self.assertIn("定价提示：", zh)
        self.assertIn("本期 1 条记录；上期 0", zh)
        self.assertIn("改善", zh)

        # Unpriced-only period must not disguise spend as $0.00
        unpriced_only = audit_core.compare_efficiency_periods(
            [_make_record(ts="2026-12-22T10:00:00Z", day="2026-12-22", source="claude", model="unpriced-x", inp=100_000)],
            [],
            rates_table=rates,
        )
        en_u = audit_core.render_efficiency_markdown(unpriced_only, lang="en")
        self.assertIn("| Spend | unpriced |", en_u)
        self.assertIn("Pricing note:", en_u)

        # Markdown table injection & anonymization defense
        injected = copy.deepcopy(cmp_report)
        injected["anonymized"] = False
        injected["top_movers"] = [
            {
                "model": "evil\\|model\n|injected|\x1b[31m\x07",
                "current_spend_usd": 5.0,
                "prior_spend_usd": 1.0,
                "delta_spend_usd": 4.0,
                "delta_pct": 400.0,
            }
        ]
        safe_md = audit_core.render_efficiency_markdown(injected, lang="en")
        mover_lines = [line for line in safe_md.splitlines() if "evil" in line]
        self.assertEqual(1, len(mover_lines))
        self.assertNotIn("\x1b", mover_lines[0])
        self.assertNotIn("\x07", mover_lines[0])
        self.assertNotIn("evil\\|model", mover_lines[0])
        self.assertIn("evil\\\\\\|model", mover_lines[0])
        self.assertEqual(5, len(re.findall(r"(?<!\\)\|", mover_lines[0])))

        injected["anonymized"] = True
        anon_md = audit_core.render_efficiency_markdown(injected, lang="en")
        self.assertNotIn("evil", anon_md)
        self.assertIn("Model-1", anon_md)

        # Malformed / NaN / Inf inputs never raise or emit nan/inf
        for bad in (None, "bad", 42, {"score": float("nan"), "deductions": "oops", "recommendations": [None, 123]}):
            rendered = audit_core.render_efficiency_markdown(bad)  # type: ignore[arg-type]
            self.assertIsInstance(rendered, str)
            self.assertNotIn("nan", rendered.lower())
            self.assertNotIn("inf", rendered.lower().replace("insufficient", "").replace("info", ""))

    def test_r152_osc_bidi_unc_and_unpriced_token_honesty(self):
        from tokens_cli import digest

        # P2-1: OSC sequences and Unicode bidi/Cf chars must be stripped cleanly.
        osc_bidi = "\x1b]0;TITLE\x07\x1b]0;OSC\x1b\\\u202esafe-name"
        oneline = digest.render_oneline(
            {
                "since": "2026-04-01",
                "until": "2026-04-07",
                "total_cost": 5.0,
                "total_tokens": 1000,
                "unpriced_tokens": 0,
                "tools": [{"name": osc_bidi, "cost": 5.0, "share": 1.0}],
                "projects": [{"label": "\\\\server\\share\\\\", "cost": 5.0, "repo": False}],
            },
            lang="en",
        )
        self.assertNotIn("]0;", oneline)
        self.assertNotIn("TITLE", oneline)
        self.assertNotIn("OSC", oneline)
        self.assertNotIn("\u202e", oneline)
        self.assertIn("safe-name", oneline)

        # P3-1 / P3-2: UNC root must not leak 'share'; plain dict aliases map cleanly.
        payload = digest.render_json_payload(
            {
                "since": "2026-04-01",
                "until": "2026-04-07",
                "total_cost": 5.0,
                "total_tokens": 1000,
                "unpriced_tokens": 0,
                "tools": [],
                "projects": [{"label": "\\\\server\\share\\\\", "cost": 5.0, "repo": False}],
            }
        )
        self.assertEqual("(no project)", payload["projects"][0]["name"])
        dict_aliased = digest.render_json_payload(
            {
                "since": "2026-04-01",
                "until": "2026-04-07",
                "total_cost": 5.0,
                "total_tokens": 1000,
                "unpriced_tokens": 0,
                "tools": [],
                "projects": [{"label": "/secret/path/proj", "cost": 5.0, "repo": False}],
            },
            aliases={"/secret/path/proj": "Alpha"},
        )
        self.assertEqual("Alpha", dict_aliased["projects"][0]["name"])

        # P2-1 + P2-2 + P3-3 on audit_core.render_efficiency_markdown:
        single_anon = {
            "score": 60,
            "grade": f"C{osc_bidi}",
            "anonymized": True,
            "summary": {"has_data": True, "deduction_total": 40},
            "recommendations": [
                {
                    "code": "spend_driver",
                    "severity": "high",
                    "en": "SECRET-CANARY drove spend",
                    "zh": "SECRET-CANARY 推高花费",
                    "evidence": {"scope": "model"},
                }
            ],
        }
        md_single = audit_core.render_efficiency_markdown(single_anon, lang="en")
        self.assertNotIn("SECRET-CANARY", md_single)
        self.assertNotIn("]0;", md_single)
        self.assertNotIn("\u202e", md_single)

        cmp_tok_only = {
            "current": {"calls": 3, "spend_usd": None, "unpriced_tokens": 25000, "tokens": 25000},
            "prior": {"calls": 2, "spend_usd": 2.0, "unpriced_tokens": 0, "tokens": 10000},
            "deltas": {"spend_usd": -2.0, "spend_pct": -100.0, "trend": osc_bidi},
            "top_movers": [{"model": osc_bidi, "current_spend_usd": 1.0, "prior_spend_usd": 0.5, "delta_spend_usd": 0.5}],
        }
        md_cmp_en = audit_core.render_efficiency_markdown(cmp_tok_only, lang="en")
        md_cmp_zh = audit_core.render_efficiency_markdown(cmp_tok_only, lang="zh")
        self.assertIn("25,000 token(s)", md_cmp_en)
        self.assertNotIn("25000 current", md_cmp_en)
        self.assertIn("| Spend | unpriced | $2.00 | — |", md_cmp_en)
        self.assertIn("25,000 个 token", md_cmp_zh)
        self.assertNotIn("25000 条", md_cmp_zh)
        self.assertNotIn("]0;", md_cmp_en)
        self.assertNotIn("\u202e", md_cmp_en)


def _assert_no_neg_zero(testcase: unittest.TestCase, obj: object, path: str = "$") -> None:
    import math

    if isinstance(obj, float):
        if obj == 0.0:
            testcase.assertFalse(math.copysign(1.0, obj) < 0.0, f"Found -0.0 at {path}")
    elif isinstance(obj, dict):
        for k, v in obj.items():
            _assert_no_neg_zero(testcase, v, f"{path}.{k}")
    elif isinstance(obj, list):
        for idx, v in enumerate(obj):
            _assert_no_neg_zero(testcase, v, f"{path}[{idx}]")


class SavingsRadarTests(unittest.TestCase):
    """Tests for estimate_savings_potential and render_savings_radar_markdown."""

    def test_exact_decimal_levers_and_boundaries(self):
        rates = {
            "acme-pro": [3.0, 15.0, 0.3, 3.75, 15.0],
            "acme-mini": [0.3, 1.5, 0.03, 0.375, 1.5],
            "acme-equal-cache": [2.0, 10.0, 2.0, 2.5, 10.0],
            "solo-model": [10.0, 50.0, 1.0, 12.5, 50.0],
        }
        records = [
            # 1) Cache lever: inp=800, cr=200, out=500 (not short turn), hit=20% < 75%
            #    shiftable = 0.75 * 1000 - 200 = 550; saving = 550 * (3.0 - 0.3) / 1e6 = 0.001485
            _make_record(
                ts="2026-12-23T10:00:00Z", day="2026-12-23", source="claude",
                model="acme-pro", inp=800, cache_read=200, out=500,
            ),
            # 2) Cache hit already == 75% (excluded from cache lever), out=201 (excluded from short turn)
            _make_record(
                ts="2026-12-23T10:01:00Z", day="2026-12-23", source="claude",
                model="acme-pro", inp=250, cache_read=750, out=201,
            ),
            # 3) Equal cache_read_rate == input_rate (excluded from cache lever), short turn boundary out=200, ctx=4000
            _make_record(
                ts="2026-12-23T10:02:00Z", day="2026-12-23", source="claude",
                model="acme-equal-cache", inp=4000, cache_read=0, out=200,
            ),
            # 4) Short turn excluded by context == 4001
            _make_record(
                ts="2026-12-23T10:03:00Z", day="2026-12-23", source="claude",
                model="acme-pro", inp=3001, cache_read=1000, out=100,
            ),
            # 5) Short turn with reasoning=0, routed solo-model has no cheaper same-family model
            _make_record(
                ts="2026-12-23T10:04:00Z", day="2026-12-23", source="claude",
                model="solo-model", inp=1000, cache_read=0, out=50,
            ),
            # 6) Reasoning boundary: out=100, reasoning=300 (== 3*100, NOT > 3*100)
            _make_record(
                ts="2026-12-23T10:05:00Z", day="2026-12-23", source="claude",
                model="solo-model", inp=0, cache_read=1000, out=100, reasoning=300,
            ),
            # 7) Reasoning triggered: out=100, reasoning=301 (> 3*100), cost = 301 * 50 / 1e6 = 0.01505
            _make_record(
                ts="2026-12-23T10:06:00Z", day="2026-12-23", source="claude",
                model="solo-model", inp=0, cache_read=1000, out=100, reasoning=301,
            ),
            # 8) Reasoning triggered with out=0: max(0,1)=1, reasoning=4 (> 3*1), cost = 4 * 50 / 1e6 = 0.0002
            _make_record(
                ts="2026-12-23T10:07:00Z", day="2026-12-23", source="claude",
                model="solo-model", inp=0, cache_read=1000, out=0, reasoning=4,
            ),
            # 9) Reasoning NOT triggered with out=0: reasoning=3 (== 3*1)
            _make_record(
                ts="2026-12-23T10:08:00Z", day="2026-12-23", source="claude",
                model="solo-model", inp=0, cache_read=1000, out=0, reasoning=3,
            ),
        ]

        report = audit_core.estimate_savings_potential(records, rates_table=rates, target_cache_hit=0.75)
        self.assertEqual(1, report["schema_version"])
        self.assertFalse(report["anonymized"])
        self.assertEqual(9, report["priced_records"])
        self.assertEqual(0, report["unpriced_records"])
        self.assertEqual(0, report["unpriced_tokens"])

        by_code = {lv["code"]: lv for lv in report["levers"]}
        self.assertEqual(
            {"cache_optimization", "short_turn_routing", "reasoning_overhead"},
            set(by_code.keys()),
        )

        # Cache lever: recs #1 (550*2.7), #4 (2000.75*2.7), #5 (750*9)
        expected_cache = (550 * 2.7 + 2000.75 * 2.7 + 750 * 9.0) / 1_000_000
        self.assertAlmostEqual(expected_cache, by_code["cache_optimization"]["estimated_savings_usd"], places=6)
        self.assertEqual(3, by_code["cache_optimization"]["affected_records"])
        # Weighted hit across #1 (200/1000), #4 (1000/4001), #5 (0/1000) -> 1200/6001
        self.assertAlmostEqual(1200 / 6001, by_code["cache_optimization"]["evidence"]["current_cache_hit_rate"], places=6)

        # Short-turn routing lever: only rec #3 (acme-equal-cache -> acme-mini)
        # current = (4000*2 + 200*10)/1e6 = 0.010; mini = (4000*0.3 + 200*1.5)/1e6 = 0.0015 -> saving = 0.0085
        self.assertAlmostEqual(0.0085, by_code["short_turn_routing"]["estimated_savings_usd"], places=6)
        self.assertEqual(1, by_code["short_turn_routing"]["affected_records"])
        self.assertEqual(
            [{"from_model": "acme-equal-cache", "to_model": "acme-mini", "calls": 1, "estimated_savings_usd": 0.0085}],
            by_code["short_turn_routing"]["evidence"]["routes"],
        )

        # Reasoning overhead: diagnostic only (estimated_savings_usd == 0.0), recs #7 and #8
        self.assertEqual(0.0, by_code["reasoning_overhead"]["estimated_savings_usd"])
        self.assertTrue(by_code["reasoning_overhead"]["diagnostic"])
        self.assertEqual(2, by_code["reasoning_overhead"]["affected_records"])
        self.assertAlmostEqual(0.01525, by_code["reasoning_overhead"]["evidence"]["reasoning_cost_usd"], places=6)

        # Levers sorted descending by estimated_savings_usd
        savings_seq = [lv["estimated_savings_usd"] for lv in report["levers"]]
        self.assertEqual(sorted(savings_seq, reverse=True), savings_seq)

        # Strict JSON & no -0.0
        json.dumps(report, allow_nan=False)
        _assert_no_neg_zero(self, report)

    def test_honest_pricing_missing_cache_and_reasoning_rates(self):
        rates = {
            "no-cache-rate": [3.0, 15.0, None, 3.75, 15.0],
            "no-reasoning-rate": [3.0, 15.0, 0.3, 3.75, None],
            "priced-ok": [3.0, 15.0, 0.3, 3.75, 15.0],
        }
        records = [
            # Non-zero cache_read with cache_read_rate=None -> MUST be unpriced
            _make_record(ts="2026-12-23T10:00:00Z", day="2026-12-23", source="claude", model="no-cache-rate", inp=1000, cache_read=500, out=100),
            # Non-zero reasoning with reasoning_rate=None -> MUST be unpriced
            _make_record(ts="2026-12-23T10:01:00Z", day="2026-12-23", source="claude", model="no-reasoning-rate", inp=1000, reasoning=400, out=100),
            # Unknown model -> MUST be unpriced
            _make_record(ts="2026-12-23T10:02:00Z", day="2026-12-23", source="claude", model="ghost-model", inp=2000, out=300),
            # Zero cache_read on no-cache-rate -> priced honestly, NOT eligible for cache_optimization
            _make_record(ts="2026-12-23T10:03:00Z", day="2026-12-23", source="claude", model="no-cache-rate", inp=1000, cache_read=0, out=500),
            # Valid priced record with reasoning
            _make_record(ts="2026-12-23T10:04:00Z", day="2026-12-23", source="claude", model="priced-ok", inp=1000, cache_read=0, out=100, reasoning=500),
        ]
        report = audit_core.estimate_savings_potential(records, rates_table=rates)
        self.assertEqual(2, report["priced_records"])
        self.assertEqual(3, report["unpriced_records"])
        self.assertEqual(1600 + 1500 + 2300, report["unpriced_tokens"])

        by_code = {lv["code"]: lv for lv in report["levers"]}
        # Only priced-ok (not no-cache-rate) contributes to cache_optimization
        self.assertEqual(1, by_code["cache_optimization"]["affected_records"])
        # Only priced-ok (not no-reasoning-rate) contributes to reasoning_overhead
        self.assertEqual(1, by_code["reasoning_overhead"]["affected_records"])

        # Candidate missing cache_write rate must be skipped for short_turn_routing
        partial_cand_rates = {
            "acme-pro": [5.0, 25.0, 0.5, 6.25, None],
            "acme-mini": [0.5, 2.5, 0.05, None, None],  # missing cache_write rate
        }
        cw_rec = [
            _make_record(
                ts="2026-12-23T10:05:00Z", day="2026-12-23", source="claude",
                model="acme-pro", inp=500, out=50, cache_write=100,
            )
        ]
        cw_report = audit_core.estimate_savings_potential(cw_rec, rates_table=partial_cand_rates)
        cw_by_code = {lv["code"]: lv for lv in cw_report["levers"]}
        self.assertEqual(0, cw_by_code["short_turn_routing"]["affected_records"])
        self.assertEqual(0.0, cw_by_code["short_turn_routing"]["estimated_savings_usd"])

        # Unpriced-only report stays honest in Markdown
        unpriced_only = audit_core.estimate_savings_potential(records[:3], rates_table=rates)
        md_en = audit_core.render_savings_radar_markdown(unpriced_only, lang="en")
        md_zh = audit_core.render_savings_radar_markdown(unpriced_only, lang="zh")
        self.assertIn("unpriced", md_en)
        self.assertIn("Pricing note:", md_en)
        self.assertIn("3 record(s)", md_en)
        self.assertIn("5,400 token(s)", md_en)
        self.assertIn("未定价", md_zh)
        self.assertIn("定价提示：", md_zh)

    def test_overlap_cap_and_builtin_family_routing(self):
        # Built-in official table (rates_table=None) routes claude-opus-5 short turns to claude-haiku-5.5
        rec = _make_record(
            ts="2026-12-23T10:00:00Z", day="2026-12-23", source="claude",
            model="claude-opus-5", inp=1000, cache_read=0, out=100,
        )
        report = audit_core.estimate_savings_potential([rec], rates_table=None, target_cache_hit=0.90)
        self.assertEqual(1, report["priced_records"])
        by_code = {lv["code"]: lv for lv in report["levers"]}
        self.assertGreater(by_code["cache_optimization"]["estimated_savings_usd"], 0.0)
        self.assertGreater(by_code["short_turn_routing"]["estimated_savings_usd"], 0.0)
        # Overlap capped honestly at total priced spend
        self.assertTrue(report["levers_overlap"])
        self.assertLessEqual(report["total_estimated_savings_usd"], report["total_priced_spend_usd"])
        self.assertEqual(report["total_priced_spend_usd"], report["total_estimated_savings_usd"])
        self.assertEqual(100.0, report["savings_pct"])
        self.assertIn("overlap", audit_core.render_savings_radar_markdown(report, lang="en").lower())
        self.assertIn("上限", audit_core.render_savings_radar_markdown(report, lang="zh"))

        # Vendor-prefixed family routing (zhipu/glm-5.3 -> zhipu/glm-5.3-flash)
        glm_rec = _make_record(
            ts="2026-12-23T10:00:00Z", day="2026-12-23", source="claude",
            model="zhipu/glm-5.3", inp=1000, cache_read=0, out=100,
        )
        glm_rep = audit_core.estimate_savings_potential([glm_rec], rates_table=None)
        glm_routes = {lv["code"]: lv for lv in glm_rep["levers"]}["short_turn_routing"]["evidence"]["routes"]
        self.assertEqual(1, len(glm_routes))
        self.assertEqual("zhipu/glm-5.3", glm_routes[0]["from_model"])
        self.assertEqual("zhipu/glm-5.3-flash", glm_routes[0]["to_model"])

    def test_anonymize_privacy_canary_and_malformed_inputs(self):
        rates = {
            "secret-flagship": [10.0, 50.0, 1.0, 12.5, 50.0],
            "secret-economy": [0.5, 2.5, 0.05, 0.625, 2.5],
        }
        records = [
            _make_record(
                ts="2026-12-23T10:00:00Z", day="2026-12-23",
                source="/Users/canary/My Secret/src",
                session="CANARY-SESSION-999",
                model="secret-flagship",
                inp=1000, cache_read=0, out=100, reasoning=500,
            ),
        ]
        report = audit_core.estimate_savings_potential(records, rates_table=rates, anonymize=True)
        dumped = json.dumps(report, allow_nan=False)
        md_en = audit_core.render_savings_radar_markdown(report, lang="en")
        md_zh = audit_core.render_savings_radar_markdown(report, lang="zh")
        for canary in ("secret-flagship", "secret-economy", "CANARY-SESSION-999", "/Users/canary"):
            self.assertNotIn(canary, dumped)
            self.assertNotIn(canary, md_en)
            self.assertNotIn(canary, md_zh)

        # Invalid target_cache_hit must raise ValueError
        for bad_target in (True, False, -0.01, 1.01, float("nan"), float("inf"), float("-inf"), "0.75", None):
            with self.assertRaises(ValueError, msg=f"Expected ValueError for {bad_target!r}"):
                audit_core.estimate_savings_potential([], rates_table=rates, target_cache_hit=bad_target)  # type: ignore[arg-type]

        # Valid target_cache_hit boundaries 0.0 and 1.0
        for ok_target in (0.0, 1.0, 0, 1):
            rep_ok = audit_core.estimate_savings_potential(records, rates_table=rates, target_cache_hit=ok_target)
            json.dumps(rep_ok, allow_nan=False)
            _assert_no_neg_zero(self, rep_ok)

        # Empty & malformed record containers / records
        for bad_records in (None, "not-a-list", 42, {}, [None, "bad", {"model": "secret-flagship", "total": float("nan")}]):
            rep_bad = audit_core.estimate_savings_potential(bad_records, rates_table=rates)  # type: ignore[arg-type]
            json.dumps(rep_bad, allow_nan=False)
            _assert_no_neg_zero(self, rep_bad)

        # Non-dict rates_table treats token-bearing records as unpriced
        rep_bad_rates = audit_core.estimate_savings_potential(records, rates_table="invalid")  # type: ignore[arg-type]
        self.assertEqual(0, rep_bad_rates["priced_records"])
        self.assertEqual(1, rep_bad_rates["unpriced_records"])
        self.assertEqual(1600, rep_bad_rates["unpriced_tokens"])

    def test_render_savings_radar_markdown_bilingual_and_injection_defense(self):
        # Full EN/ZH rendering with tiny positive USD not masked as $0.00
        rates = {"acme-pro": [3.0, 15.0, 0.3, 3.75, 15.0]}
        rec = _make_record(
            ts="2026-12-23T10:00:00Z", day="2026-12-23", source="claude",
            model="acme-pro", inp=800, cache_read=200, out=500,
        )
        rep = audit_core.estimate_savings_potential([rec], rates_table=rates)
        en = audit_core.render_savings_radar_markdown(rep, lang="en")
        zh = audit_core.render_savings_radar_markdown(rep, lang="zh")
        self.assertIn("### Savings Radar", en)
        self.assertIn("$0.0015", en)
        self.assertIn("Cache optimization", en)
        self.assertIn("Short-turn routing", en)
        self.assertIn("Reasoning overhead", en)
        self.assertIn("Estimated from reference pricing, not actual billing.", en)

        self.assertIn("### 省钱雷达", zh)
        self.assertIn("$0.0015", zh)
        self.assertIn("缓存命中优化", zh)
        self.assertIn("短轮次降级路由", zh)
        self.assertIn("高推理开销诊断", zh)
        self.assertIn("基于参考价格估算，非实际账单。", zh)

        # Injection: 7-bit CSI/OSC/DCS/APC/PM/SOS, 8-bit C1, bidi, ZWSP-split path, UNC/Win/POSIX/file: paths, pipes
        evil_summary = (
            "ok \x1b[31mCSI\x1b[0m \x1b]0;OSC7\x07 \x1b]0;OSCST\x1b\\ "
            "\x1bPDCS7\x1b\\ \x1b_APC7\x1b\\ \x1b^PM7\x1b\\ \x1bXSOS7\x1b\\ "
            "\x9b31mC1CSI\x9b0m \x9d0;C1OSC\x9c \x90C1DCS\x9c \x9fC1APC\x9c \x9eC1PM\x9c \x98C1SOS\x9c "
            "\u202e\u2066\ufeff "
            "/Users/alice/My Project/secret.py "
            "/Us\u200bers/bob/hidden.txt "
            "C:\\Users\\Alice Smith\\My Docs\\secret.log "
            "\\\\fileserver\\shared folder\\payroll.xlsx "
            "file:///Users/carol/My%20Repo/token.txt "
            "file:///Users/dave/My Repo/key.txt "
            "zhipu/glm-5.3-flash evil\\|col\n|injected|"
        )
        injected = {
            "schema_version": 1,
            "priced_records": 1,
            "unpriced_records": 0,
            "unpriced_tokens": 0,
            "total_priced_spend_usd": 1.0,
            "total_estimated_savings_usd": 0.5,
            "savings_pct": 50.0,
            "target_cache_hit": 0.75,
            "levers": [
                {
                    "code": "cache_optimization",
                    "estimated_savings_usd": 0.5,
                    "affected_records": 1,
                    "confidence": "medium",
                    "en": evil_summary,
                    "zh": evil_summary,
                    "evidence": {},
                }
            ],
        }
        safe = audit_core.render_savings_radar_markdown(injected, lang="en")
        row_lines = [ln for ln in safe.splitlines() if ln.startswith("| Cache optimization |")]
        self.assertEqual(1, len(row_lines))
        row = row_lines[0]
        for forbidden in (
            "\x1b", "\x9b", "\x9d", "\x90", "\x9f", "\x9e", "\x98", "\x9c", "\x07",
            "\u202e", "\u2066", "\u200b", "\ufeff",
            "OSC7", "OSCST", "DCS7", "APC7", "PM7", "SOS7",
            "C1OSC", "C1DCS", "C1APC", "C1PM", "C1SOS", "31m",
            "/Users/alice", "My Project", "secret.py",
            "bob/hidden.txt", "Alice Smith", "secret.log",
            "fileserver", "shared folder", "payroll.xlsx",
            "carol", "token.txt", "dave", "key.txt",
        ):
            self.assertNotIn(forbidden, row, f"Leaked {forbidden!r} in {row!r}")
        # Legitimate vendor/model preserved; table column count stays exact (6 unescaped pipes)
        self.assertIn("zhipu/glm-5.3-flash", row)
        self.assertIn("evil\\\\\\|col", row)
        self.assertEqual(6, len(re.findall(r"(?<!\\)\|", row)))

        # Malformed / NaN / Inf / negative reports never crash or emit nan/inf
        for bad in (
            None, "bad", 42, {},
            {
                "priced_records": 1,
                "total_priced_spend_usd": float("nan"),
                "total_estimated_savings_usd": float("-inf"),
                "savings_pct": -5.0,
                "target_cache_hit": float("nan"),
                "levers": [
                    None,
                    {
                        "code": "cache_optimization",
                        "estimated_savings_usd": -0.0,
                        "affected_records": float("inf"),
                        "confidence": "high",
                        "en": "ok",
                    },
                    {
                        "code": "bad\n|code|",
                        "estimated_savings_usd": float("nan"),
                        "affected_records": -3,
                        "confidence": "unknown",
                        "en": None,
                    },
                ],
            },
        ):
            rendered = audit_core.render_savings_radar_markdown(bad, lang="en")  # type: ignore[arg-type]
            self.assertIsInstance(rendered, str)
            low = rendered.lower().replace("insufficient", "").replace("info", "")
            self.assertNotIn("nan", low)
            self.assertNotIn("inf", low)

    def test_r159_unterminated_escapes_charset_and_space_path_redaction(self):
        hostile = (
            "ok \x1b]0;OSC_UNTERM \x1b(Bafter file:/Users/alice/secret.log "
            "file:///tmp/a.log openai/gpt-5 ~bob/my docs/secret.key "
            "C:\\Users\\Alice v2.0\\My Docs\\secret.log /Users/John Doe/my file.txt"
        )
        rep = {
            "priced_records": 1,
            "total_priced_spend_usd": 5.0,
            "total_estimated_savings_usd": 1.0,
            "savings_pct": 20.0,
            "levers": [
                {
                    "code": "cache_optimization",
                    "estimated_savings_usd": 1.0,
                    "affected_records": 1,
                    "confidence": "high",
                    "en": hostile,
                    "zh": hostile,
                }
            ],
        }
        md = audit_core.render_savings_radar_markdown(rep, lang="en")
        for canary in ("OSC_UNTERM", "(B", "alice", "bob", "Alice", "John", "Doe", "secret", "file.txt", "Docs"):
            self.assertNotIn(canary, md, md)
        self.assertIn("openai/gpt-5", md)


def _md_cols(line: str) -> int:
    """Count unescaped pipes in one Markdown table row (escape-aware)."""
    count = 0
    index = 0
    while index < len(line):
        char = line[index]
        if char == "\\":
            index += 2
            continue
        if char == "|":
            count += 1
        index += 1
    return count


class DigestMarkdownCardTests(unittest.TestCase):
    """render_markdown: honest pricing, anonymization, red-team sanitization."""

    NOW = None

    def _record(self, day, *, source="claude", model="gpt-5.6-luna",
                parts=(1_000_000, 1_000_000, 0, 0, 0), session="ses-1",
                cwd="/synthetic/project-a"):
        return {
            "source": source, "ts": f"{day}T12:00:00Z", "date": day,
            "model": model, "input": parts[0], "output": parts[1],
            "cache_read": parts[2], "cache_write": parts[3],
            "total": sum(parts), "session": session, "cwd": cwd,
            "billing": {
                "v": 1,
                "present": {"input": True, "output": True, "cache_read": True,
                            "cache_write": True, "thoughts": True},
                "raw": {"input": parts[0], "output": parts[1],
                        "cache_read": parts[2], "cache_write": parts[3],
                        "thoughts": parts[4]},
                "parts": list(parts), "uncertain": False, "reasons": [],
            },
        }

    def _data(self, records):
        from datetime import datetime, timezone
        from tokens_cli import digest, outcomes

        now = datetime(2026, 12, 9, 12, tzinfo=timezone.utc)
        with mock.patch.object(outcomes, "_git_executable", return_value=None), \
                mock.patch.object(outcomes, "_load_outcomes_cache",
                                  return_value=outcomes._empty_cache()), \
                mock.patch.object(outcomes, "_store_outcomes_cache"):
            return digest.build_data(records, "2026-12-03", "2026-12-09", now=now)

    @staticmethod
    def _tables(md):
        """Return {header_line: [row lines]} for every table in ``md``."""
        tables, current = {}, None
        for line in md.splitlines():
            if line.startswith("| ") and current is None:
                current = line
                tables[current] = []
            elif line.startswith("|") and current is not None:
                tables[current].append(line)
            else:
                current = None
        return tables

    def _assert_constant_columns(self, md):
        for header, rows in self._tables(md).items():
            expected = _md_cols(header)
            self.assertEqual(5, expected, header)
            for row in rows:
                self.assertEqual(expected, _md_cols(row), row)

    def _md(self, **fields):
        base = {"since": "2026-12-03", "until": "2026-12-09", "days": 7,
                "total_cost": 10.0, "total_tokens": 1000, "unpriced_tokens": 0,
                "delta_pct": 5.0, "delta_new": False, "tools": [], "models": [],
                "projects": []}
        base.update(fields)
        return base

    # -- real build_data wiring --------------------------------------------

    def test_priced_partial_unpriced_and_empty_with_real_build_data(self):
        from tokens_cli import digest

        priced = self._data([
            self._record("2026-12-03", source="claude", session="c1"),
            self._record("2026-12-04", source="codex", session="x1", cwd="/synthetic/project-b"),
            self._record("2026-11-30", source="claude", session="p1"),
        ])
        before = copy.deepcopy(priced)
        en = digest.render_markdown(priced)
        self.assertEqual(before, priced)
        self.assertTrue(en.startswith("### AI Coding Digest (2026-12-03..2026-12-09)\n"), en)
        for header in ("| Tool | Tokens | Est. Spend | Share |",
                       "| Model | Tokens | Est. Spend | Share |",
                       "| Project | Tokens | Est. Spend | Share |"):
            self.assertIn(header, en)
        self.assertRegex(en, r"\*\*Est\. spend\*\* \$\d")
        self.assertIn("vs prev 7d", en)
        self.assertNotIn("partial", en)
        self.assertIn("| claude | 2.0M | $", en)
        self.assertIn("| project-a | 2.0M | $", en)
        self._assert_constant_columns(en)
        en.encode("cp1252")
        zh = digest.render_markdown(priced, lang="zh")
        for header in ("| 工具 | Tokens | 估算花费 | 占比 |",
                       "| 模型 | Tokens | 估算花费 | 占比 |",
                       "| 项目 | Tokens | 估算花费 | 占比 |"):
            self.assertIn(header, zh)
        self.assertTrue(zh.startswith("### AI 编程用量摘要 (2026-12-03..2026-12-09)\n"), zh)
        self.assertIn("较上期 7 天", zh)
        self._assert_constant_columns(zh)

        partial = self._data([
            self._record("2026-12-03", source="claude", session="c1"),
            self._record("2026-12-04", source="codex", session="x1", model="totally-unknown-model"),
        ])
        self.assertGreater(partial["unpriced_tokens"], 0)
        en_p = digest.render_markdown(partial)
        zh_p = digest.render_markdown(partial, lang="zh")
        self.assertIn("partial", en_p)
        self.assertIn("unpriced", en_p)
        self.assertIn("部分定价", zh_p)
        self.assertIn("| totally-unknown-model | 2.0M | unpriced | ", en_p)
        self._assert_constant_columns(en_p)
        en_p.encode("cp1252")

        none_priced = self._data([
            self._record("2026-12-03", source="codex", session="x1", model="totally-unknown-model"),
            self._record("2026-11-30", source="claude", session="p1"),  # priced previous period
        ])
        self.assertGreater(none_priced["previous_cost"], 0)
        en_u = digest.render_markdown(none_priced)
        zh_u = digest.render_markdown(none_priced, lang="zh")
        overview = [line for line in en_u.splitlines() if line.startswith("**Tokens**")][0]
        self.assertIn("unpriced (2.0M tokens)", overview)
        self.assertNotIn("$", overview)
        self.assertNotIn("%", overview)
        self.assertNotIn("vs prev", en_u)
        self.assertNotIn("$0.00", en_u)
        self.assertNotIn("$", en_u.replace("Est. Spend", ""))
        self.assertIn("无定价", zh_u)
        self.assertNotIn("$0.00", zh_u)
        self.assertNotIn("较上期", zh_u)
        self._assert_constant_columns(en_u)

        for empty in (self._data([]), {}, None, "x", 7, [], {"since": "2026-12-03"}):
            for lang, text in (("en", "No usage recorded in this period."),
                               ("zh", "本期暂无用量记录。")):
                out = digest.render_markdown(empty, lang=lang)
                self.assertIn(text, out)
                self.assertNotIn("| ---", out)
                self.assertNotIn("$0.00", out)
        digest.render_markdown(self._data([]), lang="en").encode("cp1252")
        self.assertTrue(digest.render_markdown({}).startswith("### AI Coding Digest\n"))

    def test_delta_rendering_and_suppression(self):
        from tokens_cli import digest

        def overview(**fields):
            out = digest.render_markdown(self._md(**fields))
            return [line for line in out.splitlines() if line.startswith("**Tokens**")][0]

        self.assertIn("**vs prev 7d** +5.0%", overview())
        self.assertIn("**vs prev 7d** -25.4%", overview(delta_pct=-25.44))
        self.assertIn("**vs prev 7d** 0.0%", overview(delta_pct=-0.00001))
        self.assertIn("**vs prev 7d** new", overview(delta_pct=None, delta_new=True))
        for none_delta in (None, float("nan"), float("inf"), "12", True):
            self.assertNotIn("vs prev", overview(delta_pct=none_delta), none_delta)
        self.assertNotIn("vs prev", overview(total_cost=None))
        self.assertNotIn("%", overview(total_cost=0.0, total_tokens=500, unpriced_tokens=500))
        self.assertIn(">+1000000%", overview(delta_pct=1e300))
        self.assertNotIn("-0.0", overview(delta_pct=-0.0))
        self.assertNotIn("nan", digest.render_markdown(self._md(total_cost=float("nan"))).lower())

    # -- anonymization -------------------------------------------------------

    def test_anonymize_and_aliases_leak_no_names(self):
        from tokens_cli import digest
        from tokens_cli.dashboard_payload import _ReportAliases

        data = self._data([
            self._record("2026-12-03", source="claude", model="gpt-5.6-luna",
                         cwd="/Users/alice/CanaryProject"),
            self._record("2026-12-04", source="codex", model="totally-unknown-canary-model",
                         session="x1", cwd="C:\\Users\\bob\\CanaryWinRepo"),
        ])
        canaries = ("claude", "codex", "gpt-5.6-luna", "canary-model", "CanaryProject",
                    "CanaryWinRepo", "alice", "bob", "Users")
        plain = digest.render_markdown(data)
        for canary in ("claude", "codex", "gpt-5.6-luna", "CanaryProject"):
            self.assertIn(canary, plain)
        variants = {
            "flag": digest.render_markdown(dict(data, anonymize=True)),
            "flag2": digest.render_markdown(dict(data, anonymized=True), lang="zh"),
            "report_aliases": digest.render_markdown(data, aliases=_ReportAliases()),
            "dict_aliases": digest.render_markdown(
                data, aliases={"/Users/alice/CanaryProject": "Alpha"}),
        }
        for name, md in variants.items():
            for canary in canaries:
                self.assertNotIn(canary, md, f"{name}: {canary}\n{md}")
            self.assertIn("Tool-1", md)
            self.assertIn("Model-1", md)
            self.assertIn("Project-", md.replace("Alpha", "Project-"))
            self._assert_constant_columns(md)
        self.assertIn("| Alpha |", variants["dict_aliases"])
        self.assertIn("| Project-1 |", variants["dict_aliases"])
        # Same name keeps the same alias; the order of appearance numbers them.
        again = digest.render_markdown(dict(data, anonymize=True))
        self.assertEqual(variants["flag"], again)

        hostile_alias = digest.render_markdown(
            self._md(projects=[{"label": "/x/y", "cost": 1.0}]),
            aliases={"/x/y": "A\x1b]0;ALIAS_UNTERM|B\n/Users/zed/p"})
        self.assertNotIn("ALIAS_UNTERM", hostile_alias)
        self.assertNotIn("zed", hostile_alias)
        self._assert_constant_columns(hostile_alias)
        for broken in (object(), 5, [], "x"):
            out = digest.render_markdown(
                self._md(projects=[{"label": "/x/secret", "cost": 1.0}]), aliases=broken)
            self.assertNotIn("secret", out)

    # -- red-team sanitization ----------------------------------------------

    def _one_tool(self, name, **kwargs):
        from tokens_cli import digest

        return digest.render_markdown(
            self._md(tools=[{"name": name, "cost": 10.0, "share": 1.0}]), **kwargs)

    def test_terminal_escape_bidi_and_control_stripping(self):
        cases = {
            "a\x1b[31mred\x1b[0mb": "[31m",
            "x\x1b]0;OSC_UNTERM": "OSC_UNTERM",
            "x\x1bPDCS_UNTERM": "DCS_UNTERM",
            "x\x1b_APC_UNTERM": "APC_UNTERM",
            "x\x1b^PM_UNTERM": "PM_UNTERM",
            "x\x1bXSOS_UNTERM": "SOS_UNTERM",
            "x\x1b]0;T\x07y": ";T",
            "x\x1b]0;T\x1b\\y": ";T",
            "x\x1bP1;2|payload\x1b\\y": "payload",
            "x\x9b31my": "31m",
            "x\x9d0;TITLE\x9cy": "TITLE",
            "x\x90DCS8\x9cy": "DCS8",
            "x\x98SOS8\x9cy": "SOS8",
            "x\x9ePM8\x9cy": "PM8",
            "x\x9fAPC8\x9cy": "APC8",
            "x\x1b(By": "(B",
            "x\x1b)0y": ")0",
            "x\x1b\u200b[31my": "[31m",
        }
        for raw, canary in cases.items():
            md = self._one_tool(raw)
            self.assertNotIn(canary, md, repr(raw))
            self.assertTrue(md.startswith("### "), repr(raw))
            for ch in md:
                self.assertFalse(ord(ch) < 32 and ch != "\n", repr(raw))
                self.assertFalse(0x7F <= ord(ch) <= 0x9F, repr(raw))
        self.assertIn("| xy |", self._one_tool("x\x1b]0;T\x07y"))
        self.assertIn("| x |", self._one_tool("x\x1b]0;OSC_UNTERM"))

        md = self._one_tool("a\nb\tc\u2028d\u2029e\u0085f\rg\x0bh\x0ci\u00a0j\u3000k")
        self.assertIn("| a b c d e f g h i j k |", md)
        hostile = "s\u202eafe\u202a\u2066\u2069\u200b\u200d\u2060\ufeff\u00ad\u061c\U000e0041-name\ud800"
        md = self._one_tool(hostile)
        self.assertIn("| safe-name |", md)
        for ch in "\u202e\u202a\u2066\u2069\u200b\u200d\u2060\ufeff\u00ad\u061c\U000e0041\ud800":
            self.assertNotIn(ch, md)
        md_zh = self._one_tool(hostile, lang="zh")
        md_zh.encode("utf-8")

    def test_path_redaction_keeps_models_urls_and_dates(self):
        hostile = (
            "ok \x1b]0;OSC_UNTERM \x1b(Bafter file:/Users/alice/secret.log "
            "file:///tmp/a.log openai/gpt-5 ~bob/my docs/secret.key "
            "C:\\Users\\Alice v2.0\\My Docs\\secret.log /Users/John Doe/my file.txt"
        )
        md = self._one_tool(hostile)
        for canary in ("OSC_UNTERM", "(B", "alice", "bob", "Alice", "John", "Doe",
                       "secret", "file.txt", "Docs", "tmp", "a.log"):
            self.assertNotIn(canary, md, md)
        self.assertIn("openai/gpt-5", md)
        self.assertIn("(path)", md)
        self.assertIn("ok after", md)

        redacted = {
            "file:/Users/alice/s.log": "alice",
            "file:///Users/alice/s.log": "alice",
            "FILE:///C:/Users/alice/s.log": "alice",
            "\\\\fileserver\\share\\conf.ini": "fileserver",
            "\\\\\\\\fileserver\\\\share\\\\conf.ini": "share",
            "//fileserver/share/conf.ini": "fileserver",
            "C:\\Users\\Alice v2.0\\My Docs\\secret.log": "Alice",
            "D:/work/My Secret Repo/x.py": "Secret",
            "/Users/John Doe/my file.txt": "John",
            "/opt/My Big Secret Repo/secret.py": "Secret",
            "/home/zed/proj": "zed",
            "~/.ssh/id_rsa": "ssh",
            "~bob/my docs/secret.key": "bob",
            "see /var/log/app/error.log now": "error.log",
            "path:/Users/zed/p": "zed",
        }
        for raw, canary in redacted.items():
            out = self._one_tool(raw)
            self.assertNotIn(canary, out, raw)
            self.assertIn("(path)", out, raw)
        self.assertIn("| see (path) now |", self._one_tool("see /var/log/app/error.log now"))
        after = self._one_tool("/opt/My Big Secret Repo/secret.py openai/gpt-5")
        self.assertIn("| (path) openai/gpt-5 |", after)
        self.assertIn("| (path) openai/gpt-5 |", self._one_tool("/Users/alice/proj openai/gpt-5"))

        kept = ["openai/gpt-5", "anthropic/claude-sonnet-4-6", "vendor/model", "2026/12/27",
                "https://example.com/a/b", "http://example.com/x/y?z=1", "google/gemini-2.5-pro",
                "meta-llama/llama-3.1-70b", "a/b", "1/2", "and/or"]
        for raw in kept:
            self.assertIn(f"| {raw} |", self._one_tool(raw), raw)
        mixed = self._one_tool("https://example.com/a/b openai/gpt-5 2026/12/27")
        self.assertIn("| https://example.com/a/b openai/gpt-5 2026/12/27 |", mixed)

    def test_table_injection_keeps_columns_constant(self):
        from tokens_cli import digest

        nasty = [
            "evil\\|model\n|injected|\x1b[31m\x07",
            "a|b|c|d|e|f", "||||", "\\", "\\\\", "\\|", "`|`", "end\\",
            "[x](http://evil.example/p) <img src=x onerror=alert(1)>",
            "| --- | --- |\n| x | y |", "x\u2028| y |",
        ]
        data = self._md(
            tools=[{"name": n, "cost": 1.0 + i, "share": 0.1, "tokens": 5}
                   for i, n in enumerate(nasty)],
            models=[{"name": n, "cost": 1.0} for n in nasty],
            projects=[{"label": f"/x/{n}", "cost": 1.0} for n in nasty])
        for lang in ("en", "zh"):
            md = digest.render_markdown(data, lang=lang)
            self._assert_constant_columns(md)
            tables = self._tables(md)
            self.assertEqual(3, len(tables))
            self.assertEqual([10, 5, 5], [len(rows) - 1 for rows in tables.values()])
            self.assertNotIn("<img", md)
            self.assertNotIn("[x](http", md)
            self.assertIn("\\[x\\](http://evil.example/p)", md)
            self.assertNotIn("\n| x | y |", md)
        md = self._one_tool("evil\\|model\n|injected|")
        self.assertIn("evil\\\\\\|model \\|injected\\|", md)
        self.assertNotIn("\x07", md)
        self.assertEqual(
            [5, 5], [_md_cols(line) for line in md.splitlines() if line.startswith("| evil")] * 2)

    def test_redos_bounded_inputs_are_fast(self):
        import time
        from tokens_cli import digest

        patterns = [
            "/a b " , "\x1b]", "/a", "C:\\a b\\", "~/", "/", "\\\\", "file:/", "a ", "\x1b[",
            "/a b c d e f g h/", "\x9d", "\x1bP", "//", "x/y/", "\u202e", "|", "\\", "`",
            "/Users/John Doe/my file ", "C:\\Users\\a v2.0\\", "~bob/my docs/",
        ]
        for size in (20_000, 50_000):
            for pattern in patterns:
                hostile = (pattern * (size // len(pattern) + 1))[:size]
                data = self._md(
                    since=hostile, until=hostile,
                    tools=[{"name": hostile, "cost": 1.0}],
                    models=[{"name": hostile, "cost": 1.0}],
                    projects=[{"label": hostile, "cost": 1.0}])
                best = min(self._timed(digest.render_markdown, data) for _ in range(3))
                self.assertLess(best, 0.2, f"{size} {pattern!r}: {best * 1000:.1f}ms")
        many = self._md(tools=[{"name": f"t{i}", "cost": float(i)} for i in range(200_000)])
        self.assertLess(min(self._timed(digest.render_markdown, many) for _ in range(3)), 0.5)
        del time

    @staticmethod
    def _timed(func, *args):
        import time

        start = time.perf_counter()
        func(*args)
        return time.perf_counter() - start

    # -- malformed input -------------------------------------------------------

    def test_malformed_inputs_degrade_safely_without_mutation(self):
        from decimal import Decimal as D
        from tokens_cli import digest

        for bad in (None, "str", 123, 1.5, [], (), {}, object(), b"bytes"):
            for lang in ("en", "zh", None, "fr", 5):
                self.assertIsInstance(digest.render_markdown(bad, lang=lang), str)  # type: ignore[arg-type]

        bool_nan = {
            "since": None, "until": True, "days": True, "total_cost": True,
            "total_tokens": float("nan"), "unpriced_tokens": float("inf"),
            "delta_pct": float("-inf"), "delta_new": "yes",
            "tools": "oops", "models": [None, 1, "x", [], {"name": None, "cost": "bad"}],
            "projects": [{"label": None, "cost": float("nan"), "tokens": True, "share": "x"},
                         {"label": ["list"], "cost": -5, "tokens": -1},
                         {"label": b"bytes", "cost": D("NaN")},
                         {"label": 10 ** 400, "cost": 10 ** 400}],
        }
        snapshot = copy.deepcopy(bool_nan)
        out = digest.render_markdown(bool_nan)
        self.assertEqual(repr(snapshot), repr(bool_nan))
        self.assertNotIn("nan", out.lower())
        self.assertNotIn("inf", out.lower())
        self.assertNotIn("-0.0", out)
        self.assertNotIn("True", out)
        self._assert_constant_columns(out)

        weird = self._md(
            total_cost=-3.0, total_tokens=-5,
            tools=[{"name": "t", "cost": -1.0, "share": float("nan"), "tokens": float("inf")},
                   {"name": "u", "cost": 1e300, "share": 5.0},
                   {"name": "v", "cost": D("1.5"), "share": -2}])
        md = digest.render_markdown(weird)
        self.assertNotIn("-0.0", md)
        self.assertNotIn("-$1", md)
        self.assertNotIn("-$3", md)
        self.assertNotIn("| -1", md)
        self.assertNotIn("nan", md.lower())
        self.assertIn("100.0%", md)
        self.assertIn("| u | - | $>1,000,000,000,000 | 100.0% |", md)
        self._assert_constant_columns(md)

        # numeric strings, booleans and negatives never count as numbers
        strings = digest.render_markdown(self._md(total_cost="9.99", total_tokens="500"))
        self.assertNotIn("9.99", strings)
        self.assertNotIn("500", strings)

        class Boom:
            def __str__(self):
                raise RuntimeError("boom")

        out = digest.render_markdown(self._md(tools=[{"name": Boom(), "cost": 1.0}]))
        self.assertIsInstance(out, str)
        self._assert_constant_columns(out)

    def test_row_limits_ordering_and_default_signature(self):
        import inspect
        from tokens_cli import digest

        sig = inspect.signature(digest.render_markdown)
        self.assertEqual(["data", "lang", "aliases"], list(sig.parameters))
        self.assertEqual(inspect.Parameter.KEYWORD_ONLY, sig.parameters["lang"].kind)
        self.assertEqual("en", sig.parameters["lang"].default)
        self.assertIsNone(sig.parameters["aliases"].default)

        data = self._md(
            tools=[{"name": f"tool{i}", "cost": float(i)} for i in range(30)],
            models=[{"name": f"model{i}", "cost": float(i)} for i in range(30)],
            projects=[{"label": f"/x/p{i}", "cost": float(i)} for i in range(30)])
        md = digest.render_markdown(data)
        rows = [len(r) - 1 for r in self._tables(md).values()]
        self.assertEqual([10, 5, 5], rows)
        self.assertIn("| tool29 |", md)
        self.assertNotIn("| tool19 |", md)
        self.assertLess(md.index("| tool29 |"), md.index("| tool28 |"))
        anon = digest.render_markdown(dict(data, anonymize=True))
        self.assertIn("| Tool-1 |", anon)
        self.assertNotIn("Tool-11", anon)
        self.assertNotIn("tool29", anon)

    def test_existing_renderers_unchanged_and_rows_gain_tokens(self):
        from tokens_cli import digest

        data = self._data([self._record("2026-12-03")])
        self.assertEqual(2_000_000, data["tools"][0]["tokens"])
        self.assertEqual(2_000_000, data["models"][0]["tokens"])
        self.assertEqual(2_000_000, data["projects"][0]["tokens"])
        self.assertIn("AI coding weekly digest", digest.render(data))
        self.assertIn("|", digest.render_oneline(data))
        self.assertEqual(1, digest.render_json_payload(data)["schema_version"])
        self.assertIn("| claude | 2.0M |", digest.render_markdown(data))

    # -- lightweight import guard ----------------------------------------------

    def test_digest_keeps_light_imports_after_render_markdown(self):
        import ast
        import os
        from pathlib import Path
        import subprocess
        import sys
        import tempfile

        repo_root = Path(__file__).resolve().parents[1]
        src_dir = repo_root / "src"
        path = src_dir / "tokens_cli" / "digest.py"
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        top = set()
        for node in tree.body:
            if isinstance(node, ast.Import):
                top.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                top.add(node.module.split(".")[0])
        heavy = {"urllib", "http", "plistlib", "sqlite3", "csv", "statistics", "tempfile",
                 "shutil", "subprocess", "platform", "email", "ssl", "socket", "unicodedata",
                 "json", "logging", "hashlib", "difflib", "calendar", "textwrap"}
        self.assertEqual([], sorted(top & heavy))
        self.assertEqual({"__future__", "collections", "decimal", "math", "os", "re", "sys",
                          "datetime"}, top - {"config"})

        probe = (
            "import importlib, json, sys\n"
            "importlib.import_module('tokens_cli.config')\n"
            "before = set(sys.modules)\n"
            "digest = importlib.import_module('tokens_cli.digest')\n"
            "digest.render_markdown({'since': 'a', 'tools': [{'name': '/Users/a b/c', 'cost': 1}]})\n"
            "digest.render_markdown(None, lang='zh')\n"
            "forbidden = sys.argv[1:]\n"
            "print(json.dumps(sorted(m for m in forbidden if m in sys.modules and m not in before)))\n"
        )
        with tempfile.TemporaryDirectory(prefix="tokens-digest-md-") as tmp:
            home = os.path.join(tmp, "home")
            os.makedirs(home)
            env = {"HOME": home, "USERPROFILE": home, "PYTHONPATH": str(src_dir), "TZ": "UTC",
                   "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8", "PATH": "/usr/bin:/bin"}
            for hint in ("SystemRoot", "PATHEXT"):
                if hint in os.environ:
                    env[hint] = os.environ[hint]
            proc = subprocess.run([sys.executable, "-c", probe, *sorted(heavy)], cwd=tmp, env=env,
                                  capture_output=True, text=True, timeout=30)
            self.assertEqual(0, proc.returncode, proc.stderr[-800:])
            self.assertEqual([], json.loads(proc.stdout))


class AuditCacheEfficiencyTests(unittest.TestCase):
    """Tests for analyze_cache_efficiency and render_cache_efficiency_markdown."""

    def test_exact_decimal_roi_amortization_and_grade_thresholds(self):
        rates = {
            "m-pos": [3.0, 15.0, 0.3, 3.75, 15.0],
            "m-neg": [3.0, 15.0, 0.3, 3.75, 15.0],
            "m-free-write": [4.0, 20.0, 0.4, 0.0, 20.0],
            "m-zero-write": [2.0, 10.0, 0.2, 2.5, 10.0],
        }
        # Positive ROI: input=200k, cr=800k, cw=400k (hit=80%, amort=2.0x)
        # gross = (3.0 - 0.3) * 800k / 1e6 = 2.16
        # premium = (3.75 - 3.0) * 400k / 1e6 = 0.30
        # net = 1.86; baseline = 1.4M * 3.0 / 1e6 = 4.20; roi = 1.86 / 4.20 * 100 = 44.2857
        pos_rec = _make_record(
            ts="2026-12-23T10:00:00Z", day="2026-12-23", source="claude",
            model="m-pos", inp=200_000, out=50_000, cache_read=800_000, cache_write=400_000,
        )
        rep_pos = audit_core.analyze_cache_efficiency([pos_rec], rates_table=rates)
        self.assertEqual("tokens.cache_efficiency.v1", rep_pos["schema"])
        self.assertFalse(rep_pos["anonymized"])
        self.assertTrue(rep_pos["complete"])
        self.assertEqual(1, rep_pos["total_records"])
        self.assertEqual(1, rep_pos["priced_records"])
        self.assertEqual(0, rep_pos["unpriced_records"])
        self.assertEqual(0, rep_pos["unpriced_tokens"])
        ov = rep_pos["overall"]
        self.assertEqual(1_000_000, ov["cacheable_tokens"])
        self.assertEqual(800_000, ov["cache_read_tokens"])
        self.assertEqual(400_000, ov["cache_write_tokens"])
        self.assertEqual(80.0, ov["cache_hit_pct"])
        self.assertEqual(2.0, ov["write_amortization_ratio"])
        self.assertEqual(2.16, ov["gross_read_savings_usd"])
        self.assertEqual(0.3, ov["write_premium_usd"])
        self.assertEqual(1.86, ov["net_savings_usd"])
        self.assertEqual(44.2857, ov["net_roi_pct"])
        self.assertEqual("excellent", ov["grade"])
        json.dumps(rep_pos, allow_nan=False)
        _assert_no_neg_zero(self, rep_pos)

        # Negative ROI: expensive cache writes with zero reads
        # gross = 0, premium = 0.75 * 1M / 1e6 = 0.75, net = -0.75
        # baseline = 1.1M * 3.0 / 1e6 = 3.30, roi = -22.7273
        neg_rec = _make_record(
            ts="2026-12-23T10:01:00Z", day="2026-12-23", source="codex",
            model="m-neg", inp=100_000, cache_read=0, cache_write=1_000_000,
        )
        rep_neg = audit_core.analyze_cache_efficiency([neg_rec], rates_table=rates)
        ov_neg = rep_neg["overall"]
        self.assertEqual(0.0, ov_neg["gross_read_savings_usd"])
        self.assertEqual(0.75, ov_neg["write_premium_usd"])
        self.assertEqual(-0.75, ov_neg["net_savings_usd"])
        self.assertEqual(-22.7273, ov_neg["net_roi_pct"])
        self.assertEqual(0.0, ov_neg["write_amortization_ratio"])
        self.assertEqual("negative_roi", ov_neg["grade"])
        json.dumps(rep_neg, allow_nan=False)
        _assert_no_neg_zero(self, rep_neg)

        # Free cache write (cache_write_rate=0 < input_rate=4.0) yields negative write premium
        free_w = {
            "source": "gemini", "model": "m-free-write",
            "input": 500_000, "output": 0, "cache_read": 500_000, "cache_write": 250_000, "reasoning": 0,
        }
        rep_fw = audit_core.analyze_cache_efficiency([free_w], rates_table=rates)
        self.assertEqual(1.8, rep_fw["overall"]["gross_read_savings_usd"])
        self.assertEqual(-1.0, rep_fw["overall"]["write_premium_usd"])
        self.assertEqual(2.8, rep_fw["overall"]["net_savings_usd"])
        self.assertEqual("good", rep_fw["overall"]["grade"])

        # Zero cache write -> write_amortization_ratio is None
        zw_rec = _make_record(
            ts="2026-12-23T10:02:00Z", day="2026-12-23", source="claude",
            model="m-zero-write", inp=300, cache_read=700, cache_write=0,
        )
        rep_zw = audit_core.analyze_cache_efficiency([zw_rec], rates_table=rates)
        self.assertIsNone(rep_zw["overall"]["write_amortization_ratio"])
        self.assertEqual(70.0, rep_zw["overall"]["cache_hit_pct"])
        self.assertEqual("excellent", rep_zw["overall"]["grade"])

        # All-zero cache -> no_data
        empty_cache = _make_record(
            ts="2026-12-23T10:03:00Z", day="2026-12-23", source="claude",
            model="m-zero-write", inp=0, out=50, cache_read=0, cache_write=0,
        )
        rep_nd = audit_core.analyze_cache_efficiency([empty_cache], rates_table=rates)
        self.assertEqual("no_data", rep_nd["overall"]["grade"])
        self.assertIsNone(rep_nd["overall"]["cache_hit_pct"])
        self.assertIsNone(rep_nd["overall"]["write_amortization_ratio"])
        self.assertIsNone(rep_nd["overall"]["net_roi_pct"])

        # cacheable == 0 with cache_write > 0: unpriced -> low, priced negative -> negative_roi
        cw_only = {"source": "t", "model": "m-neg", "input": 0, "cache_read": 0, "cache_write": 1000}
        self.assertEqual("low", audit_core.analyze_cache_efficiency([cw_only], rates_table=None)["overall"]["grade"])
        self.assertEqual("negative_roi", audit_core.analyze_cache_efficiency([cw_only], rates_table=rates)["overall"]["grade"])

        # Grade boundary thresholds: 15 / 40 / 70
        for cr, inp, expected_grade in (
            (1499, 8501, "low"),
            (1500, 8500, "fair"),
            (3999, 6001, "fair"),
            (4000, 6000, "good"),
            (6999, 3001, "good"),
            (7000, 3000, "excellent"),
        ):
            rec = {"source": "cli", "model": "m-zero-write", "input": inp, "cache_read": cr}
            rep = audit_core.analyze_cache_efficiency([rec], rates_table=rates)
            self.assertEqual(expected_grade, rep["overall"]["grade"], f"cr={cr}, inp={inp}")

        # Deterministic sorting: cache_read_tokens desc, name asc
        tie_recs = [
            {"source": "zeta", "model": "m-b", "input": 100, "cache_read": 500},
            {"source": "alpha", "model": "m-a", "input": 100, "cache_read": 500},
            {"source": "mid", "model": "m-top", "input": 100, "cache_read": 900},
        ]
        rep_sort = audit_core.analyze_cache_efficiency(tie_recs, rates_table=None)
        self.assertEqual(["mid", "alpha", "zeta"], [r["tool"] for r in rep_sort["by_tool"]])
        self.assertEqual(["m-top", "m-a", "m-b"], [r["model"] for r in rep_sort["by_model"]])

    def test_honest_pricing_and_malformed_record_filtering(self):
        # rates_table=None never fakes $0.00
        rec = _make_record(
            ts="2026-12-23T10:00:00Z", day="2026-12-23", source="claude",
            model="acme-pro", inp=1000, cache_read=500, cache_write=200,
        )
        rep_none = audit_core.analyze_cache_efficiency([rec], rates_table=None)
        self.assertFalse(rep_none["complete"])
        self.assertEqual(0, rep_none["priced_records"])
        self.assertEqual(1, rep_none["unpriced_records"])
        self.assertEqual(1700, rep_none["unpriced_tokens"])
        for k in ("gross_read_savings_usd", "write_premium_usd", "net_savings_usd", "net_roi_pct"):
            self.assertIsNone(rep_none["overall"][k])
            self.assertIsNone(rep_none["by_tool"][0][k])
            self.assertIsNone(rep_none["by_model"][0][k])

        # Missing required rate for each non-zero bucket is strictly unpriced
        incomplete_rates = {
            "no-cr": [3.0, 15.0, None, 3.75, 15.0],
            "no-cw": [3.0, 15.0, 0.3, None, 15.0],
            "no-in": [None, 15.0, 0.3, 3.75, 15.0],
            "ok": [3.0, 15.0, 0.3, 3.75, 15.0],
        }
        mixed = [
            {"source": "s1", "model": "no-cr", "input": 100, "cache_read": 200},
            {"source": "s1", "model": "no-cw", "input": 100, "cache_write": 300},
            {"source": "s1", "model": "no-in", "input": 100, "cache_read": 200},
            {"source": "s1", "model": "unknown-model", "input": 50, "cache_read": 50},
            {"source": "s1", "model": "ok", "input": 100, "cache_read": 900},
        ]
        rep_mix = audit_core.analyze_cache_efficiency(mixed, rates_table=incomplete_rates)
        self.assertFalse(rep_mix["complete"])
        self.assertEqual(5, rep_mix["total_records"])
        self.assertEqual(1, rep_mix["priced_records"])
        self.assertEqual(4, rep_mix["unpriced_records"])
        self.assertEqual(300 + 400 + 300 + 100, rep_mix["unpriced_tokens"])
        # Only the "ok" record contributes USD: (3.0 - 0.3) * 900 / 1e6 = 0.00243
        self.assertEqual(0.00243, rep_mix["overall"]["net_savings_usd"])

        # Malformed records and containers are skipped safely
        bad_records = [
            None, "bad", 42, {},
            {"source": "x", "model": "ok", "input": True, "cache_read": 100},
            {"source": "x", "model": "ok", "input": -5, "cache_read": 100},
            {"source": "x", "model": "ok", "input": 1.5, "cache_read": 100},
            {"source": "x", "model": "ok", "input": float("nan"), "cache_read": 100},
            {"source": "x", "model": "ok", "input": 100, "cache_read": 100, "total": 999},
            {"source": "x", "model": "ok", "input": 100, "billing": {"v": 1, "parts": [100, 0, 0, 0, 0], "uncertain": True}},
        ]
        rep_bad = audit_core.analyze_cache_efficiency(bad_records, rates_table=incomplete_rates)
        self.assertEqual(0, rep_bad["total_records"])
        self.assertEqual("no_data", rep_bad["overall"]["grade"])
        self.assertFalse(rep_bad["complete"])
        json.dumps(rep_bad, allow_nan=False)

        # Non-dict rates_table and empty input
        self.assertFalse(audit_core.analyze_cache_efficiency([rec], rates_table="invalid")["complete"])  # type: ignore[arg-type]
        self.assertEqual(0, audit_core.analyze_cache_efficiency("not-a-list")["total_records"])  # type: ignore[arg-type]

        # Huge 10**400 token count stays JSON-safe with allow_nan=False
        huge_rec = {"source": "h", "model": "ok", "input": 10**400, "cache_read": 10**400}
        rep_huge = audit_core.analyze_cache_efficiency([huge_rec], rates_table=incomplete_rates)
        json.dumps(rep_huge, allow_nan=False)
        _assert_no_neg_zero(self, rep_huge)
        self.assertEqual(50.0, rep_huge["overall"]["cache_hit_pct"])
        self.assertIsNone(rep_huge["overall"]["net_savings_usd"])

    def test_anonymize_immutability_and_no_leakage(self):
        rates = {
            "secret-vendor/secret-model-alpha": [3.0, 15.0, 0.3, 3.75, 15.0],
            "secret-vendor/secret-model-beta": [2.0, 10.0, 0.2, 2.5, 10.0],
        }
        records = [
            _make_record(
                ts="2026-12-23T10:00:00Z", day="2026-12-23",
                source="SECRET_TOOL_ONE", model="secret-vendor/secret-model-alpha",
                inp=200, cache_read=800, cache_write=100,
                cwd="/Users/alice/SUPER_SECRET_PROJECT", session="CANARY_SESSION_999",
            ),
            _make_record(
                ts="2026-12-23T10:01:00Z", day="2026-12-23",
                source="SECRET_TOOL_TWO", model="secret-vendor/secret-model-beta",
                inp=500, cache_read=100,
                cwd="/Users/bob/OTHER_SECRET_PROJECT", session="CANARY_SESSION_888",
            ),
        ]
        # Add extra distinct tools to verify Tool AA naming past Z
        for idx in range(26):
            records.append(
                {
                    "source": f"canary-extra-tool-{idx}",
                    "model": f"canary-extra-model-{idx}",
                    "input": 10,
                    "cache_read": 0,
                }
            )
        rec_snap = copy.deepcopy(records)
        rates_snap = copy.deepcopy(rates)

        rep = audit_core.analyze_cache_efficiency(records, rates_table=rates, anonymize=True)
        self.assertEqual(rec_snap, records)
        self.assertEqual(rates_snap, rates)
        self.assertTrue(rep["anonymized"])

        tool_names = [r["tool"] for r in rep["by_tool"]]
        model_names = [r["model"] for r in rep["by_model"]]
        self.assertEqual("Tool A", tool_names[0])
        self.assertEqual("Tool B", tool_names[1])
        self.assertIn("Tool AA", tool_names)
        self.assertEqual("Model A", model_names[0])
        self.assertEqual("Model B", model_names[1])
        self.assertIn("Model AA", model_names)

        dumped = json.dumps(rep, allow_nan=False)
        md_en = audit_core.render_cache_efficiency_markdown(rep, lang="en", max_rows=30)
        md_zh = audit_core.render_cache_efficiency_markdown(rep, lang="zh", max_rows=30)
        for canary in (
            "SECRET_TOOL_ONE", "SECRET_TOOL_TWO",
            "secret-vendor", "secret-model-alpha", "secret-model-beta",
            "SUPER_SECRET_PROJECT", "OTHER_SECRET_PROJECT",
            "CANARY_SESSION_999", "CANARY_SESSION_888",
            "canary-extra-tool", "canary-extra-model",
            "SENSITIVE_PROMPT_TEXT",
        ):
            self.assertNotIn(canary, dumped)
            self.assertNotIn(canary, md_en)
            self.assertNotIn(canary, md_zh)

    def test_render_cache_efficiency_markdown_bilingual_redteam_and_redos(self):
        import time

        rates = {"openai/gpt-5": [3.0, 15.0, 0.3, 3.75, 15.0]}
        rec = _make_record(
            ts="2026-12-23T10:00:00Z", day="2026-12-23", source="claude",
            model="openai/gpt-5", inp=200_000, cache_read=800_000, cache_write=200_000,
        )
        rep = audit_core.analyze_cache_efficiency([rec], rates_table=rates)
        en = audit_core.render_cache_efficiency_markdown(rep, lang="en")
        zh = audit_core.render_cache_efficiency_markdown(rep, lang="zh")

        self.assertIn("### Prompt Cache ROI Scorecard [EXCELLENT]", en)
        self.assertIn("#### By Tool", en)
        self.assertIn("#### By Model", en)
        self.assertIn("| Name | Hit Rate | Write Ratio | Net Saved | Grade |", en)
        self.assertIn("openai/gpt-5", en)
        en.encode("cp1252")
        for bad_unicode in ("\u2013", "\u2014", "\u2192"):
            self.assertNotIn(bad_unicode, en)

        self.assertIn("### 提示词缓存 ROI 评分卡 [优秀]", zh)
        self.assertIn("#### 按工具", zh)
        self.assertIn("#### 按模型", zh)
        self.assertIn("| 名称 | 命中率 | 写回读比 | 净省金额 | 评级 |", zh)

        # Incomplete pricing notice & empty state (no empty tables)
        rep_unpriced = audit_core.analyze_cache_efficiency([rec], rates_table=None)
        en_up = audit_core.render_cache_efficiency_markdown(rep_unpriced, lang="en")
        self.assertIn("Incomplete pricing", en_up)
        self.assertIn("unpriced", en_up)
        en_up.encode("cp1252")

        empty_en = audit_core.render_cache_efficiency_markdown({}, lang="en")
        empty_zh = audit_core.render_cache_efficiency_markdown(None, lang="zh")  # type: ignore[arg-type]
        self.assertNotIn("| :--- |", empty_en)
        self.assertNotIn("| :--- |", empty_zh)
        empty_en.encode("cp1252")

        # Red-team injection, ANSI/C1/unterminated, bidi/Cf/line-sep, paths, URL preservation, backticks & pipes
        evil = (
            "ok \x1b[31mCSI\x1b[0m \x1b[38;5;208 \x1b]0;OSC7\x07 \x1b]0;OSC_UNTERM "
            "\x1b(Bafter \x1bPDCS7\x1b\\ \x1b_APC7\x1b\\ \x1b^PM7\x1b\\ \x1bXSOS7\x1b\\ "
            "\x9b31mC1\x9b0m \x9b38;5 \x9d0;C1OSC\x9c \x90C1DCS\x9c \x9fC1APC\x9c \x9eC1PM\x9c \x98C1SOS\x9c "
            "\u202e\u2066\u200b\ufeff "
            "a\u2028b\u2029c "
            "file:/Users/alice/secret.log file:///Users/carol/My Repo (2)/token.txt "
            "\\\\fileserver\\share (ro)\\payroll.xlsx "
            "C:\\Program Files (x86)\\My App\\secret.log "
            "C:\\Users\\Alice. Smith\\My Docs\\key.pem "
            "/Users/John Doe/My Project (v2)/secret.txt "
            "/Us\u200bers/bob/hidden.txt "
            "~dave/my docs/id_rsa "
            "https://example.com/a/b http://example.com/x/y openai/gpt-5 2026/12/29 "
            "`code` evil\\|col\n|injected|"
        )
        hostile_rep = {
            "schema": "tokens.cache_efficiency.v1",
            "complete": True,
            "total_records": 1,
            "priced_records": 1,
            "unpriced_records": 0,
            "unpriced_tokens": 0,
            "overall": {
                "cacheable_tokens": 1000,
                "cache_read_tokens": 800,
                "cache_write_tokens": 200,
                "cache_hit_pct": 80.0,
                "write_amortization_ratio": 4.0,
                "net_savings_usd": 1.25,
                "net_roi_pct": 40.0,
                "grade": "excellent",
            },
            "by_tool": [
                {
                    "tool": evil,
                    "cache_hit_pct": 80.0,
                    "write_amortization_ratio": 4.0,
                    "net_savings_usd": 1.25,
                    "grade": "excellent",
                }
            ],
            "by_model": [
                {
                    "model": "openai/gpt-5",
                    "cache_hit_pct": float("nan"),
                    "write_amortization_ratio": float("inf"),
                    "net_savings_usd": -0.0,
                    "grade": "bad\n|grade|",
                }
            ],
        }
        hostile_snap = copy.deepcopy(hostile_rep)
        safe = audit_core.render_cache_efficiency_markdown(hostile_rep, lang="en")
        self.assertEqual(hostile_snap, hostile_rep)
        safe.encode("cp1252")

        table_rows = [
            ln for ln in safe.splitlines()
            if ln.startswith("|") and not ln.startswith("| Name |") and not ln.startswith("| :--- |")
        ]
        self.assertEqual(2, len(table_rows))
        for row in table_rows:
            self.assertEqual(6, len(re.findall(r"(?<!\\)\|", row)), f"Bad column count in {row!r}")
            self.assertNotIn("`", row)

        tool_row = table_rows[0]
        for forbidden in (
            "\x1b", "\x9b", "\x9d", "\x90", "\x9f", "\x9e", "\x98", "\x9c", "\x07",
            "\u202e", "\u2066", "\u200b", "\ufeff", "\u2028", "\u2029",
            "OSC7", "OSC_UNTERM", "38;5;208", "(B", "DCS7", "APC7", "PM7", "SOS7",
            "C1OSC", "C1DCS", "C1APC", "C1PM", "C1SOS",
            "alice", "carol", "token.txt", "fileserver", "payroll.xlsx",
            "Program Files", "secret.log", "Alice", "key.pem",
            "John Doe", "secret.txt", "bob", "hidden.txt", "dave", "id_rsa",
        ):
            self.assertNotIn(forbidden, tool_row, f"Leaked {forbidden!r} in {tool_row!r}")
        for preserved in (
            "https://example.com/a/b",
            "http://example.com/x/y",
            "openai/gpt-5",
            "2026/12/29",
            "a b c",
            "evil\\\\\\|col",
        ):
            self.assertIn(preserved, tool_row, f"Lost {preserved!r} in {tool_row!r}")

        # max_rows normalization (malformed never crashes)
        for bad_max in (True, False, None, "bad", -3, 0, 500):
            rendered = audit_core.render_cache_efficiency_markdown(rep, lang="en", max_rows=bad_max)  # type: ignore[arg-type]
            self.assertIsInstance(rendered, str)
            rendered.encode("cp1252")
        many_tools = {
            "total_records": 5,
            "complete": True,
            "overall": rep["overall"],
            "by_tool": [{"tool": f"t-{i}", "cache_hit_pct": 50.0, "grade": "good"} for i in range(5)],
            "by_model": [],
        }
        capped = audit_core.render_cache_efficiency_markdown(many_tools, lang="en", max_rows=2)
        self.assertIn("| t-0 |", capped)
        self.assertIn("| t-1 |", capped)
        self.assertNotIn("| t-2 |", capped)

        # Malformed / NaN / Inf / 10**400 report degradation
        for bad_rep in (
            "bad",
            42,
            {
                "total_records": 10**400,
                "complete": False,
                "overall": {
                    "cacheable_tokens": 10**400,
                    "cache_hit_pct": float("nan"),
                    "write_amortization_ratio": float("-inf"),
                    "net_savings_usd": 10**400,
                    "net_roi_pct": float("inf"),
                    "grade": None,
                },
                "by_tool": [None, "bad", {"tool": None, "net_savings_usd": -0.0}],
                "by_model": "invalid",
            },
        ):
            out = audit_core.render_cache_efficiency_markdown(bad_rep, lang="en")  # type: ignore[arg-type]
            out.encode("cp1252")
            low = out.lower()
            self.assertNotIn("nan", low)
            self.assertNotIn("inf", low)

        # 20KB & 50KB ReDoS guard (< 0.5s)
        for label, payload in (
            ("20k_spaces", "/Users/" + "a " * 10000),
            ("20k_open_parens", "C:\\" + "(" * 20000),
            ("50k_long_word_dot", "C:\\" + "a" * 50000 + ".txt"),
            ("50k_dots", "C:\\" + "a.b.c " * 8000),
            ("50k_csi", "\x1b[" + "38;5;" * 10000),
            ("50k_osc", "\x1b]0;" + "x" * 50000),
            ("50k_url", "https://example.com/" + "a/" * 25000),
            ("50k_dotted_js_spaces", "/Users/" + "a.js " * 8000 + "b"),
            ("50k_dotted_win_spaces", "C:\\Users\\" + "Node.js " * 5000 + "secret.json"),
        ):
            r_redos = {
                "total_records": 1,
                "complete": True,
                "overall": rep["overall"],
                "by_tool": [{"tool": payload, "cache_hit_pct": 80.0, "grade": "excellent"}],
                "by_model": [],
            }
            t0 = time.perf_counter()
            audit_core.render_cache_efficiency_markdown(r_redos, lang="en")
            dt = time.perf_counter() - t0
            self.assertLess(dt, 0.5, f"ReDoS budget exceeded for {label}: {dt:.3f}s")

    def test_r166_dotted_multiword_dir_path_redaction(self):
        cases = [
            (
                "open C:\\Program Files (x86)\\My.App v2\\sub dir\\my file.json done",
                "open [path] done",
            ),
            (
                "open /Users/alice smith/My (Work)/My.App v1/secret.json done",
                "open [path] done",
            ),
            (
                "open C:\\Users\\alice\\Node.js Projects\\secret.json done",
                "open [path] done",
            ),
            (
                "open /Users/alice/Node.js Projects/secret.json done",
                "open [path] done",
            ),
            (
                "open /Users/alice/Node.js Projects/id_rsa done",
                "open [path] done",
            ),
            (
                "open file:///Users/alice/My.App v1/secret.json done",
                "open [path] done",
            ),
            (
                "open file:///Users/alice/Node.js Projects/sub dir/my file.json done",
                "open [path] done",
            ),
            (
                "open \\\\server\\share\\My.App v1\\secret.json done",
                "open [path] done",
            ),
            (
                "open ~alice/My.App v1/secret.json done",
                "open [path] done",
            ),
            (
                "file:///tmp/a.log openai/gpt-5",
                "[path] openai/gpt-5",
            ),
            (
                "/Users/alice/proj openai/gpt-5",
                "[path] openai/gpt-5",
            ),
            (
                "/Users/alice/a.log and/or foo",
                "[path] and/or foo",
            ),
            (
                "/Users/alice/a.log https://example.com/a/b 2026/12/29",
                "[path] https://example.com/a/b 2026/12/29",
            ),
            (
                "(/Users/alice/My.App v1/secret.json)",
                "([path])",
            ),
        ]
        for raw, expected in cases:
            with self.subTest(raw=raw):
                self.assertEqual(expected, audit_core._redact_embedded_paths(raw))

        # End-to-end markdown table verification
        rep = {
            "total_records": 2,
            "complete": False,
            "overall": {
                "cacheable_tokens": 100,
                "cache_read_tokens": 50,
                "cache_write_tokens": 0,
                "cache_hit_pct": 50.0,
                "grade": "good",
            },
            "by_tool": [
                {
                    "tool": "C:\\Program Files (x86)\\My.App v2\\sub dir\\my file.json",
                    "cache_hit_pct": 50.0,
                    "grade": "good",
                },
                {
                    "tool": "/Users/alice smith/My (Work)/My.App v1/secret.json",
                    "cache_hit_pct": 50.0,
                    "grade": "good",
                },
                {
                    "tool": "C:\\Users\\alice\\Node.js Projects\\secret.json",
                    "cache_hit_pct": 50.0,
                    "grade": "good",
                },
            ],
            "by_model": [],
        }
        md = audit_core.render_cache_efficiency_markdown(rep, lang="en")
        md.encode("cp1252")
        for leaked in ("v2", "v1", "sub dir", "my file.json", "secret.json", "Projects", "My.App", "Node.js"):
            self.assertNotIn(leaked, md)
        self.assertIn("| [path] | 50.0% | - | unpriced | GOOD |", md)


class DigestPeriodCompareTests(unittest.TestCase):
    """Tests for digest.compare_digests and render_digest_comparison_markdown."""

    @staticmethod
    def _build_period(
        *,
        since="2026-12-15",
        until="2026-12-21",
        days=7,
        total_tokens=1_000,
        total_cost=10.0,
        unpriced_tokens=0,
        tools=None,
        models=None,
        projects=None,
        anonymized=False,
    ):
        return {
            "since": since,
            "until": until,
            "days": days,
            "total_tokens": total_tokens,
            "total_cost": total_cost,
            "unpriced_tokens": unpriced_tokens,
            "tools": tools if tools is not None else [],
            "models": models if models is not None else [],
            "projects": projects if projects is not None else [],
            "anonymized": anonymized,
        }

    @staticmethod
    def _md_cols(line):
        escaped = False
        cols = 0
        for ch in line:
            if escaped:
                escaped = False
                continue
            if ch == "\\":
                escaped = True
            elif ch == "|":
                cols += 1
        return cols

    def _assert_constant_columns(self, md, expected_cols=7):
        for line in md.splitlines():
            if line.startswith("|"):
                self.assertEqual(expected_cols, self._md_cols(line), line)

    def _assert_no_negative_zero(self, text):
        self.assertIsNone(re.search(r"-0\.0+(?![0-9])", text), text)

    def test_compare_digests_exact_decimal_and_both_schemas(self):
        from tokens_cli import digest

        cur_raw = self._build_period(
            since="2026-12-15", until="2026-12-21", days=7,
            total_tokens=1_500, total_cost=0.3,
            tools=[
                {"name": "claude", "tokens": 1_000, "cost": 0.2},
                {"name": "codex", "tokens": 500, "cost": 0.1},
            ],
            models=[
                {"name": "openai/gpt-5", "tokens": 1_000, "cost": 0.2},
                {"name": "zhipu/glm-5.4", "tokens": 500, "cost": 0.1},
            ],
            projects=[
                {"label": "/opt/work/alpha", "tokens": 1_500, "cost": 0.3},
            ],
        )
        prev_raw = self._build_period(
            since="2026-12-08", until="2026-12-14", days=7,
            total_tokens=1_000, total_cost=0.1,
            tools=[
                {"name": "claude", "tokens": 800, "cost": 0.08},
                {"name": "gemini", "tokens": 200, "cost": 0.02},
            ],
            models=[
                {"name": "openai/gpt-5", "tokens": 1_000, "cost": 0.1},
            ],
            projects=[
                {"label": "/opt/work/alpha", "tokens": 1_000, "cost": 0.1},
            ],
        )
        cur_snap = copy.deepcopy(cur_raw)
        prev_snap = copy.deepcopy(prev_raw)

        cmp_res = digest.compare_digests(cur_raw, prev_raw)
        self.assertEqual(cur_snap, cur_raw)
        self.assertEqual(prev_snap, prev_raw)
        self.assertEqual("tokens.digest_compare.v1", digest.DIGEST_COMPARE_SCHEMA)
        self.assertEqual(digest.DIGEST_COMPARE_SCHEMA, cmp_res["schema"])
        self.assertEqual("ok", cmp_res["status"])
        self.assertFalse(cmp_res["pricing_partial"])
        self.assertEqual(
            {"tokens", "cost_usd", "unpriced_tokens", "complete", "period_days"},
            set(cmp_res["current"].keys()),
        )
        self.assertEqual(set(cmp_res["current"].keys()), set(cmp_res["previous"].keys()))
        self.assertEqual(
            {"tokens", "tokens_pct", "cost_usd", "cost_pct"},
            set(cmp_res["delta"].keys()),
        )
        # Exact Decimal: 0.3 - 0.1 == 0.2 (not 0.19999999999999998)
        self.assertEqual(0.2, cmp_res["delta"]["cost_usd"])
        self.assertEqual(200.0, cmp_res["delta"]["cost_pct"])
        self.assertEqual(500, cmp_res["delta"]["tokens"])
        self.assertEqual(50.0, cmp_res["delta"]["tokens_pct"])

        tool_by_name = {row["name"]: row for row in cmp_res["by_tool"]}
        self.assertEqual("up", tool_by_name["claude"]["status"])
        self.assertEqual("new", tool_by_name["codex"]["status"])
        self.assertEqual("dropped", tool_by_name["gemini"]["status"])
        self.assertEqual("alpha", cmp_res["by_project"][0]["name"])
        # Sorted by (-abs(delta_cost_usd or 0), -abs(delta_tokens), name)
        self.assertEqual(
            ["claude", "codex", "gemini"],
            [row["name"] for row in cmp_res["by_tool"]],
        )

        # Strict JSON with zero -0.0
        serialized = json.dumps(cmp_res, allow_nan=False)
        self._assert_no_negative_zero(serialized)

        # Mixed schema: render_json_payload + build_data
        cur_json = digest.render_json_payload(cur_raw)
        mixed = digest.compare_digests(cur_json, prev_raw)
        self.assertEqual("ok", mixed["status"])
        self.assertEqual(0.2, mixed["delta"]["cost_usd"])
        self.assertEqual(200.0, mixed["delta"]["cost_pct"])
        self.assertEqual({"openai/gpt-5", "zhipu/glm-5.4"}, {r["name"] for r in mixed["by_model"]})

    def test_compare_digests_flat_zero_unpriced_and_partial(self):
        from tokens_cli import digest

        # Both empty -> no_data
        empty_cmp = digest.compare_digests({}, None)
        self.assertEqual("no_data", empty_cmp["status"])
        self.assertIsNone(empty_cmp["delta"]["tokens_pct"])
        self.assertIsNone(empty_cmp["delta"]["cost_usd"])
        self.assertIsNone(empty_cmp["delta"]["cost_pct"])
        self._assert_no_negative_zero(json.dumps(empty_cmp, allow_nan=False))

        # Previous zero tokens/cost -> pct is None
        cur_new = self._build_period(total_tokens=200, total_cost=4.0)
        prev_zero = self._build_period(total_tokens=0, total_cost=-0.0)
        new_cmp = digest.compare_digests(cur_new, prev_zero)
        self.assertEqual("ok", new_cmp["status"])
        self.assertIsNone(new_cmp["delta"]["tokens_pct"])
        self.assertIsNone(new_cmp["delta"]["cost_pct"])
        self.assertEqual(4.0, new_cmp["delta"]["cost_usd"])
        self._assert_no_negative_zero(json.dumps(new_cmp, allow_nan=False))

        # Flat row & down row
        cur_fd = self._build_period(
            total_tokens=300, total_cost=3.0,
            tools=[
                {"name": "same", "tokens": 100, "cost": 1.0},
                {"name": "less", "tokens": 200, "cost": 2.0},
            ],
        )
        prev_fd = self._build_period(
            total_tokens=400, total_cost=5.0,
            tools=[
                {"name": "same", "tokens": 100, "cost": 1.0},
                {"name": "less", "tokens": 300, "cost": 4.0},
            ],
        )
        fd_cmp = digest.compare_digests(cur_fd, prev_fd)
        st = {r["name"]: r["status"] for r in fd_cmp["by_tool"]}
        self.assertEqual({"same": "flat", "less": "down"}, st)
        self.assertEqual(-2.0, fd_cmp["delta"]["cost_usd"])
        self.assertEqual(-40.0, fd_cmp["delta"]["cost_pct"])

        # Unpriced-only period -> cost_usd None, pricing_partial True
        unpriced = self._build_period(
            total_tokens=500, total_cost=0.0, unpriced_tokens=500,
            models=[{"name": "unknown/model", "tokens": 500, "cost": 0.0}],
        )
        u_cmp = digest.compare_digests(unpriced, prev_fd)
        self.assertTrue(u_cmp["pricing_partial"])
        self.assertIsNone(u_cmp["current"]["cost_usd"])
        self.assertFalse(u_cmp["current"]["complete"])
        self.assertIsNone(u_cmp["delta"]["cost_usd"])
        self.assertIsNone(u_cmp["delta"]["cost_pct"])
        self.assertIsNone(u_cmp["by_model"][0]["current_cost_usd"])

        # Partial pricing period -> honest pricing_partial True
        partial = self._build_period(total_tokens=1_000, total_cost=5.0, unpriced_tokens=200)
        p_cmp = digest.compare_digests(partial, prev_fd)
        self.assertTrue(p_cmp["pricing_partial"])
        self.assertFalse(p_cmp["current"]["complete"])
        self.assertEqual(0.0, p_cmp["delta"]["cost_usd"])
        self.assertEqual(0.0, p_cmp["delta"]["cost_pct"])

    def test_compare_digests_privacy_aliases_and_no_mutation(self):
        from tokens_cli import digest

        cur = self._build_period(
            tools=[{"name": "claude", "tokens": 100, "cost": 2.0}],
            models=[{"name": "openai/gpt-5", "tokens": 100, "cost": 2.0}],
            projects=[
                {"label": "/opt/secret-alpha/repo-one", "tokens": 60, "cost": 1.2},
                {"label": "/opt/secret-beta/repo-two", "tokens": 40, "cost": 0.8},
            ],
        )
        prev = self._build_period(
            tools=[{"name": "claude", "tokens": 80, "cost": 1.0}],
            models=[{"name": "openai/gpt-5", "tokens": 80, "cost": 1.0}],
            projects=[
                {"label": "/opt/secret-alpha/repo-one", "tokens": 80, "cost": 1.0},
            ],
        )
        aliases = {"/opt/secret-alpha/repo-one": "Core API"}
        aliases_snap = copy.deepcopy(aliases)

        res = digest.compare_digests(cur, prev, aliases=aliases)
        self.assertEqual(aliases_snap, aliases)
        self.assertTrue(res["anonymized"])
        proj_names = {r["name"] for r in res["by_project"]}
        self.assertIn("Core API", proj_names)
        self.assertIn("Project-1", proj_names)
        dump = json.dumps(res, allow_nan=False)
        for leaked in ("secret-alpha", "secret-beta", "repo-one", "repo-two"):
            self.assertNotIn(leaked, dump)

        # Full anonymize shares consistent IDs across both periods
        anon = digest.compare_digests(cur, prev, anonymize=True)
        self.assertEqual(2, len(anon["by_project"]))
        self.assertEqual(1, len(anon["by_tool"]))
        self.assertEqual("Tool-1", anon["by_tool"][0]["name"])
        self.assertEqual("Model-1", anon["by_model"][0]["name"])
        anon_dump = json.dumps(anon, allow_nan=False)
        for leaked in ("claude", "openai/gpt-5", "repo-one", "repo-two", "secret"):
            self.assertNotIn(leaked, anon_dump)

    def test_render_comparison_markdown_bilingual_and_max_rows(self):
        from tokens_cli import digest

        tools = [
            {"name": f"tool-{i}", "tokens": (i + 1) * 100, "cost": float(i + 1)}
            for i in range(12)
        ]
        cur = self._build_period(
            since="2026-12-15", until="2026-12-21",
            total_tokens=7_800, total_cost=78.0, unpriced_tokens=100,
            tools=tools,
        )
        prev = self._build_period(
            since="2026-12-08", until="2026-12-14",
            total_tokens=3_900, total_cost=39.0,
            tools=tools[:6],
        )
        cmp_res = digest.compare_digests(cur, prev)

        en = digest.render_digest_comparison_markdown(cmp_res, lang="en", max_rows=3)
        en.encode("ascii")
        en.encode("cp1252")
        for forbidden in ("\u2013", "\u2014", "\u2192"):
            self.assertNotIn(forbidden, en)
        self.assertIn("->", en)
        self.assertIn("+9 more", en)
        self.assertIn("Partial pricing", en)
        self.assertNotIn("**By Model**", en)
        self.assertNotIn("**By Project**", en)
        self._assert_constant_columns(en)

        zh = digest.render_digest_comparison_markdown(cmp_res, lang="zh-CN", max_rows=3)
        zh.encode("utf-8")
        self.assertIn("\u2192", zh)
        self.assertIn("另有 9 项", zh)
        self.assertIn("部分定价提示", zh)
        self.assertNotIn("**按模型**", zh)
        self._assert_constant_columns(zh)

        # Clamping max_rows: 0 / -5 -> 1, 500 -> 100, bool -> 8
        self.assertIn("+11 more", digest.render_digest_comparison_markdown(cmp_res, max_rows=0))
        self.assertIn("+11 more", digest.render_digest_comparison_markdown(cmp_res, max_rows=-5))
        self.assertIn("+4 more", digest.render_digest_comparison_markdown(cmp_res, max_rows=True))
        many = dict(cmp_res, by_tool=[
            {"name": f"t{i}", "current_tokens": 1, "previous_tokens": 0, "delta_tokens": 1,
             "delta_tokens_pct": None, "current_cost_usd": 1.0, "previous_cost_usd": 0.0,
             "delta_cost_usd": 1.0, "status": "new"}
            for i in range(120)
        ])
        self.assertIn("+20 more", digest.render_digest_comparison_markdown(many, max_rows=500))

        # Empty state
        empty_en = digest.render_digest_comparison_markdown(digest.compare_digests({}, {}), lang="en")
        empty_zh = digest.render_digest_comparison_markdown(digest.compare_digests({}, {}), lang="zh")
        empty_en.encode("ascii")
        self.assertIn("No usage data to compare.", empty_en)
        self.assertIn("暂无可对比的用量数据。", empty_zh)

    def test_render_comparison_markdown_red_team_sanitization_and_redos(self):
        import time
        from tokens_cli import digest

        hostile_rows = [
            "x\x1b[31mred\x1b[0m\x1b]0;OSC_UNTERM",
            "x\x1bPDCS_UNTERM",
            "x\x1b_APC_UNTERM",
            "x\x1b^PM_UNTERM",
            "x\x1bXSOS_UNTERM",
            "x\x9b31m\x9d0;T8\x9c\x90D8\x9c\x98S8\x9c\x9eP8\x9c\x9fA8\x9cy",
            "x\x1b(By\x1b(\u202e\u200b\u2066\ufeff\u00ad\U000e0041z",
            "evil\\|col\n|row|\u2028\u2029`code`",
            "C:\\Program Files (x86)\\My.App v2\\sub dir\\my file.json",
            "C:\\Users\\alice\\Node.js Projects\\secret.json",
            "C:\\Users\\alice\\Node.js projects\\secret.json",
            "/Users/alice smith/My (Work)/My.App v1/secret.json",
            "/Users/alice/notes with spaces.md",
            "/tmp/foo bar baz.txt",
            "file:///tmp/secret.log",
            "\\\\server\\share\\conf.ini",
            "~bob/my docs/secret.key",
        ]
        kept_rows = [
            "https://example.com/a/b",
            "openai/gpt-5",
            "zhipu/glm-5.4",
            "2026/12/29",
            "and/or",
        ]
        cmp_data = {
            "schema": digest.DIGEST_COMPARE_SCHEMA,
            "status": "ok",
            "pricing_partial": False,
            "current": {"tokens": 100, "cost_usd": 1.0, "unpriced_tokens": 0, "complete": True},
            "previous": {"tokens": 50, "cost_usd": 0.5, "unpriced_tokens": 0, "complete": True},
            "delta": {"tokens": 50, "tokens_pct": 100.0, "cost_usd": 0.5, "cost_pct": 100.0},
            "by_tool": [
                {
                    "name": name,
                    "current_tokens": 10,
                    "previous_tokens": 5,
                    "delta_tokens": 5,
                    "delta_tokens_pct": 100.0,
                    "current_cost_usd": 0.1,
                    "previous_cost_usd": 0.05,
                    "delta_cost_usd": 0.05,
                    "status": "up",
                }
                for name in hostile_rows + kept_rows
            ],
            "by_model": [],
            "by_project": [],
        }
        snapshot = copy.deepcopy(cmp_data)
        md = digest.render_digest_comparison_markdown(cmp_data, lang="en", max_rows=50)
        self.assertEqual(snapshot, cmp_data)
        md.encode("ascii")
        md.encode("cp1252")
        self._assert_constant_columns(md)

        for canary in (
            "OSC_UNTERM", "DCS_UNTERM", "APC_UNTERM", "PM_UNTERM", "SOS_UNTERM",
            "T8", "D8", "S8", "P8", "A8", "(B", "\u202e", "\u200b", "\U000e0041",
            "Program Files", "x86", "My.App", "v2", "Node.js", "Projects", "projects",
            "alice", "smith", "Work", "notes with spaces", "foo bar baz", "secret.json",
            "secret.log", "conf.ini", "secret.key", "server",
        ):
            self.assertNotIn(canary, md, canary)
        self.assertIn("evil\\\\\\|col \\|row\\| \\`code\\`", md)
        for kept in kept_rows:
            self.assertIn(f"| {kept} |", md, kept)

        # Malformed / huge / NaN / Inf / -0.0 degradation
        class Boom:
            def __str__(self):
                raise RuntimeError("boom")

        for bad in (None, "str", 123, [], {}, 10 ** 5000):
            self.assertIsInstance(digest.compare_digests(bad, bad), dict)
            self.assertIsInstance(digest.render_digest_comparison_markdown(bad), str)
        weird = {
            "status": "ok",
            "current": {"tokens": 10 ** 5000, "cost_usd": float("nan"), "unpriced_tokens": -5},
            "previous": {"tokens": True, "cost_usd": float("inf")},
            "delta": {"tokens": float("-inf"), "tokens_pct": -0.0, "cost_usd": -0.0, "cost_pct": 10 ** 5000},
            "by_tool": [{"name": Boom(), "delta_cost_usd": float("nan"), "status": "\x1b[31mup"}],
        }
        w_md = digest.render_digest_comparison_markdown(weird, lang="en")
        w_md.encode("cp1252")
        self.assertNotIn("nan", w_md.lower())
        self.assertNotIn("inf", w_md.lower())
        self._assert_no_negative_zero(w_md)
        self._assert_constant_columns(w_md)

        # 50KB ReDoS budget < 0.5s
        for pat in ("/a b ", "C:\\a b\\", "\x1b]", "\x9d", "\\|", "/Users/a b/My.App v1/"):
            big = (pat * (50_000 // len(pat) + 1))[:50_000]
            payload = {
                "status": "ok",
                "current": {"tokens": 10, "cost_usd": 1.0},
                "previous": {"tokens": 5, "cost_usd": 0.5},
                "delta": {"tokens": 5, "tokens_pct": 100.0, "cost_usd": 0.5, "cost_pct": 100.0},
                "by_tool": [{"name": big, "current_tokens": 10, "previous_tokens": 5, "delta_tokens": 5,
                             "delta_cost_usd": 0.5, "status": "up"}],
            }
            start = time.perf_counter()
            out = digest.render_digest_comparison_markdown(payload, lang="en")
            elapsed = time.perf_counter() - start
            self.assertLess(elapsed, 0.5, f"{pat!r}: {elapsed:.3f}s")
            self._assert_constant_columns(out)

    def test_compare_digests_cold_imports_and_no_host_path_literals(self):
        import os
        from pathlib import Path
        import subprocess
        import sys
        import tempfile

        repo_root = Path(__file__).resolve().parents[1]
        src_dir = repo_root / "src"
        digest_src = (src_dir / "tokens_cli" / "digest.py").read_text(encoding="utf-8")
        self.assertIsNone(
            re.search(
                r"(/Users/[A-Za-z0-9_.-]+|/home/[A-Za-z0-9_.-]+|[Cc]:\\Users\\[A-Za-z0-9_.-]+)",
                digest_src,
            ),
            "digest.py must not contain hardcoded host user paths",
        )

        heavy = [
            "urllib", "http", "plistlib", "sqlite3", "csv", "statistics", "tempfile",
            "shutil", "subprocess", "platform", "email", "ssl", "socket", "unicodedata",
            "json", "logging", "hashlib", "difflib", "calendar", "textwrap",
        ]
        probe = (
            "import importlib, json, sys\n"
            "importlib.import_module('tokens_cli.config')\n"
            "before = set(sys.modules)\n"
            "digest = importlib.import_module('tokens_cli.digest')\n"
            "cmp = digest.compare_digests(\n"
            "    {'total_tokens': 10, 'total_cost': 0.3, 'tools': [{'name': 'claude', 'tokens': 10, 'cost': 0.3}]},\n"
            "    {'total_tokens': 5, 'total_cost': 0.1, 'tools': [{'name': 'claude', 'tokens': 5, 'cost': 0.1}]},\n"
            ")\n"
            "digest.render_digest_comparison_markdown(cmp, lang='en')\n"
            "digest.render_digest_comparison_markdown(cmp, lang='zh-CN')\n"
            "forbidden = sys.argv[1:]\n"
            "print(json.dumps(sorted(m for m in forbidden if m in sys.modules and m not in before)))\n"
        )
        with tempfile.TemporaryDirectory(prefix="tokens-digest-cmp-") as tmp:
            home = os.path.join(tmp, "home")
            os.makedirs(home)
            env = {
                "HOME": home, "USERPROFILE": home, "PYTHONPATH": str(src_dir),
                "TZ": "UTC", "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8",
                "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            }
            for hint in ("SystemRoot", "SYSTEMROOT", "PATHEXT"):
                if hint in os.environ:
                    env[hint] = os.environ[hint]
            proc = subprocess.run(
                [sys.executable, "-c", probe, *heavy],
                cwd=tmp, env=env, capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(0, proc.returncode, proc.stderr[-800:])
            self.assertEqual([], json.loads(proc.stdout))


class AuditCacheRoiCliTests(unittest.TestCase):
    """First-class CLI tests for `tokens audit --cache-roi`."""

    def test_demo_json_markdown_and_terminal_outputs(self) -> None:
        with mock.patch(
            "tokens_cli.readers.read_all",
            side_effect=AssertionError("readers.read_all must not be called in --demo mode"),
        ):
            rc_j, out_j, err_j = _run_cli_capture(
                ["audit", "--cache-roi", "--demo", "--period", "week", "--json"],
            )
            self.assertEqual(0, rc_j)
            self.assertEqual("", err_j)
            payload = json.loads(out_j)
            self.assertEqual("tokens.cache_efficiency.v1", payload["schema"])
            # Strict allow_nan=False roundtrip.
            json.dumps(payload, allow_nan=False)
            self.assertGreater(payload["total_records"], 0)
            self.assertGreater(len(payload["by_tool"]), 1)
            self.assertGreater(len(payload["by_model"]), 1)

            rc_md_en, out_md_en, err_md_en = _run_cli_capture(
                ["audit", "--cache-roi", "--demo", "--markdown", "--lang", "en"],
            )
            self.assertEqual(0, rc_md_en)
            self.assertEqual("", err_md_en)
            self.assertIn("### Prompt Cache ROI Scorecard", out_md_en)
            out_md_en.encode("ascii", errors="strict")
            out_md_en.encode("cp1252", errors="strict")

            rc_md_zh, out_md_zh, err_md_zh = _run_cli_capture(
                ["audit", "--cache-roi", "--demo", "--markdown", "--lang", "zh"],
            )
            self.assertEqual(0, rc_md_zh)
            self.assertEqual("", err_md_zh)
            self.assertIn("### 提示词缓存 ROI 评分卡", out_md_zh)

            rc_t_en, out_t_en, err_t_en = _run_cli_capture(
                ["audit", "--cache-roi", "--demo", "--lang", "en"],
            )
            self.assertEqual(0, rc_t_en)
            self.assertEqual("", err_t_en)
            self.assertIn("Prompt Cache ROI Scorecard", out_t_en)
            self.assertIn("Demo - synthetic data", out_t_en)
            out_t_en.encode("ascii", errors="strict")
            out_t_en.encode("cp1252", errors="strict")

            rc_t_zh, out_t_zh, err_t_zh = _run_cli_capture(
                ["audit", "--cache-roi", "--demo", "--lang", "zh"],
            )
            self.assertEqual(0, rc_t_zh)
            self.assertEqual("", err_t_zh)
            self.assertIn("提示词缓存 ROI 评分卡", out_t_zh)
            self.assertIn("演示", out_t_zh)

    def test_source_filter_timezone_boundary_anonymize_and_unpriced(self) -> None:
        boundary_rec = _make_record(
            ts="2026-12-22T22:30:00Z",
            day="2026-12-22",
            source="claude",
            model="claude-sonnet-5",
            inp=100_000,
            out=10_000,
            cache_read=200_000,
            cache_write=20_000,
        )
        unpriced_rec = _make_record(
            ts="2026-12-23T10:00:00Z",
            day="2026-12-23",
            source="gemini",
            model="secret-unpriced-omega-7",
            inp=50_000,
            out=5_000,
            cache_read=10_000,
            cwd="/Users/private-dev/hidden-repo",
        )
        batch = [boundary_rec, unpriced_rec]

        rc_utc, out_utc, _ = _run_cli_capture(
            ["audit", "--cache-roi", "--period", "day", "--timezone", "UTC", "--source", "claude", "--json"],
            records_loader=lambda: list(batch),
        )
        self.assertEqual(0, rc_utc)
        self.assertEqual(0, json.loads(out_utc)["total_records"])

        rc_sh, out_sh, _ = _run_cli_capture(
            ["audit", "--cache-roi", "--period", "day", "--timezone", "Asia/Shanghai", "--source", "claude", "--json"],
            records_loader=lambda: list(batch),
        )
        self.assertEqual(0, rc_sh)
        self.assertEqual(1, json.loads(out_sh)["total_records"])

        # Unpriced model honesty + no host path leak.
        rc_u, out_u, _ = _run_cli_capture(
            ["audit", "--cache-roi", "--period", "week", "--source", "gemini", "--json"],
            records_loader=lambda: list(batch),
        )
        self.assertEqual(0, rc_u)
        u_payload = json.loads(out_u)
        self.assertFalse(u_payload["complete"])
        self.assertEqual(1, u_payload["unpriced_records"])
        self.assertIsNone(u_payload["overall"]["net_savings_usd"])
        self.assertNotIn("hidden-repo", out_u)
        self.assertNotIn("private-dev", out_u)

        # Anonymize hides model/tool names.
        rc_a, out_a, _ = _run_cli_capture(
            ["audit", "--cache-roi", "--period", "week", "--anonymize", "--json"],
            records_loader=lambda: list(batch),
        )
        self.assertEqual(0, rc_a)
        self.assertNotIn("secret-unpriced-omega-7", out_a)
        self.assertNotIn("claude-sonnet-5", out_a)
        self.assertNotIn("gemini", out_a)
        self.assertNotIn("claude", out_a)

        # --no-cache accepted on --cache-roi.
        with mock.patch("tokens_cli.readers.read_all", return_value=[]) as mock_read:
            rc_nc, out_nc, _ = _run_cli_capture(
                ["audit", "--cache-roi", "--no-cache", "--json"],
                records_loader=None,
            )
            self.assertEqual(0, rc_nc)
            self.assertEqual("tokens.cache_efficiency.v1", json.loads(out_nc)["schema"])
            mock_read.assert_called_once()
            self.assertIs(False, mock_read.call_args.kwargs.get("use_cache"))

    def test_conflict_flags_and_cp1252_stream_safety(self) -> None:
        cases = (
            (["audit", "--cache-roi", "--json", "--markdown"], "--json and --markdown"),
            (["audit", "--cache-roi", "--json", "--markdown", "--lang", "zh"], "不能同时使用"),
            (["audit", "--markdown"], "--markdown requires --cache-roi"),
            (["audit", "--markdown", "--lang", "zh"], "--cache-roi"),
        )
        for argv, needle in cases:
            with self.subTest(argv=argv):
                rc, out, err = _run_cli_capture(argv, records_loader=lambda: [])
                self.assertEqual(2, rc)
                self.assertEqual("", out)
                self.assertEqual(1, len(err.splitlines()), f"expected single line: {err!r}")
                self.assertIn(needle, err)

        raw_out = io.BytesIO()
        raw_err = io.BytesIO()
        out_cp = io.TextIOWrapper(raw_out, encoding="cp1252", errors="strict")
        err_cp = io.TextIOWrapper(raw_err, encoding="cp1252", errors="strict")
        with contextlib.redirect_stdout(out_cp), contextlib.redirect_stderr(err_cp):
            rc_t = audit_cli.run_cli(["audit", "--cache-roi", "--demo", "--lang", "zh"], today=ANCHOR_TODAY)
            rc_m = audit_cli.run_cli(["audit", "--cache-roi", "--demo", "--markdown", "--lang", "zh"], today=ANCHOR_TODAY)
        out_cp.flush()
        err_cp.flush()
        self.assertEqual(0, rc_t)
        self.assertEqual(0, rc_m)
        self.assertTrue(raw_out.getvalue().decode("cp1252").strip())

    def test_demo_source_all_nine_sources_for_audit_and_cache_roi(self) -> None:
        from tokens_cli import sources as source_registry

        with mock.patch(
            "tokens_cli.readers.read_all",
            side_effect=AssertionError("readers.read_all must not be called in --demo mode"),
        ):
            for src in source_registry.NAMES:
                for tz_name in ("UTC", "Asia/Shanghai"):
                    with self.subTest(mode="audit", source=src, tz=tz_name):
                        rc1, out1, err1 = _run_cli_capture(
                            ["audit", "--demo", "--source", src, "--period", "day", "--timezone", tz_name, "--json"],
                        )
                        rc2, out2, err2 = _run_cli_capture(
                            ["audit", "--demo", "--source", src, "--period", "day", "--timezone", tz_name, "--json"],
                        )
                        self.assertEqual((0, 0), (rc1, rc2), err1 + err2)
                        self.assertEqual(out1, out2)
                        payload = json.loads(out1)
                        self.assertTrue(payload["demo"])
                        self.assertFalse(payload["partial"])
                        self.assertGreater(payload["metrics"]["requests"]["current"], 0)
                        self.assertGreater(payload["metrics"]["requests"]["previous"], 0)
                        self.assertGreater(
                            payload["metrics"]["cost_usd"]["current"],
                            payload["metrics"]["cost_usd"]["previous"],
                        )
                        self.assertGreater(payload["metrics"]["cost_usd"]["previous"], 0)
                        codes = _finding_codes(payload)
                        self.assertNotIn("insufficient_data", codes)
                        self.assertNotIn("unpriced", codes)

                    with self.subTest(mode="cache-roi", source=src, tz=tz_name):
                        rc_r, out_r, err_r = _run_cli_capture(
                            ["audit", "--cache-roi", "--demo", "--source", src, "--period", "day", "--timezone", tz_name, "--json"],
                        )
                        self.assertEqual(0, rc_r, err_r)
                        roi = json.loads(out_r)
                        self.assertEqual("tokens.cache_efficiency.v1", roi["schema"])
                        self.assertGreater(roi["total_records"], 0)
                        self.assertTrue(roi["complete"])
                        self.assertEqual(0, roi["unpriced_records"])
                        self.assertIsNotNone(roi["overall"]["net_savings_usd"])
                        self.assertEqual([src], [row["tool"] for row in roi["by_tool"]])

            # Period=month (60-day dual window) & period=week regression for ccr and extended sources.
            for period in ("week", "month"):
                for src in ("ccr", "antigravity", "cline", "pi", "qwen"):
                    with self.subTest(mode="audit-period", period=period, source=src):
                        rc_p, out_p, err_p = _run_cli_capture(
                            ["audit", "--demo", "--source", src, "--period", period, "--timezone", "UTC", "--json"],
                        )
                        self.assertEqual(0, rc_p, err_p)
                        p_data = json.loads(out_p)
                        self.assertEqual(period, p_data["period"])
                        self.assertTrue(p_data["demo"])
                        self.assertFalse(p_data["partial"])
                        self.assertGreater(p_data["metrics"]["requests"]["current"], 0)
                        self.assertGreater(p_data["metrics"]["requests"]["previous"], 0)
                        self.assertGreater(
                            p_data["metrics"]["cost_usd"]["current"],
                            p_data["metrics"]["cost_usd"]["previous"],
                        )
                        self.assertGreater(p_data["metrics"]["cost_usd"]["previous"], 0)
                        p_codes = _finding_codes(p_data)
                        self.assertNotIn("insufficient_data", p_codes)
                        self.assertNotIn("unpriced", p_codes)

                    with self.subTest(mode="cache-roi-period", period=period, source=src):
                        rc_rp, out_rp, err_rp = _run_cli_capture(
                            ["audit", "--cache-roi", "--demo", "--source", src, "--period", period, "--timezone", "UTC", "--json"],
                        )
                        self.assertEqual(0, rc_rp, err_rp)
                        rp_data = json.loads(out_rp)
                        self.assertGreater(rp_data["total_records"], 0)
                        self.assertTrue(rp_data["complete"])
                        self.assertEqual(0, rp_data["unpriced_records"])
                        self.assertEqual([src], [row["tool"] for row in rp_data["by_tool"]])

            # Anonymize hides ccr and its models in both audit and cache-roi modes.
            rc_a, out_a, err_a = _run_cli_capture(
                ["audit", "--demo", "--source", "ccr", "--anonymize", "--timezone", "UTC", "--json"],
            )
            self.assertEqual(0, rc_a, err_a)
            self.assertNotIn("ccr", out_a)
            self.assertNotIn("glm-5.4", out_a)

            rc_ra, out_ra, err_ra = _run_cli_capture(
                ["audit", "--cache-roi", "--demo", "--source", "ccr", "--anonymize", "--timezone", "UTC", "--json"],
            )
            self.assertEqual(0, rc_ra, err_ra)
            self.assertNotIn("ccr", out_ra)
            self.assertNotIn("glm-5.4", out_ra)

    def test_extract_priced_record_and_cache_efficiency_unified_record_rates(self):
        import tempfile
        from decimal import Decimal
        from tokens_cli import config, outcomes, pricing_catalog

        with tempfile.TemporaryDirectory() as tmp:
            orig_cache_dir = config.CACHE_DIR
            config.CACHE_DIR = tmp
            outcomes._reference_rates._catalog_sig = None
            outcomes._reference_rates._cache = None
            outcomes._reference_rates._gemini_alias_keys = frozenset()
            try:
                pricing_catalog.save_catalog({
                    "schema": 1,
                    "updated_at": "2026-12-26T00:00:00Z",
                    "sources": ["litellm", "openrouter"],
                    "prices": {
                        "gpt-bare-only": {
                            "vendor": "openai",
                            "rates": ["2", "8", "0.2", "", ""],
                            "catalog": "litellm",
                            "catalog_label": "LiteLLM",
                            "date": "2026-12-26",
                            "tier": "Catalog rate (LiteLLM)",
                        },
                        "deepseek/deepseek-v4.1-flash-free": {
                            "vendor": "deepseek",
                            "rates": ["0.5", "2", "0.05", "", ""],
                            "catalog": "openrouter",
                            "catalog_label": "OpenRouter",
                            "date": "2026-12-26",
                            "tier": "Catalog rate (OpenRouter)",
                        },
                        "gemini-4-alias": {
                            "vendor": "gemini",
                            "rates": ["1.5", "7.5", "0.15", "", "7.5"],
                            "catalog": "litellm",
                            "catalog_label": "LiteLLM",
                            "date": "2026-12-26",
                            "tier": "LiteLLM alias → gemini/gemini-base",
                        },
                    },
                }, cache_dir=tmp)
                outcomes._reference_rates._catalog_sig = None
                outcomes._reference_rates._cache = None
                rates_now = outcomes._reference_rates()

                day = "2026-12-26"
                rec_neon = {**_make_record(ts=f"{day}T10:00:00Z", day=day, source="antigravity", model="gemini-4-neon-s", inp=1_000_000, cache_read=1_000_000), "neon_reference": True}
                rec_hyd = {**_make_record(ts=f"{day}T10:01:00Z", day=day, source="antigravity", model="gemini-4-hydrogen-tiered-high", inp=1_000_000, cache_read=1_000_000), "hydrogen_reference": True}
                rec_zen = {**_make_record(ts=f"{day}T10:02:00Z", day=day, source="opencode", model="deepseek-v4.1-flash-free", inp=1_000_000, cache_read=1_000_000), "zen_free": True}
                rec_bare = _make_record(ts=f"{day}T10:03:00Z", day=day, source="codex", model="openai/gpt-bare-only", inp=1_000_000, cache_read=1_000_000)
                rec_blk = _make_record(ts=f"{day}T10:04:00Z", day=day, source="opencode", model="gemini-4-alias", inp=1_000_000, cache_read=1_000_000)

                self.assertEqual(Decimal("3.15"), audit_core._extract_priced_record(rec_neon, rates_now)[2])
                self.assertEqual(Decimal("1.575"), audit_core._extract_priced_record(rec_hyd, rates_now)[2])
                self.assertEqual(Decimal("0"), audit_core._extract_priced_record(rec_zen, rates_now)[2])
                self.assertEqual(Decimal("2.2"), audit_core._extract_priced_record(rec_bare, rates_now)[2])
                self.assertIsNone(audit_core._extract_priced_record(rec_blk, rates_now)[2])

                eff = audit_core.analyze_cache_efficiency(
                    [rec_neon, rec_hyd, rec_zen, rec_bare, rec_blk], rates_table=rates_now,
                )
                self.assertEqual(4, eff["priced_records"])
                self.assertEqual(1, eff["unpriced_records"])
                # neon $2.85 + hyd $1.425 + zen $0 + bare $1.80 = $6.075
                self.assertAlmostEqual(6.075, eff["overall"]["gross_read_savings_usd"], places=6)
                # rates_table=None must remain strictly unpriced even for zen_free/neon_reference.
                eff_none = audit_core.analyze_cache_efficiency([rec_neon, rec_zen], rates_table=None)
                self.assertEqual(0, eff_none["priced_records"])
                self.assertEqual(2, eff_none["unpriced_records"])
            finally:
                config.CACHE_DIR = orig_cache_dir
                outcomes._reference_rates._catalog_sig = None
                outcomes._reference_rates._cache = None
                outcomes._reference_rates._gemini_alias_keys = frozenset()


if __name__ == "__main__":
    unittest.main()
