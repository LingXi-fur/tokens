from tests import _hermetic  # noqa: F401
import contextlib
import errno
import io
import json
import os
import re
import sqlite3
import subprocess
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"

import sys
sys.path.insert(0, str(SRC))

from tokens_cli import __version__, alerts, cli, config, doctor, line, outcomes, quota, readers


class ConfigDoctorTests(unittest.TestCase):
    def setUp(self):
        self.output = config.OUT_DIR
        self.summary = config.SESSION_SUMMARY_FILE
        self.timezone = config.TZ

    def tearDown(self):
        config.OUT_DIR = self.output
        config.SESSION_SUMMARY_FILE = self.summary
        config.TZ = self.timezone

    def test_package_version_matches_project_metadata(self):
        pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        match = re.search(r'^version\s*=\s*"([^"]+)"', pyproject, re.MULTILINE)
        self.assertIsNotNone(match)
        self.assertEqual(match.group(1), __version__)

    def test_default_output_is_current_working_directory_not_package(self):
        package_dir = Path(config.__file__).resolve().parent
        self.assertEqual((Path.cwd() / "out").resolve(), Path(config.OUT_DIR))
        self.assertFalse(Path(config.OUT_DIR).is_relative_to(package_dir))

    def test_system_zone_name_reads_zoneinfo_link_and_timezone_file(self):
        with mock.patch.object(config.os.path, "realpath", side_effect=[
                "/var/db/timezone/tz/2026c.1.0/zoneinfo/America/New_York",
        ]):
            self.assertEqual("America/New_York", config._system_zone_name())

        timezone_file = mock.mock_open(read_data="Europe/Berlin\n")
        with mock.patch.object(config.os.path, "realpath", return_value="/not-zoneinfo"), \
                mock.patch("builtins.open", timezone_file):
            self.assertEqual("Europe/Berlin", config._system_zone_name())

    def test_system_timezone_prefers_iana_name_and_preserves_dst(self):
        with mock.patch.dict(config.os.environ, {}, clear=True), \
                mock.patch.object(config, "_system_zone_name", return_value="America/New_York"):
            timezone_value = config._system_timezone()
        self.assertEqual("America/New_York", timezone_value.key)
        winter = datetime(2026, 1, 1, 12, tzinfo=timezone_value).utcoffset()
        summer = datetime(2026, 7, 1, 12, tzinfo=timezone_value).utcoffset()
        self.assertNotEqual(winter, summer)

    def test_system_timezone_falls_back_to_dynamic_local_rules(self):
        with mock.patch.dict(config.os.environ, {}, clear=True), \
                mock.patch.object(config, "_system_zone_name", return_value=None):
            self.assertIs(config._SYSTEM_LOCAL_TIMEZONE, config._system_timezone())

    @unittest.skipUnless(hasattr(time, "tzset"), "requires time.tzset")
    def test_dynamic_local_timezone_preserves_dst_and_utc_conversion(self):
        original = os.environ.get("TZ")
        try:
            os.environ["TZ"] = "America/New_York"
            time.tzset()
            timezone_value = config._SystemLocalTimezone()
            winter = datetime(2026, 1, 1, 12, tzinfo=timezone_value)
            summer = datetime(2026, 7, 1, 12, tzinfo=timezone_value)
            self.assertNotEqual(winter.utcoffset(), summer.utcoffset())
            converted = datetime(2026, 7, 1, 16, tzinfo=timezone.utc).astimezone(timezone_value)
            self.assertEqual((2026, 7, 1, 12), (
                converted.year, converted.month, converted.day, converted.hour,
            ))
        finally:
            if original is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = original
            time.tzset()

    def test_set_output_dir_updates_summary_sidecar(self):
        with tempfile.TemporaryDirectory() as tmp:
            config.set_output_dir(Path(tmp) / "reports")
            self.assertEqual((Path(tmp) / "reports").resolve(), Path(config.OUT_DIR).resolve())
            self.assertEqual(Path(config.OUT_DIR) / "session_summaries.json", Path(config.SESSION_SUMMARY_FILE))

    def test_set_timezone_accepts_iana_and_rejects_unknown(self):
        config.set_timezone("UTC")
        self.assertEqual("UTC", config.timezone_name())
        with self.assertRaises(ValueError):
            config.set_timezone("Mars/Olympus")

    def test_doctor_counts_candidates_without_parsing_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "one.jsonl"
            log.write_text("private message content", encoding="utf-8")
            source_map = {"claude": (mock.Mock(return_value=[str(log)]), mock.Mock())}
            roots = {
                "CLAUDE_PROJECTS": tmp,
                "OUT_DIR": str(Path(tmp) / "out"),
                "CACHE_FILE": str(Path(tmp) / "cache" / "records.json"),
            }
            with mock.patch.object(doctor.readers, "SOURCES", source_map), \
                    mock.patch.object(config, "CLAUDE_PROJECTS", roots["CLAUDE_PROJECTS"]), \
                    mock.patch.object(config, "OUT_DIR", roots["OUT_DIR"]), \
                    mock.patch.object(config, "CACHE_FILE", roots["CACHE_FILE"]):
                report = doctor.collect(["claude"])
            self.assertEqual(1, report["sources"][0]["files"])
            self.assertEqual(1, report["sources"][0]["readable"])
            source_map["claude"][1].assert_not_called()


ROUTER_JS = """module.exports = async function router(req, config) {
  const model = req.body.model || '';
  if (model.includes('opus')) {
    return 'zhipu,glm-5.3';
  }
  if (model.includes('sonnet')) {
    return 'zhipu,glm-5.3-flash';
  }
}
"""

NATIVE_MID = "msg_01AbCdEfGhIjKlMnOpQrStUv"
NATIVE_REQUEST = "req_011CVsyntheticRequest01"


def _event(model, *, request_id=None, mid=NATIVE_MID,
           timestamp="2026-11-10T02:00:00Z", tokens=10):
    """Synthetic Claude assistant event; no real log content is involved."""
    event = {
        "type": "assistant",
        "timestamp": timestamp,
        "sessionId": "synthetic-session",
        "cwd": "/synthetic/private-project",
        "message": {
            "model": model,
            "usage": {
                "input_tokens": tokens,
                "output_tokens": 3,
                "cache_read_input_tokens": 2,
                "cache_creation_input_tokens": 1,
            },
        },
    }
    if mid is not None:
        event["message"]["id"] = mid
    if request_id is not None:
        event["requestId"] = request_id
    return event


def _record(request, model, day, tokens):
    """Minimal reader-shaped record for grouping/filter tests."""
    return {
        "source": "claude",
        "request_model": request,
        "model": model,
        "date": day,
        "total": tokens,
    }


class DoctorModelsTests(unittest.TestCase):
    def setUp(self):
        self.router_cache = readers._ccr_rules_cache
        readers._ccr_rules_cache = ("", [])

    def tearDown(self):
        readers._ccr_rules_cache = self.router_cache

    def _router_at(self, tmp, text=ROUTER_JS):
        path = Path(tmp) / "custom-router.js"
        path.write_text(text, encoding="utf-8")
        return mock.patch.object(readers.config, "CCR_ROUTER_FILE", str(path))

    def _parse(self, event):
        parsed = readers._claude_event_record(event)
        self.assertIsNotNone(parsed)
        return parsed[0]

    def _collect(self, records, **kwargs):
        with mock.patch.object(doctor.readers, "read_all", return_value=records) as read_all:
            report = doctor.collect_models(**kwargs)
        return report, read_all

    def test_four_bases_from_synthetic_records(self):
        hex_alias = "anthropic/claude-ccr-h" + "zhipu/glm-5.3-flash".encode().hex()
        with tempfile.TemporaryDirectory() as tmp, self._router_at(tmp):
            records = [
                # Native Anthropic evidence wins over the current router rule.
                self._parse(_event("claude-opus-5-5", request_id=NATIVE_REQUEST)),
                # CCR hex alias decodes independently of router rules.
                self._parse(_event(hex_alias, mid=None)),
                # Backend name logged as-is.
                self._parse(_event("glm-5.3", mid=None)),
                # Tier alias without native evidence follows the router rule.
                self._parse(_event("claude-opus-5", mid=None)),
                # Non-Claude sources are ignored even when requested.
                {"source": "gemini", "model": "gem", "date": "2026-11-10", "total": 99},
            ]
            report, read_all = self._collect(records, sources=["claude"])

        bases = {(row["request"], row["model"]): row["basis"] for row in report["groups"]}
        self.assertEqual("native_direct", bases[("claude-opus-5-5", "claude-opus-5.5")])
        self.assertEqual("hex_alias", bases[(hex_alias, "glm-5.3-flash")])
        self.assertEqual("logged", bases[("glm-5.3", "glm-5.3")])
        self.assertEqual("router_rule", bases[("claude-opus-5", "glm-5.3")])
        self.assertNotIn("gemini", {row["model"] for row in report["groups"]})
        self.assertEqual(4, report["totals"]["groups"])
        self.assertEqual(4, report["totals"]["records"])
        self.assertEqual(64, report["totals"]["tokens"])
        read_all.assert_called_once_with(sources=["claude"], use_cache=True)
        self.assertTrue(report["router"]["exists"])
        self.assertEqual([["opus", "glm-5.3"], ["sonnet", "glm-5.3-flash"]],
                         report["router"]["rules"])

    def test_basis_precedence_follows_documented_order(self):
        hex_alias = "anthropic/claude-ccr-h0a"
        self.assertEqual("hex_alias", doctor._basis(hex_alias, hex_alias))
        self.assertEqual("logged", doctor._basis("glm-5.3", "glm-5.3"))
        self.assertEqual("native_direct",
                         doctor._basis("claude-opus-5-5", "claude-opus-5.5"))
        self.assertEqual("router_rule", doctor._basis("claude-opus-5", "glm-5.3"))

    def test_missing_router_is_reported_without_rules(self):
        records = [_record("glm-5.3", "glm-5.3", "2026-11-10", 7)]
        with tempfile.TemporaryDirectory() as tmp:
            missing = str(Path(tmp) / "missing-router.js")
            with mock.patch.object(readers.config, "CCR_ROUTER_FILE", missing):
                report, _ = self._collect(records)
                stdout = io.StringIO()
                with mock.patch("sys.stdout", stdout):
                    doctor.print_models(report)
        self.assertFalse(report["router"]["exists"])
        self.assertEqual([], report["router"]["rules"])
        self.assertEqual(missing, report["router"]["path"])
        self.assertIn(missing, stdout.getvalue())
        self.assertIn("not found", stdout.getvalue())

    def test_json_shape_is_stable(self):
        records = [_record("claude-opus-5-5", "claude-opus-5.5", "2026-11-10", 12)]
        with tempfile.TemporaryDirectory() as tmp:
            missing = str(Path(tmp) / "missing-router.js")
            with mock.patch.object(readers.config, "CCR_ROUTER_FILE", missing):
                report, _ = self._collect(records, sources=["claude"],
                                          since="2026-11-10",
                                          until="2026-11-10")
        payload = json.loads(json.dumps(report))
        legacy_top = {"timezone", "since", "until", "sources", "router",
                      "totals", "groups"}
        self.assertTrue(legacy_top <= set(payload))
        self.assertEqual(legacy_top | {"source_totals"}, set(payload))
        self.assertEqual({"path", "exists", "rules"}, set(payload["router"]))
        self.assertEqual({"groups", "records", "tokens"}, set(payload["totals"]))
        legacy_group = {"request", "model", "basis", "records", "tokens",
                        "first", "last"}
        self.assertTrue(legacy_group <= set(payload["groups"][0]))
        self.assertEqual(legacy_group | {"source"}, set(payload["groups"][0]))
        self.assertEqual("claude", payload["groups"][0]["source"])
        self.assertEqual("2026-11-10", payload["since"])
        self.assertEqual("2026-11-10", payload["until"])
        self.assertEqual(12, payload["groups"][0]["tokens"])

    def test_models_timezone_reads_config_tz_not_a_hardcoded_value(self):
        records = [_record("glm-5.3", "glm-5.3", "2026-11-10", 7)]
        for zone in ("Asia/Shanghai", "UTC"):
            with self.subTest(zone=zone), \
                    mock.patch.object(readers.config, "TZ", ZoneInfo(zone)):
                report, _ = self._collect(records)
                stdout = io.StringIO()
                with mock.patch("sys.stdout", stdout):
                    doctor.print_models(report, lang="en")
            self.assertEqual(zone, report["timezone"])
            self.assertIn(zone, stdout.getvalue())

    def test_since_and_until_filter_records(self):
        records = [
            _record("glm-5.3", "glm-5.3", "2026-11-09", 1),
            _record("glm-5.3", "glm-5.3", "2026-11-10", 2),
            _record("glm-5.3", "glm-5.3", "2026-11-11", 4),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            missing = str(Path(tmp) / "missing-router.js")
            with mock.patch.object(readers.config, "CCR_ROUTER_FILE", missing):
                today, _ = self._collect(records, since="2026-11-10",
                                         until="2026-11-10")
                open_ended, _ = self._collect(records, since="2026-11-10")
                all_dates, _ = self._collect(records)
        self.assertEqual(1, today["totals"]["records"])
        self.assertEqual(2, today["totals"]["tokens"])
        self.assertEqual(("2026-11-10", "2026-11-10"),
                         (today["groups"][0]["first"], today["groups"][0]["last"]))
        self.assertEqual(6, open_ended["totals"]["tokens"])
        self.assertEqual(("2026-11-10", "2026-11-11"),
                         (open_ended["groups"][0]["first"], open_ended["groups"][0]["last"]))
        self.assertEqual(7, all_dates["totals"]["tokens"])
        self.assertEqual(("2026-11-09", "2026-11-11"),
                         (all_dates["groups"][0]["first"], all_dates["groups"][0]["last"]))

    def test_output_never_contains_cwd_session_or_project(self):
        with tempfile.TemporaryDirectory() as tmp, self._router_at(tmp):
            record = self._parse(_event("claude-opus-5-5", request_id=NATIVE_REQUEST))
        self.assertEqual("/synthetic/private-project", record["cwd"])
        self.assertEqual("synthetic-session", record["session"])
        report, _ = self._collect([record])
        stdout = io.StringIO()
        with mock.patch("sys.stdout", stdout):
            doctor.print_models(report, lang="en")
        text = stdout.getvalue()
        self.assertIn("claude-opus-5-5 → claude-opus-5.5", text)
        self.assertIn("native_direct", text)
        self.assertIn("request → model", text)
        for private in ("/synthetic/private-project", "synthetic-session", "private-project"):
            self.assertNotIn(private, text)
            self.assertNotIn(private, json.dumps(report))

    def test_chinese_output_follows_lang(self):
        records = [_record("glm-5.3", "glm-5.3", "2026-11-10", 7)]
        report, _ = self._collect(records)
        stdout = io.StringIO()
        with mock.patch("sys.stdout", stdout):
            doctor.print_models(report, lang="zh")
        text = stdout.getvalue()
        self.assertIn("依据", text)
        self.assertIn("记录", text)
        self.assertIn("glm-5.3", text)

    def test_cli_models_json_forwards_filters_and_cache(self):
        report = {
            "timezone": "UTC", "since": "2026-11-10", "until": None,
            "sources": ["claude"],
            "router": {"path": "/synthetic/router.js", "exists": False, "rules": []},
            "totals": {"groups": 0, "records": 0, "tokens": 0},
            "groups": [],
        }
        stdout = io.StringIO()
        with mock.patch("tokens_cli.cli.doctor.collect_models", return_value=report) as collect, \
                mock.patch("tokens_cli.cli.doctor.collect") as env_collect, \
                mock.patch("sys.stdout", stdout):
            result = cli.main(["doctor", "--models", "--json",
                               "--since", "2026-11-10", "--no-cache"])
        self.assertEqual(0, result)
        env_collect.assert_not_called()
        self.assertEqual("2026-11-10", collect.call_args.kwargs["since"])
        self.assertIsNone(collect.call_args.kwargs["until"])
        self.assertFalse(collect.call_args.kwargs["use_cache"])
        self.assertEqual([], json.loads(stdout.getvalue())["groups"])

    def test_doctor_json_without_models_is_allowed(self):
        stdout = io.StringIO()
        with mock.patch("tokens_cli.cli.doctor.collect", return_value={"sources": []}), \
                mock.patch("tokens_cli.cli.readers.read_all", return_value=[]), \
                mock.patch("tokens_cli.cli.doctor.collect_pricing_coverage",
                           return_value={"totals": {"tokens": 0}}), \
                mock.patch("sys.stdout", stdout):
            result = cli.main(["doctor", "--json", "--source", "claude"])
        self.assertEqual(0, result)
        payload = json.loads(stdout.getvalue())
        self.assertIn("pricing_coverage", payload)
        self.assertIn("attribution_coverage", payload)

    def test_json_still_requires_a_supporting_mode(self):
        with mock.patch("sys.stderr", io.StringIO()):
            with self.assertRaises(SystemExit) as caught:
                cli.main(["day", "--json"])
        self.assertEqual(2, caught.exception.code)



class ProjectRootsConfigTests(unittest.TestCase):
    def test_unset_means_no_roots(self):
        with mock.patch.dict(os.environ, {"TOKENS_PROJECT_ROOTS": ""}):
            self.assertEqual([], config.project_roots())
            self.assertEqual("", config.project_roots_signature())

    def test_relative_missing_and_duplicate_entries_are_ignored(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = os.path.join(tmp, "code")
            os.makedirs(root)
            raw = os.pathsep.join([
                root,
                "relative/dir",
                os.path.join(tmp, "missing"),
                root + os.sep,
            ])
            with mock.patch.dict(os.environ, {"TOKENS_PROJECT_ROOTS": raw}):
                self.assertEqual([os.path.realpath(root)], config.project_roots())
                self.assertEqual(os.path.realpath(root),
                                 config.project_roots_signature())

    def test_signature_tracks_the_configured_value(self):
        with tempfile.TemporaryDirectory() as tmp:
            first = os.path.join(tmp, "first")
            second = os.path.join(tmp, "second")
            os.makedirs(first)
            os.makedirs(second)
            with mock.patch.dict(os.environ, {"TOKENS_PROJECT_ROOTS": first}):
                first_sig = config.project_roots_signature()
            with mock.patch.dict(os.environ, {"TOKENS_PROJECT_ROOTS": second}):
                second_sig = config.project_roots_signature()
            self.assertNotEqual(first_sig, second_sig)


class DoctorProjectRootsTests(unittest.TestCase):
    def _doctor_text(self) -> str:
        report = doctor.collect(sources=[])
        out = io.StringIO()
        with mock.patch("sys.stdout", out):
            doctor.print_report(report)
        return out.getvalue()

    def test_print_report_shows_effective_roots(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = os.path.join(tmp, "code")
            os.makedirs(root)
            with mock.patch.dict(os.environ, {"TOKENS_PROJECT_ROOTS": root}):
                text = self._doctor_text()
            self.assertIn("Project roots:", text)
            self.assertIn(os.path.realpath(root), text)

    def test_print_report_says_none_when_unset(self):
        with mock.patch.dict(os.environ, {"TOKENS_PROJECT_ROOTS": ""}):
            text = self._doctor_text()
        self.assertIn("Project roots: (none)", text)

    def test_print_report_shows_spend_alerts_status_and_thresholds(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            report_off = doctor.collect(sources=[])
            self.assertFalse(report_off["alerts"]["enabled"])
            json.dumps(report_off)
            out = io.StringIO()
            with mock.patch("sys.stdout", out):
                doctor.print_report(report_off)
            self.assertIn("Alerts:   off (set TOKENS_ALERTS=1 to enable)", out.getvalue())

        with mock.patch.dict(os.environ, {
            alerts.ALERTS_ENV: "1",
            alerts.ABSOLUTE_ENV: "12.5",
        }, clear=True):
            report_on = doctor.collect(sources=[])
            self.assertTrue(report_on["alerts"]["enabled"])
            self.assertEqual(12.5, report_on["alerts"]["absolute_usd"])
            json.dumps(report_on)
            out = io.StringIO()
            with mock.patch("sys.stdout", out):
                doctor.print_report(report_on)
            text = out.getvalue()
            self.assertIn("Alerts:   on", text)
            self.assertIn("absolute $12.50", text)
            self.assertIn("P99 x3 over 14d", text)
            self.assertIn("minimum $2.00", text)

ATTR_NOW = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
ATTR_PRICED_MODEL = "claude-sonnet-5.5"
ATTR_SYNTH_RATES = {
    "model-a": [Decimal("1"), Decimal("2"), Decimal("0"), Decimal("0"), Decimal("0")],
    "model-b": [Decimal("10"), Decimal("20"), Decimal("0"), Decimal("0"), Decimal("0")],
    "model-c": [Decimal("5"), Decimal("10"), Decimal("0"), Decimal("0"), Decimal("0")],
    "model-d": [Decimal("0.5"), Decimal("1"), Decimal("0"), Decimal("0"), Decimal("0")],
}


def _attr_git(repo, *args):
    env = dict(os.environ)
    env.setdefault("GIT_AUTHOR_EMAIL", "synthetic@example.com")
    env.setdefault("GIT_AUTHOR_NAME", "Synthetic")
    env.setdefault("GIT_COMMITTER_EMAIL", "synthetic@example.com")
    env.setdefault("GIT_COMMITTER_NAME", "Synthetic")
    subprocess.run(["git", "-C", str(repo), *args], env=env,
                   capture_output=True, check=True)


def _attr_init_repo(path):
    path = Path(path)
    path.mkdir(parents=True, exist_ok=True)
    _attr_git(path, "init", "-q")
    _attr_git(path, "config", "user.email", "synthetic@example.com")
    _attr_git(path, "config", "user.name", "Synthetic")
    (path / "README.md").write_text("synthetic\n", encoding="utf-8")
    _attr_git(path, "add", "-A")
    _attr_git(path, "commit", "-q", "-m", "init")
    return path


def _attr_record(source, sid, cwd, model="model-a", day="2026-12-05",
                 parts=(1_000_000, 0, 0, 0, 0), native_session=None):
    total = sum(parts)
    rec = {
        "source": source,
        "ts": f"{day}T10:00:00Z",
        "date": day,
        "model": model,
        "input": parts[0],
        "output": parts[1],
        "cache_read": parts[2],
        "cache_write": parts[3],
        "total": total,
        "session": sid,
        "cwd": cwd,
        "billing": {
            "v": 1,
            "uncertain": False,
            "parts": list(parts),
        },
    }
    if native_session is not None:
        rec["native_session"] = native_session
    return rec


class DoctorAttributionCoverageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        for patch in (
            mock.patch.object(config, "TZ", ZoneInfo("UTC")),
            mock.patch.object(outcomes, "_REPO_CACHE", {}),
            mock.patch.object(outcomes, "_OPENCODE_REPO_CACHE", {}),
            mock.patch.object(config, "OPENCODE_DB", str(self.root / "no-opencode.db")),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def _collect(self, records, rates=None, **kwargs):
        rates = ATTR_SYNTH_RATES if rates is None else rates
        with mock.patch.object(doctor.outcomes, "_reference_rates", return_value=rates):
            return doctor.collect_attribution_coverage(
                records=records, now=ATTR_NOW, use_cache=False, **kwargs,
            )

    def test_three_categories_and_ratios_are_exact(self):
        repo = _attr_init_repo(self.root / "git-proj")
        plain = self.root / "plain-proj"
        plain.mkdir()
        records = [
            _attr_record("claude", "c1", str(repo), model="model-a", parts=(300_000, 0, 0, 0, 0)),
            _attr_record("claude", "c2", str(plain), model="model-a", parts=(100_000, 0, 0, 0, 0)),
            _attr_record("antigravity", "a1", str(repo), model="model-a", parts=(200_000, 0, 0, 0, 0)),
            _attr_record("antigravity", "a2", str(plain), model="model-a", parts=(300_000, 0, 0, 0, 0)),
            _attr_record("antigravity", "a3", None, model="model-b", parts=(250_000, 0, 0, 0, 0)),
            _attr_record("antigravity", "a4", None, model="model-c", parts=(250_000, 0, 0, 0, 0)),
            _attr_record("antigravity", "a-old", None, model="model-b", day="2026-11-10",
                         parts=(999_000, 0, 0, 0, 0)),
        ]
        report = self._collect(records, sources=["claude", "antigravity"])
        self.assertEqual(("2026-11-11", "2026-12-10"), (report["since"], report["until"]))
        by_src = {row["source"]: row for row in report["sources"]}

        claude = by_src["claude"]
        self.assertEqual(2, claude["sessions"])
        self.assertEqual(400_000, claude["tokens"])
        self.assertAlmostEqual(0.40, claude["cost"], places=2)
        self.assertEqual({"sessions": 1, "tokens": 300_000, "cost": 0.3}, claude["in_repo"])
        self.assertEqual({"sessions": 1, "tokens": 100_000, "cost": 0.1}, claude["cwd_only"])
        self.assertEqual({"sessions": 0, "tokens": 0, "cost": 0.0}, claude["no_cwd"])
        self.assertEqual({"sessions": 0, "tokens": 0, "cost": 0.0}, claude["undetermined"])
        self.assertAlmostEqual(1.0, claude["attributed_ratio"], places=6)
        self.assertAlmostEqual(1.0, claude["attributed_session_ratio"], places=6)
        self.assertAlmostEqual(1.0, claude["attributed_cost_ratio"], places=6)

        ag = by_src["antigravity"]
        self.assertEqual(4, ag["sessions"])
        self.assertEqual(1_000_000, ag["tokens"])
        self.assertEqual(1, ag["in_repo"]["sessions"])
        self.assertEqual(1, ag["cwd_only"]["sessions"])
        self.assertEqual(2, ag["no_cwd"]["sessions"])
        self.assertEqual(500_000, ag["attributed"]["tokens"])
        self.assertAlmostEqual(0.5, ag["attributed_ratio"], places=6)
        self.assertAlmostEqual(0.5, ag["attributed_session_ratio"], places=6)
        self.assertAlmostEqual(0.50 / 4.25, ag["attributed_cost_ratio"], places=6)

        self.assertEqual({}, report["undetermined_reasons"])
        self.assertEqual(["model-b", "model-c"], [m["model"] for m in report["no_cwd_models"]])

    def test_top_three_no_cwd_models_ranked_by_spend(self):
        records = [
            _attr_record("antigravity", "s1", None, model="model-d", parts=(1_000_000, 0, 0, 0, 0)),
            _attr_record("antigravity", "s2", None, model="model-a", parts=(1_000_000, 0, 0, 0, 0)),
            _attr_record("antigravity", "s3", None, model="model-c", parts=(1_000_000, 0, 0, 0, 0)),
            _attr_record("antigravity", "s4", None, model="model-b", parts=(1_000_000, 0, 0, 0, 0)),
        ]
        report = self._collect(records, sources=["antigravity"])
        self.assertEqual(4, report["no_cwd_model_count"])
        self.assertEqual(3, len(report["no_cwd_models"]))
        self.assertEqual(["model-b", "model-c", "model-a"],
                         [row["model"] for row in report["no_cwd_models"]])
        self.assertEqual([10.0, 5.0, 1.0],
                         [row["cost"] for row in report["no_cwd_models"]])

    def test_sessionless_codex_records_are_counted_under_no_cwd(self):
        records = [
            _attr_record("codex", None, None, model="model-b", parts=(500_000, 0, 0, 0, 0),
                         native_session="codex-ses-1"),
            _attr_record("codex", None, None, model="model-b", parts=(500_000, 0, 0, 0, 0),
                         native_session="codex-ses-1"),
            _attr_record("codex", None, None, model="model-a", parts=(1_000_000, 0, 0, 0, 0),
                         native_session="codex-ses-2"),
        ]
        report = self._collect(records, sources=["codex"])
        self.assertEqual(1, len(report["sources"]))
        row = report["sources"][0]
        self.assertEqual("codex", row["source"])
        self.assertEqual(2, row["sessions"])
        self.assertEqual(2_000_000, row["tokens"])
        self.assertEqual(2, row["no_cwd"]["sessions"])
        self.assertAlmostEqual(0.0, row["attributed_ratio"], places=6)
        self.assertEqual(["model-b", "model-a"], [m["model"] for m in report["no_cwd_models"]])

    def test_matches_outcomes_repo_resolution_including_worktree_and_opencode_db(self):
        repo = _attr_init_repo(self.root / "main-repo")
        worktree = self.root / "wt-branch"
        _attr_git(repo, "worktree", "add", "-q", str(worktree))
        plain = self.root / "non-git"
        plain.mkdir()
        deleted_wt = self.root / "deleted-wt"

        db = self.root / "opencode.db"
        con = sqlite3.connect(db)
        try:
            con.executescript("""
                CREATE TABLE project (id TEXT PRIMARY KEY, worktree TEXT NOT NULL);
                CREATE TABLE worktree (project_id TEXT NOT NULL, directory TEXT NOT NULL,
                                       strategy TEXT, time_created INTEGER NOT NULL);
                CREATE TABLE session_v2 (id TEXT PRIMARY KEY, project_id TEXT NOT NULL,
                                         directory TEXT NOT NULL);
            """)
            con.execute("INSERT INTO project VALUES ('p1', ?)", (str(repo),))
            con.execute("INSERT INTO worktree VALUES ('p1', ?, 'git', 1)", (str(deleted_wt),))
            con.execute("INSERT INTO session_v2 VALUES ('oc-gone', 'p1', ?)", (str(deleted_wt),))
            con.execute("INSERT INTO session_v2 VALUES ('oc-nocwd', 'p1', ?)", (str(deleted_wt),))
            con.commit()
        finally:
            con.close()

        records = [
            _attr_record("claude", "s-main", str(repo), model=ATTR_PRICED_MODEL),
            _attr_record("claude", "s-wt", str(worktree), model=ATTR_PRICED_MODEL),
            _attr_record("claude", "s-plain", str(plain), model=ATTR_PRICED_MODEL),
            _attr_record("claude", "s-none", None, model=ATTR_PRICED_MODEL),
            _attr_record("opencode", "oc-gone", str(deleted_wt), model=ATTR_PRICED_MODEL),
            _attr_record("opencode", "oc-nocwd", None, model=ATTR_PRICED_MODEL),
        ]
        with mock.patch.object(config, "OPENCODE_DB", str(db)):
            outcomes_block = outcomes.build_outcomes(
                records, since="2026-11-11", until="2026-12-10", now=ATTR_NOW,
            )
            outcomes._REPO_CACHE.clear()
            outcomes._OPENCODE_REPO_CACHE.clear()
            attr = doctor.collect_attribution_coverage(
                records=records, sources=["claude", "opencode"], now=ATTR_NOW, use_cache=False,
            )

        outcomes_in_repo = sum(p["sessions"] for p in outcomes_block["projects"] if p["repo"])
        outcomes_cwd_only = sum(
            p["sessions"] for p in outcomes_block["projects"]
            if not p["repo"] and p["project"] != outcomes.NO_CWD_LABEL
        )
        outcomes_no_cwd = sum(
            p["sessions"] for p in outcomes_block["projects"]
            if p["project"] == outcomes.NO_CWD_LABEL
        )
        self.assertEqual(4, outcomes_in_repo)
        self.assertEqual(1, outcomes_cwd_only)
        self.assertEqual(1, outcomes_no_cwd)
        self.assertEqual(outcomes_in_repo, attr["totals"]["in_repo"]["sessions"])
        self.assertEqual(outcomes_cwd_only, attr["totals"]["cwd_only"]["sessions"])
        self.assertEqual(outcomes_no_cwd, attr["totals"]["no_cwd"]["sessions"])
        self.assertEqual(0, attr["totals"]["undetermined"]["sessions"])

    def test_repo_timeout_marks_undetermined_without_hanging(self):
        dir_ok = _attr_init_repo(self.root / "ok-dir")
        dir_slow = self.root / "slow-dir"
        dir_slow.mkdir()
        records = [
            _attr_record("claude", "s-ok", str(dir_ok), parts=(500_000, 0, 0, 0, 0)),
            _attr_record("claude", "s-slow", str(dir_slow), parts=(500_000, 0, 0, 0, 0)),
        ]
        real_repo_root = outcomes._repo_root

        def flaky(cwd, session=None, _tool_lookup=True):
            if cwd == str(dir_slow):
                raise subprocess.TimeoutExpired(cmd=["git"], timeout=15)
            return real_repo_root(cwd, session=session, _tool_lookup=_tool_lookup)

        with mock.patch.object(outcomes, "repo_root", side_effect=flaky):
            report = self._collect(records, sources=["claude"])
        claude = report["sources"][0]
        self.assertEqual(1, claude["in_repo"]["sessions"])
        self.assertEqual(1, claude["undetermined"]["sessions"])
        self.assertEqual(500_000, claude["undetermined"]["tokens"])
        self.assertAlmostEqual(0.5, claude["attributed_ratio"], places=6)
        self.assertEqual({"repo_timeout": 1}, report["undetermined_reasons"])

        outcomes._REPO_CACHE.clear()
        with mock.patch.object(outcomes, "repo_root",
                               side_effect=AssertionError("must not call past deadline")):
            expired = self._collect(records, sources=["claude"], repo_timeout=0.0)
        self.assertEqual(2, expired["totals"]["undetermined"]["sessions"])
        self.assertEqual({"repo_timeout": 2}, expired["undetermined_reasons"])

    def test_repo_budget_cap_marks_excess_undetermined_and_reuses_cache(self):
        dirs = [_attr_init_repo(self.root / f"repo-{idx}") for idx in range(4)]
        records = [
            _attr_record("claude", f"s-{idx}", str(d), parts=((4 - idx) * 100_000, 0, 0, 0, 0))
            for idx, d in enumerate(dirs)
        ]
        calls = []
        real_repo_root = outcomes._repo_root

        def counting(cwd, session=None, _tool_lookup=True):
            calls.append(cwd)
            return real_repo_root(cwd, session=session, _tool_lookup=_tool_lookup)

        with mock.patch.object(outcomes, "repo_root", side_effect=counting):
            report = self._collect(records, sources=["claude"], repo_budget=2)

        self.assertEqual(2, len(calls))
        self.assertEqual(2, report["totals"]["in_repo"]["sessions"])
        self.assertEqual(2, report["totals"]["undetermined"]["sessions"])
        self.assertEqual({"repo_budget_exceeded": 2}, report["undetermined_reasons"])

        report_cached = self._collect(records, sources=["claude"], repo_budget=0)
        self.assertEqual(2, report_cached["totals"]["in_repo"]["sessions"])
        self.assertEqual(2, report_cached["totals"]["undetermined"]["sessions"])

    def test_empty_records_do_not_error_and_print_cleanly(self):
        report = self._collect([], sources=["claude", "antigravity"])
        self.assertEqual(0, report["totals"]["sessions"])
        self.assertEqual(0, report["totals"]["tokens"])
        self.assertEqual(0.0, report["totals"]["cost"])
        self.assertEqual(1.0, report["totals"]["attributed_ratio"])
        self.assertIsNone(report["totals"]["attributed_cost_ratio"])
        self.assertEqual([], report["sources"])
        self.assertEqual([], report["no_cwd_models"])
        self.assertEqual({}, report["undetermined_reasons"])

        for lang, marker in (("en", "no usage in this window"), ("zh", "该窗口内没有用量")):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                doctor.print_attribution_coverage(report, lang=lang)
            self.assertIn(marker, buf.getvalue())

    def test_text_output_bilingual_and_privacy_safe(self):
        repo = _attr_init_repo(self.root / "secret-repo-name")
        plain = self.root / "secret-plain-dir"
        plain.mkdir()
        records = [
            _attr_record("antigravity", "secret-sid-1", str(repo), model="model-a"),
            _attr_record("antigravity", "secret-sid-2", str(plain), model="model-a"),
            _attr_record("antigravity", "secret-sid-3", None, model="model-b"),
        ]
        report = self._collect(records, sources=["antigravity"])

        en_buf, zh_buf = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(en_buf):
            doctor.print_attribution_coverage(report, lang="en")
        with contextlib.redirect_stdout(zh_buf):
            doctor.print_attribution_coverage(report, lang="zh")

        en_text, zh_text = en_buf.getvalue(), zh_buf.getvalue()
        for expected in ("Attribution coverage", "in git repo", "cwd only", "no cwd",
                         "Top no-cwd models", "model-b", "TOKENS_PROJECT_ROOTS"):
            self.assertIn(expected, en_text)
        for expected in ("归属覆盖", "git 仓库", "非仓库有 cwd", "无 cwd",
                         "无 cwd 花费最多的模型", "model-b", "TOKENS_PROJECT_ROOTS"):
            self.assertIn(expected, zh_text)

        raw_json = json.dumps(report, ensure_ascii=False)
        for private in ("secret-repo-name", "secret-plain-dir", "secret-sid-1",
                        "secret-sid-2", "secret-sid-3"):
            self.assertNotIn(private, en_text)
            self.assertNotIn(private, zh_text)
            self.assertNotIn(private, raw_json)

    def test_cli_doctor_json_adds_attribution_coverage_without_altering_existing_keys(self):
        repo = _attr_init_repo(self.root / "proj")
        records = [
            _attr_record("claude", "s1", str(repo), model=ATTR_PRICED_MODEL),
            _attr_record("claude", "s2", None, model=ATTR_PRICED_MODEL),
        ]
        stdout = io.StringIO()
        with mock.patch("tokens_cli.cli.doctor.collect", return_value={"sources": [], "timezone": "UTC"}), \
                mock.patch("tokens_cli.cli.readers.read_all", return_value=records) as read_all, \
                mock.patch("sys.stdout", stdout):
            rc = cli.main(["doctor", "--json", "--source", "claude"])
        self.assertEqual(0, rc)
        read_all.assert_called_once()
        payload = json.loads(stdout.getvalue())
        self.assertIn("sources", payload)
        self.assertIn("timezone", payload)
        self.assertIn("pricing_coverage", payload)
        self.assertIn("attribution_coverage", payload)
        self.assertEqual(
            {"days", "since", "until", "timezone", "totals", "sources",
             "unpriced_model_count", "unpriced_models"},
            set(payload["pricing_coverage"]),
        )
        attr = payload["attribution_coverage"]
        self.assertEqual(
            {"days", "since", "until", "timezone", "totals", "sources",
             "no_cwd_model_count", "no_cwd_models", "undetermined_reasons"},
            set(attr),
        )
        self.assertEqual(
            (payload["pricing_coverage"]["since"], payload["pricing_coverage"]["until"]),
            (attr["since"], attr["until"]),
        )

    def test_cli_doctor_text_prints_attribution_after_pricing(self):
        repo = _attr_init_repo(self.root / "proj")
        records = [_attr_record("claude", "s1", str(repo), model=ATTR_PRICED_MODEL)]
        stdout = io.StringIO()
        with mock.patch("tokens_cli.cli.doctor.collect",
                        return_value={"timezone": "UTC", "output": "/tmp/out",
                                      "output_parent_writable": True,
                                      "cache": "/tmp/cache", "cache_parent_writable": True,
                                      "sources": [], "discovery": []}), \
                mock.patch("tokens_cli.cli.readers.read_all", return_value=records), \
                mock.patch("sys.stdout", stdout):
            rc = cli.main(["doctor", "--source", "claude", "--lang", "en"])
        self.assertEqual(0, rc)
        text = stdout.getvalue()
        self.assertIn("Pricing coverage", text)
        self.assertIn("Attribution coverage", text)
        self.assertLess(text.index("Pricing coverage"), text.index("Attribution coverage"))

    def test_cli_doctor_incomplete_collection_sets_both_coverage_errors(self):
        stdout, stderr = io.StringIO(), io.StringIO()
        with mock.patch("tokens_cli.cli.doctor.collect", return_value={"sources": []}), \
                mock.patch("tokens_cli.cli.readers.read_all",
                           side_effect=readers.CollectionIncompleteError("claude", "unsafe_file")), \
                mock.patch("sys.stdout", stdout), mock.patch("sys.stderr", stderr):
            rc = cli.main(["doctor", "--json", "--source", "claude"])
        self.assertEqual(1, rc)
        payload = json.loads(stdout.getvalue())
        self.assertIsNone(payload["pricing_coverage"])
        self.assertEqual("incomplete_collection", payload["pricing_coverage_error"])
        self.assertIsNone(payload["attribution_coverage"])
        self.assertEqual("incomplete_collection", payload["attribution_coverage_error"])

    def test_docs_document_attribution_coverage_and_project_roots(self):
        en_cli = (ROOT / "docs" / "cli.html").read_text(encoding="utf-8")
        zh_cli = (ROOT / "docs" / "zh" / "cli.html").read_text(encoding="utf-8")
        for needle in ("attribution coverage", "in git repo", "cwd only", "no cwd",
                       "undetermined", "attribution_coverage", "TOKENS_PROJECT_ROOTS"):
            self.assertIn(needle, en_cli)
        for needle in ("归属覆盖", "git 仓库", "非仓库有 cwd", "无 cwd",
                       "未判定", "attribution_coverage", "TOKENS_PROJECT_ROOTS"):
            self.assertIn(needle, zh_cli)


class ClaudeQuotaSignalTests(unittest.TestCase):
    NOW = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name)
        self.claude_dir = root / ".claude"
        self.projects = self.claude_dir / "projects"
        self.projects.mkdir(parents=True)
        self.cache = root / "cache"
        self.cache.mkdir()
        self.settings = self.claude_dir / "settings.json"
        self.patches = mock.patch.multiple(
            config,
            CLAUDE_PROJECTS=str(self.projects),
            CACHE_DIR=str(self.cache),
        )
        self.patches.start()
        self.addCleanup(self.patches.stop)

    def _configure(self, command="tokens line --stdin-session", as_object=True):
        value = ({"type": "command", "command": command} if as_object else command)
        self.settings.write_text(json.dumps({"statusLine": value}), encoding="utf-8")

    def _cache(self, observed_offset=-60, reset_offset=3600, now=None):
        anchor = now or self.NOW
        observed = anchor.timestamp() + observed_offset
        return line.save_claude_quota_cache({
            "five_hour": {"used_percentage": 42,
                          "resets_at": anchor.timestamp() + reset_offset},
        }, observed_at=observed, cache_dir=str(self.cache))

    def _clear_cache(self):
        cache_path = Path(line.claude_quota_cache_path(cache_dir=str(self.cache)))
        if cache_path.exists():
            cache_path.unlink()

    def test_connected_uses_fresh_cache_and_reports_sample_time(self):
        self._configure()
        self.assertTrue(self._cache())
        before = self.settings.read_bytes()
        signal = doctor.claude_quota_signal(now=self.NOW)
        self.assertEqual("connected", signal["state"])
        self.assertTrue(signal["configured"])
        self.assertTrue(signal["observed_at"].startswith("2026-12-15T11:59"))
        self.assertEqual(before, self.settings.read_bytes())

        # Wrapper scripts or `./run line --stdin-session` with a fresh cache
        # still report connected so doctor agrees with `tokens quota`.
        self._configure(command="~/.claude/statusline-wrapper.sh", as_object=True)
        signal = doctor.claude_quota_signal(now=self.NOW)
        self.assertEqual("connected", signal["state"])
        self.assertFalse(signal["configured"])
        self.assertTrue(signal["observed_at"].startswith("2026-12-15T11:59"))

    def test_configured_but_no_cache_or_expired_waits(self):
        self._configure()
        self.assertEqual("configured_waiting",
                         doctor.claude_quota_signal(now=self.NOW)["state"])
        self.assertTrue(self._cache(observed_offset=-6 * 3600))
        self.assertEqual("configured_waiting",
                         doctor.claude_quota_signal(now=self.NOW)["state"])
        self.assertTrue(self._cache(observed_offset=-60, reset_offset=-10))
        self.assertEqual("configured_waiting",
                         doctor.claude_quota_signal(now=self.NOW)["state"])

    def test_not_configured_shapes_and_read_only(self):
        self.assertEqual("not_configured",
                         doctor.claude_quota_signal(now=self.NOW)["state"])
        self._configure(command="other-tool", as_object=True)
        self.assertEqual("not_configured",
                         doctor.claude_quota_signal(now=self.NOW)["state"])
        self._configure(as_object=False)
        self.assertEqual("configured_waiting",
                         doctor.claude_quota_signal(now=self.NOW)["state"])

        self.settings.write_text("{broken json", encoding="utf-8")
        before = self.settings.read_bytes()
        signal = doctor.claude_quota_signal(now=self.NOW)
        self.assertEqual("not_configured", signal["state"])
        self.assertEqual("invalid_json", signal["settings_status"])
        self.assertEqual(before, self.settings.read_bytes())

        self.settings.write_text("[]", encoding="utf-8")
        signal = doctor.claude_quota_signal(now=self.NOW)
        self.assertEqual("not_configured", signal["state"])
        self.assertEqual("invalid", signal["settings_status"])

        self.settings.write_text(json.dumps({"statusLine": 42}), encoding="utf-8")
        self.assertEqual("not_configured",
                         doctor.claude_quota_signal(now=self.NOW)["state"])

        self.settings.write_text(
            json.dumps({"statusLine": {"type": "command", "command": 123}}),
            encoding="utf-8",
        )
        self.assertEqual("not_configured",
                         doctor.claude_quota_signal(now=self.NOW)["state"])

    def test_report_json_and_bilingual_text(self):
        self._configure()
        self._cache(now=datetime.now(timezone.utc))
        report = doctor.collect(["claude"])
        self.assertEqual("connected", report["claude_quota_signal"]["state"])
        self.assertEqual("connected",
                         json.loads(json.dumps(report))["claude_quota_signal"]["state"])
        for lang, needles in (
            ("en", ("Claude quota signal: connected", "sampled")),
            ("zh", ("Claude 官方额度信号: 已接通", "采样时间")),
        ):
            out = io.StringIO()
            with mock.patch("sys.stdout", out):
                doctor.print_report(report, lang=lang)
            text = out.getvalue()
            for needle in needles:
                self.assertIn(needle, text)

        # Configured but waiting for fresh cache.
        self._clear_cache()
        report = doctor.collect(["claude"])
        self.assertEqual("configured_waiting", report["claude_quota_signal"]["state"])
        for lang, needle in (
            ("en", "Claude quota signal: configured, waiting for data"),
            ("zh", "Claude 官方额度信号: 已配置但还没收到"),
        ):
            out = io.StringIO()
            with mock.patch("sys.stdout", out):
                doctor.print_report(report, lang=lang)
            self.assertIn(needle, out.getvalue())

        # Unconfigured text shows a copyable example and docs link in both languages.
        self.settings.unlink()
        report = doctor.collect(["claude"])
        self.assertEqual("not_configured", report["claude_quota_signal"]["state"])
        for lang, needles in (
            ("en", ("Claude quota signal: not configured", '"statusLine"',
                    "tokens line --stdin-session", "docs/cli.html#line")),
            ("zh", ("Claude 官方额度信号: 未配置", '"statusLine"',
                    "tokens line --stdin-session", "docs/zh/cli.html#line")),
        ):
            out = io.StringIO()
            with mock.patch("sys.stdout", out):
                doctor.print_report(report, lang=lang)
            text = out.getvalue()
            for needle in needles:
                self.assertIn(needle, text)


@unittest.skipIf(os.name == "nt", "fake agy uses a POSIX shebang script")
class AntigravityQuotaSignalTests(unittest.TestCase):
    NOW = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name)
        self.bin_dir = root / "bin"
        self.bin_dir.mkdir()
        self.cache = root / "cache"
        self.cache.mkdir()
        patcher = mock.patch.object(config, "CACHE_DIR", str(self.cache))
        patcher.start()
        self.addCleanup(patcher.stop)

    @contextlib.contextmanager
    def _fake_env(self, *, disabled=""):
        with mock.patch.dict(os.environ, {
            "PATH": str(self.bin_dir),
            quota.DISABLE_CLI_ENV: disabled,
        }):
            yield

    def _fake_agy(self, body):
        path = self.bin_dir / "agy"
        path.write_text(f"#!{sys.executable}\n{body}", encoding="utf-8")
        path.chmod(0o755)
        return path

    def _cache_file(self):
        return self.cache / quota.ANTIGRAVITY_CACHE_NAME

    def test_available_via_fake_agy_reuses_parser_and_writes_no_cache(self):
        self._fake_agy(
            "import json\n"
            "print(json.dumps({'groups': [{'displayName': 'Gemini Models', 'buckets': [\n"
            "  {'bucketId': 'gemini-5h', 'displayName': 'Five Hour Limit', 'window': '5h',\n"
            "   'resetTime': '2026-12-15T14:00:00+00:00', 'remainingFraction': 0.72}]}]}))\n"
        )
        with self._fake_env():
            signal = doctor.antigravity_quota_signal(now=self.NOW)
            report = doctor.collect(sources=[])
        self.assertEqual("available", signal["state"])
        self.assertTrue(signal["installed"])
        self.assertIsNone(signal["reason"])
        self.assertEqual(1, signal["windows"])
        self.assertTrue(signal["observed_at"])
        self.assertFalse(self._cache_file().exists())
        self.assertEqual("available", report["antigravity_quota_signal"]["state"])
        self.assertEqual("available", json.loads(json.dumps(report))["antigravity_quota_signal"]["state"])
        out = io.StringIO()
        with mock.patch("sys.stdout", out):
            doctor.print_report(report, lang="en")
        self.assertIn("Antigravity quota signal: available", out.getvalue())

    def test_installed_but_unreadable_covers_bad_output_failure_timeout_and_disabled(self):
        with self._fake_env():
            # 1) Exit 0 but output cannot be parsed.
            self._fake_agy("print('not quota data')\n")
            signal = doctor.antigravity_quota_signal(now=self.NOW)
            self.assertEqual("installed_unreadable", signal["state"])
            self.assertEqual("agy_cli_unavailable", signal["reason"])
            report = doctor.collect(sources=[])

            # 2) Non-zero exit with no usable output.
            self._fake_agy("import sys\nsys.stderr.write('boom\\n')\nsys.exit(2)\n")
            failed = doctor.antigravity_quota_signal(now=self.NOW)
            self.assertEqual("installed_unreadable", failed["state"])
            self.assertEqual("agy_cli_unavailable", failed["reason"])

            # 3) Timeout honors quota.ANTIGRAVITY_CLI_TIMEOUT (#103 setting).
            self._fake_agy("import time\ntime.sleep(2)\n")
            with mock.patch.object(quota, "ANTIGRAVITY_CLI_TIMEOUT", 0.05):
                timed_out = doctor.antigravity_quota_signal(now=self.NOW)
            self.assertEqual("installed_unreadable", timed_out["state"])
            self.assertEqual("agy_cli_timeout", timed_out["reason"])

            # 4) External CLI explicitly disabled is still reported as a reason.
            self._fake_agy("print('{}')\n")
            with mock.patch.dict(os.environ, {quota.DISABLE_CLI_ENV: "1"}):
                disabled = doctor.antigravity_quota_signal(now=self.NOW)
            self.assertEqual("installed_unreadable", disabled["state"])
            self.assertEqual("external_cli_disabled", disabled["reason"])

        self.assertFalse(self._cache_file().exists())
        for lang, needles in (
            ("en", ("Antigravity quota signal: installed, but unreadable",
                    "failed or returned no parseable quota data")),
            ("zh", ("Antigravity 官方额度信号: 已安装但读不到",
                    "失败或输出无法解析出额度数据")),
        ):
            out = io.StringIO()
            with mock.patch("sys.stdout", out):
                doctor.print_report(report, lang=lang)
            for needle in needles:
                self.assertIn(needle, out.getvalue())

        timeout_report = dict(report)
        timeout_report["antigravity_quota_signal"] = timed_out
        for lang, needle in (
            ("en", "timed out after 3.0s"),
            ("zh", "超过 3.0s 超时"),
        ):
            out = io.StringIO()
            with mock.patch("sys.stdout", out):
                doctor.print_report(timeout_report, lang=lang)
            self.assertIn(needle, out.getvalue())

    def test_not_installed_empty_path_reports_docs_in_both_languages(self):
        with self._fake_env():
            signal = doctor.antigravity_quota_signal(now=self.NOW)
            report = doctor.collect(sources=[])
        self.assertEqual("not_installed", signal["state"])
        self.assertFalse(signal["installed"])
        self.assertIsNone(signal["reason"])
        self.assertEqual(0, signal["windows"])
        self.assertEqual("not_installed", report["antigravity_quota_signal"]["state"])
        self.assertFalse(self._cache_file().exists())
        for lang, needles in (
            ("en", ("Antigravity quota signal: not installed",
                    "Antigravity CLI", "official quota", "docs/cli.html#quota")),
            ("zh", ("Antigravity 官方额度信号: 未安装",
                    "Antigravity CLI", "官方额度", "docs/zh/cli.html#quota")),
        ):
            out = io.StringIO()
            with mock.patch("sys.stdout", out):
                doctor.print_report(report, lang=lang)
            text = out.getvalue()
            for needle in needles:
                self.assertIn(needle, text)


class DoctorPricingCatalogTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="tokens-doctor-catalog-")
        self.addCleanup(self._tmp.cleanup)
        cache_dir = os.path.join(self._tmp.name, "cache")
        os.makedirs(cache_dir)
        for patcher in (
            mock.patch.object(config, "CACHE_DIR", cache_dir),
            mock.patch.object(config, "CACHE_FILE", os.path.join(cache_dir, "records.json")),
            mock.patch.object(config, "OUT_DIR", os.path.join(self._tmp.name, "out")),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.cache_dir = cache_dir

    def _sample_coverage(self):
        return {
            "days": 30,
            "since": "2026-11-23",
            "until": "2026-12-22",
            "timezone": "UTC",
            "totals": {
                "tokens": 1000,
                "priced_tokens": 0,
                "unpriced_tokens": 1000,
                "calls": 1,
                "unpriced_calls": 1,
                "priced_ratio": 0.0,
            },
            "sources": [
                {
                    "source": "claude",
                    "label": "Claude",
                    "tokens": 1000,
                    "priced_tokens": 0,
                    "unpriced_tokens": 1000,
                    "calls": 1,
                    "unpriced_calls": 1,
                    "priced_ratio": 0.0,
                }
            ],
            "unpriced_model_count": 1,
            "unpriced_models": [
                {
                    "source": "claude",
                    "label": "Claude",
                    "model": "mystery-model-x",
                    "calls": 1,
                    "tokens": 1000,
                    "first": "2026-12-22",
                    "last": "2026-12-22",
                    "reason": doctor.REASON_UNKNOWN_MODEL,
                    "missing_rates": [],
                }
            ],
        }

    def test_doctor_reports_uncached_and_cached_pricing_catalog_without_network(self):
        from tokens_cli import pricing_catalog

        with mock.patch.object(
            pricing_catalog, "_https_get_json",
            side_effect=AssertionError("doctor must never hit the network"),
        ):
            # 1. Uncached state
            report = doctor.collect(sources=[])
            self.assertEqual(
                {
                    "cached": False,
                    "updated_at": None,
                    "total_count": 0,
                    "sources": [],
                },
                report["pricing_catalog"],
            )
            for lang, needles in (
                ("en", ("Pricing catalog: not cached", "tokens pricing update")),
                ("zh", ("公开价目表：未缓存", "tokens pricing update")),
            ):
                out = io.StringIO()
                with mock.patch("sys.stdout", out):
                    doctor.print_report(report, coverage=self._sample_coverage(), lang=lang)
                text = out.getvalue()
                for needle in needles:
                    self.assertIn(needle, text)
                self.assertEqual(2, text.count("tokens pricing update"))

            # doctor --json includes pricing_catalog
            with mock.patch("tokens_cli.cli.source_registry.resolve", return_value=([], [], [], False)), \
                    mock.patch("tokens_cli.cli.readers.read_all", return_value=[]):
                out_json = io.StringIO()
                with contextlib.redirect_stdout(out_json):
                    rc = cli.main(["doctor", "--json"])
            self.assertEqual(0, rc)
            payload = json.loads(out_json.getvalue())
            self.assertIn("pricing_catalog", payload)
            self.assertFalse(payload["pricing_catalog"]["cached"])

            # 2. Cached state
            pricing_catalog.save_catalog(
                {
                    "schema": 1,
                    "updated_at": "2026-12-22T09:30:00Z",
                    "sources": ["official", "litellm"],
                    "prices": {
                        "mystery-model-x": {
                            "vendor": "acme",
                            "rates": ["1", "2", "", "", ""],
                            "catalog": "litellm",
                            "catalog_label": "LiteLLM",
                            "date": "2026-12-22",
                            "tier": "Catalog rate (LiteLLM)",
                        },
                        "second-model": {
                            "vendor": "acme",
                            "rates": ["2", "4", "", "", ""],
                            "catalog": "official_catalog",
                            "catalog_label": "tokens pricing.json",
                            "date": "2026-12-22",
                            "tier": "Official",
                        },
                    },
                },
                cache_dir=self.cache_dir,
            )
            report_cached = doctor.collect(sources=[])
            self.assertEqual(
                {
                    "cached": True,
                    "updated_at": "2026-12-22T09:30:00Z",
                    "total_count": 2,
                    "sources": ["official", "litellm"],
                },
                report_cached["pricing_catalog"],
            )
            for lang, needles in (
                ("en", ("Pricing catalog: cached (2 models, updated 2026-12-22T09:30:00Z)",)),
                ("zh", ("公开价目表：已缓存（2 个模型，更新于 2026-12-22T09:30:00Z）",)),
            ):
                out = io.StringIO()
                with mock.patch("sys.stdout", out):
                    doctor.print_report(report_cached, coverage=self._sample_coverage(), lang=lang)
                text = out.getvalue()
                for needle in needles:
                    self.assertIn(needle, text)
                # No update hint in coverage block when catalog is already cached.
                self.assertNotIn("tokens pricing update", text)

            with mock.patch("tokens_cli.cli.source_registry.resolve", return_value=([], [], [], False)), \
                    mock.patch("tokens_cli.cli.readers.read_all", return_value=[]):
                out_json2 = io.StringIO()
                with contextlib.redirect_stdout(out_json2):
                    rc2 = cli.main(["doctor", "--json"])
            self.assertEqual(0, rc2)
            payload2 = json.loads(out_json2.getvalue())
            self.assertEqual(report_cached["pricing_catalog"], payload2["pricing_catalog"])


class DoctorEcosystemHealthTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="tokens-doctor-eco-")
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.home = self.root / "home"
        self.cache_dir = self.root / "cache"
        self.out_dir = self.root / "out"
        self.home.mkdir()
        self.cache_dir.mkdir()
        self.out_dir.mkdir()
        self.claude_mcp = self.home / ".claude.json"
        self.cursor_mcp = self.home / ".cursor" / "mcp.json"
        self.cline_roots = config.resolve_cline_dirs(env={}, home=str(self.home))
        for patcher in (
            mock.patch.object(config, "CACHE_DIR", str(self.cache_dir)),
            mock.patch.object(config, "CACHE_FILE", str(self.cache_dir / "records.json")),
            mock.patch.object(config, "OUT_DIR", str(self.out_dir)),
            mock.patch.object(config, "CLINE_DIRS", self.cline_roots),
            mock.patch.dict(os.environ, {
                "HOME": str(self.home),
                "USERPROFILE": str(self.home),
                "TOKENS_CLAUDE_MCP_CONFIG": "",
                "CLAUDE_CONFIG_DIR": "",
                "TOKENS_CURSOR_MCP_CONFIG": "",
                "TOKENS_CLINE_DIR": "",
            }, clear=False),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def _render(self, report, lang="en"):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            doctor.print_report(report, lang=lang)
        return buf.getvalue()

    def _write_json(self, path, data):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=2), encoding="utf-8")

    def test_budget_unconfigured_configured_and_corrupt_read_only(self):
        from tokens_cli import budget_cli

        budget_path = Path(budget_cli.budget_config_path(cache_dir=str(self.cache_dir)))

        # 1. Unconfigured — never creates budget-v1.json
        report = doctor.collect(sources=[])
        self.assertFalse(budget_path.exists())
        self.assertEqual(
            {
                "configured": False,
                "invalid": False,
                "monthly_usd": None,
                "daily_usd": None,
                "warn_percent": None,
            },
            report["budget"],
        )
        en_text = self._render(report, lang="en")
        zh_text = self._render(report, lang="zh")
        self.assertIn("Budget: not configured", en_text)
        self.assertIn("tokens budget set --monthly 50", en_text)
        self.assertIn("预算：未配置", zh_text)
        self.assertIn("tokens budget set --monthly 50", zh_text)

        # 2. Configured (monthly + daily)
        budget_cli.update_budget(monthly_usd=50.0, daily_usd=5.0, cache_dir=str(self.cache_dir))
        before_bytes = budget_path.read_bytes()
        report_cfg = doctor.collect(sources=[])
        self.assertEqual(before_bytes, budget_path.read_bytes())
        self.assertTrue(report_cfg["budget"]["configured"])
        self.assertFalse(report_cfg["budget"]["invalid"])
        self.assertEqual(50.0, report_cfg["budget"]["monthly_usd"])
        self.assertEqual(5.0, report_cfg["budget"]["daily_usd"])
        self.assertEqual(80, report_cfg["budget"]["warn_percent"])
        self.assertIn("Budget: $50.00/mo, $5.00/day", self._render(report_cfg, lang="en"))
        self.assertIn("预算：$50.00/月，$5.00/天", self._render(report_cfg, lang="zh"))

        # 3. Monthly only and daily only
        budget_path.unlink()
        budget_cli.update_budget(monthly_usd=75.0, cache_dir=str(self.cache_dir))
        self.assertIn("Budget: $75.00/mo", self._render(doctor.collect(sources=[]), lang="en"))
        self.assertNotIn("/day", self._render(doctor.collect(sources=[]), lang="en"))
        budget_path.unlink()
        budget_cli.update_budget(daily_usd=8.5, cache_dir=str(self.cache_dir))
        self.assertIn("Budget: $8.50/day", self._render(doctor.collect(sources=[]), lang="en"))
        self.assertNotIn("/mo", self._render(doctor.collect(sources=[]), lang="en"))

        # 4. Corrupt JSON
        budget_path.write_text("{corrupt", encoding="utf-8")
        before_corrupt = budget_path.read_bytes()
        report_bad = doctor.collect(sources=[])
        self.assertEqual(before_corrupt, budget_path.read_bytes())
        self.assertFalse(report_bad["budget"]["configured"])
        self.assertTrue(report_bad["budget"]["invalid"])
        self.assertIsNone(report_bad["budget"]["monthly_usd"])
        self.assertIsNone(report_bad["budget"]["daily_usd"])
        self.assertIn("Budget: invalid config", self._render(report_bad, lang="en"))
        self.assertIn("预算：配置无效", self._render(report_bad, lang="zh"))

    def test_mcp_integrations_states_precedence_and_secret_isolation(self):
        # 1. Neither configured
        report = doctor.collect(sources=[])
        self.assertEqual({"claude": "not_configured", "cursor": "not_configured"},
                         report["mcp_integrations"])
        self.assertIn("MCP server: not configured", self._render(report, lang="en"))
        self.assertIn("tokens setup mcp-claude", self._render(report, lang="en"))
        self.assertIn("MCP 服务：未配置", self._render(report, lang="zh"))

        # 2. Claude Code only (with sibling secret server)
        canary_sibling = "CANARY_SECRET_123"
        canary_token = "CANARY_SECRET_456"
        canary_bearer = "CANARY_BEARER_789"
        self._write_json(self.claude_mcp, {
            "mcpServers": {
                "tokens": {"command": "tokens", "args": ["mcp"]},
                "secret_srv": {
                    "command": "node",
                    "args": ["server.js"],
                    "env": {"API_KEY": canary_sibling},
                    "headers": {"Authorization": f"Bearer {canary_bearer}"},
                },
            }
        })
        report_claude = doctor.collect(sources=[])
        self.assertEqual({"claude": "configured", "cursor": "not_configured"},
                         report_claude["mcp_integrations"])
        en_claude = self._render(report_claude, lang="en")
        zh_claude = self._render(report_claude, lang="zh")
        self.assertIn("MCP server: configured for Claude Code", en_claude)
        self.assertIn("tokens setup mcp-cursor", en_claude)
        self.assertIn("MCP 服务：已配置 Claude Code", zh_claude)
        self.assertIn("tokens setup mcp-cursor", zh_claude)

        # 3. Both configured (with external Cursor entry first, then managed)
        self._write_json(self.cursor_mcp, {
            "mcpServers": {
                "tokens": {
                    "command": "custom-tokens",
                    "args": ["mcp", "--flag"],
                    "env": {"TOKEN": canary_token},
                },
                "other_secret": {"env": {"KEY": canary_sibling}},
            }
        })
        report_ext = doctor.collect(sources=[])
        self.assertEqual({"claude": "configured", "cursor": "external"},
                         report_ext["mcp_integrations"])
        en_ext = self._render(report_ext, lang="en")
        zh_ext = self._render(report_ext, lang="zh")
        self.assertIn("Cursor: external", en_ext)
        self.assertIn("Cursor：外部管理", zh_ext)

        # Strict secret-isolation checks across text (EN/ZH) and JSON!
        dumped_ext = json.dumps(report_ext, ensure_ascii=False)
        for canary in (canary_sibling, canary_token, canary_bearer, "secret_srv", "other_secret"):
            self.assertNotIn(canary, en_claude)
            self.assertNotIn(canary, zh_claude)
            self.assertNotIn(canary, en_ext)
            self.assertNotIn(canary, zh_ext)
            self.assertNotIn(canary, dumped_ext)

        # Managed Cursor + managed Claude => both configured
        self._write_json(self.cursor_mcp, {
            "mcpServers": {"tokens": {"command": "tokens", "args": ["mcp"]}}
        })
        report_both = doctor.collect(sources=[])
        self.assertEqual({"claude": "configured", "cursor": "configured"},
                         report_both["mcp_integrations"])
        self.assertIn("MCP server: configured for Claude Code, Cursor",
                      self._render(report_both, lang="en"))
        self.assertIn("MCP 服务：已配置 Claude Code、Cursor",
                      self._render(report_both, lang="zh"))

        # 4. Cursor only
        self.claude_mcp.unlink()
        report_cursor = doctor.collect(sources=[])
        self.assertEqual({"claude": "not_configured", "cursor": "configured"},
                         report_cursor["mcp_integrations"])
        self.assertIn("MCP server: configured for Cursor",
                      self._render(report_cursor, lang="en"))
        self.assertIn("tokens setup mcp-claude",
                      self._render(report_cursor, lang="en"))
        self.assertIn("MCP 服务：已配置 Cursor",
                      self._render(report_cursor, lang="zh"))

        # 5. Invalid JSON and non-object mcpServers
        self.claude_mcp.write_text("{broken", encoding="utf-8")
        self._write_json(self.cursor_mcp, {"mcpServers": []})
        report_bad = doctor.collect(sources=[])
        self.assertEqual({"claude": "invalid_json", "cursor": "invalid_json"},
                         report_bad["mcp_integrations"])
        self.assertIn("invalid JSON", self._render(report_bad, lang="en"))
        self.assertIn("JSON 无效", self._render(report_bad, lang="zh"))

        # 6. Env override precedence: TOKENS_CLAUDE_MCP_CONFIG > CLAUDE_CONFIG_DIR > ~/.claude.json
        cfg_dir = self.root / "claude-cfg"
        self._write_json(cfg_dir / ".claude.json", {
            "mcpServers": {"tokens": {"command": "tokens", "args": ["mcp"]}}
        })
        override_file = self.root / "override-claude.json"
        self._write_json(override_file, {
            "mcpServers": {"tokens": {"command": "other", "args": ["serve"]}}
        })
        cursor_override = self.root / "override-cursor.json"
        self._write_json(cursor_override, {
            "mcpServers": {"tokens": {"command": "tokens", "args": ["mcp"]}}
        })
        with mock.patch.dict(os.environ, {
            "CLAUDE_CONFIG_DIR": str(cfg_dir),
            "TOKENS_CLAUDE_MCP_CONFIG": "",
            "TOKENS_CURSOR_MCP_CONFIG": str(cursor_override),
        }):
            self.assertEqual({"claude": "configured", "cursor": "configured"},
                             doctor.mcp_integrations_status())
        with mock.patch.dict(os.environ, {
            "CLAUDE_CONFIG_DIR": str(cfg_dir),
            "TOKENS_CLAUDE_MCP_CONFIG": str(override_file),
            "TOKENS_CURSOR_MCP_CONFIG": str(cursor_override),
        }):
            self.assertEqual({"claude": "external", "cursor": "configured"},
                             doctor.mcp_integrations_status())

    def test_cline_editors_breakdown_multi_editor_and_no_path_leak(self):
        # 1. None detected
        empty_report = doctor.collect(sources=[])
        cline_empty = empty_report["cline_editors"]
        self.assertEqual(5, cline_empty["supported_editors"])
        self.assertEqual(3, cline_empty["supported_extensions"])
        self.assertEqual(0, cline_empty["detected_roots"])
        self.assertEqual(0, cline_empty["custom_roots"])
        self.assertEqual([], cline_empty["detected"])
        self.assertEqual(
            ["VS Code", "VS Code Insiders", "Cursor", "Windsurf", "VSCodium"],
            list(cline_empty["by_editor"]),
        )
        self.assertIn("Cline editors: none detected (0/15", self._render(empty_report, lang="en"))
        self.assertIn("Cline 编辑器：未检测到", self._render(empty_report, lang="zh"))

        # 2. Populate VS Code + Cline, Cursor + Kilo Code, VSCodium + Roo Code
        def _mk(editor_dir, ext_id):
            matches = [
                root for root in self.cline_roots
                if doctor._classify_cline_root(root) == (
                    doctor._CLINE_EDITOR_LABELS[editor_dir],
                    doctor._CLINE_EXTENSION_LABELS[ext_id],
                )
            ]
            self.assertEqual(1, len(matches), (editor_dir, ext_id))
            Path(matches[0]).mkdir(parents=True, exist_ok=True)

        _mk("Code", "saoudrizwan.claude-dev")
        _mk("Cursor", "kilocode.kilo-code")
        _mk("VSCodium", "rooveterinaryinc.roo-cline")

        report = doctor.collect(sources=[])
        info = report["cline_editors"]
        self.assertEqual(3, info["detected_roots"])
        self.assertEqual(0, info["custom_roots"])
        self.assertEqual(
            [
                {"editor": "VS Code", "extension": "Cline"},
                {"editor": "Cursor", "extension": "Kilo Code"},
                {"editor": "VSCodium", "extension": "Roo Code"},
            ],
            info["detected"],
        )
        self.assertEqual(["Cline"], info["by_editor"]["VS Code"])
        self.assertEqual([], info["by_editor"]["VS Code Insiders"])
        self.assertEqual(["Kilo Code"], info["by_editor"]["Cursor"])
        self.assertEqual([], info["by_editor"]["Windsurf"])
        self.assertEqual(["Roo Code"], info["by_editor"]["VSCodium"])

        # JSON payload of cline_editors never contains raw home paths.
        self.assertNotIn(str(self.home), json.dumps(info, ensure_ascii=False))
        en_text = self._render(report, lang="en")
        zh_text = self._render(report, lang="zh")
        self.assertIn("Cline editors: VS Code (Cline), Cursor (Kilo Code), VSCodium (Roo Code) (3/15 roots)", en_text)
        self.assertIn("Cline 编辑器：VS Code（Cline），Cursor（Kilo Code），VSCodium（Roo Code）（3/15 个目录）", zh_text)

        # 3. Custom TOKENS_CLINE_DIR counts without leaking raw path
        custom_dir = self.root / "secret-custom-cline-dir"
        custom_dir.mkdir()
        with mock.patch.dict(os.environ, {"TOKENS_CLINE_DIR": str(custom_dir)}):
            custom_info = doctor.cline_editors_status()
        self.assertEqual(1, custom_info["detected_roots"])
        self.assertEqual(1, custom_info["custom_roots"])
        self.assertEqual([], custom_info["detected"])
        self.assertNotIn("secret-custom-cline-dir", json.dumps(custom_info, ensure_ascii=False))

    def test_doctor_zero_network_guard_and_json_contract_keys(self):
        import urllib.request

        with mock.patch.object(
            urllib.request, "urlopen",
            side_effect=AssertionError("tokens doctor must never access the network"),
        ), mock.patch("tokens_cli.cli.source_registry.resolve", return_value=([], [], [], False)), \
                mock.patch("tokens_cli.cli.readers.read_all", return_value=[]):
            report = doctor.collect(sources=[])
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = cli.main(["doctor", "--json"])
        self.assertEqual(0, rc)
        payload = json.loads(buf.getvalue())
        for key in ("budget", "pricing_overrides", "mcp_integrations", "cline_editors"):
            self.assertIn(key, report)
            self.assertIn(key, payload)

    def test_pricing_overrides_empty_active_capped_corrupt_and_no_path_leak(self):
        from tokens_cli import pricing_overrides

        ov_path = Path(pricing_overrides.overrides_path(cache_dir=str(self.cache_dir)))

        # 1. Empty (missing file) — strictly read-only, never creates file
        with mock.patch.dict(os.environ, {"TOKENS_PRICING_OVERRIDES_FILE": ""}, clear=False):
            empty_report = doctor.collect(sources=[])
            self.assertFalse(ov_path.exists())
            self.assertEqual(
                {
                    "configured": False,
                    "count": 0,
                    "free_count": 0,
                    "corrupt": False,
                    "models": [],
                },
                empty_report["pricing_overrides"],
            )
            en_empty = self._render(empty_report, lang="en")
            zh_empty = self._render(empty_report, lang="zh")
            self.assertIn(
                "Pricing overrides: none (run 'tokens pricing override set <model> --free' for custom/free models)",
                en_empty,
            )
            self.assertIn("自定义价格覆盖：无", zh_empty)
            self.assertLess(en_empty.index("Pricing catalog:"), en_empty.index("Pricing overrides:"))
            self.assertLess(en_empty.index("Pricing overrides:"), en_empty.index("MCP server:"))

            # 2. Active custom + free overrides (sorted, zero path leak)
            pricing_overrides.set_override(
                "gemini-4-helium",
                input_rate="1.25",
                output_rate="5.0",
                cache_read="0.25",
                cache_write="0.5",
                cache_dir=str(self.cache_dir),
            )
            pricing_overrides.set_override(
                "deepseek-v4.1-flash-free",
                free=True,
                cache_dir=str(self.cache_dir),
            )
            before_bytes = ov_path.read_bytes()
            active_report = doctor.collect(sources=[])
            self.assertEqual(before_bytes, ov_path.read_bytes())
            self.assertEqual(
                {
                    "configured": True,
                    "count": 2,
                    "free_count": 1,
                    "corrupt": False,
                    "models": ["deepseek-v4.1-flash-free", "gemini-4-helium"],
                },
                active_report["pricing_overrides"],
            )
            en_active = self._render(active_report, lang="en")
            zh_active = self._render(active_report, lang="zh")
            self.assertIn(
                "Pricing overrides: 2 active (1 free) — deepseek-v4.1-flash-free, gemini-4-helium",
                en_active,
            )
            self.assertIn(
                "自定义价格覆盖：2 个生效（1 个免费）— deepseek-v4.1-flash-free, gemini-4-helium",
                zh_active,
            )

            # doctor --json includes pricing_overrides with zero file paths
            with mock.patch("tokens_cli.cli.source_registry.resolve", return_value=([], [], [], False)), \
                    mock.patch("tokens_cli.cli.readers.read_all", return_value=[]):
                out_json = io.StringIO()
                with contextlib.redirect_stdout(out_json):
                    rc = cli.main(["doctor", "--json"])
            self.assertEqual(0, rc)
            payload = json.loads(out_json.getvalue())
            self.assertEqual(active_report["pricing_overrides"], payload["pricing_overrides"])
            self.assertNotIn("path", payload["pricing_overrides"])
            self.assertNotIn(str(self.cache_dir), json.dumps(payload["pricing_overrides"]))

            # 3. More than 10 overrides caps models list at 10 and reports (+N more)
            for idx in range(12):
                pricing_overrides.set_override(
                    f"cap-model-{idx:02d}",
                    free=(idx % 2 == 0),
                    input_rate=None if idx % 2 == 0 else "1.0",
                    output_rate=None if idx % 2 == 0 else "2.0",
                    cache_dir=str(self.cache_dir),
                )
            cap_report = doctor.collect(sources=[])
            cap_info = cap_report["pricing_overrides"]
            self.assertTrue(cap_info["configured"])
            self.assertEqual(14, cap_info["count"])
            self.assertEqual(7, cap_info["free_count"])
            self.assertFalse(cap_info["corrupt"])
            self.assertEqual(10, len(cap_info["models"]))
            self.assertEqual(sorted(cap_info["models"]), cap_info["models"])
            self.assertIn("(+4 more)", self._render(cap_report, lang="en"))
            self.assertIn("另 4 个", self._render(cap_report, lang="zh"))

            # 4. Corrupt file resilience (file untouched, corrupt=True)
            ov_path.write_text("{not-valid-json", encoding="utf-8")
            corrupt_bytes = ov_path.read_bytes()
            corrupt_report = doctor.collect(sources=[])
            self.assertEqual(corrupt_bytes, ov_path.read_bytes())
            self.assertEqual(
                {
                    "configured": False,
                    "count": 0,
                    "free_count": 0,
                    "corrupt": True,
                    "models": [],
                },
                corrupt_report["pricing_overrides"],
            )
            self.assertIn("Pricing overrides: corrupt file detected", self._render(corrupt_report, lang="en"))
            self.assertIn("自定义价格覆盖：检测到损坏文件", self._render(corrupt_report, lang="zh"))

            # 5. Partially corrupt file keeps valid entries and sets corrupt=True
            ov_path.write_text(
                json.dumps({
                    "schema": 1,
                    "updated_at": "2026-12-23T00:00:00Z",
                    "overrides": {
                        "valid-free": {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0, "free": True, "updated_at": "2026-12-23T00:00:00Z"},
                        "bad-entry": {"input": -5, "output": 1, "free": False},
                    },
                }),
                encoding="utf-8",
            )
            partial_report = doctor.collect(sources=[])
            self.assertEqual(
                {
                    "configured": True,
                    "count": 1,
                    "free_count": 1,
                    "corrupt": True,
                    "models": ["valid-free"],
                },
                partial_report["pricing_overrides"],
            )
            self.assertIn("warning: corrupt entries ignored", self._render(partial_report, lang="en"))
            self.assertIn("警告：已忽略损坏条目", self._render(partial_report, lang="zh"))

        # 6. TOKENS_PRICING_OVERRIDES_FILE canary path must NEVER leak into JSON or text
        canary_dir = self.home / "CANARY_SECRET_HOME_DIR_98765"
        canary_file = canary_dir / "CANARY_OVERRIDE_FILE_43210.json"
        canary_dir.mkdir(parents=True, exist_ok=True)
        pricing_overrides.set_override(
            "canary-safe-model",
            free=True,
            cache_dir=str(canary_dir),
        )
        # Move generated pricing-overrides-v1.json to canary_file name
        (canary_dir / pricing_overrides.CACHE_NAME).replace(canary_file)
        with mock.patch.dict(os.environ, {"TOKENS_PRICING_OVERRIDES_FILE": str(canary_file)}, clear=False):
            env_report = doctor.collect(sources=[])
        self.assertEqual(
            {
                "configured": True,
                "count": 1,
                "free_count": 1,
                "corrupt": False,
                "models": ["canary-safe-model"],
            },
            env_report["pricing_overrides"],
        )
        env_ov_blob = json.dumps(env_report["pricing_overrides"], ensure_ascii=False)
        env_en_text = self._render(env_report, lang="en")
        env_zh_text = self._render(env_report, lang="zh")
        for secret in (
            str(canary_file),
            str(canary_dir),
            "CANARY_SECRET_HOME_DIR_98765",
            "CANARY_OVERRIDE_FILE_43210",
            str(self.home),
        ):
            self.assertNotIn(secret, env_ov_blob)
            if "CANARY_" in secret:
                self.assertNotIn(secret, env_en_text)
                self.assertNotIn(secret, env_zh_text)


class SpendAlertsHardeningTests(unittest.TestCase):
    """Hardening tests for spend alerts (#197): parsing, delivery, recovery, privacy."""

    def _rates(self):
        return {
            "test-model": [Decimal("1"), Decimal("0"), Decimal("0"), Decimal("0"), Decimal("0")],
        }

    def _rec(self, ts, usd, *, source="opencode", session="sess-1", extra=None):
        tokens = int(Decimal(str(usd)) * Decimal(1_000_000))
        row = {
            "source": source,
            "session": session,
            "model": "test-model",
            "ts": ts.isoformat(),
            "input": tokens,
            "output": 0,
            "cache_read": 0,
            "cache_write": 0,
            "thoughts": 0,
            "total": tokens,
            "billing": {
                "v": 1,
                "parts": [tokens, 0, 0, 0, 0],
                "uncertain": False,
            },
        }
        if extra:
            row.update(extra)
        return row

    def test_malformed_threshold_env_and_non_finite_values_return_none(self):
        # Empty / whitespace returns None silently without warning.
        for blank in ("", "   "):
            with mock.patch.dict(os.environ, {alerts.ABSOLUTE_ENV: blank}, clear=False):
                with mock.patch.object(alerts.LOGGER, "warning") as warn_mock:
                    self.assertIsNone(alerts.absolute_threshold())
                warn_mock.assert_not_called()

        # Malformed strings return None and emit a warning without crashing.
        bad_strings = [
            "0", "-0", "+0", "-1", "-0.001", "abc", "$10", "1_000",
            "nan", "NaN", "-nan", "sNaN", "inf", "-inf", "Infinity", "-Infinity",
            "1e309", "1E+500", "1e9999999", "1e10", "1e7",
            "1e-400", "1e-324", "1e-50", "1e-10", "1e-7",
            "10\n", "1\t0", "1" * 100, "0" * 80 + "5",
        ]
        for raw in bad_strings:
            with self.subTest(raw=raw[:32]):
                with mock.patch.dict(os.environ, {alerts.ABSOLUTE_ENV: raw}, clear=False):
                    with self.assertLogs("tokens.alerts", level="WARNING") as logs:
                        self.assertIsNone(alerts.absolute_threshold())
                    self.assertTrue(any(alerts.ABSOLUTE_ENV in line for line in logs.output))
                    self.assertFalse(any("1" * 40 in line for line in logs.output))

        # Direct parser rejects bool, null-byte strings, non-finite floats/Decimals, and out-of-range values.
        for bad_obj in (
            None, True, False, 0, -5, 10 ** 9, "10\x00", "10\r", "10\n",
            float("nan"), float("inf"), float("-inf"), -1.5, 0.0,
            Decimal("NaN"), Decimal("sNaN"), Decimal("Infinity"), Decimal("-Infinity"),
            Decimal("0"), Decimal("-2"), Decimal("1e400"), Decimal("1e-12"),
            object(), [], {},
        ):
            with self.subTest(bad_obj=repr(bad_obj)):
                self.assertIsNone(alerts._parse_positive_decimal(bad_obj))

        # Valid positive values still parse cleanly.
        self.assertEqual(Decimal("12.50"), alerts._parse_positive_decimal("  12.50 "))
        self.assertEqual(Decimal("0.01"), alerts._parse_positive_decimal("0.01"))
        self.assertEqual(Decimal("5"), alerts._parse_positive_decimal(5))

        # process_scan stays alive even when TOKENS_ALERT_SESSION_USD is malformed.
        now = datetime(2026, 12, 11, 12, 0, 0, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "alerts-v1.json"
            env = {alerts.ALERTS_ENV: "1", alerts.ABSOLUTE_ENV: "1e9999999"}
            with mock.patch.dict(os.environ, env, clear=True):
                with self.assertLogs("tokens.alerts", level="WARNING"):
                    recent = alerts.process_scan(
                        [self._rec(now, "10.00", session="s-malformed")],
                        now,
                        state_path=state_path,
                        notifier=mock.Mock(),
                        rates=self._rates(),
                    )
            self.assertEqual([], recent)

    def test_cost_and_p99_filter_non_finite_negative_and_extreme_values(self):
        # _p99 filters NaN, sNaN, Infinity, negative, bool, extreme values.
        dirty = [
            Decimal("NaN"), Decimal("sNaN"), Decimal("Infinity"), Decimal("-Infinity"),
            Decimal("-5"), True, False, Decimal("1e400"), float("nan"), float("inf"),
            Decimal("1.50"), Decimal("3.00"),
        ]
        self.assertEqual(Decimal("3.00"), alerts._p99(dirty))
        self.assertEqual(Decimal(0), alerts._p99([Decimal("NaN"), Decimal("-1"), Decimal("inf")]))

        # _record_cost rejects negative/non-finite parts and rates.
        now = datetime(2026, 12, 11, 12, 0, 0, tzinfo=timezone.utc)
        base_rec = self._rec(now, "2.00")
        for bad_rate in (Decimal("NaN"), Decimal("Infinity"), Decimal("-1"), Decimal("1e400")):
            rates = {"test-model": [bad_rate, Decimal("0"), Decimal("0"), Decimal("0"), Decimal("0")]}
            self.assertEqual(Decimal(0), alerts._record_cost(base_rec, rates))
        neg_part = dict(base_rec, billing={"v": 1, "parts": [-1000, 0, 0, 0, 0], "uncertain": False})
        self.assertEqual(Decimal(0), alerts._record_cost(neg_part, self._rates()))
        nan_part = dict(base_rec, billing={"v": 1, "parts": [float("nan"), 0, 0, 0, 0], "uncertain": False})
        self.assertEqual(Decimal(0), alerts._record_cost(nan_part, self._rates()))
        bool_part = dict(base_rec, billing={"v": 1, "parts": [True, 0, 0, 0, 0], "uncertain": False})
        self.assertEqual(Decimal(0), alerts._record_cost(bool_part, self._rates()))

        # evaluate never outputs NaN/Infinity even with poisoned records/thresholds.
        records = [
            self._rec(now, "2.00", session="bad-neg", extra={"billing": {"v": 1, "parts": [-5_000_000, 0, 0, 0, 0], "uncertain": False}}),
            self._rec(now, "2.00", session="bad-nan", extra={"billing": {"v": 1, "parts": [float("inf"), 0, 0, 0, 0], "uncertain": False}}),
            self._rec(now, "5.00", session="good"),
        ]
        found = alerts.evaluate(records, now, rates=self._rates(), absolute=float("nan"))
        self.assertEqual([], found)
        found_good = alerts.evaluate(records, now, rates=self._rates(), absolute=Decimal("3"))
        self.assertEqual([("opencode", "good")], [item[0] for item in found_good])

        # message never emits NaN or Infinity.
        msg = alerts.message("opencode", Decimal("NaN"), Decimal("Infinity"), "p99")
        self.assertNotIn("NaN", msg)
        self.assertNotIn("Infinity", msg)
        self.assertIn("$0.00", msg)

    def test_macos_applescript_strips_all_control_chars_and_escapes_specials(self):
        all_ctrl = "".join(chr(c) for c in range(0x20)) + "\x7f"
        payload = f'a\\b"c{all_ctrl}end'
        escaped = alerts.escape_applescript_string(payload)
        self.assertEqual('a\\\\b\\"c\\t\\n\\rend', escaped)
        for c in list(range(0x20)) + [0x7F]:
            self.assertNotIn(chr(c), escaped)
        script = alerts.build_osascript(payload, title='t"i\x07t\nle\x7f')
        self.assertIn('with title "t\\"it\\nle"', script)
        for c in list(range(0x20)) + [0x7F]:
            self.assertNotIn(chr(c), script)

    def test_linux_notify_send_uses_safe_argv_and_degrades_gracefully(self):
        sample = 'OpenCode 会话\n1 小时花了 $8.40\x00\x1b[31m\x7f'
        captured = []

        def fake_run(argv, **kwargs):
            captured.append((argv, kwargs))
            return subprocess.CompletedProcess(argv, 0, b"", b"")

        # default_notifier dispatches to notify-send on Linux when present.
        with mock.patch.object(alerts.platform, "system", return_value="Linux"), \
                mock.patch.object(alerts.sys, "platform", "linux"), \
                mock.patch.object(alerts.shutil, "which", return_value="/usr/bin/notify-send") as which_mock, \
                mock.patch.object(alerts.subprocess, "run", side_effect=fake_run), \
                mock.patch.object(alerts, "notify_macos") as mac_mock:
            ok = alerts.default_notifier(sample)

        self.assertTrue(ok)
        mac_mock.assert_not_called()
        which_mock.assert_called_with("notify-send")
        self.assertEqual(1, len(captured))
        argv, kwargs = captured[0]
        self.assertEqual(["notify-send", "--", "tokens", "OpenCode 会话 1 小时花了 $8.40[31m"], argv)
        self.assertNotIn("shell", kwargs)
        self.assertEqual(alerts.NOTIFICATION_TIMEOUT, kwargs.get("timeout"))
        self.assertTrue(kwargs.get("capture_output"))
        self.assertFalse(kwargs.get("check"))
        for c in list(range(0x20)) + [0x7F]:
            self.assertNotIn(chr(c), argv[2])
            self.assertNotIn(chr(c), argv[3])

        # Non-zero exit code degrades to warning and returns False.
        fail_run = mock.Mock(return_value=subprocess.CompletedProcess(["notify-send"], 2, b"", b"err"))
        with mock.patch.object(alerts.shutil, "which", return_value="/usr/bin/notify-send"), \
                self.assertLogs("tokens.alerts", level="WARNING"):
            self.assertFalse(alerts.notify_linux("hello", runner=fail_run))

        # Launch error / timeout degrades to warning and returns False.
        for exc in (OSError("boom"), subprocess.TimeoutExpired(["notify-send"], 10)):
            err_run = mock.Mock(side_effect=exc)
            with mock.patch.object(alerts.shutil, "which", return_value="/usr/bin/notify-send"), \
                    self.assertLogs("tokens.alerts", level="WARNING"):
                self.assertFalse(alerts.notify_linux("hello", runner=err_run))

        # Missing notify-send falls back to logger.warning without calling subprocess.run.
        with mock.patch.object(alerts.platform, "system", return_value="Linux"), \
                mock.patch.object(alerts.sys, "platform", "linux"), \
                mock.patch.object(alerts.shutil, "which", return_value=None), \
                mock.patch.object(alerts.subprocess, "run") as run_mock, \
                self.assertLogs("tokens.alerts", level="WARNING"):
            self.assertFalse(alerts.default_notifier("fallback $9.00"))
        run_mock.assert_not_called()

    def test_state_recovery_symlink_rejection_permissions_and_cleanup(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_path = root / "alerts-v1.json"

            # Corrupt JSON, non-dict, wrong version / bool version recover to empty.
            for payload in ("{broken", "[]", '"str"', "123", '{"v":true,"notified":{},"recent":[]}', '{"v":99,"notified":{},"recent":[]}'):
                state_path.write_text(payload, encoding="utf-8")
                with self.assertLogs("tokens.alerts", level="WARNING"):
                    loaded = alerts.load_state(state_path)
                self.assertEqual({"v": 1, "notified": {}, "recent": []}, loaded)

            # PermissionError on open recovers to empty.
            with mock.patch.object(alerts.os, "open", side_effect=PermissionError("denied")), \
                    self.assertLogs("tokens.alerts", level="WARNING"):
                self.assertEqual({"v": 1, "notified": {}, "recent": []}, alerts.load_state(state_path))

            # Directory target is refused for both load and save.
            dir_target = root / "dir-as-state"
            dir_target.mkdir()
            with self.assertLogs("tokens.alerts", level="WARNING"):
                self.assertEqual({"v": 1, "notified": {}, "recent": []}, alerts.load_state(dir_target))
            with self.assertLogs("tokens.alerts", level="WARNING"):
                self.assertFalse(alerts.save_state({"v": 1, "notified": {}, "recent": []}, dir_target))

            # Symlink target is refused for both load and save without touching victim file.
            victim = root / "victim.txt"
            victim.write_text('{"v":1,"notified":{"aaaaaaaaaaaaaaaaaaaaaaaa":1.0},"recent":[]}', encoding="utf-8")
            link = root / "link-alerts-v1.json"
            try:
                os.symlink(str(victim), str(link))
            except OSError:
                self.skipTest("symlinks unsupported in this environment")
            with self.assertLogs("tokens.alerts", level="WARNING"):
                self.assertEqual({"v": 1, "notified": {}, "recent": []}, alerts.load_state(link))
            with self.assertLogs("tokens.alerts", level="WARNING"):
                self.assertFalse(alerts.save_state({"v": 1, "notified": {}, "recent": []}, link))
            self.assertEqual(
                '{"v":1,"notified":{"aaaaaaaaaaaaaaaaaaaaaaaa":1.0},"recent":[]}',
                victim.read_text(encoding="utf-8"),
            )
            self.assertEqual([], list(root.glob(".alerts-*")))

            # Ancestor directory symlinks (direct, nested non-existent, and link/..) are refused.
            real_dir = root / "real-dir"
            real_dir.mkdir()
            real_state = real_dir / "alerts-v1.json"
            real_state.write_text('{"v":1,"notified":{"cccccccccccccccccccccccc":2.0},"recent":[]}', encoding="utf-8")
            link_dir = root / "link-dir"
            os.symlink(str(real_dir), str(link_dir))
            for bad_path in (
                link_dir / "alerts-v1.json",
                link_dir / "nested-new" / "alerts-v1.json",
                link_dir / ".." / "real-dir" / "alerts-v1.json",
            ):
                with self.subTest(bad_path=str(bad_path)):
                    with self.assertLogs("tokens.alerts", level="WARNING"):
                        self.assertEqual({"v": 1, "notified": {}, "recent": []}, alerts.load_state(bad_path))
                    with self.assertLogs("tokens.alerts", level="WARNING"):
                        self.assertFalse(alerts.save_state({"v": 1, "notified": {}, "recent": []}, bad_path))
            self.assertFalse((real_dir / "nested-new").exists())
            self.assertEqual(
                '{"v":1,"notified":{"cccccccccccccccccccccccc":2.0},"recent":[]}',
                real_state.read_text(encoding="utf-8"),
            )
            self.assertEqual([], list(real_dir.glob(".alerts-*")))

            # Atomic write enforces 0600 permissions.
            good_path = root / "good-alerts-v1.json"
            valid_key = "a" * 24
            ok = alerts.save_state({"v": 1, "notified": {valid_key: 100.0}, "recent": []}, good_path)
            self.assertTrue(ok)
            if os.name == "posix":
                self.assertEqual(0o600, good_path.stat().st_mode & 0o777)

            # Write failure cleans up temp files and preserves previous state.
            before = good_path.read_text(encoding="utf-8")
            with mock.patch.object(alerts.json, "dump", side_effect=OSError("disk full")), \
                    self.assertLogs("tokens.alerts", level="WARNING"):
                self.assertFalse(alerts.save_state({"v": 1, "notified": {}, "recent": []}, good_path))
            self.assertEqual(before, good_path.read_text(encoding="utf-8"))
            self.assertEqual([], list(root.glob(".alerts-*")))

            # Windows compatibility: load_state and save_state work without os.O_NOFOLLOW/O_NONBLOCK.
            real_open = os.open
            captured_flags = []

            def spy_open(p, flags, *args, **kwargs):
                captured_flags.append(flags)
                return real_open(p, flags, *args, **kwargs)

            orig_nofollow = getattr(os, "O_NOFOLLOW", None)
            orig_nonblock = getattr(os, "O_NONBLOCK", None)
            try:
                if hasattr(os, "O_NOFOLLOW"):
                    delattr(os, "O_NOFOLLOW")
                if hasattr(os, "O_NONBLOCK"):
                    delattr(os, "O_NONBLOCK")
                win_path = root / "win-alerts-v1.json"
                self.assertTrue(alerts.save_state({"v": 1, "notified": {valid_key: 50.0}, "recent": []}, win_path))
                with mock.patch.object(alerts.os, "open", side_effect=spy_open):
                    reloaded_win = alerts.load_state(win_path)
                self.assertEqual({valid_key: 50.0}, reloaded_win["notified"])
                self.assertEqual([os.O_RDONLY], captured_flags)
            finally:
                if orig_nofollow is not None:
                    os.O_NOFOLLOW = orig_nofollow
                if orig_nonblock is not None:
                    os.O_NONBLOCK = orig_nonblock

            # O_NOFOLLOW TOCTOU failure (e.g. ELOOP) degrades to empty state without crashing.
            if hasattr(os, "O_NOFOLLOW"):
                with mock.patch.object(alerts.os, "open", side_effect=OSError(errno.ELOOP, "loop")), \
                        self.assertLogs("tokens.alerts", level="WARNING"):
                    self.assertEqual({"v": 1, "notified": {}, "recent": []}, alerts.load_state(good_path))

    def test_privacy_canary_blocks_user_paths_and_raw_session_ids(self):
        now = datetime(2026, 12, 11, 12, 0, 0, tzinfo=timezone.utc)
        raw_sid = "RAW_SESSION_ID_CANARY_987654"
        mac_path = "/Users/alice/private-repo/secret.py"
        linux_path = "/home/bob/private-repo/secret.py"
        win_path = "C:\\Users\\carol\\private-repo\\secret.py"
        needles = (raw_sid, "/Users/", "/home/", "C:\\Users\\", "alice", "bob", "carol", "private-repo")

        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "alerts-v1.json"
            sent = []
            records = [
                self._rec(
                    now,
                    "12.00",
                    source=mac_path,
                    session=raw_sid,
                    extra={
                        "cwd": linux_path,
                        "project": win_path,
                        "path": mac_path,
                        "prompt": "SECRET_PROMPT",
                    },
                ),
            ]
            env = {alerts.ALERTS_ENV: "1", alerts.ABSOLUTE_ENV: "5"}
            with mock.patch.dict(os.environ, env, clear=True):
                recent = alerts.process_scan(
                    records, now, state_path=state_path,
                    notifier=sent.append, rates=self._rates(),
                )
            self.assertEqual(1, len(sent))
            self.assertEqual(1, len(recent))
            if os.name == "posix":
                self.assertEqual(0o600, state_path.stat().st_mode & 0o777)

            raw_disk = state_path.read_text(encoding="utf-8")
            mem_blob = json.dumps(recent, ensure_ascii=False)
            for blob in (sent[0], mem_blob, raw_disk):
                for needle in needles:
                    self.assertNotIn(needle, blob)
                self.assertNotIn("SECRET_PROMPT", blob)

            # Even a poisoned state dict passed directly to save_state/load_state is scrubbed.
            poisoned = {
                "v": 1,
                "notified": {raw_sid: now.timestamp(), "b" * 24: now.timestamp()},
                "recent": [{
                    "source": mac_path,
                    "label": linux_path,
                    "cost": float("nan"),
                    "baseline": float("inf"),
                    "reason": "p99",
                    "message": f"leak {mac_path} {linux_path} {win_path}",
                    "at": now.isoformat(timespec="seconds"),
                    "at_ts": now.timestamp(),
                    "session_id": raw_sid,
                    "cwd": mac_path,
                }],
            }
            self.assertTrue(alerts.save_state(poisoned, state_path))
            disk_after = state_path.read_text(encoding="utf-8")
            reloaded = alerts.load_state(state_path)
            public_after = alerts._public_recent(reloaded["recent"])
            for blob in (disk_after, json.dumps(reloaded), json.dumps(public_after)):
                for needle in needles:
                    self.assertNotIn(needle, blob)
                self.assertNotIn("NaN", blob)
                self.assertNotIn("Infinity", blob)
            self.assertEqual(["b" * 24], list(reloaded["notified"].keys()))


class _AlertSimHelpers:
    @staticmethod
    def rates():
        return {
            "test-model": [Decimal("1"), Decimal("0"), Decimal("0"), Decimal("0"), Decimal("0")],
        }

    @staticmethod
    def rec(ts, usd, *, source="opencode", session="sess-1", extra=None):
        tokens = int(Decimal(str(usd)) * Decimal(1_000_000))
        row = {
            "source": source,
            "session": session,
            "model": "test-model",
            "ts": ts.isoformat(),
            "input": tokens,
            "output": 0,
            "cache_read": 0,
            "cache_write": 0,
            "thoughts": 0,
            "total": tokens,
            "billing": {
                "v": 1,
                "parts": [tokens, 0, 0, 0, 0],
                "uncertain": False,
            },
        }
        if extra:
            row.update(extra)
        return row


class AlertSeverityTests(unittest.TestCase):
    def test_classify_severity_absolute_exact_decimal(self):
        self.assertEqual(
            "warning",
            alerts.classify_severity(Decimal("5.01"), reason="absolute", threshold=Decimal("5.00")),
        )
        self.assertEqual(
            "warning",
            alerts.classify_severity(
                Decimal("9.9999999999999999999999999"),
                reason="absolute",
                threshold=Decimal("5.00"),
            ),
        )
        self.assertEqual(
            "critical",
            alerts.classify_severity(Decimal("10.00"), reason="absolute", threshold=Decimal("5.00")),
        )
        self.assertEqual(
            "critical",
            alerts.classify_severity(Decimal("12.50"), reason="absolute", threshold=Decimal("5.00")),
        )

    def test_classify_severity_p99_exact_decimal(self):
        # 0.10 * 3 * 2 == 0.60 exactly in Decimal (unlike binary float 0.6000000000000001).
        self.assertEqual(
            "critical",
            alerts.classify_severity(Decimal("0.60"), reason="p99", baseline=Decimal("0.10")),
        )
        self.assertEqual(
            "warning",
            alerts.classify_severity(
                Decimal("0.5999999999999999999999999"),
                reason="p99",
                baseline=Decimal("0.10"),
            ),
        )
        self.assertEqual(
            "warning",
            alerts.classify_severity(Decimal("6.59"), reason="p99", baseline=Decimal("1.10")),
        )
        self.assertEqual(
            "critical",
            alerts.classify_severity(Decimal("6.60"), reason="p99", baseline=Decimal("1.10")),
        )

    def test_classify_severity_rejects_invalid_inputs(self):
        bad_values = (
            None,
            True,
            False,
            Decimal("NaN"),
            Decimal("Infinity"),
            Decimal("-Infinity"),
            Decimal("-1"),
            Decimal("0"),
            float("nan"),
            float("inf"),
            float("-inf"),
            -5.0,
            "10.00",
            Decimal("1000000000001"),
            object(),
        )
        for bad in bad_values:
            self.assertEqual(
                "warning",
                alerts.classify_severity(bad, reason="absolute", threshold=Decimal("5")),
            )
            self.assertEqual(
                "warning",
                alerts.classify_severity(Decimal("100"), reason="absolute", threshold=bad),
            )
            self.assertEqual(
                "warning",
                alerts.classify_severity(Decimal("100"), reason="p99", baseline=bad),
            )
        self.assertEqual(
            "warning",
            alerts.classify_severity(Decimal("100"), reason="unknown", threshold=Decimal("1")),
        )

    def test_evaluate_preserves_4_tuple_contract_and_attaches_severity(self):
        now = datetime(2026, 12, 11, 12, 0, 0, tzinfo=timezone.utc)
        records = [
            _AlertSimHelpers.rec(now - timedelta(days=2), "1.00", session="base"),
            _AlertSimHelpers.rec(now - timedelta(minutes=10), "4.00", session="warn-p99"),
            _AlertSimHelpers.rec(now - timedelta(minutes=10), "6.00", session="crit-p99"),
        ]
        found = alerts.evaluate(records, now, rates=_AlertSimHelpers.rates(), absolute=None)
        self.assertEqual(2, len(found))
        self.assertIsInstance(found[0], tuple)
        self.assertEqual(4, len(found[0]))

        key_0, cost_0, base_0, reason_0 = found[0]
        self.assertEqual(("opencode", "crit-p99"), key_0)
        self.assertEqual(Decimal("6.00"), cost_0)
        self.assertEqual(Decimal("1.00"), base_0)
        self.assertEqual("p99", reason_0)
        self.assertEqual("critical", found[0].severity)
        self.assertEqual(found[0], (("opencode", "crit-p99"), Decimal("6.00"), Decimal("1.00"), "p99"))

        key_1, cost_1, base_1, reason_1 = found[1]
        self.assertEqual(("opencode", "warn-p99"), key_1)
        self.assertEqual(Decimal("4.00"), cost_1)
        self.assertEqual(Decimal("1.00"), base_1)
        self.assertEqual("p99", reason_1)
        self.assertEqual("warning", found[1].severity)

    def test_evaluate_absolute_and_timezone_equivalence(self):
        now_utc = datetime(2026, 12, 11, 12, 0, 0, tzinfo=timezone.utc)
        now_shanghai = now_utc.astimezone(timezone(timedelta(hours=8)))
        records = [
            _AlertSimHelpers.rec(now_utc - timedelta(minutes=10), "9.99", session="s-warn"),
            _AlertSimHelpers.rec(now_utc - timedelta(minutes=10), "10.00", session="s-crit"),
        ]
        res_utc = alerts.evaluate(records, now_utc, rates=_AlertSimHelpers.rates(), absolute=Decimal("5"))
        res_sh = alerts.evaluate(records, now_shanghai, rates=_AlertSimHelpers.rates(), absolute=Decimal("5"))
        self.assertEqual(res_utc, res_sh)
        self.assertEqual(["critical", "warning"], [ev.severity for ev in res_utc])
        self.assertEqual(["critical", "warning"], [ev.severity for ev in res_sh])

    def test_process_scan_persists_severity_and_handles_legacy_or_poisoned_entries(self):
        now = datetime(2026, 12, 11, 12, 0, 0, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "alerts-v1.json"
            records = [
                _AlertSimHelpers.rec(now - timedelta(minutes=5), "12.00", session="s-crit"),
                _AlertSimHelpers.rec(now - timedelta(minutes=5), "7.00", session="s-warn"),
            ]
            env = {alerts.ALERTS_ENV: "1", alerts.ABSOLUTE_ENV: "5"}
            sent = []
            with mock.patch.dict(os.environ, env, clear=True):
                recent = alerts.process_scan(
                    records, now, state_path=state_path, notifier=sent.append, rates=_AlertSimHelpers.rates(),
                )
            self.assertEqual(2, len(sent))
            self.assertEqual(["critical", "warning"], [item["severity"] for item in recent])

            reloaded = alerts.load_state(state_path)
            self.assertEqual(["critical", "warning"], [item["severity"] for item in reloaded["recent"]])

            # Legacy state without severity derives p99 severity and defaults absolute to warning.
            legacy = {
                "v": 1,
                "notified": {},
                "recent": [
                    {
                        "source": "opencode",
                        "label": "OpenCode",
                        "cost": 8.4,
                        "baseline": 1.1,
                        "reason": "p99",
                        "message": "legacy p99",
                        "at": now.isoformat(timespec="seconds"),
                        "at_ts": now.timestamp(),
                    },
                    {
                        "source": "opencode",
                        "label": "OpenCode",
                        "cost": 50.0,
                        "baseline": 0.0,
                        "reason": "absolute",
                        "severity": "/Users/alice/secret",
                        "message": "legacy abs",
                        "at": now.isoformat(timespec="seconds"),
                        "at_ts": (now - timedelta(minutes=1)).timestamp(),
                    },
                ],
            }
            self.assertTrue(alerts.save_state(legacy, state_path))
            disk = state_path.read_text(encoding="utf-8")
            self.assertNotIn("/Users/alice", disk)
            reloaded_legacy = alerts.load_state(state_path)
            self.assertEqual("critical", reloaded_legacy["recent"][0]["severity"])
            self.assertEqual("warning", reloaded_legacy["recent"][1]["severity"])

            # Plain 4-tuple returned by a patched evaluate() still gets severity attached.
            plain_events = [(("opencode", "patched"), Decimal("10.00"), Decimal("0"), "absolute")]
            with mock.patch.dict(os.environ, env, clear=True), \
                    mock.patch.object(alerts, "evaluate", return_value=plain_events):
                patched_recent = alerts.process_scan(
                    [], now + timedelta(minutes=5), state_path=state_path,
                    notifier=sent.append, rates=_AlertSimHelpers.rates(),
                )
            self.assertEqual("critical", patched_recent[0]["severity"])


class AlertSimulationTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 11, 12, 0, 0, tzinfo=timezone.utc)
        self.rates = _AlertSimHelpers.rates()

    def test_simulate_zero_side_effects_when_state_dir_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing_dir = Path(tmp) / "does-not-exist"
            state_path = missing_dir / "alerts-v1.json"
            records = [_AlertSimHelpers.rec(self.now - timedelta(minutes=5), "12.00", session="s1")]
            env = {alerts.ALERTS_ENV: "1", alerts.ABSOLUTE_ENV: "5"}
            with mock.patch.dict(os.environ, env, clear=True), \
                    mock.patch.object(alerts, "save_state") as save_mock, \
                    mock.patch.object(alerts, "default_notifier") as notify_mock, \
                    mock.patch.object(alerts, "notify_macos") as mac_mock, \
                    mock.patch.object(alerts, "notify_linux") as linux_mock, \
                    mock.patch.object(alerts.subprocess, "run") as run_mock:
                diag = alerts.simulate_alerts(
                    records, self.now, state_path=state_path, rates=self.rates,
                )
            save_mock.assert_not_called()
            notify_mock.assert_not_called()
            mac_mock.assert_not_called()
            linux_mock.assert_not_called()
            run_mock.assert_not_called()
            self.assertFalse(missing_dir.exists())
            self.assertFalse(state_path.exists())
            self.assertTrue(diag["enabled"])
            self.assertEqual(1, diag["session_count"])
            self.assertEqual("critical", diag["highest_severity"])
            self.assertEqual(1, len(diag["would_fire"]))
            self.assertEqual([], diag["suppressed"])
            item = diag["would_fire"][0]
            self.assertEqual("opencode", item["source"])
            self.assertEqual("absolute", item["reason"])
            self.assertEqual("critical", item["severity"])
            self.assertEqual(12.0, item["cost"])
            json.dumps(diag, allow_nan=False)

    def test_simulate_disabled_and_ignore_enabled_with_cooldown(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "alerts-v1.json"
            cooled_key = alerts._session_key("opencode", "s-cooled")
            state = {
                "v": 1,
                "notified": {cooled_key: (self.now - timedelta(hours=23, minutes=59)).timestamp()},
                "recent": [],
            }
            self.assertTrue(alerts.save_state(state, state_path))
            before_bytes = state_path.read_bytes()

            records = [
                _AlertSimHelpers.rec(self.now - timedelta(minutes=5), "12.00", session="s-cooled"),
                _AlertSimHelpers.rec(self.now - timedelta(minutes=5), "7.00", session="s-warn"),
                _AlertSimHelpers.rec(self.now - timedelta(minutes=5), "1.00", session="s-normal"),
            ]

            with mock.patch.dict(os.environ, {alerts.ABSOLUTE_ENV: "5"}, clear=True):
                with mock.patch.object(alerts, "load_state") as load_mock:
                    diag_off = alerts.simulate_alerts(
                        records, self.now, state_path=state_path, rates=self.rates,
                    )
                load_mock.assert_not_called()
                diag_force = alerts.simulate_alerts(
                    records, self.now, state_path=state_path, rates=self.rates, ignore_enabled=True,
                )

            self.assertEqual(before_bytes, state_path.read_bytes())

            self.assertFalse(diag_off["enabled"])
            self.assertEqual(3, diag_off["session_count"])
            self.assertEqual([], diag_off["would_fire"])
            self.assertEqual("none", diag_off["highest_severity"])
            self.assertEqual(
                ["disabled", "disabled"],
                [item["suppression_reason"] for item in diag_off["suppressed"]],
            )

            self.assertFalse(diag_force["enabled"])
            self.assertEqual(3, diag_force["session_count"])
            self.assertEqual("warning", diag_force["highest_severity"])
            self.assertEqual(1, len(diag_force["would_fire"]))
            self.assertEqual("warning", diag_force["would_fire"][0]["severity"])
            self.assertEqual(1, len(diag_force["suppressed"]))
            self.assertEqual("cooldown", diag_force["suppressed"][0]["suppression_reason"])
            self.assertEqual("critical", diag_force["suppressed"][0]["severity"])

            # After 24h01m cooldown expires, both sessions would fire.
            later = self.now + timedelta(hours=24, minutes=1)
            records_later = [_AlertSimHelpers.rec(later - timedelta(minutes=5), "12.00", session="s-cooled")]
            with mock.patch.dict(os.environ, {alerts.ALERTS_ENV: "1", alerts.ABSOLUTE_ENV: "5"}, clear=True):
                diag_later = alerts.simulate_alerts(
                    records_later, later, state_path=state_path, rates=self.rates,
                )
            self.assertEqual(1, len(diag_later["would_fire"]))
            self.assertEqual([], diag_later["suppressed"])
            self.assertEqual("critical", diag_later["highest_severity"])

    def test_simulate_absolute_override_and_invalid_threshold_no_env_fallback(self):
        records = [_AlertSimHelpers.rec(self.now - timedelta(minutes=5), "8.00", session="s1")]
        env = {alerts.ALERTS_ENV: "1", alerts.ABSOLUTE_ENV: "5"}
        with mock.patch.dict(os.environ, env, clear=True):
            from_env = alerts.simulate_alerts(records, self.now, rates=self.rates)
            self.assertEqual(1, len(from_env["would_fire"]))

            higher = alerts.simulate_alerts(
                records, self.now, rates=self.rates, absolute=Decimal("10"),
            )
            self.assertEqual([], higher["would_fire"])
            self.assertEqual("none", higher["highest_severity"])

            bad_explicit = alerts.simulate_alerts(
                records, self.now, rates=self.rates, absolute=float("nan"),
            )
            self.assertEqual([], bad_explicit["would_fire"])

    def test_simulate_privacy_canary_and_strict_json(self):
        raw_sid = "RAW_SESSION_ID_SIM_987654"
        mac_path = "/Users/alice/private-repo/secret.py"
        linux_path = "/home/bob/private-repo/secret.py"
        win_path = "C:\\Users\\carol\\private-repo\\secret.py"
        needles = (raw_sid, "/Users/", "/home/", "C:\\Users\\", "alice", "bob", "carol", "private-repo", "SECRET_PROMPT")
        short_sid = "SHORT_RAW_SESSION_42"
        records = [
            _AlertSimHelpers.rec(
                self.now - timedelta(minutes=5),
                "12.00",
                source=mac_path,
                session=raw_sid,
                extra={
                    "cwd": linux_path,
                    "project": win_path,
                    "path": mac_path,
                    "prompt": "SECRET_PROMPT",
                },
            ),
            _AlertSimHelpers.rec(
                self.now - timedelta(minutes=5),
                "11.00",
                source=short_sid,
                session=short_sid,
            ),
        ]
        with mock.patch.dict(os.environ, {alerts.ALERTS_ENV: "1"}, clear=True):
            diag = alerts.simulate_alerts(
                records, self.now, rates=self.rates, absolute=Decimal("5"),
            )
        blob = json.dumps(diag, ensure_ascii=False, allow_nan=False)
        for needle in needles + (short_sid,):
            self.assertNotIn(needle, blob)
        self.assertEqual("unknown", diag["would_fire"][0]["source"])
        self.assertEqual("[redacted]", diag["would_fire"][1]["label"])

    def test_simulate_non_finite_now_and_corrupt_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "alerts-v1.json"
            state_path.write_text("{corrupt", encoding="utf-8")
            records = [_AlertSimHelpers.rec(self.now - timedelta(minutes=5), "6.00", session="s1")]
            with mock.patch.dict(os.environ, {alerts.ALERTS_ENV: "1", alerts.ABSOLUTE_ENV: "5"}, clear=True), \
                    self.assertLogs("tokens.alerts", level="WARNING"):
                diag = alerts.simulate_alerts(
                    records, self.now, state_path=state_path, rates=self.rates,
                )
            self.assertEqual(1, len(diag["would_fire"]))
            self.assertEqual("warning", diag["highest_severity"])

        fake_now = mock.Mock(tzinfo=timezone.utc)
        fake_now.timestamp.return_value = float("inf")
        with mock.patch.dict(os.environ, {alerts.ALERTS_ENV: "1"}, clear=True):
            empty_diag = alerts.simulate_alerts([], fake_now, rates=self.rates)
        self.assertEqual(
            {
                "enabled": True,
                "would_fire": [],
                "suppressed": [],
                "session_count": 0,
                "highest_severity": "none",
            },
            empty_diag,
        )


class AlertHistorySummaryTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 11, 12, 0, 0, tzinfo=timezone.utc)

    def test_empty_or_missing_state_returns_zero_summary(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "nope" / "alerts-v1.json"
            summary = alerts.summarize_alert_history(missing, now=self.now)
            self.assertFalse(missing.parent.exists())
            self.assertEqual(
                {
                    "total": 0,
                    "in_window": 0,
                    "window_hours": 24.0,
                    "max_cost": 0.0,
                    "by_source": {},
                    "by_reason": {"absolute": 0, "p99": 0},
                    "by_severity": {"critical": 0, "warning": 0},
                },
                summary,
            )
            json.dumps(summary, allow_nan=False)

    def test_buckets_window_and_max_cost(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "alerts-v1.json"
            state = {
                "v": 1,
                "notified": {},
                "recent": [
                    {
                        "source": "opencode",
                        "label": "OpenCode",
                        "cost": 12.5,
                        "baseline": 1.0,
                        "reason": "absolute",
                        "severity": "critical",
                        "message": "m1",
                        "at": (self.now - timedelta(hours=1)).isoformat(timespec="seconds"),
                        "at_ts": (self.now - timedelta(hours=1)).timestamp(),
                    },
                    {
                        "source": "claude",
                        "label": "Claude Code",
                        "cost": 4.25,
                        "baseline": 1.0,
                        "reason": "p99",
                        "severity": "warning",
                        "message": "m2",
                        "at": (self.now - timedelta(hours=23, minutes=59)).isoformat(timespec="seconds"),
                        "at_ts": (self.now - timedelta(hours=23, minutes=59)).timestamp(),
                    },
                    {
                        "source": "opencode",
                        "label": "OpenCode",
                        "cost": 30.0,
                        "baseline": 2.0,
                        "reason": "p99",
                        "severity": "critical",
                        "message": "m3",
                        "at": (self.now - timedelta(hours=24)).isoformat(timespec="seconds"),
                        "at_ts": (self.now - timedelta(hours=24)).timestamp(),
                    },
                    {
                        "source": "codex",
                        "label": "Codex",
                        "cost": 9.0,
                        "baseline": 0.0,
                        "reason": "absolute",
                        "severity": "warning",
                        "message": "m4",
                        "at": (self.now + timedelta(minutes=5)).isoformat(timespec="seconds"),
                        "at_ts": (self.now + timedelta(minutes=5)).timestamp(),
                    },
                ],
            }
            self.assertTrue(alerts.save_state(state, state_path))
            summary = alerts.summarize_alert_history(state_path, now=self.now, window_hours=24)
            self.assertEqual(4, summary["total"])
            self.assertEqual(2, summary["in_window"])
            self.assertEqual(24.0, summary["window_hours"])
            self.assertEqual(30.0, summary["max_cost"])
            self.assertEqual({"claude": 1, "codex": 1, "opencode": 2}, summary["by_source"])
            self.assertEqual({"absolute": 2, "p99": 2}, summary["by_reason"])
            self.assertEqual({"critical": 2, "warning": 2}, summary["by_severity"])
            json.dumps(summary, allow_nan=False)

            short = alerts.summarize_alert_history(state_path, now=self.now, window_hours=2)
            self.assertEqual(1, short["in_window"])
            zero = alerts.summarize_alert_history(state_path, now=self.now, window_hours=0)
            self.assertEqual(0, zero["in_window"])

    def test_degrades_safely_on_malformed_state_and_bad_args(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            corrupt = root / "corrupt.json"
            for payload in ("{bad", "[]", '{"v":true,"notified":{},"recent":[]}', '{"v":99,"notified":{},"recent":[]}'):
                corrupt.write_text(payload, encoding="utf-8")
                with self.assertLogs("tokens.alerts", level="WARNING"):
                    summary = alerts.summarize_alert_history(corrupt, now=self.now)
                self.assertEqual(0, summary["total"])
                self.assertEqual(0, summary["in_window"])
                json.dumps(summary, allow_nan=False)

            dir_path = root / "as-dir"
            dir_path.mkdir()
            with self.assertLogs("tokens.alerts", level="WARNING"):
                self.assertEqual(0, alerts.summarize_alert_history(dir_path, now=self.now)["total"])

            for bad_window in (True, False, -5, float("nan"), float("inf"), "bad"):
                summary = alerts.summarize_alert_history(corrupt, now=self.now, window_hours=bad_window)
                self.assertEqual(24.0, summary["window_hours"])
            huge = alerts.summarize_alert_history(corrupt, now=self.now, window_hours=10**12)
            self.assertEqual(87600.0, huge["window_hours"])

            poisoned = {
                "v": 1,
                "notified": {},
                "recent": [
                    "not-a-dict",
                    {"at_ts": float("nan"), "cost": 5.0},
                    {"at_ts": True, "cost": 5.0},
                    {
                        "source": "/Users/alice/repo",
                        "cost": float("nan"),
                        "baseline": float("inf"),
                        "reason": "bogus",
                        "severity": "extreme",
                        "message": "/Users/alice/secret",
                        "at_ts": self.now.timestamp(),
                    },
                ],
            }
            with mock.patch.object(alerts, "load_state", return_value=poisoned):
                summary = alerts.summarize_alert_history(now=self.now)
            self.assertEqual(1, summary["total"])
            self.assertEqual(1, summary["in_window"])
            self.assertEqual(0.0, summary["max_cost"])
            self.assertEqual({"unknown": 1}, summary["by_source"])
            self.assertEqual({"absolute": 0, "p99": 1}, summary["by_reason"])
            self.assertEqual({"critical": 0, "warning": 1}, summary["by_severity"])
            blob = json.dumps(summary, allow_nan=False)
            self.assertNotIn("/Users/alice", blob)


class ConfigLazyTimezoneTests(unittest.TestCase):
    def _subprocess_env(self, tmp):
        env = {
            "HOME": tmp,
            "PATH": os.environ.get("PATH", ""),
            "PYTHONPATH": str(SRC),
        }
        if "TZ" in os.environ:
            env["TZ"] = os.environ["TZ"]
        for key in ("USERPROFILE", "SystemRoot", "PATHEXT"):
            if key in os.environ:
                env[key] = os.environ[key]
        env.setdefault("USERPROFILE", tmp)
        return env

    def _run_py(self, code, tmp):
        proc = subprocess.run(
            [sys.executable, "-c", code],
            env=self._subprocess_env(tmp),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(
            0,
            proc.returncode,
            f"subprocess failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
        )
        return proc

    def test_config_has_no_top_level_zoneinfo_import_or_eager_tz(self):
        import ast

        source = (SRC / "tokens_cli" / "config.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        for node in tree.body:
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertFalse(
                        alias.name == "zoneinfo" or alias.name.startswith("zoneinfo."),
                        f"unexpected top-level import: {alias.name}",
                    )
            elif isinstance(node, ast.ImportFrom):
                self.assertNotEqual(
                    "zoneinfo",
                    node.module,
                    "config.py must not eagerly import from zoneinfo at module top level",
                )
            elif isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        self.assertNotEqual(
                            "TZ",
                            target.id,
                            "config.py must not eagerly assign TZ at module top level",
                        )

    def test_cold_import_skips_zoneinfo_and_caches_lazy_tz(self):
        code = (
            "import json, sys\n"
            "import tokens_cli.config as config\n"
            "loaded_before = {m: (m in sys.modules) for m in ('zoneinfo', '_zoneinfo', 'tzdata')}\n"
            "tz_in_dict_before = 'TZ' in config.__dict__\n"
            "tz1 = config.TZ\n"
            "tz2 = config.TZ\n"
            "print(json.dumps({\n"
            "    'loaded_before': loaded_before,\n"
            "    'tz_in_dict_before': tz_in_dict_before,\n"
            "    'tz_in_dict_after': 'TZ' in config.__dict__,\n"
            "    'same_obj': tz1 is tz2,\n"
            "    'tz_name': config.timezone_name(),\n"
            "}))\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            proc = self._run_py(code, tmp)
        payload = json.loads(proc.stdout)
        self.assertEqual(
            {"zoneinfo": False, "_zoneinfo": False, "tzdata": False},
            payload["loaded_before"],
        )
        self.assertFalse(payload["tz_in_dict_before"])
        self.assertTrue(payload["tz_in_dict_after"])
        self.assertTrue(payload["same_obj"])
        self.assertTrue(payload["tz_name"])

    def test_set_timezone_and_direct_assignment_bypass_system_probe(self):
        code = (
            "from datetime import timezone\n"
            "from unittest import mock\n"
            "import tokens_cli.config as config\n"
            "with mock.patch.object(config, '_system_timezone', side_effect=AssertionError('must not probe')):\n"
            "    config.set_timezone('UTC')\n"
            "    assert config.timezone_name() == 'UTC'\n"
            "    assert config.TZ.key == 'UTC'\n"
            "    del config.TZ\n"
            "    config.TZ = timezone.utc\n"
            "    assert config.TZ is timezone.utc\n"
            "    assert config.timezone_name() == 'UTC'\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            self._run_py(code, tmp)

    def test_from_import_zoneinfo_and_mock_patch_restore(self):
        code = (
            "from datetime import timezone\n"
            "from unittest import mock\n"
            "from tokens_cli.config import ZoneInfo, ZoneInfoNotFoundError\n"
            "import tokens_cli.config as config\n"
            "assert 'ZoneInfo' in config.__dict__\n"
            "assert 'ZoneInfoNotFoundError' in config.__dict__\n"
            "assert ZoneInfo('UTC').key == 'UTC'\n"
            "try:\n"
            "    ZoneInfo('Mars/Olympus')\n"
            "except ZoneInfoNotFoundError:\n"
            "    pass\n"
            "else:\n"
            "    raise AssertionError('expected ZoneInfoNotFoundError')\n"
            "with mock.patch('tokens_cli.config.TZ', timezone.utc):\n"
            "    assert config.TZ is timezone.utc\n"
            "    assert config.timezone_name() == 'UTC'\n"
            "restored = config.TZ\n"
            "with mock.patch('tokens_cli.config.TZ', timezone.utc):\n"
            "    assert config.TZ is timezone.utc\n"
            "assert config.TZ is restored\n"
            "try:\n"
            "    getattr(config, 'NO_SUCH_ATTR_FOR_TEST')\n"
            "except AttributeError:\n"
            "    pass\n"
            "else:\n"
            "    raise AssertionError('expected AttributeError')\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            self._run_py(code, tmp)


class ConfigSourcePathsTests(unittest.TestCase):
    def test_resolve_ccr_db_matches_ccr_usage_semantics(self):
        from tokens_cli import ccr_usage

        with tempfile.TemporaryDirectory() as tmp:
            fake_home = os.path.join(tmp, "home")
            expected_default = os.path.normpath(
                os.path.join(fake_home, ".claude-code-router", "app-data", "usage.sqlite")
            )
            self.assertEqual(expected_default, config.resolve_ccr_db(env={}, home=fake_home))
            self.assertEqual(
                ccr_usage.resolve_db_path(env={}, home=fake_home),
                config.resolve_ccr_db(env={}, home=fake_home),
            )
            self.assertEqual(
                expected_default,
                config.resolve_ccr_db(env={"TOKENS_CCR_DB": "   "}, home=Path(fake_home)),
            )

            # Direct file override
            custom_file = os.path.join(tmp, "custom.sqlite")
            env_file = {"TOKENS_CCR_DB": f"  {custom_file}  "}
            self.assertEqual(
                ccr_usage.resolve_db_path(env=env_file, home=fake_home),
                config.resolve_ccr_db(env=env_file, home=fake_home),
            )

            # Directory override: empty dir defaults to direct usage.sqlite
            empty_dir = os.path.join(tmp, "empty-ccr")
            os.makedirs(empty_dir)
            self.assertEqual(
                os.path.normpath(os.path.join(empty_dir, "usage.sqlite")),
                config.resolve_ccr_db(env={"TOKENS_CCR_DB": empty_dir}, home=fake_home),
            )

            # Directory override: nested app-data/usage.sqlite
            nested_dir = os.path.join(tmp, "nested-ccr")
            nested_db = os.path.join(nested_dir, "app-data", "usage.sqlite")
            os.makedirs(os.path.dirname(nested_db))
            Path(nested_db).write_bytes(b"")
            self.assertEqual(
                os.path.normpath(nested_db),
                config.resolve_ccr_db(env={"TOKENS_CCR_DB": nested_dir}, home=fake_home),
            )

            # Directory override: direct usage.sqlite wins over nested
            direct_db = os.path.join(nested_dir, "usage.sqlite")
            Path(direct_db).write_bytes(b"")
            self.assertEqual(
                os.path.normpath(direct_db),
                config.resolve_ccr_db(env={"TOKENS_CCR_DB": nested_dir}, home=fake_home),
            )
            self.assertEqual(
                ccr_usage.resolve_db_path(env={"TOKENS_CCR_DB": nested_dir}, home=fake_home),
                config.resolve_ccr_db(env={"TOKENS_CCR_DB": nested_dir}, home=fake_home),
            )

            # NUL-byte and OS-error safety
            self.assertEqual("", config.resolve_ccr_db(env={"TOKENS_CCR_DB": "bad\x00.sqlite"}, home=fake_home))
            self.assertEqual("", config.resolve_ccr_db(env={}, home=fake_home + "\x00"))
            self.assertEqual(expected_default, config.resolve_ccr_db(env={"TOKENS_CCR_DB": 123}, home=fake_home))
            with mock.patch.object(config.os.path, "isdir", side_effect=OSError("boom")):
                self.assertEqual("", config.resolve_ccr_db(env={"TOKENS_CCR_DB": custom_file}, home=fake_home))

            # Caller env is not mutated
            env_snapshot = dict(env_file)
            config.resolve_ccr_db(env=env_file, home=fake_home)
            self.assertEqual(env_snapshot, env_file)

    def test_inspect_source_paths_schema_order_privacy_and_env_overrides(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake_home = os.path.join(tmp, "private_home_marker")
            os.makedirs(fake_home)
            before_entries = set(os.listdir(fake_home))

            # Empty env: all defaults, zero detected, zero host path leakage
            env = {}
            report = config.inspect_source_paths(env=env, home=fake_home, platform="darwin")
            self.assertEqual({}, env)
            self.assertEqual(config.CONFIG_SOURCE_PATHS_SCHEMA, report["schema"])
            self.assertEqual(8, report["total_sources"])
            self.assertEqual(0, report["detected_sources"])
            self.assertEqual(0, report["env_override_sources"])
            names = [row["source"] for row in report["sources"]]
            self.assertEqual(
                ["claude", "codex", "gemini", "opencode", "cline", "pi", "qwen", "ccr"],
                names,
            )
            serialized = json.dumps(report, allow_nan=False)
            self.assertNotIn("private_home_marker", serialized)
            self.assertNotIn(tmp, serialized)

            by_name = {row["source"]: row for row in report["sources"]}
            self.assertEqual("dir", by_name["claude"]["kind"])
            self.assertEqual("file", by_name["opencode"]["kind"])
            self.assertEqual("file", by_name["ccr"]["kind"])
            self.assertEqual(15, by_name["cline"]["candidate_count"])
            self.assertEqual(2, by_name["codex"]["candidate_count"])
            self.assertEqual(2, by_name["qwen"]["candidate_count"])
            self.assertEqual(1, by_name["claude"]["candidate_count"])
            self.assertEqual(1, by_name["ccr"]["candidate_count"])
            self.assertEqual(set(by_name["opencode"]["env_vars"]), {"XDG_DATA_HOME", "OPENCODE_DB"})
            self.assertNotIn("OPENCODE_DATA_DIR", serialized)
            # Zero disk writes inside fake_home
            self.assertEqual(before_entries, set(os.listdir(fake_home)))

            # Create real dirs/files and override via env
            claude_dir = os.path.join(tmp, "claude_secret_dir")
            os.makedirs(os.path.join(claude_dir, "projects"))
            ccr_file = os.path.join(tmp, "ccr_secret_dir", "custom.sqlite")
            os.makedirs(os.path.dirname(ccr_file))
            Path(ccr_file).write_bytes(b"sqlite")
            cline_dir = os.path.join(tmp, "cline_secret_dir")
            os.makedirs(cline_dir)

            override_env = {
                "CLAUDE_CONFIG_DIR": claude_dir,
                "OPENCODE_DB": ":memory:",  # ignored by resolve_opencode_db
                "OPENCODE_DATA_DIR": os.path.join(tmp, "ignored_fake_env"),
                "TOKENS_CLINE_DIR": cline_dir,
                "TOKENS_CCR_DB": ccr_file,
                "APPDATA": os.path.join(tmp, "win_appdata_ignored_on_darwin"),
            }
            snap = dict(override_env)
            over_report = config.inspect_source_paths(env=override_env, home=fake_home)
            self.assertEqual(snap, override_env)
            over_json = json.dumps(over_report, allow_nan=False)
            for secret in (tmp, "claude_secret_dir", "ccr_secret_dir", "cline_secret_dir", "custom.sqlite"):
                self.assertNotIn(secret, over_json)

            over_by_name = {row["source"]: row for row in over_report["sources"]}
            self.assertEqual("env", over_by_name["claude"]["configured_via"])
            self.assertEqual("$CLAUDE_CONFIG_DIR/projects", over_by_name["claude"]["display_path"])
            self.assertTrue(over_by_name["claude"]["exists"])
            self.assertEqual("default", over_by_name["opencode"]["configured_via"])
            self.assertEqual("env", over_by_name["cline"]["configured_via"])
            self.assertEqual("$TOKENS_CLINE_DIR", over_by_name["cline"]["display_path"])
            self.assertEqual(1, over_by_name["cline"]["candidate_count"])
            self.assertEqual(1, over_by_name["cline"]["existing_count"])
            self.assertEqual("env", over_by_name["ccr"]["configured_via"])
            self.assertEqual("$TOKENS_CCR_DB", over_by_name["ccr"]["display_path"])
            self.assertTrue(over_by_name["ccr"]["exists"])
            self.assertEqual(3, over_report["env_override_sources"])
            self.assertEqual(3, over_report["detected_sources"])

            # Platform-specific cline env handling
            win_report = config.inspect_source_paths(
                env={"APPDATA": "C:\\Users\\demo\\AppData\\Roaming", "XDG_CONFIG_HOME": "/ignored"},
                home="C:\\Users\\demo",
                platform="win32",
            )
            win_cline = {r["source"]: r for r in win_report["sources"]}["cline"]
            self.assertEqual("env", win_cline["configured_via"])
            self.assertIn("APPDATA", win_cline["env_vars"])
            self.assertNotIn("demo", json.dumps(win_report, allow_nan=False))

            linux_report = config.inspect_source_paths(
                env={"XDG_CONFIG_HOME": "/custom/cfg", "APPDATA": "C:\\ignored"},
                home="/custom/home",
                platform="linux",
            )
            linux_cline = {r["source"]: r for r in linux_report["sources"]}["cline"]
            self.assertEqual("env", linux_cline["configured_via"])
            self.assertIn("XDG_CONFIG_HOME", linux_cline["env_vars"])
            self.assertNotIn("/custom", json.dumps(linux_report, allow_nan=False))

    def test_inspect_source_paths_symlinks_type_mismatch_and_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake_home = os.path.join(tmp, "home")
            os.makedirs(fake_home)

            # Dangling symlink for claude projects
            claude_root = os.path.join(tmp, "claude_root")
            os.makedirs(claude_root)
            dangling = os.path.join(claude_root, "projects")
            os.symlink(os.path.join(tmp, "does-not-exist"), dangling)

            # Valid symlink to real file for ccr (must report is_symlink=True, exists=False)
            real_db = os.path.join(tmp, "real.sqlite")
            Path(real_db).write_bytes(b"db")
            link_db = os.path.join(tmp, "link.sqlite")
            os.symlink(real_db, link_db)

            # Type mismatch: directory where file expected (opencode)
            opencode_as_dir = os.path.join(tmp, "opencode_dir")
            os.makedirs(opencode_as_dir)

            # Type mismatch: file where dir expected (pi)
            pi_root = os.path.join(tmp, "pi_root")
            os.makedirs(pi_root)
            Path(os.path.join(pi_root, "sessions")).write_bytes(b"not-a-dir")

            env = {
                "CLAUDE_CONFIG_DIR": claude_root,
                "TOKENS_CCR_DB": link_db,
                "OPENCODE_DB": opencode_as_dir,
                "PI_CODING_AGENT_DIR": pi_root,
                "GEMINI_CLI_HOME": os.path.join(tmp, "bad\x00path"),
            }
            report = config.inspect_source_paths(env=env, home=fake_home)
            by_name = {row["source"]: row for row in report["sources"]}

            self.assertFalse(by_name["claude"]["exists"])
            self.assertTrue(by_name["claude"]["is_symlink"])
            self.assertFalse(by_name["ccr"]["exists"])
            self.assertTrue(by_name["ccr"]["is_symlink"])
            self.assertFalse(by_name["opencode"]["exists"])
            self.assertFalse(by_name["opencode"]["is_symlink"])
            self.assertFalse(by_name["pi"]["exists"])
            self.assertFalse(by_name["pi"]["is_symlink"])
            self.assertFalse(by_name["gemini"]["exists"])
            self.assertFalse(by_name["gemini"]["is_symlink"])

            # PermissionError / OSError safety
            with mock.patch.object(config.os, "lstat", side_effect=PermissionError("denied")):
                denied = config.inspect_source_paths(env=env, home=fake_home)
            self.assertEqual(0, denied["detected_sources"])

    def test_render_source_paths_markdown_bilingual_and_redaction(self):
        with tempfile.TemporaryDirectory() as tmp:
            report = config.inspect_source_paths(env={}, home=tmp, platform="darwin")
            snap = json.dumps(report, sort_keys=True)

            en_md = config.render_source_paths_markdown(report, lang="en")
            zh_md = config.render_source_paths_markdown(report, lang="zh")
            self.assertEqual(snap, json.dumps(report, sort_keys=True))

            # EN strictly ASCII / cp1252-safe with no en/em dash or arrows
            en_md.encode("ascii")
            en_md.encode("cp1252")
            for forbidden in ("\u2013", "\u2014", "\u2192"):
                self.assertNotIn(forbidden, en_md)

            # Safe placeholders preserved
            for placeholder in (
                "~/.claude/projects",
                "~/.codex/sessions",
                "~/.claude-code-router/app-data/usage.sqlite",
                "~/Library/Application Support/{editor}/User/globalStorage/{ext}/tasks",
            ):
                self.assertIn(placeholder, en_md)
                self.assertIn(placeholder, zh_md)

            # Constant column count across every table row
            for md in (en_md, zh_md):
                table_lines = [line for line in md.splitlines() if line.startswith("|")]
                self.assertGreaterEqual(len(table_lines), 10)
                col_counts = {line.count("|") for line in table_lines}
                self.assertEqual(1, len(col_counts))

            # Red-team poisoned report
            poisoned = {
                "schema": "tokens.config_source_paths.v1",
                "total_sources": 10**400,
                "detected_sources": float("nan"),
                "env_override_sources": True,
                "sources": [
                    {
                        "source": "\x1b]52;c;evil\x07\x1b(B\x9b31mclaude\x9d0;unterm",
                        "kind": "dir|\ninjected",
                        "configured_via": "env`break`\\pipe",
                        "env_vars": [
                            "CLAUDE_CONFIG_DIR",
                            "https://example.com/a/b openai/gpt-5 2026/12/29",
                        ],
                        "display_path": (
                            "~/.claude/projects "
                            "/Users/alice/secret "
                            "~alice/.claude/projects "
                            "~/private/notes.txt "
                            "~/.claude/projects/secret-repo "
                            "file:///Users/bob/Program Files (x86)/app.db "
                            "C:\\Program Files (x86)\\My.App v2\\Node.js Projects\\data.db "
                            "\\\\fileserver\\share\\secret.db "
                            "\u202e\u200b\u2028\u2029"
                        ),
                        "exists": "yes",
                        "is_symlink": 1,
                        "candidate_count": 10**5000,
                        "existing_count": float("inf"),
                    },
                    "not-a-dict",
                ],
            }
            en_poison = config.render_source_paths_markdown(poisoned, lang="en")
            zh_poison = config.render_source_paths_markdown(poisoned, lang="zh")
            en_poison.encode("ascii")
            en_poison.encode("cp1252")

            for secret in (
                "alice",
                "bob",
                "fileserver",
                "Program Files",
                "My.App",
                "Node.js Projects",
                "private/notes.txt",
                "secret-repo",
                "\x1b",
                "\x9b",
                "\x9d",
                "\u202e",
                "\u200b",
                "\u2028",
                "\u2029",
            ):
                self.assertNotIn(secret, en_poison)
                self.assertNotIn(secret, zh_poison)

            # Preserved benign tokens & safe placeholder
            for kept in ("~/.claude/projects", "https://example.com/a/b", "openai/gpt-5", "2026/12/29", "[path]"):
                self.assertIn(kept, en_poison)
                self.assertIn(kept, zh_poison)

            # Constant GFM column count even with injected |, \, `, and newlines
            for md in (en_poison, zh_poison):
                table_lines = [line for line in md.splitlines() if line.startswith("|")]
                self.assertEqual(3, len(table_lines))  # header + sep + 1 valid row
                for line in table_lines:
                    # Count unescaped pipes outside backslash pairs
                    unescaped = 0
                    idx = 0
                    while idx < len(line):
                        if line[idx] == "\\":
                            idx += 2
                            continue
                        if line[idx] == "|":
                            unescaped += 1
                        idx += 1
                    self.assertEqual(9, unescaped)

            # Malformed root objects degrade cleanly
            for bad in (None, "str", [], 123, {"sources": ["bad", None]}):
                out_en = config.render_source_paths_markdown(bad, lang="en")
                out_zh = config.render_source_paths_markdown(bad, lang="zh")
                out_en.encode("ascii")
                self.assertIn("|-", out_en.replace(" ", ""))
                self.assertIn("|\u2014", out_zh.replace(" ", ""))

            # Raising __str__ object
            class _Boom:
                def __str__(self):
                    raise RuntimeError("boom")

            boom_out = config.render_source_paths_markdown({"schema": _Boom(), "sources": []}, lang="en")
            boom_out.encode("ascii")

    def test_render_source_paths_markdown_redos_50kb_budget(self):
        payloads = [
            "a " * 25000,
            "C:\\" + "My.App v2\\" * 4500,
            "/" + "a/" * 25000,
            "\x1b[" * 25000,
            "\x1b]" + "x" * 50000,
            "\\\\srv\\" + "Program Files (x86)\\" * 2400,
            "file:///" + "dir/" * 12000,
        ]
        for payload in payloads:
            report = {"schema": config.CONFIG_SOURCE_PATHS_SCHEMA, "sources": [{"display_path": payload}]}
            start = time.monotonic()
            out = config.render_source_paths_markdown(report, lang="en")
            elapsed = time.monotonic() - start
            self.assertLess(elapsed, 0.5, f"ReDoS budget exceeded: {elapsed:.3f}s")
            out.encode("ascii")

    def test_config_no_new_top_level_imports_and_package_hygiene(self):
        import ast

        cfg_path = SRC / "tokens_cli" / "config.py"
        source = cfg_path.read_text(encoding="utf-8")
        tree = ast.parse(source)
        top_imports = set()
        for node in tree.body:
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top_imports.add(alias.name)
            elif isinstance(node, ast.ImportFrom):
                top_imports.add(node.module)
        self.assertEqual(
            {"ntpath", "os", "posixpath", "re", "sys", "time", "datetime"},
            top_imports,
        )

        # Clean subprocess: heavy modules stay unloaded on cold import
        code = (
            "import sys\n"
            "tracked = ('json', 'urllib', 'subprocess', 'sqlite3', 'shutil', "
            "'tempfile', 'hashlib', 'unicodedata', 'zoneinfo', '_zoneinfo', 'tzdata')\n"
            "before = {m: (m in sys.modules) for m in tracked}\n"
            "import tokens_cli.config\n"
            "after = {m: (m in sys.modules) for m in tracked}\n"
            "import json\n"
            "print(json.dumps({'before': before, 'after': after}))\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            env = {
                "HOME": tmp,
                "PATH": os.environ.get("PATH", ""),
                "PYTHONPATH": str(SRC),
                "USERPROFILE": tmp,
            }
            for win_key in ("SYSTEMROOT", "SystemRoot", "WINDIR", "PATHEXT", "COMSPEC"):
                if win_key in os.environ:
                    env[win_key] = os.environ[win_key]
            proc = subprocess.run(
                [sys.executable, "-c", code],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(0, proc.returncode, proc.stderr)
        data = json.loads(proc.stdout)
        for mod in data["after"]:
            self.assertFalse(data["before"][mod], f"{mod} unexpectedly preloaded")
            self.assertFalse(data["after"][mod], f"{mod} loaded on cold import of config.py")

        # Package hygiene: no literal host home paths in config.py
        forbidden_re = re.compile(
            r"(?:/" + "Users" + r"/[A-Za-z0-9._-]+|/" + "home" + r"/[A-Za-z0-9._-]+|"
            + r"[A-Za-z]:\\" + "Users" + r"\\[A-Za-z0-9._-]+)"
        )
        self.assertIsNone(forbidden_re.search(source))

    def test_r168_placeholders_tail_paths_eof_escapes_and_exception_guards(self):
        # P1-2: $XDG_CONFIG_HOME and $APPDATA allowlisted placeholders preserved verbatim
        rep_xdg = config.inspect_source_paths(
            env={"XDG_CONFIG_HOME": "/tmp/xdg-r168"},
            home="/nonexistent-r168-home",
            platform="linux",
        )
        md_xdg = config.render_source_paths_markdown(rep_xdg, lang="en")
        self.assertIn("`$XDG_CONFIG_HOME/{editor}/User/globalStorage/{ext}/tasks`", md_xdg)
        md_xdg.encode("cp1252")

        rep_app = config.inspect_source_paths(
            env={"APPDATA": r"C:\Users\u\AppData\Roaming"},
            home="/nonexistent-r168-home",
            platform="win32",
        )
        md_app = config.render_source_paths_markdown(rep_app, lang="en")
        self.assertIn("`$APPDATA/{editor}/User/globalStorage/{ext}/tasks`", md_app)
        md_app.encode("cp1252")

        # Hostile traversal via $APPDATA/... or extended placeholder MUST be redacted
        for evil in (
            "$APPDATA/../../Users/alice/secret.txt",
            "$XDG_CONFIG_HOME/{editor}/User/globalStorage/{ext}/tasks/../../secret.txt",
        ):
            self.assertEqual("[path]", config._md_sanitize_text(evil, lang="en"))

        # P1-1 + P2-1 + P2-3: multi-word tails, prose/URL/vendor/date preservation, EOF CSI/charset
        cases = [
            ("err C:\\Program Files (x86)", "err [path]"),
            ("err /Users/alice/foo bar baz.txt", "err [path]"),
            ("err /Users/alice/notes with spaces.md", "err [path]"),
            ("err /opt/Node.js Projects/app.js and zhipu/glm-5.4", "err [path] and zhipu/glm-5.4"),
            ("err C:\\Users\\alice\\cfg.json and https://example.com/a/b", "err [path] and https://example.com/a/b"),
            ("err D:/Program Files (x86)/My App/key.pem openai/gpt-5", "err [path] openai/gpt-5"),
            ("err /var/tmp/foo/bar/baz.log on 2026/12/29", "err [path] on 2026/12/29"),
            ("err C:\\Program Files (x86)\\foo.txt https://example.com/x", "err [path] https://example.com/x"),
            ("err /Users/alice/a.json openai/gpt-5", "err [path] openai/gpt-5"),
            ("err /Users/alice/app.json myvendor/model-x", "err [path] myvendor/model-x"),
            ("ok\x1b[31", "ok"),
            ("ok\x1b[38;5;", "ok"),
            ("ok\x9b31", "ok"),
            ("ok\x1b(", "ok"),
        ]
        for raw, expected in cases:
            with self.subTest(raw=raw):
                self.assertEqual(expected, config._md_sanitize_text(raw, lang="en"))

        # P2-4: expanduser ValueError & non-str TOKENS_CLINE_DIR
        with mock.patch("os.path.expanduser", side_effect=ValueError("bad home")):
            self.assertEqual("", config.resolve_ccr_db(env={"TOKENS_CCR_DB": "~/db.sqlite"}))
        res_bad_cline = config.inspect_source_paths(
            env={"TOKENS_CLINE_DIR": 123},
            home="/nonexistent-r168-home",
            platform="linux",
        )
        self.assertEqual(8, res_bad_cline["total_sources"])


class DoctorPathsCliTests(unittest.TestCase):
    """First-class CLI tests for `tokens doctor --paths`."""

    def test_doctor_paths_json_markdown_and_default_are_read_only_and_private(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake_home = os.path.join(tmp, "alice-secret-home")
            os.makedirs(os.path.join(fake_home, ".claude", "projects"), exist_ok=True)
            ccr_db = os.path.join(tmp, "custom-ccr-secret.sqlite")
            env_patch = {
                "HOME": fake_home,
                "USERPROFILE": fake_home,
                "TOKENS_CCR_DB": ccr_db,
            }
            with mock.patch.dict(os.environ, env_patch, clear=False), \
                    mock.patch("tokens_cli.cli.readers.read_all",
                               side_effect=AssertionError("must not read logs")), \
                    mock.patch("tokens_cli.cli.source_registry.resolve",
                               side_effect=AssertionError("must not resolve sources")):
                out_j = io.StringIO()
                with contextlib.redirect_stdout(out_j):
                    rc_j = cli.main(["doctor", "--paths", "--json"])
                self.assertEqual(0, rc_j)
                text_j = out_j.getvalue()
                payload = json.loads(text_j)
                json.dumps(payload, allow_nan=False)
                self.assertEqual("tokens.config_source_paths.v1", payload["schema"])
                self.assertEqual(8, payload["total_sources"])
                self.assertIn("ccr", [row["source"] for row in payload["sources"]])
                self.assertNotIn("alice-secret-home", text_j)
                self.assertNotIn("custom-ccr-secret.sqlite", text_j)

                out_md_en = io.StringIO()
                with contextlib.redirect_stdout(out_md_en):
                    rc_md_en = cli.main(["doctor", "--paths", "--markdown", "--lang", "en"])
                self.assertEqual(0, rc_md_en)
                text_md_en = out_md_en.getvalue()
                self.assertIn("## Source Path Diagnostics", text_md_en)
                self.assertIn("~/.claude/projects", text_md_en)
                self.assertIn("$TOKENS_CCR_DB", text_md_en)
                text_md_en.encode("ascii", errors="strict")
                text_md_en.encode("cp1252", errors="strict")
                self.assertNotIn("alice-secret-home", text_md_en)
                self.assertNotIn("custom-ccr-secret.sqlite", text_md_en)

                out_md_zh = io.StringIO()
                with contextlib.redirect_stdout(out_md_zh):
                    rc_md_zh = cli.main(["doctor", "--paths", "--markdown", "--lang", "zh"])
                self.assertEqual(0, rc_md_zh)
                text_md_zh = out_md_zh.getvalue()
                self.assertIn("## 数据源路径诊断", text_md_zh)
                self.assertIn("~/.claude/projects", text_md_zh)
                self.assertIn("$TOKENS_CCR_DB", text_md_zh)
                self.assertNotIn("alice-secret-home", text_md_zh)

                out_def = io.StringIO()
                with contextlib.redirect_stdout(out_def):
                    rc_def = cli.main(["doctor", "--paths", "--lang", "en"])
                self.assertEqual(0, rc_def)
                self.assertEqual(text_md_en, out_def.getvalue())

    def test_doctor_paths_flag_conflicts_exit_2_single_line(self):
        cases = (
            (["day", "--paths"], "--paths requires doctor mode"),
            (["doctor", "--paths", "--models"], "--paths and --models cannot be used together"),
            (["doctor", "--markdown"], "--markdown requires doctor --paths, doctor --ccr, quota, or digest --compare"),
            (["doctor", "--paths", "--json", "--markdown"], "--json and --markdown cannot be used together"),
            (["doctor", "--paths", "--models", "--lang", "zh"], "不能同时使用"),
            (["day", "--ccr"], "--ccr requires doctor mode"),
            (["day", "--ccr", "--lang", "zh"], "--ccr 只能用于 doctor 模式"),
            (["doctor", "--paths", "--ccr"], "--paths and --ccr cannot be used together"),
            (["doctor", "--paths", "--ccr", "--lang", "zh"], "--paths 和 --ccr 不能同时使用"),
            (["doctor", "--ccr", "--models"], "--ccr and --models cannot be used together"),
            (["doctor", "--ccr", "--models", "--lang", "zh"], "--ccr 和 --models 不能同时使用"),
            (["doctor", "--ccr", "--json", "--markdown"], "--json and --markdown cannot be used together"),
            (["doctor", "--ccr", "--json", "--markdown", "--lang", "zh"], "--json 和 --markdown 不能同时使用"),
        )
        for argv, needle in cases:
            with self.subTest(argv=argv):
                err = io.StringIO()
                out = io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    with self.assertRaises(SystemExit) as caught:
                        cli.main(argv)
                self.assertEqual(2, caught.exception.code)
                self.assertEqual("", out.getvalue())
                lines = err.getvalue().splitlines()
                self.assertEqual(1, len(lines), f"expected single line: {err.getvalue()!r}")
                self.assertIn(needle, lines[0])

    def test_doctor_paths_zh_strict_cp1252_stdout_fallback(self):
        buf = io.BytesIO()
        strict_stream = io.TextIOWrapper(buf, encoding="cp1252", errors="strict")
        with mock.patch("sys.stdout", strict_stream):
            rc = cli.main(["doctor", "--paths", "--markdown", "--lang", "zh"])
        strict_stream.flush()
        self.assertEqual(0, rc)
        decoded = buf.getvalue().decode("cp1252")
        self.assertIn("ccr", decoded)
        self.assertIn("~/.claude/projects", decoded)

    def _make_ccr_sqlite(self, db_path, rows, *, wal=False):
        os.makedirs(os.path.dirname(db_path), exist_ok=True)
        con = sqlite3.connect(db_path)
        if wal:
            con.execute("PRAGMA journal_mode=WAL")
        con.execute(
            """CREATE TABLE usage_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at TEXT,
                request_id TEXT,
                client TEXT,
                method TEXT,
                path TEXT,
                model TEXT,
                logical_model TEXT,
                provider TEXT,
                credential_id TEXT,
                status_code INTEGER,
                latency_ms INTEGER,
                input_tokens INTEGER,
                output_tokens INTEGER,
                cache_read_tokens INTEGER,
                cache_write_tokens INTEGER,
                total_tokens INTEGER
            )"""
        )
        con.execute("CREATE INDEX usage_events_path_idx ON usage_events(path)")
        con.executemany(
            """INSERT INTO usage_events (
                created_at, request_id, client, method, path, model, logical_model,
                provider, credential_id, status_code, latency_ms,
                input_tokens, output_tokens, cache_read_tokens, cache_write_tokens, total_tokens
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            rows,
        )
        con.commit()
        if not wal:
            con.close()
        return con if wal else None

    def test_doctor_ccr_json_markdown_plain_wal_dedup_pricing_and_privacy(self):
        from datetime import date, datetime, timezone
        today = datetime.now(timezone.utc).date()
        iso_today = today.isoformat() + "T10:00:00Z"
        secret_cred = "cred-SECRET-555"
        secret_req = "req-SECRET-444"
        with tempfile.TemporaryDirectory() as tmp:
            fake_home = os.path.join(tmp, "alice-secret-home")
            db_path = os.path.join(tmp, "private-ccr", "custom-secret.sqlite")
            rows = [
                # Built-in priced model
                (iso_today, secret_req, "client-SECRET", "POST", "/v1/chat/completions",
                 "claude-sonnet-4.6", "anthropic/claude-sonnet-4.6", "anthropic", secret_cred,
                 200, 10, 1000, 200, 500, 0, 1700),
                # Unpriced custom model
                (iso_today, "r-unpriced", "client-SECRET", "POST", "/v1/responses",
                 "my-private-model-xyz", "", "custom", secret_cred,
                 200, 10, 300, 100, 0, 0, 400),
                # Anthropic /v1/messages (skipped by default)
                (iso_today, "r-anth-1", "client-SECRET", "POST", "/v1/messages",
                 "claude-sonnet-4.6", "anthropic/claude-sonnet-4.6", "anthropic", secret_cred,
                 200, 10, 900, 300, 0, 0, 1200),
                (iso_today, "r-anth-2", "client-SECRET", "POST", "/v1/messages",
                 "claude-sonnet-4.6", "anthropic/claude-sonnet-4.6", "anthropic", secret_cred,
                 200, 10, 500, 100, 0, 0, 600),
            ]
            wal_con = self._make_ccr_sqlite(db_path, rows, wal=True)
            try:
                env_patch = {
                    "HOME": fake_home,
                    "USERPROFILE": fake_home,
                    "TOKENS_CCR_DB": db_path,
                    "TOKENS_CCR_INCLUDE_ANTHROPIC": "",
                }
                with mock.patch.dict(os.environ, env_patch, clear=False), \
                        mock.patch("tokens_cli.cli.readers.read_all",
                                   side_effect=AssertionError("must not read all logs")), \
                        mock.patch("tokens_cli.cli.source_registry.resolve",
                                   side_effect=AssertionError("must not resolve sources")):
                    # 1. --ccr --json
                    out_j = io.StringIO()
                    with contextlib.redirect_stdout(out_j):
                        rc_j = cli.main(["doctor", "--ccr", "--json"])
                    self.assertEqual(0, rc_j)
                    text_j = out_j.getvalue()
                    payload = json.loads(text_j)
                    json.dumps(payload, allow_nan=False)
                    self.assertEqual("tokens.ccr_status.v1", payload["schema"])
                    self.assertEqual("ok", payload["status"])
                    self.assertEqual("$TOKENS_CCR_DB", payload["display_path"])
                    self.assertEqual(2, payload["records_count"])
                    self.assertFalse(payload["include_anthropic"])
                    for leak in (secret_cred, secret_req, "client-SECRET", "alice-secret-home", "custom-secret.sqlite", tmp):
                        self.assertNotIn(leak, text_j)

                    # 2. --ccr --markdown (EN & ZH)
                    out_md_en = io.StringIO()
                    with contextlib.redirect_stdout(out_md_en):
                        rc_md_en = cli.main(["doctor", "--ccr", "--markdown", "--lang", "en"])
                    self.assertEqual(0, rc_md_en)
                    md_en = out_md_en.getvalue()
                    self.assertTrue(md_en.startswith("### CCR Usage Summary"))
                    self.assertNotIn("Detected:", md_en)
                    md_en.encode("cp1252", errors="strict")
                    self.assertIn("$TOKENS_CCR_DB", md_en)
                    for leak in (secret_cred, secret_req, "custom-secret.sqlite", tmp):
                        self.assertNotIn(leak, md_en)

                    out_md_zh = io.StringIO()
                    with contextlib.redirect_stdout(out_md_zh):
                        rc_md_zh = cli.main(["doctor", "--ccr", "--markdown", "--lang", "zh"])
                    self.assertEqual(0, rc_md_zh)
                    md_zh = out_md_zh.getvalue()
                    self.assertTrue(md_zh.startswith("### CCR 用量摘要"))
                    self.assertNotIn("Detected:", md_zh)
                    self.assertNotIn("custom-secret.sqlite", md_zh)

                    # 3. --ccr plain (EN & ZH): WAL, skipped /v1/messages count, pricing coverage
                    out_p_en = io.StringIO()
                    with contextlib.redirect_stdout(out_p_en):
                        rc_p_en = cli.main(["doctor", "--ccr", "--lang", "en"])
                    self.assertEqual(0, rc_p_en)
                    plain_en = out_p_en.getvalue()
                    self.assertIn("tokens doctor --ccr", plain_en)
                    self.assertIn("Status:  ok", plain_en)
                    self.assertIn("WAL:     present", plain_en)
                    self.assertIn("skipped 2 all-time", plain_en)
                    self.assertIn("Pricing: 1/2 models covered by built-in rates", plain_en)
                    self.assertIn("my-private-model-xyz", plain_en)
                    self.assertIn("unpriced", plain_en)
                    plain_en.encode("cp1252", errors="strict")
                    for leak in (secret_cred, secret_req, "custom-secret.sqlite", tmp):
                        self.assertNotIn(leak, plain_en)

                    out_p_zh = io.StringIO()
                    with contextlib.redirect_stdout(out_p_zh):
                        rc_p_zh = cli.main(["doctor", "--ccr", "--lang", "zh"])
                    self.assertEqual(0, rc_p_zh)
                    plain_zh = out_p_zh.getvalue()
                    self.assertIn("状态：正常", plain_zh)
                    self.assertIn("WAL：存在", plain_zh)
                    self.assertIn("全量已跳过 2 条", plain_zh)
                    self.assertIn("内置定价：1/2 个模型已覆盖", plain_zh)
                    self.assertNotIn("custom-secret.sqlite", plain_zh)

                    # 4. Strict cp1252 stdout across plain / markdown / json in EN & ZH
                    for argv in (
                        ["doctor", "--ccr", "--lang", "en"],
                        ["doctor", "--ccr", "--markdown", "--lang", "en"],
                        ["doctor", "--ccr", "--json", "--lang", "en"],
                        ["doctor", "--ccr", "--lang", "zh"],
                        ["doctor", "--ccr", "--markdown", "--lang", "zh"],
                        ["doctor", "--ccr", "--json", "--lang", "zh"],
                    ):
                        with self.subTest(argv=argv):
                            raw_buf = io.BytesIO()
                            stream = io.TextIOWrapper(raw_buf, encoding="cp1252", errors="strict")
                            with mock.patch("sys.stdout", stream):
                                rc = cli.main(argv)
                            stream.flush()
                            self.assertEqual(0, rc)
                            decoded = raw_buf.getvalue().decode("cp1252")
                            self.assertNotIn("Detected:", decoded)
                            if "--json" in argv:
                                json.loads(decoded)
            finally:
                wal_con.close()

    def test_doctor_ccr_skipped_anthropic_parity_and_no_second_open_on_unreadable(self):
        from datetime import datetime, timezone
        today = datetime.now(timezone.utc).date()
        iso_today = today.isoformat() + "T10:00:00Z"
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "parity.sqlite")
            rows = [
                # Valid non-anthropic
                (iso_today, "r-chat", "c", "POST", "/v1/chat/completions",
                 "claude-sonnet-4.6", "", "anthropic", "", 200, 10, 100, 50, 0, 0, 150),
                # 3 distinct valid /v1/messages variants -> count = 3
                (iso_today, "r-m1", "c", "POST", "/v1/messages",
                 "claude-sonnet-4.6", "", "anthropic", "", 200, 10, 100, 50, 0, 0, 150),
                (iso_today, "r-m2", "c", "POST", "/v1/messages/",
                 "claude-sonnet-4.6", "", "anthropic", "", 200, 10, 100, 50, 0, 0, 150),
                (iso_today, "r-m3", "c", "POST", "/v1/messages?beta=1",
                 "claude-sonnet-4.6", "", "anthropic", "", 200, 10, 100, 50, 0, 0, 150),
                # Duplicate request_id -> must NOT be double-counted
                (iso_today, "r-m1", "c", "POST", "/v1/messages",
                 "claude-sonnet-4.6", "", "anthropic", "", 200, 10, 100, 50, 0, 0, 150),
                # Duplicate request_id already used by non-anthropic -> must NOT be counted
                (iso_today, "r-chat", "c", "POST", "/v1/messages",
                 "claude-sonnet-4.6", "", "anthropic", "", 200, 10, 100, 50, 0, 0, 150),
                # Float status_code=200.5 -> rejected by parse_state, must NOT be counted
                (iso_today, "r-float", "c", "POST", "/v1/messages",
                 "claude-sonnet-4.6", "", "anthropic", "", 200.5, 10, 100, 50, 0, 0, 150),
                # Malformed total_tokens -> rejected by parse_state, must NOT be counted
                (iso_today, "r-badtot", "c", "POST", "/v1/messages",
                 "claude-sonnet-4.6", "", "anthropic", "", 200, 10, 100, 50, 0, 0, -1),
            ]
            self._make_ccr_sqlite(db_path, rows, wal=False)
            env_patch = {
                "HOME": tmp,
                "USERPROFILE": tmp,
                "TOKENS_CCR_DB": db_path,
                "TOKENS_CCR_INCLUDE_ANTHROPIC": "",
            }
            with mock.patch.dict(os.environ, env_patch, clear=False):
                self.assertEqual(3, doctor._count_ccr_skipped_anthropic())
                out_en, out_zh = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(out_en):
                    self.assertEqual(0, cli.main(["doctor", "--ccr", "--lang", "en"]))
                with contextlib.redirect_stdout(out_zh):
                    self.assertEqual(0, cli.main(["doctor", "--ccr", "--lang", "zh"]))
                self.assertIn("skipped 3 all-time", out_en.getvalue())
                self.assertIn("全量已跳过 3 条", out_zh.getvalue())

            # Unreadable DB must NOT trigger a second SQLite open via _count_ccr_skipped_anthropic
            corrupt = os.path.join(tmp, "corrupt.sqlite")
            with open(corrupt, "wb") as fh:
                fh.write(b"not a sqlite database")
            env_bad = dict(env_patch, TOKENS_CCR_DB=corrupt)
            with mock.patch.dict(os.environ, env_bad, clear=False), \
                    mock.patch.object(
                        doctor, "_count_ccr_skipped_anthropic",
                        side_effect=AssertionError("must not reopen unreadable DB"),
                    ):
                out_bad = io.StringIO()
                with contextlib.redirect_stdout(out_bad):
                    self.assertEqual(0, cli.main(["doctor", "--ccr", "--lang", "en"]))
                self.assertIn("Status:  unreadable", out_bad.getvalue())

    def test_doctor_ccr_plain_sanitizes_control_bidi_and_paths(self):
        evil_summary = {
            "schema": "tokens.ccr_status.v1",
            "status": "ok\x1b[31m\u202e",
            "display_path": "$TOKENS_CCR_DB",
            "include_anthropic": False,
            "window_days": 30,
            "records_count": 1,
            "total_records_all_time": 1,
            "partial_records": 0,
            "date_range": {"min_date": "2026-12-01", "max_date": "2026-12-02"},
            "totals": {"input": 10, "output": 5, "cache_read": 0, "cache_write": 0, "total": 15},
            "cache_read_pct": 0.0,
            "by_model": [
                {
                    "model": "bad\x1b[31m\x9b32m\u202e/Users/alice/secret.sqlite",
                    "records": 1,
                    "input": 10,
                    "output": 5,
                    "cache_read": 0,
                    "cache_write": 0,
                    "total": 15,
                    "share_pct": 100.0,
                }
            ],
        }
        for lang in ("en", "zh"):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                doctor.print_ccr_status(evil_summary, lang=lang, markdown=False)
            rendered = out.getvalue()
            self.assertNotIn("\x1b", rendered)
            self.assertNotIn("\x9b", rendered)
            self.assertNotIn("\u202e", rendered)
            self.assertNotIn("alice", rendered)
            self.assertNotIn("secret.sqlite", rendered)
            self.assertIn("[path]", rendered)
            if lang == "en":
                rendered.encode("cp1252", errors="strict")

    def test_doctor_ccr_does_not_import_ccr_usage_at_cli_top_level(self):
        import subprocess
        import sys
        with tempfile.TemporaryDirectory() as tmp:
            env = {
                "PATH": os.environ.get("PATH", ""),
                "PYTHONPATH": os.path.join(os.path.dirname(os.path.dirname(__file__)), "src"),
                "HOME": tmp,
                "USERPROFILE": tmp,
                "XDG_CACHE_HOME": os.path.join(tmp, "cache"),
                "XDG_CONFIG_HOME": os.path.join(tmp, "config"),
                "APPDATA": os.path.join(tmp, "appdata"),
                "LOCALAPPDATA": os.path.join(tmp, "localappdata"),
            }
            for win_key in ("SystemRoot", "SYSTEMROOT", "WINDIR", "PATHEXT", "COMSPEC"):
                if win_key in os.environ:
                    env[win_key] = os.environ[win_key]
            code = (
                "import sys; from tokens_cli import cli; "
                "assert 'tokens_cli.ccr_usage' not in sys.modules"
            )
            res = subprocess.run(
                [sys.executable, "-c", code],
                capture_output=True,
                text=True,
                env=env,
                check=False,
            )
            self.assertEqual(0, res.returncode, res.stderr)

    def test_ccr_model_builtin_priced_uses_unified_record_rates(self):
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
                    "sources": ["litellm"],
                    "prices": {
                        "gpt-bare-only": {
                            "vendor": "openai",
                            "rates": ["2", "8", "0.2", "", ""],
                            "catalog": "litellm",
                            "catalog_label": "LiteLLM",
                            "date": "2026-12-26",
                            "tier": "Catalog rate (LiteLLM)",
                        },
                        "gemini-4-alias": {
                            "vendor": "gemini",
                            "rates": ["1.5", "7.5", "0.15", "", "7.5"],
                            "catalog": "litellm",
                            "catalog_label": "LiteLLM",
                            "date": "2026-12-26",
                            "tier": "LiteLLM alias → gemini/gemini-base",
                        },
                    },
                }, cache_dir=tmp)
                outcomes._reference_rates._catalog_sig = None
                outcomes._reference_rates._cache = None
                rates_now = outcomes._reference_rates(include_overrides=False)

                # Reverse first-party bare catalog lookup succeeds for CCR when used slots are covered.
                self.assertTrue(doctor._ccr_model_builtin_priced(
                    {"model": "openai/gpt-bare-only", "input": 100, "output": 50, "cache_read": 20, "cache_write": 0},
                    rates_now,
                ))
                # Missing cache_write rate still returns False when cache_write > 0.
                self.assertFalse(doctor._ccr_model_builtin_priced(
                    {"model": "openai/gpt-bare-only", "input": 100, "output": 50, "cache_write": 10},
                    rates_now,
                ))
                # LiteLLM gemini/ alias is blocked for CCR source (non-Google).
                self.assertFalse(doctor._ccr_model_builtin_priced(
                    {"model": "gemini-4-alias", "input": 100, "output": 50},
                    rates_now,
                ))
                # Plain dict & None rates_table remain backward compatible.
                self.assertTrue(doctor._ccr_model_builtin_priced(
                    {"model": "custom-ccr", "input": 100, "output": 50},
                    {"custom-ccr": [Decimal("1"), Decimal("2"), None, None, None]},
                ))
                self.assertFalse(doctor._ccr_model_builtin_priced({"model": "claude-opus-5.5", "input": 100}, None))
                for bad_table in (123, ["bad"], "bad"):
                    self.assertFalse(doctor._ccr_model_builtin_priced({"model": "claude-opus-5.5", "input": 100}, bad_table))
            finally:
                config.CACHE_DIR = orig_cache_dir
                outcomes._reference_rates._catalog_sig = None
                outcomes._reference_rates._cache = None
                outcomes._reference_rates._gemini_alias_keys = frozenset()


if __name__ == "__main__":
    unittest.main()
