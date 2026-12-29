"""Comprehensive offline tests for ``tokens alerts`` (status/simulate/preview)."""
from __future__ import annotations

from tests import _hermetic  # noqa: F401

from datetime import datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from tokens_cli import alerts, alerts_cli, cli, config

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"

_WIN_ENV_KEYS = ("SystemRoot", "SYSTEMROOT", "WINDIR", "PATHEXT", "COMSPEC")


def _isolated_env(tmp_dir: str, *, lang: str = "en") -> dict[str, str]:
    env: dict[str, str] = {}
    for key in _WIN_ENV_KEYS:
        if key in os.environ:
            env[key] = os.environ[key]
    env.update({
        "PATH": os.environ.get("PATH", ""),
        "PYTHONPATH": str(SRC),
        "HOME": tmp_dir,
        "USERPROFILE": tmp_dir,
        "XDG_CACHE_HOME": os.path.join(tmp_dir, "cache"),
        "XDG_CONFIG_HOME": os.path.join(tmp_dir, "config"),
        "XDG_DATA_HOME": os.path.join(tmp_dir, "data"),
        "XDG_STATE_HOME": os.path.join(tmp_dir, "state"),
        "APPDATA": os.path.join(tmp_dir, "appdata"),
        "LOCALAPPDATA": os.path.join(tmp_dir, "localappdata"),
        "TOKENS_LANG": lang,
        "TZ": os.environ.get("TZ", "UTC"),
    })
    return env


def _run_alerts(argv: list[str]) -> tuple[int, str, str]:
    out = io.StringIO()
    err = io.StringIO()
    rc = alerts_cli.run_cli(argv, stream=out, err_stream=err)
    return rc, out.getvalue(), err.getvalue()


class _StrictCp1252Pipe(io.TextIOWrapper):
    def __init__(self) -> None:
        super().__init__(io.BytesIO(), encoding="cp1252", errors="strict")

    def isatty(self) -> bool:
        return False

    def decoded(self) -> str:
        self.flush()
        return self.buffer.getvalue().decode("cp1252")


class AlertsCliColdStartTests(unittest.TestCase):
    def test_importing_cli_does_not_load_alerts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            code = (
                "import sys\n"
                "from tokens_cli import cli\n"
                "assert 'tokens_cli.alerts' not in sys.modules\n"
                "assert 'tokens_cli.alerts_cli' not in sys.modules\n"
                "assert 'alerts' in cli.RANGES\n"
            )
            res = subprocess.run(
                [sys.executable, "-c", code],
                capture_output=True,
                text=True,
                encoding="utf-8",
                env=_isolated_env(tmp),
                check=False,
            )
            self.assertEqual(res.returncode, 0, res.stderr or res.stdout)

    def test_help_and_preview_do_not_load_readers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            code = (
                "import contextlib, io, sys\n"
                "from tokens_cli import cli\n"
                "buf, err = io.StringIO(), io.StringIO()\n"
                "with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(err):\n"
                "    rc = cli.main(['alerts', '--help'])\n"
                "assert rc == 0, f'rc={rc} err={err.getvalue()}'\n"
                "assert 'tokens_cli.readers' not in sys.modules\n"
                "assert 'tokens_cli.alerts' not in sys.modules\n"
                "with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(err):\n"
                "    rc2 = cli.main(['alerts', 'preview', '--webhook', 'https://alerts.example.org/hook', '--json'])\n"
                "assert rc2 == 0, f'rc2={rc2} err={err.getvalue()}'\n"
                "assert 'tokens_cli.readers' not in sys.modules\n"
            )
            res = subprocess.run(
                [sys.executable, "-c", code],
                capture_output=True,
                text=True,
                encoding="utf-8",
                env=_isolated_env(tmp),
                check=False,
            )
            self.assertEqual(res.returncode, 0, res.stderr or res.stdout)

    def test_pre_command_flags_dispatch_to_alerts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env = _isolated_env(tmp, lang="en")
            code = (
                "import contextlib, io, json\n"
                "from tokens_cli import cli\n"
                "buf, err = io.StringIO(), io.StringIO()\n"
                "with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(err):\n"
                "    rc = cli.main(['--lang', 'zh', 'alerts', 'status', '--json'])\n"
                "assert rc == 0, f'rc={rc} err={err.getvalue()}'\n"
                "data = json.loads(buf.getvalue())\n"
                "assert data['ok'] is True and data['schema'] == 'tokens.alerts_status.v1'\n"
            )
            res = subprocess.run(
                [sys.executable, "-c", code],
                capture_output=True,
                text=True,
                encoding="utf-8",
                env=env,
                check=False,
            )
            self.assertEqual(res.returncode, 0, res.stderr or res.stdout)


class AlertsCliStatusTests(unittest.TestCase):
    def test_status_is_strictly_read_only_when_state_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache_dir = Path(tmp) / "missing-cache"
            with (
                mock.patch.object(config, "CACHE_DIR", cache_dir),
                mock.patch.dict(os.environ, {"TOKENS_ALERTS": "", "TOKENS_ALERT_SESSION_USD": ""}, clear=False),
            ):
                for extra in ([], ["status"], ["status", "--hours", "48", "--json"], ["status", "--markdown"]):
                    rc, out, err = _run_alerts(["alerts", *extra])
                    self.assertEqual(rc, 0, err)
                    self.assertEqual(err, "")
                    self.assertTrue(out.strip())
                    self.assertFalse(cache_dir.exists(), "status must not create cache dir")

    def test_status_reads_history_and_redacts_recent_entries(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache_dir = Path(tmp)
            now = datetime.now(timezone.utc)
            sample_home_path = os.path.join(os.sep, "Users", "alice", "private", "chat.jsonl")
            state = {
                "v": 1,
                "notified": {},
                "recent": [
                    {
                        "source": "claude",
                        "label": "Claude Code",
                        "cost": 14.5,
                        "baseline": 1.2,
                        "reason": "p99",
                        "severity": "critical",
                        "message": f"spike \x1b[31m\u202e\x85 from {sample_home_path}",
                        "at": now.isoformat(timespec="seconds"),
                        "at_ts": (now - timedelta(hours=1)).timestamp(),
                    }
                ],
            }
            state_path = cache_dir / alerts.STATE_FILENAME
            state_path.write_text(json.dumps(state), encoding="utf-8")

            with (
                mock.patch.object(config, "CACHE_DIR", cache_dir),
                mock.patch.dict(os.environ, {"TOKENS_ALERTS": "1", "TOKENS_ALERT_SESSION_USD": "5.0"}, clear=False),
            ):
                rc_j, out_j, err_j = _run_alerts(["alerts", "status", "--hours", "12", "--json"])
                self.assertEqual(rc_j, 0, err_j)
                data = json.loads(out_j)
                self.assertTrue(data["ok"])
                self.assertEqual(data["schema"], "tokens.alerts_status.v1")
                self.assertTrue(data["config"]["enabled"])
                self.assertEqual(data["config"]["absolute_usd"], 5.0)
                self.assertEqual(data["history"]["in_window"], 1)
                self.assertEqual(len(data["recent"]), 1)
                self.assertNotIn("at_ts", data["recent"][0])
                self.assertNotIn("alice", out_j)
                self.assertNotIn("\x1b", out_j)
                self.assertNotIn("\u202e", out_j)
                self.assertNotIn("\x85", out_j)

                rc_m, out_m, err_m = _run_alerts(["alerts", "status", "--markdown", "--lang", "en"])
                self.assertEqual(rc_m, 0, err_m)
                out_m.encode("cp1252")
                self.assertNotIn("alice", out_m)
                self.assertIn("### Spend Alerts", out_m)

                rc_p, out_p, err_p = _run_alerts(["alerts", "status", "--lang", "zh"])
                self.assertEqual(rc_p, 0, err_p)
                self.assertIn("花费告警状态", out_p)
                self.assertNotIn("alice", out_p)
                self.assertNotIn("\u202e", out_p)

    def test_status_redacts_webhook_variants_ansi_osc_and_neg_zero(self) -> None:
        import math
        import time

        webhook_variants = [
            ("https://open.feishu.cn:443/open-apis/bot/v2/hook/PORT_SECRET_5678", "PORT_SECRET_5678"),
            ("https://user:pass@open.feishu.cn/open-apis/bot/v2/hook/UINFO_SECRET_9012", "UINFO_SECRET_9012"),
            ("https://open.feishu.cn./open-apis/bot/v2/hook/TRAIL_DOT_SECRET", "TRAIL_DOT_SECRET"),
            ("https://hooks.slack.com:443/services/T0/B0/SLACK_PORT_SECRET", "SLACK_PORT_SECRET"),
            ("https://user:pass@hooks.slack.com/services/T0/B0/SLACK_UINFO_SECRET", "SLACK_UINFO_SECRET"),
            ("https://discord.com:443/api/webhooks/123/DISCORD_PORT_SECRET", "DISCORD_PORT_SECRET"),
            ("https://user:pass@discord.com/api/webhooks/123/DISCORD_UINFO_SECRET", "DISCORD_UINFO_SECRET"),
            ("https://open.larksuite.com/open-apis/bot/v2/hook/LARK_SECRET_9999", "LARK_SECRET_9999"),
            ("https://user:pass@discordapp.com.:443/api/webhooks/123/DCAPP_FULL_SECRET", "DCAPP_FULL_SECRET"),
        ]
        # Verify linear-time ReDoS safety on 100k adversarial inputs
        for sample in (
            "https://" + "a" * 100_000,
            "https://a@" * 10_000,
            "https://open.feishu.cn/open-apis/bot/v2/hook/" + "x" * 100_000,
        ):
            t0 = time.monotonic()
            alerts._WEBHOOK_URL_SECRET_RE.sub("[redacted]", sample)
            elapsed = time.monotonic() - t0
            self.assertLess(elapsed, 0.5, f"ReDoS regression: {elapsed:.3f}s")

        with tempfile.TemporaryDirectory() as tmp:
            cache_dir = Path(tmp)
            now = datetime.now(timezone.utc)
            url_blob = " ".join(url for url, _ in webhook_variants)
            msg = (
                "hi \x1b[31mRED\x1b[0m \x9b31mC1 "
                "\x1b]8;;https://evil.example\x07CLICK\x1b]8;;\x07 "
                f"\u202eBIDI {url_blob}"
            )
            state = {
                "v": 1,
                "notified": {},
                "recent": [
                    {
                        "source": "claude",
                        "label": "Claude Code",
                        "cost": -0.001,
                        "baseline": -0.0,
                        "reason": "p99",
                        "severity": "warning",
                        "message": msg,
                        "at": now.isoformat(timespec="seconds"),
                        "at_ts": (now - timedelta(minutes=5)).timestamp(),
                    }
                ],
            }
            (cache_dir / alerts.STATE_FILENAME).write_text(json.dumps(state), encoding="utf-8")

            with mock.patch.object(config, "CACHE_DIR", cache_dir):
                for mode in ("--json", "--markdown", "plain"):
                    with self.subTest(mode=mode):
                        args = ["alerts", "status", "--lang", "en"]
                        if mode != "plain":
                            args.append(mode)
                        rc, out, err = _run_alerts(args)
                        self.assertEqual(rc, 0, err)
                        for _, secret in webhook_variants:
                            self.assertNotIn(secret, out)
                        for frag in ("[31m", "[0m", "]8;;", "evil.example", "\x1b", "\x9b", "\u202e", "$-0.00"):
                            self.assertNotIn(frag, out)
                        if mode == "--json":
                            self.assertNotIn("-0.0", out)
                            data = json.loads(out)
                            entry = data["recent"][0]
                            self.assertEqual(entry["cost"], 0.0)
                            self.assertEqual(entry["baseline"], 0.0)
                            self.assertEqual(math.copysign(1.0, entry["cost"]), 1.0)
                            self.assertEqual(math.copysign(1.0, entry["baseline"]), 1.0)
                        else:
                            out.encode("cp1252")

    def test_status_rejects_invalid_hours(self) -> None:
        bad_hours = ["0", "-1", "8761", "1.5", "abc", "2_4", "２４", "+24", "24\n"]
        for raw in bad_hours:
            with self.subTest(hours=raw):
                rc_en, _, err_en = _run_alerts(["alerts", "status", "--hours", raw, "--lang", "en"])
                self.assertEqual(rc_en, 2)
                self.assertEqual(len(err_en.splitlines()), 1)
                rc_zh, _, err_zh = _run_alerts(["alerts", "status", "--hours", raw, "--lang", "zh"])
                self.assertEqual(rc_zh, 2)
                self.assertEqual(len(err_zh.splitlines()), 1)


class AlertsCliSimulateTests(unittest.TestCase):
    def test_simulate_demo_zero_side_effects(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache_dir = Path(tmp) / "no-cache"
            with (
                mock.patch.object(config, "CACHE_DIR", cache_dir),
                mock.patch.object(alerts, "save_state", side_effect=AssertionError("must not write state")),
                mock.patch.object(alerts, "default_notifier", side_effect=AssertionError("must not notify")),
                mock.patch.object(socket, "socket", side_effect=AssertionError("must not touch network")),
                mock.patch.object(socket, "getaddrinfo", side_effect=AssertionError("must not resolve DNS")),
            ):
                rc, out, err = _run_alerts(["alerts", "simulate", "--demo", "--threshold", "0.01", "--json"])
                self.assertEqual(rc, 0, err)
                data = json.loads(out)
                self.assertTrue(data["ok"])
                self.assertEqual(data["schema"], "tokens.alerts_simulate.v1")
                self.assertTrue(data["demo"])
                self.assertEqual(data["threshold_usd"], 0.01)
                self.assertGreaterEqual(len(data["would_fire"]), 1)
                self.assertFalse(cache_dir.exists())

                rc_md, out_md, err_md = _run_alerts(["alerts", "simulate", "--demo", "--threshold", "0.01", "--markdown", "--lang", "en"])
                self.assertEqual(rc_md, 0, err_md)
                out_md.encode("cp1252")
                self.assertIn("### Spend Alerts", out_md)

                rc_pl, out_pl, err_pl = _run_alerts(["alerts", "simulate", "--demo", "--threshold", "0.01", "--lang", "en"])
                self.assertEqual(rc_pl, 0, err_pl)
                out_pl.encode("cp1252")
                self.assertIn("would fire", out_pl)

    def test_simulate_demo_with_ccr_and_timezone(self) -> None:
        for tz_name in ("UTC", "Asia/Shanghai"):
            with self.subTest(tz=tz_name):
                rc, out, err = _run_alerts([
                    "alerts", "simulate", "--demo", "--source", "claude", "--source", "ccr",
                    "--threshold", "0.01", "--timezone", tz_name, "--json",
                ])
                self.assertEqual(rc, 0, err)
                data = json.loads(out)
                self.assertEqual(sorted(data["sources"]), ["ccr", "claude"])
                self.assertEqual(data["timezone"], tz_name)
                fired_sources = {item["source"] for item in data["would_fire"]}
                self.assertIn("ccr", fired_sources)

    def test_simulate_local_logs_supports_ccr_via_readers(self) -> None:
        now = datetime.now(timezone.utc)
        sample_records = [
            {
                "source": "ccr",
                "ts": (now - timedelta(minutes=10)).isoformat(),
                "date": now.date().isoformat(),
                "model": "claude-sonnet-5.5",
                "input": 20000,
                "output": 4000,
                "cache_read": 0,
                "cache_write": 0,
                "total": 24000,
                "session": "secret-session-abc",
                "billing": {
                    "v": 1,
                    "parts": [20000, 4000, 0, 0, 0],
                    "present": {"input": True, "output": True, "cache_read": False, "cache_write": False},
                    "raw": {"input": 20000, "output": 4000, "cache_read": None, "cache_write": None},
                    "uncertain": False,
                    "reasons": [],
                },
            }
        ]
        with (
            mock.patch("tokens_cli.sources.resolve", return_value=(["ccr"], [], [], False)),
            mock.patch("tokens_cli.readers.read_all", return_value=sample_records) as read_mock,
            mock.patch.object(alerts, "save_state", side_effect=AssertionError("must not write state")),
        ):
            rc, out, err = _run_alerts([
                "alerts", "simulate", "--source", "ccr", "--threshold", "0.01", "--no-cache", "--json",
            ])
            self.assertEqual(rc, 0, err)
            read_mock.assert_called_once()
            self.assertFalse(read_mock.call_args.kwargs["use_cache"])
            data = json.loads(out)
            self.assertFalse(data["demo"])
            self.assertEqual(data["sources"], ["ccr"])
            self.assertEqual([item["source"] for item in data["would_fire"]], ["ccr"])
            self.assertNotIn("secret-session-abc", out)

    def test_simulate_rejects_invalid_thresholds(self) -> None:
        bad = ["NaN", "inf", "-inf", "0", "-1", "-0.0", "1_000", "abc", "", "0.0000001", "1000001", "1\x00"]
        for raw in bad:
            with self.subTest(threshold=raw):
                rc_en, _, err_en = _run_alerts(["alerts", "simulate", "--demo", "--threshold", raw, "--lang", "en"])
                self.assertEqual(rc_en, 2)
                self.assertEqual(len(err_en.splitlines()), 1)
                rc_zh, _, err_zh = _run_alerts(["alerts", "simulate", "--demo", "--threshold", raw, "--lang", "zh"])
                self.assertEqual(rc_zh, 2)
                self.assertEqual(len(err_zh.splitlines()), 1)


class AlertsCliPreviewTests(unittest.TestCase):
    def test_preview_all_targets_and_severities_offline(self) -> None:
        with (
            mock.patch.object(socket, "socket", side_effect=AssertionError("must not open socket")),
            mock.patch.object(socket, "getaddrinfo", side_effect=AssertionError("must not resolve DNS")),
        ):
            url = "https://alerts.example.org/hooks/SECRET_PATH_TOKEN?api_key=TOPSECRET"
            for target in ("generic", "slack", "discord", "feishu"):
                for severity in ("warning", "critical"):
                    for lang in ("en", "zh"):
                        with self.subTest(target=target, severity=severity, lang=lang):
                            rc, out, err = _run_alerts([
                                "alerts", "preview", "--webhook", url,
                                "--target", target, "--severity", severity,
                                "--lang", lang, "--json",
                            ])
                            self.assertEqual(rc, 0, err)
                            data = json.loads(out)
                            self.assertTrue(data["ok"])
                            self.assertTrue(data["ready"])
                            self.assertTrue(data["url_valid"])
                            self.assertEqual(data["target"], target)
                            self.assertEqual(data["severity"], severity)
                            self.assertEqual(data["target_host"], "alerts.example.org")
                            self.assertIsNotNone(data["payload"])
                            self.assertNotIn("SECRET_PATH_TOKEN", out)
                            self.assertNotIn("TOPSECRET", out)
                            self.assertNotIn("sample-preview-session", out)
                            if target == "feishu":
                                self.assertEqual(data["payload"]["msg_type"], "interactive")
                                expected_tmpl = "red" if severity == "critical" else "orange"
                                self.assertEqual(data["payload"]["card"]["header"]["template"], expected_tmpl)

    def test_preview_blocks_ssrf_http_private_and_credentials(self) -> None:
        blocked = [
            ("http://alerts.example.org/hook?token=SECRET_HTTP", "scheme_not_https"),
            ("https://127.0.0.1/hook?token=SECRET_LOOP", "non_public_ip"),
            ("https://169.254.169.254/latest/meta-data/?k=SECRET_META", "non_public_ip"),
            ("https://192.168.1.10/hook?k=SECRET_PRIV", "non_public_ip"),
            ("https://[::1]/hook?k=SECRET_V6", "non_public_ip"),
            ("https://localhost/hook?k=SECRET_LOCAL", "local_host"),
            ("https://user:SECRET_PASS@alerts.example.org/hook", "embedded_credentials"),
            ("https://2130706433/hook?k=SECRET_DEC", "non_standard_ip"),
        ]
        with (
            mock.patch.object(socket, "socket", side_effect=AssertionError("must not open socket")),
            mock.patch.object(socket, "getaddrinfo", side_effect=AssertionError("must not resolve DNS")),
        ):
            for url, expected_reason in blocked:
                for mode in ("--json", "--markdown", "plain"):
                    with self.subTest(url=url, mode=mode):
                        args = ["alerts", "preview", "--webhook", url, "--lang", "en"]
                        if mode != "plain":
                            args.append(mode)
                        rc, out, err = _run_alerts(args)
                        self.assertEqual(rc, 1)
                        self.assertEqual(err, "")
                        for leak in ("SECRET_HTTP", "SECRET_LOOP", "SECRET_META", "SECRET_PRIV",
                                     "SECRET_V6", "SECRET_LOCAL", "SECRET_PASS", "SECRET_DEC",
                                     "169.254.169.254", "192.168.1.10", "127.0.0.1", "2130706433"):
                            self.assertNotIn(leak, out)
                        if mode == "--json":
                            data = json.loads(out)
                            self.assertFalse(data["ok"])
                            self.assertFalse(data["ready"])
                            self.assertFalse(data["url_valid"])
                            self.assertEqual(data["url_reason"], expected_reason)
                            self.assertIsNone(data["target_host"])
                        else:
                            out.encode("cp1252")
                            self.assertIn(expected_reason, out)

    def test_preview_missing_or_invalid_args(self) -> None:
        cases = [
            ["alerts", "preview"],
            ["alerts", "preview", "--webhook", "https://alerts.example.org/hook", "--target", "telegram"],
            ["alerts", "preview", "--webhook", "https://alerts.example.org/hook", "--severity", "fatal"],
            ["alerts", "bogus"],
        ]
        for argv in cases:
            with self.subTest(argv=argv):
                rc_en, _, err_en = _run_alerts([*argv, "--lang", "en"])
                self.assertEqual(rc_en, 2)
                self.assertEqual(len(err_en.splitlines()), 1)
                rc_zh, _, err_zh = _run_alerts([*argv, "--lang", "zh"])
                self.assertEqual(rc_zh, 2)
                self.assertEqual(len(err_zh.splitlines()), 1)


class AlertsCliFormatAndEncodingTests(unittest.TestCase):
    def test_json_and_markdown_mutually_exclusive(self) -> None:
        for sub in (
            ["alerts", "status", "--json", "--markdown"],
            ["alerts", "simulate", "--demo", "--json", "--markdown"],
            ["alerts", "preview", "--webhook", "https://alerts.example.org/hook", "--json", "--markdown"],
        ):
            for lang in ("en", "zh"):
                with self.subTest(sub=sub, lang=lang):
                    rc, _, err = _run_alerts([*sub, "--lang", lang])
                    self.assertEqual(rc, 2)
                    self.assertEqual(len(err.splitlines()), 1)

    def test_strict_cp1252_stream_safety_all_modes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache_dir = Path(tmp)
            now = datetime.now(timezone.utc)
            state = {
                "v": 1,
                "notified": {},
                "recent": [
                    {
                        "source": "claude",
                        "label": "Claude Code",
                        "cost": 9.9,
                        "baseline": 1.1,
                        "reason": "p99",
                        "severity": "critical",
                        "message": "Claude Code 会话 1 小时花了 $9.90（平时最多 $1.10）",
                        "at": now.isoformat(timespec="seconds"),
                        "at_ts": (now - timedelta(minutes=5)).timestamp(),
                    }
                ],
            }
            (cache_dir / alerts.STATE_FILENAME).write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")

            cmds = [
                ["alerts", "status"],
                ["alerts", "simulate", "--demo", "--threshold", "0.01"],
                ["alerts", "preview", "--webhook", "https://alerts.example.org/hook", "--target", "feishu"],
            ]
            with mock.patch.object(config, "CACHE_DIR", cache_dir):
                for base in cmds:
                    for mode in ([], ["--markdown"], ["--json"]):
                        for lang in ("en", "zh"):
                            with self.subTest(base=base, mode=mode, lang=lang):
                                pipe = _StrictCp1252Pipe()
                                err = _StrictCp1252Pipe()
                                rc = alerts_cli.run_cli([*base, *mode, "--lang", lang], stream=pipe, err_stream=err)
                                self.assertEqual(rc, 0, err.decoded())
                                text = pipe.decoded()
                                self.assertTrue(text.strip())
                                if mode == ["--json"]:
                                    json.loads(text)
                                if lang == "en" and mode != ["--json"]:
                                    self.assertNotIn("会话", text)


class AlertsUrlScrubPerformanceTests(unittest.TestCase):
    def test_scrub_markdown_text_12500_urls_linear_time(self) -> None:
        import time

        urls = [f"http://a/{i}" for i in range(12500)]
        payload = " ".join(urls)
        t0 = time.perf_counter()
        result = alerts._scrub_markdown_text(payload, max_len=len(payload) + 100)
        elapsed = time.perf_counter() - t0
        self.assertLess(elapsed, 0.5, f"alerts._scrub_markdown_text took {elapsed:.3f}s")
        self.assertEqual(result, payload)
        self.assertNotIn("\x00", result)

    def test_scrub_markdown_text_url_userinfo_and_order_preserved(self) -> None:
        raw = " ".join([
            "https://alice:hunter2@example.org/a",
            "https://example.org/b",
            "see /synthetic/private/file.txt",
            "https://example.org/c",
        ])
        cleaned = alerts._scrub_markdown_text(raw, max_len=512)
        self.assertIn("https://[redacted]@example.org/a", cleaned)
        self.assertNotIn("hunter2", cleaned)
        self.assertIn("https://example.org/b", cleaned)
        self.assertIn("https://example.org/c", cleaned)
        self.assertNotIn("private/file.txt", cleaned)
        self.assertNotIn("\x00", cleaned)

    def test_attach_demo_ccr_alert_sessions_handles_naive_and_z_timestamps(self) -> None:
        from datetime import date
        from tokens_cli import alerts_cli

        today = date(2026, 12, 30)
        sample = [
            {
                "source": "ccr",
                "date": "2026-12-30",
                "ts": "2026-12-30T11:15:00",
                "session": None,
            },
            {
                "source": "ccr",
                "date": "2026-12-30",
                "ts": "2026-12-30T11:20:00Z",
                "session": None,
            },
        ]
        result = alerts_cli._attach_demo_ccr_alert_sessions(sample, today, timezone.utc)
        self.assertEqual(len(result), 2)
        self.assertEqual(result[0]["ts"], "2026-12-30T11:15:00")
        self.assertEqual(result[1]["ts"], "2026-12-30T11:20:00Z")
        self.assertTrue(all(r["session"] == "demo-ccr-2026-12-30" for r in result))


if __name__ == "__main__":
    unittest.main()
