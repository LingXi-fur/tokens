"""Cross-platform default paths and official log-location env overrides.

Every platform is simulated with ``posixpath``/``ntpath`` and a fake home; no
real log directory is read.  These tests pin the pure resolvers and the Codex
archive-only discovery rule.
"""
from tests import _hermetic  # noqa: F401

import io
import ntpath
import os
from contextlib import ExitStack
import posixpath
import sys
import tempfile
import unittest
from unittest import mock

from tokens_cli import antigravity_usage, config, doctor, live_snapshot, readers, sources


class _PathCase(unittest.TestCase):
    def resolve(self, func, pathmod, home, env=None, platform=None):
        with ExitStack() as stack:
            if platform is not None:
                stack.enter_context(mock.patch.object(sys, "platform", platform))
            stack.enter_context(mock.patch.object(config.os, "path", pathmod))
            if env is None:
                stack.enter_context(mock.patch.dict(os.environ, {}, clear=True))
                stack.enter_context(
                    mock.patch.object(pathmod, "expanduser", return_value=home))
                return func()
            return func(env=env, home=home)


class ResolverTests(_PathCase):
    def test_defaults_on_three_platforms(self):
        cases = (
            ("darwin", posixpath, "/mac-home/tester",
             "/mac-home/tester/.claude/projects",
             "/mac-home/tester/.codex/sessions",
             "/mac-home/tester/.codex/archived_sessions",
             "/mac-home/tester/.gemini/tmp",
             "/mac-home/tester/.local/share/opencode/opencode.db"),
            ("linux", posixpath, "/home/tester",
             "/home/tester/.claude/projects",
             "/home/tester/.codex/sessions",
             "/home/tester/.codex/archived_sessions",
             "/home/tester/.gemini/tmp",
             "/home/tester/.local/share/opencode/opencode.db"),
            ("win32", ntpath, "C:\\Users\\tester",
             "C:\\Users\\tester\\.claude\\projects",
             "C:\\Users\\tester\\.codex\\sessions",
             "C:\\Users\\tester\\.codex\\archived_sessions",
             "C:\\Users\\tester\\.gemini\\tmp",
             "C:\\Users\\tester\\.local\\share\\opencode\\opencode.db"),
        )
        for platform, pathmod, home, claude, sessions, archived, gemini, opencode in cases:
            with self.subTest(platform=platform, home=home):
                self.assertEqual(claude, self.resolve(
                    config.resolve_claude_projects, pathmod, home, platform=platform))
                self.assertEqual(sessions, self.resolve(
                    config.resolve_codex_sessions, pathmod, home, platform=platform))
                self.assertEqual(archived, self.resolve(
                    config.resolve_codex_archived_sessions, pathmod, home, platform=platform))
                self.assertEqual(gemini, self.resolve(
                    config.resolve_gemini_tmp, pathmod, home, platform=platform))
                self.assertEqual(opencode, self.resolve(
                    config.resolve_opencode_db, pathmod, home, platform=platform))

    def test_official_environment_variables(self):
        env = {
            "CLAUDE_CONFIG_DIR": "/custom/claude",
            "CODEX_HOME": "/custom/codex",
            "GEMINI_CLI_HOME": "/custom/gemini-home",
        }
        self.assertEqual(
            "/custom/claude/projects",
            self.resolve(config.resolve_claude_projects, posixpath, "/home/u", env))
        self.assertEqual(
            "/custom/codex/sessions",
            self.resolve(config.resolve_codex_sessions, posixpath, "/home/u", env))
        self.assertEqual(
            "/custom/codex/archived_sessions",
            self.resolve(config.resolve_codex_archived_sessions, posixpath, "/home/u", env))
        # GEMINI_CLI_HOME is a home-like directory; .gemini/tmp is retained.
        self.assertEqual(
            "/custom/gemini-home/.gemini/tmp",
            self.resolve(config.resolve_gemini_tmp, posixpath, "/home/u", env))

    def test_empty_values_fall_back_to_defaults(self):
        env = {"CLAUDE_CONFIG_DIR": "", "CODEX_HOME": "",
               "GEMINI_CLI_HOME": "", "OPENCODE_DB": "", "XDG_DATA_HOME": ""}
        self.assertEqual(
            "/home/u/.claude/projects",
            self.resolve(config.resolve_claude_projects, posixpath, "/home/u", env))
        self.assertEqual(
            "/home/u/.codex/sessions",
            self.resolve(config.resolve_codex_sessions, posixpath, "/home/u", env))
        self.assertEqual(
            "/home/u/.codex/archived_sessions",
            self.resolve(config.resolve_codex_archived_sessions, posixpath, "/home/u", env))
        self.assertEqual(
            "/home/u/.gemini/tmp",
            self.resolve(config.resolve_gemini_tmp, posixpath, "/home/u", env))
        self.assertEqual(
            "/home/u/.local/share/opencode/opencode.db",
            self.resolve(config.resolve_opencode_db, posixpath, "/home/u", env))

    def test_missing_and_relative_env_paths_do_not_error_or_scan_defaults(self):
        with tempfile.TemporaryDirectory() as tmp:
            # Populate a fake default home to ensure env overrides never fall
            # back to scanning default directories when their target is absent.
            default_home = os.path.join(tmp, "default-home")
            os.makedirs(os.path.join(default_home, ".claude", "projects"))
            os.makedirs(os.path.join(default_home, ".codex", "sessions"))
            os.makedirs(os.path.join(default_home, ".gemini", "tmp"))
            opencode_dir = os.path.join(default_home, ".local", "share", "opencode")
            os.makedirs(opencode_dir)
            with open(os.path.join(opencode_dir, "opencode.db"), "wb") as fh:
                fh.write(b"")

            for label, env in (
                ("missing", {
                    "CLAUDE_CONFIG_DIR": os.path.join(tmp, "no-claude"),
                    "CODEX_HOME": os.path.join(tmp, "no-codex"),
                    "GEMINI_CLI_HOME": os.path.join(tmp, "no-gemini"),
                    "OPENCODE_DB": os.path.join(tmp, "no-opencode.db"),
                }),
                ("relative", {
                    "CLAUDE_CONFIG_DIR": "rel-missing-claude",
                    "CODEX_HOME": "rel-missing-codex",
                    "GEMINI_CLI_HOME": "rel-missing-gemini",
                    "OPENCODE_DB": "rel-missing-opencode.db",
                }),
            ):
                with self.subTest(case=label):
                    claude = config.resolve_claude_projects(env=env, home=default_home)
                    codex = config.resolve_codex_sessions(env=env, home=default_home)
                    archived = config.resolve_codex_archived_sessions(env=env, home=default_home)
                    gemini = config.resolve_gemini_tmp(env=env, home=default_home)
                    opencode = config.resolve_opencode_db(env=env, home=default_home)
                    with mock.patch.multiple(
                        config,
                        CLAUDE_PROJECTS=claude,
                        CODEX_SESSIONS=codex,
                        CODEX_ARCHIVED_SESSIONS=archived,
                        GEMINI_TMP=gemini,
                        OPENCODE_DB=opencode,
                    ), mock.patch.dict(
                        os.environ, {
                            "TOKENS_ANTIGRAVITY_DIR": os.path.join(tmp, "no-ag"),
                            "TOKENS_CLINE_DIR": os.path.join(tmp, "no-cline"),
                            "PI_CODING_AGENT_DIR": os.path.join(tmp, "no-pi"),
                            "TOKENS_QWEN_DIR": os.path.join(tmp, "no-qwen"),
                            "QWEN_HOME": os.path.join(tmp, "no-qwen"),
                            "TOKENS_CCR_DB": os.path.join(tmp, "no-ccr", "usage.sqlite"),
                        }
                    ):
                        detected, skipped = sources.detect()
                        self.assertEqual([], detected)
                        self.assertEqual(
                            {"claude", "gemini", "codex", "opencode", "antigravity", "cline", "pi", "qwen", "ccr"},
                            {row["name"] for row in skipped},
                        )
                        self.assertEqual([], readers.claude_files())
                        self.assertEqual([], readers.codex_files())
                        self.assertEqual([], readers.gemini_files())
                        self.assertEqual([], readers.opencode_files())
                        report = doctor.collect(["claude", "codex", "gemini", "opencode"])
                        self.assertTrue(all(not row["exists"] for row in report["sources"]))
                        self.assertTrue(all(row["files"] == 0 for row in report["sources"]))

    def test_xdg_and_opencode_db_rules(self):
        home = "/home/u"
        with mock.patch.object(config.os, "path", posixpath):
            self.assertEqual(
                "/xdg/opencode/opencode.db",
                config.resolve_opencode_db(
                    env={"XDG_DATA_HOME": "/xdg"}, home=home))
            self.assertEqual(
                "/xdg/opencode/custom.db",
                config.resolve_opencode_db(
                    env={"XDG_DATA_HOME": "/xdg", "OPENCODE_DB": "custom.db"},
                    home=home))
            self.assertEqual(
                "/absolute/custom.db",
                config.resolve_opencode_db(
                    env={"OPENCODE_DB": "/absolute/custom.db"}, home=home))
            # :memory: is explicitly not a file location.
            self.assertEqual(
                "/home/u/.local/share/opencode/opencode.db",
                config.resolve_opencode_db(
                    env={"OPENCODE_DB": ":memory:"}, home=home))

    def test_windows_drive_absolute_is_not_joined(self):
        with mock.patch.object(config.os, "path", ntpath):
            self.assertEqual(
                "D:\\data\\opencode.db",
                config.resolve_opencode_db(
                    env={"OPENCODE_DB": "D:\\data\\opencode.db"},
                    home="C:\\Users\\u"))
            # Lowercase drive letter, forward slashes, and UNC path.
            self.assertEqual(
                "d:\\data\\opencode.db",
                config.resolve_opencode_db(
                    env={"OPENCODE_DB": "d:/data/opencode.db"},
                    home="C:\\Users\\u"))
            self.assertEqual(
                "\\\\server\\share\\opencode.db",
                config.resolve_opencode_db(
                    env={"OPENCODE_DB": "\\\\server\\share\\opencode.db"},
                    home="C:\\Users\\u"))

            # Python 3.13+ returns False for ntpath.isabs("/xxx") and ntpath.isabs("\\xxx").
            # Simulate Python 3.13 behavior explicitly so drive-less rooted paths never
            # get grafted onto data_root's drive letter with mixed slashes.
            def py313_isabs(p):
                drive, rest = ntpath.splitdrive(p)
                return bool(drive) and rest.startswith(("/", "\\"))

            with mock.patch.object(ntpath, "isabs", side_effect=py313_isabs):
                for raw in ("/xxx/opencode.db", "\\xxx\\opencode.db"):
                    resolved = config.resolve_opencode_db(
                        env={"OPENCODE_DB": raw},
                        home="C:\\Users\\u",
                    )
                    self.assertEqual("\\xxx\\opencode.db", resolved)
                    self.assertNotIn("/", resolved)
                # Relative filename still joins under data_root\opencode.
                self.assertEqual(
                    "C:\\Users\\u\\.local\\share\\opencode\\custom.db",
                    config.resolve_opencode_db(
                        env={"OPENCODE_DB": "custom.db"},
                        home="C:\\Users\\u",
                    ),
                )

    def test_module_constants_match_resolvers(self):
        # Names and types are part of the public contract used by
        # mock.patch.object(config, ...) across the suite.
        self.assertEqual(config.CLAUDE_PROJECTS,
                         config.resolve_claude_projects(home=config.HOME))
        self.assertEqual(config.CODEX_SESSIONS,
                         config.resolve_codex_sessions(home=config.HOME))
        self.assertEqual(config.CODEX_ARCHIVED_SESSIONS,
                         config.resolve_codex_archived_sessions(home=config.HOME))
        self.assertEqual(config.GEMINI_TMP,
                         config.resolve_gemini_tmp(home=config.HOME))
        self.assertEqual(config.OPENCODE_DB,
                         config.resolve_opencode_db(home=config.HOME))
        self.assertIsInstance(config.CLAUDE_PROJECTS, str)


class CodexArchiveDiscoveryTests(unittest.TestCase):
    def _isolate_other_sources(self, tmp):
        missing = os.path.join(tmp, "missing-source")
        stack = ExitStack()
        stack.enter_context(mock.patch.multiple(
            config,
            CLAUDE_PROJECTS=missing,
            GEMINI_TMP=missing,
            OPENCODE_DB=missing,
        ))
        stack.enter_context(mock.patch.dict(
            os.environ, {"TOKENS_ANTIGRAVITY_DIR": missing}))
        return stack

    def test_archive_only_is_detected_by_sources_and_doctor(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = os.path.join(tmp, "missing-sessions")
            archived = os.path.join(tmp, "archived_sessions")
            os.makedirs(archived)
            rollout = os.path.join(archived, "rollout-archived.jsonl")
            with open(rollout, "w", encoding="utf-8") as fh:
                fh.write("{}\n")
            with mock.patch.object(config, "CODEX_SESSIONS", missing), \
                    mock.patch.object(config, "CODEX_ARCHIVED_SESSIONS", archived), \
                    self._isolate_other_sources(tmp):
                detected, skipped = sources.detect()
                names = [source.name for source in detected]
                self.assertIn("codex", names)
                self.assertNotIn("codex", [row["name"] for row in skipped])

                report = doctor.collect(["codex"])
                row = report["sources"][0]
                self.assertTrue(row["exists"])
                self.assertEqual(archived, row["root"])
                self.assertIn(archived, row["roots"])
                self.assertEqual(1, row["files"])
                self.assertEqual(1, row["readable"])
                discovery = {item["source"]: item
                             for item in report["discovery"]}
                self.assertTrue(discovery["codex"]["exists"])
                self.assertTrue(discovery["codex"]["readable"])
                self.assertEqual(archived, discovery["codex"]["root"])
                self.assertEqual(1, discovery["codex"]["files"])

                out = io.StringIO()
                with mock.patch("sys.stdout", out):
                    doctor.print_report(report)
                self.assertIn(archived, out.getvalue())

    def test_unreadable_archive_is_reported_unreadable(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = os.path.join(tmp, "missing-sessions")
            archived = os.path.join(tmp, "archived_sessions")
            os.makedirs(archived)
            with mock.patch.object(config, "CODEX_SESSIONS", missing), \
                    mock.patch.object(config, "CODEX_ARCHIVED_SESSIONS", archived), \
                    mock.patch.object(sources.os, "access", return_value=False), \
                    self._isolate_other_sources(tmp):
                detected, skipped = sources.detect()
            self.assertNotIn("codex", [source.name for source in detected])
            self.assertIn("codex", [row["name"] for row in skipped])


class AntigravityPathsAndRootsTests(unittest.TestCase):
    def test_windows_default_paths_have_no_mixed_slashes(self):
        with mock.patch.object(antigravity_usage.os, "path", ntpath), \
                mock.patch.object(ntpath, "expanduser", return_value="C:\\Users\\tester"), \
                mock.patch.dict(os.environ, {}, clear=True):
            roots = antigravity_usage.resolve_roots()
        self.assertEqual(
            (
                "C:\\Users\\tester\\.gemini\\antigravity\\conversations",
                "C:\\Users\\tester\\.gemini\\antigravity-cli\\conversations",
            ),
            roots,
        )
        for root in roots:
            self.assertNotIn("/", root)

    def test_windows_drive_case_slashes_unc_and_driveless_roots(self):
        with mock.patch.object(antigravity_usage.os, "path", ntpath), \
                mock.patch.object(antigravity_usage.os, "sep", "\\"):
            # Lowercase drive + forward-slash home -> pure backslashes.
            roots_lower = antigravity_usage.resolve_roots(env={}, home="c:/Users/tester")
            self.assertEqual(
                (
                    "c:\\Users\\tester\\.gemini\\antigravity\\conversations",
                    "c:\\Users\\tester\\.gemini\\antigravity-cli\\conversations",
                ),
                roots_lower,
            )
            for root in roots_lower:
                self.assertNotIn("/", root)

            # UNC home & UNC override -> pure UNC backslashes.
            roots_unc = antigravity_usage.resolve_roots(
                env={}, home="\\\\server\\share\\tester"
            )
            self.assertEqual(
                (
                    "\\\\server\\share\\tester\\.gemini\\antigravity\\conversations",
                    "\\\\server\\share\\tester\\.gemini\\antigravity-cli\\conversations",
                ),
                roots_unc,
            )
            self.assertEqual(
                ("\\\\server\\share\\custom-agy",),
                antigravity_usage.resolve_roots(
                    env={"TOKENS_ANTIGRAVITY_DIR": "//server/share/custom-agy"},
                    home="C:\\Users\\tester",
                ),
            )

            # Drive-less /xxx path on Windows -> normalized without mixed slashes.
            roots_driveless = antigravity_usage.resolve_roots(
                env={"TOKENS_ANTIGRAVITY_DIR": "/xxx/agy"},
                home="C:\\Users\\tester",
            )
            self.assertEqual(("\\xxx\\agy",), roots_driveless)
            self.assertNotIn("/", roots_driveless[0])

            # Drive-letter case and slash differences deduplicate in _get_roots().
            with mock.patch.object(
                antigravity_usage, "ROOT", "C:\\Users\\tester\\.gemini\\antigravity\\conversations"
            ), mock.patch.object(
                antigravity_usage, "CLI_ROOT", "c:/Users/tester/.gemini/antigravity/conversations/"
            ), mock.patch.dict(os.environ, {"TOKENS_ANTIGRAVITY_DIR": ""}):
                self.assertEqual(1, len(antigravity_usage._get_roots()))

            # Drive-letter case insensitivity in _is_ignored_evidence().
            self.assertTrue(
                antigravity_usage._is_ignored_evidence(
                    "c:\\Users\\tester\\.gemini\\brain\\note.md",
                    ("C:\\Users\\tester\\.gemini",),
                )
            )

    def test_posix_defaults_and_override_rules(self):
        with mock.patch.object(antigravity_usage.os, "path", posixpath):
            self.assertEqual(
                (
                    "/synthetic/home/.gemini/antigravity/conversations",
                    "/synthetic/home/.gemini/antigravity-cli/conversations",
                ),
                antigravity_usage.resolve_roots(env={}, home="/synthetic/home"),
            )
            self.assertEqual(
                (
                    "/synthetic/home/.gemini/antigravity/conversations",
                    "/synthetic/home/.gemini/antigravity-cli/conversations",
                ),
                antigravity_usage.resolve_roots(
                    env={"TOKENS_ANTIGRAVITY_DIR": ""}, home="/synthetic/home"
                ),
            )
            self.assertEqual(
                ("/synthetic/custom-agy",),
                antigravity_usage.resolve_roots(
                    env={"TOKENS_ANTIGRAVITY_DIR": "/synthetic/custom-agy"},
                    home="/synthetic/home",
                ),
            )

    def test_four_root_scenarios_for_discover_detect_doctor_and_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = os.path.join(tmp, "missing-source")
            app_dir = os.path.join(tmp, "antigravity", "conversations")
            cli_dir = os.path.join(tmp, "antigravity-cli", "conversations")
            custom_dir = os.path.join(tmp, "custom-ag")
            os.makedirs(custom_dir)
            custom_db = os.path.join(custom_dir, "custom.db")
            with open(custom_db, "wb") as fh:
                fh.write(b"")

            base_patches = ExitStack()
            base_patches.enter_context(mock.patch.multiple(
                config,
                CLAUDE_PROJECTS=missing,
                GEMINI_TMP=missing,
                CODEX_SESSIONS=missing,
                CODEX_ARCHIVED_SESSIONS=missing,
                OPENCODE_DB=missing,
            ))
            base_patches.enter_context(mock.patch.object(antigravity_usage, "ROOT", app_dir))
            base_patches.enter_context(mock.patch.object(antigravity_usage, "CLI_ROOT", cli_dir))

            # Hold the code version constant while varying source roots.
            # The live store's descriptor-based digest is POSIX-only.
            if not live_snapshot._supported():
                base_patches.enter_context(mock.patch.object(
                    live_snapshot, "_code_digest", return_value="a" * 64))
            with base_patches:
                # Scenario 1: only antigravity-cli/conversations/*.db exists.
                os.makedirs(cli_dir)
                cli_db = os.path.join(cli_dir, "cli-one.db")
                with open(cli_db, "wb") as fh:
                    fh.write(b"")
                with mock.patch.dict(os.environ, {"TOKENS_ANTIGRAVITY_DIR": ""}):
                    self.assertEqual([cli_db], antigravity_usage.discover())
                    detected, skipped = sources.detect()
                    self.assertEqual(["antigravity"], [s.name for s in detected])
                    self.assertNotIn("antigravity", [r["name"] for r in skipped])
                    report = doctor.collect(["antigravity"])
                    row = report["sources"][0]
                    self.assertTrue(row["exists"])
                    self.assertEqual(cli_dir, row["root"])
                    self.assertEqual([app_dir, cli_dir], row["roots"])
                    self.assertEqual(1, row["files"])

                # Scenario 2: both app and cli exist.
                os.makedirs(app_dir)
                app_db = os.path.join(app_dir, "app-one.db")
                with open(app_db, "wb") as fh:
                    fh.write(b"")
                with mock.patch.dict(os.environ, {"TOKENS_ANTIGRAVITY_DIR": ""}):
                    self.assertEqual([app_db, cli_db], antigravity_usage.discover())
                    detected, _ = sources.detect()
                    self.assertEqual(["antigravity"], [s.name for s in detected])
                    fp_defaults = live_snapshot.SnapshotStore(
                        ["antigravity"], directory=os.path.join(tmp, "snap")
                    )._fingerprint()

                # Scenario 3: only app exists.
                os.remove(cli_db)
                os.rmdir(cli_dir)
                with mock.patch.dict(os.environ, {"TOKENS_ANTIGRAVITY_DIR": ""}):
                    self.assertEqual([app_db], antigravity_usage.discover())
                    detected, _ = sources.detect()
                    self.assertEqual(["antigravity"], [s.name for s in detected])

                # Scenario 4: TOKENS_ANTIGRAVITY_DIR set -> scans ONLY custom_dir and changes fingerprint.
                with mock.patch.dict(os.environ, {"TOKENS_ANTIGRAVITY_DIR": custom_dir}):
                    self.assertEqual([custom_db], antigravity_usage.discover())
                    detected, _ = sources.detect()
                    self.assertEqual(["antigravity"], [s.name for s in detected])
                    fp_custom = live_snapshot.SnapshotStore(
                        ["antigravity"], directory=os.path.join(tmp, "snap")
                    )._fingerprint()
                self.assertNotEqual(fp_defaults, fp_custom)


class ClineForksPathsAndRootsTests(unittest.TestCase):
    EDITORS = ("Code", "Code - Insiders", "Cursor", "Windsurf", "VSCodium")
    EXT_IDS = ("saoudrizwan.claude-dev", "rooveterinaryinc.roo-cline", "kilocode.kilo-code")

    def test_all_editors_and_extensions_across_platforms(self):
        darwin = config.resolve_cline_dirs(env={}, home="/mac-home/tester", platform="darwin")
        self.assertEqual(
            tuple(
                f"/mac-home/tester/Library/Application Support/{editor}/User/globalStorage/{ext}/tasks"
                for editor in self.EDITORS
                for ext in self.EXT_IDS
            ),
            darwin,
        )

        linux_default = config.resolve_cline_dirs(env={}, home="/home/tester", platform="linux")
        self.assertEqual(
            tuple(
                f"/home/tester/.config/{editor}/User/globalStorage/{ext}/tasks"
                for editor in self.EDITORS
                for ext in self.EXT_IDS
            ),
            linux_default,
        )

        linux_xdg = config.resolve_cline_dirs(
            env={"XDG_CONFIG_HOME": "/xdg-cfg"}, home="/home/tester", platform="linux"
        )
        self.assertEqual(
            tuple(
                f"/xdg-cfg/{editor}/User/globalStorage/{ext}/tasks"
                for editor in self.EDITORS
                for ext in self.EXT_IDS
            ),
            linux_xdg,
        )

        win_default = config.resolve_cline_dirs(env={}, home=r"C:\Users\tester", platform="win32")
        self.assertEqual(
            tuple(
                rf"C:\Users\tester\AppData\Roaming\{editor}\User\globalStorage\{ext}\tasks"
                for editor in self.EDITORS
                for ext in self.EXT_IDS
            ),
            win_default,
        )
        for path in win_default:
            self.assertNotIn("/", path)

        win_appdata = config.resolve_cline_dirs(
            env={"APPDATA": "D:/Roaming"}, home=r"C:\Users\tester", platform="win32"
        )
        self.assertEqual(
            tuple(
                rf"D:\Roaming\{editor}\User\globalStorage\{ext}\tasks"
                for editor in self.EDITORS
                for ext in self.EXT_IDS
            ),
            win_appdata,
        )
        for path in win_appdata:
            self.assertNotIn("/", path)

    def test_override_and_case_folding_rules(self):
        self.assertEqual(
            (r"D:\custom\kilo", r"D:\custom\cursor"),
            config.resolve_cline_dirs(
                env={"TOKENS_CLINE_DIR": r"D:\custom\kilo;d:/custom/kilo/;D:\custom\cursor"},
                home=r"C:\Users\tester",
                platform="win32",
            ),
        )
        self.assertEqual(
            ("/custom/Cursor", "/custom/Windsurf"),
            config.resolve_cline_dirs(
                env={"TOKENS_CLINE_DIR": "/custom/Cursor:/custom/cursor/:/custom/Windsurf"},
                home="/mac-home/tester",
                platform="darwin",
            ),
        )
        self.assertEqual(
            ("/custom/Cursor", "/custom/cursor"),
            config.resolve_cline_dirs(
                env={"TOKENS_CLINE_DIR": "/custom/Cursor:/custom/cursor/"},
                home="/home/tester",
                platform="linux",
            ),
        )


class StartupBenchScriptTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import importlib.util
        from pathlib import Path

        cls.root = Path(__file__).resolve().parents[1]
        cls.script = cls.root / "scripts" / "bench_startup.py"
        spec = importlib.util.spec_from_file_location("bench_startup_mod", cls.script)
        cls.mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.mod)

    def _run_cli(self, *args, env_extra=None):
        import subprocess

        env = os.environ.copy()
        if env_extra:
            env.update(env_extra)
        return subprocess.run(
            [sys.executable, str(self.script), *args],
            cwd=str(self.root),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            timeout=60,
            check=False,
        )

    def test_runs_one_json_and_zero_host_path_leakage(self):
        import json
        import re

        canary_user = "canary_startup_user_991"
        canary_home = f"/canary_root_991/{canary_user}"
        proc = self._run_cli(
            "--commands", "version",
            "--runs", "1",
            "--top-imports", "3",
            "--json",
            env_extra={
                "HOME": canary_home,
                "USER": canary_user,
                "LOGNAME": canary_user,
            },
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        self.assertEqual(proc.stderr, "")
        payload = json.loads(proc.stdout, parse_constant=lambda c: (_ for _ in ()).throw(ValueError(c)))
        self.assertEqual(payload["schema_version"], 1)
        self.assertEqual(payload["runs"], 1)
        self.assertEqual(payload["top_imports_limit"], 3)
        self.assertTrue(payload["budget"]["passed"])
        self.assertEqual(len(payload["commands"]), 1)

        entry = payload["commands"][0]
        self.assertEqual(entry["name"], "version")
        self.assertEqual(entry["args"], ["--version"])
        self.assertEqual(entry["exit_code"], 0)
        self.assertEqual(len(entry["runs_ms"]), 1)
        self.assertGreaterEqual(entry["median_ms"], 0.0)
        self.assertLessEqual(entry["min_ms"], entry["median_ms"])
        self.assertLessEqual(entry["median_ms"], entry["max_ms"])
        self.assertGreater(entry["modules_count"], 0)
        self.assertLessEqual(len(entry["top_imports"]), 3)
        if sys.platform == "win32":
            self.assertIsNone(entry["peak_rss_mb"])
        else:
            self.assertIsInstance(entry["peak_rss_mb"], (int, float))
            self.assertGreater(entry["peak_rss_mb"], 0.0)

        raw = proc.stdout + proc.stderr
        for forbidden in (
            str(self.root),
            os.path.expanduser("~"),
            sys.executable,
            canary_home,
            canary_user,
            "tokens-startup-bench-",
        ):
            if forbidden:
                self.assertNotIn(forbidden, raw)
        real_user = os.environ.get("USER") or os.environ.get("LOGNAME") or ""
        if real_user:
            self.assertIsNone(
                re.search(rf"[/\\]{re.escape(real_user)}(?:[/\\]|$)", raw)
            )

    def test_budget_exceeded_exits_one(self):
        import json

        flags = ["--budget-ms", "0", "--budget-modules", "0"]
        if sys.platform != "win32":
            flags.extend(["--budget-rss-mb", "0"])
        proc = self._run_cli("--commands", "version", "--runs", "1", "--json", *flags)
        self.assertEqual(proc.returncode, 1)
        payload = json.loads(proc.stdout)
        self.assertFalse(payload["budget"]["passed"])
        metrics = {item["metric"] for item in payload["budget"]["violations"]}
        self.assertIn("median_ms", metrics)
        self.assertIn("modules_count", metrics)
        if sys.platform != "win32":
            self.assertIn("peak_rss_mb", metrics)
        self.assertIn("budget exceeded:", proc.stderr)

    def test_invalid_and_duplicate_args_exit_two(self):
        bad_cases = (
            ("--runs", "0"),
            ("--runs", "21"),
            ("--runs", "-0"),
            ("--runs", "1.5"),
            ("--runs", "1", "--runs", "2"),
            ("--json", "--json"),
            ("--markdown", "--markdown"),
            ("--json", "--markdown"),
            ("--markdown", "--json"),
            ("--commands", ""),
            ("--commands", "nonexistent"),
            ("--commands", "version,version"),
            ("--top-imports", "-1"),
            ("--top-imports", "51"),
            ("--budget-ms", "-1"),
            ("--budget-ms", "-0"),
            ("--budget-ms", "-0.0"),
            ("--budget-ms", "nan"),
            ("--budget-ms", "inf"),
            ("--budget-ms=-inf",),
            ("--budget-ms", "10", "--budget-ms", "20"),
            ("--budget-modules", "-0"),
            ("--budget-modules", "-1"),
            ("--budget-modules", "1.5"),
            ("--budget-modules", "nan"),
            ("--budget-modules", "inf"),
            ("--budget-rss-mb", "-0.0"),
            ("--budget-rss-mb", "-1"),
            ("--budget-rss-mb", "nan"),
            ("--budget-rss-mb", "inf"),
        )
        for args in bad_cases:
            with self.subTest(args=args):
                proc = self._run_cli(*args)
                self.assertEqual(proc.returncode, 2, msg=(args, proc.stdout, proc.stderr))

    def test_rss_unit_conversion_and_windows_fallback(self):
        self.assertEqual(self.mod.ru_maxrss_to_mb(1048576, platform="darwin"), 1.0)
        self.assertEqual(self.mod.ru_maxrss_to_mb(2621440, platform="darwin"), 2.5)
        self.assertEqual(self.mod.ru_maxrss_to_mb(1024, platform="linux"), 1.0)
        self.assertEqual(self.mod.ru_maxrss_to_mb(2048, platform="linux"), 2.0)
        self.assertIsNone(self.mod.ru_maxrss_to_mb(1024, platform="win32"))
        self.assertIsNone(self.mod.ru_maxrss_to_mb(None, platform="linux"))
        self.assertIsNone(self.mod.ru_maxrss_to_mb(-1, platform="darwin"))
        self.assertIsNone(self.mod.ru_maxrss_to_mb(float("nan"), platform="linux"))
        self.assertIsNone(self.mod.ru_maxrss_to_mb(float("inf"), platform="linux"))
        self.assertIsNone(self.mod.ru_maxrss_to_mb(True, platform="linux"))

        with mock.patch.object(self.mod, "resource", None):
            self.assertIsNone(self.mod._peak_rss_mb_from_probe("1048576"))

        stderr = "\n".join([
            "import time: self [us] | cumulative | imported package",
            "import time:        100 |       1200 |   alpha.mod",
            "import time:        500 |       3500 | beta.mod",
            "import time:        200 |       9000 | /abs/path/leak.py",
            "__TOKENS_STARTUP_PROBE_END__",
            "import time:        999 |      99999 | resource",
        ])
        parsed = self.mod.parse_importtime(stderr, limit=5)
        self.assertEqual(
            parsed,
            [
                {"module": "beta.mod", "cumulative_ms": 3.5, "self_ms": 0.5},
                {"module": "alpha.mod", "cumulative_ms": 1.2, "self_ms": 0.1},
            ],
        )

    def test_extra_presets_preserve_default_commands(self):
        import json

        self.assertEqual(
            self.mod.DEFAULT_COMMANDS,
            ("version", "help", "budget_status_demo", "watch_demo_once_oneline"),
        )
        self.assertEqual(self.mod.COMMAND_PRESETS["compare_help"], ("compare", "--help"))
        self.assertEqual(
            self.mod.COMMAND_PRESETS["setup_status_json"],
            ("setup", "status", "--json"),
        )
        self.assertNotIn("compare_help", self.mod.DEFAULT_COMMANDS)
        self.assertNotIn("setup_status_json", self.mod.DEFAULT_COMMANDS)

        proc = self._run_cli(
            "--commands", "compare_help,setup_status_json",
            "--runs", "1",
            "--top-imports", "0",
            "--json",
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertEqual(
            [item["name"] for item in payload["commands"]],
            ["compare_help", "setup_status_json"],
        )
        self.assertEqual(payload["commands"][0]["args"], ["compare", "--help"])
        self.assertEqual(payload["commands"][1]["args"], ["setup", "status", "--json"])

    def test_markdown_output_windows_na_and_budget_status(self):
        import re

        canary_user = "canary_md_user_402"
        canary_home = f"/canary_md_root_402/{canary_user}"
        proc = self._run_cli(
            "--commands", "compare_help",
            "--runs", "1",
            "--markdown",
            env_extra={
                "HOME": canary_home,
                "USER": canary_user,
                "LOGNAME": canary_user,
            },
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        self.assertEqual(proc.stderr, "")
        lines = proc.stdout.strip().splitlines()
        self.assertEqual(
            lines[0],
            "| Command | Median ms | Min-Max ms | Modules | Peak RSS MB | Budget Status |",
        )
        self.assertEqual(lines[1], "| --- | ---: | ---: | ---: | ---: | --- |")
        self.assertEqual(len(lines), 3)
        self.assertTrue(lines[2].startswith("| `compare_help` | "))
        self.assertTrue(lines[2].endswith(" | no budget |"))
        for forbidden in (str(self.root), os.path.expanduser("~"), canary_home, canary_user):
            if forbidden:
                self.assertNotIn(forbidden, proc.stdout)
        real_user = os.environ.get("USER") or os.environ.get("LOGNAME") or ""
        if real_user:
            self.assertIsNone(
                re.search(rf"[/\\]{re.escape(real_user)}(?:[/\\]|$)", proc.stdout)
            )

        # Budget-exceeded run still emits the Markdown table on stdout and exits 1.
        fail_proc = self._run_cli(
            "--commands", "version",
            "--runs", "1",
            "--budget-ms", "0",
            "--budget-modules", "0",
            "--markdown",
        )
        self.assertEqual(fail_proc.returncode, 1)
        self.assertIn("FAIL (median_ms, modules_count)", fail_proc.stdout)
        self.assertIn("budget exceeded:", fail_proc.stderr)

        # Simulated Windows peak_rss_mb=None renders as n/a with PASS/FAIL statuses.
        md = self.mod.format_markdown_report(
            [
                {
                    "name": "version",
                    "median_ms": 12.345,
                    "min_ms": 10.0,
                    "max_ms": 15.5,
                    "modules_count": 90,
                    "peak_rss_mb": None,
                },
                {
                    "name": "compare_help",
                    "median_ms": 50.0,
                    "min_ms": 48.0,
                    "max_ms": 52.0,
                    "modules_count": 250,
                    "peak_rss_mb": None,
                },
            ],
            [
                {
                    "command": "compare_help",
                    "metric": "modules_count",
                    "actual": 250,
                    "budget": 220,
                }
            ],
            has_budget=True,
        )
        md_lines = md.splitlines()
        self.assertEqual(
            md_lines[2],
            "| `version` | 12.345 | 10.000-15.500 | 90 | n/a | PASS |",
        )
        self.assertEqual(
            md_lines[3],
            "| `compare_help` | 50.000 | 48.000-52.000 | 250 | n/a | FAIL (modules_count) |",
        )

    def test_startup_budget_ci_example_security_and_flags(self):
        import re
        import shlex

        workflow = self.root / "examples" / "startup-budget-ci.yml"
        self.assertTrue(workflow.is_file())
        text = workflow.read_text(encoding="utf-8")

        self.assertNotIn("pull_request_target", text)
        self.assertNotIn("${{", text)
        self.assertNotIn("write-all", text)
        self.assertIsNone(re.search(r"permissions:\s*write\b", text))
        self.assertIsNone(re.search(r"\b[a-z-]+:\s*write\b", text))
        self.assertRegex(text, r"(?m)^permissions:\s*\n\s+contents:\s*read\s*$")
        self.assertIn("runs-on: ubuntu-latest", text)
        self.assertIn("actions/checkout@v4", text)
        self.assertIn("persist-credentials: false", text)
        self.assertIn("actions/setup-python@v5", text)
        self.assertIn('>> "$GITHUB_STEP_SUMMARY"', text)
        self.assertIsNone(
            re.search(r"/(?:private/)?Users/|[A-Za-z]:\\Users\\", text)
        )

        # Extract the exact bench_startup.py invocation and verify every flag and preset.
        cmd_lines = [
            line.strip()
            for line in text.splitlines()
            if "python3 scripts/bench_startup.py " in line and not line.lstrip().startswith("#")
        ]
        self.assertEqual(len(cmd_lines), 1)
        cmd_part = cmd_lines[0].split(">>", 1)[0].strip()
        tokens = shlex.split(cmd_part)
        self.assertEqual(tokens[:2], ["python3", "scripts/bench_startup.py"])

        parser = self.mod._build_parser()
        parsed = parser.parse_args(tokens[2:])
        self.assertTrue(parsed.markdown)
        self.assertFalse(parsed.json)
        selected = self.mod._parse_commands_arg(parsed.commands)
        self.assertEqual(
            selected,
            [
                "version",
                "help",
                "budget_status_demo",
                "watch_demo_once_oneline",
                "compare_help",
                "setup_status_json",
                "budget_check_forecast_demo",
                "setup_doctor_json",
                "watch_compact_once",
            ],
        )
        for preset in selected:
            self.assertIn(preset, self.mod.COMMAND_PRESETS)
        self.assertIsNotNone(self.mod._parse_int_range(parsed.runs, "--runs", 1, 20))
        self.assertIsNotNone(self.mod._parse_budget_float(parsed.budget_ms, "--budget-ms"))
        self.assertIsNotNone(self.mod._parse_budget_int(parsed.budget_modules, "--budget-modules"))
        self.assertIsNotNone(self.mod._parse_budget_float(parsed.budget_rss_mb, "--budget-rss-mb"))

    def test_wave36_presets_isolated_exit_zero(self):
        import json

        expected = {
            "budget_check_forecast_demo": ("budget", "check", "--forecast", "--demo"),
            "setup_doctor_json": ("setup", "doctor", "--json"),
            "watch_compact_once": ("watch", "--demo", "--once", "--compact"),
        }
        for name, cmd_args in expected.items():
            self.assertEqual(self.mod.COMMAND_PRESETS[name], cmd_args)
            self.assertNotIn(name, self.mod.DEFAULT_COMMANDS)

        proc = self._run_cli(
            "--commands", "budget_check_forecast_demo,setup_doctor_json,watch_compact_once",
            "--runs", "1",
            "--top-imports", "0",
            "--json",
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        self.assertEqual(proc.stderr, "")
        payload = json.loads(proc.stdout)
        self.assertEqual([item["name"] for item in payload["commands"]], list(expected))
        for item in payload["commands"]:
            allowed = self.mod.PRESET_ALLOWED_EXIT_CODES.get(item["name"], (0,))
            self.assertIn(item["exit_code"], allowed)
            self.assertGreater(item["modules_count"], 0)

    def test_preset_allowed_exit_codes_contract(self):
        import io
        import json

        for rc in (0, 10, 11):
            with self.subTest(allowed_rc=rc):
                out, err = io.StringIO(), io.StringIO()
                with mock.patch.object(self.mod, "_run_timing_sample", return_value=(rc, 12.5)), \
                        mock.patch.object(self.mod, "_run_probe", return_value=(rc, 42, 18.0, [])), \
                        mock.patch("sys.stdout", out), \
                        mock.patch("sys.stderr", err):
                    code = self.mod.main([
                        "--commands", "budget_check_forecast_demo",
                        "--runs", "1", "--top-imports", "0", "--json",
                    ])
                self.assertEqual(code, 0, msg=err.getvalue())
                self.assertEqual(err.getvalue(), "")
                payload = json.loads(out.getvalue())
                self.assertEqual(payload["commands"][0]["exit_code"], rc)

        for bad_rc in (1, 2):
            with self.subTest(budget_bad_rc=bad_rc):
                out, err = io.StringIO(), io.StringIO()
                with mock.patch.object(self.mod, "_run_timing_sample", return_value=(bad_rc, 12.5)), \
                        mock.patch("sys.stdout", out), \
                        mock.patch("sys.stderr", err):
                    code = self.mod.main([
                        "--commands", "budget_check_forecast_demo",
                        "--runs", "1", "--top-imports", "0", "--json",
                    ])
                self.assertEqual(code, 1)
                self.assertIn(f"exited with code {bad_rc}", err.getvalue())

        for non_zero in (10, 11):
            with self.subTest(version_rejects=non_zero):
                out, err = io.StringIO(), io.StringIO()
                with mock.patch.object(self.mod, "_run_timing_sample", return_value=(non_zero, 12.5)), \
                        mock.patch("sys.stdout", out), \
                        mock.patch("sys.stderr", err):
                    code = self.mod.main([
                        "--commands", "version",
                        "--runs", "1", "--top-imports", "0", "--json",
                    ])
                self.assertEqual(code, 1)
                self.assertIn(f"exited with code {non_zero}", err.getvalue())

    def test_compare_against_baseline_unit_edge_cases(self):
        import copy
        import json

        current = [
            {"name": "cmd_ok", "median_ms": 100.0, "modules_count": 105, "peak_rss_mb": 34.0},
            {"name": "cmd_neg", "median_ms": 80.0, "modules_count": 96, "peak_rss_mb": 29.5},
            {"name": "cmd_zero", "median_ms": 50.0, "modules_count": 80, "peak_rss_mb": 20.0},
            {"name": "cmd_new", "median_ms": 40.0, "modules_count": 70, "peak_rss_mb": 18.0},
            {"name": "cmd_win_cur", "median_ms": 60.0, "modules_count": 90, "peak_rss_mb": None},
            {"name": "cmd_win_base", "median_ms": 60.0, "modules_count": 90, "peak_rss_mb": 25.0},
            {"name": "cmd_malformed", "median_ms": 75.0, "modules_count": 85, "peak_rss_mb": 22.0},
        ]
        baseline = {
            "commands": [
                {"name": "cmd_ok", "median_ms": 75.0, "modules_count": 100, "peak_rss_mb": 30.0},
                {"name": "cmd_neg", "median_ms": 90.0, "modules_count": 100, "peak_rss_mb": 30.0},
                {"name": "cmd_zero", "median_ms": 50.0, "modules_count": 80, "peak_rss_mb": 20.0},
                {"name": "cmd_win_cur", "median_ms": 60.0, "modules_count": 90, "peak_rss_mb": 25.0},
                {"name": "cmd_win_base", "median_ms": 60.0, "modules_count": 90, "peak_rss_mb": None},
                {
                    "name": "cmd_malformed",
                    "median_ms": float("nan"),
                    "modules_count": True,
                    "peak_rss_mb": "bad",
                },
                {"name": "ignored_bad_entry"},
                "not-a-dict",
            ]
        }
        cur_snap = copy.deepcopy(current)
        base_snap = copy.deepcopy(baseline)

        # Exact boundary (delta == max_delta) passes.
        res_pass = self.mod.compare_against_baseline(
            current,
            baseline,
            max_delta_ms=25.0,
            max_delta_modules=5,
            max_delta_rss_mb=4.0,
        )
        self.assertEqual(current, cur_snap)
        self.assertEqual(baseline["commands"][0], base_snap["commands"][0])
        self.assertTrue(res_pass["passed"])
        self.assertEqual(res_pass["regressions"], [])

        dumped = json.dumps(res_pass, allow_nan=False)
        self.assertNotIn("-0.0", dumped)

        by_cmd = {entry["command"]: entry for entry in res_pass["commands"]}
        self.assertEqual(by_cmd["cmd_ok"]["delta_ms"], 25.0)
        self.assertEqual(by_cmd["cmd_ok"]["delta_modules"], 5)
        self.assertEqual(by_cmd["cmd_ok"]["delta_rss_mb"], 4.0)
        self.assertFalse(by_cmd["cmd_ok"]["baseline_missing"])
        self.assertEqual(by_cmd["cmd_neg"]["delta_ms"], -10.0)
        self.assertEqual(by_cmd["cmd_neg"]["delta_modules"], -4)
        self.assertEqual(by_cmd["cmd_neg"]["delta_rss_mb"], -0.5)
        self.assertEqual(by_cmd["cmd_zero"]["delta_ms"], 0.0)
        self.assertTrue(by_cmd["cmd_new"]["baseline_missing"])
        self.assertIsNone(by_cmd["cmd_new"]["delta_ms"])
        self.assertIsNone(by_cmd["cmd_win_cur"]["delta_rss_mb"])
        self.assertIsNone(by_cmd["cmd_win_base"]["delta_rss_mb"])
        self.assertIsNone(by_cmd["cmd_malformed"]["delta_ms"])
        self.assertIsNone(by_cmd["cmd_malformed"]["delta_modules"])
        self.assertIsNone(by_cmd["cmd_malformed"]["delta_rss_mb"])

        # Strict over-limit triggers regressions for all three metrics.
        res_fail = self.mod.compare_against_baseline(
            current,
            baseline,
            max_delta_ms=24.999,
            max_delta_modules=4,
            max_delta_rss_mb=3.999,
        )
        self.assertFalse(res_fail["passed"])
        self.assertEqual(
            {(r["command"], r["metric"]) for r in res_fail["regressions"]},
            {
                ("cmd_ok", "median_ms"),
                ("cmd_ok", "modules_count"),
                ("cmd_ok", "peak_rss_mb"),
            },
        )

        # Negative and infinite baseline values are safely ignored.
        neg_base = {
            "commands": [
                {"name": "cmd_ok", "median_ms": -5.0, "modules_count": -1, "peak_rss_mb": float("inf")},
            ]
        }
        res_neg = self.mod.compare_against_baseline(
            [current[0]],
            neg_base,
            max_delta_ms=0.0,
            max_delta_modules=0,
            max_delta_rss_mb=0.0,
        )
        self.assertTrue(res_neg["passed"])
        self.assertIsNone(res_neg["commands"][0]["delta_ms"])
        self.assertIsNone(res_neg["commands"][0]["delta_modules"])
        self.assertIsNone(res_neg["commands"][0]["delta_rss_mb"])

        # Markdown formatting with deltas is pure ASCII / cp1252-safe and escapes control chars.
        md = self.mod.format_markdown_report(
            [
                {"name": "cmd_ok", "median_ms": 100.0, "min_ms": 95.0, "max_ms": 105.0, "modules_count": 105, "peak_rss_mb": 34.0},
                {"name": "cmd_new", "median_ms": 40.0, "min_ms": 39.0, "max_ms": 41.0, "modules_count": 70, "peak_rss_mb": None},
            ],
            [],
            has_budget=False,
            baseline_comparison=res_fail,
            baseline_label="/secret/host/path/base\x1b[31m|a.json",
        )
        self.assertEqual(md.encode("cp1252").decode("cp1252"), md)
        self.assertTrue(all(ord(ch) < 128 for ch in md))
        self.assertNotIn("/secret/host/path", md)
        self.assertNotIn("\x1b", md)
        self.assertIn("Delta ms", md)
        self.assertIn("Delta Mods", md)
        self.assertIn("Delta RSS", md)
        self.assertIn("+25.000ms", md)
        self.assertIn("+5", md)
        self.assertIn("+4.000MB", md)
        self.assertIn("| new |", md)
        self.assertIn("FAIL (delta_median_ms, delta_modules_count, delta_peak_rss_mb)", md)
        self.assertIn("Baseline: `base\\|a.json`", md)
        self.assertEqual(
            self.mod._safe_baseline_label("C:\\Users\\alice\\dir\\snap.json"),
            "snap.json",
        )
        self.assertEqual(self.mod._sanitize_md_cell("a\\b|c\x1b[31m"), "a\\\\b\\|c")

    def test_compare_baseline_cli_e2e_and_error_handling(self):
        import json
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory(prefix="tokens-bl-test-") as td:
            td_path = Path(td)
            base_ok = td_path / "baseline_ok.json"
            base_ok.write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "commands": [
                            {
                                "name": "version",
                                "median_ms": 5000.0,
                                "modules_count": 5000,
                                "peak_rss_mb": 500.0,
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )

            # JSON PASS (exit 0), baseline_file uses basename only (no host path leak).
            proc_json = self._run_cli(
                "--commands", "version",
                "--runs", "1",
                "--top-imports", "0",
                "--compare-baseline", str(base_ok),
                "--max-delta-ms", "25",
                "--max-delta-modules", "5",
                "--max-delta-rss-mb", "4",
                "--json",
            )
            self.assertEqual(proc_json.returncode, 0, msg=proc_json.stderr)
            payload = json.loads(
                proc_json.stdout,
                parse_constant=lambda c: (_ for _ in ()).throw(ValueError(c)),
            )
            self.assertTrue(payload["baseline"]["passed"])
            self.assertEqual(payload["baseline"]["baseline_file"], "baseline_ok.json")
            self.assertNotIn(str(td_path), proc_json.stdout)
            self.assertNotIn("-0.0", proc_json.stdout)

            # Markdown PASS (exit 0), pure ASCII / cp1252-safe, no host path leak.
            proc_md = self._run_cli(
                "--commands", "version",
                "--runs", "1",
                "--top-imports", "0",
                "--compare-baseline", str(base_ok),
                "--max-delta-ms", "25",
                "--markdown",
            )
            self.assertEqual(proc_md.returncode, 0, msg=proc_md.stderr)
            proc_md.stdout.encode("cp1252")
            self.assertNotIn(str(td_path), proc_md.stdout)
            self.assertIn("Baseline: `baseline_ok.json`", proc_md.stdout)
            self.assertIn("Delta ms", proc_md.stdout)

            # Text PASS (exit 0), cp1252-safe, no host path leak.
            proc_txt = self._run_cli(
                "--commands", "version",
                "--runs", "1",
                "--top-imports", "0",
                "--compare-baseline", str(base_ok),
                "--max-delta-ms", "25",
            )
            self.assertEqual(proc_txt.returncode, 0, msg=proc_txt.stderr)
            proc_txt.stdout.encode("cp1252")
            self.assertNotIn(str(td_path), proc_txt.stdout)
            self.assertIn("delta_ms=", proc_txt.stdout)
            self.assertIn("baseline: baseline_ok.json", proc_txt.stdout)

            # Regression FAIL (exit 1) when baseline values are 0.
            base_low = td_path / "baseline_low.json"
            base_low.write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "commands": [
                            {
                                "name": "version",
                                "median_ms": 0.0,
                                "modules_count": 0,
                                "peak_rss_mb": 0.0,
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            proc_reg = self._run_cli(
                "--commands", "version",
                "--runs", "1",
                "--top-imports", "0",
                "--compare-baseline", str(base_low),
                "--max-delta-ms", "0",
                "--max-delta-modules", "0",
                "--markdown",
            )
            self.assertEqual(proc_reg.returncode, 1)
            proc_reg.stdout.encode("cp1252")
            self.assertIn("FAIL (delta_median_ms, delta_modules_count)", proc_reg.stdout)
            self.assertIn("baseline regression:", proc_reg.stderr)

            # Error cases: exit 2 with no traceback and no leaked host path.
            corrupt = td_path / "corrupt.json"
            corrupt.write_text("{not json\x1b[31m", encoding="utf-8")
            nan_json = td_path / "nan.json"
            nan_json.write_text('{"commands": [{"name": "version", "median_ms": NaN}]}', encoding="utf-8")
            non_dict = td_path / "list.json"
            non_dict.write_text("[]", encoding="utf-8")
            no_cmds = td_path / "no_cmds.json"
            no_cmds.write_text('{"schema_version": 1}', encoding="utf-8")

            bad_cli_cases = (
                ("--max-delta-ms", "10"),
                ("--max-delta-modules", "2"),
                ("--max-delta-rss-mb", "1"),
                ("--compare-baseline", str(base_ok), "--compare-baseline", str(base_ok)),
                ("--compare-baseline", str(td_path / "missing.json")),
                ("--compare-baseline", str(td_path)),
                ("--compare-baseline", str(corrupt)),
                ("--compare-baseline", str(nan_json)),
                ("--compare-baseline", str(non_dict)),
                ("--compare-baseline", str(no_cmds)),
                ("--compare-baseline", str(base_ok), "--max-delta-ms", "-1"),
                ("--compare-baseline", str(base_ok), "--max-delta-ms", "nan"),
                ("--compare-baseline", str(base_ok), "--max-delta-modules", "1.5"),
                ("--compare-baseline", str(base_ok), "--max-delta-rss-mb", "inf"),
            )
            for args in bad_cli_cases:
                with self.subTest(args=args):
                    proc = self._run_cli(*args)
                    self.assertEqual(proc.returncode, 2, msg=(args, proc.stdout, proc.stderr))
                    self.assertNotIn("Traceback", proc.stderr)
                    self.assertNotIn("\x1b", proc.stderr)
                    proc.stderr.encode("cp1252")

            # Oversized baseline (> 5 MiB) rejected with exit 2.
            oversized = td_path / "oversized.json"
            with open(oversized, "wb") as fh:
                fh.seek(5 * 1024 * 1024 + 10)
                fh.write(b" ")
            proc_big = self._run_cli("--compare-baseline", str(oversized))
            self.assertEqual(proc_big.returncode, 2)
            self.assertIn("5 MiB", proc_big.stderr)

            # Deeply nested JSON (RecursionError) rejected with exit 2 and no traceback.
            deep_nested = td_path / "deep.json"
            deep_nested.write_text("[" * 5000 + "]" * 5000, encoding="utf-8")
            proc_deep = self._run_cli("--compare-baseline", str(deep_nested))
            self.assertEqual(proc_deep.returncode, 2)
            self.assertNotIn("Traceback", proc_deep.stderr)
            self.assertIn("deep.json", proc_deep.stderr)
            self.assertNotIn(str(td_path), proc_deep.stderr)

    def test_r162_overflow_int_and_unterminated_osc_baseline_label(self) -> None:
        import json

        bench = self.mod
        huge_int = int("9" * 400)
        self.assertIsNone(bench._safe_nonneg_float(huge_int))
        comp = bench.compare_against_baseline(
            [{"name": "version", "median_ms": 100.0, "modules_count": 200, "peak_rss_mb": 20.0}],
            {"commands": [{"name": "version", "median_ms": huge_int, "modules_count": 200, "peak_rss_mb": huge_int}]},
            max_delta_ms=10.0,
            max_delta_rss_mb=2.0,
        )
        self.assertTrue(comp["passed"])
        self.assertIsNone(comp["commands"][0]["baseline_median_ms"])
        self.assertIsNone(comp["commands"][0]["delta_ms"])
        self.assertIsNone(comp["commands"][0]["baseline_peak_rss_mb"])
        self.assertIsNone(comp["commands"][0]["delta_rss_mb"])
        json.dumps(comp, allow_nan=False)

        # Unterminated 7-bit OSC/DCS/APC and 8-bit C1 sequences stripped cleanly from label.
        for raw, forbidden in (
            ("/tmp/safe\x1b]0;pwn", "pwn"),
            ("/tmp/safe\x1bPDCS_PWN", "DCS_PWN"),
            ("/tmp/safe\x1b_APC_PWN", "APC_PWN"),
            ("/tmp/safe\x9d0;C1_PWN", "C1_PWN"),
        ):
            lbl = bench._safe_baseline_label(raw)
            self.assertNotIn(forbidden, lbl)
            self.assertNotIn("\x1b", lbl)
            lbl.encode("cp1252")



if __name__ == "__main__":
    unittest.main()
