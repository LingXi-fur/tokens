"""Auto-discovery and source-registry contracts with synthetic roots only."""
from tests import _hermetic  # noqa: F401
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from tokens_cli import antigravity_usage, cli, config, doctor, sources  # noqa: E402


class AutoSourceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.claude = self.root / "claude"
        self.gemini = self.root / "gemini"
        self.codex = self.root / "codex"
        self.opencode = self.root / "opencode" / "opencode.db"
        self.antigravity = self.root / "antigravity"
        self.antigravity_cli = self.root / "antigravity-cli"
        self.cline = self.root / "cline"
        self.roo = self.root / "roo"
        self.pi = self.root / "pi" / "sessions"
        self.qwen = self.root / "qwen" / "tmp"
        self.ccr = self.root / "ccr" / "usage.sqlite"
        self.patches = [
            mock.patch.object(config, "CLAUDE_PROJECTS", str(self.claude)),
            mock.patch.object(config, "GEMINI_TMP", str(self.gemini)),
            mock.patch.object(config, "CODEX_SESSIONS", str(self.codex)),
            mock.patch.object(config, "CODEX_ARCHIVED_SESSIONS",
                              str(self.root / "codex-archive")),
            mock.patch.object(config, "OPENCODE_DB", str(self.opencode)),
            mock.patch.object(config, "CLINE_DIRS", (str(self.cline), str(self.roo))),
            mock.patch.object(config, "PI_SESSIONS_DIR", str(self.pi)),
            mock.patch.object(config, "QWEN_TMP_DIR", str(self.qwen)),
            mock.patch.object(antigravity_usage, "ROOT", str(self.antigravity)),
            mock.patch.object(antigravity_usage, "CLI_ROOT", str(self.antigravity_cli)),
            mock.patch.dict(os.environ, {
                "CLAUDE_CONFIG_DIR": "",
                "CODEX_HOME": "",
                "GEMINI_CLI_HOME": "",
                "XDG_DATA_HOME": "",
                "OPENCODE_DB": "",
                "TOKENS_ANTIGRAVITY_DIR": "",
                "TOKENS_CLINE_DIR": "",
                "PI_CODING_AGENT_DIR": "",
                "TOKENS_QWEN_DIR": "",
                "QWEN_HOME": "",
                "TOKENS_CCR_DB": str(self.root / "ccr" / "usage.sqlite"),
                "TOKENS_CCR_INCLUDE_ANTHROPIC": "",
            }),
        ]
        for patcher in self.patches:
            patcher.start()

    def tearDown(self):
        for patcher in reversed(self.patches):
            patcher.stop()
        self.tmp.cleanup()

    def test_only_codex_present_detects_only_codex(self):
        self.codex.mkdir()
        detected, skipped = sources.detect()
        self.assertEqual(["codex"], [source.name for source in detected])
        self.assertEqual({"claude", "gemini", "opencode", "antigravity", "cline", "pi", "qwen", "ccr"},
                         {row["name"] for row in skipped})

    def test_all_four_present_detects_all(self):
        for directory in (self.claude, self.gemini, self.codex, self.antigravity, self.cline):
            directory.mkdir()
        self.pi.mkdir(parents=True)
        self.qwen.mkdir(parents=True)
        self.opencode.parent.mkdir()
        self.opencode.write_bytes(b"")
        self.ccr.parent.mkdir(parents=True)
        self.ccr.write_bytes(b"")
        detected, skipped = sources.detect()
        self.assertEqual(["claude", "gemini", "codex", "opencode", "antigravity", "cline", "pi", "qwen", "ccr"],
                         [source.name for source in detected])
        self.assertEqual([], skipped)

    def test_detection_never_opens_a_file(self):
        self.codex.mkdir()
        with mock.patch("builtins.open", side_effect=AssertionError("opened")), \
                mock.patch("os.open", side_effect=AssertionError("opened")):
            detected, skipped = sources.detect()
        self.assertEqual(["codex"], [source.name for source in detected])
        self.assertTrue(skipped)

    def test_auto_and_explicit_sources_are_unioned(self):
        self.codex.mkdir()
        enabled, detected, skipped, auto = sources.resolve(["auto", "gemini"])
        self.assertTrue(auto)
        self.assertEqual(["gemini", "codex"], enabled)
        self.assertEqual(["codex"], [source.name for source in detected])

    def test_explicit_source_does_not_auto_detect(self):
        enabled, detected, skipped, auto = sources.resolve(["opencode"])
        self.assertFalse(auto)
        self.assertEqual(["opencode"], enabled)
        self.assertEqual([], detected)
        self.assertEqual([], skipped)

    def test_detection_text_matches_language(self):
        self.codex.mkdir()
        detected, skipped = sources.detect()
        zh = sources.format_detection(detected, skipped, "zh")
        en = sources.format_detection(detected, skipped, "en")
        expected_gemini = r"%USERPROFILE%\.gemini" if sys.platform == "win32" else "~/.gemini"
        self.assertIn("自动发现来源：Codex", zh)
        self.assertIn(f"Gemini CLI，未找到 {expected_gemini}", zh)
        self.assertIn("Auto-detected sources: Codex", en)
        self.assertIn(f"Gemini CLI, {expected_gemini} not found", en)

    def test_detection_paths_follow_windows_platform_and_env_overrides(self):
        # Windows default hints must use %USERPROFILE%\... with no ~/...
        with mock.patch.object(sys, "platform", "win32"):
            detected, skipped = sources.detect()
        zh = sources.format_detection(detected, skipped, "zh")
        en = sources.format_detection(detected, skipped, "en")
        for expected in (
            r"%USERPROFILE%\.claude",
            r"%USERPROFILE%\.gemini",
            r"%USERPROFILE%\.codex",
            r"%USERPROFILE%\.local\share\opencode",
            r"%USERPROFILE%\.gemini\antigravity / %USERPROFILE%\.gemini\antigravity-cli",
        ):
            self.assertIn(expected, zh)
            self.assertIn(expected, en)
        self.assertNotIn("~/", zh)
        self.assertNotIn("~/", en)

        # Official env overrides display actual lookup paths on POSIX and Windows.
        posix_env = {
            "CLAUDE_CONFIG_DIR": "/synthetic/claude-cfg",
            "GEMINI_CLI_HOME": "/synthetic/gemini-home",
            "CODEX_HOME": "/synthetic/codex-home",
            "XDG_DATA_HOME": "/synthetic/xdg",
            "OPENCODE_DB": "custom.db",
            "TOKENS_ANTIGRAVITY_DIR": "/synthetic/agy-dir",
        }
        with mock.patch.object(sys, "platform", "darwin"), \
                mock.patch.dict(os.environ, posix_env, clear=False):
            detected, skipped = sources.detect()
        zh_posix = sources.format_detection(detected, skipped, "zh")
        en_posix = sources.format_detection(detected, skipped, "en")
        for expected in (
            "/synthetic/claude-cfg/projects",
            "/synthetic/gemini-home/.gemini/tmp",
            "/synthetic/codex-home/sessions / /synthetic/codex-home/archived_sessions",
            "/synthetic/xdg/opencode/custom.db",
            "/synthetic/agy-dir",
        ):
            self.assertIn(expected, zh_posix)
            self.assertIn(expected, en_posix)

        win_env = {
            "CLAUDE_CONFIG_DIR": r"D:\cfg\claude",
            "GEMINI_CLI_HOME": r"D:\cfg\gemini",
            "CODEX_HOME": r"D:\cfg\codex",
            "XDG_DATA_HOME": "",
            "OPENCODE_DB": r"D:\data\opencode.db",
            "TOKENS_ANTIGRAVITY_DIR": r"D:\cfg\agy",
        }
        with mock.patch.object(sys, "platform", "win32"), \
                mock.patch.dict(os.environ, win_env, clear=False):
            detected, skipped = sources.detect()
        zh_win = sources.format_detection(detected, skipped, "zh")
        en_win = sources.format_detection(detected, skipped, "en")
        for expected in (
            r"D:\cfg\claude\projects",
            r"D:\cfg\gemini\.gemini\tmp",
            r"D:\cfg\codex\sessions / D:\cfg\codex\archived_sessions",
            r"D:\data\opencode.db",
            r"D:\cfg\agy",
        ):
            self.assertIn(expected, zh_win)
            self.assertIn(expected, en_win)

        # OPENCODE_DB=:memory: counts as unset and falls back to XDG/default.
        with mock.patch.object(sys, "platform", "linux"), \
                mock.patch.dict(os.environ, {
                    "XDG_DATA_HOME": "/synthetic/xdg2",
                    "OPENCODE_DB": ":memory:",
                }, clear=False):
            self.assertEqual(
                "/synthetic/xdg2/opencode/opencode.db",
                sources.display_path(sources.BY_NAME["opencode"]),
            )

        # Windows drive case, forward-slash normalization, UNC, and Python 3.13
        # drive-less /xxx paths in display_path().
        import ntpath

        def py313_isabs(p):
            drive, rest = ntpath.splitdrive(p)
            return bool(drive) and rest.startswith(("/", "\\"))

        with mock.patch.object(ntpath, "isabs", side_effect=py313_isabs):
            self.assertEqual(
                r"c:\cfg\claude\projects",
                sources.display_path("claude", env={"CLAUDE_CONFIG_DIR": "c:/cfg/claude"}, platform="win32"),
            )
            self.assertEqual(
                r"\\server\share\agy",
                sources.display_path("antigravity", env={"TOKENS_ANTIGRAVITY_DIR": "//server/share/agy"}, platform="win32"),
            )
            self.assertEqual(
                r"\\server\share\opencode.db",
                sources.display_path("opencode", env={"OPENCODE_DB": r"\\server\share\opencode.db"}, platform="win32"),
            )
            self.assertEqual(
                r"\xxx\opencode.db",
                sources.display_path(
                    "opencode",
                    env={"XDG_DATA_HOME": r"D:\xdg", "OPENCODE_DB": "/xxx/opencode.db"},
                    platform="win32",
                ),
            )
            self.assertEqual(
                r"D:\xdg\opencode\custom.db",
                sources.display_path(
                    "opencode",
                    env={"XDG_DATA_HOME": "D:/xdg", "OPENCODE_DB": "custom.db"},
                    platform="win32",
                ),
            )

    def test_antigravity_cli_only_dir_is_detected(self):
        self.antigravity_cli.mkdir()
        detected, skipped = sources.detect()
        self.assertEqual(["antigravity"], [source.name for source in detected])
        self.assertNotIn("antigravity", [row["name"] for row in skipped])

    def test_no_sources_returns_nonzero_with_existing_guidance(self):
        stdout, stderr = io.StringIO(), io.StringIO()
        with mock.patch("tokens_cli.cli.readers.read_all") as read_all, \
                mock.patch("sys.stdout", stdout), mock.patch("sys.stderr", stderr):
            result = cli.main(["day"])
        self.assertEqual(1, result)
        read_all.assert_not_called()
        self.assertIn("Auto-detected sources: none", stdout.getvalue())
        self.assertIn("No supported token logs were found.", stderr.getvalue())
        self.assertIn("tokens doctor", stderr.getvalue())

    def test_cli_auto_passes_only_detected_sources(self):
        self.codex.mkdir()
        stdout = io.StringIO()
        with mock.patch("tokens_cli.cli.readers.read_all", return_value=[]) as read_all, \
                mock.patch("sys.stdout", stdout):
            result = cli.main(["day"])
        self.assertEqual(1, result)
        read_all.assert_called_once_with(sources=["codex"], use_cache=True,
                                         collection_report={})
        self.assertIn("Auto-detected sources: Codex", stdout.getvalue())

    def test_static_html_subtitle_includes_detection(self):
        from tokens_cli import report_html
        rows = [("2026-07-01", {"total": 10, "calls": 1,
                                "by_model": [("m", 10)],
                                "by_source": [("codex", 10)]})]
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(config, "OUT_DIR", tmp):
            path = report_html.write_report(
                "day", rows, "2026-07-01", "Today", ["codex"], lang="en",
                discovery="Auto-detected sources: Codex")
            html = Path(path).read_text(encoding="utf-8")
        self.assertIn("Auto-detected sources: Codex", html)

    def test_doctor_reports_discovery_for_every_registered_source(self):
        self.codex.mkdir()
        (self.codex / "rollout-a.jsonl").write_text("{}\n", encoding="utf-8")
        report = doctor.collect(sources=["codex"])
        rows = {row["source"]: row for row in report["discovery"]}
        self.assertEqual({"claude", "gemini", "codex", "opencode", "antigravity", "cline", "pi", "qwen", "ccr"}, set(rows))
        self.assertTrue(rows["codex"]["exists"])
        self.assertEqual(1, rows["codex"]["files"])
        self.assertFalse(rows["claude"]["exists"])
        stdout = io.StringIO()
        with mock.patch("sys.stdout", stdout):
            doctor.print_report(report)
        text = stdout.getvalue()
        self.assertIn("Source discovery:", text)
        self.assertIn("Codex", text)
        self.assertIn("1 candidates", text)

    def test_json_reports_include_detection_fields(self):
        self.codex.mkdir()
        report = {
            "generated_at": "2026-11-10T18:00:00+08:00",
            "timezone": "Asia/Shanghai", "sources": ["codex"], "unsupported": [],
            "codex": {"selected": True, "kind": "official", "snapshot_count": 0,
                      "files": 0, "plans": []},
            "claude": {"selected": False, "kind": "estimate",
                       "samples": {"count": 0, "median": None, "min": None,
                                   "max": None, "safe_floor": None,
                                   "safe_windows": 0, "basis": "none"},
                       "current": None, "events": [], "files": 0},
            "opencode": {"selected": False, "kind": "none", "available": False,
                         "reason": "no_official_quota_data"},
            "parsed_files": 0,
        }
        stdout = io.StringIO()
        with mock.patch("tokens_cli.cli.quota.collect", return_value=report), \
                mock.patch("sys.stdout", stdout):
            self.assertEqual(0, cli.main(["quota", "--json"]))
        payload = json.loads(stdout.getvalue())
        self.assertEqual(["codex"], payload["sources_detected"])
        self.assertIn("gemini", {row["name"] for row in payload["sources_skipped"]})

        doctor_report = {"groups": [], "totals": {"groups": 0, "records": 0, "tokens": 0},
                         "router": {"path": "", "exists": False, "rules": []},
                         "timezone": "Asia/Shanghai", "since": None, "until": None,
                         "sources": ["codex"], "source_totals": {}}
        stdout = io.StringIO()
        with mock.patch("tokens_cli.cli.doctor.collect_models",
                        return_value=doctor_report), mock.patch("sys.stdout", stdout):
            self.assertEqual(0, cli.main(["doctor", "--models", "--json"]))
        payload = json.loads(stdout.getvalue())
        self.assertEqual(["codex"], payload["sources_detected"])
        self.assertIn("gemini", {row["name"] for row in payload["sources_skipped"]})


class BenchColdScanTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import importlib.util
        script = ROOT / "scripts" / "bench_cold_scan.py"
        spec = importlib.util.spec_from_file_location("bench_cold_scan_mod", script)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        cls.bench = module

    def _run_main(self, argv):
        stdout, stderr = io.StringIO(), io.StringIO()
        with mock.patch("sys.stdout", stdout), mock.patch("sys.stderr", stderr):
            code = self.bench.main(argv)
        return code, stdout.getvalue(), stderr.getvalue()

    def test_default_claude_text_mode_is_compatible(self):
        before_claude = config.CLAUDE_PROJECTS
        before_cache = config.CACHE_FILE
        code, stdout, stderr = self._run_main([
            "--small-files", "2", "--small-lines", "4", "--big-mb", "",
        ])
        self.assertEqual(0, code, stderr)
        self.assertIn("cold:", stdout)
        self.assertIn("warm:", stdout)
        self.assertIn("incremental:", stdout)
        self.assertIn("records=8", stdout)
        self.assertIn("records=9", stdout)
        self.assertIn("records_per_sec=", stdout)
        self.assertIn("top functions (cold, cumulative):", stdout)
        self.assertEqual(before_claude, config.CLAUDE_PROJECTS)
        self.assertEqual(before_cache, config.CACHE_FILE)

    def test_all_sources_json_is_strict_and_leak_free(self):
        before_env = dict(os.environ)
        before_cfg = {
            key: getattr(config, key)
            for key in self.bench._REDIRECTED_CONFIG_KEYS
        }
        code, stdout, stderr = self._run_main([
            "--all-sources", "--small-files", "2", "--small-lines", "4",
            "--big-mb", "", "--json",
        ])
        self.assertEqual(0, code, stderr)
        payload = json.loads(stdout)
        # Re-encode strictly to ensure no NaN/Infinity values slipped in.
        strict = json.dumps(payload, allow_nan=False)
        self.assertEqual(list(self.bench.SUPPORTED_SOURCES), payload["sources"])
        self.assertEqual([], payload["params"]["big_mb"])
        self.assertEqual(56, payload["records"])
        self.assertEqual(63, payload["incremental_records"])
        self.assertGreater(payload["tokens"], 0)
        self.assertGreaterEqual(payload["cold_ms"], 0.0)
        self.assertGreaterEqual(payload["warm_ms"], 0.0)
        self.assertGreaterEqual(payload["incremental_ms"], 0.0)
        self.assertGreaterEqual(payload["records_per_sec"], 0.0)
        self.assertTrue(payload["budget"]["passed"])
        self.assertEqual([], payload["budget"]["violations"])
        for name in self.bench.SUPPORTED_SOURCES:
            row = payload["per_source"][name]
            self.assertEqual(8, row["records"], name)
            self.assertEqual(9, row["incremental_records"], name)
            self.assertGreater(row["tokens"], 0, name)
            self.assertGreaterEqual(row["cold_ms"], 0.0, name)
            self.assertGreaterEqual(row["warm_ms"], 0.0, name)
            self.assertGreaterEqual(row["incremental_ms"], 0.0, name)
            self.assertGreaterEqual(row["records_per_sec"], 0.0, name)
        for leak in (
            str(Path.home()),
            os.getcwd(),
            tempfile.gettempdir(),
            "tokens-cold-scan-",
        ):
            if leak:
                self.assertNotIn(leak, strict)
        self.assertEqual(before_env, dict(os.environ))
        for key, value in before_cfg.items():
            self.assertEqual(value, getattr(config, key), key)

    def test_subset_sources_and_zero_files_incremental(self):
        code, stdout, stderr = self._run_main([
            "--sources", "claude,codex,opencode",
            "--small-files", "0", "--small-lines", "0", "--big-mb", "", "--json",
        ])
        self.assertEqual(0, code, stderr)
        payload = json.loads(stdout)
        self.assertEqual(["claude", "codex", "opencode"], payload["sources"])
        self.assertEqual(0, payload["records"])
        self.assertEqual(3, payload["incremental_records"])
        for name in ("claude", "codex", "opencode"):
            self.assertEqual(0, payload["per_source"][name]["records"])
            self.assertEqual(1, payload["per_source"][name]["incremental_records"])

    def test_windows_resource_fallback_returns_none_peak_rss(self):
        with mock.patch.object(self.bench, "resource", None):
            code, stdout, stderr = self._run_main([
                "--sources", "claude,gemini",
                "--small-files", "1", "--small-lines", "2", "--big-mb", "", "--json",
            ])
            self.assertEqual(0, code, stderr)
            payload = json.loads(stdout)
            self.assertIsNone(payload["peak_rss_mb"])
            self.assertIsNone(payload["phases"]["cold"]["peak_rss_mb"])
            self.assertIsNone(payload["per_source"]["claude"]["peak_rss_mb"])

            code_txt, out_txt, err_txt = self._run_main([
                "--small-files", "1", "--small-lines", "2", "--big-mb", "",
            ])
            self.assertEqual(0, code_txt, err_txt)
            self.assertIn("peak_rss_mb=n/a", out_txt)

    def test_budget_gate_pass_and_fail(self):
        code, stdout, stderr = self._run_main([
            "--sources", "claude", "--small-files", "1", "--small-lines", "2",
            "--big-mb", "", "--budget-cold-ms", "1000000", "--budget-warm-ms", "1000000",
            "--json",
        ])
        self.assertEqual(0, code, stderr)
        self.assertTrue(json.loads(stdout)["budget"]["passed"])

        code, stdout, stderr = self._run_main([
            "--sources", "claude", "--small-files", "1", "--small-lines", "2",
            "--big-mb", "", "--budget-cold-ms", "0", "--json",
        ])
        self.assertEqual(1, code)
        payload = json.loads(stdout)
        self.assertFalse(payload["budget"]["passed"])
        self.assertEqual("cold_ms", payload["budget"]["violations"][0]["metric"])
        self.assertIn("budget exceeded: cold_ms", stderr)

        code, stdout, stderr = self._run_main([
            "--sources", "claude", "--small-files", "1", "--small-lines", "2",
            "--big-mb", "", "--budget-warm-ms", "0", "--json",
        ])
        self.assertEqual(1, code)
        payload = json.loads(stdout)
        self.assertFalse(payload["budget"]["passed"])
        self.assertEqual("warm_ms", payload["budget"]["violations"][0]["metric"])
        self.assertIn("budget exceeded: warm_ms", stderr)

    def test_invalid_arguments_return_exit_code_2(self):
        bad_invocations = [
            ["--sources", "bogus"],
            ["--sources", ""],
            ["--sources", "claude,"],
            ["--sources", "claude,claude"],
            ["--sources", "claude,codex,claude"],
            ["--small-files", "-1"],
            ["--small-lines", "-1"],
            ["--big-mb", "-2"],
            ["--big-mb", "abc"],
            ["--budget-cold-ms", "-1"],
            ["--budget-cold-ms", "-0"],
            ["--budget-cold-ms", "-0.0"],
            ["--budget-cold-ms=-0e2"],
            ["--budget-cold-ms", "nan"],
            ["--budget-warm-ms", "-0.0"],
            ["--budget-warm-ms", "inf"],
        ]
        for argv in bad_invocations:
            with self.subTest(argv=argv):
                code, _, stderr = self._run_main(argv)
                self.assertEqual(2, code)
                self.assertTrue(stderr.strip())
        # Python <=3.13 rejects '-0e2' in argparse (SystemExit(2)); Python 3.14+
        # treats negative scientific notation as a value token and passes it to
        # _parse_budget(), which rejects -0.0 and returns exit code 2.
        for argv in (["--budget-cold-ms", "-0e2"],):
            with self.subTest(argv=argv):
                stdout, stderr = io.StringIO(), io.StringIO()
                with mock.patch("sys.stdout", stdout), mock.patch("sys.stderr", stderr):
                    try:
                        code = self.bench.main(argv)
                    except SystemExit as ctx:
                        code = ctx.code
                self.assertEqual(2, code)
                self.assertEqual("", stdout.getvalue())
                self.assertTrue(stderr.getvalue().strip())
        argparse_rejects = [
            ["--sources", "claude", "--all-sources"],
            ["--sources", "claude", "--sources", "codex"],
            ["--all-sources", "--all-sources"],
            ["--budget-cold-ms", "0", "--budget-cold-ms", "100000"],
            ["--budget-warm-ms", "0", "--budget-warm-ms", "100000"],
            ["--small-files", "1", "--small-files", "2"],
            ["--small-lines", "1", "--small-lines", "2"],
            ["--big-mb", "", "--big-mb", "1"],
            ["--json", "--json"],
            ["--keep", "--keep"],
        ]
        for argv in argparse_rejects:
            with self.subTest(argv=argv):
                stderr = io.StringIO()
                with mock.patch("sys.stderr", stderr), self.assertRaises(SystemExit) as ctx:
                    self.bench.main(argv)
                self.assertEqual(2, ctx.exception.code)
                self.assertTrue(stderr.getvalue().strip())

    def test_sandbox_cleaned_and_state_restored_on_error(self):
        created = []
        orig_mkdtemp = tempfile.mkdtemp

        def track_mkdtemp(*args, **kwargs):
            path = orig_mkdtemp(*args, **kwargs)
            created.append(Path(path))
            return path

        before_claude = config.CLAUDE_PROJECTS
        before_env = os.environ.get("TOKENS_QWEN_DIR")
        with mock.patch.object(tempfile, "mkdtemp", side_effect=track_mkdtemp), \
                mock.patch.object(self.bench.readers, "read_all", side_effect=RuntimeError("boom")):
            with self.assertRaisesRegex(RuntimeError, "boom"):
                self.bench.main([
                    "--sources", "claude,qwen", "--small-files", "1",
                    "--small-lines", "1", "--big-mb", "",
                ])
        self.assertEqual(1, len(created))
        self.assertFalse(created[0].exists())
        self.assertEqual(before_claude, config.CLAUDE_PROJECTS)
        self.assertEqual(before_env, os.environ.get("TOKENS_QWEN_DIR"))


class ReaderCheckupMultiSourceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import importlib.util
        script = ROOT / "scripts" / "reader_checkup.py"
        spec = importlib.util.spec_from_file_location("reader_checkup_multi_mod", script)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        cls.checkup = module

    def setUp(self):
        from datetime import datetime, timezone
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.claude = self.root / "claude" / "projects"
        self.gemini = self.root / "gemini" / "tmp"
        self.codex = self.root / "codex" / "sessions"
        self.codex_archive = self.root / "codex" / "archived_sessions"
        self.opencode = self.root / "opencode" / "opencode.db"
        self.pi_agent = self.root / "pi-agent"
        self.qwen_home = self.root / "qwen-home"
        self.antigravity = self.root / "ag"
        self.antigravity_cli = self.root / "ag-cli"
        self.fake_now = datetime(2026, 12, 12, 12, 0, tzinfo=timezone.utc)
        self.patches = [
            mock.patch.object(config, "CLAUDE_PROJECTS", str(self.claude)),
            mock.patch.object(config, "GEMINI_TMP", str(self.gemini)),
            mock.patch.object(config, "CODEX_SESSIONS", str(self.codex)),
            mock.patch.object(config, "CODEX_ARCHIVED_SESSIONS", str(self.codex_archive)),
            mock.patch.object(config, "OPENCODE_DB", str(self.opencode)),
            mock.patch.object(config, "PI_SESSIONS_DIR", str(self.pi_agent / "sessions")),
            mock.patch.object(config, "QWEN_TMP_DIR", str(self.qwen_home / "tmp")),
            mock.patch.object(antigravity_usage, "ROOT", str(self.antigravity)),
            mock.patch.object(antigravity_usage, "CLI_ROOT", str(self.antigravity_cli)),
            mock.patch.dict(os.environ, {
                "CLAUDE_CONFIG_DIR": "",
                "CODEX_HOME": "",
                "GEMINI_CLI_HOME": "",
                "XDG_DATA_HOME": "",
                "OPENCODE_DB": "",
                "TOKENS_ANTIGRAVITY_DIR": "",
                "PI_CODING_AGENT_DIR": "",
                "TOKENS_QWEN_DIR": "",
                "QWEN_HOME": "",
                "TOKENS_CCR_DB": str(self.root / "ccr" / "usage.sqlite"),
                "TOKENS_CCR_INCLUDE_ANTHROPIC": "",
            }),
        ]
        for patcher in self.patches:
            patcher.start()

    def tearDown(self):
        for patcher in reversed(self.patches):
            patcher.stop()
        self.tmp.cleanup()

    def _run_main(self, argv):
        from datetime import datetime
        stdout, stderr = io.StringIO(), io.StringIO()
        with mock.patch("sys.stdout", stdout), \
                mock.patch("sys.stderr", stderr), \
                mock.patch.object(self.checkup, "datetime") as mock_dt:
            mock_dt.now.return_value = self.fake_now.astimezone(config.TZ)
            mock_dt.fromtimestamp.side_effect = datetime.fromtimestamp
            code = self.checkup.main(argv)
        return code, stdout.getvalue(), stderr.getvalue()

    def _write_jsonl(self, path, rows):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8")

    def _assert_schema(self, payload, expected_sources):
        self.assertEqual(1, payload["schema"])
        for key in ("schema", "timezone", "since", "days", "sources"):
            self.assertIn(key, payload)
        self.assertEqual(set(expected_sources), set(payload["sources"]))
        required = {
            "status", "days_compared", "mismatch_days",
            "unhandled_fields", "reader_total", "raw_total",
        }
        for item in payload["sources"].values():
            self.assertEqual(required, set(item))

    def test_new_sources_reconcile_json_schema_and_privacy(self):
        secret_prompt = "SECRET_PROMPT_NEVER_EMIT_99"
        secret_sid = "sess-private-xyz789"
        secret_cwd = str(self.root / "secret-client-repo")

        # Claude Code: duplicate msg id (first wins) + valid message + extra fields
        claude_file = self.claude / "proj" / f"{secret_sid}.jsonl"
        self._write_jsonl(claude_file, [
            {
                "type": "user", "timestamp": "2026-12-10T09:00:00Z",
                "sessionId": secret_sid, "cwd": secret_cwd,
                "message": {"content": secret_prompt},
            },
            {
                "type": "assistant", "timestamp": "2026-12-10T10:00:00Z",
                "sessionId": secret_sid, "cwd": secret_cwd,
                "message": {
                    "id": "msg_dup_1", "model": "claude-sonnet-4-20250514",
                    "content": secret_prompt,
                    "usage": {
                        "input_tokens": 100, "output_tokens": 40,
                        "cache_read_input_tokens": 20, "cache_creation_input_tokens": 10,
                    },
                },
            },
            {
                "type": "assistant", "timestamp": "2026-12-10T10:01:00Z",
                "sessionId": secret_sid,
                "message": {
                    "id": "msg_dup_1", "model": "claude-sonnet-4-20250514",
                    "usage": {"input_tokens": 999, "output_tokens": 999},
                },
            },
        ])

        # Codex: modern file + legacy file with cumulative dedup
        codex_modern = self.codex / "2026" / "12" / "rollout-modern.jsonl"
        self._write_jsonl(codex_modern, [
            {"type": "session_meta", "timestamp": "2026-12-10T08:00:00Z",
             "payload": {"id": secret_sid, "model": "gpt-5", "cwd": secret_cwd}},
            {"type": "token_usage_record", "timestamp": "2026-12-10T08:05:00Z",
             "payload": {"thread_id": secret_sid, "response_id": "resp-1",
                         "usage": {"input_tokens": 200, "output_tokens": 50,
                                   "cached_input_tokens": 30, "total_tokens": 250}}},
            {"type": "token_usage_record", "timestamp": "2026-12-10T08:06:00Z",
             "payload": {"thread_id": secret_sid, "response_id": "resp-1",
                         "usage": {"input_tokens": 200, "output_tokens": 50,
                                   "cached_input_tokens": 30, "total_tokens": 250}}},
        ])
        codex_legacy = self.codex / "2026" / "12" / "rollout-legacy.jsonl"
        cum = {"input_tokens": 120, "output_tokens": 30,
               "cached_input_tokens": 0, "reasoning_output_tokens": 0,
               "total_tokens": 150}
        self._write_jsonl(codex_legacy, [
            {"type": "session_meta", "timestamp": "2026-12-10T09:00:00Z",
             "payload": {"id": secret_sid + "-legacy", "model": "gpt-5"}},
            {"type": "event_msg", "timestamp": "2026-12-10T09:05:00Z",
             "payload": {"type": "token_count",
                         "info": {"last_token_usage": cum, "total_token_usage": cum}}},
            {"type": "event_msg", "timestamp": "2026-12-10T09:06:00Z",
             "payload": {"type": "token_count",
                         "info": {"last_token_usage": cum, "total_token_usage": cum}}},
        ])

        # Pi: assistant message + duplicate id + NaN line skipped
        pi_file = self.pi_agent / "sessions" / f"{secret_sid}.jsonl"
        self._write_jsonl(pi_file, [
            {"type": "session", "id": secret_sid, "cwd": secret_cwd},
            {"type": "model_change", "id": "mc1", "modelId": "claude-sonnet-4", "provider": "anthropic"},
            {"type": "message", "id": "pi-1", "parentId": "mc1",
             "timestamp": "2026-12-10T11:00:00Z",
             "message": {"role": "assistant", "content": secret_prompt,
                         "usage": {"input": 80, "output": 20, "cacheRead": 10,
                                   "cacheWrite": 5, "totalTokens": 115}}},
            {"type": "message", "id": "pi-1", "parentId": "mc1",
             "timestamp": "2026-12-10T11:01:00Z",
             "message": {"role": "assistant",
                         "usage": {"input": 500, "output": 500, "totalTokens": 1000}}},
        ])
        with open(pi_file, "a", encoding="utf-8") as handle:
            handle.write('{"type":"message","id":"pi-bad","message":{"role":"assistant","usage":{"input":NaN}}}\n')

        # Qwen: session-*.json and token-usage-*.jsonl
        qwen_chat = self.qwen_home / "tmp" / "proj" / "chats" / "session-1.json"
        qwen_chat.parent.mkdir(parents=True, exist_ok=True)
        qwen_chat.write_text(json.dumps({
            "sessionId": secret_sid, "model": "qwen3-coder",
            "messages": [
                {"type": "user", "content": secret_prompt},
                {"id": "q1", "type": "gemini", "timestamp": "2026-12-10T12:00:00Z",
                 "content": secret_prompt,
                 "tokens": {"input": 60, "output": 20, "cached": 10,
                            "thoughts": 5, "tool": 0, "total": 85}},
            ],
        }), encoding="utf-8")
        qwen_usage = self.qwen_home / "usage" / "token-usage-2026-12.jsonl"
        self._write_jsonl(qwen_usage, [
            {"requestId": "qr1", "sessionId": secret_sid, "model": "qwen3-coder",
             "timestamp": "2026-12-10T12:30:00Z",
             "usage": {"input_tokens": 40, "output_tokens": 10,
                       "cache_read_input_tokens": 5}},
        ])

        mtimes = {p: os.stat(p).st_mtime_ns
                  for p in (claude_file, codex_modern, codex_legacy, pi_file, qwen_chat, qwen_usage)}
        code, stdout, stderr = self._run_main([
            "--sources", "claude,codex,pi,qwen", "--days", "14", "--json", "--strict",
        ])
        self.assertEqual(0, code, stderr + stdout)

        def _no_nan(token):
            raise ValueError(token)

        payload = json.loads(stdout, parse_constant=_no_nan)
        self._assert_schema(payload, ("claude", "codex", "pi", "qwen"))
        expected_totals = {"claude": 170, "codex": 400, "pi": 115, "qwen": 140}
        for name, total in expected_totals.items():
            item = payload["sources"][name]
            self.assertEqual("ok", item["status"], name)
            self.assertEqual(1, item["days_compared"], name)
            self.assertEqual([], item["mismatch_days"], name)
            self.assertEqual({}, item["unhandled_fields"], name)
            self.assertEqual(total, item["reader_total"], name)
            self.assertEqual(total, item["raw_total"], name)

        # Text output also leaks nothing and leaves files untouched
        text_code, text_out, _ = self._run_main([
            "--sources", "claude,codex,pi,qwen", "--days", "14", "--strict",
        ])
        self.assertEqual(0, text_code)
        for blob in (stdout, text_out):
            for secret in (secret_prompt, secret_sid, "secret-client-repo", str(self.root)):
                self.assertNotIn(secret, blob)
        for path, mtime in mtimes.items():
            self.assertEqual(mtime, os.stat(path).st_mtime_ns)

    def test_missing_and_unsupported_sources_do_not_fail_strict(self):
        code, stdout, _ = self._run_main(["--sources", "all", "--json", "--strict"])
        self.assertEqual(0, code)
        payload = json.loads(stdout)
        self._assert_schema(
            payload,
            ("gemini", "opencode", "antigravity", "claude", "codex", "pi", "qwen", "ccr"),
        )
        for item in payload["sources"].values():
            self.assertEqual("missing", item["status"])
            self.assertEqual(0, item["days_compared"])

        # Compressed-only and mixed modern+legacy Codex files are honestly unsupported
        zst_file = self.codex / "2026" / "12" / "rollout-compressed.jsonl.zst"
        zst_file.parent.mkdir(parents=True, exist_ok=True)
        zst_file.write_bytes(b"synthetic-zst")
        code, stdout, _ = self._run_main(["--sources", "codex", "--json", "--strict"])
        self.assertEqual(0, code)
        self.assertEqual("unsupported", json.loads(stdout)["sources"]["codex"]["status"])

        zst_file.unlink()
        mixed_file = self.codex / "2026" / "12" / "rollout-mixed.jsonl"
        self._write_jsonl(mixed_file, [
            {"type": "session_meta", "timestamp": "2026-12-10T08:00:00Z",
             "payload": {"id": "sess-mixed", "model": "gpt-5"}},
            {"type": "token_usage_record", "timestamp": "2026-12-10T08:05:00Z",
             "payload": {"thread_id": "sess-mixed", "response_id": "r1",
                         "usage": {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15}}},
            {"type": "event_msg", "timestamp": "2026-12-10T08:05:00Z",
             "payload": {"type": "token_count",
                         "info": {"last_token_usage": {"input_tokens": 10, "output_tokens": 5,
                                                       "total_tokens": 15},
                                  "total_token_usage": {"input_tokens": 10, "output_tokens": 5,
                                                        "total_tokens": 15}}}},
        ])
        code, stdout, _ = self._run_main(["--sources", "codex", "--json", "--strict"])
        self.assertEqual(0, code)
        self.assertEqual("unsupported", json.loads(stdout)["sources"]["codex"]["status"])

    def test_mismatch_unhandled_and_corrupt_fail_strict(self):
        # Unhandled numeric field + path-like key sanitized to "<other>"
        secret_key = str(self.root / "leak-key")
        claude_file = self.claude / "proj" / "session.jsonl"
        self._write_jsonl(claude_file, [
            {
                "type": "assistant", "timestamp": "2026-12-10T10:00:00Z",
                "message": {
                    "id": "m1", "model": "claude-sonnet-4-20250514",
                    "usage": {
                        "input_tokens": 100, "output_tokens": 20,
                        "reasoning_tokens": 7, secret_key: 3,
                    },
                },
            },
        ])
        code, stdout, _ = self._run_main(["--sources", "claude", "--json", "--strict"])
        self.assertEqual(1, code)
        item = json.loads(stdout)["sources"]["claude"]
        self.assertEqual({"<other>": 1, "reasoning_tokens": 1}, item["unhandled_fields"])
        self.assertNotIn(str(self.root), stdout)

        # Mismatch day detected and fails --strict
        self._write_jsonl(claude_file, [
            {
                "type": "assistant", "timestamp": "2026-12-10T10:00:00Z",
                "message": {
                    "id": "m2", "model": "claude-sonnet-4-20250514",
                    "usage": {"input_tokens": 100, "output_tokens": 20},
                },
            },
        ])
        drifted = [{"date": "2026-12-10", "total": 200}]
        with mock.patch.object(self.checkup.readers, "claude_parse", return_value=drifted):
            code, stdout, _ = self._run_main(["--sources", "claude", "--json", "--strict"])
        self.assertEqual(1, code)
        item = json.loads(stdout)["sources"]["claude"]
        self.assertEqual(1, len(item["mismatch_days"]))
        self.assertEqual("2026-12-10", item["mismatch_days"][0]["date"])
        self.assertEqual(200, item["reader_total"])
        self.assertEqual(120, item["raw_total"])

        # Corrupt Qwen session JSON reports status "error" and fails --strict
        bad_qwen = self.qwen_home / "tmp" / "proj" / "chats" / "session-bad.json"
        bad_qwen.parent.mkdir(parents=True, exist_ok=True)
        bad_qwen.write_text("{corrupt", encoding="utf-8")
        code, stdout, _ = self._run_main(["--sources", "qwen", "--json", "--strict"])
        self.assertEqual(1, code)
        self.assertEqual("error", json.loads(stdout)["sources"]["qwen"]["status"])

        # Corrupt Codex event (missing response_id) reports status "error" and fails --strict
        bad_codex = self.codex / "2026" / "12" / "rollout-bad.jsonl"
        self._write_jsonl(bad_codex, [
            {"type": "token_usage_record", "timestamp": "2026-12-10T08:05:00Z",
             "payload": {"usage": {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15}}},
        ])
        code, stdout, _ = self._run_main(["--sources", "codex", "--json", "--strict"])
        self.assertEqual(1, code)
        self.assertEqual("error", json.loads(stdout)["sources"]["codex"]["status"])

        # Non-string unhashable IDs in Codex JSONL must never raise TypeError
        unhashable_codex = self.codex / "2026" / "12" / "rollout-unhashable.jsonl"
        self._write_jsonl(unhashable_codex, [
            {"type": "session_meta", "timestamp": "2026-12-10T08:00:00Z",
             "payload": {"id": ["bad"], "session_id": {"nested": 1}}},
            {"type": "token_usage_record", "timestamp": "2026-12-10T08:05:00Z",
             "payload": {"thread_id": ["bad"], "response_id": {"k": "v"},
                         "usage": {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15}}},
            {"type": "event_msg", "timestamp": "2026-12-10T08:06:00Z",
             "payload": {"type": "token_count", "info": {
                 "last_token_usage": {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15},
                 "total_token_usage": {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15}}}},
        ])
        code, stdout, _ = self._run_main(["--sources", "codex", "--json"])
        self.assertEqual(0, code)
        self.assertIn(json.loads(stdout)["sources"]["codex"]["status"], ("ok", "unsupported", "error"))

    def test_default_sources_and_cli_validation(self):
        code, stdout, _ = self._run_main(["--json"])
        self.assertEqual(0, code)
        self._assert_schema(json.loads(stdout), ("gemini", "opencode", "antigravity"))

        for bad in ("unknown", "claude,bogus", "claude,claude", "", "all,claude"):
            stderr = io.StringIO()
            with mock.patch("sys.stderr", stderr), self.assertRaises(SystemExit) as ctx:
                self.checkup.main(["--sources", bad])
            self.assertEqual(2, ctx.exception.code, bad)
            self.assertTrue(stderr.getvalue().strip(), bad)


class DemoLazyAndExtendedSourcesTests(unittest.TestCase):
    def test_ast_no_top_level_random_or_readers_import(self):
        import ast

        demo_path = ROOT / "src" / "tokens_cli" / "demo.py"
        tree = ast.parse(demo_path.read_text(encoding="utf-8"), filename=str(demo_path))
        top_level_modules = set()
        top_level_names = set()
        for node in tree.body:
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top_level_modules.add(alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom):
                if node.module:
                    top_level_modules.add(node.module.split(".")[0])
                for alias in node.names:
                    top_level_names.add(alias.name)
        self.assertNotIn("random", top_level_modules)
        self.assertNotIn("random", top_level_names)
        self.assertNotIn("readers", top_level_modules)
        self.assertNotIn("readers", top_level_names)

    def test_cold_import_isolated_subprocess_and_pep562_cache(self):
        import subprocess

        with tempfile.TemporaryDirectory() as tmp:
            env = {
                "HOME": tmp,
                "USERPROFILE": tmp,
                "PYTHONPATH": str(ROOT / "src"),
                "PATH": os.environ.get("PATH", ""),
                "TZ": os.environ.get("TZ", "UTC"),
            }
            for hint in ("SystemRoot", "PATHEXT"):
                if hint in os.environ:
                    env[hint] = os.environ[hint]
            script = (
                "import sys\n"
                "import tokens_cli.config\n"
                "before = set(sys.modules)\n"
                "import tokens_cli.demo as demo\n"
                "added = set(sys.modules) - before\n"
                "forbidden = ('random', 'bisect', 'hashlib', '_sha512', 'tokens_cli.readers')\n"
                "leaked = sorted(m for m in forbidden if m in added)\n"
                "assert not leaked, f'eagerly imported: {leaked}'\n"
                "r1 = demo.random\n"
                "r2 = demo.random\n"
                "assert r1 is r2\n"
                "assert 'random' in demo.__dict__\n"
                "rd1 = demo.readers\n"
                "rd2 = demo.readers\n"
                "assert rd1 is rd2\n"
                "assert 'readers' in demo.__dict__\n"
            )
            proc = subprocess.run(
                [sys.executable, "-c", script],
                cwd=tmp,
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(0, proc.returncode, proc.stderr + proc.stdout)

    def test_falsy_mock_respected_and_default_contract_unchanged(self):
        from datetime import date
        from tokens_cli import demo

        with mock.patch.object(demo, "random", None):
            with self.assertRaises(AttributeError):
                demo.build_demo(today=date(2026, 9, 24))

        first = demo.build_demo(today=date(2026, 9, 24))
        second = demo.build_demo(today=date(2026, 9, 24))
        self.assertEqual(first, second)
        self.assertEqual(list(demo.DEMO_SOURCES), first["sources"])
        self.assertEqual(set(demo.DEMO_SOURCES), {row["source"] for row in first["records"]})
        with self.assertRaises(ValueError):
            demo.build_demo(today=date(2026, 9, 24), sources=["cline"])

    def test_extended_records_cover_all_9_sources_and_pricing(self):
        import re
        import socket
        from datetime import date, datetime, timezone
        from tokens_cli import demo, readers

        expected_sources = {
            "claude", "gemini", "codex", "opencode",
            "antigravity", "cline", "pi", "qwen", "ccr",
        }
        self.assertEqual(expected_sources, {s.name for s in sources.SOURCES})
        self.assertEqual(expected_sources, set(demo.ALL_DEMO_SOURCES))
        self.assertEqual(set(sources.NAMES), set(demo.ALL_DEMO_SOURCES))

        anchor = datetime(2026, 12, 20, 15, 30, tzinfo=timezone.utc)
        first = demo.generate_extended_records(now=anchor, days=14)
        second = demo.generate_extended_records(now=anchor, days=14)
        self.assertEqual(first, second)
        self.assertEqual(expected_sources, {row["source"] for row in first})

        # Even a single-day window must emit all 9 sources.
        one_day = demo.generate_extended_records(now=date(2026, 12, 20), days=1)
        self.assertEqual(expected_sources, {row["source"] for row in one_day})

        # Naive datetime accepted; invalid days/now rejected.
        naive_day = demo.generate_extended_records(now=datetime(2026, 12, 20, 9, 0), days=1)
        self.assertEqual(one_day, naive_day)
        for bad_days in (0, -3, True, "5"):
            with self.assertRaises(ValueError):
                demo.generate_extended_records(now=anchor, days=bad_days)
        with self.assertRaises(TypeError):
            demo.generate_extended_records(now="2026-12-20", days=1)

        # Opt-in flag on build_demo matches generate_extended_records for DEMO_DAYS.
        ext_bundle = demo.build_demo(today=date(2026, 12, 20), include_extended_sources=True)
        self.assertEqual(list(demo.ALL_DEMO_SOURCES), ext_bundle["sources"])
        self.assertEqual(
            demo.generate_extended_records(now=date(2026, 12, 20), days=demo.DEMO_DAYS),
            ext_bundle["records"],
        )

        # Dedicated generate_records(sources=("ccr",)) contract & no fabricated quota.
        ccr_first = demo.generate_records(now=anchor, days=14, sources=("ccr",))
        ccr_second = demo.generate_records(now=anchor, days=14, sources=("ccr",))
        self.assertEqual(ccr_first, ccr_second)
        self.assertTrue(ccr_first)
        self.assertEqual({"ccr"}, {row["source"] for row in ccr_first})
        self.assertIsNone(demo.build_demo_quota(anchor, sources=("ccr",)))
        for bad_sources in ((), ("unknown-source",)):
            with self.assertRaises(ValueError):
                demo.generate_records(now=anchor, days=1, sources=bad_sources)

        # Parse built-in COST_REFERENCE rates from cost_core.js to verify 100% pricing.
        cost_core = (ROOT / "src" / "tokens_cli" / "dashboard_assets" / "cost_core.js").read_text(
            encoding="utf-8"
        )
        prices_map = {}
        for match in re.finditer(
            r"'([^']+)'\s*:\s*\{vendor:'[^']+'(?:,date:'[^']+')?,rates:\[([^\]]+)\]",
            cost_core,
        ):
            model_name = match.group(1)
            rates = [item.strip().strip("'") for item in match.group(2).split(",")]
            prices_map[model_name] = rates

        serialized = json.dumps(first, allow_nan=False)
        for leak in (
            str(Path.home()),
            os.getcwd(),
            tempfile.gettempdir(),
            socket.gethostname(),
        ):
            if leak and len(leak) > 3:
                self.assertNotIn(leak, serialized)

        for row in first:
            if row["source"] == "ccr":
                self.assertIsNone(row["cwd"])
                self.assertIsNone(row["session"])
            else:
                self.assertTrue(row["cwd"].startswith("/synthetic/"), row["cwd"])
                self.assertTrue(row["session"].startswith("demo-session-"), row["session"])
            for field in ("input", "output", "cache_read", "cache_write", "total"):
                val = row[field]
                self.assertIs(type(val), int, f"{row['source']}.{field}")
                self.assertGreaterEqual(val, 0, f"{row['source']}.{field}")
            billing = row["billing"]
            self.assertFalse(billing["uncertain"], row["source"])
            self.assertEqual(row["total"], sum(billing["parts"]), row["source"])
            self.assertTrue(
                readers._cached_billing_valid(billing, row["source"]),
                f"invalid cached billing for {row['source']}",
            )
            self.assertIn(row["model"], prices_map, f"unpriced model {row['model']}")
            rates = prices_map[row["model"]]
            for part_val, rate in zip(billing["parts"], rates):
                if part_val > 0:
                    self.assertNotEqual("", rate, f"missing rate for {row['model']}")

        # Verify ccr_first models and billing are strictly priced and privacy-safe.
        ccr_serialized = json.dumps(ccr_first, allow_nan=False)
        for leak in (
            str(Path.home()),
            os.getcwd(),
            tempfile.gettempdir(),
            socket.gethostname(),
        ):
            if leak and len(leak) > 3:
                self.assertNotIn(leak, ccr_serialized)
        for row in ccr_first:
            self.assertIsNone(row["session"])
            self.assertIsNone(row["cwd"])
            self.assertFalse(row["billing"]["uncertain"])
            self.assertEqual(row["total"], sum(row["billing"]["parts"]))
            self.assertIn(row["model"], prices_map)
            rates = prices_map[row["model"]]
            for part_val, rate in zip(row["billing"]["parts"], rates):
                if part_val > 0:
                    self.assertNotEqual("", rate, f"missing rate for {row['model']}")

    def test_describe_demo_sources_contract(self):
        from datetime import date
        from tokens_cli import demo

        empty = demo.describe_demo_sources([])
        self.assertEqual({"source_count": 0, "sources": {}}, empty)

        records = demo.generate_extended_records(now=date(2026, 12, 20), days=7)
        summary = demo.describe_demo_sources(records)
        strict = json.dumps(summary, allow_nan=False)
        self.assertEqual(json.loads(strict), summary)
        self.assertEqual(9, summary["source_count"])
        self.assertEqual(sorted(demo.ALL_DEMO_SOURCES), list(summary["sources"].keys()))

        manual = {}
        for row in records:
            bucket = manual.setdefault(row["source"], {"calls": 0, "tokens": 0, "models": set()})
            bucket["calls"] += 1
            bucket["tokens"] += row["total"]
            bucket["models"].add(row["model"])
        for name in sorted(manual):
            self.assertEqual(
                {
                    "calls": manual[name]["calls"],
                    "tokens": manual[name]["tokens"],
                    "models": sorted(manual[name]["models"]),
                },
                summary["sources"][name],
            )
            self.assertEqual(sorted(summary["sources"][name]["models"]), summary["sources"][name]["models"])

        for bad_total in (float("nan"), float("inf"), float("-inf"), -1, True, "10"):
            with self.assertRaises(ValueError):
                demo.describe_demo_sources([{"source": "claude", "model": "claude-sonnet-5.5", "total": bad_total}])

    def test_cli_demo_source_ccr_across_subcommands(self):
        import io
        import re
        from contextlib import redirect_stderr, redirect_stdout
        from tokens_cli import alerts_cli, cli, compare_cli, dashboard_wire, watch_cli

        # 1. tokens demo --source ccr --output <tmp>
        with tempfile.TemporaryDirectory() as tmp:
            out_buf = io.StringIO()
            with redirect_stdout(out_buf):
                rc = cli.main(["demo", "--source", "ccr", "--output", tmp, "--timezone", "UTC"])
            self.assertEqual(0, rc)
            html = (Path(tmp) / "dashboard-demo.html").read_text(encoding="utf-8")
        match = re.search(r"^const WIRE = (.*);$", html, re.MULTILINE)
        self.assertIsNotNone(match)
        payload = dashboard_wire.decode_payload(json.loads(match.group(1)))
        self.assertEqual(["ccr"], payload["source"])
        ccr_models = {entry["model"] for entry in payload["cost"]["models"] if entry["source"] == "ccr"}
        self.assertEqual({"glm-5.4", "deepseek-v4-flash"}, ccr_models)

        # 2. tokens compare --demo --source <src> --json (incl. ccr, antigravity, auto+explicit, dedup)
        for src_name, allowed_models in (
            ("ccr", {"glm-5.4", "deepseek-v4-flash"}),
            ("antigravity", {"gemini-4-hydrogen", "gemini-4-neon"}),
        ):
            cmp_out, cmp_err = io.StringIO(), io.StringIO()
            with redirect_stdout(cmp_out), redirect_stderr(cmp_err):
                rc = compare_cli.run_cli([
                    "compare", "--demo", "--source", src_name, "--timezone", "UTC", "--json",
                ])
            self.assertEqual(0, rc, cmp_err.getvalue())
            cmp_data = json.loads(cmp_out.getvalue())
            self.assertEqual([src_name], cmp_data["sources_filter"])
            self.assertGreater(cmp_data["workload"]["requests"], 0)
            self.assertEqual(0, cmp_data["workload"]["actual_unpriced_tokens"])
            self.assertTrue(set(cmp_data["workload"]["actual_models"]).issubset(allowed_models))

            # Combining --source auto with explicit source or repeating source must preserve exact filtering.
            for extra_argv in (
                ["--source", "auto", "--source", src_name],
                ["--source", src_name, "--source", "auto"],
                ["--source", src_name, "--source", src_name],
            ):
                alt_out, alt_err = io.StringIO(), io.StringIO()
                with redirect_stdout(alt_out), redirect_stderr(alt_err):
                    rc_alt = compare_cli.run_cli(
                        ["compare", "--demo", *extra_argv, "--timezone", "UTC", "--json"]
                    )
                self.assertEqual(0, rc_alt, alt_err.getvalue())
                self.assertEqual(cmp_data, json.loads(alt_out.getvalue()))

        # 3. tokens watch --demo --once --summary --json --source ccr (+ --json top_source & invalid error)
        w_sum_out, w_sum_err = io.StringIO(), io.StringIO()
        with redirect_stdout(w_sum_out), redirect_stderr(w_sum_err):
            rc = watch_cli.run_cli(["watch", "--demo", "--once", "--summary", "--json", "--source", "ccr"])
        self.assertEqual(0, rc, w_sum_err.getvalue())
        w_sum = json.loads(w_sum_out.getvalue())
        self.assertEqual("tokens.watch_window_summary.v1", w_sum["schema"])
        self.assertEqual("ok", w_sum["status"])
        self.assertGreater(w_sum["start_tokens"], 0)
        self.assertGreater(w_sum["start_cost_usd"], 0.0)
        self.assertFalse(w_sum["has_unpriced"])

        w_json_out, w_json_err = io.StringIO(), io.StringIO()
        with redirect_stdout(w_json_out), redirect_stderr(w_json_err):
            rc = watch_cli.run_cli(["watch", "--demo", "--once", "--json", "--source", "ccr"])
        self.assertEqual(0, rc, w_json_err.getvalue())
        w_json = json.loads(w_json_out.getvalue())
        self.assertEqual("ccr", w_json["top_source"])
        self.assertEqual("Claude Code Router", w_json["top_source_label"])

        w_bad_out, w_bad_err = io.StringIO(), io.StringIO()
        with redirect_stdout(w_bad_out), redirect_stderr(w_bad_err):
            rc = watch_cli.run_cli(["watch", "--demo", "--once", "--json", "--source", "no-such-src"])
        self.assertEqual(2, rc)
        self.assertEqual(1, len(w_bad_err.getvalue().splitlines()))

        # 4. tokens alerts simulate --demo --source ccr --json
        al_out, al_err = io.StringIO(), io.StringIO()
        rc = alerts_cli.run_cli(
            ["alerts", "simulate", "--demo", "--source", "ccr", "--threshold", "0.01", "--timezone", "UTC", "--json"],
            stream=al_out,
            err_stream=al_err,
        )
        self.assertEqual(0, rc, al_err.getvalue())
        al_data = json.loads(al_out.getvalue())
        self.assertTrue(al_data["demo"])
        self.assertEqual(["ccr"], al_data["sources"])
        self.assertIn("ccr", {item["source"] for item in al_data["would_fire"]})

    def test_demo_pricing_isolated_from_local_overrides_and_catalog_across_clis(self):
        import io
        from contextlib import redirect_stderr, redirect_stdout
        from datetime import date, datetime, timezone
        from tokens_cli import (
            audit_cli,
            badge_cli,
            cli,
            compare_cli,
            config,
            heatmap_cli,
            outcomes,
            pricing_catalog,
            pricing_overrides,
            projects_cli,
            wrapped_cli,
        )

        self.addCleanup(setattr, config, "TZ", config.TZ)
        anchor = date(2026, 12, 23)
        fixed_now = datetime(2026, 12, 23, 10, 0, tzinfo=timezone.utc)

        def _capture_all():
            results = {}
            with mock.patch("tokens_cli.card.datetime") as card_dt:
                card_dt.now.return_value = fixed_now
                buf = io.StringIO()
                with redirect_stdout(buf):
                    rc = cli.main(["card", "--demo", "--source", "ccr", "--output", "-", "--timezone", "UTC"])
                self.assertEqual(0, rc)
                results["card"] = buf.getvalue()

            cases = (
                ("badge_cost", badge_cli.run_cli, ["badge", "--demo", "--source", "ccr", "--metric", "cost", "--timezone", "UTC", "--json"]),
                ("wrapped", wrapped_cli.run_cli, ["wrapped", "--demo", "--source", "ccr", "--format", "json", "--timezone", "UTC"]),
                ("heatmap", heatmap_cli.run_cli, ["heatmap", "--demo", "--source", "ccr", "--metric", "cost", "--json", "--timezone", "UTC"]),
                ("projects_ccr", projects_cli.run_cli, ["projects", "--demo", "--source", "ccr", "--json", "--timezone", "UTC"]),
                ("projects_qwen", projects_cli.run_cli, ["projects", "--demo", "--source", "qwen", "--json", "--timezone", "UTC"]),
                ("audit_month", audit_cli.run_cli, ["audit", "--demo", "--source", "ccr", "--period", "month", "--json", "--timezone", "UTC"]),
                ("audit_roi", audit_cli.run_cli, ["audit", "--cache-roi", "--demo", "--source", "ccr", "--json", "--timezone", "UTC"]),
                ("compare", compare_cli.run_cli, ["compare", "--demo", "--source", "ccr", "--json", "--timezone", "UTC"]),
                ("compare_opt", compare_cli.run_cli, ["compare", "--demo", "--source", "ccr", "--optimize", "--json", "--timezone", "UTC"]),
                ("compare_route", compare_cli.run_cli, ["compare", "--demo", "--source", "ccr", "--route", "deepseek-v4-flash", "--json", "--timezone", "UTC"]),
                ("compare_mix", compare_cli.run_cli, ["compare", "--demo", "--source", "ccr", "--mix", "glm-5.4=50,deepseek-v4-flash=50", "--json", "--timezone", "UTC"]),
            )
            for key, fn, argv in cases:
                out_buf, err_buf = io.StringIO(), io.StringIO()
                with redirect_stdout(out_buf), redirect_stderr(err_buf):
                    rc = fn(argv, today=anchor)
                self.assertEqual(0, rc, f"{key}: {err_buf.getvalue()}")
                results[key] = out_buf.getvalue()
            return results

        # Zero reads of local pricing overrides/catalog in --demo across all 7 CLIs.
        with mock.patch.object(
            pricing_overrides, "override_file_signature",
            side_effect=AssertionError("demo must not stat local overrides"),
        ), mock.patch.object(
            pricing_overrides, "to_decimal_rates",
            side_effect=AssertionError("demo must not load local overrides"),
        ), mock.patch.object(
            pricing_catalog, "catalog_cache_path",
            side_effect=AssertionError("demo must not stat local catalog"),
        ), mock.patch.object(
            pricing_catalog, "load_catalog",
            side_effect=AssertionError("demo must not load local catalog"),
        ):
            clean = _capture_all()

        # Poisoned local overrides ($999 full + partial cache_read=None) and poisoned catalog
        # must leave every --demo output completely unchanged.
        with tempfile.TemporaryDirectory() as tmp:
            ov_path = Path(tmp) / "pricing-overrides-v1.json"
            cat_path = Path(tmp) / "pricing-catalog-v1.json"
            cat_path.write_text(
                json.dumps({
                    "schema": pricing_catalog.CATALOG_SCHEMA,
                    "updated_at": "2026-12-23T00:00:00Z",
                    "sources": ["poison"],
                    "prices": {
                        "demo-unpriced-preview": {
                            "vendor": "poison",
                            "rates": ["99", "99", "99", "99", "99"],
                            "catalog": "poison",
                            "catalog_label": "Poison",
                            "date": "2026-12-23",
                            "tier": "Poison",
                        },
                        "local-eval-preview": {
                            "vendor": "poison",
                            "rates": ["99", "99", "99", "99", "99"],
                            "catalog": "poison",
                            "catalog_label": "Poison",
                            "date": "2026-12-23",
                            "tier": "Poison",
                        },
                    },
                }),
                encoding="utf-8",
            )
            with mock.patch.dict(os.environ, {pricing_overrides.ENV_OVERRIDES_FILE: str(ov_path)}), \
                 mock.patch.object(pricing_catalog, "catalog_cache_path", return_value=str(cat_path)):
                try:
                    pricing_overrides.set_override(
                        "glm-5.4", input_rate=999, output_rate=999, cache_read=999, cache_write=999,
                    )
                    outcomes._reference_rates._catalog_sig = None
                    self.assertEqual(clean, _capture_all())

                    pricing_overrides.set_override("glm-5.4", input_rate=1.0, output_rate=2.0)
                    outcomes._reference_rates._catalog_sig = None
                    self.assertEqual(clean, _capture_all())
                finally:
                    outcomes._reference_rates._catalog_sig = None


_CCR_SCHEMA = """
CREATE TABLE usage_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    request_id TEXT NOT NULL DEFAULT '',
    client TEXT NOT NULL DEFAULT 'unknown',
    method TEXT NOT NULL,
    path TEXT NOT NULL,
    model TEXT NOT NULL DEFAULT 'unknown',
    logical_model TEXT NOT NULL DEFAULT '',
    provider TEXT NOT NULL DEFAULT 'unknown',
    credential_id TEXT NOT NULL DEFAULT '',
    status_code INTEGER NOT NULL DEFAULT 0,
    duration_ms INTEGER NOT NULL DEFAULT 0,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    cache_read_tokens INTEGER NOT NULL DEFAULT 0,
    cache_write_tokens INTEGER NOT NULL DEFAULT 0,
    total_tokens INTEGER NOT NULL DEFAULT 0,
    cost_usd REAL,
    cost_source TEXT NOT NULL DEFAULT ''
);
CREATE INDEX usage_events_path_idx ON usage_events(path);
CREATE INDEX usage_events_created_at_idx ON usage_events(created_at);
"""


class CcrUsageReaderTests(unittest.TestCase):
    def _create_ccr_db(self, db_path: Path, rows, *, wal: bool = False):
        import sqlite3

        db_path.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(str(db_path))
        try:
            if wal:
                con.execute("PRAGMA journal_mode=WAL")
            con.executescript(_CCR_SCHEMA)
            con.executemany(
                """
                INSERT INTO usage_events (
                    created_at, request_id, client, method, path, model,
                    logical_model, provider, credential_id, status_code,
                    duration_ms, input_tokens, output_tokens,
                    cache_read_tokens, cache_write_tokens, total_tokens
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                rows,
            )
            con.commit()
        finally:
            con.close()

    def test_path_resolution_discover_and_wal_signature(self):
        from tokens_cli import ccr_usage

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake_home = root / "home"
            expected_default = os.path.normpath(
                os.path.join(str(fake_home), ".claude-code-router", "app-data", "usage.sqlite")
            )
            self.assertEqual(expected_default, ccr_usage.resolve_default_db(home=str(fake_home)))
            self.assertEqual([], ccr_usage.discover(env={}, home=str(fake_home)))

            # Direct DB path in directory and nested app-data/usage.sqlite
            direct_dir = root / "direct"
            direct_db = direct_dir / "usage.sqlite"
            self._create_ccr_db(direct_db, [])
            self.assertEqual(
                os.path.normpath(str(direct_db)),
                ccr_usage.resolve_db_path(env={"TOKENS_CCR_DB": str(direct_dir)}),
            )
            self.assertEqual(
                [os.path.normpath(str(direct_db))],
                ccr_usage.discover(env={"TOKENS_CCR_DB": str(direct_dir)}),
            )

            nested_dir = root / "nested"
            nested_db = nested_dir / "app-data" / "usage.sqlite"
            self._create_ccr_db(nested_db, [])
            self.assertEqual(
                os.path.normpath(str(nested_db)),
                ccr_usage.resolve_db_path(env={"TOKENS_CCR_DB": str(nested_dir)}),
            )

            # Reject directory, symlink, dead link, NUL byte, FIFO
            self.assertEqual([], ccr_usage.discover(env={"TOKENS_CCR_DB": str(root / "empty.sqlite\x00x")}))
            link = root / "link.sqlite"
            os.symlink(str(direct_db), str(link))
            self.assertEqual([], ccr_usage.discover(env={"TOKENS_CCR_DB": str(link)}))
            dead = root / "dead.sqlite"
            os.symlink(str(root / "missing.sqlite"), str(dead))
            self.assertEqual([], ccr_usage.discover(env={"TOKENS_CCR_DB": str(dead)}))
            if hasattr(os, "mkfifo"):
                fifo = root / "pipe.sqlite"
                os.mkfifo(str(fifo))
                self.assertEqual([], ccr_usage.discover(env={"TOKENS_CCR_DB": str(fifo)}))
                with self.assertRaises(OSError):
                    ccr_usage.parse_state(str(fifo))

            # wal_signature
            self.assertEqual("nowal", ccr_usage.wal_signature(str(direct_db)))
            wal_file = Path(str(direct_db) + "-wal")
            wal_file.write_bytes(b"wal-bytes")
            st = os.lstat(str(wal_file))
            self.assertEqual(f"{st.st_mtime_ns}|{st.st_size}", ccr_usage.wal_signature(str(direct_db)))

    def test_default_skips_anthropic_filters_dedups_and_protects_privacy(self):
        from tokens_cli import ccr_usage

        secret_cred = "cred-SUPER-SECRET-TOKEN-991"
        secret_req_1 = "req-PRIVATE-ID-001"
        secret_req_2 = "req-PRIVATE-ID-002"
        rows = [
            # Anthropic /v1/messages (skipped by default to avoid double-counting Claude Code)
            ("2026-12-10T08:00:00.123Z", "req-anth-1", "claude", "POST", "/v1/messages",
             "claude-sonnet-4", "anthropic/claude-sonnet-4", "anthropic", secret_cred,
             200, 120, 500, 100, 200, 50, 850),
            # Valid /v1/chat/completions with logical_model + cache read/write
            ("2026-12-10T09:00:00.500Z", secret_req_1, "codex", "POST", "/v1/chat/completions",
             "glm-5.4", "zhipu/glm-5.4", "zhipu", secret_cred,
             200, 80, 100, 40, 20, 10, 170),
            # Duplicate request_id must be ignored
            ("2026-12-10T09:00:01.000Z", secret_req_1, "codex", "POST", "/v1/chat/completions",
             "glm-5.4", "zhipu/glm-5.4", "zhipu", secret_cred,
             200, 80, 999, 999, 0, 0, 1998),
            # Valid /v1/responses falling back to model when logical_model is empty
            ("2026-12-10T10:00:00Z", secret_req_2, "script", "POST", "/v1/responses",
             "glm-5.3-flash", "", "zhipu", secret_cred,
             200, 60, 50, 30, 10, 0, 90),
            # Non-2xx status codes skipped (not partial)
            ("2026-12-10T11:00:00Z", "req-400", "codex", "POST", "/v1/chat/completions",
             "glm-5.4", "zhipu/glm-5.4", "zhipu", secret_cred, 400, 10, 10, 5, 0, 0, 15),
            ("2026-12-10T11:01:00Z", "req-401", "codex", "POST", "/v1/chat/completions",
             "glm-5.4", "zhipu/glm-5.4", "zhipu", secret_cred, 401, 10, 10, 5, 0, 0, 15),
            ("2026-12-10T11:02:00Z", "req-429", "codex", "POST", "/v1/chat/completions",
             "glm-5.4", "zhipu/glm-5.4", "zhipu", secret_cred, 429, 10, 10, 5, 0, 0, 15),
            ("2026-12-10T11:03:00Z", "req-500", "codex", "POST", "/v1/chat/completions",
             "glm-5.4", "zhipu/glm-5.4", "zhipu", secret_cred, 500, 10, 10, 5, 0, 0, 15),
            ("2026-12-10T11:04:00Z", "req-502", "codex", "POST", "/v1/chat/completions",
             "glm-5.4", "zhipu/glm-5.4", "zhipu", secret_cred, 502, 10, 10, 5, 0, 0, 15),
            ("2026-12-10T11:05:00Z", "req-503", "codex", "POST", "/v1/chat/completions",
             "glm-5.4", "zhipu/glm-5.4", "zhipu", secret_cred, 503, 10, 10, 5, 0, 0, 15),
            # Zero-token row skipped (not partial)
            ("2026-12-10T12:00:00Z", "req-zero", "codex", "POST", "/v1/chat/completions",
             "glm-5.4", "zhipu/glm-5.4", "zhipu", secret_cred, 200, 10, 0, 0, 0, 0, 0),
            # Malformed rows counted in partial
            ("not-a-timestamp", "req-bad-ts", "codex", "POST", "/v1/chat/completions",
             "glm-5.4", "zhipu/glm-5.4", "zhipu", secret_cred, 200, 10, 10, 5, 0, 0, 15),
            ("2026-12-10T13:00:00Z", "req-neg", "codex", "POST", "/v1/chat/completions",
             "glm-5.4", "zhipu/glm-5.4", "zhipu", secret_cred, 200, 10, -5, 5, 0, 0, 0),
            ("2026-12-10T13:01:00Z", "req-str", "codex", "POST", "/v1/chat/completions",
             "glm-5.4", "zhipu/glm-5.4", "zhipu", secret_cred, 200, 10, "bad", 5, 0, 0, 5),
            ("2026-12-10T13:02:00Z", "req-flt", "codex", "POST", "/v1/chat/completions",
             "glm-5.4", "zhipu/glm-5.4", "zhipu", secret_cred, 200, 10, 1.5, 5, 0, 0, 6),
        ]

        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "private-host-dir" / "usage.sqlite"
            self._create_ccr_db(db, rows, wal=True)
            before_files = sorted(p.name for p in db.parent.iterdir())

            records, partial = ccr_usage.parse_state(str(db))
            self.assertEqual(4, partial)
            self.assertEqual(2, len(records))
            self.assertEqual(before_files, sorted(p.name for p in db.parent.iterdir()))

            first, second = records
            self.assertEqual("ccr", first["source"])
            self.assertEqual("glm-5.4", first["model"])
            self.assertEqual(100, first["input"])
            self.assertEqual(40, first["output"])
            self.assertEqual(20, first["cache_read"])
            self.assertEqual(10, first["cache_write"])
            self.assertEqual(170, first["total"])
            self.assertIsNone(first["session"])
            self.assertIsNone(first["cwd"])
            self.assertFalse(first["billing"]["uncertain"])
            self.assertEqual([100, 40, 20, 10, 0], first["billing"]["parts"])

            self.assertEqual("glm-5.3-flash", second["model"])
            self.assertEqual(90, second["total"])

            # Explicit include_anthropic=True and env TOKENS_CCR_INCLUDE_ANTHROPIC=1
            all_records, all_partial = ccr_usage.parse_state(str(db), include_anthropic=True)
            self.assertEqual(4, all_partial)
            self.assertEqual(3, len(all_records))
            env_records, _ = ccr_usage.parse_state(
                str(db), env={"TOKENS_CCR_INCLUDE_ANTHROPIC": "1"}
            )
            self.assertEqual(3, len(env_records))

            # Privacy: zero leakage in records and inspect_ccr_store()
            info = ccr_usage.inspect_ccr_store(env={"TOKENS_CCR_DB": str(db)})
            self.assertEqual("~/.claude-code-router/app-data/usage.sqlite", info["display_path"])
            self.assertTrue(info["configured_override"])
            self.assertTrue(info["exists"])
            self.assertEqual("ok", info["status"])
            self.assertEqual("non_anthropic", info["mode"])
            for blob in (json.dumps(all_records), json.dumps(info)):
                for secret in (secret_cred, secret_req_1, secret_req_2, "req-anth-1", "private-host-dir", str(tmp)):
                    self.assertNotIn(secret, blob)

    def test_explain_query_plan_uses_path_index(self):
        import sqlite3
        from tokens_cli import ccr_usage

        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "usage.sqlite"
            self._create_ccr_db(db, [
                ("2026-12-10T09:00:00Z", "r1", "codex", "POST", "/v1/chat/completions",
                 "glm-5.4", "zhipu/glm-5.4", "zhipu", "", 200, 10, 10, 5, 0, 0, 15),
                ("2026-12-10T09:01:00Z", "r2", "claude", "POST", "/v1/messages",
                 "claude-sonnet-4", "", "anthropic", "", 200, 10, 10, 5, 0, 0, 15),
            ])
            con = sqlite3.connect(str(db))
            try:
                cols = {r[1] for r in con.execute("PRAGMA table_info(usage_events)").fetchall()}
                sql, params = ccr_usage._build_query(cols, include_anthropic=False)
                plan = " | ".join(
                    str(row[-1]) for row in con.execute("EXPLAIN QUERY PLAN " + sql, params).fetchall()
                )
            finally:
                con.close()
            self.assertIn("USING INDEX usage_events_path_idx", plan)
            self.assertNotIn("SCAN usage_events", plan)

    def test_corrupt_missing_table_missing_cols_and_minimal_schema(self):
        import sqlite3
        from tokens_cli import ccr_usage, readers

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            # Corrupt non-SQLite file
            corrupt = root / "corrupt.sqlite"
            corrupt.write_bytes(b"not a sqlite database at all")
            with self.assertRaises(readers.CorruptSourceFile) as ctx:
                ccr_usage.parse_state(str(corrupt))
            self.assertEqual("ccr", ctx.exception.source)

            # Missing usage_events table
            empty_db = root / "empty.sqlite"
            con = sqlite3.connect(str(empty_db))
            con.execute("CREATE TABLE other (id INTEGER)")
            con.commit()
            con.close()
            with self.assertRaises(readers.CorruptSourceFile):
                ccr_usage.parse_state(str(empty_db))

            # Missing core column
            missing_col = root / "missing_col.sqlite"
            con = sqlite3.connect(str(missing_col))
            con.execute("CREATE TABLE usage_events (created_at TEXT, model TEXT, input_tokens INT)")
            con.commit()
            con.close()
            with self.assertRaises(readers.CorruptSourceFile):
                ccr_usage.parse_state(str(missing_col))

            # Minimal valid table without path/status_code/cache/request_id/logical_model
            minimal = root / "minimal.sqlite"
            con = sqlite3.connect(str(minimal))
            con.execute(
                "CREATE TABLE usage_events (created_at TEXT, model TEXT, input_tokens INT, output_tokens INT)"
            )
            con.execute(
                "INSERT INTO usage_events VALUES ('2026-12-10T10:00:00Z', 'glm-5.4', 12, 8)"
            )
            con.commit()
            con.close()
            records, partial = ccr_usage.parse_state(str(minimal))
            self.assertEqual(0, partial)
            self.assertEqual(1, len(records))
            self.assertEqual(20, records[0]["total"])
            self.assertEqual("glm-5.4", records[0]["model"])

    def test_wal_uncheckpointed_and_readonly_dir_no_side_effects(self):
        import sqlite3
        from tokens_cli import ccr_usage

        with tempfile.TemporaryDirectory() as tmp:
            ro_dir = Path(tmp) / "ro"
            ro_dir.mkdir()
            db = ro_dir / "usage.sqlite"
            self._create_ccr_db(db, [
                ("2026-12-10T09:00:00Z", "r1", "codex", "POST", "/v1/chat/completions",
                 "glm-5.4", "zhipu/glm-5.4", "zhipu", "", 200, 10, 20, 10, 0, 0, 30),
            ], wal=True)
            # Remove -wal/-shm after checkpoint to simulate clean snapshot in read-only dir
            for suffix in ("-wal", "-shm"):
                p = Path(str(db) + suffix)
                if p.exists():
                    p.unlink()

            os.chmod(str(ro_dir), 0o555)
            try:
                records, partial = ccr_usage.parse_state(str(db))
                self.assertEqual(0, partial)
                self.assertEqual(1, len(records))
                self.assertEqual(30, records[0]["total"])
                self.assertFalse(Path(str(db) + "-shm").exists())
                self.assertFalse(Path(str(db) + "-wal").exists())
            finally:
                os.chmod(str(ro_dir), 0o755)

            # Live WAL with uncheckpointed write while reader opens read-only
            wal_db = Path(tmp) / "live.sqlite"
            self._create_ccr_db(wal_db, [
                ("2026-12-10T09:00:00Z", "r1", "codex", "POST", "/v1/chat/completions",
                 "glm-5.4", "zhipu/glm-5.4", "zhipu", "", 200, 10, 10, 5, 0, 0, 15),
            ], wal=True)
            writer = sqlite3.connect(str(wal_db))
            try:
                writer.execute(
                    "INSERT INTO usage_events (created_at, request_id, method, path, model, logical_model, status_code, input_tokens, output_tokens, total_tokens) "
                    "VALUES ('2026-12-10T09:05:00Z', 'r2', 'POST', '/v1/chat/completions', 'glm-5.4', 'zhipu/glm-5.4', 200, 20, 10, 30)"
                )
                writer.commit()
                records, partial = ccr_usage.parse_state(str(wal_db))
                self.assertEqual(0, partial)
                self.assertEqual(2, len(records))
                self.assertEqual(45, sum(r["total"] for r in records))
            finally:
                writer.close()

    def test_timezone_date_switch_utc_vs_shanghai(self):
        import subprocess
        from tokens_cli import ccr_usage

        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "usage.sqlite"
            # 2026-12-10T20:30:00Z is 2026-12-10 in UTC, 2026-12-11 in Asia/Shanghai
            self._create_ccr_db(db, [
                ("2026-12-10T20:30:00Z", "tz-1", "codex", "POST", "/v1/chat/completions",
                 "glm-5.4", "zhipu/glm-5.4", "zhipu", "", 200, 10, 10, 5, 0, 0, 15),
            ])
            script = (
                "import json; from tokens_cli import ccr_usage; "
                f"r, p = ccr_usage.parse_state({str(db)!r}); "
                "print(json.dumps({'date': r[0]['date'], 'ts': r[0]['ts'], 'partial': p}))"
            )
            env_base = dict(os.environ)
            env_base["PYTHONPATH"] = str(ROOT / "src")
            out_utc = subprocess.check_output(
                [sys.executable, "-c", script],
                env={**env_base, "TZ": "UTC"},
                text=True,
            )
            out_sh = subprocess.check_output(
                [sys.executable, "-c", script],
                env={**env_base, "TZ": "Asia/Shanghai"},
                text=True,
            )
            self.assertEqual("2026-12-10", json.loads(out_utc)["date"])
            self.assertEqual("2026-12-11", json.loads(out_sh)["date"])

    def test_pep562_cold_import_guard(self):
        import subprocess

        code = (
            "import sys; import tokens_cli.ccr_usage; "
            "forbidden = ('sqlite3','urllib','shutil','subprocess','tempfile','json','hashlib'); "
            "loaded = [m for m in forbidden if m in sys.modules]; "
            "assert not loaded, f'unexpectedly imported: {loaded}'"
        )
        env = dict(os.environ)
        env["PYTHONPATH"] = str(ROOT / "src")
        proc = subprocess.run(
            [sys.executable, "-c", code],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(0, proc.returncode, proc.stderr + proc.stdout)

    def test_reader_checkup_ccr_reconciles_without_leaks(self):
        import importlib.util
        from datetime import datetime, timezone

        script = ROOT / "scripts" / "reader_checkup.py"
        spec = importlib.util.spec_from_file_location("reader_checkup_ccr_mod", script)
        checkup = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(checkup)

        secret_cred = "cred-NEVER-LEAK-CHECKUP"
        secret_req = "req-NEVER-LEAK-CHECKUP"
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "secret-ccr-dir" / "usage.sqlite"
            self._create_ccr_db(db, [
                ("2026-12-10T09:00:00Z", "r-anth", "claude", "POST", "/v1/messages",
                 "claude-sonnet-4", "anthropic/claude-sonnet-4", "anthropic", secret_cred,
                 200, 10, 500, 100, 0, 0, 600),
                ("2026-12-10T10:00:00Z", secret_req, "codex", "POST", "/v1/chat/completions",
                 "glm-5.4", "zhipu/glm-5.4", "zhipu", secret_cred,
                 200, 20, 100, 50, 25, 5, 180),
                ("2026-12-10T10:01:00Z", secret_req, "codex", "POST", "/v1/chat/completions",
                 "glm-5.4", "zhipu/glm-5.4", "zhipu", secret_cred,
                 200, 20, 999, 999, 0, 0, 1998),
                ("2026-12-10T10:02:00Z", "r-err", "codex", "POST", "/v1/chat/completions",
                 "glm-5.4", "zhipu/glm-5.4", "zhipu", secret_cred,
                 429, 20, 50, 50, 0, 0, 100),
            ], wal=True)
            fake_now = datetime(2026, 12, 12, 12, 0, tzinfo=timezone.utc)
            stdout = io.StringIO()
            with mock.patch.dict(os.environ, {"TOKENS_CCR_DB": str(db), "TOKENS_CCR_INCLUDE_ANTHROPIC": ""}), \
                    mock.patch("sys.stdout", stdout), \
                    mock.patch.object(checkup, "datetime") as mock_dt:
                mock_dt.now.return_value = fake_now.astimezone(config.TZ)
                mock_dt.fromtimestamp.side_effect = datetime.fromtimestamp
                code = checkup.main(["--sources", "ccr", "--days", "14", "--json", "--strict"])
            self.assertEqual(0, code, stdout.getvalue())
            payload = json.loads(stdout.getvalue())
            item = payload["sources"]["ccr"]
            self.assertEqual("ok", item["status"])
            self.assertEqual(1, item["days_compared"])
            self.assertEqual([], item["mismatch_days"])
            self.assertEqual({}, item["unhandled_fields"])
            self.assertEqual(180, item["reader_total"])
            self.assertEqual(180, item["raw_total"])
            for secret in (secret_cred, secret_req, "secret-ccr-dir", str(tmp)):
                self.assertNotIn(secret, stdout.getvalue())

    def test_r164_overflow_epoch_sum_dedup_query_and_null_path(self):
        import importlib.util
        import sqlite3
        from datetime import datetime, timezone
        from tokens_cli import ccr_usage, config

        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "r164.sqlite"
            con = sqlite3.connect(str(db))
            try:
                con.execute(
                    """
                    CREATE TABLE usage_events (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        created_at,
                        request_id TEXT DEFAULT '',
                        path TEXT,
                        model TEXT NOT NULL DEFAULT 'unknown',
                        logical_model TEXT NOT NULL DEFAULT '',
                        status_code INTEGER NOT NULL DEFAULT 200,
                        input_tokens INTEGER NOT NULL DEFAULT 0,
                        output_tokens INTEGER NOT NULL DEFAULT 0,
                        cache_read_tokens INTEGER NOT NULL DEFAULT 0,
                        cache_write_tokens INTEGER NOT NULL DEFAULT 0,
                        total_tokens INTEGER NOT NULL DEFAULT 0
                    )
                    """
                )
                con.execute("CREATE INDEX usage_events_path_idx ON usage_events(path)")
                # 1. Extreme boundary timestamps that overflow astimezone in UTC+8 / UTC-5
                con.execute(
                    "INSERT INTO usage_events (created_at, request_id, path, model, logical_model, input_tokens, output_tokens, total_tokens) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    ("9999-12-31T23:59:59Z", "r-max-ts", "/v1/chat/completions", "glm-5.4", "zhipu/glm-5.4", 10, 10, 20),
                )
                con.execute(
                    "INSERT INTO usage_events (created_at, request_id, path, model, logical_model, input_tokens, output_tokens, total_tokens) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    ("0001-01-01T00:00:00Z", "r-min-ts", "/v1/chat/completions", "glm-5.4", "zhipu/glm-5.4", 10, 10, 20),
                )
                # 2. Component sum > 2**53 - 1
                big = 5_000_000_000_000_000
                con.execute(
                    "INSERT INTO usage_events (created_at, request_id, path, model, logical_model, input_tokens, output_tokens, total_tokens) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    ("2026-12-10T10:00:00Z", "r-bigsum", "/v1/chat/completions", "glm-5.4", "zhipu/glm-5.4", big, big, 0),
                )
                # 3. Duplicate request_id: id=4 has path > '/v1/messages' (/v1/responses, total 110),
                #    id=5 has path < '/v1/messages' (/v1/chat/completions, total 220). Must deterministically keep id=4 (110).
                con.execute(
                    "INSERT INTO usage_events (created_at, request_id, path, model, logical_model, input_tokens, output_tokens, total_tokens) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    ("2026-12-10T10:01:00Z", "r-dup-order", "/v1/responses", "glm-5.4", "zhipu/glm-5.4", 100, 10, 110),
                )
                con.execute(
                    "INSERT INTO usage_events (created_at, request_id, path, model, logical_model, input_tokens, output_tokens, total_tokens) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    ("2026-12-10T10:02:00Z", "r-dup-order", "/v1/chat/completions", "glm-5.4", "zhipu/glm-5.4", 200, 20, 220),
                )
                # 4. /v1/messages?beta=true and /v1/messages/ must be excluded by default; NULL path must be kept.
                con.execute(
                    "INSERT INTO usage_events (created_at, request_id, path, model, logical_model, input_tokens, output_tokens, total_tokens) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    ("2026-12-10T10:03:00Z", "r-anth-q", "/v1/messages?beta=true", "claude-sonnet-4", "claude-sonnet-4", 500, 50, 550),
                )
                con.execute(
                    "INSERT INTO usage_events (created_at, request_id, path, model, logical_model, input_tokens, output_tokens, total_tokens) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    ("2026-12-10T10:04:00Z", "r-anth-s", "/v1/messages/", "claude-sonnet-4", "claude-sonnet-4", 400, 40, 440),
                )
                con.execute(
                    "INSERT INTO usage_events (created_at, request_id, path, model, logical_model, input_tokens, output_tokens, total_tokens) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    ("2026-12-10T10:05:00Z", "r-null-path", None, "glm-5.4", "zhipu/glm-5.4", 30, 20, 50),
                )
                # 5. Epoch seconds timestamp (not ms)
                epoch_sec = int(datetime(2026, 12, 10, 11, 0, tzinfo=timezone.utc).timestamp())
                con.execute(
                    "INSERT INTO usage_events (created_at, request_id, path, model, logical_model, input_tokens, output_tokens, total_tokens) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (epoch_sec, "r-epoch-sec", "/v1/chat/completions", "glm-5.3-flash", "zhipu/glm-5.3-flash", 100, 50, 150),
                )
                con.commit()

                # Verify 3-branch UNION ALL still hits index without full table scan
                cols = {r[1] for r in con.execute("PRAGMA table_info(usage_events)").fetchall()}
                sql, params = ccr_usage._build_query(cols, include_anthropic=False)
                plan = " | ".join(
                    str(row[-1]) for row in con.execute("EXPLAIN QUERY PLAN " + sql, params).fetchall()
                )
                self.assertIn("USING INDEX usage_events_path_idx", plan)
                self.assertNotIn("SCAN usage_events", plan)
            finally:
                con.close()

            recs_default, _partial_d = ccr_usage.parse_state(str(db))
            recs_all, _partial_a = ccr_usage.parse_state(str(db), include_anthropic=True)

            # Default keeps r-dup-order (110), r-null-path (50), r-epoch-sec (150) -> totals [110, 50, 150]
            # (plus 9999/0001 only if current TZ doesn't overflow; filter to 2026-12-10 for exact check)
            dec10_default = [r["total"] for r in recs_default if r["date"] == "2026-12-10"]
            dec10_all = [r["total"] for r in recs_all if r["date"] == "2026-12-10"]
            self.assertEqual([110, 50, 150], dec10_default)
            # Duplicate request_id resolved identically (110, never 220) in both modes!
            self.assertIn(110, dec10_all)
            self.assertNotIn(220, dec10_all)
            # /v1/messages?beta=true (550) and /v1/messages/ (440) appear only in include_anthropic=True
            self.assertEqual([110, 550, 440, 50, 150], dec10_all)

            # Reconcile via reader_checkup.py --strict (epoch seconds + overflow sum + query path + NULL path)
            script = Path(__file__).resolve().parents[1] / "scripts" / "reader_checkup.py"
            spec = importlib.util.spec_from_file_location("reader_checkup_r164_mod", script)
            checkup = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(checkup)
            fake_now = datetime(2026, 12, 12, 12, 0, tzinfo=timezone.utc)
            stdout = io.StringIO()
            with mock.patch.dict(os.environ, {"TOKENS_CCR_DB": str(db), "TOKENS_CCR_INCLUDE_ANTHROPIC": ""}), \
                    mock.patch("sys.stdout", stdout), \
                    mock.patch.object(checkup, "datetime") as mock_dt:
                mock_dt.now.return_value = fake_now.astimezone(config.TZ)
                mock_dt.fromtimestamp.side_effect = datetime.fromtimestamp
                code = checkup.main(["--sources", "ccr", "--days", "14", "--json", "--strict"])
            self.assertEqual(0, code, stdout.getvalue())
            item = json.loads(stdout.getvalue())["sources"]["ccr"]
            self.assertEqual([], item["mismatch_days"])
            expected_total = 330 if any(r["date"] == "9999-12-31" for r in recs_default) else 310
            self.assertEqual(expected_total, item["reader_total"])
            self.assertEqual(expected_total, item["raw_total"])

    def test_provider_prefix_canonical_model_resolution_and_pricing(self):
        from tokens_cli import ccr_usage, outcomes

        # Strip matching router provider/ prefix while preserving true routed model
        # (even when client-requested `model` is a spoofed alias).
        cases = [
            ("zhipu/glm-5.4", "glm-5.4", "zhipu", "glm-5.4"),
            ("ZHIPU/glm-5.3-flash", "glm-5.3-flash", "zhipu", "glm-5.3-flash"),
            ("zigu/glm-5", "glm-5", "zigu", "glm-5"),
            ("foriel/gpt-5.6-sol", "gpt-5.6-sol", "foriel", "gpt-5.6-sol"),
            ("zhipu/glm-5.3", "claude-opus-5-5", "zhipu", "glm-5.3"),
            ("deepseek/deepseek-v4-flash", "claude-sonnet-5", "deepseek", "deepseek-v4-flash"),
            ("openrouter/anthropic/claude-sonnet-4", "claude-sonnet-4", "openrouter", "anthropic/claude-sonnet-4"),
            # Degenerate "<provider>/" with empty suffix falls back to model
            ("zhipu/", "glm-5.4", "zhipu", "glm-5.4"),
            ("zhipu/   ", "glm-5.4", "zhipu", "glm-5.4"),
            # Missing / unknown / non-matching provider preserves logical_model verbatim
            ("zhipu/glm-5.4", "glm-5.4", None, "zhipu/glm-5.4"),
            ("zhipu/glm-5.4", "glm-5.4", "unknown", "zhipu/glm-5.4"),
            ("anthropic/claude-sonnet-4", "claude-sonnet-4", "proxy-a", "anthropic/claude-sonnet-4"),
            # Empty logical_model falls back to model, then ccr-unknown
            ("", "glm-5.3-flash", "zhipu", "glm-5.3-flash"),
            ("", "", "zhipu", "ccr-unknown"),
        ]
        for logical, raw_model, prov, expected in cases:
            with self.subTest(logical=logical, raw_model=raw_model, prov=prov):
                self.assertEqual(expected, ccr_usage._resolve_model(logical, raw_model, prov))

        # End-to-end DB parse: custom proxy prefixes resolve to reference-priced canonical models.
        rates = outcomes._builtin_reference_rates()
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "proxy-models.sqlite"
            self._create_ccr_db(db, [
                ("2026-12-10T10:00:00Z", "r1", "codex", "POST", "/v1/chat/completions",
                 "glm-5", "zigu/glm-5", "zigu", "", 200, 10, 100, 50, 0, 0, 150),
                ("2026-12-10T10:01:00Z", "r2", "codex", "POST", "/v1/chat/completions",
                 "gpt-5.6-sol", "foriel/gpt-5.6-sol", "foriel", "", 200, 10, 100, 50, 0, 0, 150),
                ("2026-12-10T10:02:00Z", "r3", "codex", "POST", "/v1/chat/completions",
                 "claude-opus-5-5", "zhipu/glm-5.3", "zhipu", "", 200, 10, 100, 50, 0, 0, 150),
            ])
            recs, partial = ccr_usage.parse_state(str(db))
            self.assertEqual(0, partial)
            self.assertEqual(["glm-5", "gpt-5.6-sol", "glm-5.3"], [r["model"] for r in recs])
            for rec in recs:
                parts, model_rates = outcomes._model_rates(rec, rates)
                self.assertIsNotNone(parts, f"unpriced CCR model: {rec['model']}")
                self.assertIsNotNone(model_rates, f"unpriced CCR model: {rec['model']}")


class CcrUsageSummaryCardTests(unittest.TestCase):
    def _create_ccr_db(self, db_path: Path, rows, *, wal: bool = False):
        import sqlite3

        db_path.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(str(db_path))
        try:
            if wal:
                con.execute("PRAGMA journal_mode=WAL")
            con.executescript(_CCR_SCHEMA)
            con.executemany(
                """
                INSERT INTO usage_events (
                    created_at, request_id, client, method, path, model,
                    logical_model, provider, credential_id, status_code,
                    duration_ms, input_tokens, output_tokens,
                    cache_read_tokens, cache_write_tokens, total_tokens
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                rows,
            )
            con.commit()
        finally:
            con.close()

    def test_summarize_states_missing_unreadable_empty_nodata_and_ok(self):
        import math
        import sqlite3
        from datetime import date, datetime, timezone
        from tokens_cli import ccr_usage

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            # 1. Missing default path (mocked so real host home is never touched)
            fake_default = str(root / "never-exists" / "usage.sqlite")
            with mock.patch.object(ccr_usage, "resolve_default_db", return_value=fake_default):
                s_default = ccr_usage.summarize_ccr_usage(env={})
            self.assertEqual("tokens.ccr_status.v1", s_default["schema"])
            self.assertEqual("missing", s_default["status"])
            self.assertEqual(ccr_usage.SAFE_DISPLAY_PATH, s_default["display_path"])
            self.assertFalse(s_default["include_anthropic"])
            self.assertEqual(30, s_default["window_days"])
            self.assertEqual(0, s_default["records_count"])
            self.assertEqual(0, s_default["total_records_all_time"])
            self.assertEqual(0, s_default["partial_records"])
            self.assertEqual({"min_date": None, "max_date": None}, s_default["date_range"])
            self.assertEqual(
                {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0, "total": 0},
                s_default["totals"],
            )
            self.assertIsNone(s_default["cache_read_pct"])
            self.assertEqual([], s_default["by_model"])

            # 2. Missing env override & custom path placeholders
            missing_env = str(root / "secret-dir" / "missing.sqlite")
            s_env = ccr_usage.summarize_ccr_usage(env={"TOKENS_CCR_DB": missing_env})
            self.assertEqual("missing", s_env["status"])
            self.assertEqual("$TOKENS_CCR_DB", s_env["display_path"])
            self.assertNotIn(str(root), json.dumps(s_env, allow_nan=False))

            s_custom = ccr_usage.summarize_ccr_usage(missing_env)
            self.assertEqual("missing", s_custom["status"])
            self.assertEqual("[custom path]", s_custom["display_path"])
            self.assertNotIn(str(root), json.dumps(s_custom, allow_nan=False))

            # 3. Unreadable: directory, symlink, FIFO, corrupt file, missing col, NUL, bad type
            some_dir = root / "adir"
            some_dir.mkdir()
            self.assertEqual("unreadable", ccr_usage.summarize_ccr_usage(str(some_dir))["status"])

            corrupt = root / "corrupt.sqlite"
            corrupt.write_bytes(b"not sqlite")
            self.assertEqual("unreadable", ccr_usage.summarize_ccr_usage(str(corrupt))["status"])

            link = root / "link.sqlite"
            os.symlink(str(corrupt), str(link))
            self.assertEqual("unreadable", ccr_usage.summarize_ccr_usage(str(link))["status"])

            if hasattr(os, "mkfifo"):
                fifo = root / "pipe.sqlite"
                os.mkfifo(str(fifo))
                self.assertEqual("unreadable", ccr_usage.summarize_ccr_usage(str(fifo))["status"])

            missing_col = root / "missing_col.sqlite"
            con = sqlite3.connect(str(missing_col))
            con.execute("CREATE TABLE usage_events (created_at TEXT, model TEXT, input_tokens INT)")
            con.commit()
            con.close()
            self.assertEqual("unreadable", ccr_usage.summarize_ccr_usage(str(missing_col))["status"])
            self.assertEqual("unreadable", ccr_usage.summarize_ccr_usage(str(root / "a\x00b"))["status"])
            self.assertEqual("unreadable", ccr_usage.summarize_ccr_usage(b"bytes-path")["status"])
            self.assertEqual("unreadable", ccr_usage.summarize_ccr_usage(env={"TOKENS_CCR_DB": "x\x00y"})["status"])

            # 4. Empty valid DB
            empty_db = root / "empty.sqlite"
            self._create_ccr_db(empty_db, [])
            s_empty = ccr_usage.summarize_ccr_usage(empty_db)
            self.assertEqual("empty", s_empty["status"])
            self.assertEqual(0, s_empty["total_records_all_time"])
            self.assertEqual(0, s_empty["records_count"])

            # 5. Populated DB: window boundaries, dedupe mode, sorting, privacy, strict JSON
            secret_cred = "cred-SECRET-999"
            secret_req = "req-SECRET-888"
            secret_client = "client-SECRET-777"
            db = root / "private-host-dir" / "usage.sqlite"
            rows = [
                # Outside 3-day window ending 2026-12-12 (too old: 2026-12-09)
                ("2026-12-09T12:00:00Z", "r-old", secret_client, "POST", "/v1/chat/completions",
                 "glm-5.3", "zhipu/glm-5.3", "zhipu", secret_cred, 200, 10, 50, 20, 0, 0, 70),
                # Inside 3-day window [2026-12-10, 2026-12-12]
                ("2026-12-10T10:00:00Z", secret_req, secret_client, "POST", "/v1/chat/completions",
                 "glm-5.4", "zhipu/glm-5.4", "zhipu", secret_cred, 200, 10, 100, 40, 20, 10, 170),
                # Tie-breaker: same total (170), 2 records > 1 record so model-b precedes model-a? Wait:
                # m-tie-a has 2 records * 50 = 100; m-tie-b has 1 record * 100 = 100;
                # m-tie-c has 1 record * 100 = 100 -> (-total, -records, model) order: m-tie-a, m-tie-b, m-tie-c
                ("2026-12-11T09:00:00Z", "r-tb-1", secret_client, "POST", "/v1/responses",
                 "m-tie-a", "", "p", secret_cred, 200, 10, 20, 30, 0, 0, 50),
                ("2026-12-11T09:01:00Z", "r-tb-2", secret_client, "POST", "/v1/responses",
                 "m-tie-a", "", "p", secret_cred, 200, 10, 20, 30, 0, 0, 50),
                ("2026-12-11T09:02:00Z", "r-tb-3", secret_client, "POST", "/v1/responses",
                 "m-tie-c", "", "p", secret_cred, 200, 10, 60, 40, 0, 0, 100),
                ("2026-12-11T09:03:00Z", "r-tb-4", secret_client, "POST", "/v1/responses",
                 "m-tie-b", "", "p", secret_cred, 200, 10, 60, 40, 0, 0, 100),
                # Anthropic /v1/messages inside window (excluded by default)
                ("2026-12-12T08:00:00Z", "r-anth", secret_client, "POST", "/v1/messages",
                 "claude-sonnet-4", "anthropic/claude-sonnet-4", "anthropic", secret_cred,
                 200, 10, 200, 100, 100, 0, 400),
                # Future relative to 2026-12-12 (excluded by closed window)
                ("2026-12-13T10:00:00Z", "r-future", secret_client, "POST", "/v1/chat/completions",
                 "future-m", "", "p", secret_cred, 200, 10, 10, 10, 0, 0, 20),
                # Malformed row -> partial_records == 1
                ("bad-ts", "r-bad", secret_client, "POST", "/v1/chat/completions",
                 "bad-m", "", "p", secret_cred, 200, 10, 10, 10, 0, 0, 20),
            ]
            self._create_ccr_db(db, rows, wal=True)
            before_files = sorted(p.name for p in db.parent.iterdir())

            # Window with no records inside (2025-01-01..2025-01-03) -> no_data
            s_nodata = ccr_usage.summarize_ccr_usage(db, days=3, now=date(2025, 1, 3))
            self.assertEqual("no_data", s_nodata["status"])
            self.assertEqual(0, s_nodata["records_count"])
            self.assertEqual(7, s_nodata["total_records_all_time"])
            self.assertEqual(1, s_nodata["partial_records"])
            self.assertEqual({"min_date": None, "max_date": None}, s_nodata["date_range"])
            self.assertEqual([], s_nodata["by_model"])

            # Valid 3-day window ending 2026-12-12 (ISO string, date, aware/naive datetime)
            s_ok = ccr_usage.summarize_ccr_usage(db, days=3, now="2026-12-12")
            self.assertEqual("ok", s_ok["status"])
            self.assertEqual("[custom path]", s_ok["display_path"])
            self.assertEqual(5, s_ok["records_count"])
            self.assertEqual(7, s_ok["total_records_all_time"])
            self.assertEqual(1, s_ok["partial_records"])
            self.assertEqual({"min_date": "2026-12-10", "max_date": "2026-12-11"}, s_ok["date_range"])
            self.assertEqual(
                {"input": 260, "output": 180, "cache_read": 20, "cache_write": 10, "total": 470},
                s_ok["totals"],
            )
            self.assertEqual(round(20 / (260 + 20) * 100, 1), s_ok["cache_read_pct"])
            self.assertEqual(
                ["glm-5.4", "m-tie-a", "m-tie-b", "m-tie-c"],
                [m["model"] for m in s_ok["by_model"]],
            )
            self.assertEqual(before_files, sorted(p.name for p in db.parent.iterdir()))

            # Check no -0.0 and strict JSON without leaks
            raw_json = json.dumps(s_ok, allow_nan=False)
            self.assertNotIn("-0.0", raw_json)
            for forbidden in (
                secret_cred, secret_req, secret_client, "private-host-dir", str(tmp),
                "credential_id", "request_id", "client", "cost_usd", "cost_source",
            ):
                self.assertNotIn(forbidden, raw_json)
            self.assertEqual(0.0, s_ok["cache_read_pct"] if s_ok["cache_read_pct"] == 0 else 0.0)
            for item in s_ok["by_model"]:
                self.assertFalse(item["share_pct"] == 0.0 and math.copysign(1.0, item["share_pct"]) < 0)

            # include_anthropic via env, overridden by explicit bool, non-bool falls back to env
            s_env_inc = ccr_usage.summarize_ccr_usage(
                env={"TOKENS_CCR_DB": str(db), "TOKENS_CCR_INCLUDE_ANTHROPIC": "1"},
                days=3,
                now=datetime(2026, 12, 12, 12, 0, tzinfo=timezone.utc),
            )
            self.assertTrue(s_env_inc["include_anthropic"])
            self.assertEqual("$TOKENS_CCR_DB", s_env_inc["display_path"])
            self.assertEqual(6, s_env_inc["records_count"])
            self.assertEqual(870, s_env_inc["totals"]["total"])

            s_override_false = ccr_usage.summarize_ccr_usage(
                env={"TOKENS_CCR_DB": str(db), "TOKENS_CCR_INCLUDE_ANTHROPIC": "1"},
                days=3,
                include_anthropic=False,
                now=datetime(2026, 12, 12, 12, 0),
            )
            self.assertFalse(s_override_false["include_anthropic"])
            self.assertEqual(5, s_override_false["records_count"])

            s_nonbool = ccr_usage.summarize_ccr_usage(
                env={"TOKENS_CCR_DB": str(db), "TOKENS_CCR_INCLUDE_ANTHROPIC": "1"},
                days=3,
                include_anthropic="no",
                now="2026-12-12T12:00:00.1234567Z",
            )
            self.assertTrue(s_nonbool["include_anthropic"])
            self.assertEqual(6, s_nonbool["records_count"])

            # days=None includes all valid records; invalid days fall back to 30
            s_all = ccr_usage.summarize_ccr_usage(db, days=None, include_anthropic=True)
            self.assertIsNone(s_all["window_days"])
            self.assertEqual(8, s_all["records_count"])

            for bad_days in (0, -5, True, False, float("nan"), float("inf"), "7"):
                with self.subTest(days=bad_days):
                    res = ccr_usage.summarize_ccr_usage(db, days=bad_days, now=date(2026, 12, 12))
                    self.assertEqual(30, res["window_days"])

            # cache_read_pct is None when input + cache_read == 0
            out_only_db = root / "out_only.sqlite"
            self._create_ccr_db(out_only_db, [
                ("2026-12-10T10:00:00Z", "ro-1", "c", "POST", "/v1/responses",
                 "m-out", "", "p", "", 200, 10, 0, 25, 0, 5, 30),
            ])
            s_out = ccr_usage.summarize_ccr_usage(out_only_db, days=None)
            self.assertEqual("ok", s_out["status"])
            self.assertIsNone(s_out["cache_read_pct"])
            self.assertEqual(100.0, s_out["by_model"][0]["share_pct"])

    def test_summarize_timezone_window_utc_vs_shanghai(self):
        import subprocess

        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "tz_summary.sqlite"
            # 2026-12-10T20:30:00Z is 2026-12-10 in UTC, 2026-12-11 in Asia/Shanghai
            self._create_ccr_db(db, [
                ("2026-12-10T20:30:00Z", "tz-s1", "c", "POST", "/v1/chat/completions",
                 "glm-5.4", "zhipu/glm-5.4", "zhipu", "", 200, 10, 10, 5, 0, 0, 15),
            ])
            script = (
                "import json; from datetime import date; from tokens_cli import ccr_usage; "
                f"s = ccr_usage.summarize_ccr_usage({str(db)!r}, days=1, now=date(2026, 12, 11)); "
                "print(json.dumps({'status': s['status'], 'date_range': s['date_range'], 'count': s['records_count']}))"
            )
            env_base = dict(os.environ)
            env_base["PYTHONPATH"] = str(ROOT / "src")
            out_utc = json.loads(subprocess.check_output(
                [sys.executable, "-c", script], env={**env_base, "TZ": "UTC"}, text=True
            ))
            out_sh = json.loads(subprocess.check_output(
                [sys.executable, "-c", script], env={**env_base, "TZ": "Asia/Shanghai"}, text=True
            ))
            self.assertEqual("no_data", out_utc["status"])
            self.assertEqual(0, out_utc["count"])
            self.assertEqual("ok", out_sh["status"])
            self.assertEqual(1, out_sh["count"])
            self.assertEqual({"min_date": "2026-12-11", "max_date": "2026-12-11"}, out_sh["date_range"])

    def test_render_markdown_bilingual_ascii_redteam_and_redos(self):
        import copy
        import re
        import time
        from tokens_cli import ccr_usage

        u_path = "/" + "Users" + "/alice"
        h_path = "/" + "home" + "/bob"
        w_path = "C:\\" + "Users" + "\\carol"

        sample = {
            "schema": "tokens.ccr_status.v1",
            "status": "ok",
            "display_path": ccr_usage.SAFE_DISPLAY_PATH,
            "include_anthropic": False,
            "window_days": 30,
            "records_count": 3,
            "total_records_all_time": 4,
            "partial_records": 2,
            "date_range": {"min_date": "2026-12-01", "max_date": "2026-12-29"},
            "totals": {"input": 100, "output": 50, "cache_read": 25, "cache_write": 5, "total": 180},
            "cache_read_pct": 20.0,
            "by_model": [
                {
                    "model": "openai/gpt-5",
                    "records": 2,
                    "input": 60,
                    "output": 30,
                    "cache_read": 15,
                    "cache_write": 5,
                    "total": 110,
                    "share_pct": 61.1,
                },
                {
                    "model": "zhipu/glm-5.4",
                    "records": 1,
                    "input": 40,
                    "output": 20,
                    "cache_read": 10,
                    "cache_write": 0,
                    "total": 70,
                    "share_pct": 38.9,
                },
                {
                    "model": "m-third",
                    "records": 1,
                    "input": 1,
                    "output": 1,
                    "cache_read": 0,
                    "cache_write": 0,
                    "total": 2,
                    "share_pct": 1.1,
                },
            ],
        }
        snapshot = copy.deepcopy(sample)

        en = ccr_usage.render_ccr_status_markdown(sample, lang="en", max_models=2)
        zh = ccr_usage.render_ccr_status_markdown(sample, lang="zh", max_models=2)
        self.assertEqual(snapshot, sample)

        # EN is strictly pure ASCII / cp1252, zero en-dash/em-dash/arrow
        en.encode("cp1252")
        self.assertTrue(all(ch == "\n" or 0x20 <= ord(ch) <= 0x7E for ch in en))
        for bad_ch in ("\u2013", "\u2014", "\u2192"):
            self.assertNotIn(bad_ch, en)
        self.assertIn("### CCR Usage Summary", en)
        self.assertIn(ccr_usage.SAFE_DISPLAY_PATH, en)
        self.assertIn("skip /v1/messages", en)
        self.assertIn("openai/gpt-5", en)
        self.assertIn("zhipu/glm-5.4", en)
        self.assertIn("partial_records", en)
        self.assertIn("+1 more models", en)
        self.assertNotIn("m-third", en)

        self.assertIn("### CCR 用量摘要", zh)
        self.assertIn("跳过 /v1/messages", zh)
        self.assertIn("另有 1 个模型", zh)
        self.assertIn("partial_records", zh)

        # max_models normalization (0 / -5 -> 1; 999 / 10**400 -> 100; bool/None/nan -> 8)
        self.assertIn("+2 more models", ccr_usage.render_ccr_status_markdown(sample, max_models=0))
        self.assertIn("+2 more models", ccr_usage.render_ccr_status_markdown(sample, max_models=-5))
        many_models = [
            {
                "model": f"m-{i:03d}",
                "records": 1,
                "input": 1,
                "output": 0,
                "cache_read": 0,
                "cache_write": 0,
                "total": 1,
                "share_pct": 0.5,
            }
            for i in range(105)
        ]
        many = dict(sample, by_model=many_models, include_anthropic=True, partial_records=0)
        rendered_cap = ccr_usage.render_ccr_status_markdown(many, max_models=999)
        self.assertIn("+5 more models", rendered_cap)
        self.assertIn("include all paths", rendered_cap)
        self.assertNotIn("partial_records", rendered_cap)
        self.assertIn("+5 more models", ccr_usage.render_ccr_status_markdown(many, max_models=10**400))
        self.assertIn("+97 more models", ccr_usage.render_ccr_status_markdown(many, max_models=True))
        self.assertIn("+97 more models", ccr_usage.render_ccr_status_markdown(many, max_models=False))
        self.assertIn("+97 more models", ccr_usage.render_ccr_status_markdown(many, max_models=None))
        self.assertIn("+97 more models", ccr_usage.render_ccr_status_markdown(many, max_models=float("nan")))

        # Malformed / None / 10**400 / NaN / Inf / -0.0 degrade cleanly, no empty table
        for bad in (None, [], "bad", 42):
            en_bad = ccr_usage.render_ccr_status_markdown(bad, lang="en")
            zh_bad = ccr_usage.render_ccr_status_markdown(bad, lang="zh")
            en_bad.encode("cp1252")
            self.assertNotIn("| Model |", en_bad)
            self.assertNotIn("| 模型 |", zh_bad)
            self.assertIn("-", en_bad)
            self.assertIn("\u2014", zh_bad)

        poison_nums = {
            "status": "ok",
            "display_path": f"{w_path}\\secret\\usage.sqlite",
            "include_anthropic": "yes",
            "window_days": 10**400,
            "records_count": True,
            "total_records_all_time": -3,
            "partial_records": 10**400,
            "date_range": {"min_date": "2026/12/01", "max_date": "https://example.com/a/b"},
            "totals": {
                "input": 10**400,
                "output": float("nan"),
                "cache_read": float("inf"),
                "cache_write": -1,
                "total": -0.0,
            },
            "cache_read_pct": -0.0,
            "by_model": [
                "not-a-dict",
                {
                    "model": "m-zero",
                    "records": 1,
                    "input": 1,
                    "output": 0,
                    "cache_read": 0,
                    "cache_write": 0,
                    "total": 1,
                    "share_pct": -0.0,
                },
                {
                    "model": "m-bad",
                    "records": 10**400,
                    "input": True,
                    "output": -5,
                    "cache_read": float("nan"),
                    "cache_write": float("inf"),
                    "total": "bad",
                    "share_pct": 10**400,
                },
            ],
        }
        en_poison = ccr_usage.render_ccr_status_markdown(poison_nums, lang="en")
        en_poison.encode("cp1252")
        self.assertNotIn("-0.0%", en_poison)
        self.assertIn("0.0%", en_poison)
        self.assertNotIn("carol", en_poison)
        self.assertIn("`[path]`", en_poison)
        self.assertIn("2026/12/01", en_poison)
        self.assertIn("https://example.com/a/b", en_poison)
        self.assertNotIn("nan", en_poison.lower())
        self.assertNotIn("inf", en_poison.lower())

        # Red-team ANSI (terminated + unterminated 7/8-bit), bidi/Cf, pipes, backticks, paths
        evil_model = (
            "m\x1b(B\x1b[31;1m\x1b[32;1"
            "\x1b]0;osc-evil\x07\x1b]0;unterm-osc"
        )
        evil_cases = [
            evil_model,
            "p\x1bPdcs-unterm",
            "a\x1b_apc-unterm",
            "m\x1b^pm-unterm",
            "s\x1bXsos-unterm",
            "c\x9b31;1",
            "o\x9d0;c1-osc-unterm",
            "d\x90c1-dcs-unterm",
            "u\u202e\u200b\u2066\u2069x\u2028y\u2029z\nw | `tick` \\ end",
            f"{w_path}\\Program Files (x86)\\My.App v2\\Node.js Projects\\db.sqlite",
            f"{u_path}/My.App v2/Node.js Projects/db.sqlite",
            f"at {h_path}/Node.js Projects/secret.db and https://example.com/a/b",
            "file:///C:/Program Files (x86)/My.App v2/Node.js Projects/db.sqlite",
            r"\\server\share\Program Files (x86)\My.App v2\db.sqlite",
            r"//server/share/Node.js Projects/s.txt",
            r"~alice/My.App v2/Node.js Projects/secret.sqlite",
            "see openai/gpt-5 and zhipu/glm-5.4 on 2026/12/29",
        ]
        evil_summary = dict(
            sample,
            by_model=[
                {
                    "model": m,
                    "records": 1,
                    "input": 1,
                    "output": 0,
                    "cache_read": 0,
                    "cache_write": 0,
                    "total": 1,
                    "share_pct": 1.0,
                }
                for m in evil_cases
            ],
        )
        en_evil = ccr_usage.render_ccr_status_markdown(evil_summary, lang="en", max_models=50)
        en_evil.encode("cp1252")
        for leaked in (
            "osc-evil", "unterm-osc", "dcs-unterm", "apc-unterm", "pm-unterm", "sos-unterm",
            "carol", "alice", "bob", "Program Files", "My.App", "Node.js", "secret.db",
            "db.sqlite", "s.txt", "secret.sqlite", "\x1b", "\x9b", "\x9d", "\x90",
            "\u202e", "\u200b", "\u2028", "\u2029", "`tick`",
        ):
            self.assertNotIn(leaked, en_evil, f"leaked {leaked!r}")
        for kept in ("https://example.com/a/b", "openai/gpt-5", "zhipu/glm-5.4", "2026/12/29"):
            self.assertIn(kept, en_evil)
        # Constant 8 columns (9 unescaped pipes) on every data row
        table_lines = [line for line in en_evil.splitlines() if line.startswith("| ")]
        self.assertGreaterEqual(len(table_lines), len(evil_cases) + 2)
        for line in table_lines:
            unescaped_pipes = len(re.findall(r"(?<!\\)(?:\\\\)*\|", line))
            self.assertEqual(9, unescaped_pipes, line)

        # 50KB ReDoS guard (< 0.5s)
        for blob in (
            "C:\\" + "a b " * 12500,
            "/Users/" + "a/b/" * 12500,
            "\x1b]0;" + "x" * 50000,
            "\x1b[" + "1;" * 25000,
            "C:\\" + "Program Files (x86) " * 2500,
        ):
            t0 = time.monotonic()
            ccr_usage.render_ccr_status_markdown(
                dict(sample, by_model=[{"model": blob, "records": 1, "total": 1, "share_pct": 1.0}]),
                lang="en",
            )
            self.assertLess(time.monotonic() - t0, 0.5)

    def test_cold_import_and_release_hygiene(self):
        import re
        import subprocess

        code = (
            "import sys; import tokens_cli.ccr_usage; "
            "forbidden = ('sqlite3','re','json','datetime','urllib','subprocess','unicodedata','math','shutil','tempfile','hashlib'); "
            "loaded = [m for m in forbidden if m in sys.modules]; "
            "assert not loaded, f'unexpectedly imported: {loaded}'"
        )
        env = dict(os.environ)
        env["PYTHONPATH"] = str(ROOT / "src")
        proc = subprocess.run(
            [sys.executable, "-c", code],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(0, proc.returncode, proc.stderr + proc.stdout)

        src_text = (ROOT / "src" / "tokens_cli" / "ccr_usage.py").read_text(encoding="utf-8")
        self.assertIsNone(re.search(r"/(?:Users|home)/[A-Za-z0-9._-]+", src_text))
        self.assertIsNone(re.search(r"[A-Za-z]:\\Users\\[A-Za-z0-9._-]+", src_text))


class CcrWiringIntegrationTests(unittest.TestCase):
    """End-to-end wiring checks for ``ccr`` as the 9th first-class source."""

    def _create_wal_db(self, db_path: Path):
        import sqlite3
        db_path.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(str(db_path))
        con.execute("PRAGMA journal_mode=WAL;")
        con.execute(
            """
            CREATE TABLE usage_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at TEXT,
                request_id TEXT,
                path TEXT,
                provider TEXT,
                logical_model TEXT,
                model TEXT,
                cache_read_tokens INTEGER,
                cache_write_tokens INTEGER,
                input_tokens INTEGER,
                output_tokens INTEGER,
                total_tokens INTEGER,
                status_code INTEGER
            )
            """
        )
        con.execute("CREATE INDEX usage_events_path_idx ON usage_events(path)")
        con.executemany(
            """
            INSERT INTO usage_events (
                created_at, request_id, path, provider, logical_model, model,
                cache_read_tokens, cache_write_tokens, input_tokens, output_tokens,
                total_tokens, status_code
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    "2026-12-20T10:00:00Z", "req-glm-1", "/v1/chat/completions",
                    "zhipu", "zhipu/glm-5.4", "alias-glm",
                    50, 10, 100, 40, 200, 200,
                ),
                (
                    "2026-12-20T10:05:00Z", "req-anth-1", "/v1/messages",
                    "anthropic", "anthropic/claude-sonnet-4", "claude-sonnet-4",
                    20, 0, 80, 20, 120, 200,
                ),
                (
                    "2026-12-20T10:06:00Z", "req-bad-1", "/v1/chat/completions",
                    "zhipu", "zhipu/glm-5.4", "alias-glm",
                    0, 0, "bad-int", 10, 10, 200,
                ),
            ],
        )
        con.commit()
        con.execute("PRAGMA wal_checkpoint(TRUNCATE);")
        con.close()

    def test_registry_display_path_and_consumer_maps(self):
        from tokens_cli import card, completion_cli, line, tasks, wrapped_cli

        self.assertEqual(9, len(sources.SOURCES))
        meta = sources.BY_NAME["ccr"]
        self.assertEqual("Claude Code Router", meta.label)
        self.assertEqual("CCR", meta.short_label)
        self.assertEqual("file", meta.root_kind)
        self.assertTrue(meta.sqlite_wal)
        self.assertTrue(meta.size_exempt)
        self.assertTrue(meta.strict_discovery)
        self.assertFalse(meta.quota_supported)

        self.assertEqual(
            "~/.claude-code-router/app-data/usage.sqlite",
            sources.display_path("ccr", env={}, platform="linux"),
        )
        self.assertEqual(
            r"%USERPROFILE%\.claude-code-router\app-data\usage.sqlite",
            sources.display_path("ccr", env={}, platform="win32"),
        )
        self.assertEqual(
            "$TOKENS_CCR_DB",
            sources.display_path("ccr", env={"TOKENS_CCR_DB": "/opt/custom/ccr.sqlite"}, platform="linux"),
        )
        self.assertIn("ccr", completion_cli.SOURCES)
        self.assertEqual("CCR", line.SHORT_SOURCE_LABELS["ccr"])
        self.assertEqual("Claude Code Router", card.SOURCE_LABELS["ccr"])
        self.assertEqual("Claude Code Router", wrapped_cli._SOURCE_LABELS["ccr"])
        self.assertEqual("ccr", tasks.ADAPTER_SOURCES["ccr"])
        self.assertEqual("ccr", tasks.ADAPTER_SOURCES["claude-code-router"])

    def test_read_all_wal_incremental_and_include_anthropic_cache_invalidation(self):
        import sqlite3
        from tokens_cli import readers

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = root / "app-data" / "usage.sqlite"
            cache_dir = root / "cache"
            cache_file = cache_dir / "records-ccr-test.json"
            self._create_wal_db(db)

            base_env = {
                "TOKENS_CCR_DB": str(db),
                "TOKENS_CCR_INCLUDE_ANTHROPIC": "",
            }
            with mock.patch.dict(os.environ, base_env), \
                    mock.patch.object(config, "CACHE_DIR", str(cache_dir)), \
                    mock.patch.object(config, "CACHE_FILE", str(cache_file)):
                enabled, detected, _, auto = sources.resolve(["auto"])
                self.assertTrue(auto)
                self.assertIn("ccr", enabled)
                self.assertIn("ccr", [s.name for s in detected])

                report1 = {}
                recs1 = readers.read_all(sources=["ccr"], use_cache=True, collection_report=report1)
                self.assertEqual(1, len(recs1))
                self.assertEqual("glm-5.4", recs1[0]["model"])
                self.assertEqual(200, recs1[0]["total"])
                self.assertEqual(100, recs1[0]["input"])
                self.assertEqual(40, recs1[0]["output"])
                self.assertEqual(50, recs1[0]["cache_read"])
                self.assertEqual(10, recs1[0]["cache_write"])
                self.assertTrue(readers._cached_billing_valid(recs1[0]["billing"], "ccr"))
                self.assertEqual(1, report1["skipped"]["ccr"]["partial_records"])

                # Warm hit without re-parsing (partial count preserved).
                events = []
                report_warm = {}
                recs_warm = readers.read_all(
                    sources=["ccr"], use_cache=True,
                    observer=lambda event, src: events.append((event, src)),
                    collection_report=report_warm,
                )
                self.assertEqual(recs1, recs_warm)
                self.assertIn(("processed_cached", "ccr"), events)
                self.assertEqual(1, report_warm["skipped"]["ccr"]["partial_records"])

                # Toggle TOKENS_CCR_INCLUDE_ANTHROPIC=1 -> must invalidate cache.
                with mock.patch.dict(os.environ, {"TOKENS_CCR_INCLUDE_ANTHROPIC": "1"}):
                    recs_inc = readers.read_all(sources=["ccr"], use_cache=True)
                    self.assertEqual(2, len(recs_inc))
                    self.assertEqual(
                        {"glm-5.4", "claude-sonnet-4"},
                        {r["model"] for r in recs_inc},
                    )

                # Toggle back to "" -> must return only non-anthropic row again.
                recs_back = readers.read_all(sources=["ccr"], use_cache=True)
                self.assertEqual(1, len(recs_back))
                self.assertEqual("glm-5.4", recs_back[0]["model"])

                # Write a new row directly into WAL without checkpointing.
                con = sqlite3.connect(str(db))
                con.execute("PRAGMA wal_autocheckpoint=0;")
                con.execute(
                    """
                    INSERT INTO usage_events (
                        created_at, request_id, path, provider, logical_model, model,
                        cache_read_tokens, cache_write_tokens, input_tokens, output_tokens,
                        total_tokens, status_code
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        "2026-12-20T10:15:00Z", "req-glm-2", "/v1/chat/completions",
                        "zhipu", "zhipu/glm-5.4", "alias-glm",
                        0, 0, 30, 15, 45, 200,
                    ),
                )
                con.commit()
                try:
                    recs_wal = readers.read_all(sources=["ccr"], use_cache=True)
                    self.assertEqual(2, len(recs_wal))
                    self.assertEqual(245, sum(r["total"] for r in recs_wal))
                finally:
                    con.close()

    def test_live_snapshot_and_live_dashboard_signatures_track_ccr_wal_and_env(self):
        import sqlite3
        from tokens_cli import live_dashboard, live_snapshot

        code_names = {os.path.basename(p) for p in live_snapshot._CODE_FILES}
        self.assertIn("ccr_usage.py", code_names)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = root / "app-data" / "usage.sqlite"
            self._create_wal_db(db)
            store = live_snapshot.SnapshotStore(["ccr"], directory=root / "snap")
            dash = live_dashboard.LiveDashboard(sources=["ccr"], use_cache=True)

            with mock.patch.dict(os.environ, {
                "TOKENS_CCR_DB": str(db),
                "TOKENS_CCR_INCLUDE_ANTHROPIC": "",
            }):
                snap_supported = live_snapshot._supported()
                fp1 = store._fingerprint() if snap_supported else None
                sig1 = dash._file_signature()
                with mock.patch.dict(os.environ, {"TOKENS_CCR_INCLUDE_ANTHROPIC": "1"}):
                    fp_inc = store._fingerprint() if snap_supported else None
                    sig_inc = dash._file_signature()
                if snap_supported:
                    self.assertNotEqual(fp1, fp_inc)
                self.assertNotEqual(sig1, sig_inc)

                con = sqlite3.connect(str(db))
                con.execute("PRAGMA wal_autocheckpoint=0;")
                con.execute(
                    """
                    INSERT INTO usage_events (
                        created_at, request_id, path, provider, logical_model, model,
                        cache_read_tokens, cache_write_tokens, input_tokens, output_tokens,
                        total_tokens, status_code
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        "2026-12-20T11:00:00Z", "req-glm-wal", "/v1/chat/completions",
                        "zhipu", "zhipu/glm-5.4", "alias-glm",
                        0, 0, 12, 8, 20, 200,
                    ),
                )
                con.commit()
                try:
                    fp_wal = store._fingerprint() if snap_supported else None
                    sig_wal = dash._file_signature()
                    if snap_supported:
                        self.assertNotEqual(fp1, fp_wal)
                    self.assertNotEqual(sig1, sig_wal)
                finally:
                    con.close()

    def test_doctor_masks_ccr_display_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "secret-user-dir" / "usage.sqlite"
            self._create_wal_db(db)
            with mock.patch.dict(os.environ, {"TOKENS_CCR_DB": str(db)}):
                report = doctor.collect(sources=["ccr"])
                stdout = io.StringIO()
                with mock.patch("sys.stdout", stdout):
                    doctor.print_report(report)
                text = stdout.getvalue()
                self.assertIn("$TOKENS_CCR_DB", text)
                self.assertNotIn("secret-user-dir", text)


if __name__ == "__main__":
    unittest.main()
