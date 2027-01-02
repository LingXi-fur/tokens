"""Tests for `tokens completion bash|zsh|fish` (#154)."""
from __future__ import annotations

from tests import _hermetic  # noqa: F401

import io
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tokens_cli import cli, completion_cli

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"

EXPECTED_SUBCOMMANDS = {
    "setup": (
        "status",
        "list",
        "claude-statusline",
        "starship",
        "tmux",
        "mcp-claude",
        "mcp-cursor",
        "mcp-codex",
        "mcp-gemini",
        "mcp-windsurf",
        "mcp-claude-desktop",
        "mcp-opencode",
        "mcp-cline",
        "mcp-roo",
        "mcp-antigravity",
        "swiftbar",
        "raycast",
        "sketchybar",
        "waybar",
    ),
    "pricing": ("update", "status", "search", "clear", "override", "coverage"),
    "budget": ("status", "set", "clear", "check"),
    "service": ("install", "uninstall", "status", "print"),
    "completion": ("bash", "zsh", "fish"),
    "alerts": ("status", "simulate", "preview"),
}

REQUIRED_FLAGS = (
    "--source",
    "--period",
    "--format",
    "--theme",
    "--lang",
    "--json",
    "--demo",
    "--anonymize",
    "--help",
)

HEAVY_MODULES = (
    "tokens_cli.readers",
    "tokens_cli.outcomes",
    "tokens_cli.aggregate",
    "tokens_cli.doctor",
    "tokens_cli.quota",
    "tokens_cli.live_dashboard",
    "tokens_cli.mcp_server",
    "tokens_cli.pricing_catalog",
    "tokens_cli.budget_cli",
    "tokens_cli.setup_cli",
    "tokens_cli.service",
    "tokens_cli.alerts",
    "tokens_cli.alerts_cli",
)


def _subparser_choices(parser, dest: str) -> tuple[str, ...]:
    action = next(item for item in parser._actions if item.dest == dest)
    return tuple(action.choices.keys())


def _run_completion(argv: list[str]) -> tuple[int, str, str]:
    out = io.StringIO()
    err = io.StringIO()
    rc = completion_cli.run_cli(argv, stream=out, err_stream=err)
    return rc, out.getvalue(), err.getvalue()


class CompletionDriftTests(unittest.TestCase):
    def test_completion_in_cli_ranges_and_lazy_modules(self) -> None:
        self.assertIn("completion", cli.RANGES)
        self.assertIn("completion_cli", cli._LAZY_MODULES)

    def test_commands_match_cli_ranges_exactly(self) -> None:
        completion_cmds = [name for name, _ in completion_cli.COMMANDS]
        self.assertEqual(len(completion_cmds), len(set(completion_cmds)))
        self.assertEqual(set(completion_cmds), set(cli.RANGES))

    def test_nested_subcommands_match_real_parsers(self) -> None:
        from tokens_cli import alerts_cli, budget_cli, pricing_catalog, service, setup_cli

        self.assertEqual(
            set(completion_cli.SUBCOMMANDS),
            set(EXPECTED_SUBCOMMANDS),
        )
        for cmd, expected in EXPECTED_SUBCOMMANDS.items():
            actual = tuple(name for name, _ in completion_cli.SUBCOMMANDS[cmd])
            self.assertEqual(actual, expected, f"drift in {cmd} subcommands")

        self.assertEqual(
            {name for name, _ in completion_cli.SUBCOMMANDS["setup"]},
            set(_subparser_choices(setup_cli.build_parser(), "target")),
        )
        self.assertEqual(
            {name for name, _ in completion_cli.SUBCOMMANDS["pricing"]},
            set(_subparser_choices(pricing_catalog.build_parser(), "action")),
        )
        pricing_parser = pricing_catalog.build_parser()
        pricing_action_sp = next(
            item for item in pricing_parser._actions if item.dest == "action"
        )
        override_parser = pricing_action_sp.choices["override"]
        self.assertEqual(
            {name for name, _ in completion_cli.PRICING_OVERRIDE_ACTIONS},
            set(_subparser_choices(override_parser, "override_action")),
        )
        self.assertEqual(
            {name for name, _ in completion_cli.SUBCOMMANDS["budget"]},
            set(_subparser_choices(budget_cli.build_parser(), "action")),
        )
        self.assertEqual(
            {name for name, _ in completion_cli.SUBCOMMANDS["service"]},
            set(_subparser_choices(service.build_parser(), "action")),
        )
        self.assertEqual(
            {name for name, _ in completion_cli.SUBCOMMANDS["completion"]},
            set(completion_cli.SHELLS),
        )
        self.assertEqual(
            {name for name, _ in completion_cli.SUBCOMMANDS["alerts"]},
            set(_subparser_choices(alerts_cli.build_parser(), "action")),
        )
        self.assertEqual(
            completion_cli.DEFAULT_CHOICES["target"],
            alerts_cli.TARGETS,
        )


class CompletionGenerationTests(unittest.TestCase):
    def test_all_shells_cover_every_command_subcommand_and_flag(self) -> None:
        for shell in completion_cli.SHELLS:
            with self.subTest(shell=shell):
                rc, out, err = _run_completion(["completion", shell])
                self.assertEqual(rc, 0)
                self.assertEqual(err, "")
                self.assertTrue(out.endswith("\n"))

                for cmd in cli.RANGES:
                    self.assertIn(cmd, out, f"{shell} missing command {cmd}")
                for cmd, subs in EXPECTED_SUBCOMMANDS.items():
                    for sub in subs:
                        self.assertIn(sub, out, f"{shell} missing {cmd} {sub}")
                for flag in REQUIRED_FLAGS:
                    if shell == "fish":
                        self.assertIn(f"-l {flag.lstrip('-')}", out, f"{shell} missing flag {flag}")
                    else:
                        self.assertIn(flag, out, f"{shell} missing flag {flag}")
                for source in ("claude", "gemini", "codex", "opencode", "antigravity", "cline", "pi", "qwen", "ccr", "auto"):
                    self.assertIn(source, out, f"{shell} missing source {source}")
                for psource in ("official", "litellm", "openrouter", "all"):
                    self.assertIn(psource, out, f"{shell} missing pricing source {psource}")
                for ov_action in ("set", "list", "remove", "clear", "diff"):
                    self.assertIn(ov_action, out, f"{shell} missing pricing override action {ov_action}")
                for flag in (
                    "--route", "--exclude", "--batch-budget", "--safety-margin",
                    "--strategy", "--markdown", "--ccr", "--compare",
                    "--hours", "--threshold", "--webhook", "--target", "--severity",
                    "--unpriced", "--strict",
                ):
                    if shell == "fish":
                        self.assertIn(f"-l {flag.lstrip('-')}", out, f"{shell} missing flag {flag}")
                    else:
                        self.assertIn(flag, out, f"{shell} missing flag {flag}")
                for strat in ("keep-existing", "prefer-incoming"):
                    self.assertIn(strat, out, f"{shell} missing strategy {strat}")
                for target in ("generic", "slack", "discord", "feishu", "wecom", "dingtalk"):
                    self.assertIn(target, out, f"{shell} missing webhook target {target}")

    def test_shell_headers_and_registration(self) -> None:
        bash = completion_cli.generate("bash")
        self.assertIn("complete -F _tokens_completions tokens", bash)

        zsh = completion_cli.generate("zsh")
        self.assertTrue(zsh.startswith("#compdef tokens\n"))
        self.assertIn("_arguments", zsh)
        self.assertIn("_describe", zsh)

        fish = completion_cli.generate("fish")
        self.assertIn("complete -c tokens", fish)
        self.assertIn("__fish_use_subcommand", fish)
        self.assertIn("__fish_seen_subcommand_from", fish)

    def test_generate_rejects_unknown_shell(self) -> None:
        with self.assertRaises(ValueError):
            completion_cli.generate("powershell")

    def test_bash_syntax_and_behavior(self) -> None:
        bash_bin = shutil.which("bash")
        if not bash_bin:
            self.skipTest("bash not installed")

        script = completion_cli.generate("bash")
        env = os.environ.copy()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "tokens.bash"
            path.write_text(script, encoding="utf-8")

            syntax = subprocess.run(
                [bash_bin, "-n", str(path)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                env=env,
                check=False,
            )
            self.assertEqual(syntax.returncode, 0, syntax.stderr)

            def _complete(words: list[str], cword: int) -> list[str]:
                quoted = " ".join(f'"{w}"' for w in words)
                probe = (
                    f'source "{path}"; '
                    f'COMP_WORDS=({quoted}); '
                    f'COMP_CWORD={cword}; '
                    '_tokens_completions; '
                    'printf "%s\\n" "${COMPREPLY[@]}"'
                )
                res = subprocess.run(
                    [bash_bin, "-c", probe],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    env=env,
                    check=False,
                )
                self.assertEqual(res.returncode, 0, res.stderr)
                return [line for line in res.stdout.splitlines() if line]

            top = _complete(["tokens", ""], 1)
            self.assertTrue(set(cli.RANGES).issubset(set(top)))

            setup_subs = _complete(["tokens", "setup", ""], 2)
            self.assertEqual(set(setup_subs), set(EXPECTED_SUBCOMMANDS["setup"]))

            setup_after_lang = _complete(["tokens", "--lang", "zh", "setup", ""], 4)
            self.assertEqual(set(setup_after_lang), set(EXPECTED_SUBCOMMANDS["setup"]))

            pricing_subs = _complete(["tokens", "pricing", ""], 2)
            self.assertEqual(set(pricing_subs), set(EXPECTED_SUBCOMMANDS["pricing"]))

            pricing_src = _complete(["tokens", "pricing", "update", "--source", ""], 4)
            self.assertEqual(set(pricing_src), {"official", "litellm", "openrouter", "all"})

            cov_flags = _complete(["tokens", "pricing", "coverage", "--"], 3)
            self.assertEqual(
                set(cov_flags),
                {
                    "--days", "--demo", "--unpriced", "--strict", "--no-cache",
                    "--source", "--markdown", "--json", "--lang", "--help",
                },
            )

            cov_src = _complete(["tokens", "pricing", "coverage", "--source", ""], 4)
            self.assertEqual(set(cov_src), set(completion_cli.PRICING_COVERAGE_SOURCES))
            self.assertIn("ccr", cov_src)
            self.assertNotIn("official", cov_src)
            self.assertNotIn("auto", cov_src)

            budget_subs = _complete(["tokens", "budget", ""], 2)
            self.assertEqual(set(budget_subs), set(EXPECTED_SUBCOMMANDS["budget"]))

            service_subs = _complete(["tokens", "service", ""], 2)
            self.assertEqual(set(service_subs), set(EXPECTED_SUBCOMMANDS["service"]))

            comp_subs = _complete(["tokens", "completion", ""], 2)
            self.assertEqual(set(comp_subs), {"bash", "zsh", "fish"})

            diff_flags = _complete(["tokens", "diff", "--"], 2)
            self.assertIn("--period", diff_flags)
            self.assertIn("--markdown", diff_flags)

            diff_period = _complete(["tokens", "diff", "--period", ""], 3)
            self.assertEqual(set(diff_period), {"day", "week", "month"})

            wrapped_fmt = _complete(["tokens", "wrapped", "--format", ""], 3)
            self.assertEqual(set(wrapped_fmt), {"term", "md", "svg", "json"})

            audit_flags = _complete(["tokens", "audit", "--"], 2)
            self.assertIn("--cache-roi", audit_flags)
            self.assertIn("--markdown", audit_flags)
            self.assertIn("--no-cache", audit_flags)

            doctor_flags = _complete(["tokens", "doctor", "--"], 2)
            self.assertIn("--paths", doctor_flags)
            self.assertIn("--ccr", doctor_flags)
            self.assertIn("--markdown", doctor_flags)

            digest_flags = _complete(["tokens", "digest", "--"], 2)
            for flag in ("--compare", "--markdown", "--json"):
                self.assertIn(flag, digest_flags)

            quota_flags = _complete(["tokens", "quota", "--"], 2)
            for flag in ("--route", "--exclude", "--batch-budget", "--safety-margin", "--markdown"):
                self.assertIn(flag, quota_flags)

            compare_flags = _complete(["tokens", "compare", "--"], 2)
            self.assertIn("--mix", compare_flags)

            watch_flags = _complete(["tokens", "watch", "--"], 2)
            self.assertIn("--summary", watch_flags)
            self.assertIn("--markdown", watch_flags)
            self.assertIn("--source", watch_flags)

            watch_sources = _complete(["tokens", "watch", "--source", ""], 3)
            self.assertEqual(set(watch_sources), set(completion_cli.SOURCES))
            self.assertIn("ccr", watch_sources)
            self.assertIn("auto", watch_sources)

            ov_actions = _complete(["tokens", "pricing", "override", ""], 3)
            self.assertEqual(set(ov_actions), {"set", "list", "remove", "clear", "diff"})

            ov_diff_flags = _complete(["tokens", "pricing", "override", "diff", "--"], 4)
            self.assertIn("--strategy", ov_diff_flags)
            self.assertIn("--markdown", ov_diff_flags)

            ov_strategies = _complete(["tokens", "pricing", "override", "diff", "--strategy", ""], 5)
            self.assertEqual(set(ov_strategies), {"keep-existing", "prefer-incoming"})

            alerts_targets = _complete(["tokens", "alerts", "preview", "--target", ""], 4)
            self.assertEqual(
                set(alerts_targets),
                {"generic", "slack", "discord", "feishu", "wecom", "dingtalk"},
            )

    def test_zsh_and_fish_distinguish_pricing_coverage_source_choices(self) -> None:
        zsh = completion_cli.generate("zsh")
        self.assertIn('elif [[ "${words[2]}" == "coverage" ]]; then', zsh)
        self.assertIn(
            f":value:({' '.join(completion_cli.PRICING_COVERAGE_SOURCES)})",
            zsh,
        )
        self.assertIn(
            f":value:({' '.join(completion_cli.PRICING_SOURCES)})",
            zsh,
        )

        fish = completion_cli.generate("fish")
        self.assertIn(
            '__fish_seen_subcommand_from pricing; and not __fish_seen_subcommand_from coverage" '
            '-l source -x -a "official litellm openrouter all"',
            fish,
        )
        self.assertIn(
            '__fish_seen_subcommand_from pricing; and __fish_seen_subcommand_from coverage" '
            f'-l source -x -a "{" ".join(completion_cli.PRICING_COVERAGE_SOURCES)}"',
            fish,
        )
        for flag in ("days", "demo", "unpriced", "strict", "no-cache"):
            self.assertIn(
                f'__fish_seen_subcommand_from pricing; and __fish_seen_subcommand_from coverage" -l {flag}',
                fish,
            )
        # P3-1: fish excludes non-coverage pricing flags (`--limit`, `--strategy`) under `pricing coverage`.
        for excluded_flag in ("limit", "strategy"):
            self.assertIn(
                f'__fish_seen_subcommand_from pricing; and not __fish_seen_subcommand_from coverage" -l {excluded_flag}',
                fish,
            )
            self.assertNotIn(
                f'__fish_seen_subcommand_from pricing" -l {excluded_flag}',
                fish,
            )

    def test_zsh_syntax(self) -> None:
        zsh_bin = shutil.which("zsh")
        if not zsh_bin:
            self.skipTest("zsh not installed")

        script = completion_cli.generate("zsh")
        env = os.environ.copy()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "_tokens"
            path.write_text(script, encoding="utf-8")
            syntax = subprocess.run(
                [zsh_bin, "-n", str(path)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                env=env,
                check=False,
            )
            self.assertEqual(syntax.returncode, 0, syntax.stderr)

    def test_fish_syntax(self) -> None:
        fish_bin = shutil.which("fish")
        if not fish_bin:
            self.skipTest("fish not installed")

        script = completion_cli.generate("fish")
        env = os.environ.copy()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "tokens.fish"
            path.write_text(script, encoding="utf-8")
            syntax = subprocess.run(
                [fish_bin, "-n", str(path)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                env=env,
                check=False,
            )
            self.assertEqual(syntax.returncode, 0, syntax.stderr)


class CompletionCliBehaviorTests(unittest.TestCase):
    def test_help_en_and_zh(self) -> None:
        for argv, marker in (
            (["completion", "--help"], "usage: tokens completion"),
            (["completion", "-h"], "usage: tokens completion"),
            (["completion", "--lang", "zh", "--help"], "用法：tokens completion"),
            (["--lang=zh", "completion", "--help"], "用法：tokens completion"),
            (["completion", "bash", "--help"], "usage: tokens completion"),
        ):
            with self.subTest(argv=argv):
                rc, out, err = _run_completion(argv)
                self.assertEqual(rc, 0)
                self.assertEqual(err, "")
                self.assertIn(marker, out)
                self.assertIn("bash", out)
                self.assertIn("zsh", out)
                self.assertIn("fish", out)

    def test_invalid_and_missing_shell_exit_2_single_line(self) -> None:
        cases = (
            (["completion", "--lang", "en"], "error:"),
            (["completion", "--lang", "zh"], "参数错误："),
            (["completion", "powershell", "--lang", "en"], "powershell"),
            (["completion", "powershell", "--lang", "zh"], "参数错误："),
            (["completion", "bash", "zsh", "--lang", "en"], "unrecognized argument"),
            (["completion", "bash", "zsh", "--lang", "zh"], "参数错误："),
            (["completion", "bash", "--bogus", "--lang", "en"], "--bogus"),
            (["completion", "bash", "--lang", "fr"], "invalid value for --lang"),
        )
        for argv, needle in cases:
            with self.subTest(argv=argv):
                rc, out, err = _run_completion(argv)
                self.assertEqual(rc, 2)
                self.assertEqual(out, "")
                self.assertEqual(len(err.splitlines()), 1, f"expected single line: {err!r}")
                self.assertIn(needle, err)

    def test_cli_main_fast_path_with_flag_before_command(self) -> None:
        out = io.StringIO()
        err = io.StringIO()
        with mock.patch("sys.stdout", out), mock.patch("sys.stderr", err):
            rc = cli.main(["--lang", "zh", "completion", "bash"])
        self.assertEqual(rc, 0)
        self.assertEqual(err.getvalue(), "")
        self.assertIn("complete -F _tokens_completions tokens", out.getvalue())

    def test_cli_main_error_lang_zh_before_command(self) -> None:
        out = io.StringIO()
        err = io.StringIO()
        with mock.patch("sys.stdout", out), mock.patch("sys.stderr", err):
            rc = cli.main(["--lang", "zh", "completion", "invalid-shell"])
        self.assertEqual(rc, 2)
        self.assertEqual(out.getvalue(), "")
        lines = err.getvalue().splitlines()
        self.assertEqual(len(lines), 1)
        self.assertIn("参数错误：", lines[0])

    def test_zero_network_during_generation(self) -> None:
        with mock.patch.object(socket, "socket", side_effect=AssertionError("network forbidden")):
            for shell in completion_cli.SHELLS:
                rc, out, err = _run_completion(["completion", shell])
                self.assertEqual(rc, 0)
                self.assertEqual(err, "")
                self.assertTrue(out)

    def test_zero_heavy_imports_in_fresh_subprocess(self) -> None:
        env = os.environ.copy()
        env["PYTHONPATH"] = str(SRC)
        env["TOKENS_LANG"] = "en"
        with tempfile.TemporaryDirectory() as tmp:
            env["HOME"] = tmp
            env["USERPROFILE"] = tmp
            for shell in completion_cli.SHELLS:
                with self.subTest(shell=shell):
                    code = (
                        "import contextlib, io, sys\n"
                        "from tokens_cli import cli\n"
                        "buf = io.StringIO()\n"
                        "err = io.StringIO()\n"
                        "with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(err):\n"
                        f"    rc = cli.main(['completion', {shell!r}])\n"
                        "assert rc == 0, f'rc={rc} err={err.getvalue()}'\n"
                        f"loaded = [m for m in {HEAVY_MODULES!r} if m in sys.modules]\n"
                        "assert not loaded, f'heavy imports loaded: {loaded}'\n"
                        "assert buf.getvalue().strip()\n"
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

    def test_windows_cp1252_pipe_safety(self) -> None:
        class _FakePipe(io.TextIOWrapper):
            def __init__(self) -> None:
                super().__init__(io.BytesIO(), encoding="cp1252", errors="strict")

            def isatty(self) -> bool:
                return False

        fake_out = _FakePipe()
        fake_err = _FakePipe()
        env = os.environ.copy()
        env.pop("PYTHONIOENCODING", None)
        with (
            mock.patch.dict(os.environ, env, clear=True),
            mock.patch.object(sys, "platform", "win32"),
            mock.patch.object(sys, "stdout", fake_out),
            mock.patch.object(sys, "stderr", fake_err),
        ):
            cli._windows_pipe_encoding()
            rc = completion_cli.run_cli(["completion", "--lang", "zh", "pwsh"])
            self.assertEqual(rc, 2)
            fake_err.flush()
            data = fake_err.buffer.getvalue().decode("utf-8")
            self.assertIn("参数错误：", data)
            self.assertEqual(len(data.splitlines()), 1)

            rc_ok = completion_cli.run_cli(["completion", "bash"])
            self.assertEqual(rc_ok, 0)
            fake_out.flush()
            script = fake_out.buffer.getvalue().decode("utf-8")
            self.assertIn("complete -F _tokens_completions tokens", script)


if __name__ == "__main__":
    unittest.main()
