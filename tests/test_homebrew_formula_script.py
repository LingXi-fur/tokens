"""Tests for scripts/build_homebrew_formula.py (offline, reproducible)."""
from __future__ import annotations

from tests import _hermetic  # noqa: F401

import contextlib
import hashlib
import importlib.util
import io
import os
from pathlib import Path
import re
import shutil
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
        self.assertIn('require "json"', out)
        self.assertIn('assert_match version.to_s, shell_output("#{bin}/tokens --version")', out)
        self.assertIn('assert_match "usage:", shell_output("#{bin}/tokens --help")', out)
        self.assertIn('isolated_home = testpath/"home"', out)
        self.assertIn('ENV["HOME"] = isolated_home.to_s', out)
        self.assertIn('ENV["USERPROFILE"] = isolated_home.to_s', out)
        self.assertIn('ENV["XDG_CONFIG_HOME"] = (isolated_home/".config").to_s', out)
        self.assertIn('JSON.parse(shell_output("#{bin}/tokens setup status --json"))', out)
        self.assertIn('assert_equal "setup status", status["command"]', out)
        self.assertEqual([], self.mod.check_formula(out))
        verify_errors, verify_summary = self.mod.verify_formula(out)
        self.assertEqual([], verify_errors)
        self.assertEqual("AiCliTokens", verify_summary["class"])
        self.assertEqual("MIT", verify_summary["license"])
        self.assertEqual("github.com", verify_summary["url_host"])

        ruby_bin = shutil.which("ruby")
        if ruby_bin:
            proc = subprocess.run(
                [ruby_bin, "-c"],
                input=out,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=15,
            )
            self.assertEqual(0, proc.returncode, proc.stderr)
            self.assertIn("Syntax OK", proc.stdout)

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

            ver = subprocess.run(
                [sys.executable, str(SCRIPT_PATH), "--verify-formula", str(out_path)],
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=30,
            )
            self.assertEqual(0, ver.returncode, ver.stderr)
            self.assertIn("OK:", ver.stdout)
            self.assertIn("license=MIT", ver.stdout)

            readme_path = Path(tmp) / "README.md"
            rm = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPT_PATH),
                    "--version", "0.5.0",
                    "--tap-readme", str(readme_path),
                ],
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=30,
            )
            self.assertEqual(0, rm.returncode, rm.stderr)
            self.assertTrue(readme_path.is_file())
            self.assertNotIn("UnicodeEncodeError", rm.stderr)

            rm_stdout = subprocess.run(
                [sys.executable, str(SCRIPT_PATH), "--version", "0.5.0", "--tap-readme", "-"],
                env=env,
                capture_output=True,
                timeout=30,
            )
            self.assertEqual(0, rm_stdout.returncode, rm_stdout.stderr.decode("utf-8", errors="replace"))
            self.assertIn("brew tap LingXi-fur/tap", rm_stdout.stdout.decode("utf-8"))
            self.assertNotIn(b"UnicodeEncodeError", rm_stdout.stderr)

    def test_verify_formula_accepts_github_and_pypi_sdists(self):
        pypi_url = (
            "https://files.pythonhosted.org/packages/source/a/ai_cli_tokens/"
            "ai_cli_tokens-0.6.0.tar.gz"
        )
        with tempfile.TemporaryDirectory() as tmp:
            for name, url in (("github", SAMPLE_URL), ("pypi", pypi_url)):
                with self.subTest(source=name):
                    formula = self.mod.render_formula(
                        version="0.6.0",
                        url=url,
                        sha256="b" * 64,
                    )
                    path = Path(tmp) / f"{name}.rb"
                    path.write_bytes(formula.encode("utf-8"))
                    rc, out, err = self._run(["--verify-formula", str(path)])
                    self.assertEqual(0, rc, err)
                    self.assertEqual("", err)
                    self.assertIn("OK:", out)
                    self.assertIn("class=AiCliTokens", out)
                    self.assertIn("license=MIT", out)
                    self.assertIn("python=python@3.13", out)
                    self.assertIn("sha256=" + ("b" * 12), out)
                    expected_host = "github.com" if name == "github" else "files.pythonhosted.org"
                    self.assertIn(f"url_host={expected_host}", out)

    def test_verify_formula_rejects_tampered_formulas(self):
        good = self.mod.render_formula(version="0.6.0", url=SAMPLE_URL, sha256=SAMPLE_SHA)
        fake_sk = "sk-" + "1234567890abcdef12345678"
        fake_ghp = "ghp_" + "AbCdEfGhIjKlMnOpQrStUvWxYz"
        fake_pw = "super_secret_pw_99"
        fake_userinfo_pw = "UltraSecretPass99"
        win_local = "C:" + "\\Users\\dev\\tokens"
        win_local_lower = "C:" + "\\users\\alice\\work"

        bad_cases = {
            "short_sha": (good.replace(SAMPLE_SHA, "deadbeef"), "64 lowercase hexadecimal"),
            "uppercase_sha": (good.replace(SAMPLE_SHA, "A" * 64), "64 lowercase hexadecimal"),
            "empty_sha": (good.replace(SAMPLE_SHA, ""), "must not be empty"),
            "placeholder_sha": (good.replace(SAMPLE_SHA, "<REPLACE_WITH_SHA256>"), "64 lowercase hexadecimal"),
            "zero_sha": (good.replace(SAMPLE_SHA, "0" * 64), "all-zero placeholder"),
            "http_url": (good.replace(SAMPLE_URL, SAMPLE_URL.replace("https://", "http://")), "https"),
            "untrusted_host": (
                good.replace(SAMPLE_URL, "https://example.com/ai_cli_tokens-0.6.0.tar.gz"),
                "url host",
            ),
            "wrong_github_repo": (
                good.replace(SAMPLE_URL, "https://github.com/other/repo/releases/download/v0.6.0/pkg.tar.gz"),
                "/lingxi-fur/tokens/",
            ),
            "encoded_dotdot_url": (
                good.replace(
                    SAMPLE_URL,
                    "https://github.com/LingXi-fur/tokens/releases/download/v0.6.0/%2e%2e/%2e%2e/other/repo/pkg.tar.gz",
                ),
                "path traversal",
            ),
            "double_encoded_dotdot_url": (
                good.replace(
                    SAMPLE_URL,
                    "https://github.com/LingXi-fur/tokens/releases/download/v0.6.0/%252e%252e/pkg.tar.gz",
                ),
                "path traversal",
            ),
            "encoded_slash_url": (
                good.replace(
                    SAMPLE_URL,
                    "https://github.com/LingXi-fur/tokens/releases/download/v0.6.0/a%2fb.tar.gz",
                ),
                "encoded path separator",
            ),
            "encoded_backslash_url": (
                good.replace(
                    SAMPLE_URL,
                    "https://github.com/LingXi-fur/tokens/releases/download/v0.6.0/a%5cb.tar.gz",
                ),
                "encoded path separator",
            ),
            "wheel_url": (good.replace(".tar.gz", ".whl"), ".tar.gz or .tgz"),
            "missing_license": (good.replace('  license "MIT"\n', ""), "license declaration"),
            "wrong_license": (good.replace('license "MIT"', 'license "Apache-2.0"'), 'license must be "MIT"'),
            "missing_desc": (good.replace(f'  desc "{self.mod.DEFAULT_DESC}"\n', ""), "desc declaration"),
            "empty_desc": (good.replace(self.mod.DEFAULT_DESC, ""), "non-empty single-line"),
            "missing_homepage": (good.replace(f'  homepage "{self.mod.DEFAULT_HOMEPAGE}"\n', ""), "homepage declaration"),
            "wrong_homepage": (good.replace(self.mod.DEFAULT_HOMEPAGE, "https://example.com/tokens"), "homepage must be"),
            "missing_python_dep": (good.replace('  depends_on "python@3.13"\n', ""), "Python dependency"),
            "missing_test_do": (good.replace("test do", "verify do"), "test do"),
            "empty_test_do": (
                re.sub(r"  test do\n.*?\n  end\n", "  test do\n    # nothing here\n  end\n", good, flags=re.S),
                "must not be empty",
            ),
            "unbalanced_end": (good + "end\n", "unmatched 'end'"),
            "wrong_class": (good.replace("AiCliTokens", "OtherFormula"), "class AiCliTokens < Formula"),
            "dup_single_quoted_url": (
                good.replace(f'  url "{SAMPLE_URL}"\n', f'  url "{SAMPLE_URL}"\n  url \'http://evil.com/x.tar.gz\'\n'),
                "expected exactly 1 url declaration, found 2",
            ),
            "dup_paren_url": (
                good.replace(f'  url "{SAMPLE_URL}"\n', f'  url "{SAMPLE_URL}"\n  url(\'http://evil.com/x.tar.gz\')\n'),
                "expected exactly 1 url declaration, found 2",
            ),
            "dup_single_quoted_license": (
                good.replace('  license "MIT"\n', '  license "MIT"\n  license \'Apache-2.0\'\n'),
                "expected exactly 1 license declaration, found 2",
            ),
            "dup_single_quoted_sha": (
                good.replace(f'  sha256 "{SAMPLE_SHA}"\n', f'  sha256 "{SAMPLE_SHA}"\n  sha256 \'deadbeef\'\n'),
                "expected exactly 1 sha256 declaration, found 2",
            ),
            "dup_single_quoted_homepage": (
                good.replace(
                    f'  homepage "{self.mod.DEFAULT_HOMEPAGE}"\n',
                    f'  homepage "{self.mod.DEFAULT_HOMEPAGE}"\n  homepage \'https://evil.example/\'\n',
                ),
                "expected exactly 1 homepage declaration, found 2",
            ),
            "macos_local_path": (good + "# /" + "Users/alice/secret\n", "/Users/"),
            "linux_local_path": (good + "# /" + "home/bob/tokens\n", "/home/"),
            "windows_local_path": (good + "# " + win_local + "\n", "C:\\Users\\"),
            "windows_local_path_lower": (good + "# " + win_local_lower + "\n", "C:\\Users\\"),
            "secret_sk": (good + f"# {fake_sk}\n", "api-key-sk"),
            "secret_ghp": (good + f"# {fake_ghp}\n", "github-token"),
            "secret_assignment": (good + f'api_key = "{fake_pw}"\n', "hardcoded-credential"),
            "secret_hash_rocket": (good + f'api_key => "{fake_userinfo_pw}"\n', "hardcoded-credential"),
            "secret_aws_secret_access_key": (
                good + f'aws_secret_access_key = "{fake_userinfo_pw}"\n',
                "hardcoded-credential",
            ),
            "secret_in_sha_field": (good.replace(SAMPLE_SHA, fake_sk), "64 lowercase hexadecimal"),
            "secret_in_license_field": (good.replace('license "MIT"', f'license "{fake_sk}"'), 'license must be "MIT"'),
            "secret_in_homepage_field": (
                good.replace(self.mod.DEFAULT_HOMEPAGE, f"https://evil.com/{fake_ghp}"),
                "homepage must be",
            ),
            "userinfo_in_url_field": (
                good.replace(
                    SAMPLE_URL,
                    f"https://user:{fake_userinfo_pw}@github.com/LingXi-fur/tokens/a.tar.gz",
                ),
                "without credentials",
            ),
        }

        with tempfile.TemporaryDirectory() as tmp:
            for name, (bad_text, expected_substr) in bad_cases.items():
                with self.subTest(case=name):
                    path = Path(tmp) / f"{name}.rb"
                    path.write_bytes(bad_text.encode("utf-8"))
                    rc, out, err = self._run(["--verify-formula", str(path)])
                    self.assertEqual(2, rc, f"{name}: rc={rc} out={out!r} err={err!r}")
                    self.assertEqual("", out)
                    self.assertIn(expected_substr, err, f"{name}: err={err!r}")
                    for secret in (fake_sk, fake_ghp, fake_pw, fake_userinfo_pw):
                        self.assertNotIn(secret, err, f"{name}: secret leaked in stderr!")

            # Verify CLI flags also redact secrets/userinfo.
            rc_u, out_u, err_u = self._run([
                "--version", "0.6.0",
                "--url", f"https://user:{fake_userinfo_pw}@github.com/LingXi-fur/tokens/a.tar.gz",
                "--sha256", SAMPLE_SHA,
            ])
            self.assertEqual(2, rc_u)
            self.assertEqual("", out_u)
            self.assertNotIn(fake_userinfo_pw, err_u)

            rc_s, out_s, err_s = self._run([
                "--version", "0.6.0",
                "--url", SAMPLE_URL,
                "--sha256", fake_sk,
            ])
            self.assertEqual(2, rc_s)
            self.assertEqual("", out_s)
            self.assertNotIn(fake_sk, err_s)

            # Verify single-quoted '#' inside a string doesn't truncate comment stripping.
            self.assertEqual(
                "x = 'a#b' ",
                self.mod._strip_comment("x = 'a#b' # comment"),
            )

            multi_bad = (
                good.replace('  license "MIT"\n', "")
                .replace(SAMPLE_SHA, "invalid")
                .replace("test do", "verify do")
            )
            multi_path = Path(tmp) / "multi.rb"
            multi_path.write_bytes(multi_bad.encode("utf-8"))
            rc, out, err = self._run(["--verify-formula", str(multi_path)])
            self.assertEqual(2, rc)
            self.assertEqual("", out)
            err_lines = [ln for ln in err.splitlines() if ln.strip()]
            self.assertGreaterEqual(len(err_lines), 3, err)

    def test_verify_formula_cli_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad_utf8 = Path(tmp) / "bad_utf8.rb"
            bad_utf8.write_bytes(b"\xff\xfe\xfd")
            bad_invocations = [
                ["--verify-formula", ""],
                ["--check", ""],
                ["--verify-formula", str(Path(tmp) / "missing.rb")],
                ["--verify-formula", str(tmp)],
                ["--verify-formula", str(bad_utf8)],
                ["--verify-formula", "a.rb", "--check", "a.rb"],
                ["--verify-formula", "a.rb", "--version", "0.6.0"],
                ["--verify-formula", "a.rb", "--tap-readme", "README.md"],
                ["--verify-formula", "bad\nname.rb"],
            ]
            for argv in bad_invocations:
                with self.subTest(argv=argv):
                    rc, out, err = self._run(argv)
                    self.assertEqual(2, rc, f"{argv}: rc={rc} err={err!r}")
                    self.assertEqual("", out)
                    self.assertIn("error:", err)
                    if argv == ["--verify-formula", ""]:
                        self.assertIn("invalid --verify-formula path", err)
                    elif argv == ["--check", ""]:
                        self.assertIn("invalid --check path", err)

    def test_tap_readme_generation_atomic_and_content(self):
        expected_version = self.mod.read_project_version()
        with tempfile.TemporaryDirectory() as tmp:
            readme_path = Path(tmp) / "tap" / "README.md"
            rc, out, err = self._run(["--tap-readme", str(readme_path)])
            self.assertEqual(0, rc, err)
            self.assertEqual("", out)
            self.assertEqual("", err)
            self.assertTrue(readme_path.is_file())
            leftovers = [p.name for p in readme_path.parent.iterdir() if p.name != readme_path.name]
            self.assertEqual([], leftovers)

            content = readme_path.read_text(encoding="utf-8")
            for required in (
                "brew tap LingXi-fur/tap",
                "brew install ai-cli-tokens",
                "brew upgrade ai-cli-tokens",
                "brew test ai-cli-tokens",
                expected_version,
                "MIT",
                "https://github.com/LingXi-fur/tokens",
            ):
                self.assertIn(required, content)
            self.assertNotIn("/Users/", content)
            self.assertNotIn("/home/", content)
            self.assertNotIn("C:\\Users\\", content)
            for placeholder in ("TODO", "TBD", "REPLACE_ME", "<version>", "<sha256>"):
                self.assertNotIn(placeholder, content)

            # Overwrite atomically with explicit version.
            rc2, out2, err2 = self._run([
                "--version", "0.7.0",
                "--tap-readme", str(readme_path),
            ])
            self.assertEqual(0, rc2, err2)
            self.assertEqual("", out2)
            self.assertIn("0.7.0", readme_path.read_text(encoding="utf-8"))
            self.assertEqual(
                [],
                [p.name for p in readme_path.parent.iterdir() if p.name != readme_path.name],
            )

            # Combined generation of formula + tap README.
            formula_path = Path(tmp) / "tap" / "Formula" / "ai-cli-tokens.rb"
            rc3, out3, err3 = self._run([
                "--version", "0.6.0",
                "--url", SAMPLE_URL.replace("0.5.0", "0.6.0"),
                "--sha256", SAMPLE_SHA,
                "--output", str(formula_path),
                "--tap-readme", str(readme_path),
            ])
            self.assertEqual(0, rc3, err3)
            self.assertEqual("", out3)
            self.assertTrue(formula_path.is_file())
            self.assertIn("0.6.0", readme_path.read_text(encoding="utf-8"))
            rc_ver, out_ver, err_ver = self._run(["--verify-formula", str(formula_path)])
            self.assertEqual(0, rc_ver, err_ver)
            self.assertIn("OK:", out_ver)

            # Stdout mode works standalone; rejects dual stdout.
            rc4, out4, err4 = self._run(["--version", "0.6.0", "--tap-readme", "-"])
            self.assertEqual(0, rc4, err4)
            self.assertIn("brew tap LingXi-fur/tap", out4)

            rc5, out5, err5 = self._run([
                "--version", "0.6.0",
                "--url", SAMPLE_URL,
                "--sha256", SAMPLE_SHA,
                "--tap-readme", "-",
            ])
            self.assertEqual(2, rc5)
            self.assertEqual("", out5)
            self.assertIn("error:", err5)

            # Invalid paths / flags rejected.
            for bad_argv in (
                ["--tap-readme", "dir/"],
                ["--version", "invalid", "--tap-readme", str(readme_path)],
                ["--check", str(formula_path), "--tap-readme", str(readme_path)],
            ):
                with self.subTest(bad_argv=bad_argv):
                    rc_b, out_b, err_b = self._run(bad_argv)
                    self.assertEqual(2, rc_b)
                    self.assertEqual("", out_b)
                    self.assertIn("error:", err_b)


if __name__ == "__main__":
    unittest.main()
