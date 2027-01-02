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
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"

import sys
sys.path.insert(0, str(SRC))

from tokens_cli import (cli, config, dashboard_payload, dashboard_wire, demo,
                        digest, doctor, export_cli, lang as lang_module, line,
                        outcomes, readers, report_html, report_term, service, top)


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

    def test_demo_payload_has_all_four_quota_states(self):
        from tokens_cli import live_snapshot

        first = demo.build_demo(today=date(2026, 9, 24))
        second = demo.build_demo(today=date(2026, 9, 24))
        self.assertEqual(first["quota"], second["quota"])

        with tempfile.TemporaryDirectory() as tmp:
            result = cli.main(["demo", "--output", tmp, "--timezone", "UTC"])
            self.assertEqual(0, result)
            html = (Path(tmp) / "dashboard-demo.html").read_text(encoding="utf-8")
        match = re.search(r"^const WIRE = (.*);$", html, re.MULTILINE)
        self.assertIsNotNone(match)
        payload = dashboard_wire.decode_payload(json.loads(match.group(1)))
        quota_block = payload["quota"]
        self.assertIsNotNone(quota_block)
        live_snapshot._quota_shape(quota_block, payload["source"],
                                   live_snapshot._timezone())
        entries = quota_block["entries"]
        by_source = {}
        for entry in entries:
            by_source.setdefault(entry["source"], []).append(entry)
        self.assertEqual({"codex", "claude", "antigravity", "gemini", "opencode"},
                         set(by_source))

        generated = datetime.fromisoformat(quota_block["generated_at"])
        self.assertEqual(["week"], [e["window"] for e in by_source["codex"]])
        claude = by_source["claude"]
        self.assertEqual(2, len(claude))
        self.assertEqual([("5h", 300, 82.0), ("week", 10080, 61.0)],
                         [(e["window"], e["window_minutes"], e["used_percent"])
                          for e in claude])
        for entry in claude:
            self.assertEqual("estimate", entry["signal"])
            self.assertEqual("current", entry["status"])

        agy = by_source["antigravity"]
        self.assertEqual(2, len(agy))
        self.assertEqual([("5h", 300, 38.0), ("week", 10080, 49.0)],
                         [(e["window"], e["window_minutes"], e["used_percent"])
                          for e in agy])
        for entry in agy:
            self.assertEqual("official", entry["signal"])
            self.assertEqual("current", entry["status"])
            self.assertEqual(generated - timedelta(minutes=2),
                             datetime.fromisoformat(entry["observed_at"]))

        gemini = by_source["gemini"][0]
        self.assertEqual("expired", gemini["status"])
        self.assertEqual(
            (generated - timedelta(days=2)).isoformat(), gemini["observed_at"])
        opencode = by_source["opencode"][0]
        self.assertEqual("none", opencode["signal"])
        self.assertEqual("unavailable", opencode["status"])

        # Four source states: official / estimate / expired / no signal.
        self.assertEqual(
            {"official", "estimate"},
            {e["signal"] for e in entries if e["status"] == "current"})
        self.assertTrue(any(e["status"] == "expired" for e in entries))
        self.assertTrue(any(e["signal"] == "none" for e in entries))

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
            language=lang_module.resolve_lang(),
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
        attribution = {"days": 30, "since": "2026-11-10", "until": "2026-12-09",
                       "timezone": "UTC", "totals": {"sessions": 0, "tokens": 0},
                       "sources": [], "no_cwd_model_count": 0, "no_cwd_models": [],
                       "undetermined_reasons": {}}
        with mock.patch("tokens_cli.cli.doctor.collect", return_value=report) as collect, \
                mock.patch("tokens_cli.cli.readers.read_all", return_value=[]) as read_all, \
                mock.patch("tokens_cli.cli.doctor.collect_pricing_coverage",
                           return_value=coverage) as collect_coverage, \
                mock.patch("tokens_cli.cli.doctor.collect_attribution_coverage",
                           return_value=attribution) as collect_attribution, \
                mock.patch("tokens_cli.cli.doctor.print_report") as print_report, \
                mock.patch("tokens_cli.cli.doctor.print_pricing_coverage") as print_coverage, \
                mock.patch("tokens_cli.cli.doctor.print_attribution_coverage") as print_attribution:
            result = cli.main(["doctor"])
        self.assertEqual(0, result)
        collect.assert_called_once_with(sources=["claude"])
        read_all.assert_called_once_with(sources=["claude"], use_cache=True)
        collect_coverage.assert_called_once()
        collect_attribution.assert_called_once()
        print_report.assert_called_once_with(report, lang="en")
        print_coverage.assert_called_once_with(coverage, lang="en")
        print_attribution.assert_called_once_with(attribution, lang="en")

    def test_incomplete_collection_still_prints_the_environment_report(self):
        report = {"sources": []}
        stderr = io.StringIO()
        with mock.patch("tokens_cli.cli.doctor.collect", return_value=report), \
                mock.patch("tokens_cli.cli.readers.read_all", return_value=[]), \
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
                mock.patch("tokens_cli.cli.readers.read_all", return_value=[]), \
                mock.patch("tokens_cli.cli.doctor.collect_pricing_coverage",
                           side_effect=readers.CollectionIncompleteError("claude", "unsafe_file")), \
                mock.patch("sys.stdout", stdout), mock.patch("sys.stderr", stderr):
            result = cli.main(["doctor", "--json", "--source", "claude"])
        self.assertEqual(1, result)
        payload = json.loads(stdout.getvalue())
        self.assertIsNone(payload["pricing_coverage"])
        self.assertEqual("incomplete_collection", payload["pricing_coverage_error"])
        self.assertIsNone(payload["attribution_coverage"])
        self.assertEqual("incomplete_collection", payload["attribution_coverage_error"])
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

        for row in records:
            billing = row["billing"]
            self.assertFalse(billing["uncertain"], row["model"])
            self.assertEqual(row["total"], sum(billing["parts"]), row["model"])

        opencode = [row for row in records if row["source"] == "opencode"]
        self.assertTrue(opencode)
        self.assertEqual({"deepseek-v4.1-flash", "kimi-k3"},
                         {row["model"] for row in opencode})
        for row in opencode:
            billing = row["billing"]
            if row["model"] == "deepseek-v4.1-flash":
                # output keeps reasoning while billing lists it as thoughts.
                self.assertEqual(0, row["cache_write"])
                self.assertGreater(billing["parts"][4], 0)
                self.assertGreater(row["output"], billing["parts"][1])
            else:
                # kimi-k3 has no official thoughts rate; keep thoughts at 0.
                self.assertEqual(0, billing["parts"][4])
                self.assertEqual(row["output"], billing["parts"][1])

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
        self.assertIn("kimi-k3", payload["models"])
        published_models = set(payload["models"]) | {
            name
            for row in payload.get("other_models", [])
            for name in row["models"]
        }
        self.assertIn("deepseek-v4.1-flash", published_models)
        opencode_cost_models = {
            entry["model"]
            for entry in payload["cost"]["models"]
            if entry["source"] == "opencode"
        }
        self.assertEqual({"deepseek-v4.1-flash", "kimi-k3"}, opencode_cost_models)

    def test_demo_language_flag_and_defaults_control_html_and_stdout(self):
        cases = [
            ("explicit_en_overrides_zh_locale", {"LANG": "zh_CN.UTF-8"}, ["--lang", "en"], "en"),
            ("explicit_zh_overrides_en_locale", {"LANG": "en_US.UTF-8"}, ["--lang", "zh"], "zh"),
            ("env_tokens_lang_zh_overrides_en_locale",
             {"LANG": "en_US.UTF-8", "TOKENS_LANG": "zh"}, [], "zh"),
            ("env_tokens_lang_en_overrides_zh_locale",
             {"LANG": "zh_CN.UTF-8", "TOKENS_LANG": "en"}, [], "en"),
            ("locale_zh_default", {"LANG": "zh_CN.UTF-8"}, [], "zh"),
            ("locale_c_default_en", {"LANG": "C"}, [], "en"),
        ]
        for label, env, extra_args, expected_lang in cases:
            with self.subTest(case=label), tempfile.TemporaryDirectory() as tmp:
                stdout = io.StringIO()
                out_dir = os.path.join(tmp, "out")
                home_dir = os.path.join(tmp, "home")
                os.makedirs(home_dir, exist_ok=True)
                run_env = {"HOME": home_dir, **env}
                with mock.patch.dict("os.environ", run_env, clear=True), \
                        mock.patch("sys.stdout", stdout):
                    result = cli.main(["demo", "--output", out_dir, "--timezone", "UTC", *extra_args])
                self.assertEqual(0, result)
                html_path = Path(out_dir) / "dashboard-demo.html"
                html = html_path.read_text(encoding="utf-8")
                expected_tag = "<html lang=zh-CN>" if expected_lang == "zh" else "<html lang=en>"
                self.assertIn(expected_tag, html)
                # Browser-persisted language preference remains intact.
                self.assertIn("localStorage.getItem('tk-lang')", html)
                text = stdout.getvalue()
                if expected_lang == "zh":
                    self.assertIn(f"合成演示 Dashboard：{html_path}", text)
                    self.assertIn("仅使用生成的示例数据，未读取任何本机 AI CLI 日志。", text)
                    self.assertNotIn("Synthetic demo Dashboard:", text)
                else:
                    self.assertIn(f"Synthetic demo Dashboard: {html_path}", text)
                    self.assertIn("Uses generated sample data only; no local AI CLI logs were read.", text)
                    self.assertNotIn("合成演示 Dashboard：", text)

    def test_static_dashboard_language_flag_and_defaults_control_html(self):
        records = [{
            "source": "claude",
            "ts": "2026-07-01T12:00:00+00:00",
            "date": "2026-07-01",
            "model": "claude-sonnet-4-5",
            "input": 100,
            "output": 50,
            "cache_read": 0,
            "cache_write": 0,
            "total": 150,
            "session": "ses-1",
            "cwd": "/synthetic/project-a",
        }]
        cases = [
            ("dashboard_explicit_en", ["dashboard", "--lang", "en"], {"LANG": "zh_CN.UTF-8"}, "en"),
            ("dashboard_explicit_zh", ["dashboard", "--lang", "zh"], {"LANG": "en_US.UTF-8"}, "zh"),
            ("flag_explicit_en", ["--dashboard", "--lang", "en"], {"LANG": "zh_CN.UTF-8"}, "en"),
            ("flag_explicit_zh", ["--dashboard", "--lang", "zh"], {"LANG": "en_US.UTF-8"}, "zh"),
            ("dashboard_env_tokens_lang_zh", ["dashboard"],
             {"LANG": "en_US.UTF-8", "TOKENS_LANG": "zh"}, "zh"),
            ("dashboard_env_tokens_lang_en", ["dashboard"],
             {"LANG": "zh_CN.UTF-8", "TOKENS_LANG": "en"}, "en"),
            ("dashboard_locale_zh_default", ["dashboard"], {"LANG": "zh_CN.UTF-8"}, "zh"),
            ("dashboard_locale_c_default_en", ["dashboard"], {"LANG": "C"}, "en"),
        ]
        for label, base_args, env, expected_lang in cases:
            with self.subTest(case=label), tempfile.TemporaryDirectory() as tmp:
                out_dir = os.path.join(tmp, "out")
                home_dir = os.path.join(tmp, "home")
                os.makedirs(home_dir, exist_ok=True)
                run_env = {"HOME": home_dir, **env}
                stdout = io.StringIO()
                with mock.patch.dict("os.environ", run_env, clear=True), \
                        mock.patch("tokens_cli.cli.readers.read_all", return_value=records), \
                        mock.patch("tokens_cli.dashboard_payload.readers.load_session_summaries", return_value={}), \
                        mock.patch("tokens_cli.dashboard_payload.readers.build_session_index", return_value={}), \
                        mock.patch("tokens_cli.dashboard_payload.quota.scan_rate_limits", return_value={}), \
                        mock.patch.object(outcomes, "_git_executable", return_value=None), \
                        mock.patch("sys.stdout", stdout):
                    result = cli.main([*base_args, "--output", out_dir, "--timezone", "UTC"])
                self.assertEqual(0, result)
                html = (Path(out_dir) / "dashboard.html").read_text(encoding="utf-8")
                expected_tag = "<html lang=zh-CN>" if expected_lang == "zh" else "<html lang=en>"
                self.assertIn(expected_tag, html)
                self.assertIn("localStorage.getItem('tk-lang')", html)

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
            on_demand=False,
        )
        open_url.assert_called_once_with("http://127.0.0.1:43123/")
        server.serve_forever.assert_called_once_with(poll_interval=0.25)
        server.server_close.assert_called_once()

    @mock.patch("tokens_cli.cli.live_dashboard.create_server")
    def test_on_demand_is_serve_only_and_preserves_interval(self, create_server):
        server = create_server.return_value
        server.server_address = ("127.0.0.1", 43123)
        server.serve_forever.side_effect = KeyboardInterrupt
        with mock.patch("sys.stdout", new_callable=io.StringIO) as output:
            self.assertEqual(cli.main(["serve", "--on-demand", "--interval", "600",
                                       "--lang", "zh", "--source", "claude"]), 0)
        self.assertTrue(create_server.call_args.kwargs["on_demand"])
        self.assertEqual(create_server.call_args.kwargs["interval"], 600)
        self.assertIn("按需扫描", output.getvalue())
        with mock.patch("sys.stderr", new_callable=io.StringIO) as err:
            with self.assertRaises(SystemExit):
                cli.main(["day", "--on-demand"])
            self.assertIn("--on-demand", err.getvalue())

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
                mock.patch("tokens_cli.cli.readers.read_all", return_value=[]), \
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
        self.assertIn("attribution_coverage", payload)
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
                mock.patch("tokens_cli.cli.doctor.collect_attribution_coverage") as attribution, \
                mock.patch("sys.stdout", stdout):
            result = cli.main(["doctor", "--models", "--json", "--source", "claude"])
        self.assertEqual(0, result)
        coverage.assert_not_called()
        attribution.assert_not_called()
        self.assertEqual([], json.loads(stdout.getvalue())["groups"])


NOW = datetime(2026, 12, 9, 12, tzinfo=timezone.utc)
CURRENT = ("2026-12-03", "2026-12-09")
PRICED = "gpt-5.6-luna"
UNPRICED = "totally-unknown-model"
TOKENS = (1_000_000, 1_000_000, 0, 0, 0)


def _digest_record(day, *, source="claude", model=PRICED, parts=TOKENS,
                   session="ses-1", cwd="/synthetic/project-a"):
    total = sum(parts)
    return {
        "source": source,
        "ts": f"{day}T12:00:00Z",
        "date": day,
        "model": model,
        "input": parts[0], "output": parts[1],
        "cache_read": parts[2], "cache_write": parts[3],
        "total": total,
        "session": session,
        "cwd": cwd,
        "billing": {
            "v": 1,
            "present": {"input": True, "output": True, "cache_read": True,
                        "cache_write": True, "thoughts": True},
            "raw": {"input": parts[0], "output": parts[1], "cache_read": parts[2],
                    "cache_write": parts[3], "thoughts": parts[4]},
            "parts": list(parts),
            "uncertain": False,
            "reasons": [],
        },
    }


def _build_digest(records, lang="en", anonymize=False):
    with mock.patch.object(outcomes, "_git_executable", return_value=None), \
            mock.patch.object(outcomes, "_load_outcomes_cache",
                              return_value=outcomes._empty_cache()), \
            mock.patch.object(outcomes, "_store_outcomes_cache"):
        return digest.build_digest(
            records, CURRENT[0], CURRENT[1], lang=lang,
            anonymize=anonymize, now=NOW)


def _digest_data(records):
    with mock.patch.object(outcomes, "_git_executable", return_value=None), \
            mock.patch.object(outcomes, "_load_outcomes_cache",
                              return_value=outcomes._empty_cache()), \
            mock.patch.object(outcomes, "_store_outcomes_cache"):
        return digest.build_data(records, CURRENT[0], CURRENT[1], now=NOW)


class DigestTests(unittest.TestCase):
    def test_sections_numbers_and_previous_period(self):
        records = [
            _digest_record("2026-12-03", source="claude"),
            _digest_record("2026-12-04", source="claude"),
            _digest_record("2026-12-05", source="codex"),
            _digest_record("2026-11-30", source="claude"),  # previous: $1.40
        ]
        markdown = _build_digest(records)
        lines = markdown.splitlines()
        self.assertLessEqual(len(lines), 30)
        self.assertIn("AI coding weekly digest · 2026-12-03 → 2026-12-09", markdown)
        # 3 current records x $1.40 = $4.20; previous $1.40 -> +200%.
        self.assertIn("$4.20", markdown)
        self.assertIn("6.0M", markdown)
        self.assertIn("+200.0%", markdown)
        self.assertIn("- claude: $2.80 · 66.7%", markdown)
        self.assertIn("- codex: $1.40 · 33.3%", markdown)
        self.assertIn("- gpt-5.6-luna: $4.20 · 100.0%", markdown)
        self.assertIn("- project-a: $4.20", markdown)
        self.assertIn("Estimated with official reference prices", markdown)

    def test_previous_period_zero_is_marked_new(self):
        markdown = _build_digest([_digest_record("2026-12-03")])
        self.assertIn("new", markdown)

    def test_no_change_when_both_periods_are_empty(self):
        markdown = _build_digest([_digest_record("2026-10-01")])  # outside both windows
        self.assertIn("no change", markdown)

    def test_each_notable_rule_and_at_most_two(self):
        base = [
            _digest_record("2026-12-03", session=f"s{i}", cwd=f"/synthetic/p{i}")
            for i in range(6)
        ]
        previous = [
            _digest_record("2026-11-30", session=f"p{i}", cwd=f"/synthetic/p{i}")
            for i in range(6)
        ]
        # Six sessions keep the single-session share under 20%: no rule.
        self.assertEqual([], _digest_data(base)["notable"])

        doubled = _build_digest(base * 2 + previous)
        self.assertIn("spend doubled or more", doubled)

        unpriced = _digest_data(base + [_digest_record("2026-12-04", model=UNPRICED,
                                         session="u", cwd="/synthetic/u")])
        self.assertIn("unpriced_tokens", [rule for rule, _ in unpriced["notable"]])

        one_big = _digest_data([_digest_record("2026-12-03", session="big", cwd="/synthetic/big")])
        self.assertEqual(["single_session"], [rule for rule, _ in one_big["notable"]])

        unassigned = _digest_data([
            _digest_record("2026-12-03", session=f"n{i}", cwd="")
            for i in range(3)
        ])
        self.assertIn("unassigned_cost", [rule for rule, _ in unassigned["notable"]])

        everything = _digest_data(
            base * 2 + previous + [
                _digest_record("2026-12-04", model=UNPRICED, session="u",
                        parts=(4_000_000, 0, 0, 0, 0), cwd="/synthetic/u"),
                _digest_record("2026-12-05", session="huge", cwd=""),
            ])
        self.assertEqual(2, len(everything["notable"]))
        self.assertEqual(["tool_doubled", "unpriced_tokens"],
                         [rule for rule, _ in everything["notable"]])

    def test_chinese_and_english(self):
        records = [_digest_record("2026-12-03")]
        zh = _build_digest(records, lang="zh")
        en = _build_digest(records, lang="en")
        self.assertIn("AI 编程周报", zh)
        self.assertIn("估算花费", zh)
        self.assertIn("金额按官方参考价估算", zh)
        self.assertIn("AI coding weekly digest", en)
        self.assertNotIn("估算花费", en)

    def test_anonymize_hides_project_paths(self):
        markdown = _build_digest([_digest_record("2026-12-03", cwd="/synthetic/project-a")],
                          anonymize=True)
        self.assertNotIn("/synthetic", markdown)
        self.assertIn("Project-", markdown)
        self.assertNotIn("project-a", markdown)

    def test_copy_without_clipboard_tool_is_false_and_silent(self):
        with mock.patch.object(digest.shutil, "which", return_value=None):
            self.assertFalse(digest.copy_to_clipboard("x"))
        with mock.patch.object(digest.shutil, "which", return_value=None), \
                mock.patch.object(digest.subprocess, "run") as run:
            self.assertFalse(digest.copy_to_clipboard("x", system="Linux"))
            run.assert_not_called()

    def test_copy_uses_platform_tool(self):
        with mock.patch.object(digest.shutil, "which",
                               side_effect=lambda name: name), \
                mock.patch.object(digest.subprocess, "run") as run:
            self.assertTrue(digest.copy_to_clipboard("x", system="Darwin"))
            run.assert_called_once()
            self.assertEqual(["pbcopy"], run.call_args.args[0])

    def test_cli_copy_output_and_no_clipboard_tool(self):
        records = [_digest_record("2026-12-03")]
        cli._ensure_cli_imports()
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "digest.md")
            stdout, stderr = io.StringIO(), io.StringIO()
            with mock.patch.object(cli.source_registry, "resolve",
                                   return_value=(["claude"], [], [], False)), \
                    mock.patch.object(digest.readers, "read_all",
                                      return_value=records), \
                    mock.patch.object(digest, "copy_to_clipboard",
                                      return_value=False), \
                    mock.patch.object(outcomes, "_git_executable",
                                      return_value=None), \
                    mock.patch.object(outcomes, "_load_outcomes_cache",
                                      return_value=outcomes._empty_cache()), \
                    mock.patch.object(outcomes, "_store_outcomes_cache"), \
                    mock.patch("sys.stdout", stdout), \
                    mock.patch("sys.stderr", stderr):
                status = cli.main([
                    "digest", "--copy", "--output", path,
                    "--since", "2026-12-03", "--until", "2026-12-09",
                    "--lang", "en",
                ])
            self.assertEqual(0, status)
            self.assertIn("AI coding weekly digest", stdout.getvalue())
            self.assertIn("clipboard tool", stderr.getvalue())
            self.assertTrue(Path(path).read_text(encoding="utf-8").startswith("## "))

    def test_cli_day_conflicts_with_since(self):
        stderr = io.StringIO()
        with mock.patch("sys.stderr", stderr):
            status = cli.main(["digest", "--day", "--since", "2026-12-03"])
        self.assertEqual(2, status)
        self.assertIn("--day cannot be combined", stderr.getvalue())

    def test_day_period_uses_only_today(self):
        since, until, previous_since, previous_until = digest.resolve_period(
            day=True, today=date(2026, 12, 9))
        self.assertEqual(("2026-12-09", "2026-12-09",
                          "2026-12-08", "2026-12-08"),
                         (since, until, previous_since, previous_until))

    def test_line_limit_with_long_sections(self):
        records = [_digest_record(f"2026-12-0{day}", session=f"s{day}",
                           cwd=f"/synthetic/p{day}") for day in range(3, 10)]
        markdown = _build_digest(records)
        self.assertLessEqual(len(markdown.splitlines()), 30)

    def test_cli_since_after_today_returns_2(self):
        stderr = io.StringIO()
        with mock.patch("sys.stderr", stderr):
            status = cli.main(["digest", "--since", "2099-01-01", "--lang", "zh"])
        self.assertEqual(2, status)
        self.assertIn("2099-01-01", stderr.getvalue())
        self.assertIn("起始日期", stderr.getvalue())

        stderr_en = io.StringIO()
        with mock.patch("sys.stderr", stderr_en):
            status_en = cli.main(["digest", "--since", "2099-01-01", "--lang", "en"])
        self.assertEqual(2, status_en)
        self.assertIn("Start date (2099-01-01)", stderr_en.getvalue())

    def test_cli_no_records_message_respects_language(self):
        cli._ensure_cli_imports()
        for lang, expected_phrase, unexpected in (
            ("zh", "未找到受支持的 token 日志", "No supported token logs"),
            ("en", "No supported token logs were found.", "未找到受支持的"),
        ):
            with self.subTest(lang=lang):
                stderr = io.StringIO()
                with mock.patch.object(cli.source_registry, "resolve",
                                       return_value=(["claude"], [], [], False)), \
                        mock.patch.object(digest.readers, "read_all",
                                          return_value=[]), \
                        mock.patch("sys.stderr", stderr):
                    status = cli.main(["digest", "--lang", lang])
                self.assertEqual(1, status)
                self.assertIn(expected_phrase, stderr.getvalue())
                self.assertNotIn(unexpected, stderr.getvalue())
                self.assertIn("tokens doctor", stderr.getvalue())

        stderr_empty_src = io.StringIO()
        with mock.patch.object(cli.source_registry, "resolve",
                               return_value=([], [], [], False)), \
                mock.patch.object(digest.readers, "read_all") as read_all, \
                mock.patch("sys.stderr", stderr_empty_src):
            status = cli.main(["digest", "--lang", "zh"])
        self.assertEqual(1, status)
        read_all.assert_not_called()
        self.assertIn("未找到受支持的 token 日志", stderr_empty_src.getvalue())

    def test_tool_doubled_exact_2x_boundary(self):
        # Previous period: 1 record = $1.40.
        previous = [_digest_record("2026-11-30", session="p0", cwd="/synthetic/p0")]
        # Current period: exactly 2x ($2.80 vs $1.40) -> fires.
        exact_2x = [
            _digest_record("2026-12-03", session=f"s{i}", cwd=f"/synthetic/p{i}",
                           parts=(1_000_000, 1_000_000, 0, 0, 0))
            for i in range(2)
        ]
        data_exact = _digest_data(exact_2x + previous)
        self.assertIn("tool_doubled", [rule for rule, _ in data_exact["notable"]])
        zh = _build_digest(exact_2x + previous, lang="zh")
        en = _build_digest(exact_2x + previous, lang="en")
        self.assertIn("翻倍或更多", zh)
        self.assertIn("spend doubled or more", en)

        # Just below 2x ($2.79 vs $1.40) -> does not fire.
        below_2x = [
            _digest_record("2026-12-03", session="s0", cwd="/synthetic/p0",
                           parts=(1_000_000, 1_000_000, 0, 0, 0)),
            _digest_record("2026-12-04", session="s1", cwd="/synthetic/p1",
                           parts=(990_000, 990_000, 0, 0, 0)),
        ]
        data_below = _digest_data(below_2x + previous)
        self.assertNotIn("tool_doubled", [rule for rule, _ in data_below["notable"]])

    def test_threshold_rules_exact_10_20_30_boundaries(self):
        # 1) unpriced_tokens: strictly above 10% (exact 10% does NOT fire).
        nine_priced = [
            _digest_record("2026-12-03", session=f"s{i}", cwd=f"/synthetic/p{i}")
            for i in range(9)
        ]
        one_unpriced = _digest_record("2026-12-04", model=UNPRICED, session="u",
                                      cwd="/synthetic/u")
        at_10 = _digest_data(nine_priced + [one_unpriced])
        self.assertNotIn("unpriced_tokens", [rule for rule, _ in at_10["notable"]])
        above_10 = _digest_data(nine_priced + [
            _digest_record("2026-12-04", model=UNPRICED, session="u",
                           parts=(1_000_001, 1_000_000, 0, 0, 0), cwd="/synthetic/u")
        ])
        self.assertIn("unpriced_tokens", [rule for rule, _ in above_10["notable"]])

        # 2) single_session: strictly above 20% (exact 20% does NOT fire).
        five_equal = [
            _digest_record("2026-12-03", session=f"s{i}", cwd=f"/synthetic/p{i}")
            for i in range(5)
        ]
        at_20 = _digest_data(five_equal)
        self.assertNotIn("single_session", [rule for rule, _ in at_20["notable"]])
        above_20 = _digest_data(five_equal[:-1] + [
            _digest_record("2026-12-03", session="s4", cwd="/synthetic/p4",
                           parts=(1_100_000, 1_000_000, 0, 0, 0))
        ])
        self.assertIn("single_session", [rule for rule, _ in above_20["notable"]])

        # 3) unassigned_cost: strictly above 30% (exact 30% = $4.20 / $14.00 does NOT fire).
        seven_assigned = [
            _digest_record("2026-12-03", session=f"a{i}", cwd=f"/synthetic/p{i}")
            for i in range(7)
        ]
        three_unassigned = [
            _digest_record("2026-12-03", session=f"n{i}", cwd="")
            for i in range(3)
        ]
        at_30 = _digest_data(seven_assigned + three_unassigned)
        self.assertNotIn("unassigned_cost", [rule for rule, _ in at_30["notable"]])
        above_30 = _digest_data(seven_assigned + three_unassigned[:-1] + [
            _digest_record("2026-12-03", session="n2", cwd="",
                           parts=(1_100_000, 1_000_000, 0, 0, 0))
        ])
        self.assertIn("unassigned_cost", [rule for rule, _ in above_30["notable"]])

    def test_empty_sections_render_em_dash(self):
        # Outside window: tools, models, and projects are all empty.
        en = _build_digest([_digest_record("2026-10-01")], lang="en")
        self.assertIn("### Top 3 tools by spend\n—\n", en)
        self.assertIn("### Top 3 models by spend\n—\n", en)
        self.assertIn("### Top 5 projects by spend\n—\n", en)
        self.assertLessEqual(len(en.splitlines()), 30)

        zh = _build_digest([_digest_record("2026-10-01")], lang="zh")
        self.assertIn("### 花费前 3 工具\n—\n", zh)
        self.assertIn("### 花费前 3 模型\n—\n", zh)
        self.assertIn("### 花费前 5 项目\n—\n", zh)

        # Unassigned only: tools/models populated, projects section shows em dash.
        unassigned_only = _build_digest(
            [_digest_record("2026-12-03", session="n0", cwd="")], lang="en")
        self.assertIn("### Top 3 tools by spend\n- claude:", unassigned_only)
        self.assertIn("### Top 5 projects by spend\n—\n", unassigned_only)

    def test_previous_period_skips_outcomes_and_avoids_duplicate_date_helper(self):
        self.assertFalse(hasattr(digest, "_previous_dates"))
        records = [
            _digest_record("2026-12-03", source="claude", session="c1"),
            _digest_record("2026-11-30", source="claude", session="p1"),
            _digest_record("2026-11-29", source="codex", session="p2"),
        ]
        with mock.patch.object(outcomes, "_git_executable", return_value=None), \
                mock.patch.object(outcomes, "_load_outcomes_cache",
                                  return_value=outcomes._empty_cache()), \
                mock.patch.object(outcomes, "_store_outcomes_cache"), \
                mock.patch.object(outcomes, "build_outcomes",
                                  wraps=outcomes.build_outcomes) as build_spy:
            data = digest.build_data(records, CURRENT[0], CURRENT[1], now=NOW)
        self.assertEqual(1, build_spy.call_count)
        self.assertEqual(2.80, data["previous_cost"])
        self.assertEqual(-50.0, data["delta_pct"])

    def test_cli_digest_compare_markdown_json_anonymize_output_copy(self):
        records = [
            _digest_record("2026-12-03", source="claude", session="c1", cwd="/synthetic/secret-alpha"),
            _digest_record("2026-12-04", source="codex", session="c2", cwd="/synthetic/secret-alpha"),
            _digest_record("2026-11-28", source="claude", session="p1", cwd="/synthetic/secret-alpha"),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            out_md = os.path.join(tmp, "cmp.md")
            out_json = os.path.join(tmp, "cmp.json")
            copied = []
            with mock.patch.object(outcomes, "_git_executable", return_value=None), \
                    mock.patch.object(outcomes, "_load_outcomes_cache",
                                      return_value=outcomes._empty_cache()), \
                    mock.patch.object(outcomes, "_store_outcomes_cache"), \
                    mock.patch.object(digest.readers, "read_all", return_value=records), \
                    mock.patch.object(digest, "copy_to_clipboard",
                                      side_effect=lambda text: copied.append(text) or True), \
                    mock.patch.object(
                        cli.source_registry, "resolve",
                        return_value=(["claude", "codex"],
                                      [cli.source_registry.BY_NAME["claude"],
                                       cli.source_registry.BY_NAME["codex"]],
                                      [], True),
                    ):
                # Default --compare (Markdown, EN) suppresses Detected: prefix
                buf_en = io.StringIO()
                with contextlib.redirect_stdout(buf_en):
                    rc = cli.main([
                        "digest", "--compare", "--since", CURRENT[0], "--until", CURRENT[1],
                        "--lang", "en", "--output", out_md, "--copy",
                    ])
                self.assertEqual(0, rc)
                en_text = buf_en.getvalue()
                self.assertNotIn("Detected:", en_text)
                self.assertTrue(en_text.lstrip().startswith("### AI Usage Period Comparison"))
                en_text.encode("cp1252", errors="strict")
                self.assertIn("2026-11-26..2026-12-02", en_text)
                self.assertIn("2026-12-03..2026-12-09", en_text)
                self.assertEqual(en_text.strip(), copied[-1].strip())
                with open(out_md, "r", encoding="utf-8") as fh:
                    self.assertEqual(en_text, fh.read())

                # Explicit --compare --markdown --lang zh suppresses Detected:
                buf_zh = io.StringIO()
                with contextlib.redirect_stdout(buf_zh):
                    rc_zh = cli.main([
                        "digest", "--compare", "--markdown",
                        "--since", CURRENT[0], "--until", CURRENT[1],
                        "--lang", "zh",
                    ])
                self.assertEqual(0, rc_zh)
                zh_text = buf_zh.getvalue()
                self.assertNotIn("Detected:", zh_text)
                self.assertNotIn("检测到", zh_text)
                self.assertTrue(zh_text.lstrip().startswith("### AI 用量周期对比"))

                # --compare --json --anonymize outputs strict JSON without raw project/source names
                buf_j = io.StringIO()
                with contextlib.redirect_stdout(buf_j):
                    rc_j = cli.main([
                        "digest", "--compare", "--json", "--anonymize",
                        "--since", CURRENT[0], "--until", CURRENT[1],
                        "--output", out_json, "--copy",
                    ])
                self.assertEqual(0, rc_j)
                raw_j = buf_j.getvalue()
                self.assertNotIn("Detected:", raw_j)
                self.assertNotIn("secret-alpha", raw_j)
                payload = json.loads(raw_j)
                json.dumps(payload, allow_nan=False)
                self.assertEqual(digest.DIGEST_COMPARE_SCHEMA, payload["schema"])
                self.assertTrue(payload["anonymized"])
                self.assertEqual("ok", payload["status"])
                self.assertTrue(all(r["name"].startswith("Tool-") for r in payload["by_tool"]))
                self.assertTrue(all(r["name"].startswith("Model-") for r in payload["by_model"]))
                self.assertTrue(all(r["name"].startswith("Project-") for r in payload["by_project"]))
                self.assertEqual(raw_j.strip(), copied[-1].strip())
                with open(out_json, "r", encoding="utf-8") as fh:
                    self.assertEqual(raw_j, fh.read())

                # --compare --day runs cleanly
                buf_day = io.StringIO()
                with contextlib.redirect_stdout(buf_day):
                    rc_day = cli.main(["digest", "--compare", "--day", "--lang", "en"])
                self.assertEqual(0, rc_day)
                self.assertIn("### AI Usage Period Comparison", buf_day.getvalue())

    def test_cli_digest_output_atomic_and_rejects_symlink(self):
        records = [
            _digest_record("2026-12-03", source="claude", session="c1", cwd="/synthetic/proj"),
            _digest_record("2026-11-28", source="claude", session="p1", cwd="/synthetic/proj"),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            victim = os.path.join(tmp, "victim.txt")
            with open(victim, "wb") as fh:
                fh.write(b"do-not-overwrite\n")
            link = os.path.join(tmp, "out-link.md")
            os.symlink(victim, link)
            target_dir = os.path.join(tmp, "adir")
            os.makedirs(target_dir)
            normal_out = os.path.join(tmp, "nested", "digest-cmp.md")

            with mock.patch.object(outcomes, "_git_executable", return_value=None), \
                    mock.patch.object(outcomes, "_load_outcomes_cache",
                                      return_value=outcomes._empty_cache()), \
                    mock.patch.object(outcomes, "_store_outcomes_cache"), \
                    mock.patch.object(digest.readers, "read_all", return_value=records), \
                    mock.patch.object(
                        cli.source_registry, "resolve",
                        return_value=(["claude"], [cli.source_registry.BY_NAME["claude"]], [], True),
                    ):
                # Symlink target must be rejected without touching victim
                out_buf, err_buf = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(out_buf), contextlib.redirect_stderr(err_buf):
                    rc = cli.main([
                        "digest", "--compare", "--since", CURRENT[0], "--until", CURRENT[1],
                        "--lang", "en", "--output", link,
                    ])
                self.assertEqual(1, rc)
                self.assertIn("symlink", err_buf.getvalue())
                self.assertNotIn("Traceback", err_buf.getvalue())
                with open(victim, "rb") as fh:
                    self.assertEqual(b"do-not-overwrite\n", fh.read())

                # Directory target must be rejected cleanly
                err_dir = io.StringIO()
                with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err_dir):
                    rc_dir = cli.main([
                        "digest", "--compare", "--since", CURRENT[0], "--until", CURRENT[1],
                        "--lang", "en", "--output", target_dir,
                    ])
                self.assertEqual(1, rc_dir)
                self.assertNotIn("Traceback", err_dir.getvalue())

                # Regular nested path writes atomically and leaves no .digest-*.tmp
                out_ok = io.StringIO()
                with contextlib.redirect_stdout(out_ok):
                    rc_ok = cli.main([
                        "digest", "--compare", "--since", CURRENT[0], "--until", CURRENT[1],
                        "--lang", "en", "--output", normal_out,
                    ])
                self.assertEqual(0, rc_ok)
                with open(normal_out, "r", encoding="utf-8") as fh:
                    self.assertEqual(out_ok.getvalue(), fh.read())
                leftovers = [name for name in os.listdir(os.path.dirname(normal_out)) if name.startswith(".digest-")]
                self.assertEqual([], leftovers)

    def test_cli_digest_compare_strict_cp1252_stdout(self):
        records = [
            _digest_record("2026-12-03", source="claude", session="c1", cwd="/synthetic/proj"),
            _digest_record("2026-11-28", source="claude", session="p1", cwd="/synthetic/proj"),
        ]
        for argv in (
            ["digest", "--compare", "--since", CURRENT[0], "--until", CURRENT[1], "--lang", "en"],
            ["digest", "--compare", "--markdown", "--since", CURRENT[0], "--until", CURRENT[1], "--lang", "en"],
            ["digest", "--compare", "--json", "--since", CURRENT[0], "--until", CURRENT[1], "--lang", "en"],
            ["digest", "--compare", "--since", CURRENT[0], "--until", CURRENT[1], "--lang", "zh"],
            ["digest", "--compare", "--markdown", "--since", CURRENT[0], "--until", CURRENT[1], "--lang", "zh"],
            ["digest", "--compare", "--json", "--since", CURRENT[0], "--until", CURRENT[1], "--lang", "zh"],
        ):
            with self.subTest(argv=argv), \
                    mock.patch.object(outcomes, "_git_executable", return_value=None), \
                    mock.patch.object(outcomes, "_load_outcomes_cache",
                                      return_value=outcomes._empty_cache()), \
                    mock.patch.object(outcomes, "_store_outcomes_cache"), \
                    mock.patch.object(digest.readers, "read_all", return_value=records), \
                    mock.patch.object(cli.source_registry, "resolve",
                                      return_value=(["claude"],
                                                    [cli.source_registry.BY_NAME["claude"]],
                                                    [], True)):
                raw_buf = io.BytesIO()
                stream = io.TextIOWrapper(raw_buf, encoding="cp1252", errors="strict")
                with mock.patch("sys.stdout", stream):
                    rc = cli.main(argv)
                stream.flush()
                self.assertEqual(0, rc)
                decoded = raw_buf.getvalue().decode("cp1252")
                self.assertNotIn("Detected:", decoded)
                if "--json" in argv:
                    json.loads(decoded)

    def test_cli_digest_compare_flag_errors_exit_2(self):
        cases = (
            (["day", "--compare"], "--compare requires digest mode", "--compare 只能用于 digest 模式"),
            (["digest", "--compare", "--json", "--markdown"],
             "--json and --markdown cannot be used together",
             "--json 和 --markdown 不能同时使用"),
            (["digest", "--markdown"],
             "--markdown requires doctor --paths, doctor --ccr, quota, or digest --compare",
             "--markdown 只能用于 doctor --paths、doctor --ccr、quota 或 digest --compare"),
            (["digest", "--json"],
             "--json requires doctor, quota, outcomes, line, top, or digest --compare",
             "--json 只能用于 doctor、quota、outcomes、line、top 或 digest --compare"),
        )
        for argv, en_needle, zh_needle in cases:
            with self.subTest(argv=argv):
                for extra, needle in (([], en_needle), (["--lang", "zh"], zh_needle)):
                    out, err = io.StringIO(), io.StringIO()
                    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                        with self.assertRaises(SystemExit) as caught:
                            cli.main([*argv, *extra])
                    self.assertEqual(2, caught.exception.code)
                    self.assertEqual("", out.getvalue())
                    self.assertEqual(1, len(err.getvalue().splitlines()))
                    self.assertIn(needle, err.getvalue())


class LineCliTests(unittest.TestCase):
    """Client-side `tokens line` formatting, timeout, error handling, and docs tests."""

    def test_windows_pipes_default_to_utf8_and_honor_explicit_encoding(self):
        for override in ("", "cp1252"):
            with self.subTest(override=override), io.BytesIO() as raw:
                args = ["tokens", "line", "--lang", "en", "--help"]
                with io.TextIOWrapper(raw, encoding="cp1252") as stream, \
                        mock.patch.object(sys, "platform", "win32"), \
                        mock.patch.object(sys, "argv", args), \
                        mock.patch.object(sys, "stdout", stream), \
                        mock.patch.object(sys, "stderr", io.StringIO()), \
                        mock.patch.dict(os.environ, {"PYTHONIOENCODING": override}):
                    with self.assertRaises(SystemExit) as exit_info:
                        cli.main()
                    self.assertEqual(0, exit_info.exception.code)
                    stream.flush()
                    self.assertIn("tokens: —", raw.getvalue().decode(override or "utf-8"))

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
        self.assertEqual(
            "$3.21 23%",
            line.format_line(
                self._sample_data(unpriced_share=0.23), fmt="{cost} {unpriced}", now=now, warn_usd="",
            ),
        )
        self.assertEqual(
            "$3.21 0%",
            line.format_line(
                self._sample_data(unpriced_share=0.0), fmt="{cost} {unpriced}", now=now, warn_usd="",
            ),
        )
        self.assertEqual(
            "— 100%",
            line.format_line(
                self._sample_data(cost_usd=None, unpriced_share=1.0),
                fmt="{cost} {unpriced}",
                now=now,
                warn_usd="",
            ),
        )
        self.assertEqual(
            "$3.21 —",
            line.format_line(
                self._sample_data(unpriced_share=None), fmt="{cost} {unpriced}", now=now, warn_usd="",
            ),
        )
        # Old server JSON without unpriced_share key renders "—" for {unpriced}.
        old_json = self._sample_data()
        self.assertNotIn("unpriced_share", old_json)
        self.assertEqual(
            "$3.21 —",
            line.format_line(old_json, fmt="{cost} {unpriced}", now=now, warn_usd=""),
        )

        help_out = io.StringIO()
        with mock.patch("sys.stdout", help_out), self.assertRaises(SystemExit) as caught:
            cli.main(["line", "--help"])
        self.assertEqual(0, caught.exception.code)
        self.assertIn("{unpriced}", help_out.getvalue())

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

    def test_unpriced_share_display_thresholds_and_languages(self):
        tz = ZoneInfo("Asia/Shanghai")
        now = datetime(2026, 12, 9, 19, 5, tzinfo=tz)
        stale_now = datetime(2026, 12, 9, 19, 31, tzinfo=tz)

        self.assertEqual(0.05, line.UNPRICED_MIN_SHARE)

        # All priced (0% unpriced): not shown.
        all_priced = self._sample_data(unpriced_share=0.0)
        self.assertEqual(
            "$3.21 today · Claude 62% · ↑12%",
            line.format_line(all_priced, lang="en", now=now, warn_usd=""),
        )
        self.assertEqual(
            "$3.21 今日 · Claude 62% · ↑12%",
            line.format_line(all_priced, lang="zh", now=now, warn_usd=""),
        )

        # Partially unpriced at 4.99%: below 5% threshold, not shown (even though round(4.99) == 5).
        below = self._sample_data(unpriced_share=0.0499)
        self.assertEqual(
            "$3.21 today · Claude 62% · ↑12%",
            line.format_line(below, lang="en", now=now, warn_usd=""),
        )
        self.assertEqual(
            "$3.21 今日 · Claude 62% · ↑12%",
            line.format_line(below, lang="zh", now=now, warn_usd=""),
        )

        # Partially unpriced at exactly 5%: shown in both languages.
        at_threshold = self._sample_data(unpriced_share=0.05)
        self.assertEqual(
            "$3.21 today · Claude 62% · ↑12% · 5% unpriced",
            line.format_line(at_threshold, lang="en", now=now, warn_usd=""),
        )
        self.assertEqual(
            "$3.21 今日 · Claude 62% · ↑12% · 5% 待定价",
            line.format_line(at_threshold, lang="zh", now=now, warn_usd=""),
        )

        # Partially unpriced at 23%, including combined with stale suffix.
        partial = self._sample_data(unpriced_share=0.23)
        self.assertEqual(
            "$3.21 today · Claude 62% · ↑12% · 23% unpriced",
            line.format_line(partial, lang="en", now=now, warn_usd=""),
        )
        self.assertEqual(
            "$3.21 今日 · Claude 62% · ↑12% · 23% 待定价",
            line.format_line(partial, lang="zh", now=now, warn_usd=""),
        )
        self.assertEqual(
            "$3.21 today · Claude 62% · ↑12% · 23% unpriced ·stale",
            line.format_line(partial, lang="en", now=stale_now, warn_usd=""),
        )
        self.assertEqual(
            "$3.21 今日 · Claude 62% · ↑12% · 23% 待定价 ·旧",
            line.format_line(partial, lang="zh", now=stale_now, warn_usd=""),
        )

        # All unpriced (cost_usd=None, unpriced_share=1.0): keep existing behavior ("— today · ...").
        all_unpriced = self._sample_data(
            cost_usd=None,
            top_source="antigravity",
            top_source_label="Antigravity",
            top_share=1.0,
            unpriced_share=1.0,
            delta_pct=None,
        )
        self.assertEqual(
            "— today · Antigravity 100%",
            line.format_line(all_unpriced, lang="en", now=now, warn_usd=""),
        )
        self.assertEqual(
            "— 今日 · Antigravity 100%",
            line.format_line(all_unpriced, lang="zh", now=now, warn_usd=""),
        )

        # Old server JSON without unpriced_share key: behaves normally without error or suffix.
        old_json = self._sample_data()
        self.assertNotIn("unpriced_share", old_json)
        self.assertEqual(
            "$3.21 today · Claude 62% · ↑12%",
            line.format_line(old_json, lang="en", now=now, warn_usd=""),
        )
        self.assertEqual(
            "$3.21 今日 · Claude 62% · ↑12%",
            line.format_line(old_json, lang="zh", now=now, warn_usd=""),
        )

        # Malformed or out-of-range unpriced_share values are ignored gracefully.
        for bad in ("0.23", -0.1, 1.5, True, float("nan"), float("inf")):
            with self.subTest(bad=bad):
                bad_data = self._sample_data(unpriced_share=bad)
                self.assertEqual(
                    "$3.21 today · Claude 62% · ↑12%",
                    line.format_line(bad_data, lang="en", now=now, warn_usd=""),
                )
                self.assertEqual(
                    "—",
                    line.format_line(bad_data, fmt="{unpriced}", now=now, warn_usd=""),
                )

    def test_quota_placeholder_sources_expiry_warning_and_bad_cache(self):
        now = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)
        data = self._sample_data(generated_at=now.isoformat())
        with tempfile.TemporaryDirectory() as cache_dir:
            def quotas(rate_limits=None):
                return line.format_line(
                    data, lang="en", fmt="{quota}", now=now, warn_usd="",
                    quota_rate_limits=rate_limits, cache_dir=cache_dir,
                )

            # 1) stdin rate_limits win over whatever is in the cache file.
            line.save_claude_quota_cache({
                "five_hour": {"used_percentage": 11, "resets_at": now.timestamp() + 3600},
            }, observed_at=now.timestamp() - 10, cache_dir=cache_dir)
            stdin_limits = {
                "five_hour": {"used_percentage": 42, "resets_at": now.timestamp() + 3600},
                "seven_day": {"used_percentage": 61, "resets_at": now.timestamp() + 86400},
            }
            self.assertEqual("5h 42% · 7d 61%", quotas(stdin_limits))

            # 2) no stdin: read fresh cache written by save_claude_quota_cache().
            line.save_claude_quota_cache({
                "five_hour": {"used_percentage": 37, "resets_at": now.timestamp() + 3600},
                "seven_day": {"used_percentage": 48, "resets_at": now.timestamp() + 86400},
            }, observed_at=now.timestamp() - 60, cache_dir=cache_dir)
            self.assertEqual("5h 37% · 7d 48%", quotas())

            # 3) expired cache (>5h old / past reset) renders an empty string.
            line.save_claude_quota_cache({
                "five_hour": {"used_percentage": 90, "resets_at": now.timestamp() - 1},
                "seven_day": {"used_percentage": 85, "resets_at": now.timestamp() - 1},
            }, observed_at=now.timestamp() - 8 * 86400, cache_dir=cache_dir)
            self.assertEqual("", quotas())

            # 4) no stdin and no cache file: empty, not an estimate or 0%.
            for name in os.listdir(cache_dir):
                os.unlink(os.path.join(cache_dir, name))
            self.assertEqual("", quotas())

            # 5) any window >=80% prefixes the whole value with a warning.
            high = {
                "five_hour": {"used_percentage": 80, "resets_at": now.timestamp() + 3600},
                "seven_day": {"used_percentage": 61, "resets_at": now.timestamp() + 86400},
            }
            self.assertEqual("⚠ 5h 80% · 7d 61%", quotas(high))
            only_week = {
                "seven_day": {"used_percentage": 82.4, "resets_at": now.timestamp() + 86400},
            }
            self.assertEqual("⚠ 7d 82%", quotas(only_week))

            # 6) corrupt cache file never crashes the line: empty string.
            Path(cache_dir, line.CLAUDE_QUOTA_CACHE_NAME).write_text(
                "{not json", encoding="utf-8")
            self.assertEqual("", quotas())

            # Default format stays unchanged even with fresh quota data.
            line.save_claude_quota_cache({
                "five_hour": {"used_percentage": 82, "resets_at": now.timestamp() + 3600},
            }, observed_at=now.timestamp(), cache_dir=cache_dir)
            default = self._sample_data(generated_at=now.isoformat())
            self.assertEqual(
                "$3.21 today · Claude 62% · ↑12%",
                line.format_line(default, lang="en", now=now, warn_usd=""),
            )

        # Help lists {quota} in the placeholder line (both `tokens line --help` and `tokens --help`).
        help_out = io.StringIO()
        with mock.patch("sys.stdout", help_out), self.assertRaises(SystemExit):
            cli.main(["line", "--help"])
        self.assertIn("{quota}", help_out.getvalue())
        self.assertIn("{quota}", cli.build_parser().format_help())

        # run_cli wires stdin --stdin-session rate_limits into {quota}.
        live_now = datetime.now(timezone.utc)
        stdout = io.StringIO()
        payload = {
            "session_id": "synthetic-session",
            "cost": {"total_cost_usd": 1.20},
            "rate_limits": {
                "five_hour": {"used_percentage": 42,
                              "resets_at": live_now.timestamp() + 3600},
                "seven_day": {"used_percentage": 61,
                              "resets_at": live_now.timestamp() + 86400},
            },
        }
        with mock.patch.object(line, "fetch_line",
                               return_value=(self._sample_data(
                                   cost_usd=63.57,
                                   generated_at=live_now.isoformat()), None)), \
                mock.patch("sys.stdout", stdout):
            rc = line.run_cli(
                ["line", "--stdin-session", "--lang", "en", "--format", "cost={cost} {quota}"],
                stdin=io.StringIO(json.dumps(payload)),
            )
        self.assertEqual(0, rc)
        self.assertEqual("cost=$63.57 5h 42% · 7d 61%", stdout.getvalue().strip())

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
                self.assertIn("{unpriced}", text)
                self.assertIn("{quota}", text)
                self.assertIn("unpriced", text)
                self.assertIn("待定价", text)

    def test_stdin_session_reads_complete_pipe_and_redirected_file(self):
        import os

        payload = b'{"session_id":"abc123","cost":{"total_cost_usd":1.5}}'
        expected = {"session_id": "abc123", "cost_usd": 1.5}
        r_fd, w_fd = os.pipe()
        with os.fdopen(r_fd, "rb", buffering=0) as reader:
            with os.fdopen(w_fd, "wb", buffering=0) as writer:
                writer.write(payload)
            self.assertEqual(expected, line.read_stdin_session(reader))

        with tempfile.TemporaryFile() as f:
            f.write(payload)
            f.seek(0)
            self.assertEqual(expected, line.read_stdin_session(f))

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

    def test_stdin_session_caches_rate_limits_without_importing_heavy_modules(self):
        import os
        import stat
        import subprocess
        import tempfile

        port = self._closed_port()
        with tempfile.TemporaryDirectory() as tmp:
            env = os.environ.copy()
            env["PYTHONPATH"] = str(SRC)
            env["HOME"] = tmp
            env["XDG_CACHE_HOME"] = os.path.join(tmp, ".cache")
            env["LOCALAPPDATA"] = os.path.join(tmp, "AppData", "Local")
            probe = (
                "import sys; from tokens_cli import cli; "
                f"rc = cli.main(['line', '--port', '{port}', '--lang', 'en', '--stdin-session']); "
                "heavy = [m for m in ('tokens_cli.readers', 'tokens_cli.outcomes', "
                "'tokens_cli.live_dashboard', 'tokens_cli.doctor', 'tokens_cli.quota', "
                "'tokens_cli.config', 'subprocess') "
                "if m in sys.modules]; "
                "assert rc == 0 and not heavy, (rc, heavy)"
            )
            payload = json.dumps({
                "session_id": "ses-fast-secret",
                "transcript_path": "/synthetic/never-read.jsonl",
                "cost": {"total_cost_usd": 0.5},
                "rate_limits": {
                    "five_hour": {"used_percentage": 34.0, "resets_at": 1800000000},
                    "seven_day": {"used_percentage": 12.5, "resets_at": "2027-01-20T00:00:00Z"},
                },
            })
            proc = subprocess.run(
                [sys.executable, "-c", probe],
                input=payload,
                env=env, capture_output=True, text=True, check=False,
            )
            self.assertEqual(0, proc.returncode, proc.stderr)
            self.assertEqual("tokens: —", proc.stdout.strip())
            if sys.platform == "darwin":
                cache_file = Path(tmp) / "Library" / "Caches" / "ai-cli-tokens" / "claude-quota-v1.json"
            elif sys.platform == "win32":
                cache_file = Path(tmp) / "AppData" / "Local" / "ai-cli-tokens" / "claude-quota-v1.json"
            else:
                cache_file = Path(tmp) / ".cache" / "ai-cli-tokens" / "claude-quota-v1.json"
            self.assertTrue(cache_file.is_file())
            if os.name == "posix":
                self.assertEqual(0o600, stat.S_IMODE(cache_file.stat().st_mode))
            cached_text = cache_file.read_text(encoding="utf-8")
            self.assertNotIn("ses-fast-secret", cached_text)
            self.assertNotIn("never-read", cached_text)
            cached = json.loads(cached_text)
            self.assertEqual(34.0, cached["windows"]["five_hour"]["used_percentage"])
            self.assertEqual(12.5, cached["windows"]["seven_day"]["used_percentage"])


MACOS_DEFAULT_PLIST_SNAPSHOT = """\
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<!-- Generated by tokens service -->
<plist version="1.0">
<dict>
\t<key>KeepAlive</key>
\t<true/>
\t<key>Label</key>
\t<string>io.github.tokens.serve</string>
\t<key>ProgramArguments</key>
\t<array>
\t\t<string>/opt/venv/bin/python3</string>
\t\t<string>-m</string>
\t\t<string>tokens_cli</string>
\t\t<string>serve</string>
\t</array>
\t<key>RunAtLoad</key>
\t<true/>
\t<key>StandardErrorPath</key>
\t<string>/synthetic/home/Library/Logs/tokens-serve.log</string>
\t<key>StandardOutPath</key>
\t<string>/synthetic/home/Library/Logs/tokens-serve.log</string>
</dict>
</plist>
"""

MACOS_CUSTOM_PLIST_SNAPSHOT = """\
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<!-- Generated by tokens service -->
<plist version="1.0">
<dict>
\t<key>EnvironmentVariables</key>
\t<dict>
\t\t<key>TOKENS_PROJECT_ROOTS</key>
\t\t<string>/synthetic/code</string>
\t</dict>
\t<key>KeepAlive</key>
\t<true/>
\t<key>Label</key>
\t<string>custom.tokens.serve</string>
\t<key>ProgramArguments</key>
\t<array>
\t\t<string>/opt/venv/bin/python3</string>
\t\t<string>-m</string>
\t\t<string>tokens_cli</string>
\t\t<string>serve</string>
\t\t<string>--port</string>
\t\t<string>9123</string>
\t\t<string>--interval</string>
\t\t<string>600</string>
\t\t<string>--source</string>
\t\t<string>claude</string>
\t\t<string>--source</string>
\t\t<string>codex</string>
\t</array>
\t<key>RunAtLoad</key>
\t<true/>
\t<key>StandardErrorPath</key>
\t<string>/synthetic/home/Library/Logs/tokens-serve.log</string>
\t<key>StandardOutPath</key>
\t<string>/synthetic/home/Library/Logs/tokens-serve.log</string>
</dict>
</plist>
"""

LINUX_DEFAULT_UNIT_SNAPSHOT = """\
# Generated by tokens service
[Unit]
Description=tokens live dashboard server
After=network.target

[Service]
Type=simple
ExecStart=/opt/venv/bin/python3 -m tokens_cli serve
Restart=on-failure
RestartSec=5

[Install]
WantedBy=default.target
"""

LINUX_CUSTOM_UNIT_SNAPSHOT = """\
# Generated by tokens service
[Unit]
Description=tokens live dashboard server
After=network.target

[Service]
Type=simple
ExecStart=/opt/venv/bin/python3 -m tokens_cli serve --port 9123 --interval 600 --source claude --timezone Asia/Shanghai
Restart=on-failure
RestartSec=5
Environment="EXTRA_VAR=a%%b \\"quoted\\""
Environment="TOKENS_PROJECT_ROOTS=/synthetic/code"

[Install]
WantedBy=default.target
"""


class ServiceTests(unittest.TestCase):
    def setUp(self):
        import subprocess

        self._tmp = tempfile.TemporaryDirectory()
        self.fake_home = Path(self._tmp.name) / "home"
        self.fake_home.mkdir()
        self.commands = []

        def fake_runner(cmd, *, check=False):
            self.commands.append(list(cmd))
            return subprocess.CompletedProcess(list(cmd), 0, stdout="", stderr="")

        # Always guard against touching real launchctl/systemctl or real HOME.
        self._runner_patch = mock.patch.object(
            service, "run_service_command", side_effect=fake_runner,
        )
        self._home_patch = mock.patch.object(Path, "home", return_value=self.fake_home)
        self._uid_patch = mock.patch.object(service, "get_uid", return_value=501)
        self._stamp_patch = mock.patch.object(service, "today_stamp", return_value="20261211")
        self._runner_patch.start()
        self._home_patch.start()
        self._uid_patch.start()
        self._stamp_patch.start()

    def tearDown(self):
        self._stamp_patch.stop()
        self._uid_patch.stop()
        self._home_patch.stop()
        self._runner_patch.stop()
        self._tmp.cleanup()

    @staticmethod
    def _closed_port():
        import socket

        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()
        return port

    def test_macos_plist_default_snapshot(self):
        import plistlib

        rendered = service.render_macos_plist(
            python_executable="/opt/venv/bin/python3",
            home="/synthetic/home",
        )
        self.assertEqual(MACOS_DEFAULT_PLIST_SNAPSHOT, rendered)
        parsed = plistlib.loads(rendered.encode("utf-8"))
        self.assertEqual("io.github.tokens.serve", parsed["Label"])
        self.assertTrue(parsed["RunAtLoad"])
        self.assertTrue(parsed["KeepAlive"])
        self.assertNotIn("EnvironmentVariables", parsed)

    def test_macos_plist_custom_label_args_and_env_snapshot(self):
        import plistlib

        serve_args = service.build_serve_args(
            port=9123,
            interval=600,
            sources=["claude", "codex"],
        )
        rendered = service.render_macos_plist(
            label="custom.tokens.serve",
            serve_args=serve_args,
            env={"TOKENS_PROJECT_ROOTS": "/synthetic/code"},
            python_executable="/opt/venv/bin/python3",
            home="/synthetic/home",
        )
        self.assertEqual(MACOS_CUSTOM_PLIST_SNAPSHOT, rendered)
        parsed = plistlib.loads(rendered.encode("utf-8"))
        self.assertEqual({"TOKENS_PROJECT_ROOTS": "/synthetic/code"}, parsed["EnvironmentVariables"])

    def test_linux_unit_default_snapshot(self):
        rendered = service.render_linux_unit(
            python_executable="/opt/venv/bin/python3",
        )
        self.assertEqual(LINUX_DEFAULT_UNIT_SNAPSHOT, rendered)

    def test_linux_unit_custom_args_and_env_snapshot(self):
        serve_args = service.build_serve_args(
            port=9123,
            interval=600,
            sources=["claude"],
            timezone="Asia/Shanghai",
        )
        rendered = service.render_linux_unit(
            serve_args=serve_args,
            env={
                "TOKENS_PROJECT_ROOTS": "/synthetic/code",
                "EXTRA_VAR": 'a%b "quoted"',
            },
            python_executable="/opt/venv/bin/python3",
        )
        self.assertEqual(LINUX_CUSTOM_UNIT_SNAPSHOT, rendered)

    def test_env_only_passes_explicit_variables_never_ambient_secrets(self):
        import os
        import plistlib

        secrets = {
            "ANTHROPIC_API_KEY": "sk-ant-do-not-leak",
            "OPENAI_API_KEY": "sk-openai-do-not-leak",
            "AWS_SECRET_ACCESS_KEY": "aws-secret-do-not-leak",
            "TOKENS_PROJECT_ROOTS": "/ambient/should-not-copy",
        }
        with mock.patch.dict(os.environ, secrets, clear=False):
            plist_no_env = service.render_macos_plist(
                env=service.parse_env_pairs([]),
                python_executable="/opt/venv/bin/python3",
                home=self.fake_home,
            )
            self.assertNotIn("EnvironmentVariables", plist_no_env)
            for secret_val in secrets.values():
                self.assertNotIn(secret_val, plist_no_env)

            env_explicit = service.parse_env_pairs(["TOKENS_PROJECT_ROOTS=/explicit/code"])
            plist_with_env = service.render_macos_plist(
                env=env_explicit,
                python_executable="/opt/venv/bin/python3",
                home=self.fake_home,
            )
            parsed = plistlib.loads(plist_with_env.encode("utf-8"))
            self.assertEqual({"TOKENS_PROJECT_ROOTS": "/explicit/code"}, parsed["EnvironmentVariables"])
            self.assertNotIn("sk-ant-do-not-leak", plist_with_env)
            self.assertNotIn("sk-openai-do-not-leak", plist_with_env)
            self.assertNotIn("aws-secret-do-not-leak", plist_with_env)

            unit_with_env = service.render_linux_unit(
                env=env_explicit,
                python_executable="/opt/venv/bin/python3",
            )
            self.assertIn('Environment="TOKENS_PROJECT_ROOTS=/explicit/code"', unit_with_env)
            self.assertNotIn("sk-ant-do-not-leak", unit_with_env)
            self.assertNotIn("sk-openai-do-not-leak", unit_with_env)

    def test_invalid_env_and_label_are_rejected(self):
        for bad_env in ("NO_EQUALS", "=value", "123BAD=1", "GOOD=line1\nline2"):
            with self.subTest(bad_env=bad_env):
                with self.assertRaises(ValueError):
                    service.parse_env_pairs([bad_env])
        for bad_label in ("", " ", "../escape", "a/b", "a..b", "-leading", ".hidden"):
            with self.subTest(bad_label=bad_label):
                with self.assertRaises(ValueError):
                    service.validate_label(bad_label)

    def test_foreign_macos_file_refused_without_force_and_backed_up_with_force(self):
        target = self.fake_home / "Library" / "LaunchAgents" / "io.github.tokens.serve.plist"
        target.parent.mkdir(parents=True, exist_ok=True)
        foreign_content = "<plist><dict><key>Label</key><string>custom</string></dict></plist>\n"
        target.write_text(foreign_content, encoding="utf-8")

        out, err = io.StringIO(), io.StringIO()
        rc = service.install_service(
            platform="darwin",
            python_executable="/opt/venv/bin/python3",
            home=self.fake_home,
            stream=out,
            err_stream=err,
        )
        self.assertEqual(1, rc)
        self.assertIn("--force", err.getvalue())
        self.assertEqual(foreign_content, target.read_text(encoding="utf-8"))
        self.assertEqual([], self.commands)
        self.assertEqual([], list(target.parent.glob("*.bak-*")))

        out2, err2 = io.StringIO(), io.StringIO()
        rc2 = service.install_service(
            platform="darwin",
            force=True,
            python_executable="/opt/venv/bin/python3",
            home=self.fake_home,
            stream=out2,
            err_stream=err2,
        )
        self.assertEqual(0, rc2, err2.getvalue())
        backup = Path(f"{target}.bak-20261211")
        self.assertTrue(backup.is_file())
        self.assertEqual(foreign_content, backup.read_text(encoding="utf-8"))
        self.assertTrue(service.is_managed_file(target, "macos"))
        self.assertEqual(
            [["launchctl", "bootstrap", "gui/501", str(target)]],
            self.commands,
        )
        self.assertIn(str(backup), out2.getvalue())

    def test_foreign_linux_file_refused_and_force_creates_non_clobbering_backup(self):
        target = self.fake_home / ".config" / "systemd" / "user" / "tokens-serve.service"
        target.parent.mkdir(parents=True, exist_ok=True)
        foreign_content = "[Unit]\nDescription=Handcrafted unit\n"
        target.write_text(foreign_content, encoding="utf-8")
        existing_backup = Path(f"{target}.bak-20261211")
        existing_backup.write_text("earlier backup", encoding="utf-8")

        rc_refuse = service.install_service(
            platform="linux",
            python_executable="/opt/venv/bin/python3",
            home=self.fake_home,
            stream=io.StringIO(),
            err_stream=io.StringIO(),
        )
        self.assertEqual(1, rc_refuse)
        self.assertEqual([], self.commands)

        rc_force = service.install_service(
            platform="linux",
            force=True,
            python_executable="/opt/venv/bin/python3",
            home=self.fake_home,
            stream=io.StringIO(),
            err_stream=io.StringIO(),
        )
        self.assertEqual(0, rc_force)
        self.assertEqual("earlier backup", existing_backup.read_text(encoding="utf-8"))
        second_backup = Path(f"{target}.bak-20261211-1")
        self.assertEqual(foreign_content, second_backup.read_text(encoding="utf-8"))
        self.assertTrue(service.is_managed_file(target, "linux"))
        self.assertEqual(
            [
                ["systemctl", "--user", "daemon-reload"],
                ["systemctl", "--user", "enable", "--now", "tokens-serve.service"],
            ],
            self.commands,
        )

    def test_uninstall_refuses_foreign_file_without_force(self):
        target = self.fake_home / "Library" / "LaunchAgents" / "io.github.tokens.serve.plist"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("<plist><dict/></plist>\n", encoding="utf-8")

        rc = service.uninstall_service(
            platform="darwin",
            home=self.fake_home,
            stream=io.StringIO(),
            err_stream=io.StringIO(),
        )
        self.assertEqual(1, rc)
        self.assertTrue(target.is_file())
        self.assertEqual([], self.commands)

    def test_macos_uninstall_runs_bootout_before_deleting_plist(self):
        import subprocess

        target = self.fake_home / "Library" / "LaunchAgents" / "io.github.tokens.serve.plist"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            service.render_macos_plist(
                python_executable="/opt/venv/bin/python3",
                home=self.fake_home,
            ),
            encoding="utf-8",
        )

        events = []

        def ordered_runner(cmd):
            events.append(("cmd", list(cmd), target.exists()))
            return subprocess.CompletedProcess(list(cmd), 0, stdout="", stderr="")

        rc = service.uninstall_service(
            platform="darwin",
            home=self.fake_home,
            runner=ordered_runner,
            stream=io.StringIO(),
            err_stream=io.StringIO(),
        )
        self.assertEqual(0, rc)
        self.assertFalse(target.exists())
        self.assertEqual(
            [("cmd", ["launchctl", "bootout", "gui/501", str(target)], True)],
            events,
        )

    def test_linux_uninstall_runs_disable_before_deleting_then_daemon_reload(self):
        import subprocess

        target = self.fake_home / ".config" / "systemd" / "user" / "tokens-serve.service"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            service.render_linux_unit(python_executable="/opt/venv/bin/python3"),
            encoding="utf-8",
        )

        events = []

        def ordered_runner(cmd):
            events.append(("cmd", list(cmd), target.exists()))
            return subprocess.CompletedProcess(list(cmd), 0, stdout="", stderr="")

        rc = service.uninstall_service(
            platform="linux",
            home=self.fake_home,
            runner=ordered_runner,
            stream=io.StringIO(),
            err_stream=io.StringIO(),
        )
        self.assertEqual(0, rc)
        self.assertFalse(target.exists())
        self.assertEqual(
            [
                ("cmd", ["systemctl", "--user", "disable", "--now", "tokens-serve.service"], True),
                ("cmd", ["systemctl", "--user", "daemon-reload"], False),
            ],
            events,
        )

    def test_print_does_not_write_files_or_run_commands(self):
        for plat, expected_cmd in (
            ("darwin", "launchctl bootstrap gui/501"),
            ("linux", "systemctl --user enable --now tokens-serve.service"),
        ):
            with self.subTest(platform=plat):
                out = io.StringIO()
                rc = service.print_service(
                    platform=plat,
                    python_executable="/opt/venv/bin/python3",
                    home=self.fake_home,
                    stream=out,
                )
                self.assertEqual(0, rc)
                self.assertIn(expected_cmd, out.getvalue())
                self.assertEqual([], self.commands)
                self.assertEqual([], list(self.fake_home.iterdir()))

    def test_windows_only_prints_instructions_and_exits_zero(self):
        for action_fn in (service.install_service, service.uninstall_service, service.print_service):
            for lang_code, expected_word in (("en", "Task Scheduler"), ("zh", "任务计划程序")):
                with self.subTest(fn=action_fn.__name__, lang=lang_code):
                    out = io.StringIO()
                    kwargs = {
                        "platform": "win32",
                        "lang": lang_code,
                        "stream": out,
                    }
                    if action_fn is not service.uninstall_service:
                        kwargs["python_executable"] = "/opt/venv/bin/python3"
                    if action_fn is not service.print_service:
                        kwargs["home"] = self.fake_home
                        kwargs["err_stream"] = io.StringIO()
                    rc = action_fn(**kwargs)
                    self.assertEqual(0, rc)
                    text = out.getvalue()
                    self.assertIn(expected_word, text)
                    self.assertIn("schtasks", text)
                    self.assertEqual([], self.commands)
                    self.assertEqual([], list(self.fake_home.iterdir()))

    def test_status_when_service_is_stopped(self):
        closed_port = self._closed_port()

        out_en = io.StringIO()
        rc_en = service.service_status(
            port=closed_port,
            platform="darwin",
            home=self.fake_home,
            lang="en",
            stream=out_en,
        )
        self.assertEqual(0, rc_en)
        text_en = out_en.getvalue()
        self.assertIn("Installed: no", text_en)
        self.assertIn(f"Running:   no (127.0.0.1:{closed_port} unreachable)", text_en)
        self.assertIn("Snapshot:  —", text_en)

        out_zh = io.StringIO()
        rc_zh = service.service_status(
            port=closed_port,
            platform="darwin",
            home=self.fake_home,
            lang="zh",
            stream=out_zh,
        )
        self.assertEqual(0, rc_zh)
        text_zh = out_zh.getvalue()
        self.assertIn("已安装:    否", text_zh)
        self.assertIn(f"未运行（无法连接 127.0.0.1:{closed_port}）", text_zh)
        self.assertIn("快照时间:  —", text_zh)

        out_json = io.StringIO()
        rc_json = service.service_status(
            port=closed_port,
            platform="darwin",
            home=self.fake_home,
            as_json=True,
            stream=out_json,
        )
        self.assertEqual(0, rc_json)
        data = json.loads(out_json.getvalue())
        self.assertFalse(data["installed"])
        self.assertFalse(data["running"])
        self.assertIsNone(data["checked_at"])
        self.assertEqual(closed_port, data["port"])

    def test_status_when_service_is_running_reads_api_status_and_infers_port(self):
        import os
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        payload = {
            "snapshot": "snap-42",
            "has_snapshot": True,
            "refreshing": False,
            "checked_at": "2026-12-11T02:15:00+00:00",
            "error": None,
        }
        encoded = json.dumps(payload).encode("utf-8")

        class StatusHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path != "/api/status":
                    self.send_response(404)
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(encoded)))
                self.end_headers()
                self.wfile.write(encoded)

            def log_message(self, *args):
                return

        server = ThreadingHTTPServer(("127.0.0.1", 0), StatusHandler)
        port = server.server_port
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        thread.start()

        target = self.fake_home / "Library" / "LaunchAgents" / "io.github.tokens.serve.plist"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            service.render_macos_plist(
                serve_args=["--port", str(port)],
                python_executable="/opt/venv/bin/python3",
                home=self.fake_home,
            ),
            encoding="utf-8",
        )

        out = io.StringIO()
        try:
            with mock.patch.dict(os.environ, {"HTTP_PROXY": "http://127.0.0.1:1", "ALL_PROXY": "http://127.0.0.1:1"}):
                rc = service.service_status(
                    platform="darwin",
                    home=self.fake_home,
                    lang="en",
                    stream=out,
                )
        finally:
            server.shutdown()
            server.server_close()
            thread.join(5)

        self.assertEqual(0, rc)
        text = out.getvalue()
        self.assertIn("Installed: yes", text)
        self.assertIn(f"Running:   yes (http://127.0.0.1:{port})", text)
        self.assertIn("Snapshot:  2026-12-11T02:15:00+00:00", text)

    def test_cli_registers_service_lazily_without_importing_heavy_modules(self):
        import os
        import subprocess

        self.assertIn("service", cli.RANGES)
        self.assertEqual(".service", cli._LAZY_MODULES["service"])

        env = os.environ.copy()
        env["PYTHONPATH"] = str(SRC)
        env["HOME"] = str(self.fake_home)
        probe = (
            "import sys; from tokens_cli import cli; "
            "assert 'tokens_cli.service' not in sys.modules; "
            "rc = cli.main(['service', 'print', '--lang', 'en']); "
            "heavy = [m for m in ('tokens_cli.readers', 'tokens_cli.outcomes', "
            "'tokens_cli.live_dashboard', 'tokens_cli.doctor', 'tokens_cli.quota') "
            "if m in sys.modules]; "
            "assert rc == 0 and 'tokens_cli.service' in sys.modules and not heavy, (rc, heavy)"
        )
        proc = subprocess.run(
            [sys.executable, "-c", probe],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(0, proc.returncode, proc.stderr)
        self.assertIn("tokens_cli", proc.stdout)

    def test_on_demand_service_preview_is_explicit_and_read_only(self):
        self.assertNotIn("--on-demand", service.build_serve_args(interval=600))
        args = service.build_serve_args(interval=600, on_demand=True)
        self.assertEqual(args, ["--interval", "600", "--on-demand"])
        fields = service._parse_serve_args_fields(args)
        self.assertEqual(fields["flags"], {"--on-demand"})
        self.assertEqual(fields["extra_args"], [])
        with mock.patch("tokens_cli.readers.read_all", side_effect=AssertionError("unexpected scan")):
            for platform in ("macos", "linux"):
                with self.subTest(platform=platform), \
                        mock.patch.object(service, "detect_platform", return_value=platform), \
                        mock.patch("sys.stdout", new_callable=io.StringIO) as out:
                    rc = cli.main(["service", "print", "--interval", "600", "--on-demand"])
                    self.assertEqual(rc, 0)
                    self.assertIn("--on-demand", out.getvalue())
                    self.assertIn("600", out.getvalue())
        self.assertEqual([], self.commands)
        self.assertFalse((self.fake_home / "Library" / "LaunchAgents").exists())
        self.assertFalse((self.fake_home / ".config" / "systemd").exists())

    def test_cli_dispatches_service_install_through_mocked_runner(self):
        import plistlib

        stdout = io.StringIO()
        stderr = io.StringIO()
        with mock.patch.object(service, "detect_platform", return_value="macos"), \
                mock.patch("sys.stdout", stdout), \
                mock.patch("sys.stderr", stderr):
            rc = cli.main([
                "service", "install",
                "--port", "9001",
                "--interval", "600",
                "--env", "TOKENS_PROJECT_ROOTS=/synthetic/code",
                "--lang", "en",
            ])
        self.assertEqual(0, rc, stderr.getvalue())
        plist_path = self.fake_home / "Library" / "LaunchAgents" / "io.github.tokens.serve.plist"
        self.assertTrue(plist_path.is_file())
        parsed = plistlib.loads(plist_path.read_bytes())
        self.assertEqual({"TOKENS_PROJECT_ROOTS": "/synthetic/code"}, parsed["EnvironmentVariables"])
        self.assertIn("--port", parsed["ProgramArguments"])
        self.assertIn("9001", parsed["ProgramArguments"])
        self.assertEqual(
            [["launchctl", "bootstrap", "gui/501", str(plist_path)]],
            self.commands,
        )

    def test_cli_abbreviated_flag_before_service_never_scans_logs(self):
        stderr = io.StringIO()
        with mock.patch("tokens_cli.readers.read_all", side_effect=AssertionError("must not scan logs")), \
                mock.patch("sys.stderr", stderr):
            with self.assertRaises(SystemExit) as ctx:
                cli.main(["--la", "zh", "service"])
        self.assertEqual(2, ctx.exception.code)
        self.assertIn("tokens service", stderr.getvalue())

    def test_docs_cover_service_autostart_and_line_prerequisite(self):
        for rel in ("docs/getting-started.html", "docs/zh/getting-started.html"):
            text = (ROOT / rel).read_text(encoding="utf-8")
            with self.subTest(doc=rel):
                self.assertIn('id="service"', text)
                self.assertIn("tokens service install", text)
                self.assertIn("tokens service status", text)
                self.assertIn("tokens service print", text)
                self.assertIn("tokens service uninstall", text)

        for rel in ("docs/cli.html", "docs/zh/cli.html"):
            text = (ROOT / rel).read_text(encoding="utf-8")
            with self.subTest(doc=rel):
                line_section = text.split('id="line"', 1)[1].split('id="options"', 1)[0]
                self.assertIn("tokens service install", line_section)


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
                self.assertIn(f"invalid value for {flag}: 'bad-value'; expected", message)
                for token in (
                    "YYYY-MM-DD", "YYYY-MM", "today", "yesterday", "7d", "2w", "3m",
                    "this-week", "last-week", "this-month", "last-month",
                ):
                    self.assertIn(token, message)
                # --lang zh lists the Chinese aliases themselves.
                zh_stderr = io.StringIO()
                with mock.patch("sys.stderr", zh_stderr), self.assertRaises(SystemExit) as caught_zh:
                    cli.main(["day", flag, "bad-value", "--lang", "zh"])
                self.assertEqual(2, caught_zh.exception.code)
                zh_message = zh_stderr.getvalue()
                for token in ("今天", "昨天", "本周", "上周", "本月", "上月", "应为"):
                    self.assertIn(token, zh_message)

    def test_help_and_docs_describe_relative_dates(self):
        help_text = cli.build_parser().format_help()
        for token in ("YYYY-MM-DD", "YYYY-MM", "today", "yesterday", "7d", "this-week", "last-month", "本月"):
            self.assertIn(token, help_text)
        for rel in ("docs/cli.html", "docs/zh/cli.html"):
            doc = (ROOT / rel).read_text(encoding="utf-8")
            with self.subTest(doc=rel):
                for token in ("YYYY-MM", "today", "yesterday", "7d", "this-week", "last-month", "本月"):
                    self.assertIn(token, doc)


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
if(ctx.csvCell('\u0000=1') !== "'=1" || ctx.csvCell("a\u0000b") !== "ab") {
  throw new Error("CSV NUL normalization or formula guard failed");
}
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
                self.assertEqual("'" + value.replace("\x00", ""), parsed)

        self.assertEqual("ab", export_cli.csv_cell("a\x00b"))
        self.assertEqual("", export_cli.csv_cell("\x00"))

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

                out_json = export_cli.render_export([], kind=kind, fmt="json")
                parsed_json = json.loads(out_json)
                self.assertEqual(export_cli.EXPORT_SCHEMA, parsed_json["schema"])
                self.assertEqual(kind, parsed_json["kind"])
                self.assertEqual(list(export_cli.COLUMNS_BY_KIND[kind]), parsed_json["columns"])
                self.assertEqual([], parsed_json["rows"])

                out_md_en = export_cli.render_export([], kind=kind, fmt="md", lang="en")
                self.assertIn("No matching records.", out_md_en)
                out_md_zh = export_cli.render_export([], kind=kind, fmt="md", lang="zh")
                self.assertIn("无匹配记录。", out_md_zh)

                out_filtered = export_cli.render_export(
                    [_export_rec(day="2026-01-01")],
                    kind=kind, fmt="csv", since="2026-12-01", until="2026-12-31", bom=False,
                )
                self.assertEqual(
                    [list(export_cli.COLUMNS_BY_KIND[kind])],
                    _parse_export_csv(out_filtered, expect_bom=False),
                )

    def test_json_and_jsonl_exact_parity_and_line_safety(self):
        records = [
            _export_rec(
                source="claude",
                day="2026-12-01",
                model="model\nwith\u2028sep\u2029and\u0085nl",
                parts=(1000, 500, 100, 0, 0),
                session="sess-parity-12345678",
                cwd="/synthetic/repo/pipe|dir`name",
            ),
            _export_rec(
                source="codex",
                day="2026-12-02",
                model="claude-sonnet-5.5",
                parts=(2000, 400, 0, 0, 0),
                session="sess-parity-87654321",
                cwd="/synthetic/repo/second",
            ),
        ]
        for kind in export_cli.KINDS:
            with self.subTest(kind=kind):
                json_text = export_cli.render_export(records, kind=kind, fmt="json")
                jsonl_text = export_cli.render_export(records, kind=kind, fmt="jsonl")
                self.assertFalse(json_text.startswith("\ufeff"))
                self.assertFalse(jsonl_text.startswith("\ufeff"))
                self.assertTrue(jsonl_text.endswith("\n"))
                payload = json.loads(json_text)
                self.assertEqual(export_cli.EXPORT_SCHEMA, payload["schema"])
                self.assertEqual(kind, payload["kind"])
                self.assertEqual(list(export_cli.COLUMNS_BY_KIND[kind]), payload["columns"])
                lines = jsonl_text.splitlines()
                self.assertEqual(len(payload["rows"]), len(lines))
                self.assertEqual(payload["rows"], [json.loads(line) for line in lines])
                for line in lines:
                    self.assertFalse(line.endswith(","))
                    self.assertNotIn("\u2028", line)
                    self.assertNotIn("\u2029", line)
                    self.assertNotIn("\u0085", line)

    def test_json_jsonl_md_anonymize_and_no_path_leak_in_md(self):
        records = [
            _export_rec(
                day="2026-12-01",
                model=f"model-{idx:02d}",
                parts=((10 - idx) * 1000, 0, 0, 0, 0),
                session="secret-session-99887766",
                cwd="/private/client/super-secret-repo",
                ts=f"2026-12-01T10:{59 - idx:02d}:00+00:00",
            )
            for idx in range(10)
        ]
        for fmt in ("json", "jsonl", "md"):
            with self.subTest(fmt=fmt):
                out = export_cli.render_export(records, kind="sessions", fmt=fmt, anonymize=True)
                self.assertNotIn("super-secret-repo", out)
                self.assertNotIn("/private/client", out)
                self.assertNotIn("secret-s", out)
                self.assertNotIn("model-08", out)
                self.assertNotIn("model-09", out)
                self.assertIn("Session-", out)
                self.assertIn("Project-", out)

        # Even without --anonymize, Markdown sessions omits absolute project_path.
        md_plain = export_cli.render_export(records[:1], kind="sessions", fmt="md", anonymize=False)
        self.assertNotIn("/private/client/super-secret-repo", md_plain)
        self.assertIn("super-secret-repo", md_plain)

    def test_markdown_format_gfm_escaping_and_i18n(self):
        self.assertEqual("—", export_cli.md_cell(None))
        self.assertEqual("true", export_cli.md_cell(True))
        self.assertEqual("false", export_cli.md_cell(False))
        self.assertEqual(r"a\\b \| c \`d\` e f", export_cli.md_cell("a\\b | c `d` e\nf"))
        self.assertEqual("x y z", export_cli.md_cell("x\r\ny\u2028z"))

        records = [
            _export_rec(
                source="claude",
                day="2026-12-01",
                model="bad|model`name\nline2",
                parts=(1000, 500, 0, 0, 0),
                session="12345678-aaaa-bbbb",
                cwd="/synthetic/projects/pipe|proj`x",
            ),
        ]
        for kind in export_cli.KINDS:
            expected_cols = len(export_cli.MD_COLUMNS_BY_KIND[kind])
            for lang, heading_marker in (("en", "## "), ("zh", "## ")):
                with self.subTest(kind=kind, lang=lang):
                    md = export_cli.render_export(records, kind=kind, fmt="md", lang=lang)
                    self.assertFalse(md.startswith("\ufeff"))
                    lines = md.strip().splitlines()
                    self.assertTrue(lines[0].startswith(heading_marker))
                    self.assertEqual("", lines[1])
                    header_row, sep_row = lines[2], lines[3]
                    self.assertTrue(header_row.startswith("| ") and header_row.endswith(" |"))
                    self.assertTrue(sep_row.startswith("| ") and sep_row.endswith(" |"))
                    # Verify every unescaped pipe splits to expected_cols cells.
                    def split_gfm(row):
                        return re.split(r"(?<!\\)\|", row.strip("|"))
                    self.assertEqual(expected_cols, len(split_gfm(header_row)))
                    self.assertEqual(expected_cols, len(split_gfm(sep_row)))
                    for data_row in lines[4:]:
                        self.assertEqual(expected_cols, len(split_gfm(data_row)), data_row)
                    if kind == "daily":
                        self.assertIn(r"bad\|model\`name line2", md)
                    if lang == "zh":
                        self.assertRegex(lines[0], r"[\u4e00-\u9fff]")

        # Verify EN Markdown encodes cleanly on legacy Windows cp1252 pipes.
        md_en = export_cli.render_export(records, kind="cost", fmt="md", lang="en")
        encoded = md_en.encode("cp1252")
        self.assertEqual(md_en, encoded.decode("cp1252"))

    def test_atomic_write_leaves_no_partial_or_tmp_file_on_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "out.jsonl"
            target.write_text("existing\n", encoding="utf-8")
            with mock.patch("tokens_cli.export_cli.os.replace", side_effect=OSError("disk full")):
                stderr = io.StringIO()
                with mock.patch("sys.stderr", stderr):
                    rc = export_cli.run_export(
                        [_export_rec()], kind="daily", fmt="jsonl", output=str(target),
                    )
            self.assertEqual(1, rc)
            self.assertEqual("existing\n", target.read_text(encoding="utf-8"))
            self.assertEqual(["out.jsonl"], sorted(p.name for p in Path(tmp).iterdir()))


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

    def test_cli_export_format_flag_outputs_and_no_bom(self):
        records = [_export_rec(day="2026-12-05", model="claude-sonnet-5.5", parts=(1000, 500, 0, 0, 0))]
        with mock.patch("tokens_cli.cli.source_registry.resolve",
                        return_value=(["claude"], [], [], False)), \
                mock.patch("tokens_cli.cli.readers.read_all", return_value=records):
            out_json = io.StringIO()
            with mock.patch("sys.stdout", out_json):
                self.assertEqual(0, cli.main(["export", "--kind", "daily", "--format", "json"]))
            out_jsonl = io.StringIO()
            with mock.patch("sys.stdout", out_jsonl):
                self.assertEqual(0, cli.main(["export", "--kind", "daily", "--format", "jsonl", "--no-bom"]))
            self.assertEqual(
                json.loads(out_json.getvalue())["rows"],
                [json.loads(line) for line in out_jsonl.getvalue().splitlines()],
            )

            out_md = io.StringIO()
            with mock.patch("sys.stdout", out_md):
                self.assertEqual(0, cli.main(["export", "--kind", "cost", "--format", "md", "--lang", "zh"]))
            self.assertIn("费用汇总", out_md.getvalue())

            with tempfile.TemporaryDirectory() as tmp:
                out_file = Path(tmp) / "daily.jsonl"
                self.assertEqual(
                    0,
                    cli.main(["export", "--kind", "daily", "--format", "jsonl", "--output", str(out_file)]),
                )
                raw = out_file.read_bytes()
                self.assertFalse(raw.startswith(b"\xef\xbb\xbf"))
                self.assertEqual(out_jsonl.getvalue(), raw.decode("utf-8"))

    def test_cli_export_flag_validation(self):
        invalid_invocations = [
            ["export", "--csv", "--jsonl"],
            ["export", "--format", "md", "--csv"],
            ["export", "--format", "json", "--jsonl"],
            ["day", "--kind", "daily"],
            ["day", "--csv"],
            ["day", "--jsonl"],
            ["day", "--no-bom"],
            ["export", "--kind", "bogus"],
            ["export", "--format", "bogus"],
        ]
        for argv in invalid_invocations:
            with self.subTest(argv=argv), self.assertRaises(SystemExit) as caught:
                cli.main(argv)
            self.assertEqual(2, caught.exception.code)

        # Invalid --format emits one localized line listing csv, json, jsonl, md.
        for lang, expected in (
            ("en", "csv, json, jsonl, md"),
            ("zh", "csv、json、jsonl、md"),
        ):
            stderr = io.StringIO()
            with self.subTest(lang=lang), mock.patch("sys.stderr", stderr), \
                    self.assertRaises(SystemExit) as caught:
                cli.main(["export", "--format", "parquet", "--lang", lang])
            self.assertEqual(2, caught.exception.code)
            lines = stderr.getvalue().strip().splitlines()
            self.assertEqual(1, len(lines))
            self.assertIn(expected, lines[0])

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
                self.assertIn("--format", text)
                self.assertIn("jsonl", text)
                self.assertIn("md", text)
                self.assertIn("--jsonl", text)
                self.assertIn("--no-bom", text)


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
        secret_cwd = f"/synthetic/alice/private/{secret_project}"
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
            self.assertNotIn("/synthetic/alice/private", blob)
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
            self.assertNotIn("/synthetic/alice", blob)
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

    def test_top_supports_relative_dates(self):
        fixed_now = datetime(2026, 12, 15, 10, 0, 0, tzinfo=ZoneInfo("UTC"))
        records = [
            # 2026-12-08: outside --since 7d (2026-12-09..2026-12-15)
            self._rec(session="tooold01-aaaa", ts="2026-12-08T12:00:00Z", inp=5_000_000),
            # 2026-12-09: inclusive boundary of --since 7d
            self._rec(session="inweek01-aaaa", ts="2026-12-09T12:00:00Z", inp=1_000_000),
            # 2026-12-14: yesterday
            self._rec(session="yest0001-aaaa", ts="2026-12-14T15:00:00Z", inp=2_000_000),
            # 2026-12-15: today
            self._rec(session="today001-aaaa", ts="2026-12-15T08:00:00Z", inp=500_000),
        ]

        class _FrozenDatetime(datetime):
            @classmethod
            def now(cls, tz=None):
                return fixed_now.astimezone(tz) if tz else fixed_now.replace(tzinfo=None)

        cli._ensure_cli_imports()
        with mock.patch.object(cli, "datetime", _FrozenDatetime), \
                mock.patch.object(top, "datetime", _FrozenDatetime), \
                mock.patch.object(cli.readers, "read_all", return_value=records), \
                mock.patch("tokens_cli.outcomes._reference_rates", return_value=self._RATES):
            out_7d = io.StringIO()
            with mock.patch("sys.stdout", out_7d):
                rc = cli.main(["top", "--source", "claude", "--since", "7d", "--json"])
            self.assertEqual(0, rc)
            payload_7d = json.loads(out_7d.getvalue())
            self.assertEqual("2026-12-09", payload_7d["range"]["since"])
            self.assertEqual("2026-12-15", payload_7d["range"]["until"])
            self.assertFalse(payload_7d["range"]["is_today"])
            self.assertEqual(
                ["yest0001", "inweek01", "today001"],
                [row["session"] for row in payload_7d["sessions"]],
            )

            out_yest = io.StringIO()
            with mock.patch("sys.stdout", out_yest):
                rc = cli.main([
                    "top", "--source", "claude",
                    "--since", "yesterday", "--until", "yesterday", "--json",
                ])
            self.assertEqual(0, rc)
            payload_yest = json.loads(out_yest.getvalue())
            self.assertEqual("2026-12-14", payload_yest["range"]["since"])
            self.assertEqual("2026-12-14", payload_yest["range"]["until"])
            self.assertEqual(["yest0001"], [row["session"] for row in payload_yest["sessions"]])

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


class ColdStartHintTests(unittest.TestCase):
    class _FakeTTY(io.StringIO):
        def isatty(self):
            return True

    def test_hint_prints_only_on_tty_stderr_when_exceeding_delay(self):
        import threading
        import time

        flushed = None

        def slow_read(**_kwargs):
            if flushed is None:  # non-TTY case, where no timer should fire
                time.sleep(0.06)
            else:
                self.assertTrue(flushed.wait(3), "the hint must be flushed during the read")
            return [{"source": "claude", "ts": "2026-07-01T10:00:00Z", "date": "2026-07-01",
                     "model": "claude-sonnet-4", "input": 10, "output": 5,
                     "cache_read": 0, "cache_write": 0, "total": 15,
                     "session": "s1", "cwd": None,
                     "billing": {"v": 1, "present": {"input": True, "output": True,
                                 "cache_read": False, "cache_write": False},
                                 "raw": {"input": 10, "output": 5,
                                         "cache_read": None, "cache_write": None},
                                 "parts": [10, 5, 0, 0, 0], "uncertain": False, "reasons": []}}]

        # 1. Non-TTY stderr: never prints even when reading exceeds delay.
        out_nontty, err_nontty = io.StringIO(), io.StringIO()
        with mock.patch("tokens_cli.cli.source_registry.resolve",
                        return_value=(["claude"], [], [], False)), \
                mock.patch.object(cli, "COLD_START_HINT_DELAY", 0.01), \
                mock.patch("tokens_cli.cli.readers.read_all", side_effect=slow_read), \
                mock.patch("sys.stdout", out_nontty), \
                mock.patch("sys.stderr", err_nontty):
            rc = cli.main(["day", "--lang", "en"])
        self.assertEqual(0, rc)
        self.assertEqual("", err_nontty.getvalue())

        # 2. TTY stderr + fast read (below delay): stays silent.
        out_fast, err_fast = io.StringIO(), self._FakeTTY()
        with mock.patch("tokens_cli.cli.source_registry.resolve",
                        return_value=(["claude"], [], [], False)), \
                mock.patch.object(cli, "COLD_START_HINT_DELAY", 5.0), \
                mock.patch("tokens_cli.cli.readers.read_all", return_value=[
                    {"source": "claude", "ts": "2026-07-01T10:00:00Z", "date": "2026-07-01",
                     "model": "claude-sonnet-4", "input": 10, "output": 5,
                     "cache_read": 0, "cache_write": 0, "total": 15,
                     "session": "s1", "cwd": None}]), \
                mock.patch("sys.stdout", out_fast), \
                mock.patch("sys.stderr", err_fast):
            rc = cli.main(["day", "--lang", "zh"])
        self.assertEqual(0, rc)
        self.assertEqual("", err_fast.getvalue())

        # 3. TTY stderr + slow read: prints one line in en / zh to stderr only.
        for lang, expected in (
            ("en", cli.COLD_START_HINT_TEXT["en"]["reading"]),
            ("zh", cli.COLD_START_HINT_TEXT["zh"]["reading"]),
        ):
            with self.subTest(lang=lang):
                out_tty, err_tty = io.StringIO(), self._FakeTTY()
                # Let the real timer fire before completing the synthetic read.
                # A fixed 60 ms sleep races the scheduler on a busy machine.
                flushed = threading.Event()
                err_tty.flush = flushed.set
                with mock.patch("tokens_cli.cli.source_registry.resolve",
                                return_value=(["claude"], [], [], False)), \
                        mock.patch.object(cli, "COLD_START_HINT_DELAY", 0.01), \
                        mock.patch("tokens_cli.cli.readers.read_all", side_effect=slow_read), \
                        mock.patch("sys.stdout", out_tty), \
                        mock.patch("sys.stderr", err_tty):
                    rc = cli.main(["day", "--lang", lang])
                self.assertEqual(0, rc)
                self.assertEqual(expected + "\n", err_tty.getvalue())
                self.assertNotIn(expected, out_tty.getvalue())

    def test_tokens_line_never_emits_progress_hint_even_on_tty(self):
        import time

        def slow_fetch(*_args, **_kwargs):
            time.sleep(0.04)
            return None

        for argv in (["line"], ["--po", "8765", "line"]):
            with self.subTest(argv=argv):
                out_tty, err_tty = io.StringIO(), self._FakeTTY()
                with mock.patch.object(cli, "COLD_START_HINT_DELAY", 0.0), \
                        mock.patch.object(line, "fetch_line", side_effect=slow_fetch), \
                        mock.patch("sys.stdout", out_tty), \
                        mock.patch("sys.stderr", err_tty):
                    rc = cli.main(argv)
                self.assertEqual(0, rc)
                self.assertEqual("", err_tty.getvalue())
                self.assertIn(line.PLACEHOLDER, out_tty.getvalue())

    def test_json_and_serve_never_emit_progress_hint_even_on_tty(self):
        import time

        sample_record = {
            "source": "claude", "ts": "2026-07-01T10:00:00Z", "date": "2026-07-01",
            "model": "claude-sonnet-4", "input": 10, "output": 5,
            "cache_read": 0, "cache_write": 0, "total": 15,
            "session": "s1", "cwd": None,
            "billing": {"v": 1, "present": {"input": True, "output": True,
                        "cache_read": False, "cache_write": False},
                        "raw": {"input": 10, "output": 5,
                                "cache_read": None, "cache_write": None},
                        "parts": [10, 5, 0, 0, 0], "uncertain": False, "reasons": []},
        }

        def slow_read(**_kwargs):
            time.sleep(0.05)
            return [dict(sample_record)]

        def slow_quota(**_kwargs):
            time.sleep(0.05)
            return {"sources": ["claude"], "windows": {}}

        def slow_models(**_kwargs):
            time.sleep(0.05)
            return {"sources": ["claude"], "models": []}

        # --json subcommands must stay silent on TTY stderr even when slow.
        for argv, extra_patches in (
            (["top", "--json", "--lang", "zh"], [
                mock.patch("tokens_cli.cli.readers.read_all", side_effect=slow_read),
            ]),
            (["outcomes", "--json", "--lang", "en"], [
                mock.patch("tokens_cli.cli.readers.read_all", side_effect=slow_read),
                mock.patch("tokens_cli.cli.outcomes.build_outcomes", return_value={"sessions": []}),
            ]),
            (["quota", "--json", "--lang", "zh"], [
                mock.patch("tokens_cli.cli.quota.collect", side_effect=slow_quota),
            ]),
            (["doctor", "--json", "--lang", "en"], [
                mock.patch("tokens_cli.cli.doctor.collect", return_value={"sources": []}),
                mock.patch("tokens_cli.cli.readers.read_all", side_effect=slow_read),
                mock.patch("tokens_cli.cli.doctor.collect_pricing_coverage", return_value={}),
                mock.patch("tokens_cli.cli.doctor.collect_attribution_coverage", return_value={}),
            ]),
            (["doctor", "--models", "--json", "--lang", "zh"], [
                mock.patch("tokens_cli.cli.doctor.collect_models", side_effect=slow_models),
            ]),
        ):
            with self.subTest(argv=argv):
                out_tty, err_tty = io.StringIO(), self._FakeTTY()
                with mock.patch("tokens_cli.cli.source_registry.resolve",
                                return_value=(["claude"], [], [], False)), \
                        mock.patch.object(cli, "COLD_START_HINT_DELAY", 0.01), \
                        mock.patch("sys.stdout", out_tty), \
                        mock.patch("sys.stderr", err_tty):
                    for p in extra_patches:
                        p.start()
                    try:
                        rc = cli.main(argv)
                    finally:
                        for p in reversed(extra_patches):
                            p.stop()
                self.assertEqual(0, rc)
                self.assertEqual("", err_tty.getvalue())
                json.loads(out_tty.getvalue())

        # `tokens serve` never enters _ColdStartHint even on TTY stderr.
        class _FakeServer:
            server_address = ("127.0.0.1", 8765)

            def serve_forever(self, poll_interval=0.25):
                raise KeyboardInterrupt()

            def server_close(self):
                pass

        def slow_create_server(*_args, **_kwargs):
            time.sleep(0.05)
            return _FakeServer()

        out_tty, err_tty = io.StringIO(), self._FakeTTY()
        with mock.patch("tokens_cli.cli.source_registry.resolve",
                        return_value=(["claude"], [], [], False)), \
                mock.patch.object(cli, "COLD_START_HINT_DELAY", 0.01), \
                mock.patch("tokens_cli.cli.live_dashboard.create_server",
                           side_effect=slow_create_server), \
                mock.patch("sys.stdout", out_tty), \
                mock.patch("sys.stderr", err_tty):
            rc = cli.main(["serve", "--lang", "zh"])
        self.assertEqual(0, rc)
        self.assertEqual("", err_tty.getvalue())


class BadInputCliTests(unittest.TestCase):
    """Bad CLI input: exit 2, one clear localized line, no traceback/usage dump."""

    def run_bad(self, argv):
        err, out = io.StringIO(), io.StringIO()
        with mock.patch("tokens_cli.cli.readers.read_all",
                        side_effect=AssertionError("logs must not be read for bad input")), \
                mock.patch("sys.stderr", err), mock.patch("sys.stdout", out):
            with self.assertRaises(SystemExit) as caught:
                cli.main(argv)
        self.assertEqual(2, caught.exception.code, err.getvalue())
        lines = [line for line in err.getvalue().strip().splitlines() if line.strip()]
        self.assertEqual(1, len(lines), err.getvalue())
        self.assertNotIn("Traceback", err.getvalue())
        self.assertNotIn("usage:", lines[0].lower())
        return lines[0]

    def test_invalid_date_names_flag_value_and_format(self):
        for flag in ("--since", "--until"):
            with self.subTest(flag=flag):
                line = self.run_bad(["day", flag, "2026-13-40"])
                self.assertTrue(line.startswith("tokens: error:"), line)
                self.assertIn(flag, line)
                self.assertIn("2026-13-40", line)
                self.assertIn("YYYY-MM-DD", line)
                zh = self.run_bad(["day", flag, "2026-13-40", "--lang", "zh"])
                self.assertTrue(zh.startswith("tokens: 参数错误："), zh)
                self.assertIn(flag, zh)
                self.assertIn("2026-13-40", zh)
                self.assertIn("应为", zh)

    def test_since_after_until_is_reported_with_dates(self):
        line = self.run_bad(["day", "--since", "2026-12-10", "--until", "2026-12-01"])
        self.assertIn("--since must not be after --until", line)
        self.assertIn("2026-12-10", line)
        zh = self.run_bad(["day", "--since", "2026-12-10", "--until", "2026-12-01", "--lang", "zh"])
        self.assertIn("--since", zh)
        self.assertIn("不能晚于", zh)

    def test_bad_source_lists_allowed_values(self):
        line = self.run_bad(["day", "--source", "nope"])
        self.assertIn("--source", line)
        self.assertIn("'nope'", line)
        self.assertIn("antigravity", line)
        self.assertIn("opencode", line)
        zh = self.run_bad(["day", "--source", "nope", "--lang", "zh"])
        self.assertIn("--source 的值 'nope' 无效", zh)
        self.assertIn("可选值", zh)

    def test_numeric_options_reject_bad_values(self):
        cases = [
            ("--days", "-1"), ("--days", "abc"), ("--days", "999999999999"),
            ("--weeks", "0"), ("--months", "abc"), ("--limit", "0"),
            ("--interval", "0"), ("--interval", "inf"), ("--port", "70000"), ("--port", "abc"),
        ]
        for flag, value in cases:
            command = "top" if flag == "--limit" else ("serve" if flag in ("--interval", "--port") else "day")
            with self.subTest(flag=flag, value=value):
                line = self.run_bad([command, flag, value])
                self.assertIn(flag, line)
                self.assertIn(repr(value), line)
                self.assertIn("expected", line)
                zh = self.run_bad([command, flag, value, "--lang", "zh"])
                self.assertIn(f"{flag} 的值 {repr(value)} 无效", zh)
                self.assertIn("应为", zh)

    def test_bad_timezone_shows_an_iana_example(self):
        line = self.run_bad(["day", "--timezone", "Mars/Base"])
        self.assertIn("--timezone", line)
        self.assertIn("Mars/Base", line)
        self.assertIn("Europe/Berlin", line)
        zh = self.run_bad(["day", "--timezone", "Mars/Base", "--lang", "zh"])
        self.assertIn("IANA 时区", zh)

    def test_conflicting_and_foreign_options(self):
        cases = [
            (["export", "--csv", "--jsonl"], "--csv and --jsonl cannot be used together",
             "--csv 和 --jsonl 不能同时使用"),
            (["day", "--kind", "daily"], "--kind requires export mode", "--kind 只能用于 export 模式"),
            (["day", "--models"], "--models requires doctor mode", "--models 只能用于 doctor 模式"),
            (["day", "--format", "{cost}"], "--format requires line or export mode", "--format 只能用于 line 或 export 模式"),
            (["day", "--no-bom"], "--no-bom requires export mode", "--no-bom 只能用于 export 模式"),
        ]
        for argv, en_text, zh_text in cases:
            with self.subTest(argv=argv):
                self.assertEqual(en_text, self.run_bad(argv).split("error: ", 1)[1])
                self.assertEqual(zh_text, self.run_bad([*argv, "--lang", "zh"]).split("参数错误：", 1)[1])

    def test_unrecognized_argument_and_missing_value(self):
        line = self.run_bad(["day", "--bogus"])
        self.assertIn("unrecognized argument: --bogus", line)
        zh = self.run_bad(["day", "--bogus", "--lang", "zh"])
        self.assertIn("无法识别的参数：--bogus", zh)
        missing = self.run_bad(["day", "--since"])
        self.assertEqual("missing value for --since", missing.split("error: ", 1)[1])
        missing_zh = self.run_bad(["day", "--since", "--lang", "zh"])
        self.assertIn("--since 缺少参数值", missing_zh)

    def test_unknown_subcommand_is_one_localized_line(self):
        line = self.run_bad(["bogus"])
        self.assertIn("unknown command 'bogus'", line)
        self.assertIn("doctor", line)
        zh = self.run_bad(["bogus", "--lang", "zh"])
        self.assertIn("未知的子命令 'bogus'", zh)

    def test_line_and_service_errors_follow_lang(self):
        line = self.run_bad(["line", "--days", "abc", "--lang", "zh"])
        self.assertTrue(line.startswith("tokens line: 参数错误："), line)
        self.assertIn("--days", line)
        port = self.run_bad(["line", "--port", "abc", "--lang", "zh"])
        self.assertIn("--port", port)
        self.assertIn("无效", port)
        service = self.run_bad(["service", "install", "--timezone", "Mars/Base", "--lang", "zh"])
        self.assertTrue(service.startswith("tokens service install: 参数错误："), service)
        self.assertIn("--timezone", service)
        self.assertIn("IANA", service)
        svc_order = self.run_bad(["service", "install", "--since", "2026-12-10",
                                  "--until", "2026-12-01", "--lang", "zh"])
        self.assertIn("不能晚于", svc_order)
        svc_inf = self.run_bad(["service", "install", "--interval", "inf"])
        self.assertIn("--interval", svc_inf)
        self.assertIn("'inf'", svc_inf)

    def test_invalid_env_lang_reports_env_var_and_value(self):
        with mock.patch.dict("os.environ", {"TOKENS_LANG": "fr"}, clear=False):
            line = self.run_bad(["day"])
        self.assertIn("TOKENS_LANG", line)
        self.assertIn("'fr'", line)
        self.assertNotIn("None", line)


class PerCommandHelpTests(unittest.TestCase):
    """`tokens <command> --help` lists only that command's options in en/zh."""

    FLAG_RE = re.compile(r"--[a-z][a-z-]+")
    MAIN_COMMANDS = ("day", "week", "month", "all", "dashboard", "demo", "serve",
                     "doctor", "quota", "outcomes", "digest", "top", "export")

    def help_output(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch("sys.stdout", out), mock.patch("sys.stderr", err):
            try:
                code = cli.main(argv)
            except SystemExit as exc:
                code = exc.code
        return code, out.getvalue() + err.getvalue()

    def flags(self, text):
        return set(self.FLAG_RE.findall(text))

    def test_each_command_help_lists_only_its_own_options(self):
        for command in self.MAIN_COMMANDS:
            with self.subTest(command=command):
                code, text = self.help_output([command, "--help"])
                self.assertEqual(0, code, text)
                expected = cli._COMMAND_OPTIONS[command] | {"--version", "--help"}
                self.assertEqual(expected, self.flags(text), text)
                self.assertIn("Examples:", text)
                examples = re.findall(r"^  tokens " + re.escape(command) + r"\b", text, re.M)
                self.assertGreaterEqual(len(examples), 2, text)

    def test_examples_of_foreign_options_are_absent(self):
        cases = {
            "day": ("--kind", "--csv", "--jsonl", "--format", "--day", "--copy",
                    "--interval", "--port", "--limit", "--models", "--json"),
            "export": ("--day", "--copy", "--interval", "--port",
                       "--limit", "--models", "--json", "--html", "--dashboard"),
            "line": ("--since", "--until", "--source", "--models", "--kind", "--output"),
            "service": ("--since", "--until", "--format", "--kind", "--limit", "--json"),
        }
        for command, excluded in cases.items():
            with self.subTest(command=command):
                _, text = self.help_output([command, "--help"])
                flags = self.flags(text)
                for flag in excluded:
                    self.assertNotIn(flag, flags)

    def test_service_and_line_help_are_scoped_and_have_examples(self):
        expected = {
            ("service",): {"--lang", "--help"},
            ("service", "install"): {"--label", "--env", "--port", "--interval", "--source",
                                     "--since", "--until", "--timezone", "--anonymize",
                                     "--no-cache", "--on-demand", "--lang", "--force", "--help"},
            ("service", "status"): {"--label", "--port", "--json", "--tail-logs", "--lang", "--help"},
            ("line",): {"--port", "--format", "--lang", "--stdin-session", "--json", "--help"},
        }
        for argv, flags in expected.items():
            with self.subTest(argv=argv):
                code, text = self.help_output([*argv, "--help"])
                self.assertEqual(0, code, text)
                self.assertEqual(flags, self.flags(text), text)
                self.assertTrue("Examples:" in text or "examples:" in text, text)

    def test_help_is_localized_in_chinese(self):
        cjk = re.compile(r"[\u4e00-\u9fff]")
        for argv in [*[ [c] for c in self.MAIN_COMMANDS ], ["line"], ["service"], ["service", "install"], ["service", "status"]]:
            with self.subTest(argv=argv):
                _, en_text = self.help_output([*argv, "--help"])
                code, zh_text = self.help_output([*argv, "--help", "--lang", "zh"])
                self.assertEqual(0, code, zh_text)
                self.assertEqual(self.flags(en_text), self.flags(zh_text), zh_text)
                self.assertRegex(zh_text, cjk)
                self.assertIn("示例", zh_text)
                self.assertNotIn("Examples:", zh_text)

    def test_overview_help_still_lists_every_command_and_option(self):
        code, text = self.help_output(["--help"])
        self.assertEqual(0, code, text)
        for command in cli.RANGES:
            self.assertIn(command, text)
        all_options = {flag for flag, _ in cli._OPTION_HELP} | {"--help"}
        self.assertEqual(all_options, self.flags(text))
        code, zh_text = self.help_output(["--help", "--lang", "zh"])
        self.assertEqual(0, code, zh_text)
        self.assertIn("报告模式或子命令", zh_text)
        self.assertEqual(all_options, self.flags(zh_text))

    def test_help_edge_cases_keep_argparse_order(self):
        code, text = self.help_output(["day", "--help", "--bogus"])
        self.assertEqual(0, code, text)
        self.assertIn("tokens day", text)
        stderr = io.StringIO()
        with mock.patch("sys.stderr", stderr), self.assertRaises(SystemExit) as caught:
            cli.main(["bogus", "--help"])
        self.assertEqual(2, caught.exception.code)
        self.assertIn("unknown command 'bogus'", stderr.getvalue())
        with mock.patch("sys.stderr", io.StringIO()), self.assertRaises(SystemExit) as caught:
            cli.main(["--lang", "xx", "--help"])
        self.assertEqual(2, caught.exception.code)
        code, text = self.help_output(["--version", "--help"])
        self.assertEqual(0, code, text)
        self.assertNotIn("usage:", text)

    def test_every_listed_command_option_is_accepted_by_configure(self):
        sample_values = {
            "--lang": ["en"],
            "--timezone": ["UTC"],
            "--no-cache": [],
            "--source": ["claude"],
            "--since": ["2026-12-01"],
            "--until": ["2026-12-02"],
            "--days": ["7"],
            "--weeks": ["4"],
            "--months": ["3"],
            "--html": [],
            "--dashboard": [],
            "--anonymize": [],
            "--open": [],
            "--output": ["/tmp/tokens-help-check"],
            "--models": [],
            "--paths": [],
            "--ccr": [],
            "--markdown": [],
            "--route": [],
            "--exclude": ["codex,opencode"],
            "--batch-budget": [],
            "--safety-margin": ["20"],
            "--json": [],
            "--limit": ["5"],
            "--kind": ["daily"],
            "--csv": [],
            "--jsonl": [],
            "--no-bom": [],
            "--format": ["{cost}"],
            "--day": [],
            "--compare": [],
            "--copy": [],
            "--on-demand": [],
            "--interval": ["10"],
            "--port": ["8765"],
        }
        orig_out, orig_tz = config.OUT_DIR, config.TZ
        try:
            for command in self.MAIN_COMMANDS:
                _, text = self.help_output([command, "--help"])
                listed = self.flags(text) - {"--help", "--version"}
                for flag in sorted(listed):
                    argv = [command, flag, *sample_values[flag]]
                    if flag == "--format" and command == "export":
                        argv = [command, flag, "csv"]
                    if flag == "--anonymize" and command in ("day", "week", "month", "all"):
                        argv.append("--dashboard")
                    if flag == "--markdown" and command == "doctor":
                        argv.append("--paths")
                    if flag in ("--markdown", "--json") and command == "digest":
                        argv.append("--compare")
                    if flag == "--exclude" and command == "quota":
                        argv.append("--route")
                    if flag == "--safety-margin" and command == "quota":
                        argv.append("--batch-budget")
                    with self.subTest(command=command, flag=flag):
                        parser = cli.build_parser("en")
                        args = parser.parse_args(argv)
                        cli._configure(args, parser)
            # outcomes rejects --anonymize, so its help must not advertise it.
            _, outcomes_help = self.help_output(["outcomes", "--help"])
            self.assertNotIn("--anonymize", self.flags(outcomes_help))
        finally:
            config.OUT_DIR = orig_out
            config.TZ = orig_tz


class UnifiedRecordRatesDownstreamTests(unittest.TestCase):
    """Regression coverage for line, export_cli, and top reusing outcomes._record_rates."""

    def test_line_export_and_top_honor_evidence_flags_and_litellm_gating(self):
        from datetime import date, datetime, timezone
        from decimal import Decimal
        from tokens_cli import dashboard_payload, export_cli, line, outcomes, pricing_catalog, top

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

                day = "2026-12-26"
                records = [
                    {
                        "source": "antigravity", "model": "gemini-4-neon-s", "neon_reference": True,
                        "date": day, "ts": f"{day}T10:00:00Z", "session": "aaaa1111-neon",
                        "cwd": "/synthetic/neon", "input": 1_000_000, "output": 0,
                        "cache_read": 0, "cache_write": 0, "total": 1_000_000,
                        "billing": {"v": 1, "uncertain": False, "parts": [1_000_000, 0, 0, 0, 0]},
                    },
                    {
                        "source": "antigravity", "model": "gemini-4-hydrogen-tiered-high", "hydrogen_reference": True,
                        "date": day, "ts": f"{day}T10:05:00Z", "session": "bbbb2222-hyd",
                        "cwd": "/synthetic/hyd", "input": 1_000_000, "output": 0,
                        "cache_read": 0, "cache_write": 0, "total": 1_000_000,
                        "billing": {"v": 1, "uncertain": False, "parts": [1_000_000, 0, 0, 0, 0]},
                    },
                    {
                        "source": "opencode", "model": "deepseek-v4.1-flash-free", "zen_free": True,
                        "date": day, "ts": f"{day}T10:10:00Z", "session": "cccc3333-zen",
                        "cwd": "/synthetic/zen", "input": 1_000_000, "output": 0,
                        "cache_read": 0, "cache_write": 0, "total": 1_000_000,
                        "billing": {"v": 1, "uncertain": False, "parts": [1_000_000, 0, 0, 0, 0]},
                    },
                    {
                        "source": "codex", "model": "openai/gpt-bare-only",
                        "date": day, "ts": f"{day}T10:15:00Z", "session": "dddd4444-bare",
                        "cwd": "/synthetic/bare", "input": 1_000_000, "output": 0,
                        "cache_read": 0, "cache_write": 0, "total": 1_000_000,
                        "billing": {"v": 1, "uncertain": False, "parts": [1_000_000, 0, 0, 0, 0]},
                    },
                    {
                        "source": "opencode", "model": "gemini-4-alias",
                        "date": day, "ts": f"{day}T10:20:00Z", "session": "eeee5555-blk",
                        "cwd": "/synthetic/blk", "input": 1_000_000, "output": 0,
                        "cache_read": 0, "cache_write": 0, "total": 1_000_000,
                        "billing": {"v": 1, "uncertain": False, "parts": [1_000_000, 0, 0, 0, 0]},
                    },
                ]
                # Expected priced total: $3 + $1.50 + $0 + $2 = $6.50 (gemini-4-alias blocked on opencode)
                payload = dashboard_payload.build_payload(
                    records, since=day, until=day,
                    sources=["antigravity", "opencode", "codex"],
                    generated_at=datetime(2026, 12, 26, 18, 0, tzinfo=timezone.utc),
                    session_titles={}, include_quota=False,
                )
                cost_usd, _top_src, _top_share, unpriced_share, _month_usd = line._compute_cost_and_sources(payload, day)
                self.assertAlmostEqual(6.5, cost_usd, places=6)
                self.assertAlmostEqual(0.2, unpriced_share, places=4)
                # Hidden model_entry stays None in _price_cost_row.
                rates_now = outcomes._reference_rates()
                self.assertIsNone(
                    line._price_cost_row(
                        {"source": "antigravity", "model": "gemini-4-neon-s", "neon_reference": True, "hidden": True},
                        [1_000_000, 0, 0, 0, 0], False, [0, 1, 2, 3, 4], rates_now, Decimal,
                    )
                )
                sess = line.summarize_session_costs(records, since=day, until=day)
                self.assertEqual(3.0, sess["aaaa1111-neon"]["cost_usd"])
                self.assertEqual(1.5, sess["bbbb2222-hyd"]["cost_usd"])
                self.assertEqual(0.0, sess["cccc3333-zen"]["cost_usd"])
                self.assertEqual(2.0, sess["dddd4444-bare"]["cost_usd"])
                self.assertIsNone(sess["eeee5555-blk"]["cost_usd"])
                self.assertEqual({}, line.summarize_session_costs(records, since=day, until=day, anonymize=True))

                # export_cli cost + anonymize + plain dict compatibility
                cost_rows = export_cli.build_cost_rows(records, since=day, until=day)
                by_pair = {(r["source"], r["model"]): r for r in cost_rows if r["row_type"] == "entry"}
                self.assertEqual("3", by_pair[("antigravity", "gemini-4-neon-s")]["estimated_cost"])
                self.assertEqual("1.5", by_pair[("antigravity", "gemini-4-hydrogen-tiered-high")]["estimated_cost"])
                self.assertEqual("0", by_pair[("opencode", "deepseek-v4.1-flash-free")]["estimated_cost"])
                self.assertEqual("2", by_pair[("codex", "openai/gpt-bare-only")]["estimated_cost"])
                self.assertEqual("pending", by_pair[("opencode", "gemini-4-alias")]["status"])
                self.assertIsNone(by_pair[("opencode", "gemini-4-alias")]["input_rate"])
                anon_cost_rows = export_cli.build_cost_rows(records, since=day, until=day, anonymize=True)
                self.assertTrue(any(r["row_type"] == "summary" and r["priced_subtotal"] == "6.5" for r in anon_cost_rows))

                # top.build_top + legacy _price_buckets compatibility
                top_rep = top.build_top(records, since=day, until=day, limit=10, today=date(2026, 12, 26))
                self.assertAlmostEqual(6.5, top_rep["totals"]["cost_usd"], places=6)
                self.assertEqual(1_000_000, top_rep["totals"]["unpriced_tokens"])
                self.assertEqual(
                    {"custom": Decimal("4")},
                    top._price_buckets(
                        {"custom": [1_000_000, 0, 0, 0, 0]},
                        {"custom": [Decimal("4"), Decimal("8"), None, None, None]},
                    ),
                )
                # Non-Mapping rates_table degrades cleanly to unpriced without raising.
                self.assertIsNone(
                    line._price_cost_row(
                        {"source": "claude", "model": "claude-opus-5.5", "hidden": False},
                        [1_000_000, 0, 0, 0, 0], False, [0, 1, 2, 3, 4], 123, Decimal,
                    )
                )
                self.assertEqual({}, top._price_buckets({"custom": [1_000_000, 0, 0, 0, 0]}))
                self.assertEqual({}, top._price_buckets({"custom": [1_000_000, 0, 0, 0, 0]}, 123))

                # P1-2: Unanimous evidence in export_cli.build_cost_rows must revoke neon_reference
                # when a same-bucket uncertain=True or bad_total record lacks the flag (both orders),
                # matching dashboard_payload + line.summarize_snapshot.
                neon_good = records[0]
                neon_uncertain = {
                    "source": "antigravity", "model": "gemini-4-neon-s",
                    "date": day, "ts": f"{day}T10:30:00Z", "session": "ffff6666-unc",
                    "input": 0, "output": 0, "cache_read": 0, "cache_write": 0, "total": 500,
                    "billing": {"v": 1, "uncertain": True, "parts": [0, 0, 0, 0, 0]},
                }
                neon_bad_total = {
                    "source": "antigravity", "model": "gemini-4-neon-s",
                    "date": day, "ts": f"{day}T10:31:00Z", "session": "ffff7777-bad",
                    "input": 100, "output": 0, "cache_read": 0, "cache_write": 0, "total": -1,
                    "billing": {"v": 1, "uncertain": False, "parts": [100, 0, 0, 0, 0]},
                }
                for pair in (
                    [neon_good, neon_uncertain],
                    [neon_uncertain, neon_good],
                    [neon_good, neon_bad_total],
                    [neon_bad_total, neon_good],
                ):
                    dp_mix = dashboard_payload.build_payload(
                        pair, since=day, until=day, sources=["antigravity"],
                        generated_at=datetime(2026, 12, 26, 18, 0, tzinfo=timezone.utc),
                        session_titles={}, include_quota=False,
                    )
                    self.assertNotIn("neon_reference", dp_mix["cost"]["models"][0])
                    self.assertIsNone(line.summarize_snapshot(dp_mix)["cost_usd"])
                    exp_entries = [r for r in export_cli.build_cost_rows(pair, since=day, until=day) if r["row_type"] == "entry"]
                    self.assertEqual(1, len(exp_entries))
                    self.assertEqual("pending", exp_entries[0]["status"])
                    self.assertIsNone(exp_entries[0]["estimated_cost"])
                    self.assertIsNone(exp_entries[0]["input_rate"])

                # P2-2: anonymize=True must ignore local pricing-overrides-v1.json in line, export_cli, and top.
                from tokens_cli import pricing_overrides
                pricing_overrides.set_override(
                    "claude-opus-5.5", input_rate="9.99", output_rate="20", cache_dir=tmp,
                )
                outcomes._reference_rates._catalog_sig = None
                outcomes._reference_rates._cache = None
                opus_rec = {
                    "source": "claude", "model": "claude-opus-5.5",
                    "date": day, "ts": f"{day}T11:00:00Z", "session": "99990000-opus",
                    "cwd": "/synthetic/opus", "input": 1_000_000, "output": 0,
                    "cache_read": 0, "cache_write": 0, "total": 1_000_000,
                    "billing": {"v": 1, "uncertain": False, "parts": [1_000_000, 0, 0, 0, 0]},
                }
                dp_normal = dashboard_payload.build_payload(
                    [opus_rec], since=day, until=day, sources=["claude"], anonymize=False,
                    generated_at=datetime(2026, 12, 26, 18, 0, tzinfo=timezone.utc),
                    session_titles={}, include_quota=False,
                )
                dp_anon = dashboard_payload.build_payload(
                    [opus_rec], since=day, until=day, sources=["claude"], anonymize=True,
                    generated_at=datetime(2026, 12, 26, 18, 0, tzinfo=timezone.utc),
                    session_titles={}, include_quota=False,
                )
                self.assertAlmostEqual(9.99, line.summarize_snapshot(dp_normal)["cost_usd"], places=6)
                self.assertAlmostEqual(4.0, line.summarize_snapshot(dp_anon)["cost_usd"], places=6)

                self.assertEqual("9.99", export_cli.build_daily_rows([opus_rec], since=day, until=day, anonymize=False)[0]["estimated_cost"])
                self.assertEqual("4", export_cli.build_daily_rows([opus_rec], since=day, until=day, anonymize=True)[0]["estimated_cost"])
                self.assertEqual("9.99", export_cli.build_cost_rows([opus_rec], since=day, until=day, anonymize=False)[0]["estimated_cost"])
                self.assertEqual("4", export_cli.build_cost_rows([opus_rec], since=day, until=day, anonymize=True)[0]["estimated_cost"])
                self.assertEqual("4", export_cli.build_cost_rows([opus_rec], since=day, until=day, anonymize=True)[0]["input_rate"])
                self.assertEqual("9.99", export_cli.build_session_rows([opus_rec], since=day, until=day, anonymize=False)[0]["estimated_cost"])
                self.assertEqual("4", export_cli.build_session_rows([opus_rec], since=day, until=day, anonymize=True)[0]["estimated_cost"])

                self.assertAlmostEqual(9.99, top.build_top([opus_rec], since=day, until=day, anonymize=False, today=date(2026, 12, 26))["totals"]["cost_usd"], places=6)
                self.assertAlmostEqual(4.0, top.build_top([opus_rec], since=day, until=day, anonymize=True, today=date(2026, 12, 26))["totals"]["cost_usd"], places=6)
            finally:
                config.CACHE_DIR = orig_cache_dir
                outcomes._reference_rates._catalog_sig = None
                outcomes._reference_rates._cache = None
                outcomes._reference_rates._gemini_alias_keys = frozenset()


if __name__ == "__main__":
    unittest.main()
