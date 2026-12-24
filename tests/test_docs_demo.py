from tests import _hermetic  # noqa: F401
import hashlib
import importlib.util
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
import unittest
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "build_docs_demo.py"
SRC = ROOT / "src"
COST_CORE_JS = SRC / "tokens_cli" / "dashboard_assets" / "cost_core.js"

import sys
sys.path.insert(0, str(SRC))

from tokens_cli import config, dashboard_wire, demo, outcomes, readers, report_dashboard


def _load_builder():
    spec = importlib.util.spec_from_file_location("build_docs_demo", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class DocsDemoTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.builder = _load_builder()

    def test_builder_is_deterministic_private_and_uses_no_readers(self):
        original_timezone = config.TZ
        with tempfile.TemporaryDirectory() as tmp:
            sandbox = Path(tmp)
            home = sandbox / "private-home"
            docs = sandbox / "docs"
            home.mkdir()
            first = docs / "first.html"
            second = docs / "nested" / "second.html"
            patches = (
                mock.patch("tokens_cli.readers.read_all"),
                mock.patch("tokens_cli.readers.load_session_summaries"),
                mock.patch("tokens_cli.readers.build_session_index"),
                mock.patch("tokens_cli.readers.session_title"),
            )
            with mock.patch.dict(
                os.environ,
                {"HOME": str(home), "USERPROFILE": str(home)},
                clear=False,
            ), patches[0] as read_all, patches[1] as summaries, \
                    patches[2] as index, patches[3] as title:
                self.builder.build_docs_demo(first, docs)
                with mock.patch.object(config, "TZ", ZoneInfo("Asia/Shanghai")):
                    # The builder must pin its own timezone, so a host in a
                    # different zone still publishes the same bytes.
                    self.builder.build_docs_demo(second, docs)
            for reader in (read_all, summaries, index, title):
                reader.assert_not_called()
            first_bytes = first.read_bytes()
            second_bytes = second.read_bytes()

        self.assertIs(config.TZ, original_timezone)
        self.assertEqual(
            hashlib.sha256(first_bytes).digest(),
            hashlib.sha256(second_bytes).digest(),
        )
        html = first_bytes.decode("utf-8")
        for marker in (
            "<html lang=en>",
            "const IS_DEMO = true",
            "Synthetic Demo",
            "v0.6.0 dashboard",
            "v0.6.0 看板",
            'href="../getting-started.html#quickstart"',
            'href="../zh/getting-started.html#quickstart"',
            "Star or clone on GitHub",
            "https://github.com/LingXi-fur/tokens",
            "const LIVE = {\"enabled\": false, \"interval\": 0}",
            "/synthetic/",
            "demo-session-",
        ):
            self.assertIn(marker, html)
        for forbidden in (
            str(Path.home()),
            str(home),
            "/Users/",
            ".claude/projects",
            ".gemini/tmp",
            ".codex/sessions",
        ):
            self.assertNotIn(forbidden, html)
        self.assertIsNone(re.search(
            r"\b[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-"
            r"[89ab][0-9a-f]{3}-[0-9a-f]{12}\b",
            html,
            re.IGNORECASE,
        ))
        self.assertIsNone(re.search(
            r"\b(?:session|conversation|thread)[_-]?(?:id[_-]?)?"
            r"[0-9a-f]{16,}\b",
            html,
            re.IGNORECASE,
        ))

    def test_docs_demo_publishes_folded_other_detail(self):
        with tempfile.TemporaryDirectory() as tmp:
            docs = Path(tmp) / "docs"
            html = self.builder.build_docs_demo("demo/index.html", docs).read_text(
                encoding="utf-8"
            )

        match = re.search(r"^const WIRE = (.*);$", html, re.MULTILINE)
        self.assertIsNotNone(match)
        payload = dashboard_wire.decode_payload(json.loads(match.group(1)))
        self.assertFalse(payload["anonymized"])
        self.assertIn("other", payload["models"])
        self.assertEqual("Other", payload["pretty"]["other"])
        self.assertTrue(payload["other_models"])
        folded = {
            name for row in payload["other_models"] for name in row["models"]
        }
        self.assertTrue(folded)
        self.assertTrue(folded.isdisjoint(payload["models"]))
        days = {row["period"]: row for row in payload["day"]}
        for row in payload["other_models"]:
            with self.subTest(day=row["day"]):
                self.assertIn(row["day"], days)
                self.assertGreater(sum(row["models"].values()), 0)
                self.assertEqual(
                    sum(row["models"].values()),
                    days[row["day"]]["models"].get("other", 0),
                )

    def test_demo_models_are_fully_priced_by_cost_reference(self):
        bundle = demo.build_demo(today=self.builder.DEMO_DATE)
        reference_rates = outcomes._reference_rates()
        seen_models = set()
        for record in bundle["records"]:
            model = record["model"]
            seen_models.add(model)
            self.assertIn(model, reference_rates, f"missing COST_REFERENCE entry for {model}")
            parts, uncertain = readers.billing_view(record)
            self.assertFalse(uncertain, f"uncertain demo billing for {record['source']}/{model}")
            self.assertEqual(record["total"], sum(parts), f"parts mismatch for {record['source']}/{model}")
            # Reconstruct expected buckets from the displayed counters, without
            # reusing the reader functions that populated the billing evidence.
            cached, output = record["cache_read"], record["output"]
            fresh = record["input"]
            if record["source"] in ("gemini", "codex"):
                fresh -= cached
            thoughts = 0
            if record["source"] == "gemini":
                thoughts = output // 4
            elif record["source"] == "opencode" and model == "deepseek-v4.1-flash":
                thoughts = output * 3 // 10
            self.assertEqual([fresh, output - thoughts, cached, record["cache_write"], thoughts],
                             list(parts), model)
            rates = reference_rates[model]
            for idx, part_tokens in enumerate(parts):
                if part_tokens > 0:
                    self.assertIsNotNone(
                        rates[idx],
                        f"unpriced non-zero component {idx} for {record['source']}/{model}",
                    )
        self.assertEqual(10, len(seen_models))

    @unittest.skipUnless(shutil.which("node"), "Node.js is required to check demo subtotals")
    def test_demo_cost_core_matches_reference_window_subtotals(self):
        # Fixed synthetic seed and 2026-09-24 snapshot. Independently summed
        # Decimal USD from the five component counts and bundled rates.
        expected = {"7d": Decimal("11.580661181"), "30d": Decimal("40.302701138"),
                    "all": Decimal("95.363298751")}

        with tempfile.TemporaryDirectory() as tmp:
            docs = Path(tmp) / "docs"
            html = self.builder.build_docs_demo("demo/index.html", docs).read_text(
                encoding="utf-8"
            )
        match = re.search(r"^const WIRE = (.*);$", html, re.MULTILINE)
        self.assertIsNotNone(match)
        payload = dashboard_wire.decode_payload(json.loads(match.group(1)))
        cost = payload["cost"]
        self.assertEqual(10, len(cost["models"]))
        self.assertTrue(all(not row[5] for row in cost["rows"]))

        node = shutil.which("node")
        all_days = [row["period"] for row in payload["day"]]
        probe = (
            "const fs=require('fs'),vm=require('vm');"
            "const ctx={globalThis:{}};ctx.globalThis=ctx;"
            "vm.runInNewContext(fs.readFileSync(process.argv[1],'utf8'),ctx);"
            "const data=JSON.parse(fs.readFileSync(0,'utf8'));"
            "const cfg=ctx.CostCore.defaultConfig();"
            "const models=new Set(data.models);"
            "const out={};"
            "for(const [k,days] of Object.entries(data.ranges)){"
            "  const v=ctx.CostCore.compute(data.cost,{days:new Set(days),models,config:cfg});"
            "  out[k]={supported:v.supported,anyPriced:v.anyPriced,fullEstimate:v.fullEstimate,"
            "    pricedCount:v.pricedCount,pendingCount:v.pendingCount,"
            "    unknownCalls:v.unknownCalls.toString(),unknownTokens:v.unknownTokens.toString(),"
            "    invalidRows:v.invalidRows,subtotal:v.subtotal.toString()};"
            "}"
            "process.stdout.write(JSON.stringify(out));"
        )
        proc = subprocess.run(
            [node, "-e", probe, str(COST_CORE_JS)],
            input=json.dumps({
                "cost": cost,
                "models": payload["models"],
                "ranges": {
                    "7d": all_days[-7:],
                    "30d": all_days[-30:],
                    "all": all_days,
                },
            }),
            text=True,
            capture_output=True,
            check=True,
        )
        results = json.loads(proc.stdout)
        for label, view in results.items():
            with self.subTest(range=label):
                self.assertTrue(view["supported"])
                self.assertTrue(view["anyPriced"])
                self.assertTrue(view["fullEstimate"])
                self.assertEqual(10, view["pricedCount"])
                self.assertEqual(0, view["pendingCount"])
                self.assertEqual("0", view["unknownCalls"])
                self.assertEqual("0", view["unknownTokens"])
                self.assertEqual(0, view["invalidRows"])
                self.assertEqual(Decimal(view["subtotal"]) / 10**12, expected[label])

    def test_builder_confines_output_and_publishes_readable_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            sandbox = Path(tmp)
            docs = sandbox / "docs"
            target = self.builder.build_docs_demo("demo/index.html", docs)
            self.assertEqual((docs / "demo" / "index.html").resolve(), target)
            if os.name != "nt":
                self.assertEqual(0o644, stat.S_IMODE(target.stat().st_mode))
            for output in (docs, docs.parent / "escape.html", Path("../escape.html")):
                with self.subTest(output=output), self.assertRaisesRegex(
                    ValueError,
                    "inside the docs root",
                ):
                    self.builder.build_docs_demo(output, docs)

    def test_generated_page_has_no_remote_runtime_resources(self):
        with tempfile.TemporaryDirectory() as tmp:
            docs = Path(tmp)
            target = self.builder.build_docs_demo("demo/index.html", docs)
            html = target.read_text(encoding="utf-8")
        remote_resources = re.findall(
            r"<(?:script|img|link)\b[^>]*(?:src|href)=[\"']"
            r"https?://[^\"']+",
            html,
            re.IGNORECASE,
        )
        self.assertEqual([], remote_resources)
        for automatic_api in ("navigator.sendBeacon", "new WebSocket(", "EventSource("):
            self.assertNotIn(automatic_api, html)

    def test_builder_publishes_share_metadata(self):
        with tempfile.TemporaryDirectory() as tmp:
            docs = Path(tmp)
            target = self.builder.build_docs_demo("demo/index.html", docs)
            html = target.read_text(encoding="utf-8")

        expected = (
            '<meta name="description"',
            '<meta property="og:type" content="website">',
            '<meta property="og:site_name" content="tokens">',
            '<meta property="og:title"',
            '<meta property="og:description"',
            f'<meta property="og:url" content="{self.builder.DEMO_URL}">',
            f'<meta property="og:image" content="{self.builder.DEMO_IMAGE_URL}">',
            '<meta property="og:image:width" content="2880">',
            '<meta property="og:image:height" content="1800">',
            '<meta name="twitter:card" content="summary_large_image">',
            '<meta name="twitter:title"',
            '<meta name="twitter:description"',
            f'<meta name="twitter:image" content="{self.builder.DEMO_IMAGE_URL}">',
        )
        for marker in expected:
            self.assertIn(marker, html)
        for tag in ("<link", "<img", "<script"):
            self.assertNotIn(tag, self.builder.DEMO_META.lower())
        self.assertTrue((ROOT / "docs" / "assets" / "readme-preview.png").is_file())

    def test_local_dashboards_stay_free_of_public_metadata(self):
        wire = {"v": 1, "s": [], "d": {}}
        local_render = report_dashboard.render_dashboard(wire)
        local_build = report_dashboard.build_dashboard_html(
            [],
            generated_at=datetime(2026, 9, 24, tzinfo=timezone.utc),
            session_titles={},
        )
        for html in (local_render, local_build):
            self.assertNotIn("__HEAD_META__", html)
            self.assertNotIn("demo-start", html)
            self.assertNotIn("lingxi-fur.github.io", html)
            self.assertNotIn('property="og:', html)

    def test_quickstart_release_command_matches_both_readmes(self):
        command = (
            "uvx --from https://github.com/LingXi-fur/tokens/releases/download/"
            "v0.6.0/ai_cli_tokens-0.6.0-py3-none-any.whl tokens serve --open --port 0"
        )
        for locale, readme in (("", "README.md"), ("zh/", "README.zh-CN.md")):
            with self.subTest(locale=locale):
                docs = ROOT / "docs" / locale
                page = (docs / "getting-started.html").read_text(encoding="utf-8")
                text = (ROOT / readme).read_text(encoding="utf-8")
                self.assertIn("<code>" + command + "</code>", page)
                self.assertIn('id="preview-docs"', page)
                self.assertIn("python3 scripts/build_docs_demo.py", page)
                self.assertIn("v0.6.0", (docs / "index.html").read_text(encoding="utf-8"))
                self.assertIn("v0.6.0", page.split('id="release-wheel"')[1].split("<pre>")[0])
                self.assertIn("pipx install " + command.split()[2] + "\n", text)
                self.assertNotIn("codex/tokens-040-candidate", text)
                self.assertIn("releases/tag/v0.6.0", page)
                self.assertIn("ai_cli_tokens-0.6.0-py3-none-any.whl", page.split('id="release-wheel"')[1])
                quick = "uvx --from ai-cli-tokens tokens serve --open --port 0"
                self.assertIn(quick, text.split("readme-preview.png")[0])
                self.assertIn(quick, page.split('id="quickstart"')[1].split("</section>")[0])
                self.assertIn(command, text)
                self.assertIn("https://pypi.org/project/ai-cli-tokens/", page)
                self.assertIn(f"/tokens/{locale}getting-started.html#quickstart", text)
                self.assertIn('href="getting-started.html#quickstart"',
                              (docs / "index.html").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
