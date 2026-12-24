from tests import _hermetic  # noqa: F401
import ast
import contextlib
import io
import os
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import capture_readme_preview as preview  # noqa: E402

SCRIPT_PATH = SCRIPTS / "capture_readme_preview.py"
WORKFLOW_TEMPLATE = ROOT / "examples" / "github-profile-metrics.yml"
TRACKED_PREVIEW = ROOT / "docs" / "assets" / "readme-preview.png"


def _png_chunk(chunk_type: bytes, data: bytes, crc_override: int = None) -> bytes:
    crc = (zlib.crc32(chunk_type + data) & 0xFFFFFFFF) if crc_override is None else crc_override
    return struct.pack(">I", len(data)) + chunk_type + data + struct.pack(">I", crc)


def _make_fake_png(
    width: int,
    height: int,
    total_size: int = 12_000,
    chunk_type: bytes = b"IHDR",
    *,
    corrupt_ihdr_crc: bool = False,
    include_idat: bool = True,
    include_iend: bool = True,
    trailing_bytes: bytes = b"",
) -> bytes:
    ihdr_data = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    crc_override = ((zlib.crc32(chunk_type + ihdr_data) & 0xFFFFFFFF) ^ 0xFFFFFFFF) if corrupt_ihdr_crc else None
    parts = [b"\x89PNG\r\n\x1a\n", _png_chunk(chunk_type, ihdr_data, crc_override=crc_override)]
    fixed_len = sum(len(p) for p in parts) + (12 if include_iend else 0) + len(trailing_bytes)
    if include_idat:
        idat_payload_len = max(0, total_size - fixed_len - 12)
        parts.append(_png_chunk(b"IDAT", b"\x00" * idat_payload_len))
    elif total_size > fixed_len:
        parts.append(_png_chunk(b"tEXt", b"\x00" * max(0, total_size - fixed_len - 12)))
    if include_iend:
        parts.append(_png_chunk(b"IEND", b""))
    if trailing_bytes:
        parts.append(trailing_bytes)
    return b"".join(parts)


def _playwright_chromium_available() -> bool:
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return False
    try:
        with sync_playwright() as pw:
            exe = Path(pw.chromium.executable_path)
            return exe.exists()
    except Exception:
        return False


def _run_main(argv):
    stdout = io.StringIO()
    stderr = io.StringIO()
    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        try:
            code = preview.main(argv)
        except SystemExit as exc:
            code = exc.code if isinstance(exc.code, int) else 2
    return code, stdout.getvalue(), stderr.getvalue()


class CaptureReadmePreviewUnitTests(unittest.TestCase):
    def test_script_is_python39_compatible_and_has_no_personal_paths(self):
        source = SCRIPT_PATH.read_text(encoding="utf-8")
        ast.parse(source, filename=str(SCRIPT_PATH), feature_version=(3, 9))
        self.assertIn("from __future__ import annotations", source)
        self.assertNotIn("/Users/", source)
        self.assertNotIn("/home/", source)

    def test_check_accepts_existing_tracked_readme_preview(self):
        code, stdout, stderr = _run_main(["--check", str(TRACKED_PREVIEW)])
        self.assertEqual(0, code, stderr)
        self.assertTrue(stdout.startswith("OK: "), stdout)
        self.assertIn("2440x2098", stdout)

    def test_check_works_in_subprocess_without_playwright(self):
        env = os.environ.copy()
        env["PYTHONPATH"] = str(ROOT / "src")
        result = subprocess.run(
            [
                sys.executable,
                "-c",
                "import sys; sys.modules['playwright']=None; sys.modules['playwright.sync_api']=None; "
                f"sys.path.insert(0, {str(SCRIPTS)!r}); import capture_readme_preview as m; "
                f"raise SystemExit(m.main(['--check', {str(TRACKED_PREVIEW)!r}]))",
            ],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            check=False,
        )
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("OK:", result.stdout)

    def test_check_rejects_invalid_png_inputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)

            missing = base / "missing.png"
            code, _, stderr = _run_main(["--check", str(missing)])
            self.assertNotEqual(0, code)
            self.assertIn("does not exist", stderr)

            code, _, stderr = _run_main(["--check", str(base)])
            self.assertNotEqual(0, code)
            self.assertIn("directory", stderr)

            with self.assertRaisesRegex(ValueError, "null bytes"):
                preview.validate_png("bad\x00path.png")

            non_png = base / "not-a-png.png"
            non_png.write_bytes(b"X" * 12_000)
            code, _, stderr = _run_main(["--check", str(non_png)])
            self.assertNotEqual(0, code)
            self.assertIn("signature", stderr)

            tiny = base / "tiny.png"
            tiny.write_bytes(_make_fake_png(1220, 1049, total_size=10_000))
            code, _, stderr = _run_main(["--check", str(tiny)])
            self.assertNotEqual(0, code)
            self.assertIn("too small", stderr)

            bad_ihdr = base / "bad-ihdr.png"
            bad_ihdr.write_bytes(_make_fake_png(1220, 1049, total_size=12_000, chunk_type=b"NOPE"))
            code, _, stderr = _run_main(["--check", str(bad_ihdr)])
            self.assertNotEqual(0, code)
            self.assertIn("IHDR", stderr)

            too_narrow = base / "narrow.png"
            too_narrow.write_bytes(_make_fake_png(639, 1049))
            code, _, stderr = _run_main(["--check", str(too_narrow)])
            self.assertNotEqual(0, code)
            self.assertIn("width", stderr)

            too_wide = base / "wide.png"
            too_wide.write_bytes(_make_fake_png(5001, 1049))
            code, _, stderr = _run_main(["--check", str(too_wide)])
            self.assertNotEqual(0, code)
            self.assertIn("width", stderr)

            too_short = base / "short.png"
            too_short.write_bytes(_make_fake_png(1220, 359))
            code, _, stderr = _run_main(["--check", str(too_short)])
            self.assertNotEqual(0, code)
            self.assertIn("height", stderr)

            too_tall = base / "tall.png"
            too_tall.write_bytes(_make_fake_png(1220, 5001))
            code, _, stderr = _run_main(["--check", str(too_tall)])
            self.assertNotEqual(0, code)
            self.assertIn("height", stderr)

            bad_crc = base / "bad-crc.png"
            bad_crc.write_bytes(_make_fake_png(1220, 1049, corrupt_ihdr_crc=True))
            code, _, stderr = _run_main(["--check", str(bad_crc)])
            self.assertNotEqual(0, code)
            self.assertIn("CRC32", stderr)

            no_idat = base / "no-idat.png"
            no_idat.write_bytes(_make_fake_png(1220, 1049, include_idat=False))
            code, _, stderr = _run_main(["--check", str(no_idat)])
            self.assertNotEqual(0, code)
            self.assertIn("IDAT", stderr)

            no_iend = base / "no-iend.png"
            no_iend.write_bytes(_make_fake_png(1220, 1049, include_iend=False))
            code, _, stderr = _run_main(["--check", str(no_iend)])
            self.assertNotEqual(0, code)
            self.assertIn("IEND", stderr)

            trailing = base / "trailing.png"
            trailing.write_bytes(_make_fake_png(1220, 1049, trailing_bytes=b"junk"))
            code, _, stderr = _run_main(["--check", str(trailing)])
            self.assertNotEqual(0, code)
            self.assertIn("trailing", stderr)

            valid = base / "valid.png"
            valid.write_bytes(_make_fake_png(1220, 1049))
            code, stdout, stderr = _run_main(["--check", str(valid)])
            self.assertEqual(0, code, stderr)
            self.assertIn("1220x1049", stdout)

    def test_offline_url_guard_allows_only_local_schemes(self):
        for allowed in (
            "file:///tmp/demo/index.html",
            "FILE:///C:/temp/demo/index.html",
            "data:image/png;base64,AAAA",
            "blob:null/1234",
            "about:blank",
        ):
            with self.subTest(allowed=allowed):
                self.assertTrue(preview._is_offline_allowed_url(allowed))
        for blocked in (
            "http://example.com",
            "https://example.com/font.woff2",
            "HTTPS://api.github.com",
            "ws://localhost:9222",
            "wss://example.com/socket",
            "//cdn.example.com/app.js",
            "",
        ):
            with self.subTest(blocked=blocked):
                self.assertFalse(preview._is_offline_allowed_url(blocked))

    def test_invalid_capture_does_not_overwrite_existing_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "existing.png"
            original = _make_fake_png(1220, 1049)
            target.write_bytes(original)

            fake_page = mock.MagicMock()
            fake_page.locator.return_value.count.return_value = 0
            fake_page.screenshot.return_value = _make_fake_png(1220, 1049, corrupt_ihdr_crc=True)
            fake_context = mock.MagicMock()
            fake_context.new_page.return_value = fake_page
            fake_browser = mock.MagicMock()
            fake_browser.new_context.return_value = fake_context
            fake_pw = mock.MagicMock()
            fake_pw.chromium.launch.return_value = fake_browser
            fake_cm = mock.MagicMock()
            fake_cm.__enter__.return_value = fake_pw
            fake_cm.__exit__.return_value = False

            with mock.patch.object(preview, "_load_sync_playwright", return_value=lambda: fake_cm):
                with self.assertRaisesRegex(ValueError, "CRC32"):
                    preview.capture_preview(target, peak=False)

            self.assertEqual(original, target.read_bytes())

    def test_cli_rejects_bad_dimensions_and_scales(self):
        for bad_argv in (
            ["--width", "639"],
            ["--width", "2501"],
            ["--height", "359"],
            ["--height", "2501"],
            ["--scale", "0"],
            ["--scale", "3"],
            ["--theme", "neon"],
            ["--lang", "fr"],
        ):
            with self.subTest(argv=bad_argv):
                code, _, stderr = _run_main(bad_argv)
                self.assertEqual(2, code, stderr)

    def test_check_is_mutually_exclusive_with_capture_flags(self):
        for flag in (
            ["--output", "out.png"],
            ["--theme", "dark"],
            ["--lang", "en"],
            ["--peak"],
            ["--no-peak"],
            ["--width", "1220"],
            ["--height", "1049"],
            ["--scale", "2"],
        ):
            with self.subTest(flag=flag):
                code, _, stderr = _run_main(["--check", str(TRACKED_PREVIEW), *flag])
                self.assertEqual(2, code, stderr)
                self.assertIn("cannot be combined", stderr)

    def test_output_validation_rejects_directory_and_null_byte(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, _, stderr = _run_main(["--output", tmp])
            self.assertEqual(2, code, stderr)
            self.assertIn("directory", stderr)

            code, _, stderr = _run_main(["--output", "bad\x00out.png"])
            self.assertEqual(2, code, stderr)
            self.assertIn("null bytes", stderr)

    def test_missing_playwright_exits_2_with_install_instructions(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "preview.png"
            with mock.patch.object(
                preview,
                "_load_sync_playwright",
                side_effect=preview.PlaywrightUnavailableError(preview.PLAYWRIGHT_INSTALL_HINT),
            ):
                code, _, stderr = _run_main(["--output", str(out)])
            self.assertEqual(2, code)
            self.assertIn("playwright", stderr.lower())
            self.assertIn("chromium", stderr.lower())
            self.assertFalse(out.exists())

    def test_github_profile_workflow_template_is_safe_and_complete(self):
        self.assertTrue(WORKFLOW_TEMPLATE.is_file(), "missing examples/github-profile-metrics.yml")
        text = WORKFLOW_TEMPLATE.read_text(encoding="utf-8")

        self.assertRegex(text, r"(?m)^permissions:\s*\n\s+contents:\s*read\s*$")
        self.assertNotIn("write-all", text)
        self.assertNotIn("contents: write", text)
        self.assertNotIn("pull_request_target", text)
        self.assertIn("persist-credentials: false", text)

        self.assertNotIn("/Users/", text)
        self.assertNotIn("/home/", text)
        self.assertNotIn("C:\\Users\\", text)
        self.assertNotRegex(text, r"(?i)\b(curl|wget)\b[^\n]*\|\s*(sh|bash)")
        self.assertNotRegex(text, r"(?m)^\s*eval\s+")
        self.assertNotIn("github.event.", text)

        self.assertIn("ai-cli-tokens", text)
        self.assertNotIn("tokens-cli", text)
        self.assertIn("ai-cli-tokens>=0.6.0,<1.0.0", text)
        self.assertIn("ai-cli-tokens==0.6.0", text)
        self.assertIn("tokens heatmap --weeks 20 --theme auto", text)
        self.assertIn("tokens badge", text)
        self.assertIn("tokens budget check", text)
        self.assertIn("--format github-summary", text)
        self.assertIn("--demo", text)
        self.assertRegex(text, r"(?i)stay\s+local|local\s+logs")
        self.assertRegex(text, r"(?i)do not upload raw logs")


@unittest.skipUnless(
    _playwright_chromium_available(),
    "Playwright Chromium is unavailable (set PLAYWRIGHT_BROWSERS_PATH or install chromium)",
)
class CaptureReadmePreviewPlaywrightTests(unittest.TestCase):
    def test_capture_and_check_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "nested" / "readme-preview.png"
            capture = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPT_PATH),
                    "--output",
                    str(output),
                    "--theme",
                    "dark",
                    "--lang",
                    "en",
                    "--peak",
                ],
                cwd=ROOT,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
                timeout=90,
            )
            self.assertEqual(0, capture.returncode, capture.stderr)
            self.assertTrue(output.is_file())

            check = subprocess.run(
                [sys.executable, str(SCRIPT_PATH), "--check", str(output)],
                cwd=ROOT,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
                timeout=30,
            )
            self.assertEqual(0, check.returncode, check.stderr)
            self.assertIn("OK:", check.stdout)
            self.assertIn("2440x2098", check.stdout)


if __name__ == "__main__":
    unittest.main()
