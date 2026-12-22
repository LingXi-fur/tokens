#!/usr/bin/env python3
"""Build the deterministic synthetic Dashboard published with the docs."""
import argparse
import os
import sys
import tempfile
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from tokens_cli import config, demo, report_dashboard


DEMO_DATE = date(2026, 9, 24)
DEMO_URL = "https://lingxi-fur.github.io/tokens/demo/"
DEMO_IMAGE_URL = "https://lingxi-fur.github.io/tokens/assets/readme-preview.png"
# Only the Pages build gets a link back to setup. The dashboard's language
# switch already updates <html lang>, including on a returning user's first paint.
DEMO_BAR = """<script>
// The template has restored the saved preference before the body is parsed.
document.documentElement.dataset.demoLang = document.documentElement.lang.startsWith('zh') ? 'zh' : 'en';
</script>
<div class="demo-start" data-i18n-skip>
  <div lang="en">
    <span>Sample preview <small>· No local logs read</small> <span class="demo-version">v0.3.0 uses the previous layout</span></span>
    <a href="../getting-started.html#quickstart">Run locally <span aria-hidden="true">→</span></a>
  </div>
  <div lang="zh-CN">
    <span>合成数据预览 <small>· 未读取本机日志</small> <span class="demo-version">v0.3.0 使用上一版看板</span></span>
    <a href="../zh/getting-started.html#quickstart">在本机运行 <span aria-hidden="true">→</span></a>
  </div>
</div>"""
# Apply a Chinese entry hint before the template restores any saved preference.
# Keep it out of local reports and never write a preference on the user's behalf.
DEMO_LANGUAGE = """<script>
if (new URLSearchParams(location.search).get('lang') === 'zh') {
  document.documentElement.lang = 'zh-CN';
}
</script>"""
DEMO_STYLE = """<style>
.demo-start {background:var(--surface);border-bottom:1px solid var(--border);color:var(--ink)}
.demo-start > div {display:flex;align-items:center;justify-content:center;gap:16px;padding:7px 12px;font-size:13px;font-weight:600}
html[data-demo-lang=zh] .demo-start [lang=en],html:not([data-demo-lang=zh]) .demo-start [lang=zh-CN] {display:none}
.demo-start small {color:var(--muted);font-size:inherit;font-weight:400}
.demo-version {display:block;color:var(--muted);font-size:12px;font-weight:400}
.demo-start a {flex-shrink:0;padding:7px 13px;border-radius:18px;background:var(--ink);color:var(--bg);text-decoration:none}
.demo-start a:hover {text-decoration:underline}
@media(max-width:460px){.demo-start small {display:none}}
</style>"""
DEMO_META = "\n".join((
    '<meta name="description" content="Explore local-first AI CLI token analytics with generated sample data. No install, account, or log upload required.">',
    '<meta name="color-scheme" content="light dark">',
    '<meta property="og:type" content="website">',
    '<meta property="og:site_name" content="tokens">',
    '<meta property="og:title" content="tokens — Local-first AI CLI Token Dashboard">',
    '<meta property="og:description" content="Try the real tokens Dashboard with synthetic Claude Code, Codex, Gemini CLI, OpenCode and Antigravity data.">',
    f'<meta property="og:url" content="{DEMO_URL}">',
    f'<meta property="og:image" content="{DEMO_IMAGE_URL}">',
    '<meta property="og:image:width" content="2880">',
    '<meta property="og:image:height" content="1800">',
    '<meta name="twitter:card" content="summary_large_image">',
    '<meta name="twitter:title" content="tokens — Local-first AI CLI Token Dashboard">',
    '<meta name="twitter:description" content="Try the real Dashboard with generated sample data — no install or log upload.">',
    f'<meta name="twitter:image" content="{DEMO_IMAGE_URL}">',
))
DEFAULT_DOCS_ROOT = ROOT / "docs"
DEFAULT_OUTPUT = Path("demo/index.html")


def _safe_output(docs_root, output):
    root = Path(docs_root).expanduser().resolve()
    target = Path(output).expanduser()
    if not target.is_absolute():
        target = root / target
    target = target.resolve()
    try:
        common = Path(os.path.commonpath((root, target)))
    except ValueError as exc:
        raise ValueError("demo output must stay inside the docs root") from exc
    if common != root or target == root:
        raise ValueError("demo output must stay inside the docs root")
    return target


def _atomic_write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    temporary = Path(temporary)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
        os.chmod(temporary, 0o644)
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def build_docs_demo(output=DEFAULT_OUTPUT, docs_root=DEFAULT_DOCS_ROOT):
    target = _safe_output(docs_root, output)
    previous_timezone = config.TZ
    try:
        config.set_timezone("UTC")
        bundle = demo.build_demo(today=DEMO_DATE)
        html = report_dashboard.build_dashboard_html(
            bundle["records"],
            since=bundle["since"],
            until=bundle["until"],
            sources=bundle["sources"],
            generated_at=bundle["generated_at"],
            session_titles=bundle["session_titles"],
            demo=True,
            language="en",
            head_meta="\n".join((DEMO_META, DEMO_STYLE, DEMO_LANGUAGE)),
        )
    finally:
        config.TZ = previous_timezone
    if html.count("<body>") != 1:
        raise ValueError("expected one dashboard body for the demo setup link")
    html = html.replace("<body>", "<body>\n" + DEMO_BAR, 1)
    _atomic_write(target, html)
    return target


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Build the deterministic synthetic Dashboard for GitHub Pages.",
    )
    parser.add_argument(
        "--docs-root",
        type=Path,
        default=DEFAULT_DOCS_ROOT,
        help="Root that must contain the generated file.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT,
        help="Output HTML path, absolute or relative to --docs-root.",
    )
    args = parser.parse_args(argv)
    target = build_docs_demo(args.output, args.docs_root)
    print(target)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
