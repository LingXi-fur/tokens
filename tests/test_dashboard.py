from tests import _hermetic  # noqa: F401
from tests import _node
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
ASSETS = SRC / "tokens_cli" / "dashboard_assets"
HAVE_NODE = shutil.which("node") is not None
requires_node = unittest.skipUnless(
    HAVE_NODE,
    "Node.js is required for dashboard JavaScript contract tests",
)

import sys
sys.path.insert(0, str(SRC))

import tokens_cli
from tokens_cli import config, dashboard_payload, dashboard_wire, live_snapshot, report_dashboard


class DashboardTests(unittest.TestCase):
    def synthetic_records(self):
        return [
            {
                "source": "claude",
                "ts": "2026-07-01T01:00:00+08:00",
                "date": "2026-07-01",
                "model": "model-a",
                "input": 70,
                "output": 20,
                "cache_read": 10,
                "cache_write": 0,
                "total": 100,
                "session": "session-a",
                "cwd": "/synthetic/project-a",
            },
            {
                "source": "claude",
                "ts": "2026-07-02T14:00:00+08:00",
                "date": "2026-07-02",
                "model": "model-b",
                "input": 120,
                "output": 60,
                "cache_read": 20,
                "cache_write": 0,
                "total": 200,
                "session": "session-b",
                "cwd": "/synthetic/project-b",
            },
        ]

    def sensitive_records(self):
        records = self.synthetic_records()
        records[0].update({
            "session": "synthetic-session-sensitive",
            "cwd": "/synthetic/private-project",
        })
        records.append({
            "source": "claude",
            "ts": "2026-07-01T02:00:00+08:00",
            "date": "2026-07-01",
            "model": "model-a",
            "input": 30,
            "output": 10,
            "cache_read": 10,
            "cache_write": 0,
            "total": 50,
            "session": "synthetic-session-sensitive",
            "cwd": "/synthetic/private-project",
        })
        return records

    def test_dashboard_assets_are_split_and_loaded(self):
        self.assertIn("dashboard_assets", report_dashboard._ASSET_DIR)
        self.assertIn("__STYLE__", (ASSETS / "template.html").read_text(encoding="utf-8"))
        self.assertIn("__SCRIPT__", (ASSETS / "template.html").read_text(encoding="utf-8"))
        self.assertGreater((ASSETS / "dashboard.css").stat().st_size, 10000)
        self.assertGreater((ASSETS / "dashboard.js").stat().st_size, 50000)

    def test_entrance_choreography_assets_are_present_and_motion_gated(self):
        css = (ASSETS / "dashboard.css").read_text(encoding="utf-8")
        script = (ASSETS / "dashboard.js").read_text(encoding="utf-8")
        template = (ASSETS / "template.html").read_text(encoding="utf-8")
        # 扁平设计：主数字为纯墨色，不再使用渐变文字或呼吸动画
        self.assertIn(".grad{color:var(--ink)}", css)
        self.assertNotIn("gradFlow", css)
        self.assertNotIn("background-clip:text", css)
        # 图表 <rect class="seg"> 与头部 .seg 胶囊同名：胶囊规则不得设置 SVG 几何属性
        pill = re.search(r"\n\.seg\{([^}]*)\}", css).group(1)
        properties = {decl.split(":", 1)[0].strip() for decl in pill.split(";") if ":" in decl}
        self.assertFalse(properties & {"width", "height", "x", "y", "rx", "ry"}, properties)
        self.assertIn("rect.seg{", css)
        # 趋势柱错峰生长：JS 按序封顶延迟 + inline animation-delay，不动全局 grow
        self.assertIn("const barStagger=motionDisabled()||document.documentElement.dataset.motion==='low'?0:Math.min(i*28,260);", script)
        self.assertIn("style=\"animation-delay:'+barStagger+'ms\"", script)
        # 标题使用纯墨色
        self.assertIn("h1{font-size:17px;margin:0;font-weight:650;letter-spacing:-.01em;color:var(--ink)}", css)
        # motion 档位击杀：off 全局禁、low 关呼吸+错峰归零；reduced-motion 由全局通配击杀覆盖
        self.assertIn("@media(prefers-reduced-motion:reduce){html{scroll-behavior:auto!important}*,*::before,*::after{animation:none!important", css)
        # 模板侧：主数字挂渐变类，柱状图容器存在
        self.assertIn('<span class=grad id=k-total></span>', template)

    def test_dashboard_language_is_chinese_first_and_privacy_isolated(self):
        template = report_dashboard._TEMPLATE
        script = (ASSETS / "dashboard.js").read_text(encoding="utf-8")
        source_template = (ASSETS / "template.html").read_text(encoding="utf-8")

        self.assertIn("<html lang=__LANG__>", source_template)
        self.assertIn("__HEAD_META__", source_template)
        self.assertIn("<html lang=__LANG__>", template)
        default_html = report_dashboard.render_dashboard({"v": 1, "s": [], "d": {}})
        self.assertIn("<html lang=zh-CN>", default_html)
        self.assertNotIn("__HEAD_META__", default_html)
        self.assertNotIn("lingxi-fur.github.io", default_html)
        self.assertNotIn("property=\"og:", default_html)
        english = report_dashboard.render_dashboard({"v": 1, "s": [], "d": {}}, language="en")
        self.assertIn("<html lang=en>", english)
        self.assertNotIn("__LANG__", english)
        self.assertNotIn("__HEAD_META__", english)
        with self.assertRaisesRegex(ValueError, "dashboard language"):
            report_dashboard.render_dashboard({}, language="en onload=alert(1)")
        self.assertIn("else if(l==='en')document.documentElement.lang='en'", source_template)
        self.assertIn("<title>Token Usage Dashboard</title>", source_template)
        self.assertIn("id=lang-btn type=button data-i18n-skip", source_template)
        self.assertIn("const I18N_EXACT = Object.freeze({", script)
        self.assertIn("const I18N_REPLACEMENTS = Object.freeze([", script)
        self.assertIn("new MutationObserver", script)
        self.assertIn("localStorage.setItem('tk-lang',dashboardLanguage)", script)
        self.assertIn("language==='zh'?'zh':'en'", script)
        self.assertIn("document.documentElement.lang=dashboardLanguage==='zh'?'zh-CN':'en'", script)
        self.assertIn("document.title=dashboardLanguage==='zh'?'Token 用量 Dashboard':'Token Usage Dashboard'", script)
        self.assertIn("function toggleLanguage()", script)
        self.assertIn("render();\n  applyLanguage(next);", script)

        view_start = script.index("function viewParams()")
        view_end = script.index("\nfunction viewURL()", view_start)
        self.assertNotIn("lang", script[view_start:view_end])
        self.assertNotIn("tk-lang", script[view_start:view_end])
        self.assertNotIn("Project-", script[script.index("function applyLanguage("):script.index("const state =")])
        self.assertNotIn("Session-", script[script.index("function applyLanguage("):script.index("const state =")])
        self.assertNotIn("Cumulative growth stage", script)
        self.assertIn("cumulative Tokens", script)
        self.assertIn("Static offline snapshot", script)
        self.assertIn("Token Usage", template)
        self.assertIn("Switch theme", template)

        payload = {
            "models": ["model-a", "model-b"],
            "day_details": {
                "2026-07-01": {
                    "model": "model-a",
                    "session": "session-a",
                    "repeated": ["model-a", "session-a", "model-a"],
                },
            },
            "literal": "§already-prefixed",
        }
        wire = dashboard_wire.encode_payload(payload)
        self.assertEqual(1, wire["v"])
        self.assertEqual(payload, dashboard_wire.decode_payload(wire))
        compact = json.dumps(wire, ensure_ascii=False, separators=(",", ":"))
        plain = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        self.assertLess(len(compact), len(plain) + 80)

    @mock.patch("tokens_cli.dashboard_payload.readers.build_session_index", return_value={})
    @mock.patch("tokens_cli.dashboard_payload.readers.session_title", return_value="")
    @mock.patch("tokens_cli.dashboard_payload.readers.load_session_summaries", return_value={})
    @mock.patch("tokens_cli.dashboard_payload.quota.scan_rate_limits", return_value={})
    def test_single_pass_payload_matches_facade(self, _scan, _summaries, _title, _index):
        # Both entry points must see the same instant and no local quota history.
        now = datetime(2026, 7, 2, 12, 0, tzinfo=timezone.utc)
        records = self.synthetic_records()
        direct = tokens_cli.dashboard_payload.build_payload(
            records,
            since="2026-07-01",
            until="2026-07-02",
            sources=["claude"],
            generated_at=now,
        )
        facade = report_dashboard.build_payload(
            records,
            since="2026-07-01",
            until="2026-07-02",
            sources=["claude"],
            generated_at=now,
        )
        self.assertEqual(direct, facade)

    @mock.patch("tokens_cli.dashboard_payload.readers.build_session_index")
    @mock.patch("tokens_cli.dashboard_payload.readers.session_title")
    @mock.patch("tokens_cli.dashboard_payload.readers.load_session_summaries")
    def test_anonymized_payload_replaces_identifiers_without_reading_titles(
            self, summaries, title, index):
        records = self.sensitive_records()
        payload = report_dashboard.build_payload(
            records,
            since="2026-07-01",
            until="2026-07-02",
            sources=["claude"],
            anonymize=True,
        )
        serialized = json.dumps(payload, ensure_ascii=False)
        for sensitive in (
            "/synthetic/private-project",
            "private-project",
            "synthetic-session-sensitive",
            "secret sidecar summary",
            "secret first prompt",
        ):
            self.assertNotIn(sensitive, serialized)
        summaries.assert_not_called()
        title.assert_not_called()
        index.assert_not_called()
        self.assertTrue(payload["anonymized"])

        project_ids = {item[2] for item in payload["top_cwds"]}
        project_flow_ids = {
            item[1]
            for day in payload["day_details"].values()
            for item in day["flow"]["project_model"]
        }
        self.assertEqual(2, len(project_ids))
        self.assertEqual(project_ids, project_flow_ids)
        self.assertTrue(all(item.startswith("Project-") for item in project_ids))

        session_ids = {
            item[2]
            for day in payload["day_details"].values()
            for item in day["flow"]["model_session"]
        }
        self.assertEqual(session_ids, set(payload["session_series"]))
        self.assertTrue(all(item.startswith("Session-") for item in session_ids))
        for day in payload["day_details"].values():
            for item in day["top_sessions"]:
                self.assertEqual(item[0], item[2])

        day = payload["day_details"]["2026-07-01"]
        self.assertIn(next(item for item in project_ids if item in {row[2] for row in day["top_cwds"]}), project_ids)
        self.assertIn(next(item for item in session_ids if item in {row[2] for row in day["top_sessions"]}), session_ids)
        repeated = next(values for sid, values in payload["session_series"].items() if len(values) == 2)
        self.assertEqual([100, 50], repeated)

    @mock.patch("tokens_cli.dashboard_payload.readers.build_session_index", return_value={})
    @mock.patch("tokens_cli.dashboard_payload.readers.session_title", return_value="")
    @mock.patch("tokens_cli.dashboard_payload.readers.load_session_summaries", return_value={})
    def test_anonymized_payload_preserves_numeric_aggregates(self, _summaries, _title, _index):
        records = self.sensitive_records()
        raw = report_dashboard.build_payload(records)
        anonymized = report_dashboard.build_payload(records, anonymize=True)
        for key in (
            "source", "range", "models", "pretty", "colors", "cache_read",
            "hourly", "block", "n_cwds", "n_sessions", "max_turns",
            "achievement_stats", "provenance", "reuse", "day", "week", "month",
        ):
            self.assertEqual(raw[key], anonymized[key], key)
        self.assertNotEqual(raw["snapshot"]["id"], anonymized["snapshot"]["id"])
        for key in ("snapshot_schema", "metric_schema", "timezone", "coverage"):
            self.assertEqual(raw["snapshot"][key], anonymized["snapshot"][key], key)
        self.assertFalse(raw["anonymized"])

    def test_anonymized_payload_keeps_missing_identifiers_missing(self):
        records = [{
            "source": "codex", "ts": "2026-07-01T01:00:00+08:00",
            "date": "2026-07-01", "model": "model-a", "input": 1,
            "output": 2, "cache_read": 0, "cache_write": 0, "total": 3,
        }]
        payload = report_dashboard.build_payload(records, anonymize=True)
        self.assertEqual([], payload["top_cwds"])
        self.assertEqual({}, payload["session_series"])
        day = payload["day_details"]["2026-07-01"]
        self.assertEqual([], day["top_sessions"])
        self.assertEqual({"project_model": [], "model_session": []}, day["flow"])

    def test_anonymized_builder_facade_matches_with_fixed_key(self):
        records = self.synthetic_records()
        with mock.patch("tokens_cli.dashboard_payload.secrets.token_bytes", return_value=b"k" * 32):
            direct = tokens_cli.dashboard_payload.build_payload(records, anonymize=True)
        with mock.patch("tokens_cli.dashboard_payload.secrets.token_bytes", return_value=b"k" * 32):
            facade = report_dashboard.build_payload(records, anonymize=True)
        self.assertEqual(direct, facade)

    def test_template_replaces_legacy_city_and_orbit_with_flow(self):
        template = report_dashboard._TEMPLATE
        for legacy in (
            "Token 城市", "Token City", "renderCity", "city-shell",
            "Token 轨道", "renderOrbit", "orbit-shell", ".orbit-",
            "data-module=orbit", "section-orbit",
        ):
            self.assertNotIn(legacy, template)
        self.assertIn("Token 流光图", template)
        self.assertIn("renderFlow", template)
        self.assertRegex(template, r"data-module=flow\b")
        self.assertIn("显示模块", template)
        self.assertRegex(template, r"data-mod=flow\b")

    def test_latest_backend_is_last_record_in_report_range(self):
        records = self.synthetic_records()
        records.append({
            **records[-1],
            "ts": "2026-07-03T10:00:00+08:00",
            "date": "2026-07-03",
            "model": "gpt-6-sol",
        })
        first = dashboard_payload.build_payload(
            records, since="2026-07-01", until="2026-07-02", anonymize=True,
        )
        all_days = dashboard_payload.build_payload(records, anonymize=True)
        self.assertEqual("model-b", first["range"]["latest_backend"])
        self.assertEqual("gpt-6-sol", all_days["range"]["latest_backend"])
        self.assertFalse(all_days["range"]["latest_backend_folded"])

    @mock.patch("tokens_cli.dashboard_payload.readers.build_session_index", return_value={})
    @mock.patch("tokens_cli.dashboard_payload.readers.session_title", return_value="")
    @mock.patch("tokens_cli.dashboard_payload.readers.load_session_summaries", return_value={})
    def test_build_payload_has_flow_and_basic_fields(self, _summaries, _title, _index):
        payload = report_dashboard.build_payload(
            self.synthetic_records(),
            since="2026-07-01",
            until="2026-07-02",
            sources=["claude"],
        )
        for key in (
            "generated", "calendar_day", "snapshot", "source", "range", "models", "colors", "hourly",
            "day_details", "top_cwds", "session_series",
            "reuse", "day", "week", "month", "provenance", "achievement_stats",
            "achievement_daily", "request_models",
        ):
            self.assertIn(key, payload)
        self.assertEqual(["claude"], payload["source"])
        reuse = payload["reuse"]["day"]
        self.assertEqual(300, sum(sum(parts) for _, models in reuse for parts in models.values()))
        self.assertIn("model-a", reuse[0][1])
        self.assertIn("model-b", reuse[1][1])
        self.assertEqual(300, sum(row["total"] for row in payload["day"]))

    def test_payload_quota_block_is_scoped_validated_and_private(self):
        now = datetime(2026, 7, 2, 12, 0, tzinfo=timezone.utc)
        scan = {
            "claude_events": [],
            "codex_snapshots": [{
                "observed_at": now.timestamp(), "plan_type": "plus",
                "limit_id": "codex", "limit_name": None, "window_minutes": 300,
                "used_percent": 42.0,
                "resets_at": now.timestamp() + 3600,
            }],
            "claude_files": 0, "codex_files": 1, "parsed_files": 1,
        }
        with mock.patch.object(dashboard_payload.quota, "scan_rate_limits",
                               return_value=scan):
            payload = report_dashboard.build_payload(
                self.synthetic_records(), since="2026-07-01", until="2026-07-02",
                sources=["codex"], generated_at=now)
            none_payload = report_dashboard.build_payload(
                self.synthetic_records(), since="2026-07-01", until="2026-07-02",
                sources=["opencode"], generated_at=now)
            demo_payload = report_dashboard.build_payload(
                self.synthetic_records(), since="2026-07-01", until="2026-07-02",
                sources=["codex"], generated_at=now, include_quota=False)
            anonymized = report_dashboard.build_payload(
                self.synthetic_records(), since="2026-07-01", until="2026-07-02",
                sources=["codex"], generated_at=now, anonymize=True)
        self.assertIsNotNone(payload["quota"])
        self.assertEqual(1, len(payload["quota"]["codex"]))
        self.assertEqual("5h", payload["quota"]["codex"][0]["window"])
        self.assertIsNone(payload["quota"]["claude"])
        live_snapshot._quota_shape(payload["quota"], ["codex"],
                                   live_snapshot._timezone())
        self.assertIsNone(none_payload["quota"])
        self.assertIsNone(demo_payload["quota"])
        serialized = json.dumps(anonymized, ensure_ascii=False)
        self.assertNotIn("/synthetic/long-running-project-alpha", serialized)
        self.assertNotIn("synthetic-session-a", serialized)
        self.assertIn("quota", anonymized)
        self.assertEqual(2, len(payload["top_cwds"]))
        self.assertEqual({"model-a": 100}, payload["top_cwds"][1][3])
        day_one = payload["day_details"]["2026-07-01"]
        day_two = payload["day_details"]["2026-07-02"]
        self.assertEqual({"model-a": 100}, day_one["top_sessions"][0][3])
        self.assertEqual({"model-b": 200}, day_two["top_sessions"][0][3])
        self.assertEqual({"session-a", "session-b"}, set(payload["session_series"]))
        self.assertEqual(
            {
                ("/synthetic/project-a", "model-a", 100),
                ("/synthetic/project-b", "model-b", 200),
            },
            {
                (row[1], row[2], row[3])
                for day in payload["day_details"].values()
                for row in day["flow"]["project_model"]
            },
        )
        self.assertEqual(
            {
                ("model-a", "session-a", 100),
                ("model-b", "session-b", 200),
            },
            {
                (row[0], row[2], row[3])
                for day in payload["day_details"].values()
                for row in day["flow"]["model_session"]
            },
        )
        self.assertIn("flow", day_one)
        self.assertEqual(
            [
                {
                    "day": "2026-07-01", "input": 70, "output": 20,
                    "cache_write": 0, "sources": {"claude": 100}, "max_turns": 1,
                },
                {
                    "day": "2026-07-02", "input": 120, "output": 60,
                    "cache_write": 0, "sources": {"claude": 200}, "max_turns": 1,
                },
            ],
            payload["achievement_daily"],
        )
        self.assertEqual(1, payload["snapshot"]["snapshot_schema"])
        self.assertEqual(1, payload["snapshot"]["metric_schema"])
        self.assertEqual(config.timezone_name(), payload["snapshot"]["timezone"])
        self.assertEqual(
            {"first_day": "2026-07-01", "last_day": "2026-07-02"},
            payload["snapshot"]["coverage"],
        )
        self.assertRegex(payload["snapshot"]["id"], r"^[0-9a-f]{24}$")

    @mock.patch("tokens_cli.dashboard_payload.readers.build_session_index", return_value={})
    @mock.patch("tokens_cli.dashboard_payload.readers.session_title", return_value="")
    @mock.patch("tokens_cli.dashboard_payload.readers.load_session_summaries", return_value={})
    @mock.patch("tokens_cli.dashboard_payload.quota.scan_rate_limits", return_value={})
    def test_snapshot_identity_is_deterministic_and_identity_free(
            self, _scan, _summaries, _title, _index):
        # Vary the report clock without introducing a live quota observation.
        records = self.sensitive_records()
        with mock.patch("tokens_cli.dashboard_payload.datetime") as clock:
            clock.now.side_effect = [
                datetime(2026, 7, 10, 10, 0, tzinfo=tokens_cli.dashboard_payload.config.TZ),
                datetime(2026, 7, 11, 10, 0, tzinfo=tokens_cli.dashboard_payload.config.TZ),
            ]
            first = report_dashboard.build_payload(records, sources=["claude"])
            second = report_dashboard.build_payload(records, sources=["claude"])
        self.assertNotEqual(first["generated"], second["generated"])
        self.assertEqual("2026-07-10", first["calendar_day"])
        self.assertEqual("2026-07-11", second["calendar_day"])
        self.assertEqual(first["snapshot"]["id"], second["snapshot"]["id"])

        changed = [dict(item) for item in records]
        changed[0]["total"] += 1
        changed_payload = report_dashboard.build_payload(changed, sources=["claude"])
        self.assertNotEqual(first["snapshot"]["id"], changed_payload["snapshot"]["id"])

        added_turn = [dict(item) for item in records]
        added_turn.append({
            **added_turn[0],
            "ts": "2026-07-01T11:00:00+08:00",
            "total": 0,
            "input": 0,
            "output": 0,
            "cache_read": 0,
            "cache_write": 0,
        })
        turns_payload = report_dashboard.build_payload(added_turn, sources=["claude"])
        self.assertNotEqual(first["snapshot"]["id"], turns_payload["snapshot"]["id"])

        changed_entities = [dict(item) for item in records]
        changed_entities[0]["cwd"] = "/synthetic/changed-project"
        changed_entities[0]["session"] = "synthetic-session-changed"
        entities_payload = report_dashboard.build_payload(
            changed_entities,
            sources=["claude"],
        )
        self.assertNotEqual(
            first["snapshot"]["id"],
            entities_payload["snapshot"]["id"],
        )

        snapshot = json.dumps(first["snapshot"], ensure_ascii=False)
        for sensitive in (
            "/synthetic/private-project",
            "synthetic-session-sensitive",
            "Project-",
            "Session-",
        ):
            self.assertNotIn(sensitive, snapshot)

    @mock.patch("tokens_cli.dashboard_payload.readers.build_session_index", return_value={})
    @mock.patch("tokens_cli.dashboard_payload.readers.session_title", return_value="")
    @mock.patch("tokens_cli.dashboard_payload.readers.load_session_summaries", return_value={})
    def test_session_series_covers_every_flow_session(self, _summaries, _title, _index):
        records = []
        for i in range(9):
            records.append({
                "source": "claude", "ts": f"2026-07-01T0{i}:00:00+08:00",
                "date": "2026-07-01", "model": "model-a", "input": 0,
                "output": 0, "cache_read": 0, "cache_write": 0,
                "total": 1000 - i, "session": f"session-{i}", "cwd": "/tmp/main",
            })
        payload = report_dashboard.build_payload(records)
        flow_ids = {
            item[2]
            for day in payload["day_details"].values()
            for item in day["flow"]["model_session"]
        }
        self.assertEqual(flow_ids, set(payload["session_series"]))
        self.assertEqual([992], payload["session_series"]["session-8"])

    def test_glass_shell_is_limited_to_chrome_and_degrades(self):
        css = (Path(report_dashboard.__file__).parent / "dashboard_assets" / "dashboard.css").read_text(encoding="utf-8")
        css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
        template = report_dashboard._TEMPLATE
        # 默认暗色：无 URL 参数、无保存偏好时首帧即为暗色
        self.assertIn("(localStorage.getItem('tk-theme')||'dark')", template)
        self.assertIn("let saved='dark';try{saved=localStorage.getItem('tk-theme')||'dark';}", template)
        # backdrop-filter 只出现在白名单外壳选择器上（顶部栏、浮层、提示、#150 浮动 Dock 与 ⌘K 面板），常规数据卡片保持不透明
        rules = re.findall(r"([^{}]+)\{[^{}]*(?<!-webkit-)backdrop-filter:(?!none)[^{}]*\}", css)
        selectors = {sel.strip() for rule in rules for sel in rule.split(",")}
        self.assertLessEqual(
            selectors,
            {"header.topbar", ".popover", ".chart-tooltip", ".bento-glass-dock", ".tk-cmdk-modal", ".tk-cmdk-sheet"},
        )
        self.assertIn(".card{background:var(--surface);", css)
        # 光斑层：固定、置底、不接收指针；只用 transform 动画；减少动效时静止
        aurora = re.search(r"body::before\{[^}]*\}", css).group(0)
        for token in ("position:fixed", "z-index:-1", "pointer-events:none"):
            self.assertIn(token, aurora)
        keyframes = re.search(r"@keyframes aurora\{.*?\}\}", css).group(0)
        self.assertNotRegex(keyframes, r"(?:left|top|width|height|background)\s*:")
        self.assertIn("@media(prefers-reduced-motion:reduce){body::before{animation:none}}", css)
        # 降低透明度 / 不支持模糊时，外壳退回不透明表面
        self.assertIn("@media(prefers-reduced-transparency:reduce){", css)
        self.assertIn("@supports not ((backdrop-filter:blur(1px)) or (-webkit-backdrop-filter:blur(1px))){", css)
        # 渐变只用于描边/装饰，不用于文字
        self.assertNotIn("background-clip:text", css)
        self.assertIn("aria-controls=hud-body", template)

    def test_dark_theme_apple_tokens_parity_and_light_unchanged(self):
        css_raw = (ASSETS / "dashboard.css").read_text(encoding="utf-8")
        css = re.sub(r"/\*.*?\*/", "", css_raw, flags=re.S)

        def parse_vars(block):
            decls = {}
            for chunk in block.split(";"):
                chunk = chunk.strip()
                if not chunk or ":" not in chunk:
                    continue
                name, value = chunk.split(":", 1)
                name = name.strip()
                if name.startswith("--"):
                    decls[name] = value.strip()
            return decls

        light_match = re.search(r"(?:^|\n)\s*:root\s*\{([^}]*)\}", css)
        auto_dark_match = re.search(
            r"@media\s*\(\s*prefers-color-scheme\s*:\s*dark\s*\)\s*\{\s*:root:not\(\[data-theme=light\]\)\s*\{([^}]*)\}",
            css,
        )
        explicit_dark_match = re.search(
            r"(?:^|\n)\s*:root\[data-theme=dark\]\s*\{([^}]*)\}",
            css,
        )
        self.assertIsNotNone(light_match, "light :root block missing")
        self.assertIsNotNone(auto_dark_match, "prefers-color-scheme dark block missing")
        self.assertIsNotNone(explicit_dark_match, ":root[data-theme=dark] block missing")

        light_vars = parse_vars(light_match.group(1))
        auto_dark_vars = parse_vars(auto_dark_match.group(1))
        explicit_dark_vars = parse_vars(explicit_dark_match.group(1))

        # 1) 两处暗色变量块必须逐项完全一致
        self.assertEqual(auto_dark_vars, explicit_dark_vars)

        # 2) 暗色中性灰阶、主色、状态色、毛玻璃与去装饰约束（Spec 1.2–1.4）
        expected_dark_subset = {
            "--bg-page": "#000000",
            "--bg-surface": "#1C1C1E",
            "--bg-surface-alt": "#2C2C2E",
            "--bg": "#000000",
            "--surface": "#1C1C1E",
            "--surface-2": "#2C2C2E",
            "--ink": "#F5F5F7",
            "--muted": "#98989D",
            "--faint": "#8E8E93",
            "--border": "rgba(84,84,88,.58)",
            "--border-2": "rgba(84,84,88,.85)",
            "--accent": "#0A84FF",
            "--accent-2": "#0A84FF",
            "--accent-solid": "#0A84FF",
            "--accent-soft": "rgba(10,132,255,.14)",
            "--track": "#3A3A3C",
            "--good": "#30D158",
            "--bad": "#FF453A",
            "--shadow": "none",
            "--chrome": "rgba(28,28,30,.72)",
            "--chrome-brd": "rgba(255,255,255,.12)",
            "--chrome-blur": "blur(20px) saturate(180%)",
            "--aurora-a": "transparent",
            "--aurora-b": "transparent",
            "--aurora-c": "transparent",
            "--ring": "#0A84FF",
        }
        for key, expected in expected_dark_subset.items():
            self.assertEqual(expected, explicit_dark_vars.get(key), key)
        self.assertNotIn("gradient(", explicit_dark_vars["--ring"])
        self.assertNotIn("122,162,247", explicit_dark_vars["--shadow-lift"])

        # 3) 柔和浅色变量块对齐 Spec 1.2–1.4（零大面积 #FFFFFF，零 monospace）
        expected_light_subset = {
            "--bg-page": "#E8E8ED",
            "--bg-surface": "#F6F6F8",
            "--bg-surface-alt": "#E2E2E8",
            "--bg-elevated": "#F8F8FA",
            "--fill-control": "#FAFAFC",
            "--bg": "#E8E8ED",
            "--surface": "#F6F6F8",
            "--surface-2": "#E2E2E8",
            "--ink": "#1D1D1F",
            "--muted": "#5A5A5F",
            "--faint": "#5A5A5F",
            "--accent": "#0066CC",
            "--accent-2": "#0066CC",
            "--accent-solid": "#0066CC",
            "--good": "#1D7E36",
            "--bad": "#C91224",
            "--font-mono": "var(--font-sans)",
        }
        for key, expected in expected_light_subset.items():
            self.assertEqual(expected, light_vars.get(key), key)
        self.assertNotIn("monospace", css_raw.lower())

        # 4) 底部暗色组件覆写块在自动暗色与手动暗色两处保持逐条一致
        tail_marker = "/* ===== 暗色模式苹果中性灰阶与材质收口（浅色模式不触动） ===== */"
        self.assertIn(tail_marker, css_raw)
        tail = css_raw.split(tail_marker, 1)[1].strip()
        media_end = tail.find("\n}")
        self.assertGreater(media_end, 0)
        auto_overrides = tail[:media_end].split("{", 1)[1].strip()
        explicit_overrides = tail[media_end + 2:].strip()
        norm = lambda s: re.sub(r"\s+", " ", s.replace(":root:not([data-theme=light])", ":root[data-theme=dark]")).strip()
        self.assertEqual(norm(auto_overrides), norm(explicit_overrides))
        for snippet in (
            ":root[data-theme=dark] .passport{background:var(--surface);color:var(--ink);",
            ":root[data-theme=dark] .hud::before{background:none}",
            ":root[data-theme=dark] .kpi.is-primary::before,",
            ":root[data-theme=dark] .badge.tier-prismatic.on .ring{background:var(--surface-2);border-color:var(--accent)}",
            ":root[data-theme=dark] .almanac-modal{background:rgba(0,0,0,.72)}",
            ":root[data-theme=dark] .mode-explore{--mode-color:#BF5AF2}",
            ":root[data-theme=dark] .signal-hot{filter:brightness(1.12)!important}",
            ":root[data-theme=dark] .signal-related{filter:brightness(1.08)!important}",
        ):
            self.assertIn(snippet, explicit_overrides)

        js_raw = (ASSETS / "dashboard.js").read_text(encoding="utf-8")
        self.assertIn(
            "TCOL=darkTheme?{bronze:'#AC8E68',silver:'#98989D',gold:'#FF9F0A',prismatic:'#0A84FF'}",
            js_raw,
        )
        self.assertIn(
            "['project','reuse','flow','almanac','badges','cost'].forEach",
            js_raw,
        )

    def test_template_filters_flow_and_keeps_mobile_targets_and_status_cases(self):
        template = report_dashboard._TEMPLATE
        self.assertIn("state.models.has(x[2])", template)
        self.assertIn("state.models.has(x[0])", template)
        self.assertIn("class=dest-usage", template)
        self.assertIn("class=dest-toolbar", template)
        self.assertIn('data-dest-view="cards"', template)
        self.assertIn('data-dest-view="table"', template)
        self.assertIn(".tl-item,.chip,#tabs button{min-height:44px}", template)
        self.assertIn(".trend-legend{flex-wrap:nowrap;overflow-x:auto", template)
        # 弱化文字仍需在各自主题表面达到 WCAG AA（≥4.5:1）
        def luminance(hex_color):
            channels = [int(hex_color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
            linear = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
            return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]
        def contrast(a, b):
            hi, lo = sorted((luminance(a), luminance(b)), reverse=True)
            return (hi + 0.05) / (lo + 0.05)
        # 柔和浅色（Spec 1.2）：底/表面都不是纯白，暗色为苹果中性灰阶
        self.assertIn("--bg:#E8E8ED; --surface:#F6F6F8; --surface-2:#E2E2E8;", template)
        self.assertIn("--bg:#000000; --surface:#1C1C1E; --surface-2:#2C2C2E;", template)
        self.assertLess(luminance("#F6F6F8"), 0.94)
        for ink in ("#1D1D1F", "#5A5A5F", "#0066CC"):
            for surface in ("#E8E8ED", "#F6F6F8"):
                self.assertGreaterEqual(contrast(ink, surface), 4.5, (ink, surface))
        for ink in ("#F5F5F7", "#98989D"):
            for surface in ("#000000", "#1C1C1E", "#2C2C2E"):
                self.assertGreaterEqual(contrast(ink, surface), 4.5, (ink, surface))
        for ink in ("#8E8E93", "#0A84FF"):
            for surface in ("#000000", "#1C1C1E"):
                self.assertGreaterEqual(contrast(ink, surface), 4.5, (ink, surface))
            self.assertGreaterEqual(contrast(ink, "#2C2C2E"), 3.0, (ink, "#2C2C2E"))
        self.assertIn("--faint:#5A5A5F", template)
        self.assertIn("--faint:#8E8E93", template)
        self.assertIn("dest-viewswitch", template)
        self.assertIn("project_model", template)
        self.assertIn("model_session", template)
        self.assertIn("dest-filter-note", template)
        self.assertIn("signalActions(signal)", template)
        self.assertIn("openReplay(signal.id,signal.label)", template)
        self.assertIn("@media(prefers-reduced-motion:reduce)", template)
        self.assertIn(":root[data-motion=low] .trail-destination{animation:none!important}", template)
        self.assertIn("[id^=section-]{scroll-margin-top:112px}", template)
        self.assertIn(".probe{position:sticky;top:64px", template)
        self.assertIn("if(avg===0){if(last>0)", template)
        self.assertIn("本期与此前均值均为 0", template)
        self.assertIn("last/avg-1", template)
        self.assertIn("const W=1040,H=340,padL=56,padR=18,padT=34", template)
        self.assertIn("function barAnnotationLayout(barTop,compareTop)", template)
        self.assertIn("delta:Math.max(9,compareTop-21)", template)
        self.assertIn("y=\"'+annotation.peak.toFixed(1)+'\"", template)
        self.assertIn("y=\"'+annotation.value.toFixed(1)+'\"", template)
        self.assertIn("y=\"'+annotation.delta.toFixed(1)+'\"", template)
        self.assertIn("id=compare-btn type=button aria-pressed=false", template)
        self.assertIn("compare.setAttribute('aria-pressed',String(state.compare))", template)

    def test_flow_renderer_does_not_shadow_shared_sum_helper(self):
        script = (ASSETS / "dashboard.js").read_text(encoding="utf-8")
        start = script.index("function renderFlow()")
        end = script.index("\nfunction ", start + 1)
        render_flow = script[start:end]
        self.assertEqual(1, script.count("const sumBy="))
        self.assertIn("computeDestinations()", render_flow)
        self.assertIn("destModelChip(", render_flow)
        self.assertIn("destProjectRow(", render_flow)
        self.assertIn("destSessionCard(", render_flow)
        self.assertNotIn("const sumBy=", render_flow)

    def test_lazy_renderers_fail_visibly_and_can_retry(self):
        script = (ASSETS / "dashboard.js").read_text(encoding="utf-8")
        css = (ASSETS / "dashboard.css").read_text(encoding="utf-8")
        template = (ASSETS / "template.html").read_text(encoding="utf-8")
        self.assertIn("function renderCaliberNotes()", script)
        self.assertIn("const CALIBER_NOTES=Object.freeze({", script)
        self.assertIn("['caliber-cache','cache'],['caliber-ledger','ledger'],['caliber-block','block']", script)
        self.assertIn("block:'Six hourly buckets ending at generation time", script)
        self.assertIn("DATA.snapshot?.timezone", script)
        self.assertIn("id=caliber-cache", template)
        self.assertIn("id=caliber-ledger", template)
        self.assertIn("id=caliber-block", template)
        self.assertIn("近 6 个小时桶，非计费窗口", template)
        self.assertNotIn("近 5 小时", template)
        start = script.index("function renderLazy(")
        end = script.index("\nfunction refreshThemeVisuals", start)
        render_lazy = script[start:end]

        self.assertIn("try{", render_lazy)
        self.assertIn("catch(error){", render_lazy)
        self.assertIn("showLazyError(card,name)", render_lazy)
        self.assertIn("data-lazy-retry", script)
        self.assertIn("const ok=renderLazy(name,true)", script)
        self.assertIn("target.focus({preventScroll:true})", script)
        self.assertIn("requestAnimationFrame(()=>", script)
        self.assertIn("lazyState[name]?.status==='ready'", script)
        self.assertIn("lazyState[name]?.status==='error'", script)
        self.assertIn(".lazy-error-state [data-lazy-retry]", script)
        self.assertIn("?.focus({preventScroll:true})", script)
        self.assertIn("dirty:false,rendered:true,error:false,status:'ready'", render_lazy)
        self.assertIn("dirty:true,rendered:false,error:true,status:'error'", render_lazy)
        self.assertLess(
            render_lazy.index("LAZY_RENDERERS[name]()"),
            render_lazy.index("dirty:false,rendered:true"),
        )
        self.assertNotIn("error.message", render_lazy)
        self.assertNotIn("error.stack", render_lazy)
        self.assertIn("function ensureLazyPlaceholder(card)", script)
        self.assertGreaterEqual(script.count("ensureLazyPlaceholder(card)"), 3)
        self.assertIn("'Loads when scrolled into view':'进入视野后加载'", script)
        self.assertIn(".lazy-placeholder{", css)
        self.assertIn(".lazy-pending .lazy-placeholder{display:grid}", css)
        self.assertNotIn('.lazy-pending::after{content:"进入视野后加载"', css)
        self.assertIn(".lazy-error{", css)
        self.assertIn(".lazy-error-state{", css)
        self.assertIn(".dest-usage{", css)

    def test_flow_region_and_full_titles_are_accessible_and_localized(self):
        script = (ASSETS / "dashboard.js").read_text(encoding="utf-8")
        css = (ASSETS / "dashboard.css").read_text(encoding="utf-8")
        template = (ASSETS / "template.html").read_text(encoding="utf-8")

        self.assertIn("class=dest-grid id=flow-map", template)
        self.assertIn(
            "class=dest-legend role=group aria-label=\"'+esc('模型图例，点击聚焦会话')+'\"",
            script,
        )
        self.assertIn("role=group aria-label=\"'+esc('视图切换')+'\"", script)
        self.assertIn(".dest-usage{", css)
        self.assertIn("'点击 Pin 到 Signal Dock':'Click to Pin in Signal Dock'", script)
        self.assertIn("'0 条流光链路':'0 flow links'", script)
        self.assertIn(
            "'Token 流光图，可横向滚动':'Token Flow; horizontally scrollable'",
            script,
        )
        self.assertIn(
            "[/^(.+) · 悬停 Peek · 点击 Pin 信号$/,(_,label)=>"
            "`${label} · Hover to Peek · Click to Pin`]",
            script,
        )
        self.assertNotIn("[' Token',' Tokens']", script)

    def test_command_palette_renders_untrusted_model_names_as_text(self):
        script = (ASSETS / "dashboard.js").read_text(encoding="utf-8")
        start = script.index("function renderPalette(q)")
        end = script.index("\nfunction runPalette", start)
        render_palette = script[start:end]

        self.assertIn("ul.replaceChildren()", render_palette)
        self.assertIn("document.createTextNode(a.t)", render_palette)
        self.assertIn("icon.textContent=a.ic", render_palette)
        self.assertIn("key.textContent=a.k", render_palette)
        self.assertNotIn("innerHTML", render_palette)

    def test_module_preferences_migrate_city_and_orbit_to_flow(self):
        template = report_dashboard._TEMPLATE
        self.assertIn("flow:true", template)
        self.assertIn("hasOwnProperty.call(m,'orbit')", template)
        self.assertIn("hasOwnProperty.call(m,'city')", template)
        self.assertIn("m.flow=legacy", template)
        self.assertIn("delete m.orbit;delete m.city", template)
        self.assertIn("'orbit':()=>scrollToSection('section-flow')", template)
        self.assertIn("'city':()=>scrollToSection('section-flow')", template)

    @mock.patch("tokens_cli.dashboard_payload.readers.build_session_index", return_value={})
    @mock.patch("tokens_cli.dashboard_payload.readers.session_title", return_value="")
    @mock.patch("tokens_cli.dashboard_payload.readers.load_session_summaries", return_value={})
    def test_generated_html_embeds_data_and_has_unique_key_ids(self, _summaries, _title, _index):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(report_dashboard.config, "OUT_DIR", tmp):
                path = Path(report_dashboard.write_dashboard(
                    self.synthetic_records(),
                    since="2026-07-01",
                    until="2026-07-02",
                    sources=["claude"],
                ))
            html = path.read_text(encoding="utf-8")
            if os.name != "nt":
                self.assertEqual(0o600, stat.S_IMODE(path.stat().st_mode))
        self.assertNotIn("__DATA__", html)
        self.assertNotIn("__LIVE__", html)
        self.assertIn("const WIRE = {", html)
        self.assertIn("const LIVE = {", html)
        self.assertIn("let DATA = decodeWire(WIRE)", html)
        self.assertEqual("dashboard.html", path.name)
        ids = re.findall(r"\bid\s*=\s*(?:\"([^\"]+)\"|'([^']+)'|([^\s>]+))", html)
        flat_ids = [next(part for part in match if part) for match in ids]
        for key_id in (
            "section-dock", "section-overview", "section-trend", "section-rhythm",
            "section-flow", "section-reuse", "section-achievements", "section-top", "flow-map",
            "flow-panel", "flow-stats", "flow-save", "status-pulse", "view-capsule",
            "view-pop", "view-copy", "view-reset", "help-modal", "help-close",
            "share-modal", "share-close", "ach-modal", "ach-title", "ach-x",
            "trail-open", "data-trail", "trail-title", "trail-back",
            "trail-close", "trail-steps", "trail-body", "trail-status",
        ):
            self.assertEqual(1, flat_ids.count(key_id), key_id)

    @mock.patch("tokens_cli.dashboard_payload.readers.build_session_index")
    @mock.patch("tokens_cli.dashboard_payload.readers.load_session_summaries")
    def test_demo_payload_uses_supplied_titles_without_local_session_reads(
            self, summaries, session_index):
        generated_at = datetime.fromisoformat("2026-07-02T12:00:00+08:00")
        titles = {"session-a": "Synthetic planning session"}
        payload = report_dashboard.build_payload(
            self.synthetic_records(),
            generated_at=generated_at,
            session_titles=titles,
        )
        summaries.assert_not_called()
        session_index.assert_not_called()
        self.assertEqual("2026-07-02 12:00", payload["generated"])
        self.assertEqual(
            "Synthetic planning session",
            payload["day_details"]["2026-07-01"]["sessions"][0][0],
        )

    def test_demo_filename_is_separate_and_cannot_escape_output_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(report_dashboard.config, "OUT_DIR", tmp):
                path = Path(report_dashboard.write_dashboard(
                    self.synthetic_records(),
                    filename="dashboard-demo.html",
                    session_titles={},
                    demo=True,
                ))
                self.assertEqual("dashboard-demo.html", path.name)
                self.assertEqual(Path(tmp), path.parent)
                html = path.read_text(encoding="utf-8")
                self.assertIn("const IS_DEMO = true", html)
                self.assertIn("Synthetic Demo", html)
                with self.assertRaises(ValueError):
                    report_dashboard.write_dashboard(
                        self.synthetic_records(),
                        filename="../dashboard.html",
                        session_titles={},
                    )

    def test_anonymized_html_uses_separate_filename_and_contains_no_raw_identifiers(self):
        records = self.sensitive_records()
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(report_dashboard.config, "OUT_DIR", tmp):
                path = Path(report_dashboard.write_dashboard(
                    records,
                    since="2026-07-01",
                    until="2026-07-02",
                    sources=["claude"],
                    anonymize=True,
                ))
            html = path.read_text(encoding="utf-8")
        self.assertEqual("dashboard-anonymized.html", path.name)
        for sensitive in (
            "/synthetic/private-project",
            "private-project",
            "synthetic-session-sensitive",
        ):
            self.assertNotIn(sensitive, html)
        self.assertIn("脱敏导出（标识已替换）", html)
        self.assertIn("Project-", html)
        self.assertIn("Session-", html)

    def test_anonymized_wire_round_trips_without_raw_identifiers(self):
        payload = report_dashboard.build_payload(self.sensitive_records(), anonymize=True)
        wire = dashboard_wire.encode_payload(payload)
        decoded = dashboard_wire.decode_payload(wire)
        self.assertEqual(payload, decoded)
        serialized = json.dumps(wire, ensure_ascii=False)
        self.assertNotIn("private-project", serialized)
        self.assertNotIn("synthetic-session-sensitive", serialized)

    def test_view_links_help_and_flow_export_are_self_contained(self):
        template = report_dashboard._TEMPLATE
        self.assertIn("function viewParams()", template)
        self.assertIn("function portableViewURL()", template)
        self.assertIn("location.protocol!=='file:'", template)
        self.assertIn("location.pathname.split('/').pop()", template)
        self.assertIn("copyText(portableViewURL())", template)
        self.assertIn("function restoreViewFromURL()", template)
        self.assertIn("window.addEventListener('popstate'", template)
        self.assertIn("navigator.clipboard&&window.isSecureContext", template)
        self.assertIn("document.execCommand('copy')", template)
        self.assertIn("p.set('gran',state.gran)", template)
        self.assertIn("p.append('model',m)", template)
        self.assertIn("p.set('focus'", template)
        self.assertNotIn("p.set('cwd'", template)
        self.assertNotIn("p.set('session'", template)
        self.assertIn("else if(e.key==='?') openHelp()", template)
        self.assertIn("查看快捷键与交互说明", template)
        self.assertIn("function saveFlowSVG()", template)
        self.assertIn('<svg xmlns="http://www.w3.org/2000/svg"', template)
        self.assertIn("themeToken('--bg','#000000'):'#ffffff'", template)
        self.assertIn("let barCursor=0", template)
        self.assertIn('role="button" aria-label="\'+esc(aria+', template)
        self.assertIn("e.key==='ArrowRight'||e.key==='ArrowLeft'", template)
        self.assertIn("id=filter-ledger", template)
        self.assertIn("id=filter-undo", template)
        self.assertIn("let previousModels=null", template)
        self.assertIn("覆盖 <b>'+pct(selected,all)", template)
        self.assertIn("当前模型筛选构成", template)
        self.assertIn("dataSignalAttrs('session',it[2]||it[0],name,total,'top')", template)
        self.assertIn("if(el.matches('select,input,textarea,option'))return", template)
        self.assertIn("document.getElementById('replay-ecg').addEventListener('pointerdown'", template)
        self.assertIn("const days=DATA.day||[],total=sumBy(days,'total'),calls=sumBy(days,'calls')", template)
        self.assertIn("累计占比", template)
        self.assertIn("横轴为轮次，不代表真实耗时", template)
        self.assertIn('class="bar-focus"', template)
        self.assertIn(".bar-hit{fill:transparent;pointer-events:all}", template)
        self.assertIn("signalState.peek=null;signalState.pinnedSignal=null;signalState.compareHeld=false;previousModels=null;trailState.step='scope';trailState.reached=0;trailState.model=null;trailState.branch=null;trailState.destination=null;invalidateDerived();renderFilters();renderDataViews();announceViewChange('已恢复月度全景'", template)
        self.assertIn("modal.setAttribute('aria-hidden','false')", template)
        self.assertIn("role=dialog aria-modal=true aria-labelledby=replay-title", template)
        self.assertIn("scrub.max=String(s.length-1)", template)
        self.assertIn("drawECG(Number(e.target.value||0))", template)
        self.assertIn("box.onclick=e=>", template)
        self.assertIn("const period=scrubState.source==='keyboard'?scrubState.period||stack.dataset.period:stack.dataset.period", template)
        self.assertIn("else commitScrub(period,true)", template)
        self.assertIn("document.getElementById('replay-modal').addEventListener('keydown',e=>trapModalFocus(e,e.currentTarget))", template)
        self.assertIn("data-lazy=flow", template)
        self.assertIn("data-lazy=badges", template)
        self.assertIn("function initLazyRendering()", template)
        self.assertIn("rootMargin:'500px 0px'", template)
        self.assertIn("function renderDataViews()", template)
        self.assertIn("function memoDerived(key,build)", template)
        self.assertIn("document.body.dataset.signalDelegated", template)
        self.assertIn("function bindSignalLens()", template)
        self.assertIn("function motionDisabled()", template)
        self.assertIn("const reduce=window.matchMedia('(prefers-reduced-motion: reduce)').matches", template)
        self.assertIn("motionResizeT=setTimeout", template)
        self.assertIn("id=motion-select", template)
        self.assertIn("function defaultMotion()", template)
        self.assertIn("id=comet-canvas", template)
        self.assertIn("particles=Array.from({length:28}", template)
        self.assertNotIn("d.className='comet'", template)
        self.assertNotIn("active=e.target.closest('.card')", template)
        self.assertNotIn("perspective:1600px", template)
        self.assertIn("document.addEventListener('visibilitychange'", template)
        self.assertNotIn("clearInterval(_stripT)", template)
        self.assertIn("data-lazy=reuse", template)
        self.assertIn("function selectedReuseRows()", template)
        self.assertIn("function renderReuseRiver()", template)
        self.assertIn("Context Reuse River", template)
        self.assertIn("reuse:true", template)
        self.assertNotIn("data-lazy=fingerprint", template)
        self.assertNotIn("function fingerprintModelHours()", template)
        self.assertNotIn("function renderFingerprint()", template)
        self.assertNotIn("fingerprint-save", template)
        self.assertNotIn("Token 脉冲指纹", template)
        self.assertNotIn("fingerprint:true", template)
        self.assertNotIn("section-fingerprint", template)
        self.assertIn("clearFocus(true)", template)

    def test_achievement_archive_attribution_and_story_contracts(self):
        template = report_dashboard._TEMPLATE
        script = (ASSETS / "dashboard.js").read_text(encoding="utf-8")
        css = (ASSETS / "dashboard.css").read_text(encoding="utf-8")
        for marker in (
            "id=section-delta", "id=delta-list", "id=ach-copy",
            "单独打开完整成就册", "LOCAL ACHIEVEMENT ARCHIVE",
        ):
            self.assertIn(marker, template)
        for marker in (
            "function deltaWindowInfo(rows)", "function attributionFor(rows)",
            "function renderAttribution()", "renderTrendLegend();renderAttribution();",
            "function achievementStory(b)", "b.story=achievementStory(b)",
            "<strong class=ach-story data-i18n-skip>", "达成条件：", "function achievementSearchText(b)",
            "if(auxView==='achievements')p.set('view','achievements')",
            "tokensAuxView:'achievements'", "function syncAuxViewFromState()",
            "history.pushState({tokensAuxView:'achievements'}",
            "copyText(portableViewURL())",
        ):
            self.assertIn(marker, script)
        self.assertIn("masked?'隐藏':esc(achievementStoryText(b))", script)
        self.assertIn("masked?'???':esc(name)", script)
        self.assertIn(".delta-zero", css)
        self.assertIn(".ach-detail .ach-story", css)
        self.assertIn(".ach-bar .ghostbtn,.ach-bar .ach-filter,.ach-bar .ach-search{min-height:44px}", css)

    @requires_node
    def test_attribution_helpers_reconcile_with_shared_delta_window(self):
        script = (ASSETS / "dashboard.js").read_text(encoding="utf-8")

        def extract_function(name):
            start = script.index(f"function {name}(")
            paren = script.index("(", start)
            paren_depth = 0
            brace = None
            for index in range(paren, len(script)):
                if script[index] == "(":
                    paren_depth += 1
                elif script[index] == ")":
                    paren_depth -= 1
                    if paren_depth == 0:
                        brace = script.index("{", index)
                        break
            self.assertIsNotNone(brace, name)
            depth = 0
            for index in range(brace, len(script)):
                if script[index] == "{":
                    depth += 1
                elif script[index] == "}":
                    depth -= 1
                    if depth == 0:
                        return script[start:index + 1]
            self.fail(name)

        agg_start = script.index("const sumList=")
        agg_end = script.index("\n", script.index("const nightTokens=", agg_start))
        helpers = "\n".join(extract_function(name) for name in (
            "isoDayValid",
            "selectedDayModelTotals", "selectedDayTotal", "deltaWindowInfo",
            "deltaPercent", "windowModelTotals", "attributionFor", "dominantShift",
        ))
        iso_day_re = next(line for line in script.splitlines() if line.startswith("const ISO_DAY_RE="))
        period_core = (ASSETS / "period_core.js").read_text(encoding="utf-8")
        node_script = period_core + "\n" + iso_day_re + "\n" + script[agg_start:agg_end] + "\n" + r'''
const DATA={models:['alpha','beta'],generated:'2026-07-31 12:00',range:{until:'2026-07-31'},day_details:{}};
const state={gran:'month',models:new Set(DATA.models)};
let dashboardLanguage='zh';
''' + helpers + r'''
const rows=[
  {period:'2026-05-01',total:100,models:{alpha:80,beta:20}},
  {period:'2026-06-01',total:145,models:{alpha:90,beta:55}},
];
const result=attributionFor(rows);
if(!result)throw new Error('missing attribution');
const sum=result.parts.reduce((total,part)=>total+part.delta,0);
if(sum!==result.currTotal-result.prevTotal)throw new Error(`parts ${sum} != net ${result.currTotal-result.prevTotal}`);
if(Math.abs(deltaPercent(deltaWindowInfo(rows))-45)>1e-9)throw new Error('headline window drift');
if(dominantShift(rows)!==null)throw new Error('no top-model change expected');
const swapped=[{period:'2026-05-01',total:100,models:{alpha:80,beta:20}},{period:'2026-06-01',total:100,models:{alpha:30,beta:70}}];
const shift=dominantShift(swapped);
if(!shift||shift.from!=='alpha'||shift.to!=='beta'||shift.label!=='环比')throw new Error('dominant shift drift '+JSON.stringify(shift));
state.models=new Set(['beta']);
const filtered=attributionFor(rows);
if(filtered.parts.length!==1||filtered.parts[0].model!=='beta'||filtered.parts[0].delta!==35)throw new Error('model filter drift');
'''
        result = _node.run_node(node_script, capture_output=True, text=True,
                                check=False)
        self.assertEqual(0, result.returncode, result.stderr)

    @requires_node
    def test_achievement_story_keeps_story_separate_from_exact_condition(self):
        script = (ASSETS / "dashboard.js").read_text(encoding="utf-8")
        start = script.index("function achievementStory(")
        end = script.index("\nfunction finalizeAchievements", start)
        node_script = "function human(v){return String(v)}\n" + script[start:end] + r'''
const special=achievementStory({n:'Hello World',category:'彩蛋',tier:'gold'});
if(!special.includes('第一束 Token'))throw new Error('special story missing');
const ladder=achievementStory({n:'门槛',category:'累计 token',target:1000,tier:'bronze'});
if(!ladder.includes('1000 Token'))throw new Error('target anchor missing');
const fallback=achievementStory({n:'未知',category:'未知',tier:'prismatic'});
if(!fallback.includes('彩钻'))throw new Error('tier fallback missing');
'''
        result = _node.run_node(node_script, capture_output=True, text=True,
                                check=False)
        self.assertEqual(0, result.returncode, result.stderr)

    def test_scrub_probe_contracts_keep_preview_memory_only_and_commit_explicit(self):
        template = report_dashboard._TEMPLATE
        for marker in (
            "const scrubState = {period:null,index:-1", "function trendPeriodIndex(",
            "function renderScrubPreview(", "function queueScrubPreview(",
            "requestAnimationFrame", "box.setPointerCapture(e.pointerId)",
            "box.onpointercancel", "box.onlostpointercapture",
            "scrubState.suppressClickUntil", "touch-action:pan-y",
            "e.key==='Home'||e.key==='End'", "commitScrub(",
            "id=scrub-status role=status aria-live=polite",
            "aria-describedby=\"bar-hint scrub-status\"",
        ):
            self.assertIn(marker, template)
        self.assertIn("if(e.key==='Escape'&&scrubState.period)", template)
        self.assertLess(
            template.index("if(e.key==='Escape'&&scrubState.period)"),
            template.index("if(trailState.open){if(e.key==='Escape'"),
        )
        self.assertIn("window.addEventListener('blur',()=>{clearHeldSignals();clearScrub", template)
        self.assertIn("if(document.hidden){clearHeldSignals();clearScrub", template)
        self.assertIn("window.addEventListener('popstate',()=>{clearScrub()", template)
        self.assertIn("function resetView(){clearScrub()", template)
        self.assertIn("clearScrub();resetInterval();peakState.period=null;state.gran=g", template)
        self.assertIn("function setModels(next,label){clearScrub()", template)
        self.assertIn("function renderTrendLegend()", template)
        self.assertIn("data-model-toggle", template)
        self.assertIn("'legend',false", template)
        self.assertIn("data-period=\"", template)
        self.assertIn("row-linked", template)
        self.assertIn("el.setAttribute('aria-current','true')", template)
        self.assertIn("el.removeAttribute('aria-current')", template)
        self.assertNotIn("setAttribute('aria-current','false')", template)
        self.assertNotIn("近 5 小时", template)
        self.assertIn("function toggleSignalPin(signal){if(!signal)return;clearScrub()", template)
        self.assertIn("trailState.step='scope'", template)
        self.assertIn("signalState.compareHeld", template)
        self.assertIn("signalState.pinnedSignal", template)
        self.assertNotIn("p.set('scrub'", template)
        self.assertNotIn("localStorage.setItem('scrub", template)

    def test_p1_table_sort_keyboard_and_donut_legend_contracts(self):
        script = (ASSETS / "dashboard.js").read_text(encoding="utf-8")
        self.assertIn("const tableSort={key:null,dir:null,model:null}", script)
        self.assertIn("function reuseShares(){", script)
        self.assertIn("function cycleTableSort(key,model=null){", script)
        self.assertIn("data-sort-key=", script)
        self.assertIn("data-sort-model=", script)
        self.assertIn("x.dataset.sortModel===model", script)
        self.assertNotIn("[data-sort-model=\"'+model", script)
        self.assertIn("aria-sort=", script)
        self.assertIn("commitScrub(row.dataset.period,false)", script)
        self.assertIn("event.stopPropagation();clearScrub()", script)
        self.assertIn("const donutLegend=document.getElementById('donut-legend')", script)
        self.assertIn("donutLegend.addEventListener('click'", script)
        self.assertIn("'composition',false", script)
        self.assertIn("if(total===0){ box.innerHTML=contextEmptyHTML('rhythm'); return; }", script)
        self.assertNotIn("selectedRows().sort(", script)
        css = (ASSETS / "dashboard.css").read_text(encoding="utf-8")
        self.assertIn(".th-sort::after", css)
        self.assertIn(".row-toggle{display:inline-flex", css)
        self.assertIn(".row-label{display:none}", css)
        self.assertIn(".col-model{display:none}", css)
        self.assertIn(".detail-table{min-width:0}", css)

    @requires_node
    def test_model_sort_helpers_preserve_tie_contracts(self):
        script = (ASSETS / "dashboard.js").read_text(encoding="utf-8")
        start = script.index("const sortedModels=")
        end = script.index("\n", script.index("const topModelOf=", start))
        helpers = script[start:end]
        node_script = helpers + r'''
if(topModelOf({})!==null)throw new Error('empty model mix must have no leader');
const tied={zeta:5,alpha:5,beta:2};
const stable=sortedModels(tied).map(([model])=>model).join(',');
if(stable!=='zeta,alpha,beta')throw new Error(`default tie order changed: ${stable}`);
const named=sortedModels(tied,true).map(([model])=>model).join(',');
if(named!=='alpha,zeta,beta')throw new Error(`named tie order changed: ${named}`);
if(topModelOf(tied)?.[0]!=='zeta')throw new Error('default leader changed');
if(topModelOf(tied,true)?.[0]!=='alpha')throw new Error('named leader changed');
'''
        result = _node.run_node(node_script, capture_output=True, text=True,
                                check=False)
        self.assertEqual(0, result.returncode, result.stderr)

    @requires_node
    def test_trend_period_index_helper_clamps_edges(self):
        script = (ASSETS / "dashboard.js").read_text(encoding="utf-8")
        start = script.index("function trendPeriodIndex(")
        brace = script.index("{", start)
        depth = 0
        end = None
        for index in range(brace, len(script)):
            if script[index] == "{":
                depth += 1
            elif script[index] == "}":
                depth -= 1
                if depth == 0:
                    end = index + 1
                    break
        self.assertIsNotNone(end)
        helper = script[start:end]
        node_script = helper + r'''
const cases=[
  [0,0,100,4,0], [24.99,0,100,4,0], [25,0,100,4,1],
  [99.9,0,100,4,3], [100,0,100,4,3], [-50,0,100,4,0],
  [75,50,100,5,1], [NaN,0,100,4,-1], [10,0,0,4,-1], [10,0,100,0,-1]
];
for(const [x,left,width,count,want] of cases){const got=trendPeriodIndex(x,left,width,count);if(got!==want)throw new Error(`${x}: ${got} !== ${want}`);}
'''
        result = _node.run_node(node_script, capture_output=True, text=True,
                                check=False)
        self.assertEqual(0, result.returncode, result.stderr)

        script = (ASSETS / "dashboard.js").read_text(encoding="utf-8")
        self.assertIn("function recentCalendarDays(count=14)", script)
        self.assertIn("days=recentCalendarDays()", script)
        self.assertNotIn("const box=document.getElementById('rhythm'), days=(DATA.day||[]).slice(-14)", script)
        self.assertIn("Object.entries(DATA.day_details||{}).forEach(([day,det])", script)
        self.assertIn("if(fd&&!fd.has(day))return", script)
        self.assertNotIn("if(!fd) return DATA.hourly||[]", script)
        self.assertIn("function rhythmLevel(value,positiveValues)", script)
        self.assertIn("if(max<=min)return 4", script)
        self.assertIn("lv=rhythmLevel(v,vals)", script)
        self.assertIn("state.focusPeriod=cell.dataset.day;trailState.step='scope';trailState.reached=0;trailState.model=null;trailState.branch=null;trailState.destination=null;invalidateDerived();hideRhythmTip();renderDataViews()", script)
        self.assertNotIn("state.focusPeriod=c.dataset.day;hideRhythmTip();render();", script)

    @requires_node
    def test_rhythm_helpers_handle_calendar_gaps_and_sparse_heat(self):
        script = (ASSETS / "dashboard.js").read_text(encoding="utf-8")
        def extract_function(name):
            start = script.index(f"function {name}(")
            brace = script.index("{", start)
            depth = 0
            for index in range(brace, len(script)):
                if script[index] == "{":
                    depth += 1
                elif script[index] == "}":
                    depth -= 1
                    if depth == 0:
                        return script[start:index + 1]
            self.fail(f"未找到完整函数: {name}")

        helpers = "\n".join(
            extract_function(name)
            for name in ("localISO", "recentCalendarDays", "rhythmLevel")
        )
        node_script = helpers + r'''
const DATA={range:{until:'2026-07-20'},generated:'2026-07-27 12:00',day:[
  {period:'2026-07-01',total:10,calls:1,models:{}},
  {period:'2026-07-14',total:20,calls:1,models:{}}
]};
const days=recentCalendarDays();
if(days.length!==14)throw new Error('expected 14 days');
if(days[0].period!=='2026-07-07'||days[13].period!=='2026-07-20')throw new Error('wrong calendar endpoints');
if(days[1].period!=='2026-07-08'||days[1].total!==0)throw new Error('missing day was not filled');
if(rhythmLevel(0,[100])!==0)throw new Error('zero level');
if(rhythmLevel(100,[100])!==4)throw new Error('single peak must be hottest');
if(rhythmLevel(100,[100,100])!==4)throw new Error('tied peaks must be hottest');
if(rhythmLevel(4,[1,2,3,4])!==4)throw new Error('maximum must be hottest');
'''
        result = _node.run_node(node_script, capture_output=True, text=True,
                                check=False)
        self.assertEqual(0, result.returncode, result.stderr)

    @requires_node
    def test_live_replay_reconciles_changed_and_removed_sessions(self):
        script = (ASSETS / "dashboard.js").read_text(encoding="utf-8")
        start = script.index("function refreshedReplayState(")
        brace = script.index("{", start)
        depth = 0
        end = None
        for index in range(brace, len(script)):
            if script[index] == "{":
                depth += 1
            elif script[index] == "}":
                depth -= 1
                if depth == 0:
                    end = index + 1
                    break
        self.assertIsNotNone(end)
        helper = script[start:end]
        node_script = helper + r'''
const current={sid:'session-a',series:[10,20],i:1,timer:{},label:'A'};
const updated=refreshedReplayState(current,{session_series:{'session-a':[10,20,30]}});
if(!updated||updated.series.length!==3||updated.i!==1||updated.timer!==null)throw new Error('updated replay');
const shortened=refreshedReplayState({...current,i:9},{session_series:{'session-a':[7]}});
if(!shortened||shortened.i!==0||shortened.series[0]!==7)throw new Error('clamped replay');
if(refreshedReplayState(current,{session_series:{}})!==null)throw new Error('removed replay');
const closed={sid:null,series:[],i:0,timer:null,label:''};
if(refreshedReplayState(closed,{session_series:{}})!==closed)throw new Error('closed replay');
'''
        result = _node.run_node(node_script, capture_output=True, text=True,
                                check=False)
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("if(rp.sid){", script)
        self.assertIn("else closeReplay();", script)

    def test_work_mode_atlas_contracts_and_privacy_boundary(self):
        template = report_dashboard._TEMPLATE
        for marker in (
            "data-module=modes",
            "data-lazy=modes",
            "id=section-modes",
            "id=mode-timeline",
            "role=listbox",
            "modes:true",
            "modes:renderWorkModes",
            "function workModeDailyRows(",
            "function classifyWorkMode(",
            "function deriveWorkModes(",
            "function renderWorkModes(",
            "event.key==='Home'",
            "event.key==='End'",
            "class=mode-replay",
            "回看这一天",
        ):
            self.assertIn(marker, template)
        self.assertIn("['project','reuse','flow','modes','cost']", template)
        self.assertNotIn("event.key==='Enter'||event.key===' '){event.preventDefault();focusMomentDay", template)
        self.assertNotIn("localStorage.setItem('tk-modes", template)
        self.assertNotIn("p.set('mode'", template)

    @requires_node
    def test_work_mode_classification_is_filtered_ordered_and_explainable(self):
        script = (ASSETS / "dashboard.js").read_text(encoding="utf-8")
        start = script.index("const WORK_MODE_RULES=")
        end = script.index("let workModeCursor=", start)
        helpers = script[start:end]
        agg_start = script.index("const sumList=")
        agg_end = script.index("\n", script.index("const nightTokens=", agg_start))
        node_script = script[agg_start:agg_end] + "\nconst fmt=n=>String(n);\n" + helpers + r'''
const hours=(pairs)=>{const out=Array(24).fill(0);for(const [hour,value] of pairs)out[hour]=value;return out;};
const project=(id,models)=>[id,0,id,models];
const DATA={
  day:[
    {period:'2026-07-01',models:{a:900},model_calls:{a:1}},
    {period:'2026-07-02',models:{a:1000,b:1000,c:1000},model_calls:{a:1,b:1,c:1}},
    {period:'2026-07-03',models:{a:2000},model_calls:{a:1}},
    {period:'2026-07-04',models:{a:1200},model_calls:{a:1}},
    {period:'2026-07-05',models:{a:6000},model_calls:{a:1}},
    {period:'2026-07-06',models:{a:2000,b:1000,c:1000},model_calls:{a:1,b:1,c:1}},
    {period:'2026-07-07',models:{a:800,b:2200},model_calls:{a:1,b:1}},
  ],
  day_details:{
    '2026-07-01':{cache_read_models:{a:0},hourly_models:{a:hours([[10,900]])},cwds:[project('private-low',{a:900})]},
    '2026-07-02':{cache_read_models:{a:0,b:0,c:0},hourly_models:{a:hours([[8,1000]]),b:hours([[12,1000]]),c:hours([[18,1000]])},cwds:[project('private-explore',{a:1000,b:1000,c:1000})]},
    '2026-07-03':{cache_read_models:{a:0},hourly_models:{a:hours([[22,500],[23,500],[0,500],[1,500]])},cwds:[project('private-deep',{a:2000})]},
    '2026-07-04':{cache_read_models:{a:0},hourly_models:{a:hours([[1,150],[4,150],[7,150],[10,150],[13,150],[16,150],[19,150],[22,150]])},cwds:[project('private-cruise',{a:1200})]},
    '2026-07-05':{cache_read_models:{a:0},hourly_models:{a:hours([[1,600],[3,600],[5,600],[7,600],[9,600],[11,600],[13,600],[15,600],[17,600],[19,600]])},cwds:[project('private-sprint',{a:6000})]},
    '2026-07-06':{cache_read_models:{a:1400,b:0,c:0},hourly_models:{a:hours([[8,2000]]),b:hours([[9,1000]]),c:hours([[10,1000]])},cwds:[project('private-priority',{a:2000,b:1000,c:1000})]},
    '2026-07-07':{cache_read_models:{a:0,b:0},hourly_models:{a:hours([[8,800]]),b:hours([[9,2200]])},cwds:[project('private-filter',{a:800,b:2200})]},
  }
};
const all=deriveWorkModes(DATA,new Set(['a','b','c']));
const modes=Object.fromEntries(all.rows.map(row=>[row.day,row.key]));
const expected={
  '2026-07-01':'insufficient',
  '2026-07-02':'explore',
  '2026-07-03':'deep',
  '2026-07-04':'cruise',
  '2026-07-05':'sprint',
  '2026-07-06':'cache',
};
for(const [day,want] of Object.entries(expected))if(modes[day]!==want)throw new Error(`${day}: ${modes[day]} !== ${want}`);
const filtered=deriveWorkModes(DATA,new Set(['a']));
const filterDay=filtered.rows.find(row=>row.day==='2026-07-07');
if(filterDay.total!==800||filterDay.key!=='insufficient')throw new Error('model filter was not applied before classification');
const focused=deriveWorkModes(DATA,new Set(['a','b','c']),new Set(['2026-07-03']));
if(focused.rows.length!==1||focused.rows[0].day!=='2026-07-03')throw new Error('time probe was not applied');
const serialized=JSON.stringify(all);
for(const secret of ['private-low','private-explore','private-deep','private-cruise','private-sprint','private-priority','private-filter'])if(serialized.includes(secret))throw new Error('entity identifier leaked: '+secret);
if(!all.rows.every(row=>row.evidence&&typeof row.evidence==='string'))throw new Error('classification evidence missing');
'''
        result = _node.run_node(node_script, capture_output=True, text=True,
                                check=False)
        self.assertEqual(0, result.returncode, result.stderr)

    def test_reuse_parts_are_exact_and_sum_to_total(self):
        cases = [
            ("claude", 150, 100, 30, 20, 0, [100, 30, 20, 0, 0]),
            ("gemini", 150, 120, 30, 20, 0, [100, 30, 20, 0, 0]),
            ("codex", 150, 120, 30, 20, 0, [100, 30, 20, 0, 0]),
            ("unknown", 10, 5, 3, 0, 0, [5, 3, 0, 0, 2]),
        ]
        for source, total, inp, out, read, write, expected in cases:
            with self.subTest(source=source):
                parts = tokens_cli.dashboard_payload._reuse_parts(source, total, inp, out, read, write)
                self.assertEqual(expected, parts)
                self.assertEqual(total, sum(parts))

    @mock.patch("tokens_cli.dashboard_payload.readers.build_session_index", return_value={})
    @mock.patch("tokens_cli.dashboard_payload.readers.session_title", return_value="")
    @mock.patch("tokens_cli.dashboard_payload.readers.load_session_summaries", return_value={})
    def test_payload_tracks_model_calls_cache_and_complete_daily_entities(self, _summaries, _title, _index):
        records = self.synthetic_records() + [{
            "source": "claude", "ts": "2026-07-01T02:00:00+08:00",
            "date": "2026-07-01", "model": "model-a", "input": 5,
            "output": 2, "cache_read": 3, "cache_write": 0, "total": 10,
            "session": "session-c", "cwd": "/tmp/project-c",
        }]
        payload = report_dashboard.build_payload(records)
        day = next(row for row in payload["day"] if row["period"] == "2026-07-01")
        self.assertEqual({"model-a": 2}, day["model_calls"])
        detail = payload["day_details"]["2026-07-01"]
        self.assertEqual({"model-a": 13}, detail["cache_read_models"])
        self.assertEqual(2, len(detail["cwds"]))
        self.assertEqual(2, len(detail["sessions"]))

    @mock.patch("tokens_cli.dashboard_payload.readers.build_session_index", return_value={})
    @mock.patch("tokens_cli.dashboard_payload.readers.session_title", return_value="")
    @mock.patch("tokens_cli.dashboard_payload.readers.load_session_summaries", return_value={})
    def test_payload_reports_request_models_per_day_and_total(self, _summaries, _title, _index):
        records = [
            {
                "source": "claude", "ts": "2026-07-01T01:00:00+08:00",
                "date": "2026-07-01", "model": "glm-5.3",
                "request_model": "claude-opus-5-5",
                "input": 70, "output": 20, "cache_read": 10,
                "cache_write": 0, "total": 100, "session": "session-a",
                "cwd": "/synthetic/project-a",
            },
            {
                "source": "claude", "ts": "2026-07-01T02:00:00+08:00",
                "date": "2026-07-01", "model": "glm-5.3",
                "request_model": "claude-opus-5-5",
                "input": 5, "output": 2, "cache_read": 3,
                "cache_write": 0, "total": 10, "session": "session-c",
                "cwd": "/tmp/project-c",
            },
            {
                "source": "claude", "ts": "2026-07-02T14:00:00+08:00",
                "date": "2026-07-02", "model": "glm-5.3",
                "request_model": "claude-sonnet-5-5",
                "input": 120, "output": 60, "cache_read": 20,
                "cache_write": 0, "total": 200, "session": "session-b",
                "cwd": "/synthetic/project-b",
            },
            {
                # codex 无 request_model：不参与请求名统计。
                "source": "codex", "ts": "2026-07-02T15:00:00+08:00",
                "date": "2026-07-02", "model": "gpt-6.1-sol",
                "input": 1, "output": 1, "cache_read": 0,
                "cache_write": 0, "total": 2, "session": "session-d",
                "cwd": "/synthetic/project-b",
            },
        ]
        payload = report_dashboard.build_payload(records)
        day_one = next(row for row in payload["day"] if row["period"] == "2026-07-01")
        day_two = next(row for row in payload["day"] if row["period"] == "2026-07-02")
        self.assertEqual({"glm-5.3": {"claude-opus-5-5": 110}}, day_one["request_models"])
        self.assertEqual({"glm-5.3": {"claude-sonnet-5-5": 200}}, day_two["request_models"])
        # week/month 行不带请求名形状。
        for row in payload["week"] + payload["month"]:
            self.assertNotIn("request_models", row)
        top = payload["request_models"]
        self.assertEqual(
            [
                {"request": "claude-opus-5-5", "model": "glm-5.3",
                 "source": "claude", "total": 110},
                {"request": "claude-sonnet-5-5", "model": "glm-5.3",
                 "source": "claude", "total": 200},
            ],
            sorted(top, key=lambda item: item["total"]),
        )
        self.assertTrue(all(
            set(item) == {"request", "model", "source", "total"} for item in top))

    def test_request_models_truncated_to_24_entries(self):
        records = []
        for index in range(30):
            records.append({
                "source": "claude", "ts": f"2026-07-01T{index:02d}:00:00+08:00",
                "date": "2026-07-01", "model": f"backend-{index}",
                "request_model": f"alias-{index}",
                "input": 1, "output": 0, "cache_read": 0,
                "cache_write": 0, "total": 10 ** index, "session": "s",
                "cwd": "/p",
            })
        payload = report_dashboard.build_payload(records)
        top = payload["request_models"]
        self.assertEqual(24, len(top))
        totals = [item["total"] for item in top]
        self.assertEqual(sorted(totals, reverse=True), totals)
        # 截掉的是 total 最小的 6 条。
        self.assertNotIn("alias-0", {item["request"] for item in top})
        self.assertIn("alias-29", {item["request"] for item in top})

    def test_anonymized_payload_omits_request_models(self):
        records = [{
            "source": "claude", "ts": "2026-07-01T01:00:00+08:00",
            "date": "2026-07-01", "model": "glm-5.3",
            "request_model": "claude-opus-5-5",
            "input": 1, "output": 2, "cache_read": 0,
            "cache_write": 0, "total": 3, "session": "s",
            "cwd": "/p",
        }]
        payload = report_dashboard.build_payload(records, anonymize=True)
        self.assertEqual([], payload["request_models"])
        day = next(row for row in payload["day"] if row["period"] == "2026-07-01")
        self.assertEqual({}, day["request_models"])
        serialized = json.dumps(payload, ensure_ascii=False)
        self.assertNotIn("claude-opus-5-5", serialized)

    def test_request_models_omitted_when_names_match(self):
        records = [
            {
                "source": "claude", "ts": "2026-07-01T01:00:00+08:00",
                "date": "2026-07-01", "model": "model-a",
                "request_model": "model-a",
                "input": 1, "output": 2, "cache_read": 0,
                "cache_write": 0, "total": 3, "session": "s",
                "cwd": "/p",
            },
            {
                # 旧快照记录无 request_model 字段：等价于同名，不出现在统计。
                "source": "claude", "ts": "2026-07-01T02:00:00+08:00",
                "date": "2026-07-01", "model": "model-a",
                "input": 1, "output": 2, "cache_read": 0,
                "cache_write": 0, "total": 3, "session": "s2",
                "cwd": "/p",
            },
        ]
        payload = report_dashboard.build_payload(records)
        self.assertEqual([], payload["request_models"])
        day = next(row for row in payload["day"] if row["period"] == "2026-07-01")
        self.assertEqual({}, day["request_models"])

    @mock.patch("tokens_cli.dashboard_payload.readers.build_session_index", return_value={})
    @mock.patch("tokens_cli.dashboard_payload.readers.session_title", return_value="")
    @mock.patch("tokens_cli.dashboard_payload.readers.load_session_summaries", return_value={})
    def test_complete_daily_entities_preserve_cross_day_top_candidate(self, _summaries, _title, _index):
        records = []
        for day in ("2026-07-01", "2026-07-02"):
            records.append({
                "source": "claude", "ts": day + "T01:00:00+08:00", "date": day,
                "model": "model-a", "input": 9, "output": 0, "cache_read": 0,
                "cache_write": 0, "total": 9, "session": "shared-session",
                "cwd": "/tmp/shared-project",
            })
            for index in range(6):
                records.append({
                    "source": "claude", "ts": day + f"T{index + 2:02d}:00:00+08:00", "date": day,
                    "model": "model-a", "input": 10, "output": 0, "cache_read": 0,
                    "cache_write": 0, "total": 10,
                    "session": f"{day}-session-{index}", "cwd": f"/tmp/{day}-project-{index}",
                })
        payload = report_dashboard.build_payload(records)
        for day in ("2026-07-01", "2026-07-02"):
            detail = payload["day_details"][day]
            self.assertEqual(7, len(detail["cwds"]))
            self.assertNotIn("/tmp/shared-project", {row[2] for row in detail["top_cwds"]})
            self.assertIn("/tmp/shared-project", {row[2] for row in detail["cwds"]})

    def test_core_fixes_and_project_lens_contracts(self):
        template = report_dashboard._TEMPLATE
        for marker in (
            "model_calls", "cache_read_models", "function selectedCacheRead()",
            "function forecastForLatestMonth(rows)", "p.append('model',m)",
            "function markdownCell(value)", "function renderProjectLens()",
            "data-module=project", "id=section-project", "project:true",
            "project:renderProjectLens", "role=combobox", "role=listbox",
            "aria-activedescendant", "role=gridcell", "role','status",
        ):
            self.assertIn(marker, template)
        self.assertIn("input[data-mod]", template)
        self.assertNotIn(".mrow input{display:none}", template)
        self.assertIn("activateRhythmCell(c)", template)
        self.assertIn("无 Token 记录", template)

    @requires_node
    def test_almanac_trends_exclude_the_incomplete_current_day(self):
        script = (ASSETS / "dashboard.js").read_text(encoding="utf-8")

        def extract_function(name):
            start = script.index(f"function {name}(")
            brace = script.index("{", start)
            depth = 0
            for index in range(brace, len(script)):
                if script[index] == "{":
                    depth += 1
                elif script[index] == "}":
                    depth -= 1
                    if depth == 0:
                        return script[start:index + 1]
            self.fail(name)

        helper = extract_function("almanacTrendMetrics")
        node_script = helper + r'''
const open={generated:'2026-08-26 12:00',range:{until:null}};
let result=almanacTrendMetrics([
  {period:'2026-08-23',total:100},
  {period:'2026-08-24',total:200},
  {period:'2026-08-25',total:300},
  {period:'2026-08-26',total:1}
],open);
if(result.completeDays!==3||result.growthStreak!==2||result.declineStreak!==0)throw new Error('current day polluted streak');
if(result.avg7!==200||result.avg30!==200||result.momentum!==0)throw new Error('current day polluted averages');
const days=[];
for(let day=1;day<=7;day++)days.push({period:`2026-08-${String(day).padStart(2,'0')}`,total:100});
for(let day=8;day<=14;day++)days.push({period:`2026-08-${String(day).padStart(2,'0')}`,total:200});
days.push({period:'2026-08-26',total:1});
result=almanacTrendMetrics(days,{generated:'2026-08-15 12:00',range:{since:'2026-08-01',until:null}});
if(result.avg7!==200||Math.abs(result.momentum-1)>.0001)throw new Error('complete seven-day windows');
result=almanacTrendMetrics([
  {period:'2026-08-01',total:100},
  {period:'2026-08-03',total:300}
],{generated:'2026-08-04 12:00',range:{since:'2026-08-01',until:null}});
if(result.completeDays!==3||Math.abs(result.avg7-(400/3))>.0001||result.growthStreak!==1)throw new Error('calendar gaps must be zero');
const historical={generated:'2026-08-26 12:00',range:{until:'2026-08-25'}};
result=almanacTrendMetrics([
  {period:'2026-08-24',total:100},
  {period:'2026-08-25',total:50}
],historical);
if(result.declineStreak!==1||result.completeDays!==2)throw new Error('historical range');
'''
        result = _node.run_node(node_script, capture_output=True, text=True,
                                check=False)
        self.assertEqual(0, result.returncode, result.stderr)

    @requires_node
    def test_kpi_period_delta_compares_equivalent_time_windows(self):
        script = (ASSETS / "dashboard.js").read_text(encoding="utf-8")

        def extract_function(name):
            start = script.index(f"function {name}(")
            brace = script.index("{", start)
            depth = 0
            for index in range(brace, len(script)):
                if script[index] == "{":
                    depth += 1
                elif script[index] == "}":
                    depth -= 1
                    if depth == 0:
                        return script[start:index + 1]
            self.fail(name)

        helpers = "\n".join(extract_function(name) for name in (
            "isoDayValid",
            "localISO",
            "periodDays",
            "selectedDayModelTotals",
            "selectedDayTotal",
            "deltaWindowInfo",
            "deltaPercent",
        ))
        agg_start = script.index("const sumList=")
        agg_end = script.index("\n", script.index("const nightTokens=", agg_start))
        iso_day_re = next(line for line in script.splitlines() if line.startswith("const ISO_DAY_RE="))
        period_core = (ASSETS / "period_core.js").read_text(encoding="utf-8")
        node_script = period_core + "\n" + iso_day_re + "\n" + script[agg_start:agg_end] + "\n" + helpers + r'''
let DATA, state, dashboardLanguage='zh';
function detail(total){return {hourly_models:{a:[total,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0]}};}
state={gran:'month',models:new Set(['a'])};
DATA={models:['a'],generated:'2026-08-26 12:00',range:{until:null},day_details:{}};
for(let day=1;day<=25;day++){
  const current=`2026-08-${String(day).padStart(2,'0')}`;
  const previous=`2026-07-${String(day).padStart(2,'0')}`;
  DATA.day_details[current]=detail(200);
  DATA.day_details[previous]=detail(100);
}
let win=deltaWindowInfo([{period:'2026-07-01',total:3100},{period:'2026-08-01',total:5050}]);
if(!win||win.label!=='较上期同期'||win.mode!=='same-point'||win.currentDays.length!==25||Math.abs(deltaPercent(win)-100)>.0001)throw new Error('open month comparison');
DATA={models:['a'],generated:'2026-08-26 12:00',range:{until:'2026-07-31'},day_details:{}};
win=deltaWindowInfo([{period:'2026-06-01',total:100},{period:'2026-07-01',total:125}]);
if(!win||win.label!=='环比'||win.mode!=='whole'||Math.abs(deltaPercent(win)-25)>.0001)throw new Error('complete period comparison');
dashboardLanguage='en';
if(deltaWindowInfo([{period:'2026-06-01',total:100},{period:'2026-07-01',total:125}]).label!=='vs prior period')throw new Error('english label');
state.gran='day';DATA={models:['a'],generated:'2026-08-26 12:00',range:{until:null},day_details:{}};
if(deltaWindowInfo([{period:'2026-08-25',total:100},{period:'2026-08-26',total:50}])!==null)throw new Error('partial day should be hidden');
if(deltaPercent(null)!==null)throw new Error('null window percent');
'''
        result = _node.run_node(node_script, capture_output=True, text=True,
                                check=False)
        self.assertEqual(0, result.returncode, result.stderr)

    @requires_node
    def test_compare_annotation_layout_separates_peak_value_and_delta(self):
        script = (ASSETS / "dashboard.js").read_text(encoding="utf-8")
        start = script.index("function barAnnotationLayout(")
        end = script.index("\nfunction renderBar()", start)
        helper = script[start:end]
        node_script = helper + r'''
const peak=barAnnotationLayout(34,34);
if(peak.peak-peak.delta<12)throw new Error('peak and delta overlap');
if(peak.value-peak.delta<12)throw new Error('value and delta overlap');
const previousHigher=barAnnotationLayout(90,34);
if(previousHigher.value-previousHigher.delta<12)throw new Error('previous-high comparison overlaps value');
const equal=barAnnotationLayout(60,60);
if(equal.peak-equal.delta<12)throw new Error('equal comparison overlaps');
'''
        result = _node.run_node(node_script, capture_output=True, text=True,
                                check=False)
        self.assertEqual(0, result.returncode, result.stderr)

        template = report_dashboard._TEMPLATE
        for marker in (
            "function openModal(modal,initialFocus,returnFocus)",
            "function closeModal(modal)",
            "function trapModalFocus(e,modal)",
            "function activeModal()",
            "openModal(document.getElementById('share-modal')",
            "openModal(modal,document.getElementById('ach-search'),returnFocus||document.getElementById('ach-open'))",
            "openModal(modal,document.getElementById('help-close'))",
            "openModal(modal,document.getElementById('replay-x'))",
            "role=dialog aria-modal=true aria-label=\"Token 分享卡\"",
            "role=dialog aria-modal=true aria-labelledby=ach-title",
            "class=table-scroll tabindex=0 role=region aria-label=\"Token 明细，可横向滚动\"",
            ".head-tools{display:flex;width:100%;min-width:0;flex-wrap:wrap;justify-content:flex-start}",
            ".passport{padding:22px;min-height:0}",
            ".ach-bar{flex-wrap:wrap;min-width:0}",
        ):
            self.assertIn(marker, template)
        key_handler = template.index("document.addEventListener('keydown',e=>{", template.index("function syncPal()"))
        self.assertLess(template.index("const modal=activeModal()", key_handler), template.index("state.focusPeriod", key_handler))
        self.assertIn("document.body.classList.add('modal-open')", template)
        self.assertIn("document.body.classList.remove('modal-open')", template)
        self.assertIn("aria-label=\"关闭分享卡\"", template)
        self.assertIn("aria-label=\"搜索成就\"", template)
        self.assertIn("aria-label=\"庆祝成就进度\"", template)

    def test_project_backlinks_are_static_safe_and_exported_with_share_cards(self):
        template = report_dashboard._TEMPLATE
        project_url = "https://github.com/LingXi-fur/tokens"
        self.assertIn(f"const PROJECT_URL='{project_url}'", template)
        self.assertIn('target=\"_blank\" rel=\"noopener noreferrer\"', template)
        self.assertIn("projectLinkHTML(linkLabel,'share-project-link')", template)
        self.assertIn("card.outerHTML", template)
        self.assertIn("footer-project", template)
        self.assertIn("share-project", template)
        self.assertNotIn(project_url + "?", template)
        self.assertNotIn("fetch(PROJECT_URL", template)
        self.assertNotIn("sendBeacon(PROJECT_URL", template)
        self.assertNotIn("new Image", template)

    def test_granularity_achievement_and_motion_contracts(self):
        template = report_dashboard._TEMPLATE
        self.assertIn('class=tabs id=tabs role=group aria-label="统计粒度"', template)
        self.assertNotIn("role=tablist", template)
        self.assertNotRegex(template, r"\brole=tab\b")
        self.assertIn("aria-pressed=true", template)
        self.assertIn("function syncGranControls()", template)
        self.assertIn("x.setAttribute('aria-pressed',String(on))", template)
        self.assertIn("<button type=button class=cat-h aria-expanded=", template)
        self.assertIn("aria-controls=", template)
        self.assertIn("h.setAttribute('aria-expanded','true')", template)
        self.assertIn("h.setAttribute('aria-expanded','false')", template)
        self.assertIn("function scrollBehavior()", template)
        self.assertNotIn("behavior:'smooth'", template)
        self.assertIn("if(motionDisabled())return", template)
        self.assertNotIn("runAchievementStrip", template)
        self.assertNotIn("_stripT", template)
        self.assertIn("function compareAchievementSnapshot(all)", template)
        self.assertIn("*,*::before,*::after{animation:none!important;transition:none!important}", template)
        self.assertIn("function provenanceHealth()", template)
        self.assertIn("function freshnessInfo()", template)
        self.assertIn("function capabilityInfo()", template)
        self.assertIn("function renderProvenance()", template)
        self.assertIn("function provenanceSummary()", template)
        self.assertIn("data-module=provenance", template)
        self.assertIn("id=section-provenance", template)
        self.assertIn("id=freshness-beacon", template)
        self.assertIn("provenance:true", template)
        self.assertIn("跳转 · 数据可信度实验室", template)
        self.assertIn("说明：解析器拒绝的原始事件不在分母；不包含 cwd、session 或逐轮 Token 明细。", template)


    def test_token_almanac_structure_storage_and_accessibility_contracts(self):
        template = report_dashboard._TEMPLATE
        for marker in (
            "Token 年鉴 · 会记得你的 Dashboard",
            "data-module=almanac",
            "data-lazy=almanac",
            "id=section-almanac",
            "id=season-rail role=listbox",
            "id=almanac-modal",
            "function deriveSeasons(rows,range={})",
            "function derivePersonalRecords(rows)",
            "function writeAlmanacObservation(summary,storage=localStorage,data=DATA)",
            "function buildCapsuleStories(observation,summary,seasons)",
            "const ALMANAC_KEY='tk-almanac-v1'",
            "ALMANAC_SNAPSHOT_LIMIT=24",
            "不保存 cwd、session、标题或逐轮 Token",
            "if(!confirm('只清除 Token 年鉴的本地跨快照历史？",
            ".token-almanac",
        ):
            self.assertIn(marker, template)
        self.assertIn("almanac:renderAlmanac", template)
        self.assertIn("almanac:true", template)
        self.assertIn("else if(modal.id==='almanac-modal')closeAlmanacCapsule()", template)
        self.assertNotIn("setInterval(()=>renderCapsuleStory", template)
        for removed in (
            "id=discovery-card",
            "id=clock",
            "id=dna",
            "id=record-sky",
            "id=mix-trend",
            "tk-discovery",
            "Furry Token 伙伴",
        ):
            self.assertNotIn(removed, template)

    @requires_node
    def test_token_almanac_helpers_cover_seasons_records_and_history(self):
        script = (ASSETS / "dashboard.js").read_text(encoding="utf-8")

        def extract_function(name):
            start = script.index(f"function {name}(")
            paren = script.index("(", start)
            paren_depth = 0
            brace = None
            for index in range(paren, len(script)):
                if script[index] == "(":
                    paren_depth += 1
                elif script[index] == ")":
                    paren_depth -= 1
                    if paren_depth == 0:
                        brace = script.index("{", index)
                        break
            self.assertIsNotNone(brace, name)
            depth = 0
            for index in range(brace, len(script)):
                if script[index] == "{":
                    depth += 1
                elif script[index] == "}":
                    depth -= 1
                    if depth == 0:
                        return script[start:index + 1]
            self.fail(name)

        helpers = "\n".join(extract_function(name) for name in (
            "isoDayNumber", "dayDistance", "seasonCharacter", "finalizeSeason",
            "deriveSeasons", "bestRecord", "derivePersonalRecords",
            "almanacScopeKey", "readAlmanacStore", "summarizeAlmanacSnapshot",
            "compareAlmanacRecords", "writeAlmanacObservation",
        ))
        agg_start = script.index("const sumList=")
        agg_end = script.index("\n", script.index("const nightTokens=", agg_start))
        node_script = script[agg_start:agg_end] + "\n" + helpers + r'''
const DATA={anonymized:false,generated:'2026-07-28 12:00',source:['claude'],range:{since:null,until:null},snapshot:{id:'snap-a',metric_schema:1,timezone:'Asia/Shanghai',coverage:{first_day:'2026-06-29',last_day:'2026-07-21'}}};
const ALMANAC_KEY='tk-almanac-v1',ALMANAC_VERSION=1,ALMANAC_SCOPE_LIMIT=8,ALMANAC_SNAPSHOT_LIMIT=24;
function longestActiveStreak(rows){const active=new Set(rows.filter(r=>r.total>0).map(r=>r.period));let longest=0,current=0,previous=null;[...active].sort().forEach(period=>{const p=period.split('-').map(Number),day=new Date(p[0],p[1]-1,p[2]);if(previous){const next=new Date(previous);next.setDate(next.getDate()+1);current=next.getFullYear()===day.getFullYear()&&next.getMonth()===day.getMonth()&&next.getDate()===day.getDate()?current+1:1;}else current=1;longest=Math.max(longest,current);previous=day;});return longest;}
''' + helpers + r'''
const row=(day,total,calls=1,cache=0)=>({day,total,calls,cache,input:total*.4,output:total*.2,cacheWrite:0,maxTurns:calls,peakHour:10,peakHourValue:total,modelCount:1,models:{m:total}});
const rows=[row('2026-06-29',100),row('2026-06-30',120),row('2026-07-01',130),row('2026-07-10',200),row('2026-07-11',220),row('2026-07-21',300)];
const seasons=deriveSeasons(rows,{since:null,until:null});
if(seasons.length!==4)throw new Error('season split '+seasons.length);
if(seasons[0].end!=='2026-06-30'||seasons[1].start!=='2026-07-01'||seasons[2].start!=='2026-07-10')throw new Error('season boundaries');
const boundaryRows=[row('2026-07-01',100),row('2026-07-08',120),row('2026-07-16',140)];const boundarySeasons=deriveSeasons(boundaryRows,{});if(boundarySeasons.length!==2||boundarySeasons[0].end!=='2026-07-08'||boundarySeasons[1].start!=='2026-07-16')throw new Error('seven quiet day boundary');
const records=derivePersonalRecords(rows);const peak=records.find(r=>r.id==='peak-day-token');if(!peak||peak.value!==300||peak.achievedDay!=='2026-07-21')throw new Error('peak record');
const ratioRows=[row('2026-07-01',100,1,100),row('2026-07-02',2000,1,1000)];if(derivePersonalRecords(ratioRows).find(r=>r.id==='peak-cache-ratio').achievedDay!=='2026-07-02')throw new Error('ratio floor');
const memory={value:null,getItem(){return this.value},setItem(k,v){this.value=v}};
const firstSummary=summarizeAlmanacSnapshot(rows,seasons,records,DATA),first=writeAlmanacObservation(firstSummary,memory,DATA);if(!first.isBaseline||first.isDuplicate)throw new Error('first baseline');
const duplicate=writeAlmanacObservation(firstSummary,memory,DATA);if(!duplicate.isDuplicate||duplicate.history.length!==0)throw new Error('dedupe');
DATA.snapshot.id='snap-b';DATA.generated='2026-07-29 12:00';const newerRows=[...rows,row('2026-07-22',500)];const newerRecords=derivePersonalRecords(newerRows),second=writeAlmanacObservation(summarizeAlmanacSnapshot(newerRows,deriveSeasons(newerRows,{}),newerRecords,DATA),memory,DATA);if(second.isBaseline||!second.comparison.some(r=>r.id==='peak-day-token'&&r.status==='broken'))throw new Error('record comparison');
memory.value='{bad';if(readAlmanacStore(memory).v!==1)throw new Error('malformed storage');
if(almanacScopeKey({...DATA,anonymized:true})===almanacScopeKey(DATA))throw new Error('raw anon scope');
'''
        result = _node.run_node(node_script, capture_output=True, text=True, check=False)
        self.assertEqual(0, result.returncode, result.stderr)

        template = report_dashboard._TEMPLATE
        for marker in (
            "Achievement Center · 成就中心",
            "id=ach-latest",
            "id=ach-timeline",
            "id=ach-goals",
            "id=ach-collection-summary",
            "id=ach-detail",
            "function achievementSnapshots()",
            "function finalizeAchievements(cats)",
            "function achievementTimeline(all)",
            "function nextAchievementGoals(all)",
            "function compareAchievementSnapshot(all)",
            "本报告范围内首次达到",
            "不是全球用户稀有度",
            "data-ach-id=",
            "aria-live=polite",
        ):
            self.assertIn(marker, template)
        self.assertNotIn("runAchievementStrip", template)
        self.assertNotIn("setInterval(roll,3500)", template)
        self.assertIn("document.documentElement.dataset.motion==='full')confetti()", template)

    @mock.patch("tokens_cli.dashboard_payload.readers.build_session_index", return_value={})
    @mock.patch("tokens_cli.dashboard_payload.readers.session_title", return_value="")
    @mock.patch("tokens_cli.dashboard_payload.readers.load_session_summaries", return_value={})
    def test_achievement_daily_accumulates_session_turns_without_identifiers(
            self, _summaries, _title, _index):
        records = []
        for day, turns in (("2026-07-01", 2), ("2026-07-02", 3)):
            for index in range(turns):
                records.append({
                    "source": "claude", "ts": f"{day}T0{index}:00:00+08:00",
                    "date": day, "model": "model-a", "input": 2, "output": 1,
                    "cache_read": 1, "cache_write": 1, "total": 5,
                    "session": "secret-session", "cwd": "/tmp/secret-project",
                })
        payload = report_dashboard.build_payload(records)
        self.assertEqual([2, 5], [row["max_turns"] for row in payload["achievement_daily"]])
        serialized = json.dumps(payload["achievement_daily"], ensure_ascii=False)
        self.assertNotIn("secret-session", serialized)
        self.assertNotIn("secret-project", serialized)

    def test_provenance_counts_range_and_matches_anonymized_payload(self):
        records = self.synthetic_records() + [{
            "source": "codex", "ts": "not-a-time", "date": "2026-07-03",
            "model": "model-c", "input": 30, "output": 10,
            "cache_read": 5, "cache_write": 0, "total": 40,
        }]
        raw = report_dashboard.build_payload(records, since="2026-07-01", until="2026-07-03")
        anonymized = report_dashboard.build_payload(
            records, since="2026-07-01", until="2026-07-03", anonymize=True,
        )
        provenance = raw["provenance"]
        self.assertEqual(3, provenance["records"])
        self.assertEqual(340, provenance["total"])
        self.assertEqual(2, provenance["valid_ts"])
        self.assertEqual(2, provenance["with_cwd"])
        self.assertEqual(2, provenance["replay_eligible"])
        self.assertEqual(2, provenance["replay_retained"])
        self.assertEqual(3, provenance["with_components"])
        self.assertEqual("2026-07-01", provenance["first_day"])
        self.assertEqual("2026-07-03", provenance["last_day"])
        self.assertEqual(1, provenance["sources"]["codex"]["records"])
        self.assertEqual("2026-07-03", provenance["sources"]["codex"]["first_day"])
        self.assertEqual("2026-07-03", provenance["sources"]["codex"]["last_day"])
        self.assertEqual("2026-07-01", provenance["sources"]["claude"]["first_day"])
        self.assertEqual("2026-07-02", provenance["sources"]["claude"]["last_day"])
        self.assertEqual(provenance, anonymized["provenance"])
        serialized = json.dumps(provenance, ensure_ascii=False)
        self.assertNotIn("/synthetic/project-a", serialized)
        self.assertNotIn("session-a", serialized)


    def test_standardized_component_coverage_requires_same_record(self):
        records = [
            {
                "source": "claude", "ts": "2026-07-01T01:00:00+08:00",
                "date": "2026-07-01", "model": "model-a",
                "input": 5, "output": 5, "total": 10,
            },
            {
                "source": "claude", "ts": "2026-07-01T02:00:00+08:00",
                "date": "2026-07-01", "model": "model-a",
                "cache_read": 5, "cache_write": 5, "total": 10,
            },
            {
                "source": "claude", "ts": "2026-07-01T03:00:00+08:00",
                "date": "2026-07-01", "model": "model-a",
                "input": 2, "output": 3, "cache_read": 4, "cache_write": 1,
                "total": 10,
            },
        ]
        provenance = report_dashboard.build_payload(records)["provenance"]
        self.assertEqual(2, provenance["with_input"])
        self.assertEqual(2, provenance["with_output"])
        self.assertEqual(2, provenance["with_cache_read"])
        self.assertEqual(2, provenance["with_cache_write"])
        self.assertEqual(1, provenance["with_components"])

    @mock.patch("tokens_cli.dashboard_payload.readers.build_session_index", return_value={})
    @mock.patch("tokens_cli.dashboard_payload.readers.session_title", return_value="")
    @mock.patch("tokens_cli.dashboard_payload.readers.load_session_summaries", return_value={})
    def test_replay_provenance_distinguishes_eligible_and_retained(self, _summaries, _title, _index):
        records = []
        for i in range(250):
            records.append({
                "source": "claude", "ts": f"2026-07-{1 + i // 24:02d}T{i % 24:02d}:00:00+08:00",
                "date": f"2026-07-{1 + i // 24:02d}", "model": "model-a",
                "input": 1, "output": 0, "cache_read": 0, "cache_write": 0,
                "total": i + 1, "session": "session-a", "cwd": "/tmp/main",
            })
        payload = report_dashboard.build_payload(records)
        self.assertEqual(250, payload["provenance"]["replay_eligible"])
        self.assertEqual(200, payload["provenance"]["replay_retained"])
        self.assertEqual(200, len(payload["session_series"]["session-a"]))

        records[200]["session"] = "session-b"
        for index in range(201, 250):
            records[index]["session"] = "session-b"
        payload = report_dashboard.build_payload(records)
        self.assertEqual(250, payload["provenance"]["replay_eligible"])
        self.assertEqual(250, payload["provenance"]["replay_retained"])

    @requires_node
    def test_provenance_helpers_cover_health_freshness_and_capabilities(self):
        script = (ASSETS / "dashboard.js").read_text(encoding="utf-8")
        def extract_function(name):
            start = script.index(f"function {name}(")
            brace = script.index("{", start)
            depth = 0
            for index in range(brace, len(script)):
                if script[index] == "{": depth += 1
                elif script[index] == "}":
                    depth -= 1
                    if depth == 0: return script[start:index + 1]
            self.fail(name)
        helpers = "\n".join(extract_function(name) for name in (
            "coverageRatio", "standardizedComponentCount", "freshnessInfo", "provenanceHealth",
            "capabilityInfo",
        ))
        node_script = r'''
const DATA={generated:'2026-07-27 12:00',range:{since:null,until:null},provenance:{records:100,total:1000,valid_ts:100,with_cwd:80,with_session:90,replay_eligible:90,replay_retained:90,with_input:100,with_output:100,with_cache_read:100,with_cache_write:100,with_components:100,last_day:'2026-07-27',sources:{claude:{records:100,total:1000}}},session_series:{s:[1]}};
''' + helpers + r'''
if(freshnessInfo().key!=='fresh')throw new Error('freshness');
if(provenanceHealth().key!=='full')throw new Error('health');
if(capabilityInfo().find(x=>x.key==='project').status!=='partial')throw new Error('project capability');
DATA.provenance={records:100,valid_ts:100,with_cwd:80,with_session:1,replay_eligible:1,replay_retained:1,with_input:100,with_output:100,with_cache_read:100,with_cache_write:100,with_components:100,sources:{}};
const sparseReplay=capabilityInfo().find(x=>x.key==='session');if(sparseReplay.ratio!==.01||sparseReplay.status!=='partial')throw new Error('session capability denominator');
DATA.provenance={records:100,valid_ts:100,with_cwd:80,with_session:90,replay_eligible:90,replay_retained:90,with_input:100,with_output:100,with_cache_read:100,with_cache_write:100,with_components:0,sources:{}};
if(standardizedComponentCount(DATA.provenance)!==0)throw new Error('component minimum');
if(provenanceHealth().key==='full')throw new Error('cache fields must affect health');
if(capabilityInfo().find(x=>x.key==='reuse').status!=='off')throw new Error('cache fields must affect reuse');
DATA.range.until='2026-07-20';if(freshnessInfo().key!=='range')throw new Error('range freshness');
DATA.provenance={records:0,sources:{}};if(provenanceHealth().key!=='base')throw new Error('empty health');
'''
        result = _node.run_node(node_script, capture_output=True, text=True, check=False)
        self.assertEqual(0, result.returncode, result.stderr)
    def test_signal_lens_data_moments_and_contextual_empty_contracts(self):
        template = report_dashboard._TEMPLATE
        for marker in (
            "Signal Dock", "id=signal-main", "id=signal-pop", "id=signal-action",
            "id=signal-clear", "id=exact-btn", "const signalState", "function dataSignalAttrs(",
            "function signalFromElement(element)", "function effectiveSignal()",
            "function pinnedSignal()", "function currentPinnedSignal()", "function signalPair()", "function signalCompatibility(",
            "function resolveSignalEvidence(signal)", "function signalComparison(",
            "function signalEvidence(signal)", "function signalActions(signal)",
            "function signalVisible(signal)", "function reconcileSignalState()",
            "function applySignalClasses()", "function applySignalLens()", "function bindSignalLens()",
            "data-signal-type", "signal-hot", "signal-related", "signal-dim", "signal-pinned",
            "function emptyStateReason(kind)", "function contextEmptyHTML(kind)",
            "function copyExactValue(label,value)", "id=k-total-copy", "id=k-total-exact",
            "function selectedDailyRows()", "function continuousCalendar(rows,end,count)",
            "function currentActiveStreak(rows,end)", "function longestActiveStreak(rows)",
            "function activeStreakDays(rows,end)", "function trailingQuietDays(rows,end)",
            "function latestMilestone(rows)", "function latestModelRelay(rows)",
            "function projectFirstSeenInRange(projectId)", "function buildMomentEvents()",
            "function momentEventsForRows(rows,events=buildMomentEvents())",
            "function focusMomentDay(day)", "copyExactValue('项目 Token',total)",
        ):
            self.assertIn(marker, template)
        for retired in (
            "Data Moments · 数据时刻", "id=section-moments", "id=moments",
            "function renderDataMoments()", "numberMode", "flowLocked",
            "document.body.dataset.modelDelegated", ".model-hot", ".model-dim",
            "select.dataset.signalPin='true'", "CACHE SAVED", "缓存省量",
        ):
            self.assertNotIn(retired, template)
        self.assertNotIn("navigator.clipboard.writeText(String(lastTotal))", template)
        self.assertIn("signalState.peek=null;signalState.pinnedSignal=null", template)
        self.assertIn("if(el.matches('select,input,textarea,option'))return", template)
        self.assertIn("clear.disabled=!pinned", template)
        self.assertIn("dataSignalAttrs('model',m,pretty(m),v,'composition')", template)
        self.assertIn("dataSignalAttrs('model',m,pretty(m),v,'project',false)", template)
        self.assertIn("CACHE READ", template)

    @requires_node
    def test_pin_peek_signal_helpers_compare_only_compatible_aggregates(self):
        script = (ASSETS / "dashboard.js").read_text(encoding="utf-8")

        def extract_function(name):
            start = script.index(f"function {name}(")
            brace = script.index("{", start)
            depth = 0
            for index in range(brace, len(script)):
                if script[index] == "{": depth += 1
                elif script[index] == "}":
                    depth -= 1
                    if depth == 0: return script[start:index + 1]
            self.fail(f"未找到完整函数: {name}")

        helpers = "\n".join(extract_function(name) for name in (
            "signalCompatibility", "signalComparison", "insightDeltaText",
        ))
        core = (ASSETS / "insight_core.js").read_text(encoding="utf-8")
        node_script = core + r'''
const SIGNAL_COMPATIBILITY={model:new Set(['model']),period:new Set(['period']),project:new Set(['project']),session:new Set(['session'])};
const human=n=>String(Math.round(n));
const evidence={a:{total:100},b:{total:150},project:{total:300}};
function resolveSignalEvidence(signal){return evidence[signal.id];}
''' + helpers + r'''
const compatible=signalComparison({pin:{type:'model',id:'a'},peek:{type:'model',id:'b'}});
if(!compatible.compatible||compatible.delta!==50||compatible.ratio!==.5)throw new Error('compatible delta');
const mixed=signalComparison({pin:{type:'model',id:'a'},peek:{type:'project',id:'project'}});
if(mixed.compatible||!mixed.mixed||!mixed.label.includes('混合类型'))throw new Error('mixed types');
const missing=signalComparison({pin:{type:'model',id:'a'},peek:null});
if(missing.compatible||!missing.label.includes('Peek'))throw new Error('missing peek');
'''
        result = _node.run_node(node_script, capture_output=True, text=True, check=False)
        self.assertEqual(0, result.returncode, result.stderr)

    @requires_node
    def test_pin_peek_uses_local_dim_and_private_body_state(self):
        script = (ASSETS / "dashboard.js").read_text(encoding="utf-8")
        template = report_dashboard._TEMPLATE
        for marker in (
            "const signalState = {peek:null,peekSource:null,pinnedSignal:null",
            "id=signal-pin-summary", "id=signal-peek-summary", "id=signal-delta-summary",
            "scope==='filters'", "canDim=!!root", "pair.pin.type===pair.peek.type",
            "function focusDays()", "focusDays()||Object.keys(DATA.day_details||{})",
            "if(!state.models.has(x[2]))return", "if(!state.models.has(x[0]))return",
            "scopedEntities('project')", "scopedEntities('session')",
        ):
            self.assertIn(marker, template)
        self.assertNotIn("document.body.dataset.signalActive", script)
        self.assertNotRegex(script, r"document\.body\.dataset\.(?:project|session|signalId)")
        self.assertIn("Object.defineProperties(signalState,{preview:", script)
        self.assertIn("pinned:{get(){return this.pinnedSignal;}", script)
        self.assertIn("state.focusPeriod=entering?signal.id:null", script)

        script = (ASSETS / "dashboard.js").read_text(encoding="utf-8")
        def extract_function(name):
            start = script.index(f"function {name}(")
            brace = script.index("{", start)
            depth = 0
            for index in range(brace, len(script)):
                if script[index] == "{": depth += 1
                elif script[index] == "}":
                    depth -= 1
                    if depth == 0: return script[start:index + 1]
            self.fail(name)
        helpers = "\n".join(extract_function(name) for name in (
            "localISO", "continuousCalendar", "currentActiveStreak", "activeStreakDays",
            "longestActiveStreak", "trailingQuietDays", "latestMilestone", "dominantModel",
            "latestModelRelay",
        ))
        node_script = r'''
const state={models:new Set(['a','b'])};const DATA={models:['a','b']};
''' + helpers + r'''
const rows=[
 {period:'2026-07-01',total:600,models:{a:600}},
 {period:'2026-07-02',total:500,models:{a:200,b:300}},
 {period:'2026-07-04',total:10,models:{b:10}}
];
if(currentActiveStreak(rows,'2026-07-04')!==1)throw new Error('gap must break current streak');
if(longestActiveStreak(rows)!==2)throw new Error('longest streak');
const quiet=trailingQuietDays(rows,'2026-07-06');if(quiet.kind!=='quiet'||quiet.days!==2)throw new Error('quiet tail');
const milestone=latestMilestone(rows);if(!milestone||milestone.day!=='2026-07-02'||milestone.value!==1000)throw new Error('milestone');
const relay=latestModelRelay(rows);if(!relay||relay.day!=='2026-07-02'||relay.from!=='a'||relay.to!=='b')throw new Error('relay');
const gapRelay=latestModelRelay([rows[0],rows[2]]);if(gapRelay)throw new Error('gap relay');
const tieRelay=latestModelRelay([{period:'2026-07-01',total:10,models:{a:10}},{period:'2026-07-02',total:20,models:{a:10,b:10}}]);if(tieRelay)throw new Error('tie relay');
state.models.clear();if(trailingQuietDays(rows,'2026-07-06').kind!=='no-observation')throw new Error('empty filter');
'''
        result = _node.run_node(node_script, capture_output=True, text=True, check=False)
        self.assertEqual(0, result.returncode, result.stderr)
    @requires_node
    def test_trend_annotation_rail_maps_merges_and_supports_keyboard(self):
        script = (ASSETS / "dashboard.js").read_text(encoding="utf-8")
        for marker in (
            "function buildMomentEvents()", "function periodForMoment(day,gran)",
            "function momentEventsForRows(rows,events=buildMomentEvents())", "function handleMomentKey(e,markers,index)", 'class="moment-marker', 'class="moment-target"',
            'role="button" aria-label="数据时刻', "moment-marker.moment-active",
            "box.onclick=e=>", "focusMomentDay((marker||target).dataset.momentDay)", "handleMomentKey(e,markers,i)",
            "下一个数据时刻",
        ):
            self.assertIn(marker, report_dashboard._TEMPLATE)

        def extract_function(name):
            start = script.index(f"function {name}(")
            brace = script.index("{", start)
            depth = 0
            for index in range(brace, len(script)):
                if script[index] == "{": depth += 1
                elif script[index] == "}":
                    depth -= 1
                    if depth == 0: return script[start:index + 1]
            self.fail(name)

        helpers = "\n".join(extract_function(name) for name in (
            "localISO", "projectPeriod", "periodForMoment", "momentEventsForRows",
        ))
        node_script = r'''
const state={gran:'week'};
function buildMomentEvents(){return [
 {kind:'milestone',day:'2026-07-01',label:'A',description:'A',icon:'◆'},
 {kind:'project',day:'2026-07-02',label:'B',description:'B',icon:'◇'},
 {kind:'relay',day:'2026-07-08',label:'C',description:'C',icon:'↗'}
];}
''' + helpers + r'''
let rows=[{period:'2026-06-29'},{period:'2026-07-06'}],events=momentEventsForRows(rows);
if(events.length!==2||events[0].events.length!==2||events[1].events.length!==1)throw new Error('weekly merge');
if(events[0].description!=='A；B')throw new Error('merged description');
state.gran='month';rows=[{period:'2026-07-01'}];events=momentEventsForRows(rows);
if(events.length!==1||events[0].events.length!==3)throw new Error('monthly merge');
state.gran='day';rows=[{period:'2026-07-01'},{period:'2026-07-02'},{period:'2026-07-08'}];events=momentEventsForRows(rows);
if(events.length!==3)throw new Error('daily mapping');
'''
        result = _node.run_node(node_script, capture_output=True, text=True, check=False)
        self.assertEqual(0, result.returncode, result.stderr)

        keyboard_helpers = "\n".join(extract_function(name) for name in (
            "describeMoment", "handleMomentKey",
        ))
        keyboard_script = r'''
let focused=null,activated=null,hint='';
const hintEl={set textContent(value){hint=value;},get textContent(){return hint;}};
const markers=[0,1,2].map(index=>({
  __moment:{day:'2026-07-0'+(index+1),description:'moment '+index},
  tabIndex:-1,
  setAttribute(name,value){if(name==='tabindex')this.tabIndex=Number(value);},
  focus(){focused=this;},
}));
const document={
  querySelectorAll(){return markers;},
  getElementById(){return hintEl;},
};
function focusMomentDay(day){activated=day;}
''' + keyboard_helpers + r'''
function event(key){return {key,prevented:false,preventDefault(){this.prevented=true;}};}
let e=event('ArrowRight');if(!handleMomentKey(e,markers,1)||focused!==markers[2]||!e.prevented)throw new Error('ArrowRight');
e=event('ArrowRight');if(!handleMomentKey(e,markers,2)||focused!==markers[2])throw new Error('right boundary');
e=event('ArrowLeft');if(!handleMomentKey(e,markers,0)||focused!==markers[0])throw new Error('left boundary');
e=event('Home');if(!handleMomentKey(e,markers,2)||focused!==markers[0])throw new Error('Home');
e=event('End');if(!handleMomentKey(e,markers,0)||focused!==markers[2])throw new Error('End');
e=event('Enter');if(!handleMomentKey(e,markers,1)||activated!=='2026-07-02'||!e.prevented)throw new Error('Enter');
activated=null;e=event(' ');if(!handleMomentKey(e,markers,0)||activated!=='2026-07-01'||!e.prevented)throw new Error('Space');
e=event('Tab');if(handleMomentKey(e,markers,1)||e.prevented)throw new Error('unhandled key');
'''
        result = _node.run_node(keyboard_script, capture_output=True, text=True, check=False)
        self.assertEqual(0, result.returncode, result.stderr)

    @requires_node
    def test_filtered_top_recomputes_complete_entities_and_drops_zero_rows(self):
        template = report_dashboard._TEMPLATE
        for marker in (
            "function aggregateEntities(days,kind,limit=6)", "function selectedTopEntities(kind)",
            ".filter(row=>row[1]>0)", ".filter(x=>x.total>0)",
            "按当前模型筛选重新计算 Top", "悬停 Peek，点击 Pin 后从 Signal Dock 深入",
        ):
            self.assertIn(marker, template)

        script = (ASSETS / "dashboard.js").read_text(encoding="utf-8")
        start = script.index("function aggregateEntities(")
        end = script.index("\nfunction focusDetail()", start)
        aggregate_helper = script[start:end]
        node_script = r'''
const state={models:new Set(['a'])};
const DATA={day_details:{
  '2026-07-01':{cwds:[['Alpha',70,'alpha',{a:70}],['Beta',90,'beta',{b:90}]],sessions:[['Session Alpha',40,'sa',{a:40}],['Session Beta',80,'sb',{b:80}]]},
  '2026-07-02':{cwds:[['Gamma',80,'gamma',{a:80}],['Alpha',20,'alpha',{a:20,b:50}]],sessions:[['Session Gamma',75,'sg',{a:75}],['Session Alpha',20,'sa',{a:20,b:60}]]},
}};
''' + aggregate_helper + r'''
let projects=aggregateEntities(Object.keys(DATA.day_details),'project');
if(projects.length!==2)throw new Error('zero rows must be removed');
if(projects[0][2]!=='alpha'||projects[0][1]!==90)throw new Error('cross-day project aggregation');
if(projects[1][2]!=='gamma'||projects[1][1]!==80)throw new Error('project ranking');
let sessions=aggregateEntities(Object.keys(DATA.day_details),'session');
if(sessions.length!==2||sessions[0][2]!=='sg'||sessions[0][1]!==75||sessions[1][2]!=='sa'||sessions[1][1]!==60)throw new Error('session aggregation');
state.models=new Set(['b']);projects=aggregateEntities(Object.keys(DATA.day_details),'project');
if(projects.length!==2||projects[0][2]!=='beta'||projects[0][1]!==90||projects[1][2]!=='alpha'||projects[1][1]!==50)throw new Error('model switch ranking');
'''
        result = _node.run_node(node_script, capture_output=True, text=True, check=False)
        self.assertEqual(0, result.returncode, result.stderr)

    def test_data_trail_structure_accessibility_and_motion_contracts(self):
        template = report_dashboard._TEMPLATE
        for marker in (
            "id=trail-open type=button aria-controls=data-trail aria-expanded=false",
            "<aside class=data-trail id=data-trail aria-labelledby=trail-title aria-hidden=true hidden>",
            "id=trail-title tabindex=-1",
            "id=trail-steps aria-label=\"数据寻迹步骤\"",
            "id=trail-status role=status aria-live=polite aria-atomic=true",
            "const trailState = {open:false,step:'scope',reached:0,model:null,opener:null,destination:null,branch:null}",
            "function renderDataTrail()", "function openDataTrail(",
            "function closeDataTrail(", "function trailRoving(event)",
            "function editableTarget(target)", "function globalShortcutBlocked(event)",
            "(trailState.open?'继续':'开始')+' · 数据寻迹'",
            "if(e.key==='i'||e.key==='I')",
            "if(e.key==='Backspace'&&!editableTarget(e.target))",
            "打开 / 返回数据寻迹", "寻迹步骤前后移动", "寻迹选项浏览",
            "选择线索 / 打开证据", "寻迹返回上一步",
            ":root[data-motion=low] .data-trail.open",
            ".data-trail.motion-static .trail-step.done:not(:last-child)::after",
            ":root[data-motion=off] *",
            "@media(prefers-reduced-motion:reduce)",
        ):
            self.assertIn(marker, template)
        trail_start = template.index("<aside class=data-trail")
        trail_tag = template[trail_start:template.index(">", trail_start)]
        self.assertNotIn("role=dialog", trail_tag)
        self.assertNotIn("aria-modal", trail_tag)
        self.assertIn("rail.hidden=true", template)
        self.assertIn("rail.hidden=false", template)
        self.assertIn("rail.setAttribute('aria-hidden','true')", template)
        self.assertIn("rail.setAttribute('aria-hidden','false')", template)
        self.assertIn("document.getElementById('trail-title')?.focus()", template)
        self.assertIn("if(opener&&document.contains(opener))opener.focus()", template)
        self.assertIn("activateTrailDestination(document.getElementById('section-project'),document.getElementById('project-select'))", template)
        self.assertIn("openReplay(id,label)", template)
        self.assertIn("activateTrailDestination(document.getElementById('section-reuse')", template)

    @requires_node
    def test_data_trail_helpers_keep_parallel_evidence_and_exact_composition(self):
        script = (ASSETS / "dashboard.js").read_text(encoding="utf-8")

        def extract_function(name):
            start = script.index(f"function {name}(")
            paren = script.index("(", start)
            paren_depth = 0
            brace = None
            for index in range(paren, len(script)):
                if script[index] == "(":
                    paren_depth += 1
                elif script[index] == ")":
                    paren_depth -= 1
                    if paren_depth == 0:
                        brace = script.index("{", index)
                        break
            self.assertIsNotNone(brace, name)
            depth = 0
            for index in range(brace, len(script)):
                if script[index] == "{":
                    depth += 1
                elif script[index] == "}":
                    depth -= 1
                    if depth == 0:
                        return script[start:index + 1]
            self.fail(name)

        helpers = "\n".join(extract_function(name) for name in (
            "localISO", "periodDays", "stateKey", "memoDerived", "selectedRows",
            "trailScope", "trailDeltaText", "trailModelPrevious",
            "trailEntityEvidence", "trailReuseEvidence",
        ))
        helpers = (ASSETS / "period_core.js").read_text(encoding="utf-8") + "\n" + helpers
        node_script = r'''
let stateRevision=0,derivedRevision=-1,derivedCache={};
const state={gran:'day',models:new Set(['a','b']),focusPeriod:'2026-07-02'};
const trailState={model:'a'};
const DATA={
 models:['a','b'],pretty:{a:'Alpha',b:'Beta'},
 day:[
  {period:'2026-07-01',models:{a:100,b:10},model_calls:{a:2,b:1}},
  {period:'2026-07-02',models:{a:150,b:50},model_calls:{a:3,b:4}},
  {period:'2026-07-03',models:{a:20,b:80},model_calls:{a:1,b:2}}
 ],
 day_details:{
  '2026-07-01':{cwds:[['Project A',70,'p-a',{a:70}],['Project B',40,'p-b',{b:40}]],sessions:[['Session X',20,'s-x',{a:20}],['Session A',10,'p-a',{b:10}]]},
  '2026-07-02':{cwds:[['Project A',90,'p-a',{a:90,b:1}],['Project C',60,'p-c',{a:60}]],sessions:[['Session X',30,'s-x',{a:30}],['Session Y',120,'s-y',{a:120}]]},
  '2026-07-03':{cwds:[['Project Z',999,'p-z',{a:999}]],sessions:[['Session Z',999,'s-z',{a:999}]]}
 },
 reuse:{day:[
  ['2026-07-01',{a:[10,20,30,40,5]}],
  ['2026-07-02',{a:[100,50,25,10,15],b:[1,2,3,4,5]}],
  ['2026-07-03',{a:[7,8,9,10,11]}]
 ]}
};
const pretty=m=>DATA.pretty[m]||m;
const human=n=>String(Math.round(n));
''' + helpers + r'''
const scope=trailScope();
if(scope.period!=='2026-07-02'||scope.total!==200||scope.calls!==7)throw new Error('focused scope totals and calls');
if(scope.previous.period!=='2026-07-01'||scope.previous.total!==110||scope.delta!==90)throw new Error('same-granularity previous row');
if(scope.days.length!==1||scope.days[0]!=='2026-07-02')throw new Error('focused day scope');
if(scope.models.length!==2||scope.models[0].model!=='a'||scope.models[0].total!==150||scope.models[0].calls!==3)throw new Error('model evidence');
const previous=trailModelPrevious('a',scope);if(previous.total!==100||previous.calls!==2)throw new Error('model previous');
if(trailDeltaText(null,null)!=='无可比较上一期')throw new Error('missing previous copy');
if(!trailDeltaText(0,previous).includes('持平'))throw new Error('flat copy');
if(!trailDeltaText(12,previous).includes('增加 12 tk'))throw new Error('increase copy');
if(!trailDeltaText(-7,previous).includes('减少 7 tk'))throw new Error('decrease copy');
const projects=trailEntityEvidence('project','a',scope),sessions=trailEntityEvidence('session','a',scope);
if(projects.length!==2||projects[0].id!=='p-a'||projects[0].total!==90||projects[1].id!=='p-c')throw new Error('project aggregation');
if(sessions.length!==2||sessions[0].id!=='s-y'||sessions[0].total!==120||sessions[1].id!=='s-x')throw new Error('session aggregation');
if(projects.some(project=>Object.prototype.hasOwnProperty.call(project,'session')))throw new Error('project/session pairing invented');
if(sessions.some(session=>Object.prototype.hasOwnProperty.call(session,'project')))throw new Error('session/project pairing invented');
const reuse=trailReuseEvidence('a',scope);
if(reuse.matched!==1||reuse.total!==200||reuse.parts.join(',')!=='100,50,25,10,15')throw new Error('focused composition');
if(reuse.parts[4]!==15)throw new Error('Other hidden');
state.focusPeriod=null;derivedCache={};derivedRevision=-1;const allScope=trailScope(),allReuse=trailReuseEvidence('a',allScope);
if(allScope.total!==410||allScope.calls!==13||allReuse.total!==350||allReuse.parts.join(',')!=='117,78,64,60,31')throw new Error('full-range aggregation');
'''
        result = _node.run_node(node_script, capture_output=True, text=True, check=False)
        self.assertEqual(0, result.returncode, result.stderr)

    @requires_node
    def test_data_trail_capability_rebase_keyboard_and_privacy_contracts(self):
        script = (ASSETS / "dashboard.js").read_text(encoding="utf-8")

        def extract_function(name):
            start = script.index(f"function {name}(")
            paren = script.index("(", start)
            paren_depth = 0
            brace = None
            for index in range(paren, len(script)):
                if script[index] == "(":
                    paren_depth += 1
                elif script[index] == ")":
                    paren_depth -= 1
                    if paren_depth == 0:
                        brace = script.index("{", index)
                        break
            self.assertIsNotNone(brace, name)
            depth = 0
            for index in range(brace, len(script)):
                if script[index] == "{":
                    depth += 1
                elif script[index] == "}":
                    depth -= 1
                    if depth == 0:
                        return script[start:index + 1]
            self.fail(name)

        helpers = "\n".join(extract_function(name) for name in (
            "coverageRatio", "standardizedComponentCount", "capabilityInfo",
            "capabilityReason", "trailEntityEvidence", "trailReuseEvidence",
            "trailEvidenceAvailability", "reconcileTrailState", "trailRoving",
            "editableTarget",
        ))
        node_script = r'''
const state={gran:'day',models:new Set(['a']),focusPeriod:null};
const trailState={open:true,step:'destination',reached:3,model:'a',opener:null,destination:'project',branch:'project'};
const TRAIL_STEPS=['scope','model','evidence','destination'];
let announcement='';function trailAnnounce(message){announcement=message;}
const DATA={
 day_details:{'2026-07-01':{cwds:[],sessions:[]}},
 reuse:{day:[]},
 provenance:{records:10,with_cwd:0,with_session:0,replay_retained:0,with_components:0,sources:{codex:{records:10}}}
};
function trailScope(){return {period:null,days:['2026-07-01']};}
''' + helpers + r'''
let result=trailEvidenceAvailability('project');if(result.available||!result.reason.includes('cwd')||!result.reason.includes('codex'))throw new Error('project provenance reason');
result=trailEvidenceAvailability('session');if(result.available||!result.reason.includes('session')||!result.reason.includes('codex'))throw new Error('session provenance reason');
result=trailEvidenceAvailability('reuse');if(result.available||!result.reason.includes('input/output/cache read/cache write')||!result.reason.includes('codex'))throw new Error('reuse provenance reason');
trailState.model=null;reconcileTrailState();if(trailState.step!=='model'||trailState.reached!==1)throw new Error('missing model rebase');
trailState.model='a';trailState.step='destination';trailState.reached=3;trailState.branch=null;reconcileTrailState();if(trailState.step!=='evidence'||trailState.reached!==2)throw new Error('missing branch rebase');
trailState.model='a';trailState.step='destination';trailState.reached=3;trailState.branch='project';state.models.clear();reconcileTrailState();if(trailState.model!==null||trailState.branch!==null||trailState.destination!==null||trailState.step!=='model'||trailState.reached!==1||!announcement.includes('不在全局筛选'))throw new Error('filtered model rebase');
let focused=null;const items=[0,1,2].map(index=>({tabIndex:index?-1:0,dataset:{trailRoving:index?'-1':'0'},disabled:index===1,parentElement:null,focus(){focused=this;}}));
const root={querySelectorAll(){return items.filter(item=>!item.disabled);}};items.forEach(item=>item.parentElement=root);
const target=items[0];target.closest=selector=>selector==='[data-trail-roving]'?target:null;
const event={target,key:'End',prevented:false,preventDefault(){this.prevented=true;}};
if(!trailRoving(event)||focused!==items[2]||!event.prevented||items[2].tabIndex!==0)throw new Error('roving End');
if(!editableTarget({tagName:'INPUT'})||!editableTarget({tagName:'select'})||!editableTarget({tagName:'DIV',isContentEditable:true})||editableTarget({tagName:'BUTTON'}))throw new Error('editable guard');
'''
        result = _node.run_node(node_script, capture_output=True, text=True, check=False)
        self.assertEqual(0, result.returncode, result.stderr)

        view_start = script.index("function viewParams()")
        view_end = script.index("\nfunction viewURL()", view_start)
        view_params = script[view_start:view_end]
        for forbidden in ("trailState", "trail", "cwd", "session"):
            self.assertNotIn(forbidden, view_params)
        storage_keys = {
            key for key in re.findall(r"tk-[a-z0-9-]+", report_dashboard._TEMPLATE)
            if key not in (
                "tk-motion-change", "tk-border-beam", "tk-kpi-roll",
                "tk-nf", "tk-nf-static", "tk-nf-slot", "tk-nf-digit", "tk-nf-track",
                "tk-flip-moving", "tk-has-thumb", "tk-seg-thumb",
                "tk-copy-morph", "tk-copy-icons", "tk-ico-copy", "tk-ico-check",
                "tk-bar-sheen", "tk-bento-enter",
                "tk-enter", "tk-enter-1", "tk-enter-2", "tk-enter-3", "tk-enter-4",
            )
            and not key.startswith(("tk-glass-", "tk-cmdk-"))
            and (key == "tk-budget-v1" or not key.startswith("tk-budget-"))
        }
        self.assertEqual(
            {"tk-theme", "tk-motion", "tk-mods", "tk-sources-v1", "tk-achievements-v2", "tk-almanac-v1", "tk-lang", "tk-cost-v1", "tk-budget-v1", "tk-credits-v1", "tk-subscriptions-v1", "tk-hud-v1", "tk-dig-v1", "tk-sub-v1", "tk-mountain-v1", "tk-pricing-sync-v1"},
            storage_keys,
        )
        self.assertIn("JSON.stringify({c:hudPrefs.c,r:Math.round(hudPrefs.r),b:Math.round(hudPrefs.b)})", script)
        self.assertNotIn("localStorage.setItem('tk-trail", script)
        self.assertNotIn("localStorage.getItem('tk-trail", script)
        self.assertIn("项目和会话是平行聚合，不是已证明的关联", script)
        self.assertIn("回放不会按寻迹模型或时光探针周期裁剪；每会话最多保留最近 200 轮", script)
        self.assertIn("Other 是标准化分量与来源 total 对齐后的剩余量，非零时不会隐藏", script)

    def test_data_trail_anonymized_html_contains_only_pseudonyms(self):
        records = self.sensitive_records()
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(report_dashboard.config, "OUT_DIR", tmp):
                path = Path(report_dashboard.write_dashboard(
                    records,
                    since="2026-07-01",
                    until="2026-07-02",
                    sources=["claude"],
                    anonymize=True,
                ))
            html = path.read_text(encoding="utf-8")
        self.assertIn("数据寻迹", html)
        self.assertIn("Project-", html)
        self.assertIn("Session-", html)
        for sensitive in (
            "/synthetic/private-project",
            "private-project",
            "synthetic-session-sensitive",
        ):
            self.assertNotIn(sensitive, html)


class SessionContextTests(unittest.TestCase):
    def _records(self):
        def rec(day, ts, sid, cwd, source, total, model="model-a"):
            return {
                "source": source,
                "ts": ts,
                "date": day,
                "model": model,
                "input": total,
                "output": 0,
                "cache_read": 0,
                "cache_write": 0,
                "total": total,
                "session": sid,
                "cwd": cwd,
            }
        return [
            rec("2026-07-01", "2026-07-01T01:00:00+08:00", "s1", "/syn/proj-a", "claude", 100),
            rec("2026-07-02", "2026-07-02T01:00:00+08:00", "s1", "/syn/proj-b", "claude", 40),
            rec("2026-07-03", "2026-07-03T01:00:00+08:00", "s1", "/syn/proj-a", "codex", 10),
            rec("2026-07-02", "2026-07-02T02:00:00+08:00", "s2", "/syn/proj-b", "claude", 50, model="model-b"),
        ]

    def test_session_context_dominant_multi_source_and_dates(self):
        payload = dashboard_payload.build_payload(self._records())
        ctx = payload["session_context"]["s1"]
        self.assertEqual("syn/proj-a", ctx["p"])
        self.assertTrue(ctx["pm"])
        self.assertEqual(["claude", "codex"], ctx["s"])
        self.assertEqual("2026-07-01", ctx["d0"])
        self.assertEqual("2026-07-03", ctx["d1"])
        s2 = payload["session_context"]["s2"]
        self.assertFalse(s2["pm"])
        self.assertEqual("syn/proj-b", s2["p"])

    def test_report_sources_are_not_overwritten_by_session_context(self):
        claude = self._records()[0]
        codex = dict(claude, source="codex", session="", cwd="")
        for records in ([claude, codex], [codex, claude]):
            for sources in (None, ["claude"], ["claude", "codex"]):
                with self.subTest(sources=sources, first_source=records[0]["source"]):
                    payload = dashboard_payload.build_payload(
                        records, sources=sources, session_titles={},
                    )
                    self.assertEqual(sources or [], payload["source"])
                    self.assertEqual(["claude"], payload["session_context"]["s1"]["s"])
                    self.assertEqual({"claude": 100, "codex": 100}, payload["achievement_stats"]["source_totals"])

    def test_dominant_project_tie_is_stable(self):
        records = [
            {"source": "claude", "ts": "2026-07-01T01:00:00+08:00", "date": "2026-07-01",
             "model": "model-a", "input": 50, "output": 0, "cache_read": 0, "cache_write": 0,
             "total": 50, "session": "tie", "cwd": "/syn/zeta"},
            {"source": "claude", "ts": "2026-07-01T02:00:00+08:00", "date": "2026-07-01",
             "model": "model-a", "input": 50, "output": 0, "cache_read": 0, "cache_write": 0,
             "total": 50, "session": "tie", "cwd": "/syn/alpha"},
        ]
        first = dashboard_payload.build_payload(records)["session_context"]["tie"]
        second = dashboard_payload.build_payload(list(reversed(records)))["session_context"]["tie"]
        self.assertEqual("syn/alpha", first["p"])
        self.assertEqual(first, second)

    def test_session_context_respects_range(self):
        payload = dashboard_payload.build_payload(
            self._records(), since="2026-07-02", until="2026-07-03",
        )
        ctx = payload["session_context"]["s1"]
        self.assertEqual("2026-07-02", ctx["d0"])
        self.assertEqual("2026-07-03", ctx["d1"])
        s2 = payload["session_context"]["s2"]
        self.assertEqual("2026-07-02", s2["d0"])

    def test_session_context_anonymized_has_no_raw_identifiers(self):
        payload = dashboard_payload.build_payload(self._records(), anonymize=True)
        for ctx in payload["session_context"].values():
            self.assertTrue(ctx["p"].startswith("Project-") or ctx["p"] == "")
            self.assertNotIn("/syn/", ctx["p"])
        for key in payload["session_context"]:
            self.assertTrue(key.startswith("Session-"))

    def test_empty_label_instead_of_short_uuid(self):
        payload = dashboard_payload.build_payload(self._records(), session_titles={})
        day = payload["day_details"]["2026-07-01"]
        for row in day["sessions"]:
            self.assertEqual("", row[0])
        for row in day["top_sessions"]:
            self.assertEqual("", row[0])
        self.assertEqual("", day["flow"]["model_session"][0][1])

    def test_injected_titles_are_sanitized(self):
        payload = dashboard_payload.build_payload(
            self._records(),
            session_titles={
                "s1": "This session is being continued from a previous conversation",
                "s2": "优化导入向导",
            },
        )
        labels = {
            row[2]: row[0]
            for row in payload["day_details"]["2026-07-02"]["sessions"]
        }
        self.assertEqual("", labels["s1"])
        self.assertEqual("优化导入向导", labels["s2"])

    def test_injected_titles_do_not_read_logs(self):
        def boom(*args, **kwargs):
            raise AssertionError("log read")
        with mock.patch.object(dashboard_payload.readers, "session_title", boom), \
                mock.patch.object(dashboard_payload.readers, "load_session_summaries", boom), \
                mock.patch.object(dashboard_payload.readers, "build_session_index", boom):
            payload = dashboard_payload.build_payload(
                self._records(), session_titles={"s1": "修复登录"},
            )
        labels = {
            row[2]: row[0]
            for row in payload["day_details"]["2026-07-02"]["sessions"]
        }
        self.assertEqual("修复登录", labels["s1"])

    def test_bad_sidecar_non_string_falls_back_without_crash(self):
        with mock.patch.object(dashboard_payload.readers, "load_session_summaries",
                               return_value={"s1": 42}), \
                mock.patch.object(dashboard_payload.readers, "build_session_index",
                                  return_value={}), \
                mock.patch.object(dashboard_payload.readers, "session_title",
                                  return_value=""):
            payload = dashboard_payload.build_payload(self._records())
        labels = {
            row[2]: row[0]
            for row in payload["day_details"]["2026-07-02"]["sessions"]
        }
        self.assertEqual("", labels["s1"])

    def test_anonymize_priority_ignores_injected_titles(self):
        records = [
            {"source": "claude", "ts": "2026-07-01T01:00:00+08:00", "date": "2026-07-01",
             "model": "model-a", "input": 10, "output": 0, "cache_read": 0, "cache_write": 0,
             "total": 10, "session": "s1", "cwd": "/syn/private-project"},
        ]
        payload = dashboard_payload.build_payload(
            records, anonymize=True, session_titles={"s1": "真实敏感标题"},
        )
        row = payload["day_details"]["2026-07-01"]["sessions"][0]
        self.assertNotEqual("真实敏感标题", row[0])
        self.assertTrue(row[0].startswith("Session-"))

    def test_session_context_wire_roundtrip(self):
        payload = dashboard_payload.build_payload(self._records())
        wire = dashboard_wire.encode_payload(payload)
        decoded = dashboard_wire.decode_payload(wire)
        self.assertEqual(payload["session_context"], decoded["session_context"])

    def test_legacy_payload_without_session_context_still_decodes(self):
        legacy = {"v": 1, "s": [], "d": {"range": {}}}
        wire = dashboard_wire.encode_payload(legacy)
        decoded = dashboard_wire.decode_payload(wire)
        self.assertNotIn("session_context", decoded)


class DashboardGlassA11yPrintTests(unittest.TestCase):
    """Contracts for restrained Apple Liquid Glass a11y & print CSS rules."""

    def test_a11y_and_print_media_rules_present(self):
        css = (ASSETS / "dashboard.css").read_text(encoding="utf-8")
        marker = "/* ===== Accessibility & Print (Apple HIG) ===== */"
        tail_marker = "/* ===== 暗色模式苹果中性灰阶与材质收口（浅色模式不触动） ===== */"
        self.assertIn(marker, css)
        self.assertIn(tail_marker, css)
        block = css.split(marker, 1)[1].split(tail_marker, 1)[0]

        # Reduced transparency: covers late high-specificity header.topbar and .chart-tooltip
        self.assertIn("@media (prefers-reduced-transparency:reduce){", block)
        self.assertIn("@media (prefers-reduced-transparency:reduce) and (prefers-color-scheme:dark){", block)
        self.assertIn("header.topbar,.popover,.chart-tooltip,.view-pop,.signal-pop,.probe", block)
        self.assertIn("-webkit-backdrop-filter:none!important;backdrop-filter:none!important", block)
        self.assertIn(":root[data-theme=dark]{--glass-bg:var(--bg-surface)}", block)

        # Increased contrast: both themes + keyboard focus ring
        self.assertIn("@media (prefers-contrast:more){", block)
        self.assertIn("@media (prefers-contrast:more) and (prefers-color-scheme:dark){", block)
        self.assertIn(":focus-visible{outline:2px solid var(--accent)!important;outline-offset:2px!important}", block)

        # Print/PDF export: ink-saving white surface, hidden chrome, preserved charts
        self.assertIn("@media print{", block)
        self.assertIn("color-scheme:light", block)
        for token in ("--bg-surface-alt:#F2F2F7", "--bg-elevated:#FFF", "--track:#E5E5EA", ".bento-share-modal"):
            self.assertIn(token, block)
        self.assertIn(".topbar-controls", block)
        self.assertIn(".bento-glass-dock", block)
        self.assertIn(".tk-cmdk-modal", block)
        self.assertIn("break-inside:avoid", block)
        self.assertIn("print-color-adjust:exact", block)
        self.assertIn("svg,canvas{max-width:100%!important;height:auto!important;break-inside:avoid}", block)

        # All CSS variables referenced by the new block must be statically defined
        css_no_comments = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
        defined = set(re.findall(r"(--[a-zA-Z0-9_-]+)\s*:", css_no_comments))
        refs = set(re.findall(r"var\(\s*(--[a-zA-Z0-9_-]+)", block))
        self.assertEqual(set(), refs - defined)

        # Lightweight increment budget (< 3.5 KB)
        self.assertLess(len(block.encode("utf-8")), 3584)

    def test_dashboard_css_integrity_and_no_external_assets(self):
        raw = (ASSETS / "dashboard.css").read_text(encoding="utf-8")
        css = re.sub(r"/\*.*?\*/", "", raw, flags=re.S)
        self.assertEqual(css.count("{"), css.count("}"))
        self.assertEqual([], re.findall(r"https?://", css))
        self.assertEqual([], re.findall(r"/Users/|/home/|C:\\\\", raw))
        # Known legacy / JS-injected inline custom properties only
        defined = set(re.findall(r"(--[a-zA-Z0-9_-]+)\s*:", css))
        refs = set(re.findall(r"var\(\s*(--[a-zA-Z0-9_-]+)", css))
        allowed_dynamic = {
            "--delta-color", "--hud-b", "--hud-r", "--leader-share", "--line",
            "--mc", "--mx", "--my", "--season-color", "--season-span",
            "--sheen-op", "--sheen-x", "--sheen-y", "--surface-solid", "--text",
            "--tilt-x", "--tilt-y", "--tk-glass-mx", "--tk-glass-my",
            "--trail-color", "--warn",
        }
        self.assertEqual(set(), (refs - defined) - allowed_dynamic)
        # Rendered HTML embeds the new a11y/print CSS cleanly
        html = report_dashboard.render_dashboard({"v": 1, "s": [], "d": {}})
        for token in (
            "@media (prefers-reduced-transparency:reduce){",
            "@media (prefers-contrast:more){",
            "@media print{",
        ):
            self.assertIn(token, html)


class DashboardWave59MotionTests(unittest.TestCase):
    """Contracts for Wave 59 zero-dependency Apple Liquid Glass motion craft."""

    def test_apple_bezier_tokens_and_optical_rim_parity(self):
        css_raw = (ASSETS / "dashboard.css").read_text(encoding="utf-8")
        css = re.sub(r"/\*.*?\*/", "", css_raw, flags=re.S)
        for token in (
            "--ease-apple-out:cubic-bezier(0.22,1,0.36,1)",
            "--ease-apple-in-out:cubic-bezier(0.42,0,0.2,1)",
            "--ease-apple-overshoot:cubic-bezier(0.34,1.32,0.64,1)",
        ):
            self.assertIn(token, css)
        # Optical rim defined for light and both dark scopes identically
        self.assertGreaterEqual(css.count("--tk-glass-rim-optical:"), 3)
        dark_vals = re.findall(
            r"--tk-glass-rim-optical:([^;]+rgba\(218,236,255[^;]+);", css
        )
        self.assertEqual(2, len(dark_vals))
        self.assertEqual(dark_vals[0], dark_vals[1])

    def test_motion_block_fallbacks_and_budget(self):
        css = (ASSETS / "dashboard.css").read_text(encoding="utf-8")
        marker = "/* ===== Wave 59: Apple Liquid Glass Motion Craft ===== */"
        tail_marker = "/* ===== Accessibility & Print (Apple HIG) ===== */"
        self.assertIn(marker, css)
        self.assertIn(tail_marker, css)
        block = css.split(marker, 1)[1].split(tail_marker, 1)[0]
        self.assertLess(len(block.encode("utf-8")), 5120)
        for required in (
            "@media (prefers-reduced-motion:reduce){",
            ':root[data-motion="off"]',
            "@media (prefers-reduced-transparency:reduce),(forced-colors:active){",
            "@media (prefers-contrast:more){",
            "@media print{",
            ".tk-nf-digit",
            ".tk-nf-track",
            ".tk-flip-moving",
            ".tk-seg-thumb",
            ".tk-copy-morph",
            ".tk-bar-sheen",
            ".tk-enter",
        ):
            self.assertIn(required, block)
        # R182 P1: sheen pseudo-element hidden under reduced-motion (no static white stripe)
        rm_lines = [ln for ln in block.splitlines() if ln.startswith("@media (prefers-reduced-motion:reduce){")]
        self.assertEqual(1, len(rm_lines))
        self.assertIn(".tk-nf-track,.bar-fill.tk-bar-sheen::after{display:none!important}", rm_lines[0])
        self.assertNotIn(".bar-fill.tk-bar-sheen::after{animation:none!important", rm_lines[0])
        # R182 P2-2: forced-colors outline + print fallback for active thumb buttons
        self.assertIn("@media (forced-colors:active){.dock-ranges button[aria-pressed=\"true\"],.tk-has-thumb button[aria-pressed=\"true\"]{outline:2px solid Highlight}}", block)
        self.assertIn(".tk-has-thumb button[aria-pressed=\"true\"]{background:var(--fill-control)!important", block)
        # R182 P2-3: reduced-transparency box-shadow:none wins over prefers-contrast
        self.assertIn("@media (prefers-contrast:more) and (prefers-reduced-transparency:no-preference){", block)
        # R182 P3-4: mobile metric-seg thumb inset matches 4px padding
        self.assertIn("@media (max-width:639px){.metric-seg.tk-has-thumb .tk-seg-thumb{top:4px;height:calc(100% - 8px)}}", block)
        # No new backdrop-filter and no infinite animations in Wave 59 block
        self.assertNotIn("backdrop-filter", block)
        self.assertNotIn("infinite", block)
        self.assertEqual([], re.findall(r"https?://|/Users/|/home/|C:\\\\", block))

    def test_js_primitives_template_markup_and_rendered_html(self):
        js = (ASSETS / "bento_main.js").read_text(encoding="utf-8")
        tpl = (ASSETS / "template.html").read_text(encoding="utf-8")
        for sym in (
            "function renderCompactNumberFlow(",
            "function animateListFlip(",
            "function syncSegmentedThumb(",
            "function triggerCacheBarSheen(",
            "function triggerCopyMorph(",
            "function runBentoEntrance(",
            "bento-share-copy-label",
            "dock-ranges",
            "bento-share-aspect-seg",
            "bento-share-skin-seg",
            "cancelAnimationFrame(nfRaf.get(el))",
            "rc.height>0",
            "if(!btn)seg.classList.remove('tk-has-thumb')",
            "if (!shareModalIsOpen()) return;",
        ):
            self.assertIn(sym, js)
        self.assertIn("translate3d(0,${-(sd[i++]??0)*10}%,0)", js)
        self.assertIn('id="bento-share-copy"', tpl)
        self.assertIn('tk-copy-morph', tpl)
        self.assertIn('aria-hidden="true"', tpl)
        self.assertIn('id="bento-share-copy-label">复制图片</span>', tpl)
        self.assertEqual([], re.findall(r"/Users/|/home/|C:\\\\", js))
        html = report_dashboard.render_dashboard({"v": 1, "s": [], "d": {}})
        self.assertIn("--ease-apple-out", html)
        self.assertIn("renderCompactNumberFlow", html)
        self.assertIn("tk-copy-morph", html)
