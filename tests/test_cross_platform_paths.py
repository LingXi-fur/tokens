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

from tokens_cli import config, doctor, readers, sources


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
                        os.environ, {"TOKENS_ANTIGRAVITY_DIR": os.path.join(tmp, "no-ag")}
                    ):
                        detected, skipped = sources.detect()
                        self.assertEqual([], detected)
                        self.assertEqual(
                            {"claude", "gemini", "codex", "opencode", "antigravity"},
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


if __name__ == "__main__":
    unittest.main()
