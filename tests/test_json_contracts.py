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


if __name__ == "__main__":
    unittest.main()
