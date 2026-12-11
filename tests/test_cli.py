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
                        line, readers, report_html, report_term, top)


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


class TopCliTests(unittest.TestCase):
    """Tests for `tokens top`: ranking, shares, limits, unpriced, midnight slicing, anonymize, JSON, i18n."""

    _RATES = {
        "model-alpha": [Decimal("10"), Decimal("30"), Decimal("1"), Decimal("12.50"), None],
        "model-beta": [Decimal("2"), Decimal("10"), Decimal("0.20"), None, None],
        "model-free": [Decimal("0"), Decimal("0"), Decimal("0"), Decimal("0"), Decimal("0")],
    }

    def setUp(self):
        self._orig_tz = config.TZ
        config.TZ = ZoneInfo("UTC")

    def tearDown(self):
        config.TZ = self._orig_tz

    def _rec(
        self,
        *,
        session="11111111-aaaa-bbbb-cccc-000000000001",
        native_session=None,
        source="claude",
        model="model-alpha",
        ts="2026-12-11T10:00:00+00:00",
        date_str=None,
        cwd="/synthetic/work/my-app",
        inp=0,
        outp=0,
        cache_read=0,
        cache_write=0,
        thoughts=0,
        uncertain=False,
        extra=None,
    ):
        total = inp + outp + cache_read + cache_write + thoughts
        billing = {
            "v": 1,
            "parts": [0, 0, 0, 0, 0] if uncertain else [inp, outp, cache_read, cache_write, thoughts],
            "uncertain": uncertain,
        }
        record = {
            "source": source,
            "ts": ts,
            "date": date_str if date_str is not None else ts[:10],
            "model": model,
            "input": inp,
            "output": outp,
            "cache_read": cache_read,
            "cache_write": cache_write,
            "total": total,
            "session": session,
            "cwd": cwd,
            "billing": billing,
        }
        if native_session is not None:
            record["native_session"] = native_session
        if extra:
            record.update(extra)
        return record

    def test_ranking_shares_and_codex_native_session(self):
        records = [
            # Session A: 1M input ($10) + 1M cache_read ($1) = $11.00, cache_read 50%
            self._rec(
                session="aaaaaaaa-1111-2222-3333-444444444444",
                source="claude",
                model="model-alpha",
                ts="2026-12-11T14:02:00Z",
                cwd="/synthetic/projects/billing-core/",
                inp=1_000_000,
                cache_read=1_000_000,
            ),
            # Session B: 2M input ($20) + 0 cache_read -> $20.00 (rank 1, low cache)
            self._rec(
                session="bbbbbbbb-1111-2222-3333-444444444444",
                source="claude",
                model="model-alpha",
                ts="2026-12-11T09:15:00Z",
                cwd="/synthetic/projects/quiet-api",
                inp=1_000_000,
            ),
            self._rec(
                session="bbbbbbbb-1111-2222-3333-444444444444",
                source="claude",
                model="model-alpha",
                ts="2026-12-11T10:03:00Z",
                cwd="/synthetic/projects/quiet-api",
                inp=1_000_000,
            ),
            # Session C (Codex): session=None, native_session set, $9.00, no cwd
            self._rec(
                session=None,
                native_session="cccccccc-rollout-9999",
                source="codex",
                model="model-beta",
                ts="2026-12-11T11:20:00Z",
                cwd=None,
                inp=500_000,
                outp=800_000,
            ),
        ]
        with mock.patch("tokens_cli.outcomes._reference_rates", return_value=self._RATES):
            report = top.build_top(records, today=date(2026, 12, 11))

        self.assertEqual(top.TOP_SCHEMA, report["schema"])
        self.assertEqual(3, report["totals"]["sessions"])
        self.assertEqual(3, report["totals"]["shown"])
        self.assertAlmostEqual(40.0, report["totals"]["cost_usd"], places=6)
        self.assertAlmostEqual(1.0, report["totals"]["top_share"], places=6)

        rows = report["sessions"]
        self.assertEqual(["bbbbbbbb", "aaaaaaaa", "cccccccc"], [r["session"] for r in rows])
        self.assertEqual([1, 2, 3], [r["rank"] for r in rows])

        self.assertAlmostEqual(20.0, rows[0]["cost_usd"], places=6)
        self.assertAlmostEqual(0.5, rows[0]["cost_share"], places=6)
        self.assertEqual("quiet-api", rows[0]["project"])
        self.assertEqual("09:15–10:03", rows[0]["time_span"])
        self.assertTrue(rows[0]["low_cache_read"])

        self.assertAlmostEqual(11.0, rows[1]["cost_usd"], places=6)
        self.assertAlmostEqual(0.275, rows[1]["cost_share"], places=6)
        self.assertEqual("billing-core", rows[1]["project"])
        self.assertFalse(rows[1]["low_cache_read"])

        self.assertEqual("codex", rows[2]["source"])
        self.assertEqual("Codex", rows[2]["source_label"])
        self.assertAlmostEqual(9.0, rows[2]["cost_usd"], places=6)
        self.assertAlmostEqual(0.225, rows[2]["cost_share"], places=6)
        self.assertIsNone(rows[2]["project"])

    def test_uses_real_reference_rates_without_duplicating_prices(self):
        records = [
            self._rec(
                session="realrate-0000-0000-0000-000000000001",
                source="codex",
                model="gpt-6.1-sol",
                ts="2026-12-11T08:00:00Z",
                inp=500_000,
                outp=200_000,
                cache_read=1_000_000,
            ),
        ]
        report = top.build_top(records, today=date(2026, 12, 11))
        self.assertAlmostEqual(3.10, report["totals"]["cost_usd"], places=6)
        self.assertAlmostEqual(3.10, report["sessions"][0]["cost_usd"], places=6)

    def test_limit_controls_rows_and_top_share(self):
        records = [
            self._rec(session=f"sess{i:04d}-ffff", ts=f"2026-12-11T1{i}:00:00Z", inp=cost * 100_000)
            for i, cost in enumerate((50, 25, 15, 10), 1)
        ]
        with mock.patch("tokens_cli.outcomes._reference_rates", return_value=self._RATES):
            report = top.build_top(records, limit=2, today=date(2026, 12, 11))

        self.assertEqual(4, report["totals"]["sessions"])
        self.assertEqual(2, report["totals"]["shown"])
        self.assertEqual(2, len(report["sessions"]))
        self.assertAlmostEqual(100.0, report["totals"]["cost_usd"], places=6)
        self.assertAlmostEqual(75.0, report["totals"]["top_cost_usd"], places=6)
        self.assertAlmostEqual(0.75, report["totals"]["top_share"], places=6)

        zh = top.format_report(report, lang="zh", color=False)
        en = top.format_report(report, lang="en", color=False)
        self.assertIn("前 2 个会话占今日花费 75%（共 4 个会话）", zh)
        self.assertIn("Top 2 sessions account for 75% of today's spend (4 sessions total)", en)

    def test_limit_one_english_singular(self):
        records = [
            self._rec(session="solo0001-aaaa", ts="2026-12-11T10:00:00Z", inp=1_000_000),
        ]
        with mock.patch("tokens_cli.outcomes._reference_rates", return_value=self._RATES):
            report = top.build_top(records, limit=1, today=date(2026, 12, 11))
        en = top.format_report(report, lang="en", color=False)
        self.assertIn("Top 1 session accounts for 100% of today's spend (1 session total)", en)

    def test_unpriced_tokens_summary_and_missing_component_rate(self):
        records = [
            self._rec(
                session="priced01-aaaa",
                model="model-alpha",
                ts="2026-12-11T09:00:00Z",
                inp=1_000_000,
            ),
            self._rec(
                session="unprice1-aaaa",
                model="mystery-v9-preview",
                ts="2026-12-11T10:00:00Z",
                inp=200_000,
                outp=50_000,
            ),
            self._rec(
                session="unprice2-aaaa",
                model="model-beta",
                ts="2026-12-11T11:00:00Z",
                inp=20_000,
                cache_write=10_000,
            ),
            self._rec(
                session="priced01-aaaa",
                model="model-alpha",
                ts="2026-12-11T11:30:00Z",
                inp=4_567,
                uncertain=True,
            ),
        ]
        with mock.patch("tokens_cli.outcomes._reference_rates", return_value=self._RATES):
            report = top.build_top(records, today=date(2026, 12, 11))

        self.assertAlmostEqual(10.0, report["totals"]["cost_usd"], places=6)
        self.assertEqual(284_567, report["totals"]["unpriced_tokens"])
        self.assertEqual(
            ["model-alpha", "model-beta", "mystery-v9-preview"],
            report["totals"]["unpriced_models"],
        )

        zh = top.format_report(report, lang="zh", color=False)
        en = top.format_report(report, lang="en", color=False)
        self.assertIn("另有 284,567 token 未估价", zh)
        self.assertIn("plus 284,567 unpriced tokens", en)
        self.assertIn("unprice1", zh)
        self.assertIn("—", zh)

    def test_cross_midnight_session_sliced_to_selected_range_and_timezone(self):
        records = [
            self._rec(
                session="midnight-session-full-id-9999",
                ts="2026-12-10T23:40:00+08:00",
                date_str="2026-12-10",
                inp=1_000_000,
            ),
            self._rec(
                session="midnight-session-full-id-9999",
                ts="2026-12-11T00:05:00+08:00",
                date_str="2026-12-11",
                inp=400_000,
            ),
            self._rec(
                session="midnight-session-full-id-9999",
                ts="2026-12-11T00:35:00+08:00",
                date_str="2026-12-11",
                inp=200_000,
            ),
        ]

        config.TZ = ZoneInfo("Asia/Shanghai")
        with mock.patch("tokens_cli.outcomes._reference_rates", return_value=self._RATES):
            day11 = top.build_top(records, since="2026-12-11", until="2026-12-11",
                                  today=date(2026, 12, 11))
            day10 = top.build_top(records, since="2026-12-10", until="2026-12-10",
                                  today=date(2026, 12, 11))
            both = top.build_top(records, since="2026-12-10", until="2026-12-11",
                                 today=date(2026, 12, 11))

        self.assertAlmostEqual(6.0, day11["sessions"][0]["cost_usd"], places=6)
        self.assertEqual(600_000, day11["sessions"][0]["tokens"])
        self.assertEqual("00:05–00:35", day11["sessions"][0]["time_span"])

        self.assertAlmostEqual(10.0, day10["sessions"][0]["cost_usd"], places=6)
        self.assertEqual(1_000_000, day10["sessions"][0]["tokens"])
        self.assertEqual("23:40–23:40", day10["sessions"][0]["time_span"])

        self.assertAlmostEqual(16.0, both["sessions"][0]["cost_usd"], places=6)
        self.assertEqual("12-10 23:40–12-11 00:35", both["sessions"][0]["time_span"])
        zh_range = top.format_report(both, lang="zh", color=False)
        self.assertIn("该时段花费", zh_range)
        self.assertIn("2026-12-10 ~ 2026-12-11", zh_range)

        config.TZ = ZoneInfo("UTC")
        with mock.patch("tokens_cli.outcomes._reference_rates", return_value=self._RATES):
            utc_day10 = top.build_top(records, since="2026-12-10", until="2026-12-10",
                                      today=date(2026, 12, 11))
            utc_day11 = top.build_top(records, since="2026-12-11", until="2026-12-11",
                                      today=date(2026, 12, 11))
        self.assertAlmostEqual(16.0, utc_day10["sessions"][0]["cost_usd"], places=6)
        self.assertEqual("15:40–16:35", utc_day10["sessions"][0]["time_span"])
        self.assertEqual([], utc_day11["sessions"])

    def test_anonymize_and_privacy_boundaries(self):
        secret_session = "deadbeef-1234-5678-9abc-secret999999"
        secret_project = "secret-client-repo"
        secret_cwd = f"/Users/alice/private/{secret_project}"
        canary = "CANARY_CONVERSATION_BODY_NEVER_SHOW"
        records = [
            self._rec(
                session=secret_session,
                ts="2026-12-11T10:00:00Z",
                cwd=secret_cwd,
                inp=1_000_000,
                extra={"prompt": canary, "title": canary},
            ),
            self._rec(
                session="cafebabe-0000-0000-0000-000000000002",
                ts="2026-12-11T11:00:00Z",
                cwd=secret_cwd + "/",
                inp=500_000,
            ),
            self._rec(
                session="01234567-0000-0000-0000-000000000003",
                ts="2026-12-11T12:00:00Z",
                cwd=None,
                inp=250_000,
            ),
        ]

        with mock.patch("tokens_cli.outcomes._reference_rates", return_value=self._RATES):
            plain = top.build_top(records, anonymize=False, today=date(2026, 12, 11))
            anon = top.build_top(records, anonymize=True, today=date(2026, 12, 11))

        plain_json = json.dumps(plain, ensure_ascii=False)
        plain_term = top.format_report(plain, lang="en", color=False)
        for blob in (plain_json, plain_term):
            self.assertIn("deadbeef", blob)
            self.assertIn(secret_project, blob)
            self.assertNotIn(secret_session, blob)
            self.assertNotIn("/Users/alice/private", blob)
            self.assertNotIn(canary, blob)

        self.assertTrue(anon["anonymized"])
        anon_rows = anon["sessions"]
        self.assertTrue(anon_rows[0]["project"].startswith("Project-"))
        self.assertEqual(anon_rows[0]["project"], anon_rows[1]["project"])
        self.assertIsNone(anon_rows[2]["project"])
        self.assertTrue(anon_rows[0]["session"].startswith("Session-"))
        self.assertNotEqual(anon_rows[0]["session"], anon_rows[1]["session"])

        anon_json = json.dumps(anon, ensure_ascii=False)
        anon_term = top.format_report(anon, lang="zh", color=False)
        for blob in (anon_json, anon_term):
            self.assertNotIn(secret_project, blob)
            self.assertNotIn("deadbeef", blob)
            self.assertNotIn("cafebabe", blob)
            self.assertNotIn("/Users/alice", blob)
            self.assertNotIn(canary, blob)

    def test_low_cache_read_color_hint_and_bilingual_empty(self):
        records = [
            self._rec(session="lowcache-1111", ts="2026-12-11T10:00:00Z", inp=900_000, cache_read=100_000),
            self._rec(session="hicache1-2222", ts="2026-12-11T11:00:00Z", inp=100_000, cache_read=900_000),
        ]
        with mock.patch("tokens_cli.outcomes._reference_rates", return_value=self._RATES):
            report = top.build_top(records, today=date(2026, 12, 11))
            empty = top.build_top([], today=date(2026, 12, 11))

        colored = top.format_report(report, lang="zh", color=True)
        self.assertIn(f"{top.YELLOW}", colored)
        self.assertIn("10.0%", colored)
        self.assertIn("90.0%", colored)

        plain = top.format_report(report, lang="zh", color=False)
        self.assertNotIn("\033[", plain)

        self.assertIn("范围内无会话数据", top.format_report(empty, lang="zh", color=False))
        self.assertIn("No sessions in range", top.format_report(empty, lang="en", color=False))

    def test_json_structure_and_cli_integration(self):
        records = [
            self._rec(
                session="json0001-aaaa-bbbb",
                source="claude",
                model="model-alpha",
                ts="2026-12-11T14:02:00Z",
                cwd="/synthetic/tokens",
                inp=500_000,
                cache_read=1_500_000,
            ),
        ]
        cli._ensure_cli_imports()
        stdout = io.StringIO()
        with mock.patch.object(cli.readers, "read_all", return_value=records), \
                mock.patch("tokens_cli.outcomes._reference_rates", return_value=self._RATES), \
                mock.patch("sys.stdout", stdout):
            rc = cli.main([
                "top", "--source", "claude", "--since", "2026-12-11",
                "--until", "2026-12-11", "--limit", "5", "--json",
            ])
        self.assertEqual(0, rc)
        payload = json.loads(stdout.getvalue())
        self.assertEqual(1, payload["schema"])
        self.assertEqual(5, payload["limit"])
        self.assertFalse(payload["anonymized"])
        self.assertEqual(
            {"since", "until", "is_today", "timezone"},
            set(payload["range"].keys()),
        )
        self.assertEqual(
            {
                "sessions", "shown", "cost_usd", "top_cost_usd", "top_share",
                "tokens", "cache_read", "cache_read_share",
                "unpriced_tokens", "unpriced_models",
            },
            set(payload["totals"].keys()),
        )
        self.assertEqual(1, len(payload["sessions"]))
        row = payload["sessions"][0]
        self.assertEqual(
            {
                "rank", "session", "source", "source_label", "model", "project",
                "cost_usd", "cost_share", "tokens", "cache_read",
                "cache_read_share", "low_cache_read", "unpriced_tokens",
                "calls", "start", "last", "time_span",
            },
            set(row.keys()),
        )
        self.assertEqual("json0001", row["session"])
        self.assertEqual("tokens", row["project"])

    def test_cli_flag_validation(self):
        for bad_args in (
            ["top", "--limit", "0"],
            ["top", "--limit", "-3"],
            ["day", "--limit", "5"],
        ):
            with self.subTest(args=bad_args), self.assertRaises(SystemExit) as caught:
                cli.main(bad_args)
            self.assertEqual(2, caught.exception.code)

    def test_lazy_loading_line_fast_path_does_not_import_top(self):
        import os
        import subprocess

        env = os.environ.copy()
        env["PYTHONPATH"] = str(SRC)
        probe = (
            "import sys; from tokens_cli import cli; "
            "assert 'tokens_cli.top' not in sys.modules; "
            "assert 'top' in cli._LAZY_MODULES"
        )
        proc = subprocess.run(
            [sys.executable, "-c", probe],
            env=env, capture_output=True, text=True, check=False,
        )
        self.assertEqual(0, proc.returncode, proc.stderr)

    def test_docs_include_top_section(self):
        for rel in ("docs/cli.html", "docs/zh/cli.html"):
            text = (ROOT / rel).read_text(encoding="utf-8")
            with self.subTest(doc=rel):
                self.assertIn('id="top"', text)
                self.assertIn("<code>top</code>", text)
                self.assertIn("<code>--limit N</code>", text)
                self.assertIn("tokens top", text)


if __name__ == "__main__":
    unittest.main()
