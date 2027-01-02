"""Comprehensive tests for `tokens pricing coverage` (Wave 63)."""
from __future__ import annotations

from tests import _hermetic  # noqa: F401

import contextlib
from datetime import date
import io
import json
import os
from pathlib import Path
import shlex
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from tokens_cli import (
    cli,
    config,
    outcomes,
    pricing_catalog,
    pricing_coverage,
    pricing_overrides,
    readers,
)

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"

FIXED_TODAY = date(2026, 12, 29)
DAY_IN = "2026-12-28"
DAY_OUT_OLD = "2026-11-01"
DAY_OUT_FUTURE = "2027-01-05"


def _make_record(
    *,
    source: str = "claude",
    model: str | None = "claude-opus-5.5",
    day: str = DAY_IN,
    inp: int = 600,
    out: int = 400,
    cache_read: int = 0,
    cache_write: int = 0,
    thoughts: int = 0,
    total: int | None = None,
    billing_uncertain: bool = False,
    record_uncertain: bool | None = None,
    hidden: bool = False,
    zen_free: bool | None = None,
    hydrogen_reference: bool | None = None,
    neon_reference: bool | None = None,
) -> dict:
    parts = [inp, out, cache_read, cache_write, thoughts]
    computed_total = sum(parts) if total is None else total
    billing_parts = [0, 0, 0, 0, 0] if billing_uncertain else list(parts)
    rec: dict = {
        "source": source,
        "date": day,
        "ts": f"{day}T12:00:00+00:00",
        "model": model,
        "input": inp,
        "output": out,
        "cache_read": cache_read,
        "cache_write": cache_write,
        "total": computed_total,
        "billing": {
            "v": readers.BILLING_SCHEMA,
            "present": {},
            "raw": {},
            "parts": billing_parts,
            "uncertain": billing_uncertain,
            "reasons": ["unverified"] if billing_uncertain else [],
        },
    }
    if record_uncertain is not None:
        rec["uncertain"] = record_uncertain
    if hidden:
        rec["hidden"] = True
    if zen_free is not None:
        rec["zen_free"] = zen_free
    if hydrogen_reference is not None:
        rec["hydrogen_reference"] = hydrogen_reference
    if neon_reference is not None:
        rec["neon_reference"] = neon_reference
    return rec


def _isolated_subprocess_env(base_dir: Path, *, extra: dict[str, str] | None = None) -> dict[str, str]:
    home = base_dir / "home"
    cache = base_dir / "cache"
    tmp = base_dir / "tmp"
    for d in (home, cache, tmp):
        d.mkdir(parents=True, exist_ok=True)
    allowed = (
        "PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT",
        "LANG", "LC_ALL", "LC_CTYPE", "TERM", "TZ",
    )
    env = {k: os.environ[k] for k in allowed if k in os.environ}
    env.update(
        HOME=str(home),
        USERPROFILE=str(home),
        XDG_CACHE_HOME=str(cache),
        XDG_CONFIG_HOME=str(home / ".config"),
        XDG_DATA_HOME=str(home / ".local" / "share"),
        LOCALAPPDATA=str(cache),
        APPDATA=str(home),
        TMPDIR=str(tmp),
        TMP=str(tmp),
        TEMP=str(tmp),
        PYTHONPATH=str(SRC),
        PYTHONDONTWRITEBYTECODE="1",
        PYTHONNOUSERSITE="1",
        PYTHONIOENCODING="utf-8",
        TOKENS_LANG="en",
    )
    if extra:
        env.update(extra)
    return env


class PricingCoverageCoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="tokens-cov-test-")
        self.addCleanup(self._tmp.cleanup)
        self.cache_dir = os.path.join(self._tmp.name, "cache")
        os.makedirs(self.cache_dir)
        patcher = mock.patch.object(config, "CACHE_DIR", self.cache_dir)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _assert_conservation(self, report: dict) -> None:
        totals = report["totals"]
        self.assertEqual(
            totals["priced_tokens"] + totals["unpriced_tokens"],
            totals["tokens"],
        )
        self.assertEqual(
            totals["priced_calls"] + totals["unpriced_calls"],
            totals["calls"],
        )
        tier_tokens = sum(report["tiers"][t]["tokens"] for t in pricing_coverage.TIER_ORDER)
        tier_calls = sum(report["tiers"][t]["calls"] for t in pricing_coverage.TIER_ORDER)
        self.assertEqual(tier_tokens, totals["tokens"])
        self.assertEqual(tier_calls, totals["calls"])
        self.assertEqual(report["tiers"]["unpriced"]["tokens"], totals["unpriced_tokens"])
        self.assertEqual(report["tiers"]["unpriced"]["calls"], totals["unpriced_calls"])

        src_tokens = sum(s["tokens"] for s in report["sources"])
        src_priced = sum(s["priced_tokens"] for s in report["sources"])
        src_unpriced = sum(s["unpriced_tokens"] for s in report["sources"])
        self.assertEqual(src_tokens, totals["tokens"])
        self.assertEqual(src_priced, totals["priced_tokens"])
        self.assertEqual(src_unpriced, totals["unpriced_tokens"])

        unpriced_sum = sum(m["tokens"] for m in report["unpriced_models"])
        self.assertEqual(unpriced_sum, totals["unpriced_tokens"])
        self.assertEqual(len(report["unpriced_models"]), totals["unpriced_model_count"])

        if not report["unpriced_only"]:
            model_tokens = sum(m["tokens"] for m in report["models"])
            model_calls = sum(m["calls"] for m in report["models"])
            self.assertEqual(model_tokens, totals["tokens"])
            self.assertEqual(model_calls, totals["calls"])

    def test_all_six_tiers_classified_precisely(self) -> None:
        # Prepare local override (custom + free) and cached catalog.
        pricing_overrides.set_override(
            "my-override-paid",
            input_rate=1.5,
            output_rate=6.0,
            cache_dir=self.cache_dir,
        )
        pricing_overrides.set_override(
            "my-override-free",
            free=True,
            cache_dir=self.cache_dir,
        )
        pricing_catalog.save_catalog(
            {
                "schema": pricing_catalog.CATALOG_SCHEMA,
                "updated_at": "2026-12-28T00:00:00Z",
                "sources": ["litellm"],
                "prices": {
                    "anthropic/claude-catalog-x": {
                        "vendor": "anthropic",
                        "rates": ["2", "8", "0.2", "2.5", ""],
                        "catalog": "litellm",
                        "catalog_label": "LiteLLM",
                        "date": "2026-12-28",
                        "tier": "Catalog rate (LiteLLM)",
                    },
                },
            },
            cache_dir=self.cache_dir,
        )

        records = [
            _make_record(source="claude", model="my-override-paid", inp=700, out=300),
            _make_record(source="claude", model="my-override-free", inp=200, out=100),
            _make_record(source="claude", model="claude-opus-5.5", inp=1000, out=500),
            _make_record(source="antigravity", model="claude-opus-5-5-medium", inp=400, out=200),
            _make_record(source="claude", model="claude-catalog-x", inp=500, out=300),
            _make_record(
                source="antigravity",
                model="gemini-4-hydrogen-tiered-high",
                inp=300,
                out=200,
                hydrogen_reference=True,
            ),
            _make_record(
                source="opencode",
                model="deepseek-v4.1-flash-free",
                inp=250,
                out=150,
                zen_free=True,
            ),
            _make_record(source="ccr", model="mystery-vendor-99", inp=450, out=250),
        ]

        report = pricing_coverage.collect_coverage(
            records=records,
            days=30,
            now=FIXED_TODAY,
            cache_dir=self.cache_dir,
        )
        self._assert_conservation(report)

        self.assertEqual(report["tiers"]["override"]["tokens"], 1300)
        self.assertEqual(report["tiers"]["override"]["models"], 2)
        self.assertEqual(report["tiers"]["official"]["tokens"], 2100)
        self.assertEqual(report["tiers"]["official"]["models"], 2)
        self.assertEqual(report["tiers"]["catalog"]["tokens"], 800)
        self.assertEqual(report["tiers"]["catalog"]["models"], 1)
        self.assertEqual(report["tiers"]["estimate"]["tokens"], 500)
        self.assertEqual(report["tiers"]["estimate"]["models"], 1)
        self.assertEqual(report["tiers"]["free"]["tokens"], 400)
        self.assertEqual(report["tiers"]["free"]["models"], 1)
        self.assertEqual(report["tiers"]["unpriced"]["tokens"], 700)
        self.assertEqual(report["tiers"]["unpriced"]["models"], 1)

        by_key = {(m["source"], m["model"], m["tier"]): m for m in report["models"]}
        # Free override stays in tier="override" with free=True, distinct from zen_free.
        self.assertTrue(by_key[("claude", "my-override-free", "override")]["free"])
        self.assertFalse(by_key[("claude", "my-override-paid", "override")]["free"])
        self.assertTrue(by_key[("opencode", "deepseek-v4.1-flash-free", "free")]["free"])
        self.assertEqual(
            by_key[("antigravity", "claude-opus-5-5-medium", "official")]["detail"],
            "alias:claude-opus-5.5",
        )
        self.assertEqual(
            by_key[("antigravity", "gemini-4-hydrogen-tiered-high", "estimate")]["detail"],
            "estimate:gemini-4-hydrogen",
        )
        self.assertEqual(
            by_key[("ccr", "mystery-vendor-99", "unpriced")]["reason"],
            "unknown_model",
        )

    def test_precedence_override_gt_free_gt_official_gt_catalog_gt_estimate(self) -> None:
        # 1. Catalog tries to override official claude-opus-5.5 AND estimate models.
        pricing_catalog.save_catalog(
            {
                "schema": pricing_catalog.CATALOG_SCHEMA,
                "updated_at": "2026-12-28T00:00:00Z",
                "sources": ["litellm"],
                "prices": {
                    "claude-opus-5.5": {
                        "vendor": "anthropic",
                        "rates": ["99", "99", "99", "99", ""],
                        "catalog": "litellm",
                        "catalog_label": "LiteLLM",
                        "date": "2026-12-28",
                        "tier": "Catalog rate (LiteLLM)",
                    },
                    "gemini-4-hydrogen-tiered-high": {
                        "vendor": "google",
                        "rates": ["2", "9", "0.2", "", "9"],
                        "catalog": "litellm",
                        "catalog_label": "LiteLLM",
                        "date": "2026-12-28",
                        "tier": "Catalog rate (LiteLLM)",
                    },
                    "deepseek-v4.1-flash-free": {
                        "vendor": "deepseek",
                        "rates": ["0.3", "1.2", "0.01", "", "1.2"],
                        "catalog": "litellm",
                        "catalog_label": "LiteLLM",
                        "date": "2026-12-28",
                        "tier": "Catalog rate (LiteLLM)",
                    },
                },
            },
            cache_dir=self.cache_dir,
        )

        # Without user overrides:
        # - claude-opus-5.5 -> official (official > catalog)
        # - gemini-4-hydrogen-tiered-high (hydrogen_reference=True) -> catalog (catalog > estimate)
        # - gemini-4-neon-s (neon_reference=True, not in catalog) -> estimate
        # - deepseek-v4.1-flash-free (opencode, zen_free=True) -> free (free > catalog)
        records = [
            _make_record(source="claude", model="claude-opus-5.5", inp=500, out=500),
            _make_record(
                source="antigravity",
                model="gemini-4-hydrogen-tiered-high",
                inp=500,
                out=500,
                hydrogen_reference=True,
            ),
            _make_record(
                source="antigravity",
                model="gemini-4-neon-s",
                inp=500,
                out=500,
                neon_reference=True,
            ),
            _make_record(
                source="opencode",
                model="deepseek-v4.1-flash-free",
                inp=500,
                out=500,
                zen_free=True,
            ),
        ]

        r1 = pricing_coverage.collect_coverage(
            records=records, now=FIXED_TODAY, cache_dir=self.cache_dir
        )
        self._assert_conservation(r1)
        tiers_by_model_1 = {m["model"]: m["tier"] for m in r1["models"]}
        self.assertEqual(tiers_by_model_1["claude-opus-5.5"], "official")
        self.assertEqual(tiers_by_model_1["gemini-4-hydrogen-tiered-high"], "catalog")
        self.assertEqual(tiers_by_model_1["gemini-4-neon-s"], "estimate")
        self.assertEqual(tiers_by_model_1["deepseek-v4.1-flash-free"], "free")

        # Now set user overrides on all 4 -> override must beat official, catalog, estimate, AND zen_free!
        pricing_overrides.set_override("claude-opus-5.5", input_rate=1, output_rate=2, cache_dir=self.cache_dir)
        pricing_overrides.set_override("gemini-4-hydrogen-tiered-high", input_rate=1, output_rate=2, cache_dir=self.cache_dir)
        pricing_overrides.set_override("gemini-4-neon-s", input_rate=0, output_rate=0, cache_dir=self.cache_dir)
        pricing_overrides.set_override("deepseek-v4.1-flash-free", free=True, cache_dir=self.cache_dir)

        r2 = pricing_coverage.collect_coverage(
            records=records, now=FIXED_TODAY, cache_dir=self.cache_dir
        )
        self._assert_conservation(r2)
        for row in r2["models"]:
            self.assertEqual(row["tier"], "override", row)
        by_model_2 = {m["model"]: m for m in r2["models"]}
        # All-zero non-empty override rates (even without --free) set free=True while staying tier="override".
        self.assertTrue(by_model_2["gemini-4-neon-s"]["free"])
        self.assertTrue(by_model_2["deepseek-v4.1-flash-free"]["free"])
        self.assertFalse(by_model_2["claude-opus-5.5"]["free"])

    def test_zen_free_and_antigravity_evidence_gates(self) -> None:
        records = [
            # Valid zen_free -> free
            _make_record(source="opencode", model="deepseek-v4.1-flash-free", inp=100, out=100, zen_free=True),
            # zen_free=False -> unpriced (unknown_model)
            _make_record(source="opencode", model="deepseek-v4.1-flash-free", inp=100, out=50, zen_free=False),
            # Wrong source even with zen_free=True -> unpriced (unknown_model)
            _make_record(source="claude", model="deepseek-v4.1-flash-free", inp=80, out=20, zen_free=True),
            # zen_free=True but non-zero cache_write (rate is '') -> unpriced (missing_rate: cache_write)
            _make_record(source="opencode", model="deepseek-v4.1-flash-free", inp=100, out=100, cache_write=50, zen_free=True),
            # Valid neon_reference on antigravity -> estimate
            _make_record(source="antigravity", model="gemini-4-neon-s", inp=200, out=100, neon_reference=True),
            # Missing neon_reference on antigravity -> unpriced
            _make_record(source="antigravity", model="gemini-4-neon-s", inp=120, out=80),
            # Wrong source for hydrogen_reference -> unpriced
            _make_record(source="gemini", model="gemini-4-hydrogen-tiered-high", inp=90, out=10, hydrogen_reference=True),
        ]

        report = pricing_coverage.collect_coverage(
            records=records, now=FIXED_TODAY, cache_dir=self.cache_dir
        )
        self._assert_conservation(report)

        self.assertEqual(report["tiers"]["free"]["tokens"], 200)
        self.assertEqual(report["tiers"]["estimate"]["tokens"], 300)
        self.assertEqual(report["tiers"]["unpriced"]["tokens"], 150 + 100 + 250 + 200 + 100)

        by_key = {(m["source"], m["model"], m["tier"]): m for m in report["models"]}
        zen_unpriced = by_key[("opencode", "deepseek-v4.1-flash-free", "unpriced")]
        self.assertEqual(zen_unpriced["tokens"], 400)
        self.assertEqual(zen_unpriced["reasons"], ["missing_rate", "unknown_model"])
        self.assertEqual(zen_unpriced["reason"], "missing_rate")  # 250 > 150
        self.assertEqual(zen_unpriced["missing_parts"], ["cache_write"])

        self.assertEqual(
            by_key[("claude", "deepseek-v4.1-flash-free", "unpriced")]["reason"],
            "unknown_model",
        )
        self.assertEqual(
            by_key[("antigravity", "gemini-4-neon-s", "estimate")]["tokens"],
            300,
        )
        self.assertEqual(
            by_key[("antigravity", "gemini-4-neon-s", "unpriced")]["tokens"],
            200,
        )
        self.assertEqual(
            by_key[("gemini", "gemini-4-hydrogen-tiered-high", "unpriced")]["reason"],
            "unknown_model",
        )

    def test_litellm_gemini_alias_source_gate_and_bare_keys(self) -> None:
        parsed_litellm = pricing_catalog.parse_litellm_catalog(
            {
                "gemini/gemini-base-x": {
                    "litellm_provider": "gemini",
                    "input_cost_per_token": 0.0000015,
                    "output_cost_per_token": 0.0000075,
                },
                "gemini/gemini-4-alias-x": {"alias_of": "gemini/gemini-base-x"},
                "vertex_ai/gemini-3-vertex-x": {
                    "litellm_provider": "vertex_ai",
                    "input_cost_per_token": 0.000002,
                    "output_cost_per_token": 0.000010,
                },
                "bedrock/reseller-only-x": {
                    "litellm_provider": "bedrock",
                    "input_cost_per_token": 0.000005,
                    "output_cost_per_token": 0.000020,
                },
            },
            fallback_date="2026-12-28",
        )
        pricing_catalog.save_catalog(
            {
                "schema": pricing_catalog.CATALOG_SCHEMA,
                "updated_at": "2026-12-28T00:00:00Z",
                "sources": ["litellm"],
                "prices": parsed_litellm,
            },
            cache_dir=self.cache_dir,
        )

        records = [
            # Allowed channels for LiteLLM gemini alias: gemini and antigravity
            _make_record(source="gemini", model="gemini-4-alias-x", inp=300, out=200),
            _make_record(source="antigravity", model="gemini-4-alias-x", inp=300, out=100),
            # Disallowed channel for LiteLLM gemini alias: opencode -> unpriced!
            _make_record(source="opencode", model="gemini-4-alias-x", inp=200, out=100),
            # vertex_ai bare fallback
            _make_record(source="gemini", model="gemini-3-vertex-x", inp=400, out=100),
            # Third-party reseller bare name must NOT be expanded
            _make_record(source="claude", model="reseller-only-x", inp=100, out=100),
        ]

        report = pricing_coverage.collect_coverage(
            records=records, now=FIXED_TODAY, cache_dir=self.cache_dir
        )
        self._assert_conservation(report)

        by_key = {(m["source"], m["model"]): m for m in report["models"]}
        self.assertEqual(by_key[("gemini", "gemini-4-alias-x")]["tier"], "catalog")
        self.assertEqual(by_key[("antigravity", "gemini-4-alias-x")]["tier"], "catalog")
        self.assertEqual(by_key[("opencode", "gemini-4-alias-x")]["tier"], "unpriced")
        self.assertEqual(by_key[("gemini", "gemini-3-vertex-x")]["tier"], "catalog")
        self.assertEqual(by_key[("claude", "reseller-only-x")]["tier"], "unpriced")

    def test_mixed_priced_and_unpriced_same_model_strict_conservation_and_filtering(self) -> None:
        records = [
            # Same model gpt-5.3-codex: priced when cache_write=0, unpriced when cache_write>0
            _make_record(source="codex", model="gpt-5.3-codex", inp=600, out=400, cache_write=0),
            _make_record(source="codex", model="gpt-5.3-codex", inp=300, out=200, cache_write=500),
            # Same model claude-opus-5.5: priced + record-level uncertain + billing-level uncertain
            _make_record(source="claude", model="claude-opus-5.5", inp=1000, out=500),
            _make_record(source="claude", model="claude-opus-5.5", inp=200, out=100, record_uncertain=True),
            _make_record(source="claude", model="claude-opus-5.5", inp=100, out=100, billing_uncertain=True, total=200),
            # Missing model name -> no_model
            _make_record(source="claude", model="", inp=50, out=50),
            # Hidden model -> uncertain
            _make_record(source="claude", model="claude-opus-5.5", inp=60, out=40, hidden=True),
            # Out-of-window records (must be ignored)
            _make_record(source="claude", model="claude-opus-5.5", day=DAY_OUT_OLD, inp=9999, out=1),
            _make_record(source="claude", model="claude-opus-5.5", day=DAY_OUT_FUTURE, inp=9999, out=1),
            # Invalid totals (bool, negative, float, string — must be ignored)
            {**_make_record(source="claude", model="claude-opus-5.5"), "total": True},
            {**_make_record(source="claude", model="claude-opus-5.5"), "total": False},
            {**_make_record(source="claude", model="claude-opus-5.5"), "total": -100},
            {**_make_record(source="claude", model="claude-opus-5.5"), "total": 12.5},
            {**_make_record(source="claude", model="claude-opus-5.5"), "total": "100"},
        ]

        report = pricing_coverage.collect_coverage(
            records=records, days=30, now=FIXED_TODAY, cache_dir=self.cache_dir
        )
        self._assert_conservation(report)

        # Total valid tokens: 1000 + 1000 + 1500 + 300 + 200 + 100 + 100 = 4200
        self.assertEqual(report["totals"]["tokens"], 4200)
        self.assertEqual(report["totals"]["priced_tokens"], 2500)
        self.assertEqual(report["totals"]["unpriced_tokens"], 1700)
        self.assertEqual(report["totals"]["calls"], 7)

        by_key = {(m["source"], m["model"], m["tier"]): m for m in report["models"]}
        self.assertEqual(by_key[("codex", "gpt-5.3-codex", "official")]["tokens"], 1000)
        self.assertEqual(by_key[("codex", "gpt-5.3-codex", "unpriced")]["tokens"], 1000)
        self.assertEqual(by_key[("codex", "gpt-5.3-codex", "unpriced")]["reason"], "missing_rate")
        self.assertEqual(by_key[("codex", "gpt-5.3-codex", "unpriced")]["missing_parts"], ["cache_write"])

        self.assertEqual(by_key[("claude", "claude-opus-5.5", "official")]["tokens"], 1500)
        self.assertEqual(by_key[("claude", "claude-opus-5.5", "unpriced")]["tokens"], 600)
        self.assertEqual(by_key[("claude", "claude-opus-5.5", "unpriced")]["reason"], "uncertain")

        self.assertEqual(by_key[("claude", "unknown", "unpriced")]["reason"], "no_model")
        self.assertEqual(by_key[("claude", "unknown", "unpriced")]["tokens"], 100)

    def test_parity_with_outcomes_model_rates(self) -> None:
        pricing_overrides.set_override("custom-parity-ov", input_rate=1, output_rate=2, cache_dir=self.cache_dir)
        pricing_catalog.save_catalog(
            {
                "schema": pricing_catalog.CATALOG_SCHEMA,
                "updated_at": "2026-12-28T00:00:00Z",
                "sources": ["litellm"],
                "prices": {
                    "anthropic/claude-parity-cat": {
                        "vendor": "anthropic",
                        "rates": ["2", "8", "0.2", "2.5", ""],
                        "catalog": "litellm",
                        "catalog_label": "LiteLLM",
                        "date": "2026-12-28",
                        "tier": "Catalog rate (LiteLLM)",
                    },
                },
            },
            cache_dir=self.cache_dir,
        )
        samples = [
            _make_record(source="claude", model="custom-parity-ov", inp=100, out=100),
            _make_record(source="claude", model="claude-opus-5.5", inp=100, out=100),
            _make_record(source="claude", model="claude-parity-cat", inp=100, out=100),
            _make_record(source="antigravity", model="gemini-4-hydrogen-tiered-high", inp=100, out=100, hydrogen_reference=True),
            _make_record(source="antigravity", model="gemini-4-neon-s", inp=100, out=100, neon_reference=True),
            _make_record(source="antigravity", model="gemini-4-neon-s", inp=100, out=100, neon_reference=False),
            _make_record(source="codex", model="gpt-5.3-codex", inp=100, out=100, cache_write=50),
            _make_record(source="claude", model="unknown-parity-z", inp=100, out=100),
            _make_record(source="claude", model="claude-opus-5.5", inp=100, out=100, billing_uncertain=True, total=200),
        ]
        rates_table = outcomes._reference_rates()
        expected_priced = 0
        expected_unpriced = 0
        for rec in samples:
            _parts, r = outcomes._model_rates(rec, rates_table)
            if r is not None:
                expected_priced += rec["total"]
            else:
                expected_unpriced += rec["total"]
        report = pricing_coverage.collect_coverage(
            records=samples, now=FIXED_TODAY, cache_dir=self.cache_dir
        )
        self._assert_conservation(report)
        self.assertEqual(report["totals"]["priced_tokens"], expected_priced)
        self.assertEqual(report["totals"]["unpriced_tokens"], expected_unpriced)


class PricingCoverageCliTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="tokens-cov-cli-")
        self.addCleanup(self._tmp.cleanup)
        self.cache_dir = os.path.join(self._tmp.name, "cache")
        os.makedirs(self.cache_dir)
        patcher = mock.patch.object(config, "CACHE_DIR", self.cache_dir)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _run_cli(self, argv: list[str]) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                rc = cli.main(argv)
            except SystemExit as exc:
                rc = exc.code if isinstance(exc.code, int) else 1
        return rc, out.getvalue(), err.getvalue()

    def test_demo_full_offline_isolation_and_source_ccr_and_dedup(self) -> None:
        # Plant local override AND local catalog in cache_dir to prove --demo ignores both!
        pricing_overrides.set_override(
            "glm-5.4",
            input_rate=99.0,
            output_rate=99.0,
            cache_dir=self.cache_dir,
        )
        pricing_catalog.save_catalog(
            {
                "schema": pricing_catalog.CATALOG_SCHEMA,
                "updated_at": "2026-12-28T00:00:00Z",
                "sources": ["litellm"],
                "prices": {
                    "glm-5.4": {
                        "vendor": "zai",
                        "rates": ["88", "88", "88", "88", "88"],
                        "catalog": "litellm",
                        "catalog_label": "LiteLLM",
                        "date": "2026-12-28",
                        "tier": "Catalog rate (LiteLLM)",
                    },
                },
            },
            cache_dir=self.cache_dir,
        )

        with (
            mock.patch.object(socket, "socket", side_effect=AssertionError("network forbidden")),
            mock.patch.object(readers, "read_all", side_effect=AssertionError("demo must not read local logs")),
            mock.patch.object(pricing_catalog, "load_catalog", side_effect=AssertionError("demo must not read catalog cache")),
            mock.patch.object(pricing_overrides, "load_overrides", side_effect=AssertionError("demo must not read local overrides")),
        ):
            rc, out, err = self._run_cli([
                "pricing", "coverage", "--demo", "--days", "14",
                "--source", "ccr", "--source", "claude", "--source", "ccr",
                "--no-cache", "--strict", "--json",
            ])
        self.assertEqual(rc, 0, err)
        self.assertEqual(err, "")
        data = json.loads(out)

        # Required top-level schema keys
        for key in (
            "schema_version", "demo", "days", "since", "until",
            "sources_filter", "totals", "tiers", "sources",
            "models", "unpriced_models", "catalog_cached", "recommendations",
        ):
            self.assertIn(key, data)

        self.assertEqual(data["schema_version"], 1)
        self.assertTrue(data["demo"])
        self.assertEqual(data["days"], 14)
        self.assertEqual(data["sources_filter"], ["ccr", "claude"])
        self.assertFalse(data["catalog_cached"])
        self.assertEqual(data["overrides_count"], 0)
        self.assertEqual(data["tiers"]["override"]["tokens"], 0)
        self.assertEqual(data["tiers"]["catalog"]["tokens"], 0)
        self.assertEqual(data["totals"]["unpriced_tokens"], 0)
        self.assertEqual(data["totals"]["unpriced_model_count"], 0)
        self.assertGreater(data["totals"]["tokens"], 0)
        self.assertEqual({s["source"] for s in data["sources"]}, {"ccr", "claude"})
        # Strict JSON serialization with allow_nan=False and zero local path leaks.
        reserialized = json.dumps(data, allow_nan=False, ensure_ascii=False)
        self.assertNotIn(self.cache_dir, reserialized)
        self.assertNotIn("pricing-catalog-v1.json", reserialized)
        self.assertNotIn("pricing-overrides-v1.json", reserialized)

    def test_unpriced_filter_and_strict_exit_codes_and_recommendations(self) -> None:
        mixed_records = [
            _make_record(source="claude", model="claude-opus-5.5", inp=1000, out=500),
            _make_record(source="ccr", model="vendor/unpriced-alpha", inp=400, out=200),
            _make_record(source="codex", model="gpt-5.3-codex", inp=200, out=200, cache_write=100),
        ]

        with (
            mock.patch.object(readers, "read_all", return_value=mixed_records) as read_mock,
            mock.patch.object(pricing_coverage, "_resolve_today", return_value=FIXED_TODAY),
        ):
            # 1. Without --strict -> exit 0; with --unpriced -> only unpriced rows shown, summary kept.
            rc_u, out_u, err_u = self._run_cli([
                "pricing", "coverage", "--unpriced", "--no-cache", "--json",
            ])
            self.assertEqual(rc_u, 0, err_u)
            read_mock.assert_called_once()
            _, kwargs = read_mock.call_args
            self.assertFalse(kwargs["use_cache"])

            data_u = json.loads(out_u)
            self.assertTrue(data_u["unpriced_only"])
            self.assertEqual(data_u["totals"]["tokens"], 2600)
            self.assertEqual(data_u["totals"]["priced_tokens"], 1500)
            self.assertEqual(data_u["totals"]["unpriced_tokens"], 1100)
            self.assertEqual(len(data_u["models"]), 2)
            self.assertTrue(all(m["tier"] == "unpriced" for m in data_u["models"]))
            rec_cmds = [r["command"] for r in data_u["recommendations"]]
            self.assertIn("tokens pricing update", rec_cmds)
            self.assertTrue(any("tokens pricing search vendor/unpriced-alpha" in c for c in rec_cmds))
            self.assertTrue(any("--cache-write <CW>" in c for c in rec_cmds))

            # 2. --strict with unpriced usage -> exit 1 across plain, markdown, and json.
            for extra in ([], ["--markdown"], ["--json"]):
                with self.subTest(extra=extra):
                    rc_s, out_s, err_s = self._run_cli(["pricing", "coverage", "--strict", *extra])
                    self.assertEqual(rc_s, 1, err_s)
                    self.assertEqual(err_s, "")
                    self.assertTrue(out_s.strip())

        # 3. 0-token unpriced model still triggers --strict exit 1 (unpriced_model_count > 0).
        zero_unpriced = [_make_record(source="claude", model="zero-tok-unknown", inp=0, out=0)]
        with (
            mock.patch.object(readers, "read_all", return_value=zero_unpriced),
            mock.patch.object(pricing_coverage, "_resolve_today", return_value=FIXED_TODAY),
        ):
            rc_z, out_z, _ = self._run_cli(["pricing", "coverage", "--strict", "--json"])
            self.assertEqual(rc_z, 1)
            data_z = json.loads(out_z)
            self.assertEqual(data_z["totals"]["unpriced_tokens"], 0)
            self.assertEqual(data_z["totals"]["unpriced_model_count"], 1)

        # 4. --unpriced when everything is priced prints clear one-line notice (EN & ZH) and --strict exits 0.
        for lang, needle in (
            ("en", "All models in window are priced"),
            ("zh", "窗口内所有模型均已定价"),
        ):
            with self.subTest(lang=lang):
                rc_ok, out_ok, err_ok = self._run_cli([
                    "pricing", "coverage", "--demo", "--unpriced", "--strict", "--lang", lang,
                ])
                self.assertEqual(rc_ok, 0, err_ok)
                self.assertIn(needle, out_ok)

        # 5. Empty window -> exit 0 even with --strict.
        with (
            mock.patch.object(readers, "read_all", return_value=[]),
            mock.patch.object(pricing_coverage, "_resolve_today", return_value=FIXED_TODAY),
        ):
            rc_e, out_e, err_e = self._run_cli(["pricing", "coverage", "--strict", "--lang", "en"])
            self.assertEqual(rc_e, 0, err_e)
            self.assertIn("No usage records found", out_e)

    def test_markdown_en_cp1252_strict_and_hostile_injection_sanitization(self) -> None:
        hostile_model = (
            "\x1b[31mred\x1b[0m\x1b]8;;https://evil.example\x07link\x1b\\"
            "|col`tick\r\ninject\x07 /private/secret/file.txt — × → … 中文"
        )
        hostile_records = [
            _make_record(source="claude", model=hostile_model, inp=500, out=500),
            _make_record(source="claude", model="claude-opus-5.5", inp=500, out=500),
            _make_record(source="antigravity", model="claude-opus-5-5-medium", inp=200, out=200),
            _make_record(
                source="antigravity",
                model="gemini-4-hydrogen-tiered-high",
                inp=100,
                out=100,
                hydrogen_reference=True,
            ),
        ]

        with (
            mock.patch.object(readers, "read_all", return_value=hostile_records),
            mock.patch.object(pricing_coverage, "_resolve_today", return_value=FIXED_TODAY),
        ):
            rc_md, out_md, err_md = self._run_cli(["pricing", "coverage", "--markdown", "--lang", "en"])
            self.assertEqual(rc_md, 0, err_md)
            # English Markdown must be strictly pure ASCII & cp1252-encodable.
            out_md.encode("cp1252", errors="strict")
            self.assertTrue(out_md.isascii(), f"non-ASCII leaked into EN markdown: {out_md!r}")
            for bad_glyph in ("\u2014", "\u00d7", "\u2192", "\u2026"):
                self.assertNotIn(bad_glyph, out_md)
            # Zero ANSI/OSC/C0/DEL escapes anywhere in Markdown.
            self.assertNotIn("\x1b", out_md)
            self.assertNotIn("\x07", out_md)
            self.assertNotIn("\r", out_md)
            self.assertNotIn("https://evil.example", out_md)
            self.assertNotIn("/private/secret/file.txt", out_md)
            # Pipe escaped inside GFM table row so column count stays intact.
            table_rows = [
                line for line in out_md.splitlines()
                if line.startswith("| `claude` |") and "unpriced" in line
            ]
            self.assertEqual(len(table_rows), 1, out_md)
            self.assertIn("\\|", table_rows[0])

            # Plain text EN & ZH also strip ANSI/OSC/control chars and redact paths.
            for lang in ("en", "zh"):
                rc_p, out_p, err_p = self._run_cli(["pricing", "coverage", "--lang", lang])
                self.assertEqual(rc_p, 0, err_p)
                self.assertNotIn("\x1b", out_p)
                self.assertNotIn("\x07", out_p)
                self.assertNotIn("\r", out_p)
                self.assertNotIn("https://evil.example", out_p)
                self.assertNotIn("/private/secret/file.txt", out_p)

            # ZH Markdown also renders cleanly with zero ANSI/OSC/control chars.
            rc_zh_md, out_zh_md, err_zh_md = self._run_cli(["pricing", "coverage", "--markdown", "--lang", "zh"])
            self.assertEqual(rc_zh_md, 0, err_zh_md)
            self.assertIn("### 定价覆盖审计", out_zh_md)
            self.assertNotIn("\x1b", out_zh_md)
            self.assertNotIn("\x07", out_zh_md)
            self.assertNotIn("https://evil.example", out_zh_md)

    def test_invalid_arguments_and_mutual_exclusion_exit_2(self) -> None:
        bad_cases = (
            ["pricing", "coverage", "--days", "0"],
            ["pricing", "coverage", "--days", "-5"],
            ["pricing", "coverage", "--days", "3651"],
            ["pricing", "coverage", "--days", "abc"],
            ["pricing", "coverage", "--days", "1.5"],
            ["pricing", "coverage", "--days", "0", "--lang", "zh"],
            ["pricing", "coverage", "--source", "bogus"],
            ["pricing", "coverage", "--source", "litellm"],
            ["pricing", "coverage", "--source", "auto"],
            ["pricing", "coverage", "--demo", "--json", "--markdown"],
            ["pricing", "coverage", "--demo", "--json", "--markdown", "--lang", "zh"],
            ["pricing", "coverage", "--lang", "fr"],
            ["pricing", "coverage", "--unknown-flag"],
        )
        for argv in bad_cases:
            with self.subTest(argv=argv):
                rc, out, err = self._run_cli(argv)
                self.assertEqual(rc, 2, f"argv={argv} out={out!r} err={err!r}")
                self.assertEqual(out, "")
                self.assertEqual(len(err.splitlines()), 1, err)

    def test_help_and_collection_incomplete_error(self) -> None:
        for argv, marker in (
            (["pricing", "coverage", "--help"], "tokens pricing coverage"),
            (["pricing", "coverage", "--help", "--lang", "zh"], "定价覆盖"),
            (["pricing", "--help"], "coverage"),
            (["pricing", "--help", "--lang", "zh"], "coverage"),
        ):
            with self.subTest(argv=argv):
                rc, out, err = self._run_cli(argv)
                self.assertEqual(rc, 0, err)
                self.assertIn(marker, out)

        with mock.patch.object(
            readers, "read_all", side_effect=readers.CollectionIncompleteError("claude", "read_failed")
        ):
            for lang, needle in (
                ("en", "incomplete"),
                ("zh", "不完整"),
            ):
                rc, out, err = self._run_cli(["pricing", "coverage", "--lang", lang])
                self.assertEqual(rc, 1)
                self.assertEqual(out, "")
                self.assertIn(needle, err)

    def test_subprocess_hermetic_and_windows_cp1252_pipe_safety(self) -> None:
        with tempfile.TemporaryDirectory(prefix="tokens-cov-subproc-") as tmp:
            base = Path(tmp)
            env = _isolated_subprocess_env(base)
            # Run deterministic demo JSON + Markdown in isolated subprocess.
            res_json = subprocess.run(
                [
                    sys.executable, "-m", "tokens_cli",
                    "pricing", "coverage", "--demo", "--days", "7",
                    "--source", "ccr", "--strict", "--json",
                ],
                cwd=base,
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
            )
            self.assertEqual(res_json.returncode, 0, res_json.stderr)
            payload = json.loads(res_json.stdout)
            self.assertTrue(payload["demo"])
            self.assertEqual(payload["sources_filter"], ["ccr"])
            self.assertEqual(payload["totals"]["unpriced_tokens"], 0)
            self.assertNotIn(str(base), res_json.stdout)
            # Demo mode must leave isolated cache directory completely untouched (zero files created).
            self.assertEqual(list((base / "cache").iterdir()), [])

            # Verify strict cp1252 pipe encoding safety on EN Markdown and ZH plain text.
            res_md = subprocess.run(
                [
                    sys.executable, "-m", "tokens_cli",
                    "pricing", "coverage", "--demo", "--markdown", "--lang", "en",
                ],
                cwd=base,
                env={**env, "PYTHONIOENCODING": "cp1252"},
                capture_output=True,
                check=False,
            )
            self.assertEqual(res_md.returncode, 0, res_md.stderr.decode("utf-8", errors="replace"))
            md_text = res_md.stdout.decode("cp1252", errors="strict")
            self.assertIn("### Pricing Coverage Audit (Demo)", md_text)
            self.assertTrue(md_text.isascii())

            # ZH plain text on strict cp1252 stream degrades gracefully without raising UnicodeEncodeError.
            class _StrictCp1252Pipe(io.TextIOWrapper):
                def __init__(self) -> None:
                    super().__init__(io.BytesIO(), encoding="cp1252", errors="strict")

            fake_out = _StrictCp1252Pipe()
            fake_err = _StrictCp1252Pipe()
            rc_zh = pricing_catalog.run_cli(
                ["pricing", "coverage", "--demo", "--lang", "zh"],
                stream=fake_out,
                err_stream=fake_err,
            )
            self.assertEqual(rc_zh, 0)
            fake_out.flush()
            self.assertTrue(fake_out.buffer.getvalue())

            # TOKENS_LANG=zh and pre-command `--lang zh` both select Chinese output.
            res_env_zh = subprocess.run(
                [sys.executable, "-m", "tokens_cli", "pricing", "coverage", "--demo", "--days", "7"],
                cwd=base,
                env={**env, "TOKENS_LANG": "zh"},
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
            )
            self.assertEqual(res_env_zh.returncode, 0, res_env_zh.stderr)
            self.assertIn("定价覆盖审计（演示数据）", res_env_zh.stdout)

            res_pre_zh = subprocess.run(
                [sys.executable, "-m", "tokens_cli", "--lang", "zh", "pricing", "coverage", "--demo", "--days", "7"],
                cwd=base,
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
            )
            self.assertEqual(res_pre_zh.returncode, 0, res_pre_zh.stderr)
            self.assertIn("定价覆盖审计（演示数据）", res_pre_zh.stdout)

    def test_r186_p1_leading_dash_model_recommendations_parse_in_argparse(self) -> None:
        # P1-1: leading-dash model names must place options BEFORE `-- <model>`
        # so recommended commands parse cleanly via `pricing_catalog.build_parser()`.
        pricing_overrides.set_override(
            "-dash-missing-cr",
            input_rate=1.25,
            output_rate=5.0,
            cache_dir=self.cache_dir,
        )
        records = [
            _make_record(source="claude", model="-evil", inp=500, out=500),
            _make_record(source="claude", model="--free", inp=400, out=400),
            _make_record(source="claude", model="--input=0", inp=300, out=300),
            _make_record(source="claude", model="-dash-missing-cr", inp=200, out=200, cache_read=100),
        ]
        report = pricing_coverage.collect_coverage(
            records=records, now=FIXED_TODAY, cache_dir=self.cache_dir
        )
        parser = pricing_catalog.build_parser("en")
        seen_override_models: set[str] = set()
        seen_search_models: set[str] = set()
        for rec in report["recommendations"]:
            cmd = rec["command"]
            if rec["kind"] == "set_override":
                filled = (
                    cmd.replace("<IN>", "1")
                    .replace("<OUT>", "2")
                    .replace("<CR>", "0.1")
                    .replace("<CW>", "0.2")
                )
                tokens = shlex.split(filled)
                self.assertEqual(tokens[:2], ["tokens", "pricing"])
                parsed = parser.parse_args(tokens[2:])
                self.assertEqual(parsed.action, "override")
                self.assertEqual(parsed.override_action, "set")
                self.assertEqual(parsed.model, rec["model"])
                seen_override_models.add(parsed.model)
                if rec["model"] == "-dash-missing-cr":
                    self.assertEqual(parsed.input_rate, "1.25")
                    self.assertEqual(parsed.output_rate, "5")
                    self.assertEqual(parsed.cache_read, "0.1")
            elif rec["kind"] == "search_catalog":
                tokens = shlex.split(cmd)
                self.assertEqual(tokens[:2], ["tokens", "pricing"])
                parsed = parser.parse_args(tokens[2:])
                self.assertEqual(parsed.action, "search")
                self.assertEqual(parsed.query, rec["model"])
                seen_search_models.add(parsed.query)
        self.assertEqual(seen_override_models, {"-evil", "--free", "--input=0", "-dash-missing-cr"})
        self.assertEqual(seen_search_models, {"-evil", "--free", "--input=0"})

    def test_r186_p2_1_long_quoted_command_not_truncated_in_plain_or_markdown(self) -> None:
        # P2-1: 150-char model with 50 single quotes expands >400 chars after shlex.quote;
        # render_plain and render_markdown must keep balanced quotes so shlex.split succeeds.
        quoted_model = "a'b" * 50
        spaced_model = ("model name " * 14).strip() + " tail"
        records = [
            _make_record(source="claude", model=quoted_model, inp=500, out=500),
            _make_record(source="claude", model=spaced_model, inp=400, out=400),
        ]
        report = pricing_coverage.collect_coverage(
            records=records, now=FIXED_TODAY, cache_dir=self.cache_dir
        )
        parser = pricing_catalog.build_parser("en")

        for lang in ("en", "zh"):
            plain = pricing_coverage.render_plain(report, lang=lang)
            md = pricing_coverage.render_markdown(report, lang=lang)
            for rec in report["recommendations"]:
                if rec["kind"] not in ("search_catalog", "set_override"):
                    continue
                cmd = rec["command"]
                self.assertIn(cmd, plain, f"command truncated in plain ({lang})")
                self.assertIn(f"`{cmd}`", md, f"command truncated in markdown ({lang})")
                filled = (
                    cmd.replace("<IN>", "1")
                    .replace("<OUT>", "2")
                    .replace("<CR>", "0.1")
                    .replace("<CW>", "0.2")
                )
                parts = shlex.split(filled)
                parsed = parser.parse_args(parts[2:])
                if rec["kind"] == "set_override":
                    self.assertEqual(parsed.model, rec["model"])
                else:
                    self.assertEqual(parsed.query, rec["model"])

    def test_r186_p2_2_builtin_missing_rate_recommendations_no_update_or_broken_thoughts(self) -> None:
        # P2-2a: Built-in model missing `thoughts` only -> no `tokens pricing update`,
        # no broken `override set`, emit `set_dashboard_price` pointing to Dashboard.
        thoughts_only = [
            _make_record(source="claude", model="claude-opus-5.5", inp=100, out=100, thoughts=50),
        ]
        r_th = pricing_coverage.collect_coverage(
            records=thoughts_only, now=FIXED_TODAY, cache_dir=self.cache_dir
        )
        kinds_th = [rec["kind"] for rec in r_th["recommendations"]]
        self.assertNotIn("update_catalog", kinds_th)
        self.assertNotIn("set_override", kinds_th)
        self.assertEqual(kinds_th, ["set_dashboard_price"])
        self.assertEqual(r_th["recommendations"][0]["missing_parts"], ["thoughts"])
        self.assertEqual(r_th["recommendations"][0]["command"], "tokens dashboard")
        plain_en = pricing_coverage.render_plain(r_th, lang="en")
        plain_zh = pricing_coverage.render_plain(r_th, lang="zh")
        md_en = pricing_coverage.render_markdown(r_th, lang="en")
        md_zh = pricing_coverage.render_markdown(r_th, lang="zh")
        self.assertIn("tokens dashboard", plain_en)
        self.assertIn("thoughts", plain_en)
        self.assertIn("tokens dashboard", plain_zh)
        self.assertIn("设置单价", plain_zh)
        self.assertTrue(md_en.isascii())
        self.assertIn("`tokens dashboard`", md_en)
        self.assertIn("`tokens dashboard`", md_zh)

        # P2-2b: Built-in model missing `cache_write` only -> no `tokens pricing update`,
        # and `override set` preserves already-published input/output/cache_read rates.
        cw_only = [
            _make_record(source="codex", model="gpt-5.3-codex", inp=200, out=100, cache_write=50),
        ]
        r_cw = pricing_coverage.collect_coverage(
            records=cw_only, now=FIXED_TODAY, cache_dir=self.cache_dir
        )
        kinds_cw = [rec["kind"] for rec in r_cw["recommendations"]]
        self.assertNotIn("update_catalog", kinds_cw)
        self.assertEqual(kinds_cw, ["set_override"])
        cmd_cw = r_cw["recommendations"][0]["command"]
        self.assertIn("--input 1.75", cmd_cw)
        self.assertIn("--output 14", cmd_cw)
        self.assertIn("--cache-read 0.175", cmd_cw)
        self.assertIn("--cache-write <CW>", cmd_cw)

    def test_r186_p2_3_zero_token_calls_priced_ratio_fallback(self) -> None:
        # P2-3: total_tokens == 0 with calls > 0 falls back to priced_calls / total_calls.
        zero_unpriced = [_make_record(source="claude", model="zero-unknown", inp=0, out=0)]
        r_unp = pricing_coverage.collect_coverage(
            records=zero_unpriced, now=FIXED_TODAY, cache_dir=self.cache_dir
        )
        self.assertEqual(r_unp["totals"]["priced_ratio"], 0.0)
        self.assertEqual(r_unp["sources"][0]["priced_ratio"], 0.0)
        plain_unp = pricing_coverage.render_plain(r_unp, lang="en")
        self.assertIn("0.0% priced", plain_unp)
        self.assertNotIn("100.0%", plain_unp)

        zero_mixed = [
            _make_record(source="claude", model="claude-opus-5.5", inp=0, out=0),
            _make_record(source="claude", model="zero-unknown", inp=0, out=0),
        ]
        r_mix = pricing_coverage.collect_coverage(
            records=zero_mixed, now=FIXED_TODAY, cache_dir=self.cache_dir
        )
        self.assertEqual(r_mix["totals"]["priced_ratio"], 0.5)
        self.assertEqual(r_mix["sources"][0]["priced_ratio"], 0.5)

        zero_priced = [_make_record(source="claude", model="claude-opus-5.5", inp=0, out=0)]
        r_ok = pricing_coverage.collect_coverage(
            records=zero_priced, now=FIXED_TODAY, cache_dir=self.cache_dir
        )
        self.assertEqual(r_ok["totals"]["priced_ratio"], 1.0)
        self.assertEqual(r_ok["sources"][0]["priced_ratio"], 1.0)

    def test_r186_p2_4_huge_days_digit_string_bounded_before_int(self) -> None:
        # P2-4: >4300 digit --days must fail cleanly via _scrub_cli_token without
        # hitting Python 3.11+ int() digit limit or dumping 5KB to stderr.
        huge_days = "9" * 5000
        for lang, marker in (("en", "1 and 3650"), ("zh", "1 到 3650")):
            with self.subTest(lang=lang):
                rc, out, err = self._run_cli([
                    "pricing", "coverage", "--demo", "--days", huge_days, "--lang", lang,
                ])
                self.assertEqual(rc, 2)
                self.assertEqual(out, "")
                self.assertEqual(len(err.splitlines()), 1, err)
                self.assertIn(marker, err)
                self.assertLess(len(err), 300, f"stderr unexpectedly large: {len(err)} bytes")

    def test_r186_p2_5_and_p3_2_markdown_truncates_model_and_escapes_detail_html_links(self) -> None:
        # P2-5: 500-char model truncated to MAX_MODEL_LEN (160) in Markdown table.
        # P3-2: Untrusted catalog_label containing Markdown link & HTML tag is escaped.
        long_model = "x" * 500
        pricing_catalog.save_catalog(
            {
                "schema": pricing_catalog.CATALOG_SCHEMA,
                "updated_at": "2026-12-28T00:00:00Z",
                "sources": ["litellm"],
                "prices": {
                    "evil-label-model": {
                        "vendor": "acme",
                        "rates": ["1", "2", "", "", ""],
                        "catalog": "litellm",
                        "catalog_label": "[click](https://evil.example)<img src=x>",
                        "date": "2026-12-28",
                        "tier": "Catalog rate",
                    },
                },
            },
            cache_dir=self.cache_dir,
        )
        records = [
            _make_record(source="claude", model=long_model, inp=300, out=200),
            _make_record(source="claude", model="evil-label-model", inp=300, out=200),
        ]
        report = pricing_coverage.collect_coverage(
            records=records, now=FIXED_TODAY, cache_dir=self.cache_dir
        )
        md_en = pricing_coverage.render_markdown(report, lang="en")
        md_en.encode("cp1252", errors="strict")
        self.assertTrue(md_en.isascii())

        # Model cell bounded to 160 chars (not 500).
        self.assertNotIn("x" * 161, md_en)
        self.assertIn(f"`{'x' * 160}`", md_en)

        # Detail cell escapes link brackets and HTML angle brackets.
        self.assertNotIn("<img", md_en)
        self.assertNotIn("[click](https://evil.example)", md_en)
        self.assertIn("\\[click\\](https://evil.example)&lt;img src=x&gt;", md_en)

    def test_r186_n1_extreme_catalog_rate_falls_back_to_placeholder(self) -> None:
        # N1: catalog allows rates up to 1e9 while override formatter caps at 1e5;
        # missing_rate recommendation must fall back to <IN>/<OUT> instead of raising.
        pricing_catalog.save_catalog(
            {
                "schema": pricing_catalog.CATALOG_SCHEMA,
                "updated_at": "2026-12-28T00:00:00Z",
                "sources": ["litellm"],
                "prices": {
                    "extreme-rate-model": {
                        "vendor": "acme",
                        "rates": ["200000", "300000", "", "", ""],
                        "catalog": "litellm",
                        "catalog_label": "LiteLLM",
                        "date": "2026-12-28",
                        "tier": "Catalog rate",
                    },
                },
            },
            cache_dir=self.cache_dir,
        )
        records = [
            _make_record(source="claude", model="extreme-rate-model", inp=100, out=100, cache_write=50),
        ]
        report = pricing_coverage.collect_coverage(
            records=records, now=FIXED_TODAY, cache_dir=self.cache_dir
        )
        override_recs = [r for r in report["recommendations"] if r["kind"] == "set_override"]
        self.assertEqual(len(override_recs), 1)
        self.assertIn("--input <IN> --output <OUT>", override_recs[0]["command"])
        self.assertIn("--cache-write <CW>", override_recs[0]["command"])


if __name__ == "__main__":
    unittest.main()
