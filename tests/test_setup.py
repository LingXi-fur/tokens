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
        for target in ("claude-statusline", "starship", "tmux"):
            self.assertIn(target, out_en)
        self.assertIn("Examples:", out_en)

        rc_zh, out_zh, _ = self._run_cli(["setup", "--help", "--lang", "zh"])
        self.assertEqual(0, rc_zh)
        self.assertIn("示例", out_zh)
        for target in ("claude-statusline", "starship", "tmux"):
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
        self.config_file.write_text(original, encoding="utf-8", newline="")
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
        self.config_file.write_text(original, encoding="utf-8", newline="")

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
        self.config_file.write_text(original, encoding="utf-8", newline="")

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
        self.config_file.write_text(external, encoding="utf-8", newline="")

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
        self.config_file.write_text(content, encoding="utf-8", newline="")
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
        self.tmux_conf.write_text(original, encoding="utf-8", newline="")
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
        self.tmux_conf.write_text(existing, encoding="utf-8", newline="")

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
        self.tmux_conf.write_text(commented, encoding="utf-8", newline="")
        rc, out, err = self._run_cli(["setup", "tmux", "--json"])
        self.assertEqual(0, rc, err)
        self.assertEqual("installed", json.loads(out)["state"])

        corrupt = f"{setup_cli.TMUX_MARKER_END}\nset -ag status-right foo\n{setup_cli.TMUX_MARKER_START}\n"
        self.tmux_conf.write_text(corrupt, encoding="utf-8", newline="")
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


if __name__ == "__main__":
    unittest.main()
