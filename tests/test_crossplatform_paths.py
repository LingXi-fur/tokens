"""Cross-platform path handling (#112).

Two kinds of paths flow through tokens:

* paths on *this* machine (env vars, ``.git`` pointers, evidence files) are
  judged with the host's rules, but independently of the Python version:
  Python 3.13 made ``ntpath.isabs('/x')`` False, which silently dropped
  drive-less rooted paths on Windows;
* paths *recorded by other tools* (session cwd, Gemini ``projects.json``,
  OpenCode worktree directories) may be POSIX or Windows shaped regardless of
  the host, e.g. a WSL/devcontainer log read on Windows.

Inputs are built with ``PureWindowsPath`` / ``PurePosixPath`` so the same
assertions hold on every host.
"""
from tests import _hermetic  # noqa: F401
import json
import ntpath
import os
import posixpath
import sqlite3
import tempfile
import unittest
from pathlib import Path, PurePosixPath, PureWindowsPath
from unittest import mock

from tokens_cli import config, outcomes, readers

WIN_DRIVE = str(PureWindowsPath("C:/Users/me/proj"))          # C:\Users\me\proj
WIN_DRIVE_LOWER_SLASH = "c:/Users/me/proj"                    # c:/x as typed
WIN_UNC = str(PureWindowsPath("//server/share/proj"))          # \\server\share\proj
WIN_ROOTED = str(PureWindowsPath("/workspace/proj"))           # \workspace\proj
POSIX_ABS = str(PurePosixPath("/workspace/proj"))              # /workspace/proj
WIN_RELATIVE = str(PureWindowsPath("sub/proj"))                # sub\proj
POSIX_RELATIVE = str(PurePosixPath("sub/proj"))                # sub/proj
WIN_DRIVE_RELATIVE = "C:proj"                                  # drive-relative


class RecordedPathTest(unittest.TestCase):
    """Paths written by other tools: both conventions count, on any host."""

    def test_absolute_shapes_are_recognised(self):
        for value in (WIN_DRIVE, WIN_DRIVE_LOWER_SLASH, WIN_UNC, WIN_ROOTED,
                      POSIX_ABS):
            with self.subTest(value=value):
                self.assertTrue(config.is_recorded_abs(value))

    def test_relative_and_junk_are_rejected(self):
        for value in (WIN_RELATIVE, POSIX_RELATIVE, WIN_DRIVE_RELATIVE, "",
                      None, 42, "/x\x00y"):
            with self.subTest(value=value):
                self.assertFalse(config.is_recorded_abs(value))

    def test_pathmod_follows_shape_not_host(self):
        self.assertIs(ntpath, config.recorded_pathmod(WIN_DRIVE))
        self.assertIs(ntpath, config.recorded_pathmod(WIN_DRIVE_LOWER_SLASH))
        self.assertIs(ntpath, config.recorded_pathmod(WIN_UNC))
        self.assertIs(ntpath, config.recorded_pathmod(WIN_ROOTED))
        self.assertIs(posixpath, config.recorded_pathmod(POSIX_ABS))
        self.assertIs(posixpath, config.recorded_pathmod(POSIX_RELATIVE))

    def test_basename_of_recorded_paths(self):
        for value in (WIN_DRIVE, WIN_DRIVE_LOWER_SLASH, WIN_UNC, WIN_ROOTED,
                      POSIX_ABS):
            with self.subTest(value=value):
                self.assertEqual(
                    "proj", config.recorded_pathmod(value).basename(value))


class HostRootedPathTest(unittest.TestCase):
    """Local paths: Windows rules must not depend on the Python version."""

    def test_windows_rules(self):
        for value in (WIN_DRIVE, WIN_DRIVE_LOWER_SLASH, WIN_UNC, WIN_ROOTED,
                      POSIX_ABS):
            with self.subTest(value=value):
                self.assertTrue(config._is_rooted_path(value, ntpath))
        for value in (WIN_RELATIVE, POSIX_RELATIVE, WIN_DRIVE_RELATIVE):
            with self.subTest(value=value):
                self.assertFalse(config._is_rooted_path(value, ntpath))

    def test_posix_rules_unchanged(self):
        self.assertTrue(config._is_rooted_path(POSIX_ABS, posixpath))
        for value in (WIN_DRIVE, WIN_UNC, WIN_ROOTED, POSIX_RELATIVE):
            with self.subTest(value=value):
                self.assertFalse(config._is_rooted_path(value, posixpath))


class GeminiProjectsTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.gemini_tmp = self.root / ".gemini" / "tmp"
        self.gemini_tmp.mkdir(parents=True)
        patcher = mock.patch.object(config, "GEMINI_TMP", str(self.gemini_tmp))
        patcher.start()
        self.addCleanup(patcher.stop)
        cache = mock.patch.object(readers, "_GEMINI_PROJECT_CACHE", (None, {}))
        cache.start()
        self.addCleanup(cache.stop)
        self.addCleanup(self._tmp.cleanup)

    def _write_projects(self, projects):
        path = self.gemini_tmp.parent / "projects.json"
        path.write_text(json.dumps({"projects": projects}), encoding="utf-8")

    def _chat(self, folder):
        chats = self.gemini_tmp / folder / "chats"
        chats.mkdir(parents=True, exist_ok=True)
        path = chats / "session-1.jsonl"
        path.write_text("", encoding="utf-8")
        return str(path)

    def test_projects_keep_both_conventions_and_drop_relative(self):
        self._write_projects({
            WIN_DRIVE: "a", WIN_UNC: "b", WIN_ROOTED: "c", POSIX_ABS: "d",
            POSIX_RELATIVE: "e", WIN_RELATIVE: "f",
        })
        self.assertEqual(
            {WIN_DRIVE: "a", WIN_UNC: "b", WIN_ROOTED: "c", POSIX_ABS: "d"},
            readers._gemini_projects())

    def test_folder_matches_basename_of_windows_project(self):
        for project in (WIN_DRIVE, WIN_UNC, POSIX_ABS):
            with self.subTest(project=project), \
                    mock.patch.object(readers, "_GEMINI_PROJECT_CACHE", (None, {})):
                self._write_projects({project: "registered-name"})
                self.assertEqual(project, readers._gemini_project_cwd(self._chat("proj")))


class RepoRootTest(unittest.TestCase):
    """A recorded cwd must never resolve against tokens' own working dir."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.repo = Path(self._tmp.name) / "here"
        (self.repo / ".git").mkdir(parents=True)
        old = os.getcwd()
        os.chdir(self.repo)
        self.addCleanup(os.chdir, old)
        for name in ("_REPO_CACHE", "_OPENCODE_REPO_CACHE"):
            patcher = mock.patch.object(outcomes, name, {})
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_foreign_or_relative_cwd_has_no_repo(self):
        foreign = (POSIX_RELATIVE, WIN_RELATIVE, "")
        if os.sep == "/":
            foreign += (WIN_DRIVE, WIN_DRIVE_LOWER_SLASH, WIN_UNC, WIN_ROOTED)
        for cwd in foreign:
            with self.subTest(cwd=cwd):
                self.assertIsNone(outcomes._repo_root(cwd, _tool_lookup=False))

    def test_local_absolute_cwd_still_walks_up(self):
        nested = self.repo / "a" / "b"
        nested.mkdir(parents=True)
        self.assertEqual(os.path.realpath(self.repo),
                         outcomes._repo_root(str(nested), _tool_lookup=False))


class OpenCodeWindowsWorktreeTest(unittest.TestCase):
    """OpenCode on Windows stores backslash directories; subdirs must match."""

    def test_subdirectory_of_deleted_windows_worktree(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "main"
            (repo / ".git").mkdir(parents=True)
            db = Path(tmp) / "opencode.db"
            worktree = str(PureWindowsPath("C:/wt/gone"))
            con = sqlite3.connect(db)
            try:
                con.executescript("""
                    CREATE TABLE project (id TEXT PRIMARY KEY, worktree TEXT NOT NULL);
                    CREATE TABLE worktree (project_id TEXT NOT NULL, directory TEXT NOT NULL,
                                           strategy TEXT, time_created INTEGER NOT NULL);
                """)
                con.execute("INSERT INTO project VALUES ('p1', ?)", (str(repo),))
                con.execute("INSERT INTO worktree VALUES ('p1', ?, 'git', 1)", (worktree,))
                con.commit()
            finally:
                con.close()
            with mock.patch.object(config, "OPENCODE_DB", str(db)), \
                    mock.patch.object(outcomes, "_REPO_CACHE", {}), \
                    mock.patch.object(outcomes, "_OPENCODE_REPO_CACHE", {}):
                sub = str(PureWindowsPath(worktree) / "pkg" / "src")
                self.assertEqual(os.path.realpath(repo),
                                 outcomes._opencode_project_repo(sub, None))
                # A sibling sharing only a name prefix is not inside it.
                self.assertIsNone(outcomes._opencode_project_repo(
                    str(PureWindowsPath("C:/wt/gone-else/x")), None))


if __name__ == "__main__":
    unittest.main()
