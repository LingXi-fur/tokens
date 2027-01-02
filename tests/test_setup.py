from __future__ import annotations

from tests import _hermetic  # noqa: F401

import contextlib
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tokens_cli import cli, config, doctor, setup_cli


ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
_REAL_SHUTIL_WHICH = shutil.which


class SetupClaudeStatuslineTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="tokens-setup-test-")
        self.addCleanup(self._tmp.cleanup)
        self.fake_home = Path(self._tmp.name) / "home"
        self.fake_home.mkdir()
        self.claude_dir = self.fake_home / ".claude"
        self.settings_file = self.claude_dir / "settings.json"
        self.projects_dir = self.claude_dir / "projects"

        # Route doctor.claude_settings_path() into the isolated temp directory.
        patcher = mock.patch.object(config, "CLAUDE_PROJECTS", str(self.projects_dir))
        patcher.start()
        self.addCleanup(patcher.stop)

    def _run_cli(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                rc = cli.main(argv)
            except SystemExit as exc:
                rc = exc.code
        return rc, out.getvalue(), err.getvalue()

    def _assert_private_mode(self, path):
        if os.name == "posix":
            mode = stat.S_IMODE(os.stat(path).st_mode)
            self.assertEqual(0o600, mode, f"expected 0600 on {path}, got {oct(mode)}")

    def test_fresh_install_creates_dir_and_config_and_doctor_sees_it(self):
        self.assertFalse(self.settings_file.exists())
        rc, stdout, stderr = self._run_cli(["setup", "claude-statusline", "--lang", "en"])
        self.assertEqual(0, rc, stderr)
        self.assertEqual("", stderr)
        self.assertIn(str(self.settings_file), stdout)
        self.assertIn("tokens doctor", stdout)

        self.assertTrue(self.settings_file.is_file())
        self._assert_private_mode(self.settings_file)
        data = json.loads(self.settings_file.read_text(encoding="utf-8"))
        self.assertEqual(
            {"statusLine": {"type": "command", "command": setup_cli.DEFAULT_COMMAND}},
            data,
        )
        # Ensure formatted JSON with 2-space indent + trailing newline.
        raw = self.settings_file.read_text(encoding="utf-8")
        self.assertTrue(raw.endswith("\n"))
        self.assertEqual(json.dumps(data, ensure_ascii=False, indent=2) + "\n", raw)

        # No backup created for a fresh file.
        backups = list(self.claude_dir.glob("settings.json.bak.*"))
        self.assertEqual([], backups)

        # Integration check: doctor.claude_quota_signal() sees configured=True.
        signal = doctor.claude_quota_signal()
        self.assertTrue(signal["configured"])
        self.assertEqual("ok", signal["settings_status"])
        self.assertIn(signal["state"], ("configured_waiting", "connected"))

    def test_idempotent_rerun_is_noop_without_backup(self):
        rc1, _, _ = self._run_cli(["setup", "claude-statusline", "--lang", "en"])
        self.assertEqual(0, rc1)
        original = self.settings_file.read_text(encoding="utf-8")

        rc2, stdout, stderr = self._run_cli(["setup", "claude-statusline", "--json"])
        self.assertEqual(0, rc2, stderr)
        payload = json.loads(stdout)
        self.assertEqual("install", payload["action"])
        self.assertEqual("already_configured", payload["state"])
        self.assertFalse(payload["changed"])
        self.assertFalse(payload["would_change"])
        self.assertIsNone(payload["backup_path"])
        self.assertEqual(original, self.settings_file.read_text(encoding="utf-8"))
        self.assertEqual([], list(self.claude_dir.glob("settings.json.bak.*")))

    def test_idempotent_rerun_preserves_tokens_command_with_extra_flags(self):
        self.claude_dir.mkdir(parents=True)
        existing = {
            "theme": "dark",
            "statusLine": {
                "type": "command",
                "command": "tokens line --stdin-session --lang zh",
            },
        }
        self.settings_file.write_text(json.dumps(existing, indent=2) + "\n", encoding="utf-8")

        rc, stdout, stderr = self._run_cli(["setup", "claude-statusline", "--json"])
        self.assertEqual(0, rc, stderr)
        payload = json.loads(stdout)
        self.assertEqual("already_configured", payload["state"])
        self.assertFalse(payload["changed"])
        self.assertEqual(existing, json.loads(self.settings_file.read_text(encoding="utf-8")))

    def test_dry_run_makes_zero_writes_on_missing_and_existing_files(self):
        rc, stdout, stderr = self._run_cli(["setup", "claude-statusline", "--dry-run", "--lang", "en"])
        self.assertEqual(0, rc, stderr)
        self.assertIn("[dry-run]", stdout)
        self.assertIn('"statusLine"', stdout)
        self.assertIn("tokens line --stdin-session", stdout)
        self.assertFalse(self.claude_dir.exists())
        self.assertFalse(self.settings_file.exists())

        # Existing tokens-managed file dry-run uninstall does not touch disk.
        self.claude_dir.mkdir(parents=True)
        content = json.dumps(
            {
                "keep": True,
                "statusLine": {"type": "command", "command": setup_cli.DEFAULT_COMMAND},
            },
            indent=2,
        ) + "\n"
        self.settings_file.write_text(content, encoding="utf-8")
        rc2, stdout2, stderr2 = self._run_cli(
            ["setup", "claude-statusline", "--uninstall", "--dry-run", "--json"]
        )
        self.assertEqual(0, rc2, stderr2)
        payload = json.loads(stdout2)
        self.assertEqual("would_uninstall", payload["state"])
        self.assertTrue(payload["dry_run"])
        self.assertFalse(payload["changed"])
        self.assertTrue(payload["would_change"])
        self.assertIsNone(payload["backup_path"])
        self.assertEqual(content, self.settings_file.read_text(encoding="utf-8"))
        self.assertEqual([], list(self.claude_dir.glob("settings.json.bak.*")))

    def test_refuses_custom_statusline_without_force(self):
        self.claude_dir.mkdir(parents=True)
        custom = {
            "model": "sonnet",
            "statusLine": {"type": "command", "command": "my-custom-statusline"},
        }
        raw = json.dumps(custom, indent=2) + "\n"
        self.settings_file.write_text(raw, encoding="utf-8")

        rc, stdout, stderr = self._run_cli(["setup", "claude-statusline", "--lang", "en"])
        self.assertEqual(1, rc)
        self.assertEqual("", stdout)
        self.assertIn("my-custom-statusline", stderr)
        self.assertIn("--force", stderr)
        self.assertEqual(raw, self.settings_file.read_text(encoding="utf-8"))
        self.assertEqual([], list(self.claude_dir.glob("settings.json.bak.*")))

        # Chinese error message and JSON refusal mode.
        rc_zh, _, stderr_zh = self._run_cli(["setup", "claude-statusline", "--lang", "zh"])
        self.assertEqual(1, rc_zh)
        self.assertIn("拒绝覆盖", stderr_zh)
        self.assertIn("--force", stderr_zh)

        rc_json, stdout_json, stderr_json = self._run_cli(
            ["setup", "claude-statusline", "--json", "--lang", "en"]
        )
        self.assertEqual(1, rc_json)
        self.assertEqual("", stderr_json)
        payload = json.loads(stdout_json)
        self.assertEqual("conflict", payload["state"])
        self.assertFalse(payload["changed"])
        self.assertEqual("my-custom-statusline", payload["previous_command"])

    def test_force_backs_up_existing_file_and_preserves_other_keys(self):
        self.claude_dir.mkdir(parents=True)
        custom = {
            "permissions": {"allow": ["Read"]},
            "nested": {"a": 1, "b": "中文"},
            "statusLine": {"type": "command", "command": "other-tool-line"},
        }
        original_raw = json.dumps(custom, ensure_ascii=False, indent=2) + "\n"
        self.settings_file.write_text(original_raw, encoding="utf-8")

        rc, stdout, stderr = self._run_cli(
            ["setup", "claude-statusline", "--force", "--json", "--lang", "zh"]
        )
        self.assertEqual(0, rc, stderr)
        payload = json.loads(stdout)
        self.assertEqual("installed", payload["state"])
        self.assertTrue(payload["changed"])
        self.assertTrue(payload["forced"])
        self.assertEqual("other-tool-line", payload["previous_command"])

        backup = Path(payload["backup_path"])
        self.assertTrue(backup.is_file())
        self.assertIn("settings.json.bak.", backup.name)
        self.assertEqual(original_raw, backup.read_text(encoding="utf-8"))
        self._assert_private_mode(backup)

        updated = json.loads(self.settings_file.read_text(encoding="utf-8"))
        self.assertEqual(custom["permissions"], updated["permissions"])
        self.assertEqual(custom["nested"], updated["nested"])
        self.assertEqual(
            {"type": "command", "command": setup_cli.DEFAULT_COMMAND},
            updated["statusLine"],
        )
        self._assert_private_mode(self.settings_file)

    def test_backup_collision_appends_suffix_instead_of_overwriting(self):
        self.claude_dir.mkdir(parents=True)
        self.settings_file.write_text('{"a": 1}\n', encoding="utf-8")
        fixed_stamp = "20261222T000000Z"
        first_backup = Path(f"{self.settings_file}.bak.{fixed_stamp}")
        first_backup.write_text('{"old_backup": true}\n', encoding="utf-8")

        code, payload = setup_cli.plan_claude_statusline(
            path=str(self.settings_file),
            stamp=fixed_stamp,
        )
        self.assertEqual(0, code)
        second_backup = Path(payload["backup_path"])
        self.assertEqual(f"{self.settings_file}.bak.{fixed_stamp}-1", str(second_backup))
        self.assertEqual('{"old_backup": true}\n', first_backup.read_text(encoding="utf-8"))
        self.assertEqual('{"a": 1}\n', second_backup.read_text(encoding="utf-8"))

    def test_refuses_invalid_json_and_non_object_json(self):
        self.claude_dir.mkdir(parents=True)
        corrupt = "{broken json"
        self.settings_file.write_text(corrupt, encoding="utf-8")

        for extra in ([], ["--force"], ["--uninstall"], ["--dry-run"]):
            with self.subTest(extra=extra):
                rc, _, stderr = self._run_cli(["setup", "claude-statusline", *extra, "--lang", "zh"])
                self.assertEqual(1, rc)
                self.assertIn("JSON", stderr)
                self.assertEqual(corrupt, self.settings_file.read_text(encoding="utf-8"))

        # Top-level array must also be refused.
        self.settings_file.write_text("[1, 2, 3]\n", encoding="utf-8")
        rc_arr, stdout_arr, _ = self._run_cli(["setup", "claude-statusline", "--json"])
        self.assertEqual(1, rc_arr)
        payload = json.loads(stdout_arr)
        self.assertEqual("invalid_settings", payload["state"])
        self.assertEqual("[1, 2, 3]\n", self.settings_file.read_text(encoding="utf-8"))

    def test_uninstall_removes_only_tokens_managed_entry_and_creates_backup(self):
        # Missing file -> clean no-op.
        rc_missing, stdout_missing, stderr_missing = self._run_cli(
            ["setup", "claude-statusline", "--uninstall", "--lang", "en"]
        )
        self.assertEqual(0, rc_missing, stderr_missing)
        self.assertIn("Nothing to uninstall", stdout_missing)

        # File without statusLine -> clean no-op.
        self.claude_dir.mkdir(parents=True)
        self.settings_file.write_text('{"keep": 1}\n', encoding="utf-8")
        rc_none, stdout_none, _ = self._run_cli(
            ["setup", "claude-statusline", "--uninstall", "--json"]
        )
        self.assertEqual(0, rc_none)
        self.assertEqual("not_configured", json.loads(stdout_none)["state"])

        # Custom statusLine owned by another tool -> left untouched.
        custom = {"keep": 1, "statusLine": {"type": "command", "command": "other-line"}}
        custom_raw = json.dumps(custom, indent=2) + "\n"
        self.settings_file.write_text(custom_raw, encoding="utf-8")
        rc_ext, stdout_ext, _ = self._run_cli(
            ["setup", "claude-statusline", "--uninstall", "--force", "--json"]
        )
        self.assertEqual(0, rc_ext)
        ext_payload = json.loads(stdout_ext)
        self.assertEqual("external_statusline", ext_payload["state"])
        self.assertFalse(ext_payload["changed"])
        self.assertEqual(custom_raw, self.settings_file.read_text(encoding="utf-8"))

        # Tokens-managed statusLine -> backed up and removed, other keys preserved.
        managed = {
            "keep": 1,
            "env": {"FOO": "bar"},
            "statusLine": {"type": "command", "command": "tokens line --stdin-session"},
        }
        managed_raw = json.dumps(managed, indent=2) + "\n"
        self.settings_file.write_text(managed_raw, encoding="utf-8")
        rc_rm, stdout_rm, stderr_rm = self._run_cli(
            ["setup", "claude-statusline", "--uninstall", "--json", "--lang", "zh"]
        )
        self.assertEqual(0, rc_rm, stderr_rm)
        rm_payload = json.loads(stdout_rm)
        self.assertEqual("uninstalled", rm_payload["state"])
        self.assertTrue(rm_payload["changed"])
        backup = Path(rm_payload["backup_path"])
        self.assertTrue(backup.is_file())
        self.assertEqual(managed_raw, backup.read_text(encoding="utf-8"))
        self._assert_private_mode(backup)

        after = json.loads(self.settings_file.read_text(encoding="utf-8"))
        self.assertNotIn("statusLine", after)
        self.assertEqual({"keep": 1, "env": {"FOO": "bar"}}, after)
        self.assertFalse(doctor.claude_quota_signal()["configured"])

    def test_custom_command_override_and_validation(self):
        custom_cmd = "/opt/tools/tokens line --stdin-session --port 9001"
        rc, stdout, stderr = self._run_cli(
            ["setup", "claude-statusline", "--command", custom_cmd, "--json"]
        )
        self.assertEqual(0, rc, stderr)
        payload = json.loads(stdout)
        self.assertEqual("installed", payload["state"])
        self.assertEqual(custom_cmd, payload["command"])
        data = json.loads(self.settings_file.read_text(encoding="utf-8"))
        self.assertEqual(custom_cmd, data["statusLine"]["command"])
        self.assertTrue(doctor.claude_quota_signal()["configured"])

        # Empty or newline command rejected with exit code 2.
        for bad in ("", "   ", "tokens line\n--stdin-session"):
            with self.subTest(bad=bad):
                rc_bad, _, err_bad = self._run_cli(
                    ["setup", "claude-statusline", "--command", bad, "--lang", "zh"]
                )
                self.assertEqual(2, rc_bad)
                self.assertIn("--command", err_bad)

    def test_zh_output_and_scoped_help_in_en_and_zh(self):
        rc_en, out_en, _ = self._run_cli(["setup", "--help"])
        self.assertEqual(0, rc_en)
        for target in (
            "claude-statusline", "starship", "tmux",
            "mcp-claude", "mcp-cursor", "mcp-codex", "mcp-gemini", "mcp-windsurf",
            "mcp-claude-desktop", "mcp-opencode", "mcp-cline", "mcp-roo", "mcp-antigravity",
            "swiftbar", "raycast", "sketchybar", "waybar",
        ):
            self.assertIn(target, out_en)
        self.assertIn("Examples:", out_en)

        rc_zh, out_zh, _ = self._run_cli(["setup", "--help", "--lang", "zh"])
        self.assertEqual(0, rc_zh)
        self.assertIn("示例", out_zh)
        for target in (
            "claude-statusline", "starship", "tmux",
            "mcp-claude", "mcp-cursor", "mcp-codex", "mcp-gemini", "mcp-windsurf",
            "mcp-claude-desktop", "mcp-opencode", "mcp-cline", "mcp-roo", "mcp-antigravity",
            "swiftbar", "raycast", "sketchybar", "waybar",
        ):
            self.assertIn(target, out_zh)

        rc_sub_en, out_sub_en, _ = self._run_cli(["setup", "claude-statusline", "--help"])
        self.assertEqual(0, rc_sub_en)
        for flag in ("--dry-run", "--uninstall", "--force", "--command", "--json", "--lang"):
            self.assertIn(flag, out_sub_en)

        rc_sub_zh, out_sub_zh, _ = self._run_cli(
            ["setup", "claude-statusline", "--help", "--lang", "zh"]
        )
        self.assertEqual(0, rc_sub_zh)
        self.assertIn("演练", out_sub_zh)
        self.assertIn("示例", out_sub_zh)

        # Chinese install output.
        rc_inst, out_inst, _ = self._run_cli(["setup", "claude-statusline", "--lang", "zh"])
        self.assertEqual(0, rc_inst)
        self.assertIn("已", out_inst)
        self.assertIn("tokens doctor", out_inst)

    def test_honors_claude_config_dir_in_fresh_process(self):
        custom_cfg = Path(self._tmp.name) / "custom-claude-cfg"
        env = {
            "HOME": str(self.fake_home),
            "USERPROFILE": str(self.fake_home),
            "CLAUDE_CONFIG_DIR": str(custom_cfg),
            "PYTHONPATH": str(SRC),
            "TZ": "UTC",
            "LANG": "C.UTF-8",
            "LC_ALL": "C.UTF-8",
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        }
        if "SystemRoot" in os.environ:
            env["SystemRoot"] = os.environ["SystemRoot"]
        proc = subprocess.run(
            [sys.executable, "-m", "tokens_cli", "setup", "claude-statusline", "--json"],
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(0, proc.returncode, proc.stderr)
        payload = json.loads(proc.stdout)
        expected_path = custom_cfg / "settings.json"
        self.assertEqual(str(expected_path), payload["path"])
        self.assertTrue(expected_path.is_file())
        self.assertFalse(self.settings_file.exists())

    def test_cli_fast_path_registers_setup_lazily(self):
        self.assertIn("setup", cli.RANGES)
        self.assertEqual(".setup_cli", cli._LAZY_MODULES["setup_cli"])
        code = (
            "import sys\n"
            "from tokens_cli import cli\n"
            "assert 'tokens_cli.setup_cli' not in sys.modules\n"
            "try:\n"
            "    cli.main(['setup', '--help'])\n"
            "except SystemExit as e:\n"
            "    assert e.code == 0\n"
            "heavy = [m for m in ('tokens_cli.readers', 'tokens_cli.outcomes', "
            "'tokens_cli.report_dashboard', 'tokens_cli.doctor') if m in sys.modules]\n"
            "assert 'tokens_cli.setup_cli' in sys.modules and not heavy, heavy\n"
        )
        env = {
            "HOME": str(self.fake_home),
            "PYTHONPATH": str(SRC),
            "TZ": "UTC",
            "LANG": "C.UTF-8",
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        }
        if "SystemRoot" in os.environ:
            env["SystemRoot"] = os.environ["SystemRoot"]
        proc = subprocess.run(
            [sys.executable, "-c", code],
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(0, proc.returncode, proc.stderr + proc.stdout)

    def test_abbreviated_flag_before_setup_routes_without_scanning_logs(self):
        rc, _, stderr = self._run_cli(["--la", "zh", "setup"])
        self.assertEqual(2, rc)
        self.assertIn("tokens setup", stderr)


def _read_exact(path):
    with open(path, "r", encoding="utf-8", newline="") as handle:
        return handle.read()


def _subprocess_env(fake_home, extra=None):
    env = os.environ.copy()
    env.update({
        "HOME": str(fake_home),
        "USERPROFILE": str(fake_home),
        "PYTHONPATH": str(SRC),
        "TZ": "UTC",
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
    })
    env.pop("STARSHIP_CONFIG", None)
    env.pop("TOKENS_TMUX_CONF", None)
    env.pop("TOKENS_CLAUDE_MCP_CONFIG", None)
    env.pop("CLAUDE_CONFIG_DIR", None)
    env.pop("TOKENS_CURSOR_MCP_CONFIG", None)
    env.pop("TOKENS_CODEX_CONFIG", None)
    env.pop("CODEX_HOME", None)
    env.pop("TOKENS_GEMINI_SETTINGS", None)
    env.pop("TOKENS_WINDSURF_MCP_CONFIG", None)
    env.pop("TOKENS_ANTIGRAVITY_MCP_CONFIG", None)
    env.pop("TOKENS_SWIFTBAR_DIR", None)
    env.pop("TOKENS_RAYCAST_DIR", None)
    env.pop("TOKENS_SKETCHYBAR_DIR", None)
    env.pop("TOKENS_WAYBAR_DIR", None)
    env.pop("XDG_CONFIG_HOME", None)
    if extra:
        env.update(extra)
    return env


class SetupStarshipTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="tokens-setup-starship-")
        self.addCleanup(self._tmp.cleanup)
        self.fake_home = Path(self._tmp.name) / "home"
        self.fake_home.mkdir()
        self.config_file = self.fake_home / ".config" / "starship.toml"
        env_patch = mock.patch.dict(os.environ, {"STARSHIP_CONFIG": str(self.config_file)})
        env_patch.start()
        self.addCleanup(env_patch.stop)

    def _run_cli(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                rc = cli.main(argv)
            except SystemExit as exc:
                rc = exc.code
        return rc, out.getvalue(), err.getvalue()

    def _parse_toml(self, text):
        if sys.version_info >= (3, 11):
            import tomllib
            return tomllib.loads(text)
        return None

    def test_fresh_install_creates_dirs_and_valid_toml_block(self):
        self.assertFalse(self.config_file.exists())
        rc, stdout, stderr = self._run_cli(["setup", "starship", "--lang", "en"])
        self.assertEqual(0, rc, stderr)
        self.assertEqual("", stderr)
        self.assertIn(str(self.config_file), stdout)
        self.assertIn("starship prompt", stdout)
        self.assertTrue(self.config_file.is_file())
        raw = self.config_file.read_text(encoding="utf-8")
        self.assertIn(setup_cli.STARSHIP_MARKER_START, raw)
        self.assertIn(setup_cli.STARSHIP_MARKER_END, raw)
        self.assertIn("[custom.tokens]", raw)
        self.assertIn('command = "tokens line"', raw)
        self.assertIn('when = "command -v tokens >/dev/null 2>&1"', raw)
        self.assertIn('format = "[$output]($style) "', raw)
        self.assertIn('style = "dimmed white"', raw)
        self.assertIn('shell = ["sh", "-c"]', raw)
        self.assertEqual([], list(self.config_file.parent.glob("starship.toml.bak.*")))

        parsed = self._parse_toml(raw)
        if parsed is not None:
            self.assertEqual("tokens line", parsed["custom"]["tokens"]["command"])
            self.assertEqual(["sh", "-c"], parsed["custom"]["tokens"]["shell"])

    def test_existing_file_preserved_byte_for_byte_and_backed_up_with_mode(self):
        self.config_file.parent.mkdir(parents=True)
        original = (
            "# User starship config\n"
            'format = "$directory$character"\n'
            "\n"
            "[directory]\n"
            'style = "bold cyan"  # keep trailing comment\n'
        )
        self.config_file.write_bytes(original.encode("utf-8"))
        if os.name == "posix":
            os.chmod(self.config_file, 0o640)

        rc, stdout, stderr = self._run_cli(["setup", "starship", "--json", "--lang", "en"])
        self.assertEqual(0, rc, stderr)
        payload = json.loads(stdout)
        self.assertEqual("starship", payload["target"])
        self.assertEqual("install", payload["action"])
        self.assertEqual("installed", payload["state"])
        self.assertTrue(payload["changed"])
        self.assertTrue(payload["settings_exists"])
        backup = Path(payload["backup_path"])
        self.assertTrue(backup.is_file())
        self.assertEqual(original, _read_exact(backup))
        if os.name == "posix":
            self.assertEqual(0o600, stat.S_IMODE(os.stat(backup).st_mode))
            self.assertEqual(0o640, stat.S_IMODE(os.stat(self.config_file).st_mode))

        updated = _read_exact(self.config_file)
        self.assertTrue(updated.startswith(original))
        parsed = self._parse_toml(updated)
        if parsed is not None:
            self.assertEqual("bold cyan", parsed["directory"]["style"])
            self.assertEqual("tokens line", parsed["custom"]["tokens"]["command"])

    def test_idempotent_rerun_and_uninstall_round_trip(self):
        self.config_file.parent.mkdir(parents=True)
        original = 'add_newline = false\n\n[character]\nsuccess_symbol = "[>](green)"\n'
        self.config_file.write_bytes(original.encode("utf-8"))

        rc1, _, err1 = self._run_cli(["setup", "starship", "--lang", "en"])
        self.assertEqual(0, rc1, err1)
        after_install = _read_exact(self.config_file)
        backups_after_install = list(self.config_file.parent.glob("starship.toml.bak.*"))
        self.assertEqual(1, len(backups_after_install))

        rc2, out2, err2 = self._run_cli(["setup", "starship", "--json"])
        self.assertEqual(0, rc2, err2)
        p2 = json.loads(out2)
        self.assertEqual("already_configured", p2["state"])
        self.assertFalse(p2["changed"])
        self.assertIsNone(p2["backup_path"])
        self.assertEqual(after_install, _read_exact(self.config_file))
        self.assertEqual(1, len(list(self.config_file.parent.glob("starship.toml.bak.*"))))

        rc3, out3, err3 = self._run_cli(
            ["setup", "starship", "--uninstall", "--json", "--lang", "zh"]
        )
        self.assertEqual(0, rc3, err3)
        p3 = json.loads(out3)
        self.assertEqual("uninstall", p3["action"])
        self.assertEqual("uninstalled", p3["state"])
        self.assertTrue(p3["changed"])
        self.assertTrue(Path(p3["backup_path"]).is_file())
        self.assertEqual(original, _read_exact(self.config_file))

    def test_crlf_line_endings_preserved_on_install_and_uninstall(self):
        self.config_file.parent.mkdir(parents=True)
        original = "# crlf config\r\nadd_newline = false\r\n"
        self.config_file.write_bytes(original.encode("utf-8"))

        rc, _, err = self._run_cli(["setup", "starship"])
        self.assertEqual(0, rc, err)
        installed = _read_exact(self.config_file)
        self.assertTrue(installed.startswith(original))
        self.assertNotIn("\n", installed.replace("\r\n", ""))

        rc_id, out_id, _ = self._run_cli(["setup", "starship", "--json"])
        self.assertEqual(0, rc_id)
        self.assertEqual("already_configured", json.loads(out_id)["state"])

        rc_u, _, err_u = self._run_cli(["setup", "starship", "--uninstall"])
        self.assertEqual(0, rc_u, err_u)
        self.assertEqual(original, _read_exact(self.config_file))

    def test_dry_run_and_print_make_zero_writes(self):
        rc_p, out_p, err_p = self._run_cli(["setup", "starship", "--print"])
        self.assertEqual(0, rc_p, err_p)
        self.assertIn(setup_cli.STARSHIP_MARKER_START, out_p)
        self.assertIn("[custom.tokens]", out_p)
        self.assertFalse(self.config_file.exists())
        self.assertFalse(self.config_file.parent.exists())

        rc_pj, out_pj, err_pj = self._run_cli(["setup", "starship", "--print", "--json"])
        self.assertEqual(0, rc_pj, err_pj)
        pj = json.loads(out_pj)
        self.assertEqual("printed", pj["state"])
        self.assertFalse(pj["changed"])
        self.assertIn("[custom.tokens]", pj["snippet"])

        rc_d, out_d, err_d = self._run_cli(["setup", "starship", "--dry-run", "--lang", "en"])
        self.assertEqual(0, rc_d, err_d)
        self.assertIn("[dry-run]", out_d)
        self.assertIn("+[custom.tokens]", out_d)
        self.assertFalse(self.config_file.exists())

    def test_external_conflict_refused_without_force_and_replaced_with_force(self):
        self.config_file.parent.mkdir(parents=True)
        external = (
            "[git_branch]\n"
            'symbol = "branch "\n'
            "\n"
            "[custom.tokens]\n"
            'command = "my-custom-tokens"\n'
            'when = "true"\n'
            "\n"
            "[time]\n"
            "disabled = false\n"
        )
        self.config_file.write_bytes(external.encode("utf-8"))

        # Uninstall skips unmanaged config.
        rc_u, out_u, _ = self._run_cli(["setup", "starship", "--uninstall", "--json"])
        self.assertEqual(0, rc_u)
        self.assertEqual("external_config", json.loads(out_u)["state"])
        self.assertEqual(external, _read_exact(self.config_file))

        # Install without --force refuses in EN, ZH, and JSON.
        rc_en, out_en, err_en = self._run_cli(["setup", "starship", "--lang", "en"])
        self.assertEqual(1, rc_en)
        self.assertEqual("", out_en)
        self.assertIn("--force", err_en)
        self.assertEqual(external, _read_exact(self.config_file))

        rc_zh, _, err_zh = self._run_cli(["setup", "starship", "--lang", "zh"])
        self.assertEqual(1, rc_zh)
        self.assertIn("拒绝覆盖", err_zh)

        rc_j, out_j, _ = self._run_cli(["setup", "starship", "--json"])
        self.assertEqual(1, rc_j)
        self.assertEqual("conflict", json.loads(out_j)["state"])

        # Install with --force backs up and cleanly replaces only [custom.tokens].
        rc_f, out_f, err_f = self._run_cli(["setup", "starship", "--force", "--json"])
        self.assertEqual(0, rc_f, err_f)
        pf = json.loads(out_f)
        self.assertEqual("installed", pf["state"])
        self.assertTrue(pf["forced"])
        self.assertEqual("my-custom-tokens", pf["previous_command"])
        self.assertEqual(external, _read_exact(pf["backup_path"]))

        updated = _read_exact(self.config_file)
        self.assertIn("[git_branch]", updated)
        self.assertIn("[time]", updated)
        self.assertNotIn("my-custom-tokens", updated)
        parsed = self._parse_toml(updated)
        if parsed is not None:
            self.assertEqual("branch ", parsed["git_branch"]["symbol"])
            self.assertEqual("tokens line", parsed["custom"]["tokens"]["command"])
            self.assertFalse(parsed["time"]["disabled"])

    def test_comment_and_multiline_string_do_not_trigger_false_conflict(self):
        self.config_file.parent.mkdir(parents=True)
        content = (
            "# Example:\n"
            "# [custom.tokens]\n"
            "[custom.note]\n"
            'format = """\n'
            "[custom.tokens]\n"
            '"""\n'
        )
        self.config_file.write_bytes(content.encode("utf-8"))
        rc, out, err = self._run_cli(["setup", "starship", "--json"])
        self.assertEqual(0, rc, err)
        self.assertEqual("installed", json.loads(out)["state"])

    def test_ambiguous_external_definition_and_corrupt_markers_refused(self):
        self.config_file.parent.mkdir(parents=True)
        ambiguous = 'custom.tokens.command = "other"\n'
        self.config_file.write_text(ambiguous, encoding="utf-8")
        rc_a, out_a, _ = self._run_cli(["setup", "starship", "--force", "--json"])
        self.assertEqual(1, rc_a)
        self.assertEqual("conflict", json.loads(out_a)["state"])
        self.assertEqual(ambiguous, self.config_file.read_text(encoding="utf-8"))

        corrupt = f"{setup_cli.STARSHIP_MARKER_START}\n[custom.tokens]\n"
        self.config_file.write_text(corrupt, encoding="utf-8")
        rc_c, out_c, _ = self._run_cli(["setup", "starship", "--force", "--json"])
        self.assertEqual(1, rc_c)
        self.assertEqual("invalid_markers", json.loads(out_c)["state"])
        self.assertEqual(corrupt, self.config_file.read_text(encoding="utf-8"))

    def test_custom_command_escaping_and_validation(self):
        cmd = r'C:\Tools\tokens.exe line --format "{cost} {tokens}"'
        rc, out, err = self._run_cli(["setup", "starship", "--command", cmd, "--json"])
        self.assertEqual(0, rc, err)
        payload = json.loads(out)
        self.assertEqual(cmd, payload["command"])
        raw = self.config_file.read_text(encoding="utf-8")
        parsed = self._parse_toml(raw)
        if parsed is not None:
            self.assertEqual(cmd, parsed["custom"]["tokens"]["command"])

        # Re-run with same custom command is idempotent.
        rc2, out2, _ = self._run_cli(["setup", "starship", "--command", cmd, "--json"])
        self.assertEqual(0, rc2)
        self.assertEqual("already_configured", json.loads(out2)["state"])

        for bad in ("", "   ", "tokens line\n--lang zh", "tokens line\x00"):
            with self.subTest(bad=bad):
                rc_bad, _, err_bad = self._run_cli(
                    ["setup", "starship", "--command", bad, "--lang", "zh"]
                )
                self.assertEqual(2, rc_bad)
                self.assertIn("--command", err_bad)

    def test_honors_starship_config_env_in_fresh_process(self):
        custom_cfg = Path(self._tmp.name) / "custom" / "my-starship.toml"
        env = _subprocess_env(self.fake_home, {"STARSHIP_CONFIG": str(custom_cfg)})
        proc = subprocess.run(
            [sys.executable, "-m", "tokens_cli", "setup", "starship", "--json"],
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )
        self.assertEqual(0, proc.returncode, proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertEqual(str(custom_cfg), payload["path"])
        self.assertTrue(custom_cfg.is_file())


class SetupTmuxTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="tokens-setup-tmux-")
        self.addCleanup(self._tmp.cleanup)
        self.fake_home = Path(self._tmp.name) / "home"
        self.fake_home.mkdir()
        self.tmux_conf = self.fake_home / ".tmux.conf"
        env_patch = mock.patch.dict(os.environ, {"TOKENS_TMUX_CONF": str(self.tmux_conf)})
        env_patch.start()
        self.addCleanup(env_patch.stop)

    def _run_cli(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                rc = cli.main(argv)
            except SystemExit as exc:
                rc = exc.code
        return rc, out.getvalue(), err.getvalue()

    def test_fresh_install_idempotent_and_uninstall_round_trip(self):
        rc1, out1, err1 = self._run_cli(["setup", "tmux", "--lang", "en"])
        self.assertEqual(0, rc1, err1)
        self.assertIn(str(self.tmux_conf), out1)
        self.assertIn("tmux source-file", out1)
        raw = _read_exact(self.tmux_conf)
        expected = (
            f"{setup_cli.TMUX_MARKER_START}\n"
            'set -ag status-right " #(tokens line)"\n'
            f"{setup_cli.TMUX_MARKER_END}\n"
        )
        self.assertEqual(expected, raw)
        self.assertEqual([], list(self.fake_home.glob(".tmux.conf.bak.*")))

        # Idempotent re-run.
        rc2, out2, err2 = self._run_cli(["setup", "tmux", "--json"])
        self.assertEqual(0, rc2, err2)
        p2 = json.loads(out2)
        self.assertEqual("tmux", p2["target"])
        self.assertEqual("already_configured", p2["state"])
        self.assertFalse(p2["changed"])
        self.assertIsNone(p2["backup_path"])

        # Dry-run uninstall does not modify disk.
        rc_du, out_du, _ = self._run_cli(["setup", "tmux", "--uninstall", "--dry-run", "--json"])
        self.assertEqual(0, rc_du)
        pdu = json.loads(out_du)
        self.assertEqual("would_uninstall", pdu["state"])
        self.assertTrue(pdu["dry_run"])
        self.assertEqual(expected, _read_exact(self.tmux_conf))

        # Uninstall removes only managed block and creates private backup.
        rc3, out3, err3 = self._run_cli(["setup", "tmux", "--uninstall", "--json", "--lang", "zh"])
        self.assertEqual(0, rc3, err3)
        p3 = json.loads(out3)
        self.assertEqual("uninstalled", p3["state"])
        self.assertTrue(p3["changed"])
        backup = Path(p3["backup_path"])
        self.assertEqual(expected, _read_exact(backup))
        if os.name == "posix":
            self.assertEqual(0o600, stat.S_IMODE(os.stat(backup).st_mode))
        self.assertEqual("", _read_exact(self.tmux_conf))

    def test_existing_file_preserved_and_permissions_kept(self):
        original = (
            "# tmux settings\n"
            "set -g status-interval 30\n"
            'set -g status-right "%H:%M"\n'
        )
        self.tmux_conf.write_bytes(original.encode("utf-8"))
        if os.name == "posix":
            os.chmod(self.tmux_conf, 0o640)

        rc, out, err = self._run_cli(["setup", "tmux", "--json"])
        self.assertEqual(0, rc, err)
        payload = json.loads(out)
        self.assertEqual("installed", payload["state"])
        if os.name == "posix":
            self.assertEqual(0o640, stat.S_IMODE(os.stat(self.tmux_conf).st_mode))
            self.assertEqual(0o600, stat.S_IMODE(os.stat(payload["backup_path"]).st_mode))
        updated = _read_exact(self.tmux_conf)
        self.assertTrue(updated.startswith(original))

        rc_u, _, err_u = self._run_cli(["setup", "tmux", "--uninstall"])
        self.assertEqual(0, rc_u, err_u)
        self.assertEqual(original, _read_exact(self.tmux_conf))

    def test_unmanaged_tokens_line_refused_without_force_and_allowed_with_force(self):
        existing = "set -g status-right '#(tokens line) | %H:%M'\n"
        self.tmux_conf.write_bytes(existing.encode("utf-8"))

        # Uninstall skips unmanaged config.
        rc_u, out_u, _ = self._run_cli(["setup", "tmux", "--uninstall", "--json"])
        self.assertEqual(0, rc_u)
        self.assertEqual("external_config", json.loads(out_u)["state"])

        rc_ref, _, err_ref = self._run_cli(["setup", "tmux", "--lang", "en"])
        self.assertEqual(1, rc_ref)
        self.assertIn("tokens line", err_ref)
        self.assertIn("--force", err_ref)
        self.assertEqual(existing, _read_exact(self.tmux_conf))

        rc_zh, _, err_zh = self._run_cli(["setup", "tmux", "--lang", "zh"])
        self.assertEqual(1, rc_zh)
        self.assertIn("拒绝", err_zh)

        rc_f, out_f, err_f = self._run_cli(["setup", "tmux", "--force", "--json"])
        self.assertEqual(0, rc_f, err_f)
        pf = json.loads(out_f)
        self.assertEqual("installed", pf["state"])
        self.assertTrue(pf["forced"])
        self.assertEqual(existing, _read_exact(pf["backup_path"]))
        updated = _read_exact(self.tmux_conf)
        self.assertTrue(updated.startswith(existing))
        self.assertIn(setup_cli.TMUX_MARKER_START, updated)

    def test_commented_tokens_line_does_not_conflict_and_corrupt_markers_refused(self):
        commented = "# set -g status-right '#(tokens line) | %H:%M'\n"
        self.tmux_conf.write_bytes(commented.encode("utf-8"))
        rc, out, err = self._run_cli(["setup", "tmux", "--json"])
        self.assertEqual(0, rc, err)
        self.assertEqual("installed", json.loads(out)["state"])

        corrupt = f"{setup_cli.TMUX_MARKER_END}\nset -ag status-right foo\n{setup_cli.TMUX_MARKER_START}\n"
        self.tmux_conf.write_bytes(corrupt.encode("utf-8"))
        rc_c, out_c, _ = self._run_cli(["setup", "tmux", "--force", "--json"])
        self.assertEqual(1, rc_c)
        self.assertEqual("invalid_markers", json.loads(out_c)["state"])
        self.assertEqual(corrupt, _read_exact(self.tmux_conf))

    def test_command_escaping_and_unsafe_tmux_quoting_rejected(self):
        cmd = 'tokens line --format "{cost} {tokens}"'
        rc, out, err = self._run_cli(["setup", "tmux", "--command", cmd, "--json"])
        self.assertEqual(0, rc, err)
        payload = json.loads(out)
        self.assertEqual(cmd, payload["command"])
        raw = self.tmux_conf.read_text(encoding="utf-8")
        self.assertIn(r'set -ag status-right " #(tokens line --format \"{cost} {tokens}\")"', raw)

        for bad in (
            "",
            "tokens line\nset -g foo bar",
            "tokens line)",
            "tokens line #(evil)",
            "tokens line #{pane_id}",
            "tokens line `id`",
            'tokens line --format "{cost}',
            "tokens line --format '{cost}",
        ):
            with self.subTest(bad=bad):
                rc_bad, _, err_bad = self._run_cli(
                    ["setup", "tmux", "--command", bad, "--lang", "en"]
                )
                self.assertEqual(2, rc_bad)
                self.assertIn("--command", err_bad)

    def test_print_and_xdg_fallback_in_fresh_process(self):
        rc_p, out_p, err_p = self._run_cli(["setup", "tmux", "--print"])
        self.assertEqual(0, rc_p, err_p)
        self.assertIn('set -ag status-right " #(tokens line)"', out_p)
        self.assertFalse(self.tmux_conf.exists())

        xdg_home = Path(self._tmp.name) / "xdg-home"
        xdg_conf = xdg_home / ".config" / "tmux" / "tmux.conf"
        xdg_conf.parent.mkdir(parents=True)
        xdg_conf.write_text("# xdg tmux\n", encoding="utf-8")
        proc = subprocess.run(
            [sys.executable, "-m", "tokens_cli", "setup", "tmux", "--json"],
            env=_subprocess_env(xdg_home),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )
        self.assertEqual(0, proc.returncode, proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertEqual(str(xdg_conf), payload["path"])
        self.assertFalse((xdg_home / ".tmux.conf").exists())

        # Without ~/.config/tmux/tmux.conf, defaults to ~/.tmux.conf.
        plain_home = Path(self._tmp.name) / "plain-home"
        plain_home.mkdir()
        proc2 = subprocess.run(
            [sys.executable, "-m", "tokens_cli", "setup", "tmux", "--dry-run", "--json"],
            env=_subprocess_env(plain_home),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )
        self.assertEqual(0, proc2.returncode, proc2.stderr)
        p2 = json.loads(proc2.stdout)
        self.assertEqual(str(plain_home / ".tmux.conf"), p2["path"])
        self.assertFalse((plain_home / ".tmux.conf").exists())

    def test_scoped_help_for_starship_and_tmux_in_en_and_zh(self):
        for target in ("starship", "tmux"):
            with self.subTest(target=target):
                rc_en, out_en, _ = self._run_cli(["setup", target, "--help"])
                self.assertEqual(0, rc_en)
                for flag in ("--dry-run", "--uninstall", "--force", "--print", "--command", "--json", "--lang"):
                    self.assertIn(flag, out_en)
                rc_zh, out_zh, _ = self._run_cli(["setup", target, "--help", "--lang", "zh"])
                self.assertEqual(0, rc_zh)
                self.assertIn("演练", out_zh)
                self.assertIn("示例", out_zh)


class SetupMcpTests(unittest.TestCase):
    _TARGETS = (
        ("mcp-claude", "TOKENS_CLAUDE_MCP_CONFIG", ".claude.json", "Claude Code"),
        ("mcp-cursor", "TOKENS_CURSOR_MCP_CONFIG", "mcp.json", "Cursor"),
    )

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="tokens-setup-mcp-")
        self.addCleanup(self._tmp.cleanup)
        self.fake_home = Path(self._tmp.name) / "home"
        self.fake_home.mkdir()
        self.configs = {
            "mcp-claude": self.fake_home / ".claude.json",
            "mcp-cursor": self.fake_home / ".cursor" / "mcp.json",
        }
        env_patch = mock.patch.dict(
            os.environ,
            {
                "TOKENS_CLAUDE_MCP_CONFIG": str(self.configs["mcp-claude"]),
                "TOKENS_CURSOR_MCP_CONFIG": str(self.configs["mcp-cursor"]),
            },
        )
        env_patch.start()
        self.addCleanup(env_patch.stop)

    def _run_cli(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                rc = cli.main(argv)
            except SystemExit as exc:
                rc = exc.code
        return rc, out.getvalue(), err.getvalue()

    def _assert_private_mode(self, path):
        if os.name == "posix":
            mode = stat.S_IMODE(os.stat(path).st_mode)
            self.assertEqual(0o600, mode, f"expected 0600 on {path}, got {oct(mode)}")

    def test_fresh_install_creates_dirs_and_formatted_json(self):
        for target, _env, filename, label in self._TARGETS:
            with self.subTest(target=target):
                cfg = self.configs[target]
                self.assertFalse(cfg.exists())
                rc, stdout, stderr = self._run_cli(["setup", target, "--lang", "en"])
                self.assertEqual(0, rc, stderr)
                self.assertEqual("", stderr)
                self.assertIn(str(cfg), stdout)
                self.assertIn(label, stdout)
                self.assertTrue(cfg.is_file())
                self._assert_private_mode(cfg)
                raw = cfg.read_text(encoding="utf-8")
                expected_data = {
                    "mcpServers": {
                        "tokens": {"command": "tokens", "args": ["mcp"]}
                    }
                }
                self.assertEqual(expected_data, json.loads(raw))
                self.assertEqual(json.dumps(expected_data, ensure_ascii=False, indent=2) + "\n", raw)
                self.assertEqual([], list(cfg.parent.glob(f"{filename}.bak.*")))

    def test_existing_file_preserves_siblings_top_level_keys_and_mode(self):
        for target, _env, filename, _label in self._TARGETS:
            with self.subTest(target=target):
                cfg = self.configs[target]
                cfg.parent.mkdir(parents=True, exist_ok=True)
                existing = {
                    "theme": "dark",
                    "note": "保留中文",
                    "mcpServers": {
                        "github": {
                            "command": "npx",
                            "args": ["-y", "@modelcontextprotocol/server-github"],
                            "env": {"GITHUB_TOKEN": "secret-placeholder"},
                        }
                    },
                }
                original_raw = json.dumps(existing, ensure_ascii=False, indent=2) + "\n"
                cfg.write_text(original_raw, encoding="utf-8")
                if os.name == "posix":
                    os.chmod(cfg, 0o640)

                rc, stdout, stderr = self._run_cli(["setup", target, "--json", "--lang", "zh"])
                self.assertEqual(0, rc, stderr)
                payload = json.loads(stdout)
                self.assertEqual("install", payload["action"])
                self.assertEqual(target, payload["target"])
                self.assertEqual("installed", payload["state"])
                self.assertTrue(payload["changed"])
                self.assertTrue(payload["settings_exists"])
                self.assertIsNotNone(payload["backup_path"])

                backup = Path(payload["backup_path"])
                self.assertTrue(backup.is_file())
                self.assertIn(f"{filename}.bak.", backup.name)
                self.assertEqual(original_raw, backup.read_text(encoding="utf-8"))
                self._assert_private_mode(backup)
                if os.name == "posix":
                    self.assertEqual(0o640, stat.S_IMODE(os.stat(cfg).st_mode))

                updated = json.loads(cfg.read_text(encoding="utf-8"))
                self.assertEqual(existing["theme"], updated["theme"])
                self.assertEqual(existing["note"], updated["note"])
                self.assertEqual(existing["mcpServers"]["github"], updated["mcpServers"]["github"])
                self.assertEqual(
                    {"command": "tokens", "args": ["mcp"]},
                    updated["mcpServers"]["tokens"],
                )

    def test_idempotent_rerun_and_custom_command_update(self):
        for target, _env, filename, _label in self._TARGETS:
            with self.subTest(target=target):
                cfg = self.configs[target]
                rc1, _, err1 = self._run_cli(["setup", target, "--command", "/opt/bin/tokens"])
                self.assertEqual(0, rc1, err1)
                after_first = cfg.read_text(encoding="utf-8")

                # Bare default re-run preserves custom managed binary path without writing.
                rc2, out2, err2 = self._run_cli(["setup", target, "--json"])
                self.assertEqual(0, rc2, err2)
                p2 = json.loads(out2)
                self.assertEqual("already_configured", p2["state"])
                self.assertFalse(p2["changed"])
                self.assertFalse(p2["would_change"])
                self.assertIsNone(p2["backup_path"])
                self.assertEqual(after_first, cfg.read_text(encoding="utf-8"))
                self.assertEqual([], list(cfg.parent.glob(f"{filename}.bak.*")))

                # Re-run with same custom command is also a no-op even with --force.
                rc3, out3, _ = self._run_cli(
                    ["setup", target, "--command", "/opt/bin/tokens", "--force", "--json"]
                )
                self.assertEqual(0, rc3)
                self.assertEqual("already_configured", json.loads(out3)["state"])

                # Explicit different --command updates with a 0600 backup.
                rc4, out4, err4 = self._run_cli(
                    ["setup", target, "--command", "/new/bin/tokens", "--json"]
                )
                self.assertEqual(0, rc4, err4)
                p4 = json.loads(out4)
                self.assertEqual("installed", p4["state"])
                self.assertTrue(p4["changed"])
                self.assertEqual("/opt/bin/tokens", p4["previous_command"])
                self.assertEqual(after_first, Path(p4["backup_path"]).read_text(encoding="utf-8"))
                self._assert_private_mode(p4["backup_path"])
                self.assertEqual(
                    {"command": "/new/bin/tokens", "args": ["mcp"]},
                    json.loads(cfg.read_text(encoding="utf-8"))["mcpServers"]["tokens"],
                )

                # Explicit --force with default command resets back to bare "tokens".
                rc5, out5, err5 = self._run_cli(["setup", target, "--force", "--json"])
                self.assertEqual(0, rc5, err5)
                p5 = json.loads(out5)
                self.assertEqual("installed", p5["state"])
                self.assertEqual(
                    {"command": "tokens", "args": ["mcp"]},
                    json.loads(cfg.read_text(encoding="utf-8"))["mcpServers"]["tokens"],
                )

    def test_dry_run_and_print_make_zero_writes_and_do_not_leak_siblings(self):
        for target, _env, filename, _label in self._TARGETS:
            with self.subTest(target=target):
                cfg = self.configs[target]
                rc_p, out_p, err_p = self._run_cli(["setup", target, "--print"])
                self.assertEqual(0, rc_p, err_p)
                snippet = json.loads(out_p)
                self.assertEqual(
                    {"mcpServers": {"tokens": {"command": "tokens", "args": ["mcp"]}}},
                    snippet,
                )
                self.assertFalse(cfg.exists())

                rc_pj, out_pj, err_pj = self._run_cli(["setup", target, "--print", "--json"])
                self.assertEqual(0, rc_pj, err_pj)
                pj = json.loads(out_pj)
                self.assertEqual("print", pj["action"])
                self.assertEqual("printed", pj["state"])
                self.assertFalse(pj["changed"])
                self.assertEqual(snippet, json.loads(pj["snippet"]))
                self.assertFalse(cfg.exists())

                rc_d, out_d, err_d = self._run_cli(["setup", target, "--dry-run", "--lang", "en"])
                self.assertEqual(0, rc_d, err_d)
                self.assertIn("[dry-run]", out_d)
                self.assertIn('"mcpServers"', out_d)
                self.assertIn('"tokens"', out_d)
                self.assertFalse(cfg.exists())

                # Dry-run on existing file with sibling secret never leaks sibling in diff.
                cfg.parent.mkdir(parents=True, exist_ok=True)
                existing = {
                    "topSecret": "should-not-appear-in-diff",
                    "mcpServers": {
                        "private-srv": {
                            "command": "srv",
                            "env": {"API_KEY": "do-not-leak"},
                        }
                    },
                }
                raw = json.dumps(existing, indent=2) + "\n"
                cfg.write_text(raw, encoding="utf-8")
                rc_d2, out_d2, err_d2 = self._run_cli(["setup", target, "--dry-run", "--json"])
                self.assertEqual(0, rc_d2, err_d2)
                pd2 = json.loads(out_d2)
                self.assertEqual("would_install", pd2["state"])
                self.assertTrue(pd2["would_change"])
                self.assertFalse(pd2["changed"])
                self.assertIsNone(pd2["backup_path"])
                self.assertNotIn("should-not-appear-in-diff", pd2["diff"])
                self.assertNotIn("do-not-leak", pd2["diff"])
                self.assertEqual(raw, cfg.read_text(encoding="utf-8"))
                self.assertEqual([], list(cfg.parent.glob(f"{filename}.bak.*")))

    def test_uninstall_removes_only_managed_entry_and_skips_external(self):
        for target, _env, _filename, _label in self._TARGETS:
            with self.subTest(target=target):
                cfg = self.configs[target]
                # Missing file -> no-op.
                rc_m, out_m, err_m = self._run_cli(["setup", target, "--uninstall", "--lang", "en"])
                self.assertEqual(0, rc_m, err_m)
                self.assertIn("Nothing to uninstall", out_m)

                # File without mcpServers -> no-op.
                cfg.parent.mkdir(parents=True, exist_ok=True)
                cfg.write_text('{"keep": true}\n', encoding="utf-8")
                rc_n, out_n, _ = self._run_cli(["setup", target, "--uninstall", "--json"])
                self.assertEqual(0, rc_n)
                self.assertEqual("not_configured", json.loads(out_n)["state"])

                # File with sibling server only -> no-op.
                sib_only = json.dumps({"mcpServers": {"other": {"command": "other", "args": []}}}, indent=2) + "\n"
                cfg.write_text(sib_only, encoding="utf-8")
                rc_s, out_s, _ = self._run_cli(["setup", target, "--uninstall", "--json"])
                self.assertEqual(0, rc_s)
                self.assertEqual("not_configured", json.loads(out_s)["state"])
                self.assertEqual(sib_only, cfg.read_text(encoding="utf-8"))

                # Externally managed tokens entry -> skipped even with --force.
                ext = {
                    "mcpServers": {
                        "tokens": {"command": "tokens", "args": ["mcp"], "env": {"CUSTOM": "1"}}
                    }
                }
                ext_raw = json.dumps(ext, indent=2) + "\n"
                cfg.write_text(ext_raw, encoding="utf-8")
                rc_e, out_e, _ = self._run_cli(["setup", target, "--uninstall", "--force", "--json"])
                self.assertEqual(0, rc_e)
                pe = json.loads(out_e)
                self.assertEqual("external_config", pe["state"])
                self.assertFalse(pe["changed"])
                self.assertEqual(ext_raw, cfg.read_text(encoding="utf-8"))

                # Managed entry with sibling -> dry-run uninstall does zero writes.
                with_sib = {
                    "keep": 1,
                    "mcpServers": {
                        "other": {"command": "other", "args": []},
                        "tokens": {"command": "tokens", "args": ["mcp"]},
                    },
                }
                with_sib_raw = json.dumps(with_sib, indent=2) + "\n"
                cfg.write_text(with_sib_raw, encoding="utf-8")
                rc_du, out_du, _ = self._run_cli(["setup", target, "--uninstall", "--dry-run", "--json"])
                self.assertEqual(0, rc_du)
                self.assertEqual("would_uninstall", json.loads(out_du)["state"])
                self.assertEqual(with_sib_raw, cfg.read_text(encoding="utf-8"))

                # Managed entry with sibling -> removes ONLY "tokens", keeps sibling, creates 0600 backup.
                rc_u1, out_u1, err_u1 = self._run_cli(["setup", target, "--uninstall", "--json", "--lang", "zh"])
                self.assertEqual(0, rc_u1, err_u1)
                pu1 = json.loads(out_u1)
                self.assertEqual("uninstalled", pu1["state"])
                self.assertTrue(pu1["changed"])
                self.assertEqual(with_sib_raw, Path(pu1["backup_path"]).read_text(encoding="utf-8"))
                self._assert_private_mode(pu1["backup_path"])
                self.assertEqual(
                    {"keep": 1, "mcpServers": {"other": {"command": "other", "args": []}}},
                    json.loads(cfg.read_text(encoding="utf-8")),
                )

                # Managed entry as sole server -> drops empty mcpServers dict cleanly.
                sole = {"keep": 2, "mcpServers": {"tokens": {"command": "tokens", "args": ["mcp"]}}}
                sole_raw = json.dumps(sole, indent=2) + "\n"
                cfg.write_text(sole_raw, encoding="utf-8")
                rc_u2, out_u2, err_u2 = self._run_cli(["setup", target, "--uninstall", "--json"])
                self.assertEqual(0, rc_u2, err_u2)
                pu2 = json.loads(out_u2)
                self.assertEqual("uninstalled", pu2["state"])
                self.assertEqual(sole_raw, Path(pu2["backup_path"]).read_text(encoding="utf-8"))
                self._assert_private_mode(pu2["backup_path"])
                self.assertEqual({"keep": 2}, json.loads(cfg.read_text(encoding="utf-8")))

    def test_external_conflict_refused_without_force_and_replaced_with_force(self):
        conflicts = (
            {"command": "tokens", "args": ["mcp", "--extra"]},
            {"command": "tokens", "args": ["serve"]},
            {"command": "tokens", "args": ["mcp"], "env": {"FOO": "bar"}},
            {"url": "http://127.0.0.1:9000/mcp"},
            "tokens mcp",
        )
        for target, _env, _filename, _label in self._TARGETS:
            cfg = self.configs[target]
            cfg.parent.mkdir(parents=True, exist_ok=True)
            for idx, conflict_entry in enumerate(conflicts):
                with self.subTest(target=target, idx=idx):
                    data = {
                        "keep": True,
                        "mcpServers": {
                            "sibling": {"command": "sib", "args": []},
                            "tokens": conflict_entry,
                        },
                    }
                    raw = json.dumps(data, indent=2) + "\n"
                    cfg.write_text(raw, encoding="utf-8")

                    rc_en, out_en, err_en = self._run_cli(["setup", target, "--lang", "en"])
                    self.assertEqual(1, rc_en)
                    self.assertEqual("", out_en)
                    self.assertIn("--force", err_en)
                    self.assertEqual(raw, cfg.read_text(encoding="utf-8"))

                    rc_zh, _, err_zh = self._run_cli(["setup", target, "--lang", "zh"])
                    self.assertEqual(1, rc_zh)
                    self.assertIn("拒绝覆盖", err_zh)
                    self.assertIn("--force", err_zh)

                    rc_j, out_j, _ = self._run_cli(["setup", target, "--json"])
                    self.assertEqual(1, rc_j)
                    self.assertEqual("conflict", json.loads(out_j)["state"])

            # Replace with --force creates 0600 backup and preserves sibling & top-level key.
            conflict_data = {
                "keep": "yes",
                "mcpServers": {
                    "sibling": {"command": "sib", "args": ["run"]},
                    "tokens": {"command": "other-tokens", "args": ["serve"]},
                },
            }
            conflict_raw = json.dumps(conflict_data, indent=2) + "\n"
            cfg.write_text(conflict_raw, encoding="utf-8")
            rc_f, out_f, err_f = self._run_cli(["setup", target, "--force", "--json"])
            self.assertEqual(0, rc_f, err_f)
            pf = json.loads(out_f)
            self.assertEqual("installed", pf["state"])
            self.assertTrue(pf["forced"])
            self.assertEqual("other-tokens", pf["previous_command"])
            self.assertEqual(conflict_raw, Path(pf["backup_path"]).read_text(encoding="utf-8"))
            self._assert_private_mode(pf["backup_path"])
            updated = json.loads(cfg.read_text(encoding="utf-8"))
            self.assertEqual("yes", updated["keep"])
            self.assertEqual({"command": "sib", "args": ["run"]}, updated["mcpServers"]["sibling"])
            self.assertEqual({"command": "tokens", "args": ["mcp"]}, updated["mcpServers"]["tokens"])

    def test_refuses_invalid_json_non_object_and_bad_mcp_servers(self):
        for target, _env, _filename, _label in self._TARGETS:
            cfg = self.configs[target]
            cfg.parent.mkdir(parents=True, exist_ok=True)
            corrupt = "{broken json"
            cfg.write_text(corrupt, encoding="utf-8")
            for extra in ([], ["--force"], ["--uninstall"], ["--dry-run"]):
                with self.subTest(target=target, extra=extra):
                    rc, _, stderr = self._run_cli(["setup", target, *extra, "--lang", "zh"])
                    self.assertEqual(1, rc)
                    self.assertIn("JSON", stderr)
                    self.assertEqual(corrupt, cfg.read_text(encoding="utf-8"))

            cfg.write_text("[1, 2, 3]\n", encoding="utf-8")
            rc_arr, out_arr, _ = self._run_cli(["setup", target, "--force", "--json"])
            self.assertEqual(1, rc_arr)
            self.assertEqual("invalid_settings", json.loads(out_arr)["state"])
            self.assertEqual("[1, 2, 3]\n", cfg.read_text(encoding="utf-8"))

            for bad_servers in ("[]", '"not-an-object"', "null", "42"):
                raw_bad = f'{{"keep": 1, "mcpServers": {bad_servers}}}\n'
                cfg.write_text(raw_bad, encoding="utf-8")
                with self.subTest(target=target, bad_servers=bad_servers):
                    rc_b, out_b, _ = self._run_cli(["setup", target, "--force", "--json"])
                    self.assertEqual(1, rc_b)
                    self.assertEqual("invalid_mcp_servers", json.loads(out_b)["state"])
                    self.assertEqual(raw_bad, cfg.read_text(encoding="utf-8"))

            # Invalid UTF-8 refused cleanly without traceback.
            cfg.write_bytes(b"\xff\xfe\x00")
            rc_u, out_u, _ = self._run_cli(["setup", target, "--json"])
            self.assertEqual(1, rc_u)
            self.assertEqual("unreadable", json.loads(out_u)["state"])
            self.assertEqual(b"\xff\xfe\x00", cfg.read_bytes())

    def test_command_override_and_validation(self):
        for target, _env, _filename, _label in self._TARGETS:
            with self.subTest(target=target):
                cfg = self.configs[target]
                cmd = r"C:\Program Files\Tokens\tokens.exe"
                rc, out, err = self._run_cli(["setup", target, "--command", cmd, "--json"])
                self.assertEqual(0, rc, err)
                payload = json.loads(out)
                self.assertEqual(cmd, payload["command"])
                self.assertEqual(
                    {"command": cmd, "args": ["mcp"]},
                    json.loads(cfg.read_text(encoding="utf-8"))["mcpServers"]["tokens"],
                )
                for bad in ("", "   ", "tokens\nmcp", "tokens\x00"):
                    with self.subTest(bad=bad):
                        rc_bad, _, err_bad = self._run_cli(
                            ["setup", target, "--command", bad, "--lang", "zh"]
                        )
                        self.assertEqual(2, rc_bad)
                        self.assertIn("--command", err_bad)

    def test_env_overrides_and_defaults_in_fresh_process(self):
        # 1. TOKENS_CLAUDE_MCP_CONFIG wins over CLAUDE_CONFIG_DIR.
        cfg_dir = Path(self._tmp.name) / "claude-cfg-dir"
        explicit_claude = Path(self._tmp.name) / "explicit-claude.json"
        env1 = _subprocess_env(
            self.fake_home,
            {
                "CLAUDE_CONFIG_DIR": str(cfg_dir),
                "TOKENS_CLAUDE_MCP_CONFIG": str(explicit_claude),
            },
        )
        p1 = subprocess.run(
            [sys.executable, "-m", "tokens_cli", "setup", "mcp-claude", "--json"],
            env=env1,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )
        self.assertEqual(0, p1.returncode, p1.stderr)
        self.assertEqual(str(explicit_claude), json.loads(p1.stdout)["path"])
        self.assertTrue(explicit_claude.is_file())
        self.assertFalse((cfg_dir / ".claude.json").exists())

        # 2. CLAUDE_CONFIG_DIR/.claude.json when TOKENS_CLAUDE_MCP_CONFIG is unset.
        env2 = _subprocess_env(self.fake_home, {"CLAUDE_CONFIG_DIR": str(cfg_dir)})
        p2 = subprocess.run(
            [sys.executable, "-m", "tokens_cli", "setup", "mcp-claude", "--json"],
            env=env2,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )
        self.assertEqual(0, p2.returncode, p2.stderr)
        self.assertEqual(str(cfg_dir / ".claude.json"), json.loads(p2.stdout)["path"])
        self.assertTrue((cfg_dir / ".claude.json").is_file())

        # 3. Default ~/.claude.json and ~/.cursor/mcp.json when no overrides are set.
        plain_home = Path(self._tmp.name) / "plain-mcp-home"
        plain_home.mkdir()
        for target, expected_rel in (
            ("mcp-claude", Path(".claude.json")),
            ("mcp-cursor", Path(".cursor") / "mcp.json"),
        ):
            with self.subTest(default_target=target):
                p_def = subprocess.run(
                    [sys.executable, "-m", "tokens_cli", "setup", target, "--dry-run", "--json"],
                    env=_subprocess_env(plain_home),
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    timeout=30,
                )
                self.assertEqual(0, p_def.returncode, p_def.stderr)
                self.assertEqual(str(plain_home / expected_rel), json.loads(p_def.stdout)["path"])
                self.assertFalse((plain_home / expected_rel).exists())

        # 4. TOKENS_CURSOR_MCP_CONFIG override.
        explicit_cursor = Path(self._tmp.name) / "custom-cursor" / "mcp.json"
        env4 = _subprocess_env(self.fake_home, {"TOKENS_CURSOR_MCP_CONFIG": str(explicit_cursor)})
        p4 = subprocess.run(
            [sys.executable, "-m", "tokens_cli", "setup", "mcp-cursor", "--json"],
            env=env4,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )
        self.assertEqual(0, p4.returncode, p4.stderr)
        self.assertEqual(str(explicit_cursor), json.loads(p4.stdout)["path"])
        self.assertTrue(explicit_cursor.is_file())

    def test_scoped_help_and_windows_cp1252_zh_safety(self):
        for target, _env, _filename, _label in self._TARGETS:
            with self.subTest(target=target):
                rc_en, out_en, _ = self._run_cli(["setup", target, "--help"])
                self.assertEqual(0, rc_en)
                for flag in ("--dry-run", "--uninstall", "--force", "--print", "--command", "--json", "--lang"):
                    self.assertIn(flag, out_en)
                rc_zh, out_zh, _ = self._run_cli(["setup", target, "--help", "--lang", "zh"])
                self.assertEqual(0, rc_zh)
                self.assertIn("演练", out_zh)
                self.assertIn("示例", out_zh)

                # Windows cp1252 pipe without PYTHONIOENCODING reconfigures to UTF-8 for zh help.
                with io.BytesIO() as raw:
                    args = ["tokens", "setup", target, "--lang", "zh", "--help"]
                    with io.TextIOWrapper(raw, encoding="cp1252") as stream, \
                            mock.patch.object(sys, "platform", "win32"), \
                            mock.patch.object(sys, "argv", args), \
                            mock.patch.object(sys, "stdout", stream), \
                            mock.patch.object(sys, "stderr", io.StringIO()), \
                            mock.patch.dict(os.environ, {"PYTHONIOENCODING": ""}):
                        with self.assertRaises(SystemExit) as exit_info:
                            cli.main()
                        self.assertEqual(0, exit_info.exception.code)
                        stream.flush()
                        decoded = raw.getvalue().decode("utf-8")
                        self.assertIn("演练", decoded)
                        self.assertIn("示例", decoded)
                        self.assertIn("--dry-run", decoded)
                        self.assertIn("--uninstall", decoded)

                # Explicit PYTHONIOENCODING=cp1252 is honored and EN help encodes cleanly.
                with io.BytesIO() as raw:
                    args = ["tokens", "setup", target, "--lang", "en", "--help"]
                    with io.TextIOWrapper(raw, encoding="cp1252") as stream, \
                            mock.patch.object(sys, "platform", "win32"), \
                            mock.patch.object(sys, "argv", args), \
                            mock.patch.object(sys, "stdout", stream), \
                            mock.patch.object(sys, "stderr", io.StringIO()), \
                            mock.patch.dict(os.environ, {"PYTHONIOENCODING": "cp1252"}):
                        with self.assertRaises(SystemExit) as exit_info:
                            cli.main()
                        self.assertEqual(0, exit_info.exception.code)
                        stream.flush()
                        decoded = raw.getvalue().decode("cp1252")
                        self.assertIn("--dry-run", decoded)
                        self.assertIn("--uninstall", decoded)

    def test_mcp_targets_do_not_import_heavy_modules(self):
        code = (
            "import sys\n"
            "from tokens_cli import cli\n"
            "for target in ('mcp-claude', 'mcp-cursor'):\n"
            "    try:\n"
            "        cli.main(['setup', target, '--print'])\n"
            "    except SystemExit as e:\n"
            "        assert e.code == 0\n"
            "heavy = [m for m in ('tokens_cli.readers', 'tokens_cli.outcomes', "
            "'tokens_cli.report_dashboard', 'tokens_cli.doctor', 'tokens_cli.mcp_server') "
            "if m in sys.modules]\n"
            "assert not heavy, heavy\n"
        )
        proc = subprocess.run(
            [sys.executable, "-c", code],
            env=_subprocess_env(self.fake_home),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )
        self.assertEqual(0, proc.returncode, proc.stderr + proc.stdout)


class SetupMacIntegrationsTests(unittest.TestCase):
    _TARGETS = (
        ("swiftbar", "TOKENS_SWIFTBAR_DIR", "tokens.5m.sh", setup_cli.SWIFTBAR_MARKER),
        ("raycast", "TOKENS_RAYCAST_DIR", "tokens-summary.sh", setup_cli.RAYCAST_MARKER),
    )

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="tokens-setup-mac-")
        self.addCleanup(self._tmp.cleanup)
        self.fake_home = Path(self._tmp.name) / "home"
        self.fake_home.mkdir()
        self.dirs = {
            "swiftbar": self.fake_home / "swiftbar-plugins",
            "raycast": self.fake_home / "raycast-scripts",
        }
        self.scripts = {
            "swiftbar": self.dirs["swiftbar"] / "tokens.5m.sh",
            "raycast": self.dirs["raycast"] / "tokens-summary.sh",
        }
        env_patch = mock.patch.dict(
            os.environ,
            {
                "TOKENS_SWIFTBAR_DIR": str(self.dirs["swiftbar"]),
                "TOKENS_RAYCAST_DIR": str(self.dirs["raycast"]),
            },
        )
        env_patch.start()
        self.addCleanup(env_patch.stop)

    def _run_cli(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                rc = cli.main(argv)
            except SystemExit as exc:
                rc = exc.code
        return rc, out.getvalue(), err.getvalue()

    def _assert_mode(self, path, expected):
        if os.name == "posix":
            actual = stat.S_IMODE(os.stat(path).st_mode)
            self.assertEqual(expected, actual, f"expected {oct(expected)} on {path}, got {oct(actual)}")

    def test_fresh_install_headers_markers_mode_and_no_local_paths(self):
        for target, _env, filename, marker in self._TARGETS:
            with self.subTest(target=target):
                script = self.scripts[target]
                self.assertFalse(script.exists())
                rc, stdout, stderr = self._run_cli(["setup", target, "--lang", "en"])
                self.assertEqual(0, rc, stderr)
                self.assertEqual("", stderr)
                self.assertIn(str(script), stdout)
                self.assertTrue(script.is_file())
                self._assert_mode(script, 0o755)
                self.assertEqual([], list(script.parent.glob(f"{filename}.bak.*")))

                raw = _read_exact(script)
                self.assertTrue(raw.startswith("#!/usr/bin/env bash\n"))
                self.assertIn(marker, raw)
                self.assertIn("# tokens-command: tokens line", raw)
                self.assertIn("TOKENS_CMD=(tokens line)", raw)
                self.assertNotIn("/Users/", raw)
                if target == "swiftbar":
                    self.assertIn("Open Live Dashboard | href=http://127.0.0.1:8765", raw)
                    self.assertIn("Refresh | refresh=true", raw)
                    self.assertIn("Tk ", raw)
                    self.assertIn("SwiftBar", stdout)
                else:
                    self.assertIn("# @raycast.schemaVersion 1", raw)
                    self.assertIn("# @raycast.title AI Tokens Summary", raw)
                    self.assertIn("# @raycast.mode inline", raw)
                    self.assertIn("# @raycast.refreshTime 5m", raw)
                    self.assertIn("# @raycast.packageName tokens", raw)
                    self.assertIn(str(self.dirs["raycast"]), stdout)

    def test_idempotent_rerun_and_heals_missing_exec_bit(self):
        for target, _env, filename, _marker in self._TARGETS:
            with self.subTest(target=target):
                script = self.scripts[target]
                rc1, _, err1 = self._run_cli(["setup", target, "--lang", "zh"])
                self.assertEqual(0, rc1, err1)
                first_raw = _read_exact(script)

                rc2, out2, err2 = self._run_cli(["setup", target, "--json", "--lang", "en"])
                self.assertEqual(0, rc2, err2)
                p2 = json.loads(out2)
                self.assertEqual(target, p2["target"])
                self.assertEqual("install", p2["action"])
                self.assertEqual("already_configured", p2["state"])
                self.assertFalse(p2["changed"])
                self.assertFalse(p2["would_change"])
                self.assertIsNone(p2["backup_path"])
                self.assertEqual(first_raw, _read_exact(script))
                self.assertEqual([], list(script.parent.glob(f"{filename}.bak.*")))

                if os.name == "posix":
                    os.chmod(script, 0o644)
                    rc3, out3, err3 = self._run_cli(["setup", target, "--json"])
                    self.assertEqual(0, rc3, err3)
                    p3 = json.loads(out3)
                    self.assertEqual("installed", p3["state"])
                    self.assertTrue(p3["changed"])
                    self._assert_mode(script, 0o755)
                    self._assert_mode(p3["backup_path"], 0o600)

    def test_dry_run_and_print_make_zero_writes(self):
        for target, _env, _filename, marker in self._TARGETS:
            with self.subTest(target=target):
                script = self.scripts[target]
                rc_p, out_p, err_p = self._run_cli(["setup", target, "--print"])
                self.assertEqual(0, rc_p, err_p)
                self.assertIn(marker, out_p)
                self.assertFalse(script.exists())
                self.assertFalse(script.parent.exists())

                rc_pj, out_pj, err_pj = self._run_cli(["setup", target, "--print", "--json"])
                self.assertEqual(0, rc_pj, err_pj)
                pj = json.loads(out_pj)
                self.assertEqual("print", pj["action"])
                self.assertEqual("printed", pj["state"])
                self.assertFalse(pj["changed"])
                self.assertIn(marker, pj["snippet"])
                self.assertFalse(script.parent.exists())

                rc_d, out_d, err_d = self._run_cli(["setup", target, "--dry-run", "--lang", "en"])
                self.assertEqual(0, rc_d, err_d)
                self.assertIn("[dry-run]", out_d)
                self.assertIn(f"+{marker}", out_d)
                self.assertFalse(script.parent.exists())

                rc_dj, out_dj, err_dj = self._run_cli(["setup", target, "--dry-run", "--json", "--lang", "zh"])
                self.assertEqual(0, rc_dj, err_dj)
                pd = json.loads(out_dj)
                self.assertEqual("would_install", pd["state"])
                self.assertTrue(pd["dry_run"])
                self.assertTrue(pd["would_change"])
                self.assertFalse(pd["changed"])
                self.assertIsNone(pd["backup_path"])
                self.assertIn("[演练]", pd["message"])
                self.assertFalse(script.parent.exists())

    def test_uninstall_removes_only_managed_file_with_backup_and_skips_external(self):
        for target, _env, filename, _marker in self._TARGETS:
            with self.subTest(target=target):
                script = self.scripts[target]
                # Missing file -> no-op.
                rc_m, out_m, err_m = self._run_cli(["setup", target, "--uninstall", "--lang", "en"])
                self.assertEqual(0, rc_m, err_m)
                self.assertIn("Nothing to uninstall", out_m)

                # External unmanaged script -> skipped even with --force.
                script.parent.mkdir(parents=True, exist_ok=True)
                external = "#!/usr/bin/env bash\necho custom plugin\n"
                script.write_bytes(external.encode("utf-8"))
                rc_e, out_e, err_e = self._run_cli(["setup", target, "--uninstall", "--force", "--json"])
                self.assertEqual(0, rc_e, err_e)
                pe = json.loads(out_e)
                self.assertEqual("external_config", pe["state"])
                self.assertFalse(pe["changed"])
                self.assertEqual(external, _read_exact(script))
                self.assertEqual([], list(script.parent.glob(f"{filename}.bak.*")))

                # Install managed via --force, then dry-run uninstall does zero writes.
                rc_i, _, err_i = self._run_cli(["setup", target, "--force"])
                self.assertEqual(0, rc_i, err_i)
                managed_raw = _read_exact(script)
                rc_du, out_du, err_du = self._run_cli(
                    ["setup", target, "--uninstall", "--dry-run", "--json"]
                )
                self.assertEqual(0, rc_du, err_du)
                pdu = json.loads(out_du)
                self.assertEqual("would_uninstall", pdu["state"])
                self.assertTrue(pdu["dry_run"])
                self.assertTrue(pdu["would_change"])
                self.assertFalse(pdu["changed"])
                self.assertTrue(script.is_file())
                self.assertEqual(managed_raw, _read_exact(script))

                # Real uninstall removes managed file and creates 0600 backup.
                rc_u, out_u, err_u = self._run_cli(["setup", target, "--uninstall", "--json", "--lang", "zh"])
                self.assertEqual(0, rc_u, err_u)
                pu = json.loads(out_u)
                self.assertEqual("uninstall", pu["action"])
                self.assertEqual("uninstalled", pu["state"])
                self.assertTrue(pu["changed"])
                self.assertFalse(pu["settings_exists"])
                self.assertFalse(script.exists())
                backup = Path(pu["backup_path"])
                self.assertTrue(backup.is_file())
                self.assertEqual(managed_raw, _read_exact(backup))
                self._assert_mode(backup, 0o600)

    def test_external_file_refused_without_force_and_replaced_with_force(self):
        for target, _env, filename, marker in self._TARGETS:
            with self.subTest(target=target):
                script = self.scripts[target]
                script.parent.mkdir(parents=True, exist_ok=True)
                external = "#!/usr/bin/env bash\necho external\n"
                script.write_bytes(external.encode("utf-8"))

                rc_en, out_en, err_en = self._run_cli(["setup", target, "--lang", "en"])
                self.assertEqual(1, rc_en)
                self.assertEqual("", out_en)
                self.assertIn("--force", err_en)
                self.assertEqual(external, _read_exact(script))
                self.assertEqual([], list(script.parent.glob(f"{filename}.bak.*")))

                rc_zh, _, err_zh = self._run_cli(["setup", target, "--lang", "zh"])
                self.assertEqual(1, rc_zh)
                self.assertIn("拒绝覆盖", err_zh)
                self.assertIn("--force", err_zh)

                rc_j, out_j, _ = self._run_cli(["setup", target, "--json", "--lang", "zh"])
                self.assertEqual(1, rc_j)
                pj = json.loads(out_j)
                self.assertEqual("conflict", pj["state"])
                self.assertFalse(pj["changed"])

                # Replace with --force creates 0600 backup and writes executable managed script.
                rc_f, out_f, err_f = self._run_cli(["setup", target, "--force", "--json"])
                self.assertEqual(0, rc_f, err_f)
                pf = json.loads(out_f)
                self.assertEqual("installed", pf["state"])
                self.assertTrue(pf["changed"])
                self.assertTrue(pf["forced"])
                self.assertEqual(external, _read_exact(pf["backup_path"]))
                self._assert_mode(pf["backup_path"], 0o600)
                self._assert_mode(script, 0o755)
                self.assertIn(marker, _read_exact(script))

                # Unreadable binary file refused cleanly.
                script.write_bytes(b"\xff\xfe\x00")
                rc_bad, out_bad, _ = self._run_cli(["setup", target, "--json"])
                self.assertEqual(1, rc_bad)
                self.assertEqual("unreadable", json.loads(out_bad)["state"])
                self.assertEqual(b"\xff\xfe\x00", script.read_bytes())

    def test_custom_command_update_and_unsafe_commands_rejected(self):
        bad_commands = (
            "",
            "   ",
            "tokens line $(id)",
            "tokens line `id`",
            "tokens line ${HOME}",
            "tokens line\nid",
            "tokens line\rid",
            "tokens line\x00",
            "tokens line; id",
            "tokens line && id",
            "tokens line | cat",
            "tokens line > /tmp/out",
            'tokens line --format "{cost}',
            "tokens line --format '{cost}",
        )
        for target, _env, _filename, _marker in self._TARGETS:
            with self.subTest(target=target):
                script = self.scripts[target]
                cmd1 = 'tokens line --format "{cost} {tokens}" --lang zh'
                rc1, out1, err1 = self._run_cli(["setup", target, "--command", cmd1, "--json"])
                self.assertEqual(0, rc1, err1)
                self.assertEqual(cmd1, json.loads(out1)["command"])
                raw1 = _read_exact(script)
                self.assertIn(f"# tokens-command: {cmd1}", raw1)
                self.assertIn("TOKENS_CMD=(tokens line --format '{cost} {tokens}' --lang zh)", raw1)

                # Update to a second custom command records previous_command and creates 0600 backup.
                cmd2 = "/opt/homebrew/bin/tokens line --port 9001"
                rc2, out2, err2 = self._run_cli(["setup", target, "--command", cmd2, "--json"])
                self.assertEqual(0, rc2, err2)
                p2 = json.loads(out2)
                self.assertEqual("installed", p2["state"])
                self.assertEqual(cmd1, p2["previous_command"])
                self.assertEqual(raw1, _read_exact(p2["backup_path"]))
                self._assert_mode(p2["backup_path"], 0o600)

                for bad in bad_commands:
                    with self.subTest(target=target, bad=bad):
                        rc_b, _, err_b = self._run_cli(
                            ["setup", target, "--command", bad, "--lang", "zh"]
                        )
                        self.assertEqual(2, rc_b)
                        self.assertIn("--command", err_b)

    def test_generated_scripts_pass_bash_syntax_and_runtime_check(self):
        bash = shutil.which("bash")
        if not bash:
            self.skipTest("bash not available on PATH")
        for target, _env, _filename, _marker in self._TARGETS:
            for cmd in (
                "tokens line",
                'tokens line --format "{cost} | {tokens}"',
            ):
                with self.subTest(target=target, cmd=cmd):
                    rc, _, err = self._run_cli(["setup", target, "--command", cmd, "--force"])
                    self.assertEqual(0, rc, err)
                    script = self.scripts[target]
                    chk = subprocess.run(
                        [bash, "-n", str(script)],
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        timeout=15,
                    )
                    self.assertEqual(0, chk.returncode, chk.stderr)

        if os.name != "posix":
            return

        # Runtime execution with a fake `tokens` binary on PATH.
        fake_bin = Path(self._tmp.name) / "fake-bin"
        fake_bin.mkdir()
        fake_tokens = fake_bin / "tokens"
        fake_tokens.write_text("#!/usr/bin/env bash\nprintf '$1.23 · 45k\\n'\n", encoding="utf-8")
        os.chmod(fake_tokens, 0o755)
        run_env = _subprocess_env(self.fake_home, {"PATH": f"{fake_bin}:{os.environ.get('PATH', '/usr/bin:/bin')}"})

        rc_s, _, err_s = self._run_cli(["setup", "swiftbar", "--force"])
        self.assertEqual(0, rc_s, err_s)
        run_s = subprocess.run(
            [bash, str(self.scripts["swiftbar"])],
            env=run_env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=15,
        )
        self.assertEqual(0, run_s.returncode, run_s.stderr)
        self.assertEqual(
            "Tk $1.23 · 45k\n---\nOpen Live Dashboard | href=http://127.0.0.1:8765\nRefresh | refresh=true\n",
            run_s.stdout,
        )

        # Already Tk-prefixed output must not be double-prefixed.
        fake_tokens.write_text("#!/usr/bin/env bash\nprintf 'Tk $2.00\\n'\n", encoding="utf-8")
        run_s2 = subprocess.run(
            [bash, str(self.scripts["swiftbar"])],
            env=run_env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=15,
        )
        self.assertEqual(0, run_s2.returncode, run_s2.stderr)
        self.assertTrue(run_s2.stdout.startswith("Tk $2.00\n---\n"))

        # Failing command falls back cleanly without crashing.
        fake_tokens.write_text("#!/usr/bin/env bash\nexit 1\n", encoding="utf-8")
        run_sf = subprocess.run(
            [bash, str(self.scripts["swiftbar"])],
            env=run_env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=15,
        )
        self.assertEqual(0, run_sf.returncode, run_sf.stderr)
        self.assertTrue(run_sf.stdout.startswith("Tk —\n---\n"))

        # Raycast inline output and failure fallback.
        fake_tokens.write_text("#!/usr/bin/env bash\nprintf '$3.45 · 90k\\n'\n", encoding="utf-8")
        rc_r, _, err_r = self._run_cli(["setup", "raycast", "--force"])
        self.assertEqual(0, rc_r, err_r)
        run_r = subprocess.run(
            [bash, str(self.scripts["raycast"])],
            env=run_env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=15,
        )
        self.assertEqual(0, run_r.returncode, run_r.stderr)
        self.assertEqual("$3.45 · 90k\n", run_r.stdout)

        fake_tokens.write_text("#!/usr/bin/env bash\nexit 1\n", encoding="utf-8")
        run_rf = subprocess.run(
            [bash, str(self.scripts["raycast"])],
            env=run_env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=15,
        )
        self.assertEqual(0, run_rf.returncode, run_rf.stderr)
        self.assertEqual("Tk —\n", run_rf.stdout)

    def test_env_overrides_defaults_and_xbar_fallback_in_fresh_process(self):
        # 1. Default SwiftBar path when neither SwiftBar nor xbar dir exists.
        plain_home = Path(self._tmp.name) / "plain-mac-home"
        plain_home.mkdir()
        p_sw = subprocess.run(
            [sys.executable, "-m", "tokens_cli", "setup", "swiftbar", "--dry-run", "--json"],
            env=_subprocess_env(plain_home),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )
        self.assertEqual(0, p_sw.returncode, p_sw.stderr)
        expected_sw = plain_home / "Library" / "Application Support" / "SwiftBar" / "Plugins" / "tokens.5m.sh"
        self.assertEqual(str(expected_sw), json.loads(p_sw.stdout)["path"])
        self.assertFalse(expected_sw.exists())

        # 2. xbar fallback when xbar/plugins exists and SwiftBar/Plugins does not.
        xbar_dir = plain_home / "Library" / "Application Support" / "xbar" / "plugins"
        xbar_dir.mkdir(parents=True)
        p_xb = subprocess.run(
            [sys.executable, "-m", "tokens_cli", "setup", "swiftbar", "--dry-run", "--json"],
            env=_subprocess_env(plain_home),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )
        self.assertEqual(0, p_xb.returncode, p_xb.stderr)
        self.assertEqual(str(xbar_dir / "tokens.5m.sh"), json.loads(p_xb.stdout)["path"])

        # 3. SwiftBar wins over xbar when both exist.
        sb_dir = plain_home / "Library" / "Application Support" / "SwiftBar" / "Plugins"
        sb_dir.mkdir(parents=True)
        p_sb = subprocess.run(
            [sys.executable, "-m", "tokens_cli", "setup", "swiftbar", "--dry-run", "--json"],
            env=_subprocess_env(plain_home),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )
        self.assertEqual(0, p_sb.returncode, p_sb.stderr)
        self.assertEqual(str(sb_dir / "tokens.5m.sh"), json.loads(p_sb.stdout)["path"])

        # 4. TOKENS_SWIFTBAR_DIR override wins over both.
        explicit_sb = Path(self._tmp.name) / "custom-sb"
        p_sbo = subprocess.run(
            [sys.executable, "-m", "tokens_cli", "setup", "swiftbar", "--json"],
            env=_subprocess_env(plain_home, {"TOKENS_SWIFTBAR_DIR": str(explicit_sb)}),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )
        self.assertEqual(0, p_sbo.returncode, p_sbo.stderr)
        self.assertEqual(str(explicit_sb / "tokens.5m.sh"), json.loads(p_sbo.stdout)["path"])
        self.assertTrue((explicit_sb / "tokens.5m.sh").is_file())

        # 5. Default Raycast path and TOKENS_RAYCAST_DIR override.
        p_rc = subprocess.run(
            [sys.executable, "-m", "tokens_cli", "setup", "raycast", "--dry-run", "--json"],
            env=_subprocess_env(plain_home),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )
        self.assertEqual(0, p_rc.returncode, p_rc.stderr)
        expected_rc = plain_home / ".config" / "tokens" / "raycast" / "tokens-summary.sh"
        self.assertEqual(str(expected_rc), json.loads(p_rc.stdout)["path"])
        self.assertFalse(expected_rc.exists())

        explicit_rc = Path(self._tmp.name) / "custom-rc"
        p_rco = subprocess.run(
            [sys.executable, "-m", "tokens_cli", "setup", "raycast", "--json"],
            env=_subprocess_env(plain_home, {"TOKENS_RAYCAST_DIR": str(explicit_rc)}),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )
        self.assertEqual(0, p_rco.returncode, p_rco.stderr)
        self.assertEqual(str(explicit_rc / "tokens-summary.sh"), json.loads(p_rco.stdout)["path"])
        self.assertTrue((explicit_rc / "tokens-summary.sh").is_file())

    def test_scoped_help_and_windows_cp1252_zh_safety(self):
        for target, _env, _filename, _marker in self._TARGETS:
            with self.subTest(target=target):
                rc_en, out_en, _ = self._run_cli(["setup", target, "--help"])
                self.assertEqual(0, rc_en)
                for flag in ("--dry-run", "--uninstall", "--force", "--print", "--command", "--json", "--lang"):
                    self.assertIn(flag, out_en)
                rc_zh, out_zh, _ = self._run_cli(["setup", target, "--help", "--lang", "zh"])
                self.assertEqual(0, rc_zh)
                self.assertIn("演练", out_zh)
                self.assertIn("示例", out_zh)

                with io.BytesIO() as raw:
                    args = ["tokens", "setup", target, "--lang", "zh", "--help"]
                    with io.TextIOWrapper(raw, encoding="cp1252") as stream, \
                            mock.patch.object(sys, "platform", "win32"), \
                            mock.patch.object(sys, "argv", args), \
                            mock.patch.object(sys, "stdout", stream), \
                            mock.patch.object(sys, "stderr", io.StringIO()), \
                            mock.patch.dict(os.environ, {"PYTHONIOENCODING": ""}):
                        with self.assertRaises(SystemExit) as exit_info:
                            cli.main()
                        self.assertEqual(0, exit_info.exception.code)
                        stream.flush()
                        decoded = raw.getvalue().decode("utf-8")
                        self.assertIn("演练", decoded)
                        self.assertIn("示例", decoded)
                        self.assertIn("--dry-run", decoded)
                        self.assertIn("--uninstall", decoded)

                with io.BytesIO() as raw:
                    args = ["tokens", "setup", target, "--lang", "en", "--help"]
                    with io.TextIOWrapper(raw, encoding="cp1252") as stream, \
                            mock.patch.object(sys, "platform", "win32"), \
                            mock.patch.object(sys, "argv", args), \
                            mock.patch.object(sys, "stdout", stream), \
                            mock.patch.object(sys, "stderr", io.StringIO()), \
                            mock.patch.dict(os.environ, {"PYTHONIOENCODING": "cp1252"}):
                        with self.assertRaises(SystemExit) as exit_info:
                            cli.main()
                        self.assertEqual(0, exit_info.exception.code)
                        stream.flush()
                        decoded = raw.getvalue().decode("cp1252")
                        self.assertIn("--dry-run", decoded)
                        self.assertIn("--uninstall", decoded)

    def test_mac_targets_do_not_import_heavy_modules(self):
        code = (
            "import sys\n"
            "from tokens_cli import cli\n"
            "for target in ('swiftbar', 'raycast'):\n"
            "    sys.argv = ['tokens', 'setup', target, '--print']\n"
            "    try:\n"
            "        cli.main()\n"
            "    except SystemExit as e:\n"
            "        assert e.code == 0\n"
            "heavy = [m for m in ('tokens_cli.readers', 'tokens_cli.outcomes', "
            "'tokens_cli.report_dashboard', 'tokens_cli.doctor', 'tokens_cli.mcp_server') "
            "if m in sys.modules]\n"
            "assert not heavy, heavy\n"
        )
        proc = subprocess.run(
            [sys.executable, "-c", code],
            env=_subprocess_env(self.fake_home),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
        )
        self.assertEqual(0, proc.returncode, (proc.stderr or "") + (proc.stdout or ""))


class SetupMcpExtraTests(unittest.TestCase):
    _JSON_TARGETS = (
        ("mcp-gemini", "TOKENS_GEMINI_SETTINGS", "settings.json", "Gemini CLI"),
        ("mcp-windsurf", "TOKENS_WINDSURF_MCP_CONFIG", "mcp_config.json", "Windsurf"),
    )

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="tokens-setup-mcp-extra-")
        self.addCleanup(self._tmp.cleanup)
        self.fake_home = Path(self._tmp.name) / "home"
        self.fake_home.mkdir()
        self.configs = {
            "mcp-codex": self.fake_home / ".codex" / "config.toml",
            "mcp-gemini": self.fake_home / ".gemini" / "settings.json",
            "mcp-windsurf": self.fake_home / ".codeium" / "windsurf" / "mcp_config.json",
        }
        env_patch = mock.patch.dict(
            os.environ,
            {
                "TOKENS_CODEX_CONFIG": str(self.configs["mcp-codex"]),
                "TOKENS_GEMINI_SETTINGS": str(self.configs["mcp-gemini"]),
                "TOKENS_WINDSURF_MCP_CONFIG": str(self.configs["mcp-windsurf"]),
            },
        )
        env_patch.start()
        self.addCleanup(env_patch.stop)

    def _run_cli(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                rc = cli.main(argv)
            except SystemExit as exc:
                rc = exc.code
        return rc, out.getvalue(), err.getvalue()

    def _assert_mode(self, path, expected):
        if os.name == "posix":
            actual = stat.S_IMODE(os.stat(path).st_mode)
            self.assertEqual(expected, actual, f"expected {oct(expected)} on {path}, got {oct(actual)}")

    def test_codex_install_idempotent_update_uninstall_and_toml_validity(self):
        cfg = self.configs["mcp-codex"]
        self.assertFalse(cfg.exists())

        # --print and --dry-run do zero writes.
        rc_p, out_p, err_p = self._run_cli(["setup", "mcp-codex", "--print"])
        self.assertEqual(0, rc_p, err_p)
        self.assertIn(setup_cli.CODEX_MCP_MARKER_START, out_p)
        self.assertIn("[mcp_servers.tokens]", out_p)
        self.assertIn(setup_cli.CODEX_MCP_MARKER_END, out_p)
        self.assertFalse(cfg.exists())

        rc_d, out_d, err_d = self._run_cli(["setup", "mcp-codex", "--dry-run", "--json"])
        self.assertEqual(0, rc_d, err_d)
        pd = json.loads(out_d)
        self.assertEqual("would_install", pd["state"])
        self.assertTrue(pd["dry_run"])
        self.assertTrue(pd["would_change"])
        self.assertFalse(pd["changed"])
        self.assertFalse(cfg.exists())

        # Install onto an existing CRLF config file preserves surrounding bytes & mode.
        cfg.parent.mkdir(parents=True, exist_ok=True)
        existing = 'model = "o3"\r\n# keep this comment\r\n[mcp_servers.other]\r\ncommand = "other"\r\n'
        cfg.write_bytes(existing.encode("utf-8"))
        if os.name == "posix":
            os.chmod(cfg, 0o640)

        rc_i, out_i, err_i = self._run_cli(["setup", "mcp-codex", "--json", "--lang", "zh"])
        self.assertEqual(0, rc_i, err_i)
        pi = json.loads(out_i)
        self.assertEqual("installed", pi["state"])
        self.assertTrue(pi["changed"])
        self.assertEqual(existing, _read_exact(pi["backup_path"]))
        self._assert_mode(pi["backup_path"], 0o600)
        self._assert_mode(cfg, 0o640)
        raw_after = _read_exact(cfg)
        self.assertTrue(raw_after.startswith(existing))
        self.assertIn("\r\n# >>> tokens mcp-codex >>>\r\n", raw_after)
        self.assertIn('[mcp_servers.tokens]\r\ncommand = "tokens"\r\nargs = ["mcp"]\r\n', raw_after)

        # Idempotent rerun creates no backup.
        baks_before = list(cfg.parent.glob("config.toml.bak.*"))
        rc_r, out_r, err_r = self._run_cli(["setup", "mcp-codex", "--json"])
        self.assertEqual(0, rc_r, err_r)
        pr = json.loads(out_r)
        self.assertEqual("already_configured", pr["state"])
        self.assertFalse(pr["changed"])
        self.assertIsNone(pr["backup_path"])
        self.assertEqual(baks_before, list(cfg.parent.glob("config.toml.bak.*")))

        # Custom multi-arg command with spaces/quotes parses cleanly and validates as TOML.
        custom_cmd = '"/opt/my tools/python3" -m tokens_cli'
        rc_c, out_c, err_c = self._run_cli(
            ["setup", "mcp-codex", "--command", custom_cmd, "--json"]
        )
        self.assertEqual(0, rc_c, err_c)
        pc = json.loads(out_c)
        self.assertEqual("installed", pc["state"])
        self.assertEqual("tokens", pc["previous_command"])
        raw_custom = _read_exact(cfg)
        self.assertIn('command = "/opt/my tools/python3"', raw_custom)
        self.assertIn('args = ["-m", "tokens_cli", "mcp"]', raw_custom)
        try:
            import tomllib
        except ModuleNotFoundError:
            tomllib = None
        if tomllib is not None:
            parsed = tomllib.loads(raw_custom)
            self.assertEqual("/opt/my tools/python3", parsed["mcp_servers"]["tokens"]["command"])
            self.assertEqual(["-m", "tokens_cli", "mcp"], parsed["mcp_servers"]["tokens"]["args"])
            self.assertEqual("other", parsed["mcp_servers"]["other"]["command"])

        # Unbalanced quote rejected with exit 2.
        rc_bad, _, err_bad = self._run_cli(
            ["setup", "mcp-codex", "--command", 'tokens "unclosed', "--lang", "zh"]
        )
        self.assertEqual(2, rc_bad)
        self.assertIn("--command", err_bad)

        # Uninstall dry-run makes no change, real uninstall restores original bytes verbatim.
        rc_ud, out_ud, err_ud = self._run_cli(
            ["setup", "mcp-codex", "--uninstall", "--dry-run", "--json"]
        )
        self.assertEqual(0, rc_ud, err_ud)
        self.assertEqual("would_uninstall", json.loads(out_ud)["state"])
        self.assertEqual(raw_custom, _read_exact(cfg))

        rc_u, out_u, err_u = self._run_cli(["setup", "mcp-codex", "--uninstall", "--json"])
        self.assertEqual(0, rc_u, err_u)
        pu = json.loads(out_u)
        self.assertEqual("uninstalled", pu["state"])
        self.assertTrue(pu["changed"])
        self._assert_mode(pu["backup_path"], 0o600)
        self.assertEqual(existing, _read_exact(cfg))

    def test_codex_conflicts_ambiguous_and_corrupt_markers(self):
        cfg = self.configs["mcp-codex"]
        cfg.parent.mkdir(parents=True, exist_ok=True)

        # New file gets private 0600 mode.
        rc_new, _, err_new = self._run_cli(["setup", "mcp-codex"])
        self.assertEqual(0, rc_new, err_new)
        self._assert_mode(cfg, 0o600)

        # Unmanaged [mcp_servers.tokens] refused without --force, skipped on uninstall.
        unmanaged = 'model = "o3"\n\n[mcp_servers.tokens]\ncommand = "custom-mcp"\nargs = ["serve"]\n'
        cfg.write_bytes(unmanaged.encode("utf-8"))
        rc_c, out_c, err_c = self._run_cli(["setup", "mcp-codex", "--lang", "en"])
        self.assertEqual(1, rc_c)
        self.assertEqual("", out_c)
        self.assertIn("--force", err_c)
        self.assertEqual(unmanaged, _read_exact(cfg))

        rc_skip, out_skip, err_skip = self._run_cli(
            ["setup", "mcp-codex", "--uninstall", "--force", "--json"]
        )
        self.assertEqual(0, rc_skip, err_skip)
        self.assertEqual("external_config", json.loads(out_skip)["state"])
        self.assertEqual(unmanaged, _read_exact(cfg))

        # --force backs up and replaces the unmanaged table cleanly.
        rc_f, out_f, err_f = self._run_cli(["setup", "mcp-codex", "--force", "--json"])
        self.assertEqual(0, rc_f, err_f)
        pf = json.loads(out_f)
        self.assertEqual("installed", pf["state"])
        self.assertEqual("custom-mcp", pf["previous_command"])
        self.assertEqual(unmanaged, _read_exact(pf["backup_path"]))
        self._assert_mode(pf["backup_path"], 0o600)
        self.assertIn(setup_cli.CODEX_MCP_MARKER_START, _read_exact(cfg))

        # Ambiguous subtable / inline key / inline table / duplicate table always refused.
        for bad in (
            '[mcp_servers.tokens]\ncommand = "a"\n[mcp_servers.tokens.env]\nFOO = "1"\n',
            'mcp_servers.tokens.command = "a"\n',
            'mcp_servers = { tokens = { command = "custom" } }\n',
            'mcp_servers = { other = { command = "x" } }\n',
            '[mcp_servers.tokens]\ncommand = "a"\n[mcp_servers.tokens]\ncommand = "b"\n',
            '# >>> tokens mcp-codex >>>\n[mcp_servers.tokens]\ncommand = "tokens"\n',
        ):
            with self.subTest(bad=bad):
                cfg.write_bytes(bad.encode("utf-8"))
                rc_b, out_b, _ = self._run_cli(["setup", "mcp-codex", "--force", "--json"])
                self.assertEqual(1, rc_b)
                self.assertIn(json.loads(out_b)["state"], ("conflict", "invalid_markers"))
                self.assertEqual(bad, _read_exact(cfg))

    def test_codex_windows_backslashes_preserved_in_toml(self):
        try:
            import tomllib
        except ModuleNotFoundError:
            tomllib = None

        cases = (
            (r"C:\Users\demo\tokens.exe", r"C:\Users\demo\tokens.exe", ["mcp"]),
            (
                r'"C:\Program Files\tokens\tokens.exe" --flag val',
                r"C:\Program Files\tokens\tokens.exe",
                ["--flag", "val", "mcp"],
            ),
            (r"\\server\share\tokens.exe", r"\\server\share\tokens.exe", ["mcp"]),
        )
        cfg = self.configs["mcp-codex"]
        for raw_cmd, expected_exec, expected_args in cases:
            with self.subTest(raw_cmd=raw_cmd):
                if cfg.exists():
                    cfg.unlink()
                rc, out, err = self._run_cli(["setup", "mcp-codex", "--command", raw_cmd, "--json"])
                self.assertEqual(0, rc, err)
                self.assertEqual("installed", json.loads(out)["state"])
                text = _read_exact(cfg)
                escaped_exec = expected_exec.replace("\\", "\\\\")
                self.assertIn(f'command = "{escaped_exec}"', text)
                if tomllib is not None:
                    parsed = tomllib.loads(text)
                    self.assertEqual(expected_exec, parsed["mcp_servers"]["tokens"]["command"])
                    self.assertEqual(expected_args, parsed["mcp_servers"]["tokens"]["args"])

    def test_gemini_and_windsurf_install_siblings_conflicts_and_uninstall(self):
        for target, _env, filename, label in self._JSON_TARGETS:
            with self.subTest(target=target):
                cfg = self.configs[target]
                self.assertFalse(cfg.exists())

                # --print and --dry-run do zero writes.
                rc_p, out_p, err_p = self._run_cli(["setup", target, "--print"])
                self.assertEqual(0, rc_p, err_p)
                self.assertEqual(["mcp"], json.loads(out_p)["mcpServers"]["tokens"]["args"])
                self.assertFalse(cfg.exists())

                rc_d, out_d, err_d = self._run_cli(["setup", target, "--dry-run", "--json"])
                self.assertEqual(0, rc_d, err_d)
                self.assertEqual("would_install", json.loads(out_d)["state"])
                self.assertFalse(cfg.exists())

                # Install preserves sibling keys and sibling mcpServers.
                cfg.parent.mkdir(parents=True, exist_ok=True)
                initial = {
                    "theme": "dark",
                    "mcpServers": {
                        "filesystem": {"command": "npx", "args": ["-y", "fs-server"]},
                    },
                }
                cfg.write_text(json.dumps(initial, indent=2) + "\n", encoding="utf-8")

                rc_i, out_i, err_i = self._run_cli(["setup", target, "--json", "--lang", "en"])
                self.assertEqual(0, rc_i, err_i)
                pi = json.loads(out_i)
                self.assertEqual("installed", pi["state"])
                self.assertIn(label, pi["message"])
                self._assert_mode(pi["backup_path"], 0o600)
                loaded = json.loads(cfg.read_text(encoding="utf-8"))
                self.assertEqual("dark", loaded["theme"])
                self.assertEqual(initial["mcpServers"]["filesystem"], loaded["mcpServers"]["filesystem"])
                self.assertEqual({"command": "tokens", "args": ["mcp"]}, loaded["mcpServers"]["tokens"])

                # Idempotent rerun.
                baks_before = list(cfg.parent.glob(f"{filename}.bak.*"))
                rc_r, out_r, err_r = self._run_cli(["setup", target, "--json"])
                self.assertEqual(0, rc_r, err_r)
                self.assertEqual("already_configured", json.loads(out_r)["state"])
                self.assertEqual(baks_before, list(cfg.parent.glob(f"{filename}.bak.*")))

                # Uninstall removes only tokens, keeps sibling mcpServers.
                rc_u, out_u, err_u = self._run_cli(["setup", target, "--uninstall", "--json"])
                self.assertEqual(0, rc_u, err_u)
                self.assertEqual("uninstalled", json.loads(out_u)["state"])
                self.assertEqual(initial, json.loads(cfg.read_text(encoding="utf-8")))

                # Unmanaged entry refused without --force, replaced with --force.
                unmanaged = {"mcpServers": {"tokens": {"command": "custom", "args": ["other"], "env": {"A": "1"}}}}
                cfg.write_text(json.dumps(unmanaged, indent=2) + "\n", encoding="utf-8")
                rc_c, out_c, _ = self._run_cli(["setup", target, "--json", "--lang", "zh"])
                self.assertEqual(1, rc_c)
                self.assertEqual("conflict", json.loads(out_c)["state"])
                self.assertEqual(unmanaged, json.loads(cfg.read_text(encoding="utf-8")))

                rc_f, out_f, err_f = self._run_cli(["setup", target, "--force", "--json"])
                self.assertEqual(0, rc_f, err_f)
                self.assertEqual("installed", json.loads(out_f)["state"])
                self.assertEqual(
                    {"command": "tokens", "args": ["mcp"]},
                    json.loads(cfg.read_text(encoding="utf-8"))["mcpServers"]["tokens"],
                )

                # Invalid JSON refused without modification.
                cfg.write_text("{broken json", encoding="utf-8")
                rc_j, out_j, _ = self._run_cli(["setup", target, "--json"])
                self.assertEqual(1, rc_j)
                self.assertEqual("invalid_json", json.loads(out_j)["state"])
                self.assertEqual("{broken json", cfg.read_text(encoding="utf-8"))

    def test_mcp_extra_env_overrides_and_defaults_in_fresh_process(self):
        plain_home = Path(self._tmp.name) / "plain-mcp-home"
        plain_home.mkdir()
        cases = (
            ("mcp-codex", plain_home / ".codex" / "config.toml"),
            ("mcp-gemini", plain_home / ".gemini" / "settings.json"),
            ("mcp-windsurf", plain_home / ".codeium" / "windsurf" / "mcp_config.json"),
        )
        for target, expected in cases:
            with self.subTest(target=target):
                proc = subprocess.run(
                    [sys.executable, "-m", "tokens_cli", "setup", target, "--dry-run", "--json"],
                    env=_subprocess_env(plain_home),
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    timeout=30,
                )
                self.assertEqual(0, proc.returncode, proc.stderr)
                self.assertEqual(str(expected), json.loads(proc.stdout)["path"])
                self.assertFalse(expected.exists())

        # CODEX_HOME overrides ~/.codex, TOKENS_CODEX_CONFIG overrides CODEX_HOME.
        codex_home = Path(self._tmp.name) / "alt-codex"
        p_ch = subprocess.run(
            [sys.executable, "-m", "tokens_cli", "setup", "mcp-codex", "--dry-run", "--json"],
            env=_subprocess_env(plain_home, {"CODEX_HOME": str(codex_home)}),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )
        self.assertEqual(0, p_ch.returncode, p_ch.stderr)
        self.assertEqual(str(codex_home / "config.toml"), json.loads(p_ch.stdout)["path"])

        explicit_codex = Path(self._tmp.name) / "explicit-codex.toml"
        p_co = subprocess.run(
            [sys.executable, "-m", "tokens_cli", "setup", "mcp-codex", "--dry-run", "--json"],
            env=_subprocess_env(
                plain_home,
                {"CODEX_HOME": str(codex_home), "TOKENS_CODEX_CONFIG": str(explicit_codex)},
            ),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )
        self.assertEqual(0, p_co.returncode, p_co.stderr)
        self.assertEqual(str(explicit_codex), json.loads(p_co.stdout)["path"])

    def test_mcp_extra_help_and_zero_heavy_imports(self):
        for target in ("mcp-codex", "mcp-gemini", "mcp-windsurf"):
            with self.subTest(target=target):
                rc_en, out_en, _ = self._run_cli(["setup", target, "--help"])
                self.assertEqual(0, rc_en)
                for flag in ("--dry-run", "--uninstall", "--force", "--print", "--command", "--json", "--lang"):
                    self.assertIn(flag, out_en)
                rc_zh, out_zh, _ = self._run_cli(["setup", target, "--help", "--lang", "zh"])
                self.assertEqual(0, rc_zh)
                self.assertIn("演练", out_zh)
                self.assertIn("示例", out_zh)

        code = (
            "import sys\n"
            "from tokens_cli import cli\n"
            "for target in ('mcp-codex', 'mcp-gemini', 'mcp-windsurf'):\n"
            "    try:\n"
            "        cli.main(['setup', target, '--print'])\n"
            "    except SystemExit as e:\n"
            "        assert e.code == 0\n"
            "heavy = [m for m in ('tokens_cli.readers', 'tokens_cli.outcomes', "
            "'tokens_cli.report_dashboard', 'tokens_cli.doctor', 'tokens_cli.mcp_server') "
            "if m in sys.modules]\n"
            "assert not heavy, heavy\n"
        )
        proc = subprocess.run(
            [sys.executable, "-c", code],
            env=_subprocess_env(self.fake_home),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )
        self.assertEqual(0, proc.returncode, proc.stderr + proc.stdout)


class SetupDesktopBarTests(unittest.TestCase):
    _TARGETS = (
        ("sketchybar", "TOKENS_SKETCHYBAR_DIR", "tokens.sh", setup_cli.SKETCHYBAR_MARKER),
        ("waybar", "TOKENS_WAYBAR_DIR", "tokens-waybar.sh", setup_cli.WAYBAR_MARKER),
    )

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="tokens-setup-bars-")
        self.addCleanup(self._tmp.cleanup)
        self.fake_home = Path(self._tmp.name) / "home"
        self.fake_home.mkdir()
        self.dirs = {
            "sketchybar": self.fake_home / "sketchybar-plugins",
            "waybar": self.fake_home / "waybar-scripts",
        }
        self.scripts = {
            "sketchybar": self.dirs["sketchybar"] / "tokens.sh",
            "waybar": self.dirs["waybar"] / "tokens-waybar.sh",
        }
        env_patch = mock.patch.dict(
            os.environ,
            {
                "TOKENS_SKETCHYBAR_DIR": str(self.dirs["sketchybar"]),
                "TOKENS_WAYBAR_DIR": str(self.dirs["waybar"]),
            },
        )
        env_patch.start()
        self.addCleanup(env_patch.stop)

    def _run_cli(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                rc = cli.main(argv)
            except SystemExit as exc:
                rc = exc.code
        return rc, out.getvalue(), err.getvalue()

    def _assert_mode(self, path, expected):
        if os.name == "posix":
            actual = stat.S_IMODE(os.stat(path).st_mode)
            self.assertEqual(expected, actual, f"expected {oct(expected)} on {path}, got {oct(actual)}")

    def test_fresh_install_idempotent_print_dry_run_uninstall_and_conflict(self):
        for target, _env, filename, marker in self._TARGETS:
            with self.subTest(target=target):
                script = self.scripts[target]
                self.assertFalse(script.exists())

                # --print and --dry-run do zero writes.
                rc_p, out_p, err_p = self._run_cli(["setup", target, "--print"])
                self.assertEqual(0, rc_p, err_p)
                self.assertIn(marker, out_p)
                if target == "waybar":
                    self.assertIn("# config.jsonc:", out_p)
                    self.assertIn("custom/tokens", out_p)
                self.assertFalse(script.exists())

                rc_pj, out_pj, err_pj = self._run_cli(["setup", target, "--print", "--json"])
                self.assertEqual(0, rc_pj, err_pj)
                pj = json.loads(out_pj)
                self.assertIn(marker, pj["snippet"])
                if target == "waybar":
                    self.assertIn('"return-type": "json"', pj["config_snippet"])
                self.assertFalse(script.exists())

                rc_d, out_d, err_d = self._run_cli(["setup", target, "--dry-run", "--json"])
                self.assertEqual(0, rc_d, err_d)
                self.assertEqual("would_install", json.loads(out_d)["state"])
                self.assertFalse(script.exists())

                # Fresh install creates 0755 script with marker and no hardcoded local paths.
                rc_i, out_i, err_i = self._run_cli(["setup", target, "--lang", "en"])
                self.assertEqual(0, rc_i, err_i)
                self.assertTrue(script.is_file())
                self._assert_mode(script, 0o755)
                raw = _read_exact(script)
                self.assertTrue(raw.startswith("#!/usr/bin/env bash\n"))
                self.assertIn(marker, raw)
                self.assertIn("# tokens-command: tokens line", raw)
                self.assertIn("TOKENS_CMD=(tokens line)", raw)
                self.assertNotIn("/Users/", raw)
                if target == "waybar":
                    self.assertIn('"custom/tokens": {', out_i)
                else:
                    self.assertIn("sketchybar --add item", out_i)

                # Idempotent rerun + heals missing exec bit.
                rc_r, out_r, err_r = self._run_cli(["setup", target, "--json"])
                self.assertEqual(0, rc_r, err_r)
                self.assertEqual("already_configured", json.loads(out_r)["state"])
                self.assertEqual([], list(script.parent.glob(f"{filename}.bak.*")))
                if os.name == "posix":
                    os.chmod(script, 0o644)
                    rc_h, out_h, err_h = self._run_cli(["setup", target, "--json"])
                    self.assertEqual(0, rc_h, err_h)
                    self.assertEqual("installed", json.loads(out_h)["state"])
                    self._assert_mode(script, 0o755)
                    self._assert_mode(json.loads(out_h)["backup_path"], 0o600)

                # Uninstall removes only managed file with 0600 backup.
                rc_u, out_u, err_u = self._run_cli(["setup", target, "--uninstall", "--json"])
                self.assertEqual(0, rc_u, err_u)
                pu = json.loads(out_u)
                self.assertEqual("uninstalled", pu["state"])
                self.assertFalse(script.exists())
                self._assert_mode(pu["backup_path"], 0o600)

                # External unmanaged script refused without --force and skipped on uninstall.
                script.parent.mkdir(parents=True, exist_ok=True)
                external = "#!/usr/bin/env bash\necho user script\n"
                script.write_bytes(external.encode("utf-8"))
                rc_e, out_e, _ = self._run_cli(["setup", target, "--json", "--lang", "zh"])
                self.assertEqual(1, rc_e)
                self.assertEqual("conflict", json.loads(out_e)["state"])
                self.assertEqual(external, _read_exact(script))

                rc_su, out_su, _ = self._run_cli(["setup", target, "--uninstall", "--force", "--json"])
                self.assertEqual(0, rc_su)
                self.assertEqual("external_config", json.loads(out_su)["state"])
                self.assertEqual(external, _read_exact(script))

                rc_f, out_f, err_f = self._run_cli(["setup", target, "--force", "--json"])
                self.assertEqual(0, rc_f, err_f)
                self.assertEqual("installed", json.loads(out_f)["state"])
                self.assertEqual(external, _read_exact(json.loads(out_f)["backup_path"]))
                self._assert_mode(script, 0o755)

                # Unsafe command rejected with exit 2.
                rc_bad, _, err_bad = self._run_cli(
                    ["setup", target, "--command", "tokens line $(id)", "--lang", "zh"]
                )
                self.assertEqual(2, rc_bad)
                self.assertIn("--command", err_bad)

    def test_bash_syntax_and_runtime_execution_including_waybar_json_escaping(self):
        bash = shutil.which("bash")
        if not bash:
            self.skipTest("bash not available on PATH")

        # Syntax check generated scripts and waybar --print output.
        for target, _env, _filename, _marker in self._TARGETS:
            rc_p, out_p, err_p = self._run_cli(["setup", target, "--print"])
            self.assertEqual(0, rc_p, err_p)
            chk_p = subprocess.run(
                [bash, "-n"],
                input=out_p,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=15,
            )
            self.assertEqual(0, chk_p.returncode, chk_p.stderr)

            rc, _, err = self._run_cli(["setup", target, "--force"])
            self.assertEqual(0, rc, err)
            chk = subprocess.run(
                [bash, "-n", str(self.scripts[target])],
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=15,
            )
            self.assertEqual(0, chk.returncode, chk.stderr)

        if os.name != "posix":
            return

        fake_bin = Path(self._tmp.name) / "fake-bar-bin"
        fake_bin.mkdir()
        fake_tokens = fake_bin / "tokens"
        fake_sketchybar = fake_bin / "sketchybar"
        sketchy_log = Path(self._tmp.name) / "sketchybar-args.txt"

        # 1. SketchyBar runtime with fake sketchybar binary & without it.
        fake_tokens.write_text("#!/usr/bin/env bash\nprintf '$1.50 · 42k\\n'\n", encoding="utf-8")
        os.chmod(fake_tokens, 0o755)
        fake_sketchybar.write_text(
            f"#!/usr/bin/env bash\nprintf '%s\\n' \"$@\" > '{sketchy_log}'\n",
            encoding="utf-8",
        )
        os.chmod(fake_sketchybar, 0o755)

        run_env = _subprocess_env(
            self.fake_home,
            {"PATH": f"{fake_bin}:{os.environ.get('PATH', '/usr/bin:/bin')}", "NAME": "ai_tokens"},
        )
        rc_sb, _, err_sb = self._run_cli(["setup", "sketchybar", "--command", str(fake_tokens), "--force"])
        self.assertEqual(0, rc_sb, err_sb)
        run_sb = subprocess.run(
            [bash, str(self.scripts["sketchybar"])],
            env=run_env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=15,
        )
        self.assertEqual(0, run_sb.returncode, run_sb.stderr)
        self.assertEqual(
            ["--set", "ai_tokens", "label=Tk $1.50 · 42k"],
            sketchy_log.read_text(encoding="utf-8").splitlines(),
        )

        # Without sketchybar on PATH, prints label gracefully.
        run_sb_fallback = subprocess.run(
            [bash, str(self.scripts["sketchybar"])],
            env=_subprocess_env(self.fake_home, {"PATH": "/usr/bin:/bin"}),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=15,
        )
        self.assertEqual(0, run_sb_fallback.returncode, run_sb_fallback.stderr)
        self.assertEqual("Tk $1.50 · 42k\n", run_sb_fallback.stdout)

        # Failing tokens command falls back to Tk —.
        fake_tokens.write_text("#!/usr/bin/env bash\nexit 1\n", encoding="utf-8")
        run_sb_fail = subprocess.run(
            [bash, str(self.scripts["sketchybar"])],
            env=_subprocess_env(self.fake_home, {"PATH": "/usr/bin:/bin"}),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=15,
        )
        self.assertEqual(0, run_sb_fail.returncode, run_sb_fail.stderr)
        self.assertEqual("Tk —\n", run_sb_fail.stdout)

        # 2. Waybar runtime with adversarial quotes, backslashes, tabs, newlines, Unicode.
        adversarial = 'say "hi" \\ path\tline1\nsecond "line" \\\\ end'
        fake_tokens.write_text(
            "#!/usr/bin/env bash\n"
            "printf 'say \"hi\" \\\\ path\\tline1\\nsecond \"line\" \\\\\\\\ end\\n'\n",
            encoding="utf-8",
        )
        rc_wb, _, err_wb = self._run_cli(["setup", "waybar", "--command", str(fake_tokens), "--force"])
        self.assertEqual(0, rc_wb, err_wb)
        run_wb = subprocess.run(
            [bash, str(self.scripts["waybar"])],
            env=run_env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=15,
        )
        self.assertEqual(0, run_wb.returncode, run_wb.stderr)
        parsed_wb = json.loads(run_wb.stdout)
        self.assertEqual("tokens", parsed_wb["class"])
        self.assertEqual('Tk say "hi" \\ path\tline1', parsed_wb["text"])
        self.assertEqual(adversarial, parsed_wb["tooltip"])

        # Pure-bash fallback branch (hide python3 with a minimal bin dir).
        minimal_bin = Path(self._tmp.name) / "no-python-bin"
        minimal_bin.mkdir()
        for tool in ("head", "tr", "env", "bash"):
            found = shutil.which(tool)
            if found:
                os.symlink(found, minimal_bin / tool)
        wb_script_text = _read_exact(self.scripts["waybar"]).replace(
            'export PATH="/opt/homebrew/bin:/usr/local/bin:${HOME:-}/.local/bin:${PATH:-/usr/bin:/bin}"',
            f'export PATH="{minimal_bin}"',
        )
        wb_nopy = Path(self._tmp.name) / "waybar-nopy.sh"
        wb_nopy.write_text(wb_script_text, encoding="utf-8")
        os.chmod(wb_nopy, 0o755)
        run_wb_nopy = subprocess.run(
            [bash, str(wb_nopy)],
            env=_subprocess_env(self.fake_home, {"PATH": str(minimal_bin)}),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=15,
        )
        self.assertEqual(0, run_wb_nopy.returncode, run_wb_nopy.stderr)
        parsed_nopy = json.loads(run_wb_nopy.stdout)
        self.assertEqual("tokens", parsed_nopy["class"])
        self.assertEqual('Tk say "hi" \\ path\tline1', parsed_nopy["text"])
        self.assertEqual(adversarial, parsed_nopy["tooltip"])

        # Failing tokens command still yields valid Waybar JSON.
        fake_tokens.write_text("#!/usr/bin/env bash\nexit 1\n", encoding="utf-8")
        run_wb_fail = subprocess.run(
            [bash, str(self.scripts["waybar"])],
            env=run_env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=15,
        )
        self.assertEqual(0, run_wb_fail.returncode, run_wb_fail.stderr)
        parsed_fail = json.loads(run_wb_fail.stdout)
        self.assertEqual("Tk —", parsed_fail["text"])
        self.assertEqual("tokens", parsed_fail["class"])

    def test_bar_env_overrides_xdg_and_defaults_in_fresh_process(self):
        plain_home = Path(self._tmp.name) / "plain-bar-home"
        plain_home.mkdir()
        xdg_cfg = Path(self._tmp.name) / "xdg-cfg"

        for target, env_name, sub, filename in (
            ("sketchybar", "TOKENS_SKETCHYBAR_DIR", "sketchybar/plugins", "tokens.sh"),
            ("waybar", "TOKENS_WAYBAR_DIR", "waybar/scripts", "tokens-waybar.sh"),
        ):
            with self.subTest(target=target):
                p_def = subprocess.run(
                    [sys.executable, "-m", "tokens_cli", "setup", target, "--dry-run", "--json"],
                    env=_subprocess_env(plain_home),
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    timeout=30,
                )
                self.assertEqual(0, p_def.returncode, p_def.stderr)
                self.assertEqual(str(plain_home / ".config" / sub / filename), json.loads(p_def.stdout)["path"])

                p_xdg = subprocess.run(
                    [sys.executable, "-m", "tokens_cli", "setup", target, "--dry-run", "--json"],
                    env=_subprocess_env(plain_home, {"XDG_CONFIG_HOME": str(xdg_cfg)}),
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    timeout=30,
                )
                self.assertEqual(0, p_xdg.returncode, p_xdg.stderr)
                self.assertEqual(str(xdg_cfg / sub / filename), json.loads(p_xdg.stdout)["path"])

                explicit = Path(self._tmp.name) / f"explicit-{target}"
                p_ov = subprocess.run(
                    [sys.executable, "-m", "tokens_cli", "setup", target, "--dry-run", "--json"],
                    env=_subprocess_env(plain_home, {"XDG_CONFIG_HOME": str(xdg_cfg), env_name: str(explicit)}),
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    timeout=30,
                )
                self.assertEqual(0, p_ov.returncode, p_ov.stderr)
                self.assertEqual(str(explicit / filename), json.loads(p_ov.stdout)["path"])

    def test_bar_targets_help_and_zero_heavy_imports(self):
        for target in ("sketchybar", "waybar"):
            with self.subTest(target=target):
                rc_en, out_en, _ = self._run_cli(["setup", target, "--help"])
                self.assertEqual(0, rc_en)
                for flag in ("--dry-run", "--uninstall", "--force", "--print", "--command", "--json", "--lang"):
                    self.assertIn(flag, out_en)
                rc_zh, out_zh, _ = self._run_cli(["setup", target, "--help", "--lang", "zh"])
                self.assertEqual(0, rc_zh)
                self.assertIn("演练", out_zh)
                self.assertIn("示例", out_zh)

        code = (
            "import sys\n"
            "from tokens_cli import cli\n"
            "for target in ('sketchybar', 'waybar'):\n"
            "    sys.argv = ['tokens', 'setup', target, '--print']\n"
            "    try:\n"
            "        cli.main()\n"
            "    except SystemExit as e:\n"
            "        assert e.code == 0\n"
            "heavy = [m for m in ('tokens_cli.readers', 'tokens_cli.outcomes', "
            "'tokens_cli.report_dashboard', 'tokens_cli.doctor', 'tokens_cli.mcp_server') "
            "if m in sys.modules]\n"
            "assert not heavy, heavy\n"
        )
        proc = subprocess.run(
            [sys.executable, "-c", code],
            env=_subprocess_env(self.fake_home),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
        )
        self.assertEqual(0, proc.returncode, (proc.stderr or "") + (proc.stdout or ""))

    def test_generated_scripts_safe_with_unset_home_and_unicode_line_seps(self) -> None:
        bash = shutil.which("bash")
        self.assertIsNotNone(bash)
        env_no_home = {k: v for k, v in os.environ.items() if k != "HOME"}
        env_no_home["PATH"] = "/usr/bin:/bin"
        renderers = (
            ("swiftbar", setup_cli.render_swiftbar_script),
            ("raycast", setup_cli.render_raycast_script),
            ("sketchybar", setup_cli.render_sketchybar_script),
            ("waybar", setup_cli.render_waybar_script),
        )
        for name, fn in renderers:
            with self.subTest(renderer=name):
                script = fn("tokens line")
                self.assertIn("${HOME:-}", script)
                self.assertNotIn("${HOME}/", script)
                path = Path(self._tmp.name) / f"{name}-nohome.sh"
                path.write_text(script, encoding="utf-8")
                os.chmod(path, 0o755)
                res = subprocess.run(
                    [bash, str(path)],
                    env=env_no_home,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    timeout=15,
                )
                self.assertEqual(0, res.returncode, res.stderr)
                self.assertNotIn("unbound variable", res.stderr)

        for sep in ("\u2028", "\u2029", "\u0085"):
            with self.subTest(sep=repr(sep)):
                spoofed = f"echo hi{sep}{setup_cli.SWIFTBAR_MARKER}\n"
                self.assertFalse(setup_cli.is_tokens_managed_script(spoofed, setup_cli.SWIFTBAR_MARKER))
                spoofed_cmd = f"echo hi{sep}{setup_cli.TOKENS_COMMAND_PREFIX}evil\n"
                self.assertIsNone(setup_cli._extract_script_command(spoofed_cmd))
                parts = setup_cli._split_ascii_lines(f"a{sep}b\r\nc\nd\re")
                self.assertEqual(parts, [f"a{sep}b", "c", "d", "e"])


class SetupStatusTests(unittest.TestCase):
    EXPECTED_TARGETS = (
        ("claude-statusline", "statusbar"),
        ("starship", "statusbar"),
        ("tmux", "statusbar"),
        ("swiftbar", "statusbar"),
        ("raycast", "statusbar"),
        ("sketchybar", "statusbar"),
        ("waybar", "statusbar"),
        ("mcp-claude", "mcp"),
        ("mcp-cursor", "mcp"),
        ("mcp-codex", "mcp"),
        ("mcp-gemini", "mcp"),
        ("mcp-windsurf", "mcp"),
        ("mcp-claude-desktop", "mcp"),
        ("mcp-opencode", "mcp"),
        ("mcp-cline", "mcp"),
        ("mcp-roo", "mcp"),
        ("mcp-antigravity", "mcp"),
    )
    ENV_KEYS = (
        "CLAUDE_CONFIG_DIR",
        "STARSHIP_CONFIG",
        "TOKENS_TMUX_CONF",
        "TOKENS_CLAUDE_MCP_CONFIG",
        "TOKENS_CURSOR_MCP_CONFIG",
        "TOKENS_CODEX_CONFIG",
        "CODEX_HOME",
        "TOKENS_GEMINI_SETTINGS",
        "TOKENS_WINDSURF_MCP_CONFIG",
        "CLAUDE_DESKTOP_CONFIG_PATH",
        "OPENCODE_CONFIG_PATH",
        "OPENCODE_CONFIG_DIR",
        "CLINE_MCP_SETTINGS_PATH",
        "ROO_MCP_SETTINGS_PATH",
        "TOKENS_ANTIGRAVITY_MCP_CONFIG",
        "APPDATA",
        "TOKENS_SWIFTBAR_DIR",
        "TOKENS_RAYCAST_DIR",
        "TOKENS_SKETCHYBAR_DIR",
        "TOKENS_WAYBAR_DIR",
        "XDG_CONFIG_HOME",
        "TOKENS_LANG",
    )

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="tokens-setup-status-test-")
        self.addCleanup(self._tmp.cleanup)
        self.fake_home = Path(self._tmp.name) / "home"
        self.fake_home.mkdir()

        env_patch: dict[str, str] = {"HOME": str(self.fake_home)}
        if os.name == "nt":
            env_patch["USERPROFILE"] = str(self.fake_home)
        env_patcher = mock.patch.dict(os.environ, env_patch, clear=False)
        env_patcher.start()
        self.addCleanup(env_patcher.stop)
        for key in self.ENV_KEYS:
            os.environ.pop(key, None)

        # Route doctor/config Claude path into fake_home if already imported.
        projects_dir = self.fake_home / ".claude" / "projects"
        cfg_patcher = mock.patch.object(config, "CLAUDE_PROJECTS", str(projects_dir))
        cfg_patcher.start()
        self.addCleanup(cfg_patcher.stop)

        which_patcher = mock.patch.object(setup_cli.shutil, "which", return_value=None)
        which_patcher.start()
        self.addCleanup(which_patcher.stop)

    def _run_cli(self, argv: list[str]) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                rc = cli.main(argv)
            except SystemExit as exc:
                rc = exc.code
        return rc, out.getvalue(), err.getvalue()

    def _state_map(self, payload: dict) -> dict[str, dict]:
        return {item["target"]: item for item in payload["targets"]}

    def test_status_empty_home_reports_all_17_not_detected_and_schema(self) -> None:
        rc, stdout, stderr = self._run_cli(["setup", "status", "--json"])
        self.assertEqual(0, rc, stderr)
        self.assertEqual("", stderr)
        payload = json.loads(stdout)
        self.assertEqual(set(payload.keys()), {"schema", "command", "summary", "targets"})
        self.assertEqual(1, payload["schema"])
        self.assertEqual("setup status", payload["command"])
        self.assertEqual(
            {
                "total": 17,
                "configured": 0,
                "available": 0,
                "conflict": 0,
                "not_detected": 17,
            },
            payload["summary"],
        )
        self.assertEqual(
            [(t["target"], t["category"]) for t in payload["targets"]],
            list(self.EXPECTED_TARGETS),
        )
        for item in payload["targets"]:
            self.assertEqual(
                set(item.keys()),
                {"target", "category", "state", "recommended_command"},
            )
            self.assertEqual("not_detected", item["state"])
            self.assertIsNone(item["recommended_command"])
        self.assertEqual([], list(self.fake_home.iterdir()))

    def test_status_all_17_targets_configured_available_and_conflict(self) -> None:
        # 1. Host dirs / empty config files make targets available.
        (self.fake_home / ".claude").mkdir(parents=True)
        (self.fake_home / ".claude" / "settings.json").write_text("{}\n", encoding="utf-8")
        (self.fake_home / ".config").mkdir(parents=True)
        (self.fake_home / ".config" / "starship.toml").write_text("add_newline = false\n", encoding="utf-8")
        (self.fake_home / ".config" / "tmux").mkdir(parents=True)
        (self.fake_home / ".config" / "tmux" / "tmux.conf").write_text("set -g mouse on\n", encoding="utf-8")
        (self.fake_home / "Library" / "Application Support" / "xbar" / "plugins").mkdir(parents=True)
        (self.fake_home / ".config" / "tokens" / "raycast").mkdir(parents=True)
        (self.fake_home / ".config" / "sketchybar").mkdir(parents=True)
        (self.fake_home / ".config" / "waybar").mkdir(parents=True)
        (self.fake_home / ".cursor").mkdir(parents=True)
        (self.fake_home / ".codex").mkdir(parents=True)
        (self.fake_home / ".gemini").mkdir(parents=True)
        (self.fake_home / ".codeium" / "windsurf").mkdir(parents=True)
        Path(setup_cli.claude_desktop_mcp_config_path()).parent.mkdir(parents=True)
        Path(setup_cli.opencode_mcp_config_path()).parent.mkdir(parents=True)
        Path(setup_cli.cline_mcp_config_path()).parent.parent.mkdir(parents=True)
        Path(setup_cli.roo_mcp_config_path()).parent.parent.mkdir(parents=True)
        (self.fake_home / ".gemini" / "antigravity").mkdir(parents=True)

        rc, stdout, stderr = self._run_cli(["setup", "status", "--json"])
        self.assertEqual(0, rc, stderr)
        payload = json.loads(stdout)
        self.assertEqual(17, payload["summary"]["available"])
        for item in payload["targets"]:
            self.assertEqual("available", item["state"], item["target"])
            self.assertEqual(
                f"tokens setup {item['target']} --dry-run",
                item["recommended_command"],
            )

        # 2. Configure all 17 targets using the real setup helpers.
        for fn in (
            setup_cli.plan_claude_statusline,
            setup_cli.plan_starship,
            setup_cli.plan_tmux,
            setup_cli.plan_swiftbar,
            setup_cli.plan_raycast,
            setup_cli.plan_sketchybar,
            setup_cli.plan_waybar,
            setup_cli.plan_mcp_claude,
            setup_cli.plan_mcp_cursor,
            setup_cli.plan_mcp_codex,
            setup_cli.plan_mcp_gemini,
            setup_cli.plan_mcp_windsurf,
            setup_cli.plan_mcp_claude_desktop,
            setup_cli.plan_mcp_opencode,
            setup_cli.plan_mcp_cline,
            setup_cli.plan_mcp_roo,
            setup_cli.plan_mcp_antigravity,
        ):
            code, res = fn()
            self.assertEqual(0, code, res)

        rc, stdout, stderr = self._run_cli(["setup", "status", "--json"])
        self.assertEqual(0, rc, stderr)
        payload = json.loads(stdout)
        self.assertEqual(17, payload["summary"]["configured"])
        for item in payload["targets"]:
            self.assertEqual("configured", item["state"], item["target"])
            self.assertEqual(
                f"tokens setup {item['target']} --uninstall",
                item["recommended_command"],
            )

        # 3. Conflict states across all 17 targets.
        (self.fake_home / ".claude" / "settings.json").write_text(
            json.dumps({"statusLine": {"type": "command", "command": "other-tool"}}),
            encoding="utf-8",
        )
        (self.fake_home / ".config" / "starship.toml").write_text(
            '[custom.tokens]\ncommand = "other"\n',
            encoding="utf-8",
        )
        (self.fake_home / ".config" / "tmux" / "tmux.conf").write_text(
            'set -g status-right "#(tokens line)"\n',
            encoding="utf-8",
        )
        (self.fake_home / "Library" / "Application Support" / "xbar" / "plugins" / "tokens.5m.sh").write_text(
            "#!/bin/sh\necho custom\n",
            encoding="utf-8",
        )
        (self.fake_home / ".config" / "tokens" / "raycast" / "tokens-summary.sh").write_text(
            "#!/bin/sh\necho custom\n",
            encoding="utf-8",
        )
        (self.fake_home / ".config" / "sketchybar" / "plugins").mkdir(parents=True, exist_ok=True)
        (self.fake_home / ".config" / "sketchybar" / "plugins" / "tokens.sh").write_text(
            "#!/bin/sh\necho custom\n",
            encoding="utf-8",
        )
        (self.fake_home / ".config" / "waybar" / "scripts").mkdir(parents=True, exist_ok=True)
        (self.fake_home / ".config" / "waybar" / "scripts" / "tokens-waybar.sh").write_text(
            "#!/bin/sh\necho custom\n",
            encoding="utf-8",
        )
        for mcp_path in (
            self.fake_home / ".claude.json",
            self.fake_home / ".cursor" / "mcp.json",
            self.fake_home / ".gemini" / "settings.json",
            self.fake_home / ".codeium" / "windsurf" / "mcp_config.json",
            Path(setup_cli.claude_desktop_mcp_config_path()),
            Path(setup_cli.cline_mcp_config_path()),
            Path(setup_cli.roo_mcp_config_path()),
            self.fake_home / ".gemini" / "config" / "mcp_config.json",
        ):
            mcp_path.parent.mkdir(parents=True, exist_ok=True)
            mcp_path.write_text(
                json.dumps({"mcpServers": {"tokens": {"command": "other", "args": ["serve"]}}}),
                encoding="utf-8",
            )
        Path(setup_cli.opencode_mcp_config_path()).write_text(
            json.dumps({
                "mcp": {
                    "tokens": {"type": "local", "command": ["tokens", "mcp"], "enabled": False}
                }
            }),
            encoding="utf-8",
        )
        (self.fake_home / ".codex" / "config.toml").write_text(
            '[mcp_servers.tokens]\ncommand = "other"\nargs = ["mcp"]\n',
            encoding="utf-8",
        )

        # Wait: ensure managed mcp_entry with extra env keys counts as conflict too.
        (self.fake_home / ".cursor" / "mcp.json").write_text(
            json.dumps({
                "mcpServers": {
                    "tokens": {"command": "tokens", "args": ["mcp"], "env": {"TOKEN": "secret"}}
                }
            }),
            encoding="utf-8",
        )

        rc, stdout, stderr = self._run_cli(["setup", "status", "--json"])
        self.assertEqual(0, rc, stderr)
        payload = json.loads(stdout)
        self.assertEqual(17, payload["summary"]["conflict"])
        for item in payload["targets"]:
            self.assertEqual("conflict", item["state"], item["target"])
            self.assertEqual(
                f"tokens setup {item['target']} --force --dry-run",
                item["recommended_command"],
            )

    def test_status_corrupt_configs_and_markers_report_conflict(self) -> None:
        (self.fake_home / ".claude").mkdir(parents=True)
        (self.fake_home / ".claude" / "settings.json").write_text("{bad json", encoding="utf-8")
        (self.fake_home / ".cursor").mkdir(parents=True)
        (self.fake_home / ".cursor" / "mcp.json").write_text(
            json.dumps({"mcpServers": ["not-a-dict"]}),
            encoding="utf-8",
        )
        (self.fake_home / ".gemini").mkdir(parents=True)
        (self.fake_home / ".gemini" / "settings.json").write_text("[]", encoding="utf-8")
        (self.fake_home / ".config").mkdir(parents=True)
        (self.fake_home / ".config" / "starship.toml").write_text(
            setup_cli.STARSHIP_MARKER_START + "\n",
            encoding="utf-8",
        )
        (self.fake_home / ".codex").mkdir(parents=True)
        (self.fake_home / ".codex" / "config.toml").write_text(
            setup_cli.CODEX_MCP_MARKER_END + "\n",
            encoding="utf-8",
        )
        opencode_cfg = Path(setup_cli.opencode_mcp_config_path())
        opencode_cfg.parent.mkdir(parents=True, exist_ok=True)
        opencode_cfg.write_text(json.dumps({"mcp": ["not-a-dict"]}), encoding="utf-8")

        rc, stdout, stderr = self._run_cli(["setup", "status", "--json"])
        self.assertEqual(0, rc, stderr)
        states = self._state_map(json.loads(stdout))
        for target in (
            "claude-statusline", "mcp-cursor", "mcp-gemini",
            "starship", "mcp-codex", "mcp-opencode",
        ):
            self.assertEqual("conflict", states[target]["state"], target)

    def test_status_honors_env_overrides_and_ignores_generic_xdg(self) -> None:
        # Generic XDG_CONFIG_HOME alone must NOT mark sketchybar/waybar/new MCPs available.
        xdg = Path(self._tmp.name) / "xdg"
        xdg.mkdir()
        with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(xdg)}):
            states = self._state_map(setup_cli.inspect_setup_status(which=lambda _n: None))
            for target in (
                "sketchybar", "waybar", "mcp-claude-desktop",
                "mcp-opencode", "mcp-cline", "mcp-roo", "mcp-antigravity",
            ):
                self.assertEqual("not_detected", states[target]["state"], target)

        override_root = Path(self._tmp.name) / "overrides"
        override_root.mkdir()
        env_overrides = {
            "CLAUDE_CONFIG_DIR": str(override_root / "claude"),
            "STARSHIP_CONFIG": str(override_root / "starship.toml"),
            "TOKENS_TMUX_CONF": str(override_root / "tmux.conf"),
            "TOKENS_CLAUDE_MCP_CONFIG": str(override_root / "claude.json"),
            "TOKENS_CURSOR_MCP_CONFIG": str(override_root / "cursor.json"),
            "CODEX_HOME": str(override_root / "codex"),
            "TOKENS_GEMINI_SETTINGS": str(override_root / "gemini.json"),
            "TOKENS_WINDSURF_MCP_CONFIG": str(override_root / "windsurf.json"),
            "CLAUDE_DESKTOP_CONFIG_PATH": str(override_root / "claude_desktop.json"),
            "OPENCODE_CONFIG_DIR": str(override_root / "opencode"),
            "CLINE_MCP_SETTINGS_PATH": str(override_root / "cline_mcp_settings.json"),
            "ROO_MCP_SETTINGS_PATH": str(override_root / "roo_mcp_settings.json"),
            "TOKENS_ANTIGRAVITY_MCP_CONFIG": str(override_root / "antigravity_mcp_config.json"),
            "TOKENS_SWIFTBAR_DIR": str(override_root / "swiftbar"),
            "TOKENS_RAYCAST_DIR": str(override_root / "raycast"),
            "TOKENS_SKETCHYBAR_DIR": str(override_root / "sketchybar"),
            "TOKENS_WAYBAR_DIR": str(override_root / "waybar"),
        }
        with mock.patch.dict(os.environ, env_overrides):
            states = self._state_map(setup_cli.inspect_setup_status(which=lambda _n: None))
            for target, _cat in self.EXPECTED_TARGETS:
                self.assertEqual("available", states[target]["state"], target)

        # TOKENS_CODEX_CONFIG overrides CODEX_HOME.
        alt_codex = override_root / "alt-codex.toml"
        alt_codex.write_text(setup_cli.render_codex_mcp_block() + "\n", encoding="utf-8")
        with mock.patch.dict(
            os.environ,
            {"CODEX_HOME": str(override_root / "empty-codex"), "TOKENS_CODEX_CONFIG": str(alt_codex)},
        ):
            states = self._state_map(setup_cli.inspect_setup_status(which=lambda _n: None))
            self.assertEqual("configured", states["mcp-codex"]["state"])

        # OPENCODE_CONFIG_PATH overrides OPENCODE_CONFIG_DIR.
        alt_opencode = override_root / "alt-opencode.json"
        alt_opencode.write_text(setup_cli.render_opencode_mcp_snippet() + "\n", encoding="utf-8")
        with mock.patch.dict(
            os.environ,
            {
                "OPENCODE_CONFIG_DIR": str(override_root / "empty-opencode"),
                "OPENCODE_CONFIG_PATH": str(alt_opencode),
            },
        ):
            states = self._state_map(setup_cli.inspect_setup_status(which=lambda _n: None))
            self.assertEqual("configured", states["mcp-opencode"]["state"])

    def test_status_privacy_canary_zero_paths_zero_secrets_zero_siblings(self) -> None:
        canary_dir = Path(self._tmp.name) / "CANARY_DIR_987654"
        canary_dir.mkdir()
        canary_secret = "sk-ant-CANARY-SECRET-XYZ-999"
        canary_sibling = "private_corp_internal_mcp"
        canary_cmd = "my-private-canary-statusline --key SECRET123"

        claude_dir = canary_dir / "claude"
        claude_dir.mkdir()
        (claude_dir / "settings.json").write_text(
            json.dumps({
                "statusLine": {"type": "command", "command": canary_cmd},
                "apiKey": canary_secret,
            }),
            encoding="utf-8",
        )
        cursor_cfg = canary_dir / "cursor-mcp.json"
        cursor_cfg.write_text(
            json.dumps({
                "mcpServers": {
                    canary_sibling: {"command": "node", "env": {"API_KEY": canary_secret}},
                    "tokens": {"command": canary_cmd, "args": ["mcp"], "env": {"K": canary_secret}},
                }
            }),
            encoding="utf-8",
        )
        opencode_cfg = canary_dir / "opencode.json"
        opencode_cfg.write_text(
            json.dumps({
                "mcp": {
                    canary_sibling: {
                        "type": "remote",
                        "url": "https://internal.example.invalid",
                        "headers": {"Authorization": f"Bearer {canary_secret}"},
                    },
                    "tokens": {
                        "type": "local",
                        "command": [canary_cmd, "mcp"],
                        "enabled": False,
                        "environment": {"TOKEN": canary_secret},
                    },
                }
            }),
            encoding="utf-8",
        )

        with mock.patch.dict(
            os.environ,
            {
                "CLAUDE_CONFIG_DIR": str(claude_dir),
                "TOKENS_CURSOR_MCP_CONFIG": str(cursor_cfg),
                "OPENCODE_CONFIG_PATH": str(opencode_cfg),
            },
        ):
            for argv in (
                ["setup", "status", "--json"],
                ["setup", "status", "--lang", "en"],
                ["setup", "status", "--lang", "zh"],
            ):
                rc, stdout, stderr = self._run_cli(argv)
                self.assertEqual(0, rc, stderr)
                self.assertEqual("", stderr)
                for leak in (
                    str(self.fake_home),
                    str(canary_dir),
                    "CANARY_DIR_987654",
                    canary_secret,
                    canary_sibling,
                    canary_cmd,
                    "SECRET123",
                ):
                    self.assertNotIn(leak, stdout, f"leaked {leak!r} in {argv}")
                if "--json" in argv:
                    payload = json.loads(stdout)
                    for item in payload["targets"]:
                        for val in item.values():
                            if isinstance(val, str):
                                self.assertNotIn("/", val)
                                self.assertNotIn("\\", val)

    def test_status_list_alias_bilingual_output_and_help(self) -> None:
        rc_s, out_s, _ = self._run_cli(["setup", "status", "--json"])
        rc_l, out_l, _ = self._run_cli(["setup", "list", "--json"])
        self.assertEqual(0, rc_s)
        self.assertEqual(0, rc_l)
        self.assertEqual(json.loads(out_s), json.loads(out_l))

        rc_en, out_en, _ = self._run_cli(["setup", "status", "--lang", "en"])
        self.assertEqual(0, rc_en)
        self.assertIn("Status bars & menus", out_en)
        self.assertIn("MCP clients", out_en)
        self.assertIn("Summary: 17 targets", out_en)

        rc_zh, out_zh, _ = self._run_cli(["setup", "list", "--lang", "zh"])
        self.assertEqual(0, rc_zh)
        self.assertIn("状态栏与菜单", out_zh)
        self.assertIn("MCP 客户端", out_zh)
        self.assertIn("汇总：共 17 项", out_zh)

        with mock.patch.dict(os.environ, {"TOKENS_LANG": "zh"}):
            rc_env, out_env, _ = self._run_cli(["setup", "status"])
            self.assertEqual(0, rc_env)
            self.assertIn("本地集成配置状态", out_env)

        for help_argv, marker in (
            (["setup", "--help"], "status"),
            (["setup", "--help", "--lang", "zh"], "status"),
            (["setup", "status", "--help"], "read-only"),
            (["setup", "status", "-h", "--lang", "zh"], "只读"),
            (["setup", "list", "--help"], "read-only"),
        ):
            rc_h, out_h, err_h = self._run_cli(help_argv)
            self.assertEqual(0, rc_h, err_h)
            self.assertIn(marker, out_h)

    def test_status_rejects_mutation_flags_with_exit_2_single_line(self) -> None:
        bad_cases = (
            ["--dry-run"],
            ["--uninstall"],
            ["--force"],
            ["--print"],
            ["--command"],
            ["--command", "echo hi"],
            ["--command=echo hi"],
        )
        for verb in ("status", "list"):
            for extra in bad_cases:
                with self.subTest(verb=verb, extra=extra, lang="en"):
                    rc, stdout, stderr = self._run_cli(["setup", verb, *extra, "--lang", "en"])
                    self.assertEqual(2, rc)
                    self.assertEqual("", stdout)
                    lines = stderr.splitlines()
                    self.assertEqual(1, len(lines), repr(stderr))
                    self.assertIn("cannot be used", lines[0])
                with self.subTest(verb=verb, extra=extra, lang="zh"):
                    rc, stdout, stderr = self._run_cli(["setup", verb, *extra, "--lang", "zh"])
                    self.assertEqual(2, rc)
                    self.assertEqual("", stdout)
                    lines = stderr.splitlines()
                    self.assertEqual(1, len(lines), repr(stderr))
                    self.assertIn("只读命令", lines[0])

        rc_h, out_h, err_h = self._run_cli(["setup", "status", "--help", "--dry-run"])
        self.assertEqual(0, rc_h, err_h)
        self.assertIn("read-only", out_h)

    def test_status_windows_cp1252_ascii_fallback(self) -> None:
        (self.fake_home / ".claude").mkdir(parents=True)
        setup_cli.plan_claude_statusline()
        (self.fake_home / ".cursor").mkdir(parents=True)
        (self.fake_home / ".gemini").mkdir(parents=True)
        (self.fake_home / ".gemini" / "settings.json").write_text("{bad", encoding="utf-8")

        buf = io.BytesIO()
        cp_stream = io.TextIOWrapper(buf, encoding="cp1252", errors="strict")
        rc = setup_cli.run_cli(["setup", "status", "--lang", "en"], stream=cp_stream)
        cp_stream.flush()
        text = buf.getvalue().decode("cp1252")
        self.assertEqual(0, rc)
        self.assertIn("[+]", text)
        self.assertIn("[o]", text)
        self.assertIn("[!]", text)
        self.assertIn("[-]", text)
        for ch in ("✓", "○", "·"):
            self.assertNotIn(ch, text)

    def test_status_category_filter_and_validation(self) -> None:
        rc_mcp, out_mcp, err_mcp = self._run_cli(["setup", "status", "--category", "mcp", "--json"])
        self.assertEqual(0, rc_mcp, err_mcp)
        p_mcp = json.loads(out_mcp)
        self.assertEqual(10, p_mcp["summary"]["total"])
        self.assertEqual(
            [t["target"] for t in p_mcp["targets"]],
            [t for t, cat in self.EXPECTED_TARGETS if cat == "mcp"],
        )

        rc_bar, out_bar, err_bar = self._run_cli(["setup", "list", "--category=statusbar", "--json"])
        self.assertEqual(0, rc_bar, err_bar)
        p_bar = json.loads(out_bar)
        self.assertEqual(7, p_bar["summary"]["total"])
        self.assertEqual(
            [t["target"] for t in p_bar["targets"]],
            [t for t, cat in self.EXPECTED_TARGETS if cat == "statusbar"],
        )

        # Text output omits empty category headings.
        rc_txt, out_txt, _ = self._run_cli(["setup", "status", "--category", "mcp", "--lang", "en"])
        self.assertEqual(0, rc_txt)
        self.assertIn("MCP clients", out_txt)
        self.assertNotIn("Status bars & menus", out_txt)
        self.assertIn("Summary: 10 targets", out_txt)

        rc_zh, out_zh, _ = self._run_cli(["setup", "status", "--category", "statusbar", "--lang", "zh"])
        self.assertEqual(0, rc_zh)
        self.assertIn("状态栏与菜单", out_zh)
        self.assertNotIn("MCP 客户端", out_zh)
        self.assertIn("汇总：共 7 项", out_zh)

        # Mutation flags still rejected alongside --category.
        rc_mut, out_mut, err_mut = self._run_cli(["setup", "status", "--category", "mcp", "--dry-run"])
        self.assertEqual(2, rc_mut)
        self.assertEqual("", out_mut)
        self.assertIn("cannot be used", err_mut)

        # Invalid category rejected cleanly.
        rc_bad, _, err_bad = self._run_cli(["setup", "status", "--category", "bogus"])
        self.assertEqual(2, rc_bad)
        self.assertIn("--category", err_bad)
        with self.assertRaises(ValueError):
            setup_cli.inspect_setup_status(category="bogus")

    def test_status_zero_heavy_imports(self) -> None:
        code = (
            "import sys\n"
            "from tokens_cli import cli\n"
            "sys.argv = ['tokens', 'setup', 'status', '--json']\n"
            "try:\n"
            "    rc = cli.main()\n"
            "except SystemExit as e:\n"
            "    rc = e.code\n"
            "assert rc == 0, rc\n"
            "heavy = [m for m in ('tokens_cli.readers', 'tokens_cli.outcomes', "
            "'tokens_cli.report_dashboard', 'tokens_cli.doctor', 'tokens_cli.config', "
            "'tokens_cli.mcp_server') if m in sys.modules]\n"
            "assert not heavy, heavy\n"
        )
        proc = subprocess.run(
            [sys.executable, "-c", code],
            env=_subprocess_env(self.fake_home),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
        )
        self.assertEqual(0, proc.returncode, (proc.stderr or "") + (proc.stdout or ""))
        payload = json.loads(proc.stdout)
        self.assertEqual(1, payload["schema"])
        self.assertEqual(17, payload["summary"]["total"])

    def test_status_fix_hints_json_and_text_bilingual(self) -> None:
        # 1. Empty home: all not_detected -> empty next_commands and ready message.
        rc, out, err = self._run_cli(["setup", "status", "--fix-hints", "--json"])
        self.assertEqual(0, rc, err)
        self.assertEqual("", err)
        payload = json.loads(out)
        self.assertIn("next_commands", payload)
        self.assertEqual([], payload["next_commands"])
        for item in payload["targets"]:
            self.assertIn("suggested_command", item)
            self.assertIsNone(item["suggested_command"])
        self.assertEqual([], list(self.fake_home.iterdir()))

        rc_l, out_l, _ = self._run_cli(["setup", "list", "--fix-hints", "--json"])
        self.assertEqual(0, rc_l)
        self.assertEqual(payload, json.loads(out_l))

        rc_en, out_en, _ = self._run_cli(["setup", "status", "--fix-hints", "--lang", "en"])
        self.assertEqual(0, rc_en)
        self.assertIn("All detected integrations are configured.", out_en)
        self.assertNotIn("Next steps:", out_en)

        rc_zh, out_zh, _ = self._run_cli(["setup", "list", "--fix-hints", "--lang", "zh"])
        self.assertEqual(0, rc_zh)
        self.assertIn("所有已检测集成均已就绪。", out_zh)
        self.assertNotIn("下一步建议：", out_zh)

        # 2. Mixed states: configured, available, conflict, not_detected.
        # Note: creating ~/.claude also makes mcp-claude detected as available.
        (self.fake_home / ".claude").mkdir(parents=True)
        setup_cli.plan_claude_statusline()
        (self.fake_home / ".cursor").mkdir(parents=True)
        (self.fake_home / ".gemini").mkdir(parents=True)
        (self.fake_home / ".gemini" / "settings.json").write_text("{bad json", encoding="utf-8")

        # Default (without --fix-hints) preserves original schema untouched.
        rc_def, out_def, _ = self._run_cli(["setup", "status", "--json"])
        self.assertEqual(0, rc_def)
        p_def = json.loads(out_def)
        self.assertNotIn("next_commands", p_def)
        for item in p_def["targets"]:
            self.assertNotIn("suggested_command", item)

        rc, out, err = self._run_cli(["setup", "status", "--fix-hints", "--json"])
        self.assertEqual(0, rc, err)
        payload = json.loads(out)
        states = self._state_map(payload)
        self.assertEqual("configured", states["claude-statusline"]["state"])
        self.assertIsNone(states["claude-statusline"]["suggested_command"])
        self.assertEqual("available", states["mcp-claude"]["state"])
        self.assertEqual("tokens setup mcp-claude", states["mcp-claude"]["suggested_command"])
        self.assertEqual("available", states["mcp-cursor"]["state"])
        self.assertEqual("tokens setup mcp-cursor", states["mcp-cursor"]["suggested_command"])
        self.assertEqual("conflict", states["mcp-gemini"]["state"])
        self.assertEqual(
            "tokens setup mcp-gemini --dry-run",
            states["mcp-gemini"]["suggested_command"],
        )
        self.assertEqual("not_detected", states["mcp-roo"]["state"])
        self.assertIsNone(states["mcp-roo"]["suggested_command"])
        self.assertEqual(
            [
                "tokens setup mcp-claude",
                "tokens setup mcp-cursor",
                "tokens setup mcp-gemini --dry-run",
            ],
            payload["next_commands"],
        )

        # EN text Next steps block
        rc_en, out_en, _ = self._run_cli(["setup", "status", "--fix-hints", "--lang", "en"])
        self.assertEqual(0, rc_en)
        self.assertIn("Next steps:", out_en)
        next_block_en = out_en.split("Next steps:", 1)[1]
        self.assertIn("tokens setup mcp-claude", next_block_en)
        self.assertIn("tokens setup mcp-cursor", next_block_en)
        self.assertIn("tokens setup mcp-cursor --dry-run", next_block_en)
        self.assertIn("tokens setup mcp-gemini --dry-run", next_block_en)
        self.assertIn("--force", next_block_en)
        self.assertNotIn("claude-statusline", next_block_en)

        # ZH text Next steps block
        rc_zh, out_zh, _ = self._run_cli(["setup", "list", "--fix-hints", "--lang", "zh"])
        self.assertEqual(0, rc_zh)
        self.assertIn("下一步建议：", out_zh)
        next_block_zh = out_zh.split("下一步建议：", 1)[1]
        self.assertIn("tokens setup mcp-claude", next_block_zh)
        self.assertIn("tokens setup mcp-cursor", next_block_zh)
        self.assertIn("演练：tokens setup mcp-cursor --dry-run", next_block_zh)
        self.assertIn("tokens setup mcp-gemini --dry-run", next_block_zh)
        self.assertIn("--force", next_block_zh)
        self.assertNotIn("claude-statusline", next_block_zh)

        # --category linkage
        rc_mcp, out_mcp, _ = self._run_cli(
            ["setup", "status", "--category", "mcp", "--fix-hints", "--json"]
        )
        self.assertEqual(0, rc_mcp)
        self.assertEqual(
            [
                "tokens setup mcp-claude",
                "tokens setup mcp-cursor",
                "tokens setup mcp-gemini --dry-run",
            ],
            json.loads(out_mcp)["next_commands"],
        )
        rc_bar, out_bar, _ = self._run_cli(
            ["setup", "status", "--category", "statusbar", "--fix-hints", "--json"]
        )
        self.assertEqual(0, rc_bar)
        self.assertEqual([], json.loads(out_bar)["next_commands"])
        rc_bar_txt, out_bar_txt, _ = self._run_cli(
            ["setup", "status", "--category", "statusbar", "--fix-hints", "--lang", "en"]
        )
        self.assertEqual(0, rc_bar_txt)
        self.assertIn("All detected integrations are configured.", out_bar_txt)

    def test_status_strict_exit_codes_and_category_filter(self) -> None:
        # Empty home (only not_detected) passes --strict with exit 0.
        rc, out, err = self._run_cli(["setup", "status", "--strict"])
        self.assertEqual(0, rc, err)
        self.assertNotIn("Strict check failed", out)

        rc_l, out_l, _ = self._run_cli(["setup", "list", "--strict", "--json"])
        self.assertEqual(0, rc_l)
        self.assertEqual(0, json.loads(out_l)["summary"]["conflict"])

        # Available + configured without conflict still passes --strict with exit 0.
        (self.fake_home / ".claude").mkdir(parents=True)
        setup_cli.plan_claude_statusline()
        (self.fake_home / ".config" / "tmux").mkdir(parents=True)
        (self.fake_home / ".cursor").mkdir(parents=True)
        rc, out, err = self._run_cli(["setup", "status", "--strict", "--fix-hints", "--lang", "en"])
        self.assertEqual(0, rc, err)
        self.assertIn("Next steps:", out)
        self.assertNotIn("Strict check failed", out)

        rc_j, out_j, _ = self._run_cli(["setup", "status", "--strict", "--json"])
        self.assertEqual(0, rc_j)
        self.assertEqual(0, json.loads(out_j)["summary"]["conflict"])

        # Introduce a single conflict in MCP category.
        (self.fake_home / ".gemini").mkdir(parents=True)
        (self.fake_home / ".gemini" / "settings.json").write_text("{bad", encoding="utf-8")

        rc_en, out_en, err_en = self._run_cli(
            ["setup", "status", "--strict", "--fix-hints", "--lang", "en"]
        )
        self.assertEqual(1, rc_en)
        self.assertEqual("", err_en)
        self.assertIn("Next steps:", out_en)
        self.assertIn("Strict check failed: 1 conflict(s) detected.", out_en)

        rc_zh, out_zh, err_zh = self._run_cli(["setup", "list", "--strict", "--lang", "zh"])
        self.assertEqual(1, rc_zh)
        self.assertEqual("", err_zh)
        self.assertIn("严格检查未通过：检测到 1 项冲突。", out_zh)

        rc_json, out_json, err_json = self._run_cli(["setup", "status", "--strict", "--json"])
        self.assertEqual(1, rc_json)
        self.assertEqual("", err_json)
        self.assertEqual(1, json.loads(out_json)["summary"]["conflict"])

        # Category filtering scopes --strict properly.
        rc_mcp, out_mcp, _ = self._run_cli(
            ["setup", "status", "--strict", "--category", "mcp", "--json"]
        )
        self.assertEqual(1, rc_mcp)
        self.assertEqual(1, json.loads(out_mcp)["summary"]["conflict"])

        rc_bar, out_bar, _ = self._run_cli(
            ["setup", "status", "--strict", "--category", "statusbar", "--json"]
        )
        self.assertEqual(0, rc_bar)
        self.assertEqual(0, json.loads(out_bar)["summary"]["conflict"])

        # Mutation flags remain rejected with exit 2 alongside --fix-hints/--strict.
        for extra in (["--dry-run"], ["--uninstall"], ["--force"], ["--print"], ["--command", "x"]):
            rc_mut, out_mut, err_mut = self._run_cli(
                ["setup", "status", "--fix-hints", "--strict", *extra]
            )
            self.assertEqual(2, rc_mut)
            self.assertEqual("", out_mut)
            self.assertEqual(1, len(err_mut.splitlines()))
            self.assertIn("cannot be used", err_mut)

    def test_status_only_flags_rejected_on_other_targets_exit_2_single_line(self) -> None:
        targets = (
            "claude-statusline",
            "starship",
            "tmux",
            "mcp-claude",
            "mcp-cursor",
            "mcp-codex",
            "waybar",
        )
        for target in targets:
            for flag in ("--fix-hints", "--strict", "--strict=1"):
                with self.subTest(target=target, flag=flag, lang="en"):
                    rc, out, err = self._run_cli(["setup", target, flag, "--lang", "en"])
                    self.assertEqual(2, rc)
                    self.assertEqual("", out)
                    lines = err.splitlines()
                    self.assertEqual(1, len(lines), repr(err))
                    self.assertIn("only supported", lines[0])
                with self.subTest(target=target, flag=flag, lang="zh"):
                    rc, out, err = self._run_cli(["setup", target, flag, "--lang", "zh"])
                    self.assertEqual(2, rc)
                    self.assertEqual("", out)
                    lines = err.splitlines()
                    self.assertEqual(1, len(lines), repr(err))
                    self.assertIn("仅支持", lines[0])

        # --help still takes precedence.
        rc_h, out_h, err_h = self._run_cli(["setup", "claude-statusline", "--help", "--strict"])
        self.assertEqual(0, rc_h, err_h)
        self.assertIn("statusLine", out_h)

        # --command=<value> containing a status-only flag string is not misclassified.
        (self.fake_home / ".claude").mkdir(parents=True)
        rc_cmd, _, err_cmd = self._run_cli(
            ["setup", "claude-statusline", "--dry-run", "--command=echo --fix-hints"]
        )
        self.assertNotIn("only supported", err_cmd)
        self.assertEqual(0, rc_cmd, err_cmd)

    def test_status_fix_hints_strict_readonly_privacy_and_cp1252(self) -> None:
        canary_dir = Path(self._tmp.name) / "CANARY_HINTS_DIR"
        canary_dir.mkdir()
        canary_secret = "sk-ant-HINTS-CANARY-777"
        canary_sibling = "internal_hints_mcp"
        canary_cmd = "private-hints-cmd --tok HINTSECRET"

        claude_dir = canary_dir / "claude"
        claude_dir.mkdir()
        (claude_dir / "settings.json").write_text(
            json.dumps({
                "statusLine": {"type": "command", "command": canary_cmd},
                "apiKey": canary_secret,
            }),
            encoding="utf-8",
        )
        cursor_cfg = canary_dir / "cursor.json"
        cursor_cfg.write_text(
            json.dumps({
                "mcpServers": {
                    canary_sibling: {"command": "node", "env": {"KEY": canary_secret}},
                }
            }),
            encoding="utf-8",
        )

        # Snapshot fake_home and canary_dir before running status --fix-hints --strict.
        def _snapshot(root: Path) -> list[tuple[str, int]]:
            if not root.exists():
                return []
            items: list[tuple[str, int]] = []
            for p in sorted(root.rglob("*")):
                items.append((str(p.relative_to(root)), p.stat().st_mtime_ns))
            return items

        before_home = _snapshot(self.fake_home)
        before_canary = _snapshot(canary_dir)

        with mock.patch.dict(
            os.environ,
            {
                "CLAUDE_CONFIG_DIR": str(claude_dir),
                "TOKENS_CURSOR_MCP_CONFIG": str(cursor_cfg),
            },
        ), mock.patch.object(config, "CLAUDE_PROJECTS", str(claude_dir / "projects")):
            for argv in (
                ["setup", "status", "--fix-hints", "--strict", "--json"],
                ["setup", "status", "--fix-hints", "--strict", "--lang", "en"],
                ["setup", "status", "--fix-hints", "--strict", "--lang", "zh"],
            ):
                rc, stdout, stderr = self._run_cli(argv)
                self.assertEqual(1, rc, stderr)
                self.assertEqual("", stderr)
                for leak in (
                    str(self.fake_home),
                    str(canary_dir),
                    "CANARY_HINTS_DIR",
                    canary_secret,
                    canary_sibling,
                    canary_cmd,
                    "HINTSECRET",
                ):
                    self.assertNotIn(leak, stdout, f"leaked {leak!r} in {argv}")
                if "--json" in argv:
                    payload = json.loads(stdout)
                    for cmd in payload["next_commands"]:
                        self.assertNotIn("/", cmd)
                        self.assertNotIn("\\", cmd)
                    for item in payload["targets"]:
                        sc = item["suggested_command"]
                        if sc is not None:
                            self.assertNotIn("/", sc)
                            self.assertNotIn("\\", sc)

            # cp1252 strict encoding check for EN output with hints + strict failure.
            buf = io.BytesIO()
            cp_stream = io.TextIOWrapper(buf, encoding="cp1252", errors="strict")
            rc_cp = setup_cli.run_cli(
                ["setup", "status", "--fix-hints", "--strict", "--lang", "en"],
                stream=cp_stream,
            )
            cp_stream.flush()
            text = buf.getvalue().decode("cp1252")
            self.assertEqual(1, rc_cp)
            self.assertIn("Next steps:", text)
            self.assertIn("Strict check failed:", text)
            self.assertIn("tokens setup mcp-cursor", text)
            self.assertIn("tokens setup claude-statusline --dry-run", text)

        self.assertEqual(before_home, _snapshot(self.fake_home))
        self.assertEqual(before_canary, _snapshot(canary_dir))

    def _assert_bash_syntax_ok(self, script_text: str) -> None:
        bash = _REAL_SHUTIL_WHICH("bash")
        if bash is None:
            return
        proc = subprocess.run(
            [bash, "-n"],
            input=script_text,
            text=True,
            encoding="utf-8",
            capture_output=True,
            timeout=15,
        )
        self.assertEqual(0, proc.returncode, f"bash -n failed: {proc.stderr}\n{script_text}")

    def test_status_export_script_empty_and_syntax(self) -> None:
        # Default omitted shell -> bash
        rc_en, out_en, err_en = self._run_cli(["setup", "status", "--export-script", "--lang", "en"])
        self.assertEqual(0, rc_en, err_en)
        self.assertEqual("", err_en)
        self.assertTrue(out_en.startswith("#!/usr/bin/env bash\n"))
        self.assertIn("set -euo pipefail", out_en)
        self.assertIn("No matching integrations to migrate.", out_en)
        self.assertNotIn("\ntokens setup ", out_en)
        self.assertNotIn("--force", out_en)
        self._assert_bash_syntax_ok(out_en)

        # list alias + ZH
        rc_zh, out_zh, err_zh = self._run_cli(["setup", "list", "--export-script", "--lang", "zh"])
        self.assertEqual(0, rc_zh, err_zh)
        self.assertTrue(out_zh.startswith("#!/usr/bin/env bash\n"))
        self.assertIn("没有需要迁移的匹配集成项。", out_zh)
        self._assert_bash_syntax_ok(out_zh)

        # PowerShell empty
        rc_ps, out_ps, err_ps = self._run_cli(
            ["setup", "status", "--export-script", "powershell", "--lang", "en"]
        )
        self.assertEqual(0, rc_ps, err_ps)
        self.assertTrue(out_ps.startswith('$ErrorActionPreference = "Stop"\n'))
        self.assertNotIn("#!/usr/bin/env bash", out_ps)
        self.assertIn("No matching integrations to migrate.", out_ps)
        self.assertNotIn("\ntokens setup ", out_ps)
        self.assertNotIn("--force", out_ps)

        # Strict zero writes on empty fake_home
        self.assertEqual([], list(self.fake_home.iterdir()))

    def test_status_export_script_default_vs_include_available_conflicts_and_category(self) -> None:
        # Configured: claude-statusline (statusbar), mcp-claude (mcp)
        (self.fake_home / ".claude").mkdir(parents=True)
        self.assertEqual(0, setup_cli.plan_claude_statusline()[0])
        self.assertEqual(0, setup_cli.plan_mcp_claude()[0])

        # Available: tmux (statusbar), mcp-cursor (mcp)
        (self.fake_home / ".config" / "tmux").mkdir(parents=True)
        (self.fake_home / ".cursor").mkdir(parents=True)

        # Conflict: starship (statusbar), mcp-gemini (mcp)
        (self.fake_home / ".config" / "starship.toml").write_text(
            '[custom.tokens]\ncommand = "custom-starship-canary"\n',
            encoding="utf-8",
        )
        (self.fake_home / ".gemini").mkdir(parents=True)
        (self.fake_home / ".gemini" / "settings.json").write_text("{bad", encoding="utf-8")

        # 1. Default bash export: configured only + conflict comments without --force.
        rc, out, err = self._run_cli(["setup", "status", "--export-script", "--lang", "en"])
        self.assertEqual(0, rc, err)
        self.assertEqual("", err)
        self.assertTrue(out.startswith("#!/usr/bin/env bash\n"))
        self.assertIn("set -euo pipefail", out)
        exec_lines = [ln for ln in out.splitlines() if ln and not ln.startswith("#") and ln != "set -euo pipefail"]
        self.assertEqual(
            ["tokens setup claude-statusline", "tokens setup mcp-claude"],
            exec_lines,
        )
        self.assertNotIn("--force", out)
        self.assertIn("# conflict: tokens setup starship --dry-run", out)
        self.assertIn("# conflict: tokens setup mcp-gemini --dry-run", out)
        self.assertNotIn("custom-starship-canary", out)
        self.assertNotIn("mcp-roo", out)
        self._assert_bash_syntax_ok(out)

        # 2. --include-available bash export: configured + available, conflicts still commented only.
        rc_all, out_all, err_all = self._run_cli(
            ["setup", "status", "--export-script=bash", "--include-available", "--lang", "en"]
        )
        self.assertEqual(0, rc_all, err_all)
        exec_all = [
            ln for ln in out_all.splitlines()
            if ln and not ln.startswith("#") and ln != "set -euo pipefail"
        ]
        self.assertEqual(
            [
                "tokens setup claude-statusline",
                "tokens setup tmux",
                "tokens setup mcp-claude",
                "tokens setup mcp-cursor",
            ],
            exec_all,
        )
        self.assertIn("# conflict: tokens setup starship --dry-run", out_all)
        self.assertIn("# conflict: tokens setup mcp-gemini --dry-run", out_all)
        self.assertNotIn("--force", out_all)
        self._assert_bash_syntax_ok(out_all)

        # 3. PowerShell + list alias + --include-available + ZH comments.
        rc_ps, out_ps, err_ps = self._run_cli(
            ["setup", "list", "--export-script", "powershell", "--include-available", "--lang", "zh"]
        )
        self.assertEqual(0, rc_ps, err_ps)
        self.assertTrue(out_ps.startswith('$ErrorActionPreference = "Stop"\n'))
        exec_ps = [
            ln for ln in out_ps.splitlines()
            if ln and not ln.startswith("#") and ln != '$ErrorActionPreference = "Stop"'
        ]
        self.assertEqual(
            [
                "tokens setup claude-statusline",
                "tokens setup tmux",
                "tokens setup mcp-claude",
                "tokens setup mcp-cursor",
            ],
            exec_ps,
        )
        self.assertIn("# 冲突：tokens setup starship --dry-run", out_ps)
        self.assertIn("# 冲突：tokens setup mcp-gemini --dry-run", out_ps)
        self.assertNotIn("--force", out_ps)

        # 4. --category linkage (mcp / statusbar).
        rc_mcp, out_mcp, _ = self._run_cli(
            ["setup", "status", "--export-script", "--category", "mcp", "--include-available"]
        )
        self.assertEqual(0, rc_mcp)
        exec_mcp = [
            ln for ln in out_mcp.splitlines()
            if ln and not ln.startswith("#") and ln != "set -euo pipefail"
        ]
        self.assertEqual(["tokens setup mcp-claude", "tokens setup mcp-cursor"], exec_mcp)
        self.assertIn("mcp-gemini", out_mcp)
        self.assertNotIn("claude-statusline", out_mcp)
        self.assertNotIn("starship", out_mcp)
        self._assert_bash_syntax_ok(out_mcp)

        rc_bar, out_bar, _ = self._run_cli(
            ["setup", "status", "--export-script=powershell", "--category", "statusbar"]
        )
        self.assertEqual(0, rc_bar)
        exec_bar = [
            ln for ln in out_bar.splitlines()
            if ln and not ln.startswith("#") and ln != '$ErrorActionPreference = "Stop"'
        ]
        self.assertEqual(["tokens setup claude-statusline"], exec_bar)
        self.assertIn("starship", out_bar)
        self.assertNotIn("mcp-claude", out_bar)
        self.assertNotIn("mcp-gemini", out_bar)

    def test_status_export_script_mutex_invalid_shell_and_target_guards(self) -> None:
        # Mutual exclusion with --json and --strict (EN/ZH, single-line exit 2).
        for argv_tail, flag in (
            (["--export-script", "--json"], "--json"),
            (["--json", "--export-script=powershell"], "--json"),
            (["--export-script", "bash", "--strict"], "--strict"),
            (["--strict", "--export-script"], "--strict"),
        ):
            for target in ("status", "list"):
                with self.subTest(target=target, tail=argv_tail, lang="en"):
                    rc, out, err = self._run_cli(["setup", target, *argv_tail, "--lang", "en"])
                    self.assertEqual(2, rc)
                    self.assertEqual("", out)
                    lines = err.splitlines()
                    self.assertEqual(1, len(lines), repr(err))
                    self.assertIn("cannot be used", lines[0])
                    self.assertIn(flag, lines[0])
                with self.subTest(target=target, tail=argv_tail, lang="zh"):
                    rc, out, err = self._run_cli(["setup", target, *argv_tail, "--lang", "zh"])
                    self.assertEqual(2, rc)
                    self.assertEqual("", out)
                    lines = err.splitlines()
                    self.assertEqual(1, len(lines), repr(err))
                    self.assertIn("不能与", lines[0])
                    self.assertIn(flag, lines[0])

        # Invalid shell names (single-line EN/ZH exit 2, even with newline or Unicode line breaks).
        for bad_shell in ("zsh", "fish", "", "bad\nshell", "bad\u2028shell", "bad\u2029shell", "bad\u0085shell"):
            with self.subTest(bad_shell=bad_shell, lang="en"):
                rc, out, err = self._run_cli(
                    ["setup", "status", f"--export-script={bad_shell}", "--lang", "en"]
                )
                self.assertEqual(2, rc)
                self.assertEqual("", out)
                self.assertEqual(1, len(err.splitlines()), repr(err))
                self.assertIn("unsupported shell", err)
            with self.subTest(bad_shell=bad_shell, lang="zh"):
                rc, out, err = self._run_cli(
                    ["setup", "list", "--export-script", bad_shell, "--lang", "zh"]
                )
                self.assertEqual(2, rc)
                self.assertEqual("", out)
                self.assertEqual(1, len(err.splitlines()), repr(err))
                self.assertIn("不支持的 Shell", err)

        # Mutation flags remain rejected alongside --export-script.
        for mut in (["--dry-run"], ["--uninstall"], ["--force"], ["--print"], ["--command", "x"]):
            rc, out, err = self._run_cli(["setup", "status", "--export-script", *mut, "--lang", "en"])
            self.assertEqual(2, rc)
            self.assertEqual("", out)
            self.assertEqual(1, len(err.splitlines()), repr(err))
            self.assertIn("cannot be used", err)

        # Non-status/list targets reject --export-script and --include-available (EN/ZH exit 2).
        for target in ("claude-statusline", "starship", "mcp-claude", "waybar"):
            for flag_args in (
                ["--export-script"],
                ["--export-script=bash"],
                ["--export-script", "powershell"],
                ["--include-available"],
            ):
                with self.subTest(target=target, flags=flag_args, lang="en"):
                    rc, out, err = self._run_cli(["setup", target, *flag_args, "--lang", "en"])
                    self.assertEqual(2, rc)
                    self.assertEqual("", out)
                    self.assertEqual(1, len(err.splitlines()), repr(err))
                    self.assertIn("only supported", err)
                with self.subTest(target=target, flags=flag_args, lang="zh"):
                    rc, out, err = self._run_cli(["setup", target, *flag_args, "--lang", "zh"])
                    self.assertEqual(2, rc)
                    self.assertEqual("", out)
                    self.assertEqual(1, len(err.splitlines()), repr(err))
                    self.assertIn("仅支持", err)

        # --command="--export-script" value exemption preserved.
        (self.fake_home / ".claude").mkdir(parents=True)
        rc_ex, _, err_ex = self._run_cli(
            ["setup", "claude-statusline", "--dry-run", "--command=--export-script"]
        )
        self.assertNotIn("only supported", err_ex)
        self.assertEqual(0, rc_ex, err_ex)

        # --help takes precedence.
        rc_h1, out_h1, err_h1 = self._run_cli(["setup", "status", "--help", "--export-script", "bad"])
        self.assertEqual(0, rc_h1, err_h1)
        self.assertIn("--export-script", out_h1)
        self.assertIn("--include-available", out_h1)

        rc_h2, out_h2, err_h2 = self._run_cli(["setup", "status", "--export-script", "--help", "--lang", "zh"])
        self.assertEqual(0, rc_h2, err_h2)
        self.assertIn("--export-script", out_h2)
        self.assertIn("--include-available", out_h2)

        rc_h3, out_h3, err_h3 = self._run_cli(["setup", "claude-statusline", "--help", "--export-script"])
        self.assertEqual(0, rc_h3, err_h3)
        self.assertIn("statusLine", out_h3)

    def test_status_export_script_readonly_privacy_whitelist_and_cp1252(self) -> None:
        canary_dir = Path(self._tmp.name) / "CANARY_EXPORT_DIR"
        canary_dir.mkdir()
        canary_secret = "sk-ant-EXPORT-CANARY-888"
        canary_sibling = "internal_export_sibling_mcp"
        canary_cmd = "private-export-cmd --tok EXPSECRET"

        claude_dir = canary_dir / "claude"
        claude_dir.mkdir()
        (claude_dir / "settings.json").write_text(
            json.dumps({
                "statusLine": {"type": "command", "command": canary_cmd},
                "apiKey": canary_secret,
            }),
            encoding="utf-8",
        )
        cursor_cfg = canary_dir / "cursor.json"
        cursor_cfg.write_text(
            json.dumps({
                "mcpServers": {
                    canary_sibling: {"command": "node", "env": {"KEY": canary_secret}},
                    "tokens": {"command": "tokens", "args": ["mcp"]},
                }
            }),
            encoding="utf-8",
        )
        codex_dir = canary_dir / "codex"
        codex_dir.mkdir()

        def _snapshot(root: Path) -> list[tuple[str, int]]:
            if not root.exists():
                return []
            return [
                (str(p.relative_to(root)), p.stat().st_mtime_ns)
                for p in sorted(root.rglob("*"))
            ]

        before_home = _snapshot(self.fake_home)
        before_canary = _snapshot(canary_dir)

        with mock.patch.dict(
            os.environ,
            {
                "CLAUDE_CONFIG_DIR": str(claude_dir),
                "TOKENS_CURSOR_MCP_CONFIG": str(cursor_cfg),
                "CODEX_HOME": str(codex_dir),
            },
        ), mock.patch.object(config, "CLAUDE_PROJECTS", str(claude_dir / "projects")):
            for shell in ("bash", "powershell"):
                for lang in ("en", "zh"):
                    rc, stdout, stderr = self._run_cli(
                        [
                            "setup", "status",
                            "--export-script", shell,
                            "--include-available",
                            "--lang", lang,
                        ]
                    )
                    self.assertEqual(0, rc, stderr)
                    self.assertEqual("", stderr)
                    self.assertIn("tokens setup mcp-cursor", stdout)
                    self.assertIn("tokens setup mcp-codex", stdout)
                    self.assertNotIn("--force", stdout)
                    for leak in (
                        str(self.fake_home),
                        str(canary_dir),
                        "CANARY_EXPORT_DIR",
                        canary_secret,
                        canary_sibling,
                        canary_cmd,
                        "EXPSECRET",
                    ):
                        self.assertNotIn(leak, stdout, f"leaked {leak!r} in {shell}/{lang}")
                    if shell == "bash":
                        self._assert_bash_syntax_ok(stdout)

                # Strict cp1252 check for EN output
                buf = io.BytesIO()
                cp_stream = io.TextIOWrapper(buf, encoding="cp1252", errors="strict")
                rc_cp = setup_cli.run_cli(
                    [
                        "setup", "status",
                        "--export-script", shell,
                        "--include-available",
                        "--lang", "en",
                    ],
                    stream=cp_stream,
                )
                cp_stream.flush()
                text = buf.getvalue().decode("cp1252")
                self.assertEqual(0, rc_cp)
                self.assertIn("tokens setup mcp-cursor", text)
                self.assertIn("tokens setup claude-statusline --dry-run", text)

        self.assertEqual(before_home, _snapshot(self.fake_home))
        self.assertEqual(before_canary, _snapshot(canary_dir))

        # Whitelist guard: untrusted target names are silently dropped.
        injected = setup_cli.format_setup_export_script(
            {
                "targets": [
                    {"target": "mcp-claude", "state": "configured"},
                    {"target": "bad; rm -rf /", "state": "configured"},
                    {"target": "../evil", "state": "conflict"},
                ]
            },
            shell="bash",
            lang="en",
        )
        self.assertIn("tokens setup mcp-claude", injected)
        self.assertNotIn("rm -rf", injected)
        self.assertNotIn("../evil", injected)
        self._assert_bash_syntax_ok(injected)

        # Fresh subprocess: zero heavy imports.
        code = (
            "import sys\n"
            "from tokens_cli import cli\n"
            "try:\n"
            "    cli.main(['setup', 'status', '--export-script', 'bash'])\n"
            "except SystemExit as e:\n"
            "    assert e.code == 0\n"
            "heavy = [m for m in ('tokens_cli.readers', 'tokens_cli.outcomes', "
            "'tokens_cli.report_dashboard', 'tokens_cli.doctor', 'tokens_cli.mcp_server') "
            "if m in sys.modules]\n"
            "assert not heavy, heavy\n"
        )
        proc = subprocess.run(
            [sys.executable, "-c", code],
            env=_subprocess_env(self.fake_home),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )
        self.assertEqual(0, proc.returncode, proc.stderr + proc.stdout)

    def test_status_export_uninstall_empty_and_syntax(self) -> None:
        self.assertIsNotNone(_REAL_SHUTIL_WHICH("bash"), "real bash required for syntax check")

        # Default omitted shell -> bash
        rc_en, out_en, err_en = self._run_cli(["setup", "status", "--export-uninstall", "--lang", "en"])
        self.assertEqual(0, rc_en, err_en)
        self.assertEqual("", err_en)
        self.assertTrue(out_en.startswith("#!/usr/bin/env bash\n"))
        self.assertIn("set -euo pipefail", out_en)
        self.assertIn("No installed tokens-managed integrations to uninstall.", out_en)
        self.assertNotIn("\ntokens setup ", out_en)
        self.assertNotIn("--force", out_en)
        self._assert_bash_syntax_ok(out_en)

        # list alias + ZH
        rc_zh, out_zh, err_zh = self._run_cli(["setup", "list", "--export-uninstall", "--lang", "zh"])
        self.assertEqual(0, rc_zh, err_zh)
        self.assertTrue(out_zh.startswith("#!/usr/bin/env bash\n"))
        self.assertIn("没有可卸载的已安装 tokens 管理集成项。", out_zh)
        self.assertNotIn("\ntokens setup ", out_zh)
        self._assert_bash_syntax_ok(out_zh)

        # PowerShell empty
        rc_ps, out_ps, err_ps = self._run_cli(
            ["setup", "status", "--export-uninstall", "powershell", "--lang", "en"]
        )
        self.assertEqual(0, rc_ps, err_ps)
        self.assertTrue(out_ps.startswith('$ErrorActionPreference = "Stop"\n'))
        self.assertNotIn("#!/usr/bin/env bash", out_ps)
        self.assertIn("No installed tokens-managed integrations to uninstall.", out_ps)
        self.assertNotIn("\ntokens setup ", out_ps)
        self.assertNotIn("--force", out_ps)

        # Strict zero writes on empty fake_home
        self.assertEqual([], list(self.fake_home.iterdir()))

    def test_status_export_uninstall_installed_conflicts_available_and_category(self) -> None:
        self.assertIsNotNone(_REAL_SHUTIL_WHICH("bash"), "real bash required for syntax check")

        # Installed (configured): claude-statusline (statusbar), mcp-claude (mcp)
        (self.fake_home / ".claude").mkdir(parents=True)
        self.assertEqual(0, setup_cli.plan_claude_statusline()[0])
        self.assertEqual(0, setup_cli.plan_mcp_claude()[0])

        # Available (must NOT be emitted): tmux (statusbar), mcp-cursor (mcp)
        (self.fake_home / ".config" / "tmux").mkdir(parents=True)
        (self.fake_home / ".cursor").mkdir(parents=True)

        # Conflict (safety comment ONLY; never touched): starship (statusbar), mcp-gemini (mcp)
        (self.fake_home / ".config" / "starship.toml").write_text(
            '[custom.tokens]\ncommand = "custom-uninstall-canary"\n',
            encoding="utf-8",
        )
        (self.fake_home / ".gemini").mkdir(parents=True)
        (self.fake_home / ".gemini" / "settings.json").write_text("{bad", encoding="utf-8")

        # 1. Default bash export (EN).
        rc, out, err = self._run_cli(["setup", "status", "--export-uninstall", "--lang", "en"])
        self.assertEqual(0, rc, err)
        self.assertEqual("", err)
        self.assertTrue(out.startswith("#!/usr/bin/env bash\n"))
        self.assertIn("set -euo pipefail", out)
        exec_lines = [
            ln for ln in out.splitlines()
            if ln and not ln.startswith("#") and ln != "set -euo pipefail"
        ]
        self.assertEqual(
            [
                "tokens setup claude-statusline --uninstall",
                "tokens setup mcp-claude --uninstall",
            ],
            exec_lines,
        )
        self.assertNotIn("tmux", out)
        self.assertNotIn("mcp-cursor", out)
        self.assertNotIn("mcp-roo", out)
        self.assertNotIn("--force", out)
        self.assertIn("# conflict: starship (inspect manually before making changes)", out)
        self.assertIn("# conflict: mcp-gemini (inspect manually before making changes)", out)
        self.assertNotIn("tokens setup starship --uninstall", out)
        self.assertNotIn("tokens setup mcp-gemini --uninstall", out)
        self.assertNotIn("custom-uninstall-canary", out)
        self._assert_bash_syntax_ok(out)

        # 2. list alias + PowerShell + ZH.
        rc_ps, out_ps, err_ps = self._run_cli(
            ["setup", "list", "--export-uninstall", "powershell", "--lang", "zh"]
        )
        self.assertEqual(0, rc_ps, err_ps)
        self.assertTrue(out_ps.startswith('$ErrorActionPreference = "Stop"\n'))
        exec_ps = [
            ln for ln in out_ps.splitlines()
            if ln and not ln.startswith("#") and ln != '$ErrorActionPreference = "Stop"'
        ]
        self.assertEqual(
            [
                "tokens setup claude-statusline --uninstall",
                "tokens setup mcp-claude --uninstall",
            ],
            exec_ps,
        )
        self.assertIn("# 冲突：starship（请先手动核查后再调整）", out_ps)
        self.assertIn("# 冲突：mcp-gemini（请先手动核查后再调整）", out_ps)
        self.assertNotIn("tokens setup starship --uninstall", out_ps)
        self.assertNotIn("tokens setup mcp-gemini --uninstall", out_ps)
        self.assertNotIn("--force", out_ps)

        # 3. --category linkage (mcp / statusbar).
        rc_mcp, out_mcp, _ = self._run_cli(
            ["setup", "status", "--export-uninstall=bash", "--category", "mcp"]
        )
        self.assertEqual(0, rc_mcp)
        exec_mcp = [
            ln for ln in out_mcp.splitlines()
            if ln and not ln.startswith("#") and ln != "set -euo pipefail"
        ]
        self.assertEqual(["tokens setup mcp-claude --uninstall"], exec_mcp)
        self.assertIn("mcp-gemini", out_mcp)
        self.assertNotIn("claude-statusline", out_mcp)
        self.assertNotIn("starship", out_mcp)
        self._assert_bash_syntax_ok(out_mcp)

        rc_bar, out_bar, _ = self._run_cli(
            ["setup", "status", "--export-uninstall=powershell", "--category", "statusbar"]
        )
        self.assertEqual(0, rc_bar)
        exec_bar = [
            ln for ln in out_bar.splitlines()
            if ln and not ln.startswith("#") and ln != '$ErrorActionPreference = "Stop"'
        ]
        self.assertEqual(["tokens setup claude-statusline --uninstall"], exec_bar)
        self.assertIn("starship", out_bar)
        self.assertNotIn("mcp-claude", out_bar)
        self.assertNotIn("mcp-gemini", out_bar)

    def test_status_export_uninstall_mutex_invalid_shell_and_target_guards(self) -> None:
        # Mutual exclusion with --export-script, --include-available, --json, --strict.
        for argv_tail, flag in (
            (["--export-uninstall", "--export-script"], "--export-script"),
            (["--export-script", "--export-uninstall=powershell"], "--export-script"),
            (["--export-uninstall", "--include-available"], "--include-available"),
            (["--include-available", "--export-uninstall=bash"], "--include-available"),
            (["--export-uninstall", "--json"], "--json"),
            (["--json", "--export-uninstall=powershell"], "--json"),
            (["--export-uninstall", "bash", "--strict"], "--strict"),
            (["--strict", "--export-uninstall"], "--strict"),
        ):
            for target in ("status", "list"):
                with self.subTest(target=target, tail=argv_tail, lang="en"):
                    rc, out, err = self._run_cli(["setup", target, *argv_tail, "--lang", "en"])
                    self.assertEqual(2, rc)
                    self.assertEqual("", out)
                    lines = err.splitlines()
                    self.assertEqual(1, len(lines), repr(err))
                    self.assertIn("cannot be used", lines[0])
                    self.assertIn(flag, lines[0])
                with self.subTest(target=target, tail=argv_tail, lang="zh"):
                    rc, out, err = self._run_cli(["setup", target, *argv_tail, "--lang", "zh"])
                    self.assertEqual(2, rc)
                    self.assertEqual("", out)
                    lines = err.splitlines()
                    self.assertEqual(1, len(lines), repr(err))
                    self.assertIn("不能与", lines[0])
                    self.assertIn(flag, lines[0])

        # Invalid shell names (single-line EN/ZH exit 2, folding CR/LF/C1/Unicode line breaks).
        for bad_shell in (
            "zsh",
            "fish",
            "",
            "bad\nshell",
            "bad\rshell",
            "bad\u0085shell",
            "bad\u009bshell",
            "bad\u2028shell",
            "bad\u2029shell",
        ):
            with self.subTest(bad_shell=bad_shell, lang="en"):
                rc, out, err = self._run_cli(
                    ["setup", "status", f"--export-uninstall={bad_shell}", "--lang", "en"]
                )
                self.assertEqual(2, rc)
                self.assertEqual("", out)
                self.assertEqual(1, len(err.splitlines()), repr(err))
                self.assertIn("unsupported shell", err)
            with self.subTest(bad_shell=bad_shell, lang="zh"):
                rc, out, err = self._run_cli(
                    ["setup", "list", "--export-uninstall", bad_shell, "--lang", "zh"]
                )
                self.assertEqual(2, rc)
                self.assertEqual("", out)
                self.assertEqual(1, len(err.splitlines()), repr(err))
                self.assertIn("不支持的 Shell", err)

        # Mutation flags remain rejected alongside --export-uninstall.
        for mut in (["--dry-run"], ["--uninstall"], ["--force"], ["--print"], ["--command", "x"]):
            rc, out, err = self._run_cli(
                ["setup", "status", "--export-uninstall", *mut, "--lang", "en"]
            )
            self.assertEqual(2, rc)
            self.assertEqual("", out)
            self.assertEqual(1, len(err.splitlines()), repr(err))
            self.assertIn("cannot be used", err)

        # Non-status/list targets reject --export-uninstall (EN/ZH exit 2).
        for target in ("claude-statusline", "starship", "mcp-claude", "waybar"):
            for flag_args in (
                ["--export-uninstall"],
                ["--export-uninstall=bash"],
                ["--export-uninstall", "powershell"],
            ):
                with self.subTest(target=target, flags=flag_args, lang="en"):
                    rc, out, err = self._run_cli(["setup", target, *flag_args, "--lang", "en"])
                    self.assertEqual(2, rc)
                    self.assertEqual("", out)
                    self.assertEqual(1, len(err.splitlines()), repr(err))
                    self.assertIn("only supported", err)
                with self.subTest(target=target, flags=flag_args, lang="zh"):
                    rc, out, err = self._run_cli(["setup", target, *flag_args, "--lang", "zh"])
                    self.assertEqual(2, rc)
                    self.assertEqual("", out)
                    self.assertEqual(1, len(err.splitlines()), repr(err))
                    self.assertIn("仅支持", err)

        # --command="--export-uninstall" value exemption preserved.
        (self.fake_home / ".claude").mkdir(parents=True)
        rc_ex, _, err_ex = self._run_cli(
            ["setup", "claude-statusline", "--dry-run", "--command=--export-uninstall"]
        )
        self.assertNotIn("only supported", err_ex)
        self.assertEqual(0, rc_ex, err_ex)

        # --help takes precedence.
        rc_h1, out_h1, err_h1 = self._run_cli(["setup", "status", "--help", "--export-uninstall", "bad"])
        self.assertEqual(0, rc_h1, err_h1)
        self.assertIn("--export-uninstall", out_h1)

        rc_h2, out_h2, err_h2 = self._run_cli(
            ["setup", "status", "--export-uninstall", "--help", "--lang", "zh"]
        )
        self.assertEqual(0, rc_h2, err_h2)
        self.assertIn("--export-uninstall", out_h2)

        rc_h3, out_h3, err_h3 = self._run_cli(
            ["setup", "claude-statusline", "--help", "--export-uninstall"]
        )
        self.assertEqual(0, rc_h3, err_h3)
        self.assertIn("statusLine", out_h3)

    def test_status_export_uninstall_readonly_privacy_whitelist_and_cp1252(self) -> None:
        self.assertIsNotNone(_REAL_SHUTIL_WHICH("bash"), "real bash required for syntax check")

        canary_dir = Path(self._tmp.name) / "CANARY_UNINSTALL_DIR"
        canary_dir.mkdir()
        canary_secret = "sk-ant-UNINSTALL-CANARY-999"
        canary_sibling = "internal_uninstall_sibling_mcp"
        canary_cmd = "private-uninstall-cmd --tok UNISECRET"

        claude_dir = canary_dir / "claude"
        claude_dir.mkdir()
        (claude_dir / "settings.json").write_text(
            json.dumps({
                "statusLine": {"type": "command", "command": canary_cmd},
                "apiKey": canary_secret,
            }),
            encoding="utf-8",
        )
        cursor_cfg = canary_dir / "cursor.json"
        cursor_cfg.write_text(
            json.dumps({
                "mcpServers": {
                    canary_sibling: {"command": "node", "env": {"KEY": canary_secret}},
                    "tokens": {"command": "tokens", "args": ["mcp"]},
                }
            }),
            encoding="utf-8",
        )
        codex_dir = canary_dir / "codex"
        codex_dir.mkdir()

        def _snapshot(root: Path) -> list[tuple[str, int]]:
            if not root.exists():
                return []
            return [
                (str(p.relative_to(root)), p.stat().st_mtime_ns)
                for p in sorted(root.rglob("*"))
            ]

        before_home = _snapshot(self.fake_home)
        before_canary = _snapshot(canary_dir)

        with mock.patch.dict(
            os.environ,
            {
                "CLAUDE_CONFIG_DIR": str(claude_dir),
                "TOKENS_CURSOR_MCP_CONFIG": str(cursor_cfg),
                "CODEX_HOME": str(codex_dir),
            },
        ), mock.patch.object(config, "CLAUDE_PROJECTS", str(claude_dir / "projects")):
            for shell in ("bash", "powershell"):
                for lang in ("en", "zh"):
                    rc, stdout, stderr = self._run_cli(
                        [
                            "setup", "status",
                            "--export-uninstall", shell,
                            "--lang", lang,
                        ]
                    )
                    self.assertEqual(0, rc, stderr)
                    self.assertEqual("", stderr)
                    self.assertIn("tokens setup mcp-cursor --uninstall", stdout)
                    self.assertNotIn("mcp-codex", stdout)
                    self.assertNotIn("tokens setup claude-statusline --uninstall", stdout)
                    self.assertNotIn("--force", stdout)
                    for leak in (
                        str(self.fake_home),
                        str(canary_dir),
                        "CANARY_UNINSTALL_DIR",
                        canary_secret,
                        canary_sibling,
                        canary_cmd,
                        "UNISECRET",
                    ):
                        self.assertNotIn(leak, stdout, f"leaked {leak!r} in {shell}/{lang}")
                    if shell == "bash":
                        self._assert_bash_syntax_ok(stdout)

                # Strict cp1252 / pure ASCII check for EN output.
                buf = io.BytesIO()
                cp_stream = io.TextIOWrapper(buf, encoding="cp1252", errors="strict")
                rc_cp = setup_cli.run_cli(
                    [
                        "setup", "status",
                        "--export-uninstall", shell,
                        "--lang", "en",
                    ],
                    stream=cp_stream,
                )
                cp_stream.flush()
                text = buf.getvalue().decode("cp1252")
                self.assertEqual(0, rc_cp)
                self.assertTrue(text.isascii(), f"non-ASCII character in EN {shell} output")
                self.assertIn("tokens setup mcp-cursor --uninstall", text)
                self.assertIn("claude-statusline", text)
                self.assertNotIn("tokens setup claude-statusline --uninstall", text)

        self.assertEqual(before_home, _snapshot(self.fake_home))
        self.assertEqual(before_canary, _snapshot(canary_dir))

        # Whitelist guard: untrusted target names are silently dropped; available ignored.
        injected = setup_cli.format_setup_export_uninstall_script(
            {
                "targets": [
                    {"target": "mcp-claude", "state": "configured"},
                    {"target": "mcp-cursor", "state": "available"},
                    {"target": "bad; rm -rf /", "state": "configured"},
                    {"target": "../evil", "state": "conflict"},
                ]
            },
            shell="bash",
            lang="en",
        )
        self.assertIn("tokens setup mcp-claude --uninstall", injected)
        self.assertNotIn("mcp-cursor", injected)
        self.assertNotIn("rm -rf", injected)
        self.assertNotIn("../evil", injected)
        self._assert_bash_syntax_ok(injected)

        with self.assertRaises(ValueError):
            setup_cli.format_setup_export_uninstall_script({"targets": []}, shell="zsh")

        # Fresh subprocess: zero heavy imports.
        code = (
            "import sys\n"
            "from tokens_cli import cli\n"
            "try:\n"
            "    cli.main(['setup', 'status', '--export-uninstall', 'bash'])\n"
            "except SystemExit as e:\n"
            "    assert e.code == 0\n"
            "heavy = [m for m in ('tokens_cli.readers', 'tokens_cli.outcomes', "
            "'tokens_cli.report_dashboard', 'tokens_cli.doctor', 'tokens_cli.mcp_server') "
            "if m in sys.modules]\n"
            "assert not heavy, heavy\n"
        )
        proc = subprocess.run(
            [sys.executable, "-c", code],
            env=_subprocess_env(self.fake_home),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )
        self.assertEqual(0, proc.returncode, proc.stderr + proc.stdout)


class SetupMcpEcosystemTests(unittest.TestCase):
    _STD_TARGETS = (
        ("mcp-claude-desktop", "CLAUDE_DESKTOP_CONFIG_PATH", "claude_desktop_config.json", "Claude Desktop"),
        ("mcp-cline", "CLINE_MCP_SETTINGS_PATH", "cline_mcp_settings.json", "Cline"),
        ("mcp-roo", "ROO_MCP_SETTINGS_PATH", "mcp_settings.json", "Roo Code"),
    )
    _ALL_TARGETS = (
        "mcp-claude-desktop",
        "mcp-opencode",
        "mcp-cline",
        "mcp-roo",
    )
    _ENV_KEYS = (
        "CLAUDE_DESKTOP_CONFIG_PATH",
        "OPENCODE_CONFIG_PATH",
        "OPENCODE_CONFIG_DIR",
        "CLINE_MCP_SETTINGS_PATH",
        "ROO_MCP_SETTINGS_PATH",
        "XDG_CONFIG_HOME",
        "APPDATA",
        "TOKENS_LANG",
    )

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="tokens-setup-mcp-eco-")
        self.addCleanup(self._tmp.cleanup)
        self.fake_home = Path(self._tmp.name) / "home"
        self.fake_home.mkdir()
        self.configs = {
            "mcp-claude-desktop": self.fake_home / "desktop" / "claude_desktop_config.json",
            "mcp-opencode": self.fake_home / "opencode" / "opencode.json",
            "mcp-cline": self.fake_home / "cline" / "cline_mcp_settings.json",
            "mcp-roo": self.fake_home / "roo" / "mcp_settings.json",
        }
        env_patch: dict[str, str] = {
            "HOME": str(self.fake_home),
            "CLAUDE_DESKTOP_CONFIG_PATH": str(self.configs["mcp-claude-desktop"]),
            "OPENCODE_CONFIG_PATH": str(self.configs["mcp-opencode"]),
            "CLINE_MCP_SETTINGS_PATH": str(self.configs["mcp-cline"]),
            "ROO_MCP_SETTINGS_PATH": str(self.configs["mcp-roo"]),
        }
        if os.name == "nt":
            env_patch["USERPROFILE"] = str(self.fake_home)
        patcher = mock.patch.dict(os.environ, env_patch, clear=False)
        patcher.start()
        self.addCleanup(patcher.stop)
        for key in ("OPENCODE_CONFIG_DIR", "XDG_CONFIG_HOME", "APPDATA", "TOKENS_LANG"):
            os.environ.pop(key, None)

    def _run_cli(self, argv: list[str]) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                rc = cli.main(argv)
            except SystemExit as exc:
                rc = exc.code
        return rc, out.getvalue(), err.getvalue()

    def _assert_mode(self, path: str | Path, expected: int) -> None:
        if os.name == "posix":
            actual = stat.S_IMODE(os.stat(path).st_mode)
            self.assertEqual(expected, actual, f"expected {oct(expected)} got {oct(actual)} for {path}")

    def test_standard_mcp_ecosystem_lifecycle(self) -> None:
        for target, _env, filename, label in self._STD_TARGETS:
            with self.subTest(target=target):
                cfg = self.configs[target]
                self.assertFalse(cfg.exists())

                # --print and --dry-run perform zero writes.
                rc_p, out_p, err_p = self._run_cli(["setup", target, "--print"])
                self.assertEqual(0, rc_p, err_p)
                self.assertEqual(
                    {"mcpServers": {"tokens": {"command": "tokens", "args": ["mcp"]}}},
                    json.loads(out_p),
                )
                self.assertFalse(cfg.exists())

                rc_d, out_d, err_d = self._run_cli(["setup", target, "--dry-run", "--json"])
                self.assertEqual(0, rc_d, err_d)
                self.assertEqual("would_install", json.loads(out_d)["state"])
                self.assertFalse(cfg.exists())

                # Fresh install creates parent dir with private 0600 mode and no backup.
                rc_fresh, out_fresh, err_fresh = self._run_cli(["setup", target, "--json"])
                self.assertEqual(0, rc_fresh, err_fresh)
                pf = json.loads(out_fresh)
                self.assertEqual("installed", pf["state"])
                self.assertIsNone(pf["backup_path"])
                self._assert_mode(cfg, 0o600)
                self.assertEqual(
                    {"mcpServers": {"tokens": {"command": "tokens", "args": ["mcp"]}}},
                    json.loads(cfg.read_text(encoding="utf-8")),
                )

                # Uninstall sole entry pops empty mcpServers container.
                rc_u0, out_u0, err_u0 = self._run_cli(["setup", target, "--uninstall", "--json"])
                self.assertEqual(0, rc_u0, err_u0)
                self.assertEqual("uninstalled", json.loads(out_u0)["state"])
                self.assertEqual({}, json.loads(cfg.read_text(encoding="utf-8")))

                # Install preserves unknown top-level keys and sibling mcpServers.
                initial = {
                    "customOption": {"enabled": True},
                    "mcpServers": {
                        "filesystem": {"command": "npx", "args": ["-y", "fs-server"]},
                    },
                }
                cfg.write_text(json.dumps(initial, indent=2) + "\n", encoding="utf-8")

                rc_i, out_i, err_i = self._run_cli(["setup", target, "--json", "--lang", "en"])
                self.assertEqual(0, rc_i, err_i)
                pi = json.loads(out_i)
                self.assertEqual("installed", pi["state"])
                self.assertIn(label, pi["message"])
                self._assert_mode(pi["backup_path"], 0o600)
                loaded = json.loads(cfg.read_text(encoding="utf-8"))
                self.assertEqual(initial["customOption"], loaded["customOption"])
                self.assertEqual(initial["mcpServers"]["filesystem"], loaded["mcpServers"]["filesystem"])
                self.assertEqual({"command": "tokens", "args": ["mcp"]}, loaded["mcpServers"]["tokens"])

                # Idempotent re-run produces no extra backup.
                baks_before = list(cfg.parent.glob(f"{filename}.bak.*"))
                rc_r, out_r, err_r = self._run_cli(["setup", target, "--json"])
                self.assertEqual(0, rc_r, err_r)
                self.assertEqual("already_configured", json.loads(out_r)["state"])
                self.assertEqual(baks_before, list(cfg.parent.glob(f"{filename}.bak.*")))

                # Uninstall removes only tokens, preserving siblings and top-level keys.
                rc_u, out_u, err_u = self._run_cli(["setup", target, "--uninstall", "--json"])
                self.assertEqual(0, rc_u, err_u)
                self.assertEqual("uninstalled", json.loads(out_u)["state"])
                self.assertEqual(initial, json.loads(cfg.read_text(encoding="utf-8")))

                # Unmanaged entry refused without --force (ZH), replaced with --force.
                unmanaged = {
                    "mcpServers": {
                        "tokens": {"command": "other", "args": ["serve"], "env": {"K": "v"}},
                    }
                }
                cfg.write_text(json.dumps(unmanaged, indent=2) + "\n", encoding="utf-8")
                rc_c, out_c, _ = self._run_cli(["setup", target, "--json", "--lang", "zh"])
                self.assertEqual(1, rc_c)
                pc = json.loads(out_c)
                self.assertEqual("conflict", pc["state"])
                self.assertIn("mcpServers.tokens", pc["message"])
                self.assertEqual(unmanaged, json.loads(cfg.read_text(encoding="utf-8")))

                # Uninstall skips external config.
                rc_ue, out_ue, _ = self._run_cli(["setup", target, "--uninstall", "--json"])
                self.assertEqual(0, rc_ue)
                self.assertEqual("external_config", json.loads(out_ue)["state"])
                self.assertEqual(unmanaged, json.loads(cfg.read_text(encoding="utf-8")))

                rc_f, out_f, err_f = self._run_cli(["setup", target, "--force", "--json"])
                self.assertEqual(0, rc_f, err_f)
                self.assertEqual("installed", json.loads(out_f)["state"])
                self.assertEqual(
                    {"command": "tokens", "args": ["mcp"]},
                    json.loads(cfg.read_text(encoding="utf-8"))["mcpServers"]["tokens"],
                )

                # Invalid JSON and non-object containers refused untouched.
                for raw, expected_state in (
                    ("{broken json", "invalid_json"),
                    ("[]", "invalid_settings"),
                    (json.dumps({"mcpServers": ["bad"]}), "invalid_mcp_servers"),
                ):
                    cfg.write_text(raw, encoding="utf-8")
                    rc_bad, out_bad, _ = self._run_cli(["setup", target, "--json"])
                    self.assertEqual(1, rc_bad)
                    self.assertEqual(expected_state, json.loads(out_bad)["state"])
                    self.assertEqual(raw, cfg.read_text(encoding="utf-8"))

    def test_opencode_native_schema_lifecycle_and_conflicts(self) -> None:
        cfg = self.configs["mcp-opencode"]
        self.assertFalse(cfg.exists())

        # --print outputs native OpenCode `mcp` schema.
        rc_p, out_p, err_p = self._run_cli(["setup", "mcp-opencode", "--print"])
        self.assertEqual(0, rc_p, err_p)
        self.assertEqual(
            {
                "mcp": {
                    "tokens": {
                        "type": "local",
                        "command": ["tokens", "mcp"],
                        "enabled": True,
                    }
                }
            },
            json.loads(out_p),
        )
        self.assertFalse(cfg.exists())

        # --dry-run produces diff without creating file.
        rc_d, out_d, err_d = self._run_cli(["setup", "mcp-opencode", "--dry-run", "--json"])
        self.assertEqual(0, rc_d, err_d)
        pd = json.loads(out_d)
        self.assertEqual("would_install", pd["state"])
        self.assertIn('"mcp"', pd["diff"])
        self.assertIn('"enabled": true', pd["diff"])
        self.assertFalse(cfg.exists())

        # Uninstall missing config reports not_configured.
        rc_um, out_um, _ = self._run_cli(["setup", "mcp-opencode", "--uninstall", "--json"])
        self.assertEqual(0, rc_um)
        self.assertEqual("not_configured", json.loads(out_um)["state"])

        # Install preserves unknown top-level keys and sibling `mcp` entries.
        initial = {
            "$schema": "https://opencode.ai/config.json",
            "model": "example/model",
            "mcp": {
                "docs": {"type": "remote", "url": "https://docs.example.invalid", "enabled": True},
            },
        }
        cfg.parent.mkdir(parents=True, exist_ok=True)
        cfg.write_text(json.dumps(initial, indent=2) + "\n", encoding="utf-8")

        rc_i, out_i, err_i = self._run_cli(["setup", "mcp-opencode", "--json", "--lang", "en"])
        self.assertEqual(0, rc_i, err_i)
        pi = json.loads(out_i)
        self.assertEqual("installed", pi["state"])
        self.assertIn("OpenCode", pi["message"])
        self._assert_mode(pi["backup_path"], 0o600)
        loaded = json.loads(cfg.read_text(encoding="utf-8"))
        self.assertEqual(initial["$schema"], loaded["$schema"])
        self.assertEqual(initial["model"], loaded["model"])
        self.assertEqual(initial["mcp"]["docs"], loaded["mcp"]["docs"])
        self.assertEqual(
            {"type": "local", "command": ["tokens", "mcp"], "enabled": True},
            loaded["mcp"]["tokens"],
        )

        # Idempotent re-run does not create another backup.
        baks_before = list(cfg.parent.glob("opencode.json.bak.*"))
        rc_r, out_r, err_r = self._run_cli(["setup", "mcp-opencode", "--json"])
        self.assertEqual(0, rc_r, err_r)
        self.assertEqual("already_configured", json.loads(out_r)["state"])
        self.assertEqual(baks_before, list(cfg.parent.glob("opencode.json.bak.*")))

        # Custom --command updates managed entry with backup; default rerun stays idempotent.
        custom_cmd = "/opt/tokens/bin/tokens"
        rc_cmd, out_cmd, err_cmd = self._run_cli(
            ["setup", "mcp-opencode", "--command", custom_cmd, "--json"]
        )
        self.assertEqual(0, rc_cmd, err_cmd)
        self.assertEqual("installed", json.loads(out_cmd)["state"])
        self.assertEqual(
            {"type": "local", "command": [custom_cmd, "mcp"], "enabled": True},
            json.loads(cfg.read_text(encoding="utf-8"))["mcp"]["tokens"],
        )
        rc_keep, out_keep, _ = self._run_cli(["setup", "mcp-opencode", "--json"])
        self.assertEqual(0, rc_keep)
        self.assertEqual("already_configured", json.loads(out_keep)["state"])

        # Uninstall removes only `mcp.tokens`, keeping siblings.
        rc_u, out_u, err_u = self._run_cli(["setup", "mcp-opencode", "--uninstall", "--json"])
        self.assertEqual(0, rc_u, err_u)
        self.assertEqual("uninstalled", json.loads(out_u)["state"])
        self.assertEqual(initial, json.loads(cfg.read_text(encoding="utf-8")))

        # Fresh sole install + uninstall pops empty `mcp` key.
        cfg.unlink()
        rc_s, _, _ = self._run_cli(["setup", "mcp-opencode", "--json"])
        self.assertEqual(0, rc_s)
        rc_us, _, _ = self._run_cli(["setup", "mcp-opencode", "--uninstall", "--json"])
        self.assertEqual(0, rc_us)
        self.assertEqual({}, json.loads(cfg.read_text(encoding="utf-8")))

        # All non-managed OpenCode shapes report conflict and refuse overwrite without --force.
        conflict_entries = (
            {"type": "local", "command": ["tokens", "mcp"], "enabled": False},
            {"type": "local", "command": ["tokens", "serve"], "enabled": True},
            {"type": "remote", "url": "https://other.example.invalid"},
            {"type": "local", "command": ["tokens", "mcp"], "enabled": True, "environment": {"A": "1"}},
        )
        for entry in conflict_entries:
            with self.subTest(entry=entry):
                doc = {"mcp": {"tokens": entry}}
                cfg.write_text(json.dumps(doc), encoding="utf-8")
                rc_c, out_c, _ = self._run_cli(["setup", "mcp-opencode", "--json", "--lang", "en"])
                self.assertEqual(1, rc_c)
                pc = json.loads(out_c)
                self.assertEqual("conflict", pc["state"])
                self.assertIn("mcp.tokens", pc["message"])
                self.assertEqual(doc, json.loads(cfg.read_text(encoding="utf-8")))

                rc_ue, out_ue, _ = self._run_cli(
                    ["setup", "mcp-opencode", "--uninstall", "--json", "--lang", "zh"]
                )
                self.assertEqual(0, rc_ue)
                pue = json.loads(out_ue)
                self.assertEqual("external_config", pue["state"])
                self.assertIn("mcp.tokens", pue["message"])

        # --force backs up and replaces conflict entry.
        rc_f, out_f, err_f = self._run_cli(["setup", "mcp-opencode", "--force", "--json"])
        self.assertEqual(0, rc_f, err_f)
        self.assertEqual("installed", json.loads(out_f)["state"])
        self.assertEqual(
            {"type": "local", "command": ["tokens", "mcp"], "enabled": True},
            json.loads(cfg.read_text(encoding="utf-8"))["mcp"]["tokens"],
        )

        # Invalid JSON, non-object root, and non-object `mcp` refused untouched.
        for raw, expected_state in (
            ("{broken", "invalid_json"),
            ("[]", "invalid_settings"),
            (json.dumps({"mcp": ["bad"]}), "invalid_mcp_config"),
        ):
            cfg.write_text(raw, encoding="utf-8")
            rc_bad, out_bad, _ = self._run_cli(["setup", "mcp-opencode", "--json"])
            self.assertEqual(1, rc_bad)
            self.assertEqual(expected_state, json.loads(out_bad)["state"])
            self.assertEqual(raw, cfg.read_text(encoding="utf-8"))

    def test_cross_platform_path_resolution_mocked(self) -> None:
        base_env = {k: v for k, v in os.environ.items() if k not in self._ENV_KEYS}
        base_env["HOME"] = str(self.fake_home)

        # 1. macOS defaults
        with mock.patch.dict(os.environ, base_env, clear=True), \
             mock.patch.object(sys, "platform", "darwin"), \
             mock.patch.object(os, "name", "posix"):
            mac_app = self.fake_home / "Library" / "Application Support"
            self.assertEqual(
                str(mac_app / "Claude" / "claude_desktop_config.json"),
                setup_cli.claude_desktop_mcp_config_path(),
            )
            self.assertEqual(
                str(self.fake_home / ".config" / "opencode" / "opencode.json"),
                setup_cli.opencode_mcp_config_path(),
            )
            self.assertEqual(
                str(mac_app / "Code" / "User" / "globalStorage" / "saoudrizwan.claude-dev" / "settings" / "cline_mcp_settings.json"),
                setup_cli.cline_mcp_config_path(),
            )
            self.assertEqual(
                str(mac_app / "Code" / "User" / "globalStorage" / "rooveterinaryinc.roo-cline" / "settings" / "mcp_settings.json"),
                setup_cli.roo_mcp_config_path(),
            )

        # 2. Linux defaults + XDG_CONFIG_HOME
        xdg = self.fake_home / "custom-xdg"
        with mock.patch.dict(os.environ, {**base_env, "XDG_CONFIG_HOME": str(xdg)}, clear=True), \
             mock.patch.object(sys, "platform", "linux"), \
             mock.patch.object(os, "name", "posix"):
            self.assertEqual(
                str(xdg / "Claude" / "claude_desktop_config.json"),
                setup_cli.claude_desktop_mcp_config_path(),
            )
            self.assertEqual(
                str(xdg / "opencode" / "opencode.json"),
                setup_cli.opencode_mcp_config_path(),
            )
            self.assertEqual(
                str(xdg / "Code" / "User" / "globalStorage" / "saoudrizwan.claude-dev" / "settings" / "cline_mcp_settings.json"),
                setup_cli.cline_mcp_config_path(),
            )
            self.assertEqual(
                str(xdg / "Code" / "User" / "globalStorage" / "rooveterinaryinc.roo-cline" / "settings" / "mcp_settings.json"),
                setup_cli.roo_mcp_config_path(),
            )

        # Linux without XDG_CONFIG_HOME falls back to ~/.config
        with mock.patch.dict(os.environ, base_env, clear=True), \
             mock.patch.object(sys, "platform", "linux"), \
             mock.patch.object(os, "name", "posix"):
            self.assertEqual(
                str(self.fake_home / ".config" / "Claude" / "claude_desktop_config.json"),
                setup_cli.claude_desktop_mcp_config_path(),
            )

        # 3. Windows APPDATA and fallback ~/AppData/Roaming
        appdata = self.fake_home / "win-appdata"
        with mock.patch.dict(os.environ, {**base_env, "APPDATA": str(appdata)}, clear=True), \
             mock.patch.object(sys, "platform", "win32"), \
             mock.patch.object(os, "name", "nt"):
            self.assertEqual(
                os.path.join(str(appdata), "Claude", "claude_desktop_config.json"),
                setup_cli.claude_desktop_mcp_config_path(),
            )
            self.assertEqual(
                os.path.join(str(appdata), "Code", "User", "globalStorage", "saoudrizwan.claude-dev", "settings", "cline_mcp_settings.json"),
                setup_cli.cline_mcp_config_path(),
            )
            self.assertEqual(
                os.path.join(str(appdata), "Code", "User", "globalStorage", "rooveterinaryinc.roo-cline", "settings", "mcp_settings.json"),
                setup_cli.roo_mcp_config_path(),
            )

        with mock.patch.dict(os.environ, base_env, clear=True), \
             mock.patch.object(sys, "platform", "win32"), \
             mock.patch.object(os, "name", "nt"):
            roaming = os.path.join(str(self.fake_home), "AppData", "Roaming")
            self.assertEqual(
                os.path.join(roaming, "Claude", "claude_desktop_config.json"),
                setup_cli.claude_desktop_mcp_config_path(),
            )
            self.assertEqual(
                os.path.join(roaming, "Code", "User", "globalStorage", "saoudrizwan.claude-dev", "settings", "cline_mcp_settings.json"),
                setup_cli.cline_mcp_config_path(),
            )
            self.assertEqual(
                os.path.join(roaming, "Code", "User", "globalStorage", "rooveterinaryinc.roo-cline", "settings", "mcp_settings.json"),
                setup_cli.roo_mcp_config_path(),
            )

        # 4. Env overrides take highest precedence
        oc_dir = self.fake_home / "oc-dir"
        oc_file = self.fake_home / "oc-file.json"
        override_env = {
            **base_env,
            "CLAUDE_DESKTOP_CONFIG_PATH": str(self.fake_home / "o-cd.json"),
            "OPENCODE_CONFIG_DIR": str(oc_dir),
            "CLINE_MCP_SETTINGS_PATH": str(self.fake_home / "o-cline.json"),
            "ROO_MCP_SETTINGS_PATH": str(self.fake_home / "o-roo.json"),
        }
        with mock.patch.dict(os.environ, override_env, clear=True):
            self.assertEqual(str(self.fake_home / "o-cd.json"), setup_cli.claude_desktop_mcp_config_path())
            self.assertEqual(str(oc_dir / "opencode.json"), setup_cli.opencode_mcp_config_path())
            self.assertEqual(str(self.fake_home / "o-cline.json"), setup_cli.cline_mcp_config_path())
            self.assertEqual(str(self.fake_home / "o-roo.json"), setup_cli.roo_mcp_config_path())

        with mock.patch.dict(os.environ, {**override_env, "OPENCODE_CONFIG_PATH": str(oc_file)}, clear=True):
            self.assertEqual(str(oc_file), setup_cli.opencode_mcp_config_path())

    def test_ecosystem_help_cp1252_and_zero_heavy_imports(self) -> None:
        for target in self._ALL_TARGETS:
            with self.subTest(target=target):
                rc_en, out_en, _ = self._run_cli(["setup", target, "--help"])
                self.assertEqual(0, rc_en)
                for flag in ("--dry-run", "--uninstall", "--force", "--print", "--command", "--json", "--lang"):
                    self.assertIn(flag, out_en)
                rc_zh, out_zh, _ = self._run_cli(["setup", target, "--help", "--lang", "zh"])
                self.assertEqual(0, rc_zh)
                self.assertIn("演练", out_zh)
                self.assertIn("示例", out_zh)

                # cp1252 strict stream check for EN dry-run output
                buf = io.BytesIO()
                cp_stream = io.TextIOWrapper(buf, encoding="cp1252", errors="strict")
                rc_cp = setup_cli.run_cli(["setup", target, "--dry-run", "--lang", "en"], stream=cp_stream)
                cp_stream.flush()
                self.assertEqual(0, rc_cp)
                self.assertIn("[dry-run]", buf.getvalue().decode("cp1252"))

        code = (
            "import sys\n"
            "from tokens_cli import cli\n"
            "for target in ('mcp-claude-desktop', 'mcp-opencode', 'mcp-cline', 'mcp-roo'):\n"
            "    try:\n"
            "        cli.main(['setup', target, '--print'])\n"
            "    except SystemExit as e:\n"
            "        assert e.code == 0\n"
            "heavy = [m for m in ('tokens_cli.readers', 'tokens_cli.outcomes', "
            "'tokens_cli.report_dashboard', 'tokens_cli.doctor', 'tokens_cli.mcp_server') "
            "if m in sys.modules]\n"
            "assert not heavy, heavy\n"
        )
        proc = subprocess.run(
            [sys.executable, "-c", code],
            env=_subprocess_env(self.fake_home),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )
        self.assertEqual(0, proc.returncode, proc.stderr + proc.stdout)


class SetupDoctorTests(unittest.TestCase):
    ENV_KEYS = SetupStatusTests.ENV_KEYS

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="tokens-setup-doctor-test-")
        self.addCleanup(self._tmp.cleanup)
        self.fake_home = Path(self._tmp.name) / "home"
        self.fake_home.mkdir()

        env_patch: dict[str, str] = {"HOME": str(self.fake_home)}
        if os.name == "nt":
            env_patch["USERPROFILE"] = str(self.fake_home)
        env_patcher = mock.patch.dict(os.environ, env_patch, clear=False)
        env_patcher.start()
        self.addCleanup(env_patcher.stop)
        for key in self.ENV_KEYS:
            os.environ.pop(key, None)

        projects_dir = self.fake_home / ".claude" / "projects"
        cfg_patcher = mock.patch.object(config, "CLAUDE_PROJECTS", str(projects_dir))
        cfg_patcher.start()
        self.addCleanup(cfg_patcher.stop)

        # Default: `tokens` binary is present on PATH.
        which_patcher = mock.patch.object(
            setup_cli.shutil,
            "which",
            side_effect=lambda name: "/usr/local/bin/tokens" if name == "tokens" else None,
        )
        which_patcher.start()
        self.addCleanup(which_patcher.stop)

    def _run_cli(self, argv: list[str]) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                rc = cli.main(argv)
            except SystemExit as exc:
                rc = exc.code
        return rc, out.getvalue(), err.getvalue()

    def test_doctor_healthy_empty_home_and_single_line_term(self) -> None:
        rc, out, err = self._run_cli(["setup", "doctor", "--lang", "en"])
        self.assertEqual(0, rc, err)
        self.assertEqual("", err)
        self.assertEqual(1, len(out.splitlines()), repr(out))
        self.assertIn("OK", out)
        self.assertIn("17 targets", out)

        rc_zh, out_zh, err_zh = self._run_cli(["setup", "doctor", "--lang", "zh"])
        self.assertEqual(0, rc_zh, err_zh)
        self.assertEqual(1, len(out_zh.splitlines()), repr(out_zh))
        self.assertIn("正常", out_zh)

        rc_j, out_j, err_j = self._run_cli(["setup", "doctor", "--json"])
        self.assertEqual(0, rc_j, err_j)
        payload = json.loads(out_j)
        self.assertEqual(1, payload["schema_version"])
        self.assertEqual("setup doctor", payload["command"])
        self.assertTrue(payload["ok"])
        self.assertTrue(payload["binary_on_path"])
        self.assertEqual(
            {"total": 17, "healthy": 0, "warning": 0, "error": 0, "not_detected": 17},
            payload["summary"],
        )
        self.assertEqual([], payload["findings"])
        self.assertEqual(17, len(payload["targets"]))
        # Strict JSON serialization without NaN/Inf
        json.dumps(payload, allow_nan=False)

    def test_doctor_missing_tokens_binary_warning(self) -> None:
        with mock.patch.object(setup_cli.shutil, "which", return_value=None):
            rc, out, err = self._run_cli(["setup", "doctor", "--json", "--lang", "en"])
            self.assertEqual(0, rc, err)
            payload = json.loads(out)
            self.assertTrue(payload["ok"])
            self.assertFalse(payload["binary_on_path"])
            self.assertEqual(1, len(payload["findings"]))
            finding = payload["findings"][0]
            self.assertIsNone(finding["target"])
            self.assertEqual("missing_tokens_binary", finding["code"])
            self.assertEqual("warning", finding["severity"])
            self.assertIn("pipx", finding["fix_hint"])

            rc_t, out_t, _ = self._run_cli(["setup", "doctor", "--lang", "en"])
            self.assertEqual(0, rc_t)
            self.assertIn("PATH", out_t)
            self.assertIn("pipx", out_t)

            rc_md, out_md, _ = self._run_cli(["setup", "doctor", "--markdown", "--lang", "zh"])
            self.assertEqual(0, rc_md)
            self.assertIn("missing_tokens_binary", out_md)
            self.assertIn("pipx", out_md)

    def test_doctor_healthy_configured_targets_all_kinds(self) -> None:
        setup_cli.plan_claude_statusline()
        setup_cli.plan_starship()
        setup_cli.plan_tmux()
        setup_cli.plan_mcp_claude()
        setup_cli.plan_mcp_codex()
        setup_cli.plan_mcp_opencode()
        setup_cli.plan_mcp_antigravity()
        setup_cli.plan_raycast()
        setup_cli.plan_waybar()

        rc, out, err = self._run_cli(["setup", "doctor", "--json"])
        self.assertEqual(0, rc, err)
        payload = json.loads(out)
        self.assertTrue(payload["ok"])
        self.assertEqual(
            {"total": 17, "healthy": 9, "warning": 0, "error": 0, "not_detected": 8},
            payload["summary"],
        )
        self.assertEqual([], payload["findings"])

    def test_doctor_invalid_json_and_unexpected_shape_exit_1(self) -> None:
        # 1. Corrupt JSON in gemini settings
        gemini = self.fake_home / ".gemini" / "settings.json"
        gemini.parent.mkdir(parents=True)
        gemini.write_text("{bad json", encoding="utf-8")

        # 2. Non-object JSON root in cursor mcp.json
        cursor = self.fake_home / ".cursor" / "mcp.json"
        cursor.parent.mkdir(parents=True)
        cursor.write_text('["not", "an", "object"]', encoding="utf-8")

        # 3. Non-object mcp container in opencode.json
        opencode = self.fake_home / ".config" / "opencode" / "opencode.json"
        opencode.parent.mkdir(parents=True)
        opencode.write_text('{"mcp": "oops"}', encoding="utf-8")

        # 4. Non-object JSON root in claude settings.json
        claude = self.fake_home / ".claude" / "settings.json"
        claude.parent.mkdir(parents=True)
        claude.write_text("42", encoding="utf-8")

        rc, out, err = self._run_cli(["setup", "doctor", "--json", "--lang", "en"])
        self.assertEqual(1, rc, err)
        payload = json.loads(out)
        self.assertFalse(payload["ok"])
        self.assertEqual(4, payload["summary"]["error"])
        by_target = {f["target"]: f for f in payload["findings"]}
        self.assertEqual("invalid_config_syntax", by_target["mcp-gemini"]["code"])
        self.assertEqual("error", by_target["mcp-gemini"]["severity"])
        self.assertEqual("unexpected_config_shape", by_target["mcp-cursor"]["code"])
        self.assertEqual("unexpected_config_shape", by_target["mcp-opencode"]["code"])
        self.assertEqual("unexpected_config_shape", by_target["claude-statusline"]["code"])

        # Markdown card exits 1 and includes table rows
        rc_md, out_md, _ = self._run_cli(["setup", "doctor", "--markdown", "--lang", "en"])
        self.assertEqual(1, rc_md)
        self.assertIn("## Setup Integration Doctor - Issues found", out_md)
        self.assertIn("| mcp-gemini | error | `invalid_config_syntax` |", out_md)

    def test_doctor_toml_syntax_and_markers_validation(self) -> None:
        # Valid multiline TOML array and triple-quoted string should be healthy (no false positive).
        starship = self.fake_home / ".config" / "starship.toml"
        starship.parent.mkdir(parents=True)
        starship.write_text(
            'format = """\n$all\n"""\n'
            + setup_cli.render_starship_block()
            + '\n',
            encoding="utf-8",
        )
        codex = self.fake_home / ".codex" / "config.toml"
        codex.parent.mkdir(parents=True)
        codex.write_text(
            '[profiles.default]\n'
            'notes = [\n  "hello",\n  "world",\n]\n'
            + setup_cli.render_codex_mcp_block()
            + '\n',
            encoding="utf-8",
        )
        rc_ok, out_ok, _ = self._run_cli(["setup", "doctor", "--json"])
        self.assertEqual(0, rc_ok)
        ok_payload = json.loads(out_ok)
        self.assertEqual(2, ok_payload["summary"]["healthy"])
        self.assertEqual(0, ok_payload["summary"]["error"])

        # Helper unit checks for bad TOML forms
        for bad_toml in (
            "{bad",
            "[unclosed.table",
            'command = "unclosed',
            'command = """unclosed',
            'args = ["a", "b"',
            "= value",
            "not valid toml at all",
        ):
            with self.subTest(bad_toml=bad_toml):
                self.assertFalse(setup_cli._check_toml_syntax(bad_toml))

        # Corrupt managed marker block in tmux and corrupt TOML in starship
        starship.write_text("{corrupt toml\n", encoding="utf-8")
        codex.write_text(
            f"{setup_cli.CODEX_MCP_MARKER_END}\n{setup_cli.CODEX_MCP_MARKER_START}\n",
            encoding="utf-8",
        )
        tmux = self.fake_home / ".tmux.conf"
        tmux.write_text(f"{setup_cli.TMUX_MARKER_START}\nset -ag status-right x\n", encoding="utf-8")

        rc_bad, out_bad, _ = self._run_cli(["setup", "doctor", "--json"])
        self.assertEqual(1, rc_bad)
        bad_payload = json.loads(out_bad)
        self.assertFalse(bad_payload["ok"])
        self.assertEqual(3, bad_payload["summary"]["error"])
        by_target = {f["target"]: f for f in bad_payload["findings"]}
        for t in ("starship", "mcp-codex", "tmux"):
            self.assertEqual("invalid_config_syntax", by_target[t]["code"])

    def test_doctor_conflicts_and_script_exec_bit(self) -> None:
        # Unmanaged statusLine conflict
        claude = self.fake_home / ".claude" / "settings.json"
        claude.parent.mkdir(parents=True)
        claude.write_text(
            json.dumps({"statusLine": {"type": "command", "command": "other-tool"}}),
            encoding="utf-8",
        )
        # Unmanaged raycast script conflict
        raycast = self.fake_home / ".config" / "tokens" / "raycast" / setup_cli.RAYCAST_SCRIPT_NAME
        raycast.parent.mkdir(parents=True)
        raycast.write_text("#!/bin/sh\necho custom\n", encoding="utf-8")

        # Managed waybar script missing exec bit (POSIX only)
        setup_cli.plan_waybar()
        waybar = Path(setup_cli.waybar_script_path())
        if os.name == "posix":
            os.chmod(waybar, 0o644)

        rc, out, err = self._run_cli(["setup", "doctor", "--json"])
        self.assertEqual(0, rc, err)
        payload = json.loads(out)
        self.assertTrue(payload["ok"])
        by_target = {f["target"]: f for f in payload["findings"]}
        self.assertEqual("target_conflict", by_target["claude-statusline"]["code"])
        self.assertEqual("warning", by_target["claude-statusline"]["severity"])
        self.assertEqual("tokens setup claude-statusline --dry-run", by_target["claude-statusline"]["fix_hint"])
        self.assertEqual("target_conflict", by_target["raycast"]["code"])
        if os.name == "posix":
            self.assertEqual("script_not_executable", by_target["waybar"]["code"])
            self.assertEqual("warning", by_target["waybar"]["severity"])
            self.assertEqual("tokens setup waybar", by_target["waybar"]["fix_hint"])
            self.assertEqual(3, payload["summary"]["warning"])
        else:
            self.assertEqual(2, payload["summary"]["warning"])

    def test_doctor_unreadable_and_broken_symlink_privacy_canary(self) -> None:
        canary_dir = self.fake_home / "CANARY_USER_SECRET_DIR"
        canary_dir.mkdir(parents=True)
        secret_key = "sk-ant-CANARY-DO-NOT-LEAK-99999"
        sibling_server = "CANARY_SIBLING_MCP"

        gemini = self.fake_home / ".gemini" / "settings.json"
        gemini.parent.mkdir(parents=True)
        gemini.write_text(
            json.dumps({
                "apiKey": secret_key,
                "mcpServers": {
                    sibling_server: {"command": "secret-cmd"},
                    "tokens": {"command": "custom-unmanaged"},
                },
            }),
            encoding="utf-8",
        )
        # Directory in place of file -> unreadable error
        cursor = self.fake_home / ".cursor" / "mcp.json"
        cursor.mkdir(parents=True)

        # Broken symlink pointing to canary path (POSIX)
        if os.name == "posix":
            windsurf = self.fake_home / ".codeium" / "windsurf" / "mcp_config.json"
            windsurf.parent.mkdir(parents=True)
            os.symlink(str(canary_dir / "missing-target.json"), str(windsurf))

        before_gemini = gemini.read_text(encoding="utf-8")
        before_mtime = gemini.stat().st_mtime_ns
        before_files = sorted(str(p.relative_to(self.fake_home)) for p in self.fake_home.rglob("*"))

        for extra in (["--json"], ["--markdown"], []):
            for lang in ("en", "zh"):
                with self.subTest(extra=extra, lang=lang):
                    rc, out, err = self._run_cli(["setup", "doctor", *extra, "--lang", lang])
                    self.assertEqual(1, rc, err)
                    combined = out + err
                    for leak in (
                        str(self.fake_home),
                        "CANARY_USER_SECRET_DIR",
                        "missing-target.json",
                        secret_key,
                        sibling_server,
                        "custom-unmanaged",
                    ):
                        self.assertNotIn(leak, combined)

        # Verify strictly read-only
        self.assertEqual(before_gemini, gemini.read_text(encoding="utf-8"))
        self.assertEqual(before_mtime, gemini.stat().st_mtime_ns)
        after_files = sorted(str(p.relative_to(self.fake_home)) for p in self.fake_home.rglob("*"))
        self.assertEqual(before_files, after_files)

    def test_doctor_flag_validation_mutex_duplicates_and_help(self) -> None:
        # 1. --json and --markdown mutually exclusive
        for lang, needle in (("en", "cannot be used together"), ("zh", "不能同时使用")):
            with self.subTest(case="mutex", lang=lang):
                rc, out, err = self._run_cli(["setup", "doctor", "--json", "--markdown", "--lang", lang])
                self.assertEqual(2, rc)
                self.assertEqual("", out)
                self.assertEqual(1, len(err.splitlines()), repr(err))
                self.assertIn(needle, err)

        # 2. Duplicate options rejected
        for argv in (
            ["setup", "doctor", "--json", "--json"],
            ["setup", "doctor", "--markdown", "--markdown"],
            ["setup", "doctor", "--lang", "en", "--lang", "zh"],
            ["setup", "--lang", "en", "doctor", "--lang=zh"],
        ):
            with self.subTest(case="dup", argv=argv):
                rc, out, err = self._run_cli(argv)
                self.assertEqual(2, rc)
                self.assertEqual("", out)
                self.assertEqual(1, len(err.splitlines()), repr(err))

        # 3. Mutation flags rejected on doctor
        for flag in ("--dry-run", "--uninstall", "--force", "--print", "--command", "--command=echo"):
            with self.subTest(case="forbidden", flag=flag):
                rc_en, out_en, err_en = self._run_cli(["setup", "doctor", flag, "--lang", "en"])
                self.assertEqual(2, rc_en)
                self.assertEqual("", out_en)
                self.assertEqual(1, len(err_en.splitlines()), repr(err_en))
                self.assertIn("cannot be used", err_en)

                rc_zh, out_zh, err_zh = self._run_cli(["setup", "doctor", flag, "--lang", "zh"])
                self.assertEqual(2, rc_zh)
                self.assertEqual("", out_zh)
                self.assertEqual(1, len(err_zh.splitlines()), repr(err_zh))
                self.assertIn("只读命令", err_zh)

        # 4. Status-only flags rejected on doctor
        for flag in ("--strict", "--fix-hints", "--export-script", "--export-uninstall", "--include-available"):
            with self.subTest(case="status_only", flag=flag):
                rc, out, err = self._run_cli(["setup", "doctor", flag, "--lang", "en"])
                self.assertEqual(2, rc)
                self.assertEqual("", out)
                self.assertEqual(1, len(err.splitlines()), repr(err))
                self.assertIn("only supported", err)

        # 5. --markdown rejected on non-doctor targets
        for target in ("status", "list", "claude-statusline", "mcp-claude"):
            for flag in ("--markdown", "--markdown=1"):
                with self.subTest(case="doctor_only", target=target, flag=flag):
                    rc_en, out_en, err_en = self._run_cli(["setup", target, flag, "--lang", "en"])
                    self.assertEqual(2, rc_en)
                    self.assertEqual("", out_en)
                    self.assertEqual(1, len(err_en.splitlines()), repr(err_en))
                    self.assertIn("only supported", err_en)

                    rc_zh, out_zh, err_zh = self._run_cli(["setup", target, flag, "--lang", "zh"])
                    self.assertEqual(2, rc_zh)
                    self.assertEqual("", out_zh)
                    self.assertEqual(1, len(err_zh.splitlines()), repr(err_zh))
                    self.assertIn("仅支持", err_zh)

        # 6. --help takes precedence
        rc_h, out_h, err_h = self._run_cli(["setup", "doctor", "--help", "--json", "--markdown", "--dry-run"])
        self.assertEqual(0, rc_h, err_h)
        self.assertIn("--markdown", out_h)
        rc_h_zh, out_h_zh, _ = self._run_cli(["setup", "doctor", "--help", "--lang", "zh"])
        self.assertEqual(0, rc_h_zh)
        self.assertIn("健康体检", out_h_zh)

    def test_doctor_markdown_sanitization_cp1252_and_zero_heavy_imports(self) -> None:
        # Direct sanitizer check against CSI/OSC/bidi/control chars and Markdown escaping
        malicious = (
            "\x1b[31mred\x1b[0m \x1b]0;title\x07 "
            "\x1b]8;;http://evil\x1b\\link\x1b]8;;\x1b\\ "
            "\u202erev\u2066iso "
            "a\\b|c\r\nd\x00e"
        )
        sanitized = setup_cli._escape_markdown_cell(malicious)
        for bad in ("\x1b", "\x07", "\u202e", "\u2066", "\r", "\n", "\x00"):
            self.assertNotIn(bad, sanitized)
        self.assertIn("a\\\\b\\|c", sanitized)

        fake_report = {
            "schema_version": 1,
            "command": "setup doctor",
            "ok": False,
            "binary_on_path": True,
            "summary": {"total": 17, "healthy": 0, "warning": 0, "error": 1, "not_detected": 16},
            "targets": [],
            "findings": [{
                "target": "mcp-gemini",
                "code": "invalid_config_syntax",
                "severity": "error",
                "message": malicious,
                "fix_hint": "tokens setup mcp-gemini --dry-run | cat",
            }],
        }
        md = setup_cli.format_setup_doctor_markdown(fake_report, lang="en")
        for bad in ("\x1b", "\x07", "\u202e", "\u2066", "\x00"):
            self.assertNotIn(bad, md)
        self.assertIn("a\\\\b\\|c", md)
        self.assertIn("\\| cat", md)

        # cp1252 strict encoding check for EN term & markdown (healthy and unhealthy)
        gemini = self.fake_home / ".gemini" / "settings.json"
        gemini.parent.mkdir(parents=True)
        gemini.write_text("{bad", encoding="utf-8")
        for argv in (
            ["setup", "doctor", "--lang", "en"],
            ["setup", "doctor", "--markdown", "--lang", "en"],
            ["setup", "doctor", "--help", "--lang", "en"],
        ):
            buf = io.BytesIO()
            cp_stream = io.TextIOWrapper(buf, encoding="cp1252", errors="strict")
            with contextlib.redirect_stdout(cp_stream):
                try:
                    rc = setup_cli.run_cli(argv, stream=cp_stream)
                except SystemExit as exc:
                    rc = exc.code
            cp_stream.flush()
            self.assertIn(rc, (0, 1))
            decoded = buf.getvalue().decode("cp1252")
            self.assertTrue(decoded.strip())

        # Zero heavy imports in a fresh subprocess
        code = (
            "import sys\n"
            "from tokens_cli import cli\n"
            "for argv in (['setup', 'doctor'], ['setup', 'doctor', '--json'], ['setup', 'doctor', '--markdown']):\n"
            "    try:\n"
            "        cli.main(argv)\n"
            "    except SystemExit as e:\n"
            "        assert e.code == 0, e.code\n"
            "heavy = [m for m in ('tokens_cli.readers', 'tokens_cli.outcomes', "
            "'tokens_cli.report_dashboard', 'tokens_cli.doctor', 'tokens_cli.mcp_server') "
            "if m in sys.modules]\n"
            "assert not heavy, heavy\n"
        )
        proc = subprocess.run(
            [sys.executable, "-c", code],
            env=_subprocess_env(self.fake_home),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )
        self.assertEqual(0, proc.returncode, proc.stderr + proc.stdout)

    def test_r158_toml_syntax_edge_cases_and_c1_escape_stripping(self):
        # Valid TOML cases must pass both _check_toml_syntax and Py3.9/3.10 fallback.
        valid_cases = [
            "  [custom.tokens]\n  command = \"tokens line\"\n",
            '["a]b"]\nk = 1\n',
            'a = """hello""""\n',
            "\ufeff[custom.tokens]\nwhen = true\n",
        ]
        for raw in valid_cases:
            with self.subTest(valid=raw):
                self.assertTrue(setup_cli._check_toml_syntax(raw))
                self.assertTrue(setup_cli._check_toml_syntax_fallback(raw))

        # Invalid TOML cases must fail both _check_toml_syntax and fallback.
        invalid_cases = [
            "a =\n",
            "a = # only comment\n",
            'a = """hi""" garbage\n',
            "[unclosed\nk = 1\n",
        ]
        for raw in invalid_cases:
            with self.subTest(invalid=raw):
                self.assertFalse(setup_cli._check_toml_syntax(raw))
                self.assertFalse(setup_cli._check_toml_syntax_fallback(raw))

        # P3-1: 8-bit C1 OSC / DCS / APC / PM / unterminated OSC stripped cleanly.
        dirty = "\x9d0;OSC_C1\x9c\x1bPDCS_LEAK\x1b\\\x9fAPC_LEAK\x9c\x1b]0;UNTERM_OSC"
        cleaned = setup_cli._strip_ansi_bidi_ctrl(dirty)
        for canary in ("OSC_C1", "DCS_LEAK", "APC_LEAK", "UNTERM_OSC"):
            self.assertNotIn(canary, cleaned)


class SetupMcpAntigravityTests(unittest.TestCase):
    ENV_KEYS = SetupStatusTests.ENV_KEYS

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="tokens-setup-agy-test-")
        self.addCleanup(self._tmp.cleanup)
        self.fake_home = Path(self._tmp.name) / "home"
        self.fake_home.mkdir()

        env_patch: dict[str, str] = {"HOME": str(self.fake_home)}
        if os.name == "nt":
            env_patch["USERPROFILE"] = str(self.fake_home)
        env_patcher = mock.patch.dict(os.environ, env_patch, clear=False)
        env_patcher.start()
        self.addCleanup(env_patcher.stop)
        for key in self.ENV_KEYS:
            os.environ.pop(key, None)

        projects_dir = self.fake_home / ".claude" / "projects"
        cfg_patcher = mock.patch.object(config, "CLAUDE_PROJECTS", str(projects_dir))
        cfg_patcher.start()
        self.addCleanup(cfg_patcher.stop)

        which_patcher = mock.patch.object(
            setup_cli.shutil,
            "which",
            side_effect=lambda name: "/usr/local/bin/tokens" if name == "tokens" else None,
        )
        which_patcher.start()
        self.addCleanup(which_patcher.stop)

    def _run_cli(self, argv: list[str]) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                rc = cli.main(argv)
            except SystemExit as exc:
                rc = exc.code
        return rc, out.getvalue(), err.getvalue()

    def _assert_mode(self, path: str | Path, expected: int) -> None:
        if os.name == "posix":
            actual = stat.S_IMODE(os.stat(path).st_mode)
            self.assertEqual(expected, actual, f"expected {oct(expected)} got {oct(actual)} for {path}")

    def test_default_path_env_override_and_zero_heavy_imports(self) -> None:
        expected_default = self.fake_home / ".gemini" / "config" / "mcp_config.json"
        proc = subprocess.run(
            [sys.executable, "-m", "tokens_cli", "setup", "mcp-antigravity", "--dry-run", "--json"],
            env=_subprocess_env(self.fake_home),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )
        self.assertEqual(0, proc.returncode, proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertEqual("mcp-antigravity", payload["target"])
        self.assertEqual("would_install", payload["state"])
        self.assertEqual(str(expected_default), payload["path"])
        self.assertFalse(expected_default.exists())

        # Explicit env override + tilde expansion + whitespace fallback.
        explicit = Path(self._tmp.name) / "custom-agy" / "mcp_config.json"
        with mock.patch.dict(os.environ, {"TOKENS_ANTIGRAVITY_MCP_CONFIG": str(explicit)}):
            self.assertEqual(str(explicit), setup_cli.antigravity_mcp_config_path())
        with mock.patch.dict(os.environ, {"TOKENS_ANTIGRAVITY_MCP_CONFIG": "~/alt-agy/mcp_config.json"}):
            self.assertEqual(
                self.fake_home / "alt-agy" / "mcp_config.json",
                Path(setup_cli.antigravity_mcp_config_path()),
            )
        with mock.patch.dict(os.environ, {"TOKENS_ANTIGRAVITY_MCP_CONFIG": "   "}):
            self.assertEqual(str(expected_default), setup_cli.antigravity_mcp_config_path())

        # Fresh subprocess: zero heavy imports.
        code = (
            "import sys\n"
            "from tokens_cli import cli\n"
            "try:\n"
            "    cli.main(['setup', 'mcp-antigravity', '--print'])\n"
            "except SystemExit as e:\n"
            "    assert e.code == 0\n"
            "heavy = [m for m in ('tokens_cli.readers', 'tokens_cli.outcomes', "
            "'tokens_cli.report_dashboard', 'tokens_cli.doctor', 'tokens_cli.mcp_server') "
            "if m in sys.modules]\n"
            "assert not heavy, heavy\n"
        )
        proc_imp = subprocess.run(
            [sys.executable, "-c", code],
            env=_subprocess_env(self.fake_home),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )
        self.assertEqual(0, proc_imp.returncode, proc_imp.stderr + proc_imp.stdout)

    def test_lifecycle_print_dry_run_install_idempotent_custom_cmd_and_uninstall(self) -> None:
        cfg = self.fake_home / ".gemini" / "config" / "mcp_config.json"
        self.assertFalse(cfg.exists())

        # --print outputs official mcpServers schema without creating files.
        rc_p, out_p, err_p = self._run_cli(["setup", "mcp-antigravity", "--print"])
        self.assertEqual(0, rc_p, err_p)
        self.assertEqual(
            {"mcpServers": {"tokens": {"command": "tokens", "args": ["mcp"]}}},
            json.loads(out_p),
        )
        self.assertFalse(cfg.exists())

        # --dry-run reports would_install and diff without creating files.
        rc_d, out_d, err_d = self._run_cli(["setup", "mcp-antigravity", "--dry-run", "--json"])
        self.assertEqual(0, rc_d, err_d)
        pd = json.loads(out_d)
        self.assertEqual("would_install", pd["state"])
        self.assertIn('"mcpServers"', pd["diff"])
        self.assertFalse(cfg.exists())

        # Uninstall missing file reports not_configured cleanly.
        rc_um, out_um, _ = self._run_cli(["setup", "mcp-antigravity", "--uninstall", "--json"])
        self.assertEqual(0, rc_um)
        self.assertEqual("not_configured", json.loads(out_um)["state"])

        # Fresh human install (EN) creates parent dir + 0600 file and prints Antigravity hint.
        rc_en, out_en, err_en = self._run_cli(["setup", "mcp-antigravity", "--lang", "en"])
        self.assertEqual(0, rc_en, err_en)
        self.assertIn("Antigravity", out_en)
        self.assertIn("Restart Antigravity", out_en)
        self._assert_mode(cfg, 0o600)
        self.assertEqual(
            {"mcpServers": {"tokens": {"command": "tokens", "args": ["mcp"]}}},
            json.loads(cfg.read_text(encoding="utf-8")),
        )

        # Idempotent re-run creates zero backups.
        rc_r, out_r, err_r = self._run_cli(["setup", "mcp-antigravity", "--json"])
        self.assertEqual(0, rc_r, err_r)
        self.assertEqual("already_configured", json.loads(out_r)["state"])
        self.assertEqual([], list(cfg.parent.glob("mcp_config.json.bak.*")))

        # Custom --command updates with 0600 backup; subsequent default re-run stays idempotent.
        custom_cmd = "/opt/tokens/bin/tokens"
        rc_cmd, out_cmd, err_cmd = self._run_cli(
            ["setup", "mcp-antigravity", "--command", custom_cmd, "--json"]
        )
        self.assertEqual(0, rc_cmd, err_cmd)
        pcmd = json.loads(out_cmd)
        self.assertEqual("installed", pcmd["state"])
        self._assert_mode(pcmd["backup_path"], 0o600)
        self.assertEqual(
            {"command": custom_cmd, "args": ["mcp"]},
            json.loads(cfg.read_text(encoding="utf-8"))["mcpServers"]["tokens"],
        )
        rc_keep, out_keep, _ = self._run_cli(["setup", "mcp-antigravity", "--json"])
        self.assertEqual(0, rc_keep)
        self.assertEqual("already_configured", json.loads(out_keep)["state"])

        # Uninstall sole entry pops empty mcpServers container.
        rc_u0, out_u0, err_u0 = self._run_cli(["setup", "mcp-antigravity", "--uninstall", "--json"])
        self.assertEqual(0, rc_u0, err_u0)
        self.assertEqual("uninstalled", json.loads(out_u0)["state"])
        self.assertEqual({}, json.loads(cfg.read_text(encoding="utf-8")))

        # Install + uninstall preserves unrelated top-level keys and sibling mcpServers (ZH output).
        initial = {
            "autoApprove": False,
            "mcpServers": {
                "filesystem": {"command": "npx", "args": ["-y", "fs-server"]},
            },
        }
        cfg.write_text(json.dumps(initial, indent=2) + "\n", encoding="utf-8")
        rc_zh, out_zh, err_zh = self._run_cli(["setup", "mcp-antigravity", "--lang", "zh"])
        self.assertEqual(0, rc_zh, err_zh)
        self.assertIn("Antigravity", out_zh)
        self.assertIn("重启 Antigravity", out_zh)
        loaded = json.loads(cfg.read_text(encoding="utf-8"))
        self.assertEqual(initial["autoApprove"], loaded["autoApprove"])
        self.assertEqual(initial["mcpServers"]["filesystem"], loaded["mcpServers"]["filesystem"])
        self.assertEqual({"command": "tokens", "args": ["mcp"]}, loaded["mcpServers"]["tokens"])

        rc_u, out_u, err_u = self._run_cli(["setup", "mcp-antigravity", "--uninstall", "--json"])
        self.assertEqual(0, rc_u, err_u)
        self.assertEqual("uninstalled", json.loads(out_u)["state"])
        self.assertEqual(initial, json.loads(cfg.read_text(encoding="utf-8")))

        # Invalid --command values rejected with exit 2.
        for bad_cmd in ("", "   ", "tokens\n--evil"):
            rc_bad, _, err_bad = self._run_cli(["setup", "mcp-antigravity", "--command", bad_cmd])
            self.assertEqual(2, rc_bad)
            self.assertIn("--command", err_bad)

    def test_conflicts_invalid_json_directory_and_broken_symlink(self) -> None:
        cfg = self.fake_home / ".gemini" / "config" / "mcp_config.json"
        cfg.parent.mkdir(parents=True, exist_ok=True)

        # Unmanaged mcpServers.tokens (including extra env key) refused without --force.
        for unmanaged_entry in (
            {"command": "other", "args": ["serve"]},
            {"command": "tokens", "args": ["mcp"], "env": {"API_KEY": "secret"}},
        ):
            doc = {"mcpServers": {"tokens": unmanaged_entry}}
            cfg.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")

            rc_c, out_c, _ = self._run_cli(["setup", "mcp-antigravity", "--json", "--lang", "zh"])
            self.assertEqual(1, rc_c)
            pc = json.loads(out_c)
            self.assertEqual("conflict", pc["state"])
            self.assertIn("mcpServers.tokens", pc["message"])
            self.assertEqual(doc, json.loads(cfg.read_text(encoding="utf-8")))

            # Uninstall skips unmanaged entry untouched.
            rc_ue, out_ue, _ = self._run_cli(["setup", "mcp-antigravity", "--uninstall", "--json"])
            self.assertEqual(0, rc_ue)
            self.assertEqual("external_config", json.loads(out_ue)["state"])
            self.assertEqual(doc, json.loads(cfg.read_text(encoding="utf-8")))

        # --force backs up (0600) and replaces conflicting entry.
        rc_f, out_f, err_f = self._run_cli(["setup", "mcp-antigravity", "--force", "--json"])
        self.assertEqual(0, rc_f, err_f)
        pf = json.loads(out_f)
        self.assertEqual("installed", pf["state"])
        self._assert_mode(pf["backup_path"], 0o600)
        self.assertEqual(
            {"command": "tokens", "args": ["mcp"]},
            json.loads(cfg.read_text(encoding="utf-8"))["mcpServers"]["tokens"],
        )

        # Invalid JSON, non-object root, non-object mcpServers refused untouched.
        for raw, expected_state in (
            ("{broken json", "invalid_json"),
            ("[]", "invalid_settings"),
            (json.dumps({"mcpServers": ["bad"]}), "invalid_mcp_servers"),
        ):
            cfg.write_text(raw, encoding="utf-8")
            rc_bad, out_bad, _ = self._run_cli(["setup", "mcp-antigravity", "--json"])
            self.assertEqual(1, rc_bad)
            self.assertEqual(expected_state, json.loads(out_bad)["state"])
            self.assertEqual(raw, cfg.read_text(encoding="utf-8"))

        # Directory at config path refused safely.
        cfg.unlink()
        cfg.mkdir()
        rc_dir, out_dir, _ = self._run_cli(["setup", "mcp-antigravity", "--json"])
        self.assertEqual(1, rc_dir)
        self.assertEqual("unreadable", json.loads(out_dir)["state"])
        self.assertTrue(cfg.is_dir())
        cfg.rmdir()

        # Broken symlink at config path refused safely (POSIX).
        if os.name == "posix":
            os.symlink(str(self.fake_home / "does-not-exist.json"), str(cfg))
            rc_sym, out_sym, _ = self._run_cli(["setup", "mcp-antigravity", "--json"])
            self.assertEqual(1, rc_sym)
            self.assertEqual("unreadable", json.loads(out_sym)["state"])
            self.assertTrue(os.path.islink(cfg))
            cfg.unlink()

    def test_host_detection_boundaries_no_gemini_cli_false_positive(self) -> None:
        def _agy_state(*, which_fn=None) -> str:
            report = setup_cli.inspect_setup_status(
                which=(lambda _n: None) if which_fn is None else which_fn,
                category="mcp",
            )
            return {t["target"]: t["state"] for t in report["targets"]}["mcp-antigravity"]

        # 1. Clean empty home -> not_detected.
        self.assertEqual("not_detected", _agy_state())

        # 2. Gemini CLI installed (~/.gemini, settings.json, ~/.gemini/config dir, `gemini` binary)
        #    MUST NOT falsely report Antigravity as available!
        (self.fake_home / ".gemini" / "config").mkdir(parents=True)
        (self.fake_home / ".gemini" / "settings.json").write_text("{}\n", encoding="utf-8")
        report_gemini = setup_cli.inspect_setup_status(
            which=lambda name: "/usr/local/bin/gemini" if name == "gemini" else None,
            category="mcp",
        )
        states_gemini = {t["target"]: t["state"] for t in report_gemini["targets"]}
        self.assertEqual("available", states_gemini["mcp-gemini"])
        self.assertEqual("not_detected", states_gemini["mcp-antigravity"])

        # Whitespace-only env override also stays not_detected.
        with mock.patch.dict(os.environ, {"TOKENS_ANTIGRAVITY_MCP_CONFIG": "   "}):
            self.assertEqual("not_detected", _agy_state())

        # 3. Binary `agy` on PATH -> available.
        self.assertEqual(
            "available",
            _agy_state(which_fn=lambda name: "/usr/local/bin/agy" if name == "agy" else None),
        )

        # 4. ~/.gemini/antigravity dir -> available.
        agy_dir = self.fake_home / ".gemini" / "antigravity"
        agy_dir.mkdir()
        self.assertEqual("available", _agy_state())
        agy_dir.rmdir()
        self.assertEqual("not_detected", _agy_state())

        # 5. ~/.gemini/antigravity-cli dir -> available.
        agy_cli_dir = self.fake_home / ".gemini" / "antigravity-cli"
        agy_cli_dir.mkdir()
        self.assertEqual("available", _agy_state())
        agy_cli_dir.rmdir()
        self.assertEqual("not_detected", _agy_state())

        # 6. Existing ~/.gemini/config/mcp_config.json file alone -> available, then configured, then conflict.
        cfg = self.fake_home / ".gemini" / "config" / "mcp_config.json"
        cfg.write_text(json.dumps({"mcpServers": {"other": {"command": "node"}}}), encoding="utf-8")
        self.assertEqual("available", _agy_state())

        rc_inst, _, err_inst = self._run_cli(["setup", "mcp-antigravity", "--json"])
        self.assertEqual(0, rc_inst, err_inst)
        self.assertEqual("configured", _agy_state())

        cfg.write_text(
            json.dumps({"mcpServers": {"tokens": {"command": "custom", "args": ["serve"]}}}),
            encoding="utf-8",
        )
        self.assertEqual("conflict", _agy_state())
        cfg.write_text(
            json.dumps({"mcpServers": {"tokens": {"command": "tokens", "args": ["mcp"], "env": {"K": "v"}}}}),
            encoding="utf-8",
        )
        self.assertEqual("conflict", _agy_state())

        # 7. Explicit TOKENS_ANTIGRAVITY_MCP_CONFIG override -> available even before file exists.
        custom = Path(self._tmp.name) / "nonexistent-agy" / "mcp_config.json"
        with mock.patch.dict(os.environ, {"TOKENS_ANTIGRAVITY_MCP_CONFIG": str(custom)}):
            self.assertEqual("available", _agy_state())

    def test_doctor_export_scripts_help_and_cp1252(self) -> None:
        cfg = self.fake_home / ".gemini" / "config" / "mcp_config.json"

        # 1. Configured: doctor healthy + export-script / export-uninstall include mcp-antigravity.
        code, res = setup_cli.plan_mcp_antigravity()
        self.assertEqual(0, code, res)

        rc_doc, out_doc, err_doc = self._run_cli(["setup", "doctor", "--json"])
        self.assertEqual(0, rc_doc, err_doc)
        p_doc = json.loads(out_doc)
        self.assertTrue(p_doc["ok"])
        doc_map = {t["target"]: t["health"] for t in p_doc["targets"]}
        self.assertEqual("healthy", doc_map["mcp-antigravity"])

        bash_bin = _REAL_SHUTIL_WHICH("bash")
        for shell in ("bash", "powershell"):
            rc_es, out_es, err_es = self._run_cli(
                ["setup", "status", "--category", "mcp", "--export-script", shell]
            )
            self.assertEqual(0, rc_es, err_es)
            self.assertIn("tokens setup mcp-antigravity", out_es)
            rc_eu, out_eu, err_eu = self._run_cli(
                ["setup", "status", "--category", "mcp", "--export-uninstall", shell]
            )
            self.assertEqual(0, rc_eu, err_eu)
            self.assertIn("tokens setup mcp-antigravity --uninstall", out_eu)
            if shell == "bash" and bash_bin:
                for script in (out_es, out_eu):
                    chk = subprocess.run(
                        [bash_bin, "-n"],
                        input=script,
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        timeout=15,
                    )
                    self.assertEqual(0, chk.returncode, chk.stderr)

        # --category statusbar must exclude mcp-antigravity from exports.
        rc_sb, out_sb, _ = self._run_cli(
            ["setup", "status", "--category", "statusbar", "--export-script", "bash"]
        )
        self.assertEqual(0, rc_sb)
        self.assertNotIn("mcp-antigravity", out_sb)

        # 2. Conflict: doctor warning + privacy-safe export comment (never auto-written/uninstalled).
        canary_secret = "sk-ant-AGY-CANARY-SECRET-777"
        canary_sibling = "private_agy_internal_mcp"
        cfg.write_text(
            json.dumps({
                "apiKey": canary_secret,
                "mcpServers": {
                    canary_sibling: {"command": "node"},
                    "tokens": {"command": "other-agy-cmd", "args": ["serve"]},
                },
            }),
            encoding="utf-8",
        )
        rc_warn, out_warn, _ = self._run_cli(["setup", "doctor", "--json"])
        self.assertEqual(0, rc_warn)
        p_warn = json.loads(out_warn)
        self.assertTrue(p_warn["ok"])
        agy_findings = [f for f in p_warn["findings"] if f["target"] == "mcp-antigravity"]
        self.assertEqual(1, len(agy_findings))
        self.assertEqual("target_conflict", agy_findings[0]["code"])
        self.assertIn("tokens setup mcp-antigravity --dry-run", agy_findings[0]["fix_hint"])
        for leak in (str(self.fake_home), canary_secret, canary_sibling, "other-agy-cmd"):
            self.assertNotIn(leak, out_warn)

        rc_ec, out_ec, _ = self._run_cli(["setup", "status", "--export-script", "bash"])
        self.assertEqual(0, rc_ec)
        self.assertIn("# conflict: tokens setup mcp-antigravity --dry-run", out_ec)
        self.assertNotIn("\ntokens setup mcp-antigravity\n", out_ec)

        rc_euc, out_euc, _ = self._run_cli(["setup", "status", "--export-uninstall", "bash"])
        self.assertEqual(0, rc_euc)
        self.assertIn("# conflict: mcp-antigravity", out_euc)
        self.assertNotIn("tokens setup mcp-antigravity --uninstall", out_euc)

        # 3. Invalid JSON: doctor error exit 1 with zero privacy leaks.
        cfg.write_text("{broken_json_canary_" + canary_secret, encoding="utf-8")
        for extra in (["--json"], ["--markdown"], []):
            rc_err, out_err, stderr_err = self._run_cli(["setup", "doctor", *extra, "--lang", "en"])
            self.assertEqual(1, rc_err, stderr_err)
            combined = out_err + stderr_err
            self.assertIn("mcp-antigravity", combined)
            self.assertNotIn(canary_secret, combined)
            self.assertNotIn(str(self.fake_home), combined)

        # 4. Scoped --help EN/ZH and strict cp1252 check for EN outputs.
        rc_he, out_he, _ = self._run_cli(["setup", "mcp-antigravity", "--help"])
        self.assertEqual(0, rc_he)
        self.assertIn("TOKENS_ANTIGRAVITY_MCP_CONFIG", out_he)
        self.assertIn("~/.gemini/config/mcp_config.json", out_he)
        for flag in ("--dry-run", "--uninstall", "--force", "--print", "--command", "--json", "--lang"):
            self.assertIn(flag, out_he)

        rc_hz, out_hz, _ = self._run_cli(["setup", "mcp-antigravity", "--help", "--lang", "zh"])
        self.assertEqual(0, rc_hz)
        self.assertIn("演练", out_hz)
        self.assertIn("示例", out_hz)
        self.assertIn("TOKENS_ANTIGRAVITY_MCP_CONFIG", out_hz)

        cfg.unlink()
        for argv in (
            ["setup", "mcp-antigravity", "--help", "--lang", "en"],
            ["setup", "mcp-antigravity", "--dry-run", "--lang", "en"],
            ["setup", "mcp-antigravity", "--print", "--lang", "en"],
            ["setup", "status", "--lang", "en"],
            ["setup", "doctor", "--lang", "en"],
        ):
            buf = io.BytesIO()
            cp_stream = io.TextIOWrapper(buf, encoding="cp1252", errors="strict")
            with contextlib.redirect_stdout(cp_stream):
                try:
                    rc_cp = setup_cli.run_cli(argv, stream=cp_stream)
                except SystemExit as exc:
                    rc_cp = exc.code
            cp_stream.flush()
            self.assertEqual(0, rc_cp, argv)
            self.assertTrue(buf.getvalue().decode("cp1252").strip())


if __name__ == "__main__":
    unittest.main()
