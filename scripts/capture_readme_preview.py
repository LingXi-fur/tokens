#!/usr/bin/env python3
"""Capture reproducible offline README preview screenshots of the synthetic Dashboard.

Examples:
    python3 scripts/capture_readme_preview.py
    python3 scripts/capture_readme_preview.py --theme light --output /tmp/preview-light.png
    python3 scripts/capture_readme_preview.py --lang zh --no-peak --output /tmp/preview-zh.png
    python3 scripts/capture_readme_preview.py --check docs/assets/readme-preview.png
"""
from __future__ import annotations

import argparse
import os
import struct
import sys
import tempfile
import zlib
from pathlib import Path
from typing import Callable, Optional, Sequence, Tuple

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
SRC = ROOT / "src"

DEFAULT_OUTPUT = Path("docs/assets/readme-preview.png")
DEFAULT_THEME = "dark"
DEFAULT_LANG = "en"
DEFAULT_WIDTH = 1220
DEFAULT_HEIGHT = 1049
DEFAULT_SCALE = 2

MIN_VIEWPORT_WIDTH = 640
MAX_VIEWPORT_WIDTH = 2500
MIN_VIEWPORT_HEIGHT = 360
MAX_VIEWPORT_HEIGHT = 2500
VALID_SCALES = (1, 2)

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
IHDR_CHUNK_TYPE = b"IHDR"
IHDR_CHUNK_LENGTH = 13
MIN_PNG_HEADER_BYTES = 33
MIN_PNG_WIDTH = 640
MAX_PNG_WIDTH = 5000
MIN_PNG_HEIGHT = 360
MAX_PNG_HEIGHT = 5000
MIN_PNG_BYTES = 10_000

PLAYWRIGHT_INSTALL_HINT = (
    "Playwright Chromium is required for capture mode. Install it with:\n"
    "  python3 -m pip install playwright\n"
    "  python3 -m playwright install chromium\n"
    "Note: --check works with the Python standard library only."
)


class PlaywrightUnavailableError(RuntimeError):
    """Raised when Playwright or its Chromium binary cannot be loaded."""


def _validate_path_string(raw: str | Path, label: str) -> str:
    text = os.fspath(raw)
    if not isinstance(text, str):
        text = text.decode("utf-8", errors="surrogateescape")
    if "\x00" in text:
        raise ValueError(f"{label} must not contain null bytes")
    if not text.strip():
        raise ValueError(f"{label} must not be empty")
    return text


def validate_output_path(raw: str | Path) -> Path:
    """Validate a destination PNG path before writing."""
    text = _validate_path_string(raw, "output path")
    target = Path(text).expanduser()
    if target.exists() and target.is_dir():
        raise ValueError(f"output path is a directory: {target}")
    if target.parent.exists() and not target.parent.is_dir():
        raise ValueError(f"output parent is not a directory: {target.parent}")
    return target


def validate_png_bytes(data: bytes, label: str = "<bytes>") -> Tuple[int, int, int]:
    """Validate raw PNG bytes using only the Python standard library.

    Verifies PNG signature, ``IHDR`` dimensions and CRC32, chunk framing and
    CRC32 checksums, presence of at least one ``IDAT`` chunk, and a clean
    zero-length ``IEND`` terminator with no trailing garbage.

    Returns ``(width, height, byte_size)`` on success; raises ``ValueError`` on failure.
    """
    size = len(data)
    if size <= MIN_PNG_BYTES:
        raise ValueError(
            f"PNG file is too small ({size} bytes; expected > {MIN_PNG_BYTES}): {label}"
        )
    if size < MIN_PNG_HEADER_BYTES or data[:8] != PNG_SIGNATURE:
        raise ValueError(f"invalid PNG signature: {label}")

    offset = 8
    width = 0
    height = 0
    seen_ihdr = False
    seen_idat = False
    seen_iend = False

    while offset < size:
        if offset + 12 > size:
            raise ValueError(f"truncated PNG chunk header at offset {offset}: {label}")
        chunk_len = struct.unpack(">I", data[offset : offset + 4])[0]
        chunk_type = data[offset + 4 : offset + 8]
        data_start = offset + 8
        data_end = data_start + chunk_len
        crc_end = data_end + 4
        if crc_end > size:
            raise ValueError(
                f"truncated PNG chunk {chunk_type!r} (expected {chunk_len} bytes): {label}"
            )
        chunk_payload = data[data_start:data_end]
        stored_crc = struct.unpack(">I", data[data_end:crc_end])[0]
        computed_crc = zlib.crc32(chunk_type + chunk_payload) & 0xFFFFFFFF

        if not seen_ihdr:
            if chunk_type != IHDR_CHUNK_TYPE or chunk_len != IHDR_CHUNK_LENGTH:
                raise ValueError(
                    f"invalid PNG IHDR chunk (type={chunk_type!r}, length={chunk_len}): {label}"
                )
            if computed_crc != stored_crc:
                raise ValueError(
                    f"invalid PNG IHDR CRC32 (got 0x{stored_crc:08x}, expected 0x{computed_crc:08x}): {label}"
                )
            width, height = struct.unpack(">II", chunk_payload[:8])
            if not (MIN_PNG_WIDTH <= width <= MAX_PNG_WIDTH):
                raise ValueError(
                    f"PNG width {width} out of allowed bounds [{MIN_PNG_WIDTH}, {MAX_PNG_WIDTH}]: {label}"
                )
            if not (MIN_PNG_HEIGHT <= height <= MAX_PNG_HEIGHT):
                raise ValueError(
                    f"PNG height {height} out of allowed bounds [{MIN_PNG_HEIGHT}, {MAX_PNG_HEIGHT}]: {label}"
                )
            seen_ihdr = True
        else:
            if computed_crc != stored_crc:
                raise ValueError(
                    f"invalid PNG CRC32 in {chunk_type!r} chunk "
                    f"(got 0x{stored_crc:08x}, expected 0x{computed_crc:08x}): {label}"
                )
            if chunk_type == b"IDAT":
                seen_idat = True
            elif chunk_type == b"IEND":
                if chunk_len != 0:
                    raise ValueError(f"invalid PNG IEND chunk length {chunk_len}: {label}")
                seen_iend = True
                offset = crc_end
                break

        offset = crc_end

    if not seen_ihdr:
        raise ValueError(f"missing PNG IHDR chunk: {label}")
    if not seen_idat:
        raise ValueError(f"missing PNG IDAT chunk: {label}")
    if not seen_iend:
        raise ValueError(f"missing PNG IEND chunk: {label}")
    if offset != size:
        raise ValueError(
            f"unexpected trailing data after PNG IEND ({size - offset} bytes): {label}"
        )
    return width, height, size


def validate_png(raw: str | Path) -> Tuple[int, int, int]:
    """Validate a PNG file using only the Python standard library.

    Returns ``(width, height, byte_size)`` on success; raises ``ValueError`` on failure.
    """
    text = _validate_path_string(raw, "PNG path")
    path = Path(text).expanduser()
    if not path.exists():
        raise ValueError(f"file does not exist: {path}")
    if path.is_dir():
        raise ValueError(f"path is a directory, not a PNG file: {path}")
    if not path.is_file():
        raise ValueError(f"path is not a regular file: {path}")

    return validate_png_bytes(path.read_bytes(), label=str(path))


def _atomic_write_bytes(path: Path, payload: bytes) -> Path:
    target = validate_output_path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{target.name}.",
        suffix=".tmp",
        dir=target.parent,
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
        os.chmod(tmp_path, 0o644)
        os.replace(tmp_path, target)
    finally:
        if tmp_path.exists():
            tmp_path.unlink()
    return target


def _bounded_int(name: str, minimum: int, maximum: int) -> Callable[[str], int]:
    def _parse(value: str) -> int:
        try:
            parsed = int(value)
        except ValueError as exc:
            raise argparse.ArgumentTypeError(f"{name} must be an integer") from exc
        if not (minimum <= parsed <= maximum):
            raise argparse.ArgumentTypeError(
                f"{name} must be between {minimum} and {maximum} (got {parsed})"
            )
        return parsed

    return _parse


def _load_sync_playwright():
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise PlaywrightUnavailableError(PLAYWRIGHT_INSTALL_HINT) from exc
    return sync_playwright


def _build_synthetic_demo_html(temp_dir: Path) -> Path:
    for entry in (str(SCRIPTS), str(SRC)):
        if entry not in sys.path:
            sys.path.insert(0, entry)
    from build_docs_demo import build_docs_demo

    return build_docs_demo(output="demo/index.html", docs_root=temp_dir)


def _is_offline_allowed_url(url: str) -> bool:
    return url.strip().lower().startswith(("file:", "data:", "blob:", "about:"))


def _wait_for_render(page, settle_ms: int) -> None:
    page.evaluate(
        """async () => {
            if (document.fonts && document.fonts.ready) {
                await document.fonts.ready;
            }
            await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
        }"""
    )
    if settle_ms > 0:
        page.wait_for_timeout(settle_ms)
        page.evaluate(
            "() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))"
        )


def capture_preview(
    output: str | Path = DEFAULT_OUTPUT,
    *,
    theme: str = DEFAULT_THEME,
    lang: str = DEFAULT_LANG,
    peak: bool = True,
    width: int = DEFAULT_WIDTH,
    height: int = DEFAULT_HEIGHT,
    scale: int = DEFAULT_SCALE,
) -> Tuple[Path, int, int, int]:
    """Build the synthetic demo dashboard offline and capture a PNG screenshot."""
    target = validate_output_path(output)
    sync_playwright = _load_sync_playwright()

    with tempfile.TemporaryDirectory(prefix="tokens-readme-preview-") as tmp:
        demo_html = _build_synthetic_demo_html(Path(tmp))
        url = f"{demo_html.resolve().as_uri()}?t={theme}&lang={lang}"

        with sync_playwright() as pw:
            try:
                browser = pw.chromium.launch(headless=True)
            except Exception as exc:
                raise PlaywrightUnavailableError(
                    f"Failed to launch Chromium: {exc}\n{PLAYWRIGHT_INSTALL_HINT}"
                ) from exc
            try:
                context = browser.new_context(
                    viewport={"width": width, "height": height},
                    device_scale_factor=scale,
                    color_scheme=theme,
                    reduced_motion="no-preference",
                )
                page = context.new_page()
                page.route(
                    "**/*",
                    lambda route: (
                        route.continue_()
                        if _is_offline_allowed_url(route.request.url)
                        else route.abort()
                    ),
                )
                page.goto(url, wait_until="domcontentloaded", timeout=30_000)
                page.locator(".bento-hero-card").wait_for(state="visible", timeout=15_000)
                _wait_for_render(page, settle_ms=250)

                if peak:
                    peak_button = page.locator("#day-peak")
                    if peak_button.count() > 0 and peak_button.first.is_visible():
                        peak_button.first.click()
                        page.wait_for_selector(
                            "#day-peak.is-reset", state="visible", timeout=5_000
                        )
                        _wait_for_render(page, settle_ms=350)

                png_bytes = page.screenshot(type="png", full_page=False)
                context.close()
            finally:
                browser.close()

    img_width, img_height, size = validate_png_bytes(png_bytes, label=str(target))
    _atomic_write_bytes(target, png_bytes)
    return target, img_width, img_height, size


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Capture a reproducible, strictly offline PNG preview of the synthetic "
            "tokens Dashboard, or validate an existing PNG with --check."
        ),
    )
    parser.add_argument(
        "--check",
        metavar="PATH",
        default=None,
        help="Validate an existing PNG file using stdlib only (no Playwright required).",
    )
    parser.add_argument(
        "--output",
        metavar="PATH",
        default=None,
        help=f"Output PNG path (default: {DEFAULT_OUTPUT.as_posix()}).",
    )
    parser.add_argument(
        "--theme",
        choices=("dark", "light"),
        default=None,
        help=f"Dashboard theme to capture (default: {DEFAULT_THEME}).",
    )
    parser.add_argument(
        "--lang",
        choices=("en", "zh"),
        default=None,
        help=f"Dashboard language to capture (default: {DEFAULT_LANG}).",
    )
    parser.add_argument(
        "--peak",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Click the Peak day button to pin the peak bar (default: --peak).",
    )
    parser.add_argument(
        "--width",
        type=_bounded_int("--width", MIN_VIEWPORT_WIDTH, MAX_VIEWPORT_WIDTH),
        default=None,
        help=f"Viewport width in CSS px ({MIN_VIEWPORT_WIDTH}..{MAX_VIEWPORT_WIDTH}, default: {DEFAULT_WIDTH}).",
    )
    parser.add_argument(
        "--height",
        type=_bounded_int("--height", MIN_VIEWPORT_HEIGHT, MAX_VIEWPORT_HEIGHT),
        default=None,
        help=f"Viewport height in CSS px ({MIN_VIEWPORT_HEIGHT}..{MAX_VIEWPORT_HEIGHT}, default: {DEFAULT_HEIGHT}).",
    )
    parser.add_argument(
        "--scale",
        type=int,
        choices=VALID_SCALES,
        default=None,
        help=f"Device scale factor (choices: 1, 2; default: {DEFAULT_SCALE}).",
    )
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    capture_values = {
        "--output": args.output,
        "--theme": args.theme,
        "--lang": args.lang,
        "--peak/--no-peak": args.peak,
        "--width": args.width,
        "--height": args.height,
        "--scale": args.scale,
    }
    if args.check is not None:
        conflicts = [flag for flag, val in capture_values.items() if val is not None]
        if conflicts:
            parser.error(
                f"--check cannot be combined with capture options: {', '.join(conflicts)}"
            )
        try:
            width, height, size = validate_png(args.check)
        except ValueError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 1
        print(f"OK: {args.check} ({width}x{height} px, {size} bytes)")
        return 0

    output = DEFAULT_OUTPUT if args.output is None else args.output
    theme = DEFAULT_THEME if args.theme is None else args.theme
    lang = DEFAULT_LANG if args.lang is None else args.lang
    peak = True if args.peak is None else args.peak
    width = DEFAULT_WIDTH if args.width is None else args.width
    height = DEFAULT_HEIGHT if args.height is None else args.height
    scale = DEFAULT_SCALE if args.scale is None else args.scale

    try:
        target, img_width, img_height, size = capture_preview(
            output,
            theme=theme,
            lang=lang,
            peak=peak,
            width=width,
            height=height,
            scale=scale,
        )
    except PlaywrightUnavailableError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    print(f"OK: {target} ({img_width}x{img_height} px, {size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
