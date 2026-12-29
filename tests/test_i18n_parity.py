"""Bilingual i18n parity gate for Python text tables and the offline Dashboard."""
from tests import _hermetic  # noqa: F401

import importlib
import inspect
import pkgutil
import re
import string
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

import tokens_cli
from tokens_cli import config, dashboard_wire, demo, report_dashboard, report_html

try:
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover
    sync_playwright = None


CJK_RE = re.compile(r"[\u3400-\u9fff]")
EN_PROSE_WORD_RE = re.compile(r"(?<![A-Za-z0-9_/-])[A-Za-z]{2,}(?![A-Za-z0-9_/-])")
_FORMATTER = string.Formatter()

# Synthetic Chinese project name injected into the Dashboard test fixture so
# user-owned Chinese identifiers are exercised against the whitelist without
# masking untranslated Chinese UI labels around them.
SYNTHETIC_ZH_PROJECT = "中文演示项目"

# Whitelist for English values inside Python language tables (qualified_key -> reason).
PYTHON_EN_CJK_WHITELIST: dict[str, str] = {
    "tokens_cli.cli._HELP_TEXT.en.since": (
        "English --since help intentionally lists the Chinese date aliases; "
        "same wording the parser help has always shown."
    ),
}

# Whitelist for exact UI controls that intentionally display Chinese text in English mode.
DASHBOARD_EN_CONTROL_WHITELIST: dict[tuple[str, str, str], str] = {
    ("text", "button#lang-btn", "中文"): (
        "Language toggle button intentionally shows '中文' in English mode so "
        "Chinese-speaking users can switch back."
    ),
}

# Whitelist for synthetic fixture data tokens (stripped before checking residual CJK,
# so surrounding UI text like '项目 · synthetic/中文演示项目' still fails on '项目').
DASHBOARD_EN_DATA_WHITELIST: dict[str, str] = {
    SYNTHETIC_ZH_PROJECT: (
        "Synthetic fixture project name in Chinese; represents user-owned cwd "
        "data that the dashboard must preserve verbatim."
    ),
}

# Whitelist for intentional English-only product/technical terms in Chinese mode
# (coarse reverse check for >= 3-word pure-English UI sentences).
DASHBOARD_ZH_ENGLISH_WHITELIST: dict[str, str] = {
    "antigravity · claude · codex · gemini · opencode": (
        "Tool source identifiers joined by middle dots."
    ),
}


def discover_python_i18n_tables():
    """Auto-discover language-grouped dicts across all tokens_cli modules."""
    discovered = []
    seen_ids = set()
    package_modules = sorted(
        pkgutil.walk_packages(tokens_cli.__path__, tokens_cli.__name__ + "."),
        key=lambda info: info.name,
    )
    for mod_info in package_modules:
        module = importlib.import_module(mod_info.name)
        for attr_name, value in sorted(vars(module).items()):
            if not isinstance(value, dict) or not value:
                continue
            keys = set(value.keys())
            if not (keys <= {"zh", "en"}):
                continue
            # Skip runtime caches mapping language codes to classes (e.g. cli._PARSER_CLASSES).
            if any(isinstance(v, type) for v in value.values()):
                continue
            if id(value) in seen_ids:
                continue
            seen_ids.add(id(value))
            discovered.append((f"{mod_info.name}.{attr_name}", value))
    return discovered


def extract_placeholders(template: str):
    """Return a normalized multiset/set signature of format placeholders."""
    named = set()
    positional = 0
    for _literal, field_name, _format_spec, _conversion in _FORMATTER.parse(template):
        if field_name is None:
            continue
        if field_name == "":
            positional += 1
        else:
            root = field_name.split(".", 1)[0].split("[", 1)[0]
            named.add(root)
    return named, positional


def iter_en_strings(value, path: str):
    """Yield (path, text) for every string nested inside an English table value."""
    if isinstance(value, str):
        yield path, value
    elif isinstance(value, dict):
        for key, item in sorted(value.items(), key=lambda kv: str(kv[0])):
            yield from iter_en_strings(item, f"{path}.{key}")
    elif isinstance(value, (list, tuple)):
        for idx, item in enumerate(value):
            yield from iter_en_strings(item, f"{path}[{idx}]")


class PythonI18nParityTests(unittest.TestCase):
    """Static parity checks across all auto-discovered Python zh/en tables."""

    @classmethod
    def setUpClass(cls):
        cls.tables = discover_python_i18n_tables()

    def test_discovers_language_tables(self):
        names = {name for name, _ in self.tables}
        self.assertGreaterEqual(len(names), 5, f"Expected >=5 language tables, found: {sorted(names)}")
        for expected_module in (
            "tokens_cli.doctor.",
            "tokens_cli.outcomes.",
            "tokens_cli.quota.",
            "tokens_cli.report_html.",
            "tokens_cli.report_term.",
        ):
            self.assertTrue(
                any(name.startswith(expected_module) for name in names),
                f"Expected at least one language table in {expected_module[:-1]}",
            )

    def _assert_dict_parity(self, table_name: str, zh_val, en_val):
        self.assertEqual(
            isinstance(zh_val, dict),
            isinstance(en_val, dict),
            f"{table_name}: structural mismatch between zh ({type(zh_val).__name__}) and en ({type(en_val).__name__})",
        )
        if not isinstance(zh_val, dict):
            return
        zh_keys = set(zh_val.keys())
        en_keys = set(en_val.keys())
        missing_in_en = sorted(zh_keys - en_keys)
        missing_in_zh = sorted(en_keys - zh_keys)
        self.assertEqual(
            zh_keys,
            en_keys,
            f"{table_name}: zh/en key mismatch (missing_in_en={missing_in_en}, missing_in_zh={missing_in_zh})",
        )
        for key in sorted(zh_keys):
            self._assert_dict_parity(f"{table_name}.{key}", zh_val[key], en_val[key])

    def test_zh_and_en_keys_match(self):
        for table_name, table in self.tables:
            with self.subTest(table=table_name):
                self.assertEqual(
                    {"zh", "en"},
                    set(table.keys()),
                    f"{table_name}: must define both 'zh' and 'en' groups",
                )
                self._assert_dict_parity(table_name, table["zh"], table["en"])

    def _assert_placeholders(self, table_name: str, zh_val, en_val):
        if isinstance(zh_val, dict) and isinstance(en_val, dict):
            for key in sorted(set(zh_val.keys()) & set(en_val.keys())):
                self._assert_placeholders(f"{table_name}.{key}", zh_val[key], en_val[key])
            return
        if isinstance(zh_val, str) and isinstance(en_val, str):
            zh_ph = extract_placeholders(zh_val)
            en_ph = extract_placeholders(en_val)
            self.assertEqual(
                zh_ph,
                en_ph,
                f"{table_name}: placeholder mismatch zh={zh_ph} vs en={en_ph} "
                f"(zh={zh_val!r}, en={en_val!r})",
            )

    def test_format_placeholders_match(self):
        for table_name, table in self.tables:
            if "zh" not in table or "en" not in table:
                continue
            with self.subTest(table=table_name):
                self._assert_placeholders(table_name, table["zh"], table["en"])

    def test_english_values_have_no_cjk(self):
        leaks = []
        for table_name, table in self.tables:
            if "en" not in table:
                continue
            for path, text in iter_en_strings(table["en"], f"{table_name}.en"):
                if path in PYTHON_EN_CJK_WHITELIST:
                    continue
                if CJK_RE.search(text):
                    leaks.append((path, text))
        self.assertEqual([], leaks, f"CJK characters found in Python 'en' text tables: {leaks}")

    def test_cost_core_tiers_and_aliases_have_english_parity(self):
        assets_dir = Path(tokens_cli.__file__).resolve().parent / "dashboard_assets"
        cost_core = (assets_dir / "cost_core.js").read_text(encoding="utf-8")
        dashboard_js = (assets_dir / "dashboard.js").read_text(encoding="utf-8")

        tier_match = re.search(
            r"const\s+COST_TIER_EN\s*=\s*Object\.freeze\(\{(.*?)\}\);",
            dashboard_js,
            re.DOTALL,
        )
        self.assertIsNotNone(tier_match, "COST_TIER_EN map not found in dashboard.js")
        en_map = dict(
            re.findall(
                r"'((?:\\.|[^'\\])*)'\s*:\s*'((?:\\.|[^'\\])*)'",
                tier_match.group(1),
            )
        )
        self.assertTrue(en_map, "COST_TIER_EN must not be empty")

        bad_en = [
            (k, v) for k, v in en_map.items()
            if not v.strip() or CJK_RE.search(v)
        ]
        self.assertEqual([], bad_en, f"COST_TIER_EN has blank or CJK English values: {bad_en}")

        ref_tiers = set(re.findall(r"\btier\s*:\s*'((?:\\.|[^'\\])*)'", cost_core))
        alias_note_match = re.search(r"const\s+COST_ALIAS_NOTE\s*=\s*'((?:\\.|[^'\\])*)'", cost_core)
        self.assertIsNotNone(alias_note_match, "COST_ALIAS_NOTE not found in cost_core.js")
        ref_tiers.add(alias_note_match.group(1))
        alias_notes_block = re.search(
            r"const\s+COST_ALIAS_NOTES\s*=\s*\{(.*?)\};",
            cost_core,
            re.DOTALL,
        )
        self.assertIsNotNone(alias_notes_block, "COST_ALIAS_NOTES not found in cost_core.js")
        ref_tiers.update(
            re.findall(r":\s*'((?:\\.|[^'\\])*)'", alias_notes_block.group(1))
        )
        self.assertGreaterEqual(len(ref_tiers), 15)

        missing = sorted(t for t in ref_tiers if t not in en_map)
        self.assertEqual(
            [],
            missing,
            "Built-in cost_core.js tier/alias notes missing from dashboard.js COST_TIER_EN:\n"
            + "\n".join(missing),
        )


def _build_synthetic_dashboard_payload():
    """Build a deterministic synthetic payload that activates every major dashboard panel."""
    today = date(2026, 7, 2)
    bundle = demo.build_demo(today=today, sources=list(demo.DEMO_SOURCES))
    records = list(bundle["records"])
    # Include one record whose cwd carries a Chinese project name to exercise
    # the synthetic-data whitelist.
    sample = dict(records[-1])
    sample["cwd"] = f"/synthetic/{SYNTHETIC_ZH_PROJECT}"
    records.append(sample)

    with mock.patch("tokens_cli.dashboard_payload.readers.build_session_index", return_value={}), \
         mock.patch("tokens_cli.dashboard_payload.readers.session_title", return_value=""), \
         mock.patch("tokens_cli.dashboard_payload.readers.load_session_summaries", return_value={}):
        payload = report_dashboard.build_payload(
            records,
            since=bundle["since"],
            until=bundle["until"],
            sources=bundle["sources"],
            generated_at=bundle["generated_at"],
            session_titles=bundle["session_titles"],
            include_quota=False,
        )

    payload["request_models"] = [
        {
            "source": "claude",
            "request": "claude-sonnet-4-5-req",
            "model": "claude-sonnet-4-5",
            "calls": 12,
            "total": 120000,
        },
        {
            "source": "codex",
            "request": "gpt-5-codex-req",
            "model": "gpt-5-codex",
            "calls": 8,
            "total": 80000,
        },
    ]
    payload["outcomes"] = {
        "schema": 3,
        "status": "ok",
        "reasons": {},
        "range": {"since": bundle["since"], "until": bundle["until"]},
        "totals": {
            "sessions": 18,
            "tokens": 5000000,
            "cost": 24.5,
            "commits": 14,
            "no_session_commits": 1,
            "sessions_without_commits": 3,
            "no_repo_sessions": 2,
            "added": 1200,
            "deleted": 300,
            "files": 25,
            "surviving": 980,
            "settled_cost": 20.0,
            "rework_tax": 2.4,
            "retained_per_dollar": 49.0,
            "retained_per_dollar_settled": 49.0,
            "cost_per_commit": 1.75,
        },
        "days": [
            {"day": "2026-07-01", "commits": 4, "added": 300, "surviving": 260},
            {"day": "2026-07-02", "commits": 3, "added": 200, "surviving": 0},
        ],
        "projects": [],
        "models": [
            {
                "model": "claude-sonnet-4-5",
                "sessions": 8,
                "cost": 12.0,
                "settled_cost": 10.0,
                "commits": 6.0,
                "added": 500.0,
                "surviving": 420.0,
                "pending_added": 50.0,
                "retained_per_dollar": 42.0,
                "rework_tax": 0.9,
                "low_sample": False,
                "aliases": ["claude-sonnet-4.5"],
            },
            {
                "model": "gpt-5-codex",
                "sessions": 6,
                "cost": 8.0,
                "settled_cost": 7.0,
                "commits": 5.0,
                "added": 400.0,
                "surviving": 330.0,
                "pending_added": 30.0,
                "retained_per_dollar": 47.1,
                "rework_tax": 0.7,
                "low_sample": False,
                "aliases": [],
            },
            {
                "model": "gemini-2.5-pro",
                "sessions": 2,
                "cost": 2.0,
                "settled_cost": 1.5,
                "commits": 1.0,
                "added": 100.0,
                "surviving": 80.0,
                "pending_added": 10.0,
                "retained_per_dollar": 53.3,
                "rework_tax": 0.2,
                "low_sample": True,
                "aliases": [],
            },
        ],
        "sources": [
            {
                "source": "claude",
                "sessions": 8,
                "cost": 12.0,
                "settled_cost": 10.0,
                "commits": 6.0,
                "added": 500.0,
                "surviving": 420.0,
                "pending_added": 50.0,
                "retained_per_dollar": 42.0,
                "rework_tax": 0.9,
                "low_sample": False,
            },
            {
                "source": "codex",
                "sessions": 6,
                "cost": 8.0,
                "settled_cost": 7.0,
                "commits": 5.0,
                "added": 400.0,
                "surviving": 330.0,
                "pending_added": 30.0,
                "retained_per_dollar": 47.1,
                "rework_tax": 0.7,
                "low_sample": False,
            },
        ],
        "tasks": {
            "available": True,
            "loading": False,
            "agents": [
                {
                    "agent": "claude-code",
                    "tasks": 5,
                    "merged_tasks": 5,
                    "avg_cost_merged": 1.2,
                    "median_cost_merged": 1.1,
                    "rework_rate": 0.2,
                    "avg_rework": 0.4,
                    "avg_tokens": 20000,
                    "unmatched_tasks": 0,
                },
                {
                    "agent": "codex",
                    "tasks": 4,
                    "merged_tasks": 3,
                    "avg_cost_merged": 2.4,
                    "median_cost_merged": 2.0,
                    "rework_rate": 0.5,
                    "avg_rework": 1.2,
                    "avg_tokens": 30000,
                    "unmatched_tasks": 1,
                },
            ],
            "top_tasks": [
                {
                    "id": "t-1",
                    "title": "Refactor parser pipeline",
                    "agent": "claude-code",
                    "cost": 1.8,
                    "tokens": 25000,
                    "merged": True,
                    "rework_count": 0,
                },
                {
                    "id": "t-2",
                    "title": "Audit attribution flow",
                    "agent": "codex",
                    "cost": 3.5,
                    "tokens": 42000,
                    "merged": True,
                    "rework_count": 2,
                },
            ],
            "evidence": {"worktree": 6, "command": 2, "time_window": 1},
        },
        "no_commit_sessions": [],
        "no_repo_sessions": [],
    }
    payload["quota"] = {
        "generated_at": "2026-07-02T12:00:00+08:00",
        "codex": [
            {
                "plan": "plus",
                "limit": "codex",
                "window": "5h",
                "window_minutes": 300,
                "used_percent": 42,
                "observed_at": "2026-07-02T11:50:00+08:00",
                "resets_at": "2026-07-02T15:00:00+08:00",
                "projection": {"status": "safe"},
            },
            {
                "plan": "plus",
                "limit": "codex-week",
                "window": "week",
                "window_minutes": 10080,
                "used_percent": 82,
                "observed_at": "2026-07-02T11:50:00+08:00",
                "resets_at": "2026-07-05T15:00:00+08:00",
                "projection": {"status": "hit", "projected_at": "2026-07-03T18:00:00+08:00"},
            },
        ],
        "claude": {
            "used_percent": 35,
            "window_minutes": 300,
            "observed_at": "2026-07-02T11:55:00+08:00",
            "window_start": "2026-07-02T08:00:00+08:00",
            "window_end": "2026-07-02T13:00:00+08:00",
            "safe_windows": 8,
            "projection": {"status": "past_floor", "projected_at": "2026-07-02T12:40:00+08:00"},
        },
    }
    return payload, bundle


_COLLECT_VISIBLE_CJK_JS = """(stage) => {
  const CJK = /[\\u3400-\\u9fff]/;
  const ATTRS = ['title', 'aria-label', 'placeholder'];
  const hits = [];
  function isVisible(el) {
    if (!el || el.nodeType !== 1) return false;
    if (el.closest('script,style,template,[hidden],[aria-hidden="true"]')) return false;
    let cur = el;
    while (cur && cur.nodeType === 1) {
      const cs = getComputedStyle(cur);
      if (cs.display === 'none' || cs.visibility === 'hidden' || cs.opacity === '0') return false;
      cur = cur.parentElement;
    }
    const r = el.getBoundingClientRect();
    return r.width > 0 || r.height > 0;
  }
  function pathOf(el) {
    const parts = [];
    let cur = el;
    while (cur && cur.nodeType === 1 && parts.length < 4) {
      let s = cur.tagName.toLowerCase();
      if (cur.id) { parts.unshift(s + '#' + cur.id); break; }
      if (cur.className && typeof cur.className === 'string') {
        const cls = cur.className.trim().split(/\\s+/)[0];
        if (cls) s += '.' + cls;
      }
      parts.unshift(s);
      cur = cur.parentElement;
    }
    return parts.join('>');
  }
  const walker = document.createTreeWalker(
    document.body,
    NodeFilter.SHOW_ELEMENT | NodeFilter.SHOW_TEXT
  );
  while (walker.nextNode()) {
    const node = walker.currentNode;
    if (node.nodeType === 3) {
      const txt = node.nodeValue.trim();
      if (txt && CJK.test(txt) && isVisible(node.parentElement)) {
        hits.push({stage, kind: 'text', path: pathOf(node.parentElement), value: txt});
      }
    } else if (node.nodeType === 1) {
      let vis = null;
      for (const attr of ATTRS) {
        const val = node.getAttribute(attr);
        if (val && CJK.test(val)) {
          if (vis === null) vis = isVisible(node);
          if (vis) hits.push({stage, kind: 'attr:' + attr, path: pathOf(node), value: val});
        }
      }
    }
  }
  return hits;
}"""


_COLLECT_VISIBLE_EN_IN_ZH_JS = """(stage) => {
  const CJK = /[\\u3400-\\u9fff]/;
  const hits = [];
  function isVisible(el) {
    if (!el || el.nodeType !== 1) return false;
    if (el.closest('script,style,template,code,kbd,pre,[hidden],[aria-hidden="true"]')) return false;
    let cur = el;
    while (cur && cur.nodeType === 1) {
      const cs = getComputedStyle(cur);
      if (cs.display === 'none' || cs.visibility === 'hidden' || cs.opacity === '0') return false;
      cur = cur.parentElement;
    }
    const r = el.getBoundingClientRect();
    return r.width > 0 || r.height > 0;
  }
  function pathOf(el) {
    const parts = [];
    let cur = el;
    while (cur && cur.nodeType === 1 && parts.length < 4) {
      let s = cur.tagName.toLowerCase();
      if (cur.id) { parts.unshift(s + '#' + cur.id); break; }
      parts.unshift(s);
      cur = cur.parentElement;
    }
    return parts.join('>');
  }
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  while (walker.nextNode()) {
    const node = walker.currentNode;
    const txt = node.nodeValue.trim();
    if (!txt || CJK.test(txt)) continue;
    const m = txt.match(/[A-Za-z]{2,}/g);
    if (!m || m.length < 3) continue;
    if (!isVisible(node.parentElement)) continue;
    hits.push({stage, path: pathOf(node.parentElement), value: txt});
  }
  return hits;
}"""


def _is_whitelisted_en_cjk_hit(hit: dict) -> bool:
    """Return True if a CJK hit in English mode is covered by explicit whitelists."""
    if (hit["kind"], hit["path"], hit["value"]) in DASHBOARD_EN_CONTROL_WHITELIST:
        return True
    stripped = hit["value"]
    for token in DASHBOARD_EN_DATA_WHITELIST:
        if token in stripped:
            stripped = stripped.replace(token, "")
    return not CJK_RE.search(stripped)


@unittest.skipIf(sync_playwright is None, "Playwright is not installed")
class DashboardI18nParityTests(unittest.TestCase):
    """Browser runtime checks for English CJK leaks and coarse Chinese reverse leaks."""

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.payload, cls.bundle = _build_synthetic_dashboard_payload()
        cls.html_path = Path(cls._tmp.name) / "i18n-parity-demo.html"
        cls.html_path.write_text(
            report_dashboard.render_dashboard(
                dashboard_wire.encode_payload(cls.payload),
                demo=True,
                language="zh",
            ),
            encoding="utf-8",
        )
        cls._playwright = sync_playwright().start()
        try:
            cls._browser = cls._playwright.chromium.launch(headless=True)
        except Exception as exc:  # pragma: no cover
            cls._playwright.stop()
            cls._tmp.cleanup()
            raise unittest.SkipTest(f"Chromium is unavailable: {exc}")

    @classmethod
    def tearDownClass(cls):
        cls._browser.close()
        cls._playwright.stop()
        cls._tmp.cleanup()

    def _open_page(self):
        context = self._browser.new_context(
            viewport={"width": 1440, "height": 900},
            reduced_motion="reduce",
        )
        page = context.new_page()
        page.set_default_timeout(5000)
        page_errors = []
        console_errors = []
        page.on("pageerror", lambda err: page_errors.append(str(err)))
        page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
        page.route("http://**/*", lambda route: route.abort())
        page.route("https://**/*", lambda route: route.abort())
        self.addCleanup(context.close)
        page.goto(self.html_path.as_uri(), wait_until="load")
        page.wait_for_function("() => document.getElementById('k-total')?.textContent.length > 0")
        return page, page_errors, console_errors

    def _expand_all_sections_and_details(self, page):
        page.evaluate("""() => {
          if (typeof setDigAll === 'function') setDigAll(true);
          document.querySelectorAll('[data-lazy]').forEach(el => {
            if (typeof renderLazy === 'function' && el.dataset.lazy) {
              if (lazyState[el.dataset.lazy]) lazyState[el.dataset.lazy].visible = true;
              renderLazy(el.dataset.lazy, true);
            }
          });
          document.querySelectorAll('details').forEach(d => { if (!d.hidden) d.open = true; });
        }""")
        page.wait_for_timeout(120)

    def test_english_mode_has_no_residual_cjk(self):
        page, page_errors, console_errors = self._open_page()

        # Switch to English via the UI language toggle inside the Settings popover (#107 topbar ≤3 controls).
        page.click("#mods-btn")
        page.click("#lang-btn")
        page.wait_for_function("() => document.documentElement.lang === 'en'")
        page.keyboard.press("Escape")
        self._expand_all_sections_and_details(page)

        # Ensure the Today HUD is expanded and visible (includes quota rows).
        hud_toggle = page.locator("#hud-toggle")
        if hud_toggle.count() and hud_toggle.get_attribute("aria-expanded") == "false":
            hud_toggle.dispatch_event("click")
            page.wait_for_timeout(50)

        raw_hits = []

        def collect(stage: str):
            raw_hits.extend(page.evaluate(_COLLECT_VISIBLE_CJK_JS, stage))

        collect("all_expanded")

        # 1. Settings popover (#mods-pop) + toggle one tool off/on to exercise
        #    #hidden-sources-pill and [data-all-tools-badge].
        page.locator("#mods-btn").dispatch_event("click")
        page.wait_for_timeout(60)
        collect("mods_pop")
        src_cb = page.locator("#sources-list input[type=checkbox]").first
        if src_cb.count():
            src_cb.dispatch_event("click")
            page.wait_for_timeout(60)
            collect("source_hidden")
            if page.locator("#hidden-sources-pill").is_visible():
                page.locator("#hidden-sources-pill").dispatch_event("click")
                page.wait_for_timeout(60)
        page.locator("#mods-btn").dispatch_event("click")

        # 2. Signal Dock Peek across all 4 signal types (default + exact layer).
        for exact_on in (False, True):
            if exact_on:
                page.locator("#exact-btn").dispatch_event("click")
            for stype in ("model", "period", "project", "session"):
                el = page.locator(f'[data-signal-type="{stype}"]').first
                if el.count():
                    el.dispatch_event("focusin")
                    page.locator("#signal-main").dispatch_event("click")
                    page.wait_for_timeout(40)
                    collect(f"signal_{'exact_' if exact_on else ''}{stype}")
                    page.locator("#signal-main").dispatch_event("click")
                    el.dispatch_event("focusout")
        page.locator("#exact-btn").dispatch_event("click")

        # 3. Time Probe active + peeking a model while pinned to a period.
        bar = page.locator('[data-signal-type="period"]').first
        if bar.count():
            bar.dispatch_event("click")
            page.wait_for_timeout(60)
            collect("time_probe_active")
            mel = page.locator('[data-signal-type="model"]').first
            if mel.count():
                mel.dispatch_event("focusin")
                page.locator("#signal-main").dispatch_event("click")
                page.wait_for_timeout(40)
                collect("time_probe_peek_model")
                page.locator("#signal-main").dispatch_event("click")
                mel.dispatch_event("focusout")
            page.locator("#probe-close").dispatch_event("click")
            page.wait_for_timeout(50)

        # 4. Interactive panels: View pop, Peak profile, Interval lens, GLM compare,
        #    Destinations table view, Value comparison By tool.
        for name, sel in (
            ("view_pop", "#view-capsule"),
            ("peak_profile", "#peak-btn"),
            ("interval_lens", "#interval-btn"),
            ("glm_compare", "#glm-compare-btn"),
            ("flow_table", '[data-dest-view="table"]'),
            ("value_by_tool", 'button[data-value-mode="source"]'),
        ):
            loc = page.locator(sel).first
            if loc.count():
                loc.dispatch_event("click")
                page.wait_for_timeout(60)
                collect(name)
        for sel in ("#view-capsule", "#peak-close", "#interval-btn"):
            loc = page.locator(sel).first
            if loc.count():
                loc.dispatch_event("click")
                page.wait_for_timeout(40)

        # 5. Data Trail across all 4 steps.
        page.keyboard.press("i")
        page.wait_for_timeout(60)
        collect("trail_scope")
        for step_name, sel in (
            ("trail_models", '[data-trail-action="models"]'),
            ("trail_model_pick", '[data-trail-model]'),
            ("trail_evidence", '[data-trail-action="evidence"]'),
            ("trail_branch", '[data-trail-branch]'),
        ):
            loc = page.locator(sel).first
            if loc.count():
                loc.dispatch_event("click")
                page.wait_for_timeout(50)
                collect(step_name)
        if page.locator("#trail-close").count():
            page.locator("#trail-close").dispatch_event("click")

        # 6. Budget editor + Credit editor (populate Saved Budgets, Credit panel, HUD credits).
        page.locator("#budget-edit").dispatch_event("click")
        page.wait_for_timeout(50)
        collect("budget_modal")
        page.fill("#budget-amount", "100")
        page.locator("#budget-save").dispatch_event("click")
        page.wait_for_timeout(50)
        collect("budget_saved")

        page.locator("#cost-credit-btn").dispatch_event("click")
        page.wait_for_timeout(50)
        collect("credit_modal")
        page.fill("#credit-name", "Demo Pack")
        cb = page.locator("#credit-sources-list input[type=checkbox]").first
        if cb.count():
            cb.check()
        page.fill("#credit-amount", "50")
        page.fill("#credit-start", "2026-06-01")
        page.fill("#credit-end", "2026-07-15")
        page.locator("#credit-save").dispatch_event("click")
        page.wait_for_timeout(60)
        collect("credit_saved")

        # 7. Modals: Cost price editor (with currency switch confirm), Budget manager
        #    (with delete confirm), Almanac, Achievements (with badge & categories),
        #    Help, Passport, Receipt, Session Replay.
        modals = (
            ("cost_modal", "#cost-price-btn", "#cost-x"),
            ("budget_manager", "#budget-manage", "#budget-manager-x"),
            ("almanac_modal", "#almanac-open", "#almanac-x"),
            ("ach_modal", "#ach-open", "#ach-x"),
            ("help_modal", "key:?", "#help-close"),
            ("passport_modal", "#passport-btn", "#share-close"),
            ("receipt_modal", "#receipt-btn", "#share-close"),
            ("replay_modal", "[data-dest-replay]", "#replay-x"),
        )
        for name, opener, closer in modals:
            if opener.startswith("key:"):
                page.keyboard.press(opener.split(":", 1)[1])
            else:
                loc = page.locator(opener).first
                self.assertGreater(loc.count(), 0, f"Expected opener {opener} for {name}")
                loc.dispatch_event("click")
            page.wait_for_timeout(70)
            if opener == "#cost-price-btn":
                inp = page.locator("#cost-editor-list input.cost-rate").first
                if inp.count():
                    inp.fill("2.5")
                    inp.dispatch_event("input")
                page.select_option("#cost-currency", "CNY")
                page.wait_for_timeout(40)
            elif opener == "#budget-manage":
                if page.locator("[data-budget-delete]").count():
                    page.locator("[data-budget-delete]").first.dispatch_event("click")
                    page.wait_for_timeout(40)
            elif opener == "#ach-open":
                if page.locator("#ach-earned-grid .badge").count():
                    page.locator("#ach-earned-grid .badge").first.dispatch_event("click")
                cats = page.locator("#ach-body .cat-h")
                for idx in range(min(3, cats.count())):
                    cats.nth(idx).dispatch_event("click")
                page.wait_for_timeout(50)
            collect(name)
            page.locator(closer).dispatch_event("click")
            page.wait_for_timeout(40)

        # 8. Command palette.
        page.evaluate("openPalette()")
        page.wait_for_timeout(50)
        collect("cmd_palette")
        page.evaluate("closePalette()")

        # 9. Granularities (day, week), range presets, and theme cycling.
        for gran in ("day", "week"):
            page.locator(f'#tabs button[data-gran="{gran}"]').dispatch_event("click")
            page.wait_for_timeout(60)
            collect(f"gran_{gran}")
        for btn in page.locator("#range-presets button").all():
            btn.dispatch_event("click")
            page.wait_for_timeout(40)
            collect("range_preset")
        page.locator("#theme-btn").dispatch_event("click")
        page.wait_for_timeout(40)
        collect("theme_cycle")

        # Sanity check: the synthetic Chinese project name actually rendered and hit the whitelist.
        self.assertTrue(
            any(SYNTHETIC_ZH_PROJECT in h["value"] for h in raw_hits),
            f"Expected synthetic Chinese project '{SYNTHETIC_ZH_PROJECT}' to appear in DOM",
        )

        # Deduplicate unwhitelisted CJK leaks for clear diagnostics.
        leaks = {}
        for hit in raw_hits:
            if _is_whitelisted_en_cjk_hit(hit):
                continue
            key = (hit["kind"], hit["path"], hit["value"])
            leaks.setdefault(key, hit["stage"])

        formatted = [
            f"[{kind}] ({stage}) {path}: {value!r}"
            for (kind, path, value), stage in sorted(leaks.items())
        ]
        self.assertEqual(
            [],
            formatted,
            "Residual CJK text/attributes found in English Dashboard:\n" + "\n".join(formatted[:25]),
        )
        self.assertEqual([], page_errors, f"Unexpected page errors: {page_errors}")
        self.assertEqual([], console_errors, f"Unexpected console errors: {console_errors}")

    def test_chinese_mode_has_no_untranslated_english_ui_sentences(self):
        """Coarse reverse check: visible >=3-word pure-English UI text in Chinese mode."""
        page, page_errors, console_errors = self._open_page()
        self.assertEqual("zh-CN", page.evaluate("() => document.documentElement.lang"))
        self._expand_all_sections_and_details(page)

        raw_nodes = []
        raw_nodes.extend(page.evaluate(_COLLECT_VISIBLE_EN_IN_ZH_JS, "zh_expanded"))

        page.locator("#mods-btn").dispatch_event("click")
        page.wait_for_timeout(50)
        raw_nodes.extend(page.evaluate(_COLLECT_VISIBLE_EN_IN_ZH_JS, "zh_mods_pop"))
        page.locator("#mods-btn").dispatch_event("click")

        for name, opener, closer in (
            ("zh_cost_modal", "#cost-price-btn", "#cost-x"),
            ("zh_budget_modal", "#budget-edit", "#budget-x"),
            ("zh_credit_modal", "#cost-credit-btn", "#credit-x"),
        ):
            page.locator(opener).first.dispatch_event("click")
            page.wait_for_timeout(50)
            raw_nodes.extend(page.evaluate(_COLLECT_VISIBLE_EN_IN_ZH_JS, name))
            page.locator(closer).dispatch_event("click")
            page.wait_for_timeout(40)

        # Fixture-provided strings (session titles, task titles, synthetic paths, model/source names).
        fixture_strings = set(self.bundle["session_titles"].values())
        fixture_strings.update(
            task["title"] for task in self.payload["outcomes"]["tasks"]["top_tasks"]
        )

        suspects = {}
        for item in raw_nodes:
            text = item["value"]
            words = EN_PROSE_WORD_RE.findall(text)
            if len(words) < 3:
                continue
            if text in fixture_strings or text in DASHBOARD_ZH_ENGLISH_WHITELIST:
                continue
            # Exclude synthetic paths / command-like fragments containing slashes or flags.
            if "/" in text or "--" in text:
                continue
            # Exclude intentional ALL-CAPS decorative section eyebrows (e.g. 'WORK MODE ATLAS · LOCAL PATTERNS').
            letters = [ch for ch in text if ch.isalpha()]
            if letters and all(ch.isupper() for ch in letters):
                continue
            suspects.setdefault((item["path"], text), item["stage"])

        formatted = [
            f"({stage}) {path}: {text!r}"
            for (path, text), stage in sorted(suspects.items())
        ]
        self.assertEqual(
            [],
            formatted,
            "Unexpected >=3-word pure-English UI text in Chinese Dashboard:\n"
            + "\n".join(formatted[:20]),
        )
        self.assertEqual([], page_errors, f"Unexpected page errors: {page_errors}")
        self.assertEqual([], console_errors, f"Unexpected console errors: {console_errors}")


class ReportHtmlGlassAndSecurityTests(unittest.TestCase):
    """Security, resilience, i18n, and Liquid Glass CSS checks for static HTML reports."""

    def _render(self, mode, rows, focus_date, focus_label, all_sources, lang="en", discovery=None):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(config, "OUT_DIR", tmp):
            out = Path(
                report_html.write_report(
                    mode, rows, focus_date, focus_label, all_sources,
                    lang=lang, discovery=discovery,
                )
            )
            self.assertEqual(Path(tmp).resolve(), out.resolve().parent)
            return out.name, out.read_text(encoding="utf-8")

    def test_csp_offline_and_no_script_or_external_urls(self):
        rows = [
            ("2026-07-01", {
                "total": 125_000, "calls": 42,
                "by_model": [("claude-sonnet-4-5", 90_000), ("gpt-5-codex", 35_000)],
                "by_source": [("claude", 90_000), ("codex", 35_000)],
            }),
            ("2026-07-02", {
                "total": 240_000, "calls": 61,
                "by_model": [("claude-sonnet-4-5", 160_000), ("gpt-5-codex", 80_000)],
                "by_source": [("claude", 160_000), ("codex", 80_000)],
            }),
        ]
        _, doc = self._render("day", rows, "2026-07-02", "Today", ["claude", "codex"], lang="en")
        self.assertIn(
            '<meta http-equiv="Content-Security-Policy" '
            'content="default-src \'none\'; style-src \'unsafe-inline\'; img-src data:;">',
            doc,
        )
        self.assertNotIn("<script", doc.lower())
        self.assertNotRegex(doc.lower(), r"https?://")
        self.assertNotRegex(doc.lower(), r"\bon[a-z]+\s*=")
        self.assertNotRegex(doc.lower(), r"@import\b")
        # Internal SVG fragment reference is allowed and offline.
        self.assertIn("url(#bar-fill-grad)", doc)

    def test_liquid_glass_theme_and_responsive_styles(self):
        rows = [("2026-07-01", {
            "total": 50_000, "calls": 5,
            "by_model": [("m-a", 50_000)],
            "by_source": [("claude", 50_000)],
        })]
        _, doc = self._render("week", rows, "2026-07-01", "This week", ["claude"], lang="en")
        for token in (
            "@media (prefers-color-scheme: dark)",
            "color-scheme:light",
            "color-scheme:dark",
            "inset 0 1px 0",
            "backdrop-filter:blur(",
            "font-variant-numeric:tabular-nums",
            "-apple-system,BlinkMacSystemFont",
            "@media (max-width:760px)",
            "@media (max-width:640px)",
            ".table-scroll",
            "overflow-x:auto",
            ".hm-cell.l1",
            ".hm-cell.l4",
            ".share-track",
        ):
            self.assertIn(token, doc)

    def test_xss_payloads_are_escaped_and_filename_sanitized(self):
        xss_script = "<script>alert(1)</script>"
        xss_attr = '" onmouseover="alert(2)'
        xss_single = "' onfocus='alert(3)"
        rows = [(
            f"2026-07-01{xss_script}",
            {
                "total": 100,
                "calls": 1,
                "by_model": [(f"{xss_script}{xss_attr}", 60), (xss_single, 40)],
                "by_source": [(f"src{xss_attr}", 100)],
            },
        )]
        fname, doc = self._render(
            "day/../../evil",
            rows,
            f"../../2026-07-01{xss_script}",
            f"Today{xss_attr}",
            [f"src{xss_attr}"],
            lang="en",
            discovery=f"Found {xss_script}{xss_single}",
        )
        self.assertNotIn("/", fname)
        self.assertNotIn("..", fname)
        self.assertNotIn("<script>", doc.lower())
        self.assertNotIn('onmouseover="alert(2)"', doc)
        self.assertNotIn("onfocus='alert(3)'", doc)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", doc)
        self.assertIn("&quot; onmouseover=&quot;alert(2)", doc)
        self.assertIn("&#x27; onfocus=&#x27;alert(3)", doc)

    def test_empty_zero_and_extreme_values_render_safely(self):
        # 1. Empty rows in both languages
        for lang, expected_empty in (("zh", "无数据"), ("en", "No data")):
            with self.subTest(case="empty", lang=lang):
                _, doc = self._render("day", [], "2026-07-01", "Today", [], lang=lang)
                self.assertIn(f"<html lang={lang}>", doc)
                self.assertIn(expected_empty, doc)
                self.assertNotIn("NaN", doc)
                self.assertNotIn("Infinity", doc)

        # 2. All-zero data
        zero_rows = [("2026-07-01", {
            "total": 0, "calls": 0,
            "by_model": [("zero-model", 0)],
            "by_source": [("claude", 0)],
        })]
        _, zero_doc = self._render("week", zero_rows, "2026-07-01", "This week", ["claude"], lang="en")
        self.assertIn('class="pie-empty"', zero_doc)
        self.assertIn('>0</text>', zero_doc)
        self.assertNotIn("NaN", zero_doc)
        self.assertNotIn("Infinity", zero_doc)

        # 3. Adversarial numeric values: NaN, Inf, -Inf, negative, huge ints, non-numeric
        huge = 10 ** 400
        weird_rows = [
            ("2026-07-01", {
                "total": float("nan"), "calls": -5,
                "by_model": [("nan-m", float("nan")), ("inf-m", float("inf")), ("neg-m", -99)],
                "by_source": [("bad-s", "oops"), ("none-s", None), ("bool-s", True)],
            }),
            ("2026-07-02", {
                "total": huge, "calls": huge,
                "by_model": [("huge-a", huge), ("huge-b", huge)],
                "by_source": [("claude", huge)],
            }),
            ("2026-07-03", {
                "total": float("-inf"), "calls": float("inf"),
                "by_model": [],
                "by_source": [],
            }),
        ]
        _, weird_doc = self._render("month", weird_rows, "2026-07-02", "This month", ["claude"], lang="en")
        for svg in re.findall(r"<svg\b[^>]*>.*?</svg>", weird_doc, flags=re.S):
            self.assertNotRegex(svg, r"(?i)\b(nan|inf|infinity)\b")
            self.assertRegex(svg, r'viewBox="\d+ \d+ \d+ \d+"')

        # 4. Direct SVG helper guards against invalid dimensions
        bar_svg = report_html._svg_bar_chart(
            [("2026-07-01", float("nan")), ("2026-07-02", float("inf"))],
            "day", width=float("nan"), height=-10,
        )
        self.assertNotRegex(bar_svg, r"(?i)\b(nan|inf|infinity)\b")
        pie_svg = report_html._svg_pie(
            [("a", float("nan")), ("b", -3), ("c", float("inf"))],
            size=float("inf"),
        )
        self.assertNotRegex(pie_svg, r"(?i)\b(nan|inf|infinity)\b")

    def test_rotated_bar_labels_fit_inside_svg_viewbox(self):
        cases = (
            (
                "month",
                [(f"2025-{m:02d}-01", m * 1000) for m in range(7, 13)]
                + [(f"2026-{m:02d}-01", m * 1200) for m in range(1, 7)],
                -45,
                7,
            ),
            (
                "week",
                [(f"2025-11-{d:02d}", d * 100) for d in (3, 10, 17, 24)]
                + [(f"2025-12-{d:02d}", d * 120) for d in (1, 8, 15, 22, 29)]
                + [(f"2026-01-{d:02d}", d * 140) for d in (5, 12, 19, 26)]
                + [(f"2026-02-{d:02d}", d * 160) for d in (2, 9, 16, 23)]
                + [("2026-03-02", 5000)],
                -45,
                10,
            ),
            (
                "day",
                [(f"2026-06-{d:02d}", d * 50) for d in range(1, 31)]
                + [("2026-07-01", 2000), ("2026-07-02", 2100)],
                -90,
                5,
            ),
        )
        for mode, rows, expected_ang, expected_len in cases:
            with self.subTest(mode=mode, n=len(rows)):
                svg = report_html._svg_bar_chart(rows, mode, width=820, height=300)
                vb_match = re.search(r'viewBox="0 0 (\d+) (\d+)"', svg)
                self.assertIsNotNone(vb_match)
                svg_h = int(vb_match.group(2))
                axis_match = re.search(r'<line class="axis"[^>]*y1="([0-9.]+)"', svg)
                self.assertIsNotNone(axis_match)
                axis_y = float(axis_match.group(1))
                # Plot area height stays uncompressed (pad_t=18 + plot_h=240 = 258).
                self.assertAlmostEqual(258.0, axis_y, places=1)
                labels = re.findall(
                    r'<text x="([0-9.]+)" y="([0-9.]+)" text-anchor="[^"]+" '
                    r'class="xlabel" transform="rotate\((-?\d+) [^"]+\)">([^<]+)</text>',
                    svg,
                )
                self.assertEqual(len(rows), len(labels))
                for _lx, ly_s, ang_s, text in labels:
                    ly = float(ly_s)
                    self.assertEqual(expected_ang, int(ang_s))
                    self.assertEqual(expected_len, len(text))
                    if expected_ang == -45:
                        self.assertAlmostEqual(axis_y + 12.0, ly, places=1)
                        projected_drop = len(text) * 7.2 * 0.71
                        self.assertGreaterEqual(svg_h - ly, projected_drop + 12.0)
                    else:
                        self.assertAlmostEqual(svg_h - 10.0, ly, places=1)
                        self.assertGreaterEqual(ly - axis_y, len(text) * 6.5)

    def test_cache_read_kpi_honest_and_bounded(self):
        # Valid cache_read in both EN and ZH renders the 4th KPI card with % and count.
        valid_rows = [("2026-12-18", {
            "total": 2_000_000,
            "calls": 18,
            "cache_read": 1_368_000,
            "by_model": [("claude-sonnet-4-5", 2_000_000)],
            "by_source": [("claude", 2_000_000)],
        })]
        for lang, label, sub in (
            ("en", "Cache read", "1,368,000 tokens"),
            ("zh", "缓存读取", "1,368,000 token"),
        ):
            with self.subTest(case="valid", lang=lang):
                _, doc = self._render("day", valid_rows, "2026-12-18", "Focus", ["claude"], lang=lang)
                self.assertIn('class="kpis kpis-4"', doc)
                self.assertIn('class="kpi kpi-cache"', doc)
                self.assertIn(label, doc)
                self.assertIn("68.4%", doc)
                self.assertIn(sub, doc)

        # Boundary: cache_read == total is valid (100.0%).
        eq_rows = [("2026-12-18", {
            "total": 1000, "calls": 2, "cache_read": 1000,
            "by_model": [("m", 1000)], "by_source": [("claude", 1000)],
        })]
        _, eq_doc = self._render("day", eq_rows, "2026-12-18", "Focus", ["claude"], lang="en")
        self.assertIn('class="kpi kpi-cache"', eq_doc)
        self.assertIn("100.0%", eq_doc)

        # Huge int boundary: accurate ratio without OverflowError/NaN/Infinity.
        huge = 10 ** 400
        huge_rows = [("2026-12-18", {
            "total": huge, "calls": 1, "cache_read": huge,
            "by_model": [("m", huge)], "by_source": [("claude", huge)],
        })]
        _, huge_doc = self._render("day", huge_rows, "2026-12-18", "Focus", ["claude"], lang="en")
        self.assertIn('class="kpi kpi-cache"', huge_doc)
        self.assertIn("100.0%", huge_doc)
        self.assertNotIn("NaN", huge_doc)
        self.assertNotIn("Infinity", huge_doc)

        # Invalid/out-of-range/missing/zero cases must hide the card (no fake 0%).
        invalid_summaries = [
            ("missing", {"total": 1000, "calls": 1, "by_model": [], "by_source": []}),
            ("zero", {"total": 1000, "calls": 1, "cache_read": 0, "by_model": [], "by_source": []}),
            ("over", {"total": 1000, "calls": 1, "cache_read": 1001, "by_model": [], "by_source": []}),
            ("negative", {"total": 1000, "calls": 1, "cache_read": -50, "by_model": [], "by_source": []}),
            ("bool_true", {"total": 1000, "calls": 1, "cache_read": True, "by_model": [], "by_source": []}),
            ("bool_false", {"total": 1000, "calls": 1, "cache_read": False, "by_model": [], "by_source": []}),
            ("bool_total", {"total": True, "calls": 1, "cache_read": 1, "by_model": [], "by_source": []}),
            ("nan", {"total": 1000, "calls": 1, "cache_read": float("nan"), "by_model": [], "by_source": []}),
            ("inf", {"total": 1000, "calls": 1, "cache_read": float("inf"), "by_model": [], "by_source": []}),
            ("ninf", {"total": 1000, "calls": 1, "cache_read": float("-inf"), "by_model": [], "by_source": []}),
            ("str", {"total": 1000, "calls": 1, "cache_read": "500", "by_model": [], "by_source": []}),
            ("nan_total", {"total": float("nan"), "calls": 1, "cache_read": 500, "by_model": [], "by_source": []}),
            ("neg_total", {"total": -100, "calls": 1, "cache_read": 50, "by_model": [], "by_source": []}),
        ]
        for name, summary in invalid_summaries:
            with self.subTest(case=name):
                _, doc = self._render(
                    "day", [("2026-12-18", summary)], "2026-12-18", "Focus", ["claude"], lang="en"
                )
                self.assertNotIn('class="kpi kpi-cache"', doc)
                self.assertNotIn('class="kpis kpis-4"', doc)
                self.assertIn('class="kpis"', doc)
                self.assertNotIn("Cache read", doc)
                self.assertNotIn("NaN", doc)
                self.assertNotIn("Infinity", doc)

    def test_peak_period_callout_and_xss_escaping(self):
        rows = [
            ("2026-12-16", {"total": 1_200_000, "calls": 5, "by_model": [], "by_source": []}),
            ("2026-12-17", {"total": 0, "calls": 0, "by_model": [], "by_source": []}),
            ("2026-12-18", {"total": 4_200_000, "calls": 12, "by_model": [], "by_source": []}),
        ]
        _, en_doc = self._render("day", rows, "2026-12-18", "Today", ["claude"], lang="en")
        self.assertIn('class="peak-pill"', en_doc)
        self.assertIn("Peak: 2026-12-18 · 4.2M", en_doc)
        self.assertIn('title="2026-12-18: 4,200,000"', en_doc)

        _, zh_doc = self._render("day", rows, "2026-12-18", "今日", ["claude"], lang="zh")
        self.assertIn('class="peak-pill"', zh_doc)
        self.assertIn("峰值：2026-12-18 · 420.0万", zh_doc)

        # Hidden for empty, single non-zero period, or one non-zero plus zeros.
        for label, sparse_rows in (
            ("empty", []),
            ("single", [("2026-12-18", {"total": 500, "calls": 1, "by_model": [], "by_source": []})]),
            ("one_nonzero", [
                ("2026-12-17", {"total": 0, "calls": 0, "by_model": [], "by_source": []}),
                ("2026-12-18", {"total": 500, "calls": 1, "by_model": [], "by_source": []}),
                ("2026-12-19", {"total": 0, "calls": 0, "by_model": [], "by_source": []}),
            ]),
        ):
            with self.subTest(case=label):
                _, doc = self._render("day", sparse_rows, "2026-12-18", "Today", ["claude"], lang="en")
                self.assertNotIn('<span class="peak-pill"', doc)

        # XSS payload in peak period name is escaped in both body text and title attribute.
        evil_period = '2026-12-18<script>alert(9)</script>" onmouseover="alert(8)'
        xss_rows = [
            ("2026-12-17", {"total": 100, "calls": 1, "by_model": [], "by_source": []}),
            (evil_period, {"total": 5_000, "calls": 2, "by_model": [], "by_source": []}),
        ]
        _, xss_doc = self._render("day", xss_rows, "2026-12-17", "Today", ["claude"], lang="en")
        self.assertIn('<span class="peak-pill"', xss_doc)
        self.assertNotIn("<script>alert(9)</script>", xss_doc)
        self.assertNotIn('onmouseover="alert(8)"', xss_doc)
        self.assertIn("&lt;script&gt;alert(9)&lt;/script&gt;&quot; onmouseover=&quot;alert(8)", xss_doc)

    @staticmethod
    def _row(period, total, models=()):
        return (period, {
            "total": total, "calls": 1,
            "by_model": list(models), "by_source": [],
        })

    def test_mom_delta_capsule_and_insight_strip(self):
        rows = [
            self._row("2026-12-16", 1_000_000, [("claude-opus-5.5", 600_000), ("gpt-5", 400_000)]),
            self._row("2026-12-17", 1_000_000, [("claude-opus-5.5", 700_000), ("gpt-5", 300_000)]),
            self._row("2026-12-18", 1_184_000, [
                ("claude-opus-5.5", 810_000), ("claude-opus-5.5", 0), ("gpt-5", 374_000),
            ]),
        ]
        _, en = self._render("day", rows, "2026-12-18", "Today", ["claude"], lang="en")
        self.assertIn('<span class="delta delta-up"', en)
        self.assertIn("↑ +18.4% vs prior", en)
        self.assertIn("Avg/day: 1.1M", en)
        self.assertIn("Top model: claude-opus-5.5 (68.4%)", en)
        self.assertIn("Avg/day: 1.1M · Top model: claude-opus-5.5 (68.4%)", en)
        self.assertEqual(1, en.count('class="insight"'))
        # capsule lives inside the total KPI card; the insight strip follows the KPI grid.
        kpis = en.split('<section class="kpis', 1)[1].split("</section>", 1)[0]
        self.assertIn('class="delta delta-up"', kpis.split('class="kpi"', 2)[1])
        self.assertLess(en.index("</section>", en.index('<section class="kpis')), en.index('class="insight"'))

        _, zh = self._render("day", rows, "2026-12-18", "今日", ["claude"], lang="zh")
        self.assertIn("较上期 +18.4%", zh)
        self.assertIn("日均：106.1万", zh)
        self.assertIn("主力模型：claude-opus-5.5（68.4%）", zh)

        down = rows[:2] + [self._row("2026-12-18", 879_000, rows[2][1]["by_model"])]
        _, d_doc = self._render("day", down, "2026-12-18", "Today", ["claude"], lang="en")
        self.assertIn("↓ -12.1% vs prior", d_doc)
        self.assertIn('class="delta delta-down"', d_doc)

        flat = rows[:2] + [self._row("2026-12-18", 1_000_000)]
        _, f_doc = self._render("day", flat, "2026-12-18", "Today", ["claude"], lang="en")
        self.assertIn("→ 0.0% vs prior", f_doc)
        self.assertIn('class="delta delta-flat"', f_doc)

        # Weekly / monthly average labels.
        _, w_doc = self._render("week", rows, "2026-12-18", "Week", ["claude"], lang="en")
        self.assertIn("Avg/week:", w_doc)
        _, m_doc = self._render("month", rows, "2026-12-18", "月", ["claude"], lang="zh")
        self.assertIn("月均：", m_doc)

    def test_mom_delta_silent_and_safe_edge_cases(self):
        def doc_for(rows, focus="2026-12-18"):
            return self._render("day", rows, focus, "Today", ["claude"], lang="en")[1]

        bad_priors = [
            True, False, None, "5", float("nan"), float("inf"), float("-inf"), -5, 0, 0.0,
        ]
        for bad in bad_priors:
            with self.subTest(prior=bad):
                doc = doc_for([self._row("2026-12-17", bad), self._row("2026-12-18", 500)])
                self.assertNotIn('<span class="delta', doc)
        for bad in (True, None, "5", float("nan"), float("inf"), -1):
            with self.subTest(current=bad):
                doc = doc_for([self._row("2026-12-17", 500), self._row("2026-12-18", bad)])
                self.assertNotIn('<span class="delta', doc)
        # Single period, first period focus and empty rows are silent.
        self.assertNotIn('<span class="delta', doc_for([self._row("2026-12-18", 500)]))
        self.assertNotIn(
            '<span class="delta',
            doc_for([self._row("2026-12-17", 500), self._row("2026-12-18", 900)], focus="2026-12-17"),
        )
        self.assertNotIn('<span class="delta', doc_for([]))
        self.assertNotIn('class="insight"', doc_for([]))

        # Current zero vs positive prior is a legitimate -100.0%.
        zero_doc = doc_for([self._row("2026-12-17", 500), self._row("2026-12-18", 0)])
        self.assertIn("↓ -100.0% vs prior", zero_doc)

        # Huge integers use exact big-int math (no float overflow) and cap absurd growth.
        huge = 10 ** 400
        big_doc = doc_for([self._row("2026-12-17", huge), self._row("2026-12-18", huge + huge // 4)])
        self.assertIn("↑ +25.0% vs prior", big_doc)
        cap_doc = doc_for([self._row("2026-12-17", 1), self._row("2026-12-18", huge)])
        self.assertIn("↑ &gt;+9999.9% vs prior", cap_doc)
        float_doc = doc_for([self._row("2026-12-17", 1e308), self._row("2026-12-18", 1.5e308)])
        self.assertIn("+50.0% vs prior", float_doc)

        # Direct helper contracts.
        self.assertIsNone(report_html._delta_info(5, 0))
        self.assertEqual(("up", "+0.1%"), report_html._delta_info(10_005, 10_000))
        self.assertEqual(("flat", "0.0%"), report_html._delta_info(100_001, 100_000))
        self.assertEqual(("down", "-33.3%"), report_html._delta_info(2, 3))

    def test_insight_strip_visibility_and_model_safety(self):
        # Avg only (>=2 active periods, no models), shown once; no top-model piece.
        avg_only = self._render(
            "day", [self._row("2026-12-17", 100), self._row("2026-12-18", 300)],
            "2026-12-18", "Today", ["claude"], lang="en",
        )[1]
        self.assertIn("Avg/day: 200", avg_only)
        self.assertNotIn("Top model", avg_only)

        # Top model only: single period but two non-zero models.
        top_only = self._render(
            "day", [self._row("2026-12-18", 400, [("a", 300), ("b", 100)])],
            "2026-12-18", "Today", ["claude"], lang="en",
        )[1]
        self.assertIn("Top model: a (75.0%)", top_only)
        self.assertNotIn("Avg/day", top_only)

        # One active period + one non-zero model: no strip at all.
        for rows in (
            [self._row("2026-12-18", 400, [("a", 400), ("b", 0)])],
            [self._row("2026-12-17", 0), self._row("2026-12-18", 400, [("a", 400)])],
            [],
        ):
            doc = self._render("day", rows, "2026-12-18", "Today", ["claude"], lang="en")[1]
            self.assertNotIn('class="insight"', doc)

        # Names aggregate fully before ranking; invalid model values are ignored.
        agg = self._render(
            "day",
            [self._row("2026-12-18", 0, [
                ("m1", 30), ("m2", 50), ("m1", 30), ("bad", float("nan")),
                ("neg", -9), ("flag", True),
            ])],
            "2026-12-18", "Today", ["claude"], lang="en",
        )[1]
        self.assertIn("Top model: m1 (54.5%)", agg)

        # XSS escape + 40-char truncation (after aggregation, before escaping).
        evil = '<script>alert(1)</script>"onmouseover="x' + "Z" * 80
        doc = self._render(
            "day", [self._row("2026-12-18", 0, [(evil, 900), ("ok", 100)])],
            "2026-12-18", "Today", ["claude"], lang="en",
        )[1]
        strip = doc.split('class="insight"', 1)[1].split("</section>", 1)[0]
        self.assertNotIn("<script>", strip)
        self.assertNotIn('"onmouseover="', strip)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", strip)
        self.assertIn("…", strip)
        self.assertNotIn("Z" * 10, strip)
        item = re.search(r'<span class="ins-item">Top model: (.*?) \(90\.0%\)</span>', strip)
        self.assertIsNotNone(item)
        import html as _html
        self.assertLessEqual(len(_html.unescape(item.group(1))), 40)

        # Newlines / control chars in names cannot break layout or attributes.
        ctrl = self._render(
            "day", [self._row("2026-12-18", 0, [("a\nb\x00c", 60), ("d", 40)])],
            "2026-12-18", "Today", ["claude"], lang="en",
        )[1]
        self.assertIn("Top model: a b c (60.0%)", ctrl)

    def test_mom_and_insight_css_security_and_print(self):
        rows = [
            self._row("2026-12-17", 1_000, [("a", 600), ("b", 400)]),
            self._row("2026-12-18", 1_500, [("a", 900), ("b", 600)]),
        ]
        for lang in ("en", "zh"):
            _, doc = self._render("day", rows, "2026-12-18", "Today", ["claude"], lang=lang)
            self.assertIn(f"content=\"{report_html._CSP}\"", doc)
            self.assertNotIn("<script", doc.lower())
            self.assertIsNone(re.search(r"\son[a-z]+\s*=", doc))
            self.assertNotIn("http://", doc)
            self.assertNotIn("https://", doc)
            self.assertNotIn("xmlns", doc)
            self.assertIn("flex-wrap:wrap", doc.split("}.insight{", 1)[1].split("}", 1)[0])
            self.assertIn("overflow-wrap:anywhere", doc.split(".ins-item{", 1)[1].split("}", 1)[0])
            self.assertIn(".insight", doc.split("@supports", 1)[1].split("}", 1)[0])
            print_block = doc.split("@media print{", 1)[1].split("</style>", 1)[0]
            self.assertIn(".card,.kpi,.insight{", print_block)
            self.assertIn("--delta-up-bg:#f0f5fc", print_block)
            self.assertIn("backdrop-filter:none", print_block)
            mobile = doc.split("@media (max-width:640px){", 1)[1].split("@media", 1)[0]
            self.assertIn(".insight{", mobile)
        # No-prior documents carry no capsule markup (CSS class definitions aside).
        _, quiet = self._render("day", rows[1:], "2026-12-18", "Today", ["claude"], lang="en")
        self.assertNotIn('<span class="delta', quiet)

    def test_print_pdf_styles_and_theme_reset(self):
        rows = [
            ("2026-12-17", {"total": 50_000, "calls": 5, "cache_read": 25_000, "by_model": [], "by_source": []}),
            ("2026-12-18", {"total": 80_000, "calls": 8, "cache_read": 40_000, "by_model": [], "by_source": []}),
        ]
        _, doc = self._render("day", rows, "2026-12-18", "Today", ["claude"], lang="en")
        self.assertIn("@page{margin:14mm}", doc)
        print_block = doc.split("@media print{", 1)[1].split("</style>", 1)[0]
        for token in (
            "color-scheme:light",
            "--bg:#fff",
            "--ink:#111827",
            "background:#fff",
            "backdrop-filter:none",
            "box-shadow:none",
            "break-inside:avoid",
            "page-break-inside:avoid",
            "display:table-header-group",
            ".table-scroll{overflow:visible",
            "min-width:0",
            "print-color-adjust:exact",
            ".kpis.kpis-4",
        ):
            self.assertIn(token, print_block)

    def test_write_report_signature_compatible(self):
        sig = inspect.signature(report_html.write_report)
        self.assertEqual(
            ["mode", "rows", "focus_date", "focus_label", "all_sources", "lang", "discovery"],
            list(sig.parameters.keys()),
        )
        self.assertEqual("zh", sig.parameters["lang"].default)
        self.assertIsNone(sig.parameters["discovery"].default)

    def test_pure_css_theme_toggle_structure_and_fallback_selectors(self):
        rows = [
            ("2026-07-01", {
                "total": 125_000, "calls": 18, "cache_read": 30_000,
                "by_model": [("claude-sonnet-4-5", 90_000), ("gpt-5-codex", 35_000)],
                "by_source": [("claude", 90_000), ("codex", 35_000)],
            }),
            ("2026-07-02", {
                "total": 375_000, "calls": 42, "cache_read": 150_000,
                "by_model": [("claude-sonnet-4-5", 225_000), ("gpt-5-codex", 150_000)],
                "by_source": [("claude", 225_000), ("codex", 150_000)],
            }),
        ]
        for lang, expected_footer in (
            ("zh", "亮/暗可切换"),
            ("en", "Light/dark toggleable"),
        ):
            with self.subTest(lang=lang):
                t = report_html.TEXT[lang]
                _, doc = self._render(
                    "week", rows, "2026-07-02", "Focus", ["claude", "codex"], lang=lang,
                )
                chk_pos = doc.find('id="tokens-theme-toggle"')
                wrap_pos = doc.find('<main class="wrap">')
                pill_pos = doc.find('for="tokens-theme-toggle"')
                self.assertGreater(chk_pos, 0)
                self.assertLess(chk_pos, wrap_pos)
                self.assertGreater(pill_pos, wrap_pos)
                self.assertIn(f'aria-label="{t["theme_toggle_aria"]}"', doc)
                self.assertIn(f'>{t["theme_to_dark"]}<', doc)
                self.assertIn(f'>{t["theme_to_light"]}<', doc)
                self.assertIn('class="page-bg"', doc)
                self.assertIn(expected_footer, doc)
                self.assertNotIn("xmlns=", doc.lower())
                for rule in (
                    ":root:has(#tokens-theme-toggle:checked)",
                    ".theme-toggle-input:checked ~ .wrap",
                    ".theme-toggle-input:checked ~ .page-bg",
                    ".theme-toggle-input:focus-visible ~ .wrap .theme-pill",
                    "@media (prefers-color-scheme: dark)",
                    "@media (prefers-reduced-motion:reduce)",
                    "@media print",
                    ".theme-toggle-input,.theme-pill,.page-bg{display:none!important}",
                    ".bar:hover",
                    ".slice:hover",
                    ".chart:has(.bar:hover) .bar:not(:hover)",
                    ".pie:has(.slice:hover) .slice:not(:hover)",
                ):
                    self.assertIn(rule, doc)

    def test_svg_titles_and_xss_escaping_with_share_pct(self):
        bar_svg = report_html._svg_bar_chart(
            [("2026-07-01", 250), ("2026-07-02", 750)], "day",
        )
        self.assertEqual(
            ["2026-07-01: 250 (25.0%)", "2026-07-02: 750 (75.0%)"],
            re.findall(r'<rect class="bar"[^>]*><title>([^<]+)</title></rect>', bar_svg),
        )
        zero_svg = report_html._svg_bar_chart([("2026-07-01", 0)], "day")
        self.assertEqual(
            ["2026-07-01: 0 (0.0%)"],
            re.findall(r'<rect class="bar"[^>]*><title>([^<]+)</title></rect>', zero_svg),
        )
        mixed_svg = report_html._svg_bar_chart(
            [("a", 10 ** 400), ("b", 1.5), ("c", float("nan"))], "day",
        )
        self.assertNotRegex(mixed_svg, r"(?i)\b(nan|inf|infinity)\b")
        self.assertEqual(3, len(re.findall(r"<title>", mixed_svg)))

        one_pie = report_html._svg_pie([("solo-model", 1_234)])
        self.assertEqual(
            ["solo-model: 1,234 (100.0%)"],
            re.findall(r'<circle class="slice"[^>]*><title>([^<]+)</title></circle>', one_pie),
        )
        multi_pie = report_html._svg_pie([("alpha", 1_000), ("beta", 3_000)])
        self.assertEqual(
            ["alpha: 1,000 (25.0%)", "beta: 3,000 (75.0%)"],
            re.findall(r'<path class="slice"[^>]*><title>([^<]+)</title></path>', multi_pie),
        )

        payload = '<script>alert(1)</script>" onmouseover="x()'
        for svg in (
            report_html._svg_bar_chart([(payload, 42)], "day"),
            report_html._svg_pie([(payload, 42)]),
        ):
            self.assertNotIn("<script>", svg.lower())
            self.assertNotIn('onmouseover="x()"', svg)
            self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;&quot; onmouseover=&quot;x()", svg)

    def test_legend_share_bars_clamped_and_safe_sum(self):
        html_out = report_html._legend_html(
            [
                ("over", 500),
                ("normal", 50),
                ("neg", -10),
                ("nan", float("nan")),
                ("inf", float("inf")),
            ],
            100,
            lambda s: s,
            "No data",
        )
        widths = [
            float(w)
            for w in re.findall(r'class="share-fill" style="width:([0-9.]+)%;background-color:', html_out)
        ]
        self.assertEqual([100.0, 50.0, 0.0, 0.0, 0.0], widths)
        for w in widths:
            self.assertGreaterEqual(w, 0.0)
            self.assertLessEqual(w, 100.0)

        zero_out = report_html._legend_html([("m", 10)], 0, lambda s: s, "No data")
        self.assertIn("width:0.0%;background-color:", zero_out)
        self.assertEqual(
            '<p class="hint">No data</p>',
            report_html._legend_html([], 0, lambda s: s, "No data"),
        )

        # Mixed huge int and float in write_report does not overflow.
        _, huge_doc = self._render(
            "week",
            [("2026-07-02", {
                "total": 10 ** 400, "calls": 1,
                "by_model": [("huge", 10 ** 400), ("tiny", 1.5)],
                "by_source": [("claude", 10 ** 400), ("codex", 2.5)],
            })],
            "2026-07-02",
            "This week",
            ["claude", "codex"],
            lang="en",
        )
        self.assertNotRegex(huge_doc, r"(?i)\b(nan|inf|infinity)\b")

    def test_legend_fold_details_zero_js_and_print(self):
        # <= 8 items stay flat with no <details> wrapper.
        eight = [(f"m-{i}", 100 - i) for i in range(8)]
        flat_out = report_html._legend_html(eight, 800, lambda s: s, "No data", more_label="Show {n} more")
        self.assertNotIn("<details", flat_out)
        self.assertEqual(8, flat_out.count("<li>"))

        # > 8 items show Top 8 and fold the rest into <details class="legend-more">.
        ten = [(f"m-{i}", 100 - i) for i in range(10)]
        folded = report_html._legend_html(ten, 1000, lambda s: s, "No data", more_label="Show {n} more")
        head, tail = folded.split('<details class="legend-more">', 1)
        self.assertEqual(8, head.count("<li>"))
        self.assertIn("<summary>Show 2 more</summary>", tail)
        self.assertEqual(2, tail.count("<li>"))
        # Color cycling continues from index 8 and 9.
        self.assertIn(f"background:{report_html.SERIES[8 % len(report_html.SERIES)]}", tail)
        self.assertIn(f"background:{report_html.SERIES[9 % len(report_html.SERIES)]}", tail)

        # Full write_report with 12 models and 10 sources in both languages.
        rows = [
            ("2026-12-18", {
                "total": 1_000,
                "calls": 1,
                "by_model": [(f"model-{i}", (13 - i) * 10) for i in range(1, 13)],
                "by_source": [(f"source-{i}", (11 - i) * 10) for i in range(1, 11)],
            }),
        ]
        for lang, model_sum, src_sum in (
            ("en", "Show 4 more", "Show 2 more"),
            ("zh", "展开其余 4 项", "展开其余 2 项"),
        ):
            with self.subTest(lang=lang):
                _, doc = self._render(
                    "day", rows, "2026-12-18", "Today",
                    [f"source-{i}" for i in range(1, 11)], lang=lang,
                )
                self.assertIn(f"<summary>{model_sum}</summary>", doc)
                self.assertIn(f"<summary>{src_sum}</summary>", doc)
                for idx in range(9, 13):
                    self.assertIn(f"model-{idx}", doc)
                for idx in range(9, 11):
                    self.assertIn(f"source-{idx}", doc)
                self.assertIn(f'content="{report_html._CSP}"', doc)
                self.assertNotIn("<script", doc.lower())
                self.assertIsNone(re.search(r"\son[a-z]+\s*=", doc))
                self.assertNotIn("http://", doc)
                self.assertNotIn("https://", doc)
                self.assertNotIn("xmlns", doc)
                print_block = doc.split("@media print{", 1)[1].split("</style>", 1)[0]
                self.assertIn("@supports selector(::details-content)", print_block)
                self.assertIn(".legend-more::details-content{content-visibility:visible!important;display:block!important}", print_block)
                self.assertIn(".legend-more summary{display:none}", print_block)

        # XSS escaping in folded label and summary template.
        evil = '<img src=x onerror="alert(1)">'
        escaped = report_html._legend_html(
            [(f"m-{i}", 10) for i in range(8)] + [(evil, 5)],
            85, lambda s: s, "No data", more_label="<script>{n}</script>",
        )
        self.assertNotIn("<script>", escaped.lower())
        self.assertNotIn('onerror="alert(1)"', escaped)
        self.assertIn("&lt;script&gt;1&lt;/script&gt;", escaped)
        self.assertIn("&lt;img src=x onerror=&quot;alert(1)&quot;&gt;", escaped)

    def test_table_fold_details_zero_js_print_and_size_budget(self):
        # Empty and <= 14 rows stay flat with no <details class="table-more">.
        thead = '<thead><tr><th>Period</th><th class="num">Total</th></tr></thead>'
        empty_html, empty_folded = report_html._details_table_html([], thead, "No data", 2)
        self.assertFalse(empty_folded)
        self.assertNotIn("table-more", empty_html)
        self.assertIn("No data", empty_html)

        fourteen_rows = [
            (f"2026-06-{d:02d}", {
                "total": 100_000 + d * 1_000,
                "calls": 10 + d,
                "cache_read": 30_000 + d * 500,
                "by_model": [("claude-sonnet-4-5", 60_000 + d * 600), ("gpt-5-codex", 40_000 + d * 400)],
                "by_source": [("claude", 60_000 + d * 600), ("codex", 40_000 + d * 400)],
            })
            for d in range(1, 15)
        ]
        _, flat_doc = self._render(
            "day", fourteen_rows, "2026-06-14", "Today", ["claude", "codex"], lang="en",
        )
        self.assertNotIn('<details class="table-more">', flat_doc)
        self.assertNotIn('class="card details-long"', flat_doc)
        self.assertEqual(14, len(re.findall(r"<tr(?:\s+class=\"now\")?><td>\d{2}-\d{2}", flat_doc)))

        # > 14 rows (25) keep recent 14 visible and fold earlier 11 into <details class="table-more">.
        rows_25 = [
            (f"2026-06-{d:02d}", {
                "total": 100_000 + d * 2_000,
                "calls": 10 + d,
                "cache_read": 40_000 + d * 800,
                "by_model": [("claude-sonnet-4-5", 60_000 + d * 1_200), ("gpt-5-codex", 40_000 + d * 800)],
                "by_source": [("claude", 60_000 + d * 1_200), ("codex", 40_000 + d * 800)],
            })
            for d in range(1, 26)
        ]
        for lang, expected_summary in (
            ("en", "Show 11 earlier periods"),
            ("zh", "展开更早的 11 期"),
        ):
            with self.subTest(rows=25, lang=lang):
                _, doc = self._render(
                    "day", rows_25, "2026-06-25", "Today" if lang == "en" else "今天",
                    ["claude", "codex"], lang=lang,
                )
                self.assertIn('class="card details-long"', doc)
                main_part, folded_part = doc.split('<details class="table-more">', 1)
                folded_body = folded_part.split("</details>", 1)[0]
                self.assertIn(f"<summary>{expected_summary}</summary>", folded_body)
                # Recent 14 rows (06-12 .. 06-25) stay directly visible; earlier 11 (06-01 .. 06-11) fold.
                main_rows = re.findall(r"<tr(?:\s+class=\"now\")?><td>(\d{2}-\d{2})", main_part)
                folded_rows = re.findall(r"<tr(?:\s+class=\"now\")?><td>(\d{2}-\d{2})", folded_body)
                self.assertEqual([f"06-{d:02d}" for d in range(12, 26)], main_rows)
                self.assertEqual([f"06-{d:02d}" for d in range(1, 12)], folded_rows)
                self.assertEqual(25, len(main_rows) + len(folded_rows))
                self.assertIn('<tr class="now"><td>06-25 ◀</td>', main_part)
                # Zero duplicate id attributes.
                ids = re.findall(r'\bid="([^"]+)"', doc)
                self.assertEqual(len(ids), len(set(ids)), f"Duplicate HTML ids found: {ids}")
                # Strict zero JS / inline handlers / external URLs.
                self.assertNotIn("<script", doc.lower())
                self.assertIsNone(re.search(r"\bon[a-z]+\s*=", doc.lower()))
                self.assertIsNone(re.search(r"https?://", doc.lower()))
                self.assertNotIn("xmlns", doc.lower())
                # Print CSS polish (compatible with compact CSS without spaces).
                self.assertRegex(doc, r"@page\s*\{\s*margin:\s*14mm\s*\}")
                print_block = doc.split("@media print{", 1)[1].split("</style>", 1)[0]
                self.assertRegex(print_block, r"break-inside:\s*avoid")
                self.assertRegex(print_block, r"backdrop-filter:\s*none")
                self.assertRegex(print_block, r"display:\s*table-header-group")
                self.assertIn(".theme-toggle-input,.theme-pill,.page-bg{display:none!important}", print_block)
                self.assertIn(".chart,.pie{break-inside:avoid;page-break-inside:avoid}", print_block)
                self.assertIn(".card.details-long{break-inside:auto;page-break-inside:auto}", print_block)
                self.assertIn(".table-more summary", print_block)
                self.assertIn(".table-more::details-content{content-visibility:visible!important;display:block!important}", print_block)
                self.assertIn(".table-more summary{display:none}", print_block)
                self.assertIn(".table-more summary", doc.split("@supports", 1)[1].split("}", 1)[0])

        # XSS escaping on folded summary label template.
        xss_rows = [f"<tr><td>d-{i}</td><td class=\"num\">{i}</td></tr>" for i in range(16)]
        xss_html, xss_folded = report_html._details_table_html(
            xss_rows, thead, "No data", 2, more_label='<script>{n}</script>" onmouseover="x',
        )
        self.assertTrue(xss_folded)
        self.assertNotIn("<script>", xss_html.lower())
        self.assertNotIn('onmouseover="x', xss_html.lower())
        self.assertIn("&lt;script&gt;2&lt;/script&gt;&quot; onmouseover=&quot;x", xss_html)

        # 30-day typical synthetic report size budget guardrail (< 40,000 UTF-8 bytes).
        rows_30 = [
            (f"2026-06-{d:02d}", {
                "total": 100_000 + d * 5_000,
                "calls": 10 + d,
                "cache_read": 40_000 + d * 1_000,
                "by_model": [("claude-sonnet-4-5", 60_000 + d * 3_000), ("gpt-5-codex", 40_000 + d * 2_000)],
                "by_source": [("claude", 60_000 + d * 3_000), ("codex", 40_000 + d * 2_000)],
            })
            for d in range(1, 31)
        ]
        for lang in ("en", "zh"):
            with self.subTest(budget="30d", lang=lang):
                _, doc_30 = self._render(
                    "day", rows_30, "2026-06-30", "Today" if lang == "en" else "今天",
                    ["claude", "codex"], lang=lang,
                )
                size_bytes = len(doc_30.encode("utf-8"))
                self.assertLess(size_bytes, 40_000, f"30-day {lang} report too large: {size_bytes} bytes")
                self.assertIn("<summary>" + ("Show 16 earlier periods" if lang == "en" else "展开更早的 16 期") + "</summary>", doc_30)

    def test_compact_css_and_html_preserve_semantics(self):
        raw_css = (
            "/* comment to strip */\n"
            ":root { --bg: #fff; --ink: #000; --custom-long-token: 1px; }\n"
            ".a { content: \"/* keep */ a   b;\"; color: var(--custom-long-token); }\n"
            "@media (prefers-color-scheme: dark) { :root { --bg: #000; } }\n"
            ".x:checked ~ .y { background: var(--bg); color: var(--ink); }\n"
        )
        compacted = report_html._compact_css(raw_css)
        self.assertNotIn("comment to strip", compacted)
        self.assertNotIn("\n", compacted)
        self.assertIn('content:"/* keep */ a   b;"', compacted)
        self.assertIn("@media (prefers-color-scheme: dark)", compacted)
        self.assertIn(".x:checked ~ .y", compacted)
        self.assertIn("--bg:#fff", compacted)
        self.assertIn("--ink:#000", compacted)
        self.assertNotIn("--custom-long-token", compacted)
        self.assertNotIn(";}", compacted)

        raw_html = (
            "<!doctype html>\n"
            "<html>\n"
            "  <!-- remove me -->\n"
            "  <head><title>Keep   Title  \n  Spaces</title><style>.a{color:#fff}</style></head>\n"
            "  <body>\n"
            '    <div title="a > < b   \n  c"><span>hi</span> <span>there</span></div>\n'
            "    <pre>line1\n  line2\n    <!-- keep inside pre --></pre>\n"
            "  </body>\n"
            "</html>\n"
        )
        out = report_html._compact_html(raw_html)
        self.assertNotIn("<!-- remove me -->", out)
        self.assertIn("<title>Keep   Title  \n  Spaces</title>", out)
        self.assertIn('title="a > < b   \n  c"', out)
        self.assertIn("<span>hi</span> <span>there</span>", out)
        self.assertIn("<pre>line1\n  line2\n    <!-- keep inside pre --></pre>", out)
        self.assertIn("</head><body>", out)
        self.assertIn("</div><pre>", out)

    def test_cache_progress_bar_clamped_and_print_safe(self):
        valid_rows = [("2026-12-18", {
            "total": 2_000_000,
            "calls": 18,
            "cache_read": 1_368_000,
            "by_model": [("claude-sonnet-4-5", 2_000_000)],
            "by_source": [("claude", 2_000_000)],
        })]
        _, en_doc = self._render("day", valid_rows, "2026-12-18", "Focus", ["claude"], lang="en")
        self.assertIn(
            '<div class="cache-track" aria-hidden="true">'
            '<span class="cache-fill" style="width:68.4%"></span></div>',
            en_doc,
        )
        cache_track_css = en_doc.split(".cache-track{", 1)[1].split("}", 1)[0]
        self.assertIn("height:4px", cache_track_css)
        self.assertIn("max-width:100%", cache_track_css)
        self.assertIn("overflow:hidden", cache_track_css)
        cache_fill_css = en_doc.split(".cache-fill{", 1)[1].split("}", 1)[0]
        self.assertIn("max-width:100%", cache_fill_css)
        print_block = en_doc.split("@media print{", 1)[1].split("</style>", 1)[0]
        self.assertIn(".cache-track,.cache-fill{box-shadow:none}", print_block)
        self.assertIn("#0b4ea2", print_block)
        self.assertIn(".cache-fill{transition:none!important}", print_block)

        # 100.0% boundary renders width:100.0%.
        full_rows = [("2026-12-18", {
            "total": 1000, "calls": 1, "cache_read": 1000,
            "by_model": [], "by_source": [],
        })]
        _, full_doc = self._render("day", full_rows, "2026-12-18", "Focus", ["claude"], lang="en")
        self.assertIn('<span class="cache-fill" style="width:100.0%"></span>', full_doc)

        # Missing cache_read omits .cache-track markup entirely.
        no_cache_rows = [("2026-12-18", {
            "total": 1000, "calls": 1, "by_model": [], "by_source": [],
        })]
        _, no_cache_doc = self._render("day", no_cache_rows, "2026-12-18", "Focus", ["claude"], lang="en")
        self.assertNotIn('<div class="cache-track"', no_cache_doc)

        # Direct helper clamping covers extreme/malformed ratios safely.
        self.assertEqual(0.0, report_html._clamp_pct(0))
        self.assertEqual(0.0, report_html._clamp_pct(0.0))
        self.assertEqual(0.0, report_html._clamp_pct(-0.5))
        self.assertEqual(0.0, report_html._clamp_pct(-10))
        self.assertEqual(100.0, report_html._clamp_pct(1))
        self.assertEqual(100.0, report_html._clamp_pct(1.0))
        self.assertEqual(100.0, report_html._clamp_pct(1.75))
        self.assertEqual(100.0, report_html._clamp_pct(10 ** 400))
        self.assertEqual(0.0, report_html._clamp_pct(float("nan")))
        self.assertEqual(0.0, report_html._clamp_pct(float("inf")))
        self.assertEqual(0.0, report_html._clamp_pct(float("-inf")))
        self.assertEqual(0.0, report_html._clamp_pct(True))
        self.assertEqual(0.0, report_html._clamp_pct(False))
        self.assertEqual(0.0, report_html._clamp_pct("50%;background:red"))
        self.assertEqual(0.0, report_html._clamp_pct(None))
        self.assertAlmostEqual(68.4, report_html._clamp_pct(0.684), places=6)

    def test_svg_bar_peak_highlight_and_bilingual_a11y_escaping(self):
        rows = [
            ("2026-12-16", {"total": 200, "calls": 2, "by_model": [("m1", 200)], "by_source": [("claude", 200)]}),
            ("2026-12-17", {"total": 900, "calls": 9, "by_model": [("m1", 900)], "by_source": [("claude", 900)]}),
            ("2026-12-18", {"total": 400, "calls": 4, "by_model": [("m1", 400)], "by_source": [("claude", 400)]}),
        ]
        for lang, peak_word, trend_aria, model_aria, src_aria in (
            ("en", "Peak", "Daily total token trend", "Model mix this period: 400 tokens", "Source mix this period: 400 tokens"),
            ("zh", "峰值", "每日总 token 趋势", "本期模型分布: 400 tokens", "本期来源分布: 400 tokens"),
        ):
            with self.subTest(lang=lang):
                _, doc = self._render("day", rows, "2026-12-18", "Focus", ["claude"], lang=lang)
                self.assertEqual(1, doc.count('class="bar bar-peak"'))
                self.assertIn('id="bar-peak-grad"', doc)
                self.assertRegex(
                    doc,
                    rf'<rect class="bar bar-peak"[^>]*><title>2026-12-17: 900 \(60\.0%\) · {peak_word}</title></rect>',
                )
                self.assertIn(f'role="img" aria-label="{trend_aria}"', doc)
                self.assertIn(f'role="img" aria-label="{model_aria}"', doc)
                self.assertIn(f'role="img" aria-label="{src_aria}"', doc)
                self.assertNotIn("<script", doc.lower())
                self.assertIsNone(re.search(r"\son[a-z]+\s*=", doc.lower()))
                self.assertIsNone(re.search(r"https?://", doc.lower()))

        # Peak is the focus bar (or tied with focus bar): no bar-peak highlight conflict.
        for label, bar_data, fkey in (
            ("single", [("2026-12-18", 500)], "2026-12-18"),
            ("all_zero", [("2026-12-17", 0), ("2026-12-18", 0)], "2026-12-18"),
            ("focus_is_peak", [("2026-12-17", 200), ("2026-12-18", 800)], "2026-12-18"),
            ("tied_with_focus", [("2026-12-17", 800), ("2026-12-18", 800)], "2026-12-18"),
        ):
            with self.subTest(case=label):
                svg = report_html._svg_bar_chart(bar_data, "day", focus_key=fkey, peak_label="Peak")
                self.assertNotIn("bar-peak", svg)
                self.assertNotIn("bar-peak-grad", svg)

        # Explicit non-last focus highlights the highest other bar.
        svg_mid = report_html._svg_bar_chart(
            [("2026-12-16", 100), ("2026-12-17", 500), ("2026-12-18", 900)],
            "day", focus_key="2026-12-17", peak_label="Peak",
        )
        self.assertEqual(1, svg_mid.count('class="bar bar-peak"'))
        self.assertIn("2026-12-18: 900 (60.0%) · Peak", svg_mid)

        # Adversarial payloads in aria_label and peak_label are strictly escaped.
        evil = '</svg><script>alert(1)</script>" onmouseover="x()'
        evil_bar = report_html._svg_bar_chart(
            [("a", 900), ("b", 100)], "day", peak_label=evil, aria_label=evil,
        )
        evil_pie = report_html._svg_pie([("m", 100)], aria_label=evil)
        evil_empty_pie = report_html._svg_pie([], aria_label=evil)
        for frag in (evil_bar, evil_pie, evil_empty_pie):
            self.assertNotIn("</svg><script>", frag.lower())
            self.assertNotIn('onmouseover="x()"', frag)
            self.assertIn("&lt;/svg&gt;&lt;script&gt;alert(1)&lt;/script&gt;&quot; onmouseover=&quot;x()", frag)

    @unittest.skipIf(sync_playwright is None, "Playwright not installed")
    def test_pure_css_theme_toggle_mobile_overflow_and_print_clean(self):
        rows = [
            ("2026-07-01", {
                "total": 125_000, "calls": 18, "cache_read": 30_000,
                "by_model": [("claude-sonnet-4-5", 90_000), ("gpt-5-codex", 35_000)],
                "by_source": [("claude", 90_000), ("codex", 35_000)],
            }),
            ("2026-07-02", {
                "total": 375_000, "calls": 42, "cache_read": 150_000,
                "by_model": [
                    ("claude-sonnet-4-5", 225_000),
                    ("gpt-5-codex", 112_500),
                    ("gemini-2.5-pro-ultra-long-model-name-variant", 37_500),
                ],
                "by_source": [("claude", 225_000), ("codex", 112_500), ("gemini", 37_500)],
            }),
        ]
        with tempfile.TemporaryDirectory() as tmp, sync_playwright() as p:
            try:
                browser = p.chromium.launch()
            except Exception as exc:  # pragma: no cover
                self.skipTest(f"Chromium unavailable: {exc}")
            try:
                for lang in ("en", "zh"):
                    with mock.patch.object(config, "OUT_DIR", tmp):
                        report_path = Path(
                            report_html.write_report(
                                "week", rows, "2026-07-02",
                                "This week" if lang == "en" else "本周",
                                ["claude", "codex", "gemini"], lang=lang,
                            )
                        )
                    url = report_path.as_uri()
                    for color_scheme in ("light", "dark"):
                        with self.subTest(lang=lang, os_scheme=color_scheme):
                            ctx = browser.new_context(
                                viewport={"width": 1280, "height": 900},
                                color_scheme=color_scheme,
                            )
                            page = ctx.new_page()
                            console_errors = []
                            page_errors = []
                            page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
                            page.on("pageerror", lambda e: page_errors.append(str(e)))
                            page.goto(url, wait_until="load")

                            def snapshot():
                                return page.evaluate(
                                    """() => {
                                        const csBody = getComputedStyle(document.body);
                                        const csCard = getComputedStyle(document.querySelector('.card'));
                                        const optDark = getComputedStyle(document.querySelector('.theme-opt-dark')).display;
                                        const optLight = getComputedStyle(document.querySelector('.theme-opt-light')).display;
                                        const pillDisp = getComputedStyle(document.querySelector('.theme-pill')).display;
                                        return {
                                            bg: csBody.backgroundColor,
                                            color: csBody.color,
                                            cardBlur: csCard.backdropFilter || csCard.webkitBackdropFilter,
                                            optDark,
                                            optLight,
                                            pillDisp,
                                            checked: document.getElementById('tokens-theme-toggle').checked,
                                            overflow: document.documentElement.scrollWidth > window.innerWidth,
                                        };
                                    }"""
                                )

                            initial = snapshot()
                            self.assertFalse(initial["checked"])
                            self.assertFalse(initial["overflow"])
                            self.assertNotEqual("none", initial["pillDisp"])
                            if color_scheme == "light":
                                self.assertEqual("rgb(237, 241, 247)", initial["bg"])
                                self.assertEqual("flex", initial["optDark"])
                                self.assertEqual("none", initial["optLight"])
                            else:
                                self.assertEqual("rgb(9, 11, 16)", initial["bg"])
                                self.assertEqual("none", initial["optDark"])
                                self.assertEqual("flex", initial["optLight"])

                            page.click(".theme-pill")
                            self.assertNotEqual(
                                "#edf1f7" if color_scheme == "light" else "#090b10",
                                page.evaluate("() => getComputedStyle(document.documentElement).getPropertyValue('--bg').trim()"),
                            )
                            page.wait_for_timeout(360)
                            toggled = snapshot()
                            self.assertTrue(toggled["checked"])
                            self.assertFalse(toggled["overflow"])
                            if color_scheme == "light":
                                self.assertEqual("rgb(9, 11, 16)", toggled["bg"])
                                self.assertEqual("flex", toggled["optLight"])
                                self.assertEqual("none", toggled["optDark"])
                            else:
                                self.assertEqual("rgb(237, 241, 247)", toggled["bg"])
                                self.assertEqual("flex", toggled["optDark"])
                                self.assertEqual("none", toggled["optLight"])

                            # 390px mobile viewport: zero horizontal overflow and bounded share bars
                            page.set_viewport_size({"width": 390, "height": 844})
                            mobile_checked = page.evaluate(
                                """() => ({
                                    scrollW: document.documentElement.scrollWidth,
                                    innerW: window.innerWidth,
                                    badBars: Array.from(document.querySelectorAll('.share-fill')).filter(el => {
                                        const tr = el.parentElement.getBoundingClientRect();
                                        const fr = el.getBoundingClientRect();
                                        return fr.right > tr.right + 0.5 || fr.width < -0.5;
                                    }).length,
                                })"""
                            )
                            self.assertLessEqual(mobile_checked["scrollW"], mobile_checked["innerW"])
                            self.assertEqual(0, mobile_checked["badBars"])

                            page.click(".theme-pill")
                            mobile_unchecked = page.evaluate(
                                "() => ({scrollW: document.documentElement.scrollWidth, innerW: window.innerWidth})"
                            )
                            self.assertLessEqual(mobile_unchecked["scrollW"], mobile_unchecked["innerW"])

                            # Print media while dark toggle is active
                            if not page.evaluate("() => document.getElementById('tokens-theme-toggle').checked"):
                                page.click(".theme-pill")
                            page.emulate_media(media="print")
                            printed = snapshot()
                            self.assertEqual("none", printed["pillDisp"])
                            self.assertEqual("rgb(255, 255, 255)", printed["bg"])
                            self.assertEqual("rgb(17, 24, 39)", printed["color"])
                            self.assertEqual("none", printed["cardBlur"])

                            # Reduced motion disables transitions
                            page.emulate_media(media="screen", reduced_motion="reduce")
                            dur = page.evaluate(
                                "() => getComputedStyle(document.querySelector('.theme-pill')).transitionDuration"
                            )
                            self.assertEqual("0s", dur)

                            self.assertEqual([], console_errors)
                            self.assertEqual([], page_errors)
                            ctx.close()
            finally:
                browser.close()


if __name__ == "__main__":
    unittest.main()
