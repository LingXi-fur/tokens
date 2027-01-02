"""JSON output contracts for every command that supports ``--json``.

The contracts in ``tests/fixtures/json_contracts/<name>.json`` record only
key names and value types, generated from a run over deterministic synthetic
``tokens demo`` data in an isolated temporary HOME (no real logs are read).
Commands with support today: ``doctor``, ``doctor --models``, ``quota``,
``outcomes``, ``line --json`` (success payload), ``top``,
``service status --json``, ``setup claude-statusline --json``,
``pricing status --json`` and ``budget status --json``.

Consumer promise: every key present in the contract must still exist with a
compatible type.  Extra keys are allowed, so new fields never break scripts.
Any missing key or changed type fails with the exact JSON path.
"""
from tests import _hermetic  # noqa: F401

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unicodedata
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
CONTRACTS = Path(__file__).resolve().parent / "fixtures" / "json_contracts"
COMMANDS = ("doctor", "doctor_models", "quota", "outcomes", "line", "top",
            "service_status", "setup_claude_statusline", "pricing_status",
            "budget_status", "diff", "badge", "wrapped", "compare")
TYPE_NAMES = {"string", "integer", "number", "boolean", "null", "object",
              "array", "any"}

_PROBE = r'''
import contextlib
import io
import json
import os
import socket
import sys
import threading
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

name = sys.argv[1]
from tokens_cli import cli, config, demo, line, readers, report_dashboard

# Isolation guard: config roots must resolve under the temporary HOME, never
# the real user home (so no real logs can be read).
home = os.environ["HOME"]
assert str(config.CACHE_FILE).startswith(home), config.CACHE_FILE
assert str(config.CLAUDE_PROJECTS).startswith(home), config.CLAUDE_PROJECTS
assert str(config.OPENCODE_DB).startswith(home), config.OPENCODE_DB

SOURCES = ["claude", "gemini", "codex", "opencode", "antigravity"]
bundle = demo.build_demo(today=date.today())
records = bundle["records"]


def run(argv, patch_readers=True):
    out, err = io.StringIO(), io.StringIO()
    owners = []
    if patch_readers:
        for patcher in (
            mock.patch.object(cli.source_registry, "resolve",
                              return_value=(SOURCES, [], [], False)),
            mock.patch.object(readers, "read_all", return_value=records),
        ):
            patcher.start()
            owners.append(patcher)
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                rc = cli.main(argv)
            except SystemExit as exc:
                rc = exc.code
    finally:
        for patcher in reversed(owners):
            patcher.stop()
    if rc != 0 or err.getvalue().strip():
        raise SystemExit("command failed rc=%r stderr=%r" % (rc, err.getvalue()[:400]))
    return out.getvalue()


if name == "line":
    payload = report_dashboard.build_payload(
        records, since=bundle["since"], until=bundle["until"],
        sources=bundle["sources"], generated_at=bundle["generated_at"],
        session_titles=bundle["session_titles"], include_quota=False,
    )
    body = json.dumps(line.summarize_snapshot(payload)).encode("utf-8")

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever,
                              kwargs={"poll_interval": 0.02}, daemon=True)
    thread.start()
    try:
        # Exercise the successful HTTP payload independently of the 300 ms
        # prompt deadline. LineCliTests covers the real timeout fallback.
        from functools import partial
        with mock.patch.object(line, "run_cli", partial(line.run_cli, timeout=3.0)):
            text = run(["line", "--json", "--port", str(server.server_port)],
                       patch_readers=False)
        if "error" in json.loads(text):
            raise AssertionError("line fixture request failed: " + text)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)
elif name == "service_status":
    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    closed = probe.getsockname()[1]
    probe.close()
    text = run(["service", "status", "--json", "--port", str(closed)],
               patch_readers=False)
elif name == "setup_claude_statusline":
    text = run(["setup", "claude-statusline", "--json"],
               patch_readers=False)
elif name == "pricing_status":
    text = run(["pricing", "status", "--json"],
               patch_readers=False)
elif name == "budget_status":
    run(["budget", "set", "--monthly", "100", "--daily", "10"],
        patch_readers=False)
    text = run(["budget", "status", "--json"],
               patch_readers=True)
else:
    argv = {
        "doctor": ["doctor", "--json"],
        "doctor_models": ["doctor", "--models", "--json"],
        "quota": ["quota", "--json"],
        "outcomes": ["outcomes", "--json"],
        "top": ["top", "--json"],
        "diff": ["diff", "--json"],
        "badge": ["badge", "--json"],
        "wrapped": ["wrapped", "--format", "json"],
        "compare": ["compare", "--format", "json"],
    }[name]
    text = run(argv)
print(json.dumps(json.loads(text), ensure_ascii=False))
'''


def _type_name(value):
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return type(value).__name__


def _matches(actual, type_spec):
    allowed = type_spec.split("|")
    actual_name = _type_name(actual)
    for name in allowed:
        if name == "number":
            if actual_name in ("integer", "number"):
                return True
        elif name == "any":
            return True
        elif name == actual_name:
            return True
    return False


def validate(actual, contract, path="$"):
    """Return human-readable violations; empty list means the contract holds."""
    errors = []
    if isinstance(contract, dict):
        if not isinstance(actual, dict):
            return [f"{path}: expected object, got {_type_name(actual)}"]
        for key, sub in contract.items():
            if key not in actual:
                errors.append(f"{path}.{key}: missing key")
            else:
                errors.extend(validate(actual[key], sub, f"{path}.{key}"))
        return errors
    if isinstance(contract, list):
        if not isinstance(actual, list):
            return [f"{path}: expected array, got {_type_name(actual)}"]
        if contract:
            for index, item in enumerate(actual):
                errors.extend(validate(item, contract[0], f"{path}[{index}]"))
        return errors
    if isinstance(contract, str):
        if not _matches(actual, contract):
            errors.append(
                f"{path}: expected {contract}, got {_type_name(actual)}")
        return errors
    return [f"{path}: invalid contract descriptor {contract!r}"]


def _contract_leaves(node):
    if isinstance(node, dict):
        for value in node.values():
            yield from _contract_leaves(value)
    elif isinstance(node, list):
        if node:
            yield from _contract_leaves(node[0])
    else:
        yield node


def run_isolated(name):
    """Run one JSON command in a temporary HOME; returns parsed actual output."""
    with tempfile.TemporaryDirectory(prefix="tokens-json-contract-") as tmp:
        home = os.path.join(tmp, "home")
        cwd = os.path.join(tmp, "cwd")
        os.makedirs(home)
        os.makedirs(cwd)
        env = {
            "HOME": home,
            "USERPROFILE": home,
            "XDG_DATA_HOME": os.path.join(home, ".local", "share"),
            "XDG_CACHE_HOME": os.path.join(home, ".cache"),
            "PYTHONPATH": str(SRC),
            "TZ": "UTC",
            "LANG": "C.UTF-8",
            "LC_ALL": "C.UTF-8",
            "PATH": "/usr/bin:/bin",
        }
        if name == "outcomes":
            # The no_repo fixture needs git available even on Windows, where
            # the POSIX fallback PATH cannot locate the installed executable.
            git = shutil.which("git")
            if git:
                env["PATH"] = os.path.dirname(git)
        for name_hint in ("SystemRoot", "PATHEXT"):
            if name_hint in os.environ:
                env[name_hint] = os.environ[name_hint]
        proc = subprocess.run(
            [sys.executable, "-c", _PROBE, name],
            cwd=cwd,
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
        )
        if proc.returncode != 0:
            raise AssertionError(
                f"probe {name} failed rc={proc.returncode}: {proc.stderr[-800:]}")
        return json.loads(proc.stdout)


class JsonContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.contracts = {
            name: json.loads((CONTRACTS / f"{name}.json").read_text(encoding="utf-8"))
            for name in COMMANDS
        }

    def test_contract_files_cover_every_json_command(self):
        present = {path.stem for path in CONTRACTS.glob("*.json")}
        self.assertEqual(set(COMMANDS), present)
        for name, contract in self.contracts.items():
            with self.subTest(name=name):
                self.assertIsInstance(contract, dict)
                self.assertTrue(contract, "top-level contract must not be empty")

    def test_contracts_contain_types_only_not_demo_values(self):
        for name, contract in self.contracts.items():
            for leaf in _contract_leaves(contract):
                with self.subTest(name=name, leaf=leaf):
                    self.assertIsInstance(leaf, str)
                    for part in leaf.split("|"):
                        self.assertIn(part, TYPE_NAMES)

    def test_demo_outputs_satisfy_contracts(self):
        for name in COMMANDS:
            with self.subTest(command=name):
                actual = run_isolated(name)
                errors = validate(actual, self.contracts[name])
                self.assertEqual([], errors, f"{name}: " + "; ".join(errors[:8]))

    def test_extra_keys_are_allowed_but_missing_or_retyped_keys_fail(self):
        contract = {
            "schema": "integer",
            "meta": {"ok": "boolean", "label": "string|null"},
            "items": [{"name": "string", "flags": ["string"], "score": "number"}],
        }
        good = {
            "schema": 1, "meta": {"ok": True, "label": None},
            "items": [{"name": "a", "flags": ["x", "y"], "score": 1},
                      {"name": "b", "flags": ["z"], "score": 1.5}],
            "extra": {"anything": [1, 2]},
        }
        self.assertEqual([], validate(good, contract))

        missing = json.loads(json.dumps(good))
        del missing["schema"]
        errors = validate(missing, contract)
        self.assertTrue(any("$.schema" in error and "missing" in error for error in errors), errors)

        retyped = json.loads(json.dumps(good))
        retyped["meta"]["ok"] = "yes"
        errors = validate(retyped, contract)
        self.assertTrue(any("$.meta.ok" in error and "boolean" in error for error in errors), errors)

        retyped = json.loads(json.dumps(good))
        retyped["items"][1]["flags"][0] = 7
        errors = validate(retyped, contract)
        self.assertTrue(any("$.items[1].flags[0]" in error for error in errors), errors)

        retyped = json.loads(json.dumps(good))
        retyped["items"][0]["score"] = 12  # integer is a valid number
        self.assertEqual([], validate(retyped, contract))

        retyped = json.loads(json.dumps(good))
        retyped["meta"]["label"] = 3
        errors = validate(retyped, contract)
        self.assertTrue(any("$.meta.label" in error for error in errors), errors)


class LazyImportHygieneTests(unittest.TestCase):
    _CORE_MODULES = (
        "tokens_cli.service",
        "tokens_cli.quota",
        "tokens_cli.alerts",
        "tokens_cli.setup_cli",
        "tokens_cli.budget_cli",
        "tokens_cli.compare_cli",
        "tokens_cli.watch_cli",
        "tokens_cli.digest",
    )
    _FORBIDDEN_STDLIB = (
        "urllib.request",
        "urllib.error",
        "http.client",
        "plistlib",
        "sqlite3",
        "csv",
        "statistics",
        "tempfile",
        "shutil",
        "subprocess",
        "email.parser",
        "ssl",
        "socket",
    )

    def test_core_modules_defer_heavy_stdlib_imports(self):
        # 1. OS-independent AST guard: none of the 8 core modules may import heavy
        #    stdlib modules at module top level (catches tempfile/shutil even on
        #    Windows where config -> zoneinfo -> tzdata loads them via importlib.resources).
        import ast
        forbidden_top = {
            "urllib", "http", "plistlib", "sqlite3", "csv", "statistics",
            "tempfile", "shutil", "subprocess", "platform", "email", "ssl", "socket",
        }
        for mod_name in self._CORE_MODULES:
            short = mod_name.split(".")[-1]
            src_path = SRC / "tokens_cli" / f"{short}.py"
            tree = ast.parse(src_path.read_text(encoding="utf-8"), filename=str(src_path))
            top_imports = set()
            for node in tree.body:
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        top_imports.add(alias.name.split(".")[0])
                elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                    top_imports.add(node.module.split(".")[0])
            leaked_ast = sorted(top_imports & forbidden_top)
            self.assertEqual([], leaked_ast, f"{mod_name} has forbidden top-level import(s): {leaked_ast}")

        # 2. Subprocess transitive import guard: diff sys.modules against a baseline
        #    after tokens_cli.config (for modules that depend on config) so Windows
        #    tzdata/importlib.resources internals do not mask real transitive leaks.
        probe = (
            "import importlib, json, sys\n"
            "mod_name, pre_config = sys.argv[1], sys.argv[2] == '1'\n"
            "if pre_config:\n"
            "    importlib.import_module('tokens_cli.config')\n"
            "before = set(sys.modules)\n"
            "importlib.import_module(mod_name)\n"
            "forbidden = sys.argv[3:]\n"
            "print(json.dumps([m for m in forbidden if m in sys.modules and m not in before]))\n"
        )
        no_config_mods = {"tokens_cli.setup_cli", "tokens_cli.watch_cli"}
        with tempfile.TemporaryDirectory(prefix="tokens-import-hygiene-") as tmp:
            home = os.path.join(tmp, "home")
            os.makedirs(home)
            env = {
                "HOME": home,
                "USERPROFILE": home,
                "XDG_DATA_HOME": os.path.join(home, ".local", "share"),
                "XDG_CACHE_HOME": os.path.join(home, ".cache"),
                "PYTHONPATH": str(SRC),
                "TZ": "UTC",
                "LANG": "C.UTF-8",
                "LC_ALL": "C.UTF-8",
                "PATH": "/usr/bin:/bin",
            }
            for hint in ("SystemRoot", "PATHEXT"):
                if hint in os.environ:
                    env[hint] = os.environ[hint]
            for mod_name in self._CORE_MODULES:
                with self.subTest(module=mod_name):
                    pre_config = "0" if mod_name in no_config_mods else "1"
                    proc = subprocess.run(
                        [sys.executable, "-c", probe, mod_name, pre_config, *self._FORBIDDEN_STDLIB],
                        cwd=tmp,
                        env=env,
                        capture_output=True,
                        text=True,
                        timeout=30,
                    )
                    self.assertEqual(proc.returncode, 0, proc.stderr[-800:])
                    loaded = json.loads(proc.stdout)
                    self.assertEqual(
                        [],
                        loaded,
                        f"{mod_name} eagerly imported heavy stdlib module(s): {loaded}",
                    )

    def test_subcommand_modules_defer_extra_stdlib_imports(self):
        import ast

        per_module_forbidden = {
            "tokens_cli.budget_cli": ("calendar",),
            "tokens_cli.setup_cli": ("difflib",),
            "tokens_cli.alerts": ("logging", "hashlib"),
        }
        # 1. OS-independent AST guard for top-level imports.
        for mod_name, forbidden in per_module_forbidden.items():
            short = mod_name.split(".")[-1]
            src_path = SRC / "tokens_cli" / f"{short}.py"
            tree = ast.parse(src_path.read_text(encoding="utf-8"), filename=str(src_path))
            top_imports = set()
            for node in tree.body:
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        top_imports.add(alias.name.split(".")[0])
                elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                    top_imports.add(node.module.split(".")[0])
            leaked_ast = sorted(top_imports & set(forbidden))
            self.assertEqual([], leaked_ast, f"{mod_name} has forbidden top-level import(s): {leaked_ast}")

        # 2. Subprocess transitive guard diffed after config (Windows tzdata safe).
        probe = (
            "import importlib, json, sys\n"
            "mod_name, pre_config = sys.argv[1], sys.argv[2] == '1'\n"
            "if pre_config:\n"
            "    importlib.import_module('tokens_cli.config')\n"
            "before = set(sys.modules)\n"
            "importlib.import_module(mod_name)\n"
            "forbidden = sys.argv[3:]\n"
            "print(json.dumps([m for m in forbidden if m in sys.modules and m not in before]))\n"
        )
        no_config_mods = {"tokens_cli.setup_cli"}
        with tempfile.TemporaryDirectory(prefix="tokens-subcmd-hygiene-") as tmp:
            home = os.path.join(tmp, "home")
            os.makedirs(home)
            env = {
                "HOME": home,
                "USERPROFILE": home,
                "XDG_DATA_HOME": os.path.join(home, ".local", "share"),
                "XDG_CACHE_HOME": os.path.join(home, ".cache"),
                "PYTHONPATH": str(SRC),
                "TZ": "UTC",
                "LANG": "C.UTF-8",
                "LC_ALL": "C.UTF-8",
                "PATH": "/usr/bin:/bin",
            }
            for hint in ("SystemRoot", "PATHEXT"):
                if hint in os.environ:
                    env[hint] = os.environ[hint]
            for mod_name, forbidden in per_module_forbidden.items():
                with self.subTest(module=mod_name):
                    pre_config = "0" if mod_name in no_config_mods else "1"
                    proc = subprocess.run(
                        [sys.executable, "-c", probe, mod_name, pre_config, *forbidden],
                        cwd=tmp,
                        env=env,
                        capture_output=True,
                        text=True,
                        timeout=30,
                    )
                    self.assertEqual(proc.returncode, 0, proc.stderr[-800:])
                    loaded = json.loads(proc.stdout)
                    self.assertEqual(
                        [],
                        loaded,
                        f"{mod_name} eagerly imported deferred stdlib module(s): {loaded}",
                    )

        # 3. PEP 562 compatibility: attribute access still resolves lazily.
        import difflib
        import hashlib
        import logging
        from tokens_cli import alerts, setup_cli

        self.assertIs(setup_cli.difflib, difflib)
        self.assertIs(alerts.logging, logging)
        self.assertIs(alerts.hashlib, hashlib)
        self.assertEqual(alerts.LOGGER.name, "tokens.alerts")


def _service_table_rows(markdown):
    return [line for line in markdown.splitlines() if line.startswith("|")]


def _count_unescaped_pipes(line):
    count = 0
    escaped = False
    for ch in line:
        if escaped:
            escaped = False
            continue
        if ch == "\\":
            escaped = True
            continue
        if ch == "|":
            count += 1
    return count


class ServiceColdImportHygieneTests(unittest.TestCase):
    _FORBIDDEN_TOP = (
        "argparse",
        "csv",
        "email",
        "http",
        "platform",
        "plistlib",
        "shutil",
        "socket",
        "sqlite3",
        "ssl",
        "statistics",
        "subprocess",
        "tempfile",
        "urllib",
        "xml",
        "zoneinfo",
    )
    _FORBIDDEN_TRANSITIVE = (
        "argparse",
        "csv",
        "email.parser",
        "http.client",
        "plistlib",
        "shutil",
        "socket",
        "sqlite3",
        "ssl",
        "statistics",
        "subprocess",
        "tempfile",
        "tokens_cli.lang",
        "tokens_cli.sources",
        "urllib.error",
        "urllib.request",
        "xml",
        "xml.parsers.expat",
    )

    def test_no_heavy_top_level_imports_ast(self):
        import ast
        src_path = SRC / "tokens_cli" / "service.py"
        tree = ast.parse(src_path.read_text(encoding="utf-8"), filename=str(src_path))
        top_imports = set()
        for node in tree.body:
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top_imports.add(alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                top_imports.add(node.module.split(".")[0])
        leaked = sorted(top_imports & set(self._FORBIDDEN_TOP))
        self.assertEqual([], leaked, f"unexpected top-level imports: {leaked}")

    def test_isolated_subprocess_import_hygiene(self):
        probe = (
            "import importlib, json, sys\n"
            "importlib.import_module('tokens_cli.config')\n"
            "before = set(sys.modules)\n"
            "importlib.import_module('tokens_cli.service')\n"
            "forbidden = sys.argv[1:]\n"
            "print(json.dumps([m for m in forbidden if m in sys.modules and m not in before]))\n"
        )
        with tempfile.TemporaryDirectory(prefix="tokens-service-light-") as tmp:
            home = os.path.join(tmp, "home")
            os.makedirs(home)
            env = {
                "HOME": home,
                "USERPROFILE": home,
                "XDG_DATA_HOME": os.path.join(home, ".local", "share"),
                "XDG_CACHE_HOME": os.path.join(home, ".cache"),
                "PYTHONPATH": str(SRC),
                "TZ": "UTC",
                "LANG": "C.UTF-8",
                "LC_ALL": "C.UTF-8",
                "PATH": "/usr/bin:/bin",
            }
            for win_key in ("SystemRoot", "PATHEXT", "WINDIR", "SYSTEMDRIVE", "COMSPEC", "TEMP", "TMP"):
                if win_key in os.environ:
                    env[win_key] = os.environ[win_key]
            proc = subprocess.run(
                [sys.executable, "-c", probe, *self._FORBIDDEN_TRANSITIVE],
                cwd=tmp,
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(0, proc.returncode, proc.stderr or proc.stdout)
            leaked = json.loads(proc.stdout.strip())
            self.assertEqual([], leaked, f"transitive heavy imports leaked: {leaked}")

    def test_lazy_getattr_and_falsy_mock_compatibility(self):
        from unittest import mock
        from tokens_cli import service

        with self.assertRaises(AttributeError):
            _ = service.definitely_nonexistent_attribute_xyz

        mod = service.__getattr__("argparse")
        self.assertIs(mod, service.argparse)

        for falsy_value in (None, False, 0, {}):
            with self.subTest(falsy_value=falsy_value):
                with mock.patch.dict(service.__dict__, {"source_registry": falsy_value}, clear=False):
                    self.assertIs(service._get_lazy("source_registry"), falsy_value)


class EstimateLogFootprintTests(unittest.TestCase):
    def _assert_json_strict(self, payload):
        encoded = json.dumps(payload, allow_nan=False)
        decoded = json.loads(encoded)
        self.assertIsInstance(decoded, dict)

    def test_human_units_and_threshold_boundary(self):
        from tokens_cli import service

        cases = [
            (0, "0 B", "ok", False),
            (512, "512 B", "ok", False),
            (1023, "1023 B", "ok", False),
            (1024, "1.0 KiB", "ok", False),
            (1536, "1.5 KiB", "ok", False),
            (1024 * 1024, "1.0 MiB", "ok", False),
            (10 * 1024 * 1024, "10.0 MiB", "ok", False),
            (10 * 1024 * 1024 + 1, "10.0 MiB", "warn", True),
            (int(12.5 * 1024 * 1024), "12.5 MiB", "warn", True),
        ]
        for raw_bytes, expected_human, expected_status, expected_rotate in cases:
            with self.subTest(raw_bytes=raw_bytes):
                res = service.estimate_log_footprint(raw_bytes)
                self._assert_json_strict(res)
                self.assertEqual(raw_bytes, res["bytes"])
                self.assertEqual(expected_human, res["human"])
                self.assertEqual(expected_status, res["status"])
                self.assertEqual(expected_rotate, res["suggest_rotate"])
                self.assertIsNone(res["days_until_warn"])
                self.assertEqual(10.0, res["warn_mb"])
                self.assertEqual(10 * 1024 * 1024, res["warn_bytes"])

    def test_days_until_warn_projections(self):
        from tokens_cli import service

        mib = 1024 * 1024
        res = service.estimate_log_footprint(4 * mib, daily_growth_bytes=2 * mib)
        self._assert_json_strict(res)
        self.assertEqual("ok", res["status"])
        self.assertEqual(3.0, res["days_until_warn"])

        exact = service.estimate_log_footprint(10 * mib, daily_growth_bytes=mib)
        self._assert_json_strict(exact)
        self.assertEqual("ok", exact["status"])
        self.assertEqual(0.0, exact["days_until_warn"])

        over = service.estimate_log_footprint(12 * mib, daily_growth_bytes=mib)
        self._assert_json_strict(over)
        self.assertEqual("warn", over["status"])
        self.assertEqual(0.0, over["days_until_warn"])

        custom = service.estimate_log_footprint(1 * mib, daily_growth_bytes=mib, warn_mb=5.0)
        self._assert_json_strict(custom)
        self.assertEqual(5.0, custom["warn_mb"])
        self.assertEqual(4.0, custom["days_until_warn"])

        frac = service.estimate_log_footprint(0, daily_growth_bytes=3 * mib, warn_mb=1.0)
        self._assert_json_strict(frac)
        self.assertEqual(0.3, frac["days_until_warn"])

    def test_invalid_inputs_rejected_safely(self):
        from tokens_cli import service

        bad_bytes = (None, True, False, -1, -0.5, float("nan"), float("inf"), float("-inf"), "1024", [], {}, 10**500)
        for bad in bad_bytes:
            with self.subTest(bad_log_bytes=bad):
                res = service.estimate_log_footprint(bad, daily_growth_bytes=1024)
                self._assert_json_strict(res)
                self.assertEqual("unknown", res["status"])
                self.assertIsNone(res["bytes"])
                self.assertIsNone(res["human"])
                self.assertIsNone(res["days_until_warn"])
                self.assertFalse(res["suggest_rotate"])

        bad_growth = (None, True, False, 0, -10, float("nan"), float("inf"), float("-inf"), "50", object(), 10**500)
        for bad in bad_growth:
            with self.subTest(bad_growth=bad):
                res = service.estimate_log_footprint(1024, daily_growth_bytes=bad)
                self._assert_json_strict(res)
                self.assertEqual("ok", res["status"])
                self.assertIsNone(res["days_until_warn"])

        bad_warn = (None, True, False, 0, -1.0, float("nan"), float("inf"), float("-inf"), "10", 1e308, 10**500)
        for bad in bad_warn:
            with self.subTest(bad_warn_mb=bad):
                res = service.estimate_log_footprint(1024, daily_growth_bytes=100, warn_mb=bad)
                self._assert_json_strict(res)
                self.assertEqual("unknown", res["status"])
                self.assertIsNone(res["warn_mb"])
                self.assertIsNone(res["warn_bytes"])
                self.assertIsNone(res["days_until_warn"])


class RenderServiceHealthMarkdownTests(unittest.TestCase):
    def _assert_valid_table(self, md):
        self.assertTrue(md.endswith("\n"))
        rows = _service_table_rows(md)
        self.assertGreaterEqual(len(rows), 8)
        for row in rows:
            self.assertEqual(3, _count_unescaped_pipes(row), f"broken Markdown row: {row!r}")

    def test_healthy_macos_en_and_zh(self):
        from tokens_cli import service

        report = {
            "platform": "darwin",
            "exists": True,
            "managed": True,
            "managed_file_valid": True,
            "in_sync": True,
            "drifted_fields": [],
            "log_bytes": int(2.5 * 1024 * 1024),
        }
        en = service.render_service_health_markdown(report, lang="en")
        self._assert_valid_table(en)
        self.assertIn("macOS (launchd)", en)
        self.assertIn("Installed (managed)", en)
        self.assertIn("Valid", en)
        self.assertIn("None (in sync)", en)
        self.assertIn("2.5 MiB", en)
        self.assertIn("`tokens service status`", en)
        self.assertNotIn("rotate", en.lower())

        zh = service.render_service_health_markdown(report, lang="zh")
        self._assert_valid_table(zh)
        self.assertIn("macOS (launchd)", zh)
        self.assertIn("已安装（托管）", zh)
        self.assertIn("有效", zh)
        self.assertIn("无（一致）", zh)
        self.assertIn("2.5 MiB", zh)
        self.assertIn("`tokens service status`", zh)
        self.assertNotIn("轮转", zh)

    def test_drifted_linux_large_log_rotation_hint(self):
        from tokens_cli import service

        report = {
            "platform": "linux",
            "exists": True,
            "managed": True,
            "valid": True,
            "in_sync": False,
            "drifted_fields": ["host", "port", "interval", "exec"],
            "log_bytes": 12 * 1024 * 1024,
        }
        en = service.render_service_health_markdown(report, lang="en")
        self._assert_valid_table(en)
        self.assertIn("Linux (systemd)", en)
        self.assertIn("host, port, interval, exec", en)
        self.assertIn("12.0 MiB", en)
        self.assertIn("rotate", en.lower())
        self.assertIn("`tokens service install`", en)

        zh = service.render_service_health_markdown(report, lang="zh")
        self._assert_valid_table(zh)
        self.assertIn("Linux (systemd)", zh)
        self.assertIn("host, port, interval, exec", zh)
        self.assertIn("12.0 MiB", zh)
        self.assertIn("轮转", zh)
        self.assertIn("`tokens service install`", zh)

    def test_uninstalled_and_windows_schtasks(self):
        from tokens_cli import service

        win = service.render_service_health_markdown(
            {"platform": "win32", "exists": False, "managed": False, "valid": False, "in_sync": False},
            lang="en",
        )
        self._assert_valid_table(win)
        self.assertIn("Windows (schtasks)", win)
        self.assertIn("Not installed", win)
        self.assertIn("`tokens service print`", win)

        linux_missing = service.render_service_health_markdown(
            {"platform": "linux", "exists": False, "managed": False, "in_sync": False},
            lang="zh",
        )
        self._assert_valid_table(linux_missing)
        self.assertIn("Linux (systemd)", linux_missing)
        self.assertIn("未安装", linux_missing)
        self.assertIn("`tokens service install`", linux_missing)

    def test_unmanaged_and_corrupt_managed_file(self):
        from tokens_cli import service

        unmanaged = service.render_service_health_markdown(
            {"platform": "macos", "exists": True, "managed": False, "valid": True, "in_sync": False},
            lang="en",
        )
        self._assert_valid_table(unmanaged)
        self.assertIn("Unmanaged file exists", unmanaged)
        self.assertIn("`tokens service status`", unmanaged)

        corrupt = service.render_service_health_markdown(
            {
                "platform": "macos",
                "exists": True,
                "managed": True,
                "managed_file_valid": False,
                "valid": True,
                "in_sync": False,
            },
            lang="en",
        )
        self._assert_valid_table(corrupt)
        self.assertIn("Invalid", corrupt)
        self.assertIn("`tokens service print` / `tokens service install`", corrupt)

        corrupt_zh = service.render_service_health_markdown(
            {
                "platform": "macos",
                "exists": True,
                "managed": True,
                "managed_file_valid": False,
                "in_sync": False,
            },
            lang="zh",
        )
        self._assert_valid_table(corrupt_zh)
        self.assertIn("无效", corrupt_zh)

    def test_exact_10mib_no_rotation_warning(self):
        from tokens_cli import service

        md = service.render_service_health_markdown(
            {"platform": "macos", "exists": True, "managed": True, "valid": True, "in_sync": True, "log_bytes": 10 * 1024 * 1024},
            lang="en",
        )
        self._assert_valid_table(md)
        self.assertIn("10.0 MiB", md)
        self.assertNotIn("rotate", md.lower())

    def test_direct_inspect_service_drift_integration(self):
        from tokens_cli import service

        with tempfile.TemporaryDirectory(prefix="tokens-drift-md-") as tmp:
            plist_path = Path(tmp) / "io.github.tokens.serve.plist"
            plist_path.write_text(
                service.render_macos_plist(
                    label="io.github.tokens.serve",
                    serve_args=["--port", "9001"],
                    python_executable="/usr/bin/python3",
                    home=tmp,
                ),
                encoding="utf-8",
            )
            drift = service.inspect_service_drift(
                plist_path,
                platform="macos",
                serve_args=["--port", "8765"],
                python_executable="/usr/bin/python3",
                label="io.github.tokens.serve",
            )
            md = service.render_service_health_markdown(drift, lang="en")
            self._assert_valid_table(md)
            self.assertIn("Installed (managed)", md)
            self.assertIn("Valid", md)
            self.assertIn("port", md)
            self.assertNotIn(tmp, md)

    def test_privacy_canaries_and_path_stripping(self):
        from tokens_cli import service

        report = {
            "platform": "darwin",
            "exists": True,
            "managed": True,
            "managed_file_valid": True,
            "in_sync": False,
            "drifted_fields": [
                "/Users/alice/Library/LaunchAgents/io.github.tokens.serve.plist",
                "/Users/\u200balice/secret/config.json",
                "/home/carol/.config/systemd/user/tokens-serve.service",
                r"C:\Users\bob\AppData\Local\tokens-serve.log",
                r"D:/Users/dave/private.plist",
                r"\\fileserver\share\eve\secret.log",
                "~/Library/Logs/tokens-serve.log",
                "file:/Users/frank/data.db",
                "Authorization: Bearer sk-1234567890abcdef",
                "api_key=supersecretvalue999",
            ],
            "log_bytes": 512,
        }
        for lang in ("en", "zh"):
            md = service.render_service_health_markdown(report, lang=lang)
            self._assert_valid_table(md)
            for canary in (
                "alice",
                "bob",
                "carol",
                "dave",
                "eve",
                "frank",
                "fileserver",
                "AppData",
                "LaunchAgents",
                "tokens-serve.service",
                "sk-1234567890abcdef",
                "supersecretvalue999",
                "C:",
                "D:",
            ):
                self.assertNotIn(canary, md, f"canary leaked ({lang}): {canary}")
            self.assertIn("512 B", md)

    def test_ansi_osc_bidi_and_markdown_table_injection_sanitized(self):
        from tokens_cli import service

        hostile = [
            "\x1b[31mport\x1b[0m",
            "\x9b1minterval\x9b0m",
            "\x1b]8;;https://evil.example\x07click\x1b]8;;\x07",
            "\x1b]0;pwned\x1b\\exec",
            "\x9d0;hidden\x9chost",
            "\u202e\u2066bidi\u2069\u200b\ufeff",
            "a\\b|c\n| forged | row |",
            "line1\r\nline2\u2028line3",
        ]
        report = {
            "platform": "\x1b[32mlinux\x1b[0m",
            "exists": True,
            "managed": True,
            "managed_file_valid": True,
            "in_sync": False,
            "drifted_fields": hostile,
            "log_bytes": 1536,
        }
        md = service.render_service_health_markdown(report, lang="en")
        self._assert_valid_table(md)
        self.assertIn("Linux (systemd)", md)
        self.assertIn("port", md)
        self.assertIn("interval", md)
        self.assertIn("exec", md)
        self.assertIn("host", md)
        self.assertIn(r"a\\b\|c \| forged \| row \|", md)
        self.assertNotIn("\x1b", md)
        self.assertNotIn("\x9b", md)
        self.assertNotIn("\x9d", md)
        self.assertNotIn("\x07", md)
        self.assertNotIn("\u202e", md)
        self.assertNotIn("\u2066", md)
        self.assertNotIn("\u2069", md)
        self.assertNotIn("\u200b", md)
        self.assertNotIn("\ufeff", md)
        self.assertNotIn("evil.example", md)
        self.assertNotIn("pwned", md)
        self.assertNotIn("| forged |", md)

    def test_malformed_inputs_never_crash(self):
        from tokens_cli import service

        malformed = [
            None,
            [],
            123,
            "oops",
            float("nan"),
            float("inf"),
            {},
            {
                "platform": 42,
                "exists": "yes",
                "managed": 1,
                "managed_file_valid": "true",
                "in_sync": "nope",
                "drifted_fields": "port",
                "log_bytes": float("nan"),
            },
            {
                "platform": "darwin",
                "drifted_fields": [None, True, False, "", 123, "port", "port"],
                "log_bytes": -999,
            },
            {
                "platform": "macos",
                "log_bytes": float("inf"),
            },
            {
                "platform": "macos",
                "log_bytes": True,
            },
        ]
        for payload in malformed:
            for lang in ("en", "zh", "zh-CN", None, 123):
                with self.subTest(payload=payload, lang=lang):
                    md = service.render_service_health_markdown(payload, lang=lang)
                    self._assert_valid_table(md)

    def test_r155_unmanaged_corrupt_path_redaction_dcs_and_lazy_mocks(self):
        import math
        from unittest import mock
        from tokens_cli import service

        # P1-1: Unmanaged file that is also invalid/corrupt must suggest status, never install.
        unmanaged_bad = {
            "platform": "macos",
            "exists": True,
            "managed": False,
            "managed_file_valid": False,
            "in_sync": False,
            "drifted_fields": ["exec"],
            "log_bytes": 128,
        }
        md_unmanaged = service.render_service_health_markdown(unmanaged_bad, lang="en")
        self._assert_valid_table(md_unmanaged)
        self.assertIn("`tokens service status`", md_unmanaged)
        self.assertNotIn("`tokens service install`", md_unmanaged)

        # P1-2 & P2-2: Mixed-case/URI/UNC/space paths and DCS/APC/PM sequences must be redacted.
        hostile_paths = [
            "file:///users/alice/secret.plist",
            "file:/users/alice/secret.plist",
            "foo:/HOME/bob/cfg",
            "dir:/TMP/alice_secret",
            "//server/share/eve/secret.log",
            "\\Users\\alice\\secret",
            "prefix/Users/alice/a.plist",
            "/Users/Alice Smith/secret.plist",
            "\x1bP;DCS_LEAK\x1b\\after",
            "\x1b_APC_LEAK\x1b\\ok",
            "\x1b^PM_LEAK\x1b\\done",
        ]
        md_paths = service.render_service_health_markdown(
            {
                "platform": "macos",
                "exists": True,
                "managed": True,
                "managed_file_valid": True,
                "in_sync": False,
                "drifted_fields": hostile_paths,
            },
            lang="en",
        )
        self._assert_valid_table(md_paths)
        for canary in ("alice", "bob", "eve", "Alice", "Smith", "secret", "DCS_LEAK", "APC_LEAK", "PM_LEAK"):
            self.assertNotIn(canary, md_paths)

        # P2-1: Lazy helpers must honor mock.patch on service.<mod>.
        with mock.patch.dict(service.__dict__, {"subprocess": None}):
            with self.assertRaises(AttributeError):
                service.run_service_command(["true"])

        # P3: -0.0 normalized and rounding boundaries stay clean.
        neg_zero = service.estimate_log_footprint(-0.0)
        self.assertEqual(neg_zero["bytes"], 0.0)
        self.assertEqual(math.copysign(1.0, neg_zero["bytes"]), 1.0)
        self.assertEqual(service.estimate_log_footprint(1023.6)["human"], "1.0 KiB")
        self.assertEqual(service.estimate_log_footprint(1024 * 1024 - 1)["human"], "1.0 MiB")


class ServiceEnvDiagnosisTests(unittest.TestCase):
    def _tree(self, root):
        return sorted(
            (os.path.relpath(os.path.join(d, n), root), os.path.getsize(os.path.join(d, n)))
            if os.path.isfile(os.path.join(d, n)) else (os.path.relpath(os.path.join(d, n), root), -1)
            for d, dirs, files in os.walk(root) for n in dirs + files
        )

    def _write(self, path, text):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode("utf-8"))

    def _diag(self, service, **kwargs):
        from unittest import mock
        with mock.patch.object(service, "run_service_command", side_effect=AssertionError("no subprocess")):
            result = service.diagnose_service_environment(**kwargs)
        dumped = json.dumps(result, allow_nan=False)
        self.assertNotIn("-0.0", dumped)
        self.assertEqual("tokens.service_env_diag.v1", result["schema"])
        return result

    def test_platform_matrix(self):
        from tokens_cli import service

        cases = {
            "darwin": ("darwin", "launchd", "~/Library/LaunchAgents/io.github.tokens.serve.plist"),
            "macOS": ("darwin", "launchd", "~/Library/LaunchAgents/io.github.tokens.serve.plist"),
            "Linux": ("linux", "systemd-user", "~/.config/systemd/user/tokens-serve.service"),
            "linux2": ("linux", "systemd-user", "~/.config/systemd/user/tokens-serve.service"),
            "WIN32": ("win32", "task-scheduler", "%LOCALAPPDATA%\\tokens\\TokensServe.vbs"),
            " Windows ": ("win32", "task-scheduler", "%LOCALAPPDATA%\\tokens\\TokensServe.vbs"),
        }
        with tempfile.TemporaryDirectory(prefix="tokens-diag-") as tmp:
            for raw, (plat, manager, loc) in cases.items():
                with self.subTest(platform=raw):
                    r = self._diag(service, platform=raw, home=tmp)
                    self.assertEqual(plat, r["platform"])
                    self.assertEqual(manager, r["manager"])
                    self.assertEqual(loc, r["unit_location"])
                    self.assertTrue(r["supported"])
                    self.assertEqual(8765, r["port"])
                    self.assertTrue(r["port_valid"])
                    self.assertFalse(r["installed"])
                    self.assertEqual("ready", r["status"])
                    self.assertEqual([], r["issues"])
            for raw in ("plan9", "", None.__class__, 42, True, "\x1b]0;x", "/Users/bob"):
                with self.subTest(unsupported=raw):
                    r = self._diag(service, platform=raw, home=tmp)
                    self.assertEqual("unsupported", r["platform"])
                    self.assertEqual("none", r["manager"])
                    self.assertFalse(r["supported"])
                    self.assertEqual("unsupported", r["status"])
                    self.assertIsNone(r["unit_location"])
                    self.assertIn("unsupported_platform", r["issues"])
                    self.assertNotIn("bob", json.dumps(r))

    def test_port_validation(self):
        from tokens_cli import service

        for bad in (True, False, 0, 65536, 70000, -1, "8765", float("nan"), float("inf"), -0.0, 8765.0, [], {}):
            with self.subTest(port=bad):
                r = self._diag(service, platform="linux", port=bad, home=tempfile.gettempdir() + "/nonexistent-tokens-home")
                self.assertFalse(r["port_valid"])
                self.assertIsNone(r["port"])
                self.assertIn("invalid_port", r["issues"])
                self.assertEqual("invalid_config", r["status"])
        for good in (1, 8765, 65535):
            r = self._diag(service, platform="linux", port=good, home=tempfile.gettempdir() + "/nonexistent-tokens-home")
            self.assertEqual(good, r["port"])
            self.assertTrue(r["port_valid"])
            self.assertEqual("ready", r["status"])
        r = self._diag(service, platform="plan9", port=0)
        self.assertEqual("unsupported", r["status"])
        self.assertIn("invalid_port", r["issues"])

    def test_label_validation(self):
        from tokens_cli import service

        r = self._diag(service, platform="darwin", label="my.label-1", home="/nonexistent-tokens-home")
        self.assertEqual("my.label-1", r["label"])
        self.assertEqual("~/Library/LaunchAgents/my.label-1.plist", r["unit_location"])
        r = self._diag(service, platform="linux", label="mine.service", home="/nonexistent-tokens-home")
        self.assertEqual("mine", r["label"])
        for bad in ("../evil", "a/b", "a\\b", "a;rm -rf /", "`x`", "a\x1b[31m", "a\nb", "", "  ", 5, True,
                    "~/x", "/Users/bob/x", "x" * 500, ".hidden", "a|b"):
            with self.subTest(label=bad):
                r = self._diag(service, platform="darwin", label=bad, home="/nonexistent-tokens-home")
                self.assertIn("invalid_label", r["issues"])
                self.assertEqual("invalid_config", r["status"])
                self.assertEqual("io.github.tokens.serve", r["label"])
                self.assertNotIn("bob", json.dumps(r))
                self.assertNotIn("..", json.dumps(r))

    def test_installed_drift_and_privacy_with_temp_home(self):
        from tokens_cli import service

        with tempfile.TemporaryDirectory(prefix="tokens-diag-home-") as tmp:
            home = Path(tmp) / "secret-user-home"
            home.mkdir()
            before = self._tree(tmp)
            r = self._diag(service, platform="darwin", home=home)
            self.assertFalse(r["installed"])
            self.assertEqual("ready", r["status"])
            self.assertEqual(before, self._tree(tmp))

            label = service.DEFAULT_MACOS_LABEL
            plist = service.render_macos_plist(label=label, serve_args=service.build_serve_args(port=8765), home=home)
            self._write(home / "Library" / "LaunchAgents" / f"{label}.plist", plist)
            unit = service.render_linux_unit(serve_args=service.build_serve_args(port=8765))
            self._write(home / ".config" / "systemd" / "user" / "tokens-serve.service", unit)
            before = self._tree(tmp)

            r = self._diag(service, platform="darwin", home=home)
            self.assertTrue(r["installed"])
            self.assertEqual("installed", r["status"])
            self.assertEqual([], r["issues"])
            r = self._diag(service, platform="linux", home=str(home))
            self.assertTrue(r["installed"])
            self.assertEqual("installed", r["status"])

            for plat in ("darwin", "linux"):
                r = self._diag(service, platform=plat, port=9100, home=home)
                self.assertTrue(r["installed"])
                self.assertEqual("drift", r["status"], r)
                self.assertIn("config_drift", r["issues"])

            # Windows never inspects the filesystem.
            r = self._diag(service, platform="win32", home=home)
            self.assertFalse(r["installed"])

            # Corrupt and unmanaged units.
            self._write(home / ".config" / "systemd" / "user" / "tokens-serve.service", "\x00garbage\n")
            r = self._diag(service, platform="linux", home=home)
            self.assertTrue(r["installed"])
            self.assertEqual("invalid_config", r["status"])
            self.assertIn("invalid_unit_file", r["issues"])
            unmanaged = unit.replace(service.SYSTEMD_MARKER_LINE, "# custom")
            self._write(home / ".config" / "systemd" / "user" / "tokens-serve.service", unmanaged)
            r = self._diag(service, platform="linux", home=home)
            self.assertEqual("drift", r["status"])
            self.assertIn("unmanaged_unit", r["issues"])
            before = self._tree(tmp)

            # Oversized file is reported invalid, never read in full.
            self._write(home / ".config" / "systemd" / "user" / "tokens-serve.service", "#" * (600 * 1024))
            r = self._diag(service, platform="linux", home=home)
            self.assertEqual("invalid_config", r["status"])
            before = self._tree(tmp)
            self._diag(service, platform="linux", home=home)
            self.assertEqual(before, self._tree(tmp))

            for plat in ("darwin", "linux", "win32", "plan9"):
                for kw in ({}, {"port": 9100}, {"label": "../x"}):
                    dumped = json.dumps(self._diag(service, platform=plat, home=home, **kw))
                    for canary in (tmp, str(home), "secret-user-home", Path(tmp).name):
                        self.assertNotIn(canary, dumped)

    def test_symlink_unit_is_invalid_and_inputs_not_mutated(self):
        from tokens_cli import service

        with tempfile.TemporaryDirectory(prefix="tokens-diag-link-") as tmp:
            home = Path(tmp)
            target = home / "elsewhere.service"
            target.write_text("[Service]\n", encoding="utf-8")
            unit_dir = home / ".config" / "systemd" / "user"
            unit_dir.mkdir(parents=True)
            try:
                os.symlink(str(target), str(unit_dir / "tokens-serve.service"))
            except (OSError, NotImplementedError, AttributeError):
                self.skipTest("symlinks unavailable")
            r = self._diag(service, platform="linux", home=home)
            self.assertTrue(r["installed"])
            self.assertEqual("invalid_config", r["status"])
            self.assertNotIn("elsewhere", json.dumps(r))
        kwargs = {"platform": "Linux", "port": 8765, "label": "abc", "home": "/nonexistent-tokens-home"}
        snapshot = dict(kwargs)
        self._diag(service, **kwargs)
        self.assertEqual(snapshot, kwargs)

    def test_bad_home_does_not_crash(self):
        from tokens_cli import service

        for bad_home in (123, "bad\x00home", "/nonexistent-tokens-home"):
            with self.subTest(home=bad_home):
                r = self._diag(service, platform="linux", home=bad_home)
                self.assertFalse(r["installed"])
                self.assertEqual("ready", r["status"])


class ServiceInstallChecklistTests(unittest.TestCase):
    _SECTIONS_EN = ("#### 1. Install", "#### 2. Verify", "#### 3. Log & Drift Check", "#### 4. Rollback")
    _SECTIONS_ZH = ("#### 1. 安装", "#### 2. 验证", "#### 3. 日志与漂移检查", "#### 4. 卸载回滚")

    def test_platform_language_matrix(self):
        from tokens_cli import service

        for plat, manager_hint in (("darwin", "launchd"), ("macos", "launchd"), ("linux", "systemd"),
                                   ("win32", "Task Scheduler"), ("windows", "Task Scheduler"),
                                   ("plan9", None), (None, None)):
            for lang, sections in (("en", self._SECTIONS_EN), ("zh", self._SECTIONS_ZH), ("zh-CN", self._SECTIONS_ZH)):
                with self.subTest(platform=plat, lang=lang):
                    md = service.render_service_install_checklist_markdown(plat, port=9000, lang=lang)
                    self.assertTrue(md.endswith("\n"))
                    for heading in sections:
                        self.assertIn(heading, md)
                    self.assertIn("http://127.0.0.1:9000", md)
                    if plat in ("darwin", "macos", "linux", "win32", "windows"):
                        self.assertIn("tokens service install --port 9000", md)
                        self.assertIn("tokens service status --port 9000", md)
                        self.assertIn("tokens service uninstall", md)
                        self.assertIn(manager_hint, md)
                    if plat == "plan9":
                        self.assertNotIn("launchctl", md)
                        self.assertNotIn("systemctl", md)
                        self.assertNotIn("tokens service install --port", md)
                        self.assertIn("tokens serve --port 9000", md)
                    if lang == "en":
                        md.encode("cp1252")
                        md.encode("ascii")
                    self.assertNotIn("\u2013", md)
                    self.assertNotIn("\u2192", md)
                    self.assertNotIn(str(Path.home()), md)

    def test_unit_placeholders_and_custom_label(self):
        from tokens_cli import service

        mac = service.render_service_install_checklist_markdown("darwin", label="my.app-1")
        self.assertIn("~/Library/LaunchAgents/my.app-1.plist", mac)
        self.assertIn("--label my.app-1", mac)
        linux = service.render_service_install_checklist_markdown("linux", label="svc.service")
        self.assertIn("~/.config/systemd/user/svc.service", linux)
        win = service.render_service_install_checklist_markdown("win32")
        self.assertIn("%LOCALAPPDATA%\\tokens\\TokensServe.vbs", win)
        default = service.render_service_install_checklist_markdown("darwin")
        self.assertNotIn("--label", default)

    def test_invalid_ports_fall_back_with_warning(self):
        from tokens_cli import service

        for bad in (True, False, 0, 65536, -5, "8765", "8765; rm -rf /", float("nan"), float("inf"), [], b"1"):
            for lang in ("en", "zh"):
                with self.subTest(port=bad, lang=lang):
                    md = service.render_service_install_checklist_markdown("linux", port=bad, lang=lang)
                    self.assertIn("--port 8765", md)
                    self.assertIn("http://127.0.0.1:8765", md)
                    self.assertTrue(md.count("\n> ") + md.startswith("> ") >= 1, md)
                    self.assertNotIn("rm -rf", md)
                    self.assertNotIn("nan", md.lower())
                    self.assertNotIn("inf", md.lower().replace("info", ""))

    def test_adversarial_label_and_platform_are_sanitized(self):
        from tokens_cli import service

        hostile = (
            "x; rm -rf /", "`touch /tmp/pwn`", "$(id)", "a|b\\|c", "```\n# injected", "\x1b[31mred\x1b[0m",
            "\x1b]0;title", "\x1bPdcs", "\x1b_apc", "\x1b^pm", "\x1bXsos", "\x9d0;osc", "\x90dcs", "\x9b31m",
            "\x1b(B", "\u202e\u2066bidi", "a\u200bb", "file:///Users/bob/secret", "file:/Users/bob/secret",
            "\\\\server\\share\\secret", "C:\\Users\\bob\\secret", "/Users/bob/secret", "~/secret", "~bob/secret",
            "../../etc/passwd", "line1\nline2\r\nline3", "\x00nul", "http://127.0.0.1:1/x",
        )
        canaries = ("rm -rf", "touch", "$(id)", "injected", "\x1b", "\x9b", "\x9d", "\x90", "\u202e", "\u200b",
                    "bob", "secret", "server", "passwd", "pwn", "\x00", "title", "dcs", "apc")
        for raw in hostile:
            for plat_arg, label_arg in ((raw, raw), ("linux", raw), (raw, None), ("darwin", raw)):
                for lang in ("en", "zh"):
                    with self.subTest(raw=raw, platform=plat_arg, lang=lang):
                        md = service.render_service_install_checklist_markdown(plat_arg, label=label_arg, lang=lang)
                        for canary in canaries:
                            self.assertNotIn(canary, md)
                        self.assertEqual(0, md.count("```"))
                        self.assertNotIn("\\|", md)
                        for ch in md:
                            if ch not in "\n":
                                self.assertNotIn(unicodedata.category(ch), ("Cc", "Cf"), repr(ch))
                        if lang == "en":
                            md.encode("cp1252")
                        # Only fixed backtick-delimited code spans: even number of backticks per line.
                        for line in md.splitlines():
                            self.assertEqual(0, line.count("`") % 2, line)
                            if line.startswith("|"):
                                self.assertEqual(3, line.count("|"), line)

        recognised = service.render_service_install_checklist_markdown("\x1b[1mdarwin\x1b[0m")
        self.assertIn("launchd", recognised)
        unknown = service.render_service_install_checklist_markdown("weird-os_1")
        self.assertIn("`weird-os_1`", unknown)
        self.assertEqual(service.render_service_install_checklist_markdown("/Users/bob/x"),
                         service.render_service_install_checklist_markdown("\\\\h\\s\\x"))

    def test_redos_adversarial_inputs_are_fast(self):
        import time
        from tokens_cli import service

        payloads = []
        for size in (20 * 1024, 50 * 1024):
            payloads += [
                "\x1b]" + "a" * size,
                "\x1bP" + "b" * size,
                "\x1b[" + "1;" * (size // 2),
                "/Users/" + "a b " * (size // 4),
                "file:" + "x /" * (size // 3),
                "~" + "a" * size,
                "\\\\" + "a\\" * (size // 2),
                "C:\\" + "a " * (size // 2),
                "`" * size,
                "|" * size,
            ]
        for payload in payloads:
            for kwargs in ({"label": payload}, {"platform": payload}, {"port": payload}):
                with self.subTest(prefix=repr(payload[:12]), kw=next(iter(kwargs))):
                    best = None
                    for _ in range(3):
                        started = time.perf_counter()
                        service.render_service_install_checklist_markdown(**kwargs, lang="en")
                        service.diagnose_service_environment(**kwargs)
                        elapsed = time.perf_counter() - started
                        best = elapsed if best is None else min(best, elapsed)
                    self.assertLess(best, 0.2, f"{best * 1000:.2f}ms")

    def test_no_new_top_level_imports_and_read_only_helpers(self):
        import ast
        src = (SRC / "tokens_cli" / "service.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        top = set()
        for node in tree.body:
            if isinstance(node, ast.Import):
                top.update(a.name.split(".")[0] for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                top.add(node.module.split(".")[0])
        self.assertEqual(
            {"__future__", "datetime", "errno", "json", "math", "os", "pathlib", "posixpath", "re", "shlex",
             "stat", "sys", "time", "unicodedata"},
            top,
        )
        from unittest import mock
        from tokens_cli import service
        with mock.patch.object(service, "run_service_command", side_effect=AssertionError("subprocess")):
            service.diagnose_service_environment(platform="darwin", home="/nonexistent-tokens-home")
            service.render_service_install_checklist_markdown("linux")
        env = dict(os.environ)
        env["PYTHONPATH"] = str(SRC)
        proc = subprocess.run(
            [
                sys.executable,
                "-c",
                (
                    "import sys; from tokens_cli import service; "
                    "service.diagnose_service_environment(platform='darwin', home='/nonexistent-tokens-home'); "
                    "service.render_service_install_checklist_markdown('linux'); "
                    "assert 'subprocess' not in service.__dict__, 'subprocess in service.__dict__'; "
                    "assert 'subprocess' not in sys.modules, 'subprocess in sys.modules'"
                ),
            ],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)


class AlertsWebhookTests(unittest.TestCase):
    def test_alerts_no_heavy_top_level_imports_ast(self):
        import ast

        src_path = SRC / "tokens_cli" / "alerts.py"
        tree = ast.parse(src_path.read_text(encoding="utf-8"), filename=str(src_path))
        top_imports = set()
        for node in tree.body:
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top_imports.add(alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                top_imports.add(node.module.split(".")[0])
        forbidden = {
            "urllib", "ipaddress", "unicodedata", "logging",
            "hashlib", "platform", "shutil", "subprocess",
        }
        self.assertEqual([], sorted(top_imports & forbidden))

    def test_validate_webhook_url_accepts_valid_https_offline(self):
        import socket
        from unittest import mock
        from tokens_cli import alerts

        valid_urls = [
            "https://hooks.slack.com/services/T00000000/B00000000/XXXXXXXXXXXXXXXXXXXX",
            "https://discord.com/api/webhooks/123456789012345678/abcdef123456",
            "https://alerts.example.org/v1/webhook",
            "https://alerts.example.org:8443/v1/webhook?channel=ops",
            "HTTPS://hooks.example.com:443/tokens",
            "https://hooks.example.com./tokens",
            "https://93.184.216.34/webhook",
            "https://[2606:2800:220:1:248:1893:25c8:1946]/webhook",
        ]
        with mock.patch.object(socket, "getaddrinfo", side_effect=AssertionError("DNS forbidden")), \
             mock.patch.object(socket, "socket", side_effect=AssertionError("network forbidden")):
            for url in valid_urls:
                with self.subTest(url=url):
                    self.assertEqual((True, "ok"), alerts.validate_webhook_url(url))

    def test_validate_webhook_url_rejects_ssrf_and_never_echoes_secret(self):
        import socket
        from unittest import mock
        from tokens_cli import alerts

        bad_cases = [
            None,
            123,
            [],
            "",
            "https://hooks.example.com/" + ("a" * 2050),
            "https://hooks.example.com/path with space",
            "https://hooks.example.com/path\nnewline",
            "https://hooks.example.com/path\r\ninjected",
            "https://hooks.example.com/path\ttab",
            "https://hooks.example.com/\x00null",
            "https://hooks.example.com/\u202ebidi",
            "https://hooks.example.com/\u200bzwsp",
            "https://hooks.example.com/a\\@127.0.0.1",
            "http://hooks.slack.com/services/T00/B00/XXX",
            "file:///etc/passwd",
            "ftp://hooks.example.com/file",
            "javascript:alert(1)",
            "data:text/plain,hello",
            "gopher://127.0.0.1:6379/_INFO",
            "https://user:supersecretpass@hooks.slack.com/services/x",
            "https://alice@hooks.example.com/hook",
            "https://@hooks.example.com/hook",
            "https:///no-host",
            "https:hooks.example.com/no-slashes",
            "https://hooks.example.com:0/hook",
            "https://hooks.example.com:65536/hook",
            "https://hooks.example.com:abc/hook",
            "https://hooks.example.com:/hook",
            "https://hooks.example.com:80:80/hook",
            "https://hooks.example.com:\u0664\u0664\u0663/hook",
            "https://localhost/hook",
            "https://LOCALHOST./hook",
            "https://api.localhost/hook",
            "https://printer.local/hook",
            "https://service.internal/hook",
            "https://host.localdomain/hook",
            "https://nas.home.arpa/hook",
            "https://metadata/computeMetadata/v1/",
            "https://redis:6379/",
            "https://intranet/hook",
            "https://127.0.0.1/hook",
            "https://127.255.255.254/hook",
            "https://127.0.0.1./hook",
            "https://10.0.0.1/hook",
            "https://172.16.0.1/hook",
            "https://172.31.255.254/hook",
            "https://192.168.1.10/hook",
            "https://169.254.169.254/latest/meta-data/",
            "https://100.64.0.1/hook",
            "https://100.127.255.254/hook",
            "https://0.0.0.0/hook",
            "https://0.1.2.3/hook",
            "https://224.0.0.1/hook",
            "https://240.0.0.1/hook",
            "https://198.18.0.1/hook",
            "https://192.0.2.1/hook",
            "https://198.51.100.1/hook",
            "https://203.0.113.1/hook",
            "https://[::1]/hook",
            "https://[0:0:0:0:0:0:0:1]/hook",
            "https://[fe80::1]/hook",
            "https://[fe80::1%25eth0]/hook",
            "https://[fc00::1]/hook",
            "https://[fd12:3456:789a::1]/hook",
            "https://[::]/hook",
            "https://[ff02::1]/hook",
            "https://[2001:db8::1]/hook",
            "https://[::ffff:127.0.0.1]/hook",
            "https://[::ffff:169.254.169.254]/hook",
            "https://[::ffff:7f00:1]/hook",
            "https://[::ffff:10.0.0.1]/hook",
            "https://[::ffff:93.184.216.34]/hook",
            "https://[64:ff9b::169.254.169.254]/hook",
            "https://[2002:7f00:0001::]/hook",
            "https://2130706433/hook",
            "https://2852039166/hook",
            "https://0x7f000001/hook",
            "https://0177.0.0.1/hook",
            "https://127.1/hook",
            "https://127.0.1/hook",
            "https://0x7f.0.0.1/hook",
            "https://169.254.0xa9fe/hook",
            "https://0177.0x0.0.1/hook",
            "https://127.0.0.999/hook",
            "https://\uff11\uff12\uff17.\uff10.\uff10.\uff11/hook",
            "https://example..com/hook",
            "https://bad_host.example.com/hook",
        ]
        self.assertGreaterEqual(len(bad_cases), 50)
        with mock.patch.object(socket, "getaddrinfo", side_effect=AssertionError("DNS forbidden")), \
             mock.patch.object(socket, "socket", side_effect=AssertionError("network forbidden")):
            for url in bad_cases:
                with self.subTest(url=url):
                    ok, reason = alerts.validate_webhook_url(url)
                    self.assertFalse(ok)
                    self.assertIsInstance(reason, str)
                    self.assertTrue(reason)
                    self.assertNotIn("supersecretpass", reason)
                    self.assertNotIn("alice", reason)
                    self.assertNotIn("127.0.0.1", reason)
                    self.assertNotIn("169.254", reason)
                    self.assertNotIn("slack.com", reason)
                    self.assertNotIn("example.com", reason)

    def test_format_webhook_payload_targets_and_bilingual(self):
        from tokens_cli import alerts

        event = {
            "rule": "absolute",
            "severity": "critical",
            "session_key": "0123456789abcdef01234567",
            "cost_usd": 24.5,
            "threshold_usd": 10.0,
            "baseline_usd": 3.2,
            "tool": "claude",
            "model": "claude-sonnet-4",
            "message": "High spend detected",
            "timestamp": "2026-12-27T05:00:00+00:00",
        }

        for lang in ("en", "zh"):
            generic = alerts.format_webhook_payload(event, target="generic", lang=lang)
            json.dumps(generic, allow_nan=False)
            self.assertEqual(1, generic["schema_version"])
            self.assertEqual("spend_alert", generic["event"])
            self.assertEqual("critical", generic["severity"])
            self.assertEqual("absolute", generic["rule"])
            self.assertEqual("claude", generic["source"])
            self.assertEqual("Claude Code", generic["tool"])
            self.assertEqual("claude-sonnet-4", generic["model"])
            self.assertEqual("0123456789abcdef01234567", generic["session_key"])
            self.assertEqual(24.5, generic["cost_usd"])
            self.assertEqual(10.0, generic["threshold_usd"])
            self.assertEqual(3.2, generic["baseline_usd"])
            self.assertEqual("2026-12-27T05:00:00+00:00", generic["timestamp"])
            self.assertEqual(lang, generic["lang"])

            slack = alerts.format_webhook_payload(event, target="slack", lang=lang)
            json.dumps(slack, allow_nan=False)
            self.assertIn("text", slack)
            self.assertIsInstance(slack["blocks"], list)
            self.assertEqual("header", slack["blocks"][0]["type"])
            self.assertEqual("section", slack["blocks"][1]["type"])
            self.assertEqual("section", slack["blocks"][2]["type"])
            self.assertIn("fields", slack["blocks"][2])
            if lang == "zh":
                self.assertIn("严重", slack["blocks"][0]["text"]["text"])
            else:
                self.assertIn("Critical", slack["blocks"][0]["text"]["text"])

            discord = alerts.format_webhook_payload(event, target="discord", lang=lang)
            json.dumps(discord, allow_nan=False)
            self.assertIn("content", discord)
            self.assertEqual({"parse": []}, discord["allowed_mentions"])
            self.assertEqual(1, len(discord["embeds"]))
            embed = discord["embeds"][0]
            self.assertEqual(0xD93025, embed["color"])
            self.assertEqual("2026-12-27T05:00:00+00:00", embed["timestamp"])
            self.assertTrue(len(embed["fields"]) >= 5)
            if lang == "zh":
                self.assertIn("严重", embed["title"])
            else:
                self.assertIn("Critical", embed["title"])

            feishu = alerts.format_webhook_payload(event, target="feishu", lang=lang)
            json.dumps(feishu, allow_nan=False)
            self.assertEqual("interactive", feishu["msg_type"])
            self.assertEqual("red", feishu["card"]["header"]["template"])

            wecom = alerts.format_webhook_payload(event, target="wecom", lang=lang)
            wecom_raw = json.dumps(wecom, ensure_ascii=False, allow_nan=False)
            self.assertEqual("markdown", wecom["msgtype"])
            self.assertIn("content", wecom["markdown"])
            self.assertNotIn("mentioned_list", wecom_raw)
            self.assertNotIn("mentioned_mobile_list", wecom_raw)
            self.assertLess(len(wecom["markdown"]["content"].encode("utf-8")), 4096)
            self.assertIn('<font color="warning">', wecom["markdown"]["content"])
            if lang == "zh":
                self.assertIn("严重", wecom["markdown"]["content"])
            else:
                self.assertIn("Critical", wecom["markdown"]["content"])
                self.assertTrue(wecom_raw.isascii())
                wecom_raw.encode("cp1252")

            dingtalk = alerts.format_webhook_payload(event, target="dingtalk", lang=lang)
            dt_raw = json.dumps(dingtalk, ensure_ascii=False, allow_nan=False)
            self.assertEqual("markdown", dingtalk["msgtype"])
            self.assertEqual({"isAtAll": False}, dingtalk["at"])
            self.assertIs(dingtalk["at"]["isAtAll"], False)
            self.assertIn("title", dingtalk["markdown"])
            self.assertIn("text", dingtalk["markdown"])
            if lang == "zh":
                self.assertIn("严重", dingtalk["markdown"]["title"])
                self.assertIn("严重", dingtalk["markdown"]["text"])
            else:
                self.assertIn("Critical", dingtalk["markdown"]["title"])
                self.assertIn("Critical", dingtalk["markdown"]["text"])
                self.assertTrue(dt_raw.isascii())
                dt_raw.encode("cp1252")

        # Warning color and native recent-alert dict compatibility
        native = {
            "source": "codex",
            "label": "Codex CLI",
            "cost": 6.75,
            "baseline": 1.5,
            "reason": "p99",
            "severity": "warning",
            "message": "",
            "at": "2026-12-27T04:00:00Z",
        }
        discord_warn = alerts.format_webhook_payload(native, target="discord", lang="en")
        json.dumps(discord_warn, allow_nan=False)
        self.assertEqual(0xF29900, discord_warn["embeds"][0]["color"])
        self.assertIn("Warning", discord_warn["embeds"][0]["title"])
        self.assertIn("$6.75", discord_warn["embeds"][0]["description"])

        # AlertEvent 4-tuple compatibility hashes raw session ID
        ev = alerts.AlertEvent(("claude", "raw-secret-session-xyz"), 12.0, 2.0, "p99", severity="critical")
        ev_payload = alerts.format_webhook_payload(ev, target="generic", lang="zh")
        dumped = json.dumps(ev_payload, allow_nan=False)
        self.assertNotIn("raw-secret-session-xyz", dumped)
        self.assertEqual(24, len(ev_payload["session_key"]))
        self.assertIn("费用告警", ev_payload["message"])

        # Invalid targets raise ValueError without leaking raw control chars
        with self.assertRaises(ValueError):
            alerts.format_webhook_payload(event, target="telegram")
        with self.assertRaises(ValueError):
            alerts.format_webhook_payload(event, target=None)
        with self.assertRaises(ValueError) as ctx:
            alerts.format_webhook_payload(event, target="\x1b[31mbadtarget\x1b[0m")
        self.assertNotIn("\x1b", str(ctx.exception))

    def test_format_webhook_payload_privacy_sanitization_and_mrkdwn(self):
        from tokens_cli import alerts

        hostile = {
            "rule": "/Users/alice/evil",
            "severity": "bogus",
            "session_key": "raw-session-id-canary",
            "session_id": "raw-session-id-canary",
            "path": "/Users/alice/secret/file.jsonl",
            "cwd": "/home/bob/project",
            "prompt": "my private prompt canary",
            "username": "alice_user",
            "home": "/Users/alice",
            "api_key": "sk-supersecret1234567890",
            "source": "claude",
            "model": "/Users/alice/model.bin",
            "timestamp": "/Users/alice/not-a-ts",
            "message": (
                "\x1b[31mAlert\x1b[0m "
                "\x1b]8;;https://osc-evil.example\x07click\x1b]8;;\x07 "
                "\x1bP;DCS_CANARY\x1b\\ "
                "\x1b_APC_CANARY\x1b\\ "
                "\u202e\u2066\u200b\ufeff "
                "/Users/alice/data.json "
                r"C:\Users\bob\notes.txt "
                "file:///Users/carol/db.sqlite "
                r"\\fileserver\share\dave\secret.log "
                "Authorization: Bearer tok_secret_999 "
                "token=mysecretvalue123 "
                "https://hooks.slack.com/services/T11/B22/SECRETKEY "
                "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=WECOM_SECRET_999 "
                "https://oapi.dingtalk.com/robot/send?access_token=DING_TOK_999&timestamp=1700000000000&sign=DING_SIGN_999%3D "
                "raw-session-id-canary "
                "<!channel> <https://spoof.example|spoof>"
            ),
        }
        for target in ("generic", "slack", "discord", "feishu", "wecom", "dingtalk"):
            for lang in ("en", "zh"):
                payload = alerts.format_webhook_payload(hostile, target=target, lang=lang)
                dumped = json.dumps(payload, allow_nan=False)
                for canary in (
                    "alice",
                    "bob",
                    "carol",
                    "dave",
                    "fileserver",
                    "private prompt canary",
                    "raw-session-id-canary",
                    "sk-supersecret1234567890",
                    "tok_secret_999",
                    "mysecretvalue123",
                    "SECRETKEY",
                    "WECOM_SECRET_999",
                    "DING_TOK_999",
                    "DING_SIGN_999",
                    "DCS_CANARY",
                    "APC_CANARY",
                    "osc-evil.example",
                    "[redacted]]",
                    "\x1b",
                    "\x9b",
                    "\x9d",
                    "\x07",
                    "\u202e",
                    "\u2066",
                    "\u200b",
                    "\ufeff",
                ):
                    self.assertNotIn(canary, dumped, f"canary leaked ({target}/{lang}): {canary}")
                for forbidden_key in ('"path"', '"cwd"', '"prompt"', '"session_id"', '"username"', '"home"', '"api_key"'):
                    self.assertNotIn(forbidden_key, dumped)
                if target == "slack":
                    self.assertIn("&lt;!channel&gt;", dumped)
                    self.assertNotIn("<!channel>", dumped)
                    self.assertIn("&lt;https://spoof.example|spoof&gt;", dumped)
                    self.assertNotIn("<https://spoof.example|spoof>", dumped)

    def test_format_webhook_payload_numeric_robustness(self):
        import math
        from decimal import Decimal
        from tokens_cli import alerts

        malformed_inputs = [
            None,
            [],
            123,
            "oops",
            {},
            {
                "cost_usd": float("nan"),
                "threshold_usd": float("inf"),
                "baseline_usd": float("-inf"),
            },
            {
                "cost_usd": -0.0,
                "threshold_usd": -0.0,
                "baseline_usd": -10.0,
            },
            {
                "cost_usd": True,
                "threshold_usd": False,
                "baseline_usd": Decimal("NaN"),
            },
            {
                "cost_usd": Decimal("1e50"),
                "threshold_usd": "not-a-number",
                "baseline_usd": "12_34",
            },
        ]
        for raw in malformed_inputs:
            for target in ("generic", "slack", "discord", "feishu", "wecom", "dingtalk"):
                with self.subTest(raw=raw, target=target):
                    payload = alerts.format_webhook_payload(raw, target=target, lang="en")
                    json.dumps(payload, allow_nan=False)
                    if target == "generic":
                        self.assertEqual(0.0, payload["cost_usd"])
                        self.assertEqual(1.0, math.copysign(1.0, payload["cost_usd"]))
                        if payload["threshold_usd"] is not None:
                            self.assertEqual(1.0, math.copysign(1.0, payload["threshold_usd"]))
                        self.assertIsNone(payload["baseline_usd"])

    def test_r158_space_path_tails_trailing_ip_dot_and_leading_zero_port(self):
        from tokens_cli import alerts

        # P2-2: space-containing path tails must be fully scrubbed.
        hostile_msg = (
            "check /Users/John Doe/my file.txt and //server/share/my file.txt "
            "and \\\\server\\share\\my file.txt and ~/my documents/secret.txt "
            "and \\Users\\John Doe\\secret.txt"
        )
        payload = alerts.format_webhook_payload(
            {"rule": "session_usd", "severity": "warning", "cost_usd": 5.0, "message": hostile_msg},
            target="generic",
            lang="en",
        )
        dumped = json.dumps(payload, allow_nan=False)
        for canary in ("John", "Doe", "file.txt", "secret.txt", "documents", "server", "share"):
            self.assertNotIn(canary, dumped, dumped)

        # P3-3: IP literal with trailing dot and leading-zero port must be rejected.
        for bad_url in (
            "https://8.8.8.8./hook",
            "https://hooks.slack.com:0443/services/T00/B00/XXX",
            "https://[2606:4700:4700::1111]:0443/hook",
        ):
            ok, reason = alerts.validate_webhook_url(bad_url)
            self.assertFalse(ok, f"should reject {bad_url!r}, got ok")
            self.assertNotIn(bad_url, reason)

    def _assert_alerts_table_4cols(self, md):
        self.assertTrue(md.endswith("\n"))
        table_rows = [
            line for line in md.splitlines()
            if line.startswith("|") and line.endswith("|")
        ]
        self.assertGreaterEqual(len(table_rows), 3)
        for row in table_rows:
            self.assertEqual(5, _count_unescaped_pipes(row), f"broken 4-col Markdown row: {row!r}")
        return table_rows

    def test_render_alerts_markdown_simulate_and_history_bilingual(self):
        from datetime import datetime, timedelta, timezone
        from decimal import Decimal
        from unittest import mock
        from tokens_cli import alerts

        now = datetime(2026, 12, 29, 12, 0, tzinfo=timezone.utc)
        rates = {
            "claude-sonnet-4": [Decimal("1"), Decimal("0"), Decimal("0"), Decimal("0"), Decimal("0")],
        }

        def _rec(source, session, ts, usd):
            tokens = int(Decimal(str(usd)) * Decimal(1_000_000))
            return {
                "source": source,
                "session": session,
                "model": "claude-sonnet-4",
                "ts": ts.isoformat(),
                "input": tokens,
                "output": 0,
                "cache_read": 0,
                "cache_write": 0,
                "thoughts": 0,
                "total": tokens,
                "billing": {"v": 1, "parts": [tokens, 0, 0, 0, 0], "uncertain": False},
            }

        with tempfile.TemporaryDirectory(prefix="tokens-alerts-md-") as tmp:
            state_path = Path(tmp) / "alerts-v1.json"

            # 1) All-clear simulate_alerts() -> CLEAR / 正常, no empty table
            clear_diag = alerts.simulate_alerts([], now, state_path=state_path, rates=rates, ignore_enabled=True)
            clear_en = alerts.render_alerts_markdown(clear_diag, lang="en")
            clear_en.encode("cp1252")
            self.assertIn("`CLEAR`", clear_en)
            self.assertIn("Events: **0**", clear_en)
            self.assertNotIn("| Severity |", clear_en)
            self.assertNotIn("\u2013", clear_en)
            self.assertNotIn("\u2192", clear_en)

            clear_zh = alerts.render_alerts_markdown(clear_diag, lang="zh")
            self.assertIn("`正常`", clear_zh)
            self.assertIn("告警数：**0**", clear_zh)
            self.assertNotIn("| 级别 |", clear_zh)

            # 2) Triggered warning + critical + cooldown suppression via real simulate_alerts()
            records = [
                # baseline peak: $2.00
                _rec("claude", "base-sess", now - timedelta(days=2), "2.00"),
                # critical spike: $25.00 (>= 2 * 10.00 absolute threshold)
                _rec("claude", "raw-crit-session-secret", now - timedelta(minutes=10), "25.00"),
                # warning spike: $12.00 (> 10.00, < 20.00)
                _rec("codex", "raw-warn-session-secret", now - timedelta(minutes=5), "12.00"),
                # cooled-down session: $15.00
                _rec("gemini", "raw-cool-session-secret", now - timedelta(minutes=2), "15.00"),
            ]
            cool_key = alerts._session_key("gemini", "raw-cool-session-secret")
            alerts.save_state(
                {"v": 1, "notified": {cool_key: now.timestamp() - 60}, "recent": []},
                state_path,
            )
            with mock.patch.dict(os.environ, {"TOKENS_ALERTS": "1", "TOKENS_ALERT_SESSION_USD": "10"}):
                sim = alerts.simulate_alerts(records, now, state_path=state_path, rates=rates)
            sim_en = alerts.render_alerts_markdown(sim, lang="en")
            sim_en.encode("cp1252")
            self._assert_alerts_table_4cols(sim_en)
            self.assertIn("`CRITICAL`", sim_en)
            self.assertIn("Events: **2**", sim_en)
            self.assertIn("critical: 1", sim_en)
            self.assertIn("warn: 1", sim_en)
            self.assertIn("cooldown suppressed: 1", sim_en)
            self.assertIn("$25.00", sim_en)
            self.assertIn("$12.00", sim_en)
            for raw_sess in ("raw-crit-session-secret", "raw-warn-session-secret", "raw-cool-session-secret"):
                self.assertNotIn(raw_sess, sim_en)

            sim_zh = alerts.render_alerts_markdown(sim, lang="zh")
            self._assert_alerts_table_4cols(sim_zh)
            self.assertIn("`严重`", sim_zh)
            self.assertIn("冷却抑制：1", sim_zh)
            self.assertIn("| 级别 | 来源 | 估算花费 | 原因 |", sim_zh)
            for raw_sess in ("raw-crit-session-secret", "raw-warn-session-secret", "raw-cool-session-secret"):
                self.assertNotIn(raw_sess, sim_zh)

            # 3) Real summarize_alert_history() integration (empty + populated)
            empty_hist = alerts.summarize_alert_history(state_path, now=now, window_hours=24)
            empty_hist_en = alerts.render_alerts_markdown(empty_hist, lang="en")
            empty_hist_en.encode("cp1252")
            self.assertIn("`CLEAR`", empty_hist_en)
            self.assertIn("in window (24h): 0", empty_hist_en)

            alerts.save_state(
                {
                    "v": 1,
                    "notified": {},
                    "recent": [
                        {
                            "source": "claude",
                            "label": "Claude Code",
                            "cost": 25.0,
                            "baseline": 2.0,
                            "reason": "absolute",
                            "severity": "critical",
                            "message": "spike",
                            "at": now.isoformat(),
                            "at_ts": now.timestamp() - 60,
                        },
                        {
                            "source": "codex",
                            "label": "Codex CLI",
                            "cost": 7.5,
                            "baseline": 1.0,
                            "reason": "p99",
                            "severity": "warning",
                            "message": "spike",
                            "at": (now - timedelta(hours=30)).isoformat(),
                            "at_ts": now.timestamp() - 30 * 3600,
                        },
                    ],
                },
                state_path,
            )
            hist = alerts.summarize_alert_history(state_path, now=now, window_hours=24)
            hist_en = alerts.render_alerts_markdown(hist, lang="en")
            hist_en.encode("cp1252")
            self.assertIn("`CRITICAL`", hist_en)
            self.assertIn("Events: **2**", hist_en)
            self.assertIn("in window (24h): 1", hist_en)
            self.assertIn("max spend: $25.00", hist_en)
            self.assertNotIn("All clear", hist_en)
            self.assertNotIn("| Severity |", hist_en)

            hist_zh = alerts.render_alerts_markdown(hist, lang="zh")
            self.assertIn("`严重`", hist_zh)
            self.assertIn("窗口内（24h）：1", hist_zh)
            self.assertIn("最高花费：$25.00", hist_zh)

        # 4) Explicit list / alerts / events / recent containers, high/info badges, max_rows truncation
        items = [
            {"severity": "high", "source": "claude", "cost": 14.0, "reason": "p99", "baseline": 2.0},
            {"severity": "warn", "source": "codex", "cost": 6.0, "reason": "absolute", "threshold_usd": 5.0},
            {"severity": "info", "source": "gemini", "cost": 2.5, "message": "heads up"},
        ]
        for container in (items, {"alerts": items}, {"events": items}, {"recent": items}):
            md = alerts.render_alerts_markdown(container, lang="en", max_rows=2)
            md.encode("cp1252")
            rows = self._assert_alerts_table_4cols(md)
            self.assertEqual(4, len(rows))  # header + separator + 2 data rows
            self.assertIn("`ALERT`", md)
            self.assertIn("high: 1", md)
            self.assertIn("warn: 1", md)
            self.assertIn("info: 1", md)
            self.assertIn("... and 1 more", md)

        md_zh_trunc = alerts.render_alerts_markdown({"alerts": items}, lang="zh", max_rows=1)
        self._assert_alerts_table_4cols(md_zh_trunc)
        self.assertIn("`告警`", md_zh_trunc)
        self.assertIn("... 另有 2 条", md_zh_trunc)

        # Invalid max_rows fall back safely without dropping rows or crashing
        for bad_max in (0, -5, True, False, float("nan"), float("inf"), float("-inf"), "2", None):
            with self.subTest(bad_max=bad_max):
                md_ok = alerts.render_alerts_markdown(items, lang="en", max_rows=bad_max)
                md_ok.encode("cp1252")
                self.assertEqual(5, len(self._assert_alerts_table_4cols(md_ok)))
                self.assertNotIn("more", md_ok)

    def test_render_alerts_markdown_redteam_privacy_ansi_paths_injection_and_redos(self):
        import copy
        import time
        from tokens_cli import alerts

        hostile_event = {
            "severity": "critical",
            "source": "claude",
            "raw_session": "raw-session-canary-777",
            "session_id": "sid-canary-888",
            "session": "sess-canary-999",
            "cost": 42.5,
            "message": (
                "\x1b(B\x1b[31mred\x1b[0m \x9b1mbold\x9b0m "
                "\x1b]0;unterm_osc \x9d0;c1_osc\x9c \x1bP;dcs_leak\x1b\\ "
                "\x90c1_dcs\x9c \x98c1_sos\x9c \x9ec1_pm\x9c \x9fc1_apc\x9c "
                "\u202e\u2066\u200b\ufeff "
                "line1\nline2\tline3\u2028line4\x85line5 "
                "sk-secret Bearer tok ghp_1234567890 token=tokval99 api_key=keyval88 password=pwval77 "
                "https://hooks.slack.com/services/T11/B22/SLACKSEC "
                "raw-session-canary-777 sid-canary-888 sess-canary-999 "
                "file:/Users/alice/one.db file:///Users/bob/My Folder/two.db "
                r"\\srv\share\My Team\win_unc.txt //srv2/share2/My Docs/fwd_unc.pdf "
                r"C:\Program Files\My App.v2\sub dir\win_file.txt "
                "/Users/John Doe/My Project Folder/posix file.txt "
                "~/My Documents/tilde_a.key ~carol/Work Files/tilde_b.csv "
                "keep https://example.com/a/b openai/gpt-5 2026/12/29 "
                "tbl\\|inject\n| forged | row | `tick`"
            ),
        }
        snapshot = copy.deepcopy(hostile_event)
        for lang in ("en", "zh"):
            md = alerts.render_alerts_markdown([hostile_event], lang=lang)
            self._assert_alerts_table_4cols(md)
            if lang == "en":
                md.encode("cp1252")
                self.assertNotIn("\u2013", md)
                self.assertNotIn("\u2192", md)
            for canary in (
                "sk-secret",
                "Bearer tok",
                "ghp_1234567890",
                "tokval99",
                "keyval88",
                "pwval77",
                "SLACKSEC",
                "raw-session-canary-777",
                "sid-canary-888",
                "sess-canary-999",
                "alice",
                "bob",
                "carol",
                "John",
                "Doe",
                "one.db",
                "two.db",
                "win_unc.txt",
                "fwd_unc.pdf",
                "win_file.txt",
                "posix file.txt",
                "tilde_a.key",
                "tilde_b.csv",
                "unterm_osc",
                "c1_osc",
                "dcs_leak",
                "c1_dcs",
                "c1_sos",
                "c1_pm",
                "c1_apc",
                "\x1b",
                "\x9b",
                "\x9d",
                "\x90",
                "\x98",
                "\x9e",
                "\x9f",
                "\x85",
                "\u202e",
                "\u2066",
                "\u200b",
                "\ufeff",
                "\u2028",
                "| forged |",
            ):
                self.assertNotIn(canary, md, f"canary leaked ({lang}): {canary!r}")
            # Words separated by line breaks must not glue together
            self.assertNotIn("line1line2", md)
            self.assertNotIn("line2line3", md)
            # Safe public URL, vendor/model, and date are preserved when not truncated
        # Verify benign URL / vendor/model / date preserved in a focused row
        benign_md = alerts.render_alerts_markdown(
            [{"severity": "info", "source": "codex", "cost": 1.25, "message": "see https://example.com/a/b openai/gpt-5 2026/12/29"}],
            lang="en",
        )
        benign_md.encode("cp1252")
        self._assert_alerts_table_4cols(benign_md)
        self.assertIn("https://example.com/a/b", benign_md)
        self.assertIn("openai/gpt-5", benign_md)
        self.assertIn("2026/12/29", benign_md)

        # Backslash/pipe/backtick escaping preserves strict 4-column structure
        inj_md = alerts.render_alerts_markdown(
            [{"severity": "warn", "source": "claude", "cost": 3.0, "message": "a\\|b|c `cmd`"}],
            lang="en",
        )
        self._assert_alerts_table_4cols(inj_md)
        self.assertIn(r"a\\\|b\|c \`cmd\`", inj_md)

        # Input must not be mutated
        self.assertEqual(snapshot, hostile_event)

        # Malformed / extreme numeric inputs never crash or emit $-0.00
        malformed_reports = [
            None,
            [],
            123,
            "oops",
            float("nan"),
            float("inf"),
            True,
            {
                "total": "99",
                "by_severity": {"critical": True, "high": -5, "warn": float("nan"), "info": "3"},
                "suppressed_cooldown": float("inf"),
                "threshold_usd": -0.0,
                "max_cost": 10**400,
                "window_hours": -1,
            },
            [
                None,
                123,
                "bad",
                {
                    "severity": 42,
                    "source": "/Users/alice/secret",
                    "cost": -0.0,
                    "baseline": 10**400,
                    "threshold_usd": float("nan"),
                    "message": "check",
                },
                {
                    "severity": "warn",
                    "cost": 10**400,
                    "message": "overflow",
                },
            ],
        ]
        for payload in malformed_reports:
            for lang in ("en", "zh", None):
                with self.subTest(payload=payload, lang=lang):
                    out = alerts.render_alerts_markdown(payload, lang=lang)
                    self.assertTrue(out.endswith("\n"))
                    self.assertNotIn("$-0.00", out)
                    self.assertNotIn("alice", out)
                    if lang != "zh":
                        out.encode("cp1252")

        # 20KB & 50KB ReDoS wall-clock budgets (< 0.5s against shared CI VM jitter)
        redos_payloads = [
            "~" * 50000,
            "/Users/a " + "word/seg " * 2500 + "end.txt",
            "/Users/a " + "word/seg " * 6000 + "end.txt",
            "/Users/a " + "word " * 10000,
            "C:\\" + "a b\\c " * 8000,
            "\x1b]0;" + "x" * 50000,
            "\x1bP" + "x" * 50000,
            "\x1b[" + "0;" * 25000,
            'token="' + r"\a" * 20000,
        ]
        for bomb in redos_payloads:
            t0 = time.perf_counter()
            alerts.render_alerts_markdown([{"severity": "warn", "cost": 1.0, "message": bomb}], lang="en")
            self.assertLess(time.perf_counter() - t0, 0.5)
        t0 = time.perf_counter()
        alerts._scrub_webhook_text("~" * 50000)
        self.assertLess(time.perf_counter() - t0, 0.5)

    def test_preview_webhook_dispatch_offline_targets_and_ssrf(self):
        import copy
        import math
        import socket
        from unittest import mock
        from tokens_cli import alerts

        event = alerts.AlertEvent(
            ("claude", "raw-dispatch-session-secret"),
            18.5,
            2.0,
            "p99",
            severity="critical",
        )
        event_dict = {
            "source": "codex",
            "severity": "warning",
            "rule": "absolute",
            "cost_usd": 9.25,
            "threshold_usd": 5.0,
            "message": "High spend",
            "raw_session": "raw-dict-session-secret",
        }
        snapshot = copy.deepcopy(event_dict)

        valid_targets = [
            ("generic", "https://alerts.example.org:8443/v1/hook/SECRET_PATH_TOKEN?token=QUERY_SECRET_TOKEN", "alerts.example.org"),
            ("slack", "https://hooks.slack.com/services/T000/B000/SLACK_PATH_SECRET?sig=SLACK_QUERY_SECRET", "hooks.slack.com"),
            ("discord", "https://discord.com/api/webhooks/123456/DISCORD_PATH_SECRET?thread_id=DISCORD_QUERY_SECRET", "discord.com"),
            ("feishu", "https://open.feishu.cn/open-apis/bot/v2/hook/FEISHU_PATH_SECRET", "open.feishu.cn"),
            ("wecom", "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=WECOM_QUERY_SECRET", "qyapi.weixin.qq.com"),
            ("dingtalk", "https://oapi.dingtalk.com/robot/send?access_token=DING_QUERY_SECRET&timestamp=1700000000000&sign=DING_SIGN_SECRET%3D", "oapi.dingtalk.com"),
        ]
        with mock.patch.object(socket, "getaddrinfo", side_effect=AssertionError("DNS forbidden")), \
             mock.patch.object(socket, "socket", side_effect=AssertionError("network forbidden")):
            for target, url, expected_host in valid_targets:
                for lang in ("en", "zh"):
                    with self.subTest(target=target, lang=lang):
                        preview = alerts.preview_webhook_dispatch(event, url, target=target, lang=lang)
                        dumped = json.dumps(preview, ensure_ascii=False, allow_nan=False)
                        self.assertEqual("tokens.alert_webhook_preview.v1", preview["schema"])
                        self.assertTrue(preview["ready"])
                        self.assertEqual(target, preview["target"])
                        self.assertEqual(lang, preview["lang"])
                        self.assertTrue(preview["url_valid"])
                        self.assertEqual("ok", preview["url_reason"])
                        self.assertEqual(expected_host, preview["target_host"])
                        self.assertIsNone(preview["error"])
                        expected_bytes = len(
                            json.dumps(preview["payload"], ensure_ascii=False, allow_nan=False).encode("utf-8")
                        )
                        self.assertEqual(expected_bytes, preview["payload_bytes"])
                        for secret in (
                            "SECRET_PATH_TOKEN",
                            "QUERY_SECRET_TOKEN",
                            "SLACK_PATH_SECRET",
                            "SLACK_QUERY_SECRET",
                            "DISCORD_PATH_SECRET",
                            "DISCORD_QUERY_SECRET",
                            "FEISHU_PATH_SECRET",
                            "WECOM_QUERY_SECRET",
                            "DING_QUERY_SECRET",
                            "DING_SIGN_SECRET",
                            "raw-dispatch-session-secret",
                        ):
                            self.assertNotIn(secret, dumped)

            # SSRF / private / loopback / metadata / HTTP / embedded-credentials URLs
            blocked_urls = [
                "http://hooks.example.com/hook",
                "https://127.0.0.1/hook",
                "https://10.0.0.5/hook",
                "https://192.168.1.1/hook",
                "https://169.254.169.254/latest/meta-data/",
                "https://[::1]/hook",
                "https://localhost/hook",
                "https://user:supersecretpw@hooks.example.com/hook",
            ]
            for url in blocked_urls:
                with self.subTest(blocked_url=url):
                    preview = alerts.preview_webhook_dispatch(event_dict, url, target="generic", lang="en")
                    dumped = json.dumps(preview, allow_nan=False)
                    self.assertFalse(preview["ready"])
                    self.assertFalse(preview["url_valid"])
                    self.assertIsNone(preview["target_host"])
                    self.assertNotIn("supersecretpw", dumped)
                    self.assertNotIn("169.254.169.254", dumped)
                    self.assertNotIn("192.168.1.1", dumped)
                    self.assertNotIn("raw-dict-session-secret", dumped)

            # Invalid target degrades cleanly without raising or leaking ANSI
            for bad_target in ("telegram", None, 123, "\x1b[31mbad\x1b[0m"):
                with self.subTest(bad_target=bad_target):
                    preview = alerts.preview_webhook_dispatch(
                        event_dict,
                        "https://alerts.example.org/hook",
                        target=bad_target,
                        lang="en",
                    )
                    dumped = json.dumps(preview, allow_nan=False)
                    self.assertFalse(preview["ready"])
                    self.assertIsNone(preview["payload"])
                    self.assertEqual(0, preview["payload_bytes"])
                    self.assertEqual("unsupported_target", preview["error"])
                    self.assertNotIn("\x1b", dumped)

            # Numeric edge cases: NaN, Inf, -0.0, bool, 10**400 -> strict JSON, no -0.0
            weird = {
                "cost_usd": -0.0,
                "threshold_usd": float("nan"),
                "baseline_usd": float("inf"),
                "severity": True,
                "message": "ok",
            }
            preview_weird = alerts.preview_webhook_dispatch(
                weird,
                "https://alerts.example.org/hook",
                target="generic",
                lang="en",
            )
            json.dumps(preview_weird, allow_nan=False)
            self.assertEqual(0.0, preview_weird["payload"]["cost_usd"])
            self.assertEqual(1.0, math.copysign(1.0, preview_weird["payload"]["cost_usd"]))

        self.assertEqual(snapshot, event_dict)

    def test_r165_parenthesized_path_segments_redacted_cleanly(self):
        from tokens_cli import alerts

        events = [
            {
                "severity": "high",
                "source": "codex",
                "cost_usd": 12.0,
                "message": (
                    r"hit C:\Program Files (x86)\My.App v2\sub dir\my file.json "
                    "and /Users/alice smith/My (Work)/app/secret.json "
                    "and (see /Users/bob/private.log)"
                ),
            }
        ]
        md = alerts.render_alerts_markdown(events, lang="en")
        md.encode("cp1252")
        for leaked in ("Program", "x86", "My.App", "my file.json", "alice", "Work", "secret.json", "bob", "private.log"):
            self.assertNotIn(leaked, md, md)
        self.assertIn("(see [redacted])", md, md)

    def test_wecom_and_dingtalk_severities_structure_byte_caps_and_ascii_en(self):
        from tokens_cli import alerts

        sev_cases = [
            ("info", "Info", "提示", "info"),
            ("warn", "Warning", "警告", "warning"),
            ("warning", "Warning", "警告", "warning"),
            ("critical", "Critical", "严重", "warning"),
        ]
        for sev_in, en_label, zh_label, wecom_color in sev_cases:
            event = {
                "rule": "session_usd",
                "severity": sev_in,
                "session_key": "0123456789abcdef01234567",
                "cost_usd": 18.75,
                "threshold_usd": 10.0,
                "baseline_usd": 2.5,
                "tool": "claude",
                "model": "claude-sonnet-4",
                "message": "Spend spike — check quota → ok",
                "timestamp": "2026-12-27T05:00:00+00:00",
            }
            for lang, expected_label in (("en", en_label), ("zh", zh_label)):
                with self.subTest(sev=sev_in, lang=lang):
                    wc = alerts.format_webhook_payload(event, target="wecom", lang=lang)
                    wc_raw = json.dumps(wc, ensure_ascii=False, allow_nan=False)
                    self.assertEqual(set(wc.keys()), {"msgtype", "markdown"})
                    self.assertEqual("markdown", wc["msgtype"])
                    self.assertEqual(set(wc["markdown"].keys()), {"content"})
                    content = wc["markdown"]["content"]
                    self.assertIn(f'<font color="{wecom_color}">{expected_label}</font>', content)
                    self.assertEqual(1, content.count("<font "))
                    self.assertIn("Claude Code", content)
                    self.assertIn("$18.75", content)
                    self.assertIn("$10.00", content)
                    self.assertIn("$2.50", content)
                    self.assertIn("claude-sonnet-4", content)
                    self.assertIn("0123456789abcdef01234567", content)
                    self.assertIn("2026-12-27T05:00:00+00:00", content)
                    self.assertNotIn("mentioned_list", wc_raw)
                    self.assertNotIn("mentioned_mobile_list", wc_raw)
                    self.assertLess(len(content.encode("utf-8")), 4096)

                    dt = alerts.format_webhook_payload(event, target="dingtalk", lang=lang)
                    dt_raw = json.dumps(dt, ensure_ascii=False, allow_nan=False)
                    self.assertEqual(set(dt.keys()), {"msgtype", "markdown", "at"})
                    self.assertEqual("markdown", dt["msgtype"])
                    self.assertEqual({"isAtAll": False}, dt["at"])
                    self.assertIs(dt["at"]["isAtAll"], False)
                    self.assertEqual(set(dt["markdown"].keys()), {"title", "text"})
                    self.assertNotIn("\n", dt["markdown"]["title"])
                    self.assertNotIn("\r", dt["markdown"]["title"])
                    self.assertIn(expected_label, dt["markdown"]["title"])
                    self.assertIn(expected_label, dt["markdown"]["text"])
                    self.assertIn("Claude Code", dt["markdown"]["text"])
                    self.assertIn("$18.75", dt["markdown"]["text"])
                    self.assertIn("claude-sonnet-4", dt["markdown"]["text"])
                    self.assertIn("0123456789abcdef01234567", dt["markdown"]["text"])

                    if lang == "en":
                        self.assertTrue(wc_raw.isascii(), wc_raw)
                        wc_raw.encode("cp1252")
                        self.assertTrue(dt_raw.isascii(), dt_raw)
                        dt_raw.encode("cp1252")

        # Non-ASCII/CJK message in EN mode still stays strictly pure ASCII / cp1252,
        # and oversized CJK + entity-expanding input stays safely under WeCom's 4096-byte cap.
        heavy = {
            "rule": "p99",
            "severity": "critical",
            "source": "codex",
            "cost_usd": 99.0,
            "message": ("中文超长告警<tag>*bold*" * 100),
        }
        for target in ("wecom", "dingtalk"):
            en_payload = alerts.format_webhook_payload(heavy, target=target, lang="en")
            en_raw = json.dumps(en_payload, ensure_ascii=False, allow_nan=False)
            self.assertTrue(en_raw.isascii(), en_raw)
            en_raw.encode("cp1252")
            zh_payload = alerts.format_webhook_payload(heavy, target=target, lang="zh")
            json.dumps(zh_payload, ensure_ascii=False, allow_nan=False)
            if target == "wecom":
                self.assertLess(len(zh_payload["markdown"]["content"].encode("utf-8")), 4096)

        # P2-3: AlertEvent and dict inputs normalize info/warn/warning/critical symmetrically.
        self.assertEqual(alerts.SEVERITY_INFO, alerts.AlertEvent(("claude", "s1"), 2.0, 1.0, "p99", severity="info").severity)
        self.assertEqual(alerts.SEVERITY_WARNING, alerts.AlertEvent(("claude", "s1"), 2.0, 1.0, "p99", severity="warn").severity)
        self.assertEqual(alerts.SEVERITY_WARNING, alerts.AlertEvent(("claude", "s1"), 2.0, 1.0, "p99", severity="bogus").severity)
        info_ev = alerts.AlertEvent(("claude", "raw-info-session"), 2.5, 1.0, "p99", severity=alerts.SEVERITY_INFO)
        info_dict = {
            "source": "claude",
            "session_key": alerts._session_key("claude", "raw-info-session"),
            "cost_usd": 2.5,
            "baseline_usd": 1.0,
            "reason": "p99",
            "severity": "info",
        }
        for target in ("generic", "slack", "discord", "feishu", "wecom", "dingtalk"):
            for lang in ("en", "zh"):
                with self.subTest(symmetry_target=target, lang=lang):
                    from_ev = alerts.format_webhook_payload(info_ev, target=target, lang=lang)
                    from_dict = alerts.format_webhook_payload(info_dict, target=target, lang=lang)
                    self.assertEqual(from_ev, from_dict)
                    self.assertNotIn("raw-info-session", json.dumps(from_ev, ensure_ascii=False, allow_nan=False))
                    if target == "generic":
                        self.assertEqual("info", from_ev["severity"])
                    elif target == "wecom":
                        self.assertIn('<font color="info">', from_ev["markdown"]["content"])
                    elif target == "feishu":
                        self.assertEqual("blue", from_ev["card"]["header"]["template"])
                    elif target == "discord":
                        self.assertEqual(0x1A73E8, from_ev["embeds"][0]["color"])

    def test_wecom_and_dingtalk_injection_redaction_and_redos(self):
        import time
        from tokens_cli import alerts

        secret_urls = [
            ("https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=WC_BASE_SECRET", ("WC_BASE_SECRET",)),
            ("https://qyapi.weixin.qq.com:443/cgi-bin/webhook/send?key=WC_PORT_SECRET", ("WC_PORT_SECRET",)),
            ("https://user:WC_PASS@qyapi.weixin.qq.com/cgi-bin/webhook/send?key=WC_UINFO_SECRET", ("WC_PASS", "WC_UINFO_SECRET")),
            ("https://qyapi.weixin.qq.com./cgi-bin/webhook/send?key=WC_DOT_SECRET", ("WC_DOT_SECRET",)),
            ("https://user:WC_PASS2@qyapi.weixin.qq.com.:443/cgi-bin/webhook/send/extra?KEY=WC_UPPER_SECRET&x=1", ("WC_PASS2", "WC_UPPER_SECRET")),
            ("https://oapi.dingtalk.com/robot/send?access_token=DT_BASE_TOK&timestamp=1700000000000&sign=DT_BASE_SIGN%3D", ("DT_BASE_TOK", "DT_BASE_SIGN")),
            ("https://oapi.dingtalk.com:443/robot/send?access_token=DT_PORT_TOK&sign=DT_PORT_SIGN", ("DT_PORT_TOK", "DT_PORT_SIGN")),
            ("https://user:DT_PASS@oapi.dingtalk.com/robot/send?access_token=DT_UINFO_TOK&sign=DT_UINFO_SIGN", ("DT_PASS", "DT_UINFO_TOK", "DT_UINFO_SIGN")),
            ("https://oapi.dingtalk.com./robot/send?access_token=DT_DOT_TOK&sign=DT_DOT_SIGN", ("DT_DOT_TOK", "DT_DOT_SIGN")),
            ("https://user:DT_PASS2@oapi.dingtalk.com.:443/robot/send/v2?ACCESS_TOKEN=DT_UPPER_TOK&SIGN=DT_UPPER_SIGN", ("DT_PASS2", "DT_UPPER_TOK", "DT_UPPER_SIGN")),
            ("https://relay.example.org/webhook/send?KEY=RELAY_KEY_77&ACCESS_TOKEN=RELAY_TOK_77&SIGN=RELAY_SIGN_77", ("RELAY_KEY_77", "RELAY_TOK_77", "RELAY_SIGN_77")),
            ("send?KEY=MIX_KEY_88&ACCESS_TOKEN=MIX_TOK_88&SIGN=MIX_SIGN_88", ("MIX_KEY_88", "MIX_TOK_88", "MIX_SIGN_88")),
            ("https://user:UINFO_PASS_99@evil.example?key=UINFO_KEY_99", ("UINFO_PASS_99", "UINFO_KEY_99")),
            ("https://user:UINFO_PASS_WC@qyapi.weixin.qq.com?key=UINFO_KEY_WC", ("UINFO_PASS_WC", "UINFO_KEY_WC")),
            ("my-api-key=HYPH_API_99 x-auth-token: HYPH_TOK_99 --key=FLAG_KEY_99 --sign=FLAG_SIGN_99", ("HYPH_API_99", "HYPH_TOK_99", "FLAG_KEY_99", "FLAG_SIGN_99")),
        ]
        for raw_text, canaries in secret_urls:
            s_wh = alerts._scrub_webhook_text(raw_text, max_len=2048)
            s_md = alerts._scrub_markdown_text(raw_text, max_len=2048)
            md_doc = alerts.render_alerts_markdown(
                [{"severity": "warn", "source": "claude", "cost_usd": 3.5, "message": raw_text}],
                lang="en",
            )
            md_doc.encode("cp1252")
            for canary in canaries:
                self.assertNotIn(canary, s_wh, f"webhook scrub leaked {canary}: {s_wh}")
                self.assertNotIn(canary, s_md, f"md scrub leaked {canary}: {s_md}")
                self.assertNotIn(canary, md_doc, f"render_alerts_markdown leaked {canary}: {md_doc}")

        # P2-1 idempotency: already-redacted userinfo stays single [redacted]@.
        once_ui = alerts._scrub_webhook_text("https://user:PASS123@evil.example?key=SEC123")
        self.assertEqual("https://[redacted]@evil.example?key=[redacted]", once_ui)
        self.assertEqual(once_ui, alerts._scrub_webhook_text(once_ui))

        # P2-2: legitimate underscore/hyphenated non-secret keys must not be falsely redacted.
        for benign in (
            "session_key=0123456789abcdef01234567",
            "session-key=abc",
            "co-sign=true",
            "token_count=100",
            "monkey=1",
            "design=foo",
        ):
            self.assertEqual(benign, alerts._scrub_webhook_text(benign))
            self.assertEqual(benign, alerts._scrub_markdown_text(benign))
        benign_url = "https://example.org/docs?session-key=abc&co-sign=true"
        self.assertEqual(benign_url, alerts._scrub_markdown_text(benign_url))

        # P3-1: closing bracket ']' around URL/KV values is preserved without swallowing outer ']'.
        bracketed = "[https://evil.example/hook?key=BRACKET_SECRET]"
        scrubbed_md_br = alerts._scrub_markdown_text(bracketed)
        self.assertEqual("[https://evil.example/hook?key=[redacted]]", scrubbed_md_br)
        self.assertEqual(scrubbed_md_br, alerts._scrub_markdown_text(scrubbed_md_br))
        self.assertEqual("[key=[redacted]]", alerts._scrub_webhook_text("[key=BRACKET_SECRET]"))
        self.assertEqual("key=[redacted]", alerts._scrub_webhook_text("key=[redacted]"))

        # Markdown / HTML / mention / ANSI / C1 / CRLF / Unicode Cf adversarial injection
        hostile = {
            "rule": "bad_rule_1",
            "severity": "critical",
            "tool": "<@all> **evil** `cmd`",
            "model": "<img src=x> [m](a) _m_",
            "cost_usd": -0.0,
            "message": (
                "<@all> <@userid> <font color=\"red\">PWN</font> <img src=x onerror=1> "
                "[click](https://evil.example) ![pic](https://evil.example/a.png) "
                "`rm` **bold** _it_ ~~strike~~ # H1 a\\b "
                "\x1b[31mRED\x1b[0m \x9b31mC1 \x1b]8;;https://osc.example\x07OSC\x1b]8;;\x07 "
                "line1\r\nline2\x85line3 \u202e\u2066\u200b\ufeff "
                "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=INJ_WC_KEY "
                "https://oapi.dingtalk.com/robot/send?access_token=INJ_DT_TOK&sign=INJ_DT_SIGN"
            ),
        }
        for target in ("wecom", "dingtalk"):
            for lang in ("en", "zh"):
                with self.subTest(target=target, lang=lang):
                    payload = alerts.format_webhook_payload(hostile, target=target, lang=lang)
                    dumped = json.dumps(payload, ensure_ascii=False, allow_nan=False)
                    body = (
                        payload["markdown"]["content"]
                        if target == "wecom"
                        else payload["markdown"]["text"]
                    )
                    for forbidden in (
                        "<@all>",
                        "<@userid>",
                        '<font color="red"',
                        "<img",
                        "[click](",
                        "![pic](",
                        "osc.example",
                        "INJ_WC_KEY",
                        "INJ_DT_TOK",
                        "INJ_DT_SIGN",
                        "\x1b",
                        "\x9b",
                        "\x85",
                        "\r",
                        "\u202e",
                        "\u2066",
                        "\u200b",
                        "\ufeff",
                        "$-0.00",
                    ):
                        self.assertNotIn(forbidden, body, f"{target}/{lang} leaked {forbidden!r}")
                    self.assertIn("&lt;@all&gt;", body)
                    self.assertIn("&lt;img src=x onerror=1&gt;", body)
                    self.assertIn("\\[click\\](https://evil.example)", body)
                    if target == "wecom":
                        self.assertEqual(1, body.count("<font "))
                        self.assertNotIn("mentioned_list", dumped)
                        self.assertNotIn("mentioned_mobile_list", dumped)
                    else:
                        self.assertEqual({"isAtAll": False}, payload["at"])
                        self.assertNotIn("\n", payload["markdown"]["title"])
                    if lang == "en":
                        self.assertTrue(dumped.isascii(), dumped)
                        dumped.encode("cp1252")

        # 100KB linear-time ReDoS checks (< 0.5s each)
        redos_inputs = (
            "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=" + "x" * 100_000,
            "https://oapi.dingtalk.com/robot/send?access_token=" + "x" * 100_000 + "&sign=" + "y" * 20_000,
            "https://" + "a" * 100_000 + "@qyapi.weixin.qq.com/cgi-bin/webhook/send?key=SECRET",
            "https://" + "a" * 100_000 + "@evil.example",
            "?" + "a" * 100_000,
            "?key" * 25_000,
            "&sign" * 25_000,
            "&access_token" * 8_000,
            "key_" * 25_000,
            "-" * 100_000,
            "session-key=" * 8_000,
        )
        for sample in redos_inputs:
            t0 = time.perf_counter()
            alerts._scrub_webhook_text(sample)
            self.assertLess(time.perf_counter() - t0, 0.5)
            t0 = time.perf_counter()
            alerts._scrub_markdown_text(sample)
            self.assertLess(time.perf_counter() - t0, 0.5)


if __name__ == "__main__":
    unittest.main()
