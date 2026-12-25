#!/usr/bin/env python3
"""Capture reproducible offline README preview screenshots of the synthetic Dashboard.

Examples:
    python3 scripts/capture_readme_preview.py
    python3 scripts/capture_readme_preview.py --theme light --output /tmp/preview-light.png
    python3 scripts/capture_readme_preview.py --lang zh --no-peak --output /tmp/preview-zh.png
    python3 scripts/capture_readme_preview.py --social-preview --output /tmp/github-social-preview.png
    python3 scripts/capture_readme_preview.py --check docs/assets/readme-preview.png
"""
from __future__ import annotations

import argparse
import html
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
SOCIAL_PREVIEW_DEFAULT_OUTPUT = Path("docs/assets/github-social-preview.png")
DEFAULT_THEME = "dark"
DEFAULT_LANG = "en"
DEFAULT_WIDTH = 1220
DEFAULT_HEIGHT = 1049
DEFAULT_SCALE = 2
SOCIAL_PREVIEW_WIDTH = 1280
SOCIAL_PREVIEW_HEIGHT = 640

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


_SOCIAL_HEATMAP_LEVELS: Tuple[Tuple[int, ...], ...] = (
    (0, 1, 2, 1, 3, 2, 4, 2, 1, 0, 2, 3, 2, 4, 3, 1, 2, 3),
    (1, 2, 3, 2, 1, 4, 3, 3, 2, 1, 3, 4, 2, 3, 4, 2, 3, 4),
    (1, 0, 2, 3, 2, 3, 2, 1, 3, 2, 1, 2, 4, 3, 2, 3, 1, 2),
)

_SOCIAL_COPY = {
    "en": {
        "page_title": "tokens — Local-first AI Coding Token & Cost Intelligence",
        "headline_top": "Local-first AI Coding",
        "headline_accent": "Token & Cost Intelligence",
        "subtitle": (
            "Unified analytics for Claude Code, Codex, Gemini CLI, OpenCode, "
            "Antigravity, Cline, Pi, and Qwen Code. Zero uploads — logs stay local."
        ),
        "pills": (
            "8 Local Sources",
            "100% Offline",
            "Read-Only MCP",
            "Zero Backend",
        ),
        "footer_left": "MIT License · macOS / Linux / Windows",
        "window_badge": "Demo · Last 30d",
        "spend_label": "MONTHLY SPEND",
        "status_pill": "On Track · 56.3%",
        "budget_of": "of $150 budget",
        "pace": "Pace $3.38/day · Proj. $104.78",
        "sources_label": "SOURCES",
        "sources_meta": "8 local",
        "more_sources": "Antigravity · Cline · Pi · Qwen",
        "source_tail_name": "OpenCode +4",
        "output_label": "7-DAY OUTPUT",
        "output_meta": "73.1M tok",
        "weekdays": ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"),
        "cache_note": "Cache hit 84.2%",
        "peak_note": "Peak Thu 14.8M",
        "heatmap_caption": "18-week local heatmap",
        "gate_label": "CI BUDGET GATE",
        "gate_pill": "PASS · EXIT 0",
        "preview_caption": "Synthetic preview · Local logs never leave your machine",
    },
    "zh": {
        "page_title": "tokens — 本地优先的 AI 编程 Token 与成本洞察",
        "headline_top": "本地优先的 AI 编程",
        "headline_accent": "Token 与成本洞察",
        "subtitle": (
            "统一分析 Claude Code、Codex、Gemini CLI、OpenCode、Antigravity、"
            "Cline、Pi 与 Qwen Code。零上传，日志全程留在本地。"
        ),
        "pills": (
            "8 大本地来源",
            "100% 离线",
            "只读 MCP",
            "零后端",
        ),
        "footer_left": "MIT 协议 · macOS / Linux / Windows",
        "window_badge": "演示 · 近 30 天",
        "spend_label": "本月花费",
        "status_pill": "可控 · 56.3%",
        "budget_of": "预算 $150",
        "pace": "日均 $3.38 · 预计 $104.78",
        "sources_label": "工具分布",
        "sources_meta": "8 个本地源",
        "more_sources": "Antigravity · Cline · Pi · Qwen",
        "source_tail_name": "OpenCode +4",
        "output_label": "近 7 天产出",
        "output_meta": "73.1M tok",
        "weekdays": ("一", "二", "三", "四", "五", "六", "日"),
        "cache_note": "缓存命中 84.2%",
        "peak_note": "峰值周四 14.8M",
        "heatmap_caption": "18 周本地热力图",
        "gate_label": "CI 预算门禁",
        "gate_pill": "通过 · EXIT 0",
        "preview_caption": "合成演示数据 · 本地日志永不离机",
    },
}

_SOCIAL_SOURCES = (
    ("Claude Code", "61.9%", 100.0, "#67e8f9"),
    ("Codex", "25.3%", 40.9, "#60a5fa"),
    ("Gemini CLI", "9.2%", 14.9, "#818cf8"),
    (None, "3.6%", 5.8, "#5eead4"),
)

_SOCIAL_WEEK_BARS = (42, 66, 54, 100, 72, 34, 58)


def build_social_preview_html(lang: str = DEFAULT_LANG) -> str:
    """Build a strictly offline Apple Liquid Glass GitHub Social Preview HTML document.

    Produces a deterministic 1280x640 layout with synthetic demo metrics, zero
    external URLs/fonts/CDNs, and zero local filesystem paths.
    """
    if lang not in _SOCIAL_COPY:
        raise ValueError(f"unsupported social preview language: {lang!r} (expected 'en' or 'zh')")
    copy = _SOCIAL_COPY[lang]
    html_lang = "zh-CN" if lang == "zh" else "en"

    pill_dots = ("#7cf7e4", "#60a5fa", "#a5b4fc", "#6ee7b7")
    pills_html = "".join(
        f'<span class="sp-pill">'
        f'<span class="sp-pill-dot" style="background:{dot};"></span>'
        f"{html.escape(label)}"
        f"</span>"
        for label, dot in zip(copy["pills"], pill_dots)
    )

    source_rows_html = []
    for raw_name, pct, bar_pct, color in _SOCIAL_SOURCES:
        name = copy["source_tail_name"] if raw_name is None else raw_name
        source_rows_html.append(
            f'<div class="sp-src-row">'
            f'<div class="sp-src-meta">'
            f'<span class="sp-src-name"><i style="background:{color};"></i>{html.escape(name)}</span>'
            f'<span class="sp-src-pct">{html.escape(pct)}</span>'
            f"</div>"
            f'<div class="sp-bar-track">'
            f'<div class="sp-bar-fill" style="width:{bar_pct:.1f}%;background:linear-gradient(90deg, {color}99, {color});"></div>'
            f"</div>"
            f"</div>"
        )

    day_bars_html = []
    for idx, (label, height_pct) in enumerate(zip(copy["weekdays"], _SOCIAL_WEEK_BARS)):
        peak_cls = " is-peak" if idx == 3 else ""
        day_bars_html.append(
            f'<div class="sp-day-col{peak_cls}">'
            f'<div class="sp-day-track"><div class="sp-day-bar" style="height:{height_pct}%;"></div></div>'
            f'<span class="sp-day-label">{html.escape(label)}</span>'
            f"</div>"
        )

    heatmap_cells = []
    for r_idx, row in enumerate(_SOCIAL_HEATMAP_LEVELS):
        for c_idx, level in enumerate(row):
            x = c_idx * 10
            y = r_idx * 10
            heatmap_cells.append(
                f'<rect class="hm-{level}" x="{x}" y="{y}" width="7.5" height="7.5" rx="2"/>'
            )

    headline_size = "41px" if lang == "zh" else "40px"
    subtitle_size = "15.5px" if lang == "zh" else "15.5px"

    return f"""<!DOCTYPE html>
<html lang="{html_lang}">
<head>
<meta charset="utf-8">
<title>{html.escape(copy["page_title"])}</title>
<style>
  :root {{
    --font-sans: -apple-system, BlinkMacSystemFont, "SF Pro Display", "SF Pro Text", "Segoe UI", "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", Helvetica, Arial, sans-serif;
    --font-mono: ui-monospace, SFMono-Regular, "SF Mono", Menlo, Monaco, Consolas, "Liberation Mono", monospace;
    --bg-base: #070b14;
    --ink-primary: #f5f8ff;
    --ink-secondary: #9bb0cf;
    --ink-muted: #6f84a6;
    --accent: #7cf7e4;
    --accent-blue: #60a5fa;
  }}
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  html, body {{
    width: {SOCIAL_PREVIEW_WIDTH}px;
    height: {SOCIAL_PREVIEW_HEIGHT}px;
    overflow: hidden;
    background: var(--bg-base);
    color: var(--ink-primary);
    font-family: var(--font-sans);
    -webkit-font-smoothing: antialiased;
    text-rendering: geometricPrecision;
  }}
  .sp-canvas {{
    position: relative;
    width: {SOCIAL_PREVIEW_WIDTH}px;
    height: {SOCIAL_PREVIEW_HEIGHT}px;
    padding: 48px 56px 40px 56px;
    overflow: hidden;
    background:
      radial-gradient(640px 420px at 14% 8%, rgba(34, 211, 238, 0.14), rgba(34, 211, 238, 0) 70%),
      radial-gradient(620px 460px at 84% 18%, rgba(59, 130, 246, 0.16), rgba(59, 130, 246, 0) 72%),
      radial-gradient(540px 380px at 78% 92%, rgba(20, 184, 166, 0.12), rgba(20, 184, 166, 0) 70%),
      linear-gradient(145deg, #070c17 0%, #0b1325 48%, #070b14 100%);
  }}
  .sp-grid-overlay {{
    position: absolute;
    inset: 0;
    pointer-events: none;
    background-image:
      linear-gradient(rgba(255, 255, 255, 0.022) 1px, transparent 1px),
      linear-gradient(90deg, rgba(255, 255, 255, 0.022) 1px, transparent 1px);
    background-size: 40px 40px;
    mask-image: radial-gradient(ellipse 88% 82% at 52% 48%, rgba(0, 0, 0, 0.72), transparent 100%);
    -webkit-mask-image: radial-gradient(ellipse 88% 82% at 52% 48%, rgba(0, 0, 0, 0.72), transparent 100%);
  }}
  .sp-top-rim {{
    position: absolute;
    top: 0;
    left: 0;
    right: 0;
    height: 1px;
    background: linear-gradient(90deg, transparent 0%, rgba(165, 243, 252, 0.28) 28%, rgba(255, 255, 255, 0.34) 50%, rgba(125, 211, 252, 0.22) 74%, transparent 100%);
  }}
  .sp-layout {{
    position: relative;
    z-index: 2;
    display: grid;
    grid-template-columns: 540px 580px;
    column-gap: 48px;
    height: 100%;
    align-items: stretch;
  }}
  .sp-left {{
    display: flex;
    flex-direction: column;
    justify-content: space-between;
    padding: 8px 0 4px 0;
  }}
  .sp-brand {{
    display: inline-flex;
    align-items: center;
    gap: 13px;
  }}
  .sp-mark {{
    width: 38px;
    height: 38px;
    border-radius: 11px;
    display: flex;
    align-items: center;
    justify-content: center;
    background: linear-gradient(145deg, rgba(255, 255, 255, 0.14), rgba(255, 255, 255, 0.04));
    border: 1px solid rgba(255, 255, 255, 0.22);
    box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.28), 0 8px 24px rgba(0, 0, 0, 0.35);
  }}
  .sp-wordmark {{
    font-size: 31px;
    font-weight: 700;
    letter-spacing: -0.04em;
    line-height: 1;
    color: var(--ink-primary);
  }}
  .sp-pkg-pill {{
    margin-left: 2px;
    padding: 4px 10px;
    border-radius: 999px;
    font-family: var(--font-mono);
    font-size: 11px;
    font-weight: 500;
    letter-spacing: 0.01em;
    color: #b7c8e2;
    background: rgba(255, 255, 255, 0.06);
    border: 1px solid rgba(255, 255, 255, 0.14);
  }}
  .sp-hero {{
    margin-top: 38px;
  }}
  .sp-headline {{
    font-size: {headline_size};
    font-weight: 700;
    line-height: 1.14;
    letter-spacing: -0.032em;
    color: var(--ink-primary);
  }}
  .sp-headline-accent {{
    display: block;
    margin-top: 3px;
    background: linear-gradient(92deg, #d7fff8 0%, #7cf7e4 42%, #7dd3fc 100%);
    -webkit-background-clip: text;
    background-clip: text;
    color: transparent;
  }}
  .sp-subtitle {{
    margin-top: 18px;
    max-width: 500px;
    font-size: {subtitle_size};
    line-height: 1.6;
    color: var(--ink-secondary);
    font-weight: 400;
  }}
  .sp-pills {{
    margin-top: 28px;
    display: flex;
    flex-wrap: wrap;
    gap: 9px;
  }}
  .sp-pill {{
    display: inline-flex;
    align-items: center;
    gap: 7px;
    padding: 7px 12px;
    border-radius: 999px;
    font-size: 12.2px;
    font-weight: 550;
    letter-spacing: -0.005em;
    color: #e4eefc;
    background: linear-gradient(180deg, rgba(255, 255, 255, 0.09), rgba(255, 255, 255, 0.035));
    border: 1px solid rgba(255, 255, 255, 0.15);
    box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.16);
    white-space: nowrap;
  }}
  .sp-pill-dot {{
    width: 6px;
    height: 6px;
    border-radius: 999px;
    box-shadow: 0 0 8px rgba(124, 247, 228, 0.55);
  }}
  .sp-bottom-group {{
    margin-top: 20px;
  }}
  .sp-cmd {{
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: 13px 18px;
    border-radius: 14px;
    background: linear-gradient(180deg, rgba(16, 25, 45, 0.88), rgba(10, 16, 30, 0.92));
    border: 1px solid rgba(255, 255, 255, 0.16);
    box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.2), 0 12px 30px rgba(0, 0, 0, 0.34);
    font-family: var(--font-mono);
    font-size: 13.4px;
    letter-spacing: -0.01em;
    color: #eef5ff;
  }}
  .sp-cmd-prompt {{
    color: var(--accent);
    margin-right: 9px;
    font-weight: 700;
  }}
  .sp-cmd-tag {{
    font-size: 10.5px;
    color: var(--ink-muted);
    letter-spacing: 0.02em;
    padding-left: 12px;
    border-left: 1px solid rgba(255, 255, 255, 0.12);
    white-space: nowrap;
  }}
  .sp-footer {{
    margin-top: 13px;
    display: flex;
    align-items: center;
    justify-content: space-between;
    font-size: 11.8px;
    color: var(--ink-muted);
  }}
  .sp-footer-url {{
    font-family: var(--font-mono);
    color: #8499bb;
  }}
  .sp-right {{
    display: flex;
    flex-direction: column;
    justify-content: center;
  }}
  .sp-window {{
    position: relative;
    width: 580px;
    padding: 16px;
    border-radius: 22px;
    background: linear-gradient(155deg, rgba(255, 255, 255, 0.095) 0%, rgba(255, 255, 255, 0.032) 48%, rgba(12, 20, 38, 0.62) 100%);
    border: 1px solid rgba(255, 255, 255, 0.17);
    box-shadow:
      inset 0 1px 0 rgba(255, 255, 255, 0.30),
      inset 0 -1px 0 rgba(255, 255, 255, 0.05),
      0 28px 70px rgba(0, 0, 0, 0.56),
      0 8px 24px rgba(2, 8, 23, 0.48);
  }}
  .sp-window-sheen {{
    position: absolute;
    top: 0;
    left: 24px;
    right: 24px;
    height: 1px;
    background: linear-gradient(90deg, transparent, rgba(255, 255, 255, 0.55), transparent);
  }}
  .sp-win-bar {{
    display: flex;
    align-items: center;
    justify-content: space-between;
    height: 24px;
    margin-bottom: 12px;
    padding: 0 2px;
  }}
  .sp-win-left {{
    display: flex;
    align-items: center;
    gap: 10px;
  }}
  .sp-dots {{
    display: flex;
    gap: 6px;
  }}
  .sp-dots i {{
    width: 9px;
    height: 9px;
    border-radius: 999px;
    background: rgba(255, 255, 255, 0.22);
    border: 1px solid rgba(255, 255, 255, 0.12);
    display: block;
  }}
  .sp-dots i:first-child {{ background: rgba(248, 113, 113, 0.65); }}
  .sp-dots i:nth-child(2) {{ background: rgba(251, 191, 36, 0.65); }}
  .sp-dots i:nth-child(3) {{ background: rgba(74, 222, 128, 0.65); }}
  .sp-win-title {{
    font-family: var(--font-mono);
    font-size: 11px;
    color: #93a7c7;
    letter-spacing: 0.01em;
  }}
  .sp-win-badge {{
    padding: 3px 9px;
    border-radius: 999px;
    font-size: 10.5px;
    font-weight: 600;
    color: #fcd34d;
    background: rgba(251, 191, 36, 0.12);
    border: 1px solid rgba(251, 191, 36, 0.34);
  }}
  .sp-card {{
    background: linear-gradient(180deg, rgba(13, 22, 41, 0.78), rgba(9, 15, 29, 0.76));
    border: 1px solid rgba(255, 255, 255, 0.12);
    border-radius: 15px;
    box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.11);
  }}
  .sp-kpi {{
    padding: 16px 18px 15px 18px;
    margin-bottom: 12px;
  }}
  .sp-card-head {{
    display: flex;
    align-items: center;
    justify-content: space-between;
    margin-bottom: 6px;
  }}
  .sp-label {{
    font-size: 10px;
    font-weight: 650;
    letter-spacing: 0.09em;
    color: #8297b8;
    text-transform: uppercase;
  }}
  .sp-meta {{
    font-family: var(--font-mono);
    font-size: 10.5px;
    color: #95abc9;
  }}
  .sp-status-pill {{
    padding: 3px 9px;
    border-radius: 999px;
    font-size: 10.5px;
    font-weight: 600;
    color: var(--accent);
    background: rgba(124, 247, 228, 0.11);
    border: 1px solid rgba(124, 247, 228, 0.32);
  }}
  .sp-kpi-body {{
    display: flex;
    align-items: flex-end;
    justify-content: space-between;
    gap: 12px;
  }}
  .sp-kpi-num-row {{
    display: flex;
    align-items: baseline;
    gap: 8px;
  }}
  .sp-kpi-value {{
    font-size: 38px;
    font-weight: 700;
    line-height: 1;
    letter-spacing: -0.035em;
    font-variant-numeric: tabular-nums;
    color: #ffffff;
  }}
  .sp-kpi-budget {{
    font-size: 13px;
    color: var(--ink-secondary);
    font-variant-numeric: tabular-nums;
  }}
  .sp-kpi-pace {{
    margin-top: 6px;
    font-size: 11.3px;
    color: var(--ink-muted);
    font-variant-numeric: tabular-nums;
  }}
  .sp-progress {{
    position: relative;
    margin-top: 13px;
    height: 6px;
    border-radius: 999px;
    background: rgba(255, 255, 255, 0.09);
    overflow: visible;
  }}
  .sp-progress-fill {{
    height: 100%;
    width: 56.3%;
    border-radius: 999px;
    background: linear-gradient(90deg, #0284c7 0%, #26b4c8 62%, #7cf7e4 100%);
    box-shadow: 0 0 12px rgba(124, 247, 228, 0.35);
  }}
  .sp-progress-tick {{
    position: absolute;
    left: 80%;
    top: -3px;
    width: 1.5px;
    height: 12px;
    border-radius: 1px;
    background: rgba(251, 191, 36, 0.65);
  }}
  .sp-bento-row {{
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 12px;
    margin-bottom: 12px;
  }}
  .sp-panel {{
    padding: 14px 15px 13px 15px;
  }}
  .sp-src-list {{
    margin-top: 10px;
    display: flex;
    flex-direction: column;
    gap: 8px;
  }}
  .sp-src-meta {{
    display: flex;
    align-items: center;
    justify-content: space-between;
    font-size: 11.2px;
    margin-bottom: 4px;
  }}
  .sp-src-name {{
    display: inline-flex;
    align-items: center;
    gap: 6px;
    color: #e6effc;
    font-weight: 550;
  }}
  .sp-src-name i {{
    width: 6px;
    height: 6px;
    border-radius: 999px;
    display: inline-block;
  }}
  .sp-src-pct {{
    font-family: var(--font-mono);
    font-size: 10.5px;
    color: #a3b5d1;
    font-variant-numeric: tabular-nums;
  }}
  .sp-bar-track {{
    height: 5px;
    border-radius: 999px;
    background: rgba(255, 255, 255, 0.08);
    overflow: hidden;
  }}
  .sp-bar-fill {{
    height: 100%;
    border-radius: 999px;
  }}
  .sp-more-src {{
    margin-top: 10px;
    padding-top: 8px;
    border-top: 1px solid rgba(255, 255, 255, 0.07);
    font-size: 9.8px;
    color: #7488a9;
    letter-spacing: 0.01em;
    white-space: nowrap;
  }}
  .sp-days {{
    margin-top: 11px;
    height: 102px;
    display: grid;
    grid-template-columns: repeat(7, 1fr);
    gap: 7px;
    align-items: end;
  }}
  .sp-day-col {{
    display: flex;
    flex-direction: column;
    align-items: center;
    gap: 6px;
    height: 100%;
  }}
  .sp-day-track {{
    width: 100%;
    flex: 1;
    display: flex;
    align-items: flex-end;
    justify-content: center;
    border-radius: 7px;
    background: rgba(255, 255, 255, 0.04);
    padding: 2px;
  }}
  .sp-day-bar {{
    width: 100%;
    border-radius: 5px;
    background: linear-gradient(180deg, rgba(125, 211, 252, 0.56), rgba(30, 64, 175, 0.36));
  }}
  .sp-day-col.is-peak .sp-day-bar {{
    background: linear-gradient(180deg, #99f6e4 0%, #26b4c8 60%, #0284c7 100%);
    box-shadow: 0 0 12px rgba(124, 247, 228, 0.42);
  }}
  .sp-day-label {{
    font-size: 9.5px;
    color: #7b8fae;
    font-weight: 500;
  }}
  .sp-day-col.is-peak .sp-day-label {{
    color: var(--accent);
    font-weight: 700;
  }}
  .sp-day-foot {{
    margin-top: 10px;
    padding-top: 8px;
    border-top: 1px solid rgba(255, 255, 255, 0.07);
    display: flex;
    align-items: center;
    justify-content: space-between;
    font-size: 10px;
    color: #889dc0;
    font-variant-numeric: tabular-nums;
  }}
  .sp-strip {{
    padding: 11px 15px;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 14px;
  }}
  .sp-hm-wrap {{
    display: flex;
    align-items: center;
    gap: 12px;
  }}
  .sp-hm-cap {{
    font-size: 10.5px;
    color: #8fa3c4;
    white-space: nowrap;
  }}
  .hm-0 {{ fill: #172033; fill-opacity: 0.85; }}
  .hm-1 {{ fill: #1b3d6d; }}
  .hm-2 {{ fill: #1d6f9f; }}
  .hm-3 {{ fill: #26b4c8; }}
  .hm-4 {{ fill: #7cf7e4; }}
  .sp-gate {{
    display: flex;
    flex-direction: column;
    align-items: flex-end;
    gap: 3px;
  }}
  .sp-gate-label {{
    font-size: 8.8px;
    font-weight: 650;
    letter-spacing: 0.09em;
    color: #7185a6;
  }}
  .sp-gate-pill {{
    padding: 3px 9px;
    border-radius: 999px;
    font-family: var(--font-mono);
    font-size: 10px;
    font-weight: 650;
    color: #6ee7b7;
    background: rgba(16, 185, 129, 0.13);
    border: 1px solid rgba(52, 211, 153, 0.34);
    white-space: nowrap;
  }}
  .sp-preview-cap {{
    margin-top: 11px;
    text-align: right;
    font-size: 11px;
    color: #7a90b3;
    letter-spacing: 0.01em;
  }}
</style>
</head>
<body>
  <div class="sp-canvas">
    <div class="sp-grid-overlay"></div>
    <div class="sp-top-rim"></div>
    <div class="sp-layout">
      <div class="sp-left">
        <div>
          <div class="sp-brand">
            <div class="sp-mark" aria-hidden="true">
              <svg width="22" height="22" viewBox="0 0 22 22">
                <rect x="1" y="1" width="9" height="9" rx="2.5" fill="#1b3d6d"/>
                <rect x="12" y="1" width="9" height="9" rx="2.5" fill="#1d6f9f"/>
                <rect x="1" y="12" width="9" height="9" rx="2.5" fill="#26b4c8"/>
                <rect x="12" y="12" width="9" height="9" rx="2.5" fill="#7cf7e4"/>
              </svg>
            </div>
            <span class="sp-wordmark">tokens</span>
            <span class="sp-pkg-pill">ai-cli-tokens</span>
          </div>

          <div class="sp-hero">
            <h1 class="sp-headline">
              {html.escape(copy["headline_top"])}
              <span class="sp-headline-accent">{html.escape(copy["headline_accent"])}</span>
            </h1>
            <p class="sp-subtitle">{html.escape(copy["subtitle"])}</p>
            <div class="sp-pills">{pills_html}</div>
          </div>
        </div>

        <div class="sp-bottom-group">
          <div class="sp-cmd">
            <span><span class="sp-cmd-prompt">$</span>pip install ai-cli-tokens &amp;&amp; tokens serve</span>
            <span class="sp-cmd-tag">Python 3.9+</span>
          </div>
          <div class="sp-footer">
            <span>{html.escape(copy["footer_left"])}</span>
            <span class="sp-footer-url">github.com/LingXi-fur/tokens</span>
          </div>
        </div>
      </div>

      <div class="sp-right">
        <div class="sp-window">
          <div class="sp-window-sheen"></div>
          <div class="sp-win-bar">
            <div class="sp-win-left">
              <div class="sp-dots"><i></i><i></i><i></i></div>
              <span class="sp-win-title">tokens dashboard</span>
            </div>
            <span class="sp-win-badge">{html.escape(copy["window_badge"])}</span>
          </div>

          <div class="sp-card sp-kpi">
            <div class="sp-card-head">
              <span class="sp-label">{html.escape(copy["spend_label"])}</span>
              <span class="sp-status-pill">{html.escape(copy["status_pill"])}</span>
            </div>
            <div class="sp-kpi-body">
              <div>
                <div class="sp-kpi-num-row">
                  <span class="sp-kpi-value">$84.50</span>
                  <span class="sp-kpi-budget">{html.escape(copy["budget_of"])}</span>
                </div>
                <div class="sp-kpi-pace">{html.escape(copy["pace"])}</div>
              </div>
              <svg width="176" height="48" viewBox="0 0 176 48" aria-hidden="true">
                <defs>
                  <linearGradient id="spark-fill" x1="0" y1="0" x2="0" y2="1">
                    <stop offset="0%" stop-color="#7cf7e4" stop-opacity="0.28"/>
                    <stop offset="100%" stop-color="#7cf7e4" stop-opacity="0"/>
                  </linearGradient>
                  <linearGradient id="spark-stroke" x1="0" y1="0" x2="1" y2="0">
                    <stop offset="0%" stop-color="#38bdf8"/>
                    <stop offset="100%" stop-color="#7cf7e4"/>
                  </linearGradient>
                </defs>
                <path d="M 4 38 L 28 33 L 52 35 L 76 24 L 100 26 L 124 17 L 148 20 L 168 9 L 168 46 L 4 46 Z" fill="url(#spark-fill)"/>
                <path d="M 4 38 L 28 33 L 52 35 L 76 24 L 100 26 L 124 17 L 148 20 L 168 9" fill="none" stroke="url(#spark-stroke)" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/>
                <circle cx="168" cy="9" r="5.5" fill="#7cf7e4" fill-opacity="0.22"/>
                <circle cx="168" cy="9" r="2.8" fill="#7cf7e4"/>
              </svg>
            </div>
            <div class="sp-progress">
              <div class="sp-progress-fill"></div>
              <div class="sp-progress-tick"></div>
            </div>
          </div>

          <div class="sp-bento-row">
            <div class="sp-card sp-panel">
              <div class="sp-card-head">
                <span class="sp-label">{html.escape(copy["sources_label"])}</span>
                <span class="sp-meta">{html.escape(copy["sources_meta"])}</span>
              </div>
              <div class="sp-src-list">{"".join(source_rows_html)}</div>
              <div class="sp-more-src">{html.escape(copy["more_sources"])}</div>
            </div>

            <div class="sp-card sp-panel">
              <div class="sp-card-head">
                <span class="sp-label">{html.escape(copy["output_label"])}</span>
                <span class="sp-meta">{html.escape(copy["output_meta"])}</span>
              </div>
              <div class="sp-days">{"".join(day_bars_html)}</div>
              <div class="sp-day-foot">
                <span>{html.escape(copy["cache_note"])}</span>
                <span>{html.escape(copy["peak_note"])}</span>
              </div>
            </div>
          </div>

          <div class="sp-card sp-strip">
            <div class="sp-hm-wrap">
              <svg width="178" height="28" viewBox="0 0 178 28" aria-hidden="true">
                {"".join(heatmap_cells)}
              </svg>
              <span class="sp-hm-cap">{html.escape(copy["heatmap_caption"])}</span>
            </div>
            <div class="sp-gate">
              <span class="sp-gate-label">{html.escape(copy["gate_label"])}</span>
              <span class="sp-gate-pill">{html.escape(copy["gate_pill"])}</span>
            </div>
          </div>
        </div>
        <div class="sp-preview-cap">{html.escape(copy["preview_caption"])}</div>
      </div>
    </div>
  </div>
</body>
</html>
"""


def capture_social_preview(
    output: str | Path = SOCIAL_PREVIEW_DEFAULT_OUTPUT,
    *,
    lang: str = DEFAULT_LANG,
    width: int = SOCIAL_PREVIEW_WIDTH,
    height: int = SOCIAL_PREVIEW_HEIGHT,
    scale: int = DEFAULT_SCALE,
) -> Tuple[Path, int, int, int]:
    """Render the offline Apple Liquid Glass GitHub Social Preview PNG."""
    target = validate_output_path(output)
    document = build_social_preview_html(lang=lang)
    sync_playwright = _load_sync_playwright()

    with tempfile.TemporaryDirectory(prefix="tokens-social-preview-") as tmp:
        html_path = Path(tmp) / "social-preview.html"
        html_path.write_text(document, encoding="utf-8")
        url = html_path.resolve().as_uri()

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
                    color_scheme="dark",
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
                page.locator(".sp-canvas").wait_for(state="visible", timeout=15_000)
                _wait_for_render(page, settle_ms=200)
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
            "tokens Dashboard, a 1280x640 GitHub Social Preview (--social-preview), "
            "or validate an existing PNG with --check."
        ),
    )
    parser.add_argument(
        "--check",
        metavar="PATH",
        default=None,
        help="Validate an existing PNG file using stdlib only (no Playwright required).",
    )
    parser.add_argument(
        "--social-preview",
        action="store_true",
        help=(
            f"Capture the {SOCIAL_PREVIEW_WIDTH}x{SOCIAL_PREVIEW_HEIGHT} Apple Liquid Glass "
            "GitHub Social Preview card instead of the full Dashboard."
        ),
    )
    parser.add_argument(
        "--output",
        metavar="PATH",
        default=None,
        help=(
            f"Output PNG path (default: {DEFAULT_OUTPUT.as_posix()}, or "
            f"{SOCIAL_PREVIEW_DEFAULT_OUTPUT.as_posix()} with --social-preview)."
        ),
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
        "--social-preview": True if args.social_preview else None,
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

    if args.social_preview:
        if args.peak is not None:
            parser.error("--social-preview cannot be combined with --peak/--no-peak")
        if args.theme is not None and args.theme != "dark":
            parser.error("--social-preview only supports the dark Liquid Glass theme")
        output = SOCIAL_PREVIEW_DEFAULT_OUTPUT if args.output is None else args.output
        lang = DEFAULT_LANG if args.lang is None else args.lang
        width = SOCIAL_PREVIEW_WIDTH if args.width is None else args.width
        height = SOCIAL_PREVIEW_HEIGHT if args.height is None else args.height
        scale = DEFAULT_SCALE if args.scale is None else args.scale
        try:
            target, img_width, img_height, size = capture_social_preview(
                output,
                lang=lang,
                width=width,
                height=height,
                scale=scale,
            )
        except (PlaywrightUnavailableError, ValueError) as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 2
        print(f"OK: {target} ({img_width}x{img_height} px, {size} bytes)")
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
