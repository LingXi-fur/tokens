from tests import _hermetic  # noqa: F401

import contextlib
import io
import json
import os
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
        self.assertIn("claude-statusline", out_en)
        self.assertIn("Examples:", out_en)

        rc_zh, out_zh, _ = self._run_cli(["setup", "--help", "--lang", "zh"])
        self.assertEqual(0, rc_zh)
        self.assertIn("示例", out_zh)
        self.assertIn("claude-statusline", out_zh)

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


if __name__ == "__main__":
    unittest.main()
