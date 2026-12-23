from tests import _hermetic  # noqa: F401
import os
import re
import stat
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
PYPROJECT = ROOT / "pyproject.toml"
README = ROOT / "README.md"
PREVIEW = ROOT / "docs" / "assets" / "readme-preview.png"


def _sandbox_env(home):
    # Cline and Roo use XDG_CONFIG_HOME or APPDATA even when HOME changes.
    env = os.environ.copy()
    for key in (
        "XDG_CACHE_HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "APPDATA", "LOCALAPPDATA",
        "TOKENS_CLINE_DIR", "PI_CODING_AGENT_DIR", "TOKENS_QWEN_DIR", "QWEN_HOME", "CLAUDE_CONFIG_DIR", "CODEX_HOME", "GEMINI_CLI_HOME",
        "TOKENS_ANTIGRAVITY_DIR", "OPENCODE_DB",
    ):
        env.pop(key, None)
    env.update(HOME=str(home), USERPROFILE=str(home), PYTHONPATH=str(SRC))
    return env


def _toml_section(text, name):
    match = re.search(
        rf"(?ms)^\[{re.escape(name)}\]\s*$\n(.*?)(?=^\[|\Z)",
        text,
    )
    if not match:
        raise AssertionError(f"missing [{name}] section")
    return match.group(1)


def _toml_string(section, key):
    match = re.search(
        rf'(?m)^{re.escape(key)}\s*=\s*"([^"]+)"\s*$',
        section,
    )
    if not match:
        raise AssertionError(f"missing string key {key}")
    return match.group(1)


class ReleaseContractsTests(unittest.TestCase):
    def test_source_launcher_exists_and_is_executable(self):
        launcher = ROOT / "run"
        self.assertTrue(launcher.is_file())
        if os.name != "nt":
            mode = launcher.stat().st_mode
            self.assertTrue(mode & stat.S_IXUSR, "run must have its user executable bit set")
            self.assertTrue(os.access(launcher, os.X_OK), "run must be executable")

    def test_source_module_version_and_doctor_use_temporary_home(self):
        with tempfile.TemporaryDirectory() as tmp:
            sandbox = Path(tmp)
            home = sandbox / "home"
            work = sandbox / "work"
            home.mkdir()
            work.mkdir()
            env = _sandbox_env(home)

            version = subprocess.run(
                [sys.executable, "-m", "tokens_cli", "--version"],
                cwd=work,
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(0, version.returncode, version.stderr)
            project_version = _toml_string(
                _toml_section(PYPROJECT.read_text(encoding="utf-8"), "project"),
                "version",
            )
            self.assertEqual(version.stdout.strip(), f"tokens {project_version}")

            doctor = subprocess.run(
                [sys.executable, "-m", "tokens_cli", "doctor"],
                cwd=work,
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            output = doctor.stdout + doctor.stderr
            self.assertEqual(0, doctor.returncode, output)
            self.assertIn("tokens doctor", doctor.stdout)
            self.assertIn(str(home), output)
            self.assertIn(str(work / "out"), output)
            self.assertIn(str(home / ".claude" / "projects"), output)
            self.assertIn(str(home / ".gemini" / "tmp"), output)
            self.assertIn(str(home / ".codex" / "sessions"), output)
            from tokens_cli import config
            cline_root = config.resolve_cline_dirs(env={}, home=str(home))[0]
            self.assertIn(cline_root, output)
            real_home = str(Path.home())
            if real_home != str(home):
                self.assertNotIn(real_home, output)

    def test_pyproject_exposes_source_layout_console_script_and_assets(self):
        text = PYPROJECT.read_text(encoding="utf-8")

        scripts = _toml_section(text, "project.scripts")
        self.assertEqual("tokens_cli.cli:main", _toml_string(scripts, "tokens"))

        setuptools = _toml_section(text, "tool.setuptools")
        package_dir = re.search(
            r'(?m)^package-dir\s*=\s*\{\s*""\s*=\s*"([^"]+)"\s*\}\s*$',
            setuptools,
        )
        self.assertIsNotNone(package_dir, "missing setuptools package-dir mapping")
        self.assertEqual("src", package_dir.group(1))

        finder = _toml_section(text, "tool.setuptools.packages.find")
        where = re.search(r"(?ms)^where\s*=\s*\[(.*?)\]", finder)
        self.assertIsNotNone(where, "missing package finder path")
        self.assertEqual(["src"], re.findall(r'"([^"]+)"', where.group(1)))

        package_data = _toml_section(text, "tool.setuptools.package-data")
        tokens_assets = re.search(r"(?ms)^tokens_cli\s*=\s*\[(.*?)\]", package_data)
        self.assertIsNotNone(tokens_assets, "missing tokens_cli package data")
        self.assertEqual(
            {
                "dashboard_assets/*.html",
                "dashboard_assets/*.css",
                "dashboard_assets/*.js",
            },
            set(re.findall(r'"([^"]+)"', tokens_assets.group(1))),
        )

    def test_package_and_project_versions_agree(self):
        project_version = _toml_string(
            _toml_section(PYPROJECT.read_text(encoding="utf-8"), "project"),
            "version",
        )
        package_text = (SRC / "tokens_cli" / "__init__.py").read_text(encoding="utf-8")
        match = re.search(r'^__version__\s*=\s*"([^"]+)"\s*$', package_text, re.M)
        self.assertIsNotNone(match, "missing package version")
        self.assertEqual(project_version, match.group(1))
        self.assertRegex(project_version, r"^\d+\.\d+\.\d+$")

    def test_candidate_checklist_lists_all_dashboard_assets(self):
        checklist = (ROOT / "docs" / "release-candidate-checklist.md").read_text(
            encoding="utf-8"
        )
        staging = checklist.split("工具与依赖（离线纪律）：", 1)[0].split(
            "源码白名单暂存区（clean staging）：", 1
        )[1]
        for asset in (SRC / "tokens_cli" / "dashboard_assets").iterdir():
            if asset.suffix in (".html", ".css", ".js"):
                with self.subTest(asset=asset.name):
                    self.assertIn(f"`{asset.name}`", staging)

    def test_calendar_core_is_embedded_once_before_dashboard_consumer(self):
        sys.path.insert(0, str(SRC))
        try:
            from tokens_cli import report_dashboard
        finally:
            sys.path.pop(0)
        template = report_dashboard._dashboard_template()
        namespace = "global.CalendarCore="
        consumer = "CalendarCore.create({isoDayValid,addISODays,dailySafeInt})"
        self.assertEqual(1, template.count(namespace))
        self.assertEqual(1, template.count(consumer))
        self.assertLess(template.index(namespace), template.index(consumer))
        self.assertNotIn('__SCRIPT__', template)
        self.assertNotIn('__STYLE__', template)

    def test_dashboard_assets_exist_and_are_embedded(self):
        assets = SRC / "tokens_cli" / "dashboard_assets"
        for name in ("template.html", "dashboard.css", "cost_core.js", "calendar_core.js", "budget_core.js", "credit_core.js", "subscription_core.js", "period_core.js", "insight_core.js", "dashboard.js"):
            with self.subTest(asset=name):
                self.assertTrue((assets / name).is_file())
                self.assertGreater((assets / name).stat().st_size, 0)

        with tempfile.TemporaryDirectory() as tmp:
            sandbox = Path(tmp)
            home = sandbox / "home"
            work = sandbox / "work"
            home.mkdir()
            work.mkdir()
            env = _sandbox_env(home)
            probe = subprocess.run(
                [
                    sys.executable,
                    "-c",
                    "from tokens_cli import report_dashboard as r; "
                    "assert 'cost-price-btn' in r._TEMPLATE; "
                    "assert 'cost-csv-btn' in r._TEMPLATE; "
                    "assert 'function exportCostCSV' in r._TEMPLATE; "
                    "assert 'data-cost-restore' in r._TEMPLATE; "
                    "assert 'function costComputeView' in r._TEMPLATE; "
                    "assert '.cost-' in r._TEMPLATE; "
                    "assert '__STYLE__' not in r._TEMPLATE; "
                    "assert '__SCRIPT__' not in r._TEMPLATE",
                ],
                cwd=work,
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(0, probe.returncode, probe.stderr)

    def test_dashboard_javascript_contract_tests_are_node_guarded(self):
        expected = {
            ROOT / "tests" / "test_dashboard.py": 18,
            ROOT / "tests" / "test_dashboard_exports.py": 1,
        }
        for path, minimum_guards in expected.items():
            text = path.read_text(encoding="utf-8")
            with self.subTest(test_file=path.name):
                self.assertIn('shutil.which("node")', text)
                self.assertIn("requires_node = unittest.skipUnless", text)
                self.assertGreaterEqual(text.count("@requires_node"), minimum_guards)

    def test_readme_preview_is_tracked_synthetic_png(self):
        readme = README.read_text(encoding="utf-8")
        self.assertIn("docs/assets/readme-preview.png", readme)
        self.assertRegex(readme, r"(?i)synthetic[^\n]*preview|preview[^\n]*synthetic")

        data = PREVIEW.read_bytes()
        self.assertGreaterEqual(len(data), 33)
        self.assertEqual(b"\x89PNG\r\n\x1a\n", data[:8])
        self.assertEqual(b"IHDR", data[12:16])
        width, height = struct.unpack(">II", data[16:24])
        self.assertGreaterEqual(width, 640)
        self.assertGreaterEqual(height, 360)
        self.assertLessEqual(width, 5000)
        self.assertLessEqual(height, 5000)

        tracked = subprocess.run(
            [
                "git",
                "ls-files",
                "--error-unmatch",
                "--",
                "docs/assets/readme-preview.png",
            ],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(
            0,
            tracked.returncode,
            "README preview must be tracked by Git, not only present locally",
        )


if __name__ == "__main__":
    unittest.main()
