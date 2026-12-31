"""交互式自包含 HTML dashboard。

单个 HTML：数据内嵌为 `const DATA = {...}`，vanilla JS 渲染内联 SVG。
零依赖、无 CDN、双击即开、可邮件分发；亮/暗双色自动跟随系统。

设计原则（见 frontend-ui-engineering skill）：
- 统一间距/圆角刻度，单一阴影层级；不堆砌渐变与圆角。
- 微交互有目的：KPI 数字 count-up、总量迷你折线、柱子生长动画、悬停/聚焦反馈。
- 按日/周/月均为堆叠柱状图（带数值标签与背景轨道）。
"""
import functools
import json
import os
import tempfile

from . import config, dashboard_payload, dashboard_wire
from .opener import open_path

def build_payload(records, since=None, until=None, sources=None, anonymize=False,
                  generated_at=None, session_titles=None, collection_report=None,
                  include_quota=True, include_budget=True, include_pricing_overrides=True):
    return dashboard_payload.build_payload(
        records,
        since=since,
        until=until,
        sources=sources,
        anonymize=anonymize,
        generated_at=generated_at,
        session_titles=session_titles,
        collection_report=collection_report,
        include_quota=include_quota,
        include_budget=include_budget,
        include_pricing_overrides=include_pricing_overrides,
    )


_ASSET_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "dashboard_assets")
_ASSET_CACHE = {}


def _read_asset(name):
    if name not in _ASSET_CACHE:
        with open(os.path.join(_ASSET_DIR, name), "r", encoding="utf-8") as fh:
            _ASSET_CACHE[name] = fh.read()
    return _ASSET_CACHE[name]


def _dashboard_template():
    # 纯核心必须先于 dashboard.js 内联；bento_main.js 挂载在 dashboard.js 之后；资产保持 classic script 与离线自包含。
    script = "\n;\n".join(_read_asset(name) for name in (
        "cost_core.js", "replay.js", "calendar_core.js", "budget_core.js", "credit_core.js", "subscription_core.js", "period_core.js", "insight_core.js", "terrain_core.js", "dashboard.js", "bento_main.js",
    ))
    if "</script" in script:
        raise ValueError("dashboard script assets must not contain '</script'")
    return (_read_asset("template.html")
            .replace("__STYLE__", _read_asset("dashboard.css"))
            .replace("__SCRIPT__", script))

_TEMPLATE = _dashboard_template()


@functools.lru_cache(maxsize=1)
def _meter_assets():
    # Reuse the existing head slot. Cache only the small live addition, not
    # a second copy of the multi-megabyte dashboard. No state is read here.
    css = _read_asset("meter_panel.css")
    js = "\n;\n".join(_read_asset(name) for name in ("meter_core.js", "meter_receipt.js", "meter_panel.js"))
    if "</script" in js.lower() or "</style" in css.lower():
        raise ValueError("invalid inline meter assets")
    return f"<style>{css}</style>\n<script>{js}</script>"


_LANGUAGE_TAGS = {
    "zh": "zh-CN",
    "en": "en",
}



def _embed_json(payload):
    """JSON → 可安全嵌进 <script> 的 JS 字面量（防 </script> 与 U+2028/2029）。"""
    s = json.dumps(payload, ensure_ascii=False)
    return (s.replace("<", "\\u003c")
             .replace(">", "\\u003e")
             .replace(chr(0x2028), "\\u2028")
             .replace(chr(0x2029), "\\u2029"))


def render_dashboard(wire, live=None, demo=False, language="zh", head_meta=""):
    # head_meta 是受信任的静态标记，按原样插入 <head>；本地 CLI 路径保持默认空值，
    # 只有 scripts/build_docs_demo.py 会传入公开 Demo 的常量元数据。
    try:
        language_tag = _LANGUAGE_TAGS[language]
    except KeyError as exc:
        raise ValueError("dashboard language must be 'zh' or 'en'") from exc
    live_config = live or {"enabled": False, "interval": 0}
    if live_config.get("enabled") and not demo:
        head_meta += _meter_assets()
    return (_TEMPLATE
            .replace("__LANG__", language_tag)
            .replace("__HEAD_META__", head_meta)
            .replace("__DATA__", _embed_json(wire))
            .replace("__LIVE__", _embed_json(live_config))
            .replace("__DEMO__", _embed_json(bool(demo))))


def build_dashboard_html(records, since=None, until=None, sources=None,
                         anonymize=False, generated_at=None,
                         session_titles=None, demo=False, language="zh",
                         head_meta="", collection_report=None):
    payload = build_payload(
        records,
        since=since,
        until=until,
        sources=sources,
        anonymize=anonymize,
        generated_at=generated_at,
        session_titles=session_titles,
        collection_report=collection_report,
        # 合成 Demo 不读取本机任何额度快照、预算配置或自定义定价覆写。
        include_quota=not demo,
        include_budget=not demo,
        include_pricing_overrides=not demo,
    )
    if demo:
        from . import demo as demo_module
        payload["quota"] = demo_module.build_demo_quota(generated_at, sources)
    wire = dashboard_wire.encode_payload(payload)
    return render_dashboard(
        wire,
        demo=demo,
        language=language,
        head_meta=head_meta,
    )


def _write_html(html_doc, filename):
    if not filename or filename != os.path.basename(filename):
        raise ValueError("dashboard filename must be a basename")
    os.makedirs(config.OUT_DIR, exist_ok=True)
    path = os.path.join(config.OUT_DIR, filename)
    fd, tmp = tempfile.mkstemp(prefix=f".{filename}.", dir=config.OUT_DIR)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(html_doc)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return path


def write_dashboard(records, since=None, until=None, sources=None, anonymize=False,
                    filename=None, generated_at=None, session_titles=None,
                    demo=False, language="zh", collection_report=None):
    html_doc = build_dashboard_html(
        records,
        since=since,
        until=until,
        sources=sources,
        anonymize=anonymize,
        generated_at=generated_at,
        session_titles=session_titles,
        demo=demo,
        language=language,
        collection_report=collection_report,
    )
    filename = filename or (
        "dashboard-anonymized.html" if anonymize else "dashboard.html"
    )
    return _write_html(html_doc, filename)
