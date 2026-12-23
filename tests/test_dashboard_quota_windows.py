from __future__ import annotations

import re
import tempfile
import unittest
from pathlib import Path

from tests import _hermetic  # noqa: F401
from tests.test_dashboard_bento_redesign import _build_bento_test_html

try:
    from playwright.sync_api import sync_playwright
except Exception:  # pragma: no cover - optional dependency
    sync_playwright = None


_IS_VISIBLE_JS = """
const isVisible = (el) => {
    if (!el) return false;
    if (el.hidden) return false;
    const style = window.getComputedStyle(el);
    if (style.display === 'none' || style.visibility === 'hidden' || parseFloat(style.opacity) === 0) {
        return false;
    }
    const rect = el.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
};
"""


class TestQuotaHidingAndWeekWindowPlaywright(unittest.TestCase):
    """Playwright regression tests for 0.4.2 quota visibility and week-only rings."""

    @classmethod
    def setUpClass(cls) -> None:
        if sync_playwright is None:
            raise unittest.SkipTest("playwright is not installed")
        cls._tmpdir = tempfile.TemporaryDirectory(prefix="cc_quota_pw_")
        cls._pw = None
        cls._browser = None
        try:
            cls._pw = sync_playwright().start()
            cls._browser = cls._pw.chromium.launch(headless=True)
        except Exception as exc:
            if cls._pw is not None:
                try:
                    cls._pw.stop()
                except Exception:
                    pass
                cls._pw = None
            cls._tmpdir.cleanup()
            raise unittest.SkipTest(f"playwright chromium unavailable: {exc}") from exc

    @classmethod
    def tearDownClass(cls) -> None:
        if cls._browser is not None:
            try:
                cls._browser.close()
            finally:
                cls._browser = None
        if cls._pw is not None:
            try:
                cls._pw.stop()
            finally:
                cls._pw = None
        if hasattr(cls, "_tmpdir") and cls._tmpdir is not None:
            cls._tmpdir.cleanup()

    def _open_page(self, width: int = 1440, height: int = 900, language: str = "zh"):
        html_path = Path(self._tmpdir.name) / f"bento_quota_{language}_{width}x{height}.html"
        html_path.write_text(_build_bento_test_html(language=language), encoding="utf-8")

        ctx = self._browser.new_context(viewport={"width": width, "height": height})
        page = ctx.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda exc: errors.append(f"pageerror: {exc}"))
        page.on(
            "console",
            lambda msg: errors.append(f"console.{msg.type}: {msg.text}")
            if msg.type == "error"
            else None,
        )
        page.goto(html_path.as_uri(), wait_until="load")
        page.wait_for_function("() => Boolean(window.__BENTO__ && window.__BENTO__.render)")
        return ctx, page, html_path, errors

    def _inspect_quota(self, page, entries: list[dict], *, show_inactive: bool = True) -> dict:
        return page.evaluate(
            f"""({{ entries, showInactive }}) => {{
                {_IS_VISIBLE_JS}
                window.__BENTO__.state.showInactive = showInactive;
                DATA.quota.entries = entries;
                window.__BENTO__.render(true);

                const section = document.querySelector('#bento-section-quota');
                const leg5h = document.querySelector('#bento-leg-5h');
                const legWeek = document.querySelector('#bento-leg-week');
                const toggleBtn = document.querySelector('#bento-toggle-inactive-btn');
                const tiles = Array.from(document.querySelectorAll('#bento-ring-grid .ring-tile'))
                    .filter(isVisible)
                    .map((tile) => {{
                        const rect = tile.getBoundingClientRect();
                        return {{
                            tool: tile.dataset.quotaTool || '',
                            state: tile.dataset.quotaState || '',
                            arcs: tile.querySelectorAll('.ring-arc').length,
                            tracks: tile.querySelectorAll('.ring-track').length,
                            circles: tile.querySelectorAll('svg circle').length,
                            metrics: (tile.querySelector('.ring-metrics')?.innerText || '').trim(),
                            text: (tile.innerText || '').trim(),
                            right: rect.right,
                            tabIndex: tile.tabIndex,
                        }};
                    }});

                return {{
                    sectionVisible: isVisible(section),
                    sectionText: section && isVisible(section) ? (section.innerText || '').trim() : '',
                    subText: (document.querySelector('#bento-quota-sub')?.innerText || '').trim(),
                    leg5hVisible: isVisible(leg5h),
                    legWeekVisible: isVisible(legWeek),
                    toggleVisible: isVisible(toggleBtn),
                    tiles,
                    scrollWidth: document.documentElement.scrollWidth,
                    innerWidth: window.innerWidth,
                }};
            }}""",
            {"entries": entries, "showInactive": show_inactive},
        )

    @staticmethod
    def _entry(
        source: str,
        *,
        window: str | None = "week",
        window_minutes: int | None = 10080,
        used_percent: float | None = 42.0,
        signal: str = "official",
        status: str = "current",
        resets_at: str | None = "2026-12-20T00:00:00+08:00",
        observed_at: str | None = "2026-12-15T11:58:00+08:00",
        reason: str | None = None,
    ) -> dict:
        return {
            "source": source,
            "group": None,
            "window": window,
            "window_minutes": window_minutes,
            "used_percent": used_percent,
            "resets_at": resets_at,
            "signal": signal,
            "status": status,
            "observed_at": observed_at,
            "reason": reason,
        }

    def test_model_groups_do_not_share_windows(self) -> None:
        ctx, page, _, errors = self._open_page()
        try:
            rows = [
                dict(self._entry("antigravity", used_percent=0), group="Gemini Models"),
                dict(self._entry("antigravity", used_percent=81), group="Claude and GPT"),
                dict(self._entry("antigravity", used_percent=8, window="5h", window_minutes=300),
                     group="Claude and GPT"),
            ]
            tiles = self._inspect_quota(page, rows)["tiles"]
            self.assertEqual([t["arcs"] for t in tiles], [1, 2])
            self.assertIn("Gemini Models", tiles[0]["text"])
            self.assertIn("0%", tiles[0]["metrics"])
            self.assertNotIn("5h", tiles[0]["metrics"])
            self.assertIn("81%", tiles[1]["metrics"])
            self.assertEqual(errors, [])
        finally:
            ctx.close()

    def test_expired_short_window_does_not_replace_current_usage(self):
        ctx, page, _, errors = self._open_page()
        try:
            rows = [
                self._entry("codex", window="5h", window_minutes=300, used_percent=99, status="expired"),
                self._entry("codex", used_percent=24),
            ]
            self._inspect_quota(page, rows)
            self.assertEqual(page.inner_text(".ring-pct"), "24%")
            self.assertIn("已过期", page.inner_text(".ring-metrics"))
            self.assertEqual(errors, [])
        finally:
            ctx.close()

    def test_all_empty_quota_hides_entire_card(self) -> None:
        ctx, page, _, errors = self._open_page(1440, 900, language="zh")
        try:
            for show_inactive in (False, True):
                info = self._inspect_quota(page, [], show_inactive=show_inactive)
                self.assertFalse(info["sectionVisible"])
                self.assertEqual(info["tiles"], [])
            self.assertEqual(errors, [])
        finally:
            ctx.close()

    def test_event_only_and_percentless_entries_are_hidden(self) -> None:
        ctx, page, _, errors = self._open_page(1440, 900, language="zh")
        try:
            no_percent_entries = [
                self._entry(
                    "codex",
                    window="week",
                    window_minutes=10080,
                    used_percent=None,
                    signal="event",
                    status="event",
                    reason="rate_limit_event",
                ),
                self._entry(
                    "antigravity",
                    window="5h",
                    window_minutes=300,
                    used_percent=None,
                    signal="official",
                    status="stale",
                    reason="expired_without_value",
                ),
                self._entry(
                    "claude",
                    window="5h",
                    window_minutes=300,
                    used_percent=None,
                    signal="none",
                    status="unavailable",
                    reason="no_local_signal",
                ),
            ]
            hidden_info = self._inspect_quota(page, no_percent_entries, show_inactive=True)
            self.assertFalse(hidden_info["sectionVisible"])
            self.assertEqual(hidden_info["tiles"], [])

            mixed_entries = [
                *no_percent_entries,
                self._entry(
                    "gemini",
                    window="week",
                    window_minutes=10080,
                    used_percent=55.0,
                    signal="official",
                    status="current",
                ),
            ]
            mixed_info = self._inspect_quota(page, mixed_entries, show_inactive=True)
            self.assertTrue(mixed_info["sectionVisible"])
            self.assertEqual([t["tool"] for t in mixed_info["tiles"]], ["gemini"])
            self.assertEqual(mixed_info["tiles"][0]["arcs"], 1)
            self.assertIn("55%", mixed_info["tiles"][0]["metrics"])
            self.assertEqual(errors, [])
        finally:
            ctx.close()

    def test_codex_week_only_renders_single_track_without_5h_or_ring_labels(self) -> None:
        for language in ("zh", "en"):
            with self.subTest(language=language):
                ctx, page, _, errors = self._open_page(1440, 900, language=language)
                try:
                    info = self._inspect_quota(
                        page,
                        [
                            self._entry(
                                "codex",
                                window="week",
                                window_minutes=10080,
                                used_percent=37.0,
                                signal="official",
                                status="current",
                            )
                        ],
                        show_inactive=True,
                    )
                    self.assertTrue(info["sectionVisible"])
                    self.assertEqual(len(info["tiles"]), 1)

                    tile = info["tiles"][0]
                    self.assertEqual(tile["tool"], "codex")
                    self.assertEqual(tile["state"], "official")
                    self.assertEqual(tile["arcs"], 1)
                    if tile["tracks"] > 0:
                        self.assertEqual(tile["tracks"], 1)
                    self.assertLessEqual(tile["circles"], 2)
                    self.assertIn("37%", tile["metrics"])
                    self.assertNotIn("5h", tile["metrics"].lower())

                    self.assertFalse(info["leg5hVisible"])
                    visible_text = info["sectionText"]
                    lowered = visible_text.lower()
                    self.assertNotIn("5h", lowered)
                    self.assertNotIn("外环", visible_text)
                    self.assertNotIn("内环", visible_text)
                    self.assertNotIn("outer", lowered)
                    self.assertNotIn("inner", lowered)
                    self.assertEqual(errors, [])
                finally:
                    ctx.close()

    def test_fractional_usage_preserves_warning_thresholds(self):
        ctx, page, _, errors = self._open_page()
        try:
            for percent, color in [(79.5, "accent"), (80, "status-warning"),
                                   (99.5, "status-warning"), (100, "status-error")]:
                with self.subTest(percent=percent):
                    self._inspect_quota(page, [self._entry("codex", used_percent=percent)])
                    self.assertEqual(page.inner_text(".ring-pct"), f"{percent}%")
                    self.assertEqual(page.get_attribute(".ring-arc", "stroke"), f"var(--{color})")
            self.assertEqual(errors, [])
        finally:
            ctx.close()

    def test_zero_percent_is_valid_and_rendered(self) -> None:
        ctx, page, _, errors = self._open_page(1440, 900, language="zh")
        try:
            info = self._inspect_quota(
                page,
                [
                    self._entry(
                        "codex",
                        window="week",
                        window_minutes=10080,
                        used_percent=0.0,
                        signal="official",
                        status="current",
                    )
                ],
                show_inactive=True,
            )
            self.assertTrue(info["sectionVisible"])
            self.assertEqual(len(info["tiles"]), 1)
            tile = info["tiles"][0]
            self.assertEqual(tile["tool"], "codex")
            self.assertEqual(tile["arcs"], 1)
            self.assertLessEqual(tile["circles"], 2)
            self.assertIn("0%", tile["metrics"])
            self.assertNotIn("5h", info["sectionText"].lower())
            self.assertEqual(errors, [])
        finally:
            ctx.close()

    def test_stale_with_historical_percent_remains_visible_and_marked_expired(self) -> None:
        ctx, page, _, errors = self._open_page(1440, 900, language="zh")
        try:
            info = self._inspect_quota(
                page,
                [
                    self._entry(
                        "codex",
                        window="week",
                        window_minutes=10080,
                        used_percent=64.0,
                        signal="official",
                        status="stale",
                    ),
                    self._entry(
                        "antigravity",
                        window="5h",
                        window_minutes=300,
                        used_percent=None,
                        signal="official",
                        status="stale",
                    ),
                ],
                show_inactive=True,
            )
            self.assertTrue(info["sectionVisible"])
            self.assertEqual([t["tool"] for t in info["tiles"]], ["codex"])
            tile = info["tiles"][0]
            self.assertEqual(tile["state"], "stale")
            self.assertEqual(tile["arcs"], 1)
            self.assertLessEqual(tile["circles"], 2)
            self.assertIn("64%", tile["text"])
            self.assertTrue(
                "过期" in tile["text"] or "expired" in tile["text"].lower() or "stale" in tile["text"].lower()
            )
            self.assertEqual(errors, [])
        finally:
            ctx.close()

    def test_dual_window_preserves_concentric_rings_by_window_not_tool_name(self) -> None:
        ctx, page, _, errors = self._open_page(1440, 900, language="zh")
        try:
            info = self._inspect_quota(
                page,
                [
                    self._entry(
                        "codex",
                        window="5h",
                        window_minutes=300,
                        used_percent=25.0,
                        signal="official",
                        status="current",
                    ),
                    self._entry(
                        "codex",
                        window="week",
                        window_minutes=10080,
                        used_percent=68.0,
                        signal="official",
                        status="current",
                    ),
                    self._entry(
                        "antigravity",
                        window="week",
                        window_minutes=10080,
                        used_percent=19.0,
                        signal="official",
                        status="current",
                    ),
                ],
                show_inactive=True,
            )
            self.assertTrue(info["sectionVisible"])
            self.assertTrue(info["leg5hVisible"])
            self.assertTrue(info["legWeekVisible"])

            tiles_by_tool = {t["tool"]: t for t in info["tiles"]}
            self.assertIn("codex", tiles_by_tool)
            self.assertIn("antigravity", tiles_by_tool)

            codex_tile = tiles_by_tool["codex"]
            self.assertEqual(codex_tile["arcs"], 2)
            if codex_tile["tracks"] > 0:
                self.assertEqual(codex_tile["tracks"], 2)
            self.assertGreaterEqual(codex_tile["circles"], 4)
            self.assertIn("5h", codex_tile["metrics"].lower())
            self.assertIn("25%", codex_tile["metrics"])
            self.assertIn("68%", codex_tile["metrics"])

            ag_tile = tiles_by_tool["antigravity"]
            self.assertEqual(ag_tile["arcs"], 1)
            if ag_tile["tracks"] > 0:
                self.assertEqual(ag_tile["tracks"], 1)
            self.assertLessEqual(ag_tile["circles"], 2)
            self.assertNotIn("5h", ag_tile["metrics"].lower())
            self.assertIn("19%", ag_tile["metrics"])
            self.assertEqual(errors, [])
        finally:
            ctx.close()

    def test_refresh_round_trip_switches_between_dual_empty_week_event_and_zero(self) -> None:
        ctx, page, _, errors = self._open_page(1440, 900, language="zh")
        try:
            dual_entries = [
                self._entry("antigravity", window="5h", window_minutes=300, used_percent=30.0),
                self._entry("antigravity", window="week", window_minutes=10080, used_percent=72.0),
            ]
            week_entries = [
                self._entry("codex", window="week", window_minutes=10080, used_percent=44.0),
            ]
            event_entries = [
                self._entry(
                    "codex",
                    window="week",
                    window_minutes=10080,
                    used_percent=None,
                    signal="event",
                    status="event",
                )
            ]
            zero_entries = [
                self._entry("codex", window="week", window_minutes=10080, used_percent=0.0),
            ]

            step1 = self._inspect_quota(page, dual_entries, show_inactive=True)
            self.assertTrue(step1["sectionVisible"])
            self.assertTrue(step1["leg5hVisible"])
            self.assertEqual(step1["tiles"][0]["arcs"], 2)

            step2 = self._inspect_quota(page, [], show_inactive=True)
            self.assertFalse(step2["sectionVisible"])
            self.assertEqual(step2["tiles"], [])

            step3 = self._inspect_quota(page, week_entries, show_inactive=True)
            self.assertTrue(step3["sectionVisible"])
            self.assertFalse(step3["leg5hVisible"])
            self.assertEqual(step3["tiles"][0]["arcs"], 1)
            self.assertNotIn("5h", step3["sectionText"].lower())
            self.assertNotIn("外环", step3["sectionText"])
            self.assertNotIn("内环", step3["sectionText"])

            step4 = self._inspect_quota(page, event_entries, show_inactive=True)
            self.assertFalse(step4["sectionVisible"])
            self.assertEqual(step4["tiles"], [])

            step5 = self._inspect_quota(page, dual_entries, show_inactive=True)
            self.assertTrue(step5["sectionVisible"])
            self.assertTrue(step5["leg5hVisible"])
            self.assertEqual(step5["tiles"][0]["arcs"], 2)

            step6 = self._inspect_quota(page, zero_entries, show_inactive=True)
            self.assertTrue(step6["sectionVisible"])
            self.assertFalse(step6["leg5hVisible"])
            self.assertEqual(step6["tiles"][0]["arcs"], 1)
            self.assertIn("0%", step6["tiles"][0]["metrics"])

            self.assertEqual(errors, [])
        finally:
            ctx.close()

    def test_mobile_320px_bilingual_zh_and_en_layout_and_copy(self) -> None:
        for language in ("zh", "en"):
            with self.subTest(language=language):
                ctx, page, _, errors = self._open_page(320, 720, language=language)
                try:
                    week_info = self._inspect_quota(
                        page,
                        [
                            self._entry(
                                "codex",
                                window="week",
                                window_minutes=10080,
                                used_percent=48.0,
                                signal="official",
                                status="current",
                            )
                        ],
                        show_inactive=True,
                    )
                    self.assertTrue(week_info["sectionVisible"])
                    self.assertLessEqual(week_info["scrollWidth"], week_info["innerWidth"] + 1)
                    self.assertEqual(len(week_info["tiles"]), 1)
                    tile = week_info["tiles"][0]
                    self.assertEqual(tile["arcs"], 1)
                    self.assertLessEqual(tile["circles"], 2)
                    self.assertLessEqual(tile["right"], 321)
                    self.assertIn("48%", tile["metrics"])
                    self.assertFalse(week_info["leg5hVisible"])

                    section_text = week_info["sectionText"]
                    lowered = section_text.lower()
                    self.assertNotIn("5h", lowered)
                    if language == "zh":
                        self.assertNotIn("外环", section_text)
                        self.assertNotIn("内环", section_text)
                        self.assertTrue(re.search(r"[\u4e00-\u9fff]", section_text))
                    else:
                        self.assertNotIn("outer", lowered)
                        self.assertNotIn("inner", lowered)
                        self.assertIsNone(re.search(r"[\u4e00-\u9fff]", section_text))

                    dual_info = self._inspect_quota(
                        page,
                        [
                            self._entry("antigravity", window="5h", window_minutes=300, used_percent=15.0),
                            self._entry("antigravity", window="week", window_minutes=10080, used_percent=52.0),
                        ],
                        show_inactive=True,
                    )
                    self.assertTrue(dual_info["sectionVisible"])
                    self.assertEqual(dual_info["tiles"][0]["arcs"], 2)
                    self.assertLessEqual(dual_info["scrollWidth"], dual_info["innerWidth"] + 1)

                    empty_info = self._inspect_quota(page, [], show_inactive=True)
                    self.assertFalse(empty_info["sectionVisible"])
                    self.assertLessEqual(empty_info["scrollWidth"], empty_info["innerWidth"] + 1)
                    self.assertEqual(errors, [])
                finally:
                    ctx.close()

    def test_inactive_toggle_and_keyboard_filter_interaction_preserved(self) -> None:
        ctx, page, _, errors = self._open_page(1440, 900, language="zh")
        try:
            entries = [
                self._entry("antigravity", window="week", window_minutes=10080, used_percent=22.0),
                self._entry("codex", window="week", window_minutes=10080, used_percent=39.0),
            ]
            hidden_inactive = self._inspect_quota(page, entries, show_inactive=False)
            self.assertTrue(hidden_inactive["sectionVisible"])
            self.assertEqual([t["tool"] for t in hidden_inactive["tiles"]], ["antigravity"])
            self.assertTrue(hidden_inactive["toggleVisible"])

            page.click("#bento-toggle-inactive-btn")
            shown_inactive = page.evaluate(
                f"""() => {{
                    {_IS_VISIBLE_JS}
                    return Array.from(document.querySelectorAll('#bento-ring-grid .ring-tile'))
                        .filter(isVisible)
                        .map((tile) => tile.dataset.quotaTool || '');
                }}"""
            )
            self.assertEqual(set(shown_inactive), {"antigravity", "codex"})

            codex_tile = page.locator('#bento-ring-grid .ring-tile[data-quota-tool="codex"]')
            codex_tile.focus()
            page.keyboard.press("Enter")
            self.assertEqual(errors, [])
        finally:
            ctx.close()


if __name__ == "__main__":
    unittest.main()
