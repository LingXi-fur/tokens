from tests import _hermetic  # noqa: F401
import contextlib
import io
import json
import re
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

from tokens_cli import (cli, config, dashboard_wire, demo, doctor, lang as lang_module,
                        line, readers, report_html, report_term)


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
                self.assertIn('"command": "tokens line --stdin-session"', text)
                self.assertIn("--stdin-session", text)
                self.assertIn("{session_cost}", text)
                self.assertIn("TOKENS_LINE_WARN_USD", text)

    def test_stdin_session_tty_empty_timeout_bad_json_never_block_or_error(self):
        import os
        import time

        class FakeTTY:
            def isatty(self):
                return True

            def read(self, *args):
                raise AssertionError("must not read from a TTY")

        # 1. TTY: immediately returns None without reading.
        t0 = time.monotonic()
        self.assertIsNone(line.read_stdin_session(FakeTTY()))
        self.assertLess(time.monotonic() - t0, 0.05)

        # 2. Empty stream & invalid JSON shapes: immediately returns None.
        for raw in ("", "   \n", "{bad json", "[1,2,3]", "null", "42", "{}"):
            with self.subTest(raw=raw):
                self.assertIsNone(line.read_stdin_session(io.StringIO(raw)))

        # 3. Stalled real OS pipe with no data: gives up within ~50ms.
        r_fd, w_fd = os.pipe()
        try:
            with os.fdopen(r_fd, "rb", buffering=0) as reader:
                t0 = time.monotonic()
                result = line.read_stdin_session(reader, timeout=0.05)
                elapsed = time.monotonic() - t0
            self.assertIsNone(result)
            self.assertGreaterEqual(elapsed, 0.03)
            self.assertLess(elapsed, 0.25)
        finally:
            os.close(w_fd)

        # 4. Partial JSON on an open pipe that never closes: gives up within ~50ms.
        r_fd, w_fd = os.pipe()
        try:
            os.write(w_fd, b'{"session_id": "abc"')
            with os.fdopen(r_fd, "rb", buffering=0) as reader:
                t0 = time.monotonic()
                result = line.read_stdin_session(reader, timeout=0.05)
                elapsed = time.monotonic() - t0
            self.assertIsNone(result)
            self.assertLess(elapsed, 0.25)
        finally:
            os.close(w_fd)

    def test_session_format_chinese_english_and_custom_placeholder(self):
        now = datetime(2026, 12, 9, 19, 5, tzinfo=ZoneInfo("Asia/Shanghai"))
        with_session = self._sample_data(
            cost_usd=63.57,
            top_share=0.70,
            delta_pct=None,
            session_cost_usd=1.20,
            session_cost_source="claude_code",
        )
        self.assertEqual(
            "本会话 $1.20 · 今日 $63.57 · Claude 70%",
            line.format_line(with_session, lang="zh", now=now, warn_usd=""),
        )
        self.assertEqual(
            "session $1.20 · today $63.57 · Claude 70%",
            line.format_line(with_session, lang="en", now=now, warn_usd=""),
        )

        with_delta = dict(with_session, delta_pct=-13.0)
        self.assertEqual(
            "本会话 $1.20 · 今日 $63.57 · Claude 70% · ↓13%",
            line.format_line(with_delta, lang="zh", now=now, warn_usd=""),
        )
        self.assertEqual(
            "session $1.20 · today $63.57 · Claude 70% · ↓13%",
            line.format_line(with_delta, lang="en", now=now, warn_usd=""),
        )

        # Custom --format {session_cost}
        self.assertEqual(
            "$1.20 / $63.57",
            line.format_line(with_session, fmt="{session_cost} / {cost}", now=now, warn_usd=""),
        )
        tiny = dict(with_session, session_cost_usd=0.004)
        self.assertEqual(
            "<$0.01",
            line.format_line(tiny, fmt="{session_cost}", now=now, warn_usd=""),
        )
        no_session = self._sample_data(cost_usd=63.57, top_share=0.70, delta_pct=-13.0)
        self.assertEqual(
            "—",
            line.format_line(no_session, fmt="{session_cost}", now=now, warn_usd=""),
        )
        # Without session data, default output is completely unchanged.
        self.assertEqual(
            "$63.57 今日 · Claude 70% · ↓13%",
            line.format_line(no_session, lang="zh", now=now, warn_usd=""),
        )
        self.assertEqual(
            "$63.57 today · Claude 70% · ↓13%",
            line.format_line(no_session, lang="en", now=now, warn_usd=""),
        )

    def test_stdin_session_prefers_claude_cost_and_never_reads_transcript_path(self):
        import os
        import threading
        from datetime import timezone
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        fresh_ts = datetime.now(timezone.utc).isoformat(timespec="seconds")
        sample = self._sample_data(
            cost_usd=63.57, top_share=0.70, delta_pct=None, generated_at=fresh_ts,
        )
        encoded = json.dumps(sample, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        seen_paths = []

        class StubHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                seen_paths.append(self.path)
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(encoded)))
                self.end_headers()
                self.wfile.write(encoded)

            def log_message(self, *args):
                return

        server = ThreadingHTTPServer(("127.0.0.1", 0), StubHandler)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        thread.start()
        stdin_payload = json.dumps({
            "session_id": "420c9207-5fd1-4456-abd0-e14456ee16ba",
            "transcript_path": "/definitely/must/not/be/opened.jsonl",
            "cost": {"total_cost_usd": 1.20},
        })
        try:
            with mock.patch.dict(os.environ, {"TOKENS_LINE_WARN_USD": ""}), \
                    mock.patch("builtins.open", side_effect=AssertionError("must never open transcript_path")):
                stdout_zh = io.StringIO()
                with mock.patch("sys.stdout", stdout_zh), mock.patch("sys.stdin", io.StringIO(stdin_payload)):
                    rc = cli.main(["line", "--port", str(server.server_port), "--lang", "zh", "--stdin-session"])
                self.assertEqual(0, rc)
                self.assertEqual("本会话 $1.20 · 今日 $63.57 · Claude 70%", stdout_zh.getvalue().strip())

                stdout_en = io.StringIO()
                with mock.patch("sys.stdout", stdout_en), mock.patch("sys.stdin", io.StringIO(stdin_payload)):
                    rc = cli.main(["line", "--port", str(server.server_port), "--lang", "en", "--stdin-session"])
                self.assertEqual(0, rc)
                self.assertEqual("session $1.20 · today $63.57 · Claude 70%", stdout_en.getvalue().strip())

                stdout_json = io.StringIO()
                with mock.patch("sys.stdout", stdout_json), mock.patch("sys.stdin", io.StringIO(stdin_payload)):
                    rc = cli.main(["line", "--port", str(server.server_port), "--stdin-session", "--json"])
                self.assertEqual(0, rc)
                parsed = json.loads(stdout_json.getvalue())
                self.assertAlmostEqual(1.20, parsed["session_cost_usd"], places=4)
                self.assertEqual("claude_code", parsed["session_cost_source"])

                stdout_fmt = io.StringIO()
                with mock.patch("sys.stdout", stdout_fmt), mock.patch("sys.stdin", io.StringIO(stdin_payload)):
                    rc = cli.main([
                        "line", "--port", str(server.server_port),
                        "--stdin-session", "--format", "{session_cost}",
                    ])
                self.assertEqual(0, rc)
                self.assertEqual("$1.20", stdout_fmt.getvalue().strip())
        finally:
            server.shutdown()
            server.server_close()
            thread.join(5)

        # Since Claude Code already reported total_cost_usd, no ?session= query was needed.
        self.assertTrue(all(p == "/api/line" for p in seen_paths), seen_paths)

    def test_stdin_session_id_only_queries_endpoint_and_ignores_invalid_ids(self):
        import os
        import threading
        from datetime import timezone
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        seen_paths = []
        fresh_ts = datetime.now(timezone.utc).isoformat(timespec="seconds")
        base = self._sample_data(
            cost_usd=10.0, top_share=0.5, delta_pct=None, generated_at=fresh_ts,
        )

        class SessionHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                seen_paths.append(self.path)
                payload = dict(base)
                if self.path == "/api/line?session=sess_ok-1.0":
                    payload["session_cost_usd"] = 2.50
                    payload["session_cost_source"] = "tokens"
                elif self.path.startswith("/api/line?session="):
                    payload["session_cost_usd"] = None
                    payload["session_cost_source"] = None
                encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(encoded)))
                self.end_headers()
                self.wfile.write(encoded)

            def log_message(self, *args):
                return

        server = ThreadingHTTPServer(("127.0.0.1", 0), SessionHandler)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        thread.start()
        try:
            with mock.patch.dict(os.environ, {"TOKENS_LINE_WARN_USD": ""}):
                # Valid session_id without cost -> queries /api/line?session=sess_ok-1.0
                stdout = io.StringIO()
                stdin_data = json.dumps({"session_id": "sess_ok-1.0"})
                with mock.patch("sys.stdout", stdout), mock.patch("sys.stdin", io.StringIO(stdin_data)):
                    rc = cli.main(["line", "--port", str(server.server_port), "--lang", "zh", "--stdin-session"])
                self.assertEqual(0, rc)
                self.assertEqual("本会话 $2.50 · 今日 $10.00 · Claude 50%", stdout.getvalue().strip())
                self.assertEqual("/api/line?session=sess_ok-1.0", seen_paths[-1])

                # Unknown session_id -> server returns null -> omits session segment
                stdout = io.StringIO()
                stdin_unknown = json.dumps({"session_id": "sess-missing"})
                with mock.patch("sys.stdout", stdout), mock.patch("sys.stdin", io.StringIO(stdin_unknown)):
                    rc = cli.main(["line", "--port", str(server.server_port), "--lang", "zh", "--stdin-session"])
                self.assertEqual(0, rc)
                self.assertEqual("$10.00 今日 · Claude 50%", stdout.getvalue().strip())
                self.assertEqual("/api/line?session=sess-missing", seen_paths[-1])

                # Invalid session IDs are ignored client-side (no ?session= sent at all)
                invalid_ids = [
                    "",
                    "..",
                    ".",
                    "../etc/passwd",
                    "bad/slash",
                    "bad space",
                    "bad?query=1",
                    "bad\nnewline",
                    "x" * 129,
                    12345,
                ]
                for bad_id in invalid_ids:
                    with self.subTest(bad_id=bad_id):
                        stdout = io.StringIO()
                        raw = json.dumps({"session_id": bad_id})
                        with mock.patch("sys.stdout", stdout), mock.patch("sys.stdin", io.StringIO(raw)):
                            rc = cli.main(["line", "--port", str(server.server_port), "--lang", "en", "--stdin-session"])
                        self.assertEqual(0, rc)
                        self.assertEqual("$10.00 today · Claude 50%", stdout.getvalue().strip())
                        self.assertEqual("/api/line", seen_paths[-1])
        finally:
            server.shutdown()
            server.server_close()
            thread.join(5)

    def test_stdin_session_fast_path_never_imports_heavy_modules(self):
        import os
        import subprocess

        port = self._closed_port()
        env = os.environ.copy()
        env["PYTHONPATH"] = str(SRC)
        probe = (
            "import sys; from tokens_cli import cli; "
            f"rc = cli.main(['line', '--port', '{port}', '--lang', 'en', '--stdin-session']); "
            "heavy = [m for m in ('tokens_cli.readers', 'tokens_cli.outcomes', "
            "'tokens_cli.live_dashboard', 'tokens_cli.doctor', 'tokens_cli.quota') "
            "if m in sys.modules]; "
            "assert rc == 0 and not heavy, (rc, heavy)"
        )
        proc = subprocess.run(
            [sys.executable, "-c", probe],
            input='{"session_id":"sess-1","cost":{"total_cost_usd":1.5}}',
            env=env, capture_output=True, text=True, check=False,
        )
        self.assertEqual(0, proc.returncode, proc.stderr)
        self.assertEqual("tokens: —", proc.stdout.strip())


class RelativeDateTests(unittest.TestCase):
    def setUp(self):
        self.output = config.OUT_DIR
        self.summary = config.SESSION_SUMMARY_FILE
        self.timezone = config.TZ

    def tearDown(self):
        config.OUT_DIR = self.output
        config.SESSION_SUMMARY_FILE = self.summary
        config.TZ = self.timezone

    def test_every_supported_format_and_case_insensitivity(self):
        # 2026-07-15 is a Wednesday.
        today = date(2026, 7, 15)
        cases = [
            ("2026-07-01", "since", date(2026, 7, 1)),
            ("2026-07-01", "until", date(2026, 7, 1)),
            ("2026-07", "since", date(2026, 7, 1)),
            ("2026-07", "until", date(2026, 7, 31)),
            ("2026-02", "until", date(2026, 2, 28)),
            ("2024-02", "until", date(2024, 2, 29)),
            ("today", "since", date(2026, 7, 15)),
            ("TODAY", "until", date(2026, 7, 15)),
            ("  Today ", "since", date(2026, 7, 15)),
            ("yesterday", "since", date(2026, 7, 14)),
            ("Yesterday", "until", date(2026, 7, 14)),
            ("1d", "since", date(2026, 7, 15)),
            ("7d", "since", date(2026, 7, 9)),
            ("7D", "until", date(2026, 7, 9)),
            ("1w", "since", date(2026, 7, 9)),
            ("2W", "since", date(2026, 7, 2)),
            ("1m", "since", date(2026, 6, 15)),
            ("3M", "since", date(2026, 4, 15)),
            ("this-week", "since", date(2026, 7, 13)),
            ("THIS-WEEK", "until", date(2026, 7, 19)),
            ("last-week", "since", date(2026, 7, 6)),
            ("Last-Week", "until", date(2026, 7, 12)),
            ("this-month", "since", date(2026, 7, 1)),
            ("THIS-MONTH", "until", date(2026, 7, 31)),
            ("last-month", "since", date(2026, 6, 1)),
            ("Last-Month", "until", date(2026, 6, 30)),
        ]
        for text, bound, expected in cases:
            with self.subTest(text=text, bound=bound):
                self.assertEqual(expected, cli.parse_relative_date(text, today, bound=bound))

        # Default bound is "since".
        self.assertEqual(date(2026, 7, 1), cli.parse_relative_date("this-month", today))
        # datetime anchor is normalized to a plain date.
        dt_today = datetime(2026, 7, 15, 14, 30, tzinfo=timezone.utc)
        parsed = cli.parse_relative_date("today", dt_today)
        self.assertIs(type(parsed), date)
        self.assertEqual(date(2026, 7, 15), parsed)

    def test_month_end_clamping(self):
        self.assertEqual(date(2026, 2, 28), cli.parse_relative_date("1m", date(2026, 3, 31)))
        self.assertEqual(date(2024, 2, 29), cli.parse_relative_date("1m", date(2024, 3, 31)))
        self.assertEqual(date(2026, 4, 30), cli.parse_relative_date("1m", date(2026, 5, 31)))
        self.assertEqual(date(2023, 2, 28), cli.parse_relative_date("12m", date(2024, 2, 29)))

    def test_cross_year_boundaries(self):
        # 2026-01-01 is a Thursday.
        new_year = date(2026, 1, 1)
        self.assertEqual(date(2025, 12, 31), cli.parse_relative_date("yesterday", new_year))
        self.assertEqual(date(2025, 12, 26), cli.parse_relative_date("7d", new_year))
        self.assertEqual(date(2025, 12, 26), cli.parse_relative_date("1w", new_year))
        self.assertEqual(date(2025, 12, 1), cli.parse_relative_date("1m", new_year))
        self.assertEqual(date(2025, 10, 1), cli.parse_relative_date("3m", new_year))
        self.assertEqual(date(2025, 12, 29), cli.parse_relative_date("this-week", new_year, bound="since"))
        self.assertEqual(date(2026, 1, 4), cli.parse_relative_date("this-week", new_year, bound="until"))
        self.assertEqual(date(2025, 12, 22), cli.parse_relative_date("last-week", new_year, bound="since"))
        self.assertEqual(date(2025, 12, 28), cli.parse_relative_date("last-week", new_year, bound="until"))
        self.assertEqual(date(2025, 12, 1), cli.parse_relative_date("last-month", new_year, bound="since"))
        self.assertEqual(date(2025, 12, 31), cli.parse_relative_date("last-month", new_year, bound="until"))

        # 2026-12-31 is a Thursday; its Sunday falls in 2027.
        year_end = date(2026, 12, 31)
        self.assertEqual(date(2026, 12, 28), cli.parse_relative_date("this-week", year_end, bound="since"))
        self.assertEqual(date(2027, 1, 3), cli.parse_relative_date("this-week", year_end, bound="until"))

    def test_chinese_aliases_start_and_end_bounds(self):
        today = date(2026, 7, 15)
        cases = [
            ("今天", "since", date(2026, 7, 15)),
            ("今天", "until", date(2026, 7, 15)),
            ("昨天", "since", date(2026, 7, 14)),
            ("昨天", "until", date(2026, 7, 14)),
            ("本周", "since", date(2026, 7, 13)),
            ("本周", "until", date(2026, 7, 19)),
            ("上周", "since", date(2026, 7, 6)),
            ("上周", "until", date(2026, 7, 12)),
            ("本月", "since", date(2026, 7, 1)),
            ("本月", "until", date(2026, 7, 31)),
            ("上月", "since", date(2026, 6, 1)),
            ("上月", "until", date(2026, 6, 30)),
        ]
        for alias, bound, expected in cases:
            with self.subTest(alias=alias, bound=bound):
                self.assertEqual(expected, cli.parse_relative_date(alias, today, bound=bound))

    def test_since_and_until_resolution_through_cli(self):
        class _FixedDatetime(datetime):
            @classmethod
            def now(cls, tz=None):
                fixed = datetime(2026, 7, 15, 10, 0, tzinfo=timezone.utc)
                return fixed.astimezone(tz) if tz is not None else fixed

        with mock.patch("tokens_cli.cli.datetime", _FixedDatetime), \
                mock.patch("tokens_cli.cli.source_registry.resolve", return_value=(["claude"], [], [], False)), \
                mock.patch("tokens_cli.cli.readers.read_all", return_value=[{"date": "2026-07-01"}]), \
                mock.patch("tokens_cli.cli.report_dashboard.write_dashboard", return_value="/tmp/d.html") as write_dash:
            rc = cli.main(["dashboard", "--timezone", "UTC", "--since", "last-month", "--until", "last-month"])
            self.assertEqual(0, rc)
            self.assertEqual("2026-06-01", write_dash.call_args.kwargs["since"])
            self.assertEqual("2026-06-30", write_dash.call_args.kwargs["until"])

            write_dash.reset_mock()
            rc = cli.main(["dashboard", "--timezone", "UTC", "--since", "2026-02", "--until", "2026-02"])
            self.assertEqual(0, rc)
            self.assertEqual("2026-02-01", write_dash.call_args.kwargs["since"])
            self.assertEqual("2026-02-28", write_dash.call_args.kwargs["until"])

            write_dash.reset_mock()
            rc = cli.main(["dashboard", "--timezone", "UTC", "--since", "本月", "--until", "本月"])
            self.assertEqual(0, rc)
            self.assertEqual("2026-07-01", write_dash.call_args.kwargs["since"])
            self.assertEqual("2026-07-31", write_dash.call_args.kwargs["until"])

            # Inverted relative range is rejected.
            stderr = io.StringIO()
            with mock.patch("sys.stderr", stderr), self.assertRaises(SystemExit) as caught:
                cli.main(["dashboard", "--timezone", "UTC", "--since", "this-month", "--until", "last-month"])
            self.assertEqual(2, caught.exception.code)
            self.assertIn("--since must not be after --until", stderr.getvalue())

    def test_today_follows_effective_timezone(self):
        def make_clock(fixed_utc):
            class _FixedDatetime(datetime):
                @classmethod
                def now(cls, tz=None):
                    return fixed_utc.astimezone(tz) if tz is not None else fixed_utc
            return _FixedDatetime

        # 2026-07-01 18:00 UTC is already 2026-07-02 02:00 in Asia/Shanghai.
        shanghai_ahead = datetime(2026, 7, 1, 18, 0, tzinfo=timezone.utc)
        with mock.patch("tokens_cli.cli.datetime", make_clock(shanghai_ahead)), \
                mock.patch("tokens_cli.cli.source_registry.resolve", return_value=(["claude"], [], [], False)), \
                mock.patch("tokens_cli.cli.readers.read_all", return_value=[{"date": "2026-07-01"}]), \
                mock.patch("tokens_cli.cli.report_dashboard.write_dashboard", return_value="/tmp/d.html") as write_dash:
            config.set_timezone("UTC")
            self.assertEqual(0, cli.main(["dashboard", "--since", "today"]))
            self.assertEqual("2026-07-01", write_dash.call_args.kwargs["since"])

            # --timezone overrides config.TZ before --since is parsed.
            write_dash.reset_mock()
            self.assertEqual(0, cli.main(["dashboard", "--since", "today", "--timezone", "Asia/Shanghai"]))
            self.assertEqual("2026-07-02", write_dash.call_args.kwargs["since"])

            # And --timezone UTC switches back even when config.TZ was Asia/Shanghai.
            write_dash.reset_mock()
            self.assertEqual(0, cli.main(["dashboard", "--since", "7d", "--timezone", "UTC"]))
            self.assertEqual("2026-06-25", write_dash.call_args.kwargs["since"])

        # 2026-07-02 02:00 UTC is still 2026-07-01 19:00 in America/Los_Angeles.
        utc_ahead = datetime(2026, 7, 2, 2, 0, tzinfo=timezone.utc)
        with mock.patch("tokens_cli.cli.datetime", make_clock(utc_ahead)), \
                mock.patch("tokens_cli.cli.source_registry.resolve", return_value=(["claude"], [], [], False)), \
                mock.patch("tokens_cli.cli.readers.read_all", return_value=[{"date": "2026-07-01"}]), \
                mock.patch("tokens_cli.cli.report_dashboard.write_dashboard", return_value="/tmp/d.html") as write_dash:
            config.set_timezone("America/Los_Angeles")
            self.assertEqual(0, cli.main(["dashboard", "--since", "today"]))
            self.assertEqual("2026-07-01", write_dash.call_args.kwargs["since"])

            write_dash.reset_mock()
            self.assertEqual(0, cli.main(["dashboard", "--since", "today", "--timezone", "UTC"]))
            self.assertEqual("2026-07-02", write_dash.call_args.kwargs["since"])

        # Month-end timezone boundary: 2026-06-30 18:00 UTC is 2026-07-01 02:00 Asia/Shanghai.
        month_boundary = datetime(2026, 6, 30, 18, 0, tzinfo=timezone.utc)
        with mock.patch("tokens_cli.cli.datetime", make_clock(month_boundary)), \
                mock.patch("tokens_cli.cli.source_registry.resolve", return_value=(["claude"], [], [], False)), \
                mock.patch("tokens_cli.cli.readers.read_all", return_value=[{"date": "2026-06-30"}]), \
                mock.patch("tokens_cli.cli.report_dashboard.write_dashboard", return_value="/tmp/d.html") as write_dash:
            config.set_timezone("UTC")
            self.assertEqual(0, cli.main(["dashboard", "--since", "yesterday", "--until", "本月"]))
            self.assertEqual("2026-06-29", write_dash.call_args.kwargs["since"])
            self.assertEqual("2026-06-30", write_dash.call_args.kwargs["until"])

            write_dash.reset_mock()
            self.assertEqual(0, cli.main(["dashboard", "--since", "本月", "--until", "本月"]))
            self.assertEqual("2026-06-01", write_dash.call_args.kwargs["since"])
            self.assertEqual("2026-06-30", write_dash.call_args.kwargs["until"])

            write_dash.reset_mock()
            self.assertEqual(0, cli.main(["dashboard", "--timezone", "Asia/Shanghai", "--since", "yesterday", "--until", "yesterday"]))
            self.assertEqual("2026-06-30", write_dash.call_args.kwargs["since"])
            self.assertEqual("2026-06-30", write_dash.call_args.kwargs["until"])

            write_dash.reset_mock()
            self.assertEqual(0, cli.main(["dashboard", "--timezone", "Asia/Shanghai", "--since", "本月", "--until", "本月"]))
            self.assertEqual("2026-07-01", write_dash.call_args.kwargs["since"])
            self.assertEqual("2026-07-31", write_dash.call_args.kwargs["until"])

    def test_leap_year_relative_and_invalid_dates(self):
        self.assertEqual(date(2024, 2, 29), cli.parse_relative_date("yesterday", date(2024, 3, 1)))
        self.assertEqual(date(2026, 2, 28), cli.parse_relative_date("yesterday", date(2026, 3, 1)))
        self.assertEqual(date(2024, 2, 29), cli.parse_relative_date("last-month", date(2024, 3, 15), bound="until"))
        self.assertEqual(date(2026, 2, 28), cli.parse_relative_date("last-month", date(2026, 3, 15), bound="until"))
        self.assertEqual(date(2024, 2, 29), cli.parse_relative_date("this-month", date(2024, 2, 10), bound="until"))
        with self.assertRaises(ValueError):
            cli.parse_relative_date("2026-02-29", date(2026, 7, 15))

    def test_invalid_inputs_and_error_message_list_supported_formats(self):
        today = date(2026, 7, 15)
        for bad in ("", "   ", "not-a-date", "0d", "0w", "0m", "-7d", "+7d",
                    "2026-13", "2026-00", "2026-02-29", "2026-02-30", "999999999d", "99999m", "7x"):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    cli.parse_relative_date(bad, today)

        for flag in ("--since", "--until"):
            with self.subTest(flag=flag):
                stderr = io.StringIO()
                with mock.patch("sys.stderr", stderr), self.assertRaises(SystemExit) as caught:
                    cli.main(["day", flag, "bad-value"])
                self.assertEqual(2, caught.exception.code)
                message = stderr.getvalue()
                self.assertIn(f"{flag} must be", message)
                for token in (
                    "YYYY-MM-DD", "YYYY-MM", "today", "yesterday", "7d", "2w", "3m",
                    "this-week", "last-week", "this-month", "last-month",
                    "今天", "昨天", "本周", "上周", "本月", "上月",
                ):
                    self.assertIn(token, message)

    def test_help_and_docs_describe_relative_dates(self):
        help_text = cli.build_parser().format_help()
        for token in ("YYYY-MM-DD", "YYYY-MM", "today", "yesterday", "7d", "this-week", "last-month", "本月"):
            self.assertIn(token, help_text)
        for rel in ("docs/cli.html", "docs/zh/cli.html"):
            doc = (ROOT / rel).read_text(encoding="utf-8")
            with self.subTest(doc=rel):
                for token in ("YYYY-MM", "today", "yesterday", "7d", "this-week", "last-month", "本月"):
                    self.assertIn(token, doc)


if __name__ == "__main__":
    unittest.main()
