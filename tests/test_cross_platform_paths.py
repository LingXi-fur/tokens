"""Cross-platform default paths and official log-location env overrides.

Every platform is simulated with ``posixpath``/``ntpath`` and a fake home; no
real log directory is read.  These tests pin the pure resolvers and the Codex
archive-only discovery rule.
"""
from tests import _hermetic  # noqa: F401

import ntpath
import os
from contextlib import ExitStack
import posixpath
import tempfile
import unittest
from unittest import mock

from tokens_cli import config, doctor, sources


class _PathCase(unittest.TestCase):
    def resolve(self, func, pathmod, home, env=None):
        with mock.patch.object(config.os, "path", pathmod):
            return func(env=env or {}, home=home)


class ResolverTests(_PathCase):
    def test_defaults_on_three_platforms(self):
        cases = (
            (posixpath, "/Users/tester",
             "/Users/tester/.claude/projects",
             "/Users/tester/.codex/sessions",
             "/Users/tester/.codex/archived_sessions",
             "/Users/tester/.gemini/tmp",
             "/Users/tester/.local/share/opencode/opencode.db"),
            (posixpath, "/home/tester",
             "/home/tester/.claude/projects",
             "/home/tester/.codex/sessions",
             "/home/tester/.codex/archived_sessions",
             "/home/tester/.gemini/tmp",
             "/home/tester/.local/share/opencode/opencode.db"),
            (ntpath, "C:\\Users\\tester",
             "C:\\Users\\tester\\.claude\\projects",
             "C:\\Users\\tester\\.codex\\sessions",
             "C:\\Users\\tester\\.codex\\archived_sessions",
             "C:\\Users\\tester\\.gemini\\tmp",
             "C:\\Users\\tester\\.local\\share\\opencode\\opencode.db"),
        )
        for pathmod, home, claude, sessions, archived, gemini, opencode in cases:
            with self.subTest(home=home):
                self.assertEqual(claude, self.resolve(
                    config.resolve_claude_projects, pathmod, home))
                self.assertEqual(sessions, self.resolve(
                    config.resolve_codex_sessions, pathmod, home))
                self.assertEqual(archived, self.resolve(
                    config.resolve_codex_archived_sessions, pathmod, home))
                self.assertEqual(gemini, self.resolve(
                    config.resolve_gemini_tmp, pathmod, home))
                self.assertEqual(opencode, self.resolve(
                    config.resolve_opencode_db, pathmod, home))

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
            "/home/u/.gemini/tmp",
            self.resolve(config.resolve_gemini_tmp, posixpath, "/home/u", env))
        self.assertEqual(
            "/home/u/.local/share/opencode/opencode.db",
            self.resolve(config.resolve_opencode_db, posixpath, "/home/u", env))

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
                self.assertIn(archived, row["roots"])
                discovery = {item["source"]: item
                             for item in report["discovery"]}
                self.assertTrue(discovery["codex"]["exists"])
                self.assertTrue(discovery["codex"]["readable"])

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
