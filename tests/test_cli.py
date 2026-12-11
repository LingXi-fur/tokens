from tests import _hermetic  # noqa: F401
from tests import _node
import contextlib
import csv
import io
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"

import sys
sys.path.insert(0, str(SRC))

from tokens_cli import (cli, config, dashboard_payload, dashboard_wire, demo,
                        doctor, export_cli, lang as lang_module, line,
                        readers, report_html, report_term)


class CliTests(unittest.TestCase):
    def setUp(self):
        self.output = config.OUT_DIR
        self.summary = config.SESSION_SUMMARY_FILE
        self.timezone = config.TZ
        resolver = mock.patch(
            "tokens_cli.cli.source_registry.resolve",
            side_effect=lambda selected=None: (
                (list(selected), [], [], False)
                if selected and "auto" not in selected
                else (["claude"], [], [], False)))
        resolver.start()
        self.addCleanup(resolver.stop)

    def tearDown(self):
        config.OUT_DIR = self.output
        config.SESSION_SUMMARY_FILE = self.summary
        config.TZ = self.timezone

    def test_language_resolution_precedence_and_invalid_override(self):
        with mock.patch.dict("os.environ", {"LANG": "zh_CN.UTF-8", "TOKENS_LANG": "en"}, clear=True):
            self.assertEqual("en", lang_module.resolve_lang())
            self.assertEqual("zh", lang_module.resolve_lang("zh"))
        with mock.patch.dict("os.environ", {"LANG": "fr_FR.UTF-8"}, clear=True):
            self.assertEqual("en", lang_module.resolve_lang())
        with mock.patch.dict("os.environ", {"LC_ALL": "zh_TW.UTF-8", "LC_MESSAGES": "en_US", "LANG": "en_US"}, clear=True):
            self.assertEqual("zh", lang_module.resolve_lang())
        with mock.patch.dict("os.environ", {"LANG": "zh_CN.UTF-8", "TOKENS_LANG": "  "}, clear=True):
            self.assertEqual("zh", lang_module.resolve_lang())
            self.assertEqual("en", lang_module.resolve_lang("en"))
        with mock.patch.dict("os.environ", {"LANG": "C"}, clear=True):
            self.assertEqual("en", lang_module.resolve_lang())
        with mock.patch.dict("os.environ", {"TOKENS_LANG": "fr"}, clear=True):
            with self.assertRaises(ValueError):
                lang_module.resolve_lang()
            with self.assertRaises(SystemExit) as caught:
                cli.main(["day"])
            self.assertEqual(2, caught.exception.code)

    def test_terminal_and_static_html_use_selected_language(self):
        rows = [("2026-07-01", {"total": 1234, "calls": 2,
                                  "by_model": [("model-a", 1234)],
                                  "by_source": [("claude", 1234)]})]
        stdout = io.StringIO()
        with mock.patch("sys.stdout", stdout):
            report_term.print_report("day", rows, "2026-07-01", "Today", lang="en")
        self.assertIn("Total tokens", stdout.getvalue())
        self.assertIn("Trend history (Date)", stdout.getvalue())
        self.assertNotIn("总 token", stdout.getvalue())
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(config, "OUT_DIR", tmp):
                path = report_html.write_report("week", rows, "2026-07-01", "This week",
                                                ["claude"], lang="en")
            html = Path(path).read_text(encoding="utf-8")
        self.assertIn("<html lang=en>", html)
        self.assertIn("Weekly total token trend", html)
        self.assertIn("Source mix this period", html)
        self.assertNotIn("本期来源分布", html)

    @mock.patch("tokens_cli.cli.readers.read_all", return_value=[{"date": "2026-07-01", "source": "claude"}])
    @mock.patch("tokens_cli.cli.aggregate.by_day", return_value=[])
    def test_language_flag_reaches_terminal_report(self, _by_day, _read_all):
        with mock.patch("tokens_cli.cli.report_term.print_report") as print_report:
            self.assertEqual(0, cli.main(["day", "--lang", "zh"]))
        self.assertEqual("zh", print_report.call_args.kwargs["lang"])
        self.assertEqual("今天", print_report.call_args.args[3])

    @mock.patch("tokens_cli.cli.readers.read_all", return_value=[{"date": "2026-07-01"}])
    @mock.patch("tokens_cli.cli.report_dashboard.write_dashboard", return_value="/tmp/dashboard-anonymized.html")
    def test_dashboard_anonymize_is_forwarded(self, write_dashboard, _read_all):
        result = cli.main([
            "dashboard", "--anonymize",
            "--since", "2026-07-01", "--until", "2026-07-31",
            "--source", "claude", "--source", "gemini",
        ])
        self.assertEqual(0, result)
        write_dashboard.assert_called_once_with(
            [{"date": "2026-07-01"}],
            since="2026-07-01",
            until="2026-07-31",
            sources=["claude", "gemini"],
            anonymize=True,
            collection_report={},
        )

    @mock.patch("tokens_cli.cli.readers.read_all", return_value=[{"date": "2026-07-01"}])
    @mock.patch("tokens_cli.cli.report_dashboard.open_path")
    @mock.patch("tokens_cli.cli.report_dashboard.write_dashboard", return_value="/tmp/dashboard-anonymized.html")
    def test_dashboard_flag_anonymize_opens_returned_path(self, write_dashboard, open_path, _read_all):
        result = cli.main(["--dashboard", "--anonymize", "--open"])
        self.assertEqual(0, result)
        self.assertTrue(write_dashboard.call_args.kwargs["anonymize"])
        open_path.assert_called_once_with("/tmp/dashboard-anonymized.html")

    @mock.patch("tokens_cli.cli.readers.read_all", return_value=[{"date": "2026-07-01"}])
    @mock.patch("tokens_cli.cli.report_dashboard.write_dashboard", return_value="/tmp/dashboard.html")
    def test_output_and_timezone_are_applied_before_generation(self, write_dashboard, _read_all):
        with tempfile.TemporaryDirectory() as tmp:
            result = cli.main(["dashboard", "--output", tmp, "--timezone", "UTC"])
        self.assertEqual(0, result)
        self.assertEqual(Path(tmp).resolve(), Path(config.OUT_DIR).resolve())
        self.assertEqual("UTC", config.timezone_name())
        write_dashboard.assert_called_once()

    def test_doctor_reads_only_aggregated_records_for_pricing(self):
        report = {"sources": []}
        coverage = {"days": 30, "since": "2026-11-10", "until": "2026-12-09",
                    "timezone": "UTC", "totals": {"tokens": 0}, "sources": [],
                    "unpriced_model_count": 0, "unpriced_models": []}
        with mock.patch("tokens_cli.cli.doctor.collect", return_value=report) as collect, \
                mock.patch("tokens_cli.cli.doctor.collect_pricing_coverage",
                           return_value=coverage) as collect_coverage, \
                mock.patch("tokens_cli.cli.doctor.print_report") as print_report, \
                mock.patch("tokens_cli.cli.doctor.print_pricing_coverage") as print_coverage:
            result = cli.main(["doctor"])
        self.assertEqual(0, result)
        collect.assert_called_once_with(sources=["claude"])
        collect_coverage.assert_called_once()
        print_report.assert_called_once_with(report, lang="en")
        print_coverage.assert_called_once_with(coverage, lang="en")

    def test_incomplete_collection_still_prints_the_environment_report(self):
        report = {"sources": []}
        stderr = io.StringIO()
        with mock.patch("tokens_cli.cli.doctor.collect", return_value=report), \
                mock.patch("tokens_cli.cli.doctor.collect_pricing_coverage",
                           side_effect=readers.CollectionIncompleteError("claude", "unsafe_file")), \
                mock.patch("tokens_cli.cli.doctor.print_report") as print_report, \
                mock.patch("sys.stderr", stderr):
            result = cli.main(["doctor"])
        self.assertEqual(1, result)
        print_report.assert_called_once()
        self.assertIn("pricing coverage was skipped", stderr.getvalue())

    def test_incomplete_collection_in_json_mode_keeps_the_payload(self):
        report = {"sources": []}
        stdout, stderr = io.StringIO(), io.StringIO()
        with mock.patch("tokens_cli.cli.doctor.collect", return_value=report), \
                mock.patch("tokens_cli.cli.doctor.collect_pricing_coverage",
                           side_effect=readers.CollectionIncompleteError("claude", "unsafe_file")), \
                mock.patch("sys.stdout", stdout), mock.patch("sys.stderr", stderr):
            result = cli.main(["doctor", "--json", "--source", "claude"])
        self.assertEqual(1, result)
        payload = json.loads(stdout.getvalue())
        self.assertIsNone(payload["pricing_coverage"])
        self.assertEqual("incomplete_collection", payload["pricing_coverage_error"])
        self.assertIn("pricing coverage was skipped", stderr.getvalue())

    @mock.patch("tokens_cli.cli.readers.read_all", return_value=[])
    def test_no_logs_points_to_doctor(self, _read_all):
        stderr = io.StringIO()
        with mock.patch("sys.stderr", stderr):
            result = cli.main(["day"])
        self.assertEqual(1, result)
        self.assertIn("tokens doctor", stderr.getvalue())
        self.assertIn("./run doctor", stderr.getvalue())
        self.assertIn("tokens demo --open", stderr.getvalue())
        self.assertIn("./run demo --open", stderr.getvalue())
        self.assertIn(config.CLAUDE_PROJECTS, stderr.getvalue())

    @mock.patch("tokens_cli.cli.report_dashboard.open_path")
    @mock.patch("tokens_cli.cli.report_dashboard.write_dashboard", return_value="/tmp/dashboard-demo.html")
    @mock.patch("tokens_cli.cli.readers.build_session_index")
    @mock.patch("tokens_cli.cli.readers.load_session_summaries")
    @mock.patch("tokens_cli.cli.readers.read_all")
    def test_demo_uses_synthetic_data_without_reading_local_logs(
            self, read_all, summaries, session_index, write_dashboard, open_path):
        result = cli.main(["demo", "--open", "--source", "claude"])
        self.assertEqual(0, result)
        read_all.assert_not_called()
        summaries.assert_not_called()
        session_index.assert_not_called()
        open_path.assert_called_once_with("/tmp/dashboard-demo.html")
        kwargs = write_dashboard.call_args.kwargs
        self.assertEqual("dashboard-demo.html", kwargs["filename"])
        self.assertEqual(["claude"], kwargs["sources"])
        self.assertFalse(kwargs["anonymize"])
        self.assertTrue(kwargs["session_titles"])
        self.assertTrue(kwargs["demo"])
        self.assertTrue(write_dashboard.call_args.args[0])

    @mock.patch("tokens_cli.cli.report_dashboard.write_dashboard", return_value="/tmp/dashboard-demo.html")
    @mock.patch("tokens_cli.cli.readers.read_all")
    def test_demo_output_and_timezone_are_applied_before_generation(
            self, read_all, write_dashboard):
        with tempfile.TemporaryDirectory() as tmp:
            result = cli.main(["demo", "--output", tmp, "--timezone", "UTC"])
        self.assertEqual(0, result)
        read_all.assert_not_called()
        self.assertEqual(Path(tmp).resolve(), Path(config.OUT_DIR).resolve())
        self.assertEqual("UTC", config.timezone_name())
        generated_at = write_dashboard.call_args.kwargs["generated_at"]
        self.assertIsNotNone(generated_at.tzinfo)

    @mock.patch("tokens_cli.cli.report_dashboard.open_path", return_value=False)
    def test_demo_browser_failure_does_not_fail_generation(self, _open_path):
        stderr = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp, mock.patch("sys.stderr", stderr):
            result = cli.main(["demo", "--output", tmp, "--open"])
        self.assertEqual(0, result)
        self.assertIn("Open this file", stderr.getvalue())

    def test_demo_records_are_stable_rich_and_synthetic(self):
        first = demo.build_demo(today=date(2026, 9, 24))
        second = demo.build_demo(today=date(2026, 9, 24))
        self.assertEqual(first, second)
        records = first["records"]
        self.assertGreater(len(records), 250)
        # OpenCode is now the fourth synthetic source; the other source names
        # and the demo's stable shape are unchanged.
        self.assertEqual({"claude", "gemini", "codex", "opencode", "antigravity"},
                         {row["source"] for row in records})
        self.assertGreater(len({row["model"] for row in records}), 4)
        self.assertLessEqual(len({row["model"] for row in records}), 10)
        self.assertGreater(len({row["cwd"] for row in records}), 4)
        self.assertGreater(len({row["session"] for row in records}), 10)
        self.assertTrue(all(row["cwd"].startswith("/synthetic/") for row in records))
        self.assertTrue(all(row["ts"][-6] in ("+", "-") for row in records))
        self.assertGreater(sum(row["cache_read"] for row in records), 0)

        opencode = [row for row in records if row["source"] == "opencode"]
        self.assertTrue(opencode)
        self.assertEqual({"deepseek-v4.1-flash", "kimi-k2.6"},
                         {row["model"] for row in opencode})
        for row in opencode:
            billing = row["billing"]
            self.assertFalse(billing["uncertain"])
            self.assertEqual(row["total"], sum(billing["parts"]))
            # output keeps reasoning while billing lists it as thoughts.
            self.assertGreater(billing["parts"][4], 0)
            self.assertGreater(row["output"], billing["parts"][1])

    def test_demo_command_publishes_opencode_source_coverage(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = cli.main(["demo", "--output", tmp, "--timezone", "UTC"])
            self.assertEqual(0, result)
            html = (Path(tmp) / "dashboard-demo.html").read_text(encoding="utf-8")
        self.assertIn("OpenCode", html)
        match = re.search(r"^const WIRE = (.*);$", html, re.MULTILINE)
        self.assertIsNotNone(match)
        payload = dashboard_wire.decode_payload(json.loads(match.group(1)))
        self.assertIn("opencode", payload["source"])
        self.assertIn("deepseek-v4.1-flash", payload["models"])
        self.assertIn("kimi-k2.6", payload["models"])

    @mock.patch("tokens_cli.cli.readers.read_all", return_value=[{"date": "2026-07-01"}])
    @mock.patch("tokens_cli.cli.report_dashboard.open_path", return_value=False)
    @mock.patch("tokens_cli.cli.report_dashboard.write_dashboard", return_value="/tmp/dashboard.html")
    def test_browser_failure_does_not_fail_generation(self, _write, _open, _read):
        stderr = io.StringIO()
        with mock.patch("sys.stderr", stderr):
            result = cli.main(["dashboard", "--open"])
        self.assertEqual(0, result)
        self.assertIn("Open this file", stderr.getvalue())

    @mock.patch("tokens_cli.cli.open_url", return_value=True)
    @mock.patch("tokens_cli.cli.live_dashboard.create_server")
    def test_serve_prints_auto_discovery_line(self, create_server, _open_url):
        server = mock.Mock()
        server.server_address = ("127.0.0.1", 43123)
        server.serve_forever.side_effect = KeyboardInterrupt
        create_server.return_value = server
        stdout = io.StringIO()
        with mock.patch(
                "tokens_cli.cli.source_registry.resolve",
                return_value=(["codex"], [], [], True)), \
                mock.patch(
                    "tokens_cli.cli.source_registry.format_detection",
                    return_value="Auto-detected sources: Codex"), \
                mock.patch("sys.stdout", stdout):
            result = cli.main(["serve"])
        self.assertEqual(0, result)
        self.assertIn("Auto-detected sources: Codex", stdout.getvalue())
        self.assertIn("Live Dashboard:", stdout.getvalue())

    @mock.patch("tokens_cli.cli.open_url", return_value=True)
    @mock.patch("tokens_cli.cli.live_dashboard.create_server")
    def test_live_dashboard_forwards_options_and_opens_loopback_url(self, create_server, open_url):
        server = mock.Mock()
        server.server_address = ("127.0.0.1", 43123)
        server.serve_forever.side_effect = KeyboardInterrupt
        create_server.return_value = server
        result = cli.main([
            "serve", "--port", "0", "--interval", "2", "--open",
            "--source", "claude", "--anonymize", "--since", "2026-07-01",
        ])
        self.assertEqual(0, result)
        create_server.assert_called_once_with(
            0,
            ["claude"],
            since="2026-07-01",
            until=None,
            anonymize=True,
            use_cache=True,
            interval=2.0,
        )
        open_url.assert_called_once_with("http://127.0.0.1:43123/")
        server.serve_forever.assert_called_once_with(poll_interval=0.25)
        server.server_close.assert_called_once()

    def test_live_dashboard_rejects_invalid_interval_and_port(self):
        for args in (["serve", "--interval", "0"], ["serve", "--port", "65536"]):
            with self.subTest(args=args), self.assertRaises(SystemExit) as caught:
                cli.main(args)
            self.assertEqual(2, caught.exception.code)

    def test_invalid_dates_and_timezone_are_rejected(self):
        for args in (
            ["day", "--since", "not-a-date"],
            ["day", "--since", "2026-08-02", "--until", "2026-08-01"],
            ["day", "--timezone", "Mars/Olympus"],
            ["day", "--days", "0"],
        ):
            with self.subTest(args=args), self.assertRaises(SystemExit) as caught:
                cli.main(args)
            self.assertEqual(2, caught.exception.code)

    def test_anonymize_rejects_non_dashboard_modes(self):
        with self.assertRaises(SystemExit) as caught:
            cli.main(["month", "--html", "--anonymize"])
        self.assertEqual(2, caught.exception.code)

    def test_static_html_footer_follows_enabled_sources(self):
        rows = [("2026-07-01", {
            "total": 10, "calls": 1,
            "by_model": [("deepseek-v4.1-flash", 10)],
            "by_source": [("opencode", 10)],
        })]
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(config, "OUT_DIR", tmp):
            english = Path(report_html.write_report(
                "day", rows, "2026-07-01", "Today", ["opencode"], lang="en",
            )).read_text(encoding="utf-8")
            chinese = Path(report_html.write_report(
                "day", rows, "2026-07-01", "今天", ["opencode"], lang="zh",
            )).read_text(encoding="utf-8")
            all_sources = Path(report_html.write_report(
                "day", rows, "2026-07-01", "Today",
                ["claude", "gemini", "codex", "opencode"], lang="en",
            )).read_text(encoding="utf-8")
        self.assertIn("~/.local/share/opencode", english)
        self.assertNotIn("~/.claude", english)
        self.assertIn("~/.local/share/opencode", chinese)
        for path in ("~/.claude", "~/.gemini", "~/.codex", "~/.local/share/opencode"):
            self.assertIn(path, all_sources)


class DoctorPricingCoverageTests(unittest.TestCase):
    """Synthetic coverage reports; no log files or real prices are read."""

    RATES = {
        "priced-model": [Decimal("1"), Decimal("2"), Decimal("0.1"), None, Decimal("2")],
        "priced-full": [Decimal("1"), Decimal("2"), Decimal("0.1"), Decimal("0.2"), Decimal("2")],
    }

    def record(self, model, day, total, parts=None, source="claude"):
        parts = parts if parts is not None else [total, 0, 0, 0, 0]
        return {
            "source": source, "date": day, "model": model, "total": total,
            "billing": {"v": 1, "uncertain": False, "parts": list(parts)},
        }

    def coverage(self, records, now=None, days=30):
        now = now or datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)
        with mock.patch("tokens_cli.doctor.readers.read_all", return_value=records), \
                mock.patch("tokens_cli.doctor.outcomes._reference_rates",
                           return_value=self.RATES):
            return doctor.collect_pricing_coverage(days=days, now=now, use_cache=False)

    def test_all_priced_prints_a_single_line(self):
        report = self.coverage([self.record("priced-full", "2026-12-01", 100)])
        self.assertEqual(0, report["unpriced_model_count"])
        self.assertEqual(100, report["totals"]["priced_tokens"])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            doctor.print_pricing_coverage(report, lang="en")
        lines = [line for line in out.getvalue().splitlines() if line.strip()]
        self.assertEqual(1, len(lines))
        self.assertIn("all priced", lines[0])

    def test_unknown_name_is_listed_with_its_reason(self):
        report = self.coverage([
            self.record("mystery-model", "2026-12-02", 400),
            self.record("priced-full", "2026-12-02", 100),
        ])
        self.assertEqual(1, report["unpriced_model_count"])
        row = report["unpriced_models"][0]
        self.assertEqual("mystery-model", row["model"])
        self.assertEqual(400, row["tokens"])
        self.assertEqual("unknown_model", row["reason"])
        self.assertEqual(1, row["calls"])
        self.assertEqual((0.2, 500), (round(report["totals"]["priced_ratio"], 3), report["totals"]["tokens"]))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            doctor.print_pricing_coverage(report, lang="en")
        text = out.getvalue()
        self.assertIn("name not in the price table", text)
        self.assertIn("Cost ledger", text)

    def test_missing_component_is_not_reported_as_an_unknown_name(self):
        report = self.coverage([
            self.record("priced-model", "2026-12-03", 150, [100, 0, 0, 50, 0]),
            self.record("priced-model", "2026-12-03", 100, [100, 0, 0, 0, 0]),
        ])
        self.assertEqual(1, report["unpriced_model_count"])
        row = report["unpriced_models"][0]
        self.assertEqual("missing_component", row["reason"])
        self.assertEqual(["cache_write"], row["missing_rates"])
        self.assertEqual(150, row["tokens"])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            doctor.print_pricing_coverage(report, lang="en")
        self.assertIn("price table has no rate for: cache write", out.getvalue())

    def test_window_boundary_follows_the_timezone(self):
        instant = datetime(2026, 12, 9, 20, 0, tzinfo=timezone.utc)
        records = [self.record("priced-full", "2026-11-10", 100),
                   self.record("priced-full", "2026-11-11", 7)]
        utc = self.coverage(records, now=instant.astimezone(ZoneInfo("UTC")))
        shanghai = self.coverage(records, now=instant.astimezone(ZoneInfo("Asia/Shanghai")))
        self.assertEqual(("2026-11-10", "2026-12-09"), (utc["since"], utc["until"]))
        self.assertEqual(("2026-11-11", "2026-12-10"), (shanghai["since"], shanghai["until"]))
        self.assertEqual(107, utc["totals"]["tokens"])
        self.assertEqual(7, shanghai["totals"]["tokens"])

    def test_top_ten_models_and_overflow_are_capped(self):
        records = [self.record(f"mystery-{index:02d}", "2026-12-04", 100 + index)
                   for index in range(12)]
        report = self.coverage(records)
        self.assertEqual(12, report["unpriced_model_count"])
        self.assertEqual(10, len(report["unpriced_models"]))
        self.assertEqual(["mystery-11", "mystery-10"], [row["model"] for row in report["unpriced_models"][:2]])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            doctor.print_pricing_coverage(report, lang="en")
        self.assertIn("and 2 more unpriced models", out.getvalue())

    def test_chinese_and_english_sections(self):
        report = self.coverage([self.record("mystery-model", "2026-12-05", 400)])
        english, chinese = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(english):
            doctor.print_pricing_coverage(report, lang="en")
        with contextlib.redirect_stdout(chinese):
            doctor.print_pricing_coverage(report, lang="zh")
        self.assertIn("Pricing coverage", english.getvalue())
        self.assertIn("定价覆盖", chinese.getvalue())
        self.assertIn("名字不在价格表", chinese.getvalue())
        self.assertIn("只需要提供模型名", chinese.getvalue())

    def test_cli_doctor_json_carries_the_coverage_block(self):
        coverage = self.coverage([self.record("mystery-model", "2026-12-05", 400)])
        stdout = io.StringIO()
        with mock.patch("tokens_cli.cli.doctor.collect", return_value={"sources": []}), \
                mock.patch("tokens_cli.cli.doctor.collect_pricing_coverage",
                           return_value=coverage) as collect, \
                mock.patch("tokens_cli.cli.doctor.collect_models") as models, \
                mock.patch("sys.stdout", stdout):
            result = cli.main(["doctor", "--json", "--source", "claude", "--no-cache"])
        self.assertEqual(0, result)
        models.assert_not_called()
        self.assertFalse(collect.call_args.kwargs["use_cache"])
        payload = json.loads(stdout.getvalue())
        self.assertIn("pricing_coverage", payload)
        block = payload["pricing_coverage"]
        self.assertEqual(
            {"days", "since", "until", "timezone", "totals", "sources",
             "unpriced_model_count", "unpriced_models"},
            set(block))
        self.assertEqual("mystery-model", block["unpriced_models"][0]["model"])

    def test_doctor_models_json_still_uses_the_models_report(self):
        report = {"groups": [], "totals": {"groups": 0, "records": 0, "tokens": 0}}
        stdout = io.StringIO()
        with mock.patch("tokens_cli.cli.doctor.collect_models", return_value=report), \
                mock.patch("tokens_cli.cli.doctor.collect_pricing_coverage") as coverage, \
                mock.patch("sys.stdout", stdout):
            result = cli.main(["doctor", "--models", "--json", "--source", "claude"])
        self.assertEqual(0, result)
        coverage.assert_not_called()
        self.assertEqual([], json.loads(stdout.getvalue())["groups"])


class LineCliTests(unittest.TestCase):
    """Client-side `tokens line` formatting, timeout, error handling, and docs tests."""

    @staticmethod
    def _closed_port():
        import socket
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
            return sock.getsockname()[1]

    @staticmethod
    def _sample_data(**overrides):
        base = {
            "has_snapshot": True,
            "day": "2026-12-09",
            "timezone": "Asia/Shanghai",
            "cost_usd": 3.21,
            "tokens": 1_842_500,
            "top_source": "claude",
            "top_source_label": "Claude",
            "top_share": 0.62,
            "delta_pct": 12.0,
            "baseline_days": 7,
            "generated_at": "2026-12-09T19:00:00+08:00",
        }
        base.update(overrides)
        return base

    def test_default_format_chinese_and_english(self):
        now = datetime(2026, 12, 9, 19, 5, tzinfo=ZoneInfo("Asia/Shanghai"))
        data = self._sample_data()
        self.assertEqual(
            "$3.21 今日 · Claude 62% · ↑12%",
            line.format_line(data, lang="zh", now=now, warn_usd=""),
        )
        self.assertEqual(
            "$3.21 today · Claude 62% · ↑12%",
            line.format_line(data, lang="en", now=now, warn_usd=""),
        )
        self.assertEqual(
            "$3.21 今日 · Claude 62% · ↓18%",
            line.format_line(self._sample_data(delta_pct=-18.4), lang="zh", now=now, warn_usd=""),
        )
        self.assertEqual(
            "$3.21 today · Claude 62% · 0%",
            line.format_line(self._sample_data(delta_pct=0.0), lang="en", now=now, warn_usd=""),
        )
        self.assertEqual(
            "$3.21 今日 · Claude 62%",
            line.format_line(self._sample_data(delta_pct=None), lang="zh", now=now, warn_usd=""),
        )

    def test_custom_format_placeholders_and_validation(self):
        now = datetime(2026, 12, 9, 19, 5, tzinfo=ZoneInfo("Asia/Shanghai"))
        data = self._sample_data()
        rendered = line.format_line(
            data,
            lang="en",
            fmt="[{cost}] {tokens} | {top}:{top_share} ({delta}) age={age} {{ok}}",
            now=now,
            warn_usd="",
        )
        self.assertEqual("[$3.21] 1.8M | Claude:62% (↑12%) age=5m {ok}", rendered)

        missing = self._sample_data(cost_usd=None, top_source=None, top_source_label=None,
                                    top_share=None, delta_pct=None, generated_at=None, tokens=850)
        self.assertEqual(
            "— 850 — — — —",
            line.format_line(missing, fmt="{cost} {tokens} {top} {top_share} {delta} {age}", warn_usd=""),
        )

        for bad in ("{unknown}", "{cost.__class__}", "{unclosed", "extra}"):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    line.validate_format_template(bad)

        stderr = io.StringIO()
        with mock.patch("sys.stderr", stderr), self.assertRaises(SystemExit) as caught:
            cli.main(["line", "--format", "{nope}"])
        self.assertEqual(2, caught.exception.code)

        stderr = io.StringIO()
        with mock.patch("sys.stderr", stderr), self.assertRaises(SystemExit) as caught:
            cli.main(["day", "--format", "{cost}"])
        self.assertEqual(2, caught.exception.code)

    def test_stale_marker_after_30_minutes(self):
        tz = ZoneInfo("Asia/Shanghai")
        data = self._sample_data(generated_at="2026-12-09T19:00:00+08:00")
        at_30m = datetime(2026, 12, 9, 19, 30, 0, tzinfo=tz)
        at_31m = datetime(2026, 12, 9, 19, 31, 0, tzinfo=tz)

        self.assertEqual(
            "$3.21 今日 · Claude 62% · ↑12%",
            line.format_line(data, lang="zh", now=at_30m, warn_usd=""),
        )
        self.assertEqual(
            "$3.21 今日 · Claude 62% · ↑12% ·旧",
            line.format_line(data, lang="zh", now=at_31m, warn_usd=""),
        )
        self.assertEqual(
            "$3.21 today · Claude 62% · ↑12% ·stale",
            line.format_line(data, lang="en", now=at_31m, warn_usd=""),
        )
        self.assertEqual(
            "$3.21 31m ·旧",
            line.format_line(data, lang="zh", fmt="{cost} {age}", now=at_31m, warn_usd=""),
        )

    def test_warn_threshold_env_variable(self):
        import os

        now = datetime(2026, 12, 9, 19, 5, tzinfo=ZoneInfo("Asia/Shanghai"))
        data = self._sample_data(cost_usd=12.50)

        with mock.patch.dict(os.environ, {"TOKENS_LINE_WARN_USD": "10"}):
            self.assertTrue(line.format_line(data, lang="zh", now=now).startswith("⚠ $12.50 今日"))
            self.assertTrue(line.format_line(data, lang="en", fmt="{cost}", now=now).startswith("⚠ $12.50"))

        with mock.patch.dict(os.environ, {"TOKENS_LINE_WARN_USD": "12.50"}):
            self.assertFalse(line.format_line(data, lang="zh", now=now).startswith("⚠"))
        with mock.patch.dict(os.environ, {"TOKENS_LINE_WARN_USD": "20"}):
            self.assertFalse(line.format_line(data, lang="zh", now=now).startswith("⚠"))

        for bad in ("", "  ", "abc", "-5", "nan", "inf"):
            with mock.patch.dict(os.environ, {"TOKENS_LINE_WARN_USD": bad}):
                out = line.format_line(data, lang="zh", now=now)
                self.assertEqual("$12.50 今日 · Claude 62% · ↑12%", out)

        with mock.patch.dict(os.environ, {"TOKENS_LINE_WARN_USD": "1"}):
            out = line.format_line(self._sample_data(cost_usd=None), lang="zh", now=now)
            self.assertFalse(out.startswith("⚠"))

    def test_client_server_down_outputs_placeholder_exit_zero(self):
        import time

        port = self._closed_port()
        stdout = io.StringIO()
        t0 = time.monotonic()
        with mock.patch("sys.stdout", stdout):
            rc = cli.main(["line", "--port", str(port), "--lang", "zh"])
        elapsed = time.monotonic() - t0
        self.assertEqual(0, rc)
        self.assertEqual("tokens: —", stdout.getvalue().strip())
        self.assertLess(elapsed, 0.4)

    def test_client_timeout_outputs_placeholder_exit_zero(self):
        import threading
        import time
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        release = threading.Event()

        class SlowHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                release.wait(2.0)
                try:
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(b"{}")
                except OSError:
                    pass

            def log_message(self, *args):
                return

        server = ThreadingHTTPServer(("127.0.0.1", 0), SlowHandler)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        thread.start()
        stdout = io.StringIO()
        try:
            t0 = time.monotonic()
            with mock.patch("sys.stdout", stdout):
                rc = cli.main(["line", "--port", str(server.server_port), "--lang", "en"])
            elapsed = time.monotonic() - t0
        finally:
            release.set()
            server.shutdown()
            server.server_close()
            thread.join(5)

        self.assertEqual(0, rc)
        self.assertEqual("tokens: —", stdout.getvalue().strip())
        self.assertLess(elapsed, 1.0)

    def test_client_bad_json_and_http_error_output_placeholder_exit_zero(self):
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        cases = [
            (200, b"{not valid json"),
            (200, b"[1, 2, 3]"),
            (500, b'{"error": "boom"}'),
            (200, json.dumps(line.empty_summary()).encode("utf-8")),
        ]
        for status_code, payload_bytes in cases:
            with self.subTest(status=status_code, body=payload_bytes[:20]):
                class StubHandler(BaseHTTPRequestHandler):
                    def do_GET(self):
                        self.send_response(status_code)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(payload_bytes)))
                        self.end_headers()
                        self.wfile.write(payload_bytes)

                    def log_message(self, *args):
                        return

                server = ThreadingHTTPServer(("127.0.0.1", 0), StubHandler)
                thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
                thread.start()
                stdout = io.StringIO()
                try:
                    with mock.patch("sys.stdout", stdout):
                        rc = cli.main(["line", "--port", str(server.server_port), "--lang", "zh"])
                finally:
                    server.shutdown()
                    server.server_close()
                    thread.join(5)
                self.assertEqual(0, rc)
                self.assertEqual("tokens: —", stdout.getvalue().strip())

    def test_client_json_flag_prints_raw_json_and_bypasses_proxy(self):
        import os
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        sample = self._sample_data()
        encoded = json.dumps(sample, ensure_ascii=False, separators=(",", ":")).encode("utf-8")

        class GoodHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(encoded)))
                self.end_headers()
                self.wfile.write(encoded)

            def log_message(self, *args):
                return

        server = ThreadingHTTPServer(("127.0.0.1", 0), GoodHandler)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        thread.start()
        stdout = io.StringIO()
        try:
            with mock.patch.dict(os.environ, {"HTTP_PROXY": "http://127.0.0.1:1", "ALL_PROXY": "http://127.0.0.1:1"}), \
                    mock.patch("sys.stdout", stdout):
                rc = cli.main(["line", "--port", str(server.server_port), "--json"])
        finally:
            server.shutdown()
            server.server_close()
            thread.join(5)
        self.assertEqual(0, rc)
        self.assertEqual(sample, json.loads(stdout.getvalue()))

    def test_fast_path_does_not_import_heavy_modules_or_scan_logs(self):
        import os
        import subprocess

        port = self._closed_port()
        env = os.environ.copy()
        env["PYTHONPATH"] = str(SRC)
        probe = (
            "import sys; from tokens_cli import cli; "
            f"rc = cli.main(['line', '--port', '{port}', '--lang', 'en']); "
            "heavy = [m for m in ('tokens_cli.readers', 'tokens_cli.outcomes', "
            "'tokens_cli.live_dashboard', 'tokens_cli.doctor', 'tokens_cli.quota') "
            "if m in sys.modules]; "
            "assert rc == 0 and not heavy, (rc, heavy)"
        )
        proc = subprocess.run(
            [sys.executable, "-c", probe],
            env=env, capture_output=True, text=True, check=False,
        )
        self.assertEqual(0, proc.returncode, proc.stderr)
        self.assertEqual("tokens: —", proc.stdout.strip())

    def test_abbreviated_flags_still_never_scan_logs(self):
        # `--po` is an argparse abbreviation of --port, so the fast path does not
        # recognise `line` as the first positional; the slow path must still hand
        # over to the line client instead of resolving sources and reading logs.
        port = self._closed_port()
        stdout = io.StringIO()
        cli._ensure_cli_imports()
        with mock.patch.object(cli.source_registry, "resolve") as resolve, \
                mock.patch("sys.stdout", stdout):
            rc = cli.main(["--po", str(port), "line", "--la", "en"])
        self.assertEqual(0, rc)
        self.assertEqual("tokens: —", stdout.getvalue().strip())
        resolve.assert_not_called()

    def test_client_non_http_reply_outputs_placeholder_exit_zero(self):
        import socket
        import threading

        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)

        def reply_garbage():
            try:
                conn, _ = listener.accept()
            except OSError:
                return
            with conn:
                try:
                    conn.recv(4096)
                    conn.sendall(b"GARBAGE\r\n\r\n")
                except OSError:
                    pass

        thread = threading.Thread(target=reply_garbage, daemon=True)
        thread.start()
        stdout = io.StringIO()
        try:
            with mock.patch("sys.stdout", stdout):
                rc = cli.main(["line", "--port", str(listener.getsockname()[1]), "--lang", "en"])
        finally:
            listener.close()
            thread.join(5)
        self.assertEqual(0, rc)
        self.assertEqual("tokens: —", stdout.getvalue().strip())

    def test_docs_include_line_section_and_three_snippets(self):
        for rel in ("docs/cli.html", "docs/zh/cli.html"):
            text = (ROOT / rel).read_text(encoding="utf-8")
            with self.subTest(doc=rel):
                self.assertIn('id="line"', text)
                self.assertIn("RPROMPT", text)
                self.assertIn("status-right", text)
                self.assertIn('"statusLine"', text)
                self.assertIn('"command": "tokens line"', text)
                self.assertIn("TOKENS_LINE_WARN_USD", text)


_DASHBOARD_JS = SRC / "tokens_cli" / "dashboard_assets" / "dashboard.js"
_COST_CORE_JS = SRC / "tokens_cli" / "dashboard_assets" / "cost_core.js"
_HAVE_NODE = shutil.which("node") is not None
if os.environ.get("CI") and not _HAVE_NODE:

    def _export_requires_node(test):
        def wrapper(self):
            self.fail("Node.js is required for dashboard CSV parity tests")

        return wrapper

else:
    _export_requires_node = unittest.skipUnless(
        _HAVE_NODE,
        "Node.js is required for dashboard CSV parity tests",
    )


def _export_rec(
    *,
    source="claude",
    day="2026-12-01",
    model="claude-sonnet-5.5",
    parts=(1000, 500, 200, 100, 0),
    total=None,
    uncertain=False,
    session="abcdef1234567890",
    cwd="/synthetic/work/alpha-repo",
    ts=None,
):
    inp, outp, cread, cwrite, thoughts = parts
    reported = sum(parts) if total is None else total
    return {
        "source": source,
        "ts": ts or f"{day}T10:00:00+00:00",
        "date": day,
        "model": model,
        "input": inp,
        "output": outp + thoughts,
        "cache_read": cread,
        "cache_write": cwrite,
        "total": reported,
        "session": session,
        "cwd": cwd,
        "billing": {
            "v": 1,
            "uncertain": uncertain,
            "parts": [0, 0, 0, 0, 0] if uncertain else list(parts),
        },
    }


def _parse_export_csv(text, *, expect_bom=True):
    if expect_bom:
        assert text.startswith("\ufeff"), f"missing UTF-8 BOM: {text[:20]!r}"
        text = text[1:]
    else:
        assert not text.startswith("\ufeff"), "unexpected UTF-8 BOM"
    return list(csv.reader(io.StringIO(text)))


class ExportDashboardAlignmentTests(unittest.TestCase):
    def test_cost_columns_match_dashboard_js_verbatim(self):
        source = _DASHBOARD_JS.read_text(encoding="utf-8")
        match = re.search(r"const COST_CSV_COLUMNS=\[([^\]]+)\];", source)
        self.assertIsNotNone(match, "COST_CSV_COLUMNS not found in dashboard.js")
        dashboard_cols = tuple(re.findall(r"'([^']+)'", match.group(1)))
        self.assertEqual(dashboard_cols, export_cli.COST_COLUMNS)

    def test_daily_columns_align_with_dashboard_js_headers(self):
        source = _DASHBOARD_JS.read_text(encoding="utf-8")
        parts_match = re.search(r"const DAILY_COST_PARTS=Object\.freeze\(\[([^\]]+)\]\);", source)
        self.assertIsNotNone(parts_match, "DAILY_COST_PARTS not found in dashboard.js")
        daily_parts = tuple(re.findall(r"'([^']+)'", parts_match.group(1)))

        daily_fn_start = source.index("function exportDailyCSV()")
        daily_fn = source[daily_fn_start:daily_fn_start + 700]
        head_match = re.search(r"const head=\[([^\n]+)\];", daily_fn)
        self.assertIsNotNone(head_match, "exportDailyCSV head not found in dashboard.js")
        static_daily_cols = tuple(re.findall(r"'([^']+)'", head_match.group(1)))

        cost_match = re.search(r"const COST_CSV_COLUMNS=\[([^\]]+)\];", source)
        self.assertIsNotNone(cost_match)
        cost_cols = set(re.findall(r"'([^']+)'", cost_match.group(1)))

        for col in ("date", "model", "total_tokens", "recorded_calls", *daily_parts, "component_coverage"):
            self.assertIn(col, static_daily_cols + daily_parts)
            self.assertIn(col, export_cli.DAILY_COLUMNS)
        allowed = set(static_daily_cols) | set(daily_parts) | cost_cols
        self.assertTrue(set(export_cli.DAILY_COLUMNS).issubset(allowed))

    @_export_requires_node
    def test_cost_csv_matches_dashboard_export_cost_csv_values(self):
        records = [
            _export_rec(source="claude", day="2026-12-01", model="claude-sonnet-5.5",
                        parts=(1_000_000, 200_000, 500_000, 100_000, 0)),
            _export_rec(source="gemini", day="2026-12-02", model="gemini-4-neon",
                        parts=(500_000, 100_000, 0, 0, 50_000)),
            _export_rec(source="opencode", day="2026-12-02", model="mystery-unpriced-v9",
                        parts=(300_000, 100_000, 0, 0, 0)),
            _export_rec(source="codex", day="2026-12-02", model="gpt-6.1-sol",
                        parts=(0, 0, 0, 0, 0), total=4200, uncertain=True),
        ]
        py_csv = export_cli.render_export(
            records, kind="cost", fmt="csv",
            since="2026-12-01", until="2026-12-02", bom=True,
        )
        payload = dashboard_payload.build_payload(
            records, since="2026-12-01", until="2026-12-02",
            sources=["claude", "gemini", "opencode", "codex"],
            include_quota=False,
        )
        node_script = r'''
const fs = require('fs');
const vm = require('vm');
const costCoreSrc = fs.readFileSync(process.argv[2], 'utf8');
const dashSrc = fs.readFileSync(process.argv[3], 'utf8');
const payload = JSON.parse(fs.readFileSync(process.argv[4], 'utf8'));

const csvCellStart = dashSrc.indexOf('function csvCell(');
const csvCellEnd = dashSrc.indexOf('\nconst modalState=', csvCellStart);
const costCsvStart = dashSrc.indexOf('const COST_CSV_COLUMNS=');
const costCsvEnd = dashSrc.indexOf('\nfunction costEditorModels()', costCsvStart);

let captured = null;
const ctx = {
  DATA: payload,
  state: { gran: 'day', focusPeriod: null, models: new Set(payload.models) },
  hasHiddenSources: () => false,
  rangeInfo: () => ({ since: '2026-12-01', until: '2026-12-02' }),
  costSourceLabel: s => (payload.source_labels && payload.source_labels[s]) || s || '',
  costT: (_zh, en) => en,
  toast: () => {},
  downloadBlob: (content) => { captured = content; },
};
vm.createContext(ctx);
vm.runInContext(costCoreSrc, ctx);
ctx.costExactMoney = ctx.CostCore.moneyExact;
ctx.costView = () => ctx.CostCore.compute(payload.cost, {
  days: new Set(['2026-12-01', '2026-12-02']),
  models: new Set(payload.models),
  config: ctx.CostCore.defaultConfig(),
});
vm.runInContext(dashSrc.slice(csvCellStart, csvCellEnd), ctx);
vm.runInContext(dashSrc.slice(costCsvStart, costCsvEnd), ctx);
ctx.exportCostCSV();
process.stdout.write(captured);
'''
        with tempfile.NamedTemporaryFile("w", suffix=".json", encoding="utf-8", delete=False) as tmp:
            json.dump(payload, tmp, ensure_ascii=False)
            payload_path = tmp.name
        try:
            proc = _node.run_node(
                node_script, str(_COST_CORE_JS), str(_DASHBOARD_JS), payload_path,
                cwd=ROOT, capture_output=True, encoding="utf-8", check=False,
            )
        finally:
            os.unlink(payload_path)
        self.assertEqual(0, proc.returncode, proc.stderr)
        js_csv = proc.stdout + "\n"
        self.assertEqual(js_csv, py_csv)


class ExportKindsAndValuesTests(unittest.TestCase):
    RATES = {
        "priced-a": [Decimal("2"), Decimal("10"), Decimal("0.10"), Decimal("2.50"), None],
        "priced-b": [Decimal("3"), Decimal("15"), Decimal("0.15"), None, Decimal("15")],
    }

    def test_daily_kind_columns_and_values(self):
        records = [
            _export_rec(source="claude", day="2026-12-01", model="priced-a",
                        parts=(1_000_000, 100_000, 500_000, 0, 0)),
            _export_rec(source="claude", day="2026-12-01", model="priced-a",
                        parts=(0, 100_000, 0, 100_000, 0)),
            _export_rec(source="gemini", day="2026-12-02", model="priced-b",
                        parts=(500_000, 100_000, 0, 0, 100_000)),
            _export_rec(source="opencode", day="2026-12-02", model="unpriced-x",
                        parts=(1000, 500, 0, 0, 0)),
            _export_rec(source="codex", day="2026-12-01", model="priced-a",
                        parts=(0, 0, 0, 0, 0), total=700, uncertain=True),
        ]
        text = export_cli.render_export(
            records, kind="daily", fmt="csv", bom=True, rates_table=self.RATES,
        )
        rows = _parse_export_csv(text, expect_bom=True)
        self.assertEqual(list(export_cli.DAILY_COLUMNS), rows[0])
        by_key = {(r[0], r[1], r[3]): dict(zip(rows[0], r)) for r in rows[1:]}
        self.assertEqual(4, len(by_key))
        self.assertEqual("2026-12-02", rows[1][0])
        self.assertEqual("2026-12-01", rows[-1][0])

        c = by_key[("2026-12-01", "claude", "priced-a")]
        self.assertEqual("Claude Code", c["source_label"])
        self.assertEqual("1800000", c["total_tokens"])
        self.assertEqual("2", c["recorded_calls"])
        self.assertEqual("1000000", c["input"])
        self.assertEqual("200000", c["output"])
        self.assertEqual("500000", c["cache_read"])
        self.assertEqual("100000", c["cache_write"])
        self.assertEqual("0", c["thoughts"])
        self.assertEqual("complete", c["component_coverage"])
        self.assertEqual("USD", c["currency"])
        self.assertEqual("priced_reference", c["status"])
        self.assertEqual("4.3", c["estimated_cost"])

        g = by_key[("2026-12-02", "gemini", "priced-b")]
        self.assertEqual("100000", g["thoughts"])
        self.assertEqual("priced_reference", g["status"])
        self.assertEqual("4.5", g["estimated_cost"])

        u = by_key[("2026-12-02", "opencode", "unpriced-x")]
        self.assertEqual("pending", u["status"])
        self.assertEqual("", u["estimated_cost"])

        x = by_key[("2026-12-01", "codex", "priced-a")]
        self.assertEqual("unknown", x["component_coverage"])
        self.assertEqual("", x["input"])
        self.assertEqual("unknown", x["status"])
        self.assertEqual("", x["estimated_cost"])

    def test_daily_and_sessions_partial_and_cost_edge_cases(self):
        daily_recs = [
            _export_rec(source="claude", day="2026-12-01", model="priced-a",
                        parts=(1_000_000, 0, 0, 0, 0)),
            _export_rec(source="claude", day="2026-12-01", model="priced-a",
                        parts=(0, 0, 0, 0, 0), total=500, uncertain=True),
        ]
        daily_rows = export_cli.build_daily_rows(daily_recs, rates_table=self.RATES)
        self.assertEqual(1, len(daily_rows))
        self.assertEqual("partial", daily_rows[0]["component_coverage"])
        self.assertEqual("partial", daily_rows[0]["status"])
        self.assertEqual("2", daily_rows[0]["estimated_cost"])

        bad_recs = [
            _export_rec(source="claude", day="2026-12-01", model="priced-a",
                        parts=(0, 0, 0, 0, 0), total=-1, uncertain=True),
        ]
        cost_rows = export_cli.build_cost_rows(bad_recs, rates_table=self.RATES)
        self.assertEqual(1, len(cost_rows))
        self.assertEqual("summary", cost_rows[0]["row_type"])
        self.assertEqual("no_entries", cost_rows[0]["status"])
        self.assertIs(True, cost_rows[0]["total_incomplete"])
        self.assertIs(False, cost_rows[0]["full_estimate"])
        self.assertIsNone(cost_rows[0]["priced_subtotal"])

        sess_recs = [
            _export_rec(source="claude", day="2026-12-01", model="priced-a",
                        parts=(500_000, 0, 0, 0, 0), session="sess99990000", cwd=None),
            _export_rec(source="claude", day="2026-12-01", model="unpriced-z",
                        parts=(100_000, 0, 0, 0, 0), session="sess99990000", cwd=None),
        ]
        sess_rows = export_cli.build_session_rows(sess_recs, rates_table=self.RATES)
        self.assertEqual(1, len(sess_rows))
        self.assertEqual("sess9999", sess_rows[0]["session_id"])
        self.assertEqual("", sess_rows[0]["project"])
        self.assertEqual("", sess_rows[0]["project_path"])
        self.assertEqual("partial", sess_rows[0]["status"])
        self.assertEqual("1", sess_rows[0]["estimated_cost"])

    def test_cost_kind_columns_and_values(self):
        records = [
            _export_rec(source="claude", day="2026-12-01", model="priced-a",
                        parts=(1_000_000, 500_000, 0, 0, 0)),
            _export_rec(source="gemini", day="2026-12-01", model="priced-b",
                        parts=(100_000, 0, 0, 50_000, 0)),
            _export_rec(source="codex", day="2026-12-01", model="priced-a",
                        parts=(0, 0, 0, 0, 0), total=900, uncertain=True),
        ]
        text = export_cli.render_export(
            records, kind="cost", fmt="csv",
            since="2026-12-01", until="2026-12-01", bom=True,
            rates_table=self.RATES,
        )
        rows = _parse_export_csv(text, expect_bom=True)
        self.assertEqual(list(export_cli.COST_COLUMNS), rows[0])
        self.assertEqual(4, len(rows))

        e1 = dict(zip(rows[0], rows[1]))
        self.assertEqual("entry", e1["row_type"])
        self.assertEqual("2026-12-01..2026-12-01", e1["period"])
        self.assertEqual("claude", e1["source"])
        self.assertEqual("priced-a", e1["model"])
        self.assertEqual("USD", e1["currency"])
        self.assertEqual("priced_reference", e1["status"])
        self.assertEqual("2", e1["input_rate"])
        self.assertEqual("10", e1["output_rate"])
        self.assertEqual("0.10", e1["cache_read_rate"])
        self.assertEqual("2.50", e1["cache_write_rate"])
        self.assertEqual("", e1["thoughts_rate"])
        self.assertEqual("7", e1["estimated_cost"])

        e2 = dict(zip(rows[0], rows[2]))
        self.assertEqual("entry", e2["row_type"])
        self.assertEqual("gemini", e2["source"])
        self.assertEqual("priced-b", e2["model"])
        self.assertEqual("pending", e2["status"])
        self.assertEqual("", e2["estimated_cost"])

        summary = dict(zip(rows[0], rows[3]))
        self.assertEqual("summary", summary["row_type"])
        self.assertEqual("summary", summary["status"])
        self.assertEqual("3", summary["total_calls"])
        self.assertEqual("1", summary["unknown_calls"])
        self.assertEqual("900", summary["unknown_tokens"])
        self.assertEqual("0", summary["invalid_rows"])
        self.assertEqual("false", summary["total_incomplete"])
        self.assertEqual("false", summary["full_estimate"])
        self.assertEqual("7", summary["priced_subtotal"])

    def test_sessions_kind_truncates_id_and_never_reads_content(self):
        records = [
            _export_rec(source="claude", day="2026-12-01", model="priced-a",
                        parts=(500_000, 100_000, 0, 0, 0),
                        session="12345678-aaaa-bbbb-cccc-ddddeeeeffff",
                        cwd="/synthetic/projects/payments"),
            _export_rec(source="claude", day="2026-12-03", model="priced-b",
                        parts=(200_000, 100_000, 0, 0, 0),
                        session="12345678-aaaa-bbbb-cccc-ddddeeeeffff",
                        cwd="/synthetic/projects/payments"),
            _export_rec(source="codex", day="2026-12-02", model="priced-a",
                        parts=(100, 50, 0, 0, 0), session=None, cwd="/synthetic/other"),
        ]
        with mock.patch.object(readers, "session_title", side_effect=AssertionError("must not read titles")), \
                mock.patch.object(readers, "load_session_summaries", side_effect=AssertionError("must not read summaries")):
            text = export_cli.render_export(
                records, kind="sessions", fmt="csv", bom=True,
                rates_table=self.RATES,
            )
        rows = _parse_export_csv(text, expect_bom=True)
        self.assertEqual(list(export_cli.SESSION_COLUMNS), rows[0])
        self.assertEqual(2, len(rows))
        row = dict(zip(rows[0], rows[1]))
        self.assertEqual("12345678", row["session_id"])
        self.assertNotIn("aaaa-bbbb", text)
        self.assertEqual("claude", row["source"])
        self.assertEqual("projects/payments", row["project"])
        self.assertEqual("/synthetic/projects/payments", row["project_path"])
        self.assertEqual("2026-12-01", row["first_date"])
        self.assertEqual("2026-12-03", row["last_date"])
        self.assertEqual("priced-a;priced-b", row["models"])
        self.assertEqual("900000", row["total_tokens"])
        self.assertEqual("2", row["recorded_calls"])
        self.assertEqual("4.1", row["estimated_cost"])
        self.assertEqual("priced_reference", row["status"])


class ExportFormatAndSecurityTests(unittest.TestCase):
    def test_bom_and_no_bom(self):
        records = [_export_rec()]
        with_bom = export_cli.render_export(records, kind="daily", fmt="csv", bom=True)
        without_bom = export_cli.render_export(records, kind="daily", fmt="csv", bom=False)
        self.assertTrue(with_bom.startswith("\ufeff"))
        self.assertEqual(b"\xef\xbb\xbf", with_bom.encode("utf-8")[:3])
        self.assertFalse(without_bom.startswith("\ufeff"))
        self.assertEqual(with_bom[1:], without_bom)

    def test_csv_injection_and_rfc4180_escaping(self):
        dangerous = [
            "=CMD|' /C calc'!A0",
            "+1+1",
            "-2+3",
            "@SUM(1+1)",
            "  =1+1",
            "\t+1",
            "\u00a0-1",
            "\ufeff@evil",
            "\x00=1",
        ]
        for value in dangerous:
            with self.subTest(value=value):
                cell = export_cli.csv_cell(value)
                parsed = next(csv.reader(io.StringIO(cell)))[0]
                self.assertEqual("'" + value, parsed)

        self.assertEqual('"a,b"', export_cli.csv_cell("a,b"))
        self.assertEqual('"say ""hi"""', export_cli.csv_cell('say "hi"'))
        self.assertEqual('"line1\nline2"', export_cli.csv_cell("line1\nline2"))
        combined = export_cli.csv_cell('=HYPERLINK("http://x","click"),bad')
        self.assertTrue(combined.startswith('"\'='))
        self.assertEqual("'=HYPERLINK(\"http://x\",\"click\"),bad",
                         next(csv.reader(io.StringIO(combined)))[0])

        records = [_export_rec(model="=SUM(A1)", session="=bad12345678", cwd="@evil/path,dir")]
        csv_text = export_cli.render_export(records, kind="sessions", fmt="csv", bom=False)
        rows = _parse_export_csv(csv_text, expect_bom=False)
        row = dict(zip(rows[0], rows[1]))
        self.assertTrue(row["session_id"].startswith("'="))
        self.assertTrue(row["models"].startswith("'="))
        self.assertTrue(row["project"].startswith("'@"))
        self.assertTrue(row["project_path"].startswith("'@"))

        jsonl_text = export_cli.render_export(records, kind="sessions", fmt="jsonl")
        obj = json.loads(jsonl_text.strip())
        self.assertEqual("=bad1234", obj["session_id"])
        self.assertEqual("@evil/path,dir", obj["project_path"])

    def test_anonymize_pseudonymizes_projects_paths_sessions_and_overflow_models(self):
        records = []
        for idx in range(10):
            records.append(
                _export_rec(
                    day="2026-12-01",
                    model=f"model-{idx:02d}",
                    parts=((10 - idx) * 1000, 0, 0, 0, 0),
                    session="secret-session-99887766",
                    cwd="/private/client/super-secret-repo",
                    ts=f"2026-12-01T10:{59 - idx:02d}:00+00:00",
                )
            )
        sessions_csv = export_cli.render_export(
            records, kind="sessions", fmt="csv", anonymize=True, bom=False,
        )
        self.assertNotIn("super-secret-repo", sessions_csv)
        self.assertNotIn("/private/client", sessions_csv)
        self.assertNotIn("secret-s", sessions_csv)
        self.assertNotIn("model-08", sessions_csv)
        self.assertNotIn("model-09", sessions_csv)
        rows = _parse_export_csv(sessions_csv, expect_bom=False)
        row = dict(zip(rows[0], rows[1]))
        self.assertTrue(row["session_id"].startswith("Session-"))
        self.assertTrue(row["project"].startswith("Project-"))
        self.assertEqual(row["project"], row["project_path"])

        daily_csv = export_cli.render_export(
            records, kind="daily", fmt="csv", anonymize=True, bom=False,
        )
        self.assertNotIn("model-08", daily_csv)
        self.assertNotIn("model-09", daily_csv)
        self.assertIn(",other,", daily_csv)

        cost_csv = export_cli.render_export(
            records, kind="cost", fmt="csv", anonymize=True, bom=False,
        )
        self.assertNotIn("model-08", cost_csv)
        self.assertNotIn("model-09", cost_csv)

    def test_jsonl_format_for_all_kinds(self):
        records = [_export_rec(day="2026-12-01", model="claude-sonnet-5.5", parts=(1000, 500, 0, 0, 0))]
        for kind in export_cli.KINDS:
            with self.subTest(kind=kind):
                out = export_cli.render_export(records, kind=kind, fmt="jsonl")
                self.assertFalse(out.startswith("\ufeff"))
                lines = out.strip().splitlines()
                self.assertGreaterEqual(len(lines), 1)
                for line_text in lines:
                    obj = json.loads(line_text)
                    self.assertEqual(list(export_cli.COLUMNS_BY_KIND[kind]), list(obj.keys()))
                if kind == "daily":
                    obj = json.loads(lines[0])
                    self.assertIsInstance(obj["total_tokens"], int)
                    self.assertIsInstance(obj["recorded_calls"], int)
                elif kind == "cost":
                    summary = json.loads(lines[-1])
                    self.assertEqual("summary", summary["row_type"])
                    self.assertIs(True, summary["full_estimate"])
                    self.assertIs(False, summary["total_incomplete"])

    def test_empty_data_outputs_only_header_for_csv_and_empty_for_jsonl(self):
        for kind in export_cli.KINDS:
            with self.subTest(kind=kind):
                out_bom = export_cli.render_export([], kind=kind, fmt="csv", bom=True)
                rows = _parse_export_csv(out_bom, expect_bom=True)
                self.assertEqual([list(export_cli.COLUMNS_BY_KIND[kind])], rows)

                out_no_bom = export_cli.render_export([], kind=kind, fmt="csv", bom=False)
                rows_no_bom = _parse_export_csv(out_no_bom, expect_bom=False)
                self.assertEqual([list(export_cli.COLUMNS_BY_KIND[kind])], rows_no_bom)

                out_jsonl = export_cli.render_export([], kind=kind, fmt="jsonl")
                self.assertEqual("", out_jsonl)

                out_filtered = export_cli.render_export(
                    [_export_rec(day="2026-01-01")],
                    kind=kind, fmt="csv", since="2026-12-01", until="2026-12-31", bom=False,
                )
                self.assertEqual(
                    [list(export_cli.COLUMNS_BY_KIND[kind])],
                    _parse_export_csv(out_filtered, expect_bom=False),
                )


class ExportCliIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.output = config.OUT_DIR
        self.timezone = config.TZ

    def tearDown(self):
        config.OUT_DIR = self.output
        config.TZ = self.timezone

    def test_cli_export_stdout_and_output_file_without_discovery_noise(self):
        records = [_export_rec(day="2026-12-05", model="claude-sonnet-5.5", parts=(1000, 500, 0, 0, 0))]
        stdout = io.StringIO()
        with mock.patch("tokens_cli.cli.source_registry.resolve",
                        return_value=(["claude"], [mock.Mock(name="claude")], [], True)), \
                mock.patch("tokens_cli.cli.source_registry.format_detection",
                           return_value="Auto-detected sources: Claude Code"), \
                mock.patch("tokens_cli.cli.readers.read_all", return_value=records), \
                mock.patch("sys.stdout", stdout):
            rc = cli.main(["export", "--kind", "cost", "--since", "2026-12-01", "--until", "2026-12-07"])
        self.assertEqual(0, rc)
        text = stdout.getvalue()
        self.assertNotIn("Auto-detected", text)
        rows = _parse_export_csv(text, expect_bom=True)
        self.assertEqual(list(export_cli.COST_COLUMNS), rows[0])
        self.assertEqual(3, len(rows))

        with tempfile.TemporaryDirectory() as tmp:
            out_file = Path(tmp) / "sub" / "report.csv"
            orig_out_dir = config.OUT_DIR
            with mock.patch("tokens_cli.cli.source_registry.resolve",
                            return_value=(["claude"], [], [], False)), \
                    mock.patch("tokens_cli.cli.readers.read_all", return_value=records):
                rc = cli.main(["export", "--kind", "daily", "--output", str(out_file), "--timezone", "UTC"])
            self.assertEqual(0, rc)
            self.assertEqual(orig_out_dir, config.OUT_DIR)
            self.assertEqual("UTC", config.timezone_name())
            raw_bytes = out_file.read_bytes()
            self.assertTrue(raw_bytes.startswith(b"\xef\xbb\xbf"))
            rows = _parse_export_csv(raw_bytes.decode("utf-8"), expect_bom=True)
            self.assertEqual(list(export_cli.DAILY_COLUMNS), rows[0])
            self.assertEqual(2, len(rows))

    def test_cli_export_empty_sources_outputs_header_only_and_exits_zero(self):
        stdout = io.StringIO()
        with mock.patch("tokens_cli.cli.source_registry.resolve",
                        return_value=([], [], [], False)), \
                mock.patch("sys.stdout", stdout):
            rc = cli.main(["export", "--kind", "sessions", "--no-bom"])
        self.assertEqual(0, rc)
        rows = _parse_export_csv(stdout.getvalue(), expect_bom=False)
        self.assertEqual([list(export_cli.SESSION_COLUMNS)], rows)

    def test_cli_export_incomplete_collection_returns_one(self):
        stderr = io.StringIO()
        with mock.patch("tokens_cli.cli.source_registry.resolve",
                        return_value=(["claude"], [], [], False)), \
                mock.patch("tokens_cli.cli.readers.read_all",
                           side_effect=readers.CollectionIncompleteError("claude", "unsafe_file")), \
                mock.patch("sys.stderr", stderr):
            rc = cli.main(["export", "--kind", "daily"])
        self.assertEqual(1, rc)
        self.assertIn("incomplete", stderr.getvalue())

    def test_cli_export_flag_validation(self):
        invalid_invocations = [
            ["export", "--csv", "--jsonl"],
            ["day", "--kind", "daily"],
            ["day", "--csv"],
            ["day", "--jsonl"],
            ["day", "--no-bom"],
            ["export", "--kind", "bogus"],
        ]
        for argv in invalid_invocations:
            with self.subTest(argv=argv), self.assertRaises(SystemExit) as caught:
                cli.main(argv)
            self.assertEqual(2, caught.exception.code)

    def test_export_cli_is_lazy_loaded(self):
        env = os.environ.copy()
        env["PYTHONPATH"] = str(SRC)
        probe = (
            "import sys; from tokens_cli import cli; "
            "assert 'tokens_cli.export_cli' not in sys.modules; "
            "assert 'export_cli' in cli._LAZY_MODULES"
        )
        proc = subprocess.run(
            [sys.executable, "-c", probe],
            env=env, capture_output=True, text=True, check=False,
        )
        self.assertEqual(0, proc.returncode, proc.stderr)

    def test_docs_include_export_section(self):
        for rel in ("docs/cli.html", "docs/zh/cli.html"):
            text = (ROOT / rel).read_text(encoding="utf-8")
            with self.subTest(doc=rel):
                self.assertIn('id="export"', text)
                self.assertIn("tokens export", text)
                self.assertIn("--kind", text)
                self.assertIn("--jsonl", text)
                self.assertIn("--no-bom", text)


if __name__ == "__main__":
    unittest.main()
