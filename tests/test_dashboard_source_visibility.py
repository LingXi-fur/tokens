"""Playwright runtime tests for per-tool visibility toggles and stale-expired quota auto-hide.

Synthetic-only fixture covering:
- Visible Tools toggles in #mods-pop (#sources-section / #sources-list)
- localStorage persistence (tk-sources-v1), unknown/corrupt resilience, and last-tool lock
- Header #hidden-sources-pill restore and bilingual zh/en labels
- [data-all-tools-badge] visibility (including conditional mixed-source value comparison badge)
- Client-side filtering across KPIs, filters, table, daily models, other_models,
  reuse river, cost ledger, request models & route map, value comparison, task cost, and quota HUD
- CSV exports (exportCSV, exportDailyCSV, exportCostCSV) always including all tools + tooltips
- Automatic hiding of stale-expired quota rows (independent of tool visibility)
"""
from tests import _hermetic  # noqa: F401

import csv
import io
import json
import os
import re
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
sys.path.insert(0, str(SRC))

from tokens_cli import dashboard_wire, report_dashboard  # noqa: E402

try:
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover
    sync_playwright = None

TZ = ZoneInfo("Asia/Shanghai")
CJK = re.compile(r"[\u3400-\u9fff]")


def make_record(source, date, hour, model, inp, out, cr, cw=0, thoughts=0,
                session="sess-1", cwd="/synthetic/repo", request_model=None):
    total = inp + out + cr + cw + thoughts
    rec = {
        "source": source,
        "ts": f"{date}T{hour:02d}:15:00+08:00",
        "date": date,
        "model": model,
        "input": inp,
        "output": out,
        "cache_read": cr,
        "cache_write": cw,
        "thoughts": thoughts,
        "total": total,
        "billing": {
            "v": 1,
            "uncertain": False,
            "parts": [inp, out, cr, cw, thoughts],
        },
        "session": session,
        "cwd": cwd,
    }
    if request_model:
        rec["request_model"] = request_model
    return rec


def freeze_motion(page):
    page.evaluate("() => document.documentElement.setAttribute('data-motion', 'off')")


@unittest.skipIf(sync_playwright is None, "Playwright is not installed")
class DashboardSourceVisibilityTests(unittest.TestCase):
    BROWSER = os.environ.get("TOKENS_DASHBOARD_BROWSER", "chromium")

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        # Synthetic records across 3 sources: claude, codex, gemini.
        # - claude-opus-5.5: claude-only (2000 on day 1, 1000 on day 2 = 3000)
        # - gpt-6.2-sol: codex-only (1500 on day 1, 500 on day 2 = 2000)
        # - claude-sonnet-5.5: MIXED on day 1 (claude 600 + codex 400 = 1000)
        # - gemini-4-neon: gemini-only (800 on day 2)
        # - 10 extra small models to force 'other' bucket, or we also inject explicit other_models
        records = [
            # Day 1 (2026-07-01)
            make_record("claude", "2026-07-01", 9, "claude-opus-5.5",
                        1000, 500, 400, 100, 0, session="s-cl-1",
                        request_model="claude-opus-5-5-req"),
            make_record("claude", "2026-07-01", 10, "claude-sonnet-5.5",
                        300, 150, 150, 0, 0, session="s-cl-2"),
            make_record("codex", "2026-07-01", 11, "claude-sonnet-5.5",
                        200, 100, 100, 0, 0, session="s-cx-1"),
            make_record("codex", "2026-07-01", 12, "gpt-6.2-sol",
                        900, 300, 300, 0, 0, session="s-cx-2",
                        request_model="gpt-6.2-req"),
            # Day 2 (2026-07-02)
            make_record("claude", "2026-07-02", 9, "claude-opus-5.5",
                        500, 250, 250, 0, 0, session="s-cl-3",
                        request_model="claude-opus-5-5-req"),
            make_record("codex", "2026-07-02", 10, "gpt-6.2-sol",
                        300, 100, 100, 0, 0, session="s-cx-3",
                        request_model="gpt-6.2-req"),
            make_record("gemini", "2026-07-02", 14, "gemini-4-neon",
                        400, 200, 100, 0, 100, session="s-gm-1"),
            # Two extra small earlier models (claude + gemini) that overflow into 'other'
            make_record("claude", "2026-07-01", 6, "tiny-claude-other",
                        60, 40, 0, 0, 0, session="s-cl-4"),
            make_record("gemini", "2026-07-01", 7, "tiny-gemini-other",
                        50, 30, 0, 0, 0, session="s-gm-2"),
        ]
        # Totals:
        # claude: 2000 + 600 + 1000 + 100 = 3700 (4 calls)
        # codex:  400 + 1500 + 500 = 2400 (3 calls)
        # gemini: 800 + 80 = 880 (2 calls)
        # ALL:    6980 (9 calls)
        generated_at = datetime(2026, 7, 2, 18, 0, tzinfo=TZ)
        with mock.patch(
            "tokens_cli.dashboard_payload.MODEL_IDENTITY_CAPACITY", 4
        ), mock.patch(
            "tokens_cli.dashboard_payload.readers.build_session_index",
            return_value={},
        ), mock.patch(
            "tokens_cli.dashboard_payload.readers.session_title",
            return_value="",
        ), mock.patch(
            "tokens_cli.dashboard_payload.readers.load_session_summaries",
            return_value={},
        ):
            payload = report_dashboard.build_payload(
                records,
                since="2026-07-01",
                until="2026-07-02",
                sources=["claude", "codex", "gemini"],
                generated_at=generated_at,
                include_quota=False,
            )

        # Inject synthetic request_models (source-tagged)
        payload["request_models"] = [
            {"source": "claude", "request": "claude-opus-5-5-req",
             "model": "claude-opus-5.5", "calls": 2, "total": 3000},
            {"source": "codex", "request": "gpt-6.2-req",
             "model": "gpt-6.2-sol", "calls": 2, "total": 2000},
        ]

        # Inject synthetic outcomes (models + sources + tasks)
        payload["outcomes"] = {
            "status": "ok",
            "reasons": {},
            "totals": {
                "sessions": 9,
                "sessions_without_commits": 1,
                "cost": 12.0,
                "settled_cost": 10.0,
                "rework_tax": 1.0,
                "retained_per_dollar": 45.0,
                "retained_per_dollar_settled": 45.0,
            },
            "days": [
                {"day": "2026-07-01", "commits": 2, "added": 200, "surviving": 180},
                {"day": "2026-07-02", "commits": 1, "added": 100, "surviving": 0},
            ],
            "models": [
                {
                    "model": "claude-opus-5.5", "sessions": 4, "cost": 6.0,
                    "settled_cost": 5.0, "commits": 2.0, "added": 150.0,
                    "surviving": 120.0, "pending_added": 20.0,
                    "retained_per_dollar": 24.0, "rework_tax": 0.4,
                    "low_sample": False, "aliases": [],
                },
                {
                    "model": "claude-sonnet-5.5", "sessions": 4, "cost": 3.0,
                    "settled_cost": 2.5, "commits": 1.0, "added": 80.0,
                    "surviving": 60.0, "pending_added": 10.0,
                    "retained_per_dollar": 24.0, "rework_tax": 0.2,
                    "low_sample": False, "aliases": [],
                },
                {
                    "model": "gpt-6.2-sol", "sessions": 4, "cost": 3.0,
                    "settled_cost": 2.5, "commits": 1.0, "added": 70.0,
                    "surviving": 50.0, "pending_added": 5.0,
                    "retained_per_dollar": 20.0, "rework_tax": 0.4,
                    "low_sample": False, "aliases": [],
                },
            ],
            "sources": [
                {
                    "source": "claude", "sessions": 5, "cost": 7.5,
                    "settled_cost": 6.0, "commits": 2.0, "added": 180.0,
                    "surviving": 140.0, "pending_added": 20.0,
                    "retained_per_dollar": 23.3, "rework_tax": 0.5,
                    "low_sample": False,
                },
                {
                    "source": "codex", "sessions": 4, "cost": 4.5,
                    "settled_cost": 4.0, "commits": 1.0, "added": 120.0,
                    "surviving": 90.0, "pending_added": 15.0,
                    "retained_per_dollar": 22.5, "rework_tax": 0.5,
                    "low_sample": False,
                },
                {
                    "source": "gemini", "sessions": 2, "cost": 1.2,
                    "settled_cost": 1.0, "commits": 0.5, "added": 30.0,
                    "surviving": 20.0, "pending_added": 0.0,
                    "retained_per_dollar": 20.0, "rework_tax": 0.1,
                    "low_sample": True,
                },
            ],
            "tasks": {
                "available": True,
                "loading": False,
                "agents": [
                    {
                        "agent": "claude-code", "tasks": 4, "merged_tasks": 4,
                        "avg_cost_merged": 1.2, "median_cost_merged": 1.1,
                        "rework_rate": 0.25, "avg_rework": 0.5,
                        "avg_tokens": 2000, "unmatched_tasks": 0,
                    },
                    {
                        "agent": "codex", "tasks": 3, "merged_tasks": 3,
                        "avg_cost_merged": 2.4, "median_cost_merged": 2.0,
                        "rework_rate": 0.67, "avg_rework": 1.7,
                        "avg_tokens": 3000, "unmatched_tasks": 0,
                    },
                ],
                "top_tasks": [
                    {
                        "id": "t-cx-1", "title": "Codex heavy task",
                        "agent": "codex", "cost": 3.5, "tokens": 4000,
                        "merged": True, "rework_count": 2,
                    },
                    {
                        "id": "t-cl-1", "title": "Claude clean task",
                        "agent": "claude-code", "cost": 1.8, "tokens": 2500,
                        "merged": True, "rework_count": 0,
                    },
                ],
                "evidence": {"worktree": 5, "command": 2, "time_window": 0},
            },
        }

        # Inject synthetic quota with:
        # 1. Active codex 5h window (shown)
        # 2. Fresh-expired codex week window (observed 1d ago < 7d window -> shown)
        # 3. Stale-expired codex 5h window (observed 8h ago > 5h window -> AUTO-HIDDEN!)
        # 4. Expired codex window with missing observed_at (conservatively shown)
        # 5. Active claude 5h window (shown unless claude is hidden)
        payload["quota"] = {
            "generated_at": "2026-07-02T18:00:00+08:00",
            "codex": [
                {
                    "plan": "plus",
                    "limit": "codex",
                    "window": "5h",
                    "window_minutes": 300,
                    "used_percent": 42,
                    "observed_at": "2026-07-02T17:50:00+08:00",
                    "resets_at": "2026-07-02T21:00:00+08:00",
                    "projection": {"status": "ok"},
                },
                {
                    "plan": "plus",
                    "limit": "fresh-exp",
                    "window": "week",
                    "window_minutes": 10080,
                    "used_percent": 65,
                    "observed_at": "2026-07-01T18:00:00+08:00",
                    "resets_at": "2026-07-02T12:00:00+08:00",
                    "projection": {"status": "expired"},
                },
                {
                    "plan": "plus",
                    "limit": "stale-exp",
                    "window": "5h",
                    "window_minutes": 300,
                    "used_percent": 88,
                    "observed_at": "2026-07-02T10:00:00+08:00",
                    "resets_at": "2026-07-02T15:00:00+08:00",
                    "projection": {"status": "expired"},
                },
                {
                    "plan": "plus",
                    "limit": "missing-obs",
                    "window": "5h",
                    "window_minutes": 300,
                    "used_percent": 30,
                    "observed_at": None,
                    "resets_at": "2026-07-02T14:00:00+08:00",
                    "projection": {"status": "expired"},
                },
            ],
            "claude": {
                "used_percent": 35,
                "window_minutes": 300,
                "observed_at": "2026-07-02T17:55:00+08:00",
                "window_start": "2026-07-02T14:00:00+08:00",
                "window_end": "2026-07-02T19:00:00+08:00",
                "safe_windows": 8,
                "projection": {"status": "ok"},
            },
        }

        html = report_dashboard.render_dashboard(
            dashboard_wire.encode_payload(payload)
        )
        cls._path = Path(cls._tmp.name) / "source-visibility.html"
        cls._path.write_text(html, encoding="utf-8")

        cls._playwright = sync_playwright().start()
        try:
            cls._browser = getattr(cls._playwright, cls.BROWSER).launch(headless=True)
        except Exception as exc:  # pragma: no cover
            cls._playwright.stop()
            cls._tmp.cleanup()
            raise unittest.SkipTest(f"{cls.BROWSER} is unavailable: {exc}")

    @classmethod
    def tearDownClass(cls):
        cls._browser.close()
        cls._playwright.stop()
        cls._tmp.cleanup()

    def open_page(self, *, init_storage=None):
        context = self._browser.new_context(viewport={"width": 1280, "height": 900})
        if init_storage is not None:
            context.add_init_script(
                f"localStorage.setItem('tk-sources-v1', {json.dumps(init_storage)});"
            )
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
        page.goto(self._path.as_uri())
        freeze_motion(page)
        page.evaluate("() => { if (typeof setDigAll === 'function') setDigAll(true); }")
        self.addCleanup(context.close)
        return page, errors

    def toggle_source(self, page, source):
        # Open #mods-pop if not open
        if not page.locator("#mods-pop.open").count():
            page.locator("#mods-btn").click()
        page.locator(f'#sources-list input[data-source="{source}"]').locator("..").click()

    def test_source_toggles_persistence_lock_and_storage_resilience(self):
        page, errors = self.open_page()
        page.locator("#mods-btn").click()
        self.assertTrue(page.locator("#sources-section").is_visible())

        sources = page.evaluate(
            "() => [...document.querySelectorAll('#sources-list input[data-source]')]"
            ".map(i => ({src: i.dataset.source, checked: i.checked, disabled: i.disabled}))"
        )
        self.assertEqual(["claude", "codex", "gemini"], sorted(s["src"] for s in sources))
        self.assertTrue(all(s["checked"] and not s["disabled"] for s in sources))

        # Hide codex and gemini -> claude becomes locked (last visible tool)
        self.toggle_source(page, "codex")
        self.toggle_source(page, "gemini")

        lock_state = page.evaluate("""() => {
          const cb = document.querySelector('#sources-list input[data-source="claude"]');
          const row = cb.closest('.mrow');
          return {
            checked: cb.checked,
            disabled: cb.disabled,
            lockedClass: row.classList.contains('is-locked'),
            title: row.getAttribute('title'),
            stored: JSON.parse(localStorage.getItem('tk-sources-v1')),
          };
        }""")
        self.assertTrue(lock_state["checked"])
        self.assertTrue(lock_state["disabled"])
        self.assertTrue(lock_state["lockedClass"])
        self.assertEqual("至少保留一个工具", lock_state["title"])
        self.assertEqual(1, lock_state["stored"]["v"])
        self.assertEqual(["codex", "gemini"], sorted(lock_state["stored"]["hidden"]))

        # Reload preserves hidden sources and lock state
        page.reload()
        freeze_motion(page)
        reloaded = page.evaluate("""() => ({
          claudeDisabled: document.querySelector('#sources-list input[data-source="claude"]').disabled,
          codexChecked: document.querySelector('#sources-list input[data-source="codex"]').checked,
          geminiChecked: document.querySelector('#sources-list input[data-source="gemini"]').checked,
          kTotal: document.getElementById('k-total-exact').textContent,
        })""")
        self.assertTrue(reloaded["claudeDisabled"])
        self.assertFalse(reloaded["codexChecked"])
        self.assertFalse(reloaded["geminiChecked"])
        self.assertEqual("3,700", reloaded["kTotal"])
        self.assertEqual([], errors)

        # Unknown stored source key is ignored safely
        page2, errors2 = self.open_page(
            init_storage=json.dumps({"v": 1, "hidden": ["codex", "ghost-tool"]})
        )
        st2 = page2.evaluate("""() => ({
          codex: document.querySelector('#sources-list input[data-source="codex"]').checked,
          claude: document.querySelector('#sources-list input[data-source="claude"]').checked,
          gemini: document.querySelector('#sources-list input[data-source="gemini"]').checked,
          pill: document.getElementById('hidden-sources-pill').textContent,
        })""")
        self.assertFalse(st2["codex"])
        self.assertTrue(st2["claude"])
        self.assertTrue(st2["gemini"])
        self.assertEqual("已隐藏：Codex", st2["pill"])
        self.assertEqual([], errors2)

        # Attempting to hide ALL sources via localStorage falls back safely (keeps all visible)
        page3, errors3 = self.open_page(
            init_storage=json.dumps({"v": 1, "hidden": ["claude", "codex", "gemini"]})
        )
        st3 = page3.evaluate("""() => ({
          checkedCount: [...document.querySelectorAll('#sources-list input[data-source]')].filter(i => i.checked).length,
          pillHidden: document.getElementById('hidden-sources-pill').hidden,
          kTotal: document.getElementById('k-total-exact').textContent,
        })""")
        self.assertEqual(3, st3["checkedCount"])
        self.assertTrue(st3["pillHidden"])
        self.assertEqual("6,980", st3["kTotal"])
        self.assertEqual([], errors3)

        # Corrupt JSON in localStorage degrades safely
        page4, errors4 = self.open_page(init_storage="{not valid json")
        self.assertEqual("6,980", page4.locator("#k-total-exact").text_content())
        self.assertEqual([], errors4)

        # Unavailable localStorage (throws SecurityError) falls back to showing all tools without errors
        ctx5 = self._browser.new_context(viewport={"width": 1280, "height": 900})
        ctx5.add_init_script("""
          Object.defineProperty(window, 'localStorage', {
            configurable: true,
            get() { throw new DOMException('Blocked by test', 'SecurityError'); },
          });
        """)
        page5 = ctx5.new_page()
        errors5 = []
        page5.on("pageerror", lambda exc: errors5.append(str(exc)))
        page5.on("console", lambda msg: errors5.append(msg.text) if msg.type == "error" else None)
        page5.goto(self._path.as_uri())
        freeze_motion(page5)
        self.addCleanup(ctx5.close)
        st5 = page5.evaluate("""() => ({
          checkedCount: [...document.querySelectorAll('#sources-list input[data-source]')].filter(i => i.checked).length,
          pillHidden: document.getElementById('hidden-sources-pill').hidden,
          kTotal: document.getElementById('k-total-exact').textContent,
        })""")
        self.assertEqual(3, st5["checkedCount"])
        self.assertTrue(st5["pillHidden"])
        self.assertEqual("6,980", st5["kTotal"])
        self.assertEqual([], errors5)

        # Static report HTML must not embed any persisted tk-sources-v1 user preference value
        raw_html = self._path.read_text(encoding="utf-8")
        self.assertNotIn('"hidden":', raw_html)
        decoded_keys = page.evaluate("() => Object.keys(DATA)")
        self.assertNotIn("tk-sources-v1", decoded_keys)
        self.assertNotIn("hidden_sources", decoded_keys)

    def test_hidden_sources_pill_badges_and_bilingual_labels(self):
        page, errors = self.open_page()

        # Baseline: pill and all badges are hidden
        baseline = page.evaluate("""() => ({
          pillHidden: document.getElementById('hidden-sources-pill').hidden,
          visibleBadges: [...document.querySelectorAll('[data-all-tools-badge]')].filter(el => !el.hidden).length,
        })""")
        self.assertTrue(baseline["pillHidden"])
        self.assertEqual(0, baseline["visibleBadges"])

        # Render value section so lazy state is active
        page.evaluate("() => renderLazy('value', true)")

        # Hide codex
        self.toggle_source(page, "codex")

        zh = page.evaluate("""() => {
          const staticBadges = [...document.querySelectorAll('[data-all-tools-badge]:not([data-all-tools-badge="value"])')];
          const valueBadge = document.querySelector('[data-all-tools-badge="value"]');
          return {
            pillHidden: document.getElementById('hidden-sources-pill').hidden,
            pillText: document.getElementById('hidden-sources-pill').textContent,
            pillTitle: document.getElementById('hidden-sources-pill').title,
            staticTotal: staticBadges.length,
            staticVisible: staticBadges.filter(el => !el.hidden).length,
            staticTexts: [...new Set(staticBadges.map(el => el.textContent))],
            valueBadgeHiddenInModelMode: valueBadge.hidden,
            csvTitles: ['csv-btn', 'daily-csv-btn', 'cost-csv-btn'].map(id => document.getElementById(id).title),
          };
        }""")
        self.assertFalse(zh["pillHidden"])
        self.assertEqual("已隐藏：Codex", zh["pillText"])
        self.assertEqual("点击恢复显示全部工具", zh["pillTitle"])
        self.assertGreater(zh["staticTotal"], 5)
        self.assertEqual(zh["staticTotal"], zh["staticVisible"])
        self.assertEqual(["含全部工具"], zh["staticTexts"])
        # claude-sonnet-5.5 mixes visible claude and hidden codex -> value badge shown in model mode
        self.assertFalse(zh["valueBadgeHiddenInModelMode"])
        for title in zh["csvTitles"]:
            self.assertIn("始终包含全部工具", title)

        # Switch value mode to 'source' -> value badge hides because source rows are split cleanly
        page.locator('#section-value [data-value-mode="source"]').click()
        self.assertTrue(
            page.evaluate("() => document.querySelector('[data-all-tools-badge=\"value\"]').hidden")
        )
        # Switch back to 'model' -> badge reappears
        page.locator('#section-value [data-value-mode="model"]').click()
        self.assertFalse(
            page.evaluate("() => document.querySelector('[data-all-tools-badge=\"value\"]').hidden")
        )

        # Switch language to English and check zero CJK in all new controls
        page.evaluate("() => applyLanguage('en')")
        en = page.evaluate("""() => {
          const staticBadges = [...document.querySelectorAll('[data-all-tools-badge]')];
          return {
            heading: document.getElementById('sources-heading').textContent,
            pillText: document.getElementById('hidden-sources-pill').textContent,
            pillTitle: document.getElementById('hidden-sources-pill').title,
            badgeTexts: [...new Set(staticBadges.map(el => el.textContent))],
            badgeTitles: [...new Set(staticBadges.map(el => el.title))],
            csvTitles: ['csv-btn', 'daily-csv-btn', 'cost-csv-btn'].map(id => document.getElementById(id).title),
          };
        }""")
        self.assertEqual("Visible Tools", en["heading"])
        self.assertEqual("Hidden: Codex", en["pillText"])
        self.assertEqual("Click to show all tools", en["pillTitle"])
        self.assertEqual(["All tools"], en["badgeTexts"])
        for text in [en["heading"], en["pillText"], en["pillTitle"], *en["badgeTexts"], *en["badgeTitles"], *en["csvTitles"]]:
            self.assertIsNone(CJK.search(text), f"Unexpected CJK in English UI: {text!r}")
        for title in en["csvTitles"]:
            self.assertIn("always includes all tools", title)

        # Hide gemini too: verify multi-tool separator in en (", ") & zh ("、") and English lock title
        self.toggle_source(page, "gemini")
        multi_en = page.evaluate("""() => {
          const locked = document.querySelector('#sources-list .mrow.is-locked');
          return {
            pillText: document.getElementById('hidden-sources-pill').textContent,
            lockTitle: locked ? locked.getAttribute('title') : null,
          };
        }""")
        self.assertEqual("Hidden: Codex, Gemini CLI", multi_en["pillText"])
        self.assertEqual("Keep at least one tool visible", multi_en["lockTitle"])
        page.evaluate("() => applyLanguage('zh')")
        self.assertEqual("已隐藏：Codex、Gemini CLI", page.locator("#hidden-sources-pill").text_content())
        page.evaluate("() => applyLanguage('en')")

        # Click pill to restore all tools
        page.locator("#hidden-sources-pill").click()
        restored = page.evaluate("""() => ({
          pillHidden: document.getElementById('hidden-sources-pill').hidden,
          visibleBadges: [...document.querySelectorAll('[data-all-tools-badge]')].filter(el => !el.hidden).length,
          stored: JSON.parse(localStorage.getItem('tk-sources-v1')),
          kTotal: document.getElementById('k-total-exact').textContent,
        })""")
        self.assertTrue(restored["pillHidden"])
        self.assertEqual(0, restored["visibleBadges"])
        self.assertEqual([], restored["stored"]["hidden"])
        self.assertEqual("6,980", restored["kTotal"])
        self.assertEqual([], errors)

    def test_filtering_across_dashboard_views_including_mixed_models_and_other(self):
        page, errors = self.open_page()
        page.evaluate("() => { renderLazy('cost', true); renderLazy('value', true); renderLazy('reuse', true); }")

        # Baseline KPI, Cost Ledger, and Today HUD check
        # Today (2026-07-02): claude 1000 (1 call) + codex 500 (1 call) + gemini 800 (1 call) = 2300 (3 calls)
        baseline = page.evaluate("""() => ({
          kTotal: document.getElementById('k-total-exact').textContent,
          kCalls: document.getElementById('k-calls').textContent,
          costHero: document.querySelector('#cost-body .cost-value')?.textContent || '',
          costSubtotal: costView().subtotal.toString(),
          hudTotal: document.getElementById('hud-total')?.textContent || '',
          hudMini: document.getElementById('hud-mini')?.textContent || '',
          hudCalls: document.getElementById('hud-calls')?.textContent || '',
          hudTop: document.getElementById('hud-top')?.textContent || '',
          trendLegend: [...document.querySelectorAll('#trend-legend [data-model-toggle]')].map(b => b.dataset.modelToggle),
          donutLegend: [...document.querySelectorAll('#donut-legend [data-model-toggle]')].map(b => b.dataset.modelToggle),
          barTotal: selectedRows(true).reduce((acc, r) => acc + r.total, 0),
        })""")
        self.assertEqual("6,980", baseline["kTotal"])
        self.assertEqual("9", baseline["kCalls"])
        self.assertEqual("2300", baseline["hudMini"])
        self.assertEqual("3", baseline["hudCalls"])
        self.assertIn("gpt-6.2-sol", baseline["trendLegend"])
        self.assertIn("gpt-6.2-sol", baseline["donutLegend"])
        self.assertEqual(6980, baseline["barTotal"])

        # Hide codex -> remaining claude (3700, 4 calls) + gemini (880, 2 calls) = 4580, 6 calls
        # Today (2026-07-02) drops codex 500 -> claude 1000 + gemini 800 = 1800, 2 calls
        self.toggle_source(page, "codex")

        state = page.evaluate("""() => {
          const filterModels = [...document.querySelectorAll('#filters input[type="checkbox"][value]')].map(i => i.value);
          const trendLegend = [...document.querySelectorAll('#trend-legend [data-model-toggle]')].map(b => b.dataset.modelToggle);
          const donutLegend = [...document.querySelectorAll('#donut-legend [data-model-toggle]')].map(b => b.dataset.modelToggle);
          const barTotal = selectedRows(true).reduce((acc, r) => acc + r.total, 0);
          const barText = document.getElementById('bar')?.textContent || '';
          const costSources = [...new Set(costView().entries.map(e => e.model.source))];
          const costTokens = Number(costView().totalTokens);
          const costSubtotal = costView().subtotal.toString();
          const costHero = document.querySelector('#cost-body .cost-value')?.textContent || '';
          const hudTotal = document.getElementById('hud-total')?.textContent || '';
          const hudMini = document.getElementById('hud-mini')?.textContent || '';
          const hudCalls = document.getElementById('hud-calls')?.textContent || '';
          const hudTop = document.getElementById('hud-top')?.textContent || '';
          const reuseSum = selectedReuseRows().reduce((acc, r) => acc + r.slice(1).reduce((a, b) => a + b, 0), 0);
          const day1Row = selectedRows().find(r => r.period === '2026-07-01') || null;
          const dailyRows = dailyModelRows();
          const day1Sonnet = dailyRows.find(r => r.day === '2026-07-01' && r.model === 'claude-sonnet-5.5');
          const reqBody = document.getElementById('request-model-chips')?.textContent || '';
          const routeText = document.getElementById('route-map-svg')?.textContent || '';
          const valueModelNames = valueComparisonRows().map(r => r.model);
          const taskAgents = [...document.querySelectorAll('#task-tbody tr td:first-child')].map(td => td.textContent);
          const topTaskText = document.getElementById('task-top')?.textContent || '';
          const quotaKinds = [...new Set(quotaHudRows().map(r => r.kind))];
          return {
            kTotal: document.getElementById('k-total-exact').textContent,
            kCalls: document.getElementById('k-calls').textContent,
            filterModels,
            trendLegend,
            donutLegend,
            barTotal,
            barText,
            costSources,
            costTokens,
            costSubtotal,
            costHero,
            hudTotal,
            hudMini,
            hudCalls,
            hudTop,
            reuseSum,
            day1SonnetTokens: day1Sonnet ? day1Sonnet.tokens : null,
            day1SonnetCalls: day1Sonnet ? day1Sonnet.calls : null,
            reqBody,
            routeText,
            valueModelNames,
            taskAgents,
            topTaskText,
            quotaKinds,
          };
        }""")
        self.assertEqual("4,580", state["kTotal"])
        self.assertEqual("6", state["kCalls"])
        self.assertEqual(4580, state["barTotal"])
        self.assertNotIn("gpt-6.2-sol", state["barText"])
        self.assertNotIn("gpt-6.2-sol", state["filterModels"])
        self.assertNotIn("gpt-6.2-sol", state["trendLegend"])
        self.assertNotIn("gpt-6.2-sol", state["donutLegend"])
        self.assertIn("claude-opus-5.5", state["filterModels"])
        self.assertIn("claude-sonnet-5.5", state["filterModels"])
        self.assertIn("gemini-4-neon", state["filterModels"])
        # Cost ledger subtotal and DOM hero recomputed downward
        self.assertLess(int(state["costSubtotal"]), int(baseline["costSubtotal"]))
        self.assertNotEqual(baseline["costHero"], state["costHero"])
        # Today HUD recomputed: 2300 -> 1800 tokens, 3 -> 2 calls, top model claude-opus-5.5
        self.assertEqual("2", state["hudCalls"])
        self.assertEqual("1800", state["hudMini"])
        self.assertEqual("claude-opus-5.5", state["hudTop"])
        # Mixed (day 1, claude-sonnet-5.5) splits cleanly: 600 tokens / 1 call from claude (codex's 400 excluded)
        self.assertEqual(600, state["day1SonnetTokens"])
        self.assertEqual(1, state["day1SonnetCalls"])
        self.assertEqual(["claude", "gemini"], sorted(state["costSources"]))
        self.assertEqual(4580, state["costTokens"])
        self.assertEqual(4580, state["reuseSum"])
        self.assertIn("claude-opus-5-5-req", state["reqBody"])
        self.assertNotIn("gpt-6.2-req", state["reqBody"])
        self.assertNotIn("gpt-6.2-req", state["routeText"])
        # Value comparison in model mode drops codex-only gpt-6.2-sol, keeps claude-opus-5.5 & mixed claude-sonnet-5.5
        self.assertEqual(["claude-opus-5.5", "claude-sonnet-5.5"], state["valueModelNames"])
        # Task cost drops codex agent & codex top task
        self.assertEqual(["claude-code"], state["taskAgents"])
        self.assertIn("Claude clean task", state["topTaskText"])
        self.assertNotIn("Codex heavy task", state["topTaskText"])
        # Quota HUD hides codex, keeps claude
        self.assertEqual(["claude"], state["quotaKinds"])

        # Value comparison in source mode drops codex
        page.locator('#section-value [data-value-mode="source"]').click()
        val_sources = page.evaluate("() => valueComparisonRows().map(r => r.source)")
        self.assertEqual(["claude", "gemini"], val_sources)

        # Also hide gemini -> other_models drops tiny-gemini-other, keeps tiny-claude-other
        self.toggle_source(page, "gemini")
        only_claude = page.evaluate("""() => ({
          kTotal: document.getElementById('k-total-exact').textContent,
          kCalls: document.getElementById('k-calls').textContent,
          otherSubs: allOtherSubModels(),
          costTokens: Number(costView().totalTokens),
          reuseSum: selectedReuseRows().reduce((acc, r) => acc + r.slice(1).reduce((a, b) => a + b, 0), 0),
        })""")
        self.assertEqual("3,700", only_claude["kTotal"])
        self.assertEqual("4", only_claude["kCalls"])
        self.assertEqual(["tiny-claude-other"], only_claude["otherSubs"])
        self.assertEqual(3700, only_claude["costTokens"])
        self.assertEqual(3700, only_claude["reuseSum"])
        self.assertEqual([], errors)

    def test_csv_exports_always_include_all_tools(self):
        page, errors = self.open_page()
        page.evaluate("() => { setGran('day'); renderLazy('cost', true); }")

        def capture_exports():
            return page.evaluate("""() => {
              const out = {};
              const orig = downloadBlob;
              downloadBlob = (content, mime, filename) => { out[filename] = content; };
              try {
                exportCSV();
                exportDailyCSV();
                exportCostCSV();
              } finally {
                downloadBlob = orig;
              }
              return out;
            }""")

        baseline_csvs = capture_exports()

        # Hide codex and gemini (only claude visible in UI)
        self.toggle_source(page, "codex")
        self.toggle_source(page, "gemini")
        self.assertEqual("3,700", page.locator("#k-total-exact").text_content())

        hidden_csvs = capture_exports()

        # All three CSV files must be byte-for-byte identical to the all-tools baseline
        self.assertEqual(set(baseline_csvs.keys()), set(hidden_csvs.keys()))
        for filename, baseline_content in baseline_csvs.items():
            self.assertEqual(
                baseline_content,
                hidden_csvs[filename],
                f"{filename} changed when tools were hidden",
            )

        # Spot-check that hidden tools actually appear inside the exported CSVs
        cost_csv = hidden_csvs["tokens-cost-day.csv"].lstrip("\ufeff")
        cost_rows = list(csv.DictReader(io.StringIO(cost_csv)))
        entry_sources = {r["source"] for r in cost_rows if r["row_type"] == "entry"}
        self.assertEqual({"claude", "codex", "gemini"}, entry_sources)

        daily_csv = hidden_csvs["tokens-daily-models.csv"].lstrip("\ufeff")
        self.assertIn("gpt-6.2-sol", daily_csv)
        self.assertIn("gemini-4-neon", daily_csv)

        period_csv = hidden_csvs["tokens-day.csv"].lstrip("\ufeff")
        self.assertIn("tiny-gemini-other", period_csv)
        self.assertEqual([], errors)

    def test_stale_expired_quota_auto_hides_independently_of_source_filter(self):
        page, errors = self.open_page()

        # With ALL tools visible (nothing hidden):
        # - codex 5h (active) -> SHOWN
        # - codex fresh-exp week (expired, observed 1d ago < 7d window) -> SHOWN
        # - codex stale-exp 5h (expired, observed 8h ago > 5h window) -> AUTO-HIDDEN
        # - codex missing-obs 5h (expired, observed_at=null) -> SHOWN (conservative fallback)
        # - claude 5h (active) -> SHOWN
        rows = page.evaluate("""() => ({
          hiddenSources: [...effectiveHiddenSources()],
          rows: quotaHudRows().map(r => ({kind: r.kind, name: r.name, limit: r.limit || null})),
          hudText: document.getElementById('hud-quota').textContent,
        })""")
        self.assertEqual([], rows["hiddenSources"])
        names = [r["name"] for r in rows["rows"]]
        self.assertIn("Codex 5h", names)
        self.assertIn("Codex fresh-exp week", names)
        self.assertIn("Codex missing-obs 5h", names)
        self.assertIn("Claude 5h", names)
        self.assertNotIn("Codex stale-exp 5h", names)
        self.assertNotIn("stale-exp", rows["hudText"])

        # Direct boundary checks on isQuotaWindowStaleExpired
        boundary = page.evaluate("""() => {
          const now = Date.parse('2026-07-02T18:00:00+08:00');
          return {
            // Exactly at boundary (observed == now - window) -> NOT strictly less -> shown
            exactBoundary: isQuotaWindowStaleExpired({
              projection: {status: 'expired'}, window_minutes: 300,
              observed_at: '2026-07-02T13:00:00+08:00',
            }, now),
            // 1 second past boundary -> stale -> hidden
            pastBoundary: isQuotaWindowStaleExpired({
              projection: {status: 'expired'}, window_minutes: 300,
              observed_at: '2026-07-02T12:59:59+08:00',
            }, now),
            // Non-expired even if old observed_at -> shown
            nonExpiredOld: isQuotaWindowStaleExpired({
              projection: {status: 'ok'}, window_minutes: 300,
              observed_at: '2026-07-01T00:00:00+08:00',
            }, now),
            // Top-level status === 'expired' also triggers
            topLevelExpired: isQuotaWindowStaleExpired({
              status: 'expired', window_minutes: 300,
              observed_at: '2026-07-02T10:00:00+08:00',
            }, now),
            // Invalid window_minutes -> conservative false
            badMinutes: isQuotaWindowStaleExpired({
              status: 'expired', window_minutes: 0,
              observed_at: '2026-07-02T10:00:00+08:00',
            }, now),
          };
        }""")
        self.assertFalse(boundary["exactBoundary"])
        self.assertTrue(boundary["pastBoundary"])
        self.assertFalse(boundary["nonExpiredOld"])
        self.assertTrue(boundary["topLevelExpired"])
        self.assertFalse(boundary["badMinutes"])

        # When every quota row is hidden (e.g. both codex and claude hidden -> only gemini visible),
        # the entire #hud-quota container must be hidden.
        self.toggle_source(page, "codex")
        self.toggle_source(page, "claude")
        empty_quota = page.evaluate("""() => ({
          rows: quotaHudRows().length,
          hudQuotaHidden: document.getElementById('hud-quota').hidden,
          hudQuotaHtml: document.getElementById('hud-quota').innerHTML,
        })""")
        self.assertEqual(0, empty_quota["rows"])
        self.assertTrue(empty_quota["hudQuotaHidden"])
        self.assertEqual("", empty_quota["hudQuotaHtml"])

        # Briefing quota hit tip must disappear when the hitting source is hidden
        page2, errors2 = self.open_page()
        tip_check = page2.evaluate("""() => {
          DATA.quota.codex[0].projection = {status: 'hit', projected_at: '2026-07-02T19:00:00+08:00'};
          renderBrief();
          const before = briefQuotaTip(false);
          setSourceHidden('codex', true);
          const after = briefQuotaTip(false);
          return {before, after};
        }""")
        self.assertIsNotNone(tip_check["before"])
        self.assertIn("Codex", tip_check["before"])
        self.assertIsNone(tip_check["after"])
        self.assertEqual([], errors2)
        self.assertEqual([], errors)


if __name__ == "__main__":
    unittest.main()
