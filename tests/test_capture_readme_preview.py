from tests import _hermetic  # noqa: F401
import ast
import contextlib
import io
import os
import re
import shlex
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
BUDGET_GATE_TEMPLATE = ROOT / "examples" / "budget-gate-ci.yml"
WEEKLY_REPORT_TEMPLATE = ROOT / "examples" / "weekly-cost-report.yml"
STEP_SUMMARY_TEMPLATE = ROOT / "examples" / "budget-step-summary-ci.yml"
COLD_SCAN_TEMPLATE = ROOT / "examples" / "cold-scan-benchmark-ci.yml"
ALL_WORKFLOW_TEMPLATES = (
    WORKFLOW_TEMPLATE,
    BUDGET_GATE_TEMPLATE,
    WEEKLY_REPORT_TEMPLATE,
)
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

    def test_social_preview_html_en_and_zh_are_offline_and_clean(self):
        for lang, expected_phrases in (
            (
                "en",
                (
                    "tokens",
                    "Local-first AI Coding",
                    "Token &amp; Cost Intelligence",
                    "8 Local Sources",
                    "100% Offline",
                    "Read-Only MCP",
                    "Zero Backend",
                    "pip install ai-cli-tokens",
                    "tokens serve",
                    "github.com/LingXi-fur/tokens",
                ),
            ),
            (
                "zh",
                (
                    "tokens",
                    "本地优先的 AI 编程",
                    "Token 与成本洞察",
                    "8 大本地来源",
                    "100% 离线",
                    "只读 MCP",
                    "零后端",
                    "pip install ai-cli-tokens",
                    "tokens serve",
                    "github.com/LingXi-fur/tokens",
                ),
            ),
        ):
            with self.subTest(lang=lang):
                doc = preview.build_social_preview_html(lang=lang)
                for phrase in expected_phrases:
                    self.assertIn(phrase, doc)
                # Zero external network URLs or protocol-relative references.
                for forbidden in ("http://", "https://", "ws://", "wss://", 'src="//', 'href="//'):
                    self.assertNotIn(forbidden, doc.lower())
                # Zero personal filesystem paths.
                self.assertNotIn("/Users/", doc)
                self.assertNotIn("/home/", doc)
                self.assertNotIn("C:\\Users\\", doc)

        with self.assertRaisesRegex(ValueError, "unsupported social preview language"):
            preview.build_social_preview_html(lang="fr")

    def test_social_preview_capture_validates_png_before_overwrite_and_uses_retina_viewport(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "social.png"
            original = _make_fake_png(1280, 640)
            target.write_bytes(original)

            fake_page = mock.MagicMock()
            fake_page.screenshot.return_value = _make_fake_png(2560, 1280, corrupt_ihdr_crc=True)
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
                    preview.capture_social_preview(target, lang="en")

            fake_browser.new_context.assert_called_once_with(
                viewport={"width": 1280, "height": 640},
                device_scale_factor=2,
                color_scheme="dark",
                reduced_motion="no-preference",
            )
            fake_page.route.assert_called_once()
            self.assertEqual(original, target.read_bytes())

    def test_social_preview_cli_flag_combinations_and_missing_playwright(self):
        code, _, stderr = _run_main(["--check", str(TRACKED_PREVIEW), "--social-preview"])
        self.assertEqual(2, code, stderr)
        self.assertIn("cannot be combined", stderr)

        for conflicting in (["--peak"], ["--no-peak"]):
            with self.subTest(conflicting=conflicting):
                code, _, stderr = _run_main(["--social-preview", *conflicting])
                self.assertEqual(2, code, stderr)
                self.assertIn("cannot be combined", stderr)

        code, _, stderr = _run_main(["--social-preview", "--theme", "light"])
        self.assertEqual(2, code, stderr)
        self.assertIn("dark", stderr.lower())

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "social-preview.png"
            with mock.patch.object(
                preview,
                "_load_sync_playwright",
                side_effect=preview.PlaywrightUnavailableError(preview.PLAYWRIGHT_INSTALL_HINT),
            ):
                code, _, stderr = _run_main(["--social-preview", "--output", str(out)])
            self.assertEqual(2, code)
            self.assertIn("playwright", stderr.lower())
            self.assertFalse(out.exists())

    def _assert_workflow_security_baseline(self, path: Path) -> str:
        self.assertTrue(path.is_file(), f"missing {path}")
        text = path.read_text(encoding="utf-8")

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
        self.assertIn("--demo", text)
        self.assertRegex(text, r"(?i)stay\s+local|local\s+logs")
        self.assertRegex(text, r"(?i)do not upload raw logs")

        # Guard against nonexistent CLI flags drifting into workflow templates.
        for fake_flag in ("--format markdown", "--by tool", "--metric cost", " --svg"):
            self.assertNotIn(fake_flag, text)
        return text

    def test_all_workflow_templates_are_safe_and_complete(self):
        for template_path in ALL_WORKFLOW_TEMPLATES:
            with self.subTest(template=template_path.name):
                self._assert_workflow_security_baseline(template_path)

        profile_text = WORKFLOW_TEMPLATE.read_text(encoding="utf-8")
        self.assertIn("tokens heatmap --weeks 20 --theme auto", profile_text)
        self.assertIn("tokens badge", profile_text)
        self.assertIn("tokens budget check", profile_text)
        self.assertIn("--format github-summary", profile_text)

        budget_text = BUDGET_GATE_TEMPLATE.read_text(encoding="utf-8")
        self.assertIn("tokens budget check", budget_text)
        self.assertIn("--monthly 150", budget_text)
        self.assertIn("--source claude", budget_text)
        self.assertIn("--format github-summary", budget_text)
        self.assertIn("GITHUB_STEP_SUMMARY", budget_text)
        self.assertIn("10)", budget_text)
        self.assertIn("11)", budget_text)

        weekly_text = WEEKLY_REPORT_TEMPLATE.read_text(encoding="utf-8")
        self.assertIn("tokens compare", weekly_text)
        self.assertIn("--format md", weekly_text)
        self.assertIn("tokens heatmap", weekly_text)
        self.assertIn("--theme glass", weekly_text)
        self.assertIn("GITHUB_STEP_SUMMARY", weekly_text)
        self.assertIn("actions/upload-artifact@v4", weekly_text)

    def _assert_minimal_workflow(self, path: Path) -> str:
        self.assertTrue(path.is_file(), f"missing {path}")
        text = path.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("# "), "workflow must open with an explanatory comment")
        self.assertNotIn("\t", text)
        self.assertRegex(text, r"(?m)^name:\s*\S")
        self.assertRegex(text, r"(?m)^on:\s*$")
        self.assertRegex(text, r"(?m)^jobs:\s*$")
        self.assertRegex(text, r"(?m)^permissions:\n  contents: read\n")
        self.assertEqual(1, len(re.findall(r"(?m)^permissions:", text)))
        self.assertNotRegex(text, r"(?m)^\s+permissions:")
        self.assertNotIn("write-all", text)
        self.assertNotRegex(text, r"(?m)^\s+[\w-]+:\s*write\s*$")
        self.assertNotIn("secrets.", text)
        self.assertNotIn("pull_request_target", text)
        self.assertNotIn("github.event.", text)
        self.assertIn("uses: actions/checkout@v4", text)
        self.assertIn("uses: actions/setup-python@v5", text)
        self.assertIn("persist-credentials: false", text)
        for uses in re.findall(r"(?m)^\s*(?:-\s+)?uses:\s*(\S+)", text):
            self.assertRegex(uses, r"^actions/[\w-]+@v\d+$")
        self.assertNotIn("/Users/", text)
        self.assertNotIn("/home/", text)
        return text

    @staticmethod
    def _workflow_command_argv(text: str, marker: str) -> list:
        joined = re.sub(r"\\\n\s*", " ", text)
        match = re.search(r"(?m)^\s*(" + re.escape(marker) + r"[^\n]*)$", joined)
        assert match, f"command not found: {marker}"
        command = re.split(r"\s>>?\s", match.group(1))[0]
        return shlex.split(command)

    def test_budget_step_summary_workflow_matches_cli(self):
        text = self._assert_minimal_workflow(STEP_SUMMARY_TEMPLATE)
        self.assertIn("pip install", text)
        self.assertIn("ai-cli-tokens", text)
        self.assertIn("set +e", text)
        self.assertIn('>> "$GITHUB_STEP_SUMMARY"', text)
        for code in ("0)", "10)", "11)", "2)"):
            self.assertRegex(text, r"(?m)^\s+" + re.escape(code) + r"\s*$")
        self.assertRegex(text, r"::warning::[^\n]*exit 10")
        self.assertRegex(text, r"(?s)11\)\s.*?::error::[^\n]*\n\s+exit 11")
        self.assertNotRegex(text, r"(?m)^\s+exit\s+10\s*$")  # 10 only warns

        argv = self._workflow_command_argv(text, "tokens budget check")
        self.assertEqual(["tokens", "budget", "check"], argv[:3])
        self.assertEqual("markdown", argv[argv.index("--format") + 1])
        self.assertIn("--demo", argv)

        # Run the exact documented arguments against the real CLI so docs cannot drift.
        env = dict(os.environ)
        env["PYTHONPATH"] = str(ROOT / "src")
        env["PYTHONIOENCODING"] = "utf-8"
        proc = subprocess.run(
            [sys.executable, "-m", "tokens_cli", *argv[1:]],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            timeout=60,
        )
        self.assertIn(proc.returncode, (0, 10, 11), proc.stderr)
        self.assertTrue(proc.stdout.strip(), proc.stderr)

    def test_cold_scan_benchmark_workflow_matches_script(self):
        text = self._assert_minimal_workflow(COLD_SCAN_TEMPLATE)
        self.assertIn("actions/upload-artifact@v4", text)
        self.assertRegex(text, r"(?m)^\s+path:\s*cold-scan-benchmark\.json\s*$")
        self.assertIn("> cold-scan-benchmark.json", text)
        self.assertNotRegex(text, r"(?i)\.(claude|codex|gemini|local/share/opencode)\b")

        argv = self._workflow_command_argv(text, "python scripts/bench_cold_scan.py")
        self.assertEqual(["python", "scripts/bench_cold_scan.py"], argv[:2])
        bench_args = argv[2:]
        for flag in ("--all-sources", "--json", "--small-files", "--small-lines",
                     "--big-mb", "--budget-cold-ms", "--budget-warm-ms"):
            self.assertIn(flag, bench_args)
        self.assertNotIn("--sources", bench_args)
        self.assertEqual("20", bench_args[bench_args.index("--small-files") + 1])
        self.assertEqual("50", bench_args[bench_args.index("--small-lines") + 1])
        self.assertEqual("", bench_args[bench_args.index("--big-mb") + 1])

        import bench_cold_scan as bench  # noqa: E402

        parsed = bench._build_parser().parse_args(bench_args)
        self.assertTrue(parsed.all_sources)
        self.assertTrue(parsed.json)
        self.assertEqual(20, parsed.small_files)
        self.assertEqual(50, parsed.small_lines)
        self.assertEqual([], bench._parse_big_mb(list(parsed.big_mb)))
        self.assertGreater(bench._parse_budget(parsed.budget_cold_ms, "--budget-cold-ms"), 0)
        self.assertGreater(bench._parse_budget(parsed.budget_warm_ms, "--budget-warm-ms"), 0)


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

    def test_social_preview_capture_and_check_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            for lang, scale, expected_dims in (
                ("en", 2, "2560x1280"),
                ("zh", 1, "1280x640"),
            ):
                with self.subTest(lang=lang, scale=scale):
                    output = Path(tmp) / f"social-{lang}-{scale}x.png"
                    capture = subprocess.run(
                        [
                            sys.executable,
                            str(SCRIPT_PATH),
                            "--social-preview",
                            "--lang",
                            lang,
                            "--scale",
                            str(scale),
                            "--output",
                            str(output),
                        ],
                        cwd=ROOT,
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        check=False,
                        timeout=60,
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
                    self.assertIn(expected_dims, check.stdout)


class BenchColdScanMarkdownTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import bench_cold_scan as bench  # noqa: E402

        cls.bench = bench
        cls.script_path = SCRIPTS / "bench_cold_scan.py"

    def _run_bench(self, argv):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            try:
                code = self.bench.main(argv)
            except SystemExit as exc:
                code = exc.code if isinstance(exc.code, int) else 2
        return code, stdout.getvalue(), stderr.getvalue()

    def test_script_is_python39_compatible_and_has_no_personal_paths(self):
        source = self.script_path.read_text(encoding="utf-8")
        ast.parse(source, filename=str(self.script_path), feature_version=(3, 9))
        self.assertIn("from __future__ import annotations", source)
        self.assertNotIn("/Users/", source)
        self.assertNotIn("/home/", source)
        self.assertNotIn("C:\\Users\\", source)
        self.assertNotIn("newline=", source)

    def test_markdown_table_structure_pure_ascii_and_no_path_leaks(self):
        code, stdout, stderr = self._run_bench([
            "--all-sources", "--small-files", "2", "--small-lines", "4",
            "--big-mb", "", "--markdown",
        ])
        self.assertEqual(0, code, stderr)
        # Must be strictly ASCII and encode cleanly as Windows cp1252.
        stdout.encode("ascii")
        stdout.encode("cp1252")
        self.assertNotIn("\u2013", stdout)
        self.assertNotIn("top functions", stdout)

        lines = [line for line in stdout.splitlines() if line.strip()]
        self.assertEqual(
            "| Source | Records | Median ms | Min-Max ms | Records/s |",
            lines[0],
        )
        self.assertEqual("| --- | ---: | ---: | ---: | ---: |", lines[1])
        for name in self.bench.SUPPORTED_SOURCES:
            self.assertTrue(
                any(line.startswith(f"| {name} | 8 | ") for line in lines),
                f"missing row for {name} in:\n{stdout}",
            )
        self.assertTrue(
            any(line.startswith("| Total | 56 | ") for line in lines),
            stdout,
        )
        self.assertTrue(any(line.startswith("- Peak RSS MB: ") for line in lines), stdout)
        self.assertTrue(
            any(line == "- Budget Status: PASS (no budget)" for line in lines),
            stdout,
        )
        for leak in (
            str(Path.home()),
            os.getcwd(),
            tempfile.gettempdir(),
            "tokens-cold-scan-",
        ):
            if leak:
                self.assertNotIn(leak, stdout)

    def test_markdown_subprocess_decodes_as_cp1252(self):
        env = dict(os.environ)
        env["PYTHONPATH"] = str(ROOT / "src")
        proc = subprocess.run(
            [
                sys.executable,
                str(self.script_path),
                "--all-sources",
                "--small-files", "1",
                "--small-lines", "2",
                "--big-mb", "",
                "--markdown",
            ],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=False,
            check=False,
            timeout=60,
        )
        self.assertEqual(0, proc.returncode, proc.stderr.decode("cp1252", errors="replace"))
        decoded = proc.stdout.decode("cp1252")
        decoded.encode("ascii")
        self.assertIn("| Source | Records | Median ms | Min-Max ms | Records/s |", decoded)
        self.assertIn("| Total | 14 | ", decoded)

    def test_markdown_keep_writes_sandbox_path_to_stderr_only(self):
        import shutil

        code, stdout, stderr = self._run_bench([
            "--sources", "claude", "--small-files", "1", "--small-lines", "1",
            "--big-mb", "", "--markdown", "--keep",
        ])
        try:
            self.assertEqual(0, code, stderr)
            self.assertNotIn("tokens-cold-scan-", stdout)
            self.assertNotIn(tempfile.gettempdir(), stdout)
            self.assertIn("kept synthetic sandbox:", stderr)
        finally:
            for line in stderr.splitlines():
                if line.startswith("kept synthetic sandbox: "):
                    shutil.rmtree(line.split(": ", 1)[1].strip(), ignore_errors=True)

    def test_json_and_markdown_are_mutually_exclusive_and_once_only(self):
        for argv in (
            ["--json", "--markdown"],
            ["--markdown", "--json"],
            ["--markdown", "--markdown"],
        ):
            with self.subTest(argv=argv):
                code, _, stderr = self._run_bench(argv)
                self.assertEqual(2, code)
                self.assertTrue(stderr.strip())

    def test_budget_rss_mb_validation_and_duplicate_rejection(self):
        for bad in (
            ["--budget-rss-mb", "-1"],
            ["--budget-rss-mb", "-0"],
            ["--budget-rss-mb", "-0.0"],
            ["--budget-rss-mb=-0e2"],
            ["--budget-rss-mb", "nan"],
            ["--budget-rss-mb", "inf"],
            ["--budget-rss-mb", "-inf"],
            ["--budget-rss-mb", "abc"],
            ["--budget-rss-mb", "10", "--budget-rss-mb", "20"],
        ):
            with self.subTest(argv=bad):
                code, _, stderr = self._run_bench(bad)
                self.assertEqual(2, code)
                self.assertTrue(stderr.strip())

    def test_budget_rss_mb_pass_and_exceeded_still_prints_markdown(self):
        with mock.patch.object(self.bench, "_peak_mb", return_value=24.5):
            code, stdout, stderr = self._run_bench([
                "--sources", "claude", "--small-files", "1", "--small-lines", "2",
                "--big-mb", "", "--budget-rss-mb", "100", "--markdown",
            ])
            self.assertEqual(0, code, stderr)
            self.assertIn("- Peak RSS MB: 24.5 MB", stdout)
            self.assertIn("- Budget Status: PASS", stdout)
            self.assertNotIn("no budget", stdout)

            code, stdout, stderr = self._run_bench([
                "--sources", "claude", "--small-files", "1", "--small-lines", "2",
                "--big-mb", "", "--budget-rss-mb", "10", "--markdown",
            ])
            self.assertEqual(1, code)
            stdout.encode("cp1252")
            self.assertIn("| Source | Records | Median ms | Min-Max ms | Records/s |", stdout)
            self.assertIn("| claude | 2 | ", stdout)
            self.assertIn("| Total | 2 | ", stdout)
            self.assertIn("- Peak RSS MB: 24.5 MB", stdout)
            self.assertIn("- Budget Status: FAIL (peak_rss_mb)", stdout)
            self.assertIn("budget exceeded: peak_rss_mb=24.500MB > 10.000MB", stderr)

            import json

            code, stdout, stderr = self._run_bench([
                "--sources", "claude", "--small-files", "1", "--small-lines", "2",
                "--big-mb", "", "--budget-rss-mb", "10", "--json",
            ])
            self.assertEqual(1, code)
            payload = json.loads(stdout)
            self.assertEqual(10.0, payload["budget"]["rss_mb"])
            self.assertFalse(payload["budget"]["passed"])
            self.assertEqual("peak_rss_mb", payload["budget"]["violations"][0]["metric"])
            self.assertEqual(24.5, payload["budget"]["violations"][0]["actual_mb"])
            self.assertEqual(10.0, payload["budget"]["violations"][0]["budget_mb"])

    def test_windows_peak_rss_none_renders_na_and_skips_rss_budget(self):
        import json

        with mock.patch.object(self.bench, "resource", None):
            code, stdout, stderr = self._run_bench([
                "--sources", "claude,codex", "--small-files", "1", "--small-lines", "2",
                "--big-mb", "", "--budget-rss-mb", "0", "--markdown",
            ])
            self.assertEqual(0, code, stderr)
            stdout.encode("cp1252")
            self.assertIn("- Peak RSS MB: n/a", stdout)
            self.assertIn("- Budget Status: PASS", stdout)
            self.assertNotIn("FAIL", stdout)

            code, stdout, stderr = self._run_bench([
                "--sources", "claude", "--small-files", "1", "--small-lines", "2",
                "--big-mb", "", "--budget-rss-mb", "0", "--json",
            ])
            self.assertEqual(0, code, stderr)
            payload = json.loads(stdout)
            self.assertIsNone(payload["peak_rss_mb"])
            self.assertEqual(0.0, payload["budget"]["rss_mb"])
            self.assertTrue(payload["budget"]["passed"])
            self.assertEqual([], payload["budget"]["violations"])

    def test_peak_mb_rejects_bool_and_records_per_sec_guards_zero(self):
        fake_res = mock.MagicMock()
        fake_res.getrusage.return_value = type("U", (), {"ru_maxrss": True})()
        with mock.patch.object(self.bench, "resource", fake_res):
            self.assertIsNone(self.bench._peak_mb())
        self.assertEqual(0.0, self.bench._records_per_sec(0, 1.0))
        self.assertEqual(0.0, self.bench._records_per_sec(10, 0.0))
        self.assertEqual(0.0, self.bench._records_per_sec(10, float("nan")))
        self.assertEqual(0.0, self.bench._records_per_sec(10, -1.0))
        self.assertEqual(20.0, self.bench._records_per_sec(10, 0.5))


class BenchColdScanCcrTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import bench_cold_scan as bench  # noqa: E402

        cls.bench = bench
        cls.script_path = SCRIPTS / "bench_cold_scan.py"

    def _run_bench(self, argv):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            try:
                code = self.bench.main(argv)
            except SystemExit as exc:
                code = exc.code if isinstance(exc.code, int) else 2
        return code, stdout.getvalue(), stderr.getvalue()

    def test_ccr_json_skips_anthropic_noise_counts_wal_inc_and_leaks_no_paths(self):
        import json

        before_env = dict(os.environ)
        code, stdout, stderr = self._run_bench([
            "--sources", "ccr", "--small-files", "2", "--small-lines", "20",
            "--big-mb", "", "--json",
        ])
        self.assertEqual(0, code, stderr)
        payload = json.loads(stdout)
        strict = json.dumps(payload, allow_nan=False)
        self.assertEqual(["ccr"], payload["sources"])
        self.assertEqual(40, payload["records"])
        self.assertEqual(41, payload["incremental_records"])
        self.assertEqual(40 * 360, payload["tokens"])
        self.assertEqual(41 * 360, payload["incremental_tokens"])
        self.assertTrue(payload["budget"]["passed"])
        self.assertEqual([], payload["budget"]["violations"])
        ccr_row = payload["per_source"]["ccr"]
        self.assertEqual(40, ccr_row["records"])
        self.assertEqual(41, ccr_row["incremental_records"])
        self.assertGreaterEqual(ccr_row["cold_ms"], 0.0)
        self.assertGreaterEqual(ccr_row["warm_ms"], 0.0)
        self.assertGreaterEqual(ccr_row["incremental_ms"], 0.0)
        for leak in (
            str(Path.home()),
            os.getcwd(),
            tempfile.gettempdir(),
            "tokens-cold-scan-",
        ):
            if leak:
                self.assertNotIn(leak, strict)
        self.assertEqual(before_env, dict(os.environ))

    def test_ccr_combines_with_claude_and_handles_zero_rows(self):
        import json

        code, stdout, stderr = self._run_bench([
            "--sources", "claude,ccr", "--small-files", "1", "--small-lines", "4",
            "--big-mb", "", "--json",
        ])
        self.assertEqual(0, code, stderr)
        payload = json.loads(stdout)
        self.assertEqual(["claude", "ccr"], payload["sources"])
        self.assertEqual(8, payload["records"])
        self.assertEqual(10, payload["incremental_records"])
        self.assertEqual(4, payload["per_source"]["claude"]["records"])
        self.assertEqual(5, payload["per_source"]["claude"]["incremental_records"])
        self.assertEqual(4, payload["per_source"]["ccr"]["records"])
        self.assertEqual(5, payload["per_source"]["ccr"]["incremental_records"])

        code_zero, out_zero, err_zero = self._run_bench([
            "--sources", "ccr", "--small-files", "0", "--small-lines", "0",
            "--big-mb", "", "--json",
        ])
        self.assertEqual(0, code_zero, err_zero)
        zero_payload = json.loads(out_zero)
        self.assertEqual(0, zero_payload["records"])
        self.assertEqual(1, zero_payload["incremental_records"])

    def test_ccr_schema_uses_path_index_canonical_model_and_live_wal(self):
        import sqlite3
        from tokens_cli import ccr_usage

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "ccr"
            self.bench._generate_ccr(root, 1, 5)
            db_path = root / "usage.sqlite"
            con = sqlite3.connect(str(db_path))
            try:
                total_rows = con.execute("SELECT COUNT(*) FROM usage_events").fetchone()[0]
                noise_rows = con.execute(
                    "SELECT COUNT(*) FROM usage_events WHERE path = '/v1/messages'"
                ).fetchone()[0]
                sql, params = ccr_usage._build_query(
                    {row[1] for row in con.execute("PRAGMA table_info(usage_events)").fetchall()},
                    include_anthropic=False,
                    path_nullable=False,
                )
                plan = "\n".join(
                    str(row[-1]) for row in con.execute(f"EXPLAIN QUERY PLAN {sql}", params).fetchall()
                )
            finally:
                con.close()
            self.assertEqual(50, total_rows)
            self.assertEqual(45, noise_rows)
            self.assertIn("USING INDEX usage_events_path_idx", plan)

            records, partial = ccr_usage.parse_state(str(db_path))
            self.assertEqual(0, partial)
            self.assertEqual(5, len(records))
            self.assertTrue(all(rec["model"] == "glm-5.4" for rec in records))

            wal_anchor = sqlite3.connect(
                ccr_usage._ro_uri(str(db_path), immutable=False), uri=True, timeout=2
            )
            try:
                wal_anchor.execute("BEGIN")
                wal_anchor.execute("SELECT COUNT(*) FROM usage_events").fetchone()
                self.bench._append_incremental("ccr", root)
                self.assertNotEqual("nowal", ccr_usage.wal_signature(str(db_path)))
                inc_records, inc_partial = ccr_usage.parse_state(str(db_path))
                self.assertEqual(0, inc_partial)
                self.assertEqual(6, len(inc_records))
            finally:
                wal_anchor.close()

    def test_ccr_markdown_is_cp1252_safe_and_leak_free(self):
        code, stdout, stderr = self._run_bench([
            "--sources", "ccr", "--small-files", "2", "--small-lines", "20",
            "--big-mb", "", "--markdown",
        ])
        self.assertEqual(0, code, stderr)
        stdout.encode("ascii")
        stdout.encode("cp1252")
        self.assertIn("| Source | Records | Median ms | Min-Max ms | Records/s |", stdout)
        self.assertIn("| ccr | 40 | ", stdout)
        self.assertIn("| Total | 40 | ", stdout)
        self.assertIn("- Budget Status: PASS (no budget)", stdout)
        for leak in (
            str(Path.home()),
            os.getcwd(),
            tempfile.gettempdir(),
            "tokens-cold-scan-",
        ):
            if leak:
                self.assertNotIn(leak, stdout)

    def test_ccr_budget_gates_and_inc_ms_validation(self):
        import json

        code, stdout, stderr = self._run_bench([
            "--sources", "ccr", "--small-files", "2", "--small-lines", "20",
            "--big-mb", "", "--budget-cold-ms", "0.0001", "--json",
        ])
        self.assertEqual(1, code)
        payload = json.loads(stdout)
        self.assertFalse(payload["budget"]["passed"])
        self.assertEqual("cold_ms", payload["budget"]["violations"][0]["metric"])
        self.assertIn("budget exceeded: cold_ms", stderr)

        code_inc, out_inc, err_inc = self._run_bench([
            "--sources", "ccr", "--small-files", "2", "--small-lines", "20",
            "--big-mb", "", "--budget-inc-ms", "0.0001", "--json",
        ])
        self.assertEqual(1, code_inc)
        inc_payload = json.loads(out_inc)
        self.assertFalse(inc_payload["budget"]["passed"])
        self.assertEqual("incremental_ms", inc_payload["budget"]["violations"][0]["metric"])
        self.assertEqual(0.0001, inc_payload["budget"]["inc_ms"])
        self.assertIn("budget exceeded: incremental_ms", err_inc)

        code_md, out_md, err_md = self._run_bench([
            "--sources", "ccr", "--small-files", "1", "--small-lines", "2",
            "--big-mb", "", "--budget-inc-ms", "100000", "--markdown",
        ])
        self.assertEqual(0, code_md, err_md)
        out_md.encode("cp1252")
        self.assertIn("- Budget Status: PASS", out_md)
        self.assertNotIn("no budget", out_md)

        for bad in (
            ["--budget-inc-ms", "-1"],
            ["--budget-inc-ms", "-0.0"],
            ["--budget-inc-ms", "nan"],
            ["--budget-inc-ms", "10", "--budget-inc-ms", "20"],
        ):
            with self.subTest(argv=bad):
                bad_code, _, bad_err = self._run_bench(bad)
                self.assertEqual(2, bad_code)
                self.assertTrue(bad_err.strip())


if __name__ == "__main__":
    unittest.main()
