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


if __name__ == "__main__":
    unittest.main()
