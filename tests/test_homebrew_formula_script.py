"""Tests for scripts/build_homebrew_formula.py (offline, reproducible)."""
from __future__ import annotations

from tests import _hermetic  # noqa: F401

import contextlib
import hashlib
import importlib.util
import io
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest import mock
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = ROOT / "scripts" / "build_homebrew_formula.py"
SAMPLE_URL = (
    "https://github.com/LingXi-fur/tokens/releases/download/v0.5.0/"
    "ai_cli_tokens-0.5.0.tar.gz"
)
SAMPLE_SHA = "a" * 64


def _load_module():
    spec = importlib.util.spec_from_file_location("build_homebrew_formula", SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)
    return module


def _make_sdist(path: Path, payload: bytes = b"synthetic sdist content") -> str:
    with tarfile.open(path, "w:gz") as archive:
        info = tarfile.TarInfo(name="ai_cli_tokens-0.5.0/PKG-INFO")
        info.size = len(payload)
        archive.addfile(info, io.BytesIO(payload))
    return hashlib.sha256(path.read_bytes()).hexdigest()


class HomebrewFormulaScriptTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mod = _load_module()

    def _run(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch.object(
                urllib.request,
                "urlopen",
                side_effect=AssertionError("network call forbidden"),
            ),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            rc = self.mod.main(argv)
        return rc, out.getvalue(), err.getvalue()

    def test_generate_from_sha256_stdout_and_check(self):
        rc, out, err = self._run([
            "--version", "0.5.0",
            "--url", SAMPLE_URL,
            "--sha256", SAMPLE_SHA.upper(),
        ])
        self.assertEqual(0, rc, err)
        self.assertEqual("", err)
        self.assertIn("class AiCliTokens < Formula", out)
        self.assertIn("include Language::Python::Virtualenv", out)
        self.assertIn(f'url "{SAMPLE_URL}"', out)
        self.assertIn(f'sha256 "{SAMPLE_SHA}"', out)
        self.assertIn('license "MIT"', out)
        self.assertIn('depends_on "python@3.13"', out)
        self.assertIn("virtualenv_install_with_resources", out)
        self.assertIn("test do", out)
        self.assertIn('assert_match version.to_s, shell_output("#{bin}/tokens --version")', out)
        self.assertEqual([], self.mod.check_formula(out))

    def test_generate_from_local_sdist_and_atomic_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            sdist_path = Path(tmp) / "ai_cli_tokens-0.5.0.tar.gz"
            expected_sha = _make_sdist(sdist_path)
            out_path = Path(tmp) / "Formula" / "ai-cli-tokens.rb"

            rc, out, err = self._run([
                "--version", "0.5.0",
                "--url", SAMPLE_URL,
                "--sdist", str(sdist_path),
                "--output", str(out_path),
            ])
            self.assertEqual(0, rc, err)
            self.assertEqual("", out)
            self.assertEqual("", err)

            content = out_path.read_text(encoding="utf-8")
            self.assertIn(f'sha256 "{expected_sha}"', content)
            leftovers = [p.name for p in out_path.parent.iterdir() if p.name != out_path.name]
            self.assertEqual([], leftovers)

            rc_chk, out_chk, err_chk = self._run(["--check", str(out_path)])
            self.assertEqual(0, rc_chk, err_chk)
            self.assertIn("OK:", out_chk)

    def test_check_rejects_bad_formulas(self):
        good = self.mod.render_formula(version="0.5.0", url=SAMPLE_URL, sha256=SAMPLE_SHA)
        self.assertEqual([], self.mod.check_formula(good))

        bad_cases = {
            "http_url": good.replace(f'url "{SAMPLE_URL}"', f'url "{SAMPLE_URL.replace("https://", "http://")}"', 1),
            "http_homepage": good.replace('homepage "https://', 'homepage "http://', 1),
            "bad_sha": good.replace(SAMPLE_SHA, "xyz123"),
            "local_user_path": good.replace("Formula", "Formula # " + "/" + "Users/dev/secret", 1),
            "missing_test_do": good.replace("test do", "verify do"),
            "missing_virtualenv": good.replace("virtualenv_install_with_resources", "system 'true'"),
            "unbalanced_end": good + "end\n",
            "wrong_class": good.replace("AiCliTokens", "WrongName"),
            "query_string": good.replace(".tar.gz", ".tar.gz?token=1"),
        }
        with tempfile.TemporaryDirectory() as tmp:
            for name, bad_text in bad_cases.items():
                with self.subTest(case=name):
                    path = Path(tmp) / f"{name}.rb"
                    path.write_bytes(bad_text.encode("utf-8"))
                    rc, out, err = self._run(["--check", str(path)])
                    self.assertEqual(2, rc, f"{name}: rc={rc} out={out!r} err={err!r}")
                    self.assertEqual("", out)
                    lines = [ln for ln in err.splitlines() if ln.strip()]
                    self.assertEqual(1, len(lines), err)

    def test_validation_errors_single_line_exit_2(self):
        bad_invocations = [
            [],
            ["--version", "v0.5.0", "--url", SAMPLE_URL, "--sha256", SAMPLE_SHA],
            ["--version", "0.5", "--url", SAMPLE_URL, "--sha256", SAMPLE_SHA],
            ["--version", "0.5.0", "--url", "http://example.com/a.tar.gz", "--sha256", SAMPLE_SHA],
            ["--version", "0.5.0", "--url", SAMPLE_URL + "?a=1", "--sha256", SAMPLE_SHA],
            ["--version", "0.5.0", "--url", SAMPLE_URL + "#frag", "--sha256", SAMPLE_SHA],
            ["--version", "0.5.0", "--url", SAMPLE_URL + "\nfoo", "--sha256", SAMPLE_SHA],
            ["--version", "0.5.0", "--url", SAMPLE_URL, "--sha256", "deadbeef"],
            ["--version", "0.5.0", "--url", SAMPLE_URL, "--sha256", SAMPLE_SHA, "--sdist", "x.tar.gz"],
            ["--version", "0.5.0", "--url", SAMPLE_URL],
            ["--version", "0.5.0", "--url", SAMPLE_URL, "--sdist", "not-a-tarball.zip"],
            ["--version", "0.5.0", "--url", SAMPLE_URL, "--sha256", SAMPLE_SHA, "--output", "dir/"],
            ["--check", "nonexistent.rb"],
            ["--check", "a.rb", "--version", "0.5.0"],
            ["--bogus-flag"],
        ]
        for argv in bad_invocations:
            with self.subTest(argv=argv):
                rc, out, err = self._run(argv)
                self.assertEqual(2, rc, f"{argv}: rc={rc} err={err!r}")
                self.assertEqual("", out)
                lines = [ln for ln in err.splitlines() if ln.strip()]
                self.assertEqual(1, len(lines), err)

    def test_subprocess_utf8_and_cp1252_safety(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = os.environ.copy()
            env["HOME"] = tmp
            env["USERPROFILE"] = tmp
            env["PYTHONIOENCODING"] = "cp1252"
            out_path = Path(tmp) / "ai-cli-tokens.rb"
            proc = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPT_PATH),
                    "--version", "0.5.0",
                    "--url", SAMPLE_URL,
                    "--sha256", SAMPLE_SHA,
                    "--output", str(out_path),
                ],
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=30,
            )
            self.assertEqual(0, proc.returncode, proc.stderr)
            self.assertTrue(out_path.is_file())
            self.assertNotIn("UnicodeEncodeError", proc.stderr)

            chk = subprocess.run(
                [sys.executable, str(SCRIPT_PATH), "--check", str(out_path)],
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=30,
            )
            self.assertEqual(0, chk.returncode, chk.stderr)
            self.assertIn("OK:", chk.stdout)


if __name__ == "__main__":
    unittest.main()
