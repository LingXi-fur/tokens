"""Tests for `tokens projects` local project spend & token leaderboard CLI."""
from __future__ import annotations

from tests import _hermetic  # noqa: F401  (must be first!)

from datetime import date
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest import mock

from tokens_cli import projects_cli

SRC = Path(__file__).resolve().parents[1] / "src"


def _rec(
    *,
    source="claude",
    ts="2026-12-20T10:00:00Z",
    day="2026-12-20",
    model="claude-sonnet-4.6",
    inp=100_000,
    out=20_000,
    cr=50_000,
    cw=0,
    total=None,
    session="sess-secret-12345678",
    cwd="/Users/secret/work/alpha-app",
):
    if total is None:
        total = inp + out + cr + cw
    r = {
        "source": source,
        "ts": ts,
        "date": day,
        "model": model,
        "input": inp,
        "output": out,
        "cache_read": cr,
        "cache_write": cw,
        "total": total,
        "session": session,
        "billing": {"v": 1, "uncertain": False, "parts": [inp, out, cr, cw, 0]},
    }
    if cwd is not None:
        r["cwd"] = cwd
    return r


class ProjectsCliTests(unittest.TestCase):
    def test_grouping_sorting_unassigned_and_unpriced_honesty(self):
        records = [
            _rec(cwd="/Users/secret/code/alpha", model="claude-sonnet-4.6", inp=500_000, out=50_000, cr=0),
            _rec(cwd="/Users/secret/code/beta", source="codex", model="gpt-5.3-codex", inp=200_000, out=10_000, cr=0, total=210_000),
            _rec(cwd="/Users/secret/code/beta", source="codex", model="gpt-5.3-codex", inp=100_000, out=5_000, cr=0, total=105_000),
            _rec(cwd="/Users/secret/code/gamma", source="qwen", model="unknown-preview-x", inp=900_000, out=100_000, cr=0, total=1_000_000),
            _rec(cwd=None, source="pi", model="claude-sonnet-4.6", inp=50_000, out=5_000, cr=0),
        ]
        res_cost = projects_cli.build_projects(
            records, period="week", sort_by="cost", today=date(2026, 12, 22), tz_name="UTC"
        )
        self.assertEqual(1, res_cost["schema"])
        self.assertEqual(4, res_cost["totals"]["projects_total"])
        names = [p["project"] for p in res_cost["projects"]]
        self.assertEqual("alpha", names[0])
        self.assertEqual("gamma", names[-1])  # unpriced sorts after priced when sorting by cost
        gamma = res_cost["projects"][-1]
        self.assertIsNone(gamma["cost_usd"])
        self.assertEqual(1_000_000, gamma["unpriced_tokens"])
        unassigned = [p for p in res_cost["projects"] if p["unassigned"]]
        self.assertEqual(1, len(unassigned))

        res_tok = projects_cli.build_projects(
            records, period="week", sort_by="tokens", today=date(2026, 12, 22), tz_name="UTC"
        )
        self.assertEqual("gamma", res_tok["projects"][0]["project"])

        res_calls = projects_cli.build_projects(
            records, period="week", sort_by="calls", today=date(2026, 12, 22), tz_name="UTC"
        )
        self.assertEqual("beta", res_calls["projects"][0]["project"])

    def test_unpriced_never_displays_fake_zero_dollar(self):
        records = [_rec(cwd="/tmp/mystery", model="no-such-model-99", inp=10_000, out=2_000, cr=0)]
        payload = projects_cli.build_projects(records, period="week", today=date(2026, 12, 22), tz_name="UTC")
        self.assertIsNone(payload["totals"]["cost_usd"])
        term_en = projects_cli.format_term(payload, lang="en")
        self.assertIn("unpriced", term_en)
        self.assertNotIn("$0.00", term_en)
        term_zh = projects_cli.format_term(payload, lang="zh")
        self.assertIn("待定价", term_zh)
        self.assertNotIn("$0.00", term_zh)

    def test_privacy_canary_control_chars_and_markdown_escape(self):
        records = [
            _rec(
                cwd="/Users/private-owner/secret-dir/repo|pipe`tick\x1b[31m",
                session="SECRET_SESSION_9999",
                model="claude-sonnet-4.6",
            )
        ]
        records[0]["content"] = "SECRET_PROMPT_BODY"
        payload = projects_cli.build_projects(records, period="week", today=date(2026, 12, 22), tz_name="UTC")
        blob = json.dumps(payload)
        self.assertNotIn("/Users/", blob)
        self.assertNotIn("private-owner", blob)
        self.assertNotIn("secret-dir", blob)
        self.assertNotIn("SECRET_SESSION_9999", blob)
        self.assertNotIn("SECRET_PROMPT_BODY", blob)
        self.assertNotIn("\x1b", blob)
        md = projects_cli.format_md(payload, lang="en")
        self.assertIn(r"repo\|pipe\`tick", md)

    def test_anonymize_hides_project_tool_and_model(self):
        records = [
            _rec(cwd="/work/super-secret-repo", source="qwen", model="claude-sonnet-4.6"),
            _rec(cwd=None, source="pi", model="gpt-5.3-codex"),
        ]
        payload = projects_cli.build_projects(
            records, period="week", sources=["qwen", "pi"], anonymize=True,
            today=date(2026, 12, 22), tz_name="UTC",
        )
        blob = json.dumps(payload)
        self.assertNotIn("super-secret-repo", blob)
        self.assertNotIn("claude-sonnet-4.6", blob)
        self.assertNotIn("gpt-5.3-codex", blob)
        self.assertNotIn("qwen", blob)
        self.assertEqual([], payload["sources_filter"])
        self.assertTrue(any(p["project"] == "project-1" for p in payload["projects"]))

    def test_dual_tz_bucketing_without_mutating_global_tz(self):
        orig_tz = os.environ.get("TZ")
        records = [_rec(ts="2026-12-20T22:30:00Z", day="2026-12-20", cwd="/work/tz-proj")]
        # In UTC: 2026-12-20 -> outside day window for today=2026-12-21
        utc_res = projects_cli.build_projects(
            records, period="day", today=date(2026, 12, 21), tz_name="UTC"
        )
        self.assertEqual(0, utc_res["totals"]["projects_total"])
        # In Asia/Shanghai (+8): 2026-12-21 06:30 -> inside day window for today=2026-12-21
        sh_res = projects_cli.build_projects(
            records, period="day", today=date(2026, 12, 21), tz_name="Asia/Shanghai"
        )
        self.assertEqual(1, sh_res["totals"]["projects_total"])
        self.assertEqual(orig_tz, os.environ.get("TZ"))

    def test_demo_offline_formats_and_never_reads_logs(self):
        with mock.patch("tokens_cli.readers.read_all", side_effect=AssertionError("must not read")):
            for fmt in ("term", "md", "json"):
                buf = io.StringIO()
                with mock.patch("sys.stdout", buf):
                    rc = projects_cli.run_cli(["projects", "--demo", "--format", fmt, "--lang", "en"])
                self.assertEqual(0, rc)
                out = buf.getvalue()
                if fmt == "json":
                    data = json.loads(out)
                    self.assertTrue(data["demo"])
                    self.assertEqual(1, data["schema"])
                    self.assertGreaterEqual(len(data["projects"]), 4)
                elif fmt == "md":
                    self.assertIn("| # | Project |", out)
                    self.assertIn("payments-api", out)
                else:
                    self.assertIn("[Demo]", out)
                    self.assertIn("payments-api", out)

    def test_validation_errors_exit_2_and_cp1252_fallback(self):
        bad_invocations = [
            ["projects", "--period", "century"],
            ["projects", "--sort", "vibes"],
            ["projects", "--limit", "0"],
            ["projects", "--limit", "101"],
            ["projects", "--limit", "1_0"],
            ["projects", "--limit", "+5"],
            ["projects", "--limit", "١٠"],
            ["projects", "--format", "xml"],
            ["projects", "--json", "--format", "md"],
            ["projects", "--timezone", ""],
            ["projects", "--timezone", "Mars/Olympus"],
            ["projects", "--source", "not-a-tool"],
            ["projects", "--since", "2026-12-25", "--until", "2026-12-20"],
            ["projects", "--unknown-flag"],
        ]
        for argv in bad_invocations:
            with self.subTest(argv=argv):
                err = io.StringIO()
                with mock.patch("sys.stderr", err):
                    rc = projects_cli.run_cli(argv)
                self.assertEqual(2, rc)
                lines = [ln for ln in err.getvalue().splitlines() if ln.strip()]
                self.assertEqual(1, len(lines))

        # cp1252 terminal fallback for --lang zh
        raw = io.BytesIO()
        stream = io.TextIOWrapper(raw, encoding="cp1252", errors="strict")
        with mock.patch("sys.stdout", stream):
            rc = projects_cli.run_cli(["projects", "--demo", "--lang", "zh"])
        stream.flush()
        self.assertEqual(0, rc)
        self.assertGreater(len(raw.getvalue()), 20)

    def test_subprocess_cli_dispatch_windows_safe(self):
        env = os.environ.copy()
        env["PYTHONPATH"] = str(SRC)
        env["TZ"] = "UTC"
        code = (
            "import sys\n"
            "from tokens_cli import cli\n"
            "sys.argv = ['tokens', 'projects', '--demo', '--json']\n"
            "rc = cli.main()\n"
            "raise SystemExit(0 if rc is None else rc)\n"
        )
        proc = subprocess.run(
            [sys.executable, "-c", code],
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
        )
        self.assertEqual(0, proc.returncode, (proc.stderr or "") + (proc.stdout or ""))
        data = json.loads(proc.stdout)
        self.assertEqual(1, data["schema"])
        self.assertTrue(data["demo"])

    def test_long_override_model_id_is_priced_accurately(self):
        from tokens_cli import pricing_overrides
        long_model = "vendor-custom/" + ("x" * 106)  # 120 chars (> 96 display cap, <= 160 max)
        pricing_overrides.set_override(long_model, input_rate=10.0, output_rate=20.0)
        self.addCleanup(pricing_overrides.clear_overrides)
        records = [
            _rec(
                cwd="/work/long-model-proj",
                model=long_model,
                inp=1_000_000,
                out=1_000_000,
                cr=0,
            )
        ]
        payload = projects_cli.build_projects(
            records, period="week", today=date(2026, 12, 22), tz_name="UTC"
        )
        self.assertEqual(1, payload["totals"]["projects_total"])
        self.assertEqual(30.0, payload["projects"][0]["cost_usd"])
        self.assertEqual(30.0, payload["totals"]["cost_usd"])

    def test_demo_all_nine_sources_and_ccr_unassigned_contract(self):
        from zoneinfo import ZoneInfo
        from tokens_cli import sources as source_registry

        anchor = date(2026, 12, 23)
        tz_utc = ZoneInfo("UTC")

        # Default --demo without sources keeps the exact 8-record baseline.
        default_recs = projects_cli._demo_records(anchor, tz_utc)
        self.assertEqual(8, len(default_recs))
        self.assertEqual({"claude", "codex", "gemini", "opencode", "pi", "qwen"}, {r["source"] for r in default_recs})

        # CCR synthetic records must never fabricate cwd or session.
        ccr_recs = [r for r in projects_cli._demo_records(anchor, tz_utc, sources=["ccr"]) if r["source"] == "ccr"]
        self.assertEqual(2, len(ccr_recs))
        for rec in ccr_recs:
            self.assertNotIn("cwd", rec)
            self.assertIsNone(rec["session"])
            self.assertEqual(rec["total"], rec["input"] + rec["output"] + rec["cache_read"] + rec["cache_write"])

        with mock.patch("tokens_cli.readers.read_all", side_effect=AssertionError("must not read")):
            for src in source_registry.NAMES:
                with self.subTest(source=src):
                    buf = io.StringIO()
                    with mock.patch("sys.stdout", buf):
                        rc = projects_cli.run_cli(
                            ["projects", "--demo", "--source", src, "--json", "--timezone", "UTC"],
                            today=anchor,
                        )
                    self.assertEqual(0, rc)
                    data = json.loads(buf.getvalue())
                    self.assertTrue(data["demo"])
                    self.assertEqual([src], data["sources_filter"])
                    self.assertGreater(data["totals"]["calls"], 0)
                    self.assertGreater(data["totals"]["tokens"], 0)
                    self.assertTrue(data["projects"])
                    self.assertTrue(all(p["top_tool"] == src for p in data["projects"]))
                    if src in ("antigravity", "cline", "ccr"):
                        self.assertGreater(data["totals"]["cost_usd"], 0)
                        self.assertEqual(0, data["totals"]["unpriced_tokens"])
                    if src == "ccr":
                        self.assertEqual(1, len(data["projects"]))
                        self.assertTrue(data["projects"][0]["unassigned"])
                        self.assertEqual(0, data["projects"][0]["sessions"])

            # CCR works for --period day and --anonymize without leaking source/model.
            day_buf = io.StringIO()
            with mock.patch("sys.stdout", day_buf):
                rc_day = projects_cli.run_cli(
                    ["projects", "--demo", "--source", "ccr", "--period", "day", "--json", "--timezone", "UTC"],
                    today=anchor,
                )
            self.assertEqual(0, rc_day)
            day_data = json.loads(day_buf.getvalue())
            self.assertEqual(1, day_data["totals"]["calls"])
            self.assertTrue(day_data["projects"][0]["unassigned"])

            anon_buf = io.StringIO()
            with mock.patch("sys.stdout", anon_buf):
                rc_anon = projects_cli.run_cli(
                    ["projects", "--demo", "--source", "ccr", "--anonymize", "--json", "--timezone", "UTC"],
                    today=anchor,
                )
            self.assertEqual(0, rc_anon)
            self.assertNotIn("ccr", anon_buf.getvalue())
            self.assertNotIn("glm-5.4", anon_buf.getvalue())

    def test_build_projects_and_price_buckets_honor_unified_record_rates(self):
        import tempfile
        from decimal import Decimal
        from tokens_cli import config, outcomes, pricing_catalog

        with tempfile.TemporaryDirectory() as tmp:
            orig_cache_dir = config.CACHE_DIR
            config.CACHE_DIR = tmp
            outcomes._reference_rates._catalog_sig = None
            outcomes._reference_rates._cache = None
            outcomes._reference_rates._gemini_alias_keys = frozenset()
            try:
                pricing_catalog.save_catalog({
                    "schema": 1,
                    "updated_at": "2026-12-26T00:00:00Z",
                    "sources": ["litellm", "openrouter"],
                    "prices": {
                        "gpt-bare-only": {
                            "vendor": "openai",
                            "rates": ["2", "8", "0.2", "", ""],
                            "catalog": "litellm",
                            "catalog_label": "LiteLLM",
                            "date": "2026-12-26",
                            "tier": "Catalog rate (LiteLLM)",
                        },
                        "deepseek/deepseek-v4.1-flash-free": {
                            "vendor": "deepseek",
                            "rates": ["0.5", "2", "", "", ""],
                            "catalog": "openrouter",
                            "catalog_label": "OpenRouter",
                            "date": "2026-12-26",
                            "tier": "Catalog rate (OpenRouter)",
                        },
                        "gemini-4-alias": {
                            "vendor": "gemini",
                            "rates": ["1.5", "7.5", "", "", ""],
                            "catalog": "litellm",
                            "catalog_label": "LiteLLM",
                            "date": "2026-12-26",
                            "tier": "LiteLLM alias → gemini/gemini-base",
                        },
                    },
                }, cache_dir=tmp)
                outcomes._reference_rates._catalog_sig = None
                outcomes._reference_rates._cache = None

                day = "2026-12-26"
                ts = f"{day}T10:00:00Z"
                records = [
                    {**_rec(source="antigravity", model="gemini-4-neon-s", ts=ts, day=day, cwd="/synthetic/p-neon", inp=1_000_000, out=0, cr=0), "neon_reference": True},
                    {**_rec(source="antigravity", model="gemini-4-hydrogen-tiered-high", ts=ts, day=day, cwd="/synthetic/p-hyd", inp=1_000_000, out=0, cr=0), "hydrogen_reference": True},
                    {**_rec(source="opencode", model="deepseek-v4.1-flash-free", ts=ts, day=day, cwd="/synthetic/p-zen", inp=1_000_000, out=0, cr=0), "zen_free": True},
                    _rec(source="codex", model="openai/gpt-bare-only", ts=ts, day=day, cwd="/synthetic/p-bare", inp=1_000_000, out=0, cr=0),
                    _rec(source="opencode", model="gemini-4-alias", ts=ts, day=day, cwd="/synthetic/p-blk", inp=1_000_000, out=0, cr=0),
                ]
                rep = projects_cli.build_projects(records, since=day, until=day, tz_name="UTC")
                by_proj = {p["project"]: p for p in rep["projects"]}
                self.assertAlmostEqual(6.5, rep["totals"]["cost_usd"], places=6)
                self.assertEqual(1_000_000, rep["totals"]["unpriced_tokens"])
                self.assertAlmostEqual(3.0, by_proj["p-neon"]["cost_usd"], places=6)
                self.assertAlmostEqual(1.5, by_proj["p-hyd"]["cost_usd"], places=6)
                self.assertAlmostEqual(0.0, by_proj["p-zen"]["cost_usd"], places=6)
                self.assertAlmostEqual(2.0, by_proj["p-bare"]["cost_usd"], places=6)
                self.assertIsNone(by_proj["p-blk"]["cost_usd"])
                # Legacy plain-dict and None calls stay backward compatible.
                self.assertEqual(
                    Decimal("4"),
                    projects_cli._price_buckets(
                        {"custom": [1_000_000, 0, 0, 0, 0]},
                        {"custom": (Decimal("4"), Decimal("8"), None, None, None)},
                    ),
                )
                self.assertEqual(
                    Decimal("0"),
                    projects_cli._price_buckets({"custom": [1_000_000, 0, 0, 0, 0]}, None),
                )
            finally:
                config.CACHE_DIR = orig_cache_dir
                outcomes._reference_rates._catalog_sig = None
                outcomes._reference_rates._cache = None
                outcomes._reference_rates._gemini_alias_keys = frozenset()


if __name__ == "__main__":
    unittest.main()
