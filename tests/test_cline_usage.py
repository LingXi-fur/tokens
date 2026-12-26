from tests import _hermetic  # noqa: F401
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from tokens_cli import (  # noqa: E402
    cline_usage,
    config,
    doctor,
    quota,
    readers,
    sources,
)


def _write_task(tasks_root: Path, task_id: str, messages, *, history=None) -> Path:
    task_dir = tasks_root / task_id
    task_dir.mkdir(parents=True, exist_ok=True)
    ui_path = task_dir / "ui_messages.json"
    ui_path.write_text(json.dumps(messages, ensure_ascii=False), encoding="utf-8")
    if history is not None:
        (task_dir / "api_conversation_history.json").write_text(
            json.dumps(history, ensure_ascii=False), encoding="utf-8"
        )
    return ui_path


class ClineDiscoveryTests(unittest.TestCase):
    def test_platform_default_paths_darwin_linux_win32(self):
        editors = ("Code", "Code - Insiders", "Cursor", "Windsurf", "VSCodium")
        ext_ids = ("saoudrizwan.claude-dev", "rooveterinaryinc.roo-cline", "kilocode.kilo-code")

        self.assertEqual(editors, config.CLINE_EDITOR_DIRS)
        self.assertEqual(ext_ids, config.CLINE_EXTENSION_IDS)

        darwin = config.resolve_cline_dirs(env={}, home="/synthetic/home", platform="darwin")
        self.assertEqual(
            tuple(
                f"/synthetic/home/Library/Application Support/{editor}/User/globalStorage/{ext}/tasks"
                for editor in editors
                for ext in ext_ids
            ),
            darwin,
        )

        linux_default = config.resolve_cline_dirs(env={}, home="/synthetic/home", platform="linux")
        self.assertEqual(
            tuple(
                f"/synthetic/home/.config/{editor}/User/globalStorage/{ext}/tasks"
                for editor in editors
                for ext in ext_ids
            ),
            linux_default,
        )

        linux_xdg = config.resolve_cline_dirs(
            env={"XDG_CONFIG_HOME": "/synthetic/xdg"}, home="/synthetic/home", platform="linux"
        )
        self.assertEqual(
            tuple(
                f"/synthetic/xdg/{editor}/User/globalStorage/{ext}/tasks"
                for editor in editors
                for ext in ext_ids
            ),
            linux_xdg,
        )

        win_default = config.resolve_cline_dirs(
            env={}, home=r"C:\SyntheticUser", platform="win32"
        )
        self.assertEqual(
            tuple(
                rf"C:\SyntheticUser\AppData\Roaming\{editor}\User\globalStorage\{ext}\tasks"
                for editor in editors
                for ext in ext_ids
            ),
            win_default,
        )

        win_appdata = config.resolve_cline_dirs(
            env={"APPDATA": r"D:\Roaming"}, home=r"C:\SyntheticUser", platform="win32"
        )
        self.assertEqual(
            tuple(
                rf"D:\Roaming\{editor}\User\globalStorage\{ext}\tasks"
                for editor in editors
                for ext in ext_ids
            ),
            win_appdata,
        )

    def test_env_override_single_multi_and_dedup(self):
        # Linux stays case-sensitive.
        posix_override = config.resolve_cline_dirs(
            env={"TOKENS_CLINE_DIR": "/synthetic/a:/synthetic/b:/synthetic/a/:/synthetic/A"},
            home="/synthetic/home",
            platform="linux",
        )
        self.assertEqual(("/synthetic/a", "/synthetic/b", "/synthetic/A"), posix_override)

        # macOS deduplicates case-insensitively.
        darwin_override = config.resolve_cline_dirs(
            env={"TOKENS_CLINE_DIR": "/synthetic/Cursor/tasks:/synthetic/cursor/tasks/:/synthetic/kilo"},
            home="/synthetic/home",
            platform="darwin",
        )
        self.assertEqual(("/synthetic/Cursor/tasks", "/synthetic/kilo"), darwin_override)

        # Windows deduplicates case-insensitively and normalizes slashes.
        win_override = config.resolve_cline_dirs(
            env={"TOKENS_CLINE_DIR": r"D:\tasks\cline;D:\tasks\roo;d:/tasks/cline/;D:\tasks\kilo"},
            home=r"C:\SyntheticUser",
            platform="win32",
        )
        self.assertEqual((r"D:\tasks\cline", r"D:\tasks\roo", r"D:\tasks\kilo"), win_override)

    def test_display_path_across_platforms_and_override(self):
        self.assertEqual(
            "/synthetic/one / /synthetic/two",
            sources.display_path(
                "cline",
                env={"TOKENS_CLINE_DIR": "/synthetic/one:/synthetic/two"},
                platform="linux",
            ),
        )
        self.assertEqual(
            r"D:\a / D:\b",
            sources.display_path(
                "cline",
                env={"TOKENS_CLINE_DIR": r"D:\a;D:\b"},
                platform="win32",
            ),
        )
        darwin_hint = sources.display_path("cline", env={}, platform="darwin")
        linux_hint = sources.display_path(
            "cline",
            env={"XDG_CONFIG_HOME": "/real/home/.config"},
            platform="linux",
        )
        win_hint = sources.display_path(
            "cline",
            env={"APPDATA": r"C:\Users\runneradmin\AppData\Roaming"},
            platform="win32",
        )

        self.assertIn(
            "Library/Application Support/Code/User/globalStorage/saoudrizwan.claude-dev/tasks",
            darwin_hint,
        )
        self.assertIn(
            r"%USERPROFILE%\AppData\Roaming\Code\User\globalStorage\saoudrizwan.claude-dev\tasks",
            win_hint,
        )
        self.assertNotIn("/real/home", linux_hint)
        self.assertNotIn("runneradmin", win_hint)
        self.assertNotIn("~/", win_hint)
        for hint in (darwin_hint, linux_hint, win_hint):
            for needle in (
                "rooveterinaryinc.roo-cline",
                "kilocode.kilo-code",
                "Code - Insiders",
                "Cursor",
                "Windsurf",
                "VSCodium",
            ):
                self.assertIn(needle, hint)

    def test_discover_cline_and_roo_dedup_and_skips_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cline_tasks = root / "cline" / "tasks"
            roo_tasks = root / "roo" / "tasks"
            kilo_tasks = root / "kilo" / "tasks"
            c_ui = _write_task(
                cline_tasks,
                "task-cline-1",
                [],
                history=[{"role": "user", "content": "secret"}],
            )
            r_ui = _write_task(roo_tasks, "task-roo-1", [])
            k_ui = _write_task(
                kilo_tasks,
                "task-kilo-1",
                [],
                history=[{"role": "user", "content": "kilo-secret"}],
            )
            # Symlink pointing at cline_tasks via TOKENS_CLINE_DIR must dedup cleanly.
            dup_link = root / "cline-link"
            dup_ok = False
            try:
                os.symlink(cline_tasks, dup_link)
                dup_ok = True
            except (OSError, NotImplementedError):
                dup_ok = False

            env_val = os.pathsep.join(
                [str(cline_tasks), str(roo_tasks), str(kilo_tasks)]
                + ([str(dup_link)] if dup_ok else [str(cline_tasks)])
            )
            with mock.patch.dict(os.environ, {"TOKENS_CLINE_DIR": env_val}, clear=False):
                found = cline_usage.discover()
            expected = sorted([str(c_ui), str(r_ui), str(k_ui)])
            self.assertEqual(expected, found)
            self.assertTrue(all(p.endswith("ui_messages.json") for p in found))
            self.assertFalse(any("api_conversation_history.json" in p for p in found))

    def test_discover_kilocode_and_vscode_forks_dedup_and_skips_absent_dirs(self):
        ts_ms = int(datetime(2026, 12, 20, 14, 0, 0, tzinfo=timezone.utc).timestamp() * 1000)
        with tempfile.TemporaryDirectory() as tmp:
            fake_home = Path(tmp) / "home"
            config_root = fake_home / ".config"

            def storage(editor: str, ext: str) -> Path:
                return config_root / editor / "User" / "globalStorage" / ext / "tasks"

            expected_files = [
                _write_task(
                    storage("Code", "saoudrizwan.claude-dev"),
                    "t-vscode-cline",
                    [{"ts": ts_ms, "type": "say", "say": "api_req_started", "text": json.dumps({"tokensIn": 10, "tokensOut": 2})}],
                ),
                _write_task(
                    storage("Code - Insiders", "rooveterinaryinc.roo-cline"),
                    "t-insiders-roo",
                    [{"ts": ts_ms + 1000, "type": "say", "say": "api_req_started", "text": json.dumps({"tokensIn": 20, "tokensOut": 4})}],
                ),
                _write_task(
                    storage("Cursor", "kilocode.kilo-code"),
                    "t-cursor-kilo",
                    [
                        {
                            "ts": ts_ms + 2000,
                            "type": "say",
                            "say": "api_req_started",
                            "text": json.dumps({
                                "request": "SECRET_KILO_REQUEST",
                                "tokensIn": 300,
                                "tokensOut": 50,
                                "cacheReads": 40,
                                "cacheWrites": 10,
                                "model": "claude-sonnet-4.6",
                            }),
                        }
                    ],
                    history=[{"role": "user", "content": "SECRET_KILO_HISTORY"}],
                ),
                _write_task(
                    storage("Windsurf", "kilocode.kilo-code"),
                    "t-windsurf-kilo",
                    [{"ts": ts_ms + 3000, "type": "say", "say": "api_req_started", "text": json.dumps({"tokensIn": 30, "tokensOut": 6})}],
                ),
                _write_task(
                    storage("VSCodium", "saoudrizwan.claude-dev"),
                    "t-codium-cline",
                    [{"ts": ts_ms + 4000, "type": "say", "say": "api_req_started", "text": json.dumps({"tokensIn": 40, "tokensOut": 8})}],
                ),
            ]

            # Symlink an unused editor/extension slot to Cursor's Kilo Code dir to test cross-editor dedup.
            dup_target = storage("Cursor", "kilocode.kilo-code")
            dup_path = storage("VSCodium", "kilocode.kilo-code")
            dup_path.parent.mkdir(parents=True, exist_ok=True)
            try:
                os.symlink(dup_target, dup_path)
            except (OSError, NotImplementedError):
                pass

            default_roots = config.resolve_cline_dirs(
                env={"XDG_CONFIG_HOME": str(config_root)},
                home=str(fake_home),
                platform="linux",
            )
            self.assertEqual(15, len(default_roots))

            scandirs: list[str] = []
            real_scandir = os.scandir

            def tracked_scandir(path="."):
                scandirs.append(os.fspath(path))
                return real_scandir(path)

            with mock.patch.object(config, "CLINE_DIRS", default_roots), \
                    mock.patch.object(config, "TZ", ZoneInfo("UTC")), \
                    mock.patch.dict(os.environ, {"TOKENS_CLINE_DIR": ""}, clear=False):
                with mock.patch("os.scandir", side_effect=tracked_scandir):
                    found = cline_usage.discover()
                self.assertEqual(sorted(str(p) for p in expected_files), found)
                # Absent editor/extension dirs must never be scanned.
                self.assertEqual(5, len(scandirs))

                # Kilo Code metadata extraction preserves privacy & accounting contract.
                kilo_path = str(expected_files[2])
                real_open = open

                def guarded_open(path, *args, **kwargs):
                    if "api_conversation_history.json" in str(path):
                        raise AssertionError(f"Must never open history: {path}")
                    return real_open(path, *args, **kwargs)

                with mock.patch("builtins.open", side_effect=guarded_open):
                    records, partial = cline_usage.parse_state(kilo_path)
                self.assertEqual(0, partial)
                self.assertEqual(1, len(records))
                self.assertEqual("cline", records[0]["source"])
                self.assertEqual("t-cursor-kilo", records[0]["session"])
                self.assertEqual(400, records[0]["total"])
                self.assertEqual([300, 50, 40, 10, 0], records[0]["billing"]["parts"])
                dumped = json.dumps(records, ensure_ascii=False)
                self.assertNotIn("SECRET_KILO_REQUEST", dumped)
                self.assertNotIn("SECRET_KILO_HISTORY", dumped)

                # doctor reports all 5 discovered files and all deduplicated candidate roots.
                report = doctor.collect(sources=["cline"])
                src_row = next(r for r in report["sources"] if r["source"] == "cline")
                self.assertTrue(src_row["exists"])
                self.assertEqual(5, src_row["files"])
                self.assertEqual(5, src_row["readable"])
                self.assertEqual(len(set(os.path.realpath(r) for r in default_roots)), len(src_row["roots"]))

            # TOKENS_CLINE_DIR override suppresses all populated default editor dirs.
            custom_tasks = Path(tmp) / "custom-tasks"
            custom_ui = _write_task(custom_tasks, "only-custom", [])
            with mock.patch.object(config, "CLINE_DIRS", default_roots), \
                    mock.patch.dict(os.environ, {"TOKENS_CLINE_DIR": str(custom_tasks)}, clear=False):
                self.assertEqual([str(custom_ui)], cline_usage.discover())

    def test_expanded_ai_ide_roots_cross_platform_and_override(self):
        expected_editors = (
            "Code",
            "Code - Insiders",
            "Cursor",
            "Windsurf",
            "VSCodium",
            "Kiro",
            "Trae",
            "Antigravity",
            "Positron",
        )
        ext_ids = ("saoudrizwan.claude-dev", "rooveterinaryinc.roo-cline", "kilocode.kilo-code")
        self.assertEqual(expected_editors, cline_usage.CLINE_EDITOR_DIRS)
        self.assertEqual(("Kiro", "Trae", "Antigravity", "Positron"), cline_usage.EXTRA_CLINE_EDITOR_DIRS)
        self.assertEqual(ext_ids, cline_usage.CLINE_EXTENSION_IDS)

        darwin = cline_usage.resolve_default_roots(env={}, home="/synthetic/home", platform="darwin")
        self.assertEqual(27, len(darwin))
        self.assertEqual(
            tuple(
                f"/synthetic/home/Library/Application Support/{editor}/User/globalStorage/{ext}/tasks"
                for editor in expected_editors
                for ext in ext_ids
            ),
            darwin,
        )

        linux_default = cline_usage.resolve_default_roots(env={}, home="/synthetic/home", platform="linux")
        self.assertEqual(27, len(linux_default))
        self.assertEqual(
            tuple(
                f"/synthetic/home/.config/{editor}/User/globalStorage/{ext}/tasks"
                for editor in expected_editors
                for ext in ext_ids
            ),
            linux_default,
        )

        linux_xdg = cline_usage.resolve_roots(
            env={"XDG_CONFIG_HOME": "/synthetic/xdg"}, home="/synthetic/home", platform="linux"
        )
        self.assertEqual(27, len(linux_xdg))
        self.assertIn(
            "/synthetic/xdg/Kiro/User/globalStorage/saoudrizwan.claude-dev/tasks", linux_xdg
        )
        self.assertIn(
            "/synthetic/xdg/Trae/User/globalStorage/rooveterinaryinc.roo-cline/tasks", linux_xdg
        )
        self.assertIn(
            "/synthetic/xdg/Antigravity/User/globalStorage/kilocode.kilo-code/tasks", linux_xdg
        )
        self.assertIn(
            "/synthetic/xdg/Positron/User/globalStorage/saoudrizwan.claude-dev/tasks", linux_xdg
        )

        # Blank/whitespace XDG_CONFIG_HOME falls back to ~/.config.
        linux_blank_xdg = cline_usage.resolve_roots(
            env={"XDG_CONFIG_HOME": "   "}, home="/synthetic/home", platform="linux"
        )
        self.assertEqual(linux_default, linux_blank_xdg)

        win_default = cline_usage.resolve_default_roots(
            env={}, home=r"C:\SyntheticUser", platform="win32"
        )
        self.assertEqual(27, len(win_default))
        self.assertEqual(
            tuple(
                rf"C:\SyntheticUser\AppData\Roaming\{editor}\User\globalStorage\{ext}\tasks"
                for editor in expected_editors
                for ext in ext_ids
            ),
            win_default,
        )

        win_appdata = cline_usage.resolve_roots(
            env={"APPDATA": r"D:\Roaming"}, home=r"C:\SyntheticUser", platform="win32"
        )
        self.assertEqual(27, len(win_appdata))
        for ide in ("Kiro", "Trae", "Antigravity", "Positron"):
            self.assertIn(
                rf"D:\Roaming\{ide}\User\globalStorage\kilocode.kilo-code\tasks",
                win_appdata,
            )

        # TOKENS_CLINE_DIR overrides all 27 defaults; separator-only falls back to all 27.
        override = cline_usage.resolve_roots(
            env={"TOKENS_CLINE_DIR": "/synthetic/only"}, home="/synthetic/home", platform="linux"
        )
        self.assertEqual(("/synthetic/only",), override)
        self.assertEqual(
            darwin,
            cline_usage.resolve_default_roots(
                env={"TOKENS_CLINE_DIR": "/synthetic/only"}, home="/synthetic/home", platform="darwin"
            ),
        )
        self.assertEqual(
            linux_default,
            cline_usage.resolve_roots(
                env={"TOKENS_CLINE_DIR": ":::"}, home="/synthetic/home", platform="linux"
            ),
        )

    def test_discover_new_ides_dedup_hardlink_same_task_id_and_absent_skip(self):
        ts_ms = int(datetime(2026, 12, 20, 15, 0, 0, tzinfo=timezone.utc).timestamp() * 1000)
        with tempfile.TemporaryDirectory() as tmp:
            fake_home = Path(tmp) / "home"
            config_root = fake_home / ".config"

            def storage(editor: str, ext: str) -> Path:
                return config_root / editor / "User" / "globalStorage" / ext / "tasks"

            # Same task_id across distinct IDE roots must NOT collide or drop records.
            kiro_ui = _write_task(
                storage("Kiro", "saoudrizwan.claude-dev"),
                "shared-task-id",
                [{"ts": ts_ms, "type": "say", "say": "api_req_started", "text": json.dumps({"tokensIn": 11, "tokensOut": 2})}],
            )
            trae_ui = _write_task(
                storage("Trae", "rooveterinaryinc.roo-cline"),
                "shared-task-id",
                [{"ts": ts_ms + 1000, "type": "say", "say": "api_req_started", "text": json.dumps({"tokensIn": 22, "tokensOut": 4})}],
            )
            agy_ui = _write_task(
                storage("Antigravity", "kilocode.kilo-code"),
                "task-agy",
                [{"ts": ts_ms + 2000, "type": "say", "say": "api_req_started", "text": json.dumps({"tokensIn": 33, "tokensOut": 6})}],
            )
            positron_ui = _write_task(
                storage("Positron", "saoudrizwan.claude-dev"),
                "task-positron",
                [{"ts": ts_ms + 3000, "type": "say", "say": "api_req_started", "text": json.dumps({"tokensIn": 44, "tokensOut": 8})}],
            )

            # Symlinked IDE root pointing to Kiro must dedup cleanly.
            dup_link = storage("Positron", "kilocode.kilo-code")
            dup_link.parent.mkdir(parents=True, exist_ok=True)
            try:
                os.symlink(storage("Kiro", "saoudrizwan.claude-dev"), dup_link)
            except (OSError, NotImplementedError):
                pass

            # Hardlink inside another IDE root pointing at Kiro's ui_messages.json must dedup by inode.
            hl_dir = storage("Trae", "kilocode.kilo-code") / "hl-task"
            hl_dir.mkdir(parents=True, exist_ok=True)
            hl_created = False
            try:
                os.link(kiro_ui, hl_dir / "ui_messages.json")
                hl_created = True
            except (OSError, NotImplementedError):
                hl_created = False

            all_27 = cline_usage.resolve_default_roots(
                env={"XDG_CONFIG_HOME": str(config_root)},
                home=str(fake_home),
                platform="linux",
            )
            self.assertEqual(27, len(all_27))

            scandirs: list[str] = []
            real_scandir = os.scandir

            def tracked_scandir(path="."):
                scandirs.append(os.fspath(path))
                return real_scandir(path)

            with mock.patch.object(config, "CLINE_DIRS", all_27), \
                    mock.patch.object(config, "TZ", ZoneInfo("UTC")), \
                    mock.patch.dict(os.environ, {"TOKENS_CLINE_DIR": ""}, clear=False):
                with mock.patch("os.scandir", side_effect=tracked_scandir):
                    found = cline_usage.discover()
                self.assertEqual(
                    sorted([str(kiro_ui), str(trae_ui), str(agy_ui), str(positron_ui)]),
                    found,
                )
                # Only existing unique roots scanned (4 populated + optional hardlink dir).
                self.assertEqual(5 if hl_created else 4, len(scandirs))

                records = readers.read_all(sources=["cline"], use_cache=False)
                self.assertEqual(4, len(records))
                self.assertEqual(sorted([13, 26, 39, 52]), sorted(r["total"] for r in records))

    def test_get_roots_unpatched_includes_extra_ai_ides_and_handles_separator_override(self):
        with mock.patch.dict(os.environ, {"TOKENS_CLINE_DIR": os.pathsep * 3}, clear=False):
            roots = cline_usage._get_roots()
        self.assertGreaterEqual(len(roots), len(cline_usage._DEFAULT_CONFIG_CLINE_DIRS))
        if config.CLINE_DIRS is cline_usage._DEFAULT_CONFIG_CLINE_DIRS:
            joined = "\n".join(roots)
            for ide in ("Kiro", "Trae", "Antigravity", "Positron"):
                self.assertIn(ide, joined)

    def test_discover_permission_error_is_tolerated(self):
        with tempfile.TemporaryDirectory() as tmp:
            good_root = Path(tmp) / "good"
            denied_root = Path(tmp) / "denied"
            denied_root.mkdir()
            good_ui = _write_task(good_root, "task-ok", [])

            real_scandir = os.scandir

            def flaky_scandir(path="."):
                if os.fspath(path) == str(denied_root):
                    raise PermissionError("access denied")
                return real_scandir(path)

            with mock.patch.dict(
                os.environ,
                {"TOKENS_CLINE_DIR": os.pathsep.join([str(denied_root), str(good_root)])},
                clear=False,
            ), mock.patch("os.scandir", side_effect=flaky_scandir):
                self.assertEqual([str(good_ui)], cline_usage.discover())


class ClineParseAndPrivacyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.tasks_dir = self.root / "tasks"
        self.cache_dir = self.root / "cache"
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.patches = [
            mock.patch.object(config, "CLINE_DIRS", (str(self.tasks_dir),)),
            mock.patch.object(config, "CACHE_DIR", str(self.cache_dir)),
            mock.patch.object(config, "CACHE_FILE", str(self.cache_dir / "records-v8.json")),
            mock.patch.object(config, "TZ", ZoneInfo("UTC")),
            mock.patch.dict(os.environ, {"TOKENS_CLINE_DIR": ""}, clear=False),
        ]
        for patcher in self.patches:
            patcher.start()

    def tearDown(self):
        for patcher in reversed(self.patches):
            patcher.stop()
        self.tmp.cleanup()

    def test_parse_extracts_metadata_and_accounting_contract(self):
        ts_ms = int(datetime(2026, 12, 20, 10, 30, 0, tzinfo=timezone.utc).timestamp() * 1000)
        ui_path = _write_task(
            self.tasks_dir,
            "task-001",
            [
                # Ignored non-api_req_started messages.
                {"ts": ts_ms, "type": "say", "say": "text", "text": "SECRET_PROMPT_DO_NOT_READ"},
                {"ts": ts_ms, "type": "ask", "ask": "followup", "text": "SECRET_ASK"},
                # Valid entry with explicit model and all four token fields.
                {
                    "ts": ts_ms + 1000,
                    "type": "say",
                    "say": "api_req_started",
                    "text": json.dumps(
                        {
                            "request": "SECRET_REQUEST_TEXT",
                            "tokensIn": 1200,
                            "tokensOut": 340,
                            "cacheWrites": 500,
                            "cacheReads": 800,
                            "model": "claude-sonnet-4.6",
                        }
                    ),
                },
                # Valid entry using apiModelId and missing optional cache fields.
                {
                    "ts": ts_ms + 2000,
                    "type": "say",
                    "say": "api_req_started",
                    "text": json.dumps(
                        {
                            "apiModelId": "gpt-5.1",
                            "tokensIn": 200,
                            "tokensOut": 50,
                        }
                    ),
                },
                # Valid entry with missing model -> "cline-unknown" and null cache fields.
                {
                    "ts": ts_ms + 3000,
                    "type": "say",
                    "say": "api_req_started",
                    "text": json.dumps(
                        {
                            "tokensIn": 100,
                            "tokensOut": 25,
                            "cacheReads": None,
                            "cacheWrites": None,
                        }
                    ),
                },
                # Zero-token in-flight entries -> skipped cleanly without incrementing partial.
                {
                    "ts": ts_ms + 4000,
                    "type": "say",
                    "say": "api_req_started",
                    "text": json.dumps({"request": "in-flight", "tokensIn": 0, "tokensOut": 0}),
                },
                {
                    "ts": ts_ms + 5000,
                    "type": "say",
                    "say": "api_req_started",
                    "text": json.dumps({"request": "no-usage"}),
                },
                {
                    "ts": ts_ms + 6000,
                    "type": "say",
                    "say": "api_req_started",
                    "text": json.dumps({"tokensIn": None, "tokensOut": None}),
                },
            ],
            history=[{"role": "user", "content": "SECRET_HISTORY_FILE"}],
        )

        real_open = open

        def guarded_open(path, *args, **kwargs):
            if "api_conversation_history.json" in str(path):
                raise AssertionError(f"Must never open conversation history: {path}")
            return real_open(path, *args, **kwargs)

        with mock.patch("builtins.open", side_effect=guarded_open):
            records, partial = cline_usage.parse_state(str(ui_path))

        self.assertEqual(0, partial)
        self.assertEqual(3, len(records))

        r0, r1, r2 = records
        self.assertEqual("cline", r0["source"])
        self.assertEqual("task-001", r0["session"])
        self.assertEqual("", r0["cwd"])
        self.assertEqual("claude-sonnet-4.6", r0["model"])
        self.assertEqual(1200, r0["input"])
        self.assertEqual(340, r0["output"])
        self.assertEqual(800, r0["cache_read"])
        self.assertEqual(500, r0["cache_write"])
        self.assertEqual(2840, r0["total"])
        self.assertEqual("2026-12-20", r0["date"])
        self.assertTrue(r0["ts"].endswith("+00:00"))
        self.assertEqual([1200, 340, 800, 500, 0], r0["billing"]["parts"])
        self.assertFalse(r0["billing"]["uncertain"])
        self.assertEqual(([1200, 340, 800, 500, 0], False), readers.billing_view(r0))

        self.assertEqual("gpt-5.1", r1["model"])
        self.assertEqual(250, r1["total"])
        self.assertEqual([200, 50, 0, 0, 0], r1["billing"]["parts"])
        self.assertFalse(r1["billing"]["uncertain"])

        self.assertEqual("cline-unknown", r2["model"])
        self.assertEqual(125, r2["total"])
        self.assertEqual([100, 25, 0, 0, 0], r2["billing"]["parts"])
        self.assertFalse(r2["billing"]["uncertain"])

        serialized = json.dumps(records, ensure_ascii=False)
        for secret in ("SECRET_PROMPT_DO_NOT_READ", "SECRET_ASK", "SECRET_REQUEST_TEXT", "SECRET_HISTORY_FILE"):
            self.assertNotIn(secret, serialized)

    def test_timezone_conversion_and_missing_ts_diagnostics(self):
        # 2026-12-20T20:00:00Z -> 2026-12-21 in Asia/Shanghai.
        ts_ms = int(datetime(2026, 12, 20, 20, 0, 0, tzinfo=timezone.utc).timestamp() * 1000)
        ui_path = _write_task(
            self.tasks_dir,
            "task-tz",
            [
                {
                    "ts": ts_ms,
                    "type": "say",
                    "say": "api_req_started",
                    "text": json.dumps({"tokensIn": 10, "tokensOut": 5}),
                },
                {
                    # Missing ts -> skipped & counted.
                    "type": "say",
                    "say": "api_req_started",
                    "text": json.dumps({"tokensIn": 10, "tokensOut": 5}),
                },
                {
                    # Non-JSON text -> skipped & counted.
                    "ts": ts_ms,
                    "type": "say",
                    "say": "api_req_started",
                    "text": "{bad json",
                },
                {
                    # Boolean ts -> rejected & counted.
                    "ts": True,
                    "type": "say",
                    "say": "api_req_started",
                    "text": json.dumps({"tokensIn": 10, "tokensOut": 5}),
                },
            ],
        )
        before_missing = cline_usage.MISSING_TIME_COUNT
        with mock.patch.object(config, "TZ", ZoneInfo("Asia/Shanghai")):
            records, partial = cline_usage.parse_state(str(ui_path))
        self.assertEqual(1, len(records))
        self.assertEqual("2026-12-21", records[0]["date"])
        self.assertTrue(records[0]["ts"].endswith("+08:00"))
        self.assertEqual(3, partial)
        self.assertEqual(before_missing + 2, cline_usage.MISSING_TIME_COUNT)

    def test_corrupt_json_and_cache_roundtrip(self):
        ts_ms = int(datetime(2026, 12, 20, 12, 0, 0, tzinfo=timezone.utc).timestamp() * 1000)
        _write_task(
            self.tasks_dir,
            "task-good",
            [
                {
                    "ts": ts_ms,
                    "type": "say",
                    "say": "api_req_started",
                    "text": json.dumps({"tokensIn": 40, "tokensOut": 10, "cacheReads": 5, "cacheWrites": 2}),
                }
            ],
        )
        bad_dir = self.tasks_dir / "task-bad"
        bad_dir.mkdir(parents=True, exist_ok=True)
        bad_file = bad_dir / "ui_messages.json"
        bad_file.write_text("{not valid json", encoding="utf-8")

        non_list_dir = self.tasks_dir / "task-dict"
        non_list_dir.mkdir(parents=True, exist_ok=True)
        (non_list_dir / "ui_messages.json").write_text('{"oops": true}', encoding="utf-8")

        with self.assertRaises(readers.CorruptSourceFile):
            cline_usage.parse_state(str(bad_file))

        report = {}
        cold = readers.read_all(sources=["cline"], use_cache=True, collection_report=report)
        self.assertEqual(1, len(cold))
        self.assertEqual(57, cold[0]["total"])
        self.assertEqual({"skipped": {"cline": {"parse_error": 2}}}, report)

        # Warm read uses cache for task-good and retries corrupt files (never cached).
        cache_data = json.loads((self.cache_dir / "records-v8.json").read_text(encoding="utf-8"))
        self.assertNotIn("cline::" + str(bad_file), cache_data)
        warm_report = {}
        warm = readers.read_all(sources=["cline"], use_cache=True, collection_report=warm_report)
        self.assertEqual(cold, warm)
        self.assertEqual({"skipped": {"cline": {"parse_error": 2}}}, warm_report)

    def test_invalid_token_values_sanitized_and_marked_uncertain(self):
        ts_ms = int(datetime(2026, 12, 20, 12, 0, 0, tzinfo=timezone.utc).timestamp() * 1000)
        ui_path = _write_task(
            self.tasks_dir,
            "task-invalid",
            [
                {
                    "ts": ts_ms,
                    "type": "say",
                    "say": "api_req_started",
                    "text": json.dumps({"tokensIn": -5, "tokensOut": 20}),
                }
            ],
        )
        records, partial = cline_usage.parse_state(str(ui_path))
        self.assertEqual(0, partial)
        self.assertEqual(1, len(records))
        rec = records[0]
        self.assertEqual(0, rec["total"])
        self.assertTrue(rec["billing"]["uncertain"])
        self.assertIn("invalid_input", rec["billing"]["reasons"])
        self.assertEqual([0, 0, 0, 0, 0], rec["billing"]["parts"])

    def test_hardening_empty_non_utf8_nan_bool_float_huge_ints_and_permissions(self):
        ts_ms = int(datetime(2026, 12, 20, 12, 0, 0, tzinfo=timezone.utc).timestamp() * 1000)

        # Empty file raises CorruptSourceFile (never cached as valid empty).
        empty_dir = self.tasks_dir / "task-empty"
        empty_dir.mkdir(parents=True, exist_ok=True)
        empty_ui = empty_dir / "ui_messages.json"
        empty_ui.write_bytes(b"")
        with self.assertRaises(readers.CorruptSourceFile):
            cline_usage.parse_state(str(empty_ui))

        # Huge integer literal (>4300 digits) in outer JSON raises CorruptSourceFile
        # on Python builds with int_max_str_digits (3.9.14+), and is tolerated cleanly
        # without OverflowError on older Python 3.9 builds.
        huge_dir = self.tasks_dir / "task-huge-outer"
        huge_dir.mkdir(parents=True, exist_ok=True)
        huge_ui = huge_dir / "ui_messages.json"
        huge_ui.write_text('[{"ts":' + ("9" * 4500) + ',"type":"say","say":"api_req_started","text":"{}"}]', encoding="utf-8")
        if hasattr(sys, "get_int_max_str_digits"):
            with self.assertRaises(readers.CorruptSourceFile):
                cline_usage.parse_state(str(huge_ui))
        else:
            recs, _ = cline_usage.parse_state(str(huge_ui))
            self.assertEqual([], recs)
            with mock.patch("tokens_cli.cline_usage.json.loads", side_effect=ValueError("int_max_str_digits")):
                with self.assertRaises(readers.CorruptSourceFile):
                    cline_usage.parse_state(str(huge_ui))

        # Truncated UTF-8 inside ignored text body, NaN/Infinity/bool/float/huge token,
        # huge int ts (10**400), and huge inner int (>4300 digits) are handled gracefully.
        mixed_dir = self.tasks_dir / "task-mixed"
        mixed_dir.mkdir(parents=True, exist_ok=True)
        mixed_ui = mixed_dir / "ui_messages.json"
        mixed_payload = (
            b'['
            b'{"ts":' + str(ts_ms).encode() + b',"type":"say","say":"text","text":"\xff\xfe"},'
            b'{"ts":' + str(ts_ms + 1).encode() + b',"type":"say","say":"api_req_started","text":"{\\"tokensIn\\": NaN, \\"tokensOut\\": 10}"},'
            b'{"ts":' + str(ts_ms + 2).encode() + b',"type":"say","say":"api_req_started","text":"{\\"tokensIn\\": Infinity, \\"tokensOut\\": 10}"},'
            b'{"ts":' + str(ts_ms + 3).encode() + b',"type":"say","say":"api_req_started","text":"{\\"tokensIn\\": true, \\"tokensOut\\": 10}"},'
            b'{"ts":' + str(ts_ms + 4).encode() + b',"type":"say","say":"api_req_started","text":"{\\"tokensIn\\": 1.5, \\"tokensOut\\": 10}"},'
            b'{"ts":' + str(ts_ms + 5).encode() + b',"type":"say","say":"api_req_started","text":"{\\"tokensIn\\": 9007199254740993, \\"tokensOut\\": 10}"},'
            b'{"ts":' + (b"9" * 400) + b',"type":"say","say":"api_req_started","text":"{\\"tokensIn\\": 10, \\"tokensOut\\": 5}"},'
            b'{"ts":' + str(ts_ms + 6).encode() + b',"type":"say","say":"api_req_started","text":"{\\"tokensIn\\": ' + (b"9" * 4500) + b', \\"tokensOut\\": 5}"},'
            b'{"ts":' + str(ts_ms + 7).encode() + b',"type":"say","say":"api_req_started","text":"{\\"tokensIn\\": 40, \\"tokensOut\\": 10}"}'
            b']'
        )
        mixed_ui.write_bytes(mixed_payload)

        records, partial = cline_usage.parse_state(str(mixed_ui))
        # On Python 3.9.14+ (int_max_str_digits), huge inner int fails JSON parse ->
        # 2 partial + 5 invalid-token records; on Python 3.9.13 it parses as an
        # out-of-range int -> 1 partial + 6 invalid-token records. Either way, 1 valid -> 50.
        has_int_limit = hasattr(sys, "get_int_max_str_digits")
        self.assertEqual(2 if has_int_limit else 1, partial)
        expected_invalid = 5 if has_int_limit else 6
        self.assertEqual(expected_invalid + 1, len(records))
        for rec in records[:expected_invalid]:
            self.assertEqual(0, rec["total"])
            self.assertTrue(rec["billing"]["uncertain"])
            self.assertIn("invalid_input", rec["billing"]["reasons"])
            self.assertEqual([0, 0, 0, 0, 0], rec["billing"]["parts"])
        self.assertEqual(50, records[-1]["total"])
        self.assertFalse(records[-1]["billing"]["uncertain"])

        # PermissionError reading one file in read_all skips that file cleanly without aborting.
        ok_ui = _write_task(
            self.tasks_dir,
            "task-ok-perm",
            [{"ts": ts_ms + 8, "type": "say", "say": "api_req_started", "text": json.dumps({"tokensIn": 15, "tokensOut": 5})}],
        )
        real_open = open

        def flaky_open(path, *args, **kwargs):
            if os.fspath(path) == str(mixed_ui):
                raise PermissionError("cannot read")
            return real_open(path, *args, **kwargs)

        report = {}
        with mock.patch("builtins.open", side_effect=flaky_open):
            all_recs = readers.read_all(sources=["cline"], use_cache=False, collection_report=report)
        self.assertEqual(1, len(all_recs))
        self.assertEqual(20, all_recs[0]["total"])
        self.assertEqual(1, report.get("skipped", {}).get("cline", {}).get("read_failed"))
        self.assertEqual(
            2 if has_int_limit else 1,
            report.get("skipped", {}).get("cline", {}).get("parse_error"),
        )
        self.assertTrue(ok_ui.exists())

    def test_quota_reports_honest_no_signal_and_no_duplicate_output(self):
        now = datetime(2026, 12, 20, 12, 0, 0, tzinfo=timezone.utc)
        report = quota.collect(sources=["cline"], use_cache=False, now=now)
        self.assertEqual("none", report["cline"]["kind"])
        self.assertFalse(report["cline"]["available"])
        self.assertEqual("no_local_quota_signal", report["cline"]["reason"])
        self.assertEqual(
            [
                {
                    "source": "cline",
                    "group": None,
                    "window": None,
                    "window_minutes": None,
                    "used_percent": None,
                    "resets_at": None,
                    "signal": "none",
                    "status": "unavailable",
                    "observed_at": None,
                    "reason": "no_local_quota_signal",
                }
            ],
            report["entries"],
        )
        # Default quota sources must NOT include cline (quota_supported=False).
        self.assertNotIn("cline", quota.DEFAULT_SOURCES)

        for lang, expected in (
            ("en", "Cline: no local quota signal"),
            ("zh", "Cline：该工具没有本地额度信号"),
        ):
            buf = io.StringIO()
            with mock.patch("sys.stdout", buf):
                quota.print_report(report, lang=lang)
            text = buf.getvalue()
            self.assertEqual(1, text.count(expected), text)

    def test_doctor_discovers_cline_tasks(self):
        ts_ms = int(datetime(2026, 12, 20, 12, 0, 0, tzinfo=timezone.utc).timestamp() * 1000)
        _write_task(
            self.tasks_dir,
            "task-doc",
            [
                {
                    "ts": ts_ms,
                    "type": "say",
                    "say": "api_req_started",
                    "text": json.dumps({"tokensIn": 100, "tokensOut": 20}),
                }
            ],
        )
        report = doctor.collect(sources=["cline"])
        src_rows = {row["source"]: row for row in report["sources"]}
        self.assertIn("cline", src_rows)
        self.assertTrue(src_rows["cline"]["exists"])
        self.assertEqual(1, src_rows["cline"]["files"])
        self.assertEqual(1, src_rows["cline"]["readable"])
        disc_rows = {row["source"]: row for row in report["discovery"]}
        self.assertTrue(disc_rows["cline"]["exists"])
        self.assertEqual(1, disc_rows["cline"]["files"])


class ClineRootInspectorTests(unittest.TestCase):
    def test_empty_defaults_and_privacy_contract_all_platforms(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake_home = Path(tmp) / "synthetic-alice"
            fake_xdg = Path(tmp) / "xdg-secret"
            for plat, env in (
                ("darwin", {}),
                ("linux", {"XDG_CONFIG_HOME": str(fake_xdg)}),
                ("win32", {"APPDATA": r"D:\SyntheticRoaming"}),
            ):
                home_arg = r"C:\SyntheticUser" if plat == "win32" else str(fake_home)
                report = cline_usage.inspect_cline_roots(
                    home=home_arg,
                    env=env,
                    platform_name=plat,
                )
                self.assertEqual(
                    {"configured_override", "roots", "summary"},
                    set(report.keys()),
                )
                self.assertFalse(report["configured_override"])
                self.assertEqual(27, len(report["roots"]))
                self.assertEqual(27, report["summary"]["total_candidates"])
                self.assertEqual(0, report["summary"]["existing_roots"])
                self.assertEqual(0, report["summary"]["unique_active_roots"])
                self.assertEqual(0, report["summary"]["deduped_roots"])
                self.assertEqual(0, report["summary"]["total_task_dirs"])

                expected_keys = {
                    "ide",
                    "extension",
                    "source_kind",
                    "exists",
                    "task_dir_count",
                    "deduped_duplicate",
                }
                for row in report["roots"]:
                    self.assertEqual(expected_keys, set(row.keys()))
                    self.assertEqual("ide", row["source_kind"])
                    self.assertIn(row["ide"], cline_usage.CLINE_EDITOR_DIRS)
                    self.assertIn(row["extension"], ("cline", "roo", "kilo"))
                    self.assertFalse(row["exists"])
                    self.assertEqual(0, row["task_dir_count"])
                    self.assertFalse(row["deduped_duplicate"])

                serialized = json.dumps(report, allow_nan=False)
                for forbidden in (
                    str(fake_home),
                    str(fake_xdg),
                    "synthetic-alice",
                    "xdg-secret",
                    "SyntheticUser",
                    "SyntheticRoaming",
                    "/Users/",
                    "/home/",
                    "C:\\",
                    "D:\\",
                ):
                    self.assertNotIn(forbidden, serialized)

    def test_deterministic_order_env_override_and_dedup_invariants(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake_home = root / "home-private"
            config_root = fake_home / ".config"

            def storage(editor: str, ext: str) -> Path:
                return config_root / editor / "User" / "globalStorage" / ext / "tasks"

            _write_task(storage("Code", "saoudrizwan.claude-dev"), "t1", [])
            _write_task(storage("Code", "saoudrizwan.claude-dev"), "t2", [])
            kiro_ui = _write_task(storage("Kiro", "rooveterinaryinc.roo-cline"), "t3", [])
            _write_task(
                storage("Antigravity", "kilocode.kilo-code"),
                "t4",
                [],
                history=[{"role": "user", "content": "SECRET_HISTORY"}],
            )
            # History-only directory without ui_messages.json must NOT be counted as a task dir.
            hist_only = storage("Trae", "saoudrizwan.claude-dev") / "hist-only"
            hist_only.mkdir(parents=True, exist_ok=True)
            (hist_only / "api_conversation_history.json").write_text("[]", encoding="utf-8")

            # Symlinked IDE root pointing to Code/cline must be flagged deduped_duplicate.
            dup_ide_link = storage("Positron", "kilocode.kilo-code")
            dup_ide_link.parent.mkdir(parents=True, exist_ok=True)
            symlink_ok = False
            try:
                os.symlink(storage("Code", "saoudrizwan.claude-dev"), dup_ide_link)
                symlink_ok = True
            except (OSError, NotImplementedError):
                symlink_ok = False

            # Hardlinked ui_messages.json inside a later distinct root (Trae comes after Kiro) must NOT double-count.
            hl_task = storage("Trae", "kilocode.kilo-code") / "hl-copy"
            hl_task.mkdir(parents=True, exist_ok=True)
            hl_ok = False
            try:
                os.link(kiro_ui, hl_task / "ui_messages.json")
                hl_ok = True
            except (OSError, NotImplementedError):
                hl_ok = False

            # Symlinked task subdir pointing back to its own root (loop) & symlinked ui_messages.json.
            loop_task = storage("Code", "saoudrizwan.claude-dev") / "self-loop"
            sym_ui_task = storage("Code", "saoudrizwan.claude-dev") / "sym-ui"
            sym_ui_task.mkdir(parents=True, exist_ok=True)
            try:
                os.symlink(storage("Code", "saoudrizwan.claude-dev"), loop_task)
                os.symlink(kiro_ui, sym_ui_task / "ui_messages.json")
            except (OSError, NotImplementedError):
                pass

            # Env override points to a custom dir and a duplicate alias of Code/cline.
            custom_dir = root / "env-custom-secret"
            _write_task(custom_dir, "env-task-1", [])
            is_win = sys.platform == "win32"
            test_platform = "win32" if is_win else "linux"
            env_sep = ";" if is_win else ":"
            env_map = {
                ("APPDATA" if is_win else "XDG_CONFIG_HOME"): str(config_root),
                "TOKENS_CLINE_DIR": env_sep.join(
                    [str(custom_dir), str(storage("Code", "saoudrizwan.claude-dev"))]
                ),
            }

            with mock.patch("builtins.open", side_effect=AssertionError("inspect_cline_roots must never open files")):
                report = cline_usage.inspect_cline_roots(
                    home=str(fake_home),
                    env=env_map,
                    platform_name=test_platform,
                )

            self.assertTrue(report["configured_override"])
            summary = report["summary"]
            self.assertEqual(29, len(report["roots"]))
            self.assertEqual(29, summary["total_candidates"])

            # Verify exact ordering: 2 env rows first, then 9 IDEs x 3 extensions.
            self.assertEqual(["env", "env"], [r["source_kind"] for r in report["roots"][:2]])
            ide_pairs = [(r["ide"], r["extension"]) for r in report["roots"][2:]]
            expected_pairs = [
                (ide, ext)
                for ide in cline_usage.CLINE_EDITOR_DIRS
                for ext in ("cline", "roo", "kilo")
            ]
            self.assertEqual(expected_pairs, ide_pairs)

            # Env entry 0 owns custom_dir (1 task); env entry 1 owns Code/cline (2 tasks).
            self.assertEqual(1, report["roots"][0]["task_dir_count"])
            self.assertFalse(report["roots"][0]["deduped_duplicate"])
            self.assertEqual(2, report["roots"][1]["task_dir_count"])
            self.assertFalse(report["roots"][1]["deduped_duplicate"])

            # Later IDE slot for Code/cline must be marked deduped_duplicate=True.
            code_cline = next(
                r for r in report["roots"] if r["source_kind"] == "ide" and r["ide"] == "Code" and r["extension"] == "cline"
            )
            self.assertTrue(code_cline["exists"])
            self.assertTrue(code_cline["deduped_duplicate"])
            self.assertEqual(0, code_cline["task_dir_count"])

            if symlink_ok:
                pos_kilo = next(
                    r for r in report["roots"] if r["ide"] == "Positron" and r["extension"] == "kilo"
                )
                self.assertTrue(pos_kilo["exists"])
                self.assertTrue(pos_kilo["deduped_duplicate"])
                self.assertEqual(0, pos_kilo["task_dir_count"])

            if hl_ok:
                trae_kilo = next(
                    r for r in report["roots"] if r["ide"] == "Trae" and r["extension"] == "kilo"
                )
                self.assertTrue(trae_kilo["exists"])
                self.assertFalse(trae_kilo["deduped_duplicate"])
                self.assertEqual(0, trae_kilo["task_dir_count"])

            # Summary invariants hold strictly.
            self.assertEqual(5, summary["total_task_dirs"])
            self.assertEqual(
                summary["existing_roots"],
                summary["unique_active_roots"] + summary["deduped_roots"],
            )
            self.assertEqual(
                summary["existing_roots"],
                sum(v["existing_roots"] for v in summary["by_ide"].values()),
            )
            self.assertEqual(
                summary["unique_active_roots"],
                sum(v["unique_active_roots"] for v in summary["by_ide"].values()),
            )
            self.assertEqual(
                summary["total_task_dirs"],
                sum(v["task_dirs"] for v in summary["by_ide"].values()),
            )
            self.assertEqual(
                summary["total_task_dirs"],
                sum(v["task_dirs"] for v in summary["by_extension"].values()),
            )
            self.assertEqual(
                summary["unique_active_roots"],
                sum(v["unique_active_roots"] for v in summary["by_extension"].values()),
            )

            # Strict privacy & JSON contract.
            serialized = json.dumps(report, allow_nan=False)
            for forbidden in (
                str(root),
                "home-private",
                "env-custom-secret",
                "SECRET_HISTORY",
                "/Users/",
                "/home/",
                "C:\\",
            ):
                self.assertNotIn(forbidden, serialized)

    def test_symlink_loop_dangling_and_permission_errors_degrade_safely(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            loop_a = root / "loop-a"
            loop_b = root / "loop-b"
            dangling = root / "dangling"
            denied = root / "denied"
            denied.mkdir()
            reg_file = root / "not-a-dir"
            reg_file.write_text("x", encoding="utf-8")

            try:
                os.symlink(loop_b, loop_a)
                os.symlink(loop_a, loop_b)
                os.symlink(root / "does-not-exist", dangling)
            except (OSError, NotImplementedError):
                pass

            env_val = os.pathsep.join(
                [str(loop_a), str(dangling), str(denied), str(reg_file), "bad\x00path"]
            )
            real_scandir = os.scandir

            def flaky_scandir(path="."):
                if os.fspath(path) == str(denied):
                    raise PermissionError("access denied")
                return real_scandir(path)

            with mock.patch("os.scandir", side_effect=flaky_scandir):
                report = cline_usage.inspect_cline_roots(
                    home=str(root / "empty-home"),
                    env={"TOKENS_CLINE_DIR": env_val},
                )

            self.assertTrue(report["configured_override"])
            env_rows = [r for r in report["roots"] if r["source_kind"] == "env"]
            self.assertEqual(5, len(env_rows))
            # loop_a, dangling, reg_file, bad\x00path -> exists=False
            for idx in (0, 1, 3, 4):
                self.assertFalse(env_rows[idx]["exists"])
                self.assertEqual(0, env_rows[idx]["task_dir_count"])
                self.assertFalse(env_rows[idx]["deduped_duplicate"])
            # denied -> exists=True, safely degrades to task_dir_count=0
            self.assertTrue(env_rows[2]["exists"])
            self.assertEqual(0, env_rows[2]["task_dir_count"])
            self.assertFalse(env_rows[2]["deduped_duplicate"])

            # Verify valid JSON output with no leaked paths.
            serialized = json.dumps(report, allow_nan=False)
            self.assertNotIn(str(root), serialized)
            self.assertNotIn("loop-a", serialized)
            self.assertNotIn("dangling", serialized)

    def test_windows_override_separator_and_separator_only(self):
        sep_only = cline_usage.inspect_cline_roots(
            home=r"C:\SyntheticUser",
            env={"TOKENS_CLINE_DIR": ";;;   ;"},
            platform_name="win32",
        )
        self.assertFalse(sep_only["configured_override"])
        self.assertEqual(27, sep_only["summary"]["total_candidates"])

        multi = cline_usage.inspect_cline_roots(
            home=r"C:\SyntheticUser",
            env={"TOKENS_CLINE_DIR": r"D:\one;D:\two;   "},
            platform_name="win32",
        )
        self.assertTrue(multi["configured_override"])
        self.assertEqual(29, multi["summary"]["total_candidates"])
        self.assertEqual(["env", "env"], [r["source_kind"] for r in multi["roots"][:2]])
        serialized = json.dumps(multi, allow_nan=False)
        self.assertNotIn(r"D:\one", serialized)
        self.assertNotIn(r"C:\SyntheticUser", serialized)


class TestClineUsageFastPath(unittest.TestCase):
    def test_lazy_import_isolated_empty_home(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = {
                "HOME": tmp,
                "USERPROFILE": tmp,
                "PYTHONPATH": str(ROOT / "src"),
                "PATH": os.environ.get("PATH", ""),
            }
            for hint in ("SystemRoot", "PATHEXT"):
                if hint in os.environ:
                    env[hint] = os.environ[hint]
            code = (
                "import sys\n"
                "import tokens_cli.config\n"
                "before = set(sys.modules)\n"
                "import tokens_cli.cline_usage as m\n"
                "forbidden = ('urllib.request', 'http.client', 'ssl', 'socket', "
                "'concurrent.futures', 'decimal', 'sqlite3', 'tokens_cli.readers')\n"
                "loaded = [name for name in forbidden if name in sys.modules and name not in before]\n"
                "assert not loaded, f'eagerly imported: {loaded}'\n"
                "assert m.readers is sys.modules['tokens_cli.readers']\n"
                "assert m.__dict__['readers'] is m.readers\n"
            )
            proc = subprocess.run(
                [sys.executable, "-c", code],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(0, proc.returncode, proc.stderr or proc.stdout)

    def test_prefilter_skips_noise_and_handles_unicode_and_corrupt(self):
        ts_ms = int(datetime(2026, 12, 20, 12, 0, 0, tzinfo=timezone.utc).timestamp() * 1000)
        with tempfile.TemporaryDirectory() as tmp:
            task_noise = Path(tmp) / "task-noise"
            task_noise.mkdir()
            noise_ui = task_noise / "ui_messages.json"
            noise_ui.write_text(
                json.dumps(
                    [{"ts": ts_ms + i, "type": "say", "say": "text", "text": "y" * 200} for i in range(10)]
                ),
                encoding="utf-8",
            )
            self.assertEqual(([], 0), cline_usage.parse_state(str(noise_ui)))

            # Empty JSON array skips json.loads cleanly.
            empty_arr = task_noise / "empty_arr.json"
            empty_arr.write_text("[]\n", encoding="utf-8")
            with mock.patch("tokens_cli.cline_usage.json.loads", side_effect=AssertionError("should skip")):
                self.assertEqual(([], 0), cline_usage.parse_state(str(empty_arr)))

            # Non-dict items inside a noise-only array still count toward partial.
            nondict_arr = task_noise / "nondict.json"
            nondict_arr.write_text(json.dumps(["x" * 100, 42, {"type": "say", "say": "text"}]), encoding="utf-8")
            self.assertEqual(([], 2), cline_usage.parse_state(str(nondict_arr)))

            # Long (>=64 bytes) corrupt JSON array still raises CorruptSourceFile.
            long_bad = task_noise / "long_bad.json"
            long_bad.write_text("[" + ("corrupt " * 20) + "]", encoding="utf-8")
            with self.assertRaises(readers.CorruptSourceFile):
                cline_usage.parse_state(str(long_bad))

            # Unicode-escaped api_req_started must parse usage normally.
            task_esc = Path(tmp) / "task-esc"
            task_esc.mkdir()
            esc_ui = task_esc / "ui_messages.json"
            esc_ui.write_text(
                '[{"ts":' + str(ts_ms) + ',"type":"say","say":"api_req_start\\u0065d",'
                '"text":"{\\"tokensIn\\":30,\\"tokensOut\\":10,\\"model\\":\\"gpt-5.1\\"}"}]',
                encoding="utf-8",
            )
            records, partial = cline_usage.parse_state(str(esc_ui))
            self.assertEqual(0, partial)
            self.assertEqual(1, len(records))
            self.assertEqual(40, records[0]["total"])
            self.assertEqual("gpt-5.1", records[0]["model"])

            # Short corrupt array still raises CorruptSourceFile.
            short_bad = task_esc / "short_bad.json"
            short_bad.write_text("[bad]", encoding="utf-8")
            with self.assertRaises(readers.CorruptSourceFile):
                cline_usage.parse_state(str(short_bad))


if __name__ == "__main__":
    unittest.main()
